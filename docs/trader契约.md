# 交易通道契约（TraderBase）

> 版本：60.21.14（2026-12-04）
> 适用对象：`sim` / `gui` / `ctp` 以及以后新增的任何 `TraderBase` 实现
> 自动校验：`python -m pytest tests/test_trader_contract.py -q`

## 1. 这份文档解决什么

策略层只依赖 `src/trader/base.py` 的 `TraderBase`，不关心底层是模拟、窗口点击还是 CTP。新增通道时，最容易漏的不是业务逻辑，而是**最小行为约定**：构造时会不会偷偷连柜台、结果字段是否齐全、买开/卖开/平仓有没有映射错。

本文把这些约定写成检查表。能自动验的进 `tests/test_trader_contract.py`；依赖真实柜台或桌面的部分列人工检查项。

## 2. 契约清单

### 2.1 结构与能力（自动校验）

| 编号 | 约定 | 校验 |
|------|------|------|
| C1 | 必须继承 `TraderBase` 并实现 `place_order()` | `test_registered_channel_is_trader_and_capability_matches` |
| C2 | `capabilities` 返回 `Capabilities`，同一实例多次调用结果一致 | 同上 |
| C3 | 内置通道的 `capabilities` 必须与 `DEFAULT_CAPABILITIES[name]` 一致 | 同上 |
| C4 | `Capabilities` 是只读对象，运行中不能被改写 | 同上 |

### 2.2 生命周期（自动校验）

| 编号 | 约定 | 校验 |
|------|------|------|
| C5 | 构造只准备状态：不连接柜台、不加载 CTP 动态库、不抢窗口、不点击 | `test_constructor_has_no_connection_side_effect` / `test_dry_run_gui_does_not_pin_window` |
| C6 | `dry_run=True` 时 `connect()` 必须拒绝并返回可读原因，不能静默连接 | `test_constructor_has_no_connection_side_effect` |

### 2.3 下单与结果（自动校验）

| 编号 | 约定 | 校验 |
|------|------|------|
| C7 | `buy_open()` / `sell_open()` / `close_position()` 必须映射到对应 `side`，不得改写合约、手数、价格 | `test_convenience_methods_map_to_declared_sides` |
| C8 | 成功结果：`ok=True`、`message` 非空、`order_id` 非空、`created_at` 可解析、`raw` 为字典 | `test_sim_place_order_result_and_record` |
| C9 | `assumed_fill` 只能表示「指令已发出、未获柜台成交确认」，不能当成交证明 | 人工检查 + 现有时间线用例 |
| C10 | 拒单返回 `ok=False` + 非空 `message`，不把异常抛给调度线程 | 人工检查（各通道现有实现） |
| C11 | 请求之间不共享可变默认值；`trace_id` 自动生成且唯一 | `test_request_and_rejection_result_defaults_are_isolated` |

### 2.4 留痕（自动校验 + 人工）

| 编号 | 约定 | 校验 |
|------|------|------|
| C12 | 通道记录必须带上同一个 `trace_id`，能与 signals/audit_log 关联 | `test_sim_place_order_result_and_record` |
| C13 | 柜台通道的回报、成交、撤单要进 `OrderTimeline`，不得只写普通日志 | 现有 CTP 时间线用例 |

### 2.5 安全边界（人工检查）

| 编号 | 约定 | 说明 |
|------|------|------|
| C14 | 通道不负责风控、仓位、资金校验 | 这些在 `src/kernel/risk_chain.py` 前置完成，通道不得绕过 |
| C15 | 通道不得静默修改 `symbol` / `side` / `volume` / `price` | 有转换需求必须写进 `OrderResult.raw` 并留日志 |
| C16 | 生产通道必须线程安全 | 调度线程与交易台可能共用同一实例；由实现自查与代码评审保证，契约测试不做并发压测 |
| C17 | 断线重连、回报去重、对账属于增强能力 | 用 `capabilities` 声明；CTP 另提供 `has_working_order()` / `blocks_new_opens()` / `reconcile()` |

## 3. 当前通道符合情况

| 通道 | 自动校验 | 人工检查 | 说明 |
|------|----------|----------|------|
| `sim` | C1-C4、C7-C8、C11-C12 | C9-C10、C14-C16 | 纯内存 + JSONL 记录，不连任何外部服务 |
| `gui` | C1-C4、C5、C7 | C9-C10、C14-C16 | 构造不抢窗口；真实点击行为依赖桌面，只能人工演练 |
| `ctp` | C1-C6、C7 | C9-C10、C13-C17 | 构造不加载动态库；重连、对账、回报去重由现有 CTP 用例覆盖 |

## 4. 新增通道怎么做

1. 在 `src/trader/base.py` 的 `DEFAULT_CAPABILITIES` 里声明新通道能力；认不出来的通道按「只能下单、不能查询」处理。
2. 新建实现类，继承 `TraderBase`，实现 `place_order()` 与 `capabilities`；构造阶段不要连接外部服务。
3. 在 `src/trader/factory.py` 的 `REGISTRY` 注册通道名，确保 `dry_run=True` 可离线构造。
4. 跑契约测试：

   ```bash
   python -m pytest tests/test_trader_contract.py -q
   ```

5. 补通道专属测试：模拟柜台用 `tests/fixtures/`，窗口通道只做 dry-run 路径，真实柜台用现有 `CtpGateway` 注入假 client。
6. 更新本文第 3 节表格，写清哪些条目是自动校验、哪些只能人工检查。

## 5. 契约不保证什么

- 不保证一定成交，也不替代柜台对账。
- 不保证重复下单幂等；防重复由调度层 `_order_gate`、未完成报单检查和风控链负责。
- 不对回报延迟做 SLA；只要求不在构造阶段产生连接副作用。
- 不覆盖各通道的业务细节（例如 CTP 平今平昨拆分、GUI 坐标标定），这些由通道专属测试与人工演练覆盖。

## 6. 验证命令

```bash
python -m pytest tests/test_trader_contract.py -q
python tools/testkit.py gate
python tools/check_doc_versions.py
```
