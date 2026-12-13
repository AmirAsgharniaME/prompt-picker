#!/usr/bin/env python3
"""Render selected project candidate identifiers for direct paste."""
import json
from pathlib import PurePosixPath
import sys
import project_candidate_scanner
from prompt_assembly import describe_entity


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
        references.append(describe_entity(item['prompt_reference'], root))
    return '\n'.join(references)


if __name__ == '__main__':
    try:
        records = json.load(sys.stdin)
        sys.stdout.write(format_directory_trees(sys.argv[1], records) if sys.argv[2] == 'directories'
                         else format_sources(sys.argv[1], sys.argv[2], records))
    except (OSError, UnicodeError, ValueError, KeyError, IndexError, TypeError) as error:
        print('Could not format project context: ' + str(error), file=sys.stderr)
        sys.exit(1)
