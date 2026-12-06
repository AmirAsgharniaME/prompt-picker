import base64
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import tempfile
import unittest
import os
import shutil
import subprocess

from prompt_groups import Catalog, mutate
import test_picker_ui
import picker_ui


def encoded(value):
    return base64.b64encode(value.encode()).decode()


def prompt(identifier, category):
    return '\t'.join((identifier, encoded(category), encoded(identifier), 'No', '-', 'No', '-', encoded('body')))


class PromptGroupTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.path = Path(self.directory.name) / 'custom-prompts.tsv'
        self.path.write_text(prompt('one', 'Category') + '\n' + prompt('two', 'Category') + '\n')

    def load(self):
        return Catalog(self.path.read_text())

    def test_empty_group_and_invalid_names(self):
        group = mutate(self.path, lambda catalog: catalog.add_group('Category', 'Group'))
        original = self.path.read_bytes()
        for name in (' ', 'group'):
            with self.assertRaises(ValueError):
                mutate(self.path, lambda catalog: catalog.add_group('Category', name))
            self.assertEqual(self.path.read_bytes(), original)
        self.assertEqual(self.load().groups[group], ('Category', 'Group'))

    def test_rename_move_and_cascade(self):
        first = mutate(self.path, lambda catalog: catalog.add_group('Category', 'First'))
        second = mutate(self.path, lambda catalog: catalog.add_group('Category', 'Second'))
        mutate(self.path, lambda catalog: catalog.move('one', first))
        mutate(self.path, lambda catalog: catalog.move('two', first))
        mutate(self.path, lambda catalog: catalog.rename_group(first, 'Renamed'))
        mutate(self.path, lambda catalog: catalog.move('two', second))
        self.assertEqual(mutate(self.path, lambda catalog: catalog.delete_group(first)), 1)
        catalog = self.load()
        self.assertEqual(catalog.members, {'two': second})
        self.assertNotIn('one', self.path.read_text())
        mutate(self.path, lambda catalog: catalog.move('two', None))
        self.assertEqual(self.load().members, {})

    def test_old_catalog_and_invalid_membership(self):
        self.assertEqual(self.load().groups, {})
        with self.assertRaises(ValueError):
            Catalog(self.path.read_text() + '#MEMBER\tone\tmissing\n')

    def test_stale_confirmation_and_invalid_move_leave_catalog_unchanged(self):
        first = mutate(self.path, lambda catalog: catalog.add_group('Category', 'First'))
        mutate(self.path, lambda catalog: catalog.move('one', first))
        original = self.path.read_bytes()
        module = Path(__file__).resolve().parents[1] / 'prompt_groups.py'
        for arguments in (('delete', first, encoded('First'), '0'),
                          ('rename', first, encoded('Old'), encoded('New')),
                          ('move', 'one', 'missing')):
            result = subprocess.run(['python3', str(module), str(self.path), *arguments],
                                    capture_output=True, text=True)
            self.assertNotEqual(result.returncode, 0)
            self.assertEqual(self.path.read_bytes(), original)

    def test_concurrent_mutations_hold_lock(self):
        with ThreadPoolExecutor(max_workers=8) as pool:
            ids = list(pool.map(lambda number: mutate(self.path, lambda catalog:
                           catalog.add_group('Category', 'Group ' + str(number))), range(20)))
        self.assertEqual(len(set(ids)), 20)
        self.assertEqual(len(self.load().groups), 20)

    def test_grouped_rows_include_empty_groups_and_preserve_prompt_identity(self):
        groups = {'first': ('Category', 'First'), 'empty': ('Category', 'Empty')}
        records = {0: {'id': 'one'}, 1: {'id': 'two'}, 2: {'id': 'three'}}
        rows = picker_ui.grouped_prompt_rows(['One', 'Two', 'Three'], records, groups,
                                             {'one': 'first', 'three': 'first'},
                                             'Category', '', False)
        self.assertEqual(rows, [(None, 1), ('first', None), (None, 0),
                                (None, 2), ('empty', None)])
        self.assertEqual(picker_ui.grouped_prompt_rows(
            ['One', 'Two', 'Three'], records, groups, {'one': 'first'},
            'Category', 'empty', False), [('empty', None)])
        self.assertIn('First', picker_ui.group_delete_confirmation('First', 2))
        self.assertIn('2', picker_ui.group_delete_confirmation('First', 2))

    def test_rendered_prompt_positions_follow_grouped_order(self):
        groups = {'first': ('Category', 'First'), 'empty': ('Category', 'Empty'),
                  'last': ('Category', 'Last')}
        records = {index: {'id': str(index)} for index in range(5)}
        rows = picker_ui.grouped_prompt_rows(
            ['A', 'B', 'C', 'D', 'E'], records, groups,
            {'0': 'first', '1': 'last', '3': 'first'}, 'Category', '', False)
        self.assertEqual(picker_ui.numbered_prompt_rows(rows, records), [
            (None, 2, 1), (None, 4, 2), ('first', None, None),
            (None, 0, 3), (None, 3, 4), ('empty', None, None),
            ('last', None, None), (None, 1, 5)])

    def test_group_header_actions_and_child_indentation(self):
        groups = {'group-id': ('Category', 'Group'), 'empty-id': ('Category', 'Empty')}
        for identity in groups:
            row = picker_ui.group_header_row(identity, groups[identity][1])
            self.assertEqual((row[2], row[3], row[4], row[5], row[8]),
                             ('[Edit Group]', '[Delete Group]', 'group', identity,
                              '[Add Prompt]'))
        record = {'id': 'one'}
        self.assertEqual(picker_ui.prompt_group_display('1. One', record, groups,
                                                       {'one': 'group-id'}, 'Category'),
                         '    1. One')
        self.assertEqual(picker_ui.prompt_group_display('1. One', record, groups,
                                                       {}, 'Category'), '1. One')


class GroupCatalogIntegrationTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.root = Path(self.directory.name)
        self.store = self.root / 'config' / 'prompt-picker'
        self.store.mkdir(parents=True)
        self.path = self.store / 'custom-prompts.tsv'
        self.harness = test_picker_ui.PromptDeleteFlowTests(methodName='runTest')
        self.path.write_text('#CATEGORY\t' + encoded('Category') + '\n' +
                             self.harness.custom_record('one', 'Category', 'One', 'body') + '\n' +
                             self.harness.custom_record('two', 'Category', 'Two', 'body') + '\n')
        self.group = mutate(self.path, lambda catalog: catalog.add_group('Category', 'Group'))
        mutate(self.path, lambda catalog: catalog.add_group('Category', 'Empty'))
        mutate(self.path, lambda catalog: catalog.move('one', self.group))

    def test_prompt_edit_and_delete_preserve_group_metadata(self):
        state = {'opened': False, 'edited': False, 'deleted': False}
        edit = self.harness.prompt_edit_payload('one', 'Category', 'Edited', 'body')

        def choose(request, index):
            title = self.harness.menu_title(request)
            if title == 'Prompts:' and not state['opened']:
                state['opened'] = True
                return 'Category'
            if title == 'Category:' and not state['edited']:
                state['edited'] = True
                return edit
            if title == 'Category:' and not state['deleted']:
                state['deleted'] = True
                return '\x1cDELETE\x1ccustom\ttwo'
            return None

        requests, process = self.harness.run_picker(self.root / 'config', choose)
        catalog = Catalog(self.path.read_text())
        self.assertTrue(state['deleted'], (requests, process.stderr))
        self.assertEqual(catalog.members, {'one': self.group})
        self.assertEqual(len(catalog.groups), 2)
        self.assertIn(encoded('Edited'), self.path.read_text())

    def test_sync_preserves_groups_and_rejects_bad_metadata(self):
        tool = self.root / 'tool'
        tool.mkdir()
        repository = Path(__file__).resolve().parents[1]
        for filename in ('prompt_picker.sh', 'prompt_groups.py'):
            shutil.copyfile(repository / filename, tool / filename)
        seed = tool / 'default-prompts.tsv'
        seed.write_text('old\n')
        environment = dict(os.environ, XDG_CONFIG_HOME=str(self.root / 'config'))
        command = ['bash', str(tool / 'prompt_picker.sh'), '--sync-default-prompts']
        result = subprocess.run(command, env=environment, capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(seed.read_bytes(), self.path.read_bytes())
        original = seed.read_bytes()
        with self.path.open('a') as stream:
            stream.write('#MEMBER\tone\tmissing\n')
        result = subprocess.run(command, env=environment, capture_output=True, text=True)
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(seed.read_bytes(), original)

    def test_bootstrap_and_migration_preserve_group_order_and_membership(self):
        tool = self.root / 'bootstrap-tool'
        tool.mkdir()
        repository = Path(__file__).resolve().parents[1]
        for filename in ('prompt_picker.sh', 'prompt_groups.py'):
            shutil.copyfile(repository / filename, tool / filename)
        (tool / 'picker_ui.py').write_text('raise SystemExit(1)\n')
        seed = tool / 'default-prompts.tsv'
        seed.write_bytes(self.path.read_bytes())
        config = self.root / 'fresh-config'
        environment = dict(os.environ, XDG_CONFIG_HOME=str(config), PICKER_PROJECT_ROOT=str(self.root))
        subprocess.run(['bash', str(tool / 'prompt_picker.sh'), '--worker'], env=environment,
                       capture_output=True, text=True, timeout=10, check=True)
        catalog_path = config / 'prompt-picker' / 'custom-prompts.tsv'
        self.assertEqual(catalog_path.read_bytes(), seed.read_bytes())
        (catalog_path.parent / 'category-order.tsv').write_text(encoded('Category') + '\n')
        result = subprocess.run(['bash', str(tool / 'prompt_picker.sh'), '--sync-default-prompts'],
                                env=environment, capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        catalog = Catalog(seed.read_text())
        self.assertEqual(catalog.members, {'one': self.group})
        self.assertEqual([name for _category, name in catalog.groups.values()], ['Group', 'Empty'])
        self.assertEqual(seed.read_bytes(), catalog_path.read_bytes())

    def test_category_rename_and_delete_update_group_metadata(self):
        actions = iter((
            '\x1cCATEGORY_EDIT\x1c' + '\t'.join((encoded('Category'), encoded('Renamed'), 'First', '1')),
            '\x1cCATEGORY_DELETE\x1c' + encoded('Renamed'),
        ))

        def choose(request, index):
            if self.harness.menu_title(request) == 'Prompts:':
                return next(actions, None)
            return None

        self.harness.run_picker(self.root / 'config', choose)
        catalog = Catalog(self.path.read_text())
        self.assertEqual(catalog.groups, {})
        self.assertEqual(catalog.members, {})
        self.assertNotIn(encoded('Renamed'), self.path.read_text())

    def test_edit_to_other_category_ungroups_atomically(self):
        with self.path.open('a') as stream:
            stream.write('#CATEGORY\t' + encoded('Other') + '\n')
        edit = self.harness.prompt_edit_payload('one', 'Other', 'One', 'body')
        state = {'opened': False, 'edited': False}

        def choose(request, index):
            title = self.harness.menu_title(request)
            if title == 'Prompts:' and not state['opened']:
                state['opened'] = True
                return 'Category'
            if title == 'Category:' and not state['edited']:
                state['edited'] = True
                return edit
            return None

        self.harness.run_picker(self.root / 'config', choose)
        catalog = Catalog(self.path.read_text())
        self.assertTrue(state['edited'])
        self.assertEqual(catalog.members, {})
        self.assertEqual(len(catalog.groups), 2)

    def test_create_edit_move_and_ungroup_through_worker(self):
        create = picker_ui.prompt_creation_action_payload([
            'Category', 'Created', 'No', '-', 'No', '-', 'body', 'Last', 3,
            'No', '', '{{USER_INPUT}}', 'top', 'top', 'top', 'No', 'No',
            'bottom', 'tree', 'bottom', 'tree', '', '']) + '\t' + self.group
        state = {'created': False, 'opened': False, 'edit': False, 'move': False, 'ungroup': False}

        def choose(request, index):
            title = self.harness.menu_title(request)
            if title == 'Prompts:' and not state['created']:
                state['created'] = True
                return create
            if title == 'Prompts:' and not state['opened']:
                state['opened'] = True
                return 'Category'
            if title == 'Category:':
                catalog = Catalog(self.path.read_text())
                created = next(row.split('\t')[0] for row in catalog.rows
                               if not row.startswith('#') and len(row.split('\t')) > 2 and
                               row.split('\t')[2] == encoded('Created'))
                if not state['edit']:
                    self.assertEqual(catalog.members[created], self.group)
                    state['edit'] = True
                    return self.harness.prompt_edit_payload(created, 'Category', 'Created', 'body') + '\t-'
                if not state['move']:
                    self.assertNotIn(created, catalog.members)
                    state['move'] = True
                    return '\x1cGROUP_MOVE\x1c' + created + '\t' + self.group
                if not state['ungroup']:
                    self.assertEqual(catalog.members[created], self.group)
                    state['ungroup'] = True
                    return '\x1cGROUP_MOVE\x1c' + created + '\t-'
            return None

        self.harness.run_picker(self.root / 'config', choose)
        self.assertTrue(all(state.values()), state)
        self.assertEqual(Catalog(self.path.read_text()).members, {'one': self.group})

    def test_group_actions_from_category_menu_cascade(self):
        actions = iter((
            '\x1cGROUP_ACTION\x1cadd\t' + encoded('Category') + '\t' + encoded('Third'),
            '\x1cGROUP_ACTION\x1crename\t' + self.group + '\t' + encoded('Group') + '\t' + encoded('Renamed'),
            '\x1cGROUP_ACTION\x1cdelete\t' + self.group + '\t' + encoded('Renamed') + '\t1',
        ))

        def choose(request, index):
            if self.harness.menu_title(request) == 'Prompts:':
                return next(actions, None)
            return None

        self.harness.run_picker(self.root / 'config', choose)
        catalog = Catalog(self.path.read_text())
        self.assertEqual([name for category, name in catalog.groups.values()], ['Empty', 'Third'])
        self.assertNotIn('one\t', self.path.read_text())
        self.assertIn('two\t', self.path.read_text())

    def test_inline_group_actions_return_to_category(self):
        create = picker_ui.prompt_creation_action_payload([
            'Category', 'Created', 'No', '-', 'No', '-', 'body', 'Last', 3,
            'No', '', '{{USER_INPUT}}', 'top', 'top', 'top', 'No', 'No',
            'bottom', 'tree', 'bottom', 'tree', '', '']) + '\t' + self.group
        actions = iter((create,
                        '\x1cGROUP_ACTION\x1crename\t' + self.group + '\t' + encoded('Group') + '\t' + encoded('Renamed'),
                        '\x1cGROUP_ACTION\x1cdelete\t' + self.group + '\t' + encoded('Renamed') + '\t2'))
        visits = []

        def choose(request, index):
            title = self.harness.menu_title(request)
            if title == 'Prompts:':
                return 'Category' if not visits else None
            if title == 'Category:':
                visits.append(Catalog(self.path.read_text()))
                return next(actions, None)
            return None

        self.harness.run_picker(self.root / 'config', choose)
        self.assertEqual(len(visits), 4)
        self.assertEqual(list(visits[1].members.values()).count(self.group), 2)
        self.assertEqual(visits[2].groups[self.group][1], 'Renamed')
        self.assertNotIn(self.group, visits[3].groups)
        self.assertEqual(visits[3].members, {})

    def test_group_snapshot_is_sent_to_both_menus(self):
        state = {'opened': False}

        def choose(request, index):
            arguments = request['arguments']
            if self.harness.menu_title(request) in ('Prompts:', 'Category:'):
                groups, members = picker_ui.decode_group_metadata(
                    arguments[arguments.index('-group-metadata') + 1])
                self.assertEqual(groups[self.group], ('Category', 'Group'))
                self.assertEqual(members['one'], self.group)
            if self.harness.menu_title(request) == 'Prompts:' and not state['opened']:
                state['opened'] = True
                return 'Category'
            return None

        self.harness.run_picker(self.root / 'config', choose)
        self.assertTrue(state['opened'])


if __name__ == '__main__':
    unittest.main()
