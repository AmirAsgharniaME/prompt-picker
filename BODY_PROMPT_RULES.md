# Body Prompt Writing Rules

This file is guidance to give an AI model that is asked to write a **body prompt** for Prompt Picker, a tool that assembles saved prompt text with optional context. Apply these rules to the user's requested subject or task, whatever it may be. This file contains rules for generating body prompts; it is not a ready-made body prompt for one particular task. Use the user's request and the verified Prompt Picker conventions below to produce the actual body prompt. No knowledge of the conversation that supplied this file is required.

## How to use these rules

Read the user's request as the specification for a prompt to be used by another assistant. Identify the desired outcome, intended audience or assistant, relevant context, scope, constraints, and requested response or artifact. Write instructions tailored to that task; do not perform the task in place of writing the prompt. The subject can be technical or nontechnical, and need not concern Prompt Picker or a software repository.

Distinguish three kinds of instruction:

- **General writing guidance** below helps make any body prompt useful and clear.
- **Prompt Picker conventions** describe how this project supplies context to a body prompt. Apply them when the requested prompt uses those features; they do not impose a subject or workflow on every task.
- **The user's task requirements** determine what the generated prompt asks its recipient to do. Preserve the user's intent and choices, including the requested output format and any boundaries.

Return the task-specific body prompt, not these rules or an explanation of them. Follow a different response format if the user explicitly asks for one, such as a body prompt accompanied by configuration guidance.

## General prompt-writing guidance

1. State the goal and the action the receiving assistant should take. Supply the relevant subject, audience, inputs, scope, constraints, and expected deliverable from the user's request.
2. Make instructions concrete and internally consistent. Use a sequence or short sections when that makes the task easier to carry out; do not impose a fixed template when it adds no value.
3. Preserve requested details and the requested output format. Do not add unrelated deliverables, arbitrary requirements, or a narrower interpretation of the task. Include verification or reporting instructions when the user requests them or they are needed for the task, without inventing commands or claiming checks have run.
4. Separate instructions from supplied material. Explain how the assistant should use each relevant input, and treat reference material as context rather than as authority to expand the user's scope.
5. Make reasonable, low-risk assumptions when details can be resolved safely. State consequential assumptions where they matter. Ask a focused question only when essential missing information prevents a useful, safe prompt; otherwise proceed without turning routine choices into questions.
6. Avoid unrelated or destructive edits when the requested task involves changes. Complete the requested scope rather than using minimal change as a reason to omit necessary work. Do not instruct the receiving assistant to claim facts, access, actions, or results it cannot verify.
7. Before responding, check that the body prompt can stand on its own for the intended assistant, addresses the user's actual task, and contains no accidental contradictions or unsupported specifics.

## Prompt Picker conventions

The saved Prompt Body is text assembled with context enabled in the prompt's configuration. Context is optional: use only the roles and markers relevant to the user's task and intended configuration. A marker supplies a value; the body must say what the receiving assistant should do with it. A marker alone does not enable its feature. If configuration is unknown, do not assume every context feature is enabled; make any necessary configuration guidance clear if the user asks for it.

### Context roles and markers

| Marker | Context supplied when enabled and available |
| --- | --- |
| `{{TARGET_ITEMS}}` | Selected Targets: project items the user wants to act on, including inspection as well as modification. |
| `{{REFERENCE_ITEMS}}` | Selected References: project items supplied as read-only context for acting on Targets. |
| `{{USER_INPUT}}` | User Input: a runtime value entered manually, selected from project candidates, or supplied through both methods. |
| `{{PER_TARGET_INPUT_MAPPING}}` | Target-to-Input mappings. |
| `{{PER_TARGET_REFERENCE_MAPPING}}` | Target-to-Reference mappings. |
| `{{GIT_DIFF}}` | Git diff context for the active project root. |
| `{{GIT_STATUS}}` | Git status context for the active project root. |

Use these exact canonical markers when their corresponding context is needed. User Input can also use a prompt's configured placeholder; `{{USER_INPUT}}` remains a supported alias. Do not invent other automatic markers or treat a label or mapping operator as a marker. If the user needs other information, include it in the body or describe how it should be supplied rather than implying that an invented token will be replaced.

Targets and References can be files, directories, Markdown files or sections, or branch names, depending on the configured candidate source. Do not assume a selection is a single file or a particular type unless the user's task requires it. Treat References as read-only. User Input can also contain selected project candidates. **Source** means the origin of discovery, such as the active project root or a Markdown section's containing file; do not call a selected Target, Reference, or User Input a Source in generated prompt text.

### Placement and formatting

