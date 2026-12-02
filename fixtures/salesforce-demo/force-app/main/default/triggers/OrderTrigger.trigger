/**
 * Entry point for order persistence. Fans out to validation and pricing,
 * which makes it the highest fan-out component in the fixture.
 */
trigger OrderTrigger on Order__c (before insert, before update) {
    OrderValidator.validate(Trigger.new);
    OrderService.applyDiscounts(Trigger.new);
}
