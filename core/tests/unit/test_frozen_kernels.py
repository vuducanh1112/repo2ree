from __future__ import annotations

import gzip
import hashlib
import io
import json
import lzma
import stat
import tarfile
from dataclasses import dataclass, field
from pathlib import Path

import pytest

from repo2ree_core.domain.ree.transitions import ReePreconditionError
from repo2ree_core.freezing.kernels import (
    LAUNCHPAD,
    SNAPSHOT,
    ArchiveUnreachableError,
    boot_kernel,
    lookup_kernel,
    steps_kernel,
)
from repo2ree_ree.digest import digest_bytes
from repo2ree_ree.environment import ObservedKernel
from repo2ree_ree.frozen import KernelPackage, PublishedKernel, UnpublishedKernel
from repo2ree_ree.primitives import Digest

UBUNTU = ObservedKernel(
    release="7.0.0-48-generic",
    version="Linux version 7.0.0-48-generic (buildd@lcy02-amd64-070) (x86_64-linux-gnu-gcc 15.2.0) "
    "#48-Ubuntu SMP PREEMPT_DYNAMIC Wed Dec  2 13:12:37 UTC 2026",
)
DEBIAN = ObservedKernel(
    release="6.1.0-28-amd64",
    version="Linux version 6.1.0-28-amd64 (debian-kernel@lists.debian.org) (gcc-12 12.2.0) "
    "#1 SMP PREEMPT_DYNAMIC Debian 6.1.119-1 (2024-11-22)",
)


@dataclass
class FakeArchive:
    pages: dict[str, bytes] = field(default_factory=dict)
    files: dict[str, bytes] = field(default_factory=dict)
    asked: list[str] = field(default_factory=list)
    unreachable: bool = False

    def get(self, url: str) -> bytes | None:
        self.asked.append(url)
        if self.unreachable:
            raise ArchiveUnreachableError(url)
        return self.pages.get(url)

    def download(self, url: str, target: Path) -> bool:
        self.asked.append(url)
        if self.unreachable:
            raise ArchiveUnreachableError(url)
        if url not in self.files:
            return False
        target.write_bytes(self.files[url])
        return True


def _launchpad_query(name: str) -> str:
    return f"{LAUNCHPAD}?ws.op=getPublishedBinaries&binary_name={name}&exact_match=true"


def _publication(name: str, version: str, arch: str) -> dict[str, object]:
    return {
        "self_link": f"{LAUNCHPAD}/+binarypub/{name}-{arch}",
        "binary_package_version": version,
        "distro_arch_series_link": f"https://api.launchpad.net/devel/ubuntu/resolute/{arch}",
        "date_removed": None,
    }


def _ubuntu_archive() -> FakeArchive:
    archive = FakeArchive()
    for name in ("linux-image-unsigned-7.0.0-48-generic", "linux-modules-7.0.0-48-generic"):
        later = f"{_launchpad_query(name)}&ws.start=75"
        archive.pages[_launchpad_query(name)] = json.dumps(
            {"entries": [_publication(name, "7.0.0-48.48", "amd64v3")], "next_collection_link": later}
        ).encode()
        archive.pages[later] = json.dumps(
            {"entries": [_publication(name, "7.0.0-47.47", "amd64"), _publication(name, "7.0.0-48.48", "amd64")]}
        ).encode()
        url = f"https://launchpad.net/ubuntu/+archive/primary/+files/{name}_7.0.0-48.48_amd64.deb"
        meta = [{"url": url, "sha256": "ab" * 32, "size": 1234}]
        archive.pages[f"{LAUNCHPAD}/+binarypub/{name}-amd64?ws.op=binaryFileUrls&include_meta=true"] = json.dumps(
            meta
        ).encode()
    return archive


def test_an_ubuntu_kernel_is_looked_up_by_its_release_and_upload_on_its_architecture(tmp_path: Path) -> None:
    found = lookup_kernel(UBUNTU, "x86_64", _ubuntu_archive(), tmp_path)

    assert isinstance(found, PublishedKernel)
    assert (found.distribution, found.architecture, found.release) == ("ubuntu", "amd64", UBUNTU.release)
    assert [(one.name, one.version, one.size) for one in found.packages] == [
        ("linux-image-unsigned-7.0.0-48-generic", "7.0.0-48.48", 1234),
        ("linux-modules-7.0.0-48-generic", "7.0.0-48.48", 1234),
    ]
    assert found.packages[0].url.endswith("linux-image-unsigned-7.0.0-48-generic_7.0.0-48.48_amd64.deb")
    assert found.packages[0].sha256 == f"sha256:{'ab' * 32}"


