# tinySOA

tinySOA 是一个基于设计文档（见仓库 design/ 目录）的轻量服务架构实现。本目录归拢了与 tinySOA 相关的所有源码、测试与示例。

- 设计文档目录：`design/`
- 设计→实现差距的单一信息源：[design/implementation-gap.md](design/implementation-gap.md)
- Agent 工作流入口：[CLAUDE.md](CLAUDE.md)

## 当前进度（2026-12）

| 阶段 | 状态 | 已落地 / 下一步 |
|---|---|---|
| Phase 1 | ✅ | EventBus ABC + 三种实现、Container/Lifecycle、拦截器、策略、观测、配置 |
| Phase 2 | 🚧 | 依赖感知生命周期 ✅、ServiceProxy ✅、本地执行路径 ✅、控制面事件 ✅、`@Service` / `@rpc` ✅、`eventgroup` + SOME/IP 传输绑定 ✅、声明式 loop-safe 锁 + `reset()` + 批量 `start_services/stop_services` ✅、错误分层 + `Method.idempotent` ✅、配置 schema + `eventbus` 段 ✅；SD 全量发现、实例复用、事件-topic 自动绑定、取消/补偿契约待做 |
| Phase 3 | 🚧 | HealthMonitor ✅；三方法拦截器、Prometheus/Jaeger 导出、ConfigVersion/灰度、SLO 待做 |
| Phase 4 | ⏳ | 插件自动发现、CLI、TLS、性能基准 |

详细的能力映射与收敛路径见 [design/implementation-gap.md](design/implementation-gap.md)；
控制面边界见 [design/10-control-plane-governance.md](design/10-control-plane-governance.md)。

## 快速搭建

```bash
# 1) 克隆（务必带 --recurse-submodules，否则 SOME/IP 协议栈不完整）
git clone --recurse-submodules <repo-url>
cd tinySOA

# 2) 初始化第三方依赖（已克隆但漏了 --recurse-submodules 时补跑）
git submodule update --init --recursive

# 3) 可选：创建虚拟环境用于跑测试
uv venv .venv && source .venv/bin/activate && uv pip install pytest pytest-asyncio

# 4) 跑 echo demo 验证环境
PYTHONPATH=.:src:third_party/pysomeip/src python -m examples.local_echo_service.app

# 5) 跑测试套件
.venv/bin/python -m pytest tests/unit -q          # 单元测试（快速门禁）
.venv/bin/python -m pytest tests/ -q             # 全量
```

> `third_party/pysomeip` 通过 git submodule 引入，**不会打包进本项目仓库**。
> 首次克隆时必须 `--recurse-submodules` 或随后执行 `git submodule update --init` 才能拿到 `someip` 包。
> pysomeip 自身无第三方依赖（仅 Python 标准库 + asyncio）。

