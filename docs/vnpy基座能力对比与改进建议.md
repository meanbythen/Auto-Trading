# VnPy 平台基座能力对照与借鉴建议

> 版本：60.21.13（2026-12-04）
> 对照对象：`D:\Git-project\vnpy-master`（VnPy 4.x 源码）
> 本项目：`D:\Auto-Trading`（60.21.13）

本报告只看**平台基座**，不看策略。策略层（指标、因子、策略复刻、风控）的对照与升级见 [vnpy对比分析与升级方案.md](vnpy对比分析与升级方案.md)。

---

## 1. 结论摘要

一句话：**本项目基座在多数维度已经强于 VnPy，可借鉴的是少数工程范式，而不是整套架构。**

| 判断 | 维度 | 说明 |
|------|------|------|
| 本项目更强 | 运行稳定性 | 心跳看门狗、冷备守护、主循环单轮容错、断线重连后先查未完成报单 |
| 本项目更强 | 异常错误管理 | 主循环兜底续跑、告警去重冷却、外发失败降级、错误日志分级保留 |
| 本项目更强 | 日志管理 | 6 类通道分文件、结构化 JSONL、`trace_id`、14/30/90 天分级保留 |
| 本项目更强 | 数据本地管理 | 双库（清洗库 + 原始库）、WAL、UPSERT、`ingest_log` 审计、多源回退、行情健康 |
| 本项目更强 | 测试工具 | 232 个测试文件、`testkit` 串行门禁、长稳采样、模拟柜台、GUI 冒烟 |
| 相当 | 运行效率 | 本项目轮询链路简单可控；VnPy 事件驱动解耦更强但链路更长 |
| 确有缺口 | 基座契约与可移植性 | VnPy 把网关契约写进抽象类文档并有契约测试；本项目 trader 契约分散在各实现 |

**值得借鉴（5 项）**

1. **网关/交易通道契约文本化 + 契约测试**：把「线程安全、非阻塞、断线自动重连、回报数据不可变」写成检查表，任何 `trader` 实现都要跑同一组契约测试。
2. **数据概览与清理 API**：参考 `get_bar_overview()`，提供按合约/周期的根数、起止时间、占用空间查询与按保留期清理。
3. **统一时区转换工具**：参考 `DB_TZ` + `convert_tz()`，把「入库前统一到无时区本地时间」收敛成一个函数。
4. **定长增量指标缓冲**：参考 `ArrayManager`，避免每轮用整窗 pandas 重算；需先做基准，收益不足不落地。
5. **长跑内存审计项**：在 `perf_soak` 里增加订单/成交/取数缓存条目数采样，验证无隐性增长。

**不可照搬（4 项）**

1. **事件驱动引擎**：VnPy 的 handler 异常会打断分发线程，且队列无界；本项目串行主循环的 `except Exception` + 5 秒续跑更适合实盘。
2. **ZeroMQ RPC**：单机单进程不需要，且引入新依赖与运维面。
3. **无淘汰的内存 OMS 字典**：订单/成交长期驻留内存，长跑会膨胀；本项目以文件为权威账本更稳。
4. **单文件日志**：VnPy 只有控制台 + 每日一个文件，无保留策略、无结构化；退回去是负优化。

---

## 2. 对照方法与证据口径

- 全部结论基于源码逐行阅读，证据写成 `文件:行号`，路径相对各自仓库根。
- 只对照 VnPy 主仓库内实际存在的代码。VnPy 的下载编排、SQLite 驱动在外部包（`vnpy_ctastrategy`、`vnpy_sqlite`）中，主仓库内没有实现，本报告不臆测其细节，只对照抽象层。
- 「本项目更强」指在该维度具备 VnPy 没有的机制，或对同类风险有更直接的处理，不代表绝对领先。
- 本项目结论基于 60.21.13 代码。

---

## 3. 两套基座架构差异

### 3.1 运行模型

