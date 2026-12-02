"""A local HTTP interface to the analysis.

Deliberately small. ADR 0002 records that the published demo is a static page
fed by CI plus a pull-request bot, not a hosted service, so this exists for
local use and for anyone who would rather drive the engine over HTTP than
through the CLI. It is not what the portfolio depends on.

Security note. Every analysis endpoint takes a repository path, which would be
a directory traversal hole if the service were exposed. Paths are resolved and
required to sit inside a root the operator configures through
``CHANGEIMPACT_API_ROOT``. With no root configured, those endpoints refuse
every request rather than defaulting to the whole filesystem.
"""

from __future__ import annotations

import os
import tempfile
from collections import OrderedDict
from pathlib import Path
from uuid import uuid4

from fastapi import FastAPI, HTTPException, Response
from pydantic import BaseModel, Field

from changeimpact.ai.explain import explain
from changeimpact.graph.traversal import DEFAULT_MAX_DEPTH
from changeimpact.impact.engine import analyse_change, analyse_snapshot
from changeimpact.impact.snapshots import GitUnavailable, changed_files, export_ref
from changeimpact.ingest.inventory import scan
from changeimpact.ingest.project import NotASalesforceProject
from changeimpact.parsers.models import PARSER_VERSION
from changeimpact.report import build_release_report, render_html, render_markdown
from changeimpact.report.model import REPORT_VERSION

#: Reports are kept in memory so a client can fetch one it has just created.
#: Not durable, and cleared on restart; persistence is a later phase.
MAX_STORED_REPORTS = 50

_reports: OrderedDict[str, dict] = OrderedDict()
_rendered: OrderedDict[str, tuple[str, str]] = OrderedDict()


class AnalyseRequest(BaseModel):
    repository: str = Field(description="Path to a git repository, inside the API root.")
    base: str = Field(description="Base git ref.")
    head: str = Field(description="Head git ref.")
    subpath: str | None = Field(
        default=None, description="Project directory within the repository."
    )
    depth: int = Field(default=DEFAULT_MAX_DEPTH, ge=1, le=20)
    ai: bool = Field(
        default=False, description="Add an AI explanation if a provider is configured."
    )


class ScanRequest(BaseModel):
    path: str = Field(description="Path to a Salesforce DX project, inside the API root.")


def api_root() -> Path | None:
    """The directory analyses are confined to, if one is configured."""
    raw = (os.environ.get("CHANGEIMPACT_API_ROOT") or "").strip()
    if not raw:
        return None
    return Path(raw).resolve()


def resolve_within_root(candidate: str) -> Path:
    """Resolve a client-supplied path, refusing anything outside the root."""
    root = api_root()
    if root is None:
        raise HTTPException(
            status_code=403,
            detail=(
                "This server has no CHANGEIMPACT_API_ROOT configured, so it will not "
                "read any path. Set it to the directory holding the repositories you "
                "want analysed."
            ),
        )

    try:
        supplied = Path(candidate)
        resolved = (
            supplied.resolve() if supplied.is_absolute() else (root / supplied).resolve()
        )
    except OSError as exc:
        raise HTTPException(status_code=400, detail=f"Unusable path: {exc}") from exc

    if resolved != root and root not in resolved.parents:
        raise HTTPException(
            status_code=403, detail="Path resolves outside the configured API root."
        )
    if not resolved.is_dir():
        raise HTTPException(status_code=404, detail="No such directory.")
    return resolved


def create_app() -> FastAPI:
    app = FastAPI(
        title="ChangeImpact",
        version=REPORT_VERSION,
        description=(
            "Repository-native change impact analysis for Salesforce. "
            "Read-only: this service never writes to a repository and never deploys."
        ),
    )

    @app.get("/health")
    def health() -> dict:
        root = api_root()
        return {
            "status": "ok",
            "parser_version": PARSER_VERSION,
            "report_version": REPORT_VERSION,
            "analysis_enabled": root is not None,
            "stored_reports": len(_reports),
        }

    @app.post("/api/v1/scans")
    def create_scan(request: ScanRequest) -> dict:
        """Inventory the components in a project."""
        path = resolve_within_root(request.path)
        try:
            return scan(path).to_dict()
        except NotASalesforceProject as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.post("/api/v1/analyses", status_code=201)
    def create_analysis(request: AnalyseRequest) -> dict:
        """Compare two revisions and store the resulting report."""
        repository = resolve_within_root(request.repository)
        report = _run(repository, request)

        report_id = uuid4().hex
        payload = report.to_dict()
        payload["id"] = report_id

        _remember(report_id, payload, report)
        return payload

    # The suffixed routes are declared first on purpose. Routes are matched in
    # declaration order, and a bare {report_id} would otherwise capture
    # "abc.html" as an id and answer 404 for a report that exists.
    @app.get("/api/v1/reports/{report_id}.html")
    def get_report_html(report_id: str) -> Response:
        html, _ = _require_rendered(report_id)
        return Response(content=html, media_type="text/html; charset=utf-8")

    @app.get("/api/v1/reports/{report_id}.md")
    def get_report_markdown(report_id: str) -> Response:
        _, markdown = _require_rendered(report_id)
        return Response(content=markdown, media_type="text/markdown; charset=utf-8")

    @app.get("/api/v1/reports/{report_id}")
    def get_report(report_id: str) -> dict:
        stored = _reports.get(report_id)
        if stored is None:
            raise HTTPException(status_code=404, detail="No such report.")
        return stored

    return app


def _require_rendered(report_id: str) -> tuple[str, str]:
    rendered = _rendered.get(report_id)
    if rendered is None:
        raise HTTPException(status_code=404, detail="No such report.")
    return rendered


def _run(repository: Path, request: AnalyseRequest):
    with tempfile.TemporaryDirectory() as workspace:
        root = Path(workspace)
        try:
            base_export = export_ref(repository, request.base, root / "base", request.subpath)
            head_export = export_ref(repository, request.head, root / "head", request.subpath)
            files = changed_files(repository, request.base, request.head, request.subpath)
        except GitUnavailable as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

        try:
            base = analyse_snapshot(base_export.root, request.base)
            head = analyse_snapshot(head_export.root, request.head)
        except NotASalesforceProject as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

        impact = analyse_change(base, head, max_depth=request.depth, file_changes=files)
        explanation = explain(impact, head, base) if request.ai else None

    return build_release_report(
        impact,
        explanation,
        repository=str(repository),
        project_path=request.subpath,
    )


def _remember(report_id: str, payload: dict, report) -> None:
    _reports[report_id] = payload
    _rendered[report_id] = (render_html(report), render_markdown(report))
    while len(_reports) > MAX_STORED_REPORTS:
        oldest, _ = _reports.popitem(last=False)
        _rendered.pop(oldest, None)


app = create_app()
