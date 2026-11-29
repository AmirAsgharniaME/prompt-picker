#!/usr/bin/env python3
"""Load the selected project's built-in and manifest-defined prompt sources."""

from __future__ import annotations

from dataclasses import asdict, dataclass
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import posixpath
import re
import stat
import sys
import tempfile
from typing import Any


MANIFEST_NAME = ".prompt_sources.json"
BUILTIN_FILEPATH_ID = "builtin.filepath"
PARSER_FILEPATH_INVENTORY = "filepath_inventory"
PARSER_MARKDOWN_SECTION_TABLE = "markdown_section_table"
SUPPORTED_PARSER_TYPES = (
    PARSER_FILEPATH_INVENTORY,
    PARSER_MARKDOWN_SECTION_TABLE,
)
# Retained as the stable identity for saved selections and prompts created
# before the Theory Guide source became project-managed.
BUILTIN_THEORY_ID = "builtin.theory-guide-sections"
THEORY_MIGRATION_MARKER = ".prompt_sources.theory-guide-v1-migrated"
SUPPORTED_ROLES = frozenset(("target", "reference"))


@dataclass(frozen=True)
class SourceItem:
    """A stable selectable item and the small locator sent to prompt renderers."""

    id: str
    source_id: str
    display_label: str
    origin_path: str
    line: int
    locator: dict[str, str]
    allowed_roles: tuple[str, ...]
    prompt_reference: dict[str, str]


@dataclass(frozen=True)
class Source:
    """A normalized source definition, independent of any selection interface."""

    id: str
    display_label: str
    origin_kind: str
    origin_path: str
    parser_type: str
    parser_options: dict[str, str]
    allowed_roles: tuple[str, ...]
    items: tuple[SourceItem, ...]


@dataclass(frozen=True)
class SourceCatalog:
    """Sources and diagnostics loaded from one already-selected project root."""

    sources: tuple[Source, ...]
    diagnostics: tuple[str, ...]

    def to_dict(self) -> dict[str, Any]:
        return {
            "sources": [asdict(source) for source in self.sources],
            "diagnostics": list(self.diagnostics),
        }


def _stable_id(source_id: str, kind: str, identity: str) -> str:
    digest = hashlib.sha256(identity.encode("utf-8")).hexdigest()
    return f"{source_id}:{kind}:{digest}"


def _inside_root(root: Path, relative_path: Any, description: str,
                 diagnostics: list[str], require_file: bool = True) -> Path | None:
    """Resolve a portable relative path and reject absolute or escaping paths."""
    if not isinstance(relative_path, str) or not relative_path.strip():
        diagnostics.append(f"{description}: path must be a non-empty relative path.")
        return None
    if "\\" in relative_path or re.match(r"^[A-Za-z]:", relative_path):
        diagnostics.append(f"{description}: path must use root-relative '/' separators.")
        return None
    relative = PurePosixPath(relative_path)
    if relative.is_absolute():
        diagnostics.append(f"{description}: absolute paths are not allowed: {relative_path!r}.")
        return None

    try:
        candidate = root.joinpath(*relative.parts)
        resolved = candidate.resolve(strict=False)
        resolved.relative_to(root)
    except (OSError, RuntimeError, ValueError):
        diagnostics.append(f"{description}: path escapes the selected project root: {relative_path!r}.")
        return None

    if require_file and not resolved.is_file():
        diagnostics.append(f"{description}: file does not exist: {relative_path!r}.")
        return None
    return resolved


def _manifest_relative_spelling(value: str) -> str:
    """Normalize a validated manifest path without resolving its symlinks."""
    return posixpath.normpath(PurePosixPath(value).as_posix())


def _legacy_theory_entry() -> dict[str, Any]:
    """Return the original section-index source definition for migration."""
    return {
        "id": BUILTIN_THEORY_ID,
        "path": "Theory_Guide_Sections.md",
        "displayName": "Theory Guide Sections",
        "parser": {
            "type": PARSER_MARKDOWN_SECTION_TABLE,
            "options": {"contentPath": "Theory_Guide.md"},
        },
        "allowedRoles": ["target", "reference"],
    }


def _write_migration_marker(root: Path) -> None:
    """Atomically record completion outside the strict v1 manifest schema."""
    destination = root / THEORY_MIGRATION_MARKER
    descriptor, temporary = tempfile.mkstemp(prefix=".prompt-sources-migration-", dir=root)
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8", newline="\n") as stream:
            stream.write("theory-guide-sections-v1\n")
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, destination)
    except BaseException:
        try:
            os.unlink(temporary)
        except OSError:
            pass
        raise


