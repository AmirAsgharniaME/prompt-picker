import base64
import ast
import fcntl
import importlib.util
import json
import io
import os
from pathlib import Path
import re
import shutil
import socket
import subprocess
import tempfile
import threading
import time
from types import SimpleNamespace
import unittest
from unittest.mock import MagicMock, Mock, call, patch

import prompt_assembly
import prompt_groups

path = Path(__file__).resolve().parents[1] / 'picker_ui.py'
spec = importlib.util.spec_from_file_location('picker_ui', path)
picker = importlib.util.module_from_spec(spec)
spec.loader.exec_module(picker)


def request(*items):
    return {'arguments': ['-dmenu'], 'items': list(items)}


def catalog_prompt_rows(text):
    catalog = prompt_groups.Catalog(text)
    return [row.split('\t') for row in catalog.rows if row and not row.startswith('#')]


def catalog_categories(text):
    catalog = prompt_groups.Catalog(text)
    categories = [base64.b64decode(row.split('\t')[1]).decode()
                  for row in catalog.rows if row.startswith('#CATEGORY\t')]
    for row in catalog_prompt_rows(text):
        category = base64.b64decode(row[1]).decode()
        if category not in categories:
            categories.append(category)
    return categories


class MenuCallbackRecoveryTests(unittest.TestCase):
    def test_category_and_prompt_callback_failures_are_reported_and_recovered(self):
        for item in ('category', 'prompt'):
            with self.subTest(item=item):
                callback = Mock(side_effect=RuntimeError(item + ' failed'))
                recover = Mock()
                with patch('sys.stderr', new_callable=io.StringIO) as diagnostics:
                    result = picker.run_menu_callback(callback, recover, item)
                self.assertFalse(result)
                callback.assert_called_once_with(item)
                recover.assert_called_once_with()
                self.assertIn('RuntimeError: ' + item + ' failed', diagnostics.getvalue())

    def test_successful_callback_keeps_its_result(self):
        recover = Mock()
        self.assertEqual(picker.run_menu_callback(lambda: 'selected', recover), 'selected')
        recover.assert_not_called()


class MouseHandlerTests(unittest.TestCase):
    @staticmethod
    def handler(name):
        tree = ast.parse(path.read_text())
        window = next(node for node in ast.walk(tree)
                      if isinstance(node, ast.ClassDef) and node.name == 'PickerWindow')
        method = next(node for node in window.body
                      if isinstance(node, ast.FunctionDef) and node.name == name)
        module = ast.fix_missing_locations(ast.Module(body=[method], type_ignores=[]))
        namespace = {}
        exec(compile(module, str(path), 'exec'), namespace)
        return namespace[name]

    def test_double_click_activates_clicked_single_choice(self):
        window = Mock()
        window.multi = False
        window.model.get_iter.return_value = 'row'
        self.handler('row_activated')(window, window.view, 'clicked', None)
        window.view.set_cursor.assert_called_once_with('clicked')
        window.accept.assert_called_once_with()

    def test_duplicate_action_uses_captured_stable_identity(self):
        window = Mock()
        identity = ('custom', 'stable-id')
        window.prompt_edit_records = {identity: {'kind': 'custom', 'id': 'stable-id'}}
        self.handler('show_prompt_action')(window, 'Duplicate', identity)
        window.reply_prompt_menu_action.assert_called_once_with(
            '\x1cDUPLICATE\x1ccustom\tstable-id')

    def test_activated_multi_row_toggles_selection(self):
        window = Mock()
        window.multi = True
        window.multi_start = 0
        window.model = MagicMock()
        window.model.get_iter.return_value = 'row'
        window.model.__getitem__ = Mock(return_value=['item', 1])
        self.handler('row_activated')(window, window.view, 'clicked', None)
        window.toggle_current.assert_called_once_with()

    def test_mouse_click_toggles_candidate_row(self):
        handler = self.handler('prompt_action_button_press')
        handler.__globals__.update(
            Gdk=SimpleNamespace(EventType=SimpleNamespace(_2BUTTON_PRESS='double')),
            multi_mouse_action=picker.multi_mouse_action)
        window = Mock()
        window.multi = True
        window.hierarchy = None
        window.multi_start = 0
        window.model = MagicMock()
        window.model.get_iter.return_value = 'row'
        window.model.__getitem__.return_value = ['candidate', 0]
        window.view.get_path_at_pos.return_value = ('path', window.prompt_column, 0, 0)
        window.request = {'arguments': []}
        event = SimpleNamespace(button=1, x=20, y=20, type='press')
        self.assertTrue(handler(window, window.view, event))
        window.view.set_cursor.assert_called_once_with('path')
        window.toggle_current.assert_called_once_with()

    def test_single_choice_click_selects_then_activates_selected_row(self):
        handler = self.handler('prompt_action_button_press')
        handler.__globals__['Gdk'] = SimpleNamespace(
            EventType=SimpleNamespace(_2BUTTON_PRESS='double'))
        window = Mock()
        window.multi = False
        window.prompt_action_at.return_value = None
        window.view.get_path_at_pos.return_value = ('clicked', 'column', 0, 0)
        model = Mock()
        model.get_path.return_value = 'other'
        window.view.get_selection.return_value.get_selected.return_value = (model, 'row')
        event = SimpleNamespace(button=1, x=20, y=20, type='press')
        self.assertTrue(handler(window, window.view, event))
        window.view.set_cursor.assert_called_with('clicked')
        window.guarded_row_activated.assert_not_called()
        model.get_path.return_value = 'clicked'
        self.assertTrue(handler(window, window.view, event))
        window.guarded_row_activated.assert_called_once_with(window.view, 'clicked', 'column')
        event.type = 'double'
        self.assertTrue(handler(window, window.view, event))
        window.guarded_row_activated.assert_called_once()

    def test_scroll_propagates_to_scrolled_window(self):
        self.assertFalse(self.handler('propagate_list_scroll')(Mock(), Mock(), Mock()))

    def test_enter_immediately_accepts_single_choice(self):
        handler = self.handler('key_pressed')
        keys = SimpleNamespace(CONTROL_MASK=1, MOD1_MASK=2)
        gdk = SimpleNamespace(ModifierType=keys, KEY_Return=13, KEY_KP_Enter=14,
                              KEY_Left=15, KEY_Right=16, KEY_Escape=17)
        handler.__globals__['Gdk'] = gdk
        window = Mock()
        window.hierarchy = None
        window.title = 'Categories:'
        window.multi = False
        window.entry.has_focus.return_value = True
        for key in (gdk.KEY_Return, gdk.KEY_KP_Enter):
            with self.subTest(key=key):
                window.accept.reset_mock()
                self.assertTrue(handler(window, window.entry,
                                        SimpleNamespace(state=0, keyval=key)))
                window.accept.assert_called_once_with()


class ToggleWidget:
    def __init__(self, active=False):
        self.active = active
        self.sensitive = True
        self.callbacks = []

    def get_active(self):
        return self.active

    def set_active(self, active):
        if self.active != active:
            self.active = active
            for callback in self.callbacks:
                callback(self)

    def set_sensitive(self, sensitive):
        self.sensitive = sensitive

    def connect(self, signal, callback):
        if signal == 'toggled':
            self.callbacks.append(callback)


class PerTargetControlTests(unittest.TestCase):
    def test_optional_control_follows_and_clears_with_parent(self):
        for _label in ('Target', 'Reference', 'User Input', 'Git Diff', 'Git Status'):
            parent, optional = ToggleWidget(), ToggleWidget(True)
            picker.connect_optional_control(parent, optional)
            self.assertFalse(optional.sensitive)
            self.assertFalse(optional.active)
            parent.set_active(True)
            self.assertTrue(optional.sensitive)
            optional.set_active(True)
            parent.set_active(False)
            self.assertFalse(optional.sensitive)
            self.assertFalse(optional.active)

    def test_add_and_edit_feature_toggles_enable_target_and_mapping(self):
        for feature_name in ('User Input', 'Reference'):
            for editing in (False, True):
                with self.subTest(feature=feature_name, editing=editing):
                    target = ToggleWidget(editing)
                    feature = ToggleWidget(editing)
                    per_target = ToggleWidget(editing)
                    mapping = ToggleWidget()
                    picker.connect_per_target_controls(feature, target, per_target, mapping)
                    self.assertEqual(per_target.sensitive, editing)
                    self.assertEqual(mapping.sensitive, editing)
                    if not editing:
                        feature.set_active(True)
                        self.assertTrue(per_target.sensitive)
                        self.assertFalse(mapping.sensitive)
                        per_target.set_active(True)
                    self.assertTrue(target.get_active())
                    self.assertTrue(mapping.sensitive)
                    feature.set_active(False)
                    self.assertFalse(per_target.sensitive)
                    self.assertFalse(mapping.sensitive)
                    feature.set_active(True)
                    self.assertTrue(mapping.sensitive)
                    per_target.set_active(False)
                    self.assertFalse(mapping.sensitive)
                    per_target.set_active(True)
                    target.set_active(False)
                    self.assertFalse(per_target.get_active())
                    self.assertFalse(mapping.sensitive)
                    self.assertTrue(per_target.sensitive)

    def test_disabling_target_clears_both_mappings(self):
        target = ToggleWidget()
        input_feature, reference_feature = ToggleWidget(True), ToggleWidget(True)
        input_mapping, reference_mapping = ToggleWidget(), ToggleWidget()
        input_row, reference_row = ToggleWidget(), ToggleWidget()
        picker.connect_per_target_controls(input_feature, target, input_mapping, input_row)
        picker.connect_per_target_controls(reference_feature, target, reference_mapping, reference_row)
        input_mapping.set_active(True)
        reference_mapping.set_active(True)
        target.set_active(False)
        self.assertFalse(input_mapping.get_active())
        self.assertFalse(reference_mapping.get_active())
        self.assertFalse(input_row.sensitive)
        self.assertFalse(reference_row.sensitive)


def stable_answer(request_data, answer):
    """Have socket fixtures return the stable identity selected in the GTK row."""
    identities = picker.choice_ids(request_data)
    if identities is None or answer is None:
        return answer
    selected = str(answer).splitlines()
    if all(value in identities for value in selected):
        return answer
    multi = '-multi-select' in request_data.get('arguments', [])
    result = []
    used_rows = set()
    for value in selected:
        matches = [index for index, item in enumerate(request_data['items'])
                   if item == value and index not in used_rows]
        if not matches:
            return answer
        row = matches[0]
        used_rows.add(row)
        result.append(identities[row])
        if not multi:
            break
    return '\n'.join(result) if multi else (result[0] if result else answer)


class PromptTokenInsertionTests(unittest.TestCase):
    def test_optional_toolbar_names_match_canonical_tokens(self):
        self.assertEqual(list(picker.OPTIONAL_TOKEN_SPECS.values()),
                         [('{{TARGET_FILES_OPTIONAL}}', 'target'),
                          ('{{REFERENCE_ITEMS_OPTIONAL}}', 'reference'),
                          ('{{USER_INPUT_OPTIONAL}}', 'input'),
                          ('{{GIT_DIFF_OPTIONAL}}', 'git_diff'),
                          ('{{GIT_STATUS_OPTIONAL}}', 'git_status')])

    def test_component_buttons_insert_optional_tokens_only_when_optional(self):
        for token, (optional, _key) in picker.OPTIONAL_TOKEN_SPECS.items():
            with self.subTest(token=token):
                self.assertEqual(picker.prompt_token_value(token), token)
                self.assertEqual(picker.prompt_token_value(token, optional=True),
                                 optional)
        self.assertEqual(picker.prompt_token_value('{{PER_TARGET_INPUT_MAPPING}}', optional=True),
                         '{{PER_TARGET_INPUT_MAPPING}}')
    def test_prompt_editor_packs_section_controls_in_workflow_order(self):
        source = path.read_text()
        for fragments in (
                ("('reference', 'reference_format', references_check)",
                 "option_groups['reference'], Gtk, 0, 'Reference Source:'",
                 "'reference', 'Reference Label:'",
                 "option_groups['reference'].pack_start(per_target_reference",
                 "option_groups['reference'].pack_start(reference_mapping_row"),
                ("('input', 'input_format', input_required)",
                 "option_groups['input'].pack_start(input_label_row",
                 "option_groups['input'].pack_start(input_mode_row",
                 "option_groups['input'], Gtk, 0, 'User Input Source:'",
                 "option_groups['input'].pack_start(input_placeholder_row",
                 "option_groups['input'].pack_start(per_target_input",
                 "option_groups['input'].pack_start(mapping_row"),
                ("('target', 'target_format', targets_check)",
                 "option_groups['target'], Gtk, 0, 'Target Source:'",
                 "'target', 'Target Label:'"),
                ("('git_diff', 'git_diff_format', git_diff_check)",),
                ("('git_status', 'git_status_format', git_status_check)",)):
            positions = [source.index(fragment) for fragment in fragments]
            self.assertEqual(positions, sorted(positions))
        self.assertIn('mapping_row.set_margin_start(20)', source)
        self.assertIn('reference_mapping_row.set_margin_start(20)', source)

    class TextBuffer:
        def __init__(self, text, cursor):
            self.text = text
            self.cursor = cursor

        def insert_at_cursor(self, value):
            self.text = self.text[:self.cursor] + value + self.text[self.cursor:]
            self.cursor += len(value)

    def test_toolbar_defines_every_existing_insertable_token(self):
        self.assertEqual(
            tuple((label, token) for label, token, _accessible
                  in picker.PROMPT_TOKEN_SPECS),
            (('Target', '{{TARGET_ITEMS}}'), ('Ref', '{{REFERENCE_ITEMS}}'),
             ('Input', '{{USER_INPUT}}'),
             ('Input Map', '{{PER_TARGET_INPUT_MAPPING}}'),
             ('Ref Map', '{{PER_TARGET_REFERENCE_MAPPING}}'), ('Δ', '{{GIT_DIFF}}'),
             ('Status', '{{GIT_STATUS}}')))
        self.assertTrue(all(accessible for _label, _token, accessible
                            in picker.PROMPT_TOKEN_SPECS))
        self.assertTrue(all(' at cursor' in accessible
                            for _label, _token, accessible in picker.PROMPT_TOKEN_SPECS))

    def test_each_token_inserts_at_cursor_and_preserves_surrounding_text(self):
        for _label, token, _accessible in picker.PROMPT_TOKEN_SPECS:
            with self.subTest(token=token):
                body = self.TextBuffer('before after', len('before '))
                preview = self.TextBuffer('preview remains separate', 0)
                picker.insert_prompt_token(body, token)
                self.assertEqual(body.text, 'before ' + token + 'after')
                self.assertEqual(body.cursor, len('before ' + token))
                self.assertEqual(preview.text, 'preview remains separate')

    def test_mapping_buttons_track_each_checkbox_independently(self):
        class Button:
            def __init__(self):
                self.active = False
                self.classes = set()

            def set_sensitive(self, active):
                self.active = active

            def get_style_context(self):
                return self

            def add_class(self, name):
                self.classes.add(name)

            def remove_class(self, name):
                self.classes.discard(name)

        buttons = [Button(), Button()]
        for states in ((False, False), (True, False), (True, True), (False, True)):
            for button, state in zip(buttons, states):
                picker.update_mapping_token_button(button, state)
            self.assertEqual(tuple(button.active for button in buttons), states)
            self.assertEqual(tuple('suggested-action' in button.classes for button in buttons), states)

    def test_add_and_edit_dialog_use_short_captions_and_gate_input_label(self):
        source = path.read_text()
        for caption in ('Target', 'Reference', 'Git Diff', 'Git Status', 'User Input'):
            self.assertIn(f"Gtk.CheckButton(label='{caption}')", source)
        self.assertIn("label='Content format:'", source)
        self.assertIn('selector.set_sensitive(enabled.get_active())', source)
        self.assertIn(('fenced_code_block', 'Fenced code block'), picker.CONTENT_FORMAT_OPTIONS)
        self.assertNotIn('Also include Git Status', source)
        self.assertIn('input_label_entry.set_width_chars(36)', source)
        self.assertIn("Gtk.Label(label='User Input Label:', xalign=0)", source)
        self.assertIn("Gtk.Label(label=title, xalign=0)", source)
        self.assertIn("'Target Label:'", source)
        self.assertIn("'Reference Label:'", source)
        self.assertIn("'e.g. Target file...'", source)
        self.assertIn("'e.g. Reference file...'", source)
        self.assertIn("record.get('target_label', '')", source)
        self.assertIn("record.get('reference_label', '')", source)
        self.assertIn("'target_label': target_label_entry.get_text()", source)
        self.assertIn("'reference_label': reference_label_entry.get_text()", source)
        self.assertIn('target_label_entry, reference_label_entry)', source)
        self.assertIn("option_groups['input'].pack_start(input_label_row", source)
        self.assertIn('input_label_entry.set_sensitive(input_required.get_active())', source)
        self.assertIn('input_label_entry.set_sensitive(check.get_active())', source)
        self.assertIn("input_label_entry.set_text(saved_input_label)", source)
        self.assertIn('if saved_input_label == DEFAULT_INPUT_PROMPT_LABEL:', source)
        self.assertIn("input_label_entry.set_placeholder_text('e.g. Enter your destination...')",
                      source)
        self.assertIn("'input_prompt_label': ''", source)
        self.assertIn('input_label_value = input_label_entry.get_text()', source)
        self.assertNotIn("Gtk.CheckButton(label='Has Targets?')", source)
        self.assertNotIn("Gtk.CheckButton(label='Has References?')", source)

    def test_prompt_editor_uses_one_scroll_view_and_keeps_footer_controls_fixed(self):
        source = path.read_text()
        for key, widget in (
                ('target', 'targets_check'), ('reference', 'references_check'),
                ('input', 'input_required'), ('git_diff', 'git_diff_check'),
                ('git_status', 'git_status_check')):
            self.assertIn(f"('{key}', {widget})", source)
        self.assertIn("option_groups['target'], Gtk, 0, 'Target Source:'", source)
        self.assertIn("option_groups['reference'], Gtk, 0, 'Reference Source:'", source)
        self.assertIn('dialog_body.add(grid)', source)
        self.assertIn('grid.attach(settings_grid, 0, 1, 2, 1)', source)
        self.assertIn('grid.attach(body_panes, 0, 2, 2, 1)', source)
        self.assertIn('body_scroller.set_min_content_height(300)', source)
        self.assertIn('preview_scroller.set_min_content_height(300)', source)
        self.assertIn('dialog.get_action_area().pack_start(order_grid', source)
        self.assertNotIn('settings_scroller', source)
        self.assertNotIn("Gtk.CheckButton(label='Requires custom text input at runtime?')",
                         source)


    def test_target_and_reference_source_rows_are_attached_and_visibility_synced(self):
        class Widget:
            def __init__(self, **_kwargs):
                self.visible = False
                self.sensitive = True
                self.handlers = {}
                self.packed = []

            def pack_start(self, *args):
                self.packed.append(args)

            def set_active_id(self, value):
                self.active_id = value

            def append(self, value, label):
                pass

            def get_accessible(self):
                return self

            def set_name(self, value):
                self.accessible_name = value

            def set_sensitive(self, value):
                self.sensitive = value

            def show_all(self):
                self.visible = True

            def connect(self, signal, callback):
                self.handlers[signal] = callback

        class Check(Widget):
            def __init__(self, active):
                super().__init__()
                self.active = active

            def get_active(self):
                return self.active

        class Grid:
            def __init__(self):
                self.attachments = []

            def attach(self, *args):
                self.attachments.append(args)

        class Gtk:
            Box = Widget
            Label = Widget
            ComboBoxText = Widget

            class Orientation:
                HORIZONTAL = 'horizontal'

        grid = Grid()
        target_check = Check(True)
        target_combo = picker.attach_item_source(
            grid, Gtk, 0, 'Target Source:', target_check, 'git_changed')
        reference_check = Check(False)
        reference_combo = picker.attach_item_source(
            grid, Gtk, 1, 'Reference Source:', reference_check, 'markdown')

        self.assertEqual([attachment[1:] for attachment in grid.attachments],
                         [(0, 5, 1, 1), (1, 5, 1, 1)])
        target_row, reference_row = [attachment[0] for attachment in grid.attachments]
        self.assertTrue(target_row.visible and target_row.sensitive)
        self.assertTrue(reference_row.visible)
        self.assertFalse(reference_row.sensitive)
        self.assertEqual(target_combo.active_id, 'git_changed')
        self.assertEqual(reference_combo.active_id, 'markdown')
        self.assertEqual(target_combo.accessible_name, 'Target Source:')
        self.assertEqual(reference_combo.accessible_name, 'Reference Source:')
        reference_check.active = True
        reference_check.handlers['toggled'](reference_check)
        self.assertTrue(reference_row.sensitive)
        reference_check.active = False
        reference_check.handlers['toggled'](reference_check)
        self.assertFalse(reference_row.sensitive)


class RepositorySyncUiTests(unittest.TestCase):
    def test_sync_button_is_in_main_action_bar_and_starts_sensitive(self):
        source = path.read_text()
        self.assertIn("Gtk.Button(label='Sync to Repo')", source)
        self.assertIn('self.sync_button.connect(\'clicked\', self.sync_to_repo)', source)
        self.assertIn('self.sync_button, cancel):', source)
        self.assertNotIn("Gtk.Button(label='Toggle entity')", source)
        # GTK buttons are sensitive by default; the handler only disables it
        # while the export subprocess is running and restores it afterward.
        self.assertIn('self.sync_button.set_sensitive(False)', source)
        self.assertIn('self.sync_button.set_sensitive(True)', source)

    def test_sync_confirmation_accepts_only_confirm_response(self):
        self.assertTrue(picker.sync_confirmation_accepted('sync', 'sync'))
        self.assertFalse(picker.sync_confirmation_accepted('cancel', 'sync'))
        self.assertFalse(picker.sync_confirmation_accepted('delete', 'sync'))

    def test_sync_confirmation_text_and_cancel_default_are_wired(self):
        source = path.read_text()
        self.assertIn(
            'Sync entire catalog (all categories) to repository default-prompts.tsv?', source)
        self.assertIn("dialog.add_button('Cancel', Gtk.ResponseType.CANCEL)", source)
        self.assertIn("dialog.add_button('Sync', Gtk.ResponseType.YES)", source)
        self.assertIn('dialog.set_default_response(Gtk.ResponseType.CANCEL)', source)

    def create_sync_files(self, directory, seed_bytes, live_bytes):
        root = Path(directory) / 'repo'
        root.mkdir()
        script = root / 'prompt_picker.sh'
        script.write_text('')
        seed = root / 'default-prompts.tsv'
        seed.write_bytes(seed_bytes)
        config_home = Path(directory) / 'config'
        catalog = config_home / 'prompt-picker' / 'custom-prompts.tsv'
        catalog.parent.mkdir(parents=True)
        catalog.write_bytes(live_bytes)
        return script, seed, catalog, {'XDG_CONFIG_HOME': str(config_home)}

    def test_different_catalog_confirms_exports_and_reports_success(self):
        with tempfile.TemporaryDirectory(prefix='picker-sync-different-') as directory:
            script, _seed, _catalog, environment = self.create_sync_files(
                directory, b'repository catalog', b'live catalog')
            confirm = Mock(return_value=True)
            export = Mock(return_value=(True, 'Successfully synced prompts to default-prompts.tsv'))
            notify = Mock()

            result = picker.run_sync_to_repo_action(
                script, confirm, export, notify, environment)

            self.assertEqual(result, 'synced')
            confirm.assert_called_once_with()
            export.assert_called_once_with()
            notify.assert_called_once_with(
                'Successfully synced prompts to default-prompts.tsv')

    def test_identical_catalog_skips_confirmation_and_export(self):
        identical = b'catalog bytes\tremain exact\n'
        with tempfile.TemporaryDirectory(prefix='picker-sync-identical-') as directory:
            script, seed, catalog, environment = self.create_sync_files(
                directory, identical, identical)
            before = seed.stat().st_mtime_ns
            confirm = Mock(return_value=True)
            export = Mock(return_value=(True, 'unexpected export'))
            notify = Mock()

            result = picker.run_sync_to_repo_action(
                script, confirm, export, notify, environment)

            self.assertEqual(result, 'already_in_sync')
            confirm.assert_not_called()
            export.assert_not_called()
            notify.assert_called_once_with('Already in sync with default-prompts.tsv')
            self.assertEqual(seed.read_bytes(), catalog.read_bytes())
            self.assertEqual(seed.stat().st_mtime_ns, before)

    def test_user_input_button_always_uses_the_canonical_marker(self):
        for _label, token, _accessible in picker.PROMPT_TOKEN_SPECS:
            with self.subTest(token=token):
                self.assertEqual(picker.prompt_token_value(token, '{{DETAILS}}'), token)

    def test_add_and_edit_share_the_dialog_with_token_toolbar(self):
        source = Path(__file__).resolve().parents[1].joinpath('picker_ui.py').read_text()
        self.assertIn('self.prompt_editor_dialog(record, create=True)', source)
        self.assertIn('self.prompt_editor_dialog(record, create=False)', source)
        self.assertIn('for short_label, token, accessible_label in PROMPT_TOKEN_SPECS:',
                      source)
        self.assertNotIn('preview_guidance', source)

    def test_token_toolbar_sensitivity_tracks_feature_controls(self):
        source = Path(__file__).resolve().parents[1].joinpath('picker_ui.py').read_text()
        self.assertIn('update_mapping_token_button(token_buttons[token], enabled)', source)
        self.assertIn("feature_check.connect('toggled', refresh_token_button_sensitivity)",
                      source)
        self.assertNotIn('token_toolbar.attach(button, 1,', source)
        for control in ('input_required', 'targets_check', 'references_check',
                        'git_diff_check', 'git_status_check'):
            self.assertIn(control, source)

class PromptDeletePayloadTests(unittest.TestCase):
    def test_confirmation_names_prompt_and_cancel_has_no_delete_payload(self):
        record = {'kind': 'custom', 'id': 'custom-1', 'name': 'Named Custom Prompt'}
        message, button = picker.prompt_delete_confirmation(record)
        self.assertIn('Named Custom Prompt', message)
        self.assertEqual(button, 'Delete')
        self.assertIsNone(picker.delete_prompt_action_payload(
            record, 'cancel', 'yes'))
        self.assertEqual(picker.delete_prompt_action_payload(
            record, 'yes', 'yes'), '\x1cDELETE\x1ccustom\tcustom-1')

    def test_unified_prompt_confirmation_explains_permanent_deletion(self):
        record = {'kind': 'custom', 'id': 'agents.update', 'name': 'Edited AGENTS'}
        message, button = picker.prompt_delete_confirmation(record)
        self.assertIn('Edited AGENTS', message)
        self.assertIn('permanently', message)
        self.assertNotIn('built-in', message)
        self.assertEqual(button, 'Delete')


class GitDiffUITests(unittest.TestCase):
    def test_v5_edit_records_round_trip_git_diff_flags(self):
        fields = [
            '0', 'custom', 'stable-id', 'Review', 'Prompt Name',
            'No', '-', 'No', '-', 'Review {{GIT_DIFF}}', 'No',
            'Review', 'Prompt Name', 'No', '-', 'No', '-', 'Review {{GIT_DIFF}}', '1',
            'No', 'Enter your input:', '{{USER_INPUT}}',
            'No', 'Enter your input:', '{{USER_INPUT}}',
            'bottom', 'bottom', 'bottom', 'bottom', 'bottom', 'bottom',
            'Yes', 'No',
        ]
        payload = base64.b64encode(('\0'.join(fields) + '\0').encode()).decode()

        record, = picker.decode_prompt_edit_records('v5:' + payload)

        self.assertEqual(record['git_diff'], 'Yes')
        self.assertEqual(record['default_git_diff'], 'No')
        self.assertEqual(record['git_status'], 'No')
        self.assertNotIn('git_status_placement', record)

    def test_v6_edit_records_round_trip_git_status_fields(self):
        fields = [
            '0', 'custom', 'stable-id', 'Review', 'Prompt Name',
            'No', '-', 'No', '-', 'Review {{GIT_STATUS}}', 'No',
            'Review', 'Prompt Name', 'No', '-', 'No', '-', 'Review {{GIT_STATUS}}', '1',
            'No', 'Enter your input:', '{{USER_INPUT}}',
            'No', 'Enter your input:', '{{USER_INPUT}}',
            'bottom', 'bottom', 'bottom', 'bottom', 'bottom', 'bottom',
            'Yes', 'No', 'Yes', 'Yes', 'top', 'bottom',
        ]
        payload = base64.b64encode(('\0'.join(fields) + '\0').encode()).decode()

        record, = picker.decode_prompt_edit_records('v6:' + payload)

        self.assertEqual(record['git_diff'], 'Yes')
        self.assertEqual(record['git_status'], 'Yes')
        self.assertEqual(record['default_git_status'], 'Yes')
        self.assertNotIn('git_status_placement', record)
        self.assertNotIn('default_git_status_placement', record)

    def test_legacy_edit_record_defaults_git_diff_off(self):
        fields = [
            '0', 'custom', 'stable-id', 'Review', 'Prompt Name',
            'No', '-', 'No', '-', 'Review', 'No',
            'Review', 'Prompt Name', 'No', '-', 'No', '-', 'Review', '1',
            'No', 'Enter your input:', '{{USER_INPUT}}',
            'No', 'Enter your input:', '{{USER_INPUT}}',
            'bottom', 'bottom', 'bottom', 'bottom', 'bottom', 'bottom',
        ]
        payload = base64.b64encode(('\0'.join(fields) + '\0').encode()).decode()

        record, = picker.decode_prompt_edit_records('v4:' + payload)

        self.assertEqual(record['git_diff'], 'No')
        self.assertEqual(record['default_git_diff'], 'No')

    def test_git_diff_confirmation_request_carries_clear_message_and_title(self):
        message = ('All changes are already committed and there is no current git diff. '
                   'Include the git diff of the last commit instead?')
        self.assertEqual(picker.confirmation_request([
            '-dmenu', '-p', 'No current git diff:', '-confirm-message', message,
        ]), ('No current git diff:', message))
        self.assertIsNone(picker.confirmation_request(['-dmenu', '-p', 'Ordinary menu:']))

    def test_worker_error_request_carries_clear_message_and_title(self):
        message = 'The selected category no longer exists.'
        self.assertEqual(picker.error_message_request([
            '-dmenu', '-p', 'Prompt Not Saved:', '-error-message', message,
        ]), ('Prompt Not Saved:', message))
        self.assertIsNone(picker.error_message_request(['-dmenu', '-p', 'Ordinary menu:']))

    def test_prompt_creation_payload_persists_git_diff_toggle(self):
        payload = picker.prompt_creation_action_payload([
            'Review', 'Git Aware', 'No', '-', 'No', '-', 'Review {{GIT_DIFF}}',
            'Last', 1, 'No', 'Enter your input:', '{{USER_INPUT}}',
            'top', 'top', 'top', 'Yes',
        ])

        fields = payload.split('\x1cCREATE_PROMPT\x1c', 1)[1].split('\t')
        self.assertEqual(fields[-5:], ['Yes', 'No', 'bottom', 'tree', 'bottom'])

    def test_prompt_creation_payload_persists_git_status_and_placement(self):
        payload = picker.prompt_creation_action_payload([
            'Review', 'Git Aware', 'No', '-', 'No', '-', 'Review {{GIT_STATUS}}',
            'Last', 1, 'No', 'Enter your input:', '{{USER_INPUT}}',
            'top', 'top', 'top', 'Yes', 'Yes', 'top',
        ])

        fields = payload.split('\x1cCREATE_PROMPT\x1c', 1)[1].split('\t')
        self.assertEqual(fields[-5:], ['Yes', 'Yes', 'top', 'tree', 'bottom'])

    def test_prompt_creation_payload_persists_git_branches_item_source(self):
        payload = picker.prompt_creation_action_payload([
            'Review', 'Branch Prompt', 'Yes', '-', 'No', '-', 'Review {{TARGET_ITEMS}}',
            'Last', 1, 'No', 'Enter your input:', '{{USER_INPUT}}',
            'top', 'top', 'top', 'No', 'No', 'bottom', 'git_branches',
        ])

        fields = payload.split('\x1cCREATE_PROMPT\x1c', 1)[1].split('\t')
        self.assertEqual(fields[-2:], ['git_branches', 'bottom'])

    def test_prompt_list_shows_name_regardless_of_git_diff_state(self):
        enabled = {'name': 'Git Review', 'git_diff': 'Yes'}
        disabled = {'name': 'Plain Review', 'git_diff': 'No'}

        self.assertEqual(picker.prompt_display_label(2, enabled), '2. Git Review')
        self.assertEqual(picker.prompt_display_label(3, disabled), '3. Plain Review')


