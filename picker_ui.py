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
import uuid

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import source_catalog
import prompt_assembly

DEFAULT_INPUT_PROMPT_LABEL = prompt_assembly.DEFAULT_INPUT_PROMPT_LABEL
DEFAULT_INPUT_PLACEHOLDER = prompt_assembly.DEFAULT_INPUT_PLACEHOLDER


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
        source_catalog_json = reply.get('source_catalog_json', '') if status == 0 else ''
        source_catalog_diagnostics = reply.get('source_catalog_diagnostics', '') if status == 0 else ''
        output.write(str(status).encode() + b'\0' + value.encode('utf-8') + b'\0' +
                     source_catalog_json.encode('utf-8') + b'\0' +
                     source_catalog_diagnostics.encode('utf-8') + b'\0')
        output.flush()


def append_prompt_edit_record_fields(values):
    """Decode a packed set of raw edit records from the Bash worker."""
    if len(values) not in (19, 25, 27, 31):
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
        }
        if len(values) == 27:
            (record['requires_user_input'], record['input_prompt_label'],
             record['input_placeholder'], record['default_requires_user_input'],
             record['default_input_prompt_label'], record['default_input_placeholder'],
             record['input_placement'], record['default_input_placement']) = values[19:27]
            record.update(target_placement='bottom', default_target_placement='bottom',
                          source_placement='bottom', default_source_placement='bottom')
        elif len(values) == 31:
            (record['requires_user_input'], record['input_prompt_label'],
             record['input_placeholder'], record['default_requires_user_input'],
             record['default_input_prompt_label'], record['default_input_placeholder'],
             record['input_placement'], record['default_input_placement'],
             record['target_placement'], record['default_target_placement'],
             record['source_placement'], record['default_source_placement']) = values[19:31]
        elif len(values) == 25:
            (record['requires_user_input'], record['input_prompt_label'],
             record['input_placeholder'], record['default_requires_user_input'],
             record['default_input_prompt_label'], record['default_input_placeholder']) = values[19:25]
            record.update(input_placement='bottom', default_input_placement='bottom')
            record.update(target_placement='bottom', default_target_placement='bottom',
                          source_placement='bottom', default_source_placement='bottom')
        else:
            record.update(
                requires_user_input='No', input_prompt_label=DEFAULT_INPUT_PROMPT_LABEL,
                input_placeholder=DEFAULT_INPUT_PLACEHOLDER,
                default_requires_user_input='No',
                default_input_prompt_label=DEFAULT_INPUT_PROMPT_LABEL,
                default_input_placeholder=DEFAULT_INPUT_PLACEHOLDER,
                input_placement='bottom', default_input_placement='bottom')
            record.update(target_placement='bottom', default_target_placement='bottom',
                          source_placement='bottom', default_source_placement='bottom')
        if (record['requires_user_input'] not in ('Yes', 'No') or
                record['default_requires_user_input'] not in ('Yes', 'No') or
                record['input_placement'] not in ('bottom', 'top') or
                record['default_input_placement'] not in ('bottom', 'top') or
                record['target_placement'] not in ('bottom', 'top') or
                record['default_target_placement'] not in ('bottom', 'top') or
                record['source_placement'] not in ('bottom', 'top') or
                record['default_source_placement'] not in ('bottom', 'top')):
            return None
        return record
    except (ValueError, IndexError):
        return None


def decode_prompt_edit_records(records_text):
    """Decode packed edit rows, retaining support for the original row format."""
    version = records_text[:3]
    if version not in ('v1:', 'v2:', 'v3:', 'v4:'):
        return [record for record in
                (decode_prompt_edit_record(line) for line in records_text.splitlines())
                if record]
    try:
        fields = base64.b64decode(records_text[3:].encode('ascii'), validate=True).decode(
            'utf-8').split('\0')
    except (ValueError, UnicodeDecodeError):
        return []
    if fields and fields[-1] == '':
        fields.pop()
    width = {'v1:': 19, 'v2:': 25, 'v3:': 27, 'v4:': 31}[version]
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
    source_placement = values[9] if len(values) > 9 and values[9] in ('bottom', 'top') else 'top'
    if (targets not in ('Yes', 'No') or references not in ('Yes', 'No') or
            requires_input not in ('Yes', 'No')):
        return None
    return {
        'targets': targets, 'target_source': target_source,
        'references': references, 'reference_source': reference_source,
        'requires_user_input': requires_input,
        'input_prompt_label': label, 'input_placeholder': token,
        'input_placement': placement, 'target_placement': target_placement,
        'source_placement': source_placement,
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
        return 'No files selected' if not self.selected else ''

    def display(self, index):
        marker = '✓  ' if self.item_ids[index] in self.selected else '□  '
        return marker + self.items[index]

    def identity(self, index):
        return self.item_ids[index] if 0 <= index < len(self.item_ids) else None

    def validation_error(self):
        count = len(self.selected)
        if count < self.minimum:
            return f"Select at least {self.minimum} file{'s' if self.minimum != 1 else ''}."
        if self.maximum is not None and count > self.maximum:
            return f"Select no more than {self.maximum} file{'s' if self.maximum != 1 else ''}."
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


def decode_prompt_edit_record(record):
    """Decode one shell-provided prompt descriptor for the Edit dialog."""
    fields = record.split('\t')
    if len(fields) not in (18, 19, 25, 27, 31):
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
        }
        if len(fields) == 31:
            (decoded_record['requires_user_input'], decoded_record['input_prompt_label'],
             decoded_record['input_placeholder'], decoded_record['default_requires_user_input'],
             decoded_record['default_input_prompt_label'],
             decoded_record['default_input_placeholder'], decoded_record['input_placement'],
             decoded_record['default_input_placement'], decoded_record['target_placement'],
             decoded_record['default_target_placement'], decoded_record['source_placement'],
             decoded_record['default_source_placement']) = fields[19:31]
        elif len(fields) == 27:
            (decoded_record['requires_user_input'], decoded_record['input_prompt_label'],
             decoded_record['input_placeholder'], decoded_record['default_requires_user_input'],
             decoded_record['default_input_prompt_label'],
             decoded_record['default_input_placeholder'], decoded_record['input_placement'],
             decoded_record['default_input_placement']) = fields[19:27]
            decoded_record.update(target_placement='bottom', default_target_placement='bottom',
                                  source_placement='bottom', default_source_placement='bottom')
        elif len(fields) == 25:
            (decoded_record['requires_user_input'], decoded_record['input_prompt_label'],
             decoded_record['input_placeholder'], decoded_record['default_requires_user_input'],
             decoded_record['default_input_prompt_label'],
             decoded_record['default_input_placeholder']) = fields[19:25]
            decoded_record.update(input_placement='bottom', default_input_placement='bottom')
            decoded_record.update(target_placement='bottom', default_target_placement='bottom',
                                  source_placement='bottom', default_source_placement='bottom')
        else:
            decoded_record.update(
                requires_user_input='No', input_prompt_label=DEFAULT_INPUT_PROMPT_LABEL,
                input_placeholder=DEFAULT_INPUT_PLACEHOLDER,
                default_requires_user_input='No',
                default_input_prompt_label=DEFAULT_INPUT_PROMPT_LABEL,
                default_input_placeholder=DEFAULT_INPUT_PLACEHOLDER,
                input_placement='bottom', default_input_placement='bottom')
            decoded_record.update(target_placement='bottom', default_target_placement='bottom',
                                  source_placement='bottom', default_source_placement='bottom')
        if (decoded_record['requires_user_input'] not in ('Yes', 'No') or
                decoded_record['default_requires_user_input'] not in ('Yes', 'No') or
                decoded_record['input_placement'] not in ('bottom', 'top') or
                decoded_record['default_input_placement'] not in ('bottom', 'top') or
                decoded_record['target_placement'] not in ('bottom', 'top') or
                decoded_record['default_target_placement'] not in ('bottom', 'top') or
                decoded_record['source_placement'] not in ('bottom', 'top') or
                decoded_record['default_source_placement'] not in ('bottom', 'top')):
            return None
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
    """Decode one shell-provided category descriptor for category actions."""
    fields = record.split('\t')
    if len(fields) != 5:
        return None
    try:
        category = base64.b64decode(fields[1].encode('ascii'), validate=True).decode('utf-8')
        position, custom_count, builtin_count = (int(value) for value in fields[2:])
        if not category or position < 1 or custom_count < 0 or builtin_count < 0:
            return None
        return {
            'row': int(fields[0]), 'category': category, 'position': position,
            'custom_count': custom_count, 'builtin_count': builtin_count,
        }
    except (ValueError, UnicodeDecodeError):
        return None


