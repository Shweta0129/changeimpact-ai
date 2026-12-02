"""Scoring the engine against hand-written ground truth.

The product's claim is that its accuracy is measured rather than asserted, so
this module is as much a deliverable as the engine. It compares a built graph
against the fixture oracle and reports precision and recall for every
relationship type, plus the impact sets for each labelled scenario.

Confidence is part of correctness. An edge reported as confirmed when the
oracle says it is dynamic is counted as wrong, not as a near miss. Claiming
certainty about a runtime-resolved reference is the specific failure this
project exists to avoid.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path

from changeimpact.graph.models import DependencyGraph
from changeimpact.graph.traversal import BlastRadius, blast_radius

EdgeKey = tuple[str, str, str, str]  # source, target, relation_type, confidence


@dataclass(frozen=True, slots=True)
class Score:
    """Precision and recall for one relationship type, or overall."""

    label: str
    true_positives: int
    false_positives: int
    false_negatives: int

    @property
    def expected(self) -> int:
        return self.true_positives + self.false_negatives

    @property
    def reported(self) -> int:
        return self.true_positives + self.false_positives

    @property
    def precision(self) -> float:
        """Of what was reported, how much was right. 1.0 when nothing was reported."""
        return 1.0 if self.reported == 0 else self.true_positives / self.reported

    @property
    def recall(self) -> float:
        """Of what exists, how much was found. 1.0 when nothing was expected."""
        return 1.0 if self.expected == 0 else self.true_positives / self.expected

    @property
    def f1(self) -> float:
        total = self.precision + self.recall
        return 0.0 if total == 0 else 2 * self.precision * self.recall / total

    def to_dict(self) -> dict:
        return {
            "label": self.label,
            "expected": self.expected,
            "reported": self.reported,
            "true_positives": self.true_positives,
            "false_positives": self.false_positives,
            "false_negatives": self.false_negatives,
            "precision": round(self.precision, 4),
            "recall": round(self.recall, 4),
            "f1": round(self.f1, 4),
        }


@dataclass(slots=True)
class ScenarioScore:
    """How well one labelled impact scenario was reproduced."""

    scenario_id: str
    name: str
    expected_affected: dict[int, list[str]]
    actual_affected: dict[int, list[str]]
    expected_unresolved: list[str]
    actual_unresolved: list[str]
    missing: list[str] = field(default_factory=list)
    unexpected: list[str] = field(default_factory=list)
    wrong_depth: list[str] = field(default_factory=list)

    @property
    def exact_match(self) -> bool:
        return not (self.missing or self.unexpected or self.wrong_depth)

    def to_dict(self) -> dict:
        return {
            "scenario_id": self.scenario_id,
            "name": self.name,
            "exact_match": self.exact_match,
            "expected_affected": {str(k): v for k, v in self.expected_affected.items()},
            "actual_affected": {str(k): v for k, v in self.actual_affected.items()},
            "expected_unresolved": self.expected_unresolved,
            "actual_unresolved": self.actual_unresolved,
            "missing": self.missing,
            "unexpected": self.unexpected,
            "wrong_depth": self.wrong_depth,
        }


@dataclass(slots=True)
class Evaluation:
    """The full scorecard."""

    overall: Score
    by_relation: list[Score]
    node_score: Score
    forbidden_violations: list[str] = field(default_factory=list)
    scenarios: list[ScenarioScore] = field(default_factory=list)
    false_positive_detail: list[EdgeKey] = field(default_factory=list)
    false_negative_detail: list[EdgeKey] = field(default_factory=list)

    @property
    def is_clean(self) -> bool:
        return (
            self.overall.false_positives == 0
            and self.overall.false_negatives == 0
            and not self.forbidden_violations
            and all(s.exact_match for s in self.scenarios)
        )

    def to_dict(self) -> dict:
        return {
            "nodes": self.node_score.to_dict(),
            "overall": self.overall.to_dict(),
            "by_relation": [s.to_dict() for s in self.by_relation],
            "forbidden_violations": self.forbidden_violations,
            "scenarios": [s.to_dict() for s in self.scenarios],
            "false_positives": [list(k) for k in self.false_positive_detail],
            "false_negatives": [list(k) for k in self.false_negative_detail],
            "clean": self.is_clean,
        }

    def to_markdown(self) -> str:
        """A table suitable for pasting into the README."""
        lines = [
            "| Relationship type | Expected | Reported | Precision | Recall |",
            "| --- | ---: | ---: | ---: | ---: |",
        ]
        for score in self.by_relation:
            lines.append(
                f"| {score.label} | {score.expected} | {score.reported} | "
                f"{score.precision:.2f} | {score.recall:.2f} |"
            )
        lines.append(
            f"| **All relationships** | **{self.overall.expected}** | "
            f"**{self.overall.reported}** | **{self.overall.precision:.2f}** | "
            f"**{self.overall.recall:.2f}** |"
        )
        return "\n".join(lines)


def load_oracle(path: Path) -> dict:
    return json.loads(Path(path).read_text(encoding="utf-8"))


def evaluate_graph(graph: DependencyGraph, oracle: dict) -> Evaluation:
    """Score a built graph against the oracle's edges and nodes."""
    expected = {
        (e["source"], e["target"], e["relation_type"], e["confidence"])
        for e in oracle["edges"]
    }
    actual = {
        (e.source, e.target, e.relation_type.value, e.confidence.value) for e in graph.edges
    }

    overall = _score("all", expected, actual)
    relations = sorted({key[2] for key in expected | actual})
    by_relation = [
        _score(
            relation,
            {k for k in expected if k[2] == relation},
            {k for k in actual if k[2] == relation},
        )
        for relation in relations
    ]

    expected_nodes = {n["id"] for n in oracle["nodes"]}
    actual_nodes = set(graph.nodes)
    node_score = Score(
        label="nodes",
        true_positives=len(expected_nodes & actual_nodes),
        false_positives=len(actual_nodes - expected_nodes),
        false_negatives=len(expected_nodes - actual_nodes),
    )

    return Evaluation(
        overall=overall,
        by_relation=by_relation,
        node_score=node_score,
        forbidden_violations=_forbidden_violations(graph, oracle),
        false_positive_detail=sorted(actual - expected),
        false_negative_detail=sorted(expected - actual),
    )