## 目录结构
- `src/tinysoa/`：核心源码（core/runtime/api/spi/policies/eventbus/obs/config）
- `app/`：端到端应用案例（TinyMart 订单流程 + DX 评估）
- `tests/`：测试用例
- `examples/`：12 个渐进案例，按 `local_*` / `tcp_*` / `someip_*` 命名（见 [examples/README.md](examples/README.md)）
- `third_party/`：第三方依赖（以 git submodule 形式引入）
  - `third_party/pysomeip/`：[pysomeip](https://github.com/afflux/pysomeip)，SOME/IP 协议栈（提供 `someip` 包），供 `src/tinysoa/eventbus/someip.py` 使用

## 第三方依赖（third_party）
SOME/IP 协议栈以 git submodule 形式引入 `third_party/pysomeip`（[afflux/pysomeip](https://github.com/afflux/pysomeip)，安装名为 `someip` 包）。`src/tinysoa/eventbus/someip.py` 通过它实现 SOME/IP 事件总线；与内存版 `InMemoryEventBus`（LOCAL）、TCP broker（BROKER，`BrokerEventBus` / `TCPEventBus`）并列为本项目支持的三种拓扑之一（PEER）。

**首次克隆本仓库后**，需初始化 submodule 才能拿到 `someip` 源码：

```bash
git submodule update --init --recursive
```

> 已克隆过的仓库也可用 `git clone --recurse-submodules <repo-url>` 一步到位。

pysomeip 自身无第三方依赖（仅 Python 标准库 + asyncio），无需额外安装。

### 导入路径
- **pytest**：`pyproject.toml` 的 `pythonpath` 配置会自动把 `src` 与 `third_party/pysomeip/src` 加入搜索路径，因此直接运行 `pytest` 即可，无需设置 `PYTHONPATH`。
- **直接用 `python` 运行示例/脚本**：需要同时把两个源码根放进 `PYTHONPATH`：

```bash
PYTHONPATH=src:third_party/pysomeip/src python -c "import someip; print(someip.__file__)"
```

## 安装与环境
无需安装到 site-packages，直接通过 `PYTHONPATH` 运行；或配合 uv：

```bash
cd tinySOA
# 仅用 tinysoa（不含 SOME/IP）：
export PYTHONPATH=$PWD/src
# 同时需要 SOME/IP 协议栈（eventbus/someip.py）：
export PYTHONPATH=$PWD/src:$PWD/third_party/pysomeip/src
```

## 构建你自己的 SOA 应用

这一节从零开始，用 tinySOA 搭建一个完整的服务。完整可运行代码见 `examples/local_echo_service/app.py`。

### 第一步：定义服务

每个 SOA 应用的核心是一个 `Service` ——它描述你的服务叫什么、提供哪些方法、发布哪些事件、部署在哪里：

```python
from tinysoa.core.model import Service, Method, Event, Endpoint, Protocol

service = Service(
    name="greeter",                     # 服务名
    id=1,                               # 唯一 ID
    version="1.0.0",
    methods=[Method("say_hello", 1)],   # 提供的方法
    events=[Event("hello_said", 1)],    # 发布的事件
    endpoints=[Endpoint("localhost", 9000, Protocol.TCP)],
)
```

`Service` 自带 **状态机**：`INIT → REGISTERED → RUNNING → STOPPED → TERMINATED`，非法跳转会抛出 `StateError`。

### 第二步：选择事件总线

tinySOA 提供三种事件总线，**换协议栈只需换一个实现**，上层代码不变。
配置驱动方式（`EventBusConfig` / `TopicBinding` / `create_event_bus`）见
[docs/someip-service-architecture.md](docs/someip-service-architecture.md)：

| 总线 | 拓扑 (`EventBus.topology`) | 适用场景 | 依赖 |
|---|---|---|---|
| `InMemoryEventBus` | `LOCAL` | 单进程、开发调试、单元测试 | 无 |
| `BrokerEventBus`（`TCPEventBus` = + `TCPMessageStream`） + `TCPEventBusBroker` | `BROKER` | 多进程、跨机器（中心 broker） | 无 |
| `SomeIPEventBus` | `PEER` | 车载/嵌入式 SOME/IP 协议（SD 发现，无中心） | pysomeip（`third_party/`） |

配置驱动方式（推荐）：

```yaml
eventbus:
  kind: tcp
  options: {host: 127.0.0.1, port: 8765}
  bindings: []        # SOME/IP 需要 topic -> service/instance/eventgroup/event id
```

```python
from tinysoa.config import ConfigLoader, create_event_bus_from_config

config = ConfigLoader().load(file_path="path/to/app.yaml")
bus = create_event_bus_from_config(config)   # 按 config.eventbus.kind 选择实现
```

环境变量支持 `TINYSOA_EVENTBUS_KIND`、`TINYSOA_EVENTBUS_OPTIONS__PORT`、
`TINYSOA_EVENTBUS_BINDINGS`（JSON list）。显式传入的配置文件缺失、不可读或解析失败
会抛 `ValidationError`（空文件视为空配置，显式 `null` 报错）；`custom.*` 支持
`TINYSOA_CUSTOM_<PATH>`（`__` 分层，env 路径小写化，值 JSON-first，非 JSON 回退
既有标量规则，`0/1` 保持整数）。

TCP 客户端支持 `connect_timeout_s`、`reconnect_attempts`、`reconnect_backoff_s`、
`reconnect_max_delay_s`、`reconnect_stable_s`、`write_timeout_s`、
`heartbeat_interval_s`、`heartbeat_timeout_s`、`max_inflight_publishes`、
`publish_overflow`、`shutdown_timeout_s`；超时/背压抛 `UnavailableError`。重连预算只在连接稳定超过
`reconnect_stable_s`（默认 5s）后重置，单帧消息或控制 ack 都不重置；
`write_timeout_s` 只限制调用方等待，已写入缓冲的帧仍可能送达，重试可能重复
（at-least-once）。启用 heartbeat 后，空闲一个 interval 发送 ping，超过
`heartbeat_timeout_s` 没有入站帧则断开连接并触发重连。`publish_overflow`
（`block`/`error`/`drop`）限制并发在途发布，溢出时按策略阻塞、抛
`UnavailableError` 或丢弃；丢弃次数见 `dropped_publishes`。默认不限并发
（`max_inflight_publishes=None`）、策略为 `block`；`block` 按 FIFO 移交槽位，
`stop()` 会唤醒并拒绝仍在等待槽位的发布者。设置 `shutdown_timeout_s` 后，
`stop()` 会先等待在途 publish 和正在执行的 handler 完成，超时后再取消并关闭；
未设置时保持立即取消的旧行为。连接状态可观测：`is_connected`、
`connection_state`（`stopped`/`connecting`/`connected`/`stopping`）、
`reconnect_count`（自 `start()` 起累计的成功重连）、`last_error`（初始建连失败、
对端 EOF 或捕获的传输错误，成功建连后清空）。

以最简的 `InMemoryEventBus` 为例：

```python
from tinysoa.eventbus import InMemoryEventBus
from tinysoa.eventbus.message import EventMessage

bus = InMemoryEventBus()

# 订阅事件
async def on_hello_said(msg: EventMessage):
    print(f"事件到达: {msg.payload}")

bus.subscribe("greeter.hello_said", on_hello_said)

# 发布事件
await bus.publish(EventMessage(
    topic="greeter.hello_said",
    payload={"greeting": "hello, world!"},
))
```

### 第三步：添加拦截器（横切关注点）

拦截器按 **优先级**（数字越小越先执行）形成责任链，在业务逻辑前后插入日志、指标、追踪等：

```python
from tinysoa.obs.interceptors import (
    LoggingInterceptor, MetricsInterceptor, TracingInterceptor,
)
from tinysoa.spi.interceptor import InterceptorChain, InvocationContext

chain = InterceptorChain(your_business_logic)
chain.add_interceptor(LoggingInterceptor())   # 优先级 10：打印入参/出参
chain.add_interceptor(TracingInterceptor())   # 优先级 15：注入 trace_id
chain.add_interceptor(MetricsInterceptor())   # 优先级 20：记录耗时
```

自定义拦截器只需实现 `intercept(ctx, next_invoker)` ——在 `next_invoker()` 前后插入自己的逻辑。

### 第四步：叠加弹性策略

三种策略可以**组合嵌套**，形成弹性调用栈：

```python
from tinysoa.policies import RetryPolicy, TimeoutPolicy, CircuitBreaker
from tinysoa.policies.retry import exponential_backoff, full_jitter

retry   = RetryPolicy(max_attempts=3, backoff=exponential_backoff(0.05))
timeout = TimeoutPolicy(timeout_seconds=1.0)
breaker = CircuitBreaker(failure_threshold=3, recovery_timeout=2.0)

# 组合：retry → breaker → timeout → 拦截器链
async def resilient_invoke(ctx):
    return await retry.run(
        lambda: breaker.call(
            lambda: timeout.run(
                lambda: chain.invoke(ctx)
            )
        )
    )
```

- **RetryPolicy**：失败后按 backoff 策略重试（支持指数退避 + 随机抖动）
- **TimeoutPolicy**：超时自动取消
- **CircuitBreaker**：连续失败 N 次后熔断（OPEN），等待恢复窗口后半开试探（HALF_OPEN），成功则恢复（CLOSED）

#### 业务错误与幂等

- `BusinessError` 标记**预期业务拒绝**：`RetryPolicy` 不重试，`CircuitBreaker`
  不计为基础设施失败。
- 统一错误层新增 `UnavailableError` / `DecodeError` / `RemoteError`。
- 不可重试异常由 `RetryPolicy` **原样抛出**；`RetryError` 只用于可重试异常耗尽。
- `@rpc(idempotent=True)` / `Method(..., idempotent=True)` 暴露幂等元数据，默认 `False`。

```python
from tinysoa import Service, rpc
from tinysoa.core.errors import BusinessError

@Service(service_id=0x1234)
class OrderService:
    @rpc(method_id=1, idempotent=True)
    async def get_order(self, order_id: str) -> dict:
        ...

    @rpc(method_id=2)
    async def create_order(self, order_id: str) -> dict:
        raise BusinessError("out of stock")
```

取消/补偿契约仍是后续增量。

#### 用 ServiceProxy 组合调用

不想手工拼装时，`ServiceProxy` 把 invoker、拦截器链和三种策略收拢为一个入口：

```python
from tinysoa.runtime import ServiceProxy, ServiceProxyConfig

proxy = ServiceProxy(
    service,          # 含 methods 元数据的 Service
    invoker,          # 任意 ServiceInvoker，例如 SomeIPMethodInvoker
    ServiceProxyConfig(
        timeout=1.0,      # 单次尝试超时
        max_attempts=3,   # 含首次调用
        interceptors=(TracingInterceptor(), MetricsInterceptor()),
    ),
)

response = await proxy.call("say_hello", {"name": "Ada"})
print(response.payload)
```

`call()` 返回 `Message`；熔断器在同一个 proxy 实例内跨调用共享状态。

单进程应用/测试可以直接使用本地执行路径，不需要自写 `ServiceInvoker`：

```python
from tinysoa.runtime import LocalServiceRegistry, ServiceProxy

registry = LocalServiceRegistry()
registry.bind(service, service_instance)   # 描述符 + 实现实例
# 或从描述符列表 + 实例表构建：
# registry = LocalServiceRegistry.from_instances(
#     container.list_services(), {service.id: service_instance}
# )

proxy = ServiceProxy.for_local(service, registry, ServiceProxyConfig(timeout=1.0))
response = await proxy.call("say_hello", {"name": "Ada"})
```

`LocalServiceInvoker` 会校验目标服务处于 `RUNNING`；stop 后调用抛 `StateError`。

### 第五步：生命周期管理

用 `Container` 注册服务，用 `LifecycleManager` 管理启停。服务可通过
`ServiceDependency` 声明依赖，框架会按拓扑序启动、按反序关闭：

```python
from tinysoa.core.model import Service, ServiceDependency
from tinysoa.runtime import Container, LifecycleManager

engine = Service(name="engine", id=1, version="1.0.0")
dashboard = Service(
    name="dashboard",
    id=2,
    version="1.0.0",
    dependencies=[ServiceDependency(engine.id)],
)

container = Container()
container.add_service(engine)
container.add_service(dashboard)

lifecycle = LifecycleManager(container)
lifecycle.start_all()      # engine → dashboard（依赖优先）
# ... 你的业务逻辑 ...
lifecycle.stop_all()       # dashboard → engine（反序）
lifecycle.terminate_all()  # → TERMINATED
```

需要单独控制某个服务时仍可使用 `start_service(id)` / `stop_service(id)`。
`LifecycleManager(container, strict_dependencies=True)` 会拒绝在必需依赖尚未
`RUNNING` 时启动服务；`DependencyResolver` 另外提供 `startup_order()` /
`startup_layers()` / `shutdown_order()`，便于自行编排并行启动。

#### 控制面事件与依赖等待（可选）

生命周期事件不经过业务 `EventBus`，而是使用进程内、强类型的具体分发器
（没有 ABC、没有序列化、没有网络传输）：

```python
from tinysoa.runtime import (
    DependencyCoordinator,
    InternalEventDispatcher,
    LifecycleManager,
)

dispatcher = InternalEventDispatcher()
lifecycle = LifecycleManager(container, internal_events=dispatcher)

# 异步生命周期方法会发布 SERVICE_READY / SERVICE_STOPPED / DEPENDENCY_* 事件
await lifecycle.astart_all()

# 远程依赖：先订阅事件，再用本地状态快照补齐已满足的依赖
coordinator = DependencyCoordinator(dashboard, container, dispatcher)
await coordinator.wait_for_dependencies()   # 超时取 ServiceDependency.timeout_s
```

同步的 `start_all()` 保持原语义且不发布事件；需要控制面事件时使用 `astart_all()`。

### 声明式服务定义（`@Service` / `@rpc`）

不想手写 `Service(...)` 时，可以用声明式装饰器；它生成同一份 `Service` / `Method`
描述符，现有 `Container`、`LifecycleManager` 和协议栈无需改动：

```python
from tinysoa import Service, rpc

@Service(service_id=0x1234, name="Calc", version=(1, 0))
class CalcService:
    @rpc(method_id=0x0001)
    async def add(self, a: int, b: int) -> int:
        return a + b

    async def on_start(self) -> None:
        ...  # 资源初始化

    async def on_stop(self) -> None:
        ...  # 资源释放


descriptor = CalcService.service_descriptor()   # Service 描述符
await CalcService.start(container)              # 可选注册 + on_start + RUNNING
await CalcService.stop()                        # on_stop + STOPPED
await CalcService.reset()                       # 清理运行时（要求非 RUNNING）
```

批量启停用 `start_services` / `stop_services`，按依赖拓扑序运行 `on_start` / `on_stop`：

```python
from tinysoa import start_services, stop_services

await start_services(
    [CalcService, DashboardService],
    container,
    lifecycle=manager,          # 可选；默认用 container 建一个 manager
    instances={0x1234: calc},   # 可选；未提供的服务由 start() 构造实例
)
await stop_services([CalcService, DashboardService], lifecycle=manager)
```

启动失败会按已启动反序回滚；`stop_services` 会尝试停止所有服务后再抛出第一个错误。

传入 `lifecycle=LifecycleManager(container, ...)` 时，`start/stop` 会复用其依赖门禁、
hooks 与 `SERVICE_READY` / `SERVICE_STOPPED` 控制面事件；只传 `container` 时使用默认
manager。`stop()` 后可用 `reset()` 清理 instance / lifecycle / bind / transport /
deferred cleanup；`reset()` 不改变 FSM 状态（`TERMINATED` 仍是终态）。声明式生命周期锁
按事件循环创建，同一个 `@Service` 类可以在多个 runtime/测试循环中使用。

当前范围：`@Service` / `@rpc`、`service_descriptor()`、`service_metadata()`、
`register()`、`start()` / `stop()`、`reset()`、批量 `start_services/stop_services`；
实例复用语义待补。`eventgroup` 与 `start(bind=SomeIPBind(...))` 传输绑定
已在 2026-12 落地（publisher / subscriber），详见
[examples/someip_declarative_eventgroup/](examples/someip_declarative_eventgroup/)。
完整测试见 [tests/unit/test_declarative_service.py](tests/unit/test_declarative_service.py)、
[tests/unit/test_declarative_eventgroup.py](tests/unit/test_declarative_eventgroup.py)、
[tests/unit/test_declarative_lifecycle.py](tests/unit/test_declarative_lifecycle.py)
与 [tests/unit/test_declarative_batch_lifecycle.py](tests/unit/test_declarative_batch_lifecycle.py)。

### 完整可运行示例

把以上五步串起来就是 `examples/local_echo_service/app.py`——一个自包含的 echo 服务，跑通了 Service → EventBus → InterceptorChain → Retry/CircuitBreaker/Timeout → 事件投递的完整链路：

```bash
PYTHONPATH=.:src:third_party/pysomeip/src python -m examples.local_echo_service.app
```

```text
13:55:14 | echo service started (service_id=1)
13:55:14 | invoking echo service...
13:55:14 | event received: {'echo': 'Hello Async World', ...}
13:55:14 | response: {'echo': 'Hello Async World', ...}
13:55:14 | echo service terminated
```

### 端到端应用案例（`app/`）

`app/` 把上面的能力组合成一个可运行的订单应用（下单 → 库存 → 支付 → 通知），
并附一份开发者视角的 DX 评估。默认 `InMemoryEventBus`，无网络、无后台进程：

```bash
make -C app run                          # 3 单
make -C app run ARGS="--orders 2 --payment-failures 2"   # 观察 retry
make -C app dry-run                      # 只校验配置
make -C app test                         # 端到端测试
make -C app test-bus-switch              # 只改配置切到 TCP broker
```

`app/config/app.tcp.json` 只修改 `custom.eventbus`（`kind=tcp` +
`auto_start_broker=true`），业务服务代码不变；app 会自行启停验证用 broker，
并断言 InMemory 与 TCP broker 的业务结果一致。

覆盖声明式 `@Service/@rpc`、依赖感知生命周期、EventBus 门面、自定义拦截器、
`ServiceProxy` 的 retry/timeout/circuit-breaker、`ConfigLoader` 优先级与
Metrics/Tracing。完整的代码地图、配置说明和 DX 评分卡见
[app/README.md](app/README.md)。

### 下一步

- 看 [tests/unit/test_local_execution.py](tests/unit/test_local_execution.py) 了解**本地执行路径**
- 看 [tests/unit/test_declarative_lifecycle.py](tests/unit/test_declarative_lifecycle.py) 了解**声明式 loop-safe 锁与 reset()**
- 看 [tests/unit/test_declarative_batch_lifecycle.py](tests/unit/test_declarative_batch_lifecycle.py) 了解**批量 start_services/stop_services**
- 看 [tests/unit/test_failure_model.py](tests/unit/test_failure_model.py) 了解 **BusinessError / idempotent / retry / breaker**
- 看 [examples/local_dependency_events/](examples/local_dependency_events/) 了解**依赖事件 + 控制面**
- 看 [src/tinysoa/runtime/health_monitor.py](src/tinysoa/runtime/health_monitor.py) 与
  [tests/unit/test_health_monitor.py](tests/unit/test_health_monitor.py) 了解**健康事实**
- 看 [design/10-control-plane-governance.md](design/10-control-plane-governance.md) 了解
  **数据面/控制面边界**
- 看 `examples/local_interceptor_auth/app.py` 了解如何写**自定义拦截器**（认证 + 优先级排序 + 短路）
- 看 `examples/someip_method_signal_message/` 了解 **声明式 `@Service` + SOME/IP method 的 signal→message 封装**
- 看 `examples/someip_declarative_eventgroup/` 了解 **`eventgroup` + `start(bind=...)` 的声明式 SOME/IP 发布/订阅**
- 看 `examples/tcp_pubsub_one_pub_many_subs/` 了解 **TCPEventBus 多进程发布/订阅**
- 看 `examples/someip_pubsub_one_pub_many_subs/` 了解 **SOME/IP 跨进程发布/订阅**
- 看 `design/` 目录了解架构设计细节

## 快速开始
- Echo 服务示例：
```bash
PYTHONPATH=.:src:third_party/pysomeip/src python -m examples.local_echo_service.app --help
```
- Pub/Sub：一发布者，多订阅者：
```bash
PYTHONPATH=.:src:third_party/pysomeip/src python -m examples.tcp_pubsub_one_pub_many_subs.server --host 127.0.0.1 --port 8765
PYTHONPATH=.:src:third_party/pysomeip/src python -m examples.tcp_pubsub_one_pub_many_subs.subscriber sub-1 --topic demo.topic --host 127.0.0.1 --port 8765
PYTHONPATH=.:src:third_party/pysomeip/src python -m examples.tcp_pubsub_one_pub_many_subs.subscriber sub-2 --topic demo.topic --host 127.0.0.1 --port 8765
PYTHONPATH=.:src:third_party/pysomeip/src python -m examples.tcp_pubsub_one_pub_many_subs.publisher --topic demo.topic --count 5 --interval 1.0 --host 127.0.0.1 --port 8765
```
- 1v1 / 1vN / Nv1 本地拓扑矩阵：
```bash
make -C examples topologies
```

## 主要能力
- **声明式 API**：`@Service` / `@rpc` / `eventgroup` 生成 Service/Method/Event 描述符，
  `start(bind=SomeIPBind(...))` 绑定 SOME/IP 发布/订阅，复用 `Container` / `LifecycleManager`
- **运行时**：`Container`、`LifecycleManager`（Hook + 依赖感知启停）、`DependencyResolver`、`ServiceProxy`
- **本地执行**：`LocalServiceRegistry` / `LocalServiceInvoker`、`ServiceProxy.for_local`，
  单进程与测试无需自写 invoker
- **声明式生命周期**：`@Service` 类级描述符 + 按事件循环的 loop-safe 锁、`stop()` 后
  `reset()` 清理运行时、批量 `start_services/stop_services`（依赖序 + hooks + 回滚）；
  实例复用语义待补
- **控制面**：`InternalEventDispatcher` 强类型事实、`DependencyCoordinator` 快照+事件等待、
  `HealthMonitor` 健康事实（`SERVICE_UNHEALTHY` / 恢复 `SERVICE_READY`）
- **事件总线**：`InMemoryEventBus`（LOCAL）、TCP broker（BROKER）、`SomeIPEventBus`（PEER）；
  bus 拥有注册生命周期，应用层使用 `publisher` / `subscriber` 门面
- **SOME/IP**：`SomeIPEventBus`、`SomeIPMethodInvoker` / `SomeIPMethodDispatcher`、
  `SomeIPService` 统一 publisher/subscriber/method 门面
- **横切**：拦截器/插件（日志、指标、追踪、Auth）、Retry/Timeout/CircuitBreaker
- **失败语义**：`BusinessError` / `UnavailableError` / `DecodeError` / `RemoteError`、
  `Method.idempotent`；业务拒绝不重试、不计熔断
- **配置与观测**：`ConfigLoader` / schema（含 `eventbus` 段）、
  `create_event_bus_from_config`、Metrics/Tracing

策略使用示例：
```python
from tinysoa.policies import RetryPolicy, exponential_backoff, full_jitter

policy = RetryPolicy(max_attempts=3, backoff=exponential_backoff(0.1), jitter=full_jitter(0.05))
@policy
def fragile_call():
    ...
```

## 本地 CI 与 Agent Flow

```bash
make ci                  # pytest + ruff/black/mypy 全部阻断（默认）
make ci-advisory         # pytest 阻断，质量检查仅告警
make smoke               # examples 稳定冒烟组

# 任意 agent 适配器 + issue/task -> PR（详见 docs/agent-flow.md）
AGENT_CMD='<your-agent-command>' make agent-flow ARGS="--issue 123"
```

- CI 门禁与发布：[docs/ci-cd.md](docs/ci-cd.md)
- Agent 适配契约与流程：[docs/agent-flow.md](docs/agent-flow.md)
- Agent 工作流入口：[CLAUDE.md](CLAUDE.md)（环境/命令/skill 地图）与
  [.claude/README.md](.claude/README.md)（skills / references / scripts / agents / evolution）
- Agent 门禁脚本：
  `bash .claude/scripts/style_gate.sh`（风格）、`bash .claude/scripts/test_gate.sh`
  （测试）、`bash .claude/scripts/check_docs.sh`（文档一致性）、
  `bash .claude/scripts/check_skills.sh`（skill 治理）、
  `bash .claude/scripts/gate_selftest.sh`（门禁自测）

## 使用 uv 运行测试
如你本地使用 uv 管理环境，推荐以下两种方式运行测试：

> 提示：`pyproject.toml` 已配置 `pythonpath = ["src", "third_party/pysomeip/src"]`，pytest 自动解析，无需 `PYTHONPATH`。

- 临时工具方式（无需激活虚拟环境）：

```bash
cd tinySOA
uvx pytest -q tests
```

- 项目虚拟环境方式：

```bash
cd tinySOA
uv venv .venv
source .venv/bin/activate
uv pip install -U pytest
pytest -q tests
```

提示：如未安装 uv，可参考官方安装脚本（可选）：

```bash
curl -LsSf https://astral.sh/uv/install.sh | sh
```
