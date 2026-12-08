# Implementation Gap Analysis

> 设计→实现映射的唯一信息源。设计文档本身保持独立，仅描述目标架构（What & Why）。本文档描述当前代码实现了什么、如何逐步收敛到设计目标、以及架构决策记录。

**最后更新**: 2026-12-08

## 0. 近期进展 (2026-11 / 2026-12)

- **app 案例验证（2026-12）**：TinyMart 应用案例已合并（PR #10），反推的开发者体验
  缺口归并到 §2.10；只补验收标准与收敛路径，不新增设计文档。
- **本地执行路径（2026-12）**：`LocalServiceRegistry` / `LocalServiceInvoker` /
  `ServiceProxy.for_local` 已合并（PR #7）；单进程应用与测试不再需要自写 invoker。
  远程 invoker 未改动。
- **声明式批量启停（2026-12）**：新增 `start_services` / `stop_services`，按依赖顺序
  运行 `on_start/on_stop`、失败回滚；实例复用语义仍待做。
- **失败/幂等第一步（2026-12）**：`core/errors.py` 新增 `BusinessError` /
  `UnavailableError` / `DecodeError` / `RemoteError`；`Method.idempotent` +
  `@rpc(idempotent=...)`；`RetryPolicy` 不重试业务错误、不可重试异常原样抛出，
  `RetryError` 仅用于可重试耗尽；`CircuitBreaker` 不计业务错误。取消/补偿契约仍待做。
- **拦截器注册表（2026-12）**：新增 `runtime.interceptor_registry`，内置
  `auth` / `logging` / `metrics` / `rate_limit` / `tracing` 五个已实现类型；
  SPI 只保留 ABC/链路，
  内置实现移到 `obs/interceptors`，避免 SPI 反向依赖 obs；`Interceptor` ABC 与
  `ServiceProxy` 未改。Phase 3 的 8 个内置目标仍待补齐其余类型。
- **EventBus 配置段（2026-12）**：`Config` 新增 `eventbus`（kind/options/bindings）；
  `ConfigLoader` 支持 `TINYSOA_EVENTBUS_*`（含 `OPTIONS__*` 与 JSON bindings）；
  `create_event_bus_from_config` 从根配置直接构建总线。事件-topic 自动绑定仍待做。
- **TCP 连接管理（2026-12）**：`TCPMessageStream` / `TCPEventBus` 支持
  `connect_timeout_s`（配置工厂默认 2s）、`reconnect_attempts` + 指数退避 +
  重订阅、`reconnect_stable_s`（连接稳定阈值，默认 5s）、`write_timeout_s`
  （有界 drain）、`heartbeat_interval_s` / `heartbeat_timeout_s`（空闲探测与
  半开连接检测）、`max_inflight_publishes` / `publish_overflow`（有界在途发布，
  block/error/drop）、`shutdown_timeout_s`（等待在途 publish/handler 后关闭）、
  连接状态观测（`is_connected` / `connection_state` / `reconnect_count` /
  `last_error`）。重连预算仅在连接稳定超过阈值后重置，单帧消息/控制 ack 不重置；
  write timeout 只约束调用方等待，缓冲帧可能仍送达。超时/背压抛
  `UnavailableError`；指标导出/连接池留待 Phase 3。
- **Config schema 扩展**：`Config` 新增 `service`（SOME/IP 身份）、`network`
  （bind/multicast）、`client`（timeout_ms/retries/lb_policy）、`interceptors`
  （inline type + options）、`codec`（request/response）、`registry`
  （cleanup/heartbeat 间隔）六段，保持 `services/runtime/logging/observability`
  兼容。`ConfigLoader.load_from_env` 支持新段，新段整数字段不再把 `0/1` 误判为
  bool；未知嵌套字段统一抛 `ValidationError`。
