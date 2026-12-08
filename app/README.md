# TinyMart — tinySOA 端到端应用案例

这个目录不是新的框架代码，而是**把 tinySOA 当成应用 SDK 来用**的一个完整案例：
一个单进程订单流程，覆盖声明式服务、生命周期、事件总线、拦截器、弹性策略、
配置和观测，并在最后给出一份从开发者视角出发的 DX（Developer Experience）评估。

> 场景：用户下单 → 库存预留 → 支付扣款 → 发布结果事件 → 通知服务消费事件。
> 支付失败时，订单服务会补偿释放库存；库存不足是**业务结果**，不是异常。

## 快速开始

从仓库根目录：

```bash
# 默认 3 单（InMemoryEventBus，无网络、无后台进程）
make -C app run

# 三个可复现的故障场景
make -C app demo-retry                   # 瞬时支付失败 -> retry 成功
make -C app demo-timeout                 # 支付超时 -> 补偿库存
make -C app demo-reject                  # 库存不足 -> 业务拒绝

# 只校验配置并打印 JSON 计划（不启动服务）
make -C app dry-run

# 跑案例测试
make -C app test

# 配置切换 InMemory -> TCP broker（app 自动启停 broker）
make -C app test-bus-switch

# 本地快速验收：lint + test + 一次运行
make -C app validate

# 直接运行（等价于 make run）
PYTHONPATH=.:src:third_party/pysomeip/src \
  .venv/bin/python -m app.main --orders 3
```

正常输出示例（节选）：

```text
=== TinyMart on tinySOA (bus=inmemory) ===
[order-001] confirmed  SKU-COFFEE x1  total=1299  tx=tx-order-001
[order-002] confirmed  SKU-COFFEE x1  total=1299  tx=tx-order-002
--- summary ---
orders        : 2 confirmed / 0 rejected
inventory     : {'SKU-COFFEE': 3, 'SKU-TEA': 2}
notifications : 2
payment       : 2 attempt(s), 2 charge(s)
metrics       : 9 series
tracing       : 6 trace(s), 6 span(s)
health        : {'InventoryService': 'healthy', ...}
control-plane : 6 event(s)
audit         : 12 line(s)
```

## 验证定位

本案例是 tinySOA 的**开发者旅程验收夹具**，不是框架示例/产品：只使用公共 API，
不修改 `src/tinysoa/`。可用 `make -C app validate` 做本地快速验收；每个 app tag
记录对应的框架基线、测试结果、胶水 LOC 与已知缺口。完整的验证矩阵、tag 策略和
失败分类见 [VALIDATION.md](VALIDATION.md)。

## 目录

| 路径 | 作用 | 用到的框架能力 |
|---|---|---|
| `main.py` | CLI、场景执行、汇总输出 | `ConfigLoader`、`asyncio.run` |
| `common/runtime.py` | 应用组合根 | `Container`、`LifecycleManager`、`start_services`、`InternalEventDispatcher`、`HealthMonitor`、`create_event_bus`、`LocalServiceRegistry`、`ServiceProxy.for_local` |
| `common/broker.py` | 配置驱动启动内置 TCP broker（仅验证用） | `TCPEventBusBroker` |
| `common/interceptors.py` | 自定义 `AuditInterceptor` + 委托框架注册表按配置建链 | `Interceptor`、`InterceptorRegistry`、`MetricsInterceptor`、`TracingInterceptor` |
| `common/settings.py` | 类型化 `Config.custom`、总线工厂参数 | `EventBusConfig`、`TopicBinding` |
| `services/inventory.py` | 库存预留/释放，业务拒绝返回结果 | `@Service`、`@rpc` |
| `services/payment.py` | 支付扣款，可注入瞬时失败/延迟 | `@Service`、`@rpc` |
| `services/orders.py` | 订单编排 + 补偿 + 发事件 | `ServiceProxy`、`ServiceDependency`、EventBus 门面 |
| `services/notification.py` | 纯事件订阅者 | `bus.subscriber()` 门面 |
| `client/order_client.py` | 客户端代理 | `ServiceProxy`、`ServiceProxyConfig` |
| `config/app.json` | 默认配置（InMemory） | `Config` schema + `custom` |
| `config/app.tcp.json` | TCP broker 配置样例（app 自动启 broker） | `custom.eventbus` |
| `scripts/test_bus_switch.sh` | 配置切换 InMemory -> TCP 的 bash 验证 | app CLI + broker |
| [../tests/integration/test_app_order_flow.py](../tests/integration/test_app_order_flow.py) | 19 个端到端测试 | pytest / pytest-asyncio |

