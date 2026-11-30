#!/usr/bin/env bash

# File Path Picker & AI Prompt Generator
# Dynamic action selection (Syntax, Logic, Refactor, Rewrite, Sync, None)
# Standalone use: chmod +x prompt_picker.sh && ./prompt_picker.sh

TARGET_FILE="FILEPATH.md"
SCRIPT_PATH="$(readlink -f -- "${BASH_SOURCE[0]}")" || exit 1
SCRIPT_DIR="$(dirname -- "$SCRIPT_PATH")"

# Capture the target window once, before opening the persistent GTK window.
if [[ -z "${PICKER_WORKER:-}" ]]; then
    export PICKER_ACTIVE_WIN
    PICKER_ACTIVE_WIN=$(xdotool getactivewindow 2>/dev/null || true)
    exec python3 "$SCRIPT_DIR/picker_ui.py" "$SCRIPT_PATH"
fi
ACTIVE_WIN="${PICKER_ACTIVE_WIN:-}"

FILE_PATH=""

# Send each menu request to the persistent window. The UI replays earlier
# answers when navigating backward, stopping before any prompt is generated.
rofi() {
    local status value argument source_catalog_json source_catalog_diagnostics
    local -a arguments=("$@") menu_items=()
    mapfile -t menu_items

    if [[ -n "${MENU_BRIDGE_IN:-}" && -n "${MENU_BRIDGE_OUT:-}" ]]; then
        {
            printf '%s\0%s\0' "${PICKER_GENERATION:-}" "${#arguments[@]}"
            for argument in "${arguments[@]}"; do printf '%s\0' "$argument"; done
            printf '%s\0' "${#menu_items[@]}"
            for argument in "${menu_items[@]}"; do printf '%s\0' "$argument"; done
        } >&"$MENU_BRIDGE_IN" || return 1
        IFS= read -r -d '' status <&"$MENU_BRIDGE_OUT" || return 1
        IFS= read -r -d '' value <&"$MENU_BRIDGE_OUT" || return 1
        IFS= read -r -d '' source_catalog_json <&"$MENU_BRIDGE_OUT" || return 1
        IFS= read -r -d '' source_catalog_diagnostics <&"$MENU_BRIDGE_OUT" || return 1
        [[ "$status" == 0 ]] || return 1
        if [[ -n "$source_catalog_json" ]]; then
            printf '%s\n\034PICKER_SOURCE_CATALOG\034\n%s\n\034PICKER_SOURCE_DIAGNOSTICS\034\n%s\n' \
                "$value" "$source_catalog_json" "$source_catalog_diagnostics"
            return 0
        fi
        printf '%s\n' "$value"
        return 0
    fi

    if ((${#menu_items[@]})); then
        printf '%s\n' "${menu_items[@]}" |
            python3 "$SCRIPT_DIR/picker_ui.py" --menu "${arguments[@]}"
    else
        python3 "$SCRIPT_DIR/picker_ui.py" --menu "${arguments[@]}" </dev/null
    fi
}

if [[ -n "${PICKER_SOCKET:-}" ]]; then
    coproc PICKER_MENU_BRIDGE { python3 "$SCRIPT_DIR/picker_ui.py" --menu-stream; }
    menu_bridge_original_in="${PICKER_MENU_BRIDGE[1]}"
    menu_bridge_original_out="${PICKER_MENU_BRIDGE[0]}"
    exec {MENU_BRIDGE_IN}>&"$menu_bridge_original_in"
    exec {MENU_BRIDGE_OUT}<&"$menu_bridge_original_out"
    exec {menu_bridge_original_in}>&-
    exec {menu_bridge_original_out}<&-
    trap 'exec {MENU_BRIDGE_IN}>&-; exec {MENU_BRIDGE_OUT}<&-' EXIT
fi

trim_input() {
    local value="$1"
    value="${value#"${value%%[![:space:]]*}"}"
    value="${value%"${value##*[![:space:]]}"}"
    printf '%s' "$value"
}

# Collect one preferred inventory per directory and deduplicate resolved paths.
declare -a INVENTORIES=()
declare -A SEEN_INVENTORIES=() VISITED_PIDS=()

find_target_in_dir() {
    local dir="$1" candidate resolved

    [[ -n "$dir" && -d "$dir" ]] || return 0
    candidate="$dir/$TARGET_FILE"
    if [[ -f "$candidate" ]]; then
        resolved=$(readlink -f -- "$candidate" 2>/dev/null) || return 0
        if [[ -z "${SEEN_INVENTORIES[$resolved]+x}" ]]; then
            SEEN_INVENTORIES["$resolved"]=1
            INVENTORIES+=("$resolved")
        fi
    fi
}

search_pid_tree_for_targets() {
    local pid="$1" cwd child children_file
    local -a children=() child_batch=()

    [[ "$pid" =~ ^[0-9]+$ && -d "/proc/$pid" ]] || return 0
    [[ -z "${VISITED_PIDS[$pid]+x}" ]] || return 0
    VISITED_PIDS["$pid"]=1

    cwd=$(readlink -f "/proc/$pid/cwd" 2>/dev/null || true)
    find_target_in_dir "$cwd"

    if [[ -r "/proc/$pid/task/$pid/children" ]]; then
        for children_file in /proc/"$pid"/task/*/children; do
            child_batch=()
            { read -r -a child_batch < "$children_file"; } 2>/dev/null || true
            children+=("${child_batch[@]}")
        done
    else
        mapfile -t children < <(pgrep -P "$pid" 2>/dev/null || true)
    fi

    for child in "${children[@]}"; do
        search_pid_tree_for_targets "$child"
    done
}

if [[ -n "${PICKER_CACHED_INVENTORIES64:-}" ]]; then
    while IFS= read -r -d '' inventory; do
        [[ -f "$inventory" ]] || continue
        resolved=$(readlink -f -- "$inventory" 2>/dev/null) || continue
        if [[ -z "${SEEN_INVENTORIES[$resolved]+x}" ]]; then
            SEEN_INVENTORIES["$resolved"]=1
            INVENTORIES+=("$resolved")
        fi
    done < <(printf '%s' "$PICKER_CACHED_INVENTORIES64" | base64 -d 2>/dev/null)
else
    find_target_in_dir "$PWD"
    if [[ -n "$ACTIVE_WIN" ]]; then
        WINDOW_PID=$(xdotool getwindowpid "$ACTIVE_WIN" 2>/dev/null || true)
        search_pid_tree_for_targets "$WINDOW_PID"
    fi
    find_target_in_dir "$SCRIPT_DIR"
fi

if ((${#INVENTORIES[@]} == 1)); then
    FILE_PATH="${INVENTORIES[0]}"
elif ((${#INVENTORIES[@]} > 1)); then
    # The menu returns the original row index, including when filtered.
    INVENTORY_INDEX=$(
        for inventory in "${INVENTORIES[@]}"; do
            printf '%s — %s\n' "$(basename -- "$(dirname -- "$inventory")")" "$inventory"
        done | rofi -dmenu -i -no-custom -format i -p "Select project inventory:" \
            -matching normal -inventory-roots "$(printf '%s\0' "${INVENTORIES[@]}" | base64 -w 0)"
    ) || exit 0
    [[ "$INVENTORY_INDEX" =~ ^[0-9]+$ ]] || exit 0
    ((INVENTORY_INDEX < ${#INVENTORIES[@]})) || exit 0
    FILE_PATH="${INVENTORIES[INVENTORY_INDEX]}"
fi

GIT_PROMPTS_ACTION="1. Git"
GIT_COMMIT_CFD_ACTION="Commit Changes (CFD)"
GIT_COMMIT_ACTION="Commit Changes"
GIT_PUSH_ACTION="Push Commits"
GIT_REMOVE_ACTION="Remove"
GIT_RENAME_ACTION="Rename"
GIT_MOVE_ACTION="Move"
GIT_CREATE_BRANCH_ACTION="Create New Branch"
GIT_SWITCH_BRANCH_ACTION="Switch Branch"
GIT_DELETE_CURRENT_BRANCH_ACTION="Delete Current Branch"
GIT_DELETE_NAMED_BRANCH_ACTION="Delete Branch"
AGENTS_PROMPTS_ACTION="2. AGENTS.md"
AGENTS_ACTION="Update"
FILEPATH_PROMPTS_ACTION="3. FILEPATH.md"
LIST_ACTION="Create/Update"
STATE_PROMPTS_ACTION="4. STATE.md"
CREATE_STATE_ACTION="Create"
AGENT_REPORT_PROMPTS_ACTION="5. AGENT_REPORT.md"
CREATE_AGENT_REPORT_ACTION="Create"
TASK_PLAN_PROMPTS_ACTION="6. TASK_PLAN.md"
CREATE_TASK_PLAN_ACTION="Create"
EXEC_TASK_ACTION="Execute Next Phase"
MARKDOWN_PROMPTS_ACTION="7. Markdown"
FIX_MARKDOWN_ACTION="Fix"
SCIENTIFIC_COPY_EDITOR_ACTION="Scientific Edit"
STATE_ACTION="Update"
CPP_PROMPTS_ACTION="8. C++"
FIX_COMPILER_ACTION="Fix Compiler / Syntax Issues"
REFACTOR_ACTION="Refactor (Clean Code & Modern C++)"
REWRITE_ACTION="Rewrite from Scratch"
CFD_PROMPTS_ACTION="9. CFD"
FIX_LOGIC_ACTION="Fix Logic / CFD Implementation"
FILE_OPERATIONS_PROMPTS_ACTION="10. File Operations"
SYNC_ADAPT_ACTION="Sync"
BACKUP_FILE_ACTION="Backup File"
RESTORE_FILE_ACTION="Restore Files"
DELETE_BRANCH_ACTION="Delete Current Branch"
PROMPTS_ACTION="1. Prompts"
THEORY_GUIDE_INDEX_ACTION="Theory Guide Sections"
PROJECT_PIPELINE_ACTION="ApexFVM: The 5-Stage C++ Performance Pipeline for Project"
CLASS_PIPELINE_ACTION="The 3-Stage C++ Performance Pipeline for Class"
FUNCTION_PIPELINE_ACTION="The 3-Stage C++ Performance Pipeline for Function"
THEORY_GUIDE_PROMPTS_ACTION="11. Theory Guide Sections"
CREATE_THEORY_GUIDE_SECTIONS_ACTION="Create"
UPDATE_THEORY_GUIDE_SECTIONS_ACTION="Update"
TARGET_DESC=""
SELECTED_COUNT=0
CHOSEN_ACTION=""
PIPELINE_SELECTED=0
THEORY_GUIDE_INDEX=""
SELECTED_THEORY_SECTIONS_BLOCK=""
SELECTED_THEORY_SECTION_LINES=""
SELECTED_TARGET_FILE_PATHS=""
SELECTED_SOURCE_FILE_PATHS=""
SELECTED_TARGET_ITEM_IDS=""
SELECTED_REFERENCE_ITEM_IDS=""
declare -a CATALOG_SOURCE_ORDER=() CATALOG_ITEM_ORDER=()
declare -A CATALOG_SOURCE_ID=() CATALOG_SOURCE_LABEL=() CATALOG_SOURCE_LEGACY_THEORY=() CATALOG_ITEM_SOURCE=()
declare -A CATALOG_ITEM_LABEL=() CATALOG_ITEM_ROLES=() CATALOG_ITEM_JSON=()
declare -A MODIFIED_PROMPTS=()
declare -A PROMPT_CATEGORY_CUSTOM_COUNTS=() PROMPT_CATEGORY_BUILTIN_COUNTS=()
declare -a PROMPT_EDIT_RECORD_FIELDS=()
PROMPT_INPUT_LABEL_DEFAULT="Enter your input:"
PROMPT_INPUT_PLACEHOLDER_DEFAULT="{{USER_INPUT}}"
PROMPT_INPUT_PLACEMENT_DEFAULT="bottom"
PROMPT_REFERENCE_PLACEMENT_DEFAULT="bottom"

make_delete_branch_message() {
    cat <<'PROMPT'
Safely discard all uncommitted work in the current branch, switch back to main, and force-delete the feature branch:

1. Discard all unstaged and staged changes, and clean untracked files:
   git reset --hard HEAD
   git clean -fd

2. Switch back to the main branch:
   git checkout main

3. Force-delete the feature branch completely:
   git branch -D "Current Branch Name"

4. Confirm by running `git status` and `git branch -v` to ensure we are cleanly on `main` with no leftover changes.
PROMPT
}

make_agents_prompt() {
    cat <<'PROMPT'
Please review the recent changes in the project architecture (such as CMakeLists.txt, include/, src/, or examples/), analyze the structural updates made to our C++20 CFD library, and update the AGENTS.md file accordingly to keep the documentation fully synchronized.
PROMPT
}

make_list_prompt() {
    cat <<'PROMPT'
Inspect workspace and update `FILEPATH.md` at project root using its embedded schema.
Derive labels strictly by converting the filename's snake_case to Title Case (do not append words like 'placeholder').
Ensure exact file paths on disk without duplicating extensions. Do not touch source files.

PROMPT
}

make_agent_report_prompt() {
    cat <<'PROMPT'
Role: Senior C++ CFD Software Architect
Context: Read STATE.md and the relevant codebase headers/sources.

I have a challenge / proposal:
"[Text of the question, idea or challenge]"

STRICT CONSTRAINTS:
1. Do NOT modify or write any C++ source code files yet.
2. OVERWRITE `AGENT_REPORT.md`: Completely wipe and replace any existing content in `AGENT_REPORT.md`. Do not read, keep, or append to past reports; write this report completely from scratch.
3. Follow this EXACT markdown structure in `AGENT_REPORT.md`:
   - # Architectural Report: [Short Title]
   - ## 1. Problem Statement / User Query (State my query clearly so future agents understand the exact goal)
   - ## 2. Codebase Impact Analysis (Exact file paths, affected classes/methods)
   - ## 3. Proposed Architectural Solution (Concrete C++20 specs, exact method signatures, logic flow, error handling)
   - ## 4. Risks & Backward Compatibility (Regression prevention)
   - ## 5. Verification Criteria (Exact build command, driver execution, expected output)
PROMPT
}

make_task_plan_prompt() {
    cat <<'PROMPT'
Role: Senior C++ CFD Technical Lead & Project Planner
Context: Read `AGENT_REPORT.md` (which contains the problem statement and technical architecture written by a peer architect) and `STATE.md`.

YOUR MISSION:
Translate the architectural solution in `AGENT_REPORT.md` into an actionable, granular, atomic, and self-contained execution checklist inside `TASK_PLAN.md`.

STRICT CONSTRAINTS:
1. Do NOT modify or write any C++ source code files.
2. OVERWRITE `TASK_PLAN.md`: Completely wipe and replace any existing content in `TASK_PLAN.md`.
3. NEVER place checkboxes (`- [ ]`) on Phase headings; checkboxes are ONLY allowed on concrete, actionable Steps.
4. SELF-CONTAINED ATOMIC STEPS: An executing agent must be able to complete any Step without reading previous or subsequent steps. Each Step must explicitly list:
   - Target Files (exact paths)
   - Detailed Specification (exact method signatures, C++20 standard constraints, arguments, return types, logic flow)
   - Verification Command (e.g., compilation command or driver run)
5. Append an empty `## Execution Log` section at the end of the file for the executing agent to record its progress.

OUTPUT STRUCTURE FOR `TASK_PLAN.md`:
# Target: [Title from AGENT_REPORT.md]

## Phase 1: [Phase Name]
- [ ] **Step 1.1: [Atomic Step Title]**
  - **Target Files:** `path/to/file.hpp`, `path/to/file.cpp`
  - **Specification:** [Exact signatures, logic, and error handling as defined in AGENT_REPORT.md]
  - **Verification:** `make target` or g++ compile command

- [ ] **Step 1.2: [Next Atomic Step Title]**
  - **Target Files:** ...
  - **Specification:** ...
  - **Verification:** ...

## Phase 2: [Phase Name]
...

## Execution Log
PROMPT
}

make_create_state_prompt() {
    cat <<'PROMPT'
The project state file at the path STATE.md should comprehensively describe the current status of the project. It must enable an AI assistant to easily understand and provide insights regarding any changes or issues I might raise, minimizing the need to reference multiple files. The assistant should be well-informed about the governing rules of the project and my approach, allowing it to accurately anticipate potential problems.

Base the content on what is actually in the repository — the source tree, build files, tests, examples, existing docs, and the git history — not on assumptions. Choose the section structure yourself, based on what kind of project this is; state the layout you chose briefly at the top of the file so later updates know where things belong. Where something is unclear or you cannot verify it from the repository, record it as an open question rather than filling the gap with a guess.

This file will be updated incrementally after future changes, so keep the structure stable and section-based, keep points short enough that a single item can be edited or removed, and include a dated change log at the end. Record decisions that still hold, not the discussion that led to them; refer to a file by path instead of copying its contents.

Please rewrite the file to meet these requirements.
PROMPT
}

make_theory_guide_sections_prompt() {
    cat <<'PROMPT'
Task: Parse `Theory_Guide.md` and generate a clean section index in `Theory_Guide_Sections.md`.

Context & Objective:
I am writing a CFD theory guide in `Theory_Guide.md`.
To feed section titles directly into an interactive CLI selection menu and prompt templates, I need a minimal, clean Markdown table in `Theory_Guide_Sections.md`.

Instructions for the assistant:
1. Scan `Theory_Guide.md` located in the project root.
2. Extract all heading sections (H1, H2, H3, etc.).
3. Write a clean Markdown table in `Theory_Guide_Sections.md` with only these columns:
   - `Section Title`: The exact heading text, hyperlinked as a Markdown anchor: `[Heading Text](Theory_Guide.md#anchor-slug)`.
   - `Level`: The heading level (e.g. H2, H3).
   - `Last Updated`: Today's date (YYYY-MM-DD).
4. Do NOT add unnecessary columns (like IDs, Status, or Scope). Keep the table simple, lightweight, and easy to parse line-by-line.

Output the content directly to `Theory_Guide_Sections.md`.
PROMPT
}

make_update_theory_guide_sections_prompt() {
    cat <<'PROMPT'
Task: Incrementally synchronize `Theory_Guide_Sections.md` with recent changes in `Theory_Guide.md` using Git diff.

Context:
`Theory_Guide.md` contains the CFD theory guide.
`Theory_Guide_Sections.md` is a simple 3-column table: Section Title, Level, Last Updated.
Do NOT re-parse or rewrite the entire `Theory_Guide.md`. Only inspect changes.

Instructions for the assistant:
0. Safety & Backup Step:
   - Before modifying anything, create a backup copy of `Theory_Guide_Sections.md` as `Theory_Guide_Sections.md.bak` in the same directory.

1. Inspect `git diff HEAD -- Theory_Guide.md` (or unstaged/staged diff):
   - Identify added, renamed, or deleted headings (`#`, `##`, `###`, etc.).
   - Identify which existing sections had internal content changes.

2. Apply targeted updates to `Theory_Guide_Sections.md`:
   - If a new heading was added: Insert a new row with its `Section Title` (anchor link), `Level`, and `Last Updated` set to today's date (YYYY-MM-DD).
   - If an existing heading was renamed: Update the `Section Title` and anchor link for that row, and set `Last Updated` to today's date.
   - If a section was deleted: Remove its row from the table.
   - If only the content inside an existing section changed: Keep the row as-is, but update its `Last Updated` column to today's date.
   - If a section was not touched: Leave its row and previous timestamp completely unchanged.

3. Save the updated table back to `Theory_Guide_Sections.md`. Ensure Markdown table alignment remains clean.
PROMPT
}

make_exec_task_prompt() {
    cat <<'PROMPT'
Role: Senior Modern C++ (C++20) Systems & CFD Engineer
Context: Read `TASK_PLAN.md` and consult `STATE.md` if necessary for broader architectural conventions.

YOUR MISSION:
Execute EXACTLY ONE atomic step from `TASK_PLAN.md`, verify it, update the checklist and log, and then stop immediately.

STRICT OPERATIONAL CONSTRAINTS:
1. EXECUTE ONLY THE FIRST UNCHECKED STEP:
   - Scan `TASK_PLAN.md` from top to bottom and find the VERY FIRST `- [ ]` item.
   - Do NOT touch, preview, or implement anything related to subsequent steps.
2. IMPLEMENT PRECISELY:
   - Edit/create ONLY the files listed in that step's `Target Files`.
   - Adhere strictly to the C++20 standard, project styling, and the step's `Specification`.
   - Use clean, modular, production-ready code with English comments.
3. VERIFY VIA COMPILATION:
   - Run the exact command listed in the step's `Verification` section (e.g., build via `make` or the specified compiler flag).
   - If the build fails, fix the code within the scope of this step until compilation succeeds.
4. UPDATE `TASK_PLAN.md`:
   - Change the completed step's status from `- [ ]` to `- [x]`.
   - Under `## Execution Log`, append a concise log entry formatted as:
     ### [Step ID & Title] - Completed
     - **Files Modified:** List modified files.
     - **Changes:** Brief summary of implemented methods/classes.
     - **Verification Status:** Pass (include build/test output snippet).
5. STOP IMMEDIATELY:
   - Do NOT proceed to the next step under any circumstances.
   - Output a brief summary in the chat informing Amir that this specific step is done and ready for review.
PROMPT
}

make_state_update_prompt() {
    cat <<'PROMPT'
Update the project state file at STATE.md to match the current repository. Do not rewrite the file from scratch.

Scope: use the last entry in the change log as the anchor. Run git status, git diff, and git log since that date to find what was added, modified, or removed. Read the affected source files as needed. Change only what is now inaccurate, and add only what is new.

Preserve the structure: keep the section layout that is already in the file, and keep the existing wording of anything that is still true. Do not reorganize, retitle, or renumber sections. If a change does not fit any existing section, add the smallest new item or subsection you need rather than restructuring the file — and note the addition in your report.

Before editing: check that what is already written still holds, and specifically that paths, build options, class and function names, and option defaults match the code as it is now. Remove or correct entries that are no longer true rather than leaving them as history; history belongs only in the change log.

Then: update the status/next-steps sections to reflect what is now done versus what remains, and append one dated change log entry that summarizes this batch. If anything you encountered cannot be verified from the repository, add it under the open questions section instead of guessing.

Do not change any code, build files, or other documents. Do not record chat discussion — only decisions that still hold.

Report: list the sections you changed, the change log entry you added, and anything you placed under open questions.
PROMPT
}

make_backup_file_prompt() {
    local file_paths="$1"
    local target_path
    local prompt=""

    while IFS= read -r target_path; do
        [[ -n "$target_path" ]] || continue

        [[ -n "$prompt" ]] && prompt+=$'\n\n'
        prompt+="Target file:
$target_path

Create a backup of the target file in the same directory, using the original filename with \`.bak\` appended.

The backup must be an exact, byte-for-byte copy of the target file. Do not edit, reformat, convert, or otherwise alter its contents. If a backup with that name already exists, overwrite it with the new backup.

Do not modify the target file or any other file. Afterward, confirm the backup’s path and that it was created successfully."
    done <<< "$file_paths"

    printf '%s' "$prompt"
}

make_restore_file_prompt() {
    local file_paths="$1"
    local target_path
    local prompt=""

    while IFS= read -r target_path; do
        [[ -n "$target_path" ]] || continue

        [[ -n "$prompt" ]] && prompt+=$'\n\n'
        prompt+="Target file:
$target_path

Restore the target file from its existing backup by replacing the target file with the backup’s contents.

Use the backup file in the same directory, named by appending \`.bak\` to the target file’s original name. Replace the target file with an exact copy of the backup. Do not modify, reformat, or otherwise alter the contents.

Do not delete or modify the backup file. After restoring, confirm the target file’s path and that it was replaced successfully."
    done <<< "$file_paths"

    printf '%s' "$prompt"
}

make_fix_markdown_prompt() {
    local target_file="$1"
    local template

    template=$(cat <<'PROMPT'
Apply the formatting rules in RULES_FILE to the selected targets. Change only formatting, not content.

TARGET_FILE(s): [put selected complete file path(s) here, if any]
RULES_FILE: Markdown_Rules.md

Procedure:
1. Read RULES_FILE completely. Follow every rule in it, including the detection steps and the final checklist.
2. Read each selected complete file target fully, if any. For selected Theory Guide sections, inspect only the selected section range(s) listed below. Find every place within those targets that breaks a rule in RULES_FILE.
3. Fix each place with the edit tool. Group nearby changes into one edit.
4. Do not change any words, numbers, LaTeX content, or meaning. Do not change prose except where a rule requires it.
5. Go through the checklist in RULES_FILE and confirm each item against the selected targets. Fix any item that still fails.
6. Edit selected targets directly. Do not print the file or the changes in the chat.
7. Reply in one short line: the number of fixes made, and any item in RULES_FILE that could not be applied, with its location and reason.
PROMPT
)

    if [[ -n "$target_file" ]]; then
        printf '%sTARGET_FILE(s): listed in the selected target files below%s' \
            "${template%%TARGET_FILE(s): \[put selected complete file path(s) here, if any\]*}" \
            "${template#*TARGET_FILE(s): \[put selected complete file path(s) here, if any\]}"
    else
        printf '%s' "${template/TARGET_FILE(s): \[put selected complete file path(s) here, if any\]/}"
    fi
}

make_scientific_copy_editor_prompt() {
    local target_file="$1"
    local template

    template=$(cat <<'PROMPT'
Copy-edit the selected targets for technical and scientific writing. Change only the wording and punctuation of prose, and make the selected targets consistent. Follow RULES_FILE at all times.

TARGET_FILE(s): [put selected complete file path(s) here, if any]
RULES_FILE: Markdown_Rules.md

Priority:
- If a prose fix conflicts with any rule in RULES_FILE, follow RULES_FILE and skip the fix.
- Keep every formatting rule in RULES_FILE, including `$$` placement, `\mkern3mu`, the `` $`...`$ `` inline form, `\qquad (n)` numbering, and "Eq. (n)" references.
- Never change the meaning of a sentence to make it read better.

Procedure:
1. Before editing, make an exact `.bak` copy beside each selected complete target file. If section ranges are selected, also make one exact backup of their source file, `Theory_Guide.md`, as `Theory_Guide.md.bak`.
2. Read RULES_FILE completely. Read each selected complete file target fully, if any; for selected Theory Guide sections, inspect only the selected section range(s) listed below. List every symbol, term, and abbreviation within the inspected targets, and note where each is defined.
3. Make the prose fixes below with the edit tool. Group nearby changes into one edit.
4. Edit selected targets directly. Do not print the file or the changes in the chat.
5. Reply with a short summary: the number of edits made, then one line for each flagged item, giving its location and reason.

Prose fixes (text outside math):
1. Fix spelling, grammar, punctuation, and spacing around punctuation.
2. Use a colon (:) only before a list, a formula, or a statement that explains what precedes it. Never use it after a verb or where the sentence continues directly. Replace other colons with a period or comma as needed.
3. Replace informal or vague words (for example "a lot", "stuff", "etc.", "very", "clearly") with precise wording that has the same meaning. Do not add content.
4. Verb tense: present tense for established facts and definitions, past tense for steps performed in a derivation or study. Keep the original meaning.
5. Sentence structure: fix run-on sentences and unclear subjects. Split a sentence only when this makes it clearer. Do not add connectives unless the logic already requires them.
6. Terminology: use one term per concept across the whole file. If two terms refer to the same concept, use the one that appears more often and change the others.
7. Consistency: use the same symbol for the same quantity, the same unit spacing, the same forms for "Eq. (n)", "Figure n", and "Table n", and one spelling variant throughout (use the one that appears more often).
8. Vague or overstated claims (for example "very large", "always", "it is clear that"): soften them to the level that the surrounding derivation supports, or flag them. Do not add new claims, numbers, or citations.

Check and flag only (do not change):
- A symbol used before its definition, or never defined. Do not invent a definition.
- An "Eq. (n)" reference whose number does not match the intended equation, or that points to a missing equation.
- Two statements that contradict each other, or a sign, unit, or variable whose meaning changes within the file.
- A claim with no support in the file.

Do not change:
- Any number, unit value, equation, LaTeX command, variable name, citation, or equation/figure/table number.
- Heading levels, list structure, or section order.
- Any text inside math delimiters.
- Any sentence that already follows the rules and reads correctly.
PROMPT
)

    if [[ -n "$target_file" ]]; then
        printf '%sTARGET_FILE(s): listed in the selected target files below%s' \
            "${template%%TARGET_FILE(s): \[put selected complete file path(s) here, if any\]*}" \
            "${template#*TARGET_FILE(s): \[put selected complete file path(s) here, if any\]}"
    else
        printf '%s' "${template/TARGET_FILE(s): \[put selected complete file path(s) here, if any\]/}"
    fi
}

make_fix_compiler_prompt() {
    printf '%s' 'Please review and fix all C++ compiler errors, syntax issues, and clangd warnings for the selected targets.'
}

make_fix_logic_prompt() {
    printf '%s' 'Please inspect the implementation, mathematical logic, and CFD/numerical algorithm (loops, signs, and boundary conditions) to fix bugs in the selected targets.'
}

make_refactor_prompt() {
    printf '%s' 'Please refactor the selected targets without altering their external behavior, applying modern C++ best practices and improving readability.'
}

make_rewrite_prompt() {
    printf '%s' 'Please rewrite and redesign the selected targets from scratch with a clean, modern, and high-performance C++ design.'
}

make_commit_changes_prompt() {
    cat <<'PROMPT'
Please inspect the current git status and git diff of my C++ CFD project. Based on the latest modifications, perform the following steps precisely:

1. Analyze Changes: Review what files have changed and understand the technical intent.
2. Formulate Conventional Commit: Choose a standard type (feat, fix, refactor, docs, test, chore) with an appropriate scope (e.g., core, mesh, solver, cfd-toolkit).
3. Draft Commit Message:
   - Summary: Write a concise, standardized, and meaningful title (imperative mood, under 50 chars).
   - Description: Write a professional, bullet-pointed body explaining *what* was changed and *why* from a mechanical engineering / software design perspective (avoiding trivial or overly granular details).
4. Stage & Commit: Stage all modified files and execute the local git commit using this exact message.
*Strict Constraint:* Do NOT push to the remote repository (`git push`). Only perform the local commit and output the final commit summary and description for my review.
PROMPT
}

make_commit_prompt() {
    cat <<'PROMPT'
Please inspect the current `git status` and `git diff` of this repository. Based on the latest uncommitted modifications, perform the following steps precisely:

1. Analyze Changes: Examine the modified/untracked files to understand the core technical or structural intent across the project.
2. Determine Conventional Type & Scope:
   - Select an appropriate conventional type: `feat`, `fix`, `refactor`, `docs`, `test`, `perf`, `build`, or `chore`.
   - Infer a clear, relevant scope based on the affected module, directory, or feature (e.g., `core`, `cli`, `notes`, `api`, `config`, or omit scope if changes are repo-wide).
3. Draft Standard Commit Message:
   - Summary: Provide an imperative, lowercase/standardized headline under 50 characters (e.g., `feat(module): add boundary condition parser`).
   - Description: Provide a structured, bullet-pointed body explaining:
     * WHAT was changed (the functional/architectural shift).
     * WHY it was changed (context, rationale, problem solved), avoiding trivial syntax-level noise.
4. Stage & Commit Locally:
   - Stage the relevant modified/added files (`git add`).
   - Execute the local commit using the drafted summary and multi-line body.

*Strict Constraint:* Do NOT run `git push` under any circumstances. Keep the operation strictly local and print the exact commit summary and full body in your response for my review.
PROMPT
}

make_push_commits_prompt() {
    cat <<'PROMPT'
Please check the current git status and inspect any local commits that have not yet been pushed to the remote repository (origin). Follow these steps carefully:

1. Identify Unpushed Commits: Run a check (such as reviewing git status or checking log differences against the remote tracking branch) to list any local commits waiting to be pushed.
2. Push to Remote: Safely push these local commits to the corresponding remote branch on GitHub.
3. Verify Synchronization: Confirm that the push was successful and that the local working tree and remote repository are fully synchronized.
*Strict Constraint:* Only push the current active branch. Do not perform any destructive resets or force pushes unless explicitly requested, and report the final status clearly.
PROMPT
}

make_create_branch_prompt() {
    local branch_name="$1"

    printf 'Please create a new local Git branch named "%s" originating from the current branch\x27s latest commit (HEAD), following these exact constraints:\n\n1. Verification Check: Check if a branch named "%s" already exists locally. If it exists, abort and notify me.\n2. Branch Creation: Run `git branch %s` (without using checkout, switch, or `--`).\n3. Stay on Current Branch: Do NOT switch/checkout to the newly created branch. Keep the currently checked-out branch active.\n4. Local Only: Do NOT push the new branch to the remote repository (`origin`).\n5. Confirm Output: Run `git branch --list` and `git status` to verify that "%s" exists and that the active branch remains unchanged.\n' \
        "$branch_name" "$branch_name" "$branch_name" "$branch_name"
}

show_create_branch_prompt() {
    local branch_name

    branch_name=$(rofi -dmenu -i -p "New branch name:" -matching fuzzy </dev/null) || exit 0
    branch_name=$(trim_input "$branch_name")
    [[ -n "$branch_name" ]] || exit 0

    copy_and_paste_prompt "$(make_create_branch_prompt "$branch_name")"
}

make_switch_branch_prompt() {
    local branch_name="$1"

    printf 'Please switch to the branch named "%s", strictly adhering to the following rules:\n\n1. Working Tree Pre-check: Run `git status` to verify that there are no uncommitted or untracked changes that could conflict with the branch switch. If there are pending changes, stop and ask me before proceeding.\n2. Branch Switch: Switch to the branch using the modern Git command `git switch %s` (or alternatively `git checkout %s`).\n3. Verification: Run `git status` and `git branch --show-current` to confirm that the active working branch is now indeed "%s".\n4. Safety Constraint: Do NOT pull from or push to any remote repository; keep the operation strictly local.\n' \
        "$branch_name" "$branch_name" "$branch_name" "$branch_name"
}

show_switch_branch_prompt() {
    local branch_name

    branch_name=$(rofi -dmenu -i -p "Branch name to switch to:" -matching fuzzy </dev/null) || exit 0
    branch_name=$(trim_input "$branch_name")
    [[ -n "$branch_name" ]] || exit 0

    copy_and_paste_prompt "$(make_switch_branch_prompt "$branch_name")"
}

make_delete_named_branch_prompt() {
    local branch_name="$1"

    printf 'Please completely delete the branch named "%s" both locally and from the remote repository (GitHub), strictly following these steps:\n\n1. Safety Pre-check: Ensure that the currently active checked-out branch is NOT "%s". If I am currently on that branch, switch to the default branch (e.g., `main` or `feat/1d-core`) first.\n2. Local Deletion: Force delete the local branch by running `git branch -D %s` to ensure unmerged changes don\x27t block the cleanup.\n3. Remote Deletion: Delete the branch from the remote repository by running `git push origin --delete %s`.\n4. Prune Tracking References: Run `git remote prune origin` (or `git fetch --prune`) to clean up any stale remote-tracking branches.\n5. Verification: Run `git branch -a` to verify that "%s" is completely gone from both local and remote lists.\n' \
        "$branch_name" "$branch_name" "$branch_name" "$branch_name" "$branch_name"
}

show_delete_named_branch_prompt() {
    local branch_name

    branch_name=$(rofi -dmenu -i -p "Branch name to delete:" -matching fuzzy </dev/null) || exit 0
    branch_name=$(trim_input "$branch_name")
    [[ -n "$branch_name" ]] || exit 0

    copy_and_paste_prompt "$(make_delete_named_branch_prompt "$branch_name")"
}

run_git_prompt_operation() {
    case "$1" in
        git.commit_changes_cfd) copy_and_paste_prompt "$(make_commit_changes_prompt)" ;;
        git.commit_changes) copy_and_paste_prompt "$(make_commit_prompt)" ;;
        git.push_commits) copy_and_paste_prompt "$(make_push_commits_prompt)" ;;
        git.remove) show_remove_prompt ;;
        git.rename) show_rename_prompt ;;
        git.move) show_move_prompt ;;
        git.create_branch) show_create_branch_prompt ;;
        git.switch_branch) show_switch_branch_prompt ;;
        git.delete_current_branch) show_delete_branch_message ;;
        git.delete_named_branch) show_delete_named_branch_prompt ;;
        *) return 1 ;;
    esac
}

show_git_prompts_menu() {
    local chosen_action

    chosen_action=$(show_prompt_submenu "$GIT_PROMPTS_ACTION:" \
        "$GIT_COMMIT_CFD_ACTION" "$GIT_COMMIT_ACTION" "$GIT_PUSH_ACTION" \
        "$GIT_REMOVE_ACTION" "$GIT_RENAME_ACTION" "$GIT_MOVE_ACTION" \
        "$GIT_CREATE_BRANCH_ACTION" "$GIT_SWITCH_BRANCH_ACTION" \
        "$GIT_DELETE_CURRENT_BRANCH_ACTION" "$GIT_DELETE_NAMED_BRANCH_ACTION") || return 0
    handle_prompt_submenu_selection "$chosen_action"
    case "$?" in 2) return 2 ;; 3) return 0 ;; esac

    case "$chosen_action" in
        "$GIT_COMMIT_CFD_ACTION") run_git_prompt_operation git.commit_changes_cfd; return 2 ;;
        "$GIT_COMMIT_ACTION") run_git_prompt_operation git.commit_changes; return 2 ;;
        "$GIT_PUSH_ACTION") run_git_prompt_operation git.push_commits; return 2 ;;
        "$GIT_REMOVE_ACTION") run_git_prompt_operation git.remove; return 2 ;;
        "$GIT_RENAME_ACTION") run_git_prompt_operation git.rename; return 2 ;;
        "$GIT_MOVE_ACTION") run_git_prompt_operation git.move; return 2 ;;
        "$GIT_CREATE_BRANCH_ACTION") run_git_prompt_operation git.create_branch; return 2 ;;
        "$GIT_SWITCH_BRANCH_ACTION") run_git_prompt_operation git.switch_branch; return 2 ;;
        "$GIT_DELETE_CURRENT_BRANCH_ACTION") run_git_prompt_operation git.delete_current_branch; return 2 ;;
        "$GIT_DELETE_NAMED_BRANCH_ACTION") run_git_prompt_operation git.delete_named_branch; return 2 ;;
    esac
    return 0
}

report_prompt_error() {
    local message="$1"
    printf 'Prompt Picker error: %s\n' "$message" >&2
    if [[ "${PICKER_TEST_MODE:-0}" != 1 ]] && command -v notify-send >/dev/null 2>&1; then
        notify-send --wait "Prompt Picker error" "$message" -i dialog-error 2>/dev/null || true
    fi
}

catalog_load_items() {
    local rows row source_token source_label64 item_token item_label64 roles record64 legacy_theory
    CATALOG_SOURCE_ORDER=()
    CATALOG_ITEM_ORDER=()
    CATALOG_SOURCE_ID=()
    CATALOG_SOURCE_LABEL=()
    CATALOG_SOURCE_LEGACY_THEORY=()
    CATALOG_ITEM_SOURCE=()
    CATALOG_ITEM_LABEL=()
    CATALOG_ITEM_ROLES=()
    CATALOG_ITEM_JSON=()
    [[ -n "${SOURCE_CATALOG_JSON:-}" ]] || return 0

    rows=$(printf '%s' "$SOURCE_CATALOG_JSON" | python3 -c '
import base64, json, os, sys

root_namespace = os.path.realpath(sys.argv[1])

def token(value):
    return base64.urlsafe_b64encode((root_namespace + "\0" + value).encode("utf-8")).decode("ascii").rstrip("=")

def encoded(value):
    return base64.b64encode(value.encode("utf-8")).decode("ascii")

try:
    catalog = json.load(sys.stdin)
except (ValueError, TypeError):
    raise SystemExit(0)
for source in catalog.get("sources", []):
    source_id = source.get("id", "")
    source_label = source.get("display_label", "")
    if source_id == "builtin.filepath":
        source_label = "FILEPATH.md files"
    parser_options = source.get("parser_options", {})
    legacy_theory = (
        source_id == "builtin.theory-guide-sections"
        or (source.get("origin_path") == "Theory_Guide_Sections.md"
            and source.get("parser_type") == "markdown_section_table"
            and parser_options.get("contentPath") == "Theory_Guide.md"
            and set(source.get("allowed_roles", [])) == {"target", "reference"})
    )
    source_token = token(source_id)
    for item in source.get("items", []):
        item_id = item.get("id", "")
        if not item_id:
            continue
        record = {"source_id": source_id, "source_label": source_label, "item": item}
        fields = (
            source_token,
            encoded(source_id),
            encoded(source_label),
            token(item_id),
            encoded(item.get("display_label", "")),
            ",".join(item.get("allowed_roles", [])),
            encoded(json.dumps(record, ensure_ascii=False, separators=(",", ":"))),
            "1" if legacy_theory else "0",
        )
        print("\t".join(fields))
' "$(dirname -- "$FILE_PATH")") || return 1

    while IFS=$'\t' read -r source_token source_id64 source_label64 item_token item_label64 roles record64 legacy_theory; do
        [[ -n "$item_token" ]] || continue
        if [[ -z "${CATALOG_SOURCE_ID[$source_token]+x}" ]]; then
            CATALOG_SOURCE_ORDER+=("$source_token")
            CATALOG_SOURCE_ID["$source_token"]=$(printf '%s' "$source_id64" | base64 -d 2>/dev/null) || continue
            CATALOG_SOURCE_LABEL["$source_token"]=$(printf '%s' "$source_label64" | base64 -d 2>/dev/null) || continue
            CATALOG_SOURCE_LEGACY_THEORY["$source_token"]="$legacy_theory"
        fi
        CATALOG_ITEM_ORDER+=("$item_token")
        CATALOG_ITEM_SOURCE["$item_token"]="$source_token"
        CATALOG_ITEM_LABEL["$item_token"]=$(printf '%s' "$item_label64" | base64 -d 2>/dev/null) || continue
        CATALOG_ITEM_ROLES["$item_token"]="$roles"
        CATALOG_ITEM_JSON["$item_token"]=$(printf '%s' "$record64" | base64 -d 2>/dev/null) || continue
    done <<< "$rows"
}

picker_choice_ids_argument() {
    local token first=1 json='['
    for token in "$@"; do
        ((first)) || json+=','
        json+='"'"$token"'"'
        first=0
    done
    json+=']'
    printf '%s' "$json" | base64 -w 0
}

catalog_source_matches_setting() {
    local source_token="$1" configured="$2" source_id="${CATALOG_SOURCE_ID[$1]}"
    case "$configured" in
        Both|Available) return 0 ;;
        FILEPATH.md) [[ "$source_id" == "builtin.filepath" ]] ;;
        Theory_Guide_Sections.md)
            [[ "$source_id" == "builtin.theory-guide-sections" ||
               "${CATALOG_SOURCE_LEGACY_THEORY[$source_token]:-0}" == 1 ]]
            ;;
        *) return 1 ;;
    esac
}

catalog_item_matches_role() {
    local item_token="$1" role="$2" exclude_readmes="${3:-0}" source_id path
    [[ ",${CATALOG_ITEM_ROLES[$item_token]:-}," == *",$role,"* ]] || return 1
    if ((exclude_readmes)); then
        source_id="${CATALOG_ITEM_SOURCE[$item_token]}"
        path=$(python3 -c 'import json,sys; print(json.loads(sys.stdin.read()).get("item", {}).get("locator", {}).get("path", ""))' \
            <<< "${CATALOG_ITEM_JSON[$item_token]}")
        case "${path##*/}" in README|README.md) return 1 ;; esac
    fi
    return 0
}

catalog_source_has_items() {
    local source_token="$1" role="$2" configured="$3" exclude_readmes="${4:-0}" item_token
    catalog_source_matches_setting "$source_token" "$configured" || return 1
    for item_token in "${CATALOG_ITEM_ORDER[@]}"; do
        [[ "${CATALOG_ITEM_SOURCE[$item_token]}" == "$source_token" ]] || continue
        catalog_item_matches_role "$item_token" "$role" "$exclude_readmes" && return 0
    done
    return 1
}

catalog_choice_rows() {
    local role="$1" configured="$2" exclude_readmes="${3:-0}" source_token item_token
    CATALOG_CHOICE_SOURCE_TOKENS=()
    CATALOG_CHOICE_SOURCE_LABELS=()
    for source_token in "${CATALOG_SOURCE_ORDER[@]}"; do
        if catalog_source_has_items "$source_token" "$role" "$configured" "$exclude_readmes"; then
            CATALOG_CHOICE_SOURCE_TOKENS+=("$source_token")
            CATALOG_CHOICE_SOURCE_LABELS+=("${CATALOG_SOURCE_LABEL[$source_token]}")
        fi
    done
}

catalog_item_rows() {
    local source_token="$1" role="$2" exclude_readmes="${3:-0}" item_token
    CATALOG_CHOICE_ITEM_TOKENS=()
    CATALOG_CHOICE_ITEM_LABELS=()
    for item_token in "${CATALOG_ITEM_ORDER[@]}"; do
        [[ "${CATALOG_ITEM_SOURCE[$item_token]}" == "$source_token" ]] || continue
        catalog_item_matches_role "$item_token" "$role" "$exclude_readmes" || continue
        CATALOG_CHOICE_ITEM_TOKENS+=("$item_token")
        CATALOG_CHOICE_ITEM_LABELS+=("${CATALOG_ITEM_LABEL[$item_token]}")
    done
}

catalog_selection_json() {
    local ids="$1" token first=1 json='['
    while IFS= read -r token; do
        [[ -n "$token" && -n "${CATALOG_ITEM_JSON[$token]+x}" ]] || continue
        ((first)) || json+=','
        json+="${CATALOG_ITEM_JSON[$token]%\}}"
        json+=',"_selection_token":"'"$token"'"}'
        first=0
    done <<< "$ids"
    json+=']'
    printf '%s' "$json"
}

catalog_selection_ids_of_kind() {
    local ids="$1" kind="$2" records_json
    records_json=$(catalog_selection_json "$ids")
    printf '%s' "$records_json" | python3 -c '
import json, sys
kind = sys.argv[1]
for record in json.load(sys.stdin):
    item = record.get("item", {})
    if item.get("prompt_reference", {}).get("kind") == kind:
        print(record.get("_selection_token", ""))
' "$kind"
}

make_catalog_entity_block() {
    local heading="$1" role="$2" ids="$3" records_json
    records_json=$(catalog_selection_json "$ids")
    printf '%s' "$records_json" | python3 -c '
import json, sys

def code(value):
    value = str(value).replace("\\", "\\\\").replace("`", "\\`").replace("\n", "\\n")
    return "`" + value + "`"

try:
    records = json.load(sys.stdin)
except (ValueError, TypeError):
    records = []
heading, role = sys.argv[1], sys.argv[2]
print(heading)
has_sections = False
for record in records:
    source = record.get("source_label", "")
    item = record.get("item", {})
    locator = item.get("prompt_reference", {})
    kind = locator.get("kind")
    print(f"\n- Source: {code(source)}")
    if kind == "file":
        path = locator.get("path", "")
        print(f"  File: {code(path)}")
    elif kind == "section":
        has_sections = True
        content = locator.get("content_path", "")
        index = locator.get("index_path", "")
        anchor = locator.get("anchor", "")
        section_heading = locator.get("heading", "")
        level = locator.get("level", "")
        print(f"  Heading: {code(section_heading)}")
        print(f"  Level: {code(level)}")
        print(f"  Content file: {code(content)}")
        print(f"  Anchor: {code(anchor)}")
        print(f"  Index file: {code(index)}")
        line = item.get("line")
        if line is not None:
            print(f"  Index row: {code(line)}")
        print(f"  Index link: {code(content + chr(35) + anchor)}")
if has_sections and role == "target":
    print("\nSection instructions:\n- Treat each section index as an index only. Use the exact heading, level, content file, anchor, and index row above to locate the selected range.\n- Inspect only the selected heading and its contents, ending immediately before the next heading of the same or higher level.\n- Apply the selected prompt only within the selected section ranges; do not modify unselected sections or unrelated files.\n- If selected ranges overlap, preserve the explicit selection boundaries and apply any overlapping change only once.")
elif has_sections and role == "reference":
    print("\nThese selected section ranges are read-only reference context. Inspect only the identified ranges and do not modify them.")
' "$heading" "$role"
}

catalog_selection_file_paths() {
    local ids="$1" records_json
    records_json=$(catalog_selection_json "$ids")
    printf '%s' "$records_json" | python3 -c '
import json, sys
for record in json.load(sys.stdin):
    item = record.get("item", {})
    if item.get("prompt_reference", {}).get("kind") == "file":
        print(item["prompt_reference"].get("path", ""))
'
}

catalog_selection_has_sections() {
    local ids="$1" records_json
    records_json=$(catalog_selection_json "$ids")
    printf '%s' "$records_json" | python3 -c '
import json, sys
raise SystemExit(0 if any(record.get("item", {}).get("prompt_reference", {}).get("kind") == "section"
                          for record in json.load(sys.stdin)) else 1)
'
}

catalog_select_entities() {
    local role="$1" selection_label="$2" configured="${3:-Both}"
    local force_chooser="${4:-0}" exclude_readmes="${5:-0}"
    local chooser_title="${6:-Select $role type:}" choice token source_token selected_ids=""
    local source_id item_prompt raw_selection choice_ids chooser=0
    local -a choice_labels=() choice_tokens=() item_tokens=() item_labels=() menu_labels=() menu_ids=()

    CATALOG_SELECTED_ITEMS=""
    catalog_choice_rows "$role" "$configured" "$exclude_readmes"
    choice_tokens=("${CATALOG_CHOICE_SOURCE_TOKENS[@]}")
    choice_labels=("${CATALOG_CHOICE_SOURCE_LABELS[@]}")
    if ((${#choice_tokens[@]} == 0)); then
        report_prompt_error "No available source contains selectable $role items in the selected project."
        return 1
    fi
    ((${#choice_tokens[@]} > 1)) && chooser=1
    ((force_chooser)) && chooser=1

    while true; do
        if ((chooser)); then
            menu_labels=("${choice_labels[@]}")
            menu_ids=("${choice_tokens[@]}")
            if [[ -n "$selected_ids" ]]; then
                menu_labels+=(Done)
                menu_ids+=("!done")
            fi
            choice_ids=$(picker_choice_ids_argument "${menu_ids[@]}")
            choice=$(printf '%s\n' "${menu_labels[@]}" |
                rofi -dmenu -i -no-custom -choice-ids "$choice_ids" -p "$chooser_title" -matching normal) || return 1
            [[ "$choice" == "!done" ]] && break
            [[ -n "$choice" ]] || return 1
            source_token="$choice"
        else
            source_token="${choice_tokens[0]}"
        fi

        catalog_item_rows "$source_token" "$role" "$exclude_readmes"
        item_tokens=("${CATALOG_CHOICE_ITEM_TOKENS[@]}")
        item_labels=("${CATALOG_CHOICE_ITEM_LABELS[@]}")
        if ((${#item_tokens[@]} == 0)); then
            report_prompt_error "The selected source has no selectable $role items in the selected project."
            return 1
        fi
        source_id="${CATALOG_SOURCE_ID[$source_token]}"
        case "$source_id" in
            builtin.filepath) item_prompt="Select ${selection_label} file or Done:" ;;
            builtin.theory-guide-sections) item_prompt="Select section(s) or Done:" ;;
            *)
                if [[ "${CATALOG_ITEM_JSON[${item_tokens[0]}]}" == *'"kind":"section"'* ]]; then
                    item_prompt="Select ${selection_label} section(s) or Done:"
                else
                    item_prompt="Select ${selection_label} item or Done:"
                fi
                ;;
        esac
        choice_ids=$(picker_choice_ids_argument "${item_tokens[@]}")
        raw_selection=$(printf '%s\n' "${item_labels[@]}" |
            rofi -dmenu -i -no-custom -multi-select -choice-ids "$choice_ids" \
                -group "$selection_label" -p "$item_prompt" -matching normal) || return 1
        while IFS= read -r token; do
            [[ -n "$token" && -n "${CATALOG_ITEM_JSON[$token]+x}" ]] || continue
            catalog_item_matches_role "$token" "$role" "$exclude_readmes" || continue
            case $'\n'"$selected_ids"$'\n' in
                *$'\n'"$token"$'\n'*) ;;
                *) selected_ids+="${selected_ids:+$'\n'}$token" ;;
            esac
        done <<< "$raw_selection"
        ((chooser)) || break
    done

    [[ -n "$selected_ids" ]] || return 1
    CATALOG_SELECTED_ITEMS="$selected_ids"
}

copy_and_paste_prompt() {
    local prompt="$1"
    local window_class="" paste_key="shift+Insert" clipboard_tool clipboard_text
    local primary_ok=0 focused_win=""
    local target_reference_block

    target_reference_block=""
    [[ "${3:-1}" == 1 ]] && target_reference_block=$(make_selected_target_reference_block)
    if [[ -n "$target_reference_block" ]]; then
        prompt+=$'\n\n'"$target_reference_block"
    fi

    if [[ -z "$prompt" ]]; then
        report_prompt_error "Generated prompt is empty; nothing was copied or pasted."
        return 1
    fi

    # Keep final execution separate from navigating between stages.
    local prompt_key="$prompt" confirmation
    local -a confirmation_args=(-dmenu -i -no-custom -p "Prompt action:" -matching normal)
    [[ -n "$SELECTION_SUMMARY" ]] && confirmation_args+=(-summary "$SELECTION_SUMMARY")
    confirmation=$(printf '%s\n' "Generate prompt" | rofi "${confirmation_args[@]}") || return 1
    case "$confirmation" in
        "Generate prompt") ;;
        *) return 1 ;;
    esac

    # Always expose the generated prompt to callers and terminal users.
    printf '%s\n' "$prompt"

    if command -v xclip >/dev/null 2>&1; then
        clipboard_tool=xclip
        if ! printf '%s' "$prompt" | xclip -selection clipboard 2>/dev/null; then
            report_prompt_error "Could not copy the prompt to the clipboard."
            return 1
        fi
        # Shift+Insert uses PRIMARY in VTE terminals and CLIPBOARD in others.
        if printf '%s' "$prompt" | xclip -selection primary 2>/dev/null; then
            primary_ok=1
        fi
    elif command -v xsel >/dev/null 2>&1; then
        clipboard_tool=xsel
        if ! printf '%s' "$prompt" | xsel --clipboard --input; then
            report_prompt_error "Could not copy the prompt to the clipboard."
            return 1
        fi
        if printf '%s' "$prompt" | xsel --primary --input; then
            primary_ok=1
        fi
    else
        report_prompt_error "No clipboard utility is available; the prompt was printed above."
        return 1
    fi

    if [[ -n "$ACTIVE_WIN" ]]; then
        # Let Cinnamon settle before restoring the target window.
        # Let focus settle before querying window metadata or sending keys.
        sleep 0.25
        # Older xdotool versions have no getwindowclassname command. Read the
        # actual WM_CLASS with xprop; titles can contain arbitrary project names.
        if command -v xprop >/dev/null 2>&1; then
            window_class=$(xprop -id "$ACTIVE_WIN" WM_CLASS 2>/dev/null || true)
            window_class="${window_class##*, \"}"
            window_class="${window_class%\"}"
        else
            window_class=$(xdotool getwindowclassname "$ACTIVE_WIN" 2>/dev/null || true)
        fi
        window_class="${window_class,,}"

        # A bare Ctrl+V can reach a terminal application as image paste. Ask
        # the terminal to paste text with Shift+Insert instead, preserving its
        # bracketed-paste handling for multiline prompts. Never type newlines.
        case "$window_class" in
            code|code-oss|vscode|visual-studio-code|vscodium|codium|"code - insiders"|\
            gedit|org.gnome.gedit|org.gnome.texteditor|xed|kate|mousepad|\
            google-chrome|chromium|chromium-browser|firefox)
                paste_key="ctrl+v"
                ;;
            *terminal*|*ghostty*|*wezterm*|kitty|alacritty|terminator|tilix|\
            konsole|xterm|uxterm|urxvt|rxvt|st|st-256color|sakura)
                paste_key="${PROMPT_PICKER_PASTE_KEY:-shift+Insert}"
                ;;
            *)
                # Shift+Insert is also a text-paste shortcut in GUI toolkits.
                paste_key="${PROMPT_PICKER_PASTE_KEY:-shift+Insert}"
                ;;
        esac

        if [[ "${paste_key,,}" == "shift+insert" ]] && ((primary_ok == 0)); then
            report_prompt_error "Could not copy the prompt to PRIMARY; automatic paste was skipped."
            return 1
        fi

        if [[ "$clipboard_tool" == xclip ]]; then
            clipboard_text=$(xclip -selection clipboard -o 2>/dev/null || true)
        else
            clipboard_text=$(xsel --clipboard --output 2>/dev/null || true)
        fi
        if [[ -z "$prompt" || -z "$clipboard_text" ]]; then
            report_prompt_error "The prompt is not available on the clipboard."
            return 1
        fi
        # Activate synchronously so the paste key cannot land in the picker.
        if ! xdotool windowactivate --sync "$ACTIVE_WIN" 2>/dev/null; then
            printf '%s\n' 'Could not focus the original window; the prompt is on the clipboard.' >&2
            return 1
        fi
        sleep 0.05
        focused_win=$(xdotool getactivewindow 2>/dev/null || true)
        if [[ "$focused_win" != "$ACTIVE_WIN" ]]; then
            printf '%s\n' 'Focus changed before paste; the prompt is on the clipboard.' >&2
            return 1
        fi
        if ! xdotool key --clearmodifiers "$paste_key" 2>/dev/null; then
            printf '%s\n' 'Could not paste the prompt; it is on the clipboard.' >&2
            return 1
        fi
    fi
}

load_theory_guide_sections() {
    local index_file="$1" line_number=0
    THEORY_SECTION_TITLES=()
    THEORY_SECTION_LEVELS=()
    THEORY_SECTION_SOURCES=()
    THEORY_SECTION_MENU=()

    while IFS=$'\t' read -r line_number title level source display; do
        [[ -n "$title" ]] || continue
        THEORY_SECTION_TITLES+=("$title")
        THEORY_SECTION_LEVELS+=("$level")
        THEORY_SECTION_SOURCES+=("$source")
        THEORY_SECTION_MENU+=("$display")
    done < <(python3 - "$index_file" <<'PY'
import re
import sys

path = sys.argv[1]
try:
    with open(path, encoding="utf-8") as stream:
        lines = stream.readlines()
except OSError as error:
    print(f"Could not read {path}: {error}", file=sys.stderr)
    raise SystemExit(2)

header_index = None
columns = None
for index, raw in enumerate(lines):
    stripped = raw.strip()
    if not stripped.startswith("|"):
        continue
    cells = [cell.strip() for cell in stripped.strip("|").split("|")]
    if cells and cells[0].casefold() == "section title":
        header_index, columns = index, cells
        break

if header_index is None or "level" not in [cell.casefold() for cell in columns]:
    print(f"Malformed Theory Guide index: {path} has no Section Title/Level table header.", file=sys.stderr)
    raise SystemExit(2)

title_column = next(i for i, cell in enumerate(columns) if cell.casefold() == "section title")
level_column = next(i for i, cell in enumerate(columns) if cell.casefold() == "level")
rows = []
for number, raw in enumerate(lines[header_index + 1:], header_index + 2):
    stripped = raw.strip()
    if not stripped.startswith("|"):
        if rows:
            break
        continue
    cells = [cell.strip() for cell in stripped.strip("|").split("|")]
    if all(re.fullmatch(r":?-{3,}:?", cell) for cell in cells):
        continue
    if len(cells) <= max(title_column, level_column):
        print(f"Malformed Theory Guide index row {number}: missing required columns.", file=sys.stderr)
        raise SystemExit(2)
    if cells[0].casefold() == "section title":
        continue
    match = re.fullmatch(r"\[([^\]]+)\]\(([^)]+)\)", cells[title_column])
    level = cells[level_column]
    if not match or not re.fullmatch(r"H[1-6]", level):
        print(f"Malformed Theory Guide index row {number}: expected a linked title and heading level.", file=sys.stderr)
        raise SystemExit(2)
    title, source = match.groups()
    if not source.startswith("Theory_Guide.md#"):
        print(f"Malformed Theory Guide index row {number}: source must point into Theory_Guide.md.", file=sys.stderr)
        raise SystemExit(2)
    indent = "  " * (int(level[1]) - 2 if int(level[1]) > 2 else 0)
    display = f"{indent}{level}  {title}  [{source.split('#', 1)[1]}]"
    rows.append((number, title, level, source, display))

if not rows:
    print(f"Malformed Theory Guide index: {path} contains no section rows.", file=sys.stderr)
    raise SystemExit(2)

for row in rows:
    print("\t".join(map(str, row)))
PY
    ) || return 1
    ((${#THEORY_SECTION_TITLES[@]} > 0))
}

make_theory_sections_block() {
    local selected_sections="$1"
    local selected_line selected_index first=1 source anchor source_file
    local block='Selected Theory Guide section targets (ranges in `Theory_Guide.md`):'
    while IFS= read -r selected_line; do
        [[ -n "$selected_line" ]] || continue
        for selected_index in "${!THEORY_SECTION_MENU[@]}"; do
            if [[ "${THEORY_SECTION_MENU[selected_index]}" == "$selected_line" ]]; then
                ((first)) || block+=$'\n'
                block+=$'\n- Heading: `'"${THEORY_SECTION_TITLES[selected_index]}"'`'
                block+=$'\n  Level: `'"${THEORY_SECTION_LEVELS[selected_index]}"'`'
                source="${THEORY_SECTION_SOURCES[selected_index]}"
                source_file="${source%%#*}"
                anchor="${source#*#}"
                block+=$'\n  Source file: `'"$source_file"'`'
                block+=$'\n  Anchor: `'"$anchor"'`'
                block+=$'\n  Index link: `'"$source"'`'
                first=0
                break
            fi
        done
    done <<< "$selected_sections"
    block+=$'\n\nSection instructions:\n- Treat `Theory_Guide_Sections.md` as an index only. Use each exact heading and anchor above to locate its section in `Theory_Guide.md`; do not read the entire guide just to locate it.\n- Inspect only the selected heading and its contents, ending immediately before the next heading of the same or higher level.\n- Apply the selected prompt only within the selected section range(s); do not modify unselected sections or unrelated files.\n- If selected ranges overlap because both a parent and nested section were chosen, preserve the explicit selection boundaries and apply any overlapping change only once.'
    printf '%s' "$block"
}

make_selected_target_reference_block() {
    local block="" path target_path source_is_target=0 section_ids=""

    if [[ -n "$SELECTED_TARGET_ITEM_IDS" ]]; then
        SELECTED_TARGET_FILE_PATHS=$(catalog_selection_file_paths "$SELECTED_TARGET_ITEM_IDS")
        section_ids=$(catalog_selection_ids_of_kind "$SELECTED_TARGET_ITEM_IDS" section)
    fi

    if [[ -n "$SELECTED_TARGET_FILE_PATHS" ]]; then
        block='Selected target files (complete files):'
        while IFS= read -r path; do
            [[ -n "$path" ]] && block+=$'\n- `'"$path"'`'
        done <<< "$SELECTED_TARGET_FILE_PATHS"
        block+=$'\nInspect each listed file directly and make any requested edits as directed by the selected prompt.'
    fi

    if [[ -n "$section_ids" ]]; then
        [[ -n "$block" ]] && block+=$'\n\n'
        SELECTED_THEORY_SECTIONS_BLOCK=$(make_catalog_entity_block \
            "Selected section targets (ranges in their identified content files):" target "$section_ids")
        block+="$SELECTED_THEORY_SECTIONS_BLOCK"
    fi

    if [[ -n "$SELECTED_TARGET_FILE_PATHS" && -n "$section_ids" ]]; then
        block+=$'\n\nBoth groups above are intended task targets. When the task requires them to be considered together, inspect their relevant contents and keep the changes consistent; do not treat either group as context only.'
    fi

    if [[ -n "$SELECTED_SOURCE_FILE_PATHS" ]]; then
        [[ -n "$block" ]] && block+=$'\n\n'
        block+='Selected source files (context for the selected task):'
        while IFS= read -r path; do
            [[ -n "$path" ]] || continue
            block+=$'\n- `'"$path"'`'
            while IFS= read -r target_path; do
                [[ "$path" == "$target_path" ]] && source_is_target=1
            done <<< "$SELECTED_TARGET_FILE_PATHS"
        done <<< "$SELECTED_SOURCE_FILE_PATHS"
        if ((source_is_target)); then
            block+=$'\nUse these source files as context for the task. Any file also listed as a target file above remains an edit target; the other source files are context only.'
        else
            block+=$'\nUse these as source/context files only; the selected target files and section ranges above define the task targets.'
        fi
    fi

    printf '%s' "$block"
}

make_target_selection_summary() {
    local label="$1" summary=""
    local section_ids=""

    if [[ -n "$SELECTED_TARGET_ITEM_IDS" ]]; then
        SELECTED_TARGET_FILE_PATHS=$(catalog_selection_file_paths "$SELECTED_TARGET_ITEM_IDS")
        section_ids=$(catalog_selection_ids_of_kind "$SELECTED_TARGET_ITEM_IDS" section)
        SELECTED_TARGET_FILES=$(printf '%s\n' "$SELECTED_TARGET_FILE_PATHS" | awk 'NF { if (out) out = out " And "; out = out $0 } END { print out }')
        if [[ -n "$section_ids" ]]; then
            SELECTED_THEORY_SECTIONS_BLOCK=$(make_catalog_entity_block \
                "Selected section targets (ranges in their identified content files):" target "$section_ids")
        else
            SELECTED_THEORY_SECTIONS_BLOCK=""
        fi
    else
        section_ids="$SELECTED_THEORY_SECTIONS_BLOCK"
    fi

    if [[ -n "$SELECTED_TARGET_FILES" ]]; then
        summary="$label files: $SELECTED_TARGET_FILES"
    fi
    if [[ -n "$section_ids" ]]; then
        [[ -n "$summary" ]] && summary+='; '
        summary+="$label sections selected"
    fi

    printf '%s' "$summary"
}

selected_theory_guide_file_is_targeted() {
    local path
    while IFS= read -r path; do
        [[ -n "$path" ]] || continue
        [[ "$(basename -- "$path")" == "Theory_Guide.md" ]] && return 0
    done <<< "$SELECTED_TARGET_FILE_PATHS"
    return 1
}

select_theory_guide_sections() {
    local selected_sections selected_line
    load_theory_guide_sections "$THEORY_GUIDE_INDEX" || {
        report_prompt_error "Could not load sections from $THEORY_GUIDE_INDEX. Fix the malformed index rows and try again."
        return 1
    }
    selected_sections=$(printf '%s\n' "${THEORY_SECTION_MENU[@]}" |
        rofi -dmenu -i -no-custom -multi-select -group "Theory Guide sections" -p "Select section(s) or Done:" -matching normal) || return 1
    # A successful dialog with no rows selected is an empty confirmation. Keep
    # the accumulated selection unchanged and let the source chooser continue.
    [[ -n "$selected_sections" ]] || return 2
    while IFS= read -r selected_line; do
        [[ -n "$selected_line" ]] || continue
        case $'\n'"$SELECTED_THEORY_SECTION_LINES"$'\n' in
            *$'\n'"$selected_line"$'\n'*) ;;
            *) SELECTED_THEORY_SECTION_LINES+="${SELECTED_THEORY_SECTION_LINES:+$'\n'}$selected_line" ;;
        esac
    done <<< "$selected_sections"
    SELECTED_THEORY_SECTIONS_BLOCK=$(make_theory_sections_block "$SELECTED_THEORY_SECTION_LINES") || return 1
    [[ -n "$SELECTED_THEORY_SECTIONS_BLOCK" ]]
}

show_delete_branch_message() {
    local message
    message=$(make_delete_branch_message)
    copy_and_paste_prompt "$message"
}

select_prompt_target_files() {
    local selection_role="${1:-target}"
    local selection_label="${2:-$selection_role}"
    local selected_line selected_type selected_label target_path
    local targets="" raw_selection group_label selected_file_paths=""
    local selection_prompt="Select ${selection_label} file or Done:"
    local manual_prompt="Enter ${selection_label} file path or choose Done:"

    SELECTED_TARGET_FILES=""
    if [[ "$selection_role" == "target" ]]; then
        SELECTED_TARGET_FILE_PATHS=""
        SELECTED_TARGET_ITEM_IDS=""
        SELECTED_THEORY_SECTIONS_BLOCK=""
        SELECTED_THEORY_SECTION_LINES=""
    elif [[ "$selection_role" == "source" ]]; then
        SELECTED_SOURCE_FILE_PATHS=""
    fi

    if [[ -n "$FILE_PATH" && "$selection_role" == target ]]; then
        local catalog_chooser=0 section_ids
        catalog_choice_rows target Both 0
        ((${#CATALOG_CHOICE_SOURCE_TOKENS[@]} > 1)) && catalog_chooser=1
        [[ -n "$THEORY_GUIDE_INDEX" ]] && catalog_chooser=1
        [[ "${SYNC_SELECTION:-0}" == 1 ]] && catalog_chooser=1
        catalog_select_entities target "$selection_label" Both "$catalog_chooser" \
            "${SYNC_SELECTION:+1}" "${SYNC_SELECTION_HEADER:-Select target type:}" || return 1
        SELECTED_TARGET_ITEM_IDS="$CATALOG_SELECTED_ITEMS"
        SELECTED_TARGET_FILE_PATHS=$(catalog_selection_file_paths "$SELECTED_TARGET_ITEM_IDS")
        SELECTED_TARGET_FILES=$(printf '%s\n' "$SELECTED_TARGET_FILE_PATHS" |
            awk 'NF { if (out) out = out " And "; out = out $0 } END { print out }')
        section_ids=$(catalog_selection_ids_of_kind "$SELECTED_TARGET_ITEM_IDS" section)
        if [[ -n "$section_ids" ]]; then
            SELECTED_THEORY_SECTIONS_BLOCK=$(make_catalog_entity_block \
                "Selected section targets (ranges in their identified content files):" target "$section_ids")
            SELECTED_THEORY_SECTION_LINES="$section_ids"
        fi
        [[ -n "$SELECTED_TARGET_FILES$SELECTED_THEORY_SECTIONS_BLOCK" ]] || return 1
        return 0
    fi

    if [[ "$selection_role" == "target" && ( -n "$THEORY_GUIDE_INDEX" || "${SYNC_SELECTION:-0}" == 1 ) ]]; then
        # This is one collection session.  Each source's Enter key only
        # confirms that source and returns to the chooser; the chooser's
        # explicit Done item is the only way to finish the session.
        selected_file_paths=""
        while true; do
            local target_kind source_options
            source_options="FILEPATH.md files"
            [[ -n "$THEORY_GUIDE_INDEX" ]] && source_options+=$'\n'"$THEORY_GUIDE_INDEX_ACTION"
            if [[ -n "$selected_file_paths$SELECTED_THEORY_SECTION_LINES" ]]; then
                source_options+=$'\nDone'
            fi
            target_kind=$(printf '%s\n' "$source_options" |
                rofi -dmenu -i -no-custom -p "${SYNC_SELECTION_HEADER:-Select target type:}" -matching normal) || return 1
            case "$target_kind" in
                "$THEORY_GUIDE_INDEX_ACTION")
                    if select_theory_guide_sections; then
                        :
                    else
                        local selection_status=$?
                        ((selection_status == 2)) || return 1
                    fi
                    ;;
                "FILEPATH.md files")
                    raw_selection=$(printf '%s\n' "$FILE_MENU_LIST" |
                        rofi -dmenu -i -no-custom -multi-select -group "$selection_label" -p "$selection_prompt" -matching normal) || return 1
                    [[ -n "$raw_selection" ]] || continue
                    while IFS= read -r selected_line; do
                        [[ -n "$selected_line" ]] || continue
                        parse_menu_line "$selected_line" selected_type selected_label target_path
                        case $'\n'"$selected_file_paths"$'\n' in
                            *$'\n'"$target_path"$'\n'*) ;;
                            *)
                                selected_file_paths+="${selected_file_paths:+$'\n'}$target_path"
                                SELECTED_TARGET_FILES+="${SELECTED_TARGET_FILES:+ And }$target_path"
                                ;;
                        esac
                    done <<< "$raw_selection"
                    ;;
                Done) break ;;
                *) return 1 ;;
            esac
        done
        [[ -n "$SELECTED_TARGET_FILES$SELECTED_THEORY_SECTIONS_BLOCK" ]] || return 1
        SELECTED_TARGET_FILE_PATHS="$selected_file_paths"
        return 0
    fi

    group_label="$selection_label (Group ${SELECTION_GROUP_INDEX:-1} of ${SELECTION_GROUP_COUNT:-1})"

    if [[ -n "$FILE_PATH" ]]; then
        raw_selection=$(printf '%s\n' "$FILE_MENU_LIST" |
            rofi -dmenu -i -no-custom -multi-select -group "$group_label" -p "$selection_prompt" -matching normal) || return 1
        [[ -n "$raw_selection" ]] || return 1
        while IFS= read -r selected_line; do
            [[ -n "$selected_line" ]] || continue
            parse_menu_line "$selected_line" selected_type selected_label target_path
            if [[ -n "$targets" ]]; then targets+=" And $target_path"; else targets="$target_path"; fi
            selected_file_paths+="${selected_file_paths:+$'\n'}$target_path"
        done <<< "$raw_selection"
    else
        while true; do
            target_path=$(printf '%s\n' "Done" |
                rofi -dmenu -i -p "$manual_prompt" -matching normal) || return 1
            target_path=$(trim_input "$target_path")
            [[ "$target_path" == "Done" ]] && break
            [[ -n "$target_path" ]] || return 1

            if [[ -n "$targets" ]]; then targets+=" And $target_path"; else targets="$target_path"; fi
            selected_file_paths+="${selected_file_paths:+$'\n'}$target_path"
        done
    fi

    [[ -n "$targets" ]] || return 1
    SELECTED_TARGET_FILES="$targets"
    if [[ "$selection_role" == "target" ]]; then
        SELECTED_TARGET_FILE_PATHS="$selected_file_paths"
    elif [[ "$selection_role" == "source" ]]; then
        SELECTED_SOURCE_FILE_PATHS="$selected_file_paths"
    fi
    if [[ "$selection_role" == "remove" ]]; then
        printf '%s' "$targets"
    fi
}

