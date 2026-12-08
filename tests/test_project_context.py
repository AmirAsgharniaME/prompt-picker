import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

import project_context
import picker_ui


class ProjectContextTests(unittest.TestCase):
    def test_resolves_git_root_for_a_directory_inside_repository(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary, 'repository')
            nested = root / 'src' / 'module'
            nested.mkdir(parents=True)
            result = subprocess.CompletedProcess(
                args=[], returncode=0, stdout=f'{root}\n', stderr='')

            with patch.object(project_context.subprocess, 'run', return_value=result) as run:
                resolved = project_context.resolve_project_root(nested)

        self.assertEqual(resolved, str(root.resolve()))
        self.assertEqual(run.call_args.args[0], [
            'git', '-C', str(nested.resolve()), 'rev-parse', '--show-toplevel'])

    def test_uses_cwd_when_git_root_cannot_be_resolved(self):
        with tempfile.TemporaryDirectory() as cwd:
            with patch.object(project_context.subprocess, 'run',
                              side_effect=subprocess.CalledProcessError(128, ['git'])):
                self.assertEqual(project_context.resolve_project_root(cwd),
                                 str(Path(cwd).resolve()))

    def test_reads_active_process_cwd_from_proc(self):
        with tempfile.TemporaryDirectory() as temporary:
            proc_root = Path(temporary, 'proc')
            cwd = Path(temporary, 'active project')
            cwd.mkdir()
            self._write_process(proc_root, 20, 'editor', 1, cwd)

            with patch.object(project_context, '_process_table') as process_table:
                self.assertEqual(project_context.resolve_active_cwd(20, proc_root),
                                 str(cwd.resolve()))
                process_table.assert_not_called()

    def test_terminal_context_uses_deepest_child_shell_cwd(self):
        with tempfile.TemporaryDirectory() as temporary:
            proc_root = Path(temporary, 'proc')
            terminal_cwd = Path(temporary, 'terminal')
            first_shell_cwd = Path(temporary, 'first shell')
            nested_shell_cwd = Path(temporary, 'nested shell')
            for directory in (terminal_cwd, first_shell_cwd, nested_shell_cwd):
                directory.mkdir()
            self._write_process(proc_root, 30, 'gnome-terminal-server', 1,
                                terminal_cwd)
            self._write_process(proc_root, 31, 'bash', 30, first_shell_cwd,
                                tty_number=1001)
            self._write_process(proc_root, 32, 'zsh', 31, nested_shell_cwd,
                                tty_number=1001)

            self.assertEqual(project_context.resolve_active_cwd(30, proc_root),
                             str(nested_shell_cwd.resolve()))

    def test_shared_terminal_server_matches_each_window_title_to_its_shell(self):
        with tempfile.TemporaryDirectory() as temporary:
            proc_root = Path(temporary, 'proc')
            server_cwd = Path(temporary, 'terminal server')
            prompt_picker = Path(temporary, 'prompt-picker')
            cfd_toolkit = Path(temporary, 'cfd-toolkit')
            for directory in (server_cwd, prompt_picker, cfd_toolkit):
                directory.mkdir()
            self._write_process(proc_root, 40, 'gnome-terminal-server', 1,
                                server_cwd)
            self._write_process(proc_root, 41, 'bash', 40, prompt_picker,
                                tty_number=2001)
            self._write_process(proc_root, 42, 'bash', 40, cfd_toolkit,
                                tty_number=2002)

            self.assertEqual(project_context.resolve_active_cwd(
                40, proc_root, 'Prompt Picker — prompt-picker'),
                str(prompt_picker.resolve()))
            self.assertEqual(project_context.resolve_active_cwd(
                40, proc_root, 'Prompt Picker — cfd-toolkit'),
                str(cfd_toolkit.resolve()))
            self.assertIsNone(project_context.resolve_active_cwd(40, proc_root))

    def test_missing_active_process_falls_back_to_launch_cwd(self):
        with tempfile.TemporaryDirectory() as cwd:
            with patch.object(project_context.subprocess, 'run',
                              side_effect=FileNotFoundError('git unavailable')):
                self.assertEqual(project_context.resolve_window_project_root(
                    window_pid=None, fallback_cwd=cwd), str(Path(cwd).resolve()))

    def test_window_title_shows_folder_name_or_clear_fallback(self):
        self.assertEqual(picker_ui.project_context_title('/work/my-project'),
                         'Prompt Picker — my-project')
        self.assertEqual(picker_ui.project_context_title(None),
                         'Prompt Picker — Context unavailable')

    def test_launch_context_uses_captured_window_and_fallback(self):
        environment = {'PICKER_ACTIVE_PID': '42', 'PICKER_ACTIVE_TITLE': 'terminal',
                       'PICKER_LAUNCH_CWD': '/launch'}
        with patch.object(project_context, 'resolve_window_project_root',
                          return_value='/project') as resolve:
            self.assertEqual(picker_ui.resolve_launch_context(environment), '/project')
        resolve.assert_called_once_with('42', '/launch', window_title='terminal')

    def test_launch_context_falls_back_if_resolution_fails(self):
        with tempfile.TemporaryDirectory() as cwd:
            with patch.object(project_context, 'resolve_window_project_root',
                              side_effect=OSError('unavailable')):
                self.assertEqual(picker_ui.resolve_launch_context(
                    {'PICKER_LAUNCH_CWD': cwd}), str(Path(cwd).resolve()))

    @staticmethod
    def _write_process(proc_root, pid, comm, parent_pid, cwd, tty_number=0):
        process_dir = Path(proc_root, str(pid))
        process_dir.mkdir(parents=True)
        # Linux stat has state and parent PID immediately after the final ')'.
        Path(process_dir, 'stat').write_text(
            f'{pid} ({comm}) S {parent_pid} 0 0 {tty_number} 0\n',
            encoding='utf-8')
        os.symlink(cwd, Path(process_dir, 'cwd'))


if __name__ == '__main__':
    unittest.main()
