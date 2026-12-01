# Skill Evolution Tracker（滚动索引）

> 由 /skill-evolution 依据 `.claude/evolution/deviations.jsonl` + `config.yaml` 更新；
> policy=suggest-only。「落点」= 修复该条记录的文件/位置，便于回归时核对是否仍有效。
>
> 偏差由各 skill 收尾时追加一行 JSONL（fields: date / skill / phase / constraint_id /
> kind R1-R7 / evidence / suggestion）。正常通过零输出。

## 状态

| 日期 | Skill | 类别 | 摘要 | 状态 | 落点 |
|------|-------|------|------|------|------|
| 2026-12-01 | tinysoa-* | R5 | skill 路径仍写作 `tinySOA/src/...`（仓库根就是 tinySOA），且缺少确定性门禁脚本/agents/evolution 回路 | confirmed | `.claude/` 重构：references + scripts + agents + evolution，路径全部改为仓库根相对 |
| 2026-12-01 | tinysoa-style | R6 | style skill 声称"项目未配置 linter"，但 `pyproject.toml` 已有 ruff/mypy 配置 | confirmed | `tinysoa-style` 改为调用 `style_gate.sh` |

## changelog（人工确认后记录）

- 2026-12-01: 借鉴 zephyr `.claude` 的单一事实源 + 确定性门 + 红蓝 agent + 演化回路，
  重构 tinySOA skill 体系；新增 `GEMINI.md`、`CLAUDE.md`、`references/`、`scripts/`、
  `agents/`、`evolution/`；修复全部陈旧 `tinySOA/` 路径。
