"""The console: one self-contained HTML page.

Styled as a printed engineering assessment, per ADR 0002. Serif headlines,
numbered sections, hairline rules and dense tables carry the hierarchy;
there are no cards, gradients, shadows or rounded corners, and colour is
reserved for the risk signal and the unresolved marker.

The page has no build step and no external requests. Fonts come from the
system stack and the dependency diagram is inline SVG, so the file works from
a local disk, from GitHub Pages, and from an email attachment identically.

The diagram is drawn as a schematic with right-angle connectors rather than a
force-directed layout. A bubble cloud looks impressive in a screenshot and
tells a reader nothing about which component reaches which.
"""

from __future__ import annotations

from html import escape

from changeimpact.graph.traversal import ImpactPath
from changeimpact.report.model import ReleaseReport

_BOX_WIDTH = 188
_BOX_HEIGHT = 32
_COLUMN_GAP = 104
_ROW_GAP = 14
_MARGIN = 16


def render_html(report: ReleaseReport, *, title: str = "Release impact") -> str:
    """Render the whole report as a standalone page."""
    sections = [
        _summary(report),
        _findings(report),
        _blast_radius(report),
        _unresolved(report),
        _tests(report),
        _explanation(report),
        _limitations(report),
    ]
    numbered = "\n".join(
        _section(index, heading, body)
        for index, (heading, body) in enumerate(
            [s for s in sections if s is not None], start=1
        )
    )

    provenance = report.provenance
    return f"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{escape(title)}</title>
<style>{_CSS}</style>
</head>
<body>
<main>
  <header class="masthead">
    <p class="kicker">ChangeImpact · release impact assessment</p>
    <h1>{escape(title)}</h1>
    <p class="standfirst">{escape(report.headline)}</p>
    <dl class="colophon">
      <div><dt>Base</dt><dd>{escape(provenance.base_label)}</dd></div>
      <div><dt>Head</dt><dd>{escape(provenance.head_label)}</dd></div>
      <div><dt>Generated</dt><dd>{escape(provenance.generated_at)}</dd></div>
      <div><dt>Parser</dt><dd>v{escape(provenance.parser_version)}</dd></div>
    </dl>
  </header>
{numbered}
  <footer>
    <p>This report identifies risk factors and the evidence behind them. It does not
    approve a deployment, and it does not run tests. Only this repository is analysed;
    callers in managed packages or other repositories are not visible to it.</p>
  </footer>
