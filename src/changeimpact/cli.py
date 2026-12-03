"""Command line entry point.

The CLI is the primary interface while the engine is being built. The web
console and the pull-request bot both call the same functions underneath, so
anything reachable here is reachable there.
"""

from __future__ import annotations

import json
import sys
import tempfile
from pathlib import Path

import typer

from changeimpact.ai.explain import explain
from changeimpact.evaluation import evaluate_graph, load_oracle, score_scenarios
from changeimpact.graph.traversal import DEFAULT_MAX_DEPTH
from changeimpact.impact.engine import analyse_change, analyse_snapshot
from changeimpact.impact.snapshots import GitUnavailable, changed_files, export_ref
from changeimpact.ingest.inventory import scan
from changeimpact.ingest.project import NotASalesforceProject
from changeimpact.ingest.safety import SafetyLimits
from changeimpact.parsers import PARSER_VERSION, parse_inventory, unsupported_types
from changeimpact.playground import collect_files
from changeimpact.report import build_release_report, render_html, render_markdown

app = typer.Typer(
    add_completion=False,
    help="Repository-native change impact analysis for Salesforce.",
    no_args_is_help=True,
)


@app.callback()
def main() -> None:
    """Repository-native change impact analysis for Salesforce.

    Declared so Typer keeps subcommand dispatch even while only one command
    exists. Without it a lone command is promoted to the root and ``scan``
    stops being a word the user types.
    """


@app.command("scan")
def scan_command(
    path: Path = typer.Argument(..., help="Path to a Salesforce DX project."),
    as_json: bool = typer.Option(False, "--json", help="Emit the full inventory as JSON."),
    output: Path | None = typer.Option(None, "--out", help="Write JSON to this file."),
    show_warnings: bool = typer.Option(
        False, "--warnings", help="List every skipped or unsupported file."
    ),
) -> None:
    """Inventory the Salesforce components in a repository."""
    try:
        inventory = scan(path, SafetyLimits.from_env())
    except NotASalesforceProject as exc:
        typer.secho(f"Not a Salesforce DX project: {exc}", fg=typer.colors.RED, err=True)
        raise typer.Exit(code=2) from exc

    payload = inventory.to_dict()

    if output is not None:
        output.parent.mkdir(parents=True, exist_ok=True)
        output.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
        typer.echo(f"Wrote {output}")

    if as_json:
        json.dump(payload, sys.stdout, indent=2)
        sys.stdout.write("\n")
        return

    _print_summary(inventory, show_warnings=show_warnings)


@app.command("parse")
def parse_command(
    path: Path = typer.Argument(..., help="Path to a Salesforce DX project."),
    component: str | None = typer.Option(
        None, "--component", help="Show only this component id, e.g. ApexClass:OrderService."
    ),
    as_json: bool = typer.Option(False, "--json", help="Emit symbols and references as JSON."),
    output: Path | None = typer.Option(None, "--out", help="Write JSON to this file."),
) -> None:
    """Extract symbols and references from every component."""
    try:
        inventory = scan(path, SafetyLimits.from_env())
    except NotASalesforceProject as exc:
        typer.secho(f"Not a Salesforce DX project: {exc}", fg=typer.colors.RED, err=True)
        raise typer.Exit(code=2) from exc

    results = parse_inventory(inventory, path)
    if component is not None:
        if component not in results:
            typer.secho(
                f"No component {component!r} in this project.",
                fg=typer.colors.RED,
                err=True,
            )
            raise typer.Exit(code=2)
        results = {component: results[component]}

    payload = {
        "parser_version": PARSER_VERSION,
        "unsupported_types": sorted(unsupported_types(inventory)),
        "components": [r.to_dict() for r in results.values()],
    }

    if output is not None:
        output.parent.mkdir(parents=True, exist_ok=True)
        output.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
        typer.echo(f"Wrote {output}")

    if as_json:
        json.dump(payload, sys.stdout, indent=2)
        sys.stdout.write("\n")
        return

    _print_parse_summary(results)


