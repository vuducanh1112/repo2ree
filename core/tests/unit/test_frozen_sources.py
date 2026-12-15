from __future__ import annotations

import hashlib
import io
import json
import lzma
import tarfile
import zipfile
from dataclasses import dataclass, field
from pathlib import Path

import pytest

from repo2ree_core.domain.ree.transitions import ReePreconditionError
from repo2ree_core.freezing.kernels import SNAPSHOT
from repo2ree_core.freezing.materialize import RootEntry, materialize
from repo2ree_core.freezing.packer import Frozen, freeze
from repo2ree_core.freezing.sources import DEBIAN, PYPI, wheel_tags
from repo2ree_ree.frozen import FrozenFile, RootManifest
from repo2ree_ree.tracing import AccessedFile, FileAccessListing


@dataclass
class FakeArchive:
    pages: dict[str, bytes] = field(default_factory=dict)
    files: dict[str, bytes] = field(default_factory=dict)
    asked: list[str] = field(default_factory=list)

    def get(self, url: str) -> bytes | None:
        self.asked.append(url)
        return self.pages.get(url)

    def download(self, url: str, target: Path) -> bool:
        self.asked.append(url)
        if url not in self.files:
            return False
        target.write_bytes(self.files[url])
        return True


def _ar_member(name: str, data: bytes) -> bytes:
    header = f"{name:<16}{0:<12}{0:<6}{0:<6}{100644:<8}{len(data):<10}`\n".encode()
    return header + data + (b"\n" if len(data) % 2 else b"")


def _deb(files: dict[str, bytes]) -> bytes:
    tree = io.BytesIO()
    with tarfile.open(fileobj=tree, mode="w") as tar:
        for name, data in files.items():
            info = tarfile.TarInfo(f"./{name.lstrip('/')}")
            info.size = len(data)
            tar.addfile(info, io.BytesIO(data))
    return (
        b"!<arch>\n" + _ar_member("debian-binary", b"2.0\n") + _ar_member("data.tar.xz", lzma.compress(tree.getvalue()))
    )


def _wheel(files: dict[str, bytes]) -> bytes:
    packed = io.BytesIO()
    with zipfile.ZipFile(packed, "w") as wheel:
        for name, data in files.items():
            wheel.writestr(name, data)
    return packed.getvalue()


def _read(*paths: Path) -> FileAccessListing:
    files = sorted(str(path) for path in paths)
    return FileAccessListing(accesses=tuple(AccessedFile(file=file, access="read", times=1) for file in files))


def _freeze(
    tmp_path: Path, listings: list[FileAccessListing] | None, sboms: list[Path], archive: FakeArchive
) -> Frozen:
    return freeze(
        listings,
        sboms,
        ree_root=tmp_path / "ree",
        archive=tmp_path / "root.tar",
        fetch=archive,
        scratch=tmp_path / "scratch",
        architecture="amd64",
    )


def _frozen(manifest: RootManifest, path: Path) -> FrozenFile:
    return next(frozen for frozen in manifest.files if frozen.path == str(path))


def _entries(entries: list[RootEntry]) -> dict[str, bytes | None]:
    return {entry.path: entry.data for entry in entries if entry.kind == "file"}


@pytest.fixture
def debian(tmp_path: Path) -> tuple[Path, Path, FakeArchive]:
    machine = tmp_path / "machine"
    (machine / "usr/lib/tool").mkdir(parents=True)
    core, extra, more = (machine / f"usr/lib/tool/{name}.txt" for name in ("core", "extra", "more"))
    core.write_text("core\n")
    extra.write_text("changed on this machine\n")
    more.write_text("more\n")
    deb = _deb({str(core): b"core\n", str(extra): b"extra\n", str(more): b"more\n"})
    sbom = tmp_path / "sbom.json"
    listed = [{"path": str(core)}, {"path": str(extra)}, {"path": str(more)}]
    package = {"package": "tool", "version": "1:1.0-1", "architecture": "amd64", "source": "tool", "files": listed}
    sbom.write_text(
        json.dumps(
            {
                "distro": {"id": "debian"},
                "artifacts": [{"name": "tool", "version": "1:1.0-1", "type": "deb", "metadata": package}],
            }
        )
    )
    archive = FakeArchive(files={f"{DEBIAN}/debian/pool/main/t/tool/tool_1.0-1_amd64.deb": deb})
    return machine, sbom, archive


def _used(machine: Path) -> list[FileAccessListing]:
    return [_read(machine / "usr/lib/tool/core.txt", machine / "usr/lib/tool/extra.txt")]


