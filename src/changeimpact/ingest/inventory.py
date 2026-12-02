"""Walks a Salesforce DX project and inventories the components it contains.

This stage answers one question: what is in this repository, and where. It does
not read meaning out of any file. Parsing happens later, against this list.

Two properties matter more than completeness. The result must be deterministic,
so two scans of the same tree produce byte-identical output and can be diffed.
And anything the walker cannot classify must surface as a warning, so a partial
scan never looks like a complete one.
"""

from __future__ import annotations

from pathlib import Path

from changeimpact.ingest.project import ProjectLayout, discover
from changeimpact.ingest.safety import SafetyGate, SafetyLimits
from changeimpact.model import (
    Component,
    ComponentType,
    Inventory,
    WarningCode,
    combine_hashes,
    hash_bytes,
    relative_posix,
)

#: Directory names under a package directory that hold bundled components,
#: where the component is the directory rather than any single file.
BUNDLE_PARENTS: dict[str, ComponentType] = {
    "lwc": ComponentType.LWC_BUNDLE,
    "aura": ComponentType.AURA_BUNDLE,
}

#: Single-file components identified purely by their suffix.
SUFFIX_TYPES: dict[str, ComponentType] = {
    ".cls": ComponentType.APEX_CLASS,
    ".trigger": ComponentType.APEX_TRIGGER,
    ".flow-meta.xml": ComponentType.FLOW,
    ".permissionset-meta.xml": ComponentType.PERMISSION_SET,
    ".profile-meta.xml": ComponentType.PROFILE,
}

#: Companion descriptors. They belong to a component but are not one.
COMPANION_SUFFIXES = (".cls-meta.xml", ".trigger-meta.xml", ".js-meta.xml", ".cmp-meta.xml")


def scan(root: Path, limits: SafetyLimits | None = None) -> Inventory:
    """Inventory the Salesforce components under ``root``.

    Raises :class:`~changeimpact.ingest.project.NotASalesforceProject` when the
    directory is not recognisable as a Salesforce DX project.
    """
    layout = discover(root)
    gate = SafetyGate(layout.root, limits)
    collector = _Collector(layout, gate)

    for package in layout.package_directories:
        package_path = layout.root / package
        if not package_path.is_dir():
            continue
        collector.walk(package_path)
        if not collector.saw_anything_in(package):
            gate.warn(
                WarningCode.EMPTY_PACKAGE_DIRECTORY,
                package_path,
                "declared as a package directory but contained no recognised components",
            )

    components = sorted(collector.components, key=lambda c: (c.type.value, c.name))
    warnings = sorted(gate.warnings, key=lambda w: (w.code.value, w.path))

    return Inventory(
        project_root=str(layout.root),
        package_directories=list(layout.package_directories),
        components=components,
        warnings=warnings,
        files_seen=gate.files_accepted,
        files_skipped=gate.files_skipped,
    )


