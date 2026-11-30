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
        bindir = self.root / 'bin'
        bindir.mkdir()
        (bindir / 'xdotool').write_text(
            '#!/bin/bash\ncase "$1" in getactivewindow) echo 42;; '
            'getwindowpid) echo "$TEST_PARENT";; *) exit 1;; esac\n')
        (bindir / 'xclip').write_text(
            '#!/bin/bash\nif [[ " $* " == *" -o "* ]]; then echo test; '
            'else cat >> "$PICKER_CLIPBOARD_LOG"; fi\n')
        for file in bindir.iterdir():
            file.chmod(0o755)
        self.log_path = self.root / 'log'
        self.clipboard_log = self.root / 'clipboard.log'
        self.log = self.log_path.open('w+')
        env = os.environ.copy()
        env.update(PATH=str(bindir) + ':' + env['PATH'], TEST_PARENT=str(os.getpid()),
                   PICKER_TEST_MODE='1',
                   PICKER_DEBUG='1', XDG_CONFIG_HOME=str(self.root / 'config'),
                   PICKER_CLIPBOARD_LOG=str(self.clipboard_log))
        self.app = subprocess.Popen(['bash', str(ROOT / 'prompt_picker.sh')],
                                    cwd=self.root, env=env, stdout=subprocess.PIPE,
                                    stderr=self.log, text=True)
        self.win = None
        self.addCleanup(self.cleanup_picker)
        for _ in range(160):
            found = self.xdo('search', '--onlyvisible', '--pid', str(self.app.pid), '--name', '^Prompt Picker$')
            if found.stdout.strip():
                self.win = found.stdout.splitlines()[-1]
                break
            time.sleep(.05)
        self.assertIsNotNone(self.win, 'picker window not found: ' + self.log_path.read_text())
        self.xdo('windowactivate', '--sync', self.win)
        self.wait_menu('MENU 0 Select project inventory:', 1)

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

    def menu_count(self, text):
        return self.log_path.read_text().count(text)

    def click_prompt_action(self, action):
        self.xdo('windowsize', self.win, '760', '500')
        self.xdo('windowmove', self.win, '100', '100')
        self.xdo('windowactivate', '--sync', self.win)
        time.sleep(.3)
        geometry = self.xdo('getwindowgeometry', '--shell', self.win).stdout
        values = dict(line.split('=', 1) for line in geometry.splitlines() if '=' in line)
        x_offset = {'Add Prompt': 206, 'Edit': 128, 'Delete': 42}[action]
        self.xdo('mousemove', '--window', self.win,
                 str(int(values['WIDTH']) - x_offset), '110')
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

    def custom_prompt_record(self, prompt_id, category, name, body):
        encode = lambda value: base64.b64encode(value.encode()).decode()
        return '\t'.join((prompt_id, encode(category), encode(name), 'No', '-',
                          'No', '-', encode(body)))

    def open_project_prompt_category(self, project_name):
        self.keys('ctrl+a')
        self.type_text(project_name)
        count = self.menu_count('MENU 1 Select File or Action:')
        self.keys('Return')
        self.wait_menu('MENU 1 Select File or Action:', count + 1)
        self.type_text('1. Prompts')
        count = self.menu_count('MENU 2 Prompts:')
        self.keys('Return')
        self.wait_menu('MENU 2 Prompts:', count + 1)
        self.type_text('Root Switch Test')
        count = self.menu_count('MENU 3 Root Switch Test:')
        self.keys('Return')
        self.wait_menu('MENU 3 Root Switch Test:', count + 1)

    def back_to_project_picker(self):
        count = self.menu_count('MENU 2 Prompts:')
        self.keys('Left')
        self.wait_menu('MENU 2 Prompts:', count + 1)
        count = self.menu_count('MENU 1 Select File or Action:')
        self.keys('Left')
        self.wait_menu('MENU 1 Select File or Action:', count + 1)
        count = self.menu_count('MENU 0 Select project inventory:')
        self.keys('Left')
        self.wait_menu('MENU 0 Select project inventory:', count + 1)

    def test_back_restores_cached_menu_and_reuses_inventory_candidates(self):
        self.keys('Left', 'Down', 'Up', 'Right')
        self.wait_menu('MENU 1 Select File or Action:', 1)

        self.keys('Left')
        self.wait_menu('MENU 0 Select project inventory:', 2)
        self.type_text('beta')
        self.keys('Return')
        self.wait_menu('MENU 1 Select File or Action:', 2)

        self.type_text('1. Prompts')
        self.keys('Return')
        self.wait_menu('MENU 2 Prompts:', 1)
        self.type_text('1. Git')
        self.keys('Return')
        self.wait_menu('MENU 3 1. Git:', 1)

        self.keys('Left')
        self.wait_menu('MENU 2 Prompts:', 2)
        self.type_text('1. Git')
        self.keys('Return')
        self.wait_menu('MENU 3 1. Git:', 2)
        self.type_text('2. Commit Changes')
        self.keys('Return')
        self.wait_menu('MENU 4 Prompt action:', 1)
        self.keys('Return')
        output, _ = self.app.communicate(timeout=8)
        self.assertIn('Please inspect the current `git status` and `git diff`', output)

    def test_escape_cancels_without_output(self):
        self.keys('Escape')
        output, _ = self.app.communicate(timeout=5)
        self.assertEqual(output, '')

    def test_runtime_input_escape_cancels_before_prompt_generation(self):
        store = self.root / 'config' / 'prompt-picker'
        store.mkdir(parents=True, exist_ok=True)
        encode = lambda value: base64.b64encode(value.encode()).decode()
        record = self.custom_prompt_record(
            'runtime-input', 'Root Switch Test', 'Runtime Prompt',
            'Apply {{USER_INPUT}}.') + '\tYes\t' + encode('Task details') + '\t' + encode('{{USER_INPUT}}')
        (store / 'custom-prompts.tsv').write_text(record + '\n', encoding='utf-8')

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

    def test_git_prompt_is_nested_under_prompts_and_generates(self):
        self.keys('Left', 'Down', 'Up', 'Right')
        self.wait_menu('MENU 1 Select File or Action:', 1)
        self.type_text('1. Prompts')
        self.keys('Return')
        self.wait_menu('MENU 2 Prompts:', 1)
        self.type_text('1. Git')
        self.keys('Return')
        self.wait_menu('MENU 3 1. Git:', 1)
        self.type_text('2. Commit Changes')
        self.keys('Return')
        self.wait_menu('MENU 4 Prompt action:', 1)
        self.keys('Return')
        output, _ = self.app.communicate(timeout=8)
        self.assertIn('Please inspect the current `git status` and `git diff`', output)

    def test_multi_file_done_is_keyboard_reachable_and_activatable(self):
        self.keys('Left', 'Down', 'Up', 'Right')
        self.wait_menu('MENU 1 Select File or Action:', 1)
        self.type_text('1. Prompts')
        self.keys('Return')
        self.wait_menu('MENU 2 Prompts:', 1)
        self.type_text('7. Markdown')
        self.keys('Return')
        self.wait_menu('MENU 3 Markdown:', 1)
        self.type_text('Fix')
        self.keys('Return')
        self.wait_menu('MENU 4 Select target file or Done:', 1)

        # Select the last visible row, then use the physical Right Arrow to
        # reveal/focus Done. Right alone must not commit the group.
        self.keys('Down', 'Return', 'Right')
        self.assertIsNone(self.app.poll(), 'Right must not commit the group')
        self.keys('Return')
        self.wait_menu('MENU 5 Prompt action:', 1)
        self.assertIsNone(self.app.poll(), 'group confirmation must not generate the prompt')

        # Back restores the selected row and puts keyboard focus on the list.
        self.keys('Left')
        self.wait_menu('MENU 4 Select target file or Done:', 2)
        self.keys('ctrl+Return')
        self.wait_menu('MENU 5 Prompt action:', 2)
        self.keys('Return')
        output, _ = self.app.communicate(timeout=8)
        self.assertIn('alpha.py', output)
        self.assertNotIn('alpha.md', output)

    def test_root_inventory_multi_select_done_is_keyboard_reachable(self):
        self.keys('Left', 'Down', 'Up', 'Right')
        self.wait_menu('MENU 1 Select File or Action:', 1)

        # The Prompts action row precedes inventory rows. Toggle two files, then
        # highlight the last selected file so Right reveals and focuses Done.
        self.keys('Down', 'Return', 'Down', 'Return', 'Right')
        self.assertIsNone(self.app.poll(), 'Right must not commit the root group')
        self.keys('Return')
        self.wait_menu('MENU 2 Prompt action:', 1)
        self.keys('Return')
        output, _ = self.app.communicate(timeout=8)
        self.assertIn('alpha.md', output)
        self.assertIn('alpha.py', output)
        self.assertNotIn('Action for target:', self.log_path.read_text())

    def test_root_inventory_single_file_done_finishes_without_another_menu(self):
        self.keys('Left', 'Down', 'Up', 'Right')
        self.wait_menu('MENU 1 Select File or Action:', 1)
        self.keys('Down', 'Return', 'Right')
        self.assertIsNone(self.app.poll(), 'Right must reveal Done without committing')
        self.keys('Return')
        self.wait_menu('MENU 2 Prompt action:', 1)
        self.keys('Return')
        output, _ = self.app.communicate(timeout=8)
        self.assertIn('alpha.md', output)
        log = self.log_path.read_text()
        self.assertNotIn('Action for target:', log)
        self.assertNotIn('MENU 3', log)

    def test_window_manager_close_cancels_without_output(self):
        if not shutil.which('wmctrl'):
            self.skipTest('wmctrl is unavailable')
        subprocess.run(['wmctrl', '-ic', hex(int(self.win))], check=True)
        output, _ = self.app.communicate(timeout=5)
        self.assertEqual(output, '')

    def test_delete_button_confirms_named_prompt_and_cancel_preserves_it(self):
        store = self.root / 'config' / 'prompt-picker'
        store.mkdir(parents=True)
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

        self.type_text('alpha')
        self.keys('Return')
        self.wait_menu('MENU 1 Select File or Action:', 1)
        self.type_text('1. Prompts')
        self.keys('Return')
        self.wait_menu('MENU 2 Prompts:', 1)
        self.type_text('GUI Delete Category')
        self.keys('Return')
        self.wait_menu('MENU 3 GUI Delete Category:', 1)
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
        self.wait_menu('MENU 3 GUI Delete Category:', 2)
        self.assertEqual(database.read_text(), second + '\n')
        self.assertIn("MENU 3 GUI Delete Category: ['1. GUI Sibling Prompt']",
                      self.log_path.read_text())
        self.keys('Escape')
        output, _ = self.app.communicate(timeout=5)
        self.assertEqual(output, '')

    def test_category_edit_and_delete_controls_cancel_without_changing_records(self):
        store = self.root / 'config' / 'prompt-picker'
        store.mkdir(parents=True)
        database = store / 'custom-prompts.tsv'
        original = self.custom_prompt_record(
            'gui-category-prompt', 'GUI Category', 'Category Prompt', 'category body')
        database.write_text(original + '\n')

        self.type_text('alpha')
        self.keys('Return')
        self.wait_menu('MENU 1 Select File or Action:', 1)
        self.type_text('1. Prompts')
        self.keys('Return')
        self.wait_menu('MENU 2 Prompts:', 1)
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
        self.wait_menu('MENU 3 GUI Category:', 1)
        self.keys('Escape')
        self.keys('Escape')
        output, _ = self.app.communicate(timeout=5)
        self.assertEqual(output, '')

    def test_category_add_prompt_opens_scoped_editor_and_cancel_preserves_storage(self):
        store = self.root / 'config' / 'prompt-picker'
        store.mkdir(parents=True)
        database = store / 'custom-prompts.tsv'
        original = self.custom_prompt_record(
            'gui-create-seed', 'GUI Create Category', 'Existing Prompt', 'existing body')
        database.write_text(original + '\n')

        self.type_text('alpha')
        self.keys('Return')
        self.wait_menu('MENU 1 Select File or Action:', 1)
        self.type_text('1. Prompts')
        self.keys('Return')
        self.wait_menu('MENU 2 Prompts:', 1)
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

    def test_category_add_prompt_saves_new_blank_definition_at_selected_category_order(self):
        store = self.root / 'config' / 'prompt-picker'
        store.mkdir(parents=True)
        database = store / 'custom-prompts.tsv'
        seed = self.custom_prompt_record(
            'gui-create-seed', 'GUI Create Category', 'Existing Prompt', 'existing body')
        database.write_text(seed + '\n')

        self.type_text('alpha')
        self.keys('Return')
        self.wait_menu('MENU 1 Select File or Action:', 1)
        self.type_text('1. Prompts')
        self.keys('Return')
        self.wait_menu('MENU 2 Prompts:', 1)
        self.type_text('GUI Create Category')
        self.click_prompt_action('Add Prompt')
        dialog = self.wait_dialog('Add Prompt: GUI Create Category')
        self.type_text('GUI Created Prompt')
        self.xdo('mousemove', '--window', dialog, '420', '650')
        self.xdo('click', '1')
        self.type_text('Review selected category.')
        self.keys('ctrl+Return')
        self.wait_menu('MENU 2 Prompts:', 2)

        records = [row.split('\t') for row in database.read_text().splitlines()]
        created = next(row for row in records
                       if base64.b64decode(row[2]).decode() == 'GUI Created Prompt')
        self.assertEqual(base64.b64decode(created[1]).decode(), 'GUI Create Category')
        self.assertEqual(base64.b64decode(created[7]).decode(),
                         'Review selected category.')
        self.assertEqual((created[3], created[4], created[5], created[6], created[8]),
                         ('No', '-', 'No', '-', 'No'))
        self.assertEqual(created[11:14], ['top', 'top', 'top'])
        ordering = [row.split('\t') for row in
                    (store / 'prompt-order.tsv').read_text().splitlines()]
        category_order = [row[2] for row in ordering
                          if base64.b64decode(row[0]).decode() == 'GUI Create Category']
        self.assertEqual(category_order, ['gui-create-seed', created[0]])

    def test_add_category_creates_empty_category_at_selected_position(self):
        store = self.root / 'config' / 'prompt-picker'

        self.type_text('alpha')
        self.keys('Return')
        self.wait_menu('MENU 1 Select File or Action:', 1)
        self.type_text('1. Prompts')
        self.keys('Return')
        self.wait_menu('MENU 2 Prompts:', 1)
        self.type_text('Add Category')
        self.keys('Return')
        self.wait_dialog('Add Category')
        self.type_text('GUI New Category')
        self.keys('Tab', 'End', 'Tab', 'ctrl+a')
        self.type_text('1')
        self.keys('Tab', 'Tab', 'Return')
        self.wait_menu('MENU 2 Prompts:', 2)

        saved_categories = [base64.b64decode(row).decode() for row in
                            (store / 'category-order.tsv').read_text().splitlines()]
        self.assertEqual(saved_categories[0], 'GUI New Category')
        self.assertFalse((store / 'custom-prompts.tsv').exists())
        latest_menu = self.log_path.read_text().split('MENU 2 Prompts:')[-1]
        self.assertIn('GUI New Category', latest_menu)

    def test_prompt_controls_survive_root_switches_and_use_current_prompt_ids(self):
        store = self.root / 'config' / 'prompt-picker'
        store.mkdir(parents=True)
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

        # Open cfd-toolkit first, exercise both controls, then switch to
        # prompt-picker and repeat the operations after the menu has been rebuilt.
        self.open_project_prompt_category('cfd-toolkit')
        self.type_text('Edit CFD')
        self.click_prompt_action('Edit')
        self.wait_dialog('Edit Prompt: Edit CFD')
        self.keys('Escape')

        self.keys('ctrl+a')
        self.type_text('Delete CFD')
        count = self.menu_count('MENU 3 Root Switch Test:')
        self.click_prompt_action('Delete')
        self.wait_dialog()
        self.keys('Tab', 'Return')
        self.wait_menu('MENU 3 Root Switch Test:', count + 1)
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
        count = self.menu_count('MENU 3 Root Switch Test:')
        self.click_prompt_action('Delete')
        self.wait_dialog()
        self.keys('Tab', 'Return')
        self.wait_menu('MENU 3 Root Switch Test:', count + 1)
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
        self.assertEqual(database.read_text().splitlines(), [records[1], records[3]])

    def test_prompt_controls_work_when_dev_toolbox_is_opened_first(self):
        store = self.root / 'config' / 'prompt-picker'
        store.mkdir(parents=True)
        edit_dev = self.custom_prompt_record(
            'edit-dev-first', 'Root Switch Test', 'Edit Dev First', 'dev body')
        delete_cfd = self.custom_prompt_record(
            'delete-cfd-second', 'Root Switch Test', 'Delete CFD Second', 'cfd body')
        database = store / 'custom-prompts.tsv'
        database.write_text(edit_dev + '\n' + delete_cfd + '\n')

        self.open_project_prompt_category('prompt-picker')
        self.type_text('Edit Dev First')
        self.click_prompt_action('Edit')
        self.wait_dialog('Edit Prompt: Edit Dev First')
        self.keys('Escape')

        self.back_to_project_picker()
        self.open_project_prompt_category('cfd-toolkit')
        self.type_text('Delete CFD Second')
        count = self.menu_count('MENU 3 Root Switch Test:')
        self.click_prompt_action('Delete')
        self.wait_dialog()
        self.keys('Tab', 'Return')
        self.wait_menu('MENU 3 Root Switch Test:', count + 1)
        self.assertEqual(database.read_text(), edit_dev + '\n')


if __name__ == '__main__':
    unittest.main()
