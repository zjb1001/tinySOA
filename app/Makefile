# Makefile —— TinyMart 应用案例（app/）。
#
# 常用：
#   make              = help
#   make run          = 跑默认 3 单
#   make run ARGS="--orders 5 --payment-failures 2"
#   make dry-run      = 只校验配置并打印计划（JSON）
#   make test         = 跑该案例的 integration 测试
#   make lint         = 对 app/ 与测试跑 ruff + black
#   make clean        = 清理 __pycache__

.DEFAULT_GOAL := help
SHELL := /bin/bash

SELF_DIR  := $(abspath $(dir $(lastword $(MAKEFILE_LIST))))/
REPO_ROOT := $(abspath $(SELF_DIR)..)
PYTHONPATH := $(REPO_ROOT):$(REPO_ROOT)/src:$(REPO_ROOT)/third_party/pysomeip/src
PYTHON ?= $(shell [ -x "$(REPO_ROOT)/.venv/bin/python" ] && echo "$(REPO_ROOT)/.venv/bin/python" || echo python3)
ARGS ?=

.PHONY: help run demo demo-retry demo-timeout demo-reject dry-run test test-bus-switch validate lint format clean

help: ## 显示帮助
	@echo "TinyMart —— tinySOA 端到端应用案例"
	@echo ""
	@echo "  make run                 跑默认 3 单（InMemory bus）"
	@echo "  make run ARGS=\"--orders 5 --payment-failures 2\""
	@echo "  make demo-retry          瞬时支付失败 -> retry 成功"
	@echo "  make demo-timeout        支付超时 -> 补偿库存"
	@echo "  make demo-reject         库存不足 -> 业务拒绝"
	@echo "  make dry-run             只校验配置并打印 JSON 计划"
	@echo "  make test                跑 tests/integration/test_app_order_flow.py"
	@echo "  make test-bus-switch     配置切换 InMemory -> TCP broker（app 自动启 broker）"
	@echo "  make validate            lint + test + 跑一次（本地验收基线）"
	@echo "  make lint                ruff + black（app + 该测试文件）"
	@echo "  make format              ruff --fix + black"
	@echo "  make clean               清理 __pycache__"
	@echo ""
	@echo "  PYTHON:     $(PYTHON)"
	@echo "  PYTHONPATH: $(PYTHONPATH)"

run: ## 跑应用
	@cd $(REPO_ROOT) && PYTHONPATH=$(PYTHONPATH) \
	  $(PYTHON) -m app.main $(ARGS)

demo: run ## run 的别名

demo-retry: ## 瞬时支付失败 -> retry 成功
	@$(MAKE) --no-print-directory run \
	  ARGS="--orders 2 --payment-failures 2"

demo-timeout: ## 支付超时 -> 补偿库存
	@$(MAKE) --no-print-directory run \
	  ARGS="--orders 1 --payment-latency-ms 100 --payment-timeout-ms 20"

demo-reject: ## 库存不足 -> 业务拒绝
	@$(MAKE) --no-print-directory run \
	  ARGS="--orders 1 --sku SKU-TEA --quantity 99"

dry-run: ## 只校验配置并打印计划
	@cd $(REPO_ROOT) && PYTHONPATH=$(PYTHONPATH) \
	  $(PYTHON) -m app.main --dry-run --json

test: ## 跑该案例的测试
	@cd $(REPO_ROOT) && PYTHONPATH=$(PYTHONPATH) \
	  $(PYTHON) -m pytest tests/integration/test_app_order_flow.py -q -p no:cacheprovider

test-bus-switch: ## 配置切换 InMemory -> TCP broker（app 自动启 broker）
	@cd $(REPO_ROOT) && bash app/scripts/test_bus_switch.sh

validate: lint test ## 本地验收：风格 + 测试 + 一次运行
	@cd $(REPO_ROOT) && PYTHONPATH=$(PYTHONPATH) \
	  $(PYTHON) -m app.main --orders 2 --log-level ERROR

lint: ## ruff + black（app/ 与本案例测试）
	@cd $(REPO_ROOT) && $(PYTHON) -m ruff check \
	  app tests/integration/test_app_order_flow.py
	@cd $(REPO_ROOT) && $(PYTHON) -m black --check --diff \
	  app tests/integration/test_app_order_flow.py

format: ## ruff --fix + black（仅 app/ 与本案例测试）
	@cd $(REPO_ROOT) && $(PYTHON) -m ruff check --fix \
	  app tests/integration/test_app_order_flow.py
	@cd $(REPO_ROOT) && $(PYTHON) -m black \
	  app tests/integration/test_app_order_flow.py

clean: ## 清理缓存
	@find $(SELF_DIR) -type d -name __pycache__ -prune -exec rm -rf {} +
	@echo ">> app cleaned"
