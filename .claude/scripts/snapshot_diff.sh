#!/usr/bin/env bash
# snapshot_diff.sh — emit ONE frozen patch to stdout (worktree or commit range).
# Both the style gate and the review orchestrator consume this, so every consumer
# sees identical bytes; worktree mode includes untracked files (git diff HEAD does not).
# Usage:
#   bash .claude/scripts/snapshot_diff.sh [<base>..<head>] [--paths <p>]... [--all-files]
#   default: working tree vs HEAD, .py only
#   --paths <p>   scope to a path (repeatable); pathspecs are a UNION, so no glob mix
#   --all-files   keep every extension (review); default keeps only .py (style gate)
# Exit: 0 = patch on stdout (may be empty), 2 = usage error.
set -euo pipefail
cd "$(git rev-parse --show-toplevel)"

RANGE=""
PATHS=()
ALL=0

usage() { sed -n '3,10p' "$0" >&2; exit 2; }

while [[ $# -gt 0 ]]; do
	case "$1" in
	--paths)
		[[ $# -ge 2 ]] || usage
		PATHS+=("$2"); shift 2 ;;
	--all-files) ALL=1; shift ;;
	*..*) RANGE="$1"; shift ;;
	*) echo "ERROR: unknown argument: $1" >&2; usage ;;
	esac
done

for p in "${PATHS[@]}"; do
	[[ -e "$p" ]] || { echo "ERROR: --paths target does not exist: $p" >&2; usage; }
done

keep() {
	[[ "$ALL" -eq 1 ]] && cat || awk '
		/^diff --git / { keep = ($NF ~ /\.py$/) }
		keep { print }
	'
}

# revision is optional: empty means the working tree.
diff_scope() {
	if [[ ${#PATHS[@]} -gt 0 ]]; then
		git diff ${1:+"$1"} -- "${PATHS[@]}"
	else
		git diff ${1:+"$1"}
	fi
}

if [[ -n "$RANGE" ]]; then
	diff_scope "$RANGE" | keep
	exit 0
fi

diff_scope "" | keep
if [[ ${#PATHS[@]} -gt 0 ]]; then
	UNTRACKED=$(git ls-files --others --exclude-standard -- "${PATHS[@]}")
else
	UNTRACKED=$(git ls-files --others --exclude-standard)
fi
while IFS= read -r f; do
	[[ -n "$f" ]] || continue
	[[ "$ALL" -eq 1 || "$f" == *.py ]] || continue
	git diff --no-index -- /dev/null "$f" || true
done <<< "$UNTRACKED"
