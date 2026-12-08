#!/usr/bin/env python3
"""Persistent GTK front end for the Bash picker's menu requests."""
import base64
import json
import os
import re
import signal
import socket
import subprocess
import sys
import tempfile
import threading
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import prompt_assembly

DEFAULT_INPUT_PROMPT_LABEL = prompt_assembly.DEFAULT_INPUT_PROMPT_LABEL
DEFAULT_INPUT_PLACEHOLDER = prompt_assembly.DEFAULT_INPUT_PLACEHOLDER
PROMPT_TOKEN_SPECS = (
    ('Target', prompt_assembly.TARGET_ITEMS_PLACEHOLDER, 'Insert {{TARGET_ITEMS}} at cursor'),
    ('Ref', prompt_assembly.REFERENCE_ITEMS_PLACEHOLDER, 'Insert {{REFERENCE_ITEMS}} at cursor'),
    ('Input', DEFAULT_INPUT_PLACEHOLDER, 'Insert {{USER_INPUT}} at cursor'),
    ('Δ', prompt_assembly.GIT_DIFF_PLACEHOLDER, 'Insert {{GIT_DIFF}} at cursor'),
    ('Status', prompt_assembly.GIT_STATUS_PLACEHOLDER, 'Insert {{GIT_STATUS}} at cursor'),
)
CONTENT_FORMAT_OPTIONS = prompt_assembly.CONTENT_FORMAT_OPTIONS


def startup_trace(stage):
    if os.environ.get('PICKER_STARTUP_TRACE'):
        print(f'prompt-picker startup {time.time():.6f} {stage}', file=sys.stderr, flush=True)


def resolve_launch_context(environment):
    import project_context
    fallback = environment.get('PICKER_LAUNCH_CWD')
    try:
        return project_context.resolve_window_project_root(
            environment.get('PICKER_ACTIVE_PID'), fallback,
            window_title=environment.get('PICKER_ACTIVE_TITLE'))
    except (OSError, RuntimeError):
        return os.path.realpath(fallback) if fallback and os.path.isdir(fallback) else None


def project_context_title(project_root):
    """Format the resolved project folder for the GTK window title."""
    if not project_root:
        return 'Prompt Picker — Context unavailable'
    label = os.path.basename(os.path.normpath(project_root)) or project_root
    return 'Prompt Picker — ' + label


ITEM_SOURCE_OPTIONS = {
    'tree': 'Entire Project Tree',
    'markdown': 'Markdown Files and Sections',
    'git_changed': 'Git Changed Files',
    'git_branches': 'Git Branches',
}


def connect_per_target_controls(feature, targets, per_target, mapping_row):
    def refresh(*_args):
        per_target.set_sensitive(feature.get_active())
        mapping_row.set_sensitive(feature.get_active() and per_target.get_active())

    def enable_target(*_args):
        if per_target.get_active() and feature.get_active():
            targets.set_active(True)
        refresh()

    def clear_mapping(*_args):
        if not targets.get_active():
            per_target.set_active(False)

    feature.connect('toggled', enable_target)
    per_target.connect('toggled', enable_target)
    targets.connect('toggled', clear_mapping)
    refresh()


def attach_item_source(grid, Gtk, column, label, check, saved_source, row=5):
    control_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
    caption = Gtk.Label(label=label, xalign=0)
    combo = Gtk.ComboBoxText()
    for value, title in ITEM_SOURCE_OPTIONS.items():
        combo.append(value, title)
    combo.set_active_id(saved_source if saved_source in ITEM_SOURCE_OPTIONS else 'tree')
    combo.get_accessible().set_name(label)
    control_row.pack_start(caption, False, False, 0)
    control_row.pack_start(combo, False, False, 0)
    if hasattr(grid, 'attach'):
        grid.attach(control_row, column, row, 1, 1)
    else:
        grid.pack_start(control_row, False, False, 0)
    control_row.set_sensitive(check.get_active())
    check.connect('toggled', lambda button: control_row.set_sensitive(button.get_active()))
    control_row.show_all()
    return combo


def insert_prompt_token(buffer, token):
    """Insert a prompt marker at the TextBuffer insertion cursor."""
    buffer.insert_at_cursor(token)


def prompt_token_value(token, _input_placeholder=None):
    """Return the canonical marker used by a prompt-token toolbar button."""
    return token


def menu_client(arguments):
    request = {'arguments': arguments, 'items': sys.stdin.read().splitlines(),
               'generation': os.environ['PICKER_GENERATION']}
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as client:
        client.connect(os.environ['PICKER_SOCKET'])
        stream = client.makefile('rwb')
        stream.write((json.dumps(request) + '\n').encode())
        stream.flush()
        response = stream.readline()
        if not response:
            return 1
        reply = json.loads(response)
    if reply.get('cancel'):
        return 1
    print(reply['value'])
    return 0


def menu_stream_client():
    """Serve Bash menu calls through one long-lived Python process."""
    import project_candidate_scanner

    buffer = bytearray()

    def read_field():
        while True:
            separator = buffer.find(0)
            if separator >= 0:
                value = bytes(buffer[:separator])
                del buffer[:separator + 1]
                return value.decode('utf-8')
            chunk = os.read(sys.stdin.fileno(), 65536)
            if not chunk:
                return None
            buffer.extend(chunk)

    output = sys.stdout.buffer
    while True:
        generation = read_field()
        if generation is None:
            return 0
        try:
            argument_count = int(read_field())
            arguments = [read_field() for _ in range(argument_count)]
            item_count = int(read_field())
            items = [read_field() for _ in range(item_count)]
            if any(value is None for value in arguments + items):
                return 1
            request = {'arguments': arguments, 'items': items,
                       'generation': generation}
            if arguments[:1] == ['--scan-project'] and len(arguments) == 2:
                scan = project_candidate_scanner.scan_project_candidates(arguments[1])
                status = 0
                value = json.dumps(scan.to_dict(), ensure_ascii=False)
            else:
                with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as client:
                    client.connect(os.environ['PICKER_SOCKET'])
                    stream = client.makefile('rwb')
                    stream.write((json.dumps(request) + '\n').encode())
                    stream.flush()
                    response = stream.readline()
                    if not response:
                        status, value = 1, ''
                    else:
                        reply = json.loads(response)
                        status = 1 if reply.get('cancel') else 0
                        value = '' if status else reply['value']
        except (OSError, ValueError, KeyError, TypeError):
            status, value = 1, ''
        output.write(str(status).encode() + b'\0' + value.encode('utf-8') + b'\0')
        output.flush()


def append_prompt_edit_record_fields(values):
    """Decode a packed set of raw edit records from the Bash worker."""
    if len(values) not in (19, 25, 27, 31, 33, 37, 38, 39, 40, 41, 42, 47, 49, 50, 51, 53):
        return None
    try:
        row, kind, prompt_id, category, name = values[:5]
        record = {
            'row': int(row), 'kind': kind, 'id': prompt_id,
            'category': category,
            'name': clean_legacy_prompt_name(name),
            'targets': values[5], 'target_source': values[6],
            'references': values[7], 'reference_source': values[8],
            'body': values[9], 'overridden': values[10] == 'Yes',
            'default_category': values[11],
            'default_name': clean_legacy_prompt_name(values[12]),
            'default_targets': values[13], 'default_target_source': values[14],
            'default_references': values[15],
            'default_reference_source': values[16],
            'default_body': values[17], 'position': int(values[18]),
            'git_diff': 'No', 'default_git_diff': 'No',
            'git_status': 'No', 'default_git_status': 'No',
            'git_status_placement': 'bottom',
            'default_git_status_placement': 'bottom',
            'item_source': 'tree',
            'git_diff_placement': 'bottom',
            'target_format': 'default', 'reference_format': 'default',
            'input_format': 'default', 'git_diff_format': 'default',
            'git_status_format': 'default',
        }
        if len(values) in (33, 37, 38, 39, 40, 41, 42, 47, 49, 50, 51, 53):
            (record['requires_user_input'], record['input_prompt_label'],
             record['input_placeholder'], record['default_requires_user_input'],
             record['default_input_prompt_label'], record['default_input_placeholder'],
             record['input_placement'], record['default_input_placement'],
             record['target_placement'], record['default_target_placement'],
             record['reference_placement'], record['default_reference_placement'],
             record['git_diff'], record['default_git_diff']) = values[19:33]
            if len(values) >= 37:
                (record['git_status'], record['default_git_status'],
                 record['git_status_placement'],
                 record['default_git_status_placement']) = values[33:37]
            if len(values) >= 38:
                record['item_source'] = values[37] or 'tree'
            if len(values) >= 39:
                record['git_diff_placement'] = values[38] or 'bottom'
        elif len(values) == 27:
            (record['requires_user_input'], record['input_prompt_label'],
             record['input_placeholder'], record['default_requires_user_input'],
             record['default_input_prompt_label'], record['default_input_placeholder'],
             record['input_placement'], record['default_input_placement']) = values[19:27]
            record.update(target_placement='bottom', default_target_placement='bottom',
                          reference_placement='bottom', default_reference_placement='bottom')
        elif len(values) == 31:
            (record['requires_user_input'], record['input_prompt_label'],
             record['input_placeholder'], record['default_requires_user_input'],
             record['default_input_prompt_label'], record['default_input_placeholder'],
             record['input_placement'], record['default_input_placement'],
             record['target_placement'], record['default_target_placement'],
             record['reference_placement'], record['default_reference_placement']) = values[19:31]
        elif len(values) == 25:
            (record['requires_user_input'], record['input_prompt_label'],
             record['input_placeholder'], record['default_requires_user_input'],
             record['default_input_prompt_label'], record['default_input_placeholder']) = values[19:25]
            record.update(input_placement='bottom', default_input_placement='bottom')
            record.update(target_placement='bottom', default_target_placement='bottom',
                          reference_placement='bottom', default_reference_placement='bottom')
        else:
            record.update(
                requires_user_input='No', input_prompt_label='',
                input_placeholder=DEFAULT_INPUT_PLACEHOLDER,
                default_requires_user_input='No',
                default_input_prompt_label='',
                default_input_placeholder=DEFAULT_INPUT_PLACEHOLDER,
                input_placement='bottom', default_input_placement='bottom')
            record.update(target_placement='bottom', default_target_placement='bottom',
                          reference_placement='bottom', default_reference_placement='bottom')
        if (record['requires_user_input'] not in ('Yes', 'No') or
                record['default_requires_user_input'] not in ('Yes', 'No') or
                record['input_placement'] not in ('bottom', 'top') or
                record['default_input_placement'] not in ('bottom', 'top') or
                record['target_placement'] not in ('bottom', 'top') or
                record['default_target_placement'] not in ('bottom', 'top') or
                record['reference_placement'] not in ('bottom', 'top') or
                record['default_reference_placement'] not in ('bottom', 'top') or
                record.get('git_diff', 'No') not in ('Yes', 'No') or
                record.get('default_git_diff', 'No') not in ('Yes', 'No') or
                record.get('git_status', 'No') not in ('Yes', 'No', 'Companion', 'Both') or
                record.get('default_git_status', 'No') not in ('Yes', 'No', 'Companion', 'Both') or
                record.get('git_status_placement', 'bottom') not in ('top', 'bottom') or
                record.get('default_git_status_placement', 'bottom') not in ('top', 'bottom') or
                record.get('git_diff_placement', 'bottom') not in ('top', 'bottom')):
            return None
        if len(values) >= 47:
            (record['target_format'], record['reference_format'], record['input_format'],
             record['git_diff_format'], record['git_status_format']) = values[42:47]
        if any(record[key] not in dict(CONTENT_FORMAT_OPTIONS) for key in
               ('target_format', 'reference_format', 'input_format',
                'git_diff_format', 'git_status_format')):
            return None
        # The shell's packed prompt rows still store this field under the
        # legacy source_placement name; keep a decoded alias for older callers.
        record['reference_item_source'] = (
            (values[39] if len(values) > 39 else '') or record['item_source'])
        record['target_label'] = values[40] if len(values) > 40 else ''
        record['reference_label'] = values[41] if len(values) > 41 else ''
        record['input_mode'] = values[47] if len(values) > 47 else 'manual'
        record['input_item_source'] = values[48] if len(values) > 48 else 'tree'
        record['per_target_user_input'] = values[49] if len(values) > 49 else 'No'
        record['mapping_operator'] = values[50] if len(values) > 50 and values[50] in prompt_assembly.MAPPING_OPERATORS else 'arrow'
        record['reference_per_target'] = values[51] if len(values) > 51 else 'No'
        record['reference_mapping_operator'] = values[52] if len(values) > 52 and values[52] in prompt_assembly.MAPPING_OPERATORS else 'arrow'
        if (record['input_mode'] not in ('manual', 'source', 'source_manual') or
                record['input_item_source'] not in ITEM_SOURCE_OPTIONS or
                record['per_target_user_input'] not in ('Yes', 'No', 'Multi') or
                record['reference_per_target'] not in ('Yes', 'No', 'Multi')):
            return None
        if record['reference_item_source'] not in ITEM_SOURCE_OPTIONS:
            return None
        record['source_placement'] = record['reference_placement']
        record['default_source_placement'] = record['default_reference_placement']
        return record
    except (ValueError, IndexError):
        return None


def decode_prompt_edit_records(records_text):
    """Decode packed edit rows, retaining support for the original row format."""
    version = records_text[:records_text.find(':') + 1]
    if version not in ('v1:', 'v2:', 'v3:', 'v4:', 'v5:', 'v6:', 'v7:', 'v8:', 'v9:', 'v10:', 'v11:', 'v12:', 'v13:', 'v14:', 'v15:'):
        return [record for record in
                (decode_prompt_edit_record(line) for line in records_text.splitlines())
                if record]
    try:
        fields = base64.b64decode(records_text[len(version):].encode('ascii'), validate=True).decode(
            'utf-8').split('\0')
    except (ValueError, UnicodeDecodeError):
        return []
    if fields and fields[-1] == '':
        fields.pop()
    width = {'v1:': 19, 'v2:': 25, 'v3:': 27, 'v4:': 31,
             'v5:': 33, 'v6:': 37, 'v7:': 38, 'v8:': 39, 'v9:': 40,
             'v10:': 42, 'v11:': 47, 'v12:': 49, 'v13:': 50, 'v14:': 51, 'v15:': 53}[version]
    if not fields or len(fields) % width:
        return []
    records = []
    for offset in range(0, len(fields), width):
        record = append_prompt_edit_record_fields(fields[offset:offset + width])
        if record:
            records.append(record)
    return records


class History:
    """Menu stages and committed choices; later stages depend on earlier choices."""
    def __init__(self):
        self.steps = []

    def prepare(self, index, request):
        signature = (request['arguments'], request['items'])
        if index < len(self.steps) and self.steps[index]['signature'] != signature:
            del self.steps[index:]
        if index == len(self.steps):
            self.steps.append({'signature': signature, 'request': request, 'value': None})
        else:
            self.steps[index]['request'] = request
        return self.steps[index]

    def choose(self, index, request, value):
        step = self.prepare(index, request)
        if step['value'] != value:
            del self.steps[index + 1:]
            step['value'] = value


def menu_reply_value(request, value):
    """Turn stored multi-row indices back into the shell menu's line format."""
    if isinstance(value, list):
        if choice_ids(request):
            return '\n'.join(value)
        return '\n'.join(request['items'][row] for row in value)
    return value


def is_prompt_body_request(arguments):
    """Recognize the multiline request used to collect a saved prompt body."""
    if '-multiline' not in arguments:
        return False
    prompt_index = arguments.index('-p') + 1 if '-p' in arguments else len(arguments)
    return prompt_index < len(arguments) and arguments[prompt_index] == 'Prompt Body:'


def prompt_body_context(arguments):
    """Decode optional target/reference/input settings attached to a body request."""
    if '-prompt-body-context' not in arguments:
        return None
    index = arguments.index('-prompt-body-context') + 1
    values = arguments[index:index + 10]
    if len(values) < 7:
        return None
    targets, target_source, references, reference_source, requires_input, label, token = values[:7]
    placement = values[7] if len(values) > 7 and values[7] in ('bottom', 'top') else 'top'
    target_placement = values[8] if len(values) > 8 and values[8] in ('bottom', 'top') else 'top'
    reference_placement = values[9] if len(values) > 9 and values[9] in ('bottom', 'top') else 'top'
    if (targets not in ('Yes', 'No') or references not in ('Yes', 'No') or
            requires_input not in ('Yes', 'No')):
        return None
    return {
        'targets': targets, 'target_source': target_source,
        'references': references, 'reference_source': reference_source,
        'requires_user_input': requires_input,
        'input_prompt_label': label, 'input_placeholder': token,
        'input_placement': placement, 'target_placement': target_placement,
        'reference_placement': reference_placement,
        'source_placement': reference_placement,
    }


def update_fallback_selector(body, token, active, selector, status_label):
    """Synchronize one fallback control with the token in the current body."""
    explicitly_placed = bool(active and token and token in body)
    selector.set_sensitive(bool(active and not explicitly_placed))
    status_label.set_text(
        'Explicitly placed in body' if explicitly_placed else
        ('Fallback applies when token is omitted' if active else 'Inactive'))
    status_label.set_sensitive(bool(active))
    return explicitly_placed


