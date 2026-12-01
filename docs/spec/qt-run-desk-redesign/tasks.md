# 任务清单：Qt 运行页重做 + 交易台恢复 + 柜台同步

> 规格见 [spec.md](./spec.md)。按顺序执行，每完成一项勾选。

## T1 对话框主题与中文按钮

- [x] 1.1 `src/qt_ui/theme/qss.py`：`apply_theme` 设置深色 `QPalette`（Window/Base/Text/Highlight/ToolTip/Placeholder），再套 QSS。
- [x] 1.2 `src/qt_ui/theme/style.qss`：追加 `QMessageBox, QDialog` 背景与 `QLabel` 颜色规则。
- [x] 1.3 新增 `src/qt_ui/widgets/dialogs.py`：`confirm/warn/error`，显式中文按钮。
- [x] 1.4 `run_page.py` 全部 QMessageBox 调用替换为 `dialogs.*`。
- [x] 验证：构造 QMessageBox 看正文与按钮中文（冒烟测试覆盖导入与调用）。

## T2 运行页重做

- [x] 2.1 删除 `_build_metrics()`、`runtime_table`、`_refresh_runtime_table()`、`_refresh_positions()` 旧表格。
- [x] 2.2 新增 6 张状态卡网格：运行状态、执行通道、策略引擎、信号周期、关注品种、程序持仓。
- [x] 2.3 运行状态卡：心跳相对秒数 + 当前日期时间；未运行显示「尚未启动」。
- [x] 2.4 执行通道卡：`format_exec_card(...)`，参数取 `cfg["trade"]["executor"]` 与快照 ctp 字段。
- [x] 2.5 策略引擎卡：`legs` + `ENGINE_LABELS`；信号周期卡：去重周期并映射中文。
- [x] 2.6 关注品种卡：`scan_symbols/symbols`；程序持仓卡：`positions_snapshot()` 的 `side/volume/entry_price`，最多 4 行。
- [x] 2.7 启动/停止合并为 `toggle_btn`，随运行态切文字与 `Primary/Danger` 并 repolish。
- [x] 2.8 定时器改为 1000ms；`on_show` 启动、`hideEvent` 停止。
- [x] 验证：启动前显示「启动常驻」；修复后运行态显示「停止常驻」。

## T3 底部状态栏系统化

- [x] 3.1 `app.py::_build_status_bar` 改为：数据源、版本、线程、内存、当前时间。
- [x] 3.2 `app.py::_tick_status` 按新字段刷新，移除策略/运行状态。
- [x] 验证：状态栏不再重复运行信息，时间每秒更新。

## T4 交易台页面

- [x] 4.1 新增 `src/qt_ui/pages/desk_page.py`：资金摘要卡 + 持仓/委托/成交 Tabs + 手工下单卡。
- [x] 4.2 `_trader()` 取 `context.worker.bot.trader`；无 trader 时提示并禁用动作。
- [x] 4.3 后台线程刷新柜台数据，`post_to_main` 渲染；`_pulling` 锁防重入；3s 定时器。
- [x] 4.4 撤选中：`cancel_ref(order_ref)`。
- [x] 4.5 手工下单：买开/卖开/平仓，平仓选多/空；限价/对手价；`OrderRequest` 构造与结果提示。
- [x] 4.6 `app.py`：`NAV_GROUPS` 增加「交易台」，`PAGE_META` 增加条目，`_register_pages` 注册。
- [x] 验证：冒烟测试导航到 desk 不报错。

## T5 账户分析柜台刷新

- [x] 5.1 `accounts_page.py` 增加「从柜台刷新」按钮与 `counter_hint`。
- [x] 5.2 增加 10s 自动刷新定时器；`on_show` 启动、`hideEvent` 停止。
- [x] 5.3 `_pull_counter()`：`can_pull_from_trader` 校验 + `fetch_account_snapshot()` 后台执行，成功后 `reload()`。
- [x] 验证：常驻运行时刷新后账本数据更新；未运行时明确提示先启动常驻。

## T6 测试与静态检查

- [x] 6.1 `tests/test_qt_smoke.py`：断言 desk 导航/页面、运行页 toggle 按钮。
- [x] 6.2 运行 `python -m pytest tests/test_qt_smoke.py -q`。
- [x] 6.3 运行 `ruff check src/qt_ui tests/test_qt_smoke.py`。
- [x] 6.4 全量 `python -m pytest -q`，确认仅剩已知 2 个历史失败或全部通过。

## T7 版本与文档

