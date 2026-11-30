import base64
import importlib.util
import json
import os
from pathlib import Path
import shutil
import socket
import subprocess
import tempfile
import threading
import unittest
from unittest.mock import Mock, call

import source_catalog
import prompt_assembly

path = Path(__file__).resolve().parents[1] / 'picker_ui.py'
spec = importlib.util.spec_from_file_location('picker_ui', path)
picker = importlib.util.module_from_spec(spec)
spec.loader.exec_module(picker)


def request(*items):
    return {'arguments': ['-dmenu'], 'items': list(items)}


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

    def test_builtin_confirmation_explains_permanent_deletion(self):
        record = {'kind': 'builtin', 'id': 'agents.update', 'name': 'Edited AGENTS'}
        message, button = picker.prompt_delete_confirmation(record)
        self.assertIn('Edited AGENTS', message)
        self.assertIn('permanently', message)
        self.assertEqual(button, 'Delete')


class PromptAssemblyTests(unittest.TestCase):
    def test_shared_assembly_replaces_all_tokens_then_appends_target_context(self):
        body = 'Review {{TASK}} and {{TASK}}.'
        context = 'Editable targets (process according to the prompt body):\n\n- File: `a.py`'
        expected = ('Review investigate and investigate.\n\n' + context)
        self.assertEqual(prompt_assembly.assemble_prompt(
            body, context, False, True, 'Describe the task:', '{{TASK}}', 'investigate'),
            expected)

    def test_missing_token_defaults_to_top_before_the_prompt_body(self):
        result = prompt_assembly.assemble_prompt(
            'Review this project.', 'Read-only references:\n\n- File: `notes.md`',
            False, True, 'Task details', '{{MISSING}}', 'Check the failing test.')
        self.assertEqual(result, (
            '## Task details\nCheck the failing test.\n\nReview this project.\n\n'
            'Read-only references:\n\n- File: `notes.md`'))

    def test_missing_token_can_prepend_input_before_the_prompt_body(self):
        self.assertEqual(prompt_assembly.assemble_prompt(
            'Review this project.', requires_user_input=True,
            input_label='Task details:', placeholder='{{MISSING}}',
            user_input='Check the failing test.', input_placement='top'),
            '## Task details\nCheck the failing test.\n\nReview this project.')

    def test_explicit_tokens_replace_every_occurrence_and_override_top_placement(self):
        result = prompt_assembly.assemble_prompt(
            '{{TASK}} then {{TASK}}', requires_user_input=True,
            placeholder='{{TASK}}', user_input='Do this', input_placement='top')
        self.assertEqual(result, 'Do this then Do this')

    def test_missing_token_fallback_uses_custom_sanitized_labels(self):
        cases = (
            ('Issue Summary', 'Issue Summary'),
            ('New Rule?', 'New Rule'),
            ('Problem Description:  ', 'Problem Description'),
        )
        for configured_label, heading in cases:
            with self.subTest(configured_label=configured_label):
                result = prompt_assembly.assemble_prompt(
                    'Review this project.', requires_user_input=True,
                    input_label=configured_label, placeholder='{{DETAILS}}',
                    user_input='Sample input')
                self.assertIn(f'## {heading}\nSample input', result)

    def test_inline_replacement_is_independent_of_user_facing_label(self):
        result = prompt_assembly.assemble_prompt(
            'Analyze the Challenge above: {{CHALLENGE_TEXT}}',
            requires_user_input=True, input_label='Issue Summary',
            placeholder='{{CHALLENGE_TEXT}}', user_input='The application crashes.')
        self.assertEqual(result, 'Analyze the Challenge above: The application crashes.')
        self.assertNotIn('## Issue Summary', result)

    def test_each_reference_token_replaces_only_its_matching_selected_context(self):
        target = 'Editable targets:\n\n- File: `target.py`'
        source = 'Read-only references:\n\n- File: `source.md`'
        cases = (
            ('Inspect {{TARGET_REFERENCES}}.', target, '',
             'Inspect ' + target + '.'),
            ('Compare {{SOURCE_REFERENCES}}.', '', source,
             'Compare ' + source + '.'),
        )
        for body, target_block, source_block, expected in cases:
            with self.subTest(body=body):
                self.assertEqual(prompt_assembly.assemble_prompt(
                    body, target_references=target_block,
                    source_references=source_block), expected)

    def test_reference_tokens_are_exact_and_repeated_tokens_do_not_add_fallbacks(self):
        target = 'Editable targets:\n\n- File: `target.py`'
        source = 'Read-only references:\n\n- File: `source.md`'
        result = prompt_assembly.assemble_prompt(
            'Target {{TARGET_REFERENCES}} / {{TARGET_REFERENCES}}; '
            'source {{SOURCE_REFERENCES}}.',
            target_references=target, source_references=source,
            target_placement='top', source_placement='top')
        self.assertEqual(result, (
            'Target ' + target + ' / ' + target + '; source ' + source + '.'))
        self.assertEqual(result.count('Editable targets:'), 2)
        self.assertEqual(result.count('Read-only references:'), 1)

    def test_reference_fallbacks_use_independent_top_and_bottom_positions(self):
        target = 'Editable targets:\n\n- File: `target.py`'
        source = 'Read-only references:\n\n- File: `source.md`'
        self.assertEqual(prompt_assembly.assemble_prompt(
            'Prompt body.', target_references=target, source_references=source,
            target_placement='top', source_placement='bottom'),
            target + '\n\nPrompt body.\n\n' + source)
        self.assertEqual(prompt_assembly.assemble_prompt(
            'Prompt body.', target_references=target, source_references=source,
            target_placement='bottom', source_placement='top'),
            source + '\n\nPrompt body.\n\n' + target)

    def test_reference_and_input_fallback_order_is_stable_on_each_side(self):
        target = 'Editable targets'
        source = 'Read-only references'
        self.assertEqual(prompt_assembly.assemble_prompt(
            'Prompt body.', requires_user_input=True, input_label='Notes',
            placeholder='{{NOTES}}', user_input='User notes', input_placement='top',
            target_references=target, source_references=source,
            target_placement='top', source_placement='top'),
            'Editable targets\n\nRead-only references\n\n## Notes\nUser notes\n\nPrompt body.')
        self.assertEqual(prompt_assembly.assemble_prompt(
            'Prompt body.', requires_user_input=True, input_label='Notes',
            placeholder='{{NOTES}}', user_input='User notes', input_placement='bottom',
            target_references=target, source_references=source,
            target_placement='bottom', source_placement='bottom'),
            'Prompt body.\n\n## Notes\nUser notes\n\nEditable targets\n\nRead-only references')

    def test_reference_words_are_not_tokens_and_inactive_context_adds_no_sections(self):
        body = 'The source references and target references remain ordinary prose.'
        self.assertEqual(prompt_assembly.assemble_prompt(body), body)
        _guidance, preview = prompt_assembly.sample_assembly(body, {})
        self.assertEqual(preview, body)

    def test_preview_and_runtime_cli_share_reference_token_assembly(self):
        body = ('Use {{TARGET_REFERENCES}}. Add {{USER_NOTES}}. Then cite '
                '{{SOURCE_REFERENCES}} and {{SOURCE_REFERENCES}}.')
        context = {
            'targets': 'Yes', 'target_source': 'FILEPATH.md',
            'references': 'Yes', 'reference_source': 'FILEPATH.md',
            'requires_user_input': 'Yes', 'input_prompt_label': 'Notes:',
            'input_placeholder': '{{USER_NOTES}}', 'input_placement': 'top',
            'target_placement': 'top', 'source_placement': 'bottom',
        }
        _guidance, preview = prompt_assembly.sample_assembly(body, context)
        target = ('Editable targets (process according to the prompt body):\n\n'
                  '- Source: `FILEPATH.md`\n  File: `<sample-target-file.ext>`')
        source = ('Read-only references (do not modify):\n\n'
                  '- Source: `FILEPATH.md`\n  File: `<sample-reference.md>`')
        fields = (body, target, source, 'No', 'No', 'Yes', 'Notes:',
                  '{{USER_NOTES}}', '<sample user input text>', 'top', 'top', 'bottom')
        helper = Path(__file__).resolve().parents[1] / 'prompt_assembly.py'
        process = subprocess.run(
            ['python3', str(helper), '--assemble'],
            input='\0'.join(fields).encode() + b'\0', capture_output=True, check=True)
        runtime = base64.b64decode(process.stdout).decode()
        self.assertEqual(runtime, preview)
        self.assertEqual(runtime.count('Read-only references (do not modify):'), 2)

    def test_placeholder_warning_only_applies_to_enabled_input_without_a_token(self):
        self.assertTrue(prompt_assembly.needs_placeholder_warning(
            'Review this change.', True, '{{TASK}}'))
        self.assertFalse(prompt_assembly.needs_placeholder_warning(
            'Review {{TASK}}.', True, '{{TASK}}'))
        self.assertFalse(prompt_assembly.needs_placeholder_warning(
            'Review this change.', False, '{{TASK}}'))

    def test_preview_uses_shared_assembly_and_displays_configured_samples(self):
        body = 'Apply this request: {{TASK}}'
        context = {
            'targets': 'Yes', 'target_source': 'FILEPATH.md',
            'references': 'Yes', 'reference_source': 'FILEPATH.md',
            'requires_user_input': 'Yes', 'input_prompt_label': 'Task notes:',
            'input_placeholder': '{{TASK}}', 'input_placement': 'bottom',
        }
        guidance, preview = prompt_assembly.sample_assembly(body, context)
        sample_context = (
            'Editable targets (process according to the prompt body):\n\n'
            '- Source: `FILEPATH.md`\n  File: `<sample-target-file.ext>`\n\n'
            'Read-only references (do not modify):\n\n'
            '- Source: `FILEPATH.md`\n  File: `<sample-reference.md>`')
        self.assertEqual(preview,
                         sample_context + '\n\nApply this request: <sample user input text>')
        self.assertIn('Target references: Active', guidance)
        self.assertIn('Source references: Active', guidance)
        self.assertIn('Runtime text: Active — Label: "Task notes:", Token: \'{{TASK}}\';',
                      guidance)
        self.assertIn("Place '{{TASK}}' anywhere in your Prompt Body", guidance)
        self.assertIn("automatically appended under '## Task notes'", guidance)
        self.assertIn('internal replacement marker', guidance)
        self.assertIn('<sample-target-file.ext>', preview)
        self.assertIn('<sample-reference.md>', preview)

    def test_live_preview_uses_top_fallback_placement_when_token_is_absent(self):
        context = {
            'requires_user_input': 'Yes', 'input_prompt_label': 'Task notes:',
            'input_placeholder': '{{TASK}}', 'input_placement': 'top',
        }
        guidance, preview = prompt_assembly.sample_assembly('Review this change.', context)
        self.assertEqual(preview,
                         '## Task notes\n<sample user input text>\n\nReview this change.')
        self.assertIn('prepended', guidance)
        self.assertIn('Top (Prepend)', guidance)

    def test_live_preview_ignores_fallback_placement_when_token_is_present(self):
        _guidance, preview = prompt_assembly.sample_assembly(
            'Review {{TASK}}.', {
                'requires_user_input': 'Yes', 'input_prompt_label': 'Task notes:',
                'input_placeholder': '{{TASK}}', 'input_placement': 'top',
            })
        self.assertEqual(preview, 'Review <sample user input text>.')

    def test_live_preview_fallback_tracks_sanitized_custom_label(self):
        for label, expected_heading in (
                ('Issue Summary:', '## Issue Summary'),
                ('New Rule?', '## New Rule')):
            with self.subTest(label=label):
                guidance, preview = prompt_assembly.sample_assembly(
                    'Review this change.', {
                        'requires_user_input': 'Yes',
                        'input_prompt_label': label,
                        'input_placeholder': '{{DETAILS}}',
                    })
                self.assertIn(expected_heading + '\n<sample user input text>', preview)
                self.assertIn(f'under \'{expected_heading}\'', guidance)

    def test_omitted_tokens_default_all_active_fallbacks_to_top(self):
        context = {
            'targets': 'Yes', 'references': 'Yes', 'requires_user_input': 'Yes',
            'input_prompt_label': 'Notes:', 'input_placeholder': '{{USER_INPUT}}',
        }
        _guidance, preview = prompt_assembly.sample_assembly('Review this change.', context)
        self.assertTrue(preview.startswith(
            'Editable targets (process according to the prompt body):'))
        self.assertIn('\n\nRead-only references (do not modify):', preview)
        self.assertIn('\n\n## Notes\n<sample user input text>\n\nReview this change.', preview)
        self.assertEqual(prompt_assembly.assemble_prompt(
            'Body', requires_user_input=True, user_input='Input',
            target_references='Targets', source_references='Sources'),
            'Targets\n\nSources\n\n## Enter your input\nInput\n\nBody')


