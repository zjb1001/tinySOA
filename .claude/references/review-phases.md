# Review Phases（pr / review 共用的收集与影响评估）

> 单一事实源：tinysoa-pr 与 tinysoa-review 的前置两阶段都读本文件执行，不复述。
> 仓库根即本目录，所有路径相对仓库根。

## Phase A: Collect Changes

```bash
# 工作区改动（评审优先用快照，含未跟踪文件；review 用 --all-files）
bash .claude/scripts/snapshot_diff.sh --all-files > /tmp/review.patch
git diff HEAD --stat
git log --oneline -5
# commit 范围 <RANGE>（pr 模式）
git diff <RANGE> --stat
git log <RANGE> --format='%B---'
# patch 文件
git apply --check <PATCH_FILE> && git apply --stat <PATCH_FILE>
```

**产出 PATCH_CONTEXT**：标题/作者/body/基线、改动文件清单、commit 数、一句话摘要。
记录完整 diff（快照路径 + sha256）供后续阶段使用。

## Phase B: Impact Assessment

文件模式 → 子系统/风险映射：

| 文件模式 | 子系统 | 风险 |
|---|---|---|
| `src/tinysoa/core/` | 领域模型 / `ServiceStatus` FSM / 错误层级 | HIGH |
| `src/tinysoa/api/` | 公共 ABC 契约（Registry/Invoker/Publisher/Subscriber） | HIGH |
| `src/tinysoa/eventbus/bus.py` | `EventBus` ABC（协议栈接入缝） | HIGH |
| `src/tinysoa/eventbus/someip*.py` | SOME/IP 协议栈（pysomeip） | HIGH |
| `src/tinysoa/eventbus/tcp.py`、`broker.py`、`stream.py` | TCP broker / 传输 | MEDIUM |
| `src/tinysoa/eventbus/message.py`、`topic.py` | 消息形状 / topic 匹配 | MEDIUM |
| `src/tinysoa/runtime/` | Container / Lifecycle / 依赖 / 代理 | HIGH |
| `src/tinysoa/spi/` | Interceptor / Plugin（横切） | MEDIUM |
| `src/tinysoa/policies/` | Retry / Timeout / CircuitBreaker | MEDIUM |
| `src/tinysoa/obs/` | Metrics / Tracing | LOW |
| `src/tinysoa/config/` | ConfigLoader / Config | MEDIUM |
| `examples/` | 示例（含 Makefile/tmux 约定） | LOW |
| `tests/` | pytest 套件 | LOW |
| `.claude/` | agent 工作流 / 门禁 | MEDIUM（门禁脚本变更需用户授权） |

跨包影响检查（改动公共契约/领域模型时必做）：

```bash
for f in $(git diff --name-only HEAD -- 'src/tinysoa/**/*.py'); do
    mod=$(echo "$f" | sed 's|src/tinysoa/||; s|/__init__.py||; s|\.py||; s|/|.|g')
    echo "=== tinysoa.$mod imported by: ==="
    grep -rn "from tinysoa\.$mod import\|import tinysoa\.$mod" src tests examples | wc -l
done
grep -rn "from tinysoa.core\|from tinysoa.eventbus.bus import" src | wc -l
```

另查：`EventBus` ABC 变更影响全部协议栈（InMemory/TCP/SomeIP）；`core/model.py` 的
FSM/错误层级变更波及 `runtime/`、`api/`、`eventbus/`；`config/schema.py` 变更影响所有
配置驱动示例。

**产出 IMPACT_ASSESSMENT**：受影响子系统、跨包依赖、公共 API 变化、爆炸半径
（消费者数/协议栈/示例）、总体风险（HIGH/MEDIUM/LOW）。