def score_scenario(
    scenario: dict, radius: BlastRadius, origins: list[str] | None = None
) -> ScenarioScore:
    """Compare a computed blast radius with a labelled scenario."""
    expected_affected = {
        int(depth.removeprefix("depth_")): sorted(members)
        for depth, members in scenario["expected_affected"].items()
    }
    actual_affected = radius.by_depth()

    expected_flat = {c: d for d, members in expected_affected.items() for c in members}
    actual_flat = {c: d for d, members in actual_affected.items() for c in members}

    missing = sorted(set(expected_flat) - set(actual_flat))
    unexpected = sorted(set(actual_flat) - set(expected_flat))
    wrong_depth = sorted(
        f"{c} (expected depth {expected_flat[c]}, got {actual_flat[c]})"
        for c in set(expected_flat) & set(actual_flat)
        if expected_flat[c] != actual_flat[c]
    )

    expected_unresolved = sorted(scenario.get("expected_unresolved", []))
    actual_unresolved = sorted(radius.unresolved)
    if expected_unresolved != actual_unresolved:
        missing += [c for c in expected_unresolved if c not in actual_unresolved]
        unexpected += [c for c in actual_unresolved if c not in expected_unresolved]

    return ScenarioScore(
        scenario_id=scenario["id"],
        name=scenario["name"],
        expected_affected=expected_affected,
        actual_affected=actual_affected,
        expected_unresolved=expected_unresolved,
        actual_unresolved=actual_unresolved,
        missing=sorted(set(missing)),
        unexpected=sorted(set(unexpected)),
        wrong_depth=wrong_depth,
    )


def score_scenarios(
    oracle: dict,
    base_graph: DependencyGraph,
    head_graph: DependencyGraph,
    max_depth: int = 5,
) -> list[ScenarioScore]:
    """Replay every labelled scenario and score the blast radius it produces.

    A scenario whose origin was deleted is traversed in the base graph, since
    the head graph no longer contains the node its consumers point at.
    """
    scores: list[ScenarioScore] = []
    for scenario in oracle.get("impact_scenarios", []):
        origins = scenario.get("origins") or scenario["changed_components"]
        graph = head_graph if all(head_graph.has_node(o) for o in origins) else base_graph
        scores.append(
            score_scenario(scenario, blast_radius(graph, origins, max_depth), origins)
        )
    return scores


def _score(label: str, expected: set[EdgeKey], actual: set[EdgeKey]) -> Score:
    return Score(
        label=label,
        true_positives=len(expected & actual),
        false_positives=len(actual - expected),
        false_negatives=len(expected - actual),
    )


def _forbidden_violations(graph: DependencyGraph, oracle: dict) -> list[str]:
    """Edges the oracle explicitly says must never be produced."""
    violations: list[str] = []
    for forbidden in oracle.get("must_not_contain", []):
        for edge in graph.edges:
            if edge.source != forbidden["source"] or edge.target != forbidden["target"]:
                continue
            if "confidence" in forbidden:
                if edge.confidence.value == forbidden["confidence"]:
                    violations.append(
                        f"{edge.source} -> {edge.target} reported as "
                        f"{forbidden['confidence']}"
                    )
            else:
                violations.append(f"{edge.source} -> {edge.target} should not exist")
    return violations
