# TCP 协议与连接管理设计

> 状态：提案（2026-12） · 目标阶段：Phase 3
> 关联：[02-core-components.md](02-core-components.md) §3.3、[07-monitoring-tracing.md](07-monitoring-tracing.md)、
> [13-failure-model.md](13-failure-model.md)、[implementation-gap.md](implementation-gap.md) §2.3

## 1. 问题

当前 `TCPEventBus` / `TCPEventBusBroker` 是开发/演示可用的最小实现，但缺少协议级设计：

- `TCPMessageStream.open()` 直接 `asyncio.open_connection`，**没有连接超时**；对端不响应
  时客户端会无限等待（WSL2 loopback 实测可复现）。
- 没有重连/退避/重订阅；broker 重启后客户端不会自动恢复。
- 没有背压/写超时/慢消费者策略；broker fan-out 可能阻塞发布者。
- 没有心跳/空闲超时；半开连接无法及时发现。
- 停止流程没有 drain 语义；关闭顺序未定义。
- 没有 TCP 版设计文档，配置项（connect/reconnect/backpressure）无处定义。

应用只能自己在 `bus.start()` 外包 `wait_for`，这不是框架该让应用承担的职责。

## 2. 目标

1. **有界连接**：连接建立必须有可配置超时，失败返回 `UnavailableError`。
2. **可恢复**：客户端支持指数退避重连与 topic 重订阅；发布/丢弃策略显式。
3. **有背压**：写队列有界；慢消费者不会无限拖住发布者。
4. **可观测**：连接状态、重连、丢弃、队列深度进入 metrics/tracing。
5. **优雅关闭**：停止接受新消息，drain 后关闭；`stop()` 幂等。
6. **保持简单**：继续用 newline-delimited JSON 帧；不引入外部 broker 依赖。

## 3. 设计

### 3.1 角色与帧

- 角色：`TCPEventBusBroker`（中心 relay）+ `TCPEventBus`（客户端，`BrokerEventBus +
  TCPMessageStream`）。
- 帧：一行一个 UTF-8 JSON 对象；`action` 区分 `publish` / `subscribe` /
  `unsubscribe` / `ping` / `pong` / `error`。
- 版本：帧内可选 `v: 1`；不兼容变更走新 action，不静默改语义。
- 顺序：单连接内保序；跨连接不保证全局顺序。

### 3.2 连接生命周期

```text
DISCONNECTED ──connect(timeout)──> CONNECTED ──stop──> CLOSED
      ▲                                │
      └──── reconnect(backoff) ◀───────┘ (unexpected loss)
```

- `connect_timeout_s` 默认 2.0s；`asyncio.wait_for(open_connection, ...)`。
- 连接失败/超时抛 `UnavailableError`（见 [13-failure-model.md](13-failure-model.md)）。
- 客户端 `start()` 只负责建立连接与启动 reader task；失败不得留下半开资源。
- `stop()` 幂等：取消 reader、关闭 writer、等待 `wait_closed()`，忽略重复关闭。

### 3.3 重连与重订阅

- 触发：reader EOF/OSError/心跳超时。
- 策略：指数退避 + 抖动；`max_reconnect_attempts`（0 = 不重连）；
  `reconnect_backoff_s`、`reconnect_max_delay_s`。
- 重连成功后按本地订阅表重新发送 `subscribe`。
- 发布侧策略显式三选一：
  - `fail_fast`：连接不可用直接抛 `UnavailableError`；
  - `drop`：丢弃并计数 `tcp_publish_dropped_total`；
  - `queue`：进入有界队列，队列满按 `drop` 处理并计数。
  默认 `fail_fast`，避免静默丢事件。

### 3.4 背压与写超时

- 每个连接一个有界发送队列（`send_queue_size`，默认 1024）。
- 写操作 `drain()` 加 `write_timeout_s`；超时视为连接故障，进入重连。
- broker fan-out 使用每客户端队列；一个慢客户端不得阻塞其他客户端。
- 队列深度/丢弃/写超时进入 metrics。

### 3.5 心跳与空闲

- 客户端每 `heartbeat_interval_s` 发 `ping`；`heartbeat_timeout_s` 内未收到
  `pong` 视为断线。
- broker 对空闲客户端按 `idle_timeout_s` 关闭（可选）。
- 心跳帧不进入业务 topic。

### 3.6 关闭语义

1. 标记 `STOPPING`，停止接受新 publish/subscribe；
2. 取消 reader task；
3. 尝试 drain 发送队列（受 `shutdown_timeout_s` 限制）；
4. 关闭 writer 并 `wait_closed()`；
5. 清理订阅/注册状态；`stop()` 可重复调用。

### 3.7 配置

```yaml
eventbus:
  kind: tcp
  options:
    host: 127.0.0.1
    port: 8765
    connect_timeout_s: 2.0
    write_timeout_s: 1.0
    send_queue_size: 1024
    reconnect_backoff_s: 0.1
    reconnect_max_delay_s: 5.0
    max_reconnect_attempts: 10
    heartbeat_interval_s: 5.0
    heartbeat_timeout_s: 15.0
    publish_on_disconnect: fail_fast   # fail_fast | drop | queue
```

配置进入 `eventbus.options`（见 [14-event-topic-binding.md](14-event-topic-binding.md)），
由 `create_event_bus` 校验范围。

### 3.8 观测

- `tcp_connected`（gauge）、`tcp_reconnect_total`、`tcp_publish_dropped_total`、
  `tcp_send_queue_depth`、`tcp_write_timeout_total`。
- tracing 标记 `peer.tcp` 与 `connection.id`；重连事件作为 span event。
- 错误走 `UnavailableError`，不伪装成业务结果。

## 4. 验收标准

1. 无 broker 时 `bus.start()` 在 `connect_timeout_s` 内失败，不无限挂起。
2. broker 重启后客户端按退避重连并恢复订阅；发布策略符合配置。
3. 慢消费者不阻塞 broker 对其他客户端的 fan-out；队列有界。
4. `stop()` 幂等，reader/writer/队列全部释放。
5. 心跳超时能触发重连；心跳帧不影响业务 topic。
6. 连接/重连/丢弃/队列深度/写超时可在 metrics 中观察。

## 5. 未决问题

1. `publish_on_disconnect=queue` 的队列持久化是否需要？本提案默认内存有界队列。
2. 是否需要 broker 侧认证/TLS（Phase 4 安全加固）？
3. 是否需要消息 ack/at-least-once？当前设计是 at-most-once；改语义需新协议版本。
4. 跨连接全局顺序是否需要在协议中声明“不保证”，避免应用误用？
