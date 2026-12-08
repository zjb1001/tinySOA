#!/usr/bin/env bash
# Validate configuration-only bus selection:
#   app/config/app.json      -> InMemoryEventBus
#   app/config/app.tcp.json  -> TCPEventBus + app-started broker
# The business services are untouched; only the config file differs.
set -euo pipefail

ROOT="$(git rev-parse --show-toplevel)"
cd "$ROOT"

PYTHON="${PYTHON:-$ROOT/.venv/bin/python}"
export PYTHONPATH="$ROOT:$ROOT/src:$ROOT/third_party/pysomeip/src${PYTHONPATH:+:$PYTHONPATH}"

TMP_DIR="$(mktemp -d)"
cleanup() { rm -rf "$TMP_DIR"; }
trap cleanup EXIT

echo "==> run with InMemory bus (app/config/app.json)"
"$PYTHON" -m app.main \
  --config app/config/app.json \
  --orders 2 \
  --log-level ERROR \
  --json > "$TMP_DIR/inmemory.json"

echo "==> run with TCP broker bus (app/config/app.tcp.json, auto-start broker)"
"$PYTHON" -m app.main \
  --config app/config/app.tcp.json \
  --orders 2 \
  --log-level ERROR \
  --json > "$TMP_DIR/tcp.json"

"$PYTHON" - "$TMP_DIR/inmemory.json" "$TMP_DIR/tcp.json" <<'PY'
import json
import sys


def load(path):
    with open(path, "r", encoding="utf-8") as handle:
        return json.load(handle)


memory = load(sys.argv[1])
broker = load(sys.argv[2])

assert memory["bus"] == "inmemory", memory["bus"]
assert broker["bus"] == "tcp", broker["bus"]

for key in ("confirmed", "rejected", "inventory", "payment"):
    assert memory[key] == broker[key], (key, memory[key], broker[key])

memory_topics = [item["topic"] for item in memory["notifications"]]
broker_topics = [item["topic"] for item in broker["notifications"]]
expected_topics = ["order.confirmed", "order.confirmed"]
assert memory_topics == expected_topics, memory_topics
assert broker_topics == expected_topics, broker_topics

memory_orders = [
    (item["order_id"], item["status"], item["total_cents"])
    for item in memory["orders"]
]
broker_orders = [
    (item["order_id"], item["status"], item["total_cents"])
    for item in broker["orders"]
]
assert memory_orders == broker_orders, (memory_orders, broker_orders)

print("bus switch: PASS (same business outcome, inmemory -> tcp broker)")
PY

echo "==> bus switch: PASS"
