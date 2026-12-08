# 失败、取消与幂等模型设计

> 状态：提案（2026-12） · 目标阶段：Phase 2（错误层）/ Phase 3（可观测性）
> 关联：[03-api-design.md](03-api-design.md) §6、[05-interceptors-plugins.md](05-interceptors-plugins.md) §1.4/§2.4、
> [07-monitoring-tracing.md](07-monitoring-tracing.md)、[11-local-execution.md](11-local-execution.md)

## 1. 问题

当前框架里“失败了”有三套互不一致的语义：

- `policies.retry.RetryError` 对**所有**终止异常统一包装，即使异常不可重试；
- `policies.timeout.TimeoutError` 是策略私有类型，不是 `core/errors.py` 的统一错误；
- `CircuitBreaker` 把所有异常都计为失败，且位于 retry 内层，失败会跨调用累积；
- 业务拒绝（库存不足、支付被拒）与基础设施故障没有类型级区分；
- `ServiceProxy` 的超时在拦截器链外取消协程，`CancelledError` 不经过业务
  `except Exception`，补偿逻辑容易被跳过；
- `@rpc` 的幂等标注只存在于设计文档，`Method` 模型没有该字段，retry 无法据此决策。

结果是应用层只能靠 `__cause__` 链猜错误类型、自己写补偿、把业务拒绝伪装成结果 dict。
这不是应用该承担的职责。

## 2. 目标

1. **统一错误层**：框架错误集中在 `core/errors.py`，有明确继承关系与语义。
2. **业务/基础设施分离**：Expected business outcomes 不被 retry/breaker 当作故障。
3. **重试可判定**：基于异常类型 + 方法幂等性 + 策略配置，而不是“catch 一切”。
4. **取消有契约**：取消必须原样传播；补偿/清理必须有 cancellation-safe 写法。
5. **熔断作用域显式**：per-call / per-proxy / per-run 由配置决定，失败计数口径明确。
6. **观测一致**：超时/取消/业务拒绝在 metrics/tracing 中有明确分类。

## 3. 设计

### 3.1 错误层级

在 `core/errors.py` 中收敛：

```text
TinySOAError
├─ ValidationError / StateError / NotFoundError / DuplicateError / DependencyError
├─ UnavailableError        # 目标不可用：未运行、SD 未发现、连接失败
├─ TimeoutError            # 框架超时（与 policies.timeout 合并/别名）
├─ DecodeError             # 编解码失败
├─ RemoteError             # 远端返回的错误
└─ BusinessError           # 应用显式标记的“预期业务拒绝”（框架不重试、不计熔断）
```

`BusinessError` 是标记类，应用可继承；语义：

- `RetryPolicy` 永不重试；
- `CircuitBreaker` 不计失败；
- `ServiceProxy` 原样传播；
- 应用可以返回结果 dict 代替抛 `BusinessError`，两者都合法，但不要混用。

`policies.timeout.TimeoutError` 迁移为 `core.errors.TimeoutError` 的别名，保留旧导入。

### 3.2 重试判定

`RetryPolicy` 的决策顺序：

1. `BusinessError` → 不重试，原样抛；
2. 方法 `idempotent=False` → 不重试，原样抛；
3. 异常不在 `retry_on` 类型集合 → 不重试，原样抛；
4. 可重试且未耗尽 → backoff 后重试；
5. 耗尽 → 抛 `RetryError`（`__cause__` 保留最后一次原始异常），或者按配置原样抛最后异常。

建议默认：**非重试异常原样抛出，只有“可重试但耗尽”才包装 `RetryError`**。这消除了
应用必须解析 `RetryError.__cause__` 的负担。

`Method` 增加 `idempotent: bool = False`（或通过 `@rpc(idempotent=True)` 写入）；
`Method` 的默认值必须保守：未标注即非幂等，不自动重试。

### 3.3 熔断作用域

`ServiceProxyConfig` 增加显式作用域：