- [x] 7.1 `VERSION` → `59.2.0`。
- [x] 7.2 `CHANGELOG.md` 新增 59.2.0 条目。
- [x] 7.3 `README.md` 同步导航与运行页/交易台说明。

## T8 交易台上半区重写（状态/连接/行情）

- [x] 8.1 `desk_page.py` 顶部状态卡：`hint`、账号行、资金行、限额行、报撤计数行、本地日志框。
- [x] 8.2 连接与行情卡：操作账下拉（仿真/真实/程序自测仿真柜台）+「连接登录」；合约/价格/手数/价格方式 +「订阅行情」「订阅诊断」。
- [x] 8.3 5 行盘口 `QTableWidget`（9 列），0 列可编辑，价格列可点击回填合约与价格；初始化清单来自 `trade.symbol` + `strategy.symbols` 去重。
- [x] 8.4 行情：仿真/真实用 `CtpMdClient` 订阅；自测用柜台 `query_price_band`；500ms 定时器刷新盘口/本地时间。
- [x] 8.5 `_ensure()`：自测用 `resolve_session(..., account_id=SELF_TEST_ACCOUNT_ID)` + `prepare_self_test_cfg`；仿真/真实用 `prepare_live_ctp_cfg` + `overlay_ctp_profile`；自测连接前后台 `counter_for(context).start()`。
- [x] 验证：无柜台时页面可打开；自测连接能拉起本机柜台并显示盘口。

## T9 常驻接管（不重复登录）

- [x] 9.1 `_resident_trader()` 读 `context.running` + `worker.bot.trader`（仅 `CtpTrader`）。
- [x] 9.2 `on_show()` 调 `_try_attach_resident()`：接管后禁用操作账、显示「正在看常驻 · 已登录…」、后台同步资金/持仓/委托/成交并开行情；会话未 ready 时 400ms×40 轮询。
- [x] 9.3 `_connect()`：已接管只同步；常驻在登录中提示等待；`context.running` 且在用 CTP 时禁止另开连接；常驻停止后定时器解除接管引用（不 shutdown 常驻）。
- [x] 验证：常驻已登录真实/仿真 CTP 时进入交易台直接展示，不再弹二次登录。

## T10 操作按钮与下单链路

- [x] 10.1 操作卡：撤单下拉 + 17 个按钮（连接登录、刷新持仓/委托/成交、买开/卖开/买平/卖平、平仓、反手、撤选中委托、全撤未成交、暂停/恢复报单、错误合约/价位/超过手数）。
- [x] 10.2 `_place_chain` 复刻旧版：`_fill_auto_price`（手动/对手价/最新价）、`ctp_order`、`trader.place_order(req, max_volume=_current_order_limit(trader))`。
- [x] 10.3 平仓/反手用 `flatten_order_steps` / `reverse_order_steps`；锁仓、空仓按旧版提示。
- [x] 10.4 撤选中委托用 `order_combo` 的 `order_ref`；全撤用 `cancel_all_working()`；暂停/恢复同步 `gateway.trading_paused` 与常驻 `set_orders_paused`。
- [x] 10.5 错误合约/价位/超过手数走同一报单链路，由本机拦截并写日志。
- [x] 验证：离线点按钮均给出「常驻未启动/先连接登录」提示，不抛异常。

## T11 测试、检查与版本文档

- [x] 11.1 `tests/test_qt_smoke.py` 追加：盘口 5 行、连接按钮与操作按钮存在、操作账含自测选项；保留 `hint` 断言。
- [x] 11.2 `python -m pytest tests/test_qt_smoke.py tests/test_architecture.py -q` 通过。
- [x] 11.3 `ruff check src/qt_ui` 通过。
- [x] 11.4 `VERSION` → `59.4.0`；`CHANGELOG.md` 新增 59.4.0；`README.md` 同步交易台说明。

## T12 账本明细对齐柜台（59.4.1）

- [x] 12.1 `accounts_page.py` 在 `funding == "ctp"` 时改用 `describe_ctp_funds(book)`，普通账本仍用 `describe()`。
- [x] 12.2 用柜台快照验证：账本明细首行为动态权益 40,275.11，不再出现初始本金 32,743.76。
- [x] 12.3 `pytest tests/test_qt_smoke.py tests/test_architecture.py` 与 `ruff check src/qt_ui` 通过。
- [x] 12.4 `VERSION` → `59.4.1`；`CHANGELOG.md` 与 `README.md` 同步说明。

## T13 账本明细去重柜台资金（59.4.2）

