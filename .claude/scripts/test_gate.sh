#!/usr/bin/env bash
# test_gate.sh — deterministic pytest gate for tinySOA.
# Default: tests/unit (fast, no network). Integration/all are explicit.
# Usage:
#   bash .claude/scripts/test_gate.sh                     # unit gate (default)
#   bash .claude/scripts/test_gate.sh --integration       # integration, -m "not slow"
#   bash .claude/scripts/test_gate.sh --examples          # example smoke/loopback
#   bash .claude/scripts/test_gate.sh --all               # all, -m "not slow"
#   bash .claude/scripts/test_gate.sh --paths src/tinysoa/eventbus
#   bash .claude/scripts/test_gate.sh --marker slow -- tests/unit/test_policies.py
# Exit: 0 = PASS, 1 = test failure/timeout, 2 = usage.
set -uo pipefail
cd "$(git rev-parse --show-toplevel)"

MODE=unit
MARKER=""
PATHS=()
EXTRA=()

usage() { sed -n '3,12p' "$0" >&2; exit 2; }

while [[ $# -gt 0 ]]; do
	case "$1" in
	--unit) MODE=unit; shift ;;
	--integration) MODE=integration; shift ;;
	--examples) MODE=examples; shift ;;
	--all) MODE=all; shift ;;
	--marker)
		[[ $# -ge 2 ]] || usage
		MARKER="$2"; shift 2 ;;
	--paths)
		[[ $# -ge 2 ]] || usage
		PATHS+=("$2"); shift 2 ;;
	--) shift; EXTRA=("$@"); break ;;
	-h|--help) usage ;;
	*) echo "ERROR: unknown argument: $1" >&2; usage ;;
	esac
done

PYTHON_BIN="${PYTHON:-}"
if [[ -z "$PYTHON_BIN" ]]; then
	if [[ -x .venv/bin/python ]]; then PYTHON_BIN=.venv/bin/python; else PYTHON_BIN=python3; fi
fi

TARGETS=()
case "$MODE" in
unit) TARGETS+=(tests/unit) ;;
integration) TARGETS+=(tests/integration) ;;
examples) TARGETS+=(tests/examples) ;;
all) TARGETS+=(tests) ;;
esac

if [[ ${#PATHS[@]} -gt 0 ]]; then
	TARGETS=()
	for p in "${PATHS[@]}"; do
		[[ -e "$p" ]] || { echo "ERROR: --paths target does not exist: $p" >&2; usage; }
		case "$p" in
		tests/*) TARGETS+=("$p") ;;
		examples/*) TARGETS+=(tests/examples) ;;
		src/tinysoa/core/*|src/tinysoa/api/*|src/tinysoa/eventbus/*|src/tinysoa/runtime/*|src/tinysoa/spi/*|src/tinysoa/policies/*|src/tinysoa/obs/*|src/tinysoa/config/*)
			TARGETS+=(tests/unit tests/integration) ;;
		src/*) TARGETS+=(tests/unit) ;;
		*) ;;
		esac
	done
fi

# de-duplicate while preserving order
mapfile -t TARGETS < <(printf '%s\n' "${TARGETS[@]}" | awk '!seen[$0]++')
[[ ${#TARGETS[@]} -gt 0 ]] || { echo "ERROR: no test targets resolved" >&2; usage; }

if [[ -z "$MARKER" && "$MODE" != "unit" ]]; then
	MARKER="not slow"
fi

CMD=("$PYTHON_BIN" -m pytest "${TARGETS[@]}" -q -p no:cacheprovider)
[[ -n "$MARKER" ]] && CMD+=(-m "$MARKER")
[[ ${#EXTRA[@]} -gt 0 ]] && CMD+=("${EXTRA[@]}")

export PYTHONPATH="$PWD/src:$PWD/third_party/pysomeip/src${PYTHONPATH:+:$PYTHONPATH}"
echo "==> ${CMD[*]}"
timeout "${TEST_GATE_TIMEOUT:-600}" "${CMD[@]}"
RC=$?

if [[ "$RC" -eq 124 ]]; then
	echo "TEST GATE: FAIL (timeout ${TEST_GATE_TIMEOUT:-600}s)" >&2
	exit 1
fi
if [[ "$RC" -ne 0 ]]; then
	echo "TEST GATE: FAIL (pytest exit $RC)" >&2
	exit 1
fi
echo "TEST GATE: PASS"
exit 0
