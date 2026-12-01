#!/usr/bin/env bash
# gate_selftest.sh — labeled seed cases for style_gate.sh (test the evaluator).
# A gate is only trustworthy if known-bad input fails and known-good input passes.
# Each case is (fixture patch, expected exit, required substring, forbidden substring).
# External tools are disabled so the test is deterministic across environments.
# Usage: bash .claude/scripts/gate_selftest.sh
# Exit: 0 = all cases behave, 1 = evaluator regression, 2 = setup error.
set -uo pipefail
cd "$(git rev-parse --show-toplevel)"

ROOT=$(git rev-parse --show-toplevel)
mkdir -p build
TMP=$(mktemp -d "$ROOT/build/gate-selftest.XXXXXX")
case "$TMP" in
"$ROOT"/build/gate-selftest.*) ;;
*)
	echo "ERROR: refusing to use unexpected temp dir: $TMP" >&2
	exit 2
	;;
esac
cleanup() { rm -rf -- "$TMP"; }
trap cleanup EXIT

REL=${TMP#"$ROOT"/}
FAIL=0

mkdir -p "$TMP/src/tinysoa" "$TMP/tests" "$TMP/examples"

# --- fixtures ---------------------------------------------------------------
cat > "$TMP/src/tinysoa/clean.py" <<'PY'
from __future__ import annotations


def clean_fn() -> int:
    return 0
PY

cat > "$TMP/src/tinysoa/nofuture.py" <<'PY'
def no_future_fn() -> int:
    return 1
PY

cat > "$TMP/src/tinysoa/bare_except.py" <<'PY'
from __future__ import annotations


def risky() -> None:
    try:
        raise RuntimeError("x")
    except:
        pass
PY

cat > "$TMP/tests/unittest_case.py" <<'PY'
from unittest import TestCase


class LegacyTest(TestCase):
    def test_x(self) -> None:
        self.assertTrue(True)
PY

cat > "$TMP/src/tinysoa/sleep.py" <<'PY'
from __future__ import annotations

import time


async def slow() -> None:
    time.sleep(1)
PY

cat > "$TMP/src/tinysoa/bus_missing.py" <<'PY'
from __future__ import annotations

from tinysoa.eventbus.bus import EventBus


class FakeBus(EventBus):
    async def publish(self, message: object) -> None:
        return None
PY

cat > "$TMP/src/tinysoa/bus_ok.py" <<'PY'
from __future__ import annotations

from tinysoa.eventbus.bus import EventBus


class OkBus(EventBus):
    async def publish(self, message: object) -> None:
        return None

    def subscribe(self, topic: str, handler: object) -> object:
        return object()

    def unsubscribe(self, subscription: object) -> None:
        return None

    def get_subscribers_count(self, topic: str) -> int:
        return 0
PY

cat > "$TMP/doc.md" <<'MD'
# Notes

Documentation only.
MD

mkpatch() { # $1 = output patch, remaining = fixture paths
	local out=$1
	shift
	: > "$out"
	for f in "$@"; do
		git diff --no-index -- /dev/null "$f" >> "$out" || true
	done
	# Rewrite build/<tmp>/<logical> -> <logical> so repo-scoped checks apply.
	sed -i "s|$REL/||g" "$out"
}

mkpatch "$TMP/clean.patch" "$REL/src/tinysoa/clean.py"
mkpatch "$TMP/nofuture.patch" "$REL/src/tinysoa/nofuture.py"
mkpatch "$TMP/bare_except.patch" "$REL/src/tinysoa/bare_except.py"
mkpatch "$TMP/unittest.patch" "$REL/tests/unittest_case.py"
mkpatch "$TMP/sleep.patch" "$REL/src/tinysoa/sleep.py"
mkpatch "$TMP/bus_missing.patch" "$REL/src/tinysoa/bus_missing.py"
mkpatch "$TMP/bus_ok.patch" "$REL/src/tinysoa/bus_ok.py"
mkpatch "$TMP/doc.patch" "$REL/doc.md"
mkpatch "$TMP/mixed.patch" "$REL/src/tinysoa/bare_except.py" "$REL/doc.md"
: > "$TMP/empty.patch"
printf '%s\n' 'not a diff at all' > "$TMP/junk.patch"

# --- harness ----------------------------------------------------------------
run_case() { # name, expected exit, required text, forbidden text, command...
	local name=$1 want_rc=$2 want=$3 forbid=$4
	shift 4
	local out rc ok=1
	out=$("$@" 2>&1) && rc=0 || rc=$?
	[[ "$rc" -eq "$want_rc" ]] || ok=0
	[[ -z "$want" ]] || grep -qF -- "$want" <<<"$out" || ok=0
	[[ -z "$forbid" ]] || ! grep -qF -- "$forbid" <<<"$out" || ok=0
	if [[ "$ok" -eq 1 ]]; then
		echo "PASS: $name"
	else
		echo "FAIL: $name (rc=$rc, want rc=$want_rc, want='$want', forbid='$forbid')"
		sed 's/^/    | /' <<<"$out" | head -20
		FAIL=1
	fi
}

export STYLE_GATE_SKIP_TOOLS=1
GATE="bash .claude/scripts/style_gate.sh"

run_case "clean new module passes" 0 "GATE: PASS" "" \
	$GATE "$TMP/clean.patch"
run_case "new src module without future import fails TS4" 1 "TS4 FAIL" "" \
	$GATE "$TMP/nofuture.patch"
run_case "bare except fails TS5" 1 "TS5 FAIL" "" \
	$GATE "$TMP/bare_except.patch"
run_case "unittest.TestCase fails TS6" 1 "TS6 FAIL" "" \
	$GATE "$TMP/unittest.patch"
run_case "time.sleep fails TS7" 1 "TS7 FAIL" "" \
	$GATE "$TMP/sleep.patch"
run_case "EventBus impl missing methods fails TS8" 1 "TS8 FAIL" "" \
	$GATE "$TMP/bus_missing.patch"
run_case "complete EventBus impl passes" 0 "GATE: PASS" "TS8 FAIL" \
	$GATE "$TMP/bus_ok.patch"
run_case "docs-only patch is a no-op PASS" 0 "GATE: PASS (no Python files)" "" \
	$GATE "$TMP/doc.patch"
run_case "mixed patch fails on the Python defect, not the doc" 1 "TS5 FAIL" "" \
	$GATE "$TMP/mixed.patch"
run_case "empty patchfile is a usage error, never a PASS" 2 \
	"patchfile missing or empty" "GATE: PASS" \
	$GATE "$TMP/empty.patch"
run_case "non-diff patchfile is empty input, never a PASS" 2 \
	"collected 0 files" "GATE: PASS" \
	$GATE "$TMP/junk.patch"
run_case "directory argument is a usage error, never a PASS" 2 \
	"patchfile missing or empty" "GATE: PASS" \
	$GATE "$TMP"

echo "---"
if [[ "$FAIL" -ne 0 ]]; then
	echo "GATE SELFTEST: FAIL — style_gate.sh no longer behaves as specified"
	exit 1
fi
echo "GATE SELFTEST: PASS"
