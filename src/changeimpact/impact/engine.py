"""The analysis, end to end.

Scan both revisions, parse both, build both graphs, diff them, and walk the
head graph backwards from the components whose declarations changed. The
result is a single structure holding the findings, the blast radius with its
paths, the related tests and everything that could not be resolved.

Nothing here consults a language model. This is the deterministic report, and
it is complete on its own; the AI layer added in the next phase explains it
and never extends it.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path

from changeimpact.graph.builder import build_graph
from changeimpact.graph.models import DependencyGraph, RelationType
from changeimpact.graph.traversal import DEFAULT_MAX_DEPTH, BlastRadius, blast_radius
from changeimpact.impact.changes import (
    ChangeSet,
    Finding,
    FindingCategory,
    Severity,
    compare,
)
from changeimpact.impact.snapshots import FileChange
from changeimpact.ingest.inventory import scan
from changeimpact.ingest.safety import SafetyGate, SafetyLimits
from changeimpact.model import ComponentType, Inventory
from changeimpact.parsers import SUPPORTED_TYPES, parse_inventory
from changeimpact.parsers.models import ParsedFile, SourceLocation


@dataclass(slots=True)
class AnalysedSnapshot:
    """One revision, scanned, parsed and assembled into a graph."""

    label: str
    root: Path
    inventory: Inventory
    parsed: dict[str, ParsedFile]
    graph: DependencyGraph
    sources: dict[str, str]


@dataclass(slots=True)
class ImpactReport:
    """The deterministic result of comparing two revisions."""

    base_label: str
    head_label: str
    changes: ChangeSet
    radius: BlastRadius
    related_tests: list[str] = field(default_factory=list)
    file_changes: list[FileChange] = field(default_factory=list)
    limitations: list[str] = field(default_factory=list)

    @property
    def findings(self) -> list[Finding]:
        order = {Severity.HIGH: 0, Severity.MEDIUM: 1, Severity.LOW: 2, Severity.INFO: 3}
        return sorted(
            self.changes.findings,
            key=lambda f: (order[f.severity], f.category.value, f.component_id),
        )

    def to_dict(self) -> dict:
        return {
            "base": self.base_label,
            "head": self.head_label,
            "changed_components": self.changes.changed_component_ids,
            "origins": self.changes.origin_ids,
            "changed_symbols": [s.to_dict() for s in self.changes.symbols],
            "findings": [f.to_dict() for f in self.findings],
            "impact": self.radius.to_dict(),
            "related_tests": self.related_tests,
            "file_changes": [c.to_dict() for c in self.file_changes],
            "limitations": self.limitations,
        }


def analyse_snapshot(
    root: Path, label: str, limits: SafetyLimits | None = None
) -> AnalysedSnapshot:
    """Scan, parse and graph one revision."""
    inventory = scan(root, limits)
    parsed = parse_inventory(inventory, root)
    graph = build_graph(inventory, parsed)
    return AnalysedSnapshot(
        label=label,
        root=root,
        inventory=inventory,
        parsed=parsed,
        graph=graph,
        sources=_read_sources(root, inventory),
    )


def analyse_change(
    base: AnalysedSnapshot,
    head: AnalysedSnapshot,
    max_depth: int = DEFAULT_MAX_DEPTH,
    file_changes: list[FileChange] | None = None,
) -> ImpactReport:
    """Compare two analysed revisions and compute the blast radius."""
    changes = compare(
        base.inventory,
        base.parsed,
        base.sources,
        head.inventory,
        head.parsed,
        head.sources,
    )

    origins = changes.origin_ids
    # A deleted component is gone from the head graph, so its consumers are
    # found in the base graph instead. Everything else is traversed at head,
    # where the current structure lives.
    deleted = {
        c.component_id
        for c in changes.components
        if c.component_id not in head.inventory.ids
    }
    radius = _combined_radius(base, head, origins, deleted, max_depth)

    related_tests = _related_tests(head.graph, origins, radius)
    report = ImpactReport(
        base_label=base.label,
        head_label=head.label,
        changes=changes,
        radius=radius,
        related_tests=related_tests,
        file_changes=list(file_changes or []),
    )
    _add_coverage_finding(report, head)
    report.limitations = _limitations(base, head, radius)
    return report


def analyse_snapshots(
    base_root: Path,
    head_root: Path,
    base_label: str = "base",
    head_label: str = "head",
    max_depth: int = DEFAULT_MAX_DEPTH,
    limits: SafetyLimits | None = None,
    file_changes: list[FileChange] | None = None,
) -> ImpactReport:
    """Convenience wrapper over two directories."""
    return analyse_change(
        analyse_snapshot(base_root, base_label, limits),
        analyse_snapshot(head_root, head_label, limits),
        max_depth=max_depth,
        file_changes=file_changes,
    )


# --------------------------------------------------------------------------
# Internals
# --------------------------------------------------------------------------


def _combined_radius(
    base: AnalysedSnapshot,
    head: AnalysedSnapshot,
    origins: list[str],
    deleted: set[str],
    max_depth: int,
) -> BlastRadius:
    surviving = [o for o in origins if o not in deleted]
    primary = blast_radius(head.graph, surviving, max_depth)

    if not deleted:
        return primary

    from_base = blast_radius(base.graph, sorted(deleted), max_depth)
    merged_affected = dict(primary.affected)
    merged_unresolved = dict(primary.unresolved)

    for component_id, path in from_base.affected.items():
        if component_id in origins or component_id in deleted:
            continue
        # Only keep a consumer that still exists; one that was deleted in the
        # same change is not a casualty of this one.
        if component_id not in head.inventory.ids:
            continue
        current = merged_affected.get(component_id)
        if current is None or path.depth < current.depth:
            merged_affected[component_id] = path
            merged_unresolved.pop(component_id, None)

    for component_id, path in from_base.unresolved.items():
        if component_id in merged_affected or component_id in origins:
            continue
        if component_id not in head.inventory.ids:
            continue
        merged_unresolved.setdefault(component_id, path)

    return BlastRadius(
        origins=tuple(sorted(set(primary.origins) | set(from_base.origins))),
        affected=merged_affected,
        unresolved=merged_unresolved,
        max_depth=max_depth,
        truncated=primary.truncated or from_base.truncated,
    )


def _related_tests(graph: DependencyGraph, origins: list[str], radius: BlastRadius) -> list[str]:
    """Existing test classes that reference anything in the blast radius.

    These are tests that already exist and already touch the affected code.
    They are not a claim that the tests pass, nor that they cover the change.
    """
    reachable = set(origins) | set(radius.affected)
    tests: set[str] = set()
    for component_id in reachable:
        for edge in graph.incoming(component_id):
            if edge.relation_type is RelationType.TEST_REFERENCE:
                tests.add(edge.source)
    return sorted(tests)


def _add_coverage_finding(report: ImpactReport, head: AnalysedSnapshot) -> None:
    """Say so when affected production code has no test referencing it.

    An empty test list is ambiguous: it could mean nothing needs testing. A
    stated coverage gap cannot be misread that way.
    """
    uncovered: list[str] = []
    for component_id in sorted(report.radius.affected):
        attributes = head.graph.node_attributes(component_id)
        if attributes.get("is_test"):
            continue
        if attributes.get("type") in (
            ComponentType.CUSTOM_FIELD.value,
            ComponentType.CUSTOM_OBJECT.value,
        ):
            continue
        has_test = any(
            edge.relation_type is RelationType.TEST_REFERENCE
            for edge in head.graph.incoming(component_id)
        )
        if not has_test:
            uncovered.append(component_id)

    if not uncovered:
        return

    report.changes.findings.append(
        Finding(
            category=FindingCategory.TEST_COVERAGE_GAP,
            severity=Severity.MEDIUM,
            title="Affected components with no referencing test",
            detail=(
                "No test class in this repository references "
                + ", ".join(uncovered)
                + ". The absence of a test is not evidence that none is needed."
            ),
            component_id=uncovered[0],
            evidence=tuple(
                SourceLocation(head.graph.node_attributes(c).get("path", c), 1)
                for c in uncovered
            ),
        )
    )


def _limitations(
    base: AnalysedSnapshot, head: AnalysedSnapshot, radius: BlastRadius
) -> list[str]:
    """What this analysis could not determine, stated plainly."""
    notes: list[str] = []

    parse_warnings = sum(len(p.warnings) for p in head.parsed.values())
    if parse_warnings:
        notes.append(
            f"{parse_warnings} construct(s) could not be resolved statically and are "
            "reported as unknown rather than omitted."
        )

    if radius.unresolved:
        notes.append(
            f"{len(radius.unresolved)} component(s) are reachable only through a "
            "reference resolved at runtime, so their involvement is unconfirmed."
        )

    if radius.truncated:
        notes.append(
            f"Traversal stopped at depth {radius.max_depth}; components further "
            "downstream were not explored."
        )

    unsupported = {
        c.type.value for c in head.inventory.components
    } - _supported_type_values()
    if unsupported:
        notes.append(
            "No parser reads " + ", ".join(sorted(unsupported)) + "; their references "
            "are not represented in the graph."
        )

    if head.inventory.warnings:
        notes.append(
            f"{len(head.inventory.warnings)} file(s) were skipped during the scan."
        )

    notes.append(
        "Only this repository is analysed. Callers in managed packages, other "
        "repositories or external API clients are not visible."
    )
    return notes


def _supported_type_values() -> set[str]:
    return {t.value for t in SUPPORTED_TYPES}


def _read_sources(root: Path, inventory: Inventory) -> dict[str, str]:
    """Component text, for body-level comparison."""
    gate = SafetyGate(root)
    sources: dict[str, str] = {}
    for component in inventory.components:
        if component.type is ComponentType.LWC_BUNDLE:
            continue
        path = root / component.path
        if not path.is_file():
            continue
        text = gate.read_text(path)
        if text is not None:
            sources[component.id] = text
    return sources
