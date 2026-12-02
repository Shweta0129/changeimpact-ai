# ADR 0002 — Visual language and how the demo is delivered

**Status:** Accepted
**Date:** 2 December 2026

## Context

Two requirements shaped this decision, both set by the project owner.

The interface must not look like the default output of an AI coding assistant. That default is
recognisable and it is everywhere: a Tailwind grid of rounded cards, indigo-to-violet gradients,
Inter at three weights, soft drop shadows, emoji section icons and a centred hero. A portfolio
piece that looks like that is read as generated, whatever the engineering underneath.

The project must also have something genuinely live that a portfolio visitor can open, and it
must cost nothing to run.

## Decision 1 — Visual language: editorial report

The console is styled as a printed engineering assessment. Serif headlines, a strong typographic
hierarchy carrying the structure instead of boxes, wide horizontal rules, dense tabular data,
numbered sections, and generous margins.

Constraints that follow, and that hold everywhere in the interface:

- Hand-written CSS. No utility-class framework and no component library.
- No gradients, no drop shadows, no rounded corners beyond 2px.
- Colour is used for meaning only: the risk signal and the unresolved marker. Everything else is
  ink on paper, inverted for dark mode.
- Type does the work. Section numbers, rules and whitespace create hierarchy; cards do not.
- The dependency graph is drawn as a schematic with right-angle edges, not as a force-directed
  bubble cloud. A force layout looks impressive in a screenshot and tells a reader nothing.

Two alternatives were considered and rejected: a drafting-blueprint language, which fit the
subject well but reads as a stylistic gimmick once applied to prose and tables; and a dark
forensic-terminal language, which is dense and attractive but is itself becoming a developer-tool
cliché and reads poorly in a portfolio screenshot.

The editorial direction was chosen because it is rare in developer tooling, it suits a product
whose output genuinely is a written assessment with evidence, and it is the least likely of the
three to be mistaken for generated work.

## Decision 2 — Delivery: a static console plus a live pull-request bot

Both, because they prove different things.

**A static console on GitHub Pages.** A continuous integration job runs the real engine against
the fixture on every push and writes its output to a JSON file that the site reads. The page is
therefore always showing genuine engine output rather than mock data, while remaining a static
site with no server, no database and no free tier that sleeps.

**A GitHub Action that comments on pull requests.** It runs the engine on the diff and posts the
blast radius, its evidence and the recommended tests as a comment. Pull requests are opened
against the fixture on purpose so a visitor can read a real bot comment on a real thread.

### Why not host the API

A hosted FastAPI service would let visitors analyse their own repository. Every free tier that
would carry it either sleeps between requests, expires, or requires a card on file. A demo that
is asleep when someone opens it is worse than no demo. The API still exists and still runs
locally; it is simply not the thing the portfolio depends on.

### Consequences

- The engine must be able to run headless in CI and emit a complete JSON report. That is a
  constraint on the report module and it is a good one.
- The static console cannot accept an uploaded repository. It presents prepared analyses of the
  fixture and any other public Salesforce repositories added later.
- Nothing in the delivery path costs money, and nothing depends on a free tier that can be
  withdrawn, beyond GitHub itself.
- Anything the site claims about accuracy must come from the same CI run that produced the data
  on the page, so the numbers cannot drift from the engine.
