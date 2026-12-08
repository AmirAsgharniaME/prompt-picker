# Prompt Body Rules

This document describes the current implementation in `prompt_assembly.py`, `picker_ui.py`, and `prompt_picker.sh`. It is based on runtime behavior and editor controls; it does not rely on prompt catalog text.

## 1. Architecture Overview

The saved Prompt Body is the central template. At execution, the launcher gathers enabled target and reference selections, user input, and Git context, then passes the body and those values to `prompt_assembly.py`. The assembler returns the text that the launcher prints, copies to the clipboard, and pastes. In the normal saved-prompt path, the final call does not append a second target/reference block after assembly.

The body stays in its authored position. For each enabled context, the assembler replaces its recognized marker wherever it occurs in the body. If the marker is absent, the corresponding fallback setting can place a generated section before or after the body. Thus the body is neither wrapped in a fixed outer prompt nor always followed by every context section.

Injected top sections are ordered Target, Reference, then User Input. Git Status and Git Diff follow those sections in that order when their fallback is Top. At the bottom, User Input comes first, followed by Target, Reference, Git Status, and Git Diff when each uses Bottom. Empty sections are omitted. Explicitly replaced sections remain at the marker's location, so their relative order is authored in the body.

Generated fallback headings and labels are implementation details: ordinary User Input fallback is headed `## User Input — <label>`; default Git blocks have `## Git Status` or `## Git Diff` headings. Target and Reference context are rendered as descriptions, not under fixed generated headings. A selected Markdown heading can add role-specific scope guidance. Reference descriptions explicitly say they are read-only. The body can establish any additional task framing and section headings it needs.

## 2. Tokens vs Programmatic Injection

The assembler does exact string replacement for recognized markers. If a marker is absent, the enabled value is injected programmatically at its saved Top or Bottom fallback. A token in the body takes precedence over its fallback setting. A marker whose feature is disabled or whose runtime value is empty does not cause runtime content to be inserted.

Recognized markers are:

| Marker | Runtime value |
| --- | --- |
| `{{TARGET_ITEMS}}` | Selected target descriptions. |
| `{{REFERENCE_ITEMS}}` | Selected reference descriptions, including read-only wording. |
| `{{USER_INPUT}}` | User Input; this is the canonical default marker. |
| The prompt's configured Input Placeholder Token | User Input, if that exact configured string occurs in the body. The default is `{{USER_INPUT}}`; the canonical marker is also accepted as a compatibility alias when a custom input marker is configured. |
| `{{GIT_DIFF}}` | Captured current Git diff, or the last-commit diff after the user accepts that fallback when no current diff exists. |
| `{{GIT_STATUS}}` | Captured short Git status including branch and untracked files. |

The five canonical markers are also available as editor toolbar insertions. Put a marker directly in the Prompt Body wherever its content should appear. The User Input field allows a configured alternate marker; it does not create a general token system for arbitrary values. Repeated occurrences of a recognized marker are replaced.

Git has one special case: when both Git Diff and Git Status are enabled, but the body contains only one of their two markers, both blocks are inserted at that marker, Status first and Diff second. When both markers occur, each receives its own block. When neither occurs, each uses its own fallback placement.

## 3. Target Items and Per-Target Mappings

Target selection is rendered as concise type-and-project-relative-path descriptions. Depending on the candidate, the description identifies a directory, file, Markdown file, Markdown section and its containing file, or Git branch. Multiple target descriptions are joined as a readable list. References are rendered one per line with explicit read-only instructions. Selected Markdown sections can add guidance to locate the heading in its parent Markdown file and observe the selected range boundaries.

When Per-Target Input is enabled together with Targets and User Input, the runtime collects one non-empty input for each selected target. In Source mode the input comes from selected project candidates; in Manual mode it is typed; in Source + Manual mode both portions are collected and labeled `Selected item:` and `Manual input:`. Each target and its corresponding input become one Markdown list row, in target-selection order:

`- <target description> <configured operator> <formatted input>`

