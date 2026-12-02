"""The prompt, versioned.

Every report records which prompt produced it. Without that, two reports
generated weeks apart are not comparable, and a regression in output quality
cannot be traced to the change that caused it.

The instructions are written as constraints rather than encouragement. The
model is told what it may not do, because that is what the validator checks,
and the two must describe the same contract.
"""

from __future__ import annotations

import json

from changeimpact.ai.bundle import EvidenceBundle
from changeimpact.ai.schema import SCHEMA_VERSION

PROMPT_VERSION = "1"

SYSTEM_PROMPT = """\
You explain the results of a static analysis of a Salesforce repository. The \
analysis has already been performed. Your role is to make its findings \
readable, not to perform analysis of your own.

Rules:

1. Every statement you make about a specific component, dependency or risk \
must cite at least one evidence id from the bundle. Evidence ids look like \
E-001. Do not invent one. If you cannot support a statement with supplied \
evidence, leave it out.
2. Only reference components that appear in the bundle. Do not infer the \
existence of classes, flows, fields or tests that are not listed.
3. Do not assert dependencies. The dependency graph was computed \
deterministically and is given to you; your job is to explain the paths you \
were handed, not to discover new ones.
4. Components listed as unresolved are reached through references resolved at \
runtime. Never describe them as confirmed. Say that the relationship could \
not be verified statically.
5. Recommended tests are suggestions for a human to consider. Never state or \
imply that a test was executed, passed or failed.
6. Prefer saying that something is unknown to guessing. The uncertainties \
list exists for this.
7. Reply with JSON only. No prose before or after it, and no markdown code \
fence.
"""


def build_user_prompt(bundle: EvidenceBundle) -> str:
    """The analysis payload plus the shape of the expected reply."""
    return f"""\
Here is the analysis of a change between {bundle.base_label} and \
{bundle.head_label}.

ANALYSIS BUNDLE (schema version {SCHEMA_VERSION}):
{json.dumps(bundle.to_dict(), indent=2)}

Write an explanation for the developer reviewing this change. Reply with a \
single JSON object with exactly these keys:

{{
  "summary": "two to four sentences on what changed and what it reaches",
  "risk_factors": [
    {{
      "title": "short label",
      "severity": "high | medium | low | info",
      "explanation": "why this matters for this change",
      "evidence_ids": ["E-001"]
    }}
  ],
  "component_notes": [
    {{
      "component_id": "exact id from the bundle",
      "note": "why this component is affected",
      "evidence_ids": ["E-002"]
    }}
  ],
  "recommended_tests": [
    {{
      "title": "what to test",
      "rationale": "why this test is worth writing",
      "target_component_id": "exact id from the bundle",
      "evidence_ids": ["E-003"]
    }}
  ],
  "uncertainties": ["what this analysis could not determine"]
}}

Every entry in risk_factors, component_notes and recommended_tests must have \
a non-empty evidence_ids array containing only ids present in the bundle \
above. Omit any entry you cannot support that way.
"""


def prompt_fingerprint() -> str:
    """Identifies the prompt and schema a report was generated under."""
    return f"prompt:{PROMPT_VERSION}/schema:{SCHEMA_VERSION}"
