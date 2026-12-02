"""Shared test helpers.

Tests must not depend on which branch happens to be checked out. The fixture
exists at two revisions on purpose, and the demo branch deletes a field, so a
test that scanned the working tree would pass or fail depending on where the
developer left their HEAD.

Everything here materialises a named revision into a temporary directory and
scans that instead.
"""

from __future__ import annotations

import io
import json
import subprocess
import tarfile
from pathlib import Path

import pytest

from changeimpact.impact.snapshots import GitUnavailable, find_ref

REPO_ROOT = Path(__file__).resolve().parents[1]
FIXTURE_SUBPATH = "fixtures/salesforce-demo"


def git(*args: str) -> subprocess.CompletedProcess[bytes]:
    return subprocess.run(["git", *args], cwd=REPO_ROOT, capture_output=True, check=False)


def resolve(ref: str) -> str:
    """A name for ``ref`` this checkout can resolve, trying origin/ as a fallback.

    CI checks out one branch and leaves the rest as remote tracking refs, so
    the tests must look for origin/main when main is not a local branch.
    """
    try:
        return find_ref(REPO_ROOT, ref)
    except GitUnavailable as exc:
        pytest.skip(str(exc))


def export_fixture(ref: str, destination: Path) -> Path:
    """Extract the fixture project as it exists at ``ref`` into ``destination``.

    Uses ``git archive`` so the extracted tree reflects the committed content,
    including files the working tree has since deleted or modified.
    """
    result = git("archive", "--format=tar", f"{resolve(ref)}:{FIXTURE_SUBPATH}")
    if result.returncode != 0:
        pytest.skip(f"git archive failed for {ref}: {result.stderr.decode(errors='replace')}")

    destination.mkdir(parents=True, exist_ok=True)
    with tarfile.open(fileobj=io.BytesIO(result.stdout), mode="r:") as archive:
        archive.extractall(destination, filter="data")
    return destination


@pytest.fixture(scope="session")
def oracle() -> dict:
    path = REPO_ROOT / FIXTURE_SUBPATH / "expected_graph.json"
    return json.loads(path.read_text(encoding="utf-8"))


@pytest.fixture
def base_project(tmp_path: Path, oracle: dict) -> Path:
    """The fixture project at the base revision, which the oracle describes."""
    return export_fixture(oracle["base_ref"], tmp_path / "base")


@pytest.fixture
def head_project(tmp_path: Path, oracle: dict) -> Path:
    """The fixture project at the demo revision."""
    return export_fixture(oracle["head_ref"], tmp_path / "head")
