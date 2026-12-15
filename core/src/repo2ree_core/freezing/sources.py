from __future__ import annotations

import hashlib
import os
import re
import tarfile
import zipfile
from collections.abc import Iterable, Iterator, Mapping
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath
from typing import Any, Literal
from urllib.parse import quote

from pydantic import TypeAdapter, ValidationError

from repo2ree_core.digests import digest_file
from repo2ree_core.domain.ree.transitions import ReePreconditionError
from repo2ree_core.freezing.kernels import (
    SNAPSHOT,
    Archive,
    ArchiveResponse,
    ArchiveUnreachableError,
    NotPublishedError,
    SnapshotBinfiles,
    data_tree,
    launchpad_package,
    sha1_of,
)
from repo2ree_ree.frozen import FrozenSource, SourceKind
from repo2ree_ree.primitives import Digest

DEBIAN = "https://deb.debian.org"
PYPI = "https://pypi.org/pypi"
DEBIAN_POOLS = ("debian/pool", "debian-security/pool/updates")
DEBIAN_COMPONENTS = ("main", "contrib", "non-free", "non-free-firmware")
Distribution = Literal["debian", "ubuntu"]
Resolution = Literal["fetched", "not_published", "unreachable", "matched_nothing", "no_archive"]

_DISTRIBUTIONS: dict[str, Distribution] = {"debian": "debian", "ubuntu": "ubuntu"}
_CHUNK = 1 << 20
_WHEEL_DATA = re.compile(r"^[^/]+\.data/(?:purelib|platlib)/(?P<rest>.+)$")


@dataclass(frozen=True)
class Recorded:
    algorithm: str
    value: str


@dataclass(frozen=True)
class Package:
    kind: SourceKind | None
    name: str
    version: str
    paths: frozenset[str]
    recorded: Mapping[str, Recorded] = field(default_factory=dict)
    distribution: Distribution | None = None
    architecture: str | None = None
    source_name: str | None = None
    site: str | None = None
    tags: frozenset[str] = frozenset()


@dataclass(frozen=True)
class Member:
    name: str
    digest: Digest


@dataclass(frozen=True)
class Fetched:
    source: FrozenSource
    file: Path
    members: dict[str, Member] = field(default_factory=dict)


@dataclass(frozen=True)
class Resolved:
    package: Package
    resolution: Resolution
    fetched: Fetched | None = None


class _PypiFile(ArchiveResponse):
    filename: str
    packagetype: str
    url: str
    size: int
    digests: dict[str, str]


class _PypiRelease(ArchiveResponse):
    urls: tuple[_PypiFile, ...] = ()


_DOCUMENT = TypeAdapter(dict[str, Any])


def real(path: str) -> str:
    return os.path.realpath(path)


def sbom_packages(sboms: Iterable[Path]) -> tuple[Package, ...]:
    packages: dict[tuple[str, ...], Package] = {}
    for sbom in sboms:
        document = _DOCUMENT.validate_json(sbom.read_bytes())
        distro = document.get("distro")
        distribution = _DISTRIBUTIONS.get(str(distro.get("id") or "")) if isinstance(distro, dict) else None
        for artifact in document.get("artifacts") or ():
            package = _package(artifact, distribution)
            if package is not None:
                key = (package.kind or "", package.name, package.version, package.site or package.architecture or "")
                packages.setdefault(key, package)
    return tuple(packages[key] for key in sorted(packages))


def sbom_listed(sboms: Iterable[Path]) -> tuple[str, ...]:
    listed: set[str] = set()
    for sbom in sboms:
        document = _DOCUMENT.validate_json(sbom.read_bytes())
        for entry in document.get("files") or ():
            location = entry.get("location") if isinstance(entry, dict) else None
            path = location.get("path") if isinstance(location, dict) else None
            if isinstance(path, str) and path:
                listed.add("/" + path.lstrip("/"))
    return tuple(sorted(listed))


def _package(artifact: Any, distribution: Distribution | None) -> Package | None:
    if not isinstance(artifact, dict):
        return None
    metadata = artifact.get("metadata")
    name, version = str(artifact.get("name") or ""), str(artifact.get("version") or "")
    if not isinstance(metadata, dict) or not name:
        return None
    listed = [one for one in metadata.get("files") or () if isinstance(one, dict) and isinstance(one.get("path"), str)]
    site = _site(artifact) if artifact.get("type") == "python" else None
    files: dict[str, Recorded | None] = {}
    for one in listed:
        path = os.path.normpath(f"{site}/{one['path']}") if site is not None else one["path"]
        if not path.startswith("/"):
            continue
        digest = one.get("digest")
        recorded = None
        if isinstance(digest, dict) and digest.get("algorithm") and digest.get("value"):
            recorded = Recorded(algorithm=str(digest["algorithm"]), value=str(digest["value"]))
        files.setdefault(real(path), recorded)
    if not files:
        return None
    paths = frozenset(files)
    recorded_digests = {path: digest for path, digest in files.items() if digest is not None}
    if artifact.get("type") == "deb" and isinstance(metadata.get("package"), str) and distribution is not None:
        return Package(
            kind="deb",
            name=str(metadata["package"]),
            version=str(metadata.get("version") or version),
            paths=paths,
            recorded=recorded_digests,
            distribution=distribution,
            architecture=str(metadata.get("architecture") or ""),
            source_name=str(metadata.get("source") or metadata["package"]).split(" ", 1)[0],
        )
    if site is not None and version:
        return Package(
            kind="wheel",
            name=name,
            version=version,
            paths=paths,
            recorded=recorded_digests,
            site=site,
            tags=_installed_tags(site, artifact),
        )
    return Package(kind=None, name=name, version=version, paths=paths, recorded=recorded_digests)