</main>
</body>
</html>
"""


# --------------------------------------------------------------------------
# Sections
# --------------------------------------------------------------------------


def _section(number: int, heading: str, body: str) -> str:
    return f"""  <section>
    <h2><span class="num">{number:02d}</span>{escape(heading)}</h2>
{body}
  </section>"""


def _summary(report: ReleaseReport) -> tuple[str, str]:
    totals = report.totals
    cells = [
        ("Changed", totals["changed"], "components differing between revisions"),
        ("Origins", totals["origins"], "whose declarations changed"),
        ("Affected", totals["affected"], "reached downstream"),
        ("Findings", totals["findings"], f"{totals['high_severity']} high severity"),
        ("Unresolved", totals["unresolved"], "runtime references"),
        ("Max depth", totals["max_depth"], "hops from an origin"),
    ]
    figures = "\n".join(
        f'      <div class="figure"><span class="value">{value}</span>'
        f'<span class="label">{escape(label)}</span>'
        f'<span class="note">{escape(note)}</span></div>'
        for label, value, note in cells
    )

    origins = report.impact.changes.origin_ids
    changed = report.impact.changes.changed_component_ids
    rows = "\n".join(
        f"        <tr><td><code>{escape(c)}</code></td>"
        f'<td>{"origin" if c in origins else "call sites updated"}</td></tr>'
        for c in changed
    )
    table = (
        f"""    <table>
      <caption>What differs between the two revisions</caption>
      <thead><tr><th>Component</th><th>Role in this change</th></tr></thead>
      <tbody>
{rows}
      </tbody>
    </table>
    <p class="aside">An <strong>origin</strong> is a component whose declarations changed.
    Only origins start a blast radius: a class whose call sites were updated to match
    someone else&rsquo;s new signature is changed, but it causes nothing.</p>"""
        if changed
        else "    <p>Nothing differs between these revisions.</p>"
    )

    return "Summary", f'    <div class="figures">\n{figures}\n    </div>\n{table}'


def _location_html(location) -> str:
    """File name and line, with the full path available on hover.

    A repository-relative Salesforce path is long enough to dominate a table
    cell, and the leading force-app/main/default is the same on every row.
    """
    name = location.file.rsplit("/", 1)[-1]
    return (
        f'<code title="{escape(location.file)}">{escape(name)}:{location.line}</code>'
    )


def _findings(report: ReleaseReport) -> tuple[str, str]:
    findings = report.impact.findings
    if not findings:
        return "Findings", "    <p>No findings.</p>"

    rows = []
    for finding in findings:
        evidence = "<br>".join(_location_html(e) for e in finding.evidence[:3])
        rows.append(
            f"""        <tr>
          <td><span class="sev sev-{finding.severity.value}">{finding.severity.value}</span></td>
          <td><strong>{escape(finding.title)}</strong><br>
              <span class="muted">{escape(finding.detail)}</span></td>
          <td><code>{escape(finding.component_id)}</code></td>
          <td class="evidence">{evidence or "&mdash;"}</td>
        </tr>"""
        )

    return "Findings", f"""    <table class="findings">
      <colgroup><col class="c-sev"><col><col class="c-component"><col class="c-evidence"></colgroup>
      <thead><tr><th>Severity</th><th>Finding</th><th>Component</th><th>Evidence</th></tr></thead>
      <tbody>
{chr(10).join(rows)}
      </tbody>
    </table>"""


def _blast_radius(report: ReleaseReport) -> tuple[str, str]:
    radius = report.impact.radius
    if not radius.affected:
        return "Blast radius", "    <p>No downstream component is affected.</p>"

    diagram = _schematic(report)
    rows = []
    for depth, members in radius.by_depth().items():
        for component_id in members:
            path = radius.affected[component_id]
            rows.append(
                f"""        <tr>
          <td class="depth">{depth}</td>
          <td><code>{escape(component_id)}</code></td>
          <td>{_path_html(path)}</td>
        </tr>"""
            )

    return "Blast radius", f"""{diagram}
    <table class="radius">
      <colgroup><col class="c-depth"><col class="c-component"><col></colgroup>
      <caption>Every affected component, with the path that reaches it</caption>
      <thead><tr><th>Hops</th><th>Component</th><th>Why it is affected</th></tr></thead>
      <tbody>
{chr(10).join(rows)}
      </tbody>
    </table>"""


def _path_html(path: ImpactPath) -> str:
    steps = []
    # Walked in reverse so the chain starts at the component this row names
    # and ends at the origin, rather than the other way round.
    for edge in reversed(path.edges):
        member = f".{edge.members[0]}" if edge.members else ""
        relation = edge.relation_type.value.lower().replace("_", " ")
        where = (
            f'<span class="where">{_location_html(edge.evidence[0])}</span>'
            if edge.evidence
            else ""
        )
        steps.append(
            f'<li>{escape(relation)}<code>{escape(member)}</code> '
            f'&rarr; <code>{escape(edge.target)}</code> {where}</li>'
        )
    return f'<ol class="path">{"".join(steps)}</ol>'


def _unresolved(report: ReleaseReport) -> tuple[str, str] | None:
    unresolved = report.impact.radius.unresolved
    if not unresolved:
        return None
    items = "".join(
        f"<li><code>{escape(c)}</code></li>" for c in sorted(unresolved)
    )
    return "Unresolved", f"""    <p>These components are reached only through a reference
    the analysis could not resolve statically &mdash; a class name built at runtime, or a
    query assembled from a string. They may or may not really be affected, and this report
    does not claim either way.</p>
    <ul class="plain unresolved">{items}</ul>"""


def _tests(report: ReleaseReport) -> tuple[str, str]:
    tests = report.impact.related_tests
    if not tests:
        return "Tests", """    <p>No existing test class references the affected code.
    That is a coverage gap. It is not evidence that no test is needed.</p>"""
    items = "".join(f"<li><code>{escape(t)}</code></li>" for t in tests)
    return "Tests", f"""    <p>Existing test classes that reference affected code.
    <strong>This report does not run them</strong>, and their presence is not evidence
    that they cover this change.</p>
    <ul class="plain">{items}</ul>"""


def _explanation(report: ReleaseReport) -> tuple[str, str] | None:
    result = report.explanation
    if result is None:
        return None

    if not result.available:
        return "AI explanation", f"""    <p class="muted">Not generated:
    {escape(result.error or result.status)}. Everything above is produced without a
    model and is unaffected.</p>"""

    validation = result.validation
    provider = result.provider
    body = [
        f"""    <p class="verification">
      <strong>{validation.accepted_claims} of {validation.total_claims}</strong> claims
      verified against the evidence supplied to the model
      &middot; unsupported rate {validation.unsupported_claim_rate:.0%}
      &middot; {escape(provider.model if provider else "unknown model")}
      &middot; {escape(result.fingerprint_line())}
    </p>
    <p class="model-text">{escape(result.explanation.summary)}</p>"""
    ]

    if result.explanation.risk_factors:
        rows = "".join(
            f"""        <tr>
          <td><span class="sev sev-{f.severity}">{f.severity}</span></td>
          <td><strong>{escape(f.title)}</strong><br>
              <span class="muted">{escape(f.explanation)}</span></td>
          <td class="evidence">{escape(", ".join(f.evidence_ids))}</td>
        </tr>"""
            for f in result.explanation.risk_factors
        )
        body.append(f"""    <table>
      <caption>Risk factors, each citing the evidence it rests on</caption>
      <thead><tr><th>Severity</th><th>Factor</th><th>Cites</th></tr></thead>
      <tbody>{rows}</tbody>
    </table>""")

    if result.explanation.recommended_tests:
        items = "".join(
            f"<li><strong>{escape(t.title)}</strong> on <code>"
            f"{escape(t.target_component_id)}</code><br>"
            f'<span class="muted">{escape(t.rationale)}</span></li>'
            for t in result.explanation.recommended_tests
        )
        body.append(f"""    <h3>Suggested tests</h3>
    <p class="aside">Written by a model as suggestions. None of these has been
    written into the repository, and none has been executed.</p>
    <ul class="plain">{items}</ul>""")

    if validation.rejected:
        items = "".join(
            f"<li><strong>{escape(c.label)}</strong> &mdash; {escape(c.reason)}</li>"
            for c in validation.rejected
        )
        body.append(f"""    <h3>Removed claims</h3>
    <p class="aside">The model made these statements and they were dropped before
    reaching this page, because they cited evidence or components that were never
    supplied to it.</p>
    <ul class="plain rejected">{items}</ul>""")

    if validation.unverified_mentions:
        mentions = ", ".join(
            f"<code>{escape(m)}</code>" for m in validation.unverified_mentions
        )
        body.append(f"""    <p class="aside">The summary mentions {mentions}, which does
    not appear anywhere in the analysis. Treat it as unverified.</p>""")

    return "AI explanation", "\n".join(body)


def _limitations(report: ReleaseReport) -> tuple[str, str] | None:
    notes = report.impact.limitations
    if not notes:
        return None
    items = "".join(f"<li>{escape(note)}</li>" for note in notes)
    return "Limitations", f'    <ul class="plain limitations">{items}</ul>'


# --------------------------------------------------------------------------
# Schematic
# --------------------------------------------------------------------------


def _schematic(report: ReleaseReport) -> str:
    """A layered diagram: origins on the left, distance increasing rightward.

    Arrowheads point from a component to what it depends on, which is the
    direction the reference is written in the source. Impact travels the
    opposite way, and the caption says so rather than leaving a reader to
    infer it from the geometry.
    """
    radius = report.impact.radius
    columns: dict[int, list[str]] = {0: list(radius.origins)}
    for depth, members in radius.by_depth().items():
        columns[depth] = members

    if not columns or all(not members for members in columns.values()):
        return ""

    positions: dict[str, tuple[int, int]] = {}
    tallest = max(len(members) for members in columns.values())
    height = _MARGIN * 2 + tallest * (_BOX_HEIGHT + _ROW_GAP) + 26
    width = _MARGIN * 2 + len(columns) * _BOX_WIDTH + (len(columns) - 1) * _COLUMN_GAP

    boxes: list[str] = []
    for depth in sorted(columns):
        members = columns[depth]
        x = _MARGIN + depth * (_BOX_WIDTH + _COLUMN_GAP)
        offset = (tallest - len(members)) * (_BOX_HEIGHT + _ROW_GAP) / 2
        for index, component_id in enumerate(members):
            y = int(_MARGIN + 22 + offset + index * (_BOX_HEIGHT + _ROW_GAP))
            positions[component_id] = (x, y)
            kind = "origin" if depth == 0 else "affected"
            label = component_id.partition(":")[2] or component_id
            type_label = component_id.partition(":")[0]
            boxes.append(
                f'<g class="node node-{kind}">'
                f'<rect x="{x}" y="{y}" width="{_BOX_WIDTH}" height="{_BOX_HEIGHT}"/>'
                f'<text x="{x + 9}" y="{y + 13}" class="node-type">{escape(type_label)}</text>'
                f'<text x="{x + 9}" y="{y + 25}" class="node-name">{escape(label)}</text>'
                f"</g>"
            )

        boxes.append(
            f'<text x="{x}" y="{_MARGIN + 10}" class="column-label">'
            f'{"origin" if depth == 0 else f"{depth} hop" + ("s" if depth != 1 else "")}'
            f"</text>"
        )

    connectors: list[str] = []
    drawn: set[tuple[str, str]] = set()
    for path in radius.affected.values():
        for edge in path.edges:
            key = (edge.source, edge.target)
            if key in drawn:
                continue
            if edge.source not in positions or edge.target not in positions:
                continue
            drawn.add(key)
            connectors.append(_connector(positions[edge.source], positions[edge.target]))

    return f"""    <figure class="schematic">
      <svg viewBox="0 0 {width} {height}" role="img"
           aria-label="Dependency schematic: origins on the left, affected components to the right">
        <defs>
          <marker id="arrow" viewBox="0 0 8 8" refX="7" refY="4"
                  markerWidth="7" markerHeight="7" orient="auto-start-reverse">
            <path d="M 0 1 L 7 4 L 0 7 z"/>
          </marker>
        </defs>
        {"".join(connectors)}
        {"".join(boxes)}
      </svg>
      <figcaption>Arrows point from a component to what it depends on, the direction the
      reference is written in the source. Impact travels the other way: a change at an
      origin reaches everything pointing at it.</figcaption>
    </figure>"""


def _connector(source: tuple[int, int], target: tuple[int, int]) -> str:
    """A right-angle path from the source box to the box it depends on."""
    sx, sy = source
    tx, ty = target
    start_x = sx
    start_y = sy + _BOX_HEIGHT // 2
    end_x = tx + _BOX_WIDTH
    end_y = ty + _BOX_HEIGHT // 2
    mid = (start_x + end_x) // 2
    return (
        f'<path class="edge" marker-end="url(#arrow)" '
        f'd="M {start_x} {start_y} H {mid} V {end_y} H {end_x}"/>'
    )


# --------------------------------------------------------------------------
# Styles
# --------------------------------------------------------------------------

_CSS = """
:root {
  --ink: #16150f;
  --ink-soft: #55524a;
  --ink-faint: #8a867c;
  --paper: #faf8f3;
  --paper-sunk: #f2efe7;
  --rule: #d8d3c6;
  --rule-strong: #16150f;
  --signal-high: #a8200d;
  --signal-medium: #8a5a00;
  --signal-unresolved: #4a4486;
  --serif: Georgia, "Iowan Old Style", "Palatino Linotype", "Times New Roman", serif;
  --mono: "SFMono-Regular", Menlo, Consolas, "Liberation Mono", monospace;
}
@media (prefers-color-scheme: dark) {
  :root {
    --ink: #ece7dc;
    --ink-soft: #a9a496;
    --ink-faint: #76726a;
    --paper: #14140f;
    --paper-sunk: #1d1c17;
    --rule: #34322b;
    --rule-strong: #ece7dc;
    --signal-high: #ef6a53;
    --signal-medium: #d49a2e;
    --signal-unresolved: #9a93e0;
  }
}
* { box-sizing: border-box; }
body {
  margin: 0;
  background: var(--paper);
  color: var(--ink);
  font-family: var(--serif);
  font-size: 17px;
  line-height: 1.55;
  -webkit-font-smoothing: antialiased;
}
main { max-width: 60rem; margin: 0 auto; padding: 4rem 16px 6rem; }

