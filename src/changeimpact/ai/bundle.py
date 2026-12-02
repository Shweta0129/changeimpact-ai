"""The evidence bundle: the only thing a model is allowed to see.

The repository is never sent. What goes out is a bounded set of facts the
deterministic engine already established — the changed declarations, the
findings, the dependency paths and the related tests — each carrying a stable
identifier.

Those identifiers are the mechanism that makes the AI layer accountable. A
model is required to cite them, and every citation it returns is checked back
against this bundle. A claim about ``E-017`` when the bundle stops at ``E-012``
is not a difference of opinion; it is a fabrication, and it is dropped.

The bundle is also the privacy boundary. Snippets are single lines, truncated,
and redacted before they are added.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field

from changeimpact.ai.redaction import redact
from changeimpact.impact.engine import AnalysedSnapshot, ImpactReport
from changeimpact.parsers.models import SourceLocation

DEFAULT_MAX_EVIDENCE = 60
DEFAULT_MAX_SNIPPET_CHARS = 200
DEFAULT_MAX_PATHS = 25


@dataclass(frozen=True, slots=True)
class EvidenceItem:
    """One citable fact, anchored to a line of source."""

    id: str
    component_id: str
    file: str
    line: int
    snippet: str
    kind: str
    redacted: bool = False

    def to_dict(self) -> dict:
        return {
            "id": self.id,
            "component_id": self.component_id,
            "file": self.file,
            "line": self.line,
            "snippet": self.snippet,
            "kind": self.kind,
        }


@dataclass(frozen=True, slots=True)
class BundledFinding:
    id: str
    category: str
    severity: str
    title: str
    detail: str
    component_id: str
    evidence_ids: tuple[str, ...]

    def to_dict(self) -> dict:
        return {
            "id": self.id,
            "category": self.category,
            "severity": self.severity,
            "title": self.title,
            "detail": self.detail,
            "component_id": self.component_id,
            "evidence_ids": list(self.evidence_ids),
        }


@dataclass(frozen=True, slots=True)
class BundledPath:
    component_id: str
    depth: int
    explanation: str
    evidence_ids: tuple[str, ...]

    def to_dict(self) -> dict:
        return {
            "component_id": self.component_id,
            "depth": self.depth,
            "explanation": self.explanation,
            "evidence_ids": list(self.evidence_ids),
        }


@dataclass(slots=True)
class EvidenceBundle:
    """Everything the model receives, and the ledger it is checked against."""

    base_label: str
    head_label: str
    evidence: list[EvidenceItem] = field(default_factory=list)
    findings: list[BundledFinding] = field(default_factory=list)
    changed_symbols: list[dict] = field(default_factory=list)
    paths: list[BundledPath] = field(default_factory=list)
    unresolved: list[str] = field(default_factory=list)
    related_tests: list[str] = field(default_factory=list)
    limitations: list[str] = field(default_factory=list)
    truncated: list[str] = field(default_factory=list)
    redacted_count: int = 0

    @property
    def evidence_ids(self) -> set[str]:
        return {item.id for item in self.evidence}

    @property
    def component_ids(self) -> set[str]:
        ids = {item.component_id for item in self.evidence}
        ids |= {f.component_id for f in self.findings}
        ids |= {p.component_id for p in self.paths}
        ids |= set(self.unresolved) | set(self.related_tests)
        return {i for i in ids if i}

    def evidence_for(self, evidence_id: str) -> EvidenceItem | None:
        return next((e for e in self.evidence if e.id == evidence_id), None)

    def to_dict(self) -> dict:
        return {
            "base": self.base_label,
            "head": self.head_label,
            "evidence": [e.to_dict() for e in self.evidence],
            "findings": [f.to_dict() for f in self.findings],
            "changed_symbols": self.changed_symbols,
            "impact_paths": [p.to_dict() for p in self.paths],
            "unresolved_components": self.unresolved,
            "existing_tests": self.related_tests,
            "known_limitations": self.limitations,
            "bundle_truncated": self.truncated,
        }

    def size_estimate(self) -> int:
        """Rough character count, for bounding what gets sent."""
        return len(json.dumps(self.to_dict()))


class _EvidenceMinter:
    """Assigns stable ids and keeps one item per source location."""

    def __init__(self, sources: dict[str, str], max_snippet: int) -> None:
        self.sources = sources
        self.max_snippet = max_snippet
        self.items: list[EvidenceItem] = []
        self._by_location: dict[tuple[str, int], str] = {}
        self.redacted_count = 0

    def mint(self, component_id: str, location: SourceLocation, kind: str) -> str:
        key = (location.file, location.line)
        existing = self._by_location.get(key)
        if existing is not None:
            return existing

        evidence_id = f"E-{len(self.items) + 1:03d}"
        snippet, was_redacted = self._snippet(component_id, location)
        if was_redacted:
            self.redacted_count += 1

        self.items.append(
            EvidenceItem(
                id=evidence_id,
                component_id=component_id,
                file=location.file,
                line=location.line,
                snippet=snippet,
                kind=kind,
                redacted=was_redacted,
            )
        )
        self._by_location[key] = evidence_id
        return evidence_id

    def _snippet(self, component_id: str, location: SourceLocation) -> tuple[str, bool]:
        source = self.sources.get(component_id, "")
        if not source:
            return "", False
        lines = source.splitlines()
        if not 1 <= location.line <= len(lines):
            return "", False

        result = redact(lines[location.line - 1].strip())
        text = result.text
        if len(text) > self.max_snippet:
            text = text[: self.max_snippet - 1] + "…"
        return text, result.redacted


def build_bundle(
    report: ImpactReport,
    head: AnalysedSnapshot,
    base: AnalysedSnapshot | None = None,
    *,
    max_evidence: int = DEFAULT_MAX_EVIDENCE,
    max_snippet_chars: int = DEFAULT_MAX_SNIPPET_CHARS,
    max_paths: int = DEFAULT_MAX_PATHS,
) -> EvidenceBundle:
    """Assemble the bundle for one impact report.

    Caps are applied in priority order: findings first, then dependency paths,
    then changed declarations. When a cap bites it is recorded in
    ``truncated`` so the report can say what the model was not shown, rather
    than presenting a partial view as a complete one.
    """
    sources = dict(head.sources)
    if base is not None:
        # A deleted component's source only exists in the base revision.
        for component_id, text in base.sources.items():
            sources.setdefault(component_id, text)

    minter = _EvidenceMinter(sources, max_snippet_chars)
    bundle = EvidenceBundle(base_label=report.base_label, head_label=report.head_label)

    _add_findings(bundle, report, minter, max_evidence)
    _add_paths(bundle, report, minter, max_evidence, max_paths)
    _add_changed_symbols(bundle, report, minter, max_evidence)

    bundle.evidence = minter.items
    bundle.redacted_count = minter.redacted_count
    bundle.unresolved = sorted(report.radius.unresolved)
    bundle.related_tests = list(report.related_tests)
    bundle.limitations = list(report.limitations)
    return bundle


def _add_findings(
    bundle: EvidenceBundle, report: ImpactReport, minter: _EvidenceMinter, cap: int
) -> None:
    for index, finding in enumerate(report.findings, start=1):
        ids = tuple(
            minter.mint(finding.component_id, location, "finding")
            for location in finding.evidence
            if len(minter.items) < cap
        )
        bundle.findings.append(
            BundledFinding(
                id=f"F-{index:03d}",
                category=finding.category.value,
                severity=finding.severity.value,
                title=finding.title,
                detail=finding.detail,
                component_id=finding.component_id,
                evidence_ids=ids,
            )
        )


def _add_paths(
    bundle: EvidenceBundle,
    report: ImpactReport,
    minter: _EvidenceMinter,
    cap: int,
    max_paths: int,
) -> None:
    ordered = sorted(report.radius.affected.values(), key=lambda p: (p.depth, p.component_id))
    if len(ordered) > max_paths:
        bundle.truncated.append(
            f"{len(ordered) - max_paths} impact path(s) beyond the first {max_paths} "
            "were not included in the evidence bundle."
        )
        ordered = ordered[:max_paths]

    for path in ordered:
        ids = tuple(
            minter.mint(edge.source, location, "dependency")
            for edge in path.edges
            for location in edge.evidence
            if len(minter.items) < cap
        )
        bundle.paths.append(
            BundledPath(
                component_id=path.component_id,
                depth=path.depth,
                explanation=path.describe(),
                evidence_ids=ids,
            )
        )


def _add_changed_symbols(
    bundle: EvidenceBundle, report: ImpactReport, minter: _EvidenceMinter, cap: int
) -> None:
    for change in report.changes.symbols:
        ids: tuple[str, ...] = ()
        if change.location is not None and len(minter.items) < cap:
            ids = (minter.mint(change.component_id, change.location, "declaration"),)
        bundle.changed_symbols.append(
            {
                "component_id": change.component_id,
                "symbol": change.qualified_name,
                "change": change.detail,
                "before": change.before,
                "after": change.after,
                "is_declaration_change": change.is_declaration_change,
                "is_public_api": change.is_public_api,
                "evidence_ids": list(ids),
            }
        )

    if len(minter.items) >= cap:
        bundle.truncated.append(
            f"The evidence bundle was capped at {cap} items; some source locations "
            "were not included."
        )