def _site(artifact: dict[str, Any]) -> str | None:
    for location in artifact.get("locations") or ():
        path = location.get("path") if isinstance(location, dict) else None
        if isinstance(path, str) and ".dist-info/" in path:
            distinfo = path.split(".dist-info/", 1)[0]
            return "/" + str(PurePosixPath(distinfo).parent).lstrip("/")
    return None


def _installed_tags(site: str, artifact: dict[str, Any]) -> frozenset[str]:
    for location in artifact.get("locations") or ():
        path = location.get("path") if isinstance(location, dict) else None
        if isinstance(path, str) and ".dist-info/" in path:
            wheel = Path("/" + path.split(".dist-info/", 1)[0].lstrip("/") + ".dist-info") / "WHEEL"
            try:
                lines = wheel.read_text(errors="replace").splitlines()
            except OSError:
                return frozenset()
            return frozenset(line.split(":", 1)[1].strip() for line in lines if line.startswith("Tag:"))
    return frozenset()


def wheel_tags(filename: str) -> frozenset[str]:
    parts = filename.removesuffix(".whl").split("-")
    if len(parts) < 5:
        return frozenset()
    pythons, abis, platforms = parts[-3].split("."), parts[-2].split("."), parts[-1].split(".")
    return frozenset(f"{one}-{abi}-{platform}" for one in pythons for abi in abis for platform in platforms)


def resolve(
    package: Package,
    wanted: Mapping[str, Digest],
    archive: Archive,
    scratch: Path,
    *,
    architecture: str,
) -> Resolved:
    if package.kind is None:
        return Resolved(package, "no_archive")
    wanted_here = {path: digest for path, digest in wanted.items() if path in package.paths}
    candidates = _debs(package, archive, architecture) if package.kind == "deb" else _wheels(package, archive)
    best: Fetched | None = None
    try:
        for candidate in candidates:
            fetched = _fetch(candidate, archive, scratch / _key(package))
            if fetched is None:
                continue
            matched = _matched(package, fetched, wanted_here, fetched.file.parent)
            if best is None or len(matched.members) > len(best.members):
                if best is not None:
                    best.file.unlink(missing_ok=True)
                best = matched
            else:
                matched.file.unlink(missing_ok=True)
            if package.kind == "deb" or len(best.members) == len(wanted_here):
                break
    except NotPublishedError:
        if best is None:
            return Resolved(package, "not_published")
    except (ArchiveUnreachableError, ValidationError):
        if best is not None:
            best.file.unlink(missing_ok=True)
        return Resolved(package, "unreachable")
    if best is None:
        return Resolved(package, "not_published")
    if not best.members:
        best.file.unlink(missing_ok=True)
        return Resolved(package, "matched_nothing")
    return Resolved(package, "fetched", best)


@dataclass(frozen=True)
class _Candidate:
    source: FrozenSource | None
    url: str
    kind: SourceKind
    name: str
    version: str
    sha1: str | None = None


def _debs(package: Package, archive: Archive, architecture: str) -> Iterator[_Candidate]:
    if package.distribution == "ubuntu":
        found = launchpad_package(package.name, package.version, architecture, archive)
        source = FrozenSource(
            kind="deb", name=package.name, version=package.version, url=found.url, digest=found.sha256, size=found.size
        )
        yield _Candidate(source=source, url=found.url, kind="deb", name=package.name, version=package.version)
        return
    source_name = package.source_name or package.name
    prefix = source_name[:4] if source_name.startswith("lib") else source_name[:1]
    filename = quote(f"{package.name}_{package.version.split(':', 1)[-1]}_{package.architecture}.deb")
    for pool in DEBIAN_POOLS:
        for component in DEBIAN_COMPONENTS:
            url = f"{DEBIAN}/{pool}/{component}/{prefix}/{source_name}/{filename}"
            yield _Candidate(source=None, url=url, kind="deb", name=package.name, version=package.version)
    body = archive.get(f"{SNAPSHOT}/mr/binary/{quote(package.name)}/{quote(package.version)}/binfiles?fileinfo=1")
    if body is None:
        raise NotPublishedError(package.name)
    binfiles = SnapshotBinfiles.model_validate_json(body)
    for one in binfiles.result:
        if one.architecture in (package.architecture, "all"):
            yield _Candidate(
                source=None,
                url=f"{SNAPSHOT}/file/{one.hash}",
                kind="deb",
                name=package.name,
                version=package.version,
                sha1=one.hash,
            )