- **声明式 eventgroup + 传输绑定**：新增 `eventgroup(id=..., events=[...])` 与
  `SomeIPBind`；`@Service.start(bind=...)` 通过 `SomeIPService` / `SomeIPEndpoint`
  建立传输。publisher 自动注册 `@rpc` METHOD 与 eventgroup，实例侧
  `status.values[...]` + `await status.notify_once(...)` 发布原始字节；subscriber
  自动订阅并把 `(event_id, payload)` 分发给 `on_<属性名>`。`SomeIPService` 新增
  `register_eventgroup` / `notify_events` / `subscribe_eventgroup`；订阅端
  `include_event_id=True` 时保留 event id（`method_id & 0x7FFF`）。
- **声明式服务 API**：新增 `@Service` / `@rpc`（`tinysoa.declarative`），自动生成
  `Service` / `Method` 描述符，提供 `service_descriptor()` / `service_metadata()` /
  `register()` / `start()` / `stop()`；`start/stop` 可复用 `LifecycleManager` 的依赖门禁、
  hooks 与控制面事件。
- **健康监控接入控制面**：新增 `HealthMonitor`，周期性调用 `HealthChecker`，
  在 HEALTHY→UNHEALTHY 时发布 `SERVICE_UNHEALTHY`，在恢复时发布
  `SERVICE_READY(recovered=True)`；重复状态不重复发布，checker 异常按单个服务隔离。
- **总线拥有注册生命周期**：`bus.register/unregister` 成为唯一控制面动作，
  `TopicPublisher` / `TopicSubscriber` 退化为携带 topic/handler 的句柄
  （未注册调用 `publish()` 抛 `StateError`）。
- **SOME/IP 应用门面**：`SomeIPService` 让 event / method 共享同一个
  `SomeIPEndpoint` 与服务实例（Phase 3.5）。
- **依赖管理落地（Phase 2）**：`Service.dependencies` + `DependencyResolver`
  （拓扑排序 / 分层 / 环检测 / strict 缺失依赖校验）+
  `LifecycleManager` 按依赖顺序启停。
- **客户端代理落地（Phase 2）**：`ServiceProxy` 组合 `ServiceInvoker` +
  `InterceptorChain` + Retry/Timeout/CircuitBreaker，统一客户端调用语义。
- **控制面事件落地**：强类型 `InternalEvent` / `InternalEventType` + 具体
  `InternalEventDispatcher`（无 ABC、无序列化）+ `DependencyCoordinator`
  快照/事件/超时等待；`LifecycleManager` 新增 `a*` 异步方法发布
  READY / STOPPED / DEPENDENCY_* 事件。
- **治理模型文档化**：新增
  [10-control-plane-governance.md](10-control-plane-governance.md)，明确
  数据面/控制面、事实/命令、事件词汇即能力边界（见 ADR-006）。
- **公共包门面修复**：`tinysoa.runtime` / `tinysoa.api` / `tinysoa.core` 可直接
  导入文档中的名字；`tinysoa.spi` / `tinysoa.obs` 改用惰性导出避免循环导入。

---

## 1. 核心架构决策 (ADR)

### ADR-001: EventBus ABC 作为核心通信抽象

**设计目标**: ServiceProxy 为中心的 RPC 调用模型。
**当前实现**: EventBus ABC 为中心，InMemory/SomeIP/TCP 三种实现。
**决策**: EventBus ABC 是正确的核心抽象。pub/sub 是比 RPC 更基础的通信模式；RPC 可构建在 pub/sub 之上。ServiceProxy 作为 EventBus 上层的 RPC 层独立演进。

### ADR-002: 中间件风格拦截器先行

**设计目标**: 三方法接口 — `before_request()` / `after_response()` / `on_error()`。
**当前实现**: 单方法中间件 — `intercept(ctx, next_invoker)`。
**决策**: 中间件接口是合理的 Phase 1 简化。`try/finally` 可达 `on_error` 语义，`next_invoker` 前后的逻辑可达 `before`/`after` 语义。三方法接口作为 Phase 3 目标，提供更明确的阶段分离和类型安全。

