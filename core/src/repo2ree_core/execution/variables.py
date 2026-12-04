from __future__ import annotations

import re
from collections.abc import Collection, Mapping
from contextlib import suppress
from dataclasses import dataclass
from pathlib import Path
from uuid import uuid4

from repo2ree_ree.primitives import VariableName
from repo2ree_ree.variables import ObservedVariable, ObservedVariables, VariableComparison, VariableDifference

RECORD_PREFIX = ".workspace-variables-"
RECORDER = '{ env -0 > "$0" || printf "" > "$0"; } 2>/dev/null; exec "$@"'
SET_BY_THE_RECORDING_SHELL = frozenset({"PWD", "OLDPWD", "SHLVL", "_"})
_NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")

Snapshot = Mapping[str, bytes]


def new_record(workspace: Path) -> Path:
    return workspace / f"{RECORD_PREFIX}{uuid4().hex}"


def recording(record: Path, command: list[str]) -> list[str]:
    return ["sh", "-c", RECORDER, record.name, *command]


@dataclass(frozen=True)
class Reached:
    snapshot: Snapshot | None


def read_snapshot(record: Path) -> Reached | None:
    try:
        raw = record.read_bytes()
    except OSError:
        return None
    finally:
        with suppress(OSError):
            record.unlink(missing_ok=True)
    if not raw:
        return Reached(None)
    snapshot: dict[str, bytes] = {}
    for entry in raw.split(b"\0"):
        name, equals, value = entry.partition(b"=")
        text = name.decode(errors="replace")
        if equals and _NAME.fullmatch(text) and text not in SET_BY_THE_RECORDING_SHELL:
            snapshot[text] = value
    return Reached(snapshot)


def observed(inside: Snapshot | None, outside: Snapshot | None, recorded: Collection[str]) -> ObservedVariables | None:
    if inside is None:
        return None
    variables = tuple(
        ObservedVariable(
            name=VariableName(name),
            set_by="activation" if outside is not None and outside.get(name) != value else "inherited",
            value=value.decode(errors="replace") if name in recorded else None,
        )
        for name, value in sorted(inside.items())
    )
    unset = sorted(set(outside or ()) - set(inside))
    return ObservedVariables(variables=variables, unset_by_activation=tuple(VariableName(name) for name in unset))


SHOWN_DIFFERENCES = 6


def described(comparison: VariableComparison | None) -> str:
    if comparison is None:
        return "not compared, one side recorded none"
    unrecorded = (
        f"values not compared for {', '.join(comparison.unrecorded)}, recorded on one side only"
        if comparison.unrecorded
        else ""
    )
    differences = comparison.differences
    if not differences:
        return f"no difference in names or origins; {unrecorded}" if unrecorded else "the same as the author's"
    ranked = sorted(differences, key=lambda difference: (not _valued(difference), difference.name))
    shown = ", ".join(_one(difference) for difference in ranked[:SHOWN_DIFFERENCES])
    more = len(ranked) - SHOWN_DIFFERENCES
    told = f"{len(ranked)} differ from the author's: {shown}" + (f", and {more} more" if more > 0 else "")
    return f"{told}; {unrecorded}" if unrecorded else told


def _valued(difference: VariableDifference) -> bool:
    author, reviewer = difference.author, difference.reviewer
    return author is not None and reviewer is not None and author.value is not None and reviewer.value is not None


def _one(difference: VariableDifference) -> str:
    author, reviewer = difference.author, difference.reviewer
    if author is None:
        return f"{difference.name} (only the reviewer's)"
    if reviewer is None:
        return f"{difference.name} (only the author's)"
    if author.set_by != reviewer.set_by:
        side = "author's" if author.set_by == "activation" else "reviewer's"
        return f"{difference.name} (set by the activation only on the {side} side)"
    return f"{difference.name} {author.value} → {reviewer.value}"
