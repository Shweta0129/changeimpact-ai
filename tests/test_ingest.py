"""Phase 2 — repository ingestion and component inventory.

The headline test is :func:`test_inventory_matches_the_oracle_exactly`. The
oracle lists, by hand, every component that exists in the fixture. The walker
has to find that set: no omissions, and nothing invented from a companion
descriptor or a bundle member.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from changeimpact.ingest.inventory import scan
from changeimpact.ingest.project import NotASalesforceProject, discover
from changeimpact.ingest.safety import SafetyGate, SafetyLimits
from changeimpact.model import ComponentType, WarningCode

# --------------------------------------------------------------------------
# Project discovery
# --------------------------------------------------------------------------


def test_discovers_the_dx_project(base_project: Path) -> None:
    layout = discover(base_project)
    assert layout.has_project_file is True
    assert layout.package_directories == ("force-app",)
    assert layout.source_api_version == "62.0"
    assert layout.namespace is None


def test_accepts_a_bare_source_folder_without_a_project_file(tmp_path: Path) -> None:
    (tmp_path / "force-app" / "main" / "default" / "classes").mkdir(parents=True)
    layout = discover(tmp_path)
    assert layout.has_project_file is False
    assert layout.package_directories == ("force-app",)


def test_rejects_a_directory_that_is_not_a_project(tmp_path: Path) -> None:
    (tmp_path / "notes.txt").write_text("hello", encoding="utf-8")
    with pytest.raises(NotASalesforceProject):
        discover(tmp_path)


def test_rejects_malformed_project_file(tmp_path: Path) -> None:
    (tmp_path / "sfdx-project.json").write_text("{ not json", encoding="utf-8")
    with pytest.raises(NotASalesforceProject):
        discover(tmp_path)


def test_falls_back_when_project_file_names_missing_directories(tmp_path: Path) -> None:
    (tmp_path / "force-app" / "main" / "default").mkdir(parents=True)
    (tmp_path / "sfdx-project.json").write_text(
        json.dumps({"packageDirectories": [{"path": "does-not-exist", "default": True}]}),
        encoding="utf-8",
    )
    layout = discover(tmp_path)
    assert layout.package_directories == ("force-app",)


def test_default_package_directory_is_listed_first(tmp_path: Path) -> None:
    for name in ("extra", "force-app"):
        (tmp_path / name).mkdir()
    (tmp_path / "sfdx-project.json").write_text(
        json.dumps(
            {
                "packageDirectories": [
                    {"path": "extra"},
                    {"path": "force-app", "default": True},
                ]
            }
        ),
        encoding="utf-8",
    )
    assert discover(tmp_path).package_directories == ("force-app", "extra")


# --------------------------------------------------------------------------
# Inventory against the oracle
# --------------------------------------------------------------------------


def test_inventory_matches_the_oracle_exactly(base_project: Path, oracle: dict) -> None:
    inventory = scan(base_project)
    expected = {node["id"] for node in oracle["nodes"]}
    found = inventory.ids

    assert found == expected, (
        f"missing: {sorted(expected - found)}\nunexpected: {sorted(found - expected)}"
    )


def test_component_paths_match_the_oracle(base_project: Path, oracle: dict) -> None:
    inventory = scan(base_project)
    mismatches = []
    for node in oracle["nodes"]:
        component = inventory.get(node["id"])
        assert component is not None, node["id"]
        if component.path != node["path"]:
            mismatches.append(f"{node['id']}: {component.path!r} != {node['path']!r}")
    assert not mismatches, "\n".join(mismatches)


def test_component_counts(base_project: Path) -> None:
    assert scan(base_project).counts() == {
        "ApexClass": 6,
        "ApexTrigger": 1,
        "CustomField": 4,
        "CustomObject": 1,
        "Flow": 1,
        "LwcBundle": 1,
    }


def test_meta_descriptors_do_not_become_components(base_project: Path) -> None:
    """``OrderService.cls-meta.xml`` belongs to the class; it is not a component."""
    inventory = scan(base_project)
    assert not [c for c in inventory.components if c.path.endswith(".cls-meta.xml")]
    assert not [c for c in inventory.components if c.name.endswith("-meta")]

    service = inventory.get("ApexClass:OrderService")
    assert service is not None
    assert "force-app/main/default/classes/OrderService.cls-meta.xml" in service.files


def test_lwc_bundle_is_one_component_with_its_members(base_project: Path) -> None:
    bundle = scan(base_project).get("LwcBundle:orderSummary")
    assert bundle is not None
    assert bundle.path == "force-app/main/default/lwc/orderSummary"
    assert set(bundle.files) == {
        "force-app/main/default/lwc/orderSummary/orderSummary.js",
        "force-app/main/default/lwc/orderSummary/orderSummary.html",
        "force-app/main/default/lwc/orderSummary/orderSummary.js-meta.xml",
    }


def test_custom_fields_are_namespaced_by_object(base_project: Path) -> None:
    fields = scan(base_project).by_type(ComponentType.CUSTOM_FIELD)
    assert {f.name for f in fields} == {
        "Order__c.Total_Amount__c",
        "Order__c.Discount_Percent__c",
        "Order__c.Status__c",
        "Order__c.Legacy_Code__c",
    }


def test_test_classes_are_flagged(base_project: Path) -> None:
    inventory = scan(base_project)
    flagged = {c.name for c in inventory.by_type(ComponentType.APEX_CLASS) if c.is_test}
    assert flagged == {"OrderServiceTest"}


def test_scan_is_deterministic(base_project: Path) -> None:
    first = json.dumps(scan(base_project).to_dict(), indent=2)
    second = json.dumps(scan(base_project).to_dict(), indent=2)
    assert first == second


def test_hashes_are_stable_and_distinct(base_project: Path) -> None:
    inventory = scan(base_project)
    hashes = {c.id: c.content_hash for c in inventory.components}
    assert all(len(h) == 64 for h in hashes.values())
    assert len(set(hashes.values())) == len(hashes), "two components share a content hash"


# --------------------------------------------------------------------------
# The two revisions differ in the way the demo depends on
# --------------------------------------------------------------------------


def test_deleted_field_is_absent_at_head(head_project: Path) -> None:
    ids = scan(head_project).ids
    assert "CustomField:Order__c.Legacy_Code__c" not in ids
    assert "CustomField:Order__c.Status__c" in ids


def test_changed_class_has_a_different_hash_between_revisions(
    base_project: Path, head_project: Path
) -> None:
    base = scan(base_project).get("ApexClass:OrderService")
    head = scan(head_project).get("ApexClass:OrderService")
    assert base is not None and head is not None
    assert base.content_hash != head.content_hash


def test_untouched_class_keeps_its_hash_between_revisions(
    base_project: Path, head_project: Path
) -> None:
    base = scan(base_project).get("ApexClass:OrderValidator")
    head = scan(head_project).get("ApexClass:OrderValidator")
    assert base is not None and head is not None
    assert base.content_hash == head.content_hash


# --------------------------------------------------------------------------
# Safety
# --------------------------------------------------------------------------


def test_oversized_files_are_skipped_with_a_warning(base_project: Path) -> None:
    inventory = scan(base_project, SafetyLimits(max_file_bytes=10))
    assert inventory.components == []
    assert any(w.code is WarningCode.FILE_TOO_LARGE for w in inventory.warnings)


def test_file_limit_stops_the_scan_and_says_so(base_project: Path) -> None:
    inventory = scan(base_project, SafetyLimits(max_files=3))
    assert any(w.code is WarningCode.FILE_LIMIT_REACHED for w in inventory.warnings)
    assert inventory.files_seen <= 3


def test_paths_outside_the_root_are_refused(tmp_path: Path) -> None:
    root = tmp_path / "project"
    root.mkdir()
    outside = tmp_path / "secrets.txt"
    outside.write_text("private", encoding="utf-8")

    gate = SafetyGate(root)
    assert gate.contains(root / "inner" / "file.cls") is True
    assert gate.contains(outside) is False
    assert gate.allow_file(outside) is False
    assert gate.warnings[-1].code is WarningCode.PATH_ESCAPES_ROOT


def test_traversal_in_a_relative_path_is_refused(tmp_path: Path) -> None:
    root = tmp_path / "project"
    (root / "force-app").mkdir(parents=True)
    gate = SafetyGate(root)
    assert gate.contains(root / ".." / "elsewhere") is False


def test_unreadable_encodings_are_reported_not_mangled(tmp_path: Path) -> None:
    root = tmp_path / "project"
    root.mkdir()
    binary = root / "blob.cls"
    binary.write_bytes(b"\xff\xfe\x00\x01not utf8")

    gate = SafetyGate(root)
    assert gate.read_text(binary) is None
    assert gate.warnings[-1].code is WarningCode.UNREADABLE_FILE


def test_unsupported_metadata_is_warned_about(base_project: Path) -> None:
    stray = base_project / "force-app" / "main" / "default" / "staticresources"
    stray.mkdir(parents=True)
    (stray / "logo.resource-meta.xml").write_text("<x/>", encoding="utf-8")

    inventory = scan(base_project)
    unsupported = [w for w in inventory.warnings if w.code is WarningCode.UNSUPPORTED_METADATA]
    assert any("logo.resource-meta.xml" in w.path for w in unsupported)
    assert "logo" not in {c.name for c in inventory.components}


def test_ignored_directories_are_not_walked(base_project: Path) -> None:
    noise = base_project / "force-app" / "node_modules" / "pkg"
    noise.mkdir(parents=True)
    (noise / "Evil.cls").write_text("public class Evil {}", encoding="utf-8")

    inventory = scan(base_project)
    assert "ApexClass:Evil" not in inventory.ids


def test_limits_read_from_environment() -> None:
    limits = SafetyLimits.from_env(
        {"CHANGEIMPACT_MAX_FILE_BYTES": "512", "CHANGEIMPACT_MAX_FILES": "7"}
    )
    assert limits.max_file_bytes == 512
    assert limits.max_files == 7


def test_bad_environment_values_fall_back_to_defaults() -> None:
    limits = SafetyLimits.from_env(
        {"CHANGEIMPACT_MAX_FILE_BYTES": "not a number", "CHANGEIMPACT_MAX_FILES": "-4"}
    )
    assert limits.max_file_bytes == 2_000_000
    assert limits.max_files == 20_000
