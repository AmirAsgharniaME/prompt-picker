import unittest
from unittest import mock

import prompt_assembly


class DirectoryDescriptionTests(unittest.TestCase):
    def test_directory_targets_and_references(self):
        cases = (
            ('src', 'the folder "src" in the root of the project'),
            ('src/utils', 'the folder "utils" at path "src/utils"'),
        )
        for path, description in cases:
            candidate = {'item': {'prompt_reference': {'kind': 'directory', 'path': path}}}
            with self.subTest(path=path):
                target = prompt_assembly.format_candidate_context([candidate], 'target')
                reference = prompt_assembly.format_candidate_context([candidate], 'reference')
                self.assertEqual(target, description)
                self.assertIn(description + ' (read-only)', reference)
                assembled = prompt_assembly.assemble_prompt(
                    '{{TARGET_ITEMS}} | {{REFERENCE_ITEMS}}',
                    target_references=target, source_references=reference)
                self.assertEqual(assembled, target + ' | ' + reference)

    def test_project_root_description(self):
        candidate = {'item': {'prompt_reference': {'kind': 'directory', 'path': '.'}}}
        with mock.patch.dict('os.environ', {'PICKER_PROJECT_ROOT': '/tmp/example-project'}):
            self.assertEqual(prompt_assembly.format_candidate_context([candidate], 'target'),
                             'the project root folder (named "example-project")')
