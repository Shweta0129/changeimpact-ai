"""Blast radius: what a change can reach, and why.

Impact travels against the direction of dependency. If the trigger calls the
service, a change to the service reaches the trigger, so traversal follows
incoming edges.

Two rules shape the result. Confirmed and dynamic edges are kept apart, so a
component reachable only through a runtime-resolved reference is reported as
unresolved rather than counted as affected. And containment edges are not
traversed: a field belongs to its object, but that does not make every other
field on the object affected by a change to one of them.

Every reached component carries the path that reached it. A depth number with
no path is an assertion; a path is evidence.
"""

from __future__ import annotations

from collections import deque
from dataclasses import dataclass

from changeimpact.graph.models import (
    CONTAINMENT_RELATIONS,
    DependencyEdge,
    DependencyGraph,
)

DEFAULT_MAX_DEPTH = 5


@dataclass(frozen=True, slots=True)
class ImpactPath:
    """How a change reached one component.

    ``edges`` runs from the origin outward, so the first edge starts at the
    changed component and the last ends at the reached one.
    """

    component_id: str
    depth: int
    edges: tuple[DependencyEdge, ...]

    @property
    def origin(self) -> str:
        return self.edges[0].target if self.edges else self.component_id

    def describe(self) -> str:
        """A one-line explanation, origin first."""
        if not self.edges:
            return self.component_id
        pieces = [self.edges[-1].source]
        for edge in reversed(self.edges):
            member = f".{edge.members[0]}" if edge.members else ""
            pieces.append(f"--{edge.relation_type.value}{member}--> {edge.target}")
        return " ".join(pieces)

    def to_dict(self) -> dict:
        return {
            "component_id": self.component_id,
            "depth": self.depth,
            "explanation": self.describe(),
            "edges": [e.to_dict() for e in self.edges],
        }


@dataclass(slots=True)
class BlastRadius:
    """Everything a set of changed components can reach."""

    origins: tuple[str, ...]
    #: Confirmed reachability, shortest path wins, keyed by component id.
    affected: dict[str, ImpactPath]
    #: Reachable only through a reference resolved at runtime.
    unresolved: dict[str, ImpactPath]
    max_depth: int
    truncated: bool = False

    def by_depth(self) -> dict[int, list[str]]:
        buckets: dict[int, list[str]] = {}
        for component_id, path in self.affected.items():
            buckets.setdefault(path.depth, []).append(component_id)
        return {depth: sorted(ids) for depth, ids in sorted(buckets.items())}

    def depth_of(self, component_id: str) -> int | None:
        path = self.affected.get(component_id)
        return path.depth if path else None

    def to_dict(self) -> dict:
        return {
            "origins": list(self.origins),
            "max_depth": self.max_depth,
            "truncated": self.truncated,
            "by_depth": {str(k): v for k, v in self.by_depth().items()},
            "affected": [p.to_dict() for p in _ordered(self.affected)],
            "unresolved": [p.to_dict() for p in _ordered(self.unresolved)],
        }


def blast_radius(
    graph: DependencyGraph,
    origins: list[str],
    max_depth: int = DEFAULT_MAX_DEPTH,
    *,
    follow_containment: bool = False,
) -> BlastRadius:
    """Breadth-first search backwards from ``origins``.

    Breadth-first rather than depth-first because the shortest path is the one
    worth showing: a reviewer wants the most direct reason a component is
    affected, not the longest.
    """
    known = [o for o in origins if graph.has_node(o)]
    affected: dict[str, ImpactPath] = {}
    unresolved: dict[str, ImpactPath] = {}
    seen = set(known)
    truncated = False

    queue: deque[tuple[str, int, tuple[DependencyEdge, ...], bool]] = deque(
        (origin, 0, (), True) for origin in known
    )

    while queue:
        component_id, depth, trail, all_confirmed = queue.popleft()

        if depth >= max_depth:
            if graph.incoming(component_id):
                truncated = True
            continue

        for edge in graph.incoming(component_id):
            if not follow_containment and edge.relation_type in CONTAINMENT_RELATIONS:
                continue
            if edge.source in known:
                continue  # An origin is the cause, not a casualty.

            path_confirmed = all_confirmed and edge.is_confirmed
            bucket = affected if path_confirmed else unresolved
            other = unresolved if path_confirmed else affected

            if edge.source in bucket:
                continue
            # A confirmed route supersedes a dynamic one found earlier.
            if path_confirmed:
                other.pop(edge.source, None)
            elif edge.source in other:
                continue

            path = ImpactPath(
                component_id=edge.source, depth=depth + 1, edges=(*trail, edge)
            )
            bucket[edge.source] = path

            if edge.source not in seen or path_confirmed:
                seen.add(edge.source)
                queue.append((edge.source, depth + 1, path.edges, path_confirmed))

    return BlastRadius(
        origins=tuple(known),
        affected=affected,
        unresolved=unresolved,
        max_depth=max_depth,
        truncated=truncated,
    )


def explain_path(
    graph: DependencyGraph, source: str, target: str, max_depth: int = 6
) -> ImpactPath | None:
    """The shortest dependency path from ``source`` to ``target``, if any."""
    if not graph.has_node(source) or not graph.has_node(target):
        return None

    queue: deque[tuple[str, tuple[DependencyEdge, ...]]] = deque([(source, ())])
    seen = {source}

    while queue:
        current, trail = queue.popleft()
        if len(trail) >= max_depth:
            continue
        for edge in graph.outgoing(current):
            if edge.target in seen:
                continue
            path = (*trail, edge)
            if edge.target == target:
                return ImpactPath(component_id=target, depth=len(path), edges=path)
            seen.add(edge.target)
            queue.append((edge.target, path))
    return None


def _ordered(paths: dict[str, ImpactPath]) -> list[ImpactPath]:
    return sorted(paths.values(), key=lambda p: (p.depth, p.component_id))
