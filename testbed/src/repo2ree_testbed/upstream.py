from __future__ import annotations

import base64
import hashlib
import io
import os
import shutil
import zipfile
from pathlib import Path
from typing import Final, Literal

from repo2ree_testbed.showcases import Project

Release = Literal["1.0", "2.0"]
UpstreamLayout = Literal["latest", "index"]
PLACEHOLDER: Final = "@UPSTREAM_URL@"
PACKAGE: Final = "labunits"


def upstream_url() -> str:
    return os.environ.get("E2E_UPSTREAM_URL", "")


def upstream_directory() -> Path:
    return Path(os.environ.get("E2E_UPSTREAM_DIR", ""))


def with_upstream(text: str) -> str:
    return text.replace(PLACEHOLDER, upstream_url())


def publish(project: Project, release: Release) -> None:
    latest = upstream_directory() / "latest"
    shutil.rmtree(latest, ignore_errors=True)
    shutil.copytree(project.directory / "upstream" / release, latest)


def publish_index(project: Project, releases: tuple[Release, ...]) -> None:
    listing = upstream_directory() / "simple" / PACKAGE
    shutil.rmtree(listing, ignore_errors=True)
    listing.mkdir(parents=True)
    links = []
    for release in releases:
        wheel = _wheel(project.directory / "upstream" / release / f"{PACKAGE}.py", release)
        name = f"{PACKAGE}-{release}-py3-none-any.whl"
        (listing / name).write_bytes(wheel)
        links.append(f'<a href="{name}#sha256={hashlib.sha256(wheel).hexdigest()}">{name}</a>')
    (listing / "index.html").write_text(f"<!DOCTYPE html><html><body>{''.join(links)}</body></html>\n")
    (listing.parent / "index.html").write_text(
        f'<!DOCTYPE html><html><body><a href="{PACKAGE}/">{PACKAGE}</a></body></html>\n'
    )


def _wheel(module: Path, release: Release) -> bytes:
    info = f"{PACKAGE}-{release}.dist-info"
    files = {
        f"{PACKAGE}.py": module.read_bytes(),
        f"{info}/METADATA": f"Metadata-Version: 2.1\nName: {PACKAGE}\nVersion: {release}\n".encode(),
        f"{info}/WHEEL": b"Wheel-Version: 1.0\nGenerator: repo2ree-testbed\nRoot-Is-Purelib: true\nTag: py3-none-any\n",
    }
    record = [f"{path},sha256={_digest(content)},{len(content)}" for path, content in files.items()]
    files[f"{info}/RECORD"] = "\n".join([*record, f"{info}/RECORD,,", ""]).encode()
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        for path, content in files.items():
            archive.writestr(zipfile.ZipInfo(path, date_time=(2026, 1, 1, 0, 0, 0)), content)
    return buffer.getvalue()


def _digest(content: bytes) -> str:
    return base64.urlsafe_b64encode(hashlib.sha256(content).digest()).rstrip(b"=").decode()


def released(project: Project, releases: tuple[Release, ...], layout: UpstreamLayout) -> None:
    if layout == "index":
        publish_index(project, releases)
        return
    publish(project, releases[-1])
