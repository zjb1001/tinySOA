# 声明式生命周期作用域与批量启停设计

> 状态：提案（2026-12） · 目标阶段：Phase 2
> 关联：[04-lifecycle.md](04-lifecycle.md)、[03-api-design.md](03-api-design.md)、
> [10-control-plane-governance.md](10-control-plane-governance.md)、
> [11-local-execution.md](11-local-execution.md)

## 1. 问题

当前 `@Service` 的运行时状态全部挂在**类级** `DeclarativeServiceMetadata` 上：

- 描述符状态、`instance`、`lifecycle`、`bind`、`transport`、`bound_eventgroups`、
  `asyncio.Lock` 都由类共享；
- `stop()` 后不清空 `instance`，下一次 `start()` 会复用旧实例；
- `asyncio.Lock` 在装饰时创建，第一次使用时绑定事件循环，导致第二个测试/第二个
  runtime 可能报 “bound to a different event loop”；
- `LifecycleManager.astart_all()/astop_all()` 只操作描述符，不运行声明式实例的
  `on_start/on_stop`；
- 不能给同一次批量启动显式注入不同实例，也不支持多 runtime/测试隔离。

这不是实现细节问题：它决定了声明式服务能否用于多实例、测试和长驻应用。TinyMart
案例不得不固定 module 级事件循环、逐类 `start/stop`，就是该作用域设计的直接后果。

## 2. 目标

1. **定义与运行时分离**：类级只保留不可变定义；状态、锁、实例、传输全部按运行时
   作用域隔离。
2. **批量启停与 hooks 一致**：`start_all/stop_all` 必须按依赖顺序运行
   `on_start/on_stop`，并发布控制面事实。
3. **事件循环安全**：不在类级创建 `asyncio` 原语；锁在运行中的循环内创建。
4. **实例显式化**：启动时显式传实例；stop 后默认丢弃实例，下一次启动创建新实例，
   除非调用方显式复用。
5. **兼容现有 API**：`service_descriptor()` 继续返回不可变描述符；保留单实例便捷
   路径，但语义改为“绑定到某个运行时”。
6. **可测试**：提供显式 reset/terminate 语义，测试不需要 module 级事件循环。

## 3. 设计

### 3.1 两层模型

| 层 | 生命周期 | 内容 |
|---|---|---|
| `ServiceDefinition` | 类级、不可变 | service_id/name/version、methods、events、eventgroups、dependencies、工厂 |
| `ServiceRuntime` | 实例/管理器级、可变 | status、instance、lifecycle、lock、transport、bind、bound eventgroups、cleanup tasks |

`ServiceDefinition` 由 `@Service` 在装饰时生成，只用于 schema/SD/元数据查询。
`ServiceRuntime` 在 `start()` 时创建，由 `LifecycleManager` 或显式 runtime registry
持有；锁在创建 runtime 的循环内构造。

### 3.2 运行时键

推荐以 `(definition, lifecycle/container)` 作为运行时键，单实例场景默认一个
runtime；多实例场景允许 `(definition, instance_id, container)`。不把 runtime 挂在
类上。`service_descriptor()` 返回 definition；状态查询通过
`runtime_status(...)` 或 manager 视图完成。

### 3.3 启停顺序

`start`：

1. 解析/创建 runtime（锁、实例）；
2. `LifecycleManager.ensure_dependencies`；
3. 运行实例 `on_start`（失败则回滚 runtime 与容器注册）；
4. 描述符 `register/start`，发布 `SERVICE_READY`；
5. 绑定传输（若 `bind`），失败则回滚。

`stop`：

1. 进入 `STOPPING`（Phase 3 FSM）；
2. 运输层停止/注销；
3. 运行实例 `on_stop`；
4. 描述符 `STOPPED`，发布 `SERVICE_STOPPED`；
5. 清理 runtime；默认丢弃 instance；`TERMINATED` 不可再启动。

`start_all(container, instances, lifecycle)`：

- 用 `DependencyResolver.startup_order()` 排序；
- 对每个定义调用同一 `start` 路径（含 `on_start`）；
- 任一步失败：按已启动反序 `stop_all` 回滚；
- `stop_all` 反序运行 `on_stop`，发布事实。

### 3.4 锁与并发

- runtime 内的锁在 `start` 调用栈中创建；禁止在类/装饰阶段创建。
- 同一 runtime 的 start/stop 串行；不同 runtime 可并行（不同循环/不同容器）。
- 事件循环绑定错误应表现为显式 `StateError`（“runtime belongs to another loop”），
  而不是底层锁异常。
- 测试提供 `reset_runtime(...)`/`terminate_runtime(...)`；不要求固定 module loop。

### 3.5 重启与终止

| 起点 | 操作 | 结果 |
|---|---|---|
| `RUNNING` | `stop` | `STOPPED`，runtime 保留但实例可丢弃 |
| `STOPPED` | `start` | 复用或新建 runtime；默认新实例 |
| `STOPPED`/`RUNNING` | `terminate` | `TERMINATED`，runtime 不可再启动 |
| 任意 | `reset`（测试专用） | 清理 runtime，不进入业务 FSM |

`TERMINATED` 仍是终态；`reset` 只清理测试/运行时资源，不伪造业务状态迁移。

### 3.6 API 草案

```python
# 单实例便捷路径（兼容）
descriptor = await InventoryService.start(instance=inventory, lifecycle=manager)

# 批量启动：显式实例 + on_start/on_stop
await OrderService.start_all(
    container,
    instances={SERVICE_ID_INVENTORY: inventory, SERVICE_ID_ORDER: order},
    lifecycle=manager,
)
await OrderService.stop_all(lifecycle=manager)

# 状态查询不再依赖类级 status
status = OrderService.runtime_status(instance=order)
```

### 3.7 与现有实现的关系

- `ServiceDefinition` 复用现有 `Service` 描述符；`Method/Event` 不变。
- `DeclarativeServiceMetadata` 拆成 definition + runtime 两部分；旧字段保留兼容视图，
  但不再承载运行时可变状态。
- `LifecycleManager` 增加“声明式 runtime 适配器”或 hooks，使 `a*_all` 能运行实例
  hooks；不改变同步 `start_all` 的既有语义，除非显式选择新路径。
- `SomeIPBind`/transport 绑定移到 runtime，避免多 runtime 互相覆盖。

## 4. 验收标准

1. 同一 `@Service` 类在两个容器/两个事件循环上各启动一个 runtime，互不影响。
2. `start_all` 按依赖顺序运行所有实例的 `on_start`；`stop_all` 反序运行 `on_stop`。
3. 类上不再有 `asyncio.Lock`；第二个测试不需要 module 级事件循环。
4. `stop` 后默认丢弃实例；再次 `start` 使用新实例，除非显式复用。
5. `TERMINATED` runtime 不可重启；`STOPPED` 可重启。
6. `service_descriptor()` 仍返回不可变定义；现有 schema/SD 调用不破坏。
7. 控制面 READY/STOPPED/DEPENDENCY_* 事件顺序与批量启停一致。

## 5. 未决问题

1. 是否允许同一容器内同一 `service_id` 多实例？若允许，`Container` 需要实例级索引
   还是引入独立 runtime registry？
2. 旧 API `service_descriptor().status` 是否保留为“默认 runtime 视图”，还是直接
   废弃并迁移调用方？
3. 同步 `start_all()` 与声明式 hooks 的兼容策略：保持“不跑 hooks”的旧语义，还是
   统一为“同步路径也跑同步 hooks”？
4. `reset` 是否进入公共 API，还是仅测试工具？
