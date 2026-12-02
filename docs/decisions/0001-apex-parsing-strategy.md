# ADR 0001 — How ChangeImpact parses Apex

**Status:** Accepted
**Date:** 2 December 2026

## Context

The engine needs reliable Apex facts: class and interface declarations, inheritance, method
signatures, annotations, field declarations, and the call sites and type references that become
dependency edges. Every fact must carry an exact source location, because the product contract is
that no finding is shown without evidence.

The blueprint explicitly rules out depending on regular expressions alone. Apex has string
literals, block and line comments, inline SOQL and SOSL in square brackets, generics with nested
angle brackets, and annotations. A pattern-matching approach misreads all of them.

Four options were considered.

### Option 1 — `tree-sitter` with a Salesforce grammar

`aheber/tree-sitter-sfapex` and `IhorAleksieienko/tree-sitter-salesforce` both provide good Apex,
SOQL and SOSL grammars. This was the preferred option on quality grounds.

Checked on 2 December 2026, neither publishes a Python distribution:

```
GET https://pypi.org/pypi/tree-sitter-salesforce/json  -> 404
GET https://pypi.org/pypi/tree-sitter-sfapex/json      -> 404
GET https://pypi.org/pypi/tree-sitter-apex/json        -> 404
```

Without a published wheel, the grammar must be compiled from C source at install time. The
development machine has no C compiler (`cl.exe`, `gcc` and `cc` are all absent), so this cannot be
built here, and it would impose a compiler requirement on anyone reproducing the project.

### Option 2 — PMD / Salesforce Code Analyzer as a subprocess

Salesforce Code Analyzer is free and its Apex engines are built on PMD, which has a real Apex
grammar. Two problems. It requires a Java runtime, which is not installed on the development
machine and becomes a setup prerequisite for every reader of the README. More importantly its
output is designed to report rule violations, not to emit an AST or a symbol table, so the facts
the graph needs would have to be reconstructed indirectly.

### Option 3 — `apex-dev-tools/apex-parser` through Node

A solid ANTLR4 grammar, packaged for Java and JavaScript. Node is available on the machine. This
would mean a Python process shelling out to a Node process and exchanging JSON for every file,
plus a second language toolchain in the repository and in CI.

### Option 4 — A hand-written tokenizer and lightweight parser in Python

A dedicated lexer that understands Apex's comments, string literals, annotations and bracketed
SOQL, feeding a small recursive-descent parser that recovers only the constructs the graph needs:
type declarations, inheritance, method and field signatures, and qualified references.

## Decision

**Option 4.** ChangeImpact ships a hand-written Apex tokenizer and parser in pure Python, with no
compiled or non-Python dependencies.

## Rationale

- It is the only option that installs and runs identically on this machine, on a reviewer's
  machine and in CI, with `pip install -e .` and nothing else.
- Options 1 and 2 are blocked outright by the absent toolchains; that is a fact about the
  environment, not a preference.
- A tokenizer plus recursive-descent parser satisfies the blueprint's requirement to go beyond
  regular expressions. Comments, strings and inline SOQL are consumed by the lexer, so they cannot
  produce phantom references the way pattern matching does.
- The parser is the technical core of the project rather than glue around someone else's library,
  which is the right place to spend effort for this project's goals.

## Consequences

- We own the parser, including its bugs. Mitigated by the fixture oracle: every supported
  construct is covered by a labelled expectation, and accuracy is measured and published.
- Full Apex language coverage is out of scope. The parser recovers the constructs the dependency
  graph needs and emits a warning for anything it does not recognise. It never fails silently and
  never crashes on unsupported syntax.
- Dynamic constructs (`Type.forName`, `Database.query`, reflection-like patterns) are detectable
  but not resolvable. They are reported with `UNRESOLVED_DYNAMIC` confidence, never as confirmed
  edges. The `LegacyOrderJob` fixture exists to enforce this.
- The parser sits behind a narrow interface (source text in, symbols and references out). If a
  Python tree-sitter wheel is published later, it can be added as a second backend and the two
  compared against the same oracle.

## Related

- Flow metadata is XML and is parsed with the standard library's `xml.etree.ElementTree`.
- LWC JavaScript needs only import and decorator extraction, handled by the same tokenizer
  approach at much smaller scale.