class FallbackSelectorStateTests(unittest.TestCase):
    def test_each_selector_locks_and_unlocks_as_its_token_changes(self):
        for token in ('{{USER_INPUT}}', '{{TARGET_REFERENCES}}',
                      '{{SOURCE_REFERENCES}}'):
            with self.subTest(token=token):
                selector = Mock()
                status = Mock()
                self.assertTrue(picker.update_fallback_selector(
                    'Before ' + token + ' after', token, True, selector, status))
                selector.set_sensitive.assert_called_with(False)
                status.set_text.assert_called_with('Explicitly placed in body')

                self.assertFalse(picker.update_fallback_selector(
                    'Before after', token, True, selector, status))
                selector.set_sensitive.assert_called_with(True)
                status.set_text.assert_called_with('Fallback applies when token is omitted')

    def test_inactive_selector_stays_disabled(self):
        selector = Mock()
        status = Mock()
        self.assertFalse(picker.update_fallback_selector(
            '{{USER_INPUT}}', '{{USER_INPUT}}', False, selector, status))
        selector.set_sensitive.assert_called_once_with(False)
        status.set_text.assert_called_once_with('Inactive')

    def test_cli_assembly_used_by_shell_returns_the_shared_result(self):
        fields = ('Review {{TASK}}.', 'Editable targets:\n\n- File: `a.py`',
                  'No', 'Yes', 'Task notes:', '{{TASK}}', 'Check the fix.')
        helper = Path(__file__).resolve().parents[1] / 'prompt_assembly.py'
        process = subprocess.run(
            ['python3', str(helper), '--assemble'],
            input='\0'.join(fields).encode() + b'\0', capture_output=True, check=True)
        self.assertEqual(base64.b64decode(process.stdout).decode(),
                         prompt_assembly.assemble_prompt(
                             fields[0], fields[1], fields[2] == 'Yes',
                             fields[3] == 'Yes', fields[4], fields[5], fields[6]))

    def test_cli_assembly_accepts_placement_and_omitted_placement_defaults_to_top(self):
        helper = Path(__file__).resolve().parents[1] / 'prompt_assembly.py'
        fields = ('Review this project.', '', 'No', 'Yes', 'Task notes:',
                  '{{TASK}}', 'Check it.', 'top')
        process = subprocess.run(
            ['python3', str(helper), '--assemble'],
            input='\0'.join(fields).encode() + b'\0', capture_output=True, check=True)
        self.assertEqual(base64.b64decode(process.stdout).decode(),
                         '## Task notes\nCheck it.\n\nReview this project.')
        old = subprocess.run(
            ['python3', str(helper), '--assemble'],
            input='\0'.join(fields[:7]).encode() + b'\0',
            capture_output=True, check=True)
        self.assertEqual(base64.b64decode(old.stdout).decode(),
                         '## Task notes\nCheck it.\n\nReview this project.')


class CategoryActionUITests(unittest.TestCase):
    @staticmethod
    def encoded(value):
        return base64.b64encode(value.encode()).decode()

    def setUp(self):
        self.record = {
            'row': 2, 'category': '2. Review', 'position': 3,
            'custom_count': 2, 'builtin_count': 1,
        }

    def test_category_record_is_decoded_with_captured_name_and_prompt_counts(self):
        encode = lambda value: base64.b64encode(value.encode()).decode()
        decoded = picker.decode_category_edit_record(
            '\t'.join(('2', encode('2. Review'), '3', '2', '1')))
        self.assertEqual(decoded, self.record)
        self.assertIsNone(picker.decode_category_edit_record('2\tinvalid\t0\t-1\t0'))

    def test_packed_category_records_decode_without_row_level_encoders(self):
        fields = ('2', '2. Review', '3', '2', '1')
        payload = base64.b64encode(('\0'.join(fields) + '\0').encode()).decode()
        self.assertEqual(picker.decode_category_edit_records('v1:' + payload),
                         [self.record])

    def test_category_name_and_display_keep_order_prefix_separate(self):
        self.assertEqual(picker.clean_legacy_category_name('2. Review'), 'Review')
        self.assertEqual(picker.category_display_label(1, '2. Review'), '1. Review')
        self.assertEqual(picker.clean_legacy_category_name('Custom — 2. Review'),
                         'Custom — Review')

    def test_delete_confirmation_warns_about_each_prompt_type(self):
        message = picker.category_delete_confirmation(self.record)
        self.assertIn('2 custom prompts will be permanently deleted', message)
        self.assertIn('1 built-in prompt will be permanently deleted', message)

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
        self.assertEqual(fields[12:], ['top', 'bottom', 'top'])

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
        self.assertEqual(records[0]['input_placement'], 'bottom')
        self.assertEqual(records[0]['default_input_placement'], 'bottom')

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
        self.assertEqual(records[0]['input_placement'], 'top')
        self.assertEqual(records[0]['default_input_placement'], 'bottom')

    def test_v4_packed_prompt_edit_records_include_independent_reference_placements(self):
        fields = [
            '4', 'custom', 'stable-id', 'Review', 'Prompt Name',
            'Yes', 'Both', 'Yes', 'FILEPATH.md', 'Use both references', 'No',
            'Review', 'Prompt Name', 'Yes', 'Both', 'Yes', 'FILEPATH.md',
            'Use both references', '2',
            'Yes', 'Describe the task:', '{{TASK}}', 'No',
            'Enter your input:', '{{USER_INPUT}}', 'top', 'bottom',
            'top', 'bottom', 'bottom', 'top',
        ]
        payload = base64.b64encode(('\0'.join(fields) + '\0').encode()).decode()

        records = picker.decode_prompt_edit_records('v4:' + payload)

        self.assertEqual(len(records), 1)
        self.assertEqual(records[0]['target_placement'], 'top')
        self.assertEqual(records[0]['default_target_placement'], 'bottom')
        self.assertEqual(records[0]['source_placement'], 'bottom')
        self.assertEqual(records[0]['default_source_placement'], 'top')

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
        self.assertEqual(context['input_placement'], 'top')
        self.assertEqual(picker.prompt_body_context(arguments + ['top'])['input_placement'],
                         'top')

        guidance, preview = prompt_assembly.sample_assembly(
            'Review the selected project.', context)
        self.assertIn("Label: \"Issue Summary?\", Token: '{{ISSUE_TEXT}}'", guidance)
        self.assertIn("## Issue Summary\n<sample user input text>", preview)

        extended = arguments + ['top', 'bottom', 'top']
        extended_context = picker.prompt_body_context(extended)
        self.assertEqual(extended_context['target_placement'], 'bottom')
        self.assertEqual(extended_context['source_placement'], 'top')
        self.assertEqual(extended_context['input_placement'], 'top')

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


class SourceManagementUITests(unittest.TestCase):
    def test_source_parser_editor_choices_follow_catalog_support(self):
        choices, active = picker.source_parser_choices(
            source_catalog.PARSER_MARKDOWN_SECTION_TABLE)
        self.assertEqual(tuple(parser_id for parser_id, _label in choices),
                         source_catalog.SUPPORTED_PARSER_TYPES)
        self.assertEqual(active, source_catalog.PARSER_MARKDOWN_SECTION_TABLE)

        choices, active = picker.source_parser_choices('unsupported-parser')
        self.assertEqual(tuple(parser_id for parser_id, _label in choices),
                         source_catalog.SUPPORTED_PARSER_TYPES)
        self.assertEqual(active, source_catalog.PARSER_FILEPATH_INVENTORY)

    def test_manager_button_receives_only_the_selected_root(self):
        root = '/tmp/selected-project'
        encoded_root = base64.b64encode(root.encode()).decode()
        self.assertEqual(picker.source_management_root(
            ['-dmenu', '-source-management-root', encoded_root]), root)
        self.assertIsNone(picker.source_management_root(['-dmenu']))
        self.assertIsNone(picker.source_management_root(
            ['-source-management-root', 'not-base64']))

    def test_source_form_builds_supported_parser_and_separate_roles(self):
        inventory = picker.source_form_entry(
            'Extra', 'extra/FILEPATH.md', 'filepath_inventory', '',
            ['reference', 'target'], source_id='stable-extra')
        self.assertEqual(inventory, {
            'id': 'stable-extra', 'path': 'extra/FILEPATH.md',
            'displayName': 'Extra',
            'parser': {'type': 'filepath_inventory', 'options': {}},
            'allowedRoles': ['target', 'reference'],
        })
        sections = picker.source_form_entry(
            'Guide', 'Guide_Sections.md', 'markdown_section_table',
            'Theory_Guide.md', ['reference'], source_id='stable-guide')
        self.assertEqual(sections['parser']['options'], {'contentPath': 'Theory_Guide.md'})
        self.assertEqual(sections['allowedRoles'], ['reference'])

    def test_duplicate_labels_keep_source_identity_and_builtins_are_distinguished(self):
        first = picker.source_management_row({
            'identity': 'source:manifest:first', 'displayName': 'Same label',
            'path': 'one.md', 'parserType': 'filepath_inventory',
            'allowedRoles': ['target'], 'status': 'Available', 'editable': True})
        second = picker.source_management_row({
            'identity': 'source:manifest:second', 'displayName': 'Same label',
            'path': 'two.md', 'parserType': 'filepath_inventory',
            'allowedRoles': ['target'], 'status': 'Available', 'editable': True})
        builtin = picker.source_management_row({
            'identity': 'source:builtin.filepath', 'displayName': 'FILEPATH.md',
            'path': 'FILEPATH.md', 'parserType': 'filepath_inventory',
            'allowedRoles': ['target', 'reference'], 'kind': 'builtin',
            'status': 'Built-in source (protected)', 'editable': False})
        self.assertEqual(first[1], second[1])
        self.assertNotEqual(first[0], second[0])
        self.assertTrue(builtin[1].startswith('[Built-in]'))
        self.assertFalse(builtin[-1])


