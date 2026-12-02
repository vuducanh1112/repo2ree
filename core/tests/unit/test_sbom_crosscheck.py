from __future__ import annotations

import json

from repo2ree_core.analysis.sbom.crosscheck import cross_check
from repo2ree_core.analysis.sbom.cyclonedx import ObservedPackage, parse_cyclonedx
from repo2ree_ree.reproducibility import EvaluatedDependency


def _doc(components: list[object]) -> str:
    return json.dumps({"bomFormat": "CycloneDX", "specVersion": "1.6", "components": components})


def test_parse_maps_purl_types_to_ecosystems() -> None:
    packages = parse_cyclonedx(
        _doc(
            [
                {"name": "Pillow", "purl": "pkg:pypi/Pillow@10.1.0"},
                {"name": "numpy", "purl": "pkg:conda/conda-forge/numpy@1.26.4"},
                {"name": "leftpad", "purl": "pkg:npm/%40scope/leftpad@1.0.0"},
                {"name": "libssl3", "purl": "pkg:deb/debian/libssl3@3.0.11-1?arch=amd64"},
                {"name": "musl", "purl": "pkg:apk/alpine/musl@1.2.4"},
            ]
        )
    )
    assert packages == [
        ObservedPackage(ecosystem="pypi", name="pillow", version="10.1.0"),
        ObservedPackage(ecosystem="conda", name="numpy", version="1.26.4"),
        ObservedPackage(ecosystem="npm", name="@scope/leftpad", version="1.0.0"),
        ObservedPackage(ecosystem="apt", name="libssl3", version="3.0.11-1"),
        ObservedPackage(ecosystem="apk", name="musl", version="1.2.4"),
    ]


def test_a_package_keeps_the_namespace_that_names_it_and_drops_the_distribution() -> None:
    packages = parse_cyclonedx(
        _doc(
            [
                {"name": "guava", "purl": "pkg:maven/com.google.guava/guava@33.0.0-jre"},
                {"name": "mergo", "purl": "pkg:golang/dario.cat/mergo@v1.0.1"},
                {"name": "grep", "purl": "pkg:deb/debian/grep@3.11-4%2Bb1?arch=arm64"},
                {"name": "openssl", "purl": "pkg:rpm/redhat/openssl@3.0.7-27.el9"},
                {"name": "DBI", "purl": "pkg:cran/DBI@1.2.3"},
                {"name": "adler2", "purl": "pkg:cargo/adler2@2.0.0"},
                {"name": "python", "purl": "pkg:generic/python@3.11.17"},
            ]
        )
    )
    assert packages == [
        ObservedPackage(ecosystem="maven", name="com.google.guava/guava", version="33.0.0-jre"),
        ObservedPackage(ecosystem="golang", name="dario.cat/mergo", version="v1.0.1"),
        ObservedPackage(ecosystem="apt", name="grep", version="3.11-4+b1"),
        ObservedPackage(ecosystem="rpm", name="openssl", version="3.0.7-27.el9"),
        ObservedPackage(ecosystem="cran", name="DBI", version="1.2.3"),
        ObservedPackage(ecosystem="cargo", name="adler2", version="2.0.0"),
        ObservedPackage(ecosystem="binary", name="python", version="3.11.17"),
    ]


def test_an_unknown_purl_type_stays_other() -> None:
    assert parse_cyclonedx(_doc([{"name": "x", "purl": "pkg:bitbucket/team/x@1"}])) == [
        ObservedPackage(ecosystem="other", name="x", version="1")
    ]


def test_parse_falls_back_to_component_name_without_purl() -> None:
    packages = parse_cyclonedx(_doc([{"name": "mystery", "version": "1"}]))
    assert packages == [ObservedPackage(ecosystem="other", name="mystery", version="1")]


def test_files_are_not_packages() -> None:
    packages = parse_cyclonedx(
        _doc(
            [
                {"type": "file", "name": "/etc/alternatives/README", "hashes": [{"alg": "SHA-256", "content": "a4"}]},
                {"type": "library", "name": "ok", "purl": "pkg:pypi/ok@1.0"},
            ]
        )
    )
    assert packages == [ObservedPackage(ecosystem="pypi", name="ok", version="1.0")]


def test_without_purl_the_ecosystem_is_the_package_type_syft_found() -> None:
    def typed(name: str, package_type: str) -> dict[str, object]:
        properties = [{"name": "syft:package:type", "value": package_type}]
        return {"type": "library", "name": name, "version": "1.26.4", "properties": properties}

    packages = parse_cyclonedx(_doc([typed("NumPy_Base", "conda"), typed("ggplot2", "R-package")]))

    assert packages == [
        ObservedPackage(ecosystem="conda", name="numpy-base", version="1.26.4"),
        ObservedPackage(ecosystem="cran", name="ggplot2", version="1.26.4"),
    ]


def test_parse_is_total_over_malformed_input() -> None:
    assert parse_cyclonedx("not json") == []
    assert parse_cyclonedx("[1, 2]") == []
    assert parse_cyclonedx(json.dumps({"components": "nope"})) == []
    packages = parse_cyclonedx(_doc([42, {"purl": "pkg:pypi"}, {"name": "ok", "purl": "pkg:pypi/ok@1.0"}]))
    assert packages == [ObservedPackage(ecosystem="pypi", name="ok", version="1.0")]


