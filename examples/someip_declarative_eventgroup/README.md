# someip_declarative_eventgroup — 声明式 `@Service` + SOME/IP eventgroup

演示 `@Service` / `eventgroup` / `start(bind=...)` 如何把声明直接落到
`SomeIPService` / `SomeIPEndpoint` 上，不需要手写 eventgroup id 或端口绑定。

```python
@Service(service_id=0x5656, instance_id=0x0001, version=(1, 0))
class StatusContract:
    status = eventgroup(id=0x0001, events=[Event("status", 0x0001)])

    @rpc(method_id=0x0001)
    async def get_status(self, payload: dict) -> dict: ...

# publisher：启动即声明 eventgroup + 注册 METHOD
await StatusPublisher.start(bind=SomeIPBind(local_ip="127.0.0.1", port=30995))
instance.status.values[0x0001] = b'{"state": "ready"}'
await instance.status.notify_once(events=[0x0001])

# subscriber：同一份声明，自动订阅并分发 (event_id, payload)
@Service(service_id=0x5656, instance_id=0x0001, version=(1, 0))
class StatusSubscriber(StatusContract):
    async def on_status(self, event_id: int, payload: bytes) -> None: ...

await StatusSubscriber.start(bind=SomeIPBind(is_publisher=False))
```

要点：

- `eventgroup(id=..., events=[...])` 是类属性描述符；类访问返回声明，实例访问返回
  `BoundEventGroup`（`.values` + `await notify_once(...)`）。
- `start(bind=SomeIPBind(...))` 在 `on_start` 之后、服务进入 RUNNING 之前建立传输；
  `stop()` 依次执行 `on_stop`、发布 STOPPED，然后关闭传输；`LifecycleManager`
  的 `astop_all()` / `aterminate_all()` 会等待异步 stop hook 完成传输清理。
  manager 驱动的启动不会自动绑定传输：已配置 bind 的服务若没有活动传输会明确
  报错，请改用 `Service.start(bind=...)`。
- 生命周期 hook 安装在启动时使用的那个 `LifecycleManager` 实例上；同一
  `Container` 上另建的 manager 不会自动接管传输清理（已知限制）。
- publisher 会自动把 `@rpc` 方法和 eventgroup 注册到共享 endpoint；subscriber 侧
  要求每个 eventgroup 有 `on_<属性名>(event_id, payload)` 处理器，缺失时在建立
  socket 之前报错。
- 订阅端回调携带 `event_id`（`method_id & 0x7FFF`），因此一个事件组可以安全承载
  多个事件。

## 运行

```bash
make                 # 帮助
make start           # 后台启动 publisher + subscriber
make logs            # tail 日志
make smoke           # 端到端冒烟
make tmux            # tmux 双窗格
make stop            # 停止
```

单独运行：

```bash
PYTHONPATH=.:src:third_party/pysomeip/src \
  python -m examples.someip_declarative_eventgroup.publisher --count 20 --interval 1
PYTHONPATH=.:src:third_party/pysomeip/src \
  python -m examples.someip_declarative_eventgroup.subscriber --want 3 --timeout 40
```

> SOME/IP SD 收敛需要数秒；subscriber 的 `--timeout` 默认 40s。WSL2 loopback
> 偶有不稳定，失败时请先确认没有残留进程占用 30995/udp。
