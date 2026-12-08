# 本地执行路径与客户端工厂设计

> 状态：提案（2026-12） · 目标阶段：Phase 2
> 关联：[implementation-gap.md](implementation-gap.md) §2.5、[03-api-design.md](03-api-design.md) §4、
> [01-overview.md](01-overview.md) §1.2「简单易用」

## 1. 问题

当前 `ServiceProxy` 是唯一的客户端调用入口，但构造它必须同时提供
`Service` 描述符、`ServiceInvoker` 和 `ServiceProxyConfig`：

```python
proxy = ServiceProxy(service, invoker, config)
```

框架内的 `ServiceInvoker` 实现只有 `SomeIPMethodInvoker`；`ServiceRegistry` ABC
也没有本地实现。直接后果：

- 单进程应用和测试无法直接使用 `ServiceProxy` 的拦截器、重试、超时、熔断语义，
  必须自己写一个进程内 invoker（约 100 行）；
- `ServiceProxy` 不校验目标服务的运行状态，stop 之后仍可能调用到旧实例；
- 本地调用的 `headers` / `timeout` / `cancellation` 语义没有契约；
- 客户端的装配代码分散在业务侧，难以形成一致的观测与测试基线。

这不是“缺少一个功能”，而是**默认开发路径（单进程）没有被设计**。TinyMart
应用案例反推的绝大多数胶水代码都集中在这里。

## 2. 目标与非目标

### 目标

1. 让单进程应用与测试**不写 invoker 适配层**即可使用 `ServiceProxy`。
2. 本地路径复用现有 `ServiceProxy` 的拦截器链、Retry/Timeout/CircuitBreaker，
   不引入第二套调用语义。
3. 明确本地调用的状态检查、错误传播、超时、取消、headers 与并发契约。
4. 提供客户端工厂，把“描述符 + 注册表 + 配置”的装配收口到框架。
5. 保持远程 invoker（SOME/IP/TCP）完全不受影响。

### 非目标

- 不实现跨进程发现、负载均衡或连接管理（见
  [02-core-components.md](02-core-components.md)）。
- 不替代 `SomeIPMethodInvoker`，也不把 SOME/IP 细节渗入本地路径。
- 不做代码生成客户端；工厂只负责装配，不负责生成类型。

## 3. 设计

### 3.1 概念

| 概念 | 职责 |
|---|---|
| `LocalServiceBinding` | `Service` 描述符 + 实现实例 + 可选实例名 |
| `LocalServiceRegistry` | `ServiceRegistry` 的进程内实现：绑定、查找、列举；不联网 |
| `LocalServiceInvoker` | `ServiceInvoker` 的进程内实现：解析 selector、检查状态、调用实例方法 |
| `ServiceProxyFactory` | 从描述符/注册表/配置构造 `ServiceProxy`，统一本地与远程装配 |

`LocalServiceRegistry` 只持有**实例引用**，不持有全局类元数据；同一个服务可以有
多个绑定（多实例），由 registry 的键显式区分，避免回到声明式元数据的类级全局状态
（见 [12-declarative-lifecycle.md](12-declarative-lifecycle.md)）。

### 3.2 调用契约

**service selector**：`int`（service id）、`str`（服务名，必须唯一）、`Service`
（描述符）。找不到时抛 `NotFoundError`。

**method selector**：`int`（method id）、`str`（方法名）、`Method`。找不到时抛
`NotFoundError`。

**payload**：

| payload | 调用方式 |
|---|---|
| `None` | `handler()` |
| `Message` | 用 `message.payload`，按下面规则处理 |
| `Mapping` | `handler(**dict(payload))` |
| 其他 | `handler(payload)`（单参数） |

**状态检查**：调用前检查目标 `Service.status is RUNNING`。未运行抛
`UnavailableError`（新增错误类型，见 [13-failure-model.md](13-failure-model.md)，
Phase 2 前可暂用 `StateError`）。这样 stop 后的旧句柄不会偷偷执行。

