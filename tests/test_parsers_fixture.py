"""Parser output measured against the fixture oracle.

Phase 3's acceptance test. The oracle lists every dependency edge in the
fixture with its evidence lines. Edges are built in Phase 4, but the raw
material has to be present now: for each edge the oracle asserts, the parser
must have produced a reference to that target, with that confidence, at those
lines.

Relation type is deliberately not compared. The oracle names edges in the
graph's vocabulary — a call from a test class is a ``TEST_REFERENCE``, which
depends on knowing the caller is a test — while a parser only sees a method
call. Mapping one to the other is the graph layer's job.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from changeimpact.ingest.inventory import scan
from changeimpact.parsers import SUPPORTED_TYPES, parse_inventory, unsupported_types
from changeimpact.parsers.models import Confidence, ReferenceKind


@pytest.fixture
def parsed(base_project: Path):
    inventory = scan(base_project)
    return inventory, parse_inventory(inventory, base_project)


def resolve(target: str, inventory) -> str | None:
    """Map a reference target written in source onto a component id.

    A bare name may be an Apex class, a trigger, an LWC bundle or an object; a
    dotted name is a field. Anything that matches nothing is a reference to a
    platform type, which is not a component.
    """
    for prefix in ("CustomField", "ApexClass", "ApexTrigger", "LwcBundle", "Flow", "CustomObject"):
        candidate = f"{prefix}:{target}"
        if candidate in inventory.ids:
            return candidate
    return None


def test_every_oracle_edge_has_supporting_parser_evidence(parsed, oracle: dict) -> None:
    inventory, results = parsed
    problems: list[str] = []

    for edge in oracle["edges"]:
        source_id = edge["source"]
        expected_target = edge["target"]
        expected_lines = {e["line"] for e in edge["evidence"]}
        expected_confidence = Confidence(edge["confidence"])

        result = results.get(source_id)
        if result is None:
            problems.append(f"{source_id}: no parse result")
            continue

        matching = [
            r
            for r in result.references
            if resolve(r.target, inventory) == expected_target
            and r.confidence is expected_confidence
        ]
        if not matching:
            problems.append(
                f"{source_id} -> {expected_target} ({expected_confidence.value}): "
                "no reference found"
            )
            continue

        found_lines = {r.location.line for r in matching}
        missing = expected_lines - found_lines
        if missing:
            problems.append(
                f"{source_id} -> {expected_target}: missing evidence at lines "
                f"{sorted(missing)} (found {sorted(found_lines)})"
            )

    assert not problems, "\n".join(problems)


def test_forbidden_edges_are_not_produced(parsed, oracle: dict) -> None:
    """The must_not_contain list, checked at the reference level."""
    inventory, results = parsed
    violations: list[str] = []

    for forbidden in oracle["must_not_contain"]:
        source_id = forbidden["source"]
        result = results.get(source_id)
        if result is None:
            continue
        for reference in result.references:
            if resolve(reference.target, inventory) != forbidden["target"]:
                continue
            if "confidence" in forbidden:
                if reference.confidence.value == forbidden["confidence"]:
                    violations.append(
                        f"{source_id} -> {forbidden['target']} claimed as "
                        f"{forbidden['confidence']} at line {reference.location.line}"
                    )
            else:
                violations.append(
                    f"{source_id} -> {forbidden['target']} at line {reference.location.line}"
                )

    assert not violations, "\n".join(violations)


def test_the_lwc_does_not_reach_the_service_directly(parsed) -> None:
    """The headline two-hop case, stated positively."""
    inventory, results = parsed
    bundle = results["LwcBundle:orderSummary"]
    resolved = {resolve(r.target, inventory) for r in bundle.references}
    assert "ApexClass:OrderController" in resolved
    assert "ApexClass:OrderService" not in resolved


def test_dynamic_references_are_never_confirmed(parsed) -> None:
    _, results = parsed
    legacy = results["ApexClass:LegacyOrderJob"]
    to_service = [r for r in legacy.references if r.target == "OrderService"]
    assert to_service
    assert all(r.confidence is Confidence.UNRESOLVED_DYNAMIC for r in to_service)


def test_dynamic_soql_execution_is_reported_as_a_limitation(parsed) -> None:
    _, results = parsed
    legacy = results["ApexClass:LegacyOrderJob"]
    assert any("runtime" in w.detail for w in legacy.warnings)


def test_every_component_type_in_the_fixture_has_a_parser(parsed) -> None:
    inventory, _ = parsed
    assert unsupported_types(inventory) == set()
    assert {c.type for c in inventory.components} <= SUPPORTED_TYPES


def test_the_fixture_parses_without_warnings_except_the_dynamic_one(parsed) -> None:
    """Warnings are meaningful, so the clean fixture should produce exactly one."""
    _, results = parsed
    warnings = [
        (component_id, w.detail)
        for component_id, result in results.items()
        for w in result.warnings
    ]
    assert len(warnings) == 1, warnings
    assert warnings[0][0] == "ApexClass:LegacyOrderJob"


def test_changed_method_signature_is_visible_between_revisions(
    base_project: Path, head_project: Path
) -> None:
    """What Phase 4 will compare: the signature itself must differ."""
    base = parse_inventory(scan(base_project), base_project)["ApexClass:OrderService"]
    head = parse_inventory(scan(head_project), head_project)["ApexClass:OrderService"]

    before = base.symbol("OrderService.calculateDiscount")
    after = head.symbol("OrderService.calculateDiscount")
    assert before is not None and after is not None
    assert before.signature == "Decimal OrderService.calculateDiscount(Decimal, String)"
    assert after.signature == "Decimal OrderService.calculateDiscount(Decimal, String, Boolean)"
    assert before.is_public_api and after.is_public_api


def test_deleted_field_still_has_a_reader_at_head(head_project: Path) -> None:
    """The broken-reference case: nothing declares the field, something reads it."""
    inventory = scan(head_project)
    results = parse_inventory(inventory, head_project)

    assert "CustomField:Order__c.Legacy_Code__c" not in inventory.ids
    validator = results["ApexClass:OrderValidator"]
    assert "Order__c.Legacy_Code__c" in validator.targets(ReferenceKind.APEX_FIELD_REFERENCE)
