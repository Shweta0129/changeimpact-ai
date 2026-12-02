/**
 * Negative test case for the impact engine.
 *
 * Every reference in this class is created at runtime. A correct analysis
 * must report these as unresolved or dynamic rather than inventing a
 * confirmed dependency edge to OrderService.
 */
public with sharing class LegacyOrderJob implements Schedulable {

    private static final String SERVICE_NAME = 'OrderService';

    public void execute(SchedulableContext context) {
        Type handler = Type.forName(SERVICE_NAME);
        Object instance = handler.newInstance();

        String soql = 'SELECT Id, Total_Amount__c FROM Order__c WHERE Status__c = :status';
        List<SObject> rows = Database.query(soql);

        System.debug(instance);
        System.debug(rows.size());
    }
}
