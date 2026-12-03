# Prompt Groups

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