select_sync_entities() {
    local chooser_title="$1" selection_label="${2:-target}" role="${3:-target}"
    catalog_select_entities "$role" "$selection_label" Both 1 1 "$chooser_title" || return 1
    SYNC_SELECTED_ITEM_IDS="$CATALOG_SELECTED_ITEMS"
    SYNC_SELECTED_FILES=$(catalog_selection_file_paths "$SYNC_SELECTED_ITEM_IDS")
    SYNC_SELECTED_SECTIONS=$(catalog_selection_ids_of_kind "$SYNC_SELECTED_ITEM_IDS" section)
}

make_sync_entities_block() {
    local heading="$1" files="$2" sections="$3" item_ids="${4:-}" path selected_line selected_index
    if [[ -n "$item_ids" ]]; then
        make_catalog_entity_block "$heading" "${5:-target}" "$item_ids"
        return
    fi
    local source source_file anchor
    printf '%s\n' "$heading"
    while IFS= read -r path; do
        [[ -n "$path" ]] && printf '\n- File: `%s`\n' "$path"
    done <<< "$files"
    while IFS= read -r selected_line; do
        [[ -n "$selected_line" ]] || continue
        for selected_index in "${!THEORY_SECTION_MENU[@]}"; do
            if [[ "${THEORY_SECTION_MENU[selected_index]}" == "$selected_line" ]]; then
                source="${THEORY_SECTION_SOURCES[selected_index]}"
                source_file="${source%%#*}"
                anchor="${source#*#}"
                printf '\n- Heading: `%s`\n  Level: `%s`\n  Source file: `%s`\n' \
                    "${THEORY_SECTION_TITLES[selected_index]}" "${THEORY_SECTION_LEVELS[selected_index]}" "$source_file"
                if [[ -n "$anchor" && "$anchor" != "$source" ]]; then
                    printf '  Anchor: `%s`\n' "$anchor"
                fi
                break
            fi
        done
    done <<< "$sections"
}

