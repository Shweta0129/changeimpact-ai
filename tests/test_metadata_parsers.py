"""Flow, LWC and object metadata parsers."""

from __future__ import annotations

from changeimpact.parsers.flow import parse_flow
from changeimpact.parsers.lwc import parse_lwc_bundle
from changeimpact.parsers.metadata import parse_custom_field, parse_custom_object
from changeimpact.parsers.models import ReferenceKind

FLOW_HEADER = '<?xml version="1.0" encoding="UTF-8"?>\n<Flow xmlns="http://soap.sforce.com/2006/04/metadata">'


def flow(body: str):
    return parse_flow("F.flow-meta.xml", f"{FLOW_HEADER}\n{body}\n</Flow>")


def targets(result, kind: ReferenceKind) -> set[str]:
    return {r.target for r in result.references if r.kind is kind}


# --------------------------------------------------------------------------
# Flow
# --------------------------------------------------------------------------


def test_record_triggered_object_is_found() -> None:
    result = flow("<start><object>Order__c</object></start>")
    assert targets(result, ReferenceKind.FLOW_TRIGGER_OBJECT) == {"Order__c"}


def test_apex_action_is_found() -> None:
    result = flow(
        "<actionCalls><actionName>OrderDiscountAction</actionName>"
        "<actionType>apex</actionType></actionCalls>"
    )
    assert targets(result, ReferenceKind.FLOW_APEX_ACTION) == {"OrderDiscountAction"}


def test_non_apex_actions_are_ignored() -> None:
    result = flow(
        "<actionCalls><actionName>emailSimple</actionName>"
        "<actionType>emailSimple</actionType></actionCalls>"
    )
    assert targets(result, ReferenceKind.FLOW_APEX_ACTION) == set()


def test_action_type_after_action_name_is_still_classified() -> None:
    """Element order inside actionCalls is not guaranteed, so it is buffered."""
    reversed_order = flow(
        "<actionCalls><actionType>apex</actionType>"
        "<actionName>Thing</actionName></actionCalls>"
    )
    assert targets(reversed_order, ReferenceKind.FLOW_APEX_ACTION) == {"Thing"}


def test_merge_field_is_attributed_to_the_trigger_object() -> None:
    result = flow(
        "<start><object>Order__c</object></start>"
        "<decisions><rules><conditions>"
        "<leftValueReference>$Record.Status__c</leftValueReference>"
        "</conditions></rules></decisions>"
    )
    assert targets(result, ReferenceKind.FLOW_FIELD_REFERENCE) == {"Order__c.Status__c"}


def test_field_named_before_the_object_is_still_attributed() -> None:
    """Fields are buffered until the flow's object is known."""
    result = flow(
        "<recordUpdates><inputAssignments><field>Discount_Percent__c</field>"
        "</inputAssignments></recordUpdates>"
        "<start><object>Order__c</object></start>"
    )
    assert targets(result, ReferenceKind.FLOW_FIELD_REFERENCE) == {
        "Order__c.Discount_Percent__c"
    }


def test_standard_fields_are_not_reported() -> None:
    result = flow(
        "<start><object>Order__c</object></start>"
        "<decisions><rules><conditions>"
        "<leftValueReference>$Record.Name</leftValueReference>"
        "</conditions></rules></decisions>"
    )
    assert targets(result, ReferenceKind.FLOW_FIELD_REFERENCE) == set()


def test_relationship_path_is_reported_as_unresolved() -> None:
    result = flow(
        "<start><object>Order__c</object></start>"
        "<assignments><assignmentItems>"
        "<assignToReference>$Record.Account__r.Name__c</assignToReference>"
        "</assignmentItems></assignments>"
    )
    assert targets(result, ReferenceKind.FLOW_FIELD_REFERENCE) == set()
    assert any("not resolved" in w.detail for w in result.warnings)


def test_subflow_is_recorded() -> None:
    result = flow("<subflows><flowName>Child_Flow</flowName></subflows>")
    assert targets(result, ReferenceKind.FLOW_SUBFLOW) == {"Child_Flow"}


def test_field_with_no_object_warns_rather_than_guessing() -> None:
    result = flow(
        "<recordUpdates><inputAssignments><field>Orphan__c</field>"
        "</inputAssignments></recordUpdates>"
    )
    assert targets(result, ReferenceKind.FLOW_FIELD_REFERENCE) == set()
    assert any("names no object" in w.detail for w in result.warnings)


