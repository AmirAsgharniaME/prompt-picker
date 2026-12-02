#!/usr/bin/env python3
"""Shared prompt assembly and sample preview helpers."""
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


def _candidate_description(locator):
    """Return the semantic noun phrase for one structured project candidate."""
    kind = locator.get('kind')
    if kind == 'branch':
        name = locator.get('name', '')
        if isinstance(name, str) and name:
            return f'the Git branch {_inline_code(name)}'
    path = locator.get('path', '')
    if not isinstance(path, str) or not path:
        return ''
    quoted_path = _inline_code(path)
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
        return (f'the section {_inline_code(heading)} in the Markdown file '
                f'{_inline_code(parent_file)}')
    return ''


def _join_descriptions(descriptions):
    if len(descriptions) < 2:
        return ''.join(descriptions)
    if len(descriptions) == 2:
        return ' and '.join(descriptions)
    return ', '.join(descriptions[:-1]) + ', and ' + descriptions[-1]


def format_candidate_context(candidates, role, include_section_guidance=False):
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
        description = _candidate_description(locator)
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


def _git_context_replacements(body, git_diff, git_status):
    """Return explicit Git token replacements and which contexts they place."""
    diff_block = format_git_diff(git_diff)
    status_block = format_git_status(git_status)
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
                    git_diff='', git_status='', git_status_placement='bottom'):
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
        if target_has_sections and target:
            target += '\n\n' + TARGET_SECTION_RANGE_NOTE
        if reference_sections and reference:
            reference += '\n\n' + REFERENCE_SECTION_RANGE_NOTE

        input_token = placeholder or DEFAULT_INPUT_PLACEHOLDER
        explicit_target = bool(target and TARGET_ITEMS_PLACEHOLDER in body)
        explicit_reference = bool(reference and REFERENCE_ITEMS_PLACEHOLDER in body)
        explicit_input = bool(
            requires_user_input and input_token in body and
            not ((input_token == TARGET_ITEMS_PLACEHOLDER and explicit_target) or
                 (input_token == REFERENCE_ITEMS_PLACEHOLDER and explicit_reference)))
        replacements = {}
        if explicit_target:
            replacements[TARGET_ITEMS_PLACEHOLDER] = target
        if explicit_reference:
            replacements[REFERENCE_ITEMS_PLACEHOLDER] = reference
        if explicit_input:
            replacements[input_token] = user_input
        (git_replacements, explicit_git_diff, explicit_git_status,
         git_diff_block, git_status_block) = _git_context_replacements(
            body, git_diff, git_status)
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
            input_section = f'## User Input — {label}\n{user_input}'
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
            bottom_sections.append(git_diff_block)

        return '\n\n'.join(section for section in
                            top_sections + ([result] if result else []) + bottom_sections
                            if section)

    result = body
    if requires_user_input:
        token = placeholder or DEFAULT_INPUT_PLACEHOLDER
        label = sanitize_input_label(input_label)
        if token in result:
            result = result.replace(token, user_input)
        elif user_input:
            input_section = f'## User Input — {label}\n{user_input}'
            if input_placement == 'top':
                result = f'{input_section}\n\n{result}' if result else input_section
            else:
                result += f'\n\n{input_section}'

    (git_replacements, explicit_git_diff, explicit_git_status,
     git_diff_block, git_status_block) = _git_context_replacements(
        result, git_diff, git_status)
    for token, replacement in git_replacements.items():
        result = result.replace(token, replacement)

    context = context_block
    if has_sections:
        context += ('\n\n' if context else '') + SECTION_RANGE_NOTE
    if context:
        result += '\n\n' + context
    if git_status and not explicit_git_status and git_status_placement == 'top':
        result = git_status_block + ('\n\n' + result if result else '')
    elif git_status and not explicit_git_status:
        result += ('\n\n' if result else '') + git_status_block
    if git_diff and not explicit_git_diff:
        result += ('\n\n' if result else '') + git_diff_block
    return result


def needs_placeholder_warning(body, requires_user_input, placeholder):
    """Return whether enabled runtime input has no replacement token in the body."""
    token = placeholder or DEFAULT_INPUT_PLACEHOLDER
    return bool(requires_user_input and token not in body)


