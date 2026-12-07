from __future__ import annotations

from repo2ree_protocol.history import CompletedOperation
from repo2ree_ree.model import Ree


def check(attempt: CompletedOperation, before: Ree, after: Ree, changed: frozenset[str]) -> None:
    pass
