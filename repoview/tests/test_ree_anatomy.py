from __future__ import annotations

from pathlib import Path

import pytest

from repo2ree_repoview.diagrams.ree import Anatomy, Layout, Link, Pair, Schema, anatomy, render_dot
from repo2ree_repoview.overview.bundle import Bundle
from repo2ree_repoview.overview.exports import CONTRACTS_EXPORT, Contracts, exported

REGISTRY = Contracts.model_validate_json(exported(CONTRACTS_EXPORT))


def contract() -> Schema:
    return Schema.model_validate_json(REGISTRY.entry("ree-schema").file.read_text(encoding="utf-8"))


def drawn() -> Anatomy:
    return anatomy(
        contract(), Layout.model_validate_json(REGISTRY.entry("ree-layout").file.read_text(encoding="utf-8"))
    )


def test_every_section_of_the_definition_and_every_receipt_is_a_box() -> None:
    schema = contract()
    subject = schema.of(schema.properties["subject"])
    boxes = {(box.role, box.name) for box in drawn().boxes}
    for name, prop in schema.of(subject.properties["definition"]).properties.items():
        assert ("definition", name if prop.target() else "definition") in boxes
    receipts = schema.of(subject.properties["receipts"]).properties
    assert {name for role, name in boxes if role == "receipt"} == set(receipts)
    assert {name for role, name in boxes if role == "bundle"} == {"contents", "capture", "seal"}


def test_the_fields_every_receipt_carries_are_named_once_not_in_each_box() -> None:
    result = drawn()
    assert {"run_id", "started_at", "operation"} <= set(result.shared)
    for box in result.boxes:
        if box.role == "receipt":
            assert not set(box.fields) & set(result.shared)
            assert box.note.startswith("by ")


def test_a_declaration_and_the_receipts_that_ran_it_meet_at_the_file_they_are_digests_of() -> None:
    links = set(drawn().links)
    script = "overlay/ree-scripts/experiments/{experiment_slug}.sh"
    assert Link("definition:experiments", "run_script_digest", "definition", script) in links
    assert Link("receipt:experiments", "run_script_digest", "receipt", script) in links
    assert {link.node for link in links if link.entry == "snapshot.tar.gz"} == {
        "receipt:acquire_source",
        "receipt:evaluate_reproducibility",
        "receipt:build_experiment_environment",
        "receipt:activate_experiment_environment",
        "receipt:experiments",
        "receipt:verifications",
    }
    assert Link("bundle:seal", "ree_digest", "bundle", "ree.json") in links
    assert Link("bundle:contents", "entries[*].digest", "bundle", ".") in links
    assert not [pair for pair in drawn().pairs if pair.field and pair.field.endswith(("_digest", "_path"))]


def test_every_digest_field_drawn_points_into_the_tree_unless_it_is_of_something_outside() -> None:
    result = drawn()
    linked = {(link.node, link.field) for link in result.links}
    for box in result.boxes:
        for name, prop in box.fields.items():
            of = prop.annotated().digest_of
            if of is not None and of.covers != "outside":
                assert (box.node, name) in linked, f"{box.node}.{name}"


def test_a_declared_field_no_file_joins_is_paired_with_the_receipt_field_that_records_it() -> None:
    pairs = set(drawn().pairs)
    assert Pair("experiments", "name", "experiments", "experiment_name", "field") in pairs
    assert Pair("source", "origin_url", "acquire_source", "origin_url", "field") in pairs
    assert not [pair for pair in pairs if pair.receipt_field == "working_environment"]
    assert not [pair for pair in pairs if pair.receipt_field in drawn().shared]


def test_every_pair_ends_on_a_field_its_receipt_shows() -> None:
    result = drawn()
    receipts = {box.name: box for box in result.boxes if box.role == "receipt"}
    for pair in result.pairs:
        assert pair.receipt_field in receipts[pair.receipt].fields
    assert render_dot(result).count(" -> ") == len(result.pairs) + len(result.links)


@pytest.fixture
def bundle(tmp_path: Path) -> Bundle:
    return Bundle(tmp_path / "overview", "a" * 40)