def _migrate_legacy_theory_source(root: Path, diagnostics: list[str]) -> None:
    """Move the old auto-registered section source into this root's manifest once."""
    marker = root / THEORY_MIGRATION_MARKER
    if marker.is_symlink():
        diagnostics.append(f"Cannot migrate the legacy Theory Guide source: {THEORY_MIGRATION_MARKER} must not be a symbolic link.")
        return
    if marker.exists():
        try:
            if marker.is_file() and marker.read_text(encoding="utf-8") == "theory-guide-sections-v1\n":
                return
        except (OSError, UnicodeError):
            pass
        diagnostics.append(f"Cannot migrate the legacy Theory Guide source: {THEORY_MIGRATION_MARKER} is invalid.")
        return

    # Migration is only for an already-selected project root, and only when
    # the same two guide files that enabled the old source are present.
    guide_diagnostics: list[str] = []
    index_path = _inside_root(root, "Theory_Guide_Sections.md", "Legacy Theory Guide index", guide_diagnostics)
    content_path = _inside_root(root, "Theory_Guide.md", "Legacy Theory Guide content", guide_diagnostics)
    if index_path is None or content_path is None:
        diagnostics.extend(message for message in guide_diagnostics
                           if "file does not exist" not in message)
        return

    try:
        manifest = _read_editable_manifest(root)
        entries = manifest["sources"]
        entry_ids: set[str] = set()
        validated_sources: list[Source] = []
        for index, entry in enumerate(entries, 1):
            entry_diagnostics: list[str] = []
            validated = _validate_manifest_entry(entry, index, root, entry_diagnostics)
            if validated is None:
                raise ValueError(
                    f"{MANIFEST_NAME} source entry {index} is malformed: "
                    + " ".join(entry_diagnostics))
            source, parser_diagnostics = validated
            fatal_diagnostics = [message for message in parser_diagnostics
                                 if "duplicate file item identities" not in message
                                 and "duplicate section item identities" not in message]
            if fatal_diagnostics:
                raise ValueError(
                    f"{MANIFEST_NAME} source entry {index} is malformed: "
                    + " ".join(fatal_diagnostics))
            if source.id == BUILTIN_FILEPATH_ID:
                raise ValueError(
                    f"{MANIFEST_NAME} source entry {index} uses the reserved FILEPATH source ID.")
            if source.id in entry_ids:
                raise ValueError(
                    f"{MANIFEST_NAME} contains duplicate source ID {source.id!r}.")
            entry_ids.add(source.id)
            validated_sources.append(source)
        expected = ("Theory_Guide_Sections.md", PARSER_MARKDOWN_SECTION_TABLE,
                    (("contentPath", "Theory_Guide.md"),),
                    frozenset(("target", "reference")))
        equivalent = any(
            (source.origin_path, source.parser_type,
             tuple(sorted(source.parser_options.items())),
             frozenset(source.allowed_roles)) == expected
            for source in validated_sources)
        if not equivalent:
            entry = _legacy_theory_entry()
            manifest["sources"].append(
                _canonical_manifest_entry(root, entry, entries))
            _write_editable_manifest(root, manifest)
        _write_migration_marker(root)
    except (OSError, ValueError) as error:
        diagnostics.append(
            f"Could not migrate the legacy Theory Guide source for this project: {error}."
        )


def _identity_path(path: str) -> str:
    """Normalize inventory paths for stable item identities."""
    return posixpath.normpath(path)


def _raw_awk_record(fields: list[str]) -> str:
    """Rebuild awk's $0 after the existing parser trims its first three fields."""
    trimmed = fields[:]
    for index in range(min(3, len(trimmed))):
        trimmed[index] = trimmed[index].strip()
    return " | ".join(trimmed)


