#!/usr/bin/env bash

# Catalog-driven project context and prompt picker
# Standalone use: chmod +x prompt_picker.sh && ./prompt_picker.sh

SCRIPT_PATH="$(readlink -f -- "${BASH_SOURCE[0]}")" || exit 1
SCRIPT_DIR="$(dirname -- "$SCRIPT_PATH")"

is_content_format() {
    [[ " $CONTENT_FORMAT_IDS " == *" $1 "* ]]
}

startup_trace() {
    [[ -n "${PICKER_STARTUP_TRACE:-}" ]] || return 0
    printf 'prompt-picker startup %s %s\n' "$(date +%s.%N)" "$1" >&2
}

migrate_category_order() {
    local directory="$1" catalog="$1/custom-prompts.tsv" sidecar="$1/category-order.tsv" lock_fd
    [[ -f "$sidecar" ]] || return 0
    exec {lock_fd}>"$directory/.lock" && flock -x "$lock_fd" || return 1
    if [[ -f "$sidecar" ]]; then
        if LC_ALL=C grep -qE '^#(GROUP|MEMBER)' "$catalog" &&
            ! python3 "$SCRIPT_DIR/prompt_groups.py" "$catalog"; then
            exec {lock_fd}>&-
            return 1
        fi
        python3 - "$catalog" "$sidecar" <<'PY'
import base64
import os
from pathlib import Path
import sys
import tempfile

catalog, sidecar = map(Path, sys.argv[1:])
try:
    rows = catalog.read_text(encoding='utf-8').splitlines()
    backup = sidecar.with_name(sidecar.name + '.migrated.bak')
    if backup.exists():
        raise FileExistsError(f'migration backup already exists: {backup}')
    ordered = []
    names = set()
    for encoded in sidecar.read_text(encoding='utf-8').splitlines():
        name = base64.b64decode(encoded, validate=True).decode('utf-8')
        if not name.strip() or any(ord(char) < 32 or ord(char) == 127 for char in name) or name in names:
            raise ValueError('invalid category order')
        names.add(name)
        ordered.append(encoded)
    for row in rows:
        fields = row.split('\t')
        if fields[0] == '#CATEGORY':
            if len(fields) != 2:
                raise ValueError('invalid category record')
            name = base64.b64decode(fields[1], validate=True).decode('utf-8')
            if not name.strip() or any(ord(char) < 32 or ord(char) == 127 for char in name):
                raise ValueError('invalid category record')
            if name not in names:
                names.add(name)
                ordered.append(fields[1])
    contents = ''.join('#CATEGORY\t' + name + '\n' for name in ordered)
    contents += ''.join(row + '\n' for row in rows if not row.startswith('#CATEGORY\t'))
    fd, temporary = tempfile.mkstemp(prefix='.catalog-migration.', dir=catalog.parent)
    try:
        with os.fdopen(fd, 'w', encoding='utf-8') as stream:
            stream.write(contents)
        os.replace(temporary, catalog)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)
    sidecar.rename(backup)
except (OSError, UnicodeError, ValueError) as error:
    print(f'Could not migrate category ordering: {error}', file=sys.stderr)
    raise SystemExit(1)
PY
        local result=$?
        exec {lock_fd}>&-
        return "$result"
    fi
    exec {lock_fd}>&-
}

sync_default_prompts() {
    local source="${XDG_CONFIG_HOME:-$HOME/.config}/prompt-picker/custom-prompts.tsv"
    local destination="$SCRIPT_DIR/default-prompts.tsv" temporary lock_fd
    [[ -f "$source" ]] || { printf 'Prompt catalog does not exist: %s\n' "$source" >&2; return 1; }
    migrate_category_order "${source%/*}" || return 1
    exec {lock_fd}>"${source%/*}/.lock" || { printf 'Could not lock prompt storage.\n' >&2; return 1; }
    flock -x "$lock_fd" || { exec {lock_fd}>&-; printf 'Could not lock prompt storage.\n' >&2; return 1; }
    temporary=$(mktemp "$SCRIPT_DIR/.default-prompts.XXXXXXXXXXXX") || { exec {lock_fd}>&-; return 1; }
    if ! cp -- "$source" "$temporary"; then
        rm -f -- "$temporary"
        exec {lock_fd}>&-
        return 1
    fi
    if ! python3 - "$temporary" "$CONTENT_FORMAT_IDS" <<'PY'
from pathlib import Path
import sys

try:
    text = Path(sys.argv[1]).read_text(encoding='utf-8')
except (OSError, UnicodeError) as error:
    print(f'Could not read prompt catalog as UTF-8: {error}', file=sys.stderr)
    raise SystemExit(1)
categories = set()
for number, row in enumerate(text.splitlines(), 1):
    if row.startswith('#CATEGORY\t'):
        import base64
        try:
            fields = row.split('\t')
            assert len(fields) == 2
            category = base64.b64decode(fields[1], validate=True).decode('utf-8')
            assert category.strip() and not any(ord(char) < 32 or ord(char) == 127 for char in category)
            assert category not in categories
            categories.add(category)
        except (ValueError, UnicodeError, AssertionError):
            print(f'Invalid category catalog row {number}.', file=sys.stderr)
            raise SystemExit(1)
        continue
    if row.startswith(('#GROUP\t', '#MEMBER\t')):
        continue
    if row and len(row.split('\t')) not in (17, 18, 19, 20, 22, 27, 29, 30, 31, 33, 34):
        print(f'Invalid prompt catalog row {number}: expected a supported field count (17–34).', file=sys.stderr)
        raise SystemExit(1)
    if row:
        fields = row.split('\t')
        if len(fields) == 34 and (len(fields[33].split(',')) != 5 or
                                  any(value not in ('Yes', 'No') for value in fields[33].split(','))):
            print(f'Invalid optional components in catalog row {number}.', file=sys.stderr)
            raise SystemExit(1)
        if len(fields) >= 27 and any(value not in sys.argv[2].split() for value in fields[22:27]):
            print(f'Invalid prompt content format in catalog row {number}.', file=sys.stderr)
            raise SystemExit(1)
        if len(fields) >= 29 and (fields[27] not in ('manual', 'source', 'source_manual') or
                                  fields[28] not in ('tree', 'markdown', 'git_changed', 'git_branches')):
            print(f'Invalid User Input source in catalog row {number}.', file=sys.stderr)
            raise SystemExit(1)
        if len(fields) >= 30 and fields[29] not in ('Yes', 'No', 'Multi'):
            print(f'Invalid per-target input setting in catalog row {number}.', file=sys.stderr)
            raise SystemExit(1)
        if len(fields) >= 33 and fields[31] not in ('Yes', 'No', 'Multi'):
            print(f'Invalid per-target Reference setting in catalog row {number}.', file=sys.stderr)
            raise SystemExit(1)
PY
    then
        rm -f -- "$temporary"
        exec {lock_fd}>&-
        return 1
    fi
    if LC_ALL=C grep -qE '^#(GROUP|MEMBER)' "$temporary" &&
        ! python3 "$SCRIPT_DIR/prompt_groups.py" "$temporary"; then
        rm -f -- "$temporary"
        exec {lock_fd}>&-
        return 1
    fi
    if ! chmod 644 -- "$temporary" || ! mv -f -- "$temporary" "$destination"; then
        rm -f -- "$temporary"
        exec {lock_fd}>&-
        printf 'Could not export prompt catalog to %s\n' "$destination" >&2
        return 1
    fi
    exec {lock_fd}>&-
    printf 'Exported prompt catalog to %s\n' "$destination"
}

if [[ "${1:-}" == "--sync-default-prompts" ]]; then
    CONTENT_FORMAT_IDS=$(python3 -c 'import sys; sys.path.insert(0, sys.argv[1]); import prompt_assembly; print(" ".join(prompt_assembly.CONTENT_FORMATS))' "$SCRIPT_DIR") || exit 1
    sync_default_prompts || exit 1
    exit 0
fi

# Capture the active window on every external launch, before opening GTK.
if [[ "${1:-}" != "--worker" ]]; then
    startup_trace 'shell started'
    PICKER_ACTIVE_WIN=$(xdotool getactivewindow 2>/dev/null || true)
    PICKER_ACTIVE_TITLE=""
    PICKER_ACTIVE_PID=""
    if [[ -n "$PICKER_ACTIVE_WIN" ]]; then
        PICKER_ACTIVE_TITLE=$(xdotool getwindowname "$PICKER_ACTIVE_WIN" 2>/dev/null || true)
        PICKER_ACTIVE_PID=$(xdotool getwindowpid "$PICKER_ACTIVE_WIN" 2>/dev/null || true)
    fi
    startup_trace 'window captured'
    PICKER_LAUNCH_CWD="$PWD"
    export PICKER_ACTIVE_WIN PICKER_ACTIVE_TITLE PICKER_ACTIVE_PID PICKER_LAUNCH_CWD
    exec python3 "$SCRIPT_DIR/picker_ui.py" "$SCRIPT_PATH"
fi
shift
CONTENT_FORMAT_IDS=$(python3 -c 'import sys; sys.path.insert(0, sys.argv[1]); import prompt_assembly; print(" ".join(prompt_assembly.CONTENT_FORMATS))' "$SCRIPT_DIR") || exit 1
ACTIVE_WIN="${PICKER_ACTIVE_WIN:-}"
PICKER_PROJECT_ROOT="${PICKER_PROJECT_ROOT:-$PWD}"
if [[ -n "$PICKER_PROJECT_ROOT" && -d "$PICKER_PROJECT_ROOT" ]]; then
    cd -- "$PICKER_PROJECT_ROOT" || true
fi

PROJECT_CATALOG_LOADED=0
PROMPT_RUN_CANCELLED=No

# Send each menu request to the persistent window. The UI replays earlier
# answers when navigating backward, stopping before any prompt is generated.
rofi() {
    local status value argument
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
        [[ "$status" == 0 ]] || return 1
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

SELECTED_MARKDOWN_HEADINGS_BLOCK=""
SELECTED_MARKDOWN_HEADING_IDS=""
SELECTED_TARGET_FILE_PATHS=""
SELECTED_TARGET_ITEM_IDS=""
SELECTED_REFERENCE_ITEM_IDS=""
declare -a CATALOG_SOURCE_ORDER=() CATALOG_ITEM_ORDER=()
declare -A CATALOG_SOURCE_ID=() CATALOG_SOURCE_LABEL=() CATALOG_ITEM_SOURCE=()
declare -A CATALOG_ITEM_LABEL=() CATALOG_ITEM_ROLES=() CATALOG_ITEM_JSON=() CATALOG_ITEM_AVAILABLE_SOURCES=()
declare -A MODIFIED_PROMPTS=()
declare -A PROMPT_CATEGORY_PROMPT_COUNTS=()
declare -a PROMPT_EDIT_RECORD_FIELDS=()
PROMPT_INPUT_LABEL_DEFAULT="Enter your input:"
PROMPT_INPUT_PLACEHOLDER_DEFAULT="{{USER_INPUT}}"
PROMPT_INPUT_PLACEMENT_DEFAULT="bottom"
PROMPT_CONTEXT_PLACEMENT_DEFAULT="bottom"

report_prompt_error() {
    local message="$1"
    PROMPT_LAST_ERROR="$message"
    printf 'Prompt Picker error: %s\n' "$message" >&2
    if [[ "${STANDALONE_SOURCES:-0}" == 1 && -n "${MENU_BRIDGE_IN:-}" && -n "${MENU_BRIDGE_OUT:-}" ]]; then
        rofi -error-message "$message" -p 'Prompt Picker error:' </dev/null >/dev/null || true
    elif [[ "${PICKER_TEST_MODE:-0}" != 1 ]] && command -v notify-send >/dev/null 2>&1; then
        notify-send --wait "Prompt Picker error" "$message" -i dialog-error 2>/dev/null || true
    fi
}

catalog_load_items() {
    local rows row source_token source_label64 item_token item_label64 roles record64 available_sources
    local catalog_root="${PICKER_PROJECT_ROOT:-}"
    CATALOG_SOURCE_ORDER=()
    CATALOG_ITEM_ORDER=()
    CATALOG_SOURCE_ID=()
    CATALOG_SOURCE_LABEL=()
    CATALOG_ITEM_SOURCE=()
    CATALOG_ITEM_LABEL=()
    CATALOG_ITEM_ROLES=()
    CATALOG_ITEM_JSON=()
    CATALOG_ITEM_AVAILABLE_SOURCES=()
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
            ",".join(item.get("available_sources", ["tree"])),
            encoded(json.dumps(record, ensure_ascii=False, separators=(",", ":"))),
        )
        print("\t".join(fields))
    ' "${catalog_root:-$PICKER_PROJECT_ROOT}") || return 1

    while IFS=$'\t' read -r source_token source_id64 source_label64 item_token item_label64 roles available_sources record64; do
        [[ -n "$item_token" ]] || continue
        if [[ -z "${CATALOG_SOURCE_ID[$source_token]+x}" ]]; then
            CATALOG_SOURCE_ORDER+=("$source_token")
            CATALOG_SOURCE_ID["$source_token"]=$(printf '%s' "$source_id64" | base64 -d 2>/dev/null) || continue
            CATALOG_SOURCE_LABEL["$source_token"]=$(printf '%s' "$source_label64" | base64 -d 2>/dev/null) || continue
        fi
        CATALOG_ITEM_ORDER+=("$item_token")
        CATALOG_ITEM_SOURCE["$item_token"]="$source_token"
        CATALOG_ITEM_LABEL["$item_token"]=$(printf '%s' "$item_label64" | base64 -d 2>/dev/null) || continue
        CATALOG_ITEM_ROLES["$item_token"]="$roles"
        CATALOG_ITEM_AVAILABLE_SOURCES["$item_token"]="$available_sources"
        CATALOG_ITEM_JSON["$item_token"]=$(printf '%s' "$record64" | base64 -d 2>/dev/null) || continue
    done <<< "$rows"
}

