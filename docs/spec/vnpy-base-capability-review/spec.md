# VnPy 基座能力对照与借鉴建议 — 规格说明

> 版本：60.21.13（文档更新，小更新）
> 日期：2026-12-04
> 状态：已批准并执行完成（2026-12-04）

## 1. 背景与目标

此前的 VnPy 协作只覆盖**策略层**（指标、因子、策略复刻、风控）。本次把范围切到**平台基座**，逐项对照 `D:\Git-project\vnpy-master` 与本项目，回答三个问题：

1. VnPy 在运行稳定性、运行效率、内存管理、异常错误管理、日志管理、数据接收/下载/本地管理、测试工具七个方面具体怎么做的？
2. 本项目现状如何，哪些已经更强、哪些确有缺口？
3. 哪些经验值得借鉴、哪些不能照搬？

**本次只产出分析报告，不改交易代码。** 报告中的代码级建议作为后续独立任务，另行确认后实施。

## 2. 范围与非目标

### 2.1 范围（七个维度）

| 维度 | VnPy 对照对象 | 本项目对照对象 |
|------|---------------|----------------|
| 运行稳定性 | EventEngine、MainEngine、BaseGateway 契约 | `src/scheduler/runner.py`、`src/ops/watchdog.py`、`tools/guardian.py` |
| 运行效率 | 事件分发、ArrayManager、OmsEngine 缓存 | 轮询主循环、回测引擎、`src/screen/picker.py` 并行 |
| 内存管理 | OmsEngine 字典缓存、ArrayManager | `src/data/kline.py` 取数缓存、UI/日志/告警上限 |
| 异常错误管理 | 事件异常隔离、LogEngine、gateway on_error | 主循环兜底、告警冷却、外发降级、守护进程 |
| 日志管理 | `vnpy/trader/logger.py`、LogEngine | `src/utils/logger.py`、`log_center`、`src/ops/alerts.py` |
| 数据接收/下载/本地管理 | BaseDatabase、BaseDatafeed、时区处理 | `src/data/`（market.sqlite、raw.sqlite、多源回退、tick 采集） |
| 测试工具 | `tests/`、FakeGateway、数据服务测试 | `tests/` 232 个文件、`tools/testkit.py`、`perf_soak`、模拟柜台 |

### 2.2 非目标

- 不做事件驱动重构（项目硬约束：不前置事件驱动改造）。
- 不引入 ZeroMQ、Polars、TA-Lib 等新依赖。
- 不替换 loguru 日志体系。
- 不修改主循环、报单、对账、账本等核心链路。
- 不搬 VnPy 的无界内存缓存和「无 handler 隔离」的事件引擎。

## 3. 交付物与文件清单

### 3.1 新增报告

`docs/vnpy基座能力对比与改进建议.md`

章节结构固定如下：

1. 结论摘要（一页看懂：可借鉴 5 项、不可照搬 4 项）
2. 对照方法与证据口径（源码级、file:line）
3. 两套基座架构差异（事件驱动 vs 轮询串行；内存 OMS vs 文件权威账本）
4. 七维差异矩阵（维度 / VnPy 做法 / 本项目现状 / 判断 / 可借鉴点）
5. 分维详述（每维含：VnPy 机制与证据、本项目现状与证据、差距、建议、优先级、风险）
6. 可借鉴清单（P0 文档级 / P1 低风险代码 / P2 需基准验证 / P3 不采用）
7. 不适用项与理由
8. 建议实施顺序与验证方式（文件、改动、测试、回滚）
9. 附录：证据索引（文件:行号）

### 3.2 结论基线（写入报告，作为验收口径）

差异矩阵的核心判断：

| 维度 | 判断 | 可借鉴点 |
|------|------|----------|
| 运行稳定性 | 本项目更强（看门狗、守护、主循环容错、告警） | VnPy 的**网关契约文本化 + 契约测试** |
| 运行效率 | 各有取舍；本项目轮询链路简单可控 | ArrayManager 式**定长增量缓冲**（需基准验证） |
| 内存管理 | 本项目更强（LRU 8 项/128MB、日志与告警轮转） | OmsEngine 的**活跃订单生命周期清理**思路 |
| 异常错误管理 | 本项目更强（兜底、冷却、外发降级） | 不照搬 EventEngine（handler 异常会打断分发线程） |
| 日志管理 | 本项目明显更强（6 类通道、结构化、trace_id、分级保留） | 无可借鉴，保持现状 |
| 数据本地管理 | 本项目更强（双库、WAL、UPSERT、ingest_log、多源回退、质量校验） | `get_overview` 式**数据概览/清理 API**、统一时区工具 |
| 测试工具 | 本项目更强（232 文件、testkit 门禁、长稳采样、模拟柜台） | VnPy `FakeGateway` 式**交易链路契约测试** |

