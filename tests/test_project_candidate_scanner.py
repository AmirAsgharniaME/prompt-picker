"""Tests for lazy project-tree discovery and universal candidate roles."""

from pathlib import Path
import subprocess
import tempfile
import time
import unittest

import project_candidate_scanner


class DynamicProjectScannerTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory(prefix="picker-project-scan-")
        self.root = Path(self.temporary.name)

    def tearDown(self):
        self.temporary.cleanup()

    def items(self, catalog=None):
        catalog = catalog or project_candidate_scanner.scan_project_candidates(self.root)
        return catalog.sources[0].items

    def test_finds_directories_files_and_h1_through_h3_headings_as_candidates(self):
        (self.root / "docs").mkdir()
        (self.root / "src").mkdir()
        (self.root / "docs" / "Guide.md").write_text(
            "# Start Here\n## Setup\n### Linux\n#### Details\n"
            "```md\n# Not a heading\n```\n## Setup\n", encoding="utf-8")
        (self.root / "src" / "main.py").write_text("print('ok')\n", encoding="utf-8")
        (self.root / "notes.txt").write_text("notes\n", encoding="utf-8")

        catalog = project_candidate_scanner.scan_project_candidates(self.root)
        self.assertEqual(len(catalog.sources), 1)
        source = catalog.sources[0]
        self.assertEqual(source.id, "project.dynamic")
        self.assertEqual(source.parser_type, project_candidate_scanner.PARSER_DYNAMIC_PROJECT)
        items = source.items
        candidates = {(item.prompt_reference["kind"], item.prompt_reference["path"])
                      for item in items}
        self.assertIn(("directory", "docs"), candidates)
        self.assertIn(("directory", "src"), candidates)
        self.assertIn(("file", "docs/Guide.md"), candidates)
        self.assertIn(("file", "src/main.py"), candidates)
        self.assertIn(("file", "notes.txt"), candidates)
        file_types = {item.prompt_reference["path"]: item.prompt_reference.get("is_markdown")
                      for item in items if item.prompt_reference["kind"] == "file"}
        self.assertTrue(file_types["docs/Guide.md"])
        self.assertFalse(file_types["src/main.py"])
        self.assertFalse(file_types["notes.txt"])
        headings = [item.prompt_reference for item in items
                    if item.prompt_reference["kind"] == "heading"]
        self.assertEqual([item["heading"] for item in headings],
                         ["Start Here", "Setup", "Linux", "Setup"])
        self.assertEqual([item["level"] for item in headings], [1, 2, 3, 2])
        self.assertEqual([item["line"] for item in headings], [1, 2, 3, 8])
        self.assertEqual([item["anchor"] for item in headings],
                         ["start-here", "setup", "linux", "setup-1"])
        self.assertEqual([item["parent_file"] for item in headings],
                         ["docs/Guide.md"] * 4)
        self.assertEqual({item.source_id for item in items}, {source.id})
        guide_file_index = next(index for index, item in enumerate(items)
                                if item.prompt_reference.get("kind") == "file" and
                                item.prompt_reference.get("path") == "docs/Guide.md")
        guide_heading_indices = [index for index, item in enumerate(items)
                                 if item.prompt_reference.get("kind") == "heading" and
                                 item.prompt_reference.get("path") == "docs/Guide.md"]
        self.assertEqual(guide_heading_indices,
                         list(range(guide_file_index + 1,
                                    guide_file_index + 1 + len(guide_heading_indices))))

    def test_source_eligibility_filters_tree_markdown_and_git_changed_items(self):
        (self.root / "guide.markdown").write_text("# Heading\n", encoding="utf-8")
        (self.root / "notes.txt").write_text("notes\n", encoding="utf-8")
        unusual_name = "name with\tcontrol\nchars.txt"
        (self.root / unusual_name).write_text("special path\n", encoding="utf-8")
        items = self.items()
        by_path_kind = {(item.prompt_reference["path"], item.prompt_reference["kind"]): item
                        for item in items}
        self.assertIn("tree", by_path_kind[("notes.txt", "file")].available_sources)
        self.assertNotIn("markdown", by_path_kind[("notes.txt", "file")].available_sources)
        self.assertIn("markdown", by_path_kind[("guide.markdown", "file")].available_sources)
        self.assertIn("markdown", by_path_kind[("guide.markdown", "heading")].available_sources)
        self.assertNotIn("git_changed", by_path_kind[("notes.txt", "file")].available_sources)
        unusual = by_path_kind[(unusual_name, "file")]
        self.assertNotIn("\n", unusual.display_label)
        self.assertNotIn("\t", unusual.display_label)

    def test_git_changed_source_handles_spaces_renames_and_deleted_paths(self):
        def git(*args):
            return subprocess.run(["git", "-C", str(self.root), *args], check=True,
                                  stdout=subprocess.PIPE, stderr=subprocess.PIPE)

        git("init", "-q")
        git("config", "user.email", "picker@example.test")
        git("config", "user.name", "Picker Test")
        (self.root / "staged old.md").write_text("# Original\n", encoding="utf-8")
        (self.root / "modified file.txt").write_text("initial\n", encoding="utf-8")
        (self.root / "deleted.txt").write_text("remove\n", encoding="utf-8")
        git("add", "--all")
        git("commit", "-qm", "initial")
        (self.root / "modified file.txt").write_text("changed\n", encoding="utf-8")
        git("mv", "staged old.md", "renamed file.md")
        git("add", "modified file.txt")
        (self.root / "untracked # file.txt").write_text("new\n", encoding="utf-8")
        (self.root / "deleted.txt").unlink()

        items = self.items()
        changed_paths = {item.prompt_reference.get("path") for item in items
                         if "git_changed" in item.available_sources}
        self.assertIn("modified file.txt", changed_paths)
        self.assertIn("renamed file.md", changed_paths)
        self.assertIn("untracked # file.txt", changed_paths)
        self.assertNotIn("deleted.txt", changed_paths)
        self.assertNotIn("staged old.md", changed_paths)

    def test_clean_git_tree_has_no_git_changed_candidates(self):
        subprocess.run(["git", "-C", str(self.root), "init", "-q"], check=True)
        (self.root / "clean.txt").write_text("clean\n", encoding="utf-8")
        subprocess.run(["git", "-C", str(self.root), "config", "user.email",
                        "picker@example.test"], check=True)
        subprocess.run(["git", "-C", str(self.root), "config", "user.name",
                        "Picker Test"], check=True)
        subprocess.run(["git", "-C", str(self.root), "add", "clean.txt"], check=True)
        subprocess.run(["git", "-C", str(self.root), "commit", "-qm", "initial"], check=True)
        items = self.items()
        self.assertFalse(any("git_changed" in item.available_sources for item in items))

    def test_git_branches_are_selectable_candidates(self):
        def git(*args):
            return subprocess.run(["git", "-C", str(self.root), *args], check=True,
                                  stdout=subprocess.PIPE, stderr=subprocess.PIPE)

        git("init", "-q")
        git("config", "user.email", "picker@example.test")
        git("config", "user.name", "Picker Test")
        (self.root / "tracked.txt").write_text("branch seed\n", encoding="utf-8")
        git("add", "tracked.txt")
        git("commit", "-qm", "initial")
        git("branch", "feature/branch-choice")

        candidates = [item for item in self.items()
                      if "git_branches" in item.available_sources]
        branches = {item.prompt_reference["name"]: item for item in candidates}

        current = subprocess.run(
            ["git", "-C", str(self.root), "symbolic-ref", "--short", "HEAD"],
            check=True, stdout=subprocess.PIPE, text=True).stdout.strip()
        self.assertEqual(set(branches), {current, "feature/branch-choice"})
        candidate = branches["feature/branch-choice"]
        self.assertEqual(candidate.prompt_reference["kind"], "branch")
        self.assertEqual(candidate.display_label, "🌿 feature/branch-choice")

    def test_git_branches_are_empty_outside_a_git_repository(self):
        items = self.items()
        self.assertFalse(any("git_branches" in item.available_sources for item in items))

    def test_gitignore_rules_and_metadata_directories_are_respected(self):
        (self.root / ".gitignore").write_text(
            "ignored/\n*.secret\n", encoding="utf-8")
        (self.root / "ignored").mkdir()
        (self.root / "ignored" / "hidden.py").write_text("hidden", encoding="utf-8")
        (self.root / "private.secret").write_text("hidden", encoding="utf-8")
        (self.root / ".git").mkdir()
        (self.root / ".git" / "config").write_text("metadata", encoding="utf-8")
        (self.root / ".idea").mkdir()
        (self.root / ".idea" / "workspace.xml").write_text("metadata", encoding="utf-8")
        (self.root / "visible.py").write_text("visible", encoding="utf-8")

        paths = {item.prompt_reference["path"] for item in self.items()}
        self.assertIn(".gitignore", paths)
        self.assertIn("visible.py", paths)
        self.assertNotIn("ignored", paths)
        self.assertNotIn("ignored/hidden.py", paths)
        self.assertNotIn("private.secret", paths)
        self.assertFalse(any(path.startswith((".git/", ".idea/")) for path in paths))

    def test_git_worktree_uses_gitignore_for_untracked_paths(self):
        subprocess.run(["git", "-C", str(self.root), "init", "-q"], check=True)
        (self.root / ".gitignore").write_text("build/\n*.secret\n", encoding="utf-8")
        (self.root / "build").mkdir()
        (self.root / "build" / "hidden.py").write_text("hidden", encoding="utf-8")
        (self.root / "credentials.secret").write_text("hidden", encoding="utf-8")
        (self.root / "visible.py").write_text("visible", encoding="utf-8")

        paths = {item.prompt_reference["path"] for item in self.items()}
        self.assertIn("visible.py", paths)
        self.assertNotIn("build", paths)
        self.assertNotIn("build/hidden.py", paths)
        self.assertNotIn("credentials.secret", paths)

    def test_catalog_files_are_not_required_or_read_and_existing_files_remain_candidates(self):
        manifest = self.root / ".prompt_sources.json"
        manifest.write_text("not valid json", encoding="utf-8")
        (self.root / "README.md").write_text("# Ordinary heading\n", encoding="utf-8")
        (self.root / "FILEPATH.md").write_text("# Inventory name only\n", encoding="utf-8")
        (self.root / "Theory_Guide_Sections.md").write_text(
            "# Section catalog name only\n", encoding="utf-8")
        (self.root / "Theory_Guide.md").write_text(
            "# Guide name only\n", encoding="utf-8")

        catalog = project_candidate_scanner.scan_project_candidates(self.root)
        self.assertEqual(catalog.diagnostics, ())
        paths = {item.prompt_reference.get("path") for item in self.items(catalog)}
        self.assertIn(".prompt_sources.json", paths)
        self.assertIn("README.md", paths)
        self.assertIn("FILEPATH.md", paths)
        self.assertIn("Theory_Guide_Sections.md", paths)
        self.assertIn("Theory_Guide.md", paths)
        self.assertEqual(manifest.read_text(encoding="utf-8"), "not valid json")

    def test_every_candidate_is_eligible_for_target_and_reference_selection(self):
        (self.root / "folder").mkdir()
        (self.root / "folder" / "Guide.md").write_text("# Heading\n", encoding="utf-8")
        (self.root / "source.cpp").write_text("int main() {}\n", encoding="utf-8")
        items = self.items()
        self.assertEqual({item.prompt_reference["kind"] for item in items},
                         {"directory", "file", "heading"})
        for item in items:
            self.assertIn("target", item.allowed_roles)
            self.assertIn("reference", item.allowed_roles)

        shell = Path(__file__).resolve().parents[1] / "prompt_picker.sh"
        text = shell.read_text(encoding="utf-8")
        start = text.index("catalog_item_matches_role() {")
        end = text.index("\n}\n", start) + 3
        role_filter = text[start:end]
        declarations = ["declare -A CATALOG_ITEM_ROLES=()"]
        checks = []
        for index, item in enumerate(items):
            token = f"candidate_{index}"
            roles = ",".join(item.allowed_roles)
            declarations.append(f'CATALOG_ITEM_ROLES[{token}]="{roles}"')
            checks.extend((
                f'catalog_item_matches_role {token} target || exit 11',
                f'catalog_item_matches_role {token} reference || exit 12',
            ))
        result = subprocess.run(
            ["bash", "-c", role_filter + "\n" + "\n".join(declarations + checks)],
            check=False, capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_discovery_metadata_is_provenance_not_a_selection_role(self):
        (self.root / "guide.md").write_text("# Setup\n", encoding="utf-8")
        scan = project_candidate_scanner.scan_project_candidates(self.root)
        discovery = scan.discoveries[0]
        heading = next(candidate for candidate in discovery.candidates
                       if candidate.prompt_reference["kind"] == "heading")

        self.assertEqual(discovery.origin_path, ".")
        self.assertEqual(heading.prompt_reference["parent_file"], "guide.md")
        self.assertEqual(heading.source_id, discovery.id)
        self.assertEqual(set(heading.allowed_roles), {"target", "reference"})
        serialized = scan.to_dict()
        self.assertIn("sources", serialized)  # legacy scanner JSON envelope
        self.assertEqual(serialized["sources"][0]["items"][0]["source_id"], discovery.id)
        self.assertEqual(serialized["sources"][0]["items"][2]["prompt_reference"][
            "parent_file"], "guide.md")

    def test_empty_and_markdown_free_projects_return_a_valid_catalog(self):
        catalog = project_candidate_scanner.scan_project_candidates(self.root)
        self.assertEqual(len(catalog.sources), 1)
        self.assertEqual([item.prompt_reference["path"] for item in catalog.sources[0].items], ["."])
        (self.root / "data.bin").write_bytes(b"binary")
        catalog = project_candidate_scanner.scan_project_candidates(self.root)
        self.assertIn("data.bin", {item.prompt_reference["path"]
                                   for item in catalog.sources[0].items})
        self.assertFalse(catalog.diagnostics)

    def test_small_project_scan_stays_under_forty_milliseconds(self):
        (self.root / "docs").mkdir()
        for index in range(20):
            (self.root / "docs" / f"page-{index}.md").write_text(
                f"# Page {index}\n## Details\n", encoding="utf-8")
        started = time.perf_counter()
        catalog = project_candidate_scanner.scan_project_candidates(self.root)
        elapsed = time.perf_counter() - started
        self.assertEqual(len(catalog.sources[0].items), 62)
        self.assertLess(elapsed, 0.040, f"project scan took {elapsed * 1000:.1f} ms")


if __name__ == "__main__":
    unittest.main()
