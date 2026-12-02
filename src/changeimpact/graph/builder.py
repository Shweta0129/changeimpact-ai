"""Turning parser references into graph edges.

This is where a name written in source becomes a claim about the repository.
A reference survives into the graph only when its target resolves to a
component the inventory found. Everything else — ``System``, ``Schedulable``,
``Database`` — is a platform type, counted as unresolved and dropped.

Two rules from the oracle are enforced here rather than at scoring time, so
the graph itself is correct rather than merely scoring well. Self-edges are
excluded, because an intra-class call is symbol-level detail. And a call from
a test class becomes a test reference, which is a fact about the caller that
only the inventory knows.
"""

from __future__ import annotations

from changeimpact.graph.models import (
    DependencyEdge,
    DependencyGraph,
    RelationType,
    UnresolvedReference,
)
from changeimpact.model import Component, ComponentType, Inventory
from changeimpact.parsers.models import ParsedFile, Reference, ReferenceKind

#: Reference kinds that map straight onto a relation of the same name.
_DIRECT: dict[ReferenceKind, RelationType] = {
    ReferenceKind.APEX_TYPE_REFERENCE: RelationType.APEX_TYPE_REFERENCE,
    ReferenceKind.APEX_EXTENDS: RelationType.APEX_EXTENDS,
    ReferenceKind.APEX_IMPLEMENTS: RelationType.APEX_IMPLEMENTS,
    ReferenceKind.APEX_OBJECT_REFERENCE: RelationType.APEX_OBJECT_REFERENCE,
    ReferenceKind.APEX_FIELD_REFERENCE: RelationType.APEX_FIELD_REFERENCE,
    ReferenceKind.TRIGGER_ON_OBJECT: RelationType.TRIGGER_ON_OBJECT,
    ReferenceKind.LWC_APEX_IMPORT: RelationType.LWC_APEX_IMPORT,
    ReferenceKind.LWC_SCHEMA_OBJECT_REFERENCE: RelationType.LWC_SCHEMA_OBJECT_REFERENCE,
    ReferenceKind.LWC_SCHEMA_FIELD_REFERENCE: RelationType.LWC_SCHEMA_FIELD_REFERENCE,
    ReferenceKind.FLOW_TRIGGER_OBJECT: RelationType.FLOW_TRIGGER_OBJECT,
    ReferenceKind.FLOW_OBJECT_REFERENCE: RelationType.FLOW_OBJECT_REFERENCE,
    ReferenceKind.FLOW_APEX_ACTION: RelationType.FLOW_APEX_ACTION,
    ReferenceKind.FLOW_FIELD_REFERENCE: RelationType.FLOW_FIELD_REFERENCE,
    ReferenceKind.FLOW_SUBFLOW: RelationType.FLOW_SUBFLOW,
    ReferenceKind.FIELD_OF_OBJECT: RelationType.FIELD_OF_OBJECT,
}

#: Prefixes tried when resolving a bare name, most specific first. A dotted
#: name can only be a field, so it is tried before anything else.
_RESOLUTION_ORDER: tuple[ComponentType, ...] = (
    ComponentType.CUSTOM_FIELD,
    ComponentType.APEX_CLASS,
    ComponentType.APEX_TRIGGER,
    ComponentType.LWC_BUNDLE,
    ComponentType.AURA_BUNDLE,
    ComponentType.FLOW,
    ComponentType.CUSTOM_OBJECT,
)


def build_graph(inventory: Inventory, parsed: dict[str, ParsedFile]) -> DependencyGraph:
    """Assemble the dependency graph for one repository snapshot."""
    graph = DependencyGraph()
    index = {component.id: component for component in inventory.components}

    for component in inventory.components:
        graph.add_component(
            component.id,
            type=component.type.value,
            name=component.name,
            path=component.path,
            is_test=component.is_test,
        )

    for component_id, result in sorted(parsed.items()):
        source = index.get(component_id)
        if source is None:
            continue
        for reference in result.references:
            _add_reference(graph, source, reference, inventory)

    return graph


def _add_reference(
    graph: DependencyGraph, source: Component, reference: Reference, inventory: Inventory
) -> None:
    target_id = resolve_target(reference.target, inventory)

    if target_id is None:
        graph.unresolved.append(
            UnresolvedReference(
                source=source.id, target=reference.target, location=reference.location
            )
        )
        return

    if target_id == source.id:
        # An intra-component reference. Kept out of the component graph by the
        # oracle's rules; symbol-level impact uses the parser output directly.
        return

    relation = relation_for(reference.kind, source)
    if relation is None:
        return

    graph.add_edge(
        DependencyEdge(
            source=source.id,
            target=target_id,
            relation_type=relation,
            confidence=reference.confidence,
            evidence=(reference.location,),
            members=(reference.member,) if reference.member else (),
            from_symbols=(reference.from_symbol,) if reference.from_symbol else (),
        )
    )


def relation_for(kind: ReferenceKind, source: Component) -> RelationType | None:
    """Map a parser observation onto a graph relation.

    The one context-dependent case is a method call: the same observation is a
    production dependency from a class and a test reference from a test class.
    Keeping them apart is what lets the report distinguish "this will break"
    from "this test covers it".
    """
    if kind is ReferenceKind.APEX_METHOD_CALL:
        return RelationType.TEST_REFERENCE if source.is_test else RelationType.APEX_METHOD_CALL
    return _DIRECT.get(kind)


def resolve_target(target: str, inventory: Inventory) -> str | None:
    """Find the component a reference target names, or ``None``.

    Returning ``None`` is the common case and not an error: most references in
    Apex are to platform types, which are not components in this repository.
    """
    known = inventory.ids
    for component_type in _RESOLUTION_ORDER:
        candidate = f"{component_type.value}:{target}"
        if candidate in known:
            return candidate
    return None
