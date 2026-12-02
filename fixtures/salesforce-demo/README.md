# Demo fixture — a fictional retail order app

This is a small, deliberately wired Salesforce DX project. It serves two purposes at once: it is
the **test oracle** the engine is scored against, and it is the **demo dataset** shown in the
portfolio.

Nothing here is a real customer org. Every component exists to exercise one specific behaviour of
the analysis engine.

## What is in it

| Component | Type | Why it exists |
|---|---|---|
| `OrderService` | Apex class | The change epicentre. Holds `calculateDiscount`, the method every scenario revolves around |
| `OrderValidator` | Apex class | Referenced by the trigger; references the field that gets deleted |
| `OrderController` | Apex class | `@AuraEnabled` bridge between the LWC and `OrderService` |
| `OrderDiscountAction` | Apex class | `@InvocableMethod` bridge between the Flow and `OrderService` |
| `OrderTrigger` | Apex trigger | Highest fan-out component: calls both the validator and the service |
| `OrderServiceTest` | Apex test class | Must be classified as a test reference, not a production dependency |
| `LegacyOrderJob` | Apex class | **Negative case.** Every reference it makes is built at runtime |
| `orderSummary` | LWC bundle | Reaches `OrderService` only through `OrderController`, two hops away |
| `OrderApproval` | Flow | Reaches `OrderService` only through `OrderDiscountAction`, two hops away |
| `Order__c` + 4 fields | Custom object | Schema layer; `Legacy_Code__c` is deleted on the demo branch |

## The dependency web, in one picture

```
                       orderSummary (LWC)        OrderApproval (Flow)
                              |                          |
                    LWC_APEX_IMPORT              FLOW_APEX_ACTION
                              |                          |
                       OrderController          OrderDiscountAction
                              \                          /
                               \   APEX_METHOD_CALL     /
                                \                      /
   OrderTrigger ---------------> OrderService <------------- OrderServiceTest
        |         applyDiscounts        ^                      (TEST_REFERENCE)
        |                               |
        '--> OrderValidator             '- - - LegacyOrderJob
                   |                           (UNRESOLVED_DYNAMIC — dashed
                   |                            because Type.forName resolves
             Legacy_Code__c                     the name at runtime)
            (deleted on the branch)
```

The shape matters. A change to `OrderService` looks local in the diff, but the blast radius
crosses three layers and reaches a Flow and a Lightning web component that the diff never touches.
That is the whole argument for the product.

## The two revisions

| Ref | What it holds |
|---|---|
| `main` | The baseline. All line numbers in `expected_graph.json` refer to this revision |
| `feature/discount-cap` | The demo change |

The demo branch carries two independent changes:

1. **`calculateDiscount` gains a `Boolean applyCap` parameter** and now caps the result at
   `MAX_DISCOUNT`. All three Apex call sites in the repository are updated in the same commit, so
   the project still compiles and the tests still pass. This is the interesting case: the diff
   looks safe, review would likely wave it through, and yet the behaviour change propagates to a
   Flow and an LWC two hops downstream that nobody touched.
2. **`Legacy_Code__c` is deleted** while `OrderValidator` still references it. This is a plain
   broken reference, and it is the easy win the engine must not miss.

## The negative cases

A tool that invents a dependency is worse than one that admits it cannot see. Three cases enforce
that, recorded under `must_not_contain` in the oracle:

- `LegacyOrderJob` builds the class name from a string constant and resolves it with
  `Type.forName`. It also queries with `Database.query` on a SOQL string. An engine may report
  these, but only as `UNRESOLVED_DYNAMIC`. Reporting them as confirmed is scored as a failure.
- `orderSummary` must never gain a direct edge to `OrderService`. It reaches it through
  `OrderController`, and the path must be shown as two hops.
- `Schedulable` and other Salesforce standard types must not become graph nodes.

## The oracle

`expected_graph.json` is written and maintained **by hand**. It is never generated from the
engine's own output, because then it would only prove the engine agrees with itself.

It holds 14 nodes, 31 typed edges with evidence locations, the scoring rules, the forbidden edges,
and two labelled impact scenarios with their expected affected sets by depth.

`tests/test_fixture_oracle.py` guards the oracle itself: unique node ids, no self-edges, no
duplicate triples, every endpoint declared, every evidence location resolving to a real non-blank
line **at the base revision**, no scenario naming an unknown node, no component appearing at two
depths, and no edge both asserted and forbidden.

Run them with:

```bash
pytest tests/test_fixture_oracle.py -v
```