# TSV columns: id, base64 category, base64 name, targets, target source, references,
# reference source, base64 body, runtime-input flag, base64 input label,
# base64 placeholder token, input placement, target-reference placement, and
# source-reference placement. Older rows default missing placements to bottom.
custom_prompt_storage() {
    CUSTOM_PROMPT_DIR="${XDG_CONFIG_HOME:-$HOME/.config}/prompt-picker"
    CUSTOM_PROMPT_DB="$CUSTOM_PROMPT_DIR/custom-prompts.tsv"
    BUILTIN_PROMPT_DB="$CUSTOM_PROMPT_DIR/builtin-prompts.tsv"
    BUILTIN_OVERRIDE_DB="$CUSTOM_PROMPT_DIR/builtin-overrides.tsv"
    LEGACY_BUILTIN_HIDDEN_DB="$CUSTOM_PROMPT_DIR/builtin-hidden.txt"
    PROMPT_ORDER_DB="$CUSTOM_PROMPT_DIR/prompt-order.tsv"
    CATEGORY_ORDER_DB="$CUSTOM_PROMPT_DIR/category-order.tsv"
    local utility
    for utility in base64 flock mktemp mv; do
        if ! command -v "$utility" >/dev/null 2>&1; then
            report_prompt_error "Custom prompts require $utility."
            return 1
        fi
    done
}

CUSTOM_PROMPT_CACHE_PATH=""
CUSTOM_PROMPT_CACHE_SIGNATURE=""
CUSTOM_PROMPT_CACHE_CONTENTS=""

load_custom_prompts() {
    local id category64 name64 targets target_source references reference_source body64
    local requires_user_input input_prompt_label64 input_placeholder64 input_placement
    local target_placement source_placement extra category name
    CUSTOM_IDS=(); CUSTOM_CATEGORIES=(); CUSTOM_NAMES=(); CUSTOM_RECORDS=()
    custom_prompt_storage || return 1
    [[ -f "$CUSTOM_PROMPT_DB" ]] || return 0
    # Keep the serialized catalog in this long-lived Bash worker. Stat the
    # file on each request so edits made by another picker process are seen.
    local signature
    signature=$(stat -c '%d:%i:%s:%Y:%y' -- "$CUSTOM_PROMPT_DB") || return 1
    if [[ "$CUSTOM_PROMPT_CACHE_PATH" != "$CUSTOM_PROMPT_DB" ||
          "$CUSTOM_PROMPT_CACHE_SIGNATURE" != "$signature" ]]; then
        CUSTOM_PROMPT_CACHE_CONTENTS=$(<"$CUSTOM_PROMPT_DB")
        CUSTOM_PROMPT_CACHE_PATH="$CUSTOM_PROMPT_DB"
        CUSTOM_PROMPT_CACHE_SIGNATURE="$signature"
    fi
    while IFS=$'\t' read -r id category64 name64 targets target_source references reference_source body64 \
        requires_user_input input_prompt_label64 input_placeholder64 input_placement \
        target_placement source_placement extra; do
        if [[ -z "$body64" && -z "$extra" ]]; then
            body64="$reference_source"; reference_source="$references"; references="$target_source"
            target_source="$targets"; targets="$name64"; name64="$category64"; category64="SW1wb3J0ZWQ="
        fi
        [[ -n "$requires_user_input" ]] || requires_user_input=No
        [[ -n "$input_prompt_label64" ]] || input_prompt_label64=$(printf '%s' "$PROMPT_INPUT_LABEL_DEFAULT" | base64 -w 0)
        [[ -n "$input_placeholder64" ]] || input_placeholder64=$(printf '%s' "$PROMPT_INPUT_PLACEHOLDER_DEFAULT" | base64 -w 0)
        [[ -n "$input_placement" ]] || input_placement="$PROMPT_INPUT_PLACEMENT_DEFAULT"
        [[ -n "$target_placement" ]] || target_placement="$PROMPT_REFERENCE_PLACEMENT_DEFAULT"
        [[ -n "$source_placement" ]] || source_placement="$PROMPT_REFERENCE_PLACEMENT_DEFAULT"
        [[ -n "$id" && -n "$category64" && -n "$name64" && -n "$body64" && -z "$extra" &&
            ( "$requires_user_input" == Yes || "$requires_user_input" == No ) &&
            ( "$input_placement" == bottom || "$input_placement" == top ) &&
            ( "$target_placement" == bottom || "$target_placement" == top ) &&
            ( "$source_placement" == bottom || "$source_placement" == top ) ]] || {
            report_prompt_error "Invalid saved prompt record."
            return 1
        }
        category=$(printf '%s' "$category64" | base64 -d) && name=$(printf '%s' "$name64" | base64 -d) || { report_prompt_error "Invalid saved prompt name or category."; return 1; }
        printf '%s' "$input_prompt_label64" | base64 -d >/dev/null 2>&1 &&
            printf '%s' "$input_placeholder64" | base64 -d >/dev/null 2>&1 || {
            report_prompt_error "Invalid saved prompt input metadata."
            return 1
        }
        [[ -n "$category" && -n "$name" && "$category$name" != *$'\n'* ]] || { report_prompt_error "Invalid saved prompt name or category."; return 1; }
        CUSTOM_IDS+=("$id"); CUSTOM_CATEGORIES+=("$category"); CUSTOM_NAMES+=("$name")
        CUSTOM_RECORDS+=("$id"$'\t'"$category64"$'\t'"$name64"$'\t'"$targets"$'\t'"$target_source"$'\t'"$references"$'\t'"$reference_source"$'\t'"$body64"$'\t'"$requires_user_input"$'\t'"$input_prompt_label64"$'\t'"$input_placeholder64"$'\t'"$input_placement"$'\t'"$target_placement"$'\t'"$source_placement")
    done <<< "$CUSTOM_PROMPT_CACHE_CONTENTS"
}

decode_prompt_body() {
    [[ "$1" == - ]] && return 0
    printf '%s' "$1" | base64 -d
}

builtin_prompt_ids() {
    printf '%s\n' \
        git.commit_changes_cfd git.commit_changes git.push_commits git.remove git.rename git.move \
        git.create_branch git.switch_branch git.delete_current_branch git.delete_named_branch \
        agents.update filepath.create_update state.create state.update \
        agent_report.create task_plan.create task_plan.execute \
        theory_sections.create theory_sections.update \
        markdown.fix markdown.scientific_edit \
        cpp.fix cpp.refactor cpp.rewrite cpp.class_pipeline cpp.function_pipeline \
        cfd.fix cfd.project_pipeline \
        file_operations.sync file_operations.backup file_operations.restore
}

builtin_prompt_category() {
    local prompt_id="$1" index
    PROMPT_CATEGORY_RESULT=""
    for index in "${!BUILTIN_OVERRIDE_IDS[@]}"; do
        if [[ "${BUILTIN_OVERRIDE_IDS[index]}" == "$prompt_id" ]]; then
            PROMPT_CATEGORY_RESULT="${BUILTIN_OVERRIDE_CATEGORIES[index]}"
            # Older saved overrides used the previous numeric menu labels.
            # Keep the category-list fast path consistent with
            # apply_builtin_prompt_override without decoding the prompt body.
            case "$PROMPT_CATEGORY_RESULT:$prompt_id" in
                '1. AGENTS.md:agents.update') PROMPT_CATEGORY_RESULT="$AGENTS_PROMPTS_ACTION" ;;
                '2. FILEPATH.md:filepath.create_update') PROMPT_CATEGORY_RESULT="$FILEPATH_PROMPTS_ACTION" ;;
                '3. STATE.md:state.'*) PROMPT_CATEGORY_RESULT="$STATE_PROMPTS_ACTION" ;;
                '4. AGENT_REPORT.md:agent_report.'*) PROMPT_CATEGORY_RESULT="$AGENT_REPORT_PROMPTS_ACTION" ;;
                '5. TASK_PLAN.md:task_plan.'*) PROMPT_CATEGORY_RESULT="$TASK_PLAN_PROMPTS_ACTION" ;;
                '6. Markdown:markdown.'*) PROMPT_CATEGORY_RESULT="$MARKDOWN_PROMPTS_ACTION" ;;
                '7. C++:cpp.'*) PROMPT_CATEGORY_RESULT="$CPP_PROMPTS_ACTION" ;;
                '8. CFD:cfd.'*) PROMPT_CATEGORY_RESULT="$CFD_PROMPTS_ACTION" ;;
                '9. File Operations:file_operations.'*) PROMPT_CATEGORY_RESULT="$FILE_OPERATIONS_PROMPTS_ACTION" ;;
                '10. Theory Guide Sections:theory_sections.'*) PROMPT_CATEGORY_RESULT="$THEORY_GUIDE_PROMPTS_ACTION" ;;
            esac
            return 0
        fi
    done
    case "$prompt_id" in
        git.*) PROMPT_CATEGORY_RESULT="$GIT_PROMPTS_ACTION" ;;
        agents.update) PROMPT_CATEGORY_RESULT="$AGENTS_PROMPTS_ACTION" ;;
        filepath.create_update) PROMPT_CATEGORY_RESULT="$FILEPATH_PROMPTS_ACTION" ;;
        state.*) PROMPT_CATEGORY_RESULT="$STATE_PROMPTS_ACTION" ;;
        agent_report.*) PROMPT_CATEGORY_RESULT="$AGENT_REPORT_PROMPTS_ACTION" ;;
        task_plan.*) PROMPT_CATEGORY_RESULT="$TASK_PLAN_PROMPTS_ACTION" ;;
        theory_sections.*) PROMPT_CATEGORY_RESULT="$THEORY_GUIDE_PROMPTS_ACTION" ;;
        markdown.*) PROMPT_CATEGORY_RESULT="$MARKDOWN_PROMPTS_ACTION" ;;
        cpp.*) PROMPT_CATEGORY_RESULT="$CPP_PROMPTS_ACTION" ;;
        cfd.*) PROMPT_CATEGORY_RESULT="$CFD_PROMPTS_ACTION" ;;
        file_operations.*) PROMPT_CATEGORY_RESULT="$FILE_OPERATIONS_PROMPTS_ACTION" ;;
        *) return 1 ;;
    esac
}

