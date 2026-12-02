/**
 * Aura-enabled entry point used by the orderSummary Lightning web component.
 */
public with sharing class OrderController {

    @AuraEnabled(cacheable=true)
    public static OrderSummaryDto getOrderSummary(Id orderId) {
        Order__c record = [
            SELECT Id, Name, Total_Amount__c, Discount_Percent__c, Status__c
            FROM Order__c
            WHERE Id = :orderId
            LIMIT 1
        ];

        OrderSummaryDto dto = new OrderSummaryDto();
        dto.orderId = record.Id;
        dto.total = record.Total_Amount__c;
        dto.discount = OrderService.calculateDiscount(record.Total_Amount__c, record.Status__c, true);
        return dto;
    }

    public class OrderSummaryDto {
        @AuraEnabled public Id orderId;
        @AuraEnabled public Decimal total;
        @AuraEnabled public Decimal discount;
    }
}
