from __future__ import annotations

from dataclasses import dataclass

from repo2ree_ree.capture import Capture
from repo2ree_ree.model import Ree
from repo2ree_ree.primitives import VariableName


@dataclass(frozen=True)
class CapturePolicy:
    recorded_variables: tuple[VariableName, ...] = ()
    turned_off: frozenset[Capture] = frozenset()

    def captures(self, capture: Capture) -> bool:
        return capture not in self.turned_off


def author_capture(ree: Ree) -> CapturePolicy:
    definition = ree.subject.definition
    return CapturePolicy(
        recorded_variables=definition.recorded_variables or (),
        turned_off=frozenset(definition.turned_off_captures or ()),
    )