- [x] 13.1 `describe_ctp_funds()` 删除末尾「下面和交易台资金页是同一份柜台查询」及资金字段列表。
- [x] 13.2 保留顶部动态权益/可用资金摘要，并提示完整字段到「账户分析 · 资金」页查看。
- [x] 13.3 `pytest` 与 `ruff` 通过；`VERSION` → `59.4.2`，CHANGELOG/README 同步。

## T14 柜台持仓接管下拉（59.5.0）

- [x] 14.1 `COUNTER_POSITION_HEADERS` 增加「操作」列，`_position_values` 同步 11 列。
- [x] 14.2 每个持仓行最后一列放 `QComboBox`（接管 / 不接管），按程序持仓与 `manual_holdings` 预选；未处理显示「选择」。
- [x] 14.3 选择后确认 → 后台调用 `adopt_position` / `hold_broker_position`，完成后刷新柜台与程序持仓；重复选同一状态只提示。
- [x] 14.4 冒烟测试断言 11 列、操作表头与下拉两项；`pytest` 与 `ruff` 通过；`VERSION` → `59.5.0`，CHANGELOG/README 同步。

## T15 日志去重（59.5.1）

- [x] 15.1 `AppContext` 日志出口统一去重：同一内容 10 分钟内只留第一条，WARNING/ERROR/CRITICAL 不去重。
- [x] 15.2 再次出现时在行尾标注「此前相同内容已省略 N 次」；内容变化立即重新输出。
- [x] 15.3 冒烟测试增加去重断言；`pytest` 与 `ruff` 通过；`VERSION` → `59.5.1`，CHANGELOG/README 同步。

## T16 交易账号当前账号与执行通道（59.6.0）

- [x] 16.1 交易账号页读取 `data/active_account.json`，重启后选中当前账号行并滚动可见。
- [x] 16.2 新增「设为当前账号」按钮，调用 `set_active_account` 切换执行通道/柜台/账本；GUI 账号即切到同花顺 GUI。
- [x] 16.3 账号列表与详情增加「执行通道」显示（CTP / 同花顺 GUI / 模拟）。
- [x] 16.4 账户分析「设为当前账」对注册表账号改走 `set_active_account`，旧账本仍回退 `set_active_id`。
- [x] 16.5 冒烟测试断言 7 列、当前使用标签与设置按钮；`pytest` 与 `ruff` 通过；`VERSION` → `59.6.0`，CHANGELOG/README 同步。

## T17 账户分析跟随当前账号（59.6.1）

- [x] 17.1 进入账户分析时按 `active_account.json` 自动选中当前账号账本。
- [x] 17.2 手动下拉其他账保持到离开页面，自动同步/刷新不拉回；`on_show` 重新跟随。
- [x] 17.3 删除「设为当前账」按钮，切换入口统一到「交易账号」页。
- [x] 17.4 `pytest` 与 `ruff` 通过；`VERSION` → `59.6.1`，CHANGELOG/README 同步。

## T18 新增账号与编辑连接（59.7.0）

- [x] 18.1 交易账号页增加「新增账号」弹窗：显示名、环境、通道、资金号、连接（新建/复用）、BrokerID、交易/行情前置、AppID、认证码变量、单笔上限、密码、备注。
- [x] 18.2 增加「编辑连接」弹窗：改选中账号连接的显示名、期货公司、BrokerID、前置、AppID、密码/认证码变量、单笔上限；共用连接提示影响范围。
- [x] 18.3 保存写 `accounts.yaml` + 审计 + 物化内存 cfg + SQLite 投影 + 刷新；新增后选中新账号。
- [x] 18.4 真实账号保留后四位确认；密码只写本机密钥库。
- [x] 18.5 冒烟测试断言两个入口；离屏验证新增/编辑流程；`pytest` 与 `ruff` 通过；`VERSION` → `59.7.0`，CHANGELOG/README 同步。

## T19 策略腿自动保存与周期生效（59.8.0）

- [x] 19.1 腿字段、模块、右侧参数任一改动标记「有未保存修改」。
- [x] 19.2 增加「保存策略腿」按钮；`hideEvent` 与关窗口时自动保存。
- [x] 19.3 常驻运行中保存提示需停止重启；运行页发现周期与配置不一致时提示。
- [x] 19.4 离屏验证 fu2701 改 15 分钟后写盘且运行页显示 15 分；`pytest` 与 `ruff` 通过；`VERSION` → `59.8.0`，CHANGELOG/README 同步。

## T20 运行状态卡颜色（59.9.0）