class PromptDeleteFlowTests(unittest.TestCase):
    script = Path(__file__).resolve().parents[1] / 'prompt_picker.sh'
    ui_script = script.with_name('picker_ui.py')
    catalog_script = script.with_name('source_catalog.py')

    @staticmethod
    def menu_title(request):
        args = request['arguments']
        return args[args.index('-p') + 1] if '-p' in args else ''

    @staticmethod
    def encoded(value):
        return base64.b64encode(value.encode()).decode()

    def custom_record(self, prompt_id, category, name, body):
        return '\t'.join((prompt_id, self.encoded(category), self.encoded(name),
                          'No', '-', 'No', '-', self.encoded(body)))

    def builtin_override(self, prompt_id, category, name, body):
        return self.custom_record(prompt_id, category, name, body)

    def prompt_edit_payload(self, prompt_id, category, name, body,
                            order_mode='Position', order_position=1,
                            requires_user_input='No',
                            input_prompt_label='Enter your input:',
                            input_placeholder='{{USER_INPUT}}',
                            input_placement='bottom', target_placement='bottom',
                            source_placement='bottom'):
        fields = (
            'custom', prompt_id, self.encoded(category), self.encoded(name),
            'No', '-', 'No', '-', self.encoded(body), 'Save',
            order_mode, str(order_position), requires_user_input,
            self.encoded(input_prompt_label), self.encoded(input_placeholder),
            input_placement, target_placement, source_placement,
        )
        return '\x1cEDIT\x1c' + '\t'.join(fields)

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

    def run_picker(self, config_home, choose):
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
            (tool_dir / 'picker_ui.py').write_text(self.ui_script.read_text())
            (tool_dir / 'source_catalog.py').write_text(self.catalog_script.read_text())
            (tool_dir / 'prompt_assembly.py').write_text(
                self.script.with_name('prompt_assembly.py').read_text())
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
                            try:
                                connection.sendall(b'{"cancel":true}\n')
                            except OSError:
                                pass

            thread = threading.Thread(target=serve, daemon=True)
            thread.start()
            environment = os.environ.copy()
            environment.update(PICKER_TEST_MODE='1', PICKER_WORKER='1', PICKER_ACTIVE_WIN='',
                               PICKER_SOCKET=socket_path, PICKER_GENERATION='delete-test',
                               XDG_CONFIG_HOME=str(config_home),
                               PATH=str(bindir) + ':' + environment['PATH'])
            try:
                process = subprocess.run(['bash', str(script_copy)], cwd=root,
                                         env=environment, capture_output=True, text=True,
                                         timeout=10)
            finally:
                stopped.set()
                server.close()
                thread.join(timeout=1)
            self.assertFalse(errors, errors)
            self.assertEqual(process.returncode, 0, process.stderr)
            return requests, process

    def run_add_prompt(self, config_home, *, placement, category, name='Added Prompt',
                       body='Added body', targets='No', target_source='FILEPATH.md',
                       references='No', reference_source='FILEPATH.md',
                       order_mode='Last', position='1', requires_user_input='No',
                       input_prompt_label='Enter your input:',
                       input_placeholder='{{USER_INPUT}}',
                       input_placement='top', target_placement='top',
                       source_placement='top'):
        state = {'created_category': False, 'created_prompt': False}
        encoded_body = base64.b64encode(body.encode()).decode()
        encoded_label = base64.b64encode(
            (input_prompt_label or 'Enter your input:').encode()).decode()
        encoded_placeholder = base64.b64encode(
            (input_placeholder or '{{USER_INPUT}}').encode()).decode()
        create_payload = '\x1cCREATE_PROMPT\x1c' + '\t'.join((
            self.encoded(category), self.encoded(name), targets,
            target_source if targets == 'Yes' else '-', references,
            reference_source if references == 'Yes' else '-', encoded_body,
            order_mode, str(position), requires_user_input, encoded_label,
            encoded_placeholder, input_placement, target_placement, source_placement))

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

        ordering_rows = (store / 'prompt-order.tsv').read_text().splitlines()
        decoded_order = [
            (base64.b64decode(row.split('\t')[0]).decode(), row.split('\t')[2])
            for row in ordering_rows
        ]
        self.assertEqual(decoded_order, [
            ('Ordering', 'order-a'), ('Ordering', 'order-c'),
            ('Ordering', 'order-b'),
        ])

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

    def test_builtin_prompt_order_is_saved_by_stable_id_with_an_unprefixed_name(self):
        config = self.make_no_list_config()
        self.addCleanup(config.cleanup)
        store = Path(config.name) / 'prompt-picker'
        store.mkdir()
        state = {'edited': False, 'opened': False, 'items': None}

        def choose(request_data, _index):
            title = self.menu_title(request_data)
            if title == 'No file list found:':
                return '1. Prompts'
            if title == 'Prompts:':
                if not state['opened']:
                    state['opened'] = True
                    return '1. Git'
                return None
            if title == '1. Git:' and not state['edited']:
                arguments = request_data['arguments']
                descriptors = picker.decode_prompt_edit_records(
                    arguments[arguments.index('-prompt-edit-records') + 1])
                record = next(
                    item for item in descriptors if item['id'] == 'git.push_commits')
                fields = (
                    'builtin', record['id'], self.encoded(record['category']),
                    self.encoded(record['name']), record['targets'], record['target_source'],
                    record['references'], record['reference_source'], self.encoded(record['body']),
                    'Save', 'First', '1',
                )
                state['edited'] = True
                return '\x1cEDIT\x1c' + '\t'.join(fields)
            if title == '1. Git:':
                state['items'] = request_data['items']
            return None

        _requests, _process = self.run_picker(config.name, choose)
        self.assertEqual(state['items'], [
            '1. Push Commits', '2. Commit Changes (CFD)', '3. Commit Changes',
            '4. Remove', '5. Rename', '6. Move', '7. Create New Branch',
            '8. Switch Branch', '9. Delete Current Branch', '10. Delete Branch',
        ])
        active_ids = (store / 'builtin-prompts.tsv').read_text().splitlines()
        self.assertIn('git.push_commits', active_ids)
        override = (store / 'builtin-overrides.tsv').read_text().splitlines()
        record = next(row.split('\t') for row in override
                      if row.startswith('git.push_commits\t'))
        self.assertEqual(base64.b64decode(record[2]).decode(), 'Push Commits')
        order = (store / 'prompt-order.tsv').read_text().splitlines()
        self.assertEqual(order[0].split('\t')[1:], ['builtin', 'git.push_commits'])

    def test_builtin_edit_persists_runtime_input_metadata(self):
        config = self.make_no_list_config()
        self.addCleanup(config.cleanup)
        state = {'opened': False, 'edited': False, 'loaded': None}

        def choose(request_data, _index):
            title = self.menu_title(request_data)
            if title == 'No file list found:':
                return '1. Prompts'
            if title == 'Prompts:' and not state['opened']:
                state['opened'] = True
                return '1. Git'
            if title == '1. Git:':
                arguments = request_data['arguments']
                records = picker.decode_prompt_edit_records(
                    arguments[arguments.index('-prompt-edit-records') + 1])
                record = next(row for row in records if row['id'] == 'git.push_commits')
                if not state['edited']:
                    state['edited'] = True
                    fields = (
                        'builtin', record['id'], self.encoded(record['category']),
                        self.encoded(record['name']), record['targets'], record['target_source'],
                        record['references'], record['reference_source'], self.encoded(record['body']),
                        'Save', 'Position', '1', 'Yes', self.encoded('Branch context:'),
                        self.encoded('{{BRANCH_CONTEXT}}'),
                        'top', 'top', 'bottom',
                    )
                    return '\x1cEDIT\x1c' + '\t'.join(fields)
                state['loaded'] = record
            return None

        self.run_picker(config.name, choose)

        override = (Path(config.name) / 'prompt-picker' / 'builtin-overrides.tsv').read_text().splitlines()
        row = next(line.split('\t') for line in override if line.startswith('git.push_commits\t'))
        self.assertEqual(row[8], 'Yes')
        self.assertEqual(base64.b64decode(row[9]).decode(), 'Branch context:')
        self.assertEqual(base64.b64decode(row[10]).decode(), '{{BRANCH_CONTEXT}}')
        self.assertEqual(row[11], 'top')
        self.assertEqual(row[12:14], ['top', 'bottom'])
        self.assertIsNotNone(state['loaded'])
        self.assertEqual(state['loaded']['requires_user_input'], 'Yes')
        self.assertEqual(state['loaded']['input_placeholder'], '{{BRANCH_CONTEXT}}')
        self.assertEqual(state['loaded']['input_placement'], 'top')
        self.assertEqual(state['loaded']['target_placement'], 'top')
        self.assertEqual(state['loaded']['source_placement'], 'bottom')

    def test_legacy_custom_and_builtin_records_default_reference_placements_to_bottom(self):
        config = self.make_no_list_config()
        self.addCleanup(config.cleanup)
        store = Path(config.name) / 'prompt-picker'
        store.mkdir()
        (store / 'custom-prompts.tsv').write_text(self.custom_record(
            'legacy-targets', '2. AGENTS.md', 'Legacy target prompt', 'target body') + '\n')
        (store / 'builtin-overrides.tsv').write_text(self.builtin_override(
            'agents.update', '2. AGENTS.md', 'Edited AGENTS', 'agents body') + '\n')
        state = {'opened': False, 'records': None}

        def choose(request_data, _index):
            title = self.menu_title(request_data)
            if title == 'No file list found:':
                return '1. Prompts'
            if title == 'Prompts:' and not state['opened']:
                state['opened'] = True
                return '2. AGENTS.md'
            if title == 'AGENTS.md:':
                arguments = request_data['arguments']
                state['records'] = picker.decode_prompt_edit_records(
                    arguments[arguments.index('-prompt-edit-records') + 1])
            return None

        self.run_picker(config.name, choose)

        self.assertEqual({record['id']: (record['target_placement'], record['source_placement'])
                          for record in state['records']}, {
                              'legacy-targets': ('bottom', 'bottom'),
                              'agents.update': ('bottom', 'bottom'),
                          })

    def test_git_is_first_prompt_category_and_generates_original_commit_prompt(self):
        config = self.make_no_list_config()
        self.addCleanup(config.cleanup)

        def choose(request_data, _index):
            title = self.menu_title(request_data)
            if title == 'No file list found:':
                self.assertEqual(request_data['items'], ['1. Prompts'])
                return '1. Prompts'
            if title == 'Prompts:':
                self.assertEqual(request_data['items'][:11], [
                    '1. Git', '2. AGENTS.md', '3. FILEPATH.md', '4. STATE.md',
                    '5. AGENT_REPORT.md', '6. TASK_PLAN.md', '7. Markdown',
                    '8. C++', '9. CFD', '10. File Operations',
                    '11. Theory Guide Sections',
                ])
                return '1. Git'
            if title == '1. Git:':
                self.assertEqual(request_data['items'], [
                    '1. Commit Changes (CFD)', '2. Commit Changes', '3. Push Commits',
                    '4. Remove', '5. Rename', '6. Move', '7. Create New Branch',
                    '8. Switch Branch', '9. Delete Current Branch', '10. Delete Branch',
                ])
                self.assertIn('-prompt-actions', request_data['arguments'])
                self.assertIn('-prompt-edit-records', request_data['arguments'])
                return '1'
            if title == 'Prompt action:':
                return 'Generate prompt'
            return None

        requests, process = self.run_picker(config.name, choose)
        self.assertIn('Please inspect the current `git status` and `git diff`', process.stdout)
        self.assertFalse(any(self.menu_title(item) == 'Git Prompts:' for item in requests))

    def test_git_branch_action_keeps_its_interactive_generation(self):
        config = self.make_no_list_config()
        self.addCleanup(config.cleanup)

        def choose(request_data, _index):
            title = self.menu_title(request_data)
            if title == 'No file list found:':
                return '1. Prompts'
            if title == 'Prompts:':
                return '1. Git'
            if title == '1. Git:':
                return '6'
            if title == 'New branch name:':
                return 'feature/menu-migration'
            if title == 'Prompt action:':
                return 'Generate prompt'
            return None

        _requests, process = self.run_picker(config.name, choose)
        self.assertIn('git branch feature/menu-migration', process.stdout)
        self.assertIn('Keep the currently checked-out branch active.', process.stdout)

    def test_filepath_category_follows_agents_and_keeps_its_action(self):
        config = self.make_no_list_config()
        self.addCleanup(config.cleanup)
        opened_filepath = False

        def choose(request_data, _index):
            nonlocal opened_filepath
            title = self.menu_title(request_data)
            if title == 'No file list found:':
                return '1. Prompts'
            if title == 'Prompts:':
                self.assertEqual(request_data['items'][1:3], ['2. AGENTS.md', '3. FILEPATH.md'])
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

    def test_saved_prompts_use_the_exact_builtin_category_identity(self):
        config = self.make_no_list_config()
        self.addCleanup(config.cleanup)
        store = Path(config.name) / 'prompt-picker'
        store.mkdir()
        overrides = store / 'builtin-overrides.tsv'
        legacy_override = self.builtin_override(
            'agents.update', '1. AGENTS.md', 'Edited AGENTS', 'edited AGENTS body')
        overrides.write_text(legacy_override + '\n')
        custom_db = store / 'custom-prompts.tsv'
        legacy_custom = self.custom_record(
            'custom-legacy-category', '2. AGENTS.md', 'Legacy Category Prompt', 'custom body')
        custom_db.write_text(legacy_custom + '\n')

        state = {'opened_agents': False}

        def choose(request_data, _index):
            title = self.menu_title(request_data)
            items = request_data['items']
            if title == 'No file list found:':
                return '1. Prompts'
            if title == 'Prompts:':
                self.assertIn('2. AGENTS.md', items)
                self.assertNotIn('Custom — 2. AGENTS.md', items)
                if not state['opened_agents']:
                    state['opened_agents'] = True
                    return '2. AGENTS.md'
                return None
            if title == 'AGENTS.md:':
                self.assertIn('1. Edited AGENTS', items)
                self.assertIn('2. Legacy Category Prompt', items)
                return None
            return None

        _requests, _process = self.run_picker(config.name, choose)
        self.assertEqual(overrides.read_text().splitlines(), [legacy_override])
        catalog = (store / 'builtin-prompts.tsv').read_text().splitlines()
        self.assertIn('agents.update', catalog)
        self.assertEqual(custom_db.read_text(), legacy_custom + '\n')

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

    def test_add_prompt_to_existing_builtin_category_preserves_identity_and_fields(self):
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
            references='Yes', reference_source='FILEPATH.md', order_mode='Last')

        self.assertEqual(process.stdout, '')
        saved_records = [line.split('\t') for line in db.read_text().splitlines()]
        self.assertEqual(len(saved_records), 2)
        preserved = next(record for record in saved_records if record[0] == 'existing-1')
        self.assertEqual(base64.b64decode(preserved[2]).decode(), 'Keep This Prompt')
        self.assertEqual(base64.b64decode(preserved[7]).decode(), 'existing body')
        new_record = next(record for record in saved_records if record[0] != 'existing-1')
        self.assertEqual(base64.b64decode(new_record[1]).decode(), '2. AGENTS.md')
        self.assertEqual(base64.b64decode(new_record[2]).decode(), 'Added Review Prompt')
        self.assertEqual((new_record[3], new_record[4], new_record[5], new_record[6]),
                         ('Yes', 'Both', 'Yes', 'FILEPATH.md'))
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

        prompt_order = [row.split('\t') for row in (store / 'prompt-order.tsv').read_text().splitlines()]
        decoded_order = [
            (base64.b64decode(row[0]).decode(), row[1], row[2])
            for row in prompt_order
        ]
        self.assertEqual([row[:2] for row in decoded_order], [
            ('2. AGENTS.md', 'builtin'), ('2. AGENTS.md', 'custom'),
            ('2. AGENTS.md', 'custom'),
        ])

    def test_add_prompt_stores_runtime_input_defaults_and_loads_them_for_editing(self):
        config = self.make_no_list_config()
        self.addCleanup(config.cleanup)
        requests, process = self.run_add_prompt(
            config.name, placement='New Category', category='Runtime Input',
            name='Task Prompt', body='Do {{USER_INPUT}}.', requires_user_input='Yes',
            input_prompt_label='', input_placeholder='')
        self.assertEqual(process.stdout, '')
        database = Path(config.name) / 'prompt-picker' / 'custom-prompts.tsv'
        fields = database.read_text().strip().split('\t')
        self.assertEqual(len(fields), 14)
        self.assertEqual(fields[8], 'Yes')
        self.assertEqual(base64.b64decode(fields[9]).decode(), 'Enter your input:')
        self.assertEqual(base64.b64decode(fields[10]).decode(), '{{USER_INPUT}}')
        self.assertEqual(fields[11], 'top')
        self.assertEqual(fields[12:14], ['top', 'top'])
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
        self.assertEqual(loaded['input_prompt_label'], 'Enter your input:')
        self.assertEqual(loaded['input_placeholder'], '{{USER_INPUT}}')
        self.assertEqual(loaded['input_placement'], 'top')

    def test_add_prompt_persists_structure_input_body_and_order_after_preview_step(self):
        config = self.make_no_list_config()
        self.addCleanup(config.cleanup)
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
        fields = database.read_text().strip().split('\t')
        self.assertEqual((fields[3], fields[4], fields[5], fields[6], fields[8]),
                         ('Yes', 'Both', 'Yes', 'Theory_Guide_Sections.md', 'Yes'))
        self.assertEqual(base64.b64decode(fields[2]).decode(), 'Review Change')
        self.assertEqual(base64.b64decode(fields[7]).decode(), 'Review {{DETAILS}}.')
        self.assertEqual(base64.b64decode(fields[9]).decode(), 'Change details:')
        self.assertEqual(base64.b64decode(fields[10]).decode(), '{{DETAILS}}')
        self.assertEqual(fields[11], 'top')
        self.assertEqual(fields[12:14], ['top', 'bottom'])
        order_rows = (Path(config.name) / 'prompt-picker' / 'prompt-order.tsv').read_text()
        self.assertIn('\tcustom\t', order_rows)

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
        self.assertEqual((loaded_state['record']['target_placement'],
                          loaded_state['record']['source_placement']), ('top', 'bottom'))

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
                    self.custom_record('order-a', 'Ordering', 'A', 'body A'),
                    self.custom_record('order-b', 'Ordering', 'B', 'body B'),
                    self.custom_record('other-x', 'Other', 'X', 'body X'),
                    self.custom_record('other-y', 'Other', 'Y', 'body Y'),
                ]
                (store / 'custom-prompts.tsv').write_text('\n'.join(records) + '\n')
                order_rows = [
                    ('Ordering', 'custom', 'order-b'),
                    ('Ordering', 'custom', 'order-a'),
                    ('Other', 'custom', 'other-y'),
                    ('Other', 'custom', 'other-x'),
                ]
                (store / 'prompt-order.tsv').write_text(''.join(
                    f'{self.encoded(category)}\t{kind}\t{prompt_id}\n'
                    for category, kind, prompt_id in order_rows))

                requests, _process = self.run_add_prompt(
                    config.name, placement='Existing Category', category='Ordering',
                    name='Added', body='added body', order_mode=mode, position=position)

                stored = [line.split('\t') for line in
                          (store / 'custom-prompts.tsv').read_text().splitlines()]
                added_id = next(row[0] for row in stored
                                if base64.b64decode(row[2]).decode() == 'Added')
                persisted_order = [line.split('\t') for line in
                                   (store / 'prompt-order.tsv').read_text().splitlines()]
                decoded = [(base64.b64decode(row[0]).decode(), row[1], row[2])
                           for row in persisted_order]
                target_order = [row[2] for row in decoded if row[0] == 'Ordering']
                self.assertEqual(target_order, [added_id if item == 'added' else item
                                                for item in expected])
                self.assertEqual(len(target_order), len(set(target_order)))
                self.assertEqual([row for row in decoded if row[0] == 'Other'], [
                    ('Other', 'custom', 'other-y'), ('Other', 'custom', 'other-x'),
                ])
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
        requests, _process = self.run_add_prompt(
            config.name, placement='New Category', category='Created Category',
            name='New Category Prompt', body='new category body', order_mode='First')

        stored = [line.split('\t') for line in
                  (Path(config.name) / 'prompt-picker' / 'custom-prompts.tsv').read_text().splitlines()]
        self.assertEqual(len(stored), 1)
        self.assertEqual(base64.b64decode(stored[0][1]).decode(), 'Created Category')
        self.assertEqual(base64.b64decode(stored[0][2]).decode(), 'New Category Prompt')
        order = (Path(config.name) / 'prompt-picker' / 'prompt-order.tsv').read_text().splitlines()
        self.assertEqual(len(order), 1)
        self.assertEqual(base64.b64decode(order[0].split('\t')[0]).decode(), 'Created Category')
        category_order = (Path(config.name) / 'prompt-picker' / 'category-order.tsv').read_text()
        self.assertIn(self.encoded('Created Category'), category_order.splitlines())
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
        saved_order = [base64.b64decode(row).decode() for row in
                       (store / 'category-order.tsv').read_text().splitlines()]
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
        self.assertEqual((empty_category['custom_count'], empty_category['builtin_count']),
                         (0, 0))
        self.assertEqual(prompts_request['items'][empty_category['row']],
                         'Created Empty Category')
        stored_prompts = (store / 'custom-prompts.tsv').read_text().splitlines()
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
            'custom-1', 'Test Category', 'Renamed Prompt', 'updated body') + '\tNo\t' + \
            self.encoded('Enter your input:') + '\t' + self.encoded('{{USER_INPUT}}') + \
            '\tbottom\tbottom\tbottom'
        self.assertCountEqual(db.read_text().splitlines(), [updated, sibling])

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
            target_placement='top', source_placement='bottom')

        self.run_prompt_order_flow(config.name, 'Runtime Input', payload)

        row = db.read_text().strip().split('\t')
        self.assertEqual(row[8], 'Yes')
        self.assertEqual(base64.b64decode(row[9]).decode(), 'Describe the task:')
        self.assertEqual(base64.b64decode(row[10]).decode(), '{{TASK}}')
        self.assertEqual(row[11], 'top')
        self.assertEqual(row[12:14], ['top', 'bottom'])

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
        self.assertEqual(db.read_text(), second + '\n')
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
        self.assertIn('custom prompt no longer exists', process.stderr)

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
        self.assertEqual(db.read_text(), second + '\n')
        self.assertIn('custom prompt no longer exists', process.stderr)

    def test_deleting_last_custom_prompt_removes_empty_category(self):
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
        self.assertFalse(db.exists())

    def test_category_rename_updates_prompt_records_and_persists_contiguous_order(self):
        config = self.make_no_list_config()
        self.addCleanup(config.cleanup)
        store = Path(config.name) / 'prompt-picker'
        store.mkdir()
        custom = store / 'custom-prompts.tsv'
        overrides = store / 'builtin-overrides.tsv'
        prompt_order = store / 'prompt-order.tsv'
        category_order = store / 'category-order.tsv'
        custom.write_text(self.custom_record('category-custom', 'Shared Work',
                                             'Custom Work', 'custom body') + '\n')
        overrides.write_text(self.builtin_override(
            'agents.update', 'Shared Work', 'AGENTS Work', 'builtin body') + '\n')
        prompt_order.write_text(
            f'{self.encoded("Shared Work")}\tcustom\tcategory-custom\n'
            f'{self.encoded("Shared Work")}\tbuiltin\tagents.update\n')
        category_order.write_text(f'{self.encoded("Shared Work")}\n')
        payload = '\x1cCATEGORY_EDIT\x1c' + '\t'.join((
            self.encoded('Shared Work'), self.encoded('Renamed Work'), 'First', '1'))

        def choose(request_data, _index):
            title = self.menu_title(request_data)
            if title == 'No file list found:':
                return '1. Prompts'
            if title == 'Prompts:' and 'Shared Work' in request_data['items']:
                args = request_data['arguments']
                self.assertIn('-category-edit-records', args)
                records = picker.decode_category_edit_records(
                    args[args.index('-category-edit-records') + 1])
                descriptor = next(row for row in records
                                  if row['category'] == 'Shared Work')
                self.assertEqual((descriptor['custom_count'], descriptor['builtin_count']),
                                 (1, 1))
                return payload
            if title == 'Prompts:':
                self.assertIn('Renamed Work', request_data['items'])
                self.assertNotIn('Shared Work', request_data['items'])
                return None
            return None

        _requests, process = self.run_picker(config.name, choose)
        self.assertEqual(base64.b64decode(custom.read_text().split('\t')[1]).decode(),
                         'Renamed Work')
        override = next(row.split('\t') for row in overrides.read_text().splitlines()
                        if row.startswith('agents.update\t'))
        self.assertEqual(base64.b64decode(override[1]).decode(), 'Renamed Work')
        self.assertEqual([row.split('\t')[0] for row in prompt_order.read_text().splitlines()],
                         [self.encoded('Renamed Work'), self.encoded('Renamed Work')])
        ordered_categories = [base64.b64decode(row).decode()
                              for row in category_order.read_text().splitlines()]
        self.assertEqual(ordered_categories[0], 'Renamed Work')
        self.assertNotIn('Shared Work', ordered_categories)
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
        ordered_categories = [base64.b64decode(row).decode()
                              for row in category_order.read_text().splitlines()]
        self.assertEqual(ordered_categories[:2], ['Alpha Group', 'Gamma Group'])
        self.assertEqual(ordered_categories[-1], 'Beta Group')
        self.assertEqual(len(ordered_categories), len(set(ordered_categories)))

    def test_category_delete_permanently_removes_prompt_records_and_cleans_order(self):
        config = self.make_no_list_config()
        self.addCleanup(config.cleanup)
        store = Path(config.name) / 'prompt-picker'
        store.mkdir()
        custom = store / 'custom-prompts.tsv'
        legacy_overrides = store / 'builtin-overrides.tsv'
        catalog = store / 'builtin-prompts.tsv'
        prompt_order = store / 'prompt-order.tsv'
        category_order = store / 'category-order.tsv'
        custom.write_text(self.custom_record('category-delete-custom', 'Disposable',
                                             'Custom Work', 'custom body') + '\n')
        builtin_record = self.builtin_override(
            'state.create', 'Disposable', 'State Work', 'builtin body')
        legacy_overrides.write_text(builtin_record + '\n')
        prompt_order.write_text(
            f'{self.encoded("Disposable")}\tcustom\tcategory-delete-custom\n'
            f'{self.encoded("Disposable")}\tbuiltin\tstate.create\n')
        category_order.write_text(f'{self.encoded("Disposable")}\n')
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
        self.assertFalse(custom.exists())
        self.assertTrue(catalog.exists())
        self.assertNotIn('state.create', catalog.read_text().splitlines())
        self.assertFalse(any('Disposable' in row for row in catalog.read_text().splitlines()))
        self.assertFalse(legacy_overrides.exists())
        self.assertFalse((store / 'builtin-hidden.txt').exists())
        self.assertFalse(prompt_order.exists())
        ordered_categories = [base64.b64decode(row).decode()
                              for row in category_order.read_text().splitlines()]
        self.assertNotIn('Disposable', ordered_categories)
        self.assertEqual(len(ordered_categories), len(set(ordered_categories)))
        self.assertEqual(process.stderr, '')

    def test_builtin_delete_removes_catalog_record_and_blocks_generation(self):
        config = self.make_no_list_config()
        self.addCleanup(config.cleanup)
        store = Path(config.name) / 'prompt-picker'
        store.mkdir()
        overrides = store / 'builtin-overrides.tsv'
        catalog = store / 'builtin-prompts.tsv'
        prompt_order = store / 'prompt-order.tsv'
        active = self.builtin_override('agents.update', 'Edited Category', 'Edited AGENTS', 'edited body')
        other = self.builtin_override('state.create', 'Other Category', 'Other Prompt', 'other body')
        overrides.write_text(active + '\n' + other + '\n')
        prompt_order.write_text(
            f'{self.encoded("Edited Category")}\tbuiltin\tagents.update\n'
            f'{self.encoded("Other Category")}\tbuiltin\tstate.create\n')

        def choose(request_data, _index):
            title = self.menu_title(request_data)
            if title == 'No file list found:':
                return '1. Prompts'
            if title == 'Prompts:' and 'Edited Category' in request_data['items']:
                return 'Edited Category'
            if title == 'Edited Category:':
                return '\x1cDELETE\x1cbuiltin\tagents.update'
            return None

        requests, _process = self.run_picker(config.name, choose)
        catalog_rows = catalog.read_text().splitlines()
        self.assertNotIn('agents.update', catalog_rows)
        self.assertIn('state.create', catalog_rows)
        self.assertTrue(any(row.startswith('state.create\t') for row in overrides.read_text().splitlines()))
        self.assertFalse(any(row.startswith('agents.update\t') or 'edited body' in row
                             for row in overrides.read_text().splitlines()))
        self.assertFalse((store / 'builtin-hidden.txt').exists())
        self.assertEqual(prompt_order.read_text(), f'{self.encoded("Other Category")}\tbuiltin\tstate.create\n')
        root_menus = [item for item in requests if self.menu_title(item) == 'Prompts:']
        self.assertGreaterEqual(len(root_menus), 2)
        self.assertNotIn('Edited Category', root_menus[-1]['items'])
        self.assert_stale_prompt_cannot_run(config.name,
                                            'run_builtin_prompt_override "agents.update"',
                                            'built-in prompt no longer exists')

    def test_legacy_hidden_builtin_migrates_to_absence_without_tombstone(self):
        config = self.make_no_list_config()
        self.addCleanup(config.cleanup)
        store = Path(config.name) / 'prompt-picker'
        store.mkdir()
        overrides = store / 'builtin-overrides.tsv'
        hidden = store / 'builtin-hidden.txt'
        catalog = store / 'builtin-prompts.tsv'
        active = self.builtin_override('agents.update', 'Edited Category', 'Edited AGENTS', 'edited body')
        other = self.builtin_override('state.create', 'Other Category', 'Other Prompt', 'other body')
        overrides.write_text(active + '\n' + other + '\n')
        hidden.write_text('agents.update\n')

        def choose(request_data, _index):
            title = self.menu_title(request_data)
            items = request_data['items']
            if title == 'No file list found:':
                return '1. Prompts'
            if title == 'Prompts:':
                self.assertNotIn('Edited Category', items)
                return None
            return None

        self.run_picker(config.name, choose)
        rows = catalog.read_text().splitlines()
        self.assertNotIn('agents.update', rows)
        self.assertIn('state.create', rows)
        self.assertEqual(overrides.read_text().splitlines(), [
            other + '\tNo\t' + self.encoded('Enter your input:') + '\t' +
            self.encoded('{{USER_INPUT}}') + '\tbottom\tbottom\tbottom',
        ])
        self.assertFalse(hidden.exists())

    def assert_stale_prompt_cannot_run(self, config_home, invocation, error):
        marker = '\nif [[ -z "$FILE_PATH" ]]; then\n'
        source = self.script.read_text().split(marker, 1)[0]
        with tempfile.TemporaryDirectory(prefix='picker-delete-resolve-') as directory:
            root = Path(directory)
            (root / 'prompt_picker.sh').write_text(source + '\n' + invocation + '\n')
            environment = os.environ.copy()
            environment.update(PICKER_TEST_MODE='1', PICKER_WORKER='1', PICKER_ACTIVE_WIN='',
                               XDG_CONFIG_HOME=str(config_home))
            result = subprocess.run(['bash', str(root / 'prompt_picker.sh')], cwd=root,
                                    env=environment, capture_output=True, text=True,
                                    timeout=5)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout, '')
        self.assertIn(error, result.stderr)


