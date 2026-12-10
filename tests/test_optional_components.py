import os
from pathlib import Path
import shlex
import shutil
import subprocess
import tempfile
import unittest

import prompt_assembly


ROOT = Path(__file__).resolve().parents[1]


class OptionalRuntimeTests(unittest.TestCase):
    def run_worker(self, cancelled=False, include=None):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            for name in ('prompt_assembly.py', 'picker_ui.py', 'project_candidate_scanner.py'):
                shutil.copyfile(ROOT / name, root / name)
            subprocess.run(['git', 'init', '-q', str(root)], check=True)
            subprocess.run(['git', '-C', str(root), 'config', 'user.email', 'test@example.invalid'], check=True)
            subprocess.run(['git', '-C', str(root), 'config', 'user.name', 'Test'], check=True)
            (root / 'file.txt').write_text('before\n')
            subprocess.run(['git', '-C', str(root), 'add', 'file.txt'], check=True)
            subprocess.run(['git', '-C', str(root), 'commit', '-qm', 'initial'], check=True)
            (root / 'file.txt').write_text('after\n')
            source = (ROOT / 'prompt_picker.sh').read_text()
            prefix = source.split('\nshow_prompts_menu || exit 1\n', 1)[0]
            names = ('TARGET', 'REFERENCE', 'INPUT', 'GIT_DIFF', 'GIT_STATUS')
            tokens = ('{{TARGET_ITEMS}}', '{{REFERENCE_ITEMS}}', '{{USER_INPUT}}',
                      '{{GIT_DIFF}}', '{{GIT_STATUS}}')
            body = 'Start\n' + ''.join(
                '{{#OPTIONAL_' + name + '}}\nSection ' + name + ': ' + token +
                '\n{{/OPTIONAL_' + name + '}}\n' for name, token in zip(names, tokens)) + 'End'
            args = ['Category', 'Name', 'Yes', '-', 'Yes', '-', body,
                    'Yes', 'Input', '{{USER_INPUT}}', 'bottom', 'bottom', 'bottom',
                    'Yes', 'Yes', 'bottom', 'tree', 'bottom', 'tree', '', '',
                    'default', 'default', 'default', 'default', 'default',
                    'manual', 'tree', 'No', 'arrow', 'No', 'arrow',
                    'Yes,Yes,Yes,Yes,Yes']
            choose = ('return 1' if cancelled else
                      'if [[ "$1" == "$OPTIONAL_TEST_INCLUDE" ]]; then printf "Use %s\\n" "$1"; '
                      'else printf "Skip %s\\n" "$1"; fi')
            runner = root / 'runner.sh'
            runner.write_text(prefix + '\nchoose_optional_component() { ' + choose + '; }\n'
                              'select_custom_entities() { CUSTOM_SELECTED_ITEM_IDS=item; '
                              'CUSTOM_SELECTED_HEADINGS=""; }\n'
                              'make_sync_entities_block() { printf "%s-value" "$2"; }\n'
                              'rofi() { printf "input-value\\n"; }\n'
                              'copy_and_paste_prompt() { printf "%s" "$1"; }\n'
                              'run_prompt_with_settings ' + ' '.join(map(shlex.quote, args)) + '\n')
            environment = os.environ.copy()
            environment.update(PICKER_TEST_MODE='1', PICKER_ACTIVE_WIN='',
                               PICKER_PROJECT_ROOT=str(root), XDG_CONFIG_HOME=str(root / 'config'),
                               OPTIONAL_TEST_INCLUDE=include or '')
            return subprocess.run(['bash', str(runner), '--worker'], env=environment,
                                  capture_output=True, text=True, timeout=15)

    def test_skip_all_five_components_omits_every_section(self):
        result = self.run_worker()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout, 'Start\nEnd')

    def test_cancel_optional_choice_aborts_without_output(self):
        result = self.run_worker(cancelled=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout, '')

    def test_each_component_can_be_supplied_independently(self):
        cases = (('Target', 'TARGET', 'target-value'),
                 ('Reference', 'REFERENCE', 'reference-value'),
                 ('User Input', 'INPUT', 'input-value'),
                 ('Git Diff', 'GIT_DIFF', '+after'),
                 ('Git Status', 'GIT_STATUS', 'file.txt'))
        for label, name, value in cases:
            with self.subTest(component=label):
                result = self.run_worker(include=label)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertIn('Section ' + name, result.stdout)
                self.assertIn(value, result.stdout)
                self.assertNotIn('{{#OPTIONAL_', result.stdout)
                for other_label, other_name, _value in cases:
                    if other_label != label:
                        self.assertNotIn('Section ' + other_name + ':', result.stdout)

    def test_optional_names_match_assembly(self):
        self.assertEqual(prompt_assembly.render_optional_sections(
            '{{#OPTIONAL_GIT_STATUS}}value{{/OPTIONAL_GIT_STATUS}}',
            {'GIT_STATUS': True}), 'value')