load_project_catalog() {
    local project_root="${PICKER_PROJECT_ROOT:-}"
    ((PROJECT_CATALOG_LOADED)) && return 0
    PROJECT_CATALOG_LOADED=1

    [[ -n "$project_root" && -d "$project_root" ]] || return 0

    # Scan only after a selected prompt requests context. The result is cached
    # for this worker session, while every entity is eligible for both roles.
    if [[ -n "${MENU_BRIDGE_IN:-}" && -n "${MENU_BRIDGE_OUT:-}" ]]; then
        if ! SOURCE_CATALOG_JSON=$(rofi --scan-project "$project_root" </dev/null); then
            report_prompt_error "Could not scan the active project at $project_root."
            return 1
        fi
    elif ! SOURCE_CATALOG_JSON=$(python3 "$SCRIPT_DIR/project_candidate_scanner.py" --root "$project_root"); then
        report_prompt_error "Could not scan the active project at $project_root."
        return 1
    fi
    if ! catalog_load_items; then
        report_prompt_error "Could not prepare discovered project items for $project_root."
        return 1
    fi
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

catalog_item_matches_role() {
    local item_token="$1" role="$2"
    [[ ",${CATALOG_ITEM_ROLES[$item_token]:-}," == *",$role,"* ]]
}

catalog_source_has_items() {
    local source_token="$1" role="$2" item_token
    for item_token in "${CATALOG_ITEM_ORDER[@]}"; do
        [[ "${CATALOG_ITEM_SOURCE[$item_token]}" == "$source_token" ]] || continue
        catalog_item_matches_role "$item_token" "$role" && return 0
    done
    return 1
}

catalog_choice_rows() {
    local role="$1" source_token
    CATALOG_CHOICE_SOURCE_TOKENS=()
    CATALOG_CHOICE_SOURCE_LABELS=()
    for source_token in "${CATALOG_SOURCE_ORDER[@]}"; do
        if catalog_source_has_items "$source_token" "$role"; then
            CATALOG_CHOICE_SOURCE_TOKENS+=("$source_token")
            CATALOG_CHOICE_SOURCE_LABELS+=("${CATALOG_SOURCE_LABEL[$source_token]}")
        fi
    done
}

catalog_item_rows() {
    local source_token="$1" role="$2" item_token item_source="${3:-tree}"
    CATALOG_CHOICE_ITEM_TOKENS=()
    CATALOG_CHOICE_ITEM_LABELS=()
    for item_token in "${CATALOG_ITEM_ORDER[@]}"; do
        [[ "${CATALOG_ITEM_SOURCE[$item_token]}" == "$source_token" ]] || continue
        catalog_item_matches_role "$item_token" "$role" || continue
        [[ ",${CATALOG_ITEM_AVAILABLE_SOURCES[$item_token]:-tree}," == *",$item_source,"* ]] || continue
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
    local role="$1" ids="$2" include_section_guidance="${3:-No}" content_format="${4:-default}" records_json
    records_json=$(catalog_selection_json "$ids")
    if [[ "$include_section_guidance" == Yes ]]; then
        printf '%s' "$records_json" | python3 "$SCRIPT_DIR/prompt_assembly.py" \
            --format-context "$role" --include-section-guidance "$content_format"
    else
        printf '%s' "$records_json" | python3 "$SCRIPT_DIR/prompt_assembly.py" \
            --format-context "$role" "$content_format"
    fi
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

catalog_select_entities() {
    local role="$1" selection_label="$2" chooser_title="${3:-Select $role project items:}"
    local item_source="${4:-tree}"
    local -a tree_option=()
    [[ "$item_source" == directories ]] && tree_option=(-directory-tree)
    local token selected_ids="" source_token raw_selection choice_ids hierarchy
    local -a item_tokens=() item_labels=()

    CATALOG_SELECTED_ITEMS=""
    catalog_choice_rows "$role"
    for source_token in "${CATALOG_CHOICE_SOURCE_TOKENS[@]}"; do
        catalog_item_rows "$source_token" "$role" "$item_source"
        if ((${#CATALOG_CHOICE_ITEM_TOKENS[@]})); then
            item_tokens+=("${CATALOG_CHOICE_ITEM_TOKENS[@]}")
            item_labels+=("${CATALOG_CHOICE_ITEM_LABELS[@]}")
        fi
    done
    if ((${#item_tokens[@]} == 0)); then
        case "$item_source" in
            markdown) report_prompt_error "The active project contains no selectable Markdown files or sections." ;;
            git_changed) report_prompt_error "No Git changed files are available. Check that this project is a Git repository with readable changed files." ;;
            git_branches) report_prompt_error "No local Git branches are available. Check that this project is a Git repository with local branches." ;;
            *) report_prompt_error "The active project contains no selectable $role entities." ;;
        esac
        return 1
    fi
    choice_ids=$(picker_choice_ids_argument "${item_tokens[@]}")
    hierarchy=$(catalog_selection_json "$(printf '%s\n' "${item_tokens[@]}")" | base64 -w 0)
    raw_selection=$(printf '%s\n' "${item_labels[@]}" |
        rofi -dmenu -i -no-custom -multi-select -choice-ids "$choice_ids" -candidate-hierarchy "$hierarchy" \
            -group "$selection_label" -p "$chooser_title" -matching normal "${tree_option[@]}") || return 1
    while IFS= read -r token; do
        [[ -n "$token" && -n "${CATALOG_ITEM_JSON[$token]+x}" ]] || continue
        catalog_item_matches_role "$token" "$role" || continue
        [[ ",${CATALOG_ITEM_AVAILABLE_SOURCES[$token]:-tree}," == *",$item_source,"* ]] || continue
        case $'\n'"$selected_ids"$'\n' in
            *$'\n'"$token"$'\n'*) ;;
            *) selected_ids+="${selected_ids:+$'\n'}$token" ;;
        esac
    done <<< "$raw_selection"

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
    if [[ "${4:-1}" == 1 ]]; then
        confirmation=$(printf '%s\n' "Generate prompt" | rofi "${confirmation_args[@]}") || return 1
        case "$confirmation" in
            "Generate prompt") ;;
            *) return 1 ;;
        esac
    fi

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
            report_prompt_error 'Could not focus the original window; the content is on the clipboard.'
            return 1
        fi
        sleep 0.05
        focused_win=$(xdotool getactivewindow 2>/dev/null || true)
        if [[ "$focused_win" != "$ACTIVE_WIN" ]]; then
            report_prompt_error 'Focus changed before paste; the content is on the clipboard.'
            return 1
        fi
        if ! xdotool key --clearmodifiers "$paste_key" 2>/dev/null; then
            report_prompt_error 'Could not paste the content; it is on the clipboard.'
            return 1
        fi
    fi
}

make_selected_target_reference_block() {
    local block=""
    if [[ -n "$SELECTED_TARGET_ITEM_IDS" ]]; then
        block=$(make_catalog_entity_block target "$SELECTED_TARGET_ITEM_IDS" Yes)
    fi
    if [[ -n "$SELECTED_REFERENCE_ITEM_IDS" ]]; then
        [[ -n "$block" ]] && block+=$'\n\n'
        block+=$(make_catalog_entity_block reference "$SELECTED_REFERENCE_ITEM_IDS" Yes)
    fi
    printf '%s' "$block"
}

make_sync_entities_block() {
    local item_ids="$1" role="${2:-target}" content_format="${3:-default}"
    if [[ -n "$item_ids" ]]; then
        make_catalog_entity_block "$role" "$item_ids" No "$content_format"
    fi
}

# TSV columns: id, base64 category, base64 name, targets, legacy target source,
# references, legacy reference source, base64 body, User Input flag, base64
# input label, base64 placeholder token, three reserved legacy columns,
# git_diff, git_status, a reserved legacy column, item_source, another reserved
# legacy column, optional reference_item_source, optional
# target_label and reference_label, then Target, Reference, User Input,
# Git Diff, and Git Status content formats. Keep source-named columns for compatibility;
# dynamic selections come from the active tree and the role-specific item sources filter them.
# Older rows default Git Status to disabled. Legacy columns are ignored.
custom_prompt_storage() {
    CUSTOM_PROMPT_DIR="${XDG_CONFIG_HOME:-$HOME/.config}/prompt-picker"
    CUSTOM_PROMPT_DB="$CUSTOM_PROMPT_DIR/custom-prompts.tsv"
    CATEGORY_ORDER_DB="$CUSTOM_PROMPT_DIR/category-order.tsv"
    local utility temporary seed_file="$SCRIPT_DIR/default-prompts.tsv"
    for utility in base64 flock mktemp mv cp; do
        if ! command -v "$utility" >/dev/null 2>&1; then
            report_prompt_error "Custom prompts require $utility."
            return 1
        fi
    done
    (umask 077; mkdir -p -- "$CUSTOM_PROMPT_DIR") || {
        report_prompt_error "Could not create prompt configuration directory."
        return 1
    }
    if [[ ! -e "$CUSTOM_PROMPT_DB" ]]; then
        [[ -f "$seed_file" ]] || {
            report_prompt_error "The prompt catalog seed is missing: $seed_file"
            return 1
        }
        temporary=$(mktemp "$CUSTOM_PROMPT_DIR/.custom-prompts-seed.XXXXXXXXXXXX") || {
            report_prompt_error "Could not create a temporary prompt catalog."
            return 1
        }
        if ! cp -- "$seed_file" "$temporary"; then
            rm -f -- "$temporary"
            report_prompt_error "Could not copy the prompt catalog seed."
            return 1
        fi
        if LC_ALL=C grep -qE '^#(GROUP|MEMBER)' "$temporary" &&
            ! python3 "$SCRIPT_DIR/prompt_groups.py" "$temporary"; then
            rm -f -- "$temporary"
            report_prompt_error "Invalid group metadata in prompt catalog seed."
            return 1
        fi
        chmod 600 -- "$temporary" || { rm -f -- "$temporary"; return 1; }
        if [[ ! -e "$CUSTOM_PROMPT_DB" ]]; then
            mv -n -- "$temporary" "$CUSTOM_PROMPT_DB" || {
                rm -f -- "$temporary"
                report_prompt_error "Could not initialize the prompt catalog."
                return 1
            }
        fi
        rm -f -- "$temporary"
    fi
    [[ ! -f "$CATEGORY_ORDER_DB" ]] || migrate_category_order "$CUSTOM_PROMPT_DIR" || return 1
}

CUSTOM_PROMPT_CACHE_PATH=""
CUSTOM_PROMPT_CACHE_SIGNATURE=""
CUSTOM_PROMPT_CACHE_CONTENTS=""

load_custom_prompts() {
    local id category64 name64 targets target_source references reference_source body64 reference_source_suffix
    local requires_user_input input_prompt_label64 input_placeholder64 input_placement
    local target_placement reference_placement git_diff git_status git_status_placement item_source git_diff_placement reference_item_source target_label64 reference_label64 target_format reference_format input_format git_diff_format git_status_format input_mode input_item_source per_target_user_input mapping_operator extra category name
    local reference_per_target reference_mapping_operator optional_components
    local -A decoded_categories=() validated_encodings=()
    CUSTOM_IDS=(); CUSTOM_CATEGORIES=(); CUSTOM_NAMES=(); CUSTOM_RECORDS=(); GROUP_RECORDS=(); MEMBER_RECORDS=()
    custom_prompt_storage || return 1
    local CUSTOM_PROMPT_DB="${CUSTOM_PROMPT_READ_OVERRIDE:-$CUSTOM_PROMPT_DB}"
    [[ -f "$CUSTOM_PROMPT_DB" ]] || return 0
    # Keep the serialized catalog in this long-lived Bash worker. Stat the
    # file on each request so edits made by another picker process are seen.
    local signature
    signature=$(stat -c '%d:%i:%s:%Y:%y' -- "$CUSTOM_PROMPT_DB") || return 1
    if [[ "$CUSTOM_PROMPT_CACHE_PATH" != "$CUSTOM_PROMPT_DB" ||
          "$CUSTOM_PROMPT_CACHE_SIGNATURE" != "$signature" ]]; then
        if LC_ALL=C grep -qE '^#(GROUP|MEMBER)' "$CUSTOM_PROMPT_DB" &&
            ! python3 "$SCRIPT_DIR/prompt_groups.py" "$CUSTOM_PROMPT_DB"; then
            report_prompt_error "Invalid saved group metadata."
            return 1
        fi
        CUSTOM_PROMPT_CACHE_CONTENTS=$(<"$CUSTOM_PROMPT_DB")
        CUSTOM_PROMPT_CACHE_PATH="$CUSTOM_PROMPT_DB"
        CUSTOM_PROMPT_CACHE_SIGNATURE="$signature"
    fi
    [[ -n "$CUSTOM_PROMPT_CACHE_CONTENTS" ]] || return 0
    while IFS=$'\t' read -r id category64 name64 targets target_source references reference_source body64 \
        requires_user_input input_prompt_label64 input_placeholder64 input_placement \
        target_placement reference_placement git_diff git_status git_status_placement item_source git_diff_placement reference_item_source target_label64 reference_label64 target_format reference_format input_format git_diff_format git_status_format input_mode input_item_source per_target_user_input mapping_operator reference_per_target reference_mapping_operator optional_components extra; do
        [[ "$id" == '#CATEGORY' ]] && continue
        if [[ "$id" == '#GROUP' ]]; then
            GROUP_RECORDS+=("$id"$'\t'"$category64"$'\t'"$name64"$'\t'"$targets")
            continue
        fi
        if [[ "$id" == '#MEMBER' ]]; then
            MEMBER_RECORDS+=("$id"$'\t'"$category64"$'\t'"$name64")
            continue
        fi
        if [[ -z "$body64" && -z "$extra" ]]; then
            body64="$reference_source"; reference_source="$references"; references="$target_source"
            target_source="$targets"; targets="$name64"; name64="$category64"; category64="SW1wb3J0ZWQ="
        fi
        [[ -n "$requires_user_input" ]] || requires_user_input=No
        [[ -n "$input_placeholder64" ]] || input_placeholder64=$(printf '%s' "$PROMPT_INPUT_PLACEHOLDER_DEFAULT" | base64 -w 0)
        [[ -n "$input_prompt_label64" ]] || input_prompt_label64=-
        input_placement=bottom
        target_placement=bottom
        reference_placement=bottom
        [[ -n "$git_diff" ]] || git_diff=No
        [[ -n "$git_status" ]] || git_status=No
        git_status_placement=bottom
        [[ -n "$item_source" ]] || item_source=tree
        reference_item_source="${reference_item_source:-$item_source}"
        target_label64="${target_label64:--}"
        reference_label64="${reference_label64:--}"
        target_format="${target_format:-default}"
        reference_format="${reference_format:-default}"
        input_format="${input_format:-default}"
        git_diff_format="${git_diff_format:-default}"
        git_status_format="${git_status_format:-default}"
        input_mode="${input_mode:-manual}"
        input_item_source="${input_item_source:-tree}"
        per_target_user_input="${per_target_user_input:-No}"
        reference_per_target="${reference_per_target:-No}"
        optional_components="${optional_components:-No,No,No,No,No}"
        [[ "$optional_components" =~ ^(Yes|No),(Yes|No),(Yes|No),(Yes|No),(Yes|No)$ ]] || { report_prompt_error "Invalid optional component settings."; return 1; }
        case "$reference_mapping_operator" in arrow|maps_to|corresponds_to|syncs_with|based_on) ;; *) reference_mapping_operator=arrow ;; esac
        case "$mapping_operator" in arrow|maps_to|corresponds_to|syncs_with|based_on) ;; *) mapping_operator=arrow ;; esac
        git_diff_placement=bottom
        [[ -n "$id" && -n "$category64" && -n "$name64" && -n "$body64" && -z "$extra" &&
            ( "$requires_user_input" == Yes || "$requires_user_input" == No ) &&
            ( "$input_placement" == bottom || "$input_placement" == top ) &&
            ( "$target_placement" == bottom || "$target_placement" == top ) &&
            ( "$reference_placement" == bottom || "$reference_placement" == top ) &&
            ( "$git_diff" == Yes || "$git_diff" == No ) &&
            ( "$git_status" == Yes || "$git_status" == No || "$git_status" == Companion || "$git_status" == Both ) &&
            ( "$git_status_placement" == bottom || "$git_status_placement" == top ) &&
            ( "$git_diff_placement" == bottom || "$git_diff_placement" == top ) &&
            ( "$per_target_user_input" == Yes || "$per_target_user_input" == No || "$per_target_user_input" == Multi ) &&
            ( "$reference_per_target" == Yes || "$reference_per_target" == No || "$reference_per_target" == Multi ) ]] || {
            report_prompt_error "Invalid saved prompt record."
            return 1
        }
        [[ "$item_source" == tree || "$item_source" == markdown || "$item_source" == git_changed || "$item_source" == git_branches ]] || {
            report_prompt_error "Invalid saved prompt item source."
            return 1
        }
        [[ "$reference_item_source" == tree || "$reference_item_source" == markdown || "$reference_item_source" == git_changed || "$reference_item_source" == git_branches ]] || {
            report_prompt_error "Invalid saved prompt item source."
            return 1
        }
        [[ "$input_mode" == manual || "$input_mode" == source || "$input_mode" == source_manual ]] &&
        [[ "$input_item_source" == tree || "$input_item_source" == markdown || "$input_item_source" == git_changed || "$input_item_source" == git_branches ]] || {
            report_prompt_error "Invalid saved User Input source setting."
            return 1
        }
        for extra in "$target_format" "$reference_format" "$input_format" "$git_diff_format" "$git_status_format"; do
            is_content_format "$extra" || {
                report_prompt_error "Invalid saved prompt content format."
                return 1
            }
        done
        if [[ ! ${decoded_categories[$category64]+present} ]]; then
            category=$(printf '%s' "$category64" | base64 -d) || { report_prompt_error "Invalid saved prompt name or category."; return 1; }
            decoded_categories[$category64]="$category"
        fi
        category="${decoded_categories[$category64]}"
        name=$(printf '%s' "$name64" | base64 -d) || { report_prompt_error "Invalid saved prompt name or category."; return 1; }
        local -a input_encodings=("$input_placeholder64")
        [[ "$input_prompt_label64" == - ]] || input_encodings+=("$input_prompt_label64")
        for extra in "${input_encodings[@]}"; do
            if [[ ! ${validated_encodings[$extra]+present} ]]; then
                printf '%s' "$extra" | base64 -d >/dev/null 2>&1 || {
                    report_prompt_error "Invalid saved prompt input metadata."
                    return 1
                }
                validated_encodings[$extra]=1
            fi
        done
        [[ -n "$category" && -n "$name" && "$category$name" != *$'\n'* ]] || { report_prompt_error "Invalid saved prompt name or category."; return 1; }
        reference_source_suffix=""
        reference_source_suffix=$'\t'"$reference_item_source"$'\t'"$target_label64"$'\t'"$reference_label64"$'\t'"$target_format"$'\t'"$reference_format"$'\t'"$input_format"$'\t'"$git_diff_format"$'\t'"$git_status_format"
        if [[ "$input_mode" != manual || "$input_item_source" != tree || "$per_target_user_input" != No || "$mapping_operator" != arrow || "$reference_per_target" != No || "$reference_mapping_operator" != arrow || "$optional_components" != No,No,No,No,No ]]; then
            reference_source_suffix+=$'\t'"$input_mode"$'\t'"$input_item_source"
        fi
        [[ "$per_target_user_input" == No && "$mapping_operator" == arrow && "$reference_per_target" == No && "$reference_mapping_operator" == arrow && "$optional_components" == No,No,No,No,No ]] || reference_source_suffix+=$'\t'"$per_target_user_input"
        [[ "$mapping_operator" == arrow && "$reference_per_target" == No && "$reference_mapping_operator" == arrow && "$optional_components" == No,No,No,No,No ]] || reference_source_suffix+=$'\t'"$mapping_operator"
        [[ "$reference_per_target" == No && "$reference_mapping_operator" == arrow && "$optional_components" == No,No,No,No,No ]] || reference_source_suffix+=$'\t'"$reference_per_target"$'\t'"$reference_mapping_operator"
        [[ "$optional_components" == No,No,No,No,No ]] || reference_source_suffix+=$'\t'"$optional_components"
        [[ "$target_label64" == - ]] || printf '%s' "$target_label64" | base64 -d >/dev/null 2>&1 || { report_prompt_error "Invalid Target label encoding."; return 1; }
        [[ "$reference_label64" == - ]] || printf '%s' "$reference_label64" | base64 -d >/dev/null 2>&1 || { report_prompt_error "Invalid Reference label encoding."; return 1; }
        CUSTOM_IDS+=("$id"); CUSTOM_CATEGORIES+=("$category"); CUSTOM_NAMES+=("$name")
        CUSTOM_RECORDS+=("$id"$'\t'"$category64"$'\t'"$name64"$'\t'"$targets"$'\t'"$target_source"$'\t'"$references"$'\t'"$reference_source"$'\t'"$body64"$'\t'"$requires_user_input"$'\t'"$input_prompt_label64"$'\t'"$input_placeholder64"$'\t'"$input_placement"$'\t'"$target_placement"$'\t'"$reference_placement"$'\t'"$git_diff"$'\t'"$git_status"$'\t'"$git_status_placement"$'\t'"$item_source"$'\t'"$git_diff_placement""$reference_source_suffix")
    done <<< "$CUSTOM_PROMPT_CACHE_CONTENTS"
}

