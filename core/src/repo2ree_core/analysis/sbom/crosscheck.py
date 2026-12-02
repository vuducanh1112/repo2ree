from __future__ import annotations

from dataclasses import dataclass

from repo2ree_core.analysis.sbom.cyclonedx import ObservedPackage
from repo2ree_core.analysis.sbom.versions import versions_match
from repo2ree_ree.dependency import Dependency, Ecosystem, PackageEcosystem
from repo2ree_ree.reproducibility import (
    EvaluatedDependency,
    ExperimentEnvironmentPresence,
    SbomCrossCheckSummary,
    UndeclaredPackage,
)


@dataclass(frozen=True)
class CrossCheckResult:
    dependencies: list[EvaluatedDependency]
    summary: SbomCrossCheckSummary


def cross_check(
    dependencies: list[EvaluatedDependency],
    observed: list[ObservedPackage],
) -> CrossCheckResult:
    by_key: dict[tuple[PackageEcosystem, str], list[ObservedPackage]] = {}
    for package in observed:
        by_key.setdefault((package.ecosystem, package.name), []).append(package)

    inventory_keys = {(dep.ecosystem, dep.name) for dep in dependencies}
    declared_ecosystems: dict[PackageEcosystem, Ecosystem] = {
        dep.ecosystem: dep.ecosystem for dep in dependencies if dep.ecosystem not in ("oci", "other")
    }

    merged: list[EvaluatedDependency] = []
    direct_total = 0
    matched = 0
    mismatched = 0
    for dep in dependencies:
        if dep.ecosystem == "oci":
            merged.append(dep)
            continue
        match = _closest(dep, by_key.get((dep.ecosystem, dep.name), []))
        presence = _presence(dep, match)
        merged.append(
            dep.model_copy(
                update={
                    "observed_version": match.version if match else None,
                    "experiment_environment_presence": presence,
                }
            )
        )
        if dep.direct:
            direct_total += 1
            if presence == "observed":
                matched += 1
            elif presence == "version-mismatch":
                mismatched += 1

    undeclared = sorted(
        (
            (ecosystem, package)
            for key, packages in by_key.items()
            for package in packages
            if (ecosystem := declared_ecosystems.get(package.ecosystem)) is not None and key not in inventory_keys
        ),
        key=lambda pair: (pair[0], pair[1].name, pair[1].version or ""),
    )
    merged.extend(
        EvaluatedDependency(
            ecosystem=ecosystem,
            name=package.name,
            direct=False,
            status="undeclared",
            observed_version=package.version,
        )
        for ecosystem, package in undeclared
    )

    summary = SbomCrossCheckSummary(
        declared_direct_total=direct_total,
        observed_matched=matched,
        version_mismatches=mismatched,
        undeclared_same_ecosystem=len(undeclared),
        observed_total=len(observed),
        undeclared=[
            UndeclaredPackage(ecosystem=ecosystem, name=package.name, version=package.version)
            for ecosystem, package in undeclared
        ],
    )
    return CrossCheckResult(dependencies=merged, summary=summary)


def _closest(dep: Dependency, packages: list[ObservedPackage]) -> ObservedPackage | None:
    expected = _expected_version(dep)
    matching = [
        package for package in packages if expected and package.version and versions_match(expected, package.version)
    ]
    if matching:
        return matching[0]
    return packages[0] if packages else None


def _presence(dep: Dependency, package: ObservedPackage | None) -> ExperimentEnvironmentPresence:
    if package is None:
        return "not-observed"
    expected = _expected_version(dep)
    if expected and package.version and not versions_match(expected, package.version):
        return "version-mismatch"
    return "observed"


def _expected_version(dep: Dependency) -> str | None:
    if dep.locked_version:
        return dep.locked_version
    constraint = (dep.declared_constraint or "").strip()
    if constraint.startswith("=="):
        body = constraint[2:].strip()
    elif constraint.startswith("=") and not constraint.startswith(("=<", "=>")):
        body = constraint[1:].strip()
    else:
        return None
    if not body or any(token in body for token in ("*", ",", " ")):
        return None
    return body
