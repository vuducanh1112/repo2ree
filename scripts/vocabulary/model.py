from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from enum import StrEnum
from typing import TYPE_CHECKING, Any, Literal

if TYPE_CHECKING:
    from repo2ree_assurance_checker.spec import Spec

Schema = Literal["ree", "protocol", "openapi", "cli", "behaviour", "exercise"]
SCHEMAS: dict[Schema, str] = {
    "ree": "schemas/ree/ree.schema.json",
    "protocol": "schemas/protocol/protocol.schema.json",
    "openapi": "schemas/openapi.json",
    "cli": "schemas/cli/cli.schema.json",
    "behaviour": "schemas/behaviour/events.schema.json",
    "exercise": "schemas/exercise/exercise.schema.json",
}


class Origin(StrEnum):
    SPEC = "spec"
    SCHEMA = "schema"
    SOURCE = "source"


class Relation(StrEnum):
    EQUALS = "equals"
    WITHIN = "within"
    DERIVED = "derived"


@dataclass(frozen=True)
class Located:
    where: str
    names: frozenset[str]


class Reader:
    def describe(self) -> str:
        raise NotImplementedError

    def read(self, context: Context) -> tuple[Located, ...]:
        raise NotImplementedError

    def claims(self) -> tuple[str, ...]:
        return ()


@dataclass(frozen=True)
class Vocabulary:
    name: str
    origin: Origin
    reader: Reader
    summary: str


@dataclass(frozen=True)
class Edge:
    target: str
    relation: Relation
    sources: tuple[str, ...]
    extras: tuple[str, ...] = ()


@dataclass(frozen=True)
class Ignored:
    site: str
    reason: str


@dataclass(frozen=True)
class Graph:
    roots: tuple[str, ...]
    vocabularies: tuple[Vocabulary, ...]
    edges: tuple[Edge, ...]
    ignored: tuple[Ignored, ...] = ()

    def vocabulary(self, name: str) -> Vocabulary:
        return next(item for item in self.vocabularies if item.name == name)


@dataclass
class Context:
    load_schema: Callable[[Schema], Any]
    load_spec: Callable[[], Spec]
    discover_sources: Callable[[frozenset[str]], dict[str, Located]]
    _schemas: dict[Schema, Any] = field(default_factory=dict)
    _spec: Spec | None = None
    _sources: dict[str, Located] | None = None

    def schema(self, name: Schema) -> Any:
        if name not in self._schemas:
            self._schemas[name] = self.load_schema(name)
        return self._schemas[name]

    def spec(self) -> Spec:
        if self._spec is None:
            self._spec = self.load_spec()
        return self._spec

    def roots(self) -> frozenset[str]:
        spec = self.spec()
        return frozenset(spec.operations) | frozenset(spec.review_operations)

    def sources(self) -> dict[str, Located]:
        if self._sources is None:
            self._sources = self.discover_sources(self.roots())
        return self._sources