class PickerHistoryTests(unittest.TestCase):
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
        self.assertEqual(selection.panel_empty_message(), 'No files selected')
        selection.toggle(0)
        self.assertEqual(selection.panel_items(), ['a.md'])
        self.assertEqual(selection.panel_empty_message(), '')
        selection.toggle(0)
        self.assertEqual(selection.panel_items(), [])
        self.assertEqual(selection.panel_empty_message(), 'No files selected')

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
        self.assertEqual(selection.panel_empty_message(), 'No files selected')
        empty = picker.MultiSelection([])
        self.assertEqual(empty.visible(), [])
        self.assertEqual(empty.panel_items(), [])
        self.assertEqual(empty.panel_empty_message(), 'No files selected')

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
        self.assertEqual(selection.validation_error(), 'Select at least 1 file.')
        selection.toggle(0)
        self.assertIsNone(selection.validation_error())
        selection.toggle(1)
        self.assertEqual(selection.validation_error(), 'Select no more than 1 file.')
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
                         'Select at least 1 file.')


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


class TheoryTargetFlowTests(unittest.TestCase):
    def run_flow(self, with_index, target, with_guide=True, action='7. Markdown'):
        script = Path(__file__).resolve().parents[1] / 'prompt_picker.sh'
        with tempfile.TemporaryDirectory(prefix='picker-theory-flow-') as tmp:
            root = Path(tmp)
            project = root / 'project'
            tool = root / 'tool'
            bindir = root / 'bin'
            project.mkdir()
            tool.mkdir()
            bindir.mkdir()
            (project / 'FILEPATH.md').write_text(
                'CPP | Solver | solver.cpp\nMD | Notes | notes.md\n')
            (tool / 'FILEPATH.md').write_text('MD | Other | other.md\n')
            if with_index:
                (project / 'Theory_Guide_Sections.md').write_text(
                    '| Section Title | Level | Last Updated |\n'
                    '| :--- | :---: | :---: |\n'
                    '| [Transport](Theory_Guide.md#transport) | H2 | 2026-01-01 |\n'
                    '| [Other](Theory_Guide.md#other) | H2 | 2026-01-01 |\n')
            if with_guide:
                (project / 'Theory_Guide.md').write_text('## Transport\n\nSection body.\n\n## Other\n\nUnrelated.\n')
            shutil.copyfile(script, tool / 'prompt_picker.sh')
            shutil.copyfile(script.with_name('picker_ui.py'), tool / 'picker_ui.py')
            shutil.copyfile(script.with_name('source_catalog.py'), tool / 'source_catalog.py')
            shutil.copyfile(script.with_name('prompt_assembly.py'), tool / 'prompt_assembly.py')
            clipboard = bindir / 'xclip'
            clipboard.write_text('#!/bin/sh\ncat >/dev/null\n')
            clipboard.chmod(0o755)
            server_path = str(root / 'menu.sock')
            server = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            server.bind(server_path)
            server.listen(1)
            server.settimeout(.2)
            stop = threading.Event()
            requests = []
            errors = []
            selected_sources = []
            menu_state = {'prompts': 0}

            def serve():
                while not stop.is_set():
                    try:
                        connection, _ = server.accept()
                    except socket.timeout:
                        continue
                    except OSError:
                        return
                    with connection:
                        request = json.loads(connection.makefile('rb').readline())
                        requests.append(request)
                        args = request['arguments']
                        title = args[args.index('-p') + 1]
                        if title == 'Select project inventory:':
                            answer = '0'
                        elif title == 'Select File or Action:':
                            answer = '1. Prompts'
                        elif title == 'Select target type:':
                            if target == 'theory':
                                answer = 'Theory Guide Sections' if not selected_sources else 'Done'
                            elif target == 'multiple':
                                answer = 'Theory Guide Sections' if not selected_sources else 'Done'
                            elif target in ('theory_then_file', 'file_then_theory'):
                                sequence = (['Theory Guide Sections', 'FILEPATH.md files', 'Done']
                                            if target == 'theory_then_file' else
                                            ['FILEPATH.md files', 'Theory Guide Sections', 'Done'])
                                answer = sequence[len(selected_sources)]
                            elif target in ('one_source', 'file'):
                                answer = 'FILEPATH.md files' if not selected_sources else 'Done'
                            elif target == 'file_repeat':
                                answer = 'FILEPATH.md files' if len(selected_sources) < 2 else 'Done'
                            else:
                                answer = 'FILEPATH.md files'
                            if answer in ('Theory Guide Sections', 'FILEPATH.md files'):
                                selected_sources.append(answer)
                        elif title == 'Select section(s) or Done:':
                            answer = ('\n'.join(request['items']) if target == 'multiple' else
                                      '\n'.join(request['items']) if target == 'theory_then_file' else
                                      request['items'][0])
                        elif title == 'Prompts:':
                            menu_state['prompts'] += 1
                            if menu_state['prompts'] > 1:
                                answer = None
                            elif 'Compiler' in action:
                                answer = '8. C++'
                            elif 'AGENTS' in action:
                                answer = '2. AGENTS.md'
                            else:
                                answer = action
                        elif title == 'Markdown:':
                            answer = '0'
                        elif title == 'C++:':
                            answer = '0' if 'Compiler' in action else '1'
                        elif title == 'STATE.md:':
                            answer = '0'
                        elif title == 'AGENTS.md:':
                            answer = '0'
                        elif title == 'Select target file or Done:':
                            answer = ('CPP | Solver | solver.cpp\nMD | Notes | notes.md'
                                      if target in ('theory_then_file', 'file_then_theory', 'one_source') else
                                      'CPP | Solver | solver.cpp')
                        elif title in ('Generate prompt:', 'Prompt action:'):
                            answer = 'Generate prompt'
                        else:
                            errors.append(title)
                            answer = ''
                        answer = stable_answer(request, answer)
                        response = {'cancel': True} if answer is None else {'value': answer}
                        connection.sendall((json.dumps(response) + '\n').encode())

            thread = threading.Thread(target=serve, daemon=True)
            thread.start()
            environment = os.environ.copy()
            environment.update(PICKER_TEST_MODE='1', PICKER_WORKER='1', PICKER_ACTIVE_WIN='', PICKER_SOCKET=server_path,
                               PICKER_GENERATION='theory-flow', XDG_CONFIG_HOME=str(root / 'config'),
                               PATH=str(bindir) + ':' + environment['PATH'])
            try:
                process = subprocess.run(['bash', str(tool / 'prompt_picker.sh')], cwd=project,
                                         env=environment, capture_output=True, text=True, timeout=10)
            finally:
                stop.set()
                server.close()
                thread.join(timeout=1)
            self.assertFalse(errors)
            self.assertEqual(process.returncode, 0, process.stderr)
            return requests, process.stdout

    def test_theory_target_opens_sections_without_file_selection(self):
        requests, output = self.run_flow(True, 'theory')
        titles = [request['arguments'][request['arguments'].index('-p') + 1] for request in requests]
        self.assertEqual(titles, ['Select project inventory:', 'Select File or Action:',
                                  'Prompts:', 'Markdown:', 'Select target type:',
                                  'Select section(s) or Done:', 'Select target type:',
                                  'Prompt action:'])
        self.assertNotIn('Theory Guide Sections', requests[1]['items'])
        self.assertFalse(any('Transport' in item for item in requests[1]['items']))
        source_choice = next(request for request in requests
                             if 'Select target type:' in request['arguments'])
        self.assertEqual(source_choice['items'],
                         ['FILEPATH.md files', 'Theory Guide Sections'])
        returned_choice = [request for request in requests
                           if 'Select target type:' in request['arguments']][-1]
        self.assertIn('Done', returned_choice['items'])
        section_request = next(request for request in requests
                               if 'Select section(s) or Done:' in request['arguments'])
        self.assertIn('Transport', section_request['items'][0])
        self.assertIn('Heading: `Transport`', output)
        self.assertIn('Level: `H2`', output)
        self.assertIn('Content file: `Theory_Guide.md`', output)
        self.assertIn('Anchor: `transport`', output)
        self.assertIn('Index file: `Theory_Guide_Sections.md`', output)
        self.assertIn('Theory_Guide.md#transport', output)
        self.assertNotIn('Section body.', output)
        self.assertNotIn('Unrelated.', output)
        self.assertNotIn('solver.cpp', output)

    def test_existing_file_flow_with_and_without_theory_index(self):
        for with_index, with_guide in ((False, True), (True, False), (True, True)):
            with self.subTest(with_index=with_index, with_guide=with_guide):
                requests, output = self.run_flow(with_index, 'file', with_guide)
                root_items = requests[1]['items']
                self.assertNotIn('Theory Guide Sections', root_items)
                self.assertEqual(any('Select target type:' in request['arguments'] for request in requests),
                                 with_index and with_guide)
                file_request = next(request for request in requests
                                    if 'Select target file or Done:' in request['arguments'])
                self.assertEqual(file_request['items'], ['CPP | Solver | solver.cpp',
                                                        'MD | Notes | notes.md'])
                self.assertIn('solver.cpp', output)
                self.assertNotIn('Selected target section(s)', output)

    def test_other_file_prompt_offers_sections(self):
        requests, output = self.run_flow(True, 'theory', action='11. Fix Compiler / Syntax Issues')
        self.assertTrue(any('Select target type:' in request['arguments'] for request in requests))
        self.assertIn('Heading: `Transport`', output)
        self.assertNotIn('Section body.', output)

    def test_multiple_sections_include_both_precise_locators_without_bodies(self):
        requests, output = self.run_flow(True, 'multiple')
        self.assertIn('Heading: `Transport`', output)
        self.assertIn('Heading: `Other`', output)
        self.assertIn('Anchor: `transport`', output)
        self.assertIn('Anchor: `other`', output)
        self.assertNotIn('Section body.', output)
        self.assertNotIn('Unrelated.', output)

    def test_theory_then_files_returns_to_source_choice_and_keeps_both(self):
        requests, output = self.run_flow(True, 'theory_then_file')
        titles = [request['arguments'][request['arguments'].index('-p') + 1]
                  for request in requests]
        self.assertEqual(titles.count('Select target type:'), 3)
        self.assertLess(titles.index('Select section(s) or Done:'),
                        len(titles) - 2)
        self.assertIn('solver.cpp', output)
        self.assertIn('notes.md', output)
        self.assertIn('Heading: `Transport`', output)
        self.assertIn('Heading: `Other`', output)
        self.assertNotIn('Section body.', output)
        self.assertNotIn('Unrelated.', output)

    def test_files_then_theory_keeps_both(self):
        requests, output = self.run_flow(True, 'file_then_theory')
        self.assertIn('solver.cpp', output)
        self.assertIn('notes.md', output)
        self.assertIn('Heading: `Transport`', output)
        self.assertNotIn('Section body.', output)

    def test_single_source_selection_finishes_only_after_done(self):
        requests, output = self.run_flow(True, 'one_source')
        titles = [request['arguments'][request['arguments'].index('-p') + 1]
                  for request in requests]
        self.assertEqual(titles.count('Select target type:'), 2)
        self.assertLess(titles.index('Select target file or Done:'),
                        titles.index('Prompt action:'))
        self.assertIn('solver.cpp', output)

    def test_reselecting_a_file_does_not_duplicate_it(self):
        requests, output = self.run_flow(True, 'file_repeat')
        self.assertEqual(output.count('solver.cpp'), 1)

    def test_untargeted_prompt_skips_target_choice(self):
        requests, output = self.run_flow(True, 'file', action='Update AGENTS.md')
        self.assertFalse(any('Select target type:' in request['arguments'] for request in requests))
        self.assertNotIn('Selected target section(s)', output)


