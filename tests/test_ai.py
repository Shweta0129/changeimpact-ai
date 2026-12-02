"""The AI layer, and the machinery that refuses to trust it.

The acceptance test for this phase is
:func:`test_a_hallucinated_evidence_id_is_rejected`. Everything else exists to
make sure that rejection cannot be bypassed: not by a plausible component
name, not by malformed JSON, not by an extra field, and not by the provider
being switched off.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from pydantic import ValidationError

from changeimpact.ai.bundle import build_bundle
from changeimpact.ai.explain import explain
from changeimpact.ai.prompts import SYSTEM_PROMPT, build_user_prompt
from changeimpact.ai.providers import (
    AiSettings,
    AnthropicProvider,
    NoProvider,
    OllamaProvider,
    OpenAiCompatibleProvider,
    ProviderError,
    ScriptedProvider,
    build_provider,
)
from changeimpact.ai.redaction import redact
from changeimpact.ai.schema import AiExplanation
from changeimpact.ai.validation import validate
from changeimpact.impact.engine import analyse_change, analyse_snapshot


@pytest.fixture
def analysed(base_project: Path, head_project: Path):
    base = analyse_snapshot(base_project, "main")
    head = analyse_snapshot(head_project, "feature/discount-cap")
    return base, head, analyse_change(base, head)


@pytest.fixture
def bundle(analysed):
    base, head, report = analysed
    return build_bundle(report, head, base)


def reply(**overrides) -> str:
    payload = {
        "summary": "The discount calculation changed and reaches several components.",
        "risk_factors": [],
        "component_notes": [],
        "recommended_tests": [],
        "uncertainties": [],
    }
    payload.update(overrides)
    return json.dumps(payload)


# --------------------------------------------------------------------------
# Redaction
# --------------------------------------------------------------------------


def test_assigned_password_value_is_replaced_but_the_line_survives() -> None:
    result = redact("String password = 'hunter2abc';")
    assert "hunter2abc" not in result.text
    assert "password" in result.text
    assert result.redacted


def test_known_key_formats_are_removed() -> None:
    for secret in (
        "AKIAIOSFODNN7EXAMPLE",
        "xoxb-1234567890-abcdefghij",
        "ghp_abcdefghijklmnopqrstuvwxyz0123456789",
        "sk-ant-abcdefghijklmnopqrstuvwxyz0123",
    ):
        assert secret not in redact(f"String s = '{secret}';").text


def test_credentials_in_a_url_are_removed() -> None:
    result = redact("callout:https://user:p4ssw0rd@example.com/api")
    assert "p4ssw0rd" not in result.text


def test_ordinary_source_is_left_alone() -> None:
    line = "Decimal discount = OrderService.calculateDiscount(amount, tier);"
    result = redact(line)
    assert result.text == line
    assert not result.redacted


# --------------------------------------------------------------------------
# Bundling
# --------------------------------------------------------------------------


def test_bundle_has_stable_sequential_evidence_ids(bundle) -> None:
    ids = [item.id for item in bundle.evidence]
    assert ids == [f"E-{i:03d}" for i in range(1, len(ids) + 1)]


def test_bundle_is_deterministic(analysed) -> None:
    base, head, report = analysed
    first = json.dumps(build_bundle(report, head, base).to_dict())
    second = json.dumps(build_bundle(report, head, base).to_dict())
    assert first == second


def test_one_evidence_item_per_source_location(bundle) -> None:
    locations = [(item.file, item.line) for item in bundle.evidence]
    assert len(locations) == len(set(locations))


def test_evidence_carries_the_real_source_line(bundle) -> None:
    item = next(i for i in bundle.evidence if i.line == 12 and "OrderValidator" in i.file)
    assert "Legacy_Code__c" in item.snippet


def test_bundle_does_not_contain_whole_files(bundle) -> None:
    """The repository is never sent; snippets are single trimmed lines."""
    for item in bundle.evidence:
        assert "\n" not in item.snippet
        assert len(item.snippet) <= 200


def test_findings_and_paths_reference_only_minted_ids(bundle) -> None:
    known = bundle.evidence_ids
    for finding in bundle.findings:
        assert set(finding.evidence_ids) <= known
    for path in bundle.paths:
        assert set(path.evidence_ids) <= known


def test_evidence_cap_is_enforced_and_reported(analysed) -> None:
    base, head, report = analysed
    small = build_bundle(report, head, base, max_evidence=5)
    assert len(small.evidence) <= 5
    assert small.truncated


def test_path_cap_is_reported(analysed) -> None:
    base, head, report = analysed
    small = build_bundle(report, head, base, max_paths=1)
    assert len(small.paths) == 1
    assert any("impact path" in note for note in small.truncated)


def test_secrets_in_source_never_reach_the_bundle(
    base_project: Path, head_project: Path
) -> None:
    target = head_project / "force-app/main/default/classes/OrderValidator.cls"
    text = target.read_text(encoding="utf-8")
    target.write_text(
        text.replace(
            "public static void validate(",
            "private static final String TOKEN = 'ghp_abcdefghijklmnopqrstuvwxyz0123456789';\n"
            "    public static void validate(",
        ),
        encoding="utf-8",
    )

    base = analyse_snapshot(base_project, "main")
    head = analyse_snapshot(head_project, "head")
    bundle = build_bundle(analyse_change(base, head), head, base)

    serialised = json.dumps(bundle.to_dict())
    assert "ghp_abcdefghijklmnopqrstuvwxyz0123456789" not in serialised


# --------------------------------------------------------------------------
# Schema
# --------------------------------------------------------------------------


def test_a_claim_without_evidence_is_refused_by_the_schema() -> None:
    with pytest.raises(ValidationError):
        AiExplanation.model_validate(
            {
                "summary": "x",
                "risk_factors": [
                    {
                        "title": "t",
                        "severity": "high",
                        "explanation": "e",
                        "evidence_ids": [],
                    }
                ],
            }
        )


def test_unexpected_fields_are_refused() -> None:
    with pytest.raises(ValidationError):
        AiExplanation.model_validate({"summary": "x", "verdict": "safe to deploy"})


def test_the_schema_offers_no_way_to_claim_a_test_was_run() -> None:
    fields = set(AiExplanation.model_json_schema()["$defs"]["RecommendedTest"]["properties"])
    assert fields == {"title", "rationale", "target_component_id", "evidence_ids"}


# --------------------------------------------------------------------------
# Validation: the point of the phase
# --------------------------------------------------------------------------


def test_a_hallucinated_evidence_id_is_rejected(bundle) -> None:
    """The acceptance test for the AI layer."""
    explanation = AiExplanation.model_validate(
        {
            "summary": "Something changed.",
            "risk_factors": [
                {
                    "title": "Real",
                    "severity": "high",
                    "explanation": "Backed by the bundle.",
                    "evidence_ids": ["E-001"],
                },
                {
                    "title": "Invented",
                    "severity": "high",
                    "explanation": "Cites evidence that was never supplied.",
                    "evidence_ids": ["E-999"],
                },
            ],
        }
    )

    result = validate(explanation, bundle)
    assert [f.title for f in result.explanation.risk_factors] == ["Real"]
    assert len(result.rejected) == 1
    assert "E-999" in result.rejected[0].reason
    assert result.unsupported_claim_rate == 0.5


def test_a_fabricated_component_is_rejected(bundle) -> None:
    explanation = AiExplanation.model_validate(
        {
            "summary": "Something changed.",
            "component_notes": [
                {
                    "component_id": "ApexClass:PhantomService",
                    "note": "This class does not exist.",
                    "evidence_ids": ["E-001"],
                }
            ],
        }
    )
    result = validate(explanation, bundle)
    assert result.explanation.component_notes == []
    assert "not in the bundle" in result.rejected[0].reason


def test_a_fabricated_test_target_is_rejected(bundle) -> None:
    explanation = AiExplanation.model_validate(
        {
            "summary": "Something changed.",
            "recommended_tests": [
                {
                    "title": "Test the ghost",
                    "rationale": "It does not exist.",
                    "target_component_id": "ApexClass:Ghost",
                    "evidence_ids": ["E-001"],
                }
            ],
        }
    )
    result = validate(explanation, bundle)
    assert result.explanation.recommended_tests == []


def test_valid_claims_survive_untouched(bundle) -> None:
    component = bundle.findings[0].component_id
    explanation = AiExplanation.model_validate(
        {
            "summary": "A real summary.",
            "component_notes": [
                {
                    "component_id": component,
                    "note": "Genuinely affected.",
                    "evidence_ids": ["E-001"],
                }
            ],
        }
    )
    result = validate(explanation, bundle)
    assert len(result.explanation.component_notes) == 1
    assert result.rejected == []
    assert result.unsupported_claim_rate == 0.0
    assert result.is_clean


def test_an_invented_object_in_the_summary_is_flagged(bundle) -> None:
    explanation = AiExplanation.model_validate(
        {"summary": "The change also affects Ghost__c through a hidden path."}
    )
    result = validate(explanation, bundle)
    assert "Ghost__c" in result.unverified_mentions


def test_an_invented_class_in_the_summary_is_flagged(bundle) -> None:
    explanation = AiExplanation.model_validate(
        {"summary": "PhantomService is also involved in this change."}
    )
    result = validate(explanation, bundle)
    assert "PhantomService" in result.unverified_mentions


def test_real_components_in_the_summary_are_not_flagged(bundle) -> None:
    explanation = AiExplanation.model_validate(
        {"summary": "OrderService changed, which reaches OrderController and Order__c."}
    )
    result = validate(explanation, bundle)
    assert result.unverified_mentions == []


def test_ordinary_prose_is_not_flagged(bundle) -> None:
    explanation = AiExplanation.model_validate(
        {
            "summary": (
                "The change is small. However, it reaches further than the diff "
                "suggests. Because of this, review carefully."
            )
        }
    )
    result = validate(explanation, bundle)
    assert result.unverified_mentions == []


# --------------------------------------------------------------------------
# Providers
# --------------------------------------------------------------------------


def test_the_default_provider_sends_nothing() -> None:
    settings = AiSettings.from_env({})
    assert settings.provider == "none"
    assert settings.enabled is False
    assert isinstance(build_provider(settings), NoProvider)


def test_providers_are_selected_by_name() -> None:
    cases = {
        "anthropic": AnthropicProvider,
        "openai": OpenAiCompatibleProvider,
        "ollama": OllamaProvider,
    }
    for name, expected in cases.items():
        provider = build_provider(AiSettings(provider=name, api_key="k"))
        assert isinstance(provider, expected)


def test_an_unknown_provider_is_refused() -> None:
    with pytest.raises(ProviderError, match="Unknown AI provider"):
        build_provider(AiSettings(provider="telepathy"))


def test_a_hosted_provider_requires_a_key() -> None:
    provider = AnthropicProvider(AiSettings(provider="anthropic"))
    with pytest.raises(ProviderError, match="CHANGEIMPACT_AI_API_KEY"):
        provider.complete("s", "u")


def test_settings_read_from_the_environment() -> None:
    settings = AiSettings.from_env(
        {
            "CHANGEIMPACT_AI_PROVIDER": "Ollama",
            "CHANGEIMPACT_AI_MODEL": "llama3.1",
            "CHANGEIMPACT_AI_MAX_TOKENS": "500",
        }
    )
    assert settings.provider == "ollama"
    assert settings.model == "llama3.1"
    assert settings.max_output_tokens == 500
    assert settings.enabled


# --------------------------------------------------------------------------
# Orchestration
# --------------------------------------------------------------------------


def test_disabled_ai_returns_a_clear_status(analysed) -> None:
    base, head, report = analysed
    result = explain(report, head, base, settings=AiSettings(provider="none"))
    assert result.status == "disabled"
    assert result.available is False
    assert result.explanation is None
    assert any("switched off" in note for note in result.notes)


def test_a_valid_reply_is_accepted(analysed) -> None:
    base, head, report = analysed
    provider = ScriptedProvider(
        [
            reply(
                risk_factors=[
                    {
                        "title": "Signature change",
                        "severity": "high",
                        "explanation": "Callers must pass the new argument.",
                        "evidence_ids": ["E-001"],
                    }
                ]
            )
        ]
    )
    result = explain(report, head, base, provider=provider)
    assert result.available
    assert result.attempts == 1
    assert result.validation.unsupported_claim_rate == 0.0


def test_malformed_json_is_retried_once_then_reported(analysed) -> None:
    base, head, report = analysed
    provider = ScriptedProvider(["not json at all", "still not json"])
    result = explain(report, head, base, provider=provider)
    assert result.status == "error"
    assert result.attempts == 2
    assert "JSON" in (result.error or "")
    assert any("deterministic findings are unaffected" in n for n in result.notes)


def test_a_retry_can_succeed(analysed) -> None:
    base, head, report = analysed
    provider = ScriptedProvider(["{ broken", reply()])
    result = explain(report, head, base, provider=provider)
    assert result.available
    assert result.attempts == 2


def test_a_fenced_reply_is_still_parsed(analysed) -> None:
    base, head, report = analysed
    provider = ScriptedProvider([f"```json\n{reply()}\n```"])
    assert explain(report, head, base, provider=provider).available


def test_a_provider_failure_does_not_fail_the_analysis(analysed) -> None:
    base, head, report = analysed

    class Failing:
        name = "failing"
        model = "none"

        def complete(self, system: str, user: str):
            raise ProviderError("network unreachable")

    result = explain(report, head, base, provider=Failing())
    assert result.status == "error"
    assert "network unreachable" in result.error


def test_rejected_claims_are_surfaced_as_a_note(analysed) -> None:
    base, head, report = analysed
    provider = ScriptedProvider(
        [
            reply(
                risk_factors=[
                    {
                        "title": "Invented",
                        "severity": "high",
                        "explanation": "Cites nothing real.",
                        "evidence_ids": ["E-404"],
                    }
                ]
            )
        ]
    )
    result = explain(report, head, base, provider=provider)
    assert result.available
    assert result.explanation.risk_factors == []
    assert any("were removed" in note for note in result.notes)


def test_the_result_records_provenance(analysed) -> None:
    base, head, report = analysed
    result = explain(report, head, base, provider=ScriptedProvider([reply()]))
    payload = result.to_dict()
    assert payload["prompt_version"]
    assert payload["schema_version"]
    assert payload["generated_at"]
    assert payload["provider"]["model"] == "scripted-1"
    assert payload["bundle"]["evidence_count"] > 0


def test_the_prompt_contains_the_bundle_and_the_rules(analysed) -> None:
    base, head, report = analysed
    bundle = build_bundle(report, head, base)
    user = build_user_prompt(bundle)

    assert "E-001" in user
    assert "evidence_ids" in user
    assert "cite at least one evidence id" in SYSTEM_PROMPT
    assert "Never state or imply that a test was executed" in SYSTEM_PROMPT


def test_the_prompt_never_contains_whole_source_files(analysed) -> None:
    base, head, report = analysed
    user = build_user_prompt(build_bundle(report, head, base))
    assert "public with sharing class OrderService" not in user