@app.command("graph")
def graph_command(
    path: Path = typer.Argument(..., help="Path to a Salesforce DX project."),
    component: str | None = typer.Option(
        None, "--component", help="Show one component's inbound and outbound edges."
    ),
    as_json: bool = typer.Option(False, "--json", help="Emit the whole graph as JSON."),
    output: Path | None = typer.Option(None, "--out", help="Write JSON to this file."),
) -> None:
    """Build the dependency graph for a repository."""
    snapshot = _analyse(path, "working tree")
    graph = snapshot.graph

    if output is not None or as_json:
        payload = graph.to_dict()
        if output is not None:
            output.parent.mkdir(parents=True, exist_ok=True)
            output.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
            typer.echo(f"Wrote {output}")
        if as_json:
            json.dump(payload, sys.stdout, indent=2)
            sys.stdout.write("\n")
        return

    if component is not None:
        if not graph.has_node(component):
            typer.secho(f"No component {component!r}.", fg=typer.colors.RED, err=True)
            raise typer.Exit(code=2)
        typer.echo(f"{component}\n")
        typer.echo("  depends on")
        for edge in graph.outgoing(component) or []:
            typer.echo(f"    {edge.relation_type.value:28} {edge.target}")
        typer.echo("\n  depended on by")
        for edge in graph.incoming(component) or []:
            typer.echo(f"    {edge.relation_type.value:28} {edge.source}")
        return

    typer.echo(f"{len(graph.nodes)} components, {len(graph.edges)} edges")
    typer.echo(f"{len(graph.unresolved)} reference(s) to types outside this repository\n")
    for relation, count in graph.counts_by_relation().items():
        typer.echo(f"  {relation:28} {count}")

    cycles = graph.cycles()
    if cycles:
        typer.echo(f"\n{len(cycles)} dependency cycle(s), reported as observations:")
        for cycle in cycles:
            typer.echo(f"  {' -> '.join(cycle)}")


@app.command("impact")
def impact_command(
    repo: Path = typer.Argument(..., help="Git repository containing the project."),
    base: str = typer.Option(..., "--base", help="Base git ref."),
    head: str = typer.Option(..., "--head", help="Head git ref."),
    subpath: str | None = typer.Option(
        None, "--subpath", help="Project directory within the repository."
    ),
    depth: int = typer.Option(DEFAULT_MAX_DEPTH, "--depth", help="Maximum traversal depth."),
    ai: bool = typer.Option(
        False,
        "--ai/--no-ai",
        help="Add an AI explanation. Requires CHANGEIMPACT_AI_PROVIDER to be set.",
    ),
    as_json: bool = typer.Option(False, "--json", help="Emit the report as JSON."),
    output: Path | None = typer.Option(None, "--out", help="Write JSON to this file."),
) -> None:
    """Analyse what a change between two revisions can affect."""
    explanation = None
    with tempfile.TemporaryDirectory() as workspace:
        root = Path(workspace)
        try:
            base_snapshot = export_ref(repo, base, root / "base", subpath)
            head_snapshot = export_ref(repo, head, root / "head", subpath)
            files = changed_files(repo, base, head, subpath)
        except GitUnavailable as exc:
            typer.secho(str(exc), fg=typer.colors.RED, err=True)
            raise typer.Exit(code=2) from exc

        analysed_base = analyse_snapshot(base_snapshot.root, base)
        analysed_head = analyse_snapshot(head_snapshot.root, head)
        report = analyse_change(
            analysed_base, analysed_head, max_depth=depth, file_changes=files
        )
        if ai:
            explanation = explain(report, analysed_head, analysed_base)

    payload = report.to_dict()
    if explanation is not None:
        payload["ai"] = explanation.to_dict()
    if output is not None:
        output.parent.mkdir(parents=True, exist_ok=True)
        output.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
        typer.echo(f"Wrote {output}")
    if as_json:
        json.dump(payload, sys.stdout, indent=2)
        sys.stdout.write("\n")
        return

    _print_impact(report)
    if explanation is not None:
        _print_explanation(explanation)