.masthead { border-bottom: 3px solid var(--rule-strong); padding-bottom: 1.6rem; }
.kicker {
  font-family: var(--mono);
  font-size: 0.7rem;
  letter-spacing: 0.14em;
  text-transform: uppercase;
  color: var(--ink-faint);
  margin: 0 0 1.1rem;
}
h1 {
  font-size: clamp(2.1rem, 6vw, 3.1rem); line-height: 1.08;
  margin: 0 0 0.9rem; font-weight: 700;
}
.standfirst { font-size: 1.22rem; color: var(--ink-soft); margin: 0 0 1.6rem; max-width: 46rem; }

.colophon { display: flex; flex-wrap: wrap; gap: 0 2.4rem; margin: 0; }
.colophon div { margin: 0; }
.colophon dt {
  font-family: var(--mono); font-size: 0.64rem; letter-spacing: 0.12em;
  text-transform: uppercase; color: var(--ink-faint);
}
.colophon dd { margin: 0.1rem 0 0; font-family: var(--mono); font-size: 0.82rem; }

section { margin-top: 3.4rem; }
h2 {
  font-size: 1.42rem; font-weight: 700; margin: 0 0 1.2rem;
  padding-bottom: 0.5rem; border-bottom: 1px solid var(--rule);
  display: flex; align-items: baseline; gap: 0.85rem;
}
h2 .num {
  font-family: var(--mono); font-size: 0.74rem; color: var(--ink-faint);
  letter-spacing: 0.1em;
}
h3 { font-size: 1.05rem; margin: 2rem 0 0.6rem; }
p { max-width: 46rem; }

