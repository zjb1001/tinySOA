# Workflow Contract（GEMINI.md 指导思想在本仓库的落地）

> 单一事实源：阶段顺序、循环预算、停止规则、交接契约与收尾字段以本文件为准。
> SKILL.md 只引用，不复制数字；规则正文在
> [tinysoa-constraints.md](tinysoa-constraints.md)（TS1–TS20），此处只引 ID。

## 1. 确定性边界

| 工作 | 执行者 |
|---|---|
| 格式/import/类型/空白/新增行扫描/快照 | 脚本（style_gate.sh、test_gate.sh、snapshot_diff.sh、check_skills.sh、check_docs.sh） |
| 单元/集成/示例测试 | pytest（`scripts/ci.sh` / `test_gate.sh`） |
| 需求、设计、根因、语义评审、教学 | 模型 |
| 提交、推送、删除、发布 | 人确认后执行 |

模型不得手写正则替代门禁，不得声称未执行的命令成功，不得在无证据时给出 PASS。
精确规则能写成代码的，就写进脚本，而不是写进 prompt。

## 2. 阶段顺序（便宜且确定的门先行）

`路由 → 需求/设计 → 实现 → 风格门 → 测试门 → 对抗评审 → 收尾`

- 任一确定性门 FAIL 未通过前，不进入语义评审（不评审不能通过测试的代码）。
- 每阶段的成功判据必须可测（§4），不接受“看起来更好”。
- S 级小改动按其 skill 的短路路径执行，不因“完整流程”加码。
- 独立步骤才并行（红/蓝两票、互不依赖的只读检索）；有依赖的步骤串行。

## 3. 循环预算与停止规则

停止原因固定为：`DONE`、`BUDGET_EXHAUSTED`、`REPEATED_FAILURE`、`NEEDS_HUMAN`、
`BLOCKED`。非 `DONE` 必须带结构化阻塞项上报（[handoff.md](handoff.md) §C）。

| 循环 | 上限 | 成功判据 | 重复失败规则 |
|---|---|---|---|
| 风格修复（dev） | 3 次 | style_gate 退出 0 | 同一 TS / 同一文件连续失败 2 次 → 停 |
| 测试修复（dev/test） | 3 次 | test_gate 退出 0；用例数与声明一致 | 同一用例连续失败 2 次 → 停 |
| 评审轮次（M/L） | 2 轮，保底 1 | 0 CRITICAL 且 WARNING < 3 | 上轮未决 CRITICAL 原样复现 → 停并升级 |
| 补丁修复（pr） | 每 finding 最多 3 次 | 该 finding 的验证命令通过 | 同一 finding 修 2 次仍失败 → 停 |
| 根因修复（debug） | 3 轮 | 最小复现通过 + 无回归 | 同一失败签名连续 2 轮 → 停 |
| pr⇄dev 交接 | round ≤ 2 | HANDOFF 字段完整 | round > 2 → 人拍板 |
| 方案会诊 | 2 轮 | 验收清单逐项勾稽 | 无新增未决项即停；否则人拍板 |

预算分池、不回流：风格与测试共用 fix 预算，评审预算独立；某阶段直接通过时跳过，
省下的预算不补偿给其他阶段。

运行期预算：真实 socket / 示例进程必须加 `timeout`；有副作用的命令（起进程、删产物）
先确认；单次任务长时间无实质进展（约 30 分钟量级）按 `BUDGET_EXHAUSTED` 上报，不无限等待。
工具与路径白名单由 `.claude/settings.json` 的 allow/deny 执行；越界动作先问用户。

## 4. 成功判据（每阶段必须可测）

| 阶段 | 判据 |
|---|---|
| 风格 | `style_gate.sh` 退出 0（无 Python 文件时为显式 no-op PASS） |
| 类型 | `mypy src/tinysoa` 退出 0（无输出即无错误） |
| 测试 | `test_gate.sh` 退出 0，passed/failed 计数可复述 |
| 评审 | 共识 0 CRITICAL 且 WARNING < 3 |
| CI | `make ci` 退出 0（发布/收尾用） |
| 文档 | `check_docs.sh` 退出 0（改动涉及 README/CLAUDE/skill 路径时） |
| 示例 | 改动涉及 `examples/` 时：`make -C examples smoke-...` 或对应 pytest 通过 |

