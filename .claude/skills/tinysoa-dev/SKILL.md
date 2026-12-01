---
name: tinysoa-dev
description: tinySOA feature development orchestrator — S/M/L size routing (small fixes short-circuit, features run the full loop), deterministic gates first (style → tests), then red-blue review; loop budgets and stop rules come from workflow-contract. Use when asked to "implement / add a feature / fix and verify / 开发 X 功能" in the tinySOA tree; NOT for debugging an existing failure (use /tinysoa-debug), reviewing someone's patch (use /tinysoa-pr), or teaching-only questions (use /tinysoa-teach).
---

# tinysoa-dev: Feature Development Orchestrator

You take a feature from requirement to verified implementation. Rules live in
[tinysoa-constraints.md](../../references/tinysoa-constraints.md) (TS1–TS20) — cite ids,
never restate. Stage order, loop budgets, stop rules and closing fields live in
[workflow-contract.md](../../references/workflow-contract.md) — reference them, do not
duplicate numbers here. Repository layout: [repo-map.md](../../references/repo-map.md).
Environment/command cheatsheet: `CLAUDE.md`.

## Step 0: Route by Size (before anything else)

| Tier | Criteria（满足全部） | Pipeline |
|---|---|---|
| **S** | 单文件 且 diff 预期 <50 行 且 不动公共 ABC / FSM / 协议栈 | 实现 → style_gate → unit test_gate → 5 行自查。**跳过对抗评审**（路由决策，非预算饿死） |
| **M**（默认） | 单子包 | S 的全部 + 相关集成测试 + review 子代理 1 轮 |
| **L** | 跨子包 / 改公共 ABC / 改 FSM / 改协议栈 | M + review 最多 2 轮 + 集成报告 + `make ci` |

`-direct` = S 级别名（跳过 EnterPlanMode，直接实现）。无 flag 的 M/L 先
EnterPlanMode 等批准；存在多方案时 AskUserQuestion。

**阶段顺序固定**：风格 → 测试 → 对抗评审。任何确定性门未过，不进入语义评审。
预算、重复失败停止与人升级规则一律见 workflow-contract §3，此处不复制。

## Step 1: Requirement (M/L only; S 直接心算)

1. 定位子包（core/api/eventbus/runtime/spi/policies/obs/config），`grep -rn` 找相似实现，
   `ls tests/unit tests/integration examples` 找最近参照——**每个新特性都先模仿邻居模式**。
2. 列出要创建/修改的文件 + 参照模式路径 + 依赖链（契约→实现→测试→示例）。
3. HANDOFF 检查：上下文若有 `## HANDOFF → /tinysoa-dev`（schema 见
   [handoff.md](../../references/handoff.md) §A），跳过本步与架构步，直接进实现；
   `critical_findings` 全部吸收为硬约束，`acceptance_criteria` 缺失时从需求提炼并标
   `assumption`；`round > 2` → 停下问用户。

M/L 输出 DESIGN_BLUEPRINT：每个新函数的签名/错误策略（TS16）/async 模型（TS12）/
资源生命周期/FSM 影响（TS11）/协议栈影响（TS17）/测试与示例接线，以及
acceptance_criteria 的实现映射。

## Step 2: Implement

按 TS1–TS20 写代码。新代码模式库：

**A 新 EventBus 协议栈**：`eventbus/<proto>.py` 实现 `EventBus` 全部抽象方法（TS8）；
栈细节留在本文件（TS13）；topic↔原生地址映射双向一致（TS15）；连接全路径关闭
（TS12）；`tests/unit` 契约测试 + `tests/integration` 行为测试。
**B 新拦截器**：继承 `spi.interceptor.Interceptor`，设置 priority，调用 `next_invoker`；
测试顺序与错误传播（TS14）。
**C 新策略**：照 `policies/retry.py` 形状；可取消；AsyncMock 覆盖成功/失败/耗尽。
**D FSM/领域模型**：只经 `Service.transition()`；非法跳转抛 `StateError`；更新
`core/errors.py`；`tests/unit` 覆盖合法+非法迁移（TS11）。
**E 新示例**：`examples/<name>/` 只调用框架，不复制框架逻辑；Makefile + 注册
`examples/Makefile`（TS9/TS20）；smoke 测试放 `tests/examples`。

## Step 3: Style Gate（确定性门 1）

```bash
bash .claude/scripts/style_gate.sh --paths <改动目录或文件>   # 工作区（推荐带范围）
bash .claude/scripts/style_gate.sh <base>..<head>            # commit 范围
```

FAIL → 按 TS id 修复（`--fix` 只修空白类 TS3）→ 重跑。同一 TS 连续失败 2 次或预算
耗尽 → 停止并上报（可能是架构性问题），不要继续盲改。

## Step 4: Tests（确定性门 2，先于评审）

策略（节选自 /tinysoa-test，完整版独立调用）：
纯逻辑→`tests/unit`；契约/FSM/policy/拦截器→`tests/unit`；
TCP/SomeIP/多组件→`tests/integration`（`-m "not slow"`，真实 socket 带 timeout 与清理）；
示例→`tests/examples`。每个行为至少：happy path + 每个错误分支 + 边界 + 资源清理。

```bash
bash .claude/scripts/test_gate.sh --unit
bash .claude/scripts/test_gate.sh --integration
```

成功判据：退出 0，passed/failed 计数可复述。失败 → 判定测试错 vs 代码错 →
修（与风格门共用 fix 预算）→ 重跑。同一用例连续 2 次失败 → 停。
深层问题 → 建议切 `/tinysoa-debug`。

## Step 5: Adversarial Review（仅 M/L；确定性门全绿后）

Spawn the `tinysoa-reviewer` agent with exactly:

```
scope: worktree --paths <本次改动的目录/文件>
REQ: <一句话需求>
AC: 1) <可勾稽项> 2) <...> 3) <...>
```

**必须给 `--paths`**（工作区常有多个未提交改动，不带范围的评审会审到无关代码）；
**必须给 AC**（评审用它逐项勾稽，缺失时先自己提炼并标 assumption）。它只回
REVIEW_HANDBACK（schema 见 handoff.md §B）；主上下文不装载 report 全文，需要细节时读
`report_path`。BLOCK → 修复全部 CRITICAL + 可行 WARNING → 重跑受影响的 style/tests
→ 重新评审。同一未决 CRITICAL 原样复现 → 停止并升级，不自动开第 3 轮。

## Step 6: Close

集成验证：L 级跑 `make ci`；改动涉及 `examples/` 时跑对应 `make -C examples smoke-*`
或 `tests/examples`；改动涉及 README/CLAUDE/skill 路径时跑
`bash .claude/scripts/check_docs.sh`。

报告按 workflow-contract §8 输出：feature / 文件创建·修改 / 设计决策 /
gates（名称·轮次·结果）/ stopping_reason / evidence / docs / 已知限制。

**偏差自问两题**（命中才写，正常零输出）：① 本次哪条规则缺失/错误/误报？
② 哪个阶段对本任务是浪费？→ 命中则 append 一行到 `.claude/evolution/deviations.jsonl`
（fields: date, skill "tinysoa-dev", phase, constraint_id, kind R1-R7, evidence,
suggestion）。