def test_a_debian_kernel_is_looked_up_on_the_snapshot_and_its_digest_taken_from_the_file(tmp_path: Path) -> None:
    deb = b"a debian kernel package"
    sha1 = hashlib.sha1(deb).hexdigest()  # noqa: S324
    name, version = "linux-image-6.1.0-28-amd64", "6.1.119-1"
    archive = FakeArchive(
        pages={
            f"{SNAPSHOT}/mr/binary/{name}/": json.dumps({"result": [{"binary_version": version}]}).encode(),
            f"{SNAPSHOT}/mr/binary/{name}/{version}/binfiles?fileinfo=1": json.dumps(
                {
                    "result": [{"architecture": "arm64", "hash": "0" * 40}, {"architecture": "amd64", "hash": sha1}],
                    "fileinfo": {sha1: [{"name": f"{name}_{version}_amd64.deb", "size": len(deb)}]},
                }
            ).encode(),
        },
        files={f"{SNAPSHOT}/file/{sha1}": deb},
    )

    found = lookup_kernel(DEBIAN, "x86_64", archive, tmp_path / "scratch")

    assert isinstance(found, PublishedKernel)
    assert found.distribution == "debian"
    assert [(one.name, one.version, one.url, one.size) for one in found.packages] == [
        (name, version, f"{SNAPSHOT}/file/{sha1}", len(deb))
    ]
    assert found.packages[0].sha256 == digest_bytes(deb)
    assert not list((tmp_path / "scratch").iterdir())


@pytest.mark.parametrize(
    ("kernel", "archive", "reason"),
    [
        (None, FakeArchive(), "not_observed"),
        (ObservedKernel(release="7.0.0-48-generic"), FakeArchive(), "not_observed"),
        (
            ObservedKernel(release="6.12.104", version="Linux version 6.12.104 (nixbld@localhost) #1-NixOS"),
            FakeArchive(),
            "unknown_distribution",
        ),
        (
            UBUNTU,
            FakeArchive(pages={_launchpad_query("linux-image-unsigned-7.0.0-48-generic"): b'{"entries": []}'}),
            "not_published",
        ),
        (UBUNTU, FakeArchive(unreachable=True), "archive_unreachable"),
    ],
)
def test_a_kernel_that_cannot_be_looked_up_says_why(
    tmp_path: Path, kernel: ObservedKernel | None, archive: FakeArchive, reason: str
) -> None:
    found = lookup_kernel(kernel, "x86_64", archive, tmp_path)

    assert isinstance(found, UnpublishedKernel)
    assert found.reason == reason


def test_steps_that_ran_on_different_kernels_name_none() -> None:
    assert steps_kernel([UBUNTU, None, UBUNTU]) == UBUNTU
    assert steps_kernel([None]) is None
    with pytest.raises(ReePreconditionError, match="different kernels"):
        steps_kernel([UBUNTU, DEBIAN])


def _module(depends: str) -> bytes:
    return b"\x7fELF" + b"\0" * 8 + f"license=GPL\0depends={depends}\0vermagic=7.0.0\0".encode()


def _deb(files: dict[str, bytes]) -> bytes:
    tree = io.BytesIO()
    with tarfile.open(fileobj=tree, mode="w") as tar:
        for path, data in files.items():
            info = tarfile.TarInfo(f"./{path}")
            info.size = len(data)
            tar.addfile(info, io.BytesIO(data))
    members = [
        (b"debian-binary", b"2.0\n"),
        (b"control.tar.xz", lzma.compress(b"")),
        (b"data.tar.xz", lzma.compress(tree.getvalue())),
    ]
    out = io.BytesIO()
    out.write(b"!<arch>\n")
    for name, data in members:
        header = name.ljust(16) + b"0".ljust(12) + b"0".ljust(6) + b"0".ljust(6) + b"100644".ljust(8)
        out.write(header + str(len(data)).encode().ljust(10) + b"`\n" + data + b"\n" * (len(data) % 2))
    return out.getvalue()