builtin_prompt_definition() {
    local prompt_id="$1"
    PROMPT_DEF_ID="$prompt_id"
    PROMPT_DEF_CATEGORY=""
    PROMPT_DEF_NAME=""
    PROMPT_DEF_TARGETS=No PROMPT_DEF_TARGET_SOURCE=-
    PROMPT_DEF_REFERENCES=No PROMPT_DEF_REFERENCE_SOURCE=-
    PROMPT_DEF_BODY=""
    PROMPT_DEF_REQUIRES_USER_INPUT=No
    PROMPT_DEF_INPUT_PROMPT_LABEL="$PROMPT_INPUT_LABEL_DEFAULT"
    PROMPT_DEF_INPUT_PLACEHOLDER="$PROMPT_INPUT_PLACEHOLDER_DEFAULT"
    PROMPT_DEF_INPUT_PLACEMENT="$PROMPT_INPUT_PLACEMENT_DEFAULT"
    PROMPT_DEF_TARGET_PLACEMENT="$PROMPT_REFERENCE_PLACEMENT_DEFAULT"
    PROMPT_DEF_SOURCE_PLACEMENT="$PROMPT_REFERENCE_PLACEMENT_DEFAULT"

    case "$prompt_id" in
        git.commit_changes_cfd) PROMPT_DEF_CATEGORY="$GIT_PROMPTS_ACTION"; PROMPT_DEF_NAME="$GIT_COMMIT_CFD_ACTION"; PROMPT_DEF_BODY=$(make_commit_changes_prompt) ;;
        git.commit_changes) PROMPT_DEF_CATEGORY="$GIT_PROMPTS_ACTION"; PROMPT_DEF_NAME="$GIT_COMMIT_ACTION"; PROMPT_DEF_BODY=$(make_commit_prompt) ;;
        git.push_commits) PROMPT_DEF_CATEGORY="$GIT_PROMPTS_ACTION"; PROMPT_DEF_NAME="$GIT_PUSH_ACTION"; PROMPT_DEF_BODY=$(make_push_commits_prompt) ;;
        git.remove) PROMPT_DEF_CATEGORY="$GIT_PROMPTS_ACTION"; PROMPT_DEF_NAME="$GIT_REMOVE_ACTION"; PROMPT_DEF_BODY='Safely remove the selected file using `git rm` so Git properly stages the deletion, and verify with `git status`.' ;;
        git.rename) PROMPT_DEF_CATEGORY="$GIT_PROMPTS_ACTION"; PROMPT_DEF_NAME="$GIT_RENAME_ACTION"; PROMPT_DEF_BODY='Rename the selected file using `git mv` so Git tracks the rename without losing history. Then verify with `git status`.' ;;
        git.move) PROMPT_DEF_CATEGORY="$GIT_PROMPTS_ACTION"; PROMPT_DEF_NAME="$GIT_MOVE_ACTION"; PROMPT_DEF_BODY='Move the selected file using `git mv` so Git tracks the move without losing history. Then verify with `git status`.' ;;
        git.create_branch) PROMPT_DEF_CATEGORY="$GIT_PROMPTS_ACTION"; PROMPT_DEF_NAME="$GIT_CREATE_BRANCH_ACTION"; PROMPT_DEF_BODY=$(make_create_branch_prompt '<branch name>') ;;
        git.switch_branch) PROMPT_DEF_CATEGORY="$GIT_PROMPTS_ACTION"; PROMPT_DEF_NAME="$GIT_SWITCH_BRANCH_ACTION"; PROMPT_DEF_BODY=$(make_switch_branch_prompt '<branch name>') ;;
        git.delete_current_branch) PROMPT_DEF_CATEGORY="$GIT_PROMPTS_ACTION"; PROMPT_DEF_NAME="$GIT_DELETE_CURRENT_BRANCH_ACTION"; PROMPT_DEF_BODY=$(make_delete_branch_message) ;;
        git.delete_named_branch) PROMPT_DEF_CATEGORY="$GIT_PROMPTS_ACTION"; PROMPT_DEF_NAME="$GIT_DELETE_NAMED_BRANCH_ACTION"; PROMPT_DEF_BODY=$(make_delete_named_branch_prompt '<branch name>') ;;
        agents.update) PROMPT_DEF_CATEGORY="$AGENTS_PROMPTS_ACTION"; PROMPT_DEF_NAME="$AGENTS_ACTION"; PROMPT_DEF_BODY=$(make_agents_prompt) ;;
        filepath.create_update) PROMPT_DEF_CATEGORY="$FILEPATH_PROMPTS_ACTION"; PROMPT_DEF_NAME="$LIST_ACTION"; PROMPT_DEF_BODY=$(make_list_prompt) ;;
        state.create) PROMPT_DEF_CATEGORY="$STATE_PROMPTS_ACTION"; PROMPT_DEF_NAME="$CREATE_STATE_ACTION"; PROMPT_DEF_BODY=$(make_create_state_prompt) ;;
        state.update) PROMPT_DEF_CATEGORY="$STATE_PROMPTS_ACTION"; PROMPT_DEF_NAME="$STATE_ACTION"; PROMPT_DEF_BODY=$(make_state_update_prompt) ;;
        agent_report.create) PROMPT_DEF_CATEGORY="$AGENT_REPORT_PROMPTS_ACTION"; PROMPT_DEF_NAME="$CREATE_AGENT_REPORT_ACTION"; PROMPT_DEF_BODY=$(make_agent_report_prompt) ;;
        task_plan.create) PROMPT_DEF_CATEGORY="$TASK_PLAN_PROMPTS_ACTION"; PROMPT_DEF_NAME="$CREATE_TASK_PLAN_ACTION"; PROMPT_DEF_BODY=$(make_task_plan_prompt) ;;
        task_plan.execute) PROMPT_DEF_CATEGORY="$TASK_PLAN_PROMPTS_ACTION"; PROMPT_DEF_NAME="$EXEC_TASK_ACTION"; PROMPT_DEF_BODY=$(make_exec_task_prompt) ;;
        theory_sections.create) PROMPT_DEF_CATEGORY="$THEORY_GUIDE_PROMPTS_ACTION"; PROMPT_DEF_NAME="$CREATE_THEORY_GUIDE_SECTIONS_ACTION"; PROMPT_DEF_BODY=$(make_theory_guide_sections_prompt) ;;
        theory_sections.update) PROMPT_DEF_CATEGORY="$THEORY_GUIDE_PROMPTS_ACTION"; PROMPT_DEF_NAME="$UPDATE_THEORY_GUIDE_SECTIONS_ACTION"; PROMPT_DEF_BODY=$(make_update_theory_guide_sections_prompt) ;;
        markdown.fix) PROMPT_DEF_CATEGORY="$MARKDOWN_PROMPTS_ACTION"; PROMPT_DEF_NAME="$FIX_MARKDOWN_ACTION"; PROMPT_DEF_TARGETS=Yes; PROMPT_DEF_TARGET_SOURCE=Both; PROMPT_DEF_BODY=$(make_fix_markdown_prompt "") ;;
        markdown.scientific_edit) PROMPT_DEF_CATEGORY="$MARKDOWN_PROMPTS_ACTION"; PROMPT_DEF_NAME="$SCIENTIFIC_COPY_EDITOR_ACTION"; PROMPT_DEF_TARGETS=Yes; PROMPT_DEF_TARGET_SOURCE=Both; PROMPT_DEF_BODY=$(make_scientific_copy_editor_prompt "") ;;
        cpp.fix) PROMPT_DEF_CATEGORY="$CPP_PROMPTS_ACTION"; PROMPT_DEF_NAME="$FIX_COMPILER_ACTION"; PROMPT_DEF_TARGETS=Yes; PROMPT_DEF_TARGET_SOURCE=Both; PROMPT_DEF_BODY=$(make_fix_compiler_prompt "") ;;
        cpp.refactor) PROMPT_DEF_CATEGORY="$CPP_PROMPTS_ACTION"; PROMPT_DEF_NAME="$REFACTOR_ACTION"; PROMPT_DEF_TARGETS=Yes; PROMPT_DEF_TARGET_SOURCE=Both; PROMPT_DEF_BODY=$(make_refactor_prompt "") ;;
        cpp.rewrite) PROMPT_DEF_CATEGORY="$CPP_PROMPTS_ACTION"; PROMPT_DEF_NAME="$REWRITE_ACTION"; PROMPT_DEF_TARGETS=Yes; PROMPT_DEF_TARGET_SOURCE=Both; PROMPT_DEF_BODY=$(make_rewrite_prompt "") ;;
        cpp.class_pipeline) PROMPT_DEF_CATEGORY="$CPP_PROMPTS_ACTION"; PROMPT_DEF_NAME="$CLASS_PIPELINE_ACTION"; PROMPT_DEF_TARGETS=Yes; PROMPT_DEF_TARGET_SOURCE=Both; PROMPT_DEF_BODY='Analyze the selected C++ class through a staged performance and design review. Apply the edited prompt body to the selected targets.' ;;
        cpp.function_pipeline) PROMPT_DEF_CATEGORY="$CPP_PROMPTS_ACTION"; PROMPT_DEF_NAME="$FUNCTION_PIPELINE_ACTION"; PROMPT_DEF_TARGETS=Yes; PROMPT_DEF_TARGET_SOURCE=Both; PROMPT_DEF_BODY='Analyze the selected C++ function through a staged performance and design review. Apply the edited prompt body to the selected targets.' ;;
        cfd.fix) PROMPT_DEF_CATEGORY="$CFD_PROMPTS_ACTION"; PROMPT_DEF_NAME="$FIX_LOGIC_ACTION"; PROMPT_DEF_TARGETS=Yes; PROMPT_DEF_TARGET_SOURCE=Both; PROMPT_DEF_BODY=$(make_fix_logic_prompt "") ;;
        cfd.project_pipeline) PROMPT_DEF_CATEGORY="$CFD_PROMPTS_ACTION"; PROMPT_DEF_NAME="$PROJECT_PIPELINE_ACTION"; PROMPT_DEF_TARGETS=Yes; PROMPT_DEF_TARGET_SOURCE=Both; PROMPT_DEF_BODY='Review the selected CFD project through a staged performance and numerical implementation process. Apply the edited prompt body to the selected targets.' ;;
        file_operations.sync)
            PROMPT_DEF_CATEGORY="$FILE_OPERATIONS_PROMPTS_ACTION"; PROMPT_DEF_NAME="$SYNC_ADAPT_ACTION"
            PROMPT_DEF_TARGETS=Yes; PROMPT_DEF_TARGET_SOURCE=Both
            PROMPT_DEF_REFERENCES=Yes; PROMPT_DEF_REFERENCE_SOURCE=Both
            PROMPT_DEF_BODY=$(cat <<'PROMPT'
Synchronization Instructions:
1. Treat all Reference Entities as read-only and authoritative for this synchronization task.
2. Compare the relevant information in the references with the selected Target Entities.
3. Update the targets based on the references. Modify only the selected Target Entities to bring them into alignment with the references.
4. Never edit, rewrite, reformat, or otherwise modify any reference entity.
5. If a target overlaps any reference entity, do not modify the overlapping reference content; ask for clarification if the requested synchronization requires changing it.
6. For target files, edit the selected files directly.
7. For target sections, edit only the selected section ranges in `Theory_Guide.md`; do not modify unrelated sections.
8. Treat `Theory_Guide_Sections.md` as an index only. Locate each selected section in `Theory_Guide.md` by its exact heading and anchor, and inspect or edit only that heading's range, ending immediately before the next heading of the same or higher level.
9. If multiple targets or references are selected, preserve their associations and avoid applying unrelated reference information to a target.
10. Preserve existing project conventions, formatting, and LaTeX notation standards where applicable.
11. Do not inspect, read, edit, or update any file named README or README.md.
12. Do not embed full file contents or section bodies in this prompt.
PROMPT
) ;;
        file_operations.backup)
            PROMPT_DEF_CATEGORY="$FILE_OPERATIONS_PROMPTS_ACTION"; PROMPT_DEF_NAME="$BACKUP_FILE_ACTION"
            PROMPT_DEF_TARGETS=Yes; PROMPT_DEF_TARGET_SOURCE=Both
            PROMPT_DEF_BODY='Create a backup of each selected complete file in the same directory, using its original filename with `.bak` appended. Each backup must be an exact, byte-for-byte copy; overwrite an existing backup. Do not edit or otherwise change any target. For selected Theory Guide section ranges, also create one exact backup of the whole source file `Theory_Guide.md` as `Theory_Guide.md.bak`, unless that complete file is already selected and backed up.' ;;
        file_operations.restore)
            PROMPT_DEF_CATEGORY="$FILE_OPERATIONS_PROMPTS_ACTION"; PROMPT_DEF_NAME="$RESTORE_FILE_ACTION"
            PROMPT_DEF_TARGETS=Yes; PROMPT_DEF_TARGET_SOURCE=Both
            PROMPT_DEF_BODY='Restore each selected complete file from its neighboring `.bak` file as an exact copy, replacing the target and keeping the backup unchanged. For selected Theory Guide section ranges whose source file is not also selected as a complete target, restore only those ranges from `Theory_Guide.md.bak`; preserve every unselected section and do not modify another file. If selected ranges overlap, restore the overlapping content only once.' ;;
        *) return 1 ;;
    esac
    PROMPT_DEF_DEFAULT_CATEGORY="$PROMPT_DEF_CATEGORY"
    PROMPT_DEF_DEFAULT_NAME="$PROMPT_DEF_NAME"
    PROMPT_DEF_DEFAULT_TARGETS="$PROMPT_DEF_TARGETS"
    PROMPT_DEF_DEFAULT_TARGET_SOURCE="$PROMPT_DEF_TARGET_SOURCE"
    PROMPT_DEF_DEFAULT_REFERENCES="$PROMPT_DEF_REFERENCES"
    PROMPT_DEF_DEFAULT_REFERENCE_SOURCE="$PROMPT_DEF_REFERENCE_SOURCE"
    PROMPT_DEF_DEFAULT_BODY="$PROMPT_DEF_BODY"
    PROMPT_DEF_DEFAULT_REQUIRES_USER_INPUT="$PROMPT_DEF_REQUIRES_USER_INPUT"
    PROMPT_DEF_DEFAULT_INPUT_PROMPT_LABEL="$PROMPT_DEF_INPUT_PROMPT_LABEL"
    PROMPT_DEF_DEFAULT_INPUT_PLACEHOLDER="$PROMPT_DEF_INPUT_PLACEHOLDER"
    PROMPT_DEF_DEFAULT_INPUT_PLACEMENT="$PROMPT_DEF_INPUT_PLACEMENT"
    PROMPT_DEF_DEFAULT_TARGET_PLACEMENT="$PROMPT_DEF_TARGET_PLACEMENT"
    PROMPT_DEF_DEFAULT_SOURCE_PLACEMENT="$PROMPT_DEF_SOURCE_PLACEMENT"
}

load_builtin_prompt_overrides() {
    local id category64 name64 targets target_source references reference_source body64
    local requires_user_input input_prompt_label64 input_placeholder64 input_placement
    local target_placement source_placement extra
    local default_input_label64 default_input_placeholder64
    local candidate known_id hidden_id duplicate temporary override_temp=""
    local -A known_builtin_ids=() hidden_ids=() active_ids=() override_ids=()
    BUILTIN_ACTIVE_IDS=(); BUILTIN_OVERRIDE_IDS=(); BUILTIN_OVERRIDE_RECORDS=(); BUILTIN_OVERRIDE_CATEGORIES=()
    custom_prompt_storage || return 1
    default_input_label64=$(printf '%s' "$PROMPT_INPUT_LABEL_DEFAULT" | base64 -w 0)
    default_input_placeholder64=$(printf '%s' "$PROMPT_INPUT_PLACEHOLDER_DEFAULT" | base64 -w 0)
    while IFS= read -r known_id; do known_builtin_ids["$known_id"]=1; done < <(builtin_prompt_ids)
    (umask 077; mkdir -p -- "$CUSTOM_PROMPT_DIR") || {
        report_prompt_error "Could not create prompt configuration directory."
        return 1
    }

    if [[ -f "$LEGACY_BUILTIN_HIDDEN_DB" ]]; then
        while IFS= read -r hidden_id || [[ -n "$hidden_id" ]]; do
            [[ -n "$hidden_id" && -n "${known_builtin_ids[$hidden_id]+x}" ]] || {
                report_prompt_error "Invalid legacy hidden built-in prompt record."
                return 1
            }
            [[ -z "${hidden_ids[$hidden_id]+x}" ]] || {
                report_prompt_error "Duplicate legacy hidden built-in prompt record."
                return 1
            }
            hidden_ids["$hidden_id"]=1
        done < "$LEGACY_BUILTIN_HIDDEN_DB"
    fi
    if [[ ! -e "$BUILTIN_PROMPT_DB" ]]; then
        temporary=$(mktemp "$CUSTOM_PROMPT_DIR/.builtin-catalog.XXXXXXXXXXXX") || {
            report_prompt_error "Could not create temporary built-in prompt catalog."
            return 1
        }
        while IFS= read -r id; do
            [[ -n "${hidden_ids[$id]+x}" ]] && continue
            printf '%s\n' "$id" >> "$temporary" || {
                rm -f -- "$temporary"; report_prompt_error "Could not initialize built-in prompt catalog."; return 1;
            }
        done < <(builtin_prompt_ids)
        if ! mv -f -- "$temporary" "$BUILTIN_PROMPT_DB"; then
            rm -f -- "$temporary"; report_prompt_error "Could not initialize built-in prompt catalog."; return 1
        fi
    elif ((${#hidden_ids[@]})); then
        temporary=$(mktemp "$CUSTOM_PROMPT_DIR/.builtin-catalog.XXXXXXXXXXXX") || {
            report_prompt_error "Could not update built-in prompt catalog."
            return 1
        }
        while IFS= read -r id || [[ -n "$id" ]]; do
            [[ -n "$id" && -n "${known_builtin_ids[$id]+x}" ]] || {
                rm -f -- "$temporary"; report_prompt_error "Invalid built-in prompt catalog record."; return 1;
            }
            [[ -n "${hidden_ids[$id]+x}" ]] && continue
            [[ -z "${active_ids[$id]+x}" ]] || {
                rm -f -- "$temporary"; report_prompt_error "Duplicate built-in prompt catalog record."; return 1;
            }
            active_ids["$id"]=1
            printf '%s\n' "$id" >> "$temporary" || {
                rm -f -- "$temporary"; report_prompt_error "Could not update built-in prompt catalog."; return 1;
            }
        done < "$BUILTIN_PROMPT_DB"
        mv -f -- "$temporary" "$BUILTIN_PROMPT_DB" || {
            rm -f -- "$temporary"; report_prompt_error "Could not update built-in prompt catalog."; return 1;
        }
    fi
    if ((${#hidden_ids[@]})) && [[ -f "$BUILTIN_OVERRIDE_DB" ]]; then
        override_temp=$(mktemp "$CUSTOM_PROMPT_DIR/.builtin-overrides.XXXXXXXXXXXX") || {
            report_prompt_error "Could not migrate legacy built-in overrides."; return 1;
        }
        while IFS=$'\t' read -r id category64 name64 targets target_source references reference_source body64 \
            requires_user_input input_prompt_label64 input_placeholder64 input_placement \
            target_placement source_placement extra; do
            [[ -n "$id" && -n "$category64" && -n "$name64" && -n "$body64" && -z "$extra" &&
                -n "${known_builtin_ids[$id]+x}" ]] || {
                rm -f -- "$override_temp"; report_prompt_error "Invalid built-in prompt override record."; return 1;
            }
            [[ -n "${hidden_ids[$id]+x}" ]] && continue
            [[ -n "$requires_user_input" ]] || requires_user_input=No
            [[ -n "$input_prompt_label64" ]] || input_prompt_label64="$default_input_label64"
            [[ -n "$input_placeholder64" ]] || input_placeholder64="$default_input_placeholder64"
            [[ -n "$input_placement" ]] || input_placement="$PROMPT_INPUT_PLACEMENT_DEFAULT"
            [[ -n "$target_placement" ]] || target_placement="$PROMPT_REFERENCE_PLACEMENT_DEFAULT"
            [[ -n "$source_placement" ]] || source_placement="$PROMPT_REFERENCE_PLACEMENT_DEFAULT"
            [[ "$requires_user_input" == Yes || "$requires_user_input" == No ]] &&
                [[ "$input_placement" == bottom || "$input_placement" == top ]] &&
                [[ "$target_placement" == bottom || "$target_placement" == top ]] &&
                [[ "$source_placement" == bottom || "$source_placement" == top ]] &&
                printf '%s' "$input_prompt_label64" | base64 -d >/dev/null 2>&1 &&
                printf '%s' "$input_placeholder64" | base64 -d >/dev/null 2>&1 || {
                rm -f -- "$override_temp"
                report_prompt_error "Invalid built-in prompt input metadata."
                return 1
            }
            printf '%s\t%s\t%s\t%s\t%s\t%s\t%s\t%s\t%s\t%s\t%s\t%s\t%s\t%s\n' \
                "$id" "$category64" "$name64" "$targets" "$target_source" \
                "$references" "$reference_source" "$body64" "$requires_user_input" \
                "$input_prompt_label64" "$input_placeholder64" "$input_placement" \
                "$target_placement" "$source_placement" >> "$override_temp" || {
                rm -f -- "$override_temp"; report_prompt_error "Could not migrate built-in prompt overrides."; return 1;
            }
        done < "$BUILTIN_OVERRIDE_DB"
        if [[ -s "$override_temp" ]]; then
            mv -f -- "$override_temp" "$BUILTIN_OVERRIDE_DB" || { rm -f -- "$override_temp"; report_prompt_error "Could not migrate built-in prompt overrides."; return 1; }
        else
            rm -f -- "$override_temp" "$BUILTIN_OVERRIDE_DB"
        fi
    fi
    if ! rm -f -- "$LEGACY_BUILTIN_HIDDEN_DB"; then
        report_prompt_error "Could not remove legacy built-in deletion markers."
        return 1
    fi

    [[ -f "$BUILTIN_PROMPT_DB" ]] || { report_prompt_error "Built-in prompt catalog is missing."; return 1; }
    while IFS= read -r id || [[ -n "$id" ]]; do
        [[ -n "$id" && -n "${known_builtin_ids[$id]+x}" ]] || {
            report_prompt_error "Invalid built-in prompt catalog record."
            return 1
        }
        [[ -z "${active_ids[$id]+x}" ]] || { report_prompt_error "Duplicate built-in prompt catalog record."; return 1; }
        active_ids["$id"]=1
        BUILTIN_ACTIVE_IDS+=("$id")
    done < "$BUILTIN_PROMPT_DB"

    if [[ -f "$BUILTIN_OVERRIDE_DB" ]]; then
        while IFS=$'\t' read -r id category64 name64 targets target_source references reference_source body64 \
            requires_user_input input_prompt_label64 input_placeholder64 input_placement \
            target_placement source_placement extra; do
            [[ -n "$requires_user_input" ]] || requires_user_input=No
            [[ -n "$input_prompt_label64" ]] || input_prompt_label64="$default_input_label64"
            [[ -n "$input_placeholder64" ]] || input_placeholder64="$default_input_placeholder64"
            [[ -n "$input_placement" ]] || input_placement="$PROMPT_INPUT_PLACEMENT_DEFAULT"
            [[ -n "$target_placement" ]] || target_placement="$PROMPT_REFERENCE_PLACEMENT_DEFAULT"
            [[ -n "$source_placement" ]] || source_placement="$PROMPT_REFERENCE_PLACEMENT_DEFAULT"
            [[ -n "$id" && -n "$category64" && -n "$name64" && -n "$body64" && -z "$extra" &&
                -n "${active_ids[$id]+x}" &&
                ( "$requires_user_input" == Yes || "$requires_user_input" == No ) &&
                ( "$input_placement" == bottom || "$input_placement" == top ) &&
                ( "$target_placement" == bottom || "$target_placement" == top ) &&
                ( "$source_placement" == bottom || "$source_placement" == top ) ]] || {
                report_prompt_error "Invalid built-in prompt override record."
                return 1
            }
            [[ -z "${override_ids[$id]+x}" ]] || { report_prompt_error "Duplicate built-in prompt override record."; return 1; }
            override_ids["$id"]=1
            printf '%s' "$category64" | base64 -d >/dev/null 2>&1 &&
                printf '%s' "$name64" | base64 -d >/dev/null 2>&1 &&
                printf '%s' "$input_prompt_label64" | base64 -d >/dev/null 2>&1 &&
                printf '%s' "$input_placeholder64" | base64 -d >/dev/null 2>&1 || {
                report_prompt_error "Invalid built-in prompt override encoding."
                return 1
            }
            BUILTIN_OVERRIDE_IDS+=("$id")
            BUILTIN_OVERRIDE_RECORDS+=("$id"$'\t'"$category64"$'\t'"$name64"$'\t'"$targets"$'\t'"$target_source"$'\t'"$references"$'\t'"$reference_source"$'\t'"$body64"$'\t'"$requires_user_input"$'\t'"$input_prompt_label64"$'\t'"$input_placeholder64"$'\t'"$input_placement"$'\t'"$target_placement"$'\t'"$source_placement")
            BUILTIN_OVERRIDE_CATEGORIES+=("$(printf '%s' "$category64" | base64 -d 2>/dev/null)")
        done < "$BUILTIN_OVERRIDE_DB"
    fi
}

builtin_active_prompt_ids() {
    ((${#BUILTIN_ACTIVE_IDS[@]})) && printf '%s\n' "${BUILTIN_ACTIVE_IDS[@]}"
}

delete_prompt_record() {
    local kind="$1" id="$2" existing_id line temporary lock_fd matches=0
    local order_temp="" override_temp="" saved_kind saved_id extra
    custom_prompt_storage || return 1
    case "$kind" in
        custom) [[ -n "$id" && "$id" != *[$'\t\n\r']* ]] || { report_prompt_error "Invalid custom prompt ID."; return 1; } ;;
        builtin) [[ -n "$id" && "$id" != *[$'\t\n\r']* ]] || { report_prompt_error "Invalid built-in prompt ID."; return 1; } ;;
        *) report_prompt_error "Unknown prompt record type."; return 1 ;;
    esac
    (umask 077; mkdir -p -- "$CUSTOM_PROMPT_DIR") || { report_prompt_error "Could not create prompt configuration directory."; return 1; }
    exec {lock_fd}>"$CUSTOM_PROMPT_DIR/.lock" || { report_prompt_error "Could not lock prompt storage."; return 1; }
    flock -x "$lock_fd" || { exec {lock_fd}>&-; report_prompt_error "Could not lock prompt storage."; return 1; }

    if [[ "$kind" == custom ]]; then
        load_custom_prompts || { exec {lock_fd}>&-; return 1; }
        local custom_index found_custom=0
        for custom_index in "${!CUSTOM_IDS[@]}"; do
            [[ "${CUSTOM_IDS[custom_index]}" == "$id" ]] && found_custom=1 && break
        done
        ((found_custom)) || { exec {lock_fd}>&-; report_prompt_error "The custom prompt no longer exists."; return 1; }
        temporary=$(mktemp "$CUSTOM_PROMPT_DIR/.prompt-delete.XXXXXXXXXXXX") || {
            exec {lock_fd}>&-; report_prompt_error "Could not create temporary prompt record."; return 1;
        }
        while IFS= read -r line || [[ -n "$line" ]]; do
            IFS=$'\t' read -r existing_id _ <<< "$line"
            if [[ "$existing_id" == "$id" ]]; then
                ((matches += 1))
                continue
            fi
            if ! printf '%s\n' "$line" >> "$temporary"; then
                rm -f -- "$temporary"; exec {lock_fd}>&-
                report_prompt_error "Could not preserve existing custom prompts."
                return 1
            fi
        done < "$CUSTOM_PROMPT_DB"
        if ((matches != 1)); then
            rm -f -- "$temporary"; exec {lock_fd}>&-
            report_prompt_error "The custom prompt is missing or has duplicate saved records."
            return 1
        fi
    else
        load_builtin_prompt_overrides || { exec {lock_fd}>&-; return 1; }
        local builtin_index found_builtin=0
        for builtin_index in "${!BUILTIN_ACTIVE_IDS[@]}"; do
            [[ "${BUILTIN_ACTIVE_IDS[builtin_index]}" == "$id" ]] && found_builtin=1 && break
        done
        ((found_builtin)) || { exec {lock_fd}>&-; report_prompt_error "The built-in prompt no longer exists."; return 1; }
        temporary=$(mktemp "$CUSTOM_PROMPT_DIR/.prompt-delete.XXXXXXXXXXXX") || {
            exec {lock_fd}>&-; report_prompt_error "Could not create temporary prompt record."; return 1;
        }
        for existing_id in "${BUILTIN_ACTIVE_IDS[@]}"; do
            [[ "$existing_id" == "$id" ]] && { ((matches += 1)); continue; }
            printf '%s\n' "$existing_id" >> "$temporary" || {
                rm -f -- "$temporary"; exec {lock_fd}>&-
                report_prompt_error "Could not preserve existing built-in prompt IDs."
                return 1
            }
        done
        if ((matches != 1)); then
            rm -f -- "$temporary"; exec {lock_fd}>&-
            report_prompt_error "The built-in prompt is missing or has duplicate catalog records."
            return 1
        fi
        override_temp=$(mktemp "$CUSTOM_PROMPT_DIR/.prompt-delete-overrides.XXXXXXXXXXXX") || {
            rm -f -- "$temporary"; exec {lock_fd}>&-
            report_prompt_error "Could not create temporary built-in overrides."
            return 1
        }
        for line in "${BUILTIN_OVERRIDE_RECORDS[@]}"; do
            IFS=$'\t' read -r existing_id _ <<< "$line"
            [[ "$existing_id" == "$id" ]] && continue
            printf '%s\n' "$line" >> "$override_temp" || {
                rm -f -- "$temporary" "$override_temp"; exec {lock_fd}>&-
                report_prompt_error "Could not preserve existing built-in overrides."
                return 1
            }
        done
    fi

    if [[ -f "$PROMPT_ORDER_DB" ]]; then
        load_prompt_order || {
            rm -f -- "$temporary"
            [[ -n "$override_temp" ]] && rm -f -- "$override_temp"
            exec {lock_fd}>&-
            return 1
        }
        order_temp=$(mktemp "$CUSTOM_PROMPT_DIR/.prompt-delete-order.XXXXXXXXXXXX") || {
            rm -f -- "$temporary"
            [[ -n "$override_temp" ]] && rm -f -- "$override_temp"
            exec {lock_fd}>&-
            report_prompt_error "Could not create temporary prompt ordering."
            return 1
        }
        for index in "${!PROMPT_ORDER_IDS[@]}"; do
            saved_kind="${PROMPT_ORDER_KINDS[index]}"; saved_id="${PROMPT_ORDER_IDS[index]}"
            [[ "$saved_kind" == "$kind" && "$saved_id" == "$id" ]] && continue
            printf '%s\t%s\t%s\n' "$(printf '%s' "${PROMPT_ORDER_CATEGORIES[index]}" | base64 -w 0)" \
                "$saved_kind" "$saved_id" >> "$order_temp" || {
                rm -f -- "$temporary" "$override_temp" "$order_temp"; exec {lock_fd}>&-
                report_prompt_error "Could not update prompt ordering."
                return 1
            }
        done
    fi

    if [[ "$kind" == custom ]]; then
        if [[ -s "$temporary" ]]; then
            mv -f -- "$temporary" "$CUSTOM_PROMPT_DB" || { rm -f -- "$temporary" "$order_temp"; exec {lock_fd}>&-; report_prompt_error "Could not save prompt deletion."; return 1; }
        else
            rm -f -- "$temporary" "$CUSTOM_PROMPT_DB" || { exec {lock_fd}>&-; report_prompt_error "Could not save prompt deletion."; return 1; }
        fi
    else
        if ! mv -f -- "$temporary" "$BUILTIN_PROMPT_DB"; then
            rm -f -- "$temporary" "$override_temp" "$order_temp"; exec {lock_fd}>&-
            report_prompt_error "Could not save prompt deletion."
            return 1
        fi
        if [[ -s "$override_temp" ]]; then
            mv -f -- "$override_temp" "$BUILTIN_OVERRIDE_DB" || {
                rm -f -- "$override_temp" "$order_temp"; exec {lock_fd}>&-
                report_prompt_error "Could not remove the deleted built-in override."
                return 1
            }
        else
            rm -f -- "$override_temp" "$BUILTIN_OVERRIDE_DB" || {
                exec {lock_fd}>&-; report_prompt_error "Could not remove the deleted built-in override."; return 1;
            }
        fi
    fi
    if [[ -n "$order_temp" ]]; then
        if [[ -s "$order_temp" ]]; then
            mv -f -- "$order_temp" "$PROMPT_ORDER_DB" || { exec {lock_fd}>&-; report_prompt_error "Could not save prompt ordering."; return 1; }
        else
            rm -f -- "$order_temp" "$PROMPT_ORDER_DB" || { exec {lock_fd}>&-; report_prompt_error "Could not save prompt ordering."; return 1; }
        fi
    fi
    load_custom_prompts && list_prompt_categories && save_category_order '' '' '' || {
        exec {lock_fd}>&-
        return 1
    }
    exec {lock_fd}>&-
    return 0
}

apply_builtin_prompt_override() {
    local prompt_id="$1" index id category64 name64 targets target_source references reference_source body64
    local requires_user_input input_prompt_label64 input_placeholder64 input_placement
    local target_placement source_placement
    local active_id active=0
    local default_category default_name default_targets default_target_source default_references default_reference_source default_body
    PROMPT_DEF_OVERRIDDEN=No
    default_category="$PROMPT_DEF_DEFAULT_CATEGORY"; default_name="$PROMPT_DEF_DEFAULT_NAME"
    default_targets="$PROMPT_DEF_DEFAULT_TARGETS"; default_target_source="$PROMPT_DEF_DEFAULT_TARGET_SOURCE"
    default_references="$PROMPT_DEF_DEFAULT_REFERENCES"; default_reference_source="$PROMPT_DEF_DEFAULT_REFERENCE_SOURCE"
    default_body="$PROMPT_DEF_DEFAULT_BODY"
    local default_requires_user_input="$PROMPT_DEF_DEFAULT_REQUIRES_USER_INPUT"
    local default_input_prompt_label="$PROMPT_DEF_DEFAULT_INPUT_PROMPT_LABEL"
    local default_input_placeholder="$PROMPT_DEF_DEFAULT_INPUT_PLACEHOLDER"
    local default_input_placement="$PROMPT_DEF_DEFAULT_INPUT_PLACEMENT"
    local default_target_placement="$PROMPT_DEF_DEFAULT_TARGET_PLACEMENT"
    local default_source_placement="$PROMPT_DEF_DEFAULT_SOURCE_PLACEMENT"
    for active_id in "${BUILTIN_ACTIVE_IDS[@]}"; do
        [[ "$active_id" == "$prompt_id" ]] && active=1 && break
    done
    ((active)) || { report_prompt_error "The built-in prompt no longer exists."; return 1; }
    for index in "${!BUILTIN_OVERRIDE_IDS[@]}"; do
        [[ "${BUILTIN_OVERRIDE_IDS[index]}" == "$prompt_id" ]] || continue
        IFS=$'\t' read -r id category64 name64 PROMPT_DEF_TARGETS PROMPT_DEF_TARGET_SOURCE \
            PROMPT_DEF_REFERENCES PROMPT_DEF_REFERENCE_SOURCE PROMPT_DEF_BODY \
            requires_user_input input_prompt_label64 input_placeholder64 input_placement \
            target_placement source_placement <<< "${BUILTIN_OVERRIDE_RECORDS[index]}"
        PROMPT_DEF_CATEGORY=$(printf '%s' "$category64" | base64 -d) || return 1
        # The old numeric prefixes were part of persisted override categories.
        # Carry an override that still names its built-in's old default along
        # with that built-in after the category renumbering.
        case "$PROMPT_DEF_CATEGORY:$PROMPT_DEF_DEFAULT_CATEGORY" in
            '1. AGENTS.md:2. AGENTS.md') PROMPT_DEF_CATEGORY="$AGENTS_PROMPTS_ACTION" ;;
            '2. FILEPATH.md:3. FILEPATH.md') PROMPT_DEF_CATEGORY="$FILEPATH_PROMPTS_ACTION" ;;
            '3. STATE.md:4. STATE.md') PROMPT_DEF_CATEGORY="$STATE_PROMPTS_ACTION" ;;
            '4. AGENT_REPORT.md:5. AGENT_REPORT.md') PROMPT_DEF_CATEGORY="$AGENT_REPORT_PROMPTS_ACTION" ;;
            '5. TASK_PLAN.md:6. TASK_PLAN.md') PROMPT_DEF_CATEGORY="$TASK_PLAN_PROMPTS_ACTION" ;;
            '6. Markdown:7. Markdown') PROMPT_DEF_CATEGORY="$MARKDOWN_PROMPTS_ACTION" ;;
            '7. C++:8. C++') PROMPT_DEF_CATEGORY="$CPP_PROMPTS_ACTION" ;;
            '8. CFD:9. CFD') PROMPT_DEF_CATEGORY="$CFD_PROMPTS_ACTION" ;;
            '9. File Operations:10. File Operations') PROMPT_DEF_CATEGORY="$FILE_OPERATIONS_PROMPTS_ACTION" ;;
            '10. Theory Guide Sections:11. Theory Guide Sections') PROMPT_DEF_CATEGORY="$THEORY_GUIDE_PROMPTS_ACTION" ;;
        esac
        PROMPT_DEF_NAME=$(printf '%s' "$name64" | base64 -d) || return 1
        PROMPT_DEF_BODY=$(decode_prompt_body "$PROMPT_DEF_BODY" && printf '\034') || return 1
        PROMPT_DEF_BODY="${PROMPT_DEF_BODY%$'\034'}"
        PROMPT_DEF_REQUIRES_USER_INPUT="${requires_user_input:-No}"
        PROMPT_DEF_INPUT_PROMPT_LABEL=$(printf '%s' "${input_prompt_label64:-$(printf '%s' "$PROMPT_INPUT_LABEL_DEFAULT" | base64 -w 0)}" | base64 -d) || return 1
        PROMPT_DEF_INPUT_PLACEHOLDER=$(printf '%s' "${input_placeholder64:-$(printf '%s' "$PROMPT_INPUT_PLACEHOLDER_DEFAULT" | base64 -w 0)}" | base64 -d) || return 1
        PROMPT_DEF_INPUT_PLACEMENT="${input_placement:-$PROMPT_INPUT_PLACEMENT_DEFAULT}"
        PROMPT_DEF_TARGET_PLACEMENT="${target_placement:-$PROMPT_REFERENCE_PLACEMENT_DEFAULT}"
        PROMPT_DEF_SOURCE_PLACEMENT="${source_placement:-$PROMPT_REFERENCE_PLACEMENT_DEFAULT}"
        [[ "$PROMPT_DEF_CATEGORY" == "$default_category" && "$PROMPT_DEF_NAME" == "$default_name" &&
            "$PROMPT_DEF_TARGETS" == "$default_targets" && "$PROMPT_DEF_TARGET_SOURCE" == "$default_target_source" &&
            "$PROMPT_DEF_REFERENCES" == "$default_references" && "$PROMPT_DEF_REFERENCE_SOURCE" == "$default_reference_source" &&
            "$PROMPT_DEF_BODY" == "$default_body" &&
            "$PROMPT_DEF_REQUIRES_USER_INPUT" == "$default_requires_user_input" &&
            "$PROMPT_DEF_INPUT_PROMPT_LABEL" == "$default_input_prompt_label" &&
            "$PROMPT_DEF_INPUT_PLACEHOLDER" == "$default_input_placeholder" &&
            "$PROMPT_DEF_INPUT_PLACEMENT" == "$default_input_placement" &&
            "$PROMPT_DEF_TARGET_PLACEMENT" == "$default_target_placement" &&
            "$PROMPT_DEF_SOURCE_PLACEMENT" == "$default_source_placement" ]] || PROMPT_DEF_OVERRIDDEN=Yes
        return 0
    done
    return 0
}

