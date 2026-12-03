/**
 * Tests for the report service.
 *
 * Callouts are mocked, as Apex requires. The parsing tests use a payload cut
 * from a real report.json rather than something invented, so a change to the
 * engine's output shape shows up here as a failure instead of as an empty
 * component in production.
 */
@IsTest
private class ChangeImpactServiceTest {
    /** Trimmed from an actual published report. */
    private static final String SAMPLE_REPORT =
        '{' +
        '"provenance":{"base":"main","head":"feature/discount-cap",' +
        '"generated_at":"2026-12-03T13:51:20+00:00","parser_version":"1"},' +
        '"headline":"5 component(s) changed, 7 downstream component(s) affected.",' +
        '"totals":{"changed":5,"origins":2,"affected":7,"unresolved":1,' +
        '"findings":7,"high_severity":2,"related_tests":1,"max_depth":2},' +
        '"findings":[{"category":"BROKEN_REFERENCE","severity":"high",' +
        '"title":"Reference to a deleted component",' +
        '"detail":"OrderValidator still references Legacy_Code__c.",' +
        '"component_id":"ApexClass:OrderValidator","symbol":null,' +
        '"evidence":[{"file":"force-app/main/default/classes/OrderValidator.cls",' +
        '"line":12,"column":1}]}],' +
        '"impact":{"origins":["ApexClass:OrderService"],"max_depth":5,' +
        '"truncated":false,"by_depth":{"1":["ApexTrigger:OrderTrigger"]},' +
        '"affected":[{"component_id":"ApexTrigger:OrderTrigger","depth":1,' +
        '"explanation":"OrderTrigger --APEX_METHOD_CALL--> OrderService","edges":[]}],' +
        '"unresolved":[{"component_id":"ApexClass:LegacyOrderJob","depth":1,' +
        '"explanation":"dynamic","edges":[]}]},' +
        '"related_tests":["ApexClass:OrderServiceTest"],' +
        '"limitations":["Only this repository is analysed."]' +
        '}';

    private class ReportMock implements HttpCalloutMock {
        private Integer status;
        private String body;

        ReportMock(Integer status, String body) {
            this.status = status;
            this.body = body;
        }

        public HttpResponse respond(HttpRequest request) {
            System.assert(
                request.getEndpoint().startsWith('callout:ChangeImpact_Report'),
                'The endpoint must come from the named credential, not from Apex'
            );
            HttpResponse response = new HttpResponse();
            response.setStatusCode(status);
            response.setBody(body);
            return response;
        }
    }

    private class FailingMock implements HttpCalloutMock {
        public HttpResponse respond(HttpRequest request) {
            throw new System.CalloutException('Unable to reach the host');
        }
    }

    // -- fetching -----------------------------------------------------------

    @IsTest
    static void parsesAPublishedReport() {
        Test.setMock(HttpCalloutMock.class, new ReportMock(200, SAMPLE_REPORT));

        Test.startTest();
        ChangeImpactModels.ImpactReport report = ChangeImpactService.getLatestReport();
        Test.stopTest();

        System.assertEquals('main', report.baseLabel, 'base revision');
        System.assertEquals('feature/discount-cap', report.headLabel, 'head revision');
        System.assertEquals(5, report.totals.changed, 'changed components');
        System.assertEquals(2, report.totals.highSeverity, 'high severity findings');
        System.assertEquals(1, report.findings.size(), 'findings parsed');
        System.assertEquals('high', report.findings[0].severity);
        System.assertEquals(
            'OrderValidator.cls:12',
            report.findings[0].evidence,
            'evidence is shortened to a file name and line'
        );
    }

    @IsTest
    static void parsesTheBlastRadiusAndItsUnresolvedComponents() {
        Test.setMock(HttpCalloutMock.class, new ReportMock(200, SAMPLE_REPORT));

        Test.startTest();
        ChangeImpactModels.ImpactReport report = ChangeImpactService.getLatestReport();
        Test.stopTest();

        System.assertEquals(1, report.affected.size(), 'affected components');
        System.assertEquals('ApexTrigger:OrderTrigger', report.affected[0].componentId);
        System.assertEquals(1, report.affected[0].depth);

        System.assertEquals(1, report.unresolved.size(), 'unresolved kept separate');
        System.assertEquals('ApexClass:LegacyOrderJob', report.unresolved[0]);
    }

    @IsTest
    static void keepsTestsAndLimitations() {
        Test.setMock(HttpCalloutMock.class, new ReportMock(200, SAMPLE_REPORT));

        Test.startTest();
        ChangeImpactModels.ImpactReport report = ChangeImpactService.getLatestReport();
        Test.stopTest();

        System.assertEquals(1, report.relatedTests.size());
        System.assert(
            report.limitations[0].contains('Only this repository'),
            'limitations survive into the component'
        );
    }

