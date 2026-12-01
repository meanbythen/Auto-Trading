# 运行页旧版迁移逐项验收 Spec（60.3.7）

## 1. 背景

对照旧版 Tk 运行页（`src/ui/run_tab.py`、`src/ui/dashboard.py`）逐项检查新版运行页（`src/qt_ui/pages/run_page.py`）的迁移完整度。新版已有：启停常驻、暂停报单三态、dry_run、6 张状态卡、行情健康行、运行日志。以下旧功能尚未迁移，本 Spec 只处理已确认的 P0/P1/P2 范围。

已确认不迁移（用户未选）：核对委托、手工单录入、不接管持仓显示。新版账户页已有委托查询与撤单，继续搬运旧界面的手工交易闭环收益低、风险高。

## 2. 验收结论

| 旧版功能 | 新版现状 | 评估 | 决定 |
| --- | --- | --- | --- |
| 上线四阶段 + 华泰必测 | 无 | P0 安全链路，缺它无法约束策略向真实账户发单 | 迁移到交易账号页，并在启动前校验 |
| 启动前置：阶段拦截、账本对齐、常驻账本守卫、④过夜保护提醒 | 无 | P0，直接防止错账户/重复下单 | 迁入 `RunPage.start()` 前置检查 |
| 运行提示：告警、熔断、对账、上次未保护退出、手工持仓、冻结品种、健康停开仓、动态减仓 | 无 | P1，异常只写日志，界面看不到 | 新增「运行提示」卡，有内容才显示 |
| 坐标标定工具 | 无 | P2 工具，GUI 点击通道换屏后必用 | 测试工具页加按钮 |
| 一键导出全部 Excel | 无 | P2 工具，旧账户页已有 | 账户页加按钮 |
| 登录时间自动启动常驻 | 无 | P2，无人值守需要 | 主窗口定时器调运行页 |
| 策略腿止损周期展示 | 只显示信号周期 | P2，旧版同卡展示两个周期 | 策略腿行补「止损 N分」 |
| 核对委托 / 手工单录入 / 不接管持仓 | 未迁移 | 新版账户页已覆盖委托查看与撤单，手工录入属旧交互 | 不迁移 |

## 3. 目标

1. 交易账号页可查看/切换上线阶段、勾选华泰必测、标记本阶段完成、进入下一步。
2. 运行页启动前执行与旧版一致的安全前置检查；定时启动复用同一套检查。
3. 运行页新增「运行提示」卡，汇总运行中的异常与提醒。
4. 补齐 4 个 P2 工具/展示项。
5. 更新测试与 60.3.7 文档版本。

## 4. 非目标

- 不实现核对委托、手工单录入、不接管持仓显示。
- 不改后台风控、对账、行情采集逻辑。
- 不改 `go_live.py` 的四阶段规则与华泰必测清单。
- 不改旧版 Tk 界面行为。

## 5. 具体改动

### 5.1 P0：交易账号页「上线阶段」卡

文件：`src/qt_ui/pages/credentials_page.py`

在 `_build_ui()` 的「账号」卡之后、账号列表之前插入 `Card("上线阶段", "①手工仿真 → ②手工真实 → ③策略仿真 → ④策略真实；①②不会让策略报单")`，包含：

- `self.stage_combo: QComboBox`：按 `STAGE_ORDER` 顺序加入 `STAGE_LABELS`，`userData` 为阶段 key。
- `self.stage_hint: QLabel`：`CardNote` + 自动换行，显示 `stage_hint(stage)`。
- `self.stage_done_btn: QPushButton("本阶段完成")`，`Primary`。
- `self.next_stage_btn: QPushButton("进入下一步")`，`Ghost`；无下一步或 `why_cannot_enter(state, next)` 非空时禁用。
- 华泰必测区：标题 `"华泰必测（①完成前逐项勾选）"`，用 `QGridLayout` 两列放 `HUATAI_REQUIRED` 的 11 个 `QCheckBox`，存入 `self.huatai_checks: dict[str, QCheckBox]`。
- `self._go_live_state` 缓存最近一次 `load_state(self.context.root_dir)`。

新增方法：

- `_refresh_go_live(state: dict | None = None) -> None`
  - 取 `current_stage_from_cfg(self.context.clone_cfg())` 作为当前阶段；`blockSignals` 同步 combo。
  - 更新 hint 为 `stage_hint` 前加 `①✓ ②✓ ③ ④` 进度前缀。
  - 同步 11 个华泰勾选框与 `state["huatai"]`。
  - `next_stage` 为空或 `why_cannot_enter(state, nxt)` 非空时禁用「进入下一步」，并在 tooltip 写原因。
- `_on_stage_changed(index: int) -> None`
  - 读取 `self.stage_combo.currentData()`；`why_cannot_enter(state, chosen)` 非空则 `warn` 并把 combo 退回原阶段。
  - 通过后 `apply_stage_to_cfg(cfg, chosen)`、`state["stage"] = chosen`、`save_state(root, state)`、`context.save(cfg)`、`_refresh_go_live`。