def test_a_used_file_whose_bytes_its_package_publishes_is_unpacked_from_it_and_the_rest_is_copied(
    tmp_path: Path, debian: tuple[Path, Path, FakeArchive]
) -> None:
    machine, sbom, archive = debian

    frozen = _freeze(tmp_path, _used(machine), [sbom], archive)

    manifest = frozen.manifest
    [source] = manifest.sources
    assert (source.kind, source.name, source.version) == ("deb", "tool", "1:1.0-1")
    assert source.url == f"{DEBIAN}/debian/pool/main/t/tool/tool_1.0-1_amd64.deb"
    core = _frozen(manifest, machine / "usr/lib/tool/core.txt")
    assert core.source == source.digest
    assert core.member == f"./{str(machine / 'usr/lib/tool/core.txt').lstrip('/')}"
    extra = _frozen(manifest, machine / "usr/lib/tool/extra.txt")
    assert extra.reasons == ("accessed",)
    assert extra.source is None
    more = _frozen(manifest, machine / "usr/lib/tool/more.txt")
    assert (more.reasons, more.source) == (("package",), source.digest)
    with tarfile.open(tmp_path / "root.tar") as tar:
        names = set(tar.getnames())
    assert names == {f"sources/{source.digest.removeprefix('sha256:')}", f"copied/{str(extra.path).lstrip('/')}"}
    assert [one.resolution for one in frozen.resolved] == ["fetched"]


def test_a_package_file_the_steps_did_not_use_is_completed_only_from_its_source(
    tmp_path: Path, debian: tuple[Path, Path, FakeArchive]
) -> None:
    machine, sbom, archive = debian

    unpublished = _freeze(tmp_path, [_read(machine / "usr/lib/tool/core.txt")], [sbom], FakeArchive()).manifest
    published = _freeze(tmp_path, [_read(machine / "usr/lib/tool/core.txt")], [sbom], archive).manifest

    assert {frozen.path for frozen in unpublished.files if frozen.kind == "file"} == {
        str(machine / "usr/lib/tool/core.txt")
    }
    assert {frozen.path for frozen in published.files if frozen.kind == "file"} == {
        str(machine / "usr/lib/tool/core.txt"),
        str(machine / "usr/lib/tool/more.txt"),
    }


def test_a_frozen_root_is_unpacked_again_from_what_the_ree_holds(
    tmp_path: Path, debian: tuple[Path, Path, FakeArchive]
) -> None:
    machine, sbom, archive = debian
    manifest = _freeze(tmp_path, _used(machine), [sbom], archive).manifest

    entries = list(materialize(manifest, tmp_path / "root.tar", FakeArchive(), tmp_path / "work"))

    files = _entries(entries)
    root = str(machine).lstrip("/")
    assert files == {
        f"{root}/usr/lib/tool/core.txt": b"core\n",
        f"{root}/usr/lib/tool/extra.txt": b"changed on this machine\n",
        f"{root}/usr/lib/tool/more.txt": b"more\n",
    }
    kinds = [entry.kind for entry in entries]
    assert kinds == sorted(kinds, key=["directory", "symlink", "file"].index)


def test_a_frozen_root_without_its_archive_is_fetched_from_the_sources_unless_files_were_copied(
    tmp_path: Path, debian: tuple[Path, Path, FakeArchive]
) -> None:
    machine, sbom, archive = debian
    (machine / "usr/lib/tool/extra.txt").write_text("extra\n")
    manifest = _freeze(tmp_path, [_read(machine / "usr/lib/tool/core.txt")], [sbom], archive).manifest
    assert all(frozen.source is not None for frozen in manifest.files if frozen.kind == "file")

    files = _entries(list(materialize(manifest, None, archive, tmp_path / "work")))

    assert sorted(files.values(), key=str) == [b"core\n", b"extra\n", b"more\n"]
    copied = manifest.model_copy(
        update={"files": tuple(frozen.model_copy(update={"source": None, "member": None}) for frozen in manifest.files)}
    )
    with pytest.raises(ReePreconditionError, match="copied from the author's machine"):
        list(materialize(copied, None, archive, tmp_path / "work"))


def test_a_source_that_no_longer_has_the_bytes_the_freeze_named_is_refused(
    tmp_path: Path, debian: tuple[Path, Path, FakeArchive]
) -> None:
    machine, sbom, archive = debian
    (machine / "usr/lib/tool/extra.txt").write_text("extra\n")
    manifest = _freeze(tmp_path, [_read(machine / "usr/lib/tool/core.txt")], [sbom], archive).manifest
    replaced = FakeArchive(files=dict.fromkeys(archive.files, b"!<arch>\nsomething else"))

    with pytest.raises(ReePreconditionError, match="not the package the freeze named"):
        list(materialize(manifest, None, replaced, tmp_path / "work"))


def test_a_package_gone_from_the_pool_is_fetched_from_the_snapshot_by_its_sha1(
    tmp_path: Path, debian: tuple[Path, Path, FakeArchive]
) -> None:
    machine, sbom, archive = debian
    [(url, deb)] = archive.files.items()
    sha1 = hashlib.sha1(deb).hexdigest()  # noqa: S324
    binfiles = {"result": [{"architecture": "amd64", "hash": sha1}], "fileinfo": {}}
    moved = FakeArchive(
        pages={f"{SNAPSHOT}/mr/binary/tool/1%3A1.0-1/binfiles?fileinfo=1": json.dumps(binfiles).encode()},
        files={f"{SNAPSHOT}/file/{sha1}": deb},
    )

    manifest = _freeze(tmp_path, [_read(machine / "usr/lib/tool/core.txt")], [sbom], moved).manifest

    assert [source.url for source in manifest.sources] == [f"{SNAPSHOT}/file/{sha1}"]
    assert url in moved.asked