def _cpio(data: bytes) -> dict[str, tuple[int, bytes]]:
    entries: dict[str, tuple[int, bytes]] = {}
    offset = 0
    while True:
        fields = [int(data[offset + 6 + 8 * index : offset + 14 + 8 * index], 16) for index in range(13)]
        start = offset + 110
        name = data[start : start + fields[11] - 1].decode()
        body = start + fields[11] + (-(start + fields[11]) % 4)
        if name == "TRAILER!!!":
            return entries
        entries[name] = (fields[1], data[body : body + fields[6]])
        offset = body + fields[6] + (-(body + fields[6]) % 4)


def _package(name: str, url: str, data: bytes) -> KernelPackage:
    return KernelPackage(name=name, version="7.0.0-48.48", url=url, sha256=digest_bytes(data), size=len(data))


def test_a_published_kernel_boots_with_its_image_and_the_modules_that_reach_the_workspace(tmp_path: Path) -> None:
    release = "7.0.0-48-generic"
    kernel_dir = f"usr/lib/modules/{release}"
    image_package = _deb({f"boot/vmlinuz-{release}": gzip.compress(b"the kernel image")})
    modules_package = _deb(
        {
            f"{kernel_dir}/modules.builtin": b"kernel/drivers/virtio/virtio_pci.ko\n",
            f"{kernel_dir}/kernel/fs/9p/9p.ko.xz": lzma.compress(_module("9pnet,netfs")),
            f"{kernel_dir}/kernel/net/9p/9pnet.ko.xz": lzma.compress(_module("")),
            f"{kernel_dir}/kernel/net/9p/9pnet_virtio.ko.xz": lzma.compress(_module("9pnet")),
            f"{kernel_dir}/kernel/fs/netfs/netfs.ko.xz": lzma.compress(_module("")),
            f"{kernel_dir}/kernel/drivers/net/virtio_net.ko": _module("net_failover"),
            f"{kernel_dir}/kernel/drivers/net/net_failover.ko": _module("failover"),
            f"{kernel_dir}/kernel/net/core/failover.ko": _module(""),
            f"{kernel_dir}/kernel/fs/unused/unused.ko": _module(""),
        }
    )
    archive = FakeArchive(
        files={"https://archive/image.deb": image_package, "https://archive/modules.deb": modules_package}
    )
    kernel = PublishedKernel(
        release=release,
        version=UBUNTU.version or "",
        distribution="ubuntu",
        architecture="amd64",
        packages=(
            KernelPackage(
                name="linux-image-unsigned-7.0.0-48-generic",
                version="7.0.0-48.48",
                url="https://archive/image.deb",
                sha256=digest_bytes(image_package),
                size=len(image_package),
            ),
            KernelPackage(
                name="linux-modules-7.0.0-48-generic",
                version="7.0.0-48.48",
                url="https://archive/modules.deb",
                sha256=digest_bytes(modules_package),
                size=len(modules_package),
            ),
        ),
    )

    booted = boot_kernel(kernel, tmp_path, archive)

    assert booted.image.read_bytes() == b"the kernel image"
    entries = _cpio(booted.modules.read_bytes())
    order = entries["frozen-modules/order"][1].decode().split()
    assert order == ["failover", "net_failover", "virtio_net", "9pnet", "9pnet_virtio", "netfs", "9p"]
    assert entries["frozen-modules/9p.ko"][1] == _module("9pnet,netfs")
    assert stat.S_ISDIR(entries["frozen-modules"][0])
    downloads = len(archive.asked)
    assert boot_kernel(kernel, tmp_path, archive) == booted
    assert len(archive.asked) == downloads


def test_a_kernel_package_that_is_not_the_one_the_freeze_named_is_refused(tmp_path: Path) -> None:
    archive = FakeArchive(files={"https://archive/image.deb": b"another package"})
    kernel = PublishedKernel(
        release="7.0.0-48-generic",
        version=UBUNTU.version or "",
        distribution="ubuntu",
        architecture="amd64",
        packages=(
            KernelPackage(
                name="linux-image-unsigned-7.0.0-48-generic",
                version="7.0.0-48.48",
                url="https://archive/image.deb",
                sha256=Digest(f"sha256:{'cd' * 32}"),
                size=15,
            ),
        ),
    )

    with pytest.raises(ReePreconditionError, match="not the package the freeze named"):
        boot_kernel(kernel, tmp_path, archive)