load_prompt_order() {
    local category64 kind id extra category index
    PROMPT_ORDER_CATEGORIES=(); PROMPT_ORDER_KINDS=(); PROMPT_ORDER_IDS=()
    custom_prompt_storage || return 1
    [[ -f "$PROMPT_ORDER_DB" ]] || return 0
    while IFS=$'\t' read -r category64 kind id extra; do
        [[ -n "$category64" && -n "$kind" && -n "$id" && -z "$extra" ]] || {
            report_prompt_error "Invalid saved prompt ordering record."
            return 1
        }
        category=$(printf '%s' "$category64" | base64 -d 2>/dev/null) || {
            report_prompt_error "Invalid saved prompt ordering category."
            return 1
        }
        [[ -n "$category" && ( "$kind" == custom || "$kind" == builtin ) &&
            "$id" != *[$'\t\n\r']* ]] || {
            report_prompt_error "Invalid saved prompt ordering identity."
            return 1
        }
        for index in "${!PROMPT_ORDER_IDS[@]}"; do
            if [[ "${PROMPT_ORDER_CATEGORIES[index]}" == "$category" &&
                "${PROMPT_ORDER_KINDS[index]}" == "$kind" &&
                "${PROMPT_ORDER_IDS[index]}" == "$id" ]]; then
                report_prompt_error "Duplicate saved prompt ordering identity."
                return 1
            fi
        done
        PROMPT_ORDER_CATEGORIES+=("$category")
        PROMPT_ORDER_KINDS+=("$kind")
        PROMPT_ORDER_IDS+=("$id")
    done < "$PROMPT_ORDER_DB"
}

collect_prompt_order_candidates() {
    local category="$1" prompt_id index order_index candidate_index used_index found
    local -a ordered_kinds=() ordered_ids=() ordered_names=() ordered_actions=() ordered_overridden=()
    local -a used=()
    PROMPT_ORDER_CANDIDATE_KINDS=(); PROMPT_ORDER_CANDIDATE_IDS=()
    PROMPT_ORDER_CANDIDATE_NAMES=(); PROMPT_ORDER_CANDIDATE_ACTIONS=()
    PROMPT_ORDER_CANDIDATE_OVERRIDDEN=()
    load_custom_prompts || return 1
    load_builtin_prompt_overrides || return 1
    while IFS= read -r prompt_id; do
        builtin_prompt_category "$prompt_id" || continue
        [[ "$PROMPT_CATEGORY_RESULT" == "$category" ]] || continue
        builtin_prompt_definition "$prompt_id" || continue
        apply_builtin_prompt_override "$prompt_id" || continue
        PROMPT_ORDER_CANDIDATE_KINDS+=(builtin)
        PROMPT_ORDER_CANDIDATE_IDS+=("$prompt_id")
        PROMPT_ORDER_CANDIDATE_NAMES+=("$PROMPT_DEF_NAME")
        PROMPT_ORDER_CANDIDATE_ACTIONS+=("$PROMPT_DEF_DEFAULT_NAME")
        PROMPT_ORDER_CANDIDATE_OVERRIDDEN+=("$PROMPT_DEF_OVERRIDDEN")
    done < <(builtin_active_prompt_ids)
    for index in "${!CUSTOM_IDS[@]}"; do
        [[ "${CUSTOM_CATEGORIES[index]}" == "$category" ]] || continue
        PROMPT_ORDER_CANDIDATE_KINDS+=(custom)
        PROMPT_ORDER_CANDIDATE_IDS+=("${CUSTOM_IDS[index]}")
        PROMPT_ORDER_CANDIDATE_NAMES+=("${CUSTOM_NAMES[index]}")
        PROMPT_ORDER_CANDIDATE_ACTIONS+=("")
        PROMPT_ORDER_CANDIDATE_OVERRIDDEN+=(No)
    done
    load_prompt_order || return 1
    for order_index in "${!PROMPT_ORDER_IDS[@]}"; do
        [[ "${PROMPT_ORDER_CATEGORIES[order_index]}" == "$category" ]] || continue
        for candidate_index in "${!PROMPT_ORDER_CANDIDATE_IDS[@]}"; do
            [[ "${PROMPT_ORDER_CANDIDATE_KINDS[candidate_index]}" == "${PROMPT_ORDER_KINDS[order_index]}" &&
                "${PROMPT_ORDER_CANDIDATE_IDS[candidate_index]}" == "${PROMPT_ORDER_IDS[order_index]}" ]] || continue
            found=0
            for used_index in "${used[@]}"; do [[ "$used_index" == "$candidate_index" ]] && found=1 && break; done
            ((found)) && break
            used+=("$candidate_index")
            ordered_kinds+=("${PROMPT_ORDER_CANDIDATE_KINDS[candidate_index]}")
            ordered_ids+=("${PROMPT_ORDER_CANDIDATE_IDS[candidate_index]}")
            ordered_names+=("${PROMPT_ORDER_CANDIDATE_NAMES[candidate_index]}")
            ordered_actions+=("${PROMPT_ORDER_CANDIDATE_ACTIONS[candidate_index]}")
            ordered_overridden+=("${PROMPT_ORDER_CANDIDATE_OVERRIDDEN[candidate_index]}")
            break
        done
    done
    for candidate_index in "${!PROMPT_ORDER_CANDIDATE_IDS[@]}"; do
        found=0
        for used_index in "${used[@]}"; do [[ "$used_index" == "$candidate_index" ]] && found=1 && break; done
        ((found)) && continue
        ordered_kinds+=("${PROMPT_ORDER_CANDIDATE_KINDS[candidate_index]}")
        ordered_ids+=("${PROMPT_ORDER_CANDIDATE_IDS[candidate_index]}")
        ordered_names+=("${PROMPT_ORDER_CANDIDATE_NAMES[candidate_index]}")
        ordered_actions+=("${PROMPT_ORDER_CANDIDATE_ACTIONS[candidate_index]}")
        ordered_overridden+=("${PROMPT_ORDER_CANDIDATE_OVERRIDDEN[candidate_index]}")
    done
    PROMPT_ORDER_CANDIDATE_KINDS=("${ordered_kinds[@]}")
    PROMPT_ORDER_CANDIDATE_IDS=("${ordered_ids[@]}")
    PROMPT_ORDER_CANDIDATE_NAMES=("${ordered_names[@]}")
    PROMPT_ORDER_CANDIDATE_ACTIONS=("${ordered_actions[@]}")
    PROMPT_ORDER_CANDIDATE_OVERRIDDEN=("${ordered_overridden[@]}")
}

save_prompt_order() {
    local prompt_kind="$1" prompt_id="$2" category="$3" mode="$4" requested_position="$5"
    local category64 index order_index saved_kind saved_id extra temporary insertion_position count
    local current_kind current_id current_category current_category64
    local -a peer_kinds=() peer_ids=() ordered_kinds=() ordered_ids=()
    custom_prompt_storage || return 1
    collect_prompt_order_candidates "$category" || return 1
    for index in "${!PROMPT_ORDER_CANDIDATE_IDS[@]}"; do
        current_kind="${PROMPT_ORDER_CANDIDATE_KINDS[index]}"
        current_id="${PROMPT_ORDER_CANDIDATE_IDS[index]}"
        [[ "$current_kind" == "$prompt_kind" && "$current_id" == "$prompt_id" ]] && continue
        peer_kinds+=("$current_kind")
        peer_ids+=("$current_id")
    done
    count=${#peer_ids[@]}
    case "$mode" in
        First) insertion_position=1 ;;
        Last) insertion_position=$((count + 1)) ;;
        Position)
            [[ "$requested_position" =~ ^[0-9]+$ ]] || {
                report_prompt_error "Invalid prompt position."
                return 1
            }
            insertion_position=$requested_position
            ((insertion_position < 1)) && insertion_position=1
            ((insertion_position > count + 1)) && insertion_position=$((count + 1))
            ;;
        *) report_prompt_error "Invalid prompt ordering choice."; return 1 ;;
    esac
    for ((index = 1; index <= count + 1; index++)); do
        if ((index == insertion_position)); then
            ordered_kinds+=("$prompt_kind")
            ordered_ids+=("$prompt_id")
        fi
        if ((index <= count)); then
            ordered_kinds+=("${peer_kinds[index - 1]}")
            ordered_ids+=("${peer_ids[index - 1]}")
        fi
    done
    category64=$(printf '%s' "$category" | base64 -w 0) || return 1
    temporary=$(mktemp "$CUSTOM_PROMPT_DIR/.prompt-order.XXXXXXXXXXXX") || {
        report_prompt_error "Could not create temporary prompt ordering file."
        return 1
    }
    if [[ -f "$PROMPT_ORDER_DB" ]]; then
        while IFS=$'\t' read -r current_category64 saved_kind saved_id extra; do
            current_category=$(printf '%s' "$current_category64" | base64 -d 2>/dev/null) || {
                rm -f -- "$temporary"
                report_prompt_error "Invalid saved prompt ordering category."
                return 1
            }
            if [[ "$current_category" == "$category" ||
                ( "$saved_kind" == "$prompt_kind" && "$saved_id" == "$prompt_id" ) ]]; then
                continue
            fi
            printf '%s\t%s\t%s\n' "$current_category64" "$saved_kind" "$saved_id" >> "$temporary" || {
                rm -f -- "$temporary"
                report_prompt_error "Could not preserve other prompt ordering."
                return 1
            }
        done < "$PROMPT_ORDER_DB"
    fi
    for index in "${!ordered_ids[@]}"; do
        printf '%s\t%s\t%s\n' "$category64" "${ordered_kinds[index]}" "${ordered_ids[index]}" >> "$temporary" || {
            rm -f -- "$temporary"
            report_prompt_error "Could not write prompt ordering."
            return 1
        }
    done
    if mv -f -- "$temporary" "$PROMPT_ORDER_DB"; then
        return 0
    fi
    rm -f -- "$temporary"
    report_prompt_error "Could not save prompt ordering."
    return 1
}

load_category_order() {
    local category64 category index
    CATEGORY_ORDER_NAMES=()
    custom_prompt_storage || return 1
    [[ -f "$CATEGORY_ORDER_DB" ]] || return 0
    while IFS= read -r category64 || [[ -n "$category64" ]]; do
        [[ -n "$category64" ]] || {
            report_prompt_error "Invalid saved category ordering record."
            return 1
        }
        category=$(printf '%s' "$category64" | base64 -d 2>/dev/null) || {
            report_prompt_error "Invalid saved category ordering name."
            return 1
        }
        [[ -n "$(trim_input "$category")" && "$category" != *[[:cntrl:]]* ]] || {
            report_prompt_error "Invalid saved category ordering name."
            return 1
        }
        for index in "${!CATEGORY_ORDER_NAMES[@]}"; do
            [[ "${CATEGORY_ORDER_NAMES[index]}" == "$category" ]] || continue
            report_prompt_error "Duplicate saved category ordering name."
            return 1
        done
        CATEGORY_ORDER_NAMES+=("$category")
    done < "$CATEGORY_ORDER_DB"
}

apply_saved_category_order() {
    local category saved_index current_index found
    local -a ordered=() used=()
    load_category_order || return 1
    for category in "${CATEGORY_ORDER_NAMES[@]}"; do
        found=0
        for current_index in "${!PROMPT_CATEGORIES[@]}"; do
            [[ "${PROMPT_CATEGORIES[current_index]}" == "$category" ]] || continue
            ordered+=("$category")
            used+=("$current_index")
            found=1
            break
        done
        ((found)) || continue
    done
    for current_index in "${!PROMPT_CATEGORIES[@]}"; do
        found=0
        for saved_index in "${used[@]}"; do
            [[ "$saved_index" == "$current_index" ]] && found=1 && break
        done
        ((found)) || ordered+=("${PROMPT_CATEGORIES[current_index]}")
    done
    PROMPT_CATEGORIES=("${ordered[@]}")
}

save_category_order() {
    local category="$1" mode="$2" requested_position="$3"
    local current index insertion_position count temporary found=0
    local -a peers=() ordered=()
    custom_prompt_storage || return 1
    if [[ -n "$category" ]]; then
        for current in "${PROMPT_CATEGORIES[@]}"; do
            if [[ "$current" == "$category" ]]; then
                found=1
                continue
            fi
            peers+=("$current")
        done
        count=${#PROMPT_CATEGORIES[@]}
        ((found)) || { report_prompt_error "The category no longer exists."; return 1; }
        case "$mode" in
            First) insertion_position=1 ;;
            Last) insertion_position=$count ;;
            Position)
                [[ "$requested_position" =~ ^[0-9]+$ ]] || {
                    report_prompt_error "Invalid category position."
                    return 1
                }
                insertion_position=$requested_position
                ((insertion_position < 1)) && insertion_position=1
                ((insertion_position > count)) && insertion_position=$count
                ;;
            *) report_prompt_error "Invalid category ordering choice."; return 1 ;;
        esac
        for ((index = 1; index <= count; index++)); do
            if ((index == insertion_position)); then ordered+=("$category"); fi
            if ((index <= ${#peers[@]})); then ordered+=("${peers[index - 1]}"); fi
        done
    else
        ordered=("${PROMPT_CATEGORIES[@]}")
    fi
    temporary=$(mktemp "$CUSTOM_PROMPT_DIR/.category-order.XXXXXXXXXXXX") || {
        report_prompt_error "Could not create temporary category ordering file."
        return 1
    }
    for category in "${ordered[@]}"; do
        printf '%s\n' "$(printf '%s' "$category" | base64 -w 0)" >> "$temporary" || {
            rm -f -- "$temporary"
            report_prompt_error "Could not write category ordering."
            return 1
        }
    done
    if [[ -s "$temporary" ]]; then
        if mv -f -- "$temporary" "$CATEGORY_ORDER_DB"; then return 0; fi
    elif rm -f -- "$CATEGORY_ORDER_DB" "$temporary"; then
        return 0
    fi
    rm -f -- "$temporary"
    report_prompt_error "Could not save category ordering."
    return 1
}

append_prompt_edit_record_fields() {
    PROMPT_EDIT_RECORD_FIELDS+=("$@")
}

save_prompt_edit() {
    local kind="$1" id="$2" category64="$3" name64="$4" targets="$5" target_source="$6"
    local references="$7" reference_source="$8" body64="$9" disposition="${10}"
    local order_mode="${11}" order_position="${12}"
    local requires_user_input="${13:-No}" input_prompt_label64="${14:-}" input_placeholder64="${15:-}"
    local input_placement="${16:-$PROMPT_INPUT_PLACEMENT_DEFAULT}"
    local target_placement="${17:-$PROMPT_REFERENCE_PLACEMENT_DEFAULT}"
    local source_placement="${18:-$PROMPT_REFERENCE_PLACEMENT_DEFAULT}"
    local category name body input_prompt_label input_placeholder record existing_id temporary lock_fd index
    category=$(printf '%s' "$category64" | base64 -d 2>/dev/null) || { report_prompt_error "Invalid prompt category encoding."; return 1; }
    name=$(printf '%s' "$name64" | base64 -d 2>/dev/null) || { report_prompt_error "Invalid prompt name encoding."; return 1; }
    if [[ "$name" =~ ^[0-9]+[.][[:space:]]*(.*)$ ]]; then
        name="${BASH_REMATCH[1]}"
        name64=$(printf '%s' "$name" | base64 -w 0) || { report_prompt_error "Could not encode prompt name."; return 1; }
    fi
    body=$(decode_prompt_body "$body64" 2>/dev/null) || { report_prompt_error "Invalid prompt body encoding."; return 1; }
    [[ -n "$input_prompt_label64" ]] ||
        input_prompt_label64=$(printf '%s' "$PROMPT_INPUT_LABEL_DEFAULT" | base64 -w 0)
    [[ -n "$input_placeholder64" ]] ||
        input_placeholder64=$(printf '%s' "$PROMPT_INPUT_PLACEHOLDER_DEFAULT" | base64 -w 0)
    input_prompt_label=$(printf '%s' "$input_prompt_label64" | base64 -d 2>/dev/null) || {
        report_prompt_error "Invalid input prompt label encoding."
        return 1
    }
    input_placeholder=$(printf '%s' "$input_placeholder64" | base64 -d 2>/dev/null) || {
        report_prompt_error "Invalid input placeholder encoding."
        return 1
    }
    if [[ "$requires_user_input" == Yes ]]; then
        [[ -n "$input_prompt_label" ]] || input_prompt_label="$PROMPT_INPUT_LABEL_DEFAULT"
        [[ -n "$input_placeholder" ]] || input_placeholder="$PROMPT_INPUT_PLACEHOLDER_DEFAULT"
        [[ "$input_prompt_label" != *[[:cntrl:]]* && "$input_placeholder" != *[[:cntrl:]]* ]] || {
            report_prompt_error "Input prompt labels and placeholders must be single-line values."
            return 1
        }
        input_prompt_label64=$(printf '%s' "$input_prompt_label" | base64 -w 0)
        input_placeholder64=$(printf '%s' "$input_placeholder" | base64 -w 0)
    elif [[ "$requires_user_input" != No ]]; then
        report_prompt_error "Invalid runtime input setting."
        return 1
    fi
    [[ "$input_placement" == bottom || "$input_placement" == top ]] || {
        report_prompt_error "Invalid runtime input fallback placement."
        return 1
    }
    [[ "$target_placement" == bottom || "$target_placement" == top ]] || {
        report_prompt_error "Invalid target-reference fallback placement."
        return 1
    }
    [[ "$source_placement" == bottom || "$source_placement" == top ]] || {
        report_prompt_error "Invalid source-reference fallback placement."
        return 1
    }
    [[ -n "$(trim_input "$category")" && -n "$(trim_input "$name")" && "$category$name" != *[[:cntrl:]]* ]] || {
        report_prompt_error "Prompt Name and Category must be non-empty single-line values."
        return 1
    }
    case "$targets:$target_source" in Yes:FILEPATH.md|Yes:Theory_Guide_Sections.md|Yes:Both|No:-) ;; *) report_prompt_error "Invalid target settings."; return 1 ;; esac
    case "$references:$reference_source" in Yes:FILEPATH.md|Yes:Theory_Guide_Sections.md|Yes:Both|No:-) ;; *) report_prompt_error "Invalid reference settings."; return 1 ;; esac
    [[ "$disposition" == Save || ( "$kind" == builtin && "$disposition" == Reset ) ]] || {
        report_prompt_error "Invalid prompt edit operation."
        return 1
    }
    [[ "$order_mode" == First || "$order_mode" == Last || "$order_mode" == Position ]] || {
        report_prompt_error "Invalid prompt ordering choice."
        return 1
    }
    custom_prompt_storage || return 1
    (umask 077; mkdir -p -- "$CUSTOM_PROMPT_DIR") || { report_prompt_error "Could not create prompt configuration directory."; return 1; }
    exec {lock_fd}>"$CUSTOM_PROMPT_DIR/.lock" || { report_prompt_error "Could not lock prompt storage."; return 1; }
    flock -x "$lock_fd" || { exec {lock_fd}>&-; report_prompt_error "Could not lock prompt storage."; return 1; }
    temporary=$(mktemp "$CUSTOM_PROMPT_DIR/.prompt-edit.XXXXXXXXXXXX") || {
        exec {lock_fd}>&-
        report_prompt_error "Could not create temporary prompt record."
        return 1
    }

    if [[ "$kind" == custom ]]; then
        load_custom_prompts || { rm -f -- "$temporary"; exec {lock_fd}>&-; return 1; }
        local found_custom=0
        for index in "${!CUSTOM_IDS[@]}"; do
            [[ "${CUSTOM_IDS[index]}" == "$id" ]] && found_custom=1 && break
        done
        ((found_custom)) || {
            rm -f -- "$temporary"; exec {lock_fd}>&-
            report_prompt_error "The custom prompt no longer exists."
            return 1
        }
        record="$id"$'\t'"$category64"$'\t'"$name64"$'\t'"$targets"$'\t'"$target_source"$'\t'"$references"$'\t'"$reference_source"$'\t'"$body64"$'\t'"$requires_user_input"$'\t'"$input_prompt_label64"$'\t'"$input_placeholder64"$'\t'"$input_placement"$'\t'"$target_placement"$'\t'"$source_placement"
        while IFS= read -r existing_record || [[ -n "$existing_record" ]]; do
            [[ -n "$existing_record" ]] || continue
            IFS=$'\t' read -r existing_id _ <<< "$existing_record"
            [[ "$existing_id" == "$id" ]] && continue
            printf '%s\n' "$existing_record" >> "$temporary" || {
                rm -f -- "$temporary"; exec {lock_fd}>&-
                report_prompt_error "Could not preserve existing custom prompts."
                return 1
            }
        done <<< "$CUSTOM_PROMPT_CACHE_CONTENTS"
        printf '%s\n' "$record" >> "$temporary" || {
            rm -f -- "$temporary"; exec {lock_fd}>&-; report_prompt_error "Could not write custom prompt."; return 1;
        }
        if mv -f -- "$temporary" "$CUSTOM_PROMPT_DB"; then
            if ! save_prompt_order "$kind" "$id" "$category" "$order_mode" "$order_position"; then
                exec {lock_fd}>&-
                return 1
            fi
            exec {lock_fd}>&-
            return 0
        fi
    elif [[ "$kind" == builtin ]]; then
        load_builtin_prompt_overrides || { rm -f -- "$temporary"; exec {lock_fd}>&-; return 1; }
        local found_builtin=0 active_id existing_record
        for active_id in "${BUILTIN_ACTIVE_IDS[@]}"; do
            [[ "$active_id" == "$id" ]] && found_builtin=1 && break
        done
        ((found_builtin)) || { rm -f -- "$temporary"; exec {lock_fd}>&-; report_prompt_error "The built-in prompt no longer exists."; return 1; }
        for existing_record in "${BUILTIN_OVERRIDE_RECORDS[@]}"; do
            IFS=$'\t' read -r existing_id _ <<< "$existing_record"
            [[ "$existing_id" == "$id" ]] && continue
            printf '%s\n' "$existing_record" >> "$temporary" || {
                rm -f -- "$temporary"; exec {lock_fd}>&-
                report_prompt_error "Could not preserve existing built-in overrides."
                return 1
            }
        done
        if [[ "$disposition" == Save ]]; then
            record="$id"$'\t'"$category64"$'\t'"$name64"$'\t'"$targets"$'\t'"$target_source"$'\t'"$references"$'\t'"$reference_source"$'\t'"$body64"$'\t'"$requires_user_input"$'\t'"$input_prompt_label64"$'\t'"$input_placeholder64"$'\t'"$input_placement"$'\t'"$target_placement"$'\t'"$source_placement"
            printf '%s\n' "$record" >> "$temporary" || {
                rm -f -- "$temporary"; exec {lock_fd}>&-; report_prompt_error "Could not write built-in prompt override."; return 1;
            }
        fi
        if [[ -s "$temporary" ]]; then
            if ! mv -f -- "$temporary" "$BUILTIN_OVERRIDE_DB"; then
                rm -f -- "$temporary"; exec {lock_fd}>&-; report_prompt_error "Could not save built-in prompt changes."; return 1
            fi
        else
            rm -f -- "$temporary" "$BUILTIN_OVERRIDE_DB" || {
                exec {lock_fd}>&-; report_prompt_error "Could not reset built-in prompt defaults."; return 1;
            }
        fi
        if ! save_prompt_order "$kind" "$id" "$category" "$order_mode" "$order_position"; then
            exec {lock_fd}>&-
            return 1
        fi
        exec {lock_fd}>&-
        return 0
    else
        rm -f -- "$temporary"
        exec {lock_fd}>&-
        report_prompt_error "Unknown prompt record type."
        return 1
    fi

    rm -f -- "$temporary"
    exec {lock_fd}>&-
    report_prompt_error "Could not save prompt changes."
    return 1
}

clean_category_name() {
    local category="$1" reserved_prefix=""
    if [[ "$category" == 'Custom — '* ]]; then
        reserved_prefix='Custom — '
        category="${category#Custom — }"
    fi
    if [[ "$category" =~ ^[0-9]+\.[[:space:]]*(.*)$ ]]; then
        category="${BASH_REMATCH[1]}"
    fi
    printf '%s%s' "$reserved_prefix" "$category"
}

list_prompt_categories() {
    load_builtin_prompt_overrides || return 1
    PROMPT_CATEGORIES=()
    PROMPT_CATEGORY_CUSTOM_COUNTS=()
    PROMPT_CATEGORY_BUILTIN_COUNTS=()
    local category existing found prompt_id
    local -a standard_categories=("$GIT_PROMPTS_ACTION" "$AGENTS_PROMPTS_ACTION" "$FILEPATH_PROMPTS_ACTION" \
        "$STATE_PROMPTS_ACTION" "$AGENT_REPORT_PROMPTS_ACTION" "$TASK_PLAN_PROMPTS_ACTION" \
        "$MARKDOWN_PROMPTS_ACTION" "$CPP_PROMPTS_ACTION" "$CFD_PROMPTS_ACTION" \
        "$FILE_OPERATIONS_PROMPTS_ACTION" "$THEORY_GUIDE_PROMPTS_ACTION")
    local -a active_builtin_categories=()
    while IFS= read -r prompt_id; do
        builtin_prompt_category "$prompt_id" || continue
        category="$PROMPT_CATEGORY_RESULT"
        PROMPT_CATEGORY_BUILTIN_COUNTS["$category"]=$((
            ${PROMPT_CATEGORY_BUILTIN_COUNTS["$category"]:-0} + 1))
        found=0
        for existing in "${active_builtin_categories[@]}"; do [[ "$category" == "$existing" ]] && found=1 && break; done
        ((found)) || active_builtin_categories+=("$category")
    done < <(builtin_active_prompt_ids)

    for category in "${CUSTOM_CATEGORIES[@]}"; do
        PROMPT_CATEGORY_CUSTOM_COUNTS["$category"]=$((
            ${PROMPT_CATEGORY_CUSTOM_COUNTS["$category"]:-0} + 1))
    done

    for category in "${standard_categories[@]}"; do
        for existing in "${active_builtin_categories[@]}"; do
            if [[ "$category" == "$existing" ]]; then
                PROMPT_CATEGORIES+=("$category")
                break
            fi
        done
    done
    for category in "${CUSTOM_CATEGORIES[@]}"; do
        found=0
        for existing in "${PROMPT_CATEGORIES[@]}"; do [[ "$category" == "$existing" ]] && found=1 && break; done
        ((found)) || PROMPT_CATEGORIES+=("$category")
    done
    for category in "${active_builtin_categories[@]}"; do
        found=0
        for existing in "${PROMPT_CATEGORIES[@]}"; do [[ "$category" == "$existing" ]] && found=1 && break; done
        ((found)) || PROMPT_CATEGORIES+=("$category")
    done
    apply_saved_category_order || return 1
}

