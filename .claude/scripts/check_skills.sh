#!/usr/bin/env bash
# check_skills.sh — governance lint for the skill/agent system (single-source guard).
# Exit 0 = all assertions pass; 1 = at least one governance violation.
set -uo pipefail
cd "$(git rev-parse --show-toplevel)"

FAIL=0
ok()  { echo "PASS: $1"; }
bad() { echo "FAIL: $1"; FAIL=1; }

SKILLS=(.claude/skills/*/SKILL.md)
AGENTS=(.claude/agents/*.md)
ENGINEERING_SKILLS=(.claude/skills/tinysoa-dev/SKILL.md .claude/skills/tinysoa-review/SKILL.md
	.claude/skills/tinysoa-style/SKILL.md .claude/skills/tinysoa-test/SKILL.md
	.claude/skills/tinysoa-debug/SKILL.md .claude/skills/tinysoa-pr/SKILL.md)
LOOP_SKILLS=(tinysoa-dev tinysoa-review tinysoa-style tinysoa-test tinysoa-debug tinysoa-pr)

# 1. No hardcoded absolute home paths in skills or agents
if grep -rn "/home/page" "${SKILLS[@]}" "${AGENTS[@]}" 2>/dev/null; then
	bad "absolute /home/page path in skills/agents"
else ok "no absolute paths"; fi

# 2. No rule prose in engineering skill/agent bodies (cite TS ids instead)
if grep -rniE "4-space indent|from __future__ import annotations|CancelledError|big-endian|ServiceStatus transition" \
	"${ENGINEERING_SKILLS[@]}" "${AGENTS[@]}" 2>/dev/null; then
	bad "rule prose found in engineering skills/agents — cite TS ids (single source)"
else ok "no rule prose, TS ids only"; fi

# 3. Every skill references the constraints single source
MISSING=0
for s in "${SKILLS[@]}"; do
	grep -q "tinysoa-constraints" "$s" || { bad "$s does not reference constraints single source"; MISSING=1; }
done
[[ "$MISSING" -eq 0 ]] && ok "constraints reference checked (all skills)"

# 4. Frontmatter description non-empty + English trigger phrase
MISSING=0
for s in "${SKILLS[@]}"; do
	desc=$(sed -n 's/^description: *//p' "$s" | head -1)
	[[ ${#desc} -ge 20 ]] || { bad "$s description too short/missing"; MISSING=1; }
	echo "$desc" | grep -qi "use when" || { bad "$s description lacks 'Use when' trigger"; MISSING=1; }
done
[[ "$MISSING" -eq 0 ]] && ok "descriptions non-empty with EN triggers"

# 5. Referenced .claude/ files exist (skills + agents + CLAUDE.md)
MISSING=0
for s in "${SKILLS[@]}" "${AGENTS[@]}" CLAUDE.md; do
	for ref in $(grep -oE '\.claude/(references|scripts|skills|agents|evolution)/[A-Za-z0-9_./-]+' "$s" 2>/dev/null | sort -u); do
		[[ -e "$ref" ]] || { bad "$s references missing file: $ref"; MISSING=1; }
	done
done
[[ "$MISSING" -eq 0 ]] && ok "referenced files exist"

# 6. No EVOLUTION_REPORT legacy templates
if grep -rn "EVOLUTION_REPORT" "${SKILLS[@]}" 2>/dev/null; then
	bad "legacy EVOLUTION_REPORT template found (replaced by deviation JSONL)"
else ok "no legacy EVOLUTION_REPORT"; fi

# 7. Evolution trio exists and deviations parse as JSONL with required fields
EVO_OK=1
for f in .claude/evolution/config.yaml .claude/evolution/deviations.jsonl .claude/evolution/tracker.md; do
	[[ -e "$f" ]] || { bad "missing $f"; EVO_OK=0; }
done
if python3 - <<'PY'
import json, sys
bad = 0
for i, line in enumerate(open('.claude/evolution/deviations.jsonl'), 1):
    line = line.strip()
    if not line:
        continue
    try:
        rec = json.loads(line)
    except json.JSONDecodeError as exc:
        print(f"line {i}: {exc}")
        bad = 1
        continue
    for key in ("date", "skill", "phase", "kind"):
        if key not in rec:
            print(f"line {i}: missing {key}")
            bad = 1
sys.exit(bad)
PY
then :; else bad "deviations.jsonl is not valid JSONL with date/skill/phase/kind"; EVO_OK=0; fi
[[ "$EVO_OK" -eq 1 ]] && ok "evolution files present; deviations JSONL valid"

# 8. CLAUDE.md skill map covers every skill directory
MISSING=0
for d in .claude/skills/*/; do
	name=$(basename "$d")
	grep -q "/$name" CLAUDE.md || { bad "CLAUDE.md skill map missing /$name"; MISSING=1; }
done
[[ "$MISSING" -eq 0 ]] && ok "CLAUDE.md skill map complete"

# 9. Agents: frontmatter name matches filename; every agent named by a skill exists
MISSING=0
for a in "${AGENTS[@]}"; do
	base=$(basename "$a" .md)
	sed -n 's/^name: *//p' "$a" | head -1 | grep -qx "$base" \
		|| { bad "$a frontmatter name != $base"; MISSING=1; }
done
for name in $(grep -rhoE 'tinysoa-(red|blue|reviewer)' "${SKILLS[@]}" | sort -u); do
	[[ -f ".claude/agents/$name.md" ]] || { bad "skill references missing agent: $name"; MISSING=1; }
done
[[ "$MISSING" -eq 0 ]] && ok "agent definitions consistent"

# 10. Engineering skills cite the workflow contract (single source for loops/stopping)
MISSING=0
for name in "${LOOP_SKILLS[@]}"; do
	grep -q 'workflow-contract' ".claude/skills/$name/SKILL.md" \
		|| { bad "skill $name does not cite workflow-contract"; MISSING=1; }
done
[[ "$MISSING" -eq 0 ]] && ok "workflow-contract cited by all loop skills"

# 11. Gate evaluator self-test exists and is executable
[[ -x .claude/scripts/gate_selftest.sh ]] \
	&& ok "gate_selftest.sh present and executable" \
	|| bad "gate_selftest.sh missing or not executable"

# 12. No stale repository-prefix paths (repo root IS tinySOA)
if grep -rn "tinySOA/" "${SKILLS[@]}" "${AGENTS[@]}" 2>/dev/null; then
	bad "stale 'tinySOA/' path prefix — paths are relative to the repo root"
else ok "no stale tinySOA/ path prefix"; fi

# 13. Every skill has a non-empty body beyond frontmatter
MISSING=0
for s in "${SKILLS[@]}"; do
	body=$(awk 'BEGIN{n=0} /^---$/{n++; next} n>=2{print}' "$s")
	[[ ${#body} -gt 200 ]] || { bad "$s body too short"; MISSING=1; }
done
[[ "$MISSING" -eq 0 ]] && ok "skill bodies present"

[[ -f CLAUDE.md ]] && ok "CLAUDE.md exists" || bad "CLAUDE.md missing"
[[ -f .claude/references/repo-map.md ]] && ok "repo-map exists" || bad "repo-map missing"

exit "$FAIL"
