"""What a parser is allowed to say.

Parsers produce two kinds of fact. A :class:`Symbol` is something declared in a
file. A :class:`Reference` is a mention of something that may be declared
elsewhere. Parsers never decide what a reference resolves to; they record what
they saw and where. Resolution against the inventory happens in the graph
layer, which is the only place that knows what else exists in the repository.

Every fact carries a :class:`SourceLocation` and an ``extraction`` note saying
how it was obtained. That is what makes the product's evidence claim real: a
finding can always be traced back to a line and to the rule that produced it.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import StrEnum

#: Bumped whenever extraction behaviour changes, so stored scans can be
#: invalidated rather than silently compared across parser versions.
PARSER_VERSION = "1"


class Confidence(StrEnum):
    """How sure the parser is that a reference means what it appears to mean."""

    CONFIRMED_STATIC = "CONFIRMED_STATIC"
    UNRESOLVED_DYNAMIC = "UNRESOLVED_DYNAMIC"


class SymbolKind(StrEnum):
    CLASS = "class"
    INTERFACE = "interface"
    ENUM = "enum"
    TRIGGER = "trigger"
    METHOD = "method"
    CONSTRUCTOR = "constructor"
    PROPERTY = "property"
    FIELD = "field"
    FLOW = "flow"
    COMPONENT = "component"
    OBJECT = "object"
    CUSTOM_FIELD = "custom_field"


class ReferenceKind(StrEnum):
    """Relationship types a parser can observe in source.

    These are parser-level observations. The graph layer maps them onto the
    edge types the oracle uses, which is a separate vocabulary because some
    edges depend on what the target turns out to be.
    """

    APEX_METHOD_CALL = "APEX_METHOD_CALL"
    APEX_TYPE_REFERENCE = "APEX_TYPE_REFERENCE"
    APEX_EXTENDS = "APEX_EXTENDS"
    APEX_IMPLEMENTS = "APEX_IMPLEMENTS"
    APEX_OBJECT_REFERENCE = "APEX_OBJECT_REFERENCE"
    APEX_FIELD_REFERENCE = "APEX_FIELD_REFERENCE"
    TRIGGER_ON_OBJECT = "TRIGGER_ON_OBJECT"
    LWC_APEX_IMPORT = "LWC_APEX_IMPORT"
    LWC_SCHEMA_OBJECT_REFERENCE = "LWC_SCHEMA_OBJECT_REFERENCE"
    LWC_SCHEMA_FIELD_REFERENCE = "LWC_SCHEMA_FIELD_REFERENCE"
    FLOW_TRIGGER_OBJECT = "FLOW_TRIGGER_OBJECT"
    FLOW_OBJECT_REFERENCE = "FLOW_OBJECT_REFERENCE"
    FLOW_APEX_ACTION = "FLOW_APEX_ACTION"
    FLOW_FIELD_REFERENCE = "FLOW_FIELD_REFERENCE"
    FLOW_SUBFLOW = "FLOW_SUBFLOW"
    FIELD_OF_OBJECT = "FIELD_OF_OBJECT"


@dataclass(frozen=True, slots=True, order=True)
class SourceLocation:
    """Where a fact came from. ``line`` is 1-based, matching an editor."""

    file: str
    line: int
    column: int = 1

    def __str__(self) -> str:
        return f"{self.file}:{self.line}"

    def to_dict(self) -> dict:
        return {"file": self.file, "line": self.line, "column": self.column}


@dataclass(frozen=True, slots=True)
class Parameter:
    type_name: str
    name: str

    def __str__(self) -> str:
        return f"{self.type_name} {self.name}"


@dataclass(frozen=True, slots=True)
class Symbol:
    """A declaration found in a file."""

    kind: SymbolKind
    name: str
    #: Dotted path within the file, e.g. ``OrderController.OrderSummaryDto``.
    qualified_name: str
    location: SourceLocation
    modifiers: tuple[str, ...] = ()
    annotations: tuple[str, ...] = ()
    return_type: str | None = None
    parameters: tuple[Parameter, ...] = ()
    end_line: int | None = None

    @property
    def signature(self) -> str:
        """A stable textual signature, used to detect breaking changes.

        Parameter names are excluded on purpose. Renaming a parameter does not
        change what a caller must pass, so it must not be reported as one.
        """
        if self.kind not in (SymbolKind.METHOD, SymbolKind.CONSTRUCTOR):
            return self.qualified_name
        types = ", ".join(p.type_name for p in self.parameters)
        prefix = f"{self.return_type} " if self.return_type else ""
        return f"{prefix}{self.qualified_name}({types})"

    @property
    def is_public_api(self) -> bool:
        lowered = {m.lower() for m in self.modifiers}
        if "private" in lowered:
            return False
        # Apex members default to private when no visibility is stated, so
        # absence of a modifier is not absence of information.
        return bool(lowered & {"public", "global"})

    def to_dict(self) -> dict:
        return {
            "kind": self.kind.value,
            "name": self.name,
            "qualified_name": self.qualified_name,
            "signature": self.signature,
            "location": self.location.to_dict(),
            "modifiers": list(self.modifiers),
            "annotations": list(self.annotations),
            "return_type": self.return_type,
            "parameters": [{"type": p.type_name, "name": p.name} for p in self.parameters],
            "end_line": self.end_line,
            "is_public_api": self.is_public_api,
        }


@dataclass(frozen=True, slots=True)
class Reference:
    """A mention of something that may live elsewhere.

    ``target`` is written exactly as the source wrote it: a bare type name, or
    ``Object__c.Field__c`` once the parser has resolved the owning type from a
    local declaration. It is a claim about the text, not about the repository.
    """

    kind: ReferenceKind
    target: str
    location: SourceLocation
    #: Method or field name on the target, when the reference names one.
    member: str | None = None
    confidence: Confidence = Confidence.CONFIRMED_STATIC
    #: Which rule produced this, for evidence display and for debugging.
    extraction: str = ""
    #: Enclosing declaration, so impact can be scoped to a changed method.
    from_symbol: str | None = None

    def to_dict(self) -> dict:
        return {
            "kind": self.kind.value,
            "target": self.target,
            "member": self.member,
            "confidence": self.confidence.value,
            "location": self.location.to_dict(),
            "extraction": self.extraction,
            "from_symbol": self.from_symbol,
        }


@dataclass(frozen=True, slots=True)
class ParseWarning:
    """Something the parser did not understand, reported rather than ignored."""

    location: SourceLocation
    detail: str

    def to_dict(self) -> dict:
        return {"location": self.location.to_dict(), "detail": self.detail}


@dataclass(slots=True)
class ParsedFile:
    """Everything one parser extracted from one component."""

    component_id: str
    path: str
    symbols: list[Symbol] = field(default_factory=list)
    references: list[Reference] = field(default_factory=list)
    warnings: list[ParseWarning] = field(default_factory=list)
    parser_version: str = PARSER_VERSION

    def symbol(self, qualified_name: str) -> Symbol | None:
        return next((s for s in self.symbols if s.qualified_name == qualified_name), None)

    def references_of(self, kind: ReferenceKind) -> list[Reference]:
        return [r for r in self.references if r.kind is kind]

    def targets(self, kind: ReferenceKind | None = None) -> set[str]:
        source = self.references if kind is None else self.references_of(kind)
        return {r.target for r in source}

    def to_dict(self) -> dict:
        return {
            "component_id": self.component_id,
            "path": self.path,
            "parser_version": self.parser_version,
            "symbols": [s.to_dict() for s in self.symbols],
            "references": [r.to_dict() for r in self.references],
            "warnings": [w.to_dict() for w in self.warnings],
        }


def is_custom_api_name(name: str) -> bool:
    """True for custom objects, fields and relationships.

    Salesforce marks custom metadata with a suffix: ``__c`` for custom objects
    and fields, ``__r`` for relationship traversal, plus ``__e``, ``__mdt``,
    ``__b``, ``__x`` and ``__Share``/``__History`` variants. Standard names
    carry no suffix, which is how the parser tells ``Name`` from
    ``Total_Amount__c`` without a schema.
    """
    lowered = name.lower()
    return lowered.endswith(("__c", "__r", "__e", "__mdt", "__b", "__x", "__share", "__history"))