class PromptAssemblyTests(unittest.TestCase):
    def test_candidate_content_formats_wrap_each_path_without_wrapping_descriptions(self):
        candidates = [{'item': {'prompt_reference': {
            'kind': 'file', 'path': 'src/my `file`.py'}}}]
        self.assertEqual(prompt_assembly.format_candidate_context(
            candidates, 'target', content_format='raw'), 'the file my `file`.py at path src/my `file`.py')
        self.assertEqual(prompt_assembly.format_candidate_context(
            candidates, 'target', content_format='double_quotes'),
            'the file "my `file`.py" at path "src/my `file`.py"')
        self.assertEqual(prompt_assembly.format_candidate_context(
            candidates, 'target', content_format='single_quotes'),
            "the file 'my `file`.py' at path 'src/my `file`.py'")
        self.assertEqual(prompt_assembly.format_candidate_context(
            candidates, 'target', content_format='backticks'),
            'the file ``my `file`.py`` at path ``src/my `file`.py``')

    def test_fenced_candidate_format_wraps_each_value_without_wrapping_prose(self):
        candidates = [{'item': {'prompt_reference': {
            'kind': 'file', 'path': 'src/a.py'}}},
                      {'item': {'prompt_reference': {
                          'kind': 'file', 'path': 'src/b.py'}}}]
        self.assertEqual(prompt_assembly.format_candidate_context(
            candidates, 'target', content_format='fenced_code_block'),
            'the file \n```\na.py\n```\n at path \n```\nsrc/a.py\n```\n and '
            'the file \n```\nb.py\n```\n at path \n```\nsrc/b.py\n```\n')

    def test_backtick_spans_choose_safe_delimiters_and_padding(self):
        for value, expected in (('foo `bar` baz', '``foo `bar` baz``'),
                                ('`edge`', '`` `edge` ``'),
                                ('a``b\\c', '```a``b\\c```'),
                                (' padded ', '`  padded  `')):
            with self.subTest(value=value):
                self.assertEqual(prompt_assembly._wrap_content(value, 'backticks'), expected)

    def test_fenced_reference_heading_keeps_prose_outside_fences(self):
        candidates = [{'kind': 'heading', 'path': 'guide.md',
                       'heading': 'A ``` section', 'parent_file': 'guide.md'}]
        output = prompt_assembly.format_candidate_context(
            candidates, 'reference', content_format='fenced_code_block')
        self.assertIn('\n````\nA ``` section\n````\n', output)
        self.assertIn('\n in \n```\nguide.md\n```\n at the root of the project', output)
        self.assertIn('Reference only', output)

    def test_fenced_target_remains_isolated_after_shell_strips_trailing_newline(self):
        target = prompt_assembly.format_candidate_context(
            [{'kind': 'file', 'path': 'a.py'}], 'target',
            content_format='fenced_code_block').rstrip('\n')
        result = prompt_assembly.assemble_prompt(
            'Before {{TARGET_ITEMS}} after', target_references=target,
            target_format='fenced_code_block')
        self.assertEqual(result, 'Before the file \n```\na.py\n```\n at the root of the project\n after')

    def test_quoted_candidate_paths_escape_backslashes_once(self):
        candidates = [{'item': {'prompt_reference': {
            'kind': 'file', 'path': 'src/a\\b.py'}}}]
        for content_format, quote in (('double_quotes', '"'), ('single_quotes', "'")):
            with self.subTest(content_format=content_format):
                self.assertEqual(prompt_assembly.format_candidate_context(
                    candidates, 'target', content_format=content_format),
                    'the file ' + quote + 'a\\\\b.py' + quote + ' at path ' + quote + 'src/a\\\\b.py' + quote)

    def test_all_five_section_formats_are_independent_in_assembly(self):
        target = prompt_assembly.format_candidate_context(
            [{'item': {'prompt_reference': {'kind': 'file', 'path': 'src/a.py'}}}],
            'target', content_format='double_quotes')
        reference = prompt_assembly.format_candidate_context(
            [{'item': {'prompt_reference': {'kind': 'file', 'path': 'docs/guide.md'}}}],
            'reference', content_format='single_quotes')
        result = prompt_assembly.assemble_prompt(
            '{{TARGET_ITEMS}}\n{{REFERENCE_ITEMS}}\n{{USER_INPUT}}\n{{GIT_DIFF}}\n{{GIT_STATUS}}',
            target_references=target, reference_items=reference,
            requires_user_input=True, user_input='one\ntwo',
            git_diff='diff --git a/a b/a\n+change',
            git_status='## main\n M a', input_format='backticks',
            git_diff_format='raw', git_status_format='fenced_code_block')
        self.assertIn('the file "a.py" at path "src/a.py"', result)
        self.assertIn("the file 'guide.md' at path 'docs/guide.md'", result)
        self.assertIn('`one\ntwo`', result)
        self.assertIn('## Git Diff\ndiff --git a/a b/a\n+change', result)
        self.assertIn('## Git Status\n```\n## main\n M a\n```', result)

    def test_fenced_content_chooses_a_longer_safe_fence(self):
        payload = 'before\n```\ninside\n````\nafter'
        wrapped = prompt_assembly._wrap_content(payload, 'fenced_code_block')
        self.assertTrue(wrapped.startswith('`````\nbefore\n'))
        self.assertTrue(wrapped.endswith('\nafter\n`````'))

    def test_nondefault_content_format_preview_matches_runtime_cli(self):
        body = 'Input {{USER_INPUT}}; diff {{GIT_DIFF}}; status {{GIT_STATUS}}.'
        context = {
            'requires_user_input': 'Yes', 'user_input': 'line one\nline two',
            'input_format': 'fenced_code_block', 'git_diff': 'Yes',
            'git_diff_value': 'diff --git a/a b/a\n+```quoted```',
            'git_diff_format': 'backticks', 'git_status': 'Yes',
            'git_status_value': '## main\n M a', 'git_status_format': 'single_quotes',
        }
        _guidance, preview = prompt_assembly.sample_assembly(body, context)
        fields = (body, '', '', 'No', 'No', 'Yes', 'Enter your input:',
                  '{{USER_INPUT}}', context['user_input'], 'top', 'top', 'top',
                  context['git_diff_value'], context['git_status_value'], 'bottom',
                  'bottom', 'default', 'default', 'fenced_code_block', 'backticks',
                  'single_quotes')
        helper = Path(__file__).resolve().parents[1] / 'prompt_assembly.py'
        process = subprocess.run(
            ['python3', str(helper), '--assemble'],
            input='\0'.join(fields).encode() + b'\0', capture_output=True, check=True)
        runtime = base64.b64decode(process.stdout).decode()
        self.assertEqual(preview, runtime)

    def test_preview_placeholders_demonstrate_independent_section_formats(self):
        body = ('{{TARGET_ITEMS}}|{{REFERENCE_ITEMS}}|{{USER_INPUT}}|'
                '{{GIT_DIFF}}|{{GIT_STATUS}}')
        context = {
            'targets': 'Yes', 'references': 'Yes', 'requires_user_input': 'Yes',
            'git_diff': 'Yes', 'git_status': 'Yes',
            'target_label': '', 'reference_label': '',
            'input_prompt_label': 'Describe the task:',
            'target_format': 'double_quotes',
            'reference_format': 'single_quotes',
            'input_format': 'backticks',
            'git_diff_format': 'fenced_code_block',
            'git_status_format': 'raw',
        }
        _guidance, preview = prompt_assembly.sample_assembly(body, context)
        self.assertEqual(preview, (
            '"{{TARGET_ITEMS}}"|\'{{REFERENCE_ITEMS}}\'|`{{USER_INPUT}}`|\n'
            '```\n{{GIT_DIFF}}\n```\n|{{GIT_STATUS}}'))

    def test_preview_placeholder_wrappers_update_immediately_for_each_format(self):
        sections = (
            ('{{TARGET_ITEMS}}', 'targets', 'target_format', 'target_placement'),
            ('{{REFERENCE_ITEMS}}', 'references', 'reference_format', 'reference_placement'),
            ('{{USER_INPUT}}', 'requires_user_input', 'input_format', 'input_placement'),
            ('{{GIT_DIFF}}', 'git_diff', 'git_diff_format', 'git_diff_placement'),
            ('{{GIT_STATUS}}', 'git_status', 'git_status_format', 'git_status_placement'),
        )
        for token, enabled_key, format_key, placement_key in sections:
            context = {enabled_key: 'Yes'}
            for content_format in prompt_assembly.CONTENT_FORMATS:
                with self.subTest(section=enabled_key, content_format=content_format):
                    context[format_key] = content_format
                    _guidance, preview = prompt_assembly.sample_assembly(token, context)
                    expected_text = {
                        'default': token, 'raw': token, 'backticks': '`' + token + '`',
                        'double_quotes': '"' + token + '"',
                        'single_quotes': "'" + token + "'",
                        'fenced_code_block': '```\n' + token + '\n```',
                    }[content_format]
                    self.assertEqual(preview, expected_text)
                    for side in ('top', 'bottom'):
                        context[placement_key] = side
                        fallback = prompt_assembly.sample_assembly('Body', context)[1]
                        self.assertEqual(fallback, 'Body')
                    inline = prompt_assembly.sample_assembly('Before ' + token + ' after', context)[1]
                    if content_format == 'fenced_code_block':
                        self.assertEqual(inline, 'Before \n' + expected_text + '\n after')
                    else:
                        self.assertEqual(inline, 'Before ' + expected_text + ' after')

    def test_preview_fenced_mock_ignores_backticks_in_custom_label(self):
        context = {
            'requires_user_input': 'Yes', 'input_prompt_label': 'Task ``` sample',
            'input_format': 'fenced_code_block',
        }
        _guidance, preview = prompt_assembly.sample_assembly('{{USER_INPUT}}', context)
        self.assertEqual(preview, '```\n{{USER_INPUT}}\n```')

    def test_disabled_sections_keep_tokens_without_showing_wrapped_placeholders(self):
        body = ('{{TARGET_ITEMS}} {{REFERENCE_ITEMS}} {{USER_INPUT}} '
                '{{GIT_DIFF}} {{GIT_STATUS}}')
        _guidance, preview = prompt_assembly.sample_assembly(body, {
            'target_format': 'double_quotes', 'reference_format': 'single_quotes',
            'input_format': 'backticks', 'git_diff_format': 'fenced_code_block',
            'git_status_format': 'raw',
        })
        self.assertEqual(preview, body)

    def test_git_branch_candidates_render_as_context_for_both_roles(self):
        candidate = {'item': {'prompt_reference': {
            'kind': 'branch', 'name': 'feature/review'}}}

        target = prompt_assembly.format_candidate_context([candidate], 'target')
        reference = prompt_assembly.format_candidate_context([candidate], 'reference')

        self.assertEqual(target, 'git branch "feature/review"')
        self.assertEqual(reference, (
            '(Reference only — read-only; do not modify; use this as the basis for the requested '
            'changes: git branch "feature/review".)'))

    def test_shared_assembly_replaces_all_tokens_then_appends_target_context(self):
        body = 'Review {{TASK}} and {{TASK}}.'
        context = 'the file `a.py`'
        expected = 'Review investigate and investigate.'
        self.assertEqual(prompt_assembly.assemble_prompt(
            body, context, False, True, 'Describe the task:', '{{TASK}}', 'investigate'),
            expected)

    def test_explicit_tokens_replace_every_occurrence_and_override_top_placement(self):
        result = prompt_assembly.assemble_prompt(
            '{{TASK}} then {{TASK}}', requires_user_input=True,
            placeholder='{{TASK}}', user_input='Do this', input_placement='top')
        self.assertEqual(result, 'Do this then Do this')

    def test_inline_replacement_is_independent_of_user_facing_label(self):
        result = prompt_assembly.assemble_prompt(
            'Analyze the Challenge above: {{CHALLENGE_TEXT}}',
            requires_user_input=True, input_label='Issue Summary',
            placeholder='{{CHALLENGE_TEXT}}', user_input='The application crashes.')
        self.assertEqual(result, 'Analyze the Challenge above: The application crashes.')
        self.assertNotIn('## User Input — Issue Summary', result)

    def test_canonical_context_tokens_resolve_to_their_roles(self):
        target = 'the file `target.py`'
        source = ('(Reference only — read-only; do not modify; use this as the basis for the requested changes: '
                  'the file `source.py`.)')
        cases = (
            ('Inspect {{TARGET_ITEMS}}.', target, '',
             'Inspect ' + target + '.'),
            ('Compare {{REFERENCE_ITEMS}}.', '', source,
             'Compare ' + source[:-2] + ').'),
        )
        for body, target_block, source_block, expected in cases:
            with self.subTest(body=body):
                self.assertEqual(prompt_assembly.assemble_prompt(
                    body, target_references=target_block,
                    source_references=source_block), expected)

    def test_repeated_canonical_target_tokens_do_not_add_fallbacks(self):
        target = 'the file `target.py`'
        source = ('(Reference only — read-only; do not modify; use this as the basis for the requested changes: '
                  'the file `source.py`.)')
        result = prompt_assembly.assemble_prompt(
            'Target {{TARGET_ITEMS}} / {{TARGET_ITEMS}}; '
            'Reference {{REFERENCE_ITEMS}}.',
            target_references=target, source_references=source,
            target_placement='top', source_placement='top')
        self.assertEqual(result, (
            'Target ' + target + ' / ' + target + '; Reference ' + source[:-2] + ').'))
        self.assertEqual(result.count('the file `target.py`'), 2)
        self.assertEqual(result.count('Reference only — read-only; do not modify'), 1)

    def test_reference_words_are_not_tokens_and_inactive_context_adds_no_sections(self):
        body = 'The references and targets remain ordinary prose.'
        self.assertEqual(prompt_assembly.assemble_prompt(body), body)
        _guidance, preview = prompt_assembly.sample_assembly(body, {})
        self.assertEqual(preview, body)

    def test_git_diff_marker_substitutes_inline_without_appending_a_second_block(self):
        diff = 'diff --git a/a.txt b/a.txt\n--- a/a.txt\n+++ b/a.txt\n-old\n+new'
        result = prompt_assembly.assemble_prompt(
            'Review this patch: {{GIT_DIFF}}', git_diff=diff)

        self.assertIn('Review this patch: ## Git Diff', result)
        self.assertIn('+new', result)
        self.assertEqual(result.count('## Git Diff'), 1)
        self.assertNotIn('{{GIT_DIFF}}', result)

    def test_git_diff_editor_preview_shows_raw_fallback_and_inline_value(self):
        guidance, appended = prompt_assembly.sample_assembly(
            'Review the change.', {'git_diff': 'Yes',
                                   'git_diff_value': 'diff --git a/file b/file\n+change'})
        self.assertEqual(guidance, '')
        self.assertEqual(appended, 'Review the change.')

        guidance, inline = prompt_assembly.sample_assembly(
            'Review {{GIT_DIFF}}', {'git_diff': 'Yes'})
        self.assertEqual(guidance, '')
        self.assertEqual(inline, 'Review {{GIT_DIFF}}')

        top_guidance, top_preview = prompt_assembly.sample_assembly(
            'Review the change.', {'git_diff': 'Yes', 'git_diff_placement': 'top'})
        self.assertEqual(top_guidance, '')
        self.assertEqual(top_preview, 'Review the change.')

    @staticmethod
    def assemble_git_body(body, **contexts):
        return prompt_assembly.assemble_prompt(
            body, target_references='', reference_items='', **contexts)

    def test_git_status_token_replaces_at_its_exact_body_location(self):
        result = self.assemble_git_body(
            'Before status\n{{GIT_STATUS}}\nAfter status',
            git_status='## branch\n M changed.txt')

        self.assertTrue(result.startswith('Before status\n## Git Status\n'))
        self.assertIn('```text\n## branch\n M changed.txt\n```\nAfter status', result)
        self.assertEqual(result.count('## Git Status'), 1)
        self.assertNotIn('{{GIT_STATUS}}', result)

    def test_git_diff_only_and_git_status_only_keep_independent_behavior(self):
        diff_only = self.assemble_git_body(
            'Review {{GIT_DIFF}}', git_diff='diff --git a/file b/file\n+change')
        status_only = self.assemble_git_body(
            'Review {{GIT_STATUS}}', git_status='## main\n M file')

        self.assertEqual(diff_only.count('## Git Diff'), 1)
        self.assertNotIn('## Git Status', diff_only)
        self.assertEqual(status_only.count('## Git Status'), 1)
        self.assertNotIn('## Git Diff', status_only)

    def test_both_git_tokens_replace_independent_body_locations(self):
        result = self.assemble_git_body(
            'Diff here: {{GIT_DIFF}}\nStatus here: {{GIT_STATUS}}',
            git_diff='diff --git a/file b/file\n+change',
            git_status='## main\n M file')

        self.assertLess(result.index('## Git Diff'), result.index('Status here:'))
        self.assertLess(result.index('Status here:'), result.index('## Git Status'))
        self.assertEqual(result.count('## Git Diff'), 1)
        self.assertEqual(result.count('## Git Status'), 1)

    def test_single_git_token_places_its_enabled_companion_adjacent_in_order(self):
        diff_marker = self.assemble_git_body(
            'Review {{GIT_DIFF}} now.',
            git_diff='diff --git a/file b/file\n+change',
            git_status='## main\n M file')
        status_marker = self.assemble_git_body(
            'Review {{GIT_STATUS}} now.',
            git_diff='diff --git a/file b/file\n+change',
            git_status='## main\n M file')

        self.assertNotIn('## Git Status', diff_marker)
        self.assertEqual(diff_marker.count('## Git Diff'), 1)
        self.assertEqual(status_marker.count('## Git Status'), 1)
        self.assertNotIn('## Git Diff', status_marker)
        self.assertNotIn('{{GIT_DIFF}}', diff_marker)
        self.assertNotIn('{{GIT_STATUS}}', status_marker)

    def test_target_items_reference_items_and_user_input_are_distinct_in_final_prompt(self):
        target = prompt_assembly.format_candidate_context([
            {'item': {'prompt_reference': {
                'kind': 'file', 'path': 'src/app.py'}}},
            {'item': {'prompt_reference': {
                'kind': 'directory', 'path': 'src'}}},
        ], 'target')
        reference = prompt_assembly.format_candidate_context([
            {'item': {'prompt_reference': {
                'kind': 'file', 'path': 'docs/design.md', 'is_markdown': True}}},
            {'item': {'prompt_reference': {
                'kind': 'heading', 'path': 'docs/design.md', 'parent_file': 'docs/design.md',
                'heading': 'Crash handling'}}},
        ], 'reference')
        body = ('Target: {{TARGET_ITEMS}}\n'
                'Reference: {{REFERENCE_ITEMS}}\n'
                'User Input: {{USER_INPUT}}')
        result = prompt_assembly.assemble_prompt(
            body, requires_user_input=True, user_input='The settings page crashes.',
            target_references=target, reference_items=reference)

        self.assertEqual(result, (
            'Target: the file "app.py" at path "src/app.py" and the folder "src" in the root of the project\n'
            'Reference: (Reference only — read-only; do not modify; use this as the basis '
            'for the requested changes: the file "design.md" at path "docs/design.md".)\n'
            '(Reference only — read-only; do not modify; use this section as the basis for '
            'the requested changes: section "Crash handling" in "design.md" at path '
            '"docs/design.md".)\n'
            'User Input: The settings page crashes.'))
        self.assertNotIn('the the', result)
        self.assertNotIn('Source:', result)
        self.assertNotIn('{{REFERENCE_ITEMS}}', result)
        self.assertNotIn('{{USER_INPUT}}', result)

    def test_preview_and_runtime_cli_share_reference_token_assembly(self):
        body = ('Use {{TARGET_ITEMS}}. Add {{USER_NOTES}}. Then cite '
                '{{REFERENCE_ITEMS}} and {{REFERENCE_ITEMS}}.')
        target = 'the file `src/app.py`'
        source = '(Reference only — read-only; use `docs/design.md`.)'
        user_input = 'Keep the API stable.'
        context = {
            'targets': 'Yes', 'references': 'Yes',
            'target_references': target, 'reference_items': source,
            'requires_user_input': 'Yes', 'input_prompt_label': 'Notes:',
            'input_placeholder': '{{USER_NOTES}}', 'input_placement': 'top',
            'target_placement': 'top', 'reference_placement': 'bottom',
            'user_input': user_input,
        }
        _guidance, preview = prompt_assembly.sample_assembly(body, context)
        fields = (body, target, source,
                  'No', 'No', 'Yes', 'Notes:',
                  '{{USER_NOTES}}', user_input, 'top', 'top', 'bottom')
        helper = Path(__file__).resolve().parents[1] / 'prompt_assembly.py'
        process = subprocess.run(
            ['python3', str(helper), '--assemble'],
            input='\0'.join(fields).encode() + b'\0', capture_output=True, check=True)
        runtime = base64.b64decode(process.stdout).decode()
        self.assertEqual(runtime, preview)
        self.assertEqual(runtime.count('Reference only — read-only'), 2)
        self.assertNotIn('Discovered project items', runtime)
        self.assertNotIn('Source:', runtime)

    def test_preview_expands_each_token_with_exact_runtime_values(self):
        cases = (
            ('{{TARGET_ITEMS}}', 'the file `src/main.cpp`', {
                'targets': 'Yes', 'target_references': 'the file `src/main.cpp`'}),
            ('{{REFERENCE_ITEMS}}', '(Reference only: `docs/design.md`.)', {
                'references': 'Yes',
                'reference_items': '(Reference only: `docs/design.md`.)'}),
            ('{{USER_INPUT}}', 'Keep the API stable.', {
                'requires_user_input': 'Yes', 'user_input': 'Keep the API stable.'}),
            ('{{GIT_DIFF}}', 'diff --git a/src/main.cpp b/src/main.cpp\n+change', {
                'git_diff': 'Yes',
                'git_diff_value': 'diff --git a/src/main.cpp b/src/main.cpp\n+change'}),
            ('{{GIT_STATUS}}', '## main\n M src/main.cpp', {
                'git_status': 'Yes', 'git_status_value': '## main\n M src/main.cpp'}),
        )
        for token, value, context in cases:
            with self.subTest(token=token):
                body = 'Before: ' + token + ' ; after.'
                _guidance, preview = prompt_assembly.sample_assembly(body, context)
                expected = prompt_assembly.assemble_prompt(
                    body, target_references=context.get('target_references', ''),
                    reference_items=context.get('reference_items', ''),
                    requires_user_input=context.get('requires_user_input') == 'Yes',
                    placeholder='{{USER_INPUT}}',
                    user_input=context.get('user_input', ''),
                    git_diff=context.get('git_diff_value', ''),
                    git_status=context.get('git_status_value', ''))
                self.assertEqual(preview, expected)
                self.assertTrue(preview.startswith('Before: '))
                self.assertTrue(preview.endswith(' ; after.'))
                self.assertIn(value, preview)

    def test_preview_uses_actual_runtime_content_at_fallback_positions(self):
        context = {
            'targets': 'Yes', 'references': 'Yes', 'requires_user_input': 'Yes',
            'input_placeholder': '{{USER_INPUT}}', 'input_prompt_label': 'Notes:',
            'input_placement': 'top', 'target_placement': 'top',
            'reference_placement': 'bottom', 'git_status_placement': 'top',
            'target_references': 'the file `src/main.cpp`',
            'reference_items': '(Reference only: `docs/design.md`.)',
            'user_input': 'Keep API stable.',
            'git_diff_value': 'diff --git a/a b/a\n+line',
            'git_status_value': '## main\n M src/main.cpp',
        }
        _guidance, preview = prompt_assembly.sample_assembly('Review this change.', context)
        self.assertEqual(preview, prompt_assembly.assemble_prompt(
            'Review this change.', requires_user_input=True, input_label='Notes:',
            placeholder='{{USER_INPUT}}', user_input=context['user_input'],
            input_placement='top', target_references=context['target_references'],
            reference_items=context['reference_items'], target_placement='top',
            reference_placement='bottom', git_diff=context['git_diff_value'],
            git_status=context['git_status_value'], git_status_placement='top'))
        for fake in ('sample-target', 'sample-reference', 'sample user input',
                     'sample.txt', 'new-file.txt'):
            self.assertNotIn(fake, preview)

    def test_preview_labels_unresolved_tokens_without_inventing_content(self):
        body = ('Target {{TARGET_ITEMS}}; reference {{REFERENCE_ITEMS}}; '
                'input {{USER_INPUT}}; diff {{GIT_DIFF}}; status {{GIT_STATUS}}.')
        _guidance, preview = prompt_assembly.sample_assembly(body, {
            'targets': 'Yes', 'references': 'Yes', 'requires_user_input': 'Yes',
            'git_diff': 'Yes', 'git_status': 'Yes',
        })
        self.assertEqual(preview, (
            'Target {{TARGET_ITEMS}}; reference {{REFERENCE_ITEMS}}; '
            'input {{USER_INPUT}}; diff {{GIT_DIFF}}; status {{GIT_STATUS}}.'))
        for fake in ('sample', 'illustrative', 'For Markdown section',
                     'read-only; do not modify'):
            self.assertNotIn(fake, preview)
        for token in ('{{GIT_DIFF}}', '{{GIT_STATUS}}', '{{USER_INPUT}}',
                      '{{TARGET_ITEMS}}', '{{REFERENCE_ITEMS}}'):
            self.assertIn(token, preview)

    def test_preview_preserves_tokens_when_custom_labels_change(self):
        body = ('Move {{TARGET_ITEMS}} using {{REFERENCE_ITEMS}}. '
                'Details: {{USER_INPUT}}')
        context = {
            'targets': 'Yes', 'references': 'Yes', 'requires_user_input': 'Yes',
            'target_label': 'Files/Folders To Move',
            'reference_label': 'Read Only Policy Docs',
            'input_prompt_label': 'Destination',
        }

        _guidance, first = prompt_assembly.sample_assembly(body, context)
        self.assertEqual(first, (
            'Move {{TARGET_ITEMS}} using {{REFERENCE_ITEMS}}. '
            'Details: {{USER_INPUT}}'))

        context['target_label'] = 'Files To Archive'
        context['reference_label'] = 'Migration Notes'
        context['input_prompt_label'] = 'Reason'
        _guidance, updated = prompt_assembly.sample_assembly(body, context)
        self.assertEqual(updated, (
            'Move {{TARGET_ITEMS}} using {{REFERENCE_ITEMS}}. Details: {{USER_INPUT}}'))
        self.assertEqual(body, (
            'Move {{TARGET_ITEMS}} using {{REFERENCE_ITEMS}}. '
            'Details: {{USER_INPUT}}'))

    def test_preview_uses_canonical_tokens_when_custom_labels_are_empty(self):
        _guidance, preview = prompt_assembly.sample_assembly(
            '{{TARGET_ITEMS}} {{REFERENCE_ITEMS}} {{USER_INPUT}}', {
                'targets': 'Yes', 'references': 'Yes', 'requires_user_input': 'Yes',
                'target_label': '', 'reference_label': '', 'input_prompt_label': '',
            })
        self.assertEqual(preview, '{{TARGET_ITEMS}} {{REFERENCE_ITEMS}} {{USER_INPUT}}')

    def test_preview_never_includes_explanatory_guide_text(self):
        _metadata, preview = prompt_assembly.sample_assembly('Review.', {
            'targets': 'Yes', 'references': 'Yes', 'requires_user_input': 'Yes',
            'input_placeholder': '{{NOTES}}', 'git_diff': 'Yes', 'git_status': 'Yes'})
        for phrase in ('fallback applies', 'Place ', 'automatically', 'read-only reference context',
                       'internal replacement marker', 'Top (Prepend)', 'Bottom (Append)'):
            self.assertNotIn(phrase, preview)
        self.assertEqual(preview, 'Review.')

    def test_add_and_edit_prompt_previews_share_runtime_assembly(self):
        root = Path(__file__).resolve().parents[1]
        ui_source = root.joinpath('picker_ui.py').read_text()
        assembly_source = root.joinpath('prompt_assembly.py').read_text()
        self.assertEqual(ui_source.count('prompt_assembly.sample_assembly('), 2)
        self.assertIn('for selector in format_controls.values():', ui_source)
        self.assertIn("selector.connect('changed', refresh_edit_preview)", ui_source)
        self.assertIn('preview_view.get_buffer().set_text(assembled_text)', ui_source)
        self.assertNotIn('guidance.set_text', ui_source)
        self.assertNotIn('developer-facing metadata', assembly_source)
        self.assertIn('Markdown section', root.joinpath('README.md').read_text())


class GitDiffCaptureTests(unittest.TestCase):
    @staticmethod
    def git(root, *arguments):
        return subprocess.run(
            ['git', *arguments], cwd=root, check=True,
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True).stdout

    def initialize_repository(self, root, commit=True):
        root.mkdir(parents=True)
        self.git(root, 'init', '-q')
        self.git(root, 'config', 'user.email', 'picker-tests@example.invalid')
        self.git(root, 'config', 'user.name', 'Prompt Picker Tests')
        if commit:
            (root / 'unstaged.txt').write_text('before\n')
            (root / 'staged.txt').write_text('before\n')
            self.git(root, 'add', 'unstaged.txt', 'staged.txt')
            self.git(root, 'commit', '-qm', 'initial')

    def test_project_diff_includes_staged_and_unstaged_changes(self):
        with tempfile.TemporaryDirectory(prefix='picker-git-diff-') as directory:
            root = Path(directory) / 'project'
            self.initialize_repository(root)
            (root / 'unstaged.txt').write_text('before\nunstaged change\n')
            (root / 'staged.txt').write_text('before\nstaged change\n')
            self.git(root, 'add', 'staged.txt')

            result = prompt_assembly.capture_git_diff(root)

        self.assertIn('unstaged change', result)
        self.assertIn('staged change', result)
        self.assertIn('diff --git a/unstaged.txt', result)
        self.assertIn('diff --git a/staged.txt', result)

    def test_project_status_includes_branch_staged_unstaged_and_untracked_files(self):
        with tempfile.TemporaryDirectory(prefix='picker-git-status-') as directory:
            root = Path(directory) / 'project'
            self.initialize_repository(root)
            (root / 'unstaged.txt').write_text('before\nunstaged change\n')
            (root / 'staged.txt').write_text('before\nstaged change\n')
            self.git(root, 'add', 'staged.txt')
            (root / 'untracked.txt').write_text('new file\n')

            result = prompt_assembly.capture_git_status(root)

        self.assertRegex(result, r'^## .+')
        self.assertIn(' M unstaged.txt', result)
        self.assertIn('M  staged.txt', result)
        self.assertIn('?? untracked.txt', result)

    def test_git_status_is_available_without_commits_and_reports_capture_failures(self):
        with tempfile.TemporaryDirectory(prefix='picker-git-status-') as directory:
            root = Path(directory) / 'unborn'
            self.initialize_repository(root, commit=False)
            result = prompt_assembly.capture_git_status(root)
            plain = Path(directory) / 'plain'
            plain.mkdir()
            with self.assertRaisesRegex(
                    prompt_assembly.GitStatusError, 'not inside a Git repository'):
                prompt_assembly.capture_git_status(plain)

            real_popen = prompt_assembly.subprocess.Popen

            def fail_status_command(command, *args, **kwargs):
                if command[:2] == ['git', 'status']:
                    raise OSError('blocked')
                return real_popen(command, *args, **kwargs)

            with patch.object(
                    prompt_assembly.subprocess, 'Popen', side_effect=fail_status_command):
                with self.assertRaisesRegex(
                        prompt_assembly.GitStatusError, 'Could not start git'):
                    prompt_assembly.capture_git_status(root)

        self.assertRegex(result, r'^## .+')

    def test_clean_repository_returns_empty_and_last_commit_diff_handles_root_commit(self):
        with tempfile.TemporaryDirectory(prefix='picker-git-diff-') as directory:
            root = Path(directory) / 'project'
            self.initialize_repository(root)

            self.assertEqual(prompt_assembly.capture_git_diff(root), '')
            previous_commit = prompt_assembly.capture_last_commit_diff(root)

        self.assertIn('diff --git a/unstaged.txt b/unstaged.txt', previous_commit)
        self.assertIn('+before', previous_commit)

    def test_non_git_directory_and_unborn_repository_return_clear_errors(self):
        with tempfile.TemporaryDirectory(prefix='picker-git-diff-') as directory:
            root = Path(directory) / 'plain'
            root.mkdir()
            with self.assertRaisesRegex(prompt_assembly.GitDiffError, 'not inside a Git repository'):
                prompt_assembly.capture_git_diff(root)

            unborn = Path(directory) / 'unborn'
            self.initialize_repository(unborn, commit=False)
            with self.assertRaisesRegex(prompt_assembly.GitDiffError, 'no commits yet'):
                prompt_assembly.capture_git_diff(unborn)
            with self.assertRaisesRegex(prompt_assembly.GitDiffError, 'no commits yet'):
                prompt_assembly.capture_last_commit_diff(unborn)

    def test_extremely_large_diff_is_bounded_and_has_a_notice(self):
        with tempfile.TemporaryDirectory(prefix='picker-git-diff-') as directory:
            root = Path(directory) / 'project'
            self.initialize_repository(root)
            (root / 'unstaged.txt').write_text('before\n' + ('large change\n' * 30000))

            result = prompt_assembly.capture_git_diff(root)

        self.assertLessEqual(len(result.encode('utf-8')), prompt_assembly.GIT_DIFF_MAX_BYTES)
        self.assertIn('Git diff truncated after 256 KiB', result)


