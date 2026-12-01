# tinySOA 工作副本 — 工程约定

tinySOA 是一个轻量服务架构（SOA）框架；`someip`（pysomeip）是它支持的**协议栈之一**，
与 `InMemoryEventBus`、TCP broker 并列。源码在 `src/tinysoa/`，设计文档在 `design/`。

本文件是**环境与命令速查 + skill 地图**。规则正文只有两处：
[.claude/references/tinysoa-constraints.md](.claude/references/tinysoa-constraints.md)
（TS1–TS20，唯一约束源）与
[.claude/references/workflow-contract.md](.claude/references/workflow-contract.md)
（阶段顺序、预算、停止规则、交接/收尾字段）。skill 只引用 ID，不复制规则正文。
仓库布局见 [.claude/references/repo-map.md](.claude/references/repo-map.md)。
GEMINI.md 是 agent 架构方法论（流程/循环/评审/评测）的背景材料，不代替上述事实源。

## 环境事实

- 仓库根即本目录；所有路径相对仓库根（**不要再写仓库名前缀**）。
- Python 经 `.venv` 管理；`pyproject.toml` 已配置
  `pythonpath = [".", "src", "third_party/pysomeip/src"]`，pytest 无需手工 `PYTHONPATH`。
- `third_party/pysomeip` 是 git submodule；首次克隆需
  `git submodule update --init --recursive`。
- SKILL.md / 脚本内禁止硬编码绝对路径；定位仓库根用 `git rev-parse --show-toplevel`。

## 命令速查

```bash
# 测试门（默认快速单元；集成/全量显式）
bash .claude/scripts/test_gate.sh --unit
bash .claude/scripts/test_gate.sh --integration
bash .claude/scripts/test_gate.sh --all

# 风格/约束门（工作区、范围或冻结 patch）
bash .claude/scripts/style_gate.sh --paths src/tinysoa/eventbus
bash .claude/scripts/style_gate.sh <base>..<head>
bash .claude/scripts/style_gate.sh /tmp/review.patch

# 门禁自测 / 工作流治理 / 文档一致性
bash .claude/scripts/gate_selftest.sh
bash .claude/scripts/check_skills.sh
bash .claude/scripts/check_docs.sh

# 完整本地 CI（收尾/发布用）
make ci                  # pytest + ruff + black + mypy（全部阻断）
make ci-advisory         # 质量检查仅告警
make smoke               # examples 稳定冒烟组

# 跑示例
PYTHONPATH=.:src:third_party/pysomeip/src python -m examples.local_echo_service.app --help
make -C examples help
```

调试/探查：pytest traceback；`python -c` 最小探针；`asyncio.run(..., debug=True)`；
SOME/IP 问题才用 `tcpdump -i lo 'udp port 30490'`。深层排查走 `/tinysoa-debug`。

## Skill 地图

| Skill | 用途 | 何时用 |
|---|---|---|
| `/tinysoa-dev` | 开发编排（S/M/L 路由） | 新功能/改动的完整闭环 |
| `/tinysoa-review` | 红蓝对抗评审 | review 改动/diff/patch |
| `/tinysoa-style` | 风格门（style_gate.sh） | 只查/修风格 |
| `/tinysoa-test` | pytest 测试 | 写/跑测试 |
| `/tinysoa-debug` | 根因优先调试 | 任何 tinySOA 问题诊断 |
| `/tinysoa-pr` | 补丁评审 + 修复 + HANDOFF | 准备提交/评审 PR |
| `/tinysoa-teach` / `/tinysoa-lab` | 教学 / 动手实验 | 学习；实验与验证 |

通用任务（非 tinySOA 专属）优先用内置 skill：`code-review`（一般代码评审）、
`systematic-debugging`（一般调试）。tinySOA 专属场景才用本表。

## 门禁与防作弊

- 阶段顺序固定：**风格 → 测试 → 对抗评审**；确定性门未过不进入语义评审。
- 实现期间不得为过门修改 `.claude/scripts/*`、`tinysoa-constraints.md`、
  `pyproject.toml` 的 lint/test 配置、`evolution/config.yaml`；这类变更需用户单独授权
  （workflow-contract §6）。
- 新回归测试必须先在旧实现上失败；不得删除/弱化断言、增加 skip 换取 PASS。
- 改任何门禁脚本前后运行 `gate_selftest.sh`；新增检查必须新增 labeled fixture。

## 演化回路

`.claude/evolution/`：偏差记录 → `/skill-evolution` 消费（suggest-only）。
**任何会话**遇到规则缺口/工具失效/误报，都可 append 一行 JSONL 到
`.claude/evolution/deviations.jsonl`（fields: date / skill / phase / constraint_id /
kind R1-R7 / evidence / suggestion）。新增 ≥3 条或每周跑一次 `/skill-evolution`。