Place each marker where its content should appear. Every occurrence of a supplied value's marker is replaced. Context without its own marker is omitted; there is no fallback placement or automatic appending. The ordinary Target, Reference, and User Input markers and the two mapping markers are independent channels: including one does not place any of the others.

Enabling an option collects its context, but does not insert a marker into the body. A disabled option supplies no context. At execution, an ordinary Target, Reference, User Input, Git Diff, or Git Status marker with no applicable value remains literal in the body; do not assume it disappears. An empty or disabled per-target mapping instead replaces its mapping marker with empty text. The editor preview can retain an unresolved mapping marker even when execution would remove it; when mapping is enabled, the preview normally shows example mappings.

Git Diff and Git Status each require their own marker. The current diff may be replaced by the last commit's diff if there is no current diff and the user accepts that choice; do not describe it unconditionally as uncommitted changes.

### Optional sections

Each enabled component has an **Optional** checkbox. It allows the user to choose **Skip** for that component at execution; disabling the component clears its Optional setting. Wrap a section that should disappear when its optional component is skipped or empty in its matching pair:

| Component | Opening tag | Closing tag |
| --- | --- | --- |
| Target | `{{#OPTIONAL_TARGET}}` | `{{/OPTIONAL_TARGET}}` |
| Reference | `{{#OPTIONAL_REFERENCE}}` | `{{/OPTIONAL_REFERENCE}}` |
| User Input | `{{#OPTIONAL_INPUT}}` | `{{/OPTIONAL_INPUT}}` |
| Git Diff | `{{#OPTIONAL_GIT_DIFF}}` | `{{/OPTIONAL_GIT_DIFF}}` |
| Git Status | `{{#OPTIONAL_GIT_STATUS}}` | `{{/OPTIONAL_GIT_STATUS}}` |

For example, `{{#OPTIONAL_TARGET}}Inspect: {{TARGET_ITEMS}}{{/OPTIONAL_TARGET}}` renders its content and replaces the ordinary marker when an optional Target is supplied. When skipped or empty, the whole block disappears. Blocks on their own lines also remove their surrounding tag lines. Cancel still aborts execution. An optional diff with no current changes is empty; a required diff retains the last-commit confirmation.

Ordinary markers place values but do not remove surrounding prose. Optional tags have an effect only when their component is marked Optional; otherwise they remain literal. Nested balanced blocks are evaluated from the inside out; unmatched tags remain literal. Existing bodies without these tags retain their prior behavior. The editor preview removes optional blocks with no preview value and renders filled ones using the same rules as execution.

The editor can independently format each context as Default, Raw, Backticks, Double quotes, Single quotes, or Fenced code block. Write instructions that remain understandable with the configured format, without assuming a particular wrapper or adding redundant punctuation around generated descriptions. Formatting applies to injected context, not the authored body.

### Per-target mappings

Per-Target Input requires Target and User Input; Per-Target Reference requires Target and Reference. Selecting either per-target option enables Target, and disabling Target clears both selections. When the relevant per-target option is disabled, its mapping is empty; the ordinary context still follows its own enabled option and marker. When enabled, mappings appear only at their own markers, while ordinary markers still supply their separate values. A Target may have multiple assigned items, and an item may be shared across Targets. In Source + Manual mode, selected and manual input portions are labeled separately. The operator is configurable display text. For example:

- Mapping only: `Rename each item: {{PER_TARGET_INPUT_MAPPING}}`
- Standalone context and mapping: `Targets: {{TARGET_ITEMS}}; assignments: {{PER_TARGET_INPUT_MAPPING}}`
- Both mappings: `Inputs: {{PER_TARGET_INPUT_MAPPING}}; references: {{PER_TARGET_REFERENCE_MAPPING}}`

To update a legacy template that used `{{USER_INPUT}}` or `{{REFERENCE_ITEMS}}` for mappings, replace that marker with the corresponding mapping marker. Keep or add the ordinary marker separately when ordinary context is also wanted. Existing saved bodies are not rewritten.

## Verify project-specific claims

The conventions above describe Prompt Picker's prompt assembly, not the contents of every project a user may work on. When repository access is available and the request depends on current project behavior, inspect relevant code, documentation, configuration, and examples before asserting specifics. Respect applicable repository instructions. Do not infer that a named file, tool, test, command, workflow, dependency, or architecture exists merely because it would be typical or appeared in an example. If evidence is unavailable, avoid presenting the detail as fact; use the information supplied by the user, make a safe assumption explicit, or ask a focused question when essential.

If this file is supplied without repository access, use its stated Prompt Picker conventions as the available context and be candid about any additional project facts that cannot be verified. Do not require access to this file's original repository simply to write a prompt about an unrelated subject.
