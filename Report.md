# Unified Catalog Implementation

Category records use `#CATEGORY` followed by a base64-encoded name. Their order in the catalog defines category order, including empty categories. Legacy prompt-only catalogs remain supported. The locked migration incorporates the old sidecar, atomically replaces the catalog, and preserves the sidecar as `category-order.tsv.migrated.bak`. Category and prompt changes replace the complete catalog under the storage lock. Sync validates and exports category records with prompts. GTK avoids treating an unmigrated sidecar as already synchronized.

Validation: `bash -n prompt_picker.sh` passed; `python3 -m unittest discover -s tests` passed 236 tests (21 skipped). The targeted X11 empty-category flow passed. A broader opt-in GTK run was interrupted after a window-focus timeout in the prompt editor flow; it did not complete.

The following is the exact zero-context working-tree diff for the code, seed, and tests relative to the checkout baseline; it includes any changes that were already present before this implementation.

```diff
diff --git a/default-prompts.tsv b/default-prompts.tsv
index 34261d1..17aaefa 100644
--- a/default-prompts.tsv
+++ b/default-prompts.tsv
@@ -0,0 +1,11 @@
+#CATEGORY	MS4gR2l0
+#CATEGORY	Mi4gQUdFTlRTLm1k
+#CATEGORY	My4gRklMRVBBVEgubWQ=
+#CATEGORY	NC4gU1RBVEUubWQ=
+#CATEGORY	NS4gQUdFTlRfUkVQT1JULm1k
+#CATEGORY	Ni4gVEFTS19QTEFOLm1k
+#CATEGORY	Ny4gTWFya2Rvd24=
+#CATEGORY	OC4gQysr
+#CATEGORY	OS4gQ0ZE
+#CATEGORY	MTAuIEZpbGUgT3BlcmF0aW9ucw==
+#CATEGORY	MTEuIFRoZW9yeSBHdWlkZSBTZWN0aW9ucw==
diff --git a/picker_ui.py b/picker_ui.py
index b6b969d..c90c2a3 100644
--- a/picker_ui.py
+++ b/picker_ui.py
@@ -839,0 +840,2 @@ def catalog_files_are_identical(script, environment=None):
+    if os.path.exists(os.path.join(config_home, 'prompt-picker', 'category-order.tsv')):
+        return False
diff --git a/prompt_picker.sh b/prompt_picker.sh
index 365f748..1dac092 100755
--- a/prompt_picker.sh
+++ b/prompt_picker.sh
@@ -8,0 +9,59 @@ SCRIPT_DIR="$(dirname -- "$SCRIPT_PATH")"
+migrate_category_order() {
+    local directory="$1" catalog="$1/custom-prompts.tsv" sidecar="$1/category-order.tsv" lock_fd
+    [[ -f "$sidecar" ]] || return 0
+    exec {lock_fd}>"$directory/.lock" && flock -x "$lock_fd" || return 1
+    if [[ -f "$sidecar" ]]; then
+        python3 - "$catalog" "$sidecar" <<'PY'
+import base64
+import os
+from pathlib import Path
+import sys
+import tempfile
+
+catalog, sidecar = map(Path, sys.argv[1:])
+try:
+    rows = catalog.read_text(encoding='utf-8').splitlines()
+    backup = sidecar.with_name(sidecar.name + '.migrated.bak')
+    if backup.exists():
+        raise FileExistsError(f'migration backup already exists: {backup}')
+    ordered = []
+    names = set()
+    for encoded in sidecar.read_text(encoding='utf-8').splitlines():
+        name = base64.b64decode(encoded, validate=True).decode('utf-8')
+        if not name.strip() or any(ord(char) < 32 or ord(char) == 127 for char in name) or name in names:
+            raise ValueError('invalid category order')
+        names.add(name)
+        ordered.append(encoded)
+    for row in rows:
+        fields = row.split('\t')
+        if fields[0] == '#CATEGORY':
+            if len(fields) != 2:
+                raise ValueError('invalid category record')
+            name = base64.b64decode(fields[1], validate=True).decode('utf-8')
+            if not name.strip() or any(ord(char) < 32 or ord(char) == 127 for char in name):
+                raise ValueError('invalid category record')
+            if name not in names:
+                names.add(name)
+                ordered.append(fields[1])
+    contents = ''.join('#CATEGORY\t' + name + '\n' for name in ordered)
+    contents += ''.join(row + '\n' for row in rows if not row.startswith('#CATEGORY\t'))
+    fd, temporary = tempfile.mkstemp(prefix='.catalog-migration.', dir=catalog.parent)
+    try:
+        with os.fdopen(fd, 'w', encoding='utf-8') as stream:
+            stream.write(contents)
+        os.replace(temporary, catalog)
+    finally:
+        if os.path.exists(temporary):
+            os.unlink(temporary)
+    sidecar.rename(backup)
+except (OSError, UnicodeError, ValueError) as error:
+    print(f'Could not migrate category ordering: {error}', file=sys.stderr)
+    raise SystemExit(1)
+PY
+        local result=$?
+        exec {lock_fd}>&-
+        return "$result"
+    fi
+    exec {lock_fd}>&-
+}
+
@@ -11 +70 @@ sync_default_prompts() {
-    local destination="$SCRIPT_DIR/default-prompts.tsv" temporary
+    local destination="$SCRIPT_DIR/default-prompts.tsv" temporary lock_fd
@@ -13 +72,10 @@ sync_default_prompts() {
-    if ! python3 - "$source" <<'PY'
+    migrate_category_order "${source%/*}" || return 1
+    exec {lock_fd}>"${source%/*}/.lock" || { printf 'Could not lock prompt storage.\n' >&2; return 1; }
+    flock -x "$lock_fd" || { exec {lock_fd}>&-; printf 'Could not lock prompt storage.\n' >&2; return 1; }
+    temporary=$(mktemp "$SCRIPT_DIR/.default-prompts.XXXXXXXXXXXX") || { exec {lock_fd}>&-; return 1; }
+    if ! cp -- "$source" "$temporary"; then
+        rm -f -- "$temporary"
+        exec {lock_fd}>&-
+        return 1
+    fi
+    if ! python3 - "$temporary" <<'PY'
@@ -21,0 +90 @@ except (OSError, UnicodeError) as error:
+categories = set()
@@ -22,0 +92,13 @@ for number, row in enumerate(text.splitlines(), 1):
+    if row.startswith('#CATEGORY\t'):
+        import base64
+        try:
+            fields = row.split('\t')
+            assert len(fields) == 2
+            category = base64.b64decode(fields[1], validate=True).decode('utf-8')
+            assert category.strip() and not any(ord(char) < 32 or ord(char) == 127 for char in category)
+            assert category not in categories
+            categories.add(category)
+        except (ValueError, UnicodeError, AssertionError):
+            print(f'Invalid category catalog row {number}.', file=sys.stderr)
+            raise SystemExit(1)
+        continue
@@ -28,4 +109,0 @@ PY
-        return 1
-    fi
-    temporary=$(mktemp "$SCRIPT_DIR/.default-prompts.XXXXXXXXXXXX") || return 1
-    if ! cp -- "$source" "$temporary"; then
@@ -32,0 +111 @@ PY
+        exec {lock_fd}>&-
@@ -36,0 +116 @@ PY
+        exec {lock_fd}>&-
@@ -39,0 +120 @@ PY
+    exec {lock_fd}>&-
@@ -565,0 +647 @@ custom_prompt_storage() {
+    [[ ! -f "$CATEGORY_ORDER_DB" ]] || migrate_category_order "$CUSTOM_PROMPT_DIR" || return 1
@@ -577,0 +660 @@ load_custom_prompts() {
+    local CUSTOM_PROMPT_DB="${CUSTOM_PROMPT_READ_OVERRIDE:-$CUSTOM_PROMPT_DB}"
@@ -592,0 +676 @@ load_custom_prompts() {
+        [[ "$id" == '#CATEGORY' ]] && continue
@@ -658 +742 @@ delete_prompt_record() {
-    local kind="$1" id="$2" index temporary lock_fd matches=0 deleted_category
+    local kind="$1" id="$2" index lock_fd matches=0 deleted_category
@@ -676,3 +760,3 @@ delete_prompt_record() {
-    temporary=$(mktemp "$CUSTOM_PROMPT_DIR/.prompt-delete.XXXXXXXXXXXX") || {
-        exec {lock_fd}>&-; report_prompt_error "Could not create a temporary prompt catalog."; return 1;
-    }
+    list_prompt_categories || { exec {lock_fd}>&-; return 1; }
+    local -a remaining_records=()
+    local remaining_count=0
@@ -681,4 +765,2 @@ delete_prompt_record() {
-        printf '%s\n' "${CUSTOM_RECORDS[index]}" >> "$temporary" || {
-            rm -f -- "$temporary"; exec {lock_fd}>&-
-            report_prompt_error "Could not preserve existing prompts."; return 1;
-        }
+        remaining_records+=("${CUSTOM_RECORDS[index]}")
+        [[ "${CUSTOM_CATEGORIES[index]}" == "$deleted_category" ]] && ((remaining_count += 1))
@@ -686,6 +768,2 @@ delete_prompt_record() {
-    chmod 600 -- "$temporary" && mv -f -- "$temporary" "$CUSTOM_PROMPT_DB" || {
-        rm -f -- "$temporary"; exec {lock_fd}>&-; report_prompt_error "Could not save prompt deletion."; return 1;
-    }
-    CUSTOM_PROMPT_CACHE_SIGNATURE=""
-    load_custom_prompts && list_prompt_categories || { exec {lock_fd}>&-; return 1; }
-    if (( ${PROMPT_CATEGORY_PROMPT_COUNTS["$deleted_category"]:-0} == 0 )); then
+    CUSTOM_RECORDS=("${remaining_records[@]}")
+    if (( remaining_count == 0 )); then
@@ -718,0 +797 @@ save_prompt_order() {
+    local CUSTOM_PROMPT_READ_OVERRIDE="${6:-}"
@@ -761,0 +841,7 @@ save_prompt_order() {
+    while IFS= read -r record || [[ -n "$record" ]]; do
+        if [[ "$record" == $'#CATEGORY\t'* ]]; then
+            printf '%s\n' "$record" >> "$temporary" || {
+                rm -f -- "$temporary"; report_prompt_error "Could not preserve category order."; return 1;
+            }
+        fi
+    done < "${CUSTOM_PROMPT_READ_OVERRIDE:-$CUSTOM_PROMPT_DB}"
@@ -774 +860 @@ load_category_order() {
-    local category64 category index
+    local category64 category index marker rest
@@ -777,2 +863,4 @@ load_category_order() {
-    [[ -f "$CATEGORY_ORDER_DB" ]] || return 0
-    while IFS= read -r category64 || [[ -n "$category64" ]]; do
+    [[ -f "$CUSTOM_PROMPT_DB" ]] || return 0
+    while IFS=$'\t' read -r marker category64 rest; do
+        [[ "$marker" == '#CATEGORY' ]] || continue
+        [[ -z "$rest" ]] || { report_prompt_error "Invalid saved category ordering record."; return 1; }
@@ -797 +885 @@ load_category_order() {
-    done < "$CATEGORY_ORDER_DB"
+    done < "$CUSTOM_PROMPT_DB"
@@ -864 +952 @@ save_category_order() {
-    temporary=$(mktemp "$CUSTOM_PROMPT_DIR/.category-order.XXXXXXXXXXXX") || {
+    temporary=$(mktemp "$CUSTOM_PROMPT_DIR/.catalog-order.XXXXXXXXXXXX") || {
@@ -869 +957 @@ save_category_order() {
-        printf '%s\n' "$(printf '%s' "$category" | base64 -w 0)" >> "$temporary" || {
+        printf '#CATEGORY\t%s\n' "$(printf '%s' "$category" | base64 -w 0)" >> "$temporary" || {
@@ -875,3 +963,6 @@ save_category_order() {
-    if [[ -s "$temporary" ]]; then
-        if mv -f -- "$temporary" "$CATEGORY_ORDER_DB"; then return 0; fi
-    elif rm -f -- "$CATEGORY_ORDER_DB" "$temporary"; then
+    local record
+    for record in "${CUSTOM_RECORDS[@]}"; do
+        printf '%s\n' "$record" >> "$temporary" || { rm -f -- "$temporary"; return 1; }
+    done
+    if chmod 600 -- "$temporary" && mv -f -- "$temporary" "$CUSTOM_PROMPT_DB"; then
+        CUSTOM_PROMPT_CACHE_SIGNATURE=""
@@ -1115,8 +1206,10 @@ save_prompt_edit() {
-        if mv -f -- "$temporary" "$CUSTOM_PROMPT_DB"; then
-            if ! save_prompt_order custom "$identifier" "$category" "$order_mode" "$order_position"; then
-                exec {lock_fd}>&-
-                return 1
-            fi
-            exec {lock_fd}>&-
-            return 0
-        fi
+        for existing_id in "${PROMPT_CATEGORIES[@]}"; do
+            printf '#CATEGORY\t%s\n' "$(printf '%s' "$existing_id" | base64 -w 0)" >> "$temporary" || {
+                rm -f -- "$temporary"; exec {lock_fd}>&-; report_prompt_error "Could not preserve category order."; return 1;
+            }
+        done
+        save_prompt_order custom "$identifier" "$category" "$order_mode" "$order_position" "$temporary"
+        local result=$?
+        rm -f -- "$temporary"
+        exec {lock_fd}>&-
+        return "$result"
@@ -1148,8 +1241,5 @@ save_prompt_edit() {
-        if mv -f -- "$temporary" "$CUSTOM_PROMPT_DB"; then
-            if ! save_prompt_order "$kind" "$id" "$category" "$order_mode" "$order_position"; then
-                exec {lock_fd}>&-
-                return 1
-            fi
-            exec {lock_fd}>&-
-            return 0
-        fi
+        save_prompt_order "$kind" "$id" "$category" "$order_mode" "$order_position" "$temporary"
+        local result=$?
+        rm -f -- "$temporary"
+        exec {lock_fd}>&-
+        return "$result"
@@ -1247,6 +1337,5 @@ rename_prompt_category() {
-    chmod 600 -- "$temporary" && mv -f -- "$temporary" "$CUSTOM_PROMPT_DB" || {
-        rm -f -- "$temporary"; exec {lock_fd}>&-; report_prompt_error "Could not save renamed prompts."; return 1;
-    }
-    CUSTOM_PROMPT_CACHE_SIGNATURE=""
-    load_custom_prompts && list_prompt_categories || { exec {lock_fd}>&-; return 1; }
-    [[ "$old_category" == "$new_category" ]] || remove_prompt_category_from_list "$old_category"
+    mapfile -t CUSTOM_RECORDS < "$temporary"
+    rm -f -- "$temporary"
+    for index in "${!PROMPT_CATEGORIES[@]}"; do
+        [[ "${PROMPT_CATEGORIES[index]}" == "$old_category" ]] && PROMPT_CATEGORIES[index]="$new_category"
+    done
@@ -1276,5 +1365,2 @@ delete_prompt_category() {
-    chmod 600 -- "$temporary" && mv -f -- "$temporary" "$CUSTOM_PROMPT_DB" || {
-        rm -f -- "$temporary"; exec {lock_fd}>&-; report_prompt_error "Could not save category deletion."; return 1;
-    }
-    CUSTOM_PROMPT_CACHE_SIGNATURE=""
-    load_custom_prompts && list_prompt_categories || { exec {lock_fd}>&-; return 1; }
+    mapfile -t CUSTOM_RECORDS < "$temporary"
+    rm -f -- "$temporary"
diff --git a/tests/test_picker_gui.py b/tests/test_picker_gui.py
index ef664bf..55af2f7 100644
--- a/tests/test_picker_gui.py
+++ b/tests/test_picker_gui.py
@@ -487 +487,2 @@ class PickerGuiTests(unittest.TestCase):
-        self.assertEqual(database.read_text(), second + '\n')
+        self.assertEqual([row for row in database.read_text().splitlines()
+                          if not row.startswith('#CATEGORY\t')], [second])
@@ -566 +567,2 @@ class PickerGuiTests(unittest.TestCase):
-        records = [row.split('\t') for row in database.read_text().splitlines()]
+        records = [row.split('\t') for row in database.read_text().splitlines()
+                   if not row.startswith('#CATEGORY\t')]
@@ -575,4 +577,2 @@ class PickerGuiTests(unittest.TestCase):
-        ordering = [row.split('\t') for row in
-                    (store / 'prompt-order.tsv').read_text().splitlines()]
-        category_order = [row[2] for row in ordering
-                          if base64.b64decode(row[0]).decode() == 'GUI Create Category']
+        category_order = [row[0] for row in records
+                          if base64.b64decode(row[1]).decode() == 'GUI Create Category']
@@ -609 +609,3 @@ class PickerGuiTests(unittest.TestCase):
-        fields = database.read_text().strip().split('\t')
+        fields = next(row.split('\t') for row in database.read_text().splitlines()
+                      if not row.startswith('#CATEGORY\t') and
+                      base64.b64decode(row.split('\t')[2]).decode() == 'GUI Created Diff')
@@ -641,2 +643,3 @@ class PickerGuiTests(unittest.TestCase):
-        saved_categories = [base64.b64decode(row).decode() for row in
-                            (store / 'category-order.tsv').read_text().splitlines()]
+        saved_categories = [base64.b64decode(row.split('\t')[1]).decode() for row in
+                            (store / 'custom-prompts.tsv').read_text().splitlines()
+                            if row.startswith('#CATEGORY\t')]
@@ -644 +647 @@ class PickerGuiTests(unittest.TestCase):
-        self.assertFalse((store / 'custom-prompts.tsv').exists())
+        self.assertTrue((store / 'custom-prompts.tsv').exists())
@@ -726 +729,2 @@ class PickerGuiTests(unittest.TestCase):
-        self.assertEqual(database.read_text().splitlines(), [records[1], records[3]])
+        self.assertEqual([row for row in database.read_text().splitlines()
+                          if not row.startswith('#CATEGORY\t')], [records[1], records[3]])
@@ -753 +757,2 @@ class PickerGuiTests(unittest.TestCase):
-        self.assertEqual(database.read_text(), edit_dev + '\n')
+        self.assertEqual([row for row in database.read_text().splitlines()
+                          if not row.startswith('#CATEGORY\t')], [edit_dev])
diff --git a/tests/test_picker_ui.py b/tests/test_picker_ui.py
index d397f43..c1c9eca 100644
--- a/tests/test_picker_ui.py
+++ b/tests/test_picker_ui.py
@@ -1,0 +2 @@ import base64
+import fcntl
@@ -1930 +1931 @@ class PromptDeleteFlowTests(unittest.TestCase):
-        self.assertEqual(len(defaults), len(self.script.with_name('default-prompts.tsv').read_text().splitlines()))
+        self.assertEqual(len(defaults), sum(not row.startswith('#CATEGORY\t') for row in self.script.with_name('default-prompts.tsv').read_text().splitlines()))
@@ -2133 +2134 @@ class PromptDeleteFlowTests(unittest.TestCase):
-        rows = [line.split('\t') for line in (store / 'custom-prompts.tsv').read_text().splitlines()]
+        rows = [line.split('\t') for line in (store / 'custom-prompts.tsv').read_text().splitlines() if not line.startswith('#CATEGORY\t')]
@@ -2135 +2136 @@ class PromptDeleteFlowTests(unittest.TestCase):
-        self.assertEqual(len(rows), len(self.script.with_name('default-prompts.tsv').read_text().splitlines()))
+        self.assertEqual(len(rows), sum(not row.startswith('#CATEGORY\t') for row in self.script.with_name('default-prompts.tsv').read_text().splitlines()))
@@ -2262 +2263 @@ class PromptDeleteFlowTests(unittest.TestCase):
-                self.script.with_name('default-prompts.tsv').read_text().splitlines()]
+                self.script.with_name('default-prompts.tsv').read_text().splitlines() if not line.startswith('#CATEGORY\t')]
@@ -2387 +2388 @@ class PromptDeleteFlowTests(unittest.TestCase):
-        saved_records = [line.split('\t') for line in db.read_text().splitlines()]
+        saved_records = [line.split('\t') for line in db.read_text().splitlines() if not line.startswith('#CATEGORY\t')]
@@ -2435 +2436 @@ class PromptDeleteFlowTests(unittest.TestCase):
-        fields = database.read_text().strip().split('\t')
+        fields = next(row for row in database.read_text().splitlines() if not row.startswith('#CATEGORY\t')).split('\t')
@@ -2490 +2491 @@ class PromptDeleteFlowTests(unittest.TestCase):
-        fields = database.read_text().strip().split('\t')
+        fields = next(row for row in database.read_text().splitlines() if not row.startswith('#CATEGORY\t')).split('\t')
@@ -2643 +2644 @@ class PromptDeleteFlowTests(unittest.TestCase):
-        fields = database.read_text().strip().split('\t')
+        fields = next(row for row in database.read_text().splitlines() if not row.startswith('#CATEGORY\t')).split('\t')
@@ -2700 +2701 @@ class PromptDeleteFlowTests(unittest.TestCase):
-                          (store / 'custom-prompts.tsv').read_text().splitlines()]
+                          (store / 'custom-prompts.tsv').read_text().splitlines() if not line.startswith('#CATEGORY\t')]
@@ -2705 +2706 @@ class PromptDeleteFlowTests(unittest.TestCase):
-                           for row in (store / 'custom-prompts.tsv').read_text().splitlines()]
+                           for row in (store / 'custom-prompts.tsv').read_text().splitlines() if not row.startswith('#CATEGORY\t')]
@@ -2735 +2736 @@ class PromptDeleteFlowTests(unittest.TestCase):
-                  (Path(config.name) / 'prompt-picker' / 'custom-prompts.tsv').read_text().splitlines()]
+                  (Path(config.name) / 'prompt-picker' / 'custom-prompts.tsv').read_text().splitlines() if not line.startswith('#CATEGORY\t')]
@@ -2740,2 +2741,2 @@ class PromptDeleteFlowTests(unittest.TestCase):
-        category_order = (Path(config.name) / 'prompt-picker' / 'category-order.tsv').read_text()
-        self.assertIn(self.encoded('Created Category'), category_order.splitlines())
+        catalog = (Path(config.name) / 'prompt-picker' / 'custom-prompts.tsv').read_text()
+        self.assertIn('#CATEGORY\t' + self.encoded('Created Category'), catalog.splitlines())
@@ -2762,2 +2763,2 @@ class PromptDeleteFlowTests(unittest.TestCase):
-        saved_order = [base64.b64decode(row).decode() for row in
-                       (store / 'category-order.tsv').read_text().splitlines()]
+        saved_order = [base64.b64decode(row.split('\t')[1]).decode() for row in
+                       (store / 'custom-prompts.tsv').read_text().splitlines() if row.startswith('#CATEGORY\t')]
@@ -2778 +2779 @@ class PromptDeleteFlowTests(unittest.TestCase):
-        stored_prompts = (store / 'custom-prompts.tsv').read_text().splitlines()
+        stored_prompts = [row for row in (store / 'custom-prompts.tsv').read_text().splitlines() if not row.startswith('#CATEGORY\t')]
@@ -2967 +2968 @@ class PromptDeleteFlowTests(unittest.TestCase):
-        self.assertEqual(db.read_text(), second + '\ttree\tbottom\n')
+        self.assertEqual(db.read_text(), '#CATEGORY\t' + self.encoded('Test Category') + '\n' + second + '\ttree\tbottom\n')
@@ -3031 +3032 @@ class PromptDeleteFlowTests(unittest.TestCase):
-        self.assertEqual(db.read_text(), second + '\ttree\tbottom\n')
+        self.assertEqual(db.read_text(), '#CATEGORY\t' + self.encoded('Test Category') + '\n' + second + '\ttree\tbottom\n')
@@ -3091 +3092 @@ class PromptDeleteFlowTests(unittest.TestCase):
-        rows = [row.split('\t') for row in custom.read_text().splitlines()]
+        rows = [row.split('\t') for row in custom.read_text().splitlines() if not row.startswith('#CATEGORY\t')]
@@ -3095,2 +3096,2 @@ class PromptDeleteFlowTests(unittest.TestCase):
-        ordered_categories = [base64.b64decode(row).decode()
-                              for row in category_order.read_text().splitlines()]
+        ordered_categories = [base64.b64decode(row.split('\t')[1]).decode()
+                              for row in custom.read_text().splitlines() if row.startswith('#CATEGORY\t')]
@@ -3131,2 +3132,2 @@ class PromptDeleteFlowTests(unittest.TestCase):
-        ordered_categories = [base64.b64decode(row).decode()
-                              for row in category_order.read_text().splitlines()]
+        ordered_categories = [base64.b64decode(row.split('\t')[1]).decode()
+                              for row in custom.read_text().splitlines() if row.startswith('#CATEGORY\t')]
@@ -3165,3 +3166,3 @@ class PromptDeleteFlowTests(unittest.TestCase):
-        self.assertEqual([row.split('\t')[0] for row in custom.read_text().splitlines()], ['keep'])
-        ordered_categories = [base64.b64decode(row).decode()
-                              for row in category_order.read_text().splitlines()]
+        self.assertEqual([row.split('\t')[0] for row in custom.read_text().splitlines() if not row.startswith('#CATEGORY\t')], ['keep'])
+        ordered_categories = [base64.b64decode(row.split('\t')[1]).decode()
+                              for row in custom.read_text().splitlines() if row.startswith('#CATEGORY\t')]
@@ -3197 +3198 @@ class PromptDeleteFlowTests(unittest.TestCase):
-        rows = custom.read_text().splitlines()
+        rows = [row for row in custom.read_text().splitlines() if not row.startswith('#CATEGORY\t')]
@@ -3219,2 +3220,2 @@ class PromptDeleteFlowTests(unittest.TestCase):
-        rows = [line.split('\t') for line in seeded.read_text().splitlines()]
-        self.assertEqual(len(rows), len(self.script.with_name('default-prompts.tsv').read_text().splitlines()))
+        rows = [line.split('\t') for line in seeded.read_text().splitlines() if not line.startswith('#CATEGORY\t')]
+        self.assertEqual(len(rows), sum(not row.startswith('#CATEGORY\t') for row in self.script.with_name('default-prompts.tsv').read_text().splitlines()))
@@ -3251,0 +3253,83 @@ class PromptDeleteFlowTests(unittest.TestCase):
+    def test_migration_preserves_empty_categories_and_is_idempotent(self):
+        config = self.make_no_list_config()
+        self.addCleanup(config.cleanup)
+        store = Path(config.name) / 'prompt-picker'
+        store.mkdir()
+        catalog = store / 'custom-prompts.tsv'
+        original = self.custom_record('id', 'Populated', 'Prompt', 'body') + '\n'
+        catalog.write_text(original)
+        sidecar = store / 'category-order.tsv'
+        sidecar_contents = self.encoded('Empty') + '\n' + self.encoded('Populated') + '\n'
+        sidecar.write_text(sidecar_contents)
+
+        requests, _ = self.run_picker(config.name, lambda request, index: None)
+        menu = next(item for item in requests if self.menu_title(item) == 'Prompts:')
+        self.assertLess(menu['items'].index('Empty'), menu['items'].index('Populated'))
+        self.assertFalse(sidecar.exists())
+        self.assertEqual((store / 'category-order.tsv.migrated.bak').read_text(), sidecar_contents)
+        migrated = catalog.read_bytes()
+        self.assertIn(('#CATEGORY\t' + self.encoded('Empty') + '\n').encode(), migrated)
+        self.assertTrue(migrated.endswith(original.encode()))
+        self.run_picker(config.name, lambda request, index: None)
+        self.assertEqual(catalog.read_bytes(), migrated)
+
+    def test_sync_migrates_and_round_trips_empty_categories(self):
+        with tempfile.TemporaryDirectory(prefix='picker-catalog-roundtrip-') as directory:
+            root = Path(directory) / 'tool'
+            root.mkdir()
+            script = root / 'prompt_picker.sh'
+            shutil.copyfile(self.script, script)
+            seed = root / 'default-prompts.tsv'
+            seed.write_text('old\n')
+            config = Path(directory) / 'config'
+            store = config / 'prompt-picker'
+            store.mkdir(parents=True)
+            catalog = store / 'custom-prompts.tsv'
+            catalog.write_text(self.custom_record('id', 'Populated', 'Prompt', 'body') + '\n')
+            (store / 'category-order.tsv').write_text(self.encoded('Empty') + '\n')
+            environment = dict(os.environ, XDG_CONFIG_HOME=str(config))
+            result = subprocess.run(['bash', str(script), '--sync-default-prompts'],
+                                    env=environment, capture_output=True, text=True)
+            self.assertEqual(result.returncode, 0, result.stderr)
+            self.assertEqual(seed.read_bytes(), catalog.read_bytes())
+            self.assertIn('#CATEGORY\t' + self.encoded('Empty'), seed.read_text().splitlines())
+            self.assertTrue((store / 'category-order.tsv.migrated.bak').exists())
+            catalog.unlink()
+            second_config = self.make_no_list_config()
+            self.addCleanup(second_config.cleanup)
+            second_store = Path(second_config.name) / 'prompt-picker'
+            second_store.mkdir()
+            shutil.copyfile(seed, second_store / 'custom-prompts.tsv')
+            requests, _ = self.run_picker(second_config.name, lambda request, index: None)
+            menu = next(item for item in requests if self.menu_title(item) == 'Prompts:')
+            self.assertIn('Empty', menu['items'])
+
+    def test_catalog_with_explicit_empty_category_loads_without_sidecar(self):
+        config = self.make_no_list_config()
+        self.addCleanup(config.cleanup)
+        store = Path(config.name) / 'prompt-picker'
+        store.mkdir()
+        (store / 'custom-prompts.tsv').write_text('#CATEGORY\t' + self.encoded('Empty') + '\n')
+        requests, _ = self.run_picker(config.name, lambda request, index: None)
+        menu = next(item for item in requests if self.menu_title(item) == 'Prompts:')
+        self.assertIn('Empty', menu['items'])
+        self.assertFalse((store / 'category-order.tsv').exists())
+
+    def test_invalid_sidecar_does_not_change_catalog_or_create_backup(self):
+        config = self.make_no_list_config()
+        self.addCleanup(config.cleanup)
+        store = Path(config.name) / 'prompt-picker'
+        store.mkdir()
+        catalog = store / 'custom-prompts.tsv'
+        original = self.custom_record('id', 'Category', 'Prompt', 'body') + '\n'
+        catalog.write_text(original)
+        sidecar = store / 'category-order.tsv'
+        sidecar.write_text('invalid base64!\n')
+        environment = dict(os.environ, XDG_CONFIG_HOME=config.name)
+        result = subprocess.run(['bash', str(self.script), '--sync-default-prompts'],
+                                env=environment, capture_output=True, text=True)
+        self.assertNotEqual(result.returncode, 0)
+        self.assertEqual(catalog.read_text(), original)
+        self.assertTrue(sidecar.exists())
+        self.assertFalse((store / 'category-order.tsv.migrated.bak').exists())
+
@@ -3271,0 +3356,33 @@ class PromptDeleteFlowTests(unittest.TestCase):
+    def test_sync_waits_for_catalog_writer_and_exports_its_completed_update(self):
+        with tempfile.TemporaryDirectory(prefix='picker-sync-lock-') as directory:
+            root = Path(directory) / 'tool'
+            root.mkdir()
+            script = root / 'prompt_picker.sh'
+            shutil.copyfile(self.script, script)
+            seed = root / 'default-prompts.tsv'
+            seed.write_text('original seed\n')
+            config_home = Path(directory) / 'config'
+            store = config_home / 'prompt-picker'
+            store.mkdir(parents=True)
+            live_path = store / 'custom-prompts.tsv'
+            live_path.write_text(self.custom_record('old', 'Category', 'Old', 'old') + '\n')
+            updated = self.custom_record('new', 'Category', 'New', 'new') + '\n'
+            environment = os.environ.copy()
+            environment['XDG_CONFIG_HOME'] = str(config_home)
+            with (store / '.lock').open('w') as lock:
+                fcntl.flock(lock, fcntl.LOCK_EX)
+                process = subprocess.Popen(['bash', str(script), '--sync-default-prompts'],
+                                           cwd=root, env=environment,
+                                           stdout=subprocess.PIPE, stderr=subprocess.PIPE,
+                                           text=True)
+                try:
+                    with self.assertRaises(subprocess.TimeoutExpired):
+                        process.wait(timeout=0.2)
+                    self.assertEqual(seed.read_text(), 'original seed\n')
+                    live_path.write_text(updated)
+                finally:
+                    fcntl.flock(lock, fcntl.LOCK_UN)
+                _stdout, stderr = process.communicate(timeout=10)
+            self.assertEqual(process.returncode, 0, stderr)
+            self.assertEqual(seed.read_text(), updated)
+
```
