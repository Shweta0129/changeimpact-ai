/**
 * Brings a ChangeImpact report into Salesforce, and checks it against the org.
 *
 * The analysis runs outside Salesforce, against a source repository. This
 * class does two things the analysis cannot: it fetches the published report
 * through a Named Credential, and it asks the org whether the schema the
 * report talks about actually exists here.
 *
 * That second part is the useful half. A report says OrderValidator reads
 * Order__c.Legacy_Code__c. Whether that field exists is a question only an
 * org can answer, and the answer differs between sandboxes. The component
 * shows both, labelled, rather than implying the repository and the org
 * agree.
 */
public with sharing class ChangeImpactService {
    /** Configured in Setup, so no endpoint or credential is written in Apex. */
    @TestVisible
    private static final String NAMED_CREDENTIAL = 'callout:ChangeImpact_Report';

    @TestVisible
    private static final String REPORT_PATH = '/changeimpact-ai/report.json';

    @TestVisible
    private static final Integer TIMEOUT_MS = 20000;

    public class ChangeImpactException extends Exception {}

    /**
     * Fetch the most recently published report.
     *
     * Cacheable so a Lightning page can wire it without a user action. The
     * report changes only when the pipeline republishes it, so a stale read
     * of a few minutes costs nothing and saves a callout per page view.
     */
    @AuraEnabled(cacheable=true)
    public static ChangeImpactModels.ImpactReport getLatestReport() {
        HttpRequest request = new HttpRequest();
        request.setEndpoint(NAMED_CREDENTIAL + REPORT_PATH);
        request.setMethod('GET');
        request.setTimeout(TIMEOUT_MS);
        request.setHeader('Accept', 'application/json');

        HttpResponse response;
        try {
            response = new Http().send(request);
        } catch (System.CalloutException e) {
            // A Lightning component shows this string to a user, so it has to
            // say what to do rather than echo a stack trace.
            throw new AuraHandledException(
                'Could not reach the report service. Check that the ' +
                'ChangeImpact_Report named credential exists and that its ' +
                'endpoint is in Remote Site Settings. ' + e.getMessage()
            );
        }

        if (response.getStatusCode() != 200) {
            throw new AuraHandledException(
                'The report service returned HTTP ' + response.getStatusCode() +
                '. No report was published at ' + REPORT_PATH + '.'
            );
        }

        try {
            return parseReport(response.getBody());
        } catch (Exception e) {
            throw new AuraHandledException(
                'The report could not be read: ' + e.getMessage()
            );
        }
    }

    /**
     * Parse the engine's JSON into the shapes the component expects.
     *
     * Deliberately untyped. The engine and this org are deployed separately,
     * so a key added on one side must not break the other; reading what is
     * present and ignoring the rest is what makes that safe.
     */
    @TestVisible
    private static ChangeImpactModels.ImpactReport parseReport(String body) {
        Map<String, Object> raw = (Map<String, Object>) JSON.deserializeUntyped(body);
        ChangeImpactModels.ImpactReport report = new ChangeImpactModels.ImpactReport();

        report.headline = str(raw.get('headline'));

        Map<String, Object> provenance = asMap(raw.get('provenance'));
        report.baseLabel = str(provenance.get('base'));
        report.headLabel = str(provenance.get('head'));
        report.generatedAt = str(provenance.get('generated_at'));

        report.totals = readTotals(asMap(raw.get('totals')));
        report.findings = readFindings(asList(raw.get('findings')));

        Map<String, Object> impact = asMap(raw.get('impact'));
        report.affected = readAffected(asList(impact.get('affected')));
        for (Object item : asList(impact.get('unresolved'))) {
            report.unresolved.add(str(asMap(item).get('component_id')));
        }

        for (Object item : asList(raw.get('related_tests'))) {
            report.relatedTests.add(str(item));
        }
        for (Object item : asList(raw.get('limitations'))) {
            report.limitations.add(str(item));
        }
        return report;
    }

    private static ChangeImpactModels.Totals readTotals(Map<String, Object> raw) {
        ChangeImpactModels.Totals totals = new ChangeImpactModels.Totals();
        totals.changed = num(raw.get('changed'));
        totals.origins = num(raw.get('origins'));
        totals.affected = num(raw.get('affected'));
        totals.unresolved = num(raw.get('unresolved'));
        totals.findings = num(raw.get('findings'));
        totals.highSeverity = num(raw.get('high_severity'));
        totals.maxDepth = num(raw.get('max_depth'));
        return totals;
    }

    private static List<ChangeImpactModels.Finding> readFindings(List<Object> items) {
        List<ChangeImpactModels.Finding> findings = new List<ChangeImpactModels.Finding>();
        for (Object item : items) {
            Map<String, Object> raw = asMap(item);
            ChangeImpactModels.Finding finding = new ChangeImpactModels.Finding();
            finding.category = str(raw.get('category'));
            finding.severity = str(raw.get('severity'));
            finding.title = str(raw.get('title'));
            finding.detail = str(raw.get('detail'));
            finding.componentId = str(raw.get('component_id'));
            finding.evidence = firstEvidence(asList(raw.get('evidence')));
            findings.add(finding);
        }
        return findings;
    }

    private static List<ChangeImpactModels.AffectedComponent> readAffected(List<Object> items) {
        List<ChangeImpactModels.AffectedComponent> affected =
            new List<ChangeImpactModels.AffectedComponent>();
        for (Object item : items) {
            Map<String, Object> raw = asMap(item);
            ChangeImpactModels.AffectedComponent entry =
                new ChangeImpactModels.AffectedComponent();
            entry.componentId = str(raw.get('component_id'));
            entry.depth = num(raw.get('depth'));
            entry.explanation = str(raw.get('explanation'));
            affected.add(entry);
        }
        return affected;
    }

    private static String firstEvidence(List<Object> items) {
        if (items.isEmpty()) {
            return null;
        }
        Map<String, Object> location = asMap(items[0]);
        String file = str(location.get('file'));
        if (String.isBlank(file)) {
            return null;
        }
        List<String> parts = file.split('/');
        return parts[parts.size() - 1] + ':' + str(location.get('line'));
    }

    // -- org verification ---------------------------------------------------

    /**
     * Ask this org whether the components a report names exist here.
     *
     * Only schema is checked, because schema is what Apex can inspect without
     * the Tooling API. A missing field is the case worth catching: the report
     * found a reference to it in source, and the org says it is not there.
     */
    @AuraEnabled(cacheable=true)
    public static List<ChangeImpactModels.OrgCheck> verifyAgainstOrg(List<String> componentIds) {
        List<ChangeImpactModels.OrgCheck> checks = new List<ChangeImpactModels.OrgCheck>();
        if (componentIds == null) {
            return checks;
        }

        for (String componentId : componentIds) {
            if (String.isBlank(componentId)) {
                continue;
            }
            List<String> parts = componentId.split(':', 2);
            String kind = parts[0];
            String name = parts.size() > 1 ? parts[1] : '';

            if (kind == 'CustomObject') {
                checks.add(checkObject(componentId, name));
            } else if (kind == 'CustomField') {
                checks.add(checkField(componentId, name));
            } else {
                checks.add(new ChangeImpactModels.OrgCheck(
                    componentId,
                    'NOT_CHECKED',
                    'Only objects and fields can be verified from Apex without the Tooling API.'
                ));
            }
        }
        return checks;
    }

    private static ChangeImpactModels.OrgCheck checkObject(String componentId, String name) {
        Schema.SObjectType objectType = Schema.getGlobalDescribe().get(name);
        if (objectType == null) {
            return new ChangeImpactModels.OrgCheck(
                componentId, 'MISSING', 'No object named ' + name + ' exists in this org.'
            );
        }
        return new ChangeImpactModels.OrgCheck(componentId, 'PRESENT', 'Object exists.');
    }

    private static ChangeImpactModels.OrgCheck checkField(String componentId, String name) {
        List<String> pieces = name.split('\\.');
        if (pieces.size() != 2) {
            return new ChangeImpactModels.OrgCheck(
                componentId, 'NOT_CHECKED', 'Field names are expected as Object.Field.'
            );
        }

        Schema.SObjectType objectType = Schema.getGlobalDescribe().get(pieces[0]);
        if (objectType == null) {
            return new ChangeImpactModels.OrgCheck(
                componentId, 'MISSING', 'The object ' + pieces[0] + ' does not exist here.'
            );
        }

        Map<String, Schema.SObjectField> fields = objectType.getDescribe().fields.getMap();
        if (!fields.containsKey(pieces[1].toLowerCase())) {
            return new ChangeImpactModels.OrgCheck(
                componentId,
                'MISSING',
                'The report references this field, but it does not exist in this org.'
            );
        }

        Schema.DescribeFieldResult field = fields.get(pieces[1].toLowerCase()).getDescribe();
        if (!field.isAccessible()) {
            return new ChangeImpactModels.OrgCheck(
                componentId,
                'NO_ACCESS',
                'The field exists but the running user cannot see it.'
            );
        }
        return new ChangeImpactModels.OrgCheck(
            componentId, 'PRESENT', 'Field exists as ' + field.getType() + '.'
        );
    }

    // -- small helpers ------------------------------------------------------

    private static Map<String, Object> asMap(Object value) {
        return value == null
            ? new Map<String, Object>()
            : (Map<String, Object>) value;
    }

    private static List<Object> asList(Object value) {
        return value == null ? new List<Object>() : (List<Object>) value;
    }

    private static String str(Object value) {
        return value == null ? null : String.valueOf(value);
    }

    private static Integer num(Object value) {
        return value == null ? 0 : Integer.valueOf(value);
    }
}