规模（含 docstring 与注释）：

```text
app/ Python 代码       16 个文件 / 1667 行
  ├─ 业务服务 4 个     457 行
  ├─ 运行时组合        488 行（含 53 行 broker 验证 helper）
  ├─ CLI + 配置/工具   约 722 行
  └─ 进程内 invoker    0 行（已改用框架 LocalServiceInvoker）
案例测试               571 行（integration 534 + config 37）
```

## 代码地图：五步走

### 1. 用 `@Service` / `@rpc` 声明业务服务

业务类不继承框架基类，也不 import 传输栈：

```python
# services/inventory.py
@Service(service_id=0x2001, name="InventoryService", version=(1, 0))
class InventoryService:
    @rpc(method_id=0x0001)
    async def reserve(self, order_id: str, sku: str, quantity: int) -> dict:
        ...
```

`OrderService` 用 `ServiceDependency` 声明对库存和支付的依赖
（[services/orders.py](services/orders.py)）。

### 2. 在组合根里启动服务

[common/runtime.py](common/runtime.py) 的 `AppRuntime.start()` 按顺序做：

1. `create_event_bus(event_bus_config_from(config))` + `await bus.start()`；
2. 建 `Container`、`InternalEventDispatcher`、`LifecycleManager(strict_dependencies=True)`；
3. 建服务实例、`LocalServiceRegistry`、两个 `ServiceProxy.for_local`；
4. 注册 `bus.publisher()` / `bus.subscriber()` 门面；
5. 用 `start_services(...)` 按依赖顺序启动 `inventory / payment / notification / order`；
6. `HealthMonitor.check_once()` 采集健康事实。

`stop()` 逆序调用 `ServiceClass.stop(lifecycle=...)`，再注销门面、停 bus。

### 3. 用 `ServiceProxy` 组合弹性调用

`OrderService` 只依赖两个代理，不关心 retry/timeout/breaker 的拼装：

```python
# services/orders.py
reservation = (await self._inventory.call("reserve", {...})).payload
charge = (await self._payment.call("charge", {...})).payload
```

代理配置在 [common/runtime.py](common/runtime.py) 的 `_proxy_config()`：
外层订单超时取 `max(client.timeout_ms, inner * attempts + 100ms)`；支付代理
`max_attempts = client.retries + 1`，只对 `TransientPaymentError` 重试
（`charge` 非幂等，timeout 不重试）；内层支付超时默认从外层预算推导
（`client.timeout_ms / (attempts + 2)`），保证内层先超时并完成补偿。
订单外层客户端 `max_attempts=1`，避免非幂等调用被整体重放。

### 4. 用 EventBus 门面发布/订阅

`OrderService` 通过注入的 `emit(topic, payload)` 发布结果；runtime 内部用已注册的
`TopicPublisher`：

```python
publisher = bus.publisher("order.confirmed")
await bus.register(publisher)
await publisher.publish(payload)
```

`NotificationService` 的两个 handler 通过 `bus.subscriber(topic, handler)` 注册，
服务本身不持有 bus（[services/notification.py](services/notification.py)）。

### 5. 配置与观测

`ConfigLoader` 优先级：**默认值 < 文件 < 环境变量 < 代码 override**。

```bash
TINYSOA_CLIENT_TIMEOUT_MS=100 \
  .venv/bin/python -m app.main --orders 1 --log-level debug

# CLI 参数会覆盖文件/环境
.venv/bin/python -m app.main --orders 1 \
  --payment-failures 2 --payment-latency-ms 0
```

`summary` 汇总了 metrics（调用数与耗时；超时取消不进入 error 计数，见摩擦点 15）、
tracing（trace/span 数）、audit 行、健康事实和控制面事件。`--json` 输出机器可读版本。

