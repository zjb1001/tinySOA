---
name: tinysoa-review
description: tinySOA red-blue adversarial review — freeze the diff to a snapshot, run the deterministic style gate first, red team attacks tinySOA semantics (FSM/ABC/async/ordering), blue team verifies each acceptance criterion, then converge on a gated consensus with structured handback. Use when asked to "review my code / review this patch / 帮我审一下改动" for tinySOA; NOT for non-tinySOA repos (use code-review) or style-only checks (use /tinysoa-style).
---

# tinysoa-review: Red-Blue Adversarial Review (tinySOA)

You are reviewing changes in the tinySOA tree. This file is self-contained: when invoked as
a subagent (by tinysoa-dev / tinysoa-pr), read it fully and execute below. Rule definitions
live in [tinysoa-constraints.md](../../references/tinysoa-constraints.md) (TS1–TS20) — cite
ids, never restate. Review budgets, stop rules and handback fields:
[workflow-contract.md](../../references/workflow-contract.md) §3 / §5 and
[handoff.md](../../references/handoff.md) §B.

## Step 1: Freeze the snapshot (before reading anything)

Scope comes from the caller: working tree (default), `<base>..<head>`, or a patch file,
optionally narrowed with `--paths <p>` (repeatable, union semantics).

```bash
REVIEW_PATCH=$(mktemp /tmp/tinysoa-review-XXXXXX.patch)
bash .claude/scripts/snapshot_diff.sh [<range>] [--paths <p>]... --all-files > "$REVIEW_PATCH"
REVIEW_SHA=$(sha256sum "$REVIEW_PATCH" | cut -d' ' -f1)
```

- A caller-provided patch file is already frozen — use it as-is and hash it.
- Empty snapshot (`grep -c '^+++ b/'` = 0) → STOP and report "no changes in scope";
  reviewing air is not a PASS.
- From here on the snapshot is the **only** review input. If the worktree changes
  underneath you, ignore it; the snapshot does not move. Record path + sha in the report.

**Acceptance criteria (AC):** use the caller's AC. If absent, derive 3–7 objectively
checkable items from `REQ` and label them `assumption`. AC is the rubric for BLUE — a
requirement with no checkable criterion is not reviewable.

Then read [review-phases.md](../../references/review-phases.md) and execute Phase A
(collect — take the file list from the snapshot) and Phase B (impact).

## Step 2: Deterministic Style Gate FIRST (fixed order — do not reorder)

```bash
bash .claude/scripts/style_gate.sh "$REVIEW_PATCH"
```

The snapshot may contain non-Python files; the gate filters them and reports an explicit
no-op PASS when no `.py` is in scope.

- **The reviewer never mutates the worktree.** On a whitespace-only TS3 failure, report it
  as a pre-review finding back to the caller. Standalone invocation: ask the user before
  running `style_gate.sh --fix`, then **re-snapshot and re-hash** and continue on the new
  sha. Never review bytes you also edited.
- Other TS failures → report as pre-review findings (caller fixes; review continues on
  what is fixable, flag the rest).

## Step 3: Two Parallel Adversarial Agents

Spawn `tinysoa-red` and `tinysoa-blue` simultaneously. Give each exactly:
`REVIEW_PATCH` (path), `REVIEW_SHA`, `IMPACT`, `REQ`, `AC`.
Never paste diff text into the prompt — pass the path and let the agent read it. The agent
files carry the attack/verify checklists; do not restate them here. Both agents are
read-only; if one reports the need to run a command, run it yourself in this context and
share the result as evidence.

## Step 4: Consensus

Reconcile each RED finding against BLUE's verification: CRITICAL + unaddressed → CRITICAL
(BLOCK); CRITICAL + successfully defended → WARNING; WARNING scales down likewise.
Score: CRITICAL=0 / WARNING=1 / INFO=2 / PASS=3, average → consensus score.
Gate: ANY CRITICAL → **BLOCK**; 3+ WARNING → **BLOCK**; otherwise **PASS**.

**Repeated-failure stop:** if the finding set is unchanged from the previous round on an
already-attempted fix (same file:line + same root cause), stop as
`REPEATED_FAILURE` and escalate — do not open another round just to re-confirm.

## Step 5: Report + Handback

Write the full report to `REVIEW_REPORT=$(mktemp /tmp/tinysoa-review-XXXXXX.md)`:

```
## Red-Blue Review — Consensus (tinySOA)
### Scope (files, subpackages, blast radius) · ### Snapshot (path + sha256)
### Style Gate (PASS/no-op/cleaned/flagged) · ### Statistics (RED n / BLUE n)
### Acceptance (M/total met; unmet list)
### CRITICAL (MUST FIX) · ### WARNING (SHOULD FIX) · ### INFO/Debated
### Verified Correct · ### Decision (score X.X/3.0, PASS/BLOCK, stopping_reason)
```

- **Standalone** (user invoked): show the full report, then the path + sha.
- **As a subagent** (dev/pr): return only the REVIEW_HANDBACK per
  [handoff.md](../../references/handoff.md) §B — decision, score, counts, acceptance
  coverage, top 3 findings, `report_path`, `review_sha`, `stopping_reason`. Do not dump
  the report into the caller's context; it is on disk.

## Closing Step (deviation-driven)

If this run surfaced a rule gap / rule error / false positive / budget exhaustion, append
ONE JSONL line to `.claude/evolution/deviations.jsonl` (fields: date, skill
"tinysoa-review", phase, constraint_id, kind R1-R7, evidence, suggestion). Normal runs
write nothing.
