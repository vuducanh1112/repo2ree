from __future__ import annotations

import io
import zipfile
from collections.abc import Iterator
from pathlib import Path

import pytest
from fake_archives import ARCHIVE_TOKEN, FakeArchive, fake_archive
from test_signing import answered, draft, ree, requests, seal_of

from repo2ree_cli import archives, signing
from repo2ree_cli.cli import REFUSED
from repo2ree_core.persistence.directory import ReeDirectory
from repo2ree_core.persistence.history import open_history
from repo2ree_core.persistence.layout import ReeLayout
from repo2ree_ree.deposit import Archive, Deposit, DoiReservation
from repo2ree_ree.primitives import Digest

__all__ = ["draft", "requests"]

ORCID = "https://orcid.org/0000-0002-1825-0097"


@pytest.fixture(autouse=True)
def quick_settling(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(archives, "_SETTLE_EVERY", 0.01)


@pytest.fixture
def archive() -> Iterator[FakeArchive]:
    with fake_archive() as served:
        yield served


@pytest.fixture
def token(tmp_path: Path) -> Path:
    path = tmp_path / "archive-token"
    path.write_text(f"{ARCHIVE_TOKEN}\n")
    return path


@pytest.fixture
def described(draft: Path) -> Path:
    result = ree(
        draft,
        "patch-ree-definition",
        "--description",
        "Prints a greeting",
        "--version",
        "1.0",
        "--keyword",
        "greeting",
        "--license",
        "CC-BY-4.0",
        "--contributor",
        f"Ada Lovelace <{ORCID}>",
    )
    assert answered(result).status == "succeeded", result.output
    return draft


def sealed_and_signed(root: Path, asked: list[signing.SigningRequest]) -> Path:
    result = ree(
        root, "seal-ree", "--no-source-included", "--no-results-included", "--no-experiment-environment-included"
    )
    assert answered(result).status == "succeeded", result.output
    result = ree(root, "sign-ree", "--identity-token", "a-token")
    assert answered(result).status == "succeeded", result.output
    assert asked
    return root


@pytest.fixture
def signed(described: Path, requests: list[signing.SigningRequest]) -> Path:
    return sealed_and_signed(described, requests)


def to(archive: FakeArchive, kind: Archive, token: Path) -> tuple[str, ...]:
    where = ("--to", kind, "--server", f"{archive.url}/{kind}", "--token-file", str(token))
    if kind == "dataverse":
        return (*where, "--collection", "demo", "--contact-email", "ada@example.org")
    return where


def deposited(result: object) -> Deposit:
    return Deposit.model_validate(answered(result).outputs)


def head(root: Path) -> str:
    with open_history(ReeLayout(root=root)) as history:
        return history.git("rev-parse", "HEAD").stdout.decode().strip()


ARCHIVES: tuple[Archive, ...] = ("zenodo", "dataverse")


@pytest.mark.parametrize("kind", ARCHIVES)
def test_a_signed_ree_with_no_reserved_doi_goes_in_a_new_draft_that_names_it_by_its_digest(
    signed: Path, archive: FakeArchive, token: Path, kind: Archive
) -> None:
    before = head(signed)

    result = ree(signed, "deposit", *to(archive, kind, token))

    assert answered(result).status == "succeeded", result.output
    report = deposited(result)
    [record] = archive.records.values()
    [held] = record.files
    assert (report.doi, report.link, report.state, report.uploaded) == (record.doi, "archive_only", "draft", True)
    assert (report.file_name, report.md5, report.size) == (held.name, held.md5, len(held.content))
    assert str(report.ree_digest) == seal_of(signed)
    assert f"ree_digest: {seal_of(signed)}" in str(record.metadata)
    with zipfile.ZipFile(io.BytesIO(held.content)) as bundle:
        assert "export.json" in bundle.namelist()
    assert head(signed) == before, "a deposit changes nothing in the REE"


@pytest.mark.parametrize("kind", ARCHIVES)
def test_a_doi_reserved_before_the_seal_is_declared_sealed_and_the_deposit_fills_its_draft(
    described: Path, requests: list[signing.SigningRequest], archive: FakeArchive, token: Path, kind: Archive
) -> None:
    result = ree(described, "reserve-doi", *to(archive, kind, token))

    assert answered(result).status == "succeeded", result.output
    reservation = DoiReservation.model_validate(answered(result).outputs)
    [record] = archive.records.values()
    assert str(reservation.doi) == record.doi
    catalog = ReeDirectory(ReeLayout(root=described)).read_ree().subject.definition.catalog
    assert catalog.dois == (reservation.doi,)

    sealed_and_signed(described, requests)
    result = ree(described, "deposit", *to(archive, kind, token), "--publish")

    assert answered(result).status == "succeeded", result.output
    report = deposited(result)
    assert (report.doi, report.link, report.state) == (reservation.doi, "declared", "published")
    assert list(archive.records) == [record.id], "the deposit opened no draft of its own"
    assert record.published


def test_an_ree_declares_a_doi_from_each_archive_and_each_deposit_fills_its_own_draft(
    described: Path, requests: list[signing.SigningRequest], archive: FakeArchive, token: Path
) -> None:
    reserved = [
        DoiReservation.model_validate(answered(ree(described, "reserve-doi", *to(archive, kind, token))).outputs)
        for kind in ARCHIVES
    ]
    catalog = ReeDirectory(ReeLayout(root=described)).read_ree().subject.definition.catalog
    assert catalog.dois == tuple(reservation.doi for reservation in reserved)

    sealed_and_signed(described, requests)
    reports = [deposited(ree(described, "deposit", *to(archive, kind, token), "--publish")) for kind in ARCHIVES]

    assert [(report.archive, report.doi, report.link, report.state) for report in reports] == [
        (reservation.archive, reservation.doi, "declared", "published") for reservation in reserved
    ]
    assert {str(report.ree_digest) for report in reports} == {seal_of(described)}, "both hold the one sealed REE"
    assert len(archive.records) == 2, "neither deposit opened a draft of its own"


@pytest.mark.parametrize("kind", ARCHIVES)
def test_a_second_doi_from_an_archive_that_holds_one_already_is_refused(
    described: Path, archive: FakeArchive, token: Path, kind: Archive
) -> None:
    assert answered(ree(described, "reserve-doi", *to(archive, kind, token))).status == "succeeded"

    result = ree(described, "reserve-doi", *to(archive, kind, token))

    failure = answered(result).failure
    assert failure is not None
    assert (failure.category, "already" in failure.message) == ("precondition", True)
    assert len(archive.records) == 1


def test_an_archive_that_holds_none_of_the_declared_dois_is_refused(
    described: Path, requests: list[signing.SigningRequest], archive: FakeArchive, token: Path
) -> None:
    assert answered(ree(described, "reserve-doi", *to(archive, "zenodo", token))).status == "succeeded"
    sealed_and_signed(described, requests)

    result = ree(described, "deposit", *to(archive, "dataverse", token))

    failure = answered(result).failure
    assert failure is not None
    assert failure.category == "precondition"
    assert "holds none of the DOIs the REE declares" in failure.message
    assert len(archive.records) == 1


@pytest.mark.parametrize("kind", ARCHIVES)
def test_depositing_again_in_the_same_draft_uploads_nothing_and_can_publish_it(
    signed: Path, archive: FakeArchive, token: Path, kind: Archive
) -> None:
    first = deposited(ree(signed, "deposit", *to(archive, kind, token)))

    again = ree(signed, "deposit", *to(archive, kind, token), "--doi", str(first.doi), "--publish")

    assert answered(again).status == "succeeded", again.output
    report = deposited(again)
    assert (report.uploaded, report.state, report.md5) == (False, "published", first.md5)
    assert archive.uploads == 1
    assert len(archive.records) == 1


@pytest.mark.parametrize("kind", ARCHIVES)
def test_a_bundle_the_archive_did_not_keep_as_sent_is_taken_out_of_the_draft(
    signed: Path, archive: FakeArchive, token: Path, kind: Archive
) -> None:
    archive.corrupt_uploads = True

    result = ree(signed, "deposit", *to(archive, kind, token))

    failure = answered(result).failure
    assert failure is not None
    assert failure.category == "unavailable"
    assert "MD5" in failure.message
    [record] = archive.records.values()
    assert record.files == []


def test_an_upload_left_pending_in_a_zenodo_draft_gives_way_to_the_bundle(
    described: Path, requests: list[signing.SigningRequest], archive: FakeArchive, token: Path
) -> None:
    assert answered(ree(described, "reserve-doi", *to(archive, "zenodo", token))).status == "succeeded"
    sealed_and_signed(described, requests)
    [record] = archive.records.values()
    record.pending[archives.bundle_name(Digest(seal_of(described)))] = b"half an upload"

    result = ree(described, "deposit", *to(archive, "zenodo", token))

    assert answered(result).status == "succeeded", result.output
    assert record.pending == {}
    [held] = record.files
    assert deposited(result).md5 == held.md5


def test_zenodo_describes_the_ree_as_software_by_its_creators_license_and_digest(
    signed: Path, archive: FakeArchive, token: Path
) -> None:
    result = ree(signed, "deposit", *to(archive, "zenodo", token))

    assert answered(result).status == "succeeded", result.output
    [record] = archive.records.values()
    described = record.metadata
    assert described["resource_type"] == {"id": "software"}
    assert described["rights"] == [{"id": "cc-by-4.0"}]
    assert described["subjects"] == [{"subject": "greeting"}]
    assert described["creators"] == [
        {
            "person_or_org": {
                "type": "personal",
                "family_name": "Ada Lovelace",
                "identifiers": [{"scheme": "orcid", "identifier": "0000-0002-1825-0097"}],
            }
        }
    ]
    [notes] = described["additional_descriptions"]
    assert f"ree_digest: {seal_of(signed)}" in notes["description"]


def test_a_dataverse_that_splits_the_bundle_up_is_reported_and_left_without_its_pieces(
    signed: Path, archive: FakeArchive, token: Path
) -> None:
    archive.unpack_zips = True

    result = ree(signed, "deposit", *to(archive, "dataverse", token))

    failure = answered(result).failure
    assert failure is not None
    assert "export.json" in failure.message
    [record] = archive.records.values()
    assert record.files == []


def test_a_draft_ree_is_not_deposited(described: Path, archive: FakeArchive, token: Path) -> None:
    result = ree(described, "deposit", *to(archive, "zenodo", token))

    assert result.exit_code == REFUSED
    assert archive.records == {}


def test_an_unsigned_ree_is_not_deposited(described: Path, archive: FakeArchive, token: Path) -> None:
    assert (
        answered(
            ree(
                described,
                "seal-ree",
                "--no-source-included",
                "--no-results-included",
                "--no-experiment-environment-included",
            )
        ).status
        == "succeeded"
    )

    result = ree(described, "deposit", *to(archive, "zenodo", token))

    assert result.exit_code == REFUSED
    failure = answered(result).failure
    assert failure is not None
    assert "sign-ree" in failure.message
    assert archive.records == {}


def test_a_sealed_ree_reserves_no_doi(signed: Path, archive: FakeArchive, token: Path) -> None:
    result = ree(signed, "reserve-doi", *to(archive, "zenodo", token))

    assert result.exit_code == REFUSED
    assert archive.records == {}


def test_a_catalog_an_archive_cannot_describe_is_refused_before_any_draft(
    draft: Path, archive: FakeArchive, token: Path
) -> None:
    result = ree(draft, "reserve-doi", *to(archive, "zenodo", token))

    assert result.exit_code == REFUSED
    failure = answered(result).failure
    assert failure is not None
    assert "--description" in failure.message
    assert "--license" in failure.message
    assert archive.records == {}


def test_a_doi_other_than_the_declared_one_is_refused(
    described: Path, requests: list[signing.SigningRequest], archive: FakeArchive, token: Path
) -> None:
    assert answered(ree(described, "reserve-doi", *to(archive, "zenodo", token))).status == "succeeded"
    sealed_and_signed(described, requests)

    result = ree(described, "deposit", *to(archive, "zenodo", token), "--doi", "10.5072/zenodo.9")

    assert result.exit_code == REFUSED
    failure = answered(result).failure
    assert failure is not None
    assert "declares" in failure.message


def test_a_token_the_archive_refuses_fails_and_never_reaches_the_ree(
    signed: Path, archive: FakeArchive, tmp_path: Path
) -> None:
    wrong = tmp_path / "wrong-token"
    wrong.write_text("not-the-token")

    result = ree(signed, "deposit", *to(archive, "zenodo", wrong))

    failure = answered(result).failure
    assert failure is not None
    assert failure.category == "precondition"
    assert "401" in failure.message


def test_the_archive_token_never_reaches_the_ree(described: Path, archive: FakeArchive, token: Path) -> None:
    assert answered(ree(described, "reserve-doi", *to(archive, "zenodo", token))).status == "succeeded"

    with open_history(ReeLayout(root=described)) as history:
        recorded = history.git("log", "--all", "--format=%B").stdout
        trees = history.git("grep", "-I", "-c", ARCHIVE_TOKEN, "HEAD", check=False).stdout
    assert ARCHIVE_TOKEN.encode() not in recorded
    assert not trees


@pytest.mark.parametrize(
    ("given", "contributor"),
    [
        ("Ada Lovelace", {"name": "Ada Lovelace", "identifier": ""}),
        (f"Lovelace, Ada <{ORCID}>", {"name": "Lovelace, Ada", "identifier": ORCID}),
    ],
)
def test_a_contributor_is_declared_as_a_name_and_an_optional_identifier(
    draft: Path, given: str, contributor: dict[str, str]
) -> None:
    assert answered(ree(draft, "patch-ree-definition", "--contributor", given)).status == "succeeded"

    [declared] = ReeDirectory(ReeLayout(root=draft)).read_ree().subject.definition.catalog.contributors
    assert (declared.name, declared.identifier) == (contributor["name"], contributor["identifier"])


@pytest.mark.parametrize(("flag", "value"), [("--doi", "https://doi.org/10.5281/zenodo.1"), ("--license", "CC BY")])
def test_a_doi_or_license_not_in_its_form_is_refused(draft: Path, flag: str, value: str) -> None:
    result = ree(draft, "patch-ree-definition", flag, value)

    assert answered(result).status == "failed"


def test_a_record_still_publishing_when_the_deposit_stops_waiting_is_reported_a_draft(
    signed: Path, archive: FakeArchive, token: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(archives, "_SETTLE_SECONDS", 0.0)

    result = ree(signed, "deposit", *to(archive, "dataverse", token), "--publish")

    assert answered(result).status == "succeeded", result.output
    assert deposited(result).state == "draft"
    assert "has not finished publishing" in result.stderr

    again = ree(signed, "deposit", *to(archive, "dataverse", token), "--doi", str(deposited(result).doi))

    assert deposited(again).state == "published"