def _dep(
    name: str,
    *,
    ecosystem: str = "pypi",
    constraint: str | None = None,
    locked: str | None = None,
    direct: bool = True,
    status: str = "unpinned",
) -> EvaluatedDependency:
    return EvaluatedDependency.model_validate(
        {
            "ecosystem": ecosystem,
            "name": name,
            "declared_constraint": constraint,
            "declared_in": "requirements.txt",
            "locked_version": locked,
            "direct": direct,
            "status": status,
        }
    )


def _obs(name: str, version: str | None, *, ecosystem: str = "pypi") -> ObservedPackage:
    return ObservedPackage(ecosystem=ecosystem, name=name, version=version)  # type: ignore[arg-type]


def test_observed_fills_version_and_presence() -> None:
    result = cross_check([_dep("requests", locked="2.31.0", status="locked")], [_obs("requests", "2.31.0")])
    (row,) = result.dependencies
    assert row.observed_version == "2.31.0"
    assert row.experiment_environment_presence == "observed"
    assert result.summary.declared_direct_total == 1
    assert result.summary.observed_matched == 1


def test_locked_version_disagreement_is_a_mismatch() -> None:
    result = cross_check([_dep("requests", locked="2.31.0", status="locked")], [_obs("requests", "2.32.0")])
    (row,) = result.dependencies
    assert row.experiment_environment_presence == "version-mismatch"
    assert result.summary.observed_matched == 0
    assert result.summary.version_mismatches == 1


def test_range_constraints_have_nothing_to_mismatch() -> None:
    result = cross_check([_dep("requests", constraint=">=2.0", status="ranged")], [_obs("requests", "2.32.0")])
    assert result.dependencies[0].experiment_environment_presence == "observed"


def test_exact_pin_is_compared_with_light_normalization() -> None:
    deps = [_dep("requests", constraint="==2.31.0", status="pinned")]
    assert (
        cross_check(deps, [_obs("requests", "v2.31.0")]).dependencies[0].experiment_environment_presence == "observed"
    )
    assert (
        cross_check(deps, [_obs("requests", "1:2.31.0")]).dependencies[0].experiment_environment_presence == "observed"
    )
    assert (
        cross_check(deps, [_obs("requests", "2.30.0")]).dependencies[0].experiment_environment_presence
        == "version-mismatch"
    )


def test_absent_dependency_is_not_observed_not_a_defect_bucket() -> None:
    result = cross_check([_dep("pytest", constraint="==8.0.0", status="pinned")], [])
    (row,) = result.dependencies
    assert row.experiment_environment_presence == "not-observed"
    assert row.observed_version is None
    assert result.summary.version_mismatches == 0


def test_undeclared_same_ecosystem_becomes_a_row_and_is_listed() -> None:
    result = cross_check(
        [_dep("requests", locked="2.31.0", status="locked")],
        [
            _obs("requests", "2.31.0"),
            _obs("certifi", "2024.2.2"),
        ],
    )
    undeclared = [dep for dep in result.dependencies if dep.status == "undeclared"]
    (row,) = undeclared
    assert (row.name, row.observed_version, row.direct) == ("certifi", "2024.2.2", False)
    assert result.summary.undeclared_same_ecosystem == 1
    assert [pkg.name for pkg in result.summary.undeclared] == ["certifi"]


def test_other_ecosystem_packages_are_counted_but_never_listed() -> None:
    result = cross_check(
        [_dep("requests", locked="2.31.0", status="locked")],
        [
            _obs("requests", "2.31.0"),
            _obs("libssl3", "3.0.11", ecosystem="apt"),
            _obs("musl", "1.2.4", ecosystem="other"),
        ],
    )
    assert result.summary.undeclared_same_ecosystem == 0
    assert result.summary.observed_total == 3
    assert all(dep.status != "undeclared" for dep in result.dependencies)


def test_oci_rows_pass_through_untouched() -> None:
    oci = EvaluatedDependency.model_validate(
        {"ecosystem": "oci", "name": "python", "declared_constraint": "3.12-slim", "status": "pinned"}
    )
    result = cross_check([oci], [_obs("python", "3.12")])
    assert result.dependencies[0].experiment_environment_presence is None
    assert result.summary.declared_direct_total == 0


def test_transitive_rows_are_enriched_but_not_in_the_direct_aggregate() -> None:
    closure = _dep("urllib3", locked="2.2.0", direct=False, status="locked")
    result = cross_check([closure], [_obs("urllib3", "2.2.0")])
    assert result.dependencies[0].experiment_environment_presence == "observed"
    assert result.summary.declared_direct_total == 0
    assert result.summary.observed_matched == 0


def test_a_dependency_installed_in_two_versions_is_observed_at_the_pinned_one() -> None:
    result = cross_check(
        [_dep("six", locked="1.16.0", status="locked")],
        [_obs("six", "1.15.0"), _obs("six", "1.16.0")],
    )

    (row,) = (row for row in result.dependencies if row.status != "undeclared")
    assert (row.experiment_environment_presence, row.observed_version) == ("observed", "1.16.0")
    assert result.summary.version_mismatches == 0