decode_prompt_body() {
    [[ "$1" == - ]] && return 0
    printf '%s' "$1" | base64 -d
}

delete_prompt_record() {
    local kind="$1" id="$2" index lock_fd matches=0 deleted_category
    [[ "$kind" == custom && -n "$id" && "$id" != *[$'\t\n\r']* ]] || {
        report_prompt_error "Invalid prompt identity."; return 1;
    }
    custom_prompt_storage || return 1
    exec {lock_fd}>"$CUSTOM_PROMPT_DIR/.lock" || { report_prompt_error "Could not lock prompt storage."; return 1; }
    flock -x "$lock_fd" || { exec {lock_fd}>&-; report_prompt_error "Could not lock prompt storage."; return 1; }
    load_custom_prompts || { exec {lock_fd}>&-; return 1; }
    for index in "${!CUSTOM_IDS[@]}"; do
        [[ "${CUSTOM_IDS[index]}" == "$id" ]] || continue
        ((matches += 1))
        deleted_category="${CUSTOM_CATEGORIES[index]}"
    done
    ((matches == 1)) || {
        exec {lock_fd}>&-
        report_prompt_error "The prompt is missing or has duplicate saved records."
        return 1
    }
    list_prompt_categories || { exec {lock_fd}>&-; return 1; }
    local -a remaining_records=()
    local remaining_count=0
    for index in "${!CUSTOM_RECORDS[@]}"; do
        [[ "${CUSTOM_IDS[index]}" == "$id" ]] && continue
        remaining_records+=("${CUSTOM_RECORDS[index]}")
        [[ "${CUSTOM_CATEGORIES[index]}" == "$deleted_category" ]] && ((remaining_count += 1))
    done
    CUSTOM_RECORDS=("${remaining_records[@]}")
    local member
    local -a remaining_members=()
    for member in "${MEMBER_RECORDS[@]}"; do
        [[ "$member" == $'#MEMBER\t'"$id"$'\t'* ]] || remaining_members+=("$member")
    done
    MEMBER_RECORDS=("${remaining_members[@]}")
    local group group_marker group_id group_category group_name
    for group in "${GROUP_RECORDS[@]}"; do
        IFS=$'\t' read -r group_marker group_id group_category group_name <<< "$group"
        if [[ "$(printf '%s' "$group_category" | base64 -d)" == "$deleted_category" ]]; then
            ((remaining_count += 1))
            break
        fi
    done
    if (( remaining_count == 0 )); then
        remove_prompt_category_from_list "$deleted_category"
    fi
    save_category_order '' '' '' || { exec {lock_fd}>&-; return 1; }
    exec {lock_fd}>&-
}

collect_prompt_order_candidates() {
    local category="$1" index
    PROMPT_ORDER_CANDIDATE_KINDS=(); PROMPT_ORDER_CANDIDATE_IDS=()
    PROMPT_ORDER_CANDIDATE_NAMES=(); PROMPT_ORDER_CANDIDATE_ACTIONS=()
    PROMPT_ORDER_CANDIDATE_OVERRIDDEN=()
    load_custom_prompts || return 1
    for index in "${!CUSTOM_IDS[@]}"; do
        [[ "${CUSTOM_CATEGORIES[index]}" == "$category" ]] || continue
        PROMPT_ORDER_CANDIDATE_KINDS+=(custom)
        PROMPT_ORDER_CANDIDATE_IDS+=("${CUSTOM_IDS[index]}")
        PROMPT_ORDER_CANDIDATE_NAMES+=("${CUSTOM_NAMES[index]}")
        PROMPT_ORDER_CANDIDATE_ACTIONS+=("")
        PROMPT_ORDER_CANDIDATE_OVERRIDDEN+=(No)
    done
}

save_prompt_order() {
    local prompt_kind="$1" prompt_id="$2" category="$3" mode="$4" requested_position="$5"
    local index insertion_position count current_id temporary record emitted=0 found_target=0
    local -a peers=() ordered_category=() output_records=()
    [[ "$prompt_kind" == custom ]] || { report_prompt_error "Unknown prompt record type."; return 1; }
    local CUSTOM_PROMPT_READ_OVERRIDE="${6:-}"
    load_custom_prompts || return 1
    local target_record=""
    for index in "${!CUSTOM_IDS[@]}"; do
        if [[ "${CUSTOM_CATEGORIES[index]}" == "$category" ]]; then
            if [[ "${CUSTOM_IDS[index]}" == "$prompt_id" ]]; then
                target_record="${CUSTOM_RECORDS[index]}"
                found_target=1
            else
                peers+=("${CUSTOM_RECORDS[index]}")
            fi
        fi
    done
    ((found_target)) || { report_prompt_error "The prompt to order no longer exists in that category."; return 1; }
    count=${#peers[@]}
    case "$mode" in
        First) insertion_position=1 ;;
        Last) insertion_position=$((count + 1)) ;;
        Position)
            [[ "$requested_position" =~ ^[0-9]+$ ]] || { report_prompt_error "Invalid prompt position."; return 1; }
            insertion_position=$requested_position
            ((insertion_position < 1)) && insertion_position=1
            ((insertion_position > count + 1)) && insertion_position=$((count + 1))
            ;;
        *) report_prompt_error "Invalid prompt ordering choice."; return 1 ;;
    esac
    for ((index = 1; index <= count + 1; index++)); do
        ((index == insertion_position)) && ordered_category+=("$target_record")
        ((index <= count)) && ordered_category+=("${peers[index - 1]}")
    done
    for index in "${!CUSTOM_RECORDS[@]}"; do
        if [[ "${CUSTOM_CATEGORIES[index]}" == "$category" ]]; then
            if (( ! emitted )); then
                output_records+=("${ordered_category[@]}")
                emitted=1
            fi
            continue
        fi
        output_records+=("${CUSTOM_RECORDS[index]}")
    done
    ((emitted)) || { report_prompt_error "The prompt category no longer exists."; return 1; }
    temporary=$(mktemp "$CUSTOM_PROMPT_DIR/.custom-prompts-order.XXXXXXXXXXXX") || {
        report_prompt_error "Could not create a temporary prompt catalog."; return 1;
    }
    while IFS= read -r record || [[ -n "$record" ]]; do
        if [[ "$record" == $'#CATEGORY\t'* || "$record" == $'#GROUP\t'* || "$record" == $'#MEMBER\t'* ]]; then
            printf '%s\n' "$record" >> "$temporary" || {
                rm -f -- "$temporary"; report_prompt_error "Could not preserve category order."; return 1;
            }
        fi
    done < "${CUSTOM_PROMPT_READ_OVERRIDE:-$CUSTOM_PROMPT_DB}"
    for record in "${output_records[@]}"; do
        printf '%s\n' "$record" >> "$temporary" || {
            rm -f -- "$temporary"; report_prompt_error "Could not write prompt order."; return 1;
        }
    done
    chmod 600 -- "$temporary" && mv -f -- "$temporary" "$CUSTOM_PROMPT_DB" || {
        rm -f -- "$temporary"; report_prompt_error "Could not save prompt order."; return 1;
    }
    CUSTOM_PROMPT_CACHE_SIGNATURE=""
}

load_category_order() {
    local category64 category index marker rest
    CATEGORY_ORDER_NAMES=()
    custom_prompt_storage || return 1
    [[ -f "$CUSTOM_PROMPT_DB" ]] || return 0
    while IFS=$'\t' read -r marker category64 rest; do
        [[ "$marker" == '#CATEGORY' ]] || continue
        [[ -z "$rest" ]] || { report_prompt_error "Invalid saved category ordering record."; return 1; }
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
    done < "$CUSTOM_PROMPT_DB"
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
        if (( ! found )); then
            PROMPT_CATEGORY_PROMPT_COUNTS["$category"]=0
            ordered+=("$category")
        fi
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
    temporary=$(mktemp "$CUSTOM_PROMPT_DIR/.catalog-order.XXXXXXXXXXXX") || {
        report_prompt_error "Could not create temporary category ordering file."
        return 1
    }
    for category in "${ordered[@]}"; do
        printf '#CATEGORY\t%s\n' "$(printf '%s' "$category" | base64 -w 0)" >> "$temporary" || {
            rm -f -- "$temporary"
            report_prompt_error "Could not write category ordering."
            return 1
        }
    done
    local record
    for record in "${GROUP_RECORDS[@]}" "${MEMBER_RECORDS[@]}"; do
        printf '%s\n' "$record" >> "$temporary" || { rm -f -- "$temporary"; return 1; }
    done
    for record in "${CUSTOM_RECORDS[@]}"; do
        printf '%s\n' "$record" >> "$temporary" || { rm -f -- "$temporary"; return 1; }
    done
    if chmod 600 -- "$temporary" && mv -f -- "$temporary" "$CUSTOM_PROMPT_DB"; then
        CUSTOM_PROMPT_CACHE_SIGNATURE=""
        return 0
    fi
    rm -f -- "$temporary"
    report_prompt_error "Could not save category ordering."
    return 1
}

remove_prompt_category_from_list() {
    local removed_category="$1" category
    local -a remaining=()
    for category in "${PROMPT_CATEGORIES[@]}"; do
        [[ "$category" == "$removed_category" ]] || remaining+=("$category")
    done
    PROMPT_CATEGORIES=("${remaining[@]}")
}

add_prompt_category() {
    local category64="$1" mode="$2" requested_position="$3"
    local category existing category_clean existing_clean lock_fd
    category=$(printf '%s' "$category64" | base64 -d 2>/dev/null) || {
        report_prompt_error "Invalid category name encoding."
        return 1
    }
    category=$(trim_input "$category")
    category_clean=$(clean_category_name "$category")
    [[ -n "$category_clean" && "$category" != *[[:cntrl:]]* ]] || {
        report_prompt_error "Category Name must be a non-empty single-line value."
        return 1
    }
    [[ "${category_clean,,}" != 'add category' ]] || {
        report_prompt_error "That category name is reserved for a Prompts action."
        return 1
    }
    [[ "$mode" == First || "$mode" == Last || "$mode" == Position ]] || {
        report_prompt_error "Invalid category ordering choice."
        return 1
    }
    custom_prompt_storage || return 1
    (umask 077; mkdir -p -- "$CUSTOM_PROMPT_DIR") || {
        report_prompt_error "Could not create prompt configuration directory."
        return 1
    }
    exec {lock_fd}>"$CUSTOM_PROMPT_DIR/.lock" || {
        report_prompt_error "Could not lock prompt storage."
        return 1
    }
    flock -x "$lock_fd" || {
        exec {lock_fd}>&-
        report_prompt_error "Could not lock prompt storage."
        return 1
    }
    load_custom_prompts && list_prompt_categories || { exec {lock_fd}>&-; return 1; }
    for existing in "${PROMPT_CATEGORIES[@]}"; do
        existing_clean=$(clean_category_name "$existing")
        if [[ "${existing_clean,,}" == "${category_clean,,}" ]]; then
            exec {lock_fd}>&-
            report_prompt_error "A category with that name already exists."
            return 1
        fi
    done
    PROMPT_CATEGORIES+=("$category")
    save_category_order "$category" "$mode" "$requested_position" || {
        exec {lock_fd}>&-
        return 1
    }
    exec {lock_fd}>&-
    return 0
}

