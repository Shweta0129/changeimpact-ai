import { LightningElement, wire, track } from 'lwc';
import getLatestReport from '@salesforce/apex/ChangeImpactService.getLatestReport';
import verifyAgainstOrg from '@salesforce/apex/ChangeImpactService.verifyAgainstOrg';

/**
 * Shows the latest change impact report inside Salesforce, and says where
 * this org disagrees with it.
 *
 * The report describes a source repository. This org is a different thing,
 * and they drift: a field deleted here may still be referenced in source, or
 * a sandbox may be behind main. The component keeps the two clearly apart
 * rather than presenting the repository's view as the org's.
 */
export default class ChangeImpactReport extends LightningElement {
    @track report;
    @track orgChecks = [];
    error;
    loading = true;
    verifying = false;

    @wire(getLatestReport)
    wiredReport({ data, error }) {
        this.loading = false;
        if (data) {
            this.report = data;
            this.error = undefined;
            this.checkAgainstOrg(data);
        } else if (error) {
            // A wired Apex error arrives nested; the useful sentence is the
            // one the service wrote, not the wrapper around it.
            this.error = error.body?.message || error.message || 'The report could not be loaded.';
            this.report = undefined;
        }
    }

    /** Ask the org about every schema component the report mentions. */
    async checkAgainstOrg(report) {
        const ids = new Set();
        for (const finding of report.findings || []) {
            if (this.isSchema(finding.componentId)) ids.add(finding.componentId);
        }
        for (const entry of report.affected || []) {
            if (this.isSchema(entry.componentId)) ids.add(entry.componentId);
        }
        if (!ids.size) return;

        this.verifying = true;
        try {
            this.orgChecks = await verifyAgainstOrg({ componentIds: [...ids] });
        } catch (e) {
            // Verification is additional information. Losing it must not
            // take the report down with it.
            this.orgChecks = [];
        } finally {
            this.verifying = false;
        }
    }

    isSchema(componentId) {
        return (
            typeof componentId === 'string' &&
            (componentId.startsWith('CustomField:') || componentId.startsWith('CustomObject:'))
        );
    }

    get hasReport() {
        return Boolean(this.report);
    }

    get hasFindings() {
        return Boolean(this.report?.findings?.length);
    }

    get hasAffected() {
        return Boolean(this.report?.affected?.length);
    }

    get hasUnresolved() {
        return Boolean(this.report?.unresolved?.length);
    }

    get headerTitle() {
        if (!this.report) return 'Change impact';
        return `Change impact · ${this.report.baseLabel} → ${this.report.headLabel}`;
    }

    /** Findings with a severity-appropriate badge class for the template. */
    get decoratedFindings() {
        return (this.report?.findings || []).map((finding) => ({
            ...finding,
            key: `${finding.componentId}-${finding.title}`,
            badgeClass:
                finding.severity === 'high'
                    ? 'slds-badge slds-theme_error'
                    : finding.severity === 'medium'
                      ? 'slds-badge slds-theme_warning'
                      : 'slds-badge'
        }));
    }

    get decoratedAffected() {
        return (this.report?.affected || []).map((entry) => ({
            ...entry,
            key: entry.componentId,
            hops: entry.depth === 1 ? '1 hop' : `${entry.depth} hops`
        }));
    }

    get unresolvedList() {
        return (this.report?.unresolved || []).map((id) => ({ key: id, id }));
    }

    get testList() {
        return (this.report?.relatedTests || []).map((id) => ({ key: id, id }));
    }

    get limitationList() {
        return (this.report?.limitations || []).map((text, i) => ({ key: i, text }));
    }

    /** Only disagreements are worth a reader's attention. */
    get orgMismatches() {
        return this.orgChecks
            .filter((check) => check.status === 'MISSING' || check.status === 'NO_ACCESS')
            .map((check) => ({ ...check, key: check.componentId }));
    }

    get hasOrgMismatches() {
        return this.orgMismatches.length > 0;
    }

    get orgCheckSummary() {
        if (this.verifying) return 'Checking this org…';
        if (!this.orgChecks.length) return '';
        const checked = this.orgChecks.filter((c) => c.status !== 'NOT_CHECKED').length;
        if (!checked) return '';
        const missing = this.orgMismatches.length;
        return missing
            ? `${missing} of ${checked} schema components in the report are missing from this org.`
            : `All ${checked} schema components in the report exist in this org.`;
    }
}
