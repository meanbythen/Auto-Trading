# 运行页状态卡收敛 Spec（60.3.5）

## 1. 背景与已确认结论

当前运行页 6 张状态卡中，「执行通道」和「风控管理」都在展示当日动态盈亏：

- 执行通道：`真实 20318052 · 今日-112元 · 数据源 tq`
- 风控管理：`单日最大亏损 5,000 · 当日 -112`

同一指标重复，且执行通道应只回答「通道/连接」问题。风控卡里的单日最大亏损是日亏熔断的直接阈值，当日盈亏与它并排才有可读性，因此**当日盈亏只在「风控管理」卡展示**。

数据源目前只是执行通道 detail 里的小字 `数据源 tq`，无法体现连接/健康状态。`TradingBot.status_snapshot()` 已提供 `market_health`，每行含 `status`（`ok`/`stale`/`error`/`cache`/`fallback`/`slow`/`synthetic`）、`error`、`stale`、`signal_bar_age_minutes`、`signal_bar_time`、`issue`、`source`、`synthetic` 等字段，足以聚合成一条健康状态。展示位置放在执行通道卡内、与 `CTP 已连接` 同级的 14pt 彩色行。

暂停报单按钮旧版语义已确认（`src/ui/dashboard.py:436-468`）：

- 未启动常驻：`state="disabled"`、文字「暂停报单」、灰色不可点；
- 运行中未暂停：红色可点、文字「暂停报单」；
- 已暂停：强调色可点、文字「恢复报单」。

## 2. 目标

1. 当日盈亏只在「风控管理」卡出现一次，执行通道与当前账户不再展示。
2. 执行通道卡新增 14pt 彩色数据源健康行，实时反映 `market_health`，异常时给出 tooltip 原因。
3. 暂停报单按钮按旧版三态切换：灰色禁用 / 红色可点 / 强调色恢复。
4. 更新测试、CHANGELOG、README、VERSION（60.3.5）。

## 3. 非目标

- 不改 `format_exec_card` 的旧版 Tk 行为（旧界面仍传 `daily_pnl`）。
- 不改后台 `market_health` 采集、风控熔断或下单逻辑。
- 不重构状态卡布局与其余卡片。

## 4. 具体改动

### 4.1 `src/qt_ui/pages/run_page.py`

#### 4.1.1 数据源健康行控件

在 `_build_status_cards()` 的 `else` 分支内，为 `key == "channel"` 追加：

```python
if key == "channel":
    self.channel_data_label = QLabel("")
    self.channel_data_label.setWordWrap(True)
    self.channel_data_label.setStyleSheet(
        f"font-size: 14pt; color: {tokens.TEXT_MUTED};"
    )
    card.body().addWidget(self.channel_data_label)
```

位置在 `value` 之后、`detail` 之前，保证与 CTP 主状态同级。

#### 4.1.2 执行通道卡刷新

`_refresh_channel_card(cfg, status, running)`：

- `format_exec_card(...)` 不再传 `daily_pnl`。
- `detail` 只保留柜台详情（如 `真实 20318052` / `正在登录柜台`），删除 `数据源 xxx` 拼接。
- 调用新增 `_data_health(cfg, status, running)`，把返回的 `(文字, 颜色, tooltip)` 写入 `self.channel_data_label`：

```python
text, color, tip = self._data_health(cfg, status, running)
self.channel_data_label.setText(text)
self.channel_data_label.setStyleSheet(f"font-size: 14pt; color: {color};")
self.channel_data_label.setToolTip(tip)
```

#### 4.1.3 新增 `_data_health`

签名：

```python
def _data_health(
    self, cfg: dict[str, Any], status: dict[str, Any], running: bool
) -> tuple[str, str, str]:
```

逻辑（`source_label` 来自 `src.data.quote_check`，顶部新增 import）：

- `label = source_label((cfg.get("data") or {}).get("source"))`，空则「行情」。
- `rows = [r for r in (status.get("market_health") or {}).values() if isinstance(r, dict)]`
- 未运行 → `("行情 {label} 待命", TEXT_MUTED, "启动常驻后检测行情连接")`
- 无行 → `("行情 {label} 检测中", TEXT_SECONDARY, "首轮扫描后显示行情状态")`
- 有 `status=="error"` 或非空 `error` → `("行情 {label} 异常", DANGER, 第一条错误)`
- 有 `status=="stale"` 或 `stale` → `("行情 {label} 延迟", WARN, 最大 signal_bar_age_minutes)`
- 有 `status=="fallback"` 或 `fallback_from` → `("行情 {label} 回退", WARN, 备源说明)`
- 有 `status in {"slow","cache"}` → `("行情 {label} 偏慢", WARN, issue 说明)`
- 有 `synthetic` → `("行情 {label} 假数据", WARN, "当前为演示/合成行情")`
- 否则 → `("行情 {label} 正常", OK, 最新K线与下载耗时)`