- [x] 20.1 运行中绿色、待命普通色。
- [x] 20.2 执行通道已连接绿色，未连接/失败红色，其余普通色。
- [x] 20.3 程序持仓空仓普通色，多单红、空单绿。
- [x] 20.4 冒烟测试断言颜色；`pytest` 与 `ruff` 通过；`VERSION` → `59.9.0`，CHANGELOG/README 同步。

## T21 策略研究拆成六个独立页（60.0.0）

- [x] 21.1 左侧分组改名「策略研究」，下设历史回测、交叉测试、策略优化、复盘、因子挖掘、研究治理。
- [x] 21.2 移除研究页内部 QTabWidget，六个页面各自独占一页。
- [x] 21.3 交叉测试、复盘、因子挖掘、研究治理迁移旧版核心流程与后台线程。
- [x] 21.4 冒烟测试断言页面类型与逐页刷新；`pytest` 与 `ruff` 通过；`VERSION` → `60.0.0`，CHANGELOG/README 同步。

## T22 设置项不响应滚轮（60.0.1）

- [x] 22.1 应用级 WheelGuard 拦截下拉框/数字框/滑块上的滚轮。
- [x] 22.2 滚轮转给最近滚动区域；弹出列表、表格、文本区不受影响。
- [x] 22.3 冒烟测试断言选项/数值不变且页面滚动；`pytest` 与 `ruff` 通过；`VERSION` → `60.0.1`，CHANGELOG/README 同步。

## T23 交易配置恢复出厂设置（60.0.2）

- [x] 23.1 交易配置页新增「恢复出厂设置」，与「重新载入」区分。
- [x] 23.2 以 `config.example.yaml` 覆盖可编辑设置，保留账户/CTP 连接/GUI/数据目录/本金/合约表。
- [x] 23.3 恢复前备份当前配置；冒烟测试与临时目录端到端验证；`VERSION` → `60.0.2`，CHANGELOG/README 同步。

## T24 交易配置分栏宽度（60.0.3）

- [x] 24.1 右侧参数栏最小 360 px，默认 900:460 分栏，值框可见。
- [x] 24.2 参数表单字段自适应、长行换行。
- [x] 24.3 保存配置/切页时写入 `ui.config_splitter`，启动恢复；示例配置同步。
- [x] 24.4 冒烟测试与离屏截图验证；`VERSION` → `60.0.3`，CHANGELOG/README 同步。

## T25 运行页 dry_run 开关（60.0.4）

- [x] 25.1 运行控制卡新增「模拟模式 dry_run」复选框，模拟/实盘提示按颜色区分。
- [x] 25.2 切换即时写回配置，启动/单次扫描以开关为准；运行中锁定。
- [x] 25.3 冒烟测试与离屏截图验证；`VERSION` → `60.0.4`，CHANGELOG/README 同步。

## T26 运行页模拟开关回归修复（60.0.5）

- [x] 26.1 `_refresh_controls` 运行分支改用存在的 `TEXT_MUTED`，避免异常中断 `refresh()`。
- [x] 26.2 开关只切换模拟/实盘，不改变运行状态卡与执行通道卡的原有逻辑。
- [x] 26.3 冒烟测试覆盖运行分支（开关禁用、模拟/实盘提示）；`VERSION` → `60.0.5`，CHANGELOG/README 同步。

## T27 实盘提示配色（60.0.6）

- [x] 27.1 实盘提示改用次要文字色，不再使用错误红；模拟提示保持绿色。
- [x] 27.2 冒烟测试断言实盘提示无红色、模拟提示为绿色；`VERSION` → `60.0.6`，CHANGELOG/README 同步。

## T28 模拟开关提示统一高亮色（60.0.7）

- [x] 28.1 模拟/实盘两条提示统一改用主题强调色，不使用绿/红。
- [x] 28.2 冒烟测试断言两种提示均为强调色且无绿/红；`VERSION` → `60.0.7`，CHANGELOG/README 同步。

## T29 运行页暂停报单按钮回归旧版（60.0.8）

- [x] 29.1 「暂停报单」恢复为启动按钮旁的按钮，运行中可用，暂停后显示「恢复报单」。
- [x] 29.2 按钮文字读取 `worker.orders_paused()`，看门狗自动暂停也能正确显示。
- [x] 29.3 冒烟测试覆盖点击暂停/恢复与按钮文字；`VERSION` → `60.0.8`，CHANGELOG/README 同步。

## 完成定义

- T1-T29 全部勾选。
- 验收标准 1-7 全部满足；追加验收：常驻 CTP 时交易台自动接管不重复登录，盘口与操作按钮齐全。
- 无新增非预期测试失败。
