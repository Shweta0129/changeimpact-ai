"""Custom object and custom field metadata.

These files carry little that the dependency graph needs beyond what their
location already states, so the parser is small on purpose. The one edge worth
recording is containment: a field belongs to the object whose folder it sits
in, which is what lets a deleted field propagate to everything that reads the
object.

Field type and label are captured because a change of field type is a
behaviour change for every consumer, and the diff stage needs something to
compare.
"""

from __future__ import annotations

from xml.etree import ElementTree

from changeimpact.parsers.models import (
    ParsedFile,
    ParseWarning,
    Reference,
    ReferenceKind,
    SourceLocation,
    Symbol,
    SymbolKind,
)

_NAMESPACE = "{http://soap.sforce.com/2006/04/metadata}"


def parse_custom_object(path: str, source: str, component_id: str = "") -> ParsedFile:
    name = _object_name_from_path(path)
    result = ParsedFile(component_id=component_id or f"CustomObject:{name}", path=path)
    result.symbols.append(
        Symbol(
            kind=SymbolKind.OBJECT,
            name=name,
            qualified_name=name,
            location=SourceLocation(file=path, line=1),
        )
    )
    _warn_if_malformed(source, path, result)
    return result


def parse_custom_field(path: str, source: str, component_id: str = "") -> ParsedFile:
    object_name = _object_name_from_path(path)
    field_name = path.rsplit("/", 1)[-1].removesuffix(".field-meta.xml")
    qualified = f"{object_name}.{field_name}"

    result = ParsedFile(component_id=component_id or f"CustomField:{qualified}", path=path)
    result.symbols.append(
        Symbol(
            kind=SymbolKind.CUSTOM_FIELD,
            name=qualified,
            qualified_name=qualified,
            location=SourceLocation(file=path, line=1),
            return_type=_field_type(source, path, result),
        )
    )
    result.references.append(
        Reference(
            kind=ReferenceKind.FIELD_OF_OBJECT,
            target=object_name,
            location=SourceLocation(file=path, line=1),
            member=field_name,
            extraction="field metadata located in the object's folder",
            from_symbol=qualified,
        )
    )
    return result


def _object_name_from_path(path: str) -> str:
    """The object folder under ``objects/``.

    Both an object descriptor and a field file live below ``objects/<Name>/``,
    so the folder is the authority rather than the file name.
    """
    pieces = path.split("/")
    if "objects" in pieces:
        position = pieces.index("objects")
        if position + 1 < len(pieces):
            return pieces[position + 1]
    return pieces[-1].split(".")[0]


def _field_type(source: str, path: str, result: ParsedFile) -> str | None:
    root = _safe_parse(source, path, result)
    if root is None:
        return None
    element = root.find(f"{_NAMESPACE}type")
    if element is None:
        element = root.find("type")
    return element.text.strip() if element is not None and element.text else None


def _warn_if_malformed(source: str, path: str, result: ParsedFile) -> None:
    _safe_parse(source, path, result)


def _safe_parse(source: str, path: str, result: ParsedFile) -> ElementTree.Element | None:
    try:
        return ElementTree.fromstring(source)  # noqa: S314 - local trusted file
    except ElementTree.ParseError as exc:
        line = getattr(exc, "position", (1, 0))[0]
        result.warnings.append(
            ParseWarning(
                SourceLocation(path, max(1, line)),
                f"metadata XML is not well formed: {exc}",
            )
        )
        return None