rename_prompt_category() {
    local old_category="$1" new_category="$2" mode="$3" requested_position="$4"
    local index record id category64 name64 targets target_source references reference_source body64
    local requires_user_input input_prompt_label64 input_placeholder64 input_placement
    local target_placement source_placement
    local existing category existing_id line temporary lock_fd new_category64 encoded_body
    local existing_clean new_category_clean
    local custom_temp="" builtin_temp="" order_temp="" found=0 changed_id changed
    local -a changed_builtin_ids=()
    custom_prompt_storage || return 1
    if [[ "$new_category" =~ ^[0-9]+\.[[:space:]]*(.*)$ ]]; then
        new_category="${BASH_REMATCH[1]}"
    fi
    [[ -n "$(trim_input "$new_category")" && "$new_category" != *[[:cntrl:]]* ]] || {
        report_prompt_error "Category Name must be a non-empty single-line value."
        return 1
    }
    if [[ "${new_category,,}" == 'add prompt' ]]; then
        report_prompt_error "That category name is reserved for a Prompts action."
        return 1
    fi
    [[ "$mode" == First || "$mode" == Last || "$mode" == Position ]] || {
        report_prompt_error "Invalid category ordering choice."
        return 1
    }
    new_category64=$(printf '%s' "$new_category" | base64 -w 0) || return 1
    new_category_clean=$(clean_category_name "$new_category")
    (umask 077; mkdir -p -- "$CUSTOM_PROMPT_DIR") || { report_prompt_error "Could not create prompt configuration directory."; return 1; }
    exec {lock_fd}>"$CUSTOM_PROMPT_DIR/.lock" || { report_prompt_error "Could not lock prompt storage."; return 1; }
    flock -x "$lock_fd" || { exec {lock_fd}>&-; report_prompt_error "Could not lock prompt storage."; return 1; }
    load_custom_prompts && load_builtin_prompt_overrides &&
        list_prompt_categories || { exec {lock_fd}>&-; return 1; }
    for existing in "${PROMPT_CATEGORIES[@]}"; do
        [[ "$existing" == "$old_category" ]] && found=1
        existing_clean=$(clean_category_name "$existing")
        if [[ "$existing" != "$old_category" && "${existing_clean,,}" == "${new_category_clean,,}" ]]; then
            exec {lock_fd}>&-
            report_prompt_error "A category with that name already exists."
            return 1
        fi
    done
    ((found)) || { exec {lock_fd}>&-; report_prompt_error "The category no longer exists."; return 1; }

    if [[ -f "$CUSTOM_PROMPT_DB" ]]; then
        custom_temp=$(mktemp "$CUSTOM_PROMPT_DIR/.category-custom.XXXXXXXXXXXX") || {
            exec {lock_fd}>&-; report_prompt_error "Could not create temporary category records."; return 1;
        }
        for index in "${!CUSTOM_RECORDS[@]}"; do
            record="${CUSTOM_RECORDS[index]}"
            IFS=$'\t' read -r id category64 name64 targets target_source references reference_source body64 \
                requires_user_input input_prompt_label64 input_placeholder64 input_placement \
                target_placement source_placement <<< "$record"
            if [[ "${CUSTOM_CATEGORIES[index]}" == "$old_category" ]]; then
                changed=1
                printf '%s\t%s\t%s\t%s\t%s\t%s\t%s\t%s\t%s\t%s\t%s\t%s\t%s\t%s\n' \
                    "$id" "$new_category64" "$name64" "$targets" "$target_source" \
                    "$references" "$reference_source" "$body64" "$requires_user_input" \
                    "$input_prompt_label64" "$input_placeholder64" "$input_placement" \
                    "${target_placement:-$PROMPT_REFERENCE_PLACEMENT_DEFAULT}" \
                    "${source_placement:-$PROMPT_REFERENCE_PLACEMENT_DEFAULT}" >> "$custom_temp" || {
                    rm -f -- "$custom_temp"; exec {lock_fd}>&-
                    report_prompt_error "Could not write renamed custom prompts."; return 1;
                }
            else
                printf '%s\n' "$record" >> "$custom_temp" || {
                    rm -f -- "$custom_temp"; exec {lock_fd}>&-
                    report_prompt_error "Could not preserve custom prompts."; return 1;
                }
            fi
        done
    fi

    while IFS= read -r id; do
        builtin_prompt_definition "$id" || continue
        apply_builtin_prompt_override "$id" || {
            [[ -n "$custom_temp" ]] && rm -f -- "$custom_temp"
            exec {lock_fd}>&-
            return 1
        }
        [[ "$PROMPT_DEF_CATEGORY" == "$old_category" ]] || continue
        changed_builtin_ids+=("$id")
    done < <(builtin_active_prompt_ids)
    if [[ -f "$BUILTIN_OVERRIDE_DB" || ${#changed_builtin_ids[@]} -gt 0 ]]; then
        builtin_temp=$(mktemp "$CUSTOM_PROMPT_DIR/.category-builtins.XXXXXXXXXXXX") || {
            [[ -n "$custom_temp" ]] && rm -f -- "$custom_temp"
            exec {lock_fd}>&-; report_prompt_error "Could not create temporary built-in overrides."; return 1;
        }
        for index in "${!BUILTIN_OVERRIDE_RECORDS[@]}"; do
            record="${BUILTIN_OVERRIDE_RECORDS[index]}"
            IFS=$'\t' read -r existing_id _ <<< "$record"
            changed=0
            for changed_id in "${changed_builtin_ids[@]}"; do
                [[ "$changed_id" == "$existing_id" ]] && changed=1 && break
            done
            ((changed)) && continue
            printf '%s\n' "$record" >> "$builtin_temp" || {
                [[ -n "$custom_temp" ]] && rm -f -- "$custom_temp"
                rm -f -- "$builtin_temp"; exec {lock_fd}>&-
                report_prompt_error "Could not preserve built-in prompt overrides."; return 1;
            }
        done
        for id in "${changed_builtin_ids[@]}"; do
            builtin_prompt_definition "$id" && apply_builtin_prompt_override "$id" || {
                [[ -n "$custom_temp" ]] && rm -f -- "$custom_temp"
                rm -f -- "$builtin_temp"; exec {lock_fd}>&-
                return 1
            }
            encoded_body=$(printf '%s' "$PROMPT_DEF_BODY" | base64 -w 0)
            [[ -n "$encoded_body" ]] || encoded_body=-
            printf '%s\t%s\t%s\t%s\t%s\t%s\t%s\t%s\t%s\t%s\t%s\t%s\t%s\t%s\n' \
                "$id" "$new_category64" "$(printf '%s' "$PROMPT_DEF_NAME" | base64 -w 0)" \
                "$PROMPT_DEF_TARGETS" "$PROMPT_DEF_TARGET_SOURCE" "$PROMPT_DEF_REFERENCES" \
                "$PROMPT_DEF_REFERENCE_SOURCE" "$encoded_body" "$PROMPT_DEF_REQUIRES_USER_INPUT" \
                "$(printf '%s' "$PROMPT_DEF_INPUT_PROMPT_LABEL" | base64 -w 0)" \
                "$(printf '%s' "$PROMPT_DEF_INPUT_PLACEHOLDER" | base64 -w 0)" \
                "$PROMPT_DEF_INPUT_PLACEMENT" "$PROMPT_DEF_TARGET_PLACEMENT" \
                "$PROMPT_DEF_SOURCE_PLACEMENT" >> "$builtin_temp" || {
                [[ -n "$custom_temp" ]] && rm -f -- "$custom_temp"
                rm -f -- "$builtin_temp"; exec {lock_fd}>&-
                report_prompt_error "Could not write renamed built-in prompts."; return 1;
            }
        done
    fi

    if [[ -f "$PROMPT_ORDER_DB" ]]; then
        load_prompt_order || {
            [[ -n "$custom_temp" ]] && rm -f -- "$custom_temp"
            [[ -n "$builtin_temp" ]] && rm -f -- "$builtin_temp"
            exec {lock_fd}>&-; return 1;
        }
        order_temp=$(mktemp "$CUSTOM_PROMPT_DIR/.category-prompt-order.XXXXXXXXXXXX") || {
            [[ -n "$custom_temp" ]] && rm -f -- "$custom_temp"
            [[ -n "$builtin_temp" ]] && rm -f -- "$builtin_temp"
            exec {lock_fd}>&-; report_prompt_error "Could not create temporary prompt ordering."; return 1;
        }
        for index in "${!PROMPT_ORDER_IDS[@]}"; do
            category="${PROMPT_ORDER_CATEGORIES[index]}"
            [[ "$category" == "$old_category" ]] && category="$new_category"
            printf '%s\t%s\t%s\n' "$(printf '%s' "$category" | base64 -w 0)" \
                "${PROMPT_ORDER_KINDS[index]}" "${PROMPT_ORDER_IDS[index]}" >> "$order_temp" || {
                [[ -n "$custom_temp" ]] && rm -f -- "$custom_temp"
                [[ -n "$builtin_temp" ]] && rm -f -- "$builtin_temp"
                rm -f -- "$order_temp"; exec {lock_fd}>&-
                report_prompt_error "Could not update prompt ordering."; return 1;
            }
        done
    fi

    if [[ -n "$custom_temp" ]] && ! mv -f -- "$custom_temp" "$CUSTOM_PROMPT_DB"; then
        [[ -n "$builtin_temp" ]] && rm -f -- "$builtin_temp"
        [[ -n "$order_temp" ]] && rm -f -- "$order_temp"
        exec {lock_fd}>&-; report_prompt_error "Could not save renamed custom prompts."; return 1
    fi
    if [[ -n "$builtin_temp" ]]; then
        if [[ -s "$builtin_temp" ]]; then
            mv -f -- "$builtin_temp" "$BUILTIN_OVERRIDE_DB" || {
                [[ -n "$order_temp" ]] && rm -f -- "$order_temp"
                exec {lock_fd}>&-; report_prompt_error "Could not save renamed built-in prompts."; return 1;
            }
        else
            rm -f -- "$BUILTIN_OVERRIDE_DB" "$builtin_temp"
        fi
    fi
    if [[ -n "$order_temp" ]] && ! mv -f -- "$order_temp" "$PROMPT_ORDER_DB"; then
        exec {lock_fd}>&-; report_prompt_error "Could not save renamed prompt ordering."; return 1
    fi
    load_custom_prompts && list_prompt_categories || { exec {lock_fd}>&-; return 1; }
    save_category_order "$new_category" "$mode" "$requested_position" || {
        exec {lock_fd}>&-; return 1;
    }
    exec {lock_fd}>&-
    return 0
}

delete_prompt_category() {
    local category="$1" index id record existing_id found=0 category_index
    local lock_fd custom_temp="" builtin_temp="" override_temp="" order_temp=""
    local -a custom_delete_ids=() builtin_delete_ids=()
    custom_prompt_storage || return 1
    (umask 077; mkdir -p -- "$CUSTOM_PROMPT_DIR") || { report_prompt_error "Could not create prompt configuration directory."; return 1; }
    exec {lock_fd}>"$CUSTOM_PROMPT_DIR/.lock" || { report_prompt_error "Could not lock prompt storage."; return 1; }
    flock -x "$lock_fd" || { exec {lock_fd}>&-; report_prompt_error "Could not lock prompt storage."; return 1; }
    load_custom_prompts && load_builtin_prompt_overrides && list_prompt_categories || { exec {lock_fd}>&-; return 1; }
    for category_index in "${!PROMPT_CATEGORIES[@]}"; do
        [[ "${PROMPT_CATEGORIES[category_index]}" == "$category" ]] && found=1 && break
    done
    ((found)) || { exec {lock_fd}>&-; report_prompt_error "The category no longer exists."; return 1; }
    for index in "${!CUSTOM_IDS[@]}"; do
        [[ "${CUSTOM_CATEGORIES[index]}" == "$category" ]] && custom_delete_ids+=("${CUSTOM_IDS[index]}")
    done
    for id in "${BUILTIN_ACTIVE_IDS[@]}"; do
        builtin_prompt_definition "$id" && apply_builtin_prompt_override "$id" || {
            exec {lock_fd}>&-
            return 1
        }
        [[ "$PROMPT_DEF_CATEGORY" == "$category" ]] && builtin_delete_ids+=("$id")
    done

    if [[ -f "$CUSTOM_PROMPT_DB" ]]; then
        custom_temp=$(mktemp "$CUSTOM_PROMPT_DIR/.category-delete-custom.XXXXXXXXXXXX") || {
            exec {lock_fd}>&-; report_prompt_error "Could not create temporary category records."; return 1;
        }
        for record in "${CUSTOM_RECORDS[@]}"; do
            IFS=$'\t' read -r existing_id _ <<< "$record"
            found=0
            for id in "${custom_delete_ids[@]}"; do [[ "$id" == "$existing_id" ]] && found=1 && break; done
            ((found)) && continue
            printf '%s\n' "$record" >> "$custom_temp" || {
                rm -f -- "$custom_temp"; exec {lock_fd}>&-
                report_prompt_error "Could not preserve custom prompts."; return 1;
            }
        done
    fi
    builtin_temp=$(mktemp "$CUSTOM_PROMPT_DIR/.category-delete-builtins.XXXXXXXXXXXX") || {
        [[ -n "$custom_temp" ]] && rm -f -- "$custom_temp"
        exec {lock_fd}>&-; report_prompt_error "Could not create temporary built-in prompt catalog."; return 1;
    }
    for existing_id in "${BUILTIN_ACTIVE_IDS[@]}"; do
        found=0
        for id in "${builtin_delete_ids[@]}"; do [[ "$id" == "$existing_id" ]] && found=1 && break; done
        ((found)) && continue
        printf '%s\n' "$existing_id" >> "$builtin_temp" || {
            [[ -n "$custom_temp" ]] && rm -f -- "$custom_temp"
            rm -f -- "$builtin_temp"; exec {lock_fd}>&-
            report_prompt_error "Could not preserve active built-in prompt IDs."; return 1;
        }
    done
    override_temp=$(mktemp "$CUSTOM_PROMPT_DIR/.category-delete-overrides.XXXXXXXXXXXX") || {
        [[ -n "$custom_temp" ]] && rm -f -- "$custom_temp"
        rm -f -- "$builtin_temp"; exec {lock_fd}>&-
        report_prompt_error "Could not create temporary built-in overrides."; return 1;
    }
    for record in "${BUILTIN_OVERRIDE_RECORDS[@]}"; do
        IFS=$'\t' read -r existing_id _ <<< "$record"
        found=0
        for id in "${builtin_delete_ids[@]}"; do [[ "$id" == "$existing_id" ]] && found=1 && break; done
        ((found)) && continue
        printf '%s\n' "$record" >> "$override_temp" || {
            [[ -n "$custom_temp" ]] && rm -f -- "$custom_temp"
            rm -f -- "$builtin_temp" "$override_temp"; exec {lock_fd}>&-
            report_prompt_error "Could not preserve built-in prompt overrides."; return 1;
        }
    done
    if [[ -f "$PROMPT_ORDER_DB" ]]; then
        load_prompt_order || {
            [[ -n "$custom_temp" ]] && rm -f -- "$custom_temp"
            rm -f -- "$builtin_temp" "$override_temp"; exec {lock_fd}>&-; return 1;
        }
        order_temp=$(mktemp "$CUSTOM_PROMPT_DIR/.category-delete-order.XXXXXXXXXXXX") || {
            [[ -n "$custom_temp" ]] && rm -f -- "$custom_temp"
            rm -f -- "$builtin_temp" "$override_temp"; exec {lock_fd}>&-
            report_prompt_error "Could not create temporary prompt ordering."; return 1;
        }
        for index in "${!PROMPT_ORDER_IDS[@]}"; do
            found=0
            [[ "${PROMPT_ORDER_CATEGORIES[index]}" == "$category" ]] && found=1
            if [[ "${PROMPT_ORDER_KINDS[index]}" == custom ]]; then
                for id in "${custom_delete_ids[@]}"; do [[ "$id" == "${PROMPT_ORDER_IDS[index]}" ]] && found=1 && break; done
            else
                for id in "${builtin_delete_ids[@]}"; do [[ "$id" == "${PROMPT_ORDER_IDS[index]}" ]] && found=1 && break; done
            fi
            ((found)) && continue
            printf '%s\t%s\t%s\n' "$(printf '%s' "${PROMPT_ORDER_CATEGORIES[index]}" | base64 -w 0)" \
                "${PROMPT_ORDER_KINDS[index]}" "${PROMPT_ORDER_IDS[index]}" >> "$order_temp" || {
                [[ -n "$custom_temp" ]] && rm -f -- "$custom_temp"
                rm -f -- "$builtin_temp" "$override_temp" "$order_temp"; exec {lock_fd}>&-
                report_prompt_error "Could not update prompt ordering."; return 1;
            }
        done
    fi
    if [[ -n "$custom_temp" ]]; then
        if [[ -s "$custom_temp" ]]; then
            mv -f -- "$custom_temp" "$CUSTOM_PROMPT_DB" || {
                rm -f -- "$builtin_temp" "$order_temp"
                exec {lock_fd}>&-; report_prompt_error "Could not save category deletion."; return 1;
            }
        else
            rm -f -- "$CUSTOM_PROMPT_DB" "$custom_temp"
        fi
    fi
    if ! mv -f -- "$builtin_temp" "$BUILTIN_PROMPT_DB"; then
        rm -f -- "$builtin_temp" "$override_temp" "$order_temp"
        exec {lock_fd}>&-; report_prompt_error "Could not save category prompt deletion."; return 1
    fi
    if [[ -s "$override_temp" ]]; then
        mv -f -- "$override_temp" "$BUILTIN_OVERRIDE_DB" || {
            rm -f -- "$override_temp" "$order_temp"
            exec {lock_fd}>&-; report_prompt_error "Could not remove category built-in overrides."; return 1;
        }
    else
        rm -f -- "$override_temp" "$BUILTIN_OVERRIDE_DB" || {
            exec {lock_fd}>&-; report_prompt_error "Could not remove category built-in overrides."; return 1;
        }
    fi
    if [[ -n "$order_temp" ]]; then
        if [[ -s "$order_temp" ]]; then
            mv -f -- "$order_temp" "$PROMPT_ORDER_DB" || {
                exec {lock_fd}>&-; report_prompt_error "Could not save category prompt ordering."; return 1;
            }
        else
            rm -f -- "$PROMPT_ORDER_DB" "$order_temp"
        fi
    fi
    load_custom_prompts && list_prompt_categories || { exec {lock_fd}>&-; return 1; }
    save_category_order '' '' '' || { exec {lock_fd}>&-; return 1; }
    exec {lock_fd}>&-
    return 0
}

count_category_prompts() {
    local category="$1"
    printf '%s\t%s' "${PROMPT_CATEGORY_CUSTOM_COUNTS[$category]:-0}" \
        "${PROMPT_CATEGORY_BUILTIN_COUNTS[$category]:-0}"
}

add_custom_prompt() {
    local name body category placement existing category_label has_targets=No has_references=No target_source=- reference_source=-
    local requires_user_input=No input_prompt_label="$PROMPT_INPUT_LABEL_DEFAULT"
    local input_placeholder="$PROMPT_INPUT_PLACEHOLDER_DEFAULT"
    local input_placement=top
    local target_placement=top
    local source_placement=top
    local encoded_category encoded_name encoded_body encoded_input_label encoded_input_placeholder
    local temporary identifier lock_fd category_choice_ids
    local order_mode order_position prompt_count index
    local -a position_choices=()
    load_custom_prompts || return 1
    list_prompt_categories || return 1
    placement=$(printf '%s\n' "Existing Category" "New Category" | rofi -dmenu -i -no-custom -p "Category Placement:" -matching normal) || return 0
    case "$placement" in
        "Existing Category")
            category_choice_ids=$(printf '%s\0' "${PROMPT_CATEGORIES[@]}" | python3 -c '
import base64, json, sys
items = [value.decode("utf-8") for value in sys.stdin.buffer.read().split(b"\0") if value]
print(base64.b64encode(json.dumps(items, ensure_ascii=False).encode("utf-8")).decode("ascii"))
') || { report_prompt_error "Could not prepare existing category choices."; return 1; }
            category=$(printf '%s\n' "${PROMPT_CATEGORIES[@]}" | rofi -dmenu -i -no-custom \
                -choice-ids "$category_choice_ids" -p "Select Category:" -matching normal) || return 0
            local valid=0
            for existing in "${PROMPT_CATEGORIES[@]}"; do [[ "$category" == "$existing" ]] && valid=1 && break; done
            if (( ! valid )); then
                report_prompt_error "The selected existing category is unavailable. Select an existing category again."
                return 1
            fi
            ;;
        "New Category")
            category=$(rofi -dmenu -i -p "Category Name:" -matching normal </dev/null) || return 0
            category=$(trim_input "$category")
            if [[ -z "$category" || "$category" == *[[:cntrl:]]* || "${category,,}" == "add prompt" ]]; then
                report_prompt_error "Category Name must be non-empty and contain no control characters."
                return 0
            fi
            for existing in "${PROMPT_CATEGORIES[@]}"; do
                category_label="$existing"
                [[ "$existing" == [0-9]*'. '* ]] && category_label="${existing#*. }"
                if [[ "${category,,}" == "${existing,,}" || "${category,,}" == "${category_label,,}" ]]; then
                    report_prompt_error "That category already exists; select Existing Category."
                    return 0
                fi
            done
            ;;
        *) return 0 ;;
    esac
    name=$(rofi -dmenu -i -p "Prompt Name:" -matching normal </dev/null) || return 0
    [[ -n "$(trim_input "$name")" && "$name" != *$'\n'* ]] || { report_prompt_error "Prompt Name is required and must be one line."; return 0; }
    has_targets=$(printf '%s\n' Yes No | rofi -dmenu -i -no-custom -p "Has Targets?:" -matching normal) || return 0
    case "$has_targets" in Yes|No) ;; *) return 0 ;; esac
    if [[ "$has_targets" == Yes ]]; then
        target_source=$(printf '%s\n' FILEPATH.md Theory_Guide_Sections.md Both | rofi -dmenu -i -no-custom -p "Target Source:" -matching normal) || return 0
        case "$target_source" in FILEPATH.md|Theory_Guide_Sections.md|Both) ;; *) return 0 ;; esac
    fi
    has_references=$(printf '%s\n' Yes No | rofi -dmenu -i -no-custom -p "Has References?:" -matching normal) || return 0
    case "$has_references" in Yes|No) ;; *) return 0 ;; esac
    if [[ "$has_references" == Yes ]]; then
        reference_source=$(printf '%s\n' FILEPATH.md Theory_Guide_Sections.md Both | rofi -dmenu -i -no-custom -p "Reference Source:" -matching normal) || return 0
        case "$reference_source" in FILEPATH.md|Theory_Guide_Sections.md|Both) ;; *) return 0 ;; esac
    fi
    requires_user_input=$(printf '%s\n' Yes No | rofi -dmenu -i -no-custom \
        -p "Requires custom text input at runtime? (Yes / No)" -matching normal) || return 0
    case "$requires_user_input" in Yes|No) ;; *) return 0 ;; esac
    if [[ "$requires_user_input" == Yes ]]; then
        input_prompt_label=$(printf '%s\n' "$PROMPT_INPUT_LABEL_DEFAULT" | rofi -dmenu -i \
            -p "Input Dialog Title / Prompt Label:" -matching normal) || return 0
        input_prompt_label="${input_prompt_label:-$PROMPT_INPUT_LABEL_DEFAULT}"
        input_placeholder=$(printf '%s\n' "$PROMPT_INPUT_PLACEHOLDER_DEFAULT" | rofi -dmenu -i \
            -p "Input Placeholder Token:" -matching normal) || return 0
        input_placeholder="${input_placeholder:-$PROMPT_INPUT_PLACEHOLDER_DEFAULT}"
    fi
    [[ "$input_prompt_label" != *[[:cntrl:]]* && "$input_placeholder" != *[[:cntrl:]]* ]] || {
        report_prompt_error "Input prompt labels and placeholders must be single-line values."
        return 0
    }
    body=$(rofi -dmenu -multiline -prompt-body-context \
        "$has_targets" "$target_source" "$has_references" "$reference_source" \
        "$requires_user_input" "$input_prompt_label" "$input_placeholder" "$input_placement" \
        "$target_placement" "$source_placement" \
        -p "Prompt Body:" </dev/null && printf '\034') || return 0
    [[ "$body" == *$'\034' ]] || return 0
    body="${body%$'\034'}"
    # The menu client adds one newline after its response.
    [[ "$body" == *$'\n' ]] || return 0
    body="${body%$'\n'}"
    if [[ "$body" == $'\036PICKER_BODY_V2\036'* ]]; then
        local body_payload body_encoded
        body_payload="${body#*$'\036'}"
        body_payload="${body_payload#PICKER_BODY_V2$'\036'}"
        IFS=: read -r input_placement target_placement source_placement body_encoded <<< "$body_payload"
        [[ ( "$input_placement" == bottom || "$input_placement" == top ) &&
           ( "$target_placement" == bottom || "$target_placement" == top ) &&
           ( "$source_placement" == bottom || "$source_placement" == top ) &&
           -n "$body_encoded" ]] || {
            report_prompt_error "Invalid fallback placement settings from the prompt editor."
            return 0
        }
        body=$(printf '%s' "$body_encoded" | base64 -d 2>/dev/null && printf '\034') || {
            report_prompt_error "Could not decode the composed prompt body."
            return 0
        }
        body="${body%$'\034'}"
    elif [[ "$body" == $'\036PICKER_BODY_V1\036'* ]]; then
        local body_payload body_encoded
        body_payload="${body#*$'\036'}"
        body_payload="${body_payload#PICKER_BODY_V1$'\036'}"
        IFS=: read -r input_placement body_encoded <<< "$body_payload"
        [[ "$input_placement" == bottom || "$input_placement" == top ]] || {
            report_prompt_error "Invalid runtime input fallback placement."
            return 0
        }
        body=$(printf '%s' "$body_encoded" | base64 -d 2>/dev/null && printf '\034') || {
            report_prompt_error "Could not decode the composed prompt body."
            return 0
        }
        body="${body%$'\034'}"
    fi
    [[ -n "$(trim_input "$body")" ]] || { report_prompt_error "Prompt Body is required."; return 0; }
    collect_prompt_order_candidates "$category" || return 1
    prompt_count=${#PROMPT_ORDER_CANDIDATE_IDS[@]}
    order_mode=$(printf '%s\n' First Last Position | rofi -dmenu -i -no-custom \
        -p "Order in Category:" -matching normal) || return 0
    case "$order_mode" in
        First|Last) order_position=1 ;;
        Position)
            for ((index = 1; index <= prompt_count + 1; index++)); do
                position_choices+=("$index")
            done
            order_position=$(printf '%s\n' "${position_choices[@]}" | rofi -dmenu -i -no-custom \
                -p "Position in Category (1-$((prompt_count + 1))):" -matching normal) || return 0
            [[ "$order_position" =~ ^[0-9]+$ ]] || {
                report_prompt_error "Select a valid one-based position in the category."
                return 1
            }
            ;;
        *)
            report_prompt_error "Select First, Last, or a position for the new prompt."
            return 1
            ;;
    esac
    encoded_category=$(printf '%s' "$category" | base64 -w 0) && encoded_name=$(printf '%s' "$name" | base64 -w 0) && encoded_body=$(printf '%s' "$body" | base64 -w 0) && encoded_input_label=$(printf '%s' "$input_prompt_label" | base64 -w 0) && encoded_input_placeholder=$(printf '%s' "$input_placeholder" | base64 -w 0) || { report_prompt_error "Could not encode saved prompt."; return 1; }
    (umask 077; mkdir -p -- "$CUSTOM_PROMPT_DIR") || { report_prompt_error "Could not create custom prompt configuration directory."; return 1; }
    exec {lock_fd}>"$CUSTOM_PROMPT_DIR/.lock" || { report_prompt_error "Could not lock custom prompts."; return 1; }
    flock -x "$lock_fd" || { exec {lock_fd}>&-; report_prompt_error "Could not lock custom prompts."; return 1; }
    while true; do
        temporary=$(mktemp "$CUSTOM_PROMPT_DIR/.custom-prompt.XXXXXXXXXXXX") || { exec {lock_fd}>&-; report_prompt_error "Could not create temporary custom prompt file."; return 1; }
        identifier=${temporary##*.custom-prompt.}
        if [[ ! -f "$CUSTOM_PROMPT_DB" ]] || ! awk -F '\t' -v id="$identifier" '$1 == id { found=1 } END { exit !found }' "$CUSTOM_PROMPT_DB"; then break; fi
        rm -f -- "$temporary"
    done
    if { [[ ! -e "$CUSTOM_PROMPT_DB" ]] || awk -F '\t' 'BEGIN { OFS="\t" } NF == 7 { print $1, "SW1wb3J0ZWQ=", $2, $3, $4, $5, $6, $7; next } NF == 8 || NF == 11 || NF == 12 || NF == 14 { print; next } { exit 1 }' "$CUSTOM_PROMPT_DB"; } > "$temporary" &&
        printf '%s\t%s\t%s\t%s\t%s\t%s\t%s\t%s\t%s\t%s\t%s\t%s\t%s\t%s\n' "$identifier" "$encoded_category" "$encoded_name" "$has_targets" "$target_source" "$has_references" "$reference_source" "$encoded_body" "$requires_user_input" "$encoded_input_label" "$encoded_input_placeholder" "$input_placement" "$target_placement" "$source_placement" >> "$temporary" &&
        mv -f -- "$temporary" "$CUSTOM_PROMPT_DB"; then
        if ! save_prompt_order custom "$identifier" "$category" "$order_mode" "$order_position"; then
            exec {lock_fd}>&-
            return 1
        fi
        exec {lock_fd}>&-
        return 2
    else
        rm -f -- "$temporary"
        exec {lock_fd}>&-
        report_prompt_error "Could not save custom prompt."
        return 1
    fi
}

select_custom_entities() {
    local role="$1" configured="$2" options choice raw line type label path status
    local SELECTED_TARGET_FILES="" SELECTED_TARGET_FILE_PATHS="" SELECTED_THEORY_SECTIONS_BLOCK="" SELECTED_THEORY_SECTION_LINES=""
    local files=""
    if [[ -n "$FILE_PATH" ]]; then
        local catalog_role
        case "$role" in
            targets) catalog_role=target ;;
            references) catalog_role=reference ;;
            *) report_prompt_error "Unknown saved-prompt selection role: $role."; return 1 ;;
        esac
        catalog_select_entities "$catalog_role" "$role" "$configured" 1 0 \
            "Select $role type:" || return 1
        CUSTOM_SELECTED_ITEM_IDS="$CATALOG_SELECTED_ITEMS"
        CUSTOM_SELECTED_FILES=$(catalog_selection_file_paths "$CUSTOM_SELECTED_ITEM_IDS")
        CUSTOM_SELECTED_SECTIONS=$(catalog_selection_ids_of_kind "$CUSTOM_SELECTED_ITEM_IDS" section)
        return 0
    fi
    while true; do
        options=""
        [[ "$configured" == FILEPATH.md || "$configured" == Both ]] && [[ -n "$FILE_PATH" ]] && options="FILEPATH.md files"
        if [[ ( "$configured" == Theory_Guide_Sections.md || "$configured" == Both ) && -n "$THEORY_GUIDE_INDEX" ]]; then
            options+="${options:+$'\n'}$THEORY_GUIDE_INDEX_ACTION"
        fi
        if [[ -z "$options" ]]; then
            report_prompt_error "No configured $role source is available in this project."
            return 1
        fi
        [[ -n "$files$SELECTED_THEORY_SECTION_LINES" ]] && options+=$'\nDone'
        choice=$(printf '%s\n' "$options" | rofi -dmenu -i -no-custom -p "Select $role type:" -matching normal) || return 1
        case "$choice" in
            "FILEPATH.md files")
                [[ "$configured" == FILEPATH.md || "$configured" == Both ]] && [[ -n "$FILE_PATH" ]] || return 1
                raw=$(printf '%s\n' "$FILE_MENU_LIST" | rofi -dmenu -i -no-custom -multi-select -group "$role" -p "Select $role file or Done:" -matching normal) || return 1
                while IFS= read -r line; do
                    [[ -n "$line" ]] || continue
                    parse_menu_line "$line" type label path
                    [[ -n "$path" ]] || continue
                    case $'\n'"$files"$'\n' in *$'\n'"$path"$'\n'*) ;; *) files+="${files:+$'\n'}$path" ;; esac
                done <<< "$raw"
                ;;
            "$THEORY_GUIDE_INDEX_ACTION")
                [[ "$configured" == Theory_Guide_Sections.md || "$configured" == Both ]] && [[ -n "$THEORY_GUIDE_INDEX" ]] || return 1
                if select_theory_guide_sections; then :; else status=$?; ((status == 2)) || return 1; fi
                ;;
            Done) [[ -n "$files$SELECTED_THEORY_SECTION_LINES" ]] || continue; break ;;
            *) return 1 ;;
        esac
    done
    CUSTOM_SELECTED_FILES="$files"
    CUSTOM_SELECTED_SECTIONS="$SELECTED_THEORY_SECTION_LINES"
}

