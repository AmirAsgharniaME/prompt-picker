#!/usr/bin/env python3
"""Render selected project candidate identifiers for direct paste."""
import json
from pathlib import Path, PurePosixPath
import sys
import project_candidate_scanner


SOURCE_LABELS = {
    'tree': 'Entire Project Tree',
    'markdown': 'Markdown Files and Sections',
    'git_changed': 'Git Changed Files',
    'git_branches': 'Git Branches',
}


def format_directory_trees(root, records):
    if not records:
        raise ValueError('Empty directory selection')
    scan = project_candidate_scanner.scan_project_candidates(root)
    if not scan.sources:
        raise ValueError('Project root is unavailable')
    items = scan.sources[0].candidates
    directories = {item.locator['path'] for item in items
                   if item.locator['kind'] == 'directory'}
    children = {}
    for item in items:
        kind = item.locator['kind']
        if kind not in ('directory', 'file') or item.locator['path'] == '.':
            continue
        path = PurePosixPath(item.locator['path'])
        children.setdefault(str(path.parent), []).append((path.name, kind, str(path)))

    def render(path, prefix, lines):
        entries = children.get(path, [])
        for index, (name, kind, child) in enumerate(entries):
            last = index == len(entries) - 1
            lines.append(prefix + ('└── ' if last else '├── ') + name +
                         ('/' if kind == 'directory' else ''))
            if kind == 'directory':
                render(child, prefix + ('    ' if last else '│   '), lines)

    blocks = []
    for record in records:
        item = record['item']
        locator = item['prompt_reference']
        path = locator.get('path')
        if (locator.get('kind') != 'directory' or path not in directories or
                'tree' not in item.get('available_sources', ())):
            raise ValueError('Invalid directory selection')
        lines = ['=== Directory tree for ' + json.dumps(path, ensure_ascii=False) + ' ===', '.']
        render(path, '', lines)
        blocks.append('\n'.join(lines))
    return '\n\n'.join(blocks)


def format_sources(root, source, records):
    if source not in SOURCE_LABELS or not records:
        raise ValueError('Invalid or empty source selection')
    references = []
    for record in records:
        item = record['item']
        if source not in item.get('available_sources', ()):
            raise ValueError('Candidate does not belong to source')
        locator = item['prompt_reference']
        kind = locator['kind']
        if kind == 'branch':
            identifier = locator['name']
        elif kind in ('file', 'directory', 'heading'):
            identifier = locator['path']
            if (not isinstance(identifier, str) or not identifier or
                    PurePosixPath(identifier).is_absolute() or
                    '..' in PurePosixPath(identifier).parts):
                raise ValueError('Invalid relative candidate path')
        else:
            raise ValueError('Unsupported candidate')
        if not isinstance(identifier, str) or not identifier:
            raise ValueError('Invalid candidate identifier')
        quoted = json.dumps(identifier, ensure_ascii=False)
        if kind == 'branch':
            references.append('git branch ' + quoted)
        elif kind == 'directory' and identifier == '.':
            root_path = Path(root).resolve()
            references.append('the project root directory (' +
                              json.dumps(root_path.name or root_path.anchor, ensure_ascii=False) + ')')
        elif kind == 'directory':
            references.append('the directory ' + json.dumps(PurePosixPath(identifier).name, ensure_ascii=False) +
                              ' at path ' + quoted)
        elif kind in ('file', 'heading'):
            path = PurePosixPath(identifier)
            location = (' at the root of the project' if path.parent == PurePosixPath('.')
                        else ' at path ' + quoted)
            filename = json.dumps(path.name, ensure_ascii=False)
            if kind == 'file':
                references.append('the file ' + filename + location)
            else:
                heading = locator['heading']
                if not isinstance(heading, str) or not heading:
                    raise ValueError('Invalid Markdown heading')
                references.append('section ' + json.dumps(heading, ensure_ascii=False) +
                                  ' in ' + filename + location)
    return '\n'.join(references)


if __name__ == '__main__':
    try:
        records = json.load(sys.stdin)
        sys.stdout.write(format_directory_trees(sys.argv[1], records) if sys.argv[2] == 'directories'
                         else format_sources(sys.argv[1], sys.argv[2], records))
    except (OSError, UnicodeError, ValueError, KeyError, IndexError, TypeError) as error:
        print('Could not format project context: ' + str(error), file=sys.stderr)
        sys.exit(1)
