# Prompt Picker

![Platform: Linux](https://img.shields.io/badge/platform-Linux-2ea44f)
![Shell: Bash](https://img.shields.io/badge/shell-Bash-4EAA25)
![Python: 3](https://img.shields.io/badge/Python-3-3776AB)
![UI: GTK 3](https://img.shields.io/badge/UI-GTK%203-4A86CF)

**Project-aware prompt generation for Linux desktops.** Prompt Picker resolves the active window's project directory, opens directly to prompt categories, and discovers files, directories, and Markdown headings when a prompt needs context. A Bash launcher coordinates the workflow, a PyGObject GTK 3 window provides the interactive menu, and a Python scanner reads the active project tree.

## Key Features

- **Per-section content formats:** Add Prompt and Edit Prompt can independently select **Default**, **Raw**, **Backticks**, **Double quotes**, **Single quotes**, or **Fenced code block** for Target, Reference, User Input, Git Diff, and Git Status. Path formats wrap selected paths or heading values while leaving their explanatory descriptions readable. Backtick delimiters and fenced blocks grow to accommodate backticks in the content; candidate fences occupy separate lines. The same assembly rules drive preview and generated output; settings persist with each prompt.

- **Active project context:** on each shortcut invocation, before GTK opens, the launcher captures the active X11 window ID, title, and PID. `project_context.py` reads its CWD from `/proc`, matches shared terminal-server children to the captured terminal title, resolves the containing Git root, and shows that folder name in the picker title. If active-window lookup fails, it uses the launch directory.
- **Direct prompt launch:** the first screen is the **Prompts** category list. The picker never asks the user to choose a project or `FILEPATH.md` inventory.
- **Standalone Sources:** choose **Sources** in the main window or press Alt+S to select Entire Project Tree, Markdown Files and Sections, Git Changed Files, or Git Branches. Select items with the usual multi-select picker to paste descriptive references directly into the captured window. References distinguish the project root, root-level files, nested paths, Markdown sections, and Git branches; multiple selections appear on separate lines.
- **Lazy project-tree discovery:** standalone Sources or the first Target, Reference, or source-based User Input request scans the active root for non-ignored files and directories, then reads `*.md` files for H1–H3 headings. Results are cached for the picker session. `FILEPATH.md`, Theory Guide files, and project manifests are ordinary project files when present; discovery does not depend on them.
- **Keyboard-first GTK interface:** use the Left Arrow to return to the previous stage. Menus have no textual **Back** rows. Enter confirms a single choice; in multi-select lists, Enter toggles the highlighted row. **Done** is revealed when appropriate, and Ctrl+Enter can confirm a multi-selection from the candidate list.
- **Selection after edits:** saving a category or prompt keeps its row highlighted, even after renaming or reordering. Adding a prompt from a category keeps that category selected; deleting a row selects a neighboring item when possible.
- **Universal prompt context:** every discovered file, directory, and Markdown heading can be selected as a Target to act upon or a read-only Reference. Markdown headings appear beneath their parent file in the candidate list. Generated prompts describe selected project items by type and project-relative path; Reference context is explicitly marked read-only.
- **Unified prompt catalog:** every prompt is stored in one TSV catalog. The repository's `default-prompts.tsv` seeds the user catalog on first launch; after that, adding, editing, reordering, and deleting prompts updates `${XDG_CONFIG_HOME:-$HOME/.config}/prompt-picker/custom-prompts.tsv` directly. Category order and empty categories are stored in the same catalog as `#CATEGORY` rows with base64-encoded names. Legacy `category-order.tsv` files are migrated under the storage lock and renamed to `category-order.tsv.migrated.bak`. Use **Sync to Repo** in the main window and confirm to export the live catalog back to `default-prompts.tsv`; if both files already match byte-for-byte, the window reports that and skips confirmation and writing. You can also run `bash prompt_picker.sh --sync-default-prompts` from a terminal. Both export paths validate the UTF-8 TSV and preserve its bytes.
- **Prompt groups:** use **Groups** on a category row to add, rename, or delete groups. Group headers, including empty groups, provide inline **Add Prompt**, **Edit Group**, and **Delete Group** actions; Edit Group changes the group name. Deleting a group confirms its name and prompt count and permanently deletes its prompts. Add/Edit Prompt offers a category-scoped **Group** selector with **None (Ungrouped)**; **Move** on a prompt row opens a quick group selector and an **Ungroup** action. Category prompt lists number displayed prompts sequentially, with indented prompts under their group headings in saved group order and ungrouped prompts at the category root. Group identities, ordering, and memberships live in the unified catalog, including when synced to the seed.
- **Prompt editing and context:** prompts declare whether they require Target/Reference selection and optional User Input. Target and Reference cards provide optional custom selection labels, and the User Input option has a per-prompt label field for the runtime question and assembled heading. **Add Category** creates and orders a category, including empty categories that persist after restart. Each category row has **Add Prompt**, **Edit Category**, and **Delete Category** actions in that order. **Add Prompt** opens the full **Edit Prompt** form in create mode, with the selected category fixed, a blank prompt name and body, no copied prompt settings, and the normal new-prompt defaults. The form places its header, grouped Target/Reference/User Input and Git Diff/Git Status cards, and side-by-side **Prompt Body** and **Assembled Preview** panes in one continuous scroll area. **Order in Category**, **Cancel**, and **Save** stay fixed in the footer. A slim token toolbar between the body and preview inserts context markers or optional tokens at the body editor cursor. Save creates the prompt in that category at the chosen order; validation or storage failures appear in a native error dialog, and Cancel leaves storage unchanged. **Git Status** enables status context independently from Git Diff. Use `{{TARGET_ITEMS}}` for editable Targets and `{{REFERENCE_ITEMS}}` for read-only References. Every occurrence of a current context marker is replaced with its selected context; a missing marker omits its context, and inactive References add no context. User Input replaces every configured placeholder (by default `{{USER_INPUT}}`); if absent, User Input is omitted. Clipboard generation and the preview call the same assembly logic. The editor preview substitutes runtime values when available; unresolved context appears as its canonical token with the selected content format. Enabled context without a body marker is omitted. Prompt Body and catalog records keep their canonical tokens. Inactive features add no context. The assembled preview contains no explanatory guidance. Canceling the input dialog skips generation and clipboard changes. Edit or permanently delete a prompt from its row, or manage a category from the **Prompts** list. Category names update their associated prompts, and categories can move to a chosen one-based position. Prompt names, bodies, Target and Reference labels, flags, Target and Reference sources, and row order persist in the unified TSV catalog under `${XDG_CONFIG_HOME:-$HOME/.config}/prompt-picker/`.
- **Independent candidate sources:** Add Prompt and Edit Prompt provide separate `Target Source`, `Reference Source`, and `User Input Source` dropdowns with `Entire Project Tree`, `Markdown Files and Sections`, `Git Changed Files`, and `Git Branches`. Each filters only its own selection and is enabled only while needed. User Input supports Manual, Source, and Source + Manual modes; the last includes clearly labeled selected and manual values. Selected items use the same descriptive formatting as Targets, References, and standalone Sources. Older prompts use Manual mode, and older prompts with one saved Target/Reference source continue to use it for both roles. Markdown mode includes Markdown files and parsed sections; Git Changed Files includes readable modified, staged, unstaged, and untracked files; Git Branches offers local branch names. Empty Git-specific selections report why no candidates are available without falling back.
- **Per-target User Input:** When both Target and User Input are enabled, the editor can opt into **Per-Target Input** and choose a **Mapping Operator** (`->`, `maps to`, `corresponds to`, `syncs with`, or `based on`). The picker collects values using the chosen Manual, Source, or Source + Manual mode. Each Target must receive a value; canceling stops generation. The `{{PER_TARGET_INPUT_MAPPING}}` marker contains a Markdown list of mappings with the selected operator, with each value using the saved input format. The preview shows two example mappings. Existing prompts default to global input and the `->` operator; the seeded Git Rename prompt opts in. Existing user catalogs are not overwritten by seed updates.
- **Per-target Reference:** When Target and Reference are enabled, **Per-Target Reference** maps selections from the configured Reference Source to Targets. The `{{PER_TARGET_REFERENCE_MAPPING}}` marker contains the mappings with the selected operator and content formats. Existing prompts default to grouped References and the `->` operator. Selecting either per-target option automatically enables Target; disabling Target clears both per-target selections.
- **Mapping at runtime:** With per-target mapping enabled, choose automatic matching or select items separately for each Target. Automatic matching shares one item across all Targets or pairs equal numbers in displayed order. For incompatible counts, choose items for each Target, change the automatic selections, or cancel. For automatic Manual User Input, enter one value per line. Per-target selection supports multiple items and lets the same item be selected for multiple Targets. With one Target, the picker directly requests its items. Assignments are collected at execution; the catalog saves the mapping setting rather than project-specific selections. The editor preview uses examples, and the final prompt confirmation shows the resolved assignments.

The mapping toolbar buttons activate independently with their corresponding checkboxes; checking a box does not insert a marker. For a mapping-only body use `{{PER_TARGET_INPUT_MAPPING}}`. To include both standalone context and a mapping, use `{{TARGET_ITEMS}}` and `{{PER_TARGET_INPUT_MAPPING}}`. To use both kinds of mapping, include `{{PER_TARGET_INPUT_MAPPING}}` and `{{PER_TARGET_REFERENCE_MAPPING}}`. Each mapping includes its Targets. For legacy prompts, replace `{{USER_INPUT}}` or `{{REFERENCE_ITEMS}}` where it previously supplied a mapping with the appropriate mapping marker; retain ordinary markers separately if their content is also needed. Existing saved bodies are never rewritten.
- **Per-prompt Git diff and status context:** Git Diff and standalone Git Status can be enabled independently for each prompt. `{{GIT_DIFF}}` inserts `git diff HEAD`, including staged and unstaged tracked changes; without its marker, the diff is omitted. `{{GIT_STATUS}}` inserts `git status --short --branch --untracked-files=all`, which includes branch state plus staged, unstaged, and untracked files; without its marker, the status is omitted. A clean diff can prompt to include the last commit's diff; **Cancel** returns to the prompt category without generating or copying anything. Root commits are supported. Non-Git roots and Git errors stop generation with an error, and either Git payload is truncated at 256 KiB with a notice.
- **Clipboard and paste flow:** after a final **Generate prompt** confirmation, the prompt is printed to standard output, copied to the clipboard, and pasted into the previously active window when available.

## Project Architecture

The repository is a flattened, standalone utility with its launcher and Python modules at the root:

```text
.
├── prompt_picker.sh       # Entry launcher and prompt workflow
├── picker_ui.py           # Persistent GTK 3 UI and menu orchestrator
├── project_context.py     # Active-window CWD and Git-root resolution
├── project_candidate_scanner.py # Project-item discovery scanner
├── prompt_assembly.py     # Shared candidate formatting, clipboard assembly, and preview rules
├── prompt_groups.py       # Group catalog validation and atomic mutations
├── default-prompts.tsv    # Seed catalog copied on first launch
├── AGENTS.md              # Repository-specific development and maintenance guide
├── FILEPATH.md            # Project file; not used for discovery
├── README.md
├── Report.md              # Menu architecture and verification report
└── tests/                 # Headless unit and integration tests; opt-in X11 UI tests
    ├── test_git_remove.py
    ├── test_picker_gui.py
    ├── test_picker_ui.py
    ├── test_project_context.py
    └── test_project_candidate_scanner.py
```

`prompt_picker.sh` captures the active window context before opening the UI and starts directly at the **Prompts** categories. `project_context.py` reads process working directories from Linux `/proc`, matches child shells for shared terminal windows using the captured title, and uses `git rev-parse --show-toplevel` to resolve the project folder displayed in the GTK title. Its fallback is the launch directory. Menu requests use a Rofi `dmenu`-style argument and selection model; `picker_ui.py` handles those requests in the GTK 3 window, including native confirmations that do not add steps to navigation history. The scanner in `project_candidate_scanner.py` reads the active root when standalone Sources or a selected prompt requests project context and returns stable candidate identities plus structured locators for files, directories, and headings. `standalone_sources.py` renders selected locators as descriptive references for direct paste. `prompt_assembly.py` formats those locators by candidate type and role, replaces Target, Reference, User Input, Git Diff, and Git Status tokens, omitting unmarked context in both the GTK preview and clipboard output. It also captures bounded Git diffs and `git status --short --branch --untracked-files=all` output from the active project root.

Each prompt row offers **Duplicate** to create a copy immediately after it, retaining all settings and its group membership. The copy receives a new ID and the name `Name (Copy)`, or `Name (Copy 2)`, `Name (Copy 3)`, and so on when that name already exists in the same category and group. Use **Edit** to adjust the copy.

Each shortcut invocation starts a GTK window with a newly captured active-window context, so switching terminals starts the next picker with that terminal's project root. During a picker session, the Bash worker keeps one Python menu client open and the GTK window saves each request with its response. Every category uses the same indexed prompt menu and resolves the chosen row to its saved prompt ID before execution. Back restores a saved menu directly. The bottom action bar includes **Sync to Repo**, which reports when the catalog is already current or confirms that the entire catalog across all categories will be exported, then reports the result in the window. Prompt and category edit data travels as packed records, preserving tabs and newlines in prompt text across the Bash/GTK boundary.

The worker loads the catalog before the window is shown, so its initial category list is ready at presentation. The worker reuses repeated category and input metadata decoding during each validated load, keeps serialized custom-prompt records in memory between menu requests, and checks their file signature before reuse, so external changes are picked up. Prompt writes continue to use a temporary file and atomic rename.

Active-window details are captured before GTK starts; project-root resolution runs alongside GTK initialization. The title updates and the catalog worker starts when that resolution finishes. Set `PICKER_STARTUP_TRACE=1` when launching from a terminal to log timestamps for startup milestones to standard error.

If prompt preparation fails or is canceled, the picker returns to its category so you can try again. Unexpected row activation errors and worker failures are reported and restart the menu; diagnostic details remain on standard error.

## Prerequisites

| Component | Purpose |
| --- | --- |
| Bash 4 or newer | Launches the picker and coordinates prompt workflows. |
| Python 3 | Runs the GTK UI and dynamic project scanner. |
| Git | Resolves the active directory to its repository root when it is inside a repository. |
| PyGObject (`python3-gi`) with GTK 3 | Provides the picker window and interactive menus. |
| Rofi `dmenu` conventions | Defines the menu request interface; the included GTK window renders it. |
| X11 desktop session | Supports active-window discovery, clipboard integration, and automatic paste. |
| `xclip` or `xsel` | Copies generated prompts to the clipboard. |
| `xdotool` | Enables active-window capture and automatic paste when available. |

The menu requests follow Rofi's `dmenu` conventions, but the normal launcher routes them through the included GTK interface; an external `rofi` executable is not needed. Without `xdotool`, the picker can still run and copy a prompt, but it cannot capture or paste into the previously active window.

## Quick Start

Run the launcher from a terminal:

```bash
cd /path/to/prompt-picker
bash prompt_picker.sh
```

Or make it executable once and run it directly:

```bash
chmod +x prompt_picker.sh
./prompt_picker.sh
```

Before the GTK window opens, the launcher captures the active X11 window ID, title, and PID, then resolves the working directory through `/proc/<pid>/cwd`. For shared terminal-server processes, it reads the child shell CWD matching that window's title. Git repositories display the Git root folder name in the window title; other directories display their own folder name. If active-window lookup fails, the launch directory supplies the context. The first screen always shows **Prompts** categories, regardless of whether the active root contains `FILEPATH.md`.

When a selected prompt requests Targets or References, the picker lazily scans the active root and caches the result for that worker session. The candidate list includes non-ignored directories and files, plus H1–H3 headings nested under each Markdown file. Every discovered project item is available for both roles. Git ignore rules and common metadata directories are respected; roots without Markdown files or with no candidates are handled without requiring manifests.

### Keyboard navigation

- Use the arrow keys to move through a menu and Enter to choose a single item.
- In single-choice lists, click a row to focus it and click the focused row again to choose it. The mouse wheel scrolls the list.
- Use Left Arrow to return to the preceding stage; no menu row is needed for Back.
- In multi-select views, Enter or Space toggles the highlighted row. The selected-items panel shows the current selection.
- Candidate directories and Markdown files with sections start collapsed. Click ▶ or press Right to expand; click ▼ or press Left to collapse. Double-click a parent row to toggle its expansion. Click anywhere on a candidate row to toggle its selection independently. Filtering reveals matching descendants and their ancestors; hidden selections remain in the selected-items panel.
- To finish a multi-select stage, click **Done** in the bottom action bar, use Ctrl+Enter while the list has focus, or move to the most recently selected row and press Right Arrow to reveal and focus **Done**, then press Enter. Menu clients can opt into selecting and submitting a terminal candidate on double-click with `-multi-double-click-submit`.
- Use Escape to return to the preceding stage, or close the picker from Prompts. Returning to an earlier stage preserves the selections already made in later stages when those stages remain valid.

The `XDG_CONFIG_HOME` environment variable controls where the live prompt catalog and category ordering live. If `custom-prompts.tsv` is missing, the launcher copies the repository's `default-prompts.tsv` there on first use. Prompt edits and deletions update that catalog directly. If `XDG_CONFIG_HOME` is unset, Prompt Picker uses `$HOME/.config/prompt-picker/`. Use **Sync to Repo** in the main window or run `bash prompt_picker.sh --sync-default-prompts` to validate and overwrite the repository seed from a locked snapshot of the live prompt catalog. This export includes category ordering and empty categories. For terminal applications, `PROMPT_PICKER_PASTE_KEY` can override the default `shift+Insert` paste key.

### Optional desktop shortcut

On Linux Mint Cinnamon, add a custom keyboard shortcut in **System Settings → Keyboard → Shortcuts → Custom Shortcuts**. Set the command to the absolute launcher path, for example:

```text
bash /home/your-user/Documents/prompt-picker/prompt_picker.sh
```

Bind it to **Super+F** or another available key combination. Launching through the shortcut lets Prompt Picker capture the active window before opening its interface.

## Project Roots and Candidate Discovery

In **Sources**, select **Tree** to choose one or more directories, including the project root, shown as `.` with its directory name. Right expands a collapsed directory; otherwise it selects a directory or focuses **Done** on the most recently selected directory. The picker copies a separate recursive tree for each directory to the clipboard and displays a notification. Trees follow the candidate scanner's ignore and metadata rules. With **Tree** unchecked, Sources copies and pastes descriptive references as usual. Candidate icons identify directories, files, Markdown files and sections, and Git branches; changed files carry a badge.

### Active project context and scanning

Every launch captures the currently active X11 window before creating the GTK window. The launcher reads the active process CWD through `/proc`; when a terminal emulator PID is shared by several windows, it identifies the shell associated with the captured window title and uses that shell's CWD. Inside a Git repository, the Git top-level directory becomes the project root. If active-window lookup fails, the launch CWD is used. The picker opens on **Prompts**; it does not show a project-root selection screen.

The candidate scan runs only after a selected prompt asks for Target or Reference context. It walks the resolved project root, observes Git ignore rules (or local `.gitignore` rules outside a Git worktree), skips metadata directories, and parses Markdown headings while excluding fenced code blocks. Each file or directory has a stable project-relative locator. A heading carries its parent Markdown file path plus heading text, level, line, and anchor. The GTK list keeps each Markdown file beside its indented heading rows; selections use stable identities so duplicate labels cannot redirect a choice. Every discovered project item can serve as either a Target or a Reference; prompt definitions declare only whether each role is enabled. Each prompt stores independent Target and Reference sources that filter candidates to the full tree, Markdown files and sections, Git changed files, or Git branches; legacy rows with one source reuse it for both roles, and older rows without a source default to the full tree.

### Context terminology

The picker uses four distinct terms. A **Target** is any project item on disk—a regular file, directory, Markdown file, or Markdown section—that the user wants to act upon by modifying, updating, deleting, renaming, moving, inspecting, or refactoring it. A **Reference** is any project item on disk used solely as immutable, read-only context or basis for acting on a Target. **User Input** is an ephemeral runtime value entered manually, selected from project candidates, or supplied through both methods. **Source** means discovery origin or provenance: the active project root, or for a Markdown section only, its containing Markdown file recorded as `parent_file`. A selected Target, Reference, or User Input is never called a Source in generated prompt text. Legacy prompt storage columns named `target_source`, `reference_source`, and `source_placement` remain for compatibility.

For example, a prompt body containing `Target: {{TARGET_ITEMS}}`, `Reference: {{REFERENCE_ITEMS}}`, and `User Input: {{USER_INPUT}}` produces role-separated text such as:

```text
Target: the file "app.py" at path "src/app.py"
Reference: (Reference only — read-only; do not modify; use this as the basis for the requested changes: the file "design.md" at path "docs/design.md".)
User Input: The application crashes when I open the settings page.
```

When User Input has no inline token, it is omitted. The current Target marker is `{{TARGET_ITEMS}}`, and the current Reference marker is `{{REFERENCE_ITEMS}}`.

## Prompt Generation

Generated context uses concise project-relative descriptions: files, Markdown files, directories, and Markdown sections each keep their type and location in the prompt. Folder descriptions distinguish folders in the project root from nested folders, which include their relative paths. A selected Markdown section names its heading and `parent_file`, followed by shared guidance to limit work to the selected section range. References state that they are read-only and provide context or a basis for requested Target changes. User Input remains visibly separate from disk-based References. Sync workflows preserve Target and Reference roles, including when the same candidate is selected in both roles. Prompts with Git Diff enabled capture `git diff HEAD` across the active root; a clean tree opens an OK/Cancel question about using the last commit, and Cancel stops before prompt confirmation or clipboard output. The canonical `{{GIT_DIFF}}` marker places the patch in the body; otherwise the diff is omitted. Prompts with Git Status enabled capture `git status --short --branch --untracked-files=all`, including staged, unstaged, and untracked files. `{{GIT_STATUS}}` places the status block in the body; otherwise the status is omitted. Capture errors stop assembly, and either payload above 256 KiB carries a truncation notice.

The picker shows a final **Generate prompt** action before output. On confirmation it writes the generated text to standard output, copies it to the X11 clipboard, and attempts to paste into the window that was active at launch. If no clipboard utility is installed, the prompt is still printed, but clipboard copying cannot complete.

## Running Tests

Run the headless unit and integration suite with Python's standard `unittest` runner:

```bash
python3 -m unittest discover -s tests -v
```

The suite covers active-window project context resolution, dynamic project scanning and item-source candidate filtering, prompt creation and editing persistence, stable selection identities, and Git prompt and diff behavior. `test_picker_gui.py` is opt-in and is skipped unless an X11 desktop is available, `xdotool` is installed, and `PICKER_GUI_TESTS=1` is set. To include those interactive tests from an X11 session, run:

```bash
PICKER_GUI_TESTS=1 python3 -m unittest discover -s tests -v
```
# Optional prompt sections

In Add or Edit Prompt, enable **Optional** beside a component to offer a Skip choice at runtime. Its center toolbar button then inserts an optional token instead of the ordinary marker. When skipped or empty, the token disappears; when supplied, it renders the formatted content. See `BODY_PROMPT_RULES.md` for all five tokens and migration from legacy blocks. The bundled C++ rewrite prompt uses this for its optional design directives.
# Candidate quick filters

Candidate selection includes quick filters for All, Markdown, C/C++, Web/UI, Scripts, and Git Changed. Use the buttons or Alt+1 through Alt+6; the search box narrows the active filter. Matching descendants reveal their ancestors, and changing filters or collapsing nodes preserves selections. Git Changed uses the working-tree status captured during candidate discovery and shows no matches outside a Git repository or when nothing has changed; chip clicks do not rescan the project.

Select All selects only visible candidates matching both filters, leaving hidden selections intact. Press Ctrl+A while the candidate list has focus, or use the button; individual candidates can still be unchecked afterward.