def git_status_setting_parts(value):
    """Decode the saved Git Status mode into independent and companion flags."""
    if value == 'Both':
        return True, True
    if value == 'Companion':
        return False, True
    return value == 'Yes', False


def git_status_setting(standalone, companion):
    """Encode independent Git Status and Git Diff companion selections."""
    if standalone and companion:
        return 'Both'
    if companion:
        return 'Companion'
    return 'Yes' if standalone else 'No'


def is_runtime_input_request(arguments):
    """Recognize the multiline request used to collect prompt-specific text."""
    return '-multiline' in arguments and '-runtime-input' in arguments


def choice_ids(request):
    """Read a validated stable identity for each menu row, when supplied."""
    arguments = request.get('arguments', [])
    if '-choice-ids' not in arguments:
        return None
    index = arguments.index('-choice-ids') + 1
    if index >= len(arguments):
        return None
    try:
        identities = json.loads(base64.b64decode(arguments[index]).decode('utf-8'))
    except (ValueError, UnicodeDecodeError):
        return None
    items = request.get('items', [])
    if (not isinstance(identities, list) or len(identities) != len(items)
            or any(not isinstance(identity, str) or not identity for identity in identities)
            or len(set(identities)) != len(identities)):
        return None
    return identities


def matches_filter(item, text, fuzzy=False):
    item, text = item.casefold(), text.casefold()
    if not fuzzy:
        return text in item
    for word in text.split():
        remaining = iter(item)
        if not all(any(char == candidate for candidate in remaining) for char in word):
            return False
    return True


def wrapped_index(index, count, direction):
    """Return the next visible-row index, wrapping within ``count`` rows."""
    if count <= 0:
        return None
    if count == 1:
        return 0
    return (index + direction) % count


class MultiSelection:
    """A stable selection of original menu rows, independent of filtering."""
    def __init__(self, items, selected=None, minimum=1, maximum=None, item_ids=None):
        self.items = list(items)
        self.stable_ids = item_ids is not None
        self.item_ids = list(item_ids) if item_ids is not None else list(range(len(self.items)))
        if len(self.item_ids) != len(self.items) or len(set(self.item_ids)) != len(self.item_ids):
            self.stable_ids = False
            self.item_ids = list(range(len(self.items)))
        selected = [identity for identity in (selected or []) if identity in self.item_ids]
        self.selected = set(selected)
        self.last_selected = selected[-1] if selected else None
        self.minimum = minimum
        self.maximum = maximum

    def toggle(self, index):
        if 0 <= index < len(self.item_ids):
            self.toggle_identity(self.item_ids[index])

    def toggle_identity(self, identity):
        if identity not in self.item_ids:
            return
        if identity in self.selected:
            self.selected.remove(identity)
            if identity == self.last_selected:
                self.last_selected = next(
                    (candidate for candidate in reversed(self.item_ids)
                     if candidate in self.selected), None)
        else:
            self.selected.add(identity)
            self.last_selected = identity

    def visible(self, text='', fuzzy=False):
        return [(index, item) for index, item in enumerate(self.items)
                if matches_filter(item, text, fuzzy)]

    def values(self):
        if not self.stable_ids:
            return [item for index, item in enumerate(self.items) if index in self.selected]
        return [identity for identity in self.item_ids if identity in self.selected]

    def panel_items(self):
        return [self.items[index] for index, identity in enumerate(self.item_ids)
                if identity in self.selected]

    def panel_empty_message(self):
        return 'No entities selected' if not self.selected else ''

    def display(self, index):
        marker = '✓  ' if self.item_ids[index] in self.selected else '□  '
        return marker + self.items[index]

    def identity(self, index):
        return self.item_ids[index] if 0 <= index < len(self.item_ids) else None

    def validation_error(self):
        count = len(self.selected)
        if count < self.minimum:
            return f"Select at least {self.minimum} entit{'y' if self.minimum == 1 else 'ies'}."
        if self.maximum is not None and count > self.maximum:
            return f"Select no more than {self.maximum} entit{'y' if self.maximum == 1 else 'ies'}."
        return None


def multi_key_action(key, list_focused, done_focused):
    """Return the multi-select action for a key and its current focus target."""
    if list_focused and key in ('Ctrl+Return', 'Ctrl+KP_Enter'):
        return 'confirm'
    if done_focused and key in ('Return', 'KP_Enter', 'space'):
        return 'confirm'
    if list_focused and key in ('Return', 'KP_Enter'):
        return 'toggle'
    return None


def multi_right_moves_to_done(highlighted_item, last_selected):
    """Whether Right is on the row for the most recently selected file."""
    return highlighted_item is not None and highlighted_item == last_selected


def preferred_multi_index(selected):
    """Choose a selected row as the initial highlight when restoring a group."""
    return selected[-1] if selected else None


def menu_row_value(items, row_index, by_index=False, multi=False):
    """Resolve a highlighted row safely when a menu's item list has changed."""
    if row_index < 0 or row_index >= len(items):
        return None
    if multi:
        return row_index
    return str(row_index) if by_index else items[row_index]


def restore_action_row(previous_rows, identity, new_rows, renamed=None):
    """Restore an action row by identity, then its nearest surviving neighbor."""
    if renamed in new_rows:
        return new_rows[renamed]
    if identity in new_rows:
        return new_rows[identity]
    if identity not in previous_rows:
        return None
    old_index = previous_rows.index(identity)
    for distance in range(1, len(previous_rows)):
        for index in (old_index + distance, old_index - distance):
            if 0 <= index < len(previous_rows) and previous_rows[index] in new_rows:
                return new_rows[previous_rows[index]]
    return None


def decode_prompt_edit_record(record):
    """Decode one shell-provided prompt descriptor for the Edit dialog."""
    fields = record.split('\t')
    if len(fields) not in (18, 19, 25, 27, 31, 33, 37, 38, 39, 40, 47):
        return None

    def decoded(value):
        return base64.b64decode(value.encode('ascii')).decode('utf-8')

    try:
        name = clean_legacy_prompt_name(decoded(fields[4]))
        decoded_record = {
            'row': int(fields[0]), 'kind': fields[1], 'id': fields[2],
            'category': decoded(fields[3]), 'name': name,
            'targets': fields[5], 'target_source': fields[6],
            'references': fields[7], 'reference_source': fields[8],
            'body': '' if fields[9] == '-' else decoded(fields[9]),
            'overridden': fields[10] == 'Yes',
            'default_category': decoded(fields[11]),
            'default_name': clean_legacy_prompt_name(decoded(fields[12])),
            'default_targets': fields[13], 'default_target_source': fields[14],
            'default_references': fields[15], 'default_reference_source': fields[16],
            'default_body': decoded(fields[17]),
            'position': int(fields[18]) if len(fields) >= 19 else 1,
            'git_diff': 'No', 'default_git_diff': 'No',
            'git_status': 'No', 'default_git_status': 'No',
            'git_status_placement': 'bottom',
            'default_git_status_placement': 'bottom',
            'item_source': 'tree',
            'git_diff_placement': 'bottom',
        }
        if len(fields) in (33, 37, 38, 39, 40, 47):
            (decoded_record['requires_user_input'], decoded_record['input_prompt_label'],
             decoded_record['input_placeholder'], decoded_record['default_requires_user_input'],
             decoded_record['default_input_prompt_label'],
             decoded_record['default_input_placeholder'], decoded_record['input_placement'],
             decoded_record['default_input_placement'], decoded_record['target_placement'],
             decoded_record['default_target_placement'], decoded_record['reference_placement'],
             decoded_record['default_reference_placement'], decoded_record['git_diff'],
             decoded_record['default_git_diff']) = fields[19:33]
            if len(fields) >= 37:
                (decoded_record['git_status'], decoded_record['default_git_status'],
                 decoded_record['git_status_placement'],
                 decoded_record['default_git_status_placement']) = fields[33:37]
            if len(fields) >= 38:
                decoded_record['item_source'] = fields[37] or 'tree'
            if len(fields) >= 39:
                decoded_record['git_diff_placement'] = fields[38] or 'bottom'
        elif len(fields) == 31:
            (decoded_record['requires_user_input'], decoded_record['input_prompt_label'],
             decoded_record['input_placeholder'], decoded_record['default_requires_user_input'],
             decoded_record['default_input_prompt_label'],
             decoded_record['default_input_placeholder'], decoded_record['input_placement'],
             decoded_record['default_input_placement'], decoded_record['target_placement'],
             decoded_record['default_target_placement'], decoded_record['reference_placement'],
             decoded_record['default_reference_placement']) = fields[19:31]
        elif len(fields) == 27:
            (decoded_record['requires_user_input'], decoded_record['input_prompt_label'],
             decoded_record['input_placeholder'], decoded_record['default_requires_user_input'],
             decoded_record['default_input_prompt_label'],
             decoded_record['default_input_placeholder'], decoded_record['input_placement'],
             decoded_record['default_input_placement']) = fields[19:27]
            decoded_record.update(target_placement='bottom', default_target_placement='bottom',
                                  reference_placement='bottom', default_reference_placement='bottom')
        elif len(fields) == 25:
            (decoded_record['requires_user_input'], decoded_record['input_prompt_label'],
             decoded_record['input_placeholder'], decoded_record['default_requires_user_input'],
             decoded_record['default_input_prompt_label'],
             decoded_record['default_input_placeholder']) = fields[19:25]
            decoded_record.update(input_placement='bottom', default_input_placement='bottom')
            decoded_record.update(target_placement='bottom', default_target_placement='bottom',
                                  reference_placement='bottom', default_reference_placement='bottom')
        else:
            decoded_record.update(
                requires_user_input='No', input_prompt_label='',
                input_placeholder=DEFAULT_INPUT_PLACEHOLDER,
                default_requires_user_input='No',
                default_input_prompt_label='',
                default_input_placeholder=DEFAULT_INPUT_PLACEHOLDER,
                input_placement='bottom', default_input_placement='bottom')
            decoded_record.update(target_placement='bottom', default_target_placement='bottom',
                                  reference_placement='bottom', default_reference_placement='bottom')
        if (decoded_record['requires_user_input'] not in ('Yes', 'No') or
                decoded_record['default_requires_user_input'] not in ('Yes', 'No') or
                decoded_record['input_placement'] not in ('bottom', 'top') or
                decoded_record['default_input_placement'] not in ('bottom', 'top') or
                decoded_record['target_placement'] not in ('bottom', 'top') or
                decoded_record['default_target_placement'] not in ('bottom', 'top') or
                decoded_record['reference_placement'] not in ('bottom', 'top') or
                decoded_record['default_reference_placement'] not in ('bottom', 'top') or
                decoded_record['git_diff'] not in ('Yes', 'No') or
                decoded_record['default_git_diff'] not in ('Yes', 'No') or
                decoded_record['git_status'] not in ('Yes', 'No', 'Companion', 'Both') or
                decoded_record['default_git_status'] not in ('Yes', 'No', 'Companion', 'Both') or
                decoded_record['git_status_placement'] not in ('top', 'bottom') or
                decoded_record['default_git_status_placement'] not in ('top', 'bottom') or
                decoded_record['git_diff_placement'] not in ('top', 'bottom')):
            return None
        if decoded_record['item_source'] not in ITEM_SOURCE_OPTIONS:
            return None
        decoded_record['reference_item_source'] = (
            (fields[39] if len(fields) > 39 else '') or decoded_record['item_source'])
        if len(fields) == 47:
            (decoded_record['target_format'], decoded_record['reference_format'],
             decoded_record['input_format'], decoded_record['git_diff_format'],
             decoded_record['git_status_format']) = fields[42:47]
        else:
            decoded_record.update(target_format='default', reference_format='default',
                                  input_format='default', git_diff_format='default',
                                  git_status_format='default')
        if decoded_record['reference_item_source'] not in ITEM_SOURCE_OPTIONS:
            return None
        decoded_record['source_placement'] = decoded_record['reference_placement']
        decoded_record['default_source_placement'] = decoded_record['default_reference_placement']
        return decoded_record
    except (ValueError, UnicodeDecodeError):
        return None


def clean_legacy_prompt_name(name):
    """Remove only the old list-number prefix from a prompt name."""
    return re.sub(r'^[0-9]+\.\s*', '', name, count=1)


def attach_prompt_order_controls(grid, Gtk, position, row=2, initial_mode='Position'):
    """Add the order selector to the prompt editor and return its controls."""
    order_combo = Gtk.ComboBoxText()
    for option in ('First', 'Last', 'Position'):
        order_combo.append_text(option)
    order_combo.set_active(('First', 'Last', 'Position').index(initial_mode))
    order_position = Gtk.SpinButton.new_with_range(1, 10000, 1)
    order_position.set_value(max(1, position))
    order_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
    order_row.pack_start(order_combo, False, False, 0)
    order_row.pack_start(order_position, False, False, 0)
    grid.attach(Gtk.Label(label='Order in Category:', xalign=0), 0, row, 1, 1)
    grid.attach(order_row, 1, row, 1, 1)
    order_row.show_all()
    order_combo.connect(
        'changed',
        lambda combo: order_position.set_sensitive(combo.get_active_text() == 'Position'))
    return order_combo, order_position


def decode_category_edit_record(record):
    """Decode one prompt-category descriptor for category actions."""
    fields = record.split('\t')
    if len(fields) != 4:
        return None
    try:
        category = base64.b64decode(fields[1].encode('ascii'), validate=True).decode('utf-8')
        position, prompt_count = (int(value) for value in fields[2:])
        if not category or position < 1 or prompt_count < 0:
            return None
        return {'row': int(fields[0]), 'category': category,
                'position': position, 'prompt_count': prompt_count}
    except (ValueError, UnicodeDecodeError):
        return None

def decode_category_edit_records(records_text):
    """Decode packed category descriptors from one menu request."""
    if not records_text.startswith('v1:'):
        return [record for record in
                (decode_category_edit_record(line) for line in records_text.splitlines())
                if record]
    try:
        fields = base64.b64decode(records_text[3:].encode('ascii'), validate=True).decode(
            'utf-8').split('\0')
    except (ValueError, UnicodeDecodeError):
        return []
    if fields and fields[-1] == '':
        fields.pop()
    if not fields or len(fields) % 4:
        return []
    records = []
    for offset in range(0, len(fields), 4):
        try:
            row, category, position, prompt_count = fields[offset:offset + 4]
            decoded = {'row': int(row), 'category': category,
                       'position': int(position), 'prompt_count': int(prompt_count)}
            if category and decoded['position'] > 0 and decoded['prompt_count'] >= 0:
                records.append(decoded)
        except ValueError:
            continue
    return records

def clean_legacy_category_name(category):
    """Remove a legacy numeric display prefix before editing a category name."""
    if category.startswith('Custom — '):
        return 'Custom — ' + clean_legacy_prompt_name(category[len('Custom — '):])
    return clean_legacy_prompt_name(category)


def category_display_label(position, category):
    """Display order separately from the editable category name."""
    return f'{position}. {clean_legacy_category_name(category)}'


def decode_group_metadata(encoded):
    """Decode the validated group snapshot attached to a menu request."""
    groups, members = {}, {}
    if not encoded:
        return groups, members
    try:
        text = base64.b64decode(encoded, validate=True).decode('utf-8')
        for line in text.splitlines():
            fields = line.split('\t')
            if len(fields) == 4 and fields[0] == '#GROUP':
                groups[fields[1]] = (base64.b64decode(fields[2], validate=True).decode('utf-8'),
                                     base64.b64decode(fields[3], validate=True).decode('utf-8'))
            elif len(fields) == 3 and fields[0] == '#MEMBER':
                members[fields[1]] = fields[2]
            else:
                return {}, {}
    except (ValueError, UnicodeError):
        return {}, {}
    return groups, members


def groups_for_category(groups, category):
    return [(identity, name) for identity, (owner, name) in groups.items() if owner == category]


def group_delete_confirmation(name, count):
    return f'Delete group “{name}” and its {count} prompt(s) permanently?'


def grouped_prompt_rows(items, records, groups, members, category, query, fuzzy):
    """Return prompt indices and group headings in catalog group order."""
    category_groups = groups_for_category(groups, category)
    if not category_groups:
        return [(None, index) for index, item in enumerate(items)
                if matches_filter(item, query, fuzzy)]
    rows = []
    buckets = {identity: [] for identity, _name in category_groups}
    ungrouped = []
    for index, item in enumerate(items):
        record = records.get(index)
        if not record:
            continue
        identity = members.get(record['id'])
        matches = matches_filter(item, query, fuzzy)
        if identity in buckets:
            if matches or (query and matches_filter(groups[identity][1], query, fuzzy)):
                buckets[identity].append(index)
        elif matches:
            ungrouped.append(index)
    rows.extend((None, index) for index in ungrouped)
    for identity, name in category_groups:
        if not query or buckets[identity] or matches_filter(name, query, fuzzy):
            rows.append((identity, None))
            rows.extend((None, index) for index in buckets[identity])
    return rows


