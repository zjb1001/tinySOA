#!/usr/bin/env bash
# tmux 双窗格可视化：声明式 @Service + SOME/IP eventgroup。
#
# 左 (55%)：Publisher — @Service 声明 eventgroup，周期性 notify
# 右 (45%)：Subscriber — 同一份声明，start(bind=...) 后 on_status 收事件
#
# 用法：
#   ./tmux.sh                     # attach 进 tmux
#   Ctrl+b d                      # 分离
#   tmux kill-session -t tinysoa-declarative-eventgroup
#
set -euo pipefail

SELF_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
TINYSOA_DIR="$(cd "$SELF_DIR/../.." && pwd)"
export PYTHONPATH="$TINYSOA_DIR:$TINYSOA_DIR/src:$TINYSOA_DIR/third_party/pysomeip/src"
PY="python3"
[ -x "$TINYSOA_DIR/.venv/bin/python" ] && PY="$TINYSOA_DIR/.venv/bin/python"

SESSION="${SESSION:-tinysoa-declarative-eventgroup}"

command -v tmux >/dev/null || { echo "需要先安装 tmux (apt install tmux)"; exit 1; }

fuser -k 30995/udp 2>/dev/null || true
sleep 0.6

tmux kill-session -t "$SESSION" 2>/dev/null || true
sleep 0.3

PUB_CMD="cd $TINYSOA_DIR && PYTHONPATH=$PYTHONPATH $PY -m examples.someip_declarative_eventgroup.publisher --count 30 --interval 1.0 --log-level INFO"

LEFT=$(tmux new-session -d -s "$SESSION" -x 180 -y 36 -P -F '#{pane_id}' "$PUB_CMD")
tmux set-option -t "$SESSION:0" remain-on-exit on

RIGHT=$(tmux split-window -h -p 45 -t "$LEFT" -P -F '#{pane_id}' \
  "cd $TINYSOA_DIR && export PYTHONPATH=$PYTHONPATH; clear; \
   cat <<'INNER'

  =========================================
    Declarative @Service + SOME/IP eventgroup
  =========================================

    status = eventgroup(id=0x0001)
    @rpc   get_status (0x0001)

    start(bind=SomeIPBind(...)) 自动完成：
      - publisher: SD Offer + notify_once
      - subscriber: SD subscribe + on_status

    service_id = 0x5656
    instance   = 0x0001

  -----------------------------------------
    左: Publisher — 声明即绑定，周期性 notify
    右: Subscriber — 同一份声明收事件
  -----------------------------------------

    Waiting for Publisher to announce ...

INNER
   sleep 5; \
   exec $PY -m examples.someip_declarative_eventgroup.subscriber --want 3 --timeout 40 --log-level INFO")

tmux select-pane -t "$LEFT"  -T "Publisher"
tmux select-pane -t "$RIGHT" -T "Subscriber"

cat <<EOF
tmux 会话 '$SESSION' 已创建：

  左 (55%) = Publisher — @Service eventgroup + notify_once
  右 (45%) = Subscriber — 同一份声明 + on_status

  分离: Ctrl+b d    关闭: tmux kill-session -t $SESSION
EOF

if [ "${TMUX_DEMO_NOATTACH:-0}" = "1" ]; then
  echo "(TMUX_DEMO_NOATTACH=1，跳过 attach)"
else
  sleep 0.5
  exec tmux attach -t "$SESSION"
fi
