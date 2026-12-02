"""The dependency graph: resolution, typing and traversal."""

from __future__ import annotations

from pathlib import Path

import pytest

from changeimpact.graph.builder import build_graph, resolve_target
from changeimpact.graph.models import DependencyEdge, DependencyGraph, RelationType
from changeimpact.graph.traversal import blast_radius, explain_path
from changeimpact.ingest.inventory import scan
from changeimpact.parsers import parse_inventory
from changeimpact.parsers.models import Confidence, SourceLocation


@pytest.fixture
def built(base_project: Path):
    inventory = scan(base_project)
    return inventory, build_graph(inventory, parse_inventory(inventory, base_project))


# --------------------------------------------------------------------------
# Resolution
# --------------------------------------------------------------------------


def test_platform_types_do_not_become_nodes(built) -> None:
    """System, String and Schedulable are referenced but are not components."""
    _, graph = built
    for name in ("System", "String", "Schedulable", "Database", "Type", "SObject"):
        assert not any(node.endswith(f":{name}") for node in graph.nodes)


def test_unresolved_references_are_counted_not_discarded(built) -> None:
    _, graph = built
    assert graph.unresolved, "platform references should be recorded"
    assert any(u.target == "System" for u in graph.unresolved)


def test_dotted_targets_resolve_to_fields(built) -> None:
    inventory, _ = built
    assert (
        resolve_target("Order__c.Status__c", inventory)
        == "CustomField:Order__c.Status__c"
    )
    assert resolve_target("Order__c", inventory) == "CustomObject:Order__c"
    assert resolve_target("Nonexistent", inventory) is None


def test_self_edges_are_excluded(built) -> None:
    """An unqualified call inside a class is symbol detail, not a dependency."""
    _, graph = built
    assert not [e for e in graph.edges if e.source == e.target]


def test_calls_from_a_test_class_become_test_references(built) -> None:
    _, graph = built
    edge = graph.edge(
        "ApexClass:OrderServiceTest", "ApexClass:OrderService", RelationType.TEST_REFERENCE
    )
    assert edge is not None
    assert edge.members == ("calculateDiscount",)
    assert (
        graph.edge(
            "ApexClass:OrderServiceTest",
            "ApexClass:OrderService",
            RelationType.APEX_METHOD_CALL,
        )
        is None
    )


def test_calls_from_a_production_class_stay_method_calls(built) -> None:
    _, graph = built
    assert (
        graph.edge(
            "ApexClass:OrderController",
            "ApexClass:OrderService",
            RelationType.APEX_METHOD_CALL,
        )
        is not None
    )


def test_edges_carry_their_evidence(built) -> None:
    _, graph = built
    edge = graph.edge(
        "ApexTrigger:OrderTrigger", "ApexClass:OrderService", RelationType.APEX_METHOD_CALL
    )
    assert edge is not None
    assert [e.line for e in edge.evidence] == [7]
    assert edge.from_symbols == ("OrderTrigger",)


def test_repeated_references_merge_into_one_edge(built) -> None:
    _, graph = built
    edge = graph.edge(
        "ApexClass:OrderController",
        "CustomField:Order__c.Total_Amount__c",
        RelationType.APEX_FIELD_REFERENCE,
    )
    assert edge is not None
    assert sorted(e.line for e in edge.evidence) == [9, 17, 18]


def test_fan_in_and_fan_out(built) -> None:
    _, graph = built
    assert graph.fan_in("ApexClass:OrderService") >= 4
    assert graph.fan_out("ApexTrigger:OrderTrigger") == 3


# --------------------------------------------------------------------------
# Merging
# --------------------------------------------------------------------------


def edge(source: str, target: str, confidence: Confidence, line: int) -> DependencyEdge:
    return DependencyEdge(
        source=source,
        target=target,
        relation_type=RelationType.APEX_METHOD_CALL,
        confidence=confidence,
        evidence=(SourceLocation("a.cls", line),),
    )


