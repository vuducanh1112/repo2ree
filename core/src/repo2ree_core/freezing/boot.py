from __future__ import annotations

import os
import platform
import shlex
import shutil
import tarfile
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import IO, Literal

from repo2ree_core.digests import digest_file
from repo2ree_core.domain.ree.transitions import ReePreconditionError
from repo2ree_core.execution.launch import RECORD_PREFIX, Launch
from repo2ree_core.persistence.files import publish_atomic, staging_path
from repo2ree_protocol.tools import tool_env_var
from repo2ree_ree.receipt import FreezeWorkingEnvironmentReceipt, FrozenArch

BootPiece = Literal["qemu-system", "frozen-kernel", "frozen-boot"]
_CHUNK = 1 << 20
_TRAILER = "TRAILER!!!"
_MACHINES: dict[FrozenArch, tuple[str, str]] = {"x86_64": ("q35", "ttyS0"), "aarch64": ("virt", "ttyAMA0")}

_LAUNCHER = """set -eu
run={run_prefix}$$
rm -rf "$run"
mkdir "$run"
env -0 > "$run/env"
quote() {{ printf "'%s'" "$(printf '%s' "$1" | sed "s/'/'\\\\\\\\''/g")"; }}
{{ printf 'exec'; for a in "$@"; do printf ' %s' "$(quote "$a")"; done; echo; }} > "$run/cmd.sh"
accel=tcg
cpu=max
if [ -w /dev/kvm ]; then accel=kvm; cpu=host; fi
cpus=$(nproc 2>/dev/null || echo 2)
memory=2048
while read -r key value _; do
  if [ "$key" = MemTotal: ]; then memory=$((value / 2048)); fi
done < /proc/meminfo
{qemu} -machine {machine},accel=$accel -cpu $cpu -smp "$cpus" -m "$memory" \\
  -kernel {kernel} -initrd {initrd} \\
  -append "console={console} quiet loglevel=0 panic=-1 ws=$PWD run=$run" \\
  -display none -monitor none -serial "file:$run/console" -no-reboot \\
  -netdev user,id=net -device virtio-net-pci,netdev=net \\
  -virtfs local,path="$PWD",mount_tag=workspace,security_model=none \\
  </dev/null >/dev/null 2>"$run/qemu" || true
if [ -f "$run/stdout" ]; then cat "$run/stdout"; fi
if [ -f "$run/stderr" ]; then cat "$run/stderr" >&2; fi
if [ -f "$run/exit" ]; then
  code=$(cat "$run/exit")
else
  echo "the frozen working environment did not finish:" >&2
  cat "$run/qemu" "$run/console" >&2 2>/dev/null || true
  code=125
fi
rm -rf "$run"
exit "$code"
"""


@dataclass(frozen=True)
class BootPieces:
    qemu: str
    kernel: str
    boot: Path


def boot_pieces() -> BootPieces:
    found: dict[BootPiece, str] = {}
    for piece in ("qemu-system", "frozen-kernel", "frozen-boot"):
        path = os.environ.get(tool_env_var(piece))
        if not path or not Path(path).is_file():
            raise ReePreconditionError(f"this machine has no {piece} to boot a frozen working environment with")
        found[piece] = path
    if not os.access(found["qemu-system"], os.X_OK):
        raise ReePreconditionError("the qemu-system this machine advertises cannot run")
    return BootPieces(qemu=found["qemu-system"], kernel=found["frozen-kernel"], boot=Path(found["frozen-boot"]))


def frozen_launch(
    receipt: FreezeWorkingEnvironmentReceipt,
    root_archive: Path,
    directory: Path,
    *,
    is_canceled: Callable[[], bool] = lambda: False,
) -> Launch:
    if platform.machine() != receipt.arch:
        raise ReePreconditionError(
            f"the working environment was frozen on {receipt.arch}: it does not boot on {platform.machine()}"
        )
    pieces = boot_pieces()
    initrd = directory / f"frozen-{receipt.root_digest.removeprefix('sha256:')}.cpio"
    if not initrd.is_file():
        if not root_archive.is_file() or digest_file(root_archive) != receipt.root_digest:
            raise ReePreconditionError("the REE does not hold the frozen working environment its freeze names")
        directory.mkdir(parents=True, exist_ok=True)
        staged = staging_path(initrd)
        try:
            write_initrd(pieces.boot, root_archive, staged, is_canceled=is_canceled)
            publish_atomic(staged, initrd)
        finally:
            staged.unlink(missing_ok=True)
    machine, console = _MACHINES[receipt.arch]
    launcher = directory / "frozen-launch.sh"
    launcher.write_text(
        _LAUNCHER.format(
            run_prefix=f"{RECORD_PREFIX}frozen-",
            qemu=shlex.quote(pieces.qemu),
            machine=machine,
            kernel=shlex.quote(pieces.kernel),
            initrd=shlex.quote(str(initrd)),
            console=console,
        ),
        encoding="utf-8",
    )
    return Launch(script=str(launcher), kind="frozen")


class FrozenBootCanceledError(Exception):
    pass


def write_initrd(boot: Path, root_archive: Path, target: Path, *, is_canceled: Callable[[], bool]) -> None:
    with target.open("wb") as out:
        with boot.open("rb") as fragment:
            shutil.copyfileobj(fragment, out, _CHUNK)
        _pad(out)
        inode = 1
        with tarfile.open(root_archive, mode="r:gz") as tar:
            for member in tar:
                if is_canceled():
                    raise FrozenBootCanceledError
                inode += 1
                _member(out, tar, member, inode)
        _entry(out, _TRAILER, mode=0, inode=0, uid=0, gid=0, mtime=0, size=0)
        _pad(out, 512)


def _member(out: IO[bytes], tar: tarfile.TarFile, member: tarfile.TarInfo, inode: int) -> None:
    name = member.name.lstrip("/").removeprefix("./")
    owner = {"inode": inode, "uid": member.uid, "gid": member.gid, "mtime": int(member.mtime)}
    if member.isdir():
        _entry(out, name, mode=0o040000 | member.mode, size=0, **owner)
    elif member.issym():
        target = member.linkname.encode()
        _entry(out, name, mode=0o120000 | 0o777, size=len(target), **owner)
        out.write(target)
        _pad(out)
    elif member.isreg() or member.islnk():
        data = tar.extractfile(member)
        if data is None:
            return
        with data:
            content = data.read() if member.islnk() else None
            size = len(content) if content is not None else member.size
            _entry(out, name, mode=0o100000 | member.mode, size=size, **owner)
            if content is not None:
                out.write(content)
            else:
                shutil.copyfileobj(data, out, _CHUNK)
        _pad(out)


def _entry(out: IO[bytes], name: str, *, mode: int, inode: int, uid: int, gid: int, mtime: int, size: int) -> None:
    encoded = name.encode() + b"\0"
    nlink = 2 if mode & 0o170000 == 0o040000 else 1
    fields = (inode, mode, uid, gid, nlink, mtime, size, 0, 0, 0, 0, len(encoded), 0)
    out.write(b"070701" + b"".join(f"{value:08X}".encode() for value in fields))
    out.write(encoded)
    _pad(out)


def _pad(out: IO[bytes], boundary: int = 4) -> None:
    out.write(b"\0" * (-out.tell() % boundary))