def test_malformed_flow_warns_instead_of_raising() -> None:
    result = parse_flow("Broken.flow-meta.xml", "<Flow><start>")
    assert any("not well formed" in w.detail for w in result.warnings)


def test_flow_name_comes_from_the_file_name() -> None:
    result = flow("<label>Anything</label>")
    assert result.symbols[0].name == "F"


# --------------------------------------------------------------------------
# LWC
# --------------------------------------------------------------------------


def lwc(js: str):
    return parse_lwc_bundle("lwc/thing", {"lwc/thing/thing.js": js})


def test_apex_import_records_class_and_method() -> None:
    result = lwc("import getSummary from '@salesforce/apex/OrderController.getOrderSummary';")
    reference = result.references_of(ReferenceKind.LWC_APEX_IMPORT)[0]
    assert reference.target == "OrderController"
    assert reference.member == "getOrderSummary"


def test_namespaced_apex_import_uses_the_class_not_the_namespace() -> None:
    result = lwc("import f from '@salesforce/apex/ns.OrderController.getOrderSummary';")
    assert targets(result, ReferenceKind.LWC_APEX_IMPORT) == {"OrderController"}


def test_schema_import_yields_object_and_field() -> None:
    result = lwc("import F from '@salesforce/schema/Order__c.Total_Amount__c';")
    assert targets(result, ReferenceKind.LWC_SCHEMA_OBJECT_REFERENCE) == {"Order__c"}
    assert targets(result, ReferenceKind.LWC_SCHEMA_FIELD_REFERENCE) == {
        "Order__c.Total_Amount__c"
    }


def test_schema_import_of_an_object_alone() -> None:
    result = lwc("import O from '@salesforce/schema/Order__c';")
    assert targets(result, ReferenceKind.LWC_SCHEMA_OBJECT_REFERENCE) == {"Order__c"}
    assert targets(result, ReferenceKind.LWC_SCHEMA_FIELD_REFERENCE) == set()


def test_platform_imports_are_not_dependencies() -> None:
    result = lwc(
        "import { LightningElement } from 'lwc';\n"
        "import label from '@salesforce/label/c.Greeting';"
    )
    assert result.references == []
    assert result.warnings == []


def test_commented_import_is_ignored() -> None:
    result = lwc("// import x from '@salesforce/apex/GhostController.go';\nexport default {};")
    assert result.references == []


def test_specifier_in_a_later_statement_is_not_attached_to_an_import() -> None:
    result = lwc("import { api } from 'lwc';\nconst s = '@salesforce/apex/GhostController.go';")
    assert targets(result, ReferenceKind.LWC_APEX_IMPORT) == set()


def test_only_javascript_members_are_read() -> None:
    result = parse_lwc_bundle(
        "lwc/thing",
        {
            "lwc/thing/thing.html": "<template>@salesforce/apex/Ghost.go</template>",
            "lwc/thing/thing.js-meta.xml": "<x/>",
        },
    )
    assert result.references == []


# --------------------------------------------------------------------------
# Object and field metadata
# --------------------------------------------------------------------------


def test_field_belongs_to_the_object_folder() -> None:
    result = parse_custom_field(
        "force-app/main/default/objects/Order__c/fields/Status__c.field-meta.xml",
        '<?xml version="1.0"?><CustomField xmlns="http://soap.sforce.com/2006/04/metadata">'
        "<fullName>Status__c</fullName><type>Picklist</type></CustomField>",
    )
    assert result.symbols[0].name == "Order__c.Status__c"
    assert result.symbols[0].return_type == "Picklist"
    assert targets(result, ReferenceKind.FIELD_OF_OBJECT) == {"Order__c"}


def test_object_descriptor_yields_one_symbol() -> None:
    result = parse_custom_object(
        "force-app/main/default/objects/Order__c/Order__c.object-meta.xml",
        '<?xml version="1.0"?><CustomObject xmlns="http://soap.sforce.com/2006/04/metadata">'
        "<label>Order</label></CustomObject>",
    )
    assert result.symbols[0].name == "Order__c"
    assert result.references == []


def test_malformed_field_metadata_warns() -> None:
    result = parse_custom_field(
        "force-app/main/default/objects/Order__c/fields/Bad__c.field-meta.xml",
        "<CustomField><type>Text",
    )
    assert any("not well formed" in w.detail for w in result.warnings)
    assert result.symbols[0].name == "Order__c.Bad__c"