class PromptOutputTests(unittest.TestCase):
    script = Path(__file__).resolve().parents[1] / 'prompt_picker.sh'
    catalog_script = script.with_name('source_catalog.py')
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

    def run_prompt(self, action, groups=(), with_inventory=True, root_files=None,
                   clipboard_fails=False, expected_return=0, expected_error=None):
        with tempfile.TemporaryDirectory(prefix='picker-output-test-') as tmp:
            root = Path(tmp)
            if with_inventory:
                (root / 'FILEPATH.md').write_text(self.inventory)
            script_copy = root / 'prompt_picker.sh'
            shutil.copyfile(self.script, script_copy)
            shutil.copyfile(self.script.with_name('picker_ui.py'), root / 'picker_ui.py')
            shutil.copyfile(self.catalog_script, root / 'source_catalog.py')
            shutil.copyfile(self.script.with_name('prompt_assembly.py'), root / 'prompt_assembly.py')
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

            def serve():
                group_number = 0
                prompt_selected = False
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
                        if title == 'No file list found:':
                            answer = '1. Prompts'
                        elif title == 'Select File or Action:':
                            answer = ('\n'.join(root_files) if root_files is not None
                                      else '1. Prompts')
                        elif title == 'Action for target:':
                            answer = action
                        elif title == 'Prompts:':
                            if prompt_selected:
                                answer = None
                            elif action == 'Create':
                                answer = '4. STATE.md'
                            elif 'Markdown' in action:
                                answer = '7. Markdown'
                            elif 'Backup File' in action:
                                answer = '10. File Operations'
                            else:
                                answer = action
                            prompt_selected = True
                        elif title == 'STATE.md:':
                            answer = '0'
                        elif title == 'Markdown:':
                            answer = '0'
                        elif title == 'File Operations:':
                            answer = '1'
                        elif title == 'Select targets type:':
                            answer = 'FILEPATH.md files' if group_number == 0 else 'Done'
                        elif title == 'Prompt action:':
                            answer = 'Generate prompt'
                        elif title.startswith('Select targets file or Done:'):
                            answer = '\n'.join(groups[group_number])
                            group_number += 1
                        elif title.startswith('Select target file or Done:'):
                            answer = '\n'.join(groups[group_number])
                            group_number += 1
                        elif title.startswith('Select source file or Done:'):
                            answer = '\n'.join(groups[group_number])
                            group_number += 1
                        elif title == 'Generate prompt:':
                            answer = 'Generate prompt'
                        else:
                            server_errors.append(f'Unexpected menu: {title}')
                            answer = ''
                        answer = stable_answer(request, answer)
                        response = {'cancel': True} if answer is None else {'value': answer}
                        connection.sendall((json.dumps(response) + '\n').encode())
                        if title in ('Generate prompt:', 'Prompt action:'):
                            return

            thread = threading.Thread(target=serve, daemon=True)
            thread.start()
            environment = os.environ.copy()
            environment.update(PICKER_TEST_MODE='1', PICKER_WORKER='1', PICKER_ACTIVE_WIN='', PICKER_SOCKET=server_path,
                               PICKER_GENERATION='output-test', XDG_CONFIG_HOME=str(root / 'config'),
                               PATH=str(bindir) + ':' + environment['PATH'])
            process = None
            try:
                process = subprocess.run(['bash', str(script_copy)], cwd=root, env=environment,
                                         capture_output=True, text=True, timeout=10)
            finally:
                stop.set()
                server.close()
                thread.join(timeout=1)
            self.assertFalse(server_errors, server_errors)
            self.assertIsNotNone(process)
            self.assertEqual(process.returncode, expected_return, process.stderr)
            if root_files is not None:
                root_request = next(request for request in seen
                                    if request['arguments'][request['arguments'].index('-p') + 1]
                                    == 'Select File or Action:')
                self.assertIn('-multi-select', root_request['arguments'])
                self.assertIn('-multi-start', root_request['arguments'])
                self.assertEqual(root_request['arguments'][
                    root_request['arguments'].index('-multi-start') + 1], '1')
                self.assertEqual(
                    picker.source_management_root(root_request['arguments']),
                    str(root.resolve()))
            self.assertTrue(process.stdout.strip(), 'prompt output must be non-empty')
            if expected_error:
                self.assertIn(expected_error, process.stderr)
            if root_files is not None:
                titles = [request['arguments'][request['arguments'].index('-p') + 1]
                          for request in seen]
                self.assertEqual(titles, ['Select File or Action:', 'Prompt action:'])
            else:
                self.assertEqual(seen[-1]['arguments'][seen[-1]['arguments'].index('-p') + 1],
                                 'Prompt action:')
            return process.stdout

    def test_no_file_prompt_is_printed(self):
        output = self.run_prompt('Create', with_inventory=False)
        self.assertIn('STATE.md', output)
        self.assertIn('current status', output)

    def test_single_file_prompt_contains_selected_path(self):
        output = self.run_prompt('8. Fix Markdown', groups=[['MD | Readme | README.md']])
        self.assertIn('`README.md`', output)

    def test_multi_file_one_group_contains_all_selected_paths(self):
        output = self.run_prompt('18. Backup File', groups=[[
            'MD | Readme | README.md', 'PY | Picker UI | picker_ui.py']])
        self.assertIn('Target file:\nREADME.md', output)
        self.assertIn('Target file:\npicker_ui.py', output)

    def test_root_inventory_uses_shared_multi_select_and_commits_multiple_files(self):
        root_files = ['MD | Readme | README.md',
                      'PY | Picker UI | picker_ui.py']
        output = self.run_prompt('', root_files=root_files)
        self.assertIn('Selected files:', output)
        self.assertIn('README.md', output)
        self.assertIn('picker_ui.py', output)

    def test_root_inventory_single_file_commits_without_another_menu(self):
        output = self.run_prompt('', root_files=['MD | Readme | README.md'])
        self.assertIn('Selected files: Readme file in the path: `README.md`.', output)

    def test_clipboard_failure_still_prints_prompt_and_reports_error(self):
        output = self.run_prompt('Create', with_inventory=False,
                                 clipboard_fails=True, expected_return=0,
                                 expected_error='Could not copy the prompt to the clipboard.')
        self.assertIn('STATE.md', output)