def numbered_prompt_rows(rows, records):
    """Assign display positions while retaining original prompt indices."""
    position = 0
    result = []
    for group_id, index in rows:
        if group_id is None and index in records:
            position += 1
            result.append((group_id, index, position))
        else:
            result.append((group_id, index, None))
    return result


def group_header_row(identity, name):
    return [f'▾ {name}', -1, '[Edit Group]', '[Delete Group]', 'group',
            identity, '', '', '[Add Prompt]']


def prompt_group_display(display, record, groups, members, category):
    group = groups.get(members.get(record['id']))
    return '    ' + display if group and group[0] == category else display


def category_delete_confirmation(record):
    """Describe the prompts permanently removed with a category."""
    count = record['prompt_count']
    category = clean_legacy_category_name(record['category'])
    if not count:
        return f'Delete empty category “{category}”?'
    plural = 's' if count != 1 else ''
    return (f'Delete category “{category}”? It contains {count} prompt{plural}, '
            'which will be permanently deleted.')

def category_action_payload(action, record, name=None, mode=None, position=None):
    """Build a category action using the captured category name, never its row."""
    category64 = base64.b64encode(record['category'].encode()).decode('ascii')
    if action == 'Delete':
        return '\x1cCATEGORY_DELETE\x1c' + category64
    if action == 'Edit' and name is not None and mode in ('First', 'Last', 'Position'):
        name64 = base64.b64encode(name.encode()).decode('ascii')
        return '\x1cCATEGORY_EDIT\x1c' + '\t'.join(
            (category64, name64, mode, str(position)))
    return None


def category_add_action_payload(name, mode, position):
    """Build a request to create a named category at its selected position."""
    if not name or mode not in ('First', 'Last', 'Position'):
        return None
    name64 = base64.b64encode(name.encode()).decode('ascii')
    return '\x1cCATEGORY_ADD\x1c' + '\t'.join((name64, mode, str(position)))


def prompt_creation_action_payload(fields):
    """Encode the existing prompt editor values for a new custom prompt."""
    (category, name, targets, target_source, references, reference_source, body,
     mode, position, requires_input, input_label, input_placeholder, input_placement,
     target_placement, reference_placement) = fields[:15]
    git_diff = fields[15] if len(fields) > 15 else 'No'
    git_status = fields[16] if len(fields) > 16 else 'No'
    git_status_placement = fields[17] if len(fields) > 17 else 'bottom'
    item_source = fields[18] if len(fields) > 18 else 'tree'
    git_diff_placement = fields[19] if len(fields) > 19 else 'bottom'
    encoded = (base64.b64encode(category.encode()).decode('ascii'),
               base64.b64encode(name.encode()).decode('ascii'), targets, target_source,
               references, reference_source,
               base64.b64encode(body.encode()).decode('ascii') or '-', mode, str(position),
               requires_input,
               base64.b64encode(input_label.encode()).decode('ascii') or '-',
               base64.b64encode(input_placeholder.encode()).decode('ascii'),
               input_placement, target_placement, reference_placement, git_diff,
               git_status, git_status_placement, item_source, git_diff_placement)
    if len(fields) > 20:
        encoded += (fields[20],)
    if len(fields) > 22:
        encoded += tuple(base64.b64encode(value.encode()).decode('ascii') or '-'
                         for value in fields[21:23])
    if len(fields) > 27:
        encoded += tuple(fields[23:28])
    if len(fields) > 29:
        encoded += tuple(fields[28:30])
    return '\x1cCREATE_PROMPT\x1c' + '\t'.join(encoded)


def prompt_edit_action_payload(fields):
    """Encode edit values, including optional labels, for the Bash worker."""
    encoded = list(fields)
    encoded[24:26] = [base64.b64encode(value.encode()).decode('ascii') or '-'
                      for value in encoded[24:26]]
    return '\x1cEDIT\x1c' + '\t'.join(encoded)


def confirmation_request(arguments):
    """Return the GTK confirmation title and message for a worker request."""
    if '-confirm-message' not in arguments:
        return None
    index = arguments.index('-confirm-message') + 1
    if index >= len(arguments) or not arguments[index]:
        return None
    title_index = arguments.index('-p') + 1 if '-p' in arguments else -1
    title = arguments[title_index] if 0 <= title_index < len(arguments) else 'Confirm'
    return title, arguments[index]


def error_message_request(arguments):
    """Return a worker error title and message for a native GTK dialog."""
    if '-error-message' not in arguments:
        return None
    index = arguments.index('-error-message') + 1
    if index >= len(arguments) or not arguments[index]:
        return None
    title_index = arguments.index('-p') + 1 if '-p' in arguments else -1
    title = arguments[title_index] if 0 <= title_index < len(arguments) else 'Error'
    return title, arguments[index]


def mapping_recovery_response(response, choose_response, retry_response):
    if response == choose_response:
        return 'Choose items for each Target'
    if response == retry_response:
        return 'Change automatic selections'
    return 'Cancel'


def attach_category_order_controls(grid, Gtk, position, count, adding=False):
    """Add a bounded order selector to the category editor."""
    order_combo = Gtk.ComboBoxText()
    for option in ('First', 'Last', 'Position'):
        order_combo.append_text(option)
    order_combo.set_active(1 if adding else 2)
    order_count = count + (1 if adding else 0)
    order_position = Gtk.SpinButton.new_with_range(1, max(1, order_count), 1)
    order_position.set_value(min(max(1, position), max(1, order_count)))
    order_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
    order_row.pack_start(order_combo, False, False, 0)
    order_row.pack_start(order_position, False, False, 0)
    grid.attach(Gtk.Label(label='Order in Categories:', xalign=0), 0, 1, 1, 1)
    grid.attach(order_row, 1, 1, 1, 1)
    order_row.show_all()
    order_combo.connect(
        'changed',
        lambda combo: order_position.set_sensitive(combo.get_active_text() == 'Position'))
    return order_combo, order_position


def prompt_display_label(position, record):
    """Show prompt order and the saved name."""
    return f'{position}. {clean_legacy_prompt_name(record["name"])}'


def prompt_delete_confirmation(record):
    """Return the named confirmation text for a prompt row."""
    return (f'Delete prompt “{record["name"]}” permanently?', 'Delete')

def delete_prompt_action_payload(record, response, affirmative_response):
    """Create a stable-ID delete action only after explicit confirmation."""
    if response != affirmative_response:
        return None
    if record.get('kind') != 'custom' or not record.get('id'):
        return None
    return '\x1cDELETE\x1c' + record['kind'] + '\t' + record['id']


def sync_confirmation_accepted(response, affirmative_response):
    """Return whether the export dialog received its explicit Sync response."""
    return response == affirmative_response


def catalog_files_are_identical(script, environment=None):
    """Compare the live catalog and repository seed byte-for-byte."""
    environment = os.environ if environment is None else environment
    config_home = environment.get('XDG_CONFIG_HOME') or os.path.join(
        environment.get('HOME', os.path.expanduser('~')), '.config')
    live_catalog = os.path.join(config_home, 'prompt-picker', 'custom-prompts.tsv')
    if os.path.exists(os.path.join(config_home, 'prompt-picker', 'category-order.tsv')):
        return False
    repository_seed = os.path.join(os.path.dirname(os.path.abspath(script)),
                                   'default-prompts.tsv')
    try:
        with open(live_catalog, 'rb') as live_file, open(repository_seed, 'rb') as seed_file:
            live = live_file.read()
            if live != seed_file.read():
                return False
            if b'#GROUP' in live or b'#MEMBER' in live:
                import prompt_groups
                prompt_groups.Catalog(live.decode('utf-8'))
            return True
    except (OSError, UnicodeError, ValueError):
        return False


def run_sync_to_repo_action(script, confirm_sync, export_catalog, notify,
                            environment=None):
    """Skip redundant syncs, otherwise confirm, export, and report the result."""
    if catalog_files_are_identical(script, environment):
        notify('Already in sync with default-prompts.tsv')
        return 'already_in_sync'
    if not confirm_sync():
        return 'cancelled'
    succeeded, message = export_catalog()
    notify(message)
    return 'synced' if succeeded else 'failed'


