# ChangeImpact

**Repository-native change impact analysis for Salesforce.**

Reads a Salesforce DX repository and a Git diff, builds a typed cross-layer dependency graph, and
reports what a change can reach — with the source evidence for every claim, at pull-request time,
without connecting to a Salesforce org.

**[Try it in your browser →](https://shweta0129.github.io/changeimpact-ai/)** Edit Apex, press
Analyse, watch the blast radius change. The analyser runs client side, so nothing you paste is
uploaded anywhere.

> **Status: in development.** Phases 1–6 of 8 are complete, plus the browser playground. Still to
> come: the optional Salesforce org deployment and the portfolio packaging.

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

## Measured accuracy

Scored by `changeimpact evaluate` against [the hand-written oracle](fixtures/salesforce-demo/expected_graph.json),
which lists every dependency edge in the fixture with its evidence lines. An edge counts as
correct only when its source, target, relationship type **and confidence** all match; reporting a
runtime-resolved reference as confirmed is scored as wrong, not as a near miss.

| Relationship type | Expected | Reported | Precision | Recall |
| --- | ---: | ---: | ---: | ---: |
| APEX_FIELD_REFERENCE | 10 | 10 | 1.00 | 1.00 |
| APEX_METHOD_CALL | 4 | 4 | 1.00 | 1.00 |
| APEX_OBJECT_REFERENCE | 4 | 4 | 1.00 | 1.00 |
| APEX_TYPE_REFERENCE | 1 | 1 | 1.00 | 1.00 |
| FIELD_OF_OBJECT | 4 | 4 | 1.00 | 1.00 |
| FLOW_APEX_ACTION | 1 | 1 | 1.00 | 1.00 |
| FLOW_FIELD_REFERENCE | 3 | 3 | 1.00 | 1.00 |
| FLOW_TRIGGER_OBJECT | 1 | 1 | 1.00 | 1.00 |
| LWC_APEX_IMPORT | 1 | 1 | 1.00 | 1.00 |
| LWC_SCHEMA_FIELD_REFERENCE | 1 | 1 | 1.00 | 1.00 |
| LWC_SCHEMA_OBJECT_REFERENCE | 1 | 1 | 1.00 | 1.00 |
| TEST_REFERENCE | 1 | 1 | 1.00 | 1.00 |
| TRIGGER_ON_OBJECT | 1 | 1 | 1.00 | 1.00 |
| **All relationships** | **33** | **33** | **1.00** | **1.00** |

Nodes: 14 of 14 found, 0 invented. Forbidden edges produced: 0. Both labelled impact scenarios
reproduce their expected affected set, at the expected depth, exactly.

### What these numbers do not mean

They are the most over-interpretable thing in this repository, so read the limits first.

- **The fixture has 14 components.** A real org has thousands. Nothing here predicts behaviour at
  that scale, and the honest expectation is that precision and recall both fall on real code.
- **The same author wrote the oracle and the engine.** Independent ground truth would be stronger
  evidence. The mitigation is that the oracle was written first, before any engine code existed,
  and is committed separately; where the engine later found something the oracle lacked, the
  oracle was amended with a `note` saying what was added and why, rather than silently.
- **The fixture was built to exercise the features the engine has.** It contains the cross-layer
  relationships, the dynamic references and the deletion case the engine handles. It does not
  contain managed packages, platform events, permission-set references, Aura, relationship-path
  field access, or the dozen Flow element types nobody has implemented yet.
- **A perfect score means the engine agrees with one labelled repository.** It is a regression
  guard, not a general accuracy claim.

The number worth watching is what happens when these are run against a public Salesforce
repository the oracle's author did not design. That is not done yet, and the table will say so
when it is.

Reproduce the table with:

```bash
changeimpact evaluate . --oracle fixtures/salesforce-demo/expected_graph.json --subpath fixtures/salesforce-demo --markdown
```

## What it reports

Running the demo change through `changeimpact impact`:

```
CHANGED
  ApexClass:OrderController
  ApexClass:OrderDiscountAction
  ApexClass:OrderService (origin)
  ApexClass:OrderServiceTest
  CustomField:Order__c.Legacy_Code__c (origin)

FINDINGS
  [high] Public method signature changed
  [high] Reference to a deleted component
  [medium] Public method body changed
  [medium] Affected components with no referencing test

AFFECTED
  depth 2
    LwcBundle:orderSummary
        LwcBundle:orderSummary --LWC_APEX_IMPORT.getOrderSummary--> ApexClass:OrderController
        --APEX_METHOD_CALL.calculateDiscount--> ApexClass:OrderService

UNRESOLVED (reachable only through a runtime-resolved reference)
  ApexClass:LegacyOrderJob
```

Five files changed; two of them caused anything. The distinction matters: a class whose call
sites were updated to match someone else's new signature is changed, but it is not the cause, and
treating it as one would report its own consumers as affected and bury the real finding.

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

## How the AI layer is kept honest

The model explains the analysis. It cannot extend it, and it is off by default.

**It only ever sees a bounded evidence bundle.** Not the repository — a list of findings,
dependency paths and changed declarations, each anchored to a single trimmed source line. Every
item carries an identifier such as `E-007`. Snippets are redacted for credentials before they are
added, unconditionally rather than as an option someone can forget. Caps on evidence items and
paths are enforced, and when one bites the report says what the model was not shown.

**Every material claim must cite an identifier from that bundle**, and every citation is checked
back against it. There are three ways a claim fails, and all three drop it from the report:

| The model does this | What happens |
| --- | --- |
| Cites `E-999` when the bundle ends at `E-024` | Claim removed, counted as unsupported |
| Names `ApexClass:PhantomService`, which is not a component | Claim removed |
| Cites nothing at all | Refused by the schema before parsing completes |

The **unsupported-claim rate** is published next to the explanation. A model that invents one
claim in five is something a reader needs in order to weigh the other four.

**The summary is prose, so it cannot be citation-checked.** Instead it is scanned for
Salesforce-shaped names — `Ghost__c`, or multi-hump camel case like `PhantomService` — that the
bundle never mentioned, and any it finds are flagged as unverified. This is a weaker signal than
citation checking and is labelled as such rather than used to reject anything.

**The schema has no field in which a test could be claimed as executed.** Recommended tests are
suggestions by construction, not by instruction.

**Failure degrades rather than propagates.** Malformed JSON is retried once with the error quoted
back; an unreachable provider, an invalid key or an unparseable reply all leave the deterministic
report untouched and say why there is no explanation.

Run it with `--ai`, after setting a provider in `.env`. `ollama` runs a model on your own machine
for nothing and sends no data anywhere; `anthropic` and `openai` are hosted and need a key. With
no provider configured the command still works and prints the deterministic report alone.

## The playground

The whole analyser runs inside the visitor's browser through Pyodide. No server, no cold start,
no free tier to expire, and no code leaving the machine — which matters for a tool whose input is
proprietary Apex.

That is only possible because of a decision made for an unrelated reason. [ADR 0001](docs/decisions/0001-apex-parsing-strategy.md)
chose a hand-written Apex parser after finding no Python tree-sitter wheel and no C compiler; the
consequence is an engine whose only dependency is `networkx`, which is pure Python. A test
(`test_the_engine_imports_without_compiled_dependencies`) fails the build if anything compiled
creeps back into the analysis import graph.

Four presets show the distinctions the engine draws:

| Preset | What the analysis says |
| --- | --- |
| Change a method signature | 1 high-severity finding, **6 components affected**, 2 hops |
| Delete a field | Broken reference, with the line still reading it |
| Add a dynamic reference | Reported as unresolved, never as confirmed |
| Change a message string | A finding, but **0 affected** — the declaration did not change |

The last two are the point. A body-only edit is reported without starting a blast radius, and a
class name built at runtime is never presented as a fact.

## Outputs

One analysis, three renderings. None of them computes anything, so a fact absent from the
analysis cannot appear in any of them.

| | What it is | Where it runs |
| --- | --- | --- |
| **Console** | A self-contained HTML page: no scripts, no external requests, light and dark. Regenerated from the real engine by CI on every push | GitHub Pages |
| **Pull-request comment** | Findings, blast radius with per-hop paths, and evidence linked to the exact line. Updates its own comment instead of stacking | GitHub Actions |
| **JSON** | The whole report, for anything downstream | Anywhere |

```bash
changeimpact report . --base main --head feature/discount-cap   --subpath fixtures/salesforce-demo --out-dir out   --repository-url https://github.com/OWNER/REPO
```

The HTTP API (`uvicorn changeimpact.api:app`) is for local use. It refuses every analysis
request until `CHANGEIMPACT_API_ROOT` names a directory, and then resolves every client-supplied
path and rejects anything outside it — an endpoint that takes a filesystem path is a traversal
hole otherwise. ADR 0002 records why the published demo is a static page and a bot rather than a
hosted service: every free tier that would carry an API either sleeps or expires, and a demo that
is asleep when someone opens it is worse than no demo.

## Inside Salesforce

[`salesforce/`](salesforce/README.md) is a second Salesforce DX project: a Lightning web
component that shows the latest report in an org, backed by Apex that fetches it through a
Named Credential. Fourteen Apex tests, callouts mocked.

Its useful half is not the display. The component asks the org, through
`Schema.getGlobalDescribe`, whether the schema the report names actually exists there — and
reports the disagreements. A report describes a repository; an org is a different thing, and
they drift. Nothing else in this project can answer that question, because only an org knows.

## Project layout

```
src/changeimpact/
  ingest/     repository discovery, safe file handling, Git snapshots
  parsers/    Apex tokenizer and parser, Flow XML, LWC JavaScript, object metadata
  graph/      typed dependency graph, traversal, path explanation
  impact/     base/head diff, changed symbols, breaking-change detection
  ai/         redaction, evidence bundling, schema-validated output, claim validation
  report/     release report assembly, Markdown and the HTML console
  api/        a small local HTTP interface
  playground.py  in-memory analysis, the entry point the browser calls
salesforce/   a Salesforce DX project: Apex and an LWC for viewing reports in an org
web/          the browser playground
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
