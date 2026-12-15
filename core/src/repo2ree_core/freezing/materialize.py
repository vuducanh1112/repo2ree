from __future__ import annotations

import hashlib
import shutil
import tarfile
from collections import defaultdict
from collections.abc import Callable, Iterator
from contextlib import ExitStack
from dataclasses import dataclass
from pathlib import Path

from repo2ree_core.digests import digest_file
from repo2ree_core.domain.ree.transitions import ReePreconditionError
from repo2ree_core.freezing.kernels import Archive, ArchiveUnreachableError
from repo2ree_core.freezing.packer import COPIED_DIRECTORY, SOURCES_DIRECTORY
from repo2ree_core.freezing.sources import unpacked
from repo2ree_ree.frozen import FrozenFile, FrozenKind, FrozenSource, RootManifest

_CHUNK = 1 << 20


class MaterializeCanceledError(Exception):
    pass


@dataclass(frozen=True)
class RootEntry:
    path: str
    kind: FrozenKind
    mode: int
    target: str | None = None
    data: bytes | None = None


def copied_files(manifest: RootManifest) -> int:
    return sum(frozen.kind == "file" and frozen.source is None for frozen in manifest.files)


def materialize(
    manifest: RootManifest,
    held: Path | None,
    archive: Archive,
    work: Path,
    *,
    is_canceled: Callable[[], bool] = lambda: False,
) -> Iterator[RootEntry]:
    if held is None and (copied := copied_files(manifest)):
        raise ReePreconditionError(
            f"the REE was sealed without its frozen working environment, and {copied} of its files were copied from "
            "the author's machine, no archive holding them"
        )
    for frozen in manifest.files:
        if frozen.kind == "directory":
            yield RootEntry(path=_relative(frozen), kind="directory", mode=frozen.mode)
    for frozen in manifest.files:
        if frozen.kind == "symlink":
            yield RootEntry(path=_relative(frozen), kind="symlink", mode=0o777, target=frozen.target)
    by_source: dict[str, list[FrozenFile]] = defaultdict(list)
    for frozen in manifest.files:
        if frozen.kind == "file" and frozen.source is not None:
            by_source[frozen.source].append(frozen)
    work.mkdir(parents=True, exist_ok=True)
    with ExitStack() as stack:
        tar = stack.enter_context(tarfile.open(held)) if held is not None else None
        for source in manifest.sources:
            if is_canceled():
                raise MaterializeCanceledError
            yield from _unpacked_files(source, by_source[source.digest], tar, archive, work)
        for frozen in manifest.files:
            if frozen.kind == "file" and frozen.source is None and tar is not None:
                if is_canceled():
                    raise MaterializeCanceledError
                data = _member(tar, f"{COPIED_DIRECTORY}/{frozen.path.lstrip('/')}")
                yield _checked(frozen, data)


def _relative(frozen: FrozenFile) -> str:
    return frozen.path.lstrip("/")


def _unpacked_files(
    source: FrozenSource, files: list[FrozenFile], tar: tarfile.TarFile | None, archive: Archive, work: Path
) -> Iterator[RootEntry]:
    package = _source_file(source, tar, archive, work)
    try:
        wanted: dict[str, list[FrozenFile]] = defaultdict(list)
        for frozen in files:
            wanted[str(frozen.member)].append(frozen)
        for member, data in unpacked(source.kind, package, wanted, work):
            for frozen in wanted[member]:
                yield _checked(frozen, data)
    finally:
        package.unlink(missing_ok=True)


def _source_file(source: FrozenSource, tar: tarfile.TarFile | None, archive: Archive, work: Path) -> Path:
    target = work / source.digest.removeprefix("sha256:")
    if tar is not None:
        name = f"{SOURCES_DIRECTORY}/{source.digest.removeprefix('sha256:')}"
        try:
            handle = tar.extractfile(name)
        except KeyError:
            handle = None
        if handle is None:
            raise ReePreconditionError(f"the frozen working environment does not hold {source.name} {source.version}")
        with handle, target.open("wb") as out:
            shutil.copyfileobj(handle, out, _CHUNK)
    else:
        try:
            fetched = archive.download(source.url, target)
        except ArchiveUnreachableError as exc:
            raise ReePreconditionError(f"cannot fetch {source.name} {source.version}: {exc}") from exc
        if not fetched:
            raise ReePreconditionError(f"{source.url} no longer holds {source.name} {source.version}")
    if digest_file(target) != source.digest or target.stat().st_size != source.size:
        target.unlink(missing_ok=True)
        raise ReePreconditionError(f"{source.name} {source.version} is not the package the freeze named")
    return target


def _member(tar: tarfile.TarFile, name: str) -> bytes:
    try:
        handle = tar.extractfile(name)
    except KeyError:
        handle = None
    if handle is None:
        raise ReePreconditionError(f"the frozen working environment does not hold {name}")
    with handle:
        return handle.read()


def _checked(frozen: FrozenFile, data: bytes) -> RootEntry:
    if f"sha256:{hashlib.sha256(data).hexdigest()}" != frozen.digest:
        raise ReePreconditionError(f"{frozen.path} does not have the digest the freeze recorded")
    return RootEntry(path=_relative(frozen), kind="file", mode=frozen.mode, data=data)