def run_window(script):
    startup_trace('python imports complete')
    context = {}
    context_ready = threading.Event()

    def resolve_context():
        try:
            context['root'] = resolve_launch_context(os.environ)
        finally:
            context_ready.set()
            startup_trace('context resolved')

    threading.Thread(target=resolve_context, daemon=True).start()
    import gi
    gi.require_version('Gtk', '3.0')
    gi.require_version('Gdk', '3.0')
    from gi.repository import Gdk, GLib, Gtk
    startup_trace('gtk imports complete')

    class PickerWindow(Gtk.Window):
        def __init__(self):
            self.created_at = time.perf_counter_ns()
            startup_trace('window creation started')
            project_root = os.environ.get('PICKER_PROJECT_ROOT', '')
            super().__init__(title=project_context_title(project_root))
            self.script = script
            self.set_default_size(760, 500)
            self.set_position(Gtk.WindowPosition.CENTER)
            self.set_type_hint(Gdk.WindowTypeHint.NORMAL)
            self.connect('delete-event', self.close_window)
            self.connect('key-press-event', self.key_pressed)
            self.history = History()
            self.current = -1
            self.target = 0
            self.generation = 0
            self.pending = None
            self.worker_current = -1
            self.worker_request = None
            self.repeat_rewind = 0
            self.action_restore = None
            self.action_identity = None
            self.queued_prompt_action = None
            self.prompt_action_rows = set()
            self.prompt_action_press = None
            self.category_action_records_by_row = {}
            self.category_action_records = {}
            self.multi_done_revealed = False
            self.process = None
            self.closing = False
            self.tempdir = tempfile.TemporaryDirectory(prefix='prompt-picker-')
            self.socket_path = os.path.join(self.tempdir.name, 'menu.sock')
            self.server = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            self.server.bind(self.socket_path)
            self.server.listen(4)
            self.server.settimeout(0.2)
            self.requests = 0

            box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
            box.set_border_width(12)
            self.add(box)
            self.label = Gtk.Label(xalign=0)
            box.pack_start(self.label, False, False, 0)
            self.selection_label = Gtk.Label(xalign=0)
            self.selection_label.set_line_wrap(True)
            box.pack_start(self.selection_label, False, False, 0)
            self.entry = Gtk.Entry()
            self.entry.set_placeholder_text('Type to filter; Ctrl+B / Ctrl+F move the text cursor')
            self.entry.connect('key-press-event', self.key_pressed)
            self.entry.connect('changed', self.filter_changed)
            box.pack_start(self.entry, False, False, 0)
            # Gtk's default GROW_ONLY sizing keeps the width of the longest
            # row from an earlier menu.  A large project inventory can then
            # push prompt actions beyond the visible viewport after a root
            # switch, so size the prompt column from the current model.
            self.model = Gtk.ListStore(str, int, str, str, str, str, str, str, str)
            self.view = Gtk.TreeView(model=self.model)
            self.view.set_headers_visible(False)
            self.prompt_column = Gtk.TreeViewColumn('', Gtk.CellRendererText(), text=0)
            self.prompt_column.set_sizing(Gtk.TreeViewColumnSizing.AUTOSIZE)
            self.prompt_column.set_expand(True)
            self.view.append_column(self.prompt_column)
            add_prompt_renderer = Gtk.CellRendererText()
            add_prompt_renderer.set_property('foreground', '#2e7d32')
            add_prompt_renderer.set_padding(5, 2)
            self.add_prompt_column = Gtk.TreeViewColumn('', add_prompt_renderer, text=7)
            self.add_prompt_column.set_sizing(Gtk.TreeViewColumnSizing.FIXED)
            self.add_prompt_column.set_fixed_width(112)
            self.view.append_column(self.add_prompt_column)
            group_renderer = Gtk.CellRendererText()
            group_renderer.set_property('foreground', '#75507b')
            group_renderer.set_padding(5, 2)
            self.group_column = Gtk.TreeViewColumn('', group_renderer, text=8)
            self.group_column.set_sizing(Gtk.TreeViewColumnSizing.FIXED)
            self.group_column.set_fixed_width(112)
            self.view.append_column(self.group_column)
            self.view.move_column_after(self.group_column, self.prompt_column)
            edit_renderer = Gtk.CellRendererText()
            edit_renderer.set_property('foreground', '#3465a4')
            edit_renderer.set_padding(5, 2)
            self.edit_column = Gtk.TreeViewColumn('', edit_renderer, text=2)
            self.edit_column.set_sizing(Gtk.TreeViewColumnSizing.FIXED)
            self.edit_column.set_fixed_width(102)
            self.view.append_column(self.edit_column)
            delete_renderer = Gtk.CellRendererText()
            delete_renderer.set_property('foreground', '#a40000')
            delete_renderer.set_padding(5, 2)
            self.delete_column = Gtk.TreeViewColumn('', delete_renderer, text=3)
            self.delete_column.set_sizing(Gtk.TreeViewColumnSizing.FIXED)
            self.delete_column.set_fixed_width(112)
            self.view.append_column(self.delete_column)
            self.view.connect('key-press-event', self.key_pressed)
            self.view.connect('button-press-event', self.prompt_action_button_press)
            self.view.connect('button-release-event', self.prompt_action_button_release)
            self.view.connect('row-activated', self.row_activated)
            scroller = Gtk.ScrolledWindow()
            scroller.add(self.view)
            self.selection_panel = Gtk.Frame(label='Selected entities')
            self.selection_panel.set_size_request(200, -1)
            self.selection_list = Gtk.ListBox()
            self.selection_list.set_selection_mode(Gtk.SelectionMode.NONE)
            self.selection_list.set_can_focus(False)
            selection_scroller = Gtk.ScrolledWindow()
            selection_scroller.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
            selection_scroller.add(self.selection_list)
            self.selection_empty = Gtk.Label(label='No entities selected', xalign=0)
            self.selection_empty.set_line_wrap(True)
            selection_content = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
            self.done_action = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
            self.done_action.set_halign(Gtk.Align.END)
            selection_content.pack_start(self.done_action, False, False, 0)
            selection_content.pack_start(self.selection_empty, False, False, 6)
            selection_content.pack_start(selection_scroller, True, True, 0)
            self.selection_panel.add(selection_content)
            self.selection_empty.hide()
            self.main_pane = Gtk.Paned(orientation=Gtk.Orientation.HORIZONTAL)
            self.main_pane.pack1(scroller, True, True)
            self.main_pane.pack2(self.selection_panel, False, False)
            self.main_pane.set_position(560)
            box.pack_start(self.main_pane, True, True, 0)
            action_bar = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
            self.sync_status = Gtk.Label(xalign=0)
            self.sync_status.set_line_wrap(True)
            action_bar.pack_start(self.sync_status, True, True, 0)
            buttons = Gtk.ButtonBox()
            buttons.set_layout(Gtk.ButtonBoxStyle.END)
            self.back_button = Gtk.Button(label='Back')
            self.back_button.connect('clicked', lambda *_: self.back())
            self.forward_button = Gtk.Button(label='Forward')
            self.forward_button.connect('clicked', lambda *_: self.forward())
            cancel = Gtk.Button(label='Cancel')
            cancel.connect('clicked', self.close_window)
            self.toggle_button = Gtk.Button(label='Toggle entity')
            self.toggle_button.connect('clicked', lambda *_: self.toggle_current())
            self.done_button = Gtk.Button(label='Select')
            self.done_button.set_can_focus(True)
            self.done_button.set_can_default(True)
            self.done_button.connect('clicked', lambda *_: self.accept())
            self.sync_button = Gtk.Button(label='Sync to Repo')
            self.sync_button.connect('clicked', self.sync_to_repo)
            self.done_action.pack_start(self.done_button, False, False, 0)
            for button in (self.back_button, self.forward_button,
                           self.sync_button, cancel, self.toggle_button):
                buttons.add(button)
            action_bar.pack_end(buttons, False, False, 0)
            box.pack_start(action_bar, False, False, 0)
            threading.Thread(target=self.serve, daemon=True).start()
            box.show_all()
            self.selection_panel.hide()
            self.done_button.hide()
            threading.Thread(target=self.wait_for_context, daemon=True).start()

        def first_frame_painted(self, clock):
            elapsed = (time.perf_counter_ns() - self.created_at) // 1000
            startup_trace(f'first category frame painted after {elapsed} us')
            clock.disconnect(self.first_frame_handler)

        def wait_for_context(self):
            context_ready.wait()
            GLib.idle_add(self.context_resolved)

        def context_resolved(self):
            if self.closing:
                return False
            project_root = context.get('root') or ''
            startup_trace('resolved project root: ' + project_root)
            os.environ['PICKER_PROJECT_ROOT'] = project_root
            self.set_title(project_context_title(project_root))
            self.start_worker(0)
            startup_trace('worker started')
            return False

        def sync_to_repo(self, *_args):
            def confirm_sync():
                dialog = Gtk.MessageDialog(
                    transient_for=self, modal=True,
                    message_type=Gtk.MessageType.QUESTION,
                    buttons=Gtk.ButtonsType.NONE,
                    text='Sync entire catalog (all categories) to repository default-prompts.tsv?')
                dialog.add_button('Cancel', Gtk.ResponseType.CANCEL)
                dialog.add_button('Sync', Gtk.ResponseType.YES)
                dialog.set_default_response(Gtk.ResponseType.CANCEL)
                response = dialog.run()
                dialog.destroy()
                return sync_confirmation_accepted(response, Gtk.ResponseType.YES)

            def export_catalog():
                self.sync_button.set_sensitive(False)
                try:
                    result = subprocess.run(
                        ['bash', self.script, '--sync-default-prompts'],
                        capture_output=True, text=True, check=False)
                    if result.returncode == 0:
                        return True, 'Successfully synced prompts to default-prompts.tsv'
                    message = result.stderr.strip() or 'Could not sync prompts to default-prompts.tsv.'
                    return False, message
                except OSError as error:
                    return False, f'Could not sync prompts: {error}'
                finally:
                    self.sync_button.set_sensitive(True)

            run_sync_to_repo_action(
                self.script, confirm_sync, export_catalog,
                self.sync_status.set_text)
            self.entry.grab_focus()

        def start_worker(self, target):
            self.stop_worker()
            self.generation += 1
            self.target = target
            self.requests = 0
            self.worker_current = -1
            self.worker_request = None
            self.pending = None
            environment = os.environ.copy()
            environment.update(PICKER_SOCKET=self.socket_path,
                               PICKER_GENERATION=str(self.generation))
            self.process = subprocess.Popen(['bash', script, '--worker'], env=environment,
                                            start_new_session=True)
            generation, process = self.generation, self.process
            threading.Thread(target=self.watch_worker, args=(generation, process), daemon=True).start()

        def watch_worker(self, generation, process):
            process.wait()
            GLib.idle_add(self.worker_finished, generation)

        def worker_finished(self, generation):
            if generation == self.generation and not self.closing:
                self.close_window()
            return False

        def stop_worker(self):
            if self.pending:
                try:
                    self.pending.close()
                except OSError:
                    pass
                self.pending = None
            if self.process and self.process.poll() is None:
                try:
                    os.killpg(self.process.pid, signal.SIGTERM)
                except ProcessLookupError:
                    pass

        def serve(self):
            while not self.closing:
                try:
                    conn, _ = self.server.accept()
                except socket.timeout:
                    continue
                except OSError:
                    break
                threading.Thread(target=self.receive, args=(conn,), daemon=True).start()

        def receive(self, conn):
            try:
                with conn.makefile('rb') as stream:
                    line = stream.readline()
                request = json.loads(line)
                startup_trace('menu request received')
                GLib.idle_add(self.receive_menu, conn, request)
            except (OSError, ValueError):
                conn.close()

        def reply(self, conn, value):
            try:
                response = {'value': value}
                conn.sendall((json.dumps(response) + '\n').encode())
            except OSError:
                pass
            conn.close()

        def receive_prompt_body(self, previous_value=None, prompt_label='Prompt Body:',
                                runtime_input=False, preview_context=None):
            has_preview = preview_context is not None
            previous_body = previous_value or ''
            placements = {
                key: (preview_context or {}).get(key, 'top')
                for key in ('input_placement', 'target_placement', 'reference_placement')
            }
            packed_v2_prefix = '\x1ePICKER_BODY_V2\x1e'
            packed_v1_prefix = '\x1ePICKER_BODY_V1\x1e'
            if has_preview and previous_body.startswith(packed_v2_prefix):
                parts = previous_body[len(packed_v2_prefix):].split(':', 3)
                try:
                    if (len(parts) == 4 and all(value in ('bottom', 'top')
                                                for value in parts[:3])):
                        previous_body = base64.b64decode(
                            parts[3].encode('ascii'), validate=True).decode('utf-8')
                        placements.update(zip(
                            ('input_placement', 'target_placement', 'reference_placement'),
                            parts[:3]))
                except (ValueError, UnicodeDecodeError):
                    previous_body = ''
            elif has_preview and previous_body.startswith(packed_v1_prefix):
                packed_placement, separator, encoded_body = previous_body[
                    len(packed_v1_prefix):].partition(':')
                try:
                    if separator and packed_placement in ('bottom', 'top'):
                        previous_body = base64.b64decode(
                            encoded_body.encode('ascii'), validate=True).decode('utf-8')
                        placements['input_placement'] = packed_placement
                except (ValueError, UnicodeDecodeError):
                    previous_body = ''
            dialog = Gtk.Dialog(
                title='Compose Prompt Body' if has_preview else prompt_label.rstrip(':'),
                transient_for=self, flags=Gtk.DialogFlags.MODAL)
            dialog.set_default_size(1180 if has_preview else 1000, 720)
            dialog.set_resizable(True)
            dialog.add_button('Cancel', Gtk.ResponseType.CANCEL)
            dialog.add_button('OK', Gtk.ResponseType.OK)
            content = dialog.get_content_area()
            content.set_border_width(12)
            content.set_spacing(8)
            if runtime_input:
                content.pack_start(Gtk.Label(label=prompt_label, xalign=0), False, False, 0)

            placement_options = ('bottom', 'top')
            placement_controls = {}

            if has_preview:
                panes = Gtk.Paned(orientation=Gtk.Orientation.HORIZONTAL)
                panes.set_wide_handle(True)
                panes.set_vexpand(True)
                panes.set_hexpand(True)
                body_column = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=5)
                body_column.pack_start(Gtk.Label(label='Prompt Body', xalign=0),
                                       False, False, 0)
                placement_bar = Gtk.Box(
                    orientation=Gtk.Orientation.HORIZONTAL, spacing=12)
                component_specs = (
                    ('input_placement', 'input_placeholder', 'requires_user_input',
                     'User Input Fallback:'),
                    ('target_placement', None, 'targets',
                     'Target Fallback:'),
                    ('reference_placement', None, 'references',
                     'Reference Fallback:'),
                )
                for placement_key, token_key, active_key, label in component_specs:
                    if preview_context.get(active_key) != 'Yes':
                        continue
                    row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
                    row.pack_start(Gtk.Label(label=label, xalign=0), False, False, 0)
                    selector = Gtk.ComboBoxText()
                    selector.append_text('Bottom (Append)')
                    selector.append_text('Top (Prepend)')
                    selector.set_active(placement_options.index(
                        placements[placement_key]
                        if placements[placement_key] in placement_options else 'top'))
                    row.pack_start(selector, False, False, 0)
                    status = Gtk.Label(xalign=0)
                    status.set_line_wrap(True)
                    status.set_max_width_chars(16)
                    row.pack_start(status, False, False, 0)
                    placement_bar.pack_start(row, False, False, 0)
                    token = ((preview_context.get(token_key) or DEFAULT_INPUT_PLACEHOLDER)
                             if token_key else
                             prompt_assembly.TARGET_ITEMS_PLACEHOLDER
                             if placement_key == 'target_placement' else
                             prompt_assembly.REFERENCE_ITEMS_PLACEHOLDER)
                    placement_controls[placement_key] = (selector, status, token)
                if placement_controls:
                    content.pack_start(placement_bar, False, False, 0)
                content.pack_start(panes, True, True, 0)
                view = Gtk.TextView()
                view.set_wrap_mode(Gtk.WrapMode.WORD_CHAR)
                view.set_vexpand(True)
                view.set_hexpand(True)
                view.get_buffer().set_text(previous_body)
                body_scroller = Gtk.ScrolledWindow()
                body_scroller.set_policy(Gtk.PolicyType.AUTOMATIC, Gtk.PolicyType.AUTOMATIC)
                body_scroller.add(view)
                body_column.pack_start(body_scroller, True, True, 0)
                preview_column = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=5)
                preview_column.pack_start(Gtk.Label(label='Assembled Preview', xalign=0),
                                          False, False, 0)
                preview = Gtk.TextView()
                preview.set_wrap_mode(Gtk.WrapMode.WORD_CHAR)
                preview.set_editable(False)
                preview.set_cursor_visible(False)
                preview.set_monospace(True)
                preview.set_vexpand(True)
                preview.set_hexpand(True)
                preview_scroller = Gtk.ScrolledWindow()
                preview_scroller.set_policy(Gtk.PolicyType.AUTOMATIC, Gtk.PolicyType.AUTOMATIC)
                preview_scroller.add(preview)
                preview_column.pack_start(preview_scroller, True, True, 0)
                panes.pack1(body_column, True, False)
                panes.pack2(preview_column, True, False)

                def refresh_preview(_buffer=None):
                    buffer = view.get_buffer()
                    body = buffer.get_text(buffer.get_start_iter(),
                                           buffer.get_end_iter(), True)
                    active_context = dict(preview_context)
                    for key, (selector, status, token) in placement_controls.items():
                        if selector.get_active() >= 0:
                            active_context[key] = placement_options[selector.get_active()]
                        update_fallback_selector(body, token, True, selector, status)
                    _guidance, assembled = prompt_assembly.sample_assembly(
                        body, active_context)
                    preview_buffer = preview.get_buffer()
                    preview_buffer.set_text(assembled)

                view.get_buffer().connect('changed', refresh_preview)
                for selector, _status, _token in placement_controls.values():
                    selector.connect('changed', refresh_preview)
                refresh_preview()
            else:
                view = Gtk.TextView()
                view.set_wrap_mode(Gtk.WrapMode.WORD_CHAR)
                view.set_vexpand(True)
                view.set_hexpand(True)
                view.get_buffer().set_text(previous_body)
                scroller = Gtk.ScrolledWindow()
                scroller.set_policy(Gtk.PolicyType.AUTOMATIC, Gtk.PolicyType.AUTOMATIC)
                scroller.add(view)
                content.add(scroller)

            def confirm_multiline_on_ctrl_enter(_view, event):
                if (event.state & Gdk.ModifierType.CONTROL_MASK and
                        event.keyval in (Gdk.KEY_Return, Gdk.KEY_KP_Enter)):
                    dialog.response(Gtk.ResponseType.OK)
                    return True
                return False

            view.connect('key-press-event', confirm_multiline_on_ctrl_enter)
            if has_preview:
                preview.connect('key-press-event', confirm_multiline_on_ctrl_enter)
            dialog.show_all()
            while True:
                response = dialog.run()
                if response != Gtk.ResponseType.OK:
                    break
                buffer = view.get_buffer()
                value = buffer.get_text(buffer.get_start_iter(), buffer.get_end_iter(), True)
                selected_placements = dict(placements)
                for key, (selector, _status, _token) in placement_controls.items():
                    if selector.get_active() >= 0:
                        selected_placements[key] = placement_options[selector.get_active()]
                selected_placement = selected_placements['input_placement']
                token = (preview_context or {}).get('input_placeholder') or DEFAULT_INPUT_PLACEHOLDER
                if (has_preview and prompt_assembly.needs_placeholder_warning(
                        value, preview_context.get('requires_user_input') == 'Yes', token) and
                        not self.confirm_missing_placeholder(
                            token, preview_context.get('input_prompt_label') or
                            DEFAULT_INPUT_PROMPT_LABEL,
                            selected_placement)):
                    continue
                break
            dialog.destroy()
            if response != Gtk.ResponseType.OK:
                if runtime_input:
                    conn, self.pending = self.pending, None
                    if conn:
                        try:
                            conn.sendall(b'{"cancel":true}\n')
                        except OSError:
                            pass
                        conn.close()
                else:
                    self.close_window()
            else:
                if has_preview:
                    encoded_body = base64.b64encode(value.encode('utf-8')).decode('ascii')
                    value = (
                        f'\x1ePICKER_BODY_V2\x1e'
                        f"{selected_placements['input_placement']}:{selected_placements['target_placement']}:"
                        f"{selected_placements['reference_placement']}:{encoded_body}")
                self.commit_choice(value, value)
            return False

        def confirm_missing_placeholder(self, token, label, placement='bottom'):
            fallback = 'prepended at the top' if placement == 'top' else 'appended at the bottom'
            warning = Gtk.MessageDialog(
                transient_for=self, flags=Gtk.DialogFlags.MODAL,
                message_type=Gtk.MessageType.WARNING, buttons=Gtk.ButtonsType.NONE,
                text=(f'The placeholder {token!r} is missing from the prompt body. '
                      f'User Input will be {fallback} under “{label}”. Continue?'))
            warning.add_button('Edit Body', Gtk.ResponseType.CANCEL)
            warning.add_button('Continue', Gtk.ResponseType.OK)
            warning.set_default_response(Gtk.ResponseType.CANCEL)
            response = warning.run()
            warning.destroy()
            return response == Gtk.ResponseType.OK

        def show_worker_confirmation(self, conn, title, message):
            """Answer a worker confirmation without adding it to menu history."""
            dialog = Gtk.MessageDialog(
                transient_for=self, flags=Gtk.DialogFlags.MODAL,
                message_type=Gtk.MessageType.QUESTION, buttons=Gtk.ButtonsType.NONE,
                text=message)
            dialog.set_title(title)
            dialog.add_button('Cancel', Gtk.ResponseType.CANCEL)
            dialog.add_button('OK', Gtk.ResponseType.OK)
            dialog.set_default_response(Gtk.ResponseType.CANCEL)
            response = dialog.run()
            dialog.destroy()
            self.reply(conn, 'OK' if response == Gtk.ResponseType.OK else 'Cancel')

        def show_worker_error(self, conn, title, message):
            """Show a worker error without adding it to menu history."""
            dialog = Gtk.MessageDialog(
                transient_for=self, flags=Gtk.DialogFlags.MODAL,
                message_type=Gtk.MessageType.ERROR, buttons=Gtk.ButtonsType.OK,
                text=message)
            dialog.set_title(title)
            dialog.run()
            dialog.destroy()
            self.reply(conn, '')

        def receive_menu(self, conn, request):
            if self.closing or request['generation'] != str(self.generation):
                conn.close()
                return False
            arguments = request['arguments']
            if '-mapping-recovery' in arguments:
                index = arguments.index('-mapping-recovery') + 1
                if index < len(arguments):
                    dialog = Gtk.MessageDialog(
                        transient_for=self, flags=Gtk.DialogFlags.MODAL,
                        message_type=Gtk.MessageType.ERROR, buttons=Gtk.ButtonsType.NONE,
                        text=arguments[index])
                    dialog.set_title('Automatic matching')
                    dialog.add_button('Cancel', Gtk.ResponseType.CANCEL)
                    dialog.add_button('Change automatic selections', 1)
                    dialog.add_button('Choose items for each Target', 2)
                    dialog.set_default_response(Gtk.ResponseType.CANCEL)
                    response = dialog.run()
                    dialog.destroy()
                    self.reply(conn, mapping_recovery_response(response, 2, 1))
                    return False
            confirmation = confirmation_request(request['arguments'])
            if confirmation:
                self.show_worker_confirmation(conn, *confirmation)
                return False
            error_message = error_message_request(request['arguments'])
            if error_message:
                self.show_worker_error(conn, *error_message)
                return False
            if self.repeat_rewind:
                index = max(0, self.requests - self.repeat_rewind)
                if index > 0 and '-category-edit-records' in arguments:
                    self.remember_action_selection(category=self.group_category)
                    index = 0
                self.requests = index + 1
                self.repeat_rewind = 0
            else:
                index = self.requests
                self.requests += 1
            previous = self.history.prepare(index, request)
            if index < self.target:
                if previous['value'] is None:
                    conn.close()
                    self.close_window()
                else:
                    self.reply(conn, menu_reply_value(request, previous['value']))
                return False
            self.worker_current = index
            self.worker_request = request
            self.pending = conn
            if (self.queued_prompt_action and
                    self.queued_prompt_action['index'] == index):
                queued = self.queued_prompt_action
                self.queued_prompt_action = None
                if queued['signature'] == previous['signature']:
                    self.repeat_rewind = 1
                    self.pending = None
                    self.reply(conn, queued['value'])
                    return False
            return self.display_menu(index, request, previous)

        def display_menu(self, index, request, previous):
            self.current = index
            self.request = request
            args = request['arguments']
            if '-multiline' in args:
                if is_runtime_input_request(args):
                    prompt_index = args.index('-p') + 1 if '-p' in args else len(args)
                    self.title = args[prompt_index] if prompt_index < len(args) else 'Enter your input:'
                    return self.receive_prompt_body(
                        previous.get('value'), self.title, runtime_input=True)
                if is_prompt_body_request(args):
                    self.title = 'Prompt Body:'
                    return self.receive_prompt_body(
                        previous.get('value'), preview_context=prompt_body_context(args))
                else:
                    self.close_window()
                    return False
            self.title = args[args.index('-p') + 1] if '-p' in args else 'Select:'
            if os.environ.get('PICKER_DEBUG'):
                print('MENU', index, self.title, request['items'], file=sys.stderr, flush=True)
            self.by_index = '-format' in args and args[args.index('-format') + 1] == 'i'
            self.choice_item_ids = choice_ids(request)
            self.choice_rows_by_id = ({identity: row for row, identity in
                                       enumerate(self.choice_item_ids)}
                                      if self.choice_item_ids is not None else {})
            self.multi = '-multi-select' in args
            self.multi_start = (int(args[args.index('-multi-start') + 1])
                                if '-multi-start' in args else 0)
            self.group_info = args[args.index('-group') + 1] if '-group' in args else ''
            self.final_summary = args[args.index('-summary') + 1] if '-summary' in args else ''
            self.custom = '-no-custom' not in args
            self.fuzzy = '-matching' in args and args[args.index('-matching') + 1] == 'fuzzy'
            self.prompt_edit_records_by_row = {}
            self.prompt_edit_records = {}
            self.category_action_records_by_row = {}
            self.category_action_records = {}
            self.groups, self.group_members = {}, {}
            if '-group-metadata' in args:
                metadata_index = args.index('-group-metadata') + 1
                if metadata_index < len(args):
                    self.groups, self.group_members = decode_group_metadata(args[metadata_index])
            self.group_category = ''
            if '-group-category' in args:
                try:
                    self.group_category = base64.b64decode(
                        args[args.index('-group-category') + 1], validate=True).decode('utf-8')
                except (ValueError, UnicodeError, IndexError):
                    pass
            if '-prompt-edit-records' in args:
                records_index = args.index('-prompt-edit-records') + 1
                records_text = args[records_index] if records_index < len(args) else ''
                parsed_records = [record for record in
                                  decode_prompt_edit_records(records_text)
                                  if (record['kind'] == 'custom' and record['id'] and
                                      0 <= record['row'] < len(request['items']))]
                row_counts = {}
                identity_counts = {}
                for record in parsed_records:
                    key = (record['kind'], record['id'])
                    row_counts[record['row']] = row_counts.get(record['row'], 0) + 1
                    identity_counts[key] = identity_counts.get(key, 0) + 1
                for record in parsed_records:
                    key = (record['kind'], record['id'])
                    if row_counts[record['row']] == 1 and identity_counts[key] == 1:
                        self.prompt_edit_records_by_row[record['row']] = record
                        self.prompt_edit_records[key] = record
            parsed_categories = []
            if '-category-edit-records' in args:
                records_index = args.index('-category-edit-records') + 1
                records_text = args[records_index] if records_index < len(args) else ''
                for record in decode_category_edit_records(records_text):
                    if (record and 0 <= record['row'] < len(request['items']) and
                            record['position'] <= len(request['items'])):
                        parsed_categories.append(record)
            category_row_counts = {}
            category_identity_counts = {}
            for record in parsed_categories:
                category_row_counts[record['row']] = category_row_counts.get(record['row'], 0) + 1
                category_identity_counts[record['category']] = (
                    category_identity_counts.get(record['category'], 0) + 1)
            for record in parsed_categories:
                if (category_row_counts[record['row']] == 1 and
                        category_identity_counts[record['category']] == 1 and
                        record['row'] not in self.prompt_edit_records_by_row):
                    self.category_action_records_by_row[record['row']] = record
                    self.category_action_records[record['category']] = record
            restored_row = None
            restoring_action = False
            if self.action_restore and self.action_restore['index'] == index:
                restoring_action = True
                new_rows = {('category', record['category']): row
                            for row, record in self.category_action_records_by_row.items()}
                new_rows.update({(record['kind'], record['id']): row
                                 for row, record in self.prompt_edit_records_by_row.items()})
                restored_row = restore_action_row(
                    self.action_restore['rows'], self.action_restore['identity'], new_rows,
                    self.action_restore['renamed'])
                self.action_restore = None
            self.category_edit_categories = []
            if '-category-edit-categories' in args:
                try:
                    category_text = base64.b64decode(
                        args[args.index('-category-edit-categories') + 1].encode('ascii'),
                        validate=True).decode('utf-8')
                    self.category_edit_categories = [item for item in category_text.splitlines()
                                                     if item]
                except (ValueError, UnicodeDecodeError):
                    self.category_edit_categories = []
            self.prompt_edit_categories = []
            if '-prompt-edit-categories' in args:
                try:
                    category_text = base64.b64decode(
                        args[args.index('-prompt-edit-categories') + 1].encode('ascii')
                    ).decode('utf-8')
                    self.prompt_edit_categories = [item for item in category_text.splitlines() if item]
                except (ValueError, UnicodeDecodeError):
                    self.prompt_edit_categories = []
            self.prompt_action_rows = set()
            if '-prompt-actions' in args:
                action_rows = args[args.index('-prompt-actions') + 1].split(',')
                self.prompt_action_rows = {
                    int(row) for row in action_rows
                    if row.isdigit() and int(row) < len(request['items'])
                } & set(self.prompt_edit_records_by_row)
            show_groups = bool(groups_for_category(self.groups, self.group_category))
            show_prompt_actions = bool(self.prompt_action_rows or
                                       self.category_action_records_by_row or show_groups)
            self.add_prompt_column.set_visible(bool(self.category_action_records_by_row) or show_groups)
            self.group_column.set_visible(show_prompt_actions)
            self.edit_column.set_visible(show_prompt_actions)
            self.delete_column.set_visible(show_prompt_actions)
            self.prompt_action_press = None
            self.label.set_text(self.title)
            if self.multi:
                self.resize(900, max(500, self.get_size()[1]))
            if self.final_summary:
                self.selection_label.set_text('Selections: ' + self.final_summary)
            prior_value = previous['value']
            prior_selection = prior_value if isinstance(prior_value, list) else []
            self.multi_selection = (MultiSelection(
                request['items'], prior_selection, item_ids=self.choice_item_ids)
                if self.multi else None)
            if self.multi:
                self.selection_panel.show_all()
            else:
                self.selection_panel.hide()
            # The previous stage's TreeView rows belong to a different request.
            # Clear them before any filter-change callback can inspect their row
            # indices against this request's (possibly much shorter) item list.
            self.model.clear()
            custom_value = prior_value if self.custom and prior_value not in request['items'] else ''
            self.entry.set_text('' if self.multi else (custom_value or ''))
            preferred = None if restoring_action else prior_value
            if restored_row is not None:
                preferred = (str(restored_row) if self.by_index else
                             request['items'][restored_row])
            self.populate(preferred)
            if index == 0 and not self.get_visible():
                startup_trace(f'initial category rows ready: {len(self.model)}')
                self.show()
                self.set_title(project_context_title(context.get('root')))
                startup_trace('window shown with initial category rows')
                if os.environ.get('PICKER_STARTUP_TRACE'):
                    clock = self.get_frame_clock()
                    if clock:
                        self.first_frame_handler = clock.connect('after-paint', self.first_frame_painted)
            self.update_selection_summary()
            self.update_buttons()
            if self.multi:
                self.view.grab_focus()
                self.multi_done_revealed = False
                self.done_button.hide()
                self.done_action.hide()
            else:
                self.entry.grab_focus()
            return False

        def populate(self, preferred=None):
            if self.multi:
                if isinstance(preferred, list):
                    preferred = preferred[-1] if preferred else None
                elif isinstance(preferred, int) and 0 <= preferred < len(self.request['items']):
                    preferred = (self.choice_item_ids[preferred]
                                 if self.choice_item_ids is not None else preferred)
                elif preferred in self.request['items']:
                    preferred = (self.choice_item_ids[self.request['items'].index(preferred)]
                                 if self.choice_item_ids is not None else
                                 self.request['items'].index(preferred))
            if preferred is None:
                model, row = self.view.get_selection().get_selected()
                if row is not None and int(model[row][1]) >= 0:
                    preferred = (str(model[row][6]) if self.choice_item_ids is not None else
                                 menu_row_value(
                                     self.request['items'], int(model[row][1]),
                                     by_index=self.by_index, multi=self.multi))
            text = self.entry.get_text().casefold()
            startup_trace('menu row population started')
            self.view.set_model(None)
            self.model.clear()
            match_row = None
            rows = grouped_prompt_rows(self.request['items'], self.prompt_edit_records_by_row,
                                       self.groups, self.group_members, self.group_category,
                                       text, self.fuzzy)
            for heading, index, position in numbered_prompt_rows(rows, self.prompt_edit_records_by_row):
                if heading is not None:
                    self.model.append(group_header_row(heading, self.groups[heading][1]))
                    continue
                item = self.request['items'][index]
                has_prompt_actions = (index in self.prompt_action_rows or
                                      index in self.category_action_records_by_row)
                record = self.prompt_edit_records_by_row.get(index)
                category_record = self.category_action_records_by_row.get(index)
                display = (self.multi_selection.display(index)
                           if self.multi and index >= self.multi_start else item)
                if not self.multi and has_prompt_actions and record:
                    display = prompt_display_label(position, record)
                    display = prompt_group_display(display, record, self.groups,
                                                   self.group_members, self.group_category)
                elif not self.multi and category_record:
                    display = category_display_label(index + 1, category_record['category'])
                row = self.model.append([
                    display, index,
                    '[Edit]' if has_prompt_actions else '',
                    '[Delete]' if has_prompt_actions else '',
                    record['kind'] if record else ('category' if category_record else ''),
                    record['id'] if record else (category_record['category'] if category_record else ''),
                    (self.choice_item_ids[index] if self.choice_item_ids is not None
                     else str(index)),
                    '[Add Prompt]' if category_record else '',
                    '[Groups]' if category_record else ('[Move]' if record else ''),
                ])
                value = str(index) if self.by_index else item
                identity = (self.choice_item_ids[index] if self.choice_item_ids is not None
                            else index if self.multi else value)
                if preferred == identity:
                    match_row = row
            self.view.set_model(self.model)
            startup_trace(f'menu row population complete: {len(self.model)}')
            self.view.columns_autosize()
            selection = self.view.get_selection()
            if match_row is not None:
                selection.select_iter(match_row)
                self.view.set_cursor(self.model.get_path(match_row))
            elif len(self.model):
                for row in self.model:
                    if row[1] >= 0:
                        selection.select_iter(row.iter)
                        self.view.set_cursor(self.model.get_path(row.iter))
                        break

        def filter_changed(self, _entry):
            if hasattr(self, 'request') and self.pending:
                self.populate()

        def selected_value(self):
            model, row = self.view.get_selection().get_selected()
            if row is not None:
                if int(model[row][1]) < 0:
                    return None
                if self.choice_item_ids is not None:
                    return str(model[row][6])
                return menu_row_value(
                    self.request['items'], int(model[row][1]), by_index=self.by_index)
            if self.custom and self.entry.get_text().strip():
                return self.entry.get_text()
            return None

        def toggle_current(self):
            if not self.pending or not self.multi:
                return
            model, row = self.view.get_selection().get_selected()
            if row is None:
                return
            index = int(model[row][1])
            if index < self.multi_start:
                self.accept_single()
                return
            identity = str(model[row][6]) if self.choice_item_ids is not None else index
            self.multi_selection.toggle_identity(identity)
            self.populate(index)
            self.update_selection_summary()

        def row_activated(self, _view, path, _column):
            model_iter = self.model.get_iter(path)
            if self.multi and int(self.model[model_iter][1]) >= self.multi_start:
                self.toggle_current()
            else:
                self.accept_single() if self.multi else self.accept()

        def prompt_action_at(self, x, y):
            hit = self.view.get_path_at_pos(int(x), int(y))
            if not hit:
                return None
            path, column, _cell_x, _cell_y = hit
            if column == self.add_prompt_column:
                action = 'Add Prompt'
            elif column == self.group_column:
                kind = self.model[self.model.get_iter(path)][4]
                action = ('Groups' if kind == 'category' else
                          'Add Prompt' if kind == 'group' else 'Move')
            elif column == self.edit_column:
                action = 'Edit'
            elif column == self.delete_column:
                action = 'Delete'
            else:
                return None
            model_iter = self.model.get_iter(path)
            kind, prompt_id = self.model[model_iter][4], self.model[model_iter][5]
            if action == 'Add Prompt' and kind not in ('category', 'group'):
                return None
            if kind == 'group' and action == 'Move':
                return None
            identity = (kind, prompt_id)
            if (not kind or not prompt_id or
                    (identity not in self.prompt_edit_records and
                     not (kind == 'category' and prompt_id in self.category_action_records) and
                     not (kind == 'group' and prompt_id in self.groups))):
                return None
            return identity, action

        def prompt_action_button_press(self, _view, event):
            if event.button != 1:
                return False
            action = self.prompt_action_at(event.x, event.y)
            if action is None:
                self.prompt_action_press = None
                return False
            self.prompt_action_press = action
            return True

        def prompt_action_button_release(self, _view, event):
            if self.prompt_action_press is None:
                return False
            pressed = self.prompt_action_press
            self.prompt_action_press = None
            if event.button != 1:
                return True
            released = self.prompt_action_at(event.x, event.y)
            if released == pressed:
                identity, action = pressed
                self.show_prompt_action(action, identity)
            return True

        def show_prompt_action(self, action, identity):
            self.action_identity = identity
            if identity[0] == 'group':
                group = self.groups.get(identity[1])
                if not group or group[0] != self.group_category:
                    return
                if action == 'Add Prompt':
                    self.add_prompt_dialog({'category': group[0],
                                            'prompt_count': len(self.prompt_edit_records)},
                                           identity[1])
                elif action in ('Edit', 'Delete'):
                    self.group_manager_dialog(group[0], identity[1],
                                              2 if action == 'Edit' else 3)
                return
            if identity[0] == 'category':
                record = self.category_action_records.get(identity[1])
                if action == 'Groups' and record:
                    self.group_manager_dialog(record['category'])
                    return
                if action == 'Add Prompt' and record:
                    self.add_prompt_dialog(record)
                    return
                if action == 'Edit' and record:
                    self.edit_category_dialog(record)
                    return
                if action == 'Delete' and record:
                    self.delete_category_dialog(record)
                    return
                dialog = Gtk.MessageDialog(
                    transient_for=self, flags=Gtk.DialogFlags.MODAL,
                    message_type=Gtk.MessageType.WARNING, buttons=Gtk.ButtonsType.OK,
                    text='This category row is out of date. The category list will refresh.')
                dialog.run()
                dialog.destroy()
                self.reply_prompt_menu_action('\x1cREFRESH\x1c')
                return
            record = self.prompt_edit_records.get(identity)
            if action == 'Move' and record:
                self.move_prompt_dialog(record)
                return
            if action == 'Edit' and record:
                self.edit_prompt_dialog(record)
                return
            if action == 'Delete':
                if record and record.get('kind') == 'custom' and record.get('id'):
                    self.delete_prompt_dialog(record)
                    return
                dialog = Gtk.MessageDialog(
                    transient_for=self, flags=Gtk.DialogFlags.MODAL,
                    message_type=Gtk.MessageType.WARNING, buttons=Gtk.ButtonsType.OK,
                    text='This prompt row is out of date. The prompt menu will refresh.')
                dialog.run()
                dialog.destroy()
                self.reply_prompt_menu_action('\x1cREFRESH\x1c')
                return
            dialog = Gtk.MessageDialog(
                transient_for=self, flags=Gtk.DialogFlags.MODAL,
                message_type=Gtk.MessageType.INFO, buttons=Gtk.ButtonsType.OK,
                text=f'{action} clicked for: {record["name"] if record else "unknown prompt"}')
            dialog.run()
            dialog.destroy()

        def delete_prompt_dialog(self, record):
            title, button_label = prompt_delete_confirmation(record)
            dialog = Gtk.MessageDialog(
                transient_for=self, flags=Gtk.DialogFlags.MODAL,
                message_type=Gtk.MessageType.QUESTION, buttons=Gtk.ButtonsType.NONE,
                text=title)
            dialog.add_button('Cancel', Gtk.ResponseType.CANCEL)
            dialog.add_button(button_label, Gtk.ResponseType.YES)
            dialog.set_default_response(Gtk.ResponseType.CANCEL)
            response = dialog.run()
            dialog.destroy()
            payload = delete_prompt_action_payload(record, response, Gtk.ResponseType.YES)
            if payload is not None:
                self.reply_prompt_menu_action(payload)

        def group_manager_dialog(self, category, direct_identity=None, direct_response=None):
            dialog = Gtk.Dialog(title=f'Groups: {clean_legacy_category_name(category)}',
                                transient_for=self, flags=Gtk.DialogFlags.MODAL)
            dialog.set_default_size(460, 150)
            dialog.add_button('Close', Gtk.ResponseType.CANCEL)
            dialog.add_button('Add Group', 1)
            dialog.add_button('Rename Group', 2)
            dialog.add_button('Delete Group', 3)
            content = dialog.get_content_area()
            content.set_border_width(12)
            combo = Gtk.ComboBoxText()
            counts = {}
            for member in self.group_members.values():
                counts[member] = counts.get(member, 0) + 1
            for identity, name in groups_for_category(self.groups, category):
                combo.append(identity, f'{name} ({counts.get(identity, 0)})')
            combo.set_active(0)
            content.pack_start(combo, True, True, 0)
            if direct_response is None:
                dialog.show_all()
            while True:
                response = direct_response if direct_response is not None else dialog.run()
                if response not in (1, 2, 3):
                    dialog.destroy()
                    return
                identity = direct_identity if direct_response is not None else combo.get_active_id()
                if response != 1 and identity not in self.groups:
                    continue
                if response == 3:
                    name = self.groups[identity][1]
                    count = counts.get(identity, 0)
                    confirm = Gtk.MessageDialog(
                        transient_for=self if direct_response is not None else dialog,
                        flags=Gtk.DialogFlags.MODAL,
                        message_type=Gtk.MessageType.QUESTION, buttons=Gtk.ButtonsType.NONE,
                        text=group_delete_confirmation(name, count))
                    confirm.add_button('Cancel', Gtk.ResponseType.CANCEL)
                    confirm.add_button('Delete', Gtk.ResponseType.YES)
                    confirm.set_default_response(Gtk.ResponseType.CANCEL)
                    confirmed = confirm.run() == Gtk.ResponseType.YES
                    confirm.destroy()
                    if not confirmed:
                        if direct_response is not None:
                            dialog.destroy()
                            return
                        continue
                    arguments = ('delete', identity, base64.b64encode(name.encode()).decode(), str(count))
                else:
                    current = self.groups[identity][1] if response == 2 else ''
                    editor = Gtk.Dialog(title='Edit Group' if response == 2 else 'Add Group',
                                        transient_for=self if direct_response is not None else dialog,
                                        flags=Gtk.DialogFlags.MODAL)
                    editor.add_button('Cancel', Gtk.ResponseType.CANCEL)
                    editor.add_button('Save', Gtk.ResponseType.OK)
                    editor.set_default_response(Gtk.ResponseType.OK)
                    area = editor.get_content_area()
                    area.set_border_width(12)
                    entry = Gtk.Entry()
                    entry.set_text(current)
                    entry.set_activates_default(True)
                    area.pack_start(entry, True, True, 0)
                    error = Gtk.Label(xalign=0)
                    area.pack_start(error, False, False, 0)
                    editor.show_all()
                    GLib.idle_add(entry.grab_focus)
                    while True:
                        answer = editor.run()
                        if answer != Gtk.ResponseType.OK:
                            break
                        name = entry.get_text().strip()
                        duplicate = any(name.casefold() == other.casefold() and
                                        (response != 2 or group_id != identity)
                                        for group_id, other in groups_for_category(self.groups, category))
                        if not name or any(ord(char) < 32 or ord(char) == 127 for char in name):
                            error.set_text('Group Name must be non-empty and fit on one line.')
                        elif duplicate:
                            error.set_text('A group with that name already exists.')
                        else:
                            break
                    editor.destroy()
                    if answer != Gtk.ResponseType.OK:
                        if direct_response is not None:
                            dialog.destroy()
                            return
                        continue
                    name64 = base64.b64encode(name.encode()).decode()
                    if response == 1:
                        arguments = ('add', base64.b64encode(category.encode()).decode(), name64)
                    else:
                        arguments = ('rename', identity, base64.b64encode(current.encode()).decode(), name64)
                dialog.destroy()
                self.reply_prompt_menu_action('\x1cGROUP_ACTION\x1c' + '\t'.join(arguments))
                return

        def move_prompt_dialog(self, record):
            dialog = Gtk.Dialog(title=f'Move to Group: {record["name"]}',
                                transient_for=self, flags=Gtk.DialogFlags.MODAL)
            dialog.add_button('Cancel', Gtk.ResponseType.CANCEL)
            dialog.add_button('Ungroup', 1)
            dialog.add_button('Move', Gtk.ResponseType.OK)
            dialog.set_default_response(Gtk.ResponseType.OK)
            content = dialog.get_content_area()
            content.set_border_width(12)
            combo = Gtk.ComboBoxText()
            combo.append('-', 'None (Ungrouped)')
            for identity, name in groups_for_category(self.groups, record['category']):
                combo.append(identity, name)
            combo.set_active_id(self.group_members.get(record['id'], '-'))
            content.pack_start(combo, True, True, 0)
            dialog.show_all()
            combo.grab_focus()
            response = dialog.run()
            choice = '-' if response == 1 else combo.get_active_id()
            dialog.destroy()
            if response in (1, Gtk.ResponseType.OK) and choice:
                self.reply_prompt_menu_action('\x1cGROUP_MOVE\x1c' + record['id'] + '\t' + choice)

        def edit_category_dialog(self, record):
            category_name = clean_legacy_category_name(record['category'])
            dialog = Gtk.Dialog(title=f'Edit Category: {category_name}',
                                transient_for=self, flags=Gtk.DialogFlags.MODAL)
            dialog.set_default_size(560, 180)
            dialog.set_default_response(Gtk.ResponseType.OK)
            dialog.add_button('Cancel', Gtk.ResponseType.CANCEL)
            dialog.add_button('Save', Gtk.ResponseType.OK)
            content = dialog.get_content_area()
            content.set_border_width(12)
            content.set_spacing(8)
            grid = Gtk.Grid(column_spacing=10, row_spacing=8)
            content.pack_start(grid, True, True, 0)
            name_entry = Gtk.Entry()
            name_entry.set_text(category_name)
            grid.attach(Gtk.Label(label='Category Name:', xalign=0), 0, 0, 1, 1)
            grid.attach(name_entry, 1, 0, 1, 1)
            order_combo, order_position = attach_category_order_controls(
                grid, Gtk, record['position'], len(self.category_edit_categories))
            error_label = Gtk.Label(xalign=0)
            error_label.set_line_wrap(True)
            content.pack_start(error_label, False, False, 0)
            dialog.show_all()
            order_position.set_sensitive(order_combo.get_active_text() == 'Position')
            def focus_name_entry():
                name_entry.grab_focus()
                return False
            GLib.idle_add(focus_name_entry)
            while True:
                response = dialog.run()
                if response != Gtk.ResponseType.OK:
                    dialog.destroy()
                    return
                name = name_entry.get_text().strip()
                if not name or any(ord(character) < 32 or ord(character) == 127
                                   for character in name):
                    error_label.set_text('Category Name must be non-empty and fit on one line.')
                    continue
                if name.casefold() == 'add category':
                    error_label.set_text('That name is reserved for a Prompts action.')
                    continue
                duplicate = any(
                    clean_legacy_category_name(category).casefold() == name.casefold()
                    for category in self.category_edit_categories
                    if category != record['category'])
                if duplicate:
                    error_label.set_text('A category with that name already exists.')
                    continue
                payload = category_action_payload(
                    'Edit', record, name=name, mode=order_combo.get_active_text(),
                    position=order_position.get_value_as_int())
                dialog.destroy()
                if payload is not None:
                    self.remember_action_selection(('category', name))
                    self.reply_prompt_menu_action(payload)
                return

        def add_category_dialog(self):
            dialog = Gtk.Dialog(title='Add Category', transient_for=self,
                                flags=Gtk.DialogFlags.MODAL)
            dialog.set_default_size(560, 180)
            dialog.set_default_response(Gtk.ResponseType.OK)
            dialog.add_button('Cancel', Gtk.ResponseType.CANCEL)
            dialog.add_button('Create', Gtk.ResponseType.OK)
            content = dialog.get_content_area()
            content.set_border_width(12)
            content.set_spacing(8)
            grid = Gtk.Grid(column_spacing=10, row_spacing=8)
            content.pack_start(grid, True, True, 0)
            name_entry = Gtk.Entry()
            grid.attach(Gtk.Label(label='Category Name:', xalign=0), 0, 0, 1, 1)
            grid.attach(name_entry, 1, 0, 1, 1)
            category_count = len(self.category_edit_categories)
            order_combo, order_position = attach_category_order_controls(
                grid, Gtk, category_count + 1, category_count, adding=True)
            error_label = Gtk.Label(xalign=0)
            error_label.set_line_wrap(True)
            content.pack_start(error_label, False, False, 0)
            dialog.show_all()
            order_position.set_sensitive(order_combo.get_active_text() == 'Position')
            def focus_category_name():
                name_entry.grab_focus()
                return False
            GLib.idle_add(focus_category_name)
            while True:
                response = dialog.run()
                if response != Gtk.ResponseType.OK:
                    dialog.destroy()
                    return
                name = name_entry.get_text().strip()
                if not name or any(ord(character) < 32 or ord(character) == 127
                                   for character in name):
                    error_label.set_text('Category Name must be non-empty and fit on one line.')
                    continue
                if name.casefold() == 'add category':
                    error_label.set_text('That name is reserved for a Prompts action.')
                    continue
                duplicate = any(
                    clean_legacy_category_name(category).casefold() == name.casefold()
                    for category in self.category_edit_categories)
                if duplicate:
                    error_label.set_text('A category with that name already exists.')
                    continue
                payload = category_add_action_payload(
                    name, order_combo.get_active_text(), order_position.get_value_as_int())
                dialog.destroy()
                if payload is not None:
                    self.reply_prompt_menu_action(payload)
                return

        def delete_category_dialog(self, record):
            title = category_delete_confirmation(record)
            dialog = Gtk.MessageDialog(
                transient_for=self, flags=Gtk.DialogFlags.MODAL,
                message_type=Gtk.MessageType.QUESTION, buttons=Gtk.ButtonsType.NONE,
                text=title)
            dialog.add_button('Cancel', Gtk.ResponseType.CANCEL)
            dialog.add_button('Delete', Gtk.ResponseType.YES)
            dialog.set_default_response(Gtk.ResponseType.CANCEL)
            response = dialog.run()
            dialog.destroy()
            if response == Gtk.ResponseType.YES:
                payload = category_action_payload('Delete', record)
                if payload is not None:
                    self.reply_prompt_menu_action(payload)

        def reply_prompt_menu_action(self, value):
            if not self.pending:
                return
            if self.action_restore is None:
                self.remember_action_selection()
            if self.current < self.worker_current:
                step = self.history.prepare(self.current, self.request)
                self.queued_prompt_action = {
                    'index': self.current, 'signature': step['signature'],
                    'value': value,
                }
                self.start_worker(self.current)
                return
            self.repeat_rewind = 1
            conn, self.pending = self.pending, None
            self.reply(conn, value)

        def remember_action_selection(self, renamed=None, category=None):
            identity = self.action_identity
            index = self.current
            if category is not None:
                identity = ('category', category)
                index = 0
                if self.current != 0 and self.history.steps:
                    request = self.history.steps[0]['request']
                    args = request['arguments']
                    records = decode_category_edit_records(
                        args[args.index('-category-edit-records') + 1])
                    rows = [ ('category', record['category']) for record in
                            sorted(records, key=lambda record: record['row']) ]
                    self.action_restore = {'index': index, 'identity': identity,
                                           'rows': rows, 'renamed': renamed}
                    return
            rows_by_index = {row: ('category', record['category'])
                             for row, record in self.category_action_records_by_row.items()}
            rows_by_index.update({row: (record['kind'], record['id'])
                                  for row, record in self.prompt_edit_records_by_row.items()})
            self.action_restore = {'index': index, 'identity': identity,
                                   'rows': [rows_by_index[row] for row in sorted(rows_by_index)],
                                   'renamed': renamed}

        def edit_prompt_dialog(self, record):
            self.prompt_editor_dialog(record, create=False)

        def add_prompt_dialog(self, category_record, group_id=None):
            category = category_record['category']
            record = {
                'kind': 'new', 'id': '', 'category': category, 'name': '',
                'group_id': group_id,
                'targets': 'No', 'target_source': '-',
                'references': 'No', 'reference_source': '-', 'body': '',
                'overridden': False,
                'position': category_record['prompt_count'] + 1,
                'requires_user_input': 'No',
                'input_prompt_label': '',
                'input_placeholder': DEFAULT_INPUT_PLACEHOLDER,
                'input_placement': 'top', 'target_placement': 'top',
                'reference_placement': 'top', 'git_diff': 'No',
                'git_status': 'No', 'git_status_placement': 'bottom',
                'git_diff_placement': 'bottom',
                'target_format': 'default', 'reference_format': 'default',
                'input_format': 'default', 'git_diff_format': 'default',
                'git_status_format': 'default',
                'item_source': 'tree',
                'default_category': category, 'default_name': '',
                'default_targets': 'No', 'default_target_source': '-',
                'default_references': 'No', 'default_reference_source': '-',
                'default_body': '', 'default_requires_user_input': 'No',
                'default_input_prompt_label': '',
                'default_input_placeholder': DEFAULT_INPUT_PLACEHOLDER,
                'default_input_placement': 'top',
                'default_target_placement': 'top', 'default_reference_placement': 'top',
                'default_git_diff': 'No', 'default_git_status': 'No',
                'default_git_status_placement': 'bottom',
                'default_git_diff_placement': 'bottom',
                'default_item_source': 'tree',
                'default_target_format': 'default',
                'default_reference_format': 'default',
                'default_input_format': 'default',
                'default_git_diff_format': 'default',
                'default_git_status_format': 'default',
            }
            self.prompt_editor_dialog(record, create=True)

        def prompt_editor_dialog(self, record, create=False):
            prompt_name = clean_legacy_prompt_name(record['name'])
            dialog_title = (f"Add Prompt: {clean_legacy_category_name(record['category'])}"
                            if create else f"Edit Prompt: {prompt_name}")
            dialog = Gtk.Dialog(title=dialog_title,
                                transient_for=self, flags=Gtk.DialogFlags.MODAL)
            dialog.set_default_size(1100, 760)
            dialog.set_resizable(True)
            dialog.add_button('Cancel', Gtk.ResponseType.CANCEL)
            dialog.add_button('Save', Gtk.ResponseType.OK)

            content = dialog.get_content_area()
            content.set_border_width(12)
            content.set_spacing(8)
            content.set_vexpand(True)
            content.set_hexpand(True)
            dialog_body = Gtk.ScrolledWindow()
            dialog_body.set_policy(Gtk.PolicyType.AUTOMATIC, Gtk.PolicyType.AUTOMATIC)
            dialog_body.set_hexpand(True)
            dialog_body.set_vexpand(True)
            content.pack_start(dialog_body, True, True, 0)
            grid = Gtk.Grid(column_spacing=10, row_spacing=6)
            grid.set_hexpand(True)
            grid.set_row_spacing(10)
            dialog_body.add(grid)

            def attach_form_row(label_text, widget, row):
                line = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
                label = Gtk.Label(label=label_text, xalign=0)
                label.set_size_request(220, -1)
                label.set_halign(Gtk.Align.START)
                line.pack_start(label, False, False, 0)
                widget.set_hexpand(True)
                line.pack_start(widget, True, True, 0)
                grid.attach(line, 0, row, 2, 1)
                return line

            details_grid = Gtk.Grid(column_spacing=10, row_spacing=6)
            details_grid.set_hexpand(True)
            name_entry = Gtk.Entry()
            name_entry.set_text(prompt_name)
            name_label = Gtk.Label(label='Prompt Name:', xalign=0)
            name_label.set_halign(Gtk.Align.START)
            name_label.set_size_request(110, -1)
            details_grid.attach(name_label, 0, 0, 1, 1)
            name_entry.set_hexpand(True)
            details_grid.attach(name_entry, 1, 0, 1, 1)

            category_combo = Gtk.ComboBoxText.new_with_entry()
            for category in self.prompt_edit_categories:
                category_combo.append_text(category)
            category_entry = category_combo.get_child()
            category_entry.set_text(record['category'])
            if create:
                category_entry.set_editable(False)
                category_combo.set_sensitive(False)
            category_label = Gtk.Label(label='Category:', xalign=0)
            category_label.set_halign(Gtk.Align.START)
            category_label.set_size_request(80, -1)
            details_grid.attach(category_label, 2, 0, 1, 1)
            category_combo.set_hexpand(True)
            details_grid.attach(category_combo, 3, 0, 1, 1)
            group_combo = Gtk.ComboBoxText()
            details_grid.attach(Gtk.Label(label='Group:', xalign=0), 4, 0, 1, 1)
            details_grid.attach(group_combo, 5, 0, 1, 1)

            def refresh_group_choices(_entry=None):
                category = category_entry.get_text().strip()
                group_combo.remove_all()
                group_combo.append('-', 'None (Ungrouped)')
                for identity, name in groups_for_category(self.groups, category):
                    group_combo.append(identity, name)
                selected = record.get('group_id') or self.group_members.get(record['id'], '-')
                if category != record['category'] or not group_combo.set_active_id(selected):
                    group_combo.set_active_id('-')

            category_entry.connect('changed', refresh_group_choices)
            refresh_group_choices()
            grid.attach(details_grid, 0, 0, 2, 1)

            targets_check = Gtk.CheckButton(label='Target')
            targets_check.set_active(record['targets'] == 'Yes')
            placement_options = ('bottom', 'top')
            placement_labels = ('Bottom (Append)', 'Top (Prepend)')
            references_check = Gtk.CheckButton(label='Reference')
            references_check.set_active(record['references'] == 'Yes')
            git_diff_check = Gtk.CheckButton(label='Git Diff')
            git_diff_check.set_active(record.get('git_diff', 'No') == 'Yes')
            git_status_check = Gtk.CheckButton(label='Git Status')
            saved_standalone_status, saved_companion_status = git_status_setting_parts(
                record.get('git_status', 'No'))
            preserve_companion_status = saved_companion_status and git_diff_check.get_active()
            git_status_check.set_active(saved_standalone_status or preserve_companion_status)

            def companion_status_active():
                return (preserve_companion_status and git_diff_check.get_active()
                        and git_status_check.get_active())

            def get_git_status_setting():
                companion = companion_status_active()
                return git_status_setting(git_status_check.get_active() and not companion,
                                          companion)

            input_required = Gtk.CheckButton(label='User Input')
            input_required.set_active(record['requires_user_input'] == 'Yes')
            per_target_input = Gtk.CheckButton(label='Per-Target Input')
            per_target_input.set_active(record.get('per_target_user_input', 'No') != 'No')

            settings_grid = Gtk.Grid(column_spacing=10, row_spacing=8)
            option_groups = {}
            option_frames = {}
            for key, check in (('target', targets_check), ('reference', references_check),
                               ('input', input_required), ('git_diff', git_diff_check),
                               ('git_status', git_status_check)):
                frame = Gtk.Frame()
                frame.set_shadow_type(Gtk.ShadowType.IN)
                frame.set_label_widget(check)
                group = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
                group.set_border_width(8)
                frame.add(group)
                option_groups[key] = group
                option_frames[key] = frame
            for column, key in enumerate(('target', 'reference', 'input')):
                settings_grid.attach(option_frames[key], column, 0, 1, 1)
            settings_grid.attach(option_frames['git_diff'], 0, 1, 1, 1)
            settings_grid.attach(option_frames['git_status'], 1, 1, 1, 1)

            format_controls = {}

            def add_content_format_control(section, record_key, enabled):
                row = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=3)
                row.pack_start(Gtk.Label(label='Content format:', xalign=0), False, False, 0)
                selector = Gtk.ComboBoxText()
                for value, title in CONTENT_FORMAT_OPTIONS:
                    selector.append(value, title)
                saved = record.get(record_key, 'default')
                selector.set_active_id(saved if saved in dict(CONTENT_FORMAT_OPTIONS)
                                       else 'default')
                selector.set_sensitive(enabled.get_active())
                row.pack_start(selector, False, False, 0)
                option_groups[section].pack_start(row, False, False, 0)
                format_controls[record_key] = selector
                enabled.connect('toggled', lambda check, control=selector:
                                control.set_sensitive(check.get_active()))

            for section, key, enabled in (
                    ('target', 'target_format', targets_check),
                    ('reference', 'reference_format', references_check),
                    ('input', 'input_format', input_required),
                    ('git_diff', 'git_diff_format', git_diff_check),
                    ('git_status', 'git_status_format', git_status_check)):
                add_content_format_control(section, key, enabled)

            input_label_entry = Gtk.Entry()
            saved_input_label = record.get('input_prompt_label', '')
            if saved_input_label == DEFAULT_INPUT_PROMPT_LABEL:
                saved_input_label = ''
            input_label_entry.set_text(saved_input_label)
            input_label_entry.set_width_chars(36)
            input_label_entry.set_placeholder_text('e.g. Enter your destination...')
            input_label_entry.set_tooltip_text(
                'Shown when this prompt asks for User Input and used in its assembled heading.')
            input_label_row = Gtk.Box(
                orientation=Gtk.Orientation.VERTICAL, spacing=4)
            input_label_title = Gtk.Label(label='User Input Label:', xalign=0)
            input_label_title.set_halign(Gtk.Align.START)
            input_label_row.pack_start(input_label_title, False, False, 0)
            input_label_row.pack_start(input_label_entry, False, False, 0)
            option_groups['input'].pack_start(input_label_row, False, False, 0)
            input_mode_row = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
            input_mode_row.pack_start(Gtk.Label(label='User Input Mode:', xalign=0), False, False, 0)
            input_mode_combo = Gtk.ComboBoxText()
            for mode_id, mode_label in (('manual', 'Manual'), ('source', 'Source'),
                                        ('source_manual', 'Source + Manual')):
                input_mode_combo.append(mode_id, mode_label)
            input_mode_combo.set_active_id(record.get('input_mode', 'manual'))
            input_mode_row.pack_start(input_mode_combo, False, False, 0)
            option_groups['input'].pack_start(input_mode_row, False, False, 0)
            mapping_row = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
            mapping_row.set_margin_start(20)
            mapping_row.pack_start(Gtk.Label(label='Mapping Operator:', xalign=0), False, False, 0)
            mapping_combo = Gtk.ComboBoxText()
            for operator_id, operator_label in prompt_assembly.MAPPING_OPERATORS.items():
                mapping_combo.append(operator_id, operator_label)
            mapping_combo.set_active_id(record.get('mapping_operator', 'arrow'))
            mapping_row.pack_start(mapping_combo, False, False, 0)
            per_target_reference = Gtk.CheckButton(label='Per-Target Reference')
            per_target_reference.set_active(record.get('reference_per_target', 'No') != 'No')
            reference_mapping_row = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
            reference_mapping_row.set_margin_start(20)
            reference_mapping_row.pack_start(Gtk.Label(label='Mapping Operator:', xalign=0), False, False, 0)
            reference_mapping_combo = Gtk.ComboBoxText()
            for operator_id, operator_label in prompt_assembly.MAPPING_OPERATORS.items():
                reference_mapping_combo.append(operator_id, operator_label)
            reference_mapping_combo.set_active_id(record.get('reference_mapping_operator', 'arrow'))
            reference_mapping_row.pack_start(reference_mapping_combo, False, False, 0)
            connect_per_target_controls(references_check, targets_check,
                                        per_target_reference, reference_mapping_row)
            input_placeholder_entry = Gtk.Entry()
            input_placeholder_entry.set_text(record['input_placeholder'])
            input_placeholder_row = Gtk.Box(
                orientation=Gtk.Orientation.VERTICAL, spacing=4)
            input_placeholder_row.pack_start(
                Gtk.Label(label='Input Placeholder Token:', xalign=0), False, False, 0)
            input_placeholder_row.pack_start(input_placeholder_entry, False, False, 0)
            input_label_entry.set_sensitive(input_required.get_active())
            input_placeholder_entry.set_sensitive(input_required.get_active())
            input_placeholder_row.set_no_show_all(True)
            input_placeholder_row.set_visible(input_required.get_active())
            input_required.connect(
                'toggled',
                lambda check: (input_label_entry.set_sensitive(check.get_active()),
                               input_placeholder_entry.set_sensitive(check.get_active()),
                               input_placeholder_row.set_visible(check.get_active())))

            saved_item_source = record.get('item_source', 'tree')
            target_item_source_combo = attach_item_source(
                option_groups['target'], Gtk, 0, 'Target Source:', targets_check,
                saved_item_source, row=0)
            reference_item_source_combo = attach_item_source(
                option_groups['reference'], Gtk, 0, 'Reference Source:', references_check,
                record.get('reference_item_source', saved_item_source), row=0)
            input_item_source_combo = attach_item_source(
                option_groups['input'], Gtk, 0, 'User Input Source:', input_required,
                record.get('input_item_source', 'tree'), row=0)
            option_groups['input'].reorder_child(input_mode_row, 1)
            option_groups['input'].reorder_child(input_item_source_combo.get_parent(), 2)
            option_groups['input'].reorder_child(input_label_row, 3)

            def update_input_mode_controls(*_args):
                enabled = input_required.get_active()
                input_mode_combo.set_sensitive(enabled)
                input_item_source_combo.get_parent().set_sensitive(
                    enabled and input_mode_combo.get_active_id() != 'manual')

            input_required.connect('toggled', update_input_mode_controls)
            input_mode_combo.connect('changed', update_input_mode_controls)
            update_input_mode_controls()
            connect_per_target_controls(input_required, targets_check,
                                        per_target_input, mapping_row)

            def add_role_label(group_key, title, placeholder, value, enabled):
                entry = Gtk.Entry()
                entry.set_width_chars(36)
                entry.set_placeholder_text(placeholder)
                entry.set_text(value or '')
                entry.set_sensitive(enabled)
                row = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
                row.pack_start(Gtk.Label(label=title, xalign=0), False, False, 0)
                row.pack_start(entry, False, False, 0)
                option_groups[group_key].pack_start(row, False, False, 0)
                return entry

            target_label_entry = add_role_label(
                'target', 'Target Label:', 'e.g. Target file...',
                record.get('target_label', ''), targets_check.get_active())
            reference_label_entry = add_role_label(
                'reference', 'Reference Label:', 'e.g. Reference file...',
                record.get('reference_label', ''), references_check.get_active())
            option_groups['reference'].pack_start(per_target_reference, False, False, 0)
            option_groups['reference'].pack_start(reference_mapping_row, False, False, 0)
            option_groups['input'].pack_start(input_placeholder_row, False, False, 0)
            option_groups['input'].pack_start(per_target_input, False, False, 0)
            option_groups['input'].pack_start(mapping_row, False, False, 0)
            targets_check.connect('toggled', lambda check: target_label_entry.set_sensitive(
                check.get_active()))
            references_check.connect('toggled', lambda check: reference_label_entry.set_sensitive(
                check.get_active()))

            body_panes = Gtk.Paned(orientation=Gtk.Orientation.HORIZONTAL)
            body_panes.set_wide_handle(True)
            body_panes.set_hexpand(True)
            body_panes.set_vexpand(True)
            body_view = Gtk.TextView()
            body_view.set_wrap_mode(Gtk.WrapMode.WORD_CHAR)
            body_view.get_buffer().set_text(record['body'])
            body_scroller = Gtk.ScrolledWindow()
            body_scroller.set_policy(Gtk.PolicyType.AUTOMATIC, Gtk.PolicyType.AUTOMATIC)
            body_scroller.set_min_content_height(300)
            body_scroller.add(body_view)
            body_column = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=5)
            body_column.pack_start(Gtk.Label(label='Prompt Body', xalign=0), False, False, 0)
            placement_controls = {}

            def add_placement_control(key, label, token, saved_value, group_key,
                                      active=True):
                card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=3)
                title = Gtk.Label(label=label, xalign=0)
                card.pack_start(title, False, False, 0)
                selector = Gtk.ComboBoxText()
                for option in placement_labels:
                    selector.append_text(option)
                if saved_value not in placement_options:
                    saved_value = 'bottom'
                selector.set_active(placement_options.index(saved_value))
                selector.set_sensitive(active)
                card.pack_start(selector, False, False, 0)
                status = Gtk.Label(xalign=0)
                status.set_line_wrap(True)
                status.set_max_width_chars(34)
                card.pack_start(status, False, False, 0)
                option_groups[group_key].pack_start(card, False, False, 0)
                placement_controls[key] = (selector, status, token)

            add_placement_control(
                'input_placement', 'User Input Fallback Placement',
                record.get('input_placeholder') or DEFAULT_INPUT_PLACEHOLDER,
                record.get('input_placement', 'bottom'), 'input',
                active=input_required.get_active())
            add_placement_control(
                'target_placement', 'Target Fallback Placement',
                prompt_assembly.TARGET_ITEMS_PLACEHOLDER,
                record.get('target_placement', 'bottom'), 'target',
                active=targets_check.get_active())
            add_placement_control(
                'reference_placement', 'Reference Fallback Placement',
                prompt_assembly.REFERENCE_ITEMS_PLACEHOLDER,
                record.get('reference_placement', 'bottom'), 'reference',
                active=references_check.get_active())
            add_placement_control(
                'git_diff_placement', 'Git Diff Fallback Placement',
                prompt_assembly.GIT_DIFF_PLACEHOLDER,
                record.get('git_diff_placement', 'bottom'), 'git_diff',
                active=git_diff_check.get_active())
            placement_controls['git_diff_placement'][0].set_tooltip_text(
                'Choose where Git Diff is placed when {{GIT_DIFF}} is omitted. '
                'Place the marker in Prompt Body to choose an explicit location.')
            add_placement_control(
                'git_status_placement', 'Git Status Fallback Placement',
                prompt_assembly.GIT_STATUS_PLACEHOLDER,
                record.get('git_status_placement', 'bottom'), 'git_status',
                active=git_status_check.get_active())
            body_column.pack_start(body_scroller, True, True, 0)
            preview_view = Gtk.TextView()
            preview_view.set_wrap_mode(Gtk.WrapMode.WORD_CHAR)
            preview_view.set_editable(False)
            preview_view.set_cursor_visible(False)
            preview_view.set_monospace(True)
            preview_scroller = Gtk.ScrolledWindow()
            preview_scroller.set_policy(Gtk.PolicyType.AUTOMATIC, Gtk.PolicyType.AUTOMATIC)
            preview_scroller.set_min_content_height(300)
            preview_scroller.add(preview_view)
            preview_column = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=5)
            preview_column.pack_start(Gtk.Label(label='Assembled Preview', xalign=0),
                                      False, False, 0)
            preview_column.pack_start(preview_scroller, True, True, 0)
            body_panes.pack1(body_column, True, False)
            token_toolbar = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=3)
            token_toolbar.set_margin_start(3)
            token_toolbar.set_margin_end(3)
            token_toolbar.set_spacing(2)
            token_toolbar.set_valign(Gtk.Align.CENTER)
            token_toolbar.set_tooltip_text('Insert a prompt token at the editor cursor')
            token_feature_checks = {
                DEFAULT_INPUT_PLACEHOLDER: input_required,
                prompt_assembly.TARGET_ITEMS_PLACEHOLDER: targets_check,
                prompt_assembly.REFERENCE_ITEMS_PLACEHOLDER: references_check,
                prompt_assembly.GIT_DIFF_PLACEHOLDER: git_diff_check,
            }
            token_buttons = {}
            for short_label, token, accessible_label in PROMPT_TOKEN_SPECS:
                button = Gtk.Button(label=short_label)
                button.set_relief(Gtk.ReliefStyle.NONE)
                button.set_size_request(0, 24)
                button.set_halign(Gtk.Align.CENTER)
                button.set_margin_start(1)
                button.set_margin_end(1)
                button.set_margin_top(1)
                button.set_margin_bottom(1)
                tooltip_token = (f'configured token (default {token})'
                                 if token == DEFAULT_INPUT_PLACEHOLDER else token)
                button.set_tooltip_text(accessible_label)
                button.get_accessible().set_name(short_label + ' — ' + accessible_label)
                token_buttons[token] = button
                feature_check = token_feature_checks.get(token)
                enabled = (feature_check.get_active() if feature_check is not None else
                           git_status_check.get_active())
                button.set_sensitive(bool(enabled))
                button.connect(
                    'clicked',
                    lambda _button, marker=token: insert_prompt_token(
                        body_view.get_buffer(), prompt_token_value(
                            marker, input_placeholder_entry.get_text())))
                token_toolbar.pack_start(button, False, False, 0)
            def refresh_token_button_sensitivity(*_args):
                for token, feature_check in token_feature_checks.items():
                    enabled = feature_check.get_active()
                    token_buttons[token].set_sensitive(bool(enabled))
                token_buttons[prompt_assembly.GIT_STATUS_PLACEHOLDER].set_sensitive(
                    git_status_check.get_active())

            for feature_check in (input_required, targets_check, references_check,
                                  git_diff_check, git_status_check):
                feature_check.connect('toggled', refresh_token_button_sensitivity)
            preview_side = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=3)
            preview_side.pack_start(token_toolbar, False, False, 0)
            preview_side.pack_start(preview_column, True, True, 0)
            body_panes.pack2(preview_side, True, False)
            grid.attach(settings_grid, 0, 1, 2, 1)
            body_panes.set_size_request(-1, 330)
            grid.attach(body_panes, 0, 2, 2, 1)

            order_grid = Gtk.Grid(column_spacing=10, row_spacing=6)
            order_combo, order_position = attach_prompt_order_controls(
                order_grid, Gtk, record.get('position', 1), row=0,
                initial_mode='Last' if create else 'Position')
            order_grid.set_valign(Gtk.Align.CENTER)
            dialog.get_action_area().pack_start(order_grid, True, True, 8)

            def refresh_edit_preview(*_args):
                context = {
                    'targets': 'Yes' if targets_check.get_active() else 'No',
                    'target_source': '-',
                    'references': 'Yes' if references_check.get_active() else 'No',
                    'reference_source': '-',
                    'requires_user_input': 'Yes' if input_required.get_active() else 'No',
                    'input_mode': input_mode_combo.get_active_id(),
                    'mapping_operator': mapping_combo.get_active_id() or 'arrow',
                    'reference_per_target': 'Yes' if per_target_reference.get_active() and targets_check.get_active() and references_check.get_active() else 'No',
                    'reference_mapping_operator': reference_mapping_combo.get_active_id() or 'arrow',
                    'per_target_user_input': ('Yes' if per_target_input.get_active() and
                                              targets_check.get_active() and input_required.get_active() else 'No'),
                    'input_prompt_label': input_label_entry.get_text(),
                    'input_placeholder': input_placeholder_entry.get_text(),
                    'target_label': target_label_entry.get_text(),
                    'reference_label': reference_label_entry.get_text(),
                    'git_diff': 'Yes' if git_diff_check.get_active() else 'No',
                    'git_status': 'Yes' if git_status_check.get_active() else 'No',
                    **{key: selector.get_active_id() or 'default'
                       for key, selector in format_controls.items()},
                    'git_diff_placement': placement_options[
                        placement_controls['git_diff_placement'][0].get_active()]
                        if placement_controls['git_diff_placement'][0].get_active() >= 0
                        else 'bottom',
                    'git_status_companion': companion_status_active(),
                }
                body_buffer = body_view.get_buffer()
                body_text = body_buffer.get_text(
                    body_buffer.get_start_iter(), body_buffer.get_end_iter(), True)
                active_components = {
                    'input_placement': input_required.get_active(),
                    'target_placement': targets_check.get_active(),
                    'reference_placement': references_check.get_active(),
                    'git_diff_placement': git_diff_check.get_active(),
                    'git_status_placement': (git_status_check.get_active() and
                                             not companion_status_active()),
                }
                for key, (selector, status, token) in placement_controls.items():
                    if selector.get_active() >= 0:
                        context[key] = placement_options[selector.get_active()]
                    if key == 'git_diff_placement':
                        update_fallback_selector(
                            body_text, token, active_components[key], selector, status)
                    else:
                        if key == 'git_status_placement':
                            status_token = token in body_text
                            diff_token = prompt_assembly.GIT_DIFF_PLACEHOLDER in body_text
                            companion_status = companion_status_active()
                            paired_at_diff = bool(
                                companion_status and
                                diff_token and not status_token)
                            paired_at_status = bool(
                                companion_status and
                                status_token and not diff_token)
                            if companion_status:
                                selector.set_sensitive(False)
                                status.set_text('Placed with Git Diff')
                                status.set_sensitive(True)
                            else:
                                update_fallback_selector(
                                    body_text, token, active_components[key], selector, status)
                            context[key] = placement_options[selector.get_active()]
                        else:
                            input_token = input_placeholder_entry.get_text() or DEFAULT_INPUT_PLACEHOLDER
                            if DEFAULT_INPUT_PLACEHOLDER in body_text:
                                input_token = DEFAULT_INPUT_PLACEHOLDER
                            update_fallback_selector(
                                body_text,
                                input_token if key == 'input_placement' else token,
                                active_components[key], selector, status)
                _guidance_text, assembled_text = prompt_assembly.sample_assembly(
                    body_text, context)
                preview_view.get_buffer().set_text(assembled_text)

            body_view.get_buffer().connect('changed', refresh_edit_preview)
            def confirm_edit_on_ctrl_enter(_view, event):
                if (event.state & Gdk.ModifierType.CONTROL_MASK and
                        event.keyval in (Gdk.KEY_Return, Gdk.KEY_KP_Enter)):
                    dialog.response(Gtk.ResponseType.OK)
                    return True
                return False

            body_view.connect('key-press-event', confirm_edit_on_ctrl_enter)
            preview_view.connect('key-press-event', confirm_edit_on_ctrl_enter)
            for widget in (targets_check, references_check, git_diff_check,
                           git_status_check,
                           input_required, per_target_input, per_target_reference, input_label_entry, input_placeholder_entry,
                           target_label_entry, reference_label_entry):
                widget.connect('changed' if isinstance(widget, (Gtk.ComboBox, Gtk.Entry))
                               else 'toggled', refresh_edit_preview)
            for selector, _status, _token in placement_controls.values():
                selector.connect('changed', refresh_edit_preview)
            for selector in format_controls.values():
                selector.connect('changed', refresh_edit_preview)
            input_mode_combo.connect('changed', refresh_edit_preview)
            mapping_combo.connect('changed', refresh_edit_preview)
            reference_mapping_combo.connect('changed', refresh_edit_preview)

            error_label = Gtk.Label(xalign=0)
            error_label.set_line_wrap(True)
            grid.attach(error_label, 0, 3, 2, 1)
            dialog.show_all()
            order_position.set_sensitive(order_combo.get_active_text() == 'Position')
            refresh_edit_preview()
            if create:
                def focus_prompt_name():
                    name_entry.grab_focus()
                    return False
                GLib.idle_add(focus_prompt_name)
            while True:
                response = dialog.run()
                if response != Gtk.ResponseType.OK:
                    dialog.destroy()
                    return

                name_value = clean_legacy_prompt_name(name_entry.get_text().strip())
                category_value = category_entry.get_text().strip()
                if not name_value or '\n' in name_value:
                    error_label.set_text('Prompt Name must be non-empty and fit on one line.')
                    continue
                if not category_value or '\n' in category_value:
                    error_label.set_text('Category must be non-empty and fit on one line.')
                    continue
                buffer = body_view.get_buffer()
                body_value = buffer.get_text(buffer.get_start_iter(), buffer.get_end_iter(), True)
                input_label_value = input_label_entry.get_text()
                input_placeholder_value = (input_placeholder_entry.get_text() or
                                           DEFAULT_INPUT_PLACEHOLDER)
                input_placement = placement_controls['input_placement'][0]
                target_placement = placement_controls['target_placement'][0]
                reference_placement = placement_controls['reference_placement'][0]
                git_status_placement = placement_controls['git_status_placement'][0]
                git_diff_placement = placement_controls['git_diff_placement'][0]
                input_placement_value = (placement_options[input_placement.get_active()]
                                         if input_placement.get_active() >= 0 else 'bottom')
                if (prompt_assembly.needs_placeholder_warning(
                        body_value, input_required.get_active(), input_placeholder_value) and
                        not self.confirm_missing_placeholder(
                            input_placeholder_value, input_label_value,
                            input_placement_value)):
                    continue
                fields = [record['kind'], record['id'],
                          base64.b64encode(category_value.encode()).decode('ascii'),
                          base64.b64encode(name_value.encode()).decode('ascii'),
                          'Yes' if targets_check.get_active() else 'No',
                          '-',
                          'Yes' if references_check.get_active() else 'No',
                          '-',
                          base64.b64encode(body_value.encode()).decode('ascii') or '-',
                          'Save',
                          order_combo.get_active_text(), str(order_position.get_value_as_int()),
                          'Yes' if input_required.get_active() else 'No',
                          base64.b64encode(input_label_value.encode()).decode('ascii') or '-',
                          base64.b64encode(input_placeholder_value.encode()).decode('ascii'),
                          input_placement_value,
                          placement_options[target_placement.get_active()]
                          if target_placement.get_active() >= 0 else 'bottom',
                          placement_options[reference_placement.get_active()]
                          if reference_placement.get_active() >= 0 else 'bottom']
                fields.append('Yes' if git_diff_check.get_active() else 'No')
                fields.append(get_git_status_setting())
                fields.append(placement_options[git_status_placement.get_active()]
                              if git_status_placement.get_active() >= 0 else 'bottom')
                fields.append(target_item_source_combo.get_active_id())
                fields.append(placement_options[git_diff_placement.get_active()]
                              if git_diff_placement.get_active() >= 0 else 'bottom')
                fields.append(reference_item_source_combo.get_active_id())
                fields.extend((target_label_entry.get_text(), reference_label_entry.get_text()))
                fields.extend(format_controls[key].get_active_id() or 'default'
                              for key in ('target_format', 'reference_format', 'input_format',
                                          'git_diff_format', 'git_status_format'))
                if create:
                    value = prompt_creation_action_payload([
                        category_value, name_value,
                        'Yes' if targets_check.get_active() else 'No',
                        '-',
                        'Yes' if references_check.get_active() else 'No',
                        '-',
                        body_value, order_combo.get_active_text(),
                        order_position.get_value_as_int(),
                        'Yes' if input_required.get_active() else 'No',
                        input_label_value, input_placeholder_value,
                        input_placement_value,
                        placement_options[target_placement.get_active()]
                        if target_placement.get_active() >= 0 else 'top',
                        placement_options[reference_placement.get_active()]
                        if reference_placement.get_active() >= 0 else 'top',
                        'Yes' if git_diff_check.get_active() else 'No',
                        get_git_status_setting(),
                        placement_options[git_status_placement.get_active()]
                        if git_status_placement.get_active() >= 0 else 'bottom',
                        target_item_source_combo.get_active_id(),
                        placement_options[placement_controls[
                            'git_diff_placement'][0].get_active()]
                        if placement_controls['git_diff_placement'][0].get_active() >= 0
                        else 'bottom',
                        reference_item_source_combo.get_active_id(),
                        target_label_entry.get_text(), reference_label_entry.get_text(),
                        *(format_controls[key].get_active_id() or 'default'
                          for key in ('target_format', 'reference_format', 'input_format',
                                      'git_diff_format', 'git_status_format')),
                        input_mode_combo.get_active_id(), input_item_source_combo.get_active_id(),
                    ])
                    self.repeat_rewind = 1
                else:
                    fields.extend((input_mode_combo.get_active_id(),
                                   input_item_source_combo.get_active_id()))
                    value = prompt_edit_action_payload(fields)
                    self.repeat_rewind = 2 if category_value != record['category'] else 1
                value += '\t' + (group_combo.get_active_id() or '-')
                value += '\t' + ('Yes' if per_target_input.get_active() and
                                  targets_check.get_active() and input_required.get_active() else 'No')
                value += '\t' + (mapping_combo.get_active_id() or 'arrow')
                value += '\t' + ('Yes' if per_target_reference.get_active() and targets_check.get_active() and references_check.get_active() else 'No')
                value += '\t' + (reference_mapping_combo.get_active_id() or 'arrow')
                dialog.destroy()
                if self.pending:
                    if create or category_value != record['category']:
                        self.remember_action_selection(category=record['category'])
                    else:
                        self.remember_action_selection()
                    conn, self.pending = self.pending, None
                    self.reply(conn, value)
                return

        def update_selection_summary(self):
            if not getattr(self, 'multi', False):
                self.selection_label.set_text(('Selections: ' + self.final_summary)
                                               if self.final_summary else '')
                self.done_button.set_label('Select')
                self.done_button.set_sensitive(True)
                return
            values = self.multi_selection.values()
            prefix = (self.group_info + ' — ') if self.group_info else ''
            error = self.multi_selection.validation_error()
            self.selection_label.set_text(
                f'{prefix}Selected: {len(values)} entit' +
                ('y' if len(values) == 1 else 'ies') +
                (f' — {error}' if error else ''))
            self.update_selection_panel()
            self.done_button.set_label('Done')
            # Keep Done focusable even when the count is invalid so Enter can
            # produce the validation message without leaving this stage.
            self.done_button.set_sensitive(True)

        def update_selection_panel(self):
            for child in self.selection_list.get_children():
                self.selection_list.remove(child)
            values = self.multi_selection.panel_items()
            self.selection_empty.set_visible(not values)
            for item in values:
                label = Gtk.Label(label=item, xalign=0)
                label.set_line_wrap(True)
                label.set_max_width_chars(28)
                row = Gtk.ListBoxRow()
                row.add(label)
                self.selection_list.add(row)
                row.show_all()

        def accept(self):
            if not self.pending:
                return
            if self.multi:
                error = self.multi_selection.validation_error()
                if error:
                    self.selection_label.set_text(self.selection_label.get_text() + ' — ' + error)
                    return
                value = self.multi_selection.values()
                stored_value = (value if self.choice_item_ids is not None else
                                sorted(self.multi_selection.selected))
                self.commit_choice(stored_value, '\n'.join(value))
                return
            value = self.selected_value()
            if value is None:
                return
            if self.title == 'Prompts:' and value == 'Add Category':
                self.add_category_dialog()
                return
            self.commit_choice(value, value)

        def accept_single(self):
            """Commit a non-file action row in a mixed multi-select menu."""
            if not self.pending:
                return
            value = self.selected_value()
            if value is None:
                return
            self.commit_choice(value, value)

        def commit_choice(self, stored_value, reply_value):
            index = self.current
            previous = self.history.prepare(index, self.request)['value']
            self.history.choose(index, self.request, stored_value)
            if index < self.worker_current:
                if previous == stored_value:
                    next_index = index + 1
                    if next_index < len(self.history.steps):
                        next_step = self.history.steps[next_index]
                        self.display_menu(next_index, next_step['request'], next_step)
                    else:
                        self.start_worker(next_index)
                else:
                    self.start_worker(index + 1)
                return
            if index != self.worker_current or not self.pending:
                return
            conn, self.pending = self.pending, None
            self.reply(conn, reply_value)

        def back(self):
            if self.pending and self.current > 0:
                index = self.current - 1
                if index < len(self.history.steps):
                    step = self.history.steps[index]
                    self.display_menu(index, step['request'], step)

        def forward(self):
            if not self.pending or self.title == 'Generate prompt:':
                return
            # Moving forward can choose the highlighted item, but final output
            # always requires a separate explicit confirmation.
            if not self.multi:
                self.accept()

        def update_buttons(self):
            self.back_button.set_sensitive(self.current > 0)
            self.forward_button.set_sensitive(self.current + 1 < len(self.history.steps))

        def key_pressed(self, _widget, event):
            if (self.multi and self.view.has_focus() and
                    event.state & Gdk.ModifierType.CONTROL_MASK and
                    event.keyval in (Gdk.KEY_Return, Gdk.KEY_KP_Enter)):
                key = 'Ctrl+Return' if event.keyval == Gdk.KEY_Return else 'Ctrl+KP_Enter'
                action = multi_key_action(
                    key, self.view.has_focus(), self.done_button.has_focus())
                if action == 'confirm':
                    self.accept()
                    return True
            if event.state & Gdk.ModifierType.CONTROL_MASK and self.entry.has_focus():
                if event.keyval in (Gdk.KEY_b, Gdk.KEY_f):
                    offset = -1 if event.keyval == Gdk.KEY_b else 1
                    position = max(0, self.entry.get_position() + offset)
                    self.entry.set_position(position)
                    return True
            if event.state & (Gdk.ModifierType.CONTROL_MASK | Gdk.ModifierType.MOD1_MASK):
                return False
            if self.multi and self.done_button.has_focus():
                if event.keyval == Gdk.KEY_Left:
                    self.view.grab_focus()
                    return True
                if event.keyval == Gdk.KEY_Right:
                    return True
            if event.keyval == Gdk.KEY_Left:
                self.back(); return True
            if event.keyval == Gdk.KEY_Right:
                if self.multi and self.view.has_focus():
                    model, row = self.view.get_selection().get_selected()
                    row_index = int(model[row][1]) if row else None
                    if row:
                        highlighted_item = (str(model[row][6])
                                            if self.choice_item_ids is not None else
                                            int(model[row][1]))
                    else:
                        highlighted_item = None
                    if (row_index is not None and row_index >= self.multi_start and
                            multi_right_moves_to_done(
                                highlighted_item, self.multi_selection.last_selected)):
                        self.multi_done_revealed = True
                        self.done_button.show()
                        self.done_action.show()
                        self.main_pane.queue_resize()
                        self.queue_resize()
                        self.present()
                        while Gtk.events_pending():
                            Gtk.main_iteration_do(False)
                        self.done_button.grab_focus()
                        return True
                self.forward(); return True
            if event.keyval == Gdk.KEY_Escape:
                if self.current > 0:
                    self.back()
                else:
                    self.close_window()
                return True
            if event.keyval in (Gdk.KEY_Return, Gdk.KEY_KP_Enter):
                if self.multi:
                    model, row = self.view.get_selection().get_selected()
                    if row is not None and int(model[row][1]) < self.multi_start:
                        self.accept_single()
                        return True
                    action = multi_key_action(
                        'Return' if event.keyval == Gdk.KEY_Return else 'KP_Enter',
                        self.view.has_focus(), self.done_button.has_focus())
                    if action == 'confirm':
                        self.accept()
                        return True
                    if action == 'toggle':
                        self.toggle_current()
                        return True
                    return False
                else:
                    self.accept()
                return True
            if event.keyval == Gdk.KEY_space and self.multi and self.done_button.has_focus():
                self.accept()
                return True
            if event.keyval in (Gdk.KEY_Up, Gdk.KEY_Down):
                model, row = self.view.get_selection().get_selected()
                if len(model):
                    index = model.get_path(row).get_indices()[0] if row else 0
                    direction = 1 if event.keyval == Gdk.KEY_Down else -1
                    index = wrapped_index(index, len(model), direction)
                    path = Gtk.TreePath.new_from_indices([index])
                    self.view.set_cursor(path)
                    self.view.scroll_to_cell(path, None, False, 0, 0)
                return True
            return False

        def close_window(self, *_args):
            if not self.closing:
                self.closing = True
                self.stop_worker()
                self.server.close()
                self.tempdir.cleanup()
                self.destroy()
                Gtk.main_quit()
            return False

    PickerWindow()
    Gtk.main()


if __name__ == '__main__':
    if len(sys.argv) > 1 and sys.argv[1] == '--menu-stream':
        sys.exit(menu_stream_client())
    if len(sys.argv) > 1 and sys.argv[1] == '--menu':
        sys.exit(menu_client(sys.argv[2:]))
    run_window(sys.argv[1])