.figures {
  display: grid; grid-template-columns: repeat(3, 1fr);
  gap: 1px; background: var(--rule); border: 1px solid var(--rule); margin-bottom: 2rem;
}
.figure { background: var(--paper); padding: 0.85rem 0.9rem; }
.figure .value {
  display: block; font-size: 1.9rem; line-height: 1;
  font-variant-numeric: tabular-nums;
}
.figure .label {
  display: block; font-family: var(--mono); font-size: 0.64rem; letter-spacing: 0.1em;
  text-transform: uppercase; margin-top: 0.45rem;
}
.figure .note { display: block; font-size: 0.78rem; color: var(--ink-faint); margin-top: 0.2rem; }

table { width: 100%; border-collapse: collapse; margin: 1.2rem 0; font-size: 0.93rem; }
table.findings { table-layout: fixed; }
table.findings col.c-sev { width: 5.5rem; }
table.findings col.c-component { width: 11rem; }
table.findings col.c-evidence { width: 10rem; }
table.radius { table-layout: fixed; }
table.radius col.c-depth { width: 3.5rem; }
table.radius col.c-component { width: 14rem; }
caption {
  caption-side: top; text-align: left; font-family: var(--mono); font-size: 0.66rem;
  letter-spacing: 0.1em; text-transform: uppercase; color: var(--ink-faint);
  padding-bottom: 0.5rem;
}
th {
  text-align: left; font-family: var(--mono); font-size: 0.64rem; letter-spacing: 0.1em;
  text-transform: uppercase; color: var(--ink-faint); font-weight: 400;
  border-bottom: 1px solid var(--rule-strong); padding: 0 0.7rem 0.45rem 0;
}
td { border-bottom: 1px solid var(--rule); padding: 0.65rem 0.7rem 0.65rem 0; vertical-align: top; }
td:last-child, th:last-child { padding-right: 0; }
tr:last-child td { border-bottom: none; }
td.depth { font-family: var(--mono); font-variant-numeric: tabular-nums; color: var(--ink-faint); }
td.evidence { font-size: 0.78rem; color: var(--ink-soft); }

