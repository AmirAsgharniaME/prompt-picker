#!/usr/bin/env python3
"""Resolve the project context for the window active when the picker launches."""

import argparse
import os
from pathlib import Path
import re
import subprocess
import sys
import unicodedata


SHELL_NAMES = {
    'bash', 'zsh', 'fish', 'sh', 'dash', 'ksh', 'mksh', 'tcsh', 'csh',
    'nu', 'nushell',
}
TERMINAL_PREFIXES = (
    'alacritty', 'blackbox', 'contour', 'foot', 'gnome-terminal', 'kitty',
    'konsole', 'mate-terminal', 'ptyxis', 'sakura', 'st', 'tabby', 'terminator',
    'tilix', 'urxvt', 'wezterm', 'xfce4-terminal', 'xterm',
)


def _process_record(path):
    try:
        stat = Path(path, 'stat').read_text(encoding='utf-8')
        close = stat.rfind(')')
        if close < 0:
            return None
        fields = stat[close + 1:].split()
        if len(fields) < 2:
            return None
        parent_pid = int(fields[1])
        tty_number = int(fields[4]) if len(fields) > 4 else 0
        comm = stat[stat.find('(') + 1:close]
        try:
            executable = os.path.basename(os.readlink(Path(path, 'exe')))
        except OSError:
            executable = comm
        return (parent_pid, comm, executable, tty_number)
    except (OSError, ValueError):
        return None


def _process_table(proc_root):
    """Return process parent/name records from a proc-style directory."""
    records = {}
    try:
        entries = os.scandir(proc_root)
    except OSError:
        return records

    with entries:
        for entry in entries:
            if entry.name.isdigit():
                record = _process_record(entry.path)
                if record is not None:
                    records[int(entry.name)] = record
    return records


def _read_process_cwd(pid, proc_root):
    try:
        cwd = os.readlink(Path(proc_root, str(pid), 'cwd'))
    except OSError:
        return None
    if not os.path.isabs(cwd) or cwd.endswith(' (deleted)'):
        return None
    try:
        resolved = Path(cwd).resolve(strict=True)
    except OSError:
        return None
    return str(resolved) if resolved.is_dir() else None


def _title_cwd_score(window_title, cwd):
    """Score how strongly a terminal title identifies one child shell CWD."""
    if not window_title or not cwd:
        return 0
    title = unicodedata.normalize('NFKC', window_title).casefold().replace('\\', '/')
    path = os.path.normpath(cwd).casefold().replace('\\', '/')
    candidates = [path]
    home = str(Path.home()).casefold().replace('\\', '/')
    if path.startswith(home.rstrip('/') + '/'):
        candidates.append('~/' + path[len(home.rstrip('/')) + 1:])
    for candidate in candidates:
        if candidate and candidate in title:
            return 10000 + len(candidate)

    basename = os.path.basename(path)
    if basename:
        match = re.search(r'(?<![a-z0-9])' + re.escape(basename) + r'(?![a-z0-9])', title)
        if match:
            return 100 + len(basename)
    return 0


def resolve_active_cwd(window_pid, proc_root='/proc', window_title=None):
    """Read the active window CWD, matching shared terminal PIDs by window title."""
    try:
        pid = int(window_pid)
    except (TypeError, ValueError):
        return None
    if pid <= 0:
        return None

    active = _process_record(Path(proc_root, str(pid)))
    if active is None:
        return None

    comm = active[1].casefold()
    executable = active[2].casefold()
    is_terminal = any(name.startswith(prefix) for name in (comm, executable)
                      for prefix in TERMINAL_PREFIXES)

    if comm in SHELL_NAMES or executable in SHELL_NAMES:
        return _read_process_cwd(pid, proc_root)

    if is_terminal:
        records = _process_table(proc_root)
        if pid not in records:
            return None
        parent_map = {}
        for child_pid, (parent_pid, _comm, _executable, _tty_number) in records.items():
            parent_map.setdefault(parent_pid, []).append(child_pid)
        shells_by_tty = {}
        pending = [(pid, 0)]
        visited = set()
        while pending:
            current_pid, depth = pending.pop()
            if current_pid in visited:
                continue
            visited.add(current_pid)
            record = records.get(current_pid)
            if record is None:
                continue
            current_comm = record[1].casefold()
            current_executable = record[2].casefold()
            if current_comm in SHELL_NAMES or current_executable in SHELL_NAMES:
                tty_number = record[3]
                session_key = tty_number if tty_number else ('pid', current_pid)
                shells_by_tty.setdefault(session_key, []).append((depth, current_pid))
            pending.extend((child_pid, depth + 1)
                           for child_pid in parent_map.get(current_pid, ()))

        candidates = {}
        for shells in shells_by_tty.values():
            _depth, shell_pid = max(shells)
            shell_cwd = _read_process_cwd(shell_pid, proc_root)
            if shell_cwd:
                candidates[shell_cwd] = max(
                    candidates.get(shell_cwd, (0, 0)), (_depth, shell_pid))
        if len(candidates) == 1:
            return next(iter(candidates))
        if candidates and window_title:
            scored = [(_title_cwd_score(window_title, cwd), cwd)
                      for cwd in candidates]
            best_score = max(score for score, _cwd in scored)
            best = [cwd for score, cwd in scored if score == best_score and score > 0]
            if len(best) == 1:
                return best[0]
        if candidates:
            # The terminal server may represent several windows. An ambiguous
            # match must fall back to launch CWD instead of another window's shell.
            return None

    return _read_process_cwd(pid, proc_root)


def resolve_project_root(cwd, git_executable='git'):
    """Return the Git root containing cwd, or cwd itself outside a repository."""
    if not cwd:
        return None
    try:
        directory = Path(cwd).resolve(strict=True)
    except (OSError, RuntimeError):
        return None
    if not directory.is_dir():
        return None

    try:
        result = subprocess.run(
            [git_executable, '-C', str(directory), 'rev-parse', '--show-toplevel'],
            check=True, capture_output=True, text=True)
        output = result.stdout.strip()
        if not output:
            return str(directory)
        git_root = Path(output).resolve(strict=True)
        if git_root.is_dir():
            return str(git_root)
    except (OSError, subprocess.CalledProcessError, RuntimeError):
        pass
    return str(directory)


def resolve_window_project_root(window_pid=None, fallback_cwd=None,
                                proc_root='/proc', git_executable='git',
                                window_title=None):
    """Resolve active-window project context with an explicit CWD fallback."""
    active_cwd = resolve_active_cwd(
        window_pid, proc_root=proc_root, window_title=window_title)
    for candidate in (active_cwd, fallback_cwd):
        root = resolve_project_root(candidate, git_executable)
        if root:
            return root
    return None


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--window-pid')
    parser.add_argument('--window-title')
    parser.add_argument('--fallback-cwd')
    args = parser.parse_args(argv)
    root = resolve_window_project_root(
        args.window_pid, args.fallback_cwd, window_title=args.window_title)
    if root:
        print(root)
        return 0
    print('Prompt Picker could not determine a project directory.', file=sys.stderr)
    return 1


if __name__ == '__main__':
    raise SystemExit(main())