### ADR-003: 协议无关性为一级约束

**设计目标**: SOME/IP 协议层硬编码在架构图中。
**当前实现**: EventBus ABC — 任何传输层实现 4 个方法即可接入。InMemory（`LOCAL`）、TCP（`BROKER`）、SomeIP（`PEER`）三种实现共存；`Topology` 只描述部署形态，不绑定具体协议。
**决策**: 协议无关性正确。新协议栈（如 ZeroMQ、DDS）只需实现 `publish`/`subscribe`/`unsubscribe`/`get_subscribers_count` 并声明 `topology`（DDS 归入 `PEER`，与 SOME/IP 同构）。

### ADR-004: @Service / @rpc 作为 Container 的高层封装

**设计目标**: `@Service` 装饰器声明式 API。
**当前实现**: `Container.add_service(Service(...))` 命令式 API。
**决策**: 命令式 API 是正确的底层基础。`@Service` 作为其语法糖已在 2026-12 落地
（`tinysoa.declarative`）：完成 Service 构建、`@rpc` 方法发现、Container 注册与
`on_start` / `on_stop` 生命周期；有 container 时经 `LifecycleManager` 启停，复用其依赖
门禁、hooks 与控制面事件。2026-12 补齐 `eventgroup` 与 `start(bind=SomeIPBind(...))`
传输绑定：publisher 自动注册 METHOD/eventgroup 并支持 `notify_once`，subscriber 自动
订阅并按 `(event_id, payload)` 分发。

### ADR-005: 控制面事件用具体分发器，不引入第二个 EventBus ABC

**设计目标**: `InternalEventBus` 作为框架内部事件总线。
**当前实现**: `InternalEvent` / `InternalEventType` 强类型契约 + 具体
`InternalEventDispatcher`；无 ABC、无 `start/stop`、无序列化、无多传输实现。
**决策**: 内部事件只有“进程内”一种传输，没有第二个实现，ABC 只会复制业务
`EventBus` 的问题。共享内存消除了传输抽象，但不消除发布/订阅的解耦需求。
**影响**: 后续 SD / 健康检查 / 配置订阅方直接 `subscribe`；若未来真的需要跨进程
控制面事件，再引入接口。

### ADR-006: 控制面事件契约是框架的治理 API

**背景**: 生命周期、依赖、发现、健康、配置、审计等治理需求需要一个统一的状态通知面。
**决策**: 明确区分数据面 `EventBus` 与控制面 `InternalEventDispatcher`；
`InternalEventType` 是框架对治理能力的声明，只承载状态事实，不承载业务 payload；
分发器是具体机制，不引入 ABC（ADR-005）。
**理由**: 共享内存消除了传输抽象，但不消除知识边界；治理要求发布者不知道订阅者、
订阅者不知道发布者。没有控制面契约，框架只是通信库；有了它，框架才拥有服务状态。
**影响**: 新治理能力通过订阅接入；事件枚举扩展需设计评审；SD / 健康 / 配置发布者
逐步接入。

---

## 2. 组件实现映射

### 2.1 核心模型 (core/)

| 设计组件 | 实现状态 | 差距 | 收敛路径 |
|---------|---------|------|---------|
| `ServiceStatus` FSM | ✅ 5 状态 + `transition()` 守卫 | 设计中还有 `DEGRADED`/`STARTING`/`STOPPING` | Phase 3 扩展 FSM（新增状态，非破坏性） |
| `Service` / `Method` / `Event` | ✅ dataclass；`Service` 已含 `dependencies` | 设计中 Service 还有 `instance_id`、tags | Phase 2 添加字段 |
| `Endpoint` / `Protocol` | ✅ | 匹配 | — |
| `Message` | ✅ (core/model.py) + `EventMessage` (eventbus/message.py) | 两个 Message 类型并存 | Phase 2 统一 |

### 2.2 运行时 (runtime/)

