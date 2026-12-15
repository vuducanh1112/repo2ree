from __future__ import annotations

import gzip
import hashlib
import lzma
import re
import shutil
import tarfile
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import IO, Protocol
from urllib.parse import quote, urlencode

from pydantic import BaseModel, ConfigDict, TypeAdapter, ValidationError

from repo2ree_core.digests import digest_file
from repo2ree_core.domain.ree.transitions import ReePreconditionError
from repo2ree_core.freezing import cpio
from repo2ree_core.persistence.files import publish_atomic, staging_path
from repo2ree_core.processes import run_tool
from repo2ree_protocol.tools import ToolRun, resolve_tool
from repo2ree_ree.environment import ObservedKernel
from repo2ree_ree.frozen import (
    KernelArchitecture,
    KernelLookup,
    KernelPackage,
    PublishedKernel,
    UnpublishedKernel,
    UnpublishedReason,
)
from repo2ree_ree.primitives import Digest
from repo2ree_ree.receipt import FrozenArch

LAUNCHPAD = "https://api.launchpad.net/devel/ubuntu/+archive/primary"
SNAPSHOT = "https://snapshot.debian.org"
MODULES_DIRECTORY = "frozen-modules"
REACHING_THE_WORKSPACE = ("virtio_pci", "virtio_net", "9pnet_virtio", "9p")
ARCHITECTURES: dict[FrozenArch, KernelArchitecture] = {"x86_64": "amd64", "aarch64": "arm64"}

_UBUNTU_RELEASE = re.compile(r"^(?P<abi>\d+\.\d+\.\d+-\d+)-[a-z0-9-]+$")
_UBUNTU_UPLOAD = re.compile(r"#(?P<upload>\d+)(?P<backport>~[0-9A-Za-z.+]+)?-Ubuntu\b")
_DEBIAN_PACKAGE = re.compile(r"\bDebian (?P<version>\d[0-9A-Za-z.+~:-]*)")
_DEPENDS = re.compile(rb"(?:^|\0)depends=([^\0]*)\0")
_MODULE = re.compile(
    r"^(?:usr/)?lib/modules/(?P<release>[^/]+)/kernel/.+/(?P<name>[^/]+)\.ko(?P<compression>\.zst|\.xz|\.gz)?$"
)
_CHUNK = 1 << 20


class ArchiveUnreachableError(Exception):
    pass


class Archive(Protocol):
    def get(self, url: str) -> bytes | None: ...

    def download(self, url: str, target: Path) -> bool: ...


class CurlArchive:
    def get(self, url: str) -> bytes | None:
        ran = _curl(["-fsSL", "--retry", "3", url], timeout=120)
        if ran.returncode == 22:
            return None
        if ran.returncode != 0:
            raise ArchiveUnreachableError(f"{url}: {ran.err.strip() or ran.returncode}")
        return ran.stdout

    def download(self, url: str, target: Path) -> bool:
        ran = _curl(["-fsSL", "--retry", "3", "-o", str(target), url], timeout=3600)
        if ran.returncode == 22:
            target.unlink(missing_ok=True)
            return False
        if ran.returncode != 0:
            raise ArchiveUnreachableError(f"{url}: {ran.err.strip() or ran.returncode}")
        return True


def _curl(arguments: list[str], *, timeout: float) -> ToolRun:
    try:
        return run_tool([resolve_tool("curl"), *arguments], timeout=timeout)
    except OSError as exc:
        raise ArchiveUnreachableError(f"curl cannot run here: {exc}") from exc


class ArchiveResponse(BaseModel):
    model_config = ConfigDict(extra="ignore", frozen=True)


class _Publication(ArchiveResponse):
    self_link: str
    binary_package_version: str
    distro_arch_series_link: str
    date_removed: str | None = None


class _Publications(ArchiveResponse):
    entries: tuple[_Publication, ...] = ()
    next_collection_link: str | None = None


class _PublishedFile(ArchiveResponse):
    url: str
    sha256: str
    size: int


class _SnapshotVersion(ArchiveResponse):
    binary_version: str


class _SnapshotVersions(ArchiveResponse):
    result: tuple[_SnapshotVersion, ...] = ()


class SnapshotBinfile(ArchiveResponse):
    architecture: str
    hash: str


class _SnapshotFile(ArchiveResponse):
    name: str
    size: int


class SnapshotBinfiles(ArchiveResponse):
    result: tuple[SnapshotBinfile, ...] = ()
    fileinfo: dict[str, tuple[_SnapshotFile, ...]] = {}


_PUBLISHED_FILES = TypeAdapter(tuple[_PublishedFile, ...])


