# 交接契约（工程交接 / 评审回传 / 阻塞上报）

> 单一事实源：字段固定，带 round 防乒乓。阶段顺序、预算与停止原因见
> [workflow-contract.md](workflow-contract.md)。

## A. 工程交接（pr → dev）

```
## HANDOFF → /tinysoa-dev
- requirement_summary: <一段话>
- acceptance_criteria:          # 3–7 条可勾稽项，评审用它当 rubric
  1. <可测条件>
  2. <可测条件>
- component: <core|api|eventbus|runtime|spi|policies|obs|config|examples>
- files: <创建/修改文件清单>
- decisions: <来自共识的架构决策>
- critical_findings: <实现时必须吸收的约束（来自评审 CRITICAL/WARNING）>
- evidence: <已跑过的命令 + 关键结果（含失败）>
- estimate: <LOC/复杂度>
- round: <N>                    # 每次 pr→dev 交接 +1；>2 时禁止再链
- suggested_invocation: /tinysoa-dev -direct "<requirement_summary + 关键约束>"
```

规则：

1. pr 收尾时按此模板输出，不自由发挥字段名。
2. dev 开头检测 HANDOFF：命中则跳过需求/架构两阶段，直接进入实现；但必须把
   `critical_findings` 全部吸收为硬约束。`acceptance_criteria` 缺失时由 dev 从
   `requirement_summary` 提炼并标 `assumption`，不得跳过。
3. `round > 2`：不再自动继续，列出未决问题请用户拍板（防 pr→dev→pr 乒乓）。
4. 交接不携带整段对话；需要细节时让接收方读 `files` / `evidence` 指向的材料。

## B. 评审回传（tinysoa-reviewer → caller）

```
## REVIEW_HANDBACK
- decision: PASS | BLOCK
- score: <X.X>/3.0
- counts: critical=<n> warning=<n> info=<n>
- acceptance: met=<M>/<total>; unmet=[<AC 编号或摘要>]
- top_findings:
  1. [CRITICAL|WARNING|INFO][TS id] <file:line> — <一句话> — <证据>
  2. ...
- report_path: </tmp/...md>
- review_sha: <sha256>
- stopping_reason: DONE | BUDGET_EXHAUSTED | REPEATED_FAILURE | NEEDS_HUMAN
```

调用方规则：

1. 只把回传放进主上下文；报告全文在 `report_path`，需要细节时再读。
2. `decision: BLOCK` 时先修 CRITICAL 与可行 WARNING，再按 workflow-contract §3
   的评审预算决定是否开下一轮。
3. `stopping_reason: REPEATED_FAILURE`（同一未决 CRITICAL 复现）时禁止自动再开一轮，
   直接升级给人。

## C. 阻塞上报（任意 skill → 用户）

```
## BLOCKED
- stopping_reason: BUDGET_EXHAUSTED | REPEATED_FAILURE | NEEDS_HUMAN | BLOCKED
- what_was_tried: <轮次 + 每轮动作>
- blocker: <一句话，具体到文件/行/命令>
- evidence: <失败命令 + 关键输出>
- options: <1–3 个可选下一步及代价>
- requested_decision: <需要用户拍板的那一个问题>
```

不得用“继续尝试”代替结构化阻塞；预算耗尽后必须停下并上报。
