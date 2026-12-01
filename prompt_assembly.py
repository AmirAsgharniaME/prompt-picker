#!/usr/bin/env python3
"""Shared prompt assembly and sample preview helpers."""
import base64
import json
import re
import sys


DEFAULT_INPUT_PROMPT_LABEL = 'Enter your input:'
DEFAULT_INPUT_PLACEHOLDER = '{{USER_INPUT}}'
TARGET_REFERENCES_PLACEHOLDER = '{{TARGET_REFERENCES}}'
SOURCE_REFERENCES_PLACEHOLDER = '{{SOURCE_REFERENCES}}'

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
SOURCE_SECTION_RANGE_NOTE = (
    'For Markdown section references, inspect only the selected ranges as read-only context; '
    'do not modify them. Each range ends before the next heading of the same or higher level.'
)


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
    path = locator.get('path', '')
    if not isinstance(path, str) or not path:
        return ''
    quoted_path = _inline_code(path)
    if kind == 'directory':
        return f'the directory {quoted_path}'
    if kind == 'file':
        # New scanner records carry this explicit type flag. The path suffix
        # remains a structured fallback for older serialized catalog records.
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
        return (f'the section {_inline_code(heading)} in the Markdown file '
                f'{quoted_path}')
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
                f'(Reference only — do not modify; {usage}: {description}.)')
        output = '\n'.join(references)

    if include_section_guidance and any(
            locator.get('kind') == 'heading' for _candidate, locator, _desc in selected):
        note = TARGET_SECTION_RANGE_NOTE if role == 'target' else SOURCE_SECTION_RANGE_NOTE
        output += ('\n\n' if output else '') + note
    return output


def _replace_context_tokens(body, replacements):
    """Replace exact context tokens and avoid doubling an article before targets."""
    pattern = re.compile('|'.join(
        re.escape(token) for token in sorted(replacements, key=len, reverse=True)))

    def replace(match):
        token = match.group(0)
        replacement = replacements[token]
        prefix = body[:match.start()]
        if (token == TARGET_REFERENCES_PLACEHOLDER and
                re.search(r'\b(?:the|a|an)\s+$', prefix, re.IGNORECASE) and
                replacement.startswith('the ')):
            replacement = replacement[4:]
        if (token == SOURCE_REFERENCES_PLACEHOLDER and replacement.endswith('.)') and
                body[match.end():].startswith('.')):
            replacement = replacement[:-2] + ')'
        elif (token in (TARGET_REFERENCES_PLACEHOLDER, SOURCE_REFERENCES_PLACEHOLDER) and
              replacement.endswith('.') and body[match.end():].startswith('.')):
            replacement = replacement[:-1]
        return replacement

    return pattern.sub(replace, body)


