from __future__ import annotations

import json
from dataclasses import dataclass
from urllib.parse import unquote

from repo2ree_ree.dependency import PackageEcosystem, normalize_package_name

_PURL_ECOSYSTEMS: dict[str, PackageEcosystem] = {
    "pypi": "pypi",
    "conda": "conda",
    "npm": "npm",
    "deb": "apt",
    "cran": "cran",
    "maven": "maven",
    "golang": "golang",
    "cargo": "cargo",
    "gem": "gem",
    "rpm": "rpm",
    "apk": "apk",
    "alpm": "alpm",
    "nix": "nix",
    "nuget": "nuget",
    "composer": "composer",
    "hex": "hex",
    "swift": "swift",
    "cocoapods": "cocoapods",
    "pub": "pub",
    "hackage": "hackage",
    "conan": "conan",
    "luarocks": "luarocks",
    "generic": "binary",
}
_NAMESPACED: frozenset[PackageEcosystem] = frozenset({"npm", "maven", "golang", "composer", "swift"})
_SYFT_PACKAGE_TYPE = "syft:package:type"
_SYFT_ECOSYSTEMS: dict[str, PackageEcosystem] = {
    "python": "pypi",
    "conda": "conda",
    "npm": "npm",
    "deb": "apt",
    "R-package": "cran",
}


@dataclass(frozen=True)
class ObservedPackage:
    ecosystem: PackageEcosystem
    name: str
    version: str | None


def parse_cyclonedx(text: str) -> list[ObservedPackage]:
    try:
        data = json.loads(text)
    except Exception:  # noqa: BLE001
        return []
    if not isinstance(data, dict):
        return []
    components = data.get("components")
    if not isinstance(components, list):
        return []
    packages: list[ObservedPackage] = []
    for component in components:
        if not isinstance(component, dict) or component.get("type") == "file":
            continue
        package = _from_purl(component.get("purl")) or _from_name(component)
        if package is not None:
            packages.append(package)
    return packages


def _from_purl(purl: object) -> ObservedPackage | None:
    if not isinstance(purl, str) or not purl.startswith("pkg:"):
        return None
    body = purl[len("pkg:") :].split("#", 1)[0].split("?", 1)[0]
    path, _, version = body.partition("@")
    segments = [unquote(segment) for segment in path.split("/") if segment]
    if len(segments) < 2:
        return None
    ecosystem = _PURL_ECOSYSTEMS.get(segments[0].lower(), "other")
    name = "/".join(segments[1:]) if ecosystem in _NAMESPACED else segments[-1]
    if not name:
        return None
    return ObservedPackage(
        ecosystem=ecosystem,
        name=normalize_package_name(ecosystem, name),
        version=unquote(version) or None,
    )


def _from_name(component: dict[str, object]) -> ObservedPackage | None:
    name = component.get("name")
    if not isinstance(name, str) or not name:
        return None
    version = component.get("version")
    ecosystem = _SYFT_ECOSYSTEMS.get(_property(component, _SYFT_PACKAGE_TYPE) or "", "other")
    return ObservedPackage(
        ecosystem=ecosystem,
        name=normalize_package_name(ecosystem, name),
        version=version if isinstance(version, str) and version else None,
    )


def _property(component: dict[str, object], name: str) -> str | None:
    properties = component.get("properties")
    if not isinstance(properties, list):
        return None
    for entry in properties:
        if isinstance(entry, dict) and entry.get("name") == name and isinstance(entry.get("value"), str):
            return str(entry["value"])
    return None
