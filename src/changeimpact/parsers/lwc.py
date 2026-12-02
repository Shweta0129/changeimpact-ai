"""Lightning web component parser.

Only the imports matter for dependency purposes. A component reaches the rest
of the org through ``@salesforce/apex/...`` for server calls and
``@salesforce/schema/...`` for object and field references, and those module
specifiers are the edges that cross from the UI layer into Apex and the schema.

The specifiers are string literals in import statements, so they are read with
the Apex tokenizer rather than by pattern matching over the file. That keeps a
specifier mentioned inside a comment or a template string from being treated
as a real import, which is the same guarantee the Apex path makes.
"""

from __future__ import annotations

from pathlib import Path

from changeimpact.parsers.apex_lexer import TokenKind, tokenize
from changeimpact.parsers.models import (
    ParsedFile,
    ParseWarning,
    Reference,
    ReferenceKind,
    SourceLocation,
    Symbol,
    SymbolKind,
)

#: An `Object.Field` specifier has this many dotted pieces.
_OBJECT_AND_FIELD = 2

APEX_PREFIX = "@salesforce/apex/"
SCHEMA_PREFIX = "@salesforce/schema/"

#: Other `@salesforce/*` modules are platform facilities rather than links to
#: anything defined in the repository.
_PLATFORM_PREFIXES = (
    "@salesforce/label/",
    "@salesforce/resourceUrl/",
    "@salesforce/user/",
    "@salesforce/i18n/",
    "@salesforce/community/",
    "@salesforce/contentAssetUrl/",
    "@salesforce/messageChannel/",
    "@salesforce/apexContinuation/",
)


def parse_lwc_bundle(bundle_path: str, files: dict[str, str], component_id: str = "") -> ParsedFile:
    """Parse an LWC bundle.

    ``files`` maps repository-relative paths to their text. Only JavaScript
    members are read; the template and the metadata descriptor contribute no
    dependency edges that are not already visible in the JavaScript.
    """
    name = bundle_path.rstrip("/").rsplit("/", 1)[-1]
    result = ParsedFile(component_id=component_id or f"LwcBundle:{name}", path=bundle_path)
    result.symbols.append(
        Symbol(
            kind=SymbolKind.COMPONENT,
            name=name,
            qualified_name=name,
            location=SourceLocation(file=bundle_path, line=1),
        )
    )

    for file_path in sorted(files):
        if Path(file_path).suffix.lower() not in (".js", ".mjs"):
            continue
        _parse_javascript(file_path, files[file_path], result, name)

    return result


def _parse_javascript(path: str, source: str, result: ParsedFile, owner: str) -> None:
    tokens = tokenize(source)

    for index, token in enumerate(tokens):
        if not token.is_word("import"):
            continue
        specifier = _specifier_after_import(tokens, index)
        if specifier is None:
            continue
        literal, line = specifier
        _classify(literal, line, path, result, owner)


def _specifier_after_import(tokens, index: int) -> tuple[str, int] | None:
    """Find the module string belonging to an ``import`` at ``index``.

    Scans forward to the first string literal, stopping at a statement
    boundary so an unrelated literal further down the file is never attached
    to this import.
    """
    cursor = index + 1
    limit = min(len(tokens), index + 40)
    while cursor < limit:
        token = tokens[cursor]
        if token.kind is TokenKind.EOF:
            return None
        if token.is_punct(";"):
            return None
        if token.kind is TokenKind.STRING:
            body = token.text[1:-1] if token.text.endswith("'") else token.text[1:]
            return body, token.line
        cursor += 1
    return None


def _classify(specifier: str, line: int, path: str, result: ParsedFile, owner: str) -> None:
    location = SourceLocation(file=path, line=line)

    if specifier.startswith(APEX_PREFIX):
        remainder = specifier[len(APEX_PREFIX) :]
        if not remainder:
            return
        # `Namespace.Class.method` or `Class.method`
        pieces = remainder.split(".")
        method = pieces[-1] if len(pieces) > 1 else None
        class_name = pieces[-2] if len(pieces) > 1 else pieces[0]
        result.references.append(
            Reference(
                kind=ReferenceKind.LWC_APEX_IMPORT,
                target=class_name,
                location=location,
                member=method,
                extraction="import from @salesforce/apex",
                from_symbol=owner,
            )
        )
        return

    if specifier.startswith(SCHEMA_PREFIX):
        remainder = specifier[len(SCHEMA_PREFIX) :]
        if not remainder:
            return
        pieces = remainder.split(".")
        object_name = pieces[0]
        result.references.append(
            Reference(
                kind=ReferenceKind.LWC_SCHEMA_OBJECT_REFERENCE,
                target=object_name,
                location=location,
                extraction="import from @salesforce/schema",
                from_symbol=owner,
            )
        )
        if len(pieces) == _OBJECT_AND_FIELD:
            result.references.append(
                Reference(
                    kind=ReferenceKind.LWC_SCHEMA_FIELD_REFERENCE,
                    target=f"{object_name}.{pieces[1]}",
                    location=location,
                    member=pieces[1],
                    extraction="import from @salesforce/schema",
                    from_symbol=owner,
                )
            )
        elif len(pieces) > _OBJECT_AND_FIELD:
            result.warnings.append(
                ParseWarning(
                    location,
                    f"relationship path {remainder} was not resolved to an object",
                )
            )
        return

    if specifier.startswith("@salesforce/") and not specifier.startswith(_PLATFORM_PREFIXES):
        result.warnings.append(
            ParseWarning(location, f"unrecognised @salesforce module {specifier}")
        )