class CandidateContextFormattingTests(unittest.TestCase):
    @staticmethod
    def candidate(kind, path, *, heading=None, markdown=None):
        locator = {'kind': kind, 'path': path}
        if heading is not None:
            locator['heading'] = heading
        if markdown is not None:
            locator['is_markdown'] = markdown
        return {'item': {'prompt_reference': locator}}

    def candidates(self):
        return (
            self.candidate('file', 'src/mesh.cpp', markdown=False),
            self.candidate('directory', 'src/mesh'),
            self.candidate('file', 'Theory_Guide.md', markdown=True),
            self.candidate('heading', 'Theory_Guide.md', heading='Boundary Conditions'),
        )

    def test_targets_use_type_aware_project_relative_noun_phrases(self):
        candidates = self.candidates()
        expected = (
            'the file "mesh.cpp" at path "src/mesh.cpp"',
            'the folder "mesh" at path "src/mesh"',
            'the file "Theory_Guide.md" at the root of the project',
            'section "Boundary Conditions" in "Theory_Guide.md" at the root of the project',
        )
        for candidate, description in zip(candidates, expected):
            with self.subTest(description=description):
                self.assertEqual(prompt_assembly.format_candidate_context(
                    [candidate], 'target'), description)

    def test_each_candidate_type_is_explicitly_read_only_when_a_reference(self):
        expected = (
            '(Reference only — read-only; do not modify; use this as the basis for the requested changes: '
            'the file "mesh.cpp" at path "src/mesh.cpp".)',
            '(Reference only — read-only; do not modify; use this directory only as context: '
            'the folder "mesh" at path "src/mesh" (read-only).)',
            '(Reference only — read-only; do not modify; use this as the basis for the requested changes: '
            'the file "Theory_Guide.md" at the root of the project.)',
            '(Reference only — read-only; do not modify; use this section as the basis for the requested changes: '
            'section "Boundary Conditions" in "Theory_Guide.md" at the root of the project.)',
        )
        for candidate, description in zip(self.candidates(), expected):
            with self.subTest(description=description):
                rendered = prompt_assembly.format_candidate_context(
                    [candidate], 'reference')
                self.assertEqual(rendered, description)
                self.assertIn('Reference only', rendered)
                self.assertIn('do not modify', rendered)

    def test_markdown_section_output_uses_explicit_parent_file_metadata(self):
        candidate = self.candidate(
            'heading', 'legacy-location.md', heading='Install', markdown=True)
        candidate['item']['prompt_reference']['parent_file'] = 'docs/current-guide.md'
        rendered = prompt_assembly.format_candidate_context([candidate], 'reference')
        self.assertIn('section "Install" in "current-guide.md" at path "docs/current-guide.md"',
                      rendered)
        self.assertNotIn('legacy-location.md', rendered)

    def test_mixed_multiple_context_is_readable_and_preserves_the_prompt_body(self):
        candidates = self.candidates()
        target = prompt_assembly.format_candidate_context(
            [candidates[1], candidates[3]], 'target')
        reference = prompt_assembly.format_candidate_context(
            [candidates[0], candidates[2]], 'reference')
        body = 'Update the {{TARGET_ITEMS}} using {{REFERENCE_ITEMS}}.'
        result = prompt_assembly.assemble_prompt(
            body, target_references=target, source_references=reference)
        expected = (
            'Update the folder "mesh" at path "src/mesh" and section "Boundary Conditions" in '
            '"Theory_Guide.md" at the root of the project using '
            '(Reference only — read-only; do not modify; use this as the basis for the requested changes: '
            'the file "mesh.cpp" at path "src/mesh.cpp".)\n'
            '(Reference only — read-only; do not modify; use this as the basis for the requested changes: '
            'the file "Theory_Guide.md" at the root of the project).')
        self.assertEqual(result, expected)
        self.assertTrue(result.startswith('Update the folder'))
        for internal_label in (
                'Editable targets', 'Source:', 'Discovered project items',
                'File:', 'Directory:'):
            self.assertNotIn(internal_label, result)

    def test_all_mixed_target_and_reference_type_combinations_render_by_role(self):
        file_candidate, directory_candidate, markdown_candidate, section_candidate = self.candidates()
        cases = (
            (file_candidate, section_candidate,
             'the file "mesh.cpp" at path "src/mesh.cpp"', 'section "Boundary Conditions"'),
            (section_candidate, file_candidate,
             'section "Boundary Conditions"', 'the file "mesh.cpp" at path "src/mesh.cpp"'),
            (directory_candidate, markdown_candidate,
             'the folder "mesh" at path "src/mesh"', 'the file "Theory_Guide.md" at the root of the project'),
        )
        for target_candidate, reference_candidate, target_text, reference_text in cases:
            with self.subTest(target=target_text, reference=reference_text):
                result = prompt_assembly.assemble_prompt(
                    'Update {{TARGET_ITEMS}} using {{REFERENCE_ITEMS}}.',
                    target_references=prompt_assembly.format_candidate_context(
                        [target_candidate], 'target'),
                    source_references=prompt_assembly.format_candidate_context(
                        [reference_candidate], 'reference'))
                self.assertIn(target_text, result)
                self.assertIn(reference_text, result)
                self.assertIn('Reference only — read-only; do not modify', result)

    def test_target_article_in_body_does_not_duplicate_formatter_article(self):
        candidate = self.candidate('file', 'AGENTS.md', markdown=True)
        body = 'Safely remove the {{TARGET_ITEMS}} using `git rm` and verify with `git status`.'
        rendered = prompt_assembly.format_candidate_context([candidate], 'target')
        result = prompt_assembly.assemble_prompt(body, target_references=rendered)
        self.assertEqual(
            result,
            'Safely remove the file "AGENTS.md" at the root of the project using `git rm` and verify with `git status`.')
        self.assertNotIn('the the', result)

    def test_regular_file_target_generates_the_expected_natural_prompt_sentence(self):
        candidate = self.candidate('file', 'src/mesh.cpp', markdown=False)
        rendered = prompt_assembly.format_candidate_context([candidate], 'target')
        result = prompt_assembly.assemble_prompt(
            'Safely remove {{TARGET_ITEMS}} using `git rm` so Git properly stages the '
            'deletion, and verify with `git status`.', target_references=rendered)
        self.assertEqual(
            result,
            'Safely remove the file "mesh.cpp" at path "src/mesh.cpp" using `git rm` so Git properly stages the '
            'deletion, and verify with `git status`.')

    def test_target_and_reference_renderers_do_not_emit_internal_catalog_labels(self):
        for role in ('target', 'reference'):
            rendered = prompt_assembly.format_candidate_context(self.candidates(), role)
            for internal_label in (
                    'Editable targets', 'Source:', 'Discovered project items',
                    'File:', 'Directory:'):
                with self.subTest(role=role, internal_label=internal_label):
                    self.assertNotIn(internal_label, rendered)

    def test_section_guidance_keeps_targets_editable_and_references_read_only(self):
        section = self.candidates()[3]
        target = prompt_assembly.format_candidate_context(
            [section], 'target', include_section_guidance=True)
        reference = prompt_assembly.format_candidate_context(
            [section], 'reference', include_section_guidance=True)
        self.assertIn('For Markdown section targets, edit only', target)
        self.assertNotIn('do not modify', target)
        self.assertIn('For Markdown section references, inspect only', reference)
        self.assertIn('do not modify them', reference)

        helper = Path(__file__).resolve().parents[1] / 'prompt_assembly.py'
        process = subprocess.run(
            ['python3', str(helper), '--format-context', 'reference',
             '--include-section-guidance'],
            input=json.dumps([section]).encode(), capture_output=True, check=True)
        self.assertEqual(process.stdout.decode(), reference)


class FallbackSelectorStateTests(unittest.TestCase):
    def test_git_status_modes_preserve_standalone_and_companion_independently(self):
        self.assertEqual(picker.git_status_setting_parts('No'), (False, False))
        self.assertEqual(picker.git_status_setting_parts('Yes'), (True, False))
        self.assertEqual(picker.git_status_setting_parts('Companion'), (False, True))
        self.assertEqual(picker.git_status_setting_parts('Both'), (True, True))
        self.assertEqual(picker.git_status_setting(False, True), 'Companion')
        self.assertEqual(picker.git_status_setting(True, False), 'Yes')
        self.assertEqual(picker.git_status_setting(True, True), 'Both')

    def test_cli_assembly_used_by_shell_returns_the_shared_result(self):
        fields = ('Review {{TASK}}.', 'the file `a.py`',
                  'No', 'Yes', 'Task notes:', '{{TASK}}', 'Check the fix.')
        helper = Path(__file__).resolve().parents[1] / 'prompt_assembly.py'
        process = subprocess.run(
            ['python3', str(helper), '--assemble'],
            input='\0'.join(fields).encode() + b'\0', capture_output=True, check=True)
        self.assertEqual(base64.b64decode(process.stdout).decode(),
                         prompt_assembly.assemble_prompt(
                             fields[0], fields[1], fields[2] == 'Yes',
                             fields[3] == 'Yes', fields[4], fields[5], fields[6]))

class CategoryActionUITests(unittest.TestCase):
    @staticmethod
    def encoded(value):
        return base64.b64encode(value.encode()).decode()

    def setUp(self):
        self.record = {
            'row': 2, 'category': '2. Review', 'position': 3,
            'prompt_count': 3,
        }

    def test_category_record_is_decoded_with_captured_name_and_prompt_counts(self):
        encode = lambda value: base64.b64encode(value.encode()).decode()
        decoded = picker.decode_category_edit_record(
            '\t'.join(('2', encode('2. Review'), '3', '3')))
        self.assertEqual(decoded, self.record)
        self.assertIsNone(picker.decode_category_edit_record('2\tinvalid\t0\t-1'))

    def test_packed_category_records_decode_without_row_level_encoders(self):
        fields = ('2', '2. Review', '3', '3')
        payload = base64.b64encode(('\0'.join(fields) + '\0').encode()).decode()
        self.assertEqual(picker.decode_category_edit_records('v1:' + payload),
                         [self.record])

    def test_category_name_and_display_keep_order_prefix_separate(self):
        self.assertEqual(picker.clean_legacy_category_name('2. Review'), 'Review')
        self.assertEqual(picker.category_display_label(1, '2. Review'), '1. Review')
        self.assertEqual(picker.clean_legacy_category_name('Custom — 2. Review'),
                         'Custom — Review')

    def test_delete_confirmation_counts_unified_prompts(self):
        message = picker.category_delete_confirmation(self.record)
        self.assertIn('3 prompts', message)
        self.assertIn('permanently deleted', message)
        self.assertNotIn('custom prompt', message)

    def test_category_actions_encode_the_captured_category_name(self):
        edit = picker.category_action_payload(
            'Edit', self.record, name='Review', mode='Position', position=1)
        delete = picker.category_action_payload('Delete', self.record)
        fields = edit.split('\x1cCATEGORY_EDIT\x1c', 1)[1].split('\t')
        self.assertEqual(base64.b64decode(fields[0]).decode(), '2. Review')
        self.assertEqual(base64.b64decode(fields[1]).decode(), 'Review')
        self.assertEqual(fields[2:], ['Position', '1'])
        self.assertEqual(base64.b64decode(
            delete.split('\x1cCATEGORY_DELETE\x1c', 1)[1]).decode(), '2. Review')

    def test_category_add_and_prompt_creation_payloads_keep_the_selected_category(self):
        category_payload = picker.category_add_action_payload(
            'New Category', 'Position', 4)
        self.assertEqual(category_payload.split('\x1cCATEGORY_ADD\x1c', 1)[1].split('\t'), [
            self.encoded('New Category'), 'Position', '4'])
        prompt_payload = picker.prompt_creation_action_payload([
            'New Category', 'New Prompt', 'Yes', 'Both', 'No', '-',
            'Review {{TASK}}.', 'Position', 3, 'Yes', 'Task details:',
            '{{TASK}}', 'top', 'bottom', 'top',
        ])
        fields = prompt_payload.split('\x1cCREATE_PROMPT\x1c', 1)[1].split('\t')
        self.assertEqual(base64.b64decode(fields[0]).decode(), 'New Category')
        self.assertEqual(base64.b64decode(fields[1]).decode(), 'New Prompt')
        self.assertEqual(fields[2:10], [
            'Yes', 'Both', 'No', '-', self.encoded('Review {{TASK}}.'),
            'Position', '3', 'Yes',
        ])
        self.assertEqual(base64.b64decode(fields[10]).decode(), 'Task details:')
        self.assertEqual(base64.b64decode(fields[11]).decode(), '{{TASK}}')
        self.assertEqual(fields[12:], [
            'top', 'bottom', 'top', 'No', 'No', 'bottom', 'tree', 'bottom'])

    def test_category_order_control_is_bounded_by_the_category_count(self):
        grid = Mock()
        gtk = Mock()
        combo = Mock()
        spin = Mock()
        row = Mock()
        gtk.ComboBoxText.return_value = combo
        gtk.SpinButton.new_with_range.return_value = spin
        gtk.Box.return_value = row
        gtk.Orientation.HORIZONTAL = 'horizontal'
        combo.get_active_text.return_value = 'Position'

        result_combo, result_spin = picker.attach_category_order_controls(grid, gtk, 4, 5)

        self.assertIs(result_combo, combo)
        self.assertIs(result_spin, spin)
        self.assertEqual(combo.append_text.call_args_list, [
            call('First'), call('Last'), call('Position'),
        ])
        gtk.SpinButton.new_with_range.assert_called_once_with(1, 5, 1)
        spin.set_value.assert_called_once_with(4)
        self.assertEqual(grid.attach.call_args_list[0][0][1:], (0, 1, 1, 1))
        self.assertEqual(grid.attach.call_args_list[1][0][1:], (1, 1, 1, 1))

    def test_new_category_order_control_includes_its_insertion_slot(self):
        gtk = Mock()
        gtk.ComboBoxText.return_value = Mock()
        gtk.SpinButton.new_with_range.return_value = Mock()
        gtk.Box.return_value = Mock()
        gtk.Orientation.HORIZONTAL = 'horizontal'
        picker.attach_category_order_controls(Mock(), gtk, 6, 5, adding=True)
        gtk.ComboBoxText.return_value.set_active.assert_called_once_with(1)
        gtk.SpinButton.new_with_range.assert_called_once_with(1, 6, 1)
        gtk.SpinButton.new_with_range.return_value.set_value.assert_called_once_with(6)


class PromptNameAndOrderUITests(unittest.TestCase):
    @staticmethod
    def encoded(value):
        return base64.b64encode(value.encode()).decode()

    def edit_record(self, name, default_name=None, position=2):
        category = 'Prompt Tests'
        body = 'Keep this body'
        fields = [
            '0', 'custom', 'prompt-1', self.encoded(category), self.encoded(name),
            'No', '-', 'No', '-', self.encoded(body), 'No', self.encoded(category),
            self.encoded(default_name or name), 'No', '-', 'No', '-', self.encoded(body),
            str(position),
        ]
        return picker.decode_prompt_edit_record('\t'.join(fields))

    def test_editor_cleans_legacy_number_dot_whitespace_prefix(self):
        for legacy_name in ('2. Commit Changes', '2.\tCommit Changes', '2.Commit Changes'):
            with self.subTest(name=legacy_name):
                legacy = self.edit_record(legacy_name)
                self.assertEqual(legacy['name'], 'Commit Changes')
                self.assertEqual(picker.prompt_display_label(2, legacy), '2. Commit Changes')
                self.assertEqual(legacy['position'], 2)

        numeric = self.edit_record('2024 Roadmap', default_name='2024 Roadmap')
        self.assertEqual(numeric['name'], '2024 Roadmap')
        self.assertEqual(picker.clean_legacy_prompt_name('2factor roadmap'), '2factor roadmap')

    def test_packed_prompt_edit_records_preserve_tabs_and_newlines(self):
        fields = [
            '3', 'custom', 'stable-id', 'Review', 'Prompt Name',
            'Yes', 'Both', 'No', '-', 'line one\twith tab\nline two', 'No',
            'Review', 'Prompt Name', 'Yes', 'Both', 'No', '-',
            'default\nbody', '2',
        ]
        payload = base64.b64encode(('\0'.join(fields) + '\0').encode()).decode()

        records = picker.decode_prompt_edit_records('v1:' + payload)

        self.assertEqual(len(records), 1)
        self.assertEqual(records[0]['row'], 3)
        self.assertEqual(records[0]['id'], 'stable-id')
        self.assertEqual(records[0]['body'], 'line one\twith tab\nline two')
        self.assertEqual(records[0]['default_body'], 'default\nbody')
        self.assertEqual(records[0]['position'], 2)
        self.assertEqual(records[0]['requires_user_input'], 'No')
        self.assertEqual(records[0]['input_placeholder'], '{{USER_INPUT}}')
        self.assertEqual(records[0]['item_source'], 'tree')
        self.assertEqual(records[0]['reference_item_source'], 'tree')

    def test_v7_packed_edit_records_preserve_item_source(self):
        fields = [
            '4', 'custom', 'stable-id', 'Review', 'Prompt Name',
            'Yes', '-', 'No', '-', 'Use changed files', 'No',
            'Review', 'Prompt Name', 'Yes', '-', 'No', '-', 'Use changed files', '2',
            'No', 'Enter your input:', '{{USER_INPUT}}', 'No',
            'Enter your input:', '{{USER_INPUT}}', 'bottom', 'bottom', 'top', 'bottom',
            'top', 'bottom', 'Yes', 'Yes', 'Yes', 'Yes', 'bottom', 'bottom', 'git_changed',
        ]
        payload = base64.b64encode(('\0'.join(fields) + '\0').encode()).decode()

        records = picker.decode_prompt_edit_records('v7:' + payload)

        self.assertEqual(len(records), 1)
        self.assertEqual(records[0]['item_source'], 'git_changed')
        self.assertEqual(records[0]['reference_item_source'], 'git_changed')

    def test_v9_edit_records_restore_independent_target_and_reference_sources(self):
        fields = [
            '4', 'custom', 'stable-id', 'Review', 'Prompt Name',
            'Yes', '-', 'Yes', '-', 'Review both roles', 'No',
            'Review', 'Prompt Name', 'Yes', '-', 'Yes', '-', 'Review both roles', '2',
            'No', 'Enter your input:', '{{USER_INPUT}}', 'No',
            'Enter your input:', '{{USER_INPUT}}', 'bottom', 'bottom', 'top', 'bottom',
            'top', 'bottom', 'No', 'No', 'No', 'No', 'bottom', 'bottom',
            'git_changed', 'top', 'markdown',
        ]
        payload = base64.b64encode(('\0'.join(fields) + '\0').encode()).decode()

        records = picker.decode_prompt_edit_records('v9:' + payload)

        self.assertEqual(len(records), 1)
        self.assertEqual(records[0]['item_source'], 'git_changed')
        self.assertEqual(records[0]['reference_item_source'], 'markdown')

    def test_packed_edit_records_preserve_git_branches_source_for_edit_dialog(self):
        fields = [
            '4', 'custom', 'stable-id', 'Review', 'Prompt Name',
            'Yes', '-', 'No', '-', 'Review {{TARGET_ITEMS}}', 'No',
            'Review', 'Prompt Name', 'Yes', '-', 'No', '-',
            'Review {{TARGET_ITEMS}}', '2',
            'No', 'Enter your input:', '{{USER_INPUT}}', 'No',
            'Enter your input:', '{{USER_INPUT}}', 'bottom', 'bottom', 'bottom', 'bottom',
            'bottom', 'bottom', 'No', 'No', 'No', 'No', 'bottom', 'bottom', 'git_branches',
        ]
        payload = base64.b64encode(('\0'.join(fields) + '\0').encode()).decode()

        records = picker.decode_prompt_edit_records('v7:' + payload)

        self.assertEqual(records[0]['item_source'], 'git_branches')
        self.assertEqual(records[0]['reference_item_source'], 'git_branches')
        source = Path(__file__).resolve().parents[1].joinpath('picker_ui.py').read_text()
        self.assertIn("'Git Branches'", source)
        self.assertIn("'git_branches'", source)

    def test_empty_packed_item_source_keeps_tree_compatibility_default(self):
        fields = [
            '4', 'custom', 'stable-id', 'Review', 'Prompt Name',
            'Yes', '-', 'No', '-', 'Review', 'No',
            'Review', 'Prompt Name', 'Yes', '-', 'No', '-', 'Review', '2',
            'No', 'Enter your input:', '{{USER_INPUT}}', 'No',
            'Enter your input:', '{{USER_INPUT}}', 'bottom', 'bottom', 'bottom', 'bottom',
            'bottom', 'bottom', 'No', 'No', 'No', 'No', 'bottom', 'bottom', '',
        ]
        payload = base64.b64encode(('\0'.join(fields) + '\0').encode()).decode()

        records = picker.decode_prompt_edit_records('v7:' + payload)

        self.assertEqual(records[0]['item_source'], 'tree')
        self.assertEqual(records[0]['reference_item_source'], 'tree')

    def test_v2_packed_prompt_edit_records_include_runtime_input_metadata(self):
        fields = [
            '4', 'custom', 'stable-id', 'Review', 'Prompt Name',
            'No', '-', 'No', '-', 'Use {{TASK}}', 'No',
            'Review', 'Prompt Name', 'No', '-', 'No', '-', 'Use {{TASK}}', '2',
            'Yes', 'Describe the task:', '{{TASK}}', 'No',
            'Enter your input:', '{{USER_INPUT}}',
        ]
        payload = base64.b64encode(('\0'.join(fields) + '\0').encode()).decode()

        records = picker.decode_prompt_edit_records('v2:' + payload)

        self.assertEqual(len(records), 1)
        self.assertEqual(records[0]['requires_user_input'], 'Yes')
        self.assertEqual(records[0]['input_prompt_label'], 'Describe the task:')
        self.assertEqual(records[0]['input_placeholder'], '{{TASK}}')
        self.assertEqual(records[0]['default_requires_user_input'], 'No')
        self.assertEqual(records[0]['default_input_placeholder'], '{{USER_INPUT}}')
        self.assertNotIn('input_placement', records[0])
        self.assertNotIn('default_input_placement', records[0])

    def test_v3_packed_prompt_edit_records_include_fallback_placement(self):
        fields = [
            '4', 'custom', 'stable-id', 'Review', 'Prompt Name',
            'No', '-', 'No', '-', 'Use {{TASK}}', 'No',
            'Review', 'Prompt Name', 'No', '-', 'No', '-', 'Use {{TASK}}', '2',
            'Yes', 'Describe the task:', '{{TASK}}', 'No',
            'Enter your input:', '{{USER_INPUT}}', 'top', 'bottom',
        ]
        payload = base64.b64encode(('\0'.join(fields) + '\0').encode()).decode()

        records = picker.decode_prompt_edit_records('v3:' + payload)

        self.assertEqual(len(records), 1)
        self.assertNotIn('input_placement', records[0])
        self.assertNotIn('default_input_placement', records[0])

    def test_v4_packed_prompt_edit_records_ignore_legacy_placement_values(self):
        fields = [
            '4', 'custom', 'stable-id', 'Review', 'Prompt Name',
            'Yes', 'Both', 'Yes', 'FILEPATH.md', 'Use both references', 'No',
            'Review', 'Prompt Name', 'Yes', 'Both', 'Yes', 'FILEPATH.md',
            'Use both references', '2',
            'Yes', 'Describe the task:', '{{TASK}}', 'No',
            'Enter your input:', '{{USER_INPUT}}', 'top', 'bottom',
            'obsolete', 'bottom', 'bottom', 'top',
        ]
        payload = base64.b64encode(('\0'.join(fields) + '\0').encode()).decode()

        records = picker.decode_prompt_edit_records('v4:' + payload)

        self.assertEqual(len(records), 1)
        self.assertNotIn('target_placement', records[0])
        self.assertNotIn('default_target_placement', records[0])
        self.assertNotIn('source_placement', records[0])
        self.assertNotIn('default_source_placement', records[0])

    def test_order_controls_are_attached_between_category_and_targets_and_shown(self):
        grid = Mock()
        gtk = Mock()
        combo = Mock()
        spin = Mock()
        row = Mock()
        label = Mock()
        gtk.ComboBoxText.return_value = combo
        gtk.SpinButton.new_with_range.return_value = spin
        gtk.Box.return_value = row
        gtk.Label.return_value = label
        gtk.Orientation.HORIZONTAL = 'horizontal'
        combo.get_active_text.return_value = 'Position'

        result_combo, result_spin = picker.attach_prompt_order_controls(grid, gtk, 4)

        self.assertIs(result_combo, combo)
        self.assertIs(result_spin, spin)
        self.assertEqual(combo.append_text.call_args_list, [
            call('First'), call('Last'), call('Position'),
        ])
        spin.set_value.assert_called_once_with(4)
        self.assertEqual(grid.attach.call_args_list, [
            call(label, 0, 2, 1, 1),
            call(row, 1, 2, 1, 1),
        ])
        row.show_all.assert_called_once_with()

    def test_prompt_body_request_is_recognized_only_for_multiline_body_input(self):
        self.assertTrue(picker.is_prompt_body_request(
            ['-dmenu', '-multiline', '-p', 'Prompt Body:']))
        self.assertFalse(picker.is_prompt_body_request(
            ['-dmenu', '-p', 'Prompt Name:']))
        self.assertFalse(picker.is_prompt_body_request(
            ['-dmenu', '-multiline', '-p', 'Other input:']))

    def test_body_dialog_preview_uses_custom_label_and_placeholder_context(self):
        arguments = [
            '-dmenu', '-multiline', '-p', 'Prompt Body:',
            '-prompt-body-context', 'No', '-', 'No', '-', 'Yes',
            'Issue Summary?', '{{ISSUE_TEXT}}',
        ]
        context = picker.prompt_body_context(arguments)
        self.assertEqual(context['input_prompt_label'], 'Issue Summary?')
        self.assertEqual(context['input_placeholder'], '{{ISSUE_TEXT}}')
        self.assertNotIn('input_placement', context)
        self.assertEqual(picker.prompt_body_context(arguments + ['top']), context)

        guidance, preview = prompt_assembly.sample_assembly(
            'Review {{ISSUE_TEXT}}.', context)
        self.assertEqual(guidance, '')
        self.assertEqual(preview, 'Review {{USER_INPUT}}.')
        self.assertNotIn('sample', preview)

        extended = arguments + ['top', 'bottom', 'top']
        extended_context = picker.prompt_body_context(extended)
        self.assertEqual(extended_context, context)

    def test_runtime_input_request_requires_its_multiline_marker(self):
        self.assertTrue(picker.is_runtime_input_request(
            ['-dmenu', '-multiline', '-runtime-input', '-p', 'Task notes:']))
        self.assertFalse(picker.is_runtime_input_request(
            ['-dmenu', '-multiline', '-p', 'Task notes:']))
        self.assertFalse(picker.is_runtime_input_request(
            ['-dmenu', '-runtime-input', '-p', 'Task notes:']))


class PromptLauncherPathTests(unittest.TestCase):
    def test_symlink_launcher_uses_its_repository_ui_and_shell_paths(self):
        repository = Path(__file__).resolve().parents[1]
        with tempfile.TemporaryDirectory(prefix='picker-launcher-path-') as directory:
            root = Path(directory)
            launch_dir = root / 'launch'
            bin_dir = root / 'bin'
            launch_dir.mkdir()
            bin_dir.mkdir()
            symlink = launch_dir / 'prompt-picker'
            symlink.symlink_to(repository / 'prompt_picker.sh')
            record_path = root / 'launcher-args'
            python = bin_dir / 'python3'
            python.write_text('#!/bin/sh\nprintf "%s\\n" "$@" > "$PICKER_LAUNCH_RECORD"\n')
            python.chmod(0o755)
            xdotool = bin_dir / 'xdotool'
            xdotool.write_text('#!/bin/sh\necho 1\n')
            xdotool.chmod(0o755)
            environment = os.environ.copy()
            environment.update({
                'PATH': str(bin_dir) + os.pathsep + environment.get('PATH', ''),
                'PICKER_LAUNCH_RECORD': str(record_path),
            })
            process = subprocess.run([str(symlink)], env=environment, check=False)

            self.assertEqual(process.returncode, 0)
            self.assertEqual(record_path.read_text().splitlines(), [
                str(repository / 'picker_ui.py'),
                str(repository / 'prompt_picker.sh'),
            ])


