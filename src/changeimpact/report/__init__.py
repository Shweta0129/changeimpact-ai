"""Rendering a completed analysis for people to read.

Three outputs from one report object: JSON for machines and the console's
data file, Markdown for a pull-request comment, and a self-contained HTML
page. None of them computes anything; if a fact is not in the report, no
renderer can invent it.
"""

from changeimpact.report.html import render_html
from changeimpact.report.markdown import COMMENT_MARKER, render_markdown
from changeimpact.report.model import ReleaseReport, ReportProvenance, build_release_report

__all__ = [
    "COMMENT_MARKER",
    "ReleaseReport",
    "ReportProvenance",
    "build_release_report",
    "render_html",
    "render_markdown",
]