@app.command("report")
def report_command(
    repo: Path = typer.Argument(..., help="Git repository containing the project."),
    base: str = typer.Option(..., "--base", help="Base git ref."),
    head: str = typer.Option(..., "--head", help="Head git ref."),
    subpath: str | None = typer.Option(
        None, "--subpath", help="Project directory within the repository."
    ),
    depth: int = typer.Option(DEFAULT_MAX_DEPTH, "--depth", help="Maximum traversal depth."),
    ai: bool = typer.Option(False, "--ai/--no-ai", help="Add an AI explanation."),
    out_dir: Path = typer.Option(Path("out"), "--out-dir", help="Where to write the files."),
    formats: str = typer.Option(
        "json,md,html", "--formats", help="Comma-separated: json, md, html."
    ),
    title: str = typer.Option("Release impact", "--title", help="Title for the HTML page."),
    repository_url: str | None = typer.Option(
        None, "--repository-url", help="Base URL used to link evidence, e.g. a GitHub repo."
    ),
) -> None:
    """Produce the release report as JSON, Markdown and a standalone page."""
    wanted = {f.strip().lower() for f in formats.split(",") if f.strip()}
    unknown = wanted - {"json", "md", "html"}
    if unknown:
        typer.secho(
            f"Unknown format(s): {', '.join(sorted(unknown))}",
            fg=typer.colors.RED,
            err=True,
        )
        raise typer.Exit(code=2)

    with tempfile.TemporaryDirectory() as workspace:
        root = Path(workspace)
        try:
            base_export = export_ref(repo, base, root / "base", subpath)
            head_export = export_ref(repo, head, root / "head", subpath)
            files = changed_files(repo, base, head, subpath)
        except GitUnavailable as exc:
            typer.secho(str(exc), fg=typer.colors.RED, err=True)
            raise typer.Exit(code=2) from exc

        analysed_base = analyse_snapshot(base_export.root, base)
        analysed_head = analyse_snapshot(head_export.root, head)
        impact = analyse_change(
            analysed_base, analysed_head, max_depth=depth, file_changes=files
        )
        explanation = explain(impact, analysed_head, analysed_base) if ai else None

    release = build_release_report(
        impact, explanation, repository=str(repo), project_path=subpath
    )

    out_dir.mkdir(parents=True, exist_ok=True)
    written: list[Path] = []
    if "json" in wanted:
        target = out_dir / "report.json"
        target.write_text(json.dumps(release.to_dict(), indent=2) + "\n", encoding="utf-8")
        written.append(target)
    if "md" in wanted:
        target = out_dir / "report.md"
        target.write_text(
            render_markdown(release, repository_url=repository_url), encoding="utf-8"
        )
        written.append(target)
    if "html" in wanted:
        target = out_dir / "index.html"
        target.write_text(render_html(release, title=title), encoding="utf-8")
        written.append(target)

    typer.echo(release.headline)
    for path in written:
        typer.echo(f"  wrote {path}")


@app.command("playground-data")
def playground_data_command(
    repo: Path = typer.Argument(..., help="Git repository containing the project."),
    base: str = typer.Option(..., "--base", help="Base git ref."),
    head: str = typer.Option(..., "--head", help="Head git ref."),
    subpath: str | None = typer.Option(
        None, "--subpath", help="Project directory within the repository."
    ),
    out: Path = typer.Option(Path("site/demo.json"), "--out", help="Where to write it."),
) -> None:
    """Export two revisions as the JSON the browser playground loads.

    The playground runs the engine client side, so it needs the project's
    text rather than a rendered result. Exporting it here keeps the demo in
    step with the fixture instead of drifting from a hand-maintained copy.
    """
    with tempfile.TemporaryDirectory() as workspace:
        root = Path(workspace)
        try:
            base_export = export_ref(repo, base, root / "base", subpath)
            head_export = export_ref(repo, head, root / "head", subpath)
        except GitUnavailable as exc:
            typer.secho(str(exc), fg=typer.colors.RED, err=True)
            raise typer.Exit(code=2) from exc

        def project_only(files: dict[str, str]) -> dict[str, str]:
            return {
                path: text
                for path, text in files.items()
                if path == "sfdx-project.json" or path.startswith("force-app/")
            }

        payload = {
            "base_label": base,
            "head_label": head,
            "base": project_only(collect_files(base_export.root)),
            "head": project_only(collect_files(head_export.root)),
        }

    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(payload, indent=1) + "\n", encoding="utf-8")
    typer.echo(
        f"Wrote {out} ({len(payload['base'])} base file(s), "
        f"{len(payload['head'])} head file(s))"
    )


@app.command("evaluate")
def evaluate_command(
    repo: Path = typer.Argument(..., help="Git repository containing the fixture."),
    oracle: Path = typer.Option(..., "--oracle", help="Path to expected_graph.json."),
    subpath: str | None = typer.Option(
        None, "--subpath", help="Project directory within the repository."
    ),
    markdown: bool = typer.Option(False, "--markdown", help="Emit the README table."),
    output: Path | None = typer.Option(None, "--out", help="Write JSON to this file."),
) -> None:
    """Score the engine against hand-written ground truth."""
    truth = load_oracle(oracle)
    with tempfile.TemporaryDirectory() as workspace:
        root = Path(workspace)
        try:
            base = export_ref(repo, truth["base_ref"], root / "base", subpath)
            head = export_ref(repo, truth["head_ref"], root / "head", subpath)
        except GitUnavailable as exc:
            typer.secho(str(exc), fg=typer.colors.RED, err=True)
            raise typer.Exit(code=2) from exc

        base_snapshot = analyse_snapshot(base.root, truth["base_ref"])
        head_snapshot = analyse_snapshot(head.root, truth["head_ref"])

    evaluation = evaluate_graph(base_snapshot.graph, truth)
    evaluation.scenarios = score_scenarios(truth, base_snapshot.graph, head_snapshot.graph)

    if output is not None:
        output.parent.mkdir(parents=True, exist_ok=True)
        output.write_text(json.dumps(evaluation.to_dict(), indent=2) + "\n", encoding="utf-8")
        typer.echo(f"Wrote {output}")

    if markdown:
        typer.echo(evaluation.to_markdown())
    else:
        _print_evaluation(evaluation)

    if not evaluation.is_clean:
        raise typer.Exit(code=1)


