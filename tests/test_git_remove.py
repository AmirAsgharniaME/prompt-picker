import tempfile
import unittest
from pathlib import Path

import test_picker_ui


class GitRemoveActionTests(unittest.TestCase):
    def run_remove(self, cancel=False):
        harness = test_picker_ui.PromptDeleteFlowTests(methodName='runTest')
        with tempfile.TemporaryDirectory(prefix='picker-remove-') as directory:
            root = Path(directory)
            project = root / 'project'
            project.mkdir()
            (project / 'chosen.txt').write_text('chosen')
            (project / 'other.txt').write_text('other')

            cancelled = False

            def choose(request, _index):
                nonlocal cancelled
                title = harness.menu_title(request)
                if title == 'Prompts:':
                    return None if cancelled else '1. Git'
                if title == '1. Git:':
                    return None if cancelled else '2'
                if title == 'Select Files/Folders To Remove project items:':
                    if cancel:
                        cancelled = True
                        return None
                    item = next(item for item in request['items'] if 'chosen.txt' in item)
                    return test_picker_ui.stable_answer(request, item)
                if title == 'Prompt action:':
                    return 'Generate prompt'
                return None

            requests, process = harness.run_picker(root / 'config', choose, project)
            return [harness.menu_title(request) for request in requests], process.stdout

    def test_remove_uses_catalog_body_and_selected_target(self):
        titles, output = self.run_remove()
        self.assertIn('Select Files/Folders To Remove project items:', titles)
        self.assertIn('the file `chosen.txt`', output)
        self.assertIn('`git rm`', output)
        self.assertIn('Do not remove, modify, or stage any unselected files.', output)
        self.assertIn('`git status`', output)
        self.assertNotIn('other.txt', output)

    def test_cancel_target_selection_stops_before_confirmation(self):
        titles, output = self.run_remove(cancel=True)
        self.assertIn('Select Files/Folders To Remove project items:', titles)
        self.assertNotIn('Prompt action:', titles)
        self.assertEqual(output, '')


if __name__ == '__main__':
    unittest.main()
