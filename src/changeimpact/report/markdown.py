"""The pull-request comment.

Written for someone glancing at a notification, so the first two lines carry
the whole story and everything else is collapsed. A bot comment that must be
scrolled gets ignored, and an ignored comment is worse than none because it
trains people to skip the next one.

GitHub caps a comment at 65,536 characters. Long sections are truncated with
a stated count rather than silently cut, and the caller is told whether the
limit bit.
"""

from __future__ import annotations

from changeimpact.report.model import ReleaseReport

#: GitHub's hard limit, with room for the wrapper the Action adds.
MAX_COMMENT_CHARS = 60_000

#: Identifies the bot's own comment so a re-run updates it instead of stacking.
COMMENT_MARKER = "<!-- changeimpact-report -->"

_SEVERITY_MARK = {"high": "🔴", "medium": "🟡", "low": "⚪", "info": "·"}


def render_markdown(report: ReleaseReport, *, repository_url: str | None = None) -> str:
    """Render the report as a GitHub comment."""
    lines: list[str] = [COMMENT_MARKER, "## ChangeImpact", "", report.headline, ""]

    _add_findings(lines, report, repository_url)
    _add_affected(lines, report, repository_url)
    _add_unresolved(lines, report)
    _add_tests(lines, report)
    _add_explanation(lines, report)
    _add_limitations(lines, report)
    _add_footer(lines, report)

    text = "\n".join(lines)
    if len(text) > MAX_COMMENT_CHARS:
        text = (
            text[: MAX_COMMENT_CHARS - 200].rstrip()
            + "\n\n_Report truncated to fit a GitHub comment. "
            "The full report is attached to this run as JSON._\n"
        )
    return text


def _add_findings(
    lines: list[str], report: ReleaseReport, repository_url: str | None = None
) -> None:
    findings = report.impact.findings
    if not findings:
        lines += ["No findings.", ""]
        return

    lines += [
        "### Findings",
        "",
        "| | Finding | Component | Evidence |",
        "| --- | --- | --- | --- |",
    ]
    for finding in findings:
        mark = _SEVERITY_MARK.get(finding.severity.value, "·")
        evidence = (
            ", ".join(_link(e, repository_url) for e in finding.evidence[:2]) or "—"
        )
        lines.append(
            f"| {mark} | **{finding.title}**<br>{_escape(finding.detail)} "
            f"| `{finding.component_id}` | {evidence} |"
        )
    lines.append("")


def _add_affected(
    lines: list[str], report: ReleaseReport, repository_url: str | None
) -> None:
    radius = report.impact.radius
    if not radius.affected:
        lines += ["No downstream components are affected.", ""]
        return

    lines += [
        f"<details open><summary><b>Blast radius — {len(radius.affected)} "
        f"component(s), up to {report.totals['max_depth']} hop(s)</b></summary>",
        "",
    ]
    for depth, members in radius.by_depth().items():
        lines.append(f"**{depth} hop{'s' if depth != 1 else ''} away**")
        lines.append("")
        for component_id in members:
            path = radius.affected[component_id]
            lines.append(f"- `{component_id}`")
            lines.append(f"  - {_path_sentence(path, repository_url)}")
        lines.append("")
    lines += ["</details>", ""]


def _path_sentence(path, repository_url: str | None) -> str:
    """Why this component is in the list, as a readable chain with evidence."""
    steps: list[str] = []
    # edges run origin-first; this sentence starts at the affected component,
    # so it walks them in reverse.
    for step in reversed(path.edges):
        member = f".{step.members[0]}" if step.members else ""
        relation = step.relation_type.value.lower().replace("_", " ")
        location = step.evidence[0] if step.evidence else None
        where = f" {_link(location, repository_url)}" if location else ""
        steps.append(f"{relation}{member} → `{step.target}`{where}")
    return "via " + ", then ".join(steps) if steps else "directly changed"


def _link(location, repository_url: str | None) -> str:
    """A short, clickable reference to one line.

    The file name alone is enough to recognise, and the repository-relative
    prefix is identical on every row, so the full path goes in the URL rather
    than in the table cell.
    """
    label = f"{location.file.rsplit('/', 1)[-1]}:{location.line}"
    if not repository_url:
        return f"`{label}`"
    target = f"{repository_url.rstrip('/')}/blob/HEAD/{location.file}#L{location.line}"
    return f"[`{label}`]({target})"