code { font-family: var(--mono); font-size: 0.84em; word-break: break-word; }
.muted { color: var(--ink-soft); }
.aside {
  font-size: 0.88rem; color: var(--ink-soft);
  border-left: 2px solid var(--rule); padding-left: 0.9rem;
}

.sev {
  font-family: var(--mono); font-size: 0.62rem; letter-spacing: 0.1em; text-transform: uppercase;
  border: 1px solid currentColor; padding: 0.1rem 0.35rem; white-space: nowrap;
}
.sev-high { color: var(--signal-high); }
.sev-medium { color: var(--signal-medium); }
.sev-low, .sev-info { color: var(--ink-faint); }

ul.plain, ol.path { margin: 0.6rem 0; padding-left: 1.1rem; }
ul.plain { list-style: none; padding-left: 0; }
ul.plain li { padding: 0.4rem 0; border-bottom: 1px solid var(--rule); }
ul.plain li:last-child { border-bottom: none; }
ul.unresolved li, ul.unresolved code { color: var(--signal-unresolved); }
ul.rejected li { color: var(--signal-high); }
ul.limitations li { font-size: 0.9rem; color: var(--ink-soft); }

ol.path { font-size: 0.84rem; color: var(--ink-soft); margin: 0; }
ol.path li { padding: 0.12rem 0; }
.where { font-family: var(--mono); font-size: 0.74rem; color: var(--ink-faint); }

