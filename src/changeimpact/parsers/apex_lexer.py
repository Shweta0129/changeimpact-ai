"""Apex tokenizer.

This is the layer that makes the rest of the analysis trustworthy. Comments,
string literals and inline SOQL are consumed here, so nothing downstream can
mistake a class name inside a comment, or a word inside a quoted string, for a
real reference. That is the whole difference between this and pattern matching
over raw text.

Apex is case-insensitive for keywords and identifiers. Tokens keep their
original spelling for display and carry a lowercased form for comparison.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum


class TokenKind(StrEnum):
    IDENTIFIER = "identifier"
    NUMBER = "number"
    STRING = "string"
    PUNCT = "punct"
    AT = "at"
    EOF = "eof"


@dataclass(frozen=True, slots=True)
class Token:
    kind: TokenKind
    text: str
    line: int
    column: int

    @property
    def lower(self) -> str:
        return self.text.lower()

    def is_word(self, *words: str) -> bool:
        """Case-insensitive keyword test. Apex treats ``Class`` as ``class``."""
        return self.kind is TokenKind.IDENTIFIER and self.lower in words

    def is_punct(self, *values: str) -> bool:
        return self.kind is TokenKind.PUNCT and self.text in values

    def __repr__(self) -> str:  # pragma: no cover - debugging aid
        return f"Token({self.kind.value}, {self.text!r}, line={self.line})"


class LexError(Exception):
    """Raised for input the lexer cannot make sense of at all."""

    def __init__(self, message: str, line: int) -> None:
        super().__init__(f"{message} (line {line})")
        self.line = line


#: Multi-character operators, longest first so greedy matching is correct.
#:
#: ``>>`` and ``>>>`` are deliberately absent. Closing a nested generic writes
#: the same characters as a shift (``Map<String, List<Id>>``), and a lexer
#: cannot tell them apart without the parser's context. Emitting separate
#: ``>`` tokens lets the type reader close one level at a time, which is the
#: approach Java grammars take for the same reason. The compound assignments
#: ``>>=`` and ``>>>=`` stay, because neither can appear in a type argument
#: list, so they are never ambiguous.
_OPERATORS: tuple[str, ...] = (
    ">>>=",
    "<<=",
    ">>=",
    "===",
    "!==",
    "==",
    "!=",
    "<>",
    "<=",
    ">=",
    "&&",
    "||",
    "++",
    "--",
    "+=",
    "-=",
    "*=",
    "/=",
    "%=",
    "|=",
    "&=",
    "^=",
    "<<",
    "=>",
    "?.",
    "??",
)

_SINGLE_PUNCT = set("{}()[];,.<>=+-*/%!&|^?:~")


def tokenize(source: str) -> list[Token]:  # noqa: PLR0912, PLR0915
    """Turn Apex source into a token list.

    Comments are dropped. Strings become a single :class:`Token` whose text
    includes its quotes, so a consumer can tell a literal from an identifier
    without re-reading the source.

    The branch count is high because a lexer is a dispatch over character
    classes; splitting it into helpers would hide the one thing worth seeing,
    which is that every class of input is handled exactly once.

    An unterminated string or block comment is tolerated rather than fatal: the
    lexer consumes to end of input and returns what it has. A half-written file
    should produce a warning from the parser, not an exception that aborts the
    scan of an entire repository.
    """
    tokens: list[Token] = []
    index = 0
    line = 1
    line_start = 0
    length = len(source)

    def column(at: int) -> int:
        return at - line_start + 1

    while index < length:
        char = source[index]

        # Newlines and whitespace -------------------------------------
        if char == "\n":
            line += 1
            index += 1
            line_start = index
            continue
        if char in " \t\r\f\v":
            index += 1
            continue

        # Comments ----------------------------------------------------
        if char == "/" and index + 1 < length:
            following = source[index + 1]
            if following == "/":
                end = source.find("\n", index)
                index = length if end == -1 else end
                continue
            if following == "*":
                end = source.find("*/", index + 2)
                if end == -1:
                    line += source.count("\n", index)
                    index = length
                    continue
                line += source.count("\n", index, end)
                last_newline = source.rfind("\n", index, end)
                if last_newline != -1:
                    line_start = last_newline + 1
                index = end + 2
                continue

        # String literals ---------------------------------------------
        if char == "'":
            start = index
            start_line = line
            start_column = column(index)
            index += 1
            while index < length:
                current = source[index]
                if current == "\\" and index + 1 < length:
                    if source[index + 1] == "\n":
                        line += 1
                        line_start = index + 2
                    index += 2
                    continue
                if current == "'":
                    index += 1
                    break
                if current == "\n":
                    # Apex forbids raw newlines in literals, but a malformed
                    # file should not derail the scan.
                    line += 1
                    line_start = index + 1
                index += 1
            tokens.append(
                Token(TokenKind.STRING, source[start:index], start_line, start_column)
            )
            continue

        # Numbers ------------------------------------------------------
        if char.isdigit():
            start = index
            start_column = column(index)
            while index < length and (source[index].isdigit() or source[index] == "."):
                # Stop at a second dot so `1.2.3` does not swallow a member access.
                if source[index] == "." and "." in source[start:index]:
                    break
                index += 1
            while index < length and source[index].isalpha():  # L, D, suffixes
                index += 1
            tokens.append(Token(TokenKind.NUMBER, source[start:index], line, start_column))
            continue

        # Identifiers and keywords -------------------------------------
        if char.isalpha() or char == "_":
            start = index
            start_column = column(index)
            while index < length and (source[index].isalnum() or source[index] == "_"):
                index += 1
            tokens.append(Token(TokenKind.IDENTIFIER, source[start:index], line, start_column))
            continue

        # Annotations ---------------------------------------------------
        if char == "@":
            tokens.append(Token(TokenKind.AT, "@", line, column(index)))
            index += 1
            continue

        # Operators and punctuation -------------------------------------
        matched = next((op for op in _OPERATORS if source.startswith(op, index)), None)
        if matched is not None:
            tokens.append(Token(TokenKind.PUNCT, matched, line, column(index)))
            index += len(matched)
            continue

        if char in _SINGLE_PUNCT:
            tokens.append(Token(TokenKind.PUNCT, char, line, column(index)))
            index += 1
            continue

        # Anything else is skipped rather than fatal. Unicode in identifiers
        # and stray characters in generated metadata both land here.
        index += 1

    tokens.append(Token(TokenKind.EOF, "", line, 1))
    return tokens