def parse_filepath_inventory(path: Path, source_id: str, allowed_roles: tuple[str, ...],
                             origin_path: str) -> tuple[tuple[SourceItem, ...], list[str]]:
    """Parse rows using the same accepted rows and raw-row fallback as the picker."""
    items: list[SourceItem] = []
    diagnostics: list[str] = []
    try:
        with path.open(encoding="utf-8", newline="") as stream:
            lines = [line[:-1] if line.endswith("\n") else line for line in stream]
    except (OSError, UnicodeError) as error:
        return (), [f"Could not read source {origin_path!r}: {error}."]

    candidate_items: list[SourceItem] = []
    for number, raw in enumerate(lines, 1):
        if not raw.strip() or raw.lstrip().startswith(("#", "-", "=")):
            continue
        fields = raw.split("|")
        trimmed = fields[:]
        for index in range(min(3, len(trimmed))):
            trimmed[index] = trimmed[index].strip()

        if len(trimmed) >= 3 and all(trimmed[index] for index in range(3)):
            kind, label, item_path = trimmed[:3]
            display = f"{kind} | {label} | {item_path}"
        elif trimmed and trimmed[0]:
            raw_record = _raw_awk_record(fields)
            display = f"<<RAW>> | {raw_record} | {raw_record}"
            kind, label, item_path = display.split("|", 2)
            kind, label, item_path = kind.strip(), label.strip(), item_path.strip()
        else:
            continue

        normalized_path = _identity_path(item_path)
        candidate_items.append(SourceItem(
            id=_stable_id(source_id, "file", normalized_path),
            source_id=source_id,
            display_label=display,
            origin_path=origin_path,
            line=number,
            locator={"kind": "file", "path": item_path, "type": kind, "label": label},
            allowed_roles=allowed_roles,
            prompt_reference={"kind": "file", "path": item_path},
        ))

    counts: dict[str, int] = {}
    for item in candidate_items:
        counts[item.id] = counts.get(item.id, 0) + 1
    duplicate_ids = {item_id for item_id, count in counts.items() if count > 1}
    if duplicate_ids:
        duplicate_rows = [str(item.line) for item in candidate_items if item.id in duplicate_ids]
        diagnostics.append(
            f"Source {source_id!r} has duplicate file item identities on rows "
            f"{', '.join(duplicate_rows)}; ambiguous rows were omitted."
        )
    items.extend(item for item in candidate_items if item.id not in duplicate_ids)
    return tuple(items), diagnostics


def parse_markdown_section_table(
    path: Path,
    source_id: str,
    allowed_roles: tuple[str, ...],
    origin_path: str,
    content_path: str,
) -> tuple[tuple[SourceItem, ...], list[str]]:
    """Parse the inspected linked-title/Level table format."""
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except (OSError, UnicodeError) as error:
        return (), [f"Could not read source {origin_path!r}: {error}."]

    header_index: int | None = None
    columns: list[str] | None = None
    for index, raw in enumerate(lines):
        stripped = raw.strip()
        if not stripped.startswith("|"):
            continue
        cells = [cell.strip() for cell in stripped.strip("|").split("|")]
        if cells and cells[0].casefold() == "section title":
            header_index, columns = index, cells
            break

    if header_index is None or columns is None or "level" not in [cell.casefold() for cell in columns]:
        return (), [f"Malformed section table {origin_path!r}: no Section Title/Level table header."]

    title_column = next(i for i, cell in enumerate(columns) if cell.casefold() == "section title")
    level_column = next(i for i, cell in enumerate(columns) if cell.casefold() == "level")
    rows: list[tuple[int, str, str, str]] = []
    for number, raw in enumerate(lines[header_index + 1:], header_index + 2):
        stripped = raw.strip()
        if not stripped.startswith("|"):
            if rows:
                break
            continue
        cells = [cell.strip() for cell in stripped.strip("|").split("|")]
        if all(re.fullmatch(r":?-{3,}:?", cell) for cell in cells):
            continue
        if len(cells) <= max(title_column, level_column):
            return (), [f"Malformed section table {origin_path!r}, row {number}: missing required columns."]
        if cells[0].casefold() == "section title":
            continue
        match = re.fullmatch(r"\[([^\]]+)\]\(([^)]+)\)", cells[title_column])
        level = cells[level_column]
        if not match or not re.fullmatch(r"H[1-6]", level):
            return (), [
                f"Malformed section table {origin_path!r}, row {number}: "
                "expected a linked title and heading level."
            ]
        title, link = match.groups()
        expected_prefix = content_path + "#"
        if not link.startswith(expected_prefix):
            return (), [
                f"Malformed section table {origin_path!r}, row {number}: "
                f"link must point into {content_path!r}."
            ]
        rows.append((number, title, level, link))

    if not rows:
        return (), [f"Malformed section table {origin_path!r}: no section rows."]

    candidate_items: list[SourceItem] = []
    for number, title, level, link in rows:
        anchor = link.split("#", 1)[1]
        indent = "  " * max(0, int(level[1]) - 2)
        display = f"{indent}{level}  {title}  [{anchor}]"
        identity = f"{content_path}#{anchor}"
        candidate_items.append(SourceItem(
            id=_stable_id(source_id, "section", identity),
            source_id=source_id,
            display_label=display,
            origin_path=origin_path,
            line=number,
            locator={
                "kind": "section", "index_path": origin_path,
                "content_path": content_path, "heading": title,
                "level": level, "anchor": anchor,
            },
            allowed_roles=allowed_roles,
            prompt_reference={
                "kind": "section", "index_path": origin_path,
                "content_path": content_path, "heading": title,
                "level": level, "anchor": anchor,
            },
        ))

    counts: dict[str, int] = {}
    for item in candidate_items:
        counts[item.id] = counts.get(item.id, 0) + 1
    duplicate_ids = {item_id for item_id, count in counts.items() if count > 1}
    diagnostics: list[str] = []
    if duplicate_ids:
        duplicate_rows = [str(item.line) for item in candidate_items if item.id in duplicate_ids]
        diagnostics.append(
            f"Source {source_id!r} has duplicate section item identities on rows "
            f"{', '.join(duplicate_rows)}; ambiguous rows were omitted."
        )
    items = tuple(item for item in candidate_items if item.id not in duplicate_ids)
    return items, diagnostics


