# Qt 运行页重做 + 交易台恢复 + 柜台同步

## 1. 背景与已核实结论

用户反馈 5 个问题，均已在代码中定位：

1. **华泰真实账显示旧数据**
   - [accounts_page.py](file:///d:/Auto-Trading/src/qt_ui/pages/accounts_page.py#L117-L154) 只调用 `load_named_book()` 读本地账本，从未向柜台查询。
   - 旧版 [account_tab.py](file:///d:/Auto-Trading/src/ui/account_tab.py#L436-L474) 的 `_on_ctp_refresh_funds` 通过 `can_pull_from_trader(trader, aid)` + `trader.fetch_account_snapshot()` 刷新；该方法的 `_sync_signal_book()` 会把柜台资金写入华泰仿真/真实账本（[ctp_trader.py](file:///d:/Auto-Trading/src/trader/ctp_trader.py#L235-L258)）。
   - Qt 版常驻运行时可通过 `context.worker.bot.trader` 拿到 `CtpTrader`，因此能复用同一链路。

2. **「真实下单确认」弹窗正文空白**
   - [style.qss](file:///d:/Auto-Trading/src/qt_ui/theme/style.qss#L3-L7) 全局 `QWidget { color: {{text}} }` 是浅色字；QMessageBox 未套深色背景，Fusion 默认浅底 + 浅字导致正文不可见。
   - [qss.py](file:///d:/Auto-Trading/src/qt_ui/theme/qss.py#L25-L28) 只设 `Fusion + QSS`，没有设置深色 `QPalette`。
   - 按钮文字是英文 Yes/No（未加载 Qt 中文翻译）。

3. **启动后按钮文字/颜色不变**
   - [run_page.py](file:///d:/Auto-Trading/src/qt_ui/pages/run_page.py) 的 `start_btn` 创建后从不改文字；`refresh()` 只做 `setEnabled`。

4. **运行页信息不直观且与状态栏重复**
   - `_build_metrics()` 是「行情源/策略/策略腿/模式/扫描间隔」摘要；`_refresh_runtime_table()` 又造一张「运行信息」表；底部状态栏再重复「数据源/策略/运行中/线程/内存」（[app.py](file:///d:/Auto-Trading/src/qt_ui/app.py#L152-L164)）。
   - 需要改为 6 张状态卡：运行状态（心跳、时钟/日期）、执行通道、策略引擎、信号周期、关注品种、程序持仓。
   - 可用的状态字段来自 `worker.status_snapshot()`（[runner.py](file:///d:/Auto-Trading/src/scheduler/runner.py#L2163-L2199)）：`heartbeat_at`、`last_scan_at`、`legs`、`scan_symbols`、`symbols`、`ctp_*`、`daily_pnl`、`dry_run` 等。
   - 持仓快照字段是 `side/volume/entry_price/opened_at`（[runner.py](file:///d:/Auto-Trading/src/scheduler/runner.py#L2003-L2015)），旧页面读 `price/stop` 永远为 0，本次一并修正。

5. **交易台功能缺失**
   - Qt 版导航只有运行/账户分析/交易账号/交易配置/策略编辑器/策略研究/数据管理（[app.py](file:///d:/Auto-Trading/src/qt_ui/app.py#L29-L44)），没有交易台页面。
   - 旧版交易台能力在 [ctp_probe.py](file:///d:/Auto-Trading/src/ui/ctp_probe.py)，底层复用 `CtpTrader` 的公开方法。

## 2. 目标与非目标

### 目标

1. 所有 QMessageBox/QDialog 深色可读，按钮为中文。
2. 运行页改为 6 张状态卡 + 运行控制 + 全宽日志；启动/停止共用一个按钮，文字与配色随状态切换。
3. 底部状态栏只保留系统级信息：数据源、版本、线程、内存、当前时间。
4. 新增「交易台」页面：资金摘要、持仓/委托/成交三张表、刷新、撤选中、手工下单（买开/卖开/平仓）。
5. 账户分析页增加「从柜台刷新」并支持常驻运行期间自动刷新。
6. 不改动策略、风控、下单撮合与账本规则。

### 非目标

- 不重写 CTP 网关、不新增下单类型、不改变成交入账口径。
- 不在运行页恢复持仓明细表（明细统一放交易台）。
- 不实现「接管/不接管持仓」等新业务语义（当前 Qt 版无入口，避免引入未验证行为）。

## 3. 设计决策

### 3.1 对话框主题与中文按钮

**文件**
- 修改 `src/qt_ui/theme/qss.py`
- 修改 `src/qt_ui/theme/style.qss`
- 新增 `src/qt_ui/widgets/dialogs.py`

**qss.py**
`apply_theme(app)` 在 `setStyleSheet` 之前设置深色 `QPalette`，令牌从 `src.qt_ui.theme.tokens` 读取（`bg/surface_1/surface_2/text/text_secondary`）：

| 角色 | 颜色 |
|---|---|
| `Window` / `Base` / `Button` | `surface_1` / `surface_2` |
| `WindowText` / `Text` / `ButtonText` | `text` |
| `Highlight` | `accent` |
| `HighlightedText` | `accent_text`（缺省用 text） |
| `ToolTipBase` / `ToolTipText` | `surface_3` / `text` |
| `PlaceholderText` | `text_muted` |

**style.qss** 追加：

```css
QMessageBox, QDialog {
    background-color: {{surface_1}};
}
QMessageBox QLabel, QDialog QLabel {
    color: {{text}};
    background: transparent;
}
QMessageBox QTextEdit, QMessageBox QPlainTextEdit {
    background-color: {{surface_2}};
    color: {{text}};
}
```

**dialogs.py**
提供三个函数，全部用显式中文按钮（不依赖系统翻译）：

```python
def confirm(parent, title: str, text: str, *, ok_text: str = "确认", cancel_text: str = "取消") -> bool
def warn(parent, title: str, text: str) -> None
def error(parent, title: str, text: str) -> None
```

实现要点：`QMessageBox(parent)`；`setIcon`；`addButton(ok_text, AcceptRole)` / `addButton(cancel_text, RejectRole)`；`exec()`；`confirm` 返回 `clickedButton()` 的 role 是否为 `AcceptRole`。

**替换点**：`run_page.py` 内所有 `QMessageBox.question/warning/critical`；`desk_page.py` 全部对话框。

### 3.2 运行页重做

**文件**：`src/qt_ui/pages/run_page.py`

**新布局（自上而下）**

1. 运行控制 Card
   - `self.toggle_btn`：运行中显示「停止常驻」+ `Danger`；待命显示「启动常驻」+ `Primary`。
   - `self.once_btn`「单次扫描」（Ghost，运行中禁用）。
   - `self.pause_btn`「只停发单，不停扫描」。
   - 右侧 `self.state_label` 运行中/待命。
   - `self.config_hint` 保留资金配额/最大亏损提示。
2. 状态卡区：`QGridLayout`，3 列 × 2 行，每张 `Card` 内：
   - 主值 `QLabel#MetricValue`（14pt）
   - 明细 `QLabel#CardNote`（自动换行）

| 卡片 | 主值 | 明细 |
|---|---|---|
| 运行状态 | 运行中 / 待命 | `心跳 3 秒前 · 2026-11-30 14:22:05`；无心跳显示「尚未启动」 |
| 执行通道 | `format_exec_card(...)` 首行 | 其余行（CTP 账号/今日盈亏等） |
| 策略引擎 | `N 条腿` | 每腿 `合约 引擎中文名`，换行；引擎名用 `ENGINE_LABELS` |
| 信号周期 | 去重周期 `5分 / 15分` | 「按策略腿去重」；周期映射 `1m→1分, 5m→5分, 15m→15分, 30m→30分, 1h→60分, 1d→日线`，未知原样 |
| 关注品种 | `symbol_card_text(current, scan_symbols)` | 完整品种清单（逗号分隔） |
| 程序持仓 | `空仓` 或 `N 个合约` | 每行 `合约 多/空 N 手 均价 X`，最多 4 行，超出显示「…」 |

数据来源：
- 运行态：`context.worker.status_snapshot()`；未运行时用 `{}`。
- 执行通道：`executor = str((cfg.get("trade") or {}).get("executor") or "sim")`，其余参数取快照 `dry_run/daily_pnl/ctp_ready/ctp_user/ctp_kind/ctp_error`。
- 策略引擎/信号周期：快照 `legs`；`ENGINE_LABELS` 从 `src.ui.app_common` 导入（注意该模块导入 tkinter，改为从 `src.strategy.factory` 导入同名常量，避免 Qt 页拉起 tkinter）。
- 关注品种：`symbol_card_text` 从 `src.ui.dashboard` 导入（纯函数）；若导入有 tkinter 风险，则在本文件内用同样规则实现，避免跨 UI 依赖。
- 程序持仓：`context.worker.positions_snapshot()`，字段 `side/volume/entry_price`。

3. 运行日志 Card：全宽，`QPlainTextEdit`，`maxBlockCount=4000`，保留「清空」。

**删除**：`_build_metrics()`、`runtime_table`、`_refresh_runtime_table()`、`_refresh_positions()` 旧表格、独立 `stop_btn`。

**刷新**：定时器 1000ms（心跳/时钟需要秒级）；`on_show` 启动、`hideEvent` 停止。

**启动逻辑**：保留现有「至少一条策略腿」校验与真实下单确认；确认改用 `dialogs.confirm`。启动/停止后立即 `refresh()`。

### 3.3 底部状态栏改为系统级

**文件**：`src/qt_ui/app.py`

- `_build_status_bar()` 保留 5 个 `QLabel`：`status_source`、`status_version`、`status_threads`、`status_memory`、`status_clock`，删除 `status_strategy`、`status_run`。
- `_tick_status()`（约 L297-306）：
  - 数据源：`(cfg.get("data") or {}).get("source") or "-"`，前缀「数据源」。
  - 版本：`v{__version__}`。
  - 线程：`线程 N`。
  - 内存：`context.memory_text()`。
  - 时间：`QDateTime.currentDateTime().toString("yyyy-MM-dd HH:mm:ss")`。
- 状态栏不再显示策略名与运行状态（运行状态由运行页状态卡承担）。

### 3.4 新增交易台页面

**新文件**：`src/qt_ui/pages/desk_page.py`
**导航**：`NAV_GROUPS` 的「交易」组改为 `[("desk", "交易台"), ("accounts", "交易账号"), ...]`；`PAGE_META["desk"] = ("交易台", "柜台资金、持仓、委托、成交与手工下单")`；`_register_pages()` 增加 `_add("desk", lambda: DeskPage(self.context), "交易台")`。

**数据入口**
```python
def _trader(self):
    bot = getattr(self.context.worker, "bot", None)
    return getattr(bot, "trader", None) if self.context.running else None
```
无 `trader` 时：顶部提示「常驻未启动：交易台需要先启动常驻登录柜台」，禁用下单/撤单/刷新按钮。

**界面**

1. 顶部 Card「柜台资金」
   - `权益`、`可用`、`持仓盈亏` 三个 `MetricValue`。
   - 右侧：`刷新`（Ghost）、提示 `self.hint`。
2. `QTabWidget`：`持仓` / `委托` / `成交`，均为只读 `QTableWidget`（沿用 `_table` 模式）。
   - 持仓列：合约、方向、今仓、昨仓、今仓成本、昨仓成本、浮动盈亏。
   - 委托列：委托号、合约、方向、开平、手数、价格、状态、已成交、均价。
   - 成交列：成交号、委托号、合约、方向、开平、价格、手数、时间。
3. 底部 Card「手工下单」
   - 合约 `QLineEdit`
   - 方向 `QComboBox`：`买开 / 卖开 / 平仓`
   - 平仓方向 `QComboBox`：`多 / 空`（仅「平仓」时启用）
   - 手数 `QSpinBox` 1..1000
   - 价格 `QDoubleSpinBox` 0..1e9，3 位小数
   - 价格方式 `QComboBox`：`限价 / 对手价`
   - `下单`（Primary）、`撤选中`（Danger）
   - 下单前 `dialogs.confirm` 二次确认，文案含合约/方向/手数/价格。

**并发与线程**
- 所有柜台调用放到 `threading.Thread(daemon=True)`，结果通过 `context.post_to_main` 回主线程。
- `self._pulling` 布尔 + `threading.Lock` 防止重复刷新。
- `refresh()`：无 trader 时清空并提示；有则后台依次调用：
  - `trader.fetch_account_snapshot()`（内部写账本，顺带修复账户分析旧数据）
  - `trader.fetch_working_orders()`
  - `trader.fetch_trades()`
  - 然后复制 `trader.gateway.positions`、`trader.gateway.available`、`trader.last_broker_snapshot`、`trader.gateway.table.orders.values()`、`trader.gateway.trades`，`post_to_main` 应用。
- 字段读取全部用 `getattr(view, "long_today", 0)` 之类容错，缺字段显示 0/空，不抛异常。
- `on_show()` 立即 `refresh()` 并启动 3000ms 定时器；`hideEvent()` 停止。

**动作**
- `cancel_selected()`：收集选中行 `order_ref`，逐个 `trader.cancel_ref(ref)`，结果写日志并刷新。
- `place_order()`：校验合约非空、价格/手数合法；映射：
  - 买开 → `side="buy_open"`，`position_side=None`
  - 卖开 → `side="sell_open"`，`position_side=None`
  - 平仓 → `side="close"`，`position_side="long"|"short"`
  - `price = None if 对手价 else 价格框值`
  - `gui_price = "opponent"|"limit"`
  - 构造 `OrderRequest(symbol, side, volume, price=price, gui_price=..., position_side=...)`
  - 后台 `trader.place_order(req)`，`OrderResult.ok` 决定日志级别与提示；随后刷新。

### 3.5 账户分析页柜台刷新

**文件**：`src/qt_ui/pages/accounts_page.py`

- 顶部按钮行新增：
  - `从柜台刷新`（Primary）→ `_pull_counter(silent=False)`
  - 说明标签：`self.counter_hint`（CardNote），显示「常驻运行时可自动从柜台同步」或「先启动常驻」。
- `self._auto_timer = QTimer(self)`，10000ms，`timeout → _pull_counter(silent=True)`。
- `on_show()`：`reload()` + `_auto_timer.start()`；新增 `hideEvent()`：`_auto_timer.stop()`。
- `_pull_counter(silent)`：
  - `trader = context.worker.bot.trader if context.running else None`
  - 无 trader：`silent=True` 时静默；否则 `dialogs.warn(..., "先启动常驻并登录柜台，再刷新")`。
  - 有 trader：检查 `can_pull_from_trader(trader, self._current_id)`（从 `src.ui.account_tab` 导入）；不通过则提示当前账本与柜台账号不匹配。
  - 后台线程调用 `trader.fetch_account_snapshot()`；成功后 `post_to_main(reload + emit_log("已从柜台同步 ..."))`，失败则 `post_to_main` 写日志（silent 时不弹窗）。

### 3.6 测试

**文件**：`tests/test_qt_smoke.py`

- 断言 `NAV_GROUPS` 含 `desk`，`PAGE_META` 含 `desk`。
- `window.navigate("desk")` 后当前页是 `DeskPage`，且不出现「页面初始化失败」。
- 运行页能创建，存在 `toggle_btn`，待命文字为「启动常驻」；模拟 `context.worker.running` 不可行时不强制测运行态。
- 保留现有壳测试与 `navigate` 全页遍历。

### 3.7 版本与文档

- `VERSION` → `59.2.0`
- `CHANGELOG.md` 顶部新增 `## 59.2.0` 段落，列出：对话框深色/中文、运行页 6 卡、状态栏系统级、交易台、柜台刷新、持仓均价字段修正。
- `README.md` 若含页面清单/运行页说明，同步更新导航与功能描述。

## 4. 验收标准

1. 点击「启动常驻」不再弹出空白框；确认框正文可见，按钮为「确认/取消」。
2. 启动成功后按钮立刻变为「停止常驻」且为红色（Danger）；停止后恢复「启动常驻」蓝色（Primary）。
3. 运行页显示 6 张状态卡，心跳与时钟每秒更新；底部状态栏只有数据源/版本/线程/内存/时间。
4. 交易台可见资金摘要与三张表；常驻未启动时有明确提示且动作禁用；启动后手工下单、撤单可用。
5. 账户分析页在常驻运行时点「从柜台刷新」或等待自动刷新，华泰真实账余额/持仓与柜台一致。
6. `python -m pytest tests/test_qt_smoke.py -q` 通过；`ruff check src/qt_ui` 通过。
7. `VERSION/CHANGELOG/README` 已更新。

## 5. 风险与规避

- **tkinter 依赖**：`src.ui.dashboard` / `src.ui.app_common` 可能间接导入 tkinter。运行页优先只导入纯常量/纯函数；若导入链不干净，则在本文件内复制最小映射，避免 Qt 启动拉起 tkinter。
- **柜台调用阻塞 UI**：全部走后台线程 + `post_to_main`，并在页面隐藏时停止定时器。
- **跨线程读 gateway**：后台线程内完成复制，主线程只渲染副本。
- **订单方向合法性**：平仓必须带 `position_side`；未选多/空时拒绝下单并提示。
- **重复刷新**：`_pulling` 锁保证同一时间只有一次柜台查询。

---

## 6. 追加：交易台上半区完整迁移（59.4.0）

### 6.1 背景

上一轮把旧交易台（Tk `src/ui/ctp_probe.py`）的持仓/委托/成交/资金/合约迁到「账户分析」，交易台被精简成只有手工下单卡。用户要求：**交易台页完整恢复旧版上半区**——状态行、操作账与连接登录、行情订阅、5 行盘口、以及全部操作按钮；连接登录要能连仿真柜台；**若常驻已登录 CTP（真实/仿真），不得重复登录，直接接管展示**。

账户分析页的表格保持现状，不在交易台重复造表。

### 6.2 文件与职责

唯一业务文件：`src/qt_ui/pages/desk_page.py`（整页重写）。
沿用模块（不修改）：

- `src/trader/ctp_orders.py`：`ctp_order`、`flatten_order_steps`、`reverse_order_steps`、`prepare_live_ctp_cfg`、`prepare_self_test_cfg`
- `src/trader/ctp_md.py`：`CtpMdClient`、`describe_quote`、`quote_channel_word`
- `src/trader/ctp_display.py`：`account_headline`、`account_pairs`、`contract_search_key`、`describe_contract`
- `src/trader/ctp_logic.py`：`ctp_kind_label`、`normalize_ctp_kind`、`overlay_ctp_profile`、`symbol_key`
- `src/trader/ctp_gateway.py`：`CtpSettings`、`STATUS_TEXT`
- `src/account/session.py`：`resolve_session`（自测账解析）
- `src/ui/sim_counter.py`：`counter_for`（仅自测连接时惰性导入，负责启动本机仿真柜台进程）

### 6.3 页面布局（自上而下）

1. **状态卡** `Card("交易台状态")`
   - `self.hint`：无柜台时必须是「常驻未启动：先连接登录或启动常驻」之类含「常驻未启动」的文字（保留现有冒烟断言）。
   - `self.account_line`：`已登录{仿真账号|真实账号|程序自测仿真柜台} {user_id} AppID {app_id} 前置 {td_front}`；接管常驻时前缀「正在看常驻 · 」。
   - `self.money_line`：`account_headline(gateway.account)`（粗体）。
   - `self.limit_line`：单笔最多 X 手、报撤提醒 Y 笔、最小变动价位 Z。
   - `self.count_line`：今日报单 N 笔、撤单 M 笔；`activity.describe()` 含「阈值」时追加。
   - `self.log_box`：`QPlainTextEdit` 只读，最多 300 行，接收交易台动作回显。
2. **连接与行情卡** `Card("连接登录与行情")`
   - 第一行：`QLabel("操作账")` + `self.kind_combo`（值：仿真账号 / 真实账号 / 程序自测仿真柜台）+ `self.connect_btn`「连接登录」+ 说明文字。
   - 第二行：合约 `self.symbol_edit`（QLineEdit）、价格 `self.price_edit`（QLineEdit，字符串，允许盘口点击回填）、手数 `self.volume_spin`（1..1000）、价格方式 `self.price_mode`（手动/对手价/最新价）、`self.sub_btn`「订阅行情」、`self.diag_btn`「订阅诊断」。
   - 盘口表 `self.quote_table`：`QTableWidget(5, 9)`，列＝合约/最新/买一/买一量/卖一/卖一量/涨停/跌停/行情时间；0 列可编辑，其余只读；价格列（最新/买一/卖一/涨停/跌停）用 accent 色，可点击回填合约+价格。
   - `self.local_time`：本地时间；`self.watch_line`、`self.quote_hint`：说明文字。
   - 初始 5 行来自 `_watch_seed(cfg)`：当前 `trade.symbol` 排第一，其后 `strategy.symbols`，去重保序，不足补空行。
3. **操作按钮卡** `Card("操作")`
   - 撤单选择：`self.order_combo`（列出可撤委托：`编号 合约 价格 剩N`），用于「撤选中委托」。
   - 按钮网格 5 列，顺序：连接登录、刷新持仓、刷新委托、刷新成交、买开、卖开、买平、卖平、平仓、反手、撤选中委托、全撤未成交、暂停报单、恢复报单、错误合约、错误价位、超过手数。
   - 买开/卖开/买平/卖平/平仓/反手与旧版一致：**点击即发**（不弹二次确认），结果写 `log_box` 与主日志。
4. 删除上一版独立「手工下单」卡（合约/价格/手数已合并到行情卡，方向由操作按钮表达），保留 `place_order` 不再作为公开入口。

### 6.4 连接与常驻接管

- `_resident_trader()`：
  ```python
  if not self.context.running: return None
  trader = getattr(getattr(self.context.worker, "bot", None), "trader", None)
  return trader if isinstance(trader, CtpTrader) else None
  ```
- `_try_attach_resident()`（`on_show()` 调用，并可由定时器复查）：
  1. 已在接管直接返回；取 `_resident_trader()`，为空返回。
  2. 若本页自己连过柜台，先 `_drop_session()`（只关自己的，绝不关闭常驻连接）。
  3. `self.trader = trader`，`self._attached_resident = True`，`kind_combo` 显示该 trader 的账别并 `setEnabled(False)`。
  4. 常驻会话已 ready → `_paint_logged_in_header(attached=True)` + 后台 `_sync_attached_desk()`；未 ready → 每 400ms 轮询最多 40 次。
- `_connect()`：
  - 已接管：ready 时重新同步，未 ready 提示稍等。
  - 常驻存在但还没登录完成：提示等待，不另开连接。
  - `context.running` 且常驻在用 CTP：提示「常驻已经在用 CTP 连这个账号，请停止常驻后再单独登录」。
  - 否则按操作账自行登录：`_ensure()` 组 cfg → 背景线程 `trader.connect()` → 成功后画状态、同步资金/持仓/委托/成交、开行情。
- `_ensure()`：自测走 `resolve_session(root, cfg, account_id=ta.SELF_TEST_ACCOUNT_ID)` + `prepare_self_test_cfg`；仿真/真实走 `prepare_live_ctp_cfg` + `overlay_ctp_profile`，真实账缺前置/资金账号时明确提示。
- 自测登录前在后台调用 `counter_for(self.context).start()` 启动本机仿真柜台；失败把原因写日志，不弹崩溃。
- `_on_kind_change()`：接管常驻时禁止切换并回退显示；自连时若账别变了就 `_drop_session()` 并要求重新登录。

### 6.5 行情订阅

- 仿真/真实：`CtpMdClient(trader.settings)`，`start()` 成功后 `subscribe_many(_watch_symbols())`；自测：`self.md = None`，盘口由柜台 `query_price_band` 补。
- `_watch_symbols()` = 盘口非空合约 + 上方 `symbol_edit`，`symbol_key` 去重；`_ensure_top_row()` 保证当前合约至少占一行（空行优先）。
- `_load_price_band(symbol)`：后台调用 `trader.gateway.query_price_band`，读 `getattr(gateway, "_instrument", {})`，`md.apply_tick(band, replace_empty=False)`（缺卖一不擦已收报价），再回填盘口。
- `_refresh_quote()` 由 500ms 定时器驱动：逐行 `md.latest_for(symbol)` → `describe_quote` → 仅在签名变化时更新表格；同时更新本地时间。
- 点击盘口价格列：`symbol_edit` 设为该行合约、`price_edit` 设为该价格、`price_mode` 切「手动」；价格为「—」时给出对应缺价提示。
- `_sub_diagnose()`：逐个合约读 `md.sub_status` 与 `stale_seconds_for`，把接受/拒绝/多久没行情写进日志。

### 6.6 操作按钮语义

- 刷新持仓/委托/成交：`_need_login()` 后在后台 `fetch_account_snapshot()` / `fetch_working_orders()` / `fetch_trades()`，结果写日志；账户分析页下次刷新即读到同一份 gateway 数据。
- 买开/卖开/买平/卖平：`_send` → `_place_chain([{side, position_side}])`；买平=`close`+`short`，卖平=`close`+`long`。
- 平仓：按 `gateway.positions[symbol]` 的 `flatten_order_steps` 逐边平；无持仓提示。
- 反手：`reverse_order_steps`；锁仓/空仓按旧版提示，不报单。
- 价格方式：`手动` 用价格框；`最新价` 用盘口最新；买开（或平空）用卖一，其余用买一；没报价则中止并提示。
- 报单统一 `ctp_order(...)` + `trader.place_order(req, max_volume=_current_order_limit(trader))`；`_current_order_limit` 复刻旧版「按当前配置重新压本机上限」。
- 全撤未成交：`trader.cancel_all_working()`。
- 撤选中委托：取 `order_combo` 当前项的 `order_ref`，`trader.cancel_ref(ref)`；无可撤委托时提示。
- 暂停/恢复报单：`gateway.trading_paused`；接管常驻时同时 `context.worker.set_orders_paused(...)`。
- 错误合约（`XXXX` + 价 1）/错误价位（价 ± tick/2）/超过手数（上限+1）：走同一 `place_order`，应被本机拦截并在日志显示原因，便于柜台必测。

### 6.7 线程与刷新

- 所有柜台调用 `threading.Thread(daemon=True)`；结果只用 `context.post_to_main` 回主线程。
- `self._busy` 防重入：忙时按钮点按只提示「上一步还没结束」。
- 单一定时器 `QTimer(500ms)`：刷新盘口、资金行、报撤计数、撤单下拉、本地时间；并复查接管状态（常驻停止后自动解除接管引用，不 shutdown 常驻）。
- `on_show()`：启动定时器 + `_try_attach_resident()`；`hideEvent()`：停止定时器。
- `_say(text)`：本地 `log_box` + `logger.info("交易台：{}", text)`，同句不连续重复。

### 6.8 测试与验收

- `tests/test_qt_smoke.py` 现有断言保留：`DeskPage` 可导航、无常驻时 `hint` 含「常驻未启动」。
- 追加轻量断言：`desk.quote_table.rowCount() == 5`、`desk.connect_btn` 与 17 个操作按钮存在、操作账选项含「程序自测仿真柜台」。
- `python -m pytest tests/test_qt_smoke.py tests/test_architecture.py -q` 通过；`ruff check src/qt_ui` 通过。
- 离屏实例化交易台截图/检查：5 行盘口、状态行、按钮组齐全；无柜台时按钮可点但动作给出明确提示。

### 6.9 版本与文档

- `VERSION` → `59.4.0`。
- `CHANGELOG.md` 顶部新增 `## 59.4.0`：交易台恢复状态行、操作账连接登录、行情订阅/诊断、5 行盘口、全部操作按钮；常驻 CTP 自动接管不重复登录；自测柜台连接。
- `README.md` 的页面说明同步：交易台包含行情与手工开平撤，表格数据仍在账户分析。
