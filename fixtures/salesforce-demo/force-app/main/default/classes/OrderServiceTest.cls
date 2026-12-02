/**
 * Existing regression tests for OrderService. The impact engine should map
 * these to OrderService as test references, not production dependencies.
 */
@IsTest
private class OrderServiceTest {

    @IsTest
    static void calculatesStandardDiscount() {
        Decimal result = OrderService.calculateDiscount(100, 'Standard', true);
        System.assertEquals(5.00, result, 'Standard tier should discount five percent.');
    }

    @IsTest
    static void calculatesPremiumDiscount() {
        Decimal result = OrderService.calculateDiscount(100, 'Premium', true);
        System.assertEquals(15.00, result, 'Premium tier should discount fifteen percent.');
    }

    @IsTest
    static void handlesNullAmount() {
        System.assertEquals(0, OrderService.calculateDiscount(null, 'Standard', true));
    }
}
