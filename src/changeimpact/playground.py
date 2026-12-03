"""Running the analysis on files held in memory, with no git and no disk.

This is the entry point the browser build calls. Pyodide can run this package
unchanged because the engine has no compiled dependencies — a consequence of
ADR 0001, which chose a hand-written Apex parser after finding no Python
tree-sitter wheel. That decision was made for reproducibility; running the
whole analyser inside a visitor's browser is what it bought.

Keeping it in the package rather than in page JavaScript matters: the
playground runs the same code as the command line and the pull-request bot,
so a result shown on the website cannot drift from what the engine actually
does.
"""

from __future__ import annotations

import tempfile
from pathlib import Path

from changeimpact.graph.models import DependencyGraph
from changeimpact.graph.traversal import DEFAULT_MAX_DEPTH
from changeimpact.impact.engine import analyse_change, analyse_snapshot
from changeimpact.ingest.project import NotASalesforceProject
from changeimpact.report.model import build_release_report

#: A project of any size is fine locally, but a browser tab is not the place
#: to discover that someone pasted a 50MB org export.
MAX_FILES = 400
MAX_TOTAL_BYTES = 4_000_000


class PlaygroundError(Exception):
    """Something about the supplied files prevents an analysis."""


def write_project(files: dict[str, str], destination: Path) -> Path:
    """Materialise ``{path: content}`` under ``destination``.

    Paths are treated as untrusted input even here: a browser caller could
    send ``../`` and escape the temporary directory.
    """
    destination.mkdir(parents=True, exist_ok=True)
    root = destination.resolve()

    for relative, content in files.items():
        target = (root / relative).resolve()
        if target != root and root not in target.parents:
            raise PlaygroundError(f"Path escapes the project root: {relative}")
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content, encoding="utf-8")

    return root


def collect_files(root: Path, skip: tuple[str, ...] = (".git", "node_modules")) -> dict[str, str]:
    """Read a project from disk into the shape the playground passes around."""
    root = Path(root)
    files: dict[str, str] = {}
    for path in sorted(root.rglob("*")):
        if not path.is_file():
            continue
        relative = path.relative_to(root).as_posix()
        if any(part in skip for part in relative.split("/")):
            continue
        try:
            files[relative] = path.read_text(encoding="utf-8")
        except UnicodeDecodeError:
            continue
    return files


def analyse_files(
    base_files: dict[str, str],
    head_files: dict[str, str],
    *,
    base_label: str = "before",
    head_label: str = "after",
    max_depth: int = DEFAULT_MAX_DEPTH,
) -> dict:
    """Compare two in-memory projects and return a JSON-ready report.

    The browser calls this with whatever is in its editor, so every failure
    has to come back as a readable message rather than a traceback.
    """
    _check_size(base_files, "before")
    _check_size(head_files, "after")

    with tempfile.TemporaryDirectory() as workspace:
        root = Path(workspace)
        base_root = write_project(base_files, root / "base")
        head_root = write_project(head_files, root / "head")

        try:
            base = analyse_snapshot(base_root, base_label)
            head = analyse_snapshot(head_root, head_label)
        except NotASalesforceProject as exc:
            raise PlaygroundError(
                f"{exc}. A project needs an sfdx-project.json, or a "
                "force-app/main/default directory."
            ) from exc

        impact = analyse_change(base, head, max_depth=max_depth)
        report = build_release_report(impact)

        payload = report.to_dict()
        payload["graph"] = _graph_payload(head.graph)
        payload["inventory"] = {
            "counts": head.inventory.counts(),
            "components": [
                {"id": c.id, "type": c.type.value, "name": c.name, "path": c.path}
                for c in head.inventory.components
            ],
            "warnings": [w.to_dict() for w in head.inventory.warnings],
        }
        payload["parse_warnings"] = [
            {"component_id": component_id, **warning.to_dict()}
            for component_id, parsed in sorted(head.parsed.items())
            for warning in parsed.warnings
        ]
        return payload


def analyse_single(
    files: dict[str, str], *, label: str = "project", max_depth: int = DEFAULT_MAX_DEPTH
) -> dict:
    """Inventory and graph one project, with no comparison.

    Used by the playground's first screen, so a visitor sees the dependency
    graph of whatever they pasted before deciding what to change.
    """
    return analyse_files(files, files, base_label=label, head_label=label, max_depth=max_depth)


def _graph_payload(graph: DependencyGraph) -> dict:
    """The graph in a shape a page can draw without re-deriving anything."""
    return {
        "nodes": [
            {
                "id": node,
                **graph.node_attributes(node),
                "fan_in": graph.fan_in(node),
                "fan_out": graph.fan_out(node),
            }
            for node in graph.nodes
        ],
        "edges": [
            {
                "source": edge.source,
                "target": edge.target,
                "relation": edge.relation_type.value,
                "confidence": edge.confidence.value,
                "members": list(edge.members),
                "evidence": [e.to_dict() for e in edge.evidence],
            }
            for edge in graph.edges
        ],
        "counts_by_relation": graph.counts_by_relation(),
        "unresolved_reference_count": len(graph.unresolved),
    }


def _check_size(files: dict[str, str], which: str) -> None:
    if len(files) > MAX_FILES:
        raise PlaygroundError(
            f"The {which} project has {len(files)} files; this playground stops at "
            f"{MAX_FILES}. Run the command line tool for a project this size."
        )
    total = sum(len(content) for content in files.values())
    if total > MAX_TOTAL_BYTES:
        raise PlaygroundError(
            f"The {which} project is {total // 1000}kB; this playground stops at "
            f"{MAX_TOTAL_BYTES // 1000}kB."
        )
