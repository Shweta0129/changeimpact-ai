"""Extraction of object and field names from SOQL.

Two callers. Inline SOQL arrives as a token slice taken from between square
brackets by the Apex parser. Dynamic SOQL arrives as the body of a string
literal, and anything found there is reported as unresolved, because a string
can be built at runtime from pieces the parser never sees.

This is not a SOQL parser. It locates the ``FROM`` object and then attributes
custom field names appearing anywhere in the query to that object, which
covers the select list, the filter and the ordering in one pass without
modelling the grammar.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

from changeimpact.parsers.apex_lexer import Token, TokenKind, tokenize
from changeimpact.parsers.models import is_custom_api_name

#: Words that are part of the query language rather than the schema.
SOQL_KEYWORDS = frozenset(
    {
        "select", "from", "where", "and", "or", "not", "in", "like", "limit", "offset",
        "order", "by", "asc", "desc", "nulls", "first", "last", "group", "having",
        "with", "for", "update", "view", "reference", "all", "rows", "typeof", "when",
        "then", "else", "end", "count", "sum", "avg", "min", "max", "count_distinct",
        "security_enforced", "user_mode", "system_mode", "fields", "standard", "custom",
        "null", "true", "false", "using", "scope", "data", "category", "above", "below",
        "at", "today", "yesterday", "tomorrow", "this_week", "last_week", "next_week",
        "this_month", "last_month", "next_month", "this_year", "last_year", "next_year",
    }
)

#: A string literal is treated as a query only when it has this overall shape.
_QUERY_SHAPE = re.compile(
    r"^\s*select\s+(?P<fields>.+?)\s+from\s+(?P<object>[A-Za-z_][A-Za-z0-9_]*)",
    re.IGNORECASE | re.DOTALL,
)


@dataclass(frozen=True, slots=True)
class SoqlName:
    """A name found in a query, with the token it came from.

    The token matters: evidence should point at the line where the object or
    field is actually written, not at the keyword that opened the query.
    """

    name: str
    token: Token


@dataclass(frozen=True, slots=True)
class SoqlShape:
    """What a query appears to touch."""

    object_ref: SoqlName | None
    #: Fields attributed to the object, in order of first appearance.
    fields: tuple[SoqlName, ...] = ()
    #: Dotted paths the extractor declined to resolve, e.g. ``Owner.Profile.Name``.
    unresolved_paths: tuple[str, ...] = ()

    @property
    def object_name(self) -> str | None:
        return self.object_ref.name if self.object_ref else None


def looks_like_soql(literal_body: str) -> bool:
    """Whether a string literal is plausibly a query rather than prose.

    "select" and "from" are ordinary English words, so their presence is not
    enough: ``'select a nice gift from the shop'`` has the same shape as a
    query. Salesforce API names are always capitalised, so the test is that
    the object after ``FROM`` is either custom-suffixed, or capitalised with
    at least one capitalised name in the select list.

    Known limitation: an all-lowercase query such as ``'select id from
    account'`` is legal SOQL and is not recognised here. Executing it still
    produces a warning from the ``Database.query`` rule, so the uncertainty is
    reported either way.
    """
    match = _QUERY_SHAPE.match(literal_body)
    if match is None:
        return False

    object_name = match.group("object")
    if is_custom_api_name(object_name):
        return True
    if not object_name[:1].isupper():
        return False
    pieces = (p for p in re.split(r"[\s,()]+", match.group("fields")) if p)
    return any(piece[:1].isupper() for piece in pieces)


def shape_from_tokens(tokens: list[Token]) -> SoqlShape:
    """Read a token slice covering one query, excluding its brackets."""
    object_ref = _find_from_object(tokens)
    object_name = object_ref.name if object_ref else None
    fields: list[SoqlName] = []
    seen_fields: set[str] = set()
    unresolved: list[str] = []

    index = 0
    while index < len(tokens):
        token = tokens[index]
        if token.kind is not TokenKind.IDENTIFIER:
            index += 1
            continue
        if token.lower in SOQL_KEYWORDS:
            index += 1
            continue
        if object_name is not None and token.text.lower() == object_name.lower():
            index += 1
            continue

        # Collect a dotted path so relationship traversal can be reported
        # honestly instead of being attributed to the wrong object.
        path = [token.text]
        cursor = index + 1
        while (
            cursor + 1 < len(tokens)
            and tokens[cursor].is_punct(".")
            and tokens[cursor + 1].kind is TokenKind.IDENTIFIER
        ):
            path.append(tokens[cursor + 1].text)
            cursor += 2

        if len(path) == 1:
            if is_custom_api_name(path[0]) and path[0] not in seen_fields:
                seen_fields.add(path[0])
                fields.append(SoqlName(path[0], token))
        else:
            dotted = ".".join(path)
            if dotted not in unresolved:
                unresolved.append(dotted)

        index = cursor

    return SoqlShape(
        object_ref=object_ref, fields=tuple(fields), unresolved_paths=tuple(unresolved)
    )


def shape_from_text(query: str) -> SoqlShape:
    """Read a query that arrived as text, such as a dynamic SOQL string."""
    tokens = [t for t in tokenize(query) if t.kind is not TokenKind.EOF]
    return shape_from_tokens(tokens)


def _find_from_object(tokens: list[Token]) -> SoqlName | None:
    """The object named by the outermost ``FROM``.

    Subqueries are skipped by tracking parenthesis depth, so
    ``SELECT Id, (SELECT Id FROM Items__r) FROM Order__c`` reports ``Order__c``.
    """
    depth = 0
    for index, token in enumerate(tokens):
        if token.is_punct("("):
            depth += 1
            continue
        if token.is_punct(")"):
            depth = max(0, depth - 1)
            continue
        if depth != 0:
            continue
        if token.is_word("from") and index + 1 < len(tokens):
            candidate = tokens[index + 1]
            if candidate.kind is TokenKind.IDENTIFIER:
                return SoqlName(candidate.text, candidate)
    return None