def _make_source(source_id: str, display_name: str, origin_kind: str, origin_path: str,
                 parser_type: str, parser_options: dict[str, str], roles: tuple[str, ...],
                 source_file: Path, content_file: Path | None = None) -> tuple[Source, list[str]]:
    if parser_type == PARSER_FILEPATH_INVENTORY:
        items, diagnostics = parse_filepath_inventory(source_file, source_id, roles, origin_path)
    else:
        assert content_file is not None
        content_path = parser_options["contentPath"]
        items, diagnostics = parse_markdown_section_table(
            source_file, source_id, roles, origin_path, content_path)
    return Source(source_id, display_name, origin_kind, origin_path, parser_type,
                  parser_options, roles, items), diagnostics


def _validate_manifest_entry(entry: Any, index: int, root: Path,
                             diagnostics: list[str]) -> tuple[Source, list[str]] | None:
    label = f"Manifest source entry {index}"
    if not isinstance(entry, dict):
        diagnostics.append(f"{label}: expected an object.")
        return None
    required = {"id", "path", "displayName", "parser", "allowedRoles"}
    unknown = set(entry) - required
    missing = required - set(entry)
    if missing:
        diagnostics.append(f"{label}: missing required field(s): {', '.join(sorted(missing))}.")
    if unknown:
        diagnostics.append(f"{label}: unknown field(s): {', '.join(sorted(unknown))}.")
    if missing or unknown:
        return None

    source_id = entry["id"]
    if not isinstance(source_id, str) or not source_id.strip():
        diagnostics.append(f"{label}: id must be a non-empty string.")
        return None
    source_id = source_id.strip()
    display_name = entry["displayName"]
    if not isinstance(display_name, str) or not display_name.strip():
        diagnostics.append(f"Manifest source {source_id!r}: displayName must be a non-empty string.")
        return None
    display_name = display_name.strip()

    roles_value = entry["allowedRoles"]
    if (not isinstance(roles_value, list) or not roles_value
            or any(not isinstance(role, str) or role not in SUPPORTED_ROLES for role in roles_value)
            or len(set(roles_value)) != len(roles_value)):
        diagnostics.append(
            f"Manifest source {source_id!r}: allowedRoles must contain unique 'target' and/or 'reference' values."
        )
        return None
    roles = tuple(roles_value)

    parser = entry["parser"]
    if not isinstance(parser, dict) or set(parser) != {"type", "options"}:
        diagnostics.append(
            f"Manifest source {source_id!r}: parser must contain exactly 'type' and 'options'."
        )
        return None
    parser_type = parser["type"]
    options = parser["options"]
    if parser_type not in SUPPORTED_PARSER_TYPES:
        diagnostics.append(f"Manifest source {source_id!r}: unsupported parser type {parser_type!r}.")
        return None
    if not isinstance(options, dict):
        diagnostics.append(f"Manifest source {source_id!r}: parser options must be an object.")
        return None
    if parser_type == PARSER_FILEPATH_INVENTORY and options:
        diagnostics.append(f"Manifest source {source_id!r}: filepath_inventory accepts no options.")
        return None
    if parser_type == PARSER_MARKDOWN_SECTION_TABLE:
        if set(options) != {"contentPath"}:
            diagnostics.append(
                f"Manifest source {source_id!r}: markdown_section_table options must contain only 'contentPath'."
            )
            return None
        if not isinstance(options.get("contentPath"), str) or not options["contentPath"].strip():
            diagnostics.append(f"Manifest source {source_id!r}: contentPath must be a non-empty relative path.")
            return None

    source_file = _inside_root(root, entry["path"], f"Manifest source {source_id!r}", diagnostics)
    if source_file is None:
        return None
    origin_path = _manifest_relative_spelling(entry["path"])
    parser_options: dict[str, str] = {}
    content_file = None
    if parser_type == PARSER_MARKDOWN_SECTION_TABLE:
        configured_content = options["contentPath"]
        content_file = _inside_root(
            root, configured_content, f"Manifest source {source_id!r} contentPath", diagnostics)
        if content_file is None:
            return None
        content_path = _manifest_relative_spelling(configured_content)
        parser_options = {"contentPath": content_path}
    source, parser_diagnostics = _make_source(
        source_id, display_name, "manifest", origin_path, parser_type,
        parser_options, roles, source_file, content_file)
    diagnostics.extend(parser_diagnostics)
    fatal_parser_diagnostics = [
        message for message in parser_diagnostics
        if "duplicate file item identities" not in message
        and "duplicate section item identities" not in message
    ]
    if fatal_parser_diagnostics:
        diagnostics.append(f"Manifest source {source_id!r} was omitted because its source could not be parsed.")
        return None
    return source, []