```python
class BreakerScope(str, Enum):
    PER_CALL = "per_call"      # 每次调用新建 breaker（测试/隔离）
    PER_PROXY = "per_proxy"    # 默认：同一 proxy 跨调用累积
    PER_RUN = "per_run"        # 由 runtime 管理，reset 时清零
```

- 失败计数只包含“基础设施失败”（`UnavailableError`/`TimeoutError`/`RemoteError`/
  `DecodeError`）；`BusinessError` 不计。
- `PER_PROXY` 的跨调用累积是预期行为；文档必须说明“连续失败多单后会按设计打开”。
- 若 retry 包住 breaker，阈值必须大于单次调用的最大尝试次数；建议由
  `ServiceProxy` 自动推导 `failure_threshold >= max_attempts + 1`，而不是让应用手算。

### 3.4 取消契约

- `asyncio.CancelledError` 是 `BaseException`，框架不得吞掉或转成业务结果。
- `ServiceProxy` 的超时由 `TimeoutPolicy` 在链外取消；业务代码的补偿必须使用
  `try/finally` + `asyncio.shield(...)`，或者在 `finally` 中登记清理任务。
- 框架提供工具（可选）：`tinysoa.runtime.shielded_cleanup(coro)`，保证取消传播的
  同时尽量完成清理；不替应用做业务补偿。
- 取消导致的指标：超时应计为 `timeout`（而不是“成功”），即使 `context.error`
  在 `CancelledError` 路径上未被设置；`ServiceProxy` 应在超时边界写入合成错误。

### 3.5 补偿与幂等键

框架不实现 saga/事务协调，但提供约定：

- 写操作必须声明 `idempotent`；非幂等写操作默认不重试。
- 需要跨服务补偿的流程（如“预留库存 → 扣款 → 失败释放”），由应用使用
  “预留 → 确认/取消”两阶段接口；补偿接口必须幂等。
- 建议 `@rpc(idempotent=True, idempotency_key="order_id")` 作为后续扩展；Phase 2
  先落 `idempotent` 布尔与调用方约定的幂等键。

### 3.6 应用/CLI 边界

- 配置错误：`ValidationError` → CLI 退出码 2。
- 业务拒绝：结果 dict 或 `BusinessError` → 正常业务路径（退出码 0）。
- 基础设施故障：`UnavailableError`/`TimeoutError`/`RemoteError`/未知异常 →
  运行时失败（退出码 1），不得伪装成业务拒绝。

## 4. 验收标准

1. `RetryPolicy` 对 `BusinessError`、非幂等方法、非 `retry_on` 异常不重试且原样抛出。
2. 可重试异常耗尽时，`RetryError.__cause__` 保留最后一次原始异常；应用不需要
   解析 `__cause__` 即可区分“业务拒绝/超时/不可用”。
3. `Method.idempotent` 可通过 `@rpc(idempotent=True)` 设置，默认为 False。
4. `CircuitBreaker` 只统计基础设施失败；`failure_threshold` 由代理按 max_attempts
   自动下界，或显式配置。
5. 超时取消时补偿可通过 `finally` + `shield` 完成；取消不被吞掉。
6. 超时在 metrics 中计入 error/timeout，不显示为成功。
7. CLI/应用边界按 3.6 区分退出码。

## 5. 未决问题

1. `BusinessError` 用继承标记，还是用 `Result`/`Rejected` 返回类型？两者同时支持会
   增加学习成本。
2. 默认重试语义是否应该“耗尽也原样抛最后异常”，还是保留 `RetryError` 以携带
   尝试次数？可同时提供 `RetryError.attempts`。
3. breaker 的 `PER_RUN` 是否应由 `AppRuntime` 统一管理，还是每个 proxy 自行 reset？
4. `TimeoutError` 迁移到 `core.errors` 是否破坏现有 `policies.timeout.TimeoutError`
   的导入？建议保留别名至少一个版本。
5. 是否需要框架级 `CallContext` 传递 headers/idempotency key（见
   [03-api-design.md](03-api-design.md) §4.1）？
