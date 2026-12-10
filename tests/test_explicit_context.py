import unittest

import prompt_assembly


class ExplicitContextTests(unittest.TestCase):
    def setUp(self):
        self.context = dict(
            requires_user_input=True, user_input='INPUT VALUE',
            target_references='TARGET VALUE', reference_items='REFERENCE VALUE',
            git_diff='DIFF VALUE', git_status='STATUS VALUE')

    def test_body_without_markers_is_unchanged(self):
        body = '  Body without markers.\n\n'
        self.assertEqual(prompt_assembly.assemble_prompt(body, **self.context), body)

    def test_optional_sections_render_only_with_content(self):
        cases = (('TARGET', 'target_references', '{{TARGET_ITEMS}}', 'TARGET VALUE'),
                 ('REFERENCE', 'reference_items', '{{REFERENCE_ITEMS}}', 'REFERENCE VALUE'),
                 ('INPUT', 'user_input', '{{USER_INPUT}}', 'INPUT VALUE'),
                 ('GIT_DIFF', 'git_diff', '{{GIT_DIFF}}', 'DIFF VALUE'),
                 ('GIT_STATUS', 'git_status', '{{GIT_STATUS}}', 'STATUS VALUE'))
        for name, key, marker, value in cases:
            with self.subTest(name=name):
                body = 'before{{#OPTIONAL_' + name + '}}Section: ' + marker + '{{/OPTIONAL_' + name + '}}after'
                context = dict(self.context, optional_components={name})
                self.assertIn(value, prompt_assembly.assemble_prompt(body, **context))
                context[key] = ''
                self.assertEqual(prompt_assembly.assemble_prompt(body, **context), 'beforeafter')
                context.pop('optional_components')
                self.assertIn('{{#OPTIONAL_' + name + '}}',
                              prompt_assembly.assemble_prompt(body, **context))

    def test_nested_optional_sections_and_unmatched_markers(self):
        body = '{{#OPTIONAL_TARGET}}A{{#OPTIONAL_REFERENCE}}B{{/OPTIONAL_REFERENCE}}C{{/OPTIONAL_TARGET}}'
        self.assertEqual(prompt_assembly.render_optional_sections(
            body, {'TARGET': True, 'REFERENCE': False}), 'AC')
        self.assertEqual(prompt_assembly.render_optional_sections(
            '{{#OPTIONAL_TARGET}}unclosed', {'TARGET': False}),
            '{{#OPTIONAL_TARGET}}unclosed')

    def test_independent_sections_remove_whole_lines(self):
        body = ('Start\n{{#OPTIONAL_TARGET}}\nTarget: {{TARGET_ITEMS}}\n'
                '{{/OPTIONAL_TARGET}}\n{{#OPTIONAL_INPUT}}Input: {{USER_INPUT}}'
                '{{/OPTIONAL_INPUT}}\nEnd')
        context = dict(target_references='', reference_items='', user_input='hello',
                       requires_user_input=True, optional_components={'TARGET', 'INPUT'})
        expected = 'Start\nInput: hello\nEnd'
        self.assertEqual(prompt_assembly.assemble_prompt(body, **context), expected)
        preview = dict(targets='Yes', requires_user_input='Yes', target_optional='Yes',
                       input_optional='Yes', user_input='hello')
        self.assertEqual(prompt_assembly.sample_assembly(body, preview)[1], expected)

    def test_each_context_requires_its_own_marker(self):
        markers = {
            '{{TARGET_ITEMS}}': 'TARGET VALUE',
            '{{REFERENCE_ITEMS}}': 'REFERENCE VALUE',
            '{{USER_INPUT}}': 'INPUT VALUE',
            '{{GIT_DIFF}}': 'DIFF VALUE',
            '{{GIT_STATUS}}': 'STATUS VALUE',
        }
        for marker, expected in markers.items():
            with self.subTest(marker=marker):
                result = prompt_assembly.assemble_prompt(marker, **self.context)
                self.assertIn(expected, result)
                for other, value in markers.items():
                    if other != marker:
                        self.assertNotIn(value, result)

    def test_preview_does_not_invent_unmarked_context(self):
        context = {'targets': 'Yes', 'references': 'Yes',
                   'requires_user_input': 'Yes', 'git_diff': 'Yes',
                   'git_status': 'Yes'}
        self.assertEqual(prompt_assembly.sample_assembly('Body', context)[1], 'Body')

    def test_legacy_placement_values_do_not_inject_context(self):
        for placement in ('top', 'bottom'):
            with self.subTest(placement=placement):
                self.assertEqual(prompt_assembly.assemble_prompt(
                    'Body', **self.context, input_placement=placement,
                    target_placement=placement, reference_placement=placement,
                    git_diff_placement=placement, git_status_placement=placement), 'Body')