| 设计组件 | 实现状态 | 差距 | 收敛路径 |
|---------|---------|------|---------|
| `Container` | ✅ | 设计中的 `ServiceRegistry` 描述的是分布式注册表 | Phase 2: Container → 本地视图；SD 集成 → 分布式发现 |
| `LifecycleManager` | ✅ Hook 系统 + 依赖感知启停 (`start_all` / `stop_all` / `terminate_all`) | `astart_all` 仍不跑声明式 hooks；已提供 `start_services/stop_services` 批量入口 | Phase 2: 保留 Hook 机制；后续可将批量入口下沉到 manager |
| 声明式运行时作用域 | ⚠️ 类级元数据持有 instance/status/transport | loop-safe 锁、`reset()`、批量 `start_services/stop_services` 已落地；instance 复用与定义/运行时分离待做 | Phase 2: 按 [04-lifecycle](04-lifecycle.md) 与 [03-api-design](03-api-design.md) §3 继续收敛 |
| `DependencyResolver` | ✅ `startup_order` / `startup_layers` / `shutdown_order` + 环检测 + strict 缺失依赖校验 | 远程依赖等待（SD 事件驱动）未接入 | Phase 3 |
| `HealthChecker` | ✅ ABC + DefaultHealthChecker | 设计中有更丰富的健康探针 | Phase 2 扩展 |

### 2.3 通信 (eventbus/)

| 设计组件 | 实现状态 | 差距 | 收敛路径 |
|---------|---------|------|---------|
| `EventBus` ABC | ✅ 4 抽象方法 + `topology` | — | — |
| `ManagedEventBus` | ✅ `async start()/stop()` | — | — |
| `TopicPublisher` / `TopicSubscriber` | ✅ 应用层门面，封装 topic / `EventMessage` | TCP/SOME-IP 共用 | — |
| `SomeIPService` | ✅ 应用层门面：publisher/subscriber/method/invoke + 原始 eventgroup `notify_events` / `subscribe_eventgroup`，共享一个 endpoint | field 待接入 | Phase 4 |
| `EventBusBroker` ABC | ✅ `start()/stop()` | 目前只有 TCP 实现 | 后续 broker 拓扑（如 MQTT 客户端对接外部 broker）复用 |
| `BrokerEventBus` | ✅ 通用 broker 客户端，注入 `MessageStream` | — | 新 transport 只需实现 `MessageStream` |
| `InMemoryEventBus` | ✅ `topology=LOCAL` | — | — |
| `SomeIPEndpoint` | ✅ 共享 SD/transport/service instance，供 event/method/field 复用 | field 尚未接入 | Phase 4 接入 `SomeIPField` |
| `SomeIPServiceInstance` | ✅ 一个 `(service_id, instance_id)` 对应一个 `SimpleService`；eventgroup + method 共享端点/Offer | — | — |
| `SomeIPEventBus` | ✅ `topology=PEER` + SD/eventgroup 映射；委托 `SomeIPEndpoint` | WSL2 loopback 偶发不稳定 | CI 环境（Linux clean loopback）验证 |
| `SomeIPMethodInvoker` | ✅ `ServiceInvoker` 实现：SD 发现 + REQUEST/RESPONSE + JSON | 无 field/E2E/TP | Phase 4+ 扩展 |
| `SomeIPMethodDispatcher` | ✅ server-side method 注册 + RESPONSE/ERROR；复用 `SomeIPServiceInstance` | field 尚未接入 | Phase 4 字段门面 |
| `TCPEventBus` + `TCPEventBusBroker` | ✅ `topology=BROKER`，`TCPEventBus` 是 `BrokerEventBus + TCPMessageStream` 的薄适配器；支持 connect timeout、reconnect/resubscribe、write timeout、heartbeat、有界在途发布、优雅关闭 drain、连接状态观测 | 未接入 metrics 导出/连接池 | Phase 3: 指标导出与连接池 |
| `EventMessage` | ✅ | — | — |

### 2.4 拦截器 (spi/)

