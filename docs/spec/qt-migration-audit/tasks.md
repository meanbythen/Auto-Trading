# Tasks — Qt 界面迁移收口

> 依赖 `spec.md` 第 2 节的审计结论。按顺序执行，每项完成后跑一次对应检查。

## T1 修低危 lint（独立，可先做）

- [x] `src/qt_ui/pages/desk_page.py:944`：`zip(...)` 增加 `strict=False`（两侧长度不等是预期行为）。
- [x] `src/qt_ui/pages/research_factor_page.py:776`：把 lambda 默认值里的 `len(...)` / `sorted(...)` 提到外层变量，消除 B008。
- 验证：`ruff --select F401,F811,F821,E9,B src/qt_ui` 无输出。

## T2 交叉测试页补齐 5 个入口

文件：`src/qt_ui/pages/research_cross_page.py`

- [x] 顶部按钮行加「全选 / 全不选」，作用于三份勾选名单。
- [x] 加「用最近优化参数做多品种验收」：读 `data/optimize_last.json`，取 `best_params`，对勾选品种逐个 `run_backtest`，结果追加到结果框。
- [x] 加「组合回测」：按旧版 `src/ui/picker_tab.py:866` 起的调用方式移植，勾选品种合成组合权益曲线。
- [x] 加「导出本次交叉测试」：与旧版一致，`export_cross` 追加到统一 Excel 工作表，导出后清空界面结果。
- [x] 结果表 `doubleClicked` → 打开 K 线弹窗（复用现有 K 线组件；无则用 `src/qt_ui/widgets` 中已有弹窗）。
- [x] 所有新按钮复用页内已有的 `_cfg()` / `context.clone_cfg()`，不新增全局状态。

验证：`python -m ruff check src/qt_ui/pages/research_cross_page.py`。

## T3 配置页补齐配置存档

文件：`src/qt_ui/pages/config_page.py`

- [x] 按钮行加 `QComboBox`（存档列表）+「一键应用选中的配置」+「删除选中的存档」。
- [x] 读写走 `src/ui/config_presets.py`（`add_preset` / 列表 / `apply_preset` 等既有函数），不新写存储格式。
- [x] 应用流程：`apply_preset` → `context.reload()` → 刷新本页控件 + 刷新 `window._pages["strategy_legs"]`。
- [x] 存档列表刷新时机：页面 `on_show()` 与每次保存后。
- 验证：优化页「保存为配置存档」→ 配置页下拉能看到 → 应用后策略腿页参数变化。

## T4 断头路确认

文件：`src/qt_ui/pages/optimize_page.py:1317`

- [x] 仅确认提示文案指向的「配置存档」已存在，必要时把文案改成「交易配置 → 配置存档」。不改逻辑。

## T5 测试

文件：`tests/test_qt_smoke.py`

- [x] 断言交叉测试页存在 5 个新按钮（按 `objectName` 或文案）。
- [x] 断言配置页存在存档下拉、应用、删除按钮。
- [x] 断言 `apply_preset` 后 `context.cfg` 对应字段变化（用临时 cfg，不写真配置）。
- 验证：`pytest tests/test_qt_smoke.py -q`。

## T6 版本与文档

- [x] `VERSION` → `60.13.2`（小更新位）。
- [x] `CHANGELOG.md` 新增 `60.13.2` 条目，写「补齐交叉测试 5 个旧版入口、配置页配置存档、2 条 lint」。
- [x] `README.md` 补一句：上线检查的 `go_live` 阶段只提示、不拦截策略开仓。
- 验证：`python -m ruff check src tests` + `pytest tests -q --ignore=tests/test_ui_regression.py`。

## 验收记录

- `python -m ruff check src tests`：All checks passed。
- `python -m ruff check --select F401,F811,F821,E9,B src/qt_ui`：All checks passed。
- `python -m mypy src/qt_ui --ignore-missing-imports`：42 files，no issues。
- `python -m pytest tests/test_qt_smoke.py -q`：40 passed（含新增 2 项）。
- 全量 `pytest tests -q --ignore=tests/test_ui_regression.py`：2 项失败，均与本次改动无关的既有用例——
  - `test_resident_guard_requires_user_id`：预期文案与实现不一致（迁移前已存在）。
  - `test_option_lifecycle.py::test_strategy_buys_breakout_then_expiry_close`：`evaluate` 未传 `now`，依赖本机当前时间，在 15:00 后运行时被判定「非交易时段」。
