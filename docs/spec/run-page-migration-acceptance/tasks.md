# 运行页旧版迁移逐项验收 任务清单（60.3.7）

## 阶段 A：P0 安全链路

- [x] A1 交易账号页新增「上线阶段」卡
  - `src/qt_ui/pages/credentials_page.py`：`_build_ui()` 插入 Card；新增 `_refresh_go_live`、`_on_stage_changed`、`_on_stage_done`、`_on_next_stage`、`_on_huatai_toggled`。
  - 使用 `go_live.py` 的 `STAGE_ORDER/STAGE_LABELS/stage_hint/current_stage_from_cfg/apply_stage_to_cfg/why_cannot_enter/mark_stage_passed/next_stage/load_state/save_state`。
- [x] A2 运行页启动前置检查
  - `src/qt_ui/pages/run_page.py`：新增 `_preflight(cfg, auto=False)`；`start(auto=False)` 调用；删除重复真实下单确认块。
  - 复用 `strategy_order_block_reason`、`allows_strategy_orders`、`why_cannot_enter`、`align_active_book_to_ctp`、`resident_book_guard`、`overnight_unprotected_notice`。
- 验证：CTP + ①/②启动被拦；账本不一致被拦；④真实弹一次确认。

## 阶段 B：P1 运行提示

- [x] B1 `src/qt_ui/pages/run_page.py`
  - `_build_notice_card()` + `_refresh_notices(status, running)`；卡在状态网格与日志之间，默认隐藏。
  - 覆盖：未保护重启、熔断、健康停开仓、对账不可用/不一致、手工持仓、冻结品种、动态减仓、最近告警（含已恢复）。
  - `ctp_flow` 不进入提示卡。
- 验证：构造异常快照显示；空快照隐藏。

## 阶段 C：P2 工具与展示

- [x] C1 坐标标定按钮：`src/qt_ui/pages/order_simulator_page.py` 新增 `coord_btn`、`_on_pick_coords`。
- [x] C2 一键导出：`src/qt_ui/pages/accounts_page.py` 新增 `export_btn`、`_on_export_all`；`src/qt_ui/widgets/dialogs.py` 增加 `info`。
- [x] C3 登录自动启动：`src/qt_ui/app.py` 20 秒定时器 + `_check_login_time`；`RunPage.maybe_start_at_login_time`、`_login_fired`。
- [x] C4 止损周期：`run_page._refresh_engine_card` 腿行改为「信号 X · 止损 Y」。

## 阶段 D：测试与文档

- [x] D1 `tests/test_qt_smoke.py` 增加/更新：
  - 策略腿止损周期文本；
  - 运行提示显隐与关键字；
  - `_preflight` 拦截 ①②；
  - 交易账号页阶段卡与 11 项华泰；
  - 坐标标定、导出按钮存在。
- [x] D2 执行 `ruff check src tests`、`pytest tests/test_qt_smoke.py tests/test_exec_card.py tests/test_version.py -q`。
- [x] D3 `VERSION` 60.3.7、`CHANGELOG.md`、`README.md` 同步。
- [x] D4 `python tools/check_doc_versions.py`，按输出修正架构/设计 HTML 统计。

## 完成标准

- [x] 规格第 7 节验收标准全部满足。
- [x] 未迁移项（核对委托、手工单录入、不接管持仓）保持不实现。
