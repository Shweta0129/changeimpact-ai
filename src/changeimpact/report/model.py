"""The release report: one object every renderer reads from.

The impact analysis and the AI explanation are produced separately and must
stay separable — the report has to be complete and publishable with the model
switched off. This wraps both without merging them, so a renderer can always
tell which sentences came from the deterministic engine and which came from a
model, and label them accordingly.

Provenance is part of the report rather than a footnote. A reader three weeks
later needs to know which revisions were compared, which parser version read
them, and which prompt produced any explanation.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import TYPE_CHECKING

from changeimpact.impact.engine import ImpactReport
from changeimpact.parsers.models import PARSER_VERSION

if TYPE_CHECKING:  # pragma: no cover
    # Imported for typing only. The AI layer depends on pydantic, which has a
    # compiled core; keeping it out of the runtime import graph is what lets
    # the deterministic engine and its renderers run anywhere Python runs,
    # including a browser through Pyodide. A report with no explanation is a
    # complete report, so nothing is lost by not importing it.
    from changeimpact.ai.explain import ExplanationResult

REPORT_VERSION = "1"


@dataclass(frozen=True, slots=True)
class ReportProvenance:
    """What produced this report, and from what."""

    base_label: str
    head_label: str
    generated_at: str
    parser_version: str = PARSER_VERSION
    report_version: str = REPORT_VERSION
    repository: str | None = None
    project_path: str | None = None

    def to_dict(self) -> dict:
        return {
            "base": self.base_label,
            "head": self.head_label,
            "generated_at": self.generated_at,
            "parser_version": self.parser_version,
            "report_version": self.report_version,
            "repository": self.repository,
            "project_path": self.project_path,
        }


@dataclass(slots=True)
class ReleaseReport:
    """Everything a reviewer is shown, in one place."""

    impact: ImpactReport
    provenance: ReportProvenance
    explanation: ExplanationResult | None = None
    #: Counts used by every renderer, computed once.
    totals: dict[str, int] = field(default_factory=dict)

    def __post_init__(self) -> None:
        if not self.totals:
            self.totals = self._compute_totals()

    # -- summary facts ---------------------------------------------------

    def _compute_totals(self) -> dict[str, int]:
        radius = self.impact.radius
        return {
            "changed": len(self.impact.changes.changed_component_ids),
            "origins": len(self.impact.changes.origin_ids),
            "affected": len(radius.affected),
            "unresolved": len(radius.unresolved),
            "findings": len(self.impact.findings),
            "high_severity": sum(
                1 for f in self.impact.findings if f.severity.value == "high"
            ),
            "related_tests": len(self.impact.related_tests),
            "max_depth": max((p.depth for p in radius.affected.values()), default=0),
        }

    @property
    def headline(self) -> str:
        """One sentence a reviewer can act on without reading further.

        Deliberately not a verdict. The product reports risk factors and a
        human decides, so this counts things rather than approving anything.
        """
        totals = self.totals
        if totals["changed"] == 0:
            return "No Salesforce components differ between these revisions."

        pieces = [
            f"{totals['changed']} component(s) changed",
            f"{totals['affected']} downstream component(s) affected",
        ]
        if totals["high_severity"]:
            pieces.append(f"{totals['high_severity']} high-severity finding(s)")
        if totals["unresolved"]:
            pieces.append(f"{totals['unresolved']} unresolved")
        return ", ".join(pieces) + "."

    @property
    def has_explanation(self) -> bool:
        return self.explanation is not None and self.explanation.available

    def to_dict(self) -> dict:
        payload = {
            "provenance": self.provenance.to_dict(),
            "headline": self.headline,
            "totals": self.totals,
            **self.impact.to_dict(),
        }
        if self.explanation is not None:
            payload["ai"] = self.explanation.to_dict()
        return payload


def build_release_report(
    impact: ImpactReport,
    explanation: ExplanationResult | None = None,
    repository: str | None = None,
    project_path: str | None = None,
) -> ReleaseReport:
    return ReleaseReport(
        impact=impact,
        explanation=explanation,
        provenance=ReportProvenance(
            base_label=impact.base_label,
            head_label=impact.head_label,
            generated_at=datetime.now(UTC).isoformat(timespec="seconds"),
            repository=repository,
            project_path=project_path,
        ),
    )