def _analyse(path: Path, label: str):
    try:
        return analyse_snapshot(path, label, SafetyLimits.from_env())
    except NotASalesforceProject as exc:
        typer.secho(f"Not a Salesforce DX project: {exc}", fg=typer.colors.RED, err=True)
        raise typer.Exit(code=2) from exc


def _print_impact(report) -> None:
    typer.echo(f"{report.base_label} .. {report.head_label}\n")

    typer.echo("CHANGED")
    for component_id in report.changes.changed_component_ids:
        marker = " (origin)" if component_id in report.changes.origin_ids else ""
        typer.echo(f"  {component_id}{marker}")

    typer.echo("\nFINDINGS")
    if not report.findings:
        typer.echo("  none")
    for finding in report.findings:
        colour = {
            "high": typer.colors.RED,
            "medium": typer.colors.YELLOW,
        }.get(finding.severity.value)
        typer.secho(f"  [{finding.severity.value}] {finding.title}", fg=colour)
        typer.echo(f"      {finding.detail}")
        for location in finding.evidence[:3]:
            typer.echo(f"      evidence: {location}")

    typer.echo("\nAFFECTED")
    for depth, members in report.radius.by_depth().items():
        typer.echo(f"  depth {depth}")
        for component_id in members:
            path = report.radius.affected[component_id]
            typer.echo(f"    {component_id}")
            typer.echo(f"        {path.describe()}")

    if report.radius.unresolved:
        typer.echo("\nUNRESOLVED (reachable only through a runtime-resolved reference)")
        for component_id in sorted(report.radius.unresolved):
            typer.echo(f"  {component_id}")

    typer.echo("\nRELATED TESTS (existing; not executed here)")
    for test in report.related_tests or ["  none"]:
        typer.echo(f"  {test}" if report.related_tests else test)

    typer.echo("\nLIMITATIONS")
    for note in report.limitations:
        typer.echo(f"  - {note}")


def _print_explanation(result) -> None:
    typer.echo("\n" + "=" * 72)
    typer.echo("AI EXPLANATION")

    if not result.available:
        typer.secho(f"  not generated ({result.status})", fg=typer.colors.YELLOW)
        if result.error:
            typer.echo(f"  {result.error}")
        for note in result.notes:
            typer.echo(f"  {note}")
        return

    provider = result.provider
    typer.echo(
        f"  model {provider.model} via {provider.provider} · {result.fingerprint_line()}"
    )

    validation = result.validation
    colour = typer.colors.GREEN if validation.is_clean else typer.colors.YELLOW
    typer.secho(
        f"  {validation.accepted_claims}/{validation.total_claims} claims verified "
        f"against the evidence bundle "
        f"(unsupported rate {validation.unsupported_claim_rate:.0%})",
        fg=colour,
    )

    explanation = result.explanation
    typer.echo(f"\n  {explanation.summary}\n")

    if explanation.risk_factors:
        typer.echo("  RISK FACTORS")
        for factor in explanation.risk_factors:
            typer.echo(f"    [{factor.severity}] {factor.title}")
            typer.echo(f"        {factor.explanation}")
            typer.echo(f"        cites {', '.join(factor.evidence_ids)}")

    if explanation.recommended_tests:
        typer.echo("\n  SUGGESTED TESTS (not written, not executed)")
        for test in explanation.recommended_tests:
            typer.echo(f"    {test.title} -> {test.target_component_id}")
            typer.echo(f"        {test.rationale}")

    if explanation.uncertainties:
        typer.echo("\n  UNCERTAINTIES")
        for item in explanation.uncertainties:
            typer.echo(f"    - {item}")

    if validation.rejected:
        typer.secho("\n  REMOVED CLAIMS", fg=typer.colors.RED)
        for claim in validation.rejected:
            typer.echo(f"    {claim.kind}: {claim.label}")
            typer.echo(f"        {claim.reason}")

    for note in result.notes:
        typer.echo(f"\n  note: {note}")