class NotPublishedError(Exception):
    pass


def steps_kernel(observed: Iterable[ObservedKernel | None]) -> ObservedKernel | None:
    kernels = {(kernel.release, kernel.version): kernel for kernel in observed if kernel is not None}
    if len(kernels) > 1:
        told = ", ".join(sorted(release for release, _ in kernels))
        raise ReePreconditionError(f"the steps ran on different kernels ({told}): freeze steps that ran on one")
    return next(iter(kernels.values()), None)


def lookup_kernel(kernel: ObservedKernel | None, arch: FrozenArch, archive: Archive, scratch: Path) -> KernelLookup:
    if kernel is None or kernel.version is None:
        release = kernel.release if kernel is not None else None
        return UnpublishedKernel(release=release, reason="not_observed")
    try:
        packages = _ubuntu(kernel, arch, archive)
        if packages is not None:
            return _published(kernel, arch, "ubuntu", packages)
        packages = _debian(kernel, arch, archive, scratch)
        if packages is not None:
            return _published(kernel, arch, "debian", packages)
    except NotPublishedError:
        return _unpublished(kernel, "not_published")
    except (ArchiveUnreachableError, ValidationError):
        return _unpublished(kernel, "archive_unreachable")
    return _unpublished(kernel, "unknown_distribution")


def _published(
    kernel: ObservedKernel, arch: FrozenArch, distribution: str, packages: tuple[KernelPackage, ...]
) -> PublishedKernel:
    return PublishedKernel.model_validate(
        {
            "release": kernel.release,
            "version": kernel.version,
            "distribution": distribution,
            "architecture": ARCHITECTURES[arch],
            "packages": packages,
        }
    )


def _unpublished(kernel: ObservedKernel, reason: UnpublishedReason) -> UnpublishedKernel:
    return UnpublishedKernel(release=kernel.release, version=kernel.version, reason=reason)


def _ubuntu(kernel: ObservedKernel, arch: FrozenArch, archive: Archive) -> tuple[KernelPackage, ...] | None:
    release = _UBUNTU_RELEASE.match(kernel.release)
    upload = _UBUNTU_UPLOAD.search(kernel.version or "")
    if release is None or upload is None:
        return None
    version = f"{release['abi']}.{upload['upload']}{upload['backport'] or ''}"
    names = (f"linux-image-unsigned-{kernel.release}", f"linux-modules-{kernel.release}")
    return tuple(launchpad_package(name, version, ARCHITECTURES[arch], archive) for name in names)


def launchpad_package(name: str, version: str, architecture: str, archive: Archive) -> KernelPackage:
    query = urlencode({"ws.op": "getPublishedBinaries", "binary_name": name, "exact_match": "true"})
    link: str | None = f"{LAUNCHPAD}?{query}"
    while link is not None:
        body = archive.get(link)
        if body is None:
            raise NotPublishedError(name)
        page = _Publications.model_validate_json(body)
        for publication in page.entries:
            series = publication.distro_arch_series_link.rstrip("/").rsplit("/", 1)[-1]
            held = publication.date_removed is None
            if held and series == architecture and publication.binary_package_version == version:
                return _launchpad_file(name, version, publication, archive)
        link = page.next_collection_link
    raise NotPublishedError(name)


def _launchpad_file(name: str, version: str, publication: _Publication, archive: Archive) -> KernelPackage:
    body = archive.get(f"{publication.self_link}?ws.op=binaryFileUrls&include_meta=true")
    if body is None:
        raise NotPublishedError(name)
    files = [one for one in _files(body) if one.url.endswith(".deb")]
    if len(files) != 1:
        raise NotPublishedError(name)
    one = files[0]
    return KernelPackage(name=name, version=version, url=one.url, sha256=Digest(f"sha256:{one.sha256}"), size=one.size)


def _files(body: bytes) -> tuple[_PublishedFile, ...]:
    return _PUBLISHED_FILES.validate_json(body)