append_prompt_edit_record_fields() {
    PROMPT_EDIT_RECORD_FIELDS+=("$@")
}

group_metadata() {
    if ((${#GROUP_RECORDS[@]} || ${#MEMBER_RECORDS[@]})); then
        printf '%s\n' "${GROUP_RECORDS[@]}" "${MEMBER_RECORDS[@]}" | base64 -w 0
    fi
}

validate_group_choice() {
    local choice="$1" category="$2" row marker group_id category64 name64
    [[ -z "$choice" || "$choice" == '-' ]] && return 0
    for row in "${GROUP_RECORDS[@]}"; do
        IFS=$'\t' read -r marker group_id category64 name64 <<< "$row"
        if [[ "$group_id" == "$choice" && "$(printf '%s' "$category64" | base64 -d)" == "$category" ]]; then
            return 0
        fi
    done
    report_prompt_error "The selected group no longer exists in this category."
    return 1
}

run_group_action() {
    local error
    if ! error=$(python3 "$SCRIPT_DIR/prompt_groups.py" "$CUSTOM_PROMPT_DB" "$@" 2>&1); then
        rofi -error-message "${error:-Group operation failed.}" -p "Group Not Saved:" </dev/null >/dev/null || true
        return 1
    fi
    CUSTOM_PROMPT_CACHE_SIGNATURE=""
}

save_prompt_edit() {
    local kind="$1" id="$2" category64="$3" name64="$4" targets="$5" target_source="$6"
    local references="$7" reference_source="$8" body64="$9" disposition="${10}"
    local order_mode="${11}" order_position="${12}"
    local requires_user_input="${13:-No}" input_prompt_label64="${14:-}" input_placeholder64="${15:-}"
    local input_placement=bottom
    local target_placement=bottom
    local reference_placement=bottom
    local git_diff="${19:-No}"
    local git_status="${20:-No}"
    local git_status_placement=bottom
    local item_source="${22:-tree}"
    local git_diff_placement=bottom
    local reference_item_source="${24:-$item_source}"
    local target_label="${25:-}" reference_label="${26:-}"
    local group_choice="${27:-}"
    local target_format="${28:-default}" reference_format="${29:-default}"
    local input_format="${30:-default}" git_diff_format="${31:-default}"
    local git_status_format="${32:-default}"
    local input_mode="${33:-manual}" input_item_source="${34:-tree}" per_target_user_input="${35:-No}" mapping_operator="${36:-arrow}"
    local reference_per_target="${37:-No}" reference_mapping_operator="${38:-arrow}"
    local optional_components="${39:-No,No,No,No,No}"
    [[ "$optional_components" =~ ^(Yes|No),(Yes|No),(Yes|No),(Yes|No),(Yes|No)$ ]] || { report_prompt_error "Invalid optional component settings."; return 1; }
    local optional_target optional_reference optional_input optional_diff optional_status
    IFS=, read -r optional_target optional_reference optional_input optional_diff optional_status <<< "$optional_components"
    [[ "$targets" == Yes ]] || optional_target=No
    [[ "$references" == Yes ]] || optional_reference=No
    [[ "$requires_user_input" == Yes ]] || optional_input=No
    [[ "$git_diff" == Yes ]] || optional_diff=No
    [[ "$git_status" != No ]] || optional_status=No
    optional_components="$optional_target,$optional_reference,$optional_input,$optional_diff,$optional_status"
    local category name body input_prompt_label input_placeholder target_label64 reference_label64 record existing_id temporary lock_fd index
    local identifier id_temp found_id found_category reference_source_suffix=""
    category=$(printf '%s' "$category64" | base64 -d 2>/dev/null) || { report_prompt_error "Invalid prompt category encoding."; return 1; }
    name=$(printf '%s' "$name64" | base64 -d 2>/dev/null) || { report_prompt_error "Invalid prompt name encoding."; return 1; }
    if [[ "$name" =~ ^[0-9]+[.][[:space:]]*(.*)$ ]]; then
        name="${BASH_REMATCH[1]}"
        name64=$(printf '%s' "$name" | base64 -w 0) || { report_prompt_error "Could not encode prompt name."; return 1; }
    fi
    body=$(decode_prompt_body "$body64" 2>/dev/null) || { report_prompt_error "Invalid prompt body encoding."; return 1; }
    [[ -n "$input_placeholder64" ]] ||
        input_placeholder64=$(printf '%s' "$PROMPT_INPUT_PLACEHOLDER_DEFAULT" | base64 -w 0)
    if [[ "$input_prompt_label64" == - ]]; then
        input_prompt_label=""
    else
        input_prompt_label=$(printf '%s' "$input_prompt_label64" | base64 -d 2>/dev/null) || {
            report_prompt_error "Invalid input prompt label encoding."
            return 1
        }
    fi
    input_placeholder=$(printf '%s' "$input_placeholder64" | base64 -d 2>/dev/null) || {
        report_prompt_error "Invalid input placeholder encoding."
        return 1
    }
    if [[ "$requires_user_input" == Yes ]]; then
        [[ -n "$input_placeholder" ]] || input_placeholder="$PROMPT_INPUT_PLACEHOLDER_DEFAULT"
        [[ "$input_prompt_label" != *[[:cntrl:]]* && "$input_placeholder" != *[[:cntrl:]]* ]] || {
            report_prompt_error "User Input labels and placeholders must be single-line values."
            return 1
        }
        input_prompt_label64=$(printf '%s' "$input_prompt_label" | base64 -w 0)
        [[ -n "$input_prompt_label64" ]] || input_prompt_label64=-
        input_placeholder64=$(printf '%s' "$input_placeholder" | base64 -w 0)
    elif [[ "$requires_user_input" != No ]]; then
        report_prompt_error "Invalid User Input setting."
        return 1
    fi
    [[ -n "$input_prompt_label64" ]] || input_prompt_label64=-
    [[ "$input_placement" == bottom || "$input_placement" == top ]] || {
        report_prompt_error "Invalid User Input fallback placement."
        return 1
    }
    [[ "$target_placement" == bottom || "$target_placement" == top ]] || {
        report_prompt_error "Invalid Target fallback placement."
        return 1
    }
    [[ "$reference_placement" == bottom || "$reference_placement" == top ]] || {
        report_prompt_error "Invalid Reference fallback placement."
        return 1
    }
    [[ "$git_diff" == Yes || "$git_diff" == No ]] || {
        report_prompt_error "Invalid Git Diff setting."
        return 1
    }
    [[ "$git_status" == Yes || "$git_status" == No || "$git_status" == Companion || "$git_status" == Both ]] || {
        report_prompt_error "Invalid Git Status setting."
        return 1
    }
    [[ "$git_status_placement" == bottom || "$git_status_placement" == top ]] || {
        report_prompt_error "Invalid Git Status fallback placement."
        return 1
    }
    [[ "$git_diff_placement" == bottom || "$git_diff_placement" == top ]] || {
        report_prompt_error "Invalid Git Diff fallback placement."
        return 1
    }
    [[ "$item_source" == tree || "$item_source" == markdown || "$item_source" == git_changed || "$item_source" == git_branches ]] || {
        report_prompt_error "Invalid item source setting."
        return 1
    }
    [[ "$reference_item_source" == tree || "$reference_item_source" == markdown || "$reference_item_source" == git_changed || "$reference_item_source" == git_branches ]] || {
        report_prompt_error "Invalid item source setting."
        return 1
    }
    [[ "$input_mode" == manual || "$input_mode" == source || "$input_mode" == source_manual ]] &&
    [[ "$input_item_source" == tree || "$input_item_source" == markdown || "$input_item_source" == git_changed || "$input_item_source" == git_branches ]] || {
        report_prompt_error "Invalid User Input source setting."
        return 1
    }
    [[ "$per_target_user_input" == Yes || "$per_target_user_input" == No || "$per_target_user_input" == Multi ]] || { report_prompt_error "Invalid per-target input setting."; return 1; }
    [[ "$targets" == Yes && "$requires_user_input" == Yes ]] || per_target_user_input=No
    case "$mapping_operator" in arrow|maps_to|corresponds_to|syncs_with|based_on) ;; *) mapping_operator=arrow ;; esac
    [[ "$reference_per_target" == Yes || "$reference_per_target" == No || "$reference_per_target" == Multi ]] || { report_prompt_error "Invalid per-target reference setting."; return 1; }
    [[ "$targets" == Yes && "$references" == Yes ]] || reference_per_target=No
    case "$reference_mapping_operator" in arrow|maps_to|corresponds_to|syncs_with|based_on) ;; *) reference_mapping_operator=arrow ;; esac
    local content_format
    for content_format in "$target_format" "$reference_format" "$input_format" "$git_diff_format" "$git_status_format"; do
        is_content_format "$content_format" || {
            report_prompt_error "Invalid prompt content format."
            return 1
        }
    done
    [[ "$target_label$reference_label" != *[$'\t\n\r']* ]] || { report_prompt_error "Target and Reference labels must be single-line values."; return 1; }
    target_label64=$(printf '%s' "$target_label" | base64 -w 0); [[ -n "$target_label64" ]] || target_label64=-
    reference_label64=$(printf '%s' "$reference_label" | base64 -w 0); [[ -n "$reference_label64" ]] || reference_label64=-
    reference_source_suffix=""
    [[ "$reference_item_source" == "$item_source" ]] || reference_source_suffix=$'\t'"$reference_item_source"
    [[ -n "$reference_source_suffix" ]] || reference_source_suffix=$'\t'"$reference_item_source"
    reference_source_suffix+=$'\t'"$target_label64"$'\t'"$reference_label64"$'\t'"$target_format"$'\t'"$reference_format"$'\t'"$input_format"$'\t'"$git_diff_format"$'\t'"$git_status_format"
    if [[ "$input_mode" != manual || "$input_item_source" != tree || "$per_target_user_input" != No || "$mapping_operator" != arrow || "$reference_per_target" != No || "$reference_mapping_operator" != arrow || "$optional_components" != No,No,No,No,No ]]; then
        reference_source_suffix+=$'\t'"$input_mode"$'\t'"$input_item_source"
    fi
    [[ "$per_target_user_input" == No && "$mapping_operator" == arrow && "$reference_per_target" == No && "$reference_mapping_operator" == arrow && "$optional_components" == No,No,No,No,No ]] || reference_source_suffix+=$'\t'"$per_target_user_input"
    [[ "$mapping_operator" == arrow && "$reference_per_target" == No && "$reference_mapping_operator" == arrow && "$optional_components" == No,No,No,No,No ]] || reference_source_suffix+=$'\t'"$mapping_operator"
    [[ "$reference_per_target" == No && "$reference_mapping_operator" == arrow && "$optional_components" == No,No,No,No,No ]] || reference_source_suffix+=$'\t'"$reference_per_target"$'\t'"$reference_mapping_operator"
    [[ "$optional_components" == No,No,No,No,No ]] || reference_source_suffix+=$'\t'"$optional_components"
    [[ -n "$(trim_input "$category")" && -n "$(trim_input "$name")" && "$category$name" != *[[:cntrl:]]* ]] || {
        report_prompt_error "Prompt Name and Category must be non-empty single-line values."
        return 1
    }
    case "$targets:$target_source" in Yes:-|No:-) ;; *) report_prompt_error "Invalid target settings."; return 1 ;; esac
    case "$references:$reference_source" in Yes:-|No:-) ;; *) report_prompt_error "Invalid reference settings."; return 1 ;; esac
    [[ "$disposition" == Save ]] || {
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

    if [[ "$kind" == new ]]; then
        load_custom_prompts && list_prompt_categories || {
            rm -f -- "$temporary"; exec {lock_fd}>&-
            return 1
        }
        validate_group_choice "$group_choice" "$category" || { rm -f -- "$temporary"; exec {lock_fd}>&-; return 1; }
        found_category=0
        for existing_id in "${PROMPT_CATEGORIES[@]}"; do
            [[ "$existing_id" == "$category" ]] && found_category=1 && break
        done
        for existing_record in "${GROUP_RECORDS[@]}" "${MEMBER_RECORDS[@]}"; do
            printf '%s\n' "$existing_record" >> "$temporary" || { rm -f -- "$temporary"; exec {lock_fd}>&-; return 1; }
        done
        ((found_category)) || {
            rm -f -- "$temporary"; exec {lock_fd}>&-
            report_prompt_error "The selected category no longer exists."
            return 1
        }
        while true; do
            id_temp=$(mktemp "$CUSTOM_PROMPT_DIR/.custom-prompt.XXXXXXXXXXXX") || {
                rm -f -- "$temporary"; exec {lock_fd}>&-
                report_prompt_error "Could not create a custom prompt ID."
                return 1
            }
            identifier=${id_temp##*.custom-prompt.}
            rm -f -- "$id_temp"
            found_id=0
            for existing_id in "${CUSTOM_IDS[@]}"; do
                [[ "$existing_id" == "$identifier" ]] && found_id=1 && break
            done
            ((found_id)) || break
        done
        record="$identifier"$'\t'"$category64"$'\t'"$name64"$'\t'"$targets"$'\t'"$target_source"$'\t'"$references"$'\t'"$reference_source"$'\t'"$body64"$'\t'"$requires_user_input"$'\t'"$input_prompt_label64"$'\t'"$input_placeholder64"$'\t'"$input_placement"$'\t'"$target_placement"$'\t'"$reference_placement"$'\t'"$git_diff"$'\t'"$git_status"$'\t'"$git_status_placement"$'\t'"$item_source"$'\t'"$git_diff_placement""$reference_source_suffix"
        if [[ -n "$group_choice" && "$group_choice" != '-' ]]; then
            printf '#MEMBER\t%s\t%s\n' "$identifier" "$group_choice" >> "$temporary" || { rm -f -- "$temporary"; exec {lock_fd}>&-; return 1; }
        fi
        for existing_record in "${CUSTOM_RECORDS[@]}"; do
            printf '%s\n' "$existing_record" >> "$temporary" || {
                rm -f -- "$temporary"; exec {lock_fd}>&-
                report_prompt_error "Could not preserve existing custom prompts."
                return 1
            }
        done
        printf '%s\n' "$record" >> "$temporary" || {
            rm -f -- "$temporary"; exec {lock_fd}>&-
            report_prompt_error "Could not write custom prompt."
            return 1
        }
        for existing_id in "${PROMPT_CATEGORIES[@]}"; do
            printf '#CATEGORY\t%s\n' "$(printf '%s' "$existing_id" | base64 -w 0)" >> "$temporary" || {
                rm -f -- "$temporary"; exec {lock_fd}>&-; report_prompt_error "Could not preserve category order."; return 1;
            }
        done
        save_prompt_order custom "$identifier" "$category" "$order_mode" "$order_position" "$temporary"
        local result=$?
        rm -f -- "$temporary"
        exec {lock_fd}>&-
        return "$result"
    elif [[ "$kind" == custom ]]; then
        load_custom_prompts || { rm -f -- "$temporary"; exec {lock_fd}>&-; return 1; }
        validate_group_choice "$group_choice" "$category" || { rm -f -- "$temporary"; exec {lock_fd}>&-; return 1; }
        local found_custom=0
        for index in "${!CUSTOM_IDS[@]}"; do
            [[ "${CUSTOM_IDS[index]}" == "$id" ]] && found_custom=1 && break
        done
        ((found_custom)) || {
            rm -f -- "$temporary"; exec {lock_fd}>&-
            report_prompt_error "The custom prompt no longer exists."
            return 1
        }
        record="$id"$'\t'"$category64"$'\t'"$name64"$'\t'"$targets"$'\t'"$target_source"$'\t'"$references"$'\t'"$reference_source"$'\t'"$body64"$'\t'"$requires_user_input"$'\t'"$input_prompt_label64"$'\t'"$input_placeholder64"$'\t'"$input_placement"$'\t'"$target_placement"$'\t'"$reference_placement"$'\t'"$git_diff"$'\t'"$git_status"$'\t'"$git_status_placement"$'\t'"$item_source"$'\t'"$git_diff_placement""$reference_source_suffix"
        while IFS= read -r existing_record || [[ -n "$existing_record" ]]; do
            [[ -n "$existing_record" ]] || continue
            IFS=$'\t' read -r existing_id _ <<< "$existing_record"
            [[ "$existing_id" == "$id" ]] && continue
            if [[ ( "${CUSTOM_CATEGORIES[index]}" != "$category" || -n "$group_choice" ) &&
                  "$existing_record" == $'#MEMBER\t'"$id"$'\t'* ]]; then
                continue
            fi
            printf '%s\n' "$existing_record" >> "$temporary" || {
                rm -f -- "$temporary"; exec {lock_fd}>&-
                report_prompt_error "Could not preserve existing custom prompts."
                return 1
            }
        done <<< "$CUSTOM_PROMPT_CACHE_CONTENTS"
        if [[ -n "$group_choice" && "$group_choice" != '-' ]]; then
            printf '#MEMBER\t%s\t%s\n' "$id" "$group_choice" >> "$temporary" || { rm -f -- "$temporary"; exec {lock_fd}>&-; return 1; }
        fi
        printf '%s\n' "$record" >> "$temporary" || {
            rm -f -- "$temporary"; exec {lock_fd}>&-; report_prompt_error "Could not write custom prompt."; return 1;
        }
        save_prompt_order "$kind" "$id" "$category" "$order_mode" "$order_position" "$temporary"
        local result=$?
        rm -f -- "$temporary"
        exec {lock_fd}>&-
        return "$result"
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
    PROMPT_CATEGORIES=()
    PROMPT_CATEGORY_PROMPT_COUNTS=()
    local category existing found
    for category in "${CUSTOM_CATEGORIES[@]}"; do
        PROMPT_CATEGORY_PROMPT_COUNTS["$category"]=$(( ${PROMPT_CATEGORY_PROMPT_COUNTS["$category"]:-0} + 1 ))
        found=0
        for existing in "${PROMPT_CATEGORIES[@]}"; do
            [[ "$existing" == "$category" ]] && found=1 && break
        done
        ((found)) || PROMPT_CATEGORIES+=("$category")
    done
    apply_saved_category_order || return 1
}

rename_prompt_category() {
    local old_category="$1" new_category="$2" mode="$3" requested_position="$4"
    local index record id category64 name64 targets target_source references reference_source body64
    local requires_user_input input_prompt_label64 input_placeholder64 input_placement
    local target_placement reference_placement git_diff git_status git_status_placement item_source git_diff_placement reference_item_source target_label64 reference_label64 target_format reference_format input_format git_diff_format git_status_format input_mode input_item_source per_target_user_input mapping_operator
    local reference_per_target reference_mapping_operator optional_components
    local existing existing_clean new_category_clean new_category64 temporary lock_fd found=0
    custom_prompt_storage || return 1
    if [[ "$new_category" =~ ^[0-9]+\.[[:space:]]*(.*)$ ]]; then new_category="${BASH_REMATCH[1]}"; fi
    [[ -n "$(trim_input "$new_category")" && "$new_category" != *[[:cntrl:]]* ]] || {
        report_prompt_error "Category Name must be a non-empty single-line value."; return 1;
    }
    [[ "${new_category,,}" != 'add category' ]] || { report_prompt_error "That category name is reserved for a Prompts action."; return 1; }
    [[ "$mode" == First || "$mode" == Last || "$mode" == Position ]] || { report_prompt_error "Invalid category ordering choice."; return 1; }
    new_category_clean=$(clean_category_name "$new_category")
    new_category64=$(printf '%s' "$new_category" | base64 -w 0) || return 1
    exec {lock_fd}>"$CUSTOM_PROMPT_DIR/.lock" || { report_prompt_error "Could not lock prompt storage."; return 1; }
    flock -x "$lock_fd" || { exec {lock_fd}>&-; report_prompt_error "Could not lock prompt storage."; return 1; }
    load_custom_prompts && list_prompt_categories || { exec {lock_fd}>&-; return 1; }
    for existing in "${PROMPT_CATEGORIES[@]}"; do
        [[ "$existing" == "$old_category" ]] && found=1
        existing_clean=$(clean_category_name "$existing")
        if [[ "$existing" != "$old_category" && "${existing_clean,,}" == "${new_category_clean,,}" ]]; then
            exec {lock_fd}>&-; report_prompt_error "A category with that name already exists."; return 1;
        fi
    done
    ((found)) || { exec {lock_fd}>&-; report_prompt_error "The category no longer exists."; return 1; }
    temporary=$(mktemp "$CUSTOM_PROMPT_DIR/.category-rename.XXXXXXXXXXXX") || {
        exec {lock_fd}>&-; report_prompt_error "Could not create a temporary prompt catalog."; return 1;
    }
    for record in "${CUSTOM_RECORDS[@]}"; do
        IFS=$'\t' read -r id category64 name64 targets target_source references reference_source body64 \
            requires_user_input input_prompt_label64 input_placeholder64 input_placement \
            target_placement reference_placement git_diff git_status git_status_placement item_source git_diff_placement reference_item_source target_label64 reference_label64 target_format reference_format input_format git_diff_format git_status_format input_mode input_item_source per_target_user_input mapping_operator reference_per_target reference_mapping_operator optional_components <<< "$record"
        [[ -n "$item_source" ]] || item_source=tree
        [[ -n "$git_diff_placement" ]] || git_diff_placement=bottom
        target_format="${target_format:-default}"; reference_format="${reference_format:-default}"
        input_format="${input_format:-default}"; git_diff_format="${git_diff_format:-default}"
        git_status_format="${git_status_format:-default}"
        local decoded_category
        decoded_category=$(printf '%s' "$category64" | base64 -d) || { rm -f -- "$temporary"; exec {lock_fd}>&-; return 1; }
        [[ "$decoded_category" == "$old_category" ]] && category64="$new_category64"
        local rename_suffix=""
        [[ -n "$reference_item_source" && "$reference_item_source" != "$item_source" ]] && rename_suffix=$'\t'"$reference_item_source"
        [[ -n "$rename_suffix" ]] || rename_suffix=$'\t'"${reference_item_source:-$item_source}"
        rename_suffix+=$'\t'"${target_label64:--}"$'\t'"${reference_label64:--}"$'\t'"$target_format"$'\t'"$reference_format"$'\t'"$input_format"$'\t'"$git_diff_format"$'\t'"$git_status_format"
        if [[ "${input_mode:-manual}" != manual || "${input_item_source:-tree}" != tree || "${per_target_user_input:-No}" != No || "${mapping_operator:-arrow}" != arrow || "${reference_per_target:-No}" != No || "${reference_mapping_operator:-arrow}" != arrow || "${optional_components:-No,No,No,No,No}" != No,No,No,No,No ]]; then
            rename_suffix+=$'\t'"${input_mode:-manual}"$'\t'"${input_item_source:-tree}"
        fi
        [[ "${per_target_user_input:-No}" == No && "${mapping_operator:-arrow}" == arrow && "${reference_per_target:-No}" == No && "${reference_mapping_operator:-arrow}" == arrow && "${optional_components:-No,No,No,No,No}" == No,No,No,No,No ]] || rename_suffix+=$'\t'"${per_target_user_input:-No}"
        [[ "${mapping_operator:-arrow}" == arrow && "${reference_per_target:-No}" == No && "${reference_mapping_operator:-arrow}" == arrow && "${optional_components:-No,No,No,No,No}" == No,No,No,No,No ]] || rename_suffix+=$'\t'"${mapping_operator:-arrow}"
        [[ "${reference_per_target:-No}" == No && "${reference_mapping_operator:-arrow}" == arrow && "${optional_components:-No,No,No,No,No}" == No,No,No,No,No ]] || rename_suffix+=$'\t'"${reference_per_target:-No}"$'\t'"${reference_mapping_operator:-arrow}"
        [[ "${optional_components:-No,No,No,No,No}" == No,No,No,No,No ]] || rename_suffix+=$'\t'"$optional_components"
        printf '%s\t%s\t%s\t%s\t%s\t%s\t%s\t%s\t%s\t%s\t%s\t%s\t%s\t%s\t%s\t%s\t%s\t%s\t%s%s\n' \
            "$id" "$category64" "$name64" "$targets" "$target_source" "$references" "$reference_source" "$body64" \
            "$requires_user_input" "$input_prompt_label64" "$input_placeholder64" "$input_placement" \
            "$target_placement" "$reference_placement" "$git_diff" "$git_status" "$git_status_placement" "$item_source" "$git_diff_placement" "$rename_suffix" >> "$temporary" || {
            rm -f -- "$temporary"; exec {lock_fd}>&-; report_prompt_error "Could not write renamed prompts."; return 1;
        }
    done
    mapfile -t CUSTOM_RECORDS < "$temporary"
    rm -f -- "$temporary"
    for index in "${!PROMPT_CATEGORIES[@]}"; do
        [[ "${PROMPT_CATEGORIES[index]}" == "$old_category" ]] && PROMPT_CATEGORIES[index]="$new_category"
    done
    local group_marker group_id group_category group_name
    for index in "${!GROUP_RECORDS[@]}"; do
        IFS=$'\t' read -r group_marker group_id group_category group_name <<< "${GROUP_RECORDS[index]}"
        if [[ "$(printf '%s' "$group_category" | base64 -d)" == "$old_category" ]]; then
            GROUP_RECORDS[index]="$group_marker"$'\t'"$group_id"$'\t'"$new_category64"$'\t'"$group_name"
        fi
    done
    save_category_order "$new_category" "$mode" "$requested_position" || { exec {lock_fd}>&-; return 1; }
    exec {lock_fd}>&-
}

delete_prompt_category() {
    local category="$1" index temporary lock_fd found=0
    custom_prompt_storage || return 1
    exec {lock_fd}>"$CUSTOM_PROMPT_DIR/.lock" || { report_prompt_error "Could not lock prompt storage."; return 1; }
    flock -x "$lock_fd" || { exec {lock_fd}>&-; report_prompt_error "Could not lock prompt storage."; return 1; }
    load_custom_prompts && list_prompt_categories || { exec {lock_fd}>&-; return 1; }
    for index in "${!PROMPT_CATEGORIES[@]}"; do
        [[ "${PROMPT_CATEGORIES[index]}" == "$category" ]] && found=1 && break
    done
    ((found)) || { exec {lock_fd}>&-; report_prompt_error "The category no longer exists."; return 1; }
    temporary=$(mktemp "$CUSTOM_PROMPT_DIR/.category-delete.XXXXXXXXXXXX") || {
        exec {lock_fd}>&-; report_prompt_error "Could not create a temporary prompt catalog."; return 1;
    }
    for index in "${!CUSTOM_RECORDS[@]}"; do
        [[ "${CUSTOM_CATEGORIES[index]}" == "$category" ]] && continue
        printf '%s\n' "${CUSTOM_RECORDS[index]}" >> "$temporary" || {
            rm -f -- "$temporary"; exec {lock_fd}>&-; report_prompt_error "Could not preserve prompts."; return 1;
        }
    done
    mapfile -t CUSTOM_RECORDS < "$temporary"
    rm -f -- "$temporary"
    local group_marker group_id group_category group_name member prompt_id member_group
    local -a remaining_groups=() remaining_members=()
    local -A removed_groups=()
    for record in "${GROUP_RECORDS[@]}"; do
        IFS=$'\t' read -r group_marker group_id group_category group_name <<< "$record"
        if [[ "$(printf '%s' "$group_category" | base64 -d)" == "$category" ]]; then
            removed_groups["$group_id"]=1
        else
            remaining_groups+=("$record")
        fi
    done
    for member in "${MEMBER_RECORDS[@]}"; do
        IFS=$'\t' read -r group_marker prompt_id member_group <<< "$member"
        [[ -n "${removed_groups[$member_group]:-}" ]] || remaining_members+=("$member")
    done
    GROUP_RECORDS=("${remaining_groups[@]}")
    MEMBER_RECORDS=("${remaining_members[@]}")
    remove_prompt_category_from_list "$category"
    save_category_order '' '' '' || { exec {lock_fd}>&-; return 1; }
    exec {lock_fd}>&-
}

count_category_prompts() {
    local category="$1"
    printf '%s' "${PROMPT_CATEGORY_PROMPT_COUNTS[$category]:-0}"
}

select_custom_entities() {
    local role="$1" item_source="${2:-tree}" selection_label="${3:-$1}"
    case "$role" in
        targets) role=target ;;
        references) role=reference ;;
        *) report_prompt_error "Unknown saved-prompt selection role: $role."; return 1 ;;
    esac
    load_project_catalog || return 1
    catalog_select_entities "$role" "$selection_label" "Select $selection_label project items:" "$item_source" || return 1
    CUSTOM_SELECTED_ITEM_IDS="$CATALOG_SELECTED_ITEMS"
    CUSTOM_SELECTED_FILES=$(catalog_selection_file_paths "$CUSTOM_SELECTED_ITEM_IDS")
    CUSTOM_SELECTED_HEADINGS=$(catalog_selection_ids_of_kind "$CUSTOM_SELECTED_ITEM_IDS" heading)
}

