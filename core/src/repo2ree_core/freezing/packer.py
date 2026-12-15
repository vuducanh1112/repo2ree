from __future__ import annotations

import base64
import binascii
import concurrent.futures
import hashlib
import os
import re
import shutil
import stat
import tarfile
from collections import Counter
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath
from typing import IO

from repo2ree_core.digests import digest_file
from repo2ree_core.execution.tools import TOOLS_DIR
from repo2ree_core.freezing.kernels import Archive
from repo2ree_core.freezing.sources import Package, Resolved, resolve, sbom_listed, sbom_packages
from repo2ree_core.processes import run_tool
from repo2ree_protocol.tools import started_environment
from repo2ree_ree.frozen import (
    FreezeReason,
    FrozenFile,
    FrozenKind,
    FrozenSource,
    LeftOut,
    LeftOutPath,
    LeftOutReason,
    OwningPackage,
    PackageCheck,
    RootManifest,
)
from repo2ree_ree.primitives import Digest
from repo2ree_ree.tracing import FileAccessListing

PSEUDO_FILESYSTEMS = ("/proc", "/sys", "/dev", "/run")
GENERATED = frozenset(
    {
        "/etc/hosts",
        "/etc/hostname",
        "/etc/resolv.conf",
        "/etc/mtab",
        "/etc/ld.so.cache",
        "/etc/passwd",
        "/etc/group",
        "/etc/shadow",
        "/etc/gshadow",
    }
)
_SYMLINK_HOPS = 64
_LOADER_TIMEOUT_SECONDS = 30
_CANCEL_EVERY = 256
_RESOLVERS = 8
SOURCES_DIRECTORY = "sources"
COPIED_DIRECTORY = "copied"


class FreezeCanceledError(Exception):
    pass


@dataclass
class _Entry:
    kind: FrozenKind
    reasons: set[FreezeReason]
    mode: int
    target: str | None = None


@dataclass(frozen=True)
class Frozen:
    manifest: RootManifest
    loader_closure: bool
    left_out: tuple[LeftOut, ...]
    resolved: tuple[Resolved, ...]


@dataclass
class Packer:
    ree_root: Path
    is_canceled: Callable[[], bool] = lambda: False
    entries: dict[str, _Entry] = field(default_factory=dict)
    left: dict[str, LeftOutReason] = field(default_factory=dict)
    _checked: int = 0

    def take(self, path: str, reason: FreezeReason, *, told: bool = True) -> None:
        self.tick()
        if (why := self._left_out(path)) is not None:
            if told:
                self.left.setdefault(path, why)
            return
        current, parts, hops = "/", [part for part in path.split("/") if part], 0
        while parts:
            part = parts.pop(0)
            if part == ".":
                continue
            if part == "..":
                current = str(PurePosixPath(current).parent)
                continue
            candidate = str(PurePosixPath(current) / part)
            try:
                info = os.lstat(candidate)
            except OSError:
                if told:
                    self.left.setdefault(path, "gone")
                return
            if stat.S_ISLNK(info.st_mode):
                hops += 1
                if hops > _SYMLINK_HOPS:
                    return
                target = str(Path(candidate).readlink())
                self._add(candidate, "symlink", reason if not parts else "on_the_way", 0o777, target=target)
                resolved = os.path.normpath(PurePosixPath(current) / target)
                if self._left_out(resolved) is not None:
                    return
                current, parts = "/", [part for part in resolved.split("/") if part] + parts
                continue
            if parts and not stat.S_ISDIR(info.st_mode):
                return
            current = candidate
        if current == "/":
            return
        info = os.lstat(current)
        if stat.S_ISDIR(info.st_mode):
            self._add(current, "directory", reason, stat.S_IMODE(info.st_mode))
        elif stat.S_ISREG(info.st_mode):
            if not info.st_mode & (stat.S_IRGRP | stat.S_IROTH):
                if told:
                    self.left.setdefault(path, "private")
                return
            self._add(current, "file", reason, stat.S_IMODE(info.st_mode))

    def _add(self, path: str, kind: FrozenKind, reason: FreezeReason, mode: int, *, target: str | None = None) -> None:
        entry = self.entries.setdefault(path, _Entry(kind=kind, reasons=set(), mode=mode, target=target))
        entry.reasons.add(reason)

    def _left_out(self, path: str) -> LeftOutReason | None:
        if not path.startswith("/"):
            return "relative"
        if any(path == pseudo or path.startswith(f"{pseudo}/") for pseudo in PSEUDO_FILESYSTEMS):
            return "pseudo_filesystem"
        if f"/{TOOLS_DIR}/" in f"{path}/":
            return "ree_tools"
        root = str(self.ree_root)
        if path == root or path.startswith(f"{root}/"):
            return "the_ree"
        if path in GENERATED:
            return "generated"
        return None

    def tick(self) -> None:
        self._checked += 1
        if self._checked % _CANCEL_EVERY == 0 and self.is_canceled():
            raise FreezeCanceledError

    def files(self) -> list[str]:
        return [path for path, entry in self.entries.items() if entry.kind == "file"]

    def bytecode_sources(self) -> None:
        for path in map(PurePosixPath, self.files()):
            if path.parent.name == "__pycache__" and path.suffix == ".pyc":
                source = path.parent.parent / f"{path.name.split('.')[0]}.py"
                self.take(str(source), "bytecode_source", told=False)

    def loader_closure(self) -> bool:
        ldd = shutil.which("ldd", path=started_environment().get("PATH", os.defpath))
        if ldd is None:
            return False
        for path in self.files():
            self.tick()
            if not _is_elf(path):
                continue
            try:
                listed = run_tool([ldd, path], timeout=_LOADER_TIMEOUT_SECONDS).stdout.decode(errors="replace")
            except OSError:
                continue
            for library in re.findall(r"(/\S+)", listed):
                self.take(library, "loader", told=False)
        return True

    def parents(self) -> None:
        for path in list(self.entries):
            parent = PurePosixPath(path).parent
            while str(parent) != "/" and str(parent) not in self.entries:
                self._add(str(parent), "directory", "on_the_way", _mode_of(str(parent)))
                parent = parent.parent


