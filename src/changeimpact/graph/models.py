"""The dependency graph.

Nodes are components from the inventory. Edges are typed, directed, and carry
the evidence that produced them: a reference with no source location cannot
become an edge, which is what lets every downstream finding link back to a
line of code.

Edges are deduplicated by ``(source, target, relation_type)``, matching the
oracle's scoring rule. Several references collapse into one edge holding all
of their locations.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum

import networkx as nx

from changeimpact.parsers.models import Confidence, SourceLocation


class RelationType(StrEnum):
    """Edge vocabulary.

    Distinct from :class:`~changeimpact.parsers.models.ReferenceKind` because
    some relations depend on what the endpoints turn out to be. A call from a
    test class is a test reference, and only the inventory knows which classes
    are tests.
    """

    APEX_METHOD_CALL = "APEX_METHOD_CALL"
    APEX_TYPE_REFERENCE = "APEX_TYPE_REFERENCE"
    APEX_EXTENDS = "APEX_EXTENDS"
    APEX_IMPLEMENTS = "APEX_IMPLEMENTS"
    APEX_OBJECT_REFERENCE = "APEX_OBJECT_REFERENCE"
    APEX_FIELD_REFERENCE = "APEX_FIELD_REFERENCE"
    TRIGGER_ON_OBJECT = "TRIGGER_ON_OBJECT"
    TEST_REFERENCE = "TEST_REFERENCE"
    LWC_APEX_IMPORT = "LWC_APEX_IMPORT"
    LWC_SCHEMA_OBJECT_REFERENCE = "LWC_SCHEMA_OBJECT_REFERENCE"
    LWC_SCHEMA_FIELD_REFERENCE = "LWC_SCHEMA_FIELD_REFERENCE"
    FLOW_TRIGGER_OBJECT = "FLOW_TRIGGER_OBJECT"
    FLOW_OBJECT_REFERENCE = "FLOW_OBJECT_REFERENCE"
    FLOW_APEX_ACTION = "FLOW_APEX_ACTION"
    FLOW_FIELD_REFERENCE = "FLOW_FIELD_REFERENCE"
    FLOW_SUBFLOW = "FLOW_SUBFLOW"
    FIELD_OF_OBJECT = "FIELD_OF_OBJECT"


#: Relations that exist only to describe structure. Traversing them would make
#: every field on an object look affected by a change to any other field.
CONTAINMENT_RELATIONS = frozenset({RelationType.FIELD_OF_OBJECT})


@dataclass(frozen=True, slots=True)
class DependencyEdge:
    """One typed dependency, with everything needed to justify it."""

    source: str
    target: str
    relation_type: RelationType
    confidence: Confidence
    evidence: tuple[SourceLocation, ...]
    #: Method or field names involved, for scoping impact to a changed symbol.
    members: tuple[str, ...] = ()
    #: The declarations the references were made from, e.g. ``OrderController.getOrderSummary``.
    from_symbols: tuple[str, ...] = ()

    @property
    def key(self) -> tuple[str, str, str]:
        return self.source, self.target, self.relation_type.value

    @property
    def is_confirmed(self) -> bool:
        return self.confidence is Confidence.CONFIRMED_STATIC

    def describe(self) -> str:
        member = f".{self.members[0]}" if self.members else ""
        return f"{self.source} -> {self.target}{member} ({self.relation_type.value})"

    def to_dict(self) -> dict:
        return {
            "source": self.source,
            "target": self.target,
            "relation_type": self.relation_type.value,
            "confidence": self.confidence.value,
            "members": list(self.members),
            "from_symbols": list(self.from_symbols),
            "evidence": [e.to_dict() for e in self.evidence],
        }


@dataclass(frozen=True, slots=True)
class UnresolvedReference:
    """A reference whose target is not a component in this repository.

    Usually a platform type such as ``System`` or ``Schedulable``. Counted so
    the report can say how much of the source was understood but deliberately
    not turned into an edge.
    """

    source: str
    target: str
    location: SourceLocation


class DependencyGraph:
    """Components and the typed relationships between them.

    Backed by a NetworkX multigraph keyed on relation type, so two components
    can be joined by several different kinds of relationship at once.
    """

    def __init__(self) -> None:
        self._graph = nx.MultiDiGraph()
        self._edges: dict[tuple[str, str, str], DependencyEdge] = {}
        self.unresolved: list[UnresolvedReference] = []

    # -- construction ----------------------------------------------------

    def add_component(self, component_id: str, **attributes) -> None:
        self._graph.add_node(component_id, **attributes)

    def add_edge(self, edge: DependencyEdge) -> None:
        """Add an edge, merging into an existing one with the same key.

        When the same pair is seen both statically and dynamically, the static
        observation wins: a confirmed reference proves the dependency exists,
        and the dynamic sighting adds nothing to that.
        """
        existing = self._edges.get(edge.key)
        if existing is not None:
            merged = DependencyEdge(
                source=edge.source,
                target=edge.target,
                relation_type=edge.relation_type,
                confidence=(
                    Confidence.CONFIRMED_STATIC
                    if existing.is_confirmed or edge.is_confirmed
                    else Confidence.UNRESOLVED_DYNAMIC
                ),
                evidence=_merge_locations(existing.evidence, edge.evidence),
                members=_merge_strings(existing.members, edge.members),
                from_symbols=_merge_strings(existing.from_symbols, edge.from_symbols),
            )
        else:
            merged = edge

        self._edges[edge.key] = merged
        self._graph.add_edge(
            edge.source, edge.target, key=edge.relation_type.value, edge=merged
        )

    # -- access ----------------------------------------------------------

    @property
    def nodes(self) -> list[str]:
        return sorted(self._graph.nodes)

    @property
    def edges(self) -> list[DependencyEdge]:
        return sorted(self._edges.values(), key=lambda e: e.key)

    def node_attributes(self, component_id: str) -> dict:
        return dict(self._graph.nodes.get(component_id, {}))

    def has_node(self, component_id: str) -> bool:
        return self._graph.has_node(component_id)

    def edge(self, source: str, target: str, relation: RelationType) -> DependencyEdge | None:
        return self._edges.get((source, target, relation.value))

    def outgoing(self, component_id: str) -> list[DependencyEdge]:
        """What this component depends on."""
        return sorted(
            (e for e in self._edges.values() if e.source == component_id),
            key=lambda e: e.key,
        )

    def incoming(self, component_id: str) -> list[DependencyEdge]:
        """What depends on this component. The direction impact travels."""
        return sorted(
            (e for e in self._edges.values() if e.target == component_id),
            key=lambda e: e.key,
        )

    def fan_out(self, component_id: str) -> int:
        return len({e.target for e in self.outgoing(component_id)})

    def fan_in(self, component_id: str) -> int:
        return len({e.source for e in self.incoming(component_id)})

    def cycles(self) -> list[list[str]]:
        """Dependency cycles, reported as observations rather than defects.

        Trigger frameworks and service layers legitimately contain them.
        """
        return [sorted(cycle) for cycle in nx.simple_cycles(nx.DiGraph(self._graph))]

    def counts_by_relation(self) -> dict[str, int]:
        counts: dict[str, int] = {}
        for edge in self._edges.values():
            counts[edge.relation_type.value] = counts.get(edge.relation_type.value, 0) + 1
        return dict(sorted(counts.items()))

    def to_dict(self) -> dict:
        return {
            "nodes": [
                {"id": node, **self.node_attributes(node)} for node in self.nodes
            ],
            "edges": [e.to_dict() for e in self.edges],
            "counts_by_relation": self.counts_by_relation(),
            "unresolved_reference_count": len(self.unresolved),
        }


def _merge_locations(
    left: tuple[SourceLocation, ...], right: tuple[SourceLocation, ...]
) -> tuple[SourceLocation, ...]:
    return tuple(sorted(set(left) | set(right)))


def _merge_strings(left: tuple[str, ...], right: tuple[str, ...]) -> tuple[str, ...]:
    return tuple(sorted(set(left) | set(right)))
