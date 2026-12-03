# SYNTAX: TYPE | LABEL | PATH
# LABEL: Mechanical conversion of filename snake_case to Title Case + type suffix. NEVER add subjective words like "placeholder", "temporary", or status notes.
# TYPES: MD (docs), H (headers), CPP (sources), EXE (tests/mains), CFG (configs), TSV (tab-separated data), SH (Shell Script), PY (Python Script)
# Keep exact section headers below. Append new verified project files in-place.

# docs
MD | Readme | README.md
MD | Agents | AGENTS.md
MD | Filepath | FILEPATH.md
MD | Report | Report.md

# Config
CFG | Gitignore | .gitignore
TSV | Default Prompts | default-prompts.tsv

# Shell Script
SH | Prompt Picker | prompt_picker.sh

# Python Script
PY | Picker Ui | picker_ui.py
PY | Project Context | project_context.py
PY | Project Candidate Scanner | project_candidate_scanner.py
PY | Prompt Assembly | prompt_assembly.py
PY | Prompt Groups | prompt_groups.py
PY | Test Git Remove | tests/test_git_remove.py
PY | Test Picker Gui | tests/test_picker_gui.py
PY | Test Picker Ui | tests/test_picker_ui.py
PY | Test Project Context | tests/test_project_context.py
PY | Test Project Candidate Scanner | tests/test_project_candidate_scanner.py
PY | Test Prompt Groups | tests/test_prompt_groups.py