.verification {
  font-family: var(--mono); font-size: 0.74rem; letter-spacing: 0.02em;
  background: var(--paper-sunk); border: 1px solid var(--rule);
  padding: 0.6rem 0.75rem; max-width: none;
}
.model-text { font-size: 1.05rem; }

.schematic { margin: 0 0 2rem; }
.schematic svg { width: 100%; height: auto; }
.schematic rect { fill: var(--paper); stroke: var(--rule-strong); stroke-width: 1; }
.node-origin rect { fill: var(--paper-sunk); stroke-width: 2.5; }
.schematic text { font-family: var(--mono); fill: var(--ink); }
.node-type {
  font-size: 8px; fill: var(--ink-faint);
  letter-spacing: 0.08em; text-transform: uppercase;
}
.node-name { font-size: 11px; }
.column-label {
  font-size: 8px; fill: var(--ink-faint); letter-spacing: 0.12em; text-transform: uppercase;
}
.edge { fill: none; stroke: var(--ink-faint); stroke-width: 1; }
#arrow path { fill: var(--ink-faint); }
figcaption { font-size: 0.82rem; color: var(--ink-faint); margin-top: 0.7rem; max-width: 42rem; }

footer { margin-top: 4rem; padding-top: 1.2rem; border-top: 3px solid var(--rule-strong); }
footer p { font-size: 0.86rem; color: var(--ink-soft); }

@media (max-width: 40rem) {
  .figures { grid-template-columns: repeat(2, 1fr); }
  body { font-size: 16px; }
  main { padding-top: 2.4rem; }
  table { font-size: 0.86rem; }
  td, th { padding-right: 0.45rem; }
}
"""
