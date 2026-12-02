"""Recognising a Salesforce DX project and locating its source directories."""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path

PROJECT_FILE = "sfdx-project.json"

#: Used when sfdx-project.json is absent or lists nothing usable.
FALLBACK_PACKAGE_DIRECTORIES = ("force-app",)


class NotASalesforceProject(Exception):
    """Raised when a directory cannot be treated as a Salesforce DX project."""


@dataclass(frozen=True, slots=True)
class ProjectLayout:
    """Where a project's source lives.

    ``package_directories`` are repository-relative and in the order declared,
    with the default package first when one is marked.
    """

    root: Path
    package_directories: tuple[str, ...]
    source_api_version: str | None
    namespace: str | None
    has_project_file: bool


def discover(root: Path) -> ProjectLayout:
    """Inspect ``root`` and describe its layout.

    A valid ``sfdx-project.json`` is the strong signal. Without one, a
    ``force-app/main/default`` directory is accepted as a conventional layout,
    because developers do hand this tool a bare source folder. Anything else is
    rejected rather than scanned speculatively.
    """
    root = root.resolve()
    if not root.is_dir():
        raise NotASalesforceProject(f"{root} is not a directory")

    project_file = root / PROJECT_FILE
    if project_file.is_file():
        return _from_project_file(root, project_file)

    if (root / "force-app" / "main" / "default").is_dir():
        return ProjectLayout(
            root=root,
            package_directories=FALLBACK_PACKAGE_DIRECTORIES,
            source_api_version=None,
            namespace=None,
            has_project_file=False,
        )

    raise NotASalesforceProject(
        f"No {PROJECT_FILE} and no force-app/main/default directory under {root}"
    )


def _from_project_file(root: Path, project_file: Path) -> ProjectLayout:
    try:
        raw = json.loads(project_file.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise NotASalesforceProject(f"{PROJECT_FILE} could not be read: {exc}") from exc

    if not isinstance(raw, dict):
        raise NotASalesforceProject(f"{PROJECT_FILE} does not contain a JSON object")

    entries = raw.get("packageDirectories")
    directories: list[str] = []
    default_first: list[str] = []

    if isinstance(entries, list):
        for entry in entries:
            if not isinstance(entry, dict):
                continue
            path = entry.get("path")
            if not isinstance(path, str) or not path.strip():
                continue
            cleaned = path.strip().replace("\\", "/").strip("/")
            if not cleaned or not (root / cleaned).is_dir():
                continue
            if entry.get("default") is True:
                default_first.append(cleaned)
            else:
                directories.append(cleaned)

    ordered = tuple(dict.fromkeys(default_first + directories))
    if not ordered:
        # The file exists but names nothing that is on disk. Fall back to the
        # convention rather than reporting an empty project.
        ordered = tuple(d for d in FALLBACK_PACKAGE_DIRECTORIES if (root / d).is_dir())

    api_version = raw.get("sourceApiVersion")
    namespace = raw.get("namespace")

    return ProjectLayout(
        root=root,
        package_directories=ordered,
        source_api_version=api_version if isinstance(api_version, str) else None,
        namespace=namespace if isinstance(namespace, str) and namespace else None,
        has_project_file=True,
    )
