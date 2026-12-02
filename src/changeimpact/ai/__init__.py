"""The AI explanation layer.

It explains the deterministic analysis and cannot extend it. Every claim is
checked against a bounded evidence bundle before it reaches a report, and the
whole layer is off unless a provider is configured.
"""

from changeimpact.ai.bundle import EvidenceBundle, EvidenceItem, build_bundle
from changeimpact.ai.explain import ExplanationResult, explain
from changeimpact.ai.prompts import PROMPT_VERSION, prompt_fingerprint
from changeimpact.ai.providers import AiSettings, ProviderError, build_provider
from changeimpact.ai.schema import SCHEMA_VERSION, AiExplanation
from changeimpact.ai.validation import ValidationResult, validate

__all__ = [
    "PROMPT_VERSION",
    "SCHEMA_VERSION",
    "AiExplanation",
    "AiSettings",
    "EvidenceBundle",
    "EvidenceItem",
    "ExplanationResult",
    "ProviderError",
    "ValidationResult",
    "build_bundle",
    "build_provider",
    "explain",
    "prompt_fingerprint",
    "validate",
]
