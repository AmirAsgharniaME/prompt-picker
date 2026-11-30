#!/usr/bin/env python3
"""Shared prompt assembly and sample preview helpers."""
import base64
import re
import sys


DEFAULT_INPUT_PROMPT_LABEL = 'Enter your input:'
DEFAULT_INPUT_PLACEHOLDER = '{{USER_INPUT}}'
TARGET_REFERENCES_PLACEHOLDER = '{{TARGET_REFERENCES}}'
SOURCE_REFERENCES_PLACEHOLDER = '{{SOURCE_REFERENCES}}'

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
        if (target_has_sections or source_has_sections) and (target or source):
            # Keep the range guidance with selected context and add it once.
            # Prefer the source-reference block to preserve the old appended
            # context order; target context carries it when no source block is
            # active.
            if source:
                source += '\n\n' + SECTION_RANGE_NOTE
            else:
                target += '\n\n' + SECTION_RANGE_NOTE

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
            pattern = re.compile('|'.join(
                re.escape(token) for token in sorted(replacements, key=len, reverse=True)))
            result = pattern.sub(lambda match: replacements[match.group(0)], body)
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
         f'under “Editable targets” ({"Top (Prepend)" if target_placement == "top" else "Bottom (Append)"}) '
         f'from {target_source}'
         if targets else 'Target references: Inactive'),
        (f'Source references: Active — '
         f'{"Explicitly placed in body" if body_has_source_token else "fallback applies when token is omitted"}; '
         f'token {SOURCE_REFERENCES_PLACEHOLDER!r}; '
         f'if omitted, automatically {"prepended" if source_placement == "top" else "appended"} '
         f'under “Read-only references” ({"Top (Prepend)" if source_placement == "top" else "Bottom (Append)"}) '
         f'from {reference_source}'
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

    blocks = []
    if targets:
        entities = [_sample_entity('target', source)
                    for source in _source_names(target_source)]
        blocks.append('Editable targets (process according to the prompt body):\n\n' +
                      '\n\n'.join(entities))
    if references:
        entities = [_sample_entity('reference', source)
                    for source in _source_names(reference_source)]
        blocks.append('Read-only references (do not modify):\n\n' +
                      '\n\n'.join(entities))
    assembled = assemble_prompt(
        body, requires_user_input=requires_input, input_label=label,
        placeholder=placeholder,
        user_input='<sample user input text>' if requires_input else '',
        input_placement=placement,
        target_references=blocks[0] if targets else '',
        source_references=blocks[-1] if references else '',
        target_has_sections=(targets and
                            'Theory Guide Sections' in _source_names(target_source)),
        source_has_sections=(references and
                            'Theory Guide Sections' in _source_names(reference_source)),
        target_placement=target_placement, source_placement=source_placement)
    return '\n'.join(guidance), assembled


def _cli():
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