def _mode_of(path: str) -> int:
    try:
        return stat.S_IMODE(os.lstat(path).st_mode)
    except OSError:
        return 0o755


def _is_elf(path: str) -> bool:
    try:
        with open(path, "rb") as handle:  # noqa: PTH123
            return handle.read(4) == b"\x7fELF"
    except OSError:
        return False


def owners_of(packages: Iterable[Package]) -> dict[str, Package]:
    owners: dict[str, Package] = {}
    for package in packages:
        for path in sorted(package.paths):
            owners.setdefault(path, package)
    return owners


def _owner(owners: dict[str, Package], path: str) -> Package | None:
    return owners.get(path) or owners.get(os.path.realpath(path))


def _hex(value: str) -> str:
    if re.fullmatch(r"[0-9a-fA-F]+", value):
        return value.lower()
    try:
        return base64.urlsafe_b64decode(value + "=" * (-len(value) % 4)).hex()
    except (binascii.Error, ValueError):
        return ""


def _check(path: str, owner: Package) -> PackageCheck:
    recorded = owner.recorded.get(path) or owner.recorded.get(os.path.realpath(path))
    if recorded is None:
        return "unchecked"
    algorithm, value = recorded.algorithm.lower(), _hex(recorded.value)
    if algorithm not in hashlib.algorithms_available or not re.fullmatch(r"[0-9a-f]+", value):
        return "unchecked"
    hasher = hashlib.new(algorithm)
    with open(path, "rb") as handle:  # noqa: PTH123
        while chunk := handle.read(1 << 20):
            hasher.update(chunk)
    return "matches" if hasher.hexdigest() == value else "differs"


def freeze(
    listings: Iterable[FileAccessListing] | None,
    sboms: Iterable[Path],
    *,
    ree_root: Path,
    archive: Path,
    fetch: Archive,
    scratch: Path,
    architecture: str,
    is_canceled: Callable[[], bool] = lambda: False,
) -> Frozen:
    packer = Packer(ree_root=ree_root.resolve(), is_canceled=is_canceled)
    sboms = tuple(sboms)
    packages = sbom_packages(sboms)
    owners = owners_of(packages)
    if listings is None:
        for path in sorted({path for package in packages for path in package.paths} | set(sbom_listed(sboms))):
            packer.take(path, "listed")
    else:
        for listing in listings:
            for program in listing.programs:
                packer.take(program.program, "executed")
            for access in listing.accesses:
                if access.access == "read":
                    packer.take(access.file, "accessed")
    packer.bytecode_sources()
    loader = packer.loader_closure()
    selected = sorted(packer.files())
    needed = _needed(packages, owners, selected)
    digests = _digests([*selected, *(path for package in needed for path in package.paths)], packer)
    resolved = _resolved(needed, digests, fetch, scratch, architecture, is_canceled)
    for one in resolved:
        for path in sorted(one.fetched.members if one.fetched is not None else ()):
            if path not in packer.entries:
                packer.take(path, "package", told=False)
    packer.parents()
    chosen = _chosen(resolved, digests)
    manifest = _manifest(packer, owners, digests, chosen)
    _write_archive(manifest, resolved, archive, is_canceled)
    counted = Counter(packer.left.values())
    return Frozen(
        manifest=manifest,
        loader_closure=loader,
        left_out=tuple(LeftOut(reason=reason, paths=paths) for reason, paths in sorted(counted.items())),
        resolved=resolved,
    )