def _load_manifest(root: Path, diagnostics: list[str]) -> list[Source]:
    manifest_file = root / MANIFEST_NAME
    if not manifest_file.exists() and not manifest_file.is_symlink():
        return []
    resolved_manifest = _inside_root(root, MANIFEST_NAME, "Source manifest", diagnostics)
    if resolved_manifest is None:
        return []
    try:
        manifest = json.loads(resolved_manifest.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError) as error:
        diagnostics.append(f"Could not read {MANIFEST_NAME}: {error}.")
        return []
    if not isinstance(manifest, dict):
        diagnostics.append(f"{MANIFEST_NAME}: top level must be an object.")
        return []
    if set(manifest) != {"version", "sources"}:
        missing = {"version", "sources"} - set(manifest)
        unknown = set(manifest) - {"version", "sources"}
        if missing:
            diagnostics.append(f"{MANIFEST_NAME}: missing required field(s): {', '.join(sorted(missing))}.")
        if unknown:
            diagnostics.append(f"{MANIFEST_NAME}: unknown field(s): {', '.join(sorted(unknown))}.")
        return []
    if type(manifest["version"]) is not int or manifest["version"] != 1:
        diagnostics.append(f"{MANIFEST_NAME}: unsupported schema version {manifest['version']!r}; expected 1.")
        return []
    if not isinstance(manifest["sources"], list):
        diagnostics.append(f"{MANIFEST_NAME}: sources must be an array.")
        return []

    entries = manifest["sources"]
    ids: dict[str, list[int]] = {}
    for index, entry in enumerate(entries, 1):
        if isinstance(entry, dict) and isinstance(entry.get("id"), str) and entry["id"].strip():
            source_id = entry["id"].strip()
            ids.setdefault(source_id, []).append(index)
    duplicate_ids = {source_id for source_id, indexes in ids.items() if len(indexes) > 1}
    for source_id in sorted(duplicate_ids):
        diagnostics.append(
            f"{MANIFEST_NAME}: duplicate source id {source_id!r} in entries "
            f"{', '.join(map(str, ids[source_id]))}; all matching entries were omitted."
        )

    sources: list[Source] = []
    for index, entry in enumerate(entries, 1):
        entry_id = entry.get("id", "") if isinstance(entry, dict) else ""
        entry_id = entry_id.strip() if isinstance(entry_id, str) else ""
        if entry_id in duplicate_ids:
            continue
        validated = _validate_manifest_entry(entry, index, root, diagnostics)
        if validated is not None:
            source, source_diagnostics = validated
            sources.append(source)
            diagnostics.extend(source_diagnostics)
    return sources


