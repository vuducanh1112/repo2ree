from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path, PurePosixPath

from repo2ree_core.persistence.history import HISTORY_REF, GitHistory, HistoryCaptureError
from repo2ree_core.persistence.layout import ReeLayout
from repo2ree_protocol.result import DriftedFile, ReePart
from repo2ree_protocol.tools import find_tool
from repo2ree_ree.layout import OVERLAY
from repo2ree_ree.reserved_paths import RESERVED_OVERLAY_SCRIPTS, RESERVED_SCRIPT_DIR, is_overlay_path, is_script_slot

HISTORY = ".git"


def _history(layout: ReeLayout) -> GitHistory:
    executable = find_tool("git")
    if executable is None:
        raise HistoryCaptureError("git is not available to read the REE's history")
    return GitHistory(layout, executable)


def _part(relative: str) -> ReePart:
    top = PurePosixPath(relative).parts[0]
    if top == HISTORY:
        return "history"
    return "overlay" if top == OVERLAY else "records"


def reviews_of(layout: ReeLayout) -> list[ReeLayout]:
    if not layout.reviews.is_dir():
        return []
    return [layout.review(path.name) for path in sorted(layout.reviews.iterdir()) if (path / HISTORY).is_dir()]


def _moved(history: GitHistory, head: str) -> bool:
    left = history.left_by_ree()
    if left is not None:
        return left != head
    return history.unrecorded(head) is not None


def _drift_in(scope: ReeLayout, ree: Path) -> list[DriftedFile]:
    if not (scope.git_dir / "HEAD").is_file():
        return []
    history = _history(scope)
    head = history.head_snapshot()
    if head is None:
        return []
    within = scope.root.relative_to(ree).as_posix()
    prefix = "" if within == "." else f"{within}/"
    moved = _moved(history, head)
    base = _left(scope) if moved else None
    paths = [relative for relative, _ in history.drifted_paths(base)]
    drifted = [DriftedFile(path=f"{prefix}{relative}", part=_part(relative)) for relative in paths]
    if moved:
        drifted.append(DriftedFile(path=f"{prefix}{HISTORY}/{HISTORY_REF}", part="history"))
    return drifted


def find_drift(layout: ReeLayout) -> list[DriftedFile]:
    drifted = _drift_in(layout, layout.root)
    for review in reviews_of(layout):
        drifted += _drift_in(review, layout.root)
    return [item.model_copy(update={"refused": _unrecordable(layout, item)}) for item in drifted]


def _left(scope: ReeLayout) -> str | None:
    history = _history(scope)
    if (left := history.left_by_ree()) is not None:
        return left
    head = history.head_snapshot()
    if head is None:
        return None
    return next(
        (commit for commit in history.git("rev-list", head).stdout.decode().split() if not history.unrecorded(commit)),
        None,
    )


def history_hints(layout: ReeLayout, drift: list[DriftedFile]) -> list[str]:
    hints = []
    for item in drift:
        if item.part != "history":
            continue
        within, _, ref = item.path.partition(f"{HISTORY}/")
        review = PurePosixPath(within).name if within else None
        left = _left(layout.review(review) if review else layout)
        where = f" -C {within.rstrip('/')}" if within else ""
        hints.append(f"git{where} update-ref {ref} {left}" if left else f"git{where} update-ref -d {ref}")
    return hints


@dataclass(frozen=True)
class AuthoredChange:
    path: str
    removed: bool


def _unrecordable(layout: ReeLayout, item: DriftedFile) -> str | None:
    relative = PurePosixPath(item.path)
    if item.part != "overlay" or relative.parts[0] != OVERLAY:
        return "ree records it"
    inner = PurePosixPath(*relative.parts[1:]).as_posix()
    if not is_overlay_path(inner):
        return f"the REE keeps its files under {OVERLAY}/{RESERVED_SCRIPT_DIR}/"
    if (layout.root / relative).is_file():
        return None
    if (layout.root / relative).exists():
        return "it is not a file"
    if inner in RESERVED_OVERLAY_SCRIPTS:
        return "every REE has this script: `git restore` it"
    if is_script_slot(inner):
        return "its experiment needs it: `git restore` it, or remove the experiment with `--remove-experiment`"
    return None


def drift_refusal(layout: ReeLayout, drift: list[DriftedFile]) -> str:
    reasons = [(item.path, _unrecordable(layout, item)) for item in drift]
    refused = [f"{path} ({reason})" for path, reason in reasons if reason is not None]
    named = ", ".join(refused[:10]) + (f" and {len(refused) - 10} more" if len(refused) > 10 else "")
    ways = [
        f"changes to files under {OVERLAY}/{RESERVED_SCRIPT_DIR}/ are recorded by the next command",
        "`git restore <file>` puts anything else back",
        *(f"`{hint}` puts the history back where ree left it" for hint in history_hints(layout, drift)),
    ]
    return f"the REE changed outside ree, and not in a way ree can record: {named}. " + "; ".join(ways)


def recordable_edits(layout: ReeLayout, drift: list[DriftedFile]) -> list[AuthoredChange]:
    if any(_unrecordable(layout, item) is not None for item in drift):
        return []
    changes = []
    for item in drift:
        relative = PurePosixPath(item.path)
        inner = PurePosixPath(*relative.parts[1:]).as_posix()
        changes.append(AuthoredChange(path=inner, removed=not (layout.root / relative).is_file()))
    return changes
