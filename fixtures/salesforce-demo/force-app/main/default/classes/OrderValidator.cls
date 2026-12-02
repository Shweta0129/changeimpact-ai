/**
 * Validation rules applied before orders are saved.
 * References Legacy_Code__c, which is deleted in the head commit.
 */
public with sharing class OrderValidator {

    public static void validate(List<Order__c> orders) {
        for (Order__c o : orders) {
            if (o.Total_Amount__c == null) {
                o.addError('Total amount is required.');
            }
            if (String.isBlank(o.Legacy_Code__c)) {
                o.addError('Legacy code is required.');
            }
        }
    }
}
