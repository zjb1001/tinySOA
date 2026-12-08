# Makefile —— 声明式 @Service + SOME/IP eventgroup 示例（双进程）。
#
# Publisher 用 @Service 声明 eventgroup，start(bind=...) 后周期性 notify；
# Subscriber 用同一个声明订阅，并把 (event_id, payload) 分发给 on_status。
#
# 常用：
#   make                 = make help
#   make start           = 后台启动 publisher + subscriber
#   make stop            = 停止后台进程
#   make status          = 查看进程状态
#   make logs            = 实时查看日志
#   make smoke           = 端到端冒烟
#   make tmux            = tmux 双窗格可视化
#   make clean           = 停止进程并清理产物

.DEFAULT_GOAL := help
SHELL := /bin/bash

SELF_DIR    := $(abspath $(dir $(lastword $(MAKEFILE_LIST))))/
TINYSOA_DIR := $(abspath $(SELF_DIR)../..)
PYTHONPATH  := $(TINYSOA_DIR):$(TINYSOA_DIR)/src:$(TINYSOA_DIR)/third_party/pysomeip/src
PYTHON      ?= $(shell [ -x "$(TINYSOA_DIR)/.venv/bin/python" ] && echo "$(TINYSOA_DIR)/.venv/bin/python" || echo python3)
MODULE      := examples.someip_declarative_eventgroup

# ---- 可调参数 -----------------------------------------------------------
LOG_LEVEL       ?= INFO
PUB_COUNT       ?= 20
PUB_INTERVAL    ?= 1.0
SUB_WANT        ?= 3
SUB_TIMEOUT     ?= 40
SMOKE_PUB_COUNT ?= 16
SMOKE_WAIT      ?= 18

# ---- 产物路径 -----------------------------------------------------------
PID_PUB := $(SELF_DIR).pub.pid
PID_SUB := $(SELF_DIR).sub.pid
LOG_PUB := $(SELF_DIR).pub.log
LOG_SUB := $(SELF_DIR).sub.log

.PHONY: help start stop status logs logs-pub logs-sub smoke tmux tmux-kill clean

help: ## 显示帮助
	@echo "Declarative @Service + SOME/IP eventgroup —— Makefile"
	@echo ""
	@echo "  make start       后台启动 publisher + subscriber"
	@echo "  make stop        停止后台进程"
	@echo "  make status      查看进程状态"
	@echo "  make logs        实时 tail 全部日志"
	@echo "  make logs-pub    只看 publisher 日志"
	@echo "  make logs-sub    只看 subscriber 日志"
	@echo "  make smoke       端到端冒烟"
	@echo "  make tmux        tmux 双窗格可视化"
	@echo "  make tmux-kill   关闭 tmux 会话"
	@echo "  make clean       停止并清理产物"
	@echo ""
	@echo "  PUB_COUNT=$(PUB_COUNT) PUB_INTERVAL=$(PUB_INTERVAL)"
	@echo "  SUB_WANT=$(SUB_WANT) SUB_TIMEOUT=$(SUB_TIMEOUT)"
	@echo "  PYTHON:     $(PYTHON)"
	@echo "  PYTHONPATH: $(PYTHONPATH)"

start: stop ## 后台启动 publisher + subscriber
	@cd $(TINYSOA_DIR) && PYTHONPATH=$(PYTHONPATH) \
	  exec $(PYTHON) -m $(MODULE).publisher --count $(PUB_COUNT) --interval $(PUB_INTERVAL) \
	    --log-level $(LOG_LEVEL) > $(LOG_PUB) 2>&1 & echo $$! > $(PID_PUB)
	@echo ">> publisher 已启动 (pid $$(cat $(PID_PUB)))"
	@sleep 2.5
	@cd $(TINYSOA_DIR) && PYTHONPATH=$(PYTHONPATH) \
	  exec $(PYTHON) -m $(MODULE).subscriber --want $(SUB_WANT) --timeout $(SUB_TIMEOUT) \
	    --log-level $(LOG_LEVEL) > $(LOG_SUB) 2>&1 & echo $$! > $(PID_SUB)
	@echo ">> subscriber 已启动 (pid $$(cat $(PID_SUB)))"
	@echo "   观察: make logs    停止: make stop"

stop: ## 停止后台进程
	@for kv in "publisher:$(PID_PUB)" "subscriber:$(PID_SUB)"; do \
	  name=$${kv%%:*}; pidf=$${kv#*:}; \
	  if [ -f "$$pidf" ]; then \
	    pid=$$(cat "$$pidf"); \
	    if kill -0 "$$pid" 2>/dev/null; then \
	      kill -INT "$$pid" 2>/dev/null || true; \
	      sleep 0.3; \
	      kill -0 "$$pid" 2>/dev/null && kill -TERM "$$pid" 2>/dev/null || true; \
	      echo ">> 已停止 $$name (pid $$pid)"; \
	    else echo ">> $$name 已不在 (pid $$pid)"; fi; \
	    rm -f "$$pidf"; \
	  fi; \
	done

status: ## 查看进程状态
	@for kv in "publisher:$(PID_PUB)" "subscriber:$(PID_SUB)"; do \
	  name=$${kv%%:*}; pidf=$${kv#*:}; \
	  if [ -f "$$pidf" ]; then \
	    pid=$$(cat "$$pidf"); \
	    if kill -0 "$$pid" 2>/dev/null; then echo "$$name: 运行中 (pid $$pid)"; \
	    else echo "$$name: 未运行 (残留 pid $$pid)"; fi; \
	  else echo "$$name: 未启动"; fi; \
	done

logs: ## 实时 tail 全部日志
	@echo "(Ctrl+C 退出查看，进程继续运行)"
	@tail -F $(LOG_PUB) $(LOG_SUB) 2>/dev/null

logs-pub: ## 只看 publisher 日志
	@tail -F $(LOG_PUB) 2>/dev/null

logs-sub: ## 只看 subscriber 日志
	@tail -F $(LOG_SUB) 2>/dev/null

smoke: ## 端到端冒烟
	@echo "=== declarative eventgroup 冒烟 ==="
	@echo "  publisher $(SMOKE_PUB_COUNT) 条, subscriber 期望 $(SUB_WANT) 条"
	@$(MAKE) --no-print-directory start PUB_COUNT=$(SMOKE_PUB_COUNT)
	@echo "  等待 SD 收敛与事件投递 ..."
	@sleep $(SMOKE_WAIT)
	@RECEIVED=$$(grep -c "RECEIVED" $(LOG_SUB) 2>/dev/null || true); \
	 RECEIVED=$${RECEIVED:-0}; \
	 echo "=== subscriber 收到 $$RECEIVED 条 ==="; \
	 $(MAKE) --no-print-directory stop; \
	 test "$$RECEIVED" -ge "$(SUB_WANT)"

tmux: ## tmux 双窗格可视化
	@bash $(SELF_DIR)tmux.sh

tmux-kill: ## 关闭 tmux 会话
	@tmux kill-session -t tinysoa-declarative-eventgroup 2>/dev/null && echo ">> 已关闭" || echo ">> 无会话"

clean: stop
	@rm -f $(PID_PUB) $(PID_SUB) $(LOG_PUB) $(LOG_SUB)
	@echo ">> 已清理 pid/log 产物"
