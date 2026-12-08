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
