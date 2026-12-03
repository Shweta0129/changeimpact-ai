"""The release report and its three renderings.

Renderers must not invent facts, and they must not quietly drop the
qualifications the engine attached to them. Several tests here exist only to
check that a caveat survives the trip from the analysis to the page: that a
suggested test is still labelled as never executed, that an unresolved
component is not presented as affected, and that a rejected AI claim is shown
as rejected rather than omitted.
"""

from __future__ import annotations

import json
import re
import shutil
from pathlib import Path

import pytest

from changeimpact.ai.explain import explain
from changeimpact.ai.providers import ScriptedProvider
from changeimpact.impact.engine import analyse_change, analyse_snapshot, analyse_snapshots
from changeimpact.report import (
    COMMENT_MARKER,
    build_release_report,
    render_html,
    render_markdown,
)
from changeimpact.report.markdown import MAX_COMMENT_CHARS


@pytest.fixture
def report(base_project: Path, head_project: Path):
    impact = analyse_snapshots(base_project, head_project, "main", "feature/discount-cap")
    return build_release_report(impact, repository="owner/repo")


@pytest.fixture
def report_with_ai(base_project: Path, head_project: Path):
    base = analyse_snapshot(base_project, "main")
    head = analyse_snapshot(head_project, "feature/discount-cap")
    impact = analyse_change(base, head)
    reply = json.dumps(
        {
            "summary": "The discount calculation changed and reaches Ghost__c.",
            "risk_factors": [
                {
                    "title": "Signature change",
                    "severity": "high",
                    "explanation": "Callers must pass the new argument.",
                    "evidence_ids": ["E-001"],
                },
                {
                    "title": "Invented",
                    "severity": "high",
                    "explanation": "Cites nothing real.",
                    "evidence_ids": ["E-404"],
                },
            ],
            "component_notes": [],
            "recommended_tests": [
                {
                    "title": "Cover the cap boundary",
                    "rationale": "New behaviour with no coverage.",
                    "target_component_id": "ApexClass:OrderService",
                    "evidence_ids": ["E-001"],
                }
            ],
            "uncertainties": ["Dynamic references could not be resolved."],
        }
    )
    explanation = explain(impact, head, base, provider=ScriptedProvider([reply]))
    return build_release_report(impact, explanation, repository="owner/repo")


# --------------------------------------------------------------------------
# The report object
# --------------------------------------------------------------------------


def test_headline_counts_rather_than_judging(report) -> None:
    """The product reports risk factors; a human decides."""
    headline = report.headline
    assert "component(s) changed" in headline
    for verdict in ("safe", "unsafe", "approved", "ready to deploy"):
        assert verdict not in headline.lower()


def test_totals_match_the_analysis(report) -> None:
    assert report.totals["changed"] == 5
    assert report.totals["origins"] == 2
    assert report.totals["affected"] == 7
    assert report.totals["max_depth"] == 2


def test_provenance_records_what_was_compared(report) -> None:
    payload = report.to_dict()["provenance"]
    assert payload["base"] == "main"
    assert payload["head"] == "feature/discount-cap"
    assert payload["generated_at"]
    assert payload["parser_version"]


def test_report_without_ai_has_no_ai_section(report) -> None:
    assert "ai" not in report.to_dict()
    assert report.has_explanation is False


def test_report_serialises(report) -> None:
    assert json.loads(json.dumps(report.to_dict()))["headline"]


def test_an_empty_change_says_so(base_project: Path, tmp_path: Path) -> None:
    twin = tmp_path / "twin"
    shutil.copytree(base_project, twin)
    empty = build_release_report(analyse_snapshots(base_project, twin, "a", "b"))
    assert "No Salesforce components differ" in empty.headline


# --------------------------------------------------------------------------
# Markdown
# --------------------------------------------------------------------------


def test_comment_starts_with_the_marker(report) -> None:
    """The marker lets a re-run update its comment instead of stacking."""
    assert render_markdown(report).startswith(COMMENT_MARKER)


def test_comment_leads_with_the_headline(report) -> None:
    lines = [line for line in render_markdown(report).splitlines() if line.strip()]
    assert lines[1] == "## ChangeImpact"
    assert "component(s) changed" in lines[2]


def test_comment_links_evidence_when_given_a_repository(report) -> None:
    text = render_markdown(report, repository_url="https://github.com/owner/repo")
    assert "https://github.com/owner/repo/blob/HEAD/" in text
    assert "#L12" in text


def test_comment_degrades_to_plain_references_without_a_repository(report) -> None:
    text = render_markdown(report)
    assert "](http" not in text
    assert "`OrderValidator.cls:12`" in text


def test_comment_states_that_tests_were_not_run(report) -> None:
    assert "does not run them" in render_markdown(report)


def test_comment_keeps_unresolved_separate_from_affected(report) -> None:
    text = render_markdown(report)
    assert "### Unresolved" in text
    assert "could not be confirmed statically" in text
    unresolved_section = text.split("### Unresolved")[1].split("###")[0]
    assert "LegacyOrderJob" in unresolved_section


