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

    def test_optional_tokens_render_with_content_and_disappear_when_empty(self):
        cases = (('target_references', '{{TARGET_FILES_OPTIONAL}}', 'TARGET VALUE'),
                 ('reference_items', '{{REFERENCE_ITEMS_OPTIONAL}}', 'REFERENCE VALUE'),
                 ('user_input', '{{USER_INPUT_OPTIONAL}}', 'INPUT VALUE'),
                 ('git_diff', '{{GIT_DIFF_OPTIONAL}}', 'DIFF VALUE'),
                 ('git_status', '{{GIT_STATUS_OPTIONAL}}', 'STATUS VALUE'))
        for key, marker, value in cases:
            with self.subTest(marker=marker):
                body = 'before' + marker + 'after' + marker
                context = dict(self.context)
                self.assertEqual(prompt_assembly.assemble_prompt(body, **context).count(value), 2)
                context[key] = ''
                self.assertEqual(prompt_assembly.assemble_prompt(body, **context), 'beforeafter')

    def test_independent_optional_tokens_remove_empty_lines(self):
        body = 'Start\n{{TARGET_FILES_OPTIONAL}}\n{{USER_INPUT_OPTIONAL}}\nEnd'
        context = dict(target_references='', reference_items='', user_input='hello',
                       requires_user_input=True, optional_components={'TARGET', 'INPUT'})
        expected = 'Start\nhello\nEnd'
        self.assertEqual(prompt_assembly.assemble_prompt(body, **context), expected)
        preview = dict(targets='No', requires_user_input='Yes', user_input='hello')
        self.assertEqual(prompt_assembly.sample_assembly(body, preview)[1], expected)

    def test_optional_preview_retains_unresolved_tokens_with_format(self):
        context = dict(targets='Yes', references='Yes', requires_user_input='Yes',
                       git_diff='Yes', git_status='Yes', input_format='backticks')
        body = ' '.join(prompt_assembly.OPTIONAL_PLACEHOLDERS)
        preview = prompt_assembly.sample_assembly(body, context)[1]
        for marker in prompt_assembly.OPTIONAL_PLACEHOLDERS:
            self.assertIn(marker, preview)
        self.assertIn('`{{USER_INPUT_OPTIONAL}}`', preview)

    def test_optional_tokens_match_ordinary_formatting(self):
        for optional, standard in prompt_assembly.OPTIONAL_PLACEHOLDERS.items():
            for content_format in prompt_assembly.CONTENT_FORMATS:
                with self.subTest(token=optional, content_format=content_format):
                    context = dict(self.context, target_format=content_format,
                                   reference_format=content_format, input_format=content_format,
                                   git_diff_format=content_format, git_status_format=content_format)
                    self.assertEqual(prompt_assembly.assemble_prompt(optional, **context),
                                     prompt_assembly.assemble_prompt(standard, **context))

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
