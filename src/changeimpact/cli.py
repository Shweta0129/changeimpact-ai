"""Command line entry point.

The CLI is the primary interface while the engine is being built. The web
console and the pull-request bot both call the same functions underneath, so
anything reachable here is reachable there.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

import typer

from changeimpact.ingest.inventory import scan
from changeimpact.ingest.project import NotASalesforceProject
from changeimpact.ingest.safety import SafetyLimits
from changeimpact.parsers import PARSER_VERSION, parse_inventory, unsupported_types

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