| 设计组件 | 实现状态 | 差距 | 收敛路径 |
|---------|---------|------|---------|
| 拦截器接口 | ✅ 中间件风格 (`intercept`) | 设计目标是三方法接口 | Phase 3: 新增三方法 ABC，中间件作为适配器 |
| `InterceptorChain` | ✅ priority 排序 + 递归构建 | 匹配设计 | — |
| `LoggingInterceptor` | ✅ | — | — |
| `MetricsInterceptor` | ✅ | — | — |
| `AuthInterceptor` | ✅ | — | — |
| `TracingInterceptor` | ✅（`obs/interceptors` 统一导出） | 非分布式（进程内） | Phase 3: TraceContext 注入 |
| `InterceptorRegistry` | ✅ `runtime.interceptor_registry`：`register/resolve/names/build`，内置 5 个类型 | 其余 3 个内置（Retry/CB/Validation）未实现 | Phase 3: 补齐 8 个内置 |
| RateLimit | ✅ `RateLimitInterceptor`：令牌桶，`rate`/`burst`/`per_method`，拒绝为 `RateLimitExceededError`（BusinessError） | Retry 重入 chain 时按 attempt 消耗令牌 | 后续可做令牌租约去重 |
| Retry/CB/Validation/Caching | ❌ | 独立策略模块存在但未实现为 Interceptor | Phase 3: 统一为 Interceptor 接口 |
| `Plugin` / `PluginManager` | ✅ | entry_points 自动发现缺失 | Phase 4 |

### 2.5 API (api/)

| 设计组件 | 实现状态 | 差距 | 收敛路径 |
|---------|---------|------|---------|
| `ServiceRegistry` ABC | ✅ ABC 已定义 | 无网络实现 | Phase 2: SomeIPRegistry / TcpRegistry |
| `ServiceInvoker` ABC | ✅ ABC + `SomeIPMethodInvoker` + `LocalServiceInvoker` | 远程仍仅 SOME/IP；本地执行已落地 | Phase 2 ✅ 本地；后续 SD/远程扩展 |
| 本地执行 / 客户端工厂 | ✅ `LocalServiceRegistry` + `LocalServiceInvoker` + `ServiceProxy.for_local` | 无独立多实例 factory/LB | Phase 2 ✅ 基础路径；多实例/LB 后续 |
| `Method.idempotent` / 错误分层 | ⚠️ `BusinessError`/`idempotent`/`RetryError` 语义已落地；`Unavailable/Decode/Remote` 已加入 `core/errors` | 幂等元数据尚未自动驱动 retry；取消/补偿契约未收敛 | Phase 2/3: 按 [03-api-design](03-api-design.md) §6 + [05-interceptors-plugins](05-interceptors-plugins.md) §2.4 继续收敛 |
| `EventPublisher` / `EventSubscriber` ABC | ✅ ABC 已定义 | 无网络实现 | Phase 2 |
| `@Service` / `@rpc` / `eventgroup` | ✅ `tinysoa.declarative`：Service 构建 + 方法/事件发现 + Container 注册 + on_start/on_stop + `start(bind=SomeIPBind(...))` 发布/订阅 | 无 field；订阅端按 eventgroup 分发 | 后续接入 field 门面 |
| `start_services` / `stop_services` | ✅ 依赖序 + hooks + 失败回滚；loop-safe 锁 + `reset()` | 实例复用与定义/运行时分离待做 | Phase 2 |
| `ServiceProxy` | ✅ 组合 `ServiceInvoker` + `InterceptorChain` + Retry/Timeout/CircuitBreaker | 无负载均衡/多实例故障转移 | Phase 3 |
| `CallContext` / `ContextManager` | ❌ | — | Phase 2 |

### 2.6 配置 (config/)

