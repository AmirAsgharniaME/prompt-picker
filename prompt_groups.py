"""Validation and atomic mutations for group metadata in the unified catalog."""

import base64
import fcntl
import os
from pathlib import Path
import tempfile
import uuid


def _decode(value):
    return base64.b64decode(value, validate=True).decode('utf-8')


def _encode(value):
    return base64.b64encode(value.encode('utf-8')).decode('ascii')


def _name(value):
    if not value.strip() or any(ord(char) < 32 or ord(char) == 127 for char in value):
        raise ValueError('Names must be non-empty single-line values')
    return value


class Catalog:
    def __init__(self, text):
        self.rows = text.splitlines()
        self.groups = {}
        self.members = {}
        prompts = {}
        names = set()
        categories = set()
        for row in self.rows:
            fields = row.split('\t')
            if fields[0] == '#GROUP':
                if (len(fields) != 4 or not fields[1] or fields[1].startswith('#') or
                        any(ord(char) < 33 or ord(char) == 127 for char in fields[1]) or
                        fields[1] in self.groups):
                    raise ValueError('Invalid or duplicate group identity')
                category, name = _name(_decode(fields[2])), _name(_decode(fields[3]))
                key = (category, name.casefold())
                if key in names:
                    raise ValueError('Duplicate group name')
                names.add(key)
                self.groups[fields[1]] = (category, name)
            elif fields[0] == '#MEMBER':
                if len(fields) != 3 or not fields[1] or not fields[2] or fields[1] in self.members:
                    raise ValueError('Invalid or duplicate membership')
                self.members[fields[1]] = fields[2]
            elif fields[0] == '#CATEGORY':
                if len(fields) != 2:
                    raise ValueError('Invalid category record')
                categories.add(_name(_decode(fields[1])))
            elif row:
                if len(fields) < 8 or not fields[0]:
                    raise ValueError('Invalid prompt identity')
                if fields[0] in prompts:
                    prompts[fields[0]] = None
                else:
                    prompts[fields[0]] = _decode(fields[1])
                    categories.add(prompts[fields[0]])
        if any(category not in categories for category, _ in self.groups.values()):
            raise ValueError('Group category does not exist')
        for prompt_id, group_id in self.members.items():
            if prompt_id not in prompts or group_id not in self.groups:
                raise ValueError('Dangling group membership')
            if prompts[prompt_id] != self.groups[group_id][0]:
                raise ValueError('Group and prompt categories differ')

    def add_group(self, category, name):
        _name(category)
        _name(name)
        categories = {_decode(fields[1])
                      for fields in (row.split('\t') for row in self.rows)
                      if len(fields) >= 2 and (fields[0] == '#CATEGORY' or not fields[0].startswith('#'))}
        if category not in categories:
            raise ValueError('The category no longer exists')
        if any(cat == category and existing.casefold() == name.casefold()
               for cat, existing in self.groups.values()):
            raise ValueError('A group with that name already exists')
        group_id = uuid.uuid4().hex
        self.rows.append('\t'.join(('#GROUP', group_id, _encode(category), _encode(name))))
        self.groups[group_id] = (category, name)
        return group_id

    def rename_group(self, group_id, name):
        _name(name)
        if group_id not in self.groups:
            raise ValueError('The group no longer exists')
        category, _ = self.groups[group_id]
        if any(other != group_id and cat == category and existing.casefold() == name.casefold()
               for other, (cat, existing) in self.groups.items()):
            raise ValueError('A group with that name already exists')
        self.rows = ['\t'.join(('#GROUP', group_id, _encode(category), _encode(name)))
                     if row.startswith('#GROUP\t' + group_id + '\t') else row
                     for row in self.rows]
        self.groups[group_id] = (category, name)

    def move(self, prompt_id, group_id):
        prompt_rows = [row.split('\t') for row in self.rows
                       if row.split('\t', 1)[0] == prompt_id]
        if len(prompt_rows) != 1 or prompt_id.startswith('#'):
            raise ValueError('The prompt no longer exists')
        if group_id is not None:
            if group_id not in self.groups or _decode(prompt_rows[0][1]) != self.groups[group_id][0]:
                raise ValueError('The destination group is invalid')
        self.rows = [row for row in self.rows if not row.startswith('#MEMBER\t' + prompt_id + '\t')]
        self.members.pop(prompt_id, None)
        if group_id is not None:
            self.rows.append('\t'.join(('#MEMBER', prompt_id, group_id)))
            self.members[prompt_id] = group_id

    def duplicate_prompt(self, prompt_id):
        matches = [index for index, row in enumerate(self.rows)
                   if row.split('\t', 1)[0] == prompt_id and not prompt_id.startswith('#')]
        if len(matches) != 1:
            raise ValueError('The prompt is missing or has duplicate saved records')
        index = matches[0]
        fields = self.rows[index].split('\t')
        category, name = _decode(fields[1]), _decode(fields[2])
        group_id = self.members.get(prompt_id)
        names = {_decode(parts[2]).casefold()
                 for parts in (row.split('\t') for row in self.rows)
                 if len(parts) >= 8 and not parts[0].startswith('#')
                 and _decode(parts[1]) == category and self.members.get(parts[0]) == group_id}
        copy_name = name + ' (Copy)'
        number = 2
        while copy_name.casefold() in names:
            copy_name = f'{name} (Copy {number})'
            number += 1
        identities = {row.split('\t', 1)[0] for row in self.rows}
        new_id = uuid.uuid4().hex
        while new_id in identities:
            new_id = uuid.uuid4().hex
        fields[0], fields[2] = new_id, _encode(copy_name)
        self.rows.insert(index + 1, '\t'.join(fields))
        if group_id is not None:
            member_index = self.rows.index('\t'.join(('#MEMBER', prompt_id, group_id)))
            self.rows.insert(member_index + 1, '\t'.join(('#MEMBER', new_id, group_id)))
            self.members[new_id] = group_id
        return new_id

    def delete_group(self, group_id):
        if group_id not in self.groups:
            raise ValueError('The group no longer exists')
        deleted = {prompt_id for prompt_id, member in self.members.items() if member == group_id}
        self.rows = [row for row in self.rows
                     if row.split('\t', 1)[0] not in deleted
                     and not row.startswith('#GROUP\t' + group_id + '\t')
                     and not any(row.startswith('#MEMBER\t' + prompt_id + '\t') for prompt_id in deleted)]
        del self.groups[group_id]
        for prompt_id in deleted:
            del self.members[prompt_id]
        return len(deleted)

    def serialize(self):
        text = ''.join(row + '\n' for row in self.rows)
        Catalog(text)
        return text


