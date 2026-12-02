"""Parser dispatch.

One entry point takes an inventory and returns what every component declares
and references. Which parser handles which component type lives here and
nowhere else, so adding support for a new metadata type is a single change.

Component types with no parser are reported rather than skipped silently. The
report's limitations section is built from exactly this: the difference
between what the inventory recognised and what a parser could read.
"""

from __future__ import annotations

from pathlib import Path

from changeimpact.ingest.safety import SafetyGate
from changeimpact.model import Component, ComponentType, Inventory
from changeimpact.parsers.apex import parse_apex
from changeimpact.parsers.flow import parse_flow
from changeimpact.parsers.lwc import parse_lwc_bundle
from changeimpact.parsers.metadata import parse_custom_field, parse_custom_object
from changeimpact.parsers.models import (
    PARSER_VERSION,
    ParsedFile,
    ParseWarning,
    SourceLocation,
)

__all__ = [
    "PARSER_VERSION",
    "SUPPORTED_TYPES",
    "ParsedFile",
    "parse_component",
    "parse_inventory",
]

#: Component types a parser can read today. Everything the inventory can find
#: but this set does not contain becomes a documented limitation.
SUPPORTED_TYPES: frozenset[ComponentType] = frozenset(
    {
        ComponentType.APEX_CLASS,
        ComponentType.APEX_TRIGGER,
        ComponentType.LWC_BUNDLE,
        ComponentType.FLOW,
        ComponentType.CUSTOM_OBJECT,
        ComponentType.CUSTOM_FIELD,
    }
)


def parse_component(component: Component, root: Path) -> ParsedFile:
    """Parse one component from a repository rooted at ``root``."""
    gate = SafetyGate(root)

    if component.type is ComponentType.LWC_BUNDLE:
        contents: dict[str, str] = {}
        for member in component.files:
            text = _read(root, member, gate)
            if text is not None:
                contents[member] = text
        return parse_lwc_bundle(component.path, contents, component.id)

    source = _read(root, component.path, gate)
    if source is None:
        unreadable = ParsedFile(component_id=component.id, path=component.path)
        unreadable.warnings.append(
            ParseWarning(
                SourceLocation(component.path, 1),
                "file could not be read as text",
            )
        )
        return unreadable

    if component.type in (ComponentType.APEX_CLASS, ComponentType.APEX_TRIGGER):
        return parse_apex(component.path, source, component.id)
    if component.type is ComponentType.FLOW:
        return parse_flow(component.path, source, component.id)
    if component.type is ComponentType.CUSTOM_OBJECT:
        return parse_custom_object(component.path, source, component.id)
    if component.type is ComponentType.CUSTOM_FIELD:
        return parse_custom_field(component.path, source, component.id)

    unsupported = ParsedFile(component_id=component.id, path=component.path)
    unsupported.warnings.append(
        ParseWarning(
            SourceLocation(component.path, 1),
            f"no parser for {component.type.value}; its references are not analysed",
        )
    )
    return unsupported


def parse_inventory(inventory: Inventory, root: Path | None = None) -> dict[str, ParsedFile]:
    """Parse every component in an inventory, keyed by component id."""
    base = Path(root) if root is not None else Path(inventory.project_root)
    return {c.id: parse_component(c, base) for c in inventory.components}


def unsupported_types(inventory: Inventory) -> set[str]:
    """Component types present in the repository that no parser reads."""
    return {c.type.value for c in inventory.components if c.type not in SUPPORTED_TYPES}


def _read(root: Path, relative: str, gate: SafetyGate) -> str | None:
    path = root / relative
    if not path.is_file():
        return None
    return gate.read_text(path)
