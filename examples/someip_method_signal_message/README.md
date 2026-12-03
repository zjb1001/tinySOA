# SOME/IP Signal → Message Method Call

拓扑：`PEER`。客户端把原始 **signal**（车速、电池温度、车门状态）封装成
`SignalMessage` 信封，通过 SOME/IP **method** `ingest_signal` 发给声明式
`@Service` 服务端；服务端解码、保存，并可用 `get_last_signal` 查询。

## Signal 与 Message

```text
SignalReading ──encode_signal_message──► SignalMessage ──to_payload──► JSON
              ◄──decode_signal_message── SignalMessage ◄──from_payload── JSON
```

| 层 | 字段 | 说明 |
|---|---|---|
| `SignalReading` | `name`, `value`, `unit`, `quality`, `timestamp_ms` | 原始信号样本 |
| `SignalMessage` | `message_id`, `schema_version`, `source`, `signal` | 跨方法边界的信封 |
| payload | 上述字段的 JSON 对象 | SOME/IP method 的 JSON body |

示例 payload：

```json
{
  "message_id": "0b0d...",
  "schema_version": 1,
  "source": "speed-sensor",
  "signal": {
    "name": "vehicle_speed",
    "value": 42.5,
    "unit": "km/h",
    "quality": "good",
    "timestamp_ms": 1760000000000
  }
}
```

## 关联点（Client ↔ Server）

- 设计期：双方共享 `SignalIngestContract` 的 `@Service` / `@rpc` 元数据：
  `SERVICE_ID=0x5555`、`INSTANCE_ID=0x0001`、`METHODS`。
- 运行期：Server 的 SD Offer 广播 `0x5555:0x0001`；Client 的
  `SomeIPMethodInvoker._discover()` 监听同一对 `(service_id, instance_id)`，
  从 Offer 中解析实际 IP/端口后发送 REQUEST。
- 所以 client 代码里没有 server 地址：关联键是 service identity，SD 负责解析地址。

运行时会打印两行可对照的绑定：

```text
server binding: service_id=0x5555 instance_id=0x0001 methods={'ingest_signal': 1, 'get_last_signal': 2} port=30990
client binding from SignalIngestContract: signal_ingest service_id=0x5555 instance_id=0x0001 methods=[ingest_signal=0x0001, get_last_signal=0x0002] server_port=30990 local_port=31000
```

## 方法

| 方法 | ID | 说明 |
|---|---|---|
| `ingest_signal` | `0x0001` | 解码 message，保存 signal，返回 ack（含原 `message_id`） |
| `get_last_signal` | `0x0002` | 按 `name` 查询最后一次 signal |

服务：`service_id=0x5555`，`instance_id=0x0001`。Server 是声明式
`@Service` / `@rpc` 服务；`on_start` 从 `service_descriptor()` 派生
`SomeIPServiceBinding` 并注册同一个 `@rpc` 方法。

## 声明式契约与客户端代理

方法名 / ID 只在 `SignalIngestContract` 上声明一次：

```python
@Service(service_id=0x5555, name="signal_ingest", version=(1, 0))
class SignalIngestContract:
    @rpc(method_id=0x0001)
    async def ingest_signal(self, payload: dict) -> dict: ...

    @rpc(method_id=0x0002)
    async def get_last_signal(self, payload: dict) -> dict: ...
```

Server 继承契约并实现方法体；Client 用 `DeclarativeServiceClient` 从契约描述符
生成同名方法：

```python
client = DeclarativeServiceClient(SignalIngestContract, local_port=31000)
await client.start()
ack = await client.ingest_signal(message.to_payload())
last = await client.get_last_signal({"name": "vehicle_speed"})
```

`client.ingest_signal(...)` / `client.get_last_signal(...)` 不是手写的；它们来自
`SignalIngestContract.service_descriptor()`。底层 `SomeIPService` 只负责 SD 与
REQUEST/RESPONSE 传输。

## 目录

```text
someip_method_signal_message/
  signal_contract.py    SignalReading / SignalMessage / @Service contract / client proxy
  server.py             继承 SignalIngestContract，on_start 绑定 SomeIPService
  client.py             signal → message → client.ingest_signal(...) / get_last_signal(...)
  tmux.sh               左: Server / 右: Client
  Makefile              start/stop/status/logs/smoke/tmux/clean
```

## 运行

```bash
export PYTHONPATH="$PWD:$PWD/src:$PWD/third_party/pysomeip/src"

# 终端 1
python -m examples.someip_method_signal_message.server

# 终端 2
python -m examples.someip_method_signal_message.client
```

## Make 快捷方式

```bash
make -C examples smoke-signal-message   # Server → Client 3 个 signal + 3 次查询
make -C examples tmux-signal-message    # tmux 双窗格
```

## 观察点

- Server 日志出现 SD Offer，并逐条打印 `ingest signal=... source=... message_id=...`。
- Client 先打印 `client binding from SignalIngestContract: ... service_id=0x5555 ...`。
- Client 再打印 `SEND ingest_signal (0x0001) service=0x5555:0001 ... payload={...}`，然后打印 PASS。
- Client 最后用 `get_last_signal` 校验服务端保存的值与 `SignalReading` 一致。
- 方法调用是 unicast REQUEST/RESPONSE，不经过 broker。
