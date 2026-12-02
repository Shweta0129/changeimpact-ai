"""The Apex parser: declarations, signatures and references."""

from __future__ import annotations

from changeimpact.parsers.apex import parse_apex
from changeimpact.parsers.models import Confidence, ReferenceKind, SymbolKind


def parse(source: str):
    return parse_apex("Test.cls", source)


def targets(result, kind: ReferenceKind) -> set[str]:
    return {r.target for r in result.references if r.kind is kind}


# --------------------------------------------------------------------------
# Declarations
# --------------------------------------------------------------------------


def test_class_modifiers_and_sharing() -> None:
    result = parse("public with sharing class Thing {}")
    thing = result.symbol("Thing")
    assert thing is not None
    assert thing.kind is SymbolKind.CLASS
    assert "with sharing" in thing.modifiers


def test_method_signature_excludes_parameter_names() -> None:
    result = parse(
        "public class T { public static Decimal calc(Decimal amount, String tier) { return 0; } }"
    )
    method = result.symbol("T.calc")
    assert method is not None
    assert method.signature == "Decimal T.calc(Decimal, String)"


def test_renaming_a_parameter_does_not_change_the_signature() -> None:
    first = parse("public class T { public void go(Integer a) {} }").symbol("T.go")
    second = parse("public class T { public void go(Integer b) {} }").symbol("T.go")
    assert first is not None and second is not None
    assert first.signature == second.signature


def test_adding_a_parameter_does_change_the_signature() -> None:
    first = parse("public class T { public void go(Integer a) {} }").symbol("T.go")
    second = parse("public class T { public void go(Integer a, Boolean b) {} }").symbol("T.go")
    assert first is not None and second is not None
    assert first.signature != second.signature


def test_generic_parameter_types_are_preserved() -> None:
    result = parse("public class T { public void go(Map<String, List<Order__c>> m) {} }")
    method = result.symbol("T.go")
    assert method is not None
    assert method.parameters[0].type_name == "Map<String,List<Order__c>>"


def test_annotations_are_captured() -> None:
    result = parse(
        "public class T { @AuraEnabled(cacheable=true) public static Id go() { return null; } }"
    )
    method = result.symbol("T.go")
    assert method is not None
    assert method.annotations == ("AuraEnabled",)


def test_nested_classes_are_qualified() -> None:
    result = parse("public class Outer { public class Inner { public Id value; } }")
    assert result.symbol("Outer.Inner") is not None
    assert result.symbol("Outer.Inner.value") is not None


def test_constructor_is_distinguished_from_a_method() -> None:
    result = parse("public class T { public T(Integer a) {} }")
    constructor = result.symbol("T.T")
    assert constructor is not None
    assert constructor.kind is SymbolKind.CONSTRUCTOR
    assert constructor.return_type is None


def test_property_is_recognised() -> None:
    result = parse("public class T { public Integer count { get; set; } }")
    prop = result.symbol("T.count")
    assert prop is not None
    assert prop.kind is SymbolKind.PROPERTY


def test_private_members_are_not_public_api() -> None:
    result = parse(
        "public class T {"
        " private static void hidden() {}"
        " public static void shown() {} }"
    )
    hidden = result.symbol("T.hidden")
    shown = result.symbol("T.shown")
    assert hidden is not None and shown is not None
    assert hidden.is_public_api is False
    assert shown.is_public_api is True


def test_method_end_line_is_recorded() -> None:
    result = parse("public class T {\n  public void go() {\n    Integer a = 1;\n  }\n}")
    method = result.symbol("T.go")
    assert method is not None
    assert method.location.line == 2
    assert method.end_line == 4


def test_interface_methods_without_bodies() -> None:
    result = parse("public interface Payable { Decimal amountDue(); }")
    assert result.symbol("Payable") is not None
    assert result.symbol("Payable.amountDue") is not None


def test_enum_body_does_not_produce_members() -> None:
    result = parse("public enum Stage { DRAFT, FINAL }")
    stage = result.symbol("Stage")
    assert stage is not None
    assert stage.kind is SymbolKind.ENUM
    assert len(result.symbols) == 1