class PromptDeleteFlowTests(unittest.TestCase):
    script = Path(__file__).resolve().parents[1] / 'prompt_picker.sh'
    ui_script = script.with_name('picker_ui.py')
    catalog_script = script.with_name('project_candidate_scanner.py')

    @staticmethod
    def menu_title(request):
        args = request['arguments']
        return args[args.index('-p') + 1] if '-p' in args else ''

    @staticmethod
    def encoded(value):
        return base64.b64encode(value.encode()).decode()

    def custom_record(self, prompt_id, category, name, body):
        return '\t'.join((
            prompt_id, self.encoded(category), self.encoded(name),
            'No', '-', 'No', '-', self.encoded(body), 'No',
            self.encoded('Enter your input:'), self.encoded('{{USER_INPUT}}'),
            'bottom', 'bottom', 'bottom', 'No', 'No', 'bottom',
        ))

    def canonical_custom_row(self, record):
        fields = record.split('\t')
        if len(fields) == 17:
            fields.extend(('tree', 'bottom', 'tree', '-', '-',
                           'default', 'default', 'default', 'default', 'default'))
        return '\t'.join(fields)

    def builtin_override(self, prompt_id, category, name, body):
        return self.custom_record(prompt_id, category, name, body)

    def test_duplicate_prompt_preserves_fields_order_and_unique_names(self):
        original = self.custom_record('source', 'Category', 'Prompt', 'Body\nwith tabs\tand text') + '\ttree\tbottom\tmarkdown\t-\t-\traw\tdefault\tdefault\tdefault\tdefault\tsource\ttree\tYes\tmaps_to\tYes\tbased_on\tYes,No,Yes,No,Yes'
        other = self.custom_record('other', 'Category', 'Other', 'Other body')
        catalog = prompt_groups.Catalog(original + '\n' + other + '\n')
        first = catalog.duplicate_prompt('source')
        second = catalog.duplicate_prompt('source')
        rows = catalog_prompt_rows(catalog.serialize())
        self.assertEqual([row[0] for row in rows], ['source', second, first, 'other'])
        self.assertEqual(len({row[0] for row in rows}), 4)
        self.assertEqual(base64.b64decode(rows[1][2]).decode(), 'Prompt (Copy 2)')
        self.assertEqual(base64.b64decode(rows[2][2]).decode(), 'Prompt (Copy)')
        self.assertEqual(rows[1][3:], original.split('\t')[3:])
        self.assertEqual(rows[2][3:], original.split('\t')[3:])

    def test_duplicate_retries_colliding_generated_id(self):
        source = self.custom_record('source', 'Category', 'Prompt', 'Body')
        catalog = prompt_groups.Catalog(source + '\n')
        with patch('prompt_groups.uuid.uuid4', side_effect=[
                SimpleNamespace(hex='source'), SimpleNamespace(hex='fresh')]):
            self.assertEqual(catalog.duplicate_prompt('source'), 'fresh')

    def test_duplicate_group_member_is_atomic_and_scoped_to_group(self):
        with tempfile.TemporaryDirectory() as directory:
            catalog_path = Path(directory) / 'custom-prompts.tsv'
            group = '\t'.join(('#GROUP', 'group', self.encoded('Category'), self.encoded('Group')))
            source = self.custom_record('source', 'Category', 'Prompt', 'Body')
            root_copy = self.custom_record('root', 'Category', 'Prompt (Copy)', 'Root')
            member = '#MEMBER\tsource\tgroup'
            catalog_path.write_text('\n'.join((group, source, root_copy, member)) + '\n')
            new_id = prompt_groups.mutate(catalog_path, lambda catalog: catalog.duplicate_prompt('source'))
            catalog = prompt_groups.Catalog(catalog_path.read_text())
            rows = catalog_prompt_rows(catalog.serialize())
            self.assertEqual([row[0] for row in rows], ['source', new_id, 'root'])
            self.assertEqual(base64.b64decode(rows[1][2]).decode(), 'Prompt (Copy)')
            self.assertEqual(catalog.members[new_id], 'group')
            self.assertEqual(catalog.rows[catalog.rows.index(member) + 1],
                             '#MEMBER\t' + new_id + '\tgroup')

    def test_duplicate_rejects_missing_or_ambiguous_identity_without_writing(self):
        with tempfile.TemporaryDirectory() as directory:
            catalog_path = Path(directory) / 'custom-prompts.tsv'
            source = self.custom_record('source', 'Category', 'Prompt', 'Body')
            original = source + '\n' + source + '\n'
            catalog_path.write_text(original)
            for identity in ('missing', 'source'):
                with self.assertRaises(ValueError):
                    prompt_groups.mutate(catalog_path, lambda catalog: catalog.duplicate_prompt(identity))
                self.assertEqual(catalog_path.read_text(), original)

    def test_duplicate_action_refreshes_prompt_menu(self):
        config = self.make_no_list_config()
        self.addCleanup(config.cleanup)
        store = Path(config.name) / 'prompt-picker'
        store.mkdir()
        catalog_path = store / 'custom-prompts.tsv'
        catalog_path.write_text(self.custom_record('source', 'Category', 'Prompt', 'Body') + '\n')
        state = {'opened': False, 'duplicated': False, 'records': None}

        def choose(request_data, _index):
            title = self.menu_title(request_data)
            if title == 'Prompts:' and not state['opened']:
                state['opened'] = True
                return 'Category'
            if title == 'Category:':
                if not state['duplicated']:
                    state['duplicated'] = True
                    return '\x1cDUPLICATE\x1ccustom\tsource'
                args = request_data['arguments']
                state['records'] = picker.decode_prompt_edit_records(
                    args[args.index('-prompt-edit-records') + 1])
            return None

        _, process = self.run_picker(config.name, choose)
        self.assertEqual(process.returncode, 0, process.stderr)
        self.assertEqual([record['name'] for record in state['records']],
                         ['Prompt', 'Prompt (Copy)'])
        self.assertNotEqual(state['records'][0]['id'], state['records'][1]['id'])

    def prompt_edit_payload(self, prompt_id, category, name, body,
                            order_mode='Position', order_position=1,
                            requires_user_input='No',
                            input_prompt_label='Enter your input:',
                            input_placeholder='{{USER_INPUT}}',
                            input_placement='bottom', target_placement='bottom',
                            source_placement='bottom', git_diff='No',
                            git_status='No', git_status_placement='bottom',
                            item_source='tree', git_diff_placement='bottom',
                            reference_item_source=None, target_label='', reference_label='',
                            targets='No', references='No', target_format='default',
                            reference_format='default', input_format='default',
                            git_diff_format='default', git_status_format='default',
                            input_mode=None, input_item_source='tree'):
        fields = (
            'custom', prompt_id, self.encoded(category), self.encoded(name),
            targets, '-', references, '-', self.encoded(body), 'Save',
            order_mode, str(order_position), requires_user_input,
            self.encoded(input_prompt_label), self.encoded(input_placeholder),
            input_placement, target_placement, source_placement, git_diff,
            git_status, git_status_placement, item_source, git_diff_placement,
        ) + (reference_item_source or item_source, target_label, reference_label,
             target_format, reference_format, input_format, git_diff_format,
             git_status_format)
        if input_mode is not None:
            fields += (input_mode, input_item_source)
        return picker.prompt_edit_action_payload(fields)

    def test_edit_reference_label_survives_when_target_label_is_empty(self):
        config = self.make_no_list_config()
        self.addCleanup(config.cleanup)
        store = Path(config.name) / 'prompt-picker'
        store.mkdir()
        (store / 'custom-prompts.tsv').write_text(
            self.custom_record('label-edit', 'Labels', 'Labeled Prompt', 'Review.') + '\n')
        payload = self.prompt_edit_payload(
            'label-edit', 'Labels', 'Labeled Prompt', 'Review.',
            requires_user_input='Yes', input_prompt_label='Custom input:',
            target_label='', reference_label='Custom reference:', references='Yes')
        state = {'opened': False, 'edited': False, 'reopened': None, 'titles': []}

        def choose(request_data, _index):
            title = self.menu_title(request_data)
            state['titles'].append(title)
            if title == 'No file list found:':
                return '1. Prompts'
            if title == 'Prompts:':
                if not state['opened']:
                    state['opened'] = True
                    return 'Labels'
                return None
            if title == 'Labels:':
                if not state['edited']:
                    state['edited'] = True
                    return payload
                args = request_data['arguments']
                state['reopened'] = picker.decode_prompt_edit_records(
                    args[args.index('-prompt-edit-records') + 1])[0]
            return None

        self.run_picker(config.name, choose)
        self.assertIsNotNone(state['reopened'], state['titles'])
        self.assertEqual(state['reopened']['target_label'], '')
        self.assertEqual(state['reopened']['reference_label'], 'Custom reference:')
        self.assertEqual(state['reopened']['input_prompt_label'], 'Custom input:')

    def test_edit_custom_target_reference_and_input_labels_survive_reopening(self):
        config = self.make_no_list_config()
        self.addCleanup(config.cleanup)
        store = Path(config.name) / 'prompt-picker'
        store.mkdir()
        (store / 'custom-prompts.tsv').write_text(
            self.custom_record('all-labels-edit', 'Labels', 'Labeled Prompt', 'Review.') + '\n')
        payload = self.prompt_edit_payload(
            'all-labels-edit', 'Labels', 'Labeled Prompt', 'Review.',
            requires_user_input='Yes', input_prompt_label='Edited input:',
            target_label='Edited target:', reference_label='Edited reference:',
            targets='Yes', references='Yes')
        state = {'opened': False, 'edited': False, 'reopened': None}

        def choose(request_data, _index):
            title = self.menu_title(request_data)
            if title == 'Prompts:':
                if not state['opened']:
                    state['opened'] = True
                    return 'Labels'
                return None
            if title == 'Labels:':
                if not state['edited']:
                    state['edited'] = True
                    return payload
                args = request_data['arguments']
                state['reopened'] = picker.decode_prompt_edit_records(
                    args[args.index('-prompt-edit-records') + 1])[0]
            return None

        self.run_picker(config.name, choose)
        record = state['reopened']
        self.assertIsNotNone(record)
        self.assertEqual(record['target_label'], 'Edited target:')
        self.assertEqual(record['reference_label'], 'Edited reference:')
        self.assertEqual(record['input_prompt_label'], 'Edited input:')

    def run_prompt_order_flow(self, config_home, edit_category, payload,
                              inspect_categories=()):
        category_queue = [edit_category, *inspect_categories]
        visible = {}
        edited = False

        def choose(request_data, _index):
            nonlocal edited
            title = self.menu_title(request_data)
            if title == 'No file list found:':
                return '1. Prompts'
            if title == 'Prompts:':
                return category_queue.pop(0) if category_queue else None
            category = title[:-1] if title.endswith(':') else ''
            if category == edit_category and payload is not None and not edited:
                edited = True
                return payload
            if category in (edit_category, *inspect_categories):
                visible[category] = request_data['items']
            return None

        requests, process = self.run_picker(config_home, choose)
        self.assertEqual(process.returncode, 0, process.stderr)
        return requests, visible

    def run_picker(self, config_home, choose, project_root=None):
        with tempfile.TemporaryDirectory(prefix='picker-delete-test-') as directory:
            root = Path(directory)
            tool_dir = root / 'tool'
            tool_dir.mkdir()
            bindir = root / 'bin'
            bindir.mkdir()
            clipboard = bindir / 'xclip'
            clipboard.write_text('#!/bin/sh\ncat >/dev/null\n')
            clipboard.chmod(0o755)
            script_copy = tool_dir / 'prompt_picker.sh'
            script_copy.write_text(self.script.read_text())
            shutil.copyfile(self.script.with_name('default-prompts.tsv'),
                            tool_dir / 'default-prompts.tsv')
            (tool_dir / 'picker_ui.py').write_text(self.ui_script.read_text())
            (tool_dir / 'project_candidate_scanner.py').write_text(
                self.catalog_script.read_text())
            (tool_dir / 'prompt_assembly.py').write_text(
                self.script.with_name('prompt_assembly.py').read_text())
            shutil.copyfile(self.script.with_name('prompt_groups.py'), tool_dir / 'prompt_groups.py')
            server = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            socket_path = str(root / 'menu.sock')
            server.bind(socket_path)
            server.listen(4)
            server.settimeout(.15)
            stopped = threading.Event()
            requests = []
            errors = []

            def serve():
                while not stopped.is_set():
                    try:
                        connection, _ = server.accept()
                    except socket.timeout:
                        continue
                    except OSError:
                        break
                    with connection:
                        try:
                            request_data = json.loads(connection.makefile('rb').readline())
                            requests.append(request_data)
                            answer = choose(request_data, len(requests) - 1)
                            response = ({'cancel': True} if answer is None else
                                        {'value': answer})
                            connection.sendall((json.dumps(response) + '\n').encode())
                        except BaseException as exc:
                            errors.append(exc)
                            process.kill()
                            return

            thread = threading.Thread(target=serve, daemon=True)
            environment = os.environ.copy()
            environment.update(PICKER_TEST_MODE='1', PICKER_ACTIVE_WIN='',
                               PICKER_SOCKET=socket_path, PICKER_GENERATION='delete-test',
                               XDG_CONFIG_HOME=str(config_home),
                               PATH=str(bindir) + ':' + environment['PATH'])
            if project_root is not None:
                environment['PICKER_PROJECT_ROOT'] = str(project_root)
            try:
                process = subprocess.Popen(['bash', str(script_copy), '--worker'], cwd=root,
                                           env=environment, stdout=subprocess.PIPE,
                                           stderr=subprocess.PIPE, text=True)
                thread.start()
                try:
                    stdout, stderr = process.communicate(timeout=10)
                except subprocess.TimeoutExpired:
                    process.kill()
                    process.communicate()
                    raise
            finally:
                stopped.set()
                server.close()
                thread.join(timeout=1)
            self.assertFalse(errors, errors)
            process.stdout, process.stderr = stdout, stderr
            self.assertEqual(process.returncode, 0, process.stderr)
            return requests, process

    def test_seeded_prompt_bodies_use_only_canonical_markers(self):
        config = self.make_no_list_config()
        self.addCleanup(config.cleanup)
        categories = catalog_categories(self.script.with_name('default-prompts.tsv').read_text())
        category_pages = {re.sub(r'^([2-9]|[1-9][0-9]+)\. ', '', category) + ':'
                          for category in categories}
        canonical_markers = {
            '{{TARGET_ITEMS}}', '{{REFERENCE_ITEMS}}', '{{USER_INPUT}}',
            '{{PER_TARGET_INPUT_MAPPING}}', '{{PER_TARGET_REFERENCE_MAPPING}}',
            '{{GIT_DIFF}}', '{{GIT_STATUS}}',
        }
        canonical_markers.update(token for token, _key in picker.OPTIONAL_TOKEN_SPECS.values())
        defaults = {}
        visited_categories = set()

        def choose(request_data, _index):
            title = self.menu_title(request_data)
            if title == 'No file list found:':
                return '1. Prompts'
            if title == 'Prompts:':
                return categories.pop(0) if categories else None
            if title in category_pages:
                visited_categories.add(title)
                arguments = request_data['arguments']
                records = picker.decode_prompt_edit_records(
                    arguments[arguments.index('-prompt-edit-records') + 1])
                for record in records:
                    self.assertEqual(record['kind'], 'custom')
                    defaults[record['id']] = record['body']
                    markers = set(re.findall(r'\{\{[^{}]+\}\}', record['body']))
                    self.assertLessEqual(
                        markers, canonical_markers | {record['input_placeholder']},
                        f"noncanonical marker in prompt {record['id']}")
            return None

        self.run_picker(config.name, choose)

        self.assertEqual(visited_categories, category_pages)
        self.assertEqual(len(defaults), len(catalog_prompt_rows(
            self.script.with_name('default-prompts.tsv').read_text())))

    def run_add_prompt(self, config_home, *, placement, category, name='Added Prompt',
                       body='Added body', targets='No', target_source='-',
                       references='No', reference_source='-',
                       order_mode='Last', position='1', requires_user_input='No',
                       input_prompt_label='Enter your input:',
                       input_placeholder='{{USER_INPUT}}',
                       input_placement='top', target_placement='top',
                       source_placement='top', git_diff='No',
                       git_status='No', git_status_placement='bottom',
                       item_source='tree', git_diff_placement='bottom',
                       reference_item_source=None, target_label='', reference_label='',
                       target_format='default', reference_format='default',
                       input_format='default', git_diff_format='default',
                       git_status_format='default', input_mode=None, input_item_source='tree',
                       per_target=False, mapping_operator=None, reference_per_target=False,
                       reference_mapping_operator='arrow'):
        state = {'created_category': False, 'created_prompt': False}
        encoded_body = base64.b64encode(body.encode()).decode()
        encoded_label = base64.b64encode(input_prompt_label.encode()).decode() or '-'
        encoded_placeholder = base64.b64encode(
            (input_placeholder or '{{USER_INPUT}}').encode()).decode()
        create_payload = '\x1cCREATE_PROMPT\x1c' + '\t'.join((
            self.encoded(category), self.encoded(name), targets,
            '-', references, '-', encoded_body,
            order_mode, str(position), requires_user_input, encoded_label,
            encoded_placeholder, input_placement, target_placement, source_placement,
            git_diff, git_status, git_status_placement, item_source,
            git_diff_placement) +
            (reference_item_source or item_source,
             base64.b64encode(target_label.encode()).decode() or '-',
             base64.b64encode(reference_label.encode()).decode() or '-') +
            (target_format, reference_format, input_format,
             git_diff_format, git_status_format))
        if input_mode is not None or reference_per_target:
            create_payload += '\t' + (input_mode or 'manual') + '\t' + input_item_source
        if per_target or reference_per_target:
            create_payload += '\t-\t' + ('Multi' if per_target == 'Multi' else 'Yes' if per_target else 'No')
            if mapping_operator is not None or reference_per_target:
                create_payload += '\t' + (mapping_operator or 'arrow')
            if reference_per_target:
                create_payload += '\t' + ('Multi' if reference_per_target == 'Multi' else 'Yes') + '\t' + reference_mapping_operator

        def choose(request_data, _index):
            title = self.menu_title(request_data)
            if title == 'No file list found:':
                return '1. Prompts'
            if title == 'Prompts:':
                self.assertIn('Add Category', request_data['items'])
                self.assertNotIn('Add Prompt', request_data['items'])
                if placement == 'New Category' and not state['created_category']:
                    state['created_category'] = True
                    return ('\x1cCATEGORY_ADD\x1c' + '\t'.join((
                        self.encoded(category), 'Last',
                        str(len(request_data['items'])))))
                if not state['created_prompt']:
                    state['created_prompt'] = True
                    return create_payload
            return None

        return self.run_picker(config_home, choose)

    def run_add_category(self, config_home, name, mode, position):
        state = {'added': False, 'visible': None}

        def choose(request_data, _index):
            title = self.menu_title(request_data)
            if title == 'No file list found:':
                return '1. Prompts'
            if title == 'Prompts:' and not state['added']:
                state['added'] = True
                return '\x1cCATEGORY_ADD\x1c' + '\t'.join((
                    self.encoded(name), mode, str(position)))
            if title == 'Prompts:':
                state['visible'] = request_data['items']
            return None

        requests, process = self.run_picker(config_home, choose)
        return requests, process, state['visible']

    def make_no_list_config(self):
        return tempfile.TemporaryDirectory(prefix='picker-delete-config-')

    def make_empty_prompt_catalog(self, config):
        store = Path(config.name) / 'prompt-picker'
        store.mkdir(parents=True, exist_ok=True)
        (store / 'custom-prompts.tsv').touch()
        return store

    def test_prompt_ordering_moves_first_last_and_position_without_touching_other_categories(self):
        config = self.make_no_list_config()
        self.addCleanup(config.cleanup)
        store = Path(config.name) / 'prompt-picker'
        store.mkdir()
        records = [
            self.custom_record('order-a', 'Ordering', 'A', 'body A'),
            self.custom_record('order-b', 'Ordering', 'B', 'body B'),
            self.custom_record('order-c', 'Ordering', 'C', 'body C'),
            self.custom_record('other-x', 'Other', 'X', 'body X'),
            self.custom_record('other-y', 'Other', 'Y', 'body Y'),
        ]
        (store / 'custom-prompts.tsv').write_text('\n'.join(records) + '\n')

        changes = [
            ('order-c', 'C', 'First', 1, ['1. C', '2. A', '3. B']),
            ('order-c', 'C', 'Position', 1, ['1. C', '2. A', '3. B']),
            ('order-c', 'C', 'Last', 1, ['1. A', '2. B', '3. C']),
            ('order-c', 'C', 'Position', 3, ['1. A', '2. B', '3. C']),
            ('order-c', 'C', 'Position', 2, ['1. A', '2. C', '3. B']),
            ('order-b', 'B', 'Position', 1, ['1. B', '2. A', '3. C']),
            ('order-b', 'B', 'Last', 1, ['1. A', '2. C', '3. B']),
            ('order-b', 'B', 'Position', 3, ['1. A', '2. C', '3. B']),
        ]
        for prompt_id, name, mode, position, expected in changes:
            payload = self.prompt_edit_payload(
                prompt_id, 'Ordering', name, f'body {name}', mode, position)
            _requests, visible = self.run_prompt_order_flow(
                config.name, 'Ordering', payload, ('Other',))
            self.assertEqual(visible['Ordering'], expected)
            self.assertEqual(visible['Other'], ['1. X', '2. Y'])

        decoded_order = [
            (base64.b64decode(row.split('\t')[1]).decode(), row.split('\t')[0])
            for row in (store / 'custom-prompts.tsv').read_text().splitlines()
        ]
        self.assertEqual(decoded_order, [
            ('Ordering', 'order-a'), ('Ordering', 'order-c'),
            ('Ordering', 'order-b'), ('Other', 'other-x'), ('Other', 'other-y'),
        ])
        self.assertFalse((store / 'prompt-order.tsv').exists())

    def test_saving_legacy_prefixed_name_cleans_it_and_keeps_other_numeric_names(self):
        config = self.make_no_list_config()
        self.addCleanup(config.cleanup)
        store = Path(config.name) / 'prompt-picker'
        store.mkdir()
        records = [
            self.custom_record('legacy-name', 'Legacy Names', '2. Commit Changes', 'legacy body'),
            self.custom_record('numeric-name', 'Legacy Names', '2024 Roadmap', 'numeric body'),
        ]
        database = store / 'custom-prompts.tsv'
        database.write_text('\n'.join(records) + '\n')
        payload = self.prompt_edit_payload(
            'legacy-name', 'Legacy Names', 'Commit Changes', 'legacy body')

        _requests, visible = self.run_prompt_order_flow(
            config.name, 'Legacy Names', payload)
        self.assertEqual(visible['Legacy Names'], [
            '1. Commit Changes', '2. 2024 Roadmap',
        ])
        stored_names = {
            row.split('\t')[0]: base64.b64decode(row.split('\t')[2]).decode()
            for row in database.read_text().splitlines()
        }
        self.assertEqual(stored_names['legacy-name'], 'Commit Changes')
        self.assertEqual(stored_names['numeric-name'], '2024 Roadmap')

    def test_category_move_inserts_at_destination_position_and_preserves_source_siblings(self):
        config = self.make_no_list_config()
        self.addCleanup(config.cleanup)
        store = Path(config.name) / 'prompt-picker'
        store.mkdir()
        records = [
            self.custom_record('source-a', 'Ordering', 'A', 'body A'),
            self.custom_record('source-b', 'Ordering', 'B', 'body B'),
            self.custom_record('destination-x', 'Destination', 'X', 'body X'),
            self.custom_record('destination-y', 'Destination', 'Y', 'body Y'),
        ]
        (store / 'custom-prompts.tsv').write_text('\n'.join(records) + '\n')
        payload = self.prompt_edit_payload(
            'source-b', 'Destination', 'B', 'body B', 'Position', 2)

        _requests, visible = self.run_prompt_order_flow(
            config.name, 'Ordering', payload, ('Destination', 'Ordering'))
        self.assertEqual(visible['Destination'], ['1. X', '2. B', '3. Y'])
        self.assertEqual(visible['Ordering'], ['1. A'])

    def test_seeded_prompt_reorder_is_saved_in_the_unified_catalog(self):
        config = self.make_no_list_config()
        self.addCleanup(config.cleanup)
        store = Path(config.name) / 'prompt-picker'
        state = {'opened': False, 'edited': False, 'items': None}

        def choose(request_data, _index):
            title = self.menu_title(request_data)
            if title == 'No file list found:':
                return '1. Prompts'
            if title == 'Prompts:':
                if not state['opened']:
                    state['opened'] = True
                    return '1. Git'
                return None
            if title == '1. Git:':
                args = request_data['arguments']
                records = picker.decode_prompt_edit_records(
                    args[args.index('-prompt-edit-records') + 1])
                if not state['edited']:
                    record = next(item for item in records if item['id'] == 'git.switch_branch')
                    fields = (
                        'custom', record['id'], self.encoded(record['category']),
                        self.encoded(record['name']), record['targets'], record['target_source'],
                        record['references'], record['reference_source'], self.encoded(record['body']),
                        'Save', 'First', '1', record['requires_user_input'],
                        self.encoded(record['input_prompt_label']),
                        self.encoded(record['input_placeholder']), 'bottom',
                        'bottom', 'bottom', record['git_diff'],
                        record['git_status'], 'bottom',
                    )
                    state['edited'] = True
                    return '\x1cEDIT\x1c' + '\t'.join(fields)
                state['items'] = request_data['items']
            return None

        _requests, _process = self.run_picker(config.name, choose)
        self.assertEqual(state['items'][0], '1. Switch Branch')
        saved_text = (store / 'custom-prompts.tsv').read_text()
        seed_text = self.script.with_name('default-prompts.tsv').read_text()
        rows = catalog_prompt_rows(saved_text)
        self.assertEqual(rows[0][0], 'git.switch_branch')
        self.assertEqual(len(rows), len(catalog_prompt_rows(seed_text)))
        self.assertEqual([row for row in saved_text.splitlines() if row.startswith(('#GROUP\t', '#MEMBER\t'))],
                         [row for row in seed_text.splitlines() if row.startswith(('#GROUP\t', '#MEMBER\t'))])
        self.assertFalse((store / 'builtin-prompts.tsv').exists())
        self.assertFalse((store / 'builtin-overrides.tsv').exists())

    def test_seeded_prompt_edit_persists_runtime_metadata_in_custom_catalog(self):
        config = self.make_no_list_config()
        self.addCleanup(config.cleanup)
        state = {'loaded': None}
        fields = (
            'custom', 'git.switch_branch', self.encoded('1. Git'),
            self.encoded('Switch Branch'), 'No', '-', 'No', '-', self.encoded('Switch branches.'),
            'Save', 'First', '1', 'Yes', self.encoded('Branch context:'),
            self.encoded('{{BRANCH_CONTEXT}}'), 'top', 'top', 'bottom', 'No', 'No', 'bottom',
        )
        payload = '\x1cEDIT\x1c' + '\t'.join(fields)
        _requests, visible = self.run_prompt_order_flow(config.name, '1. Git', payload)
        database = Path(config.name) / 'prompt-picker' / 'custom-prompts.tsv'
        rows = [line.split('\t') for line in database.read_text().splitlines()]
        row = next(row for row in rows if row[0] == 'git.switch_branch')
        self.assertEqual(row[8], 'Yes')
        self.assertEqual(base64.b64decode(row[9]).decode(), 'Branch context:')
        self.assertEqual(base64.b64decode(row[10]).decode(), '{{BRANCH_CONTEXT}}')
        self.assertEqual(row[11:14], ['bottom', 'bottom', 'bottom'])
        self.assertEqual(base64.b64decode(row[7]).decode(), 'Switch branches.')
        self.assertEqual(visible['1. Git'][0], '1. Switch Branch')
        self.assertFalse((database.parent / 'builtin-overrides.tsv').exists())

    def test_legacy_prompt_rows_are_read_and_builtin_sidecars_are_ignored(self):
        config = self.make_no_list_config()
        self.addCleanup(config.cleanup)
        store = Path(config.name) / 'prompt-picker'
        store.mkdir()
        legacy = '\t'.join((
            'legacy-targets', self.encoded('2. AGENTS.md'), self.encoded('Legacy target prompt'),
            'Yes', '-', 'No', '-', self.encoded('target body'),
        ))
        (store / 'custom-prompts.tsv').write_text(legacy + '\n')
        (store / 'builtin-overrides.tsv').write_text(self.builtin_override(
            'agents.update', '2. AGENTS.md', 'Edited AGENTS', 'agents body') + '\n')
        state = {'records': None, 'opened': False}

        def choose(request_data, _index):
            title = self.menu_title(request_data)
            if title == 'No file list found:':
                return '1. Prompts'
            if title == 'Prompts:':
                if not state['opened']:
                    state['opened'] = True
                    return '2. AGENTS.md'
                return None
            if title == 'AGENTS.md:':
                args = request_data['arguments']
                state['records'] = picker.decode_prompt_edit_records(
                    args[args.index('-prompt-edit-records') + 1])
            return None

        self.run_picker(config.name, choose)
        self.assertEqual([record['id'] for record in state['records']], ['legacy-targets'])
        self.assertNotIn('target_placement', state['records'][0])
        self.assertNotIn('reference_placement', state['records'][0])

    def test_git_category_uses_seed_order_and_generates_selected_body(self):
        config = self.make_no_list_config()
        self.addCleanup(config.cleanup)

        def choose(request_data, _index):
            title = self.menu_title(request_data)
            if title == 'No file list found:':
                self.assertEqual(request_data['items'], ['1. Prompts'])
                return '1. Prompts'
            if title == 'Prompts:':
                categories = catalog_categories(self.script.with_name('default-prompts.tsv').read_text())
                self.assertEqual(request_data['items'][:-1], categories)
                return '1. Git'
            if title == '1. Git:':
                self.assertEqual(request_data['items'][:4], [
                    '1. Commit All Relevant Changes', '2. Commit Selected Files',
                    '3. Remove', '4. Rename',
                ])
                self.assertIn('-prompt-actions', request_data['arguments'])
                self.assertIn('-prompt-edit-records', request_data['arguments'])
                return '0'
            if title == 'Prompt action:':
                return 'Generate prompt'
            return None

        requests, process = self.run_picker(config.name, choose)
        rows = catalog_prompt_rows(self.script.with_name('default-prompts.tsv').read_text())
        selected = next(row for row in rows if base64.b64decode(row[2]).decode() ==
                        'Commit All Relevant Changes')
        self.assertEqual(process.stdout.strip(), base64.b64decode(selected[7]).decode().strip())
        self.assertFalse(any(self.menu_title(item) == 'Git Prompts:' for item in requests))

    def test_categories_share_indexed_catalog_dispatch(self):
        config = self.make_no_list_config()
        self.addCleanup(config.cleanup)
        store = Path(config.name) / 'prompt-picker'
        store.mkdir()
        categories = [('1. Git', '1. Git:'), ('2. AGENTS.md', 'AGENTS.md:'),
                      ('Custom', 'Custom:')]
        records = [self.custom_record('id-' + str(index), category, 'Same name',
                                      'distinct body ' + str(index))
                   for index, (category, _title) in enumerate(categories)]
        (store / 'custom-prompts.tsv').write_text('\n'.join(records) + '\n')
        for index, (category, page) in enumerate(categories):
            with self.subTest(category=category):
                def choose(request_data, _index):
                    title = self.menu_title(request_data)
                    if title == 'Prompts:':
                        return category
                    if title == page:
                        self.assertIn('-format', request_data['arguments'])
                        self.assertEqual(request_data['items'], ['1. Same name'])
                        return '0'
                    if title == 'Prompt action:':
                        return 'Generate prompt'
                    return None

                _requests, process = self.run_picker(config.name, choose)
                self.assertIn('distinct body ' + str(index), process.stdout)

    def test_seeded_git_branch_prompt_uses_its_saved_body(self):
        config = self.make_no_list_config()
        self.addCleanup(config.cleanup)
        rows = catalog_prompt_rows(self.script.with_name('default-prompts.tsv').read_text())
        git_rows = [row for row in rows if base64.b64decode(row[1]).decode() == '1. Git']
        branch_row = next(row for row in git_rows if row[0] == 'git.create_branch')
        expected = base64.b64decode(branch_row[7]).decode().replace(
            '{{USER_INPUT}}', 'feature/test-branch')

        def choose(request_data, _index):
            title = self.menu_title(request_data)
            if title == 'No file list found:':
                return '1. Prompts'
            if title == 'Prompts:':
                return '1. Git'
            if title == '1. Git:':
                return str(git_rows.index(branch_row))
            if title == 'Branch Name':
                return 'feature/test-branch'
            if title == 'Prompt action:':
                return 'Generate prompt'
            return None

        _requests, process = self.run_picker(config.name, choose)
        self.assertEqual(process.stdout.strip(), expected.strip())

    def test_filepath_category_follows_agents_and_keeps_its_action(self):
        config = self.make_no_list_config()
        self.addCleanup(config.cleanup)
        store = Path(config.name) / 'prompt-picker'
        store.mkdir(parents=True)
        records = [self.custom_record('agents-fixture', '2. AGENTS.md', 'Update', 'Update AGENTS.'),
                   self.custom_record('filepath-fixture', '3. FILEPATH.md', 'Create/Update', 'Update FILEPATH.')]
        (store / 'custom-prompts.tsv').write_text('\n'.join(records) + '\n')
        opened_filepath = False

        def choose(request_data, _index):
            nonlocal opened_filepath
            title = self.menu_title(request_data)
            if title == 'No file list found:':
                return '1. Prompts'
            if title == 'Prompts:':
                self.assertEqual(request_data['items'][:2], ['2. AGENTS.md', '3. FILEPATH.md'])
                if opened_filepath:
                    return None
                opened_filepath = True
                return '3. FILEPATH.md'
            if title == 'FILEPATH.md:':
                self.assertEqual(request_data['items'], ['1. Create/Update'])
                return None
            return None

        requests, _process = self.run_picker(config.name, choose)
        self.assertIn('FILEPATH.md:', [self.menu_title(item) for item in requests])

    def test_runtime_ignores_legacy_builtin_catalog_sidecars(self):
        config = self.make_no_list_config()
        self.addCleanup(config.cleanup)
        store = Path(config.name) / 'prompt-picker'
        store.mkdir()
        custom_db = store / 'custom-prompts.tsv'
        custom = self.custom_record(
            'custom-legacy-category', '2. AGENTS.md', 'Legacy Category Prompt', 'custom body')
        custom_db.write_text(custom + '\n')
        overrides = store / 'builtin-overrides.tsv'
        overrides.write_text(self.builtin_override(
            'agents.update', '2. AGENTS.md', 'Edited AGENTS', 'edited body') + '\n')

        state = {'items': None}
        def choose(request_data, _index):
            title = self.menu_title(request_data)
            if title == 'No file list found:':
                return '1. Prompts'
            if title == 'Prompts:':
                self.assertIn('2. AGENTS.md', request_data['items'])
                return '2. AGENTS.md' if state['items'] is None else None
            if title == 'AGENTS.md:':
                state['items'] = request_data['items']
            return None

        self.run_picker(config.name, choose)
        self.assertEqual(state['items'], ['1. Legacy Category Prompt'])
        self.assertEqual(custom_db.read_text(), custom + '\n')
        self.assertTrue(overrides.exists())
        self.assertFalse((store / 'builtin-prompts.tsv').exists())

    def test_custom_cancel_keeps_storage_unchanged(self):
        config = self.make_no_list_config()
        self.addCleanup(config.cleanup)
        db = Path(config.name) / 'prompt-picker' / 'custom-prompts.tsv'
        db.parent.mkdir()
        original = self.custom_record('custom-1', 'Test Category', 'Named Prompt', 'body') + '\n'
        db.write_text(original)
        state = {'opened': False}

        def choose(request_data, _index):
            title = self.menu_title(request_data)
            if title == 'No file list found:':
                return '1. Prompts'
            if title == 'Prompts:' and not state['opened']:
                state['opened'] = True
                return 'Test Category'
            if title == 'Test Category:':
                return None
            return None

        requests, _process = self.run_picker(config.name, choose)
        self.assertEqual(db.read_text(), original)
        submenu = next(item for item in requests
                       if self.menu_title(item) == 'Test Category:')
        self.assertIn('-prompt-actions', submenu['arguments'])
        self.assertEqual(submenu['items'], ['1. Named Prompt'])

    def test_add_prompt_to_existing_seeded_category_preserves_identity_and_fields(self):
        config = self.make_no_list_config()
        self.addCleanup(config.cleanup)
        store = Path(config.name) / 'prompt-picker'
        store.mkdir()
        db = store / 'custom-prompts.tsv'
        existing = self.custom_record(
            'existing-1', '2. AGENTS.md', 'Keep This Prompt', 'existing body')
        db.write_text(existing + '\n')
        body = 'Review the selected files.\nPreserve this second line and\tthis tab.'
        requests, process = self.run_add_prompt(
            config.name, placement='Existing Category', category='2. AGENTS.md',
            name='Added Review Prompt', body=body, targets='Yes', target_source='Both',
            references='Yes', reference_source='-', order_mode='Last')

        self.assertEqual(process.stdout, '')
        saved_records = [line.split('\t') for line in db.read_text().splitlines() if not line.startswith('#CATEGORY\t')]
        self.assertEqual(len(saved_records), 2)
        preserved = next(record for record in saved_records if record[0] == 'existing-1')
        self.assertEqual(base64.b64decode(preserved[2]).decode(), 'Keep This Prompt')
        self.assertEqual(base64.b64decode(preserved[7]).decode(), 'existing body')
        new_record = next(record for record in saved_records if record[0] != 'existing-1')
        self.assertEqual(base64.b64decode(new_record[1]).decode(), '2. AGENTS.md')
        self.assertEqual(base64.b64decode(new_record[2]).decode(), 'Added Review Prompt')
        self.assertEqual((new_record[3], new_record[4], new_record[5], new_record[6]),
                         ('Yes', '-', 'Yes', '-'))
        self.assertEqual(base64.b64decode(new_record[7]).decode(), body)
        titles = [self.menu_title(item) for item in requests]
        self.assertIn('Add Category', next(
            item['items'] for item in requests if self.menu_title(item) == 'Prompts:'))
        self.assertFalse(any(title in {
            'Category Placement:', 'Select Category:', 'Has Targets?:',
            'Has References?:', 'Prompt Body:', 'Order in Category:',
        } for title in titles))

        # The category remains one exact entry on the next menu request.
        def inspect_categories(request_data, _index):
            title = self.menu_title(request_data)
            if title == 'No file list found:':
                return '1. Prompts'
            return None

        followup, _process = self.run_picker(config.name, inspect_categories)
        prompt_categories = next(item['items'] for item in followup
                                 if self.menu_title(item) == 'Prompts:')
        self.assertEqual(prompt_categories.count('2. AGENTS.md'), 1)
        self.assertNotIn('Custom — 2. AGENTS.md', prompt_categories)

        self.assertEqual([row[0] for row in saved_records],
                         ['existing-1', new_record[0]])
        self.assertFalse((store / 'prompt-order.tsv').exists())

    def test_add_prompt_stores_runtime_input_defaults_and_loads_them_for_editing(self):
        config = self.make_no_list_config()
        self.addCleanup(config.cleanup)
        self.make_empty_prompt_catalog(config)
        requests, process = self.run_add_prompt(
            config.name, placement='New Category', category='Runtime Input',
            name='Task Prompt', body='Do {{USER_INPUT}}.', requires_user_input='Yes',
            input_prompt_label='', input_placeholder='', git_diff='Yes',
            git_status='Yes', git_status_placement='top', item_source='markdown',
            git_diff_placement='top', reference_item_source='git_changed')
        self.assertEqual(process.stdout, '')
        database = Path(config.name) / 'prompt-picker' / 'custom-prompts.tsv'
        fields = next(row for row in database.read_text().splitlines() if not row.startswith('#CATEGORY\t')).split('\t')
        self.assertEqual(len(fields), 27)
        self.assertEqual(fields[17:20], ['markdown', 'bottom', 'git_changed'])
        self.assertEqual(fields[8], 'Yes')
        self.assertEqual(fields[9], '-')
        self.assertEqual(base64.b64decode(fields[10]).decode(), '{{USER_INPUT}}')
        self.assertEqual(fields[11], 'bottom')
        self.assertEqual(fields[12:14], ['bottom', 'bottom'])
        self.assertEqual(fields[14], 'Yes')
        self.assertEqual(fields[15:17], ['Yes', 'bottom'])
        self.assertEqual(fields[17], 'markdown')
        self.assertEqual(fields[18], 'bottom')
        self.assertEqual(fields[22:27], ['default'] * 5)
        self.assertFalse(any(self.menu_title(item) == 'Requires custom text input at runtime? (Yes / No)'
                             for item in requests))

        def inspect_loaded_record(request_data, _index):
            title = self.menu_title(request_data)
            if title == 'Prompts:' and not state['opened']:
                state['opened'] = True
                return 'Runtime Input'
            if title == 'No file list found:':
                return '1. Prompts'
            return None

        state = {'opened': False}
        loaded_requests, _process = self.run_picker(config.name, inspect_loaded_record)
        submenu = next(item for item in loaded_requests
                       if self.menu_title(item) == 'Runtime Input:')
        encoded_records = submenu['arguments'][
            submenu['arguments'].index('-prompt-edit-records') + 1]
        loaded = picker.decode_prompt_edit_records(encoded_records)[0]
        self.assertEqual(loaded['requires_user_input'], 'Yes')
        self.assertEqual(loaded['input_prompt_label'], '')
        self.assertEqual(loaded['input_placeholder'], '{{USER_INPUT}}')
        self.assertNotIn('input_placement', loaded)
        self.assertEqual(loaded['git_diff'], 'Yes')
        self.assertEqual(loaded['git_status'], 'Yes')
        self.assertNotIn('git_status_placement', loaded)
        self.assertNotIn('git_diff_placement', loaded)
        self.assertEqual(loaded['item_source'], 'markdown')
        self.assertEqual(loaded['reference_item_source'], 'git_changed')
        self.assertEqual(loaded['target_label'], '')
        self.assertEqual(loaded['reference_label'], '')
        self.assertEqual([loaded[key] for key in (
            'target_format', 'reference_format', 'input_format',
            'git_diff_format', 'git_status_format')], ['default'] * 5)

    def test_content_formats_round_trip_through_add_edit_and_category_rename(self):
        config = self.make_no_list_config()
        self.addCleanup(config.cleanup)
        database = Path(config.name) / 'prompt-picker' / 'custom-prompts.tsv'
        self.make_empty_prompt_catalog(config)
        formats = ('backticks', 'double_quotes', 'single_quotes', 'raw',
                   'fenced_code_block')
        self.run_add_prompt(
            config.name, placement='New Category', category='Format Test',
            name='Wrapped Prompt', body='Review.', target_format=formats[0],
            reference_format=formats[1], input_format=formats[2],
            git_diff_format=formats[3], git_status_format=formats[4])
        row = next(line.split('\t') for line in database.read_text().splitlines()
                   if not line.startswith('#CATEGORY\t'))
        self.assertEqual(row[22:27], list(formats))

        edit_payload = self.prompt_edit_payload(
            row[0], 'Format Test', 'Wrapped Prompt', 'Review.',
            target_format='raw', reference_format='backticks',
            input_format='double_quotes', git_diff_format='single_quotes',
            git_status_format='fenced_code_block')
        self.run_prompt_order_flow(config.name, 'Format Test', edit_payload)
        edited = database.read_text().splitlines()
        updated = next(line.split('\t') for line in edited
                       if not line.startswith('#CATEGORY\t'))
        self.assertEqual(updated[22:27], [
            'raw', 'backticks', 'double_quotes', 'single_quotes', 'fenced_code_block'])

        # Category rename rewrites prompt rows and must retain every format field.
        rename = '\x1cCATEGORY_EDIT\x1c' + '\t'.join((
            self.encoded('Format Test'), self.encoded('Renamed Formats'), 'First', '1'))
        def rename_category(request_data, _index):
            title = self.menu_title(request_data)
            if title == 'No file list found:':
                return '1. Prompts'
            if title == 'Prompts:' and 'Format Test' in request_data['items']:
                return rename
            return None
        self.run_picker(config.name, rename_category)
        renamed = next(line.split('\t') for line in database.read_text().splitlines()
                       if not line.startswith('#CATEGORY\t'))
        self.assertEqual(renamed[22:27], updated[22:27])

    def test_input_source_mode_round_trips_through_create_and_edit(self):
        config = self.make_no_list_config()
        self.addCleanup(config.cleanup)
        self.make_empty_prompt_catalog(config)
        database = Path(config.name) / 'prompt-picker' / 'custom-prompts.tsv'
        self.run_add_prompt(config.name, placement='New Category', category='Input Modes',
                            requires_user_input='Yes', input_mode='source',
                            input_item_source='markdown')
        row = next(row for row in database.read_text().splitlines()
                   if not row.startswith('#')).split('\t')
        self.assertEqual(row[27:29], ['source', 'markdown'])
        payload = self.prompt_edit_payload(
            row[0], 'Input Modes', 'Added Prompt', 'Body', requires_user_input='Yes',
            input_mode='source_manual', input_item_source='git_branches')
        self.run_prompt_order_flow(config.name, 'Input Modes', payload)
        row = next(row for row in database.read_text().splitlines()
                   if not row.startswith('#')).split('\t')
        self.assertEqual(row[27:29], ['source_manual', 'git_branches'])
        state = {'seen': False}
        def inspect(request_data, _index):
            title = self.menu_title(request_data)
            if title == 'Prompts:' and not state['seen']:
                state['seen'] = True
                return 'Input Modes'
            if title == 'Input Modes:':
                args = request_data['arguments']
                record = picker.decode_prompt_edit_records(
                    args[args.index('-prompt-edit-records') + 1])[0]
                self.assertEqual((record['input_mode'], record['input_item_source']),
                                 ('source_manual', 'git_branches'))
            return None
        self.run_picker(config.name, inspect)

    def test_per_target_catalog_round_trip_and_disabled_dependencies(self):
        config = self.make_no_list_config()
        self.addCleanup(config.cleanup)
        self.make_empty_prompt_catalog(config)
        database = Path(config.name) / 'prompt-picker' / 'custom-prompts.tsv'
        self.run_add_prompt(config.name, placement='New Category', category='Pairs',
                            targets='Yes', requires_user_input='Yes', input_mode='manual',
                            per_target=True, mapping_operator='maps_to')
        row = next(line.split('\t') for line in database.read_text().splitlines()
                   if not line.startswith('#'))
        self.assertEqual(row[27:30], ['manual', 'tree', 'Yes'])
        self.assertEqual(row[30], 'maps_to')
        payload = self.prompt_edit_payload(
            row[0], 'Pairs', 'Added Prompt', 'Body', targets='Yes',
            requires_user_input='Yes', input_mode='manual') + '\t-\tYes\tsyncs_with'
        requests, _ = self.run_prompt_order_flow(config.name, 'Pairs', payload)
        for request in requests:
            args = request['arguments']
            if '-prompt-edit-records' in args:
                records = picker.decode_prompt_edit_records(args[args.index('-prompt-edit-records') + 1])
                if records:
                    self.assertEqual(records[0]['per_target_user_input'], 'Yes')
        row = next(line.split('\t') for line in database.read_text().splitlines()
                   if not line.startswith('#'))
        self.assertEqual(row[29], 'Yes')

        self.assertEqual(row[30], 'syncs_with')
        requests, _ = self.run_prompt_order_flow(config.name, 'Pairs', None)
        decoded = [picker.decode_prompt_edit_records(request['arguments'][
            request['arguments'].index('-prompt-edit-records') + 1])
            for request in requests if '-prompt-edit-records' in request['arguments']]
        self.assertTrue(any(records and records[0]['mapping_operator'] == 'syncs_with'
                            for records in decoded))
        rename = '\x1cCATEGORY_EDIT\x1c' + '\t'.join((
            self.encoded('Pairs'), self.encoded('Renamed Pairs'), 'First', '1'))
        def rename_category(request_data, _index):
            if self.menu_title(request_data) == 'Prompts:' and 'Pairs' in request_data['items']:
                return rename
            return None
        self.run_picker(config.name, rename_category)
        row = next(line.split('\t') for line in database.read_text().splitlines()
                   if not line.startswith('#'))
        self.assertEqual(row[29], 'Yes')
        self.assertEqual(row[30], 'syncs_with')
        payload = self.prompt_edit_payload(
            row[0], 'Renamed Pairs', 'Added Prompt', 'Body', targets='No',
            requires_user_input='Yes', input_mode='manual') + '\t-\tYes'
        self.run_prompt_order_flow(config.name, 'Renamed Pairs', payload)
        row = next(line.split('\t') for line in database.read_text().splitlines()
                   if not line.startswith('#'))
        self.assertLess(len(row), 30)
        payload = self.prompt_edit_payload(
            row[0], 'Renamed Pairs', 'Added Prompt', 'Body', targets='Yes',
            requires_user_input='No', input_mode='manual') + '\t-\tYes'
        self.run_prompt_order_flow(config.name, 'Renamed Pairs', payload)
        row = next(line.split('\t') for line in database.read_text().splitlines()
                   if not line.startswith('#'))
        self.assertLess(len(row), 30)

    def test_reference_mapping_catalog_round_trip_and_legacy_defaults(self):
        config = self.make_no_list_config()
        self.addCleanup(config.cleanup)
        self.make_empty_prompt_catalog(config)
        self.run_add_prompt(config.name, placement='New Category', category='Pairs',
                            targets='Yes', references='Yes')
        database = Path(config.name) / 'prompt-picker' / 'custom-prompts.tsv'
        row = next(line.split('\t') for line in database.read_text().splitlines()
                   if not line.startswith('#'))
        requests, _ = self.run_prompt_order_flow(config.name, 'Pairs', None)
        records = [picker.decode_prompt_edit_records(request['arguments'][
            request['arguments'].index('-prompt-edit-records') + 1])
            for request in requests if '-prompt-edit-records' in request['arguments']]
        record = next(items[0] for items in records if items)
        self.assertEqual((record['reference_per_target'], record['reference_mapping_operator']),
                         ('No', 'arrow'))
        payload = self.prompt_edit_payload(row[0], 'Pairs', 'Added Prompt', 'Body',
                                           targets='Yes', references='Yes', input_mode='manual')
        self.run_prompt_order_flow(config.name, 'Pairs', payload + '\t-\tNo\tarrow\tYes\tbased_on')
        row = next(line.split('\t') for line in database.read_text().splitlines()
                   if not line.startswith('#'))
        self.assertEqual(row[31:33], ['Yes', 'based_on'])
        requests, _ = self.run_prompt_order_flow(config.name, 'Pairs', None)
        records = [picker.decode_prompt_edit_records(request['arguments'][
            request['arguments'].index('-prompt-edit-records') + 1])
            for request in requests if '-prompt-edit-records' in request['arguments']]
        record = next(items[0] for items in records if items)
        self.assertEqual((record['reference_per_target'], record['reference_mapping_operator']),
                         ('Yes', 'based_on'))

    def test_optional_flags_survive_edit_reload_and_category_rename(self):
        config = self.make_no_list_config()
        self.addCleanup(config.cleanup)
        self.make_empty_prompt_catalog(config)
        self.run_add_prompt(config.name, placement='New Category', category='Optional',
                            targets='Yes', references='Yes', requires_user_input='Yes')
        database = Path(config.name) / 'prompt-picker' / 'custom-prompts.tsv'
        row = next(line.split('\t') for line in database.read_text().splitlines()
                   if not line.startswith('#'))
        requests, _ = self.run_prompt_order_flow(config.name, 'Optional', None)
        records = [picker.decode_prompt_edit_records(request['arguments'][
            request['arguments'].index('-prompt-edit-records') + 1])
            for request in requests if '-prompt-edit-records' in request['arguments']]
        record = next(items[0] for items in records if items)
        keys = ('target_optional', 'reference_optional', 'input_optional',
                'git_diff_optional', 'git_status_optional')
        self.assertEqual([record[key] for key in keys], ['No'] * 5)
        payload = self.prompt_edit_payload(row[0], 'Optional', 'Added Prompt', 'Body',
                                           targets='Yes', references='Yes',
                                           requires_user_input='Yes', input_mode='manual',
                                           git_diff='Yes', git_status='Yes')
        flags = 'Yes,Yes,Yes,Yes,Yes'
        self.run_prompt_order_flow(config.name, 'Optional',
                                   payload + '\t-\tNo\tarrow\tNo\tarrow\t' + flags)
        row = next(line.split('\t') for line in database.read_text().splitlines()
                   if not line.startswith('#'))
        self.assertEqual(row[33], flags)
        requests, _ = self.run_prompt_order_flow(config.name, 'Optional', None)
        records = [picker.decode_prompt_edit_records(request['arguments'][
            request['arguments'].index('-prompt-edit-records') + 1])
            for request in requests if '-prompt-edit-records' in request['arguments']]
        record = next(items[0] for items in records if items)
        self.assertEqual([record[key] for key in keys], flags.split(','))
        rename = '\x1cCATEGORY_EDIT\x1c' + '\t'.join((
            self.encoded('Optional'), self.encoded('Renamed'), 'First', '1'))
        self.run_picker(config.name, lambda request, _index:
                        rename if self.menu_title(request) == 'Prompts:' and
                        'Optional' in request['items'] else None)
        row = next(line.split('\t') for line in database.read_text().splitlines()
                   if not line.startswith('#'))
        self.assertEqual(row[33], flags)

    def test_multi_mapping_settings_survive_add_and_edit(self):
        config = self.make_no_list_config()
        self.addCleanup(config.cleanup)
        self.make_empty_prompt_catalog(config)
        self.run_add_prompt(config.name, placement='New Category', category='Pairs',
                            targets='Yes', references='Yes', requires_user_input='Yes',
                            per_target='Multi', reference_per_target='Multi')
        database = Path(config.name) / 'prompt-picker' / 'custom-prompts.tsv'
        row = next(line.split('\t') for line in database.read_text().splitlines()
                   if not line.startswith('#'))
        self.assertEqual((row[29], row[31]), ('Multi', 'Multi'))
        payload = self.prompt_edit_payload(row[0], 'Pairs', 'Added Prompt', 'Body',
                                           targets='Yes', references='Yes',
                                           requires_user_input='Yes', input_mode='manual')
        self.run_prompt_order_flow(config.name, 'Pairs',
                                   payload + '\t-\tMulti\tmaps_to\tMulti\tbased_on')
        row = next(line.split('\t') for line in database.read_text().splitlines()
                   if not line.startswith('#'))
        self.assertEqual(row[29:33], ['Multi', 'maps_to', 'Multi', 'based_on'])
        requests, _ = self.run_prompt_order_flow(config.name, 'Pairs', None)
        records = [picker.decode_prompt_edit_records(request['arguments'][
            request['arguments'].index('-prompt-edit-records') + 1])
            for request in requests if '-prompt-edit-records' in request['arguments']]
        record = next(items[0] for items in records if items)
        self.assertEqual((record['per_target_user_input'], record['reference_per_target']),
                         ('Multi', 'Multi'))

    def test_add_prompt_saves_both_per_target_mapping_options(self):
        config = self.make_no_list_config()
        self.addCleanup(config.cleanup)
        self.make_empty_prompt_catalog(config)
        self.run_add_prompt(config.name, placement='New Category', category='Pairs',
                            targets='Yes', references='Yes', requires_user_input='Yes',
                            per_target=True, mapping_operator='maps_to',
                            reference_per_target=True, reference_mapping_operator='based_on')
        database = Path(config.name) / 'prompt-picker' / 'custom-prompts.tsv'
        row = next(line.split('\t') for line in database.read_text().splitlines()
                   if not line.startswith('#'))
        self.assertEqual(row[27:33], ['manual', 'tree', 'Yes', 'maps_to', 'Yes', 'based_on'])
        requests, _ = self.run_prompt_order_flow(config.name, 'Pairs', None)
        records = [picker.decode_prompt_edit_records(request['arguments'][
            request['arguments'].index('-prompt-edit-records') + 1])
            for request in requests if '-prompt-edit-records' in request['arguments']]
        record = next(items[0] for items in records if items)
        _, preview = prompt_assembly.sample_assembly('{{PER_TARGET_INPUT_MAPPING}} {{PER_TARGET_REFERENCE_MAPPING}}', record)
        self.assertIn('item1 maps to sample_val_1', preview)
        self.assertIn('item1 based on reference1', preview)

    def test_seed_rename_opts_in_to_per_target_input(self):
        rows = catalog_prompt_rows(self.script.with_name('default-prompts.tsv').read_text())
        rename = next(row for row in rows if row[0] == 'git.rename')
        self.assertEqual(rename[29], 'Yes')
        body = base64.b64decode(rename[7]).decode()
        self.assertEqual(body.count('{{PER_TARGET_INPUT_MAPPING}}'), 1)
        self.assertIn('\n{{PER_TARGET_INPUT_MAPPING}}\n', body)
        pairs = '\n'.join(prompt_assembly.format_input_pair(
            target, value, 'backticks', 'New Name') for target, value in
            (('first.py', 'one.py'), ('second.py', 'two.py')))
        assembled = prompt_assembly.assemble_prompt(
            body, requires_user_input=True, input_mapping=pairs)
        self.assertIn('- first.py -> `one.py`\n- second.py -> `two.py`', assembled)
        self.assertNotIn('{{PER_TARGET_INPUT_MAPPING}}', assembled)

    def test_sync_preserves_per_target_catalog_flag(self):
        with tempfile.TemporaryDirectory(prefix='picker-pair-sync-') as directory:
            root = Path(directory)
            script = root / 'prompt_picker.sh'
            shutil.copyfile(self.script, script)
            shutil.copyfile(self.script.with_name('prompt_assembly.py'), root / 'prompt_assembly.py')
            shutil.copyfile(self.script.with_name('prompt_groups.py'), root / 'prompt_groups.py')
            store = root / 'config' / 'prompt-picker'
            store.mkdir(parents=True)
            row = next(row for row in catalog_prompt_rows(
                self.script.with_name('default-prompts.tsv').read_text()) if row[0] == 'git.rename')
            catalog = '\t'.join(row) + '\n'
            (store / 'custom-prompts.tsv').write_text(catalog)
            environment = os.environ.copy()
            environment['XDG_CONFIG_HOME'] = str(root / 'config')
            result = subprocess.run(['bash', str(script), '--sync-default-prompts'], cwd=root,
                                    env=environment, capture_output=True, text=True)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual((root / 'default-prompts.tsv').read_text(), catalog)

    def test_legacy_catalog_row_defaults_all_content_formats_without_rewrite(self):
        config = self.make_no_list_config()
        self.addCleanup(config.cleanup)
        database = Path(config.name) / 'prompt-picker' / 'custom-prompts.tsv'
        database.parent.mkdir()
        legacy = self.custom_record('legacy-format', 'Legacy', 'Plain Prompt', 'Review.')
        database.write_text(legacy + '\n')
        state = {'record': None, 'opened': False}

        def inspect(request_data, _index):
            title = self.menu_title(request_data)
            if title == 'No file list found:':
                return '1. Prompts'
            if title == 'Prompts:' and not state['opened']:
                state['opened'] = True
                return 'Legacy'
            if title == 'Legacy:':
                args = request_data['arguments']
                records = picker.decode_prompt_edit_records(
                    args[args.index('-prompt-edit-records') + 1])
                state['record'] = records[0]
            return None

        self.run_picker(config.name, inspect)
        self.assertEqual([state['record'][key] for key in (
            'target_format', 'reference_format', 'input_format',
            'git_diff_format', 'git_status_format')], ['default'] * 5)
        self.assertEqual(state['record']['per_target_user_input'], 'No')
        self.assertEqual(database.read_text(), legacy + '\n')

    def test_target_and_reference_labels_round_trip_through_catalog(self):
        config = self.make_no_list_config()
        self.addCleanup(config.cleanup)
        self.make_empty_prompt_catalog(config)
        self.run_add_prompt(
            config.name, placement='New Category', category='Labeled',
            name='Named Context', targets='Yes', references='Yes',
            target_source='-', reference_source='-',
            requires_user_input='Yes', input_prompt_label='Custom input:',
            target_label='Changed file:', reference_label='Read-only guide:')
        database = Path(config.name) / 'prompt-picker' / 'custom-prompts.tsv'
        fields = next(row for row in database.read_text().splitlines() if not row.startswith('#CATEGORY\t')).split('\t')
        self.assertEqual(len(fields), 27)
        self.assertEqual(base64.b64decode(fields[9]).decode(), 'Custom input:')
        self.assertEqual(base64.b64decode(fields[20]).decode(), 'Changed file:')
        self.assertEqual(base64.b64decode(fields[21]).decode(), 'Read-only guide:')

        state = {'opened': False, 'record': None}

        def inspect_reopened(request_data, _index):
            title = self.menu_title(request_data)
            if title == 'Prompts:' and not state['opened']:
                state['opened'] = True
                return 'Labeled'
            if title == 'Labeled:':
                args = request_data['arguments']
                state['record'] = picker.decode_prompt_edit_records(
                    args[args.index('-prompt-edit-records') + 1])[0]
            return None

        self.run_picker(config.name, inspect_reopened)
        self.assertEqual(state['record']['target_label'], 'Changed file:')
        self.assertEqual(state['record']['reference_label'], 'Read-only guide:')
        self.assertEqual(state['record']['input_prompt_label'], 'Custom input:')

        packed_fields = [
            '1', 'custom', fields[0], 'Labeled', 'Named Context',
            'Yes', '-', 'Yes', '-', 'Body', 'No', 'Labeled', 'Named Context',
            'Yes', '-', 'Yes', '-', 'Body', '1', 'No', 'Enter your input:',
            '{{USER_INPUT}}', 'No', 'Enter your input:', '{{USER_INPUT}}',
            'bottom', 'bottom', 'top', 'bottom', 'top', 'bottom', 'No', 'No',
            'No', 'No', 'bottom', 'bottom', 'tree', 'bottom', 'tree',
            'Changed file:', 'Read-only guide:',
        ]
        packed = base64.b64encode(('\0'.join(packed_fields) + '\0').encode()).decode()
        loaded = picker.decode_prompt_edit_records('v10:' + packed)[0]
        self.assertEqual(loaded['target_label'], 'Changed file:')
        self.assertEqual(loaded['reference_label'], 'Read-only guide:')

    def test_legacy_custom_prompt_without_git_status_fields_loads_disabled(self):
        config = self.make_no_list_config()
        self.addCleanup(config.cleanup)
        database = Path(config.name) / 'prompt-picker' / 'custom-prompts.tsv'
        database.parent.mkdir()
        legacy = '\t'.join((
            'legacy-status', self.encoded('Legacy Git'), self.encoded('Old Prompt'),
            'No', '-', 'No', '-', self.encoded('Review changes.'), 'No',
            self.encoded('Enter your input:'), self.encoded('{{USER_INPUT}}'),
            'bottom', 'bottom', 'bottom', 'No',
        ))
        database.write_text(legacy + '\n')
        state = {'opened': False, 'record': None}

        def inspect(request_data, _index):
            title = self.menu_title(request_data)
            if title == 'No file list found:':
                return '1. Prompts'
            if title == 'Prompts:' and not state['opened']:
                state['opened'] = True
                return 'Legacy Git'
            if title == 'Legacy Git:':
                args = request_data['arguments']
                rows = picker.decode_prompt_edit_records(
                    args[args.index('-prompt-edit-records') + 1])
                state['record'] = rows[0]
            return None

        self.run_picker(config.name, inspect)
        self.assertEqual(state['record']['git_status'], 'No')
        self.assertNotIn('git_status_placement', state['record'])
        self.assertEqual(state['record']['target_label'], '')
        self.assertEqual(state['record']['reference_label'], '')
        self.assertEqual(database.read_text(), legacy + '\n')

    def test_add_prompt_then_run_git_diff_from_category(self):
        for body in ('Review {{GIT_DIFF}} now.', 'Review the changes.'):
            for clean in (False, True):
                with self.subTest(body=body, clean=clean), tempfile.TemporaryDirectory() as directory:
                    root = Path(directory)
                    project = root / 'project'
                    project.mkdir()
                    for args in (('init', '-q'), ('config', 'user.email', 'test@example.invalid'),
                                 ('config', 'user.name', 'Test')):
                        subprocess.run(['git', *args], cwd=project, check=True)
                    tracked = project / 'tracked.txt'
                    tracked.write_text('before\n')
                    subprocess.run(['git', 'add', 'tracked.txt'], cwd=project, check=True)
                    subprocess.run(['git', 'commit', '-qm', 'initial'], cwd=project, check=True)
                    if not clean:
                        tracked.write_text('after\n')
                    payload = picker.prompt_creation_action_payload([
                        '1. Git', 'Created Diff', 'No', '-', 'No', '-', body,
                        'Last', 1, 'No', 'Enter your input:', '{{USER_INPUT}}',
                        'top', 'top', 'top', 'Yes',
                    ])
                    state = {'created': False, 'selected': False, 'reopened': False}

                    def choose(request_data, _index):
                        title = self.menu_title(request_data)
                        if title == 'Prompts:':
                            if not state['created']:
                                state['created'] = True
                                return payload
                            return '1. Git' if not state['selected'] else None
                        if title == '1. Git:':
                            if state['selected']:
                                state['reopened'] = True
                                return None
                            args = request_data['arguments']
                            records = picker.decode_prompt_edit_records(
                                args[args.index('-prompt-edit-records') + 1])
                            record = next(item for item in records if item['name'] == 'Created Diff')
                            self.assertEqual(record['git_diff'], 'Yes')
                            self.assertEqual(record['body'], body)
                            state['selected'] = True
                            return str(record['row'])
                        if title == 'No current git diff:':
                            return 'Cancel'
                        if title == 'Prompt action:':
                            return 'Generate prompt'
                        return None

                    requests, process = self.run_picker(root / 'config', choose, project)
                    titles = [self.menu_title(item) for item in requests]
                    if clean:
                        self.assertTrue(state['reopened'])
                        self.assertIn('No current git diff:', titles)
                        self.assertNotIn('Prompt action:', titles)
                        self.assertEqual(process.stdout, '')
                    elif '{{GIT_DIFF}}' in body:
                        self.assertNotIn('No current git diff:', titles)
                        self.assertIn('+after', process.stdout)
                        self.assertNotIn('{{GIT_DIFF}}', process.stdout)
                        self.assertEqual(process.stdout.count('## Git Diff'), 1)
                    else:
                        self.assertNotIn('No current git diff:', titles)
                        self.assertEqual(process.stdout.strip(), body)

    def test_add_prompt_persists_structure_input_body_and_order_after_preview_step(self):
        config = self.make_no_list_config()
        self.addCleanup(config.cleanup)
        self.make_empty_prompt_catalog(config)
        requests, process = self.run_add_prompt(
            config.name, placement='New Category', category='Complete Prompt',
            name='Review Change', body='Review {{DETAILS}}.', targets='Yes',
            target_source='Both', references='Yes',
            reference_source='Theory_Guide_Sections.md', order_mode='Last',
            requires_user_input='Yes', input_prompt_label='Change details:',
            input_placeholder='{{DETAILS}}', input_placement='top',
            target_placement='top', source_placement='bottom')
        self.assertEqual(process.stdout, '')
        titles = [self.menu_title(item) for item in requests]
        self.assertFalse(any(title in {
            'Category Placement:', 'Prompt Name:', 'Has Targets?:',
            'Requires custom text input at runtime? (Yes / No)', 'Prompt Body:',
        } for title in titles))
        database = Path(config.name) / 'prompt-picker' / 'custom-prompts.tsv'
        fields = next(row for row in database.read_text().splitlines() if not row.startswith('#CATEGORY\t')).split('\t')
        self.assertEqual((fields[3], fields[4], fields[5], fields[6], fields[8]),
                         ('Yes', '-', 'Yes', '-', 'Yes'))
        self.assertEqual(base64.b64decode(fields[2]).decode(), 'Review Change')
        self.assertEqual(base64.b64decode(fields[7]).decode(), 'Review {{DETAILS}}.')
        self.assertEqual(base64.b64decode(fields[9]).decode(), 'Change details:')
        self.assertEqual(base64.b64decode(fields[10]).decode(), '{{DETAILS}}')
        self.assertEqual(fields[11], 'bottom')
        self.assertEqual(fields[12:14], ['bottom', 'bottom'])
        self.assertFalse((Path(config.name) / 'prompt-picker' / 'prompt-order.tsv').exists())

        loaded_state = {'opened': False, 'record': None}

        def inspect_saved_placements(request_data, _index):
            title = self.menu_title(request_data)
            if title == 'No file list found:':
                return '1. Prompts'
            if title == 'Prompts:' and not loaded_state['opened']:
                loaded_state['opened'] = True
                return 'Complete Prompt'
            if title == 'Complete Prompt:':
                args = request_data['arguments']
                records = picker.decode_prompt_edit_records(
                    args[args.index('-prompt-edit-records') + 1])
                loaded_state['record'] = next(
                    record for record in records if record['name'] == 'Review Change')
            return None

        self.run_picker(config.name, inspect_saved_placements)
        self.assertNotIn('target_placement', loaded_state['record'])
        self.assertNotIn('source_placement', loaded_state['record'])

    def test_add_prompt_order_first_last_and_position_preserve_other_categories(self):
        changes = (
            ('First', '1', ['added', 'order-b', 'order-a']),
            ('Last', '1', ['order-b', 'order-a', 'added']),
            ('Position', '2', ['order-b', 'added', 'order-a']),
        )
        for mode, position, expected in changes:
            with self.subTest(mode=mode, position=position):
                config = self.make_no_list_config()
                self.addCleanup(config.cleanup)
                store = Path(config.name) / 'prompt-picker'
                store.mkdir()
                records = [
                    self.custom_record('order-b', 'Ordering', 'B', 'body B'),
                    self.custom_record('order-a', 'Ordering', 'A', 'body A'),
                    self.custom_record('other-y', 'Other', 'Y', 'body Y'),
                    self.custom_record('other-x', 'Other', 'X', 'body X'),
                ]
                (store / 'custom-prompts.tsv').write_text('\n'.join(records) + '\n')

                requests, _process = self.run_add_prompt(
                    config.name, placement='Existing Category', category='Ordering',
                    name='Added', body='added body', order_mode=mode, position=position)

                stored = [line.split('\t') for line in
                          (store / 'custom-prompts.tsv').read_text().splitlines() if not line.startswith('#CATEGORY\t')]
                added_id = next(row[0] for row in stored
                                if base64.b64decode(row[2]).decode() == 'Added')
                decoded = [(base64.b64decode(row.split('\t')[1]).decode(),
                            row.split('\t')[0])
                           for row in (store / 'custom-prompts.tsv').read_text().splitlines() if not row.startswith('#CATEGORY\t')]
                target_order = [prompt_id for category, prompt_id in decoded
                                if category == 'Ordering']
                self.assertEqual(target_order, [added_id if item == 'added' else item
                                                for item in expected])
                self.assertEqual(len(target_order), len(set(target_order)))
                self.assertEqual([row for row in decoded if row[0] == 'Other'], [
                    ('Other', 'other-y'), ('Other', 'other-x'),
                ])
                self.assertFalse((store / 'prompt-order.tsv').exists())
                _requests, visible = self.run_prompt_order_flow(
                    config.name, 'Ordering', None, ('Other',))
                expected_names = {
                    'order-a': 'A', 'order-b': 'B', added_id: 'Added',
                }
                self.assertEqual(visible['Ordering'], [
                    f'{index}. {expected_names[prompt_id]}'
                    for index, prompt_id in enumerate(target_order, 1)
                ])
                self.assertEqual(visible['Other'], ['1. Y', '2. X'])

    def test_add_prompt_from_category_saves_prompt_and_category_order(self):
        config = self.make_no_list_config()
        self.addCleanup(config.cleanup)
        self.make_empty_prompt_catalog(config)
        requests, _process = self.run_add_prompt(
            config.name, placement='New Category', category='Created Category',
            name='New Category Prompt', body='new category body', order_mode='First')

        stored = [line.split('\t') for line in
                  (Path(config.name) / 'prompt-picker' / 'custom-prompts.tsv').read_text().splitlines() if not line.startswith('#CATEGORY\t')]
        self.assertEqual(len(stored), 1)
        self.assertEqual(base64.b64decode(stored[0][1]).decode(), 'Created Category')
        self.assertEqual(base64.b64decode(stored[0][2]).decode(), 'New Category Prompt')
        self.assertFalse((Path(config.name) / 'prompt-picker' / 'prompt-order.tsv').exists())
        catalog = (Path(config.name) / 'prompt-picker' / 'custom-prompts.tsv').read_text()
        self.assertIn('#CATEGORY\t' + self.encoded('Created Category'), catalog.splitlines())
        category_menu = [item for item in requests if self.menu_title(item) == 'Prompts:'][-1]
        self.assertIn('Created Category', category_menu['items'])

    def test_add_category_saves_requested_name_and_position_and_survives_restart(self):
        config = self.make_no_list_config()
        self.addCleanup(config.cleanup)
        store = Path(config.name) / 'prompt-picker'
        store.mkdir()
        categories = ('Category Alpha', 'Category Beta')
        (store / 'custom-prompts.tsv').write_text('\n'.join(
            self.custom_record(f'category-{index}', category, f'Prompt {index}', 'body')
            for index, category in enumerate(categories)) + '\n')
        (store / 'category-order.tsv').write_text(''.join(
            self.encoded(category) + '\n' for category in categories))

        requests, process, visible = self.run_add_category(
            config.name, 'Created Empty Category', 'Position', 2)
        self.assertEqual(process.stdout, '')
        self.assertEqual(visible[:3], [
            'Category Alpha', 'Created Empty Category', 'Category Beta'])
        saved_order = [base64.b64decode(row.split('\t')[1]).decode() for row in
                       (store / 'custom-prompts.tsv').read_text().splitlines() if row.startswith('#CATEGORY\t')]
        self.assertEqual(saved_order[:3], [
            'Category Alpha', 'Created Empty Category', 'Category Beta'])
        prompts_request = next(
            item for item in requests
            if self.menu_title(item) == 'Prompts:' and
            'Created Empty Category' in item['items'])
        args = prompts_request['arguments']
        descriptors = picker.decode_category_edit_records(
            args[args.index('-category-edit-records') + 1])
        empty_category = next(
            item for item in descriptors if item['category'] == 'Created Empty Category')
        self.assertEqual(empty_category['prompt_count'], 0)
        self.assertEqual(prompts_request['items'][empty_category['row']],
                         'Created Empty Category')
        stored_prompts = [row for row in (store / 'custom-prompts.tsv').read_text().splitlines() if not row.startswith('#CATEGORY\t')]
        self.assertEqual(len(stored_prompts), 2)
        self.assertNotIn(self.encoded('Created Empty Category'),
                         [row.split('\t')[1] for row in stored_prompts])

        def inspect_saved_categories(request_data, _index):
            if self.menu_title(request_data) == 'No file list found:':
                return '1. Prompts'
            return None

        loaded_requests, _process = self.run_picker(config.name, inspect_saved_categories)
        reloaded = next(item['items'] for item in loaded_requests
                        if self.menu_title(item) == 'Prompts:')
        self.assertEqual(reloaded[:3], [
            'Category Alpha', 'Created Empty Category', 'Category Beta'])

    def test_prompts_menu_replaces_standalone_add_prompt_with_add_category(self):
        config = self.make_no_list_config()
        self.addCleanup(config.cleanup)

        def choose(request_data, _index):
            if self.menu_title(request_data) == 'No file list found:':
                return '1. Prompts'
            return None

        requests, process = self.run_picker(config.name, choose)
        self.assertEqual(process.stdout, '')
        prompts = next(item for item in requests if self.menu_title(item) == 'Prompts:')
        self.assertEqual(prompts['items'][-1], 'Add Category')
        self.assertNotIn('Add Prompt', prompts['items'])
        self.assertFalse(any(self.menu_title(item) in {
            'Category Placement:', 'Category Name:', 'Prompt Name:', 'Prompt Body:',
        } for item in requests))

    def test_custom_edit_replaces_only_the_record_with_its_stable_id(self):
        config = self.make_no_list_config()
        self.addCleanup(config.cleanup)
        db = Path(config.name) / 'prompt-picker' / 'custom-prompts.tsv'
        db.parent.mkdir()
        first = self.custom_record('custom-1', 'Test Category', 'First Prompt', 'first body')
        sibling = self.custom_record('custom-2', 'Test Category', 'Sibling Prompt', 'sibling body')
        db.write_text(first + '\n' + sibling + '\n')
        state = {'edited': False, 'opened': False}
        # The ID follows the kind in the editor response; use the wire format
        # emitted by the GTK Edit dialog so this exercises the persistence path.
        edited = '\x1cEDIT\x1c' + '\t'.join((
            'custom', 'custom-1', self.encoded('Test Category'),
            self.encoded('Renamed Prompt'), 'No', '-', 'No', '-',
            self.encoded('updated body'), 'Save', 'Position', '1'))

        def choose(request_data, _index):
            title = self.menu_title(request_data)
            if title == 'No file list found:':
                return '1. Prompts'
            if (title == 'Prompts:' and 'Test Category' in request_data['items'] and
                    not state['opened']):
                state['opened'] = True
                return 'Test Category'
            if title == 'Test Category:' and not state['edited']:
                state['edited'] = True
                return edited
            return None

        requests, _process = self.run_picker(config.name, choose)
        menus = [item for item in requests if self.menu_title(item) == 'Test Category:']
        self.assertEqual(len(menus), 2)
        self.assertEqual(menus[-1]['items'], ['1. Renamed Prompt', '2. Sibling Prompt'])
        updated = self.custom_record(
            'custom-1', 'Test Category', 'Renamed Prompt', 'updated body')
        updated_fields = updated.split('\t')
        updated_fields[9] = '-'
        updated = '\t'.join(updated_fields)
        self.assertCountEqual(db.read_text().splitlines(), [
            self.canonical_custom_row(updated), self.canonical_custom_row(sibling)])

    def test_custom_edit_persists_runtime_input_metadata(self):
        config = self.make_no_list_config()
        self.addCleanup(config.cleanup)
        db = Path(config.name) / 'prompt-picker' / 'custom-prompts.tsv'
        db.parent.mkdir()
        db.write_text(self.custom_record(
            'custom-runtime', 'Runtime Input', 'Task Prompt', 'Do {{TASK}}.') + '\n')
        payload = self.prompt_edit_payload(
            'custom-runtime', 'Runtime Input', 'Task Prompt', 'Do {{TASK}}.',
            requires_user_input='Yes', input_prompt_label='Describe the task:',
            input_placeholder='{{TASK}}', input_placement='top',
            target_placement='top', source_placement='bottom', git_diff='Yes',
            git_status='Yes', git_status_placement='top', item_source='git_changed',
            git_diff_placement='top', reference_item_source='markdown')

        requests, _visible = self.run_prompt_order_flow(
            config.name, 'Runtime Input', payload)

        row = db.read_text().strip().split('\t')
        self.assertEqual(row[8], 'Yes')
        self.assertEqual(base64.b64decode(row[9]).decode(), 'Describe the task:')
        self.assertEqual(base64.b64decode(row[10]).decode(), '{{TASK}}')
        self.assertEqual(row[11], 'bottom')
        self.assertEqual(row[12:14], ['bottom', 'bottom'])
        self.assertEqual(row[14], 'Yes')
        self.assertEqual(row[15:17], ['Yes', 'bottom'])
        self.assertEqual(row[17:20], ['git_changed', 'bottom', 'markdown'])
        self.assertEqual(row[18], 'bottom')
        submenu = [item for item in requests
                   if self.menu_title(item) == 'Runtime Input:'][-1]
        records = picker.decode_prompt_edit_records(
            submenu['arguments'][submenu['arguments'].index('-prompt-edit-records') + 1])
        self.assertEqual(records[0]['git_status'], 'Yes')
        self.assertNotIn('git_status_placement', records[0])
        self.assertEqual(records[0]['reference_item_source'], 'markdown')
        self.assertNotIn('git_diff_placement', records[0])

    def test_custom_catalog_load_and_edit_preserve_git_branches_item_source(self):
        config = self.make_no_list_config()
        self.addCleanup(config.cleanup)
        db = Path(config.name) / 'prompt-picker' / 'custom-prompts.tsv'
        db.parent.mkdir()
        db.write_text(self.custom_record(
            'custom-branches', 'Branch Source', 'Branch Prompt',
            'Review {{TARGET_ITEMS}}') + '\tgit_branches\n')
        payload = self.prompt_edit_payload(
            'custom-branches', 'Branch Source', 'Branch Prompt',
            'Review {{TARGET_ITEMS}}', item_source='git_branches')

        requests, _visible = self.run_prompt_order_flow(
            config.name, 'Branch Source', payload)

        row = db.read_text().strip().split('\t')
        self.assertEqual(row[17], 'git_branches')
        submenu = [item for item in requests
                   if self.menu_title(item) == 'Branch Source:'][-1]
        records = picker.decode_prompt_edit_records(
            submenu['arguments'][submenu['arguments'].index('-prompt-edit-records') + 1])
        self.assertEqual(records[0]['item_source'], 'git_branches')
        self.assertEqual(records[0]['reference_item_source'], 'git_branches')
        self.assertNotIn('git_diff_placement', records[0])

    def test_custom_edit_can_disable_a_previously_enabled_git_diff_setting(self):
        config = self.make_no_list_config()
        self.addCleanup(config.cleanup)
        db = Path(config.name) / 'prompt-picker' / 'custom-prompts.tsv'
        db.parent.mkdir()
        enabled_fields = self.custom_record(
            'toggle-git-diff', 'Git Diff Tests', 'Toggle Prompt',
            'Review {{GIT_DIFF}}').split('\t')
        enabled_fields[14] = 'Yes'
        enabled = '\t'.join(enabled_fields)
        db.write_text(enabled + '\n')
        payload = self.prompt_edit_payload(
            'toggle-git-diff', 'Git Diff Tests', 'Toggle Prompt',
            'Review {{GIT_DIFF}}', git_diff='No')

        requests, _visible = self.run_prompt_order_flow(
            config.name, 'Git Diff Tests', payload)

        row = db.read_text().strip().split('\t')
        self.assertEqual(row[14], 'No')
        submenu = [item for item in requests
                   if self.menu_title(item) == 'Git Diff Tests:'][-1]
        records = picker.decode_prompt_edit_records(
            submenu['arguments'][submenu['arguments'].index('-prompt-edit-records') + 1])
        self.assertEqual(records[0]['git_diff'], 'No')

    def test_custom_delete_preserves_sibling_and_refreshes_menu(self):
        config = self.make_no_list_config()
        self.addCleanup(config.cleanup)
        db = Path(config.name) / 'prompt-picker' / 'custom-prompts.tsv'
        db.parent.mkdir()
        first = self.custom_record('custom-1', 'Test Category', 'First Prompt', 'first body')
        second = self.custom_record('custom-2', 'Test Category', 'Second Prompt', 'second body')
        db.write_text(first + '\n' + second + '\n')
        state = {'opened': False}

        def choose(request_data, _index):
            title = self.menu_title(request_data)
            if title == 'No file list found:':
                return '1. Prompts'
            if title == 'Prompts:' and not state['opened']:
                state['opened'] = True
                return 'Test Category'
            if (title == 'Test Category:' and
                    any('First Prompt' in item for item in request_data['items'])):
                return '\x1cDELETE\x1ccustom\tcustom-1'
            return None

        requests, process = self.run_picker(config.name, choose)
        refreshed = [item for item in requests if self.menu_title(item) == 'Test Category:']
        self.assertEqual(len(refreshed), 2)
        self.assertEqual(refreshed[-1]['items'], ['1. Second Prompt'])
        self.assertEqual(db.read_text(), '#CATEGORY\t' + self.encoded('Test Category') + '\n' + self.canonical_custom_row(second) + '\n')
        self.assertNotIn('first body', db.read_text())
        self.assertEqual(process.stdout, '')
        self.assert_stale_prompt_cannot_run(config.name, 'run_saved_prompt "custom-1"',
                                            'custom prompt no longer exists')

    def test_stale_custom_delete_does_not_remove_another_prompt(self):
        config = self.make_no_list_config()
        self.addCleanup(config.cleanup)
        db = Path(config.name) / 'prompt-picker' / 'custom-prompts.tsv'
        db.parent.mkdir()
        first = self.custom_record('custom-1', 'Test Category', 'First Prompt', 'first body')
        second = self.custom_record('custom-2', 'Test Category', 'Second Prompt', 'second body')
        original = first + '\n' + second + '\n'
        db.write_text(original)
        state = {'opened': False, 'stale_sent': False}

        def choose(request_data, _index):
            title = self.menu_title(request_data)
            if title == 'No file list found:':
                return '1. Prompts'
            if title == 'Prompts:' and not state['opened']:
                state['opened'] = True
                return 'Test Category'
            if title == 'Test Category:' and not state['stale_sent']:
                state['stale_sent'] = True
                return '\x1cDELETE\x1ccustom\tmissing-id'
            return None

        requests, process = self.run_picker(config.name, choose)
        submenu_requests = [item for item in requests
                            if self.menu_title(item) == 'Test Category:']
        self.assertEqual(len(submenu_requests), 2)
        self.assertEqual(submenu_requests[-1]['items'], ['1. First Prompt', '2. Second Prompt'])
        self.assertEqual(db.read_text(), original)
        self.assertIn('prompt is missing or has duplicate saved records', process.stderr)

    def test_repeated_custom_delete_id_does_not_remove_sibling(self):
        config = self.make_no_list_config()
        self.addCleanup(config.cleanup)
        db = Path(config.name) / 'prompt-picker' / 'custom-prompts.tsv'
        db.parent.mkdir()
        first = self.custom_record('custom-1', 'Test Category', 'First Prompt', 'first body')
        second = self.custom_record('custom-2', 'Test Category', 'Second Prompt', 'second body')
        db.write_text(first + '\n' + second + '\n')
        state = {'opened': False, 'deletes': 0}

        def choose(request_data, _index):
            title = self.menu_title(request_data)
            if title == 'No file list found:':
                return '1. Prompts'
            if title == 'Prompts:' and not state['opened']:
                state['opened'] = True
                return 'Test Category'
            if title == 'Test Category:' and state['deletes'] < 2:
                state['deletes'] += 1
                return '\x1cDELETE\x1ccustom\tcustom-1'
            return None

        requests, process = self.run_picker(config.name, choose)
        submenu_requests = [item for item in requests
                            if self.menu_title(item) == 'Test Category:']
        self.assertEqual(len(submenu_requests), 3)
        self.assertEqual(submenu_requests[-1]['items'], ['1. Second Prompt'])
        self.assertEqual(db.read_text(), '#CATEGORY\t' + self.encoded('Test Category') + '\n' + self.canonical_custom_row(second) + '\n')
        self.assertIn('prompt is missing or has duplicate saved records', process.stderr)

    def test_deleting_last_prompt_removes_empty_category_but_keeps_catalog_file(self):
        config = self.make_no_list_config()
        self.addCleanup(config.cleanup)
        db = Path(config.name) / 'prompt-picker' / 'custom-prompts.tsv'
        db.parent.mkdir()
        db.write_text(self.custom_record('custom-1', 'One-off Category', 'Only Prompt', 'body') + '\n')

        def choose(request_data, _index):
            title = self.menu_title(request_data)
            if title == 'No file list found:':
                return '1. Prompts'
            if title == 'Prompts:' and 'One-off Category' in request_data['items']:
                return 'One-off Category'
            if title == 'One-off Category:':
                return '\x1cDELETE\x1ccustom\tcustom-1'
            return None

        requests, _process = self.run_picker(config.name, choose)
        root_menus = [item for item in requests if self.menu_title(item) == 'Prompts:']
        self.assertGreaterEqual(len(root_menus), 2)
        self.assertNotIn('One-off Category', root_menus[-1]['items'])
        self.assertTrue(db.exists())
        self.assertEqual(db.read_text(), '')

    def test_category_rename_updates_all_unified_rows_and_category_order(self):
        config = self.make_no_list_config()
        self.addCleanup(config.cleanup)
        store = Path(config.name) / 'prompt-picker'
        store.mkdir()
        custom = store / 'custom-prompts.tsv'
        category_order = store / 'category-order.tsv'
        custom.write_text('\n'.join((
            self.custom_record('category-a', 'Shared Work', 'Custom Work', 'custom body'),
            self.custom_record('category-b', 'Shared Work', 'AGENTS Work', 'second body'),
        )) + '\n')
        category_order.write_text(f'{self.encoded("Shared Work")}\n')
        payload = '\x1cCATEGORY_EDIT\x1c' + '\t'.join((
            self.encoded('Shared Work'), self.encoded('Renamed Work'), 'First', '1'))

        def choose(request_data, _index):
            title = self.menu_title(request_data)
            if title == 'No file list found:':
                return '1. Prompts'
            if title == 'Prompts:' and 'Shared Work' in request_data['items']:
                args = request_data['arguments']
                descriptors = picker.decode_category_edit_records(
                    args[args.index('-category-edit-records') + 1])
                descriptor = next(row for row in descriptors if row['category'] == 'Shared Work')
                self.assertEqual(descriptor['prompt_count'], 2)
                return payload
            if title == 'Prompts:':
                self.assertIn('Renamed Work', request_data['items'])
                self.assertNotIn('Shared Work', request_data['items'])
                return None
            return None

        _requests, process = self.run_picker(config.name, choose)
        rows = [row.split('\t') for row in custom.read_text().splitlines() if not row.startswith('#CATEGORY\t')]
        self.assertEqual([base64.b64decode(row[1]).decode() for row in rows],
                         ['Renamed Work', 'Renamed Work'])
        self.assertEqual([row[0] for row in rows], ['category-a', 'category-b'])
        ordered_categories = [base64.b64decode(row.split('\t')[1]).decode()
                              for row in custom.read_text().splitlines() if row.startswith('#CATEGORY\t')]
        self.assertEqual(ordered_categories, ['Renamed Work'])
        self.assertFalse((store / 'prompt-order.tsv').exists())
        self.assertEqual(process.stderr, '')

    def test_category_position_reorders_siblings_contiguously(self):
        config = self.make_no_list_config()
        self.addCleanup(config.cleanup)
        store = Path(config.name) / 'prompt-picker'
        store.mkdir()
        custom = store / 'custom-prompts.tsv'
        category_order = store / 'category-order.tsv'
        categories = ('Beta Group', 'Alpha Group', 'Gamma Group')
        custom.write_text('\n'.join(
            self.custom_record(f'category-{index}', category, f'Prompt {index}', 'body')
            for index, category in enumerate(categories)) + '\n')
        category_order.write_text(''.join(self.encoded(category) + '\n'
                                          for category in categories))
        payload = '\x1cCATEGORY_EDIT\x1c' + '\t'.join((
            self.encoded('Beta Group'), self.encoded('Beta Group'), 'Last', '3'))
        edited = False

        def choose(request_data, _index):
            nonlocal edited
            title = self.menu_title(request_data)
            if title == 'No file list found:':
                return '1. Prompts'
            if title == 'Prompts:' and 'Beta Group' in request_data['items'] and not edited:
                edited = True
                return payload
            if title == 'Prompts:':
                return None
            return None

        self.run_picker(config.name, choose)
        ordered_categories = [base64.b64decode(row.split('\t')[1]).decode()
                              for row in custom.read_text().splitlines() if row.startswith('#CATEGORY\t')]
        self.assertEqual(ordered_categories[:2], ['Alpha Group', 'Gamma Group'])
        self.assertEqual(ordered_categories[-1], 'Beta Group')
        self.assertEqual(len(ordered_categories), len(set(ordered_categories)))

    def test_category_delete_removes_all_unified_rows_and_order(self):
        config = self.make_no_list_config()
        self.addCleanup(config.cleanup)
        store = Path(config.name) / 'prompt-picker'
        store.mkdir()
        custom = store / 'custom-prompts.tsv'
        category_order = store / 'category-order.tsv'
        custom.write_text('\n'.join((
            self.custom_record('delete-a', 'Disposable', 'First Work', 'first body'),
            self.custom_record('delete-b', 'Disposable', 'Second Work', 'second body'),
            self.custom_record('keep', 'Keep', 'Keep Work', 'keep body'),
        )) + '\n')
        category_order.write_text(''.join(self.encoded(category) + '\n'
                                          for category in ('Disposable', 'Keep')))
        payload = '\x1cCATEGORY_DELETE\x1c' + self.encoded('Disposable')

        def choose(request_data, _index):
            title = self.menu_title(request_data)
            if title == 'No file list found:':
                return '1. Prompts'
            if title == 'Prompts:' and 'Disposable' in request_data['items']:
                return payload
            if title == 'Prompts:':
                self.assertNotIn('Disposable', request_data['items'])
                return None
            return None

        _requests, process = self.run_picker(config.name, choose)
        self.assertEqual([row.split('\t')[0] for row in custom.read_text().splitlines() if not row.startswith('#CATEGORY\t')], ['keep'])
        ordered_categories = [base64.b64decode(row.split('\t')[1]).decode()
                              for row in custom.read_text().splitlines() if row.startswith('#CATEGORY\t')]
        self.assertEqual(ordered_categories, ['Keep'])
        self.assertFalse((store / 'builtin-overrides.tsv').exists())
        self.assertFalse((store / 'prompt-order.tsv').exists())
        self.assertEqual(process.stderr, '')

    def test_hard_delete_removes_seeded_prompt_from_custom_catalog(self):
        config = self.make_no_list_config()
        self.addCleanup(config.cleanup)
        store = Path(config.name) / 'prompt-picker'
        store.mkdir()
        custom = store / 'custom-prompts.tsv'
        custom.write_text('\n'.join((
            self.custom_record('agents.update', 'Edited Category', 'Edited AGENTS', 'edited body'),
            self.custom_record('state.create', 'Other Category', 'Other Prompt', 'other body'),
        )) + '\n')
        (store / 'category-order.tsv').write_text(
            f'{self.encoded("Edited Category")}\n{self.encoded("Other Category")}\n')

        def choose(request_data, _index):
            title = self.menu_title(request_data)
            if title == 'No file list found:':
                return '1. Prompts'
            if title == 'Prompts:' and 'Edited Category' in request_data['items']:
                return 'Edited Category'
            if title == 'Edited Category:':
                return '\x1cDELETE\x1ccustom\tagents.update'
            return None

        requests, _process = self.run_picker(config.name, choose)
        rows = [row for row in custom.read_text().splitlines() if not row.startswith('#CATEGORY\t')]
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0].split('\t')[0], 'state.create')
        self.assertFalse((store / 'builtin-overrides.tsv').exists())
        root_menus = [item for item in requests if self.menu_title(item) == 'Prompts:']
        self.assertGreaterEqual(len(root_menus), 2)
        self.assertNotIn('Edited Category', root_menus[-1]['items'])
        self.assert_stale_prompt_cannot_run(config.name, 'run_saved_prompt "agents.update"',
                                            'custom prompt no longer exists')

    def test_missing_custom_catalog_is_seeded_from_repository_snapshot(self):
        config = self.make_no_list_config()
        self.addCleanup(config.cleanup)

        def cancel_at_prompts(request_data, _index):
            if self.menu_title(request_data) == 'No file list found:':
                return '1. Prompts'
            return None

        self.run_picker(config.name, cancel_at_prompts)
        seeded = Path(config.name) / 'prompt-picker' / 'custom-prompts.tsv'
        self.assertEqual(seeded.read_bytes(), self.script.with_name('default-prompts.tsv').read_bytes())
        rows = catalog_prompt_rows(seeded.read_text())
        self.assertEqual(len(rows), len(catalog_prompt_rows(self.script.with_name('default-prompts.tsv').read_text())))
        self.assertTrue(all(len(row) in (17, 18, 19, 20, 22, 27, 29, 30, 31, 33, 34) for row in rows))
        self.assertTrue(all(len(row) < 34 or (len(row[33].split(',')) == 5 and
                            all(flag in ('Yes', 'No') for flag in row[33].split(',')))
                            for row in rows))
        self.assertTrue(all(len(row) < 32 or row[31] in ('Yes', 'No') for row in rows))
        self.assertTrue(all(len(row) < 33 or row[32] in prompt_assembly.MAPPING_OPERATORS for row in rows))
        self.assertEqual(len({row[0] for row in rows}), len(rows))
        self.assertFalse((seeded.parent / 'builtin-prompts.tsv').exists())
        self.assertFalse((seeded.parent / 'builtin-overrides.tsv').exists())

    def test_sync_cli_exports_live_catalog_to_repository_seed(self):
        with tempfile.TemporaryDirectory(prefix='picker-catalog-export-') as directory:
            root = Path(directory) / 'tool'
            root.mkdir(parents=True)
            script = root / 'prompt_picker.sh'
            shutil.copyfile(self.script, script)
            shutil.copyfile(self.script.with_name('prompt_assembly.py'), root / 'prompt_assembly.py')
            seed = root / 'default-prompts.tsv'
            seed.write_text('stale\n')
            config_home = Path(directory) / 'config'
            store = config_home / 'prompt-picker'
            store.mkdir(parents=True)
            live = self.custom_record('exported-id', 'Export', 'Exported Prompt', 'live body') + '\n'
            live_path = store / 'custom-prompts.tsv'
            live_path.write_text(live)
            seed.write_bytes(b'prior repository seed\n')
            environment = os.environ.copy()
            environment['XDG_CONFIG_HOME'] = str(config_home)
            result = subprocess.run(['bash', str(script), '--sync-default-prompts'],
                                    cwd=root, env=environment, capture_output=True, text=True)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(seed.read_bytes(), live_path.read_bytes())
            self.assertEqual(list(root.glob('default-prompts.tsv.bak.*')), [])
            self.assertIn('Exported', result.stdout)

    def test_migration_preserves_empty_categories_and_is_idempotent(self):
        config = self.make_no_list_config()
        self.addCleanup(config.cleanup)
        store = Path(config.name) / 'prompt-picker'
        store.mkdir()
        catalog = store / 'custom-prompts.tsv'
        original = self.custom_record('id', 'Populated', 'Prompt', 'body') + '\n'
        catalog.write_text(original)
        sidecar = store / 'category-order.tsv'
        sidecar_contents = self.encoded('Empty') + '\n' + self.encoded('Populated') + '\n'
        sidecar.write_text(sidecar_contents)

        requests, _ = self.run_picker(config.name, lambda request, index: None)
        menu = next(item for item in requests if self.menu_title(item) == 'Prompts:')
        self.assertLess(menu['items'].index('Empty'), menu['items'].index('Populated'))
        self.assertFalse(sidecar.exists())
        self.assertEqual((store / 'category-order.tsv.migrated.bak').read_text(), sidecar_contents)
        migrated = catalog.read_bytes()
        self.assertIn(('#CATEGORY\t' + self.encoded('Empty') + '\n').encode(), migrated)
        self.assertTrue(migrated.endswith(original.encode()))
        self.run_picker(config.name, lambda request, index: None)
        self.assertEqual(catalog.read_bytes(), migrated)

    def test_sync_migrates_and_round_trips_empty_categories(self):
        with tempfile.TemporaryDirectory(prefix='picker-catalog-roundtrip-') as directory:
            root = Path(directory) / 'tool'
            root.mkdir()
            script = root / 'prompt_picker.sh'
            shutil.copyfile(self.script, script)
            shutil.copyfile(self.script.with_name('prompt_assembly.py'), root / 'prompt_assembly.py')
            seed = root / 'default-prompts.tsv'
            seed.write_text('old\n')
            config = Path(directory) / 'config'
            store = config / 'prompt-picker'
            store.mkdir(parents=True)
            catalog = store / 'custom-prompts.tsv'
            configured = (self.custom_record('id', 'Populated', 'Prompt', 'body') +
                          '\ttree\tbottom\ttree\t-\t-\tbackticks\tdouble_quotes\t'
                          'single_quotes\traw\tfenced_code_block')
            catalog.write_text(configured + '\n')
            (store / 'category-order.tsv').write_text(self.encoded('Empty') + '\n')
            environment = dict(os.environ, XDG_CONFIG_HOME=str(config))
            result = subprocess.run(['bash', str(script), '--sync-default-prompts'],
                                    env=environment, capture_output=True, text=True)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(seed.read_bytes(), catalog.read_bytes())
            exported = next(row.split('\t') for row in seed.read_text().splitlines()
                            if not row.startswith('#'))
            self.assertEqual(exported[22:27], [
                'backticks', 'double_quotes', 'single_quotes', 'raw',
                'fenced_code_block'])
            self.assertIn('#CATEGORY\t' + self.encoded('Empty'), seed.read_text().splitlines())
            self.assertTrue((store / 'category-order.tsv.migrated.bak').exists())
            catalog.unlink()
            second_config = self.make_no_list_config()
            self.addCleanup(second_config.cleanup)
            second_store = Path(second_config.name) / 'prompt-picker'
            second_store.mkdir()
            shutil.copyfile(seed, second_store / 'custom-prompts.tsv')
            requests, _ = self.run_picker(second_config.name, lambda request, index: None)
            menu = next(item for item in requests if self.menu_title(item) == 'Prompts:')
            self.assertIn('Empty', menu['items'])

    def test_group_move_preserves_all_per_prompt_content_formats(self):
        with tempfile.TemporaryDirectory(prefix='picker-format-move-') as directory:
            store = Path(directory)
            catalog = store / 'custom-prompts.tsv'
            formats = ('backticks', 'double_quotes', 'single_quotes', 'raw',
                       'fenced_code_block')
            group_id = 'group-one'
            group = '\t'.join(('#GROUP', group_id, self.encoded('Move Test'),
                               self.encoded('Review Group')))
            row = (self.custom_record('move-prompt', 'Move Test', 'Prompt', 'Review.') +
                   '\ttree\tbottom\ttree\t-\t-\t' + '\t'.join(formats))
            catalog.write_text('\n'.join((group, row)) + '\n')
            result = subprocess.run([
                'python3', str(self.script.with_name('prompt_groups.py')),
                str(catalog), 'move', 'move-prompt', group_id,
            ], capture_output=True, text=True)
            self.assertEqual(result.returncode, 0, result.stderr)
            updated = next(line for line in catalog.read_text().splitlines()
                           if line.startswith('move-prompt\t'))
            self.assertEqual(updated, row)
            membership = next(line for line in catalog.read_text().splitlines()
                              if line.startswith('#MEMBER\t'))
            self.assertEqual(membership, '#MEMBER\tmove-prompt\tgroup-one')

    def test_catalog_with_explicit_empty_category_loads_without_sidecar(self):
        config = self.make_no_list_config()
        self.addCleanup(config.cleanup)
        store = Path(config.name) / 'prompt-picker'
        store.mkdir()
        (store / 'custom-prompts.tsv').write_text('#CATEGORY\t' + self.encoded('Empty') + '\n')
        requests, _ = self.run_picker(config.name, lambda request, index: None)
        menu = next(item for item in requests if self.menu_title(item) == 'Prompts:')
        self.assertIn('Empty', menu['items'])
        self.assertFalse((store / 'category-order.tsv').exists())

    def test_invalid_sidecar_does_not_change_catalog_or_create_backup(self):
        config = self.make_no_list_config()
        self.addCleanup(config.cleanup)
        store = Path(config.name) / 'prompt-picker'
        store.mkdir()
        catalog = store / 'custom-prompts.tsv'
        original = self.custom_record('id', 'Category', 'Prompt', 'body') + '\n'
        catalog.write_text(original)
        sidecar = store / 'category-order.tsv'
        sidecar.write_text('invalid base64!\n')
        environment = dict(os.environ, XDG_CONFIG_HOME=config.name)
        result = subprocess.run(['bash', str(self.script), '--sync-default-prompts'],
                                env=environment, capture_output=True, text=True)
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(catalog.read_text(), original)
        self.assertTrue(sidecar.exists())
        self.assertFalse((store / 'category-order.tsv.migrated.bak').exists())

    def test_sync_cli_rejects_invalid_catalog_without_changing_seed(self):
        with tempfile.TemporaryDirectory(prefix='picker-catalog-invalid-export-') as directory:
            root = Path(directory) / 'tool'
            root.mkdir(parents=True)
            script = root / 'prompt_picker.sh'
            shutil.copyfile(self.script, script)
            shutil.copyfile(self.script.with_name('prompt_assembly.py'), root / 'prompt_assembly.py')
            seed = root / 'default-prompts.tsv'
            seed.write_bytes(b'prior repository seed\n')
            config_home = Path(directory) / 'config'
            store = config_home / 'prompt-picker'
            store.mkdir(parents=True)
            (store / 'custom-prompts.tsv').write_text('invalid\trow\n')
            environment = os.environ.copy()
            environment['XDG_CONFIG_HOME'] = str(config_home)
            result = subprocess.run(['bash', str(script), '--sync-default-prompts'],
                                    cwd=root, env=environment, capture_output=True, text=True)
            self.assertNotEqual(result.returncode, 0)
            self.assertEqual(seed.read_bytes(), b'prior repository seed\n')
            self.assertEqual(list(root.glob('default-prompts.tsv.bak.*')), [])

    def test_sync_waits_for_catalog_writer_and_exports_its_completed_update(self):
        with tempfile.TemporaryDirectory(prefix='picker-sync-lock-') as directory:
            root = Path(directory) / 'tool'
            root.mkdir()
            script = root / 'prompt_picker.sh'
            shutil.copyfile(self.script, script)
            shutil.copyfile(self.script.with_name('prompt_assembly.py'), root / 'prompt_assembly.py')
            seed = root / 'default-prompts.tsv'
            seed.write_text('original seed\n')
            config_home = Path(directory) / 'config'
            store = config_home / 'prompt-picker'
            store.mkdir(parents=True)
            live_path = store / 'custom-prompts.tsv'
            live_path.write_text(self.custom_record('old', 'Category', 'Old', 'old') + '\n')
            updated = self.custom_record('new', 'Category', 'New', 'new') + '\n'
            environment = os.environ.copy()
            environment['XDG_CONFIG_HOME'] = str(config_home)
            with (store / '.lock').open('w') as lock:
                fcntl.flock(lock, fcntl.LOCK_EX)
                process = subprocess.Popen(['bash', str(script), '--sync-default-prompts'],
                                           cwd=root, env=environment,
                                           stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                           text=True)
                try:
                    with self.assertRaises(subprocess.TimeoutExpired):
                        process.wait(timeout=0.2)
                    self.assertEqual(seed.read_text(), 'original seed\n')
                    live_path.write_text(updated)
                finally:
                    fcntl.flock(lock, fcntl.LOCK_UN)
                _stdout, stderr = process.communicate(timeout=10)
            self.assertEqual(process.returncode, 0, stderr)
            self.assertEqual(seed.read_text(), updated)

    def test_backup_patterns_are_ignored(self):
        ignore_rules = (path.parent / '.gitignore').read_text().splitlines()
        self.assertIn('*.bak', ignore_rules)
        self.assertIn('*.bak.*', ignore_rules)

    def assert_stale_prompt_cannot_run(self, config_home, invocation, error):
        marker = '\nshow_prompts_menu || exit 1\n'
        source = self.script.read_text().split(marker, 1)[0]
        with tempfile.TemporaryDirectory(prefix='picker-delete-resolve-') as directory:
            root = Path(directory)
            (root / 'prompt_picker.sh').write_text(source + '\n' + invocation + '\n')
            shutil.copyfile(self.script.with_name('prompt_assembly.py'), root / 'prompt_assembly.py')
            environment = os.environ.copy()
            environment.update(PICKER_TEST_MODE='1', PICKER_ACTIVE_WIN='',
                               XDG_CONFIG_HOME=str(config_home))
            result = subprocess.run(['bash', str(root / 'prompt_picker.sh'), '--worker'], cwd=root,
                                    env=environment, capture_output=True, text=True,
                                    timeout=5)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout, '')
        self.assertIn(error, result.stderr)


