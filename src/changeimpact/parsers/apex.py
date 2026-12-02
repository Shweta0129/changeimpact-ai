"""Apex parser.

Recovers the declarations the dependency graph needs — types, methods,
constructors, properties and fields, with their modifiers, annotations and
signatures — and the references those declarations make to other components.

It is deliberately not a complete Apex front end. Statement grammar is not
modelled; method bodies are scanned with a small set of rules against the
token stream, carrying a scope of local variable types so that ``o.Status__c``
can be attributed to the object ``o`` was declared as. Anything the rules do
not cover is left alone rather than guessed at, and constructs that cannot be
resolved statically are recorded as unresolved.

The parser never consults the inventory. It reports what the text says; the
graph layer decides which of those names correspond to components that exist.
"""

from __future__ import annotations

from dataclasses import dataclass

from changeimpact.parsers import soql
from changeimpact.parsers.apex_lexer import Token, TokenKind, tokenize
from changeimpact.parsers.models import (
    Confidence,
    Parameter,
    ParsedFile,
    ParseWarning,
    Reference,
    ReferenceKind,
    SourceLocation,
    Symbol,
    SymbolKind,
    is_custom_api_name,
)

#: Words that may never begin a type name. Without this, ``return x;`` reads as
#: a declaration of ``x`` with type ``return``.
RESERVED = frozenset(
    {
        "abstract", "break", "catch", "continue", "delete", "do", "else", "enum",
        "extends", "final", "finally", "for", "get", "global", "if", "implements",
        "insert", "instanceof", "interface", "merge", "new", "null", "on", "override",
        "private", "protected", "public", "return", "rollback", "set", "sharing",
        "static", "super", "switch", "testmethod", "this", "throw", "transient", "trigger",
        "try", "undelete", "update", "upsert", "virtual", "webservice", "when", "while",
        "with", "without", "class", "inherited", "after", "before", "case", "default",
        "true", "false", "then",
    }
)

MODIFIERS = frozenset(
    {
        "public", "private", "protected", "global", "static", "final", "abstract",
        "virtual", "override", "transient", "testmethod", "webservice",
    }
)

#: Collection types whose element type is what a loop variable receives.
_SEQUENCE_TYPES = ("list", "set", "iterable")

#: A literal is a quoted body plus its two quote characters.
_QUOTED_MINIMUM = 2

#: Methods that execute a query built at runtime.
_DYNAMIC_QUERY_METHODS = frozenset(
    {"query", "querywithbinds", "countquery", "getquerylocator", "getquerylocatorwithbinds"}
)


@dataclass(frozen=True, slots=True)
class _Local:
    """A variable in scope, and the record type a member access resolves to."""

    declared: str
    record_type: str | None

    @property
    def is_collection(self) -> bool:
        return self.record_type is None


def parse_apex(path: str, source: str, component_id: str = "") -> ParsedFile:
    """Parse one Apex class or trigger."""
    return _ApexParser(path, source, component_id).parse()


