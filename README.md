# Prompt Picker

![Platform: Linux](https://img.shields.io/badge/platform-Linux-2ea44f)
![Shell: Bash](https://img.shields.io/badge/shell-Bash-4EAA25)
![Python: 3](https://img.shields.io/badge/Python-3-3776AB)
![UI: GTK 3](https://img.shields.io/badge/UI-GTK%203-4A86CF)

**Project-aware prompt generation for Linux desktops.** Prompt Picker finds a project inventory, lets you choose files or indexed Markdown sections, and builds a focused prompt with stable paths and locators. A Bash launcher coordinates the workflow, a PyGObject GTK 3 window provides the interactive menu, and a Python catalog module parses built-in and project-defined sources.

## Key Features

- **Inventory-based project discovery:** a directory qualifies as a project root only when it contains `FILEPATH.md`. Project discovery checks the launch directory, directories in the active window's accessible process tree, and the install directory. Other files and source manifests never qualify a root.
- **Dynamic source catalog:** the selected root's optional `.prompt_sources.json` registers additional file inventories or Markdown section indexes for **Target** and **Reference** selection. Sources can be managed from **Manage Sources…** after a project root is selected.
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
├── source_catalog.py      # Project manifest loading, validation, and parsers
├── prompt_assembly.py     # Shared clipboard assembly and sample preview rules
├── AGENTS.md              # Repository-specific development and maintenance guide
├── FILEPATH.md            # Built-in inventory and project-root marker
├── README.md
└── tests/                 # Headless unit and integration tests; opt-in X11 UI tests
    ├── test_git_remove.py
    ├── test_picker_gui.py
    ├── test_picker_ui.py
    └── test_source_catalog.py
```

`prompt_picker.sh` discovers an inventory and runs the workflow. Its menu requests use a Rofi `dmenu`-style argument and selection model; `picker_ui.py` handles those requests in the persistent GTK 3 window. `source_catalog.py` loads sources only for the already-selected project root and returns stable source and item identities to the workflow. `prompt_assembly.py` replaces target, source-reference, and runtime-input tokens and places missing sections at their independent configured top or bottom positions for both the GTK preview and clipboard output.

The Bash worker keeps one Python menu client open for the session, and the GTK window saves each request with its response. When Prompts is selected, the existing GTK process loads that selected root's source catalog and returns it with the menu choice. Back restores a saved menu directly; changing an earlier choice starts a worker with the already-discovered inventory list. This keeps navigation from repeating project discovery or starting a Python interpreter for every menu. Prompt and category edit data travels as packed records, preserving tabs and newlines in prompt text across the Bash/GTK boundary.

The worker also keeps the serialized custom-prompt catalog in memory between menu requests and checks its file signature before reuse, so external changes are picked up while repeated menu reads avoid reopening and reloading an unchanged catalog. Prompt writes continue to use temporary files and atomic rename.

## Prerequisites

| Component | Purpose |
| --- | --- |
| Bash 4 or newer | Launches the picker and coordinates prompt workflows. |
| Python 3 | Runs the GTK UI and source catalog. |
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

The launch directory is one of the locations checked for `FILEPATH.md`. The picker also checks the active window's accessible process tree and the directory containing the launcher. If more than one inventory is found, choose the project root from the inventory selection window. The active window is captured at launch so the picker can return the generated prompt there.

When a root is selected, the first menu combines inventory rows with **Prompts**. Choose one or more rows to generate a path-focused prompt, or open **Prompts** to select a built-in or saved action. **Manage Sources…** opens the selected root's source catalog editor. If no inventory is found, the picker still offers **Prompts** without a project file catalog.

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

### Root discovery

`FILEPATH.md` is the sole project-root marker. A directory is selectable if and only if it contains that file. The launcher checks a small set of relevant directories—the launch directory, accessible active-window process directories, and the install directory—and offers a choice if several inventories are found. It does not search for project roots using `.prompt_sources.json`, section indexes, or other files.

Only after a root has been selected through its `FILEPATH.md` does the catalog load that root's optional `.prompt_sources.json`. The manifest adds selectable sources inside that project; it never discovers projects. Manifest paths, including a section parser's `contentPath`, must be non-empty root-relative paths to files within the selected root. Invalid entries are reported and omitted, and malformed configuration is not silently replaced. The built-in `FILEPATH.md` source is protected from editing or removal.

### Manifest schema

The manifest has schema version `1` and a top-level `sources` array. Each source has a stable `id`, `path`, `displayName`, `parser`, and non-empty `allowedRoles` array. Roles can be `target`, `reference`, or both. Paths use `/` separators and are relative to the selected project root.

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

Both paths named in each entry must exist within the project root. For `filepath_inventory`, the source file contains rows in `TYPE | LABEL | PATH` form. For `markdown_section_table`, the index file must contain a Markdown table with `Section Title` and `Level` columns. Section-title cells must be links into the configured `contentPath`, with a `#anchor`; level values use `H1` through `H6`. For example:

```markdown
| Section Title | Level |
| --- | --- |
| [Quick Start](guides/Guide.md#quick-start) | H2 |
```

Each registered source is offered only for the roles listed in `allowedRoles`. The **Manage Sources…** dialog can add, edit, or remove valid project-managed entries; the built-in `FILEPATH.md` source remains read-only. Source IDs should remain stable so saved prompt settings and selections continue to refer to the same source.

## Prompt Generation

File selections become explicit project-relative paths in the generated prompt. Section selections carry the index path, content path, heading, heading level, and exact anchor. The generated instructions use those locators to inspect only the requested files or section ranges. Sync workflows keep edit targets and read-only references in separate groups, and a file selected in both roles remains identified as a target as well as context.

The picker shows a final **Generate prompt** action before output. On confirmation it writes the generated text to standard output, copies it to the X11 clipboard, and attempts to paste into the window that was active at launch. If no clipboard utility is installed, the prompt is still printed, but clipboard copying cannot complete.

## Running Tests

Run the headless unit and integration suite with Python's standard `unittest` runner:

```bash
python3 -m unittest discover -s tests -v
```

The suite covers root discovery, manifest validation and management, source parsing, prompt UI flows, stable selection identities, and Git prompt behavior. `test_picker_gui.py` is opt-in and is skipped unless an X11 desktop is available, `xdotool` is installed, and `PICKER_GUI_TESTS=1` is set. To include those interactive tests from an X11 session, run:

```bash
PICKER_GUI_TESTS=1 python3 -m unittest discover -s tests -v
```