    @IsTest
    static void aMissingReportIsReportedNotSwallowed() {
        Test.setMock(HttpCalloutMock.class, new ReportMock(404, 'Not Found'));

        Test.startTest();
        Boolean threw = false;
        try {
            ChangeImpactService.getLatestReport();
        } catch (AuraHandledException e) {
            threw = true;
        }
        Test.stopTest();

        System.assert(threw, 'an HTTP 404 must surface to the component');
    }

    @IsTest
    static void anUnreachableServiceIsReported() {
        Test.setMock(HttpCalloutMock.class, new FailingMock());

        Test.startTest();
        Boolean threw = false;
        try {
            ChangeImpactService.getLatestReport();
        } catch (AuraHandledException e) {
            threw = true;
        }
        Test.stopTest();

        System.assert(threw, 'a callout failure must surface to the component');
    }

    @IsTest
    static void malformedJsonDoesNotLeakAParserError() {
        Test.setMock(HttpCalloutMock.class, new ReportMock(200, '{ not json'));

        Test.startTest();
        Boolean threw = false;
        try {
            ChangeImpactService.getLatestReport();
        } catch (AuraHandledException e) {
            threw = true;
        }
        Test.stopTest();

        System.assert(threw, 'unreadable JSON must surface as a handled error');
    }

    @IsTest
    static void aReportWithNoFindingsStillParses() {
        String empty =
            '{"headline":"No components differ.","provenance":{},"totals":{},' +
            '"findings":[],"impact":{"affected":[],"unresolved":[]},' +
            '"related_tests":[],"limitations":[]}';
        Test.setMock(HttpCalloutMock.class, new ReportMock(200, empty));

        Test.startTest();
        ChangeImpactModels.ImpactReport report = ChangeImpactService.getLatestReport();
        Test.stopTest();

        System.assertEquals(0, report.findings.size());
        System.assertEquals(0, report.totals.changed, 'absent totals read as zero');
    }

    // -- org verification ---------------------------------------------------

    @IsTest
    static void aStandardObjectIsFoundInTheOrg() {
        List<ChangeImpactModels.OrgCheck> checks =
            ChangeImpactService.verifyAgainstOrg(new List<String>{ 'CustomObject:Account' });

        System.assertEquals(1, checks.size());
        System.assertEquals('PRESENT', checks[0].status);
    }

    @IsTest
    static void anObjectThatDoesNotExistIsReportedMissing() {
        List<ChangeImpactModels.OrgCheck> checks =
            ChangeImpactService.verifyAgainstOrg(new List<String>{ 'CustomObject:Nope__c' });

        System.assertEquals('MISSING', checks[0].status);
    }

    @IsTest
    static void aFieldThatExistsIsConfirmed() {
        List<ChangeImpactModels.OrgCheck> checks =
            ChangeImpactService.verifyAgainstOrg(new List<String>{ 'CustomField:Account.Name' });

        System.assertEquals('PRESENT', checks[0].status);
    }

    @IsTest
    static void aDeletedFieldIsTheCaseThisExistsToCatch() {
        List<ChangeImpactModels.OrgCheck> checks = ChangeImpactService.verifyAgainstOrg(
            new List<String>{ 'CustomField:Account.Legacy_Code__c' }
        );

        System.assertEquals('MISSING', checks[0].status);
        System.assert(
            checks[0].detail.contains('does not exist in this org'),
            'the message has to say which side is missing it'
        );
    }

    @IsTest
    static void aFieldOnAnAbsentObjectSaysSo() {
        List<ChangeImpactModels.OrgCheck> checks = ChangeImpactService.verifyAgainstOrg(
            new List<String>{ 'CustomField:Nope__c.Thing__c' }
        );

        System.assertEquals('MISSING', checks[0].status);
        System.assert(checks[0].detail.contains('Nope__c'));
    }

    @IsTest
    static void apexComponentsAreNotCheckedAndSayWhy() {
        List<ChangeImpactModels.OrgCheck> checks =
            ChangeImpactService.verifyAgainstOrg(new List<String>{ 'ApexClass:OrderService' });

        System.assertEquals('NOT_CHECKED', checks[0].status);
        System.assert(checks[0].detail.contains('Tooling API'));
    }

    @IsTest
    static void malformedFieldNamesAreNotGuessedAt() {
        List<ChangeImpactModels.OrgCheck> checks =
            ChangeImpactService.verifyAgainstOrg(new List<String>{ 'CustomField:JustOneName' });

        System.assertEquals('NOT_CHECKED', checks[0].status);
    }

    @IsTest
    static void emptyInputIsHandled() {
        System.assertEquals(0, ChangeImpactService.verifyAgainstOrg(null).size());
        System.assertEquals(
            0,
            ChangeImpactService.verifyAgainstOrg(new List<String>{ '', null }).size()
        );
    }
}
