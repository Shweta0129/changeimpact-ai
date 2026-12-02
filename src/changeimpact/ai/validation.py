"""Checking a model's reply against the bundle it was given.

Three ways a claim fails. It cites an evidence id that was never supplied. It
names a component that is not in the bundle. Or it cites nothing at all, which
the schema already forbids but is re-checked here because the schema and this
module must not be the same assumption written twice.

Rejected claims are dropped from the report and counted. The rate is published
alongside the explanation, because a model that invents one claim in five is
information a reader needs in order to weigh the other four.

The summary is prose rather than a list of claims, so it cannot be validated
the same way. Instead it is scanned for component-shaped names that are not in
the bundle, and any it mentions are flagged as unverified. That is weaker than
citation checking and is reported as such.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

from changeimpact.ai.bundle import EvidenceBundle
from changeimpact.ai.schema import AiExplanation

#: Salesforce-shaped identifiers: custom API names, or a component id.
_NAME_PATTERN = re.compile(
    r"\b(?:[A-Za-z][A-Za-z0-9]*:)?[A-Z][A-Za-z0-9_]*(?:__c|__r|__e|__mdt)?\b"
)

#: A lowercase letter followed by an uppercase one, as in ``OrderService``.
_CAMEL_HUMP = re.compile(r"[a-z][A-Z]")

#: Words that look like identifiers but are ordinary prose or type names.
_COMMON_WORDS = frozenset(
    {
        "Apex", "Flow", "Salesforce", "LWC", "Lightning", "The", "This", "A", "An",
        "It", "If", "When", "Because", "However", "Although", "Their", "These",
        "Those", "No", "Not", "Only", "Both", "Each", "All", "Any", "Some",
        "Decimal", "String", "Boolean", "Integer", "Id", "Date", "Datetime", "List",
        "Map", "Set", "SObject", "Object", "Void", "Null", "True", "False",
        "Test", "Tests", "Trigger", "Triggers", "Class", "Classes", "Method",
        "Methods", "Field", "Fields", "Component", "Components", "JSON", "API",
    }
)


@dataclass(frozen=True, slots=True)
class RejectedClaim:
    kind: str
    label: str
    reason: str

    def to_dict(self) -> dict:
        return {"kind": self.kind, "label": self.label, "reason": self.reason}


@dataclass(slots=True)
class ValidationResult:
    """What survived, and what did not."""

    explanation: AiExplanation
    rejected: list[RejectedClaim] = field(default_factory=list)
    unverified_mentions: list[str] = field(default_factory=list)
    total_claims: int = 0

    @property
    def accepted_claims(self) -> int:
        return self.total_claims - len(self.rejected)

    @property
    def unsupported_claim_rate(self) -> float:
        """Share of material claims that cited something not in the bundle."""
        if self.total_claims == 0:
            return 0.0
        return len(self.rejected) / self.total_claims

    @property
    def is_clean(self) -> bool:
        return not self.rejected and not self.unverified_mentions

    def to_dict(self) -> dict:
        return {
            "total_claims": self.total_claims,
            "accepted_claims": self.accepted_claims,
            "rejected_claims": [r.to_dict() for r in self.rejected],
            "unsupported_claim_rate": round(self.unsupported_claim_rate, 4),
            "unverified_mentions": self.unverified_mentions,
            "clean": self.is_clean,
        }


def validate(explanation: AiExplanation, bundle: EvidenceBundle) -> ValidationResult:
    """Drop every claim the bundle does not support, and say what was dropped."""
    known_evidence = bundle.evidence_ids
    known_components = bundle.component_ids

    rejected: list[RejectedClaim] = []
    kept_risks = []
    kept_notes = []
    kept_tests = []

    for factor in explanation.risk_factors:
        reason = _why_invalid(factor.evidence_ids, None, known_evidence, known_components)
        if reason:
            rejected.append(RejectedClaim("risk_factor", factor.title, reason))
        else:
            kept_risks.append(factor)

    for note in explanation.component_notes:
        reason = _why_invalid(
            note.evidence_ids, note.component_id, known_evidence, known_components
        )
        if reason:
            rejected.append(RejectedClaim("component_note", note.component_id, reason))
        else:
            kept_notes.append(note)

    for test in explanation.recommended_tests:
        reason = _why_invalid(
            test.evidence_ids, test.target_component_id, known_evidence, known_components
        )
        if reason:
            rejected.append(RejectedClaim("recommended_test", test.title, reason))
        else:
            kept_tests.append(test)

    filtered = explanation.model_copy(
        update={
            "risk_factors": kept_risks,
            "component_notes": kept_notes,
            "recommended_tests": kept_tests,
        }
    )

    return ValidationResult(
        explanation=filtered,
        rejected=rejected,
        unverified_mentions=unverified_mentions(explanation.summary, bundle),
        total_claims=len(explanation.material_claims()),
    )


def _why_invalid(
    evidence_ids: list[str],
    component_id: str | None,
    known_evidence: set[str],
    known_components: set[str],
) -> str | None:
    if not evidence_ids:
        return "cites no evidence"

    unknown = [e for e in evidence_ids if e not in known_evidence]
    if unknown:
        return f"cites evidence not in the bundle: {', '.join(sorted(unknown))}"

    if component_id is not None and component_id not in known_components:
        return f"names a component not in the bundle: {component_id}"

    return None


def unverified_mentions(summary: str, bundle: EvidenceBundle) -> list[str]:
    """Component-shaped names in the summary that the bundle never mentioned.

    A weaker signal than citation checking: it cannot tell a hallucinated
    class from an unusual turn of phrase, so these are surfaced for a reader
    rather than used to reject anything.
    """
    known_simple = {cid.partition(":")[2] for cid in bundle.component_ids}
    known_simple |= bundle.component_ids
    for item in bundle.evidence:
        known_simple.add(item.component_id.partition(":")[2])

    # Field names appear inside component ids such as CustomField:Order__c.Status__c.
    for name in list(known_simple):
        known_simple.update(name.split("."))

    flagged: list[str] = []
    for match in _NAME_PATTERN.findall(summary or ""):
        if match in _COMMON_WORDS or match in known_simple:
            continue
        if not _looks_like_an_artefact(match):
            continue
        if match not in flagged:
            flagged.append(match)
    return flagged


def _looks_like_an_artefact(word: str) -> bool:
    """Whether a capitalised word is plausibly a Salesforce component name.

    Three shapes qualify: a custom API suffix, a prefixed component id, and
    multi-hump camel case such as ``OrderService``. The last one is what
    catches an invented class name, and it excludes single-hump words like
    ``The`` or ``Because`` that merely start a sentence.
    """
    if word.endswith(("__c", "__r", "__e", "__mdt")):
        return True
    if ":" in word:
        return True
    return bool(_CAMEL_HUMP.search(word))
