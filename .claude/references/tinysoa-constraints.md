# tinySOA 约束单一事实源（delta-only）

> 唯一规则源。skill / agent 正文只允许引用 ID，**出现规则原文 = 回归 bug**
> （`bash .claude/scripts/check_skills.sh` 断言）。权威执行者：
> `pyproject.toml`（ruff/black/mypy 配置）、`scripts/ci.sh`、`.claude/scripts/style_gate.sh`。
>
> 机器项只写映射，不写正文；LLM 判断项正文 ≤3 行。
> ID 追加式，永不重排；语义变更 = 新 ID + 旧 ID 标 `deprecated`。

## 机器强制项（由 style_gate.sh / ci.sh 执行）

| ID | 规则名 | enforced-by |
|----|--------|-------------|
| TS1 | 格式化与 import 排序（4 空格、black、ruff I） | `ruff check` + `black --check`（新文件阻断，存量文件告警） |
| TS2 | 公共源码类型检查 | `mypy --show-error-codes src/tinysoa` |
| TS3 | 空白卫生：无 tab、无行尾空白、EOF 换行 | ruff W191/W291/W292/W293 + 新增行补充扫描 |
| TS4 | 新模块含 `from __future__ import annotations` | style_gate 新增行 grep（`__init__.py` 豁免） |
| TS5 | 禁止裸 `except:` | style_gate 新增行 grep |
| TS6 | 测试只用 pytest，不用 `unittest.TestCase` | style_gate 新增行 grep |
| TS7 | async 路径禁止 `time.sleep(` | style_gate 新增行 grep |
| TS8 | `EventBus` 实现覆写全部 4 个抽象方法 | style_gate 类声明 + 方法名扫描 |
| TS9 | 新示例目录含 Makefile 并在 `examples/Makefile` 注册 | style_gate 新增目录扫描 |
| TS10 | 文档/skill 不出现陈旧 `tinySOA/` 路径前缀；被引用本地文件存在 | `check_docs.sh` + `check_skills.sh` |

## LLM 判断项（机器难查，评审/实现时执行）

- **TS11 状态机**：`ServiceStatus` 只能经 `Service.transition()` 迁移（`INIT → REGISTERED →
  RUNNING ⇄ STOPPED → TERMINATED`）；非法跳转抛 `StateError`，禁止直接改 `status`。
- **TS12 async 资源**：async 路径无阻塞 I/O；`asyncio.CancelledError` 必须重抛；
  `create_task` 结果被持有；传输/任务/订阅在**所有**路径（含异常与取消）关闭。
- **TS13 契约优先**：新公共契约用 `abc.ABC` + `@abstractmethod`；实现显式继承契约；
  协议栈细节不得渗入 `EventBus` ABC。
- **TS14 拦截器顺序**：`priority` 数字越小越先执行；链必须按序调用，错误沿链传播。
- **TS15 topic 语义**：publish 与 subscribe 使用同一 matcher；topic ↔ SOME/IP eventgroup
  映射双向一致。
- **TS16 错误类型**：框架级失败用 `core/errors.py`（`TinySOAError` 子类），不用裸
  `ValueError`/`RuntimeError` 代替其语义。
- **TS17 SOME/IP 栈（仅 `eventbus/someip*.py`）**：线字段大端（`>`/`!`）；`session_id`
  请求分配、响应回显；SD 走 multicast、method/event 走 unicast；复用 `someip.*`，不重写协议。
- **TS18 配置**：`ConfigLoader` 合并优先级固定（dict < 文件 < 环境）；`Config` schema 校验；
  新键必须在 `config/schema.py` 有默认值与校验。
- **TS19 测试**：pytest + pytest-asyncio；按 `tests/unit|integration|examples|system` 放置；
  使用 `unit/integration/slow/network/someip_loopback` marker；真实 socket 必须带超时与清理。
- **TS20 示例**：`examples/<name>/` 可通过 `PYTHONPATH=.:src:third_party/pysomeip/src` 运行；
  优雅停机；每个示例目录有 Makefile（含 `help`/`tmux`）并在 `examples/Makefile` 注册。

## 机械/LLM 边界说明

TS3–TS9 的 grep 只覆盖**低误报子集**（新增行/新增文件），存量问题不阻断；
正文保留的是宽口径判断（例如 `except Exception` 是否吞掉 `CancelledError`、资源是否全路径
释放）。两层是子集关系，非冲突。

## ID 纪律

追加式，永不重排；**语义变更 = 新 ID + 旧 ID 标 `deprecated`**（防语义漂移）。