def load_source_catalog(selected_root: str | os.PathLike[str]) -> SourceCatalog:
    """Load protected FILEPATH and managed sources from ``selected_root``."""
    diagnostics: list[str] = []
    try:
        root = Path(selected_root).resolve(strict=True)
    except (OSError, RuntimeError) as error:
        return SourceCatalog((), (f"Could not resolve selected project root: {error}.",))
    if not root.is_dir():
        return SourceCatalog((), (f"Selected project root is not a directory: {root}.",))

    sources: list[Source] = []
    filepath = _inside_root(root, "FILEPATH.md", "Built-in FILEPATH.md source", diagnostics)
    if filepath is not None:
        source, source_diagnostics = _make_source(
            BUILTIN_FILEPATH_ID, "FILEPATH.md", "builtin", "FILEPATH.md",
            PARSER_FILEPATH_INVENTORY, {}, ("target", "reference"), filepath)
        sources.append(source)
        diagnostics.extend(source_diagnostics)
        _migrate_legacy_theory_source(root, diagnostics)

    manifest_sources = _load_manifest(root, diagnostics)
    builtin_ids = {BUILTIN_FILEPATH_ID}
    colliding = [source for source in manifest_sources if source.id in builtin_ids]
    for source in colliding:
        diagnostics.append(
            f"Manifest source {source.id!r} conflicts with a reserved built-in source id; it was omitted."
        )
    builtin_fingerprints = {
        (source.origin_path, source.parser_type, tuple(sorted(source.parser_options.items()))): source.id
        for source in sources
    }
    for source in manifest_sources:
        if source.id in builtin_ids:
            continue
        fingerprint = (source.origin_path, source.parser_type,
                       tuple(sorted(source.parser_options.items())))
        builtin_id = builtin_fingerprints.get(fingerprint)
        if builtin_id:
            diagnostics.append(
                f"Manifest source {source.id!r} duplicates built-in source {builtin_id!r} "
                "by parser and paths; the built-in source was retained."
            )
            continue
        sources.append(source)
    return SourceCatalog(tuple(sources), tuple(diagnostics))


def _selected_project_root(selected_root: str | os.PathLike[str]) -> Path:
    """Resolve a selected FILEPATH.md root and reject arbitrary directories."""
    try:
        root = Path(selected_root).resolve(strict=True)
    except (OSError, RuntimeError) as error:
        raise ValueError(f"Could not resolve selected project root: {error}.") from error
    if not root.is_dir():
        raise ValueError(f"Selected project root is not a directory: {root}.")
    diagnostics: list[str] = []
    if _inside_root(root, "FILEPATH.md", "Selected project FILEPATH.md", diagnostics) is None:
        raise ValueError(" ".join(diagnostics))
    return root


def _read_editable_manifest(root: Path) -> dict[str, Any]:
    """Read a writable v1 manifest without discarding malformed project data."""
    manifest_path = root / MANIFEST_NAME
    if manifest_path.is_symlink():
        raise ValueError(f"{MANIFEST_NAME} must not be a symbolic link.")
    if not manifest_path.exists():
        return {"version": 1, "sources": []}
    if not manifest_path.is_file():
        raise ValueError(f"{MANIFEST_NAME} must be a regular file.")
    try:
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError) as error:
        raise ValueError(f"Could not read {MANIFEST_NAME}: {error}.") from error
    if not isinstance(manifest, dict) or set(manifest) != {"version", "sources"}:
        raise ValueError(f"{MANIFEST_NAME} must contain exactly 'version' and 'sources'.")
    if type(manifest["version"]) is not int or manifest["version"] != 1:
        raise ValueError(f"{MANIFEST_NAME} has unsupported schema version; expected 1.")
    if not isinstance(manifest["sources"], list):
        raise ValueError(f"{MANIFEST_NAME} sources must be an array.")
    return manifest


def _write_editable_manifest(root: Path, manifest: dict[str, Any]) -> None:
    """Atomically write a cleanly formatted manifest in the selected root."""
    destination = root / MANIFEST_NAME
    mode = 0o644
    if destination.exists():
        mode = stat.S_IMODE(destination.stat().st_mode)
    descriptor, temporary = tempfile.mkstemp(prefix=".prompt-sources-", dir=root)
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8", newline="\n") as stream:
            json.dump(manifest, stream, ensure_ascii=False, indent=2)
            stream.write("\n")
            stream.flush()
            os.fsync(stream.fileno())
        os.chmod(temporary, mode)
        os.replace(temporary, destination)
    except BaseException:
        try:
            os.unlink(temporary)
        except OSError:
            pass
        raise


