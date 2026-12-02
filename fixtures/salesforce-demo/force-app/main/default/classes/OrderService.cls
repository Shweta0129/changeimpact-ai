/**
 * Core discount logic for the demo org.
 * Referenced by OrderTrigger, OrderController and OrderDiscountAction.
 */
public with sharing class OrderService {

    public static final String TIER_STANDARD = 'Standard';
    public static final String TIER_PREMIUM = 'Premium';
    public static final Decimal MAX_DISCOUNT = 50.00;

    /**
     * Calculates the discount for a single order amount.
     * This signature changes in the head commit, which is the primary
     * breaking change the impact engine must detect.
     */
    public static Decimal calculateDiscount(Decimal amount, String tier, Boolean applyCap) {
        if (amount == null || amount <= 0) {
            return 0;
        }
        Decimal discount = (amount * tierMultiplier(tier)).setScale(2);
        if (applyCap == true && discount > MAX_DISCOUNT) {
            return MAX_DISCOUNT;
        }
        return discount;
    }

    /**
     * Applies the calculated discount to each order in the list.
     */
    public static void applyDiscounts(List<Order__c> orders) {
        for (Order__c o : orders) {
            o.Discount_Percent__c = calculateDiscount(o.Total_Amount__c, o.Status__c, true);
        }
    }

    private static Decimal tierMultiplier(String tier) {
        if (tier == TIER_PREMIUM) {
            return 0.15;
        }
        return 0.05;
    }
}