def mutate(path, operation):
    """Apply one operation while holding the existing storage lock."""
    path = Path(path)
    with open(path.parent / '.lock', 'a') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        catalog = Catalog(path.read_text(encoding='utf-8'))
        result = operation(catalog)
        data = catalog.serialize()
        descriptor, temporary = tempfile.mkstemp(prefix='.catalog-groups.', dir=path.parent)
        try:
            with os.fdopen(descriptor, 'w', encoding='utf-8') as stream:
                stream.write(data)
            os.replace(temporary, path)
        finally:
            if os.path.exists(temporary):
                os.unlink(temporary)
        return result


if __name__ == '__main__':
    import sys

    try:
        path = Path(sys.argv[1])
        if len(sys.argv) == 2:
            Catalog(path.read_text(encoding='utf-8'))
        else:
            action, *arguments = sys.argv[2:]

            def apply(catalog):
                if action == 'add' and len(arguments) == 2:
                    return catalog.add_group(_decode(arguments[0]), _decode(arguments[1]))
                if action in ('rename', 'delete') and len(arguments) >= 2:
                    group_id, expected_name = arguments[:2]
                    if group_id not in catalog.groups or catalog.groups[group_id][1] != _decode(expected_name):
                        raise ValueError('The group has changed; refresh and try again')
                    if action == 'rename' and len(arguments) == 3:
                        return catalog.rename_group(group_id, _decode(arguments[2]))
                    if action == 'delete' and len(arguments) == 3:
                        count = sum(member == group_id for member in catalog.members.values())
                        if str(count) != arguments[2]:
                            raise ValueError('The group contents have changed; refresh and try again')
                        return catalog.delete_group(group_id)
                if action == 'move' and len(arguments) == 2:
                    return catalog.move(arguments[0], None if arguments[1] == '-' else arguments[1])
                if action == 'duplicate' and len(arguments) == 1:
                    return catalog.duplicate_prompt(arguments[0])
                raise ValueError('Invalid group operation')

            mutate(path, apply)
    except (OSError, UnicodeError, ValueError, IndexError) as error:
        print(f'Invalid group metadata: {error}', file=sys.stderr)
        raise SystemExit(1)