class PickerHistoryTests(unittest.TestCase):
    def test_category_save_keeps_identity_when_unchanged_or_reordered(self):
        rows = [('category', 'First'), ('category', 'Work'), ('category', 'Last')]
        self.assertEqual(picker.restore_action_row(rows, rows[1], dict(zip(rows, range(3)))), 1)
        self.assertEqual(picker.restore_action_row(rows, rows[1], {rows[1]: 0, rows[0]: 1}), 0)

    def test_category_rename_prefers_new_identity_and_handles_failed_save(self):
        rows = [('category', 'First'), ('category', 'Work')]
        renamed = ('category', 'Renamed')
        self.assertEqual(picker.restore_action_row(rows, rows[1], {rows[0]: 0, renamed: 1}, renamed), 1)
        self.assertEqual(picker.restore_action_row(rows, rows[1], {rows[0]: 0, rows[1]: 1}, renamed), 1)

    def test_prompt_creation_restores_category_for_enter(self):
        rows = [('category', 'First'), ('category', 'Work')]
        selected = picker.restore_action_row(rows, rows[1], {rows[0]: 0, rows[1]: 1})
        self.assertEqual(picker.menu_row_value(['First', 'Work', 'Add Category'], selected), 'Work')

    def test_prompt_edit_restores_id_after_reorder_and_rename(self):
        rows = [('custom', 'first-id'), ('custom', 'edited-id'), ('custom', 'last-id')]
        self.assertEqual(picker.restore_action_row(rows, rows[1],
                                                  {rows[2]: 0, rows[0]: 1, rows[1]: 2}), 2)

    def test_deleted_selection_uses_nearest_surviving_neighbor(self):
        rows = [('custom', 'a'), ('custom', 'b'), ('custom', 'c')]
        self.assertEqual(picker.restore_action_row(rows, rows[1], {rows[0]: 0, rows[2]: 1}), 1)
        self.assertEqual(picker.restore_action_row(rows, rows[2], {rows[0]: 0, rows[1]: 1}), 1)
        self.assertIsNone(picker.restore_action_row(rows, rows[1], {}))

    def test_changing_inventory_discards_dependent_stages(self):
        history = picker.History()
        inventories = request('alpha', 'beta')
        history.choose(0, inventories, 'alpha')
        history.choose(1, request('alpha.md'), 'alpha.md')
        history.prepare(2, request('action'))
        history.choose(0, inventories, 'beta')
        self.assertEqual(len(history.steps), 1)
        self.assertEqual(history.steps[0]['value'], 'beta')
        self.assertIsNone(history.prepare(1, request('beta.md'))['value'])

    def test_unchanged_choice_keeps_forward_history(self):
        history = picker.History()
        inventories = request('alpha', 'beta')
        history.choose(0, inventories, 'beta')
        history.choose(1, request('beta.md'), 'beta.md')
        history.prepare(2, request('action'))
        history.choose(0, inventories, 'beta')
        self.assertEqual(len(history.steps), 3)
        self.assertIsNone(history.steps[2]['value'])
        self.assertEqual(history.steps[1]['request']['items'], ['beta.md'])

    def test_changed_menu_invalidates_its_descendants(self):
        history = picker.History()
        history.choose(0, request('first'), 'first')
        history.choose(1, request('old'), 'old')
        history.prepare(2, request('action'))
        history.prepare(1, request('new'))
        self.assertEqual(len(history.steps), 2)
        self.assertIsNone(history.steps[1]['value'])

    def test_fuzzy_filter_matches_subsequences(self):
        self.assertTrue(picker.matches_filter('Create New Branch', 'cnb', fuzzy=True))
        self.assertFalse(picker.matches_filter('Create New Branch', 'cnb'))

    def test_filter_is_case_insensitive_and_keeps_order(self):
        items = ['Beta FILE', 'alpha', 'beta other']
        self.assertEqual([item for item in items if picker.matches_filter(item, 'BeTa')],
                         ['Beta FILE', 'beta other'])

    def test_navigation_wraps_up_from_first_item(self):
        self.assertEqual(picker.wrapped_index(0, 3, -1), 2)

    def test_navigation_wraps_down_from_last_item(self):
        self.assertEqual(picker.wrapped_index(2, 3, 1), 0)

    def test_navigation_wraps_only_visible_filtered_items(self):
        visible = [item for item in ['alpha', 'beta', 'echo', 'delta']
                   if picker.matches_filter(item, 'a')]
        self.assertEqual(visible, ['alpha', 'beta', 'delta'])
        self.assertEqual(picker.wrapped_index(0, len(visible), -1), 2)
        self.assertEqual(picker.wrapped_index(len(visible) - 1, len(visible), 1), 0)

        filtered = [item for item in ['alpha', 'beta', 'gamma', 'delta']
                    if picker.matches_filter(item, 'mm')]
        self.assertEqual(filtered, ['gamma'])
        self.assertEqual(picker.wrapped_index(0, len(filtered), -1), 0)

    def test_empty_navigation_is_safe(self):
        self.assertIsNone(picker.wrapped_index(0, 0, -1))
        self.assertIsNone(picker.wrapped_index(0, 0, 1))

    def test_navigation_is_shared_across_menu_stages(self):
        for count in (2, 4):
            self.assertEqual(picker.wrapped_index(0, count, -1), count - 1)
            self.assertEqual(picker.wrapped_index(count - 1, count, 1), 0)

    def test_multi_selection_toggles_checked_rows(self):
        selection = picker.MultiSelection(['a.md', 'b.md'])
        self.assertEqual(selection.values(), [])
        self.assertTrue(selection.display(0).startswith('□'))
        selection.toggle(1)
        self.assertEqual(selection.values(), ['b.md'])
        self.assertTrue(selection.display(1).startswith('✓'))
        selection.toggle(1)
        self.assertEqual(selection.values(), [])
        self.assertTrue(selection.display(1).startswith('□'))

    def test_multi_mouse_actions_distinguish_rows_expanders_and_double_clicks(self):
        self.assertEqual(picker.multi_mouse_action(1, False, False, False), 'toggle')
        self.assertEqual(picker.multi_mouse_action(1, True, True, False), 'expand')
        self.assertEqual(picker.multi_mouse_action(2, True, True, False), 'expand')
        self.assertEqual(picker.multi_mouse_action(2, False, True, True), 'expand')
        self.assertEqual(picker.multi_mouse_action(2, False, False, False), 'ignore')
        self.assertEqual(picker.multi_mouse_action(2, False, False, True), 'submit')

    def test_last_selected_row_tracks_selection_order(self):
        selection = picker.MultiSelection(['a', 'b', 'c'])
        selection.toggle(0)
        selection.toggle(2)
        self.assertEqual(selection.last_selected, 2)
        self.assertTrue(picker.multi_right_moves_to_done(2, selection.last_selected))
        self.assertFalse(picker.multi_right_moves_to_done(0, selection.last_selected))
        selection.toggle(2)
        self.assertEqual(selection.last_selected, 0)

    def test_selected_rows_survive_filtering(self):
        selection = picker.MultiSelection(['alpha.md', 'beta.md', 'gamma.md'])
        selection.toggle(0)
        self.assertEqual(selection.visible('beta'), [(1, 'beta.md')])
        self.assertEqual(selection.values(), ['alpha.md'])

    def test_panel_updates_immediately_on_select_and_deselect(self):
        selection = picker.MultiSelection(['a.md', 'b.md'])
        self.assertEqual(selection.panel_empty_message(), 'No entities selected')
        selection.toggle(0)
        self.assertEqual(selection.panel_items(), ['a.md'])
        self.assertEqual(selection.panel_empty_message(), '')
        selection.toggle(0)
        self.assertEqual(selection.panel_items(), [])
        self.assertEqual(selection.panel_empty_message(), 'No entities selected')

    def test_panel_lists_multiple_files_and_keeps_filtered_files(self):
        selection = picker.MultiSelection(['/project/alpha file.md', '/project/beta.md'])
        selection.toggle(0)
        selection.toggle(1)
        self.assertEqual(selection.panel_items(),
                         ['/project/alpha file.md', '/project/beta.md'])
        self.assertEqual(selection.visible('beta'), [(1, '/project/beta.md')])
        self.assertEqual(selection.panel_items(),
                         ['/project/alpha file.md', '/project/beta.md'])

    def test_empty_filter_and_empty_inventory_have_safe_panel_state(self):
        selection = picker.MultiSelection(['alpha.md'])
        self.assertEqual(selection.visible('missing'), [])
        self.assertEqual(selection.panel_empty_message(), 'No entities selected')
        empty = picker.MultiSelection([])
        self.assertEqual(empty.visible(), [])
        self.assertEqual(empty.panel_items(), [])
        self.assertEqual(empty.panel_empty_message(), 'No entities selected')

    def test_group_commit_advances_and_keeps_groups_separate(self):
        history = picker.History()
        group1 = request('a.md', 'b.md')
        group2 = request('a.md', 'b.md')
        history.choose(0, group1, [0])
        self.assertEqual(history.prepare(1, group2)['value'], None)
        history.choose(1, group2, [1])
        self.assertEqual(history.steps[0]['value'], [0])
        self.assertEqual(history.steps[1]['value'], [1])
        group1_panel = picker.MultiSelection(group1['items'], history.steps[0]['value'])
        group2_panel = picker.MultiSelection(group2['items'], history.steps[1]['value'])
        self.assertEqual(group1_panel.panel_items(), ['a.md'])
        self.assertEqual(group2_panel.panel_items(), ['b.md'])

    def test_back_navigation_restores_group_selection(self):
        history = picker.History()
        history.choose(0, request('a.md', 'b.md'), [0])
        history.choose(1, request('a.md', 'b.md'), [1])
        restored = picker.MultiSelection(['a.md', 'b.md'],
                                         history.prepare(0, request('a.md', 'b.md'))['value'])
        self.assertEqual(restored.values(), ['a.md'])
        self.assertEqual(restored.panel_items(), ['a.md'])
        self.assertEqual(picker.menu_reply_value(request('a.md', 'b.md'), [0]), 'a.md')

    def test_final_group_values_remain_available_for_summary(self):
        groups = [('target', ['a.md', 'b.md']), ('source', ['c.md'])]
        summary = '; '.join(f'{name}: {", ".join(files)}' for name, files in groups)
        self.assertEqual(summary, 'target: a.md, b.md; source: c.md')

    def test_minimum_and_maximum_counts_are_validated(self):
        selection = picker.MultiSelection(['a', 'b'], minimum=1, maximum=1)
        self.assertEqual(selection.validation_error(), 'Select at least 1 entity.')
        selection.toggle(0)
        self.assertIsNone(selection.validation_error())
        selection.toggle(1)
        self.assertEqual(selection.validation_error(), 'Select no more than 1 entity.')
        self.assertEqual(selection.values(), ['a', 'b'])

    def test_keyboard_focus_actions_are_explicit(self):
        self.assertEqual(picker.multi_key_action('Return', True, False), 'toggle')
        self.assertEqual(picker.multi_key_action('Return', False, True), 'confirm')
        self.assertEqual(picker.multi_key_action('space', False, True), 'confirm')
        self.assertEqual(picker.multi_key_action('Ctrl+Return', True, False), 'confirm')
        self.assertIsNone(picker.multi_key_action('Ctrl+Return', False, False))
        self.assertIsNone(picker.multi_key_action('Return', False, False))
        self.assertIsNone(picker.multi_key_action('space', True, False))
        self.assertEqual(picker.preferred_multi_index([1, 2]), 2)
        self.assertIsNone(picker.preferred_multi_index([]))

    def test_right_only_moves_to_done_from_last_visible_row(self):
        self.assertFalse(picker.multi_right_moves_to_done(1, 2))
        self.assertTrue(picker.multi_right_moves_to_done(2, 2))
        self.assertTrue(picker.multi_right_moves_to_done(0, 0))
        self.assertFalse(picker.multi_right_moves_to_done(None, None))

    def test_stale_highlight_index_is_safe_after_menu_transition(self):
        self.assertIsNone(picker.menu_row_value(['Generate prompt'], 2))
        self.assertEqual(picker.menu_row_value(['Generate prompt'], 0),
                         'Generate prompt')
        self.assertEqual(picker.menu_row_value(['first', 'second'], 1,
                                               by_index=True), '1')

    def test_ordinary_single_choice_and_no_selection_menu_contracts(self):
        history = picker.History()
        history.choose(0, request('only'), 'only')
        self.assertEqual(history.steps[0]['value'], 'only')
        self.assertEqual(picker.MultiSelection(['a']).validation_error(),
                         'Select at least 1 entity.')


