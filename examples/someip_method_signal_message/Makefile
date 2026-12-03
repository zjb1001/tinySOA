# Makefile —— SOME/IP Signal → Message method call 示例（双进程）。
#
# 客户端把 SignalReading 封装成 SignalMessage，通过 SOME/IP method
# ingest_signal 发给声明式 @Service 服务端，再用 get_last_signal 查询。
#
# 常用：
#   make                 = make help
#   make start           = 后台启动 Server
#   make stop            = 停止后台进程
#   make status          = 查看进程状态
#   make logs            = 实时查看日志
#   make smoke           = 冒烟: Server → Client(3 signal + 3 query)
#   make tmux            = tmux 双窗格可视化
#   make clean           = 停止进程并清理产物

.DEFAULT_GOAL := help
SHELL := /bin/bash

SELF_DIR    := $(abspath $(dir $(lastword $(MAKEFILE_LIST))))/
TINYSOA_DIR := $(abspath $(SELF_DIR)../..)
PYTHONPATH  := $(TINYSOA_DIR):$(TINYSOA_DIR)/src:$(TINYSOA_DIR)/third_party/pysomeip/src
PYTHON      ?= python3
MODULE      := examples.someip_method_signal_message

LOG_LEVEL ?= INFO

PID_SRV := $(SELF_DIR).srv.pid
LOG_SRV := $(SELF_DIR).srv.log
LOG_CLI := $(SELF_DIR).cli.log

.PHONY: help start stop status logs smoke tmux tmux-kill clean

help: ## 显示帮助
	@echo "SOME/IP Signal → Message —— Makefile"
	@echo ""
	@echo "  SignalReading → SignalMessage → SOME/IP method ingest_signal"
	@echo "  Client 发送 3 个 signal，并用 get_last_signal 逐个查询。"
	@echo ""
	@echo "  make start           后台启动 Server"
	@echo "  make stop            停止后台进程"
	@echo "  make status          查看进程状态"
	@echo "  make logs            实时 tail Server 日志"
	@echo "  make smoke           冒烟测试: Server → Client(3 signal + 3 query)"
	@echo "  make tmux            tmux 双窗格可视化 (左: Server, 右: Client)"
	@echo "  make tmux-kill        关闭 tmux 会话"
	@echo "  make clean            停止进程并删除产物"
	@echo ""
	@echo "  PYTHON:     $(PYTHON)"
	@echo "  PYTHONPATH: $(PYTHONPATH)"

start: stop ## 后台启动 Server
	@cd $(TINYSOA_DIR) && PYTHONPATH=$(PYTHONPATH) \
	  exec $(PYTHON) -m $(MODULE).server --log-level $(LOG_LEVEL) \
	    > $(LOG_SRV) 2>&1 & echo $$! > $(PID_SRV)
	@echo ">> Server 已启动 (pid $$(cat $(PID_SRV)))，日志 $(LOG_SRV)"
	@echo "   观察: make logs    运行 Client: make smoke"

stop: ## 停止后台进程 (先 INT，再 TERM 兜底)
	@if [ -f "$(PID_SRV)" ]; then \
	  pid=$$(cat "$(PID_SRV)"); \
	  if kill -0 "$$pid" 2>/dev/null; then \
	    kill -INT "$$pid" 2>/dev/null || true; \
	    sleep 0.6; \
	    kill -0 "$$pid" 2>/dev/null && kill -TERM "$$pid" 2>/dev/null || true; \
	    echo ">> 已停止 pid $$pid"; \
	  else echo ">> pid $$pid 已不在"; fi; \
	  rm -f "$(PID_SRV)"; \
	fi

status: ## 查看后台进程状态
	@if [ -f "$(PID_SRV)" ]; then \
	  pid=$$(cat "$(PID_SRV)"); \
	  if kill -0 "$$pid" 2>/dev/null; then echo "Server: 运行中 (pid $$pid)"; \
	  else echo "Server: 未运行 (残留 pid $$pid)"; fi; \
	else echo "Server: 未启动"; fi

logs: ## 实时 tail Server 日志
	@echo "(Ctrl+C 退出查看，进程继续运行)"
	@tail -F $(LOG_SRV) 2>/dev/null

smoke: ## 冒烟测试: Server → Client（3 signal + 3 query）
	@echo "=== SOME/IP Signal → Message 冒烟开始 ==="; \
	echo "  Phase 1: 启动 Server ..."; \
	cd $(TINYSOA_DIR) && PYTHONPATH=$(PYTHONPATH) \
	  exec $(PYTHON) -m $(MODULE).server --log-level INFO \
	    > $(LOG_SRV) 2>&1 & echo $$! > $(PID_SRV); \
	sleep 3; \
	echo "  Phase 2: 运行 Client ..."; \
	cd $(TINYSOA_DIR) && PYTHONPATH=$(PYTHONPATH) \
	  $(PYTHON) -m $(MODULE).client --log-level INFO \
	    > $(LOG_CLI) 2>&1; EXIT=$$?; \
	echo ""; \
	echo "  Phase 3: 验证"; \
	if grep -q "PASS ingest_signal vehicle_speed" $(LOG_CLI); then echo "  ✓ ingest vehicle_speed"; else echo "  ✗ ingest vehicle_speed FAILED"; fi; \
	if grep -q "PASS ingest_signal battery_temp" $(LOG_CLI); then echo "  ✓ ingest battery_temp"; else echo "  ✗ ingest battery_temp FAILED"; fi; \
	if grep -q "PASS ingest_signal door_state" $(LOG_CLI); then echo "  ✓ ingest door_state"; else echo "  ✗ ingest door_state FAILED"; fi; \
	if grep -q "PASS get_last_signal vehicle_speed" $(LOG_CLI); then echo "  ✓ query vehicle_speed"; else echo "  ✗ query vehicle_speed FAILED"; fi; \
	if grep -q "6 passed, 0 failed" $(LOG_CLI); then echo "  ✓ All 6 passed"; else echo "  ✗ Some FAILED"; fi; \
	if [ $$EXIT -eq 0 ]; then echo "=== 冒烟 PASS ==="; else echo "=== 冒烟 FAIL (exit=$$EXIT) ==="; fi; \
	if [ -f "$(PID_SRV)" ]; then \
	  pid=$$(cat "$(PID_SRV)"); \
	  kill -INT "$$pid" 2>/dev/null || true; \
	  sleep 0.3; \
	  kill -TERM "$$pid" 2>/dev/null || true; \
	  rm -f "$(PID_SRV)"; \
	fi; \
	rm -f $(LOG_CLI) $(LOG_SRV)

tmux: ## tmux 双窗格可视化 (左: Server, 右: Client)
	@bash $(SELF_DIR)tmux.sh

tmux-kill: ## 关闭 tmux 会话
	@tmux kill-session -t tinysoa-signal 2>/dev/null && echo ">> 已关闭" || echo ">> 无会话"

clean: stop
	@rm -f $(PID_SRV) $(LOG_SRV) $(LOG_CLI)
	@echo ">> 已清理 pid/log 产物"
