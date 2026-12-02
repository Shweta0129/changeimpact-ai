"""Flow metadata parser.

Flow XML is large, versioned and inconsistent between API versions, so this
covers a documented subset rather than pretending to the whole schema. What it
does cover is what creates cross-layer dependencies: the object a record-
triggered flow runs on, invocable Apex actions, subflows, and the fields the
flow reads and writes.

Parsed with SAX rather than ElementTree because evidence needs line numbers and
only the SAX locator provides them from the standard library.
"""

from __future__ import annotations

from dataclasses import dataclass
from dataclasses import field as dataclass_field
from io import StringIO
from xml.sax import ContentHandler, SAXParseException, make_parser  # noqa: S406 - local trusted files
from xml.sax.handler import feature_external_ges, feature_external_pes

from changeimpact.parsers.models import (
    ParsedFile,
    ParseWarning,
    Reference,
    ReferenceKind,
    SourceLocation,
    Symbol,
    SymbolKind,
    is_custom_api_name,
)

#: Elements whose ``<object>`` child names the record the flow operates on.
_RECORD_ELEMENTS = frozenset(
    {"recordlookups", "recordupdates", "recordcreates", "recorddeletes", "recordrollbacks"}
)

#: Elements whose text may hold a ``$Record.Field__c`` merge reference.
_REFERENCE_ELEMENTS = frozenset(
    {
        "elementreference",
        "leftvaluereference",
        "inputreference",
        "outputreference",
        "assigntoreference",
        "targetreference",
        "stringvalue",
    }
)

#: A child element needs this many ancestors before it has a parent to test.
_HAS_PARENT = 2

#: Prefixes used by Flow to address the triggering record.
_RECORD_PREFIXES = ("$record__prior.", "$record.")


@dataclass
class _PendingField:
    """A field name waiting for the flow's object to be identified."""

    name: str
    line: int
    extraction: str


@dataclass
class _ActionCall:
    name: str | None = None
    action_type: str | None = None
    line: int = 1


@dataclass
class _State:
    object_name: str | None = None
    object_line: int = 1
    pending_fields: list[_PendingField] = dataclass_field(default_factory=list)


def parse_flow(path: str, source: str, component_id: str = "") -> ParsedFile:
    """Parse one ``*.flow-meta.xml`` file."""
    name = path.rsplit("/", 1)[-1].removesuffix(".flow-meta.xml")
    result = ParsedFile(component_id=component_id or f"Flow:{name}", path=path)
    result.symbols.append(
        Symbol(
            kind=SymbolKind.FLOW,
            name=name,
            qualified_name=name,
            location=SourceLocation(file=path, line=1),
        )
    )

    handler = _FlowHandler(path, result)
    parser = make_parser()
    # Flow files come from an untrusted repository. External entity resolution
    # would let a crafted file read other files from disk or reach the network.
    parser.setFeature(feature_external_ges, False)
    parser.setFeature(feature_external_pes, False)
    parser.setContentHandler(handler)

    try:
        parser.parse(StringIO(source))
    except SAXParseException as exc:
        result.warnings.append(
            ParseWarning(
                SourceLocation(file=path, line=max(1, exc.getLineNumber())),
                f"flow XML is not well formed: {exc.getMessage()}",
            )
        )
        return result

    handler.finish()
    return result