不可照搬项：事件引擎（无 handler 隔离、队列无界）、ZeroMQ RPC、无淘汰的订单/成交内存字典、以文件单一日志替代现有日志中心。

### 3.3 版本与文档同步（用户规则）

本次按「小更新」升版：`60.21.12 → 60.21.13`。

| 文件 | 改动 |
|------|------|
| `VERSION` | `60.21.12` → `60.21.13` |
| `CHANGELOG.md` | 顶部新增 `## 60.21.13 — 2026-12-04`，说明新增基座对照报告、无代码改动 |
| `README.md` | 第 3、13、23 行的 `60.21.12` 改为 `60.21.13`；「文档怎么找」表新增一行指向新报告 |
| `docs/TODO.md` | 第 3 行「对应版本 **60.21.12**」改为 `60.21.13` |
| `docs/auto-trading-architecture/自动交易系统完整架构.html` | 封面 `<span class="chip">版本 <b>60.21.12</b></span>` 改为 `60.21.13` |
| `docs/spec/vnpy-base-capability-review/spec.md`、`tasks.md` | 本规格与任务清单 |

README 中版本必须仍出现 ≥3 次（`check_doc_versions.py` 校验）。

## 4. 关键证据索引（报告引用）

### 4.1 VnPy

- `vnpy/event/engine.py:57-66`：事件线程取队列并分发；`try` 同时包住 `_process`，仅捕获 `Empty`，handler 抛错会终止分发线程。
- `vnpy/event/engine.py:82-89`：定时器线程每秒投递 `EVENT_TIMER`。
- `vnpy/trader/gateway.py:37-74`：网关契约——线程安全、非阻塞、断线自动重连、回调数据不可变。
- `vnpy/trader/gateway.py:99-129`：`on_tick/on_order/on_trade` 同时推送通用事件与按 `vt_symbol/vt_orderid` 的事件。
- `vnpy/trader/engine.py:149-185`：MainEngine 先初始化 LogEngine/OmsEngine；`write_log()` 将日志封装为 `LogData` 走事件。
- `vnpy/trader/engine.py:338-372`：LogEngine 按配置级别输出，注册 `EVENT_LOG`。
- `vnpy/trader/engine.py:375-493`：OmsEngine 内存缓存 tick/order/trade/position/account/contract/quote 并处理活跃订单生命周期。
- `vnpy/trader/logger.py:27-59`：loguru 控制台 + 单文件 `vt_YYYYMMDD.log`，无轮转保留与结构化输出。
- `vnpy/trader/database.py:18-26`：`DB_TZ` + `convert_tz()` 统一数据库时区。
- `vnpy/trader/database.py:56-165`：BaseDatabase 抽象与驱动缺失回退 SQLite。
- `vnpy/trader/datafeed.py:14-74`：BaseDatafeed 抽象、延迟加载、缺失时返回空实现。
- `vnpy/trader/utility.py:173-268`：BarGenerator 过滤无效 tick 并合成 K 线。
- `vnpy/trader/utility.py:504-547`：ArrayManager 固定长度 numpy 数组，增量更新指标。
- `tests/test_engine.py:18-47`：`FakeGateway` 在内存记录 `orders/cancels`，不连真实柜台。
- `tests/test_engine.py:50-80`：集成测试验证 `send_order/cancel_order` 路由与缺失网关异常路径。
- `tests/test_engine.py:93-123`：手工发布 contract/position 事件，驱动 OmsEngine 状态。

### 4.2 本项目

