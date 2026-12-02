# Qt 界面迁移后全面审计与收口

## 1. 目标

对旧版 CustomTkinter（`src/ui/`）→ 新版 PySide6（`src/qt_ui/`）迁移后的项目做一次证据驱动审计，回答三问：

1. 旧版界面功能是否完整迁移；
2. 交易链路与回测链路是否畅通、是否与旧版等价；
3. 是否存在代码质量、冗余、逻辑错乱、非预期调用与参数传递错误。

审计结论之后，只修「迁移遗漏」与「低危代码问题」，后台策略/风控/回测算法不做任何改动。

## 2. 已核实结论（审计基线，不再重复排查）

### 2.1 页面注册与实现

- `src/qt_ui/app.py` 的 `NAV_GROUPS` 与 `_register_pages()` 注册 20 个页面，全部有真实实现；
  `PlaceholderPage` 仅在页面构造抛异常时兜底，不代表未迁移。
- 旧版 8 个主 Tab 已全部对应：运行 / 账户分析 / 交易台 / 交易账号 / 配置(+策略腿) / 风控 / 策略研究(回测·交叉·优化·复盘·因子·治理·编辑器) / 数据管理 / 测试工具(上线检查·仿真柜台·试跑·点击下单·完整自检)。

### 2.2 未迁移清单（唯一确定缺口）

| 页面 | 缺失项 | 旧版参照 |
| --- | --- | --- |
| 交叉测试 `research_cross_page.py` | 「用最近优化参数做多品种验收」 | `src/ui/picker_tab.py:186` |
| 交叉测试 | 「组合回测（勾选的品种）」 | `src/ui/picker_tab.py:866` |
| 交叉测试 | 「导出本次交叉测试」 | `src/ui/picker_tab.py:197` |
| 交叉测试 | 「全选 / 全不选」勾选名单批量操作 | `src/ui/picker_tab.py` 名单区 |
| 交叉测试 | 双击结果行查看 K 线 | `src/ui/picker_tab.py:227` |
| 交易配置 `config_page.py` | 「配置存档」下拉 +「一键应用选中的配置」+「删除选中的存档」 | `src/ui/config_support.py`、`config_tab_sections.py` |

连带缺陷：`src/qt_ui/pages/optimize_page.py:1317` 调用 `add_preset` 写入存档后，提示用户去配置页「配置存档」应用，但配置页没有该入口 → 断头路。

### 2.3 非缺失（位置调整）

- 策略腿页「标定下单坐标」已迁移到 `order_simulator_page.py`（「标定点击坐标」）。

### 2.4 交易链路

- 新版 `run_page.start()` 复用 `BotWorker` / `TradingBot`，与旧版 `run_tab._on_start` 同源；
  保留策略腿必填校验、交易台重复登录拦截、CTP 对账、`dry_run`、真实资金二次确认。
- `src/trader/go_live.py` 由「拦截策略开仓」改为「只提示」，是 60.3.10 的**有意行为变化**，须在 README 显式记录，不要回退。
- 备份证据：`src/scheduler/runner.py` 删除 `live.multi_symbol.scan_interval_sec` 抬间隔逻辑与盘前审计调用；`src/scheduler/session_audit.py`、`src/strategy/session_audit.py` 已删除。
- `src/scheduler/order_pricing.py` 的 `max_entry_bias_atr` 改为从策略腿读取（不再读 `trade` 副本）。

### 2.5 回测 / 优化链路

- 新旧均调用 `run_backtest` / `run_backtest_rollover` / `save_backtest_report` / `optimize_strategy`；
  报告落盘 `data/backtest_last.json`、`data/optimize_last.json` 路径一致。
- 60.x 累计的后台改动（策略开关 `use_dir_filter/use_sig_filter/use_bias_filter/exit_*` 默认 True、`price_tick_for` 统一、成交记录新增 `risk`/`risk_per_lot`、`report_text.py` 新增）均来自功能提交，不是 GUI 迁移误改。

### 2.6 代码质量现状

- `python -m ruff check src tests`（E4/E7/E9/F/W）：通过。
- `ruff --select F401,F811,F821,E9,B`：仅 2 条低危 —— `src/qt_ui/pages/desk_page.py:944` B905（`zip` 缺 `strict=`）、`src/qt_ui/pages/research_factor_page.py:776` B008（lambda 默认值调用）。
- `mypy src/qt_ui --ignore-missing-imports`：41 文件通过。
- `pytest tests -q --ignore=tests/test_ui_regression.py`：仅 `test_resident_guard_requires_user_id` 失败，为既有文案不一致，与迁移无关；`test_ui_regression.py` 因本机缺 Tcl 排除。
- 架构耦合（可接受，暂不改）：Qt 侧复用 `src/ui/bot_worker.py`、`config_presets.py`、`sim_counter.py`、`app_common.py`、`coord_picker.py`、`order_simulator.py`。

## 3. 本次要做的改动（最小集）

1. **补齐交叉测试 5 个入口**（不改算法，只接现有函数）：
   - 多品种验收：读取 `data/optimize_last.json` 的最近参数 → 对勾选品种逐个跑 `run_backtest`，汇总文本；
   - 组合回测：勾选品种合成组合权益，复用旧版组合回测实现（移植 `picker_tab.py:866` 起的调用方式）；
   - 导出：把结果区文本写 CSV/JSON 到 `data/`；
   - 全选 / 全不选：对三份勾选名单批量置位；
   - 双击行看 K 线：复用现有 K 线弹窗组件。
2. **补齐配置存档**：`config_page.py` 增加存档下拉 + 应用 + 删除，读写走 `src/ui/config_presets.py`；
   应用后调用 `context.save()` 与 `context.reload()`，并刷新策略腿页。
3. **消掉 optimizer 断头路**：确保第 2 项落地后 `optimize_page.py:1317` 的提示可达。
4. **修 2 条低危 lint**：`desk_page.py:944` 加 `strict=False`；`research_factor_page.py:776` 改为具名函数或提前计算。
5. **文档**：README 明确 `go_live` 只提示不拦截；CHANGELOG/README/VERSION 升到 `60.13.2`。

## 4. 不做的事

- 不改 `src/strategy/**`、`src/backtest/**`、`src/risk/**`、`src/scheduler/**` 的任何算法与阈值；
- 不删除旧版 `src/ui/`；
- 不重构 Qt 与 `src/ui` 的复用关系。

## 5. 验收

- `python -m ruff check src tests` 通过；`ruff --select F401,F811,F821,E9,B` 只剩 0 条。
- `pytest tests -q --ignore=tests/test_ui_regression.py` 不新增失败。
- 新增 `tests/test_qt_smoke.py` 断言：交叉测试页存在 5 个入口、配置页存在存档下拉与应用/删除按钮。
- 手工：优化页写存档 → 配置页能选中并应用 → 策略腿页参数同步变化。