def _needed(packages: Iterable[Package], owners: dict[str, Package], selected: Iterable[str]) -> list[Package]:
    owning = {id(owner) for path in selected if (owner := _owner(owners, path)) is not None}
    return [package for package in packages if id(package) in owning]


def _digests(paths: Iterable[str], packer: Packer) -> dict[str, Digest]:
    digests: dict[str, Digest] = {}
    for path in sorted(set(paths)):
        packer.tick()
        try:
            info = os.lstat(path)
        except OSError:
            continue
        if stat.S_ISREG(info.st_mode) and info.st_mode & (stat.S_IRGRP | stat.S_IROTH):
            digests[path] = digest_file(Path(path))
    return digests


def _resolved(
    packages: Iterable[Package],
    digests: dict[str, Digest],
    fetch: Archive,
    scratch: Path,
    architecture: str,
    is_canceled: Callable[[], bool],
) -> tuple[Resolved, ...]:
    results: list[Resolved] = []
    with concurrent.futures.ThreadPoolExecutor(_RESOLVERS) as pool:
        futures = [
            pool.submit(resolve, package, digests, fetch, scratch, architecture=architecture) for package in packages
        ]
        for future in futures:
            if is_canceled():
                for pending in futures:
                    pending.cancel()
                raise FreezeCanceledError
            results.append(future.result())
    return tuple(results)


@dataclass(frozen=True)
class _Chosen:
    source: FrozenSource
    member: str


def _chosen(resolved: Iterable[Resolved], digests: dict[str, Digest]) -> dict[str, _Chosen]:
    chosen: dict[str, _Chosen] = {}
    for one in resolved:
        if one.fetched is None:
            continue
        for path, member in sorted(one.fetched.members.items()):
            if digests.get(path) == member.digest:
                chosen.setdefault(path, _Chosen(source=one.fetched.source, member=member.name))
    return chosen


def _manifest(
    packer: Packer, owners: dict[str, Package], digests: dict[str, Digest], chosen: dict[str, _Chosen]
) -> RootManifest:
    files: list[FrozenFile] = []
    for path in sorted(packer.entries):
        packer.tick()
        entry = packer.entries[path]
        if entry.kind != "file":
            files.append(
                FrozenFile(
                    path=path,
                    kind=entry.kind,
                    reasons=tuple(sorted(entry.reasons)),
                    mode=entry.mode,
                    target=entry.target,
                )
            )
            continue
        owner, picked = _owner(owners, path), chosen.get(path)
        files.append(
            FrozenFile(
                path=path,
                kind="file",
                reasons=tuple(sorted(entry.reasons)),
                mode=entry.mode,
                digest=digests.get(path) or digest_file(Path(path)),
                size=os.lstat(path).st_size,
                package=OwningPackage(name=owner.name, version=owner.version, check=_check(path, owner))
                if owner
                else None,
                source=picked.source.digest if picked else None,
                member=picked.member if picked else None,
            )
        )
    sources = {picked.source.digest: picked.source for picked in chosen.values()}
    left = tuple(LeftOutPath(path=path, reason=reason) for path, reason in sorted(packer.left.items()))
    return RootManifest(sources=tuple(sources[key] for key in sorted(sources)), files=tuple(files), left_out=left)


def _write_archive(
    manifest: RootManifest, resolved: Iterable[Resolved], archive: Path, is_canceled: Callable[[], bool]
) -> None:
    held = {one.fetched.source.digest: one.fetched.file for one in resolved if one.fetched is not None}
    archive.parent.mkdir(parents=True, exist_ok=True)
    with archive.open("wb") as raw, tarfile.open(fileobj=raw, mode="w", format=tarfile.PAX_FORMAT) as tar:
        for source in manifest.sources:
            with held[source.digest].open("rb") as handle:
                _add(tar, f"{SOURCES_DIRECTORY}/{source.digest.removeprefix('sha256:')}", 0o644, source.size, handle)
        for index, frozen in enumerate(manifest.files):
            if index % _CANCEL_EVERY == 0 and is_canceled():
                raise FreezeCanceledError
            if frozen.kind != "file" or frozen.source is not None:
                continue
            with open(frozen.path, "rb") as handle:  # noqa: PTH123
                _add(tar, f"{COPIED_DIRECTORY}/{frozen.path.lstrip('/')}", frozen.mode, frozen.size or 0, handle)


def _add(tar: tarfile.TarFile, name: str, mode: int, size: int, handle: IO[bytes]) -> None:
    info = tarfile.TarInfo(name)
    info.size, info.mode, info.mtime = size, mode, 0
    tar.addfile(info, handle)
