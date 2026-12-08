#!/usr/bin/env python3
"""Shared prompt assembly and exact editor preview helpers."""
import base64
import json
import re
import subprocess
import sys


DEFAULT_INPUT_PROMPT_LABEL = 'Enter your input:'
DEFAULT_INPUT_PLACEHOLDER = '{{USER_INPUT}}'
TARGET_ITEMS_PLACEHOLDER = '{{TARGET_ITEMS}}'
REFERENCE_ITEMS_PLACEHOLDER = '{{REFERENCE_ITEMS}}'
GIT_DIFF_PLACEHOLDER = '{{GIT_DIFF}}'
GIT_STATUS_PLACEHOLDER = '{{GIT_STATUS}}'
GIT_DIFF_MAX_BYTES = 256 * 1024
GIT_DIFF_TRUNCATION_NOTICE = (
    '\n\n[Git diff truncated after 256 KiB to keep the generated prompt manageable.]')
GIT_STATUS_TRUNCATION_NOTICE = (
    '\n\n[Git status truncated after 256 KiB to keep the generated prompt manageable.]')


class GitDiffError(RuntimeError):
    """Raised when the active project root cannot provide a Git diff."""


class GitStatusError(RuntimeError):
    """Raised when the active project root cannot provide Git status."""


def _capture_git_output(project_root, arguments, max_bytes=GIT_DIFF_MAX_BYTES,
                        *, output_kind='diff', error_type=GitDiffError):
    """Run Git in the project root and capture a bounded UTF-8 payload."""
    try:
        process = subprocess.Popen(
            ['git', *arguments], cwd=project_root, stdout=subprocess.PIPE,
            stderr=subprocess.PIPE)
    except (OSError, TypeError) as error:
        raise error_type(f'Could not start git in the project root: {error}.') from error

    chunks = []
    output_size = 0
    while output_size <= max_bytes:
        chunk = process.stdout.read(min(65536, max_bytes + 1 - output_size))
        if not chunk:
            break
        chunks.append(chunk)
        output_size += len(chunk)
    output = b''.join(chunks)
    truncated = output_size > max_bytes
    if truncated:
        process.terminate()
        try:
            process.wait(timeout=0.25)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait()
        process.communicate()
        output = output[:max_bytes]
    else:
        rest, error_output = process.communicate()
        output += rest
        if len(output) > max_bytes:
            truncated = True
            output = output[:max_bytes]
        if process.returncode:
            detail = error_output.decode('utf-8', errors='replace').strip()
            raise error_type(detail or f'Git could not capture the project {output_kind}.')

    text = output.decode('utf-8', errors='replace')
    if truncated:
        # Decode only complete UTF-8 sequences at the boundary. Git output is
        # usually UTF-8; replacement still keeps unusual path bytes safe.
        text = output.decode('utf-8', errors='ignore')
        notice = (GIT_STATUS_TRUNCATION_NOTICE if output_kind == 'status'
                  else GIT_DIFF_TRUNCATION_NOTICE)
        while len(text.encode('utf-8')) + len(notice.encode('utf-8')) > max_bytes:
            text = text[:-1]
        text += notice
    return text


