#!/usr/bin/env bash
# style_gate.sh — tinySOA style/constraint gate on a diff.
# Authoritative tools: ruff + black (format) + mypy (types), configured in pyproject.toml.
# Usage:
#   bash .claude/scripts/style_gate.sh                          # working tree vs HEAD
#   bash .claude/scripts/style_gate.sh --paths src --paths tests # scope (repeatable)
#   bash .claude/scripts/style_gate.sh <base>..<head> [--paths ...]
#   bash .claude/scripts/style_gate.sh <patchfile>
#   add --fix for whitespace-only auto-repair (TS3); working-tree mode only
# Exit: 0 = PASS, 1 = violations found (mapped to TS ids), 2 = usage / no input.
# The worktree mode includes untracked .py files (git diff HEAD does not).
# Rule definitions: .claude/references/tinysoa-constraints.md (TS1-TS10).
set -euo pipefail
cd "$(git rev-parse --show-toplevel)"

FIX=0
RANGE=""
PATCHFILE=""
PATHS=()

usage() {
	sed -n '3,13p' "$0" >&2
	exit 2
}

while [[ $# -gt 0 ]]; do
	case "$1" in
	--fix) FIX=1; shift ;;
	--paths)
		[[ $# -ge 2 ]] || usage
		PATHS+=("$2"); shift 2 ;;
	*..*) RANGE="$1"; shift ;;
	*) PATCHFILE="$1"; shift ;;
	esac
done

[[ -z "$RANGE" || -z "$PATCHFILE" ]] || {
	echo "ERROR: give either a range or a patchfile, not both" >&2
	usage
}
for p in "${PATHS[@]}"; do
	[[ -e "$p" ]] || { echo "ERROR: --paths target does not exist: $p" >&2; usage; }
done

TMP_PATCH=""
TMP_PY=""
cleanup() {
	[[ -z "$TMP_PATCH" ]] || rm -f "$TMP_PATCH"
	[[ -z "$TMP_PY" ]] || rm -f "$TMP_PY"
}
trap cleanup EXIT

PYTHON_BIN="${PYTHON:-}"
if [[ -z "$PYTHON_BIN" ]]; then
	if [[ -x .venv/bin/python ]]; then PYTHON_BIN=.venv/bin/python; else PYTHON_BIN=python3; fi
fi
python_has() {
	"$PYTHON_BIN" -c 'import importlib.util,sys;sys.exit(0 if importlib.util.find_spec(sys.argv[1]) else 1)' "$1" >/dev/null 2>&1
}
tool() { # module -> "python -m module" or CLI
	if python_has "$1"; then echo "$PYTHON_BIN -m $1"; elif command -v "$1" >/dev/null 2>&1; then echo "$1"; else echo ""; fi
}