class SyncFlowTests(unittest.TestCase):
    script = Path(__file__).resolve().parents[1] / 'prompt_picker.sh'

    @staticmethod
    def menu_title(request):
        args = request['arguments']
        return args[args.index('-p') + 1] if '-p' in args else ''

    def chooser_requests(self, requests, title):
        return [request for request in requests if self.menu_title(request) == title]

    def prompt_blocks(self, output):
        target_heading = 'Target Entities — To Be Updated'
        reference_heading = 'Reference Entities — Read-Only'
        self.assertIn(target_heading, output)
        self.assertIn(reference_heading, output)
        self.assertLess(output.index(target_heading), output.index(reference_heading))
        target_block = output.split(target_heading, 1)[1].split(reference_heading, 1)[0]
        reference_block = output.split(reference_heading, 1)[1].split(
            'Synchronization Instructions:', 1)[0]
        return target_block, reference_block

    def run_sync(self, target_choices, reference_choices, target_files=(),
                 target_sections=(), reference_files=(), reference_sections=(),
                 manifest_entries=(), manifest_files=None, inventory_text=None,
                 include_theory=True, prepare_sources=None):
        with tempfile.TemporaryDirectory(prefix='picker-sync-test-') as directory:
            root = Path(directory)
            (root / 'FILEPATH.md').write_text(
                inventory_text if inventory_text is not None else
                'CPP | First | first.cpp\nCPP | Second | second.cpp\n'
                'MD | Hidden | nested/README.md\n', encoding='utf-8')
            if include_theory:
                (root / 'Theory_Guide_Sections.md').write_text(
                    '| Section Title | Level |\n| --- | --- |\n'
                    '| [Alpha](Theory_Guide.md#alpha) | H2 |\n'
                    '| [Beta](Theory_Guide.md#beta) | H3 |\n')
                (root / 'Theory_Guide.md').write_text(
                    '## Alpha\nSECRET SECTION BODY\n\n### Beta\nSECRET NESTED BODY\n')
            (root / 'first.cpp').write_text('SECRET FILE BODY')
            (root / 'second.cpp').write_text('SECOND SECRET BODY')
            if manifest_files:
                for relative_path, contents in manifest_files.items():
                    path = root / relative_path
                    path.parent.mkdir(parents=True, exist_ok=True)
                    path.write_text(contents, encoding='utf-8')
            if manifest_entries:
                (root / '.prompt_sources.json').write_text(
                    json.dumps({'version': 1, 'sources': manifest_entries}), encoding='utf-8')
            if prepare_sources:
                prepare_sources(root)
            shutil.copyfile(self.script, root / 'prompt_picker.sh')
            shutil.copyfile(self.script.with_name('picker_ui.py'), root / 'picker_ui.py')
            shutil.copyfile(self.script.with_name('source_catalog.py'), root / 'source_catalog.py')
            shutil.copyfile(self.script.with_name('prompt_assembly.py'), root / 'prompt_assembly.py')
            bindir = root / 'bin'
            bindir.mkdir()
            notify_log = root / 'notify.log'
            notifier = bindir / 'notify-send'
            notifier.write_text('#!/bin/sh\nprintf "%s\\n" "$*" >> "$NOTIFY_LOG"\n',
                                encoding='utf-8')
            notifier.chmod(0o755)
            clipboard = bindir / 'xclip'
            clipboard.write_text('#!/bin/sh\ncat >/dev/null\n')
            clipboard.chmod(0o755)
            server = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            socket_path = str(root / 'menu.sock')
            server.bind(socket_path)
            server.listen(1)
            server.settimeout(.2)
            stopped = threading.Event()
            requests = []
            errors = []
            state = {'stage': '', 'target_index': 0, 'reference_index': 0, 'prompts': 0}

            def choose(items, needles):
                return '\n'.join(item for item in items
                                 if any(needle in item for needle in needles))

            def serve():
                while not stopped.is_set():
                    try:
                        connection, _ = server.accept()
                    except socket.timeout:
                        continue
                    except OSError:
                        return
                    with connection:
                        request = json.loads(connection.makefile('rb').readline())
                        requests.append(request)
                        title = self.menu_title(request)
                        if title == 'Select File or Action:':
                            answer = '1. Prompts'
                        elif title == 'Prompts:':
                            state['prompts'] += 1
                            answer = '10. File Operations' if state['prompts'] == 1 else ''
                        elif title == 'File Operations:':
                            answer = '0'
                        elif title == 'Select Target Entity/Entities (To Be Updated)':
                            state['stage'] = 'target'
                            answer = (target_choices[state['target_index']]
                                      if state['target_index'] < len(target_choices) else None)
                            state['target_index'] += 1
                        elif title == 'Select Reference Entity/Entities (Read-Only)':
                            state['stage'] = 'reference'
                            answer = (reference_choices[state['reference_index']]
                                      if state['reference_index'] < len(reference_choices) else None)
                            state['reference_index'] += 1
                        elif title == 'Select target file or Done:':
                            answer = choose(request['items'], target_files)
                        elif title == 'Select targets file or Done:':
                            answer = choose(request['items'], target_files)
                        elif title == 'Select reference file or Done:':
                            answer = choose(request['items'], reference_files)
                        elif title == 'Select target item or Done:':
                            answer = choose(request['items'], target_files)
                        elif title == 'Select reference item or Done:':
                            answer = choose(request['items'], reference_files)
                        elif (title == 'Select section(s) or Done:' or
                              title.startswith('Select target section(s) or Done:') or
                              title.startswith('Select reference section(s) or Done:')):
                            needles = (target_sections if state['stage'] == 'target'
                                       else reference_sections)
                            answer = choose(request['items'], needles)
                        elif title == 'Prompt action:':
                            answer = 'Generate prompt'
                        else:
                            errors.append(title)
                            answer = ''
                        answer = stable_answer(request, answer)
                        response = {'cancel': True} if answer is None else {'value': answer}
                        connection.sendall((json.dumps(response) + '\n').encode())
                        if title == 'Prompt action:':
                            return

            thread = threading.Thread(target=serve, daemon=True)
            thread.start()
            environment = os.environ.copy()
            environment.update(PICKER_TEST_MODE='1', PICKER_WORKER='1', PICKER_ACTIVE_WIN='', PICKER_SOCKET=socket_path,
                               PICKER_GENERATION='sync-test', XDG_CONFIG_HOME=str(root / 'config'),
                               NOTIFY_LOG=str(notify_log),
                               PATH=str(bindir) + ':' + environment['PATH'])
            try:
                process = subprocess.run(['bash', str(root / 'prompt_picker.sh')], cwd=root,
                                         env=environment, capture_output=True, text=True, timeout=10)
            finally:
                stopped.set()
                server.close()
                thread.join(timeout=1)
            self.assertFalse(errors)
            self.assertEqual(process.returncode, 0, process.stderr)
            self.last_sync_stderr = process.stderr
            self.last_sync_notifications = (notify_log.read_text(encoding='utf-8')
                                            if notify_log.exists() else '')
            return requests, process.stdout

    def test_target_file_then_reference_section(self):
        requests, output = self.run_sync(
            ['FILEPATH.md files', 'Done'],
            ['Theory Guide Sections', 'Done'],
            target_files=['first.cpp'],
            reference_sections=['Alpha'])
        target_block, reference_block = self.prompt_blocks(output)
        self.assertIn('first.cpp', target_block)
        self.assertNotIn('Alpha', target_block)
        self.assertIn('Heading: `Alpha`', reference_block)
        self.assertIn('Level: `H2`', reference_block)
        self.assertIn('Content file: `Theory_Guide.md`', reference_block)
        self.assertIn('Anchor: `alpha`', reference_block)
        self.assertNotIn('first.cpp', reference_block)
        self.assertIn('Update the targets based on the references.', output)
        self.assertIn('Never edit, rewrite, reformat, or otherwise modify any reference entity.',
                      output)
        self.assertNotIn('SECRET', output)
        titles = [self.menu_title(request) for request in requests]
        self.assertLess(titles.index('Select Target Entity/Entities (To Be Updated)'),
                        titles.index('Select Reference Entity/Entities (Read-Only)'))
        target_choosers = self.chooser_requests(
            requests, 'Select Target Entity/Entities (To Be Updated)')
        self.assertNotIn('Done', target_choosers[0]['items'])
        self.assertIn('Done', target_choosers[1]['items'])
        reference_choosers = self.chooser_requests(
            requests, 'Select Reference Entity/Entities (Read-Only)')
        self.assertNotIn('Done', reference_choosers[0]['items'])
        self.assertIn('Done', reference_choosers[1]['items'])
        file_request = self.chooser_requests(requests, 'Select target file or Done:')[0]
        self.assertFalse(any('README' in item for item in file_request['items']))

    def test_multiple_targets_then_multiple_references(self):
        requests, output = self.run_sync(
            ['FILEPATH.md files', 'Theory Guide Sections', 'Done'],
            ['FILEPATH.md files', 'Theory Guide Sections', 'Done'],
            target_files=['first.cpp', 'second.cpp'],
            target_sections=['Beta'],
            reference_files=['second.cpp'],
            reference_sections=['Alpha'])
        target_block, reference_block = self.prompt_blocks(output)
        for needle in ('first.cpp', 'second.cpp', 'Heading: `Beta`', 'Level: `H3`',
                       'Anchor: `beta`'):
            self.assertIn(needle, target_block)
        self.assertNotIn('Alpha', target_block)
        self.assertIn('second.cpp', reference_block)
        self.assertIn('Heading: `Alpha`', reference_block)
        self.assertIn('Anchor: `alpha`', reference_block)
        self.assertNotIn('Beta', reference_block)
        self.assertNotIn('first.cpp', reference_block)
        self.assertNotIn('SECRET', output)
        self.assertIn('If multiple targets or references are selected, preserve their associations',
                      output)
        self.assertIn('do not modify the overlapping reference content', output)
        reference_file_request = self.chooser_requests(
            requests, 'Select reference file or Done:')[0]
        self.assertFalse(any('README' in item for item in reference_file_request['items']))

    def test_manifest_sources_filter_roles_and_render_section_locators(self):
        def section_source(source_id, display, role, index_path, content_path, heading, anchor):
            return {
                'id': source_id,
                'path': index_path,
                'displayName': display,
                'parser': {'type': 'markdown_section_table',
                           'options': {'contentPath': content_path}},
                'allowedRoles': role,
            }

        files = {}
        entries = []
        for source_id, display, role, prefix, heading, anchor, level in (
                ('target-guide', 'Target Only Guide', ['target'], 'target', 'Target Section', 'target-area', 'H2'),
                ('reference-guide', 'Reference Only Guide', ['reference'], 'reference', 'Reference Section', 'reference-area', 'H3'),
                ('dual-guide', 'Dual Guide', ['target', 'reference'], 'dual', 'Dual Section', 'dual-area', 'H2')):
            index_path = f'guides/{prefix}-sections.md'
            content_path = f'guides/{prefix}-guide.md'
            files[index_path] = (
                '| Section Title | Level | Last Updated |\n'
                '| --- | --- | --- |\n'
                f'| [{heading}]({content_path}#{anchor}) | {level} | 2026-11-29 |\n')
            files[content_path] = f'## {heading}\nSECRET {heading} body\n'
            entries.append(section_source(source_id, display, role, index_path,
                                          content_path, heading, anchor))

        requests, output = self.run_sync(
            ['Target Only Guide', 'FILEPATH.md files', 'Done'],
            ['Reference Only Guide', 'FILEPATH.md files', 'Done'],
            target_files=['first.cpp'], target_sections=['Target Section'],
            reference_files=['second.cpp'], reference_sections=['Reference Section'],
            manifest_entries=entries, manifest_files=files)
        target_block, reference_block = self.prompt_blocks(output)
        target_chooser = self.chooser_requests(
            requests, 'Select Target Entity/Entities (To Be Updated)')[0]
        reference_chooser = self.chooser_requests(
            requests, 'Select Reference Entity/Entities (Read-Only)')[0]
        self.assertIn('Target Only Guide', target_chooser['items'])
        self.assertIn('Dual Guide', target_chooser['items'])
        self.assertNotIn('Reference Only Guide', target_chooser['items'])
        self.assertIn('Reference Only Guide', reference_chooser['items'])
        self.assertIn('Dual Guide', reference_chooser['items'])
        self.assertNotIn('Target Only Guide', reference_chooser['items'])
        self.assertIn('Heading: `Target Section`', target_block)
        self.assertIn('Level: `H2`', target_block)
        self.assertIn('Content file: `guides/target-guide.md`', target_block)
        self.assertIn('Anchor: `target-area`', target_block)
        self.assertIn('Index file: `guides/target-sections.md`', target_block)
        self.assertIn('Heading: `Reference Section`', reference_block)
        self.assertIn('Level: `H3`', reference_block)
        self.assertIn('Content file: `guides/reference-guide.md`', reference_block)
        self.assertIn('Anchor: `reference-area`', reference_block)
        self.assertNotIn('SECRET', output)

    def test_sources_added_to_selected_root_are_immediately_selectable(self):
        def add_sources(root):
            (root / 'added-targets.md').write_text(
                'CPP | Added target | added.cpp\n', encoding='utf-8')
            (root / 'added-references.md').write_text(
                'MD | Added reference | added-reference.md\n', encoding='utf-8')
            source_catalog.save_manifest_source(root, {
                'id': 'new-target-source', 'path': 'added-targets.md',
                'displayName': 'New target source',
                'parser': {'type': 'filepath_inventory', 'options': {}},
                'allowedRoles': ['target'],
            })
            source_catalog.save_manifest_source(root, {
                'id': 'new-reference-source', 'path': 'added-references.md',
                'displayName': 'New reference source',
                'parser': {'type': 'filepath_inventory', 'options': {}},
                'allowedRoles': ['reference'],
            })

        requests, output = self.run_sync(
            ['New target source', 'Done'], ['New reference source', 'Done'],
            target_files=['CPP | Added target | added.cpp'],
            reference_files=['MD | Added reference | added-reference.md'],
            include_theory=False, prepare_sources=add_sources)
        target_block, reference_block = self.prompt_blocks(output)
        self.assertIn('New target source', self.chooser_requests(
            requests, 'Select Target Entity/Entities (To Be Updated)')[0]['items'])
        self.assertIn('New reference source', self.chooser_requests(
            requests, 'Select Reference Entity/Entities (Read-Only)')[0]['items'])
        self.assertIn('added.cpp', target_block)
        self.assertNotIn('added-reference.md', target_block)
        self.assertIn('added-reference.md', reference_block)
        self.assertNotIn('added.cpp', reference_block)

    def test_empty_target_selection_cannot_proceed(self):
        requests, output = self.run_sync([''], ['Theory Guide Sections', 'Done'])
        self.assertEqual(output.strip(), '')
        titles = [self.menu_title(request) for request in requests]
        self.assertNotIn('Prompt action:', titles)
        self.assertEqual(titles.count('Prompts:'), 2)
        target_choosers = self.chooser_requests(
            requests, 'Select Target Entity/Entities (To Be Updated)')
        self.assertNotIn('Done', target_choosers[0]['items'])

    def test_empty_primary_inventory_reports_once_then_returns_to_parent(self):
        requests, output = self.run_sync(
            [], [], inventory_text='# No selectable inventory rows\n---\n',
            include_theory=False)
        titles = [self.menu_title(request) for request in requests]
        message = 'No available source contains selectable target items in the selected project.'
        self.assertEqual(output, '')
        self.assertEqual(self.last_sync_stderr.count(message), 1)
        self.assertEqual(self.last_sync_notifications, '')
        self.assertEqual(titles.count('Prompts:'), 2)
        self.assertNotIn('Select Target Entity/Entities (To Be Updated)', titles)
        self.assertNotIn('Prompt action:', titles)

    def test_empty_reference_selection_cannot_proceed(self):
        requests, output = self.run_sync(
            ['FILEPATH.md files', 'Done'], [''],
            target_files=['first.cpp'])
        self.assertEqual(output.strip(), '')
        titles = [self.menu_title(request) for request in requests]
        self.assertNotIn('Prompt action:', titles)
        reference_choosers = self.chooser_requests(
            requests, 'Select Reference Entity/Entities (Read-Only)')
        self.assertNotIn('Done', reference_choosers[0]['items'])

    def test_separate_sync_runs_keep_selections_isolated(self):
        _, first_output = self.run_sync(
            ['FILEPATH.md files', 'Done'], ['Theory Guide Sections', 'Done'],
            target_files=['first.cpp'], reference_sections=['Alpha'])
        _, second_output = self.run_sync(
            ['FILEPATH.md files', 'Done'], ['Theory Guide Sections', 'Done'],
            target_files=['second.cpp'], reference_sections=['Beta'])
        first_target, first_reference = self.prompt_blocks(first_output)
        second_target, second_reference = self.prompt_blocks(second_output)
        self.assertIn('first.cpp', first_target)
        self.assertNotIn('second.cpp', first_target)
        self.assertIn('Alpha', first_reference)
        self.assertNotIn('Beta', first_reference)
        self.assertIn('second.cpp', second_target)
        self.assertNotIn('first.cpp', second_target)
        self.assertIn('Beta', second_reference)
        self.assertNotIn('Alpha', second_reference)