class CandidateHierarchyTests(unittest.TestCase):
    def setUp(self):
        locators = [
            {'kind': 'directory', 'path': 'docs'},
            {'kind': 'file', 'path': 'docs/AGENTS.md'},
            {'kind': 'heading', 'path': 'docs/AGENTS.md', 'level': 1},
            {'kind': 'heading', 'path': 'docs/AGENTS.md', 'level': 2},
            {'kind': 'file', 'path': 'other.txt'},
        ]
        self.items = ['docs', 'AGENTS.md', 'Setup', 'Nested details', 'other.txt']
        self.tree = picker.CandidateHierarchy([{'item': {'locator': locator}}
                                               for locator in locators])

    def test_default_collapsed_and_transitions(self):
        self.assertEqual(self.tree.visible(self.items), {0, 4})
        self.assertEqual(self.tree.indicator(0), '▶')
        self.tree.toggle(0)
        self.assertEqual(self.tree.visible(self.items), {0, 1, 4})
        self.assertEqual(self.tree.indicator(1), '▶')
        self.tree.toggle(1)
        self.assertEqual(self.tree.visible(self.items), {0, 1, 2, 4})
        self.tree.toggle(2)
        self.assertEqual(self.tree.visible(self.items), {0, 1, 2, 3, 4})
        self.tree.toggle(1)
        self.assertEqual(self.tree.visible(self.items), {0, 1, 4})

    def test_collapsing_preserves_selection_and_panel(self):
        selection = picker.MultiSelection(self.items, item_ids=['a', 'b', 'c', 'd', 'e'])
        selection.toggle_identity('d')
        self.tree.toggle(0)
        self.tree.toggle(1)
        self.tree.toggle(0)
        self.assertEqual(selection.values(), ['d'])
        self.assertEqual(selection.panel_items(), ['Nested details'])

    def test_filter_reveals_matching_ancestors_without_changing_expansion(self):
        self.assertEqual(self.tree.visible(self.items, 'details'), {0, 1, 2, 3})
        self.assertEqual(self.tree.visible(self.items), {0, 4})

    def test_quick_filters_intersect_search_and_reveal_ancestors(self):
        self.assertEqual(self.tree.matching(self.items, quick_filter='Markdown'), {1, 2, 3})
        self.assertEqual(self.tree.visible(self.items, 'details', quick_filter='Markdown'), {0, 1, 2, 3})
        self.assertEqual(self.tree.matching(self.items, 'other', quick_filter='Markdown'), set())

    def test_quick_filter_types(self):
        for name, paths in {
            'C/C++': ['a.cpp', 'b.c', 'c.hpp', 'd.h', 'e.cxx', 'f.cc', 'CMakeLists.txt', 'x.cmake'],
            'Web/UI': ['a.html', 'b.htm', 'c.css', 'd.js', 'e.ts', 'f.json', 'g.svg'],
            'Scripts': ['a.sh', 'b.bash', 'c.py'],
            'Markdown': ['a.md', 'b.markdown'],
        }.items():
            for path in paths:
                record = {'item': {'locator': {'kind': 'file', 'path': path}}}
                with self.subTest(name=name, path=path):
                    self.assertTrue(picker.candidate_matches_quick_filter(record, name))
                    self.assertFalse(picker.candidate_matches_quick_filter(record, 'Git Changed'))

    def test_select_visible_matching_preserves_hidden_and_allows_uncheck(self):
        selection = picker.MultiSelection(self.items)
        selection.toggle(4)
        matching = self.tree.matching(self.items, quick_filter='Markdown')
        visible = self.tree.visible(self.items, quick_filter='Markdown')
        selection.select_indices(sorted(matching & visible))
        self.assertEqual(selection.selected, {1, 2, 3, 4})
        selection.toggle(2)
        self.assertEqual(selection.selected, {1, 3, 4})
        self.assertEqual(len(selection.panel_items()), 3)

    def test_git_changed_filter_reads_working_tree(self):
        with tempfile.TemporaryDirectory() as directory:
            subprocess.run(['git', 'init', '-q', directory], check=True)
            Path(directory, 'new.py').write_text('new')
            changed = picker.changed_candidate_paths(directory)
            record = {'item': {'locator': {'kind': 'file', 'path': 'new.py'}}}
            self.assertTrue(picker.candidate_matches_quick_filter(record, 'Git Changed', changed))
            self.assertEqual(picker.changed_candidate_paths(''), set())

    def test_quick_filter_toggles_use_cached_tags_without_io(self):
        records = [
            {'item': {'locator': {'kind': 'directory', 'path': 'src'}}},
            {'item': {'locator': {'kind': 'file', 'path': 'src/edit.py'},
                      'available_sources': ['tree', 'git_changed']}},
            {'item': {'locator': {'kind': 'file', 'path': 'src/read.md'},
                      'available_sources': ['tree', 'markdown']}},
        ]
        items = ['src', 'edit.py', 'read.md']
        tree = picker.CandidateHierarchy(records)
        selection = picker.MultiSelection(items, selected=[1])
        with patch.object(picker, 'candidate_matches_quick_filter',
                          side_effect=AssertionError('classification repeated')), \
             patch.object(picker, 'changed_candidate_paths',
                          side_effect=AssertionError('git called')), \
             patch('subprocess.run', side_effect=AssertionError('subprocess called')):
            for _ in range(3):
                for name in picker.QUICK_FILTERS:
                    tree.visible(items, quick_filter=name)
                    tree.matching(items, 'edit', quick_filter=name)
            self.assertEqual(tree.matching(items, quick_filter='Git Changed'), {1})
            self.assertEqual(tree.visible(items, quick_filter='Git Changed'), {0, 1})
            self.assertEqual(selection.selected, {1})


