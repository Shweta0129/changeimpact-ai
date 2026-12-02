"""Core value types shared by every stage of the analysis.

These are deliberately plain and immutable. Everything downstream — the parsers,
the graph, the diff engine, the report — refers to components by the identifiers
minted here, so the identifier scheme is part of the project's contract and
matches the one used by the fixture oracle.
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass, field
from enum import StrEnum
from pathlib import Path, PurePosixPath


class ComponentType(StrEnum):
    """Salesforce component kinds the inventory can recognise.

    Membership here means "the walker can identify it and give it an id", not
    "the parsers understand its contents". Parser support is tracked separately
    so the two can advance independently.
    """

    APEX_CLASS = "ApexClass"
    APEX_TRIGGER = "ApexTrigger"
    LWC_BUNDLE = "LwcBundle"
    AURA_BUNDLE = "AuraBundle"
    FLOW = "Flow"
    CUSTOM_OBJECT = "CustomObject"
    CUSTOM_FIELD = "CustomField"
    PERMISSION_SET = "PermissionSet"
    PROFILE = "Profile"


class WarningCode(StrEnum):
    """Why the scanner declined to handle something.

    Every skipped file produces one of these. Silence would let a repository
    look fully analysed when part of it was never read, which is exactly the
    failure mode this product argues against.
    """

    UNSUPPORTED_METADATA = "UNSUPPORTED_METADATA"
    FILE_TOO_LARGE = "FILE_TOO_LARGE"
    UNREADABLE_FILE = "UNREADABLE_FILE"
    PATH_ESCAPES_ROOT = "PATH_ESCAPES_ROOT"
    SYMLINK_SKIPPED = "SYMLINK_SKIPPED"
    FILE_LIMIT_REACHED = "FILE_LIMIT_REACHED"
    EMPTY_PACKAGE_DIRECTORY = "EMPTY_PACKAGE_DIRECTORY"
    MALFORMED_COMPONENT = "MALFORMED_COMPONENT"


@dataclass(frozen=True, slots=True)
class ScanWarning:
    """One thing the scanner could not do, and where."""

    code: WarningCode
    path: str
    detail: str = ""

    def to_dict(self) -> dict:
        return {"code": self.code.value, "path": self.path, "detail": self.detail}


@dataclass(frozen=True, slots=True)
class Component:
    """A recognised Salesforce component.

    ``path`` is always repository-relative and uses forward slashes, so a scan
    produced on Windows compares equal to one produced in CI.
    """

    type: ComponentType
    name: str
    path: str
    files: tuple[str, ...]
    size_bytes: int
    content_hash: str
    is_test: bool = False

    @property
    def id(self) -> str:
        """Stable identifier, e.g. ``ApexClass:OrderService``.

        Custom fields carry their object: ``CustomField:Order__c.Status__c``.
        """
        return f"{self.type.value}:{self.name}"

    def to_dict(self) -> dict:
        return {
            "id": self.id,
            "type": self.type.value,
            "name": self.name,
            "path": self.path,
            "files": list(self.files),
            "size_bytes": self.size_bytes,
            "content_hash": self.content_hash,
            "is_test": self.is_test,
        }


@dataclass(slots=True)
class Inventory:
    """The result of scanning one repository snapshot."""

    project_root: str
    package_directories: list[str] = field(default_factory=list)
    components: list[Component] = field(default_factory=list)
    warnings: list[ScanWarning] = field(default_factory=list)
    files_seen: int = 0
    files_skipped: int = 0

    def by_type(self, component_type: ComponentType) -> list[Component]:
        return [c for c in self.components if c.type is component_type]

    def get(self, component_id: str) -> Component | None:
        return next((c for c in self.components if c.id == component_id), None)

    @property
    def ids(self) -> set[str]:
        return {c.id for c in self.components}

    def counts(self) -> dict[str, int]:
        counts: dict[str, int] = {}
        for component in self.components:
            counts[component.type.value] = counts.get(component.type.value, 0) + 1
        return dict(sorted(counts.items()))

    def to_dict(self) -> dict:
        return {
            "project_root": self.project_root,
            "package_directories": self.package_directories,
            "counts": self.counts(),
            "files_seen": self.files_seen,
            "files_skipped": self.files_skipped,
            "components": [c.to_dict() for c in self.components],
            "warnings": [w.to_dict() for w in self.warnings],
        }


def relative_posix(path: Path, root: Path) -> str:
    """Repository-relative path with forward slashes, for stable comparisons."""
    return str(PurePosixPath(path.relative_to(root).as_posix()))


def hash_bytes(payload: bytes) -> str:
    return hashlib.sha256(payload).hexdigest()


def combine_hashes(hashes: list[str]) -> str:
    """Fold several file hashes into one bundle hash, order-independently."""
    digest = hashlib.sha256()
    for value in sorted(hashes):
        digest.update(value.encode("ascii"))
    return digest.hexdigest()