class _FlowHandler(ContentHandler):
    def __init__(self, path: str, result: ParsedFile) -> None:
        super().__init__()
        self.path = path
        self.result = result
        self.state = _State()
        self._locator = None
        self._stack: list[str] = []
        self._text: list[str] = []
        self._action: _ActionCall | None = None

    # -- SAX plumbing ----------------------------------------------------

    def setDocumentLocator(self, locator) -> None:  # noqa: N802 - SAX interface
        self._locator = locator

    @property
    def line(self) -> int:
        if self._locator is None:
            return 1
        return max(1, self._locator.getLineNumber())

    def startElement(self, name, attrs) -> None:  # noqa: N802 - SAX interface
        local = _local_name(name)
        self._stack.append(local)
        self._text = []
        if local == "actioncalls":
            self._action = _ActionCall(line=self.line)

    def characters(self, content) -> None:
        self._text.append(content)

    def endElement(self, name) -> None:  # noqa: N802 - SAX interface
        local = _local_name(name)
        text = "".join(self._text).strip()
        self._text = []
        line = self.line
        parent = self._stack[-2] if len(self._stack) >= _HAS_PARENT else ""

        if local == "actioncalls":
            self._close_action_call()
        elif self._action is not None and local == "actionname":
            self._action.name = text
            self._action.line = line
        elif self._action is not None and local == "actiontype":
            self._action.action_type = text
        elif local == "object":
            self._handle_object(parent, text, line)
        elif local == "flowname" and parent == "subflows":
            self._emit(ReferenceKind.FLOW_SUBFLOW, text, line, "subflow reference")
        elif local == "field" and text:
            self.state.pending_fields.append(
                _PendingField(text, line, "field assignment in a flow element")
            )
        elif local in _REFERENCE_ELEMENTS and text:
            self._handle_merge_reference(text, line)

        if self._stack:
            self._stack.pop()

    # -- rules -----------------------------------------------------------

    def _handle_object(self, parent: str, text: str, line: int) -> None:
        if not text:
            return
        if parent == "start":
            self.state.object_name = text
            self.state.object_line = line
            self._emit(
                ReferenceKind.FLOW_TRIGGER_OBJECT, text, line, "record-triggered flow object"
            )
            return
        if parent in _RECORD_ELEMENTS:
            if self.state.object_name is None:
                self.state.object_name = text
                self.state.object_line = line
            self._emit(
                ReferenceKind.FLOW_OBJECT_REFERENCE, text, line, f"{parent} object"
            )

    def _handle_merge_reference(self, text: str, line: int) -> None:
        lowered = text.lower()
        for prefix in _RECORD_PREFIXES:
            if lowered.startswith(prefix):
                remainder = text[len(prefix) :]
                if not remainder:
                    return
                if "." in remainder:
                    self.result.warnings.append(
                        ParseWarning(
                            SourceLocation(self.path, line),
                            f"relationship path {text} was not resolved to an object",
                        )
                    )
                    return
                self.state.pending_fields.append(
                    _PendingField(remainder, line, "merge reference to the triggering record")
                )
                return

    def _close_action_call(self) -> None:
        action = self._action
        self._action = None
        if action is None or not action.name:
            return
        if (action.action_type or "").lower() != "apex":
            # emailSimple, submit, and the rest are platform actions, not
            # references to anything in this repository.
            return
        self._emit(
            ReferenceKind.FLOW_APEX_ACTION,
            action.name,
            action.line,
            "apex action call",
        )

    # -- completion ------------------------------------------------------

    def finish(self) -> None:
        """Resolve buffered field names now the flow's object is known."""
        object_name = self.state.object_name
        for pending in self.state.pending_fields:
            if not is_custom_api_name(pending.name):
                continue  # A standard field, or a flow variable.
            if object_name is None:
                self.result.warnings.append(
                    ParseWarning(
                        SourceLocation(self.path, pending.line),
                        f"field {pending.name} could not be attributed: "
                        "the flow names no object",
                    )
                )
                continue
            self._emit(
                ReferenceKind.FLOW_FIELD_REFERENCE,
                f"{object_name}.{pending.name}",
                pending.line,
                pending.extraction,
                member=pending.name,
            )
        self.state.pending_fields.clear()

    def _emit(
        self,
        kind: ReferenceKind,
        target: str,
        line: int,
        extraction: str,
        member: str | None = None,
    ) -> None:
        self.result.references.append(
            Reference(
                kind=kind,
                target=target,
                location=SourceLocation(file=self.path, line=line),
                member=member,
                extraction=extraction,
                from_symbol=self.result.symbols[0].name if self.result.symbols else None,
            )
        )


def _local_name(name: str) -> str:
    """Strip any namespace prefix and lowercase for comparison."""
    return name.rsplit(":", 1)[-1].lower()
