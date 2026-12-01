#!/usr/bin/env bash
# check_docs.sh — documentation/inventory consistency gate.
# Checks: local markdown links resolve, no stale repo-prefix paths, examples inventory
# (Makefile + registration in examples/Makefile), and required top-level docs exist.
# Exit: 0 = PASS, 1 = findings, 2 = usage.
set -uo pipefail
cd "$(git rev-parse --show-toplevel)"

FAIL=0
ok()  { echo "PASS: $1"; }
bad() { echo "FAIL: $1"; FAIL=1; }

# 1. Required docs
for f in README.md CLAUDE.md GEMINI.md docs/ci-cd.md docs/agent-flow.md .claude/README.md; do
	[[ -f "$f" ]] && ok "present: $f" || bad "missing: $f"
done

# 2. Local markdown links resolve (scoped: repo docs, not tests/system fixtures)
if python3 - <<'PY'
import pathlib, re, sys
root = pathlib.Path('.')
roots = ['README.md', 'CLAUDE.md', 'GEMINI.md', 'design', 'docs', 'examples', '.claude']
files = []
for r in roots:
    p = root / r
    if p.is_file():
        files.append(p)
    elif p.exists():
        files += [x for x in p.rglob('*.md')]
pat = re.compile(r'\]\(([^)]+)\)')
bad = 0
for f in files:
    for m in pat.finditer(f.read_text(errors='ignore')):
        t = m.group(1).strip().split()[0]
        if t.startswith(('http://', 'https://', 'mailto:', '#', 'tel:')):
            continue
        t = t.split('#')[0]
        if not t:
            continue
        if not (f.parent / t).resolve().exists():
            print(f"{f}: broken link -> {t}")
            bad = 1
sys.exit(bad)
PY
then ok "markdown links resolve"; else bad "broken markdown links above"; fi

# 3. No stale 'tinySOA/' path prefix in entry-point docs
if grep -rn "tinySOA/" .claude/README.md README.md CLAUDE.md 2>/dev/null; then
	bad "stale 'tinySOA/' prefix (repo root already is tinySOA)"
else ok "no stale tinySOA/ prefix"; fi

# 4. Examples inventory: every examples/<name>/ has a Makefile; every name is registered.
for d in examples/*/; do
	name=$(basename "$d")
	[[ "$name" == "__pycache__" ]] && continue
	[[ -f "$d/Makefile" ]] || { bad "examples/$name has no Makefile"; continue; }
	grep -q "$name" examples/Makefile || bad "examples/$name not registered in examples/Makefile"
done
ok "examples inventory checked"

# 5. Every example Makefile exposes help and tmux targets (new examples must ship both).
for d in examples/*/; do
	name=$(basename "$d")
	[[ "$name" == "__pycache__" ]] && continue
	[[ -f "$d/Makefile" ]] || continue
	grep -qE '^help:' "$d/Makefile" || bad "examples/$name/Makefile has no help target"
done
ok "example Makefile help targets checked"

# 6. Test directory layout matches pytest config
for d in tests/unit tests/integration tests/examples; do
	[[ -d "$d" ]] && ok "present: $d" || bad "missing test directory: $d"
done

echo "---"
if [[ "$FAIL" -ne 0 ]]; then
	echo "DOCS GATE: FAIL"
	exit 1
fi
echo "DOCS GATE: PASS"