@unittest.skipUnless(os.environ.get('PICKER_GUI_TESTS') and os.environ.get('DISPLAY')
                     and shutil.which('xdotool'), 'requires an X11 desktop and xdotool')
class QuickFilterGuiTests(unittest.TestCase):
    def test_rapid_filter_switches_keep_selection_and_complete(self):
        names = ['edit.py', 'read.md', 'code.cpp']
        records = [{'item': {'locator': {'kind': 'file', 'path': name},
                             'available_sources': ['tree']}} for name in names]
        encoded = base64.b64encode(json.dumps(records).encode()).decode()
        with tempfile.TemporaryDirectory() as directory:
            worker = Path(directory) / 'worker.sh'
            worker.write_text(
                "printf 'edit.py\\nread.md\\ncode.cpp\\n' | python3 '" + str(path) +
                "' --menu -dmenu -multi-select -no-custom -candidate-hierarchy '" +
                encoded + "' -p 'Candidates:'\n")
            environment = os.environ.copy()
            environment['PICKER_LAUNCH_CWD'] = directory
            app = subprocess.Popen(['python3', str(path), str(worker)], env=environment,
                                   stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
            try:
                for _ in range(100):
                    found = subprocess.run(['xdotool', 'search', '--onlyvisible', '--pid',
                                            str(app.pid)], capture_output=True, text=True)
                    if found.stdout.strip():
                        break
                    time.sleep(.05)
                self.assertTrue(found.stdout.strip(), 'candidate picker did not appear')
                window = found.stdout.splitlines()[0]
                subprocess.run(['xdotool', 'windowactivate', '--sync', window], check=True)
                time.sleep(.5)
                subprocess.run(['xdotool', 'key', 'Return'], check=True)
                for key in ['alt+2', 'alt+3', 'alt+4', 'alt+5', 'alt+6', 'alt+1'] * 3:
                    subprocess.run(['xdotool', 'key', key], check=True)
                subprocess.run(['xdotool', 'key', 'ctrl+Return'], check=True)
                output, errors = app.communicate(timeout=8)
                self.assertEqual(app.returncode, 0, errors)
                self.assertEqual(output.splitlines(), ['edit.py'])
                self.assertNotIn('Traceback', errors)
            finally:
                if app.poll() is None:
                    app.terminate()
                    app.communicate(timeout=5)


class StableChoiceIdentityTests(unittest.TestCase):
    def test_identical_labels_keep_distinct_ids_through_filter_and_reply(self):
        identities = ['root-a:source-a:item-a', 'root-a:source-b:item-a']
        request_data = {
            'arguments': ['-dmenu', '-multi-select', '-choice-ids',
                          base64.b64encode(json.dumps(identities).encode()).decode()],
            'items': ['Same display label', 'Same display label'],
        }
        self.assertEqual(picker.choice_ids(request_data), identities)
        selection = picker.MultiSelection(request_data['items'], item_ids=identities)
        selection.toggle_identity(identities[1])
        self.assertEqual(selection.visible('same display'), [
            (0, 'Same display label'), (1, 'Same display label')])
        self.assertEqual(selection.values(), [identities[1]])
        self.assertEqual(selection.panel_items(), ['Same display label'])
        self.assertEqual(picker.menu_reply_value(request_data, selection.values()), identities[1])
        self.assertTrue(picker.multi_right_moves_to_done(identities[1], identities[1]))


class PromptOutputTests(unittest.TestCase):
    script = Path(__file__).resolve().parents[1] / 'prompt_picker.sh'
    scanner_script = script.with_name('project_candidate_scanner.py')
    inventory = ('MD | Readme | README.md\n'
                 'PY | Picker UI | picker_ui.py\n'
                 'SH | Picker Script | prompt_picker.sh\n')

    @classmethod
    def setUpClass(cls):
        try:
            with tempfile.TemporaryDirectory(prefix='picker-socket-check-') as tmp:
                probe = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
                try:
                    probe.bind(str(Path(tmp) / 'probe.sock'))
                finally:
                    probe.close()
        except OSError as error:
            raise unittest.SkipTest(f'local Unix sockets are unavailable: {error}')

    def run_prompt(self, action, groups=(), with_inventory=True,
                   clipboard_fails=False, expected_return=0, expected_error=None):
        with tempfile.TemporaryDirectory(prefix='picker-output-test-') as tmp:
            root = Path(tmp)
            if with_inventory:
                for row in self.inventory.splitlines():
                    relative = row.split('|')[-1].strip()
                    candidate = root / relative
                    candidate.parent.mkdir(parents=True, exist_ok=True)
                    if not candidate.exists():
                        candidate.write_text('# Sample\n' if candidate.suffix == '.md' else 'sample\n')
            script_copy = root / 'prompt_picker.sh'
            shutil.copyfile(self.script, script_copy)
            shutil.copyfile(self.script.with_name('default-prompts.tsv'),
                            root / 'default-prompts.tsv')
            seed = root / 'default-prompts.tsv'
            rows = []
            for line in seed.read_text().splitlines():
                fields = line.split('\t')
                if not line.startswith('#') and len(fields) >= 8 and fields[3] == 'Yes':
                    body = base64.b64decode(fields[7]).decode()
                    if '{{TARGET_ITEMS}}' not in body:
                        fields[7] = base64.b64encode(
                            (body + '\n{{TARGET_ITEMS}}').encode()).decode()
                rows.append('\t'.join(fields))
            seed.write_text('\n'.join(rows) + '\n')
            shutil.copyfile(self.script.with_name('picker_ui.py'), root / 'picker_ui.py')
            shutil.copyfile(self.scanner_script, root / 'project_candidate_scanner.py')
            shutil.copyfile(self.script.with_name('prompt_assembly.py'), root / 'prompt_assembly.py')
            shutil.copyfile(self.script.with_name('prompt_groups.py'), root / 'prompt_groups.py')
            if action == 'Create':
                config = root / 'config' / 'prompt-picker'
                config.mkdir(parents=True)
                encode = lambda value: base64.b64encode(value.encode()).decode()
                record = ('state.fixture', encode('4. STATE.md'), encode('Create'),
                          'No', '-', 'No', '-', encode('Describe the current status in STATE.md.'),
                          'No', encode('Enter your input:'), encode('{{USER_INPUT}}'),
                          'bottom', 'bottom', 'bottom', 'No', 'No', 'bottom')
                (config / 'custom-prompts.tsv').write_text('\t'.join(record) + '\n')
            bindir = root / 'bin'
            bindir.mkdir()
            clipboard = bindir / 'xclip'
            clipboard.write_text('#!/bin/sh\n' +
                                 ('exit 1\n' if clipboard_fails else 'cat >/dev/null\n'))
            clipboard.chmod(0o755)
            server_path = str(root / 'menu.sock')
            server = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            server.bind(server_path)
            server.listen(1)
            server.settimeout(.2)
            stop = threading.Event()
            seen = []
            server_errors = []

            def selected_rows(request, requested):
                paths = [row.rsplit('|', 1)[-1].strip() if '|' in row else row
                         for row in requested]
                return '\n'.join(item for item in request['items']
                                  if any(path in item for path in paths))

            def serve():
                group_number = 0
                prompt_selected = False
                confirmed = False
                while not stop.is_set():
                    try:
                        connection, _ = server.accept()
                    except socket.timeout:
                        continue
                    except OSError:
                        return
                    with connection:
                        request = json.loads(connection.makefile('rb').readline())
                        seen.append(request)
                        args = request['arguments']
                        title = args[args.index('-p') + 1] if '-p' in args else ''
                        if title == 'Action for target:':
                            answer = action
                        elif title == 'Prompts:':
                            if prompt_selected:
                                answer = None
                            elif action == 'Create':
                                answer = '4. STATE.md'
                            elif 'Markdown' in action:
                                answer = 'Markdown'
                            elif 'Backup File' in action:
                                answer = '10. File Operations'
                            else:
                                answer = action
                            prompt_selected = True
                        elif title == 'STATE.md:':
                            answer = None if confirmed else '0'
                        elif title == 'Markdown:':
                            answer = '0'
                        elif title == 'File Operations:':
                            answer = next(str(index) for index, item in enumerate(request['items'])
                                          if 'Backup' in item)
                        elif title in ('Select target project items:', 'Select File project items:'):
                            requested = groups[group_number] if group_number < len(groups) else []
                            group_number += 1
                            answer = selected_rows(request, requested)
                        elif title == 'Prompt action:':
                            answer = 'Generate prompt'
                            confirmed = True
                        elif title == 'Generate prompt:':
                            answer = 'Generate prompt'
                        else:
                            server_errors.append(f'Unexpected menu: {title}')
                            answer = ''
                        answer = stable_answer(request, answer)
                        response = {'cancel': True} if answer is None else {'value': answer}
                        connection.sendall((json.dumps(response) + '\n').encode())

            thread = threading.Thread(target=serve, daemon=True)
            thread.start()
            environment = os.environ.copy()
            environment.update(PICKER_TEST_MODE='1', PICKER_ACTIVE_WIN='', PICKER_SOCKET=server_path,
                               PICKER_GENERATION='output-test', XDG_CONFIG_HOME=str(root / 'config'),
                               PATH=str(bindir) + ':' + environment['PATH'])
            process = None
            try:
                process = subprocess.run(['bash', str(script_copy), '--worker'], cwd=root, env=environment,
                                         capture_output=True, text=True, timeout=10)
            finally:
                stop.set()
                server.close()
                thread.join(timeout=1)
            self.assertFalse(server_errors, server_errors)
            self.assertIsNotNone(process)
            self.assertEqual(process.returncode, expected_return, process.stderr)
            self.assertTrue(process.stdout.strip(), 'prompt output must be non-empty')
            if expected_error:
                self.assertIn(expected_error, process.stderr)
            titles = [request['arguments'][request['arguments'].index('-p') + 1]
                      for request in seen]
            self.assertEqual(titles[0], 'Prompts:')
            self.assertNotIn('Select project inventory:', titles)
            self.assertNotIn('Select File or Action:', titles)
            self.assertNotIn('No file list found:', titles)
            if clipboard_fails:
                self.assertIn('Prompt action:', titles)
                self.assertIn('STATE.md:', titles[titles.index('Prompt action:') + 1:])
            else:
                self.assertEqual(titles[-1], 'Prompt action:')
            return process.stdout

    def test_no_file_prompt_is_printed(self):
        output = self.run_prompt('Create', with_inventory=False)
        self.assertIn('STATE.md', output)
        self.assertIn('current status', output)

    def test_single_file_prompt_contains_selected_path(self):
        output = self.run_prompt('8. Fix Markdown', groups=[['MD | Readme | README.md']])
        self.assertIn('the file `README.md` at the root of the project', output)

    def test_multi_file_one_group_contains_all_selected_paths(self):
        output = self.run_prompt('18. Backup File', groups=[[
            'MD | Readme | README.md', 'PY | Picker UI | picker_ui.py']])
        self.assertIn('the file `README.md` at the root of the project', output)
        self.assertIn('the file `picker_ui.py`', output)

    def test_clipboard_failure_still_prints_prompt_and_reports_error(self):
        output = self.run_prompt('Create', with_inventory=False,
                                 clipboard_fails=True, expected_return=0,
                                 expected_error='Could not copy the prompt to the clipboard.')
        self.assertIn('STATE.md', output)


class SavedPromptRuntimeInputTests(unittest.TestCase):
    script = Path(__file__).resolve().parents[1] / 'prompt_picker.sh'

    @staticmethod
    def encoded(value):
        return base64.b64encode(value.encode()).decode()

    def run_saved_prompt(self, body, user_input=None, placeholder='{{TASK}}',
                         targets=False, references=False, input_placement='bottom',
                         target_placement=None, source_placement=None,
                         input_label='Describe the task:', item_sources=None,
                         target_label='', reference_label='', input_mode='manual',
                         input_source='tree', input_format='default', input_choice=None,
                         initialize_git=True, per_target=False, selected_targets=None,
                         mapping_operator=None, reference_per_target=False,
                         reference_mapping_operator='arrow', selected_references=None,
                         mapping_method='Choose items for each Target', expected_error=None,
                         recovery_answers=None, automatic_reference_answers=None,
                         automatic_input_answers=None):
        with tempfile.TemporaryDirectory(prefix='picker-runtime-input-') as directory:
            root = Path(directory)
            (root / 'notes.md').write_text('# Project notes\n## Details\n', encoding='utf-8')
            (root / 'src.py').write_text('target content', encoding='utf-8')
            (root / 'folder').mkdir()
            if initialize_git and input_source in ('git_changed', 'git_branches'):
                subprocess.run(['git', 'init', '-q', '-b', 'test-branch', str(root)], check=True)
                subprocess.run(['git', '-C', str(root), 'config', 'user.email', 'test@example.com'], check=True)
                subprocess.run(['git', '-C', str(root), 'config', 'user.name', 'Test'], check=True)
                subprocess.run(['git', '-C', str(root), 'commit', '-q', '--allow-empty', '-m', 'initial'], check=True)
            shutil.copyfile(self.script, root / 'prompt_picker.sh')
            shutil.copyfile(self.script.with_name('picker_ui.py'), root / 'picker_ui.py')
            shutil.copyfile(self.script.with_name('project_candidate_scanner.py'),
                            root / 'project_candidate_scanner.py')
            shutil.copyfile(self.script.with_name('prompt_assembly.py'), root / 'prompt_assembly.py')
            config = root / 'config' / 'prompt-picker'
            config.mkdir(parents=True)
            record_fields = [
                'runtime-prompt', self.encoded('Runtime Input'), self.encoded('Task Prompt'),
                'Yes' if targets else 'No', '-',
                'Yes' if references else 'No', '-',
                self.encoded(body), 'Yes', self.encoded(input_label),
                self.encoded(placeholder),
            ]
            if (input_placement is not None or target_placement is not None or
                    source_placement is not None):
                record_fields.append(input_placement or 'bottom')
            if target_placement is not None or source_placement is not None:
                record_fields.extend((target_placement or 'bottom', source_placement or 'bottom'))
            if item_sources or target_label or reference_label:
                sources = item_sources or ('tree',)
                record_fields.extend(('No', 'No', 'bottom', sources[0],
                                      'bottom', *sources[1:]))
                if target_label or reference_label:
                    if len(sources) == 1:
                        record_fields.append(sources[0])
                    record_fields.extend((
                        self.encoded(target_label) or '-',
                        self.encoded(reference_label) or '-'))
            if input_mode != 'manual' or input_format != 'default' or per_target or reference_per_target:
                record_fields = record_fields[:11] + [input_placement or 'bottom',
                    target_placement or 'bottom', source_placement or 'bottom',
                    'No', 'No', 'bottom', 'tree', 'bottom', 'tree', '-', '-',
                    'default', 'default', input_format, 'default', 'default',
                    input_mode, input_source]
            if per_target:
                record_fields.append('Multi' if per_target == 'Multi' else 'Yes')
                if mapping_operator is not None:
                    record_fields.append(mapping_operator)
            if reference_per_target:
                if not per_target:
                    record_fields.append('No')
                if not per_target or mapping_operator is None:
                    record_fields.append('arrow')
                record_fields.extend(('Multi' if reference_per_target == 'Multi' else 'Yes',
                                      reference_mapping_operator))
            record = '\t'.join(record_fields)
            database = config / 'custom-prompts.tsv'
            database.write_text(record + '\n', encoding='utf-8')
            clipboard_log = root / 'clipboard.txt'
            bindir = root / 'bin'
            bindir.mkdir()
            clipboard = bindir / 'xclip'
            clipboard.write_text('#!/bin/sh\ncat >> "$CLIPBOARD_LOG"\n', encoding='utf-8')
            clipboard.chmod(0o755)
            socket_path = str(root / 'menu.sock')
            server = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            server.bind(socket_path)
            server.listen(1)
            server.settimeout(.2)
            stopped = threading.Event()
            requests = []
            errors = []
            input_answers = iter(user_input if isinstance(user_input, list) else [user_input])
            reference_answers = iter(selected_references or [])
            recoveries = iter(recovery_answers or ['Cancel'])
            automatic_references = iter(automatic_reference_answers or [selected_references])
            automatic_inputs = iter(automatic_input_answers or [input_choice])
            def serve():
                while not stopped.is_set():
                    try:
                        connection, _ = server.accept()
                    except socket.timeout:
                        continue
                    except OSError:
                        return
                    with connection:
                        request_data = json.loads(connection.makefile('rb').readline())
                        requests.append(request_data)
                        args = request_data['arguments']
                        title = args[args.index('-p') + 1]
                        if title == 'Automatic matching:':
                            answer = next(recoveries, 'Cancel')
                        elif title in ('Reference mapping:', 'User Input mapping:'):
                            answer = mapping_method
                        elif (title.startswith('Select ') and
                                title.endswith(' project items:')):
                            answer = next((item for item in request_data['items']
                                           if title == 'Select User Input project items:' and
                                           isinstance(input_choice, str) and input_choice in item),
                                          request_data['items'][0])
                            if title == 'Select target project items:' and selected_targets:
                                answer = '\n'.join(next(item for item in request_data['items']
                                                        if name in item) for name in selected_targets)
                            if title.startswith('Select Reference for ') and selected_references:
                                name = next(reference_answers)
                                names = name if isinstance(name, list) else [name]
                                answer = '\n'.join(next(item for item in request_data['items']
                                                        if value in item) for value in names)
                            elif title.lower() == 'select reference project items:' and selected_references:
                                selection = next(automatic_references)
                                answer = '\n'.join(next(item for item in request_data['items']
                                                        if value in item) for value in selection)
                            elif title == 'Select User Input project items:' and isinstance(input_choice, list):
                                selection = next(automatic_inputs)
                                answer = '\n'.join(next(item for item in request_data['items']
                                                        if value in item) for value in selection)
                        elif title in ((input_label.strip() or 'Enter your input:'),
                                       'Manual input — ' + (input_label.strip() or 'Enter your input:')) or (
                                           per_target and ' — ' in title and
                                           (title.startswith(input_label) or title.startswith('Manual input — '))):
                            answer = next(input_answers, None)
                        elif title == 'Prompt action:':
                            answer = 'Generate prompt'
                        else:
                            errors.append(f'Unexpected menu: {title}')
                            answer = None
                        answer = stable_answer(request_data, answer)
                        response = ({'cancel': True} if answer is None else
                                    {'value': answer})
                        connection.sendall((json.dumps(response) + '\n').encode())
                        if title == 'Prompt action:' or answer is None:
                            return

            thread = threading.Thread(target=serve, daemon=True)
            thread.start()
            prefix = self.script.read_text(encoding='utf-8').split(
                '\nshow_prompts_menu || exit 1\n', 1)[0]
            suffix = (
                'run_saved_prompt "runtime-prompt"\n')
            script = root / 'run_saved.sh'
            script.write_text(prefix + suffix, encoding='utf-8')
            environment = os.environ.copy()
            environment.update(
                PICKER_TEST_MODE='1', PICKER_ACTIVE_WIN='',
                PICKER_SOCKET=socket_path, PICKER_GENERATION='runtime-input-test',
                XDG_CONFIG_HOME=str(root / 'config'), CLIPBOARD_LOG=str(clipboard_log),
                PATH=str(bindir) + ':' + environment['PATH'])
            try:
                process = subprocess.run(['bash', str(script), '--worker'], cwd=root, env=environment,
                                         capture_output=True, text=True, timeout=10)
            finally:
                stopped.set()
                server.close()
                thread.join(timeout=1)
            self.assertEqual(process.returncode, 0, process.stderr)
            self.assertFalse(errors, errors)
            if expected_error:
                self.assertIn(expected_error, process.stderr)
            return (process.stdout, requests,
                    clipboard_log.read_text(encoding='utf-8') if clipboard_log.exists() else None,
                    database.read_text(encoding='utf-8'), record)

    def test_source_modes_use_existing_candidates(self):
        for source, choice, expected in (
                ('tree', 'folder', 'the folder "folder" in the root of the project'),
                ('tree', 'src.py', 'the file "src.py" at the root of the project'),
                ('markdown', 'Details', 'section "Details" in "notes.md" at the root of the project'),
                ('git_changed', 'src.py', 'the file "src.py" at the root of the project'),
                ('git_branches', 'test-branch', 'git branch "test-branch"')):
            with self.subTest(source=source, choice=choice):
                output, requests, _, _, _ = self.run_saved_prompt(
                    '{{USER_INPUT}}', placeholder='{{USER_INPUT}}', input_mode='source',
                    input_source=source, input_choice=choice, input_format='backticks')
                self.assertIn('`' + expected + '`', output)
                self.assertFalse(any('Describe the task:' in request['arguments']
                                     for request in requests))

    def test_per_target_inputs_pair_single_and_multiple_targets(self):
        for targets, values in ((['src.py'], ['new.py']),
                                (['src.py', 'notes.md'], ['new.py', 'new.md'])):
            with self.subTest(targets=targets):
                output, requests, clipboard, _, _ = self.run_saved_prompt(
                    '{{PER_TARGET_INPUT_MAPPING}}', values, targets=True, per_target=True,
                    selected_targets=targets, input_format='backticks')
                for target, value in zip(targets, values):
                    self.assertIn(f'the file "{target}" at the root of the project -> `{value}`', output)
                self.assertEqual(output.count(' -> '), len(targets))
                self.assertIsNotNone(clipboard)
                self.assertEqual(sum(' — ' in request['arguments'][request['arguments'].index('-p') + 1]
                                     for request in requests), len(targets))

    def test_per_target_cancel_or_empty_does_not_generate(self):
        for values in (['first', None], ['first', '']):
            with self.subTest(values=values):
                output, requests, clipboard, _, _ = self.run_saved_prompt(
                    '{{TASK}}', values, targets=True, per_target=True,
                    selected_targets=['src.py', 'notes.md'])
                self.assertEqual(output, '')
                self.assertIsNone(clipboard)
                self.assertFalse(any('Prompt action:' in request['arguments'] for request in requests))

    def test_per_target_source_modes_collect_for_each_target(self):
        for mode, values in (('source', None), ('source_manual', ['first', 'second'])):
            with self.subTest(mode=mode):
                output, requests, clipboard, _, _ = self.run_saved_prompt(
                    '{{PER_TARGET_INPUT_MAPPING}}', values, targets=True, per_target=True,
                    selected_targets=['src.py', 'notes.md'], input_mode=mode)
                self.assertEqual(output.count(' -> '), 2)
                self.assertIsNotNone(clipboard)
                source_menus = [request for request in requests if any(
                    title.startswith('Select User Input for ') for title in request['arguments'])]
                self.assertEqual(len(source_menus), 2)
                if mode == 'source_manual':
                    self.assertIn('Manual input:\nfirst', output)
                    self.assertIn('Manual input:\nsecond', output)

    def test_mapping_operators_in_runtime_and_preview(self):
        for operator, label in prompt_assembly.MAPPING_OPERATORS.items():
            for mode in ('manual', 'source', 'source_manual'):
                with self.subTest(operator=operator, mode=mode):
                    output, _, clipboard, _, _ = self.run_saved_prompt(
                        '{{PER_TARGET_INPUT_MAPPING}}', ['value'] if mode != 'source' else None,
                        targets=True, per_target=True, selected_targets=['src.py'],
                        input_mode=mode, mapping_operator=operator, input_format='backticks')
                    self.assertIn('the file "src.py" at the root of the project ' + label + ' ', output)
                    self.assertNotIn('Target:', output)
                    self.assertNotIn('User Input:', output)
                    self.assertIsNotNone(clipboard)
                    _, preview = prompt_assembly.sample_assembly('{{PER_TARGET_INPUT_MAPPING}}', {
                        'targets': 'Yes', 'requires_user_input': 'Yes',
                        'per_target_user_input': 'Yes', 'input_mode': mode,
                        'mapping_operator': operator})
                    self.assertIn('- item1 ' + label + ' ', preview)
                    self.assertNotIn('{{PER_TARGET_INPUT_MAPPING}}', preview)
        for operator in ('', 'invalid'):
            output, _, _, _, _ = self.run_saved_prompt(
                '{{PER_TARGET_INPUT_MAPPING}}', ['value'], targets=True, per_target=True,
                selected_targets=['src.py'], mapping_operator=operator)
            self.assertIn(' -> ', output)

    def test_per_target_flag_without_targets_uses_global_input(self):
        output, _, clipboard, _, _ = self.run_saved_prompt(
            '{{TASK}}', 'global value', per_target=True)
        self.assertIn('global value', output)
        self.assertNotIn('Target:', output)
        self.assertIsNotNone(clipboard)

    def test_per_target_preview_and_validation(self):
        _, preview = prompt_assembly.sample_assembly('{{PER_TARGET_INPUT_MAPPING}}', {
            'targets': 'Yes', 'requires_user_input': 'Yes', 'per_target_user_input': 'Yes',
            'input_format': 'backticks', 'input_prompt_label': 'New Name'})
        self.assertIn('- item1 -> `sample_val_1`\n- item2 -> `sample_val_2`', preview)
        self.assertNotIn('{{PER_TARGET_INPUT_MAPPING}}', preview)
        for label in ('', '  ', 'Enter your input:', 'New Name'):
            self.assertEqual(prompt_assembly.format_input_pair('file', 'name', 'backticks', label),
                             '- file -> `name`')
        self.assertEqual(prompt_assembly.format_input_pair('file', 'name', 'raw'),
                         '- file -> name')
        _, fallback = prompt_assembly.sample_assembly('Body', {
            'targets': 'Yes', 'requires_user_input': 'Yes', 'per_target_user_input': 'Yes',
            'input_format': 'backticks', 'input_placement': 'bottom'})
        self.assertEqual(fallback, 'Body')
        for target, value in (('', 'name'), ('target', ''), ('target', '  ')):
            with self.assertRaises(ValueError):
                prompt_assembly.format_input_pair(target, value)
        _, disabled = prompt_assembly.sample_assembly('{{PER_TARGET_INPUT_MAPPING}}', {
            'targets': 'No', 'requires_user_input': 'Yes', 'per_target_user_input': 'Yes'})
        self.assertEqual(disabled, '{{PER_TARGET_INPUT_MAPPING}}')

    def test_per_target_reference_runtime_and_preview(self):
        output, requests, clipboard, _, _ = self.run_saved_prompt(
            '{{PER_TARGET_REFERENCE_MAPPING}}', 'details', targets=True, references=True,
            selected_targets=['src.py', 'notes.md'], reference_per_target=True,
            reference_mapping_operator='syncs_with', selected_references=['notes.md', 'src.py'])
        self.assertEqual(output.count(' syncs with '), 2)
        self.assertEqual(output.count('Reference only — read-only'), 2)
        self.assertRegex(output, r'"src\.py" at the root of the project syncs with [^\n]*"notes\.md"')
        self.assertRegex(output, r'"notes\.md" at the root of the project syncs with [^\n]*"src\.py"')
        self.assertIsNotNone(clipboard)
        self.assertEqual(sum('Select Reference for ' in arg for request in requests
                             for arg in request['arguments']), 2)
        _, preview = prompt_assembly.sample_assembly('{{PER_TARGET_REFERENCE_MAPPING}}', {
            'targets': 'Yes', 'references': 'Yes', 'reference_per_target': 'Yes',
            'reference_mapping_operator': 'syncs_with', 'reference_format': 'backticks'})
        self.assertIn('- item1 syncs with `reference1`', preview)

    def test_multiple_values_per_target_runtime_and_preview(self):
        output, _, clipboard, _, _ = self.run_saved_prompt(
            '{{PER_TARGET_INPUT_MAPPING}}\n{{PER_TARGET_REFERENCE_MAPPING}}', ['first\nsecond', 'second\nthird'],
            targets=True, references=True, per_target='Multi', reference_per_target='Multi',
            selected_targets=['src.py', 'notes.md'],
            selected_references=[['src.py', 'notes.md'], ['notes.md']])
        self.assertIn('first, second', output)
        self.assertIn('second, third', output)
        self.assertEqual(output.count('Reference only — read-only'), 3)
        self.assertIsNotNone(clipboard)
        _, preview = prompt_assembly.sample_assembly('{{PER_TARGET_INPUT_MAPPING}}\n{{PER_TARGET_REFERENCE_MAPPING}}', {
            'targets': 'Yes', 'references': 'Yes', 'requires_user_input': 'Yes',
            'reference_per_target': 'Multi', 'per_target_user_input': 'Multi'})
        self.assertIn('reference1', preview)
        self.assertIn('sample_val_2', preview)

    def test_automatic_mapping_broadcast_and_pairwise(self):
        for references, manual, expected in (
                (['notes.md'], 'shared', [('src.py', 'notes.md', 'shared'),
                                          ('notes.md', 'notes.md', 'shared')]),
                (['notes.md', 'src.py'], 'first\nsecond',
                 [('src.py', 'notes.md', 'first'), ('notes.md', 'src.py', 'second')])):
            with self.subTest(references=references, manual=manual):
                output, requests, clipboard, _, _ = self.run_saved_prompt(
                    '{{PER_TARGET_INPUT_MAPPING}}\n{{PER_TARGET_REFERENCE_MAPPING}}', manual, targets=True, references=True,
                    per_target=True, reference_per_target=True,
                    selected_targets=['src.py', 'notes.md'], selected_references=references,
                    mapping_method='Automatically match selections')
                for target, reference, value in expected:
                    self.assertRegex(output, rf'"{re.escape(target)}" at the root of the project -> [^\n]*"{re.escape(reference)}"')
                    self.assertIn(f'the file "{target}" at the root of the project -> {value}', output)
                self.assertIsNotNone(clipboard)
                confirmation = next(request for request in requests
                                    if 'Prompt action:' in request['arguments'])
                summary = confirmation['arguments'][confirmation['arguments'].index('-summary') + 1]
                self.assertIn('Reference mappings:', summary)
                self.assertIn('User Input mappings:', summary)
                self.assertIn('the file "src.py" at the root of the project ->', summary)

    def test_ordinary_context_and_both_mappings_are_independent_at_runtime(self):
        body = ('Targets: {{TARGET_ITEMS}}\nInputs: {{USER_INPUT}}\n'
                'References: {{REFERENCE_ITEMS}}\nInput pairs: {{PER_TARGET_INPUT_MAPPING}}\n'
                'Reference pairs: {{PER_TARGET_REFERENCE_MAPPING}}')
        output, _, clipboard, _, _ = self.run_saved_prompt(
            body, 'first\nsecond', targets=True, references=True, per_target=True,
            reference_per_target=True, selected_targets=['src.py', 'notes.md'],
            selected_references=['notes.md', 'src.py'],
            mapping_method='Automatically match selections')
        self.assertIsNotNone(clipboard)
        targets, rest = output.split('\nInputs: ', 1)
        inputs, rest = rest.split('\nReferences: ', 1)
        references, rest = rest.split('\nInput pairs: ', 1)
        input_pairs, reference_pairs = rest.split('\nReference pairs: ', 1)
        self.assertNotIn(' -> ', targets + inputs + references)
        self.assertIn('first', inputs)
        self.assertIn('Reference only', references)
        self.assertIn('the file "src.py" at the root of the project -> first', input_pairs)
        self.assertIn('the file "src.py" at the root of the project ->', reference_pairs)

    def test_automatic_source_input_and_mismatched_counts(self):
        output, _, clipboard, _, _ = self.run_saved_prompt(
            '{{PER_TARGET_INPUT_MAPPING}}', targets=True, per_target=True, input_mode='source',
            selected_targets=['src.py', 'notes.md'], input_choice=['notes.md', 'src.py'],
            mapping_method='Automatically match selections')
        self.assertIn('the file "src.py" at the root of the project -> the file "notes.md" at the root of the project', output)
        self.assertIn('the file "notes.md" at the root of the project -> the file "src.py" at the root of the project', output)
        self.assertIsNotNone(clipboard)
        output, _, clipboard, _, _ = self.run_saved_prompt(
            '{{PER_TARGET_INPUT_MAPPING}}', 'one\ntwo\nthree', targets=True, per_target=True,
            selected_targets=['src.py', 'notes.md'],
            mapping_method='Automatically match selections')
        self.assertEqual(output, '')
        self.assertIsNone(clipboard)
        output, _, clipboard, _, _ = self.run_saved_prompt(
            '{{PER_TARGET_REFERENCE_MAPPING}}', 'unused', targets=True, references=True,
            reference_per_target=True, selected_targets=['src.py', 'notes.md'],
            selected_references=['notes.md', 'src.py', 'folder'],
            mapping_method='Automatically match selections')
        self.assertEqual(output, '')
        self.assertIsNone(clipboard)

    def test_mapping_recovery_paths(self):
        for initial in (['notes.md', 'src.py', 'folder'], ['notes.md', 'src.py']):
            targets = ['src.py', 'notes.md'] if len(initial) == 3 else ['src.py', 'notes.md', 'folder']
            for recovery in ('Cancel', 'Choose items for each Target', 'Change automatic selections'):
                with self.subTest(initial=initial, recovery=recovery):
                    output, requests, clipboard, _, _ = self.run_saved_prompt(
                        '{{PER_TARGET_REFERENCE_MAPPING}}', 'unused', targets=True, references=True,
                        reference_per_target=True, selected_targets=targets,
                        selected_references=['notes.md'] * len(targets),
                        automatic_reference_answers=[initial, ['notes.md']],
                        recovery_answers=[recovery], mapping_method='Automatically match selections')
                    dialog = next(request for request in requests if '-mapping-recovery' in request['arguments'])
                    message = dialog['arguments'][dialog['arguments'].index('-mapping-recovery') + 1]
                    self.assertIn(f'{len(initial)} References for {len(targets)} Targets', message)
                    if recovery == 'Cancel':
                        self.assertEqual(output, '')
                        self.assertIsNone(clipboard)
                    else:
                        self.assertIsNotNone(clipboard)
                        self.assertEqual(output.count('Reference only — read-only'), len(targets))
                        self.assertEqual(sum('Select Reference project items:' in req['arguments'] for req in requests),
                                         2 if recovery == 'Change automatic selections' else 1)

    def test_user_input_mapping_recovery(self):
        for recovery in ('Cancel', 'Choose items for each Target', 'Change automatic selections'):
            with self.subTest(recovery=recovery):
                values = ['one\ntwo\nthree', 'first', 'second'] if recovery == 'Choose items for each Target' else ['one\ntwo\nthree', 'shared']
                output, requests, clipboard, _, _ = self.run_saved_prompt(
                    '{{PER_TARGET_INPUT_MAPPING}}', values, targets=True, per_target=True,
                    selected_targets=['src.py', 'notes.md'], recovery_answers=[recovery],
                    mapping_method='Automatically match selections')
                self.assertTrue(any('-mapping-recovery' in req['arguments'] for req in requests))
                if recovery == 'Cancel':
                    self.assertEqual(output, '')
                    self.assertIsNone(clipboard)
                else:
                    self.assertIsNotNone(clipboard)
                    self.assertIn('the file "src.py" at the root of the project ->', output)
                    self.assertIn('the file "notes.md" at the root of the project ->', output)

    def test_mapping_dialog_dismissals_cancel(self):
        for response in (-4, -6, -7, 0):
            self.assertEqual(picker.mapping_recovery_response(response, 2, 1), 'Cancel')
        self.assertEqual(picker.mapping_recovery_response(2, 2, 1), 'Choose items for each Target')
        self.assertEqual(picker.mapping_recovery_response(1, 2, 1), 'Change automatic selections')

    def test_source_input_mapping_retries_after_mismatch(self):
        output, requests, clipboard, _, _ = self.run_saved_prompt(
            '{{PER_TARGET_INPUT_MAPPING}}', targets=True, per_target=True, input_mode='source',
            selected_targets=['src.py', 'notes.md'], input_choice=['src.py'],
            automatic_input_answers=[['src.py', 'notes.md', 'folder'], ['notes.md']],
            recovery_answers=['Change automatic selections'],
            mapping_method='Automatically match selections')
        self.assertTrue(any('-mapping-recovery' in req['arguments'] for req in requests))
        self.assertIsNotNone(clipboard)
        self.assertIn('the file "src.py" at the root of the project -> the file "notes.md" at the root of the project', output)
        self.assertIn('the file "notes.md" at the root of the project -> the file "notes.md" at the root of the project', output)

    def test_single_target_accepts_multiple_items_for_both_roles(self):
        output, _, clipboard, _, _ = self.run_saved_prompt(
            '{{PER_TARGET_INPUT_MAPPING}}\n{{PER_TARGET_REFERENCE_MAPPING}}', 'one\ntwo', targets=True, references=True,
            per_target=True, reference_per_target=True, selected_targets=['src.py'],
            selected_references=[['notes.md', 'src.py']])
        self.assertIn('the file "src.py" at the root of the project -> one, two', output)
        self.assertEqual(output.count('Reference only — read-only'), 2)
        self.assertIsNotNone(clipboard)

    def test_automatic_source_manual_broadcasts_each_component(self):
        output, _, clipboard, _, _ = self.run_saved_prompt(
            '{{PER_TARGET_INPUT_MAPPING}}', 'first\nsecond', targets=True, per_target=True,
            input_mode='source_manual', selected_targets=['src.py', 'notes.md'],
            input_choice=['src.py'], mapping_method='Automatically match selections')
        self.assertIn('the file "src.py" at the root of the project -> Selected item:\nthe file "src.py" at the root of the project\nManual input:\nfirst', output)
        self.assertIn('the file "notes.md" at the root of the project -> Selected item:\nthe file "src.py" at the root of the project\nManual input:\nsecond', output)
        self.assertIsNotNone(clipboard)

    def test_resolved_mapping_preview_preserves_formatted_values(self):
        references = '- target1 -> ref1, ref2\n- target2 -> ref2'
        inputs = '- target1 -> `one, two`\n- target2 -> `two`'
        _, preview = prompt_assembly.sample_assembly('{{PER_TARGET_REFERENCE_MAPPING}}\n{{PER_TARGET_INPUT_MAPPING}}', {
            'targets': 'Yes', 'references': 'Yes', 'requires_user_input': 'Yes',
            'reference_per_target': 'Yes', 'per_target_user_input': 'Yes',
            'reference_mapping': references, 'input_mapping': inputs, 'input_format': 'backticks'})
        self.assertTrue(preview.endswith(references + '\n' + inputs))

    def test_editor_uses_only_one_mapping_toggle_per_role(self):
        source = path.read_text(encoding='utf-8')
        self.assertIn("Gtk.CheckButton(label='Per-Target Input')", source)
        self.assertIn("Gtk.CheckButton(label='Per-Target Reference')", source)
        self.assertNotIn('Allow multiple values per Target', source)
        self.assertNotIn('Allow multiple References per Target', source)

    def test_source_and_manual_are_distinct_at_fallback(self):
        output, _, _, _, _ = self.run_saved_prompt(
            '{{TASK}} Body', 'Manual details', input_mode='source_manual',
            input_choice='folder', input_placement='top')
        self.assertIn('Selected item:\nthe folder "folder" in the root of the project\nManual input:\nManual details', output)
        self.assertLess(output.index('Selected item:'), output.index('Body'))

    def test_invalid_user_input_selection_is_rejected(self):
        for candidates in ([], [{'item': {'prompt_reference': {'kind': 'unknown'}}}],
                           [{'item': {'prompt_reference': {'kind': 'file', 'path': ''}}}]):
            with self.subTest(candidates=candidates), self.assertRaises(ValueError):
                prompt_assembly.user_input_selection(candidates)

    def test_unavailable_branch_source_stops_without_clipboard_output(self):
        output, requests, clipboard, _, _ = self.run_saved_prompt(
            '{{USER_INPUT}}', placeholder='{{USER_INPUT}}', input_mode='source',
            input_source='git_branches', initialize_git=False)
        self.assertEqual(output, '')
        self.assertIsNone(clipboard)
        self.assertFalse(any('Prompt action:' in request['arguments'] for request in requests))

    def test_mode_preview_uses_formatted_canonical_token(self):
        for mode in ('manual', 'source', 'source_manual'):
            with self.subTest(mode=mode):
                _, preview = prompt_assembly.sample_assembly('{{USER_INPUT}}', {
                    'requires_user_input': 'Yes', 'input_mode': mode,
                    'input_format': 'double_quotes'})
                if mode == 'source_manual':
                    self.assertEqual(preview, '"Selected item:\n{{USER_INPUT}}\n'
                                              'Manual input:\n{{USER_INPUT}}"')
                else:
                    self.assertEqual(preview, '"{{USER_INPUT}}"')

    def test_custom_placeholder_also_replaces_canonical_token(self):
        result = prompt_assembly.assemble_prompt(
            '{{USER_INPUT}} {{TASK}}', requires_user_input=True, placeholder='{{TASK}}',
            user_input='value', target_references='', reference_items='')
        self.assertEqual(result, 'value value')

    def test_saved_prompt_filters_candidates_independently_and_supports_shared_legacy_source(self):
        for sources in (('tree', 'markdown'), ('markdown', 'tree'), ('markdown',)):
            with self.subTest(sources=sources):
                _output, requests, _clipboard, _database, _record = self.run_saved_prompt(
                    '{{TARGET_ITEMS}} {{REFERENCE_ITEMS}} {{TASK}}', 'Review',
                    targets=True, references=True, target_placement='top',
                    source_placement='top', item_sources=sources)
                menus = {request['arguments'][request['arguments'].index('-p') + 1]:
                         request['items'] for request in requests}
                for role, source in zip(('target', 'reference'), (sources[0], sources[-1])):
                    items = menus[f'Select {role} project items:']
                    self.assertTrue(any('notes.md' in item for item in items))
                    self.assertTrue(any('Details' in item for item in items))
                    self.assertEqual(any('src.py' in item for item in items),
                                     source == 'tree')

    def test_saved_prompt_uses_custom_target_and_reference_selection_labels(self):
        _output, requests, _clipboard, _database, _record = self.run_saved_prompt(
            '{{TARGET_ITEMS}} {{REFERENCE_ITEMS}} {{TASK}}', 'Review',
            targets=True, references=True, target_placement='top',
            source_placement='top', target_label='Changed file:',
            reference_label='Read-only guide:')
        titles = [request['arguments'][request['arguments'].index('-p') + 1]
                  for request in requests]
        self.assertIn('Select Changed file: project items:', titles)
        self.assertIn('Select Read-only guide: project items:', titles)

    def test_runtime_text_replaces_all_placeholder_occurrences_after_target_selection(self):
        user_input = 'First line\nSecond line'
        output, requests, clipboard, _database, _record = self.run_saved_prompt(
            'Start {{TASK}} and {{TASK}} end. {{TARGET_ITEMS}}', user_input, targets=True,
            selected_targets=['bin/'])

        self.assertIn('Start First line\nSecond line and First line\nSecond line end.', output)
        titles = [item['arguments'][item['arguments'].index('-p') + 1]
                  for item in requests]
        self.assertLess(titles.index('Select target project items:'),
                        titles.index('Describe the task:'))
        self.assertIn('the folder "bin" in the root of the project', output)
        self.assertNotIn('Editable targets', output)
        self.assertIn(output.rstrip('\n'), clipboard)

    def test_whitespace_only_saved_label_uses_runtime_default(self):
        output, requests, _clipboard, _database, _record = self.run_saved_prompt(
            'Review this project. {{ABSENT}}', 'Issue summary', placeholder='{{ABSENT}}',
            input_placement=None, input_label='   ')

        self.assertIn('Issue summary', output)
        titles = [request['arguments'][request['arguments'].index('-p') + 1]
                  for request in requests]
        self.assertIn('Enter your input:', titles)

    def test_top_fallback_is_ignored_when_placeholder_is_present_more_than_once(self):
        output, _requests, _clipboard, _database, _record = self.run_saved_prompt(
            'Start {{TASK}} and {{TASK}} end.', 'Issue summary', input_placement='top')

        self.assertIn('Start Issue summary and Issue summary end.', output)
        self.assertNotIn('## User Input — Describe the task', output)

    def test_runtime_replaces_repeated_canonical_context_tokens(self):
        body = ('{{TARGET_ITEMS}}\n{{TARGET_ITEMS}}\n'
                '{{REFERENCE_ITEMS}}\n{{TASK}}')
        output, _requests, _clipboard, _database, _record = self.run_saved_prompt(
            body, 'Runtime notes', targets=True, references=True,
            target_placement='top', source_placement='top',
            selected_targets=['bin/'], selected_references=['bin/'])

        self.assertEqual(output.count('the folder "bin" in the root of the project'), 3)
        self.assertEqual(output.count('Reference only — read-only; do not modify'), 1)
        self.assertNotIn('Source:', output)
        self.assertNotIn('Discovered project items', output)
        self.assertIn('Runtime notes', output)
        self.assertNotIn('{{TARGET_ITEMS}}', output)
        self.assertNotIn('{{REFERENCE_ITEMS}}', output)

    def test_cancelled_runtime_input_skips_confirmation_and_clipboard(self):
        output, requests, clipboard, database_contents, record = self.run_saved_prompt(
            'Apply {{TASK}}.', user_input=None)

        self.assertEqual(output, '')
        self.assertEqual(database_contents, record + '\n')
        self.assertIsNone(clipboard)
        titles = [item['arguments'][item['arguments'].index('-p') + 1]
                  for item in requests]
        self.assertIn('Describe the task:', titles)
        self.assertNotIn('Prompt action:', titles)


class SavedPromptGitDiffTests(unittest.TestCase):
    script = Path(__file__).resolve().parents[1] / 'prompt_picker.sh'

    @staticmethod
    def encoded(value):
        return base64.b64encode(value.encode()).decode()

    @staticmethod
    def git(root, *arguments):
        return subprocess.run(
            ['git', *arguments], cwd=root, check=True,
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True).stdout

    def initialize_repository(self, root, commit=True):
        root.mkdir(parents=True)
        self.git(root, 'init', '-q')
        self.git(root, 'config', 'user.email', 'picker-tests@example.invalid')
        self.git(root, 'config', 'user.name', 'Prompt Picker Tests')
        if commit:
            (root / 'first.txt').write_text('first before\n', encoding='utf-8')
            (root / 'second.txt').write_text('second before\n', encoding='utf-8')
            self.git(root, 'add', 'first.txt', 'second.txt')
            self.git(root, 'commit', '-qm', 'root commit')

    def run_saved_prompt(self, *, changes=False, confirm_answer='OK', git_repository=True,
                         commit=True, git_diff_enabled='Yes',
                         git_status_enabled='No', git_status_placement='bottom',
                         git_diff_placement='bottom',
                         body='Review the project changes. {{GIT_DIFF}}'):
        with tempfile.TemporaryDirectory(prefix='picker-runtime-git-diff-') as directory:
            parent = Path(directory)
            root = parent / 'project'
            if git_repository:
                self.initialize_repository(root, commit=commit)
            else:
                root.mkdir()
            if changes:
                (root / 'first.txt').write_text('first before\nstaged update\n', encoding='utf-8')
                self.git(root, 'add', 'first.txt')
                (root / 'second.txt').write_text('second before\nunstaged update\n', encoding='utf-8')
                if git_status_enabled == 'Yes':
                    (root / 'untracked.txt').write_text('new file\n', encoding='utf-8')

            tool_dir = parent / 'tool'
            tool_dir.mkdir()
            for name in ('picker_ui.py', 'prompt_assembly.py', 'project_candidate_scanner.py'):
                shutil.copyfile(self.script.with_name(name), tool_dir / name)
            store = parent / 'config' / 'prompt-picker'
            store.mkdir(parents=True)
            record = '\t'.join((
                'git-diff-prompt', self.encoded('Git Diff Tests'),
                self.encoded('Git Diff Prompt'), 'No', '-', 'No', '-',
                self.encoded(body), 'No',
                self.encoded('Enter your input:'), self.encoded('{{USER_INPUT}}'),
                'bottom', 'bottom', 'bottom', git_diff_enabled,
                git_status_enabled, git_status_placement, 'tree', git_diff_placement,
            ))
            database = store / 'custom-prompts.tsv'
            database.write_text(record + '\n', encoding='utf-8')

            bindir = parent / 'bin'
            bindir.mkdir()
            clipboard_log = parent / 'clipboard.log'
            clipboard = bindir / 'xclip'
            clipboard.write_text('#!/bin/sh\ncat >> "$CLIPBOARD_LOG"\n', encoding='utf-8')
            clipboard.chmod(0o755)
            socket_path = str(parent / 'menu.sock')
            server = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            server.bind(socket_path)
            server.listen(1)
            server.settimeout(.2)
            stopped = threading.Event()
            requests = []
            errors = []

            def serve():
                while not stopped.is_set():
                    try:
                        connection, _ = server.accept()
                    except socket.timeout:
                        continue
                    except OSError:
                        return
                    with connection:
                        request_data = json.loads(connection.makefile('rb').readline())
                        requests.append(request_data)
                        args = request_data['arguments']
                        if '-confirm-message' in args:
                            answer = confirm_answer
                        elif '-p' in args and args[args.index('-p') + 1] == 'Prompt action:':
                            answer = 'Generate prompt'
                        else:
                            errors.append(f'Unexpected menu: {args}')
                            answer = None
                        response = {'cancel': True} if answer is None else {'value': answer}
                        connection.sendall((json.dumps(response) + '\n').encode())
                        if (answer is None or
                                ('-p' in args and args[args.index('-p') + 1] == 'Prompt action:')):
                            return

            thread = threading.Thread(target=serve, daemon=True)
            thread.start()
            source = self.script.read_text(encoding='utf-8')
            prefix = source.split('\nshow_prompts_menu || exit 1\n', 1)[0]
            runner = tool_dir / 'run_saved.sh'
            runner.write_text(prefix + '\nrun_saved_prompt "git-diff-prompt"\n', encoding='utf-8')
            environment = os.environ.copy()
            environment.update(
                PICKER_TEST_MODE='1', PICKER_ACTIVE_WIN='', PICKER_PROJECT_ROOT=str(root),
                PICKER_SOCKET=socket_path, PICKER_GENERATION='git-diff-test',
                XDG_CONFIG_HOME=str(parent / 'config'), CLIPBOARD_LOG=str(clipboard_log),
                PATH=str(bindir) + ':' + environment['PATH'])
            try:
                process = subprocess.run(
                    ['bash', str(runner), '--worker'], cwd=root, env=environment,
                    capture_output=True, text=True, timeout=10)
            finally:
                stopped.set()
                server.close()
                thread.join(timeout=1)
            self.assertFalse(errors, errors)
            return (
                process, requests,
                clipboard_log.read_text(encoding='utf-8') if clipboard_log.exists() else None,
                record,
            )

    def test_enabled_prompt_captures_staged_and_unstaged_changes_across_root(self):
        process, requests, clipboard, _record = self.run_saved_prompt(changes=True)

        self.assertEqual(process.returncode, 0, process.stderr)
        self.assertIn('staged update', process.stdout)
        self.assertIn('unstaged update', process.stdout)
        self.assertIn('diff --git a/first.txt', process.stdout)
        self.assertIn('diff --git a/second.txt', process.stdout)
        self.assertIsNotNone(clipboard)
        self.assertIn('staged update', clipboard)
        self.assertFalse(any('-confirm-message' in request['arguments'] for request in requests))

    def test_status_only_prompt_captures_staged_unstaged_and_untracked_state(self):
        process, requests, clipboard, _record = self.run_saved_prompt(
            changes=True, git_diff_enabled='No', git_status_enabled='Yes',
            body='Review this status: {{GIT_STATUS}}')

        self.assertEqual(process.returncode, 0, process.stderr)
        self.assertIn('Review this status: ## Git Status', process.stdout)
        self.assertIn('M  first.txt', process.stdout)
        self.assertIn(' M second.txt', process.stdout)
        self.assertIn('?? untracked.txt', process.stdout)
        self.assertNotIn('## Git Diff', process.stdout)
        self.assertNotIn('{{GIT_STATUS}}', process.stdout)
        self.assertIsNotNone(clipboard)
        self.assertIn('?? untracked.txt', clipboard)
        self.assertFalse(any('-confirm-message' in request['arguments'] for request in requests))

    def test_empty_diff_ok_uses_root_commit_diff(self):
        process, requests, _clipboard, _record = self.run_saved_prompt()

        confirmation = next(request for request in requests
                            if '-confirm-message' in request['arguments'])
        message = confirmation['arguments'][confirmation['arguments'].index('-confirm-message') + 1]
        self.assertIn('all changes are already committed', message.lower())
        self.assertIn('last commit', message.lower())
        self.assertEqual(process.returncode, 0, process.stderr)
        self.assertIn('diff --git a/first.txt b/first.txt', process.stdout)
        self.assertIn('+first before', process.stdout)

    def test_empty_diff_cancel_aborts_before_prompt_confirmation_or_clipboard(self):
        process, requests, clipboard, _record = self.run_saved_prompt(confirm_answer='Cancel')

        self.assertEqual(process.returncode, 0, process.stderr)
        self.assertEqual(process.stdout, '')
        self.assertIsNone(clipboard)
        titles = [request['arguments'][request['arguments'].index('-p') + 1]
                  for request in requests]
        self.assertIn('No current git diff:', titles)
        self.assertNotIn('Prompt action:', titles)

    def test_non_git_and_unborn_repositories_abort_with_clear_errors(self):
        for git_repository, commit, expected in (
                (False, False, 'not inside a Git repository'),
                (True, False, 'no commits yet')):
            with self.subTest(git_repository=git_repository, commit=commit):
                process, requests, clipboard, _record = self.run_saved_prompt(
                    git_repository=git_repository, commit=commit)
                self.assertEqual(process.returncode, 0, process.stderr)
                self.assertEqual(process.stdout, '')
                self.assertIn(expected, process.stderr)
                self.assertIsNone(clipboard)
                self.assertFalse(any('-confirm-message' in request['arguments']
                                     for request in requests))


if __name__ == '__main__':
    unittest.main()
