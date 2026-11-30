import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

import source_catalog


def manifest_entry(source_id='extra', path='extra/FILEPATH.md', display='Extra files',
                   parser_type='filepath_inventory', options=None, roles=None):
    if options is None:
        options = {} if parser_type == 'filepath_inventory' else {'contentPath': 'extra/Guide.md'}
    if roles is None:
        roles = ['target', 'reference']
    return {
        'id': source_id,
        'path': path,
        'displayName': display,
        'parser': {'type': parser_type, 'options': options},
        'allowedRoles': roles,
    }


def write_manifest(root, sources, version=1):
    (root / '.prompt_sources.json').write_text(
        json.dumps({'version': version, 'sources': sources}), encoding='utf-8')


class SourceCatalogTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix='prompt-source-catalog-')
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name) / 'project'
        self.root.mkdir()

    def builtins(self, theory=False):
        (self.root / 'FILEPATH.md').write_text(
            '# inventory\n---\n\nCPP | Solver | src/solver.cpp\nRAW row\n', encoding='utf-8')
        if theory:
            (self.root / 'Theory_Guide.md').write_text('## Alpha\n', encoding='utf-8')
            (self.root / 'Theory_Guide_Sections.md').write_text(
                '| Section Title | Level | Last Updated |\n'
                '| --- | --- | --- |\n'
                '| [Alpha](Theory_Guide.md#alpha) | H2 | today |\n', encoding='utf-8')

    def test_legacy_theory_source_migrates_with_its_existing_parser_data_model(self):
        self.builtins(theory=True)
        original_index = (self.root / 'Theory_Guide_Sections.md').read_bytes()
        original_guide = (self.root / 'Theory_Guide.md').read_bytes()
        catalog = source_catalog.load_source_catalog(self.root)
        self.assertEqual([source.id for source in catalog.sources], [
            source_catalog.BUILTIN_FILEPATH_ID, source_catalog.BUILTIN_THEORY_ID])
        inventory = catalog.sources[0]
        self.assertEqual(inventory.allowed_roles, ('target', 'reference'))
        self.assertEqual([item.locator['path'] for item in inventory.items], [
            'src/solver.cpp', 'RAW row'])
        self.assertEqual(inventory.items[0].display_label, 'CPP | Solver | src/solver.cpp')
        self.assertEqual(inventory.items[0].prompt_reference,
                         {'kind': 'file', 'path': 'src/solver.cpp'})
        self.assertEqual(inventory.items[1].display_label, '<<RAW>> | RAW row | RAW row')
        self.assertEqual(inventory.items[1].locator['type'], '<<RAW>>')
        self.assertEqual(inventory.items[1].prompt_reference,
                         {'kind': 'file', 'path': 'RAW row'})
        theory = catalog.sources[1]
        self.assertEqual(theory.origin_kind, 'manifest')
        self.assertEqual(theory.origin_path, 'Theory_Guide_Sections.md')
        self.assertEqual(theory.parser_type, 'markdown_section_table')
        self.assertEqual(theory.parser_options, {'contentPath': 'Theory_Guide.md'})
        self.assertEqual(theory.allowed_roles, ('target', 'reference'))
        self.assertEqual(theory.items[0].prompt_reference, {
            'kind': 'section', 'index_path': 'Theory_Guide_Sections.md',
            'content_path': 'Theory_Guide.md', 'heading': 'Alpha',
            'level': 'H2', 'anchor': 'alpha',
        })
        self.assertEqual(catalog.diagnostics, ())
        self.assertEqual((self.root / 'Theory_Guide_Sections.md').read_bytes(), original_index)
        self.assertEqual((self.root / 'Theory_Guide.md').read_bytes(), original_guide)
        rows = source_catalog.source_management_records(self.root)
        theory_row = next(row for row in rows if row['id'] == source_catalog.BUILTIN_THEORY_ID)
        filepath_row = next(row for row in rows if row['id'] == source_catalog.BUILTIN_FILEPATH_ID)
        self.assertTrue(theory_row['editable'])
        self.assertEqual(theory_row['kind'], 'manifest')
        self.assertFalse(filepath_row['editable'])

    def test_legacy_theory_migration_is_one_time_and_does_not_duplicate_on_load(self):
        self.builtins(theory=True)
        first = source_catalog.load_source_catalog(self.root)
        manifest_path = self.root / source_catalog.MANIFEST_NAME
        first_manifest = json.loads(manifest_path.read_text(encoding='utf-8'))
        second = source_catalog.load_source_catalog(self.root)
        second_manifest = json.loads(manifest_path.read_text(encoding='utf-8'))
        self.assertEqual(len(first_manifest['sources']), 1)
        self.assertEqual(first_manifest, second_manifest)
        self.assertEqual([source.id for source in first.sources], [source.id for source in second.sources])
        self.assertTrue((self.root / source_catalog.THEORY_MIGRATION_MARKER).is_file())

    def test_migration_preserves_existing_manifest_entries(self):
        self.builtins(theory=True)
        extra = self.root / 'extra'
        extra.mkdir()
        (extra / 'FILEPATH.md').write_text('PY | Extra | extra.py\n', encoding='utf-8')
        (extra / 'extra.py').write_text('print("extra")\n', encoding='utf-8')
        existing = manifest_entry('keep-me', 'extra/FILEPATH.md', 'Keep this source')
        write_manifest(self.root, [existing])

        catalog = source_catalog.load_source_catalog(self.root)
        self.assertEqual({source.id for source in catalog.sources}, {
            source_catalog.BUILTIN_FILEPATH_ID, 'keep-me', source_catalog.BUILTIN_THEORY_ID})
        manifest = json.loads((self.root / source_catalog.MANIFEST_NAME).read_text())
        self.assertEqual(manifest['sources'][0], existing)
        self.assertEqual(manifest['sources'][1]['id'], source_catalog.BUILTIN_THEORY_ID)

    def test_builtin_theory_source_requires_both_existing_files(self):
        self.builtins()
        (self.root / 'Theory_Guide_Sections.md').write_text(
            '| Section Title | Level |\n| --- | --- |\n'
            '| [Alpha](Theory_Guide.md#alpha) | H2 |\n', encoding='utf-8')
        catalog = source_catalog.load_source_catalog(self.root)
        self.assertEqual([source.id for source in catalog.sources], [source_catalog.BUILTIN_FILEPATH_ID])
        self.assertFalse((self.root / source_catalog.THEORY_MIGRATION_MARKER).exists())
        (self.root / 'Theory_Guide.md').write_text('## Alpha\n', encoding='utf-8')
        catalog = source_catalog.load_source_catalog(self.root)
        self.assertIn(source_catalog.BUILTIN_THEORY_ID, {source.id for source in catalog.sources})

    def test_filepath_parser_keeps_delimited_rows_raw_fallback_and_existing_skips(self):
        inventory = self.root / 'FILEPATH.md'
        inventory.write_text(
            '# comment\n   # indented comment\n--- separator\n=== separator\n\n'
            'CPP | Solver | src/solver.cpp | ignored field\n'
            'RAW only\nA | | C\n | empty first field | ignored.md\n',
            encoding='utf-8')
        catalog = source_catalog.load_source_catalog(self.root)
        source = catalog.sources[0]
        self.assertEqual([item.display_label for item in source.items], [
            'CPP | Solver | src/solver.cpp',
            '<<RAW>> | RAW only | RAW only',
            '<<RAW>> | A |  | C | A |  | C',
        ])
        self.assertEqual([item.locator['path'] for item in source.items], [
            'src/solver.cpp', 'RAW only', '| C | A |  | C'])
        self.assertEqual([item.line for item in source.items], [6, 7, 8])

    def test_manifest_is_isolated_to_selected_root(self):
        self.builtins()
        extra = self.root / 'extra'
        extra.mkdir()
        (extra / 'FILEPATH.md').write_text('PY | Extra | extra.py\n', encoding='utf-8')
        write_manifest(self.root, [manifest_entry()])

        other = Path(self.temp.name) / 'other'
        other.mkdir()
        (other / 'FILEPATH.md').write_text('MD | Other | other.md\n', encoding='utf-8')
        selected = source_catalog.load_source_catalog(other)
        self.assertEqual([source.id for source in selected.sources], [source_catalog.BUILTIN_FILEPATH_ID])
        self.assertNotIn('extra', {source.id for source in selected.sources})

    def test_manifest_source_models_are_root_relative_and_role_eligible(self):
        self.builtins()
        extra = self.root / 'extra'
        extra.mkdir()
        (extra / 'FILEPATH.md').write_text('PY | Extra | extra.py\n', encoding='utf-8')
        write_manifest(self.root, [manifest_entry(roles=['reference'])])
        catalog = source_catalog.load_source_catalog(self.root)
        source = next(source for source in catalog.sources if source.id == 'extra')
        self.assertEqual(source.origin_kind, 'manifest')
        self.assertEqual(source.origin_path, 'extra/FILEPATH.md')
        self.assertEqual(source.allowed_roles, ('reference',))
        self.assertEqual(source.items[0].allowed_roles, ('reference',))
        self.assertEqual(source.items[0].locator['path'], 'extra.py')
        self.assertEqual(source.items[0].prompt_reference, {'kind': 'file', 'path': 'extra.py'})

    def test_manifest_duplicate_of_builtin_keeps_the_builtin_once(self):
        self.builtins()
        write_manifest(self.root, [manifest_entry(
            'registered-inventory', path='FILEPATH.md', roles=['target'])])
        catalog = source_catalog.load_source_catalog(self.root)
        self.assertEqual([source.id for source in catalog.sources], [
            source_catalog.BUILTIN_FILEPATH_ID])
        self.assertTrue(any(
            "duplicates built-in source 'builtin.filepath'" in diagnostic
            for diagnostic in catalog.diagnostics))

    def test_identical_display_labels_have_distinct_manifest_item_ids(self):
        self.builtins()
        (self.root / 'one').mkdir()
        (self.root / 'two').mkdir()
        row = 'CPP | Same label | shared.cpp\n'
        (self.root / 'one' / 'inventory.md').write_text(row, encoding='utf-8')
        (self.root / 'two' / 'inventory.md').write_text(row, encoding='utf-8')
        write_manifest(self.root, [
            manifest_entry('first', path='one/inventory.md', display='Same source'),
            manifest_entry('second', path='two/inventory.md', display='Same source'),
        ])
        catalog = source_catalog.load_source_catalog(self.root)
        items = [source.items[0] for source in catalog.sources if source.id in ('first', 'second')]
        self.assertEqual([item.display_label for item in items], [row.strip(), row.strip()])
        self.assertEqual(len({item.id for item in items}), 2)

    def test_malformed_manifests_leave_builtins_available(self):
        self.builtins()
        cases = (
            ('{ invalid json', 'Could not read'),
            (json.dumps({'version': 2, 'sources': []}), 'unsupported schema version'),
            (json.dumps({'version': 1, 'sources': {}}), 'sources must be an array'),
            (json.dumps({'version': 1}), 'missing required field'),
            (json.dumps([]), 'top level must be an object'),
        )
        for text, expected in cases:
            with self.subTest(expected=expected):
                (self.root / '.prompt_sources.json').write_text(text, encoding='utf-8')
                catalog = source_catalog.load_source_catalog(self.root)
                self.assertEqual([source.id for source in catalog.sources],
                                 [source_catalog.BUILTIN_FILEPATH_ID])
                self.assertTrue(any(expected in diagnostic for diagnostic in catalog.diagnostics))

    def test_invalid_entries_are_reported_without_disabling_valid_sources(self):
        self.builtins()
        extra = self.root / 'extra'
        extra.mkdir()
        (extra / 'FILEPATH.md').write_text('PY | Extra | extra.py\n', encoding='utf-8')
        entries = [
            manifest_entry('good'),
            {'id': 'missing-field'},
            manifest_entry('unknown-parser', parser_type='csv'),
            manifest_entry('bad-options', options={'delimiter': '|'}),
            manifest_entry('bad-roles', roles=['context']),
            manifest_entry('dup-id-a'),
            manifest_entry('dup-id-b'),
            manifest_entry(source_catalog.BUILTIN_FILEPATH_ID),
            'not an object',
        ]
        entries[5]['id'] = 'duplicate'
        entries[6]['id'] = 'duplicate'
        write_manifest(self.root, entries)
        catalog = source_catalog.load_source_catalog(self.root)
        self.assertEqual({source.id for source in catalog.sources}, {
            source_catalog.BUILTIN_FILEPATH_ID, 'good'})
        diagnostics = '\n'.join(catalog.diagnostics)
        for expected in ('missing required field', 'unsupported parser type',
                         'accepts no options', 'allowedRoles', 'duplicate source id',
                         'conflicts with a reserved built-in', 'expected an object'):
            self.assertIn(expected, diagnostics)

    def test_source_and_content_paths_must_stay_inside_root_after_resolution(self):
        self.builtins()
        outside = Path(self.temp.name) / 'outside.md'
        outside.write_text('outside', encoding='utf-8')
        (self.root / 'escape-source.md').symlink_to(outside)
        (self.root / 'escape-content.md').symlink_to(outside)
        (self.root / 'index.md').write_text(
            '| Section Title | Level |\n| --- | --- |\n'
            '| [Alpha](Guide.md#alpha) | H2 |\n', encoding='utf-8')
        entries = [
            manifest_entry('parent', path='../outside.md'),
            manifest_entry('absolute', path=str(outside)),
            manifest_entry('symlink-source', path='escape-source.md'),
            manifest_entry('windows-path', path=r'C:\\outside.md'),
            manifest_entry('symlink-content', path='index.md', parser_type='markdown_section_table',
                           options={'contentPath': 'escape-content.md'}),
            manifest_entry('parent-content', path='index.md', parser_type='markdown_section_table',
                           options={'contentPath': '../outside.md'}),
        ]
        write_manifest(self.root, entries)
        catalog = source_catalog.load_source_catalog(self.root)
        self.assertEqual([source.id for source in catalog.sources], [source_catalog.BUILTIN_FILEPATH_ID])
        diagnostics = '\n'.join(catalog.diagnostics)
        self.assertIn('absolute paths are not allowed', diagnostics)
        self.assertIn('escapes the selected project root', diagnostics)
        self.assertIn("root-relative '/' separators", diagnostics)

    def test_missing_source_and_content_files_disable_only_the_invalid_entry(self):
        self.builtins()
        write_manifest(self.root, [
            manifest_entry('missing-source', path='missing.md'),
            manifest_entry('missing-content', path='FILEPATH.md',
                           parser_type='markdown_section_table',
                           options={'contentPath': 'missing-guide.md'}),
        ])
        catalog = source_catalog.load_source_catalog(self.root)
        self.assertEqual([source.id for source in catalog.sources], [source_catalog.BUILTIN_FILEPATH_ID])
        self.assertTrue(any('file does not exist' in item for item in catalog.diagnostics))

    def test_manifest_section_parser_uses_configured_content_path_and_preserves_locators(self):
        self.builtins()
        guide_dir = self.root / 'extra'
        guide_dir.mkdir()
        (guide_dir / 'Sections.md').write_text(
            '| Section Title | Level | Extra |\n'
            '| --- | --- | --- |\n'
            '| [Intro](extra/Guide.md#intro) | H1 | arbitrary |\n'
            '| [Details](extra/Guide.md#details) | H3 | arbitrary |\n', encoding='utf-8')
        (guide_dir / 'Guide.md').write_text('# Intro\n', encoding='utf-8')
        write_manifest(self.root, [manifest_entry(
            'guide', path='extra/Sections.md', parser_type='markdown_section_table',
            options={'contentPath': 'extra/Guide.md'}, roles=['reference'])])
        catalog = source_catalog.load_source_catalog(self.root)
        source = next(source for source in catalog.sources if source.id == 'guide')
        self.assertEqual([item.display_label for item in source.items], [
            'H1  Intro  [intro]', '  H3  Details  [details]'])
        self.assertEqual(source.items[1].prompt_reference['content_path'], 'extra/Guide.md')
        self.assertEqual(source.items[1].prompt_reference['index_path'], 'extra/Sections.md')
        self.assertEqual(source.items[1].allowed_roles, ('reference',))

    def test_section_links_must_match_configured_content_path(self):
        self.builtins()
        (self.root / 'index.md').write_text(
            '| Section Title | Level |\n| --- | --- |\n'
            '| [Alpha](Wrong.md#alpha) | H2 |\n', encoding='utf-8')
        write_manifest(self.root, [manifest_entry(
            'bad-link', path='index.md', parser_type='markdown_section_table',
            options={'contentPath': 'Guide.md'})])
        (self.root / 'Guide.md').write_text('## Alpha\n', encoding='utf-8')
        catalog = source_catalog.load_source_catalog(self.root)
        self.assertNotIn('bad-link', {source.id for source in catalog.sources})
        self.assertTrue(any('link must point into' in item for item in catalog.diagnostics))

    def test_item_ids_are_stable_and_duplicate_file_and_section_identities_are_omitted(self):
        self.builtins()
        first_catalog = source_catalog.load_source_catalog(self.root)
        first_ids = [item.id for item in first_catalog.sources[0].items]
        (self.root / 'FILEPATH.md').write_text(
            'CPP | Solver | src/solver.cpp\n# moved\nRAW row\n', encoding='utf-8')
        reordered_catalog = source_catalog.load_source_catalog(self.root)
        reordered_ids = [item.id for item in reordered_catalog.sources[0].items]
        self.assertEqual(first_ids, reordered_ids)

        (self.root / 'FILEPATH.md').write_text(
            'CPP | Solver | src/solver.cpp\nPY | Same path | src/solver.cpp\n'
            'MD | Other | docs/other.md\n', encoding='utf-8')
        catalog = source_catalog.load_source_catalog(self.root)
        self.assertEqual([item.locator['path'] for item in catalog.sources[0].items], ['docs/other.md'])
        self.assertTrue(any('duplicate file item identities' in item for item in catalog.diagnostics))

        (self.root / 'Theory_Guide.md').write_text('## Alpha\n', encoding='utf-8')
        (self.root / 'Theory_Guide_Sections.md').write_text(
            '| Section Title | Level |\n| --- | --- |\n'
            '| [Alpha](Theory_Guide.md#same) | H2 |\n'
            '| [Alias](Theory_Guide.md#same) | H3 |\n'
            '| [Beta](Theory_Guide.md#beta) | H2 |\n', encoding='utf-8')
        catalog = source_catalog.load_source_catalog(self.root)
        theory = next(source for source in catalog.sources if source.id == source_catalog.BUILTIN_THEORY_ID)
        self.assertEqual([item.locator['anchor'] for item in theory.items], ['beta'])
        self.assertTrue(any('duplicate section item identities' in item for item in catalog.diagnostics))


class SourceManagementTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix='prompt-source-management-')
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name) / 'project'
        self.root.mkdir()
        (self.root / 'FILEPATH.md').write_text('CPP | Main | main.cpp\n', encoding='utf-8')
        (self.root / 'main.cpp').write_text('int main() {}\n', encoding='utf-8')

    def builtins(self, theory=False):
        (self.root / 'FILEPATH.md').write_text(
            'CPP | Main | main.cpp\n', encoding='utf-8')
        if theory:
            (self.root / 'Theory_Guide.md').write_text(
                '# Overview\n\n## Details\n', encoding='utf-8')
            (self.root / 'Theory_Guide_Sections.md').write_text(
                '| Section Title | Level | Last Updated |\n'
                '| --- | --- | --- |\n'
                '| [Overview](Theory_Guide.md#overview) | H1 | 2026-01-01 |\n'
                '| [Details](Theory_Guide.md#details) | H2 | 2026-01-02 |\n',
                encoding='utf-8')

    def entry(self, source_id='extra', path='extra/FILEPATH.md', display='Extra',
              roles=None):
        extra = self.root / 'extra'
        extra.mkdir(exist_ok=True)
        (extra / 'FILEPATH.md').write_text('PY | Extra | extra.py\n', encoding='utf-8')
        (extra / 'extra.py').write_text('print("extra")\n', encoding='utf-8')
        return manifest_entry(source_id, path, display, roles=roles or ['target', 'reference'])

    def test_add_edit_remove_manifest_source_and_keep_stable_id(self):
        entry = self.entry()
        saved = source_catalog.save_manifest_source(self.root, entry)
        manifest_path = self.root / '.prompt_sources.json'
        initial_text = manifest_path.read_text(encoding='utf-8')
        self.assertTrue(initial_text.endswith('\n'))
        self.assertIn('\n  "version": 1,', initial_text)
        catalog = source_catalog.load_source_catalog(self.root)
        self.assertIn('extra', {source.id for source in catalog.sources})
        self.assertEqual(next(source for source in catalog.sources if source.id == 'extra')
                         .allowed_roles, ('target', 'reference'))

        updated = dict(saved, displayName='Updated', allowedRoles=['reference'])
        source_catalog.save_manifest_source(self.root, updated, replacing_id='extra')
        catalog = source_catalog.load_source_catalog(self.root)
        source = next(source for source in catalog.sources if source.id == 'extra')
        self.assertEqual(source.display_label, 'Updated')
        self.assertEqual(source.allowed_roles, ('reference',))
        self.assertEqual(len(json.loads(manifest_path.read_text())['sources']), 1)

        source_catalog.remove_manifest_source(self.root, 'extra')
        self.assertEqual(json.loads(manifest_path.read_text()), {'version': 1, 'sources': []})
        self.assertEqual([source.id for source in source_catalog.load_source_catalog(self.root).sources],
                         [source_catalog.BUILTIN_FILEPATH_ID])

    def test_source_management_rows_distinguish_and_protect_builtins(self):
        source_catalog.save_manifest_source(self.root, self.entry())
        source_catalog.save_manifest_source(self.root, manifest_entry(
            'registered-filepath', path='FILEPATH.md', display='Registered inventory'))
        rows = source_catalog.source_management_records(self.root)
        builtin = next(row for row in rows if row['id'] == source_catalog.BUILTIN_FILEPATH_ID)
        duplicate = next(row for row in rows if row['id'] == 'registered-filepath')
        custom = next(row for row in rows if row['id'] == 'extra')
        self.assertFalse(builtin['editable'])
        self.assertTrue(duplicate['editable'])
        self.assertIn('Duplicates protected built-in', duplicate['status'])
        self.assertTrue(custom['editable'])
        with self.assertRaisesRegex(ValueError, 'protected'):
            source_catalog.remove_manifest_source(self.root, source_catalog.BUILTIN_FILEPATH_ID)
        with self.assertRaisesRegex(ValueError, 'protected'):
            source_catalog.save_manifest_source(
                self.root, manifest_entry(source_catalog.BUILTIN_FILEPATH_ID,
                                          path='FILEPATH.md'),
                replacing_id=source_catalog.BUILTIN_FILEPATH_ID)

    def test_migrated_source_can_be_edited_renamed_and_have_paths_changed(self):
        self.builtins(theory=True)
        migrated = next(source for source in source_catalog.load_source_catalog(self.root).sources
                        if source.id == source_catalog.BUILTIN_THEORY_ID)
        edited = {
            'id': migrated.id,
            'path': 'index/Sections.md',
            'displayName': 'User guide map',
            'parser': {'type': 'markdown_section_table',
                       'options': {'contentPath': 'content/Guide.md'}},
            'allowedRoles': ['reference'],
        }
        (self.root / 'index').mkdir()
        (self.root / 'content').mkdir()
        (self.root / 'index' / 'Sections.md').write_text(
            '| Section Title | Level |\n| --- | --- |\n'
            '| [Edited](content/Guide.md#edited) | H2 |\n', encoding='utf-8')
        (self.root / 'content' / 'Guide.md').write_text('## Edited\n', encoding='utf-8')
        source_catalog.save_manifest_source(
            self.root, edited, replacing_id=source_catalog.BUILTIN_THEORY_ID)

        reloaded = source_catalog.load_source_catalog(self.root)
        source = next(source for source in reloaded.sources
                      if source.id == source_catalog.BUILTIN_THEORY_ID)
        self.assertEqual(source.display_label, 'User guide map')
        self.assertEqual(source.origin_path, 'index/Sections.md')
        self.assertEqual(source.parser_options, {'contentPath': 'content/Guide.md'})
        self.assertEqual(source.allowed_roles, ('reference',))
        self.assertEqual(source.items[0].prompt_reference['content_path'], 'content/Guide.md')
        manager_row = next(row for row in source_catalog.source_management_records(self.root)
                           if row['id'] == source_catalog.BUILTIN_THEORY_ID)
        self.assertTrue(manager_row['editable'])

    def test_migrated_source_removal_is_permanent_across_restart(self):
        self.builtins(theory=True)
        source_catalog.load_source_catalog(self.root)
        source_catalog.remove_manifest_source(self.root, source_catalog.BUILTIN_THEORY_ID)
        expected_manifest = {'version': 1, 'sources': []}
        self.assertEqual(json.loads((self.root / source_catalog.MANIFEST_NAME).read_text()),
                         expected_manifest)

        # A fresh catalog load models closing and reopening the picker.
        restarted = source_catalog.load_source_catalog(self.root)
        self.assertEqual([source.id for source in restarted.sources],
                         [source_catalog.BUILTIN_FILEPATH_ID])
        self.assertEqual(json.loads((self.root / source_catalog.MANIFEST_NAME).read_text()),
                         expected_manifest)

    def test_manager_marks_sources_without_selectable_rows(self):
        (self.root / 'empty-inventory.md').write_text('# Empty\n---\n', encoding='utf-8')
        source_catalog.save_manifest_source(self.root, manifest_entry(
            'empty', path='empty-inventory.md'))
        record = next(row for row in source_catalog.source_management_records(self.root)
                      if row['id'] == 'empty')
        self.assertIn('no selectable items', record['status'])

    def test_management_is_root_scoped_and_requires_the_selected_inventory(self):
        self.entry()
        source_catalog.save_manifest_source(self.root, manifest_entry())
        other = Path(self.temp.name) / 'other'
        other.mkdir()
        (other / 'FILEPATH.md').write_text('MD | Other | other.md\n', encoding='utf-8')
        (other / 'other.md').write_text('# Other\n', encoding='utf-8')
        source_catalog.save_manifest_source(other, manifest_entry(
            'extra', path='other.md', display='Other root'))
        self.assertEqual(source_catalog.source_management_records(self.root)[1]['displayName'], 'Extra files')
        self.assertEqual(source_catalog.source_management_records(other)[1]['displayName'], 'Other root')
        no_inventory = Path(self.temp.name) / 'not-a-project'
        no_inventory.mkdir()
        with self.assertRaisesRegex(ValueError, 'FILEPATH.md'):
            source_catalog.save_manifest_source(no_inventory, manifest_entry())

    def test_theory_migration_is_isolated_between_project_roots(self):
        self.builtins(theory=True)
        other = Path(self.temp.name) / 'other'
        other.mkdir()
        (other / 'FILEPATH.md').write_text('MD | Other | other.md\n', encoding='utf-8')
        (other / 'Theory_Guide.md').write_text('## Other\n', encoding='utf-8')
        (other / 'Theory_Guide_Sections.md').write_text(
            '| Section Title | Level |\n| --- | --- |\n'
            '| [Other](Theory_Guide.md#other) | H2 |\n', encoding='utf-8')
        first = source_catalog.load_source_catalog(self.root)
        second = source_catalog.load_source_catalog(other)
        self.assertIn(source_catalog.BUILTIN_THEORY_ID, {source.id for source in first.sources})
        self.assertIn(source_catalog.BUILTIN_THEORY_ID, {source.id for source in second.sources})
        first_manifest = json.loads((self.root / source_catalog.MANIFEST_NAME).read_text())
        second_manifest = json.loads((other / source_catalog.MANIFEST_NAME).read_text())
        self.assertEqual(first_manifest['sources'][0]['path'], 'Theory_Guide_Sections.md')
        self.assertEqual(second_manifest['sources'][0]['path'], 'Theory_Guide_Sections.md')
        self.assertTrue((self.root / source_catalog.THEORY_MIGRATION_MARKER).exists())
        self.assertTrue((other / source_catalog.THEORY_MIGRATION_MARKER).exists())

    def test_existing_equivalent_manifest_source_is_not_duplicated(self):
        self.builtins(theory=True)
        existing = manifest_entry(
            'my-guide-sections', path='Theory_Guide_Sections.md', display='My Guide',
            parser_type='markdown_section_table',
            options={'contentPath': 'Theory_Guide.md'}, roles=['target', 'reference'])
        write_manifest(self.root, [existing])
        catalog = source_catalog.load_source_catalog(self.root)
        self.assertEqual([source.id for source in catalog.sources], [
            source_catalog.BUILTIN_FILEPATH_ID, 'my-guide-sections'])
        manifest = json.loads((self.root / source_catalog.MANIFEST_NAME).read_text())
        self.assertEqual(manifest['sources'], [existing])
        self.assertTrue((self.root / source_catalog.THEORY_MIGRATION_MARKER).is_file())

    def test_existing_section_source_with_different_roles_keeps_legacy_selection_behavior(self):
        self.builtins(theory=True)
        existing = manifest_entry(
            'reference-guide', path='Theory_Guide_Sections.md', display='Reference only',
            parser_type='markdown_section_table',
            options={'contentPath': 'Theory_Guide.md'}, roles=['reference'])
        write_manifest(self.root, [existing])

        catalog = source_catalog.load_source_catalog(self.root)
        by_id = {source.id: source for source in catalog.sources}
        self.assertEqual(by_id['reference-guide'].allowed_roles, ('reference',))
        self.assertEqual(by_id[source_catalog.BUILTIN_THEORY_ID].allowed_roles,
                         ('target', 'reference'))
        manifest = json.loads((self.root / source_catalog.MANIFEST_NAME).read_text())
        self.assertEqual([entry['id'] for entry in manifest['sources']], [
            'reference-guide', source_catalog.BUILTIN_THEORY_ID])

    def test_malformed_manifest_blocks_migration_without_overwriting(self):
        self.builtins(theory=True)
        manifest_path = self.root / source_catalog.MANIFEST_NAME
        malformed_values = (
            '{ invalid json',
            json.dumps({'version': 2, 'sources': []}),
            json.dumps({'version': 1, 'sources': [{'id': 'incomplete'}]}),
        )
        for malformed in malformed_values:
            with self.subTest(manifest=malformed):
                manifest_path.write_text(malformed, encoding='utf-8')
                before = manifest_path.read_bytes()
                catalog = source_catalog.load_source_catalog(self.root)
                self.assertEqual(manifest_path.read_bytes(), before)
                self.assertFalse((self.root / source_catalog.THEORY_MIGRATION_MARKER).exists())
                self.assertTrue(any('Could not migrate the legacy Theory Guide source' in message
                                    and source_catalog.MANIFEST_NAME in message
                                    for message in catalog.diagnostics))
                with self.assertRaisesRegex(
                        ValueError, 'Could not migrate the legacy Theory Guide source'):
                    source_catalog.source_management_records(self.root)

    def test_invalid_source_and_content_paths_leave_manifest_unchanged(self):
        self.builtins(theory=True)
        self.entry()
        source_catalog.save_manifest_source(self.root, manifest_entry())
        before = (self.root / '.prompt_sources.json').read_bytes()
        invalid_entries = [
            manifest_entry('absolute', path=str(self.root / 'extra/FILEPATH.md')),
            manifest_entry('escape', path='../outside.md'),
            manifest_entry('missing', path='missing.md'),
            manifest_entry('no-roles', roles=[]),
            manifest_entry('bad-parser', parser_type='csv'),
        ]
        for entry in invalid_entries:
            with self.subTest(source=entry['id']):
                with self.assertRaises(ValueError):
                    source_catalog.save_manifest_source(self.root, entry)
                self.assertEqual((self.root / '.prompt_sources.json').read_bytes(), before)

        index = self.root / 'sections.md'
        index.write_text(
            '| Section Title | Level | Last Updated |\n'
            '| --- | --- | --- |\n'
            '| [Intro](guide/Guide.md#intro) | H1 | 2026-01-01 |\n'
            '| [Details](guide/Guide.md#details) | H3 | 2026-01-02 |\n', encoding='utf-8')
        (self.root / 'guide').mkdir()
        content = self.root / 'guide' / 'Guide.md'
        content.write_text('# Intro\n\n### Details\n', encoding='utf-8')
        section_entry = manifest_entry(
            'section-index', path='sections.md', display='Guide sections',
            parser_type='markdown_section_table',
            options={'contentPath': 'guide/Guide.md'}, roles=['reference'])
        saved = source_catalog.save_manifest_source(self.root, section_entry)
        loaded = source_catalog.load_source_catalog(self.root)
        self.assertIn(source_catalog.BUILTIN_THEORY_ID,
                      {source.id for source in loaded.sources})
        custom = next(source for source in loaded.sources if source.id == 'section-index')
        self.assertEqual(custom.allowed_roles, ('reference',))
        self.assertEqual(custom.items[1].prompt_reference, {
            'kind': 'section', 'index_path': 'sections.md',
            'content_path': 'guide/Guide.md', 'heading': 'Details',
            'level': 'H3', 'anchor': 'details'})
        self.assertEqual(saved['parser']['options']['contentPath'], 'guide/Guide.md')

        bad_content = dict(section_entry, id='bad-content')
        bad_content['parser'] = {'type': 'markdown_section_table',
                                 'options': {'contentPath': '../outside.md'}}
        with self.assertRaisesRegex(ValueError, 'escapes the selected project root'):
            source_catalog.save_manifest_source(self.root, bad_content)

    def test_corrupt_manifest_is_never_overwritten(self):
        self.entry()
        path = self.root / '.prompt_sources.json'
        path.write_text('{ invalid json', encoding='utf-8')
        with self.assertRaisesRegex(ValueError, 'Could not read'):
            source_catalog.save_manifest_source(self.root, manifest_entry())
        self.assertEqual(path.read_text(encoding='utf-8'), '{ invalid json')