class _Collector:
    """Recursive walker. Holds the state a single scan accumulates."""

    def __init__(self, layout: ProjectLayout, gate: SafetyGate) -> None:
        self.layout = layout
        self.gate = gate
        self.root = layout.root
        self.components: list[Component] = []
        self._packages_with_components: set[str] = set()

    # -- public ----------------------------------------------------------

    def saw_anything_in(self, package: str) -> bool:
        return package in self._packages_with_components

    def walk(self, directory: Path) -> None:
        try:
            entries = sorted(directory.iterdir(), key=lambda p: p.name)
        except OSError as exc:
            self.gate.warn(WarningCode.UNREADABLE_FILE, directory, str(exc))
            return

        for entry in entries:
            if entry.is_dir():
                self._visit_directory(entry)
            else:
                self._visit_file(entry)

    # -- directories -----------------------------------------------------

    def _visit_directory(self, directory: Path) -> None:
        if not self.gate.allow_directory(directory):
            return

        bundle_type = BUNDLE_PARENTS.get(directory.parent.name)
        if bundle_type is not None:
            self._collect_bundle(directory, bundle_type)
            return

        if directory.parent.name == "objects" and directory.parent.parent.name == "default":
            self._collect_object_folder(directory)
            return

        self.walk(directory)

    def _collect_bundle(self, directory: Path, bundle_type: ComponentType) -> None:
        """An LWC or Aura bundle: the directory is the component."""
        members = self._gather_files(directory)
        if not members:
            self.gate.warn(
                WarningCode.MALFORMED_COMPONENT,
                directory,
                f"{bundle_type.value} directory contains no readable files",
            )
            return
        self._add(
            Component(
                type=bundle_type,
                name=directory.name,
                path=relative_posix(directory, self.root),
                files=tuple(path for path, _, _ in members),
                size_bytes=sum(size for _, size, _ in members),
                content_hash=combine_hashes([digest for _, _, digest in members]),
            )
        )

    def _collect_object_folder(self, directory: Path) -> None:
        """An ``objects/<Name>/`` folder: one object plus its field files."""
        object_name = directory.name
        descriptor = directory / f"{object_name}.object-meta.xml"

        if descriptor.is_file() and self.gate.allow_file(descriptor):
            payload = self.gate.read_bytes(descriptor)
            if payload is not None:
                self._add(
                    Component(
                        type=ComponentType.CUSTOM_OBJECT,
                        name=object_name,
                        path=relative_posix(descriptor, self.root),
                        files=(relative_posix(descriptor, self.root),),
                        size_bytes=len(payload),
                        content_hash=hash_bytes(payload),
                    )
                )

        for child in sorted(directory.iterdir(), key=lambda p: p.name):
            if child.is_file():
                if child == descriptor:
                    continue
                self._unsupported(child)
                continue
            if not self.gate.allow_directory(child):
                continue
            if child.name == "fields":
                self._collect_fields(child, object_name)
            else:
                # Record types, list views, validation rules and friends are
                # recognised as present but not yet modelled.
                for member in self._iter_files(child):
                    self._unsupported(member)

    def _collect_fields(self, directory: Path, object_name: str) -> None:
        for child in sorted(directory.iterdir(), key=lambda p: p.name):
            if not child.is_file():
                continue
            if not child.name.endswith(".field-meta.xml"):
                self._unsupported(child)
                continue
            if not self.gate.allow_file(child):
                continue
            payload = self.gate.read_bytes(child)
            if payload is None:
                continue
            field_name = child.name[: -len(".field-meta.xml")]
            self._add(
                Component(
                    type=ComponentType.CUSTOM_FIELD,
                    name=f"{object_name}.{field_name}",
                    path=relative_posix(child, self.root),
                    files=(relative_posix(child, self.root),),
                    size_bytes=len(payload),
                    content_hash=hash_bytes(payload),
                )
            )

    # -- files -----------------------------------------------------------

    def _visit_file(self, path: Path) -> None:
        name = path.name

        if name.endswith(COMPANION_SUFFIXES):
            # Attached to a component collected elsewhere; not a component.
            return

        component_type = self._type_for(name)
        if component_type is None:
            self._unsupported(path)
            return

        if not self.gate.allow_file(path):
            return

        payload = self.gate.read_bytes(path)
        if payload is None:
            return

        suffix = self._matched_suffix(name)
        base_name = name[: -len(suffix)]

        files = [relative_posix(path, self.root)]
        size = len(payload)
        hashes = [hash_bytes(payload)]

        companion = self._companion_for(path, component_type)
        if companion is not None and companion.is_file() and self.gate.allow_file(companion):
            companion_bytes = self.gate.read_bytes(companion)
            if companion_bytes is not None:
                files.append(relative_posix(companion, self.root))
                size += len(companion_bytes)
                hashes.append(hash_bytes(companion_bytes))

        is_test = False
        if component_type is ComponentType.APEX_CLASS:
            is_test = _looks_like_test_class(payload)

        self._add(
            Component(
                type=component_type,
                name=base_name,
                path=relative_posix(path, self.root),
                files=tuple(files),
                size_bytes=size,
                content_hash=combine_hashes(hashes),
                is_test=is_test,
            )
        )

    @staticmethod
    def _type_for(name: str) -> ComponentType | None:
        for suffix, component_type in SUFFIX_TYPES.items():
            if name.endswith(suffix):
                return component_type
        return None

    @staticmethod
    def _matched_suffix(name: str) -> str:
        for suffix in SUFFIX_TYPES:
            if name.endswith(suffix):
                return suffix
        raise AssertionError(f"no suffix matched {name!r}")

    @staticmethod
    def _companion_for(path: Path, component_type: ComponentType) -> Path | None:
        if component_type is ComponentType.APEX_CLASS:
            return path.with_name(path.name + "-meta.xml")
        if component_type is ComponentType.APEX_TRIGGER:
            return path.with_name(path.name + "-meta.xml")
        return None

    # -- helpers ---------------------------------------------------------

    def _gather_files(self, directory: Path) -> list[tuple[str, int, str]]:
        gathered: list[tuple[str, int, str]] = []
        for member in self._iter_files(directory):
            if not self.gate.allow_file(member):
                continue
            payload = self.gate.read_bytes(member)
            if payload is None:
                continue
            gathered.append((relative_posix(member, self.root), len(payload), hash_bytes(payload)))
        return sorted(gathered)

    def _iter_files(self, directory: Path):
        try:
            entries = sorted(directory.iterdir(), key=lambda p: p.name)
        except OSError as exc:
            self.gate.warn(WarningCode.UNREADABLE_FILE, directory, str(exc))
            return
        for entry in entries:
            if entry.is_dir():
                if self.gate.allow_directory(entry):
                    yield from self._iter_files(entry)
            else:
                yield entry

    def _unsupported(self, path: Path) -> None:
        self.gate.warn(
            WarningCode.UNSUPPORTED_METADATA,
            path,
            "no inventory rule for this file type",
        )

    def _add(self, component: Component) -> None:
        self.components.append(component)
        head = component.path.split("/", 1)[0]
        self._packages_with_components.add(head)


def _looks_like_test_class(payload: bytes) -> bool:
    """Heuristic test-class detection for the inventory stage.

    This looks for the ``@IsTest`` annotation anywhere in the source, so a
    mention inside a comment would produce a false positive. That is acceptable
    here because the inventory only needs a hint; the Apex parser replaces this
    with an annotation read from the parsed declaration.
    """
    try:
        text = payload.decode("utf-8")
    except UnicodeDecodeError:
        return False
    return "@istest" in text.lower()