颜色使用 `tokens.OK / WARN / DANGER / TEXT_SECONDARY / TEXT_MUTED`。

#### 4.1.4 暂停报单三态

`_refresh_controls()` 中替换现有 `setEnabled(running)` + 文字逻辑：

```python
paused = running and self.context.worker.orders_paused()
self.pause_btn.setEnabled(running)
if not running:
    name, pause_text = "Ghost", "暂停报单"
elif paused:
    name, pause_text = "Primary", "恢复报单"
else:
    name, pause_text = "Danger", "暂停报单"
```

文字与 `objectName` 变化时更新并 `_repolish(self.pause_btn)`；tooltip 保持现有「暂停/恢复」文案。

#### 4.1.5 当日盈亏口径文案

`_refresh_risk_card()` 按当前账本口径给同一数值配不同文案：

- 账本 `funding == "ctp"`（`is_ctp_book(load_active_id(root))` 为真）：`当日动态盈亏`，因为 `daily_pnl` 来自 `broker_day_pnl`，是柜台动态权益，含持仓浮盈。
- 其余账本（GUI 实盘 / 模拟）：`当日累计盈亏`，因为 `daily_pnl` 来自 `today_realized_pnl(book)`，只含当日已实现交易盈亏与手续费。

读取账本失败时按「当日累计盈亏」兜底。

#### 4.1.6 运行页信息归属与主次（60.3.6）

- 执行通道：连上后 `detail` 置空，不再重复「真实 20318052」；未连接/连接中仍保留原因。账号统一由「当前账户」卡展示。
- 执行通道字体：`CTP 柜台` 与数据源健康行都套用 `MetricValue`，字号/字重/字族一致；数据源文案改为「行情数据源 天勤 待命/正常/延迟/异常」。
- 风控管理：大字主位改为当日动态/累计盈亏（负红、正绿、零普通，未运行「待命」）；资金、单日最大亏损、单笔风险、保证金、每日单数全部降为小字。
- 资金格式：`>=1e8` 用亿，`>=1e5` 用万，其余 `f"{value:,.2f} 元"`，如 `40,279.11 元`。
- 当前账户：只保留账户名、真实/仿真环境、账本；去掉通道名与「连接」档案。
- 运行控制：删除与「运行状态」卡重复的「运行中/待命」标签；行尾保留弹性空白，启动常驻/暂停报单恢复原紧凑宽度。

### 4.2 `src/qt_ui/theme/style.qss`

新增禁用态，确保灰色可靠（QSS 的 `color` 会覆盖 Fusion 调色板）：

```css
QPushButton#Ghost:disabled {
    background: transparent;
    border-color: {{edge_soft}};
    color: {{text_muted}};
}
```

### 4.3 测试 `tests/test_qt_smoke.py`

- 暂停按钮：
  - 运行未暂停：`isEnabled()`、文字「暂停报单」、`objectName()=="Danger"`；
  - 点击后：文字「恢复报单」、`objectName()=="Primary"`；
  - 再点击：文字「暂停报单」、`objectName()=="Danger"`；
  - 恢复原 bot：`not isEnabled()`、`objectName()=="Ghost"`。
- 执行通道：
  - 不传 `daily_pnl`，断言 value/detail 不含「今日」；
  - 删除 `"数据源 tq" in detail`，改为 `"数据源" not in detail`；
  - `{}` 快照 → `channel_data_label.text()=="行情 天勤 检测中"`；
  - `status=="ok"` → 「正常」且样式含 `tokens.OK`；
  - `status=="stale"` → 「延迟」且样式含 `tokens.WARN`；
  - `status=="error"` → 「异常」且样式含 `tokens.DANGER`。
- 风控卡：运行态断言 detail 含 `当日 -5,200`，确认盈亏唯一展示处。

### 4.4 文档与版本

- `VERSION` → `60.3.5`
- `CHANGELOG.md` 增加 60.3.5 条目
- `README.md` 版本号同步
- 如涉及版本门禁文件（`docs/软件测试` 等），按既有流程同步

## 5. 验证步骤

1. `ruff check src tests`
2. `pytest tests/test_qt_smoke.py tests/test_exec_card.py tests/test_version.py -q`
3. 人工检查运行页三种暂停按钮状态与数据源健康行颜色。
4. 版本门禁脚本（如 `tools/check_doc_versions.py`）通过。

## 6. 验收标准

- 全程序仅「风控管理」卡展示当日盈亏。
- 执行通道卡有一条 14pt 彩色行情状态行，正常绿、延迟橙、异常红、待命灰。
- 暂停报单按钮待命灰色禁用、运行红色可点、暂停强调色「恢复报单」。
- 目标测试与 ruff 全过，版本 60.3.5 三处同步。
