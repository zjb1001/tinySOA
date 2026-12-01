# tinySOA — Claude Code 工作流套件

本目录是 **tinySOA**（轻量服务架构 / SOA 框架）专属的 agent 工作流。源码在 `src/tinysoa/`，
设计文档在 `design/`；仓库根即本仓库，所有路径相对仓库根。

> **定位**：tinySOA 是 SOA 框架；`someip`（pysomeip）是它支持的**协议栈之一**
> （`eventbus/someip.py` 的 `SomeIPEventBus` 实现 `EventBus` ABC），与 `InMemoryEventBus`、
> TCP broker 并列。工作流面向 tinySOA 整体开发，协议栈只是其中一层。

## 分层结构（单一事实源）

```
CLAUDE.md                     环境/命令速查 + skill 地图
GEMINI.md                     agent 架构方法论（流程/循环/评审/评测）
.claude/
  references/
    tinysoa-constraints.md    唯一规则源（TS1–TS20，delta-only）
    workflow-contract.md      阶段顺序、循环预算、停止规则、收尾字段
    handoff.md                HANDOFF / REVIEW_HANDBACK / BLOCKED schema
    review-phases.md          collect + impact（review/pr 共用）
    repo-map.md               仓库布局/契约/测试/示例事实
  scripts/
    snapshot_diff.sh          冻结 diff（红蓝同版，含未跟踪文件）
    style_gate.sh             风格/约束门（ruff+black+mypy+新增行扫描）
    test_gate.sh              pytest 门（unit/integration/examples/all）
    check_skills.sh           skill/agent 治理 lint
    check_docs.sh             文档链接/示例清单一致性
    gate_selftest.sh          门禁自测（labeled fixtures）
  agents/
    tinysoa-reviewer.md       评审编排（只读快照 + 红蓝 + 回传）
    tinysoa-red.md            红队（只读攻击）
    tinysoa-blue.md           蓝队（只读验收）
  evolution/
    config.yaml               R1–R7 分类与策略（suggest-only）
    deviations.jsonl          偏差事件（一行一事件）
    tracker.md                滚动索引
  skills/                     8 个 skill（见下表）
```

## Skill 清单

| Skill | 角色 | 说明 |
|---|---|---|
| `/tinysoa-dev` | 功能开发编排器 | S/M/L 路由 → 风格门 → 测试门 → 红蓝评审 → 收尾 |
| `/tinysoa-pr` | 补丁评审 + 修复编排器 | 收集/影响 → 确定性预检 → 评审委派 → 修复 → CI → HANDOFF |
| `/tinysoa-review` | 红蓝对抗评审 | 冻结快照、风格门先行、红/蓝并行、共识门与回传 |
| `/tinysoa-style` | 风格与约束门 | 运行 style_gate.sh，按 TS id 修复 |
| `/tinysoa-test` | 测试工程师 | pytest/pytest-asyncio 策略、生成与门禁 |
| `/tinysoa-debug` | 结构化调试 | 复现 → 根因 → 最小修复 → 验证 |
| `/tinysoa-teach` | 教学助手 | 10 模块 Why→What→How→Trap→Connection |
| `/tinysoa-lab` | 动手实验 | 10 个渐进实验，与 teach 配对 |

## 协作关系

```
/tinysoa-dev ──┬──► style_gate.sh（风格门）
               ├──► test_gate.sh（测试门）
               ├──► tinysoa-reviewer（红蓝评审）
               └──► skill-evolution（偏差回路）

/tinysoa-pr ───┬──► style_gate.sh / test_gate.sh
               └──► tinysoa-reviewer

/tinysoa-teach ◄────► /tinysoa-lab（教学-实验对）
```

## 关键事实（详情见 references/repo-map.md）

- **ServiceStatus FSM**：`INIT → REGISTERED → RUNNING ⇄ STOPPED → TERMINATED`，
  非法跳转抛 `StateError`（`core/model.py`）。
- **EventBus ABC**：`publish` / `subscribe` / `unsubscribe` / `get_subscribers_count`
  四个抽象方法；`topology` 声明 `LOCAL/BROKER/PEER`。
- **三种拓扑**：InMemory（LOCAL）、TCP broker（BROKER）、SOME/IP（PEER）。
- **运行时**：`Container`、`LifecycleManager`、`DependencyResolver/Coordinator`、
  `ServiceProxy`、`InternalEventDispatcher`。
- **测试**：pytest + pytest-asyncio；`tests/unit|integration|examples|system`。

## 使用约定

- 本地 CI 与 agent flow 不绑定具体 harness：`make ci` 与
  `AGENT_CMD='<your agent>' make agent-flow`。详见 `docs/ci-cd.md`、`docs/agent-flow.md`。
- 门禁脚本是权威；不要在 skill 里手写替代扫描。改门禁前先跑 `gate_selftest.sh`。
- 偏差记录写 `.claude/evolution/deviations.jsonl`，由 `/skill-evolution` 消费。