def _add_unresolved(lines: list[str], report: ReleaseReport) -> None:
    unresolved = report.impact.radius.unresolved
    if not unresolved:
        return
    lines += [
        "### Unresolved",
        "",
        "Reachable only through a reference built at runtime. "
        "These relationships could not be confirmed statically and may or may not be real.",
        "",
    ]
    lines += [f"- `{component_id}`" for component_id in sorted(unresolved)]
    lines.append("")


def _add_tests(lines: list[str], report: ReleaseReport) -> None:
    tests = report.impact.related_tests
    lines.append("### Tests")
    lines.append("")
    if tests:
        lines.append(
            "Existing test classes that reference affected code. "
            "**This report does not run them.**"
        )
        lines.append("")
        lines += [f"- `{t}`" for t in tests]
    else:
        lines.append(
            "No existing test class references the affected code. "
            "That is a coverage gap, not evidence that no test is needed."
        )
    lines.append("")


def _add_explanation(lines: list[str], report: ReleaseReport) -> None:
    result = report.explanation
    if result is None:
        return

    if not result.available:
        lines += [
            "<details><summary>AI explanation unavailable</summary>",
            "",
            f"{result.error or result.status}. The findings above are produced "
            "without a model and are unaffected.",
            "",
            "</details>",
            "",
        ]
        return

    validation = result.validation
    lines += [
        "<details><summary><b>AI explanation</b> — "
        f"{validation.accepted_claims}/{validation.total_claims} claims verified "
        f"against supplied evidence</summary>",
        "",
        result.explanation.summary,
        "",
    ]

    if result.explanation.risk_factors:
        lines.append("**Risk factors**")
        lines.append("")
        for factor in result.explanation.risk_factors:
            cites = ", ".join(f"`{e}`" for e in factor.evidence_ids)
            lines.append(
                f"- _{factor.severity}_ — **{factor.title}**: "
                f"{_escape(factor.explanation)} ({cites})"
            )
        lines.append("")

    if result.explanation.recommended_tests:
        lines += ["**Suggested tests** — written by a model, never executed", ""]
        for test in result.explanation.recommended_tests:
            lines.append(
                f"- **{test.title}** on `{test.target_component_id}`: "
                f"{_escape(test.rationale)}"
            )
        lines.append("")

    if validation.rejected:
        lines += [
            f"**{len(validation.rejected)} claim(s) removed** because they cited "
            "evidence or components that were never supplied:",
            "",
        ]
        lines += [f"- {_escape(c.label)} — {c.reason}" for c in validation.rejected]
        lines.append("")

    if validation.unverified_mentions:
        lines += [
            "The summary mentions "
            + ", ".join(f"`{m}`" for m in validation.unverified_mentions)
            + ", which does not appear in the analysis. Treat as unverified.",
            "",
        ]

    lines += ["</details>", ""]


def _add_limitations(lines: list[str], report: ReleaseReport) -> None:
    if not report.impact.limitations:
        return
    lines += ["<details><summary>Limitations</summary>", ""]
    lines += [f"- {note}" for note in report.impact.limitations]
    lines += ["", "</details>", ""]


def _add_footer(lines: list[str], report: ReleaseReport) -> None:
    provenance = report.provenance
    pieces = [
        f"`{provenance.base_label}` … `{provenance.head_label}`",
        f"parser {provenance.parser_version}",
    ]
    if report.explanation is not None and report.explanation.provider is not None:
        pieces.append(
            f"model {report.explanation.provider.model} "
            f"({report.explanation.fingerprint_line()})"
        )
    lines += [
        "---",
        "",
        "<sub>"
        + " · ".join(pieces)
        + " · This report identifies risk factors; it does not approve a deployment.</sub>",
    ]


def _escape(text: str) -> str:
    """Keep cell contents from breaking the surrounding table."""
    return text.replace("|", "\\|").replace("\n", " ").strip()
