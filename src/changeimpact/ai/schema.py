"""The contract a model's reply must satisfy.

Free text cannot be checked, so the model is not asked for any. It returns
JSON matching these models, and anything that does not parse is rejected
before a single sentence reaches the report.

Two constraints are structural rather than advisory. Every material claim
carries ``evidence_ids``, because a claim that cites nothing cannot be
verified and is therefore not worth printing. And a recommended test is a
suggestion by construction: the schema has no field in which the model could
assert that a test was run.
"""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

#: Raised in the prompt and enforced here, so drift between them is visible.
SCHEMA_VERSION = "1"

Severity = Literal["high", "medium", "low", "info"]


class _Strict(BaseModel):
    """Rejects any field the schema does not declare.

    An unexpected key usually means the model invented structure, which is the
    same failure as inventing content.
    """

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


class RiskFactor(_Strict):
    title: str = Field(min_length=1, max_length=160)
    severity: Severity
    explanation: str = Field(min_length=1, max_length=1200)
    evidence_ids: list[str] = Field(min_length=1)


class ComponentNote(_Strict):
    component_id: str = Field(min_length=1)
    note: str = Field(min_length=1, max_length=1200)
    evidence_ids: list[str] = Field(min_length=1)


class RecommendedTest(_Strict):
    title: str = Field(min_length=1, max_length=160)
    rationale: str = Field(min_length=1, max_length=1200)
    target_component_id: str = Field(min_length=1)
    evidence_ids: list[str] = Field(min_length=1)


class AiExplanation(_Strict):
    """The whole reply."""

    summary: str = Field(min_length=1, max_length=2000)
    risk_factors: list[RiskFactor] = Field(default_factory=list)
    component_notes: list[ComponentNote] = Field(default_factory=list)
    recommended_tests: list[RecommendedTest] = Field(default_factory=list)
    uncertainties: list[str] = Field(default_factory=list)

    def material_claims(self) -> list[tuple[str, str, list[str], str | None]]:
        """Every claim that must be backed by evidence.

        Returns ``(kind, label, evidence_ids, component_id)`` tuples. The
        summary and the uncertainties are excluded: the first is prose over
        claims made elsewhere, and the second is the model saying what it does
        not know, which needs no citation.
        """
        claims: list[tuple[str, str, list[str], str | None]] = []
        for factor in self.risk_factors:
            claims.append(("risk_factor", factor.title, factor.evidence_ids, None))
        for note in self.component_notes:
            claims.append(
                ("component_note", note.component_id, note.evidence_ids, note.component_id)
            )
        for test in self.recommended_tests:
            claims.append(
                ("recommended_test", test.title, test.evidence_ids, test.target_component_id)
            )
        return claims


#: Sent to the model verbatim so the expected shape is unambiguous.
RESPONSE_JSON_SCHEMA: dict = AiExplanation.model_json_schema()