def test_a_confirmed_sighting_outranks_a_dynamic_one() -> None:
    graph = DependencyGraph()
    graph.add_edge(edge("A", "B", Confidence.UNRESOLVED_DYNAMIC, 1))
    graph.add_edge(edge("A", "B", Confidence.CONFIRMED_STATIC, 2))
    merged = graph.edge("A", "B", RelationType.APEX_METHOD_CALL)
    assert merged is not None
    assert merged.confidence is Confidence.CONFIRMED_STATIC
    assert len(merged.evidence) == 2


def test_dynamic_alone_stays_dynamic() -> None:
    graph = DependencyGraph()
    graph.add_edge(edge("A", "B", Confidence.UNRESOLVED_DYNAMIC, 1))
    graph.add_edge(edge("A", "B", Confidence.UNRESOLVED_DYNAMIC, 5))
    merged = graph.edge("A", "B", RelationType.APEX_METHOD_CALL)
    assert merged is not None
    assert merged.confidence is Confidence.UNRESOLVED_DYNAMIC


# --------------------------------------------------------------------------
# Traversal
# --------------------------------------------------------------------------


def test_blast_radius_matches_the_expected_depths(built) -> None:
    _, graph = built
    radius = blast_radius(graph, ["ApexClass:OrderService"])
    assert radius.by_depth() == {
        1: [
            "ApexClass:OrderController",
            "ApexClass:OrderDiscountAction",
            "ApexClass:OrderServiceTest",
            "ApexTrigger:OrderTrigger",
        ],
        2: ["Flow:OrderApproval", "LwcBundle:orderSummary"],
    }


def test_dynamic_reachability_is_separated_from_confirmed(built) -> None:
    _, graph = built
    radius = blast_radius(graph, ["ApexClass:OrderService"])
    assert sorted(radius.unresolved) == ["ApexClass:LegacyOrderJob"]
    assert "ApexClass:LegacyOrderJob" not in radius.affected


def test_every_affected_component_carries_a_path(built) -> None:
    _, graph = built
    radius = blast_radius(graph, ["ApexClass:OrderService"])
    for component_id, path in radius.affected.items():
        assert path.edges, f"{component_id} has no explanation"
        assert path.edges[-1].source == component_id
        assert len(path.edges) == path.depth


def test_two_hop_path_names_the_intermediate(built) -> None:
    _, graph = built
    radius = blast_radius(graph, ["ApexClass:OrderService"])
    explanation = radius.affected["LwcBundle:orderSummary"].describe()
    assert "OrderController" in explanation
    assert explanation.startswith("LwcBundle:orderSummary")


def test_containment_edges_are_not_traversed(built) -> None:
    """A change to one field must not reach every other field on the object."""
    _, graph = built
    radius = blast_radius(graph, ["CustomObject:Order__c"])
    assert not any(c.startswith("CustomField:") for c in radius.affected)


def test_depth_limit_truncates_and_says_so(built) -> None:
    _, graph = built
    radius = blast_radius(graph, ["ApexClass:OrderService"], max_depth=1)
    assert set(radius.by_depth()) == {1}
    assert radius.truncated is True


def test_origins_are_not_reported_as_affected(built) -> None:
    _, graph = built
    radius = blast_radius(graph, ["ApexClass:OrderService", "ApexClass:OrderController"])
    assert "ApexClass:OrderService" not in radius.affected
    assert "ApexClass:OrderController" not in radius.affected


def test_unknown_origin_yields_an_empty_radius(built) -> None:
    _, graph = built
    radius = blast_radius(graph, ["ApexClass:DoesNotExist"])
    assert radius.affected == {}
    assert radius.origins == ()


def test_explain_path_finds_the_two_hop_route(built) -> None:
    _, graph = built
    path = explain_path(graph, "LwcBundle:orderSummary", "ApexClass:OrderService")
    assert path is not None
    assert path.depth == 2
    assert path.edges[0].target == "ApexClass:OrderController"


def test_explain_path_returns_none_when_unrelated(built) -> None:
    _, graph = built
    assert explain_path(graph, "ApexClass:OrderService", "LwcBundle:orderSummary") is None


def test_the_fixture_has_no_dependency_cycles(built) -> None:
    _, graph = built
    assert graph.cycles() == []