def _debian(
    kernel: ObservedKernel, arch: FrozenArch, archive: Archive, scratch: Path
) -> tuple[KernelPackage, ...] | None:
    found = _DEBIAN_PACKAGE.search(kernel.version or "")
    if found is None:
        return None
    name, version = f"linux-image-{kernel.release}", found["version"]
    listed = archive.get(f"{SNAPSHOT}/mr/binary/{quote(name)}/")
    if listed is None or version not in {
        one.binary_version for one in _SnapshotVersions.model_validate_json(listed).result
    }:
        raise NotPublishedError(name)
    body = archive.get(f"{SNAPSHOT}/mr/binary/{quote(name)}/{quote(version)}/binfiles?fileinfo=1")
    if body is None:
        raise NotPublishedError(name)
    binfiles = SnapshotBinfiles.model_validate_json(body)
    sha1 = next((one.hash for one in binfiles.result if one.architecture == ARCHITECTURES[arch]), None)
    if sha1 is None:
        raise NotPublishedError(name)
    url = f"{SNAPSHOT}/file/{sha1}"
    scratch.mkdir(parents=True, exist_ok=True)
    fetched = scratch / f"{sha1}.deb"
    try:
        if not archive.download(url, fetched):
            raise NotPublishedError(name)
        if sha1_of(fetched) != sha1:
            raise ArchiveUnreachableError(f"{url}: the file does not have the digest the archive names")
        package = KernelPackage(
            name=name, version=version, url=url, sha256=digest_file(fetched), size=fetched.stat().st_size
        )
    finally:
        fetched.unlink(missing_ok=True)
    return (package,)


def sha1_of(path: Path) -> str:
    digest = hashlib.sha1()  # noqa: S324
    with path.open("rb") as handle:
        while chunk := handle.read(_CHUNK):
            digest.update(chunk)
    return digest.hexdigest()


@dataclass(frozen=True)
class BootKernel:
    image: Path
    modules: Path


def boot_kernel(kernel: PublishedKernel, directory: Path, archive: Archive) -> BootKernel:
    key = hashlib.sha256("".join(package.sha256 for package in kernel.packages).encode()).hexdigest()
    image, modules = directory / f"kernel-{key}", directory / f"kernel-{key}.modules.cpio"
    if image.is_file() and modules.is_file():
        return BootKernel(image=image, modules=modules)
    directory.mkdir(parents=True, exist_ok=True)
    work = directory / f"kernel-{key}.unpacked"
    shutil.rmtree(work, ignore_errors=True)
    work.mkdir()
    try:
        trees = [data_tree(_fetched(package, directory, archive), work) for package in kernel.packages]
        unpacked = _Unpacked.of(trees, kernel.release)
        _write_image(unpacked.image(kernel.release), image)
        _write_modules(unpacked, modules)
    finally:
        shutil.rmtree(work, ignore_errors=True)
    return BootKernel(image=image, modules=modules)


def _fetched(package: KernelPackage, directory: Path, archive: Archive) -> Path:
    held = directory / f"{package.sha256.removeprefix('sha256:')}.deb"
    if held.is_file() and digest_file(held) == package.sha256:
        return held
    staged = staging_path(held)
    try:
        if not archive.download(package.url, staged):
            raise ReePreconditionError(f"{package.url} no longer holds the kernel package {package.name}")
        if digest_file(staged) != package.sha256 or staged.stat().st_size != package.size:
            raise ReePreconditionError(f"{package.name} from {package.url} is not the package the freeze named")
        publish_atomic(staged, held)
    except ArchiveUnreachableError as exc:
        raise ReePreconditionError(f"cannot fetch the kernel package {package.name}: {exc}") from exc
    finally:
        staged.unlink(missing_ok=True)
    return held


def data_tree(deb: Path, work: Path) -> Path:
    with deb.open("rb") as handle:
        if handle.read(8) != b"!<arch>\n":
            raise ReePreconditionError(f"{deb.name} is not a Debian package")
        while header := handle.read(60):
            name = header[:16].decode().strip().rstrip("/")
            size = int(header[48:58].decode().strip())
            if name.startswith("data.tar"):
                return _decompressed_tar(handle, size, name, work / f"{deb.stem}.tar")
            handle.seek(size + size % 2, 1)
    raise ReePreconditionError(f"{deb.name} holds no files")


def _decompressed_tar(handle: IO[bytes], size: int, name: str, target: Path) -> Path:
    packed = target.with_suffix(".packed")
    with packed.open("wb") as out:
        _copy(handle, out, size)
    if name.endswith(".zst"):
        with target.open("wb") as out:
            ran = run_tool([resolve_tool("zstd"), "-dcq", str(packed)], stdout=out, timeout=1800)
        if ran.returncode != 0:
            raise ReePreconditionError(f"cannot unpack the package: {ran.err.strip()}")
    elif name.endswith(".xz"):
        with lzma.open(packed, "rb") as source, target.open("wb") as out:
            shutil.copyfileobj(source, out, _CHUNK)
    elif name.endswith(".gz"):
        with gzip.open(packed, "rb") as source, target.open("wb") as out:
            shutil.copyfileobj(source, out, _CHUNK)
    else:
        packed.replace(target)
        return target
    packed.unlink()
    return target


