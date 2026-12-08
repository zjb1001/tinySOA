# app-case 验证基线

> 定位：TinyMart 是 tinySOA 的**开发者旅程验收夹具**，不是框架示例/产品。
> 只使用公共 API；不修改 `src/tinysoa/`；默认只在本地运行，不推送到远端。
> 每次框架能力变化后，用新的 app tag 记录“从开发者视角看框架是否更完整”。

## 1. 当前基线

| app tag | app commit | framework base | 业务测试 | 业务/胶水 LOC | 已知缺口 |
|---|---|---|---:|---|---|
| `app-case-v0.1.0` | `c67e441` | `ce481a1` | 19 | 457 / 522 | 16 条（见 `app/README.md`） |
| `app-case-v0.1.1` | 本提交 | `ce481a1` | 19 | 457 / 522 | 仅增加验证管理文档与 `validate` target |

规模口径（含 docstring/注释）：

```text
app/ Python 代码       16 个文件 / 1692 行
  ├─ 业务服务 4 个     457 行
  ├─ 运行时组合        416 行
  ├─ CLI + 配置/工具   约 713 行
  └─ 进程内 invoker    106 行（框架缺口适配）
案例测试               551 行
```

## 2. 验证层级

| 层级 | 内容 | 当前覆盖 | 运行方式 | 门禁 |
|---|---|---|---|---|
| L0 | import、公共 API 形状、配置加载 | `test_cli_dry_run_*`、配置优先级 | `make -C app test` | 阻断（本地） |
| L1 | 单进程端到端：订单 → 库存 → 支付 → 通知 | 确认/拒绝/重复单 | `make -C app test` | 阻断（本地） |
| L2 | 故障语义：retry / timeout / cancel / 补偿 | 瞬时失败、耗尽、超时、外层取消、基础设施传播 | `make -C app test` | 阻断（本地） |
| L3 | 配置/传输切换 | InMemory 已覆盖；TCP/SOME/IP 只验证工厂选择 | 手工/后续 nightly | 非阻断 |
| L4 | 观测：metrics / tracing / audit / health | summary 断言 | `make -C app test` | 阻断（本地） |
| L5 | DX 度量：业务/胶水 LOC、绕法数、框架改动数 | 本文件 + `app/README.md` | 每个 tag 人工更新 | 趋势报告 |

L3 依赖真实 socket/SD，容易受 WSL2 loopback 影响，不应混入快速门禁。

## 3. 本地运行

```bash
make -C app validate     # lint + test + 跑一次 2 单
make -C app test         # 19 个端到端测试
make -C app run          # 默认 3 单
make -C app dry-run      # 配置校验 + JSON 计划
```

`validate` 只在本地执行；app 不推送、不进入远端 CI，避免把验证夹具变成框架发布负担。

## 4. 失败分类

| 类型 | 判定 | 处理 |
|---|---|---|
| 框架回归 | 之前通过、公共 API 未变 | 阻断；修框架 |
| 设计缺口 | 能力不存在/契约缺失 | 记录到 `implementation-gap.md`；advisory 测试，不 skip/xfail 掩盖 |
| 应用 bug | app 自身逻辑错误 | 修 app |
| 故意破坏性变更 | 框架 API 迁移 | 更新 app + 迁移说明 |

禁止用 `skip` / 弱化断言换取 PASS；目标行为测试单独 advisory，关联 gap ID。

## 5. Tag 与版本策略

- 使用 annotated tag：`app-case-vX.Y.Z`；
- tag message 记录 app commit、framework base、测试数、已知缺口；
- **冻结已发布 tag**，不移动；框架改进后创建新 tag；
- app tag 默认只在本地；只有决定把 app 推到远端时才推送 tag；
- 不把 app 打包进 `src/tinysoa/`，也不让框架反向依赖 app。

## 6. 下一基线计划

| 目标 tag | 触发条件 | 预期变化 |
|---|---|---|
| `app-case-v0.2.0` | local execution 落到 app 可用的 framework base（PR #7 合入 main 后） | 删除 `app/common/invoker.py`，改用 `ServiceProxy.for_local`；胶水 LOC 下降约 100 |
| `app-case-v0.3.0` | 声明式生命周期作用域 / 失败模型落地 | 去掉对应绕法；更新 DX 评分与 gap 表 |
| `app-case-v1.0.0` | 16 条缺口大部分关闭 | 业务代码占比明显上升，胶水/绕法降到可接受范围 |

## 7. 与设计/进度文档的关系

- 缺口登记：`design/implementation-gap.md` §2.10（app 反推的验收缺口）；
- 开发者体验评分：`app/README.md` 的 DX 评分卡与 16 条摩擦点；
- 设计目标仍以 `design/03`–`design/07` 为准，app 不新增实现级设计文档。

> 本文件本身是验证管理基线，不改变 app 业务行为；v0.1.1 仅新增
> `VALIDATION.md` 与 `make validate`。