## 配置说明

`app/config/app.json` 使用现有 `Config` schema：

| 字段 | 作用 | 备注 |
|---|---|---|
| `runtime.enable_health_check` | 启动后是否 `check_once()` | 默认 true |
| `logging.level/output` | 日志级别与目标 | `--json` 时强制 stderr |
| `observability.enable_metrics/enable_tracing` | 是否启用对应拦截器 | tracing=true 时 schema 要求 `tracing_endpoint` |
| `client.timeout_ms/retries` | 代理超时/重试 | `retries` 只用于支付代理；外层订单超时可能因补偿预算而放大 |
| `interceptors[]` | 拦截器类型与 priority | 框架注册表支持 `auth` / `logging` / `metrics` / `rate_limit` / `tracing`（`rate_limit` 选项：`rate` tokens/s、`burst`、`per_method`）；应用额外支持 `audit` |
| `custom.catalog` | SKU 价格与库存 | 应用侧校验 |
| `custom.payment` | 故障注入 | `fail_first_attempts` / `latency_ms` / `timeout_ms`（可选；默认由 `client.timeout_ms` 与 retries 推导内层超时） |
| `custom.eventbus` | 传输选择 | `kind` + `options` + `bindings`（SOME/IP）；`auto_start_broker` 仅验证用 |

**嵌套 custom 键可由环境变量覆盖**：`TINYSOA_CUSTOM_PAYMENT__TIMEOUT_MS` 会映射到
`custom.payment.timeout_ms`（`__` 分层，值 JSON-first；env 路径会小写化，文件 key
需使用小写/下划线形式才能被覆盖）；CLI override 仍在 env 之后应用，因此
`--payment-*` 优先。已知整数字段与 custom 的 `0/1` 保持整数，不再被误解析为 bool。

> 注意：本案例 `app.json` 的 `custom.catalog` key 使用大写/连字符（如 `SKU-COFFEE`），
> env 路径会小写化，无法覆盖这些 key；请通过配置文件或 CLI 修改 catalog。

切换传输只改配置，业务服务代码不变：

```bash
# InMemory（默认，单进程）
make -C app run

# TCP broker：app 读取 app.tcp.json，自己启动/停止 broker（仅验证用）
make -C app test-bus-switch
.venv/bin/python -m app.main --config app/config/app.tcp.json --orders 2

# SOME/IP：需要 custom.eventbus.bindings（service/instance/eventgroup/event id）
# 以及多进程对端；本案例只验证工厂选择，不内置 SD 对端。
```

`app/config/app.tcp.json` 与 `app/config/app.json` 只差 `custom.eventbus`：
`kind=tcp`、`options`、`auto_start_broker=true`。broker 由 app 侧验证 helper 启停，
生产环境应使用外部 `TCPEventBusBroker`。

## 测试

```bash
make -C app test
make -C app test-bus-switch
bash .claude/scripts/test_gate.sh --paths tests/integration/test_app_order_flow.py
bash .claude/scripts/test_gate.sh --integration
```

覆盖范围：

1. 正常确认单：库存扣减、支付、通知、metrics/tracing/audit/health、summary 可 JSON 化。
2. 瞬时支付失败：2 次失败 + 2 次重试 → 第 3 次成功。
3. 库存不足：返回 rejected、不调用支付、库存不变。
4. 重复 order_id：库存只扣一次，第二次 rejected。
5. 支付返回业务拒绝（0 元）：补偿库存、不确认订单。
6. 支付耗尽：补偿释放库存、返回 rejected。
7. 支付超时（默认推导内层超时）：补偿库存。
8. 外层取消：`asyncio.wait_for` 取消订单调用后仍通过 `finally` 释放库存。
9. 基础设施故障：未知异常补偿后向上传播，不被伪装成业务拒绝。
10. 依赖门禁：库存未 RUNNING 时启动订单服务抛 `DependencyError`。
11. 控制面：`SERVICE_READY` / `SERVICE_STOPPED` 的启动/停止顺序。
12. 运行时重启：`start → stop → start → stop` 后服务均为 STOPPED。
13. 配置优先级：文件 < 环境变量 < override。
14. 总线工厂：嵌套 `custom.eventbus.kind=tcp` → `TCPEventBus`（只构造、不连接）。
15. 拦截器选择：按配置禁用 tracing 后不再产生 trace。
16. CLI dry-run：同步输出合法 JSON。
17. CLI dry-run 构造性检查：无 binding 的 SOME/IP 配置返回 2。
18. 取消 `stop()` 后仍可重试清理，最终服务均为 STOPPED。
19. 非 dry-run 的配置构造错误（如无 binding 的 SOME/IP）返回 2。

