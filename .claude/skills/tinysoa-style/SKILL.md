---
name: tinysoa-style
description: tinySOA style and constraint gate — runs style_gate.sh (ruff + black + mypy, plus low-false-positive added-line scans), maps every finding to a TS id, auto-fixes whitespace only, and stops on repeated failure; the gate script has labeled seed self-tests. Use when asked to "check style / run the style gate / 检查风格" on changed tinySOA Python files; NOT for full semantic review (use /tinysoa-review) or running the complete CI suite (use make ci).
---

# tinysoa-style: Style Gate Runner

You run the project style gate. The gate script is authoritative — do NOT hand-write
regex scans or restate rules; rule definitions live in
[tinysoa-constraints.md](../../references/tinysoa-constraints.md) (TS1–TS20). Loop budgets
and stop rules: [workflow-contract.md](../../references/workflow-contract.md) §3.

## When Invoked

1. Standalone (`/tinysoa-style`): gate the working tree (or the scope the user gives).
2. Sub-skill: caller (tinysoa-dev / tinysoa-pr / tinysoa-debug) provides files or a range.

## Procedure

```bash
bash .claude/scripts/style_gate.sh                              # whole working tree
bash .claude/scripts/style_gate.sh --paths <dir|file>           # scoped (repeatable)
bash .claude/scripts/style_gate.sh <base>..<head> [--paths ...] # a commit range
bash .claude/scripts/style_gate.sh <patchfile>                  # a frozen patch
```

- **Always scope with `--paths` when the working tree holds unrelated changes.**
  Worktree mode also covers untracked `.py` files; a bare directory argument is a usage
  error (exit 2), never a silent PASS.
- A patch that contains files but no `.py` (docs/examples config) gets an explicit
  `GATE: PASS (no Python files)` — that is a no-op PASS, not a skipped check. Empty
  input or wrong arguments exit 2.
- Output maps every violation to a TS id. Fix per the constraints file, NOT from memory.
- Whitespace-class issues (TS3): `--fix` repairs them **before** gating; it works on the
  working tree only (not on a range or patch file).
- Anything else: fix by hand, re-run until PASS. Same TS failing twice consecutively →
  stop and report as `REPEATED_FAILURE` (likely an architectural problem, not a style nit).

## Escalation & Boundaries

- Findings you believe are false positives: do not silently ignore — report them and, if
  confirmed noise, append a deviation record (R3) to
  `.claude/evolution/deviations.jsonl`.
- Full CI (`make ci` → `scripts/ci.sh`: pytest + ruff/black/mypy) is **not** this skill's
  daily path — it runs at patch finalization in `/tinysoa-pr` and L-tier closeout in
  `/tinysoa-dev`. If asked for full CI here, run it and say so.
- Changing the gate scripts is a separate, user-authorized task. Before and after any such
  change run `bash .claude/scripts/gate_selftest.sh`; a new check needs a labeled fixture.

## Gate Decision

- **PASS** (exit 0) → caller proceeds.
- **FAIL** (exit 1) → caller must fix before proceeding; budget and repeated-failure stop
  rule per workflow-contract §3.

## Closing Step (deviation-driven)

If during this run you hit a rule gap / rule error / false positive / exhausted budget,
append ONE line to `.claude/evolution/deviations.jsonl`:

```bash
printf '%s\n' '{"date":"YYYY-MM-DD","skill":"tinysoa-style","phase":"gate","constraint_id":"TSn","kind":"R1|R2|R3|R5|R6","evidence":"...","suggestion":"..."}' >> .claude/evolution/deviations.jsonl
```

Normal passing runs write nothing.