| 设计组件 | 实现状态 | 差距 | 收敛路径 |
|---------|---------|------|---------|
| `ConfigLoader` | ✅ 多源加载 + 深合并；新段 env 映射（`TINYSOA_*`） | 无版本/灰度/热更新 | Phase 3 |
| `Config` schema | ✅ services/runtime/logging/observability + service/network/client/interceptors/codec/registry + `eventbus`；嵌套 `custom.*` env（`__`）、JSON-first 值、缺失/非法文件报错、`0/1` 整数字段 | 版本/灰度/热更新 | Phase 3：版本、灰度、热更新 |
| `EventBusSettings` | ✅ `eventbus.kind/options/bindings` + `TINYSOA_EVENTBUS_*` | 事件-topic 自动绑定、配置到发布/订阅的自动注册待做 | Phase 2/3 |
| `ConfigVersion` / `ConfigChange` | ❌ | — | Phase 3 |
| `CanaryConfigDeployment` | ❌ | — | Phase 3 |
| 配置热更新 | ⚠️ `reload()` 为桩代码 | — | Phase 3 |

### 2.7 可观测性 (obs/)

| 设计组件 | 实现状态 | 差距 | 收敛路径 |
|---------|---------|------|---------|
| `MetricsCollector` | ✅ Counter/Gauge/Histogram | 无 Prometheus 导出 | Phase 3 |
| `TracingInterceptor` | ✅ Span + TracingContext | 非分布式（进程内）；本地 proxy 间不传播 | Phase 3: TraceContext 注入 |
| 超时/取消指标语义 | ⚠️ timeout 取消走 `CancelledError`，拦截器可能不计 error | 与设计 SLO/告警口径不一致 | Phase 3: 在 [07-monitoring-tracing](07-monitoring-tracing.md) 定义 timeout/error 计数 |
| `TraceContextHeader` (26B Payload) | ❌ | — | Phase 3 |
| SLO 定义 + 告警 | ❌ | — | Phase 3 |

### 2.8 策略 (policies/)

| 设计组件 | 实现状态 | 差距 | 收敛路径 |
|---------|---------|------|---------|
| `RetryPolicy` | ✅ | `BusinessError` 不重试；不可重试异常原样抛出；`RetryError` 仅用于可重试耗尽 | Phase 2: 与 InterceptorChain 集成；幂等元数据自动驱动 retry 待做 |
| `TimeoutPolicy` | ✅ | 私有 `TimeoutError`，未并入 `core/errors` | Phase 2: 统一错误层（[03](03-api-design.md) §6） |
| `CircuitBreaker` | ✅ | `BusinessError` 不计失败；在 retry 内层且跨调用累积 | Phase 2/3: 显式作用域与失败分类配置（[05](05-interceptors-plugins.md) §5） |
| `LoadBalancer` | ❌ | — | Phase 2/3: 按 [02](02-core-components.md) §4.4 |

### 2.9 内部事件

| 设计组件 | 实现状态 | 差距 | 收敛路径 |
|---------|---------|------|---------|
| `InternalEvent` / 12 事件类型 | ✅ 强类型、不可变契约 | 部分类型尚无发布者 | 后续按 SD / 健康 / 配置接入 |
| `InternalEventDispatcher` | ✅ 具体进程内分发器：有序分发、异常隔离、有界历史；无 ABC / 无序列化 / 无 start-stop | — | 见 ADR-005 |
| `InternalEventBus` ABC | — (不做) | 内部事件只有内存一种实现，ABC 无第二个实现 | 需要跨进程控制面时再引入接口 |
| `DependencyCoordinator` | ✅ 订阅先行 + 本地快照 + `timeout_s` 超时 | 运行期掉线监控未实现 | Phase 3: 长驻 HealthMonitor |
| `HealthMonitor` | ✅ 常驻健康检查 + 状态迁移发布 `SERVICE_UNHEALTHY` / 恢复 `SERVICE_READY` | 无 DEGRADED 发布；无远程实例健康 | Phase 3: 接入 degraded 策略 |

### 2.10 app 案例反推的验收缺口

