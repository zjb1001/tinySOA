# app-case 验证基线

> 定位：TinyMart 是 tinySOA 的**开发者旅程验收夹具**，不是框架示例/产品。
> 只使用公共 API；不修改 `src/tinysoa/`；作为仓库内验证夹具，可用
> `make -C app validate` 本地快速验收。
> 每次框架能力变化后，用新的 app tag 记录“从开发者视角看框架是否更完整”。

## 1. 当前基线

| app tag | app commit | framework base | 业务测试 | 业务/胶水 LOC | 已知缺口 |
|---|---|---|---:|---|---|
| `app-case-v0.1.0` | `c67e441` | `ce481a1` | 19 | 457 / 522 | 16 条（见 `app/README.md`） |
| `app-case-v0.1.1` | `d42af4d` | `ce481a1` | 19 | 457 / 522 | 仅增加验证管理文档与 `validate` target |
| `app-case-v0.2.0` | `60369f4` | `969b454` | 19 | 457 / 412 | 15 条（本地 invoker 已解决） |
| `app-case-v0.2.1` | `7eb9910` | `969b454` | 19 | 457 / 412 | `make validate` 在干净树上直接跑 ruff/black，可复现 |
| `app-case-v0.3.0` | `8d35e8c` | `fe22ce3` | 19 | 457 / 411 | 14 条（批量启停已用框架 helper） |
| `app-case-v0.3.1` | 本提交 | `3d01419` | 19 + 2 | 457 / 488 | 14 条（新增配置切换 TCP broker 验证） |

规模口径（含 docstring/注释）：

```text
app/ Python 代码       16 个文件 / 1667 行
  ├─ 业务服务 4 个     457 行
  ├─ 运行时组合        488 行（含 53 行 broker 验证 helper）
  ├─ CLI + 配置/工具   约 722 行
  └─ 进程内 invoker    0 行（已改用框架 LocalServiceInvoker）
案例测试               571 行（integration 534 + config 37）
```

## 2. 验证层级

| 层级 | 内容 | 当前覆盖 | 运行方式 | 门禁 |
|---|---|---|---|---|
| L0 | import、公共 API 形状、配置加载 | `test_cli_dry_run_*`、配置优先级 | `make -C app test` | 阻断（本地） |
| L1 | 单进程端到端：订单 → 库存 → 支付 → 通知 | 确认/拒绝/重复单 | `make -C app test` | 阻断（本地） |
| L2 | 故障语义：retry / timeout / cancel / 补偿 | 瞬时失败、耗尽、超时、外层取消、基础设施传播 | `make -C app test` | 阻断（本地） |
| L3 | 配置/传输切换 | InMemory + TCP broker（app auto-start）已覆盖；SOME/IP 只验证工厂选择 | `make -C app test-bus-switch` / 手工 | 本地阻断 |
| L4 | 观测：metrics / tracing / audit / health | summary 断言 | `make -C app test` | 阻断（本地） |
| L5 | DX 度量：业务/胶水 LOC、绕法数、框架改动数 | 本文件 + `app/README.md` | 每个 tag 人工更新 | 趋势报告 |

TCP broker 由 app 按 `app.tcp.json` 自动启停；SOME/IP SD 仍需真实多进程对端，
建议手工/nightly 运行。

## 3. 本地运行

```bash
make -C app validate      # lint + test + 跑一次 2 单
make -C app test          # 19 个端到端测试
make -C app test-bus-switch  # 配置切换 InMemory -> TCP broker（app 自动启 broker）
make -C app run           # 默认 3 单
make -C app dry-run       # 配置校验 + JSON 计划
```

`validate` 是本地快速验收；app 测试同时随 `tests/integration` 进入 `make ci`。
L3 的真实 transport 仍建议手工/nightly 运行。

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
- app tag 随 app 分支推送；已发布 tag 不移动；
- 不把 app 打包进 `src/tinysoa/`，也不让框架反向依赖 app。

## 6. 下一基线计划

| 目标 tag | 触发条件 | 预期变化 |
|---|---|---|
| `app-case-v0.2.0` | 已完成：local execution 进入 main | 删除 `app/common/invoker.py`，改用 `ServiceProxy.for_local`；胶水 522 → 412（−110） |
| `app-case-v0.3.0` | 已完成：批量启停进入 main | 用 `start_services` 替换手写启动循环；胶水 412 → 411；验证依赖序 + hooks |
| `app-case-v0.3.1` | 已完成：配置切换 broker | `app.tcp.json` 自动启 broker；业务代码不变，InMemory/TCP 结果一致 |
| `app-case-v0.4.0` | 失败/取消/幂等模型落地 | 去掉错误分类/重试绕法；更新 DX 评分与 gap 表 |
| `app-case-v1.0.0` | 14 条缺口大部分关闭 | 业务代码占比明显上升，胶水/绕法降到可接受范围 |

## 7. 与设计/进度文档的关系

- 缺口登记：`design/implementation-gap.md` §2.10（app 反推的验收缺口）；
- 开发者体验评分：`app/README.md` 的 DX 评分卡与 14 条开放摩擦点；
- 设计目标仍以 `design/03`–`design/07` 为准，app 不新增实现级设计文档。

> v0.3.1 用 `app.tcp.json` 验证配置切换 broker，业务代码不变；
> v0.3.0 用框架 `start_services` 替换手写启动循环，验证依赖序 + hooks；
> v0.2.0 用框架 `LocalServiceInvoker` 替换 app 自写 invoker，验证本地执行路径；
> v0.1.1 仅新增 `VALIDATION.md` 与 `make validate`。