class SavedPromptRootSourceTests(unittest.TestCase):
    script = Path(__file__).resolve().parents[1] / 'prompt_picker.sh'

    def run_saved_prompt_in_root(self, root_label):
        with tempfile.TemporaryDirectory(prefix='picker-saved-root-') as temporary:
            root = Path(temporary)
            extra = root / 'extra'
            extra.mkdir()
            label = f'{root_label} Additional'
            path = f'{root_label.lower()}-additional.cpp'
            (root / 'FILEPATH.md').write_text('CPP | Main | main.cpp\n', encoding='utf-8')
            (extra / 'FILEPATH.md').write_text(f'CPP | {label} | {path}\n', encoding='utf-8')
            (root / '.prompt_sources.json').write_text(json.dumps({
                'version': 1,
                'sources': [{
                    'id': 'shared-extra',
                    'path': 'extra/FILEPATH.md',
                    'displayName': label,
                    'parser': {'type': 'filepath_inventory', 'options': {}},
                    'allowedRoles': ['target', 'reference'],
                }],
            }), encoding='utf-8')
            shutil.copyfile(self.script, root / 'prompt_picker.sh')
            shutil.copyfile(self.script.with_name('picker_ui.py'), root / 'picker_ui.py')
            shutil.copyfile(self.script.with_name('source_catalog.py'), root / 'source_catalog.py')
            shutil.copyfile(self.script.with_name('prompt_assembly.py'), root / 'prompt_assembly.py')
            prefix = self.script.read_text(encoding='utf-8').split(
                '\nif [[ -z "$FILE_PATH" ]]; then\n', 1)[0]
            suffix = (
                '\nSOURCE_CATALOG_JSON=$(python3 "$SCRIPT_DIR/source_catalog.py" '
                '--root "$(dirname -- "$FILE_PATH")") || exit 20\n'
                'catalog_load_items || exit 21\n'
                'THEORY_GUIDE_INDEX="$(dirname -- "$FILE_PATH")/Theory_Guide_Sections.md"\n'
                'FILE_MENU_LIST=$(get_file_menu_list)\n'
                'run_saved_prompt "root-independent-prompt"\n')
            (root / 'run_saved.sh').write_text(prefix + suffix, encoding='utf-8')
            config = root / 'config' / 'prompt-picker'
            config.mkdir(parents=True)
            encode = lambda value: base64.b64encode(value.encode()).decode()
            record = '\t'.join((
                'root-independent-prompt', encode('Shared'), encode('Shared Prompt'),
                'Yes', 'Both', 'Yes', 'Both', encode('Use selected context.'),
            ))
            (config / 'custom-prompts.tsv').write_text(record + '\n', encoding='utf-8')
            bindir = root / 'bin'
            bindir.mkdir()
            clipboard = bindir / 'xclip'
            clipboard.write_text('#!/bin/sh\ncat >/dev/null\n', encoding='utf-8')
            clipboard.chmod(0o755)
            socket_path = str(root / 'menu.sock')
            server = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            server.bind(socket_path)
            server.listen(1)
            server.settimeout(.2)
            stopped = threading.Event()
            requests = []
            errors = []
            state = {'target': 0, 'reference': 0}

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
                        title = request_data['arguments'][request_data['arguments'].index('-p') + 1]
                        if title == 'Select targets type:':
                            answer = label if state['target'] == 0 else 'Done'
                            state['target'] += 1
                        elif title == 'Select references type:':
                            answer = label if state['reference'] == 0 else 'Done'
                            state['reference'] += 1
                        elif title in ('Select targets item or Done:',
                                       'Select references item or Done:'):
                            answer = request_data['items'][0]
                        elif title == 'Prompt action:':
                            answer = 'Generate prompt'
                        else:
                            errors.append(title)
                            answer = None
                        answer = stable_answer(request_data, answer)
                        response = {'cancel': True} if answer is None else {'value': answer}
                        connection.sendall((json.dumps(response) + '\n').encode())
                        if title == 'Prompt action:':
                            return

            thread = threading.Thread(target=serve, daemon=True)
            thread.start()
            environment = os.environ.copy()
            environment.update(PICKER_TEST_MODE='1', PICKER_WORKER='1', PICKER_ACTIVE_WIN='',
                               PICKER_SOCKET=socket_path, PICKER_GENERATION='saved-root-test',
                               XDG_CONFIG_HOME=str(root / 'config'),
                               PATH=str(bindir) + ':' + environment['PATH'])
            try:
                process = subprocess.run(['bash', str(root / 'run_saved.sh')], cwd=root,
                                         env=environment, capture_output=True, text=True, timeout=10)
            finally:
                stopped.set()
                server.close()
                thread.join(timeout=1)
            self.assertFalse(errors, errors)
            self.assertEqual(process.returncode, 0, process.stderr)
            self.assertIn(label, process.stdout)
            self.assertIn(path, process.stdout)
            self.assertIn('Editable targets', process.stdout)
            self.assertIn('Read-only references', process.stdout)
            self.assertEqual(state, {'target': 2, 'reference': 2})
            return process.stdout

    def test_saved_both_prompt_uses_each_current_roots_manifest_source(self):
        first = self.run_saved_prompt_in_root('Alpha')
        second = self.run_saved_prompt_in_root('Beta')
        self.assertIn('alpha-additional.cpp', first)
        self.assertNotIn('beta-additional.cpp', first)
        self.assertIn('beta-additional.cpp', second)
        self.assertNotIn('alpha-additional.cpp', second)


