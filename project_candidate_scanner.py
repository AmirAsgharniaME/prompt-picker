#!/usr/bin/env python3
"""Lazily discover selectable entities in an already selected project root."""

from __future__ import annotations

from dataclasses import asdict, dataclass
import fnmatch
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys
from typing import Any


PARSER_DYNAMIC_PROJECT = "dynamic_project"
METADATA_DIRECTORIES = frozenset({
    ".git", ".hg", ".svn", ".bzr", ".idea", ".vscode",
    "__pycache__", ".pytest_cache", ".mypy_cache", ".ruff_cache",
})
SUPPORTED_ROLES = ("target", "reference")
_HEADING = re.compile(r"^ {0,3}(#{1,3})[ \t]+(.+?)\s*#*[ \t]*$")


@dataclass(frozen=True)
class CandidateItem:
    """One selectable project item; source_id identifies its discovery origin."""

    id: str
    source_id: str
    display_label: str
    origin_path: str
    line: int
    locator: dict[str, Any]
    allowed_roles: tuple[str, ...]
    prompt_reference: dict[str, Any]
    available_sources: tuple[str, ...] = ("tree",)


@dataclass(frozen=True)
class ProjectDiscovery:
    """Discovery metadata for the active project tree."""

    id: str
    display_label: str
    origin_kind: str
    origin_path: str
    parser_type: str
    parser_options: dict[str, str]
    allowed_roles: tuple[str, ...]
    candidates: tuple[CandidateItem, ...]

    @property
    def items(self):
        """Compatibility alias for callers using the original scanner model."""
        return self.candidates


@dataclass(frozen=True)
class ProjectScan:
    """Discovered project roots and diagnostics from one selected root."""

    discoveries: tuple[ProjectDiscovery, ...]
    diagnostics: tuple[str, ...]

    @property
    def sources(self):
        """Compatibility alias for the original source-catalog model."""
        return self.discoveries

    def to_dict(self) -> dict[str, Any]:
        # Keep the original JSON envelope for the Bash worker and older clients.
        # Here "source" means only project discovery provenance.
        return {
            "sources": [{
                **{key: value for key, value in asdict(discovery).items()
                   if key != "candidates"},
                "items": [asdict(candidate) for candidate in discovery.candidates],
            } for discovery in self.discoveries],
            "diagnostics": list(self.diagnostics),
        }


# Keep Python imports working for callers of the pre-alignment scanner API.
SourceItem = CandidateItem
Source = ProjectDiscovery
SourceCatalog = ProjectScan


def _stable_id(kind: str, identity: str) -> str:
    digest = hashlib.sha256(identity.encode("utf-8", errors="surrogatepass")).hexdigest()
    return f"project:{kind}:{digest}"


def _safe_display_label(label: str) -> str:
    """Keep control characters in filenames from splitting GTK menu rows."""
    return "".join(f"\\x{ord(character):02x}" if ord(character) < 32 or ord(character) == 127
                   else character for character in label)


