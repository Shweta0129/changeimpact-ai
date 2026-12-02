"""Generating an explanation, and refusing to trust it.

The sequence is: bundle the evidence, ask the model, parse the reply against
the schema, drop every claim the bundle does not support, and record what was
dropped. A failure at any step degrades to the deterministic report rather
than failing the analysis, because the explanation is a convenience and the
findings are the product.

Nothing here can add a component, an edge or a finding. The model's output is
filtered through what the engine already established; it cannot extend it.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from datetime import UTC, datetime

from pydantic import ValidationError

from changeimpact.ai.bundle import EvidenceBundle, build_bundle
from changeimpact.ai.prompts import (
    PROMPT_VERSION,
    SYSTEM_PROMPT,
    build_user_prompt,
    prompt_fingerprint,
)
from changeimpact.ai.providers import (
    AiSettings,
    Provider,
    ProviderError,
    ProviderResponse,
    build_provider,
)
from changeimpact.ai.schema import SCHEMA_VERSION, AiExplanation
from changeimpact.ai.validation import ValidationResult, validate
from changeimpact.impact.engine import AnalysedSnapshot, ImpactReport

#: A model occasionally wraps JSON in a fence despite being told not to.
_FENCE = re.compile(r"^\s*```(?:json)?\s*(.*?)\s*```\s*$", re.S)


@dataclass(slots=True)
class ExplanationResult:
    """The AI layer's output, with everything needed to judge it."""

    status: str
    bundle: EvidenceBundle
    explanation: AiExplanation | None = None
    validation: ValidationResult | None = None
    provider: ProviderResponse | None = None
    prompt_version: str = PROMPT_VERSION
    schema_version: str = SCHEMA_VERSION
    generated_at: str = ""
    attempts: int = 0
    error: str | None = None
    notes: list[str] = field(default_factory=list)

    @property
    def available(self) -> bool:
        return self.status == "ok" and self.explanation is not None

    def fingerprint_line(self) -> str:
        """Prompt and schema versions, so two reports can be compared."""
        return prompt_fingerprint()

    def to_dict(self) -> dict:
        return {
            "status": self.status,
            "generated_at": self.generated_at,
            "prompt_version": self.prompt_version,
            "schema_version": self.schema_version,
            "fingerprint": prompt_fingerprint(),
            "attempts": self.attempts,
            "error": self.error,
            "notes": self.notes,
            "provider": self.provider.to_dict() if self.provider else None,
            "explanation": (
                self.explanation.model_dump() if self.explanation is not None else None
            ),
            "validation": self.validation.to_dict() if self.validation else None,
            "bundle": {
                "evidence_count": len(self.bundle.evidence),
                "finding_count": len(self.bundle.findings),
                "path_count": len(self.bundle.paths),
                "redacted_snippets": self.bundle.redacted_count,
                "truncated": self.bundle.truncated,
                "size_estimate_chars": self.bundle.size_estimate(),
            },
        }


def explain(
    report: ImpactReport,
    head: AnalysedSnapshot,
    base: AnalysedSnapshot | None = None,
    settings: AiSettings | None = None,
    provider: Provider | None = None,
    max_attempts: int = 2,
) -> ExplanationResult:
    """Produce an explanation for an impact report, or say why there is none."""
    config = settings or AiSettings.from_env()
    bundle = build_bundle(report, head, base)
    result = ExplanationResult(
        status="disabled",
        bundle=bundle,
        generated_at=datetime.now(UTC).isoformat(timespec="seconds"),
    )

    if provider is None:
        if not config.enabled:
            result.notes.append(
                "AI explanation is switched off. The findings above are produced "
                "without a model and are complete on their own."
            )
            return result
        try:
            provider = build_provider(config)
        except ProviderError as exc:
            result.status = "error"
            result.error = str(exc)
            return result

    system = SYSTEM_PROMPT
    user = build_user_prompt(bundle)
    last_error: str | None = None

    for attempt in range(1, max_attempts + 1):
        result.attempts = attempt
        try:
            response = provider.complete(system, user)
        except ProviderError as exc:
            last_error = str(exc)
            break

        result.provider = response
        parsed, parse_error = _parse(response.text)
        if parsed is None:
            last_error = parse_error
            # One retry, with the failure quoted back. A model that produced
            # malformed JSON once will often correct it when told how.
            user = (
                build_user_prompt(bundle)
                + f"\n\nYour previous reply could not be used: {parse_error}. "
                "Reply with the JSON object alone."
            )
            continue

        validation = validate(parsed, bundle)
        result.explanation = validation.explanation
        result.validation = validation
        result.status = "ok"
        _add_validation_notes(result, validation)
        return result

    result.status = "error"
    result.error = last_error or "the provider returned nothing usable"
    result.notes.append(
        "No explanation was generated. The deterministic findings are unaffected."
    )
    return result


def _parse(text: str) -> tuple[AiExplanation | None, str]:
    """Decode a reply into the schema, or explain why it could not be."""
    if not text or not text.strip():
        return None, "the reply was empty"

    candidate = text.strip()
    fenced = _FENCE.match(candidate)
    if fenced:
        candidate = fenced.group(1)

    try:
        payload = json.loads(candidate)
    except json.JSONDecodeError as exc:
        return None, f"the reply was not valid JSON ({exc.msg})"

    if not isinstance(payload, dict):
        return None, "the reply was not a JSON object"

    try:
        return AiExplanation.model_validate(payload), ""
    except ValidationError as exc:
        first = exc.errors()[0]
        location = ".".join(str(p) for p in first.get("loc", ())) or "the reply"
        return None, f"the reply did not match the schema at {location}: {first.get('msg')}"


def _add_validation_notes(result: ExplanationResult, validation: ValidationResult) -> None:
    if validation.rejected:
        result.notes.append(
            f"{len(validation.rejected)} of {validation.total_claims} claim(s) were "
            "removed because they cited evidence or components that were not supplied."
        )
    if validation.unverified_mentions:
        result.notes.append(
            "The summary mentions "
            + ", ".join(validation.unverified_mentions)
            + ", which does not appear in the analysis. Treat it as unverified."
        )
    if result.bundle.truncated:
        result.notes.extend(result.bundle.truncated)
    if result.bundle.redacted_count:
        result.notes.append(
            f"{result.bundle.redacted_count} snippet(s) had credential-shaped text "
            "redacted before the bundle was sent."
        )