run_prompt_with_settings() {
    local category="$1" name="$2" targets="$3" target_source="$4"
    local references="$5" reference_source="$6" body="$7" requires_user_input="${8:-No}"
    local input_prompt_label="${9:-$PROMPT_INPUT_LABEL_DEFAULT}"
    local input_placeholder="${10:-$PROMPT_INPUT_PLACEHOLDER_DEFAULT}" user_input
    local input_placement="${11:-$PROMPT_INPUT_PLACEMENT_DEFAULT}"
    local target_placement="${12:-$PROMPT_REFERENCE_PLACEMENT_DEFAULT}"
    local source_placement="${13:-$PROMPT_REFERENCE_PLACEMENT_DEFAULT}"
    local target_block="" source_block="" target_has_sections=No source_has_sections=No
    local assembled64 assembled
    local target_files="" target_sections="" target_items=""
    local reference_files="" reference_sections="" reference_items=""
    if [[ "$targets" == Yes ]]; then
        select_custom_entities targets "$target_source" || return 0
        target_files="$CUSTOM_SELECTED_FILES"; target_sections="$CUSTOM_SELECTED_SECTIONS"
        target_items="$CUSTOM_SELECTED_ITEM_IDS"
        target_block=$(make_sync_entities_block "Editable targets (process according to the prompt body):" \
            "$target_files" "$target_sections" "$target_items" target)
        [[ -n "$target_sections" ]] && target_has_sections=Yes
    fi
    if [[ "$references" == Yes ]]; then
        select_custom_entities references "$reference_source" || return 0
        reference_files="$CUSTOM_SELECTED_FILES"; reference_sections="$CUSTOM_SELECTED_SECTIONS"
        reference_items="$CUSTOM_SELECTED_ITEM_IDS"
        source_block=$(make_sync_entities_block "Read-only references (do not modify):" \
            "$reference_files" "$reference_sections" "$reference_items" reference)
        [[ -n "$reference_sections" ]] && source_has_sections=Yes
    fi
    if [[ "$requires_user_input" == Yes ]]; then
        user_input=$(rofi -dmenu -multiline -runtime-input -p "$input_prompt_label" </dev/null && printf '\034') || return 0
        [[ "$user_input" == *$'\034' ]] || return 0
        user_input="${user_input%$'\034'}"
        [[ "$user_input" == *$'\n' ]] || return 0
        user_input="${user_input%$'\n'}"
        [[ -n "$input_placeholder" ]] || input_placeholder="$PROMPT_INPUT_PLACEHOLDER_DEFAULT"
    fi
    assembled64=$(printf '%s\0' "$body" "$target_block" "$source_block" \
        "$target_has_sections" "$source_has_sections" "$requires_user_input" \
        "$input_prompt_label" "$input_placeholder" "$user_input" "$input_placement" \
        "$target_placement" "$source_placement" |
        python3 "$SCRIPT_DIR/prompt_assembly.py" --assemble) || {
        report_prompt_error "Could not assemble the selected prompt."
        return 0
    }
    assembled=$(printf '%s' "$assembled64" | base64 -d && printf '\034') || {
        report_prompt_error "Could not decode the assembled prompt."
        return 0
    }
    assembled="${assembled%$'\034'}"
    local SELECTION_SUMMARY=""
    copy_and_paste_prompt "$assembled" 1 0
}

run_saved_prompt() {
    local selected_id="$1" id category64 name64 targets target_source references reference_source body64
    local requires_user_input input_prompt_label64 input_placeholder64 input_placement
    local target_placement source_placement input_prompt_label input_placeholder body index selected=-1
    load_custom_prompts || return 0
    for index in "${!CUSTOM_IDS[@]}"; do [[ "${CUSTOM_IDS[index]}" == "$selected_id" ]] && selected="$index" && break; done
    if ((selected < 0)); then
        report_prompt_error "The custom prompt no longer exists."
        return 0
    fi
    IFS=$'\t' read -r id category64 name64 targets target_source references reference_source body64 \
        requires_user_input input_prompt_label64 input_placeholder64 input_placement \
        target_placement source_placement <<< "${CUSTOM_RECORDS[selected]}"
    body=$(decode_prompt_body "$body64" && printf '\034') || { report_prompt_error "Invalid custom prompt body."; return 0; }
    body="${body%$'\034'}"
    input_prompt_label=$(printf '%s' "$input_prompt_label64" | base64 -d) || return 0
    input_placeholder=$(printf '%s' "$input_placeholder64" | base64 -d) || return 0
    run_prompt_with_settings "${CUSTOM_CATEGORIES[selected]}" "${CUSTOM_NAMES[selected]}" \
        "$targets" "$target_source" "$references" "$reference_source" "$body" \
        "$requires_user_input" "$input_prompt_label" "$input_placeholder" "$input_placement" \
        "$target_placement" "$source_placement"
}

run_builtin_prompt_override() {
    local selected_id="$1"
    load_builtin_prompt_overrides || return 0
    builtin_prompt_definition "$selected_id" || return 0
    apply_builtin_prompt_override "$selected_id" || return 0
    run_prompt_with_settings "$PROMPT_DEF_CATEGORY" "$PROMPT_DEF_NAME" \
        "$PROMPT_DEF_TARGETS" "$PROMPT_DEF_TARGET_SOURCE" \
        "$PROMPT_DEF_REFERENCES" "$PROMPT_DEF_REFERENCE_SOURCE" "$PROMPT_DEF_BODY" \
        "$PROMPT_DEF_REQUIRES_USER_INPUT" "$PROMPT_DEF_INPUT_PROMPT_LABEL" \
        "$PROMPT_DEF_INPUT_PLACEHOLDER" "$PROMPT_DEF_INPUT_PLACEMENT" \
        "$PROMPT_DEF_TARGET_PLACEMENT" "$PROMPT_DEF_SOURCE_PLACEMENT"
}

show_prompt_submenu() {
    local prompt="$1" selected index prompt_id old_category new_category edit_payload
    local action_rows="" edit_records="" category64 name64 targets target_source references reference_source body64 disposition order_mode order_position
    local requires_user_input input_prompt_label64 input_placeholder64 input_placement
    local target_placement source_placement
    shift
    local -a menu_entries=() menu_names=() menu_kinds=() menu_ids=() menu_actions=() menu_overridden=()

    while true; do
        menu_entries=(); menu_names=(); menu_kinds=(); menu_ids=(); menu_actions=(); menu_overridden=()
        action_rows=""; edit_records=""; PROMPT_EDIT_RECORD_FIELDS=()
        list_prompt_categories || return 1
        collect_prompt_order_candidates "$PROMPT_CATEGORY" || return 1
        menu_names=("${PROMPT_ORDER_CANDIDATE_NAMES[@]}")
        menu_kinds=("${PROMPT_ORDER_CANDIDATE_KINDS[@]}")
        menu_ids=("${PROMPT_ORDER_CANDIDATE_IDS[@]}")
        menu_actions=("${PROMPT_ORDER_CANDIDATE_ACTIONS[@]}")
        menu_overridden=("${PROMPT_ORDER_CANDIDATE_OVERRIDDEN[@]}")
        for index in "${!menu_names[@]}"; do
            menu_entries+=("$((index + 1)). ${menu_names[index]}")
        done

        if ((${#menu_entries[@]} == 0)); then
            printf '\034CATEGORY_CHANGED\n'
            return 0
        fi

        for ((index = 0; index < ${#menu_entries[@]}; index++)); do
            action_rows+="${action_rows:+,}$index"
            if [[ "${menu_kinds[index]}" == builtin ]]; then
                builtin_prompt_definition "${menu_ids[index]}" || return 1
                apply_builtin_prompt_override "${menu_ids[index]}" || return 1
                append_prompt_edit_record_fields "$index" builtin "${menu_ids[index]}" \
                    "$PROMPT_DEF_CATEGORY" "$PROMPT_DEF_NAME" "$PROMPT_DEF_TARGETS" "$PROMPT_DEF_TARGET_SOURCE" \
                    "$PROMPT_DEF_REFERENCES" "$PROMPT_DEF_REFERENCE_SOURCE" "$PROMPT_DEF_BODY" "$PROMPT_DEF_OVERRIDDEN" \
                    "$PROMPT_DEF_DEFAULT_CATEGORY" "$PROMPT_DEF_DEFAULT_NAME" "$PROMPT_DEF_DEFAULT_TARGETS" \
                    "$PROMPT_DEF_DEFAULT_TARGET_SOURCE" "$PROMPT_DEF_DEFAULT_REFERENCES" \
                    "$PROMPT_DEF_DEFAULT_REFERENCE_SOURCE" "$PROMPT_DEF_DEFAULT_BODY" "$((index + 1))" \
                    "$PROMPT_DEF_REQUIRES_USER_INPUT" "$PROMPT_DEF_INPUT_PROMPT_LABEL" \
                    "$PROMPT_DEF_INPUT_PLACEHOLDER" "$PROMPT_DEF_DEFAULT_REQUIRES_USER_INPUT" \
                    "$PROMPT_DEF_DEFAULT_INPUT_PROMPT_LABEL" "$PROMPT_DEF_DEFAULT_INPUT_PLACEHOLDER" \
                    "$PROMPT_DEF_INPUT_PLACEMENT" "$PROMPT_DEF_DEFAULT_INPUT_PLACEMENT" \
                    "$PROMPT_DEF_TARGET_PLACEMENT" "$PROMPT_DEF_DEFAULT_TARGET_PLACEMENT" \
                    "$PROMPT_DEF_SOURCE_PLACEMENT" "$PROMPT_DEF_DEFAULT_SOURCE_PLACEMENT"
            else
                local custom_index custom_record custom_id custom_category64 custom_name64 custom_targets custom_target_source custom_references custom_reference_source custom_body64 custom_body custom_requires custom_label64 custom_placeholder64 custom_placement custom_target_placement custom_source_placement custom_label custom_placeholder
                custom_id="${menu_ids[index]}"; custom_index=-1
                for custom_index in "${!CUSTOM_IDS[@]}"; do [[ "${CUSTOM_IDS[custom_index]}" == "$custom_id" ]] && break; done
                IFS=$'\t' read -r custom_id custom_category64 custom_name64 custom_targets custom_target_source custom_references custom_reference_source custom_body64 custom_requires custom_label64 custom_placeholder64 custom_placement custom_target_placement custom_source_placement <<< "${CUSTOM_RECORDS[custom_index]}"
                custom_body=$(decode_prompt_body "$custom_body64" && printf '\034') || return 1
                custom_body="${custom_body%$'\034'}"
                custom_label=$(printf '%s' "$custom_label64" | base64 -d) || return 1
                custom_placeholder=$(printf '%s' "$custom_placeholder64" | base64 -d) || return 1
                append_prompt_edit_record_fields "$index" custom "$custom_id" \
                    "${CUSTOM_CATEGORIES[custom_index]}" "${CUSTOM_NAMES[custom_index]}" "$custom_targets" "$custom_target_source" \
                    "$custom_references" "$custom_reference_source" "$custom_body" No \
                    "${CUSTOM_CATEGORIES[custom_index]}" "${CUSTOM_NAMES[custom_index]}" "$custom_targets" "$custom_target_source" \
                    "$custom_references" "$custom_reference_source" "$custom_body" "$((index + 1))" \
                    "$custom_requires" "$custom_label" "$custom_placeholder" \
                    "$custom_requires" "$custom_label" "$custom_placeholder" \
                    "$custom_placement" "$custom_placement" \
                    "$custom_target_placement" "$custom_target_placement" \
                    "$custom_source_placement" "$custom_source_placement"
            fi
        done

        if ((${#PROMPT_EDIT_RECORD_FIELDS[@]})); then
            edit_records="v4:$(printf '%s\0' "${PROMPT_EDIT_RECORD_FIELDS[@]}" | base64 -w 0)"
        fi

        selected=$(printf '%s\n' "${menu_entries[@]}" | rofi -dmenu -i -no-custom -format i \
            -prompt-actions "$action_rows" -prompt-edit-records "$edit_records" \
            -prompt-edit-categories "$(printf '%s\n' "${PROMPT_CATEGORIES[@]}" | base64 -w 0)" \
            -p "$prompt" -matching fuzzy) || return 1

        if [[ "$selected" == $'\034EDIT\034'* ]]; then
            edit_payload="${selected#$'\034EDIT\034'}"
            IFS=$'\t' read -r edit_kind edit_id category64 name64 targets target_source references reference_source body64 disposition order_mode order_position requires_user_input input_prompt_label64 input_placeholder64 input_placement target_placement source_placement <<< "$edit_payload"
            old_category=""
            if [[ "$edit_kind" == custom ]]; then
                for index in "${!CUSTOM_IDS[@]}"; do [[ "${CUSTOM_IDS[index]}" == "$edit_id" ]] && old_category="${CUSTOM_CATEGORIES[index]}" && break; done
            elif [[ "$edit_kind" == builtin ]]; then
                builtin_prompt_definition "$edit_id" && apply_builtin_prompt_override "$edit_id"
                old_category="$PROMPT_DEF_CATEGORY"
            fi
            if save_prompt_edit "$edit_kind" "$edit_id" "$category64" "$name64" "$targets" "$target_source" \
                "$references" "$reference_source" "$body64" "$disposition" "$order_mode" "$order_position" \
                "$requires_user_input" "$input_prompt_label64" "$input_placeholder64" "$input_placement" \
                "$target_placement" "$source_placement"; then
                new_category=$(printf '%s' "$category64" | base64 -d)
                if [[ "$new_category" != "$old_category" ]]; then
                    printf '\034CATEGORY_CHANGED\n'
                    return 0
                fi
            fi
            continue
        fi

        if [[ "$selected" == $'\034DELETE\034'* ]]; then
            local delete_payload delete_kind delete_id delete_extra
            delete_payload="${selected#$'\034DELETE\034'}"
            IFS=$'\t' read -r delete_kind delete_id delete_extra <<< "$delete_payload"
            if [[ -n "$delete_extra" || -z "$delete_id" ]]; then
                report_prompt_error "Invalid prompt deletion request."
                continue
            fi
            delete_prompt_record "$delete_kind" "$delete_id" || true
            continue
        fi

        if [[ "$selected" == $'\034REFRESH\034' ]]; then
            continue
        fi

        [[ "$selected" =~ ^[0-9]+$ ]] && ((selected < ${#menu_entries[@]})) || return 1
        if [[ "${menu_kinds[selected]}" == custom ]]; then
            printf '\034%s\n' "${menu_ids[selected]}"
        elif [[ "${menu_overridden[selected]}" == Yes ]]; then
            printf '\034BUILTIN\034%s\n' "${menu_ids[selected]}"
        else
            printf '%s\n' "${menu_actions[selected]}"
        fi
        return 0
    done
}

handle_prompt_submenu_selection() {
    local selection="$1" prompt_id
    case "$selection" in
        $'\034CATEGORY_CHANGED') return 3 ;;
        $'\034BUILTIN\034'*)
            prompt_id="${selection#$'\034BUILTIN\034'}"
            if [[ "$prompt_id" == git.* ]] && load_builtin_prompt_overrides && \
                builtin_prompt_definition "$prompt_id" && apply_builtin_prompt_override "$prompt_id"; then
                if [[ "$PROMPT_DEF_BODY" == "$PROMPT_DEF_DEFAULT_BODY" &&
                      "$PROMPT_DEF_TARGETS" == "$PROMPT_DEF_DEFAULT_TARGETS" &&
                      "$PROMPT_DEF_TARGET_SOURCE" == "$PROMPT_DEF_DEFAULT_TARGET_SOURCE" &&
                      "$PROMPT_DEF_REFERENCES" == "$PROMPT_DEF_DEFAULT_REFERENCES" &&
                      "$PROMPT_DEF_REFERENCE_SOURCE" == "$PROMPT_DEF_DEFAULT_REFERENCE_SOURCE" &&
                      "$PROMPT_DEF_REQUIRES_USER_INPUT" == "$PROMPT_DEF_DEFAULT_REQUIRES_USER_INPUT" &&
                      "$PROMPT_DEF_INPUT_PROMPT_LABEL" == "$PROMPT_DEF_DEFAULT_INPUT_PROMPT_LABEL" &&
                      "$PROMPT_DEF_INPUT_PLACEHOLDER" == "$PROMPT_DEF_DEFAULT_INPUT_PLACEHOLDER" &&
                      "$PROMPT_DEF_INPUT_PLACEMENT" == "$PROMPT_DEF_DEFAULT_INPUT_PLACEMENT" ]]; then
                    run_git_prompt_operation "$prompt_id"
                    return 2
                fi
            fi
            run_builtin_prompt_override "$prompt_id"
            return 2
            ;;
        $'\034'*) run_saved_prompt "${selection#$'\034'}"; return 2 ;;
        *) return 0 ;;
    esac
}

show_agents_prompts_menu() {
    local chosen_action

    chosen_action=$(show_prompt_submenu "AGENTS.md:" "$AGENTS_ACTION") || return 0
    handle_prompt_submenu_selection "$chosen_action"
    case "$?" in 2) return 2 ;; 3) return 0 ;; esac
    case "$chosen_action" in
        "$AGENTS_ACTION") copy_and_paste_prompt "$(make_agents_prompt)"; return 2 ;;
        *) return 0 ;;
    esac
}

show_filepath_prompts_menu() {
    local chosen_action

    chosen_action=$(show_prompt_submenu "FILEPATH.md:" "$LIST_ACTION") || return 0
    handle_prompt_submenu_selection "$chosen_action"
    case "$?" in 2) return 2 ;; 3) return 0 ;; esac
    [[ "$chosen_action" == "$LIST_ACTION" ]] || return 0
    copy_and_paste_prompt "$(make_list_prompt)"
    return 2
}

show_state_prompts_menu() {
    local chosen_action

    chosen_action=$(show_prompt_submenu "STATE.md:" "$CREATE_STATE_ACTION" "$STATE_ACTION") || return 0
    handle_prompt_submenu_selection "$chosen_action"
    case "$?" in 2) return 2 ;; 3) return 0 ;; esac
    case "$chosen_action" in
        "$CREATE_STATE_ACTION") copy_and_paste_prompt "$(make_create_state_prompt)"; return 2 ;;
        "$STATE_ACTION") copy_and_paste_prompt "$(make_state_update_prompt)"; return 2 ;;
        *) return 0 ;;
    esac
}

show_agent_report_prompts_menu() {
    local chosen_action

    chosen_action=$(show_prompt_submenu "AGENT_REPORT.md:" "$CREATE_AGENT_REPORT_ACTION") || return 0
    handle_prompt_submenu_selection "$chosen_action"
    case "$?" in 2) return 2 ;; 3) return 0 ;; esac
    [[ "$chosen_action" == "$CREATE_AGENT_REPORT_ACTION" ]] || return 0
    copy_and_paste_prompt "$(make_agent_report_prompt)"
    return 2
}

show_task_plan_prompts_menu() {
    local chosen_action

    chosen_action=$(show_prompt_submenu "TASK_PLAN.md:" "$CREATE_TASK_PLAN_ACTION" "$EXEC_TASK_ACTION") || return 0
    handle_prompt_submenu_selection "$chosen_action"
    case "$?" in 2) return 2 ;; 3) return 0 ;; esac
    case "$chosen_action" in
        "$CREATE_TASK_PLAN_ACTION") copy_and_paste_prompt "$(make_task_plan_prompt)"; return 2 ;;
        "$EXEC_TASK_ACTION") copy_and_paste_prompt "$(make_exec_task_prompt)"; return 2 ;;
        *) return 0 ;;
    esac
}

show_theory_guide_sections_menu() {
    local chosen_action

    chosen_action=$(show_prompt_submenu "Theory Guide Sections:" "$CREATE_THEORY_GUIDE_SECTIONS_ACTION" "$UPDATE_THEORY_GUIDE_SECTIONS_ACTION") || return 0
    handle_prompt_submenu_selection "$chosen_action"
    case "$?" in 2) return 2 ;; 3) return 0 ;; esac
    case "$chosen_action" in
        "$CREATE_THEORY_GUIDE_SECTIONS_ACTION") copy_and_paste_prompt "$(make_theory_guide_sections_prompt)"; return 2 ;;
        "$UPDATE_THEORY_GUIDE_SECTIONS_ACTION") copy_and_paste_prompt "$(make_update_theory_guide_sections_prompt)"; return 2 ;;
        *) return 0 ;;
    esac
}

show_markdown_prompts_menu() {
    local chosen_action
    local file_path

    chosen_action=$(show_prompt_submenu "Markdown:" "$FIX_MARKDOWN_ACTION" "$SCIENTIFIC_COPY_EDITOR_ACTION") || return 0
    handle_prompt_submenu_selection "$chosen_action"
    case "$?" in 2) return 2 ;; 3) return 0 ;; esac
    case "$chosen_action" in
        "$FIX_MARKDOWN_ACTION")
            select_prompt_target_files || return 0
            file_path="$SELECTED_TARGET_FILES"
            SELECTION_SUMMARY=$(make_target_selection_summary "target (Group 1 of 1)")
            copy_and_paste_prompt "$(make_fix_markdown_prompt "$file_path")"
            return 2
            ;;
        "$SCIENTIFIC_COPY_EDITOR_ACTION")
            select_prompt_target_files || return 0
            file_path="$SELECTED_TARGET_FILES"
            SELECTION_SUMMARY=$(make_target_selection_summary "target (Group 1 of 1)")
            copy_and_paste_prompt "$(make_scientific_copy_editor_prompt "$file_path")"
            return 2
            ;;
        *) return 0 ;;
    esac
}

show_cpp_prompts_menu() {
    local chosen_action
    local file_path

    chosen_action=$(show_prompt_submenu "C++:" "$FIX_COMPILER_ACTION" "$REFACTOR_ACTION" "$REWRITE_ACTION" "$CLASS_PIPELINE_ACTION" "$FUNCTION_PIPELINE_ACTION") || return 0
    handle_prompt_submenu_selection "$chosen_action"
    case "$?" in 2) return 2 ;; 3) return 0 ;; esac
    case "$chosen_action" in
        "$FIX_COMPILER_ACTION")
            select_prompt_target_files || return 0
            file_path="$SELECTED_TARGET_FILES"
            SELECTION_SUMMARY=$(make_target_selection_summary "target (Group 1 of 1)")
            copy_and_paste_prompt "$(make_fix_compiler_prompt "$file_path")"
            return 2
            ;;
        "$REFACTOR_ACTION")
            select_prompt_target_files || return 0
            file_path="$SELECTED_TARGET_FILES"
            SELECTION_SUMMARY=$(make_target_selection_summary "target (Group 1 of 1)")
            copy_and_paste_prompt "$(make_refactor_prompt "$file_path")"
            return 2
            ;;
        "$REWRITE_ACTION")
            select_prompt_target_files || return 0
            file_path="$SELECTED_TARGET_FILES"
            SELECTION_SUMMARY=$(make_target_selection_summary "target (Group 1 of 1)")
            copy_and_paste_prompt "$(make_rewrite_prompt "$file_path")"
            return 2
            ;;
        "$CLASS_PIPELINE_ACTION"|"$FUNCTION_PIPELINE_ACTION")
            select_prompt_target_files || return 0
            file_path="$SELECTED_TARGET_FILES"
            SELECTION_SUMMARY=$(make_target_selection_summary "target (Group 1 of 1)")
            CHOSEN_ACTION="$chosen_action"
            TARGET_DESC="$file_path"
            SELECTED_COUNT=1
            while [[ "$file_path" == *" And "* ]]; do
                ((SELECTED_COUNT += 1))
                file_path="${file_path#* And }"
            done
            PIPELINE_SELECTED=1
            return 2
            ;;
        *) return 0 ;;
    esac
}

show_cfd_prompts_menu() {
    local chosen_action
    local file_path

    chosen_action=$(show_prompt_submenu "CFD:" "$FIX_LOGIC_ACTION" "$PROJECT_PIPELINE_ACTION") || return 0
    handle_prompt_submenu_selection "$chosen_action"
    case "$?" in 2) return 2 ;; 3) return 0 ;; esac
    case "$chosen_action" in
        "$FIX_LOGIC_ACTION")
            select_prompt_target_files || return 0
            file_path="$SELECTED_TARGET_FILES"
            SELECTION_SUMMARY=$(make_target_selection_summary "target (Group 1 of 1)")
            copy_and_paste_prompt "$(make_fix_logic_prompt "$file_path")"
            return 2
            ;;
        "$PROJECT_PIPELINE_ACTION")
            select_prompt_target_files || return 0
            file_path="$SELECTED_TARGET_FILES"
            SELECTION_SUMMARY=$(make_target_selection_summary "target (Group 1 of 1)")
            CHOSEN_ACTION="$chosen_action"
            TARGET_DESC="$file_path"
            SELECTED_COUNT=1
            while [[ "$file_path" == *" And "* ]]; do
                ((SELECTED_COUNT += 1))
                file_path="${file_path#* And }"
            done
            PIPELINE_SELECTED=1
            return 2
            ;;
        *) return 0 ;;
    esac
}

show_file_operations_menu() {
    local chosen_action
    local file_path

    chosen_action=$(show_prompt_submenu "File Operations:" "$SYNC_ADAPT_ACTION" "$BACKUP_FILE_ACTION" "$RESTORE_FILE_ACTION") || return 0
    handle_prompt_submenu_selection "$chosen_action"
    case "$?" in 2) return 2 ;; 3) return 0 ;; esac
    case "$chosen_action" in
        "$SYNC_ADAPT_ACTION")
            local SYNC_FILE_MENU_LIST="$FILE_MENU_LIST" SYNC_SELECTED_FILES="" SYNC_SELECTED_SECTIONS=""
            local target_files target_sections target_item_ids
            local reference_files reference_sections reference_item_ids sync_prompt
            SELECTION_SUMMARY=""; SELECTION_GROUP_COUNT=2; SELECTION_GROUP_INDEX=1
            select_sync_entities "Select Target Entity/Entities (To Be Updated)" "target" target || return 0
            target_files="$SYNC_SELECTED_FILES"; target_sections="$SYNC_SELECTED_SECTIONS"
            target_item_ids="$SYNC_SELECTED_ITEM_IDS"
            SELECTION_GROUP_INDEX=2
            select_sync_entities "Select Reference Entity/Entities (Read-Only)" "reference" reference || return 0
            reference_files="$SYNC_SELECTED_FILES"; reference_sections="$SYNC_SELECTED_SECTIONS"
            reference_item_ids="$SYNC_SELECTED_ITEM_IDS"
            [[ -n "$target_files$target_sections" && -n "$reference_files$reference_sections" ]] || return 0
            SELECTION_SUMMARY="Target entities selected; read-only reference entities selected"
            sync_prompt=$(make_sync_entities_block 'Target Entities — To Be Updated' \
                "$target_files" "$target_sections" "$target_item_ids" target)
            sync_prompt+=$'\n\n'"$(make_sync_entities_block 'Reference Entities — Read-Only' \
                "$reference_files" "$reference_sections" "$reference_item_ids" reference)"
            sync_prompt+=$'\n\n'$(cat <<'PROMPT'
Synchronization Instructions:
1. Treat all Reference Entities as read-only and authoritative for this synchronization task.
2. Compare the relevant information in the references with the selected Target Entities.
3. Update the targets based on the references. Modify only the selected Target Entities to bring them into alignment with the references.
4. Never edit, rewrite, reformat, or otherwise modify any reference entity.
5. If a target overlaps any reference entity, do not modify the overlapping reference content; ask for clarification if the requested synchronization requires changing it.
6. For target files, edit the selected files directly.
7. For target sections, edit only the selected section ranges in their identified content files; do not modify unrelated sections.
8. Treat each section index as an index only. Use the exact heading, level, content file, anchor, and index row in each selected locator, and inspect or edit only that heading's range, ending immediately before the next heading of the same or higher level.
9. If multiple targets or references are selected, preserve their associations and avoid applying unrelated reference information to a target.
10. Preserve existing project conventions, formatting, and LaTeX notation standards where applicable.
11. Do not inspect, read, edit, or update any file named README or README.md.
12. Do not embed full file contents or section bodies in this prompt.
PROMPT
)
            copy_and_paste_prompt "$sync_prompt" 1 0
            ;;
        "$BACKUP_FILE_ACTION")
            select_prompt_target_files || return 0
            file_path="$SELECTED_TARGET_FILES"
            SELECTION_SUMMARY=$(make_target_selection_summary "target (Group 1 of 1)")
            local backup_prompt
            backup_prompt=$(make_backup_file_prompt "$SELECTED_TARGET_FILE_PATHS")
            if [[ -z "$SELECTED_TARGET_FILE_PATHS" && -n "$SELECTED_THEORY_SECTIONS_BLOCK" ]]; then
                backup_prompt='Create an exact, byte-for-byte backup of `Theory_Guide.md` as `Theory_Guide.md.bak` in the same directory. Do not edit the guide or any other file. Confirm the backup path and success.'
            elif [[ -n "$SELECTED_THEORY_SECTIONS_BLOCK" ]] && ! selected_theory_guide_file_is_targeted; then
                backup_prompt+=$'\n\nAlso create one exact, byte-for-byte backup of `Theory_Guide.md` as `Theory_Guide.md.bak` for the selected section ranges. Do not edit the guide or any other file.'
            fi
            copy_and_paste_prompt "$backup_prompt"
            ;;
        "$RESTORE_FILE_ACTION")
            select_prompt_target_files || return 0
            file_path="$SELECTED_TARGET_FILES"
            SELECTION_SUMMARY=$(make_target_selection_summary "target (Group 1 of 1)")
            local restore_prompt
            restore_prompt=$(make_restore_file_prompt "$SELECTED_TARGET_FILE_PATHS")
            if [[ -z "$SELECTED_TARGET_FILE_PATHS" && -n "$SELECTED_THEORY_SECTIONS_BLOCK" ]]; then
                restore_prompt='Restore only the selected Theory Guide section range(s) in `Theory_Guide.md` from `Theory_Guide.md.bak`. Locate each section by its exact heading and anchor, inspect only that selected range in the guide and backup, and replace only that range. Preserve every unselected section and do not modify another file. If selected ranges overlap, restore the overlapping content only once.'
            elif [[ -n "$SELECTED_THEORY_SECTIONS_BLOCK" ]] && ! selected_theory_guide_file_is_targeted; then
                restore_prompt+=$'\n\nFor selected section ranges whose source file is not also listed as a complete target file, restore only those ranges from `Theory_Guide.md.bak`, preserving all unselected sections. If a source file is already a complete target file, its complete-file restore covers its selected sections; do not restore those ranges a second time.'
            fi
            copy_and_paste_prompt "$restore_prompt"
            ;;
    esac
    return 2
}

