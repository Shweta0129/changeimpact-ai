import { LightningElement, api, wire } from 'lwc';
import getOrderSummary from '@salesforce/apex/OrderController.getOrderSummary';
import TOTAL_AMOUNT_FIELD from '@salesforce/schema/Order__c.Total_Amount__c';

export default class OrderSummary extends LightningElement {
    @api recordId;

    totalField = TOTAL_AMOUNT_FIELD;
    summary;
    error;

    @wire(getOrderSummary, { orderId: '$recordId' })
    wiredSummary({ data, error }) {
        if (data) {
            this.summary = data;
            this.error = undefined;
        } else if (error) {
            this.error = error;
            this.summary = undefined;
        }
    }

    get hasDiscount() {
        return this.summary && this.summary.discount > 0;
    }
}