> 来源：TinyMart 应用案例（本地分支 `feature/app-case`，未推送）。
> 这里只记录**现有设计的验收缺口与收敛路径**，不新增设计文档；设计目标仍以
> [03](03-api-design.md) / [04](04-lifecycle.md) / [05](05-interceptors-plugins.md) /
> [06](06-configuration.md) / [07](07-monitoring-tracing.md) 为准。

| 缺口 | 现有设计依据 | 当前差距 | 收敛 / 验收 |
|---|---|---|---|
| 本地执行与客户端工厂 | [03](03-api-design.md) §4；[02](02-core-components.md) §4.4 | ✅ 基础路径已实现（`feature/local-execution`） | 已满足：单进程不写 invoker 即可用 `ServiceProxy`；非 RUNNING 快速失败；多实例/LB 不在本增量 |
| 声明式运行时作用域 | [04](04-lifecycle.md)；[03](03-api-design.md) §3 | loop-safe 锁、`reset()`、批量 `start_services/stop_services` 已落地；类级 instance/status 与实例复用待做 | Phase 2：定义/运行时分离；stop 后实例复用语义；测试已可用默认 function loop |
| 失败 / 取消 / 幂等 | [03](03-api-design.md) §6；[05](05-interceptors-plugins.md) §2.4 | `BusinessError`/`idempotent`/`RetryError` 语义已落地；取消/补偿契约、幂等自动驱动 retry 待做 | Phase 2/3：取消契约与指标口径在 07 定义 |
| 事件-topic 绑定 | [03](03-api-design.md) §3；[06](06-configuration.md) §2 | `@Service(events=...)` 与 bus topic 两套命名；无绑定表 | Phase 2/3：单一绑定表；publisher/subscriber 同源；不一致在加载期报错 |
| EventBus 配置 | [06](06-configuration.md) §2 | ✅ `eventbus` 段、`TINYSOA_EVENTBUS_*`、`create_event_bus_from_config`；custom 嵌套 env/`0/1`/缺失文件已收敛 | 事件-topic 自动绑定待做 |
| TCP 连接管理 | [02](02-core-components.md) 连接管理；[07](07-monitoring-tracing.md) | ✅ connect/reconnect/resubscribe + write timeout + heartbeat + 有界在途发布 + 关闭 drain + 连接状态观测 | Phase 3：指标导出、连接池 |
| 文档示例对齐 | [08](08-best-practices.md)；§4 | 示例 API 为设计目标但未标注 | 持续：示例可运行或标注“目标形态” |

---

## 3. 收敛路线图

```
Phase 1 (v0.1 — 当前)
  ✅ EventBus ABC + 3 种实现
  ✅ Container + LifecycleManager + Hook 系统
  ✅ 中间件拦截器 (3 个内置)
  ✅ 独立的 Resilience 策略 (Retry/CB/Timeout)
  ✅ MetricsCollector + TracingInterceptor (进程内)
  ✅ ConfigLoader + Config schema
  ✅ ServiceRegistry/Invoker/Publisher/Subscriber ABC 定义

Phase 2 (v0.2 — 收敛目标)
  ✅ InternalEventDispatcher → 驱动生命周期与依赖通知 (2026-11)
  ✅ @Service 装饰器 → Container 的声明式封装 (2026-12)
  ✅ 声明式 eventgroup + start(bind=...) SOME/IP 传输绑定 (2026-12)
  ✅ ServiceProxy → 基于 ServiceInvoker + 拦截器 + 重试/超时/熔断 (2026-11)
  ✅ 本地执行 + ServiceProxy.for_local (2026-12)；独立 client factory/LB 待后续
  🟡 声明式 loop-safe 锁/reset/批量启停已落地；实例复用/作用域分离待做（04）
  🟡 BusinessError/idempotent/RetryError 语义已落地；取消/补偿契约待做（03 §6 / 05 §2.4）
  → SOME/IP SD 集成 → 分布式服务发现
  ✅ Config schema 扩展 → 匹配设计 YAML 结构 (2026-12)
  ✅ DependencyResolver → 拓扑排序 + 分层 + 环检测 (2026-11)
  → 策略与 InterceptorChain 集成

Phase 3 (v0.3 — 生产级)
  ✅ HealthMonitor → 健康事实发布 (2026-12)
  → 三方法 Interceptor 接口 (before/after/on_error)
  🟡 InterceptorRegistry + 5/8 内置拦截器已落地；其余内置待做
  → TraceContextHeader 注入 (26B Payload)
  → Prometheus / Jaeger 外部导出
  → ConfigVersion + CanaryConfigDeployment
  → SLO 监控 + 告警
  → ServiceStatus 扩展 (DEGRADED/STARTING/STOPPING)
  🟡 eventbus 配置段已落地；事件-topic 自动绑定待做（06 §2）
  🟡 TCP connect/reconnect/write timeout/heartbeat/有界在途发布/关闭 drain/状态观测已落地；指标导出与连接池待做（02）
  → timeout/error 指标口径（07）
  → ConnectionManager / 连接池

Phase 4 (v1.0 — 生态)
  → 插件自动发现 (entry_points)
  → 代码生成 CLI (tinysoa-gen)
  → TLS / 安全加固
  → 性能基准测试
```

