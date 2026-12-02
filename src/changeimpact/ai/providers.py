"""Talking to a model, or deliberately not.

The default provider is ``none``. Nothing leaves the machine unless someone
configures a provider on purpose, and the deterministic report is complete
without one — the AI layer explains findings, it never produces them.

Requests use the standard library rather than a vendor SDK. Three reasons:
the project installs with no compiled or vendor dependencies, the code shows
exactly what is sent, and switching between a hosted model and a local one
through Ollama costs nothing.
"""

from __future__ import annotations

import json
import os
import time
import urllib.error
import urllib.request
from dataclasses import dataclass
from typing import Protocol

DEFAULT_TIMEOUT_SECONDS = 90
DEFAULT_MAX_OUTPUT_TOKENS = 2000


class ProviderError(Exception):
    """A provider could not produce a reply."""


@dataclass(frozen=True, slots=True)
class ProviderResponse:
    text: str
    model: str
    provider: str
    input_tokens: int | None = None
    output_tokens: int | None = None
    latency_ms: int | None = None

    def to_dict(self) -> dict:
        return {
            "provider": self.provider,
            "model": self.model,
            "input_tokens": self.input_tokens,
            "output_tokens": self.output_tokens,
            "latency_ms": self.latency_ms,
        }


class Provider(Protocol):
    name: str
    model: str

    def complete(self, system: str, user: str) -> ProviderResponse: ...


@dataclass(frozen=True, slots=True)
class AiSettings:
    provider: str = "none"
    model: str = ""
    api_key: str = ""
    base_url: str = ""
    timeout: int = DEFAULT_TIMEOUT_SECONDS
    max_output_tokens: int = DEFAULT_MAX_OUTPUT_TOKENS

    @classmethod
    def from_env(cls, env: dict[str, str] | None = None) -> AiSettings:
        source = env if env is not None else dict(os.environ)

        def read(key: str, fallback: str = "") -> str:
            return (source.get(key) or "").strip() or fallback

        def read_int(key: str, fallback: int) -> int:
            raw = read(key)
            if not raw:
                return fallback
            try:
                value = int(raw)
            except ValueError:
                return fallback
            return value if value > 0 else fallback

        return cls(
            provider=read("CHANGEIMPACT_AI_PROVIDER", "none").lower(),
            model=read("CHANGEIMPACT_AI_MODEL"),
            api_key=read("CHANGEIMPACT_AI_API_KEY"),
            base_url=read("CHANGEIMPACT_AI_BASE_URL"),
            timeout=read_int("CHANGEIMPACT_AI_TIMEOUT", DEFAULT_TIMEOUT_SECONDS),
            max_output_tokens=read_int(
                "CHANGEIMPACT_AI_MAX_TOKENS", DEFAULT_MAX_OUTPUT_TOKENS
            ),
        )

    @property
    def enabled(self) -> bool:
        return self.provider not in ("", "none", "off", "disabled")


class NoProvider:
    """The default. Explains nothing and says so."""

    name = "none"
    model = ""

    def complete(self, system: str, user: str) -> ProviderResponse:
        raise ProviderError(
            "No AI provider is configured. The deterministic report is complete "
            "without one; set CHANGEIMPACT_AI_PROVIDER to add explanations."
        )


class ScriptedProvider:
    """Returns a prepared reply. Used by the tests.

    Having a provider that cannot reach the network means the validation and
    reporting paths are covered without an API key, which matters because
    those are the parts that keep a model honest.
    """

    name = "scripted"

    def __init__(self, replies: list[str], model: str = "scripted-1") -> None:
        self.model = model
        self._replies = list(replies)
        self.calls: list[tuple[str, str]] = []

    def complete(self, system: str, user: str) -> ProviderResponse:
        self.calls.append((system, user))
        if not self._replies:
            raise ProviderError("ScriptedProvider ran out of replies")
        return ProviderResponse(
            text=self._replies.pop(0), model=self.model, provider=self.name
        )