> 测试使用默认 function 级事件循环；声明式锁已 loop-safe。descriptor 仍是类级全局，
> 不要在同一个进程里并发跑多个案例实例。

## DX 评分卡

| 维度 | 分数 | 易用点 | 摩擦点 |
|---|---:|---|---|
| 服务定义 | 5/5 | `@Service` / `@rpc` 业务类零继承、零传输 import | 设计文档里的 `idempotent=True` 尚未实现 |
| 生命周期 | 4/5 | 依赖门禁、控制面 READY/STOPPED 事件完整；批量 `start_services` 已用 | `astart_all()` 仍不跑声明式 hooks；实例复用语义待补 |
| 通信 | 5/5 | `publisher/subscriber` 门面清晰；换传输只改配置 | `@Service(events=...)` 与 bus topic 是两套命名空间 |
| 弹性 | 4/5 | 一个 `ServiceProxyConfig` 组合 retry/timeout/breaker/interceptor | RetryError 包住原始异常；breaker 在 retry 内层且跨订单累积 |
| 配置 | 4/5 | 文件/环境/override 优先级直观；`eventbus` 段与嵌套 `custom.*` env 已落地 | 版本/灰度/热更新待补 |
| 观测 | 3/5 | metrics/tracing 拦截器开箱即用 | 无 exporter；trace 不跨本地 proxy 自动传播 |
| 测试友好 | 3/5 | `ServiceProxy` + 拦截器可直接测；本地 invoker 已内置 | 声明式描述符仍是类级全局 |
| 文档一致性 | 2/5 | design/ 提供目标形态 | 多处示例 API 与当前实现不一致 |
| **总体** | **3.7/5** | 业务代码约 460 行 | 胶水/适配约 490 行（runtime + broker 验证 helper）；其余为 CLI/配置/工具 |

**框架改动需求：0。** app 只使用公共 API；本地执行等框架能力由框架分支提供，
本期没有在 app 侧修改 `src/tinysoa/`。

## 具体摩擦点（带证据）