def _git_ignored_paths(root: Path) -> set[str] | None:
    """Get ignored paths from Git in one call, with ignored directories collapsed."""
    try:
        result = subprocess.run(
            ["git", "-C", str(root), "ls-files", "--others", "--ignored",
             "--exclude-standard", "--directory", "-z"],
            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, check=False,
            timeout=2,
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    if result.returncode:
        return None
    return {value.rstrip("/") for value in result.stdout.decode(
        "utf-8", errors="surrogateescape").split("\0") if value}


def _git_changed_paths(root: Path) -> set[str] | None:
    """Return readable changed paths from porcelain output, preserving odd names."""
    try:
        result = subprocess.run(
            ["git", "-C", str(root), "status", "--porcelain=v1", "--untracked-files=all", "-z"],
            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, check=False, timeout=3,
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    if result.returncode:
        return None
    fields = result.stdout.decode("utf-8", errors="surrogateescape").split("\0")
    changed: set[str] = set()
    index = 0
    while index < len(fields) and fields[index]:
        entry = fields[index]
        index += 1
        if len(entry) < 4:
            continue
        status, path = entry[:2], entry[3:]
        # In -z output the destination path is the status record's path. Rename
        # and copy records have one additional NUL field containing the origin.
        if "R" in status or "C" in status:
            index += 1
        if "D" not in status and path:
            changed.add(path.replace(os.sep, "/"))
    return changed


def _git_local_branches(root: Path) -> list[str]:
    """Return local branch names, or an empty list when Git is unavailable."""
    try:
        result = subprocess.run(
            ["git", "-C", str(root), "branch", "--format=%(refname:short)"],
            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, check=False, timeout=3,
        )
    except (OSError, subprocess.TimeoutExpired):
        return []
    if result.returncode:
        return []
    return [name for name in result.stdout.decode(
        "utf-8", errors="surrogateescape").splitlines() if name]


def _read_ignore_rules(directory: Path, relative_dir: str) -> list[tuple[str, str, bool, bool]]:
    """Read basic gitignore rules for projects that are not Git worktrees."""
    ignore_file = directory / ".gitignore"
    try:
        lines = ignore_file.read_text(encoding="utf-8").splitlines()
    except (OSError, UnicodeError):
        return []
    rules = []
    for raw in lines:
        if not raw or raw.startswith("#"):
            continue
        negate = raw.startswith("!")
        pattern = raw[1:] if negate else raw
        if pattern.startswith("\\#") or pattern.startswith("\\!"):
            pattern = pattern[1:]
        if not pattern:
            continue
        directory_only = pattern.endswith("/")
        pattern = pattern.strip("/")
        rules.append((relative_dir, pattern, negate, directory_only))
    return rules


def _matches_ignore(path: str, is_directory: bool,
                    rules: list[tuple[str, str, bool, bool]]) -> bool:
    ignored = False
    parts = path.split("/")
    for base, pattern, negate, directory_only in rules:
        if directory_only and not is_directory:
            continue
        if base and not (path == base or path.startswith(base + "/")):
            continue
        relative = path[len(base) + 1:] if base else path
        if "/" in pattern:
            matches = fnmatch.fnmatchcase(relative, pattern)
        else:
            matches = any(fnmatch.fnmatchcase(part, pattern) for part in relative.split("/"))
        if matches:
            ignored = not negate
    return ignored


def _markdown_headings(path: Path, relative: str, diagnostics: list[str]) -> list[tuple[int, int, str, str]]:
    """Return ATX H1-H3 headings, excluding fenced code blocks."""
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except (OSError, UnicodeError) as error:
        diagnostics.append(f"Could not read Markdown file {relative!r}: {error}.")
        return []
    results: list[tuple[int, int, str, str]] = []
    fence_character = ""
    fence_length = 0
    slug_counts: dict[str, int] = {}
    for number, line in enumerate(lines, 1):
        fence = re.match(r"^ {0,3}(`{3,}|~{3,})", line)
        if fence:
            marker = fence.group(1)
            if not fence_character:
                fence_character, fence_length = marker[0], len(marker)
            elif marker[0] == fence_character and len(marker) >= fence_length:
                fence_character, fence_length = "", 0
            continue
        if fence_character:
            continue
        match = _HEADING.match(line)
        if not match:
            continue
        title = match.group(2).strip()
        if not title:
            continue
        level = len(match.group(1))
        slug = re.sub(r"[^\w\- ]", "", title.casefold(), flags=re.UNICODE)
        slug = re.sub(r"[\s]+", "-", slug).strip("-") or "section"
        duplicate = slug_counts.get(slug, 0)
        slug_counts[slug] = duplicate + 1
        anchor = slug if duplicate == 0 else f"{slug}-{duplicate}"
        results.append((number, level, title, anchor))
    return results


def scan_project_candidates(selected_root: str | os.PathLike[str]) -> ProjectScan:
    """Scan the active root once and return all universal target/reference candidates."""
    diagnostics: list[str] = []
    try:
        root = Path(selected_root).resolve(strict=True)
    except (OSError, RuntimeError) as error:
        return ProjectScan((), (f"Could not resolve selected project root: {error}.",))
    if not root.is_dir():
        return ProjectScan((), (f"Selected project root is not a directory: {root}.",))

    ignored = _git_ignored_paths(root)
    changed_paths = _git_changed_paths(root)
    local_branches = _git_local_branches(root)
    candidates: list[CandidateItem] = []
    discovery_id = "project.dynamic"

    def add_item(kind: str, relative: str, label: str, locator: dict[str, Any],
                 line: int = 0) -> str:
        stable_part = locator.get("anchor", "") if kind == "heading" else relative
        identity = f"{kind}\0{relative}\0{stable_part}"
        item_id = _stable_id(kind, identity)
        available_sources = ["tree"]
        if kind == "directory":
            available_sources.append("directories")
        if kind in ("file", "heading") and relative.casefold().endswith((".md", ".markdown")):
            available_sources.append("markdown")
        if kind == "file" and changed_paths is not None and relative in changed_paths:
            available_sources.append("git_changed")
        candidates.append(CandidateItem(
            id=item_id, source_id=discovery_id, display_label=_safe_display_label(label),
            origin_path=relative, line=line, locator=locator,
            allowed_roles=SUPPORTED_ROLES,
            prompt_reference={
                "kind": kind,
                **locator,
                **({"is_markdown": relative.casefold().endswith((".md", ".markdown"))}
                   if kind == "file" else {}),
            },
            available_sources=tuple(available_sources),
        ))
        return item_id

    def visit(directory: Path, relative_dir: str, inherited_rules: list[tuple[str, str, bool, bool]]) -> None:
        rules = list(inherited_rules)
        if ignored is None:
            rules.extend(_read_ignore_rules(directory, relative_dir))
        try:
            with os.scandir(directory) as scanner:
                entries = sorted(scanner, key=lambda entry: entry.name.casefold())
        except OSError as error:
            diagnostics.append(f"Could not scan directory {relative_dir or '.'!r}: {error}.")
            return

        for entry in entries:
            relative = f"{relative_dir}/{entry.name}" if relative_dir else entry.name
            if entry.name in METADATA_DIRECTORIES:
                continue
            try:
                is_directory = entry.is_dir(follow_symlinks=True)
                resolved = Path(entry.path).resolve(strict=False)
                resolved.relative_to(root)
            except (OSError, RuntimeError, ValueError):
                continue
            normalized = relative.replace(os.sep, "/")
            if ignored is not None:
                if any(normalized == candidate or normalized.startswith(candidate + "/")
                       for candidate in ignored):
                    continue
            elif _matches_ignore(normalized, is_directory, rules):
                continue

            if is_directory:
                add_item("directory", normalized, f"📁 {normalized}/",
                         {"kind": "directory", "path": normalized})
                # Directory symlinks are selectable but are not traversed.
                if not entry.is_symlink():
                    visit(Path(entry.path), normalized, rules)
                continue

            icon = "📝" if entry.name.casefold().endswith((".md", ".markdown")) else "📄"
            badge = " [changed]" if changed_paths is not None and normalized in changed_paths else ""
            add_item("file", normalized, f"{icon} {normalized}{badge}",
                     {"kind": "file", "path": normalized})
            if entry.name.casefold().endswith((".md", ".markdown")) and resolved.is_file():
                for line, level, heading, anchor in _markdown_headings(
                        resolved, normalized, diagnostics):
                    add_item("heading", normalized,
                             f"    └─ 🔖 {'#' * level} {heading}",
                             {"kind": "heading", "path": normalized,
                              "parent_file": normalized,
                              "heading": heading, "level": level,
                              "anchor": anchor, "line": line}, line)

    add_item("directory", ".", f"📁 . ({root.name or root.anchor})",
             {"kind": "directory", "path": "."})
    visit(root, "", [])
    for branch in local_branches:
        candidates.append(CandidateItem(
            id=_stable_id("branch", branch), source_id=discovery_id,
            display_label=_safe_display_label(f"🌿 {branch}"),
            origin_path=branch, line=0,
            locator={"kind": "branch", "name": branch},
            allowed_roles=SUPPORTED_ROLES,
            prompt_reference={"kind": "branch", "name": branch},
            available_sources=("git_branches",),
        ))
    discovery = ProjectDiscovery(
        id=discovery_id, display_label="Discovered project items",
        origin_kind="dynamic", origin_path=".", parser_type=PARSER_DYNAMIC_PROJECT,
        parser_options={}, allowed_roles=SUPPORTED_ROLES, candidates=tuple(candidates),
    )
    return ProjectScan((discovery,), tuple(diagnostics))


def load_source_catalog(selected_root: str | os.PathLike[str]) -> ProjectScan:
    """Compatibility entry point; project items are discovered from the tree."""
    return scan_project_candidates(selected_root)


def main(argv: list[str] | None = None) -> int:
    import argparse

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", required=True, help="already-selected project root")
    args = parser.parse_args(argv)
    scan = scan_project_candidates(args.root)
    for diagnostic in scan.diagnostics:
        print(f"Prompt Picker project scan: {diagnostic}", file=sys.stderr)
    print(json.dumps(scan.to_dict(), ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
