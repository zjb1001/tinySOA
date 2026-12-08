# tinySOA Repository Map（skill / agent 共用的仓库事实）

> 单一事实源：教学、实验、开发 skill 引用本文件，不再各自复制路径。
> 仓库根即本目录；以下路径均相对仓库根。

## 包结构（`src/tinysoa/`）

| 子包 | 职责 | 关键文件 |
|---|---|---|
| `core/` | 领域模型、`ServiceStatus` FSM、错误层级 | `model.py`, `errors.py` |
| `api/` | 公共 ABC 契约 | `service_api.py`（Registry/Invoker）, `event_api.py`（Publisher/Subscriber） |
| `eventbus/` | `EventBus` ABC + 协议栈实现 | `bus.py`（ABC/Topology）, `memory.py`, `tcp.py`, `broker.py`, `stream.py`, `message.py`, `topic.py`, `someip.py`, `someip_method.py`, `someip_service.py` |
| `runtime/` | 容器、生命周期、依赖、代理、控制面事件 | `container.py`, `lifecycle.py`, `dependency.py`, `coordinator.py`, `proxy.py`, `internal_events.py` |
| `spi/` | 拦截器 / 插件（横切） | `interceptor.py`, `plugin.py` |
| `policies/` | 弹性策略 | `retry.py`, `timeout.py`, `circuit_breaker.py` |
| `obs/` | 可观测性 | `metrics.py`, `tracing.py` |
| `config/` | 配置 schema / loader / factory / bindings | `schema.py`, `loader.py`, `factory.py`, `bindings.py` |

依赖方向：`core/` 是根，不反向依赖其他子包；`api/` 只依赖 `core/`；协议栈实现
（`eventbus/someip*.py`、`tcp.py`）实现 `EventBus`，不得把栈细节渗入 ABC。

## 关键契约事实

- **ServiceStatus**：`INIT → REGISTERED → RUNNING ⇄ STOPPED → TERMINATED`；
  只经 `Service.transition()`；非法跳转抛 `StateError`。
- **EventBus ABC**（`eventbus/bus.py`）：`publish` / `subscribe` / `unsubscribe` /
  `get_subscribers_count` 四个抽象方法；`topology` 声明 `LOCAL/BROKER/PEER`；
  `ManagedEventBus` 追加 async `start/stop`。
- **三种拓扑**：`InMemoryEventBus`（LOCAL）、`BrokerEventBus` + `TCPMessageStream`
  （BROKER，`TCPEventBus` 组合）、`SomeIPEventBus`（PEER，基于 pysomeip）。
- **应用门面**：`bus.publisher(topic)` / `bus.subscriber(topic)`；
  `SomeIPService` 统一 publisher/subscriber/method。
- **SOME/IP method**：`SomeIPMethodInvoker` + `SomeIPMethodDispatcher`；
  `SomeIPServiceInstance` 共享 `(service_id, instance_id)` 与 SD Offer。
- **运行时**：`Container`、`LifecycleManager`（同步/异步启停、依赖排序）、
  `DependencyResolver`、`DependencyCoordinator`、`ServiceProxy`、
  `InternalEventDispatcher`（控制面事件，不进业务 EventBus）。

## 测试布局（`tests/`）

| 目录 | 内容 | 门禁 |
|---|---|---|
| `tests/unit/` | 快速、无网络、无副作用 | 默认阻断门（`test_gate.sh`） |
| `tests/integration/` | 多组件、loopback、无外部进程 | 阻断门（`-m "not slow"`） |
| `tests/examples/` | 示例 smoke / loopback | 可选 |
| `tests/system/` | 外部进程 / 真拓扑 | 手工或 `slow` |

marker：`unit` / `integration` / `slow` / `network` / `someip_loopback`。

## 示例（`examples/`）

`local_*`（InMemory）、`tcp_*`（broker）、`someip_*`（peer）；每个目录自带 Makefile
（`help`/`run`/`start`/`stop`/`smoke`/`tmux`/`clean`），并在 `examples/Makefile` 注册。
统一运行方式：

```bash
PYTHONPATH=.:src:third_party/pysomeip/src python -m examples.<name>.<module>
make -C examples help
```

## 应用案例（`app/`）

TinyMart 订单流程（`app/services/`）把框架当应用 SDK 使用：
`app/common/runtime.py` 负责组合 `Container`/`LifecycleManager`/`EventBus`/
`ServiceProxy`/拦截器；`app/main.py` 是 CLI（`python -m app.main`）。
`app/common/invoker.py` 是框架缺失的进程内 `ServiceInvoker` 适配层。
端到端测试在 `tests/integration/test_app_order_flow.py`；
DX 评估与已知缺口见 `app/README.md`。

## 设计文档

`design/00-revision-summary.md` … `design/10-control-plane-governance.md`、
`design/implementation-gap.md`；服务架构说明见 `docs/someip-service-architecture.md`。

## 运行环境

```bash
# 测试（pyproject 已配置 pythonpath，无需手工 PYTHONPATH）
.venv/bin/python -m pytest tests/unit -q
.venv/bin/python -m pytest tests/ -q

# 质量门
.venv/bin/python -m ruff check src tests examples
.venv/bin/python -m black --check src tests examples
.venv/bin/python -m mypy --show-error-codes src/tinysoa

# 根目录 Makefile
make ci / make test / make lint / make typecheck / make smoke
```
