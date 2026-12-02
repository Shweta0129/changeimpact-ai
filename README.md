# ChangeImpact

**Repository-native change impact analysis for Salesforce.**

Reads a Salesforce DX repository and a Git diff, builds a typed cross-layer dependency graph, and
reports what a change can reach — with the source evidence for every claim, at pull-request time,
without connecting to a Salesforce org.

> **Status: in development.** Phase 1 of 8 is complete: the fixture project and its hand-written
> ground truth. The analysis engine is being built against it. Accuracy numbers appear in this
> README once they are measured, and not before.

---

## The problem

A Salesforce app is Apex, triggers, Flows, Lightning web components, objects, fields and
permissions, all referring to each other across formats. A one-line change to an Apex method can
alter the behaviour of a Flow that the diff never mentions.

The fixture in this repository is the smallest honest illustration. Changing
`OrderService.calculateDiscount` touches four files. The blast radius reaches seven components
across three layers, including a Flow and an LWC that appear nowhere in the diff.

## What this does differently

Existing impact-analysis products — Elements.cloud, Gearset, Salto, Panaya — analyse a **connected
live org**. Salesforce's own `MetadataComponentDependency` API is still Beta, caps at 2,000 records
on the Tooling API, and cannot filter by component name.

ChangeImpact analyses the **repository**, at **diff time**, with **no org connection**:

1. **Before the merge, not after the deploy.** The analysis runs on a pull request and posts the
   blast radius as a comment, while the change is still cheap to reconsider.
2. **One graph across layers.** Apex → trigger → Flow XML → LWC → object → field, typed edges,
   every edge carrying the file and line it came from.
3. **Measured, not asserted.** A labelled fixture repository defines the true dependency graph by
   hand. Precision and recall are computed per relationship type and published here. Where the
   engine cannot resolve a reference it says so, and that is scored too.

## Design commitments

These are enforced by tests, not just stated.

- **Evidence before explanation.** Every finding links to a file, symbol, line or diff hunk. A
  claim without evidence is not shown.
- **The model never discovers dependencies.** Parsers and graph traversal are deterministic. The
  language model receives a bounded evidence bundle and explains it. It is asked for strict JSON,
  and every evidence id it returns is validated against the bundle it was given. Unsupported
  claims are rejected and the rejection rate is logged.
- **Honest uncertainty.** Dynamic Apex, unsupported metadata and ambiguous relationships are
  labelled `UNRESOLVED_DYNAMIC`, never promoted to confirmed. The `LegacyOrderJob` fixture exists
  to make this fail loudly if it regresses.
- **Works with the model switched off.** `CHANGEIMPACT_AI_PROVIDER=none` produces the full
  deterministic report. The AI layer is an explanation layer, not a dependency source.
- **No safe-to-deploy verdict.** The product reports risk factors and evidence. A person decides.

## Project layout

```
src/changeimpact/
  ingest/     repository discovery, safe file handling, Git snapshots
  parsers/    Apex tokenizer and parser, Flow XML, LWC JavaScript, object metadata
  graph/      typed dependency graph, traversal, path explanation
  impact/     base/head diff, changed symbols, breaking-change detection
  ai/         evidence bundling, schema-validated output, claim validation
  report/     release report assembly and export
fixtures/
  salesforce-demo/   the fixture project and its hand-written oracle
tests/
docs/decisions/      architecture decision records
```

## Setup

Python 3.11 or newer. Nothing else — no compiler, no Java, no Node, no Salesforce org.

```bash
python -m venv .venv
.venv/Scripts/activate      # macOS and Linux: source .venv/bin/activate
pip install -e ".[dev]"
pytest -q
```

## Notable decisions

- [ADR 0001 — How ChangeImpact parses Apex](docs/decisions/0001-apex-parsing-strategy.md).
  Apex is parsed by a hand-written tokenizer and recursive-descent parser in pure Python. Neither
  Salesforce tree-sitter grammar publishes a Python wheel, and compiling one requires a C
  toolchain; PMD requires Java. A pure-Python parser is the only option that installs identically
  everywhere, and it is the technical core of the project rather than glue.

## Scope and limits

Stated up front, because a tool that overstates its coverage is the thing this project is arguing
against.

- Static analysis cannot resolve runtime-constructed references. Those are reported as unresolved.
- Flow XML support covers a documented subset of elements, not the whole schema.
- Managed package internals are not present in a source repository and are represented as
  boundaries.
- Generated test scenarios are suggestions. They are never presented as executed tests.
- The reported accuracy applies to the fixture it was measured on. It is not a guarantee about
  any other repository.

## Licence

MIT.