class PickerCatalogIntegrationTests(unittest.TestCase):
    script = Path(__file__).resolve().parents[1] / 'prompt_picker.sh'

    def test_saved_theory_source_setting_tracks_stable_id_and_has_no_unrelated_fallback(self):
        shell = self.script.read_text(encoding='utf-8')
        loader_start = shell.index('catalog_load_items() {')
        loader_end = shell.index('\npicker_choice_ids_argument() {', loader_start)
        matcher_start = shell.index('catalog_source_matches_setting() {', loader_end)
        matcher_end = shell.index('\ncatalog_item_matches_role() {', matcher_start)
        functions = shell[loader_start:loader_end] + shell[matcher_start:matcher_end]
        declarations = (
            'declare -a CATALOG_SOURCE_ORDER=() CATALOG_ITEM_ORDER=()\n'
            'declare -A CATALOG_SOURCE_ID=() CATALOG_SOURCE_LABEL=() '
            'CATALOG_SOURCE_LEGACY_THEORY=() CATALOG_ITEM_SOURCE=()\n'
            'declare -A CATALOG_ITEM_LABEL=() CATALOG_ITEM_ROLES=() CATALOG_ITEM_JSON=()\n')

        with tempfile.TemporaryDirectory(prefix='picker-legacy-source-setting-') as temporary:
            root = Path(temporary)
            (root / 'FILEPATH.md').write_text('MD | Main | main.md\n', encoding='utf-8')
            (root / 'main.md').write_text('# Main\n', encoding='utf-8')
            (root / 'Theory_Guide.md').write_text('## Alpha\n', encoding='utf-8')
            (root / 'Theory_Guide_Sections.md').write_text(
                '| Section Title | Level |\n| --- | --- |\n'
                '| [Alpha](Theory_Guide.md#alpha) | H2 |\n', encoding='utf-8')

            migrated = source_catalog.load_source_catalog(root)
            source = next(source for source in migrated.sources
                          if source.id == source_catalog.BUILTIN_THEORY_ID)
            self.assertEqual(source.id, 'builtin.theory-guide-sections')
            entry = json.loads((root / source_catalog.MANIFEST_NAME).read_text())['sources'][0]
            source_catalog.save_manifest_source(
                root, dict(entry, displayName='Renamed guide'), replacing_id=source.id)

            (root / 'other_sections.md').write_text(
                '| Section Title | Level |\n| --- | --- |\n'
                '| [Other](other_guide.md#other) | H2 |\n', encoding='utf-8')
            (root / 'other_guide.md').write_text('## Other\n', encoding='utf-8')
            source_catalog.save_manifest_source(root, manifest_entry(
                'unrelated-guide', path='other_sections.md', display='Other guide sections',
                parser_type='markdown_section_table',
                options={'contentPath': 'other_guide.md'}))

            def matching_rows(catalog_json):
                runner = declarations + functions + '''
catalog_load_items || exit 2
for source_token in "${CATALOG_SOURCE_ORDER[@]}"; do
    if catalog_source_matches_setting "$source_token" Theory_Guide_Sections.md; then
        printf '%s|%s\\n' "${CATALOG_SOURCE_ID[$source_token]}" "${CATALOG_SOURCE_LABEL[$source_token]}"
    fi
done
'''
                environment = os.environ.copy()
                environment.update(FILE_PATH=str(root / 'FILEPATH.md'),
                                   SOURCE_CATALOG_JSON=catalog_json)
                result = subprocess.run(['bash', '-c', runner], cwd=root, env=environment,
                                        capture_output=True, text=True, timeout=5)
                if result.returncode:
                    self.fail(result.stderr)
                return result.stdout.splitlines()

            current = source_catalog.load_source_catalog(root)
            self.assertEqual(matching_rows(json.dumps(current.to_dict())),
                             ['builtin.theory-guide-sections|Renamed guide'])

            source_catalog.remove_manifest_source(root, source.id)
            after_removal = source_catalog.load_source_catalog(root)
            self.assertEqual(matching_rows(json.dumps(after_removal.to_dict())), [])

    def test_picker_tokens_are_stable_within_root_and_distinct_across_roots(self):
        shell = self.script.read_text(encoding='utf-8')
        start = shell.index('catalog_load_items() {')
        end = shell.index('\ncopy_and_paste_prompt() {', start)
        functions = shell[start:end]
        declarations = (
            'declare -a CATALOG_SOURCE_ORDER=() CATALOG_ITEM_ORDER=()\n'
            'declare -A CATALOG_SOURCE_ID=() CATALOG_SOURCE_LABEL=() CATALOG_SOURCE_LEGACY_THEORY=() CATALOG_ITEM_SOURCE=()\n'
            'declare -A CATALOG_ITEM_LABEL=() CATALOG_ITEM_ROLES=() CATALOG_ITEM_JSON=()\n')

        with tempfile.TemporaryDirectory(prefix='picker-root-identity-') as temporary:
            base = Path(temporary)
            roots = [base / 'first', base / 'second']
            for root in roots:
                root.mkdir()
                (root / 'FILEPATH.md').write_text(
                    'CPP | Shared | shared.cpp\n', encoding='utf-8')

            def tokens_for(root):
                catalog_json = json.dumps(
                    source_catalog.load_source_catalog(root).to_dict(), ensure_ascii=False)
                runner = declarations + functions + (
                    '\ncatalog_load_items || exit 10\n'
                    'printf "%s\\n%s\\n" "${CATALOG_SOURCE_ORDER[0]}" '
                    '"${CATALOG_ITEM_ORDER[0]}"\n')
                environment = os.environ.copy()
                environment.update(FILE_PATH=str(root / 'FILEPATH.md'),
                                   SOURCE_CATALOG_JSON=catalog_json)
                result = subprocess.run(['bash', '-c', runner], cwd=root, env=environment,
                                        capture_output=True, text=True, timeout=5)
                if result.returncode != 0:
                    self.fail(result.stderr)
                return result.stdout.splitlines()

            first = tokens_for(roots[0])
            first_again = tokens_for(roots[0])
            second = tokens_for(roots[1])
            self.assertEqual(first, first_again)
            self.assertNotEqual(first[0], second[0])
            self.assertNotEqual(first[1], second[1])

    def test_test_mode_suppresses_notifications_and_errors_wait_once_when_enabled(self):
        shell = self.script.read_text(encoding='utf-8')
        start = shell.index('report_prompt_error() {')
        end = shell.index('\ncatalog_load_items() {', start)
        function = shell[start:end]
        with tempfile.TemporaryDirectory(prefix='picker-notification-test-') as temporary:
            root = Path(temporary)
            bindir = root / 'bin'
            bindir.mkdir()
            log = root / 'notifications.log'
            notifier = bindir / 'notify-send'
            notifier.write_text('#!/bin/sh\nprintf "%s\\n" "$*" >> "$NOTIFY_LOG"\n',
                                encoding='utf-8')
            notifier.chmod(0o755)
            environment = os.environ.copy()
            environment.update(PATH=str(bindir) + os.pathsep + environment.get('PATH', ''),
                               NOTIFY_LOG=str(log), PICKER_TEST_MODE='1')
            suppressed = subprocess.run(['bash', '-c', function + '\nreport_prompt_error "once"'],
                                         env=environment, capture_output=True, text=True, timeout=5)
            self.assertEqual(suppressed.stderr.count('Prompt Picker error: once'), 1)
            self.assertFalse(log.exists())

            environment.pop('PICKER_TEST_MODE')
            visible = subprocess.run(['bash', '-c', function + '\nreport_prompt_error "once"'],
                                     env=environment, capture_output=True, text=True, timeout=5)
            self.assertEqual(visible.stderr.count('Prompt Picker error: once'), 1)
            self.assertEqual(log.read_text(encoding='utf-8').splitlines(),
                             ['--wait Prompt Picker error once -i dialog-error'])


