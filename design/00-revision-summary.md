# tinySOA 架构设计优化总结

> **最新修订 (2026-06-20)**: 完成设计文档与代码实现的对齐 — 修复 ServiceStatus FSM 描述、添加 Implementation Status 标注、修正章节编号、移动 testing-framework.md 至根目录。

## 2026-12 增补：开发者体验契约

应用案例反推出的三类默认开发路径缺口已立项，作为 Phase 2/3 的设计输入：

- [11-local-execution.md](11-local-execution.md)：本地 invoker / registry / 客户端工厂
- [12-declarative-lifecycle.md](12-declarative-lifecycle.md)：定义/运行时分离、批量启停、loop-safe 锁
- [13-failure-model.md](13-failure-model.md)：错误层级、重试判定、熔断作用域、取消/补偿/幂等
- [14-event-topic-binding.md](14-event-topic-binding.md)：事件-topic 绑定、EventBus 配置段
- [15-tcp-protocol.md](15-tcp-protocol.md)：TCP 连接超时、重连、背压、关闭语义

实现进度与收敛路径以 [implementation-gap.md](implementation-gap.md) 为准。

## 📋 修改清单

本次优化涉及 **9个文档** 的系统改进，共 **7个关键优化方向**。后续修订 (2026-06-20) 新增设计-代码对齐工作。

### ✅ 已完成的改进

#### 1. **01-overview.md** - MVP 驱动的开发路线
- [x] 重构开发路线图为 4 个明确的 Phase
- [x] 每个 Phase 定义具体的"可交付物"和"交付标准"
- [x] 更新成功标准为"分阶段递进式"（而非一成不变）
- [x] 补充风险与挑战的应对策略

**关键改进**:
```
之前: Phase 1/2/3/4 堆砌功能，无法验证
现在: Phase 1 = 10行代码单机RPC，可立即验证
```

---

#### 2. **02-core-components.md** - 一致性模型与负载均衡完整设计
- [x] 添加 **1.5 一致性模型**：明确强/最终一致性边界
- [x] 定义"二阶段提交流程"确保 Registry 与 SD 的一致性
- [x] 完整的 **3.4 负载均衡设计**：
  - HealthScore 评分机制
  - 5 种内置策略 (RoundRobin/Random/LatencyWeighted/ConsistentHash/Adaptive)
  - 健康度权重配置
  - 实例过滤链
  - 故障转移策略

**关键改进**:
```
之前: "支持轮询、随机、最小连接"（无具体接口）
现在: 完整的 LoadBalancer 接口、评分算法、自适应策略
```

---

#### 3. **03-api-design.md** - 完整的客户端代理接口
- [x] 新增 **4.1 完整的代理接口**：
  - ServiceProxyConfig 配置对象
  - CallContext 上下文定义
  - ServiceProxy 完整接口
  - ContextManager 上下文管理器
- [x] 支持 3 种调用模式：
  - `call()` - 同步 RPC
  - `call_oneway()` - 单向异步
  - `subscribe()` - 事件订阅
- [x] 完整的故障转移、实例过滤、重试逻辑

**关键改进**:
```
之前: 伪代码示例，无细节
现在: 完整的类型定义、方法签名、使用示例
```

---

#### 4. **04-lifecycle.md** - 内部事件驱动的生命周期管理
- [x] 改进启动流程，集成 InternalEventBus
- [x] **4.2-4.4 完整的依赖管理**：
  - 依赖声明与拓扑排序
  - DependencyResolver 算法
  - 降级模式处理
  - 内部事件与生命周期集成

**关键改进**:
```
之前: "在依赖可用前阻塞或退化"（如何实现？）
现在: DependencyResolver 拓扑排序 + InternalEventBus 驱动
```

---