def _sample_candidates(role):
    """Return representative structured candidates for the live prompt preview."""
    prefix = 'target' if role == 'target' else 'reference'
    return [
        {'item': {'prompt_reference': {
            'kind': 'file', 'path': f'<sample-{prefix}-file.ext>',
            'is_markdown': False}}},
        {'item': {'prompt_reference': {
            'kind': 'directory', 'path': f'<sample-{prefix}-directory>'}}},
        {'item': {'prompt_reference': {
            'kind': 'file', 'path': f'<sample-{prefix}-document.md>',
            'is_markdown': True}}},
        {'item': {'prompt_reference': {
            'kind': 'heading', 'path': f'<sample-{prefix}-document.md>',
            'heading': 'Sample Section', 'level': 2, 'line': 2,
            'anchor': 'sample-section'}}},
    ]


def sample_assembly(body, context):
    """Build the live sample output and guidance for a prompt body editor."""
    targets = context.get('targets') == 'Yes'
    references = context.get('references') == 'Yes'
    requires_input = context.get('requires_user_input') == 'Yes'
    label = context.get('input_prompt_label') or DEFAULT_INPUT_PROMPT_LABEL
    placeholder = context.get('input_placeholder') or DEFAULT_INPUT_PLACEHOLDER
    placement = context.get('input_placement', 'top')
    if placement not in ('top', 'bottom'):
        placement = 'top'
    target_placement = context.get('target_placement', 'top')
    if target_placement not in ('top', 'bottom'):
        target_placement = 'top'
    reference_placement = context.get(
        'reference_placement', context.get('source_placement', 'top'))
    if reference_placement not in ('top', 'bottom'):
        reference_placement = 'top'

    body_has_target_token = TARGET_ITEMS_PLACEHOLDER in body
    body_has_reference_token = REFERENCE_ITEMS_PLACEHOLDER in body
    body_has_input_token = bool(placeholder and placeholder in body)
    git_diff_enabled = context.get('git_diff') == 'Yes'
    git_status_companion = bool(context.get('git_status_companion'))
    git_status_enabled = context.get('git_status') == 'Yes'
    git_status_placement = context.get('git_status_placement', 'bottom')
    if git_status_placement not in ('top', 'bottom'):
        git_status_placement = 'bottom'
    body_has_git_diff_token = GIT_DIFF_PLACEHOLDER in body
    body_has_git_status_token = GIT_STATUS_PLACEHOLDER in body

    guidance = [
        (f'Target: Active — '
         f'{"Explicitly placed in body" if body_has_target_token else "fallback applies when token is omitted"}; '
         f'token {TARGET_ITEMS_PLACEHOLDER!r}; '
         f'if omitted, automatically {"prepended" if target_placement == "top" else "appended"} '
         f'as target context ({"Top (Prepend)" if target_placement == "top" else "Bottom (Append)"}) '
         'from the active project tree'
         if targets else 'Target: Inactive'),
        (f'Reference: Active — '
         f'{"Explicitly placed in body" if body_has_reference_token else "fallback applies when token is omitted"}; '
         f'token {REFERENCE_ITEMS_PLACEHOLDER!r}; '
         f'if omitted, automatically {"prepended" if reference_placement == "top" else "appended"} '
         f'as read-only reference context ({"Top (Prepend)" if reference_placement == "top" else "Bottom (Append)"}) '
         'from the active project tree'
         if references else 'Reference: Inactive'),
    ]
    if requires_input:
        heading_label = sanitize_input_label(label)
        guidance.append(
            f'User Input: Active — Label: "{label}", Token: {placeholder!r}; '
            f'{"Explicitly placed in body" if body_has_input_token else "fallback applies when token is omitted"}. '
            f"Place '{placeholder}' anywhere in your Prompt Body where the input should be injected. "
            f"If omitted, it will be automatically {'prepended' if placement == 'top' else 'appended'} "
            f"under '## User Input — {heading_label}' "
            f"({'Top (Prepend)' if placement == 'top' else 'Bottom (Append)'}). "
            'The token is only an internal replacement marker; refer to the input by any name '
            'in your instructions, as long as the token marks where its content should go.'
        )
    else:
        guidance.append('User Input: Inactive')
    guidance.append(
        (f'Git Diff: Active — token {GIT_DIFF_PLACEHOLDER!r}; '
         f'{"Explicitly placed in body" if body_has_git_diff_token else "appended at the bottom (Bottom / Append)"}.')
        if git_diff_enabled else 'Git Diff: Inactive')
    paired_status_at_diff = bool(
        git_status_enabled and git_diff_enabled and body_has_git_diff_token and
        not body_has_git_status_token)
    paired_diff_at_status = bool(
        git_status_enabled and git_diff_enabled and body_has_git_status_token and
        not body_has_git_diff_token)
    if git_status_companion and git_diff_enabled:
        status_placement_guidance = 'placed immediately before Git Diff'
    elif paired_status_at_diff:
        status_placement_guidance = 'placed immediately before Git Diff at its marker'
    elif paired_diff_at_status:
        status_placement_guidance = 'Git Diff is placed immediately after this marker'
    elif body_has_git_status_token:
        status_placement_guidance = 'explicitly placed in the body'
    else:
        status_placement_guidance = (
            f'uses the {"Top (Prepend)" if git_status_placement == "top" else "Bottom (Append)"} '
            'fallback when its marker is omitted')
    guidance.append(
        (f'Git Status: Active — token {GIT_STATUS_PLACEHOLDER!r}; '
         f'{status_placement_guidance}.')
        if (git_status_enabled or (git_status_companion and git_diff_enabled))
        else 'Git Status: Inactive')
    guidance.append('The sample data below is illustrative; selected items supply the real paths and locators.')

    target_context = format_candidate_context(_sample_candidates('target'), 'target') if targets else ''
    reference_context = format_candidate_context(
        _sample_candidates('reference'), 'reference') if references else ''
    assembled = assemble_prompt(
        body, requires_user_input=requires_input, input_label=label,
        placeholder=placeholder,
        user_input='<sample user input text>' if requires_input else '',
        input_placement=placement,
        target_references=target_context,
        reference_items=reference_context,
        target_has_sections=targets,
        reference_has_sections=references,
        target_placement=target_placement,
        reference_placement=reference_placement,
        git_diff=('diff --git a/sample.txt b/sample.txt\n'
                  '--- a/sample.txt\n+++ b/sample.txt\n@@ -1 +1 @@\n-old\n+new'
                  if git_diff_enabled else ''),
        git_status=('## main\n M sample.txt\n?? new-file.txt'
                    if (git_status_enabled or
                        (git_status_companion and git_diff_enabled)) else ''),
        git_status_placement=git_status_placement)
    return '\n'.join(guidance), assembled