- `src/scheduler/runner.py:3049-3174`：`run_forever()` 主循环；命令队列等待驱动扫描，单轮异常记录后 5 秒继续。
- `src/scheduler/runner.py:692-721`：心跳看门狗超时 → 暂停报单、写熔断标记、发 `heartbeat_stale` 告警。
- `src/ops/alerts.py:96-138`：告警去重冷却、JSONL 追加、超限轮转、外发失败降级。
- `src/utils/logger.py:41-111`：控制台 + 按天文本 + 结构化 JSONL + 系统/运行/操作三通道 + 错误日志；保留 14/30/90 天。
- `src/data/kline.py:71-141`：取数缓存 LRU，最多 8 项、128MB，带锁。
- `src/data/kline.py:246-340`：`market.sqlite` + `raw.sqlite` 双库、多源与回退、行情健康记录。
- `src/data/bar_store.py:274-300`：`rows_needing_write()` 只写新增或变化行，避免每轮全量重写。
- `src/data/bar_store.py:321-384`：`bars` 主键 `(symbol, period, ts)`、`ingest_log` 审计、WAL、30 秒超时。
- `src/data/bar_store.py:604-660`：`executemany` 批量写入 + `ON CONFLICT ... DO UPDATE`。
- `src/trader/ctp_gateway.py:661-678`：重连后重新认证，再查未完成报单；断线由柜台自动重连。
- `src/trader/ctp_trader.py:116-205`：柜台持仓/资金与内部账本三方对账，差异即停止开新仓。
- `tools/testkit.py:266-341`：`gate` 串行执行 pytest/coverage/ruff/mypy/import-linter/文档校验，失败即红。
- `tools/perf_soak.py:1-30`：30 秒采 RSS/线程/句柄/CPU，1 小时采存储与积压，异常自动停机留证。
- `tests/`：232 个测试文件；`tests/fixtures/scheduler_host.py` 与 `test_sim_counter.py` 提供调度宿主与模拟柜台。

## 5. 可借鉴清单（报告第 6 节内容）

| 优先级 | 建议 | 类型 | 理由与边界 |
|--------|------|------|------------|
| P0 | 网关契约文档化 + 一份契约测试 | 文档/测试 | 把「线程安全、非阻塞、断线重连、回报回调」写成检查表，任何 trader 实现都要过；不改运行逻辑 |
| P1 | 数据概览/清理 API | 代码 | 提供按 `symbol/period` 的 count/最早/最晚/占用空间查询与按保留期清理；便于运维与界面展示，风险低 |
| P2 | 定长增量指标缓冲 | 代码 | 参考 ArrayManager，用 numpy 环形缓冲避免每轮全窗重算；先跑 `perf_soak`/基准，收益不足则不落地 |
| P2 | 长跑内存审计项 | 测试 | 在 `perf_soak` 增加「订单/成交/取数缓存条目数」采样，验证无隐性增长 |
| P3 | 事件驱动 / ZeroMQ / 无界 OMS 字典 | 不采用 | 与目录冻结、轮询架构和现有可靠性设计冲突 |

## 6. 验收标准

1. `docs/vnpy基座能力对比与改进建议.md` 存在，九个章节齐全，七个维度均有「VnPy 机制 + 本项目现状 + 差距 + 建议 + 优先级 + 风险」，且引用不少于 20 处 `file:line` 证据。
2. 报告明确写出「本项目更强的维度」与「不可照搬项」，不把 VnPy 描述成全面领先。
3. `VERSION` = `60.21.13`；`CHANGELOG.md` 顶部为该版本；`README.md` 版本出现次数 ≥3 且含新报告链接。
4. `python tools/check_doc_versions.py` 退出码 0，全部 `[OK]`。
5. `python tools/testkit.py gate --only docs` 通过。
6. 不修改 `src/` 下任何交易代码；不新增第三方依赖。

## 7. 风险与回滚

- 纯文档与版本号变更，无运行时风险。
- 若报告结论不被认可，回滚方式：删除新报告、恢复 `VERSION`/`CHANGELOG`/`README`/`TODO`/架构 HTML 的版本字段。
- 报告中 P1/P2 建议不自动实施，避免范围蔓延。

## 8. 待用户确认

1. 是否同意本次**只出报告 + 版本三件套**，代码级建议留待后续单独确认？
2. 报告中的 P1「数据概览/清理 API」是否要在本轮一并实施（会增加代码改动与测试）？
3. 是否需要在报告中加入与现有 `docs/vnpy对比分析与升级方案.md` 的衔接章节（说明策略层已做、本次是基座层）？