---

## 4. 设计文档 vs 代码对照速查

| 设计文档 | 设计内容 | 主要 Gap |
|---------|---------|---------|
| [01-overview](01-overview.md) | 架构四层图、Phase 路线图、成功标准 | 架构图以 ServiceProxy 为中心；实际以 EventBus 为中心 (见 ADR-001) |
| [02-core-components](02-core-components.md) | ServiceRegistry、ConnectionManager、SD、ServiceProxy、LoadBalancer 设计 | 仅 EventBus 完全实现；ServiceProxy/LB/SD 为 Phase 2 |
| [03-api-design](03-api-design.md) | @Service 声明式 API、eventgroup、ServiceProxy 接口 | `@Service` / `@rpc` / `eventgroup` / `start(bind=...)` 与 ServiceProxy 已实现；`@rpc` 仍为单 payload 契约 (见 ADR-004) |
| [04-lifecycle](04-lifecycle.md) | FSM (含 DEGRADED)、InternalEventBus 驱动、DependencyResolver | 基础 FSM + DependencyResolver 已实现；InternalEventBus 缺失 |
| [05-interceptors-plugins](05-interceptors-plugins.md) | 三方法接口、8 个内置拦截器、执行流程图 | 中间件接口先行 (见 ADR-002); 注册表 + 5/8 拦截器实现 |
| [06-configuration](06-configuration.md) | 配置结构、版本管理、灰度部署、原子性边界 | ConfigLoader 实现基础加载；版本/灰度未实现 |
| [07-monitoring-tracing](07-monitoring-tracing.md) | TraceContextHeader、SLO 拓扑分类、Prometheus 告警 | 进程内指标+追踪；分布式追踪缺失 |
| [08-best-practices](08-best-practices.md) | 项目结构、开发流程、代码示例 | 示例 API (@Service/@rpc/Proxy) 为设计目标而非当前可用 |
| [09-internal-event-model](09-internal-event-model.md) | InternalEventBus、12 事件类型、事件驱动模式 | 契约 + 具体分发器 + Lifecycle/Dependency 接入已实现；SD/健康/配置发布者未接入；不引入 ABC (ADR-005) |
| [10-control-plane-governance](10-control-plane-governance.md) | 数据面/控制面、事实/命令、治理边界 | 已文档化；SD/健康/配置发布者待接入 |
| [testing-framework](../TESTING.md) | 测试分层、pytest 配置、CI 形状 | 已移出 design/；unit/integration/examples/system 分层可运行，以 `make ci` 为准 |

> 说明：§2.10 的条目来自应用案例的验收反推。设计文档保持目标抽象，不为单个实现补写
> 实现级文档；若某概念在现有设计中确实缺失，先在对应章节补抽象级定义，再落实现。