def _canonical_manifest_entry(root: Path, entry: Any,
                              existing: list[Any] | None = None,
                              replacing_id: str | None = None) -> dict[str, Any]:
    """Validate and normalize one entry, including uniqueness and file paths."""
    if not isinstance(entry, dict):
        raise ValueError("Source entry must be an object.")
    source_id = entry.get("id")
    if not isinstance(source_id, str) or not source_id.strip():
        raise ValueError("Source ID must be a non-empty string.")
    source_id = source_id.strip()
    if source_id == BUILTIN_FILEPATH_ID:
        raise ValueError("That source ID is reserved for a protected built-in source.")
    for current in existing or []:
        if not isinstance(current, dict):
            continue
        current_id = current.get("id")
        if (isinstance(current_id, str) and current_id.strip() == source_id
                and source_id != replacing_id):
            raise ValueError(f"A source with ID {source_id!r} already exists.")

    diagnostics: list[str] = []
    validated = _validate_manifest_entry(entry, 1, root, diagnostics)
    if validated is None:
        raise ValueError(" ".join(diagnostics) or "Source entry is invalid.")

    source, parser_diagnostics = validated
    fatal = [message for message in parser_diagnostics
             if "duplicate file item identities" not in message
             and "duplicate section item identities" not in message]
    if fatal:
        raise ValueError(" ".join(fatal))
    return {
        "id": source.id,
        "path": source.origin_path,
        "displayName": source.display_label,
        "parser": {"type": source.parser_type, "options": source.parser_options},
        "allowedRoles": list(source.allowed_roles),
    }


def save_manifest_source(selected_root: str | os.PathLike[str], entry: Any,
                         replacing_id: str | None = None) -> dict[str, Any]:
    """Add or edit one source while preserving all unrelated manifest entries."""
    root = _selected_project_root(selected_root)
    manifest = _read_editable_manifest(root)
    entries = manifest["sources"]
    if replacing_id is not None:
        if not isinstance(replacing_id, str) or not replacing_id.strip():
            raise ValueError("The source to edit has no stable ID.")
        replacing_id = replacing_id.strip()
        if replacing_id == BUILTIN_FILEPATH_ID:
            raise ValueError("Built-in sources are protected and cannot be edited.")
        matches = [index for index, value in enumerate(entries)
                   if isinstance(value, dict) and isinstance(value.get("id"), str)
                   and value["id"].strip() == replacing_id]
        if len(matches) != 1:
            raise ValueError(f"Source ID {replacing_id!r} is missing or ambiguous in {MANIFEST_NAME}.")
        if not isinstance(entry, dict) or entry.get("id") != replacing_id:
            raise ValueError("An edited source must keep its existing stable ID.")
        position = matches[0]
    else:
        position = None

    canonical = _canonical_manifest_entry(
        root, entry, entries, replacing_id=replacing_id)
    if position is None:
        entries.append(canonical)
    else:
        entries[position] = canonical
    _write_editable_manifest(root, manifest)
    return canonical


def remove_manifest_source(selected_root: str | os.PathLike[str], source_id: str) -> None:
    """Remove exactly one custom source by stable ID; built-ins are immutable."""
    root = _selected_project_root(selected_root)
    if not isinstance(source_id, str) or not source_id.strip():
        raise ValueError("The selected source has no stable ID.")
    source_id = source_id.strip()
    if source_id == BUILTIN_FILEPATH_ID:
        raise ValueError("Built-in sources are protected and cannot be removed.")
    manifest = _read_editable_manifest(root)
    matches = [index for index, entry in enumerate(manifest["sources"])
               if isinstance(entry, dict) and isinstance(entry.get("id"), str)
               and entry["id"].strip() == source_id]
    if len(matches) != 1:
        raise ValueError(f"Source ID {source_id!r} is missing or ambiguous in {MANIFEST_NAME}.")
    del manifest["sources"][matches[0]]
    _write_editable_manifest(root, manifest)


