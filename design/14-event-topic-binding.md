# 事件-topic 绑定与 EventBus 配置段设计

> 状态：提案（2026-12） · 目标阶段：Phase 2/3
> 关联：[03-api-design.md](03-api-design.md) §3、[06-configuration.md](06-configuration.md)、
> [docs/someip-service-architecture.md](../docs/someip-service-architecture.md)、
> [11-local-execution.md](11-local-execution.md)、[13-failure-model.md](13-failure-model.md)

## 1. 问题

当前“事件”有两个互不相通的命名空间：

1. `@Service(events=[Event("order_confirmed", 1)])` / `eventgroup(...)` 是
   **服务元数据**，用于 SOME/IP event id / eventgroup；
2. `bus.publisher("order.confirmed")` / `bus.subscriber("order.confirmed", ...)`
   是 **EventBus topic**，由应用手写字符串。

两者没有映射规则，直接后果：

- 应用要自己维护 `ORDER_CONFIRMED_TOPIC` 常量，并与 `@Service` 的事件名手动对齐；
- publisher 与 subscriber 使用不同 topic 字符串时，框架无法发现；
- SOME/IP 需要 `service_id/instance_id/eventgroup_id/event_id`，这些身份只能写在
  `custom` 或业务代码里；
- `Config` schema 没有 `eventbus` 段，`EventBusConfig` / `TopicBinding` 已存在却
  无法从标准配置加载，也没有嵌套环境变量映射；
- `0/1` 被启发式解析成 bool、缺失配置文件被静默忽略，都会让“总线配置”出错时
  难以定位。

## 2. 目标

1. **一个绑定表**：应用只写逻辑事件名/topic；传输身份由配置提供。
2. **双向一致**：publisher 与 subscriber 使用同一张表；topic ↔ 传输身份双向可查。
3. **配置进 schema**：`eventbus` 成为 `Config` 的一等段，支持文件/环境/override。
4. **可诊断**：重复 topic、缺失 ID、非法 L4、嵌套 env 错误都在加载期报错。
5. **迁移平滑**：保留 `EventBusConfig` / `TopicBinding` / `create_event_bus`，
   业务代码不感知传输。

## 3. 设计

### 3.1 事件与 topic 的绑定

建议给 `Event` 增加可选的 `topic` 字段（默认值由定义期解析）：

```python
class Event:
    name: str
    id: int
    topic: Optional[str] = None   # 未设置时: f"{service.name}.{name}"
```

`@Service` 在生成描述符时构建 `TopicMap`：

```text
event_name ──┬── Event.id (SOME/IP event id)
             └── topic (EventBus topic)
```

`EventGroup` 的多个 Event 各自带 topic；eventgroup id 仍由 `TopicBinding` 的
`eventgroup_id` 提供。对于 InMemory/TCP，`service_id/eventgroup_id` 等字段可忽略，
但 topic 必须存在。

应用侧只使用事件名：

```python
@Service(...)
class OrderService:
    confirmed = eventgroup(id=1, events=[Event("confirmed", 1, topic="order.confirmed")])

# runtime 注入的 emit 使用事件名，由 TopicMap 解析 topic
await self.emit("confirmed", payload)
```

也允许显式使用 topic：

```python
publisher = bus.publisher("order.confirmed")
```

两者必须解析到同一个 topic；框架在启动时校验 `TopicMap` 与 `bus` 的绑定表一致。

### 3.2 `eventbus` 配置段

`Config` 增加：

```yaml
eventbus:
  kind: inmemory | tcp | someip
  options:
    host: 127.0.0.1
    port: 8765
    connect_timeout_s: 2.0
  bindings:
    - topic: order.confirmed
      options:
        service_id: 0x2003
        instance_id: 0x0001
        eventgroup_id: 0x0001
        event_id: 0x0001
        l4_protocol: UDP
```

规则：

- `kind` 必填或默认 `inmemory`；未知值在加载期报错。
- `bindings` 对 SOME/IP 必须非空；InMemory/TCP 可为空。
- `topic` 必须唯一；缺失 service/instance/eventgroup/event id 或越界报错。
- `options` 的传输解释交给 `create_event_bus`，schema 只校验类型/范围。

### 3.3 环境变量与解析

建议采用**显式嵌套映射**，而不是启发式猜测：

| 环境变量 | 目标 |
|---|---|
| `TINYSOA_EVENTBUS_KIND` | `eventbus.kind` |
| `TINYSOA_EVENTBUS_OPTIONS__HOST` | `eventbus.options.host` |
| `TINYSOA_EVENTBUS_OPTIONS__PORT` | `eventbus.options.port` |
| `TINYSOA_EVENTBUS_BINDINGS` | JSON 字符串，整体解析为 bindings 列表 |

规则：

- `__` 表示嵌套层级；单 `_` 保留给字段名（如 `connect_timeout_s`）。
- 列表型配置只接受 JSON 字符串或文件/override，不做逐项环境变量展开。
- 整数字段按 schema 类型解析：`0`/`1` 是整数，不做 bool 启发式。
- 显式传入的配置文件不存在时抛 `ValidationError`，不静默回退到默认值。

### 3.4 与运行时/工厂的关系

- `create_event_bus(EventBusConfig)` 仍是唯一工厂；schema 的 `eventbus` 段在加载后
  转换为 `EventBusConfig`。
- `AppRuntime`/服务 runtime 从 `TopicMap` 自动注册 publisher/subscriber，不需要
  应用写 topic 常量。
- 若应用显式创建 `bus.publisher(topic)`，`bus` 只做 topic 匹配；`TopicMap` 负责
  “事件名 → topic → 传输身份”的解析。
- `SomeIPService` / `EventBus` 的 publish/subscribe 必须共用同一 matcher（TS15）。

### 3.5 迁移

1. 先在 `Config` 增加 `eventbus`，`custom.eventbus` 标记 deprecated。
2. `ConfigLoader` 增加嵌套 env/JSON 列表/整数解析/缺失文件报错。
3. `Event` 增加可选 `topic`；未设置时使用默认命名。
4. `@Service` 生成 `TopicMap`；运行时自动注册事件 publisher/subscriber。
5. 应用删除手写 topic 常量；`EventBusConfig` 兼容旧构造。

## 4. 验收标准

1. `@Service(events=...)` 的每个事件都能解析出唯一 topic 与（SOME/IP 场景）event id。
2. publisher 与 subscriber 使用同一绑定表；topic ↔ 传输身份双向一致。
3. `Config` 有 `eventbus` 段；文件/环境/override 均可配置。
4. 嵌套 env、JSON bindings、`0/1` 整数、缺失文件都有明确行为与测试。
5. SOME/IP 缺少 binding、重复 topic、非法 L4 在加载期报错。
6. 单进程应用不需要手写 `ORDER_*_TOPIC` 常量。

## 5. 未决问题

1. `Event.topic` 默认命名用 `service.name.event.name` 还是 `service_id/event_id`？
   前者可读，后者稳定；建议前者，冲突时要求显式 `topic`。
2. 一个 eventgroup 内多个事件是否允许同一 topic 不同 event id？需要明确唯一性规则。
3. `TINYSOA_EVENTBUS_BINDINGS` 的 JSON 字符串是否足够，还是需要专门的
   `TINYSOA_EVENTBUS_BINDINGS_FILE`？
4. `custom.eventbus` 的 deprecated 周期与迁移警告策略。