## 5. 交接契约

- 工程交接（pr → dev）：[handoff.md](handoff.md) §A（HANDOFF）。
- 评审回传（reviewer → caller）：[handoff.md](handoff.md) §B（REVIEW_HANDBACK）。
  主上下文只保留回传；报告全文落盘，按需读取。
- 评审必须带验收标准（AC）：调用方未给时，从需求提炼 3–7 条可勾稽项并标 `assumption`。
- 交接不传递整段对话，只传结构化事实、证据与未决项。

## 6. 防作弊（测试与门禁）

- 新回归测试必须先在旧实现上失败；不可行时在报告中说明原因。
- 不得删除/弱化断言、增加 skip、放宽 marker 过滤来换取 PASS。
- 实现期间不得顺手修改 `.claude/scripts/*`、`.claude/references/tinysoa-constraints.md`、
  `.claude/evolution/config.yaml`、`pyproject.toml` 的 lint/类型配置；门禁变更是一次
  单独的、用户明确授权的任务。
- 通过后至少复跑一次关键用例识别 flaky；不稳定即视为未通过。
- “测试通过”必须附命令与结果行，不接受凭印象的结论。

## 7. 评测门本身要被评测

改任何门禁脚本前后运行 `bash .claude/scripts/gate_selftest.sh`：
已知坏输入必须 FAIL，已知好输入必须 PASS，空输入/错参必须退出 2 而非假 PASS。
新增一条检查，就同时新增一个 labeled fixture；否则视为未完成。

工作流本身也按“结果 + 轨迹”评估：

| 评测对象 | 方法 |
|---|---|
| 结果 | 每个 gate 的退出码 + acceptance 覆盖 |
| 轨迹 | 收尾报告里的 gates 顺序/轮次/stopping_reason 是否与 §3 一致 |
| 工具选择 | 用脚本门而非手写扫描；作用域命令是否带 `--paths` |
| 交接质量 | HANDOFF / REVIEW_HANDBACK 字段完整、AC 未被吞掉 |
| 稳定性 | 关键用例复跑；改动 skill/门禁后重放同类任务对比轮次与结果 |

## 8. 可观测性（收尾统一字段）

工程类 skill 的收尾报告至少包含：

```
gates: <name: PASS|FAIL (rounds)>, ...
stopping_reason: DONE | BUDGET_EXHAUSTED | REPEATED_FAILURE | NEEDS_HUMAN | BLOCKED
evidence: <验证命令 + 关键结果行>
files: <创建/修改清单>
```

不得写入 secret 或未脱敏敏感数据；不把整段对话塞进报告。

## 9. 记忆路由

| 内容 | 存放 |
|---|---|
| 仓库规则/约束/流程 | `tinysoa-constraints.md` / 本文件 / `CLAUDE.md`（单一事实源） |
| 规则缺口/误报/工具失效 | `.claude/evolution/deviations.jsonl`（一行一事件） |
| 跨会话用户偏好 | 用户级 agent memory（不在本仓库） |
| 本次运行的临时事实 | 收尾报告（不升级为长期记忆） |

同一事实只存一处。

## 10. 反模式（对应 GEMINI.md §17）

- 用巨大 prompt 代替流程：流程在本文件与各 SKILL.md，prompt 只留触发与约束引用。
- 模型给自己打分：评审必须在独立上下文（red / blue / reviewer）。
- 无预算、无停止规则的循环：见 §3。
- 不可测目标（“再优化一下”）：改为 §4 的判据。
- 评审者顺手修代码：评审只读，修复回调用方。
- 交接传整段对话：用 handoff.md 的结构化字段。
- 为过门修改测试/门禁：见 §6。
- 一次成功 demo 当作可靠性证明：见 §6 复跑与 §7 种子用例。
