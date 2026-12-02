"""The command line surface.

The CLI is the only interface that exists while the engine is being built, and
the pull-request bot will drive it in CI, so its exit codes and its JSON output
are part of the contract rather than conveniences.
"""

from __future__ import annotations

import json
from pathlib import Path

from typer.testing import CliRunner

from changeimpact.cli import app

runner = CliRunner()


def test_scan_is_a_named_subcommand(base_project: Path) -> None:
    """Guards against Typer promoting a lone command to the root."""
    result = runner.invoke(app, ["scan", str(base_project)])
    assert result.exit_code == 0, result.output
    assert "ApexClass:OrderService" in result.output


def test_summary_reports_counts_and_test_classes(base_project: Path) -> None:
    result = runner.invoke(app, ["scan", str(base_project)])
    assert "ApexClass     6" in result.output
    assert "OrderServiceTest [test]" in result.output


def test_json_output_is_valid_and_complete(base_project: Path, oracle: dict) -> None:
    result = runner.invoke(app, ["scan", str(base_project), "--json"])
    assert result.exit_code == 0, result.output

    payload = json.loads(result.stdout)
    assert {c["id"] for c in payload["components"]} == {n["id"] for n in oracle["nodes"]}
    assert payload["package_directories"] == ["force-app"]
    assert payload["warnings"] == []


def test_out_file_is_written(base_project: Path, tmp_path: Path) -> None:
    target = tmp_path / "reports" / "inventory.json"
    result = runner.invoke(app, ["scan", str(base_project), "--out", str(target)])
    assert result.exit_code == 0, result.output
    assert target.is_file()
    assert json.loads(target.read_text(encoding="utf-8"))["components"]


def test_non_project_directory_exits_with_code_two(tmp_path: Path) -> None:
    (tmp_path / "readme.md").write_text("not salesforce", encoding="utf-8")
    result = runner.invoke(app, ["scan", str(tmp_path)])
    assert result.exit_code == 2
    assert "Not a Salesforce DX project" in result.output


def test_warnings_are_listed_on_request(base_project: Path) -> None:
    stray = base_project / "force-app" / "main" / "default" / "staticresources"
    stray.mkdir(parents=True)
    (stray / "logo.resource-meta.xml").write_text("<x/>", encoding="utf-8")

    quiet = runner.invoke(app, ["scan", str(base_project)])
    assert "Re-run with --warnings" in quiet.output

    loud = runner.invoke(app, ["scan", str(base_project), "--warnings"])
    assert "UNSUPPORTED_METADATA" in loud.output
