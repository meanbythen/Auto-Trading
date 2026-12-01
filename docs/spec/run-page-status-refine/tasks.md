# 任务清单：运行页状态卡收敛（60.3.5）

## T1 当日盈亏只留风控管理卡
- [x] `src/qt_ui/pages/run_page.py::_refresh_channel_card` 不再传 `daily_pnl`，detail 去掉 `数据源`。
- [x] 确认 `_refresh_risk_card` 仍展示 `单日最大亏损 … · 当日 …`。
- 验收：执行通道 value/detail 不含「今日」；风控卡运行态含 `当日`。

## T2 执行通道数据源健康行
- [x] `_build_status_cards` 为 channel 增加 14pt `channel_data_label`。
- [x] 新增 `_data_health(cfg, status, running)`，聚合 `market_health`。
- [x] `_refresh_channel_card` 写入文字/颜色/tooltip。
- [x] 顶部 import `source_label`。
- 验收：待命灰、检测中常规、正常绿、延迟橙、异常红。

## T3 暂停报单三态
- [x] `_refresh_controls`：未运行 Ghost+disabled；运行 Danger；暂停 Primary「恢复报单」。
- [x] `style.qss` 增加 `QPushButton#Ghost:disabled` 灰色规则。
- 验收：三态颜色/文字/可点击性符合旧版语义。

## T4 测试
- [x] 更新 `tests/test_qt_smoke.py` 暂停按钮断言（Danger/Primary/Ghost）。
- [x] 更新执行通道断言（无今日、无数据源、channel_data_label 四种状态）。
- [x] 风控卡运行态断言 `当日 -5,200`。

## T5 验证
- [x] `ruff check src tests`
- [x] `pytest tests/test_qt_smoke.py tests/test_exec_card.py tests/test_version.py -q`

## T6 文档与版本
- [x] `VERSION` → `60.3.5`
- [x] `CHANGELOG.md` 新增 60.3.5
- [x] `README.md` 版本同步
- [x] 版本门禁脚本（如有）

## T7 当日盈亏口径文案
- [x] `_refresh_risk_card` 按账本 `funding` 输出「当日动态盈亏」或「当日累计盈亏」。
- [x] 新增 `_account_funded_by_ctp()`，读取失败按累计兜底。
- [x] 冒烟测试覆盖两种文案；`ruff` 与 pytest 通过。

## T8 运行页信息归属与主次（60.3.6）
- [x] 执行通道连上后不再展示柜台账号，账号只在「当前账户」卡。
- [x] 风控卡大字改当日盈亏，资金/上限改小字。
- [x] 资金 10 万以下显示实际金额（`40,279.11 元`），10 万以上才用万/亿。
- [x] 当前账户去掉重复的通道名与「连接」档案。
- [x] 删除运行控制里与「运行状态」卡重复的「运行中/待命」标签。
- [x] 执行通道两行统一 `MetricValue` 字体，数据源文案改为「行情数据源 天勤 …」。
- [x] 运行控制行尾补弹性空白，启动/暂停按钮恢复原宽度。
- [x] `ruff`、pytest 与版本门禁通过；VERSION/CHANGELOG/README 升到 60.3.6。