| 项 | VnPy | 本项目 |
|----|------|--------|
| 驱动方式 | 事件驱动：`Queue` + 分发线程 + 定时器线程 | 轮询 + 命令队列：调度线程按间隔串行跑完整链路 |
| 事件入口 | `EventEngine.put(Event)` | `runner.commands` 命令队列 + `scan_once()` 定时触发 |
| 错误隔离 | 无：handler 异常直接打断 `_run` 线程 | 有：单轮异常记录、告警、5 秒后继续 |
| 定时器 | 独立线程每秒投递 `EVENT_TIMER` | `schedule.run_pending()` + `next_scan_at` 单调时钟 |
| 状态归属 | OmsEngine 内存字典为运行态 | 文件为权威账本，SQLite 为可重建投影 |

证据：
- VnPy `vnpy/event/engine.py:57-66`、`vnpy/event/engine.py:82-89`
- 本项目 [runner.py](file:///d:/Auto-Trading/src/scheduler/runner.py#L3134-L3174)

关键差异：VnPy 的 `_process` 调用在 `try` 内，但只 `except Empty`；任一 handler 抛异常都会让 `_run` 线程退出，事件从此不再分发。本项目把整轮包在 `except Exception` 里，**代价**是链路耦合，**收益**是实盘不会因单个异常静默停摆。

### 3.2 数据与存储模型

| 项 | VnPy | 本项目 |
|----|------|--------|
| 存储抽象 | `BaseDatabase` 抽象，驱动按配置加载，缺失回退 SQLite | 固定 `BarStore` / `RawBarStore` 两个 SQLite 实现 |
| 数据种类 | bar、tick 按合约 + 交易所 + 周期 | bar 按 `symbol/period/ts`，原始数据另库存一份 |
| 时区 | `DB_TZ` + `convert_tz()` 统一入库时区 | 入库前 `tz_localize(None)` 收成本地无时区索引 |
| 下载 | 抽象层只有 `query_bar_history`，编排在外部 App | `KlineProvider` 内建主源/备源、回退、缓存、健康记录 |
| 审计 | `get_bar_overview()` 只给概览 | `ingest_log` 记录每批请求区间、实读、新增、缺失 |

证据：
- VnPy `vnpy/trader/database.py:18-26`、`vnpy/trader/database.py:56-165`、`vnpy/trader/datafeed.py:14-74`
- 本项目 [bar_store.py](file:///d:/Auto-Trading/src/data/bar_store.py#L321-L384)、[kline.py](file:///d:/Auto-Trading/src/data/kline.py#L246-L290)

---

## 4. 七维差异矩阵

| 维度 | VnPy 做法 | 本项目现状 | 判断 | 可借鉴点 |
|------|-----------|------------|------|----------|
| 运行稳定性 | 网关契约要求自动重连；OmsEngine 事件驱动更新 | 看门狗、冷备守护、主循环容错、重连后补查报单 | 本项目更强 | 契约测试 |
| 运行效率 | 事件解耦；ArrayManager 定长数组 | 串行轮询；回测逐根 pandas 索引；寻优多进程 | 相当 | 定长增量缓冲 |
| 内存管理 | OmsEngine 字典只增不删；ArrayManager 定长 | 取数 LRU 8 项/128MB；日志/告警/UI 有上限 | 本项目更强 | 活跃订单生命周期清理思路 |
| 异常错误管理 | 无统一兜底；仅 `Empty` 捕获 | 主循环兜底、告警冷却、外发降级 | 本项目更强 | 无（不照搬） |
| 日志管理 | loguru 控制台 + 每日单文件 | 6 类通道 + 结构化 + trace_id + 分级保留 | 本项目明显更强 | 无 |
| 数据本地管理 | 抽象层 + 时区工具 + 概览接口 | 双库 + WAL + UPSERT + 审计 + 多源回退 | 本项目更强 | 概览/清理 API、时区工具 |
| 测试工具 | 14 个测试文件，FakeGateway 契约测试 | 232 个测试文件，testkit 门禁、长稳、模拟柜台 | 本项目更强 | FakeGateway 式链路契约测试 |

---

## 5. 分维详述

### 5.1 运行稳定性

**VnPy 做法**
- 网关契约在抽象类文档里写死四条：线程安全、方法非阻塞、断线自动重连、回调数据不可变（`vnpy/trader/gateway.py:37-74`）。
- 每个回调同时推送「通用事件」和「按合约/委托号事件」，上层可按细分键订阅（`vnpy/trader/gateway.py:99-129`）。
- MainEngine 统一关闭顺序，先停应用、再停网关、最后停事件引擎（`vnpy/trader/engine.py:89-111`）。

**本项目现状**
- 调度主循环用命令队列超时等待驱动扫描，不再每秒空转（[runner.py](file:///d:/Auto-Trading/src/scheduler/runner.py#L3134-L3165)）。
- 心跳看门狗：主循环超过阈值没心跳就暂停报单、写熔断标记、发 `heartbeat_stale` 告警（[runner.py](file:///d:/Auto-Trading/src/scheduler/runner.py#L692-L721)）。
- CTP 断线由柜台自动重连，重连后重新认证并先查未完成报单，避免重复下单（[ctp_gateway.py](file:///d:/Auto-Trading/src/trader/ctp_gateway.py#L661-L678)）。
- 冷备守护 `tools/guardian.py` 负责主进程失联后的处置。

**差距**：本项目在「故障自愈」上更完整；缺口是**契约没有集中定义**——`src/trader/base.py` 只有方法签名，线程安全/阻塞/回调不可变这些约束散落在实现注释里，新增通道容易漏。

**建议**：P0，把契约写成文档 + 一组可复用契约测试（见第 6 节）。

**风险**：低。只新增测试与文档，不改运行逻辑。

### 5.2 运行效率

**VnPy 做法**
- 事件队列解耦行情、订单、日志，单线程顺序分发，无锁竞争（`vnpy/event/engine.py:57-90`）。
- `ArrayManager` 用固定长度 numpy 数组循环写，指标计算不重建整表（`vnpy/trader/utility.py:504-547`）。
- 参数优化走多进程（`vnpy/trader/optimize.py`）。

**本项目现状**
- 寻优与交叉测试已多进程：`ProcessPoolExecutor` 按 worker×2 预压队列，可中途停止（[picker.py](file:///d:/Auto-Trading/src/screen/picker.py#L1469-L1490)）。
- 回测以 pandas 标量索引逐根推进（`run.bars_signal.iloc[...]`），每根都有 DataFrame 索引开销（[engine.py](file:///d:/Auto-Trading/src/backtest/engine.py#L1021-L1232)）。
- 实盘扫描频率低（10 秒级），链路耗时不是瓶颈。

**差距**：实盘效率无问题；回测在长样本、多参数时才是瓶颈，且已有并行兜底。

**建议**：P2，先做基准再决定是否引入定长缓冲。**不要**为了对齐 VnPy 而改实盘链路。

**风险**：中。回测引擎改动会影响成交撮合与结果一致性，必须用现有基线样本做逐笔对照。

### 5.3 内存管理

**VnPy 做法**
- OmsEngine 用字典缓存 tick/order/trade/position/account/contract/quote，活跃订单结束后转为历史，但**字典本身无上限**（`vnpy/trader/engine.py:375-493`）。
- `ArrayManager` 定长，天然不增长（`vnpy/trader/utility.py:504-547`）。

**本项目现状**
- 取数缓存是有界 LRU：最多 8 项、128MB，超限按字节淘汰，带锁（[kline.py](file:///d:/Auto-Trading/src/data/kline.py#L71-L141)）。
- 日志按天轮转、分级保留；告警文件超限轮转；界面日志框限 4000 行。
- 长期运行由 `perf_soak` 采样 RSS/句柄/线程，持续上升自动停机留证。

**差距**：本项目的「有界」做得更彻底；VnPy 的 OmsEngine 只增不减，长跑有膨胀风险。

**建议**：借鉴其「活跃 → 历史」的生命周期划分思路，但落到本项目应是「已完成订单移出内存热表、由账本文件承接」，不做无界字典。P2 纳入长跑审计项即可。

**风险**：低（仅审计项）；若改内存结构则风险高，本轮不做。

### 5.4 异常错误管理

**VnPy 做法**
- 事件分发无 handler 级隔离：`_process` 内列表推导调用 handler，任一抛错即中断（`vnpy/event/engine.py:68-80`）。
- 网关错误通过 `on_error` 回调向上报，最终进日志事件（`vnpy/trader/gateway.py:92-97`）。
- 数据库驱动缺失时回退 SQLite，属于配置容错（`vnpy/trader/database.py:143-165`）。

**本项目现状**
- 主循环单轮异常：记录 `loop_error`、`logger.exception`、告警，5 秒后继续（[runner.py](file:///d:/Auto-Trading/src/scheduler/runner.py#L3166-L3174)）。
- 告警去重冷却，避免同一异常刷屏；外发失败降级为本机记录并回写 `notify_failed`（[alerts.py](file:///d:/Auto-Trading/src/ops/alerts.py#L96-L138)）。
- 报价/持仓/资金查询异常只记录不阻断扫描。
- 对账发现差异即停止开新仓并留 `ReconcileReport`（[ctp_trader.py](file:///d:/Auto-Trading/src/trader/ctp_trader.py#L116-L205)）。

**差距**：本项目明显更完整。VnPy 在这一点上**不能借鉴**——照搬会把「单 handler 异常杀死整条事件链」的风险带进来。

**建议**：不采用项。可在文档中记录该反例，避免以后有人提议改事件驱动时重复踩坑。

**风险**：无。

### 5.5 日志管理

**VnPy 做法**
- 一个控制台 sink + 一个按日命名的文件 sink，格式含 `gateway_name`（`vnpy/trader/logger.py:27-59`）。
- 日志作为事件：`MainEngine.write_log()` 封 `LogData` 投递，LogEngine 按配置级别输出（`vnpy/trader/engine.py:179-185`、`vnpy/trader/engine.py:338-372`）。
- 无保留期、无结构化输出、无 trace 关联、无错误单独归档。

**本项目现状**
- 控制台 + 按日文本 + 结构化 JSONL + 系统/运行/操作三类通道 + 错误专档（[logger.py](file:///d:/Auto-Trading/src/utils/logger.py#L41-L111)）。
- 每条日志注入 `trace_id`，与 signals/audit_log 关联（`src/utils/logger.py:25-29`）。
- 保留策略分级：常规 14 天、通道 30 天、错误 90 天，均 `enqueue=True` 异步写。
- PyInstaller 无控制台场景做了 `sys.stderr is None` 兜底。

**差距**：本项目明显更强。VnPy 唯一可取的「把日志当事件、按级别配置」已在本项目以更轻的方式实现。

**建议**：保持现状，不借鉴。

**风险**：无。

### 5.6 数据接收 / 下载 / 本地管理

**VnPy 做法**
- `BaseDatabase` 定义 `save/load/delete/get_overview`，驱动缺失回退 SQLite（`vnpy/trader/database.py:56-165`）。
- `DB_TZ` + `convert_tz()` 统一入库时区，避免带时区时间进库（`vnpy/trader/database.py:18-26`）。
- `BaseDatafeed` 定义 `query_bar_history/query_tick_history`，未配置时返回空实现而非抛错（`vnpy/trader/datafeed.py:14-74`）。
- `BarGenerator` 过滤无效 tick，再按分钟/小时合成，日线要求显式收盘时间（`vnpy/trader/utility.py:173-268`）。

**本项目现状**
- 双库：`market.sqlite` 存清洗后数据，`raw.sqlite` 存接口原始数据，可对照排查（[kline.py](file:///d:/Auto-Trading/src/data/kline.py#L251-L258)）。
- 表结构 `bars` 主键 `(symbol, period, ts)`，`ingest_log` 记录每批请求区间/实读/新增/缺失（[bar_store.py](file:///d:/Auto-Trading/src/data/bar_store.py#L321-L384)）。
- WAL + `synchronous=NORMAL` + 30 秒超时，读写不互堵（[bar_store.py](file:///d:/Auto-Trading/src/data/bar_store.py#L369-L384)）。
- 增量写：只写库里没有或数值变化的行，避免每轮全量重写（[bar_store.py](file:///d:/Auto-Trading/src/data/bar_store.py#L274-L300)）。
- 批量写：`executemany` + `ON CONFLICT ... DO UPDATE`（[bar_store.py](file:///d:/Auto-Trading/src/data/bar_store.py#L604-L660)）。
- 多源：主源天勤、备源新浪，回退数据按备源库存名保存，不污染主源；`fallback_allow_entry` 控制回退数据能否开仓。
- 行情健康：记录每合约/周期的来源、耗时、接收时间、最新 K 线年龄；断流可查（[kline.py](file:///d:/Auto-Trading/src/data/kline.py#L288-L297)）。
- tick 采集有缓冲与退避，入库失败保留缓冲下次重试；无权限直接抛 `DownloadPermissionError` 不做无意义重试（`src/data/tick/recorder.py:253`、`src/data/tick/downloader.py:10`）。

**差距**：本项目更强。真正的缺口有两处：

1. **没有数据概览/清理 API**：查「某合约存了多少根、从哪天到哪天、占多少空间、按保留期删旧」目前只能手工开库。
2. **时区处理散落**：`_normalize_frame` 里做 `tz_localize(None)`，下载、tick 合成、回测各写各的，缺一个统一入口。

**建议**：P1 加概览/清理 API（只读 + 显式删除，不改现有写入路径）；P1 收敛一个 `to_db_time()` 工具函数。

**风险**：低。概览为只读查询；清理必须显式调用、默认不自动执行。

### 5.7 测试工具（含交易链路、系统功能）

**VnPy 做法**
- 测试规模小（14 个文件），但 `FakeGateway` 在内存记录 `orders/cancels`，可验证下单/撤单路由与缺失网关异常路径（`tests/test_engine.py:18-80`）。
- 用手工发布 contract/position 事件驱动 OmsEngine，验证订单转换前置状态（`tests/test_engine.py:93-123`）。
- 全局单例测试用 `try/finally` 保存并恢复 `SETTINGS` 与模块级 `database/datafeed`（`tests/test_data_services.py:9-66`）。

**本项目现状**
- 232 个测试文件，覆盖单元、集成、GUI 冒烟、仿真全链路。
- `tools/testkit.py` 一条命令串行跑 pytest、覆盖率、ruff、mypy、导入契约、文档校验，任一失败即红（[testkit.py](file:///d:/Auto-Trading/tools/testkit.py#L266-L341)）。
- `tools/perf_soak.py` 30 秒采样 RSS/私有字节/线程/句柄/CPU，1 小时采样 SQLite/WAL/日志/告警/发件箱积压/磁盘，异常自动停机。
- `tools/sim_full_test.py` 覆盖配置、登录、K 线、开仓、止损、收盘清仓、风控拦截。
- 模拟柜台 `src/trader/sim_counter.py` + 客户端，支持「接收后断线」等故障场景。

**差距**：本项目在规模和门禁上明显更强；缺口是**缺少一组与具体通道解耦的「交易链路契约测试」**——现有测试多绑定具体实现，新增通道时不知道最小必须满足哪些行为。

**建议**：P0，抽出 `tests/contracts/` 与 `FakeTrader`，用参数化对 `sim`/`ctp` 等实现跑同一组契约。

**风险**：低。纯新增测试，不改生产代码；若某实现不满足契约，先记为已知偏差而不是立即改实现。

---

## 6. 可借鉴清单

### P0 — 交易通道契约文档化 + 契约测试（✅ 已于 60.21.14 实施）

- **改哪里**
  - [docs/trader契约.md](trader契约.md)：17 条约定，区分自动校验项与人工检查项。
  - [tests/test_trader_contract.py](../tests/test_trader_contract.py)：参数化 `sim` / `gui` / `ctp`，断言构造无连接副作用、能力只读一致、方向映射、结果字段与 `trace_id` 留痕。
- **怎么验证**：`python tools/testkit.py gate`；契约测试全绿；不改变任何生产文件。
- **回滚**：删除两个新文件即可。
- **风险**：低。

### P1 — 数据概览与清理 API（✅ 已于 60.21.15 实施）

- **改哪里**
  - [bar_store.py](../src/data/bar_store.py)：`BarStore` / `RawBarStore` 各加只读 `db_size()`（主库 + WAL + 根数）。
  - [inventory.py](../src/data/inventory.py)：`kline_storage_overview()` 汇总两库；`preview_retention_purge()` 只数不删；`purge_before(..., apply=True)` 才真删；`retention_cutoff(days)` 把保留天数换成截止时间。
  - 已有的 `coverage()` / `summarize()` / `preview_purge()` / `purge_klines()` 保持不变，继续供界面使用。
- **怎么验证**：[tests/test_data_maintenance.py](../tests/test_data_maintenance.py) 覆盖空库、单合约、按层清理、未来截止时间拒绝；`gate` 全绿。
- **回滚**：移除新增函数与其单测；已有方法未改动。
- **风险**：低。清理必须显式 `apply=True`，且截止时间不能晚于现在。

### P1 — 统一入库时区工具（✅ 已于 60.21.15 实施）

- **改哪里**
  - 新增 [`src/timeutil.py`](../src/timeutil.py)：`to_db_time()` / `to_db_timestamp()` / `to_db_index()`，带时区先换算到 `Asia/Shanghai` 再去掉时区，不带时区原样保留。
  - 替换 `bar_store._normalize_frame`、`periods.canonicalize_ohlc` / 分钟拼合 / 墙钟换算、`coverage._naive` 里的散落实现。
- **怎么验证**：[tests/test_data_maintenance.py](../tests/test_data_maintenance.py) 覆盖带 tz / 无 tz 两种输入；`test_periods`、`test_kline_coverage`、`test_bar_store`、`test_kline_ingest`、`test_kline_rebuild` 全绿。
- **回滚**：恢复原内联实现并删除 `src/timeutil.py`。
- **风险**：低。行为变化只在「带时区且非上海时区」的输入上，会从「直接去掉时区」改为「先换算到上海」，属于修正。

### P2 — 定长增量指标状态（✅ 先基准后实施，已于 60.21.16 落地）

**基准（4000 根 15 分钟 K 线，cProfile + 墙钟计时）**

| 引擎 | 指标开销占比 | 改造前 | 改造后 | 提升 |
|------|--------------|--------|--------|------|
| `daily_body` | ≈0%（不重算指标） | — | — | 无需改 |
| `keltner` | SMA+ATR 占 40% | 2.378 s / 1716 bars·s⁻¹ | 1.124 s / 3660 bars·s⁻¹ | ≈2.1× |
| `multi_tf` | 整段 RSI 占 58% | 4.554 s / 880 bars·s⁻¹ | 2.094 s / 1937 bars·s⁻¹ | ≈2.2× |

- **改哪里**
  - 新增 [`src/strategy/incremental.py`](../src/strategy/incremental.py)：`WilderRSI` / `RollingSMA` / `RollingATR`，O(1) 更新。
  - [keltner.py](../src/strategy/keltner.py)：通道 SMA/ATR 按合约维护定长状态，差异 ≤ 1e-9。
  - [multi_tf.py](../src/strategy/multi_tf.py)：RSI 增量续算（窗口头部对不上才整段重算），大周期 SMA 只取最近窗口。
- **怎么验证**：[tests/test_incremental_indicators.py](../tests/test_incremental_indicators.py) 逐点对齐全量实现；改造前后快照比对，`multi_tf` 逐笔/权益/拒单完全一致，`keltner` 仅止损价有 1e-12 级求和顺序差异。
- **回滚**：恢复策略内整段重算，删除 `src/strategy/incremental.py` 与其单测。
- **风险**：中低。增量状态带「续算守卫」——窗口头部对不上或出现非有限值就整段重算，不会静默算错。
- **注意**：PERF-07 用的 `daily_body` 本身不重算指标，所以该指标看不出增益；增益集中在 `keltner` / `multi_tf` 这类每根重算的引擎。

### P2 — 长跑内存审计项（✅ 已于 60.21.17 实施）

- **改哪里**
  - [perf_soak.py](../tools/perf_soak.py)：新增 `collect_runtime()`，每小时只读采集状态文件里的持仓、已用K线/时段、当日报单数，`trading.db` 的 `orders/fills/signals/audit_log` 行数，以及取数缓存条目与 MB；摘要报告新增「运行态审计」表。
  - [runner.py](../src/scheduler/runner.py)：状态落盘附带 `perf` 轻量快照（取数缓存条目/字节、持仓数），采样失败不影响主流程。
- **怎么验证**：[tests/test_perf_soak.py](../tests/test_perf_soak.py) 覆盖状态文件聚合、坏文件跳过、缺库/缺表记 None；`--dry-run` 摘要里能看到运行态表头。
- **回滚**：移除 `collect_runtime()` 与状态文件里的 `perf` 字段。
- **风险**：低。只读采样，且异常全部吞掉，不影响交易。

---

## 7. 不适用项与理由

| 项 | 为什么不用 |
|----|------------|
| 事件驱动重构 | 项目硬约束不前置事件驱动；且 VnPy 事件引擎无 handler 隔离、队列无界，照搬会降低稳定性 |
| ZeroMQ RPC | 单机单进程，并行寻优已用 `multiprocessing`/`ProcessPoolExecutor`，引入 ZMQ 只增加依赖与运维面 |
| 无界 OMS 内存字典 | 长跑膨胀；本项目文件权威账本 + SQLite 投影已解决「状态可恢复」 |
| 替换现有 loguru 体系 | VnPy 日志无保留期、无结构化、无 trace 关联，属负优化 |
| 引入 Polars / TA-Lib | 与本轮基座议题无关；且会新增二进制依赖，影响打包体积与稳定性 |

---

## 8. 建议实施顺序与验证方式

1. **P0 契约文档 + 契约测试**（纯新增，最低风险，先建立「通道必须满足什么」的共同语言）。
2. **P1 数据概览/清理 API + 统一时区工具**（低风险代码，补齐运维缺口）。
3. **P2 基准 → 定长缓冲**（先测后改，收益不足即放弃）。
4. **P2 长跑审计项**（与长稳测试一起跑）。

每一步的验收统一为：

```bash
python tools/testkit.py gate
python tools/check_doc_versions.py
```

涉及回测的步骤额外要求：用现有基线样本逐笔对照成交价、成交时间、持仓与权益曲线。

---

## 9. 附录：证据索引

### VnPy

| 主题 | 位置 |
|------|------|
| 事件线程与异常边界 | `vnpy/event/engine.py:57-80` |
| 定时器 | `vnpy/event/engine.py:82-89` |
| 网关契约 | `vnpy/trader/gateway.py:37-74` |
| 通用/细分事件推送 | `vnpy/trader/gateway.py:92-129` |
| MainEngine 启动与日志事件 | `vnpy/trader/engine.py:89-185` |
| LogEngine | `vnpy/trader/engine.py:338-372` |
| OmsEngine 内存缓存 | `vnpy/trader/engine.py:375-493` |
| 日志配置 | `vnpy/trader/logger.py:27-59` |
| 数据库时区 | `vnpy/trader/database.py:18-26` |
| 数据库抽象与回退 | `vnpy/trader/database.py:56-165` |
| 数据服务抽象 | `vnpy/trader/datafeed.py:14-74` |
| BarGenerator | `vnpy/trader/utility.py:173-268` |
| ArrayManager | `vnpy/trader/utility.py:504-547` |
| FakeGateway 与路由测试 | `tests/test_engine.py:18-123` |
| 全局单例恢复范式 | `tests/test_data_services.py:9-66` |

### 本项目

| 主题 | 位置 |
|------|------|
| 主循环 | [runner.py](file:///d:/Auto-Trading/src/scheduler/runner.py#L3049-L3174) |
| 心跳看门狗 | [runner.py](file:///d:/Auto-Trading/src/scheduler/runner.py#L692-L721) |
| 告警写入与冷却 | [alerts.py](file:///d:/Auto-Trading/src/ops/alerts.py#L96-L138) |
| 日志配置 | [logger.py](file:///d:/Auto-Trading/src/utils/logger.py#L41-L111) |
| 取数缓存 LRU | [kline.py](file:///d:/Auto-Trading/src/data/kline.py#L71-L141) |
| 双库与多源 | [kline.py](file:///d:/Auto-Trading/src/data/kline.py#L246-L340) |
| 增量写 | [bar_store.py](file:///d:/Auto-Trading/src/data/bar_store.py#L274-L300) |
| 表结构与审计 | [bar_store.py](file:///d:/Auto-Trading/src/data/bar_store.py#L321-L384) |
| 批量 UPSERT | [bar_store.py](file:///d:/Auto-Trading/src/data/bar_store.py#L604-L660) |
| 重连后补查报单 | [ctp_gateway.py](file:///d:/Auto-Trading/src/trader/ctp_gateway.py#L661-L678) |
| 三方对账 | [ctp_trader.py](file:///d:/Auto-Trading/src/trader/ctp_trader.py#L116-L205) |
| 门禁编排 | [testkit.py](file:///d:/Auto-Trading/tools/testkit.py#L266-L341) |
| 长稳采样 | [perf_soak.py](file:///d:/Auto-Trading/tools/perf_soak.py#L1-L30) |
| 并行寻优 | [picker.py](file:///d:/Auto-Trading/src/screen/picker.py#L1469-L1490) |
| 回测逐根推进 | [engine.py](file:///d:/Auto-Trading/src/backtest/engine.py#L1021-L1232) |

---

## 10. 63.x 复核（因子发现闭环配套基座）

> 复核日期：2026-12-09。对照对象仍为 `vnpy-master`；本项目版本见根目录 `VERSION`。

### 10.1 六块基座再对一遍

| VnPy 组件 | 本项目现状（63.x） | 结论 |
|-----------|-------------------|------|
| EventEngine | 有界 `CommandBus` + 同步旁路 `EventBus`；主路径仍是串行扫描 | **不照搬**独立事件线程 |
| MainEngine | `TradingBot` 总控 | **不照搬**多 App 热插拔 |
| OmsEngine | 文件账本权威 + 柜台报单表 + 三方对账 | **不照搬**无界内存 OMS |
| Gateway | `TraderBase` + 契约文档/测试 | 本轮补了行情重连与发单线程边界 |
| Data Object | 小写合约代码（如 `lh2701`），无 `vt_symbol` | **不引入**全球 `vt_symbol` |
| RPC ZeroMQ | [`src/distributed/client.py`](../src/distributed/client.py) 是本机 `multiprocessing.Pool`，文件头写明**故意不引 ZeroMQ** | **不引入** ZMQ 统一报盘 |

### 10.2 本轮实际修了什么

1. **行情重连后重新订阅**：`CtpMdClient.on_login` 成功后对 `wanted_symbols` 再 `SubscribeMarketData`，避免断线后 tick 止损/收盘事件静默停。
2. **禁止行情回调线程直接下单**：`BAR_CLOSED` / 盘中止损评估可在旁路做，真正 `_execute` 改走 `EXECUTE` 命令，由调度线程执行。

### 10.3 仍然明确不做

- ZeroMQ RPC / 跨机统一报盘
- 独立 EventEngine 分发线程、无界事件队列
- 股票截面 AlphaLab 选股引擎、`cs_*` 默认预处理
- 震荡/均值回归新策略引擎（见工作区规则）