- `_on_stage_done() -> None`
  - `mark_stage_passed(state, stage)`；失败 `warn`；成功后 `save_state`。
  - 若 `next_stage(stage)` 存在且 `why_cannot_enter` 为空，则把 `state["stage"]` 设为下一步并 `apply_stage_to_cfg` + `context.save`，提示「已进入下一步」。
  - 始终 `_refresh_go_live`。
- `_on_next_stage() -> None`：同上的「进入下一步」独立动作，不标记完成。
- `_on_huatai_toggled(key: str, checked: bool) -> None`：写回 `state["huatai"][key]` 并 `save_state`，随后刷新下一步按钮状态。

`on_show()`/`reload()` 末尾调用 `_refresh_go_live()`。

### 5.2 P0：运行页启动前置检查

文件：`src/qt_ui/pages/run_page.py`

新增 `_preflight(self, cfg: dict[str, Any], *, auto: bool = False) -> bool`，在 `start()` 中 `cfg["dry_run"]` 赋值后、写配置前调用。规则与旧版 `_on_start` 一致：

1. `strategy_order_block_reason(cfg)` 非空（CTP 通道仍在①②）→ 提示「这一步请用交易台」并返回 `False`。
2. `stage = current_stage_from_cfg(cfg)`；`allows_strategy_orders(stage)` 为真时，`blocked = why_cannot_enter(load_state(root), stage)`，非空则提示「还不能让策略自动下单」并返回 `False`。
3. `capabilities_for(executor).orders_via_broker` 为真时：
   - `align_active_book_to_ctp(root, cfg, running=False)`，返回文字写日志；
   - `resident_book_guard(root, cfg)` 非空 → 提示「先核对账户」并返回 `False`。
4. `stage == STAGE_AUTO_LIVE` 时把 `overnight_unprotected_notice(live=True, dry_run=bool(cfg["dry_run"]))` 拼进真实资金确认文案。
5. 非模拟时统一一次确认：`"策略将用和交易台同一套接口，向真实资金账户报单。\n\n确认前置、资金账号都填对了吗？" + 过夜保护提醒`；取消返回 `False`。删除 `start()` 中原有的单独真实下单确认块，避免二次弹窗。

`auto=True`（定时启动）时不弹窗：失败原因写运行日志并返回 `False`；真实资金确认改为日志「定时启动：真实资金自动下单」后继续。`start()` 增加关键字参数 `auto: bool = False`，`_on_toggle` 保持默认。

### 5.3 P1：运行页「运行提示」卡

文件：`src/qt_ui/pages/run_page.py`

- `_build_ui()` 在状态卡网格与日志卡之间插入 `self.notice_card = self._build_notice_card()`，默认 `hide()`。
- 卡内 `self.notice_label: QLabel`，富文本、自动换行；卡标题「运行提示」，副标题「只在有异常或提醒时出现」。
- `refresh()` 增加 `self._refresh_notices(status, running)`。
- `_refresh_notices` 规则（按优先级，逐条累积；重复文案去重）：
  - 未运行 → `hide()` 并返回。
  - `unprotected_resume` → 红：`上次退出时仍有持仓/挂单：本轮先对账评估止损，恢复前不报单`。
  - `halted` → 红：`已熔断：{halt_reason 或 达到风控上限}`。
  - `health.get("entry_blocked")` → 橙：`策略健康检查拦下开仓：{health.message}`。
  - `reconcile`：`queried` 为假 → 橙 `柜台对账暂不可用：本轮不修复持仓`；`ok` 为假 → 橙 `柜台对账不一致：{diffs 前 2 条}`。
  - `manual_holdings` 非空 → 橙 `有 N 个手工持仓未被策略接管，自动交易已避开`。
  - `frozen_symbols` 非空 → 橙 `冻结品种：{前 3 个}`。
  - `dynamic` 含「正常」以外的文字 → 橙，原样展示。
  - `last_alert` 有 `message`：`recovered` 为真 → 灰 `（已恢复）{message}`；`level=="error"` → 红；其余 → 橙。
  - `ctp_flow` 只是报撤单计数，不进入提示卡，避免常驻提示条常亮。
  - 无内容 → `hide()`；有内容 → `show()`，tooltip 使用纯文本换行版。

### 5.4 P2-1 坐标标定入口

文件：`src/qt_ui/pages/order_simulator_page.py`

- 动作行最左侧加 `self.coord_btn = QPushButton("标定点击坐标")`，`Ghost`。
- `_on_pick_coords()`：常驻运行中 `warn` 并返回；否则 `subprocess.Popen(picker_launch_command(), creationflags=...)`，Windows 且启动器不是 `pythonw.exe`/`auto-trading.exe` 时加 `CREATE_NO_WINDOW`；日志「已打开坐标标定窗口」。
- 坐标标定只改 `cfg["trade"]["gui"]` 坐标，不启动常驻、不下单。