**headers**：本地调用不把 headers 注入方法参数；headers 保留在 `Message` 上，
对拦截器可见。需要方法级上下文的场景由后续 `CallContext`（Phase 2）承担。

**timeout**：由 `ServiceProxy` 拥有；invoker 接受并忽略 timeout 参数。取消
（`asyncio.CancelledError`）原样向上传播，invoker 不吞、不转成业务结果。

**错误**：invoker 不捕获业务/基础设施异常，原样抛给 `ServiceProxy`。重试、熔断、
错误分类属于代理/策略层，不属于 invoker。

**并发**：调用状态只存在于本次调用的局部变量；registry 查找与实例方法调用可并发。
不引入共享可变调用状态。

**观测**：`service.name` / `method.name` / `method.id` 与远程路径一致，拦截器
无需区分本地/远程。

### 3.3 API 草案

```python
from tinysoa import ServiceProxy
from tinysoa.runtime import LocalServiceBinding, LocalServiceRegistry

registry = LocalServiceRegistry()
registry.bind(InventoryService.service_descriptor(), inventory)

proxy = ServiceProxy.for_local(
    InventoryService.service_descriptor(),
    registry=registry,
    config=ServiceProxyConfig(
        timeout=0.5,
        max_attempts=1,
        interceptors=(metrics, tracing),
    ),
)
result = await proxy.call("reserve", {"order_id": "o-1", "sku": "A", "quantity": 1})
```

客户端工厂也可以直接接收 `Container` + 实例表：

```python
factory = ServiceProxyFactory(container, instances={SERVICE_ID_ORDER: order})
proxy = factory.local(OrderService.service_descriptor(), config)
```

### 3.4 与现有结构的关系

- `ServiceProxy` 构造签名保持不变；`for_local(...)` 是新增的类方法/工厂入口。
- `SomeIPMethodInvoker` 继续实现 `ServiceInvoker`；本地与远程共享
  `ServiceProxy` 的拦截器与策略层。
- `ServiceRegistry` ABC 不修改；新增 `LocalServiceRegistry` 实现。
- 声明式服务只要绑定实例，就能被本地 invoker 调用；不需要修改描述符结构。

### 3.5 迁移

1. 先落 `LocalServiceInvoker` + `LocalServiceRegistry`（最小可用）。
2. 增加 `ServiceProxy.for_local` / `ServiceProxyFactory`。
3. 应用侧删除自写 invoker；测试直接用工厂。
4. 在 `examples/` 增加一个“本地 ServiceProxy”最小案例，作为回归基线。

## 4. 验收标准

1. 单进程服务 A 可以通过 `ServiceProxy.for_local` 调用服务 B，**不手写 invoker**。
2. 目标服务非 `RUNNING` 时调用抛 `UnavailableError`/`StateError`，不执行实例方法。
3. 超时由代理触发；取消原样传播；invoker 不捕获异常。
4. headers 对拦截器可见，但不进入方法参数（除非未来 `CallContext` 提供）。
5. 同一进程内两个 `AppRuntime`/两个事件循环可以各自使用本地代理，无类级锁冲突。
6. 现有 `SomeIPMethodInvoker` / `ServiceProxy` 远程语义不变。

## 5. 未决问题

1. `LocalServiceRegistry` 是否应默认从 `Container` 自动绑定实例？`Container` 当前只
   存描述符，不存实例；需要明确是否扩展 `Container` 或引入独立实例表。
2. 本地调用是否应在 tracing 中标记 `peer.local` 或独立 topology？
3. 多实例（同一 `service_id` 多实例）时 selector 如何消除歧义：实例名、`instance_id`
   还是显式绑定句柄？
4. `UnavailableError` 的落点：`core/errors.py` 新增，还是先复用 `StateError` 并在
   Phase 3 统一错误层时迁移？