def _print_evaluation(evaluation) -> None:
    node = evaluation.node_score
    typer.echo(
        f"Nodes      {node.true_positives}/{node.expected} found, "
        f"{node.false_positives} unexpected"
    )
    overall = evaluation.overall
    typer.echo(
        f"Edges      precision {overall.precision:.2f}  recall {overall.recall:.2f}  "
        f"({overall.true_positives} correct, {overall.false_positives} wrong, "
        f"{overall.false_negatives} missed)\n"
    )
    for score in evaluation.by_relation:
        typer.echo(
            f"  {score.label:30} P {score.precision:.2f}  R {score.recall:.2f}  "
            f"({score.expected} expected)"
        )

    if evaluation.false_positive_detail:
        typer.secho("\nFalse positives", fg=typer.colors.RED)
        for key in evaluation.false_positive_detail:
            typer.echo(f"  {key}")
    if evaluation.false_negative_detail:
        typer.secho("\nMissed edges", fg=typer.colors.RED)
        for key in evaluation.false_negative_detail:
            typer.echo(f"  {key}")
    if evaluation.forbidden_violations:
        typer.secho("\nForbidden edges produced", fg=typer.colors.RED)
        for violation in evaluation.forbidden_violations:
            typer.echo(f"  {violation}")

    typer.echo("\nScenarios")
    for scenario in evaluation.scenarios:
        status = "exact" if scenario.exact_match else "MISMATCH"
        typer.echo(f"  {scenario.scenario_id}  {scenario.name}: {status}")
        for label, items in (
            ("missing", scenario.missing),
            ("unexpected", scenario.unexpected),
            ("wrong depth", scenario.wrong_depth),
        ):
            for item in items:
                typer.echo(f"      {label}: {item}")


def _print_parse_summary(results: dict) -> None:
    total_references = 0
    total_warnings = 0

    for component_id in sorted(results):
        result = results[component_id]
        if not result.symbols and not result.references and not result.warnings:
            continue
        typer.echo(component_id)
        for symbol in result.symbols:
            typer.echo(f"    {symbol.kind.value:11} {symbol.signature}")
        for reference in result.references:
            total_references += 1
            marker = "?" if reference.confidence.value != "CONFIRMED_STATIC" else " "
            # Field targets already spell out the member, so only append it
            # for calls, where the target is the receiving type alone.
            member = ""
            if reference.member and not reference.target.endswith(f".{reference.member}"):
                member = f".{reference.member}"
            typer.echo(
                f"  {marker} line {reference.location.line:<4} "
                f"{reference.kind.value:28} {reference.target}{member}"
            )
        for warning in result.warnings:
            total_warnings += 1
            typer.secho(
                f"  ! line {warning.location.line:<4} {warning.detail}", fg=typer.colors.YELLOW
            )
        typer.echo("")

    typer.echo(f"{total_references} reference(s), {total_warnings} warning(s).")
    typer.echo("Lines marked ? are unresolved; the target is computed at runtime.")


def _print_summary(inventory, *, show_warnings: bool) -> None:
    typer.echo(f"Project      {inventory.project_root}")
    typer.echo(f"Packages     {', '.join(inventory.package_directories) or '(none)'}")
    typer.echo(f"Files read   {inventory.files_seen}   skipped {inventory.files_skipped}")
    typer.echo("")

    counts = inventory.counts()
    if not counts:
        typer.secho("No recognised components.", fg=typer.colors.YELLOW)
    else:
        width = max(len(name) for name in counts)
        for name, count in counts.items():
            typer.echo(f"  {name.ljust(width)}  {count}")
    typer.echo("")

    for component in inventory.components:
        marker = " [test]" if component.is_test else ""
        typer.echo(f"  {component.id}{marker}")
        typer.echo(f"      {component.path}")

    if inventory.warnings:
        typer.echo("")
        typer.secho(f"{len(inventory.warnings)} warning(s).", fg=typer.colors.YELLOW)
        if show_warnings:
            for warning in inventory.warnings:
                typer.echo(f"  {warning.code.value}  {warning.path}")
                if warning.detail:
                    typer.echo(f"      {warning.detail}")
        else:
            typer.echo("  Re-run with --warnings to list them.")


if __name__ == "__main__":  # pragma: no cover
    app()
