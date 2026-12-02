"""Integrity tests for the ground-truth fixture.

The engine is scored against ``expected_graph.json``, so a mistake in that file
silently corrupts every accuracy number the project reports. These tests check
the oracle itself: that it is well formed, that every node it names exists on
disk, and that every piece of evidence points at a real line of a real file.

They run before any engine code exists and must stay green for the life of the
project.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

FIXTURE_ROOT = Path(__file__).resolve().parents[1] / "fixtures" / "salesforce-demo"
ORACLE_PATH = FIXTURE_ROOT / "expected_graph.json"


@pytest.fixture(scope="module")
def oracle() -> dict:
    return json.loads(ORACLE_PATH.read_text(encoding="utf-8"))


def test_oracle_file_exists() -> None:
    assert ORACLE_PATH.is_file(), f"Ground truth missing at {ORACLE_PATH}"


def test_fixture_is_a_salesforce_dx_project() -> None:
    assert (FIXTURE_ROOT / "sfdx-project.json").is_file()
    assert (FIXTURE_ROOT / "force-app" / "main" / "default").is_dir()


def test_node_ids_are_unique(oracle: dict) -> None:
    ids = [n["id"] for n in oracle["nodes"]]
    duplicates = {i for i in ids if ids.count(i) > 1}
    assert not duplicates, f"Duplicate node ids: {sorted(duplicates)}"


def test_every_node_path_exists(oracle: dict) -> None:
    missing = [n["id"] for n in oracle["nodes"] if not (FIXTURE_ROOT / n["path"]).exists()]
    assert not missing, f"Nodes point at paths that do not exist: {missing}"


def test_every_edge_endpoint_is_a_declared_node(oracle: dict) -> None:
    known = {n["id"] for n in oracle["nodes"]}
    dangling = []
    for edge in oracle["edges"]:
        for side in ("source", "target"):
            if edge[side] not in known:
                dangling.append(f"{edge[side]} ({side} of {edge['source']} -> {edge['target']})")
    assert not dangling, f"Edges reference undeclared nodes: {dangling}"


def test_edges_are_deduplicated(oracle: dict) -> None:
    """The scoring rules collapse repeats, so the oracle must not contain any."""
    seen: set[tuple[str, str, str]] = set()
    repeats = []
    for edge in oracle["edges"]:
        key = (edge["source"], edge["target"], edge["relation_type"])
        if key in seen:
            repeats.append(key)
        seen.add(key)
    assert not repeats, f"Duplicate (source, target, relation_type) triples: {repeats}"


def test_no_self_edges(oracle: dict) -> None:
    loops = [e for e in oracle["edges"] if e["source"] == e["target"]]
    assert not loops, f"Self-edges are excluded by the scoring rules: {loops}"


def test_confidence_values_are_declared(oracle: dict) -> None:
    allowed = set(oracle["confidence_levels"])
    unknown = {e["confidence"] for e in oracle["edges"]} - allowed
    assert not unknown, f"Undeclared confidence values: {sorted(unknown)}"


def test_every_evidence_location_resolves(oracle: dict) -> None:
    """Each evidence entry must name a file that exists and a line within it."""
    problems = []
    for edge in oracle["edges"]:
        label = f"{edge['source']} -> {edge['target']} ({edge['relation_type']})"
        for item in edge["evidence"]:
            path = FIXTURE_ROOT / item["file"]
            if not path.is_file():
                problems.append(f"{label}: missing file {item['file']}")
                continue
            line_count = len(path.read_text(encoding="utf-8").splitlines())
            if not 1 <= item["line"] <= line_count:
                problems.append(
                    f"{label}: line {item['line']} outside {item['file']} (1..{line_count})"
                )
    assert not problems, "Unresolvable evidence:\n" + "\n".join(problems)


def test_impact_scenarios_reference_known_nodes(oracle: dict) -> None:
    known = {n["id"] for n in oracle["nodes"]}
    problems = []
    for scenario in oracle["impact_scenarios"]:
        buckets = list(scenario["expected_affected"].values())
        buckets += [
            scenario["changed_components"],
            scenario["expected_unresolved"],
            scenario["expected_related_tests"],
        ]
        for bucket in buckets:
            for node_id in bucket:
                if node_id not in known:
                    problems.append(f"{scenario['id']}: unknown node {node_id}")
    assert not problems, f"Scenarios reference undeclared nodes: {problems}"


def test_affected_sets_do_not_overlap_between_depths(oracle: dict) -> None:
    """A component belongs to exactly one depth: the shortest path that reaches it."""
    problems = []
    for scenario in oracle["impact_scenarios"]:
        seen: set[str] = set()
        for depth, members in scenario["expected_affected"].items():
            clash = seen & set(members)
            if clash:
                problems.append(f"{scenario['id']}: {sorted(clash)} repeated at {depth}")
            seen |= set(members)
    assert not problems, f"Overlapping depth buckets: {problems}"


def test_must_not_contain_entries_are_absent_from_edges(oracle: dict) -> None:
    """The negative cases must not contradict the positive ones."""
    contradictions = []
    for forbidden in oracle["must_not_contain"]:
        for edge in oracle["edges"]:
            if edge["source"] != forbidden["source"] or edge["target"] != forbidden["target"]:
                continue
            # A forbidden entry pinned to a confidence only bans that confidence.
            if "confidence" in forbidden:
                if edge["confidence"] == forbidden["confidence"]:
                    contradictions.append(f"{edge['source']} -> {edge['target']}")
            else:
                contradictions.append(f"{edge['source']} -> {edge['target']}")
    assert not contradictions, f"Oracle asserts and forbids the same edge: {contradictions}"


def test_dynamic_reference_is_marked_dynamic(oracle: dict) -> None:
    """The headline honesty case: LegacyOrderJob must never be confirmed."""
    legacy = [e for e in oracle["edges"] if e["source"] == "ApexClass:LegacyOrderJob"]
    assert legacy, "Expected the dynamic-reference negative case to be present"
    assert all(e["confidence"] == "UNRESOLVED_DYNAMIC" for e in legacy)