def source_management_records(selected_root: str | os.PathLike[str]) -> list[dict[str, Any]]:
    """Return stable management rows, with FILEPATH protected and invalid rows visible."""
    root = _selected_project_root(selected_root)
    catalog = load_source_catalog(root)
    migration_error = next((message for message in catalog.diagnostics
                            if message.startswith((
                                "Could not migrate the legacy Theory Guide source",
                                "Cannot migrate the legacy Theory Guide source"))), None)
    if migration_error:
        raise ValueError(migration_error)
    manifest = _read_editable_manifest(root)
    records: list[dict[str, Any]] = []

    for source in catalog.sources:
        if source.origin_kind != "builtin":
            continue
        records.append({
            "identity": "source:" + source.id,
            "id": source.id,
            "displayName": source.display_label,
            "path": source.origin_path,
            "parserType": source.parser_type,
            "contentPath": source.parser_options.get("contentPath", ""),
            "allowedRoles": list(source.allowed_roles),
            "kind": "builtin",
            "editable": False,
            "status": "Built-in source (protected)",
            "entry": None,
        })

    counts: dict[str, int] = {}
    for entry in manifest["sources"]:
        if isinstance(entry, dict) and isinstance(entry.get("id"), str) and entry["id"].strip():
            key = entry["id"].strip()
            counts[key] = counts.get(key, 0) + 1

    # Group byte-for-byte equivalent malformed entries so their visual rows
    # also have stable identity when unrelated entries are edited or removed.
    seen_raw: set[str] = set()
    for index, entry in enumerate(manifest["sources"], 1):
        raw_key = json.dumps(entry, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
        if raw_key in seen_raw:
            continue
        seen_raw.add(raw_key)
        source_id = entry.get("id", "") if isinstance(entry, dict) else ""
        source_id = source_id.strip() if isinstance(source_id, str) else ""
        diagnostics: list[str] = []
        validated = _validate_manifest_entry(entry, index, root, diagnostics)
        editable = bool(source_id and counts.get(source_id) == 1
                        and source_id != BUILTIN_FILEPATH_ID)
        if source_id and counts.get(source_id, 0) > 1:
            diagnostics.append(f"Source ID {source_id!r} is duplicated; this row is read-only.")
        if source_id == BUILTIN_FILEPATH_ID:
            diagnostics.append("The FILEPATH built-in ID is reserved; this row is read-only.")
        if validated is not None:
            source, parser_diagnostics = validated
            if not source.items:
                diagnostics.append("This source currently has no selectable items.")
            builtin_match = next((record for record in records
                                  if record["kind"] == "builtin"
                                  and record["path"] == source.origin_path
                                  and record["parserType"] == source.parser_type
                                  and record["contentPath"] == source.parser_options.get("contentPath", "")), None)
            if builtin_match:
                diagnostics.append(
                    f"Duplicates protected built-in {builtin_match['displayName']}; built-in remains active.")
            diagnostics.extend(parser_diagnostics)
        status = "; ".join(dict.fromkeys(diagnostics)) or "Available"
        if source_id and counts.get(source_id, 0) == 1:
            identity = "source:manifest:" + source_id
        else:
            digest = hashlib.sha256(raw_key.encode("utf-8")).hexdigest()
            identity = "source:invalid:" + digest
        display_name = (entry.get("displayName", "") if isinstance(entry, dict) else "")
        display_name = display_name.strip() if isinstance(display_name, str) else ""
        parser = entry.get("parser", {}) if isinstance(entry, dict) else {}
        parser_type = parser.get("type", "") if isinstance(parser, dict) else ""
        options = parser.get("options", {}) if isinstance(parser, dict) else {}
        content_path = options.get("contentPath", "") if isinstance(options, dict) else ""
        path = entry.get("path", "") if isinstance(entry, dict) else ""
        records.append({
            "identity": identity,
            "id": source_id,
            "displayName": display_name or f"Invalid manifest entry {index}",
            "path": path if isinstance(path, str) else "",
            "parserType": parser_type if isinstance(parser_type, str) else "",
            "contentPath": content_path if isinstance(content_path, str) else "",
            "allowedRoles": entry.get("allowedRoles", []) if isinstance(entry, dict) else [],
            "kind": "manifest",
            "editable": editable,
            "status": status,
            "entry": entry,
        })
    return records


def main(argv: list[str] | None = None) -> int:
    import argparse

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", required=True, help="already-selected project root")
    args = parser.parse_args(argv)
    catalog = load_source_catalog(args.root)
    for diagnostic in catalog.diagnostics:
        print(f"Prompt Picker source catalog: {diagnostic}", file=sys.stderr)
    print(json.dumps(catalog.to_dict(), ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
