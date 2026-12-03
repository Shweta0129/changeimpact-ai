"""The in-memory entry point the browser build calls.

Two things are load-bearing here and have their own tests. The analysis must
run with no git, no disk layout and no compiled dependency, because that is
what lets it execute inside a browser. And paths arriving from a web page are
untrusted, so writing a project out has to refuse to escape its directory.
"""

from __future__ import annotations

import json
import subprocess
import sys
import textwrap
from pathlib import Path

import pytest

from changeimpact.playground import (
    MAX_FILES,
    PlaygroundError,
    analyse_files,
    analyse_single,
    collect_files,
    write_project,
)


@pytest.fixture
def projects(base_project: Path, head_project: Path):
    return collect_files(base_project), collect_files(head_project)


# --------------------------------------------------------------------------
# Running with nothing but the standard library and networkx
# --------------------------------------------------------------------------


def test_the_engine_imports_without_compiled_dependencies() -> None:
    """What makes the browser build possible.

    pydantic, fastapi and typer all ship compiled code or are meaningless in
    a browser. If one creeps back into the analysis import graph the
    playground stops working, and the reason would not be obvious.

    Run in a subprocess on purpose: blocking imports inside this process
    would corrupt the module registry for every test that follows, which is
    exactly what happened when this was first written in-process.
    """
    program = textwrap.dedent(
        """
        import builtins, sys
        blocked = {"pydantic", "pydantic_core", "fastapi", "typer", "click", "starlette"}
        real = builtins.__import__
        def guard(name, *args, **kwargs):
            if name.split(".")[0] in blocked:
                raise ImportError(name + " must not be needed by the analysis path")
            return real(name, *args, **kwargs)
        builtins.__import__ = guard

        import changeimpact.playground
        import changeimpact.impact.engine
        import changeimpact.graph.builder
        import changeimpact.parsers
        import changeimpact.report
        print("ok")
        """
    )
    result = subprocess.run(
        [sys.executable, "-c", program],
        capture_output=True,
        text=True,
        check=False,
        cwd=Path(__file__).resolve().parents[1],
    )
    assert result.returncode == 0, result.stderr
    assert "ok" in result.stdout


# --------------------------------------------------------------------------
# Analysis
# --------------------------------------------------------------------------


def test_analysis_runs_from_memory_alone(projects) -> None:
    base, head = projects
    report = analyse_files(base, head)
    assert report["origins"] == [
        "ApexClass:OrderService",
        "CustomField:Order__c.Legacy_Code__c",
    ]
    assert report["impact"]["by_depth"]["2"] == ["Flow:OrderApproval", "LwcBundle:orderSummary"]


def test_result_is_json_serialisable(projects) -> None:
    """It crosses into JavaScript, so anything exotic would be lost silently."""
    base, head = projects
    assert json.loads(json.dumps(analyse_files(base, head)))["headline"]


def test_result_carries_the_graph_for_drawing(projects) -> None:
    base, head = projects
    graph = analyse_files(base, head)["graph"]
    assert len(graph["nodes"]) >= 13
    assert graph["edges"]
    assert all({"source", "target", "relation", "evidence"} <= set(e) for e in graph["edges"])


def test_identical_projects_report_no_change(projects) -> None:
    base, _ = projects
    report = analyse_files(base, base)
    assert report["totals"]["changed"] == 0
    assert report["totals"]["affected"] == 0


def test_a_body_only_change_does_not_propagate(projects) -> None:
    """The distinction the playground is built to show.

    Editing a message inside a method body is reported, because behaviour
    changed, but it starts no blast radius: the declaration is untouched, so
    no caller has to be updated.
    """
    base, _ = projects
    edited = dict(base)
    path = "force-app/main/default/classes/OrderValidator.cls"
    edited[path] = edited[path].replace(
        "Total amount is required.", "Please enter a total amount."
    )

    report = analyse_files(base, edited)
    assert report["totals"]["changed"] == 1
    assert report["totals"]["affected"] == 0
    assert report["totals"]["origins"] == 0
    assert any(f["category"] == "BEHAVIOUR_CHANGE" for f in report["findings"])


def test_a_signature_change_does_propagate(projects) -> None:
    base, head = projects
    apex_only = dict(base)
    for path, text in head.items():
        if path.endswith(".cls"):
            apex_only[path] = text

    report = analyse_files(base, apex_only)
    assert report["totals"]["high_severity"] == 1
    assert report["totals"]["affected"] == 6


def test_analyse_single_graphs_one_project(projects) -> None:
    base, _ = projects
    report = analyse_single(base)
    assert report["totals"]["changed"] == 0
    assert len(report["graph"]["nodes"]) >= 13


def test_a_syntax_error_does_not_crash_the_analysis(projects) -> None:
    """A visitor will paste broken Apex. That must degrade, not explode."""
    base, _ = projects
    broken = dict(base)
    broken["force-app/main/default/classes/OrderService.cls"] = "public class Oops {"
    report = analyse_files(base, broken)
    assert "headline" in report


# --------------------------------------------------------------------------
# Untrusted input
# --------------------------------------------------------------------------


def test_a_non_project_gets_a_readable_message() -> None:
    with pytest.raises(PlaygroundError, match="sfdx-project.json"):
        analyse_files({"notes.txt": "hello"}, {"notes.txt": "hello"})


def test_paths_cannot_escape_the_project_directory(tmp_path: Path) -> None:
    with pytest.raises(PlaygroundError, match="escapes"):
        write_project({"../outside.cls": "public class Escaped {}"}, tmp_path / "p")
    assert not (tmp_path / "outside.cls").exists()


def test_absolute_paths_cannot_escape_either(tmp_path: Path) -> None:
    with pytest.raises(PlaygroundError, match="escapes"):
        write_project({"/etc/passwd": "x"}, tmp_path / "p")


def test_too_many_files_is_refused(projects) -> None:
    base, _ = projects
    flood = {f"force-app/main/default/classes/C{i}.cls": "" for i in range(MAX_FILES + 1)}
    with pytest.raises(PlaygroundError, match="stops at"):
        analyse_files(base, flood)


def test_an_oversized_project_is_refused(projects) -> None:
    base, _ = projects
    huge = dict(base)
    huge["force-app/main/default/classes/Big.cls"] = "x" * 5_000_000
    with pytest.raises(PlaygroundError, match="stops at"):
        analyse_files(base, huge)


def test_collect_files_skips_binary_and_vcs(tmp_path: Path) -> None:
    (tmp_path / ".git").mkdir()
    (tmp_path / ".git" / "config").write_text("secret", encoding="utf-8")
    (tmp_path / "ok.cls").write_text("public class Ok {}", encoding="utf-8")
    (tmp_path / "blob.bin").write_bytes(b"\xff\xfe\x00")

    files = collect_files(tmp_path)
    assert "ok.cls" in files
    assert ".git/config" not in files
    assert "blob.bin" not in files