def test_comment_fits_inside_a_github_comment(report) -> None:
    assert len(render_markdown(report)) <= MAX_COMMENT_CHARS


def test_an_oversized_report_is_truncated_with_a_note(report, monkeypatch) -> None:
    monkeypatch.setattr("changeimpact.report.markdown.MAX_COMMENT_CHARS", 1200)
    text = render_markdown(report)
    assert len(text) <= 1200
    assert "Report truncated" in text


def test_table_cells_cannot_break_the_table(report) -> None:
    """A pipe inside a finding would otherwise split the row."""
    for line in render_markdown(report).splitlines():
        if line.startswith("| 🔴") or line.startswith("| 🟡"):
            assert line.count("|") == 5, line


def test_comment_shows_ai_verification_counts(report_with_ai) -> None:
    text = render_markdown(report_with_ai)
    assert "claims verified" in text
    assert "1 claim(s) removed" in text
    assert "Invented" in text, "a rejected claim is shown as rejected, not hidden"


def test_comment_labels_suggested_tests_as_never_executed(report_with_ai) -> None:
    assert "written by a model, never executed" in render_markdown(report_with_ai)


def test_comment_flags_an_unverified_mention(report_with_ai) -> None:
    assert "Ghost__c" in render_markdown(report_with_ai)
    assert "Treat as unverified" in render_markdown(report_with_ai)


def test_path_chain_reads_from_the_component_outwards(report) -> None:
    """A two-hop chain must start where the bullet says it does.

    Paths are stored origin-first, so a renderer that walks them forward
    describes the route backwards: it opens at the origin under a heading
    naming the far end. The bot comment shipped that way once.
    """
    line = next(
        line
        for line in render_markdown(report).splitlines()
        if "via" in line and "orderSummary.js" in line
    )
    assert line.index("OrderController") < line.index("OrderService")


def test_html_path_chain_reads_in_the_same_direction(report) -> None:
    page = render_html(report)
    row = page.split("LwcBundle:orderSummary")[-1].split("</tr>")[0]
    assert row.index("OrderController") < row.index("OrderService")


# --------------------------------------------------------------------------
# HTML
# --------------------------------------------------------------------------


def test_page_is_self_contained(report) -> None:
    """No external requests: it must work from disk, Pages or an attachment."""
    page = render_html(report)
    assert "<script" not in page.lower()
    assert "http://" not in page.replace("http://www.w3.org", "")
    assert "cdn." not in page
    assert "<style>" in page


def test_page_declares_a_viewport_and_a_title(report) -> None:
    page = render_html(report, title="Order discount cap")
    assert "<title>Order discount cap</title>" in page
    assert 'name="viewport"' in page


def test_page_supports_both_colour_schemes(report) -> None:
    page = render_html(report)
    assert "prefers-color-scheme: dark" in page
    assert "--paper" in page


def test_page_follows_the_editorial_constraints(report) -> None:
    """ADR 0002: no gradients, no shadows, no rounded corners."""
    style = render_html(report).split("<style>")[1].split("</style>")[0]
    assert "gradient" not in style
    assert "box-shadow" not in style
    assert "border-radius" not in style


def test_page_numbers_its_sections(report) -> None:
    page = render_html(report)
    assert '<span class="num">01</span>Summary' in page
    assert '<span class="num">02</span>Findings' in page


def test_page_draws_an_orthogonal_schematic(report) -> None:
    page = render_html(report)
    assert "<svg" in page
    paths = re.findall(r'class="edge"[^>]*d="([^"]+)"', page)
    assert paths, "expected dependency connectors"
    for definition in paths:
        # Only horizontal and vertical segments: a right-angle schematic.
        assert re.fullmatch(r"M [\d-]+ [\d-]+ H [\d-]+ V [\d-]+ H [\d-]+", definition)


def test_schematic_explains_the_arrow_direction(report) -> None:
    assert "Impact travels the other way" in render_html(report)


def test_page_escapes_component_names(report) -> None:
    page = render_html(report)
    assert "<script>" not in page
    assert "Order__c" in page


def test_page_states_it_does_not_approve_a_deployment(report) -> None:
    flattened = " ".join(render_html(report).split())
    assert "does not approve a deployment" in flattened
    assert "it does not run tests" in flattened


def test_page_shows_rejected_ai_claims(report_with_ai) -> None:
    page = render_html(report_with_ai)
    assert "Removed claims" in page
    assert "Invented" in page
    assert "unsupported rate" in page


def test_page_labels_suggested_tests(report_with_ai) -> None:
    page = render_html(report_with_ai)
    assert "none has been executed" in page


def test_page_omits_the_ai_section_when_there_is_none(report) -> None:
    assert "AI explanation" not in render_html(report)


def test_page_renders_without_affected_components(base_project: Path, tmp_path: Path) -> None:
    twin = tmp_path / "twin"
    shutil.copytree(base_project, twin)
    empty = build_release_report(analyse_snapshots(base_project, twin, "a", "b"))
    page = render_html(empty)
    assert "No downstream component is affected." in page
    assert "<svg" not in page
