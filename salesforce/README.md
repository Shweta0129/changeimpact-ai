# The Salesforce-native layer

A Lightning web component that shows the latest change impact report inside Salesforce,
and tells you where **this org disagrees with it**.

That second part is the reason this exists. The analysis engine reads a source repository.
An org is a different thing, and the two drift: a field deleted in a sandbox may still be
referenced in source, and a sandbox may be several releases behind `main`. The component
keeps the two apart and labels which is which, rather than presenting the repository's view
as though it were the org's.

## What is here

| | |
| --- | --- |
| `ChangeImpactService.cls` | Fetches the published report through a Named Credential, and answers schema questions about this org |
| `ChangeImpactModels.cls` | The `@AuraEnabled` shapes the component receives |
| `ChangeImpactServiceTest.cls` | 14 tests. Callouts mocked with `HttpCalloutMock`, parsing checked against a payload cut from a real `report.json` |
| `lwc/changeImpactReport` | The component. Findings, blast radius, unresolved references, tests, limitations |
| `namedCredentials/` | The endpoint, so no URL is written into Apex |
| `permissionsets/` | Read-only access to the two Apex entry points, and nothing else |

## Two deliberate choices

**No endpoint in Apex.** The report URL lives in a Named Credential. There is no secret to
protect — the report is a public static file — but putting the endpoint in Setup means
pointing this at a different environment is a configuration change rather than a deployment,
and the Apex has no URL in it to go stale.

**Parsing is untyped.** `JSON.deserializeUntyped`, not a typed `JSON.deserialize`. The Python
engine and this org are released independently, so a key added on one side must not break the
other. Reading what is present and ignoring the rest is what makes that safe, and a test
covers a report with every optional section missing.

## Deploying it

You need a Salesforce org. A Developer Edition is free and permanent.

**1. Create one** at <https://developer.salesforce.com/signup>. Set your own password and
complete the email verification — do not let anyone else do that part for you.

**2. Authorise the CLI.** This opens a browser and asks you to log in:

```bash
sf org login web --alias changeimpact --set-default
```

**3. Deploy.**

```bash
cd salesforce
sf project deploy start --source-dir force-app
```

**4. Run the Apex tests in the org.**

```bash
sf apex run test --class-names ChangeImpactServiceTest --result-format human --wait 10
```

**5. Allow the callout.** In Setup → Security → Remote Site Settings, add
`https://shweta0129.github.io`. A Named Credential still needs the host allowed.

**6. Assign the permission set** and put the component on a page:

```bash
sf org assign permset --name ChangeImpact_User
```

Then Setup → Lightning App Builder → edit any App or Home page and drag
**Change Impact Report** onto it.

## What it will show

With the demo report published, the component shows the findings and the blast radius, and
then — because a fresh Developer Edition has no `Order__c` object — a warning that every
schema component the report names is missing from this org.

That is the feature working, not a failure. The report describes a repository that this org
has never had deployed to it, and the component says so instead of rendering a tidy page
that implies otherwise.

## What it does not do

- It does not run the analysis. That happens outside Salesforce, against a repository.
- It does not deploy anything or change any data. Both Apex entry points are read-only.
- Schema verification uses `Schema.getGlobalDescribe`, so it covers objects and fields.
  Apex classes, triggers, Flows and components would need the Tooling API, and the component
  says `NOT_CHECKED` for those rather than guessing.
