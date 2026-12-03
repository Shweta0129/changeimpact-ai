/**
 * Shapes the Lightning web component receives.
 *
 * These mirror the fields of the engine's report.json rather than the whole
 * document. Keeping the Apex surface narrower than the JSON means a new key
 * on the Python side cannot break a deployed component, which matters because
 * the two halves are released independently.
 *
 * Every field is @AuraEnabled because Lightning will not serialise anything
 * that is not.
 */
public with sharing class ChangeImpactModels {
    /** The whole report, as the component consumes it. */
    public class ImpactReport {
        @AuraEnabled public String headline;
        @AuraEnabled public String baseLabel;
        @AuraEnabled public String headLabel;
        @AuraEnabled public String generatedAt;
        @AuraEnabled public Totals totals;
        @AuraEnabled public List<Finding> findings;
        @AuraEnabled public List<AffectedComponent> affected;
        @AuraEnabled public List<String> unresolved;
        @AuraEnabled public List<String> relatedTests;
        @AuraEnabled public List<String> limitations;

        public ImpactReport() {
            this.findings = new List<Finding>();
            this.affected = new List<AffectedComponent>();
            this.unresolved = new List<String>();
            this.relatedTests = new List<String>();
            this.limitations = new List<String>();
        }
    }

    public class Totals {
        @AuraEnabled public Integer changed;
        @AuraEnabled public Integer origins;
        @AuraEnabled public Integer affected;
        @AuraEnabled public Integer unresolved;
        @AuraEnabled public Integer findings;
        @AuraEnabled public Integer highSeverity;
        @AuraEnabled public Integer maxDepth;
    }

    public class Finding {
        @AuraEnabled public String category;
        @AuraEnabled public String severity;
        @AuraEnabled public String title;
        @AuraEnabled public String detail;
        @AuraEnabled public String componentId;
        @AuraEnabled public String evidence;
    }

    public class AffectedComponent {
        @AuraEnabled public String componentId;
        @AuraEnabled public Integer depth;
        @AuraEnabled public String explanation;
    }

    /**
     * Whether something the report names still exists in this org.
     *
     * The report describes a repository. An org is a different thing, and the
     * two drift. Saying which is which is the point of this type.
     */
    public class OrgCheck {
        @AuraEnabled public String componentId;
        @AuraEnabled public String status;
        @AuraEnabled public String detail;

        public OrgCheck(String componentId, String status, String detail) {
            this.componentId = componentId;
            this.status = status;
            this.detail = detail;
        }
    }
}
