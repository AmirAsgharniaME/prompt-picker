"""Opt-in X11 tests. These focus and send keys to a real desktop window."""
import base64
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import time
import unittest

ROOT = Path(__file__).resolve().parents[1]
XDO = shutil.which('xdotool')
GUI_TESTS = bool(os.environ.get('PICKER_GUI_TESTS') and os.environ.get('DISPLAY') and XDO)


@unittest.skipUnless(GUI_TESTS, 'set PICKER_GUI_TESTS=1 on an X11 desktop')
class PickerGuiTests(unittest.TestCase):
    def test_sources_shortcut_opens_source_menu_and_returns(self):
        self.keys('alt+s')
        self.wait_menu('MENU 1 Select Context Source:', 1)
        log = self.log_path.read_text()
        for label in ('Entire Project Tree', 'Markdown Files and Sections',
                      'Git Changed Files', 'Git Branches'):
            self.assertIn(label, log)
        self.keys('Return')
        self.wait_menu('MENU 2 Select Context project items:', 1)
        self.keys('Left')
        self.wait_menu('MENU 1 Select Context Source:', 2)

    def test_sources_dispatches_selected_file_without_confirmation(self):
        fake_xdo = self.root / 'bin' / 'xdotool'
        fake_xdo.write_text(
            '#!/bin/bash\ncase "$1" in getactivewindow) echo 42;; '
            'getwindowname) echo "$TEST_ACTIVE_TITLE";; '
            'getwindowpid) echo "$TEST_ACTIVE_PID";; '
            'windowactivate) exit 0;; key) echo "$*" >> "$PICKER_CLIPBOARD_LOG";; '
            '*) exit 1;; esac\n')
        self.keys('alt+s', 'Return')
        self.wait_menu('MENU 2 Select Context project items:', 1)
        self.keys('Down', 'Return', 'Right', 'Return')
        try:
            self.app.communicate(timeout=10)
        except subprocess.TimeoutExpired:
            self.fail('Sources dispatch did not finish: ' + self.log_path.read_text())
        output = self.clipboard_log.read_text()
        self.assertIn('the file "FILEPATH.md" at the root of the project', output)
        self.assertNotIn('Alpha Entry', output)
        self.assertIn('shift+Insert', output)
        self.assertNotIn('Prompt action:', self.log_path.read_text())

    def test_sources_git_in_non_repository_reports_error(self):
        self.keys('alt+s')
        self.wait_menu('MENU 1 Select Context Source:', 1)
        self.keys('Down', 'Down', 'Return')
        dialog = self.wait_dialog('Prompt Picker error:')
        self.assertIn('No Git changed files are available', self.log_path.read_text())
        self.xdo('windowactivate', '--sync', dialog)
        self.keys('Return')
        self.wait_menu('Prompts:', 2)

    def test_sources_tree_copies_multiple_directories(self):
        (self.root / 'alpha' / 'docs').mkdir()
        (self.root / 'alpha' / 'docs' / 'note.txt').write_text('note')
        self.keys('alt+s')
        self.wait_menu('MENU 1 Select Context Source:', 1)
        self.keys('alt+t', 'Return')
        self.wait_menu('MENU 2 Select Context project items:', 1)
        self.assertNotIn('FILEPATH.md', self.log_path.read_text().split(
            'MENU 2 Select Context project items:')[-1])
        self.keys('Right', 'Down', 'Right', 'Right', 'Return')
        try:
            self.app.communicate(timeout=10)
        except subprocess.TimeoutExpired:
            self.fail('Tree dispatch did not finish: ' + self.log_path.read_text())
        output = self.clipboard_log.read_text()
        self.assertIn('=== Directory tree for "." ===', output)
        self.assertIn('=== Directory tree for "docs" ===', output)
        self.assertIn('note.txt', output)
        self.assertNotIn('shift+Insert', output)

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix='picker-test-')
        self.root = Path(self.tmp.name)
        self.original_cwd = os.getcwd()
        os.chdir(self.root)
        self.children = []
        for name in ('alpha', 'beta'):
            project = self.root / name
            project.mkdir()
            (project / 'FILEPATH.md').write_text(
                f'MD | {name.title()} Entry | {name}.md\n'
                f'PY | {name.title()} Script | {name}.py\n')
            if (self._testMethodName ==
                    'test_multi_file_done_is_keyboard_reachable_and_activatable' and
                    name == 'alpha'):
                (project / 'alpha.py').write_text('print("alpha")\n')
            self.children.append(subprocess.Popen(['sleep', '60'], cwd=project))
        project_roots = ()
        if 'prompt_controls' in self._testMethodName:
            project_roots = (
                ('prompt-picker', ROOT),
                ('cfd-toolkit', ROOT.parent / 'cfd_workspace' / 'cfd-toolkit'),
            )
        for name, available_root in project_roots:
            if not (available_root / 'FILEPATH.md').is_file():
                available_root = self.root / name
                available_root.mkdir()
                (available_root / 'FILEPATH.md').write_text(
                    f'MD | {name.title()} Entry | {name}.md\n')
            self.children.append(subprocess.Popen(['sleep', '60'], cwd=available_root))
        active_process = self.children[0]
        if project_roots:
            selected_root_name = ('prompt-picker' if 'dev_toolbox' in self._testMethodName
                                  else 'cfd-toolkit')
            active_process = next(
                process for process, (name, _root) in zip(self.children[2:], project_roots)
                if name == selected_root_name)
        self.active_project_name = Path(os.readlink(
            f'/proc/{active_process.pid}/cwd')).name
        bindir = self.root / 'bin'
        bindir.mkdir()
        (bindir / 'xdotool').write_text(
            '#!/bin/bash\ncase "$1" in getactivewindow) echo 42;; '
            'getwindowname) echo "$TEST_ACTIVE_TITLE";; '
            'getwindowpid) echo "$TEST_ACTIVE_PID";; *) exit 1;; esac\n')
        (bindir / 'xclip').write_text(
            '#!/bin/bash\nif [[ " $* " == *" -o "* ]]; then echo test; '
            'else cat >> "$PICKER_CLIPBOARD_LOG"; fi\n')
        for file in bindir.iterdir():
            file.chmod(0o755)
        self.log_path = self.root / 'log'
        self.clipboard_log = self.root / 'clipboard.log'
        self.log = self.log_path.open('w+')
        env = os.environ.copy()
        env.update(PATH=str(bindir) + ':' + env['PATH'],
                   TEST_ACTIVE_PID=str(active_process.pid), TEST_ACTIVE_TITLE='test terminal',
                   PICKER_TEST_MODE='1',
                   PICKER_DEBUG='1', PICKER_STARTUP_TRACE='1',
                   XDG_CONFIG_HOME=str(self.root / 'config'),
                   PICKER_CLIPBOARD_LOG=str(self.clipboard_log))
        self.app_environment = env.copy()
        self.app = subprocess.Popen(['bash', str(ROOT / 'prompt_picker.sh')],
                                    cwd=self.root, env=env, stdout=subprocess.PIPE,
                                    stderr=self.log, text=True)
        self.win = None
        self.addCleanup(self.cleanup_picker)
        for _ in range(160):
            found = self.xdo('search', '--onlyvisible', '--pid', str(self.app.pid),
                             '--name', '^Prompt Picker — .*')
            if found.stdout.strip():
                self.win = found.stdout.splitlines()[-1]
                break
            time.sleep(.05)
        self.assertIsNotNone(self.win, 'picker window not found: ' + self.log_path.read_text())
        self.xdo('windowactivate', '--sync', self.win)
        self.wait_menu('MENU 0 Prompts:', 1)
        window_title = self.xdo('getwindowname', self.win).stdout.strip()
        self.assertIn(self.active_project_name, window_title, self.log_path.read_text())

    def cleanup_picker(self):
        if self.app.poll() is None:
            if self.win:
                self.xdo('windowactivate', '--sync', self.win)
                self.xdo('key', 'Escape')
            try:
                self.app.wait(timeout=3)
            except subprocess.TimeoutExpired:
                self.app.terminate()
                self.app.wait(timeout=3)
        for child in self.children:
            child.terminate()
            child.wait()
        self.log.close()
        os.chdir(self.original_cwd)
        self.tmp.cleanup()

    def xdo(self, *args):
        return subprocess.run([XDO, *args], capture_output=True, text=True, timeout=5)

    def keys(self, *keys):
        for key in keys:
            self.assertEqual(self.xdo('key', key).returncode, 0)
            time.sleep(.15)

    def type_text(self, value):
        self.assertEqual(self.xdo('type', '--clearmodifiers', '--', value).returncode, 0)
        time.sleep(.15)

    def wait_menu(self, text, count):
        for _ in range(120):
            if self.log_path.read_text().count(text) >= count:
                return
            time.sleep(.05)
        self.fail('menu did not appear: ' + text + '\n' + self.log_path.read_text())

    def restart_picker(self):
        self.keys('Escape')
        self.app.communicate(timeout=5)
        previous_menu_count = self.menu_count('MENU 0 Prompts:')
        self.app = subprocess.Popen(['bash', str(ROOT / 'prompt_picker.sh')],
                                    cwd=self.root, env=self.app_environment,
                                    stdout=subprocess.PIPE, stderr=self.log, text=True)
        self.win = None
        for _ in range(160):
            found = self.xdo('search', '--onlyvisible', '--pid', str(self.app.pid),
                             '--name', '^Prompt Picker — .*')
            if found.stdout.strip():
                self.win = found.stdout.splitlines()[-1]
                break
            time.sleep(.05)
        self.assertIsNotNone(self.win, 'restarted picker window was not found')
        self.xdo('windowactivate', '--sync', self.win)
        self.wait_menu('MENU 0 Prompts:', previous_menu_count + 1)

    def menu_count(self, text):
        return self.log_path.read_text().count(text)

    def click_prompt_action(self, action, row_y=110):
        self.xdo('windowsize', self.win, '760', '500')
        self.xdo('windowmove', self.win, '100', '100')
        self.xdo('windowactivate', '--sync', self.win)
        time.sleep(.3)
        geometry = self.xdo('getwindowgeometry', '--shell', self.win).stdout
        values = dict(line.split('=', 1) for line in geometry.splitlines() if '=' in line)
        x_offset = {'Groups': 372, 'Move': 475, 'Duplicate': 260,
                    'Add Prompt': 270, 'Edit': 163, 'Delete': 56}[action]
        self.xdo('mousemove', '--window', self.win,
                 str(int(values['WIDTH']) - x_offset), str(row_y))
        self.xdo('click', '1')

    def wait_dialog(self, title=None):
        seen = set()
        for _ in range(80):
            found = self.xdo('search', '--onlyvisible', '--pid', str(self.app.pid))
            for window in found.stdout.splitlines():
                if window == self.win:
                    continue
                window_title = self.xdo('getwindowname', window).stdout.strip()
                seen.add(window_title)
                if title is None or title in window_title:
                    return window
            time.sleep(.05)
        self.fail(f'dialog did not appear: {title or "modal dialog"}; '
                  f'visible windows: {sorted(seen)}\n{self.log_path.read_text()}')

    def save_dialog(self, dialog):
        time.sleep(.5)
        self.xdo('windowmove', dialog, '100', '50')
        geometry = self.xdo('getwindowgeometry', '--shell', dialog).stdout
        values = dict(line.split('=', 1) for line in geometry.splitlines() if '=' in line)
        self.xdo('mousemove', '--window', dialog, str(int(values['WIDTH']) - 45),
                 str(int(values['HEIGHT']) - 25))
        self.xdo('click', '1')

    def custom_prompt_record(self, prompt_id, category, name, body):
        encode = lambda value: base64.b64encode(value.encode()).decode()
        return '\t'.join((prompt_id, encode(category), encode(name), 'No', '-',
                          'No', '-', encode(body)))

    def open_project_prompt_category(self, _project_name):
        self.type_text('Root Switch Test')
        count = self.menu_count('MENU 1 Root Switch Test:')
        self.keys('Return')
        self.wait_menu('MENU 1 Root Switch Test:', count + 1)

    def back_to_project_picker(self):
        count = self.menu_count('MENU 0 Prompts:')
        self.keys('Left')
        self.wait_menu('MENU 0 Prompts:', count + 1)

    def test_back_restores_cached_prompt_category(self):
        self.type_text('1. Git')
        self.keys('Return')
        self.wait_menu('MENU 1 1. Git:', 1)

        self.keys('Left')
        self.wait_menu('MENU 0 Prompts:', 2)
        self.type_text('1. Git')
        self.keys('Return')
        self.wait_menu('MENU 1 1. Git:', 2)
        self.type_text('Commit All Changes')
        self.keys('Return')
        self.wait_menu('MENU 2 Prompt action:', 1)
        self.keys('Return')
        output, _ = self.app.communicate(timeout=8)
        self.assertIn('Analyze Changes:', output)

    def test_escape_cancels_without_output(self):
        self.keys('Escape')
        output, _ = self.app.communicate(timeout=5)
        self.assertEqual(output, '')

    def test_escape_returns_from_category_to_prompts(self):
        self.type_text('1. Git')
        self.keys('Return')
        self.wait_menu('MENU 1 1. Git:', 1)
        self.keys('Escape')
        self.wait_menu('MENU 0 Prompts:', 2)

    def test_category_and_prompt_click_recover_from_missing_candidates(self):
        store = self.root / 'config' / 'prompt-picker'
        store.mkdir(parents=True, exist_ok=True)
        encode = lambda value: base64.b64encode(value.encode()).decode()
        fields = self.custom_prompt_record('no-changes', 'Click Recovery',
                                           'Changed Files', 'Review {{TARGET_ITEMS}}').split('\t')
        fields[3] = 'Yes'
        fields.extend(['No', encode('Enter your input:'), encode('{{USER_INPUT}}'),
                       'bottom', 'bottom', 'bottom', 'No', 'No', 'bottom', 'git_changed'])
        (store / 'custom-prompts.tsv').write_text('\t'.join(fields) + '\n', encoding='utf-8')
        self.restart_picker()
        self.type_text('Click Recovery')
        self.xdo('mousemove', '--window', self.win, '100', '110')
        self.xdo('click', '--repeat', '2', '--delay', '80', '1')
        self.wait_menu('MENU 1 Click Recovery:', 1)
        self.xdo('mousemove', '--window', self.win, '100', '110')
        self.xdo('click', '--repeat', '2', '--delay', '80', '1')
        self.wait_menu('MENU 2 Click Recovery:', 1)
        self.assertIsNone(self.app.poll())
        self.assertIn('No Git changed files are available', self.log_path.read_text())
        self.assertFalse(self.clipboard_log.exists())

    def test_git_catalog_selection_generates_saved_prompt(self):
        self.type_text('1. Git')
        self.keys('Return')
        self.wait_menu('MENU 1 1. Git:', 1)
        self.type_text('Commit All Changes')
        self.keys('Return')
        self.wait_menu('MENU 2 Prompt action:', 1)
        self.keys('Return')
        output, _ = self.app.communicate(timeout=8)
        self.assertIn('Analyze Changes:', output)

    def test_runtime_input_escape_cancels_before_prompt_generation(self):
        store = self.root / 'config' / 'prompt-picker'
        store.mkdir(parents=True, exist_ok=True)
        encode = lambda value: base64.b64encode(value.encode()).decode()
        record = self.custom_prompt_record(
            'runtime-input', 'Root Switch Test', 'Runtime Prompt',
            'Apply {{USER_INPUT}}.') + '\tYes\t' + encode('Task details') + '\t' + encode('{{USER_INPUT}}')
        (store / 'custom-prompts.tsv').write_text(record + '\n', encoding='utf-8')

        self.restart_picker()
        self.open_project_prompt_category('alpha')
        self.type_text('Runtime Prompt')
        self.keys('Return')
        self.wait_dialog('Task details')
        self.keys('Escape')

        output, _ = self.app.communicate(timeout=8)
        self.assertEqual(output, '')
        self.assertFalse(self.clipboard_log.exists())
        self.assertNotIn('Prompt action:', self.log_path.read_text())

    def test_runtime_input_ctrl_enter_submits_multiline_text(self):
        store = self.root / 'config' / 'prompt-picker'
        store.mkdir(parents=True, exist_ok=True)
        encode = lambda value: base64.b64encode(value.encode()).decode()
        record = self.custom_prompt_record(
            'runtime-submit', 'Root Switch Test', 'Runtime Submit',
            'Apply {{USER_INPUT}}.') + '\tYes\t' + encode('Task details') + '\t' + encode('{{USER_INPUT}}')
        (store / 'custom-prompts.tsv').write_text(record + '\n', encoding='utf-8')

        self.restart_picker()
        self.open_project_prompt_category('alpha')
        self.type_text('Runtime Submit')
        self.keys('Return')
        dialog = self.wait_dialog('Task details')
        self.xdo('windowactivate', '--sync', dialog)
        self.xdo('mousemove', '--window', dialog, '300', '250')
        self.xdo('click', '1')
        self.type_text('First line')
        self.keys('Return')
        self.type_text('Second line')
        self.keys('ctrl+Return')
        self.wait_menu('Prompt action:', 1)
        self.keys('Return')

        output, _ = self.app.communicate(timeout=8)
        self.assertIn('Apply First line\nSecond line.', output)
        self.assertIn('Apply First line\nSecond line.',
                      self.clipboard_log.read_text(encoding='utf-8'))

    def test_user_input_source_and_manual_selection(self):
        store = self.root / 'config' / 'prompt-picker'
        store.mkdir(parents=True, exist_ok=True)
        encode = lambda value: base64.b64encode(value.encode()).decode()
        fields = [
            'source-input', encode('Root Switch Test'), encode('Source Input'),
            'No', '-', 'No', '-', encode('Apply {{USER_INPUT}}.'), 'Yes',
            encode('Task details'), encode('{{USER_INPUT}}'), 'top', 'top', 'top',
            'No', 'No', 'bottom', 'tree', 'bottom', 'tree', '-', '-',
            'default', 'default', 'default', 'default', 'default',
            'source_manual', 'markdown',
        ]
        (store / 'custom-prompts.tsv').write_text('\t'.join(fields) + '\n')
        self.restart_picker()
        self.open_project_prompt_category('alpha')
        self.type_text('Source Input')
        self.keys('Return')
        self.wait_menu('Select User Input project items:', 1)
        self.keys('Return', 'Right', 'Return')
        dialog = self.wait_dialog('Manual input — Task details')
        self.xdo('windowactivate', '--sync', dialog)
        self.xdo('mousemove', '--window', dialog, '300', '250')
        self.xdo('click', '1')
        self.type_text('Additional details')
        self.keys('ctrl+Return')
        self.wait_menu('Prompt action:', 1)
        self.keys('Return')
        output, _ = self.app.communicate(timeout=8)
        self.assertIn('Selected item:\nFILEPATH.md\nManual input:\nAdditional details', output)

    def test_per_target_input_is_labeled_and_assembled(self):
        store = self.root / 'config' / 'prompt-picker'
        store.mkdir(parents=True, exist_ok=True)
        encode = lambda value: base64.b64encode(value.encode()).decode()
        fields = [
            'pair-input', encode('Root Switch Test'), encode('Pair Input'),
            'Yes', '-', 'No', '-', encode('Apply {{USER_INPUT}}.'), 'Yes',
            encode('New name'), encode('{{USER_INPUT}}'), 'top', 'top', 'top',
            'No', 'No', 'bottom', 'tree', 'bottom', 'tree', '-', '-',
            'default', 'default', 'default', 'default', 'default', 'manual', 'tree', 'Yes',
        ]
        (store / 'custom-prompts.tsv').write_text('\t'.join(fields) + '\n')
        self.restart_picker()
        self.open_project_prompt_category('alpha')
        self.type_text('Pair Input')
        self.keys('Return')
        self.wait_menu('Select target project items:', 1)
        self.keys('Return', 'Right', 'Return')
        dialog = self.wait_dialog('New name — FILEPATH.md')
        self.xdo('windowactivate', '--sync', dialog)
        self.xdo('mousemove', '--window', dialog, '300', '250')
        self.xdo('click', '1')
        self.type_text('new-name.md')
        self.keys('ctrl+Return')
        self.wait_menu('Prompt action:', 1)
        self.keys('Return')
        output, _ = self.app.communicate(timeout=8)
        self.assertIn('- the Markdown file `FILEPATH.md` -> new-name.md', output)

    def test_legacy_companion_git_status_survives_editing(self):
        store = self.root / 'config' / 'prompt-picker'
        store.mkdir(parents=True, exist_ok=True)
        database = store / 'custom-prompts.tsv'
        record = self.custom_prompt_record(
            'gui-git-diff', 'GUI Git Diff', 'Git Diff Prompt',
            'Review the project changes.') + '\tNo\t-\t' + base64.b64encode(
                b'{{USER_INPUT}}').decode() + '\tbottom\tbottom\tbottom\tYes\tCompanion\tbottom'
        database.write_text(record + '\n', encoding='utf-8')

        self.restart_picker()
        self.type_text('GUI Git Diff')
        self.keys('Return')
        self.wait_menu('MENU 1 GUI Git Diff:', 1)
        self.type_text('Git Diff Prompt')
        self.click_prompt_action('Edit')
        dialog = self.wait_dialog('Edit Prompt: Git Diff Prompt')
        self.keys('ctrl+Return')
        self.wait_menu('MENU 1 GUI Git Diff:', 2)

        fields = database.read_text(encoding='utf-8').strip().split('\t')
        self.assertEqual(fields[14], 'Yes')
        self.assertEqual(fields[15:17], ['Companion', 'bottom'])
        self.keys('Escape')
        self.keys('Escape')
        output, _ = self.app.communicate(timeout=5)
        self.assertEqual(output, '')

    def test_empty_git_diff_cancel_uses_native_confirmation_and_returns_to_category(self):
        project = self.root / 'alpha'
        subprocess.run(['git', 'init', '-q'], cwd=project, check=True)
        subprocess.run(['git', 'config', 'user.email', 'picker-tests@example.invalid'],
                       cwd=project, check=True)
        subprocess.run(['git', 'config', 'user.name', 'Prompt Picker Tests'],
                       cwd=project, check=True)
        subprocess.run(['git', 'add', 'FILEPATH.md'], cwd=project, check=True)
        subprocess.run(['git', 'commit', '-qm', 'initial'], cwd=project, check=True)
        store = self.root / 'config' / 'prompt-picker'
        store.mkdir(parents=True, exist_ok=True)
        encode = lambda value: base64.b64encode(value.encode()).decode()
        record = self.custom_prompt_record(
            'gui-empty-diff', 'GUI Git Diff', 'Git Diff Prompt',
            'Review the project changes.') + '\tNo\t' + encode('Enter your input:') + \
            '\t' + encode('{{USER_INPUT}}') + '\tbottom\tbottom\tbottom\tYes'
        (store / 'custom-prompts.tsv').write_text(record + '\n', encoding='utf-8')

        self.restart_picker()
        self.type_text('GUI Git Diff')
        self.keys('Return')
        self.wait_menu('MENU 1 GUI Git Diff:', 1)
        self.type_text('Git Diff Prompt')
        self.keys('Return')
        dialog = self.wait_dialog('No current git diff:')
        self.keys('Escape')
        self.wait_menu('MENU 2 GUI Git Diff:', 1)
        self.assertIsNone(self.app.poll(), 'cancel must return to the category menu')
        self.assertFalse(self.clipboard_log.exists())
        self.keys('Escape')
        self.keys('Escape')
        output, _ = self.app.communicate(timeout=5)
        self.assertEqual(output, '')

    def test_git_prompt_is_nested_under_prompts_and_generates(self):
        self.type_text('1. Git')
        self.keys('Return')
        self.wait_menu('MENU 1 1. Git:', 1)
        self.type_text('Commit All Changes')
        self.keys('Return')
        self.wait_menu('MENU 2 Prompt action:', 1)
        self.keys('Return')
        output, _ = self.app.communicate(timeout=8)
        row = next(line.split('\t') for line in
                   (ROOT / 'default-prompts.tsv').read_text().splitlines()
                   if line.startswith('git.commit_changes\t'))
        self.assertEqual(output.strip(), base64.b64decode(row[7]).decode().strip())

    def test_multi_file_done_is_keyboard_reachable_and_activatable(self):
        self.type_text('7. Markdown')
        self.keys('Return')
        self.wait_menu('MENU 1 Markdown:', 1)
        self.type_text('Fix')
        self.keys('Return')
        self.wait_menu('MENU 2 Select target project items:', 1)
        # Select alpha.py, then use the physical Right Arrow
        # to reveal/focus Done. Right alone must not commit the group.
        self.keys('Return', 'Right')
        self.assertIsNone(self.app.poll(), 'Right must not commit the group')
        self.keys('Return')
        self.wait_menu('MENU 3 Prompt action:', 1)
        self.assertIsNone(self.app.poll(), 'group confirmation must not generate the prompt')

        # Back restores the selected row and puts keyboard focus on the list.
        self.keys('Left')
        self.wait_menu('MENU 2 Select target project items:', 2)
        self.keys('ctrl+Return')
        self.wait_menu('MENU 3 Prompt action:', 2)
        self.keys('Return')
        output, _ = self.app.communicate(timeout=8)
        self.assertIn('alpha.py', output)
        self.assertNotIn('alpha.md', output)

    def test_first_screen_is_prompts_without_inventory_selection(self):
        log = self.log_path.read_text()
        self.assertIn('MENU 0 Prompts:', log)
        self.assertNotIn('Select project inventory:', log)
        self.assertNotIn('Select File or Action:', log)
        self.assertNotIn('No file list found:', log)
        self.keys('Escape')
        output, _ = self.app.communicate(timeout=5)
        self.assertEqual(output, '')

    def test_first_window_frame_contains_the_populated_category_model(self):
        self.wait_menu('first category frame painted after', 1)
        log = self.log_path.read_text()
        ready = log.index('initial category rows ready:')
        shown = log.index('window shown with initial category rows')
        painted = log.index('first category frame painted after')
        self.assertLess(ready, shown)
        self.assertLess(shown, painted)
        self.assertRegex(log, r'initial category rows ready: [1-9][0-9]*')
        self.keys('Return')
        self.wait_menu('MENU 1 ', 1)

    def test_each_invocation_refreshes_active_project_title_and_root(self):
        self.assertEqual(self.xdo('getwindowname', self.win).stdout.strip(),
                         'Prompt Picker — alpha')
        self.keys('Escape')
        self.app.communicate(timeout=5)

        previous_menu_count = self.menu_count('MENU 0 Prompts:')
        self.app_environment['TEST_ACTIVE_PID'] = str(self.children[1].pid)
        self.app = subprocess.Popen(['bash', str(ROOT / 'prompt_picker.sh')],
                                    cwd=self.root, env=self.app_environment,
                                    stdout=subprocess.PIPE, stderr=self.log, text=True)
        self.win = None
        for _ in range(160):
            found = self.xdo('search', '--onlyvisible', '--pid', str(self.app.pid),
                             '--name', '^Prompt Picker — beta$')
            if found.stdout.strip():
                self.win = found.stdout.splitlines()[-1]
                break
            time.sleep(.05)
        self.assertIsNotNone(self.win, 'second picker window did not use beta context')
        self.assertEqual(self.xdo('getwindowname', self.win).stdout.strip(),
                         'Prompt Picker — beta')
        self.wait_menu('MENU 0 Prompts:', previous_menu_count + 1)
        self.assertNotIn('Select project inventory:', self.log_path.read_text())
        self.keys('Escape')
        output, _ = self.app.communicate(timeout=5)
        self.assertEqual(output, '')

    def test_window_manager_close_cancels_without_output(self):
        if not shutil.which('wmctrl'):
            self.skipTest('wmctrl is unavailable')
        subprocess.run(['wmctrl', '-ic', hex(int(self.win))], check=True)
        output, _ = self.app.communicate(timeout=5)
        self.assertEqual(output, '')

    def test_delete_button_confirms_named_prompt_and_cancel_preserves_it(self):
        store = self.root / 'config' / 'prompt-picker'
        store.mkdir(parents=True, exist_ok=True)
        encode = lambda value: base64.b64encode(value.encode()).decode()
        first = '\t'.join(('gui-delete-1', encode('GUI Delete Category'),
                           encode('GUI Named Prompt'), 'No', '-', 'No', '-',
                           encode('first body')))
        second = '\t'.join(('gui-delete-2', encode('GUI Delete Category'),
                            encode('GUI Sibling Prompt'), 'No', '-', 'No', '-',
                            encode('second body')))
        database = store / 'custom-prompts.tsv'
        original = first + '\n' + second + '\n'
        database.write_text(original)

        self.restart_picker()
        self.type_text('GUI Delete Category')
        self.keys('Return')
        self.wait_menu('MENU 1 GUI Delete Category:', 1)
        self.keys('Down')  # Select the sibling, then delete the first row by its own control.

        def click_delete():
            # The root multi-select stage expands the window to 900 px. Shrink
            # it to fit smaller X11 desktops before clicking the final column.
            self.xdo('windowsize', self.win, '760', '500')
            self.xdo('windowmove', self.win, '100', '100')
            self.xdo('windowactivate', '--sync', self.win)
            time.sleep(.3)
            geometry = self.xdo('getwindowgeometry', '--shell', self.win).stdout
            values = dict(line.split('=', 1) for line in geometry.splitlines() if '=' in line)
            # The tree view is inset by 12 px, and the Delete cell is the final
            # 60 px column. The first row is just below the 72 px header area.
            self.xdo('mousemove', '--window', self.win,
                     str(int(values['WIDTH']) - 42), '110')
            self.xdo('click', '1')
            for _ in range(40):
                windows = self.xdo('search', '--onlyvisible', '--pid', str(self.app.pid))
                window_ids = [value for value in windows.stdout.splitlines()
                              if value and value != self.win]
                if window_ids:
                    return window_ids[-1]
                time.sleep(.05)
            pointer = self.xdo('getmouselocation', '--shell').stdout
            self.fail('delete confirmation did not open: ' + self.log_path.read_text() +
                      f'geometry={geometry}; pointer={pointer}')

        dialog = click_delete()
        self.xdo('windowactivate', '--sync', dialog)
        self.keys('Escape')
        self.assertEqual(database.read_text(), original)

        dialog = click_delete()
        self.xdo('windowactivate', '--sync', dialog)
        self.keys('Tab', 'Return')
        self.wait_menu('MENU 1 GUI Delete Category:', 2)
        self.assertEqual([row for row in database.read_text().splitlines()
                          if not row.startswith('#CATEGORY\t')], [second])
        self.assertIn("MENU 1 GUI Delete Category: ['1. GUI Sibling Prompt']",
                      self.log_path.read_text())
        self.keys('Escape')
        output, _ = self.app.communicate(timeout=5)
        self.assertEqual(output, '')

    def test_category_edit_and_delete_controls_cancel_without_changing_records(self):
        store = self.root / 'config' / 'prompt-picker'
        store.mkdir(parents=True, exist_ok=True)
        database = store / 'custom-prompts.tsv'
        original = self.custom_prompt_record(
            'gui-category-prompt', 'GUI Category', 'Category Prompt', 'category body')
        database.write_text(original + '\n')

        self.restart_picker()
        self.type_text('GUI Category')

        self.click_prompt_action('Edit')
        self.wait_dialog('Edit Category: GUI Category')
        self.keys('Escape')
        self.assertEqual(database.read_text(), original + '\n')

        self.click_prompt_action('Delete')
        self.wait_dialog()
        self.keys('Escape')
        self.assertEqual(database.read_text(), original + '\n')
        self.keys('Return')
        self.wait_menu('MENU 1 GUI Category:', 1)
        self.keys('Escape')
        self.keys('Escape')
        output, _ = self.app.communicate(timeout=5)
        self.assertEqual(output, '')

    def test_category_save_restores_selection_after_rename(self):
        store = self.root / 'config' / 'prompt-picker'
        store.mkdir(parents=True, exist_ok=True)
        (store / 'custom-prompts.tsv').write_text('\n'.join([
            self.custom_prompt_record('first', 'First Category', 'First', 'first body'),
            self.custom_prompt_record('second', 'Work Category', 'Second', 'second body'),
        ]) + '\n')
        self.restart_picker()
        self.type_text('Work Category')
        self.click_prompt_action('Edit')
        dialog = self.wait_dialog('Edit Category: Work Category')
        count = self.menu_count('MENU 0 Prompts:')
        self.save_dialog(dialog)
        self.wait_menu('MENU 0 Prompts:', count + 1)
        self.keys('Return')
        self.wait_menu('MENU 1 Work Category:', 1)
        self.back_to_project_picker()
        self.type_text('Work Category')
        self.click_prompt_action('Edit')
        dialog = self.wait_dialog('Edit Category: Work Category')
        self.keys('ctrl+a')
        self.type_text('Renamed Category')
        count = self.menu_count('MENU 0 Prompts:')
        self.save_dialog(dialog)
        self.wait_menu('MENU 0 Prompts:', count + 1)
        self.keys('Return')
        self.wait_menu('MENU 1 Renamed Category:', 1)

    def test_prompt_save_restores_edited_prompt_selection(self):
        store = self.root / 'config' / 'prompt-picker'
        store.mkdir(parents=True, exist_ok=True)
        (store / 'custom-prompts.tsv').write_text('\n'.join([
            self.custom_prompt_record('first', 'Work Category', 'First Prompt', 'first body'),
            self.custom_prompt_record('second', 'Work Category', 'Second Prompt', 'second body'),
        ]) + '\n')
        self.restart_picker()
        self.keys('Return')
        self.wait_menu('MENU 1 Work Category:', 1)
        self.type_text('Second Prompt')
        self.click_prompt_action('Edit')
        dialog = self.wait_dialog('Edit Prompt: Second Prompt')
        time.sleep(.5)
        self.xdo('windowmove', dialog, '100', '50')
        self.xdo('mousemove', '--window', dialog, '420', '650')
        self.xdo('click', '1')
        self.keys('ctrl+Return')
        self.wait_menu('MENU 1 Work Category:', 2)
        self.keys('Return')
        self.wait_menu('MENU 2 Generate prompt:', 1)
        self.assertIn('second body', self.log_path.read_text())

    def test_category_add_prompt_opens_scoped_editor_and_cancel_preserves_storage(self):
        store = self.root / 'config' / 'prompt-picker'
        store.mkdir(parents=True, exist_ok=True)
        database = store / 'custom-prompts.tsv'
        original = self.custom_prompt_record(
            'gui-create-seed', 'GUI Create Category', 'Existing Prompt', 'existing body')
        database.write_text(original + '\n')

        self.restart_picker()
        original_storage = {path.name: path.read_bytes() for path in store.iterdir()}
        self.type_text('GUI Create Category')
        self.click_prompt_action('Add Prompt')
        self.wait_dialog('Add Prompt: GUI Create Category')
        self.keys('Escape')
        self.assertEqual({path.name: path.read_bytes() for path in store.iterdir()},
                         original_storage)

        self.keys('ctrl+a')
        self.type_text('Add Category')
        self.keys('Return')
        self.wait_dialog('Add Category')
        self.keys('Escape')
        self.assertEqual({path.name: path.read_bytes() for path in store.iterdir()},
                         original_storage)

    def test_add_prompt_hides_placement_controls_and_keeps_context_toggles(self):
        try:
            import pyatspi
        except ImportError:
            self.skipTest('AT-SPI Python bindings are unavailable')

        store = self.root / 'config' / 'prompt-picker'
        store.mkdir(parents=True, exist_ok=True)
        (store / 'custom-prompts.tsv').write_text(self.custom_prompt_record(
            'gui-create-seed', 'GUI Create Category', 'Existing Prompt', 'body') + '\n')
        self.restart_picker()
        self.type_text('GUI Create Category')
        self.click_prompt_action('Add Prompt')
        self.wait_dialog('Add Prompt: GUI Create Category')

        def descendants(widget):
            yield widget
            for child in widget:
                yield from descendants(child)

        desktop = pyatspi.Registry.getDesktop(0)
        app = next((item for item in desktop if item.get_process_id() == self.app.pid), None)
        if app is None:
            self.skipTest('GTK accessibility tree is unavailable')
        dialog = next(item for item in descendants(app)
                      if item.name == 'Add Prompt: GUI Create Category')
        widgets = list(descendants(dialog))
        self.assertFalse(any('Fallback Placement' in (item.name or '') for item in widgets))
        for name in ('Target', 'Reference', 'User Input', 'Git Diff', 'Git Status'):
            toggle = next(item for item in widgets
                          if item.getRoleName() == 'check box' and item.name == name)
            self.assertTrue(toggle.getState().contains(pyatspi.STATE_SENSITIVE))
            self.assertTrue(toggle.queryAction().doAction(0))
            self.assertTrue(toggle.getState().contains(pyatspi.STATE_CHECKED))
        self.keys('Escape')

    def test_mapping_toolbar_follows_toggles_and_inserts_at_cursor(self):
        try:
            import pyatspi
        except ImportError:
            self.skipTest('AT-SPI Python bindings are unavailable')

        store = self.root / 'config' / 'prompt-picker'
        store.mkdir(parents=True, exist_ok=True)
        (store / 'custom-prompts.tsv').write_text(self.custom_prompt_record(
            'gui-mapping-seed', 'GUI Mapping Category', 'Existing Prompt', 'body') + '\n')
        self.restart_picker()
        self.type_text('GUI Mapping Category')
        self.click_prompt_action('Add Prompt')
        self.wait_dialog('Add Prompt: GUI Mapping Category')

        def descendants(widget):
            yield widget
            for child in widget:
                yield from descendants(child)

        desktop = pyatspi.Registry.getDesktop(0)
        app = next((item for item in desktop if item.get_process_id() == self.app.pid), None)
        if app is None:
            self.skipTest('GTK accessibility tree is unavailable')
        dialog = next(item for item in descendants(app)
                      if item.name == 'Add Prompt: GUI Mapping Category')
        widgets = list(descendants(dialog))
        def named(role, name):
            return next(item for item in widgets if item.getRoleName() == role and item.name == name)

        input_toggle = named('check box', 'User Input')
        reference_toggle = named('check box', 'Reference')
        per_input = named('check box', 'Per-Target Input')
        per_reference = named('check box', 'Per-Target Reference')
        input_button = next(item for item in widgets if (item.name or '').startswith('Per-Target Input Mapping —'))
        reference_button = next(item for item in widgets if (item.name or '').startswith('Per-Target Reference Mapping —'))
        self.assertFalse(input_button.getState().contains(pyatspi.STATE_SENSITIVE))
        self.assertFalse(reference_button.getState().contains(pyatspi.STATE_SENSITIVE))
        input_toggle.queryAction().doAction(0)
        reference_toggle.queryAction().doAction(0)
        per_input.queryAction().doAction(0)
        self.assertTrue(input_button.getState().contains(pyatspi.STATE_SENSITIVE))
        self.assertFalse(reference_button.getState().contains(pyatspi.STATE_SENSITIVE))
        per_reference.queryAction().doAction(0)
        self.assertTrue(reference_button.getState().contains(pyatspi.STATE_SENSITIVE))
        body = next(item for item in widgets if item.getRoleName() == 'text' and
                    item.getState().contains(pyatspi.STATE_MULTI_LINE) and
                    item.getState().contains(pyatspi.STATE_EDITABLE))
        body.queryEditableText().setTextContents('before after')
        body.queryText().setCaretOffset(7)
        input_button.queryAction().doAction(0)
        reference_button.queryAction().doAction(0)
        self.assertEqual(body.queryText().getText(0, -1),
                         'before {{PER_TARGET_INPUT_MAPPING}}{{PER_TARGET_REFERENCE_MAPPING}}after')
        per_input.queryAction().doAction(0)
        self.assertFalse(input_button.getState().contains(pyatspi.STATE_SENSITIVE))
        self.assertTrue(reference_button.getState().contains(pyatspi.STATE_SENSITIVE))
        self.keys('Escape')

    def test_optional_target_control_and_toolbar(self):
        try:
            import pyatspi
        except ImportError:
            self.skipTest('AT-SPI Python bindings are unavailable')
        store = self.root / 'config' / 'prompt-picker'
        store.mkdir(parents=True, exist_ok=True)
        (store / 'custom-prompts.tsv').write_text(self.custom_prompt_record(
            'optional-seed', 'Optional GUI', 'Existing Prompt', 'body') + '\n')
        self.restart_picker()
        self.type_text('Optional GUI')
        self.click_prompt_action('Add Prompt')
        self.wait_dialog('Add Prompt: Optional GUI')

        def descendants(widget):
            yield widget
            for child in widget:
                yield from descendants(child)

        app = next((item for item in pyatspi.Registry.getDesktop(0)
                    if item.get_process_id() == self.app.pid), None)
        if app is None:
            self.skipTest('GTK accessibility tree is unavailable')
        dialog = next(item for item in descendants(app) if item.name == 'Add Prompt: Optional GUI')
        widgets = list(descendants(dialog))
        target = next(item for item in widgets if item.getRoleName() == 'check box' and item.name == 'Target')
        optional = next(item for item in target.parent
                        if item.getRoleName() == 'check box' and item.name == 'Optional')
        button = next(item for item in widgets if item.getRoleName() == 'push button'
                      and (item.name or '').startswith('Target — Insert'))
        self.assertFalse(optional.getState().contains(pyatspi.STATE_SENSITIVE))
        self.assertFalse(button.getState().contains(pyatspi.STATE_SENSITIVE))
        target.queryAction().doAction(0)
        self.assertTrue(optional.getState().contains(pyatspi.STATE_SENSITIVE))
        self.assertTrue(button.getState().contains(pyatspi.STATE_SENSITIVE))
        body = next(item for item in widgets if item.getRoleName() == 'text' and
                    item.getState().contains(pyatspi.STATE_MULTI_LINE) and
                    item.getState().contains(pyatspi.STATE_EDITABLE))
        body.queryEditableText().setTextContents('')
        button.queryAction().doAction(0)
        self.assertEqual(body.queryText().getText(0, -1), '{{TARGET_ITEMS}}')
        optional.queryAction().doAction(0)
        self.assertTrue(button.getState().contains(pyatspi.STATE_SENSITIVE))
        body.queryEditableText().setTextContents('before after')
        body.queryText().setCaretOffset(7)
        button.queryAction().doAction(0)
        self.assertEqual(body.queryText().getText(0, -1),
                         'before {{TARGET_FILES_OPTIONAL}}after')
        target.queryAction().doAction(0)
        self.assertFalse(optional.getState().contains(pyatspi.STATE_CHECKED))
        self.assertFalse(button.getState().contains(pyatspi.STATE_SENSITIVE))
        self.keys('Escape')

    def test_optional_input_skip_omits_section_in_clipboard(self):
        store = self.root / 'config' / 'prompt-picker'
        store.mkdir(parents=True, exist_ok=True)
        encode = lambda value: base64.b64encode(value.encode()).decode()
        body = 'Begin\n{{USER_INPUT_OPTIONAL}}\nEnd'
        fields = ['optional-input', encode('Root Switch Test'), encode('Optional Input'),
                  'No', '-', 'No', '-', encode(body), 'Yes', '-', encode('{{USER_INPUT}}'),
                  'bottom', 'bottom', 'bottom', 'No', 'No', 'bottom', 'tree', 'bottom',
                  'tree', '-', '-', 'default', 'default', 'default', 'default', 'default',
                  'manual', 'tree', 'No', 'arrow', 'No', 'arrow', 'No,No,Yes,No,No']
        (store / 'custom-prompts.tsv').write_text('\t'.join(fields) + '\n')
        (self.root / 'bin' / 'xdotool').write_text(
            '#!/bin/bash\ncase "$1" in getactivewindow) echo 42;; '
            'getwindowname) echo "$TEST_ACTIVE_TITLE";; getwindowpid) echo "$TEST_ACTIVE_PID";; '
            'windowactivate|key) exit 0;; *) exit 1;; esac\n')
        self.restart_picker()
        self.open_project_prompt_category('alpha')
        self.type_text('Optional Input')
        self.keys('Return')
        self.wait_menu('User Input (optional):', 1)
        self.type_text('Skip User Input')
        self.keys('Return')
        self.wait_menu('Prompt action:', 1)
        self.keys('Return')
        try:
            output, _ = self.app.communicate(timeout=8)
        except subprocess.TimeoutExpired:
            self.fail('picker did not complete after Skip:\n' + self.log_path.read_text())
        self.assertEqual(output, 'Begin\nEnd\n')
        self.assertEqual(self.clipboard_log.read_text(encoding='utf-8'), 'Begin\nEnd' * 2)

    def test_category_add_prompt_saves_new_blank_definition_at_selected_category_order(self):
        store = self.root / 'config' / 'prompt-picker'
        store.mkdir(parents=True, exist_ok=True)
        database = store / 'custom-prompts.tsv'
        seed = self.custom_prompt_record(
            'gui-create-seed', 'GUI Create Category', 'Existing Prompt', 'existing body')
        database.write_text(self.custom_prompt_record(
            'gui-first', 'First Category', 'First Prompt', 'first body') + '\n' + seed + '\n')

        self.restart_picker()
        self.type_text('GUI Create Category')
        self.click_prompt_action('Add Prompt')
        dialog = self.wait_dialog('Add Prompt: GUI Create Category')
        self.type_text('GUI Created Prompt')
        self.xdo('mousemove', '--window', dialog, '150', '600')
        self.xdo('click', '1')
        self.type_text('Review selected category.')
        self.keys('ctrl+Return')
        self.wait_menu('MENU 0 Prompts:', 3)

        records = [row.split('\t') for row in database.read_text().splitlines()
                   if not row.startswith('#CATEGORY\t')]
        created = next(row for row in records
                       if base64.b64decode(row[2]).decode() == 'GUI Created Prompt')
        self.assertEqual(base64.b64decode(created[1]).decode(), 'GUI Create Category')
        self.assertEqual(base64.b64decode(created[7]).decode(),
                         'Review selected category.')
        self.assertEqual((created[3], created[4], created[5], created[6], created[8]),
                         ('No', '-', 'No', '-', 'No'))
        self.assertEqual(created[11:14], ['bottom', 'bottom', 'bottom'])
        category_order = [row[0] for row in records
                          if base64.b64decode(row[1]).decode() == 'GUI Create Category']
        self.assertEqual(category_order, ['gui-create-seed', created[0]])
        self.keys('Return')
        self.wait_menu('MENU 1 GUI Create Category:', 1)

    def test_add_prompt_with_git_diff_and_status_saves_and_runs_after_reopening_category(self):
        project = self.root / 'alpha'
        subprocess.run(['git', 'init', '-q'], cwd=project, check=True)
        subprocess.run(['git', 'config', 'user.email', 'picker-tests@example.invalid'],
                       cwd=project, check=True)
        subprocess.run(['git', 'config', 'user.name', 'Prompt Picker Tests'],
                       cwd=project, check=True)
        subprocess.run(['git', 'add', 'FILEPATH.md'], cwd=project, check=True)
        subprocess.run(['git', 'commit', '-qm', 'initial'], cwd=project, check=True)
        with (project / 'FILEPATH.md').open('a') as tracked:
            tracked.write('Changed for diff test\n')

        self.type_text('1. Git')
        self.click_prompt_action('Add Prompt')
        dialog = self.wait_dialog('Add Prompt: Git')
        self.type_text('GUI Created Diff')
        self.xdo('mousemove', '--window', dialog, '22', '420')
        self.xdo('click', '1')
        self.xdo('mousemove', '--window', dialog, '355', '420')
        self.xdo('click', '1')
        self.xdo('mousemove', '--window', dialog, '150', '600')
        self.xdo('click', '1')
        self.type_text('Review the working tree. {{GIT_STATUS}} {{GIT_DIFF}}')
        self.keys('ctrl+Return')
        self.wait_menu('MENU 0 Prompts:', 2)

        database = self.root / 'config' / 'prompt-picker' / 'custom-prompts.tsv'
        fields = next(row.split('\t') for row in database.read_text().splitlines()
                      if not row.startswith('#CATEGORY\t') and
                      base64.b64decode(row.split('\t')[2]).decode() == 'GUI Created Diff')
        self.assertEqual(fields[3:7], ['No', '-', 'No', '-'])
        self.assertEqual(fields[14], 'Yes')
        self.assertEqual(fields[15:17], ['Yes', 'bottom'])
        self.assertEqual(base64.b64decode(fields[7]).decode(),
                         'Review the working tree. {{GIT_STATUS}} {{GIT_DIFF}}')
        self.type_text('1. Git')
        self.keys('Return')
        self.wait_menu('MENU 1 1. Git:', 1)
        self.type_text('GUI Created Diff')
        self.keys('Return')
        self.wait_menu('Prompt action:', 1)
        self.keys('Return')
        output, _ = self.app.communicate(timeout=8)
        self.assertIn('## Git Status', output)
        self.assertIn(' M FILEPATH.md', output)
        self.assertIn('+Changed for diff test', output)
        self.assertLess(output.index('## Git Status'), output.index('## Git Diff'))
        self.assertIn('Review the working tree.', output)
        self.assertIn('+Changed for diff test', self.clipboard_log.read_text())

    def test_add_category_creates_empty_category_at_selected_position(self):
        store = self.root / 'config' / 'prompt-picker'

        self.type_text('Add Category')
        self.keys('Return')
        self.wait_dialog('Add Category')
        self.type_text('GUI New Category')
        self.keys('Tab', 'End', 'Tab', 'ctrl+a')
        self.type_text('1')
        self.keys('Tab', 'Tab', 'Return')
        self.wait_menu('MENU 0 Prompts:', 2)

        saved_categories = [base64.b64decode(row.split('\t')[1]).decode() for row in
                            (store / 'custom-prompts.tsv').read_text().splitlines()
                            if row.startswith('#CATEGORY\t')]
        self.assertEqual(saved_categories[0], 'GUI New Category')
        self.assertTrue((store / 'custom-prompts.tsv').exists())
        latest_menu = self.log_path.read_text().split('MENU 0 Prompts:')[-1]
        self.assertIn('GUI New Category', latest_menu)

    def test_group_manager_creates_empty_group(self):
        store = self.root / 'config' / 'prompt-picker'
        self.type_text('1. Git')
        self.click_prompt_action('Groups')
        dialog = self.wait_dialog('Groups: Git')
        geometry = self.xdo('getwindowgeometry', '--shell', dialog).stdout
        values = dict(line.split('=', 1) for line in geometry.splitlines() if '=' in line)
        self.xdo('mousemove', '--window', dialog, str(int(values['WIDTH']) - 300),
                 str(int(values['HEIGHT']) - 28))
        self.xdo('click', '1')
        self.wait_dialog('Add Group')
        self.type_text('GUI Empty Group')
        self.keys('Return')
        self.wait_menu('MENU 0 Prompts:', 2)
        self.assertIn(base64.b64encode(b'GUI Empty Group').decode(),
                      (store / 'custom-prompts.tsv').read_text())

    def test_empty_group_inline_actions_open_dialogs(self):
        database = self.root / 'config' / 'prompt-picker' / 'custom-prompts.tsv'
        encode = lambda value: base64.b64encode(value.encode()).decode()
        database.write_text('#CATEGORY\t' + encode('Empty Category') + '\n' +
                            '#GROUP\tempty-id\t' + encode('Empty Category') +
                            '\t' + encode('Empty Group') + '\n')
        self.restart_picker()
        self.type_text('Empty Category')
        self.keys('Return')
        self.wait_menu('MENU 1 Empty Category:', 1)
        self.click_prompt_action('Add Prompt')
        self.wait_dialog('Add Prompt: Empty Category')
        self.keys('Escape')
        self.click_prompt_action('Edit')
        self.wait_dialog('Edit Group')
        self.keys('Escape')
        self.click_prompt_action('Delete')
        self.wait_dialog()
        self.keys('Escape')
        self.assertIn('#GROUP\tempty-id\t', database.read_text())

    def test_duplicate_prompt_action_refreshes_catalog(self):
        store = self.root / 'config' / 'prompt-picker'
        database = store / 'custom-prompts.tsv'
        record = self.custom_prompt_record('duplicate-id', 'Copy Category', 'Original', 'body')
        database.write_text(record + '\n')
        self.restart_picker()
        self.type_text('Copy Category')
        self.keys('Return')
        self.wait_menu('MENU 1 Copy Category:', 1)
        self.click_prompt_action('Duplicate')
        self.wait_menu('MENU 1 Copy Category:', 2)
        records = [row.split('\t') for row in database.read_text().splitlines()
                   if row and not row.startswith('#')]
        self.assertEqual(len(records), 2)
        self.assertNotEqual(records[0][0], records[1][0])
        self.assertEqual(base64.b64decode(records[1][2]).decode(), 'Original (Copy)')
        self.assertEqual(records[0][3:], records[1][3:])

    def test_quick_move_prompt_into_group(self):
        store = self.root / 'config' / 'prompt-picker'
        database = store / 'custom-prompts.tsv'
        record = self.custom_prompt_record('move-id', 'Move Category', 'Move Prompt', 'body')
        encode = lambda value: base64.b64encode(value.encode()).decode()
        database.write_text(record + '\n#GROUP\tgroup-id\t' + encode('Move Category') +
                            '\t' + encode('Destination') + '\n')
        self.restart_picker()
        self.type_text('Move Category')
        self.keys('Return')
        self.wait_menu('MENU 1 Move Category:', 1)
        self.type_text('Move Prompt')
        self.click_prompt_action('Move')
        dialog = self.wait_dialog('Move to Group: Move Prompt')
        self.xdo('windowactivate', '--sync', dialog)
        self.keys('space', 'Down', 'Return')
        geometry = self.xdo('getwindowgeometry', '--shell', dialog).stdout
        values = dict(line.split('=', 1) for line in geometry.splitlines() if '=' in line)
        self.xdo('mousemove', '--window', dialog, str(int(values['WIDTH']) - 35),
                 str(int(values['HEIGHT']) - 20))
        self.xdo('click', '1')
        self.wait_menu('MENU 1 Move Category:', 2)
        self.assertIn('#MEMBER\tmove-id\tgroup-id', database.read_text())

    def test_editor_assigns_prompt_to_group(self):
        store = self.root / 'config' / 'prompt-picker'
        database = store / 'custom-prompts.tsv'
        record = self.custom_prompt_record('edit-id', 'Edit Category', 'Edit Prompt', 'body')
        encode = lambda value: base64.b64encode(value.encode()).decode()
        database.write_text(record + '\n#GROUP\tgroup-id\t' + encode('Edit Category') +
                            '\t' + encode('Destination') + '\n')
        self.restart_picker()
        self.type_text('Edit Category')
        self.keys('Return')
        self.wait_menu('MENU 1 Edit Category:', 1)
        self.type_text('Edit Prompt')
        self.click_prompt_action('Edit')
        dialog = self.wait_dialog('Edit Prompt: Edit Prompt')
        self.xdo('windowactivate', '--sync', dialog)
        geometry = self.xdo('getwindowgeometry', '--shell', dialog).stdout
        values = dict(line.split('=', 1) for line in geometry.splitlines() if '=' in line)
        self.xdo('mousemove', '--window', dialog, str(int(values['WIDTH']) - 70), '38')
        self.xdo('click', '1')
        self.keys('Down', 'Return')
        self.xdo('mousemove', '--window', dialog, str(int(values['WIDTH']) * 62 // 100),
                 str(int(values['HEIGHT']) - 30))
        self.xdo('click', '1')
        self.wait_menu('MENU 1 Edit Category:', 2)
        self.assertIn('#MEMBER\tedit-id\tgroup-id', database.read_text())

    def test_prompt_controls_survive_root_switches_and_use_current_prompt_ids(self):
        store = self.root / 'config' / 'prompt-picker'
        store.mkdir(parents=True, exist_ok=True)
        records = [
            self.custom_prompt_record('delete-cfd', 'Root Switch Test',
                                      'Delete CFD', 'delete cfd body'),
            self.custom_prompt_record('edit-cfd', 'Root Switch Test',
                                      'Edit CFD', 'edit cfd body'),
            self.custom_prompt_record('delete-dev', 'Root Switch Test',
                                      'Delete Dev', 'delete dev body'),
            self.custom_prompt_record('edit-dev', 'Root Switch Test',
                                      'Edit Dev', 'edit dev body'),
        ]
        database = store / 'custom-prompts.tsv'
        database.write_text('\n'.join(records) + '\n')

        self.restart_picker()
        # Open cfd-toolkit first, exercise both controls, then switch to
        # prompt-picker and repeat the operations after the menu has been rebuilt.
        self.open_project_prompt_category('cfd-toolkit')
        self.type_text('Edit CFD')
        self.click_prompt_action('Edit')
        self.wait_dialog('Edit Prompt: Edit CFD')
        self.keys('Escape')

        self.keys('ctrl+a')
        self.type_text('Delete CFD')
        count = self.menu_count('MENU 1 Root Switch Test:')
        self.click_prompt_action('Delete')
        self.wait_dialog()
        self.keys('Tab', 'Return')
        self.wait_menu('MENU 1 Root Switch Test:', count + 1)
        remaining = database.read_text().splitlines()
        self.assertNotIn(records[0], remaining)
        self.assertIn(records[1], remaining)
        self.assertIn(records[2], remaining)
        self.assertIn(records[3], remaining)

        # Filtering leaves only the named row visible.  The edit action must
        # still open the record associated with its stable ID.
        self.type_text('Edit CFD')
        self.click_prompt_action('Edit')
        self.wait_dialog('Edit Prompt: Edit CFD')
        self.keys('Escape')

        self.back_to_project_picker()
        self.open_project_prompt_category('prompt-picker')
        self.type_text('Edit Dev')
        self.click_prompt_action('Edit')
        self.wait_dialog('Edit Prompt: Edit Dev')
        self.keys('Escape')

        self.keys('ctrl+a')
        self.type_text('Delete Dev')
        count = self.menu_count('MENU 1 Root Switch Test:')
        self.click_prompt_action('Delete')
        self.wait_dialog()
        self.keys('Tab', 'Return')
        self.wait_menu('MENU 1 Root Switch Test:', count + 1)
        remaining = database.read_text().splitlines()
        self.assertIn(records[1], remaining)
        self.assertNotIn(records[2], remaining)
        self.assertIn(records[3], remaining)

        # Switch back and forth repeatedly; the remaining controls must keep
        # resolving to their own records after filtering and refreshes.
        self.back_to_project_picker()
        self.open_project_prompt_category('cfd-toolkit')
        self.type_text('Edit CFD')
        self.click_prompt_action('Edit')
        self.wait_dialog('Edit Prompt: Edit CFD')
        self.keys('Escape')
        self.back_to_project_picker()
        self.open_project_prompt_category('prompt-picker')
        self.type_text('Edit Dev')
        self.click_prompt_action('Edit')
        self.wait_dialog('Edit Prompt: Edit Dev')
        self.keys('Escape')
        self.assertEqual([row for row in database.read_text().splitlines()
                          if not row.startswith('#CATEGORY\t')], [records[1], records[3]])

    def test_prompt_controls_work_when_dev_toolbox_is_opened_first(self):
        store = self.root / 'config' / 'prompt-picker'
        store.mkdir(parents=True, exist_ok=True)
        edit_dev = self.custom_prompt_record(
            'edit-dev-first', 'Root Switch Test', 'Edit Dev First', 'dev body')
        delete_cfd = self.custom_prompt_record(
            'delete-cfd-second', 'Root Switch Test', 'Delete CFD Second', 'cfd body')
        database = store / 'custom-prompts.tsv'
        database.write_text(edit_dev + '\n' + delete_cfd + '\n')

        self.restart_picker()
        self.open_project_prompt_category('prompt-picker')
        self.type_text('Edit Dev First')
        self.click_prompt_action('Edit')
        self.wait_dialog('Edit Prompt: Edit Dev First')
        self.keys('Escape')

        self.back_to_project_picker()
        self.open_project_prompt_category('cfd-toolkit')
        self.type_text('Delete CFD Second')
        count = self.menu_count('MENU 1 Root Switch Test:')
        self.click_prompt_action('Delete')
        self.wait_dialog()
        self.keys('Tab', 'Return')
        self.wait_menu('MENU 1 Root Switch Test:', count + 1)
        self.assertEqual([row for row in database.read_text().splitlines()
                          if not row.startswith('#CATEGORY\t')], [edit_dev])


if __name__ == '__main__':
    unittest.main()