def capture_git_diff(project_root, max_bytes=GIT_DIFF_MAX_BYTES):
    """Capture tracked staged and unstaged changes against HEAD."""
    try:
        subprocess.run(
            ['git', 'rev-parse', '--show-toplevel'], cwd=project_root,
            check=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    except (OSError, TypeError, subprocess.CalledProcessError) as error:
        raise GitDiffError(
            'The selected project root is not inside a Git repository, or Git could not '
            'resolve it.') from error
    try:
        subprocess.run(
            ['git', 'rev-parse', '--verify', 'HEAD'], cwd=project_root,
            check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    except (OSError, TypeError, subprocess.CalledProcessError) as error:
        raise GitDiffError(
            'This Git repository has no commits yet, so there is no git diff to capture.') from error
    return _capture_git_output(project_root, ['diff', 'HEAD'], max_bytes)


def capture_git_status(project_root, max_bytes=GIT_DIFF_MAX_BYTES):
    """Capture branch and staged, unstaged, and untracked file state."""
    try:
        subprocess.run(
            ['git', 'rev-parse', '--show-toplevel'], cwd=project_root,
            check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    except (OSError, TypeError, subprocess.CalledProcessError) as error:
        raise GitStatusError(
            'The selected project root is not inside a Git repository, or Git could not '
            'resolve it.') from error
    return _capture_git_output(
        project_root, ['status', '--short', '--branch', '--untracked-files=all'],
        max_bytes, output_kind='status', error_type=GitStatusError)


def capture_last_commit_diff(project_root, max_bytes=GIT_DIFF_MAX_BYTES):
    """Capture the latest commit, including when it is the repository root commit."""
    try:
        subprocess.run(
            ['git', 'rev-parse', '--show-toplevel'], cwd=project_root,
            check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        subprocess.run(
            ['git', 'rev-parse', '--verify', 'HEAD'], cwd=project_root,
            check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    except (OSError, TypeError, subprocess.CalledProcessError) as error:
        raise GitDiffError(
            'This Git repository has no commits yet; there is no last commit diff to include.') from error
    return _capture_git_output(project_root, ['show', '--format=', '--patch', 'HEAD'], max_bytes)


def format_git_diff(diff):
    """Wrap Git's patch in a Markdown section and a fence that cannot collide."""
    if not diff:
        return ''
    longest = max((len(run) for run in re.findall(r'`+', diff)), default=0)
    fence = '`' * max(3, longest + 1)
    return f'## Git Diff\n{fence}diff\n{diff.rstrip()}\n{fence}'


def format_git_status(status):
    """Wrap concise Git status output in a safe Markdown text fence."""
    if not status:
        return ''
    longest = max((len(run) for run in re.findall(r'`+', status)), default=0)
    fence = '`' * max(3, longest + 1)
    return f'## Git Status\n{fence}text\n{status.rstrip()}\n{fence}'

SECTION_RANGE_NOTE = (
    'When Markdown sections are selected, locate each section in its identified Markdown file '
    'by the heading text. Treat selected ranges as exact context boundaries; each ends before the '
    'next heading of the same or higher level. When parent and nested headings overlap, respect '
    'the explicit boundaries and process the overlap only once.'
)
TARGET_SECTION_RANGE_NOTE = (
    'For Markdown section targets, edit only the selected ranges, ending before the next heading '
    'of the same or higher level. Leave unselected sections unchanged, and process any overlap '
    'between selected ranges once.'
)
REFERENCE_SECTION_RANGE_NOTE = (
    'For Markdown section references, inspect only the selected ranges as read-only context; '
    'do not modify them. Each range ends before the next heading of the same or higher level.'
)
SOURCE_SECTION_RANGE_NOTE = REFERENCE_SECTION_RANGE_NOTE


def sanitize_input_label(label):
    """Return a single-line, punctuation-trimmed label suitable for a heading."""
    label = ' '.join((label or DEFAULT_INPUT_PROMPT_LABEL).split()).rstrip(':?').rstrip()
    return label or DEFAULT_INPUT_PROMPT_LABEL.rstrip(':?').rstrip()


CONTENT_FORMAT_OPTIONS = (
    ('default', 'Default'), ('raw', 'Raw'), ('backticks', 'Backticks'),
    ('double_quotes', 'Double quotes'), ('single_quotes', 'Single quotes'),
    ('fenced_code_block', 'Fenced code block'),
)
CONTENT_FORMATS = tuple(value for value, _label in CONTENT_FORMAT_OPTIONS)


def _wrap_content(value, content_format):
    """Wrap section text using a prompt's saved content format."""
    value = str(value)
    if not value:
        return ''
    if content_format in ('default', 'raw'):
        return value
    if content_format == 'backticks':
        longest = max((len(run) for run in re.findall(r'`+', value)), default=0)
        delimiter = '`' * (longest + 1)
        padding = ' ' if value.startswith('`') or value.endswith('`') or (
            value.startswith(' ') and value.endswith(' ') and value.strip(' ')) else ''
        return delimiter + padding + value + padding + delimiter
    if content_format == 'double_quotes':
        return '"' + value.replace('\\', '\\\\').replace('"', '\\"') + '"'
    if content_format == 'single_quotes':
        return "'" + value.replace('\\', '\\\\').replace("'", "\\'") + "'"
    if content_format == 'fenced_code_block':
        longest = max((len(run) for run in re.findall(r'`+', value)), default=0)
        fence = '`' * max(3, longest + 1)
        return f'{fence}\n{value}\n{fence}'
    return value


def _inline_code(value):
    """Format one candidate value as safe, single-line Markdown inline code."""
    value = str(value).replace("\\", "\\\\").replace("`", "\\`")
    value = value.replace("\r", "\\r").replace("\n", "\\n")
    return f'`{value}`'


def _candidate_locator(candidate):
    """Read structured locator metadata from a scanner item or selection record."""
    item = candidate.get('item', candidate)
    if not isinstance(item, dict):
        return {}
    locator = item.get('prompt_reference', item.get('locator', item))
    return locator if isinstance(locator, dict) else {}


def _candidate_description(locator, content_format='default'):
    """Return the semantic noun phrase for one structured project candidate."""
    kind = locator.get('kind')
    if kind == 'branch':
        name = locator.get('name', '')
        if isinstance(name, str) and name:
            return f'the Git branch {_format_candidate_value(name, content_format)}'
    path = locator.get('path', '')
    if not isinstance(path, str) or not path:
        return ''
    quoted_path = _format_candidate_value(path, content_format)
    if kind == 'directory':
        return f'the directory {quoted_path}'
    if kind == 'file':
        # New scanner records carry this explicit type flag. The path suffix
        # remains a structured fallback for older scanner records.
        is_markdown = locator.get('is_markdown')
        if is_markdown is None:
            is_markdown = path.casefold().endswith('.md')
        if is_markdown:
            return f'the Markdown file {quoted_path}'
        return f'the file {quoted_path}'
    if kind == 'heading':
        heading = locator.get('heading', '')
        if not isinstance(heading, str) or not heading:
            return ''
        parent_file = locator.get('parent_file', path)
        if not isinstance(parent_file, str) or not parent_file:
            parent_file = path
        return (f'the section {_format_candidate_value(heading, content_format)} '
                f'in the Markdown file {_format_candidate_value(parent_file, content_format)}')
    return ''


def user_input_selection(candidates):
    """Resolve selected project items without assigning them another context role."""
    if not isinstance(candidates, list) or not candidates:
        raise ValueError('No User Input items selected')
    values = []
    for candidate in candidates:
        locator = _candidate_locator(candidate)
        kind = locator.get('kind')
        if kind == 'branch':
            value = locator.get('name')
        elif kind == 'heading':
            heading = locator.get('heading')
            path = locator.get('parent_file') or locator.get('path')
            value = f'{heading} ({path})' if heading and path else None
        elif kind in ('file', 'directory'):
            value = locator.get('path')
        else:
            value = None
        if not isinstance(value, str) or not value:
            raise ValueError('Invalid User Input item')
        values.append(value)
    return '\n'.join(values)


MAPPING_OPERATORS = {'arrow': '->', 'maps_to': 'maps to', 'corresponds_to': 'corresponds to',
                     'syncs_with': 'syncs with', 'based_on': 'based on'}


def format_input_pair(target, user_input, content_format='default', input_label='', mapping_operator='arrow'):
    """Render one target and its required input as a distinct pair."""
    if not target.strip() or not user_input.strip() or content_format not in CONTENT_FORMATS:
        raise ValueError('Each target requires a non-empty input')
    operator = MAPPING_OPERATORS.get(mapping_operator, MAPPING_OPERATORS['arrow'])
    return f'- {target} {operator} {_wrap_content(user_input, content_format)}'


def _join_descriptions(descriptions):
    if len(descriptions) < 2:
        return ''.join(descriptions)
    if len(descriptions) == 2:
        return ' and '.join(descriptions)
    return ', '.join(descriptions[:-1]) + ', and ' + descriptions[-1]


def _format_candidate_value(value, content_format):
    if content_format == 'default':
        return _inline_code(value)
    if content_format in ('double_quotes', 'single_quotes'):
        return (_wrap_content(value, content_format).replace('\r', '\\r')
                .replace('\n', '\\n').replace('\t', '\\t'))
    wrapped = _wrap_content(value, content_format)
    return '\n' + wrapped + '\n' if content_format == 'fenced_code_block' else wrapped


def format_candidate_context(candidates, role, include_section_guidance=False,
                             content_format='default'):
    """Render selected candidates as concise target or reference context."""
    if role not in ('target', 'reference'):
        raise ValueError("role must be 'target' or 'reference'")
    if not isinstance(candidates, (list, tuple)):
        return ''
    selected = []
    for candidate in candidates:
        if not isinstance(candidate, dict):
            continue
        locator = _candidate_locator(candidate)
        description = _candidate_description(locator, content_format)
        if description:
            selected.append((candidate, locator, description))
    descriptions = [description for _candidate, _locator, description in selected]
    if role == 'target':
        output = _join_descriptions(descriptions)
    else:
        references = []
        for _candidate, locator, description in selected:
            kind = locator.get('kind')
            if kind == 'directory':
                usage = 'use this directory only as context'
            elif kind == 'heading':
                usage = 'use this section as the basis for the requested changes'
            else:
                usage = 'use this as the basis for the requested changes'
            references.append(
                f'(Reference only — read-only; do not modify; {usage}: {description}.)')
        output = '\n'.join(references)

    if include_section_guidance and any(
            locator.get('kind') == 'heading' for _candidate, locator, _desc in selected):
        note = (TARGET_SECTION_RANGE_NOTE if role == 'target'
                else REFERENCE_SECTION_RANGE_NOTE)
        output += ('\n\n' if output else '') + note
    return output


def _format_git_section(title, content, content_format):
    if not content:
        return ''
    if content_format == 'default':
        return format_git_diff(content) if title == 'Git Diff' else format_git_status(content)
    return f'## {title}\n{_wrap_content(content.rstrip(), content_format)}'


def _replace_context_tokens(body, replacements):
    """Replace exact context tokens and avoid doubled articles before context."""
    context_tokens = [token for token in replacements
                      if token in (TARGET_ITEMS_PLACEHOLDER,
                                   REFERENCE_ITEMS_PLACEHOLDER)]
    if context_tokens:
        token_pattern = '|'.join(re.escape(token) for token in context_tokens)
        body = re.sub(r'\b(?:the|a|an)\s+(?=(?:' + token_pattern + r'))',
                      '', body, flags=re.IGNORECASE)
    pattern = re.compile('|'.join(
        re.escape(token) for token in sorted(replacements, key=len, reverse=True)))

    def replace(match):
        token = match.group(0)
        replacement = replacements[token]
        if (token == REFERENCE_ITEMS_PLACEHOLDER and replacement.endswith('.)') and
                body[match.end():].startswith('.')):
            replacement = replacement[:-2] + ')'
        elif token in (TARGET_ITEMS_PLACEHOLDER, REFERENCE_ITEMS_PLACEHOLDER) and \
                replacement.endswith('.') and body[match.end():].startswith('.'):
            replacement = replacement[:-1]
        return replacement

    return pattern.sub(replace, body)


def _git_context_replacements(body, git_diff, git_status,
                              git_diff_format='default', git_status_format='default'):
    """Return explicit Git token replacements and which contexts they place."""
    diff_block = _format_git_section('Git Diff', git_diff, git_diff_format)
    status_block = _format_git_section('Git Status', git_status, git_status_format)
    has_diff = bool(git_diff)
    has_status = bool(git_status)
    diff_token = has_diff and GIT_DIFF_PLACEHOLDER in body
    status_token = has_status and GIT_STATUS_PLACEHOLDER in body
    replacements = {}
    explicit_diff = bool(diff_token)
    explicit_status = bool(status_token)

    if has_diff and has_status and diff_token and not status_token:
        replacements[GIT_DIFF_PLACEHOLDER] = status_block + '\n\n' + diff_block
        explicit_status = True
    elif has_diff and has_status and status_token and not diff_token:
        replacements[GIT_STATUS_PLACEHOLDER] = status_block + '\n\n' + diff_block
        explicit_diff = True
    else:
        if diff_token:
            replacements[GIT_DIFF_PLACEHOLDER] = diff_block
        if status_token:
            replacements[GIT_STATUS_PLACEHOLDER] = status_block
    return replacements, explicit_diff, explicit_status, diff_block, status_block


def assemble_prompt(body, context_block='', has_sections=False,
                    requires_user_input=False,
                    input_label=DEFAULT_INPUT_PROMPT_LABEL,
                    placeholder=DEFAULT_INPUT_PLACEHOLDER, user_input='',
                    input_placement='top', *, target_references=None,
                    source_references=None, target_has_sections=False,
                    source_has_sections=False, target_placement='top',
                    source_placement='top', reference_items=None,
                    reference_has_sections=None, reference_placement=None,
                    git_diff='', git_status='', git_status_placement='bottom',
                    git_diff_placement='bottom', target_format='default',
                    reference_format='default', input_format='default',
                    git_diff_format='default', git_status_format='default'):
    """Assemble prompt text using shared placeholder and fallback rules.

    When target and reference blocks are supplied separately, top
    fallbacks appear in Target, Reference, User Input order. Bottom
    fallbacks appear in User Input, Target, Reference order. Legacy
    combined-context arguments and source-named keywords remain accepted.
    """
    reference_block = (reference_items if reference_items is not None
                       else source_references)
    reference_sections = (source_has_sections if reference_has_sections is None
                          else reference_has_sections)
    reference_fallback = (source_placement if reference_placement is None
                          else reference_placement)
    if target_references is not None or reference_block is not None:
        target = target_references or ''
        reference = reference_block or ''
        if target and target_format == 'fenced_code_block' and not target.endswith('\n'):
            target += '\n'
        if reference and reference_format == 'fenced_code_block' and not reference.endswith('\n'):
            reference += '\n'
        if target_has_sections and target:
            target += '\n\n' + TARGET_SECTION_RANGE_NOTE
        if reference_sections and reference:
            reference += '\n\n' + REFERENCE_SECTION_RANGE_NOTE

        input_token = placeholder or DEFAULT_INPUT_PLACEHOLDER
        explicit_target = bool(target and TARGET_ITEMS_PLACEHOLDER in body)
        explicit_reference = bool(reference and REFERENCE_ITEMS_PLACEHOLDER in body)
        input_tokens = tuple(dict.fromkeys((input_token, DEFAULT_INPUT_PLACEHOLDER)))
        placed_input_tokens = [token for token in input_tokens if token in body and
                               not (token == TARGET_ITEMS_PLACEHOLDER and explicit_target) and
                               not (token == REFERENCE_ITEMS_PLACEHOLDER and explicit_reference)]
        explicit_input = bool(requires_user_input and placed_input_tokens)
        replacements = {}
        if explicit_target:
            replacements[TARGET_ITEMS_PLACEHOLDER] = target
        if explicit_reference:
            replacements[REFERENCE_ITEMS_PLACEHOLDER] = reference
        if explicit_input:
            for token in placed_input_tokens:
                replacements[token] = _wrap_content(user_input, input_format)
        (git_replacements, explicit_git_diff, explicit_git_status,
         git_diff_block, git_status_block) = _git_context_replacements(
            body, git_diff, git_status, git_diff_format, git_status_format)
        replacements.update(git_replacements)
        if replacements:
            result = _replace_context_tokens(body, replacements)
        else:
            result = body

        top_sections = []
        bottom_sections = []
        for block, explicit, placement in (
                (target, explicit_target, target_placement),
                (reference, explicit_reference, reference_fallback)):
            if block and not explicit:
                (top_sections if placement == 'top' else bottom_sections).append(block)

        if requires_user_input and user_input and not explicit_input:
            label = sanitize_input_label(input_label)
            input_section = f'## User Input — {label}\n{_wrap_content(user_input, input_format)}'
            if input_placement == 'top':
                top_sections.append(input_section)
            else:
                # Preserve the existing append convention: runtime input
                # precedes the target and reference context at the bottom.
                bottom_sections.insert(0, input_section)

        if git_status and not explicit_git_status:
            (top_sections if git_status_placement == 'top' else bottom_sections).append(
                git_status_block)
        if git_diff and not explicit_git_diff:
            (top_sections if git_diff_placement == 'top' else bottom_sections).append(
                git_diff_block)

        return '\n\n'.join(section for section in
                            top_sections + ([result] if result else []) + bottom_sections
                            if section)

    result = body
    if requires_user_input:
        token = placeholder or DEFAULT_INPUT_PLACEHOLDER
        label = sanitize_input_label(input_label)
        input_tokens = tuple(dict.fromkeys((token, DEFAULT_INPUT_PLACEHOLDER)))
        if any(input_token in result for input_token in input_tokens):
            result = _replace_context_tokens(result, {
                input_token: _wrap_content(user_input, input_format)
                for input_token in input_tokens})
        elif user_input:
            input_section = f'## User Input — {label}\n{_wrap_content(user_input, input_format)}'
            if input_placement == 'top':
                result = f'{input_section}\n\n{result}' if result else input_section
            else:
                result += f'\n\n{input_section}'

    (git_replacements, explicit_git_diff, explicit_git_status,
     git_diff_block, git_status_block) = _git_context_replacements(
        result, git_diff, git_status, git_diff_format, git_status_format)
    for token, replacement in git_replacements.items():
        result = result.replace(token, replacement)

    context = context_block
    if has_sections:
        context += ('\n\n' if context else '') + SECTION_RANGE_NOTE
    if context:
        result += '\n\n' + context
    top_sections = []
    bottom_sections = []
    if git_status and not explicit_git_status:
        (top_sections if git_status_placement == 'top' else bottom_sections).append(
            git_status_block)
    if git_diff and not explicit_git_diff:
        (top_sections if git_diff_placement == 'top' else bottom_sections).append(
            git_diff_block)
    return '\n\n'.join(section for section in
                        top_sections + ([result] if result else []) + bottom_sections
                        if section)


def needs_placeholder_warning(body, requires_user_input, placeholder):
    """Return whether enabled runtime input has no replacement token in the body."""
    token = placeholder or DEFAULT_INPUT_PLACEHOLDER
    return bool(requires_user_input and token not in body and DEFAULT_INPUT_PLACEHOLDER not in body)


def sample_assembly(body, context):
    """Build a concise preview with runtime values or canonical placeholders."""
    targets = context.get('targets') == 'Yes'
    references = context.get('references') == 'Yes'
    requires_input = context.get('requires_user_input') == 'Yes'
    label = context.get('input_prompt_label') or DEFAULT_INPUT_PROMPT_LABEL
    placeholder = context.get('input_placeholder') or DEFAULT_INPUT_PLACEHOLDER

    formats = {key: context.get(key, 'default')
               if context.get(key, 'default') in CONTENT_FORMATS else 'default'
               for key in ('target_format', 'reference_format', 'input_format',
                           'git_diff_format', 'git_status_format')}

    target_preview = _wrap_content(TARGET_ITEMS_PLACEHOLDER, formats['target_format'])
    reference_preview = _wrap_content(REFERENCE_ITEMS_PLACEHOLDER, formats['reference_format'])
    if targets and references and context.get('reference_per_target') in ('Yes', 'Multi'):
        reference_preview = '\n'.join(format_input_pair(
            _wrap_content(f'item{index}', formats['target_format']),
            f'reference{index}',
            formats['reference_format'], '',
            context.get('reference_mapping_operator', 'arrow')) for index in (1, 2))
    input_preview = _wrap_content(DEFAULT_INPUT_PLACEHOLDER, formats['input_format'])
    if context.get('input_mode') == 'source_manual':
        input_preview = _wrap_content('Selected item:\n' + DEFAULT_INPUT_PLACEHOLDER +
                                      '\nManual input:\n' + DEFAULT_INPUT_PLACEHOLDER,
                                      formats['input_format'])
    if targets and requires_input and context.get('per_target_user_input') in ('Yes', 'Multi'):
        pairs = []
        for index in (1, 2):
            example_input = f'sample_val_{index}'
            if context.get('input_mode') == 'source_manual':
                example_input = (f'Selected item:\nExample item {index}\n'
                                 f'Manual input:\nsample_val_{index}')
            pairs.append(format_input_pair(
                _wrap_content(f'item{index}', formats['target_format']),
                example_input, formats['input_format'], context.get('input_prompt_label', ''),
                context.get('mapping_operator', 'arrow')))
        input_preview = '\n'.join(pairs)
    diff_preview = _wrap_content(GIT_DIFF_PLACEHOLDER, formats['git_diff_format'])
    status_preview = _wrap_content(GIT_STATUS_PLACEHOLDER, formats['git_status_format'])

    def placement(key, fallback):
        value = context.get(key, fallback)
        return value if value in ('top', 'bottom') else fallback

    input_placement = placement('input_placement', 'top')
    target_placement = placement('target_placement', 'top')
    reference_placement = placement(
        'reference_placement', context.get('source_placement', 'top'))
    git_diff_placement = placement('git_diff_placement', 'bottom')
    git_status_placement = placement('git_status_placement', 'bottom')
    # Supplying an actual captured Git value implies an active preview section,
    # matching the editor's existing behavior for callers with runtime context.
    git_diff_enabled = (context.get('git_diff') == 'Yes' or
                        bool(context.get('git_diff_value')))
    git_status_enabled = (context.get('git_status') == 'Yes' or
                          bool(context.get('git_status_value')))
    git_status_companion = bool(context.get('git_status_companion') and git_diff_enabled)

    target_value = context.get('target_references', '') if targets else ''
    reference_value = context.get('reference_items', '') if references else ''
    input_value = context.get('user_input', '') if requires_input else ''
    input_value_format = ('default' if targets and
                          context.get('per_target_user_input') in ('Yes', 'Multi')
                          else formats['input_format'])
    diff_value = context.get('git_diff_value', '') if git_diff_enabled else ''
    status_value = (context.get('git_status_value', '')
                    if git_status_enabled or git_status_companion else '')

    # Keep the actual prompt markers intact for assembly and storage. Sentinels
    # only shield unresolved markers while this preview is being assembled.
    target_marker = '\x00PROMPT_PREVIEW_TARGET\x00'
    reference_marker = '\x00PROMPT_PREVIEW_REFERENCE\x00'
    input_marker = '\x00PROMPT_PREVIEW_INPUT\x00'
    preview_body = body
    target_enabled = targets
    reference_enabled = references
    if target_enabled and not target_value:
        preview_body = preview_body.replace(TARGET_ITEMS_PLACEHOLDER, target_marker)
    if reference_enabled and not reference_value:
        preview_body = preview_body.replace(REFERENCE_ITEMS_PLACEHOLDER, reference_marker)
    input_tokens = tuple(dict.fromkeys((placeholder, DEFAULT_INPUT_PLACEHOLDER)))
    body_has_input = requires_input and any(token and token in body for token in input_tokens)
    for token in input_tokens:
        if requires_input and token:
            preview_body = preview_body.replace(token, input_marker)
    diff_marker = '\x00PROMPT_PREVIEW_DIFF\x00'
    status_marker = '\x00PROMPT_PREVIEW_STATUS\x00'
    if git_diff_enabled and formats['git_diff_format'] != 'default' and not diff_value:
        preview_body = preview_body.replace(GIT_DIFF_PLACEHOLDER, diff_marker)
    if git_status_enabled and formats['git_status_format'] != 'default' and not status_value:
        preview_body = preview_body.replace(GIT_STATUS_PLACEHOLDER, status_marker)
    assembled = assemble_prompt(
        preview_body, requires_user_input=requires_input and not body_has_input,
        input_label=label,
        placeholder=placeholder,
        user_input=input_value,
        input_placement=input_placement,
        target_references=target_value,
        reference_items=reference_value,
        target_has_sections=context.get('target_has_sections', False),
        reference_has_sections=context.get('reference_has_sections', False),
        target_placement=target_placement,
        reference_placement=reference_placement,
        git_diff=diff_value, git_status=status_value,
        git_status_placement=git_status_placement,
        git_diff_placement=git_diff_placement,
        target_format=formats['target_format'],
        reference_format=formats['reference_format'],
        input_format=input_value_format,
        git_diff_format=formats['git_diff_format'],
        git_status_format=formats['git_status_format'])
    def replace_preview_marker(text, marker, value, content_format):
        def replacement(match):
            if content_format != 'fenced_code_block':
                return value
            before = '\n' if match.start() and text[match.start() - 1] != '\n' else ''
            after = '\n' if match.end() < len(text) and text[match.end()] != '\n' else ''
            return before + value + after
        return re.sub(re.escape(marker), replacement, text)

    if input_value:
        assembled = assembled.replace(input_marker, _wrap_content(input_value, input_value_format))
    for marker, value, content_format in (
            (target_marker, target_preview, formats['target_format']),
            (reference_marker, reference_preview, formats['reference_format']),
            (input_marker, input_preview, formats['input_format']),
            (diff_marker, diff_preview, formats['git_diff_format']),
            (status_marker, status_preview, formats['git_status_format'])):
        assembled = replace_preview_marker(assembled, marker, value, content_format)

    # Empty editor context means the runtime value is not available yet. Show
    # an enabled label at its fallback position unless the body places a marker.
    top = []
    bottom = []
    for enabled, value, explicit, side, display in (
            (targets, target_value, TARGET_ITEMS_PLACEHOLDER in body,
             target_placement, target_preview),
            (references, reference_value, REFERENCE_ITEMS_PLACEHOLDER in body,
             reference_placement, reference_preview),
            (requires_input, input_value, body_has_input, input_placement, input_preview),
            (git_status_enabled or git_status_companion, status_value,
             GIT_STATUS_PLACEHOLDER in body, git_status_placement,
             status_preview),
            (git_diff_enabled, diff_value, GIT_DIFF_PLACEHOLDER in body,
             git_diff_placement,
             diff_preview)):
        if enabled and not value and not explicit:
            (top if side == 'top' else bottom).append(display)
    if top:
        assembled = '\n\n'.join(top + ([assembled] if assembled else []))
    if bottom:
        assembled = '\n\n'.join(([assembled] if assembled else []) + bottom)
    return '', assembled


def _cli():
    if sys.argv[1:] == ['--format-input-pair']:
        try:
            fields = sys.stdin.buffer.read().split(b'\0')
            if len(fields) not in (4, 5, 6) or fields[-1]:
                return 2
            sys.stdout.write(format_input_pair(*(field.decode('utf-8') for field in fields[:-1])))
        except (ValueError, UnicodeDecodeError):
            return 2
        return 0
    if sys.argv[1:] == ['--user-input-selection']:
        try:
            sys.stdout.write(user_input_selection(json.load(sys.stdin)))
        except (ValueError, TypeError, AttributeError):
            return 2
        return 0
    if len(sys.argv) == 3 and sys.argv[1] in (
            '--git-diff', '--last-commit-diff', '--git-status'):
        capture = {
            '--git-diff': capture_git_diff,
            '--last-commit-diff': capture_last_commit_diff,
            '--git-status': capture_git_status,
        }[sys.argv[1]]
        try:
            output = capture(sys.argv[2])
        except (GitDiffError, GitStatusError) as error:
            print(str(error), file=sys.stderr)
            return 1
        sys.stdout.write(base64.b64encode(output.encode('utf-8')).decode('ascii'))
        return 0
    if (len(sys.argv) in (3, 4, 5) and sys.argv[1] == '--format-context' and
            all(value in ('--include-section-guidance', *CONTENT_FORMATS)
                for value in sys.argv[3:])):
        try:
            candidates = json.load(sys.stdin)
            output = format_candidate_context(
                candidates, sys.argv[2],
                include_section_guidance='--include-section-guidance' in sys.argv[3:],
                content_format=next((value for value in sys.argv[3:]
                                     if value in CONTENT_FORMATS), 'default'))
        except (ValueError, TypeError, KeyError):
            return 2
        sys.stdout.write(output)
        return 0
    if sys.argv[1:] == ['--assemble']:
        fields = sys.stdin.buffer.read().split(b'\0')
        if fields and fields[-1] == b'':
            fields.pop()
        if len(fields) not in (7, 8, 12, 13, 14, 15, 16, 21):
            return 2
        if len(fields) in (12, 13, 14, 15, 16, 21):
            (body, target, reference, target_sections, reference_sections, requires,
             label, token, user_input, input_placement, target_placement,
             reference_placement) = [field.decode('utf-8') for field in fields[:12]]
            git_diff = fields[12].decode('utf-8') if len(fields) >= 13 else ''
            git_status = fields[13].decode('utf-8') if len(fields) >= 14 else ''
            git_status_placement = fields[14].decode('utf-8') if len(fields) >= 15 else 'bottom'
            git_diff_placement = fields[15].decode('utf-8') if len(fields) >= 16 else 'bottom'
            formats = ([field.decode('utf-8') for field in fields[16:21]]
                       if len(fields) == 21 else ['default'] * 5)
            if any(value not in CONTENT_FORMATS for value in formats):
                return 2
            output = assemble_prompt(
                body, requires_user_input=requires == 'Yes', input_label=label,
                placeholder=token, user_input=user_input,
                input_placement=input_placement,
                target_references=target, reference_items=reference,
                target_has_sections=target_sections == 'Yes',
                reference_has_sections=reference_sections == 'Yes',
                target_placement=target_placement,
                reference_placement=reference_placement, git_diff=git_diff,
                git_status=git_status,
                git_status_placement=git_status_placement,
                git_diff_placement=git_diff_placement,
                target_format=formats[0], reference_format=formats[1],
                input_format=formats[2], git_diff_format=formats[3],
                git_status_format=formats[4])
            sys.stdout.write(base64.b64encode(output.encode('utf-8')).decode('ascii'))
            return 0
        body, block, has_sections, requires, label, token, user_input = [
            field.decode('utf-8') for field in fields[:7]]
        placement = fields[7].decode('utf-8') if len(fields) == 8 else 'top'
        output = assemble_prompt(
            body, block, has_sections == 'Yes', requires == 'Yes', label, token,
            user_input, placement)
        sys.stdout.write(base64.b64encode(output.encode('utf-8')).decode('ascii'))
        return 0
    return 2


if __name__ == '__main__':
    raise SystemExit(_cli())
