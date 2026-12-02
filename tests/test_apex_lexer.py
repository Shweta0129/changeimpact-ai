"""The tokenizer.

Everything the product claims about evidence rests on this layer. If a class
name inside a comment reaches the token stream as an identifier, the graph
gains a dependency that does not exist, and the finding that reports it will
still link to a real line — which is worse than no finding at all.
"""

from __future__ import annotations

from changeimpact.parsers.apex_lexer import TokenKind, tokenize


def words(source: str) -> list[str]:
    return [t.text for t in tokenize(source) if t.kind is TokenKind.IDENTIFIER]


def test_line_comments_are_dropped() -> None:
    assert words("// OrderService.calculateDiscount();\nInteger x;") == ["Integer", "x"]


def test_block_comments_are_dropped() -> None:
    source = "/* OrderService ghost\n   across lines */ Integer x;"
    assert words(source) == ["Integer", "x"]


def test_doc_comment_contents_never_become_identifiers() -> None:
    source = """
    /**
     * Calls GhostService.doThing() and reads Ghost__c.Value__c.
     */
    public class Real {}
    """
    assert "GhostService" not in words(source)
    assert "Ghost__c" not in words(source)


def test_string_contents_never_become_identifiers() -> None:
    tokens = tokenize("String s = 'GhostService and Ghost__c';")
    assert "GhostService" not in [t.text for t in tokens if t.kind is TokenKind.IDENTIFIER]
    assert [t.text for t in tokens if t.kind is TokenKind.STRING] == [
        "'GhostService and Ghost__c'"
    ]


def test_escaped_quote_does_not_end_a_string() -> None:
    tokens = tokenize(r"String s = 'it\'s here'; Integer after;")
    strings = [t.text for t in tokens if t.kind is TokenKind.STRING]
    assert strings == [r"'it\'s here'"]
    assert "after" in words(r"String s = 'it\'s here'; Integer after;")


def test_line_numbers_survive_comments_and_strings() -> None:
    source = "\n".join(
        [
            "// first",
            "/* second",
            "   third */",
            "public class Marker {}",
        ]
    )
    marker = next(t for t in tokenize(source) if t.text == "Marker")
    assert marker.line == 4


def test_line_numbers_survive_multiline_block_comment_then_code() -> None:
    source = "/*\n\n\n*/\nInteger later;"
    later = next(t for t in tokenize(source) if t.text == "later")
    assert later.line == 5


def test_columns_are_recorded() -> None:
    token = next(t for t in tokenize("    Integer x;") if t.text == "Integer")
    assert token.column == 5


def test_keywords_are_matched_case_insensitively() -> None:
    tokens = tokenize("PUBLIC Class Thing {}")
    assert tokens[0].is_word("public")
    assert tokens[1].is_word("class")
    assert tokens[0].text == "PUBLIC", "original spelling is preserved for display"


def test_multi_character_operators_stay_whole() -> None:
    texts = [t.text for t in tokenize("a >>>= b; c ?. d; e != f;") if t.kind is TokenKind.PUNCT]
    assert ">>>=" in texts
    assert "?." in texts
    assert "!=" in texts


def test_generic_closers_lex_as_separate_angle_brackets() -> None:
    """``>>`` is never one token, so nested generics can be closed one level at a time."""
    texts = [t.text for t in tokenize("Map<String, List<Id>> m;")]
    assert ">>" not in texts
    assert texts.count(">") == 2


def test_shift_assignment_stays_whole() -> None:
    """``>>=`` cannot occur inside a type argument list, so it is unambiguous."""
    assert ">>=" in [t.text for t in tokenize("a >>= 2;")]


def test_numbers_do_not_swallow_member_access() -> None:
    texts = [t.text for t in tokenize("1.5.toString()")]
    assert texts[0] == "1.5"
    assert "toString" in texts


def test_unterminated_string_does_not_raise() -> None:
    tokens = tokenize("String s = 'never closed")
    assert tokens[-1].kind is TokenKind.EOF


def test_unterminated_block_comment_does_not_raise() -> None:
    tokens = tokenize("Integer x; /* never closed")
    assert tokens[-1].kind is TokenKind.EOF
    assert "x" in [t.text for t in tokens]


def test_annotations_are_their_own_token() -> None:
    tokens = tokenize("@IsTest public class T {}")
    assert tokens[0].kind is TokenKind.AT
    assert tokens[1].text == "IsTest"


def test_always_ends_with_eof() -> None:
    assert tokenize("").pop().kind is TokenKind.EOF