### 5.5 P2-2 一键导出全部

文件：`src/qt_ui/pages/accounts_page.py`

- 顶部操作行加 `self.export_btn = QPushButton("一键导出全部")`，`Ghost`。
- `_on_export_all()`：`QFileDialog.getSaveFileName` 默认 `default_workbook_path(self.context.root_dir)`；调用 `export_all(root, path)`；成功弹「已导出」并列出各表行数；失败 `error`。
- 需要信息弹窗：在 `src/qt_ui/widgets/dialogs.py` 增加 `info(parent, title, text)`，与 `warn` 同构、`QMessageBox.Information`。

### 5.6 P2-3 登录时间自动启动

文件：`src/qt_ui/app.py`、`src/qt_ui/pages/run_page.py`

- `MainWindow.__init__` 增加 `self._login_timer = QTimer(self)`，间隔 20000ms，`timeout` 调 `_check_login_time`；新增 `_check_login_time()`：`page = self._pages.get("run")`，有 `maybe_start_at_login_time` 就调用。
- `RunPage.__init__` 增加 `self._login_fired: set[str] = set()`。
- `RunPage.maybe_start_at_login_time()`：
  - 已运行直接返回；读 `cfg["schedule"]["login_times"]`，当前 `HH:MM` 不在列表返回。
  - 以 `"YYYY-MM-DD HH:MM"` 去重，同一分钟只触发一次。
  - `capabilities_for(executor).window_driven` 为真：日志「同花顺通道需人工打开并登录，未自动启动」并返回。
  - 其余通道日志「到点 HH:MM：自动启动常驻」后调用 `self.start(auto=True)`。
- 定时启动仍执行 5.2 的全部阶段/账本检查，只有人工确认被跳过。

### 5.7 P2-4 策略腿止损周期

文件：`src/qt_ui/pages/run_page.py`

`_refresh_engine_card` 每条腿行改为：

```text
{合约} · {策略} · 信号 {信号周期} · 止损 {止损周期}
```

`trail_timeframe` 取配置腿的 `trail_timeframe`，缺失时回退 `timeframe`；周期沿用 `_timeframe_label`。保持 10.5pt 小字与现有卡片风格。

### 5.8 测试

文件：`tests/test_qt_smoke.py`

1. 运行页 `test_run_page_*` 现有用例中补充：
   - 策略腿含 `trail_timeframe: "60"` 时 `engine_legs_text()` 同时含「信号 15分」「止损 60分」。
   - `_refresh_notices`：`{"halted": True, "halt_reason": "日亏", "unprotected_resume": True, "reconcile": {"queried": False}, "manual_holdings": {"rb": {}}, "frozen_symbols": ["fu"]}` → 卡可见且文案含「已熔断」「恢复前不报单」「对账暂不可用」「手工持仓」「冻结品种」；空快照 → `isHidden()`。
   - `_preflight`：CTP + `desk_sim` 阶段时返回 `False`，`context.start_bot` 未被调用（monkeypatch `warn/error`）。
2. 交易账号页新增用例：`CredentialsPage(context)` 后断言 `stage_combo.count()==4`、`len(huatai_checks)==11`；写入全部华泰勾选后 `_refresh_go_live` 使「本阶段完成」可点。
3. `test_other_test_tool_pages`：断言 `order.coord_btn.text()=="标定点击坐标"`；`AccountsPage` 断言 `export_btn.text()=="一键导出全部"`。

### 5.9 文档与版本

- `VERSION` → `60.3.7`
- `CHANGELOG.md` 增加 60.3.7 条目
- `README.md` 版本号同步（当前版本至少出现 3 次）
- 运行 `python tools/check_doc_versions.py`，按结果同步架构/设计 HTML 的文件数、行数、测试数统计

## 6. 验证步骤

1. `ruff check src tests`
2. `pytest tests/test_qt_smoke.py tests/test_exec_card.py tests/test_version.py -q`
3. `python tools/check_doc_versions.py`
4. 人工检查：
   - 交易账号页切①②时被拦、勾完华泰后①可完成；
   - 运行页 CTP ①②阶段启动被拦；③④通过账本守卫后才启动；
   - 运行中触发熔断/对账异常时「运行提示」出现，恢复后消失；
   - 测试工具页坐标标定、账户页导出、定时启动、策略腿止损周期显示正常。

## 7. 验收标准

- 旧版运行页 P0/P1/P2 已迁移项全部可用；未迁移项在本文档有明确结论。
- 启动安全前置与旧版行为一致，定时启动复用同一套检查。
- 「运行提示」无内容时不占位，有异常时颜色分级正确。
- 全部目标测试、ruff、文档版本校验通过，版本 60.3.7 同步。
