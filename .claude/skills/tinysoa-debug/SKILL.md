---
name: tinysoa-debug
description: tinySOA structured debugging — reproduce, root-cause, minimal fix, verify; root-cause first with tinySOA-specific probes (pytest tracebacks, FSM inspection, EventBus pub/sub probes, asyncio introspection, SOME/IP loopback only when the bug is in the someip stack). Use when asked to "debug / diagnose / why does X fail / 调试 X" on tinySOA code; NOT for general non-tinySOA debugging (use systematic-debugging) or planned feature work (use /tinysoa-dev).
---

# tinysoa-debug: Structured Debugging (root-cause first)

**NO FIXES WITHOUT ROOT CAUSE.** Diagnose, find the exact cause, then minimal fix.
Rules: TS1–TS20 in [tinysoa-constraints.md](../../references/tinysoa-constraints.md).
Loop budgets, stop rules and closing fields:
[workflow-contract.md](../../references/workflow-contract.md) §3 / §8. Commands and layout:
`CLAUDE.md` + [repo-map.md](../../references/repo-map.md).

## Phase 1: Reproduce & Classify

| 症状类别 | 诊断起点 |
|---|---|
| Import / 路径 | `PYTHONPATH=src python -c "import tinysoa.core.model, tinysoa.eventbus.bus"` |
| 缺少 `someip` | `git submodule update --init`；确认 `third_party/pysomeip/src` 在 PYTHONPATH（仅 SOME/IP 栈需要） |
| 测试失败 | `bash .claude/scripts/test_gate.sh --marker <name> -- <file>::<test> -x -s` |
| 类型 / lint | `style_gate.sh --paths <dir>` 或 `mypy src/tinysoa` |
| FSM / 生命周期 | `StateError` traceback；`core/model.py`、`runtime/lifecycle.py` |
| EventBus 无投递 | pub/sub 探针、topic matcher、订阅引用；`eventbus/bus.py`、`topic.py` |
| 拦截器不触发 / 乱序 | `InterceptorChain` 顺序与 priority；`spi/interceptor.py` |
| 策略异常 | retry 耗尽 / breaker 卡 open；`policies/*.py` |
| 配置错误 | 合并优先级 / schema 校验；`config/loader.py`、`config/schema.py` |
| SOME/IP 无 offer/notify | 仅当 bug 在 someip 栈：`tcpdump -i lo 'udp port 30490' -nn -vv` |
| async 挂起 / 泄漏 | `asyncio.all_tasks()`、未 await 的任务、缺 `wait_for` |
| 运行时崩溃 | 完整 traceback + 最小 repro |

步骤：跑对应诊断 → 记录**精确**错误/断言/异常行为 → 找最小复现（单条 `python -c`
或聚焦 pytest）→ 标记间歇 vs 确定。**产出 REPRODUCTION_REPORT**（症状/类别/可复现性/
精确错误/疑似子包）。

## Phase 2: Root Cause

1. 从症状**反向**追数据/控制流；2. 找到出错的**确切行**；3. 解释**为什么**（不只是是什么）。

| 模式 | 指征 | 典型根因 |
|---|---|---|
| 非法状态迁移 | `StateError` | 绕过 `transition()` / 起始状态错误（TS11） |
| 事件不投递 | 订阅数 0 / 无回调 | topic matcher 不一致、handler 未 await（TS15） |
| 拦截器跳过 | 顺序不符 | priority 未设或链未排序（TS14） |
| retry 异常耗尽 | 重试次数/异常类型 | 策略配置或异常过滤器错误 |
| breaker 卡 open | 无 half-open | 状态迁移缺失 / 阈值未重置 |
| 配置值错误 | 与预期不符 | 合并优先级 / 键名 / schema 默认值（TS18） |
| 导入循环 | 顶层互相 import | 延迟 import / 重构依赖方向 |
| async 挂起 | 任务永不完成 | 缺 timeout / 未 cancel / 锁顺序 |
| 资源泄漏 | pending task 警告 | 全路径未关闭 transport/task（TS12） |
| 协议映射错 | offer/notify 缺失 | topic↔eventgroup 映射、组播加入（TS17） |

佐证：`grep -rn "<同模式>" src/ tests/`；`git log --oneline -5 -- <file>`。
**产出 ROOT_CAUSE_REPORT**（一句话根因 + 证据链 + file:line + 为什么 + 同类模式 + 拟修复）。
**3 层追溯仍无根因 → STOP**：报告已知/未知、建议进一步诊断、标
NEEDS_MANUAL_INVESTIGATION。

## Phase 3: Minimal Fix

最小（只修根因）、不扩 scope、按 TS1–TS20、不破坏既有行为。
循环：应用 → `test_gate.sh --unit`（必要时 `--integration`）→ 失败则分析再修。
**同一失败签名连续 2 轮或累计 3 轮仍失败 → STOP**（大概率架构问题），按 handoff.md §C
输出结构化阻塞（已试动作/证据/选项/待拍板问题），不继续盲修。

## Phase 4: Verify + Two Parallel Sub-Agents

```bash
bash .claude/scripts/test_gate.sh --unit
bash .claude/scripts/test_gate.sh --integration
```

并行 spawn 两个 `general-purpose` 子代理：
**Agent 1 根因解释器**（输入=症状/根因/diff/前后代码）：违反了哪条 tinySOA 不变量
（TS11/TS12/TS14/TS15/TS17）→ 为什么存在该不变量 → 修复如何恢复 → 不修的长期影响 →
哪条门禁/模式可防这类 bug → 同子系统同类模式。
**Agent 2 修复验证器**（输入=症状/根因/diff）：根因被修（非症状）？所有错误路径正确、
资源全路径释放、非错误路径未变？符合 TS？同文件/邻居文件同类 bug？最小化无 scope
creep？输出 PASS/FAIL 每项。

## Close

报告按 workflow-contract §8：症状/根因/修复/gates（unit·integration·Agent1·Agent2）/
stopping_reason/evidence/建议。
修复验证通过后：**建议用户 `/tinysoa-pr`** 走提交准备（不自动链入）。
**偏差两问**（规则缺失/误报/预算耗尽？哪个阶段浪费？）→ 命中则 append 一行到
`.claude/evolution/deviations.jsonl`（fields: date, skill "tinysoa-debug", phase,
constraint_id, kind R1-R7, evidence, suggestion）。正常零输出。