def test_trigger_declaration() -> None:
    result = parse_apex(
        "T.trigger", "trigger T on Order__c (before insert) { Other.go(); }"
    )
    trigger = result.symbol("T")
    assert trigger is not None
    assert trigger.kind is SymbolKind.TRIGGER
    assert targets(result, ReferenceKind.TRIGGER_ON_OBJECT) == {"Order__c"}


def test_inheritance_is_recorded() -> None:
    result = parse("public class T extends Base implements Alpha, Beta {}")
    assert targets(result, ReferenceKind.APEX_EXTENDS) == {"Base"}
    assert targets(result, ReferenceKind.APEX_IMPLEMENTS) == {"Alpha", "Beta"}


# --------------------------------------------------------------------------
# References
# --------------------------------------------------------------------------


def test_qualified_call_is_recorded_with_its_member() -> None:
    result = parse("public class T { void go() { OrderService.calculateDiscount(1, 'a'); } }")
    call = next(r for r in result.references if r.kind is ReferenceKind.APEX_METHOD_CALL)
    assert call.target == "OrderService"
    assert call.member == "calculateDiscount"


def test_comments_produce_no_references() -> None:
    result = parse(
        """
        public class T {
            // GhostService.vanish();
            /* Ghost__c.Missing__c */
            void go() { Integer x = 1; }
        }
        """
    )
    assert "GhostService" not in result.targets()
    assert "Ghost__c.Missing__c" not in result.targets()


def test_string_literals_produce_no_class_references() -> None:
    result = parse("public class T { void go() { String s = 'GhostService'; } }")
    assert "GhostService" not in result.targets()


def test_field_access_resolves_through_a_local_declaration() -> None:
    result = parse(
        "public class T { void go() { Order__c rec = null; Decimal d = rec.Total_Amount__c; } }"
    )
    assert "Order__c.Total_Amount__c" in targets(result, ReferenceKind.APEX_FIELD_REFERENCE)


def test_field_access_resolves_through_a_loop_variable() -> None:
    result = parse(
        "public class T { void go(List<Order__c> rows) {"
        " for (Order__c o : rows) { o.Status__c = 'x'; } } }"
    )
    assert "Order__c.Status__c" in targets(result, ReferenceKind.APEX_FIELD_REFERENCE)


def test_standard_fields_are_not_reported_as_custom() -> None:
    result = parse("public class T { void go() { Order__c rec = null; Id i = rec.Id; } }")
    assert targets(result, ReferenceKind.APEX_FIELD_REFERENCE) == set()


def test_sobject_instance_methods_are_not_component_calls() -> None:
    """``o.addError`` is a platform method on a record, not a dependency."""
    result = parse(
        "public class T { void go(List<Order__c> rows) {"
        " for (Order__c o : rows) { o.addError('x'); } } }"
    )
    calls = [r for r in result.references if r.kind is ReferenceKind.APEX_METHOD_CALL]
    assert all(r.target != "Order__c" for r in calls)


def test_collection_methods_are_not_component_calls() -> None:
    result = parse("public class T { void go(List<Order__c> rows) { Integer n = rows.size(); } }")
    calls = {r.member for r in result.references if r.kind is ReferenceKind.APEX_METHOD_CALL}
    assert "size" not in calls


def test_unqualified_call_is_attributed_to_the_declaring_type() -> None:
    result = parse("public class T { void a() { b(); } void b() {} }")
    call = next(r for r in result.references if r.kind is ReferenceKind.APEX_METHOD_CALL)
    assert call.target == "T"
    assert call.member == "b"
    assert call.from_symbol == "T.a"


def test_chained_call_on_an_expression_is_not_a_reference() -> None:
    """``(a * b).setScale(2)`` must not look like a call on the declaring type."""
    result = parse("public class T { Decimal go(Decimal a) { return (a * a).setScale(2); } }")
    members = {r.member for r in result.references if r.kind is ReferenceKind.APEX_METHOD_CALL}
    assert "setScale" not in members


def test_object_construction_is_a_reference() -> None:
    result = parse("public class T { void go() { Object o = new Helper(); } }")
    assert "Helper" in targets(result, ReferenceKind.APEX_TYPE_REFERENCE)


# --------------------------------------------------------------------------
# Honest uncertainty
# --------------------------------------------------------------------------


