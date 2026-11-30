#!/usr/bin/env python3
"""Shared prompt assembly and sample preview helpers."""
import base64
import sys


DEFAULT_INPUT_PROMPT_LABEL = 'Enter your input:'
DEFAULT_INPUT_PLACEHOLDER = '{{USER_INPUT}}'

SECTION_RANGE_NOTE = (
    'When section ranges are selected, treat each section index as an index only. '
    'Use the exact heading, level, content file, anchor, and index row in the locator above; '
    'inspect or edit only the selected range, ending before the next heading of the same or '
    'higher level. When parent and nested sections overlap, respect the explicit boundaries '
    'and process the overlap only once.'
)


def sanitize_input_label(label):
    """Return a single-line, punctuation-trimmed label suitable for a heading."""
    label = ' '.join((label or DEFAULT_INPUT_PROMPT_LABEL).split()).rstrip(':?').rstrip()
    return label or DEFAULT_INPUT_PROMPT_LABEL.rstrip(':?').rstrip()


def assemble_prompt(body, context_block='', has_sections=False,
                    requires_user_input=False,
                    input_label=DEFAULT_INPUT_PROMPT_LABEL,
                    placeholder=DEFAULT_INPUT_PLACEHOLDER, user_input='',
                    input_placement='bottom'):
    """Apply runtime text and append selected context in clipboard order."""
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


def _source_names(configured_source):
    if configured_source == 'Both':
        return ('FILEPATH.md', 'Theory Guide Sections')
    if configured_source == 'Theory_Guide_Sections.md':
        return ('Theory Guide Sections',)
    return ('FILEPATH.md',)


def _sample_entity(role, source):
    if source == 'Theory Guide Sections':
        if role == 'target':
            return (
                '- Source: `Theory Guide Sections`\n'
                '  Heading: `Sample Section`\n'
                '  Level: `2`\n'
                '  Content file: `Theory_Guide.md`\n'
                '  Anchor: `sample-section`\n'
                '  Index file: `Theory_Guide_Sections.md`\n'
                '  Index row: `2`\n'
                '  Index link: `Theory_Guide.md#sample-section`\n'
                '\nSection instructions:\n'
                '- Treat each section index as an index only. Use the exact heading, level, '
                'content file, anchor, and index row above to locate the selected range.\n'
                '- Inspect only the selected heading and its contents, ending immediately '
                'before the next heading of the same or higher level.\n'
                '- Apply the selected prompt only within the selected section ranges; do not '
                'modify unselected sections or unrelated files.\n'
                '- If selected ranges overlap, preserve the explicit selection boundaries '
                'and apply any overlapping change only once.'
            )
        return (
            '- Source: `Theory Guide Sections`\n'
            '  Heading: `Sample Section`\n'
            '  Level: `2`\n'
            '  Content file: `Theory_Guide.md`\n'
            '  Anchor: `sample-section`\n'
            '  Index file: `Theory_Guide_Sections.md`\n'
            '  Index row: `2`\n'
            '  Index link: `Theory_Guide.md#sample-section`\n'
            '\nThese selected section ranges are read-only reference context. Inspect only the '
            'identified ranges and do not modify them.'
        )
    filename = '<sample-target-file.ext>' if role == 'target' else '<sample-reference.md>'
    return f'- Source: `FILEPATH.md`\n  File: `{filename}`'


def sample_assembly(body, context):
    """Build the live sample output and guidance for a prompt body editor."""
    targets = context.get('targets') == 'Yes'
    references = context.get('references') == 'Yes'
    target_source = context.get('target_source', '-')
    reference_source = context.get('reference_source', '-')
    requires_input = context.get('requires_user_input') == 'Yes'
    label = context.get('input_prompt_label') or DEFAULT_INPUT_PROMPT_LABEL
    placeholder = context.get('input_placeholder') or DEFAULT_INPUT_PLACEHOLDER
    placement = context.get('input_placement', 'bottom')
    if placement not in ('top', 'bottom'):
        placement = 'bottom'

    guidance = [
        ('Target files: Active — appended under “Editable targets” from ' + target_source
         if targets else 'Target files: Inactive'),
        ('Reference files: Active — appended under “Read-only references” from ' + reference_source
         if references else 'Reference files: Inactive'),
    ]
    if requires_input:
        heading_label = sanitize_input_label(label)
        guidance.append(
            f'Runtime text: Active — Label: "{label}", Token: {placeholder!r}. '
            f"Place '{placeholder}' anywhere in your Prompt Body where the input should be injected. "
            f"If omitted, it will be automatically {'prepended' if placement == 'top' else 'appended'} "
            f"under '## {heading_label}' ({'Top (Prepend)' if placement == 'top' else 'Bottom (Append)'}). "
            'The token is only an internal replacement marker; refer to the input by any name '
            'in your instructions, as long as the token marks where its content should go.'
        )
    else:
        guidance.append('Runtime text: Inactive')
    guidance.append('The sample data below is illustrative; selected items supply the real paths and locators.')

    blocks = []
    has_sections = False
    if targets:
        entities = [_sample_entity('target', source)
                    for source in _source_names(target_source)]
        blocks.append('Editable targets (process according to the prompt body):\n\n' +
                      '\n\n'.join(entities))
        has_sections = 'Theory Guide Sections' in _source_names(target_source)
    if references:
        entities = [_sample_entity('reference', source)
                    for source in _source_names(reference_source)]
        blocks.append('Read-only references (do not modify):\n\n' +
                      '\n\n'.join(entities))
        has_sections = has_sections or 'Theory Guide Sections' in _source_names(reference_source)
    context_block = '\n\n'.join(blocks)
    assembled = assemble_prompt(
        body, context_block, has_sections, requires_input, label, placeholder,
        '<sample user input text>' if requires_input else '', placement)
    return '\n'.join(guidance), assembled


def _cli():
    if sys.argv[1:] == ['--assemble']:
        fields = sys.stdin.buffer.read().split(b'\0')
        if fields and fields[-1] == b'':
            fields.pop()
        if len(fields) not in (7, 8):
            return 2
        body, block, has_sections, requires, label, token, user_input = [
            field.decode('utf-8') for field in fields[:7]]
        placement = fields[7].decode('utf-8') if len(fields) == 8 else 'bottom'
        output = assemble_prompt(
            body, block, has_sections == 'Yes', requires == 'Yes', label, token,
            user_input, placement)
        sys.stdout.write(base64.b64encode(output.encode('utf-8')).decode('ascii'))
        return 0
    return 2


if __name__ == '__main__':
    raise SystemExit(_cli())