class _ApexParser:
    def __init__(self, path: str, source: str, component_id: str) -> None:
        self.path = path
        self.tokens = tokenize(source)
        self.index = 0
        self.result = ParsedFile(component_id=component_id or path, path=path)
        self.top_level_name: str = ""
        #: Static string constants, for resolving ``Type.forName(CONSTANT)``.
        self.string_constants: dict[str, tuple[str, Token]] = {}

    # -- entry point -----------------------------------------------------

    def parse(self) -> ParsedFile:
        try:
            self._parse_file()
        except _Unparseable as exc:
            self._warn(exc.token, exc.detail)
        return self.result

    def _parse_file(self) -> None:
        annotations = self._read_annotations()
        modifiers = self._read_modifiers()
        token = self._peek()

        if token.is_word("trigger"):
            self._parse_trigger()
            return
        if token.is_word("class", "interface", "enum"):
            self._parse_type(prefix="", annotations=annotations, modifiers=modifiers)
            return
        if token.kind is TokenKind.EOF:
            return
        self._warn(token, f"expected a type or trigger declaration, found {token.text!r}")

    # -- token helpers ---------------------------------------------------

    def _peek(self, ahead: int = 0) -> Token:
        position = min(self.index + ahead, len(self.tokens) - 1)
        return self.tokens[position]

    def _advance(self) -> Token:
        token = self._peek()
        if token.kind is not TokenKind.EOF:
            self.index += 1
        return token

    def _at(self, position: int) -> Token:
        return self.tokens[min(position, len(self.tokens) - 1)]

    def _location(self, token: Token) -> SourceLocation:
        return SourceLocation(file=self.path, line=token.line, column=token.column)

    def _warn(self, token: Token, detail: str) -> None:
        self.result.warnings.append(ParseWarning(self._location(token), detail))

    def _matching(self, open_index: int) -> int:
        """Index of the bracket closing the one at ``open_index``.

        Returns the last index when the file is truncated, so a malformed file
        degrades into a partial parse rather than an exception.
        """
        pairs = {"{": "}", "(": ")", "[": "]"}
        opener = self._at(open_index).text
        closer = pairs[opener]
        depth = 0
        position = open_index
        while position < len(self.tokens):
            token = self._at(position)
            if token.is_punct(opener):
                depth += 1
            elif token.is_punct(closer):
                depth -= 1
                if depth == 0:
                    return position
            elif token.kind is TokenKind.EOF:
                break
            position += 1
        return len(self.tokens) - 1

    # -- declaration pieces ----------------------------------------------

    def _read_annotations(self) -> tuple[str, ...]:
        found: list[str] = []
        while self._peek().kind is TokenKind.AT:
            self._advance()
            name_token = self._peek()
            if name_token.kind is not TokenKind.IDENTIFIER:
                break
            found.append(name_token.text)
            self._advance()
            if self._peek().is_punct("("):
                self.index = self._matching(self.index) + 1
        return tuple(found)

    def _read_modifiers(self) -> tuple[str, ...]:
        found: list[str] = []
        while True:
            token = self._peek()
            if token.kind is TokenKind.IDENTIFIER and token.lower in MODIFIERS:
                found.append(token.text)
                self._advance()
                continue
            # `with sharing`, `without sharing`, `inherited sharing`
            if token.is_word("with", "without", "inherited") and self._peek(1).is_word("sharing"):
                found.append(f"{token.text} {self._peek(1).text}")
                self.index += 2
                continue
            if token.kind is TokenKind.AT:
                # Annotations may be interleaved with modifiers.
                self._read_annotations()
                continue
            return tuple(found)

    def _read_type(self, start: int) -> tuple[str, list[Token], int] | None:
        """Read a type expression beginning at ``start``.

        Returns its text, the identifier tokens it mentions, and the index just
        past it. Returns ``None`` when the position does not begin a type.
        """
        token = self._at(start)
        if token.kind is not TokenKind.IDENTIFIER or token.lower in RESERVED:
            return None

        parts: list[Token] = [token]
        pieces: list[str] = [token.text]
        position = start + 1

        # Dotted qualification: Outer.Inner, Schema.SObjectType
        while (
            self._at(position).is_punct(".")
            and self._at(position + 1).kind is TokenKind.IDENTIFIER
        ):
            following = self._at(position + 1)
            if following.lower in RESERVED:
                break
            parts.append(following)
            pieces.append(following.text)
            position += 2

        # Generic arguments
        if self._at(position).is_punct("<"):
            generic = self._read_generics(position)
            if generic is None:
                return None
            text, generic_parts, position = generic
            parts.extend(generic_parts)
            pieces.append(text)

        # Array suffix
        while self._at(position).is_punct("[") and self._at(position + 1).is_punct("]"):
            pieces.append("[]")
            position += 2

        return _join_type(pieces), parts, position

    def _read_generics(self, start: int) -> tuple[str, list[Token], int] | None:
        """Read ``<...>`` when it really is a type argument list.

        ``a < b`` is a comparison, so anything other than identifiers, commas,
        dots and nested brackets means this is not a generic.
        """
        depth = 0
        position = start
        parts: list[Token] = []
        pieces: list[str] = []
        while position < len(self.tokens):
            token = self._at(position)
            if token.kind is TokenKind.EOF:
                return None
            if token.is_punct("<"):
                depth += 1
            elif token.text in (">", ">>", ">>>") and token.kind is TokenKind.PUNCT:
                depth -= len(token.text)
                if depth < 0:
                    return None
            elif token.kind is TokenKind.IDENTIFIER:
                if token.lower in RESERVED:
                    return None
                parts.append(token)
            elif not token.is_punct(",", ".", "[", "]"):
                return None
            pieces.append(token.text)
            position += 1
            if depth == 0:
                return "".join(pieces), parts, position
        return None

    # -- declarations ----------------------------------------------------

    def _parse_trigger(self) -> None:
        self._advance()  # 'trigger'
        name_token = self._peek()
        if name_token.kind is not TokenKind.IDENTIFIER:
            self._warn(name_token, "trigger has no name")
            return
        self._advance()
        self.top_level_name = name_token.text

        self.result.symbols.append(
            Symbol(
                kind=SymbolKind.TRIGGER,
                name=name_token.text,
                qualified_name=name_token.text,
                location=self._location(name_token),
                modifiers=(),
                annotations=(),
            )
        )

        if self._peek().is_word("on"):
            self._advance()
            object_token = self._peek()
            if object_token.kind is TokenKind.IDENTIFIER:
                self._emit(
                    ReferenceKind.TRIGGER_ON_OBJECT,
                    object_token.text,
                    object_token,
                    extraction="trigger ... on <object>",
                    from_symbol=name_token.text,
                )
                self._advance()

        if self._peek().is_punct("("):
            self.index = self._matching(self.index) + 1

        if self._peek().is_punct("{"):
            open_index = self.index
            close_index = self._matching(open_index)
            self._scan_body(open_index + 1, close_index, name_token.text, {})
            self.index = close_index + 1

    def _parse_type(
        self, prefix: str, annotations: tuple[str, ...], modifiers: tuple[str, ...]
    ) -> None:
        keyword = self._advance()  # class | interface | enum
        name_token = self._peek()
        if name_token.kind is not TokenKind.IDENTIFIER:
            self._warn(name_token, f"{keyword.text} has no name")
            return
        self._advance()

        qualified = f"{prefix}.{name_token.text}" if prefix else name_token.text
        if not self.top_level_name:
            self.top_level_name = name_token.text

        kind = {
            "class": SymbolKind.CLASS,
            "interface": SymbolKind.INTERFACE,
            "enum": SymbolKind.ENUM,
        }[keyword.lower]

        # Generic type parameters on the declaration itself.
        if self._peek().is_punct("<"):
            generic = self._read_generics(self.index)
            if generic is not None:
                self.index = generic[2]

        self._read_inheritance(qualified)

        def record(end_line: int | None) -> None:
            self.result.symbols.append(
                Symbol(
                    kind=kind,
                    name=name_token.text,
                    qualified_name=qualified,
                    location=self._location(name_token),
                    modifiers=modifiers,
                    annotations=annotations,
                    end_line=end_line,
                )
            )

        if not self._peek().is_punct("{"):
            self._warn(self._peek(), f"{keyword.text} {name_token.text} has no body")
            record(None)
            return

        open_index = self.index
        close_index = self._matching(open_index)
        record(self._at(close_index).line)

        if kind is SymbolKind.ENUM:
            self.index = close_index + 1
            return

        self.index = open_index + 1
        while self.index < close_index:
            before = self.index
            self._parse_member(qualified, close_index)
            if self.index <= before:  # safety against a stuck parser
                self.index = before + 1
        self.index = close_index + 1

    def _read_inheritance(self, qualified: str) -> None:
        while True:
            token = self._peek()
            if token.is_word("extends"):
                kind = ReferenceKind.APEX_EXTENDS
            elif token.is_word("implements"):
                kind = ReferenceKind.APEX_IMPLEMENTS
            else:
                return
            self._advance()
            while True:
                read = self._read_type(self.index)
                if read is None:
                    break
                _, parts, next_index = read
                self._emit(
                    kind,
                    parts[0].text,
                    parts[0],
                    extraction=f"{token.lower} clause",
                    from_symbol=qualified,
                )
                self.index = next_index
                if self._peek().is_punct(","):
                    self._advance()
                    continue
                break

    def _parse_member(self, owner: str, owner_end: int) -> None:
        token = self._peek()

        if token.is_punct(";"):
            self._advance()
            return
        if token.is_punct("}"):
            self.index += 1
            return

        annotations = self._read_annotations()
        modifiers = self._read_modifiers()
        token = self._peek()

        if token.is_word("class", "interface", "enum"):
            self._parse_type(owner, annotations, modifiers)
            return

        # A static or instance initialiser block.
        if token.is_punct("{"):
            open_index = self.index
            close_index = self._matching(open_index)
            self._scan_body(open_index + 1, close_index, owner, {})
            self.index = close_index + 1
            return

        owner_simple = owner.rsplit(".", 1)[-1]

        # Constructor: the type's own name followed by an argument list.
        if (
            token.kind is TokenKind.IDENTIFIER
            and token.text == owner_simple
            and self._peek(1).is_punct("(")
        ):
            self._parse_method(owner, annotations, modifiers, None, token, is_constructor=True)
            return

        read = self._read_type(self.index)
        if read is None:
            self._advance()
            return
        type_text, type_parts, after_type = read

        name_token = self._at(after_type)
        if name_token.kind is not TokenKind.IDENTIFIER or name_token.lower in RESERVED:
            self.index = after_type + 1 if after_type > self.index else self.index + 1
            return

        self._emit_type_references(type_parts, owner, "declared type")

        following = self._at(after_type + 1)
        self.index = after_type

        if following.is_punct("("):
            self._parse_method(owner, annotations, modifiers, type_text, name_token)
            return
        if following.is_punct("{"):
            self._parse_property(owner, annotations, modifiers, type_text, name_token)
            return
        self._parse_field(owner, annotations, modifiers, type_text, name_token, owner_end)

    def _parse_method(
        self,
        owner: str,
        annotations: tuple[str, ...],
        modifiers: tuple[str, ...],
        return_type: str | None,
        name_token: Token,
        *,
        is_constructor: bool = False,
    ) -> None:
        qualified = f"{owner}.{name_token.text}"
        self.index += 1  # step past the method name onto its argument list

        if not self._peek().is_punct("("):
            return
        params_open = self.index
        params_close = self._matching(params_open)
        parameters = self._read_parameters(params_open + 1, params_close, owner)
        self.index = params_close + 1

        # `throws` is accepted by the grammar even though Apex ignores it.
        while self._peek().kind is TokenKind.IDENTIFIER and not self._peek().is_punct("{", ";"):
            if self._peek().is_word("throws"):
                self._advance()
                continue
            break

        end_line: int | None = None
        locals_: dict[str, _Local] = {
            p.name.lower(): _Local(p.type_name, _record_type(p.type_name)) for p in parameters
        }

        if self._peek().is_punct("{"):
            open_index = self.index
            close_index = self._matching(open_index)
            end_line = self._at(close_index).line
            self._scan_body(open_index + 1, close_index, qualified, locals_)
            self.index = close_index + 1
        elif self._peek().is_punct(";"):
            self._advance()

        self.result.symbols.append(
            Symbol(
                kind=SymbolKind.CONSTRUCTOR if is_constructor else SymbolKind.METHOD,
                name=name_token.text,
                qualified_name=qualified,
                location=self._location(name_token),
                modifiers=modifiers,
                annotations=annotations,
                return_type=None if is_constructor else return_type,
                parameters=tuple(parameters),
                end_line=end_line,
            )
        )

    def _read_parameters(self, start: int, end: int, owner: str) -> list[Parameter]:
        parameters: list[Parameter] = []
        position = start
        while position < end:
            token = self._at(position)
            if token.is_punct(",") or token.kind is TokenKind.AT:
                position += 1
                continue
            if token.kind is TokenKind.IDENTIFIER and token.lower == "final":
                position += 1
                continue
            read = self._read_type(position)
            if read is None:
                position += 1
                continue
            type_text, parts, after = read
            name_token = self._at(after)
            if name_token.kind is not TokenKind.IDENTIFIER:
                position = after
                continue
            self._emit_type_references(parts, owner, "parameter type")
            parameters.append(Parameter(type_name=type_text, name=name_token.text))
            position = after + 1
        return parameters

    def _parse_property(
        self,
        owner: str,
        annotations: tuple[str, ...],
        modifiers: tuple[str, ...],
        type_text: str,
        name_token: Token,
    ) -> None:
        qualified = f"{owner}.{name_token.text}"
        self.index += 1
        open_index = self.index
        close_index = self._matching(open_index)
        self._scan_body(open_index + 1, close_index, qualified, {})
        self.index = close_index + 1
        self.result.symbols.append(
            Symbol(
                kind=SymbolKind.PROPERTY,
                name=name_token.text,
                qualified_name=qualified,
                location=self._location(name_token),
                modifiers=modifiers,
                annotations=annotations,
                return_type=type_text,
                end_line=self._at(close_index).line,
            )
        )

    def _parse_field(
        self,
        owner: str,
        annotations: tuple[str, ...],
        modifiers: tuple[str, ...],
        type_text: str,
        name_token: Token,
        owner_end: int,
    ) -> None:
        qualified = f"{owner}.{name_token.text}"
        self.result.symbols.append(
            Symbol(
                kind=SymbolKind.FIELD,
                name=name_token.text,
                qualified_name=qualified,
                location=self._location(name_token),
                modifiers=modifiers,
                annotations=annotations,
                return_type=type_text,
            )
        )

        # Remember string constants so `Type.forName(NAME)` can be followed.
        lowered = {m.lower() for m in modifiers}
        if (
            type_text.lower() == "string"
            and "static" in lowered
            and self._at(self.index + 1).is_punct("=")
            and self._at(self.index + 2).kind is TokenKind.STRING
        ):
            literal = self._at(self.index + 2)
            self.string_constants[name_token.text.lower()] = (
                _string_body(literal.text),
                literal,
            )

        # Skip to the end of the declaration, scanning the initialiser so that
        # `private Foo f = new Bar();` still records the reference to Bar.
        statement_end = self.index
        while statement_end < owner_end and not self._at(statement_end).is_punct(";"):
            if self._at(statement_end).is_punct("{", "(", "["):
                statement_end = self._matching(statement_end)
            statement_end += 1
        self._scan_body(self.index + 1, statement_end, qualified, {})
        self.index = statement_end + 1

    # -- body scanning ---------------------------------------------------

    def _scan_body(
        self, start: int, end: int, scope: str, locals_: dict[str, _Local]
    ) -> None:
        """Walk a token range, recording references and tracking local types."""
        scope_locals = dict(locals_)
        position = start

        while position < end:
            token = self._at(position)

            if token.kind is TokenKind.EOF:
                return

            if token.kind is TokenKind.STRING:
                self._scan_string_literal(token, scope)
                position += 1
                continue

            if token.is_punct("["):
                close = self._matching(position)
                self._scan_inline_soql(position, close, scope)
                position = close + 1
                continue

            if token.kind is not TokenKind.IDENTIFIER:
                position += 1
                continue

            # `new Type(...)`
            if token.lower == "new":
                read = self._read_type(position + 1)
                if read is not None:
                    _, parts, after = read
                    self._emit_type_references(parts, scope, "object construction")
                    position = after
                    continue
                position += 1
                continue

            # A member access already consumed, or a member of an expression
            # whose type is unknown. Either way, not a fresh reference.
            if self._at(position - 1).is_punct("."):
                position += 1
                continue

            if token.lower in RESERVED:
                position += 1
                continue

            declared = self._try_declaration(position, scope, scope_locals)
            if declared is not None:
                position = declared
                continue

            position = self._scan_access_chain(position, scope, scope_locals)

    def _try_declaration(
        self, position: int, scope: str, scope_locals: dict[str, _Local]
    ) -> int | None:
        """Record ``Type name`` when the position really is a declaration."""
        read = self._read_type(position)
        if read is None:
            return None
        type_text, parts, after = read
        name_token = self._at(after)
        if name_token.kind is not TokenKind.IDENTIFIER or name_token.lower in RESERVED:
            return None
        if not self._at(after + 1).is_punct("=", ";", ":", ",", ")"):
            return None

        self._emit_type_references(parts, scope, "local declaration")
        scope_locals[name_token.text.lower()] = _Local(type_text, _record_type(type_text))
        return after + 1

    def _scan_access_chain(
        self, position: int, scope: str, scope_locals: dict[str, _Local]
    ) -> int:
        """Handle ``a.b.c(...)``, ``a.b`` and bare ``c(...)``."""
        names: list[Token] = [self._at(position)]
        cursor = position + 1
        while self._at(cursor).is_punct(".") and self._at(cursor + 1).kind is TokenKind.IDENTIFIER:
            names.append(self._at(cursor + 1))
            cursor += 2

        is_call = self._at(cursor).is_punct("(")
        head = names[0]

        if len(names) == 1:
            if is_call and self.top_level_name:
                # An unqualified call resolves to the declaring type. Kept so
                # impact can propagate through a class's own methods; the graph
                # layer drops the resulting self-edge.
                self._emit(
                    ReferenceKind.APEX_METHOD_CALL,
                    self.top_level_name,
                    head,
                    member=head.text,
                    extraction="unqualified call within the declaring type",
                    from_symbol=scope,
                )
            return cursor + 1 if is_call else cursor

        member = names[-1]
        receiver_tokens = names[:-1]
        receiver_text = ".".join(t.text for t in receiver_tokens)
        local = scope_locals.get(head.text.lower()) if len(receiver_tokens) == 1 else None

        if is_call:
            self._handle_call(receiver_text, member, head, local, scope, cursor)
            return cursor
        self._handle_member_access(receiver_text, member, local, scope)
        return cursor

    def _handle_call(
        self,
        receiver_text: str,
        member: Token,
        head: Token,
        local: _Local | None,
        scope: str,
        paren_index: int,
    ) -> None:
        lowered_receiver = receiver_text.lower()
        lowered_member = member.lower

        if lowered_receiver == "type" and lowered_member == "forname":
            self._handle_type_for_name(member, scope, paren_index)
            return

        if lowered_receiver == "database" and lowered_member in _DYNAMIC_QUERY_METHODS:
            self._warn(
                member,
                "query is built at runtime; its objects and fields cannot be confirmed",
            )
            return

        if local is not None:
            if local.is_collection:
                return  # A collection method, not a component dependency.
            if local.record_type and is_custom_api_name(local.record_type):
                return  # An SObject instance method such as addError or put.
            if local.record_type:
                self._emit(
                    ReferenceKind.APEX_METHOD_CALL,
                    local.record_type,
                    member,
                    member=member.text,
                    extraction="instance method call on a typed local",
                    from_symbol=scope,
                )
            return

        self._emit(
            ReferenceKind.APEX_METHOD_CALL,
            receiver_text,
            head,
            member=member.text,
            extraction="qualified method call",
            from_symbol=scope,
        )

    def _handle_member_access(
        self, receiver_text: str, member: Token, local: _Local | None, scope: str
    ) -> None:
        if not is_custom_api_name(member.text):
            return  # A standard field or an Apex property; not a custom field.

        if local is not None:
            if local.is_collection or not local.record_type:
                return
            if not is_custom_api_name(local.record_type):
                return
            self._emit(
                ReferenceKind.APEX_FIELD_REFERENCE,
                f"{local.record_type}.{member.text}",
                member,
                member=member.text,
                extraction="field access on a local declared as the object",
                from_symbol=scope,
            )
            return

        if is_custom_api_name(receiver_text):
            self._emit(
                ReferenceKind.APEX_FIELD_REFERENCE,
                f"{receiver_text}.{member.text}",
                member,
                member=member.text,
                extraction="static field access on an object type",
                from_symbol=scope,
            )

    def _handle_type_for_name(self, member: Token, scope: str, paren_index: int) -> None:
        """Follow ``Type.forName`` one step, and never call the result certain."""
        if not self._at(paren_index).is_punct("("):
            return
        argument = self._at(paren_index + 1)

        target: str | None = None
        extra: Token | None = None

        if argument.kind is TokenKind.STRING:
            target = _string_body(argument.text)
        elif argument.kind is TokenKind.IDENTIFIER:
            known = self.string_constants.get(argument.lower)
            if known is not None:
                target, extra = known

        if not target:
            self._warn(member, "Type.forName argument is computed; the target is unknown")
            return

        self._emit(
            ReferenceKind.APEX_TYPE_REFERENCE,
            target,
            member,
            confidence=Confidence.UNRESOLVED_DYNAMIC,
            extraction="Type.forName resolved through a string constant",
            from_symbol=scope,
        )
        if extra is not None:
            self._emit(
                ReferenceKind.APEX_TYPE_REFERENCE,
                target,
                extra,
                confidence=Confidence.UNRESOLVED_DYNAMIC,
                extraction="string constant used as a dynamic type name",
                from_symbol=scope,
            )

    def _scan_inline_soql(self, open_index: int, close_index: int, scope: str) -> None:
        inner = self.tokens[open_index + 1 : close_index]
        if not inner or not inner[0].is_word("select", "find"):
            return  # An array index or a list literal, not a query.
        shape = soql.shape_from_tokens(inner)
        self._emit_soql(
            shape,
            inner[0],
            scope,
            Confidence.CONFIRMED_STATIC,
            "inline SOQL",
            anchor_on_query=False,
        )

    def _scan_string_literal(self, token: Token, scope: str) -> None:
        body = _string_body(token.text)
        if not soql.looks_like_soql(body):
            return
        shape = soql.shape_from_text(body)
        # The tokens inside the literal carry positions relative to the string,
        # so every reference is anchored at the literal itself.
        self._emit_soql(
            shape,
            token,
            scope,
            Confidence.UNRESOLVED_DYNAMIC,
            "query text in a string literal",
            anchor_on_query=True,
        )

    def _emit_soql(
        self,
        shape: soql.SoqlShape,
        anchor: Token,
        scope: str,
        confidence: Confidence,
        extraction: str,
        *,
        anchor_on_query: bool,
    ) -> None:
        if shape.object_ref is None:
            self._warn(anchor, "query has no resolvable FROM object")
            return

        def at(name: soql.SoqlName) -> Token:
            return anchor if anchor_on_query else name.token

        self._emit(
            ReferenceKind.APEX_OBJECT_REFERENCE,
            shape.object_ref.name,
            at(shape.object_ref),
            confidence=confidence,
            extraction=extraction,
            from_symbol=scope,
        )
        for field in shape.fields:
            self._emit(
                ReferenceKind.APEX_FIELD_REFERENCE,
                f"{shape.object_ref.name}.{field.name}",
                at(field),
                member=field.name,
                confidence=confidence,
                extraction=extraction,
                from_symbol=scope,
            )
        for path in shape.unresolved_paths:
            self._warn(anchor, f"relationship path {path} was not resolved to an object")

    # -- emission --------------------------------------------------------

    def _emit_type_references(self, parts: list[Token], scope: str, extraction: str) -> None:
        for part in parts:
            if is_custom_api_name(part.text):
                self._emit(
                    ReferenceKind.APEX_OBJECT_REFERENCE,
                    part.text,
                    part,
                    extraction=extraction,
                    from_symbol=scope,
                )
            else:
                self._emit(
                    ReferenceKind.APEX_TYPE_REFERENCE,
                    part.text,
                    part,
                    extraction=extraction,
                    from_symbol=scope,
                )

    def _emit(
        self,
        kind: ReferenceKind,
        target: str,
        token: Token,
        *,
        member: str | None = None,
        confidence: Confidence = Confidence.CONFIRMED_STATIC,
        extraction: str = "",
        from_symbol: str | None = None,
    ) -> None:
        self.result.references.append(
            Reference(
                kind=kind,
                target=target,
                location=self._location(token),
                member=member,
                confidence=confidence,
                extraction=extraction,
                from_symbol=from_symbol,
            )
        )


class _Unparseable(Exception):
    def __init__(self, token: Token, detail: str) -> None:
        super().__init__(detail)
        self.token = token
        self.detail = detail


def _join_type(pieces: list[str]) -> str:
    """Rebuild a type's text from its parts, dotting only the qualified head."""
    if not pieces:
        return ""
    text = pieces[0]
    for piece in pieces[1:]:
        text += piece if piece.startswith(("<", "[")) else f".{piece}"
    return text


def _record_type(type_text: str) -> str | None:
    """The type a member access on this variable resolves to.

    ``None`` means the variable holds a collection, where a member access is a
    collection operation rather than a field on a record.
    """
    cleaned = type_text.strip()
    if cleaned.endswith("[]"):
        return None
    lowered = cleaned.lower()
    for sequence in _SEQUENCE_TYPES:
        if lowered.startswith(f"{sequence}<"):
            return None
    if lowered.startswith("map<"):
        return None
    return cleaned


def _string_body(literal: str) -> str:
    if len(literal) >= _QUOTED_MINIMUM and literal.startswith("'"):
        return literal[1:-1] if literal.endswith("'") else literal[1:]
    return literal


