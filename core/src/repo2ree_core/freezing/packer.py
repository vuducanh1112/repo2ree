from __future__ import annotations

import gzip
import hashlib
import json
import os
import re
import shutil
import stat
import tarfile
from collections import Counter
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath
from typing import Any

from repo2ree_core.digests import digest_file
from repo2ree_core.execution.tools import TOOLS_DIR
from repo2ree_core.processes import run_tool
from repo2ree_protocol.tools import started_environment
from repo2ree_ree.frozen import (
    FreezeReason,
    FrozenFile,
    FrozenKind,
    LeftOut,
    LeftOutPath,
    LeftOutReason,
    OwningPackage,
    PackageCheck,
    RootManifest,
)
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
_FIRST_TAKEN: tuple[FreezeReason, ...] = ("accessed", "executed")


class FreezeCanceledError(Exception):
    pass


@dataclass(frozen=True)
class Owned:
    name: str
    version: str
    algorithm: str | None
    value: str | None


@dataclass
class _Entry:
    kind: FrozenKind
    reasons: set[FreezeReason]
    target: str | None = None


@dataclass(frozen=True)
class Frozen:
    manifest: RootManifest
    loader_closure: bool
    left_out: tuple[LeftOut, ...]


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
            candidate = str(PurePosixPath(current) / parts.pop(0))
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
                self._add(candidate, "symlink", reason if not parts else "on_the_way", target=target)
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
            self._add(current, "directory", reason)
        elif stat.S_ISREG(info.st_mode):
            if not info.st_mode & (stat.S_IRGRP | stat.S_IROTH):
                if told:
                    self.left.setdefault(path, "private")
                return
            self._add(current, "file", reason)

    def _add(self, path: str, kind: FrozenKind, reason: FreezeReason, *, target: str | None = None) -> None:
        entry = self.entries.setdefault(path, _Entry(kind=kind, reasons=set(), target=target))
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
                self._add(str(parent), "directory", "on_the_way")
                parent = parent.parent


def _is_elf(path: str) -> bool:
    try:
        with open(path, "rb") as handle:  # noqa: PTH123
            return handle.read(4) == b"\x7fELF"
    except OSError:
        return False


def owned_files(sboms: Iterable[Path]) -> dict[str, Owned]:
    owned: dict[str, Owned] = {}
    for sbom in sboms:
        document: dict[str, Any] = json.loads(sbom.read_text())
        for artifact in document.get("artifacts") or ():
            metadata = artifact.get("metadata")
            listed = metadata.get("files") if isinstance(metadata, dict) else None
            for one in listed or ():
                path = one.get("path") if isinstance(one, dict) else None
                if not isinstance(path, str) or not path.startswith("/"):
                    continue
                digest = one.get("digest") or {}
                record = Owned(
                    name=str(artifact.get("name") or ""),
                    version=str(artifact.get("version") or ""),
                    algorithm=digest.get("algorithm"),
                    value=digest.get("value"),
                )
                if not record.name:
                    continue
                owned.setdefault(path, record)
                owned.setdefault(os.path.realpath(path), record)
    return owned


def _owner(owned: dict[str, Owned], path: str) -> Owned | None:
    return owned.get(path) or owned.get(os.path.realpath(path))


def _check(path: str, owner: Owned) -> PackageCheck:
    algorithm, value = (owner.algorithm or "").lower(), (owner.value or "").lower()
    if algorithm not in hashlib.algorithms_available or not re.fullmatch(r"[0-9a-f]+", value):
        return "unchecked"
    hasher = hashlib.new(algorithm)
    with open(path, "rb") as handle:  # noqa: PTH123
        while chunk := handle.read(1 << 20):
            hasher.update(chunk)
    return "matches" if hasher.hexdigest() == value else "differs"


def freeze(
    listings: Iterable[FileAccessListing],
    sboms: Iterable[Path],
    *,
    ree_root: Path,
    archive: Path,
    is_canceled: Callable[[], bool] = lambda: False,
) -> Frozen:
    packer = Packer(ree_root=ree_root.resolve(), is_canceled=is_canceled)
    owned = owned_files(sboms)
    for listing in listings:
        for program in listing.programs:
            packer.take(program.program, "executed")
        for access in listing.accesses:
            if access.access == "read":
                packer.take(access.file, "accessed")
    used = {
        (owner.name, owner.version)
        for path, entry in packer.entries.items()
        if entry.kind == "file" and entry.reasons & set(_FIRST_TAKEN) and (owner := _owner(owned, path))
    }
    for path, owner in sorted(owned.items()):
        if (owner.name, owner.version) in used:
            packer.take(path, "package", told=False)
    packer.bytecode_sources()
    loader = packer.loader_closure()
    packer.parents()
    manifest = _manifest(packer, owned)
    _write_archive(manifest, archive, is_canceled)
    counted = Counter(packer.left.values())
    return Frozen(
        manifest=manifest,
        loader_closure=loader,
        left_out=tuple(LeftOut(reason=reason, paths=paths) for reason, paths in sorted(counted.items())),
    )


def _manifest(packer: Packer, owned: dict[str, Owned]) -> RootManifest:
    files: list[FrozenFile] = []
    for path in sorted(packer.entries):
        packer.tick()
        entry = packer.entries[path]
        if entry.kind != "file":
            files.append(
                FrozenFile(path=path, kind=entry.kind, reasons=tuple(sorted(entry.reasons)), target=entry.target)
            )
            continue
        owner = _owner(owned, path)
        files.append(
            FrozenFile(
                path=path,
                kind="file",
                reasons=tuple(sorted(entry.reasons)),
                digest=digest_file(Path(path)),
                size=os.lstat(path).st_size,
                package=OwningPackage(name=owner.name, version=owner.version, check=_check(path, owner))
                if owner
                else None,
            )
        )
    left = tuple(LeftOutPath(path=path, reason=reason) for path, reason in sorted(packer.left.items()))
    return RootManifest(files=tuple(files), left_out=left)


def _write_archive(manifest: RootManifest, archive: Path, is_canceled: Callable[[], bool]) -> None:
    archive.parent.mkdir(parents=True, exist_ok=True)
    with (
        archive.open("wb") as raw,
        gzip.GzipFile(filename="", mode="wb", fileobj=raw, mtime=0) as zipped,
        tarfile.open(fileobj=zipped, mode="w", format=tarfile.PAX_FORMAT) as tar,
    ):
        for index, frozen in enumerate(manifest.files):
            if index % _CANCEL_EVERY == 0 and is_canceled():
                raise FreezeCanceledError
            info = tar.gettarinfo(frozen.path, arcname=frozen.path.lstrip("/"))
            info.uname = info.gname = ""
            if info.isreg():
                with open(frozen.path, "rb") as handle:  # noqa: PTH123
                    tar.addfile(info, handle)
            else:
                tar.addfile(info)