run_standalone_sources() {
    local choice source formatted records
    choice=$(printf '%s\n' 'Entire Project Tree' 'Markdown Files and Sections' \
        'Git Changed Files' 'Git Branches' | rofi -dmenu -i -no-custom \
        -p 'Select Context Source:' -matching normal -standalone-sources) || return 1
    case "$choice" in
        $'\034TREE\034') source=directories ;;
        'Entire Project Tree') source=tree ;;
        'Markdown Files and Sections') source=markdown ;;
        'Git Changed Files') source=git_changed ;;
        'Git Branches') source=git_branches ;;
        *) return 1 ;;
    esac
    select_custom_entities targets "$source" 'Context' || return 1
    records=$(catalog_selection_json "$CUSTOM_SELECTED_ITEM_IDS")
    if ! formatted=$(printf '%s' "$records" | python3 "$SCRIPT_DIR/standalone_sources.py" \
        "$PICKER_PROJECT_ROOT" "$source"); then
        report_prompt_error 'Could not format the selected project item identifiers.'
        return 1
    fi
    if [[ "$source" == directories ]]; then
        if command -v xclip >/dev/null 2>&1; then
            printf '%s' "$formatted" | xclip -selection clipboard || return 1
        elif command -v xsel >/dev/null 2>&1; then
            printf '%s' "$formatted" | xsel --clipboard --input || return 1
        else
            report_prompt_error 'No clipboard utility is available.'
            return 1
        fi
        if command -v notify-send >/dev/null 2>&1; then
            notify-send 'Prompt Picker' 'Directory trees copied to clipboard.' || true
        fi
        return 0
    fi
    if [[ -z "$ACTIVE_WIN" ]]; then
        report_prompt_error 'The original window is unavailable; context was not pasted.'
        return 1
    fi
    copy_and_paste_prompt "$formatted" 1 0 0
}

