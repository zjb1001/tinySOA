#!/usr/bin/env bash
# tmux 双窗格可视化：SOME/IP Signal → Message method call。
#
# 左 (55%)：Server — 接收 message，解码 signal，打印 ingest/query 日志
# 右 (45%)：Client — 3 个 signal 封装成 message 并查询
#
# 用法：
#   ./tmux.sh                     # attach 进 tmux
#   Ctrl+b d                      # 分离
#   tmux kill-session -t tinysoa-signal
#
set -euo pipefail

SELF_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
TINYSOA_DIR="$(cd "$SELF_DIR/../.." && pwd)"
export PYTHONPATH="$TINYSOA_DIR:$TINYSOA_DIR/src:$TINYSOA_DIR/third_party/pysomeip/src"
PY="python3"
[ -x "$TINYSOA_DIR/.venv/bin/python" ] && PY="$TINYSOA_DIR/.venv/bin/python"

SESSION="${SESSION:-tinysoa-signal}"

command -v tmux >/dev/null || { echo "需要先安装 tmux (apt install tmux)"; exit 1; }

fuser -k 30990/udp 2>/dev/null || true
sleep 0.6

tmux kill-session -t "$SESSION" 2>/dev/null || true
sleep 0.3

SRV_CMD="cd $TINYSOA_DIR && PYTHONPATH=$PYTHONPATH $PY -m examples.someip_method_signal_message.server --log-level INFO"

LEFT=$(tmux new-session -d -s "$SESSION" -x 180 -y 36 -P -F '#{pane_id}' "$SRV_CMD")
tmux set-option -t "$SESSION:0" remain-on-exit on

RIGHT=$(tmux split-window -h -p 45 -t "$LEFT" -P -F '#{pane_id}' \
  "export CLI_WD='$TINYSOA_DIR' \
          CLI_PP='$PYTHONPATH' \
          CLI_PY='$PY' \
          CLI_MODULE='examples.someip_method_signal_message.client'; bash -c '
clear
cat <<\"INNER\"

  =========================================
    SOME/IP Signal → Message method call
  =========================================

    signal:  name / value / unit / quality / ts
    message: message_id / schema_version / source / signal

    Methods:
      ingest_signal   (0x0001)
      get_last_signal (0x0002)

    service_id = 0x5555
    instance   = 0x0001

  -----------------------------------------
    左: Server — SD Offer + ingest / query
    右: Client — signal → message → RPC
  -----------------------------------------

    Waiting for Server to announce ...

INNER

sleep 4
cd \"\$CLI_WD\" && PYTHONPATH=\"\$CLI_PP\" \"\$CLI_PY\" -m \"\$CLI_MODULE\" --log-level INFO
echo \"\"
echo \"  All done. Press Enter...\"
read -r _
'")

tmux select-pane -t "$LEFT"  -T "Server"
tmux select-pane -t "$RIGHT" -T "Client"

cat <<EOF
tmux 会话 '$SESSION' 已创建：

  左 (55%) = Server — 接收 SignalMessage，解码并保存 signal
  右 (45%) = Client — 3 个 signal → message → ingest + query

  分离: Ctrl+b d    关闭: tmux kill-session -t $SESSION
EOF

if [ "${TMUX_DEMO_NOATTACH:-0}" = "1" ]; then
  echo "(TMUX_DEMO_NOATTACH=1，跳过 attach)"
else
  sleep 0.5
  exec tmux attach -t "$SESSION"
fi