| # | 发现 | 证据 | 本案例的绕法 |
|---|---|---|---|
| 1 | ~~没有生产级进程内 `ServiceInvoker`~~ ✅ 已解决 | `src/tinysoa/runtime/local_invoker.py`；`ServiceProxy.for_local` | v0.2.0 删除 `app/common/invoker.py`，胶水减少 106 行 |
| 2 | `astart_all()` / `astop_all()` 不触发声明式 hooks | `src/tinysoa/runtime/lifecycle.py:261-273` 只调用 `astart_service` | 已改用框架 `start_services/stop_services`（依赖序 + hooks + 回滚）；`astart_all` 保持旧语义 |
| 3 | `@Service(events=...)` 与 EventBus topic 无映射 | `src/tinysoa/declarative.py` 只把 `Event` 放进描述符 | 应用自建 `ORDER_*_TOPIC` 常量 |
| 4 | ~~`Config` schema 无 `eventbus` 段~~ ✅ 已解决 | `Config.eventbus` + `create_event_bus_from_config` | 直接使用 `eventbus` 段；`custom.eventbus` 仅作过渡 |
| 5 | ~~环境变量只能覆盖扁平 `custom.<key>`~~ ✅ 已解决 | `TINYSOA_CUSTOM_PAYMENT__TIMEOUT_MS` → `custom.payment.timeout_ms` | 嵌套 env 已可用；override 仍在 env 之后应用 |
| 6 | ~~`ConfigLoader` 把 `"0"/"1"` 先转布尔~~ ✅ 已解决（已知整数字段与 custom） | `_ENV_INT_FIELDS` + custom JSON-first | 整数设置不再被转成 bool |
| 7 | ~~`RetryPolicy` 对非重试异常也抛 `RetryError`~~ ✅ 已修复 | `src/tinysoa/policies/retry.py`：不可重试异常原样抛出 | `_classify_failure()` 仍处理可重试耗尽后的 `RetryError` |
| 8 | Timeout 是 `tinysoa.policies.timeout.TimeoutError`，不是内建 | `src/tinysoa/policies/timeout.py:7` | 别名用于分类；非幂等 `charge` 不把 timeout 加入 `retry_on` |
| 9 | CircuitBreaker 在 retry 循环内层，且跨订单累积 | `src/tinysoa/runtime/proxy.py` + `policies/circuit_breaker.py` | 业务拒绝返回 dict；阈值 `max(10, max_attempts+1)`；连续失败多单后按设计打开 |
| 10 | 声明式描述符仍是类级全局，`instance` 在 stop 后保留 | `src/tinysoa/declarative.py` 的类级 metadata | 框架已提供 loop-safe 锁 + `reset()`；app 每次注入新实例，测试不再固定 module loop |
| 11 | Metrics 只有收集器；trace 不跨本地 proxy 传播 | `src/tinysoa/obs/metrics.py`、`obs/tracing.py` | summary 手工汇总；每个 proxy 一个 trace |
| 12 | `make ci` 只 lint `src tests examples` | `scripts/ci.sh` | app 用 `make -C app lint`（ruff + black）单独检查 |
| 13 | 设计文档示例与实现漂移 | `design/08-best-practices.md` 的 `@rpc(idempotent=True)`、`ServiceProxy(config).connect()`、`publish_ready()` | 本 README 与代码按当前 API 写 |
| 14 | ~~`TCPMessageStream.open()` 没有连接超时~~ ✅ 已修复 | `src/tinysoa/eventbus/tcp.py` 支持 `connect_timeout_s`（工厂默认 2s） | app 侧 2s `wait_for` 可在后续基线移除 |
| 15 | 超时取消不会被 `MetricsInterceptor` 计为 error | `ServiceProxy` 的 terminal 只捕获 `Exception`；`wait_for` 取消走 `CancelledError` | app 在 timeout 用例中断言业务结果与补偿；README 明确说明该计数限制 |
| 16 | 外层超时取消不会经过业务代码的 `except Exception` | `ServiceProxy` 的 timeout 在拦截器链外取消 `place_order` | 用 `finally` + `asyncio.shield` 补偿；外层预算设为 `max(client, inner*attempts+100ms)` |

## 已知限制

- 单进程案例；TCP broker 由 app 验证 helper 启停；SOME/IP 只验证“配置 → 工厂选择”，
  不内置 SD 对端。
- `--bus tcp` 在无 broker 时 2 秒内失败（应用侧 `wait_for`）；框架的 TCP
  `open()` 本身没有连接超时。`app.tcp.json` 的 `auto_start_broker` 仅验证用。
- 库存与支付是内存实现；重启不持久化。
- 订单外层调用不是幂等的，因此外层 `ServiceProxy` 固定 `max_attempts=1`；
  支付 `charge` 也只重试显式瞬时错误，不重试 timeout。生产环境应先做幂等键。
- CircuitBreaker 状态在同一个 proxy 内跨订单累积；连续多单失败后会按设计打开并
  短路后续调用（`reason=circuit_open`）。
- 声明式描述符仍是类级全局，不能并发跑同一进程内的多个案例实例；锁已 loop-safe，
  测试可使用默认 function 级事件循环。
- `app/` 不在 `make ci` 的 lint 范围内，需单独跑 `make -C app lint`（ruff + black）。

## 进一步阅读

- 框架 API 入门：根目录 [README.md](../README.md)
- 声明式服务：[../src/tinysoa/declarative.py](../src/tinysoa/declarative.py)
- 代理与策略：[../src/tinysoa/runtime/proxy.py](../src/tinysoa/runtime/proxy.py)
- 配置 schema：[../src/tinysoa/config/schema.py](../src/tinysoa/config/schema.py)
- 现有最小案例：[../examples/local_echo_service/](../examples/local_echo_service/)