def _copy(source: IO[bytes], out: IO[bytes], size: int) -> None:
    left = size
    while left:
        chunk = source.read(min(left, _CHUNK))
        if not chunk:
            raise ReePreconditionError("the package ends early")
        out.write(chunk)
        left -= len(chunk)


@dataclass(frozen=True)
class _Unpacked:
    trees: tuple[Path, ...]
    images: dict[str, tuple[Path, str]]
    modules: dict[str, tuple[Path, str, str]]
    builtin: frozenset[str]

    @classmethod
    def of(cls, trees: Sequence[Path], release: str) -> _Unpacked:
        images: dict[str, tuple[Path, str]] = {}
        modules: dict[str, tuple[Path, str, str]] = {}
        builtin: set[str] = set()
        for tree in trees:
            with tarfile.open(tree) as tar:
                for member in tar:
                    path = member.name.removeprefix("./")
                    if path == f"boot/vmlinuz-{release}" and member.isfile():
                        images[release] = (tree, member.name)
                    elif (found := _MODULE.match(path)) and found["release"] == release:
                        modules[_module_name(found["name"])] = (tree, member.name, found["compression"] or "")
                    elif path.endswith(f"lib/modules/{release}/modules.builtin") and member.isfile():
                        builtin.update(_builtin(tar, member))
        return cls(tuple(trees), images, modules, frozenset(builtin))

    def image(self, release: str) -> bytes:
        if release not in self.images:
            raise ReePreconditionError(f"the kernel packages hold no image of {release}")
        return _read(*self.images[release])

    def module(self, name: str) -> bytes:
        tree, member, compression = self.modules[name]
        data = _read(tree, member)
        if compression == ".zst":
            ran = run_tool([resolve_tool("zstd"), "-dcq"], stdin=data, timeout=120)
            if ran.returncode != 0:
                raise ReePreconditionError(f"cannot unpack the module {name}: {ran.err.strip()}")
            return ran.stdout
        if compression == ".xz":
            return lzma.decompress(data)
        if compression == ".gz":
            return gzip.decompress(data)
        return data


def _module_name(name: str) -> str:
    return name.replace("-", "_")


def _builtin(tar: tarfile.TarFile, member: tarfile.TarInfo) -> set[str]:
    handle = tar.extractfile(member)
    if handle is None:
        return set()
    with handle:
        lines = handle.read().decode(errors="replace").splitlines()
    return {_module_name(PurePosixPath(line).name.split(".ko")[0]) for line in lines if line.strip()}


def _read(tree: Path, member: str) -> bytes:
    with tarfile.open(tree) as tar:
        handle = tar.extractfile(member)
        if handle is None:
            raise ReePreconditionError(f"the kernel package holds no file at {member}")
        with handle:
            return handle.read()


def _write_image(data: bytes, target: Path) -> None:
    if data[:2] == b"\x1f\x8b":
        data = gzip.decompress(data)
    staged = staging_path(target)
    staged.write_bytes(data)
    publish_atomic(staged, target)


def load_order(unpacked: _Unpacked) -> tuple[tuple[str, bytes], ...]:
    loaded: dict[str, bytes] = {}

    def visit(name: str, path: tuple[str, ...]) -> None:
        if name in loaded or name in unpacked.builtin:
            return
        if name in path:
            raise ReePreconditionError(f"the kernel's modules depend on each other in a circle: {name}")
        if name not in unpacked.modules:
            raise ReePreconditionError(f"the kernel has no {name} module to reach the workspace with")
        data = unpacked.module(name)
        found = _DEPENDS.search(data)
        for dependency in found.group(1).decode().split(",") if found else ():
            if dependency:
                visit(_module_name(dependency), (*path, name))
        loaded[name] = data

    for root in REACHING_THE_WORKSPACE:
        visit(root, ())
    return tuple(loaded.items())


def _write_modules(unpacked: _Unpacked, target: Path) -> None:
    ordered = load_order(unpacked)
    staged = staging_path(target)
    with staged.open("wb") as out:
        cpio.directory(out, MODULES_DIRECTORY, inode=1)
        for inode, (name, data) in enumerate(ordered, start=2):
            cpio.file(out, f"{MODULES_DIRECTORY}/{name}.ko", data, inode=inode)
        order = "".join(f"{name}\n" for name, _ in ordered).encode()
        cpio.file(out, f"{MODULES_DIRECTORY}/order", order, inode=len(ordered) + 2)
        cpio.trailer(out)
    publish_atomic(staged, target)
