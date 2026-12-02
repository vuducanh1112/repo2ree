from __future__ import annotations

from dataclasses import dataclass, field
from typing import Literal

from repo2ree_core.analysis.sbom.cyclonedx import ObservedPackage
from repo2ree_core.analysis.sbom.versions import normalize_version
from repo2ree_ree.dependency import PackageEcosystem

ClosureVerdict = Literal["equivalent", "different", "inconclusive"]

_ADVISORY_ECOSYSTEM: PackageEcosystem = "other"

Key = tuple[PackageEcosystem, str]


@dataclass(frozen=True)
class PackageDelta:
    ecosystem: PackageEcosystem
    name: str
    expected_version: str | None = None
    observed_version: str | None = None


@dataclass(frozen=True)
class ClosureDelta:
    expected_total: int = 0
    observed_total: int = 0
    matched: int = 0
    missing_count: int = 0
    extra_count: int = 0
    version_mismatch_count: int = 0
    advisory_count: int = 0
    missing: list[PackageDelta] = field(default_factory=list)
    extra: list[PackageDelta] = field(default_factory=list)
    version_mismatches: list[PackageDelta] = field(default_factory=list)
    advisory: list[PackageDelta] = field(default_factory=list)

    @property
    def decisive_count(self) -> int:
        return self.missing_count + self.extra_count + self.version_mismatch_count


def compare_sbom_closures(
    expected: list[ObservedPackage],
    observed: list[ObservedPackage],
) -> ClosureDelta:
    expected_by_key = _versions_by_key(expected)
    observed_by_key = _versions_by_key(observed)

    matched = 0
    missing: list[PackageDelta] = []
    extra: list[PackageDelta] = []
    mismatched: list[PackageDelta] = []
    advisory: list[PackageDelta] = []

    for key in sorted(expected_by_key.keys() | observed_by_key.keys()):
        ecosystem, name = key
        wanted = expected_by_key.get(key)
        found = observed_by_key.get(key)
        if wanted is None:
            deltas = [PackageDelta(ecosystem, name, observed_version=version) for version in _shown(found)]
            _route(advisory, extra, deltas)
            continue
        if found is None:
            deltas = [PackageDelta(ecosystem, name, expected_version=version) for version in _shown(wanted)]
            _route(advisory, missing, deltas)
            continue
        if _same_versions(wanted, found):
            matched += 1
            continue
        only_wanted = _unmatched(wanted, found)
        only_found = _unmatched(found, wanted)
        if len(only_wanted) == 1 and len(only_found) == 1:
            _route(advisory, mismatched, [PackageDelta(ecosystem, name, only_wanted[0], only_found[0])])
            continue
        _route(advisory, missing, [PackageDelta(ecosystem, name, expected_version=version) for version in only_wanted])
        _route(advisory, extra, [PackageDelta(ecosystem, name, observed_version=version) for version in only_found])

    return ClosureDelta(
        expected_total=len(expected_by_key),
        observed_total=len(observed_by_key),
        matched=matched,
        missing_count=len(missing),
        extra_count=len(extra),
        version_mismatch_count=len(mismatched),
        advisory_count=len(advisory),
        missing=missing,
        extra=extra,
        version_mismatches=mismatched,
        advisory=advisory,
    )


def closure_verdict(delta: ClosureDelta) -> ClosureVerdict:
    if delta.expected_total == 0 or delta.observed_total == 0:
        return "inconclusive"
    return "equivalent" if delta.decisive_count == 0 else "different"


def _versions_by_key(packages: list[ObservedPackage]) -> dict[Key, set[str | None]]:
    table: dict[Key, set[str | None]] = {}
    for package in packages:
        table.setdefault((package.ecosystem, package.name), set()).add(package.version)
    return table


def _same_versions(wanted: set[str | None], found: set[str | None]) -> bool:
    return all(_held(version, found) for version in wanted) and all(_held(version, wanted) for version in found)


def _held(version: str | None, versions: set[str | None]) -> bool:
    if version is None or None in versions:
        return True
    normalized = normalize_version(version)
    return any(other is not None and normalize_version(other) == normalized for other in versions)


def _unmatched(versions: set[str | None], others: set[str | None]) -> list[str | None]:
    unmatched: list[str | None] = []
    unmatched.extend(sorted(version for version in versions if version is not None and not _held(version, others)))
    return unmatched


def _shown(versions: set[str | None] | None) -> list[str | None]:
    known = sorted(version for version in versions or set() if version is not None)
    return [*known] or [None]


def _route(advisory: list[PackageDelta], decisive: list[PackageDelta], deltas: list[PackageDelta]) -> None:
    for delta in deltas:
        (advisory if delta.ecosystem == _ADVISORY_ECOSYSTEM else decisive).append(delta)
