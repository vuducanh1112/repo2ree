from __future__ import annotations

from pathlib import Path

from repo2ree_core.digests import digest_file
from repo2ree_core.operations.handlers.author.patch_ree_definition import handle_patch_ree_definition
from repo2ree_core.operations.initialize import initialize_ree
from repo2ree_core.operations.steps.working_environment import kept_captures
from repo2ree_core.persistence.layout import ReeLayout
from repo2ree_protocol.command import PatchReeDefinitionArgs
from repo2ree_ree.capture import NotCaptured, RunCaptures
from repo2ree_ree.tracing import AccessedFile, FileAccess, FileAccessListing

OFF = NotCaptured(reason="turned_off")
EVERY = tuple(AccessedFile(file=f"/usr/lib/file-{index:04d}", access="read", times=1) for index in range(700))


def _captured() -> RunCaptures:
    first = FileAccess(accesses_total=len(EVERY), written=0, read=len(EVERY), accesses=EVERY[:500])
    return RunCaptures(processes=OFF, network=OFF, file_access=first, variables=OFF, workspace_writes=OFF)


def test_every_file_a_step_accessed_is_kept_beside_the_receipt_that_lists_the_first(tmp_path: Path) -> None:
    layout = ReeLayout(root=tmp_path / "ree")

    kept = kept_captures(_captured(), FileAccessListing(accesses=EVERY), layout)

    assert kept is not None
    assert isinstance(kept.file_access, FileAccess)
    digest = kept.file_access.listing_digest
    assert digest is not None
    listing = layout.file_access_listing(digest)
    assert digest_file(listing) == digest
    assert FileAccessListing.model_validate_json(listing.read_text()).accesses == EVERY


def test_without_file_access_nothing_is_kept(tmp_path: Path) -> None:
    layout = ReeLayout(root=tmp_path / "ree")
    captured = _captured().model_copy(update={"file_access": OFF})

    assert kept_captures(captured, FileAccessListing(accesses=EVERY), layout) == captured
    assert not layout.file_access_listings.exists()


def test_a_listing_no_receipt_names_leaves_with_the_next_save(tmp_path: Path) -> None:
    layout = ReeLayout(root=tmp_path / "ree")
    initialize_ree(layout, name="demo")
    kept = kept_captures(_captured(), FileAccessListing(accesses=EVERY), layout)
    assert kept is not None
    assert isinstance(kept.file_access, FileAccess)
    assert kept.file_access.listing_digest
    orphan = layout.file_access_listing(kept.file_access.listing_digest)

    handle_patch_ree_definition(
        PatchReeDefinitionArgs(patch={"experiments": [{"name": "fig one"}]}),
        layout=layout,
        log=lambda *_: None,
        is_canceled=lambda: False,
    )

    assert not orphan.exists()