class _HttpProvider:
    """Shared JSON-over-HTTP plumbing."""

    name = "http"

    def __init__(self, settings: AiSettings) -> None:
        self.settings = settings
        self.model = settings.model

    def _post(self, url: str, payload: dict, headers: dict[str, str]) -> dict:
        body = json.dumps(payload).encode("utf-8")
        request = urllib.request.Request(  # noqa: S310 - fixed https endpoints
            url,
            data=body,
            headers={"Content-Type": "application/json", **headers},
            method="POST",
        )
        started = time.monotonic()
        try:
            with urllib.request.urlopen(  # noqa: S310 - see above
                request, timeout=self.settings.timeout
            ) as response:
                raw = response.read().decode("utf-8")
        except urllib.error.HTTPError as exc:
            detail = exc.read().decode("utf-8", errors="replace")[:500]
            raise ProviderError(f"{self.name} returned HTTP {exc.code}: {detail}") from exc
        except urllib.error.URLError as exc:
            raise ProviderError(f"{self.name} could not be reached: {exc.reason}") from exc

        self._latency_ms = int((time.monotonic() - started) * 1000)
        try:
            return json.loads(raw)
        except json.JSONDecodeError as exc:
            raise ProviderError(f"{self.name} returned a non-JSON body") from exc

    def _require_key(self) -> str:
        if not self.settings.api_key:
            raise ProviderError(
                f"{self.name} needs CHANGEIMPACT_AI_API_KEY to be set."
            )
        return self.settings.api_key


class AnthropicProvider(_HttpProvider):
    name = "anthropic"
    DEFAULT_MODEL = "claude-sonnet-5-5"

    def complete(self, system: str, user: str) -> ProviderResponse:
        model = self.model or self.DEFAULT_MODEL
        data = self._post(
            (self.settings.base_url or "https://api.anthropic.com") + "/v1/messages",
            {
                "model": model,
                "max_tokens": self.settings.max_output_tokens,
                "temperature": 0,
                "system": system,
                "messages": [{"role": "user", "content": user}],
            },
            {
                "x-api-key": self._require_key(),
                "anthropic-version": "2023-06-01",
            },
        )
        blocks = data.get("content") or []
        text = "".join(b.get("text", "") for b in blocks if b.get("type") == "text")
        usage = data.get("usage") or {}
        return ProviderResponse(
            text=text,
            model=data.get("model", model),
            provider=self.name,
            input_tokens=usage.get("input_tokens"),
            output_tokens=usage.get("output_tokens"),
            latency_ms=getattr(self, "_latency_ms", None),
        )


class OpenAiCompatibleProvider(_HttpProvider):
    """Covers OpenAI and anything that mirrors its chat completions API."""

    name = "openai"
    DEFAULT_MODEL = "gpt-4o-mini"

    def complete(self, system: str, user: str) -> ProviderResponse:
        model = self.model or self.DEFAULT_MODEL
        data = self._post(
            (self.settings.base_url or "https://api.openai.com/v1") + "/chat/completions",
            {
                "model": model,
                "temperature": 0,
                "max_tokens": self.settings.max_output_tokens,
                "response_format": {"type": "json_object"},
                "messages": [
                    {"role": "system", "content": system},
                    {"role": "user", "content": user},
                ],
            },
            {"Authorization": f"Bearer {self._require_key()}"},
        )
        choices = data.get("choices") or [{}]
        text = (choices[0].get("message") or {}).get("content", "")
        usage = data.get("usage") or {}
        return ProviderResponse(
            text=text,
            model=data.get("model", model),
            provider=self.name,
            input_tokens=usage.get("prompt_tokens"),
            output_tokens=usage.get("completion_tokens"),
            latency_ms=getattr(self, "_latency_ms", None),
        )


class OllamaProvider(_HttpProvider):
    """A model running on this machine. No key, no cost, no data leaving."""

    name = "ollama"
    DEFAULT_MODEL = "llama3.1"

    def complete(self, system: str, user: str) -> ProviderResponse:
        model = self.model or self.DEFAULT_MODEL
        data = self._post(
            (self.settings.base_url or "http://localhost:11434") + "/api/chat",
            {
                "model": model,
                "stream": False,
                "format": "json",
                "options": {"temperature": 0},
                "messages": [
                    {"role": "system", "content": system},
                    {"role": "user", "content": user},
                ],
            },
            {},
        )
        return ProviderResponse(
            text=(data.get("message") or {}).get("content", ""),
            model=data.get("model", model),
            provider=self.name,
            input_tokens=data.get("prompt_eval_count"),
            output_tokens=data.get("eval_count"),
            latency_ms=getattr(self, "_latency_ms", None),
        )


_REGISTRY: dict[str, type[_HttpProvider]] = {
    "anthropic": AnthropicProvider,
    "openai": OpenAiCompatibleProvider,
    "ollama": OllamaProvider,
}


def build_provider(settings: AiSettings) -> Provider:
    """Pick a provider from configuration."""
    if not settings.enabled:
        return NoProvider()
    factory = _REGISTRY.get(settings.provider)
    if factory is None:
        raise ProviderError(
            f"Unknown AI provider {settings.provider!r}. "
            f"Choose one of: none, {', '.join(sorted(_REGISTRY))}."
        )
    return factory(settings)
