# Prompt Groups

## Group layout and action labels

Grouped prompt rows are indented beneath their headers. Group headers, including empty groups, display Add Prompt, Edit Group, and Delete Group actions. Edit Group opens the existing name editor; Delete Group retains the existing cascade confirmation. Prompt actions remain on their own rows.

Checks on December 6, 2026:

- `bash -n prompt_picker.sh`: exit 0; no output.
- `python3 -m unittest discover -s tests`: `Ran 257 tests in 53.241s` / `OK (skipped=25)`.
- `PICKER_GUI_TESTS=1 PYTHONPATH=tests python3 -m unittest test_picker_gui.PickerGuiTests.test_empty_group_inline_actions_open_dialogs`: `Ran 1 test in 6.255s` / `OK`; the test runner reported an unclosed-file `ResourceWarning`.

## Category list numbering and inline group actions

Category prompt lists number visible prompts consecutively in rendered order and no longer append redundant group tags. Group headers, including empty groups, offer inline prompt creation with the group selected, rename, and cascade deletion. Actions retain stable group identities and return to the category list. Catalog storage and the repository seed remain unchanged.

Verification on December 3, 2026:

- `bash -n prompt_picker.sh`: exit 0; no output.
- `PYTHONPATH=tests python3 -m unittest test_prompt_groups`: `Ran 16 tests in 4.727s` / `OK`.
- `python3 -m unittest discover -s tests`: `Ran 256 tests in 53.304s` / `OK (skipped=25)`.
- `PICKER_GUI_TESTS=1 PYTHONPATH=tests python3 -m unittest test_picker_gui.PickerGuiTests.test_empty_group_inline_actions_open_dialogs`: `Ran 1 test in 8.103s` / `FAILED (errors=1)`. Setup failed before the test flow with `subprocess.TimeoutExpired: Command '['/usr/bin/xdotool', 'windowactivate', '--sync', '123731971']' timed out after 5 seconds`. The inline GUI flow therefore remains unverified in this session.

Initial inspection found that `prompt_groups.py`, `#GROUP` and `#MEMBER` parsing, launcher preservation paths, and group tests were present in the working tree. The previous report's embedded diff was an older unified-catalog diff, not the current working-tree diff; its group prose described files omitted from that historical diff.

The unified catalog stores group definitions as `#GROUP`, stable group ID, base64 category, and base64 group name. `#MEMBER` maps a prompt ID to a group ID. The order of group records defines group display order; old catalogs without group records load with ungrouped prompts. Empty groups persist independently. Group IDs and scoped names are validated, as are duplicate, missing, and cross-category memberships. Group operations use the existing storage lock and atomic replacement; failed validation leaves the catalog unchanged.

Category rows expose **Groups** for creating, renaming, and deleting groups. A delete confirmation names the group and its prompt count; deletion cascades to its prompts. Category prompt lists show group headings, including empty groups, and ungrouped prompts at the root. Add/Edit Prompt provides a category-scoped **Group** selector; prompt rows provide **Move** and **Ungroup**. Group reordering is not provided; record order is stable.

Prompt creation, editing, ordering, deletion, category rename/deletion, bootstrap, category-order migration, and sync preserve group metadata. Moving a prompt to another category clears its old group unless a valid destination is selected. Sync validates a locked snapshot before replacement; the GTK identical-catalog check validates group metadata. `default-prompts.tsv` was not changed.

The focused tests cover catalog validation and round trips, concurrent mutations, stale confirmations, group display and confirmation text, worker actions, prompt assignment and category changes, category and prompt rewrites, bootstrap, migration, and sync. The X11 tests exercise empty-group creation, the editor selector, and quick move.

Checks actually run:

- `bash -n prompt_picker.sh`: passed.
- `PYTHONPATH=tests python3 -m unittest test_prompt_groups`: 14 passed.
- `python3 -m unittest discover -s tests`: 253 run, passed, 24 opt-in GUI tests skipped.
- `PICKER_GUI_TESTS=1 PYTHONPATH=tests python3 -m unittest test_picker_gui.PickerGuiTests.test_editor_assigns_prompt_to_group test_picker_gui.PickerGuiTests.test_group_manager_creates_empty_group test_picker_gui.PickerGuiTests.test_quick_move_prompt_into_group`: 3 passed; the GUI harness emitted `ResourceWarning` messages for unclosed files.
- `PICKER_GUI_TESTS=1 PYTHONPATH=tests python3 -m unittest test_picker_gui.PickerGuiTests.test_category_add_prompt_saves_new_blank_definition_at_selected_category_order`: failed waiting for the Prompts menu after fixed-coordinate editor interaction; cleanup also timed out activating the parent window while the modal remained open. The display reports 1920×1080, and the dialog was constrained by the desktop; the exact cause of that existing test's interaction failure was not established. Earlier attempts at the new editor test also timed out or clicked the wrong control; the final version and rerun passed.

The confirmation text and cascade are covered by focused tests, but the destructive group confirmation has not been exercised end-to-end in X11. Group reordering remains unavailable. No manual GUI validation was performed.

## Group Action Column Alignment

Category group headers now place `[Add Prompt]` in the same fixed-width first action column as prompt-row `[Move]`. `[Edit]`/`[Edit Group]` and `[Delete]`/`[Delete Group]` continue to share the second and third fixed-width columns, and the category-only Add Prompt column remains hidden in grouped category views. Empty group headers retain all three actions.

Verification on 2026-12-06:

- `bash -n prompt_picker.sh` — passed.
- `python3 -m unittest discover -s tests` — passed (257 tests, 25 skipped).
- `PICKER_GUI_TESTS=1 PYTHONPATH=tests python3 -m unittest test_picker_gui.PickerGuiTests.test_empty_group_inline_actions_open_dialogs` — failed in the X11 harness before the category menu appeared; the failure did not report an assertion from the layout or action callback.
