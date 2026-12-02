"""Comparing two snapshots: what changed, and which changes can break callers.

A distinction runs through this module and matters for everything downstream.
A **changed** component is one whose bytes differ. An **origin** is a component
whose *declarations* changed — a signature altered, a member added or removed,
the component itself created or deleted.

Only origins start a blast radius. A class whose call sites were updated to
match someone else's new signature is changed, but it is not the cause of
anything; treating it as one would report its own consumers as affected and
bury the real finding. In the fixture's demo change, four files are modified
and exactly one of them is the origin.
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass, field
from enum import StrEnum

from changeimpact.model import Component, ComponentType, Inventory
from changeimpact.parsers.models import ParsedFile, SourceLocation, Symbol, SymbolKind


class ChangeKind(StrEnum):
    ADDED = "added"
    REMOVED = "removed"
    MODIFIED = "modified"


class Severity(StrEnum):
    HIGH = "high"
    MEDIUM = "medium"
    LOW = "low"
    INFO = "info"


class FindingCategory(StrEnum):
    """Deterministic findings. None of these involve a language model."""

    POTENTIAL_BREAKING_CHANGE = "POTENTIAL_BREAKING_CHANGE"
    BEHAVIOUR_CHANGE = "BEHAVIOUR_CHANGE"
    BROKEN_REFERENCE = "BROKEN_REFERENCE"
    COMPONENT_ADDED = "COMPONENT_ADDED"
    COMPONENT_REMOVED = "COMPONENT_REMOVED"
    SCHEMA_CHANGE = "SCHEMA_CHANGE"
    TEST_COVERAGE_GAP = "TEST_COVERAGE_GAP"


@dataclass(frozen=True, slots=True)
class ComponentChange:
    component_id: str
    kind: ChangeKind
    path: str

    def to_dict(self) -> dict:
        return {"component_id": self.component_id, "kind": self.kind.value, "path": self.path}


@dataclass(frozen=True, slots=True)
class SymbolChange:
    component_id: str
    qualified_name: str
    kind: ChangeKind
    detail: str
    before: str | None = None
    after: str | None = None
    location: SourceLocation | None = None
    #: True when the declaration itself changed, as opposed to only its body.
    is_declaration_change: bool = False
    is_public_api: bool = False

    def to_dict(self) -> dict:
        return {
            "component_id": self.component_id,
            "qualified_name": self.qualified_name,
            "kind": self.kind.value,
            "detail": self.detail,
            "before": self.before,
            "after": self.after,
            "location": self.location.to_dict() if self.location else None,
            "is_declaration_change": self.is_declaration_change,
            "is_public_api": self.is_public_api,
        }


@dataclass(frozen=True, slots=True)
class Finding:
    category: FindingCategory
    severity: Severity
    title: str
    detail: str
    component_id: str
    evidence: tuple[SourceLocation, ...] = ()
    symbol: str | None = None

    def to_dict(self) -> dict:
        return {
            "category": self.category.value,
            "severity": self.severity.value,
            "title": self.title,
            "detail": self.detail,
            "component_id": self.component_id,
            "symbol": self.symbol,
            "evidence": [e.to_dict() for e in self.evidence],
        }


@dataclass(slots=True)
class ChangeSet:
    """Everything the two snapshots differ by."""

    components: list[ComponentChange] = field(default_factory=list)
    symbols: list[SymbolChange] = field(default_factory=list)
    findings: list[Finding] = field(default_factory=list)

    @property
    def changed_component_ids(self) -> list[str]:
        return sorted({c.component_id for c in self.components})

    @property
    def origin_ids(self) -> list[str]:
        """Components whose declarations changed. Where impact starts."""
        origins = {
            c.component_id
            for c in self.components
            if c.kind in (ChangeKind.ADDED, ChangeKind.REMOVED)
        }
        origins |= {s.component_id for s in self.symbols if s.is_declaration_change}
        return sorted(origins)

    @property
    def changed_symbol_names(self) -> list[str]:
        return sorted({s.qualified_name for s in self.symbols})

    def to_dict(self) -> dict:
        return {
            "components": [c.to_dict() for c in self.components],
            "origins": self.origin_ids,
            "symbols": [s.to_dict() for s in self.symbols],
            "findings": [f.to_dict() for f in self.findings],
        }


def compare(
    base_inventory: Inventory,
    base_parsed: dict[str, ParsedFile],
    base_sources: dict[str, str],
    head_inventory: Inventory,
    head_parsed: dict[str, ParsedFile],
    head_sources: dict[str, str],
) -> ChangeSet:
    """Diff two analysed snapshots.

    ``*_sources`` maps component id to that component's text, used to detect a
    changed method body when its signature is unchanged.
    """
    changeset = ChangeSet()
    base_index = {c.id: c for c in base_inventory.components}
    head_index = {c.id: c for c in head_inventory.components}

    _compare_components(changeset, base_index, head_index)
    for component_id in sorted(set(base_index) & set(head_index)):
        if base_index[component_id].content_hash == head_index[component_id].content_hash:
            continue
        _compare_symbols(
            changeset,
            component_id,
            base_parsed.get(component_id),
            head_parsed.get(component_id),
            base_sources.get(component_id, ""),
            head_sources.get(component_id, ""),
        )

    _detect_broken_references(changeset, base_index, head_index, head_parsed)
    return changeset


# --------------------------------------------------------------------------
# Components
# --------------------------------------------------------------------------


def _compare_components(
    changeset: ChangeSet, base: dict[str, Component], head: dict[str, Component]
) -> None:
    for component_id in sorted(set(base) | set(head)):
        before = base.get(component_id)
        after = head.get(component_id)

        if before is None and after is not None:
            changeset.components.append(
                ComponentChange(component_id, ChangeKind.ADDED, after.path)
            )
            changeset.findings.append(
                Finding(
                    category=FindingCategory.COMPONENT_ADDED,
                    severity=Severity.INFO,
                    title=f"{after.type.value} added",
                    detail=f"{component_id} did not exist in the base revision.",
                    component_id=component_id,
                    evidence=(SourceLocation(after.path, 1),),
                )
            )
        elif after is None and before is not None:
            changeset.components.append(
                ComponentChange(component_id, ChangeKind.REMOVED, before.path)
            )
            changeset.findings.append(
                Finding(
                    category=FindingCategory.COMPONENT_REMOVED,
                    severity=Severity.MEDIUM,
                    title=f"{before.type.value} deleted",
                    detail=f"{component_id} is present in the base revision and absent at head.",
                    component_id=component_id,
                    evidence=(SourceLocation(before.path, 1),),
                )
            )
        elif (
            before is not None
            and after is not None
            and before.content_hash != after.content_hash
        ):
            changeset.components.append(
                ComponentChange(component_id, ChangeKind.MODIFIED, after.path)
            )
            if after.type is ComponentType.CUSTOM_FIELD:
                changeset.findings.append(
                    Finding(
                        category=FindingCategory.SCHEMA_CHANGE,
                        severity=Severity.MEDIUM,
                        title="Field definition changed",
                        detail=f"The metadata for {component_id} differs between revisions.",
                        component_id=component_id,
                        evidence=(SourceLocation(after.path, 1),),
                    )
                )


# --------------------------------------------------------------------------
# Symbols
# --------------------------------------------------------------------------

_CALLABLE_KINDS = (SymbolKind.METHOD, SymbolKind.CONSTRUCTOR)


def _compare_symbols(
    changeset: ChangeSet,
    component_id: str,
    before: ParsedFile | None,
    after: ParsedFile | None,
    base_source: str,
    head_source: str,
) -> None:
    if before is None or after is None:
        return

    base_symbols = {s.qualified_name: s for s in before.symbols}
    head_symbols = {s.qualified_name: s for s in after.symbols}

    for name in sorted(set(base_symbols) | set(head_symbols)):
        old = base_symbols.get(name)
        new = head_symbols.get(name)

        if old is None and new is not None:
            changeset.symbols.append(
                SymbolChange(
                    component_id=component_id,
                    qualified_name=name,
                    kind=ChangeKind.ADDED,
                    detail=f"{new.kind.value} added",
                    after=new.signature,
                    location=new.location,
                    is_declaration_change=True,
                    is_public_api=new.is_public_api,
                )
            )
        elif new is None and old is not None:
            changeset.symbols.append(
                SymbolChange(
                    component_id=component_id,
                    qualified_name=name,
                    kind=ChangeKind.REMOVED,
                    detail=f"{old.kind.value} removed",
                    before=old.signature,
                    location=old.location,
                    is_declaration_change=True,
                    is_public_api=old.is_public_api,
                )
            )
            if old.is_public_api and old.kind in _CALLABLE_KINDS:
                changeset.findings.append(
                    Finding(
                        category=FindingCategory.POTENTIAL_BREAKING_CHANGE,
                        severity=Severity.HIGH,
                        title="Public method removed",
                        detail=(
                            f"{old.signature} is no longer declared. "
                            "Callers outside this repository cannot be checked here."
                        ),
                        component_id=component_id,
                        symbol=name,
                        evidence=(old.location,),
                    )
                )
        elif old is not None and new is not None:
            _compare_one_symbol(
                changeset, component_id, old, new, base_source, head_source
            )


def _compare_one_symbol(
    changeset: ChangeSet,
    component_id: str,
    old: Symbol,
    new: Symbol,
    base_source: str,
    head_source: str,
) -> None:
    if old.signature != new.signature:
        changeset.symbols.append(
            SymbolChange(
                component_id=component_id,
                qualified_name=new.qualified_name,
                kind=ChangeKind.MODIFIED,
                detail="signature changed",
                before=old.signature,
                after=new.signature,
                location=new.location,
                is_declaration_change=True,
                is_public_api=new.is_public_api,
            )
        )
        if new.kind in _CALLABLE_KINDS and (old.is_public_api or new.is_public_api):
            changeset.findings.append(
                Finding(
                    category=FindingCategory.POTENTIAL_BREAKING_CHANGE,
                    severity=Severity.HIGH,
                    title="Public method signature changed",
                    detail=(
                        f"{old.signature} became {new.signature}. "
                        "Every caller must supply the new argument list."
                    ),
                    component_id=component_id,
                    symbol=new.qualified_name,
                    evidence=(new.location,),
                )
            )
        return

    if old.annotations != new.annotations:
        changeset.symbols.append(
            SymbolChange(
                component_id=component_id,
                qualified_name=new.qualified_name,
                kind=ChangeKind.MODIFIED,
                detail="annotations changed",
                before=", ".join(old.annotations),
                after=", ".join(new.annotations),
                location=new.location,
                is_declaration_change=True,
                is_public_api=new.is_public_api,
            )
        )
        return

    if new.kind not in _CALLABLE_KINDS:
        return

    before_body = _body_hash(base_source, old)
    after_body = _body_hash(head_source, new)
    if before_body is None or after_body is None or before_body == after_body:
        return

    changeset.symbols.append(
        SymbolChange(
            component_id=component_id,
            qualified_name=new.qualified_name,
            kind=ChangeKind.MODIFIED,
            detail="body changed",
            location=new.location,
            is_declaration_change=False,
            is_public_api=new.is_public_api,
        )
    )
    if new.is_public_api:
        changeset.findings.append(
            Finding(
                category=FindingCategory.BEHAVIOUR_CHANGE,
                severity=Severity.MEDIUM,
                title="Public method body changed",
                detail=(
                    f"{new.signature} keeps its signature but its implementation differs. "
                    "Callers compile unchanged and may still behave differently."
                ),
                component_id=component_id,
                symbol=new.qualified_name,
                evidence=(new.location,),
            )
        )


def _body_hash(source: str, symbol: Symbol) -> str | None:
    """Hash a declaration's source lines, to spot an implementation change.

    Returns ``None`` when the span is unknown, so an unparsed body is reported
    as unknown rather than as unchanged.
    """
    if not source or symbol.end_line is None:
        return None
    lines = source.splitlines()
    start = max(0, symbol.location.line - 1)
    end = min(len(lines), symbol.end_line)
    if start >= end:
        return None
    body = "\n".join(line.strip() for line in lines[start:end])
    return hashlib.sha256(body.encode("utf-8")).hexdigest()


# --------------------------------------------------------------------------
# Broken references
# --------------------------------------------------------------------------


def _detect_broken_references(
    changeset: ChangeSet,
    base_index: dict[str, Component],
    head_index: dict[str, Component],
    head_parsed: dict[str, ParsedFile],
) -> None:
    """Find readers of something the head revision no longer declares.

    This is the deletion case: the component is gone, but a reference to it
    survives. The reference is read from the head revision, so a reader that
    was also deleted does not raise a false alarm.
    """
    removed_by_name: dict[str, str] = {}
    for component_id in base_index:
        if component_id in head_index:
            continue
        name = component_id.partition(":")[2]
        # A name could in principle belong to two removed components of
        # different types. Keeping the first is enough: the finding names the
        # component it matched, and the evidence points at the reference.
        removed_by_name.setdefault(name, component_id)

    if not removed_by_name:
        return

    for component_id, parsed in sorted(head_parsed.items()):
        for reference in parsed.references:
            deleted_id = removed_by_name.get(reference.target)
            if deleted_id is None:
                continue
            changeset.findings.append(
                Finding(
                    category=FindingCategory.BROKEN_REFERENCE,
                    severity=Severity.HIGH,
                    title="Reference to a deleted component",
                    detail=(
                        f"{component_id} still references {deleted_id}, "
                        "which the head revision does not declare."
                    ),
                    component_id=component_id,
                    symbol=reference.from_symbol,
                    evidence=(reference.location,),
                )
            )