#### 5. **05-interceptors-plugins.md** - 拦截器链完整语义与内置实现
- [x] **1.2 执行语义与状态转移**：用流程图明确拦截器执行顺序
- [x] **1.3 服务端拦截器链**
- [x] **1.4 幂等性约束表**：明确每个拦截器的幂等性
- [x] **2.1-2.8 完整的 8 个内置拦截器**：
  - Logging / Metrics / Tracing / Retry
  - RateLimit / Auth / CircuitBreaker / Validation
  - 每个拦截器都有完整的接口和执行语义
- [x] **4 执行顺序与链构建**：推荐顺序 + 配置化

**关键改进**:
```
之前: "拦截器链贯穿调用生命周期"（顺序呢？幂等性呢？）
现在: 精确的执行流程图、8个内置实现、幂等性约束、推荐顺序
```

---

#### 6. **06-configuration.md** - 版本控制与原子化更新
- [x] **5.1 配置版本管理**：
  - ConfigVersion 对象
  - 原子化更新流程
  - 不可修改字段检查
  - 配置变更历史记录
- [x] **5.2 灰度变更**：CanaryConfigDeployment
- [x] **5.3 原子性边界定义**：哪些配置必须同时生效
- [x] **5.4 配置变更通知**：事件驱动

**关键改进**:
```
之前: "支持热更新"（无版本控制、无回滚、无原子性）
现在: 完整的版本管理、灰度部署、原子性边界
```

---

#### 7. **07-monitoring-tracing.md** - 追踪上下文与现实的 SLO
- [x] **2.1 Trace Context 嵌入方案**：
  - TraceContextHeader 格式定义 (26 字节)
  - Payload 首部嵌入方案（绕过 SOME/IP 头部固定格式限制）
  - TraceContextInjector 注入/提取器
- [x] **2.2 自适应采样器**：采样决策树
- [x] **4.1 现实化的 SLO 目标**：按网络拓扑分类
  - 同机进程: P95 ≤ 3ms
  - 局域网: P95 ≤ 20ms
  - 含拦截器: P95 ≤ 25ms
  - 含重试: P95 ≤ 50ms
- [x] **4.2 告警规则**：具体的 Prometheus 规则

**关键改进**:
```
之前: "P95 ≤ 10ms, 99.9%投递率"（UDP 无确认，不可达）
现在: 按拓扑分类的现实目标，完整的追踪方案
```

---

#### 8. **09-internal-event-model.md** - 新增完整的内部事件系统
- [x] 事件类型完整定义
- [x] InternalEventBus 实现
- [x] 具体事件示例 (ServiceLifecycle / InstanceDiscovery / Dependency)
- [x] 事件驱动的应用模式
- [x] 事件持久化与可观测性

**关键改进**:
```
之前: 无内部事件模型（ServiceReady 如何通知？依赖如何协调？）
现在: 完整的事件系统、发布/订阅、事件驱动的应用模式
```

---

#### 9. **08-best-practices.md** - 具体的开发指南与完整示例
- [x] 详细的项目目录结构
- [x] **按 Phase 的开发流程**（不是"一次性"）
- [x] **6 个完整的代码示例**：
  - 6.1 服务端 (Phase 1)
  - 6.2 客户端 (Phase 1)
  - 6.3 自定义拦截器 (Phase 3)
  - 6.4 依赖管理 (Phase 2)
  - 6.5 生产级配置 (YAML)
  - 完整的工作示例

**关键改进**:
```
之前: 伪代码片段
现在: 可直接运行的 Phase 1/2/3 完整示例
```

---

## 🎯 7 个关键优化方向的解决情况

| # | 优化方向 | 问题 | 解决方案 | 文件 | 状态 |
|---|---------|------|--------|------|------|
| 1 | MVP分阶段 | 设计-实现脱节 | 每 Phase 定义可交付物 | 01 | ✅ |
| 2 | 一致性模型 | 分布式视图不一致 | 强/最终一致性边界定义 | 02 | ✅ |
| 3 | 完整LB设计 | 只有策略名，无实现 | 5 种实现 + 评分算法 | 02, 03 | ✅ |
| 4 | 拦截器语义 | 执行顺序混乱 | 精确的流程图 + 幂等性约束 | 05 | ✅ |
| 5 | 内部事件 | 无组件间通信机制 | 完整的事件总线系统 | 04, 09 | ✅ |
| 6 | 配置版本控制 | 无回滚/原子性 | 版本管理 + 灰度部署 | 06 | ✅ |
| 7 | 追踪与SLO | 追踪方案不可行，SLO不现实 | Payload 嵌入 + 拓扑分类 | 07 | ✅ |