show_prompts_menu() {
    local chosen_action
    local file_path
    local category_records category_custom_count category_builtin_count
    local category_index category edit_payload edit_old64 edit_new64 edit_mode edit_position edit_extra
    local category_delete64 category_delete_extra
    local -a menu_options=() category_record_fields=()

    while true; do
        load_custom_prompts || return 0
        list_prompt_categories || return 0
        menu_options=("${PROMPT_CATEGORIES[@]}" "Add Prompt")
        category_records=""; category_record_fields=()
        for category_index in "${!PROMPT_CATEGORIES[@]}"; do
            category="${PROMPT_CATEGORIES[category_index]}"
            category_custom_count="${PROMPT_CATEGORY_CUSTOM_COUNTS[$category]:-0}"
            category_builtin_count="${PROMPT_CATEGORY_BUILTIN_COUNTS[$category]:-0}"
            category_record_fields+=("$category_index" "$category" "$((category_index + 1))" \
                "$category_custom_count" "$category_builtin_count")
        done
        if ((${#category_record_fields[@]})); then
            category_records="v1:$(printf '%s\0' "${category_record_fields[@]}" | base64 -w 0)"
        fi
        chosen_action=$(
            printf '%s\n' "${menu_options[@]}" |
                rofi -dmenu -i -no-custom -category-edit-records "$category_records" \
                    -category-edit-categories "$(printf '%s\n' "${PROMPT_CATEGORIES[@]}" | base64 -w 0)" \
                    -p "Prompts:" -matching fuzzy
        ) || return 0
        [[ -n "$chosen_action" ]] || return 0
        if [[ "$chosen_action" == $'\034CATEGORY_EDIT\034'* ]]; then
            edit_payload="${chosen_action#$'\034CATEGORY_EDIT\034'}"
            IFS=$'\t' read -r edit_old64 edit_new64 edit_mode edit_position edit_extra <<< "$edit_payload"
            if [[ -n "$edit_extra" || -z "$edit_old64" || -z "$edit_new64" || -z "$edit_mode" || -z "$edit_position" ]]; then
                report_prompt_error "Invalid category edit request."
                continue
            fi
            local edit_old edit_new
            edit_old=$(printf '%s' "$edit_old64" | base64 -d 2>/dev/null) &&
                edit_new=$(printf '%s' "$edit_new64" | base64 -d 2>/dev/null) || {
                    report_prompt_error "Invalid category edit encoding."
                    continue
                }
            rename_prompt_category "$edit_old" "$edit_new" "$edit_mode" "$edit_position" || true
            continue
        fi
        if [[ "$chosen_action" == $'\034CATEGORY_DELETE\034'* ]]; then
            category_delete64="${chosen_action#$'\034CATEGORY_DELETE\034'}"
            [[ "$category_delete64" != *$'\t'* ]] || {
                report_prompt_error "Invalid category deletion request."
                continue
            }
            category=$(printf '%s' "$category_delete64" | base64 -d 2>/dev/null) || {
                report_prompt_error "Invalid category deletion encoding."
                continue
            }
            delete_prompt_category "$category" || true
            continue
        fi
        PROMPT_CATEGORY="$chosen_action"
        if [[ "$chosen_action" == "Add Prompt" ]]; then
            add_custom_prompt
            [[ "$?" -eq 2 ]] && return 0
            continue
        fi
        if [[ "$chosen_action" == "$GIT_PROMPTS_ACTION" ]]; then
            show_git_prompts_menu
            [[ "$?" -eq 2 ]] && return 0
            continue
        fi
        if [[ "$chosen_action" == "$AGENTS_PROMPTS_ACTION" ]]; then
            show_agents_prompts_menu
            [[ "$?" -eq 2 ]] && return 0
            continue
        fi

        if [[ "$chosen_action" == "$FILEPATH_PROMPTS_ACTION" ]]; then
            show_filepath_prompts_menu
            [[ "$?" -eq 2 ]] && return 0
            continue
        fi

        if [[ "$chosen_action" == "$STATE_PROMPTS_ACTION" ]]; then
            show_state_prompts_menu
            [[ "$?" -eq 2 ]] && return 0
            continue
        fi

        if [[ "$chosen_action" == "$AGENT_REPORT_PROMPTS_ACTION" ]]; then
            show_agent_report_prompts_menu
            [[ "$?" -eq 2 ]] && return 0
            continue
        fi

        if [[ "$chosen_action" == "$TASK_PLAN_PROMPTS_ACTION" ]]; then
            show_task_plan_prompts_menu
            [[ "$?" -eq 2 ]] && return 0
            continue
        fi

        if [[ "$chosen_action" == "$MARKDOWN_PROMPTS_ACTION" ]]; then
            show_markdown_prompts_menu
            [[ "$?" -eq 2 ]] && return 0
            continue
        fi

        if [[ "$chosen_action" == "$CPP_PROMPTS_ACTION" ]]; then
            show_cpp_prompts_menu
            [[ "$?" -eq 2 ]] && return 0
            continue
        fi

        if [[ "$chosen_action" == "$CFD_PROMPTS_ACTION" ]]; then
            show_cfd_prompts_menu
            [[ "$?" -eq 2 ]] && return 0
            continue
        fi

        if [[ "$chosen_action" == "$FILE_OPERATIONS_PROMPTS_ACTION" ]]; then
            show_file_operations_menu
            [[ "$?" -eq 2 ]] && return 0
            continue
        fi

        if [[ "$chosen_action" == "$THEORY_GUIDE_PROMPTS_ACTION" ]]; then
            show_theory_guide_sections_menu
            [[ "$?" -eq 2 ]] && return 0
            continue
        fi

        local saved_choice category_found=0 category_entry
        for category_entry in "${PROMPT_CATEGORIES[@]}"; do
            [[ "$chosen_action" == "$category_entry" ]] && category_found=1 && break
        done
        ((category_found)) || return 0
        saved_choice=$(show_prompt_submenu "$chosen_action:") || continue
        handle_prompt_submenu_selection "$saved_choice"
        case "$?" in
            2) return 0 ;;
            3) continue ;;
        esac
    done
}

# Generate a standard path description based on TYPE and LABEL.
make_raw_desc() {
    local t="$1"
    local l="$2"
    local p="$3"
    local noun="file"

    case "$t" in
        CLASS|FUNCTION) noun="files" ;;
    esac

    printf '%s %s in the path: `%s`' "$l" "$noun" "$p"
}

# Build menu entries from the selected file.
get_file_menu_list() {
    awk -F'|' '
    BEGIN { OFS = " | " }

    /^[[:space:]]*#/ { next }
    /^[[:space:]]*-+/ { next }
    /^[[:space:]]*=+/ { next }
    /^[[:space:]]*$/ { next }

    {
        gsub(/^[[:space:]]+|[[:space:]]+$/, "", $1)
        gsub(/^[[:space:]]+|[[:space:]]+$/, "", $2)
        gsub(/^[[:space:]]+|[[:space:]]+$/, "", $3)

        if ($1 != "" && $2 != "" && $3 != "") {
            print $1, $2, $3
        } else if ($1 != "") {
            print "<<RAW>>", $0, $0
        }
    }' "$FILE_PATH"
}

trim() {
    local -n value_ref="$1"
    value_ref="${value_ref#"${value_ref%%[![:space:]]*}"}"
    value_ref="${value_ref%"${value_ref##*[![:space:]]}"}"
}

parse_menu_line() {
    local line="$1"
    local -n type_ref="$2"
    local -n label_ref="$3"
    local -n path_ref="$4"

    IFS='|' read -r type_ref label_ref path_ref <<< "$line"

    trim "$2"
    trim "$3"
    trim "$4"
}

describe_menu_line() {
    local line="$1"
    local type label path

    parse_menu_line "$line" type label path

    if [[ "$type" == "<<RAW>>" ]]; then
        printf '%s' "$path"
    else
        make_raw_desc "$type" "$label" "$path"
    fi
}

show_remove_prompt() {
    local target_paths

    target_paths=$(select_prompt_target_files "remove") || return 0
    SELECTION_SUMMARY="remove (Group 1 of 1): $target_paths"
    if [[ "$target_paths" == *" And "* ]]; then
        REMOVE_MESSAGE="Safely remove the following files using \`git rm\` so Git properly stages the deletions, and verify with \`git status\`: $target_paths."
    else
        REMOVE_MESSAGE="Safely remove '$target_paths' file using \`git rm\` so Git properly stages the deletion, and verify with \`git status\`."
    fi

    copy_and_paste_prompt "$REMOVE_MESSAGE"
}

show_rename_prompt() {
    local selected_line current_desc target_path new_name rename_desc=""
    local next_action selected_type selected_label

    while true; do
        if [[ -n "$FILE_PATH" ]]; then
            selected_line=$(
                printf '%s\n' "$FILE_MENU_LIST" |
                    rofi -dmenu -i -no-custom -p "Select file to rename:" -matching normal
            ) || exit 0
            [[ -n "$selected_line" ]] || exit 0

            current_desc=$(describe_menu_line "$selected_line")
            parse_menu_line "$selected_line" selected_type selected_label target_path
        else
            target_path=$(rofi -dmenu -p "Enter file path to rename:" </dev/null) || exit 0
            target_path=$(trim_input "$target_path")
            [[ -n "$target_path" ]] || exit 0
            current_desc="$target_path"
        fi

        new_name=$(rofi -dmenu -p "Enter new name for $target_path:" </dev/null) || exit 0
        new_name=$(trim_input "$new_name")
        [[ -n "$new_name" ]] || exit 0

        if [[ -n "$rename_desc" ]]; then
            rename_desc+=" And "
        fi
        rename_desc+="$current_desc to \`$new_name\`"

        next_action=$(
            printf '%s\n' "1. Add File" "2. Done" |
                rofi -dmenu -i -no-custom -p "Select another file or finish:" -matching fuzzy
        )

        case "$next_action" in
            "1. Add File") ;;
            "2. Done") break ;;
            *) exit 0 ;;
        esac
    done

    RENAME_MESSAGE="Rename $rename_desc using \`git mv\` so Git tracks each rename without losing history. Then verify with \`git status\`."
    copy_and_paste_prompt "$RENAME_MESSAGE"
}

show_move_prompt() {
    local selected_line current_desc target_path new_path move_desc=""
    local next_action selected_type selected_label

    while true; do
        if [[ -n "$FILE_PATH" ]]; then
            selected_line=$(
                printf '%s\n' "$FILE_MENU_LIST" |
                    rofi -dmenu -i -no-custom -p "Select file to move:" -matching normal
            ) || exit 0
            [[ -n "$selected_line" ]] || exit 0

            current_desc=$(describe_menu_line "$selected_line")
            parse_menu_line "$selected_line" selected_type selected_label target_path
        else
            target_path=$(rofi -dmenu -p "Enter file path to move:" </dev/null) || exit 0
            target_path=$(trim_input "$target_path")
            [[ -n "$target_path" ]] || exit 0
            current_desc="$target_path"
        fi

        new_path=$(rofi -dmenu -p "Enter new path for $target_path:" </dev/null) || exit 0
        new_path=$(trim_input "$new_path")
        [[ -n "$new_path" ]] || exit 0

        if [[ -n "$move_desc" ]]; then
            move_desc+=" And "
        fi
        move_desc+="$current_desc to \`$new_path\`"

        next_action=$(
            printf '%s\n' "1. Add File" "2. Done" |
                rofi -dmenu -i -no-custom -p "Select another file or finish:" -matching fuzzy
        )

        case "$next_action" in
            "1. Add File") ;;
            "2. Done") break ;;
            *) exit 0 ;;
        esac
    done

    MOVE_MESSAGE="Move $move_desc using \`git mv\` so Git tracks each move as a rename without losing history. Then verify with \`git status\`."
    copy_and_paste_prompt "$MOVE_MESSAGE"
}

if [[ -z "$FILE_PATH" ]]; then

    CHOSEN_NO_LIST_ACTION=$(
        printf '%s\n' "$PROMPTS_ACTION" |
            rofi -dmenu -i -no-custom -p "No file list found:" -matching fuzzy
    )
    case "$CHOSEN_NO_LIST_ACTION" in
        "$PROMPTS_ACTION") show_prompts_menu || exit 1 ;;
        *) exit 0 ;;
    esac
    [[ "$PIPELINE_SELECTED" -eq 1 ]] || exit 0
fi

# Normalize the file list once and reuse the same snapshot in every menu.
# A new invocation reloads the list after project-list updates.
if [[ -n "$FILE_PATH" ]]; then
    FILE_MENU_LIST=$(get_file_menu_list)
else
    FILE_MENU_LIST=""
fi
select_root_files() {
    local -a items=()
    local -a manager_args=()
    local manager_root64=""
    items+=("$PROMPTS_ACTION")
    if [[ -n "$FILE_PATH" ]]; then
        manager_root64=$(printf '%s' "$(dirname -- "$FILE_PATH")" | base64 -w 0)
        manager_args=(-source-management-root "$manager_root64")
    fi
    while IFS= read -r line; do
        [[ -n "$line" ]] && items+=("$line")
    done <<< "$FILE_MENU_LIST"

    printf '%s\n' "${items[@]}" |
        rofi -dmenu -i -no-custom -multi-select -multi-start 1 \
            -group "root files" -p "Select File or Action:" -matching normal \
            "${manager_args[@]}"
}

# The initial mixed menu uses the shared multi-selection controller for file
# rows while Prompts remains an ordinary single-choice row.
SELECTED_LINES=$(select_root_files) || exit 0
[[ -n "$SELECTED_LINES" ]] || exit 0

source_catalog_marker=$'\n\034PICKER_SOURCE_CATALOG\034\n'
source_diagnostics_marker=$'\n\034PICKER_SOURCE_DIAGNOSTICS\034'
if [[ "$SELECTED_LINES" == *"$source_catalog_marker"* ]]; then
    source_catalog_payload="${SELECTED_LINES#*"$source_catalog_marker"}"
    SOURCE_CATALOG_DIAGNOSTICS="${source_catalog_payload#*"$source_diagnostics_marker"}"
    SOURCE_CATALOG_JSON="${source_catalog_payload%%"$source_diagnostics_marker"*}"
    SELECTED_LINES="${SELECTED_LINES%%"$source_catalog_marker"*}"
    while IFS= read -r diagnostic; do
        [[ -n "$diagnostic" ]] && printf 'Prompt Picker source catalog: %s\n' "$diagnostic" >&2
    done <<< "$SOURCE_CATALOG_DIAGNOSTICS"
fi

# The source manager can update the selected root while the root action menu
# remains open. Load the catalog only after that menu returns so prompt flows
# always see the latest manifest.
if [[ -n "$FILE_PATH" ]]; then
    if [[ -z "${SOURCE_CATALOG_JSON:-}" ]]; then
        if ! SOURCE_CATALOG_JSON=$(python3 "$SCRIPT_DIR/source_catalog.py" --root "$(dirname -- "$FILE_PATH")"); then
            report_prompt_error "Could not load the source catalog for $(dirname -- "$FILE_PATH")."
            exit 0
        fi
    fi
    if ! catalog_load_items; then
        report_prompt_error "Could not prepare source items for $(dirname -- "$FILE_PATH")."
        exit 0
    fi
    THEORY_GUIDE_INDEX="$(dirname -- "$FILE_PATH")/Theory_Guide_Sections.md"
    [[ -f "$THEORY_GUIDE_INDEX" && -f "$(dirname -- "$FILE_PATH")/Theory_Guide.md" ]] || THEORY_GUIDE_INDEX=""
fi

if [[ "$SELECTED_LINES" == "$PROMPTS_ACTION" ]]; then
    show_prompts_menu || exit 1
    [[ "$PIPELINE_SELECTED" -eq 1 ]] || exit 0
else
    while IFS= read -r SELECTED_LINE; do
        [[ -n "$SELECTED_LINE" ]] || continue
        CURRENT_DESC=$(describe_menu_line "$SELECTED_LINE")
        if [[ -n "$TARGET_DESC" ]]; then TARGET_DESC+=" And $CURRENT_DESC"; else TARGET_DESC="$CURRENT_DESC"; fi
        ((SELECTED_COUNT += 1))
    done <<< "$SELECTED_LINES"
    FINAL_PROMPT="Selected files: $TARGET_DESC."
    copy_and_paste_prompt "$FINAL_PROMPT" 0 || exit 1
    exit 0
fi

FINAL_PROMPT=""

case "$CHOSEN_ACTION" in
    *"ApexFVM: The 5-Stage C++ Performance Pipeline for Project"*)
        APEXFVM_STAGES=(
            "Stage 1: Heap Memory Audit & Pre-allocation"
            "Stage 2: Reference Pass & Move Semantics Optimization"
            "Stage 3: Compile-Time Optimizations (constexpr & Inline)"
            "Stage 4: Compiler & CMake Optimization Flags"
            "Stage 5: Cache Locality & Data Layout Optimization"
        )

        CHOSEN_STAGE=$(
            printf '%s\n' "${APEXFVM_STAGES[@]}" |
                rofi -dmenu -i -no-custom -p "ApexFVM Stage for target:" -matching fuzzy
        )

        [[ -n "$CHOSEN_STAGE" ]] || exit 0

        case "$CHOSEN_STAGE" in
            "Stage 1: Heap Memory Audit & Pre-allocation")
                FINAL_PROMPT=$(cat <<'PROMPT'
Act as an expert C++ performance engineer specializing in Computational Fluid Dynamics (CFD) and high-performance computing (HPC).

Please review the provided project codebase, specifically focusing on the time loops, solver iterations, and frequently called step functions.

Your tasks for this first stage are:
1. Identify any dynamic memory allocations occurring inside time loops or frequent function calls (e.g., using `new`, `malloc`, or instantiating/resizing `std::vector` and other containers dynamically).
2. Propose refactoring strategies to eliminate these runtime allocations by shifting them to a pre-allocation (initialization) phase outside the loops.
3. Ensure that data structures are reused across time steps using proper references or pointer swapping (e.g., `std::swap`) to maintain 100% memory locality and avoid memory fragmentation.
4. Provide concrete code snippets/diffs for any flagged violations.

Do not focus on micro-optimizations or compiler flags yet; keep your strict focus entirely on Heap memory management and pre-allocation within the time-marching loops.
PROMPT
)
                ;;
            "Stage 2: Reference Pass & Move Semantics Optimization")
                FINAL_PROMPT=$(cat <<'PROMPT'
Act as an expert C++ performance engineer specializing in Computational Fluid Dynamics (CFD) and modern C++ (C++17/20).

Please review the codebase, specifically focusing on function signatures, method parameters, and return types across the FVM solver classes and utility modules.

Your tasks for this second stage are:
1. Identify any instances where large data structures (such as `std::vector`, custom mesh grids, or field matrices) are passed to functions or returned by **value**, which triggers expensive and unnecessary deep copies.
2. Refactor these signatures to pass by reference (`const T&` for read-only access, or `T&` when modification is required) or leverage Move Semantics (`std::move`) where resource ownership transfer is intended.
3. Enforce strict `const`-correctness across member functions to prevent accidental modifications and assist the compiler in optimization.
4. Provide clear before-and-after code snippets or diffs for the refactored functions.

Do not touch CMake flags or Heap allocation loops yet; keep your strict focus entirely on function parameter passing, references, and eliminating redundant copying overhead.
PROMPT
)
                ;;
            "Stage 3: Compile-Time Optimizations (constexpr & Inline)")
                FINAL_PROMPT=$(cat <<'PROMPT'
Act as an expert C++ performance engineer specializing in Computational Fluid Dynamics (CFD) and modern C++ (C++17/20) optimization.

Please review the codebase, focusing on physical/mathematical constants, configuration parameters, and small, frequently-called helper functions or accessor methods (e.g., cell-indexing formulas, boundary check functions, or interpolation utilities).

Your tasks for this third stage are:
1. Identify constants, configuration variables, or lookup calculations that can be evaluated at compile-time using `constexpr` (or `consteval` if applicable) to embed values directly into machine instructions and eliminate runtime overhead.
2. Spot small, performance-critical helper functions called inside heavy loops and suggest `inline` specifiers (or rely on compiler heuristics where appropriate) to eliminate function-call stack frame overhead.
3. Ensure proper usage of `const` member functions and compile-time expressions to help the compiler optimize instruction paths.
4. Provide precise code snippets or diffs showing the applied changes.

Do not focus on Heap allocations or function parameter copying yet; keep your strict focus entirely on compile-time evaluation (`constexpr`) and function inlining.
PROMPT
)
                ;;
            "Stage 4: Compiler & CMake Optimization Flags")
                FINAL_PROMPT=$(cat <<'PROMPT'
Act as an expert Build and Performance Engineer specializing in modern CMake, GCC/Clang compilers, and High-Performance Computing (HPC) workflows.

Please review the project's `CMakeLists.txt` and any related build configuration files, specifically focusing on release build modes, compiler optimization flags, and link-time optimizations.

Your tasks for this fourth stage are:
1. Review the existing compiler flags and ensure there is a clean distinction between `Debug` and `Release` build configurations.
2. Inject high-performance optimization flags for the `Release` profile targeting GCC/Clang (e.g., `-O3`, `-march=native` to leverage local CPU architecture instruction sets like AVX/SSE, and `-flto` for Link-Time Optimization).
3. Check and configure appropriate warning levels (e.g., `-Wall -Wextra`) to catch potential issues early without hurting execution speed.
4. Provide the updated `CMakeLists.txt` snippets or complete blocks with clear explanations for each flag added.

Do not focus on source code refactoring, heap management, or inline functions here; keep your strict focus entirely on CMake configuration, build types, and hardware-specific compiler optimization flags.
PROMPT
)
                ;;
            "Stage 5: Cache Locality & Data Layout Optimization")
                FINAL_PROMPT=$(cat <<'PROMPT'
Act as an expert C++ performance engineer specializing in High-Performance Computing (HPC), memory hierarchies, and Computational Fluid Dynamics (CFD).

Please review the codebase, specifically focusing on multi-dimensional data structures (such as grids, matrices, or fields for velocity, pressure, etc.) and how nested loops traverse these arrays.

Your tasks for this fifth and final stage are:
1. Identify how multi-dimensional grids are represented (e.g., flattened 1D arrays vs nested `std::vector<std::vector<double>>`) and ensure continuous, contiguous memory allocation.
2. Verify memory access patterns (Row-Major vs Column-Major order) to ensure stride-1 sequential access, maximizing spatial locality and preventing CPU cache misses.
3. Restructure loop nests or array indexing formulas where necessary so that inner loops access contiguous memory cells in cache lines.
4. Provide concrete code snippets or refactored array-access implementations highlighting the performance gains.

Do not focus on basic parameter passing or CMake flags here; keep your strict focus entirely on cache locality, data layout, and memory access patterns.
PROMPT
)
                ;;
            *)
                exit 1
                ;;
        esac
        ;;
    *"The 3-Stage C++ Performance Pipeline for Class"*)
        CLASS_STAGES=(
            "Stage 1: Memory Encapsulation & Rule of Five"
            "Stage 2: Accessor APIs, Const-Overloading & Inlining"
            "Stage 3: Template Architecture & Zero-Virtual Overhead"
        )

        CHOSEN_STAGE=$(
            printf '%s\n' "${CLASS_STAGES[@]}" |
                rofi -dmenu -i -no-custom -p "Class Pipeline Stage for target:" -matching fuzzy
        )

        [[ -n "$CHOSEN_STAGE" ]] || exit 0

        case "$CHOSEN_STAGE" in
            "Stage 1: Memory Encapsulation & Rule of Five")
                FINAL_PROMPT=$(cat <<'PROMPT'
Act as an expert C++ systems engineer specializing in high-performance computing (HPC) and Computational Fluid Dynamics (CFD).

Please inspect the provided C++ class implementation (header and source files) with a strict focus on memory layout and resource management:

1. Verify that numerical data buffers (e.g., matrix entries, grid coordinates, field arrays) are stored in continuous, contiguous memory (prefer contiguous structures like flattened std::vector or raw managed buffers over fragmented pointer-to-pointer or jagged array designs).
2. Audit compliance with the Rule of Zero / Rule of Five: if the class directly manages raw dynamic resources, ensure explicit, non-throwing move operations (move constructor and move assignment operator marked noexcept) are correctly implemented.
3. Guard against accidental deep copies: determine whether copy constructors and copy assignment operators should be marked `= delete` or carefully controlled to prevent catastrophic performance hits in computational pipelines.
4. Show refactored code snippets demonstrating proper encapsulation, contiguous buffer usage, and efficient move semantics.

Do not focus on indexing methods, templates, or external compiler flags in this step. Focus purely on internal memory organization and class lifecycle mechanics.
PROMPT
)
                ;;
            "Stage 2: Accessor APIs, Const-Overloading & Inlining")
                FINAL_PROMPT=$(cat <<'PROMPT'
Act as an expert C++ performance engineer specializing in low-overhead API design for scientific computing.

Review the member functions and indexing operators of this C++ class:

1. Audit accessor operators (e.g., operator[], operator(), value accessors) to ensure proper const/non-const overloading (`T&` for mutable access and `const T&` for read-only access) without redundant copies.
2. Ensure lightweight, performance-critical accessors and index calculation helpers are defined inline (or within the class definition) so the compiler can aggressively inline them and optimize address arithmetic.
3. Check and apply the `noexcept` specifier to all non-throwing accessors and arithmetic helper methods to assist compiler optimization and code generation.
4. Ensure member functions that do not alter the object's internal state are strictly marked `const`.

Provide concrete before-and-after code comparisons for accessors and indexing interfaces. Do not focus on memory allocation architecture or template organization here.
PROMPT
)
                ;;
            "Stage 3: Template Architecture & Zero-Virtual Overhead")
                FINAL_PROMPT=$(cat <<'PROMPT'
Act as a modern C++ software architect specializing in generic programming and CFD framework design.

Review the compilation structure, template design, and abstraction patterns of this C++ class:

1. Eliminate runtime polymorphism (virtual functions and vtables) from tight computational loops and inner mesh/field data classes. If polymorphism is required, recommend zero-overhead static polymorphism alternatives (such as CRTP).
2. Audit template structure: verify that templated class definitions and their member implementations are correctly placed in header files (`.h`/`.hpp` or dedicated `-impl.hpp` files) to prevent linker errors (`undefined reference`) and satisfy ODR.
3. Clean up header dependencies: use forward declarations where possible, remove unused `#include` directives from headers, and push non-templated implementation details into `.cpp` files to reduce compilation bloat.
4. Provide the refactored header/source structure ensuring clean separation, zero virtual dispatch overhead, and safe template instantiation.

Limit your review specifically to template separation, header hygiene, and the elimination of runtime virtual overhead.
PROMPT
)
                ;;
            *)
                exit 1
                ;;
        esac
        ;;
    *"The 3-Stage C++ Performance Pipeline for Function"*)
        FUNCTION_STAGES=(
            "Stage 1: Inlining & Compile-Time Evaluation"
            "Stage 2: Parameter Passing & Const-Correctness"
            "Stage 3: Header Hygiene & ODR Enforcement"
        )

        CHOSEN_STAGE=$(
            printf '%s\n' "${FUNCTION_STAGES[@]}" |
                rofi -dmenu -i -no-custom -p "Function Pipeline Stage for target:" -matching fuzzy
        )

        [[ -n "$CHOSEN_STAGE" ]] || exit 0

        case "$CHOSEN_STAGE" in
            "Stage 1: Inlining & Compile-Time Evaluation")
                FINAL_PROMPT=$(cat <<'PROMPT'
Act as an expert C++ performance engineer specializing in high-performance computing (HPC) and zero-overhead mathematical algorithms.

Please inspect the provided standalone functions or standalone module files with a strict focus on eliminating function call overhead and leveraging compile-time evaluation:

1. Identify small, performance-critical math or utility functions (e.g., interpolation helpers, distance formulas, grid metric evaluations) and ensure they are marked with the `inline` specifier to allow the compiler to substitute their bodies directly at call sites.
2. Verify if input parameters or constant factors are known at compile-time (e.g., fixed grid dimensions, physical constants, static configuration coefficients) and refactor those functions to use `constexpr` so computations are fully resolved during compilation and completely bypassed at runtime.
3. Show refactored code snippets demonstrating proper use of `inline` and `constexpr` to optimize code generation for the CPU pipeline.

Do not focus on parameter passing by reference, exception handling specs, or header-include hygiene in this step. Focus purely on inlining and compile-time evaluation.
PROMPT
)
                ;;
            "Stage 2: Parameter Passing & Const-Correctness")
                FINAL_PROMPT=$(cat <<'PROMPT'
Act as an expert C++ software engineer specializing in low-level memory efficiency and robust API design for scientific computing.

Review the function signatures and parameter passing mechanics in this C++ module:

1. Audit parameter types: ensure large data structures, fields, arrays, or custom objects are never passed by-value, enforcing pass-by-reference-to-const (`const T&`) to prevent heavy, redundant memory copying.
2. Apply the `noexcept` specifier to all non-throwing mathematical and low-level computational functions, allowing the compiler to generate optimized assembly code without exception-handling overhead.
3. Ensure strict `const`-correctness across all input arguments and helper functions to maintain safe, predictable state management.
4. Provide concrete before-and-after code comparisons for function signatures demonstrating efficient memory handling and optimized specifiers.

Do not focus on inlining thresholds, compile-time evaluation, or header-include dependencies here. Focus exclusively on parameter passing and safety specifiers.
PROMPT
)
                ;;
            "Stage 3: Header Hygiene & ODR Enforcement")
                FINAL_PROMPT=$(cat <<'PROMPT'
Act as an expert C++ systems architect specializing in compilation speed, linkage mechanics, and header-only library design.

Review the structure, inclusion guards, and linkage of standalone functions implemented within header files (`.h` or `.hpp`):

1. Enforce the One Definition Rule (ODR): ensure all standalone functions defined directly inside header files are explicitly marked `inline` (or `static` where appropriate) to prevent multiple-definition linker errors when included across multiple translation units.
2. Audit header file hygiene: clean up unused or redundant `#include` directives, prevent circular dependencies, and use forward declarations wherever possible to reduce compilation bloat and speed up build times.
3. Provide the refactored header structure guaranteeing linker safety, clean dependencies, and optimal compilation performance.

Limit your review strictly to header hygiene, ODR enforcement for header-defined functions, and compilation dependency management.
PROMPT
)
                ;;
            *)
                exit 1
                ;;
        esac
        ;;
    "1. None (Just Paste File Path)"|"3. Done")
        FINAL_PROMPT=""
        ;;
    *)
        exit 1
        ;;
esac

# Copy the prompt to the clipboard and paste it into the original window.
copy_and_paste_prompt "$FINAL_PROMPT" || exit 1