def _cli():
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
    if (len(sys.argv) in (3, 4) and sys.argv[1] == '--format-context' and
            (len(sys.argv) == 3 or sys.argv[3] == '--include-section-guidance')):
        try:
            candidates = json.load(sys.stdin)
            output = format_candidate_context(
                candidates, sys.argv[2], include_section_guidance=len(sys.argv) == 4)
        except (ValueError, TypeError, KeyError):
            return 2
        sys.stdout.write(output)
        return 0
    if sys.argv[1:] == ['--assemble']:
        fields = sys.stdin.buffer.read().split(b'\0')
        if fields and fields[-1] == b'':
            fields.pop()
        if len(fields) not in (7, 8, 12, 13, 14, 15):
            return 2
        if len(fields) in (12, 13, 14, 15):
            (body, target, reference, target_sections, reference_sections, requires,
             label, token, user_input, input_placement, target_placement,
             reference_placement) = [field.decode('utf-8') for field in fields[:12]]
            git_diff = fields[12].decode('utf-8') if len(fields) >= 13 else ''
            git_status = fields[13].decode('utf-8') if len(fields) >= 14 else ''
            git_status_placement = fields[14].decode('utf-8') if len(fields) == 15 else 'bottom'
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
                git_status_placement=git_status_placement)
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
