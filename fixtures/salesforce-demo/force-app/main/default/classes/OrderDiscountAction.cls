/**
 * Invocable action called from the OrderApproval flow.
 */
public with sharing class OrderDiscountAction {

    public class Request {
        @InvocableVariable(required=true) public Decimal amount;
        @InvocableVariable(required=true) public String tier;
    }

    @InvocableMethod(label='Apply Order Discount')
    public static List<Decimal> applyDiscount(List<Request> requests) {
        List<Decimal> results = new List<Decimal>();
        for (Request r : requests) {
            results.add(OrderService.calculateDiscount(r.amount, r.tier, true));
        }
        return results;
    }
}