class RootDiscoveryTests(unittest.TestCase):
    script = Path(__file__).resolve().parents[1] / 'prompt_picker.sh'
    ui = script.with_name('picker_ui.py')
    catalog = script.with_name('source_catalog.py')

    def make_environment(self, base):
        tool = base / 'tool'
        cwd = base / 'cwd'
        process_root = base / 'process'
        bindir = base / 'bin'
        for directory in (tool, cwd, process_root, bindir):
            directory.mkdir()
        for directory in (tool, cwd, process_root):
            (directory / 'file_path.md').write_text('legacy lowercase\n', encoding='utf-8')
            (directory / 'file_path').write_text('legacy no extension\n', encoding='utf-8')
            (directory / 'file_path.txt').write_text('legacy text\n', encoding='utf-8')
            (directory / 'Theory_Guide_Sections.md').write_text('index only\n', encoding='utf-8')
            (directory / '.prompt_sources.json').write_text(
                json.dumps({'version': 1, 'sources': []}), encoding='utf-8')
        shutil.copyfile(self.script, tool / 'prompt_picker.sh')
        shutil.copyfile(self.ui, tool / 'picker_ui.py')
        shutil.copyfile(self.catalog, tool / 'source_catalog.py')
        shutil.copyfile(self.ui.with_name('prompt_assembly.py'), tool / 'prompt_assembly.py')

        real_python = Path(sys.executable)
        python_stub = bindir / 'python3'
        python_stub.write_text(
            '#!/bin/bash\n'
            'if [[ "${1:-}" == */source_catalog.py ]]; then\n'
            '    exec "$REAL_PYTHON" "$@"\n'
            'fi\n'
            'title=""; previous=""\n'
            'for argument in "$@"; do\n'
            '    if [[ "$previous" == "-p" ]]; then title="$argument"; break; fi\n'
            '    previous="$argument"\n'
            'done\n'
            'input=$(cat)\n'
            'printf "TITLE=%s\\n%s\\n--REQUEST--\\n" "$title" "$input" >> "$MENU_LOG"\n'
            'if [[ "$title" == "Select project inventory:" ]]; then printf "0\\n"; fi\n',
            encoding='utf-8')
        python_stub.chmod(0o755)
        xdotool_stub = bindir / 'xdotool'
        xdotool_stub.write_text('#!/bin/sh\nprintf "%s\\n" "$TEST_WINDOW_PID"\n', encoding='utf-8')
        xdotool_stub.chmod(0o755)
        return tool, cwd, process_root, bindir, real_python

    @staticmethod
    def add_inventory(directory, label='Project'):
        (directory / 'FILEPATH.md').write_text(f'MD | {label} | file.md\n', encoding='utf-8')

    def run_picker(self, base, tool, cwd, bindir, real_python, active_pid=''):
        log = base / 'menus.log'
        log.unlink(missing_ok=True)
        env = os.environ.copy()
        env.update({
            'PICKER_TEST_MODE': '1', 'PICKER_WORKER': '1',
            'PICKER_ACTIVE_WIN': 'test-window' if active_pid else '',
            'TEST_WINDOW_PID': active_pid, 'REAL_PYTHON': str(real_python),
            'MENU_LOG': str(log), 'PATH': str(bindir) + os.pathsep + env.get('PATH', ''),
            'XDG_CONFIG_HOME': str(base / 'config'),
        })
        result = subprocess.run(['bash', str(tool / 'prompt_picker.sh')], cwd=cwd,
                                env=env, capture_output=True, text=True, timeout=10)
        self.assertEqual(result.returncode, 0, result.stderr)
        records = []
        if log.exists():
            for chunk in log.read_text(encoding='utf-8').split('--REQUEST--\n'):
                if not chunk.strip():
                    continue
                title, _, items = chunk.partition('\n')
                records.append((title.removeprefix('TITLE='), items.rstrip('\n')))
        return records

    def test_exact_name_is_required_in_cwd_process_tree_and_script_directory(self):
        with tempfile.TemporaryDirectory(prefix='picker-root-discovery-') as tmp:
            base = Path(tmp)
            tool, cwd, process_root, bindir, real_python = self.make_environment(base)
            sleeper = subprocess.Popen(['sleep', '30'], cwd=process_root)
            self.addCleanup(lambda: (sleeper.terminate(), sleeper.wait()))

            for origin in ('cwd', 'process', 'script'):
                with self.subTest(origin=origin):
                    for candidate_directory in (cwd, process_root, tool):
                        (candidate_directory / 'FILEPATH.md').unlink(missing_ok=True)
                    directory = {'cwd': cwd, 'process': process_root, 'script': tool}[origin]
                    active_pid = str(sleeper.pid) if origin == 'process' else ''
                    missing = self.run_picker(base, tool, cwd, bindir, real_python, active_pid)
                    self.assertNotIn('Select File or Action:', [title for title, _ in missing])
                    self.assertIn('No file list found:', [title for title, _ in missing])

                    self.add_inventory(directory, origin)
                    found = self.run_picker(base, tool, cwd, bindir, real_python, active_pid)
                    self.assertIn('Select File or Action:', [title for title, _ in found])

    def test_multiple_exact_inventories_keep_the_existing_root_choice(self):
        with tempfile.TemporaryDirectory(prefix='picker-root-choice-') as tmp:
            base = Path(tmp)
            tool, cwd, _, bindir, real_python = self.make_environment(base)
            self.add_inventory(cwd, 'Current')
            self.add_inventory(tool, 'Tool')
            records = self.run_picker(base, tool, cwd, bindir, real_python)
            choice = next(items for title, items in records if title == 'Select project inventory:')
            self.assertIn(str(cwd / 'FILEPATH.md'), choice)
            self.assertIn(str(tool / 'FILEPATH.md'), choice)


if __name__ == '__main__':
    unittest.main()