def decode_category_edit_records(records_text):
    """Decode category controls from one packed block or legacy TSV rows."""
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
    if not fields or len(fields) % 5:
        return []
    records = []
    for offset in range(0, len(fields), 5):
        try:
            row, category, position, custom_count, builtin_count = fields[offset:offset + 5]
            decoded = {
                'row': int(row), 'category': category, 'position': int(position),
                'custom_count': int(custom_count), 'builtin_count': int(builtin_count),
            }
            if (category and decoded['position'] > 0 and decoded['custom_count'] >= 0 and
                    decoded['builtin_count'] >= 0):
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


def category_delete_confirmation(record):
    """Describe the prompt data affected by deleting a category."""
    custom_count = record['custom_count']
    builtin_count = record['builtin_count']
    count = custom_count + builtin_count
    if not count:
        return f'Delete empty category “{clean_legacy_category_name(record["category"])}”?'
    details = []
    if custom_count:
        custom_plural = 's' if custom_count != 1 else ''
        details.append(f'{custom_count} custom prompt{custom_plural} will be permanently deleted')
    if builtin_count:
        builtin_plural = 's' if builtin_count != 1 else ''
        details.append(f'{builtin_count} built-in prompt{builtin_plural} will be permanently deleted')
    prompt_plural = 's' if count != 1 else ''
    return (f'Delete category “{clean_legacy_category_name(record["category"])}”? '
            f'It contains {count} prompt{prompt_plural}. ' + '; '.join(details) + '.')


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
    category, name, targets, target_source, references, reference_source, body, mode, position, requires_input, input_label, input_placeholder, input_placement, target_placement, source_placement = fields
    encoded = (base64.b64encode(category.encode()).decode('ascii'),
               base64.b64encode(name.encode()).decode('ascii'), targets, target_source,
               references, reference_source,
               base64.b64encode(body.encode()).decode('ascii') or '-', mode, str(position),
               requires_input, base64.b64encode(input_label.encode()).decode('ascii'),
               base64.b64encode(input_placeholder.encode()).decode('ascii'),
               input_placement, target_placement, source_placement)
    return '\x1cCREATE_PROMPT\x1c' + '\t'.join(encoded)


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
    """Show the current list position separately from the saved prompt name."""
    return f'{position}. {clean_legacy_prompt_name(record["name"])}'


def prompt_delete_confirmation(record):
    """Return the named confirmation text and button for a prompt row."""
    if record['kind'] == 'custom':
        return (f'Delete custom prompt “{record["name"]}” permanently?', 'Delete')
    return (f'Delete built-in prompt “{record["name"]}” permanently?', 'Delete')


def delete_prompt_action_payload(record, response, affirmative_response):
    """Create a stable-ID delete action only after explicit confirmation."""
    if response != affirmative_response:
        return None
    if record.get('kind') not in ('custom', 'builtin') or not record.get('id'):
        return None
    return '\x1cDELETE\x1c' + record['kind'] + '\t' + record['id']


def source_management_root(arguments):
    """Decode the selected inventory root attached to the root action menu."""
    if '-source-management-root' not in arguments:
        return None
    index = arguments.index('-source-management-root') + 1
    if index >= len(arguments):
        return None
    try:
        root = base64.b64decode(arguments[index], validate=True).decode('utf-8')
    except (ValueError, UnicodeDecodeError):
        return None
    return root if root else None


def source_form_entry(display_name, path, parser_type, content_path,
                      allowed_roles, source_id=None):
    """Build the v1 manifest object represented by the source form."""
    parser_options = ({'contentPath': content_path.strip()}
                      if parser_type == source_catalog.PARSER_MARKDOWN_SECTION_TABLE else {})
    return {
        'id': source_id or 'source-' + uuid.uuid4().hex,
        'path': path.strip(),
        'displayName': display_name.strip(),
        'parser': {'type': parser_type, 'options': parser_options},
        'allowedRoles': [role for role in ('target', 'reference')
                         if role in allowed_roles],
    }


def source_parser_choices(current_type):
    """Return editor choices and a supported active parser type."""
    choices = tuple((parser_type, parser_type)
                    for parser_type in source_catalog.SUPPORTED_PARSER_TYPES)
    active_type = (current_type if current_type in source_catalog.SUPPORTED_PARSER_TYPES
                   else source_catalog.PARSER_FILEPATH_INVENTORY)
    return choices, active_type


