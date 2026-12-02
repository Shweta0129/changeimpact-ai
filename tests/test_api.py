"""The HTTP interface, and the boundary that keeps it from reading the disk.

The containment tests matter more than the happy path. An endpoint that takes
a filesystem path from a request body is a directory traversal hole unless
something stops it, and "nobody will expose this" is not something.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from changeimpact.api.app import create_app

REPO_ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture
def client(monkeypatch):
    monkeypatch.setenv("CHANGEIMPACT_API_ROOT", str(REPO_ROOT.parent))
    return TestClient(create_app())


@pytest.fixture
def closed_client(monkeypatch):
    monkeypatch.delenv("CHANGEIMPACT_API_ROOT", raising=False)
    return TestClient(create_app())


# --------------------------------------------------------------------------
# The default is to refuse
# --------------------------------------------------------------------------


def test_health_works_without_a_root(closed_client) -> None:
    payload = closed_client.get("/health").json()
    assert payload["status"] == "ok"
    assert payload["analysis_enabled"] is False


def test_analysis_is_refused_when_no_root_is_configured(closed_client) -> None:
    response = closed_client.post("/api/v1/scans", json={"path": "anything"})
    assert response.status_code == 403
    assert "CHANGEIMPACT_API_ROOT" in response.json()["detail"]


def test_paths_outside_the_root_are_refused(client, tmp_path: Path) -> None:
    outside = tmp_path / "elsewhere"
    outside.mkdir()
    response = client.post("/api/v1/scans", json={"path": str(outside)})
    assert response.status_code == 403
    assert "outside the configured API root" in response.json()["detail"]


def test_traversal_is_refused(client) -> None:
    response = client.post("/api/v1/scans", json={"path": "../../../../etc"})
    assert response.status_code in (403, 404)


def test_a_missing_directory_is_a_404(client) -> None:
    response = client.post("/api/v1/scans", json={"path": "changeimpact-ai/nope"})
    assert response.status_code == 404


# --------------------------------------------------------------------------
# Analysis
# --------------------------------------------------------------------------


def test_scan_returns_an_inventory(client) -> None:
    response = client.post(
        "/api/v1/scans", json={"path": "changeimpact-ai/fixtures/salesforce-demo"}
    )
    assert response.status_code == 200
    payload = response.json()
    assert payload["counts"]["ApexClass"] == 6


def test_scanning_something_that_is_not_a_project_is_a_400(client) -> None:
    response = client.post("/api/v1/scans", json={"path": "changeimpact-ai/docs"})
    assert response.status_code == 400
    # Assert on the message, not on words that happen to appear in the path.
    assert "sfdx-project.json" in response.json()["detail"]


def test_analysis_produces_a_stored_report(client, oracle: dict) -> None:
    response = client.post(
        "/api/v1/analyses",
        json={
            "repository": "changeimpact-ai",
            "base": oracle["base_ref"],
            "head": oracle["head_ref"],
            "subpath": "fixtures/salesforce-demo",
        },
    )
    assert response.status_code == 201
    payload = response.json()
    assert payload["origins"] == [
        "ApexClass:OrderService",
        "CustomField:Order__c.Legacy_Code__c",
    ]

    report_id = payload["id"]
    assert client.get(f"/api/v1/reports/{report_id}").status_code == 200

    html = client.get(f"/api/v1/reports/{report_id}.html")
    assert html.status_code == 200
    assert html.text.startswith("<!doctype html>")

    markdown = client.get(f"/api/v1/reports/{report_id}.md")
    assert markdown.status_code == 200
    assert "ChangeImpact" in markdown.text


def test_an_unknown_git_ref_is_a_400(client) -> None:
    response = client.post(
        "/api/v1/analyses",
        json={
            "repository": "changeimpact-ai",
            "base": "no-such-ref",
            "head": "main",
            "subpath": "fixtures/salesforce-demo",
        },
    )
    assert response.status_code == 400


def test_an_unknown_report_is_a_404(client) -> None:
    assert client.get("/api/v1/reports/deadbeef").status_code == 404
    assert client.get("/api/v1/reports/deadbeef.html").status_code == 404


def test_depth_is_bounded(client, oracle: dict) -> None:
    response = client.post(
        "/api/v1/analyses",
        json={
            "repository": "changeimpact-ai",
            "base": oracle["base_ref"],
            "head": oracle["head_ref"],
            "depth": 999,
        },
    )
    assert response.status_code == 422