class SavedPromptRuntimeInputTests(unittest.TestCase):
    script = Path(__file__).resolve().parents[1] / 'prompt_picker.sh'

    @staticmethod
    def encoded(value):
        return base64.b64encode(value.encode()).decode()

    def run_saved_prompt(self, body, user_input=None, placeholder='{{TASK}}',
                         targets=False, references=False, input_placement='bottom',
                         target_placement=None, source_placement=None):
        with tempfile.TemporaryDirectory(prefix='picker-runtime-input-') as directory:
            root = Path(directory)
            (root / 'FILEPATH.md').write_text('PY | Target | src.py\n', encoding='utf-8')
            (root / 'src.py').write_text('target content', encoding='utf-8')
            shutil.copyfile(self.script, root / 'prompt_picker.sh')
            shutil.copyfile(self.script.with_name('picker_ui.py'), root / 'picker_ui.py')
            shutil.copyfile(self.script.with_name('source_catalog.py'), root / 'source_catalog.py')
            shutil.copyfile(self.script.with_name('prompt_assembly.py'), root / 'prompt_assembly.py')
            config = root / 'config' / 'prompt-picker'
            config.mkdir(parents=True)
            record_fields = [
                'runtime-prompt', self.encoded('Runtime Input'), self.encoded('Task Prompt'),
                'Yes' if targets else 'No', 'FILEPATH.md' if targets else '-',
                'Yes' if references else 'No', 'FILEPATH.md' if references else '-',
                self.encoded(body), 'Yes', self.encoded('Describe the task:'),
                self.encoded(placeholder),
            ]
            if (input_placement is not None or target_placement is not None or
                    source_placement is not None):
                record_fields.append(input_placement or 'bottom')
            if target_placement is not None or source_placement is not None:
                record_fields.extend((target_placement or 'bottom', source_placement or 'bottom'))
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
            chooser_counts = {'targets': 0, 'references': 0}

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
                        if title in ('Select targets type:', 'Select references type:'):
                            role = 'targets' if 'targets' in title else 'references'
                            chooser_counts[role] += 1
                            answer = ('Done' if chooser_counts[role] > 1 else
                                      request_data['items'][0])
                        elif title in ('Select targets file or Done:',
                                       'Select references file or Done:'):
                            answer = request_data['items'][0]
                        elif title == 'Describe the task:':
                            answer = user_input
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
                '\nif [[ -z "$FILE_PATH" ]]; then\n', 1)[0]
            suffix = (
                f'\nFILE_PATH={str(root / "FILEPATH.md")!r}\n'
                f'SOURCE_CATALOG_JSON=$(python3 "$SCRIPT_DIR/source_catalog.py" --root {str(root)!r}) || exit 20\n'
                'catalog_load_items || exit 21\n'
                f'THEORY_GUIDE_INDEX={str(root / "Theory_Guide_Sections.md")!r}\n'
                'FILE_MENU_LIST=$(get_file_menu_list)\n'
                'run_saved_prompt "runtime-prompt"\n')
            script = root / 'run_saved.sh'
            script.write_text(prefix + suffix, encoding='utf-8')
            environment = os.environ.copy()
            environment.update(
                PICKER_TEST_MODE='1', PICKER_WORKER='1', PICKER_ACTIVE_WIN='',
                PICKER_SOCKET=socket_path, PICKER_GENERATION='runtime-input-test',
                XDG_CONFIG_HOME=str(root / 'config'), CLIPBOARD_LOG=str(clipboard_log),
                PATH=str(bindir) + ':' + environment['PATH'])
            try:
                process = subprocess.run(['bash', str(script)], cwd=root, env=environment,
                                         capture_output=True, text=True, timeout=10)
            finally:
                stopped.set()
                server.close()
                thread.join(timeout=1)
            self.assertEqual(process.returncode, 0, process.stderr)
            self.assertFalse(errors, errors)
            return (process.stdout, requests,
                    clipboard_log.read_text(encoding='utf-8') if clipboard_log.exists() else None,
                    database.read_text(encoding='utf-8'), record)

    def test_runtime_text_replaces_all_placeholder_occurrences_after_target_selection(self):
        user_input = 'First line\nSecond line'
        output, requests, clipboard, _database, _record = self.run_saved_prompt(
            'Start {{TASK}} and {{TASK}} end.', user_input, targets=True)

        self.assertIn('Start First line\nSecond line and First line\nSecond line end.', output)
        titles = [item['arguments'][item['arguments'].index('-p') + 1]
                  for item in requests]
        self.assertLess(titles.index('Select targets file or Done:'),
                        titles.index('Describe the task:'))
        self.assertIn('Editable targets', output)
        self.assertIn(output.rstrip('\n'), clipboard)

    def test_missing_placeholder_appends_input_under_its_label(self):
        output, _requests, _clipboard, _database, _record = self.run_saved_prompt(
            'Review this project.', 'Issue summary\nExpected behavior',
            placeholder='{{ABSENT}}', input_placement=None)

        self.assertIn('Review this project.\n\n## Describe the task\n'
                      'Issue summary\nExpected behavior', output)

    def test_missing_placeholder_prepends_input_when_saved_placement_is_top(self):
        output, _requests, _clipboard, _database, _record = self.run_saved_prompt(
            'Review this project.', 'Issue summary', placeholder='{{ABSENT}}',
            input_placement='top')

        self.assertIn('## Describe the task\nIssue summary\n\nReview this project.', output)

    def test_top_fallback_is_ignored_when_placeholder_is_present_more_than_once(self):
        output, _requests, _clipboard, _database, _record = self.run_saved_prompt(
            'Start {{TASK}} and {{TASK}} end.', 'Issue summary', input_placement='top')

        self.assertIn('Start Issue summary and Issue summary end.', output)
        self.assertNotIn('## Describe the task', output)

    def test_runtime_replaces_repeated_target_and_source_tokens_without_fallback_duplicates(self):
        body = ('{{TARGET_REFERENCES}}\n{{SOURCE_REFERENCES}}\n'
                '{{SOURCE_REFERENCES}}\n{{TASK}}')
        output, _requests, _clipboard, _database, _record = self.run_saved_prompt(
            body, 'Runtime notes', targets=True, references=True,
            target_placement='top', source_placement='top')

        self.assertEqual(output.count('Editable targets (process according to the prompt body):'), 1)
        self.assertEqual(output.count('Read-only references (do not modify):'), 2)
        self.assertIn('Runtime notes', output)
        self.assertNotIn('{{TARGET_REFERENCES}}', output)
        self.assertNotIn('{{SOURCE_REFERENCES}}', output)

    def test_runtime_keeps_target_and_source_reference_fallbacks_independent(self):
        output, _requests, _clipboard, _database, _record = self.run_saved_prompt(
            'Prompt body.', 'Runtime notes', targets=True, references=True,
            target_placement='top', source_placement='bottom')

        self.assertLess(output.index('Editable targets'), output.index('Prompt body.'))
        self.assertLess(output.index('Prompt body.'), output.index('## Describe the task'))
        self.assertLess(output.index('## Describe the task'),
                        output.index('Read-only references'))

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


if __name__ == '__main__':
    unittest.main()
