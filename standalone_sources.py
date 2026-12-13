#!/usr/bin/env python3
"""Render selected project candidate identifiers for direct paste."""
import json
from pathlib import PurePosixPath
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
    grouped_kind = None
    grouped_values = []

    def flush_group():
        if not grouped_values:
            return
        singular, plural = {
            'file': ('the file at path ', 'the files at paths: '),
            'changed': ('the changed file at path ', 'the changed files at paths: '),
            'branch': ('the git branch ', 'the git branches: '),
        }[grouped_kind]
        references.append((singular if len(grouped_values) == 1 else plural) +
                          ', '.join(json.dumps(value, ensure_ascii=False) for value in grouped_values))
        grouped_values.clear()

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
        group = ('branch' if kind == 'branch' else
                 'changed' if kind == 'file' and source == 'git_changed' else
                 'file' if kind == 'file' and source == 'tree' else None)
        if group != grouped_kind:
            flush_group()
            grouped_kind = group
        if group:
            grouped_values.append(identifier)
            continue
        quoted = json.dumps(identifier, ensure_ascii=False)
        if kind == 'directory':
            references.append('the directory at path ' + quoted)
        elif kind == 'file':
            references.append('the markdown file at path ' + quoted)
        elif kind == 'heading':
            heading = locator['heading']
            if not isinstance(heading, str) or not heading:
                raise ValueError('Invalid Markdown heading')
            references.append('the section ' + json.dumps(heading, ensure_ascii=False) +
                              ' in markdown file ' + quoted)
    flush_group()
    return '\n'.join(references)


if __name__ == '__main__':
    try:
        records = json.load(sys.stdin)
        sys.stdout.write(format_directory_trees(sys.argv[1], records) if sys.argv[2] == 'directories'
                         else format_sources(sys.argv[1], sys.argv[2], records))
    except (OSError, UnicodeError, ValueError, KeyError, IndexError, TypeError) as error:
        print('Could not format project context: ' + str(error), file=sys.stderr)
        sys.exit(1)
