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
