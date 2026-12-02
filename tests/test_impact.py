"""Change detection, impact analysis and scoring against the oracle."""

from __future__ import annotations

import json
import shutil
from pathlib import Path

import pytest

from changeimpact.evaluation import evaluate_graph, score_scenarios
from changeimpact.graph.builder import build_graph
from changeimpact.impact.changes import ChangeKind, FindingCategory, Severity
from changeimpact.impact.engine import analyse_snapshot, analyse_snapshots
from changeimpact.impact.snapshots import (
    ChangeStatus,
    GitUnavailable,
    changed_files,
    export_ref,
    resolve_ref,
)
from changeimpact.ingest.inventory import scan
from changeimpact.parsers import parse_inventory

REPO_ROOT = Path(__file__).resolve().parents[1]
SUBPATH = "fixtures/salesforce-demo"


@pytest.fixture
def report(base_project: Path, head_project: Path):
    return analyse_snapshots(base_project, head_project, "main", "feature/discount-cap")


# --------------------------------------------------------------------------
# Snapshots
# --------------------------------------------------------------------------


def test_export_ref_materialises_a_revision(tmp_path: Path, oracle: dict) -> None:
    snapshot = export_ref(REPO_ROOT, oracle["base_ref"], tmp_path / "x", SUBPATH)
    assert (snapshot.root / "sfdx-project.json").is_file()
    legacy = "force-app/main/default/objects/Order__c/fields/Legacy_Code__c.field-meta.xml"
    assert (snapshot.root / legacy).is_file(), "base still has the field"


def test_export_of_an_unknown_ref_raises(tmp_path: Path) -> None:
    with pytest.raises(GitUnavailable):
        export_ref(REPO_ROOT, "no-such-ref", tmp_path / "y", SUBPATH)


def test_resolve_ref_returns_a_commit(oracle: dict) -> None:
    assert len(resolve_ref(REPO_ROOT, oracle["base_ref"])) == 40


def test_changed_files_reports_the_deletion(oracle: dict) -> None:
    changes = changed_files(REPO_ROOT, oracle["base_ref"], oracle["head_ref"], SUBPATH)
    deleted = [c for c in changes if c.status is ChangeStatus.DELETED]
    assert [c.path for c in deleted] == [
        "force-app/main/default/objects/Order__c/fields/Legacy_Code__c.field-meta.xml"
    ]
    assert any(c.status is ChangeStatus.MODIFIED for c in changes)


# --------------------------------------------------------------------------
# Change detection
# --------------------------------------------------------------------------


def test_changed_components_are_the_four_touched_files(report) -> None:
    assert report.changes.changed_component_ids == [
        "ApexClass:OrderController",
        "ApexClass:OrderDiscountAction",
        "ApexClass:OrderService",
        "ApexClass:OrderServiceTest",
        "CustomField:Order__c.Legacy_Code__c",
    ]


def test_only_declaration_changes_become_origins(report) -> None:
    """The point of the distinction: updated call sites do not cause impact."""
    assert report.changes.origin_ids == [
        "ApexClass:OrderService",
        "CustomField:Order__c.Legacy_Code__c",
    ]
    assert "ApexClass:OrderController" not in report.changes.origin_ids


def test_signature_change_is_detected_with_both_signatures(report) -> None:
    change = next(
        s
        for s in report.changes.symbols
        if s.qualified_name == "OrderService.calculateDiscount"
    )
    assert change.kind is ChangeKind.MODIFIED
    assert change.detail == "signature changed"
    assert change.before == "Decimal OrderService.calculateDiscount(Decimal, String)"
    assert change.after == "Decimal OrderService.calculateDiscount(Decimal, String, Boolean)"
    assert change.is_declaration_change is True


def test_added_constant_is_detected(report) -> None:
    added = [s for s in report.changes.symbols if s.kind is ChangeKind.ADDED]
    assert "OrderService.MAX_DISCOUNT" in {s.qualified_name for s in added}


def test_body_change_with_an_unchanged_signature_is_detected(report) -> None:
    change = next(
        s
        for s in report.changes.symbols
        if s.qualified_name == "OrderController.getOrderSummary"
    )
    assert change.detail == "body changed"
    assert change.is_declaration_change is False


# --------------------------------------------------------------------------
# Findings
# --------------------------------------------------------------------------


def categories(report) -> set[FindingCategory]:
    return {f.category for f in report.findings}


def test_signature_change_raises_a_breaking_change_finding(report) -> None:
    assert FindingCategory.POTENTIAL_BREAKING_CHANGE in categories(report)
    finding = next(
        f
        for f in report.findings
        if f.category is FindingCategory.POTENTIAL_BREAKING_CHANGE
    )
    assert finding.severity is Severity.HIGH
    assert finding.evidence