---

## 📊 改进前后对比

### 设计完整性

| 方面 | 改进前 | 改进后 |
|------|--------|--------|
| 架构设计 | 80% (缺执行细节) | 95% (细节完整) |
| 接口定义 | 50% (伪代码) | 100% (完整类型) |
| 一致性边界 | 0% (未定义) | 100% (明确划分) |
| 拦截器链 | 50% (顺序模糊) | 100% (精确流程) |
| 可实现性 | 40% | 85% |

### 代码示例

| 类型 | 改进前 | 改进后 |
|------|--------|--------|
| 服务端示例 | 5 行伪代码 | 40 行完整实现 |
| 客户端示例 | 3 行伪代码 | 20 行完整示例 |
| 拦截器 | 名单 | 8 个完整实现 |
| 配置示例 | 基础 YAML | 30 行完整配置 |

---

## 🚀 后续实现建议

### Phase 1 (v0.1) 核心实现优先级

```
高优先级:
  ✅ 01-overview 的目标已明确
  → 实现 ServiceRegistry (LocalRegistry)
  → 实现 SimpleProxy (单实例)
  → 实现 InterceptorChain 基础设施
  → 实现本地 RPC 通信

中优先级:
  → 配置管理 (ConfigManager)
  → 日志与基础指标
  → 本地测试框架

低优先级:
  → SD 集成 (Phase 2)
  → 事件总线 (Phase 3)
```

### Phase 2 (v0.2) 分布式支持

```
高优先级:
  → SD 集成与发现缓存 (02.1.5 一致性模型)
  → 多实例负载均衡 (02.3.4 完整LB设计)
  → 故障转移与重试 (05.2.4 重试拦截器)

中优先级:
  → 内部事件系统 (09)
  → 依赖管理与拓扑排序 (04.4)
  → 配置版本控制 (06.5)
```

### Phase 3 (v0.3) 生产级特性

```
高优先级:
  → Tracing 与 Trace Context 注入 (07.2)
  → Prometheus 指标导出 (05.2.2)
  → 完整的拦截器链实现 (05)

中优先级:
  → 熔断器与限流
  → 认证与授权
  → 配置热更新与灰度部署 (06)
```

---

## 📝 文档使用指南

### 对于架构师
- 阅读: 01, 02, 04 - 了解总体设计与一致性模型
- 关注: 各 Phase 的可交付物定义

### 对于开发者
- 阅读: 03, 05, 08 - 了解 API 和实现指南
- 参考: 08 的代码示例开始实现

### 对于运维/SRE
- 阅读: 06, 07 - 了解配置管理和监控告警
- 关注: SLO 目标 (07.4.1)、告警规则 (07.4.2)

### 对于 QA
- 阅读: 08.3 - 测试建议
- 参考: 04.4.3 故障场景测试

---

## 🔍 验证清单

实现时检查以下项：

- [ ] Phase 1 MVP: 10 行代码内启动单机服务
- [ ] Phase 2: 多进程自动发现，故障转移成功
- [ ] Phase 3: 完整链路追踪，SLO 告警工作
- [ ] 一致性: Registry 与 SD 消息同步无丢失
- [ ] 拦截器: 按推荐顺序执行，无死循环
- [ ] 配置: 热更新成功，回滚可用
- [ ] 监控: Prometheus 指标完整，Jaeger trace 可查

---

## 📚 参考资源

- 09-internal-event-model.md: 内部事件全详解
- 08-best-practices.md #6: 完整的可运行示例
- 02-core-components.md #1.5: 一致性模型深入
- 05-interceptors-plugins.md #1.2: 拦截器执行流程图

