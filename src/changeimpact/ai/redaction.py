"""Removing secrets before anything leaves the machine.

Source code contains credentials more often than anyone would like. The
evidence bundle is the only thing this product sends to a model, so it is the
only place a secret could escape, and it is redacted unconditionally — not as
an option a user can forget to enable.

Redaction is deliberately over-eager. A false positive costs one unreadable
snippet; a false negative sends a live key to a third party. When the two are
not symmetric, the conservative rule is the correct one.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

PLACEHOLDER = "[redacted]"

#: Ordered so that the most specific pattern claims a match first.
_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    (
        "private_key",
        re.compile(r"-----BEGIN[A-Z ]*PRIVATE KEY-----.*?-----END[A-Z ]*PRIVATE KEY-----", re.S),
    ),
    ("aws_access_key", re.compile(r"\b(?:AKIA|ASIA)[0-9A-Z]{16}\b")),
    ("slack_token", re.compile(r"\bxox[abprs]-[0-9A-Za-z-]{10,}\b")),
    ("github_token", re.compile(r"\bgh[pousr]_[0-9A-Za-z]{30,}\b")),
    ("anthropic_key", re.compile(r"\bsk-ant-[0-9A-Za-z_-]{20,}\b")),
    ("openai_key", re.compile(r"\bsk-[0-9A-Za-z]{32,}\b")),
    ("jwt", re.compile(r"\beyJ[0-9A-Za-z_-]{8,}\.[0-9A-Za-z_-]{8,}\.[0-9A-Za-z_-]{8,}\b")),
    # Salesforce session ids and org-scoped secrets.
    ("salesforce_session", re.compile(r"\b00D[0-9A-Za-z]{12,15}![0-9A-Za-z._-]{40,}")),
    (
        "assigned_secret",
        re.compile(
            r"(?i)\b(password|passwd|pwd|secret|token|api[_-]?key|apikey|client[_-]?secret"
            r"|consumer[_-]?secret|private[_-]?key|access[_-]?token|refresh[_-]?token"
            r"|session[_-]?id|authorization)\b\s*(?:=|:|=>)\s*'([^']{4,})'"
        ),
    ),
    (
        "assigned_secret_bare",
        re.compile(
            r"(?i)\b(password|passwd|pwd|secret|token|api[_-]?key|apikey|client[_-]?secret"
            r"|consumer[_-]?secret|private[_-]?key|access[_-]?token|refresh[_-]?token"
            r"|session[_-]?id|authorization)\b\s*(?:=|:|=>)\s*\"([^\"]{4,})\""
        ),
    ),
    ("basic_auth_url", re.compile(r"\b[a-z][a-z0-9+.-]*://[^\s:/@]+:[^\s:/@]+@")),
)


@dataclass(frozen=True, slots=True)
class RedactionResult:
    text: str
    #: Which pattern names fired, for the audit trail.
    kinds: tuple[str, ...]

    @property
    def redacted(self) -> bool:
        return bool(self.kinds)


def redact(text: str) -> RedactionResult:
    """Replace anything that looks like a credential.

    For an assignment such as ``password = 'hunter2'`` only the value is
    replaced, so the surrounding line still reads as evidence.
    """
    if not text:
        return RedactionResult(text, ())

    fired: list[str] = []
    result = text

    for name, pattern in _PATTERNS:
        if name.startswith("assigned_secret"):
            def substitute(match: re.Match[str]) -> str:
                quote = "'" if match.group(0).rstrip().endswith("'") else '"'
                return f"{match.group(1)} = {quote}{PLACEHOLDER}{quote}"

            result, count = pattern.subn(substitute, result)
        elif name == "basic_auth_url":
            result, count = pattern.subn(f"{PLACEHOLDER}@", result)
        else:
            result, count = pattern.subn(PLACEHOLDER, result)

        if count:
            fired.append(name)

    return RedactionResult(result, tuple(fired))


def redact_text(text: str) -> str:
    """Convenience wrapper when the caller does not need the audit detail."""
    return redact(text).text