def source_management_row(record):
    """Format one management row without using its label as its identity."""
    roles = record.get('allowedRoles', [])
    if not isinstance(roles, list) or any(not isinstance(role, str) for role in roles):
        roles = []
    role_text = ', '.join(roles) or 'none'
    name = str(record.get('displayName') or 'Unnamed source')
    if record.get('kind') == 'builtin':
        name = '[Built-in] ' + name
    return (record.get('identity', ''), name, str(record.get('path', '')),
            str(record.get('parserType', '')), role_text,
            str(record.get('status', '')),
            bool(record.get('editable')))


def run_window(script):
    import gi
    gi.require_version('Gtk', '3.0')
    gi.require_version('Gdk', '3.0')
    from gi.repository import Gdk, GLib, Gtk

    class PickerWindow(Gtk.Window):
        def __init__(self):
            super().__init__(title='Prompt Picker')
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
            self.inventory_roots64 = ''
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
            self.model = Gtk.ListStore(str, int, str, str, str, str, str, str)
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
            edit_renderer = Gtk.CellRendererText()
            edit_renderer.set_property('foreground', '#3465a4')
            edit_renderer.set_padding(5, 2)
            self.edit_column = Gtk.TreeViewColumn('', edit_renderer, text=2)
            self.edit_column.set_sizing(Gtk.TreeViewColumnSizing.FIXED)
            self.edit_column.set_fixed_width(68)
            self.view.append_column(self.edit_column)
            delete_renderer = Gtk.CellRendererText()
            delete_renderer.set_property('foreground', '#a40000')
            delete_renderer.set_padding(5, 2)
            self.delete_column = Gtk.TreeViewColumn('', delete_renderer, text=3)
            self.delete_column.set_sizing(Gtk.TreeViewColumnSizing.FIXED)
            self.delete_column.set_fixed_width(82)
            self.view.append_column(self.delete_column)
            self.view.connect('key-press-event', self.key_pressed)
            self.view.connect('button-press-event', self.prompt_action_button_press)
            self.view.connect('button-release-event', self.prompt_action_button_release)
            self.view.connect('row-activated', self.row_activated)
            scroller = Gtk.ScrolledWindow()
            scroller.add(self.view)
            self.selection_panel = Gtk.Frame(label='Selected files')
            self.selection_panel.set_size_request(200, -1)
            self.selection_list = Gtk.ListBox()
            self.selection_list.set_selection_mode(Gtk.SelectionMode.NONE)
            self.selection_list.set_can_focus(False)
            selection_scroller = Gtk.ScrolledWindow()
            selection_scroller.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
            selection_scroller.add(self.selection_list)
            self.selection_empty = Gtk.Label(label='No files selected', xalign=0)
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
            buttons = Gtk.ButtonBox()
            buttons.set_layout(Gtk.ButtonBoxStyle.END)
            self.back_button = Gtk.Button(label='Back')
            self.back_button.connect('clicked', lambda *_: self.back())
            self.forward_button = Gtk.Button(label='Forward')
            self.forward_button.connect('clicked', lambda *_: self.forward())
            self.sources_button = Gtk.Button(label='Manage Sources…')
            self.sources_button.connect('clicked', self.manage_project_sources)
            self.sources_button.hide()
            cancel = Gtk.Button(label='Cancel')
            cancel.connect('clicked', self.close_window)
            self.toggle_button = Gtk.Button(label='Toggle file')
            self.toggle_button.connect('clicked', lambda *_: self.toggle_current())
            self.done_button = Gtk.Button(label='Select')
            self.done_button.set_can_focus(True)
            self.done_button.set_can_default(True)
            self.done_button.connect('clicked', lambda *_: self.accept())
            self.done_action.pack_start(self.done_button, False, False, 0)
            for button in (self.back_button, self.forward_button,
                           self.sources_button, cancel, self.toggle_button):
                buttons.add(button)
            box.pack_start(buttons, False, False, 0)
            threading.Thread(target=self.serve, daemon=True).start()
            self.show_all()
            self.selection_panel.hide()
            self.done_button.hide()
            self.entry.grab_focus()
            self.start_worker(0)

        def start_worker(self, target):
            self.stop_worker()
            self.generation += 1
            self.target = target
            self.requests = 0
            self.worker_current = -1
            self.worker_request = None
            self.pending = None
            environment = os.environ.copy()
            environment.update(PICKER_WORKER='1', PICKER_SOCKET=self.socket_path,
                               PICKER_GENERATION=str(self.generation))
            if self.inventory_roots64:
                environment['PICKER_CACHED_INVENTORIES64'] = self.inventory_roots64
            else:
                environment.pop('PICKER_CACHED_INVENTORIES64', None)
            self.process = subprocess.Popen(['bash', script], env=environment,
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
                GLib.idle_add(self.receive_menu, conn, request)
            except (OSError, ValueError):
                conn.close()

        def reply(self, conn, value, include_source_catalog=False):
            try:
                response = {'value': value}
                if include_source_catalog and self.source_management_root:
                    catalog = source_catalog.load_source_catalog(self.source_management_root)
                    response['source_catalog_json'] = json.dumps(
                        catalog.to_dict(), ensure_ascii=False, separators=(',', ':'))
                    response['source_catalog_diagnostics'] = '\n'.join(catalog.diagnostics)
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
                for key in ('input_placement', 'target_placement', 'source_placement')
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
                            ('input_placement', 'target_placement', 'source_placement'),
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
                guidance = Gtk.Label(xalign=0)
                guidance.set_line_wrap(True)
                guidance.set_selectable(True)
                content.pack_start(guidance, False, False, 0)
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
                     'Input Fallback:'),
                    ('target_placement', None, 'targets',
                     'Target Fallback:'),
                    ('source_placement', None, 'references',
                     'Source Fallback:'),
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
                             prompt_assembly.TARGET_REFERENCES_PLACEHOLDER
                             if placement_key == 'target_placement' else
                             prompt_assembly.SOURCE_REFERENCES_PLACEHOLDER)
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
                    notes, assembled = prompt_assembly.sample_assembly(
                        body, active_context)
                    guidance.set_text(notes)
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
                        f"{selected_placements['source_placement']}:{encoded_body}")
                self.commit_choice(value, value)
            return False

        def confirm_missing_placeholder(self, token, label, placement='bottom'):
            fallback = 'prepended at the top' if placement == 'top' else 'appended at the bottom'
            warning = Gtk.MessageDialog(
                transient_for=self, flags=Gtk.DialogFlags.MODAL,
                message_type=Gtk.MessageType.WARNING, buttons=Gtk.ButtonsType.NONE,
                text=(f'The placeholder {token!r} is missing from the prompt body. '
                      f'Runtime text will be {fallback} under “{label}”. Continue?'))
            warning.add_button('Edit Body', Gtk.ResponseType.CANCEL)
            warning.add_button('Continue', Gtk.ResponseType.OK)
            warning.set_default_response(Gtk.ResponseType.CANCEL)
            response = warning.run()
            warning.destroy()
            return response == Gtk.ResponseType.OK

        def receive_menu(self, conn, request):
            if self.closing or request['generation'] != str(self.generation):
                conn.close()
                return False
            if self.repeat_rewind:
                index = max(0, self.requests - self.repeat_rewind)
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
            self.source_management_root = source_management_root(args)
            if self.source_management_root and self.title == 'Select File or Action:':
                self.sources_button.show()
                if not self.inventory_roots64:
                    selected_inventory = os.fsencode(os.path.join(
                        self.source_management_root, 'FILEPATH.md')) + b'\0'
                    self.inventory_roots64 = base64.b64encode(
                        selected_inventory).decode('ascii')
            else:
                self.sources_button.hide()
            if '-inventory-roots' in args:
                roots_index = args.index('-inventory-roots') + 1
                if roots_index < len(args):
                    try:
                        base64.b64decode(args[roots_index].encode('ascii'),
                                         validate=True).decode('utf-8')
                        self.inventory_roots64 = args[roots_index]
                    except (ValueError, UnicodeDecodeError):
                        pass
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
            if '-prompt-edit-records' in args:
                records_index = args.index('-prompt-edit-records') + 1
                records_text = args[records_index] if records_index < len(args) else ''
                parsed_records = [record for record in
                                  decode_prompt_edit_records(records_text)
                                  if (record['kind'] in ('custom', 'builtin') and record['id'] and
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
            show_prompt_actions = bool(self.prompt_action_rows or
                                       self.category_action_records_by_row)
            self.add_prompt_column.set_visible(bool(self.category_action_records_by_row))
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
            self.populate(prior_value)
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
                if row is not None:
                    preferred = (str(model[row][6]) if self.choice_item_ids is not None else
                                 menu_row_value(
                                     self.request['items'], int(model[row][1]),
                                     by_index=self.by_index, multi=self.multi))
            text = self.entry.get_text().casefold()
            self.model.clear()
            match_row = None
            for index, item in enumerate(self.request['items']):
                if not matches_filter(item, text, self.fuzzy):
                    continue
                has_prompt_actions = (index in self.prompt_action_rows or
                                      index in self.category_action_records_by_row)
                record = self.prompt_edit_records_by_row.get(index)
                category_record = self.category_action_records_by_row.get(index)
                display = (self.multi_selection.display(index)
                           if self.multi and index >= self.multi_start else item)
                if not self.multi and has_prompt_actions and record:
                    display = prompt_display_label(index + 1, record)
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
                ])
                value = str(index) if self.by_index else item
                identity = (self.choice_item_ids[index] if self.choice_item_ids is not None
                            else index if self.multi else value)
                if preferred == identity:
                    match_row = row
            self.view.columns_autosize()
            selection = self.view.get_selection()
            if match_row is not None:
                selection.select_iter(match_row)
            elif len(self.model):
                selection.select_path(Gtk.TreePath.new_from_indices([0]))

        def filter_changed(self, _entry):
            if hasattr(self, 'request') and self.pending:
                self.populate()

        def selected_value(self):
            model, row = self.view.get_selection().get_selected()
            if row is not None:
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
            elif column == self.edit_column:
                action = 'Edit'
            elif column == self.delete_column:
                action = 'Delete'
            else:
                return None
            model_iter = self.model.get_iter(path)
            kind, prompt_id = self.model[model_iter][4], self.model[model_iter][5]
            if action == 'Add Prompt' and kind != 'category':
                return None
            identity = (kind, prompt_id)
            if (not kind or not prompt_id or
                    (identity not in self.prompt_edit_records and
                     not (kind == 'category' and prompt_id in self.category_action_records))):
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
            if identity[0] == 'category':
                record = self.category_action_records.get(identity[1])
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
            if action == 'Edit' and record:
                self.edit_prompt_dialog(record)
                return
            if action == 'Delete':
                if record and record.get('kind') in ('custom', 'builtin') and record.get('id'):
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

        def edit_prompt_dialog(self, record):
            self.prompt_editor_dialog(record, create=False)

        def add_prompt_dialog(self, category_record):
            category = category_record['category']
            record = {
                'kind': 'new', 'id': '', 'category': category, 'name': '',
                'targets': 'No', 'target_source': 'FILEPATH.md',
                'references': 'No', 'reference_source': 'FILEPATH.md', 'body': '',
                'overridden': False,
                'position': category_record['custom_count'] +
                            category_record['builtin_count'] + 1,
                'requires_user_input': 'No',
                'input_prompt_label': DEFAULT_INPUT_PROMPT_LABEL,
                'input_placeholder': DEFAULT_INPUT_PLACEHOLDER,
                'input_placement': 'top', 'target_placement': 'top',
                'source_placement': 'top',
                'default_category': category, 'default_name': '',
                'default_targets': 'No', 'default_target_source': 'FILEPATH.md',
                'default_references': 'No', 'default_reference_source': 'FILEPATH.md',
                'default_body': '', 'default_requires_user_input': 'No',
                'default_input_prompt_label': DEFAULT_INPUT_PROMPT_LABEL,
                'default_input_placeholder': DEFAULT_INPUT_PLACEHOLDER,
                'default_input_placement': 'top',
                'default_target_placement': 'top', 'default_source_placement': 'top',
            }
            self.prompt_editor_dialog(record, create=True)

        def prompt_editor_dialog(self, record, create=False):
            prompt_name = clean_legacy_prompt_name(record['name'])
            dialog_title = (f"Add Prompt: {clean_legacy_category_name(record['category'])}"
                            if create else f"Edit Prompt: {prompt_name}")
            dialog = Gtk.Dialog(title=dialog_title,
                                transient_for=self, flags=Gtk.DialogFlags.MODAL)
            dialog.set_default_size(1180, 900)
            dialog.set_resizable(True)
            dialog.add_button('Cancel', Gtk.ResponseType.CANCEL)
            if record['kind'] == 'builtin' and record['overridden']:
                dialog.add_button('Reset to Default', Gtk.ResponseType.APPLY)
            dialog.add_button('Save', Gtk.ResponseType.OK)

            content = dialog.get_content_area()
            content.set_border_width(12)
            content.set_spacing(8)
            grid = Gtk.Grid(column_spacing=10, row_spacing=8)
            grid.set_hexpand(True)
            grid.set_vexpand(True)
            content.pack_start(grid, True, True, 0)

            name_entry = Gtk.Entry()
            name_entry.set_text(prompt_name)
            grid.attach(Gtk.Label(label='Prompt Name:', xalign=0), 0, 0, 1, 1)
            grid.attach(name_entry, 1, 0, 1, 1)

            category_combo = Gtk.ComboBoxText.new_with_entry()
            for category in self.prompt_edit_categories:
                category_combo.append_text(category)
            category_entry = category_combo.get_child()
            category_entry.set_text(record['category'])
            if create:
                category_entry.set_editable(False)
                category_combo.set_sensitive(False)
            grid.attach(Gtk.Label(label='Category:', xalign=0), 0, 1, 1, 1)
            grid.attach(category_combo, 1, 1, 1, 1)

            source_options = ('FILEPATH.md', 'Theory_Guide_Sections.md', 'Both')
            targets_check = Gtk.CheckButton(label='Has Targets?')
            targets_check.set_active(record['targets'] == 'Yes')
            target_source = Gtk.ComboBoxText()
            for option in source_options:
                target_source.append_text(option)
            target_source.set_active(source_options.index(record['target_source'])
                                     if record['target_source'] in source_options else 0)
            target_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
            target_row.pack_start(targets_check, False, False, 0)
            target_row.pack_start(target_source, True, True, 0)
            grid.attach(Gtk.Label(label='Targets:', xalign=0), 0, 2, 1, 1)
            grid.attach(target_row, 1, 2, 1, 1)
            target_source.set_sensitive(targets_check.get_active())
            targets_check.connect('toggled',
                                  lambda check: target_source.set_sensitive(check.get_active()))

            placement_options = ('bottom', 'top')
            placement_labels = ('Bottom (Append)', 'Top (Prepend)')
            references_check = Gtk.CheckButton(label='Has References?')
            references_check.set_active(record['references'] == 'Yes')
            reference_source = Gtk.ComboBoxText()
            for option in source_options:
                reference_source.append_text(option)
            reference_source.set_active(source_options.index(record['reference_source'])
                                        if record['reference_source'] in source_options else 0)
            reference_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
            reference_row.pack_start(references_check, False, False, 0)
            reference_row.pack_start(reference_source, True, True, 0)
            grid.attach(Gtk.Label(label='References:', xalign=0), 0, 4, 1, 1)
            grid.attach(reference_row, 1, 4, 1, 1)
            reference_source.set_sensitive(references_check.get_active())
            references_check.connect('toggled',
                                     lambda check: reference_source.set_sensitive(check.get_active()))

            input_required = Gtk.CheckButton(label='Requires custom text input at runtime?')
            input_required.set_active(record['requires_user_input'] == 'Yes')
            grid.attach(input_required, 1, 6, 1, 1)
            input_label_entry = Gtk.Entry()
            input_label_entry.set_text(record['input_prompt_label'])
            grid.attach(Gtk.Label(label='Input Dialog Title / Prompt Label:', xalign=0),
                        0, 7, 1, 1)
            grid.attach(input_label_entry, 1, 7, 1, 1)
            input_placeholder_entry = Gtk.Entry()
            input_placeholder_entry.set_text(record['input_placeholder'])
            grid.attach(Gtk.Label(label='Input Placeholder Token:', xalign=0), 0, 8, 1, 1)
            grid.attach(input_placeholder_entry, 1, 8, 1, 1)
            input_label_entry.set_sensitive(input_required.get_active())
            input_placeholder_entry.set_sensitive(input_required.get_active())
            input_required.connect(
                'toggled',
                lambda check: (input_label_entry.set_sensitive(check.get_active()),
                               input_placeholder_entry.set_sensitive(check.get_active())))

            preview_guidance = Gtk.Label(xalign=0)
            preview_guidance.set_line_wrap(True)
            preview_guidance.set_selectable(True)
            grid.attach(preview_guidance, 0, 10, 2, 1)

            body_panes = Gtk.Paned(orientation=Gtk.Orientation.HORIZONTAL)
            body_panes.set_wide_handle(True)
            body_panes.set_hexpand(True)
            body_panes.set_vexpand(True)
            placement_bar = Gtk.Box(
                orientation=Gtk.Orientation.HORIZONTAL, spacing=12)
            body_view = Gtk.TextView()
            body_view.set_wrap_mode(Gtk.WrapMode.WORD_CHAR)
            body_view.get_buffer().set_text(record['body'])
            body_scroller = Gtk.ScrolledWindow()
            body_scroller.set_policy(Gtk.PolicyType.AUTOMATIC, Gtk.PolicyType.AUTOMATIC)
            body_scroller.add(body_view)
            body_column = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=5)
            body_column.pack_start(Gtk.Label(label='Prompt Body', xalign=0), False, False, 0)
            placement_controls = {}

            def add_placement_control(key, label, token, saved_value):
                row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
                row.pack_start(Gtk.Label(label=label, xalign=0), False, False, 0)
                selector = Gtk.ComboBoxText()
                for option in placement_labels:
                    selector.append_text(option)
                if saved_value not in placement_options:
                    saved_value = 'bottom'
                selector.set_active(placement_options.index(saved_value))
                row.pack_start(selector, False, False, 0)
                status = Gtk.Label(xalign=0)
                status.set_line_wrap(True)
                status.set_max_width_chars(16)
                row.pack_start(status, False, False, 0)
                placement_bar.pack_start(row, False, False, 0)
                placement_controls[key] = (selector, status, token)

            add_placement_control(
                'input_placement', 'Runtime Input Fallback Placement:',
                record.get('input_placeholder') or DEFAULT_INPUT_PLACEHOLDER,
                record.get('input_placement', 'bottom'))
            add_placement_control(
                'target_placement', 'Target References Fallback Placement:',
                prompt_assembly.TARGET_REFERENCES_PLACEHOLDER,
                record.get('target_placement', 'bottom'))
            add_placement_control(
                'source_placement', 'Source References Fallback Placement:',
                prompt_assembly.SOURCE_REFERENCES_PLACEHOLDER,
                record.get('source_placement', 'bottom'))
            body_column.pack_start(body_scroller, True, True, 0)
            preview_view = Gtk.TextView()
            preview_view.set_wrap_mode(Gtk.WrapMode.WORD_CHAR)
            preview_view.set_editable(False)
            preview_view.set_cursor_visible(False)
            preview_view.set_monospace(True)
            preview_scroller = Gtk.ScrolledWindow()
            preview_scroller.set_policy(Gtk.PolicyType.AUTOMATIC, Gtk.PolicyType.AUTOMATIC)
            preview_scroller.add(preview_view)
            preview_column = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=5)
            preview_column.pack_start(Gtk.Label(label='Assembled Preview', xalign=0),
                                      False, False, 0)
            preview_column.pack_start(preview_scroller, True, True, 0)
            body_panes.pack1(body_column, True, False)
            body_panes.pack2(preview_column, True, False)
            grid.attach(placement_bar, 0, 11, 2, 1)
            grid.attach(body_panes, 0, 12, 2, 1)

            order_combo, order_position = attach_prompt_order_controls(
                grid, Gtk, record.get('position', 1), row=13,
                initial_mode='Last' if create else 'Position')

            def refresh_edit_preview(*_args):
                context = {
                    'targets': 'Yes' if targets_check.get_active() else 'No',
                    'target_source': (target_source.get_active_text()
                                      if targets_check.get_active() else '-'),
                    'references': 'Yes' if references_check.get_active() else 'No',
                    'reference_source': (reference_source.get_active_text()
                                        if references_check.get_active() else '-'),
                    'requires_user_input': 'Yes' if input_required.get_active() else 'No',
                    'input_prompt_label': input_label_entry.get_text(),
                    'input_placeholder': input_placeholder_entry.get_text(),
                }
                body_buffer = body_view.get_buffer()
                body_text = body_buffer.get_text(
                    body_buffer.get_start_iter(), body_buffer.get_end_iter(), True)
                active_components = {
                    'input_placement': input_required.get_active(),
                    'target_placement': targets_check.get_active(),
                    'source_placement': references_check.get_active(),
                }
                for key, (selector, status, token) in placement_controls.items():
                    if selector.get_active() >= 0:
                        context[key] = placement_options[selector.get_active()]
                    update_fallback_selector(
                        body_text, input_placeholder_entry.get_text() or DEFAULT_INPUT_PLACEHOLDER
                        if key == 'input_placement' else token,
                        active_components[key], selector, status)
                guidance_text, assembled_text = prompt_assembly.sample_assembly(
                    body_text, context)
                preview_guidance.set_text(guidance_text)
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
            for widget in (targets_check, target_source,
                           references_check, reference_source,
                           input_required, input_label_entry, input_placeholder_entry):
                widget.connect('changed' if isinstance(widget, (Gtk.ComboBox, Gtk.Entry))
                               else 'toggled', refresh_edit_preview)
            for selector, _status, _token in placement_controls.values():
                selector.connect('changed', refresh_edit_preview)

            error_label = Gtk.Label(xalign=0)
            error_label.set_line_wrap(True)
            content.pack_start(error_label, False, False, 0)
            reset_selected = False
            dialog.show_all()
            order_position.set_sensitive(order_combo.get_active_text() == 'Position')
            target_source.set_sensitive(targets_check.get_active())
            reference_source.set_sensitive(references_check.get_active())
            refresh_edit_preview()
            if create:
                def focus_prompt_name():
                    name_entry.grab_focus()
                    return False
                GLib.idle_add(focus_prompt_name)
            while True:
                response = dialog.run()
                if response == Gtk.ResponseType.APPLY:
                    name_entry.set_text(record['default_name'])
                    category_entry.set_text(record['default_category'])
                    targets_check.set_active(record['default_targets'] == 'Yes')
                    target_source.set_active(source_options.index(record['default_target_source'])
                                             if record['default_target_source'] in source_options else 0)
                    target_selector = placement_controls['target_placement'][0]
                    target_selector.set_active(placement_options.index(
                        record.get('default_target_placement', 'bottom')
                        if record.get('default_target_placement', 'bottom') in placement_options
                        else 'bottom'))
                    references_check.set_active(record['default_references'] == 'Yes')
                    reference_source.set_active(source_options.index(record['default_reference_source'])
                                                if record['default_reference_source'] in source_options else 0)
                    source_selector = placement_controls['source_placement'][0]
                    source_selector.set_active(placement_options.index(
                        record.get('default_source_placement', 'bottom')
                        if record.get('default_source_placement', 'bottom') in placement_options
                        else 'bottom'))
                    input_required.set_active(record['default_requires_user_input'] == 'Yes')
                    input_label_entry.set_text(record['default_input_prompt_label'])
                    input_placeholder_entry.set_text(record['default_input_placeholder'])
                    input_selector = placement_controls['input_placement'][0]
                    input_selector.set_active(placement_options.index(
                        record.get('default_input_placement', 'bottom')
                        if record.get('default_input_placement', 'bottom') in placement_options
                        else 'bottom'))
                    body_view.get_buffer().set_text(record['default_body'])
                    reset_selected = True
                    error_label.set_text('Defaults shown. Save to restore the default definition.')
                    continue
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
                input_label_value = (input_label_entry.get_text() or
                                     DEFAULT_INPUT_PROMPT_LABEL)
                input_placeholder_value = (input_placeholder_entry.get_text() or
                                           DEFAULT_INPUT_PLACEHOLDER)
                input_placement = placement_controls['input_placement'][0]
                target_placement = placement_controls['target_placement'][0]
                source_placement = placement_controls['source_placement'][0]
                input_placement_value = (placement_options[input_placement.get_active()]
                                         if input_placement.get_active() >= 0 else 'bottom')
                if (prompt_assembly.needs_placeholder_warning(
                        body_value, input_required.get_active(), input_placeholder_value) and
                        not self.confirm_missing_placeholder(
                            input_placeholder_value, input_label_value,
                            input_placement_value)):
                    continue
                reset_to_default = (reset_selected and
                                    name_value == record['default_name'] and
                                    category_value == record['default_category'] and
                                    targets_check.get_active() == (record['default_targets'] == 'Yes') and
                                    (target_source.get_active_text() if targets_check.get_active() else '-') == record['default_target_source'] and
                                    placement_options[target_placement.get_active()] == record.get('default_target_placement', 'bottom') and
                                    references_check.get_active() == (record['default_references'] == 'Yes') and
                                    (reference_source.get_active_text() if references_check.get_active() else '-') == record['default_reference_source'] and
                                    placement_options[source_placement.get_active()] == record.get('default_source_placement', 'bottom') and
                                    input_required.get_active() == (record['default_requires_user_input'] == 'Yes') and
                                    input_label_value == record['default_input_prompt_label'] and
                                    input_placeholder_value == record['default_input_placeholder'] and
                                    input_placement_value == record.get('default_input_placement', 'bottom') and
                                    body_value == record['default_body'])
                fields = [record['kind'], record['id'],
                          base64.b64encode(category_value.encode()).decode('ascii'),
                          base64.b64encode(name_value.encode()).decode('ascii'),
                          'Yes' if targets_check.get_active() else 'No',
                          target_source.get_active_text() if targets_check.get_active() else '-',
                          'Yes' if references_check.get_active() else 'No',
                          reference_source.get_active_text() if references_check.get_active() else '-',
                          base64.b64encode(body_value.encode()).decode('ascii') or '-',
                          'Reset' if reset_to_default else 'Save',
                          order_combo.get_active_text(), str(order_position.get_value_as_int()),
                          'Yes' if input_required.get_active() else 'No',
                          base64.b64encode(input_label_value.encode()).decode('ascii'),
                          base64.b64encode(input_placeholder_value.encode()).decode('ascii'),
                          input_placement_value,
                          placement_options[target_placement.get_active()]
                          if target_placement.get_active() >= 0 else 'bottom',
                          placement_options[source_placement.get_active()]
                          if source_placement.get_active() >= 0 else 'bottom']
                if create:
                    value = prompt_creation_action_payload([
                        category_value, name_value,
                        'Yes' if targets_check.get_active() else 'No',
                        target_source.get_active_text() if targets_check.get_active() else '-',
                        'Yes' if references_check.get_active() else 'No',
                        reference_source.get_active_text() if references_check.get_active() else '-',
                        body_value, order_combo.get_active_text(),
                        order_position.get_value_as_int(),
                        'Yes' if input_required.get_active() else 'No',
                        input_label_value, input_placeholder_value,
                        input_placement_value,
                        placement_options[target_placement.get_active()]
                        if target_placement.get_active() >= 0 else 'top',
                        placement_options[source_placement.get_active()]
                        if source_placement.get_active() >= 0 else 'top',
                    ])
                    self.repeat_rewind = 1
                else:
                    value = '\x1cEDIT\x1c' + '\t'.join(fields)
                    self.repeat_rewind = 2 if category_value != record['category'] else 1
                dialog.destroy()
                if self.pending:
                    conn, self.pending = self.pending, None
                    self.reply(conn, value)
                return

        def source_management_message(self, message, warning=True):
            dialog = Gtk.MessageDialog(
                transient_for=self, flags=Gtk.DialogFlags.MODAL,
                message_type=(Gtk.MessageType.WARNING if warning else Gtk.MessageType.INFO),
                buttons=Gtk.ButtonsType.OK, text=message)
            dialog.run()
            dialog.destroy()

        def source_form_dialog(self, root, record=None):
            is_edit = record is not None
            original = record.get('entry') if is_edit else None
            original = original if isinstance(original, dict) else {}
            parser = original.get('parser', {})
            parser = parser if isinstance(parser, dict) else {}
            options = parser.get('options', {})
            options = options if isinstance(options, dict) else {}
            roles = original.get('allowedRoles', [])
            roles = roles if isinstance(roles, list) else []

            dialog = Gtk.Dialog(
                title=('Edit Project Source' if is_edit else 'Add Project Source'),
                transient_for=self, flags=Gtk.DialogFlags.MODAL)
            dialog.set_default_size(680, 330)
            dialog.add_button('Cancel', Gtk.ResponseType.CANCEL)
            dialog.add_button('Save', Gtk.ResponseType.OK)
            content = dialog.get_content_area()
            content.set_border_width(12)
            content.set_spacing(8)
            grid = Gtk.Grid(column_spacing=10, row_spacing=8)
            grid.set_hexpand(True)
            content.pack_start(grid, True, True, 0)

            name_entry = Gtk.Entry()
            name_entry.set_text(str(original.get('displayName', '')))
            path_entry = Gtk.Entry()
            path_entry.set_text(str(original.get('path', '')))
            parser_combo = Gtk.ComboBoxText()
            parser_choices, active_parser_type = source_parser_choices(parser.get('type'))
            for parser_id, parser_label in parser_choices:
                parser_combo.append(parser_id, parser_label)
            parser_combo.set_active_id(active_parser_type)
            content_entry = Gtk.Entry()
            content_entry.set_text(str(options.get('contentPath', '')))
            target_check = Gtk.CheckButton(label='Target')
            reference_check = Gtk.CheckButton(label='Reference')
            target_check.set_active('target' in roles)
            reference_check.set_active('reference' in roles)
            error_label = Gtk.Label(xalign=0)
            error_label.set_line_wrap(True)

            grid.attach(Gtk.Label(label='Display Name:', xalign=0), 0, 0, 1, 1)
            grid.attach(name_entry, 1, 0, 1, 1)
            grid.attach(Gtk.Label(label='Root-relative Path:', xalign=0), 0, 1, 1, 1)
            grid.attach(path_entry, 1, 1, 1, 1)
            grid.attach(Gtk.Label(label='Parser Type:', xalign=0), 0, 2, 1, 1)
            grid.attach(parser_combo, 1, 2, 1, 1)
            grid.attach(Gtk.Label(label='Content Path:', xalign=0), 0, 3, 1, 1)
            grid.attach(content_entry, 1, 3, 1, 1)
            role_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=12)
            role_box.pack_start(target_check, False, False, 0)
            role_box.pack_start(reference_check, False, False, 0)
            grid.attach(Gtk.Label(label='Allowed Roles:', xalign=0), 0, 4, 1, 1)
            grid.attach(role_box, 1, 4, 1, 1)
            content.pack_start(error_label, False, False, 0)

            def update_content_path(*_args):
                section_parser = (parser_combo.get_active_id()
                                  == source_catalog.PARSER_MARKDOWN_SECTION_TABLE)
                content_entry.set_sensitive(section_parser)
                content_entry.set_placeholder_text(
                    'Required root-relative content file' if section_parser else
                    f'Only used by {source_catalog.PARSER_MARKDOWN_SECTION_TABLE}')

            parser_combo.connect('changed', update_content_path)
            dialog.show_all()
            update_content_path()
            while True:
                response = dialog.run()
                if response != Gtk.ResponseType.OK:
                    dialog.destroy()
                    return False
                selected_roles = []
                if target_check.get_active():
                    selected_roles.append('target')
                if reference_check.get_active():
                    selected_roles.append('reference')
                source_id = (record.get('id') if is_edit else None)
                entry = source_form_entry(
                    name_entry.get_text(), path_entry.get_text(),
                    parser_combo.get_active_id() or '', content_entry.get_text(),
                    selected_roles, source_id)
                try:
                    source_catalog.save_manifest_source(
                        root, entry, replacing_id=source_id if is_edit else None)
                except (OSError, ValueError) as error:
                    error_label.set_text(str(error))
                    continue
                dialog.destroy()
                return True

        def manage_project_sources(self, *_args):
            root = getattr(self, 'source_management_root', None)
            if not root:
                return
            try:
                records = source_catalog.source_management_records(root)
            except (OSError, ValueError) as error:
                self.source_management_message(str(error))
                return

            dialog = Gtk.Dialog(title='Manage Project Sources',
                                transient_for=self, flags=Gtk.DialogFlags.MODAL)
            dialog.set_default_size(1050, 520)
            dialog.add_button('Close', Gtk.ResponseType.CLOSE)
            add_button = dialog.add_button('Add Source', Gtk.ResponseType.APPLY)
            edit_button = dialog.add_button('Edit', Gtk.ResponseType.ACCEPT)
            remove_button = dialog.add_button('Remove', Gtk.ResponseType.REJECT)
            content = dialog.get_content_area()
            content.set_border_width(12)
            content.set_spacing(8)
            model = Gtk.ListStore(str, str, str, str, str, str, bool)
            view = Gtk.TreeView(model=model)
            view.set_headers_visible(True)
            for column_index, title in enumerate((
                    'Display Name', 'Root-relative Path', 'Parser Type',
                    'Allowed Roles', 'Status')):
                column = Gtk.TreeViewColumn(title, Gtk.CellRendererText(),
                                            text=column_index + 1)
                column.set_resizable(True)
                column.set_expand(column_index in (0, 1, 4))
                view.append_column(column)
            view.get_selection().set_mode(Gtk.SelectionMode.SINGLE)
            scroller = Gtk.ScrolledWindow()
            scroller.set_policy(Gtk.PolicyType.AUTOMATIC, Gtk.PolicyType.AUTOMATIC)
            scroller.add(view)
            content.pack_start(scroller, True, True, 0)
            hint = Gtk.Label(
                label='Built-in sources are protected. Add a source to make another '
                      'root-local inventory or section table available.', xalign=0)
            hint.set_line_wrap(True)
            content.pack_start(hint, False, False, 0)
            records_by_identity = {}
            sources_changed = False

            def populate(preferred=None):
                model.clear()
                records_by_identity.clear()
                for record in records:
                    row = source_management_row(record)
                    # Show a section content path alongside its index path.
                    path_text = row[2]
                    if record.get('contentPath'):
                        path_text += ' → ' + str(record['contentPath'])
                    model.append([row[0], row[1], path_text, row[3], row[4],
                                  row[5], row[6]])
                    records_by_identity[row[0]] = record
                if preferred in records_by_identity:
                    iterator = next((row for row in model
                                     if model[row][0] == preferred), None)
                    if iterator is not None:
                        view.get_selection().select_iter(iterator)

            def selected_record():
                _model, iterator = view.get_selection().get_selected()
                if iterator is None:
                    return None
                return records_by_identity.get(str(model[iterator][0]))

            def selection_changed(_selection):
                record = selected_record()
                editable = bool(record and record.get('editable'))
                edit_button.set_sensitive(editable)
                remove_button.set_sensitive(editable)

            view.get_selection().connect('changed', selection_changed)

            def refresh(preferred=None):
                nonlocal records
                records = source_catalog.source_management_records(root)
                populate(preferred)
                selection_changed(view.get_selection())

            populate()
            selection_changed(view.get_selection())
            dialog.show_all()
            selection_changed(view.get_selection())
            while True:
                response = dialog.run()
                if response == Gtk.ResponseType.APPLY:
                    if self.source_form_dialog(root):
                        sources_changed = True
                        try:
                            refresh()
                        except (OSError, ValueError) as error:
                            self.source_management_message(str(error))
                            break
                    continue
                if response == Gtk.ResponseType.ACCEPT:
                    record = selected_record()
                    if record and record.get('editable'):
                        if self.source_form_dialog(root, record):
                            sources_changed = True
                            try:
                                refresh(record.get('identity'))
                            except (OSError, ValueError) as error:
                                self.source_management_message(str(error))
                                break
                    continue
                if response == Gtk.ResponseType.REJECT:
                    record = selected_record()
                    if not record or not record.get('editable'):
                        continue
                    confirmation = Gtk.MessageDialog(
                        transient_for=dialog, flags=Gtk.DialogFlags.MODAL,
                        message_type=Gtk.MessageType.QUESTION,
                        buttons=Gtk.ButtonsType.NONE,
                        text=f'Remove source “{record["displayName"]}” '
                             f'({record["id"]}) from {source_catalog.MANIFEST_NAME}?')
                    confirmation.add_button('Cancel', Gtk.ResponseType.CANCEL)
                    confirmation.add_button('Remove', Gtk.ResponseType.YES)
                    confirmation.set_default_response(Gtk.ResponseType.CANCEL)
                    confirmed = confirmation.run() == Gtk.ResponseType.YES
                    confirmation.destroy()
                    if confirmed:
                        try:
                            source_catalog.remove_manifest_source(root, record['id'])
                            sources_changed = True
                            refresh()
                        except (OSError, ValueError) as error:
                            self.source_management_message(str(error))
                    continue
                break
            dialog.destroy()
            if sources_changed and self.current < self.worker_current:
                self.start_worker(self.current)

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
                f'{prefix}Selected: {len(values)} file' + ('s' if len(values) != 1 else '') +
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
            include_catalog = ('-multiline' not in self.request.get('arguments', []) and
                               self.title == 'Select File or Action:' and
                               reply_value == '1. Prompts' and
                               self.source_management_root is not None)
            self.reply(conn, reply_value, include_source_catalog=include_catalog)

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
                    source_index = int(model[row][1]) if row else None
                    if row:
                        highlighted_item = (str(model[row][6])
                                            if self.choice_item_ids is not None else
                                            int(model[row][1]))
                    else:
                        highlighted_item = None
                    if (source_index is not None and source_index >= self.multi_start and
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
                self.close_window(); return True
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
                    self.view.get_selection().select_path(path)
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