def _wheels(package: Package, archive: Archive) -> Iterator[_Candidate]:
    if not package.tags:
        return
    body = archive.get(f"{PYPI}/{quote(package.name)}/{quote(package.version)}/json")
    if body is None:
        raise NotPublishedError(package.name)
    release = _PypiRelease.model_validate_json(body)
    for one in sorted(release.urls, key=lambda file: file.filename):
        sha256 = one.digests.get("sha256", "")
        if one.packagetype != "bdist_wheel" or not wheel_tags(one.filename) & package.tags:
            continue
        if not re.fullmatch(r"[0-9a-f]{64}", sha256) or one.size < 1:
            continue
        source = FrozenSource(
            kind="wheel",
            name=package.name,
            version=package.version,
            url=one.url,
            digest=Digest(f"sha256:{sha256}"),
            size=one.size,
        )
        yield _Candidate(source=source, url=one.url, kind="wheel", name=package.name, version=package.version)


def _key(package: Package) -> str:
    named = "\0".join((package.kind or "", package.name, package.version, package.site or package.architecture or ""))
    return hashlib.sha256(named.encode()).hexdigest()


def _fetch(candidate: _Candidate, archive: Archive, scratch: Path) -> Fetched | None:
    scratch.mkdir(parents=True, exist_ok=True)
    target = scratch / hashlib.sha256(candidate.url.encode()).hexdigest()
    if not archive.download(candidate.url, target):
        return None
    if candidate.sha1 is not None and sha1_of(target) != candidate.sha1:
        target.unlink(missing_ok=True)
        raise ArchiveUnreachableError(f"{candidate.url}: the file does not have the digest the archive names")
    digest, size = digest_file(target), target.stat().st_size
    if candidate.source is not None and (digest != candidate.source.digest or size != candidate.source.size):
        target.unlink(missing_ok=True)
        raise ArchiveUnreachableError(f"{candidate.url}: the file does not have the digest the archive names")
    source = candidate.source or FrozenSource(
        kind=candidate.kind, name=candidate.name, version=candidate.version, url=candidate.url, digest=digest, size=size
    )
    return Fetched(source=source, file=target)


def _matched(package: Package, fetched: Fetched, wanted: Mapping[str, Digest], scratch: Path) -> Fetched:
    members: dict[str, Member] = {}
    for name, installed, digest in members_of(fetched.source.kind, fetched.file, scratch, site=package.site):
        if wanted.get(installed) == digest:
            members.setdefault(installed, Member(name=name, digest=digest))
    return Fetched(source=fetched.source, file=fetched.file, members=members)


def members_of(kind: SourceKind, file: Path, scratch: Path, *, site: str | None) -> Iterator[tuple[str, str, Digest]]:
    if kind == "wheel":
        if site is None:
            return
        with zipfile.ZipFile(file) as wheel:
            for info in wheel.infolist():
                if info.is_dir():
                    continue
                inside = _WHEEL_DATA.match(info.filename)
                relative = inside["rest"] if inside else info.filename
                with wheel.open(info) as handle:
                    yield info.filename, real(os.path.normpath(f"{site}/{relative}")), _digest(handle)
        return
    work = scratch / f"{file.name}.unpacked"
    work.mkdir(parents=True, exist_ok=True)
    try:
        tree = data_tree(file, work)
        with tarfile.open(tree) as tar:
            for member in tar:
                if not member.isfile():
                    continue
                extracted = tar.extractfile(member)
                if extracted is None:
                    continue
                with extracted:
                    path = "/" + member.name.removeprefix("./").lstrip("/")
                    yield member.name, real(path), _digest(extracted)
    finally:
        for leftover in work.iterdir():
            leftover.unlink(missing_ok=True)
        work.rmdir()


def _digest(handle: Any) -> Digest:
    hasher = hashlib.sha256()
    while chunk := handle.read(_CHUNK):
        hasher.update(chunk)
    return Digest(f"sha256:{hasher.hexdigest()}")


def unpacked(kind: SourceKind, file: Path, wanted: Iterable[str], scratch: Path) -> Iterator[tuple[str, bytes]]:
    names = set(wanted)
    if kind == "wheel":
        with zipfile.ZipFile(file) as wheel:
            for name in sorted(names):
                try:
                    yield name, wheel.read(name)
                except KeyError as exc:
                    raise ReePreconditionError(f"{file.name} holds no {name}") from exc
        return
    work = scratch / f"{file.name}.unpacked"
    work.mkdir(parents=True, exist_ok=True)
    try:
        tree = data_tree(file, work)
        found: set[str] = set()
        with tarfile.open(tree) as tar:
            for member in tar:
                if member.name in names and member.isfile():
                    handle = tar.extractfile(member)
                    if handle is not None:
                        with handle:
                            found.add(member.name)
                            yield member.name, handle.read()
        if missing := names - found:
            raise ReePreconditionError(f"{file.name} holds no {min(missing)}")
    finally:
        for leftover in work.iterdir():
            leftover.unlink(missing_ok=True)
        work.rmdir()