The configured operator IDs render as follows: `arrow` → `->`, `maps_to` → `maps to`, `corresponds_to` → `corresponds to`, `syncs_with` → `syncs with`, and `based_on` → `based on`. Invalid or missing operator values fall back to `->`. The operator is chosen in the UI and is not a Prompt Body token or a general assembly delimiter. Pair rows are assembled as the User Input value; the normal input content format is not applied a second time to the complete mapping list.

Write instructions in terms of the meaning of each pair: the value supplied for the corresponding target, such as its requested name, destination, reference, or other per-item instruction. Do not require a literal arrow or a particular operator phrase. The runtime may render any supported operator, and the body should remain valid for all of them.

When Per-Target Reference is enabled with Targets and References, the picker collects exactly one Reference for each Target from the configured Reference Source. The Reference marker or fallback contains a Markdown list mapping each Target to its corresponding read-only Reference, in Target-selection order. Its independently configured operator uses the same IDs and fallback as Per-Target Input. The Target and Reference content formats apply to their respective descriptions. The Target marker or fallback still supplies the selected Targets separately.

The editor preview shows two example mappings for either per-target option. Per-Target Input and Per-Target Reference may both be enabled; write the body so that each mapping is interpreted according to its own role, and keep References read-only.

## 4. Formats, Delimiters, and Escaping

The UI offers independent content formats for Targets, References, User Input, Git Diff, and Git Status:

| Format ID | Behavior |
| --- | --- |
| `default` | For candidate values, use safe Markdown inline code. For Git values, use a titled Markdown section and a dynamically sized code fence (`diff` or `text`). Other injected values are inserted as supplied. |
| `raw` | Insert the value without wrapping. |
| `backticks` | Wrap in inline backticks using one more backtick than the longest run inside the value; add padding in edge cases where the value begins or ends with a backtick or has surrounding spaces. |
| `double_quotes` | Wrap in double quotes, escaping backslashes and embedded double quotes. |
| `single_quotes` | Wrap in single quotes, escaping backslashes and embedded single quotes. |
| `fenced_code_block` | Wrap in a Markdown code fence of at least three backticks and longer than any backtick run in the value. |

For default candidate formatting, backslashes and embedded backticks are escaped, and line breaks are represented as `\\r` or `\\n` inside the inline code value. In quoted candidate formats, CR, LF, and tab are represented as `\\r`, `\\n`, and `\\t`. In non-default Git formats, the assembler emits the titled section and applies the chosen wrapper; default Git formatting instead chooses a safe fence longer than any run in the captured patch or status. Fenced-code-block formats may add line breaks around the injected value to keep it on its own fence lines.

These format settings apply to generated context values, not as a transformation over the authored Prompt Body. The assembler does not escape arbitrary body text or infer that ordinary text is a marker. Literal path, text, or diff delimiters in the body are authored instructions; only the implementation-generated wrappers described above are automatic.

## 5. Rules for Authors (Prompt Engineers)

- Put each enabled context marker directly in the body at the exact point where the LLM should read that context: `{{TARGET_ITEMS}}`, `{{REFERENCE_ITEMS}}`, `{{USER_INPUT}}`, `{{GIT_DIFF}}`, or `{{GIT_STATUS}}`.
- If context should sit outside the body, omit its marker and choose its Top or Bottom fallback in the prompt editor. Do not assume all context is automatically appended after the body.
- State what the model should do with targets, references, user input, status, or diffs. Markers supply content; they do not define the task by themselves.
- Treat Reference content as read-only. Target content identifies items to act on; the actual scope can include files, directories, Markdown headings, or branches according to the selected source.
- For per-target input or references, tell the model how to use each value with its corresponding target. Refer to the semantic roles of the pair, not a literal `->` or another fixed operator.
- Keep instructions compatible with every selected content format. A value may be raw, quoted, backtick-wrapped, or fenced according to the saved setting.
- Use only the exact supported markers. A misspelled or invented token remains ordinary body text; values not placed by a marker may appear at their configured fallback instead.
- Do not assume a user-input label, target label, reference label, or mapping operator is itself a body marker. These are settings used to label prompts or generated context.
- Avoid putting punctuation that duplicates punctuation generated as part of a complete injected sentence immediately after Target or Reference markers; the assembler has limited handling for doubled articles and periods, not general punctuation repair.
