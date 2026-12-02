"""Materialising the two revisions an analysis compares.

Git is used to produce snapshots, not to compute the difference. The analysis
compares two directories, so it works equally on two commits, a commit and a
working tree, or two uploaded folders with no version control at all. That
keeps the comparison logic honest: it depends on what the files say, never on
what a diff tool reports about them.
"""

from __future__ import annotations

import io
import subprocess
import tarfile
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path


class GitUnavailable(Exception):
    """Raised when a git operation cannot be completed."""


class ChangeStatus(StrEnum):
    ADDED = "added"
    MODIFIED = "modified"
    DELETED = "deleted"
    RENAMED = "renamed"


@dataclass(frozen=True, slots=True)
class FileChange:
    status: ChangeStatus
    path: str
    old_path: str | None = None

    def to_dict(self) -> dict:
        return {"status": self.status.value, "path": self.path, "old_path": self.old_path}


@dataclass(frozen=True, slots=True)
class Snapshot:
    """A directory holding one revision of a project."""

    root: Path
    label: str

    def to_dict(self) -> dict:
        return {"root": str(self.root), "label": self.label}


def run_git(repo: Path, *args: str) -> str:
    result = subprocess.run(
        ["git", *args],
        cwd=repo,
        capture_output=True,
        text=True,
        check=False,
    )
    if result.returncode != 0:
        raise GitUnavailable(
            f"git {' '.join(args)} failed in {repo}: {result.stderr.strip() or 'no output'}"
        )
    return result.stdout


def find_ref(repo: Path, ref: str) -> str:
    """Return a name for ``ref`` that this checkout can actually resolve.

    A continuous integration checkout usually creates a local branch only for
    the ref it built; every other branch exists, if at all, as a remote
    tracking ref. Analysing two revisions therefore has to accept ``main`` and
    look for ``origin/main`` when no local branch of that name is present.
    """
    for candidate in (ref, f"origin/{ref}", f"refs/remotes/origin/{ref}"):
        result = subprocess.run(
            ["git", "rev-parse", "--verify", "--quiet", f"{candidate}^{{commit}}"],
            cwd=repo,
            capture_output=True,
            text=True,
            check=False,
        )
        if result.returncode == 0:
            return candidate
    raise GitUnavailable(
        f"No such revision {ref!r} in {repo}. Tried {ref}, origin/{ref}. "
        "A CI checkout may need the other branches fetched first."
    )


def resolve_ref(repo: Path, ref: str) -> str:
    """The commit a ref points at, so a report records what was analysed."""
    return run_git(repo, "rev-parse", "--verify", find_ref(repo, ref)).strip()


def export_ref(repo: Path, ref: str, destination: Path, subpath: str | None = None) -> Snapshot:
    """Extract a revision into ``destination``.

    ``subpath`` narrows the export to one directory of the repository, which
    is how a Salesforce project inside a larger monorepo is analysed.
    """
    resolved = find_ref(repo, ref)
    spec = f"{resolved}:{subpath}" if subpath else resolved
    result = subprocess.run(
        ["git", "archive", "--format=tar", spec],
        cwd=repo,
        capture_output=True,
        check=False,
    )
    if result.returncode != 0:
        raise GitUnavailable(
            f"could not export {spec}: {result.stderr.decode(errors='replace').strip()}"
        )

    destination.mkdir(parents=True, exist_ok=True)
    with tarfile.open(fileobj=io.BytesIO(result.stdout), mode="r:") as archive:
        archive.extractall(destination, filter="data")
    return Snapshot(root=destination, label=ref)


#: `git diff --name-status` prints a rename as status, old path, new path.
_RENAME_FIELDS = 3
#: Every other status prints just status and path.
_STATUS_FIELDS = 2


def changed_files(
    repo: Path, base: str, head: str, subpath: str | None = None
) -> list[FileChange]:
    """File-level changes between two refs.

    Supplementary evidence for the report. The analysis itself compares the
    two snapshots' contents, so this never decides what is affected.
    """
    args = ["diff", "--name-status", "--find-renames", find_ref(repo, base), find_ref(repo, head)]
    if subpath:
        args += ["--", subpath]
    output = run_git(repo, *args)

    changes: list[FileChange] = []
    for line in output.splitlines():
        if not line.strip():
            continue
        pieces = line.split("\t")
        code = pieces[0]
        if code.startswith("R") and len(pieces) >= _RENAME_FIELDS:
            changes.append(
                FileChange(
                    ChangeStatus.RENAMED,
                    _trim(pieces[2], subpath),
                    _trim(pieces[1], subpath),
                )
            )
        elif len(pieces) >= _STATUS_FIELDS:
            status = {
                "A": ChangeStatus.ADDED,
                "M": ChangeStatus.MODIFIED,
                "D": ChangeStatus.DELETED,
            }.get(code[0], ChangeStatus.MODIFIED)
            changes.append(FileChange(status, _trim(pieces[1], subpath)))
    return sorted(changes, key=lambda c: c.path)


def _trim(path: str, subpath: str | None) -> str:
    """Make a repository path relative to the analysed project."""
    if subpath and path.startswith(f"{subpath}/"):
        return path[len(subpath) + 1 :]
    return path