def test_a_package_its_archive_does_not_publish_leaves_its_files_copied(
    tmp_path: Path, debian: tuple[Path, Path, FakeArchive]
) -> None:
    machine, sbom, _ = debian

    frozen = _freeze(tmp_path, [_read(machine / "usr/lib/tool/core.txt")], [sbom], FakeArchive())

    assert not frozen.manifest.sources
    assert [one.resolution for one in frozen.resolved] == ["not_published"]
    assert all(frozen.source is None for frozen in frozen.manifest.files if frozen.kind == "file")


_WHEEL_URL = "https://files.pythonhosted.org/packages/demo-1.0-py3-none-any.whl"


def _installed(site: Path) -> None:
    (site / "demo").mkdir(parents=True)
    (site / "demo-1.0.dist-info").mkdir()
    (site / "demo/__init__.py").write_text("x = 1\n")
    (site / "demo-1.0.dist-info/WHEEL").write_text("Wheel-Version: 1.0\nTag: py3-none-any\n")
    (site / "demo-1.0.dist-info/INSTALLER").write_text("pip\n")


def _pypi() -> FakeArchive:
    wheel = _wheel({"demo/__init__.py": b"x = 1\n", "demo-1.0.dist-info/WHEEL": b"other\n"})
    release = {
        "urls": [
            {
                "filename": "demo-1.0-py3-none-any.whl",
                "packagetype": "bdist_wheel",
                "url": _WHEEL_URL,
                "size": len(wheel),
                "digests": {"sha256": hashlib.sha256(wheel).hexdigest()},
            },
            {"filename": "demo-1.0.tar.gz", "packagetype": "sdist", "url": _WHEEL_URL, "size": 1, "digests": {}},
        ]
    }
    return FakeArchive(pages={f"{PYPI}/demo/1.0/json": json.dumps(release).encode()}, files={_WHEEL_URL: wheel})


def _python_sbom(tmp_path: Path, *sites: Path) -> Path:
    files = [
        {"path": "demo/__init__.py"},
        {"path": "demo-1.0.dist-info/WHEEL"},
        {"path": "demo-1.0.dist-info/INSTALLER"},
    ]
    artifacts = [
        {
            "name": "demo",
            "version": "1.0",
            "type": "python",
            "locations": [{"path": f"{str(site).lstrip('/')}/demo-1.0.dist-info/METADATA"}],
            "metadata": {"files": files},
        }
        for site in sites
    ]
    sbom = tmp_path / "sbom.json"
    sbom.write_text(
        json.dumps(
            {
                "artifacts": artifacts,
                "files": [{"location": {"path": str(site / "demo/__init__.py").lstrip("/")}} for site in sites],
            }
        )
    )
    return sbom


def test_without_lists_a_freeze_takes_what_the_sboms_list_and_unpacks_wheels_from_pypi(tmp_path: Path) -> None:
    site = tmp_path / "venv/lib/python3.11/site-packages"
    _installed(site)

    manifest = _freeze(tmp_path, None, [_python_sbom(tmp_path, site)], _pypi()).manifest

    [source] = manifest.sources
    assert (source.kind, source.url) == ("wheel", _WHEEL_URL)
    module = _frozen(manifest, site / "demo/__init__.py")
    assert (module.reasons, module.source, module.member) == (("listed",), source.digest, "demo/__init__.py")
    assert module.package is not None
    assert _frozen(manifest, site / "demo-1.0.dist-info/WHEEL").source is None
    assert _frozen(manifest, site / "demo-1.0.dist-info/INSTALLER").source is None


def test_one_wheel_installed_in_two_places_is_fetched_for_each_and_held_once(tmp_path: Path) -> None:
    sites = [tmp_path / f"{place}/lib/python3.11/site-packages" for place in ("system", "venv")]
    for site in sites:
        _installed(site)

    frozen = _freeze(tmp_path, None, [_python_sbom(tmp_path, *sites)], _pypi())

    [source] = frozen.manifest.sources
    assert [one.resolution for one in frozen.resolved] == ["fetched", "fetched"]
    assert {_frozen(frozen.manifest, site / "demo/__init__.py").source for site in sites} == {source.digest}
    files = _entries(list(materialize(frozen.manifest, tmp_path / "root.tar", FakeArchive(), tmp_path / "work")))
    assert [files[str(site / "demo/__init__.py").lstrip("/")] for site in sites] == [b"x = 1\n", b"x = 1\n"]


def test_a_wheel_names_every_tag_its_file_name_compresses() -> None:
    assert wheel_tags("numpy-1.26.4-cp311-cp311-manylinux_2_17_x86_64.manylinux2014_x86_64.whl") == {
        "cp311-cp311-manylinux_2_17_x86_64",
        "cp311-cp311-manylinux2014_x86_64",
    }
    assert wheel_tags("six-1.17.0-py2.py3-none-any.whl") == {"py2-none-any", "py3-none-any"}