def test_deleted_field_with_a_surviving_reader_is_a_broken_reference(report) -> None:
    broken = [f for f in report.findings if f.category is FindingCategory.BROKEN_REFERENCE]
    assert broken
    assert broken[0].component_id == "ApexClass:OrderValidator"
    assert broken[0].evidence[0].line == 12


def test_behaviour_change_is_reported_for_an_unchanged_signature(report) -> None:
    behaviour = [f for f in report.findings if f.category is FindingCategory.BEHAVIOUR_CHANGE]
    assert {f.symbol for f in behaviour} >= {"OrderController.getOrderSummary"}


def test_coverage_gap_is_stated_rather_than_left_empty(report) -> None:
    assert FindingCategory.TEST_COVERAGE_GAP in categories(report)


def test_findings_are_ordered_by_severity(report) -> None:
    severities = [f.severity for f in report.findings]
    assert severities == sorted(
        severities, key=lambda s: ["high", "medium", "low", "info"].index(s.value)
    )


def test_oracle_finding_categories_are_all_produced(report, oracle: dict) -> None:
    expected = {
        line.split(":", 1)[0]
        for scenario in oracle["impact_scenarios"]
        for line in scenario["expected_findings"]
    }
    produced = {f.category.value for f in report.findings}
    assert expected <= produced, f"missing {sorted(expected - produced)}"


# --------------------------------------------------------------------------
# Blast radius and reporting
# --------------------------------------------------------------------------


def test_combined_radius_covers_both_changes(report) -> None:
    by_depth = report.radius.by_depth()
    assert "ApexClass:OrderValidator" in by_depth[1]  # from the deleted field
    assert "ApexTrigger:OrderTrigger" in by_depth[1]  # from the service
    assert sorted(by_depth[2]) == ["Flow:OrderApproval", "LwcBundle:orderSummary"]


def test_related_tests_are_existing_tests_not_claims_of_execution(report) -> None:
    assert report.related_tests == ["ApexClass:OrderServiceTest"]


def test_limitations_are_always_stated(report) -> None:
    assert report.limitations
    assert any("managed packages" in note for note in report.limitations)
    assert any("runtime" in note for note in report.limitations)


def test_report_serialises(report) -> None:
    payload = json.loads(json.dumps(report.to_dict()))
    assert payload["origins"] == [
        "ApexClass:OrderService",
        "CustomField:Order__c.Legacy_Code__c",
    ]
    assert payload["impact"]["affected"]


def test_identical_snapshots_produce_no_change(base_project: Path, tmp_path: Path) -> None:
    twin = tmp_path / "twin"
    shutil.copytree(base_project, twin)
    report = analyse_snapshots(base_project, twin, "a", "b")
    assert report.changes.components == []
    assert report.changes.origin_ids == []
    assert report.radius.affected == {}


# --------------------------------------------------------------------------
# Scoring against the oracle
# --------------------------------------------------------------------------


@pytest.fixture
def evaluation(base_project: Path, head_project: Path, oracle: dict):
    base = analyse_snapshot(base_project, "base")
    head = analyse_snapshot(head_project, "head")
    result = evaluate_graph(base.graph, oracle)
    result.scenarios = score_scenarios(oracle, base.graph, head.graph)
    return result


def test_no_edge_is_invented(evaluation) -> None:
    assert evaluation.false_positive_detail == []


def test_no_edge_is_missed(evaluation) -> None:
    assert evaluation.false_negative_detail == []


def test_every_oracle_node_is_found(evaluation) -> None:
    assert evaluation.node_score.recall == 1.0
    assert evaluation.node_score.precision == 1.0


def test_forbidden_edges_are_not_produced(evaluation) -> None:
    assert evaluation.forbidden_violations == []


def test_both_scenarios_reproduce_exactly(evaluation) -> None:
    for scenario in evaluation.scenarios:
        assert scenario.exact_match, (
            f"{scenario.scenario_id}: missing={scenario.missing} "
            f"unexpected={scenario.unexpected} wrong_depth={scenario.wrong_depth}"
        )


def test_evaluation_is_clean(evaluation) -> None:
    assert evaluation.is_clean


def test_markdown_table_is_emitted(evaluation) -> None:
    table = evaluation.to_markdown()
    assert "| Relationship type |" in table
    assert "**All relationships**" in table


def test_scoring_counts_a_wrong_confidence_as_wrong(base_project: Path, oracle: dict) -> None:
    """An edge claimed as confirmed when it is dynamic is not a near miss."""
    inventory = scan(base_project)
    graph = build_graph(inventory, parse_inventory(inventory, base_project))

    tampered = json.loads(json.dumps(oracle))
    for edge in tampered["edges"]:
        if edge["source"] == "ApexClass:LegacyOrderJob":
            edge["confidence"] = "CONFIRMED_STATIC"

    result = evaluate_graph(graph, tampered)
    assert result.overall.false_negatives > 0
    assert result.overall.recall < 1.0