def assemble_prompt(body, context_block='', has_sections=False,
                    requires_user_input=False,
                    input_label=DEFAULT_INPUT_PROMPT_LABEL,
                    placeholder=DEFAULT_INPUT_PLACEHOLDER, user_input='',
                    input_placement='top', *, target_references=None,
                    source_references=None, target_has_sections=False,
                    source_has_sections=False, target_placement='top',
                    source_placement='top'):
    """Assemble prompt text using shared placeholder and fallback rules.

    When target and source reference blocks are supplied separately, top
    fallbacks appear in target, source-reference, runtime-input order. Bottom
    fallbacks appear in runtime-input, target, source-reference order, keeping
    runtime input before the appended context as before. Legacy combined-
    context arguments stay available for older callers.
    """
    if target_references is not None or source_references is not None:
        target = target_references or ''
        source = source_references or ''
        if target_has_sections and target:
            target += '\n\n' + TARGET_SECTION_RANGE_NOTE
        if source_has_sections and source:
            source += '\n\n' + SOURCE_SECTION_RANGE_NOTE

        input_token = placeholder or DEFAULT_INPUT_PLACEHOLDER
        explicit_target = bool(target and TARGET_REFERENCES_PLACEHOLDER in body)
        explicit_source = bool(source and SOURCE_REFERENCES_PLACEHOLDER in body)
        explicit_input = bool(
            requires_user_input and input_token in body and
            not ((input_token == TARGET_REFERENCES_PLACEHOLDER and explicit_target) or
                 (input_token == SOURCE_REFERENCES_PLACEHOLDER and explicit_source)))
        replacements = {}
        if explicit_target:
            replacements[TARGET_REFERENCES_PLACEHOLDER] = target
        if explicit_source:
            replacements[SOURCE_REFERENCES_PLACEHOLDER] = source
        if explicit_input:
            replacements[input_token] = user_input
        if replacements:
            result = _replace_context_tokens(body, replacements)
        else:
            result = body

        top_sections = []
        bottom_sections = []
        for block, explicit, placement in (
                (target, explicit_target, target_placement),
                (source, explicit_source, source_placement)):
            if block and not explicit:
                (top_sections if placement == 'top' else bottom_sections).append(block)

        if requires_user_input and user_input and not explicit_input:
            label = sanitize_input_label(input_label)
            input_section = f'## {label}\n{user_input}'
            if input_placement == 'top':
                top_sections.append(input_section)
            else:
                # Preserve the existing append convention: runtime input
                # precedes the target and source context at the bottom.
                bottom_sections.insert(0, input_section)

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
            input_section = f'## {label}\n{user_input}'
            if input_placement == 'top':
                result = f'{input_section}\n\n{result}' if result else input_section
            else:
                result += f'\n\n{input_section}'

    context = context_block
    if has_sections:
        context += ('\n\n' if context else '') + SECTION_RANGE_NOTE
    if context:
        result += '\n\n' + context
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
    source_placement = context.get('source_placement', 'top')
    if source_placement not in ('top', 'bottom'):
        source_placement = 'top'

    body_has_target_token = TARGET_REFERENCES_PLACEHOLDER in body
    body_has_source_token = SOURCE_REFERENCES_PLACEHOLDER in body
    body_has_input_token = bool(placeholder and placeholder in body)

    guidance = [
        (f'Target references: Active — '
         f'{"Explicitly placed in body" if body_has_target_token else "fallback applies when token is omitted"}; '
         f'token {TARGET_REFERENCES_PLACEHOLDER!r}; '
         f'if omitted, automatically {"prepended" if target_placement == "top" else "appended"} '
         f'as target context ({"Top (Prepend)" if target_placement == "top" else "Bottom (Append)"}) '
         'from the active project tree'
         if targets else 'Target references: Inactive'),
        (f'Source references: Active — '
         f'{"Explicitly placed in body" if body_has_source_token else "fallback applies when token is omitted"}; '
         f'token {SOURCE_REFERENCES_PLACEHOLDER!r}; '
         f'if omitted, automatically {"prepended" if source_placement == "top" else "appended"} '
         f'as reference context ({"Top (Prepend)" if source_placement == "top" else "Bottom (Append)"}) '
         'from the active project tree'
         if references else 'Source references: Inactive'),
    ]
    if requires_input:
        heading_label = sanitize_input_label(label)
        guidance.append(
            f'Runtime text: Active — Label: "{label}", Token: {placeholder!r}; '
            f'{"Explicitly placed in body" if body_has_input_token else "fallback applies when token is omitted"}. '
            f"Place '{placeholder}' anywhere in your Prompt Body where the input should be injected. "
            f"If omitted, it will be automatically {'prepended' if placement == 'top' else 'appended'} "
            f"under '## {heading_label}' ({'Top (Prepend)' if placement == 'top' else 'Bottom (Append)'}). "
            'The token is only an internal replacement marker; refer to the input by any name '
            'in your instructions, as long as the token marks where its content should go.'
        )
    else:
        guidance.append('Runtime text: Inactive')
    guidance.append('The sample data below is illustrative; selected items supply the real paths and locators.')

    target_context = format_candidate_context(_sample_candidates('target'), 'target') if targets else ''
    source_context = format_candidate_context(_sample_candidates('reference'), 'reference') if references else ''
    assembled = assemble_prompt(
        body, requires_user_input=requires_input, input_label=label,
        placeholder=placeholder,
        user_input='<sample user input text>' if requires_input else '',
        input_placement=placement,
        target_references=target_context,
        source_references=source_context,
        target_has_sections=targets,
        source_has_sections=references,
        target_placement=target_placement, source_placement=source_placement)
    return '\n'.join(guidance), assembled


def _cli():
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
        if len(fields) not in (7, 8, 12):
            return 2
        if len(fields) == 12:
            (body, target, source, target_sections, source_sections, requires,
             label, token, user_input, input_placement, target_placement,
             source_placement) = [field.decode('utf-8') for field in fields]
            output = assemble_prompt(
                body, requires_user_input=requires == 'Yes', input_label=label,
                placeholder=token, user_input=user_input,
                input_placement=input_placement,
                target_references=target, source_references=source,
                target_has_sections=target_sections == 'Yes',
                source_has_sections=source_sections == 'Yes',
                target_placement=target_placement,
                source_placement=source_placement)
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