resolve_mapping_groups() {
    local target_count="$1" value_count="$2" index group=""
    MAPPING_GROUPS=()
    if ((target_count < 1 || value_count < 1)); then
        return 1
    fi
    if ((target_count == 1)); then
        for ((index=0; index<value_count; index++)); do group+="${group:+ }$index"; done
        MAPPING_GROUPS+=("$group")
    elif ((value_count == 1)); then
        for ((index=0; index<target_count; index++)); do MAPPING_GROUPS+=(0); done
    elif ((value_count == target_count)); then
        for ((index=0; index<target_count; index++)); do MAPPING_GROUPS+=("$index"); done
    else
        return 1
    fi
}

mapping_recovery() {
    local target_count="$1" value_count="$2" label="$3" message
    message="The selected items cannot be matched automatically. You selected $value_count $label for $target_count Targets. Automatic matching supports either one item shared by all Targets or the same number of items and Targets, paired in displayed order. The application cannot determine which items belong to which Targets."
    rofi -dmenu -p 'Automatic matching:' -mapping-recovery "$message" </dev/null
}

choose_mapping_method() {
    printf '%s\n' 'Automatically match selections' 'Choose items for each Target' |
        rofi -dmenu -no-custom -p "$1 mapping:"
}

choose_optional_component() {
    printf '%s\n' "Use $1" "Skip $1" | rofi -dmenu -no-custom -p "$1 (optional):"
}

