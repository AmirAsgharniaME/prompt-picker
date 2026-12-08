import unittest
import base64
from pathlib import Path

import prompt_assembly as assembly


class MappingMarkerTests(unittest.TestCase):
    def test_bundled_mapping_prompts_use_explicit_markers(self):
        catalog = Path(__file__).resolve().parents[1] / 'default-prompts.tsv'
        bodies = {}
        for line in catalog.read_text(encoding='utf-8').splitlines():
            fields = line.split('\t')
            if len(fields) > 7 and fields[0] in ('git.rename', 'git.move', 'RM0iJ669cLWI'):
                bodies[fields[0]] = base64.b64decode(fields[7]).decode('utf-8')
        self.assertEqual(len(bodies), 3)
        for prompt_id in ('git.rename', 'git.move'):
            self.assertIn(assembly.INPUT_MAPPING_PLACEHOLDER, bodies[prompt_id])
            self.assertNotIn(assembly.DEFAULT_INPUT_PLACEHOLDER, bodies[prompt_id])
        self.assertIn(assembly.REFERENCE_MAPPING_PLACEHOLDER, bodies['RM0iJ669cLWI'])
        self.assertNotIn(assembly.REFERENCE_ITEMS_PLACEHOLDER, bodies['RM0iJ669cLWI'])

    def test_independent_markers_and_preview_with_runtime_values(self):
        body = ('{{TARGET_ITEMS}}|{{USER_INPUT}}|{{REFERENCE_ITEMS}}|'
                '{{PER_TARGET_INPUT_MAPPING}}|{{PER_TARGET_REFERENCE_MAPPING}}')
        values = dict(target_references='target', reference_items='reference',
                      user_input='input', input_mapping='target -> input',
                      reference_mapping='target -> reference')
        expected = 'target|input|reference|target -> input|target -> reference'
        self.assertEqual(assembly.assemble_prompt(body, requires_user_input=True, **values), expected)
        context = dict(values, targets='Yes', references='Yes', requires_user_input='Yes',
                       per_target_user_input='Yes', reference_per_target='Yes')
        self.assertEqual(assembly.sample_assembly(body, context)[1], expected)

    def test_mapping_only_and_absent_markers(self):
        values = dict(target_references='standalone target', reference_items='reference',
                      user_input='input', input_mapping='mapped target -> input',
                      reference_mapping='mapped target -> reference')
        self.assertEqual(assembly.assemble_prompt(
            '{{PER_TARGET_INPUT_MAPPING}} / {{PER_TARGET_REFERENCE_MAPPING}}',
            requires_user_input=True, **values),
            'mapped target -> input / mapped target -> reference')
        self.assertEqual(assembly.assemble_prompt('Body', requires_user_input=True, **values), 'Body')
        self.assertEqual(assembly.assemble_prompt(
            '{{PER_TARGET_INPUT_MAPPING}}{{PER_TARGET_REFERENCE_MAPPING}}',
            target_references='', reference_items=''), '')

    def test_disabled_preview_preserves_unavailable_markers(self):
        body = '{{PER_TARGET_INPUT_MAPPING}} {{PER_TARGET_REFERENCE_MAPPING}}'
        self.assertEqual(assembly.sample_assembly(body, {})[1], body)
        context = dict(targets='Yes', references='Yes', requires_user_input='Yes',
                       per_target_user_input='Yes', reference_per_target='Yes',
                       input_mapping='', reference_mapping='')
        self.assertEqual(assembly.sample_assembly(body, context)[1], body)


if __name__ == '__main__':
    unittest.main()