def test_type_for_name_with_a_constant_is_dynamic_not_confirmed() -> None:
    result = parse(
        """
        public class T {
            private static final String NAME = 'OrderService';
            void go() { Type t = Type.forName(NAME); }
        }
        """
    )
    dynamic = [r for r in result.references if r.target == "OrderService"]
    assert dynamic, "the constant should be followed"
    assert all(r.confidence is Confidence.UNRESOLVED_DYNAMIC for r in dynamic)


def test_type_for_name_reports_both_the_call_and_the_constant() -> None:
    result = parse(
        "public class T {\n"
        "    private static final String NAME = 'OrderService';\n"
        "    void go() { Type t = Type.forName(NAME); }\n"
        "}"
    )
    lines = sorted(r.location.line for r in result.references if r.target == "OrderService")
    assert lines == [2, 3]


def test_type_for_name_with_a_computed_argument_warns() -> None:
    result = parse("public class T { void go(String n) { Type t = Type.forName(n + 'x'); } }")
    assert any("computed" in w.detail for w in result.warnings)
    assert not [r for r in result.references if r.confidence is Confidence.UNRESOLVED_DYNAMIC]


def test_dynamic_soql_string_is_reported_as_unresolved() -> None:
    result = parse(
        "public class T { void go() { String q = 'SELECT Id, Status__c FROM Order__c'; } }"
    )
    refs = [r for r in result.references if r.target.startswith("Order__c")]
    assert refs
    assert all(r.confidence is Confidence.UNRESOLVED_DYNAMIC for r in refs)


def test_database_query_is_warned_about() -> None:
    result = parse("public class T { void go(String q) { List<SObject> r = Database.query(q); } }")
    assert any("runtime" in w.detail for w in result.warnings)


def test_a_plain_string_is_not_mistaken_for_soql() -> None:
    result = parse(
        "public class T { void go() {"
        " String s = 'select a nice gift from the shop'; } }"
    )
    assert not [r for r in result.references if r.confidence is Confidence.UNRESOLVED_DYNAMIC]


# --------------------------------------------------------------------------
# Inline SOQL
# --------------------------------------------------------------------------


def test_inline_soql_reports_object_and_custom_fields() -> None:
    result = parse(
        "public class T { void go() {"
        " Order__c o = [SELECT Id, Status__c FROM Order__c LIMIT 1]; } }"
    )
    assert "Order__c" in targets(result, ReferenceKind.APEX_OBJECT_REFERENCE)
    assert "Order__c.Status__c" in targets(result, ReferenceKind.APEX_FIELD_REFERENCE)


def test_soql_evidence_points_at_the_name_not_the_select_keyword() -> None:
    source = (
        "public class T {\n"
        "  void go() {\n"
        "    Order__c o = [\n"
        "      SELECT Status__c\n"
        "      FROM Order__c\n"
        "    ];\n"
        "  }\n"
        "}"
    )
    result = parse(source)
    object_ref = next(
        r
        for r in result.references
        if r.kind is ReferenceKind.APEX_OBJECT_REFERENCE and r.location.line == 5
    )
    assert object_ref.target == "Order__c"
    field_ref = next(
        r for r in result.references if r.kind is ReferenceKind.APEX_FIELD_REFERENCE
    )
    assert field_ref.location.line == 4


def test_array_index_is_not_treated_as_soql() -> None:
    result = parse("public class T { void go(List<Integer> xs) { Integer a = xs[0]; } }")
    assert not [r for r in result.references if r.kind is ReferenceKind.APEX_OBJECT_REFERENCE]


def test_subquery_does_not_steal_the_from_object() -> None:
    result = parse(
        "public class T { void go() { List<Order__c> o = "
        "[SELECT Id, (SELECT Id FROM Items__r) FROM Order__c]; } }"
    )
    assert "Order__c" in targets(result, ReferenceKind.APEX_OBJECT_REFERENCE)


# --------------------------------------------------------------------------
# Resilience
# --------------------------------------------------------------------------


def test_unsupported_input_warns_instead_of_raising() -> None:
    result = parse_apex("Odd.cls", "this is not apex at all")
    assert result.warnings
    assert result.symbols == []


def test_truncated_class_does_not_raise() -> None:
    result = parse("public class T { public void go() { Integer a = 1;")
    assert result.symbol("T") is not None


def test_empty_file_is_handled() -> None:
    result = parse_apex("Empty.cls", "")
    assert result.symbols == []
    assert result.references == []
