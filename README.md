# Prompt Picker

![Platform: Linux](https://img.shields.io/badge/platform-Linux-2ea44f)
![Shell: Bash](https://img.shields.io/badge/shell-Bash-4EAA25)
![Python: 3](https://img.shields.io/badge/Python-3-3776AB)
![UI: GTK 3](https://img.shields.io/badge/UI-GTK%203-4A86CF)

**Project-aware prompt generation for Linux desktops.** Prompt Picker resolves the active window's project directory, opens directly to prompt categories, and lets you choose files or indexed Markdown sections when a prompt needs them. A Bash launcher coordinates the workflow, a PyGObject GTK 3 window provides the interactive menu, and a Python catalog module parses built-in and project-defined sources.

## Key Features

- **Active project context:** on each shortcut invocation, before GTK opens, the launcher captures the active X11 window ID, title, and PID. `project_context.py` reads its CWD from `/proc`, matches shared terminal-server children to the captured terminal title, resolves the containing Git root, and shows that folder name in the picker title. If active-window lookup fails, it uses the launch directory.
- **Direct prompt launch:** the first screen is the **Prompts** category list. The picker never asks the user to choose a project or `FILEPATH.md` inventory.
- **Dynamic source catalog:** after a selected prompt requests **Target** or **Reference** context, the active root's optional `.prompt_sources.json` can provide file inventories or Markdown section indexes. Use **Manage Sources…** on the **Prompts** screen to edit that manifest. A root-local `FILEPATH.md` can remain the built-in file inventory source; it does not select or qualify the project root.
- **Two focused parsers:** `filepath_inventory` reads `TYPE | LABEL | PATH` rows, including the inventory's raw-row fallback. `markdown_section_table` reads linked section titles, heading levels, and anchors from a Markdown table.
- **Keyboard-first GTK interface:** use the Left Arrow to return to the previous stage. Menus have no textual **Back** rows. Enter confirms a single choice; in multi-select lists, Enter toggles the highlighted row. **Done** is revealed when appropriate, and Ctrl+Enter can confirm a multi-selection from the file list.
- **Useful prompt context:** generated prompts name selected file paths and provide section headings, levels, content paths, and anchors. They direct the receiving tool to inspect the relevant files or ranges instead of embedding redundant full file contents.
- **Prompt library:** built-in and saved prompts support target/reference selection and optional runtime text input. **Add Category** creates and orders a category, including empty categories that persist after restart. Each category row has **Add Prompt**, **Edit Category**, and **Delete Category** actions in that order. **Add Prompt** opens the full **Edit Prompt** form in create mode, with the selected category fixed, a blank prompt name and body, no copied prompt settings, and the normal new-prompt defaults. The form includes source settings, optional runtime input, independent fallbacks, **Prompt Body**, **Assembled Preview**, and ordering controls. Save creates the prompt in that category at the chosen order; Cancel leaves storage unchanged. Editing a prompt remains a separate action on its prompt row. The creation and edit forms share the fallback controls above the body and preview panes: **Input Fallback**, **Target Fallback**, and **Source Fallback**. A selector locks and reports **Explicitly placed in body** while its active token is present; removing the token re-enables its fallback choice. Edit retains each saved fallback. New prompts default to **Top (Prepend)** when a token is absent. Use `{{TARGET_REFERENCES}}` for editable targets and `{{SOURCE_REFERENCES}}` for read-only source references; every exact token occurrence is replaced with its selected section. An explicit token takes precedence over its fallback, and inactive references add no section. When all fallbacks share a placement, top sections appear as targets, source references, then runtime input before the body; bottom sections appear after the body as runtime input, targets, then source references. Runtime input replaces every configured placeholder (by default `{{USER_INPUT}}`); if absent, input is added under a single-line Markdown heading derived from the configured label, with trailing colons and question marks removed. Clipboard generation and the preview share the same assembly rules. Canceling the input dialog skips generation and clipboard changes. Edit or permanently delete a prompt from its row, or manage a category from the **Prompts** list. Category names update their associated prompts, and categories can move to a chosen one-based position. Confirmed deletion removes prompt IDs, custom records, built-in overrides, and ordering records from user storage. Active built-in IDs, built-in overrides, saved prompts, input labels and placeholders, fallback placements, and ordering are stored per user under `${XDG_CONFIG_HOME:-$HOME/.config}/prompt-picker/`.
- **Clipboard and paste flow:** after a final **Generate prompt** confirmation, the prompt is printed to standard output, copied to the clipboard, and pasted into the previously active window when available.

## Project Architecture

The repository is a flattened, standalone utility with its launcher and Python modules at the root:

```text
.
├── prompt_picker.sh       # Entry launcher and prompt workflow
├── picker_ui.py           # Persistent GTK 3 UI and menu orchestrator
├── project_context.py     # Active-window CWD and Git-root resolution
├── source_catalog.py      # Project manifest loading, validation, and parsers
├── prompt_assembly.py     # Shared clipboard assembly and sample preview rules
├── AGENTS.md              # Repository-specific development and maintenance guide
├── FILEPATH.md            # Optional built-in target-file inventory
├── README.md
└── tests/                 # Headless unit and integration tests; opt-in X11 UI tests
    ├── test_git_remove.py
    ├── test_picker_gui.py
    ├── test_picker_ui.py
    ├── test_project_context.py
    └── test_source_catalog.py
```

`prompt_picker.sh` captures the active window context before opening the UI and starts directly at the **Prompts** categories. `project_context.py` reads process working directories from Linux `/proc`, matches child shells for shared terminal windows using the captured title, and uses `git rev-parse --show-toplevel` to resolve the project folder displayed in the GTK title. Its fallback is the launch directory. Menu requests use a Rofi `dmenu`-style argument and selection model; `picker_ui.py` handles those requests in the GTK 3 window. `source_catalog.py` loads sources from the active root only when a selected prompt asks for target or reference context and returns stable source and item identities to the workflow. `prompt_assembly.py` replaces target, source-reference, and runtime-input tokens and places missing sections at their independent configured top or bottom positions for both the GTK preview and clipboard output.

Each shortcut invocation starts a GTK window with a newly captured active-window context, so switching terminals starts the next picker with that terminal's project root. During a picker session, the Bash worker keeps one Python menu client open and the GTK window saves each request with its response. Back restores a saved menu directly. Prompt and category edit data travels as packed records, preserving tabs and newlines in prompt text across the Bash/GTK boundary.

The worker also keeps the serialized custom-prompt catalog in memory between menu requests and checks its file signature before reuse, so external changes are picked up while repeated menu reads avoid reopening and reloading an unchanged catalog. Prompt writes continue to use temporary files and atomic rename.

## Prerequisites

| Component | Purpose |
| --- | --- |
| Bash 4 or newer | Launches the picker and coordinates prompt workflows. |
| Python 3 | Runs the GTK UI and source catalog. |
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

When a selected prompt requests targets or references, the picker loads the active root's catalog. If that root has `FILEPATH.md`, its entries can be selected as prompt context. The inventory is never used to discover or choose the active project.

### Keyboard navigation

- Use the arrow keys to move through a menu and Enter to choose a single item.
- Use Left Arrow to return to the preceding stage; no menu row is needed for Back.
- In multi-select views, Enter or Space toggles the highlighted row. The selected-items panel shows the current selection.
- To finish a multi-select stage, use Ctrl+Enter while the list has focus, or move to the most recently selected row and press Right Arrow to reveal and focus **Done**, then press Enter.
- Cancel with Escape. Returning to an earlier stage preserves the selections already made in later stages when those stages remain valid.

The `XDG_CONFIG_HOME` environment variable controls where saved prompt definitions, active built-in prompt definitions, and prompt/category ordering live. Confirmed prompt and category deletions remove their records and associated ordering entries from this storage. If it is unset, Prompt Picker uses `$HOME/.config/prompt-picker/`. For terminal applications, `PROMPT_PICKER_PASTE_KEY` can override the default `shift+Insert` paste key.

### Optional desktop shortcut

On Linux Mint Cinnamon, add a custom keyboard shortcut in **System Settings → Keyboard → Shortcuts → Custom Shortcuts**. Set the command to the absolute launcher path, for example:

```text
bash /home/your-user/Documents/prompt-picker/prompt_picker.sh
```

Bind it to **Super+F** or another available key combination. Launching through the shortcut lets Prompt Picker capture the active window before opening its interface.

## Project Roots and Source Configuration

### Active project context and source configuration

Every launch captures the currently active X11 window before creating the GTK window. The launcher reads the active process CWD through `/proc`; when a terminal emulator PID is shared by several windows, it identifies the shell associated with the captured window title and uses that shell's CWD. Inside a Git repository, the Git top-level directory becomes the project root. If active-window lookup fails, the launch CWD is used. No inventory selection is shown, and `FILEPATH.md` is never needed to launch or open the prompt categories.

Only after a selected prompt requests target or reference context does the catalog load the active root's optional `.prompt_sources.json` and `FILEPATH.md` inventory. These files provide selectable sources within the active project; they never discover or select projects. Manifest paths, including a section parser's `contentPath`, must be non-empty root-relative paths to files within the active root. Invalid entries are reported and omitted, and malformed configuration is not silently replaced. The built-in `FILEPATH.md` source is protected from editing or removal.

### Manifest schema

The manifest has schema version `1` and a top-level `sources` array. Each source has a stable `id`, `path`, `displayName`, `parser`, and non-empty `allowedRoles` array. Roles can be `target`, `reference`, or both. Paths use `/` separators and are relative to the active project root.

```json
{
  "version": 1,
  "sources": [
    {
      "id": "docs.files",
      "path": "catalogs/Docs_FILEPATH.md",
      "displayName": "Documentation files",
      "parser": {
        "type": "filepath_inventory",
        "options": {}
      },
      "allowedRoles": ["target", "reference"]
    },
    {
      "id": "guide.sections",
      "path": "guides/Guide_Sections.md",
      "displayName": "Guide sections",
      "parser": {
        "type": "markdown_section_table",
        "options": {
          "contentPath": "guides/Guide.md"
        }
      },
      "allowedRoles": ["target"]
    }
  ]
}
```

Both paths named in each entry must exist within the active project root. For `filepath_inventory`, the source file contains rows in `TYPE | LABEL | PATH` form. For `markdown_section_table`, the index file must contain a Markdown table with `Section Title` and `Level` columns. Section-title cells must be links into the configured `contentPath`, with a `#anchor`; level values use `H1` through `H6`. For example:

```markdown
| Section Title | Level |
| --- | --- |
| [Quick Start](guides/Guide.md#quick-start) | H2 |
```

Each registered source is offered only for the roles listed in `allowedRoles`. Project-managed entries are stored in the active root's `.prompt_sources.json`; the built-in `FILEPATH.md` source remains protected. Source IDs should remain stable so saved prompt settings and selections continue to refer to the same source.

## Prompt Generation

File selections become explicit project-relative paths in the generated prompt. Section selections carry the index path, content path, heading, heading level, and exact anchor. The generated instructions use those locators to inspect only the requested files or section ranges. Sync workflows keep edit targets and read-only references in separate groups, and a file selected in both roles remains identified as a target as well as context.

The picker shows a final **Generate prompt** action before output. On confirmation it writes the generated text to standard output, copies it to the X11 clipboard, and attempts to paste into the window that was active at launch. If no clipboard utility is installed, the prompt is still printed, but clipboard copying cannot complete.

## Running Tests

Run the headless unit and integration suite with Python's standard `unittest` runner:

```bash
python3 -m unittest discover -s tests -v
```

The suite covers active-window project context resolution, root discovery, manifest validation and management, source parsing, prompt UI flows, stable selection identities, and Git prompt behavior. `test_picker_gui.py` is opt-in and is skipped unless an X11 desktop is available, `xdotool` is installed, and `PICKER_GUI_TESTS=1` is set. To include those interactive tests from an X11 session, run:

```bash
PICKER_GUI_TESTS=1 python3 -m unittest discover -s tests -v
```
