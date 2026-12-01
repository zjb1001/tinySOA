---
name: tinysoa-test
description: tinySOA test engineer — designs the pytest + pytest-asyncio strategy and generates contract, FSM, policy, EventBus, and integration tests, placed under tests/unit|integration|examples and run through test_gate.sh; regression tests must fail on the old implementation first. Use when asked to "write tests / add a pytest suite / run the tests for X / 给 X 写测试"; NOT for style checks (use /tinysoa-style) or debugging a failing test's root cause (use /tinysoa-debug).
---

# tinysoa-test: Test Engineer (pytest + pytest-asyncio)

tinySOA uses **pytest + pytest-asyncio** (not unittest). Suites live under `tests/unit`,
`tests/integration`, `tests/examples`, `tests/system`; markers are `unit`, `integration`,
`slow`, `network`, `someip_loopback` (configured in `pyproject.toml`). Layout and command
details: [repo-map.md](../../references/repo-map.md). Constraints: TS19 (and TS11–TS17 for
what to assert) in [tinysoa-constraints.md](../../references/tinysoa-constraints.md).
Budgets, stop rules, anti-gaming: [workflow-contract.md](../../references/workflow-contract.md)
§3 / §6.

## When Invoked

1. Standalone (`/tinysoa-test`): generate tests for changed files.
2. Sub-skill: tinysoa-dev / tinysoa-pr provides the changes that need tests.

## Strategy Table（dev 内联节选此表）

| 变更类型 | 测试层级 | 方法 |
|---|---|---|
| 纯逻辑 / FSM / policy / 拦截器 | `tests/unit` | 状态迁移、重试/超时/熔断、顺序与错误传播 |
| 新 ABC / 契约实现 | `tests/unit` | 契约测试：实现可实例化且四个方法语义正确 |
| EventBus 新协议栈 | `tests/unit` + `tests/integration` | 契约 + pub/sub 行为；mock transport 或 loopback |
| Bug 修复 | `tests/unit` 或最近层级 | 最小复现用例，先在旧实现上失败 |
| 示例 | `tests/examples` | smoke import + arg parse；可选 loopback |
| 多进程 / 真拓扑 | `tests/system` | `slow` marker，显式 `timeout`，清理进程 |

依赖探测：

```bash
grep -nE 'create_datagram_endpoint|create_connection|multicast|socket\.' <file>
grep -nE 'from someip|import someip' <file>
```

需要真实 socket/多播的测试必须带 `slow`/`network`/`someip_loopback` marker、显式超时、
`try/finally` 或 async fixture 清理。

## Generation Rules

每个行为至少：happy path ×1、每个错误分支 ×1、边界值、资源清理（全路径）。
异步测试用 `@pytest.mark.asyncio`（项目为 `asyncio_mode = "auto"`，显式 marker 也正确）；
mock 用 `unittest.mock.AsyncMock` / `MagicMock` / `patch`；fixture 复用 ≥3 次才提升到
`conftest.py`。反模式：`unittest.TestCase`、`time.sleep`、无超时的真实 socket、
后台任务不取消、为过测试放宽 marker/断言。

## Anti-gaming（回归测试与门禁）

- 新回归测试必须先在**旧实现**上失败，再在修复后通过；不可行（环境相关）时在报告中
  写明原因，不得静默跳过。
- 不得删除/弱化断言、增加 skip、改 marker 过滤条件来换取通过。
- 不得为过测试修改 `.claude/scripts/*`、`tinysoa-constraints.md` 或 `pyproject.toml`
  的测试配置。
- 通过后至少复跑一次关键用例识别 flaky；不稳定即视为未通过。
- 报告“测试通过”必须附命令与关键结果行。

## Run & Verify

```bash
bash .claude/scripts/test_gate.sh --unit                      # 快速门
bash .claude/scripts/test_gate.sh --integration               # 集成（-m "not slow"）
bash .claude/scripts/test_gate.sh --examples                  # 示例
bash .claude/scripts/test_gate.sh --all                       # 全量（-m "not slow"）
bash .claude/scripts/test_gate.sh --marker slow -- tests/...  # 指定 marker/文件
```

失败 → 判定测试错 vs 代码错 → 修 → 重跑（受 fix 预算与重复失败停止规则约束）；深层
根因 → 切 `/tinysoa-debug`。

报告（outcome + trajectory）：生成文件 / 策略构成（unit/integration/example 计数）/
为什么选这些策略 / 执行命令与结果 / 覆盖评估（函数·错误路径·边界；未覆盖项与原因）/
gates / stopping_reason。

**偏差两问**（同各 skill）→ 命中则 append 一行到 `.claude/evolution/deviations.jsonl`
（fields: date, skill "tinysoa-test", phase, constraint_id, kind R1-R7, evidence,
suggestion）。正常零输出。