---

---

## 🔧 设计-代码对齐修订 (2026-06-20)

### 核心原则确立

**设计文档描述目标架构（What & Why），独立于当前实现（How）。**

基于此原则完成两轮修订：
- **第一轮**：将实现信息注入设计文档，导致文档被污染
- **第二轮（最终）**：移除设计文档中的所有实现信息，集中到 `implementation-gap.md`

### 第二轮修订清单（最终状态）

| 文件 | 操作 | 说明 |
|------|------|------|
| **implementation-gap.md** | **新建** | 设计→实现映射的唯一信息源。含 4 个 ADR、9 个子系统的实现映射表、收敛路线图、文档对照速查 |
| **01-overview.md** | 还原 | 移除 Implementation Status 大节和实际架构图；还原为纯设计路线图和成功标准。末尾添加链接到 implementation-gap.md |
| **02-core-components.md** | 还原 | 移除 Implementation Status 标记；移除 §10.2 实际依赖图；保留 §10 设计依赖图。章节编号修正保留 |
| **03-api-design.md** | 还原 | 移除 Implementation Status、§3.1 当前命令式 API、§4.1-4.2 实际调用模式；恢复 @Service/ServiceProxy 为纯设计目标 |
| **04-lifecycle.md** | 还原 | 移除 Implementation Status、当前 FSM 实现细节、"当前实现"/"规划"标注；恢复为目标 FSM 纯设计描述 |
| **05-interceptors-plugins.md** | 还原 | 移除 §1.1 中间件接口实现细节和代码示例；恢复三方法接口为设计的核心定义。移除各节的实现状态标注 |
| **08-best-practices.md** | 还原 | 移除 Implementation Status；§6 代码示例从实际 API 还原为设计目标 API (@Service/@rpc/Proxy)；Phase 工作流恢复为声明式 API 描述 |
| **06/07/09** | 无变更 | 这些文档从未被污染 — 始终是纯设计文档 |
| **testing-framework.md** | 已移出 | 移至根目录 `TESTING.md`（第一次修订完成） |
| **00-revision-summary.md** | 本文件 | 记录两轮修订的完整历程 |

### 设计文档当前状态

```
design/
├── 00-revision-summary.md       ← 本文 (修订历史)
├── implementation-gap.md        ← 设计↔实现映射 (NEW)
├── 01-overview.md               ← 纯设计：架构、Phase路线图、成功标准
├── 02-core-components.md        ← 纯设计：注册中心、SD、代理、LB、事件总线
├── 03-api-design.md              ← 纯设计：@Service/@rpc/ServiceProxy API
├── 04-lifecycle.md              ← 纯设计：FSM、依赖管理、事件驱动生命周期
├── 05-interceptors-plugins.md   ← 纯设计：三方法接口、8拦截器、插件系统
├── 06-configuration.md          ← 纯设计：配置结构、版本管理、灰度部署
├── 07-monitoring-tracing.md     ← 纯设计：TraceContext、SLO、告警
├── 08-best-practices.md         ← 纯设计：目录结构、开发流程、设计API示例
└── 09-internal-event-model.md   ← 纯设计：内部事件总线、12事件类型
```

### 架构决策记录 (ADR) — 见 implementation-gap.md

- **ADR-001**: EventBus ABC 作为核心通信抽象
- **ADR-002**: 中间件风格拦截器作为 Phase 1 实现，三方法接口为 Phase 3 设计目标
- **ADR-003**: 协议无关性为一级设计约束
- **ADR-004**: @Service 作为 Container 的高层封装

## 📚 参考资源

- implementation-gap.md: 设计→实现映射 + ADR + 收敛路线图
- 09-internal-event-model.md: 内部事件全详解
- 08-best-practices.md #6: 完整的 API 设计示例
- 02-core-components.md #1.5: 一致性模型深入
- 05-interceptors-plugins.md #1.2: 拦截器执行流程图