run_prompt_with_settings() {
    local category="$1" name="$2" targets="$3" target_source="$4"
    local references="$5" reference_source="$6" body="$7" requires_user_input="${8:-No}"
    local input_prompt_label="${9:-$PROMPT_INPUT_LABEL_DEFAULT}"
    local input_placeholder="${10:-$PROMPT_INPUT_PLACEHOLDER_DEFAULT}" user_input
    local input_placement="${11:-$PROMPT_INPUT_PLACEMENT_DEFAULT}"
    local target_placement="${12:-$PROMPT_CONTEXT_PLACEMENT_DEFAULT}"
    local reference_placement="${13:-$PROMPT_CONTEXT_PLACEMENT_DEFAULT}"
    local git_diff_enabled="${14:-No}" git_status_setting="${15:-No}"
    local git_status_placement="${16:-bottom}"
    local item_source="${17:-tree}"
    local git_diff_placement="${18:-bottom}"
    local reference_item_source="${19:-$item_source}"
    local target_label="${20:-}" reference_label="${21:-}"
    local target_format="${22:-default}" reference_format="${23:-default}"
    local input_format="${24:-default}" git_diff_format="${25:-default}"
    local git_status_format="${26:-default}"
    local input_mode="${27:-manual}" input_item_source="${28:-tree}" per_target_user_input="${29:-No}" mapping_operator="${30:-arrow}" selected_input=""
    local reference_per_target="${31:-No}" reference_mapping_operator="${32:-arrow}" reference_id reference_description
    local optional_components="${33:-No,No,No,No,No}" optional_target optional_reference optional_input optional_diff optional_status choice
    IFS=, read -r optional_target optional_reference optional_input optional_diff optional_status <<< "$optional_components"
    local target_id target_description pair_values="" pair_value pair_label reference_list current_reference
    local mapping_method recovery target_index value_index item_value manual_values_text input_empty=No
    local -a target_ids=() reference_ids=() source_ids=() manual_values=() source_groups=() manual_groups=() MAPPING_GROUPS=()
    local runtime_input_label=""
    local git_status_enabled=No
    local git_diff64="" git_diff="" git_status64="" git_status="" confirmation
    local target_block="" reference_block="" reference_mapping="" input_values="" target_has_sections=No reference_has_sections=No
    local assembled64 assembled
    local target_headings="" target_items=""
    local reference_headings="" reference_items=""
    PROMPT_RUN_CANCELLED=Yes
    [[ "$input_prompt_label" =~ [^[:space:]] ]] ||
        input_prompt_label="$PROMPT_INPUT_LABEL_DEFAULT"
    if [[ "$targets" == Yes && "$optional_target" == Yes ]]; then
        choice=$(choose_optional_component Target) || return 0
        [[ "$choice" != 'Skip Target' ]] || targets=No
    fi
    if [[ "$references" == Yes && "$optional_reference" == Yes ]]; then
        choice=$(choose_optional_component Reference) || return 0
        [[ "$choice" != 'Skip Reference' ]] || references=No
    fi
    if [[ "$requires_user_input" == Yes && "$optional_input" == Yes ]]; then
        choice=$(choose_optional_component 'User Input') || return 0
        [[ "$choice" != 'Skip User Input' ]] || requires_user_input=No
    fi
    if [[ "$git_diff_enabled" == Yes && "$optional_diff" == Yes ]]; then
        choice=$(choose_optional_component 'Git Diff') || return 0
        [[ "$choice" != 'Skip Git Diff' ]] || git_diff_enabled=No
    fi
    if [[ "$git_status_setting" != No && "$optional_status" == Yes ]]; then
        choice=$(choose_optional_component 'Git Status') || return 0
        [[ "$choice" != 'Skip Git Status' ]] || git_status_setting=No
    fi
    if [[ "$git_status_setting" == Yes || "$git_status_setting" == Both ||
          ( "$git_diff_enabled" == Yes && "$git_status_setting" == Companion ) ]]; then
        git_status_enabled=Yes
    fi
    if [[ "$targets" == Yes ]]; then
        select_custom_entities targets "$item_source" "${target_label:-target}" || return 0
        target_headings="$CUSTOM_SELECTED_HEADINGS"
        target_items="$CUSTOM_SELECTED_ITEM_IDS"
        mapfile -t target_ids <<< "$target_items"
        target_block=$(make_sync_entities_block "$target_items" target "$target_format")
        [[ -n "$target_headings" ]] && target_has_sections=Yes
    fi
    if [[ "$references" == Yes ]]; then
        if [[ "$targets" == Yes && "$reference_per_target" != No ]]; then
            [[ -n "$target_items" ]] || { report_prompt_error "No targets selected."; return 0; }
            mapping_method='Choose items for each Target'
            if ((${#target_ids[@]} > 1)); then
                mapping_method=$(choose_mapping_method Reference) || { PROMPT_RUN_CANCELLED=Yes; return 0; }
            fi
            while [[ "$mapping_method" == 'Automatically match selections' ]]; do
                select_custom_entities references "$reference_item_source" "${reference_label:-Reference}" || return 0
                mapfile -t reference_ids <<< "$CUSTOM_SELECTED_ITEM_IDS"
                if ! resolve_mapping_groups "${#target_ids[@]}" "${#reference_ids[@]}"; then
                    recovery=$(mapping_recovery "${#target_ids[@]}" "${#reference_ids[@]}" References) || recovery=Cancel
                    case "$recovery" in
                        'Change automatic selections') continue ;;
                        'Choose items for each Target') mapping_method="$recovery"; break ;;
                        *) PROMPT_RUN_CANCELLED=Yes; return 0 ;;
                    esac
                fi
                [[ -z "$CUSTOM_SELECTED_HEADINGS" ]] || reference_has_sections=Yes
                for ((target_index=0; target_index<${#target_ids[@]}; target_index++)); do
                    target_description=$(make_catalog_entity_block target "${target_ids[target_index]}" No "$target_format") || return 0
                    reference_list=""
                    for value_index in ${MAPPING_GROUPS[target_index]}; do
                        reference_description=$(make_catalog_entity_block reference "${reference_ids[value_index]}" No "$reference_format") || return 0
                        reference_list+="${reference_list:+, }$reference_description"
                    done
                    pair_value=$(printf '%s\0' "$target_description" "$reference_list" default '' "$reference_mapping_operator" | python3 "$SCRIPT_DIR/prompt_assembly.py" --format-input-pair) || return 0
                    reference_mapping+="${reference_mapping:+$'\n'}$pair_value"
                    reference_block+="${reference_block:+$'\n'}$reference_list"
                done
                break
            done
            if [[ "$mapping_method" == 'Choose items for each Target' ]]; then
            while IFS= read -r target_id; do
                [[ -n "$target_id" ]] || continue
                pair_label=$(catalog_selection_json "$target_id" | python3 "$SCRIPT_DIR/prompt_assembly.py" --user-input-selection) || return 0
                select_custom_entities references "$reference_item_source" "${reference_label:-Reference} for $pair_label" || return 0
                reference_id="$CUSTOM_SELECTED_ITEM_IDS"
                [[ -n "$reference_id" ]] || { report_prompt_error "Select at least one Reference for each Target."; PROMPT_RUN_CANCELLED=Yes; return 0; }
                target_description=$(make_catalog_entity_block target "$target_id" No "$target_format") || return 0
                reference_list=""
                while IFS= read -r current_reference; do
                    [[ -n "$current_reference" ]] || continue
                    reference_description=$(make_catalog_entity_block reference "$current_reference" No "$reference_format") || return 0
                    reference_list+="${reference_list:+, }$reference_description"
                done <<< "$reference_id"
                reference_description="$reference_list"
                pair_value=$(printf '%s\0' "$target_description" "$reference_description" default '' "$reference_mapping_operator" | python3 "$SCRIPT_DIR/prompt_assembly.py" --format-input-pair) || return 0
                reference_mapping+="${reference_mapping:+$'\n'}$pair_value"
                reference_block+="${reference_block:+$'\n'}$reference_list"
                [[ -z "$CUSTOM_SELECTED_HEADINGS" ]] || reference_has_sections=Yes
            done <<< "$target_items"
            elif [[ "$mapping_method" != 'Automatically match selections' ]]; then
                report_prompt_error "Choose a Reference mapping method."
                PROMPT_RUN_CANCELLED=Yes
                return 0
            fi
        else
            select_custom_entities references "$reference_item_source" "${reference_label:-reference}" || return 0
            reference_headings="$CUSTOM_SELECTED_HEADINGS"
            reference_items="$CUSTOM_SELECTED_ITEM_IDS"
            reference_block=$(make_sync_entities_block "$reference_items" reference "$reference_format")
            [[ -n "$reference_headings" ]] && reference_has_sections=Yes
        fi
    fi
    if [[ "$git_diff_enabled" == Yes ]]; then
        git_diff64=$(python3 "$SCRIPT_DIR/prompt_assembly.py" --git-diff \
            "${PICKER_PROJECT_ROOT:-$PWD}" 2>&1) || {
            report_prompt_error "$git_diff64"
            PROMPT_RUN_CANCELLED=Yes
            return 0
        }
        if [[ -z "$git_diff64" && "$optional_diff" != Yes ]]; then
            confirmation=$(printf '\n' | rofi -dmenu -no-custom \
                -p "No current git diff:" \
                -confirm-message "All changes are already committed and there is no current git diff. Include the git diff of the last commit instead?") || {
                PROMPT_RUN_CANCELLED=Yes
                return 0
            }
            [[ "$confirmation" == OK ]] || {
                PROMPT_RUN_CANCELLED=Yes
                return 0
            }
            git_diff64=$(python3 "$SCRIPT_DIR/prompt_assembly.py" --last-commit-diff \
                "${PICKER_PROJECT_ROOT:-$PWD}" 2>&1) || {
                report_prompt_error "$git_diff64"
                PROMPT_RUN_CANCELLED=Yes
                return 0
            }
        fi
        git_diff=$(printf '%s' "$git_diff64" | base64 -d && printf '\034') || {
            report_prompt_error "Could not decode the captured git diff."
            PROMPT_RUN_CANCELLED=Yes
            return 0
        }
        git_diff="${git_diff%$'\034'}"
    fi
    if [[ "$git_status_enabled" == Yes ]]; then
        git_status64=$(python3 "$SCRIPT_DIR/prompt_assembly.py" --git-status \
            "${PICKER_PROJECT_ROOT:-$PWD}" 2>&1) || {
            report_prompt_error "$git_status64"
            PROMPT_RUN_CANCELLED=Yes
            return 0
        }
        git_status=$(printf '%s' "$git_status64" | base64 -d && printf '\034') || {
            report_prompt_error "Could not decode the captured git status."
            PROMPT_RUN_CANCELLED=Yes
            return 0
        }
        git_status="${git_status%$'\034'}"
    fi
    if [[ "$requires_user_input" == Yes && "$targets" == Yes && "$per_target_user_input" != No ]]; then
        [[ -n "$target_items" ]] || { report_prompt_error "No targets selected."; return 0; }
        mapping_method='Choose items for each Target'
        if ((${#target_ids[@]} > 1)); then
            mapping_method=$(choose_mapping_method 'User Input') || { PROMPT_RUN_CANCELLED=Yes; return 0; }
        fi
        while [[ "$mapping_method" == 'Automatically match selections' ]]; do
            if [[ "$input_mode" != manual ]]; then
                select_custom_entities targets "$input_item_source" 'User Input' || return 0
                mapfile -t source_ids <<< "$CUSTOM_SELECTED_ITEM_IDS"
                if ! resolve_mapping_groups "${#target_ids[@]}" "${#source_ids[@]}"; then
                    recovery=$(mapping_recovery "${#target_ids[@]}" "${#source_ids[@]}" 'User Input items') || recovery=Cancel
                    case "$recovery" in
                        'Change automatic selections') continue ;;
                        'Choose items for each Target') mapping_method="$recovery"; break ;;
                        *) PROMPT_RUN_CANCELLED=Yes; return 0 ;;
                    esac
                fi
                source_groups=("${MAPPING_GROUPS[@]}")
            fi
            if [[ "$input_mode" != source ]]; then
                runtime_input_label="$input_prompt_label — values (one per line)"
                manual_values_text=$(rofi -dmenu -multiline -runtime-input -p "$runtime_input_label" </dev/null && printf '\034') || return 0
                [[ "$manual_values_text" == *$'\034' ]] || return 0
                manual_values_text="${manual_values_text%$'\034'}"
                [[ "$manual_values_text" == *$'\n' ]] || return 0
                manual_values_text="${manual_values_text%$'\n'}"
                if [[ "$optional_input" == Yes && ! "$manual_values_text" =~ [^[:space:]] && "$input_mode" == manual ]]; then
                    input_empty=Yes
                    break
                fi
                mapfile -t manual_values <<< "$manual_values_text"
                for item_value in "${manual_values[@]}"; do
                    [[ "$optional_input" != Yes || "$input_mode" != source_manual || "$item_value" =~ [^[:space:]] ]] || continue
                    [[ "$item_value" =~ [^[:space:]] ]] || { report_prompt_error "Enter one non-empty User Input value per line."; PROMPT_RUN_CANCELLED=Yes; return 0; }
                done
                if ! resolve_mapping_groups "${#target_ids[@]}" "${#manual_values[@]}"; then
                    recovery=$(mapping_recovery "${#target_ids[@]}" "${#manual_values[@]}" 'User Input values') || recovery=Cancel
                    case "$recovery" in
                        'Change automatic selections') continue ;;
                        'Choose items for each Target') mapping_method="$recovery"; break ;;
                        *) PROMPT_RUN_CANCELLED=Yes; return 0 ;;
                    esac
                fi
                manual_groups=("${MAPPING_GROUPS[@]}")
            fi
            for ((target_index=0; target_index<${#target_ids[@]}; target_index++)); do
                target_description=$(make_catalog_entity_block target "${target_ids[target_index]}" No "$target_format") || return 0
                selected_input=""; user_input=""
                if [[ "$input_mode" != manual ]]; then
                    for value_index in ${source_groups[target_index]}; do
                        item_value=$(catalog_selection_json "${source_ids[value_index]}" | python3 "$SCRIPT_DIR/prompt_assembly.py" --user-input-selection) || return 0
                        selected_input+="${selected_input:+, }$item_value"
                    done
                fi
                if [[ "$input_mode" != source ]]; then
                    for value_index in ${manual_groups[target_index]}; do
                        user_input+="${user_input:+, }${manual_values[value_index]}"
                    done
                fi
                if [[ "$input_mode" == source ]]; then
                    user_input="$selected_input"
                elif [[ "$input_mode" == source_manual ]]; then
                    user_input=$(printf 'Selected item:\n%s\nManual input:\n%s' "$selected_input" "$user_input")
                fi
                pair_value=$(printf '%s\0' "$target_description" "$user_input" "$input_format" "$input_prompt_label" "$mapping_operator" | python3 "$SCRIPT_DIR/prompt_assembly.py" --format-input-pair) || return 0
                pair_values+="${pair_values:+$'\n'}$pair_value"
                input_values+="${input_values:+$'\n'}$user_input"
            done
            break
        done
        if [[ "$mapping_method" == 'Choose items for each Target' ]]; then
        while IFS= read -r target_id; do
            [[ -n "$target_id" ]] || continue
            target_description=$(make_catalog_entity_block target "$target_id" No "$target_format") || return 0
            pair_label=$(catalog_selection_json "$target_id" | python3 "$SCRIPT_DIR/prompt_assembly.py" --user-input-selection) || return 0
            selected_input=""; user_input=""
            if [[ "$input_mode" != manual ]]; then
                select_custom_entities targets "$input_item_source" "User Input for $pair_label" || return 0
                selected_input=$(catalog_selection_json "$CUSTOM_SELECTED_ITEM_IDS" | python3 "$SCRIPT_DIR/prompt_assembly.py" --user-input-selection) || return 0
                [[ -n "$selected_input" ]] || { report_prompt_error "Invalid User Input selection."; return 0; }
            fi
            if [[ "$input_mode" != source ]]; then
                runtime_input_label="$input_prompt_label — $pair_label"
                [[ "$input_mode" != source_manual ]] || runtime_input_label="Manual input — $runtime_input_label"
                user_input=$(rofi -dmenu -multiline -runtime-input -p "$runtime_input_label" </dev/null && printf '\034') || return 0
                [[ "$user_input" == *$'\034' ]] || return 0
                user_input="${user_input%$'\034'}"
                [[ "$user_input" == *$'\n' ]] || return 0
                user_input="${user_input%$'\n'}"
                if [[ "$optional_input" == Yes && "$input_mode" == manual && ! "$user_input" =~ [^[:space:]] ]]; then
                    input_empty=Yes
                    pair_values=""; input_values=""
                    break
                fi
                [[ "$user_input" =~ [^[:space:]] || ( "$optional_input" == Yes && "$input_mode" == source_manual && -n "$selected_input" ) ]] || { report_prompt_error "A User Input value is required for every target."; return 0; }
            fi
            if [[ "$input_mode" == source ]]; then
                user_input="$selected_input"
            elif [[ "$input_mode" == source_manual ]]; then
                user_input=$(printf 'Selected item:\n%s\nManual input:\n%s' "$selected_input" "$user_input")
            fi
            if [[ "$input_mode" != source_manual ]]; then
                user_input=$(printf '%s' "$user_input" | python3 -c 'import sys; print(", ".join(line.strip() for line in sys.stdin if line.strip()), end="")')
                [[ -n "$user_input" ]] || { report_prompt_error "Enter at least one User Input value for each Target."; PROMPT_RUN_CANCELLED=Yes; return 0; }
            fi
            pair_value=$(printf '%s\0' "$target_description" "$user_input" "$input_format" "$input_prompt_label" "$mapping_operator" | python3 "$SCRIPT_DIR/prompt_assembly.py" --format-input-pair) || return 0
            pair_values+="${pair_values:+$'\n'}$pair_value"
            input_values+="${input_values:+$'\n'}$user_input"
        done <<< "$target_items"
        elif [[ "$mapping_method" != 'Automatically match selections' ]]; then
            report_prompt_error "Choose a User Input mapping method."
            PROMPT_RUN_CANCELLED=Yes
            return 0
        fi
        [[ -n "$pair_values" || "$input_empty" == Yes ]] || return 0
        user_input="$input_values"
    elif [[ "$requires_user_input" == Yes ]]; then
        if [[ "$input_mode" != manual ]]; then
            select_custom_entities targets "$input_item_source" 'User Input' || return 0
            selected_input=$(catalog_selection_json "$CUSTOM_SELECTED_ITEM_IDS" | python3 "$SCRIPT_DIR/prompt_assembly.py" --user-input-selection) || {
                report_prompt_error "Invalid User Input selection."
                return 0
            }
            [[ -n "$selected_input" ]] || { report_prompt_error "Invalid User Input selection."; return 0; }
        fi
        if [[ "$input_mode" != source ]]; then
            runtime_input_label="$input_prompt_label"
            [[ "$input_mode" == source_manual ]] && runtime_input_label="Manual input — $input_prompt_label"
            user_input=$(rofi -dmenu -multiline -runtime-input -p "$runtime_input_label" </dev/null && printf '\034') || return 0
            [[ "$user_input" == *$'\034' ]] || return 0
            user_input="${user_input%$'\034'}"
            [[ "$user_input" == *$'\n' ]] || return 0
            user_input="${user_input%$'\n'}"
        fi
        if [[ "$input_mode" == source ]]; then
            user_input="$selected_input"
        elif [[ "$input_mode" == source_manual && ( -n "$selected_input" || -n "$user_input" ) ]]; then
            user_input=$(printf 'Selected item:\n%s\nManual input:\n%s' "$selected_input" "$user_input")
        fi
        [[ -n "$input_placeholder" ]] || input_placeholder="$PROMPT_INPUT_PLACEHOLDER_DEFAULT"
    fi
    assembled64=$(printf '%s\0' "$body" "$target_block" "$reference_block" \
        "$target_has_sections" "$reference_has_sections" "$requires_user_input" \
        "$input_prompt_label" "$input_placeholder" "$user_input" "$input_placement" \
        "$target_placement" "$reference_placement" "$git_diff" "$git_status" \
        "$git_status_placement" "$git_diff_placement" "$target_format" \
        "$reference_format" "$input_format" "$git_diff_format" "$git_status_format" \
        "$pair_values" "$reference_mapping" "$optional_components" |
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
    if [[ "$targets" == Yes && "$references" == Yes && "$reference_per_target" != No ]]; then
        SELECTION_SUMMARY="Reference mappings:"$'\n'"$reference_mapping"
    fi
    if [[ "$targets" == Yes && "$requires_user_input" == Yes && "$per_target_user_input" != No ]]; then
        SELECTION_SUMMARY+="${SELECTION_SUMMARY:+$'\n\n'}User Input mappings:"$'\n'"$pair_values"
    fi
    if copy_and_paste_prompt "$assembled" 1 0; then
        PROMPT_RUN_CANCELLED=No
    else
        return $?
    fi
}

run_saved_prompt() {
    local selected_id="$1" id category64 name64 targets target_source references reference_source body64
    local requires_user_input input_prompt_label64 input_placeholder64 input_placement
    local target_placement reference_placement git_diff git_status git_status_placement item_source git_diff_placement reference_item_source target_label64 reference_label64 target_format reference_format input_format git_diff_format git_status_format input_mode input_item_source per_target_user_input mapping_operator
    local reference_per_target reference_mapping_operator optional_components
    local input_prompt_label input_placeholder body target_label64 reference_label64 target_label reference_label index selected=-1
    load_custom_prompts || return 0
    for index in "${!CUSTOM_IDS[@]}"; do [[ "${CUSTOM_IDS[index]}" == "$selected_id" ]] && selected="$index" && break; done
    if ((selected < 0)); then
        report_prompt_error "The custom prompt no longer exists."
        return 0
    fi
    IFS=$'\t' read -r id category64 name64 targets target_source references reference_source body64 \
        requires_user_input input_prompt_label64 input_placeholder64 input_placement \
        target_placement reference_placement git_diff git_status git_status_placement item_source git_diff_placement reference_item_source target_label64 reference_label64 target_format reference_format input_format git_diff_format git_status_format input_mode input_item_source per_target_user_input mapping_operator reference_per_target reference_mapping_operator optional_components \
        <<< "${CUSTOM_RECORDS[selected]}"
    body=$(decode_prompt_body "$body64" && printf '\034') || { report_prompt_error "Invalid custom prompt body."; return 0; }
    body="${body%$'\034'}"
    if [[ "$input_prompt_label64" == - ]]; then
        input_prompt_label=""
    else
        input_prompt_label=$(printf '%s' "$input_prompt_label64" | base64 -d) || return 0
    fi
    input_placeholder=$(printf '%s' "$input_placeholder64" | base64 -d) || return 0
    run_prompt_with_settings "${CUSTOM_CATEGORIES[selected]}" "${CUSTOM_NAMES[selected]}" \
        "$targets" "$target_source" "$references" "$reference_source" "$body" \
        "$requires_user_input" "$input_prompt_label" "$input_placeholder" "$input_placement" \
        "$target_placement" "$reference_placement" "${git_diff:-No}" \
        "${git_status:-No}" "${git_status_placement:-bottom}" "${item_source:-tree}" \
        "${git_diff_placement:-bottom}" "${reference_item_source:-$item_source}" \
        "$(printf '%s' "${target_label64:--}" | base64 -d)" "$(printf '%s' "${reference_label64:--}" | base64 -d)" \
        "${target_format:-default}" "${reference_format:-default}" "${input_format:-default}" \
        "${git_diff_format:-default}" "${git_status_format:-default}" "${input_mode:-manual}" "${input_item_source:-tree}" "${per_target_user_input:-No}" "${mapping_operator:-arrow}" "${reference_per_target:-No}" "${reference_mapping_operator:-arrow}" "${optional_components:-No,No,No,No,No}"
}

show_prompt_submenu() {
    local prompt="$1" selected index old_category new_category edit_payload
    local action_rows="" edit_records="" category64 name64 targets target_source references reference_source body64
    local disposition order_mode order_position requires_user_input input_prompt_label64 input_placeholder64
    local input_placement target_placement reference_placement git_diff git_status git_status_placement item_source git_diff_placement reference_item_source
    local custom_index custom_id custom_category64 custom_name64 custom_targets custom_target_source
    local custom_references custom_reference_source custom_body64 custom_body custom_requires
    local custom_label64 custom_placeholder64 custom_placement custom_target_placement custom_reference_placement
    local custom_git_diff custom_git_status custom_git_status_placement custom_label custom_placeholder
    local target_label64 reference_label64 target_label reference_label
    local delete_payload delete_kind delete_id delete_extra group_choice group_payload
    local group_marker group_id group_category group_name category_has_groups group_row
    shift
    local -a menu_entries=() menu_ids=()
    local -A custom_indices=()
    while true; do
        menu_entries=(); menu_ids=(); action_rows=""; edit_records=""
        PROMPT_EDIT_RECORD_FIELDS=()
        list_prompt_categories || return 1
        collect_prompt_order_candidates "$PROMPT_CATEGORY" || return 1
        custom_indices=()
        for custom_index in "${!CUSTOM_IDS[@]}"; do
            custom_id="${CUSTOM_IDS[custom_index]}"
            if [[ -z "${custom_indices[$custom_id]+present}" ]]; then
                custom_indices["$custom_id"]="$custom_index"
            fi
        done
        for index in "${!PROMPT_ORDER_CANDIDATE_IDS[@]}"; do
            menu_entries+=("$((index + 1)). ${PROMPT_ORDER_CANDIDATE_NAMES[index]}")
            menu_ids+=("${PROMPT_ORDER_CANDIDATE_IDS[index]}")
            action_rows+="${action_rows:+,}$index"
            custom_id="${menu_ids[index]}"; custom_index="${custom_indices[$custom_id]:--1}"
            ((custom_index >= 0 && custom_index < ${#CUSTOM_RECORDS[@]})) || {
                report_prompt_error "The selected prompt record is missing."
                return 1
            }
            IFS=$'\t' read -r custom_id custom_category64 custom_name64 custom_targets custom_target_source \
                custom_references custom_reference_source custom_body64 custom_requires custom_label64 \
                custom_placeholder64 custom_placement custom_target_placement custom_reference_placement \
                custom_git_diff custom_git_status custom_git_status_placement item_source git_diff_placement reference_item_source custom_target_label64 custom_reference_label64 custom_target_format custom_reference_format custom_input_format custom_git_diff_format custom_git_status_format custom_input_mode custom_input_item_source custom_per_target_user_input custom_mapping_operator custom_reference_per_target custom_reference_mapping_operator custom_optional_components <<< "${CUSTOM_RECORDS[custom_index]}"
            custom_body=$(decode_prompt_body "$custom_body64" && printf '\034') || return 1
            custom_body="${custom_body%$'\034'}"
            if [[ "$custom_label64" == - ]]; then
                custom_label=""
            else
                custom_label=$(printf '%s' "$custom_label64" | base64 -d) || return 1
            fi
            custom_placeholder=$(printf '%s' "$custom_placeholder64" | base64 -d) || return 1
            local custom_target_label custom_reference_label
            custom_target_label=$(printf '%s' "${custom_target_label64:--}" | base64 -d 2>/dev/null) || custom_target_label=
            custom_reference_label=$(printf '%s' "${custom_reference_label64:--}" | base64 -d 2>/dev/null) || custom_reference_label=
            append_prompt_edit_record_fields "$index" custom "$custom_id" \
                "${CUSTOM_CATEGORIES[custom_index]}" "${CUSTOM_NAMES[custom_index]}" \
                "$custom_targets" "$custom_target_source" "$custom_references" "$custom_reference_source" \
                "$custom_body" No "${CUSTOM_CATEGORIES[custom_index]}" "${CUSTOM_NAMES[custom_index]}" \
                "$custom_targets" "$custom_target_source" "$custom_references" "$custom_reference_source" \
                "$custom_body" "$((index + 1))" "$custom_requires" "$custom_label" "$custom_placeholder" \
                "$custom_requires" "$custom_label" "$custom_placeholder" \
                "$custom_placement" "$custom_placement" \
                "$custom_target_placement" "$custom_target_placement" \
                "$custom_reference_placement" "$custom_reference_placement" \
                "${custom_git_diff:-No}" "${custom_git_diff:-No}" \
                "${custom_git_status:-No}" "${custom_git_status:-No}" \
                "${custom_git_status_placement:-bottom}" "${custom_git_status_placement:-bottom}" \
                "${item_source:-tree}" "${git_diff_placement:-bottom}" "${reference_item_source:-${item_source:-tree}}" \
                "$custom_target_label" "$custom_reference_label" \
                "${custom_target_format:-default}" "${custom_reference_format:-default}" \
                "${custom_input_format:-default}" "${custom_git_diff_format:-default}" \
                "${custom_git_status_format:-default}" "${custom_input_mode:-manual}" "${custom_input_item_source:-tree}" "${custom_per_target_user_input:-No}" "${custom_mapping_operator:-arrow}" "${custom_reference_per_target:-No}" "${custom_reference_mapping_operator:-arrow}" "${custom_optional_components:-No,No,No,No,No}"
        done
        category_has_groups=0
        for group_row in "${GROUP_RECORDS[@]}"; do
            IFS=$'\t' read -r group_marker group_id group_category group_name <<< "$group_row"
            [[ "$(printf '%s' "$group_category" | base64 -d)" == "$PROMPT_CATEGORY" ]] && category_has_groups=1
        done
        if ((${#menu_entries[@]} == 0)); then
            ((category_has_groups)) || { printf '\034CATEGORY_CHANGED\n'; return 0; }
            menu_entries+=("")
            menu_ids+=("")
        fi
        ((${#PROMPT_EDIT_RECORD_FIELDS[@]})) &&
            edit_records="v16:$(printf '%s\0' "${PROMPT_EDIT_RECORD_FIELDS[@]}" | base64 -w 0)"
        selected=$(printf '%s\n' "${menu_entries[@]}" | rofi -dmenu -i -no-custom -format i \
            -prompt-actions "$action_rows" -prompt-edit-records "$edit_records" \
            -group-metadata "$(group_metadata)" \
            -group-category "$(printf '%s' "$PROMPT_CATEGORY" | base64 -w 0)" \
            -prompt-edit-categories "$(printf '%s\n' "${PROMPT_CATEGORIES[@]}" | base64 -w 0)" \
            -p "$prompt" -matching fuzzy) || return 1
        if [[ "$selected" == $'\034EDIT\034'* ]]; then
            edit_payload="${selected#$'\034EDIT\034'}"
            IFS=$'\t' read -r edit_kind edit_id category64 name64 targets target_source references reference_source \
                body64 disposition order_mode order_position requires_user_input input_prompt_label64 \
                input_placeholder64 input_placement target_placement reference_placement git_diff git_status \
                git_status_placement item_source git_diff_placement reference_item_source target_label64 reference_label64 target_format reference_format input_format git_diff_format git_status_format input_mode input_item_source group_choice per_target_user_input mapping_operator reference_per_target reference_mapping_operator optional_components <<< "$edit_payload"
            if [[ -n "$input_mode" && -z "$input_item_source" && -z "$group_choice" ]]; then
                group_choice="$input_mode"
                input_mode=manual
            fi
            if [[ -n "$target_format" && -z "$reference_format" && -z "$input_format" &&
                  -z "$git_diff_format" && -z "$git_status_format" && -z "$group_choice" ]] &&
                  ! is_content_format "$target_format"; then
                group_choice="$target_format"
                target_format=default
            fi
            if [[ "${target_label64:--}" == - ]]; then
                target_label=""
            else
                target_label=$(printf '%s' "$target_label64" | base64 -d 2>/dev/null) || {
                    report_prompt_error "Invalid Target label encoding."
                    continue
                }
            fi
            if [[ "${reference_label64:--}" == - ]]; then
                reference_label=""
            else
                reference_label=$(printf '%s' "$reference_label64" | base64 -d 2>/dev/null) || {
                    report_prompt_error "Invalid Reference label encoding."
                    continue
                }
            fi
            [[ -n "$item_source" ]] || item_source=tree
            [[ -n "$git_diff_placement" ]] || git_diff_placement=bottom
            [[ "$edit_kind" == custom ]] || { report_prompt_error "Invalid prompt identity."; continue; }
            old_category=""
            for index in "${!CUSTOM_IDS[@]}"; do
                [[ "${CUSTOM_IDS[index]}" == "$edit_id" ]] && { old_category="${CUSTOM_CATEGORIES[index]}"; break; }
            done
            if save_prompt_edit custom "$edit_id" "$category64" "$name64" "$targets" "$target_source" \
                "$references" "$reference_source" "$body64" "$disposition" "$order_mode" "$order_position" \
                "$requires_user_input" "$input_prompt_label64" "$input_placeholder64" "$input_placement" \
                "$target_placement" "$reference_placement" "$git_diff" "$git_status" "$git_status_placement" "$item_source" "$git_diff_placement" "$reference_item_source" \
                "$target_label" "$reference_label" "$group_choice" \
                "${target_format:-default}" "${reference_format:-default}" \
                "${input_format:-default}" "${git_diff_format:-default}" \
                "${git_status_format:-default}" "${input_mode:-manual}" "${input_item_source:-tree}" "${per_target_user_input:-No}" "${mapping_operator:-arrow}" "${reference_per_target:-No}" "${reference_mapping_operator:-arrow}" "${optional_components:-No,No,No,No,No}"; then
                new_category=$(printf '%s' "$category64" | base64 -d)
                [[ "$new_category" == "$old_category" ]] || { printf '\034CATEGORY_CHANGED\n'; return 0; }
            fi
            continue
        fi
        if [[ "$selected" == $'\034DUPLICATE\034'* ]]; then
            local duplicate_payload duplicate_kind duplicate_id duplicate_extra
            duplicate_payload="${selected#$'\034DUPLICATE\034'}"
            IFS=$'\t' read -r duplicate_kind duplicate_id duplicate_extra <<< "$duplicate_payload"
            if [[ "$duplicate_kind" != custom || -z "$duplicate_id" || -n "$duplicate_extra" ]]; then
                report_prompt_error "Invalid prompt duplication request."
            else
                run_group_action duplicate "$duplicate_id" || true
            fi
            continue
        fi
        if [[ "$selected" == $'\034GROUP_MOVE\034'* ]]; then
            group_payload="${selected#$'\034GROUP_MOVE\034'}"
            IFS=$'\t' read -r edit_id group_choice <<< "$group_payload"
            run_group_action move "$edit_id" "$group_choice" || true
            continue
        fi
        if [[ "$selected" == $'\034DELETE\034'* ]]; then
            delete_payload="${selected#$'\034DELETE\034'}"
            IFS=$'\t' read -r delete_kind delete_id delete_extra <<< "$delete_payload"
            if [[ "$delete_kind" != custom || -n "$delete_extra" || -z "$delete_id" ]]; then
                report_prompt_error "Invalid prompt deletion request."
                continue
            fi
            delete_prompt_record custom "$delete_id" || true
            continue
        fi
        [[ "$selected" == $'\034REFRESH\034' ]] && continue
        if [[ "$selected" == $'\034CREATE_PROMPT\034'* || "$selected" == $'\034GROUP_ACTION\034'* ]]; then
            printf '%s\n' "$selected"
            return 0
        fi
        [[ "$selected" =~ ^[0-9]+$ ]] && ((selected < ${#menu_entries[@]})) || return 1
        printf '\034SELECT\034%s\n' "${menu_ids[selected]}"
        return 0
    done
}

show_prompts_menu() {
    local chosen_action
    local pending_action="" pending_category=""
    local file_path
    local category_records category_prompt_count
    local category_index category edit_payload edit_old64 edit_new64 edit_mode edit_position edit_extra
    local category_delete64 category_delete_extra add_category_payload add_category64
    local add_category_mode add_category_position create_payload create_extra
    local create_category64 create_name64 create_targets create_target_source
    local create_references create_reference_source create_body64 create_order_mode create_order_position
    local create_requires_input create_input_label64 create_input_placeholder64
    local create_input_placement create_target_placement create_reference_placement create_git_diff
    local create_git_status create_git_status_placement create_item_source create_git_diff_placement create_reference_item_source create_target_label64 create_reference_label64 create_target_format create_reference_format create_input_format create_git_diff_format create_git_status_format
    local -a menu_options=() category_record_fields=()

    while true; do
        startup_trace 'category data preparation started'
        load_custom_prompts || return 0
        list_prompt_categories || return 0
        startup_trace 'category data preparation complete'
        menu_options=("${PROMPT_CATEGORIES[@]}" "Add Category")
        category_records=""; category_record_fields=()
        for category_index in "${!PROMPT_CATEGORIES[@]}"; do
            category="${PROMPT_CATEGORIES[category_index]}"
            category_prompt_count="${PROMPT_CATEGORY_PROMPT_COUNTS[$category]:-0}"
            category_record_fields+=("$category_index" "$category" "$((category_index + 1))" \
                "$category_prompt_count")
        done
        if ((${#category_record_fields[@]})); then
            category_records="v1:$(printf '%s\0' "${category_record_fields[@]}" | base64 -w 0)"
        fi
        if [[ -n "$pending_action" ]]; then
            chosen_action="$pending_action"
            pending_action=""
        elif [[ -n "$pending_category" ]]; then
            chosen_action="$pending_category"
            pending_category=""
        else
        chosen_action=$(
            printf '%s\n' "${menu_options[@]}" |
                rofi -dmenu -i -no-custom -category-edit-records "$category_records" \
                    -group-metadata "$(group_metadata)" \
                    -category-edit-categories "$(printf '%s\n' "${PROMPT_CATEGORIES[@]}" | base64 -w 0)" \
                    -p "Prompts:" -matching fuzzy
        ) || return 0
        fi
        [[ -n "$chosen_action" ]] || return 0
        if [[ "$chosen_action" == $'\034SOURCES\034' ]]; then
            STANDALONE_SOURCES=1
            if run_standalone_sources; then return 0; fi
            STANDALONE_SOURCES=0
            continue
        fi
        if [[ "$chosen_action" == $'\034CATEGORY_ADD\034'* ]]; then
            add_category_payload="${chosen_action#$'\034CATEGORY_ADD\034'}"
            IFS=$'\t' read -r add_category64 add_category_mode add_category_position category_delete_extra <<< "$add_category_payload"
            if [[ -n "$category_delete_extra" || -z "$add_category64" ||
                  -z "$add_category_mode" || -z "$add_category_position" ]]; then
                report_prompt_error "Invalid category creation request."
                continue
            fi
            add_prompt_category "$add_category64" "$add_category_mode" "$add_category_position" || true
            continue
        fi
        if [[ "$chosen_action" == $'\034CREATE_PROMPT\034'* ]]; then
            create_payload="${chosen_action#$'\034CREATE_PROMPT\034'}"
            IFS=$'\t' read -r create_category64 create_name64 create_targets create_target_source \
                create_references create_reference_source create_body64 create_order_mode \
                create_order_position create_requires_input create_input_label64 \
                create_input_placeholder64 create_input_placement create_target_placement \
                create_reference_placement create_git_diff create_git_status \
                create_git_status_placement create_item_source create_git_diff_placement create_reference_item_source create_target_label64 create_reference_label64 create_target_format create_reference_format create_input_format create_git_diff_format create_git_status_format create_input_mode create_input_item_source create_extra create_per_target_user_input create_mapping_operator create_reference_per_target create_reference_mapping_operator create_optional_components <<< "$create_payload"
            if [[ -n "$create_input_mode" && -z "$create_input_item_source" && -z "$create_extra" ]]; then
                create_extra="$create_input_mode"
                create_input_mode=manual
            fi
            # Older GTK clients appended the group choice immediately after
            # the labels, before content-format fields existed.
            if [[ -n "$create_target_format" && -z "$create_reference_format" &&
                  -z "$create_input_format" && -z "$create_git_diff_format" &&
                  -z "$create_git_status_format" && -z "$create_extra" ]] &&
                  ! is_content_format "$create_target_format"; then
                create_extra="$create_target_format"
                create_target_format=default
            fi
            [[ -n "$create_git_diff" ]] || create_git_diff=No
            [[ -n "$create_git_status" ]] || create_git_status=No
            [[ -n "$create_git_status_placement" ]] || create_git_status_placement=bottom
            [[ -n "$create_item_source" ]] || create_item_source=tree
            [[ -n "$create_git_diff_placement" ]] || create_git_diff_placement=bottom
            if [[ -z "$create_category64" || -z "$create_name64" ||
                  -z "$create_targets" || -z "$create_target_source" ||
                  -z "$create_references" || -z "$create_reference_source" ||
                  -z "$create_body64" || -z "$create_order_mode" ||
                  -z "$create_order_position" || -z "$create_requires_input" ||
                  -z "$create_input_label64" || -z "$create_input_placeholder64" ||
                  -z "$create_input_placement" || -z "$create_target_placement" ||
                  -z "$create_reference_placement" ]]; then
                report_prompt_error "Invalid prompt creation request."
                continue
            fi
            PROMPT_LAST_ERROR=""
            if ! save_prompt_edit new "" "$create_category64" "$create_name64" \
                "$create_targets" "$create_target_source" "$create_references" \
                "$create_reference_source" "$create_body64" Save "$create_order_mode" \
                "$create_order_position" "$create_requires_input" "$create_input_label64" \
                "$create_input_placeholder64" "$create_input_placement" \
                "$create_target_placement" "$create_reference_placement" \
                "$create_git_diff" "$create_git_status" \
                "$create_git_status_placement" "$create_item_source" "$create_git_diff_placement" "$create_reference_item_source" \
                "$(printf '%s' "${create_target_label64:--}" | base64 -d)" "$(printf '%s' "${create_reference_label64:--}" | base64 -d)" "$create_extra" \
                "${create_target_format:-default}" "${create_reference_format:-default}" \
                "${create_input_format:-default}" "${create_git_diff_format:-default}" \
                "${create_git_status_format:-default}" "${create_input_mode:-manual}" "${create_input_item_source:-tree}" "${create_per_target_user_input:-No}" "${create_mapping_operator:-arrow}" "${create_reference_per_target:-No}" "${create_reference_mapping_operator:-arrow}" "${create_optional_components:-No,No,No,No,No}"; then
                rofi -error-message "${PROMPT_LAST_ERROR:-Prompt creation failed.}" \
                    -p "Prompt Not Saved:" </dev/null >/dev/null || true
            fi
            continue
        fi
        if [[ "$chosen_action" == $'\034GROUP_ACTION\034'* ]]; then
            local group_payload group_action group_arg1 group_arg2 group_arg3
            group_payload="${chosen_action#$'\034GROUP_ACTION\034'}"
            IFS=$'\t' read -r group_action group_arg1 group_arg2 group_arg3 <<< "$group_payload"
            case "$group_action" in
                add) run_group_action add "$group_arg1" "$group_arg2" || true ;;
                rename|delete) run_group_action "$group_action" "$group_arg1" "$group_arg2" "$group_arg3" || true ;;
                *) report_prompt_error "Invalid group action." ;;
            esac
            continue
        fi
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
        local saved_choice category_found=0 category_entry menu_title
        for category_entry in "${PROMPT_CATEGORIES[@]}"; do
            [[ "$chosen_action" == "$category_entry" ]] && category_found=1 && break
        done
        ((category_found)) || return 0
        PROMPT_CATEGORY="$chosen_action"
        menu_title="$chosen_action"
        if [[ "$menu_title" =~ ^([2-9]|[1-9][0-9]+)\.\ (.*)$ ]]; then
            menu_title="${BASH_REMATCH[2]}"
        fi
        while true; do
            saved_choice=$(show_prompt_submenu "$menu_title:") || break
            [[ "$saved_choice" == $'\034CATEGORY_CHANGED' ]] && break
            if [[ "$saved_choice" == $'\034CREATE_PROMPT\034'* || "$saved_choice" == $'\034GROUP_ACTION\034'* ]]; then
                pending_action="$saved_choice"
                pending_category="$PROMPT_CATEGORY"
                break
            fi
            [[ "$saved_choice" == $'\034SELECT\034'* ]] || break
            PROMPT_RUN_CANCELLED=Yes
            run_saved_prompt "${saved_choice#$'\034SELECT\034'}"
            [[ "$PROMPT_RUN_CANCELLED" == Yes ]] || return 0
        done
    done
}

show_prompts_menu || exit 1
