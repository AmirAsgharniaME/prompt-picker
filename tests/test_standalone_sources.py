import dataclasses
import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest import mock

import project_candidate_scanner
import prompt_assembly
import standalone_sources


class StandaloneSourcesTests(unittest.TestCase):
    def test_catalog_and_standalone_share_entity_descriptions(self):
        records = [self.record('directory', '.'), self.record('directory', 'docs'),
                   self.record('file', 'root.md'), self.record('file', 'docs/code.txt'),
                   self.record('heading', 'First')]
        standalone = standalone_sources.format_sources(self.root, 'tree', records)
        with mock.patch.dict('os.environ', {'PICKER_PROJECT_ROOT': str(self.root)}):
            catalog = [prompt_assembly.format_candidate_context([record], 'target')
                       for record in records]
            inputs = prompt_assembly.user_input_selection(records)
        self.assertEqual(standalone.splitlines(), catalog)
        self.assertEqual(standalone, inputs)

    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.root = Path(self.directory.name)
        (self.root / 'docs').mkdir()
        (self.root / 'docs' / 'examples').mkdir()
        (self.root / 'docs' / 'guide.md').write_text(
            '# First\nFirst text\n\x60\x60\x60\n# ignored\n\x60\x60\x60\n## Child\nChild text\n# Second\nSecond text\n')
        (self.root / 'docs' / 'code.txt').write_text('raw code\n')
        (self.root / 'root.md').write_text('# Root heading\n')
        self.scan = project_candidate_scanner.scan_project_candidates(self.root)

    def record(self, kind, name):
        for candidate in self.scan.sources[0].candidates:
            if candidate.locator['kind'] == kind and (
                    candidate.locator.get('heading') == name or
                    candidate.locator.get('path') == name):
                return {'item': dataclasses.asdict(candidate)}
        self.fail('candidate not found')

    def test_file_and_section_identifiers(self):
        output = standalone_sources.format_sources(self.root, 'markdown', [
            self.record('heading', 'First'), self.record('file', 'docs/guide.md')])
        self.assertEqual(output, 'section "First" in "guide.md" at path "docs/guide.md"\n'
                         'the file "guide.md" at path "docs/guide.md"')
        self.assertNotIn('First text', output)

    def test_directory_descriptions_distinguish_root_and_nested_folders(self):
        output = standalone_sources.format_sources(self.root, 'tree', [
            self.record('directory', 'docs'), self.record('directory', 'docs/examples')])
        self.assertEqual(output, 'the folder "docs" in the root of the project\n'
                         'the folder "examples" at path "docs/examples"')

    def test_root_file_and_section(self):
        output = standalone_sources.format_sources(self.root, 'markdown', [
            self.record('file', 'root.md'), self.record('heading', 'Root heading')])
        self.assertEqual(output, 'the file "root.md" at the root of the project\n'
                         'section "Root heading" in "root.md" at the root of the project')

    def test_icons_and_root_use_clean_identifiers(self):
        root = self.record('directory', '.')
        self.assertEqual(root['item']['display_label'], f'📁 . ({self.root.name})')
        self.assertEqual(self.scan.sources[0].candidates[0].id, root['item']['id'])
        self.assertEqual(root['item']['locator']['path'], '.')
        self.assertIn('tree', root['item']['available_sources'])
        self.assertIn('directories', root['item']['available_sources'])
        self.assertTrue(self.record('file', 'docs/guide.md')['item']['display_label'].startswith('📝 '))
        self.assertIn('🔖 ', self.record('heading', 'First')['item']['display_label'])
        self.assertTrue(self.record('file', 'docs/code.txt')['item']['display_label'].startswith('📄 '))
        self.assertEqual(standalone_sources.format_sources(self.root, 'tree', [root]),
                         'the project root folder (named "' + self.root.name + '")')

    def test_directory_trees_include_root_and_separate_blocks(self):
        (self.root / '.gitignore').write_text('ignored/\n')
        (self.root / 'ignored').mkdir()
        (self.root / 'ignored' / 'secret').write_text('hidden')
        self.scan = project_candidate_scanner.scan_project_candidates(self.root)
        output = standalone_sources.format_directory_trees(self.root, [
            self.record('directory', '.'), self.record('directory', 'docs')])
        self.assertIn('=== Directory tree for "." ===\n.\n', output)
        self.assertIn('\n\n=== Directory tree for "docs" ===\n.\n', output)
        self.assertIn('code.txt', output)
        self.assertNotIn('ignored', output)
        with self.assertRaises(ValueError):
            standalone_sources.format_directory_trees(self.root, [self.record('file', 'docs/code.txt')])

    def test_tree_dispatch_copies_without_pasting(self):
        repository = Path(__file__).resolve().parents[1]
        prefix = (repository / 'prompt_picker.sh').read_text().split(
            '\nshow_prompts_menu || exit 1\n', 1)[0]
        script = prefix + '''
SCRIPT_DIR="$TEST_REPO"
PICKER_PROJECT_ROOT="$TEST_ROOT"
ACTIVE_WIN=42
rofi() { cat >/dev/null; printf '\\034TREE\\034\\n'; }
select_custom_entities() { CUSTOM_SELECTED_ITEM_IDS=chosen; }
catalog_selection_json() { printf '%s' "$TEST_RECORDS"; }
xclip() { cat > "$TEST_OUTPUT"; }
notify-send() { :; }
copy_and_paste_prompt() { return 99; }
run_standalone_sources
'''
        environment = os.environ.copy()
        environment.update(PICKER_TEST_MODE='1', XDG_CONFIG_HOME=str(self.root / 'config'),
                           TEST_REPO=str(repository), TEST_ROOT=str(self.root),
                           TEST_OUTPUT=str(self.root / 'output'),
                           TEST_RECORDS=json.dumps([self.record('directory', '.')]))
        shell_script = self.root / 'worker.sh'
        shell_script.write_text(script)
        (self.root / 'prompt_assembly.py').symlink_to(repository / 'prompt_assembly.py')
        result = subprocess.run(['bash', str(shell_script), '--worker'],
                                text=True, capture_output=True, env=environment, cwd=self.root)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn('=== Directory tree for "." ===', (self.root / 'output').read_text())

    def test_multiple_files_and_hidden_file(self):
        (self.root / '.gitignore').write_text('secret content\n')
        self.scan = project_candidate_scanner.scan_project_candidates(self.root)
        output = standalone_sources.format_sources(self.root, 'tree', [
            self.record('file', '.gitignore'), self.record('file', 'docs/code.txt')])
        self.assertEqual(output, 'the file ".gitignore" at the root of the project\n'
                         'the file "code.txt" at path "docs/code.txt"')

    def test_mixed_tree_items_keep_selection_order(self):
        output = standalone_sources.format_sources(self.root, 'tree', [
            self.record('file', 'docs/code.txt'), self.record('directory', 'docs'),
            self.record('heading', 'First'), self.record('file', 'docs/guide.md')])
        self.assertEqual(output, 'the file "code.txt" at path "docs/code.txt"\n'
                         'the folder "docs" in the root of the project\n'
                         'section "First" in "guide.md" at path "docs/guide.md"\n'
                         'the file "guide.md" at path "docs/guide.md"')

    def test_quotes_in_identifiers_are_escaped(self):
        record = self.record('file', 'docs/code.txt')
        record['item']['prompt_reference']['path'] = 'docs/a "quoted" file.txt'
        self.assertEqual(standalone_sources.format_sources(self.root, 'tree', [record]),
                         'the file "a \\"quoted\\" file.txt" at path "docs/a \\"quoted\\" file.txt"')

    def test_git_branches_and_changed_files(self):
        subprocess.run(['git', 'init', '-q', str(self.root)], check=True)
        subprocess.run(['git', '-C', str(self.root), 'checkout', '-qb', 'work'], check=True)
        subprocess.run(['git', '-C', str(self.root), '-c', 'user.name=Test', '-c',
                        'user.email=test@example.com', 'commit', '--allow-empty', '-qm', 'initial'], check=True)
        subprocess.run(['git', '-C', str(self.root), 'branch', 'feature/test'], check=True)
        self.scan = project_candidate_scanner.scan_project_candidates(self.root)
        branch = next(candidate for candidate in self.scan.sources[0].candidates
                      if candidate.locator['kind'] == 'branch')
        self.assertEqual('git branch "' + branch.locator['name'] + '"', standalone_sources.format_sources(
            self.root, 'git_branches', [{'item': dataclasses.asdict(branch)}]))
        branches = [candidate for candidate in self.scan.sources[0].candidates
                    if candidate.locator['kind'] == 'branch']
        self.assertEqual('git branch "feature/test"\ngit branch "work"', standalone_sources.format_sources(
            self.root, 'git_branches', [{'item': dataclasses.asdict(item)} for item in branches]))
        self.assertEqual('the file "code.txt" at path "docs/code.txt"', standalone_sources.format_sources(
            self.root, 'git_changed', [self.record('file', 'docs/code.txt')]))
        self.assertEqual('the file "code.txt" at path "docs/code.txt"\n'
                         'the file "guide.md" at path "docs/guide.md"',
                         standalone_sources.format_sources(self.root, 'git_changed', [
                             self.record('file', 'docs/code.txt'), self.record('file', 'docs/guide.md')]))

    def test_wrong_source_fails_and_removed_file_still_returns_identifier(self):
        record = self.record('file', 'docs/code.txt')
        with self.assertRaises(ValueError):
            standalone_sources.format_sources(self.root, 'markdown', [record])
        (self.root / 'docs' / 'code.txt').unlink()
        self.assertEqual('the file "code.txt" at path "docs/code.txt"',
                         standalone_sources.format_sources(self.root, 'tree', [record]))

    def test_worker_dispatches_without_prompt_confirmation(self):
        repository = Path(__file__).resolve().parents[1]
        prefix = (repository / 'prompt_picker.sh').read_text().split(
            '\nshow_prompts_menu || exit 1\n', 1)[0]
        script = prefix + '''
SCRIPT_DIR="$TEST_REPO"
PICKER_PROJECT_ROOT="$TEST_ROOT"
ACTIVE_WIN=42
rofi() { cat >/dev/null; printf '%s\\n' 'Entire Project Tree'; }
select_custom_entities() { CUSTOM_SELECTED_ITEM_IDS=chosen; }
catalog_selection_json() { printf '%s' "$TEST_RECORDS"; }
copy_and_paste_prompt() { printf '%s\\n' "$1" "dispatch:$2:$3:$4"; }
run_standalone_sources
'''
        environment = os.environ.copy()
        environment.update(PICKER_TEST_MODE='1', XDG_CONFIG_HOME=str(self.root / 'config'),
                           TEST_REPO=str(repository), TEST_ROOT=str(self.root),
                           TEST_RECORDS=json.dumps([self.record('file', 'docs/code.txt')]))
        shell_script = self.root / 'worker.sh'
        shell_script.write_text(script)
        (self.root / 'prompt_assembly.py').symlink_to(repository / 'prompt_assembly.py')
        result = subprocess.run(['bash', str(shell_script), '--worker'],
                                text=True, capture_output=True, env=environment, cwd=self.root)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn('the file "code.txt" at path "docs/code.txt"\ndispatch:', result.stdout)
        self.assertNotIn('raw code', result.stdout)
        self.assertIn('dispatch:1:0:0', result.stdout)
