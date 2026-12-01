---
name: tinysoa-pr
description: tinySOA patch/PR review and fix orchestrator — collect changes and impact via the shared review phases, run deterministic pre-checks (style/tests/examples), delegate red-blue review with acceptance criteria, generate minimal fixes, run make ci, and emit a structured HANDOFF. Use when asked to "review this patch / prepare my commit / 检查补丁准备提交" for tinySOA; NOT for reviewing uncommitted work-in-progress (use /tinysoa-review) or feature development (use /tinysoa-dev).
---

# tinysoa-pr: Patch Review & Fix Orchestrator (thin shell)

You orchestrate patch finalization. The heavy lifting is delegated; you own deterministic
pre-checks, CI, commit message quality, and the HANDOFF. Constraints: TS1–TS20 in
[tinysoa-constraints.md](../../references/tinysoa-constraints.md). Loop budgets, stop rules
and closing fields: [workflow-contract.md](../../references/workflow-contract.md) — cite,
do not duplicate.

## Anti-gaming

Do not weaken/delete assertions, add skips, or touch `.claude/scripts/*`,
`tinysoa-constraints.md`, `pyproject.toml` lint/test config, or `evolution/config.yaml`
to make a gate pass (contract §6). A patch whose tests were relaxed to pass is
`REQUEST_CHANGES`, not `APPROVE`.

## Parameter Parsing

`/tinysoa-pr <commit range | patch file>` — `..` → range; `.patch`/`.diff` → file;
empty → `git diff HEAD`.

## Phase 1-2: Collect + Impact

Read [review-phases.md](../../references/review-phases.md) and execute Phase A (collect)
and Phase B (impact). Do not restate them here. Derive 3–7 acceptance_criteria from the
commit message / task; mark them `assumption` if inferred.

## Phase 3: Deterministic Pre-checks (before semantic review)

Cheap and objective first; stop early if a patch cannot pass them:

- Style: `bash .claude/scripts/style_gate.sh <range-or-patch>`.
- Tests: `bash .claude/scripts/test_gate.sh --unit`; integration when behavior changed.
- Examples: when `examples/` changed, run the matching `make -C examples smoke-*` or
  `bash .claude/scripts/test_gate.sh --examples`.
- Docs/skills: when README/CLAUDE/skill paths changed, `bash .claude/scripts/check_docs.sh`.

## Phase 4: Delegate Review

Spawn the `tinysoa-reviewer` agent with `scope: {RANGE/patch}`, `REQ`, and `AC` (the
acceptance criteria from Phase 1-2). It returns REVIEW_HANDBACK (schema:
[handoff.md](../../references/handoff.md) §B) — decision, score, counts, acceptance
coverage, top 3, `report_path`, `review_sha`, `stopping_reason`. Record those; read
`report_path` only when you need full findings. Do not duplicate its work and do not paste
the diff into the agent prompt.

## Phase 5: Fix Generation (per finding; loop per contract §3)

CRITICAL → must fix now · WARNING (3+) → should fix · WARNING (1-2) → suggest · INFO →
document. Apply minimal fixes per TS ids; verify cycle per fix (max 3, same finding twice
→ stop):

```bash
bash .claude/scripts/style_gate.sh --paths <touched paths>
bash .claude/scripts/test_gate.sh --unit
```

After fixes, re-run the affected tests before claiming resolution.

## Phase 6: Full CI

```bash
make ci            # pytest + ruff + black + mypy (blocking)
```

Failures map to TS ids; fix and re-run. Record pre-existing failures as such instead of
absorbing them into this patch.

## Phase 7: Commit Message Review

- Conventional prefix (`feat:`, `fix:`, `docs:`, `refactor:`, `test:`, `chore:`)
- Imperative subject ≤72 chars; body explains what + why
- One logical change per commit; no fixup commits left in the series
- No secrets / host-specific absolute paths

## Phase 8: Report + HANDOFF

Report per workflow-contract §8:

```
## Patch Review Report
Patch · Author · Risk[HIGH/MED/LOW]
Impact · gates(name/rounds/result) · Review (score/gate/findings)
Fixes applied (#|severity|verified) · CI result · Commit message verdict
stopping_reason · evidence · Recommendation: APPROVE/REQUEST_CHANGES/BLOCK
```

Then emit HANDOFF per [handoff.md](../../references/handoff.md) §A (all fields, including
`acceptance_criteria` and `evidence`; round counter included; >2 → stop and ask the user).

## Special Cases

Large series (10+ commits): group by subpackage, delegate review per group, synthesize.
Docs-only: skip review gates; check links with `check_docs.sh` and command accuracy.
Protocol-stack patches (`eventbus/someip*.py`, `tcp.py`): verify the stack stays behind the
`EventBus` ABC, then apply TS17.

## Closing Step (deviation-driven)

Rule gap / false positive / exhausted budget → append ONE JSONL line to
`.claude/evolution/deviations.jsonl` (fields: date, skill "tinysoa-pr", phase,
constraint_id, kind R1-R7, evidence, suggestion). Normal runs write nothing.