changed_py() {
	if [[ ${#PATHS[@]} -gt 0 ]]; then
		git diff --name-only HEAD -- "${PATHS[@]}"
	else
		git diff --name-only HEAD
	fi | grep -E '\.py$' || true
}

untracked_py() {
	if [[ ${#PATHS[@]} -gt 0 ]]; then
		git ls-files --others --exclude-standard -- "${PATHS[@]}"
	else
		git ls-files --others --exclude-standard
	fi | grep -E '\.py$' || true
}

# --fix is a working-tree operation: ranges and patches describe other content.
if [[ "$FIX" -eq 1 ]]; then
	[[ -z "$RANGE" && -z "$PATCHFILE" ]] || {
		echo "ERROR: --fix only applies to the working tree (no range/patchfile)" >&2
		usage
	}
	while IFS= read -r f; do
		[[ -n "$f" && -f "$f" ]] || continue
		sed -i 's/[[:space:]]*$//' "$f"
		[[ -z "$(tail -c1 "$f")" ]] || printf '\n' >> "$f"
	done < <(
		changed_py
		untracked_py
	)
	echo "--- --fix: whitespace-only repair applied (TS3 subset) ---"
fi

# Materialize every mode into one patch file so supplementary scans see the same input.
if [[ -n "$PATCHFILE" ]]; then
	[[ -f "$PATCHFILE" && -s "$PATCHFILE" ]] || {
		echo "ERROR: patchfile missing or empty: $PATCHFILE" >&2
		usage
	}
	EFFECTIVE_PATCH="$PATCHFILE"
else
	TMP_PATCH=$(mktemp)
	sd_args=()
	[[ -n "$RANGE" ]] && sd_args+=("$RANGE")
	for p in "${PATHS[@]}"; do sd_args+=(--paths "$p"); done
	bash .claude/scripts/snapshot_diff.sh "${sd_args[@]}" > "$TMP_PATCH"
	EFFECTIVE_PATCH="$TMP_PATCH"
fi

TOTAL_FILES=$(grep -c '^diff --git ' "$EFFECTIVE_PATCH" || true)
if [[ "$TOTAL_FILES" -eq 0 ]]; then
	echo "ERROR: collected 0 files — empty input is a usage error, not a PASS." >&2
	echo "       Check the range / --paths scope (a bare directory is not a diff argument)." >&2
	exit 2
fi

# Filters: ruff/black/mypy are Python-only. Non-Python files are a no-op PASS.
TMP_PY=$(mktemp)
awk '/^diff --git / { keep = ($NF ~ /\.py$/) } keep { print }' "$EFFECTIVE_PATCH" > "$TMP_PY"
FILE_COUNT=$(grep -c '^+++ b/' "$TMP_PY" || true)
if [[ "$FILE_COUNT" -eq 0 ]]; then
	echo "=== [1/4] ruff (skipped: 0 Python files in scope) ==="
	echo "=== [2/4] black (skipped) ==="
	echo "=== [3/4] mypy (skipped) ==="
	echo "=== [4/4] supplementary checks (skipped) ==="
	echo "GATE: PASS (no Python files)"
	exit 0
fi
EFFECTIVE_PATCH="$TMP_PY"

changed_files() { grep '^+++ b/' "$EFFECTIVE_PATCH" | sed 's|^+++ b/||' || true; }
new_files() {
	awk '/^diff --git/ { f="" } /^new file mode/ { nf=1 } /^\+\+\+ b\// { if (nf==1) { sub(/^\+\+\+ b\//,""); print; nf=0 } }' \
		"$EFFECTIVE_PATCH"
}
added_lines_of() { # $1 = file, exact match on the patch header line
	awk -v tgt="b/$1" '
		/^diff --git/ { c = (substr($0, length($0) - length(tgt) + 1) == tgt) }
		c && /^\+/ && !/^\+\+\+/ { print substr($0,2) }
	' "$EFFECTIVE_PATCH"
}

FAIL=0
SKIP_TOOLS="${STYLE_GATE_SKIP_TOOLS:-0}"

echo "=== [1/4] ruff check (format/import/whitespace, $FILE_COUNT file(s)) ==="
if [[ "$SKIP_TOOLS" == "1" ]]; then
	echo "SKIP: tools disabled (STYLE_GATE_SKIP_TOOLS=1)"
elif RUFF=$(tool ruff) && [[ -n "$RUFF" ]]; then
	mapfile -t EXISTING < <(changed_files | while IFS= read -r f; do [[ -f "$f" ]] && echo "$f"; done)
	if [[ ${#EXISTING[@]} -eq 0 ]]; then
		echo "SKIP: no changed file present on disk (patch/deleted-only input)"
	else
		if $RUFF check "${EXISTING[@]}"; then
			echo "PASS: ruff clean"
		else
			echo "TS1/TS3 FAIL: ruff violations above"
			FAIL=1
		fi
	fi
else
	echo "SKIP: ruff not installed (install requirements-dev.txt)"
fi

echo "=== [2/4] black --check (changed Python files present on disk) ==="
if [[ "$SKIP_TOOLS" == "1" ]]; then
	echo "SKIP: tools disabled"
elif BLACK=$(tool black) && [[ -n "$BLACK" ]]; then
	mapfile -t EXISTING < <(changed_files | while IFS= read -r f; do [[ -f "$f" ]] && echo "$f"; done)
	if [[ ${#EXISTING[@]} -eq 0 ]]; then
		echo "SKIP: no changed file present on disk (patch/deleted-only input)"
	elif $BLACK --check --diff --exclude '/(\.venv|\.agent-flow|third_party)/' "${EXISTING[@]}"; then
		echo "PASS: changed files black-clean"
	else
		echo "TS1 FAIL: changed file not black-formatted (run black on the file)"
		FAIL=1
	fi
else
	echo "SKIP: black not installed"
fi

echo "=== [3/4] mypy (src/tinysoa when any src file changed) ==="
if [[ "$SKIP_TOOLS" == "1" ]]; then
	echo "SKIP: tools disabled"
elif ! changed_files | grep -q '^src/tinysoa/'; then
	echo "SKIP: no src/tinysoa change in scope"
elif MYPY=$(tool mypy) && [[ -n "$MYPY" ]]; then
	if $MYPY --show-error-codes src/tinysoa; then
		echo "PASS: mypy clean"
	else
		echo "TS2 FAIL: mypy errors above"
		FAIL=1
	fi
else
	echo "SKIP: mypy not installed"
fi

echo "=== [4/4] supplementary checks (added lines / new files only) ==="

# TS4: new src module missing future annotations (__init__.py exempt).
while IFS= read -r f; do
	[[ -z "$f" ]] && continue
	[[ "$f" == src/tinysoa/* && "$f" != */__init__.py ]] || continue
	if ! added_lines_of "$f" | awk 'NR<=40' | grep -q 'from __future__ import annotations'; then
		echo "TS4 FAIL: new module missing 'from __future__ import annotations': $f"
		FAIL=1
	fi
done < <(new_files | grep -E '^src/tinysoa/.*\.py$' || true)

# TS5-TS7: added-line scans.
while IFS= read -r f; do
	[[ -z "$f" ]] && continue
	while IFS= read -r line; do
		[[ -z "$line" ]] && continue
		if echo "$line" | grep -qE '^[[:space:]]*except[[:space:]]*:'; then
			echo "TS5 FAIL: bare except in $f: $line"
			FAIL=1
		fi
		if [[ "$f" == tests/* ]] && echo "$line" | grep -qE 'unittest\.TestCase|\(TestCase\)'; then
			echo "TS6 FAIL: unittest.TestCase in $f — use pytest: $line"
			FAIL=1
		fi
		if [[ "$f" == src/* || "$f" == tests/* ]] && echo "$line" | grep -qE '\btime\.sleep\('; then
			echo "TS7 FAIL: time.sleep( in async project $f — use asyncio.sleep: $line"
			FAIL=1
		fi
	done < <(added_lines_of "$f")
done < <(changed_files)

# TS8: EventBus implementation must define all four abstract methods.
EB_METHODS=('async def publish' 'def subscribe' 'def unsubscribe' 'def get_subscribers_count')
while IFS= read -r f; do
	[[ -z "$f" ]] && continue
	DECL=$(added_lines_of "$f" | grep -E '^[[:space:]]*class[[:space:]]+[A-Za-z_][A-Za-z0-9_]*\(.*\b(EventBus|ManagedEventBus)\b.*\)' | head -1 || true)
	[[ -n "$DECL" ]] || continue
	BODY=$( { added_lines_of "$f"; if [[ -f "$f" ]]; then cat "$f"; fi; } )
	for m in "${EB_METHODS[@]}"; do
		if ! grep -qE "(^|[[:space:]])${m// /[[:space:]]+}" <<<"$BODY"; then
			echo "TS8 FAIL: EventBus implementation missing '$m': $f"
			FAIL=1
		fi
	done
done < <(changed_files)

# TS9: newly added example directory must ship a Makefile and be registered.
if [[ -z "$PATCHFILE" && -z "$RANGE" ]]; then
	while IFS= read -r f; do
		[[ "$f" == examples/*/* ]] || continue
		name=$(echo "$f" | cut -d/ -f2)
		[[ -n "$name" ]] || continue
		if ! git ls-tree -d --name-only HEAD "examples/$name" | grep -qx "examples/$name"; then
			if [[ ! -f "examples/$name/Makefile" ]]; then
				echo "TS9 FAIL: new example '$name' has no Makefile (needs help/tmux targets)"
				FAIL=1
			fi
			if ! grep -q "$name" examples/Makefile 2>/dev/null; then
				echo "TS9 FAIL: new example '$name' not registered in examples/Makefile"
				FAIL=1
			fi
		fi
	done < <(changed_files)
fi

echo "=== result ==="
if [[ "$FAIL" -ne 0 ]]; then
	echo "GATE: FAIL — fix by TS id (see .claude/references/tinysoa-constraints.md)"
	exit 1
fi
echo "GATE: PASS"
