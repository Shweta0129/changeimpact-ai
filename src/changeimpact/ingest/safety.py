"""Limits and containment checks applied to every file the scanner touches.

A repository handed to this tool is untrusted input. It may be uploaded by
someone else, it may contain symbolic links pointing outside the project, and
it may contain files large enough to exhaust memory. None of that should be
able to make the scanner read outside its root or hang.

Every rejection is reported as a warning rather than swallowed, so a caller can
always tell the difference between "there was nothing there" and "we refused to
look".
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

from changeimpact.model import ScanWarning, WarningCode, relative_posix

DEFAULT_MAX_FILE_BYTES = 2_000_000
DEFAULT_MAX_FILES = 20_000

#: Directories never worth walking. Skipped before their contents are counted.
IGNORED_DIRECTORY_NAMES = frozenset(
    {
        ".git",
        ".sfdx",
        ".sf",
        ".vscode",
        ".idea",
        "node_modules",
        "__pycache__",
        ".venv",
        "venv",
        "dist",
        "build",
        ".pytest_cache",
    }
)


@dataclass(frozen=True, slots=True)
class SafetyLimits:
    max_file_bytes: int = DEFAULT_MAX_FILE_BYTES
    max_files: int = DEFAULT_MAX_FILES

    @classmethod
    def from_env(cls, env: dict[str, str] | None = None) -> SafetyLimits:
        source = env if env is not None else dict(os.environ)

        def read(key: str, fallback: int) -> int:
            raw = source.get(key)
            if raw is None or not raw.strip():
                return fallback
            try:
                value = int(raw)
            except ValueError:
                return fallback
            return value if value > 0 else fallback

        return cls(
            max_file_bytes=read("CHANGEIMPACT_MAX_FILE_BYTES", DEFAULT_MAX_FILE_BYTES),
            max_files=read("CHANGEIMPACT_MAX_FILES", DEFAULT_MAX_FILES),
        )


class SafetyGate:
    """Decides whether a single path may be read, and records why not."""

    def __init__(self, root: Path, limits: SafetyLimits | None = None) -> None:
        self.root = root.resolve()
        self.limits = limits or SafetyLimits()
        self.warnings: list[ScanWarning] = []
        self.files_accepted = 0
        self.files_skipped = 0
        self._limit_reported = False

    # -- reporting -------------------------------------------------------

    def _reject(self, code: WarningCode, path: Path, detail: str = "") -> None:
        self.files_skipped += 1
        try:
            shown = relative_posix(path, self.root)
        except ValueError:
            shown = str(path)
        self.warnings.append(ScanWarning(code=code, path=shown, detail=detail))

    def warn(self, code: WarningCode, path: Path, detail: str = "") -> None:
        """Record a warning that is not a per-file rejection."""
        try:
            shown = relative_posix(path, self.root)
        except ValueError:
            shown = str(path)
        self.warnings.append(ScanWarning(code=code, path=shown, detail=detail))

    # -- checks ----------------------------------------------------------

    def contains(self, path: Path) -> bool:
        """True when ``path`` resolves to somewhere inside the root.

        Resolving first is what matters: a symbolic link named ``config`` that
        points at ``C:/Users`` looks innocent until it is resolved.
        """
        try:
            resolved = path.resolve()
        except OSError:
            return False
        return resolved == self.root or self.root in resolved.parents

    def allow_directory(self, path: Path) -> bool:
        if path.name in IGNORED_DIRECTORY_NAMES:
            return False
        if path.is_symlink():
            self._reject(WarningCode.SYMLINK_SKIPPED, path, "directory symlink not followed")
            return False
        if not self.contains(path):
            self._reject(WarningCode.PATH_ESCAPES_ROOT, path, "resolves outside the project root")
            return False
        return True

    def allow_file(self, path: Path) -> bool:
        """Gate one file. Increments the accepted or skipped counter either way."""
        if self.files_accepted >= self.limits.max_files:
            # Warn once, then keep counting silently. One warning per remaining
            # file would bury every other finding in the report.
            if self._limit_reported:
                self.files_skipped += 1
            else:
                self._limit_reported = True
                self._reject(
                    WarningCode.FILE_LIMIT_REACHED,
                    path,
                    f"stopped after {self.limits.max_files} files",
                )
            return False

        if path.is_symlink():
            self._reject(WarningCode.SYMLINK_SKIPPED, path, "file symlink not followed")
            return False

        if not self.contains(path):
            self._reject(WarningCode.PATH_ESCAPES_ROOT, path, "resolves outside the project root")
            return False

        try:
            size = path.stat().st_size
        except OSError as exc:
            self._reject(WarningCode.UNREADABLE_FILE, path, str(exc))
            return False

        if size > self.limits.max_file_bytes:
            self._reject(
                WarningCode.FILE_TOO_LARGE,
                path,
                f"{size} bytes exceeds the {self.limits.max_file_bytes} byte limit",
            )
            return False

        self.files_accepted += 1
        return True

    def read_text(self, path: Path) -> str | None:
        """Read a gated file as text, or record why it could not be read.

        Salesforce source is UTF-8. Anything that is not decodable is treated as
        binary and skipped rather than silently mangled.
        """
        try:
            return path.read_text(encoding="utf-8")
        except UnicodeDecodeError:
            self.warn(WarningCode.UNREADABLE_FILE, path, "not valid UTF-8 text")
            return None
        except OSError as exc:
            self.warn(WarningCode.UNREADABLE_FILE, path, str(exc))
            return None

    def read_bytes(self, path: Path) -> bytes | None:
        try:
            return path.read_bytes()
        except OSError as exc:
            self.warn(WarningCode.UNREADABLE_FILE, path, str(exc))
            return None
