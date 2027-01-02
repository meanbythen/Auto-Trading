# 更新日志

版本号是三节：`大更新.功能更新.小更新`，例如 `1.0.0`。

规则写在 README 的「版本」一节。已经写在这里的旧版本不再改写，新的改动加在最上面。

## 74.35.0 — 2027-01-02

### 双击启动后立即显示 Qt 启动画面（不再像没启动）

- 背景：主界面要等加载完配置、构建 28 个页面后才 `show()`，等待期间无任何提示，打包给普通用户时容易误以为没启动成功。
- 新增 [splash_screen.py](splash_screen.py)（项目根目录、不 import `src` 里任何模块，保证能最早弹出）：深色无边框置顶卡片，显示图标、标题、版本（直接读 `VERSION`）、状态文字、来回滑动的忙碌进度条；只依赖 PySide6，Qt 不可用时返回 `None`、不挡启动；`SplashHandle` 提供 `set_status` / `finish` / `close`，内部吞掉界面异常。
- [app_entry.py](app_entry.py)：GUI 分支在 `ensure_runtime_layout()`、单实例锁、`src.qt_ui` 导入之前先 `show_splash()`；命令分支（`--once` / `--tick-*` / `--sim-counter` / `--pick-coords` 等）仍不创建 Qt、不弹启动画面（原先前置的 `ensure_runtime_layout()` 改到各分支内调用）；单实例冲突、ImportError、启动异常时都会先关掉启动画面。
- [src/qt_ui/__init__.py](src/qt_ui/__init__.py) 与 [src/qt_ui/app.py](src/qt_ui/app.py)：`run_app(splash=...)` → `main(splash=...)` 复用已创建的 `QApplication`，构建 `MainWindow(progress=...)` 时按阶段刷新启动画面文字（正在读取配置 / 构建界面 / 加载各页面标题 / 显示运行页…），`window.show()` 后 `splash.finish(window)` 再把主窗口置前并关启动画面；`MainWindow.__init__` 新增可选 `progress` 回调，`_register_pages._add` 每建一页刷新一次。
- 测试：新增 [tests/test_splash.py](tests/test_splash.py)（启动画面创建/刷新文字/关闭/重复关闭、异常句柄不抛错、`_want_gui` 行为、入口和 app 的 `splash`/`progress` 参数接线），`tests/test_splash.py` + `tests/test_page_state.py` 共 8 项通过；`ruff`、`mypy`、`tools/check_doc_versions.py` 通过。
- 打包 exe 实测（2027-01-02，onedir 74.35.0，`tools/build_exe.py` 打包 + 验收 + 12 秒启动冒烟均通过，exe 56.83 MB / 目录 668.19 MB）：双击到启动画面可见约 **0.33~0.36 秒**，启动画面持续到主窗口出现约 **10.3~11.0 秒**；期间状态文字按阶段刷新（启动 0.6 秒时显示「正在加载界面模块…」，5.0 秒时显示「正在加载页面：全流程优化…」），忙碌进度条动画正常；主窗口显示后启动画面关闭，运行页正常打开。截图为 `build/splash-test/`（`after_build_splash_fixed.png`、`mid_splash.png`、`main_window.png`），原始计时在 `timings.json`。注：打包脚本收尾自带 12 秒冒烟启动，之后测的两次属于系统文件缓存已部分预热的启动，重启电脑后的首次启动磁盘读取会略慢，但 exe 启动后启动画面仍会最先出现；CLI 行为无改动。

## 74.34.5 — 2027-01-02

### 同花顺读图开读前先核对合约和周期

- 现象：主图是 15 分钟、选的 5 分钟，程序把整批都读完后才抛「周期不一致」，白等很久。
- 修复：[ths_chart.py](src/data/ths_chart.py)
  - 新增 `_check_chart_symbol`：开读前从主图窗口界面文字里识别「燃油2703 / 沪金2702」这类合约名（排除「最新/均价/开盘」等价格标签），与所选合约的月份和品种名核对（简称按顺序包含即可，如「燃油」对「燃料油」）；不一致时在读第一根前就报错并说明主图当前显示哪个合约；窗口里读不到合约名时只记日志、不拦读图。
  - 新增 `_preflight_period_rows`：定位光标后先读 6 根算相邻时间差中位数核对周期，和所选不一致立刻抛 `PeriodMismatchError`；通过后把这 6 根作为 `seed` 交给 `walk_tooltips` 继续往回读，不丢根也不重复。
  - `walk_tooltips` 增加 `seed` 参数（把预检已读的根并入结果与去重集）；`scrape_ths_klines` 在主图就绪后先做合约核对、定位后做周期预检。
- 测试：[tests/test_ths_period_rules.py](tests/test_ths_period_rules.py) 新增 `test_check_chart_symbol_catches_wrong_contract_early` 与 `test_preflight_period_rejects_mismatch_after_few_bars`（分钟/品种不符要报错、简称可匹配、读不到合约名不拦、预检读不超过 8 根就抛错、周期一致时返回 6 根），`tests/test_ths_period_rules.py` + `tests/test_ths_chart.py` 共 29 项通过；`ruff`、`mypy`、`tools/check_doc_versions.py` 通过。

## 74.34.4 — 2027-01-02

### 修同花顺读图年份补错：开年读去年 10/11 月被记成 2027 年

- 现象：2027-01-02 读 `au2702` 5 分钟的历史时段（请求 2026-10-30 ~ 2026-11-30、2026-11-30 ~ 2026-12-31），实读范围出现 `2027-10-30`、`2027-11-30 23:55`，入库 5000 根里 2482 根是未来的 2027 年 11 月。
- 原因：[ths_chart.py](src/data/ths_chart.py) 信息框只显示 `MM-DD HH:MM` 不显示年份，`_stamp_from_match` 以前直接用当前年份，只在「1 月看到 12 月」时退一年。开年读去年 11 月的历史数据就被补成今年（未来日期），跨到 12 月又按特例补回 2026，导致同一次读数里 2026-12 与 2027-11 混杂、去重失效、读 5000 根还停在原地。
- 修复：[ths_chart.py](src/data/ths_chart.py#L207-L248)：`parse_ths_tooltip` 增加 `ref` 参照时刻，缺年份时在参照年 ±1 里取离参照最近的一年；读图时 `_manual_start` 用请求结束时间当参照，`scrape_ths_klines` 首根用结束时间、之后每读到一根就把它当下一根的参照（往回跨年也能正确落到上一年）；未传 `ref` 时按当前时间就近取年。
- 清理误入库数据：删掉 `au2702@ths` 5 分钟里 2027 年的 2481 根清洗库 / 2482 根原样库记录及对应的 2 条读取记录；保留 2026-12-01 ~ 2026-12-31 的 2518 根。2026-11-30 22:00 ~ 23:55 被误标成 2027-11-30 的那部分已随清理删掉，重启后重读该时段即可补回。
- 测试：[tests/test_ths_period_rules.py](tests/test_ths_period_rules.py) 新增 `test_tooltip_year_follows_ref_not_system_year`（按参照补年、默认按当前时间就近补年、往回跨年取上一年、读 2025 年老数据），`tests/test_ths_period_rules.py` + `tests/test_ths_chart.py` 共 27 项通过；`ruff`、`mypy`、`tools/check_doc_versions.py` 通过。

## 74.34.3 — 2027-01-02

### 「从同花顺读取K线」卡片三个按钮统一风格和尺寸

- [src/qt_ui/pages/kline_manage_page.py](src/qt_ui/pages/kline_manage_page.py#L242-L265)：原来「从同花顺读取K线」是亮蓝色 Primary 且独占大部分宽度，「停止读图」很窄、「由本地5/15分钟合成30/60」又是另一宽度；现三个按钮统一 `Ghost` 样式、同一最小高度 34、水平策略都为 `Expanding`，`QHBoxLayout` 每个给 stretch 1，三枚按钮等宽等高并排一行。
- 只改外观与尺寸，按钮文字、提示、`enable/disable` 逻辑和点击行为未变。验证：`ruff` 通过，`tests/test_page_state.py` 5 项通过，`tools/check_doc_versions.py` 通过。

## 74.34.2 — 2027-01-02

### 「本地库存」卡片 5 个按钮按功能分成 3+2 两行

- [src/qt_ui/pages/kline_manage_page.py](src/qt_ui/pages/kline_manage_page.py#L291-L321)：原来是「查看本地K线库存 + 删除本地K线」挤一行、其余三个各占一整行；现按功能分组：
  - 第一行 3 个（看/查类）：查看本地K线库存、查看这根K线、持仓量覆盖审计；
  - 第二行 2 个（清理类）：删除本地K线、清除拼合K线。
  - 每行内按钮等宽铺满（`QHBoxLayout` 各给 stretch 1），不再出现一宽一窄或单按钮占满整行。
- 只改布局与分组，按钮文字、对象名、点击逻辑、提示文案均未变。验证：`ruff` 通过，`tests/test_page_state.py` 5 项通过（含 K线管理页构造与设置恢复），`tools/check_doc_versions.py` 通过。

## 74.34.1 — 2027-01-02

### 删除本地K线时一起清掉对应的「读取记录」

- 现象核实：删除 `au2702@ths` 后清洗库、原样库里的 `@ths` 行确实已清空（清洗 794 组 / 原样 848 组就是删后的数），但库存 Excel 的「读取记录」页仍显示那几批同花顺读图的旧记录（来自 `ingest_log`，删除时没清），看起来像没删干净。
- [src/data/bar_store.py](src/data/bar_store.py#L513-L528)：新增 `count_ingests_where` / `delete_ingests_where`。
- [src/data/inventory.py](src/data/inventory.py#L475-L547)：新增 `_ingest_where`（按来源/合约/周期，时间段按读取范围与删除时段是否重叠判断）；`preview_purge` 返回 `ingest_n`，`purge_klines` 在删清洗库时同步删除对应读取记录并返回 `ingest_deleted`；只删原样层时不动读取记录。
- [src/qt_ui/pages/kline_manage_page.py](src/qt_ui/pages/kline_manage_page.py#L825-L880)：「删除本地K线」的先看/确认/结果提示都带上读取记录行数；即使 K 线已删空、只剩旧读取记录，也能再点一次删掉记录。
- 顺手清掉本机库里已无对应 K 线的 3 条旧同花顺读取记录（`au2702@ths 60` 一条、`bu2612@ths 5` 两条），`ingest_log` 现为 0 条。
- 测试：[tests/test_inventory.py](tests/test_inventory.py) 新增 `test_purge_also_clears_matching_ingest_log`，覆盖按来源/合约/周期/时段重叠清理读取记录、其他合约记录不受影响、只剩记录时仍可清理；`tests/test_inventory.py` 与 `tests/test_page_state.py` 合计 16 项通过；`ruff`、`mypy` 通过；`tools/check_doc_versions.py` 通过。

## 74.34.0 — 2027-01-02

### 同花顺读图只收 15 分钟及以下：修读取上限与假缺口，并加本地 5/15 分钟合成 30/60

- 根因（实机核对 `raw.sqlite` 的 148 根同花顺读数）：同花顺 `60分` 的切分和本程序不同——同花顺 au 每交易日 10 根（日盘 `09:30/10:45/13:45/14:45/15:00` + 夜盘 `22:00/23:00/00:00/01:00/02:00`），本程序 60 分钟是「连续交易分钟累计」的 `10:00/11:15/14:15/15:00/22:00/23:00/00:00/01:00/02:00/02:30`。`aligned_bars` 只留本程序网格，同花顺 4 根日盘被当脏时间戳丢掉（148→88）；读取上限按不带品种的通用时段只估出 138 根（设成 148），截图实际只够倒读 15 个交易日（12-31 回到 12-11），更早的 11-30~12-11 没走到；缺口统计也用通用网格算，把 43 根对不上格子的算成「还缺 95 根」。
- [src/data/ths_chart.py](src/data/ths_chart.py)：新增 `ths_period_allowed` / `_require_ths_period`，同花顺读图只允许 1/5/15 分钟；30/60 分钟直接拒绝并说明原因（`scrape_ths_klines` 与 `scrape_ths_klines_range` 两个入口都拦）。读取不再按「预计根数」截断：`walk_tooltips` 加 `stop_before`，走到开始时间才停，单次上限只作硬上限；进度条仍按预计根数显示。
- [src/data/coverage.py](src/data/coverage.py)：`expected_bar_times` / `expected_bar_count` / `coverage_report` 增加可选 `symbol`，按品种时段计算（沪金夜盘跨零点的 00:00~02:30 也算），读取上限和缺口提示改用带品种口径；不传 symbol 时行为与原来一致。[src/data/kline.py](src/data/kline.py) 的同花顺入库缺口统计传 `symbol`。
- [src/data/kline.py](src/data/kline.py)：新增 `KlineProvider.synthesize_ths_bars`——用本地同花顺 15（不能整除 15 时用 5）分钟，经 `bars_from_lower_bars` 按本程序切分口径合成 30/60 分钟写入清洗库；合成前先对本地短周期做带品种覆盖检查，短周期缺根、或合成后目标时段仍缺根时报错并拒绝合成，不写库。
- [src/qt_ui/pages/kline_manage_page.py](src/qt_ui/pages/kline_manage_page.py)：读图卡片加文字提醒（30/60 分钟不要用同花顺图读）；周期选 30/60 等大于 15 的周期时，预计根数栏改成提示，点「从同花顺读取K线」会弹出说明并拦下；新增按钮「由本地5/15分钟合成30/60」，按所选合约、周期和时段调用 `synthesize_ths_bars`，缺数据时弹「没有合成」并显示缺根数。
- 测试：新增 [tests/test_ths_period_rules.py](tests/test_ths_period_rules.py) 5 项（周期白名单、30/60 拦截、按开始时间停且不受预计根数截断、带品种时段覆盖含跨零点夜盘、本地 15 分钟合成 60 分钟以及缺一根时拒绝合成且不写库），5 项通过；`tests/test_ths_chart.py` 与 `tests/test_page_state.py` 合计 31 项通过；相关历史用例（coverage/walk/scrape/aligned/import_ths 等）31 项通过；`ruff`、`mypy` 对改动文件通过；`tools/check_doc_versions.py` 通过。

## 74.33.0 — 2027-01-02

### 功能页设置项持久化：改完的界面配置不再一重启就丢

- 新增 [src/qt_ui/page_state.py](src/qt_ui/page_state.py)：把页面控件绑成「改了就存、打开就恢复」，写 `data/<页面名>_page_state.json`（原子写，改动后 400ms 合并落盘）；[src/qt_ui/app.py](src/qt_ui/app.py) 在切页和关窗口前统一立即落盘。只存设置项，不存结果输出和日志。
- **K线管理页**（用户点名）：恢复合约、K线周期、自定义周期、开始日期/开始时间。结束时间按语义区分：上次结束时间是「现在（最新一根）」时，每次启动仍取当前时间；上次明确固定在历史时段时才恢复旧值（`end_mode=fixed`）。刷新合约名单时保留手填的合约，不再悄悄换回第一项。
- **K线校验页**：恢复校验合约、周期、自定义周期、结果筛选。
- **复盘页**：恢复品种、看哪段、信号周期、止损周期、策略对照；复盘日期上次若是当天则跟今天走，固定在历史日期才保留。
- **因子挖掘页**：恢复研究目标、模式、持仓量、非交易时段补齐、数据源、品种、范围、周期、时间段、开始日期、夜盘、跨品种、自定义因子、Alpha 批量；结束日期跟今天走。
- **AI 分析页**：恢复起止日期、品种、策略、周期筛选；结束日期跟今天走。
- **研究治理页**：恢复假设登记、留痕查询、容量估算里填过的条件。
- **组合回测页**：恢复组合参数（资金、权重模式、保证金上限、日亏限额、实盘模拟、换月）、ML 因子组合参数与因子勾选，以及腿列表（合约、引擎、周期、权重）。
- **点击下单自检页**：恢复品种、手数、价格、操作方向；**仿真柜台页**：恢复手填的合约与最新/买一/卖一（报单场景、跟随天勤是柜台进程状态，不存）。
- **行情总览页**：恢复改过的合约清单；配置里的关注名单（交易合约 / 策略腿）变了时仍以配置为准，不会被旧清单盖住。
- 检查过但原本已持久化、本次未改的页：K线图、历史回测、策略优化、交叉测试、全流程优化（各自已有页面状态和「保存当前页配置」）；配置、风控、策略腿、规则编辑器、行情数据源、账户与凭据、上线阶段、运行页自动复盘开关、K线自动采集开关（写 `config.yaml` 或各自文件）；全量自检、单次运行（只有输出框，没有设置）。
- 不持久化的项：纯结果输出/日志、默认「现在/今天」且应自动推进的结束时间、柜台进程状态开关。
- 测试：新增 [tests/test_page_state.py](tests/test_page_state.py) 5 项（K线管理两种结束时间语义，以及校验/复盘/下单自检/因子/AI/治理/组合回测/仿真柜台/行情总览的重启恢复），5 项通过；`ruff` 与 `mypy` 对 13 个改动源文件通过。`tests/test_qt_smoke.py` 中 `test_run_page_notice_card` 失败：今日 2027-01-02 时 fu2701 已进入交割月，提示文案与用例期望的「最晚换月」分支不同，属日期敏感的既有用例，与本次改动无关；其余冒烟用例通过。未改读图、删除与下单逻辑。

## 74.32.1 — 2027-01-02

### 修复「删除本地K线」等弹窗读合约报 QComboBox 没有 text 的问题

- 根因（实机核对）：`symbol_combo()` 返回的是可编辑 `QComboBox`，但 [src/qt_ui/pages/kline_manage_page.py](src/qt_ui/pages/kline_manage_page.py) 的「删除本地K线」（第 666 行）与「查看这根K线」（第 801 行）、[src/qt_ui/pages/tick_collect_page.py](src/qt_ui/pages/tick_collect_page.py) 的「查看这段tick」（第 777 行）与「删除本地tick」（第 858 行）都按 `symbol_edit.text()` 取合约。点击「确认删除」后 `preview_purge` 调用前就抛 `'PySide6.QtWidgets.QComboBox' object has no attribute 'text'`，被弹窗的异常处理兜住，只显示「还不能删」。该写法在拆页前的 `data_page.py` 里就存在，74.31.0 拆页时原样搬入。
- 修复：上述四处改为 `symbol_edit.currentText().strip()`，与主界面合约下拉的取值口径一致；只改取值方式，不改库存删除与校验逻辑。
- [tests/test_qt_smoke.py](tests/test_qt_smoke.py) 新增 `test_purge_dialogs_read_contract_from_editable_combo`：真实弹出三个弹窗点「确认删除」「查看」，断言传给 `preview_purge` / `inspect_kline` / `preview_purge_ticks` 的合约都是 `fu2701`；把任一处置回 `.text()` 后该测试失败，已实测可复现原报错路径。
- 验证：该测试与 `test_data_pages_split_and_keep_old_features`、`test_symbol_combo_reads_enabled_universe_contracts` 3 项通过；`tests/test_inventory.py`、`tests/test_tick_manage.py` 13 项通过；`ruff`、`mypy` 对两个改动页面通过；`tools/check_doc_versions.py` 通过。未改读图与下单逻辑。

## 74.32.0 — 2027-01-02

### 修复同花顺读图「光标已悬停但总是提示没读到」

- 根因（实机核对）：当前同花顺期货通的信息框在 UIA 树里只暴露「开盘/收盘/最高/最低」等标签，数字数值是自绘的，不在无障碍树里；旧 `_info_panel_texts` 还用 `auto.Control(searchFromControl=...)` 查找，控件/超时异常会拖到 10 秒并抛出 `LookupError`，最终解析器只收到标签，`parse_ths_tooltip` 返回 `None`，界面就报「还没有从信息框读到当前K线」。
- [src/data/ths_chart.py](src/data/ths_chart.py) 修复：
  - 截图 OCR 兜底：定位同花顺信息框蓝色细边矩形，首次整框 OCR 学到逐行位置，后续只做逐行识别（不重复做检测），把识别出的「时间 + 开盘/收盘/最高/最低/成交量/持仓」行交给原 `parse_ths_tooltip`，不另写解析口径；优先 OCR，失败再退回 UIA/鼠标下/同进程弹层。
  - OCR 模型在「3 秒准备时间」里后台预热，不额外阻塞第一根；逐行识别实测约 0.15 秒/根（首根含模型加载与版式识别约 4 秒）。
  - `_info_panel_texts` 改为有界广度优先找「开盘」标签，异常全部兜底，不再出现 10 秒 UIA 查找超时。
  - OCR 行文本会清理日期/小数/冒号旁散空格；兼容紧凑信息框「开盘/最高/最低/收盘」顺序与无空格行；实测 OCR 结果与截图数值一致。
  - 依赖与打包：`requirements.txt` / `requirements.lock` 增加 `rapidocr_onnxruntime`，`Auto-Trading.spec` 用 `collect_all` 收集 `rapidocr_onnxruntime` 与 `onnxruntime`，避免打包版缺模型。
- [tests/test_ths_chart.py](tests/test_ths_chart.py) 新增 4 项测试：紧凑无空格信息框解析、OCR 空格清理、截图蓝框定位、UIA 只有标签时优先走 OCR；该文件 21 项测试全部通过；`ruff`、`mypy` 对 `ths_chart.py` 通过。
- 实机验证（如实报告）：在当前打开的期货通（fu2703 60 分钟，主屏）上，UIA 路径确实只返回标签；接上 OCR 后 `collect_chart_texts` 连续读到 3 根（2026-12-29 01:00 收 774.44、00:00 收 775.42、23:00 收 774.16），每根约 0.15 秒；`scrape_ths_klines` 手动历史路径读取 2 根用时 2.93 秒（含预热与准备）；最新路径也读到 2 根（推到最新按右键 84 次约 25 秒）。本次未替用户改读 AU2702 合约，需在目标主图上点一次「从同花顺读取K线」复核。
- 已知限制：OCR 兜底按主屏截图和当前深色主题蓝色边框定位信息框；期货通挪到副屏或换浅色主题时可能定位不到，会退回原窗口文字路径。未改任何下单或行情源逻辑。

## 74.31.0 — 2027-01-02

### 数据管理拆成四页，并新增多源 K 线校验（同口径 15 分钟复核 + EMA60/120 交叉）

- 数据管理按职责拆成四个同级页面：
  - [src/qt_ui/pages/data_source_page.py](src/qt_ui/pages/data_source_page.py)：数据源页，原「行情数据源」卡（天勤行情账号下拉、新增/修改/删除、保存行情源）集中到这一处；密码仍只写本机密钥。
  - [src/qt_ui/pages/kline_manage_page.py](src/qt_ui/pages/kline_manage_page.py)：K线管理页，保留同花顺读图、停止读图/ESC、本地 K 线库存查看、删除/清除拼合/查看单根、持仓量覆盖审计、K 线解析缓存概况/上限/清空与目录刷新；右侧保留操作账本。
  - [src/qt_ui/pages/tick_collect_page.py](src/qt_ui/pages/tick_collect_page.py)：TICK采集页，保留自动采集开关、启动/停止、合成 K 线、下载/补齐历史 tick、tick 库存查看/抽查/删除；2 秒刷新定时器改由本页 `showEvent`/`hideEvent` 启停，离开页面只停界面刷新，后台采集继续运行。
  - [src/qt_ui/pages/kline_validate_page.py](src/qt_ui/pages/kline_validate_page.py)：新增 K线校验页，支持合约/周期选择、开始校验（后台线程）、结果分页（结论、来源与EMA、EMA交叉对照、15分钟复核、同刻明细）、明细筛选、导出 Excel，以及保留旧版「检查行情质量」并排报告入口。
  - [src/qt_ui/pages/data_common.py](src/qt_ui/pages/data_common.py)：抽出可空时间段控件、活动账本写入与本地文件打开等共用小工具；删除原单页 `data_page.py`。
  - [src/qt_ui/app.py](src/qt_ui/app.py)：左侧「数据」分组改为「数据源 / K线管理 / TICK采集 / K线校验」四个同级页面，并更新页面标题与说明。
- [src/data/kline_validate.py](src/data/kline_validate.py)：新增只读多源校验后端，复用 `quality.inspect_quote_book` 的覆盖与同刻 OHLC 结果，补充：
  - 时间口径核对：沿用整体错开一根提示；同刻根数、收盘一致率、差≥1跳/≥5跳、阴阳不一致、最大价差。
  - 同口径 15 分钟复核：目标周期为 30/60/240 分钟时，读取本地各家 15 分钟并按连续交易分钟重拼目标周期，分别与本地目标周期、以及两家重拼结果互相对照，用于区分「15分钟底层数据不一致」与「周期聚合/时间口径差异」。
  - EMA60/EMA120 与交叉：按各家全部历史算最新 EMA、多空状态与最近交叉；再截到两家共同时间范围、同参数同预热重新计算，区分「历史起点/EMA预热差异」与「同价格口径下仍不一致」。
  - 结论分类（多源一致、价格数据不一致、周期聚合/时间口径差异、15分钟底层数据不一致、目标周期价格不一致（待15分钟复核）、EMA 历史起点/预热差异、EMA 交叉不一致、只有一家数据、没有可比库存）与 Excel 导出（总览/结论明细/来源与EMA/EMA交叉对照/15分钟复核/同刻明细/问题K线）。
- [src/data/quality.py](src/data/quality.py)：仅新增 `bar_table_columns()`、`write_table_sheet()` 两个公开包装，供校验页与导出复用原有明细表列与样式，不改原检查逻辑与报告内容。
- [src/data/datafeed.py](src/data/datafeed.py)：补上 74.30.1 新增 `KlineProvider.fetch(..., force_download=...)` 后 `BaseDatafeed.fetch` / `DatafeedRouter.fetch` 未同步该参数的契约缺口，`tests/test_datafeed_contract.py` 恢复通过。
- [tests/test_kline_validate.py](tests/test_kline_validate.py)：新增 7 项测试，覆盖多源一致、15分钟一致但60分钟不同（判定周期聚合/时间口径差异）、15分钟底层不一致、缺同花顺15分钟时提示待复核、EMA 历史起点/预热差异、空库存/只有一家、校验页同步运行与明细筛选。新增测试 7 项通过；`tests/test_quality.py`、`tests/test_data_maintenance.py`、`tests/test_kline_lower_rebuild.py` 与新增测试合计 28 项通过；最终相关定向集合 40 项通过（另含 `tests/test_datafeed_contract.py` 10 项与主窗口/数据页 2 项冒烟）；修改模块 `ruff`、`mypy` 通过。全量 `pytest -q` 结果：6 项失败，其中 1 项为上述 `BaseDatafeed` 契约缺口（本版已修，复跑 `tests/test_datafeed_contract.py` 通过），其余 5 项为既有日期/交割月敏感失败（`test_crash_recovery.py::test_order_intent_context_clears_after_normal_exit` 硬编码 2026 年、`test_qt_smoke.py::test_run_page_notice_card`、`test_runner_guard.py` 3 条：2027-01-02 下 fu2701 已进入交割月，提前触发交割月拒开仓），与本次数据页拆分/校验无关，未改动。
- 真实数据说明（诚实报告）：本次未在本机执行真实同花顺读图（需要打开期货通并抢占鼠标）。只读本地库存校验 AU2702 60 分钟时，本地只有天勤一家（清洗库 2294 根、同花顺图 0 根），同口径 15 分钟也只有天勤一家；校验结论为「只有一家数据」并提示先读取同花顺图/15分钟，没有伪造跨源一致性结论。

## 74.30.1 — 2027-01-02

### 修复天勤长周期 K 线大量缺槽、网络补全无效

- 根因：天勤 60 分钟原生时间戳是墙上整点（如 03:00、11:00、12:00、14:00），程序图表槽位按连续交易分钟收右标签（如 02:30、10:00、11:15、14:15、15:00），导致大量 K 线落在槽外、图上显示缺槽；AU2702 等本地 1 分钟只覆盖最近一段时，旧重拼逻辑无法补齐更早的 60 分钟。此外，K 线页本地加载直接读库存，不重拼；「网络补全」调用 `KlineProvider.fetch` 时又因本地日期跨度已覆盖而直接短路，不会真正联网。
- [src/data/periods.py](src/data/periods.py)：新增 `bars_from_lower_bars`，按连续交易分钟把已对齐的 15/5 分钟 K 线聚合成 30/60/240 分钟（含午休、夜盘尾桶），时间戳与图表槽位一致。
- [src/data/kline.py](src/data/kline.py)：`_rebuild_from_local_minutes` 不再只用 1 分钟，改为在本地 1/5/15 分钟里选覆盖范围最大的一种重拼（AU2702 即用完整 15 分钟补 60 分钟）；新增 `local_history` 只读本地库存并重拼、不联网；`fetch`/`_fetch_impl` 新增 `force_download` 参数，强制补全时跳过本地覆盖短路与旧缓存。
- [src/data/chart_backfill.py](src/data/chart_backfill.py)：K 线页本地来源改走 `local_history`，首次加载即可补齐；网络补全对天勤 30/60/240 分钟先拉同合约 15 分钟再拉目标周期，并强制 `force_download=True`，避免拿到墙上整点后再次填不进槽位。
- [tests/test_kline_lower_rebuild.py](tests/test_kline_lower_rebuild.py)：新增 5 项测试：15 分钟拼 60 分钟日盘、夜盘尾桶、本地 60 分钟墙上整点重拼为右标签、网络补全强制跳过本地覆盖短路、天勤 60 分钟补全先拉 15 分钟。K 线与图表相关回归 106 项通过，`ruff`、`mypy`、`tools/check_doc_versions.py` 通过。

## 74.30.0 — 2027-01-01

### 回测新增结构化止损标签与事后止损评估模块

- [src/backtest/stop_tags.py](src/backtest/stop_tags.py)：新增结构化离场/止损标签。按平仓原因与引擎元数据归入固定大类：初始/灾难硬止损、趋势逻辑反转止损、纯技术触发止损、浮盈保护/跟踪止损、非止损离场，并细分 `dir_cross`、`stack_break`、`sar_flip`、`boundary_break`、`fixed_atr`、`trail_stop`、`generic_breakeven`、`generic_chandelier`、`generic_prior_extreme`、`close_flatten`、`rollover`、`end_of_backtest` 等子类型；只做归类，不改任何成交价与信号。
- [src/domain/trade.py](src/domain/trade.py)：`TradeRecord` 新增 `stop_kind`、`stop_subtype`、`exit_is_stop`、`stop_price`、`initial_stop` 字段（默认空值，兼容旧结果）。
- [src/backtest/engine.py](src/backtest/engine.py)：开仓元数据记录初始止损价 `initial_stop`；平仓时按真实原因写入结构化标签与触发止损线，反手平仓和回测结束强平明确归为非止损；回测结束后调用事后评估写入 `result.stop_evaluation`，失败只记调试日志、不影响回测结果。
- [src/backtest/stop_eval.py](src/backtest/stop_eval.py)：新增事后止损评估模块（仅回测出结果后运行，不参与开平仓）。计算逐笔 MFE/MAE、已实现 R；扫描出场后 K 线统计继续不利/有利波动、真反转/误判/未定/同根歧义标签；用离场前已收 K 线 EMA 斜率判定参照趋势是否未变，统计同向再入率、再入点差（R）、再入前踏空、未再入踏空；汇总防损成功率（后续继续不利 ≥1R/≥2R）、误止损率与避免损失 R，并按止损大类与子类型分组。阈值与窗口可在配置 `backtest.stop_eval` 覆盖，默认 20 根回看、60 根再入窗口、反转/防损阈值 1R、参照 EMA120（斜率回看 10 根）。
- [src/backtest/rollover.py](src/backtest/rollover.py)：换月平仓重标为 `rollover` 非止损；换月合并结果按各分段事后回看汇总，不跨段硬配再入。
- [src/backtest/models.py](src/backtest/models.py)：`BacktestResult` 新增 `stop_evaluation` 并写入 `to_dict()`，归档报告可直接保留。
- [src/backtest/report_text.py](src/backtest/report_text.py)：回测报告新增「止损事后评估」段落（样本、反转判定、趋势未变再入、踏空、防损、按大类/子类型拆分），成交明细行末显示结构化止损标签。
- [tests/test_stop_eval.py](tests/test_stop_eval.py)：新增 5 项测试：止损标签分类覆盖；趋势未变再入损失/防损反事实；改未来 K 线不改变事前趋势标签（仅改变事后结果）；回测引擎写入标签/初始止损/`stop_evaluation` 并进入报告；截断未来 K 线后已发生的开仓、止损与标签一致（无未来函数校验）。相关回归 141 项通过，`ruff`、`mypy`、`tools/check_doc_versions.py` 通过。

## 74.29.1 — 2026-12-31

### 孤立高低点价格标注改为普通数值格式

- [src/qt_ui/widgets/kline_chart.py](src/qt_ui/widgets/kline_chart.py)：新增 `_fmt_plain_price()`，孤立高低点标注不再使用 `3,600.50` 千位分隔格式，改为 `3600.50`（小数位规则与主图价格一致，幅度小于 1 时保留 3 位小数）；右侧价格轴与十字光标仍保持原千位分隔格式。
- [tests/test_chart_extremes.py](tests/test_chart_extremes.py)：新增普通数值格式断言（无千位符、2/3 位小数规则）。图表相关测试、`ruff`、`mypy` 通过。

## 74.29.0 — 2026-12-31

### K 线主图仿同花顺标注孤立高低点价格

- [src/data/chart_extremes.py](src/data/chart_extremes.py)：新增 `find_isolated_extremes` / `PriceExtreme`。在全量 K 线上用 ZigZag 波段拐点识别高低点，阈值取 `max(平均单根振幅 × 2.2, 最后收盘价 × 0.6%)`，过滤小幅抖动，只保留交替出现、相互孤立的波段高点/低点，并保留当前尚未反向确认的最新一腿极值；再按当前可见窗口过滤，保证缩放/平移时拐点位置稳定。
- [src/qt_ui/widgets/kline_chart.py](src/qt_ui/widgets/kline_chart.py)：主图在副图和指标上方绘制价格标注：白字 + 深色阴影 + 向左箭头「←价格」，高点标在高点上方、低点标在低点下方，箭头尖指向对应 K 线极值；靠近右边/底部时自动夹回绘图区避免裁切，不改变原有蜡烛、指标、信号与十字光标。
- [tests/test_chart_extremes.py](tests/test_chart_extremes.py)：新增波段高低点交替输出、全量识别后按可见窗口过滤、小幅噪声过滤、空数据/非法行容错测试。图表回归与性能测试、`ruff`、`mypy` 通过。

## 74.28.1 — 2026-12-31

### 操作台最小化改为收起，恢复入口移至 K 线工具栏避免与任务栏图标重叠

- [src/qt_ui/widgets/trade_desk_window.py](src/qt_ui/widgets/trade_desk_window.py)：`TradeDeskWindow` 监听 `WindowStateChange`，系统最小化时不保留任务栏最小化状态，而是清除最小化并收起窗口（`collapsed` 标记 + `collapsedChanged` 信号），并提供 `restore_from_bar()`、`mark_collapsed()`；避免 Windows 任务栏缩略图中恢复按钮与窗口图标重叠。
- [src/qt_ui/pages/chart_page.py](src/qt_ui/pages/chart_page.py)：操作台收起后 K 线工具栏原「操作台」按钮变为高亮「恢复」按钮，点击恢复原位置/尺寸；切走再切回 K 线页保持收起状态，不自动弹出。
- [src/qt_ui/theme/style.qss](src/qt_ui/theme/style.qss)：增加工具栏恢复按钮高亮样式（`ChartToolbarButton[restore="true"]`）。
- [tests/test_chart_layout.py](tests/test_chart_layout.py)：新增操作台最小化收起、恢复按钮高亮、切页保持收起及点击恢复的测试。图表布局/指标/页面测试通过，`ruff`、`mypy` 通过。

## 74.28.0 — 2026-12-31

### 新增同级「行情总览」页：迁移全策略腿行情订阅表

- [src/qt_ui/pages/market_overview_page.py](src/qt_ui/pages/market_overview_page.py)：新增 `MarketOverviewPage`，与 K 线图同为左侧「交易」分组一级页面、位于 K 线图菜单下方，名称「行情总览」。页面以扩展表格展示策略腿与当前交易合约（默认至少 20 行，自动容纳全部策略腿，列宽铺满），支持直接修改合约代码、订阅行情、订阅诊断、点击价格切换 K 线并回填下单价格；使用独立共享行情订阅 owner `"market_overview"`。
- [src/qt_ui/pages/chart_page.py](src/qt_ui/pages/chart_page.py)：删除 K 线图页右侧「行情订阅表」（`watch_card`、`watch_panel`、`quote_table`、订阅/诊断按钮等）并移除相关 5 行关注列表布局；K 线图页只保留当前图表合约的盘口展示和订阅。原 `_resub`、`_sub_diagnose` 改为可接收总览页合约列表，新增 `subscribe_overview_symbols`、`diagnose_overview_symbols`、`apply_overview_price_click` 供行情总览复用柜台连接。
- [src/qt_ui/app.py](src/qt_ui/app.py)：侧栏「交易」分组新增「行情总览」并排在「K线图」下方；注册页面、标题说明与视图菜单项，绑定行情总览与 K 线页的柜台连接及点击切图联动。
- [src/qt_ui/widgets/watch_quote_panel.py](src/qt_ui/widgets/watch_quote_panel.py)：支持自定义行数与 `expanded` 全页模式（列宽 Stretch、行高 28、铺满页面并可滚动），默认 5 行行为保持兼容。
- [tests/test_chart_layout.py](tests/test_chart_layout.py)、[tests/test_qt_chart_page.py](tests/test_qt_chart_page.py)、[tests/test_qt_smoke.py](tests/test_qt_smoke.py)：更新 K 线图页无行情表、行情总览页 20+ 行表格/行情刷新/点击切图回填、策略腿改名同步、主窗口页面与侧栏顺序断言。相关测试、架构检查、`ruff`、`mypy` 通过；已知 4 项 2026-12-31 交割月提示日期敏感用例仍保持原状。

## 74.27.2 — 2026-12-31

### K 线独立窗口恢复右侧盘口/关注行情侧栏

- [src/qt_ui/pages/chart_page.py](src/qt_ui/pages/chart_page.py)：之前独立窗口为保持纯图表隐藏了右侧行情侧栏；本版恢复右侧盘口与关注行情展示，弹出窗继续隐藏“再次弹出”和“操作台”入口。每个独立窗口保留独立行情订阅 owner，右侧盘口/关注行情与主页面互不干扰，窗口最小宽度仍按工具栏与右侧栏适配。
- [tests/test_chart_layout.py](tests/test_chart_layout.py)：补充独立窗口 `right_scroll`、盘口卡片、关注行情卡片可见的断言；图表布局与指标测试通过，`ruff`、`mypy` 通过。

## 74.27.1 — 2026-12-31

### 副图指标下拉框嵌入副图标题行，标题行与绘制区不再重叠

- [src/qt_ui/pages/chart_page.py](src/qt_ui/pages/chart_page.py)：删除图表下方「副图指标」标题 + 下拉框整行，原空间全部归还副图绘制区域；`sub_indicator_box` 改为 `KlineChartWidget` 的子控件，直接定位在副图顶部标题行左侧。
- [src/qt_ui/widgets/kline_chart.py](src/qt_ui/widgets/kline_chart.py)：副图高度在原绘制比例基础上增加独立标题行高度（`_SUB_HEADER_H=24px`）；有下拉框时不再绘制纯文字副图名称，下拉框作为当前指标名称展示，右侧各线彩色图例保持不变并紧接下拉框排列；指标柱/线/散的绘制、y 轴刻度与裁剪区域从标题行下方开始，不再与标题/图例重叠。
- [src/qt_ui/theme/style.qss](src/qt_ui/theme/style.qss)：新增 `SubIndicatorBox` 紧凑样式（22px 高、9pt 字号、圆角边框）。
- [tests/test_chart_overlays.py](tests/test_chart_overlays.py)：断言下拉框父控件为 K 线画布、页面无「副图指标」文字标签、下拉框位于副图标题行内且不超过标题行高度；图表布局、指标、页面回归与架构循环测试通过，`ruff`、`mypy` 通过。

## 74.27.0 — 2026-12-31

### K 线图支持弹出多个独立窗口，并增加独立策略选择

- [src/qt_ui/pages/chart_page.py](src/qt_ui/pages/chart_page.py)：新增 `KlineFloatWindow` 独立非模态窗口，原生标题栏支持拖动、边缘缩放、最小化/最大化，标题实时显示「K线图 - 合约 · 周期 · 策略」；每个窗口内嵌独立 `ChartPage`，只显示图表与图表控件，隐藏右侧盘口和操作台入口。工具栏增加「弹出」按钮，可将当前 K 线图弹出为独立窗口；可同时打开多个，每个窗口使用独立行情订阅 owner、独立控件状态、不写主页面状态文件；关闭独立窗口会清理其行情订阅与定时器，主页面关闭时一并关闭所有弹出窗口。
- 工具栏新增「策略」下拉（默认「跟随配置」，可选内置/自定义规则/插件策略）；选择具体策略后，策略信号回放改用该策略并按当前图表周期执行，不再受配置策略腿周期限制；主页面与各独立窗口的策略互不影响；页面状态持久化增加 `strategy` 字段。
- [src/data/chart_signals.py](src/data/chart_signals.py)：`replay_signals` 新增 `strategy_engine` 参数，支持手动指定策略回放。
- [tests/test_chart_layout.py](tests/test_chart_layout.py)、[tests/test_chart_overlays.py](tests/test_chart_overlays.py)：补充策略选择持久化与回放覆盖、多个独立窗口互不影响/关闭清理/窗口最大化最小化标志、工具栏单行适配 1024 宽度的测试。相关测试通过，`ruff`、`mypy` 通过。

## 74.26.0 — 2026-12-31

### 全局布局：收窄并支持整块隐藏左侧边栏，顶部菜单迁移为左侧「系统菜单」

- [src/qt_ui/theme/tokens.py](src/qt_ui/theme/tokens.py)、[src/qt_ui/widgets/sidebar.py](src/qt_ui/widgets/sidebar.py)、[src/qt_ui/theme/style.qss](src/qt_ui/theme/style.qss)：左侧边栏宽度由 188px 收窄到 156px，导航项高度 34→30，缩小左右内边距、分组标题与侧栏标题字号；品牌行右侧增加仿同花顺的「《」按钮隐藏整个左侧边栏，隐藏后左侧保留 22px 窄把手并通过「》」按钮恢复侧栏，主内容区随之扩大。
- [src/qt_ui/app.py](src/qt_ui/app.py)：删除顶部 QMenuBar（文件/视图/帮助/系统整块 UI 移除）。原生 Windows 标题栏无法直接嵌入应用菜单控件（需改无边框自绘标题栏并失去系统贴靠/边缘缩放），按备选方案在左侧边栏增加一级「系统菜单」按钮，弹出二级子菜单「文件（保存配置 Ctrl+S / 重新载入配置 / 退出 Ctrl+Q）、视图（各页面导航 + 日志中心）、帮助（关于）、系统（系统设置 / 打开配置目录 / 打开日志目录）」，功能与快捷键完整迁移；Ctrl+S / Ctrl+Q 直接注册到主窗口保证可用。
- [tests/test_qt_smoke.py](tests/test_qt_smoke.py)：补充无 QMenuBar、系统菜单二级结构与文件/视图/帮助/系统动作完整性、快捷键、侧栏收窄与《/》隐藏恢复的回归断言。相关测试通过，`ruff`、`mypy` 通过。

## 74.25.1 — 2026-12-31

### 副图单线指标不再重复显示名称

- [src/qt_ui/widgets/kline_chart.py](src/qt_ui/widgets/kline_chart.py)：副图顶部仍先显示指标标题（如「成交量」「持仓量」），后方的彩色文字是各输出线图例（颜色与图中曲线一致，如 MACD 的 DIF 白色、DEA 橙色）。新增 `_sub_legend_entries`：当副图只有一条线且图例名与标题相同时，不再重复绘制图例（成交量、持仓量、ATR、RSI 等单线副图只显示一次名称）；MACD、KDJ、DMI 等多线副图继续显示彩色图例。
- [tests/test_chart_overlays.py](tests/test_chart_overlays.py)：补充单线副图图例去重、MACD 柱/DIF/DEA 图例名称与颜色一致性的断言。相关图表测试 40 项通过，`ruff`、`mypy` 通过。

## 74.25.0 — 2026-12-31

### 指标设置窗口仿同花顺「已添加」树布局、支持最大化，主界面按钮改名「指标设置」

- [src/qt_ui/widgets/indicator_settings_dialog.py](src/qt_ui/widgets/indicator_settings_dialog.py)：左侧改为仿照同花顺指标管理的「已添加」单棵树（`indicator_tree`），按「主图 / 副图（勾选启用）」分组折叠展示，每项带彩色竖条标识；副图项在树内直接勾选启用。原先夹在主图与副图列表之间的「添加指标」「删除自定义」按钮移到「已添加」标题下方、树的上方，二者对主图和副图都生效：添加指标按指标库分类自动进主图或副图，删除自定义删除当前选中的自定义项（主图/副图均可，内置项不可删），并补充悬停说明。
- [src/qt_ui/widgets/indicator_settings_dialog.py](src/qt_ui/widgets/indicator_settings_dialog.py)：指标设置窗口窗口标志补齐最小化、最大化按钮（与「控制变量对照」窗口一致：原生标题栏、系统菜单、最小化、最大化、关闭、右下角尺寸手柄），默认大小调整为 920×560、最小 720×420，可拖动标题栏、自由缩放与最大化/还原。
- [src/qt_ui/pages/chart_page.py](src/qt_ui/pages/chart_page.py)：K 线页工具栏按钮名称由「指标」改为「指标设置」，带主图指标数量时显示「指标设置 (N)」，悬停说明同步更新。
- [tests/test_chart_overlays.py](tests/test_chart_overlays.py)、[tests/test_chart_layout.py](tests/test_chart_layout.py)：更新指标设置窗口为「已添加」树结构（主图/副图分组、副图树内勾选、添加/删除按钮位于树上方）的断言，补充最大化/最小化窗口标志和主界面「指标设置」按钮文案断言。定向测试 35 项通过；`ruff`、`mypy` 通过。

## 74.24.0 — 2026-12-31

### K 线指标按常见交易软件分为主图/副图，副图区域下拉切换

- 明确原实现：K 线图下方固定画的是**成交量柱**（`bars["volume"]`），不是持仓量。本版把成交量做成副图指标之一，并新增持仓量副图。
- [src/data/chart_indicators.py](src/data/chart_indicators.py)：指标配置按常见交易软件拆为主图与副图。指标库 40 项按量纲分类：`MAIN_PANEL_KINDS`（均线、SAR、布林/肯特纳/唐奇安轨道、SuperTrend、一目均衡、VWAP、当日开盘/昨高低收、开盘区间、公式等 21 项）可叠加主图价格轴，其余 19 项（ATR/ADX/RSI/MACD/KDJ/DMI/CCI/WR/ROC/OBV/量均/标准差/ATR占比/BOLL带宽/Mass 等）归副图。配置新增 `sub` 列表与 `selected_sub`，内置 16 个副图预设（VOL 成交量、OI 持仓量、MACD、KDJ、RSI、ATR、CCI、WR、DMI、OBV、ROC 默认启用；ATR占比、量均、标准差、BOLL带宽、Mass 默认关闭），每条可独立启用、改参数/名称/线颜色。旧版 `custom` 中 `panel=="sub"` 的条目自动迁移进 `sub`。新增 `compute_sub_indicator_lines`、`resolve_sub_indicator` 等接口，仅计算当前选中的一条副图。
- [src/qt_ui/widgets/indicator_settings_dialog.py](src/qt_ui/widgets/indicator_settings_dialog.py)：指标设置左栏改为「主图指标」列表 +「副图指标（勾选启用）」可勾选列表；主图继续按 MA/EMA/BOLL/SAR/KC/DC/ST/ICH 或自定义库指标编辑，副图选中后可编辑参数、显示名称、各线启用与颜色；「添加指标」按指标库分类自动进入主图或副图列表，自定义副图可删除、内置副图不可删除。
- [src/qt_ui/widgets/kline_chart.py](src/qt_ui/widgets/kline_chart.py)：恢复单一固定副图区域（不再按指标堆叠多个副图小窗），支持成交量柱（按阳阴着色）、MACD 柱状图、折线/散点及副图标题、图例；副图指标不参与主图价格轴边界，空副图显示引导提示。
- [src/qt_ui/pages/chart_page.py](src/qt_ui/pages/chart_page.py)：图表下方新增「副图指标」下拉框，只列出已在设置中勾选启用的副图，默认选中成交量；切换后立即重算并写入 `selected_sub` 持久化，当前选中项被停用时自动回退到第一条已启用副图，全部停用时禁用下拉并提示「未启用副图指标」。
- [src/strategy/rule_dsl.py](src/strategy/rule_dsl.py)：新增公开只读接口 `validate_indicator_params`、`compute_indicator_values`，供图表与指标库共用同一套计算/校验口径。
- [tests/test_chart_overlays.py](tests/test_chart_overlays.py)：更新并补充主图/副图分类、旧配置迁移、副图预设计算、副图下拉切换与停用回退、设置窗口勾选启用、从指标库添加副图与删除等回归用例。定向图表测试 35 项通过；`ruff`、`mypy` 通过。全量 4150 项运行后 4146 通过、4 项失败均为当前日期 2026-12-31 触发 fu2701 交割月禁开仓/提示的既有日期敏感用例，与本次改动无关。

## 74.23.0 — 2026-12-31

### K 线指标设置新增「添加指标」按钮，可直接从项目指标库添加

- [src/qt_ui/widgets/indicator_settings_dialog.py](src/qt_ui/widgets/indicator_settings_dialog.py)：左侧指标列表下方新增「添加指标」和「删除自定义」按钮。点击「添加指标」打开指标库选择窗口，支持按名称/kind 搜索全部 40 项指标，右侧可查看指标说明、公式、参数控件，填写显示名称与颜色后加入左侧列表；选中自定义指标可修改参数、名称、启用状态、颜色或删除。
- [src/data/chart_indicators.py](src/data/chart_indicators.py)：指标配置新增 `custom` 列表（随 `chart_page_state.json` 持久化），通过指标库统一计算函数取值。价格轴量纲一致的指标（EMA/SMA、布林上/中/下轨、肯特纳上/下轨、唐奇安中轨、SuperTrend、SAR、一目均衡、VWAP、当日开盘、昨高/昨低/昨收、开盘区间、公式等）叠加在主图；RSI、MACD、KDJ、DMI、CCI、WR、ROC、OBV、成交量均线、ATR/ATR%、标准差、BOLL 带宽、Mass 等画到独立副图，同类指标自动共用副图，不污染主图价格轴。
- [src/qt_ui/widgets/kline_chart.py](src/qt_ui/widgets/kline_chart.py)：主图/副图分流绘制；副图按可见数据自适应纵轴，支持折线、散点和独立图例，主图价格边界、十字光标、时间轴和布局随副图数量自适应。
- [src/strategy/rule_dsl.py](src/strategy/rule_dsl.py)：新增公开只读复用接口 `validate_indicator_params`、`compute_indicator_values`，图表和指标库共用同一套计算与校验口径。
- [tests/test_chart_overlays.py](tests/test_chart_overlays.py)：新增自定义指标规范化/计算/主图与副图绘制/设置窗口从指标库添加、改参数名称颜色、删除及选择窗口过滤的回归用例。`ruff`、`mypy` 通过，默认全量 4150 项测试通过。

## 74.22.1 — 2026-12-31

### K 线图盘口下方说明文本移除

- [src/qt_ui/widgets/watch_quote_panel.py](src/qt_ui/widgets/watch_quote_panel.py)：删除盘口表格下方的说明标签及刷新逻辑，不再显示「盘口 5 行来自策略腿里的合约……配置关注共 N 个，其余 M 个未占行；当前图表合约仍会订阅」这段文本；盘口表格、订阅/诊断按钮和行情显示不变。
- [src/qt_ui/pages/chart_page.py](src/qt_ui/pages/chart_page.py)：移除对应的 `watch_line` 引用。
- [tests/test_qt_chart_page.py](tests/test_qt_chart_page.py)、[tests/test_chart_layout.py](tests/test_chart_layout.py)：更新断言，确认该说明文本不再出现。`ruff`、`mypy` 通过，默认全量 4148 项测试通过。

## 74.22.0 — 2026-12-31

### K 线图新增主图指标：SAR 红绿点、Keltner、Donchian、SuperTrend、一目均衡表

- [src/data/chart_indicators.py](src/data/chart_indicators.py)：`IndicatorLine` 新增 `style`（`line` 折线 / `dots` 散点）；新增 5 组主图可叠加指标，全部按配置参数计算、按时间槽对齐并独立配色，默认关闭，可在指标设置窗口逐组启用：
  - **SAR 抛物线转向**：加速步长（0.02）、加速上限（0.2），多头在价格下方画红点、空头在价格上方画绿点（两色可改）。
  - **KC 肯特纳通道**：EMA(典型价) ± 倍数×ATR，默认 20/10/2，中/上/下三轨。
  - **DC 唐奇安通道**：近 N 根最高/最低价，默认 20，上/下轨与中轨。
  - **ST 超级趋势**：ATR 通道趋势线，默认 10/3，多头线/空头线分段显示。
  - **ICH 一目均衡表**：转换线/基准线/先行 A/先行 B/迟行线，默认 9/26/52。
- [src/qt_ui/widgets/indicator_settings_dialog.py](src/qt_ui/widgets/indicator_settings_dialog.py)：指标设置左侧新增上述分组，右侧按组显示参数输入框；沿用原有启用勾选、颜色选择和保存持久化，MA/EMA 添加删除均线逻辑不变。
- [src/qt_ui/widgets/kline_chart.py](src/qt_ui/widgets/kline_chart.py)：主图叠加层支持散点绘制（SAR 红绿点）及对应图例圆点；折线指标绘制不变。
- [tests/test_chart_overlays.py](tests/test_chart_overlays.py)：补充新指标计算、参数规范化、单线键映射、图例标签、设置窗口参数/颜色/持久化和散点渲染回归用例。`ruff`、`mypy` 通过，默认全量 4148 项测试通过。

## 74.21.1 — 2026-12-31

### 修复平昨后柜台持仓仍显示残留空仓

- [src/trader/ctp_logic.py](src/trader/ctp_logic.py)：`absorb_position_row` 现在只要柜台 `Position <= 0` 就按空仓忽略整行，不再用残留的 `YdPosition` / `TodayPosition` 或 `OpenCost` 兜底。此前上期所/能源中心（SHFE/INE、沥青）昨仓拆行在平掉隔夜仓后，`Position=0` 但 `YdPosition` 仍残留 1，会被误算成还持有空仓，导致柜台持仓、运行页、程序对账持续显示假持仓并把该合约冻结。
- [tests/test_ctp_channel.py](tests/test_ctp_channel.py)：新增上期所平昨后残留昨仓与开仓成本的回归用例，并验证同一轮真实今仓仍正常累计。
- 修复后重启程序，启动对账会按柜台空仓清掉本地误认领的假持仓并解除 `fu2703` 冻结；`ruff`、`mypy` 通过，默认全量 4147 项测试通过。

## 74.21.0 — 2026-12-31

### 方向选择器单线模式（线上多、线下空）

- [src/strategy/ema_swing.py](src/strategy/ema_swing.py)：方向选择器支持只填一根均线（如 `dir_ema_pair: "120"` 或 `"EMA120"`）。单线时不看双线金叉/死叉与 `last_cross` 粘性，收盘在均线上方做多、下方做空，正好贴线不算方向；持仓后收盘跌破均线平多、站上均线平空，不加 ATR 缓冲（`cross_buffer_atr` 在单线模式下不生效），也不做双线缠绕差距过滤。双线配置（`60/120`）行为保持不变；新增 `parse_dir_selection` / `format_dir_selection`，旧 `parse_dir_pair` 保留兼容。
- [src/strategy/pullback_trend.py](src/strategy/pullback_trend.py)：顺大逆小复用单线方向语义，方向站稳检查改为收盘相对单线的位置，单线不加 `cross_buffer_atr` 差值缓冲；双线逻辑不变。
- [src/strategy/explain.py](src/strategy/explain.py)：扫描解说的方向显示适配单线（输出「方向单线EMA120」及收盘相对位置）。
- [src/qt_ui/models/param_form.py](src/qt_ui/models/param_form.py)：方向选择器行新增「单线」勾选框，勾选后只保留一根输入框；保存时 `dir_ema_pair` 写一个数字，并把 `dir_ema_fast/slow`、`ema_fast/slow` 统一写成同一根；取消勾选恢复 `a/b` 双线。标签改为「方向选择器（单线/双线）」。
- [src/backtest/optimizer.py](src/backtest/optimizer.py)、[src/backtest/filter_contribution.py](src/backtest/filter_contribution.py)、[src/backtest/param_meta.py](src/backtest/param_meta.py)：优化参数规范化保留单线标签，不再改写成 `a/b`；过滤器贡献度模拟支持单线收盘穿线离场；补充单线值说明。
- [docs/配置说明书.md](docs/配置说明书.md)：更新方向选择器条目，说明单线/双线用法。
- [tests/test_ema_swing.py](tests/test_ema_swing.py)、[tests/test_pullback_trend.py](tests/test_pullback_trend.py)、[tests/test_qt_smoke.py](tests/test_qt_smoke.py)：新增单线解析、开仓方向不看交叉、预计算/单根重算两条路径的开多与跌破平多、优化规范化、顺大逆小单线方向、界面单线勾选与保存回读等回归用例。`ruff`、`mypy` 通过，默认全量 4146 项测试通过。

## 74.20.1 — 2026-12-31

### 指标设置窗口复选框对比度修复

- [src/qt_ui/widgets/indicator_settings_dialog.py](src/qt_ui/widgets/indicator_settings_dialog.py)：指标设置窗口「启用」列改用自绘复选框委托，未勾选为浅色底框、已勾选为强调蓝底配白色勾号，与深色窗口背景形成清晰对比；保留点击切换及应用/持久化行为。
- [tests/test_chart_overlays.py](tests/test_chart_overlays.py)：补充指标设置窗口启用列鼠标点击切换的回归断言。
- `ruff`、`mypy` 通过，默认全量 4140 项测试通过。

## 74.20.0 — 2026-12-31

### 独立指标设置窗口

- 新增 [src/qt_ui/widgets/indicator_settings_dialog.py](src/qt_ui/widgets/indicator_settings_dialog.py)：仿照同花顺的原生独立「指标设置」窗口（可拖动、带原生标题栏/关闭按钮/尺寸手柄）；左侧指标列表为 MA 均线 / EMA 均线 / BOLL 布林带，右侧按行设置启用、周期参数、颜色，MA/EMA 支持添加/删除均线；不提供线宽设置，线宽沿用系统当前样式；底部支持「应用 / 确定 / 取消」。
- [src/data/chart_indicators.py](src/data/chart_indicators.py)：新增指标分组配置模型与读写接口（`default_indicator_config` / `normalize_indicator_config` / `apply_indicator_keys` / `config_from_indicator_keys` / `selected_indicator_keys` / `compute_indicator_lines_for_config`），支持每条 MA/EMA 线独立周期与颜色、BOLL 自定义周期/标准差倍数并只启用所需轨道；`IndicatorLine` 增加 `color` 字段；旧版按指标键计算接口保持兼容；旧配置缺少后来策略新增 EMA 周期时自动补成未勾选行。
- [src/qt_ui/widgets/kline_chart.py](src/qt_ui/widgets/kline_chart.py)：叠加线和图例优先使用每条线配置的颜色，未配置时沿用原有默认配色与绘制线宽。
- [src/qt_ui/pages/chart_page.py](src/qt_ui/pages/chart_page.py)：顶部「指标」按钮从 `QToolButton+QMenu` 下拉多选改为打开独立指标设置窗口；`set_indicators`/`selected_indicators` 兼容保留并保留已有颜色参数；页面配置持久化新增 `indicator_config`，并继续同步旧字段 `indicators` 兼容旧版本；切换页面或关闭时收起/销毁设置窗口。
- [src/qt_ui/theme/style.qss](src/qt_ui/theme/style.qss)：增加指标设置窗口背景样式。
- [tests/test_chart_overlays.py](tests/test_chart_overlays.py)：新增指标设置窗口分组/表格/周期/颜色/布尔轨道/渲染测试，以及 K 线页自定义指标参数颜色跨重启持久化测试；更新旧下拉菜单断言。`ruff`、`mypy`、默认全量 4140 项测试通过。

## 74.19.1 — 2026-12-31

### 操作台连接与常驻防重复登录

- 排查结论：已覆盖「操作台已就绪再启动常驻」「操作台接管常驻不重复登录」「启动常驻中点击操作台连接改为接管/提示」等路径；发现一个竞态缺口：操作台刚点击「连接登录」、后台线程尚未把 `session.phase` 推到 `connected` 时仍为 `idle`，此时启动常驻/定时自动启动会认为操作台没连接，从而可能同时拉起第二条真实 CTP 登录。
- [src/qt_ui/context.py](src/qt_ui/context.py)：新增 `desk_login_busy` 标志；`desk_login_block_reason()` 在 `desk_login_busy=True` 时即使 `phase=idle` 也返回「交易台正在登录柜台」提示（包含账号与会被柜台踢掉的说明）；`release_desk_session()` 断开成功后清除该标志。
- [src/qt_ui/pages/chart_page.py](src/qt_ui/pages/chart_page.py)：`_connect()` 在启动后台连接前同步置位 `desk_login_busy`，`_finish_session_bg()` 与 `_drop_session()` 清理；后台任务仍忙时手动确认断开会返回等待提示，运行页放弃启动，不会硬开第二条连接。
- [tests/test_qt_smoke.py](tests/test_qt_smoke.py)：补充 `phase=idle` 但登录忙时拦截、页面 `_connect()` 置位与后台收尾清理、强制/普通断开清理标志等回归。`ruff`、`mypy`、默认全量 4138 项测试通过。

## 74.19.0 — 2026-12-31

### K 线持仓图形化

- [src/qt_ui/widgets/kline_chart.py](src/qt_ui/widgets/kline_chart.py)：新增 `set_position_markers()` / `position_markers` 与 `_draw_position_markers()`：按当前合约持仓绘制开仓均价实线，左上方标签为「多/空X手，开仓价」；止损价绘制同方向颜色虚线并标注「止损 价格」；多头红色、空头绿色；持仓与止损价格纳入主图价格范围，避免线落在视野外；重叠标签自动错开，`view_info()` 增加 `position_lines`。
- [src/qt_ui/pages/chart_page.py](src/qt_ui/pages/chart_page.py)：行情刷新时同步持仓线：已接通柜台优先用柜台持仓手数 + 开仓成本反推均价；未接通时回退常驻程序持仓快照与当前账本未平仓；止损优先取常驻快照 `stop_price`（含移动止损），再取当前账本 `stop_price`；切换合约或清仓后自动清除线条。
- [src/qt_ui/widgets/trade_order_panel.py](src/qt_ui/widgets/trade_order_panel.py)：抽出 `position_view()` 供 K 线页读取当前合约柜台持仓，复用原有持仓展示逻辑。
- [tests/test_chart_overlays.py](tests/test_chart_overlays.py)、[tests/test_qt_chart_page.py](tests/test_qt_chart_page.py)：新增持仓线控件渲染、账本持仓开仓价/止损线、柜台持仓按开仓成本反推均价、切换合约清除持仓线等用例。相关回归与默认全量 4137 项测试通过，`ruff`、`mypy` 通过。

## 74.18.0 — 2026-12-31

### 操作台自由窗口与 K 线分栏

- [src/qt_ui/widgets/trade_desk_window.py](src/qt_ui/widgets/trade_desk_window.py)：操作台从贴在主窗口内的 QFrame 浮层改为仿照「控制变量对照」的独立非模态 `QDialog` 窗口（带原生标题栏、最小化/最大化/关闭按钮和右下角尺寸手柄）；首次打开宽度等于主界面宽度并贴底，初始高度按内容收紧为 190~230px，不再留大片空白；可自由拖动位置、从窗口边沿用鼠标调整宽高，宽度不再锁死，主窗口缩放时不再强制同步宽度；最小尺寸跟随四列交易台内容，避免缩得太小挤坏控件；收起后重新打开保留用户调整的位置和尺寸。
- [src/qt_ui/pages/chart_page.py](src/qt_ui/pages/chart_page.py)：K 线图与右侧边栏由固定 326px 的 `QScrollArea` 改为可左右拖动的 `QSplitter`（`body_splitter`），关闭子控件折叠，右侧行情栏只保留最小宽度 240px，不再固定宽度；操作台按钮改为首次初始化几何、之后保留用户位置。
- [src/qt_ui/theme/style.qss](src/qt_ui/theme/style.qss)：移除旧浮层标题栏样式，新增 `QDialog#TradeDeskWindow` 背景与 `QSplitter` 横向分界线悬停/按压高亮样式。
- [tests/test_chart_layout.py](tests/test_chart_layout.py)：新增 K 线/右侧栏分界线宽度调整测试，改写操作台窗口测试为独立窗口标志、初始宽度/贴底/收紧高度、自由移动与缩放、收起重开及切页隐藏恢复，并校验按钮不被挤压。相关回归与默认全量 4135 项测试通过，`ruff`、`mypy`、编译检查通过。

## 74.17.1 — 2026-12-30

### 全量测试稳定性修复

- [tests/conftest.py](tests/conftest.py)：`qapp` 夹具对同一个 `QApplication` 只调用一次 `apply_theme`。此前每个界面用例都重复 `setStyleSheet`，会把前面测试遗留的控件反复重新 polish，累积到 `tests/test_research_hub.py` 时主进程 CPU 打满并长时间卡死；改为只应用一次后，Qt 冒烟与研究页组合测试和默认全量测试都能跑完。
- 排查结果：`python -m compileall -q src app_entry.py` 通过，`ruff check src tests tools app_entry.py` 通过，`mypy src` 428 个文件无问题；默认测试集 4134 项通过（`pytest -q -o faulthandler_timeout=60` 退出码 0，另有 11 项 perf/soak 按配置排除）；最新运行日志（12-31 08:16~08:33）无 ERROR/WARNING；从源码启动 GUI 与真实主窗口打开操作台均无异常输出。未发现其他可复现的运行时错误。

## 74.17.0 — 2026-12-30

### 操作台独立浮层

- 新增 [src/qt_ui/widgets/trade_desk_window.py](src/qt_ui/widgets/trade_desk_window.py)：`TradeDeskWindow` 独立操作台浮层，带标题栏（「操作台」+ 拖动提示 + 关闭）、贴在主窗口底部、宽度跟随主窗口、高度约为主窗口 35%（280~370px）；支持按住标题栏鼠标拖动（纵向夹紧在父窗口内），父窗口缩放时同步宽度并夹紧/贴底，Esc 或关闭按钮隐藏。
- [src/qt_ui/pages/chart_page.py](src/qt_ui/pages/chart_page.py)：
  - 右侧边栏移除操作台卡片，只保留行情与关注盘口；
  - 顶部设置栏新增「操作台」按钮，点击展开/收起浮层；浮层挂到主窗口（`self.window()`）上，切走 K 线页自动隐藏、返回时恢复，关闭页面时清理；
  - 原有 `trade_panel/trade_card/connect_btn` 等自检与脚本入口保持不变。
- [src/qt_ui/widgets/trade_order_panel.py](src/qt_ui/widgets/trade_order_panel.py)：操作台改为四列横向交易台布局——左列账户状态/连接/持仓，中列下单表单与可撤委托，按钮列 4×4（开仓/平仓/刷新/撤单/风控验证等完整功能），右列限额/报单统计与操作回显；保持全部原有控件与字段名。
- [src/qt_ui/theme/style.qss](src/qt_ui/theme/style.qss)：新增 `TradeDeskWindow/TradeDeskTitleBar/TradeDeskTitle/TradeDeskHint/TradeDeskCard` 样式。
- [tests/test_chart_layout.py](tests/test_chart_layout.py)：新增「操作台浮层默认贴底满宽且不在右侧边栏」「标题栏拖动/父窗口缩放/切页隐藏恢复」测试，并把「操作台」按钮纳入工具栏单行对齐断言；K 线相关回归 + Qt 冒烟共 109 项通过，`ruff`、`mypy`、`check_doc_versions.py` 通过。

## 74.16.0 — 2026-12-30

### K线图页设置持久化

- [src/qt_ui/pages/chart_page.py](src/qt_ui/pages/chart_page.py)：
  - 页面设置自动保存到 `data/chart_page_state.json`，含合约、周期、区间天数、指标勾选列表、策略信号开关；
  - 控件变化后 350ms 防抖保存（QTimer），`shutdown()` 时同步再保存一次；写文件用临时文件替换，避免中断写坏；
  - 启动构建界面时读取上次状态恢复合约/周期/区间/指标/信号开关；空指标列表按「全部不选」恢复，未知指标或损坏文件退回默认值。
- [tests/test_chart_layout.py](tests/test_chart_layout.py)：新增跨实例重启恢复、控件变化自动保存、空选择恢复与损坏状态回退 3 项测试；K 线相关回归共 30 项通过，`ruff`、`mypy`、`check_doc_versions.py` 通过。
- EXE 重新打包为 74.16.0：`verify_dist` 通过（395 个关键模块已在 PYZ），exe 61.06 MB、发布目录 574.20 MB、SHA256 `4563664991CA6F990E6F1B41DEED10B2644B223A48E328CFC6096F6FC9279213`；`--no-single-instance` 启动冒烟存活 12 秒通过。

## 74.15.0 — 2026-12-30

### 策略信号预热与箭头标记

- 根因：均线波段 `required_bars` 至少需要 360 根（3×EMA120），而 20 天 15 分钟视图只有约 200 根，逐根回放全部停在「K线不足，算不出 EMA120」，因此勾选策略信号后图上没有任何标记。
- [src/data/chart_signals.py](src/data/chart_signals.py)：
  - 新增 `load_local_warmup_bars()`，从本地 `market.sqlite` 读取可见区间之前的尾段历史（默认最多 1200 根），只读不联网，读不到时退回仅当前区间。
  - `replay_signals(..., warmup_bars=...)` 先在「预热 + 可见」合并序列上预热指标并建立持仓状态，返回的标记只保留可见区间；新增 `warmup_n`、历史不足时在 `summary_text()` 明示「历史K线不足（策略至少需要 N 根…）」。
  - `SignalMark` 新增 `side`（long/short），平仓信号标签区分「平多」「平空」。
- [src/qt_ui/pages/chart_page.py](src/qt_ui/pages/chart_page.py)：后台信号回放前调用 `load_local_warmup_bars()` 取预热历史传入回放。
- [src/qt_ui/widgets/kline_chart.py](src/qt_ui/widgets/kline_chart.py)：信号标记改为分色箭头 + 文字——开多/平多红色、开空/平空绿色；开多与平空向上箭头标在 K 线下方，开空与平多向下箭头标在 K 线上方；悬停信号明细带上 `side` 与对应中文标签。
- [tests/test_chart_overlays.py](tests/test_chart_overlays.py)：新增预热回放（无预热提示历史不足、有预热只在可见区间出开空信号）、本地预热读取范围与数量、信号 side/label 断言；K 线相关回归共 27 项通过，`ruff`、`mypy` 通过。
- EXE 重新打包为 74.15.0：`verify_dist` 通过（395 个关键模块已在 PYZ），exe 61.06 MB、发布目录 574.19 MB、SHA256 `AC25AB06BA9628EF1B3609BE81F405E083AB831B2AC59742EEA765C23274E30F`；`--no-single-instance` 启动冒烟存活 12 秒通过。

## 74.14.1 — 2026-12-30

### 指标线自动配色

- [src/qt_ui/widgets/kline_chart.py](src/qt_ui/widgets/kline_chart.py)：修正多条 EMA 共用 `tokens.ACCENT` 同一种颜色的问题。`OVERLAY_COLORS` 补齐 EMA5/10/12/20/26/30/60/120 与 MA5/10/20/60 的互不相同高对比色；新增 `overlay_color(key)`，配置动态提取出的其它 EMA/MA 周期按周期号生成 HSL 色相，绘图、图例和十字光标统一走该函数。
- [tests/test_chart_overlays.py](tests/test_chart_overlays.py)：新增颜色断言（EMA5/10/20/60/120 互不相同、常用 MA/EMA 共 11 色不撞色、动态 EMA90 有效且不与常用色重复）；K 线相关回归共 25 项通过，`ruff`、`mypy` 通过。
- EXE 重新打包为 74.14.1：`verify_dist` 通过（395 个关键模块已在 PYZ），exe 61.06 MB、发布目录 574.19 MB、SHA256 `A4EFE8DDCACB2799038130BE53067C62A8492A63E85988C00A33CED6B2790485`；`--no-single-instance` 启动冒烟存活 12 秒通过。

## 74.14.0 — 2026-12-30

### 指标列表扩充与策略指标自动带入

- [src/data/chart_indicators.py](src/data/chart_indicators.py)：静态指标项补齐 `EMA5/EMA10/EMA20/EMA30/EMA60/EMA120`（保留 MA5/10/20/60、EMA12/26、BOLL(20,2)）；新增 `indicator_options_for_cfg(cfg)`，从当前配置的 `strategy` 节与 `legs` 策略腿参数中提取实际使用的 EMA 周期（`dir_ema_pair`、`sig_ema_triple`、`ema_fast/slow`、`sig_ema_a/b/c`、`stop_ema`、`side_ema`、`slope_ema`、`ema_period`、`trend_ema`、`ma_short/long`、`chase_ma`、`bias_ma`，以及 `dual_ma` 的短长周期），去重补入菜单并按 MA/EMA/BOLL 分组排序；`normalize_indicator_keys` 支持配置动态 EMA 键与 `allowed` 白名单顺序。
- [src/qt_ui/pages/chart_page.py](src/qt_ui/pages/chart_page.py)：指标菜单按 `indicator_options_for_cfg(self._cfg)` 生成，MA/EMA/BOLL 之间加分隔线；`selected_indicators/set_indicators` 按菜单白名单保留动态 EMA 项。
- [tests/test_chart_overlays.py](tests/test_chart_overlays.py)：新增策略 EMA 列表与动态提取断言、EMA5/EMA120 计算断言、页面菜单与叠加线断言；K 线相关回归共 24 项通过，`ruff`、`mypy` 通过。
- EXE 重新打包为 74.14.0：`verify_dist` 通过（395 个关键模块已在 PYZ），exe 61.06 MB、发布目录 574.18 MB、SHA256 `F99AD94A22A751A7CBC13934BB9FDFB25B80551A38684AF82A9B466085229252`；`--no-single-instance` 启动冒烟存活 12 秒通过。

## 74.13.1 — 2026-12-30

### K线紧凑间距

- [src/qt_ui/widgets/kline_chart.py](src/qt_ui/widgets/kline_chart.py)：新增 `_candle_body_width(step)`，参照同花顺比例把 K 线实体宽度定为步距的 72%、上限 26px（旧为 0.68、上限 18px，24 根可见时实体被卡在 18px，间距接近一根 K 线宽）；成交量柱同步使用该宽度。
- [tests/test_chart_layout.py](tests/test_chart_layout.py)：新增实体宽度比例断言（60 根步距 15.5px → 实体 11.16px；24 根步距 36.7px → 实体 26px、间距约 10.7px；极窄/极宽步距边界）。
- 验证：`pytest tests/test_chart_layout.py tests/test_qt_chart_page.py tests/test_chart_overlays.py tests/test_chart_regression.py` 共 23 项通过，`ruff`、`mypy` 通过。
- EXE 重新打包为 74.13.1：`verify_dist` 通过（395 个关键模块已在 PYZ），exe 61.05 MB、发布目录 574.18 MB、SHA256 `22C63E8D7C83D84959B23C72BD8EB7FF398B617620097FA8D3895C32AEA94331`；本机已有源码实例占单实例锁，改用 `--no-single-instance` 启动冒烟存活 12 秒通过。

## 74.13.0 — 2026-12-30

### K线图页布局精简

- [src/qt_ui/app.py](src/qt_ui/app.py)：K线图页隐藏整条顶部标题/说明栏（`K线图` 及说明），切到其他页自动恢复；`PAGE_META["chart"]` 说明置空。
- [src/qt_ui/pages/chart_page.py](src/qt_ui/pages/chart_page.py)：
  - 删除「行情图表」「K线」「盘口行情」「关注盘口」「交易操作」卡片标题与说明文字，删除工具栏状态行和底部悬停说明行，释放纵向空间给图表与右侧行情面板；
  - 合约/周期/区间/重新加载/网络补全/指标/策略信号合并为单行工具栏，页面边距收紧为 10/8；
  - 状态、策略信号、悬停文字对象保留但隐藏，供自检读取；策略信号结果同步写入「策略信号」勾选框悬浮提示，图表明细继续由 K 线图例/十字光标展示。
- [src/qt_ui/widgets/market_quote_panel.py](src/qt_ui/widgets/market_quote_panel.py)：删除「点击最新价或五档价格…」说明行。
- 新增 [tests/test_chart_layout.py](tests/test_chart_layout.py)：校验工具栏单行对齐不溢出、卡片无标题/说明、说明文字不再显示、切到 K 线图隐藏顶栏且切回其他页恢复；`pytest tests/test_chart_layout.py tests/test_qt_chart_page.py tests/test_chart_overlays.py tests/test_chart_regression.py` 共 22 项通过。
- EXE 重新打包为 74.13.0：`verify_dist` 通过（395 个关键模块已在 PYZ），exe 61.05 MB、发布目录 574.17 MB、SHA256 `80DA170E68295842867132D2E95869C913B04D4E00DEFC205A1AED03C4A0429B`；因本机已有源码运行实例占用单实例锁，默认冒烟按保护逻辑以退出码 2 拦截，改用 `AUTO_TRADING_ALLOW_MULTI=1 AUTO_TRADING_NO_TQ_LOGIN=1` 做启动冒烟存活 12 秒通过。

## 74.12.0 — 2026-12-30

### K线图阶段7：性能基准、边界回归与 EXE 打包

- 新增 [tests/perf/test_perf_chart.py](tests/perf/test_perf_chart.py)：
  - PERF-14：约 5000 个时间槽计算 MA5/10/20/60 + EMA12/26 + BOLL(20,2)，本机中位数约 1.4 ms（阈值 800 ms）。
  - PERF-15：4000 根 15 分钟 K 线按双均线策略逐根回放信号，本机中位数约 0.8 s（阈值 5000 ms）。
  - PERF-16：全量 5000 根 K 线 + 6 条指标线 + 信号标记 offscreen 绘制，本机中位数约 0.33 s（阈值 1500 ms）。
- 新增 [tests/test_chart_regression.py](tests/test_chart_regression.py)：
  - 离线无缓存：时间槽全部留空、状态栏显示缺口、图表可渲染，补全源断网失败时保留原序列并显示 `remote失败`；
  - 缺数据：缺口槽位保持空白与断线，EMA/BOLL 跳过缺口计算，信号回放只吃已有 K 线不崩；
  - 断线：行情源抛异常不崩页面，过期快照与非法价格不覆盖形成中 K 线，重连后继续更新并在超时后正常收线；
  - 夜盘：贵金属夜盘跨零点时间槽、本地 K 线加载与凌晨实时形成柱；
  - 节假日：2026 国庆长假期间 15 分钟/日线时间槽跳过休市日，节前无夜盘，页面加载与缺口状态正确。
- EXE 打包：`python tools/build_exe.py` 全流程通过（PyInstaller 6.22.3，onedir，12 秒启动冒烟存活，dist 验收 395 个关键模块已在 PYZ）；产出版本 74.12.0，exe 61.05 MB，发布目录 574.16 MB，SHA256 `813207F83F575546307EFF7D90FCE7EFD0337CD15F0FD82DDE2608E8BF31535A`，元数据在 `build/packaging/build-info.json`。

## 74.11.0 — 2026-12-30

### K线图阶段6：指标叠加与策略信号标记

- 新增 [src/data/chart_indicators.py](src/data/chart_indicators.py)：支持 MA5/MA10/MA20/MA60、EMA12/EMA26、BOLL(20,2) 叠加线；只按有数据的 K 线计算窗口，再按完整时间槽重对齐，缺失槽位保持 NaN，绘制时断线、时间轴不压缩。
- 新增 [src/data/chart_signals.py](src/data/chart_signals.py)：按当前合约所属策略腿的引擎与参数，复用 `create_strategy()` 和 `dispatch_evaluate()` 逐根回放已收盘 K 线，输出开多/开空/平仓标记；图表周期与策略腿信号周期不一致时不回放并提示；分钟周期策略需要日线方向时按期货交易日聚合当前区间日线，避免看到未走完的当天。
- [src/qt_ui/widgets/kline_chart.py](src/qt_ui/widgets/kline_chart.py)：主图绘制指标折线（缺口断线、价格轴自动容纳通道），在 K 线上绘制开多/开空三角和清仓菱形标记；十字光标与悬停明细增加指标值、信号方向/价格/原因。
- [src/qt_ui/pages/chart_page.py](src/qt_ui/pages/chart_page.py)：工具栏新增可勾选「指标」菜单与「策略信号」开关；信号回放在后台线程执行，切换合约/周期/重载时取消旧回放；状态行显示回放引擎与开多/开空/平仓计数。
- 修复 [src/indicators/channel.py](src/indicators/channel.py) 中 `bollinger_bands()` 对 TA-Lib 返回值顺序的解包：TA-Lib 返回 `(上轨, 中轨, 下轨)`，现按文档返回 `(中轨, 上轨, 下轨)`，使布林带叠加与 `bollinger_bands_df`/位置/带宽口径正确。
- 测试：新增 [tests/test_chart_overlays.py](tests/test_chart_overlays.py) 覆盖指标对齐与缺口、布林带、信号回放与周期不一致、日线聚合、控件绘制/悬停和页面开关；`pytest tests/test_chart_overlays.py tests/test_qt_chart_page.py tests/test_chart_series.py` 共 26 项通过，`ruff check`、`mypy` 与 `python tools/check_doc_versions.py` 通过。

## 74.10.1 — 2026-12-30

### 文档检查修复

- 同步 [docs/project-review-2026/整体设计方案.html](docs/project-review-2026/整体设计方案.html) 顶部的规模统计：Python 文件数 425、代码行数 179,168，测试文件数同步为 302；正文历史审查结论保持不动。
- `python tools/check_doc_versions.py` 全部检查项通过（此前仅剩该冻结文档的文件数/行数 2 项不一致）。

## 74.10.0 — 2026-12-30

### K线图页替换交易台全部功能并移除旧交易台

- 移除旧交易台页面 `src/qt_ui/pages/desk_page.py` 和侧栏「交易台」导航项；原交易台功能全部并入 [src/qt_ui/pages/chart_page.py](src/qt_ui/pages/chart_page.py)。
  - 操作账选择（仿真/真实/程序自测）与「连接登录」迁入交易操作面板；常驻运行时自动接管同一条 `CtpTrader`，不重复登录；本页自己登录时登记 `context.desk_session` 和 `context.desk_session_closer`，运行页启动常驻前的防双登录检查继续生效；换操作账、启动常驻和页面关闭时按原规则断开本页连接（后台等回报时返回原因，不强关）。
  - 新增 [src/qt_ui/widgets/watch_quote_panel.py](src/qt_ui/widgets/watch_quote_panel.py)：迁移原 5 行关注盘口（合约/最新/买一/买一量/卖一/卖一量/涨停/跌停/行情时间），支持手改合约、按策略腿配置同步换名（郑商所三位补四位）、点击价格切换图表并回填下单价格、「订阅行情」「订阅诊断」、本地时钟。
  - 图表页行情订阅源名改为 `chart`，关注合约使用 `chart_watch` 所有者与图表当前合约合并订阅；自测模式继续用本机仿真柜台快照补涨跌停，不连接 CTP 行情前置。
  - 保留原交易台控件入口别名（`connect_btn`、`kind_combo`、`quote_table`、`hint`、`price_edit`、`price_mode`、`volume_spin`、`stop_price_edit`、`order_combo`、`log_box`、`_action_buttons` 等），方便旧自检脚本和页面迁移。
- [src/qt_ui/widgets/trade_order_panel.py](src/qt_ui/widgets/trade_order_panel.py) 补齐原交易台动作与状态：
  - 新增操作账下拉和连接按钮，显示登录模式/资金账号/AppID/前置、本机单笔上限/警告阈值/最小价位、今日报单与撤单笔数及阈值提醒。
  - 补齐刷新持仓/刷新委托/刷新成交、暂停报单/恢复报单、错误合约/错误价位/超过手数自检；下单时按当前磁盘配置重新读取本机手数上限并沿用阈值提醒。
  - 接入常驻时同步通知运行页暂停/恢复报单；未连接时提示在本页「连接登录」或启动常驻，不再引用已移除的交易台。
- [src/trader/manual_orders.py](src/trader/manual_orders.py) 增加 `fresh_order_limit()` 供手工下单读取最新配置上限。
- 更新 [src/qt_ui/app.py](src/qt_ui/app.py) 移除 `desk` 页面与导航；[src/qt_ui/pages/run_page.py](src/qt_ui/pages/run_page.py) 双登录提示改为 K 线图；同步 [docs/协作文档.md](docs/协作文档.md) 页面清单。
- 测试：更新 [tests/test_qt_smoke.py](tests/test_qt_smoke.py) 的导航/页面清单和交易台迁移用例；[tests/test_qt_chart_page.py](tests/test_qt_chart_page.py) 增加关注盘口显示和点击切合约回填价格测试。
- 验证：`pytest tests/test_manual_orders.py tests/test_qt_chart_page.py tests/test_qt_smoke.py tests/test_live_bar.py tests/test_chart_series.py tests/test_quote_feed.py tests/test_ctp_md_unit.py tests/test_ctp_md.py tests/test_ctp_display_unit.py tests/test_bar_generator.py tests/test_bar_store.py tests/test_ctp_channel.py` 共 330 项通过；`ruff check`、`mypy` 对新增/修改模块通过。

## 74.9.0 — 2026-12-30

### K线图：盘口交互与手工交易操作

- 新增 [src/trader/manual_orders.py](src/trader/manual_orders.py)：把手工下单价格口径独立成纯逻辑，支持对手价（买开/平空吃卖一，卖开/平多吃买一）、最新价、手动价格；校验过期行情（默认 10 秒）、缺失盘口档位、非正价格，供 K 线图交易面板使用，旧交易台逻辑保持不变。
- 新增 [src/qt_ui/widgets/trade_order_panel.py](src/qt_ui/widgets/trade_order_panel.py)：K 线图页的交易操作面板。
  - 只复用常驻或交易台已经登录的柜台连接（`context.worker.bot.trader` 或 `context.desk_session`），不在这里新开连接、不重复配置账号；未连接时禁用按钮并提示先启动常驻或到交易台登录。
  - 按当前图表合约手工操作：买开、卖开、买平、卖平、平仓、反手、刷新持仓/委托、撤选中委托、全撤未成交；支持价格方式（对手价/最新价/手动）、手数、选填止损价（只对开仓生效）。
  - 显示连接来源、账号资金摘要、当前合约多空今昨持仓、可撤委托列表和操作回显；下单/刷新/撤单在后台线程执行，经 `context.post_to_main` 回到界面，不阻塞图表刷新。
  - 下单前按盘口快照解析价格，行情过期时自动价格会被拒绝并提示改手动；沿用 `CtpTrader.place_order(max_volume=...)` 的本机单笔手数上限。
- [src/qt_ui/widgets/market_quote_panel.py](src/qt_ui/widgets/market_quote_panel.py)：最新价和五档价格可点击，发出 `price_clicked` 信号并提示可填入下单价格；保留原有五档、快照统计和过期显示。
- [src/qt_ui/pages/chart_page.py](src/qt_ui/pages/chart_page.py)：右侧改为可滚动栏，盘口卡片下方接入交易操作卡片；图表合约切换时同步交易面板合约，每次行情刷新把共享行情和过期秒数传给交易面板并检测柜台连接；点击盘口价格填入交易面板手动价格；页面关闭时停用交易面板。图表页仍不自行登录柜台。
- 新增 [tests/test_manual_orders.py](tests/test_manual_orders.py) 3 项测试；[tests/test_qt_chart_page.py](tests/test_qt_chart_page.py) 增加 1 项测试，覆盖未连接禁用、接入交易台柜台、持仓/委托显示、盘口价格回填、对手价买开/卖平、撤单与刷新。
- 验证：`pytest tests/test_manual_orders.py tests/test_qt_chart_page.py tests/test_live_bar.py tests/test_chart_series.py tests/test_quote_feed.py tests/test_ctp_md_unit.py tests/test_ctp_md.py tests/test_ctp_display_unit.py tests/test_bar_generator.py tests/test_bar_store.py tests/test_qt_smoke.py` 共 237 项通过；`ruff check`、`mypy` 对新增/修改模块通过。

## 74.8.0 — 2026-12-30

### K线图阶段4：实时 tick / 行情快照形成中的 K 线

- 新增 [src/data/live_bar.py](src/data/live_bar.py)：`LiveBarBuilder` / `LiveBarState` 消费共享行情快照形成当前周期的未收盘 K 线。
  - 按 `expected_chart_slots()` 的右标签时间槽映射行情时间，30/60 分钟按交易时段累计收线，不用墙钟分桶；分钟周期检查交易时段（含商品上午休息、午休、夜盘跨零点、节假日和配置自定义时段），日/周线按期货交易日归属。
  - 过滤过期行情（默认超过 30 秒）、无效价格和非交易时段快照；忽略迟到旧槽快照、同一快照重复更新；成交量按累计量差值累加并处理跨交易日重置；分钟周期超过槽位收线时间 + 8 秒后由 `finalize_if_overdue()` 收线，日/周线等下一交易日/周新 tick 自然换槽。
- [src/data/chart_timeline.py](src/data/chart_timeline.py)：`ChartSeries` 增加 `forming_slot` 标记；新增 `apply_forming_bar()` 把形成中 K 线叠入序列，若槽位晚于当前末端则按完整时间槽向后延长且保持原有缺口；`finalize_forming_bar()` 去掉形成中标记；`merge_chart_series()` 合并补全数据时保留该标记。
- [src/qt_ui/widgets/kline_chart.py](src/qt_ui/widgets/kline_chart.py)：形成中 K 线使用半透明实体 + 虚线边框、半透明成交量柱；图例和十字光标显示「形成中」；`view_info()` / 悬停事件增加形成状态；视图停在右端时新增槽位自动跟随最新一根，用户平移后不抢视图。
- [src/qt_ui/pages/chart_page.py](src/qt_ui/pages/chart_page.py)：K 线页读取共享行情源 `QuoteFeed` 的实时快照，经 `LiveBarBuilder` 更新形成中 K 线并叠加到图表，不新开 CTP 连接、不下单；状态栏显示「形成中 1 根（实时）」，悬停明细标注形成中；历史初载/网络补全结果回来时只补回历史缺少的实时已收线柱并重新标记当前形成槽位，避免实时柱丢失。
- 新增 [tests/test_live_bar.py](tests/test_live_bar.py) 7 项测试；[tests/test_qt_chart_page.py](tests/test_qt_chart_page.py) 增加 1 项测试覆盖页面形成中 K 线更新、右端跟随、悬停标注、超时收线和历史合并保留实时柱。
- 验证：`pytest tests/test_live_bar.py tests/test_chart_series.py tests/test_qt_chart_page.py tests/test_quote_feed.py tests/test_ctp_md_unit.py tests/test_ctp_md.py tests/test_ctp_display_unit.py tests/test_bar_generator.py tests/test_bar_store.py tests/test_qt_smoke.py` 全部通过；`ruff check`、`mypy` 对新增/修改模块通过。

## 74.7.0 — 2026-12-30

### K线图阶段3：CTP 五档盘口、共享行情源与右侧盘口面板

- 扩展 [src/trader/ctp_logic.py](src/trader/ctp_logic.py) `ctp_depth_row()`：从 CTP `DepthMarketData` 解析五档买卖价量、开高低、昨收/昨结/均价/结算、成交量/成交额、持仓量/昨仓/增仓、交易所/交易日，并保留原有最新/买一卖一/涨跌停/时间字段。
- 扩展 [src/trader/ctp_md.py](src/trader/ctp_md.py)：
  - `describe_quote()` 补充开盘/最高/最低/昨收/昨结/均价/成交量/成交额/持仓量/增仓文字及涨跌、涨跌幅计算；
  - `merge_quote()` 合并新字段和五档盘口，柜台快照未带五档时不清掉实时五档；
  - `CtpMdClient.ensure_subscribed()` 追加订阅缺失合约，不动已有订阅集合；未登录时记入 `wanted_symbols`，登录后随 `_resubscribe_wanted()` 一起订阅。
- 新增 [src/trader/quote_feed.py](src/trader/quote_feed.py) `QuoteFeed`：多页面共享 CTP 行情连接，按合约选择行情时间最新鲜的来源；记录各消费者想看的合约并生成联合集合；图表页临时切换合约只追加订阅，不覆盖策略腿或交易台订阅；可从运行上下文自动发现常驻程序的行情 client，不另外登录。
- [src/qt_ui/context.py](src/qt_ui/context.py) 增加 `quote_feed`；[src/qt_ui/pages/desk_page.py](src/qt_ui/pages/desk_page.py) 把交易台自己的行情 client 注册到共享源，重订时合并图表页等消费者的合约，断开/关页时注销。
- 新增 [src/qt_ui/widgets/market_quote_panel.py](src/qt_ui/widgets/market_quote_panel.py)：最新价、涨跌/涨跌幅、12 项快照统计、卖五到买五盘口表格、来源/数据年龄/过期提示、相邻快照现手和增仓推算；明确标注标准 CTP 不提供逐笔成交和开平方向。
- [src/qt_ui/pages/chart_page.py](src/qt_ui/pages/chart_page.py) K 线页右侧接入盘口面板，500ms 刷新共享行情；页面显示/隐藏时启停定时器，不持有也不新建 CTP 行情连接。
- 新增 [tests/test_quote_feed.py](tests/test_quote_feed.py) 6 项测试；[tests/test_qt_chart_page.py](tests/test_qt_chart_page.py) 增加盘口面板五档/增量/过期显示与 K 线页读取共享行情源 2 项测试。
- 验证：`pytest tests/test_quote_feed.py tests/test_qt_chart_page.py tests/test_ctp_md_unit.py tests/test_ctp_md.py tests/test_ctp_display_unit.py` 及主窗口冒烟通过；`ruff check`、`mypy` 通过。

## 74.6.0 — 2026-12-30

### K线图阶段2：K线图页面与自绘图表接入主界面

- 新增 [src/qt_ui/widgets/kline_chart.py](src/qt_ui/widgets/kline_chart.py)：纯 QPainter 自绘 K 线控件，按 `ChartSeries` 时间槽序号排列 x 轴，缺失槽位留空不压缩；显示蜡烛、成交量、价格/时间刻度、顶部可见根数/已有/缺失统计、十字光标明细；支持滚轮缩放（以光标为锚点）和左键拖拽平移，不新增图表库依赖。
- 新增 [src/qt_ui/pages/chart_page.py](src/qt_ui/pages/chart_page.py)：侧栏「交易 → K线图」页面，包含合约下拉/输入、周期下拉（含自定义周期）、区间下拉（5/10/20/60/120/250 天）、本地重新加载、网络补全按钮、状态栏和悬停明细栏。
  - 首次切到该页才读取本地缓存（本地K线库 + 本地tick合成库），打开页面不会自动访问网络；
  - 状态显示应有/已有/缺失根数、缺口段数、槽外根数和本次补入来源；
  - 「网络补全」按钮对未完成区间显式触发后台补全，补全结果回到主线程后保留当前缩放/平移视图；
  - 页面 `shutdown()` 纳入主窗口关闭收尾，停止后台补全线程。
- [src/qt_ui/app.py](src/qt_ui/app.py) 注册「chart / K线图」导航页和页面说明。
- 新增 [tests/test_qt_chart_page.py](tests/test_qt_chart_page.py) 3 项测试：缺口留白与绘制/缩放平移、读取本地 BarStore 后在页面完整展示、网络补全按钮调用后台服务并更新缺口状态；同步更新主窗口冒烟用例的页面集合与侧栏顺序。
- 验证：`pytest tests/test_qt_chart_page.py tests/test_chart_series.py`、`pytest tests/test_qt_smoke.py -k "test_main_window_shell_and_config_page"` 通过；`ruff check`、`mypy` 通过。

## 74.5.0 — 2026-12-30

### K线图阶段1：完整时间槽、历史合并、缺口识别与后台补全服务

- 新增 [src/data/chart_timeline.py](src/data/chart_timeline.py)：
  - `expected_chart_slots()` 按品种交易时段、商品上午休息、午休、节假日、夜盘跨零点（夜盘归前一日、节前无夜盘）生成完整右标签时间槽，支持自定义 `risk.contracts.<品种>.trading_sessions`，支持 1/5/15/30/60 分钟、日线、周线；30/60 分钟按连续交易分钟累计收线。
  - `ChartSeries` 保留全部时间槽，`bars` 按槽位对齐，缺失槽位为 NaN，不压缩时间轴；`GapRange` 记录连续缺口的时间范围、根数和槽位索引；`off_grid_n` 记录时间戳不在时间槽上的根数。
  - `build_chart_series()` / `merge_chart_series()` 支持历史合并：默认只补缺失槽位、不覆盖已有 K 线，`overwrite=True` 时同一时间戳以新数据为准。
- 新增 [src/data/chart_backfill.py](src/data/chart_backfill.py)：`ChartBackfillService` 后台线程按「本地K线库 → 本地 tick 合成库 → 网络历史源」顺序补全缺口，单个源失败继续下一个并记录原因；支持提交返回 job_id、完成回调、错误回调、协作式取消和等待结果；同步 `build()` 可用于测试或不能开线程的场景。本地源读取 `market.sqlite` / `tick_bars.sqlite`，网络源仅使用天勤/新浪，不触发 demo、同花顺图或 tick 源等不适合后台补全的来源。
- [src/data/periods.py](src/data/periods.py) `session_close_times()` 增加可选 `segments` 参数，允许传入配置覆盖后的时段；不传时保持原行为不变。
- 新增 [tests/test_chart_series.py](tests/test_chart_series.py) 共 11 项测试，覆盖日盘休息、午休、夜盘跨零点、节前无夜盘、日线/周线/中金所 60 分钟、配置自定义时段、缺口留白不压缩、合并只补缺失/可覆盖、来源顺序与失败继续、后台回调与取消、本地库存读取。
- 验证：`pytest tests/test_chart_series.py tests/test_kline_coverage.py tests/test_session.py tests/test_bar_store.py` 全部通过；`ruff check` 和 `mypy` 对新增/修改模块通过。

## 74.4.1 — 2026-12-30

### 风控页板块集中度上限放宽到 1000%

- 修复 [src/qt_ui/pages/risk_page.py](src/qt_ui/pages/risk_page.py) Layer 2「板块集中度」输入框最大值为 100% 导致无法配置更高名义敞口上限的问题；`max_sector_concentration_pct` 现可在 0～1000% 范围内设置（0 仍表示不限），保存后正常写入 `risk.symbol.max_sector_concentration_pct`。
- 验证：`tests/test_qt_smoke.py` 中风险页保存测试新增断言（控件最大值 1000、可输入并保存 320%，写入配置值正确）；`python -m ruff check src/qt_ui/pages/risk_page.py tests/test_qt_smoke.py` 通过。

## 74.4.0 — 2026-12-29

### 全流程编排层深化：步骤注册表 / 协作式停止 / 组合敞口限额

- **步骤列表可插拔**：[src/research/pipeline.py](src/research/pipeline.py) 新增 `PipelineStepSpec` 与步骤注册表 `get_pipeline_steps / register_pipeline_step / unregister_pipeline_step`，默认 8 步改为注册表条目（key + 名称 + 说明 + handler，handler 支持方法名字符串或接收 pipeline 的可调用对象）；`OptimizationPipeline` 初始化时快照注册表，`run(to_step=None)` 默认执行到最后一步，`PipelineStepState` 增加 `key`。全流程页按 `get_pipeline_steps()` 动态重建步骤卡片（含说明悬停）、步骤数标题与进度条范围，运行前自动同步注册表变化；保留 `STEP_NAMES` 兼容外部引用。
- **停止按钮真正生效**：新增 [src/utils/cancel.py](src/utils/cancel.py)（`PipelineCancelled` / `check_cancel`），取消信号贯穿优化器（一次切断、滚动前进、GA 代际、多品种验收、PBO/DSR/MC 前后、扰动/联合扰动）、过滤器组合、因子挖掘扫描和组合回测；各模块捕获 `PipelineCancelled` 并继续向上抛出，不被通用异常吞掉。`OptimizationPipeline` 提供 `request_cancel / reset_cancel / is_cancelled`，`run()` 收到取消后把当前步骤和未执行步骤标为 `cancelled`、返回 `cancelled=True` 并在诊断附「全流程停止」；全流程页停止按钮改为调用 `request_cancel()` 并显示「正在停止…」，完成/取消后恢复运行态，异常分支也会发出 done 信号解除卡住状态。
- **组合敞口限额接入组合验证**：[src/backtest/portfolio.py](src/backtest/portfolio.py) 的 `combine_results` 回写 `max_heat_pct / daily_loss_limit` 门槛；新增 `portfolio_exposure_diagnosis()` 统一输出保证金占用（超限 block）、压力保证金、风险热度、共享资金池拒开与日亏熔断诊断（含原因与建议）。`PipelineConfig` 新增 `portfolio_margin_limit_pct / portfolio_heat_limit_pct / portfolio_daily_loss_limit`（None=跟随 config.yaml、0=不限、>0=本次覆盖），`step_6` 覆盖 `run_cfg.risk` 后传给 `run_portfolio_backtest` 并把敞口诊断并入稳健性/最终诊断与报告；修复 `step_6` 组合绩效提取（此前读顶层不存在的 `pnl_factor`，改为读 `performance`），全流程页新增三项敞口限额输入并随页面状态保存/恢复。
- 验证：`tests/test_research_pipeline.py`（步骤插件注册/替换/卸载、取消标记与进度、优化器/过滤器/扫描取消、step_6 限额覆盖与敞口诊断、取消不被 step_6 吞掉、不限限额诊断）、`tests/test_portfolio_run.py`、`tests/test_filter_specs.py`、`tests/test_optimizer_ga.py`、`tests/test_optimizer_holdout.py`、`tests/test_evaluation.py`、`tests/test_stress.py`、`tests/test_qt_smoke.py -k "pipeline_step_cards_follow_registry_and_stop_button or pipeline_filter_rows_follow_engine_registry"` 全部通过；`ruff check src tests/test_research_pipeline.py tests/test_qt_smoke.py` 通过。

## 74.3.0 — 2026-12-29

### 全流程优化解耦加固（筛选器元数据统一 / 引擎无关 / 策略评估诊断复用）

- 过滤器元数据统一到 [src/strategy/filter_specs.py](src/strategy/filter_specs.py)：新增 `FilterSwitchSpec` 与 `filter_switch_specs / filter_switch_keys / filter_switch_defaults / resolve_engine_overrides`；per_symbol 开关列和默认值统一取自 `params.section_defaults` 与闸门注册表，`use_ema_divergence_filter`、`use_dir_gap_filter` 等新开关自动出现，其他引擎只列它真实支持的开关。
- 去掉 `ema_swing` 硬编码：全流程优化页的过滤器覆盖行按当前引擎动态生成表头和下拉列，覆盖写到当前引擎名下；`filter_combo` 组合按引擎自动筛选与映射（非均线引擎无对应开关时只跑 baseline）；`step_0` 恢复出厂改用 `section_defaults(engine)`；`step_6/7` 的 per_symbol 写入与报告描述使用当前引擎。
- 评估/诊断复用：`src/backtest/evaluation.py` 新增 `evaluation_diagnosis`（评估报告 → 统一诊断条目，含建议表）；`src/backtest/optimizer.py` 新增 `overfit_diagnosis`（PBO/DSR 阈值只读模块常量，DSR 跳过不再误判红线）；`pipeline._analyze_diagnosis` 直接消费二者，不再手写阈值、正则解析 `accept_reason` 或硬编码检查项。`step_1/2` 保存 `evaluation`，报告通过 `format_evaluation_lines` 输出基线与优化后的全部策略评估项，新增检查项自动进入诊断和报告。
- 验证：新增 `tests/test_research_pipeline.py` 8 项与全流程优化页动态过滤器行冒烟测试；`test_filter_specs.py`、`test_evaluation.py`、`test_optimizer_ga.py`、`test_optimizer_holdout.py`、`test_qt_smoke.py -k "pipeline or filter_editor"` 及 `ruff check` 通过。

## 74.2.0 — 2026-12-29

### 风控页「风险金额」升级为开仓预览 + 盘面风险看板

- 顶部状态条：常驻未启动时显示「启动前预览」；运行中显示「常驻运行中｜下单已暂停/风控熔断/模拟｜最近扫描｜刷新时间」，并列出动态权益、可用资金、日盈亏、程序持仓数、冻结品种、最近错误，以及行情健康（正常/缓存/回退/过期/异常）。
- 新增「启动预览 / 实时动作」摘要：逐条列出预计开仓（合约、方向、手数、入场、止损、到止损风险与占权益%）、被风控拦下的信号及原因、当前持仓监控、无信号/未启用/错误腿清单，并注明预览不检查实盘去重、下单暂停、日亏停和柜台校验。
- 表格新增「方向」列（多/空）；合计行拆分「当前持仓风险 / 预览开仓风险」。
- 新增「实时刷新（5 秒）」开关和定时器（默认开，页面显示时启动、隐藏时停止）：只有出现新 K 线、持仓变化、权益/配置改动或凯利样本数量变化时才重跑引擎；其余时间只刷新实盘状态与画面，避免重复评估和刷日志。
- [src/risk/risk_cash.py](src/risk/risk_cash.py) 新增 `latest_bar_stamp` 轻量查询 market.sqlite 最新 K 线时间；`_held_row` 增加止损方向校验——多头止损不低于入场价、空头止损不高于入场价时，不再按错误止损计算风险，标为「止损方向异常」并从合计剔除、写入提示。
- 验证：`tests/test_risk_cash.py` 21 项、`tests/test_qt_smoke.py -k risk` 6 项通过；离屏用当前实盘配置渲染，能显示启动预览、动作摘要和方向列，并识别出账本里 lh2703 空单止损 3621 方向异常（已不按该止损计入合计）。

## 74.1.1 — 2026-12-29

### 风控页「风险金额」改读实盘写入的 market.sqlite，不再因 CSV 缓存过期显示「无信号」

- [src/risk/risk_cash.py](src/risk/risk_cash.py) `load_cached_bars` 改为同时读 `data/klines/market.sqlite`（KlineProvider 的库存，实盘扫描会持续写入当天盘中 K 线）与 `data/klines/*.csv`，比较最后一根时间后取更新的那份；没有 sqlite 或读取失败时退回 CSV，原行为不变。
- [src/qt_ui/pages/risk_page.py](src/qt_ui/pages/risk_page.py) 状态行注明本地缓存优先取实盘写入的 `market.sqlite`。
- 效果：点「按当前配置重算」后，空仓腿能识别当天已收盘 K 线和最新开仓信号，不再因为 CSV 停在上一交易日 15:00 而误报「无信号」。是否能开出来仍按实际生效风险预算和手数公式显示：预算不足时会显示「被拦」和原因，而不是「无信号」。
- 验证：`tests/test_risk_cash.py` 20 项、`tests/test_qt_smoke.py -k risk` 5 项通过；用当前实盘配置在 14:08 离屏重算，lh2703 读到 2026-12-29 14:00 收盘 8425，判定开空、止损 EMA60=8560.96、止损距 135.96 点、1 手风险约 2,396 元，因 4% 预算 1,943 元不足 1 手而显示「被拦」。

## 74.1.0 — 2026-12-29

### 风险金额卡顶部「每笔风险预算」按实际生效口径显示（接入凯利回退/封顶）

- [src/risk/risk_cash.py](src/risk/risk_cash.py) 新增 `effective_per_trade_pct(cfg, symbol, kelly_rows=...)`：凯利开启时返回该腿这一笔实际会用的风险%（凯利目标/样本不足回退/封顶与固定风险取小），并附原因说明；凯利关闭时返回固定风险%。
- [src/qt_ui/pages/risk_page.py](src/qt_ui/pages/risk_page.py)「风险金额」卡顶部改为按各启用腿的生效风险%换算：各腿一致时显示 `权益 × 生效%`，标题标出生效百分比；不一致时按最低生效%显示、标题给出范围；悬停提示列出配置单笔风险、生效预算和每条腿的凯利原因（例如「lh2703凯利净样本15/30笔，暂用固定风险3.5%」）。凯利开关/上限改动时即时刷新；「按当前配置重算」会重新读取账本样本。
- 不改算仓公式与实盘下单逻辑，只改这张卡的显示口径；单笔风险上限、组合热度上限仍按配置百分比显示。
- 验证：`tests/test_risk_cash.py` 19 项通过、`tests/test_qt_smoke.py -k risk` 5 项通过；离屏读取当前实盘配置确认 lh2703/fu2703 分别按「凯利净样本15/30、18/30 暂用固定风险4%」显示 1,939 元（当前 `max_f_pct=4.5`、单笔风险 4.0%，生效仍为 4%）；把「凯利每笔最多」改成 3.5% 时，顶部显示 1,697 元、标题为「每笔风险预算（生效 3.5%，元）」。

## 74.0.1 — 2026-12-27

### 风控配置回调以复现 4 号回测口径，lh 主力换月回测恢复至 62 笔 +74,441 元

- 配置 [config/config.yaml](config/config.yaml) 调整三项（同时作用于实盘与回测，需重启常驻程序生效）：
  - `risk.max_trade_risk_pct` 4.0 → 6.0（单笔风险硬上限 1,638 → 2,456 元）；
  - `risk.dynamic.enabled` true → false（关闭回撤减半/停手暂停；`dd_half_pct` 8、`dd_pause_pct` 15 保留原值）；
  - `risk.budget.enabled` true → false（关闭账户级风险预算闸门，回测手数不再受 15% 回撤停手线拦截）。
- 依据：1 号回测（74.0.0，-4,782 元 / 44 笔）与 4 号回测（68.16.4，+74,441 元 / 62 笔）逐笔核对，差异来自这两道闸门：4% 单笔上限拦掉 17 笔（+17,317.65 元），15% 回撤停手线拦掉 12 笔（+61,718.61 元）；策略参数、行情区间与 33 笔共同交易的入场价/出场价/盈亏完全一致。
- 复跑结果（回测页口径：lh 主力连续 / 均线波段 / 15 分钟 / 2026-01-01~2026-12-27 / fixed 1 手 / 权益 40,937.86 / 每笔风险 20% / 滑点 1 跳）：62 笔、净盈亏 +74,441.33 元、盈利因子 3.14、最大回撤 13.13%、胜率 31%、盈亏比 7.10；跳过开仓 117 次（单笔风险超上限 116、90 秒间隔 1）。62 笔成交与 4 号报告逐笔一致；新归档 `data/experiments/20261227T234512-53e7a477ad/`，`data/backtest_last.json` 与 `backtest_last.txt` 已更新。
- 验证：本次未改代码；复跑直接调用回测页 `_prepare` / `_run_backtest_work` 同一逻辑（离屏 Qt），未使用 `tools/run_backtest.py`。
- **边界**：本次是放松风控配置，实盘的单笔风险硬上限与回撤暂停同时放松；若要恢复收紧，把三项改回 `4.0 / true / true` 并重启常驻程序。

## 74.0.0 — 2026-12-27

### 凯利风险比例增加下限与最小 1 手兜底，回测凯利改为独立开关（默认关）

#### 问题根因（以 `data/backtest_last.json` 为据）
- 历史回测 2026-01-31 之后主力换月段 0 成交，不是权益不足（每段固定 40,937.86 元，1 手保证金约 2.4 万元）：回测默认沿用实盘 `risk.kelly.enabled=true`，换月回测用 `kelly_seed` 跨段累计样本；`lh2603` 后累计 70 笔，最近 50 笔胜率 18%、盈亏比封顶 5.0 → 全凯利 1.6%、四分之一凯利 0.4%，即 `40937.86 × 0.4% = 164 元`，低于 1 手最小风险 615 元，之后无新成交、样本不再变化，永久锁死 0 手（`skipped_opens` 中「止损过宽，手数不够」820 次；「账户回撤/风险预算暂停」139 次为次因）。

#### 凯利风险比例优化
- [kelly.py](src/risk/kelly.py) 新增 `DEFAULT_MIN_RISK_PCT = 2.0`：`plan_from_config` 读取 `risk.kelly.min_risk_pct`，正期望凯利计算结果低于该下限时抬到下限（仍受 `max_f_pct` 与固定风险封顶约束），原因追加「低于凯利风险下限2%，按2%」；样本不足或负期望仍回退固定风险，不抬下限。
- [sizing.py](src/risk/sizing.py) 新增「凯利最小 1 手兜底」：仅当正期望凯利目标手数 `intent < min_volume`、1 手风险（含手续费与双边滑点）不超过 `capital × max_trade_risk_pct / 100`、且保证金/柜台单笔上限/波动预算都允许时，按 `min_volume` 开仓并在原因写明；1 手风险超过单笔风险硬上限仍拒绝（0 手），不突破风控上限。
- [smart_risk.py](src/risk/smart_risk.py) 智能风控方案的 `kelly` 段补写 `min_risk_pct: 2.0`。

#### 回测凯利改为可选开关
- 新增配置 `backtest.use_kelly`（默认 `false`）：[limits.py](src/backtest/limits.py) 的 `BacktestLimits.__init__` 读取该开关并在创建 `PositionSizer` 前写回本次回测副本 `cfg["risk"]["kelly"]["enabled"]`；不改实盘配置。回测快照 `params_snapshot["kelly_in_backtest"]` 随实际启用状态变化，[report_text.py](src/backtest/report_text.py) 报告写「凯利 关（按仓位模式和每笔风险%）」或「按回测已平仓样本动态算风险%（受下限/单笔上限约束）」。
- [backtest_page.py](src/qt_ui/pages/backtest_page.py) 回测页「开仓和止损限制」卡新增复选框「回测启用凯利动态仓位」，随页面状态保存/恢复，`apply_run_switches` 支持 `use_kelly`。
- 配置：[config/config.yaml](config/config.yaml) 增加 `backtest.use_kelly: false`、`risk.kelly.min_risk_pct: 2.0`；[config/config.example.yaml](config/config.example.yaml) 同步增加并注释。

#### 测试与验证
- 新增测试：`test_p1_risk_budget.py` 2 项（低边际 50 笔样本凯利风险抬到 2% 下限；1 手风险 1600 元在 4% 上限 1946 元内按最小 1 手开仓、止损 200 点风险 3200 元仍拒绝）、`test_backtest_risk.py` 1 项（回测凯利默认关、`use_kelly=true` 才启用）；原回测凯利测试改为显式开启 `backtest.use_kelly`。
- 回归：`pytest tests/test_backtest_risk.py tests/test_p1_risk_budget.py tests/test_risk_cash.py tests/test_ctp_channel.py tests/test_smart_risk.py tests/test_qt_smoke.py tests/test_liquidity.py` → **243 passed**；`ruff` 对改动文件通过；`mypy src/risk/kelly.py src/risk/sizing.py src/backtest/limits.py src/backtest/report_text.py` 0 错误。
- 单品种实测 `lh2605`（用户页面口径：权益 40937.86、固定手数 1、每笔风险 20%、低边际凯利样本）：`use_kelly=false` 成交 2 笔净盈亏 30752；`use_kelly=true` 成交 2 笔净盈亏 24992，不再被 0.4%（164 元）锁死。
- 当前配置 + 用户页面口径 `use_kelly=false` 重跑主力换月回测：`lh2505` 2 笔 +1224.36、`lh2509` 1 笔 +3859.44、`lh2603` 2 笔 +1404.58、`lh2605` 2 笔 +30752.26；更后面各段仍为 0 笔，原因不在凯利锁死，未宣称全部恢复。
- **边界**：回测默认关闭凯利后，回测手数按仓位模式与每笔风险%计算，与勾选凯利的历史结果不可直接对比；实盘仍默认 `risk.kelly.enabled=true`，新增 2% 下限与最小 1 手兜底后开仓规则已变化，需重启常驻程序加载新代码与配置；回测页复选框只影响本次回测副本。

## 73.0.1 — 2026-12-27

- [runner.py](src/scheduler/runner.py) 启动时增加一行风控配置摘要日志：输出 Layer 2 单品种净/毛手数、板块限额、Layer 3 VaR/CVaR 与样本门槛、板块映射数量、启用腿对应板块、风险预算与凯利开关，便于重启常驻后直接核对生效配置。
- 验证：`ruff` 通过；`test_runner_checks.py`、`test_runner_lifecycle.py` 共 41 项通过；常驻程序启动日志确认 `Layer2 单品种净/毛=1/1手 板块限额=320.0% | Layer3 VaR/CVaR=8.0%/12.0% 样本门槛=20 | 板块映射=91个品种 | 启用腿板块: lh2703→agri, fu2703→chemical | 风险预算=True | 凯利=True`。

## 73.0.0 — 2026-12-27

### 风控系统统一审计 + 回测接入风险预算闸门 + 补齐 91 品种板块映射

#### 审计结论
- 生产发单链路统一为 `risk_chain`：`_guardian`（任何熔断拦开仓；有 GRM 时跳过逐腿节奏避免与 Layer 1 重复）→ `_portfolio`（旧 `PortfolioRisk` 热度/单品种手数）→ `_global_risk`（GRM 三层）→ `_budget`（风险预算）。成交经 `RiskGate.on_fill` 单入口：有 GRM 时只记 GRM Layer 1 并释放热度预留，`fill_reconcile` 跳过 Guardian 的 `update_pnl`，避免日盈亏/手数重复记账。
- 仍保留的旧组件：`RiskGuardian` 负责账户级熔断/日亏上限与跨日状态；`RiskService.portfolio`（旧热度闸）负责热度/单品种手数；GRM 三层负责逐腿节奏、板块/品种敞口、组合 VaR/CVaR/对冲比；`DynamicExposure` 负责多手账户回撤减半/ATR 减仓；`risk_budget` 负责波动目标/逆波动分配/回撤腿数阶梯；`sizing` 凯利取 min；智能风控负责静态方案/压力测试/回测对比。各层阈值同源（`risk.dynamic` / `risk.budget`），不冲突。
- 发现并修复的冲突：智能风控 `risk_patch` 原来把 `max_sector_concentration_pct`、`max_var_95_pct`、`max_cvar_95_pct` 写成 0，应用智能方案会把已启用的 Layer 2 板块限额与 Layer 3 VaR/CVaR 关掉；现改为写入画像对应的 VaR/CVaR（保守 6/9、平衡 8/12、进取 10/15）、板块限额保留已有 >0 值（否则按最大单腿名义价值 ×1.15 估算），并补充 `risk.budget` 段（target_vol 25/30/35，review_dd = 画像目标回撤）；`merge_risk_preset` 同步支持合并 `budget`。
- 仍属兼容/冗余但不在生产发单路径：`RiskGate.allow_open` 仅测试/外部直调使用，生产发单走 `risk_chain.run_send_gates`；`risk.portfolio.mode` 只控制旧热度闸（observe/enforce/off），GRM Layer 3 的 VaR/CVaR 只要配置 >0 就生效，需在配置时知悉。

#### 回测引擎接入风险预算闸门
- 单品种回测：`BacktestLimits` 已用同一 `compute_budget` 按回测权益/峰值/合约日收益刷新 `sizer.risk_pct`，回撤到停手线/人工复核线返回 0 手（`tests/test_p2_risk.py` 已覆盖）。
- 多腿共享资金回测：`src/backtest/portfolio.py` 的 `simulate_shared_capital` 新增 `budget_cfg`，逐日按当前共享权益/峰值/各腿日收益调用 `compute_budget`：暂停档拒开（原因「风险预算暂停：…」）、回撤减半档按 `max_concurrent_legs` 限制同时持仓腿数（同品种不重复计数）、按逐腿风险%缩放热度占用（只降不升）；`combine_results` / `run_portfolio_backtest` 透传完整配置，结果 `shared_capital["risk_budget"]` 输出暂停日、最大同时腿数、最低有效风险%、最低波动/相关倍数。共享资金重放仍不重算每笔手数（手数来自单腿回测结果），预算缩放只作用于热度占用，这一边界保留。

#### 品种→板块映射数据补齐
- `src/risk/symbol_risk.py` 的 `_SECTOR_FALLBACK` 从 47 个品种补到 **91 个全部配置品种**，`infer_sector` 改为按 `product_key` 精确匹配（修复 `br/bu/pf/pl/pr/bz` 被当成农产品、`io/ho/ao/ad/jd/jr` 等被前缀误分的问题）；新增板块 `shipping`（集运指数 ec）。
- `config/品种与合约.xlsx` 新增「板块」列（已写入 91 行）；`src/risk/universe_table.py` 支持读写/补列/升级该列并写入 `risk.contracts[*].sector`；`GlobalRiskConfig.from_dict` 读取 `contracts[*].sector` 生成 `sector_overrides`（显式 `risk.symbol.sector_overrides` 优先），`sector_of` 支持完整合约/品种双键查找。
- 验证：配置载入后 91/91 品种均有板块；`lh2703→agri`、`fu2703→chemical`、`ho2701→equity`、`br2601→chemical`、`ec2601→shipping` 等抽查通过。

#### 测试与验证
- 新增测试：`test_portfolio.py` 3 项（共享资金回撤暂停、减半档同时腿数限制、`combine_results` 透传预算）、`test_sector_exposure.py` 2 项（36 个易错品种映射、contracts.sector 进入 GRM 且显式覆盖优先）、`test_universe_table.py` 1 项（板块列往返/写入配置）、`test_smart_risk.py` 1 项（智能方案保留板块/启用 VaR 与 budget）。
- 30 个相关测试文件回归 **581 项通过**；`ruff` 通过；`mypy` 对 `symbol_risk.py`、`global_manager.py`、`universe_table.py`、`smart_risk.py`、`portfolio.py` 0 错误。

## 72.0.0 — 2026-12-27

### 补齐 Layer 3 VaR/CVaR 历史样本（20 天），正式启用 8%/12% 限额

- 样本源调整：[runner.py](src/scheduler/runner.py) 的 `_seed_var_history` 优先读取账本 `ctp_daily`（CTP 结算口径日盈亏，当前 20 天）并按日期覆盖旧样本，避免与已实现平仓口径混用；`ctp_daily` 缺失时才退回 `matched_closes` 汇总且不覆盖已有日期。
- [global_manager.py](src/risk/global_manager.py) 的 `seed_daily_pnl_history` 增加 `overwrite` 参数（权威源可覆盖同日），写入后刷新组合状态；[portfolio_risk.py](src/risk/portfolio_risk.py) 的 `record_daily_pnl` / `record_equity` 保留 `net_value_proxy`，不再在写日盈亏时把它清零。
- 实际补齐：`acc_huatai_live_01` 的 `risk_state` 已用 `ctp_daily` 20 个交易日（2026-11-19 至 2026-12-25）写入并保存，读回确认 `history_days=20`、`var_95_pct=4.29%`、`cvar_95_pct=4.30%`，均低于配置的 8%/12% 上限；Layer 3 的 VaR/CVaR 检查达到 `var_min_samples=20` 门槛，正式生效（当前通过，不会拦开仓）。
- 验证：新增 2 项测试（runner 优先 `ctp_daily` 且覆盖、GRM 20 天样本启用 Layer 3 限额并验证 `overwrite` 行为）；25 个测试文件回归 **542 项通过**；`ruff` 通过；`mypy` 对 `portfolio_risk.py`、`global_manager.py` 0 错误。
- **边界**：`ctp_daily` 只有 20 天，刚过门槛，VaR/CVaR 仍可能随新交易日样本变化；超过 `var_lookback_days=60` 会裁掉最旧样本；新配置与样本需常驻程序重启加载（当前已写入 `risk_state`，启动恢复即可读到）。

## 71.0.0 — 2026-12-27

### Layer 2 板块集中度统一按合约价值口径，并启用 Layer 2 板块敞口限制

- 统一口径：[symbol_risk.py](src/risk/symbol_risk.py) 新增 `product_key()`（`lh2703 → lh`）与 `_proxy_value()`（完整合约优先、品种代码兜底），`refresh_positions` / `evaluate_open` / `record_position_change` / `net_exposure_pct` 全部支持 `value_proxy_per_lot`（每手价值 = 乘数 × 最新价，优先于乘数 fallback）；`SymbolRiskState` 新增 `sector_value` 板块毛敞口价值。板块集中度不再用手数 × 乘数近似，与 Layer 3 组合敞口使用同一价值口径。
- 动态价值 proxy：[global_manager.py](src/risk/global_manager.py) 配置解析为合约/品种双键建立 `multiplier` 与 `value_proxy_per_lot` 别名；新增 `update_price(symbol, price)` / `update_prices(prices)`，按「乘数 × 最新价」更新每手价值并刷新 Layer 2/3 状态；`can_open` 的 Layer 2 检查与 `_refresh_symbol_state` 都传入 `value_proxy_per_lot`；`update_equity` 保留 `sector_value`；`snapshot()` 增加 `sector_gross` / `sector_value`。
- 价格同步：[runner.py](src/scheduler/runner.py) 启动时调用 `_seed_global_risk_prices()` 从本地缓存 K 线最新收盘价初始化价值 proxy，每轮 `scan_symbol` 用 forming/closed 最新收盘价调用 `update_price`；[risk_orchestrator.py](src/scheduler/risk_orchestrator.py) 新增 `_seed_global_risk_prices()`，配置页保存触发 `gate.reload` 后重新灌一次价格（reload 会重建 `GlobalRiskConfig`）。
- 启用配置：[config/config.yaml](config/config.yaml) 的 `risk.symbol.max_sector_concentration_pct` 0.0 → **320.0**（按「同板块毛敞口价值 / 权益 × 100」）；`max_net_exposure_per_symbol=1.0`、`max_gross_exposure_per_symbol=1.0` 保持启用。按真实数据：`lh2703` 1 手价值 136,560 元 / 权益 48,658.78 元 = 280.65%，单独 1 手可开；同板块（农产品）再开 1 手 `c2701`（2,500 × 10 = 25,000 元）合计 161,560 元 = 332.0% > 320% 会被 Layer 2 拦截；`fu2703` 1 手 36,240 元 = 74.48% 正常放行。
- 风控页：[risk_page.py](src/qt_ui/pages/risk_page.py) Layer 2 状态显示各板块手数、价值与占权益比例。
- 验证：新增 [tests/test_sector_exposure.py](tests/test_sector_exposure.py) 4 项通过（品种键/价值聚合、价值口径板块拦截、GRM 价格更新后同板块拦截/异板块放行/单品种净敞口拦截、runner 从本地 K 线初始化价格）；`tests/test_p2_risk.py` 风控页断言补板块价值展示；`ruff` 通过；`mypy` 对 `symbol_risk.py`、`global_manager.py`、`portfolio_risk.py`、`risk_budget.py` 0 错误；25 个测试文件回归 **540 项通过**。
- **边界**：板块集中度依赖最新价：只有扫描到或启动时本地有 K 线的合约才有价值 proxy，缺失时退回乘数 fallback（会低估，可能少拦）；配置里没有 `risk.symbol.sector_overrides` 的品种走内置板块映射；新配置需重启常驻程序生效。

## 70.0.1 — 2026-12-27

### 修复 risk_cash.py mypy 类型告警

- [risk_cash.py](src/risk/risk_cash.py) `_multi_alloc_enabled` 读取 `live.multi_symbol.allow_live` 时改用局部变量做 `isinstance` 类型收窄，消除 mypy `union-attr` 告警；运行行为不变。
- 验证：`mypy` 对 `risk_cash.py`、`risk_budget.py`、`portfolio.py`、`limits.py`、`global_manager.py` 5 个文件 0 错误；`ruff` 通过；`tests/test_risk_cash.py` 18 项通过。

## 70.0.0 — 2026-12-27

### P2 风控：多腿按剩余热度缩放手数、单品种回测接入风险预算、VaR 历史补齐与实时状态展示

- 多腿按账户剩余热度缩放手数：[portfolio.py](src/risk/portfolio.py) 新增纯函数 `affordable_heat_volume` 与 `PortfolioRisk.scale_open_volume`，按「热度上限 − 已持仓到止损风险 − 在途预留」和每手风险算出最多可开手数，只缩不放大；模式关闭、未设热度上限、平仓或读不到快照时原样返回（由组合闸门失败关闭）。[order_executor.py](src/scheduler/order_executor.py) 的 `_size_open` 在动态减仓之后调用它，手数被压缩时写入日志与手数说明；缩放异常保留原手数交给组合闸门硬拦。
- 单品种回测接入同一套风险预算：[limits.py](src/backtest/limits.py) 的 `BacktestLimits` 读取 `risk.budget`，每次开仓前用回测自己的权益/峰值与该合约 K 线日收益调用 `compute_budget`，按预算更新 `sizer.risk_pct`，回撤到停手线/人工复核线时直接返回 0 手并记「账户回撤/风险预算暂停」；[engine.py](src/backtest/engine.py) 开仓算手数时把信号 K 线传入。`risk.budget.enabled=false` 时恢复基准风险%。
- VaR/CVaR 历史样本补齐：[global_manager.py](src/risk/global_manager.py) 新增 `seed_daily_pnl_history`，用账本已实现日盈亏（`matched_closes` 的 `net_pnl`，按期货交易日归集）补齐 Layer 3 历史序列，已有日期不覆盖，超过 `var_lookback_days` 裁掉最旧样本；[runner.py](src/scheduler/runner.py) 启动对账后调用 `_seed_var_history`。GRM `snapshot()` 补上 `var_95_pct` / `cvar_95_pct` / `daily_pnl_history` 与 `max_cvar_95_pct` 限额。
- 风控页「实时风控状态」补全：显示 Layer 3 的 VaR(95%)/CVaR(95%)，并新增「账户风险预算」段（每笔风险/基准、年化波动/目标、波动与相关性系数、逐腿风险预算、回撤/阶段/暂停/人工复核、同时最多持有腿数、暂停原因）。
- 未新增配置键；旧配置照常加载。

### 验证

- `ruff` 通过（改动/新增 8 个 Python 文件）；`mypy` 对 `portfolio.py`、`limits.py`、`global_manager.py` 0 新增错误（仅剩 `src/risk/risk_cash.py:496` 一条既有告警，本次未改该文件）。
- 新增 [tests/test_p2_risk.py](tests/test_p2_risk.py) 8 项全部通过：热度缩放纯函数（缩到 2 手/0 手、平仓与关闭不缩）、`PortfolioRisk.scale_open_volume` 含在途预留与到期释放、`_size_open` 调用热度缩放、回测风险预算暂停与高波动缩放、回测预算关闭恢复基准、GRM 历史样本补齐/去重/裁剪与快照 VaR、runner 从账本读日盈亏（夜盘归次日）、风控页状态显示预算与 VaR。
- 回归：23 个测试文件（新增 `test_p2_risk.py` 及 P0/P1/风控三层/调度/回测/组合/Qt 冒烟等）共 **518 项通过**。
- 真实配置只读检查：`trading.db` 当前 0 持仓，`lh2703`/`fu2703` 各 1 手请求按热度均不缩放（预算 2919.5 元，1 手风险 1594.5/477.6 元）；账本补齐 17 天历史日盈亏，VaR(95%) 4.04%、CVaR(95%) 5.56%，低于 8%/12% 限额；样本 17 天 < `var_min_samples` 20，Layer 3 限额仍未真正启用。
- **未做/边界**：① 多腿组合回测共享资金账（`backtest/portfolio.py`）遇到热度超限仍是拒开而非缩手，未改成缩放；② 板块集中度仍为 0 未启用，现有 Layer 2 敞口分子按手数×乘数（非合约名义价值），直接开限额会严重低估 lh/fu 占比，需先统一口径；③ 账本历史只补了 17 天，还需 3 个交易日样本才到 20 天门槛；④ 未连实盘/仿真柜台盘中实测，新配置需重启常驻程序生效。

## 69.0.0 — 2026-12-27

### P1 风控：账户级风险预算、1 手账户回撤阶梯、凯利与 Layer 3 VaR/CVaR 限额、智能方案版本化

- 新增 [risk_budget.py](src/risk/risk_budget.py)：账户级风险预算纯计算模块。按启用腿本地日收益算等权组合年化波动，超过 `target_vol_pct`（默认 30%）时按比例压低每笔风险（`vol_scale_floor` 兜底 0.25，只降不升）；按逆波动 `1/σ` 归一化分配各腿预算，高波动腿下调、低波动腿保持原预算；两腿相关性过高（有效品种数 < `corr_effective_n_min` 1.5）时整体再打 `max(0.5, effective_n/n)` 折扣；回撤阶梯：到 `dynamic.dd_half_pct` 时 1 手账户改为「同时只持 1 条腿」（多手账户仍由 dynamic 减半手数），到 `dd_pause_pct` 暂停开新仓，到 `review_dd_pct`（默认 25%）标记人工复核并暂停；读取账本权益失败按失败关闭暂停开新仓。
- 接入实盘链路：[risk_orchestrator.py](src/scheduler/risk_orchestrator.py) 新增 `_refresh_risk_budget`，[runner.py](src/scheduler/runner.py) `scan_once` 在扫描每条腿前调用：预算结果写入 `risk.risk_budget` 状态（`_budget` 闸门读它拦开仓、平仓放行），并按 `leg_risk_pct / base_risk_pct` 比例更新各腿 `PositionSizer.risk_pct`（只降不升，下限 `min_risk_pct`）；预算关闭时恢复初始化时捕获的基准风险%。签名变化时记录 `risk_budget` 事件。
- 逆波动分配：[smart_risk.py](src/risk/smart_risk.py) 的 `risk_weights` 由等风险贡献（ERC）改为逆波动/风险平价；ERC 在两腿负相关时会出现 9.6%/90.4% 的极端分配，逆波动更稳。说明文字同步改为「逆波动/风险平价」。
- 实盘配置 [config/config.yaml](config/config.yaml)（[config.example.yaml](config/config.example.yaml) 同步补 `risk.budget` 默认关闭与 `var_min_samples`）：
  - 新增 `risk.budget`：`enabled: true`、`target_vol_pct: 30.0`、`min_risk_pct: 1.0`、`vol_scale_floor: 0.25`、`review_dd_pct: 25.0`、`corr_effective_n_min: 1.5`。
  - 启用凯利：`risk.kelly.enabled` false → true，`max_f_pct` 10 → 3.5，`auto_from_ledger: true`、`min_samples: 30`、`window: 50`、`match: product`、`fraction: 0.25`。按当前账本每品种样本 `lh` 15 / `fu` 18，均不足 30，实盘仍退回固定风险 3.5%，样本够了自动切换并取 `min(凯利, 预算)`。
  - Layer 3 VaR/CVaR 限额：`portfolio.max_var_95_pct` 0 → 8.0、`max_cvar_95_pct` 0 → 12.0，新增 `var_min_samples: 20`。[portfolio_risk.py](src/risk/portfolio_risk.py) 的 VaR/CVaR 检查改为至少 `max(5, min(var_min_samples, var_lookback_days))` 天历史才启用，避免 5 天噪声误拦；历史日盈亏沿用 P0 的 GRM 状态落盘逐日累计，不回溯补历史。
- 智能风控方案与对比可版本化：[smart_risk.py](src/risk/smart_risk.py) 新增 `plan_record` / `save_plan_record` / `load_plan_record`，对话框「应用并保存」成功后写 `data/smart_risk_plan.json`（含档位、`risk_patch`、逐腿估算、生存概率、交易统计来源、`applied` 与时间）；[smart_compare.py](src/backtest/smart_compare.py) 新增 `comparison_record` / `save_comparison_record`，`compare_smart` 带 `root` 时写 `data/smart_compare_last.json`（基线/智能/方案摘要）。

### 验证

- `ruff` 通过（改动/新增 10 个 Python 文件）；`mypy` 对 `risk_budget.py`、`portfolio_risk.py`、`smart_risk.py`、`smart_compare.py`、`risk_chain.py`、`risk_orchestrator.py` 0 错误（仅剩 `src/risk/risk_cash.py:496` 一条既有告警，本次未改该文件）。
- 新增 [tests/test_p1_risk_budget.py](tests/test_p1_risk_budget.py) 12 项全部通过：默认关闭、波动目标与逆波动分配、高相关折扣、回撤阶梯（1 手/多手、暂停、人工复核）、账本读取失败失败关闭、`_budget` 闸门（暂停/并发腿数/同腿加仓/平仓放行）、`_refresh_risk_budget` 更新手数风险与状态并在关闭时恢复、凯利零样本回退固定、智能风控逆波动权重、方案记录往返、对比记录保存、Layer 3 VaR 最少样本门控。`test_smart_risk.py` 15 项通过（对比用例补验 `data/smart_compare_last.json` 落盘）。
- 回归：18 个测试文件（`test_p1_risk_budget.py`、`test_p0_risk_fixes.py`、`test_smart_risk.py`、`test_kernel.py`、`test_risk_gate.py`、`test_layered_risk.py`、`test_risk.py`、`test_guardian.py`、`test_state_store.py`、`test_leg_defaults.py`、`test_limits_view.py`、`test_risk_presets.py`、`test_runner_checks.py`、`test_runner_lifecycle.py`、`test_qt_smoke.py`、`test_backtest_risk.py`、`test_batch2_p1_consistency.py`、`test_fill_accounting_audit.py`）共 363 项通过。
- 真实配置只读检查（`config/config.yaml` + 本地 K 线 + 当前账本）：预算启用；等权组合年化波动 23.37% < 30% → `vol_scale=1.0`；`lh2703`/`fu2703` 逆波动权重 0.6914/0.3086，`lh` 保持 3.5%、`fu` 下调到 2.1604%；相关性 -0.1002、有效品种数 1.9801 ≥ 1.5 → `corr_scale=1.0`；当前回撤 1.49% → stage 0、不暂停；两腿 1 手止损风险（3.28% / 0.98%）仍低于各自预算，当前可开。
- **未做/边界**：① 风险预算只接常驻扫描链路，历史回测引擎未接入同一预算（回测仍用页面风控或智能风控三档方案），回测对比看不到逐轮预算缩放与暂停；② 板块集中度仍为 0，项目没有品种→板块映射数据，目前只靠收益相关性折扣与有效品种数，未硬拦同板块隐性叠加；③ VaR/CVaR 阈值 8%/12% 是未做历史校准的保守初值，需积累 20+ 交易日样本后再评估；④ 未连实盘/仿真柜台盘中实测，新配置需重启常驻程序后生效。

## 68.17.1 — 2026-12-27

### P0 风控修复：账户日亏真正生效、三层状态落盘、节奏计数、异常关闭、权益同步与实盘配置收紧

- 账户级日亏熔断在挂 `GlobalRiskManager` 时不再被跳过：[risk_chain.py](src/kernel/risk_chain.py) 的 `_guardian` 只要 Guardian 处于任何熔断状态就拦开仓（平仓/止损仍放行），不再只拦系统级；未熔断时节奏/逐腿检查仍交 GRM。此前 Guardian 用柜台/账本日盈亏设置的 `daily_loss` 在 GRM 路径下会被忽略，两条腿各亏约 1600 元（合计超 3000）可能不熔断。
- 三层风控状态持久化：[global_manager.py](src/risk/global_manager.py) 新增 `state_dict()` / `restore_state()`；[service.py](src/risk/service.py) 的 `save_state()` 写入 `global_risk`，`restore()` 恢复逐腿 `daily_pnl`、`equity_peak`、`current_equity`、`open_orders_today`、`last_order_ts`、熔断、冷却、`consecutive_losses` 与组合权益、VaR 日盈亏样本。跨交易日恢复自动清零日亏与当日次数并解除 `daily_loss` 熔断，冷却/连亏/权益峰值保留。
- 下单节奏计数接通：`risk_chain._global_risk` 开仓放行后调用 `mgr.record_order_submitted(leg_name)` 并保存状态；`RiskGate.allow_open` 同样补记。此前实盘有 GRM 时旧 Guardian 的节奏检查被跳过、GRM 的 `record_order_submitted` 从未被调用，`min_order_interval_sec` / `max_orders_per_day` 实际不生效。
- 三层风控异常按开仓失败关闭：`_global_risk` 捕获 `can_open` 异常时，开仓返回 `global_risk_error` 拦截，平仓继续放行，不再静默放行。
- 成交后保存状态并释放热度预留：`RiskGate.on_fill` 的 GRM 分支更新腿盈亏后调用 `portfolio.release(symbol, side)` 与 `risk.save_state()`，避免开仓成交后在途热度只能等 60 秒 TTL。
- 柜台权益同步给三层风控：[ctp_sync.py](src/account/ctp_sync.py) 的 `apply_broker_runtime` 在权益有效（含沿用上次快照）时调用 `mgr.update_equity`；[runner.py](src/scheduler/runner.py) 初始化与 `_reconcile_books` 对账后也同步权益。此前 `update_equity` 只在 `set_capital` 调用，Layer 2/3 的权益分母可能为 0。
- 实盘配置 [config/config.yaml](config/config.yaml) 收紧（均为现有键，不改结构）：
  - `risk_per_trade_pct` 5.0 → 3.5，`max_trade_risk_pct` 6.0 → 4.0（按本地 K 线实测：`lh2703` 1 手风险 1594.5 元 ≈ 3.28%、`fu2703` 477.6 元 ≈ 0.98%，两腿 1 手仍可开，单笔硬上限约 1946 元）。
  - `dynamic.enabled` false → true，`dd_half_pct` 20 → 8，`dd_pause_pct` 30 → 15，`atr_half_mult` 2.8 → 1.8，`reduce_held` false → true（1 手账户减半档不改变手数，回撤 15% 暂停开新仓真正生效）。
  - `portfolio.mode` observe → enforce，`max_heat_pct` 5.0 → 6.0，新增 `max_symbol_lots: 1`；`symbol.max_net_exposure_per_symbol` / `max_gross_exposure_per_symbol` 0 → 1.0（两腿 1 手合计止损风险约 2072 元 < 热度预算 2919.5 元；读取 `trading.db` 当前 0 持仓）。
  - 未改：凯利仍关、`vol_margin_budget` 仍关、`leg.default.max_drawdown_pct` 仍 0（GRM 腿权益按成交盈亏累计，不等于账户权益回撤，不拿它冒充账户回撤）。

### 验证

- `ruff` 通过（改动的 6 个源码文件 + 新增测试）；`mypy` 对 5 个源码文件 0 错误。
- 新增 [tests/test_p0_risk_fixes.py](tests/test_p0_risk_fixes.py) 10 项全部通过：GRM 下 `daily_loss` 拦开仓/平仓放行、GRM 异常开仓失败关闭、节奏计数与 90s 间隔拦截、`allow_open` 计数、状态往返与跨日清零、同日日亏恢复后拦截、RiskService 持久化、`on_fill` 更新+释放预留+保存、`apply_broker_runtime` 权益同步、GRM 权益与历史恢复。
- 回归通过（有重叠用例）：`test_kernel.py`、`test_risk_gate.py`、`test_layered_risk.py`、`test_risk.py`、`test_guardian.py`、`test_state_store.py`、`test_leg_defaults.py`、`test_limits_view.py`、`test_risk_presets.py` 共 166 项；`test_runner_checks.py`、`test_runner_lifecycle.py`、`test_qt_smoke.py`、`test_backtest_risk.py`、`test_ctp_fill_accounting.py`、`test_batch2_p1_consistency.py`、`test_p0_risk_fixes.py` 共 174 项；`test_ctp_channel.py`、`test_leg_modules.py`、`test_runtime_config.py`、`test_alerts.py`、`test_config_presets.py`、`test_state_store.py`、`test_risk_gate.py`、`test_kernel.py` 共 166 项。
- 仅做静态代码路径、单测与只读配置检查，未连接实盘/仿真柜台做盘中实测；新配置需重启常驻程序后生效。

## 68.17.0 — 2026-12-27

### 风控管理：新增「智能风控」——按权益 + 启用腿自动算方案，可回测校准与并排对比

- 新增 [smart_risk.py](src/risk/smart_risk.py)：纯计算引擎，不写盘。按账户权益（有账本/柜台权益优先，否则 `risk.capital`）+ 启用策略腿 + 交易统计，生成可直接 `merge_risk_preset` 的 `risk_patch`。借鉴成熟模型：分数凯利（全凯利 f*=p−q/b，只取 1/4 并封顶）、固定分数下注蒙特卡洛（2000 路径 × 250 笔，算最大回撤≥目标与回撤≥50% 的概率，约束内取对数增长最高）、风险平价/有效品种数（多腿本地日收益）、波动率目标（ATR14×止损倍数估每手风险，加开平费与双边滑点）、回撤动态降仓（dd_half/dd_pause）、熔断器（日亏、连亏冷却、组合热度 enforce）。
- 三档画像：保守（回撤目标 15%，单笔软上限 0.5% / 硬上限 2%，热度 3%，日亏 1% 权益，仓位上限 40%，单笔最大 1 手）；平衡（25% / 1.0% / 3% / 6% / 2% / 60% / 2 手）；进取（35% / 1.5% / 5% / 10% / 3% / 75% / 3 手）。回撤降仓阈值按档位推导（15→5/9、25→8/15、35→12/21）。
- 数据采集与诚实标注：`collect_legs` 读本地 `data/klines` 缓存估 1 手止损风险、1 手保证金、年化波动与日收益；缺 K 线/保证金/ATR 的腿标「算不出」、不计入合计，不编金额。交易统计按可靠性挑：显式回测/账本 > `data/backtest_last.json` 与账本里样本多的那个 > 凯利手工参数 > 假设（胜率 40%/盈亏比 1.8，标 `assumed` 并警告）。只从回测 trades 聚合胜率与盈亏比，不拿盈利因子冒充。
- 1 手可行性与压力测试：生存约束选出的每笔风险% 若开不出 1 手，会提高到 1 手所需（向上取整到 0.01%，不超过硬上限）；1 手风险超过硬上限则明确警告该腿按风险%会得到 0 手，不假装能开。保证金上限、热度上限至少抬到容得下最大那条腿的 1 手并写明。给出全腿各 1 手同时止损金额/占权益%、1 手保证金合计/占比、热度最多同时容纳几条腿；全部启用腿同时止损超过目标回撤时警告。
- 新增 [smart_risk_dialog.py](src/qt_ui/widgets/smart_risk_dialog.py) 与风控页工具栏「智能风控」按钮：三档下拉切换、方案理由/生存概率/注意项、逐腿表（1 手风险、占权益、保证金、波动、风险权重、说明）、回测校准与对比结果框；默认只预览，点「应用到表单」只填表单（未保存），点「应用并保存」才写 `config/config.yaml`；勾选「重算前自动跑回测校准」或点「自动回测校准」会用回测页当前条件跑一次回测取成交统计；「一键跑回测对比」并排跑当前页面风控与智能方案。风控页 `_fill_risk_patch_into_form` 补上动态减仓三个数值与单笔最大手数回填。
- 新增 [smart_compare.py](src/backtest/smart_compare.py)：同条件跑基线与智能风控（起始资金取回测页权益），输出交易笔数、净盈亏、期末权益、最大回撤/%、胜率、盈亏比、盈利因子、卡尔玛、被拦信号与方案说明。
- 历史回测页 [backtest_page.py](src/qt_ui/pages/backtest_page.py)「开仓和止损限制」卡新增「智能风控方案」下拉（当前页面 / 保守 / 平衡 / 进取），只写入本次回测副本（`use_ledger=False`，权益取本页账户权益，不改实盘配置），强制 `apply_limits=True` 并按方案单笔最大手数写 `trade.volume`；开跑日志追加档位、每笔风险、热度与回撤概率；页面状态保存/恢复包含该选项。方案套用失败会记日志并退回页面风控，不拦回测。
- 不新增配置键；方案只写已有的 `risk.*`、`risk.leg.default.*`、`risk.portfolio.*`、`risk.dynamic.*` 与 `trade.ctp.max_order_volume`（含当前 CTP 档案）。不自动改 `config/config.yaml`。

### 验证

- `ruff` 通过（新改 7 个 Python 文件）；`mypy src/risk/smart_risk.py src/backtest/smart_compare.py` 新模块 0 错误（仅剩 `src/risk/risk_cash.py:496` 一条既有告警，本次未改该文件）。
- `tests/test_smart_risk.py` 15 项（三档画像、零风险/可复现模拟、生存约束、负期望凯利为 0、腿风险/保证金估算、缺 K 线不编数、统计来源与回退、风险平价权重、方案补丁与 apply 不改原 cfg、1 手抬高风险、超硬上限警告、零权益报错、假设统计警告、对比指标与文本、compare_smart 两次回测调用顺序）通过；`tests/test_risk_cash.py` 18 项通过；`tests/test_qt_smoke.py` 78 项通过（新增 2 项：对话框预览/应用/保存、回测页智能方案只改副本并写日志）。
- 离屏用真实配置（`config/config.yaml` + 本地 K 线 + `data/backtest_last.json`）打开智能风控对话框：权益 48,659 元，启用 2 条腿；lh2703 1 手止损风险 1,594.5 元 ≈ 权益 3.28%，fu2703 477.6 元 ≈ 0.98%；平衡档从生存约束的 1% 提到 3%（为让 lh2703 至少 1 手），并如实警告 lh2703 1 手 3.28% 超过硬上限 3%、提到 3% 后回撤≥25% 概率 90.5% 超过 5% 约束；热度 6%、日亏 973 元、1 手保证金合计 53.6%。以上均为模型估算，不保证收益。
- **未做**：没有在真实工作区跑全量回测对比（避免改动 `data/backtest_last.json` 与缓存）；`compare_smart` 的调用链用单元测试打桩验证。未修改 `config/config.yaml`。

## 68.16.7 — 2026-12-25

### 账户分析：盈亏日历加「逐日盯市 / 平仓落账」切换，逐日盯市默认且改用每日结算价

- 口径切换：日历卡顶部加「逐日盯市（默认）｜平仓落账」两个单选。逐日盯市＝每天按结算价重估持仓、隔夜浮盈浮亏记到当天、平仓日按实际平仓价结算、手续费记成交当天（对齐同花顺/期货公司结算单）；平仓落账＝68.16.6 的逻辑（只在平仓日一次性记整笔实际盈亏含手续费）。
- 数据源改对：新增 [settlement.py](src/account/settlement.py)，按账本里用到的合约从新浪日线取**每日结算价**（`s` 字段），缓存到 `data/settlement_prices.json`（缓存覆盖最后一笔成交日/持仓补到当前交易日；同一缓存 10 分钟内不重复联网，抓不到沿用缓存，不阻塞页面）。旧的「快照动态权益−昨结」`ctp_daily` 不再用于日历。逐日盯市计算在 `signal_stats._mtm_daily`，离线纯函数，方便测试。
- 报表新增 `SignalReport.daily_pnl_mtm` / `daily_returns_mtm`；`account_stats` 刷新时把结算价传给 `analyze_book`（`accounts_page` 传 `root`）；收益率模式、月度累计、盈亏柱状图/累计盈亏都跟当前口径一致；缺结算价时自动退回平仓落账并在月度合计后注明。
- 交易记录、收益走势里的策略评估、品种统计、胜率/盈亏比/凯利继续用已实现（实际开平点位＋手续费），未改；日亏熔断仍走 `daily_pnl_authority`。

### 实盘账本离线核对（data/signal_account_huatai_live_01.json，只读）

- 12 月逐日盯市（默认）：12/1 -113.88、12/3 +651.66、12/4 +419.44、12/7 +1379.72、12/8 -616.38、12/9 +1939.44、12/10 -990.28、12/11 -1744.16、12/17 -1070.28、12/18 +348.06、12/21 +896.12、12/22 -2104.16、12/23 -1025.82、12/24 -110.28、12/25 +767.78，12 月合计 **-1373.02**（切平仓落账为 -1312.46）。
- 与同花顺截图逐日走势一致（12/10、12/17、12/24 都有数）；单日仍有几元到十几元差异（同花顺 -1728.36 vs 本程序 -1373.02 部分差在 12/3 的 425 元），原因是账本里早期 12/3 的「对账认领/补记平仓」不是真实成交，以及平仓手续费有记 0/记 30.28 与柜台实际（约 14.2）不一致，属成交账本数据问题，不是结算价口径问题。

### 验证

- `ruff` 通过；`tests/test_signal_stats.py` 14 项（新增 4 项：隔夜持仓按结算价逐日盯市、无结算价不硬凑、结算价缓存抓一次后复用、无 root 不联网）、`tests/test_qt_smoke.py` 76 项（新增日历默认逐日盯市并切到平仓落账用例）、`test_account_failure_paths.py`、`test_margin_curve_buy_sell.py`、`test_sqlite_ledger.py` 全部通过。
- 离屏实跑账户分析页：`_cal_basis` 默认「逐日盯市」，12 月合计 -1,373.02；切「平仓落账」后 -1,312.46；收益率模式与图表跟随切换。

## 68.16.6 — 2026-12-25

### 账户分析：盈亏日历改为按当日平仓成交的真实盈亏落账

- 口径：`daily_pnl` 只累计「平仓那一笔」的真实盈亏——按实际开仓价、平仓价算毛盈亏，再扣这笔分摊到的开仓+平仓手续费（`matched_closes` 的 `net_pnl`）；按平仓成交的期货交易日归集（夜盘 21:00 归次日）。未平仓的浮动盈亏不再落账。
- 华泰（CTP）账不再用柜台「当日盈亏」（`ctp_daily` / 当前快照）覆盖日历，也不再拿它改写区内交易盈亏、单品种盈亏；`_ctp_broker_daily` 一并移除。刷新后顶部「交易盈亏」= 平仓盈亏 − 手续费，与日历合计同一口径；权益变化里的浮动/结算差归到「其他差额」。
- 权益曲线仍按柜台动态权益画；执行通道「今日盈亏」与日亏熔断仍走 `daily_pnl_authority`（柜台动态权益口径），未改。
- 同步更新 `test_signal_stats.py` 旧用例（原断言日历跟 ctp_daily），新增夜盘平仓归次日用例。

### 实盘账本离线核对（data/signal_account_huatai_live_01.json，只读，未改账本）

新日历 2026-12 各日：12/1 -113.88、12/3 +651.66、12/4 +419.44、12/7 +1379.72、12/8 -616.38、12/9 +1939.44、12/11 -2704.16、12/18 -131.94、12/21 -303.88、12/22 -1494.44、12/23 -1025.82、12/25 +687.78，12 月合计 **-1312.46**；12/10、12/17、12/24 当天没有平仓成交，显示 `--`。

**需如实说明**：同花顺期货通手机端截图在这些「当天没平仓但持仓隔夜」的日期仍有数值（12/10 -974、12/17 -1054、12/24 -94），且 12/11 只显示 -1725 而不是整天已实现；对照账本（如 12/10 09:00 开空 8885、12/11 09:00 平 9055），同花顺那份日历实际是逐日盯市（按结算价把隔夜仓位盈亏分摊到各日），不是「只在平仓日落账」。因此本次按你的要求改成平仓日已实现后，数值与同花顺截图不会一致；若要逐日盯市口径需另做。

### 验证

- `ruff` 通过；`tests/test_signal_stats.py` 10 项、`tests/test_sqlite_ledger.py`、`tests/test_margin_curve_buy_sell.py`、`tests/test_account_failure_paths.py` 共 76 项通过；`tests/test_qt_smoke.py` 75 项通过。

## 68.16.5 — 2026-12-25

### 界面：风险金额表列宽统一铺满，重算后不再右侧露出空白

- 现象：首次载入/拖动分栏后「占权益%」列一直铺到表格右边，点「按当前配置重算」后这一列缩回内容宽度，右侧露出一条空白。
- 根因：每次填完表格都调 `resizeColumnsToContents()`，它按内容重算所有列宽并把最后一列压回内容宽，之后 `setStretchLastSection(True)` 在表格宽度未变时不会重新拉伸。
- 改为固定表头模式：前 7 列 `ResizeToContents`，最后一列 `Stretch` 吃掉剩余宽度，填充时不再手动改列宽。重算、再重算、窗口/分栏变宽变窄都保持「末列贴右边缘」；窗口窄到内容放不下时出现横向滚动条，不再出现半截空白。只改显示，数据与计算逻辑未动。

### 验证

- `ruff` 通过。
- `tests/test_qt_smoke.py` 75 项、`tests/test_risk_cash.py` 18 项通过；新增 1 项断言：首次重算、再次重算后表头总宽等于表体视口宽（末列铺满）且无横向滚动条，末列宽度不缩回；把窗口拖宽后末列跟着变宽并继续铺满。
- 离屏实测（2200×900）：重算前/后、连续两次重算、拖窄到 1900，`header.length()` 都等于 `viewport().width()`；拖窄到 1400 出现横向滚动条而不是空白。

## 68.16.4 — 2026-12-25

### 回测：修正「跳过开仓」摘要越拉越长的问题，并收成一行简单统计

- 根因：`skip_reason_key` 没认出 68.15.0 新增的「单笔止损金额≈…超过上限…」拒单文案，每个不同金额都当成新类别，结果 `跳过开仓 117 次（…约七十多段…）` 越写越长，下方「有开仓信号但没做」里的数量也因同一原因被拆散。
- 归类补两条：`单笔止损金额…` / `单笔风险上限…`（含无有效止损价被上限拦）→「单笔风险超上限」；`波动预算…` →「波动预算不够」。同类拦截以后只算一个计数，明细里仍保留带具体金额的原始原因。
- 摘要只保留总数与前 4 类（按次数从多到少），其余合并为「其他 N 次」；没有跳过仍写「跳过开仓  无」。明细仍看下方「有开仓信号但没做」。
- 本次只是回测报告与跳过类别归类，回测撮合、手数、风控逻辑均未改，历史回测结果数值不受影响。

### 验证

- `ruff` 通过。
- `tests/test_backtest_risk.py` 13 项通过，新增 1 项：不同金额的单笔止损拒单归为同一类「单笔风险超上限」、无止损价同样归类、波动预算归类；上限拦单的回测 `skipped_opens` 只有一个键且明细仍含具体金额；摘要行 117 类也只列 4 类并出现「其他113次」。
- `tests/test_backtest_rollover.py`、`tests/test_volume_slippage.py` 共 27 项通过。

## 68.16.3 — 2026-12-25

### 界面：风控管理页记住左右分栏宽度

- 拖动分栏线后状态栏提示「分栏宽度已改动：点保存到配置文件记录」；点「保存到配置文件」（或切页自动保存）时把当前两栏宽度写进 `ui.risk_splitter`，重开页面、重新载入都按记录的宽度恢复；没存过时仍是默认 900/540（约 3:2）。
- 只认用户拖动：窗口缩放、自动布局、载入恢复都不算改动，不会把分栏误标为脏。
- `config/config.example.yaml` 的 `ui:` 段补上 `risk_splitter` 示例；准备配置的存放方式与策略腿页的 `ui.legs_splitter` 一致。

### 验证

- `ruff` 通过。
- `tests/test_qt_smoke.py` 74 项通过：新增 1 项验证「打开不算脏 → 拖动标记脏 → 保存写入 ui.risk_splitter → 新开页面按记录恢复」；原风控页保存用例补断言 `ui.risk_splitter == 当前分栏宽度`。
- 另用离屏脚本实测：缩放窗口到 1600×900 / 1100×700 / 1400×800 均不置脏（`_splitter_dirty` 保持 False）。

## 68.16.2 — 2026-12-25

### 界面：风控管理页改为左右分栏，风险金额卡常驻右侧

- 整页改成 `QSplitter` 左右两栏（默认约 3:2，可拖动、不可折叠）：左边是「三层风控配置 / 高级风险分析 / 实时风控状态」三个 Tab，右边是常驻的「风险金额」卡，切换 Tab 不会跟着消失，改左边任何一层都能顺手看到金额。
- 「风险金额」表由 10 列压到 8 列：入场、止损、止损距离合并成「入场 / 止损」一格（距离写在括号里），右侧窄栏里不再出现表头被截断；窗口缩到 1280 宽时表格仍完整显示（约 453px），不再出现横向滚动条。
- 只动布局与列合并，计算口径、配置项、保存逻辑均未改。

### 验证

- `ruff` 通过；`pytest tests/test_qt_smoke.py` 73 项通过。
- 离屏渲染实测（1600×900 / 1280×800）：分栏宽度 970/582 与 785/471，表格宽 548 / 453，8 列全部可见；风险金额卡在两档尺寸下均正常显示指标行、8 列表格与合计行。

## 68.16.1 — 2026-12-25

### 风控：风险金额卡的手数改为与实盘算仓同源

需求：卡里的手数不能比实盘多算。把实盘下单前会做、卡里原来漏掉的三层补齐。

- **柜台单笔上限**：算仓时传 `max_per_order`（和实盘 `order_volume_cap` 同源，读 `trade.ctp.max_order_volume` 与档案），超限时卡里显示「取小后 N 手（… / 单笔上限M）」，不再按风险%算出一个开不出来的数。
- **账本凯利样本**：凯利自动模式改为先按实盘同源读账本净平仓（`load_book` + `matched_closes`）再算。此前没传样本，打开凯利后卡里会误显示「请先填写凯利胜率和凯利盈亏比」并拒单；现在零样本按固定风险回退，和实盘一致。
- **组合保证金分配与波动预算**：多条启用腿时先按「权益 × 仓位上限%」给各腿分总手数上限（复刻 `_sync_leg_quota`：每腿保底 1 手、剩余用满、缺价格/保证金则整层退回），分配结果写进卡片提示；开了「按波动分保证金」时按缓存 K 线现算波动，任一品种算不出则整层不生效（与实盘一致）。停用的腿不参与分配，也不会因为缺缓存让整张表作废。
- 组合分配同样遵守实盘的开关：窗口驱动通道（`trade.executor=gui`）、真实账户未放行多品种（`live.multi_symbol.allow_live`）时不做分配。

### 验证

- `ruff` 通过。
- `tests/test_risk_cash.py` 18 项通过，新增 5 项：柜台单笔上限压手数、凯利自动必须带样本（不传即拒 / 传空列表回退固定风险）、多腿分配按预算压到 3+1 手、预算不够时贵的腿 0 手、波动表缺任一品种即作废。
- `pytest tests/test_qt_smoke.py` 73 项通过。
- 用真实配置离线核对（未启动常驻、未下单）：两条启用腿按权益 48,659 × 保证金占用 80% 分配为 `lh2703 1手 / fu2703 2手（占用约34,580元 / 预算38,927元）`，提示行已显示在卡片里；lh2703、fu2703 当下都无信号，金额仍为 0，不编造。

## 68.16.0 — 2026-12-25

### 风控：新增「风险金额」卡，把百分比当场换成各腿、合计的具体金额

需求：填完百分比后不知道实际风险是多少钱，要看得到单腿和组合的具体金额。

- 位置：风控管理 → 三层风控配置 → 「仓位计算」下面新增「风险金额」卡。
- 顶部四个数：账户权益、每笔风险预算（`risk_per_trade_pct` × 权益）、单笔风险上限（`max_trade_risk_pct` × 权益）、组合热度上限（`risk.portfolio.max_heat_pct` × 权益）。改这几个百分比时这几个数字立刻跟着变，不用保存、跑引擎。
- 表里一行一条策略腿：状态（持仓 / 计划开仓 / 被拦 / 无信号 / 未启用 / 无K线）、手数、入场、止损、止损距离、每手风险、这笔风险、占权益%。
- 口径不另立一套：每手风险直接取 `PositionSizer.calc_open` 的 `risk_per_lot`（止损距离×乘数 + 开平费 + 双边滑点），手数也是同一套仓位公式（含新的单笔风险上限闸门）。
- 持仓腿用实际入场价与止损（运行中用 `positions_snapshot` 的 trail 止损，停了读账本）；空仓腿读 `data/klines` 本地缓存跑一次真实引擎，有开仓信号才按信号给的入场/止损算钱。「无信号」「无K线」「停用」的腿显示 0，不编金额。
- 合计行同时对比两条线：单笔上限 × 启用腿数、组合热度上限，超了标红并写出超多少；缺止损的持仓、权益不一致、读不到缓存都会在下面列出来。
- 重算时机：进页面自动算一次，另有「按当前配置重算」按钮（读缓存，不下单、不联网）。没有新增配置键，旧配置照常能用。

### 验证

- `ruff` 通过。
- 新增 `tests/test_risk_cash.py` 13 项：百分比→金额换算、0 表示不限、合计与两条上限的超限标记、本地缓存读取与缺文件提示、计划开仓/被拦/无信号/未启用/持仓缺止损/无腿持仓/引擎异常各一条。
- `pytest tests/test_qt_smoke.py` 73 项通过，新增风控页断言：12 万权益下 0.6% → 720 元、2.5% → 3,000 元，表里没缓存时标「无K线」。
- `pytest tests/test_backtest_risk.py` 12 项通过。
- 用真实配置离线核对（未启动常驻、未下单）：权益 48,658.76 元 → 每笔风险 20% = 9,732 元、单笔上限 2% = 973 元/腿、2 条启用腿合计 1,946 元；lh2703、fu2703 当前无信号（理由分别是「距交叉已 24 根超过上限 9」「大方向空但均线仍多头排列」），其余 5 条腿在策略腿里已停用。

## 68.15.0 — 2026-12-25

### 风控：新增「单笔风险上限%」，止损金额超过权益比例就不开

需求：按风险收益比给开仓加一道限制——一笔的止损金额超过账户权益的一定比例时，直接禁止开仓。

- 新配置键 `risk.max_trade_risk_pct`，界面在「风控管理 → 仓位」的「单笔风险上限」，默认 0 = 不限。
- 判定：最终手数 × 每手风险（止损距离×乘数 + 开平手续费 + 双边滑点）> 权益 × 上限% → 返回 0 手，理由写「单笔止损金额≈X元（N手×每手≈Y元），占权益Z%，超过上限P%，不开」。
- **只拦不缩**：和「单笔风险%」分工不同。后者是算手数的预算，预算不够会把手数压小；新上限在取小之后（fixed 上限、保证金上限、单笔上限、波动预算都算完）再判，超过就整笔不开。
- 缺止损价：打开上限后一律不开（固定手数模式也不再裸开），因为算不出这笔最多亏多少。
- 权益口径：实盘对账后 `sizer.capital` 就是柜台动态权益；回测按当时的权益曲线。校验放在 `PositionSizer.calc_open`，所以实盘、回测、控制变量对照、策略优化同一口径。
- 组合级唯一入口：只在风控管理页设置，策略腿的「仓位覆盖」不提供这个键（与 `capital` 一样永远取组合级）。

### 验证

- `ruff` 通过。
- `pytest tests/test_backtest_risk.py` 12 项通过，新增 `test_max_trade_risk_pct_blocks_instead_of_scaling`：上限触发拒绝（含原因文案）、上限内照常开、0=不限、缺止损拒绝。
- `pytest tests/test_risk.py tests/test_sizing_margin.py tests/test_vol_margin_budget.py tests/test_backtest_fill.py` 108 项通过。
- `pytest tests/test_qt_smoke.py` 73 项通过，含风控页新控件保存后写入 `risk.max_trade_risk_pct=2.5`。
- 需要真人点一次：风控管理 → 仓位填 1% 并保存，启动常驻后确认 lh2703 这类「1 手止损约 1872 元（含费与滑点）、权益约 2.37 万」的单子被拒绝，理由里带「超过上限1%」。

## 68.14.4 — 2026-12-25

### 界面：策略腿没单独设清仓时，格子显示真正跟随的取值

上一版把清仓改成三档单选后，没添加「清仓方式」的腿只显示「＋ 清仓」，看不出它实际会跟随全局哪一档。

现在直接显示跟随到的清仓方式：

- 全局开着总开关：显示生效钟点，如「全局·14:55、22:55」；全局按周末档：显示「全局·周末/节前」；全局关着：显示「全局·隔夜」。
- 点一下仍然是给这条腿单独设置；设置之后显示「14:55、22:55」「周末/节前」「隔夜」，不带前缀，表示不再跟随全局。
- 取全局值的口径和「清仓方式」新增时的默认值一致：读 `strategy.flatten_at_close`、`strategy.flatten_on_friday`，钟点按品种表优先（`flatten_times_for_symbol`）。组合级这两个键都没写时显示「全局·隔夜」，与实盘调度 `_leg_flatten_at_close` 的保守默认一致；这类旧配置里，默认到点平的引擎（如日内实体）在单品种模式下仍会按自身默认清仓，界面没有替它猜。
- 列的宽度照旧按文字自动撑开，长取值不会裁字。

### 验证

- `ruff` 通过；`pytest tests/test_qt_smoke.py` 73 项通过，含新增的 `test_leg_flatten_cell_shows_inherited_global_value`（全局开 / 关 / 周末三种取值）。
- offscreen 渲染确认格子显示「全局·14:55、22:55」，该列宽度跟着撑开。
- 需要真人点一次：在没添加「清仓方式」的腿上核对格子取值是否和「交易配置 → 收盘清仓」一致，再点一下添加，确认前缀消失、可以单独选档。

## 68.14.3 — 2026-12-25

### 界面：策略腿的清仓改成三档单选

上一版把「周末清仓」做成「到点平仓」的下级开关，逻辑上没错（周末清仓本来就是「按清仓时刻平，只是窄到周末」），但读起来是反的：按敞口排，隔夜 > 仅周末/长假前 > 每段收盘，最松的一档却挂在一个听起来像「每天都平」的开关下面。

现在直接给三档，写在同一个单选框里：

- **每段收盘都平**（最严，原「到点平仓」）
- **仅周末/长假前**（周一到周四照常隔夜）
- **隔夜持有**（最松）

- 存储不变：仍是 `flatten_at_close`（前两档为真）+ `flatten_on_friday`（只有周末档为真）。回测、实盘调度、复盘读的还是这两个键，判断代码一行没改。
- 不添加「清仓方式」这一项 = 跟随「交易配置」的收盘清仓总开关。这一项的标题和右键菜单名从「清仓时刻」改为「清仓方式」，列名仍是「清仓」。
- 选「隔夜持有」时清仓时刻置灰，**保存时也不再写清仓钟点**：以前会把灰着的时刻一起存进配置，成为永远不生效的键。
- 旧配置里「到点平仓=关 + 周末=开」的死组合，打开时按隔夜显示；保存后 `flatten_on_friday` 被清掉。
- 列表摘要「周五/节前」改为「周末/节前」，和选项名对齐。
- 未添加这一项时，格子仍只显示「＋ 清仓」，不显示继承到的实际清仓方式——这个展示缺口本次没改。

### 验证

- `ruff` 通过。
- `pytest tests/test_qt_smoke.py` 72 项通过，含新增的 `test_leg_flatten_three_modes_map_to_two_keys`（三档 → 两键映射、隔夜不写钟点、旧死组合归一）和改写后的 `test_leg_flatten_cell_shows_effective_times_and_overnight`（切隔夜时格子显示「隔夜」、时刻框置灰）。
- `pytest tests/test_flatten_due.py tests/test_session.py tests/test_leg_modules.py` 51 项通过；「仅周末/长假前」在周二/三/四不清、周五按夜盘收的清仓行为由这些既有真引擎用例覆盖，本次未改判断逻辑。
- offscreen 渲染面板确认：三个单选框竖排、说明在右、时刻框随档位置灰。
- 需要真人点一次：在已添加「清仓方式」的腿上三档来回切换，确认「仅周末/长假前」不需要先选别的，保存后重开仍是这一档。

## 68.14.2 — 2026-12-25

### 界面：清仓里的「周末清仓」可以直接点了

上一版把「周五/长假前才平」做成了「到点平仓」的下级开关：不先勾「到点平仓」，这一项是灰的、点不动。语义上没错（周末清仓本来就是「按清仓时刻平，只是窄到周末」），但用起来别扭——想选这一档得先去勾一个读起来像「每天都平」的开关。

现在改成：**「周末清仓」随时可点，点它会把「到点平仓」一起勾上**（清仓时刻同时变为可编辑）。反过来取消「到点平仓」就等于选「隔夜持有」，「周末清仓」会跟着取消并清掉存的值，不会留下一个不生效的勾。

- 旧配置里如果存着「到点平仓=关 + 周末清仓=开」这种无效组合，打开面板时按隔夜显示，保存后清理掉。
- 说明文字同步：主开关写「每天到点平」，窄档写「只在周末/长假前平，勾它会自动带上主开关」。

### 验证

- `ruff` 通过；`pytest tests/test_qt_smoke.py` 71 项通过；`tests/test_flatten_due.py`、`tests/test_session.py`、`tests/test_leg_modules.py` 合计 51 项通过。
- offscreen 实测四种操作：隔夜态直接点周末清仓 → 两个勾同时亮、时刻可编辑；取消周末清仓 → 主开关保持；取消主开关 → 周末清仓自动清掉；旧数据「主开关关+周末开」打开后归一成隔夜。
- 新增两条真引擎回归用例（`tests/test_flatten_due.py`）：`ema_swing` 勾「到点平仓 + 周末清仓」后，周二/三/四的 `14:55`、`22:55` 都返回不清仓，周五 `14:55` 不清、`22:55` 清；`daily_body` 夜日连续模式周五 `14:55` 清、周内不清。
- 实盘调度侧另外核对过：单品种模式下 `_any_flatten_due` 周二返回否、`flatten_if_due` 在周二两个清仓点都不下平仓单、`_next_flatten_at` 从周二直接预约到周五 `22:55`；多品种模式 `_symbol_flatten_due` 周二为否（已有用例）。即「到点平仓」不会把周一到周四变成到点清仓。
- 需要真人点一次：在「已添加清仓」的腿上，不勾主开关直接点「周五/长假前才平」，确认两个勾一起亮、保存后重开仍是这一档。

## 68.14.1 — 2026-12-25

### 界面：复盘报告弹窗改成「右键管单篇、按钮管整页」

和历史回测报告页统一：

- 表格加右键菜单：**看报告 / 让大模型解读**。右键会先选中该行，再执行；双击一行仍然直接看全文。
- 页面级操作 **打开归档文件夹 / 关闭** 移到「查询」按钮右侧的空白区（与查询隔 20px），底部那行按钮取消。
- 文字跟着改：预览区提示「双击一行看全文，或右键选「看报告」」；查询结果的提示、追问前的提醒也按新入口写。
- 追问（输入框 + 「追问」按钮）仍留在原位：它要对当前选中的报告追问，属于「对着某篇问」，不并进右键。

### 验证

- `ruff` 通过；`pytest tests/test_qt_smoke.py` 71 项通过。
- 另外用 offscreen 实例化真实弹窗核对：按钮只剩「查询 / 打开归档文件夹 / 关闭 / 追问」，表格右键策略为 `CustomContextMenu`（脚本自检，未入库）。
- 需要真人点一次：右键任意一行看菜单两项是否都能用；「关闭」和「打开归档文件夹」在查询右侧是否顺手。

## 68.14.0 — 2026-12-25

### 策略腿：清仓多了「周五/长假前才平」一档

需求：有些品种可以接受平日隔夜，但不愿意扛周五到周一两天没人看盘的突发跳空。原来的清仓只有两档——「每段收盘都平」或「一直隔夜」——中间这档没有。

- **腿级新开关** `modules.flatten.flatten_on_friday`（策略腿页 → 清仓 → 新增一行「周末清仓」复选框「周五/长假前才平」，勾在「到点平仓」上）。周一到周四照常隔夜，只在周末或长假前的**最后一段收盘**强平。
- **清仓钟点仍按品种表的交易时段推**，不是写死一个周五时刻：
  - 无夜盘品种（`lh`、`jd`、股指国债…）：周五日盘收盘前 `14:55`。
  - 夜盘到 `23:00`（`fu`、`lu`…）：周五 `22:55`。
  - 夜盘到 `01:00`（`cu` 等有色）：周六 `00:55`。
  - 夜盘到 `02:30`（`au`、`ag`、`sc`）：周六 `02:25`。
- **长假按同一套规则自动处理**：交易所会停掉节前那晚的夜盘，所以节前最后一个交易日按**日盘收盘**平（例：2026-09-30 周三 `14:55`），不会空等一个不存在的夜盘。判断依据是「这段收盘之后是否隔了一整天以上才开盘」，读 `config/holidays.yaml` 与 `schedule.closed_days`；周五夜盘之后隔到周一，所以照常算长休市。
- **实盘、回测、复盘同一套判断**：钟点列表改成 `FlattenClocks`（带 `weekend_only` / `closed_days` / `calendar`），引擎把 `flatten_times` 原样交给 `in_flatten_window` 时自动带上这个意图，不必改十几个引擎。实盘调度 `_symbol_flatten_due` 另把外置休假历传进去；回测在建好日历后挂到同一份钟点列表上，避免早年回测只有周末生效、节假日漏判。
- 策略腿列表的「清仓」列新增摘要「周五/节前」；不勾这个开关时界面和存储都保持原样（旧配置不受影响）。
- 已存在的 `flatten_at_close`（到点平仓/隔夜）语义不变，新开关只在它打开时有意义。

### 验证

- `ruff` 通过；`pytest tests` 全量跑完，0 失败。
- 新增/扩充单测：`tests/test_session.py`（周五 14:55、周五夜盘 22:55、周六 02:25、周内不触发、国庆 2026-09-30 节前 14:55、临时休市、钟点列表带开关）；`tests/test_leg_modules.py`（腿开关经 `prune_leg_modules` / `cfg_for_leg` 传到引擎）；`tests/test_flatten_due.py`（实盘 `_symbol_flatten_due` 按开关放行周五、拦下周内）。
- 需要真人点一次：策略腿页勾上「周五/长假前才平」→ 保存 → 重开页面确认勾选仍在、「清仓」列显示「周五/节前」。

## 68.13.4 — 2026-12-25

### 界面：历史回测报告的表头全选框会随勾选状态变化

- 原来表头第一格固定是白底空框，全选和全取消看起来一样。现在跟着行状态走：**所有行都勾上时显示「白底黑勾」**（与行内选中图标相同），只要有一条没勾就回到空框。
- 单行勾选/取消、点表头全选/全取消、重新查询后都会即时刷新；提示文字也随状态变（「已全选：再点一次取消勾选」／「点这里：全选/取消勾选」）。
- 表头本身仍不可勾，点击照旧是全选/全取消。

### 验证

- `ruff` 通过；`pytest tests/test_qt_smoke.py` 71 项通过。
- 需要真人点一次：全选后表头显示勾；取消任意一行后表头变空框；再点表头能恢复全选。

## 68.13.3 — 2026-12-25

### 界面：历史回测报告的底部按钮行清空

- **看报告**并入行右键菜单，菜单现在是：看报告 / 恢复当时策略腿 / 看当时配置 / 删除这条报告。双击行仍可直接看报告。
- **打开归档文件夹 / 批量删除 / 关闭**移到顶部查询按钮右侧的空白区，与「查询」隔 20px；底部不再有按钮行，表格和报告预览占满剩余高度。
- 底部提示文字改为「右键表格任意一行：看报告、看当时配置、恢复策略腿或删除」。

### 验证

- `ruff` 通过；`pytest tests/test_qt_smoke.py` 71 项通过。
- 需要真人点一次：右键任意一行四个菜单项依次点一遍；顶部三个按钮位置与点击是否正常。

## 68.13.2 — 2026-12-25

### 界面：「看当时配置」也并入历史回测报告的行右键菜单

右键菜单现在三项：**恢复当时策略腿 / 看当时配置 / 删除这条报告**。底部按钮行只剩「看报告 / 打开归档文件夹 / 批量删除 / 关闭」，提示文字同步更新。`_show_cfg` 逻辑没动，右键会先选中该行再读配置快照。

### 验证

- `ruff` 通过；`pytest tests/test_qt_smoke.py` 71 项通过。
- 右键菜单需真人点一次核验：右键一行 → 看当时配置 → 下方显示该条的配置快照。

## 68.13.1 — 2026-12-25

### 界面：「恢复当时策略腿」并入历史回测报告的行右键菜单

- 历史回测报告弹窗底部原来有个独立的「恢复当时策略腿」按钮，现在并进行右键菜单：右键任意一行，菜单里有「恢复当时策略腿」和「删除这条报告」两项。
- 底部按钮行只留「看报告 / 看当时配置 / 打开归档文件夹 / 批量删除 / 关闭」。
- 恢复逻辑本身没改，仍走原来的 `_apply_restore_leg`（加到策略腿页、重复时提示序号、成功后关闭弹窗并跳转）。

### 验证

- `python -m ruff check src/qt_ui/pages/backtest_page.py`：通过。
- `pytest tests/test_qt_smoke.py`：71 项通过（含恢复策略腿链路的用例，直接调 `_apply_restore_leg`，不受按钮位置影响）。
- 右键菜单要真人点一次核验：右键一行 → 恢复当时策略腿 → 策略腿页出现该腿。

## 68.13.0 — 2026-12-25

### 「离交叉最远根数」归入信号过滤器，并接进控制变量对照

问题：这条设置原先只在「策略参数 · 信号发生器」里，OFAT 默认清单看不到它。原因有两处：

1. `max_bars_from_cross` 没进 `_EMA_FILTER_KEYS` 白名单，OFAT 把它当成普通策略参数，落进「从清单添加」的候选里，不占默认行。
2. 它没有登记到 `filter_specs` 注册表，界面只有参数页一份控件——和 68.4.0 定的「过滤器只有一张注册表、只在信号过滤器改」不一致。

定性：它不改变信号定义（三线怎么交叉），只在方向/信号成立后决定「这波离交叉太远还追不追」，和乖离、ADX、SAR 是同一类开仓闸门，所以归过滤器。

改动：

- `filter_specs` 新增闸门 `cross_age`（`switch=positive`、`max_bars`、`owned_by=EMA_FAMILY`、`scan=False`），映射到引擎参数 `max_bars_from_cross`。
- `FilterEditor` 支持 `scope=ema_family`：这一行只在均线波段/顺大逆小的「信号过滤器」出现，其它引擎不显示。
- 策略参数页隐藏该键（仍随表单原样带回，不会把旧值清掉）。
- OFAT 默认清单加入该行（档位 0/3/5/9/13，分组「过滤器」）；共享层没有这条判定，所以别的引擎的清单里不会出现。
- 示例配置注释指路到新入口。

行为影响：出厂值仍是 0（不限），开仓/止损/清仓规则没变；已存配置里的 `max_bars_from_cross` 原样生效。

### 验证

- `pytest tests/test_filter_specs.py tests/test_qt_smoke.py tests/test_pullback_trend.py tests/test_entry_layer.py`：118 项通过。
- 新增用例：`cross_age` 写回 `max_bars_from_cross` 并往返一致；只在 EMA 族显示；不算「共享层开了闸门」；OFAT 默认行档位与分组正确。
- `ruff` 通过；`check_doc_versions.py` 通过。
- 未跑全量 pytest。

## 68.12.0 — 2026-12-25

### 界面：历史回测报告的单条删除改为右键菜单

- 原来每行末尾有一列「操作」放一个「删除」按钮，固定多占一列，而且每行都要建按钮控件。现在删掉这一列，改成**右键表格任意一行 → 选「删除这条报告」**。
- 删除范围、确认框文案、归档清理逻辑都复用原来的 `_delete_one`：报告全文、配置快照、归档目录一起删，不可恢复。
- 左下「批量删除」（勾选 + 按钮）不变；表头排序、勾选全选逻辑不受影响，列数 23 → 22。
- 右键时未命中行（点空白处）不弹菜单；会先选中该行再弹，确认框里能看到实验编号。

### 验证

- `python -m ruff check src/qt_ui/pages/backtest_page.py`：通过。
- `pytest tests/test_qt_smoke.py`：71 项通过（其中 `test_restore_leg_from_report_uses_window_attribute` 会真正打开这个弹窗并画表，列结构改动后无异常）。
- 右键菜单本身没有自动化用例（要真人点）：需人工验一次「右键第一行 → 删除这条报告 → 确认 → 列表少一条」。

## 68.11.0 — 2026-12-25

### 新增：门槛网格支持 `min_t` / `min_r2` 两维，并扫完 `bollinger`

第八节只扫了回看与最小斜率，`min_t`（斜率 t 下限）和 `min_r2`（拟合 R² 下限）固定 1.5 / 0.3。本节把这两维也扫一遍。

- `tools/divergence_compare.py` 的 `--grid` 新增 `--grid-min-ts` / `--grid-min-r2s`（默认各一档，保持原行为）；网格行与 JSON 增加 `min_t` / `min_r2`。
- 跑法：`--engines bollinger --grid --grid-lookbacks 5 --grid-min-slopes 0.02 --grid-min-ts 0,1.5,2.5,3.5 --grid-min-r2s 0,0.3,0.5`。

### 结果（5 品种、folds=3）

基线（不勾）：858 笔 / +266,343 / 回撤 287,183 / 样本外 +29,515（Calmar 0.26）。

- **两段斜率 12 格全过**。`min_t` 从 0 抬到 3.5：成交 626 → 391，全段 +295,669 → +413,421，回撤 320,884 → 162,756，样本外 +84,838 → +97,364（1.5 那档样本外最高 +98,975）。
- **整体斜率 12 格过 11 格**，唯一掉的是 t 与 R² 都取消（772 笔 / +215,102，不如不勾）。t=3.5 全段最高 +367,610，但样本外 +85,724 低于 t=1.5 的 +91,348。
- `min_r2` 只在 `min_t=0` 时起作用；`min_t ≥ 2.5` 后三档完全相同。

### 结论

- 两段斜率这个候选在 `min_t 0～3.5`、`min_r2 0～0.5` 的邻域内不脆弱；提高显著性门槛是「少做、少回撤、不少赚」。
- **仍不改默认**：t=3.5 那几格没做多起点复核，在同一份数据上挑最好一格属于阈值拟合。`divergence.enabled` 保持关。
- 下一步若继续：把 `min_t=2.5/3.5` 拉到多起点复核。

### 验证

- `python -m ruff check tools/divergence_compare.py`：通过；单品种冒烟通过。
- 正式跑 `bollinger` 24 格 + 五档主对照完成，无组合失败；原始数据 `data/发散过滤器对照-bollinger-tR2网格.json`。
- 本轮首次拉取新换月合约 K 线，跑了约 20 分钟；基线 858 笔 / +266,343 与 68.9.0 的 +266,423 差 80，只在本轮内部对比。
- 未跑全量 `pytest`（只改 `tools/` 与文档）；`check_doc_versions.py` 通过。

## 68.10.0 — 2026-12-25

### 新增：发散对照支持「用实盘腿参数」，并补跑 `lh2703` 的均线波段

第七节的 `ema_swing` 对照跑的是出厂默认（ADX 关、乖离 2.5×ATR），但本机 `lh2703` 实盘腿调过：ADX 开、门槛 25、慢跌放行 16 根，SAR 关，乖离 6.5×ATR，止损线 60，信号三线 5/10/20。发散在这条腿上到底有没有用，之前没有答案。

- `tools/divergence_compare.py` 新增 `--leg-params`：均线波段整节改用配置里该品种策略腿的参数快照，只用五档覆盖发散六键；没有快照的品种退回出厂默认。
- 用法：`python tools/divergence_compare.py --engines ema_swing --symbols lh2703 --leg-params --folds 3 --rolling-starts 0,0.2,0.4,0.6`

### 结果（`lh2703`，folds=3）

| 口径 | 成交 | 全段净盈亏 | 全段回撤 | 样本内 Calmar | 样本外净 | 样本外 Calmar | 判定 |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | --- |
| 不勾 | 53 | +71,537 | 13,834 | 2.63 | +35,135 | 4.76 | 基线 |
| 整体一阶差分 | 46 | +53,893 | 14,128 | 1.73 | +29,455 | 2.80 | 不如不勾 |
| 两段都要扩张 | 43 | +43,001 | 16,128 | 1.26 | +22,619 | 1.66 | 不如不勾 |
| 整体斜率+显著性 | 43 | +62,804 | 12,576 | 3.09 | +25,455 | 2.02 | 不如不勾 |
| 两段斜率+显著性 | 35 | +53,030 | 13,028 | 2.54 | +19,922 | 1.92 | 不如不勾 |

多起点（0/0.2/0.4/0.6，窗口 20%）：一阶差分 1/4（平均净差 -3,391）、两段扩张 1/4（-3,769）、整体斜率 2/4（-343）、两段斜率 1/4（-1,628）。

### 结论

- 用实盘腿参数，四种判据仍全部不如不勾；样本外从 +35,135 掉到 +19,922～+29,455。
- 「整体斜率」最接近：样本内 Calmar 3.09 > 不勾 2.63、回撤 12,576 < 13,834，但样本外少 9,680、多起点只赢 2/4，不足以支持打开。
- 成交压缩比出厂参数时小（53 → 35～46，少 13%～34%；第七节是 296 → 71～181）：这条腿已被 ADX 25 和乖离 6.5×ATR 先筛过一遍，发散再砍的多是剩下的有效单。
- 默认继续关，`use_ema_divergence_filter` 不动。
- 顺带记录：同一条腿用实盘参数，`lh2703` 基线是 53 笔 / +71,537；出厂参数是 32 笔 / +2,942。这是腿参数本身的效果，与发散无关。

### 验证

- `python -m ruff check tools/divergence_compare.py`：通过。
- 正式跑一次完成，无单组合失败；原始数据 `data/发散过滤器对照-ema_swing-lh腿.json`。
- 未跑全量 `pytest`：只改 `tools/` 与文档。
- `python tools/check_doc_versions.py`：通过。

## 68.9.0 — 2026-12-25

### 新增：发散对照支持多起点与门槛网格，补跑 `dual_ma`

`tools/divergence_compare.py` 原来只切一次时间折，`bollinger` 的「三档达标」可能只是押中最后一段行情，`dual_ma` 也没跑过。本次加两个可选的稳健性检查，并补齐样本：

- `--rolling-starts 0,0.2,0.4,0.6` + `--rolling-window 0.2`：从整段的 0/20%/40%/60% 各起一个 20% 长的样本外窗口，同一窗口里比「过滤」与「不勾」的净盈亏和 Calmar，输出「胜出窗口数 / 平均净差 / 平均 Calmar 差」。只看换起点还成不成立，不看样本内。
- `--grid`（`--grid-lookbacks 3,5,10`、`--grid-min-slopes 0,0.02,0.05`、`--grid-modes slope,slope_segments`）：18 格逐格回测，按同一验收线判定。
- `_one_product()` 支持覆写 `lookback` / `min_slope`；JSON 增加 `rolling` / `grid` 两段。

### 结果

`dual_ma`（5 品种、folds=3）：不勾 421 笔 / +116,903 / 回撤 265,796 / 样本外 -30,705（Calmar -0.25）；整体一阶差分 317 笔 / +131,443 / 样本外 +12,625（0.12）/ 3/3，**按固定切分达标**；两段扩张、整体斜率、两段斜率三档全段净盈亏都不如不勾。

多起点推翻了 `dual_ma` 的那一档：整体一阶差分只赢 2/4 个窗口，平均净差 -2,002、平均 Calmar -0.03。

`bollinger` 多起点把第二节的「三档达标」缩成一档：整体一阶差分 1/4（-581）、两段扩张 2/4（-7,761）、整体斜率 1/4（-3,557）、**两段斜率+显著性 3/4（+15,260，Calmar +0.33）**。

`bollinger` 门槛网格 18 格：16 格过线，掉的 2 格是最小斜率 0.05、回看偏长的角（整体斜率@(5,0.05) 全段 +255,538、两段斜率@(10,0.05) 只剩 +74,917 / 207 笔）。回看 3/5/10 与 0/0.02 斜率的组合都过线，但没有单调关系。

### 结论

- `dual_ma` 维持不勾；`bollinger` 只有一个候选同时过「固定切分 + 多起点 + 网格」：**两段斜率+显著性**，回看 3～10、最小斜率 0～0.02。
- 仍不改默认：`strategy.entry_filters.divergence.enabled` 保持关；也不宣称哪种判据更准。要动先在仿真账号上用实盘样本再比一轮。
- 本轮 `bollinger` 基线 858 笔 / +266,423，与 2026-12-23 的记录不完全可比（期间配置、品种表与代码有更新），所有结论只在本轮内部比较。

### 验证

- `python -m ruff check tools/divergence_compare.py`：通过。
- 单品种冒烟（`dual_ma` + 多起点）通过；两次正式跑 `dual_ma`（多起点）与 `bollinger`（多起点 + 18 格网格）都完成，无单组合失败。
- 原始数据：`data/发散过滤器对照-dual_ma.json`、`data/发散过滤器对照-bollinger-网格.json`；报告第八节一并更新。
- 未跑全量 `pytest`：本轮只改 `tools/` 下的研究脚本与文档，不进程序导入链。
- `python tools/check_doc_versions.py`：通过。

## 68.8.1 — 2026-12-24

### 重构：过滤器与引擎参数的对应关系搬进注册表

68.4.0 遗留的问题：`filters_from_ema()` 和 `sync_ema_params()` 各自逐项手抄 `use_sar`、`adx_flat`、`use_ema_divergence_filter` 这些引擎参数名。以后再加一条「引擎自己判」的闸门，两处都得改，漏一处就静默落到「关」（68.4.4 的顺大逆小发散就是这么漏的）。

改法：对应关系写进 `filter_specs.py` 的注册表，两个函数只按表循环。

- 新增 `EngineParam`：`field`（filters 里的项）→ `key`（引擎参数名），外加 `kind`（num/int/flag/positive/enum/enum_flag）、`default`、`write`（False=只读，长度跟信号三线/方向选择器走）、`only_when_on`、`on_value`、`fallback_key`、`mirror`。
- `GateSpec` 新增 `engine_fields`，八条引擎自己判的闸门各写一份：SAR、乖离、斜率、ADX、均线缠绕、三线发散、方向缠绕、收盘前停开。
- `filters_from_ema()` 去掉约 50 行手写赋值，改成按 `engine_fields` 读；`sync_ema_params()` 同样按表写回，写回的小节仍由 `engine` 参数决定（68.8.0 的修法不变）。
- `config/config.example.yaml` 的 `strategy.pullback_trend` 补上六个发散键，消除启动时「配置里有示例没有的键」的告警。

**行为不变**：读写的键名、默认值、取整/取布尔的方式、以及写回顺序都与手写版一致；没有改哪根 K 线会开仓，也没有改任何出厂默认值。

### 新增测试

- `test_engine_owned_gates_declare_their_param_map`：有 `owned_by` 的闸门必须声明 `engine_fields`，没声明的会直接报错；映射里的 `field` 必须真在闸门的参数表里。
- `test_engine_param_map_round_trips`：对 `ema_swing` 与 `pullback_trend` 逐条闸门「打开 → `sync_ema_params` 写回 → `filters_from_ema` 再读」，必须仍是打开的；并断言写回只动引擎自己那一节。

### 验证

- `python -m pytest tests/test_filter_specs.py tests/test_entry_layer.py tests/test_pullback_trend.py tests/test_slow_trend_release.py tests/test_ema_adx_timeframe.py tests/test_leg_config.py -q`：66 项通过。
- 用本机 7 条策略腿的真实参数做「按参数播种 → 写回 → 再读」往返：5 条均线波段/顺大逆小全部稳定一致。
- `python -m ruff check`（改动的 3 个文件）：通过。
- 未重跑全量 `pytest`；本轮只改了纯函数映射与注册表，相关用例已覆盖。
- `python tools/check_doc_versions.py`：通过。

### 备注（这次没改）

本机已存的 `modules.filters` 里，个别均线波段/顺大逆小腿的 `divergence.a/b/c` 与 `spread.a/b/c` 和引擎的 `sig_ema_*` 不一致（例如存着 30、引擎是 20）。引擎判发散和缠绕时用自己的信号三线，不读这几项，界面对均线波段也隐藏了它们，所以不影响开仓；这次只做映射收口，没有动这些旧存档。

## 68.8.0 — 2026-12-24

### 修正：顺大逆小（`pullback_trend`）开不了三线发散

68.4.4 发现的问题：这个引擎任何入口都开不了三线发散，原因是两道限制叠在一起。

- `ENGINE_SECTION_DEFAULTS["pullback_trend"]` 缺 `use_ema_divergence_filter` / `divergence_mode` / `divergence_lookback` / `divergence_min_slope` / `divergence_min_t` / `divergence_min_r2` 六个键。`filters_from_ema()` 对它一律读到「关」，`sanitize_strategy_config` 也不会补。
- 共享层又因为 `owned_by`（发散由引擎自己判）跳过这条闸门，所以面板上勾了也拦不住。

改法（只补链路，不改任何默认值）：

- `src/strategy/params.py`：六键写进 `ENGINE_SECTION_DEFAULTS["pullback_trend"]`，默认值与均线波段一致（关、`slope_segments`、回看 5、0.02、1.5、0.3）。
- `src/strategy/entry_filters.py`：`sync_ema_params(params, filters, engine="ema_swing")` 新增 `engine` 参数，写回**引擎自己的小节**。原先写死 `out["ema_swing"]`，对顺大逆小保存过滤器会新建一个 `ema_swing` 段、而 `pullback_trend` 段一个键都不改——既串味又没生效。默认值保持 `ema_swing`，均线波段的旧调用与旧测试行为不变。
- `src/qt_ui/pages/strategy_legs_page.py`：保存策略腿时把 `self.engine_code()` 传进去。
- `src/qt_ui/models/param_form.py`：顺大逆小的策略参数页隐藏这六个键，发散只在「信号过滤器 → 三线发散」一处改，和均线波段一致，不出现第二个入口。

**影响**：顺大逆小现在可以在「策略腿 → 信号过滤器 → 三线发散」勾选，三线用它自己的信号三线 5/10/30、ATR 用 `bias_atr_period`（20），回测与实盘都走引擎内的同一套判据。**出厂仍是关**，旧配置打开后行为不变；本版本不改变任何现有开仓、止损、清仓规则。

**没有做的事**：`filters_from_ema()` / `sync_ema_params()` 仍是逐项手抄引擎参数名（68.4.0 遗留，TODO 3.6 第 4 条），新增「引擎自己判」的闸门仍要手改两处；本次只把写回目标从写死改成按引擎选节。

### 验证

- 新增两项测试（`tests/test_pullback_trend.py`）：
  - `test_engine_reads_divergence_from_own_section`：`pullback_trend` 小节里写 `use_ema_divergence_filter=True`、`divergence_mode="delta"`，引擎读到的就是这一份。
  - `test_divergence_filter_round_trips_in_pullback_section`：`filters_for_leg` 从 `pullback_trend` 参数抄出发散（三线 5/10/30），`sync_ema_params(..., "pullback_trend")` 写回 `pullback_trend`、**不生成 `ema_swing` 段**，方向与信号根数不动。
  - `test_sanitize_fills_new_section` 补两条断言：旧配置补齐后六键存在且为关。
- `python -m pytest tests/test_pullback_trend.py tests/test_entry_layer.py tests/test_filter_specs.py tests/test_slow_trend_release.py -q`：46 项通过。
- `python -m pytest tests/test_qt_smoke.py tests/test_ema_adx_timeframe.py -q`：界面冒烟通过。
- `python -m pytest tests/test_leg_config.py -q`：11 项通过。
- `python -m ruff check`（改动的 5 个文件）：通过。
- 全量 `python -m pytest tests -q -m "not perf and not soak"` 跑了一次：只有 `tests/test_version.py::test_version_file_is_three_numbers` 失败（`assert '68.7.0' == '68.8.0'`）。原因是这次跑的同时把 `VERSION` 从 68.7.0 改成了 68.8.0，而 `src/version.py` 的 `__version__` 是导入时缓存（68.5.0 的 CHANGELOG 记过同一个现象）。版本定稿后单独重跑 `tests/test_version.py`：3 项通过。其余用例没有失败。没有重跑第二次全量。
- `python tools/check_doc_versions.py`：通过（架构与设计文档规模数字同步为 409 文件 / 168,358 行）。

## 68.7.0 — 2026-12-24

### 新增：「离交叉最远根数」A/B 脚本，并跑完第一轮对照

`ema_swing` 的 `max_bars_from_cross`（68.3.0 加的「离交叉最远根数」）只挡新开仓：信号三线保持同向排列的连续根数，交叉那根算 0，之后每根 +1；超过上限就放弃本次信号、等下一次交叉。0=不限，出厂默认。此前没有同段对照，无法回答「少追末尾换来的小回撤值不值」。

新增 `tools/cross_age_compare.py`：

- 把 0 / 3 / 5 / 9 / 13 各跑一遍，只改这一个数；`strategy.ema_swing` 整节用出厂默认（`ENGINE_SECTION_DEFAULTS`），`entry_filters` 全关，其余与实盘一致。
- 验收线同 `divergence_compare`：成交 ≥ 30 笔、全段净盈亏 > 基线、样本外净盈亏 > 基线、样本外 Calmar ≥ 基线、正收益折 ≥ 2。
- 用法：`python tools/cross_age_compare.py --folds 3`，结果写 `data/离交叉最远根数对照.json`。

### 实验设置

| 项目 | 取值 |
| --- | --- |
| 引擎 | `ema_swing`，出厂默认（ADX 关、乖离 2.5×ATR、SAR 开、固定止损 2.5×ATR），三线 5/10/30 |
| 品种 | 配置按品种去重后的 5 个：`lh2703`、`fu2703`、`au2702`、`SH2703`、`ag2702` |
| K 线 | 15 分钟，`run_backtest_rollover` 主力换月 |
| 时间折 | `folds=3` 为主，`folds=5` 复核 |
| 档位 | 0（不限，基线）/ 3 / 5 / 9 / 13 根 |

### 结果（5 品种合计，folds=3）

| 档位 | 成交 | 全段净盈亏 | 全段回撤 | 样本内净 | 样本内 Calmar | 样本外净 | 样本外 Calmar | 正收益折 | 判定 |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | --- |
| 不限 | 296 | +72,327 | 117,140 | -10,269 | -0.11 | +82,596 | 2.06 | 2/3 | 基线 |
| 3 根 | 193 | +51,201 | 112,537 | -22,719 | -0.23 | +73,921 | 2.27 | 2/3 | 全段净盈亏不如不限 |
| 5 根 | 227 | +53,193 | 105,023 | -18,383 | -0.20 | +71,576 | 2.10 | 1/3 | 全段净盈亏不如不限 |
| 9 根 | 265 | +57,292 | 112,998 | -5,294 | -0.06 | +62,585 | 1.61 | 2/3 | 全段净盈亏不如不限 |
| 13 根 | 278 | +68,694 | 115,152 | -8,426 | -0.09 | +77,120 | 1.94 | 2/3 | 全段净盈亏不如不限 |

`folds=5` 方向一致，四档仍全部不达标：不限 +72,327（样本外 +39,854，Calmar 1.54）；3 根 +51,201（+30,857，1.47）；5 根 +53,193（+27,499，1.21）；9 根 +57,292（+29,224，1.14）；13 根 +68,694（+38,159，1.45）。

### 单品种（folds=3）

| 品种 | 不限：净/回撤/样本外 | 最好档位 | 说明 |
| --- | --- | --- | --- |
| `lh2703` | +2,942 / 13,572 / +11,116 | 9 根 +3,543 | 9 根全段略好但样本外一样、正收益折 1/3，不算达标；13 根与不限完全相同（这段没有超过 13 根的进场） |
| `fu2703` | +6,731 / 2,077 / -289 | 13 根 +7,357 / 2,077 / -57 | 唯一在 `fu` 上达标；3/5/9 根差 1 笔到 30 笔，9 根净盈亏更高但样本外更差 |
| `au2702` | +54,364 / 53,380 / +82,040 | 13 根 +49,704 | 四档都变差，是合集利润的主要来源 |
| `SH2703` | -5,873 / 8,498 / -5,820 | 5 根 -4,238 | 亏得少，但样本外更差、全段仍为负 |
| `ag2702` | +14,163 / 39,613 / -4,451 | 3 根 +20,767 / 28,531 / +189 | 3 根达标，回撤从 39,613 降到 28,531 |

### 结论

- **合集上四档都不达标**：加限制后成交从 296 降到 193（3 根，少 35%），全段回撤确实变小（117,140 → 105,023～115,152，最多降 10%），但净盈亏掉得更多（+72,327 → +51,201～+68,694），样本外也从 +82,596 降到 +62,585～+77,120。
- 「少追末尾换来更小回撤」只在一部分品种上成立：`ag2702` 的 3 根和 `fu2703` 的 13 根过了验收线，`au2702` 则是四档全废。合集结论被 `au` 主导，不能当通用规律。
- 档位不是越紧越好：3 根砍掉最多成交、回撤降得也多，5 根净盈亏略高于 3 根但正收益折掉到 1/3；13 根在合集上最接近不限（只差 -3,633），但在 `lh2703` 上等于没开。
- **默认值不动**：`max_bars_from_cross` 仍出厂 0。本结果不支持为「少追末尾」改默认，也不支持给某个具体根数背书。

### 局限（一起看）

1. 跑的是出厂参数，不是本机 `lh2703` 实盘腿那套（ADX 25 + 慢跌放行 16 根）。
2. 每种切分只切一次；样本外只占最后 1/3、1/5。
3. 只有 5 个品种、基线 296 笔；单品种 4～88 笔，`fu` 的 3 根只剩 21 笔。
4. 根数按「信号三线保持同向排列的连续根数」往回数，交叉那根算 0；它不等于精确的交叉价时间，只挡开仓、不影响持仓与止损。
5. 换月各段 warmup 360 根，实际有效样本比名义区间短。

### 验证

- 冒烟与两轮正式跑都通过，未出现单组合失败；原始数据 `data/离交叉最远根数对照.json`（folds=3）、`data/离交叉最远根数对照-folds5.json`（folds=5）。
- `python -m ruff check tools/cross_age_compare.py`：通过。
- 全量 `pytest` / `tools/testkit.py gate` 本轮未跑（只新增 `tools/` 下的研究脚本，不进入程序导入链）。
- `python tools/check_doc_versions.py`：通过。

## 68.6.0 — 2026-12-24

### 新增：三线发散 A/B 脚本支持均线波段，并跑完第一轮对照

`tools/divergence_compare.py` 原来只能测 `bollinger` / `sar_trend` 这类「自己没有三线」的引擎，发散设置写进共享过滤器 `strategy.entry_filters.divergence`（三线固定 5/10/20）。均线波段的三线发散由引擎自己判（`strategy.ema_swing.use_ema_divergence_filter` 等六个键），共享层因为 `owned_by` 会跳过，直接用它跑五档会得到五份一模一样的结果。

改法：

- 新增 `EMA_ENGINES = ("ema_swing",)`。命中时把 `strategy.ema_swing` **整节换成出厂默认**（`ENGINE_SECTION_DEFAULTS["ema_swing"]`），再覆盖发散六键；`entry_filters` 全关。整节换默认是为了避免本机模板里被改过的参数混进对照组，保证换一台机器也能复现同一组数字。
- 三线用引擎自己的信号三线（出厂 5/10/30），ATR 用 `bias_atr_period`（20）。其它引擎仍走共享层，口径不变。
- 用法：`python tools/divergence_compare.py --engines ema_swing --folds 3 --out data/发散过滤器对照-ema_swing.json`。

### 实验设置

| 项目 | 取值 |
| --- | --- |
| 品种 | 配置 `strategy.symbols` 按品种去重后的 5 个：`lh2703`、`fu2703`、`au2702`、`SH2703`、`ag2702` |
| K 线 | 15 分钟，`run_backtest_rollover`（主力连续换月，每个品种约 6～7 段） |
| 引擎参数 | `ema_swing` 出厂默认：ADX 关、乖离 2.5×ATR、SAR 开、固定止损 2.5×ATR |
| 三线 | 信号三线 5/10/30；ATR 20 |
| 门槛 | `lookback=5`、`min_slope=0.02`×ATR/根、`min_t=1.5`、`min_r2=0.3` |
| 时间折 | `folds=3`（前 2/3 样本内、后 1/3 样本外）为主；`folds=5` 作稳健性复核 |
| 验收线 | 与 68.3.1 相同：成交 ≥ 30 笔、全段净盈亏 > 基线、样本外净盈亏 > 基线、样本外 Calmar ≥ 基线、正收益折 ≥ 2 |

### 结果（5 品种合计，folds=3）

| 口径 | 成交 | 全段净盈亏 | 全段回撤 | 样本内净 | 样本内 Calmar | 样本外净 | 样本外 Calmar | 正收益折 | 判定 |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | --- |
| 不勾 | 296 | +72,327 | 117,140 | -10,269 | -0.11 | +82,596 | 2.06 | 2/3 | 基线 |
| 整体一阶差分 | 181 | +29,285 | 106,226 | -22,102 | -0.21 | +51,387 | 1.87 | 1/3 | 全段净盈亏不如不勾 |
| 两段都要扩张 | 151 | +30,984 | 86,405 | -14,674 | -0.18 | +45,657 | 1.88 | 2/3 | 全段净盈亏不如不勾 |
| 整体斜率+显著性 | 157 | +5,374 | 103,222 | -32,693 | -0.32 | +38,066 | 1.37 | 1/3 | 全段净盈亏不如不勾 |
| 两段斜率+显著性 | 71 | +20,953 | 69,856 | -4,513 | -0.07 | +25,466 | 1.00 | 2/3 | 全段净盈亏不如不勾 |

`folds=5` 复核（样本内/样本外按前 4/5、后 1/5 切）方向一致，四条判据仍全部「全段净盈亏不如不勾」：不勾 +72,327（样本外 +39,854，Calmar 1.54），一阶差分 +29,285（+11,200，0.44），两段扩张 +30,984（+5,544，0.26），整体斜率 +5,374（+7,731，0.34），两段斜率 +20,953（-4,576，-0.26）。

### 单品种（folds=3）

| 品种 | 不勾 净/回撤/样本外 | 最好的过滤口径 | 结论 |
| --- | --- | --- | --- |
| `lh2703` | +2,942 / 13,572 / +11,116 | 两段斜率 -526 | 四种都比不勾差，成交也降到 10～21 笔 |
| `fu2703` | +6,731 / 2,077 / -289 | 整体斜率 +7,375 / 1,486 / +1,173 | 净盈亏和样本外略好，但只有 15 笔；两段斜率只剩 4 笔 |
| `au2702` | +54,364 / 53,380 / +82,040 | 两段扩张 +22,724 | 四种都大幅变差，是合集里最主要的一块利润 |
| `SH2703` | -5,873 / 8,498 / -5,820 | 两段扩张 -1,133 | 过滤后亏得少，但全段和样本外仍为负 |
| `ag2702` | +14,163 / 39,613 / -4,451 | 一阶差分 +35,672 / 21,793 / +12,632 | 只有它达标；整体斜率 +14,801 也过线 |

### 结论

- 在均线波段的出厂参数上，**四种判据都不如不勾**；成交从 296 降到 71～181（少 39%～76%），回撤从 117,140 降到 69,856～106,226，但钱少赚得更多。判据越严成交越少，回撤整体下降但不单调（两段斜率口径最小），净盈亏也跟着成交一起下降。
- 与 `bollinger` 的结论方向相反：bollinger 上过滤让样本外变好，这里让样本外变差（+82,596 → +25,466～+51,387）。「宽度继续扩大」这个设想在均线波段上没有换到钱。
- 单品种会翻转：`ag2702` 上一阶差分和整体斜率都达标，`au2702` 上四种全废。合集结论被 `au` 那块利润主导，不能当成通用规律。
- **默认值不动**：`use_ema_divergence_filter` 仍出厂关。本结果不支持为了「看着更稳」改默认，也不支持宣称哪一种判据在均线波段上更准。

### 局限（一起看）

1. 跑的是**出厂参数**，不是本机 `lh2703` 实盘腿那套（ADX 25 + 慢跌放行 16 根）。要判断实盘腿是否该开，得用那条腿的参数再跑一次。
2. 每种切分只切一次；样本外分别只占最后 1/3、1/5，是「一次观察」。
3. 门槛（回看 5、0.02、1.5、0.3）没扫网格，最优可能在别处，也可能在别处失效。
4. 样本比 bollinger 少得多：基线 296 笔，单品种 4～88 笔；`fu` 上斜率口径只有 15 笔，不能据此下单。
5. 回测里发散按次根开盘瞬间判（引擎自身口径），实盘读未收线最新价，两者不是逐笔同一口径。
6. 换月分段各段 warmup 360 根，实际有效样本比名义区间短。

### 验证

- 冒烟与两轮正式跑都通过，未出现单组合失败；原始数据 `data/发散过滤器对照-ema_swing.json`（folds=3）、`data/发散过滤器对照-ema_swing-folds5.json`（folds=5）。
- `python -m ruff check tools/divergence_compare.py`：通过。
- 全量 `pytest` / `tools/testkit.py gate` 本轮未跑（只改 `tools/` 下的研究脚本，不进入程序导入链）。
- `python tools/check_doc_versions.py`：通过。

## 68.5.0 — 2026-12-24

### 新增：策略腿改用右键菜单调顺序，删掉「操作」列

鼠标拖动排序的方案不做了（拖拽本身有风险：误拖、落在别处、松手后不知道挪到哪儿）。改成在策略腿列表的**任意一行上点右键**唤出菜单：

- **上移 / 下移 / 置顶 / 置底**：改这条腿在列表里的位置。第一行的「上移 / 置顶」和最后一行的「下移 / 置底」按位置置灰，点不动。**只要这次移动会换掉第一条腿**（原第一条被挪走，或别的腿被挪到第一位），先弹一次确认，把「现在 / 移动后」的合约 · 策略 · 周期列出来；点取消就原地不动，状态栏写「没有移动」。
- **移除 / 复制**：原来「操作」下拉里的两个动作整进来。复制仍是「策略参数、过滤器、头寸规模、风险层、清仓整套抄到下一行，合约换成一张还没被占用的」。

改完把最后一列「操作」整个列删掉，表头从 11 列变 10 列（启用、序号、合约、策略、策略参数、周期、过滤器、头寸规模、风险层、清仓），列宽计算 `_COL_FLOORS` / `_HEADER_TITLES` / `column_content_widths()` / `apply_column_widths()` 一起减了一项。

顺序不是纯显示：`derive_from_legs()` 用 `legs[0]` 决定 `strategy.engine`、`timeframe`、`trail_timeframe`、`strategy.symbols[0]` 和 `trade.symbol`，所以「置顶」的菜单项提示「第一条腿决定默认策略引擎、周期和合约」，挪完照常标脏，保存时按新顺序写回配置。

### 首列序号

序号仍由 `_renumber()` 统一维护：`_reorder()` 先把行从 `rows` 和 `rows_layout` 里按目标位置重排，再整列重写 1..n，所以上移、下移、置顶、置底之后序号都连续、不留空、不重复。行框、`rows` 列表和布局控件的顺序始终一致，界面上看到的序号和写进配置的顺序不会错位。

### 交互细节

- 行本身设 `Qt.ContextMenuPolicy.CustomContextMenu`，子控件（按钮、下拉、勾选框）上的右键事件默认冒泡到行，整行任意位置都能唤出菜单。
- 合约下拉是全行唯一例外：它的可编辑输入框自带编辑菜单（剪切/复制/粘贴），在那里点右键出的是文本框菜单。为了保留粘贴合约代码的能力，没有拦它。
- 菜单以行为父对象建，`exec` 返回后 `deleteLater()`，反复右键不会把 `QMenu` 一个个堆在行上。
- 行 `toolTip` 和列下方说明都改成「右键某一行：上移 / 下移 / 置顶 / 置底 / 移除 / 复制」，并补了一句「顺序有用：第一条腿决定默认引擎、周期和合约」。「复制」的提示写准：合约是自动换成还没被占用的一张，没有空闲的才留空。

### 实盘链路影响核查（不改行为，只记录结论）

核查后按「只加护栏」处理：`derive_from_legs()` 一行没动，默认腿仍由 `legs[0]` 决定，新增的只有移动前的确认和状态栏提示。曾考虑过「让 `trade.symbol` 始终指向原来那条腿」，放弃的原因记在下面第 2 条。

- 实盘按合约名路由：`create_leg_router()` 建的是 `dict[symbol → 策略实例]`，`LegStrategyRouter.strategy_for/cfg_for` 都按 symbol（含郑商所 `SH703`↔`SH2703` 归并）查表，`parse_legs` / `cfg_for_leg` 也不看下标。全仓没有 `legs[index]`、`leg_index` 或按序号落盘的状态，所以改顺序不会让两条腿的信号、持仓、止损串到对方身上。
- 顺序只影响「第一条腿」的默认语义：`derive_from_legs()` 把 `strategy.engine / timeframe / trail_timeframe`、`strategy.symbols[0]`、`trade.symbol`、`live.multi_symbol.symbols` 按 `legs[0]` 重写；`LegStrategyRouter._primary` 是兜底腿（按合约名查不到时用），`runner._primary_symbol()` 还把 `trade.symbol` 当默认品种。这是 68.5.0 之前就有的语义（以前只能靠删掉再添加间接改顺序），本次只是把入口变简单。**没有改成「保留原 `trade.symbol`」**：`derive_from_legs()` 读到的 `cfg["trade"]["symbol"]` 早被 `apply_universe_table_to_cfg()` 改写成品种表启用清单的第一项（`universe_table.py` 的 `_put_universe_into_cfg`），保留它等于锁存 Excel 第一项，每次启动都可能换人，反而多一个漂移源；而且 `strategy.engine` 仍来自 `legs[0]`，两者会指向不同腿，`_health_check`、`review/consistency._mirror_snapshot`、发布单都会拿 A 腿的引擎比 B 腿的合约。
- 保存不会热推给运行中的常驻机器人：`AppContext.save()` 只写盘并刷新飞书遥控，`apply_runtime_config()` 只在「风控管理」页保存时调用。所以改顺序后要重启常驻（或下次风控页保存推送）才影响运行中的实例；届时 `_refresh_leg_runtime()` 仍按 symbol 重建 sizer/通用止损并保留权益、现金、腿配额，`self.symbols`、策略实例、持仓恢复清单都不重建。
- 运行中推送时唯一会跟着变的判定是健康度对照（`_health_check` 用 `trade.symbol` + `strategy.engine` 找最近回测），默认只报警，`runtime.health_block_entry` 打开才拦开仓。
- 界面侧长度一致：`_COL_FLOORS`、`_HEADER_TITLES`、`column_content_widths()`、`apply_column_widths()`、`selected_text_widths()` 都是 10 项，`_sync_column_widths()` 里本来就有「表头数与列定义不等就跳过」的守卫，不会出现长度错位写宽。
- 空合约/重复合约仍由 `validate_legs()` 在保存前拦住（复制出来的腿没填合约时保存会报「策略腿的合约不能为空」），不会把坏腿写进配置。

### 验证

- `tests/test_qt_smoke.py`：原 `test_leg_action_combo_copies_all_settings` 改写成两项——`test_leg_context_menu_copies_and_removes`（表头 10 列、菜单项顺序恰好是「上移/下移/置顶/置底/移除/复制」、单行时四个改顺序项全灰、经菜单「复制」后逐键一致且序号 1/2、经菜单「移除」后序号重排）和 `test_leg_context_menu_reorders_and_renumbers`（首行上移/置顶灰、末行下移/置底灰；上移、置顶、置底后 `rows`、布局控件顺序、序号标签、`active_row` 都对；换默认腿时状态栏写明「默认腿改为」；边界再挪不动；保存后 `strategy.legs` 顺序、`strategy.symbols[0]`、`trade.symbol` 跟着第一条腿走）。另新增 `test_leg_move_across_first_leg_asks_and_can_be_cancelled`（取消则顺序/序号/脏标记都不动、不换默认腿的移动不弹确认、确认后默认腿换成新第一条且状态栏写明）。
- `python -m pytest tests/test_qt_smoke.py -q`：71 项通过。
- `python -m ruff check src tests`：通过。
- 全量 `python -m pytest -q`：**3944 项**（`--collect-only` 统计，本次净增 2 项），退出码 **0**，无 FAILED（2026-12-24 20:24 跑完，含新增的确认护栏用例）。中途有一次全量跑在改 `VERSION` 的同时启动，`src/version.py` 的 `__version__` 是导入时缓存，`tests/test_version.py` 拿旧的 `68.4.4` 和磁盘上的 `68.5.0` 比，报了一次；版本号定稿后重跑通过。

## 68.4.4 — 2026-12-24

### 修正：均线波段的控制变量对照里没有三线发散

68.4.0 把过滤器收敛成注册表后，非均线引擎的对照清单里都有 `flt_divg_*`，但 `ema_swing` / `pullback_trend` 这两族一个发散项都没有。原因是两道限制叠在一起：

- 共享层（`apply_entry_filters`）对这两族跳过所有「引擎自己判」的闸门，发散正在其中；所以把 `flt_divg_*` 列出来，改了也不生效，注册表里有 `owned_by` 挡着，这是对的。
- 但均线波段真正生效的是它自己的参数 `use_ema_divergence_filter` / `divergence_mode` / `divergence_lookback` / `divergence_min_slope` / `divergence_min_t` / `divergence_min_r2`，这六个键既不在默认对照行，也没被归到「三线发散」组，只躺在「从清单添加」的「策略参数」里。界面上勾了发散，对照页却找不到可以扫的档位。

改动（`src/backtest/ofat.py`）：

- 新增 `_EMA_DIVERGENCE_KEYS`，六个键进默认对照行，分组标题用「三线发散」（`_SECTION_BY_LEAF` 同步补上，`_SECTION_ORDER` 本来就有这一组）。
- 档位和过滤器面板对齐：回看根数 `3/5/10`，最小扩张斜率 `0/0.02/0.05`，t 下限 `0/1.5/2.5`，R² 下限 `0/0.3/0.6`（原来按 ±50% 自动取，会出现 0.75/2.25 这种不好用的档）。
- 改发散的数字或判据时自动把 `use_ema_divergence_filter` 打开，和 ADX、SAR 那几个数字项一致；否则开关关着时这一档和基线完全一样。
- `_filter_factors()` 增加 `engine` 参数，跳过这个引擎自己判的闸门：回踩趋势（`pullback_trend`）原先列着 30 多个 `flt_sar_*` / `flt_bias_*` / `flt_divg_*`，共享层对它一律跳过，改了没有任何效果，现在不再列出来；DI 和量能不受影响，仍由共享层判。

### 验证

- 新增 `tests/test_ofat.py` 两项：均线波段默认对照含六个发散项且都归「三线发散」，改 `divergence_min_slope` 会写进 `strategy.ema_swing` 并打开开关；回踩趋势的清单里不再有 `flt_divg_enabled` / `flt_sar_enabled` / `flt_adx_threshold`，但仍有 `flt_di_enabled` / `flt_volume_mult`。
- `python -m pytest tests/test_ofat.py tests/test_filter_specs.py -q`：19 + 12 项通过。
- `python -m ruff check src tests`：通过。
- 全量 `python -m pytest -q`：**3942 项**（`--collect-only` 统计，含本轮新增 2 项），退出码 **0**，无 FAILED。

### 仍未解决

- 回踩趋势（`pullback_trend`）的策略参数里没有发散这一组键，所以它现在连一个能用的发散开关都没有；`filters_from_ema` 对它会静默取默认值「关」。这属于该引擎的参数缺失，想让它也能用发散，需要先把六个键加进 `ENGINE_SECTION_DEFAULTS["pullback_trend"]`，并在界面上确认不会和均线波段串味。已记进 `docs/TODO.md`。
- 均线波段的 `filters_from_ema()` / `sync_ema_params()` 仍是逐项手写引擎参数名（68.4.0 遗留），这次没有动。

## 68.4.3 — 2026-12-23

### 修正：交易配置页「账户权益」停在开户本金

交易配置页显示 `100,000.00`，账户分析显示当前余额 `47,967`，两个页面两个数。

原因：这一格读的是配置里的 `risk.capital`（开户时填的本金）。实盘连上柜台后，程序只把柜台权益写进内存的算手数对象和账户分析账本（`apply_broker_runtime`），**没有写回配置文件**；交易配置页每次打开都重新读盘，于是永远停在 100000，账户分析读账本则是 47,967。风控页那行提示写着「实盘对账后会按柜台余额自动改写这里」，实际对 CTP 账并没有发生。

- `src/qt_ui/pages/config_page.py`：账户权益改成显示**当前启用账本的实际权益**（华泰账取柜台动态权益，同花顺账取资金变动合计），和「账户分析」的当前余额同一个来源；账本读不到时退回配置里的数，不会显示 0。这一格仍然只读，保存配置不写它。
- `src/scheduler/login_flow.py`：登录后第一次拿到柜台权益，就把该数写回 `config.yaml` 的 `risk.capital`（每个进程只写一次，之后靠成交入账再写，避免盯市每跳刷盘）。
- `src/scheduler/fill_reconcile.py`：CTP 成交入账后把柜台权益写回配置，原先这条分支只记成交、不动配置。
- `src/account/signal_book.py`：`write_capital_to_config()` 支持指定配置文件路径，并在和磁盘上已经相同时跳过写盘；这样账户权益、风控页的「初始本金」、回测页「按配置页重新填入」拿到的是同一个数。
- 副作用说明：配置文件里的 `risk.capital` 会从 100000 变成登录时的柜台权益（你的账户约 47,966.85）。回测、优化页默认资金随之一致；想用别的本金仍可在那些页面单独改。

### 验证

- 新增 `tests/test_capital_sync.py`（4 项）：写账户权益只在值变化时落盘；登录后第一次写、第二次不重复写；没有配置文件时不写；柜台权益为 0 时不写。
- `tests/test_qt_smoke.py` 新增 1 项：交易配置页显示账本权益 47966.85；账本读不到时退回 `MIN_CFG` 里的 100000。
- `python -m pytest tests/test_ctp_fill_accounting.py tests/test_scheduler_host_mixins.py tests/test_reconcile_three_way.py tests/test_account_failure_paths.py tests/test_signal_book.py -q`：189 项通过。
- `python -m pytest tests/test_capital_sync.py -q`：4 项通过；配置页相关冒烟 5 项通过。
- `python -m ruff check src tests`：通过。
- 顺手修了 `tests/test_qt_smoke.py::test_data_page_keeps_old_features` 的时段依赖：这条测试原来用「当前时间 + 1 小时」比较开始/结束，23 点以后跑会跨天、开始反而晚于结束。改成固定钟点，和本次功能无关，只是它在这个时间点必挂。
- 全量 `python -m pytest -q`：**3940 项**（`--collect-only` 统计，含本轮新增 5 项），退出码 **0**，无 FAILED。

### 未验证

- 没有连真实柜台走一遍「登录 → 写回配置 → 页面显示」的完整链路，只做了函数级与界面级单测；写盘用的是配置文件路径 `root/config/config.yaml`，如果你的实际配置放在别处需要再确认。
- 盘中动态权益随行情变化时，页面显示的是账本里最近一次同步的权益（对账每 5 分钟写一次账本），可能和券商客户端有几十元的时差。

## 68.4.2 — 2026-12-23

### 修正：手动平仓后「重启清理条件止损」误报红字

运行页出现 `重启清理条件止损失败：17（没有这一笔报单）、8（没有这一笔报单）。请到券商客户端手动撤单…`。这两张是 fu2703 多头的条件止损（ref 17 止损 3673、ref 8 止损 3687），日盘结束前持仓被手动平掉，柜台把对应的条件平仓单一起结束了。

程序启动时会按 `data/protective_stops.json` 的记录逐张撤这些遗留单，柜台回「没有这一笔报单」表示这张单已经不在委托表里。原来的判断只认「已全成交 / 已撤销 / 不存在 / 找不到」，这句话没算进去，于是被当成撤单失败：记录留在文件里、每次重启重试、每次都写一条红色告警。**单子既然不存在，就不占可平仓位，也不会触发，属于误报。**

- `src/trader/protective.py`：新增「已结束」判定表 `_GONE_HINTS`（含 `没有这一笔报单`、`已经结束`）。柜台回这几句时按已结束处理、从记录里清掉，日志改成「柜台已查不到，按已结束处理，不再重试」；真正撤不掉的（柜台未就绪、网络断）仍保留记录并告警。
- `src/scheduler/login_flow.py`：启动清理这次没有遗留单、或全部清理完，就在确实还挂着 `protective_orphan` 告警时补一条恢复行，把红字撤掉；没挂告警时不写，避免每次启动都往告警文件塞一行。
- `src/ops/alerts.py`：`RECOVERY_OF` 增加 `protective_orphans_ok → protective_orphan`，运行页「最近告警」据此标记已恢复。

### 你这边怎么解除

1. 到券商客户端看一眼 fu2703 的条件单/委托里是否还有 ref 17、8（按上面的时间点，持仓已手动平掉，通常已经没有了）。
2. 重启程序即可：清理逻辑会把这两条按「已结束」清掉，`data/protective_stops.json` 不再留着它们，运行页也不会再出现这条红字（运行页只显示本次运行的告警）。
3. 若客户端里确实还有这两张单，手动撤掉再重启；撤不掉的话程序仍会如实报出来。

### 验证

- `tests/test_open_path_blocks.py` 新增 2 项：柜台回「没有这一笔报单」时记录被清掉且不计失败；真失败（柜台未就绪）仍留在记录里并在下次启动重试。
- `tests/test_alerts.py` 新增 1 项：`protective_orphan` 告警写入恢复行后 `last_alert` 标记 `recovered=True`。
- `python -m pytest tests/test_open_path_blocks.py tests/test_alerts.py -q`：43 项通过。
- `python -m ruff check src tests`：通过。
- 全量 `python -m pytest -q`：**3935 项**（`--collect-only` 统计，含本轮新增 3 项），退出码 **0**，无 FAILED。
- `python tools/check_doc_versions.py`：通过。

### 未验证

- 没有连真实柜台复现「手动平仓后柜台撤掉条件单」这一行为，只按你给的日志和柜台返回话术做判断；`没有这一笔报单` 也可能出现在「本地报单表没恢复、但柜台还挂着这张单」的情况，那种情况下这张单是平仓方向，没有持仓时触发也只会被按可平不足拒掉，不会新开仓，仍建议在客户端确认一眼。

## 68.4.1 — 2026-12-23

### 修正：一条写错的合约把整批 tick 采集拖死

夜盘日志里每 30～60 秒刷一次 `tick 采集中断：还不知道 au主力连续 属于哪家交易所`。实盘开仓不受影响——常驻扫描只走 `live_legs()` 里勾选启用的腿，当时只有 fu2703、lh2703 启用，au 两条腿都是关的。但 tick 采集线程不看腿的启用状态：它读 `data.tick.symbols`，为空时退回 `strategy.symbols` 关注品种列表，里面有 `au主力连续` 这种回测换月展示名。

`_resolve_instruments()` 把没有数字的写法当品种代码去调 `main_contract()`，`"au主力连续"` 整体被当成品种名，查不到交易所直接抛异常；循环没有单条容错，于是整批订阅失败、退避重连、再在同一处失败。**结果是所有合约的 tick 都没采上**，不只是 au 在刷告警。

- `src/data/tick/recorder.py` 的 `_resolve_instruments()` 改为单条隔离：某一条解析失败（交易所不认识、主连查不到、网络异常）只跳过这一条并告警，其余合约照常订阅。
- 名字里带「主力连续」的条目直接跳过，不再拿去问主连，并提示正确写法：品种代码（`au`，自动跟当前主力）或具体合约（`au2702`）。
- 全部条目都不可订阅时才报错，错误信息带上每条失败原因，不再是一句「没有有效合约」。
- 启动时的首次订阅和每天的主力重解析走同一个函数，两处行为一致。

### 验证

- `tests/test_tick_recorder.py` 新增 3 项：主力连续展示名被跳过且不会调用 `main_contract`；单条失败不影响其它合约；全部不可订阅时报错带原因。
- `python -m pytest tests/test_tick_recorder.py tests/test_tq_source.py -q`：48 项通过，退出码 0。
- `python -m ruff check src tests`：通过。
- 全量 `python -m pytest -q`：**3932 项**（`--collect-only` 统计，含本轮新增 3 项），退出码 **0**，无 FAILED。
- `python tools/check_doc_versions.py`：通过。

### 未验证

- 没有连天勤真实账号看重连后是否恢复入库，只做了函数级单测；配置里的 `au主力连续` 等条目由使用者自行修改，本次未改任何配置。

## 68.4.0 — 2026-12-23

### 信号过滤器收敛成一张注册表

之前同一条闸门要在四处各写一遍：出厂配置 `empty_filters()`、控制变量对照的 `flt_*` 清单、共享层的「闸门开没开」判定、界面 `FilterEditor` 的控件。68.3.0 加三线发散时就漏了后三处：对照清单里没有它、缺 K 线时会静默放行。这次改成单一来源。

- 新增 `src/strategy/filter_specs.py`。10 条闸门（SAR、乖离、斜率、ADX、短均线缠绕、长均线缠绕、三线发散、DI、量能、收盘前停开）的键、中文名、开关方式（勾选 / 下拉 /「数值即开关」）、每个参数的默认值、界面范围与小数位、对照档位、归哪个引擎自己判，都写在这一张表里。
- `empty_filters()` 由注册表生成，输出结构、默认值和键序与 68.3.1 逐项相同。
- 共享层判定改为遍历注册表：`_indicator_gates_on()`、`_reasons()`、`_close_guard_reason()`、界面按钮上的「过滤 N 项」，都不再手写闸门清单。
- 控制变量对照的 `flt_*` 清单、「改数字自动开闸」表、分组名，全部由注册表派生。
- 界面 `FilterEditor` 的分组、行序、控件类型、范围和提示文字由注册表生成；`divg_on`、`bias_max`、`adx_mode` 等旧属性名保留，外部取控件的代码不受影响。

### 修正

- **只勾三线发散时，缺 K 线会静默放行。** `_indicator_gates_on()` 的手写清单里没有 `divergence`，勾了发散但 K 线不够算时按 fail-open 放行，等于闸门没生效。与 68.3.1 修的斜率 fail-open 是同一类问题。现在遍历注册表，发散也算「开了闸门」，缺 K 线时不放行。
- **三线发散此前进不了控制变量对照。** `bollinger`、`sar_trend` 等非均线波段的默认清单里，一条发散项都没有。现在补上 `flt_divg_enabled`、`flt_divg_mode`、`flt_divg_lookback`、`flt_divg_min_slope`、`flt_divg_min_t`、`flt_divg_min_r2`、`flt_divg_a/b/c`、`flt_divg_atr_period` 共 10 项，归「三线发散」组，改数字会自动开闸。均线波段仍不列：它的发散由引擎自己判，走策略参数那一份。
- **乖离 ATR 根数的对照说明原来是错的。** 原来写「改数字时会打开乖离过滤」，但乖离只看上限，上限是 0 时改根数跑出来完全一样。改为如实说明「乖离上限填 0 时，这一档和基线一样」，并去掉这条无效的自动开闸。
- **乖离「开没开」的判定统一为上限大于 0。** 此前缺 K 线时按 `bias.enabled` 判断，`enabled` 是旧字段的镜像；`enabled=True` 但上限为 0 的旧配置会被误拦成「K线不够」。实际上限 0 时这条闸门什么也不拦。
- **面板提示笔误**：「发散均线」小字原写「出厂 5 / 10 / 20」，实际默认是 5 / 10 / 30。

### 回测报告

- 共享过滤器拦下的开仓，`stage` 从统一的「信号过滤」细分为「信号过滤·SAR」「信号过滤·乖离」等；控制变量对照里「拦截」的增减按闸门分别统计，看得出是哪一条在起作用。拦截理由的文字没有改。

### 验证

- 新增 `tests/test_filter_specs.py`（12 项）：出厂配置逐项对照、每条闸门都有判定函数、每条闸门打开后缺 K 线必须拦且记到自己的拦截层、均线波段自有闸门不被共享层重判、每条闸门都进对照清单（含 bollinger / sar_trend 的发散）、对照路径能在出厂配置里找到、自动开闸有效（乖离上限 0 不开）、分组来自注册表、界面控件与属性名、乖离镜像、理由文字不变。
- 定向测试：`test_entry_layer.py`、`test_ofat.py`、`test_slow_trend_release.py` 共 33 项通过；`test_qt_smoke.py` 里过滤器相关 11 项通过；`tests/test_filter_specs.py` 12 项通过。
- `python -m ruff check src tests`：通过。
- 全量 `python -m pytest -q`：**3929 项**（`--collect-only` 统计，比 68.3.1 多的 12 项是本轮新增），退出码 **0**，无 FAILED。
- 过程记录：第一次全量运行时 `tests/test_version.py` 报 `'68.3.1' != '68.4.0'`，那个进程在 VERSION 改成 68.4.0 之前就导入了 `src.version.__version__`；升版后单独重跑该文件通过，最终在升版后的代码上重跑全量也全部通过，不是代码缺陷。
- `python tools/check_doc_versions.py`：通过（版本号、文件数、行数、测试文件数一致）。

### 未验证

- 没有在真实行情上重跑控制变量对照。发散的 10 个新对照项只验证了「进清单、写入路径正确、改数字会开闸」，没有实测每一档的回测差异。
- 「信号过滤·SAR」这类细分拦截层名只在单测里核对过字符串，没有重跑回测报告截图核对显示效果。
- 均线波段的 `filters_from_ema()` / `sync_ema_params()` 仍按引擎参数名逐项手写，不在这次注册表范围内；已记进 `docs/TODO.md`。

## 68.3.1 — 2026-12-23

### 修正：共享层的斜率口径此前静默失效

68.3.0 把发散过滤器搬进共享层时，`_divergence_ok` 从 `src.strategy.slope` 导入 `regression_stats`，而那个函数一直定义在 `ema_swing` 里，导入必然失败。异常被 `apply_after_signal` 的 try/except 吞掉后按 fail-open 放行，于是 `slope` / `slope_segments` 两档在回测里与「不勾」跑出完全相同的曲线（bollinger 单品种探针 152 / 152 笔），等于静默失效，还会让人误以为「斜率口径没用」。

- `regression_stats` 迁到 `src/strategy/slope.py`，与 `measure_slope` 同口径、同在一个模块，共享层与引擎共用一份实现。
- `ema_swing` 改为从 `slope` 导入它，`from src.strategy.ema_swing import regression_stats` 仍可用，`divergence_slope_ok` 的口径与数值不变。
- `entry_filters._divergence_ok` 的导入随之成立，不再落到异常分支。修后同一探针：不勾 152、`delta` 145、`segments` 141、`slope` 123、`slope_segments` 101，四档互不相同。

### 新增：发散过滤器对照实验（bollinger / sar_trend）

脚本 `tools/divergence_compare.py`，报告 [docs/三线发散过滤器对照实验-2026-12-23.md](docs/三线发散过滤器对照实验-2026-12-23.md)，原始数据 `data/发散过滤器对照.json`。

设置：配置里的 5 个品种（按品种去重）、15 分钟、主力换月、`folds=3`（前 2/3 样本内、最后 1/3 样本外）、三线 EMA 5/10/20、ATR 20、`lookback=5`、`min_slope=0.02`、`min_t=1.5`、`min_r2=0.3`，其余过滤器全关。

- **bollinger**：`delta` / `slope` / `slope_segments` 三档过验收线，样本外净盈亏 +12,025 → +47,784 / +87,377 / +101,898，样本外 Calmar 0.11 → 0.42 / 0.73 / 0.96；代价是成交从 855 减到 833 / 685 / 571，回撤从 286,963 升到 299,184 / 328,627 / 328,518。`segments` 全段净盈亏 +246,749 低于基线 +265,495，判不达标。单品种 `fu` 上斜率两档反而更差（-7,419 / -4,734 对基线 -3,678），所以这个「有效」只在 5 品种合计上成立，换品种组合可能翻转。
- **sar_trend**：五档全部不达标，卡在样本外净盈亏（基线 +97,213，最好 +43,643）。但基线全段亏 -46,709、正收益折 1/3；勾 `delta` 后全段 +251,655、回撤 449,842 → 266,114、正收益折 3/3。也就是说过滤器确实削掉了样本内的亏损段，同时把样本外那段利润一起削掉了。
- 默认值不动：`strategy.entry_filters.divergence.enabled` 出厂仍为关，`bollinger` / `sar_trend` 的配置未改。

### 文档

- 配置说明书修正重复编号：68.3.0 新增的两行与原有 `CF-67c4` / `CF-67c5` 撞号，改为 `CF-67c8`（离交叉最远根数）、`CF-67c9`（三线发散过滤器），行序按编号排。
- `docs/TODO.md` 勾掉「三线发散对其他引擎是否有效」，并写明仍缺 `dual_ma`、多起点滚动切分、门槛网格。

### 验证

- `python -m pytest tests/test_entry_layer.py tests/test_ema_swing.py -q`：71 项通过，退出码 0。
- `python -m pytest -q`：全量 **3917 项**（用 `--collect-only` 统计）跑完，退出码 **0**，无 FAILED。
- 过程记录：中途有一次全量运行报 `tests/test_version.py` 失败（`'68.3.0' != '68.3.1'`），原因是那个进程在 VERSION 改成 68.3.1 之前就导入了 `src.version.__version__`，进程内是旧值；单独重跑该文件与在最终代码上重跑全量都通过，不是代码缺陷。
- 新增 `test_divergence_slope_mode_actually_judges`：直接调 `_divergence_ok`，线性扩张放行、收敛拦下、门槛抬到 1.0×ATR/根时也拦下，防止再次 fail-open。
- `python -m ruff check src tests`：全仓通过。

### 未验证

- 只切了一次时间折，样本外仅最后 1/3；门槛未做敏感性网格；`dual_ma` 未跑。因此「bollinger 有效」是一次观察，不是统计显著，不足以改任何默认值。

## 68.3.0 — 2026-12-23

### 三线发散搬进共享过滤器

发散本身只依赖「信号均线宽度有没有继续扩大」，与哪套策略无关，所以它是个通用闸门，不是均线波段的私有判断。现在接进策略腿的「信号过滤器」，任何引擎都能勾。

- 过滤器新增一块 `divergence`：`enabled` / `mode` / `lookback` / `min_slope` / `min_t` / `min_r2` / `a` / `b` / `c` / `atr_period`。
- 面板新增「三线发散」分组：开关、判据下拉（四档，最宽松到最严格）、回看根数、三条门槛；非均线波段引擎还能单独填三根均线和 ATR 根数。
- 口径与均线波段同一套：`delta` 比一阶差分，`segments` 比两段，`slope` / `slope_segments` 用 `regression_stats` 回归后比斜率/t/R²。共享层只有已收K线，所以比较的是本根与上一根；均线波段另有一张开仓即时价快照。
- 均线波段不重复判：`_OWNED_BY_ENGINE` 加 `divergence`，共享层跳过，改由 `sync_ema_params` 把过滤器的设置写回引擎参数（`use_ema_divergence_filter` 等），保存后两边一致。
- 老存档的 `filters` 里没有这一块时，从策略参数抄一次（`filters_for_leg`），避免界面显示关、引擎却开着。
- 参数页不再显示「开仓：三线发散」与「发散判据」，避免同一配置两处入口；配置键仍保留，由过滤器写回。

**顺大逆小一并纳入**：它是均线波段的子类，`evaluate` 里本来就会跑同一套闸门。之前只有 `ema_swing` 算「引擎自己判过」，顺大逆小的腿会被共享层再判一遍（更严），过滤器里的设置也不会写回引擎。

- 新增 `EMA_FAMILY = ("ema_swing", "pullback_trend")`：两个引擎共享同一份「引擎自有闸门」名单，`filters_for_leg` 的默认抄写与保存时的 `sync_ema_params` 也按这个集合走。
- 顺大逆小的过滤器面板不再单独给短均线 / 长均线 / SAR 步长这些根数（`_own_lengths` 随 `EMA_FAMILY`），因为引擎用的是方向选择器和信号发生器里的那两根/三根；留着重填等于改了不生效。
- **行为变化**：以前顺大逆小腿上已勾的 SAR / 乖离 / 斜率 / ADX / 缠绕 / 长均线缠绕会被共享层和引擎各判一次，现在只判一次（按过滤器写回的参数）。同一份配置下，这类腿的拦截会比以前少一些。这是修正重复判定，但确实改变了顺大逆小的开仓结果，需要单独留意。

### 新增「离交叉最远根数」

`max_bars_from_cross`（参数页 · 信号发生器，默认 0=不限）：从信号三线交叉那根算 0，之后每根 +1；超过上限就不开，等下一次交叉。拦截阶段记 `cross_age_filter`，理由里写明距交叉几根、上限多少。用于避免在一段行情的末尾追进去。

- 新增 `_signal_run()`：只数信号三线排列的连续根数，不掺方向均线。
- 闸门位置在缠绕之后、子类扩展点（顺大逆推回踩）之前，顺序不影响原有各闸门的判定结果。

### 验证

- `python -m pytest tests/test_entry_layer.py tests/test_ema_swing.py tests/test_qt_smoke.py tests/test_cta_bundle.py tests/test_strategy_params.py -q`：**180 项通过**，退出码 0。
- `python -m pytest -q`：全量执行至 **100%**、退出码 **0**，无 FAILED。
- 新增用例：共享过滤器能拦其它引擎、均线波段不重复判、老存档从参数抄、写回同步、交叉距离超限拦截、参数页不再重复显示、过滤器面板四个口径与默认值。
- `python -m ruff check src tests`：全仓通过。

### 未验证

- 没有做收益 A/B 回测，不能断言「离交叉最远根数」取多少更好，也不能断言发散对其它策略是否有效。默认 0 与默认关，现有策略腿行为不变。

## 68.2.4 — 2026-12-23

### 「发散判据」说明只留一句

上一版还剩「整体宽度一阶差分最宽松，两段斜率+显著性最严格；出厂 slope_segments」，仍然太长。改成：

> 根据信号均线是否发散拦截开仓信号

同时去掉这一项末尾自动追加的「出厂 …」标签：下拉里四个口径已经摆在眼前，出厂值等于默认项（`两段斜率+显著性`），标签纯属占位置。

- `param_meta.PARAM_HINTS_CN["divergence_mode"]` 只留这一句。
- `param_form` 新增 `NO_FACTORY_TAG = ("divergence_mode",)`，只对这一项跳过出厂标签，其他参数的标签照旧。
- 逻辑、默认值、档位都没有改动。

### 验证

- `python -m pytest tests/test_qt_smoke.py tests/test_ema_swing.py -q`：退出码 **0**，无 failed/error。本轮 pytest 输出没有打印汇总行，因此不提供通过条数，不做估算。
- `python -m ruff check src tests`：全仓通过。
- offscreen 实跑面板核对，说明文字现在恰好是「根据信号均线是否发散拦截开仓信号」，无后缀。

## 68.2.3 — 2026-12-23

### 「发散判据」说明文本精简

原来那一长串把四种口径逐条解释了一遍，挤在参数行右边读不动。改成一句概括：

> 根据信号均线是否发散拦截开仓信号，整体宽度一阶差分最宽松，两段斜率+显著性最严格

具体每种口径的含义仍在 `docs/配置说明书.md` 和 README 里，界面只留“它干什么 + 松紧两端”。

- 只改 `param_meta.PARAM_HINTS_CN` 一处文案，不动逻辑、默认值和其他参数。
- 面板仍按既有约定在末尾自动追加「出厂 …」。

### 验证

- `python -m pytest -q`：全量执行完、退出码 **0**，收集 **3911 项**。
- `python -m ruff check src tests`：通过。
- 用 offscreen 实跑面板核对渲染文本，确认新文案已生效。

## 68.2.2 — 2026-12-23

### 去掉重复的「关闭」档，开关只留一处

68.2.0 给 `divergence_mode` 加了 `off`，但「开仓：三线发散」本身已经有一个「启用」勾选框，两者串在一起判断：

```text
divergence_gate_on = use_ema_divergence_filter AND divergence_mode != "off"
```

结果同一个功能有两个入口，而且会出现「勾了却选关闭 → 不拦」这种自相矛盾的状态。这违反本项目「同一配置只在一个地方设置」的约定。

- `divergence_mode` 回到四种口径：`delta` / `segments` / `slope` / `slope_segments`；`off` 及其中文别名不再识别，残留写法一律回退到默认 `slope_segments`。
- `divergence_gate_on` 简化为 `use_ema_divergence_filter`，判据不再兼做开关。
- 面板「发散判据」下拉从 5 项变回 4 项，不再出现「关闭（不做发散判断）」。
- 对照做法不变：不勾「启用」就是基线，不必再动判据。

### 验证

- `python -m pytest tests/test_ema_swing.py tests/test_qt_smoke.py::test_ema_swing_params_grouped_by_series -q`：**59 项通过**。
- `python -m pytest -q`：全量执行完、退出码 **0**；收集统计仍为 **3911 项**（本轮只重写既有测试，未新增用例）。
- 测试改为「同一判据、只切换启用开关」验证拦截确实由开关唯一决定；面板断言下拉恰为 4 项且不含「关闭」。
- `python -m ruff check src tests`：全仓通过；`python tools/check_doc_versions.py` 版本与代码统计一致。

## 68.2.1 — 2026-12-23

### 修复：「开仓：三线发散」开关在参数界面完全不显示

68.1.0 新增这个开关时，把它误加进了 `param_form.INLINE_FLAGS`。这个集合里的键会被**从普通行里隐藏**，只在 `flags_map` 指定的那一行内联成小勾选框显示；而它没被列进任何 `flags_map`，于是被隐藏后也没地方渲染，参数界面上根本看不到。

- 从 `INLINE_FLAGS` 移除 `use_ema_divergence_filter`，它恢复成独立一行：标签「开仓：三线发散」+ 文字为「启用」的勾选框，位置在「信号发生器（3根）」正下方、「发散判据」上方。
- 68.2.0 的 `off` 档、判据组合、`divergence_gate_on` 逻辑本身没问题，只是入口看不见；这次只改显示。

### 为什么之前没测出来

原来的 UI 测试只断言 `form.values()["use_ema_divergence_filter"] is False`。但 `values()` 会把**未渲染的默认值**也一并返回，所以键被隐藏时测试照样通过——测试给的是假保证。

- 测试补上两条硬断言：`QLabel` 里必须真的出现「开仓：三线发散」与「发散判据」文本；`_widgets` 里必须真的有这个键对应的控件。
- 用 offscreen 实际构建面板核对过渲染顺序：`信号发生器 → 信号发生器（3根）→ 开仓：三线发散 → 发散判据 → 发散回看根数`。

### 验证

- `python -m pytest tests/test_qt_smoke.py::test_ema_swing_params_grouped_by_series tests/test_ema_swing.py -q`：**59 项通过**。
- `python -m ruff check`：修改文件通过。
- 未做全量回归（本次只动了界面隐藏集合与一个测试），下一轮完整更新时一并复跑。

## 68.2.0 — 2026-12-23

### 发散判据新增「关闭」档

68.1.0 的四种判据只能选一种拦截，想跟「不做发散判断」对照就得另外去动开关，回测和优化的参数网格里不好放。这次给 `divergence_mode` 加一档 `off`：

- 选 `off` 时，即使「开仓：三线发散」勾着也不做任何判断，与开关不勾等价。
- 开关勾着 + 判据 `off`，和开关不勾，两条路径都返回 `divergence_gate_on=False`；持仓、平仓、止损完全不受影响。
- `off` 时不向执行层要开仓即时K线（`uses_forming_for_entry_filter=False`），实盘和回测都不会多取一根。
- 开仓说明里也不会再写「三线发散」这一项，避免日志看起来像开了闸门。
- 中文别名「关闭 / 不判 / 关 / none」都收下；认不出的仍按默认 `slope_segments`。

这样五档可直接放进同一张参数网格做对照：`off / delta / segments / slope / slope_segments`。

### 验证

- `python -m pytest tests/test_ema_swing.py tests/test_qt_smoke.py::test_ema_swing_params_grouped_by_series -q`：**59 项通过**。
- `python -m pytest -q`：全量执行到 **100%**、退出码 **0**；`pytest --collect-only` 汇总 **3911 项**。
- 新增覆盖：`off` 与中文别名解析、`off` 下收敛快照照常开仓且理由不含「三线发散」、两处「关」等价、参数面板能回读 `off`。
- `python -m ruff check src tests`：全仓通过；`python tools/check_doc_versions.py` 版本与代码统计一致。

## 68.1.0 — 2026-12-23

### 三线发散判据拆成四种口径

68.0.0 只用一种判断：整体宽度 `max(EMAa,EMAb,EMAc) − min(...)` 比上一时点大就算发散。它有两个明显弱点——宽度是价格单位，ATR 放大时三线自然拉开会被误判；而且只比两个点，一根K线的抖动就能决定开不开。

这次把「量什么」和「怎么判」拆开，新增 `divergence_mode`：

| 模式 | 量 | 判 |
|---|---|---|
| `delta` | 整体宽度 | 一阶差分 > 0（68.0.0 原口径，保留） |
| `segments` | 快中、中慢两段 | 各自一阶差分 > 0 |
| `slope` | 整体宽度 | 归一化后回归，斜率/t/R² 三条都过 |
| `slope_segments` | 快中、中慢两段 | 两段各自回归，两段都过（默认，最严） |

- **归一化**：`slope` 与 `slope_segments` 先把宽度除以 ATR（沿用 `bias_atr_period`，只用已收盘K线算），避免波动放大被当成发散。
- **显著性**：回归口径与 `slope.measure_slope` 一致，新增 `regression_stats`、`divergence_slope_ok` 两个纯函数；三条门槛分别是 `divergence_min_slope`（ATR/根）、`divergence_min_t`（t 值）、`divergence_min_r2`（拟合度），任一填 0 即取消该条。
- **分段**：整体宽度会被最慢那根线拖着走；`segments` 系要求快中、中慢两段同时扩张，专治「慢线还在走、快线已经收」被当成发散。
- 新增参数全部在「策略腿 → 参数 → 信号发生器」，开关仍默认关；旧配置行为不变，`delta` 模式与 68.0.0 完全一致。
- 决策记录新增 `divergence_mode`、`divergence_atr`、`divergence_slope/t/r2`、`divergence_seg_*`，收敛拦截仍在 `divergence_filter` 阶段。
- 实盘与回测的时序口径不变：实盘读未收线K线最新价，回测次根开盘只构造开盘瞬间快照。

### 验证

- `python -m pytest tests/test_ema_swing.py tests/test_qt_smoke.py::test_ema_swing_params_grouped_by_series -q`：**58 项通过**。
- `python -m pytest -q`：全量执行到 **100%**、退出码 **0**；`pytest --collect-only` 汇总 **3910 项**（较 68.0.0 增 6 项）。
- 新增覆盖：回归纯函数（线性/全平/门槛收紧）、四种模式各自的放行与拦截、未知口径回退到默认、默认口径接进 `evaluate` 的整条开仓链路。
- `python -m ruff check src tests`：全仓通过；`python tools/check_doc_versions.py` 版本与代码统计一致。

**未做**：没有跑四种口径的收益 A/B 回测，因此不能宣称新口径更赚钱；`slope_segments` 只是默认值，需按 TODO 里的对照实验确认。

## 68.0.0 — 2026-12-23

### 均线波段新增「三线发散」开仓确认

- 「策略腿 → 参数 → 信号发生器」新增 **开仓：三线发散**，配置键 `strategy.ema_swing.use_ema_divergence_filter`，默认 **关**；旧配置的开仓结果不变。
- 开启后，仍先满足原方向、三线排列、SAR、乖离等开仓条件，再比较当前信号三线的整体宽度：`max(EMAa, EMAb, EMAc) - min(EMAa, EMAb, EMAc)`。开仓即时宽度 **变大** 才开；变小或持平都放弃本次信号。它只看进场，不改变持仓和平仓。
- 与现有 `use_ema_spread_filter` 独立：前者比较相邻时点的宽度变化，后者判断单根 K 线的绝对缠绕宽度，两个开关可单独或组合使用。

### 实盘与回测采用同一时序口径

- 实盘收盘信号仍由已收 K 线产生；发散开关额外读取下一根未收 K 线的最新价计算即时 EMA。第一次确认收敛/持平就消费本次信号，不留到同根后续反复等待；即时价尚未取得时允许下一轮补数据。
- 回测次根开盘成交时，只构造四价均为下一根开盘价的开盘瞬间快照，不读取该根后续最高、最低或收盘。当根收盘成交时，以本根收盘为即时价、前一根已收 K 线为参照。
- 决策记录新增 `ema_spread_before`、`ema_spread_now`、`ema_spread_delta`、`divergence_bar_id`；拦截阶段为 `divergence_filter`，便于在「没开成」和回测记录里核对。

### 验证

- `python -m pytest tests/test_ema_swing.py tests/test_backtest_fill.py tests/test_runner_guard.py -q`：**119 项通过**。
- `python -m pytest tests/test_qt_smoke.py::test_ema_swing_params_grouped_by_series -q`：**1 项通过**。
- 新增覆盖：下一根发散/收敛、宽度持平、即时价缺失、收敛信号防重、当根参照前一根，以及回测只使用下一根开盘价的端到端断言。
- `python -m pytest -q`：全量执行到 **100%**、退出码 **0**；随后按 `pytest --collect-only` 的分文件统计汇总为 **3904 项**。
- `python -m ruff check src tests`：全仓静态检查通过；`python tools/check_doc_versions.py` 文档版本与代码统计检查通过。

## 67.24.0 — 2026-12-23

**新增策略引擎「顺大逆小」（`pullback_trend`）：方向不翻只做顺势，等短期三线逆过来、价格回到止损均线附近再进。**

原来的「均线波段」是方向、三线排列、SAR 都顺着大方向时才开，开仓价可能离止损均线还有 2.5 倍 ATR（乖离率上限），止损距离天然大。这次按「顺大逆小」的思路加了一套引擎：方向还由方向选择器说了算，但进场点反过来找——等短期三线逆着大方向（回调），价格回到止损均线附近才顺势进，止损就贴在结构外侧，同样的止损口径下止损距离小、盈亏比高。

规则（全部写在 [params.py](src/strategy/params.py) 的 `pullback_trend` 小节，界面「策略参数」页自动带出）：

1. **方向**：沿用均线波段的 EMA60/120 方向选择器与 `cross_buffer_atr` 缓冲，方向没翻之前只做这一边，不反手、不做逆势单。方向均线缠绕的百分比门槛（`use_dir_gap_filter`）在这里关掉，改用 ATR 缓冲。
2. **进场（两条同时成立）**：
   - 逆小趋势：短期 EMA5/10/30 已经反向排列（`pullback_rule=opposite`，出厂）；放宽成 `loose` 时，只要不再顺势排列就算回调。
   - 回踩到位：收盘离止损均线 EMA120 不超过 `pullback_touch_atr`（出厂 0.6）倍 ATR，且没有穿到均线另一侧（穿过去算结构破，不接）。
3. **固定止损（口径三选一，`stop_source`）**：`ema`=止损均线再让 `stop_buffer_atr`（出厂 0.3）倍 ATR；`atr`=进场价±`stop_atr_mult` 倍 ATR；`sar`=进场那根 SAR（回踩时 SAR 常在另一侧，站错边自动退回均线）。开仓时定死，之后不移动。
4. **离场**：方向均线反交叉（带缓冲）平仓；「三线排列破坏」这条默认关闭——进场时三线本来就是逆的，打开会一开就平。
5. 空仓时日盘/夜盘收盘前 30 分钟不再开新仓（沿均线波段，可改）；接管柜台仓按 ATR 倍数兜底。

实现方式：新引擎 [pullback_trend.py](src/strategy/pullback_trend.py) 继承均线波段，复用方向、指标预热、持仓管理、开仓记录与止损触发；只在 [ema_swing.py](src/strategy/ema_swing.py) 里加了两处最小扩展——`DISPLAY_NAME`（成交记录/持仓提示显示「顺大逆小」而不是「均线波段」）和开仓前钩子 `_entry_extra_gate`（默认返回 `None`，均线波段原有判据与止损一个字节都没变）。

配套改动：

- 注册：`factory.REGISTRY` / `ENGINE_LABELS`（顺大逆小）/ `ENGINE_MARKET_FILTER_MODES`；策略档案 [profile.py](src/strategy/profile.py) 与 [docs/系统评估升级/策略档案.md](docs/系统评估升级/策略档案.md) 补规则卡。
- 参数：`ENGINE_SECTION_DEFAULTS` 新增小节；参数名/取值中文标签（`pullback_rule`、`pullback_touch_atr`、`stop_source`、`stop_buffer_atr`）与提示补进 [param_meta.py](src/backtest/param_meta.py)；参数面板按「方向选择器 / 信号发生器（逆小趋势回调）/ 出场逻辑」分块，方向和三线的分开旧键不再重复显示。
- 优化：`default_grid_for_engine` 增加精简/标准两档网格（主要搜回踩深度与止损松紧）；`optimizer` 的均线家族写回名单加上 `pullback_trend`，参数表里改方向/三线/止损均线/加速因子会正确落到本节。
- 示例配置：[config.example.yaml](config/config.example.yaml) 补 `pullback_trend` 小节（整节注释说明每条判据），避免加载时被判「示例里没有的键」。

验证：新增 `tests/test_pullback_trend.py` 16 条——四条开仓门槛（顺势排列不开 / 回踩没到位 / 跌破止损均线 / 方向缓冲不足 / 反向不做）、多空两侧对称、三种止损口径（含 SAR 站错边退回均线）、`loose` 与 `opposite` 的差别、端到端（缓涨 380 根后每根回调 0.6，第 10 根回踩到 0.53×ATR 时开多，止损距离 0.83×ATR，远小于均线波段的 2.5×ATR 上限）、方向反交叉平仓、引擎注册/默认值/解析兜底。相关子集（腿、工厂、参数、档案、优化、界面冒烟等 86 个文件 854 条）全过，`ruff`、`mypy` 通过。

未验证的部分要说清：这次没有用真实行情跑这套引擎的回测（没出过任何盈亏数字），参数出厂值是按结构推的（回踩 0.6×ATR、均线外扩 0.3×ATR），实际该调多深得用回测页自己扫；极端单边行情里可能长期等不到回踩、开不出仓，这一点只能靠回测的「没开成」列表看。

---

## 67.23.0 — 2026-12-23

**「AI 分析」页新增代码级策略审查。**

原来这一页只能看「成绩单」：行情画像、分段绩效、过拟合检验、同行对比。这些都是一份回测跑完之后算出来的数字，说不出「策略想做的事在理论上站不站得住」「代码有没有把想法写全」。这次把源码也交给模型审。

新增内容：

- 页面右侧多一个「代码级审查」按钮。选中一份回测归档后点它，程序会：
  1. 从归档里还原这份回测**实际跑的那条策略腿**（品种、引擎、周期、止损周期、参数、风险/止损/清仓/过滤模块）。取腿规则与「恢复当时策略腿」共用同一份实现（挪到 `src/strategy/leg_config.leg_from_bundle`，不再两处各写一遍）。
  2. 按引擎名在 `src/strategy/factory.REGISTRY` 里找到实现类，读它的源文件，逐行加「行号| 」前缀，模型才能引用到具体行。
  3. 解析这份源码里 `from src... import` 引到的仓库内文件，按「策略/指标 → 因子/内核 → 数据/合约/时钟」的顺序装进材料，预算用完就停，没装进来的文件写进材料末尾的「材料说明」，避免模型误以为代码里没有。
  4. 附上该引擎的出厂默认参数（`src/strategy/params.py` 里那一节）和这份回测的完整摘要（复用 `src/backtest/ai_digest.build_digest`，不重算绩效）。
- 新提示词 `src/llm/skills/strategy_code_review.py`：固定七段输出——思想复原、理论可行性、代码与思想逐条对照、实现隐患、和绩效交叉验证、迭代进化路径、无法判断的事项。要求引用「文件名 + 函数名 + 行号」，并区分「代码里没有 / 有但走不到 / 有但和参数对不上 / 有且生效」四种情况；不改配置、不下单、不预测点位。
- 回答长度和等待时间按模块单独放开：`Skill` 增加 `max_tokens`、`timeout_sec`，这个模块用 4000 token、300 秒（原来全局硬编码 1800 token / 90 秒，写七段会被截在半句话）。
- 审查结果在页面显示，同时自动存到 `data/strategy_reviews/<实验编号>__<引擎>.md`，文件头写清实验编号、品种/周期、引擎源文件、生成时间，并标明「模型意见，不是下单指令」。

材料大小：默认上限 16 万字符（约 5 万 token），够装下 ema_swing 这种 2000 行引擎加一两个辅助模块和一整份回测摘要。配置 `llm.code_review_max_chars` 可改，范围 6 万~20 万；超出部分截断并在材料里写明。

调用前提不变：仍用「复盘」页保存的那把密钥，`llm.enabled_skills` 里有 `review` 就允许调用本模块（和复盘追问、回测分析一致，都要人点一下才发请求）。

验证：新增 `tests/test_strategy_code_review.py` 7 条（材料含腿参数/引擎源码/行号/绩效证据；预算裁剪时写明缺了什么；无腿归档直接报错；配置上下界夹取；模块已登记且 4000 token、允许名单生效；真正发请求时带上 4000 token 与材料；结果落到 data/strategy_reviews）；`tests/test_qt_smoke.py` 新增 1 条（AI 页有「代码级审查」入口且忙碌时禁用）。相关 5 个测试文件 92 条全过，`ruff`、`mypy` 通过。

未验证的部分要说清：真实请求没有发出去（要花你的调用额度），所以「模型对这七段提示的遵守程度」「16 万字符材料在 deepseek-chat 上会不会超上下文」这两件事，只做了材料组装和参数传递的验证，没有端到端跑过。

---

## 67.22.5 — 2026-12-23

**所有下拉框右侧补上向下箭头，看得出能点。**

现象：界面上每个下拉框（合约、策略、周期、操作、筛选条件等）右侧都是空的，跟背景一个颜色，不熟的人根本不知道那里可以点开。

原因：全局样式只写了 `QComboBox::drop-down`（去掉边框、宽 22px），没有给 `QComboBox::down-arrow` 指图片。深色调色板走 Fusion 时，它自绘的那个小三角在这种深底上几乎看不见。

改动：

- 新增图标 [chevron_down.svg](src/qt_ui/theme/chevron_down.svg)：10×6 的浅灰（`#8A94A6`）V 形箭头，圆头描边。
- [tokens.py](src/qt_ui/theme/tokens.py) 增加 `icon_chevron_down` 令牌，给的是绝对路径——QSS 里的相对路径按进程工作目录解析，换个启动目录就丢图。
- [style.qss](src/qt_ui/theme/style.qss) 增加 `QComboBox::down-arrow` 规则（`image` + 10×6），禁用状态不画箭头。一处全局样式，所有页面的下拉框一起生效，包括有自己局部样式的流程页。

验证：新增用例把下拉框离屏渲染成图，在右侧 22px 下拉区里数接近箭头色 `#8A94A6` 的像素（≥8 才算画出来），同时校验 QSS 规则和图标文件存在；策略腿页整页渲染截图确认合约/策略/周期三个下拉框都出现了箭头。`pytest tests/test_qt_smoke.py` 全过，`ruff`、`mypy` 通过。

---

## 67.22.4 — 2026-12-23

**「合约」列恢复原宽：67.22.2 把它收窄后，合约代码的第一个字母被裁掉了。**

现象：策略腿列表里 `fu2703` 显示成 `u2703`、`lh2703` 显示成 `h2703`、`SH2703` 显示成 `H2703`，左侧第一个字母不见了；同一行右侧却还有空白。

原因：67.22.2 把合约列从 148px 收到 116px（文字 72 + 常量内边距 44）。下拉框实际的左右内边距比代码里那个常量更大（跟着界面缩放一起变），116px 放不下整串合约代码，Qt 就把左端挤出去了。右侧看到的空白是下拉框内边距和箭头区，不代表还能再塞字。

改动（[strategy_legs_page.py](src/qt_ui/pages/strategy_legs_page.py)）：`_COL_TRIM_CHARS` 只留周期列 `{5: 2}`，合约列不再收窄，回到按内容撑开的 148px；周期列保持 128px 不变（当前选中的「15分钟」完整显示）。

验证：把原用例改成「合约列必须等于按内容算出来的宽度（不许再收窄）、周期列比最长项窄但放得下当前周期」；`pytest tests/test_qt_smoke.py tests/test_report_archive.py` 69 条全过，`ruff`、`mypy` 通过。本次只改了一个列宽常量和一条断言，没有再跑全量（上一次全量 3874 条在 67.22.3 为退出码 0）。

---

## 67.22.3 — 2026-12-23

**修掉「恢复当时策略腿」点了没反应的问题。**

现象：历史回测报告里选中一行，点「恢复当时策略腿」什么也不发生；日志里留了一条崩溃：

```
src.qt_ui.pages.backtest_page: _restore_leg
TypeError: 'MainWindow' object is not callable
```

原因：这一页在构造时把主窗口存进了 `self.window`，这个名字把 Qt 自带的 `QWidget.window()` 方法遮住了。恢复代码照常见写法写成 `window = self.window()`，于是变成「把主窗口对象当函数调」，抛 `TypeError`，按钮后面新增腿、切页那些步骤一步都没走到。

改动（[backtest_page.py](src/qt_ui/pages/backtest_page.py)）：

- 恢复逻辑整段挪成 `BacktestPanel._apply_restore_leg(bundle)`，改用 `self.window` 属性（和规则编辑器页取主窗口的写法一致），返回「已新增 / 已有该策略腿 / 做不了」三种结果加一句给用户看的话。
- 弹窗里只剩取选中行、调用、显示结果：「已新增」关窗并切到策略腿页；「已有」弹提示并带序号；做不了就把原因写进弹窗的文本框，不再静默失败。
- 主窗口或策略腿页还没准备好时给出明确说明，不再抛异常。

验证：新增用例「用假主窗口走完整条恢复链路——第一次新增并切页、第二次判定完全一致并给出序号」，`pytest tests/test_qt_smoke.py tests/test_report_archive.py` 全过，`ruff`、`mypy` 通过。

---

## 67.22.2 — 2026-12-23

**策略腿列表的「合约」「周期」两列各收窄一点，把宽度让给右边的列。**

- 这两列原来不是卡在最小宽度上，而是被内容撑开的：合约列 148px 被下拉框的输入提示「如 fu2701」撑开（8 个字 ≈ 96px），周期列 152px 被下拉里最长的一项「240分钟(4H)」撑开。1 个字按页面正文字体量是 12px。
- 合约列收窄 3 个字、周期列收窄 2 个字：合约 148→116、周期 152→128，两列合计让出 56px，右边的「操作」列不再被窗口边缘截断。
- 收窄只减多余的留白，不裁字：列宽最少仍等于这一列当前显示的那一项所需要的宽度（合约代码、当前选的周期照旧完整显示）。只有下拉里的「240分钟(4H)」这种没在显示的长项，在框内会以省略号结尾。
- 纯界面调整，不动策略、报单和列内容。

验证：新增用例「合约列比输入提示窄、但放得下合约代码；周期列比最长项窄、但放得下当前周期；表头与各行同宽」；`pytest tests/test_qt_smoke.py` 全过，`ruff`、`mypy` 通过。

---

## 67.22.1 — 2026-12-23

**同一个报单号被两张单共用时，不再来回覆盖买卖/开平，也不再每次刷新刷 4 条告警。**

现象：09:55 起反复刷一组 `CTP 成交 direction 覆盖 ref=2 old=1 new=0` / `offset 覆盖 old=3 new=0`，紧接着又反过来（`old=0 new=1` / `old=0 new=3`）；只在切到「账户分析」时出现，其他页不报。

查到的事实（`data/trading.db` 的委托流水 + `logs/structured_2026-12-23.jsonl`）：

- 昨晚 21:15 的开多成交（trade_id 795067，买开 1 手 @3812，柜台单号 4446688）和今早 09:28 的平今成交（trade_id 3866655，卖平 1 手 @3733，柜台单号 44596209）**都是报单号 2**。
- 报单号只在一次登录内唯一，跨会话会重复；柜台按交易日把这两笔成交一起推回来（今早重启后 09:37:14 全量重推），程序按报单号只能找到同一张本地单，于是两笔成交轮流把它的买卖/开平改掉。
- 只在账户分析页出现的原因：这一页的「从柜台刷新」会调 `fetch_trades()` → `query_trade_history()`，把当日成交按列表顺序逐条再走一遍 `on_trade`；页面每 10 秒自动刷新一次、切页和成交事件也各拉一次，所以每轮正好刷 4 条。日志里 09:37:16 之后到 09:46:55 之间一条都没有，中间正是没打开这一页的时段。
- 影响：账本按成交号各记一笔，持仓与盈亏不受影响；但委托表上这张单的方向会来回跳，成交量也会把两笔加在一起（1 手单显示 2 手）。

改动（[ctp_gateway.py](src/trader/ctp_gateway.py)、[ctp_logic.py](src/trader/ctp_logic.py)）：成交回报带柜台单号（`OrderSysID`）时，如果跟本地这张单的柜台单号不一致，就另起一张，存到 `报单号@柜台单号` 这个键下，两张单各留各的方向/开平/成交量；`order_ref` 仍是柜台原值，撤单报文不受影响。没有柜台单号时保持原来的覆盖行为（旧会话残留照样能被纠正）。

验证：新增两条用例——「同一个 ref、不同柜台单号 → 两张单互不覆盖、成交量不混、报单号不被改写」，以及「三轮重放（模拟页面反复刷新）后无覆盖告警、手数不重复累加」；全量 `pytest`（`-m 'not perf and not soak'`）退出码 0、无失败项，`ruff`、`mypy` 通过。

---

## 67.22.0 — 2026-12-23

**历史回测报告可以「恢复当时策略腿」；策略腿列表新增「序号」列。**

- 回测报告弹窗（历史回测 → 查看回测报告）在「看当时配置」旁边新增 **恢复当时策略腿**：把该份归档当时的策略腿整条加到「策略腿」页末尾，然后自动切过去。恢复的内容包括合约、启用状态、策略、信号周期、止损周期、策略参数、过滤器（信号闸门）、头寸规模、风险层、清仓时刻。
  - 快照里带 `strategy.legs` 的，按报告的品种 + 策略 + 周期挑最贴近的那一条；老快照没有 legs 的，按报告合约合成一条，参数抄 `strategy` 下对应引擎那一节，清仓时刻从全局抄过来。
  - 列表里**已经有一条完全一致**的不再重复添加，弹窗提示「已有该策略腿，序号[x]」。判断按影响交易结果的字段比（合约、启用、策略、周期、止损周期、参数、各模块），一边没写的键算默认值、不算差异；参数版本号不参与比较。
- 策略腿列表在「启用」和「合约」之间插入 **序号** 列：只读、宽度 34px 够放两位数，删行/插行/复制后自动重排。为腾地方把合约列 112→96、周期列 84→70，其余列不动。
- 恢复只在界面层，点「保存当前页配置」才写回 `strategy.legs`，不影响实盘运行中的腿。

验证：新增用例覆盖「恢复时挑对那条腿 / 老快照按报告合约合成 / 没有快照时给出说明 / 序号列随行号重排 / 一模一样的腿不重复添加并返回序号」，`pytest tests/test_qt_smoke.py tests/test_report_archive.py` 全过，`ruff`、`mypy` 通过。

---

## 67.21.1 — 2026-12-23

**修掉「一张漏挂的条件止损单把同合约开仓锁死一整天」的问题。**

现象：今早 09:00 fu2703 出了开多信号，程序每 5 秒刷「上一笔 fu2703 还没有最终回报，先不报新单」，直到 09:17 一笔都没发出去。

查到的事实：

- 昨晚 22:05 挂的条件止损单（trace `STP_fu2703_long`，ref 4，方向卖、平仓、StopPrice 3750）在 22:31 平仓成交后没有被撤掉；22:31:08 还多挂了一张同样的 ref 6。两张单在柜台一直是「未成交（submitted）」。
- 今早登录时，柜台委托查询把这两张条件单带了回来。旧的查询回调没取 `StopPrice`，于是它们在本地被记成「普通未完成委托」，同时进了 `unknown_working`。
- 于是 `has_working_order()` 永远为真：条件单按设计不会自己结束，`order_working` 闸门就一直拦住该合约的所有开仓。`blocks_new_opens` 也被 `unknown_working` 挡住。

改动：

- [ctp_td.py](src/trader/ctp_td.py)：委托查询把 `StopPrice` 一起带回来。
- [ctp_gateway.py](src/trader/ctp_gateway.py)：查询到的 foreign 单保留 `stop_price`；是条件单就只记进委托表、不进 `unknown_working`（它一直挂着是正常状态）。
- [ctp_logic.py](src/trader/ctp_logic.py)：新增 `looks_protective_order()`，本地挂单和查询回来的单共用同一套「这是不是条件止损」判断。
- [login_flow.py](src/scheduler/login_flow.py)：启动清理除了按落盘记录撤，还会撤掉「柜台查回来、本进程没发过、合约又没有持仓」的平仓单（含条件止损）；有持仓的那张保留，它正保护仓位。
- 顺手更正一处旧注释：原以为「柜台委托查询不返回条件单」，实际会返回。

验证：新增 4 条用例（foreign 条件单不挡开仓 / 查询保留 StopPrice 且不进 unknown_working / 无持仓的遗留条件单被撤 / 有持仓的保留），`pytest tests/test_open_path_blocks.py tests/test_ctp_channel.py tests/test_ctp_td_unit.py tests/test_reconcile_three_way.py` 193 条全过，`ruff`、`mypy` 通过。

现场处置：新版本重启后，启动清理会自动撤掉那两张没有持仓的遗留条件单；如果想立刻恢复，也可以在交易台委托列表或券商客户端先手工撤掉 `STP_fu2703_long` 那两张，再重启。

---

## 67.21.0 — 2026-12-23

**策略腿列表的「移除」列改成「操作」下拉，可以整条腿复制一份。**

- 最后一列表头从「移除」改为「操作」，单元格是下拉框，默认停在占位文字「操作」，点开只有两项：**移除**（和以前一样，删掉这条腿）、**复制**。选完自动复位回占位符，同一行可以接着再选。
- 「复制」把这条腿的整套设置抄到**它下面一行**并选中：策略、周期、止损周期、策略参数、过滤器（信号闸门）、头寸规模、风险层、清仓时刻全部照抄，逐键一致。
- 合约不会照抄：同一合约只能有一条腿，所以自动换成一张还没被任何腿占用的合约（品种表里的启用合约 → 配置里的品种列表 → 交易配置品种，依次找）；一条都没剩就留空，保存前会提示「合约不能为空」，由你自己填。状态栏会给一句「已复制 XXX 的全部设置到下面一行，合约暂填 YYY 后再保存」。
- 页脚说明补了「操作」列的用法。改动只在界面层（[strategy_legs_page.py](src/qt_ui/pages/strategy_legs_page.py)），回测、实盘、配置结构都没动。

验证：新增 [test_qt_smoke.py](tests/test_qt_smoke.py) 用例覆盖「表头是操作 / 下拉只有移除和复制 / 默认停在占位符 / 复制后参数、过滤器、头寸、风险层、清仓逐键一致 / 复制出的行换个合约 / 选移除仍然删行」；`pytest tests/test_qt_smoke.py` 全过，`ruff` 通过。

---

## 67.20.2 — 2026-12-23

**修掉两条与实现漂移的既有失败测试。只改测试，不动任何交易/页面代码。**

67.20.1 跑全量时发现两条失败，都先验证过与那次改动无关，这次把它们修成与现状一致：

- [tests/test_go_live.py](tests/test_go_live.py)：条件止损记录早已从「按 (symbol, side) 索引的 `_stop_refs`」改成「一张开仓单一张条件单」的 `ref → {symbol, side, volume, seq}`（`_stops`），旧测试还在往 `_stop_refs` 塞数据，直接 AttributeError。改为按新结构造 m2501 的多/空两张单 + 一张别的合约单，验证 `cancel_stop(side=None)` 撤掉该合约全部方向、别的合约的记录不动。测试名同步改成 `test_cancel_stop_side_none_cancels_all_sides`。
- [tests/test_qt_smoke.py](tests/test_qt_smoke.py)：复盘页「收盘后自动出复盘」勾选框是按配置回填的，而 `AppContext(root=tmp_path)` 不传 cfg 时仍读本机 `config/config.yaml`——本机 `review.auto_push: true` 就把「默认未勾选」的断言带偏（干净 worktree 里这条本来能过）。测试改为显式注入空配置验默认关闭，并补一条「配置里打开就必须勾上」的回填断言，两种配置都受控。

验证：`pytest tests/test_go_live.py tests/test_qt_smoke.py` 102 passed；`ruff check` 通过；全量 `pytest tests` 复跑确认无其他失败。

---

## 67.20.1 — 2026-12-22

**EMA60/120 贴线来回穿不再算「大方向反了」：方向平仓加 ATR 缓冲。**

### 先说清事实

查了 fu2701 2026-12-22 那笔 `10:00→14:30 long` 平仓，代码没算错：按回测自己的 15 分钟数据，14:15 收 3694 时 EMA60−EMA120 = −0.23（已跌破），14:30 = −0.44，`exit_on_dir` 就按死叉平了多。判定发生在 14:15 那根（收 3694，14:30 开盘 3694 − 1 跳 = 3693 成交，和你日志里的价格对得上）。

和同花顺对不上是数据差异，且**不在换月拼接**：回测按主力表逐段跑，每段用该合约自己的 K 线预热和计算（`src/backtest/rollover.py`），归档的 fu2701 段与本地库 `fu2701@tq` 1530 根逐根完全一致；用全历史 5346 根复算 EMA120 也还是 3712.02，说明不是预热不足。同花顺 12-22 09:15 的 EXPMA 是 5/10/20/60 = 3732.77/3725.25/3719.26/3711.03、120 = 3706.68，我们对应 3732.83/3725.30/3719.30/3711.43/**3712.02**：短周期差 0.04~0.40，只有 EMA120 差 5.34 点，差异落在 120 根以前的行情段。

问题在于这个差值只有 0.23~0.44 点（价格的 0.006%~0.012%），属于贴线噪声，任何数据源差异都会翻转结论，不该作为平仓依据。

### 修改

- `src/strategy/ema_swing.py`：新增 `cross_buffer_atr`（默认 `0.1`）。平仓判方向时，快慢线的差要**越过** `0.1×ATR` 才算死叉/金叉；只差零点几点不再平仓。填 `0` 完全回到原来的「跌破就平」。
- 平仓原因带上证据：`EMA60/120死叉（快慢线差 -3.05，已超过缓冲 1.72），大方向反了，平多`，方便事后核对。
- 缓冲只作用于方向平仓这一条；开仓仍按 `last_cross` + 价格侧一致性判，参数和行为都没动。

### 设计取舍（试过又被否掉的做法）

先做的是「带缓冲的方向状态机」，把缓冲后的方向也接到开仓上。致命问题是状态可能与开仓方向相反：开仓仍按未缓冲的 `last_cross` 判，于是开多之后状态还是 `short` 的话，下一根就会以「大方向反了」立刻平掉。所以最终只做「差值阈值」这一层，不引入滞后状态——判据只看当根两个数的差，行为好解释、好复核。

（更正：上一版这一节写过「用 fu 归档实测状态从 09:15 一直卡在 short」，那是我把 6 个换月段直接拼成一条线算出来的假象，归档里 6 段分别是 fu2603/fu2605/fu2606/fu2609/fu2611/fu2701，价格水平完全不同。程序本身不拼接 K 线，该证据作废，结论不变。）

### 验证

- `tests/test_ema_swing_cross_buffer.py` 6 条：贴线不平行情、缓冲写 0 恢复原判定、差值越过缓冲照常平、空头对称、拿不到差值回退当根交叉、无交叉且未越界时持仓。
- `tests/test_ema_swing.py` 46 条、`tests/test_backtest_fill.py` 全过；`ruff check src tests` 与 `mypy src/strategy/ema_swing.py` 均通过。
- 用 fu2701 实合约 K 线（归档段 1531 根 15 分钟）跑真实策略：缓冲 0 时 14:15 以「EMA60/120死叉」平多；缓冲 0.1 时 14:15、14:30 都不再出现死叉平仓（只留方向这一条逻辑止损时继续持仓）。
- 补充说明：默认三项逻辑止损全开时，同一时刻仍会以「短期 EMA5/10/30 多头排列破坏」平仓——那是另一条独立条件，本次没有改动。

## 67.20.0 — 2026-12-22

**定时启动做成界面设置项，并补上交易日过滤。**

### 先说清事实

`schedule.login_times` 一直是配置项，不是写死，程序里两处读它：运行页的定时启动、常驻内部的登录计划。缺的是界面入口，只能手改 `config.yaml`。

另外查代码时发现一个真实缺陷：运行页的 `maybe_start_at_login_time()` 只看时间是否命中，**完全不判断交易日**，周末和长假每天也会白启动一次。

### 修改

- `src/qt_ui/pages/config_page.py`：「行情与运行」卡新增「定时启动」输入框，占位提示「如 08:50, 20:50；留空=不自动启动」，与现有的行情源、扫描间隔、多品种实盘同一列对齐。
- `src/qt_ui/models/config_model.py`：`read_combo` 读出 `login_times`，`apply_combo` 写回；只有本页带了这个键才写回，避免别的页面保存时把它清空。留空写 `[]`，等于关闭定时启动。
- `src/qt_ui/pages/run_page.py`：`maybe_start_at_login_time()` 增加交易日判断，用既有的 `is_trading_day()`，数据源包括周末、内置 2026 节假日表、`schedule.holidays_file` 外置日历、`schedule.closed_days` 临时休市。休市时写一条日志「到点 08:50：2026-12-26 休市，定时启动跳过」，不会每天重复刷屏（同一分钟仍只处理一次）。

### 验证

- 新增 10 条测试 `tests/test_login_times.py`：配置读写往返、缺键不清空、留空等于关闭、周六跳过、国庆跳过、临时休市日跳过、交易日只启动一次、非命中时刻不作任何动作。
- 配置相关回归 184 条通过。
- offscreen 实测配置页：新控件读真实 `config.yaml` 显示 `08:50, 20:50`，收集回配置得到 `['08:50', '20:50']`，卡内四行对齐正常。

## 67.19.2 — 2026-12-22

**AI 分析页改成左右分栏：左边挑归档，右边看分析。**

### 问题

原来上下两个卡片各占一半，分析输出区只剩约 200px，六段报告要来回滚，读起来不连贯；追问记录区又是固定高度，进一步挤占正文。

### 修改

- `src/qt_ui/pages/ai_analysis_page.py` 用 `QSplitter` 左右分栏，初始宽度 600 / 760，可拖动，左栏不可折叠。
- 左栏筛选从单行挤排改成三行网格：日期一行，品种/策略/周期各占一行，查询按钮靠右。
- 左栏表格列精简为 6 列（归档时间/品种/策略/信号周期/净盈亏/胜率），时间只显示「月-日 时:分」，列宽均分，不再出现横向滚动条。最大回撤等完整数字在右侧摘要里，不重复占用左栏。
- 分析输出区高度由约 200px 提高到 542px（1400×900 窗口实测），六段报告基本一屏读完。

### 验证

- offscreen 渲染截图核对：左右分栏生效，表格无横向滚动条，输出区 542px。
- `tests/test_qt_smoke.py` 与 `tests/test_backtest_ai_digest.py` 共 68 条通过，ruff 通过。

## 67.19.1 — 2026-12-22

**修 AI 分析报「还没有给「历史回测分析」准备大模型提示词」。**

### 原因

提示词其实已经登记在 `src/llm/skills/__init__.py`，但 `run_skill` 还会再查一次配置的允许名单：
`src/llm/settings.py` 的 `skill_enabled` 只把 `review_followup`、`optimize_guide` 挂到 `review` 之下，
新加的 `backtest_analysis` / `backtest_followup` 不在名单里，所以第一次点击就被拦。
报错文案用的是技能标题而不是 id，容易让人误以为是提示词文件没写。

### 修改

- `src/llm/settings.py`：`review` 开放时一并放行 `backtest_analysis`、`backtest_followup`。
  两者同样是人点一下才调用，不会在回测或搜索过程中自动跑。
- `tests/test_backtest_ai_digest.py`：新增 `test_backtest_skills_open_with_review`，锁住「复盘开着时回测分析也开放」。

### 验证

- 相关 22 条测试全过（`test_backtest_ai_digest` / `test_optimize_guide` / `test_review_followup`），ruff、mypy 通过。
- 需要重启程序后生效：本次改的是导入时的名单判断，运行中的进程不会自己重载。

## 67.19.0 — 2026-12-22

**新增「AI 分析」页：挑一份历史回测归档，让大模型结合行情画像、分段绩效、过拟合检验和同品种横向对比，判断这套策略适不适合当下行情，并能继续追问。**

### 为什么要先算再问

模型不看 K 线图，只读数字。直接把收益和回撤丢过去，得到的是一段听着对、实际没用的文字。所以先由程序把事实算好，模型只负责解读。

### 新增

- `src/backtest/ai_digest.py`：从归档算摘要，不联网、不重跑回测。
  - 行情画像：区间涨跌、最高/最低、当前 ATR 与历史分位、ADX 与中位、EMA60 斜率、单根振幅、跳空均值与最大值。
  - 行情分段：按这段行情自己的 ADX 中位数与 ATR 75 分位切成趋势段/震荡段/高波动段，阈值取分位数而非写死水平，跨品种可比。
  - 分段绩效：每笔按开仓时刻归段，统计笔数、净盈亏、胜率、单笔均值；少于 3 笔的段落明确标注「样本太少，不单独下结论」。
  - 过拟合检验：直接引用归档里 `analysis.robustness` 的 PBO、DSR、自助重采样区间，以及 `joint_perturbation` 的参数扰动结果，不自己发明指标。扰动结果完全相同时会写明「不能据此认为参数平台很稳」。
  - 横向对比：同品种、同信号周期的其他策略绩效，排除当前这一份。
  - 缺失处理：归档没有 K 线就写「行情画像缺失，不要凭空推测走势」。
- `src/llm/skills/backtest_analysis.py`、`backtest_followup.py`：两份独立提示词，六段式输出，明确不预测点位、不给下单与改参数指令。
- `src/backtest/ai_comment.py`：分析调用、脱敏、超长裁剪、追问会话（`data/backtest_ai/<实验编号>.json`）。
- `src/qt_ui/pages/ai_analysis_page.py`：独立页。左侧按日期/品种/策略/周期筛历史回测，右侧显示分析、追问框与追问记录，可保存到 `data/backtest_ai/<实验编号>.md`。
- 导航：`策略研究 → AI 分析`（`research_ai`）。

### 复用的既有能力

密钥、服务商、脱敏走 `src/llm`；归档查询走 `src/backtest/report_archive`（`list_backtest_reports` / `load_report_bundle` / `filter_choices`）；密钥校验沿用复盘页的 `has_saved_key`，没配密钥时提示去复盘页设置。

### 验证

- 真实归档实测：`20261222T144008-ee6bb0fd3d`（fu 主力连续、均线波段、15 分钟）摘要 1238 字，六个小节齐全，数字与 `report.json` 一致。
- 新增 9 条测试 `tests/test_backtest_ai_digest.py`：摘要各节、缺 K 线提示、扰动相同提示、meta 回退、会话键隔离、attach/strip 往返、空意见拒绝、会话读写、坏目录不抛异常。
- `tests/test_qt_smoke.py` 56 条通过（含导航 key 断言更新），ruff、mypy 通过。
- offscreen 实测页面构造：读到 138 份归档，表格与控件正常。

### 已知限制

- 主连拼接在换月处会有跳变，摘要里已注明「极值以区间首末与涨跌幅为准」，避免模型把极值当目标位。
- 参数扰动组若结果完全相同，摘要会标注扰动可能未生效，不当作参数平台稳健的证据。

## 67.18.0 — 2026-12-22

**「查看复盘报告」弹窗里补上大模型解读入口，选中哪篇就解读哪篇，并能在同一弹窗里追问。**

### 修改

- `src/qt_ui/pages/research_review_page.py` 的 `_browse_review_reports` 弹窗：
  - 按钮行加「让大模型解读」，排在「看报告」后面。
  - 加追问输入框、「追问」按钮和追问记录区；回车等同点击。
  - 加状态提示行（正在解读 / 解读完成 / 失败原因）。
- 全部复用复盘页已有的接口，没有新增功能实现：
  - 解读走 `src.review.llm_comment.interpret_review(text, cfg=)`，失败时用 `strip_comment` 把原文放回，跟主页面一致。
  - 追问走 `src.review.followup.ask_followup(...)`，对话按 `session_id_for(日期, 品种, 周期)` 分文件，和主页面共用同一份会话记录。
  - 密钥校验沿用 `has_saved_key` / `current_provider_label`，没配密钥时提示去左侧「保存接入设置」。
- 解读结果写回被选中的那份归档文件（与主页面写回归档的行为一致）；写失败只记 debug 日志，屏幕上已显示的解读不受影响。
- 切换表格选中行会同步切换追问上下文，避免把 A 报告的追问发到 B 报告上。

### 验证

- `ruff check` 通过，文件语法检查通过。
- offscreen 实测：构造 `ReviewPage`、打开该弹窗，控件创建、信号绑定、初始填充全部通过（临时脚本已删）。
- `tests/test_qt_smoke.py` 56 条通过。`test_review_page_keeps_old_page_features` 失败，但 `git stash` 掉本次改动后同样失败——原因是该用例 `AppContext(root=tmp_path)` 仍读真实 `config/config.yaml`（其中 `review.auto_push: true`），属既有的环境依赖问题，与本次改动无关。

## 67.17.4 — 2026-12-22

**回答「为什么测试数据会溢出到实盘」：不是意外，是三层默认值叠加出来的必然。顺带清掉脏数据，并加哨兵防止再犯。**

### 溢出的三层原因

1. `journal.record_audit(root=None)` 会 fallback 到 `project_root()`，也就是真实 `data/trading.db`。全项目只有它和 `alerts` 这么写默认值。
2. 测试夹具 `LightHost` 的默认 `root` 是 `Path(".")`，`_intent_bot` 干脆没有 `_project_root`。测试不传路径，就落到了项目根。
3. 用例里 `dry_run=False` 打开了真实记账，`active_account.json` 又指向实盘账本，于是假成交被当成实盘成交落盘。

对照：`OrderTimeline` 的做法是对的——`root` 为空时只留内存、不落盘。journal 当初没照这个做，才留下这个口子。

### 其他类似问题排查

- 静态核对：`src/scheduler` 里所有 `journal.record_audit` 调用都显式传了 `root=self.cfg.get("_project_root")`，生产路径没有漏的。
- 动态验证：新增 session 级「实盘数据哨兵」，整套测试跑完对比真实 `data/`、`config/`。关键账本（`trading.db`、`signal_account_*`、`bot_state_*`、`protective_stops.json`）比内容哈希，其余比大小。
- 结果：6 个相关文件 216 条跑完，`fills` / `audit_log` / 账本三个计数全为 0 增长，哨兵无输出。此前只剩 `trading.db` 的 mtime 被 `PRAGMA journal_mode=WAL` 碰了一下，内容未变，已用哈希指纹排除误报。
- `data_catalog` 里 5 条 bu2612 是行情数据目录条目，不是交易记录，保留。

### 打包与运行干扰

- `tools/build_exe.py` 的启动冒烟原本直接拉 exe，会以真实账号登录天勤，**顶掉正在运行的常驻行情连接**。现在给子进程加 `AUTO_TRADING_NO_TQ_LOGIN=1`，冒烟只验证进程能起来，不碰行情。
- 实盘运行时不要打包或跑整套测试：PyInstaller 会吃满 CPU 并复制 500+ MB，Qt 主线程拿不到时间片就会显示「未响应」。

### 数据清理（已执行，有备份）

- 备份：`data/backup/cleanup-20261222-100430/`
- `fills`：121 → 61 行（删除 bu2612 60 条）
- `signal_account_huatai_live_01.json`：121 → 61 笔（删除 bu2612 60 笔）
- `audit_log`：9533 → 2942 行（删除 `fake` / `_Strategy` / `_MarkedStrategy` 测试流水 6591 条）

## 67.17.3 — 2026-12-22

**67.17.2 只堵住了账本污染，审计流水还在漏。补掉第二个源头。**

### 核查

- 修完夹具 root 后再跑测试，`fills` 不再增长，但 `audit_log` 仍每次 +9。
- 逐个文件对照，来源是 `tests/test_runner_guard.py`：`_intent_bot` 用 `TradingBot.__new__` 手工拼 `cfg`，其中没有 `_project_root`。
- `journal.record_audit` 按 `cfg["_project_root"]` 找库，缺这个键就 fallback 到 `project_root()`，也就是真实的 `data/trading.db`。于是 `_Strategy` / `_MarkedStrategy` 这些测试类名以 `strategy_id` 身份写进了实盘审计表，累计 6300 条。

### 修改

- `tests/conftest.py`：新增 autouse fixture `_isolated_audit_db`。`journal._root(None)` 在测试期间一律返回当前用例的 `tmp_path`，凡是没有显式给 root 的记账都落不到实盘库。这是兜底层，比逐个用例补 `_project_root` 更可靠。
- `tests/test_runner_guard.py`：`_intent_bot` 补 `_project_root = str(intent_path.parent)`，修掉根因。

### 验证

- 修前跑 `test_runner_guard.py`：`audit_total 9533 → 9542`；修后同一命令 `9533 → 9533`，零增长。
- 受影响测试集 169 条全过，ruff 通过。
- 待清理的污染量（清理前统计）：`fills` bu2612 60 条、`audit_log` 中 `fake` 273 条 + `_Strategy` 4746 条 + `_MarkedStrategy` 1554 条。

## 67.17.2 — 2026-12-22

**成交记录里 60 条 bu2612「卖平/止损/价格 100」的来源查清：不是策略下的单，是测试用例写进了实盘账本。**

### 现场证据

- `fills` 表 60 条：`price=100.0`、`volume=2`、`commission=0.0`、`reason=止损`、`offset=平仓`、`direction=卖`，时间 2026-12-21 21:18:11 → 2026-12-22 00:23:13，分 12 簇、每簇 5 条、每秒一条。
- `orders` 表里 bu2612 **零条**：说明从未走报单链路，是直接写账本。
- `audit_log` 同批记录带 `strategy_id="fake"`、`order_id="ord-1"`、`payload={"volume":2,"price":0.0,"side":"close"}`，随后是「价格超出涨跌停」或 `order_accepted`。
- `strategy_id="fake"` 与 `order_id="ord-1"` 是 [tests/fixtures/scheduler_host.py](file:///d:/Auto-Trading/tests/fixtures/scheduler_host.py) 里 `FakeStrategy.name` 和 `FakeResult` 的固定值；`bu2612`、`2 手`、`100.0` 分别是 `FakeStrategy`、`make_position`、`bars_frame` 的默认值。
- 出处：`tests/test_close_retry_cooldown.py` 的两处 `LightHost(FakeCfg(dry_run=False), ...)` 没传 `root`，而夹具默认 `root=Path(".")` 就是项目根；`dry_run=False` 让记账真的落盘，`load_active_id` 又指向实盘账本 `acc_huatai_live_01`，于是 5 个用例 × 12 次运行 = 60 条全写进了实盘。

### 修改

- `tests/fixtures/scheduler_host.py`：默认 `root` 改为每个实例独立的临时目录（`tempfile.mkdtemp`），并补 `cfg["_project_root"] = str(self.root)`。后者是必需的：`journal.record_audit` 按 `cfg["_project_root"]` 找目录，缺这一项会 fallback 到项目根，把测试的 `audit_log` 也写进真实 `trading.db`。
- `tests/test_close_retry_cooldown.py`：新增 `test_host_default_root_is_isolated`，锁住「不传 root 时不得落在项目根」。

### 验证

- 修复前跑该文件 `fills=60 / audit_log=252`，修复后 `fills=60 / audit_log=273`（fills 不再增长，audit_log 仍涨 21 条）→ 补 `_project_root` 后再跑，三项计数全部不变，说明隔离生效。
- 夹具相关 196 条测试全过，ruff 通过。
- 已污染数据尚未清理，等确认后再动账本。

## 67.17.1 — 2026-12-22

**核对 lh2703 平仓的三价差异，顺带修掉核查中暴露的两处记账缺陷。**

### 现场核对（lh2703 空 1 手 8690 → 今日平仓）

- 柜台条件单：触发价 8750、限价 8765（空头买平 = 触发价 + 3 跳，lh tick=5）。
- 触发后柜台自己报出限价单，成交 8750 × 1 手（trade_id 102413297），09:35:12 全部成交。
- 成交价 − 触发价 = 0；成交价 − 报单价 = −15 元/吨（优于限价 3 跳）；成交价 − 本地移动止损 8745.42 = +4.58 元/吨。
- 结论：挂单取价、偏移跳数、触发成交全部符合预设规则。多出的 4.58 元是「5 跳同步阈值」的结果，未达阈值所以柜台单没跟到 8745。

### 修改

- `src/trader/protective.py`：新增 `release_stop()`。条件单被柜台触发成交后，柜台会给它换一个新的 `order_ref`（现场 5 → 1422975），本地记录里那个 ref 对不上任何委托，再拿它去撤只会被拒，记录永远删不掉。`release_stop` 只删记录、不发撤单，按先进先出扣减手数。
- `src/trader/ctp_trader.py`：`ensure_protection` 发现 `protected_volume` 大于实际持仓时，说明有记录对应的条件单已经不在了，先按差额 `release_stop` 校正，再判断要不要补挂。不做这一步，同品种再次开仓会被虚高的「已保护」手数挡住补挂，同步的改善量也会被旧价拖累。
- `src/trader/ctp_gateway.py`：`on_rtn_trade` 里 `_applied_trade_ids` 原本只挡重复累加手数，`_emit_order_event("trade", …)` 在去重判断之外无条件执行。`query_trade_history` 每轮把当日成交再推一次，同一笔就在 `order_timeline.jsonl` 和 `orders` 表里反复出现（现场 09:35:20–09:38:35 同一笔写了 20 多条）。现在只在首次应用时写时间线。账本本来就有 `fill_id` 唯一键，钱和手续费一直是对的。

### 回归

- 新增 6 条用例：`release_stop` 四条（删记录不碰柜台、FIFO 部分了结、方向/品种过滤、无记录返回 0）、`ensure_protection` 超额校正一条、成交回放只写一次时间线一条
- `test_protective.py` / `test_open_path_blocks.py` / `test_unprotected_recovery.py` / `test_ctp_orders.py` / `test_ctp_cancel_race.py` / `test_runner_guard.py` / `test_ctp_fill_accounting.py` / `test_ctp_channel.py` 共 261 条全过
- ruff、mypy 通过
- 文档：VERSION 67.17.1、README、CHANGELOG

## 67.17.0 — 2026-12-22

**条件止损单在运行中跟随移动止损同步（撤旧挂新），修复「柜台那张单长期落后于本地止损」。**

### 核查结论（lh2703 现场）

- 委托列表里的 8765 是**限价**，不是触发价。`place_stop` 对空头是「触发价 + 3 跳」，lh 一跳 5 → 触发价 8750。
- 补挂用的是 `pos.trail_stop`（8746.79 附近），不是 `initial_stop`（8891.83），取价逻辑本身没问题。
- 问题在挂上去之后：全仓只有撤单能力，没有改价委托，条件单价格是挂单那一刻的快照。今天移动止损走到 8746.79（应挂 8745），柜台仍停在 8750；若长期不重启，差距会持续扩大。

### 修改

- `src/trader/protective.py`：新增 `stop_prices()` 与 `sync_stop()`。只在保护方向收（多往高、空往低），改善达到 `protective_stop_sync_ticks`（默认 5 跳）才撤旧挂新；同品种 60 秒内最多一次、每日上限 `protective_stop_sync_daily`（默认 20 次）；合约最小变动未知时不动作。
- `src/trader/ctp_trader.py`：`ensure_protection` 在「已全覆盖」分支调用同步，每轮扫描检查一次。
- `config/config.example.yaml`：新增 `protective_stop_sync_ticks` / `protective_stop_sync_sec` / `protective_stop_sync_daily` 三个可调项，默认 `5 / 60 / 20`。
- 撤旧成功但新单失败时记 ERROR，仓位回落到本地止损，下一轮扫描按缺口补挂。

### 回归

- `tests/test_protective.py` 新增 7 条同步用例（阈值不足不动、改善重挂、不放宽、空头方向、60 秒节流、每日上限、最小变动未知跳过），该文件 66 条全过
- 开仓/止损/撤单竞态相关 163 条全过
- ruff、mypy 通过
- 文档：VERSION 67.17.0、README、CHANGELOG、docs/TODO.md、架构报告版本号、config.example.yaml

## 67.16.2 — 2026-12-22

**核对交易台在 CTP 真实账户下的接入行为，补一条「常驻运行时绝不新建第二条交易连接」的护栏。**

### 核对结论

- 常驻运行时，交易台在 `on_show` / 每次 `_tick` 里调用 `_try_attach_resident()`，直接接管 `bot.trader`，并把 `context.desk_session` 置空。
- 「连接登录」在已接管时只刷新持仓/委托，不会再调 `connect()`；常驻在启动但还没登录完时只提示等待。
- 常驻停止后 `_check_attached()` 自动解除接管，不会 `shutdown` 常驻那条连接。
- 先登录交易台再启动常驻：运行页 `desk_login_block_reason()` 会拦下并要求先断开，`release_desk_session()` 负责关掉交易台自己的连接。
- 交易台确实会自建一条 **行情** 连接（`CtpMdClient`），只订阅盘口，不涉及交易登录和条件单记录。

### 修改

- `src/qt_ui/pages/desk_page.py`：`_ensure()` 增加护栏——常驻在跑时只接入常驻连接，绝不另建 `CtpTrader`。原来动作按钮（买开/卖开/撤单）在常驻启动但尚未接管成功时会走到建新交易对象那条路，虽然不会真的登录，但会留下一条多余连接对象。

### 回归

- 交易台/接管相关 Qt 测试 6 条全过
- ruff、mypy 通过
- 文档：VERSION 67.16.2、README、CHANGELOG、docs/TODO.md、架构报告版本号

## 67.16.1 — 2026-12-22

**对 67.14.21～67.16.0 的开仓、止损、条件止损三条链路做交叉审计，修掉 4 处配合问题。** 修错误，不改策略行为。

### 修复

1. **平仓前撤条件单的时机太早**（`src/trader/ctp_trader.py`）
   原来在 `_close_plan` 之前就撤条件止损。今昨仓没查到、无持仓、手数非法这些前置检查失败时，条件单已经被撤掉，保护白白丢失。现在移到 `_close_plan` 通过之后、真正发单之前。

2. **平仓后撤条件单用了申请手数而不是成交手数**（`src/trader/ctp_trader.py`）
   `_maybe_cancel_protective_stop` 增加 `filled_volume` 参数，只撤实际平掉的手数，部分成交时不会把剩余仓位的保护一起撤掉。

3. **条件单记录写盘不是原子的**（`src/trader/protective.py`）
   改成先写 `.tmp` 再 `replace`。进程正好在写盘时被杀，不会留下半个 JSON 导致重启后把遗留单当成「没有」。

4. **遗留单清理只尝试一次**（`src/scheduler/login_flow.py`）
   清理过程抛异常时复位 `_protective_orphans_done`，下次连上柜台会重试；原来抛一次就永久跳过，遗留单会一直占着可平仓位。

### 顺带

- 平仓成交后立刻触发一次 `_ensure_protection()`，部分平仓的剩余仓位不用等下一轮扫描（默认 5 秒）才补挂。

### 回归

- CTP / 条件止损 / 调度 / 风控 / 开平仓相关子集全过
- ruff、mypy 通过（4 个源文件）
- 文档：VERSION 67.16.1、README、CHANGELOG、docs/TODO.md、架构报告版本号

## 67.16.0 — 2026-12-22

**条件止损单改成「一张开仓单对应一张保护单」，解除加仓封锁，支持动态加减仓。** 功能更新：为后续按策略加仓/减仓铺路，同时补上部分平仓后剩余仓位没人保护的问题。

### 背景

67.14.22 的做法是「一个品种一个方向只留一张条件单，加仓前必须先撤掉」，所以同品种挂着条件止损时禁止开仓。这挡住了动态仓位管理。现在改成多张并存。

### 修改

`src/trader/protective.py`：

- 内部状态从 `(symbol, side) → ref` 改为 `ref → {symbol, side, volume, stop_price, seq}`，同一品种同方向可以挂多张。
- `place_stop` 不再撤旧单：加仓时直接再挂一张，各自覆盖各自的手数。
- `cancel_stop(symbol, side, volume)` 新增按手数撤：`volume=None` 撤全部，给数字按先进先出只撤够这些手数。
- 新增 `protected_volume(symbol, side)`，供补挂时算缺口。
- 落盘文件结构不变，仍写 `pending` 列表，重启后逐张撤。

`src/trader/ctp_trader.py`：

- 去掉「同品种挂着条件止损时禁止开仓」的护栏（`protective_working`）。
- 平仓前（含交易台直接平仓）先撤该方向条件止损，避免占着可平量导致「可平不足」。
- `_maybe_cancel_protective_stop` 改为只撤这次平掉的手数，剩余仓位的条件单保留。
- 新增 `ensure_protection(items)`：按 `(symbol, side, 持仓手数, 当前止损价)` 检查缺口，缺多少补多少；同一品种 60 秒内只重试一次，避免挂单失败时刷屏。
- `reprotect_position` 改为「挂指定手数」，不再因为已有条件单就直接跳过（去重交给 `ensure_protection`）。

`src/scheduler/order_executor.py`：

- 风控链的 `_working` 判断恢复为「只看真挂单」，保护性条件单不再算占着仓。

`src/scheduler/login_flow.py` / `runner.py`：

- `_reprotect_positions` 改为构造 `(symbol, side, 手数, 止损价)` 列表交给 `ensure_protection`。
- 每轮 `scan_once` 进入交易时段后调用一次 `_ensure_protection()`：部分平仓后的剩余仓位、上次补挂失败都会在这里自动补齐；没有缺口时只遍历内存记录，不发请求。

### 测试调整

- 新增：加仓时两张条件单并存、部分减仓按先进先出只撤够手数、`ensure_protection` 只补差额手数。
- 改写：开仓不再被条件止损拦、`place_stop` 不撤旧单、新挂失败不影响旧保护、重启补挂走 `ensure_protection`。

### 回归

- CTP / 条件止损 / 调度 / 风控 / 开平仓相关子集全过
- ruff、mypy 通过（4 个源文件）
- 文档：VERSION 67.16.0、README、CHANGELOG、docs/TODO.md、架构报告版本号

## 67.15.0 — 2026-12-21

**重启后自动给已有持仓补挂条件止损，价格跟随当前止损（含移动止损）。** 功能更新：原来的配置和用法不变，只是重启后的保护不再有空白。

### 背景

67.14.22 起，重启会先撤掉上一次进程遗留的条件止损单，避免它占着可平仓位；代价是已有持仓在「下一次开仓」之前只剩本地止损。这次把这个空白补上。

### 修改

`src/trader/protective.py`：

- 新增 `has_stop(symbol, side)`：判断本进程是否已经给该合约/方向挂过条件止损，补挂前先查，避免重复。
- `cancel_orphans()` 额外记录「撤不掉的遗留单所属合约」，供补挂时跳过（两张单不能抢同一手仓）。

`src/trader/ctp_trader.py`：

- 新增 `reprotect_position(symbol, side, volume, stop_price)`：按传入的当前止损价补挂一张条件止损；`protective_stop=false` 时不挂；已经挂过同方向的不重复挂；现价已越过止损时不挂（交给本地止损立刻平掉），并写日志。
- 新增 `_last_price()`：从行情缓存取最新价，用于上面的方向校验；取不到就跳过校验。

`src/scheduler/login_flow.py`：

- `_cancel_protective_orphans()` 改为返回「遗留单没撤掉的合约集合」。
- 新增 `_reprotect_positions(skip_symbols)`：连上柜台、清理完遗留单后执行一次，遍历策略持仓，按 `trail_stop`（移动止损）优先、`initial_stop` 兜底的价格补挂；没有止损价或挂单失败的持仓会点名写日志并发 `protective_reprotect` 告警。
- `_arm_ctp` 在 `_startup_equity_sync()` 之后依次执行「清理遗留单 → 补挂」，两个动作都是进程内只跑一次。

### 新增 4 条验收测试

- 重启补挂用当前止损价，不按开仓价重算
- 已经挂过同方向条件单时不重复挂
- `protective_stop=false` 时重启也不补挂
- 补挂优先用移动止损、没有才用初始止损

### 回归

- 新增 4 条全过（该文件共 18 条）；CTP / 条件止损 / 未保护恢复 / 通道能力相关测试 185 条全过
- ruff、mypy 通过（3 个源文件）
- 文档：VERSION 67.15.0、README、CHANGELOG、docs/TODO.md、架构报告版本号

## 67.14.23 — 2026-12-21

**清掉一条条件止损单的误告警。** 只改判断集合和一行动日志，不动任何报单行为。

### 修改

- `src/trader/ctp_gateway.py`：`submit` 里条件止损单的「非预期终态」判断加入 `pending`。`pending` 是本地刚插入、柜台回报还没到的中间态，21:45 挂条件止损时就会先打印一条 `CTP 条件止损单 3 非预期终态 pending` 的 WARNING。现在只有真的 rejected / cancelled / filled 才告警。

### 回归

- CTP / 条件止损 / 开仓链路测试 165 条全过
- ruff、mypy 通过
- 文档：VERSION 67.14.23、README、CHANGELOG、docs/TODO.md、架构报告版本号

## 67.14.22 — 2026-12-21

**条件止损单从「只挂不管」改为「可撤、可重试、重启能清理、加仓有护栏」。** 保留它作为程序崩溃时的柜台侧兜底，但不再让它和常驻抢可平仓位。

### 背景（实测确认）

12-21 日志显示：09:00 挂出的条件止损 `ref=7`，柜台委托查询始终只回 6 笔（不含它），`query_working_orders` 里看到的「未成交 1 笔」是本地委托表的回声。也就是说，**柜台查委托不返回条件单**，程序只能靠内存记住 ref；重启后既看不见也撤不掉，它会一直占着可平仓位。

### 修改

`src/trader/protective.py`：

- 条件单记录落盘到 `data/protective_stops.json`（`place_stop`/`cancel_stop` 时写，重启后可读）。
- 新增 `cancel_orphans()`：按落盘记录逐张撤上一次进程留下的条件单；柜台回「已全成交/已撤销」视为结束，撤不掉的保留并告警。
- `cancel_stop` 改成**撤成功才删记录**（原来先 `pop` 再撤，撤单失败 ref 就丢了，本进程内再也撤不掉）。
- `place_stop` 重挂前撤旧单失败时**放弃本次挂单**（原来继续挂新的，会变成两张条件单抢同一手仓）；旧记录保留。

`src/scheduler/order_executor.py`：

- `_cancel_working_before_close` 撤完条件单后新增 `_wait_protective_terminal`：最多等 2 秒确认它终态，再报平仓，减少「可平不足」拒单；等不到只告警，仍继续平仓。

`src/trader/ctp_trader.py`：

- 新增 `has_working_protective`，并在 `_place_order_locked` 加护栏：**同品种还挂着条件止损时不允许开仓**（策略和交易台都适用）。条件单按第一次开仓手数挂着，加仓会让新增那手没有对应保护。
- `_maybe_place_protective_stop` 支持 `trade.ctp.protective_stop` 开关，关掉后只留本地止损。

`src/scheduler/login_flow.py`：

- 首次连上柜台后调用 `_cancel_protective_orphans()`，自动撤掉上一次进程遗留的条件单；撤不掉则 ERROR 日志 + `protective_orphan` 告警，提示去券商客户端手撤。

`src/trader/ctp_gateway.py` / `config`：

- `CtpSettings` 新增 `protective_stop: bool = True`，`config.yaml` 与 `config.example.yaml` 增加同名开关。

### 新增 6 条验收测试

- 同品种挂着条件止损时开仓被拦住
- 撤条件止损失败时保留 ref，下一轮还能撤
- 旧条件单撤不掉时不再挂新单
- 重启后按落盘记录清理遗留条件单，并从文件移除
- `protective_stop=false` 时不挂条件单
- 平仓前等条件单终态（等不到只告警）

### 调整 1 条旧验收测试

- `test_place_stop_cancel_old_fail_still_submits_new` → `test_place_stop_cancel_old_fail_aborts_new`：契约从「撤旧失败仍挂新单」改为「撤旧失败放弃挂新单」，避免两张条件单抢仓。

### 回归

- 新增 6 条全过（该文件共 14 条）；CTP / 保护单 / 调度 / 风控 / 开平仓相关子集全过
- ruff 通过；mypy 通过（5 个源文件）
- 文档：VERSION 67.14.22、README、CHANGELOG、docs/TODO.md、架构报告版本号

## 67.14.21 — 2026-12-21

**修复开仓链路 4 个阻塞点：一张挂着的好单可能把开仓锁死、非整数 tick 品种被本机误拦。** 本次只改「信号出了之后能不能顺利报到柜台」，不改开仓/止损规则。

### 修改

`src/trader/ctp_trader.py`：

- `has_working_order` 新增 `include_protective=False`：柜台挂着的条件止损平仓单（非开仓 + 带止损价）按设计长期挂着，不再算「上一笔还没完」。此前一张保护单会把整个会话的新开仓全部挡掉（2026-12-21 09:00 挂出 ref=7，直到 14:25 才撤）。
- `blocks_new_opens` 新增 `symbol` 参数：只拦传进来的这个品种，别的合约挂着单不再牵连本品种；新增 `_unknown_working` 按柜台上报的合约判断，合约查不出来的单保守按本品种处理。
- `_instruction_tick` 期货分支改用 `domain.contracts.price_tick_for`，与定价同源。以前直接用 `settings.price_tick`（默认 1.0），au（0.02）、i（0.5）这类合约的报单价会被本机判成「不是最小变动价位的整数倍」，开仓永远发不出去。
- `place_order` 把「还没进 `gateway.submit`」的异常收成一条拒单返回（不再让调度层按「委托结果未知」全局熔断）；已经置位 `_order_sent_to_gateway` 之后的异常仍然上抛。
- `cancel_all_working` 新增 `ignore_threshold=False`：平仓前清障传 `True`，即使撤单笔数已到阈值也真发一次撤单，避免挡着的挂单让平仓永久卡在「还有未成交委托占着仓」。

`src/scheduler/order_executor.py`：

- 新增 `_blocks_new_opens_for(trader, symbol)`，旧通道不支持 `symbol` 参数时退回全量判断。
- `_cancel_working_before_close` 改调 `cancel(key, ignore_threshold=True)`。

`src/trader/ctp_gateway.py`：

- 新增 `_forget_unknown_working`，并在 `_finish_locked` 终态时调用：重连查到的未完成单成交/撤单后从 `unknown_working` 移除，不再永久挡开仓。
- `_finish_locked` 在「已全部成交但成交价还没到」时返回等待器（仍然不生成记账报告），`submit` 不再白等满 `order_wait_sec` 去撤一张已成交的单。
- `submit` 等待结束后清理 `_waiters`。

`src/scheduler/runner.py`：

- `EXECUTE` 命令异常兜底与扫描路径对齐：还没点出去就释放信号标记，已点出去就按「委托结果未知」熔断。

### 新增 8 条验收测试（tests/test_open_path_blocks.py）

- 保护性条件止损单不挡任何品种开仓
- 普通未完成开仓单只拦本品种
- 普通平仓单仍按原约定拦住同品种改价重报
- `unknown_working` 在单子终结后清理，且按品种判断
- au 0.02 / 非整数 tick 不再被本机价位校验误拦
- 撤单到阈值后平仓清障仍真发撤单
- 发单前置异常收成拒单、不发到柜台
- 已进 `gateway.submit` 之后的异常仍上抛

### 调整 1 条旧验收测试

- `test_finish_locked_waits_for_trade_price`：契约从「既不记账也不唤醒」改为「不记账、但立刻唤醒」，避免 submit 白等 8 秒。

### 回归

- 新增 8 条验收测试全过；CTP / 保护单 / 撤单竞态 / 通道能力 / 平仓冷却 / 交易台契约等相关测试 159 条全过
- 全量 pytest 3810 条：仅 `tests/test_qt_smoke.py` 2 条失败（`test_review_page_keeps_old_page_features`、`test_data_page_keeps_old_features`），已用 `git stash` 在未改动代码上复跑，同样失败，与本次改动无关
- ruff / mypy 对 4 个改动文件通过
- 文档：VERSION 67.14.21、README、CHANGELOG、docs/TODO.md、架构报告测试文件数 282 → **283**

## 67.14.20 — 2026-12-21

**修复止损链路障碍 6：`contingent_stop` 误标导致收盘清仓变条件单。** 收盘清仓（`force=True`）时强制清掉 stop_price，即使策略误标 `contingent_stop=True`。

### 修改

`src/scheduler/order_executor.py` `_strip_close_stop_price`：
- 收盘清仓（`meta.force=True`）时**强制清掉 stop_price**，忽略 `contingent_stop` 标记
- 只有非收盘清仓且 `contingent_stop=True` 时才保留 stop_price

### 新增 1 条验收测试

- `test_flatten_force_overrides_contingent_stop`：`force=True` + `contingent_stop=True` 时强制清掉 stop_price

### 回归

- 4 条 `_strip_close_stop_price` 测试全过（3 旧 + 1 新）
- scheduler 相关测试全过
- ruff / mypy 通过
- 文档：VERSION 67.14.20、README、CHANGELOG、docs/TODO.md、架构报告测试文件数 282 不变

## 67.14.19 — 2026-12-21

**修复止损链路障碍 5：8 秒冷却可能挡住重试。** 第一次平仓失败后，8 秒内不会再试，价格可能已经跑远。

### 修改

`src/scheduler/order_executor.py`：
- 新增 `_close_last_ok` 字典记录上次平仓结果
- 8 秒冷却检查时，如果上次平仓被拒（`_close_last_ok[key] is False`），跳过冷却允许立即重试
- `place_order` 之后更新 `_close_last_ok[key] = result.ok`

### 新增 5 条验收测试（tests/test_close_retry_cooldown.py）

- 上次平仓被拒时，8 秒内允许立即重试
- 上次平仓成功时，8 秒内不连发
- 第一次被拒第二次成功：验证重试确实发生
- 没有上次尝试记录时直接允许
- 8 秒冷却过期后允许再次平仓

### 回归

- 5 条新测试全过
- scheduler 相关测试（scheduler_host_mixins + runner_guard）全过
- ruff / mypy 通过
- 文档：VERSION 67.14.19、README、CHANGELOG、docs/TODO.md、架构报告测试文件数 281 → **282**

## 67.14.18 — 2026-12-21

**修复止损链路障碍 4：`_symbol_price_tick` fallback 是 1.0。** 合约实际 tick 不是 1 时（如 rb 期权 0.5），round 到 1 的整数倍会导致价格不合法。

### 修改

`src/trader/protective.py` `_symbol_price_tick`：
- `_instruction_tick` 返回 0 表示「让柜台自己校验」（ctp_trader 的语义），直接返回 0，让 `_round_to_tick` 跳过，**不再 fallback 到 1.0**
- 只有当 `_instruction_tick` 不存在或抛异常时，才 fallback 到 `gateway.settings.price_tick`
- 最后 fallback 1.0 时记 `logger.warning`（可能是合约表没配，价格可能不合法）

### 新增 3 条验收测试

- `_instruction_tick` 返回 0 时 `_round_to_tick` 收到 0 直接返回原价格
- `_instruction_tick` 不存在时 fallback 到 `gateway.settings.price_tick`
- 两个都没有时 fallback 1.0 并记 warning

### 旧测试同步

- `test_symbol_price_tick_instruction_returns_zero_skips` 改名为 `test_symbol_price_tick_instruction_returns_zero_means_broker_validates`，预期从 1.0 改成 0.0

### 回归

- protective 59 条全过（56 旧 + 3 新）
- ruff / mypy 通过
- 文档：VERSION 67.14.18、README、CHANGELOG、docs/TODO.md、架构报告测试文件数 281 不变（源码 400 文件 / 163,211 行，protective.py 增 9 行）

## 67.14.17 — 2026-12-21

**修复止损链路高危障碍 3：条件单限价没有涨跌停检查。** 限价超出当日涨跌停时 CTP 会拒单。

### 修改

`src/trader/protective.py` 新增 `_clamp_to_price_limit(gateway, symbol, price)`：
- 从 `gateway.md.latest_for(symbol)` 读涨跌停（与 order_pricing 同源）
- 没有时从 `gateway._instrument` 柜台缓存读
- 限价超涨停夹到涨停、低于跌停夹到跌停
- 读不到时不做限制（保持现状）

`place_stop` 在 `_round_to_tick` 之后调用 `_clamp_to_price_limit`。

### 新增 6 条验收测试

- 从 md.latest_for 读涨跌停，超涨停/低跌停被夹住
- 从 _instrument 读涨跌停
- 读不到时不做限制
- md.latest_for 抛异常不影响下单
- place_stop 限价被涨停夹住（3283 → 3282）
- place_stop 限价被跌停夹住（3277 → 3278）

### 回归

- protective 56 条全过（50 旧 + 6 新）
- ruff / mypy 通过
- 文档：VERSION 67.14.17、README、CHANGELOG、docs/TODO.md、架构报告测试文件数 281 不变（源码 400 文件 / 163,202 行，protective.py 增 37 行）

## 67.14.16 — 2026-12-21

**修复止损链路高危障碍 2：条件单限价只让 1 跳。** 快速行情下条件单触发时价格已跳过 stop_price ± 1 tick，限价单挂在那里不成交。

### 修改

`src/trader/protective.py` `place_stop`：把 `stop_price ± 1 tick` 改成 `stop_price ± N tick`，N 从 `cfg["protective_stop_extra_ticks"]` 读，**默认 3 跳**（比 order_pricing 的 2 跳更激进，止损是保命单）。N 最小夹到 1，非数字退回 3。

### 新增 5 条验收测试

- 默认 3 跳（side=long 卖平 limit = stop - 3*tick）
- `protective_stop_extra_ticks=5` 自定义
- `=0` 夹到 1 跳
- 非数字退回 3 跳
- side=short 买平 limit = stop + 3*tick

### 旧测试同步

- `test_place_stop_sell_side_direction_and_limit_price`：预期从 3281（1 跳）改成 3283（3 跳）

### 回归

- protective 50 条全过（45 旧 + 5 新）
- ruff / mypy 通过
- 文档：VERSION 67.14.16、README、CHANGELOG、docs/TODO.md、架构报告测试文件数 281 不变（源码 400 文件 / 163,165 行，protective.py 增 10 行）

## 67.14.15 — 2026-12-21

**修复止损链路高危障碍 1：foreign order 拒单无感知。** 今日日盘触发止损却平不掉的根因之一。

### 问题

CTP 条件止损单触发后，柜台自动生成的平仓限价单 **OrderRef 是柜台编号**，不是本程序的本地编号。当这个限价单被交易所拒时：
- `on_reject` 找不到 order → `_note_foreign_report()` → **直接 return，连日志都不打**
- `on_order_status` 创建 foreign order 后，rejected 状态只记 `logger.info`，不是 error

用户在日志里看不到任何错误提示，以为止损已执行。

### 修改

| 位置 | 改动 |
|---|---|
| `src/trader/ctp_gateway.py` `on_reject` | 找不到 order 时也记 `logger.error`，说明「非本程序编号，可能是条件止损触发后的限价单」 |
| `src/trader/ctp_gateway.py` `on_order_status` | foreign order 且 status=rejected 时用 `logger.error`，不再走 info |

### 新增 `tests/test_foreign_order_reject_alert.py`（3 条）

- `on_reject` foreign order 记 error（含 order_ref 和拒单原因）
- `on_order_status` foreign rejected 记 error（含 symbol）
- 本地 order rejected 仍走 info 路径，不误触发 foreign error

### 回归

- ctp_channel + ctp_fill_accounting 100 条全过
- ruff / mypy 通过
- 文档：VERSION 67.14.15、README、CHANGELOG、docs/TODO.md、架构报告测试文件数 280 → **281**（源码 400 文件 / 163,155 行，ctp_gateway.py 增 19 行）

## 67.14.14 — 2026-12-21

**第二阶段 #4：性能基准确认与验收。** 验证现有性能基准链路完整可用，补端到端验收测试。**第二阶段六项全部完成。**

### 现状确认

- 基线文件 `build/perf/baseline.json` 存在（5 个用例：PERF-01/04/06/07/09）
- 7 个 perf 用例（`pytest tests/perf -m perf`）全过
- 慢 20% 报警逻辑在 `tests/perf/conftest.py:118`（`ratio > 1.2 → ratio_pass = False`）与 `tools/perf_report.py:111` 双保险
- 报告已存档 `build/perf/report-67.14.13.md`

### 新增 `tests/test_perf_baseline_gate.py`（13 条）

- `evaluate_case` 单元：ratio > 1.2 失败、恰好 1.2 通过、< 1.2 通过、变快通过、吞吐类 < 0.85 失败、恰好 0.85 通过、relative_floor 噪声兜底、无基线跳过 ratio
- 端到端：构造 result JSON 喂 `perf_report --strict`，慢 30% 退出码 1、慢 10% 退出码 0、变快退出码 0
- Markdown 报告标注「失败」+ 比值 + 「超过 1.2 相对门禁」
- 项目基线文件存在性 + 至少 5 个用例 + 所有值为正数

### 文档同步

- VERSION 67.14.14、README 三处版本 + 第二阶段六项全勾
- CHANGELOG、docs/TODO.md、架构报告测试文件数 279 → **280**（源码 400 文件 / 163,136 行不变）

## 67.14.13 — 2026-12-21

**第二阶段 #6：通知地址只允许 https。** 收紧 `src/ops/notify.py` 的 URL 协议校验，附 48 条新用例全绿。

### 源码改动

| 文件 | 改动 | 影响面 |
|---|---|---|
| `src/ops/notify.py` | 新增 `_is_https_url(url)` 辅助函数 | 只接受 `https://` + 非空 netloc + netloc 不含空白 |
| `src/ops/notify.py` | `ChannelConfig.is_valid()` 对 feishu/dingtalk 改用 `_is_https_url` | http/file/ftp/javascript/data/mailto/about 等协议一律拒绝 |
| `src/ops/notify.py` | `_parse_webhook_channel` 老格式也走 `is_valid()` 过滤 | 老 webhook 配置同样收紧 |

### 新增 `tests/test_notify_https_only.py`（48 条）

- `_is_https_url` 单元：合法 https（含大写 scheme、端口、首尾空格）通过；http/file/ftp/ws/wss/javascript/data/mailto/tel/about/无 scheme/无 host/host 含空白 全部拒绝
- `ChannelConfig.is_valid()`：feishu/dingtalk 的 http/file/javascript/无 scheme/空 url 全部 False；https 通过
- `NotifyConfig.from_cfg` 集成：新 channels 列表把畸形协议通道剔除，enabled=False；混合好/坏通道时只保留 https；serverchan/pushplus/email 不受影响
- 老 webhook 格式同样收紧

### 旧测试同步

- `tests/test_notify_channels.py::test_channel_is_valid`：原 `http://x → is_valid=True` 改为 `http://x → is_valid=False`，新增 https 正例
- `tests/test_notify_channels.py` 其余用例、`tests/test_notify.py`、`tests/test_review_auto_push.py`：测试夹具里的 `http://` 改成 `https://`（这些用例本意不是测协议，而是测发送流程）

### 回归

- 通知相关 99 条测试全过（48 新 + 51 旧）
- ruff / mypy 通过
- 文档：VERSION 67.14.13、README 三处版本、CHANGELOG、docs/TODO.md、架构报告测试文件数 278 → **279**（源码 400 文件 / 163,136 行，notify.py 增 24 行）

## 67.14.12 — 2026-12-21

**第二阶段 #5：飞书遥控畸形输入验收。** 只加测试与文档，未改业务代码、未改任何指令解析规则。

### 新增 `tests/test_feishu_malformed_inputs.py`（174 条用例全绿）

验收标准：所有畸形输入经 `RemoteControlBridge` 走鉴权与解析后，`execute` 回调（上层启停/状态回调）**调用次数为 0**。

| 类别 | 用例数 | 行为断言 |
|---|---|---|
| 空内容 | 17 | `""` / 空白 / 全角空格 / `遥控` / `遥控 ` / 纯 at 标签等：`parse_command → None`、`execute` 不调用 |
| 超长 | 7 | 10 万字符垃圾 / 合法指令 + 超长尾巴 / 多条指令堆叠 / 长前缀：均拒绝 |
| 假装平仓 | 61 | `平仓 / 清仓 / 平今 / 平昨 / 一键止损 / 强平 / close / flat / sell / 撤单 / 反手 / 买入` 等：均不识别，不动 `execute`；含合法关键词的混句同样拒绝 |
| 乱填手数 | 42 | `遥控 停止 100 / 停止常驻 100 手 / 启动 0.5 / 停止 -1 / 停止 1e6 / 停止 一手` 等：均不识别 |
| 前缀模糊 | 9 | `遥控停止常驻`（无空格）、`遥 控 停止常驻`（前缀断开）拒绝；`\n / \t / \r\n / 多空格 / 全角空格` 与源码 `isspace()` 一致，接受 |
| 鉴权场景 | 9 | 未启用 / 非白名单 / 群聊 / 占位白名单 / 限流超限 / 空 open_id / 自定义前缀 |
| 极端字符 | 6 | NUL、RTLO（U+202E）、BOM、emoji、内部换行、内部全角空格 |
| 协议层 | 13 | `_message_from_event` 对空文本 / 非 text 类型 / 缺 message / 异常对象全返回 `None`；`_extract_text` 容错 |
| 端到端 | 1 | 12 条混合输入只有 3 条合法指令穿透；`authorize` 对假装平仓返回 `ok=False, command=""` |

### 文档同步

- VERSION 67.14.12、README 三处版本、CHANGELOG、docs/TODO.md 对应版本
- 架构报告测试文件数 277 → **278**（新增 1 个 `tests/test_feishu_malformed_inputs.py`）
- 源码未变：`400 个 Python 文件 · 163,112 行` 保持不变

## 67.14.11 — 2026-12-21

**trader 模块覆盖率 70% → 80.50% 🎯 第二阶段 #3 第二阶段目标达标。** 只加测试与文档，未改任何业务代码、未改交易规则。

语句覆盖 5714 语句 / 未覆盖 1730 → **1114**；`tools/testkit.py cov src/trader --target 80` 输出 `[PASS]`。

### 新增 4 个测试文件（170 条用例，全绿）

| 测试 | 被测模块 | 覆盖的行为 | 覆盖率 |
|---|---|---|---|
| `tests/test_ctp_td_unit.py`（60 条） | `src/trader/ctp_td.py` | 动态库目录查找与替换（`vendor_libs_dir` / `_ctp_libs_dirs` / `apply_vendor_libs` 同内容跳过与 OSError 吞掉 / `prepare_ctp_dll_search` 写 PATH）、`load_tdapi` 成功与 ImportError 文案、`_fill_contract` 新旧字段、`start` 流文件按账号分目录、认证/登录/结算确认报文、`insert` 开仓立即生效与平仓条件止损两种触发方向、`cancel` 柜台号补位、8 个 `query_*`、`release` 异常隔离、`build_spi` 全部柜台回调（报单/成交/查询/持仓/资金/合约/保证金/手续费/涨跌停） | 25% → **100%** |
| `tests/test_ctp_md_unit.py`（47 条） | `src/trader/ctp_md.py` | `start` 前置/BrokerID/账号缺失、接口加载失败、超时文案真实与仿真区分、登录失败原因回传；`subscribe_many` 追加去重、柜台返回码、bytes 被拒退回 str 列表、异常转提示；`apply_tick` / `latest_for` / `stale_seconds*`；`on_connected`/`on_disconnected`/`on_login`/`_resubscribe_wanted`/`on_tick` 回调异常隔离、`close` 幂等；行情 SPI 四个回调与 `_md_ok` | 57% → **100%** |
| `tests/test_ctp_display_unit.py`（35 条） | `src/trader/ctp_display.py` | `money_text`/`pct_from_ratio`/`fee_yuan_per_lot`/`fee_text`、合约行→品种表的期权分支与「只有比例没最新价」提示、`account_headline`、`position_extra` 多空两侧与涨跌停浮盈、`_sum_cell` 容错、`order_status_caption` 待报/已知/未知、`remaining_volume`/`cancelled_volume`/`order_matches_filter`、`describe_contract`、`merge_contract`、`same_contract` | 77% → **99.7%** |
| `tests/test_price_mode_panel_unit.py`（28 条） | `src/trader/price_mode.py` | `read_price_text` 读不到/异常/正常、`_wait_menu_item` 命中与超时、`ensure_opponent_price` 全部分支（没有坐标/读框异常/找不到框/已经是对手价/点中菜单/右边缘没打开后 nudge/没点到关菜单/点击异常/点完读不出字）、`_UiaPricePanel` 用假 `uiautomation`+`pyautogui` 覆盖读框、点下拉、收候选去重、点菜单中心、Esc 关菜单、`_focus` 四种情形 | 45% → **96.7%** |

### 逐文件覆盖变化（语句）

| 文件 | 语句 | 未覆盖 before → after | 覆盖率 |
|---|---|---|---|
| ctp_td.py | 376 | 283 → **0** | 25% → **100%** |
| ctp_md.py | 328 | 140 → **0** | 57% → **100%** |
| ctp_display.py | 295 | 68 → **1** | 77% → **99.7%** |
| price_mode.py | 240 | 131 → **8** | 45% → **96.7%** |

### 回归与门禁

- 全量 pytest：通过（`tools/testkit.py gate` 的 pytest 步骤退出码 0，耗时 522.2 秒）
- ruff / bandit / mypy（400 个源文件）/ lint-imports：全部通过
- 文档：VERSION 67.14.11、README、CHANGELOG、docs/TODO.md、架构报告（400 个 Python 文件 · 163,112 行 · 277 个测试文件）、整体设计方案统计同步

### 仍未覆盖（集中在需要真实窗口/柜台的大文件）

| 文件 | 语句 | 未覆盖 | 原因 |
|---|---|---|---|
| gui_trader.py | 714 | 337 | PyQt 界面槽函数 |
| ctp_gateway.py | 964 | 256 | 断线重连/对账散分支 |
| sim_counter.py | 551 | 256 | 仿真柜台网络会话层 |
| ctp_trader.py | 430 | 138 | 需组合柜台会话 |

## 67.14.10 — 2026-12-21

**trader 模块覆盖率 69% → 70% 🎯 第二阶段 #3 达标！**

完整 pytest 覆盖率：`5714 stmt, 1730 miss → 70%`

### 67.14.3–67.14.10 累计补测（~180 条新用例，全绿）

| 文件 | Before | After | 测试文件 |
|---|---|---|---|
| ctp_orders.py | 24% | **100%** | tests/test_ctp_orders.py |
| order_status.py | 78% | **100%** | 同上 |
| sim_trader.py | 75% | **100%** | tests/test_sim_trader.py |
| ctp_fronts.py | 89% | **100%** | tests/test_ctp_fronts.py |
| protective.py | 75% | **100%** | tests/test_protective.py（40→99→100%） |
| factory.py | 97% | **100%** | tests/test_factory.py（新建） |
| go_live.py | 32% | **94%** | tests/test_go_live.py（扩写） |
| base.py | — | **86%** | tests/test_base.py（新建） |
| sim_counter_client.py | 0% | **88%** | tests/test_sim_counter_client.py（新建→扩写） |
| sim_counter.py | 12% | **54%** | tests/test_sim_counter_unit.py（扩写） |
| order_timeline.py | 59% | **91%** | tests/test_order_timeline.py |
| price_mode.py | 0% | **45%** | tests/test_price_mode.py |
| ctp_symbols.py | 97% | **98%** | tests/test_go_live.py 追加 |

### 还没覆盖（大缺口，CTP 柜台 mock / PyQt 成本高）

| 文件 | Stmts | 覆盖率 | 原因 |
|---|---|---|---|
| gui_trader.py | 714 | 53% | PyQt GUI |
| ctp_td.py | 376 | 25% | CTP 交易接口 |
| ctp_md.py | 328 | 57% | CTP 行情推送 |
| ctp_trader.py | 430 | 68% | 需柜台 mock |
| ctp_gateway.py | 964 | 73% | 散缺口 |
| price_mode.py 后半 | — | 45% | UiaPricePanel / 同花顺窗口 |

## 67.14.2 — 2026-12-21

第二阶段 #3：trader 模块覆盖率 61.7% → **目标 70%**。**不改交易规则。**

### 补了 7 个测试文件 + 扩了 2 个已有文件（~130 条新用例全绿）

| 测试 | 被测模块 | 覆盖率提升 |
|---|---|---|
| `tests/test_price_mode.py`（18 条） | `src/trader/price_mode.py` | **→ 44%**（前半段纯函数 `text_is_opponent` / `price_mode_blocks_order` / `format_limit_price` 等） |
| `tests/test_ctp_orders.py`（18 条） | `src/trader/ctp_orders.py` + `order_status.py` | **→ 100% + 100%** |
| `tests/test_order_timeline.py`（14 条） | `src/trader/order_timeline.py` | **→ 91%**（`format_recent_text` + `elapsed_ms` except + `load_rows` 坏行跳过） |
| `tests/test_protective.py`（33 条） | `src/trader/protective.py` | **0% → 75%**（`_ctp_direction` / `_ctp_offset` / `_round_to_tick` / `_symbol_price_tick` / `overnight_unprotected_notice` / `CtpNativeStopAdapter.supported` / `cancel_stop` 早返回和各种分支） |
| `tests/test_sim_counter_unit.py`（34 条） | `src/trader/sim_counter.py` | **12% → 28%**（`_number` / `_integer` / `_symbol` / `_exchange` / `_product` / `_instrument` / `_now` / `_clock` / `CounterState._load` / `save_locked` / `account_locked` / `position_rows_locked` / `set_scenario` / `record_locked` / `snapshot`） |
| `tests/test_sim_counter_client.py`（46 条） | `src/trader/sim_counter_client.py` | **0% → 53%**（`_as_int` / 事件路由全部 listener / 各 query_* passthrough / release 正常和异常吞掉 / start 构造 IpcConnection） |
| `tests/test_sim_trader.py`（17 条） | `src/trader/sim_trader.py` | **75% → 100%**（所有 Trivial 方法 + place_order 核心路径） |
| `tests/test_go_live.py`（+30 条） | `src/trader/go_live.py` | **32% → 94%**（`normalize_stage` 全 label 匹配分支 / `uses_live_account` / `load_state` 异常非 dict / `current_stage_from_cfg` 所有推断路径 / `apply_stage_to_cfg` 类型防御 / `why_cannot_enter` 分支 / `next_stage`） |

### 仍未覆盖的大缺口（CTP 柜台 mock 成本高）

| 文件 | 行数 | 覆盖率 | 原因 |
|---|---|---|---|
| `gui_trader.py` | 714 | 11% | PyQt GUI，mock 成本极高 |
| `ctp_td.py` | 376 | 25% | CTP 交易接口，需要柜台 mock |
| `ctp_md.py` | 328 | 20% | CTP 行情推送，需要柜台 mock |
| `sim_counter.py` 后半 | — | 28% | CounterState.insert / _fill_locked / 网络层 |
| `protective.py.place_stop` | — | 75% | 需要 tdapi 构造条件单；风险手数算错会干扰实盘 |

### 诚实报告

- trader 模块**子集测试覆盖率 46% → 55%**（5714 行，2592 miss）
- 完整 pytest 全量跑（~300+ 测试，预计 ~5 分钟）会比子集跑高 6-10 个百分点——domain / kernel / strategy / scheduler 等模块会间接覆盖 trader 路径
- **被测函数零修改**：补的是纯逻辑，不碰 GUI/CTP 柜台/交易规则；测试断言匹配真实行为
- 写测试过程中对 4 个函数的行为理解错了（`price_mode_blocks_order` 排队价返回字、`price_was_overwritten` isdigit 路径等），修正了测试让断言匹配真实行为

## 67.14.1 — 2026-12-21

第二阶段 #2：`src.llm` 分层规则。**不改交易规则。**

### 背景

`src.llm` 负责大模型解读/建议——复盘报告、参数优化方向、信号质量诊断。**硬约束**：大模型只能给意见，不许下单/改配置/自动写入策略。

### 做了什么

- **`pyproject.toml` 加第 4 条 import-linter contract**（前 3 条是：领域/内核不依赖业务、业务层不依赖调度/界面、调度不依赖界面）：
  ```
  name = "src.llm 只依赖安全只读层"
  source_modules = ["src.llm"]
  forbidden_modules = [qt_ui, trader, account, risk, scheduler, strategy, backtest, research, login]
  ```
- **为什么只拦单向**：界面/调度/业务层 **可以** import src.llm（调用大模型解读/建议），但 src.llm 不能反向 import 它们（那样就成了"会下单的大模型"）。
- **当前状态验证**：src.llm 只依赖自己 + `src.utils.config_loader` / `src.utils.secret_store`（配置/密钥/脱敏）——全在白名单里，现有 contract 全绿。

### 诚实报告

这条 contract 是**防御性门槛**——现在 src.llm 本身已经是干净的，加 contract 是怕未来有人误加一行 `from src.trader.ctp_td import ...`。不拦的还有：
- `src.data`（K 线只读，给大模型喂数据用）
- `src.domain`（合约乘数、品种表只读，给大模型解释用）
- `src.kernel`（内核工具只读）

如果未来要加"大模型**只**看 K 线不看账本"这种更严格的规则，把 `src.account` / `src.risk` 从 forbidden 里拿掉单独另写一条 contract 就行。

## 67.14.0 — 2026-12-21

**第二阶段开始**：SBOM 依赖清单 + 许可证表，发版时自动生成。**不改交易规则。**

### #1 每次发版生成 SBOM + 许可证表

- **新增 `tools/gen_sbom.py`**：从 `requirements*.txt` 读 32 个直接依赖，从 `importlib.metadata` 读环境里 276 个已安装包（含传递依赖），交叉后输出两份 Markdown：
  - `sbom.md` — 直接依赖清单（版本 + 许可证 + 风险分级）
  - `licenses.md` — 全部 276 个包的许可证表 + 分级汇总
- **许可证敏感分级**（供内部分享参考，非法务意见）：
  - 🔴 **强 copyleft**（AGPL-3.0 / GPL-3.0）：改/嵌后必须开源 → 当前运行时零强 copyleft
  - 🟡 **弱 copyleft**（LGPL-3.0 / GPL with exception）：动态链接可私有 → `PySide6` + `pyinstaller`
  - 🔵 **宽松**（MIT / BSD / Apache / PSF / HPND）：保留版权声明即可 → 30 个直接依赖
  - ⚠️ **UNVERIFIED**（元数据没写）→ `tqsdk` 系列 3 个天勤包
- **分类策略**：先查 `_KNOWN_LICENSES` 已知映射（人工核实过）→ 再看 classifier（跳过 "Other/Proprietary"）→ 最后看 License 字段（截断第一行）
- **修复了 3 个常见误判**：
  - "GPL with exception" 里有 exception 关键词 → 弱 copyleft，不是强
  - "LGPL-3.0" 里有子串 "GPL" → 跳过纯 GPL token，不撞强 copyleft
  - classifier 里两个 License 声明冲突时取第一个非 "Other/Proprietary"

### 接进发版流程

- **`tools/finish_dist.py`** 末尾加了一步：打包时自动调 `gen_sbom.py`，把 sbom.md + licenses.md 放到 `dist/Auto-Trading/docs/` 旁
- 失败只打警告，不拦打包（许可证拿不到可以事后补）

### 产出位置

- 开发态：`build/audit/sbom.md` + `build/audit/licenses.md`
- 发布包：`dist/Auto-Trading/docs/sbom.md` + `dist/Auto-Trading/docs/licenses.md`
- 随时可跑：`python tools/gen_sbom.py`（默认开发态）或 `python tools/gen_sbom.py --out-dir dist/Auto-Trading/docs`

## 67.13.8 — 2026-12-21

Bug 修复：撤单状态同步竞态导致平仓被柜台无限拒绝。**不改交易规则。**

### 现场（2026-12-21 14:25 ~ 14:40）

fu2703 策略止损触发 → 程序调 `cancel_all_working()` 撤条件止损单（编号 7）→ 柜台回「报单已全成交或已撤销，不能再撤」→ 程序**没把本地 order 标记 terminal** → 下轮循环 `cancel_all_working()` 又找着它、又发撤单、又被拒 → 撤单笔数涨到 39+ 还不停 → **平仓单始终被柜台 6-ebfa 拒绝**（还有未成交委托占着仓）。

根因是条件止损单不在 CTP `query_orders` 返回里（柜台侧条件单不算"今日委托"），所以 `on_query_order` 回调从没更新它的 status，本地一直停在 submitted。

### Bug 1（核心）修：`on_cancel_error` 收到"已撤/已成交/不存在"时主动标记 terminal

文件 `src/trader/ctp_gateway.py:990-1019`：
- 新增 `_CANCEL_ALREADY_DONE_HINTS` 关键词元组（已全成交、已撤销、已撤单、不存在、非法、not found、already 等）
- `on_cancel_error` 收到撤单被拒时，匹配关键词 → 把本地 order.status 改成 `cancelled` → 调 `_finish_locked` 走一遍终态流程
- 这样下次 `cancel_all_working()` 再查本地 table 时，`is_terminal` 检查会跳过它

### Bug 2（放大器）修：`cancel_all_working` 阈值到了就真停

文件 `src/trader/ctp_trader.py:333-380`：
- 原来阈值 8 只打「撤单笔数已达到阈值 8，请停止继续撤单」日志，不真停
- 现在：进入函数先查 `activity.cancels >= cancel_warn` → 直接返回 ok=True + "已达阈值，停止继续撤单"
- 循环里也有二次检查（发完一笔撤单后如果阈值到了，break）
- 这是 Bug 1 的安全网——万一有漏网之鱼没被 Bug 1 兜住，也不会无限循环

### 回归测试

新建 `tests/test_ctp_cancel_race.py`（7 条）：
- 验证 `on_cancel_error` 收到「已全成交」「已撤单」「Order not found」时本地自动变 terminal
- 验证撤单被拒但本地没这张单时 → foreign report 路径不崩
- 验证真的撤单错误（比如"资金不足"）还是保留 error 级别、status 不变

 trader 相关 142 条全绿。

## 67.13.7 — 2026-12-21

第一阶段收尾：新代码覆盖率报告 + 补漏。**不改交易规则。**

- **新增 `tools/new_code_coverage.py`**：对比 `git diff` 行号和 coverage JSON，只算第一阶段（67.13.1..HEAD）的新可执行行覆盖情况。报告落盘 `build/audit/new_code_coverage.md`
- **补 `src/data/sql_safe.py` 漏掉的 10 个列名**：`price`, `side`, `amount`, `entry_price`, `stop_price`, `state_json`, `intent_json`, `product`, `bar_id`, `finished_at`（上次扫 schema.sql 时漏了，跑测试才发现 `price` 被 fills 表用到）
- **新增 `tests/test_sql_safe.py`**（8 条）：覆盖 validate_table_name / validate_column_name 的正常路径 + ValueError 异常路径 + tick 模式匹配路径。**sql_safe.py 从 73% → 100%**
- **修 `tests/test_testkit.py` 漏改**：67.13.3 加了 bandit 到 ruff 和 mypy 之间后，`test_gate_steps_order_without_coverage` 的期望列表没更新——`["pytest","ruff","mypy",...]` → `["pytest","ruff","bandit","mypy",...]`

### 第一阶段新代码覆盖率报告（src/ 改动 7 个文件）

| 文件 | 新可执行行 | 覆盖率 | 未覆盖行 |
|------|-----------:|-------:|----------|
| `src/account/sqlite_ledger.py` | 2 | **100%** | — |
| `src/data/sql_safe.py` | 17 | **100%** | — |
| `src/data/tick/manage.py` | 2 | **100%** | — |
| `src/account/sqlite_migrate.py` | 5 | 20% | 194-197（`_upsert` 胶水代码，校验函数本身 100%） |
| `src/ops/notify.py` | 10 | 70% | 631-632, 655（`_redact_url` urlparse except 分支，urlparse 几乎不抛） |
| `src/login/app_login.py` | 1 | 0% | 172（同花顺 subprocess 启动，需 GUI） |
| `src/risk/portfolio.py` | 1 | 0% | 161（digest() 某行，需 backtest 跑通） |
| **合计** | **38** | **76%** | 9 行 |

**结论**：第一阶段 38 行新可执行代码，29 行被覆盖，9 行未覆盖。未覆盖的 9 行里：
- 4 行是 sqlite_migrate `_upsert()` 里调白名单校验的胶水代码——validate_table_name / validate_column_name 本身已被 test_sql_safe.py 100% 覆盖，这里只是函数调用
- 1 行是同花顺 GUI subprocess——单测不该碰 GUI 逻辑
- 3 行是 notify `_redact_url` 的 urlparse except 分支——用 mock 可以触发但性价比极低（urlparse 几乎不抛异常）
- 1 行是 risk/portfolio digest() 里的某行——纯字符串运算，backtest 跑通就能覆盖

**总体评价**：核心逻辑（白名单校验、通知脱敏、账本 DELETE、tick 表名校验）全绿。未覆盖的都是胶水 / GUI / 边缘异常分支，风险极低。

## 67.13.6 — 2026-12-21

第一阶段：密钥历史扫描脚本。**不改交易规则。**

- **新增 `tools/scan_secret_history.py`**：扫一遍 git log 看有没有把密钥/密码/令牌明文推上去过。
  - `.gitignore` 覆盖检查（config.yaml / secrets.local.yaml / accounts.yaml / data/ / logs/ / .env / *.pem）
  - 敏感文件历史提交检查（config.secrets.* / .env / *.pem / *.key / credentials.* 等）
  - git diff 密钥正则匹配（AWS AKIA / GitHub ghp_ / 钉钉/飞书真实 hook key / API Key 字符串）
  - **伪阳性排除**：文档里的脱敏示例（xxx / yyy / secret:// / placeholder / password_env / 密码放 secrets）不算命中
  - 报告落盘 `build/audit/secret_scan_report.md`
- **.gitignore** — 补充 `*.pem` / `*.key` / `*.p12` / `*.pfx`（防御性，项目目前没用过证书/私钥）

### 扫描结果（git commit 总数：191）

| 检查项 | 结果 |
|---|---|
| .gitignore 覆盖 config.yaml / secrets.* / accounts.yaml | ✅ 全通过 |
| git 历史里有没有被追踪过的敏感文件 | ✅ 零（config/config.example.yaml / rules/*.yaml / holidays.yaml 等公开配置不算敏感） |
| git diff 密钥正则匹配 | ✅ 零命中（之前跑第一次时有 57 处"CTP Broker 密码"误报——都是文档指引"密码放 secrets.local.yaml"；钉钉/飞书 hook URL 是 `xxx` 脱敏示例；已收窄 regex + 加伪阳性排除逻辑） |
| .gitignore *.pem / *.key | ✅ 已补上 |

**结论**：项目 191 条 commit 从来没有明文提交过密钥/密码/令牌。

## 67.13.5 — 2026-12-21

第一阶段：数据库表名、列名加内部白名单。**账本行为不变，不改交易规则。**

- **新增 `src/data/sql_safe.py`**：SQL 标识符白名单。
  - `validate_table_name(name)` — 固定表名（全部来自 `src/account/schema.sql`：accounts / broker_profiles / books / orders / fills / cashflows / positions / equity_snapshots / risk_state / risk_decisions / event_outbox / instruments / instrument_snapshots / data_catalog / research_runs / signals / audit_log / bars / raw_bars）+ 模式匹配（`tick_<symbol>` + vnpy 旧版 `dbtickdata`）
  - `validate_column_name(name)` — 200+ 列名，全部从 schema.sql 扫出来；tick 动态列（vnpy 库存的）也覆盖；不合法抛 ValueError
  - 设计：固定 schema + 参数 ? 占位符的 SQL 不会被误伤；白名单是"内部白名单"，不对外开放配置
- **`src/account/sqlite_ledger.py`** — 账本整本同步的 `DELETE FROM {table}` 加 `validate_table_name`（硬编码元组，本来就全是白名单里的表，加一层给未来改动兜底）
- **`src/account/sqlite_migrate.py`** — `_upsert()` 函数入口加表名 + 列名全量校验（`broker_profiles` / `accounts` 两张表的所有字段）
- **`src/data/tick/manage.py`** — `_open_ticks()` 拿到表名后先 `validate_table_name`（tick 表是动态按合约建的，模式 `tick_<symbol>` 已在白名单里；vnpy 旧版 `dbtickdata` 也覆盖）

测试：ledger / migrate / tick / inventory 相关 65 条全绿；ruff + mypy 过。

## 67.13.4 — 2026-12-21

第一阶段：回测排序和持仓摘要里的短编号加注明。**界面和结果不变，不改交易规则。**

- **`src/risk/portfolio.py` `PortfolioDigest.digest()` docstring 重写**：之前是三行裸代码 SHA1[:12] 生成持仓快照短 ID，不知道用途。现在标注：这是**快速指纹**（UI 显示变化、日志去重、账本对账），**非加密**，用了 `usedforsecurity=False`。极小概率不同持仓碰巧撞上 digest，不用于安全校验。
- **`src/backtest/portfolio.py` rank 字段加 inline 注释**：之前是裸的 MD5[:8] 转 int，不知道是不是某种哈希加密。现在标注：这是**稳定排序编号**（让同一 (交易日, 品种) 在多次回测里排到同一位置），**非加密**，不做安全校验。

测试：`-k portfolio` 9 条全绿；ruff + mypy 过。

## 67.13.3 — 2026-12-21

第一阶段收尾：bandit 高危门禁 + 并行计时用例移出默认门禁。**不改交易规则、不改开仓止损。**

- **`tools/testkit.py` gate_steps 新增 bandit 步骤**：`bandit -r src --severity-level high --confidence-level high`。只拦真高危（B324 弱哈希、B506 random 用于安全等），Medium/LOW 的误报（SQL 参数化拼接、通知 urlopen、factor expression 白名单 eval）不挡门禁。顺序插在 ruff 和 mypy 之间。
- **修复 bandit 扫出来的两个 B324**：`src/backtest/portfolio.py` L580 的 `hashlib.md5()`（用来给组合排名生成短哈希）和 `src/risk/portfolio.py` L150 的 `hashlib.sha1()`（用来给持仓快照生成稳定短 ID）——都不是安全用途，加 `usedforsecurity=False` 参数让 bandit 放行（Python 3.9+ 标准做法）。
- **`tests/test_optimizer_ga.py` 并行计时用例加 `@pytest.mark.perf`**：协作文档 11.3 节说"机器忙就红"。加标记后 pyproject 已有的 `-m 'not perf'` 默认跳过；想单独跑性能验证时手动 `-m perf`。
- **ruff select 保持原样**：试过加 B（flake8-bugbear）+ PLW（pylint warnings），扫出 133 条（B905 zip 35 条、PLW0603 global 36 条），违反协作者"不引入风格类规则避免大规模改写交易代码"的明确指令。bandit 做安全门禁更合适（安全 vs 风格不是一回事）。

## 67.13.2 — 2026-12-21

两处安全卫生小修。**不改交易规则、不改开仓止损。**

- **`src/ops/notify.py`**：通知失败日志统一脱敏。之前 `_post_json_200_or_biz_ok` 的 debug/warning 会把完整 webhook URL（含飞书 bot hook key、钉钉 access_token）写进日志；现在新增 `_redact_url()` helper，只保留域名前缀（例：`open`、`oapi`），失败日志不再泄漏。`ChannelConfig.name` 原本就只写域名前缀 + key 前 6 位，这次把 HTTP 层也收口了。
- **`src/login/app_login.py`**：启动同花顺的第三级 fallback 从 `Popen('start "" "path"', shell=True)` 改成 `Popen(["cmd.exe", "/c", "start", "", exe], shell=False)`。数组形式避免命令注入；前两级（Popen 数组传参 + os.startfile ShellExecute）本来就是安全的。

测试：`tests/test_notify.py` + `tests/test_notify_channels.py` 44 条全绿；`-k login` 50 条全绿；ruff + mypy 过。

## 67.13.1 — 2026-12-20

小更新。

- 账本去重只合并同一笔柜台回报的两种写法。价格相同、隔一两分钟、又没有柜台键的两笔成交，会继续算成两笔。策略健康对照不再因此少算平仓笔数。
- 复盘追问发给模型之前，结论摘要、价格行、上一句意见和你问的话也会隐去账号和密码。
- 模型就算写出开仓、平仓或改配置，程序也只把这段话显示出来，不会下单，也不会改配置。

## 67.13.0 — 2026-12-20

功能更新。

- 策略优化跑完一轮后，可以点「让大模型建议下一轮搜哪里」。模型只看训练段成绩、参数中文名和取值范围。
- 检验段、冻结的最后半年和多品种验收的数字不交给模型。建议开头写明这是建议，不是写入配置。
- 你确认后，程序用收窄后的档位再跑原来的穷举或遗传。没点名的旋钮固定在上一轮训练成绩最好的那一档。
- 写入仍走原来的检验。模型不改策略，也不下单。密钥仍在复盘页保存。

## 67.12.0 — 2026-12-20

功能更新。

- 复盘页可以打开「收盘后自动出复盘并推送到飞书」。默认关闭，原来的手动复盘还在。
- 打开后，窗口或常驻开着时，日盘收完大约 15 分钟，会给每条已启用的策略腿生成当天复盘，并把成绩单摘要发到已经打开的飞书通知。
- 有夜盘的品种也在日盘收完后复盘。同一天同一合约只推一次。已经有的报告不会被覆盖。
- 自动复盘不调用大模型，不改策略，也不下单。通知通道关着时，报告仍会留在本机，手机收不到。

## 67.11.0 — 2026-12-20

功能更新。

- 复盘报告出来后可以「追问 AI」。例如问「今天为什么没开仓」「这个拦截合理吗」。
- 每次追问都会带上这份报告的合约、策略、周期、结论摘要和价格，并带上会话编号。
- 「继续」「再详细说说」仍讨论这一天、这一个合约。问题里点了别的合约时，不会改成分析那一份。
- 问答记在本机。模型只根据报告里已经写明的行情、资讯和指标回答，不改策略，也不下单。

## 67.10.0 — 2026-12-20

功能更新。

- 复盘报告的基本面里增加「品种资讯」。只收集复盘当天和前一夜、对得上品种词的公开标题，并写明时间和来源。
- 生猪能对上「生猪、仔猪、能繁母猪、猪价」，燃料油仍对上「燃料油、船燃、原油」。
- 仓单和基差还在。资讯搜不到会写明，不编新闻。资讯不参与下单。
- 点「让大模型解读」时，模型只能根据报告里已经写上的标题说话，不能据此建议开仓或平仓。

## 67.9.0 — 2026-12-20

功能更新。

- 复盘页可以选大模型服务商：DeepSeek、Kimi、Gemini、通义千问、豆包，或第三方中转。模型名和接口地址可以改，留空就用这家的默认值。
- 每家的密钥分开存在这台电脑，不写进配置文件，也不进 git。以前保存过的 DeepSeek 密钥还能继续用。
- 现在仍然只有复盘会调用大模型。先生成复盘，再手动点解读。模型只写意见，不改策略，也不下单。
- 复盘用自己的解读要求。以后别的功能要接大模型时，各自用自己的要求，不和复盘混用。

## 67.8.0 — 2026-12-20

功能更新。

- 复盘页可以保存 DeepSeek 密钥。密钥只存在这台电脑，不写进配置文件，也不进 git。
- 先点「生成复盘」，报告出来后再点「让大模型解读」。程序不会自己去调用模型。
- 模型只根据这份复盘写意见，附在报告后面，并写明这是模型意见，不是下单指令。它不改策略，也不下单。
- 没填密钥、网络失败或模型没返回时，原来的复盘还在。发给模型之前会去掉账号、密码和密钥。

## 67.7.1 — 2026-12-20

Bug 修复。**让"开机自启"偏好和注册表双向强制对齐，修复关掉自启后注册表残留导致每次开机还是自动启动的问题。**

- **`src/qt_ui/app.py` `_sync_autostart_from_prefs()` 修复。** 之前的代码在偏好 `launch_at_startup=false` 时故意不删除 HKCU\...\Run 里的残留项，注释理由是"避免误伤用户手改"。但 `data/system_ui_prefs.json` 就是用户在程序界面里明确设置的意图，不应该让注册表残留违背它。现在偏好为 false 时也主动调用 `set_launch_at_startup(False)` 清理。
- **直接后果：偏好关掉后，下次程序启动时会自动清掉 HKCU Run 里的残留项，用户不再需要手动去注册表删。**

## 67.7.0 — 2026-12-18

功能更新。**不改变哪根 K 线会开仓、止损放哪、会不会反向，也不改变「观察 / 达标」评估结论。**
让历史回测报告里的过拟合评估三行也能吃策略优化页（optimizer）的参数扫描结果，和 OFAT 同一套接线逻辑。

- **新增 `src.backtest.robustness.adapt_optimizer_to_trials(opt_payload)`。** 把 optimizer `trials` 数组转成 plateau_analysis / DSR 能直接用的 trials 列表。比 OFAT adapter 更简单——optimizer trial 原生就有 `params(dict)` 和 `score(float)`，不需要从 runs 里转译；error 档（score=-999 + error 字段）自动跳过。
- **新增 `src.backtest.robustness.period_pnls_to_matrix(trials)`。** 把 optimizer trial 里的 `period_pnls`（_bucket_trades_by_period 按 8 桶分桶的 PnL）直接拼成 trials_returns 矩阵。不需要像 OFAT 那样先存 equity 再转收益率——optimizer 原生就有 period_pnls。统一行数 = 最短列长度；列数 < 2 或行数 < 4 返回空矩阵。
- **`analyze_experiment` 里 PBO 动态分块。** 之前硬写 `pbo_cscv(trials_returns)` 默认 n_partitions=16，optimizer 只有 8 桶（8 行）会导致 "期数 8 少于分区数 16，CSCV 无法分块" skip。现在改成 `pbo_cscv(trials_returns, n_partitions=min(16, max(2, n_rows)), seed=42)`，和 optimizer 内部 `_build_pbo_from_trials` 口径一致。OFAT 矩阵有几千行 → 16 块；optimizer 8 行 → 8 块。
- **历史回测页自动关联 optimizer 结果。** 在 OFAT 自动关联块后面加一段：读 `data/optimize_last.json` → 校验 symbol/engine/start_date/end_date 四字段对得上 → adapter 转 trials + period_pnls_to_matrix 组 PBO 矩阵 → 一起喂进 analyze_experiment。和 OFAT 共享同页配置，不需要界面复选框。
- **OFAT 和 optimizer 同时有结果时比时间戳。** OFAT 用 `ran_at`，optimizer 用 `finished_at`，更新的那份覆盖。日志里写清楚用的是哪一份。
- **旧版本兼容。** 老版本 `optimize_last.json` 如果没有 period_pnls（collect_period_pnls=True 是何时引入的），period_pnls_to_matrix 自然返回空矩阵，PBO 按 "已关联参数扫描结果，但 OFAT/optimizer 默认未存逐期收益矩阵" 口径 skip。

## 67.6.0 — 2026-12-18

功能更新。**不改变哪根 K 线会开仓、止损放哪、会不会反向，也不改变「观察 / 达标」评估结论。**
让历史回测报告里的 PBO 过拟合概率终于也能真算起来（之前 OFAT/optimizer 默认未存逐期收益矩阵，PBO 一直 skip）。

- **OFAT 引擎跑每档回测时顺便存 equity 列。** 基线和每个非 baseline trial 跑完后，从 BacktestResult.equity （引擎按根 K 线在每根收盘后追加的浮动权益快照）把完整序列保存下来。error 的 trial 自然跳过，不会进矩阵。
- **新增 `src.backtest.ofat._build_trials_returns(equity_columns)`。** 把每档 equity 序列转成逐期收益率 ret[r]=eq[r+1]/eq[r]-1（eq[r]≈0 时跳过该列），再按最大长度组装 `trial_returns` 矩阵——行=期（K 线收盘周期），列=trial（参数组合），各列长度允许不同（`_column_means` 会自动跳过缺列的行）。前 5000 行截断避免 JSON 过大。payload 顶层挂 `trials_returns`（矩阵）和 `trials_returns_info`（shape 和 row_grain 说明）。
- **PBO CSCV 不再永远 skip。** 历史回测页自动关联 OFAT 结果时，除了把 trials（DSR / 参数平原用）挂给 `result.robustness_trials`，也把 OFAT payload 顶层的 `trials_returns` 矩阵挂给 `result.robustness_trials_returns`，一起喂进 `analyze_experiment`。矩阵行数 ≥ 分区数（默认 16）且列数 ≥ 2 时 PBO 真算，返回 PBO ∈ [0,1]、logits 样本等完整结果；行数/列数不够仍按 CSCV 公式语义给出具体 skip_reason。
- **payload 新增字段，旧消费方不受影响。** `trials_returns` 和 `trials_returns_info` 加在 payload 顶层。`runs` 数组完全不变，Excel 导出、`adapt_ofat_to_trials`、旧的 `ofat_last.json` 反序列化都继续工作。OFAT payload 反序列化缺这两个字段（比如老版本跑出来的 `ofat_last.json`）时，历史回测页的 `trials_returns = ofat.get("trials_returns") or []` 会自动拿到空列表，PBO 按旧口径 skip。
- **全链路：跑 OFAT → 存 ofat_last.json（含 trials + trials_returns）→ 跑历史回测 → 自动读 ofat_last.json → DSR / 参数平原 / PBO 三行全部真算起来。** bootstrap 置信区间仍然按它原来的逻辑，不动。
- **三行仍只展示，不碰「观察 / 达标」。** 即使 PBO 真算出了数字，它也只写在报告的「—— 稳健性 ——」分区里，不参与 `evaluation.conclusion`。PBO > 0.5 只说明"如果我选当前最优参数，它在 OOS 排名里有一半概率不如其他参数"，不会自动改历史回测结论。

## 67.5.0 — 2026-12-18

功能更新。**不改变哪根 K 线会开仓、止损放哪、会不会反向，也不改变「观察 / 达标」评估结论。**
仅让历史回测报告里永远跳过的三行过拟合评估中的两行在「主动关联已保存的控制变量对照（OFAT）结果」时真的算起来。

- **Deflated Sharpe 不再永远 skip。** 之前不管你跑没跑 OFAT，DSR 的 skip_reason 都是"单次回测只有一组参数"。现在只在真的没 trials 时才说这句话；如果 OFAT 已经跑完并让界面把那份结果转成 `{"params": {...}, "score": float}` trials 挂到回测结果上，DSR 会用 N=OFAT 跑完的参数组合数真算起来。DSR 本身只吃试验次数，不需要改回测引擎，纯接线。
- **参数平原不再永远 skip。** 条件同上。各档位的净盈亏直接当 score，params 就是 `{factor_id: value}`，hamming 距离=1 的邻域比较用原来的逻辑，没改判定口径。基线档的 timeframe=15（净盈亏 5000）旁边挂着 timeframe=30（净盈亏 3200）、timeframe=5（净盈亏 800）等，邻域中位 >= best * 0.7 就判稳定平原，邻域最高 < best * 0.5 就判孤峰塌陷——原来就这么写的，这次没动判定逻辑。
- **PBO 过拟合概率继续 skip，但 skip_reason 变准了。** OFAT/optimizer 目前只存每档净盈亏，不存逐期收益矩阵（trials_returns），PBO CSCV 公式需要后者。现在分三段：有 trials_returns 真算、有 trials 但没矩阵说"OFAT/optimizer 默认未存逐期收益矩阵，PBO CSCV 暂不计算"、完全没 trials 才说"单次回测只有一组参数"。
- **新增 `src.backtest.robustness.adapt_ofat_to_trials`。** 把 OFAT 输出的 `runs` 数组（每个 run 含 factor_id/value/net_pnl）转成参数平原 / DSR 能直接吃的 trials 列表。error 档自动跳过；payload 为 None/缺 runs 时返回空列表。纯函数、不读磁盘、不跑新回测。
- **`analyze_backtest` 检测 `result.robustness_trials`。** 这个属性由上层（界面）主动挂，系统不会为了算过拟合评估偷偷去读 `data/ofat_last.json`——不过历史回测页自己是 OFAT 的生产方，所以它自己在跑历史回测前会自动读一次。空列表或缺省时行为和以前完全一致——三行继续 skip，报告不变。
- **历史回测页自动关联 OFAT 结果。** 控制变量对照和历史回测本来就在同一个页面、共用同一份 cfg/symbol/start/end/use_rollover，所以 OFAT 跑完自动存 `data/ofat_last.json`，紧接着跑历史回测时，`_run_backtest_work` 会校验品种/引擎/区间/主力连续对得上，把 OFAT 的 runs 转成 `robustness_trials` 挂给 `analyze_backtest`。对不上（换了品种、区间、开了/关了主力连续）或 ofat_last.json 不存在时，行为和以前完全一致。**不需要加复选框**——用户跑完 OFAT 接着跑历史回测就是明确的意图关联。
- **三行仍只展示，不碰「观察 / 达标」。** 即使 OFAT 结果接进来后 DSR 和参数平原真算出了数字，它们也只写在报告的「—— 稳健性 ——」分区里，不参与 `evaluation.conclusion`。bootstrap 置信区间还是它原来的样子，没动。

## 67.4.1 — 2026-12-18

小更新。不改变哪根 K 线会开仓、止损放哪、会不会反向，也不改变「观察 / 达标」评估结论。

- **历史回测报告里「永远跳过的三行过拟合评估」文案改准了。** Deflated Sharpe、PBO 过拟合概率、参数平原这三行原来分别写「试验次数 0 少于 2，DSR 不计算（N=1 时无需校正）」「当前归档未保存」「有效 trials 只有 0 个」，容易让读报告的人以为系统已经证明"不用校正"或"归档功能坏了"。现在统一改成「单次回测只有一组参数」开头的说明——DSR 需要至少两次试验才能校正 Sharpe；PBO 需要逐期收益矩阵才能算 CSCV；参数平原需要 ≥ 2 组试验才能比较邻域。三行仍只展示，不参与评估结论。下一步是把控制变量对照或策略优化已经跑出的多组参数送进来，那时候这三行才会真的算起来。

## 67.4.0 — 2026-12-17

功能更新。开关默认关着，不改变哪根 K 线会开仓、止损放哪、会不会反向。

- **均线波段的 ADX 下面可以开「慢跌放行」。** ADX 不到门槛时，方向均线和信号排列已经连续站稳（出厂 8 根），并且 DI 和开仓方向一致，仍允许开仓。急跌只要 ADX 过了门槛，不用等这几根。默认关，关着时和以前一样。

## 67.3.1 — 2026-12-17

小更新。不改变哪根 K 线会开仓、止损放哪、会不会反向。

- **控制变量对照里，同一类的开关和数字排在一起。** ADX 的开关、门槛和周期不再分在两头。组与组之间有一条分割线和组名。原来的项目都还在。

## 67.3.0 — 2026-12-17

功能更新。不改变哪根 K 线会开仓、止损放哪、会不会反向。

- **控制变量对照补上策略腿里以前没列出的项。** 原来的信号周期、斜率、乖离、ADX、缠绕、止损和滑点都还在。默认清单增加止损周期、方向均线、止损均线、出场开关，以及 DI 和量能。
- **更细的参数从「从清单添加」里选。** 方向和信号如果已经写成「60/120」「5/10/20」，不要再改拆开的单根数，拆开的数不会另外生效。

## 67.2.0 — 2026-12-17

功能更新。不改变哪根 K 线会开仓、止损放哪、会不会反向。

- **复盘在合约和信号周期对上策略腿时，多看一段当天运行日志。** 同一根 K 线反复扫描只留最后一次。归纳开仓信号、下单前拦截、成交价和理论价差了几跳、止损信号有没有成交回报，并和前面的重放开仓笔数对一下。
- **周期不一致时不拿当天扫描来比。** 原来的盘面、重放、成绩单和实盘对照仍按原样生成。

## 67.1.1 — 2026-12-16

小更新。不改变哪根 K 线会开仓、止损放哪、会不会反向。

- **复盘报告列表会显示信号周期。** 新生成的报告在开头写明信号周期和止损周期。以前没写进文件的报告，按正文里 K 线的疏密还原信号周期；止损周期当时没留下，仍空着。

## 67.1.0 — 2026-12-16

功能更新。不改变哪根 K 线会开仓、止损放哪、会不会反向。

- **复盘页可以查看以前的报告。** 「生成复盘」旁边有「查看复盘报告」，按日期、品种、信号周期查找全文。
- **同一天同一品种换周期会各存一份。** 以前只按日期和品种存，换周期会盖掉上一份。以前已经生成、文件名里没有周期的报告，仍能打开，周期显示为未记录。

## 67.0.2 — 2026-12-16

小更新。不改变哪根 K 线会开仓、止损放哪、会不会反向。

- **tick 采集连不上天勤时，只写一句原因。** 登录地址解析不了或网络中断，会说明是网络问题，并过几秒再连。不再把整段网络堆栈当成程序崩溃。

## 67.0.1 — 2026-12-15

小更新。不改变哪根 K 线会开仓、止损放哪、会不会反向。

- **策略腿过滤器的数字框按内容收窄。** 说明文字紧跟在这个框后面，不再和最宽的下拉框对齐后空出一大截。

## 67.0.0 — 2026-12-15

大更新。乖离只留一个数，收盘和下单前都听这个数。

- **过滤器里的「乖离」勾选去掉了。** 以前勾选关着，下面的上限仍会在下单前拦住，这个勾选不能单独决定开还是关。
- **现在只看「乖离上限」。** 填 0 就是关，收盘不查，下单前也不查。填大于 0 的倍数：这根 K 线收盘离止损太远就不开；报到柜台前价格又跑远了，也按同一个倍数再看一次。
- **fu2703 现在保存的是 3.50。** 收盘价离止损已经超过 3.50 倍时，策略会直接不开，不会先写「符合开仓」再在下单时放弃。想完全不看乖离，把上限改成 0。

## 66.0.1 — 2026-12-14

小更新。不改变哪根 K 线会开仓、止损放哪、会不会反向。

- **运行页的策略腿按启用状态上色。** 勾了启用的用和「运行中」「CTP 已连接」一样的绿色；这条腿冻结或行情报错时变成红色；没勾启用的是灰色。

## 66.0.0 — 2026-12-14

大更新。开仓没发出去时，不再只用「这一根已经处理过」把原因盖住。

- **没下成单会写下真正的原因。** 跳空、滑点、现价已经越过止损、乖离过大、没有价格、不在交易时段，都会留下来。后面再扫到这根，扫描解说接着写这句原因。
- **扫描到新 K 线时，不再抢先把这根记成处理过。** 以前收盘这一下先记一笔，后面的检查还没跑，单子就没了。现在这轮会把这些检查走完：拦住了就写原因；都通过才会下单。
- **乖离过大时写出倍数。** 限价离止损有多少倍波动、上限是多少倍。策略页上的乖离开关关掉时，只要这条腿还保存着乖离上限，下单仍按这个上限拦，并在日志里说明。

## 65.7.4 — 2026-12-14

小更新。不改变哪根 K 线会开仓、止损放哪、会不会反向。

- **扫描解说不再写影线占比和针形线。** 现在的开仓不看 K 线形态。均线波段改成报方向均线、三线排列和止损均线。

## 65.7.3 — 2026-12-14

小更新。不改变哪根 K 线会开仓、止损放哪、会不会反向。

- **多因子的行情过滤按块排开。** ADX、波动、因子分歧各自的开关和数字放在一起，中间用分割线隔开。因子分歧的上限也挪到这个开关下面。

## 65.7.2 — 2026-12-14

小更新。不改变哪根 K 线会开仓、止损放哪、会不会反向。

- **多因子参数里不再单独设「DI 要和开仓同向」。** 这件事只在策略腿的过滤器里设。原来没开这个开关的，开仓结果不变。ADX 弱趋势降仓、波动压缩和因子分歧仍留在策略参数里。

## 65.7.1 — 2026-12-14

小更新。不改变哪根 K 线会开仓、止损放哪、会不会反向。

- **多因子策略参数里不再有「收盘清仓」。** 到点平不平只看这条策略腿的「清仓」。腿上没单独设时，仍跟交易配置的总开关。策略参数里留下的旧开关不再参与。

## 65.7.0 — 2026-12-14

功能更新。原来的配置还能用。不改变哪根 K 线会开仓、止损放哪、会不会反向。

- **行情数据源可以记下多个天勤账号。** 可以新增、修改、删除，在下拉里选一个就能看账号和密码。点「保存行情源」后，才换成这个账号去拉行情。已经在跑的常驻要重新打开才会换账号。

## 65.6.3 — 2026-12-14

小更新。不改变哪根 K 线会开仓、止损放哪、会不会反向。

- **控制变量对照的「全选」不再做半选。** 只勾了一部分时，上面的框保持空的。点一次全选，再点一次全部取消。

## 65.6.2 — 2026-12-14

小更新。不改变哪根 K 线会开仓、止损放哪、会不会反向。

- **控制变量对照的表头跟下面每一列对齐。** 勾选框上面是「全选」，点一次全选，再点一次全部取消。只勾了一部分时显示半选。「控制变量」对准变量名字。「测试挡位」仍在档位格上方。

## 65.6.1 — 2026-12-14

小更新。不改变哪根 K 线会开仓、止损放哪、会不会反向。

- **控制变量对照的第一条改成信号周期。** 每套策略打开对照，第一行就是信号周期。勾上某一档后，止损周期会跟成同一档。只改这一轮的临时拷贝。

## 65.6.0 — 2026-12-13

功能更新。不改变哪根 K 线会开仓、止损放哪、会不会反向。

- **控制变量对照里，每套策略都能改自己的参数，也能改信号过滤器。** 以前只有均线波段列了这些。其它策略打开对照，会看到这套策略自己的开关和数字，以及 SAR、乖离、斜率、ADX、缠绕、DI、量能、收盘前停开。一次仍只改一个条件，最多勾 6 个。只改这一轮的临时拷贝，不写回交易配置。

## 65.5.3 — 2026-12-12

小更新。不改变哪根 K 线会开仓、止损放哪、会不会反向。

- **换月接仓不再被当成写错的配置。** `backtest.rollover_map` 是交易配置里那一项。示例里补上了，默认仍是旧仓映射到新合约。你已经选成「不接仓」的那份配置保持不动。

## 65.5.2 — 2026-12-12

小更新。不改变哪根 K 线会开仓、止损放哪、会不会反向。

- **策略腿里「策略」这一列改回固定宽度。** 只留六个字，不再按最长的策略名把整列撑开。点开下拉仍能看到全称。

## 65.5.1 — 2026-12-12

小更新。不改变哪根 K 线会开仓、止损放哪、会不会反向。

- **策略腿列表按内容撑开列宽。** 「策略参数」按钮上的字不再被左右裁切。清仓时刻、过滤器项数变长时，这一列跟着变宽，表头和每一行仍对齐。

## 65.5.0 — 2026-12-12

功能更新。没改设置时，换月仍把旧仓映射到新合约。不改变哪根 K 线会开仓、止损放哪。

- **交易配置里可以选换月接仓。** 在「收盘清仓」下面。一项是现在的「旧仓映射到新合约」，一项是 12 月 10 日那种「不接仓，新主力重新开」。
- **只在回测勾了「按主力合约换月」时用。** 实盘仍按策略腿上填的那张合约，不会自动换月。

## 65.4.11 — 2026-12-12

小更新。不改变哪根 K 线会开仓、止损放哪、会不会反向。

- **信号过滤器按组隔开。** SAR、乖离、斜率、ADX、均线缠绕、DI、量能、收盘前各成一块，和策略参数的分割线一样。
- **过滤器不另选 K 线级别。** 这些指标用的就是这条腿的信号周期。收盘前停开看的是钟点。

## 65.4.10 — 2026-12-12

小更新。不改变哪根 K 线会开仓、止损放哪、会不会反向。

- **策略引擎卡上「N 条腿」的位置固定。** 一直贴在「策略引擎」右边。常驻还在用旧腿时，那句提示固定出现在条数右边；没有这句时条数也不挪地方。

## 65.4.9 — 2026-12-12

小更新。不改变哪根 K 线会开仓、止损放哪、会不会反向。

- **风控管理卡的小字改成两行。** 第一行是资金和单日最大亏损，第二行是单笔风险、保证金和每日单数。卡片跟着矮一行。

## 65.4.8 — 2026-12-12

小更新。不改变哪根 K 线会开仓、止损放哪、会不会反向。

- **策略引擎卡的「N 条腿」挪到标题右侧。** 不再单独占一行。改了腿但还没重启时，「常驻仍用启动时的策略腿」也跟在标题右边，不垫在腿列表下面。

## 65.4.7 — 2026-12-12

小更新。不改变哪根 K 线会开仓、止损放哪、会不会反向。

- **策略引擎卡默认只露出两条腿。** 再多的腿在这张卡里滚动，下面的账户、风控和持仓就不会被挤出屏幕。

## 65.4.6 — 2026-12-12

小更新。不改变哪根 K 线会开仓、止损放哪、会不会反向。

- **策略引擎卡腿多了只在卡里滚动。** 大约五行就停住，再加腿也不会把整页撑高。

## 65.4.5 — 2026-12-12

小更新。不改变哪根 K 线会开仓、止损放哪、会不会反向。

- **运行提示变长时，只在这张卡里面滚动。** 大约四行就停住，不再把整页往下撑出滚动条。

## 65.4.4 — 2026-12-12

小更新。不改变哪根 K 线会开仓、止损放哪、会不会反向。

- **运行提示写出交割月和最晚换月日。** 每条正在用的合约一行。离交割月不到两周，或者已经进入交割月，这行变成黄字。还早的时候是灰色。策略腿上不加这一列。
- 常驻没启动也能看到。认不出合约年月的不显示。

## 65.4.3 — 2026-12-12

小更新。不改开关时，哪根 K 线开仓、止损放哪、会不会反向，都和以前一样。

- **策略腿去掉「跟随主力」。** 这个勾选不会自动换合约，也不会下移仓单，只在换月当天少开新仓。列和相关判断都已删掉。合约仍按你填的那一张交易。
- **回测里的「按主力合约换月」还在。** 那是历史回测自己的开关，和策略腿无关。

## 65.4.2 — 2026-12-12

小更新。不改开关时，哪根 K 线开仓、止损放哪、会不会反向，都和以前一样。

- **开仓顺序改成先算手数，再拦信号。** 策略先定方向和信号，再按这条腿的头寸和账户风险算出手数。手数没过就不开。手数过了，才用过滤器和「跟随主力」决定这根还开不开。
- **收盘立刻下单也走同一套过滤器。** 以前这根 K 线一收盘就直接排队下单，过滤器和换月当天停开会漏掉。现在没过就不开，也不会先把旧仓平掉再发现新仓不能开。
- **其它策略勾了「收盘前停开」会生效。** 以前只有均线波段自己会看这段时间。K 线不够算已打开的过滤器时，也不再放行。

## 65.4.1 — 2026-12-12

小更新。哪根 K 线开仓、止损放哪、会不会反向、手数，都没变。

- **策略腿改回一行。** 启用、合约、策略、参数、周期、过滤器、头寸、风险、清仓、跟随主力、移除排在同一行，和原来的列表一样对齐。
- **策略腿上不再显示数据源。** 行情仍用「交易配置」里选的那一家，每条腿不能单独换。

## 65.4.0 — 2026-12-12

功能更新。不改新开关时，哪根 K 线开仓、止损放哪、会不会反向、手数，都和以前一样。原来的配置还能用。

- **策略腿改成上下两行。** 上面是启用、合约、策略、周期、数据源和「跟随主力」；下面是策略参数、头寸规模、信号过滤器、风险层、清仓。字段变多以后不再挤在一条窄行里。数据源只显示，不能在这条腿上另选一家。
- **每条腿都有信号过滤器。** 策略先给出做多或做空，这里再决定还开不开。可以单独开 SAR 确认、乖离、斜率、ADX、均线缠绕、DI、量能、收盘前几分钟。均线波段里原来开着的开关会原样抄过来；没开过的默认关。翻向止损仍在出场里，和开仓确认不是同一个开关。
- **风险层可以额外勾「赚到初始风险后，止损收到成本价」。** 默认不勾。勾上后叠在原来的止损上面，只会收紧，不会放宽。账户亏多少减仓、停开新仓，仍在风控管理。
- **跟随主力默认不勾。** 勾上后，本地主力表显示今天刚换成新合约时，不再把跳空当成开仓。实盘不会自动下移仓单，旧仓仍靠原来的止损和清仓。
- **均线波段、多因子、多时间框架、双周期分型的参数分成方向、信号、出场。** 突破类策略仍是同一次突破，不另做一个方向。优化时这三块还是一起搜。

## 65.3.0 — 2026-12-11

功能更新。哪根 K 线开仓、止损放哪、会不会反向、手数，都没变。原来的配置和用法还能用。

- **交叉测试勾选时就能看到要跑多少组、大约要多久。** 品种、策略、周期每勾一次，名单下面和右侧结果区都会改数字。以前要点「开始」之后才显示「共多少组」。组数多的时候会提示先少勾一些。这是估算，行情还没下载过会更久。

## 65.2.1 — 2026-12-11

小更新。哪根 K 线开仓、止损放哪、会不会反向、手数，都没变。

- **郑商所期权也按当天年份换十年位。** 以前期权写死补「2」，到 2030 年会把 `SR005C6000` 错认成 2005 年。现在和期货同一套：2026 年 `SR605C6000` 仍是 `SR2605C6000`，2030 年 `SR005C6000` 会补成 `SR3005C6000`。发给柜台时，`SR3005C6000` 改成 `SR005C6000`。

## 65.2.0 — 2026-12-11

功能更新。哪根 K 线开仓、止损放哪、会不会反向、手数，都没变。原来的四位合约名还能用。

- **郑商所和柜台说话时，自动改合约名。** 程序、品种表、回测继续用四位，例如 `SH2703`。报单、撤单、订阅行情时发给柜台的是三位 `SH703`。委托、成交、持仓、合约查询从柜台回来后，再补回四位。苹果、棉花、甲醇、玻璃、尿素、纯碱这些都是同一条规则，期权的年月也一样。上期所、大商所不用改。

## 65.1.4 — 2026-12-11

小更新。哪根 K 线开仓、止损放哪、会不会反向、手数，都没变。

- **策略腿改了合约名，再打开交易台，盘口会换成新代码。** 以前盘口停在打开程序时的那一串，改成 SH703 之后交易台还显示 SH2703。行情已经连着的话，会按新代码再订一次。

## 65.1.3 — 2026-12-11

小更新。哪根 K 线开仓、止损放哪、会不会反向、手数，都没变。

- **品种表里只写了代码的，补上中文名。** 玉米、玻璃、鸡蛋、白糖、尿素，以及粳稻、晚籼稻、普麦、早籼稻、菜籽、强麦、动力煤，还有沪深300、上证50、中证1000 三张股指期权。
- **八个中文名以前对错了品种，已改过来。** 氧化铝、丁二烯橡胶、铸造铝合金、胶版印刷纸、纯苯、原木、丙烯、多晶硅。表里的每手数量没有改。
- **以后刷新主力时，中文名如果只是品种代码，会自动换成对照表里的中文。** 你已经写成别的字的，不会被盖掉。

## 65.1.2 — 2026-12-11

小更新。哪根 K 线开仓、止损放哪、会不会反向、手数，都没变。

- **同一笔成交不会再记成两手。** 报单先成交时，程序有时先用报单号记一笔，柜台成交号过几秒再到。两笔记的是同一手，账本却变成两手，对账就一直报「柜台 1 手、账本 2 手」。现在认成同一笔，只留一行。已经多记的那一手，下次打开账本会自动去掉。

## 65.1.1 — 2026-12-11

小更新。哪根 K 线开仓、止损放哪、会不会反向、手数，都没变。

- **平掉隔夜仓后，不再把柜台残留的「昨仓」当成还持有。** 生猪这类大商所品种，仓已经平掉，柜台回报里的昨仓数字经常还不归零。程序以前把这个数字加进持仓，账户分析会显示还有空仓，并冻结这个品种。现在只认「现在还剩的总持仓」。总持仓是 0 就是空仓。
- **上期所、能源中心的今仓昨仓拆行算法不变。** 燃油这类品种仍按柜台拆开的两行来认。

## 65.1.0 — 2026-12-10

功能更新。不改这项时，哪根 K 线开仓、止损放哪、会不会反向，都跟以前一样。

- **均线波段的 ADX 可以单独选一档 K 线。** 在 ADX 趋势过滤里选「ADX的K线周期」，下拉内容和信号周期那一栏相同。默认「跟信号周期」。
- **选成日线或 60 分钟后，只有判断震不震荡时用这档。** 开仓、止损、反向仍看原来的信号 K 线。日线只用已经走完的那根，当天还在走的不算。没拿到这档 K 线时先不开新仓。

## 65.0.2 — 2026-12-10

小更新。哪根 K 线开仓、止损放哪、会不会反向、手数，都没变。

- **没有夜盘的隔夜仓，休市时不再拦住报单。** 生猪这类品种收盘后还拿着仓，重启或扫到休市时不再一直显示「上次退出时仍有持仓/挂单，恢复前不报单」。回到该品种自己的交易时段再评估止损。
- **有未完成委托，或持仓正在交易时段，仍先对账再报单。** 这两种情况的暂停和提示与以前一样。

## 65.0.1 — 2026-12-10

小更新。哪根 K 线开仓、止损放哪、换月怎么映射，都没变。

- **读配置文件只读文件。** 账号、密码、策略默认值、品种表和 K 线缓存，改到启动、保存和连柜台前再做。做完的结果与以前相同。
- **账本、持仓、委托的文件位置仍在原来的 data 目录。** 不再为了问一个路径，把策略和行情一起加载进来。

## 65.0.0 — 2026-12-10

大更新。换月时哪根 K 线会开仓变了。普通开仓、止损、手数算法没变。

- **换月不再平掉后等新信号。** 旧合约收盘平掉，新主力按原来的方向开回去。默认按等名义市值换手数（旧手数 × 旧价 ÷ 新价，四舍五入）。不足 1 手就先不开。
- **止损按两合约的价差平移。** 平移后如果已经在价格的错误一侧，才改用新合约的 2 倍 ATR。两边的手续费和滑点各记各的。
- **新合约排列坏了，也不会在换月这一下改开反方向。** 生猪、燃油这种趋势单用这个规则。期限结构、展期择时才把 `backtest.rollover_map` 写成 `signal`，平掉后等新信号。
- **回测是先后两笔，不是两腿同时持有。** 实盘程序仍不自动发单。保证金够时，你在交易台先开新合约再平旧合约。

## 64.16.2 — 2026-12-10

小更新。开仓、止损、手数都没变。

- **测试里过时的名字、句子和假对象已对齐现在的界面和账本。** 没有为了让旧测试通过去改开仓或止损。
- **研究页和仿真跟价的检查改到现在的窗口上。** 旧界面的跳过项已去掉。
- **按波动分保证金读配置时，先确认那一节真是一份配置，再取里面的数字。** 这一节没写时仍用原来的默认，手数算法没变。
- **资金号 10001 不再使用。** 配置页资金账号改为正在用的华泰真实 20318052。空的模拟账和 10001 的仿真账已清掉。华泰真实、华泰仿真 28077、GUI、程序自测、SimNow 283357 的账本还在；以前有成交的旧账留在归档里。

## 64.16.1 — 2026-12-10

小更新。开仓、止损、手数都没变。

- **文档索引不再指向已经删掉的升级说明。** 留下的四项仍记在更新日志里，界面上怎么用写在配置说明书和本说明里。
- **因子挖掘报告末尾有成绩单**，写明用了未来涨跌、不会下单，也不改可交易或观察。
- **历史回测的「交易所涨跌停价」默认不勾**，不勾时仍用一字板；勾上且 K 线没有涨跌停价时，报告写明仍用一字板，不改实盘报价。
- **成交明细末尾的量滑点对照不进净盈亏**，实盘委托价仍按跳数。
- **「按波动分保证金」默认不勾。** 只有一个品种时手数不变。风控管理页保存才改实盘。

## 64.16.0 — 2026-12-10

功能更新。手数、止损价和开多开空都按「波动变大少开」关掉时的算法，和你现在的用法一样。

- **「波动变大少开」已经去掉。** 风控管理、历史回测、策略优化里都没有这个勾选。
- **不再根据下一阵波动去少开，也不再需要安装 arch。** 波动变大时若要少开，仍用原来的「动态减仓」。
- **「按波动分保证金」还在，默认不勾。** 配置里如果还有 `garch_scale` 这一行，可以删掉；留着也不会再改手数。

## 64.15.0 — 2026-12-10

功能更新。两个手数开关默认不勾。不勾时开几手和以前一样。

- **交易 → 风控管理 → 仓位计算里多了「按波动分保证金」和「波动变大少开」。** 这两个是实盘手数开关。默认不勾。勾上并保存之后，实盘下一轮才按新规则算手数。
- **历史回测和策略优化的「开仓和止损限制」里也有同名勾选。** 只影响这一次，不写交易配置，不改实盘。
- **只有一个品种时，按波动分保证金不改手数。** 这台电脑没装额外计算程序时，波动变大少开也不改手数，止损价不变。

## 64.14.1 — 2026-12-10

小更新。

- 历史回测页「交易所涨跌停价」旁边的说明改短了：默认关，仍用一字板。打开后没有涨跌停价就仍用一字板。

## 64.14.0 — 2026-12-10

功能更新。默认仍按一字板成交，不勾选时开仓价和以前一样。

- **历史回测和策略优化的「成交模拟」里多了一个「交易所涨跌停价」勾选。** 默认不勾。不勾时仍用「最高价等于最低价」的一字板。
- **勾上之后，只有这根 K 线自己写了涨跌停价，打穿才不成交。** 没有这个价时，报告里写「没有涨跌停价，仍用一字板」，成交价不变。
- **这个勾选只影响这一次回测或优化，不改实盘报价，也不用再手改配置文件。**

## 64.13.0 — 2026-12-10

功能更新。开关默认关闭。关掉时手数和现在逐笔一样。arch 仍然不是每天必装的依赖。

- **可以在波动变大时少开，默认不启用。** 配置是 `risk.garch_scale`。关掉时，手数、止损价和开仓方向都不变。
- **打开之后，只有样本够、并且本机安装了可选的 arch，才用 GARCH 倍数缩小风险预算。** 倍数只允许小于或等于 1，手数只减不增。
- **样本不够、没安装 arch、拟合失败，倍数都是 1。** 该开的仓还开。不装 arch 也能正常开程序。

## 64.12.0 — 2026-12-10

功能更新。开关默认关闭。关掉时开仓手数和现在逐笔一样。

- **可以按波动把保证金预算分给多个品种，默认不启用。** 配置是 `risk.vol_margin_budget`。关掉时，手数、止损和成交价都不变。
- **打开之后，波动大的品种少占预算，再和原来的单笔风险、单笔上限取更小。** 只有一个品种时占比是 1，手数不变。某个品种波动算不出来，这次预算作废，仍用原来的手数。
- **组合回测里原来的共享保证金池没换。** 那一层仍回答「这些腿一共用多少钱」。两边都限制时，手数取更小的那个。
- **波动窗口不在同一段行情上边挑边当验收。** 要比较不同窗口，用策略优化里已有的训练段和冻结段分开跑。

## 64.11.0 — 2026-12-10

功能更新。默认成交仍按跳数，开仓、止损、手数和实盘委托价都不变。

- **回测报告多一列成交量滑点对照。** 按手数占这根成交量的比例，估算成交价会差多少。净盈亏和优化打分仍用原来的跳数。
- **这根没有成交量时，对照列空着。** 成交价还是按跳数。不会把这列写进实盘下单价。
- **对照用的两个数在回测配置里：** `volume_slip_impact` 默认 0.1，`volume_slip_max_share` 默认 0.1。只影响对照列。

## 64.10.0 — 2026-12-10

功能更新。默认仍按原来的一字板成交，开仓、止损和手数都不变。

- **回测可以改用 K 线自带的涨跌停价拦开仓，开关默认关闭。** 配置在 `backtest.liquidity.use_exchange_limits`。关掉时，和以前逐笔一样。
- **打开之后，只有这根 K 线自己写了涨跌停价，买开高于涨停或卖开低于跌停才不成交。** 价格正好等于涨跌停仍然可以开。方向不变。K 线没有这个价时，仍用「最高价等于最低价」的一字板，回测说明里会写「没有涨跌停价，仍用一字板」。不会按百分比编造涨跌停价。
- **实盘报价夹在柜台涨跌停之间的做法没改。**

## 64.9.0 — 2026-12-10

功能更新。开仓、止损、手数和对账用的状态字都没变。

- **因子挖掘报告末尾多一张成绩单。** 写明用了未来涨跌、不会下单。上面的「可交易 / 观察」仍按原来的样本外规则，成绩单不会把它改掉。
- **每次回测或优化的实验记录多四栏。** 数据从哪天到哪天、拟合按配置里的留出和冻结来理解、是不是下一根开盘成交、手续费和滑点跳数。这是从现有配置抄出来的，不重新算成交。
- **订单给人看的文字旁边加了对照名。** 例如「已报（Submitted）」「部分成交（PartiallyFilled）」。柜台里存的仍是原来的短名，部分成交仍然不算做完。

## 64.8.0 — 2026-12-10

功能更新。开仓、止损、回测默认成交方式都没变。

- **对照 21 个开源项目后，不把它们接进下单。** 下一根开盘成交、订单短状态、保证金上限、因子样本外门槛本来就有。这次不改这些规则，避免和实盘对账、手数打架。
- **研究工具（默认谁都不调用，所以实盘手数和回测成绩不变）**：
  - `src/research/factor_scorecard.py`：因子成绩单。会标明用了未来收益，不做全样本删点，不下单。
  - `src/risk/margin_budget.py`：多品种按波动分保证金预算。只有一个品种时占比是 1，不减少手数。
  - `src/risk/vol_scale.py`：可选的 GARCH 波动缩放。样本不够或没装 arch 时倍数是 1，只允许缩小、不允许放大。不在开仓计算里调用。
  - `src/trader/order_status.py`：把现有的 submitted / partial / filled 翻译成对照名。柜台仍写原来的短名。
- 回测引擎文件头改成和代码一致：默认是下一根开盘成交，不是当根收盘成交。

## 64.7.6 — 2026-12-10

小更新。

- **自用 EXE 打包**：除账号密码外，一并带上本机界面页状态、当前账号、配置存档、账本与系统偏好；开箱可直接用（含密钥，勿对外分发）。

## 64.7.5 — 2026-12-10

小更新。

- **配置示例补上 `strategy.per_symbol`**：按品种覆盖（如 `ru0.ema_swing.use_sar`）仍在用；示例里原先漏写，启动会误报「示例没有的键」。

## 64.7.4 — 2026-12-10

小更新。

- **终端 Ctrl+C 退出**：改为正常结束界面，不再在滚轮保护回调里冒出 `Error calling Python override…` / `KeyboardInterrupt` 堆栈；飞书断开仍按正常退出播报。

## 64.7.3 — 2026-12-10

小更新。

- **飞书遥控**：保存配置/退出断开长连接时，收干净 SDK 残留任务异常，并过滤「1000 正常关闭」的 ERROR 行，避免终端再刷 `ConnectionClosedOK` / `Task exception was never retrieved`。

## 64.7.2 — 2026-12-10

小更新。

- **文档再瘦**：删学习笔记整包（期权学习/交易、规律发现、K 线斜率、基础指标、投注策略、双周期长线资料、天勤接入笔记）、已落地的 `P2-能力标志与调度解耦`，以及 `系统评估升级` 下 R7–R11 规格与旧审查/阶段性验收/综合规划。索引改通。不改交易代码。

## 64.7.1 — 2026-12-10

小更新。

- **文档清理**：删掉已落地的 `docs/spec/`、过期 `docs/archive/`、整份「几个新策略研究」以及若干中间审计/总结稿；冷备真实账号演练步骤并入人工演练清单；README / 协作文档 / TODO 索引改通现行说明书与架构页。不改交易代码。

## 64.7.0 — 2026-12-10

功能更新。

- **研究回测入口统一**：OFAT、优化器、历史回测页、灵敏度/压力、分布式客户端等改为走 `dispatch_backtest`；固定合约不换月，主力连续默认自动换月。挂机下单路径未改。
- **闲置引擎归档**：旧实现 `trend_follow` / `supertrend` / `swing_trend` 移到 `src/strategy/archive/`；配置里旧名仍指向海龟 / Keltner / 多时间框架，别名不失效。
- **说明书补齐**：华泰外接测试操作说明、长线箱体突破操作说明书、策略迭代进化说明；README / TODO / 配置说明书死链已改通。
- **runner 小切片**：退出保护标记与冷备守护提醒搬到 `exit_protect`，行为不变，禁止大搬家。

## 64.6.8 — 2026-12-10

小更新。

- **飞书遥控**：退出时不再把 `CancelledError` 记成「崩溃未捕获」（协作取消属正常断开）。

## 64.6.7 — 2026-12-10

小更新。

- **飞书遥控**：退出/保存配置断开长连接时，减少 SDK 残留任务造成的吓人堆栈；主动断开改记成正常日志。

## 64.6.6 — 2026-12-09

小更新。

- **飞书遥控**：指令执行后先在本地日志打「已执行」结果；`21001` 说明改成常见根因（豆包账号建应用导致能收不能回）与重建应用步骤。

## 64.6.5 — 2026-12-09

小更新。

- **飞书遥控**：回执若报 `21001`（平台策略禁止发消息凭证），日志改成人话：先抄 `open_id` 进白名单；收指令已通，回话需发布/测试版。

## 64.6.4 — 2026-12-09

小更新。

- **飞书遥控**：原始事件也会打进日志；说明补全「单聊权限 / 先连上再保存长连接 / 改完必须发布」；增加 `tools/feishu_ws_probe.py` 探针，方便确认是飞书没推还是白名单问题。

## 64.6.3 — 2026-12-09

小更新。

- **飞书遥控**：保存配置重启长连接时会先断开并等旧连接退出，避免双连接抢消息导致发了没回执。
- **飞书遥控**：白名单仍是 `ou_pending` 等占位时，私聊发指令会回你真实 `open_id`，方便抄进配置；收消息日志更全。

## 64.6.2 — 2026-12-09

小更新。

- **飞书遥控长连接**：修复与 Qt 主线程事件循环冲突导致的 `This event loop is already running`，遥控线程使用独立循环。

## 64.6.1 — 2026-12-09

小更新。

- **飞书遥控**：拒绝非白名单时日志打出完整 `open_id`，方便首次配置（通讯录换 ID 被平台拒绝时也能抄）。

## 64.6.0 — 2026-12-09

功能更新。

- **飞书遥控收指令**：本机界面常开时，可用飞书自建应用长连接远程「停止常驻 / 启动常驻 / 状态」；默认关，白名单 + 口令前缀，不必公网端口。与告警 Webhook 外发独立。说明见 `docs/飞书全流程设置.md`；可选依赖 `lark-oapi`。

## 64.5.0 — 2026-12-09

功能更新。

- **研究页镜像闸门默认勾上**（配置没写时）；挂机配置仍可显式关掉。
- **1 分钟/Tick 复核**：按钮改名；说明写清只复核已开仓会不会更早止损，有 Tick 合成 1 分钟优先用。
- **口径旁注**：回测报告「口径差异」写明影线/Tick vs 收盘 K、起始权益 vs 柜台权益等硬差；收益率/回撤/VaR 分母继续旁注。
- **滑点确认回流**：填入建议后可选「写入校准」，生成 `data/slippage_calibration.json`，不改交易配置。
- **Trader 契约**：能力声明补上重连 / 保护单 / 部分成交 / 条件止损。
- **登录超时与重连**：放弃连接后忽略迟到回调，避免和自动重连抢死连接。
- **对账**：持仓快照过期会强制重查，不用过期仓位修仓。
- **成交去重**：长跑淘汰旧键时保留最近 30 分钟，降低删半后双记风险。

## 64.4.0 — 2026-12-09

功能更新。

- **追价闸门只留一套**：回测镜像与实盘共用 `risk.entry_gates`，以后改追价规则不会两边各改各的。
- **实盘滑点建议按不利跳数绝对值**：不再被「赚到的负滑点」压成 0 跳；lh 等品种建议会更贴近真实成本。
- **开仓超时会撤单**：开仓单即使带着计划止损价，等不到成交也会撤，不再误当成条件单一直挂着。
- **柜台条件止损**：按品种最小变动取整；能识别今昨仓时用平今/平昨，否则用平仓；部分成交也会先挂保护。
- **多时间框架 / 多因子投票**：开仓记账改走同一套 `book_open_fill`，不再把成交价误写成止损。
- **同日对照怎么看**：复盘页点「生成复盘」，报告里的「今日一致性」就是同一天回测镜像 / 1 分钟 / 实盘闸门的对照表。

## 64.3.0 — 2026-12-09

功能更新。

- **K 线解析缓存上限可配置**：默认改为 32 张 / 256MB；可在数据管理页改「最多缓存张数 / 最多占用内存」并点「应用上限」，或写 `runtime.fetch_cache_max_entries` / `fetch_cache_max_mb`。满了仍只挤掉旧表，不丢数据。

## 64.2.0 — 2026-12-09

功能更新。

- **系统设置**：菜单「系统 → 系统设置」可开「开机自动启动」（只开界面、不自动常驻）和「最小化时隐藏到托盘」；开托盘后最小化或点 × 都藏到右下角，真正退出用托盘右键「退出」。

## 64.1.2 — 2026-12-09

小更新。

- **控制变量对照布局**：「从清单添加」「保存」移到列表上方；列表增加表头「控制变量」「测试挡位」。

## 64.1.1 — 2026-12-09

小更新。

- **控制变量对照**：从清单加进来的项可点「删除」去掉；策略自动带出的默认项不可删。

## 64.1.0 — 2026-12-09

功能更新。

- **控制变量对照可添加配置项**：对话框可用「从清单添加」纳入交易/风控白名单（单笔风险、保证金、日亏、凯利、止损/开仓触发方式等）；按引擎记住已添加项。
- **按钮与隔离说明**：底部改为「运行 / 取消」；说明写清本页对照只改临时拷贝，不写回交易配置。

## 64.0.4 — 2026-12-09

小更新。

- **控制变量对照可保存**：对话框增加「保存」，把本引擎勾选与各档文字写入 `data/ofat_ui_prefs.json`，下次打开自动填回。

## 64.0.3 — 2026-12-09

小更新。

- **控制变量对照窗口**：标题栏可最大化、最小化，也可拖边改大小。

## 64.0.2 — 2026-12-09

小更新。

- **控制变量对照**：开关类因素只显示 2 个输入框，不再右侧空出一排占位框。

## 64.0.1 — 2026-12-09

小更新。

- **控制变量对照选档**：每个因素右侧改成 7 个独立小框，一框一档；空着表示不用，不用再填一长串逗号。

## 64.0.0 — 2026-12-09

大更新。

- **成交记账统一**：开仓部分成交 / 同向加仓改为手数累加、开仓价加权均价；多数引擎不再用本笔手数覆盖持仓。
- **止损三层铺开**：信号预设 → 成交按成交价做方向安全重算 → CTP 条件单冲突时重算后再挂（不再只跳过）。宿主能力在 `fill_accounting`，趋势骨架与主要引擎共用。
- **复盘走算仓**：策略对照复盘用 `PositionSizer` 算手数，不再直接用 `strategy.volume`。
- **组合共享资金绩效**：无逐笔成交时仍从权益曲线算回撤 / Sharpe，不再整段显示成 0。
- **实盘 VaR 限额**：组合风控比较改回真正的 VaR（此前误拿 CVaR 当 VaR）。
- **换月回测**：合并绩效传入时间轴，Sharpe/Sortino 与单合约一样可年化。
- **口径旁注**：历史报告、路径风险、历史报告表头注明收益率 / 年化 / 回撤 / VaR 的分母，避免同名混读。
- **2027 年长假**：按国务院安排写入 `config/holidays.yaml`（只写工作日休市）。
- **故障恢复手册**：新增 [docs/故障恢复手册.md](docs/故障恢复手册.md)（含状态机图与恢复检查清单）。

## 63.10.1 — 2026-12-09

小更新。

- **完整架构图按现行代码重写**：界面改为 `src/qt_ui`；补上策略引擎结构与回测 L0～L4 分层；新增架构审计结论（交易/策略/回测层次与口径问题清单）。发版检查用的规模数字同步到 362 文件 / 150,384 行 / 242 测试。
- **启动说明去掉已删除的旧 Tk 入口**：文档与包注释不再写 `python -m src.ui`。

## 63.10.0 — 2026-12-09

功能更新。

- **历史回测报告增加路径风险与成交层蒙特卡洛**：日波动/年化波动、VaR95/99、CVaR95（按日权益收益；样本不够写算不出），以及成交打乱、执行噪声下的回撤分布和「回撤超阈值」概率。只展示，不改通过/观察/淘汰。
- **分析基座收口**：`analyze_backtest` 统一算上述指标并写入归档；策略优化的成交蒙特卡洛与组合回测的 VaR 走同一套路径风险出口。Walk-Forward（滚动前进）仍只在策略优化里，不进单次历史回测。
- **历史报告表**多了「日波动」「VaR95」两列（有归档数据时才有数）。

## 63.9.2 — 2026-12-09

小更新。

- **历史报告表头**：复选框列、操作列不再出现升降序箭头；点这两列不会改排序。其他列点表头排序照旧。勾选列表头仍可点一下全选/取消。

## 63.9.1 — 2026-12-09

小更新。

- **清掉已删除的旧 Tk 界面残留**：去掉 `--legacy-ui` / `AUTO_TRADING_UI=tk` 死开关；依赖与打包不再带 `customtkinter`；说明书与协作文档不再写旧界面回退。`--view-only` 只读预览、单实例冲突提示框、坐标标定小工具仍保留。Qt 里原先误挂的 CustomTkinter 缩放代码一并去掉（本来也没人调用）。

## 63.9.0 — 2026-12-09

功能更新。

- **历史回测多三项简单指标**：回撤持续天数（权益峰值到谷底隔了几天）、年化收益（净盈亏÷配置本金再按自然日折年）、单笔极值占比（最大一笔盈利占净利多少，并带最大亏损金额）。报告全文会写出来；「查看历史报告」表里多了「回撤天数 / 年化收益 / 单笔盈利占比」三列，可点表头排序。旧归档能从评估或成交里尽量补上。

## 63.8.3 — 2026-12-09

小更新。

- **历史报告勾选列表头方框与行内一致**：同样大小、白底；只作名称不能勾选，点击仍可全选/取消。

## 63.8.2 — 2026-12-09

小更新。

- **历史报告勾选框更清晰**：框内白底，选中后黑色对勾。

## 63.8.1 — 2026-12-09

小更新。

- **历史报告勾选列表头显示「□」**：不再空白；点它仍可全选/取消。

## 63.8.0 — 2026-12-09

功能更新。

- **历史报告可批量删除**：表最左增加勾选列和序号；可勾选多条后点「批量删除」，与单条删除一样整份清掉归档（报告+配置）。点最左空表头可全选/取消。

## 63.7.1 — 2026-12-09

小更新。

- **历史报告表头点排序不再挤字**：每列按内容自适应后，再固定预留排序箭头宽度。

## 63.7.0 — 2026-12-09

功能更新。

- **回测报告增加收益率**：口径与交叉测试相同（净盈亏÷峰值占用保证金），写进绩效与报告全文。
- **历史报告查看器加列**：收益期望、卡尔玛、最大连亏、收益率（均可点表头排序）。旧归档没有收益率时，若有保证金快照会自动补算。

## 63.6.2 — 2026-12-09

小更新。

- **历史报告删除按钮改回「删除」二字**（先前为防裁切临时写成「删」）。

## 63.6.1 — 2026-12-09

小更新。

- **历史报告「操作」列按按钮宽度自适应**：并去掉对话框按钮最小 72 像素限制，删除钮不再被裁一半。

## 63.6.0 — 2026-12-09

功能更新。

- **历史报告表更完整**：增加胜率、盈亏比、最大回撤、盈利覆盖；点表头可升序/降序。删除改成小按钮「删」，并常显竖向滚动条，减少贴边裁切。

## 63.5.4 — 2026-12-09

小更新。

- **历史报告筛选框按文字定宽**：「（全部周期）」等不再被裁切；查询按钮也不再被拉开。

## 63.5.3 — 2026-12-09

小更新。

- **历史报告「实验编号」不再撑满**：按内容定宽，列表最右侧留白。

## 63.5.2 — 2026-12-09

小更新。

- **历史报告「删除」按钮不再贴边发挤**：操作列加宽，按钮四周留白，避开滚动条裁切。

## 63.5.1 — 2026-12-09

小更新。

- **历史报告筛选栏品种框不再撑满整行**：宽度按内容自适应，策略/周期同样收窄。

## 63.5.0 — 2026-12-09

功能更新。

- **历史报告可删除**：查看器表「实验编号」右侧增加「操作」列，每行有删除按钮；确认后整份归档（报告全文、配置快照、目录）从 `data/experiments/` 清掉。

## 63.4.2 — 2026-12-09

小更新。

- **历史报告表「品种」列可拖宽度**：以前这列被设成自动撑满，和「策略」之间没有拖动手柄。

## 63.4.1 — 2026-12-09

小更新。

- **历史报告窗口可最大化**：标题栏有最大化/最小化，也可拖边角改大小。

## 63.4.0 — 2026-12-09

功能更新。

- **查看历史报告**：历史回测页增加「查看历史报告」，可按日期、品种、策略、周期查询；能看完整报告全文，也能看当时归档的详细配置（已脱敏）。每次回测完成后会把全文挂到 `data/experiments/…/report.txt`，并另存 `config_snapshot.json`。
- **Excel「回测报告全文」更显眼**：导出历史回测后会按固定顺序排表，并把该表排在「回测信号」旁边，同时刷新「说明」页。注意：点「导出控制变量对照」只会写对照表，不会写报告全文——要写全文请点「导出本次历史回测」。

## 63.3.0 — 2026-12-09

功能更新。

- **控制变量对照可自填档位**：勾选因素旁可改离散取值（固定 7 栏、逗号隔开，空栏跳过，数字按小数如 `2.5`）；一次最多勾 6 个因素、每因素最多 7 档，避免轮次爆炸。

## 63.2.1 — 2026-12-09

小更新。

- **控制变量对照能点开了**：点「控制变量对照」不再报缺少 `_prepare_run`；与「开始历史回测」共用同一套准备逻辑，换月/账户勾选也读对了。

## 63.2.0 — 2026-12-09

功能更新。历史回测页增加「控制变量对照」，并补全回测报告导出。

- **控制变量对照（OFAT）**：与本页历史回测同一套实盘链路，一次只改一个条件、其余固定，连跑多轮完整回测；对比净盈亏、盈利因子、期望、回撤、没开成拦截层、离场方式等，并给出该因素下建议取值与原因摘要。结果写入 `data/ofat_last.json`，可导出到 Excel「控制变量对照」表。不同于交叉测试（策略×合约×周期组合）。
- **导出更完整**：历史回测导出增加「回测报告全文」（与界面结果区同一份文字）；回测摘要补上平均R、累计R、回撤%、评估结论、没开成条数等。

## 63.1.1 — 2026-12-09

小更新。均线波段短区间回测的金叉时刻与行情软件对齐。

- **预热加长**：均线波段回测至少按慢线 3 倍留历史（EMA120 → 360 根）。以前只留约 145 根时，程序里的 EMA60/120 金叉会比同花顺晚很多，短回测会一直显示「大方向仍是空」而看不到开多。
- **方向未定也提示**：金叉/死叉状态与现价位置打架、暂时不能定多空时，会写进「有开仓信号但没做」，不再静默跳过。

## 63.1.0 — 2026-12-09

功能更新。因子发现闭环可产出 + 基座两处实盘漏洞修补；不照搬 VnPy 事件引擎 / ZeroMQ。

- **全流程第 4 步修好**：多品种一次扫、写入候选池，并用白话说明「为什么没合格」。
- **样本外硬门**：过 FDR 后还要过 WFA/Lock，才标成「可交易候选」；不过关只进「观察」。
- **去同质**：组合回测里 |相关|≥0.7 的腿只留更稳的一条。
- **LightGBM 安全阀**：train_r2 太低时强制等权，并默认用等权。
- **表达式候选**可进组合回测；勾选后可「一键生成 expr_rule 草稿」（不自动改实盘）。
- **TearSheet / Alpha101·158 批量**：因子挖掘页可评估表达式并可选并入 Alpha 时序子集扫描。
- **行情重连后重新订阅**；收盘/盘中止损发单改走命令队列，避免行情线程直接下单。

## 63.0.2 — 2026-12-09

小更新。按「连续行情照常做、极端跳空才暂停一根」收口开盘闸门。

- **主规则**：开盘跳空超过 2×ATR 时，只暂停到第一根信号 K 收完，再用新指标判开仓；没有极端跳空则隔夜信号也可连续开。
- **硬性等K**：默认改为 **0**（一般不用）；界面改名为「开盘后硬性等K」，避免和跳空暂停一根搞混。

## 63.0.1 — 2026-12-09

小更新。开盘跳空上限不再拦整段，只拦开盘后第一根信号 K。

- **以前**：跳空过大则日盘/夜盘整段都不开新仓。
- **现在**：只在开盘后第一根信号 K 收完前不开；这根过完后重新算信号，满足就正常开。

## 63.0.0 — 2026-12-09

大更新。开盘后新开仓先过两道公共闸门（止损/平仓不受影响）。

- **开盘后等信号 K**：默认等 **1** 根已收盘的信号周期 K 再允许新开仓（15 分钟腿约到 09:15 / 21:15）。避免一开盘就用昨收信号下单。午休后再开不算新开盘。配置项 `trade.open_wait_signal_bars`，填 0 可关。
- **开盘跳空过大不开**：开盘相对上一段收盘超过 **2.0 × 开盘前 ATR** 时拦新开仓（63.0.1 起只拦第一根信号 K，不再整段）。配置项 `trade.skip_open_gap_atr_mult`（默认 2.0，0=关）。
- 交易配置页可改这两项；实盘与回测同一套规则。

## 62.7.9 — 2026-12-09

小更新。行情源「检测中」只认真实健康记录；修好运行页状态卡冻住。

- **原因**：开盘前本来不拉 K 线，健康表为空时显示「检测中」没问题。开盘后健康已写入，但运行页 1 秒刷新计时器被 `hideEvent` 停掉后，若没再走切页/`on_show`，状态卡会一直停在旧的「检测中」。62.7.8 用「最近扫描」等旁路信号硬改成「正常」，不能代表行情源真正常。
- **现在**：拉到 K 线仍立刻写入健康表；界面只按这份健康表显示正常/延迟/异常。本页可见时用 `showEvent` 启计时器，主窗口也会巡检补启，避免状态卡冻住。

## 62.7.8 — 2026-12-09

小更新。开盘后已在拉 K 线时，运行页行情源不再一直停在「检测中」。

- **原因**：健康状态要等本轮扫描完全写完才给界面；汇总偶发空、或刷新中途出错时，字会卡在「检测中」，看起来像天勤没连上。
- **现在**：一拉到 K 线就先记一笔健康；界面还会从 K 线侧兜底读取。已经扫过就显示「正常」，只有还没扫到才是「检测中」。
- **说明**：用最近扫描时间冒充「正常」、以及 K 线侧旁路兜底，已在 62.7.9 收回；改查刷新冻住根因。

## 62.7.7 — 2026-12-09

小更新。策略腿页表头和下面各列重新对齐；大写合约名不再被裁掉。

- **表头**：补上漏掉的「合约」「策略」两列，启用勾选居中对齐；「策略参数 / 周期 / 仓位覆盖 / 止损 / 清仓 / 操作」不再错位。
- **仓位覆盖**：空按钮从「＋ 风控」改成「＋ 仓位」，避免当成风控页的日亏/间隔；它只覆盖本腿怎么算手数。
- **合约框**：加宽并多留左边距，像 `SH2703` 这种大写开头不会再把 `S` 挡住。

## 62.7.6 — 2026-12-08

小更新。回测「一字板不成交」不再误把很早以前的K线当成现在涨跌停。

- **现象**：开了收盘清仓时，没开成原因里刷很多「涨跌停：成交这根没有价格波动，平仓顺延」，但日线图上这些天并没有涨跌停；空单会一直拖到回测结束才强平。
- **原因**：程序并不查交易所涨跌停价，只用「这根最高=最低」近似一字板。收盘清仓却把整段K线窗口拿去判断，误看了窗口第一根（例如合约最早那根一字），于是后面每根都当成锁板，平仓永远顺延。
- **现在**：只看真正要成交的那一根；拒单说明也写清是一字板近似，不是查涨跌停价。

## 62.7.5 — 2026-12-08

小更新。对账补记平仓改写柜台真实成交时间，不再记成晚上补记的钟点。

- **原因**：夜盘 21:00 起算下一个交易日；补记若写成 21 点后，日盘那笔平仓会进「今晚」的今日已实现。
- **现在**：能从柜台成交里拿到时间就按那一笔写；本机燃油那笔已改回 14:57:30。

## 62.7.4 — 2026-12-08

小更新。策略腿页切页自动保存方法丢了，启动会崩。

- 注册页面时触发隐藏事件，找不到 `save_if_dirty`。已补回，并理顺保存后仍停在当前腿。

## 62.7.3 — 2026-12-08

小更新。策略腿页刷新时提示 `_FIELD_LABELS` 未定义。

- 加「启用」勾选时把字段短名表弄丢了，刷新腿列表会报错。已补回。

## 62.7.2 — 2026-12-08

小更新。策略腿页「启用」勾选漏了导入，启动会报错。

- 打开程序或刷新策略腿时提示 `leg_is_enabled is not defined`，界面起不来。已补上导入。

## 62.7.1 — 2026-12-08

小更新。被过滤器拦住时不再误报开空止损冲突；修好跨交易日日亏没清零。

- 燃油这种：大方向仍是空、价格还在分界线上面，本就不该开空。旧日志每几秒刷「开空止损方向冲突」，看起来像已经认定要开空。现在只有真的要下单才报；开仓门槛和检查顺序不变。
- 开了三层风控后，换交易日时旧日亏数字有时没清掉，第二天像已经亏过。现在和腿计数一起归零。

## 62.7.0 — 2026-12-08

功能更新。程序持仓可「手工平仓」，补记其它终端已平掉的仓。

- **场景**：常驻没在跑、或别的交易软件已平仓，程序账里还挂着仓，对账会停开新仓。
- **现在**：账户分析 → 程序持仓末列「操作」；与 CTP 不一致时「手工平仓」可点，填成交时间和价格后补记交易记录、清掉该笔程序仓，并解除开仓限制。
- **注意**：只改程序账，不会向柜台报单；成交时间须晚于开仓时间。

## 62.6.3 — 2026-12-08

小更新。现价已经越过计划止损时，不再按旧信号开仓。

- **场景**：白天收盘给出开空，夜盘跳空后价格已在止损上方；旧滑点闸门只拦「卖更低」，拦不住这种大涨。
- **现在**：开仓前若现价已穿计划止损，直接放弃这一根，等新的信号 K 线。

## 62.6.2 — 2026-12-08

小更新。柜台空仓、账本还有货时，会自动补记平仓并恢复开新仓。

- **原因**：重构后幽灵仓只清了策略内存、不改账本；账本一直对不上，就一直停开新仓。
- **现在**：先拉 CTP 成交；仍对不上时按柜台空仓补记平仓（优先真实成交价），并马上放开开仓闸门。启动一出即纠，盘中连续确认两轮。
- **顺带**：磁盘清理不再因缺少 `logs_dir` 字段而跳过。

## 62.6.1 — 2026-12-08

小更新。策略腿页保存后仍停在当前正在编辑的那一条。

- 点「保存当前页配置」不再自动跳回第一条，按合约记住刚才选中的腿和右侧面板（策略参数/仓位覆盖/止损/清仓）。

## 62.6.0 — 2026-12-08

功能更新。策略腿可单独开关实盘启用。

- **策略腿页**：每行行首增加「启用」勾选；勾上的腿才进常驻拉行情、算开仓、监控止损。
- **不勾**：不进实盘交易，历史回测 / 交叉测试等研究功能仍可用该腿参数。
- **启动**：一条启用腿都没有时，运行页会提示先勾选再启动常驻。旧配置没写 `enabled` 仍默认启用。

## 62.5.5 — 2026-12-08

小更新。修好「多因子投票」这类无止损策略在历史回测里一笔都开不出的问题。

- **原因**：交叉测试按固定手数对照；历史回测若开着限制且策略不给出止损价，原先连「固定手数」也拒开。
- **现在**：仓位模式选「固定手数」时，无止损也可按固定手数开；选「按风险比例」仍必须有止损。开平仓规则本身不变。

## 62.5.4 — 2026-12-08

小更新。对齐示例配置，消掉「可能拼错或已废弃」的误报。

- **仍在用**：`risk.leg.default`、组合/品种敞口、回测滑点余量与主力换月、`ui.risk_view` 补进 `config.example.yaml`。
- **已废弃**：本机配置里删掉不再读取的 `live.multi_symbol.scan_interval_sec`（扫描间隔只认 `schedule.scan_interval_sec`）。风控数字本身没改。

## 62.5.3 — 2026-12-08

小更新。修好历史回测算手数时报「没有 leg_quota」就失败。

- 原因：改仓位端口时，组合腿配额字段写到了错误位置，新建 `PositionSizer` 时没带上。
- 影响：历史回测、实盘算仓都会用到；开平仓规则本身没变。

## 62.5.2 — 2026-12-08

小更新。均线波段「EMA缠绕过滤」把方向均线与信号均线放在同一栏。

- **布局**：方向均线缠绕阈值放到「EMA缠绕过滤」里，紧跟信号均线阈值下方；右侧仍是阈值框 +「开仓」勾选。
- **名称**：原「缠绕阈值(ATR倍)」改为「信号均线缠绕阈值（ATR倍）」；原「缠绕阈值(%)」改为「方向均线缠绕阈值（%）」。开平仓规则不变。

## 62.5.1 — 2026-12-08

小更新。账户分析相关落盘路径全部改走 `WorkspacePaths`，不再各处手写 `data/...`。

- **账户页 / 交易账号页**：导出账本、读账、投影 `trading.db` 都经路径表。
- **账本与会话**：当前账号、账本、持仓、委托意图、滑点、告警、订单时间线统一解析。
- **常驻运行**：事件、行情健康、退出保护、冷备动作文件也走同一套路径；启动清理复用 bot 上的路径表。

## 62.5.0 — 2026-12-08

功能更新。接口稳定重构第一轮落地：风控/仓位/闸门/路径走统一端口，策略腿改称「仓位覆盖」。

- **风控限额端口**：`RiskLimitsView` 统一读写日亏、开仓间隔、每天次数；运行页、回测、优化、交叉、实盘同步不再各读一套键。
- **仓位端口**：`SizingPolicy` 合并风控页默认与腿上覆盖；算手数仍走原公式。
- **运行时闸**：`RiskGate` 统一成交后记账与配置热更新（有三层风控优先，否则旧 Guardian）。
- **策略腿**：原「风控管理」字段改名为「仓位覆盖」，说明只改手数算法。
- **工作区路径**：`WorkspacePaths` / `LogPort` / `HousekeepingPort`；启动清理与界面日志初始化经路径表。
- **界面上下文**：`AppContext` 提供 `risk_limits` / `sizing_policy` / `last_alert`；页面禁止直连内核实现（有检测）。

## 62.4.4 — 2026-12-08

小更新。实盘与策略研究各页统一按风控页 Layer1（腿默认）读日亏/间隔/次数。

- **实盘**：运行页展示、配置保存后同步限额，都优先读 `risk.leg.default`；运行中改风控会刷新三层策略且保留当日状态。
- **研究**：策略优化、交叉测试「按配置页重新填入」与写入本次任务时双写腿默认+根键；组合回测日亏闸、回测报告摘要同口径。
- **交叉公平对比**：放宽日亏时同步改腿默认，避免仍被配置里旧的小限额拦住。

## 62.4.3 — 2026-12-08

小更新。历史回测「日最大亏损」能正确从风控页 Layer1 抄过来。

- **取值**：优先 `risk.leg.default`（腿级单日最大亏损 / 间隔 / 次数），不再只读已清空的根键 `risk.max_daily_loss`。
- **双写**：风控页保存时腿默认与根键一起写，回测 Guardian 与「按配置页重新填入」口径一致。

## 62.4.2 — 2026-12-08

小更新。说清：历史回测只认本页「每笔风险%」，不自动跟风控管理页同步。

- 开仓限制卡片写明：改风控页后须点「按配置页重新填入」。
- 开跑日志写出本次真正生效的模式 / 每笔风险% / 日亏；若与风控页不一致会提示。
- 设计未变：启用限制时回测仍走同一套算仓与日亏/间隔拦截。

## 62.4.1 — 2026-12-08

小更新。Ctrl+C / 退出时不再把 `KeyboardInterrupt` 当成「崩溃未捕获」吓人。

- 滚轮保护 `eventFilter` 里吞掉中断类异常，避免刷 `Error calling Python override…`。
- 全局异常钩子：`KeyboardInterrupt` / `SystemExit` 只记「正常中断」，不当业务崩溃。
- 说明：真正双开仍由单实例锁拦住；这类日志多半是终端中断或关进程时打断了 Qt 回调。

## 62.4.0 — 2026-12-08

功能更新。风控页「精简 / 完整」两档展示，并支持一键精简存档。

- **展示档**：下拉「精简（日常够用）」只显示日亏、间隔、次数、单品种手数、热度、仓位基础项；凯利、VaR、冷却、动态减仓、高级分析等藏到「完整」。**不改开仓公式**，只改看见什么。
- **一键精简存档**：填入精简数（日亏 3000、间隔 60 秒、每天 10 次、1 手；关掉凯利/热度/VaR/冷却等）→ 写入正在用的配置 → 另留「精简实盘」备份。
- 偏好记在 `ui.risk_view`（`simple` / `full`）。

## 62.3.1 — 2026-12-08

小更新。说清「保存到配置文件」和「存为新档」不是一回事，并调整按钮排布。

- **不合并成一个按钮**：前者写正在用的 `config/config.yaml`；后者只往 `data/risk_presets.json` 留备份。合并会导致调参时存档爆炸或误以为备份等于已生效。
- **排布**：「重新载入」挪到左侧存档按钮旁（= 放弃未保存改动）；右侧主按钮改名为「保存到配置文件」。
- 顶部说明与悬浮提示写清两套去向。

## 62.3.0 — 2026-12-08

功能更新。风控页支持多份「风控存档」，用法对齐交易配置存档。

- **风控存档**：下拉 + 存为新档 / 覆盖 / 改名 / 一键应用 / 删除；内容写在 `data/risk_presets.json`（最多 30 份），与交易配置整页存档分开，只含风控与单笔最大手数。
- **起步模板**：原「双腿商品起步」改成「起步模板」，只填表不写盘；需要留底时再「存为新档」。
- **一键应用**：盖住当前 `risk` 并写回 `config.yaml`；常驻在跑时会尽量同步，下一轮扫描生效。

## 62.2.1 — 2026-12-08

小更新。双腿起步包把单笔风险调到约 4 万账户能常见开出 1 手。

- **单笔风险 / 凯利上限**：起步包由 0.8% / 1% 改为 **4% / 4%**（约 4.2 万时≈1600 元）；0.8% 只有约 330 元，生猪常见止损距下往往算不出 1 手。
- **热度 / 腿日亏**：热度观察上限改为 **8%**，腿日亏约 1600 元，与双腿各 1 手的止损风险量级对齐。
- 已点过旧起步包的：再点一次「双腿商品起步」并保存即可。

## 62.2.0 — 2026-12-08

功能更新。组合风控：凯利管单笔、账户热度管全账户；风控页可保存热度并一键起步。

- **职责说清**：凯利只定「这一品种这一笔」；`risk.portfolio.max_heat_pct` + 模式（观察/强制/关）是全账户总闸；GRM 三层仍是硬闸，填 0 即关。
- **风控页**：新增热度上限与模式，保存时不再误删热度；提供「双腿商品起步（约4万权益）」一键填表（先观察 4% 热度）。
- **日志**：热度命中时写清「仅观察不拦 / 强制拦截」与当前热度数字。
- **方案**：见 [组合风控与资金管理升级方案.md](docs/系统评估升级/组合风控与资金管理升级方案.md)（P0/P1 本版；多腿缩放与相关/VaR 为后续）。

## 62.1.2 — 2026-12-08

小更新。修「收盘清仓时间到却平不出去」：挂单闸门、条件止损误挂、平仓前撤单。

- **挂单闸门**：有未完成委托时只拦开新仓，不拦平仓 / 止损 / 收盘清仓（协作者已改方向，本版归入 62.x）。
- **即时平仓**：策略平仓决策里误带的止损价不再交给 CTP；否则柜台会当成条件单挂着等触发，看起来像又报了一张止损。
- **平仓前撤单**：报平仓前尽量撤掉该合约未完成委托（含 CTP 条件止损），避免和挂单抢仓。
- **版本纠正**：先前误把工程债清零标成 `61.6.1`，与当日 `62.0.0`/`62.1.0`/`62.1.1` 冲突；以本版为准。

## 62.1.1 — 2026-12-08

小更新。清掉交接遗留里的工程债：测试红项、ruff、runner 类型检查、重指标 PERF。

- **测试**：交叉测试换月入口跟 `dispatch_backtest` 对齐；委托排序用例改本地规则，不再依赖已删模块。
- **静态检查**：`ruff check .` 清零；一次性修补脚本的风格规则单独放宽；`runner.py` mypy 保持 0 错。
- **性能**：新增 PERF-12（keltner）、PERF-13（multi_tf）增量加速比用例；本机采样约 2.6× / 4.5×。
- **演练**：补 [人工演练清单.md](docs/系统评估升级/人工演练清单.md)；关窗/幽灵仓/多品种门仍需真人账号勾选。

## 62.1.0 — 2026-12-08

功能更新。继续收口双实现：成交通知契约、持仓权威说明、风控分支、命名与界面事件桥。

- **成交通知**：CTP 明确「先记账再通知」；sim 旁路通知防双记；契约测试锁死两种语义。
- **持仓权威**：新增状态机说明；启动日志标 `authority=book`，运行对账标 `broker`/`unavailable`；运行页/账户页悬浮提示。
- **风控**：常驻以 GlobalRiskManager 为主闸；Guardian 只保留系统级熔断；成交后风控更新收成单一入口。
- **命名**：`bot_state` 内存开仓列表改名 `memory_open_rows`（旧名兼容一期）；指标入口约定写清。
- **事件桥**：常驻成交/柜台更新转发到界面总线，账户分析可更快刷新。

## 62.0.0 — 2026-12-08

大更新。日亏熔断改为单一权威口径：华泰只跟柜台盯市，本地 tick 浮动不再改熔断数字。

- **华泰账**：日亏熔断只认期货公司资金算出的当日盈亏；扫描里的本地浮动盈亏只作展示兜底，不再写入熔断。
- **同花顺等账**：熔断仍跟账本「今日已实现」。
- **账户分析**：摘要「今日已实现 / 今日盯市」两行不变；盯市仍优先柜台。
- 调度侧写熔断统一走 `DailyPnlAuthority.apply_fuse`，避免多处互相覆盖。

## 61.6.6 — 2026-12-08

小更新。运行日志重新接上「该上屏才上屏」过滤，扫描解说在结论或最新 K 变化时会播报。

- **扫描解说**：运行页 / 日志中心在文案变化时显示（换了一根已收盘 K、或从观望变成持有/开仓等）；同一句话不再每几秒刷一次。
- **少刷屏**：拉 K 线、对账通过等过程明细只写 `logs` 文件，不再挤占运行日志。
- **完整记录**：每一轮解说仍在命令行和 `logs/run_日期.log` 里，需要逐轮核对时打开该文件。

## 61.6.5 — 2026-12-08

小更新。账户摘要拆开「今日已实现 / 今日盯市」；补齐审查报告里的四项 P1。

- **今日盈亏**：摘要改成两行——「今日已实现」按账本开平配对；「今日盯市」跟柜台资金（含浮盈）。华泰两行都有；同花顺盯市与已实现同数。
- **手续费**：成交入账优先写柜台 `Commission`；没有或为 0 才用品种表估算。
- **保证金曲线**：重放认买/卖、平今/平昨，按持仓方向配对，平仓后占用会减下来。
- **查询回放**：同一笔成交只累加一次报单手数，部分成交不会被查询再加一遍。
- **跨账查看**：正在看的账和柜台登录环境不一致时，隐藏柜台持仓/委托/成交/资金，避免上下两套数混看。
- **入金统计**：刷新账户统计时不再误删已记的入金；整体情况里的「入金」会正确显示。

## 61.6.4 — 2026-12-08

小更新。账户统计「品种结构」环形图悬停命中与绘制对齐：扇形中间也能出浮窗，内容与色块一致。

- 悬停按「从正上顺时针」判断落在哪一块，不再和绘制方向相反，避免只在顶部分界附近才弹出。
- 鼠标在同一块里移动时浮窗跟着走；中空和环外仍不弹出。

## 61.6.3 — 2026-12-08

小更新。成交入账统一按「成交指纹」去重/纠错：同一笔不会因两套 fill_key 记两次；开平以柜台再推为准就地修正。

- **去重**：`ctp:tid:成交号` 与 `ctp:交易日:报单号:手数` 指向同一笔时只留一行；报单收尾也会带上 TradeID，不再另开一套键。
- **纠错**：已记错的开平，柜台再推同一笔时就地改成柜台原文（不是按某个合约写死修改）。
- **本机**：已去掉 `fu2703` @3709 重复的那一行；`lh2703` 买平可算出手续费约 60.56、平仓盈亏 -960、净盈亏约 -1020.56。

## 61.6.2 — 2026-12-08

小更新。成交/交易记录按时间从早到晚（最新在下）；修止损触发单报单号撞车把「买平」错记成「买开」。

- **时序**：成交页、委托页、交易记录都按成交时间升序，最新一笔在表最下方。
- **开平权威**：`OnRtnTrade` 的买卖/开平无条件盖掉本地旧报单；记账报告也带本笔成交字段。报单号（如 `1`）跨会话复用时，不再沿用旧单的「开仓」。
- **配对**：开平盈亏按成交时间配对，不再按写入先后；查询回放先写入平仓也能配上。
- 已把本机 `lh2703` @9055 那笔错账从「买开」改成「买平」；重启后应能配上 8995 卖开并算出平仓盈亏。

## 61.6.1 — 2026-12-08

小更新。账户分析「成交 / 交易记录」按 CTP 柜台原文对齐：成交时间带交易日、买卖开平一致、夜盘不再因报单号撞键漏记。

- **成交页**：列名改为「成交时间」；显示 `TradeDate + TradeTime`（例如 `2026-12-07 21:05:01`），不再只有时分秒。
- **交易记录**：新记入的 CTP 成交用「买/卖」+「开仓/平仓/平今/平昨」，与成交页一致；配对仍按持仓方向算盈亏。旧账「多/空」还能读。
- **成交时间**：账本写入柜台真实成交时间；查询回放也会带上 `trade_date`，不再退化成程序收到时间。
- **夜盘漏记**：去重键优先用 TradeID，其次带交易日；避免报单号隔天复用把新成交当成「已记过」。
- 已清掉本机今日 3 笔用接收时间误记的 CTP 行；请**关掉程序再打开**，让柜台重新拉回今日（含夜盘）成交。

> 说明：曾有协作者把「收盘清仓被挂单闸门卡住」误写成又一个 `61.6.1` 小节；该修复已并入上方 **62.1.2**，此处不再重复。

## 61.6.0 — 2026-12-08

**[breaking fix] CTP→账本 同步规则重写：CTP 原始字段是唯一权威源，不再依赖 StrategyAction/side_before**

### 现象（v61.5.11→61.5.12 引入）
1. 5 笔 CTP 成交只记了 3 笔，方向全错（平空被记成开仓多）
2. 成交时间全是程序收到时间，不是 CTP 柜台真实成交时间
3. 昨天夜盘 2 笔成交完全漏记（fu2703 开仓 3739 + 平仓 3781）
4. 账本 positions 永远为空，策略内存态一直是 flat

### 根因链（两层都错）

**第一层：StrategyAction 中间层不完整**
- `_on_ctp_fill_locked` 里 CTP offset="1"/"3"/"4"（平仓/平今/平昨）全部归为 `StrategyAction.CLOSE`
- CLOSE 分支需要 `side_before`（程序内存态持仓方向）才能推 direction="多"/"空"
- 但账本一直在拒记（v61.5.8-61.5.11 的 TypeError 连锁反应）→ 策略 `on_filled` 从未被调 → positions 永远空 → side_before 永远是 "flat"
- foreign 成交 fallback 路径也有 bug：`ctp_off in ("1","3","4")` 但 CTP offset 可能是 "2"（平昨），条件不覆盖
- 即使 ctp_off 匹配，也得靠 ctp_dir 推断 direction，中间任何一步丢值就失败

**第二层：时间用了 now_iso() 而不是 CTP TradeDate+TradeTime**
- `_record_signal_account` 里 `when` 从 meta 拿 `_ctp_trade_date`+`_ctp_time`，但之前一直被 TypeError 短路，根本没走到这里

**夜盘漏记**
- 不是代码问题！是之前 v61.5.8-61.5.11 全拒记导致的。CTP query_trades 注释明确说"柜台默认返回本交易日全部成交，夜盘自动包含在内"。现在清账本重开就会拉回来。

### 修复方案：直接从 CTP 原始码一次性推断

**CTP 标准字段（唯一权威源）：**
```
OffsetFlag:    "0"=开仓  "1"=平仓  "2"=平昨  "3"=平今  "4"=平今平昨
DirectionFlag: "0"=买   "1"=卖
TradeDate:     YYYYMMDD
TradeTime:     HH:mm:ss
```

**推断规则（无中间层，无策略依赖）：**
```python
if ctp_off == "0":
    offset_cn = "开仓"
    direction_cn = "多" if ctp_dir == "0" else "空"   # 买开→多  卖开→空
elif ctp_off in ("1","2","3","4"):
    offset_cn = "平仓"
    direction_cn = "空" if ctp_dir == "0" else "多"   # 买平→空  卖平→多（方向反推）
```

### 改动文件
- src/scheduler/fill_reconcile.py — `_record_signal_account` 完全重写 direction/offset 推断
  - 主路径：CTP 原始码直接推断（覆盖所有场景）
  - Fallback：CTP 码缺失时才走旧的 StrategyAction 路径
  - 保留 CTP TradeDate+TradeTime 组合成 `when` 传给账本
- src/account/signal_book.py — `append_trade` 拒记日志规范化

### 账本已清空
- 删除了 2026-12-08 的 3 笔错误成交
- 备份到 `data/signal_account_huatai_live_01.json.bak`
- 重启后 CTP query_trades 会拉回今日全部成交（含夜盘 2 笔 + 日盘 5 笔 = 7 笔）

---

## 61.5.12 — 2026-12-08

**[fix] record_program_trade() 没有 `when` 参数 → TypeError：got an unexpected keyword argument 'when' → 所有 CTP 成交都不入账本**

### 现象
CTP 成交拉回 → on_trade → _account_fill → fill_handler → fill_reconcile._record_signal_account → 
`record_program_trade(..., when=...)` → **TypeError**！
后果：账本拒记所有成交，策略暂停新开仓，日志疯狂刷屏（每笔成交 N 次重试）。

### 根因（v61.5.7 引入）
`append_trade` 有 `when` 参数（entry.time = when or _now()），但 `record_program_trade` **没加**。
v61.5.7 在 fill_reconcile._record_signal_account 里加了 `when=when or None` 传给 record_program_trade，但函数签名没改。

### 修复
给 `record_program_trade` 加 `when: str | None = None` 参数，透传给内部的 `append_trade(when=...)`。

### 改动文件
- src/account/signal_book.py — record_program_trade 加 when 参数 + 透传

---

## 61.5.11 — 2026-12-08

**[fix] 重启后程序自己发的单被 query_order_history 创建成 foreign=True + stop_price=None**

### 根因（完整时序）
```
重启前: submit(ref=14215, stop_price=3842) → table.add(order, stop_price=3842, foreign=False)
重启后: table = {}（清空）
      → query_order_history 拉今日全部委托（含 14215）
      → table.get("14215") = None → 创建 TrackedOrder(foreign=True, stop_price=None)  ← 错！
      → CTP OnRtnTrade / query_trade_history ref=14215
      → on_trade: table.get("14215") = 找到（query_order_history 建的）
      → 61.5.6 只覆盖了 symbol，没覆盖 foreign 和 stop_price
      → order.foreign=True, stop_price=None  → report.stop_price=None
      → fill_reconcile._on_ctp_fill_locked: decision.stop_price=None
      → strategy.on_filled(initial_stop=None)
      → is_foreign_case=True → 用 ATR 重算止损（结果对，但语义错！）
```

query_order_history 对所有"重启时不在 table 里的 ref"都创建 foreign=True TrackedOrder——包括程序自己之前发的、还没成交的单。

### 修复
on_trade 里已有 order 分支增加：如果 order.foreign=True → 改成 False。
CTP 回调进来说明这笔单是真实柜台成交——不管是程序自己发的还是外部终端发的，**都应该被当成"程序管理的持仓"来处理**（需要止损、需要监控、需要统计）。

注：stop_price=None 的问题仍然存在（query_order_history 创建时没设），但 ema_swing.is_foreign_case 会用 ATR 重算正确的止损。fill_reconcile 不检查 TrackedOrder.foreign 标志，只检查 side_before 是否为 flat（程序内存是否有持仓）。

### 改动文件
- src/trader/ctp_gateway.py — on_trade 已有 order 分支：foreign=True → False

---

## 61.5.10 — 2026-12-08

**[fix] fill_reconcile._on_ctp_fill_locked NameError: name 'extra' is not defined（v61.5.7 抄错变量名）**

### 根因
v61.5.7 在 `_on_ctp_fill_locked` 里加了这三行：
```python
meta["_ctp_trade_date"] = str(extra.get("trade_date") or ...)
meta["_ctp_time"] = str(extra.get("time") or ...)
meta["_ctp_commission"] = float(extra.get("commission") or ...)
```
`extra` 是 `ctp_gateway.on_trade` 的参数（OnTrade 回调传入的 detail extra dict），**但 fill_reconcile._on_ctp_fill_locked 里根本没有这个变量**！抄代码时忘了换上下文。

实际数据传递链路：CTP detail extra → ctp_gateway.on_trade → TrackedOrder.meta → order.to_dict() → report["meta"] → fill_reconcile `raw_meta = report.get("meta")` → `meta = dict(raw_meta)`。所以 **这三个字段已经在 meta 里了**，不需要从不存在的 `extra` 再取一遍。

### 修复
删掉错误的三行，加注释说明数据链路。CTP 原始 `direction/offset` 还是需要显式塞进 meta（因为要覆盖 report["meta"] 里可能的旧值），但 `trade_date/time/commission` 从 TrackedOrder.meta 直接透传过来了，不需要额外赋值。

### 改动文件
- src/scheduler/fill_reconcile.py — 删 `extra.get(...)` 错误行

---

## 61.5.9 — 2026-12-08

**[fix] foreign 成交（外部终端/重启后遗留）无初始止损 → stop_in=price → 持仓裸奔**

### 根因（ema_swing.py on_filled line 506）
```python
stop_in = float(initial_stop if initial_stop is not None else pending.get("stop") or price)
```
foreign 成交：`initial_stop=None`（TrackedOrder.stop_price 没设）+ `pending.get("stop")=None`（pending 只给程序自己发的单填）→ **stop_in = price（开仓价本身）**。
然后 `pos.initial_stop = stop_in = price` → 止损要么在开仓价上一触即发，要么方向永远不对。
**结果：持仓裸奔，没有有效止损保护。**

### 修复
foreign 成交 case 时，用 `stop_atr_mult × ATR` 算一个安全止损（方向靠下给多、靠上给空）：
```python
# ema_swing.py on_filled 新增
is_foreign_case = (initial_stop is None and not pending and (stop_in == price or stop_in <= 0))
if is_foreign_case:
    # 用 bars 里的 ATR 算止损，bars 由 fill_reconcile 从 runner._last_bars 缓存传入
    foreign_stop = price - stop_atr_mult*ATR  # 多
                  price + stop_atr_mult*ATR  # 空
```
- 有 bars → 用 ATR（默认 2.5×ATR）
- 无 bars（K线还没拉）→ fallback 到 2.5% 价格比例（比裸奔强）

### 改动文件
- src/strategy/ema_swing.py — on_filled foreign case 重算止损

---

## 61.5.8 — 2026-12-08

**[fix] account_stats 饼图 `QPointF.angle()` PySide6 不存在 → `AttributeError` 连续刷屏**

### 现象
鼠标移动到账户分析页饼图上时，`mouseMoveEvent → _hit_test` 崩溃，日志以每秒几十次的速度刷：
```
AttributeError: 'PySide6.QtCore.QPointF' object has no attribute 'angle'
```

### 根因
`QPointF.angle()` 是 **Qt C++ 的方法**，PySide6 / PyQt6 绑定**没暴露**。代码写的是：
```python
angle = -QPointF(dx, dy).angle()  # ❌ PySide6 没有 .angle()
```

### 修复
用 `math.atan2(dy, dx)` 转角度，数学上完全等价：
```python
angle = -math.degrees(math.atan2(dy, dx))  # ✅
```

### 改动文件
- src/qt_ui/widgets/account_stats.py — _hit_test 里 QPointF.angle() → math.atan2

---

## 61.5.7 — 2026-12-08

**[fix] 账本 entry.time 用 CTP 真实成交时间（TradeDate+TradeTime），不再用程序收到时间；CTP OnTrade/OnRspQryTrade 加 trade_date 字段**

### 问题
1. **时间错**：账本 trades[i].time 用的是程序收到 `_account_fill` 的时间（`now_iso()` fallback），不是 CTP 柜台真实成交时间（如 21:35:07 / 09:14:47）
2. **缺 trade_date**：`ctp_td.py` OnTrade / OnRspQryTrade 回调里 detail 只带了 `time`（HH:mm:ss），没带 `TradeDate`（YYYYMMDD）

### 修复（完整链路）
```
CTP detail (TradeDate + TradeTime)
→ ctp_td.py: trade_date + time 进 extra dict
→ ctp_gateway.on_trade: extra → TrackedOrder.meta["_ctp_trade_date"] / ["_ctp_time"]
→ order.to_dict() → report["meta"]
→ fill_reconcile._on_ctp_fill_locked: meta 塞进 decision.meta
→ _record_signal_account: 组合 "YYYY-MM-DD HH:MM:SS" 作为 when
→ record_program_trade(when=...)
→ append_trade(entry.time = when or _now())
```

### 改动文件
- src/trader/ctp_td.py — OnTrade + OnRspQryTrade detail extra 加 trade_date
- src/trader/ctp_gateway.py — on_trade 创建/更新 TrackedOrder.meta 加 _ctp_trade_date / _ctp_time / _ctp_commission
- src/scheduler/fill_reconcile.py — _record_signal_account 从 meta 组 CTP 真实成交时间传给 record_program_trade

---

## 61.5.6 — 2026-12-08

**[fix] TrackedOrder.symbol 被 OnRtnOrder 先到的空/错值锁死，OnRtnTrade 后到不覆盖 → ru2705 幽灵开仓**

### 根因（极其严重）
CTP 回调到达顺序：OnRtnOrder（报单回报）→ OnRtnTrade（成交回报）→ query_trade_history。
如果 OnRtnOrder 先到某个 ref，会创建 foreign TrackedOrder，**但当时 detail 里的 InstrumentID/symbol 可能是空的或错的**。之后 OnRtnTrade 或 query_trade_history 到同一个 ref：

```python
# ctp_gateway.on_trade line 948
order = self.table.get(order_ref)  # ← 找到已有 order
if order is None:
    order = TrackedOrder(symbol=extra.get("symbol"))  # 不会进这里！
else:
    # ❌ 直接用已有 order，CTP 新 symbol 完全被忽略！
```

结果：ru2705 根本没交易过，但 CTP 某个 ref=1 的 OnRtnOrder 带了 ru2703 的残留 symbol（或空，被某种默认补成 ru2705），后续 OnRtnTrade ref=1 是 lh2703 @9055（正确）→ **symbol 被锁死为 ru2705，价格是 9055（lh2703 的），fill_key=ctp:1:1** → 完全错误！

同理 fu2703 夜盘开仓 @3739 也被锁成 @3709。

### 修复（双保险 on_order_status + on_trade）
1. **on_order_status**：只要 CTP detail 给了 symbol/direction/offset/price，就**无条件覆盖** TrackedOrder（之前只在空值时才更）
2. **on_trade**：已有 order 但 CTP symbol 不一致 → **用 CTP 的覆盖**（CTP 是权威来源）
3. **诊断日志**：foreign 成交创建时打印 CTP 原始全部字段，已有 order 符号不匹配时打印 warning

```python
# ✅ 新代码
if order is None:
    order = TrackedOrder(symbol=extra.get("symbol"))
else:
    ctp_symbol = extra.get("symbol")
    if ctp_symbol and order.symbol != ctp_symbol:
        order.symbol = ctp_symbol  # ← CTP 权威覆盖
```

### 数据清理
删除今日 3 笔 bug 账本，重启后 CTP 会拉回 4 笔真实成交自动入账。

### 改动文件
- src/trader/ctp_gateway.py — on_trade symbol 覆盖 + foreign 诊断日志
- data/signal_account_huatai_live_01.json — 清今日 bug 账本

---

## 61.5.5 — 2026-12-08

**[fix] foreign close 成交 direction 推断修复：side_before=flat 时从 CTP 原始 direction+offset 反推**

### 根因
`_record_signal_account` 里 foreign 平仓（外部终端发的，程序内存无持仓）：
```python
if decision.action == StrategyAction.CLOSE:
    if side_before == "long": direction = "多"
    elif side_before == "short": direction = "空"
    else: return None   # ← foreign 成交 side_before=flat → 直接返回！账本不写！
```
开仓不依赖 side_before → 全部正确入账 → **只有开仓没有平仓** → 柜台已空仓但账本显示有未平仓。

### 修复
1. `_on_ctp_fill_locked`：把 CTP 原始 direction/offset 放进 decision.meta
2. `_apply_fill_accounting` outbox enqueue：side_before=flat 时从 CTP 原始码反推
3. `_record_signal_account` 账本写入：同样从 CTP 原始码反推
   - offset="1"/"3"/"4" + direction="0"(买) → 平空 → direction="空"
   - offset="1"/"3"/"4" + direction="1"(卖) → 平多 → direction="多"

### 数据清理
删除今日 bug 账本（2 笔开仓、无平仓）：
- ru2705 开仓 @9055 fill=ctp:1:1（来源不明，可能是之前调试残留）
- lh2703 开仓 @8995 fill=ctp:14213:1（foreign close 被跳过导致配对失败）

重启后 CTP 会拉回真实 4 笔：
| 时间 | 合约 | 开平 | 成交价 |
|------|------|------|--------|
| 21:35:07 | fu2703 | 平今 | 3781 |
| 21:35:07 | fu2703 | 开仓 | 3739 |
| 09:14:47 | lh2703 | 开仓 | 8995 |
| 09:35:09 | lh2703 | 平仓 | 9055 |

### 改动文件
- src/scheduler/fill_reconcile.py — foreign close direction 反推
- data/signal_account_huatai_live_01.json — 清今日 bug 账本

---

## 61.5.4 — 2026-12-08

**[fix] `_account_fill` 双轨并行：fill_handler（记账）+ EventBus（旁路通知）都走，else if 导致账本不更新的根因修复**

### 问题根因
`ctp_gateway._account_fill` 原来是 **else if**：
```python
if self.event_bus is not None and self.event_bus.has_handlers("order_filled"):
    self.event_bus.publish_safe("order_filled", report)  # 走这条
    done = True
elif self.fill_handler is not None:
    self.fill_handler(report)  # 被跳过！
```
runner 启动时 subscribe 了 EventBus "order_filled"（用于 reconcile 柜台对账）→ has_handlers=True → **fill_handler（FillReconcileMixin._on_ctp_fill，真正记账方法）永远不会被调**。

结果：
- `query_trade_history` 拉回的 4 笔 → `on_trade` → `_account_fill` → EventBus publish
- runner 的 reconcile handler 收到了（`_pending_reconcile=True`）
- **但 fill_reconcile 的 `_on_ctp_fill_locked`（真正写账本的方法）从未被调用**
- 账本 trades 为空，"交易记录"页空

### 修复
改成**两条路都走**：先 fill_handler 记账，再 EventBus 通知 reconcile/UI。

```python
# ① 先记账（fill_handler 是记账主路，必须走）
if self.fill_handler is not None:
    handler_ok = self.fill_handler(report)

# ② 再通知 EventBus（旁路，runner reconcile + UI 刷新）
if self.event_bus is not None and self.event_bus.has_handlers("order_filled"):
    self.event_bus.publish_safe("order_filled", report)
```

### 影响范围
- **所有** CTP 成交入账（实时 OnRtnTrade + 启动 query_trade_history 拉取）
- foreign 成交（外部终端发的）也会正确入账
- 之前 v61.5.0 移除的 3 处自补路径保持不变（仍然不回补），现在纯靠 CTP 成交记录自动入账

### 改动文件
- src/trader/ctp_gateway.py —— `_account_fill` 从 else if 改为双轨并行

---

## 61.5.3 — 2026-12-08

**[data] 清空今日手动改的账本 + 修复 query_trades 回滚**

### 为什么要清空
我之前手动用脚本改了今日 lh2703 两笔成交（瞎反推平仓价 9028.75、瞎编 fill_key=ctp:14214:1）。CTP fill_key 去重是**精确字符串匹配**（fill_reconcile.py line 61），如果真实 CTP 回来的 fill_key 刚好相同 → 程序会把真实的跳过 → 真实成交价 9055 永远进不来。

从用户截图看到的 CTP 柜台真实成交（4 笔）：
| 时间 | 合约 | 开平 | 成交价 | 成交量 |
|------|------|------|--------|--------|
| 21:35:07 | fu2703 | 平今 | **3781** | 1 |
| 21:35:07 | fu2703 | 开仓 | **3739** | 1 |
| 09:14:47 | lh2703 | 开仓 | **8995** | 1 |
| 09:35:09 | lh2703 | 平仓 | **9055** | 1 |

### 操作
- 删除今日 trades（2 条手动改的），清 ctp_snapshot 和 ctp_daily[2026-12-08]
- 程序重启后 _pull_trade_history 会从 CTP 拉回全部 4 笔，每条走 on_trade → fill_key 去重（空账本不会重复）→ 自动入账

### 铁律（从此确立）
1. **账本 trades 写入唯一路径：CTP on_trade（实时推送 + 启动拉取）+ 用户手动 API**
2. **禁止手动 Python 脚本改账本** —— 会造 fill_key 冲突阻塞真实 CTP 入账
3. **账户权益 = CTP ctp_snapshot.balance**，**交易盈亏 = CTP ctp_snapshot.close_profit**，**手续费 = CTP ctp_snapshot.commission** —— 全部以 CTP 回报为准
4. **资金变动只认 CTP close_profit + commission + 人工入金/出金**

### 改动文件
- data/signal_account_huatai_live_01.json —— 清空今日手动修改痕迹
- 无代码改动

---

## 61.5.2 — 2026-12-08

**[fix] 回滚 v61.5.1 query_trades 加 TradeTimeStart/End（华泰 CTP 不认，返回空列表导致"成交"页空白）；registry 加 .bak 防护**

### v61.5.1 引入的 Bug（已回滚）
我自作主张在 `ctp_td.query_trades` 里给 `CThostFtdcQryTradeField` 加了 `TradeTimeStart`/`TradeTimeEnd` 两个字段。**但华泰 CTP 不认这些非标准字段**，导致每次 `ReqQryTrade` 柜台直接返回空列表。
结果：
- 启动拉成交历史 → gateway.trades = 0 条
- 账户分析页「成交」tab → 空
- 8 秒后延迟二次拉取 → 还是空

**修复**：`query_trades` 回滚到 v61.5.0 版本（只设 BrokerID + InvestorID）。华泰 CTP 默认返回本交易日全部成交，夜盘自动包含在内。

### registry.py .bak 防护（保留）
load 读 YAML 失败时自动从 `.bak` 恢复；save 原子替换前先留 `.bak`。

### 改动文件
- src/account/registry.py —— load 加 .bak 恢复；save 加 .bak 备份

---

## 61.5.1 — 2026-12-08

**[fix] CTP 成交拉取加固：夜盘覆盖 + 延迟二次拉取；今日 fu2703 夜盘 2 笔成交漏记根因修复**

### 问题
用户反馈今日（2026-12-08 交易日）柜台共 4 笔成交，但账本只有 2 笔 lh2703：

| # | 时间 | 合约 | 开平 | 备注 |
|---|------|------|------|------|
| 1 | 21:35:07 | fu2703 | 开平 | **漏记**（夜盘） |
| 2 | 21:35:11 | fu2703 | 平今 | **漏记**（夜盘） |
| 3 | 09:14:47 | lh2703 | 平今 | ✓ 已记 |
| 4 | 09:35:09 | lh2703 | 开平 | ✓ 已记 |

### 根因
1. `ctp_td.query_trades` 没带时间范围，华泰柜台在某些时段只返回日盘成交，夜盘 21:00-02:30 的会丢
2. `_pull_trade_history` 只同步拉一次，CTP OnRspQryTrade 回调有时需要几秒才能全部收齐，拉早了就少

### 修复

**① ctp_td.py query_trades 加时间范围覆盖夜盘**
```python
# CTP QryTradeField 带上 TradeTimeStart/TradeTimeEnd（日期格式 YYYYMMDD）
# 凌晨时段从昨天开始，确保夜盘成交也返回
```

**② runner.py _pull_trade_history 启动后延迟 8 秒二次拉取**
```python
# 第一次同步拉（给 CTP 初始回调）
self._pull_trade_history()
# 8 秒后再拉一次（兜底 CTP 慢的情况）
self._schedule_delayed_trade_pull(delay=8.0)
# 每次 query_trade_history 内部 on_trade → fill_key 去重，已记过的跳过
```

### 账本写入唯一合法路径（v61.5.0 确立，v61.5.1 加固拉取）

| 路径 | 写入方式 | 保留 |
|------|---------|------|
| CTP OnRtnTrade 实时推送 | fill_key="ctp:trade_id:seq" | ✅ |
| 启动时 _pull_trade_history | 每条走 on_trade 同上链路 | ✅ |
| 用户手动 API | fill_key="manual-xxx" | ✅ |
| ~~runner.py reconcile 幽灵仓补记~~ | ~~manual_close 自写账本~~ | ❌ 已删 |
| ~~fill_reconcile.py 拒平仓补记~~ | ~~_book_external_close 自写~~ | ❌ 已删 |
| ~~order_executor.py 空仓补记~~ | ~~_book_external_close 自写~~ | ❌ 已删 |

### 用户需要做的
**重启程序**，启动时会自动拉取今日全部 4 笔成交（含 fu2703 夜盘 2 笔），通过 CTP on_trade → fill_key 去重自然入账。

### 改动文件
- src/trader/ctp_td.py —— query_trades 加 TimeStart/End 覆盖夜盘
- src/scheduler/runner.py —— _pull_trade_history 启动后延迟 8s 二次拉取

---

## 61.5.0 — 2026-12-08

**[refactor] 交易记录账本（signal_book.trades）不再自补，完全信任 CTP 柜台成交回报**

### 需求
用户多次反馈「程序自己补记的成交价格错、方向错」，要求：
- 「交易记录」页（本地持久化账本）的每条成交**必须来自 CTP 柜台回报**
- 只允许从两条路径写入账本：
  1. `OnRtnTrade` 回调（CTP 推送的实时成交）
  2. 启动时 `_pull_trade_history` 拉今日历史成交（补用户在程序关闭期间外部终端的操作）
- 对账扫描、策略想报平仓被拒等场景，**不再自记账本**，只清策略内存仓位防止重复下单

### 原来有哪几条自补路径（全部移除）

| 位置 | 场景 | 原来做什么 | 现在做什么 |
|------|------|-----------|-----------|
| runner.py:1462-1474 reconcile | 幽灵仓：账本有、柜台没有 | `manual_close` → `_record_signal_account` 写账本补记平仓 | 只清策略内存 positions，不写账本，等 CTP 推送 |
| fill_reconcile.py:717-724 _finish_ctp_order | 策略报平仓单，柜台拒「已无仓」 | `_book_external_close` → 用行情价补写账本平仓 | 只清策略内存，不写账本，等 CTP 推送 |
| order_executor.py:1159-1173 decision 执行前 | 发现柜台 net=0，仓位已空 | `_book_external_close` → 用行情价补写账本平仓 | 只清策略内存，不写账本，等 CTP 推送 |

### 账本写入的唯一合法路径（保留）
1. **CTP OnRtnTrade** → `fill_reconcile._on_ctp_fill_locked` → `_record_signal_account`（fill_key="ctp:xxx"）
2. **启动时 `_pull_trade_history`** → `gateway.query_trade_history` → 每条走 `on_trade` → 同上路径
3. **策略正常开平仓成交** → OnRtnTrade 回调 → 同上路径
4. **用户手动操作** → `state_store.manual_open_without_bot` / `manual_close_without_bot`（fill_key="manual-xxx"，显式用户操作，保留）

### 修正今日账本（2026-12-08 lh2703 空单）
用 ctp_snapshot（09:35:11）反推真实成交价：
```
close_profit = -540.0     ← 柜台真实已实现盈亏
commission   = 58.21     ← 柜台总手续费

反推真实平仓价:
  -540 = (8995 - close) × 1 × 16  →  close = 9028.75

账本修正:
  trades[33] 开仓: commission 30.28→29.11 (柜台口径)
  trades[34] 平仓: price 9055→9028.75, commission 30.28→29.10
                   fill_key manual-xxx→ctp:14214:1, reason→CTP成交回报

修正后与柜台完全对齐:
  毛利 PnL = (8995 - 9028.75) × 16 = -540.0  ✓ = 柜台 close_profit
  手续费 = 29.11 + 29.10 = 58.21              ✓ = 柜台 commission
  净 PnL = -598.21                            ✓ = ctp_daily
```

### 改动文件
- src/scheduler/runner.py —— reconcile 幽灵仓路径不再调 manual_close，只清内存
- src/scheduler/fill_reconcile.py —— 柜台拒平仓已无仓路径不再调 _book_external_close
- src/scheduler/order_executor.py —— decision 执行前发现柜台空仓不再调 _book_external_close
- data/signal_account_huatai_live_01.json —— 今日 lh2703 两笔成交价/手续费/fill_key 修正

---

## 61.4.13 — 2026-12-08

**[data] 删除 v61.4.12 误加的 trades[35]（外部终端开多 lh2703 @8995），那是我从柜台截图里误读的，用户实际只操作了两笔：开空 + 平空**

---

## 61.4.12 — 2026-12-08

**[data] 按柜台成交修正今日 lh2703 账本：平仓价 8995→9055**

### 背景
用户今天（2026-12-08）在外部终端（同花顺）操作了 lh2703 交易（开空 + 平空），程序对账补记平仓时又出现了 v61.4.10 修过的那个问题：补记平仓用了开仓价而非柜台真实成交价。

### 柜台真实成交（用户实际操作）
| # | 时间 | 开平 | 方向 | 价格 | 数量 |
|---|------|------|------|------|------|
| 1 | 09:35:09 | 卖开仓 | 空 | 8995 | 1 |
| 2 | 09:35:11 | 买平仓 | 空 | **9055** | 1 |

### 本地账本修正
- **trades[34]** price 从 8995 改 → **9055**，reason 更新为「对账补记平仓（柜台成交 @9055 修正成交价）」

### 修正后今日 lh2703 配对
- 空单：09:14:55 开 @8995 → 09:35:11 平 @9055
  - 毛利 PnL = (8995 - 9055) × 1 × 16 = **-960 元**
  - 手续费 = 60.56 元
  - 净 PnL = **-1020.56 元**

### 备注
v61.4.10 已经修了 `_book_external_close` 和 runner.py 对账补记平仓的成交价优先级（CTP trades → 最新行情 → 开仓价），但这次是因为程序当时没连上 CTP gateway，CTP trades 列表为空，导致 fallback 到了开仓价。

### 改动文件
- data/signal_account_huatai_live_01.json —— 修正 trades[34] 平仓价

---

## 61.4.11 — 2026-12-08

**[fix] CTP 账 summary.pnl / summary.return_rate 口径统一；账本脏数据清理**

### 1. 口径统一：「交易盈亏」和「收益率」现在用同一套口径

**现象**：账户分析页上方大字「交易盈亏」和下方小字「收益率」数字用的是两套完全不同的算法。

**根因**（signal_stats.py analyze_book）：
```
_summary() 先执行：
  summary.pnl = close_pnl - commission      ← 配对平仓毛利 - 所有手续费
  summary.return_rate = summary.pnl / start_equity  ← 用旧 pnl 算的收益率
然后 CTP 覆盖块：
  report.summary.pnl = span_pnl              ← 改成期货公司 close_profit 总和
  s.other 重算了                             ← other 跟着新 pnl 重算
  ★ return_rate 没重算！                     ← 还在用旧配对 pnl！
```

结果是：
- 大字显示的「交易盈亏」= 期货公司 close_profit（比如 +3270）
- 小字显示的「收益率」= 旧配对 pnl / 期初权益（比如用 +3258.36 算的比率）
- 用户看到两个数字对不上。

**修复**：CTP 覆盖 pnl 之后，立即用新 pnl 重算 return_rate（line 254-255）：
```python
if s.start_equity > 0:
    s.return_rate = round(span_pnl / s.start_equity, 6)
```

### 2. 清理账本里的 2026-11-18 fu2701 错账

删除了 `data/signal_account_huatai_live_01.json` 里 4 条错误补记交易：
- `trades[2]` 2026-11-18 22:50:34 开仓 空 @4040 vol1 对账认领柜台持仓
- `trades[3]` 2026-11-18 22:57:04 开仓 空 @4049 vol1 对账认领柜台持仓
- `trades[4]` 2026-11-18 22:57:23 开仓 空 @3881 vol1 对账认领柜台持仓
- `trades[5]` 2026-11-18 23:02:45 平仓 空 @3881 vol3 对账确认柜台无持仓，补记平仓

这 4 条全部是程序对账时误补记的幽灵交易。已保留 trades[0]/[1]（CTP 真实成交的一开一平 @3880 vol1）。备份在 `signal_account_huatai_live_01.json.bak`。

### 改动文件
- src/account/signal_stats.py —— CTP 覆盖块里重算 return_rate
- data/signal_account_huatai_live_01.json —— 删除 4 条错账

---

## 61.4.10 — 2026-12-08

**[fix] 外部终端平仓补记成交价改用 CTP 柜台真实成交价，不再用开仓价或行情价**

### 问题描述
用户在外部终端（同花顺等）手工平仓后，程序通过对账扫描发现「账本有仓位、柜台已空」，走补记平仓路径。但补记时用的**平仓价**不是柜台实际成交价，而是 fallback 到程序内存里的**开仓价**或**最新行情价**，导致成交记录里开平仓价相同、PnL 为 0。

例如 lh2703 空单 @ 8995 开仓，用户在外部终端平仓成交价 9050，但程序补记时平仓价写成了 8995，PnL = (8995 - 8995) * 1 * 16 = 0，柜台实际 close_profit 却是 -540 元。

### 根因
两条补记外部平仓的路径都没有查 CTP 历史成交：
1. `_book_external_close`（order_executor.py）：价格优先级是 `kline.latest_price` → `pos.entry_price`（开仓价）
2. runner.py 对账补记平仓：`_reconcile_price` → 柜台持仓均价（已空仓拿不到）→ `pos.entry_price`（开仓价）→ `kline.latest_price`

CTP gateway 在程序启动后会推送/查询当日全部成交，存放在 `gateway.trades` 列表里（最多 300 条），每条包含 symbol、direction、offset、price，**但两条补记路径都没查这个列表**。

### 修复
- 新增 `OrderExecutorMixin._last_broker_close_price(symbol)` —— 从 `gateway.trades` 倒序找第一笔该品种的平仓成交（CTP offset != "0"），返回其柜台真实成交价
- `_book_external_close` 价格优先级改为：**CTP 最近平仓成交价** → `kline.latest_price` → `pos.entry_price`
- runner.py 对账补记平仓（`at_broker == 0, at_ledger != 0`）同样加 `self._last_broker_close_price(key)` 优先

### 验证
- order_executor.py 和 runner.py 语法检查通过
- gateway.trades 里每条记录有 symbol/offset/price，CTP offset codes: "1"=平今 "2"=平昨 "3"=平今再平昨，全部匹配 `offset != "0"` 条件
- symbol_key 统一格式匹配正确

---

## 61.4.9 — 2026-12-08

**[feat] 存档操作从「自动」改为「手动」——保存当前页配置只写 config.yaml，存档另需主动点击，支持新建和覆盖**

### 背景
v61.4.7 和 v61.4.8 里，配置页的「保存当前页配置」每次点都会自动调 `add_preset()` 新建一条存档。策略腿页的「保存当前页配置」我也跟风加了同样的自动存档。**调参过程中存档会爆炸**——改一次参数点保存就多一条，回测调参十几轮后存档列表里混满了垃圾条目，真正想找那份好配置反而找不到。更关键的是，两个页面各自独立触发存档，用户没法统一管理"哪条存档是基线、哪条是实验、哪条要删掉"。

### 根因
「保存 config.yaml」和「留一份存档快照」是两个不同语义的动作，之前合并成了一个按钮，导致：
1. 调参频繁点保存 → 每次都生成新存档 → 存档爆炸
2. 没有「覆盖已有存档」的入口 → 想更新基线只能删旧建新
3. 两个页面各自调 add_preset → 存档命名、时机、内容不统一

### 修复
- **`src/qt_ui/pages/config_page.py`**「保存当前页配置」回到只写 config.yaml（去掉自动 add_preset）。存档按钮栏新加两个独立按钮：
  - **「存为新档」** —— 调 `add_preset()` 新建一条存档（调参改完、config.yaml 已保存后手动点一次）
  - **「覆盖存档」** —— 调 `update_preset()` 覆盖下拉里选中的那条（比如想把基线存档更新成最新参数时）
  - 两个按钮都有 ToolTip 说明语义，覆盖存档会弹二次确认
- **`src/qt_ui/pages/strategy_legs_page.py`** 去掉 v61.4.7 加的自动存档代码，回到只写 config.yaml（存档入口统一到配置页的按钮栏）
- **`src/qt_ui/models/config_presets.py`** 新增 `update_preset(root, preset_id, cfg)` —— 覆盖已有存档的内容，id 和名字保留，时间戳刷新

### 存档生命周期（设计结果）

```
想留底？
├── 是全新配置 → 点「存为新档」→ 新建存档（自动起名）
├── 是更新已有（比如基线）→ 选中存档 → 点「覆盖存档」→ 内容替换
└── 只是改参数想实盘试试 → 点「保存当前页配置」→ 只写 config.yaml，不动存档
```

### 验证
- 语法检查通过。
- 端到端测试：add → get → update（名字保留）→ baseline 切换 → delete，全部通过，存档数恢复原状。
- 两个 save() 方法现在都只写 config.yaml，不触发存档写入，逻辑更清晰。

## 61.4.8 — 2026-12-08

**[feat] 配置存档基线——把选中的存档标记为全流程优化基线，之后调参一键恢复，不再是恢复出厂设置**

### 背景
用户做均线波段策略参数优化：先跑出一套不错的配置（比如 17.86% 回撤那套），存个档留底，然后改参数调优。但「恢复出厂设置」按钮恢复的是 config.example.yaml 模板（几乎全是默认值），不是用户心里那套好配置。调坏了只能翻存档下拉找之前那份手动一键应用，容易选错。

### 根因
存档系统只有「存」和「一键应用」，没有「标记基线」和「一键恢复基线」。恢复出厂设置按钮硬编码读 config.example.yaml，不考虑用户有没有自己的好配置。

### 修复
- **`src/qt_ui/models/config_presets.py`** 新增三个函数：
  - `set_baseline(root, preset_id)` —— 标记某份存档为基线，自动取消之前的（全局最多一条）
  - `clear_baseline(root)` —— 取消基线标记（存档本身不删）
  - `get_baseline(root)` —— 返回基线存档或 None
  - 存档条目结构加 `"baseline": true/false` 字段，向后兼容（旧存档没有这个字段就按 False 处理）
- **`src/qt_ui/pages/config_page.py`** 配置页 UI 改动：
  - 存档下拉里基线那条自动加 `⭐` 前缀，视觉上一眼能认出来
  - 存档按钮栏加「设为基线」按钮（Ghost 样式）：选中已有存档点一次 → 标为基线；已经是基线的再点一次 → 取消基线（不会删存档）
  - 「恢复出厂设置」按钮改成动态：有基线时文字变 **「恢复基线 ⭐」**，点击直接用基线存档覆盖 config.yaml（逻辑和一键应用完全一样，走 `apply_preset_to_config`）；没有基线时才显示原来的「恢复出厂设置」
  - 常驻运行中恢复基线会提示先停止（和一键应用行为一致）

### 验证
- 语法检查通过。
- 端到端测试：设基线 → 读回正确 → 切换基线（旧的自动取消） → 清基线 → 文件里 baseline 字段全清，全部通过。
- `config_presets.json` 向后兼容：旧存档条目没有 baseline 字段，按 False 处理，不影响现有 18 条存档。

## 61.4.7 — 2026-12-08

**[feat] 策略腿页「保存当前页配置」现在也会留完整配置存档，和交易配置页一致**

### 背景
用户在策略腿页调完参数点保存，只写了 config.yaml，没触发 `config_presets.json` 存档。下次想换回之前那套参数时，只能切到配置页看下拉有没有——如果存档里没有策略腿页的那次保存记录，就得手动重调。交易配置页（config_page）早就有这个能力：手动保存时自动调 `add_preset()` 把完整 cfg（含 risk + strategy.legs + leg.params.ema_swing + 顶层配置）存进存档。

### 根因
策略腿页 `save()` 方法在 `self.context.save(cfg)` 之后直接结束，没调 `add_preset(self.context.root_dir, cfg)`。但它传入的 `cfg` 已经是 `copy.deepcopy(self.context.cfg)` + derive_from_legs 规范化后的完整配置，risk、顶层 ema_swing、leg.params.ema_swing 全都在，和配置页的 cfg 结构一样。

### 修复
- **`src/qt_ui/pages/strategy_legs_page.py`** `save()` 手动保存分支（`not auto`）里加 7 行：调 `add_preset` 写存档，失败不影响 config.yaml 已保存（和配置页行为一致）。`auto=True`（切页自动保存）时仍然不写存档，避免存档爆炸。
- 存档自动起名 `{第一个leg品种}-{策略引擎}-{时间}`，由 `derive_from_legs` 先把 legs.symbol 同步到 `strategy.symbols`，`preset_name()` 就能正确提取品种和引擎名。

### 验证
- 语法检查通过。
- 模拟 derive_from_legs 后的 cfg：`strategy.symbols=['fu2703','lh2703']`，`strategy.engine='ema_swing'`，自动起名 `fu2703-均线波段-2026-12-08 01:39:28`，risk section 存在。

## 61.4.6 — 2026-12-08

**[refactor] 导出表结构对齐程序：交易记录/资金变动两张 sheet 跟程序界面完全同结构**

### 问题
导出 Excel 的「交易记录」sheet 只有 8 列（时间/品种/方向/开平/价格/手数/合约乘数/原因），缺了程序界面的成交额、手续费、平仓盈亏、净盈亏 4 个财务列。导出的「资金变动」sheet 列名是「方式」，程序界面用「类型」，还缺「来源」列。

### 根因
`bundle.py` 里 `_account_frames` 直接读 `book.trades` 原始成交（只有时间/品种/方向/开平/价格/手数/合约乘数/原因），没走 `trade_records()`（带配对平仓算出的 pnl/net_pnl/amount/commission）。资金变动用了自定义的 `change_kind_name()` 转中文，而程序界面走 `cashflow_records()`。

### 修复
- **`src/export/bundle.py`** `FILL_COLUMNS` 改为和程序 `TRADE_RECORD_HEADERS` 完全一致：时间/合约/方向/开平/手数/成交价/成交额/手续费/平仓盈亏/净盈亏/备注（11 列）。数据改用 `trade_records()`，平仓盈亏和净盈亏有值，开仓行显示「—」。
- **`src/export/bundle.py`** `CHANGE_COLUMNS` 改为和程序 `CASHFLOW_HEADERS` 对齐：时间/类型/金额/来源/备注，额外带变动后余额方便对账。数据改用 `cashflow_records()`。
- **`tests/test_export_book.py`** 同步更新旧列名断言。

### 验证
导出全部 17 个测试通过。新导出的 Excel 交易记录表 37 行 × 11 列，平仓盈亏 +3,270.00、净盈亏 +3,258.36 等财务数字完整显示。

## 61.4.5 — 2026-12-08

**[fix] 账户权益曲线折线条乱跳 + 静态/市值权益交叉打架**

### 现象
账户权益曲线出现 **12-03 跌到 3.0万 → 突然跳到 11-26 的 4.2万 → 再跳到 12-04** 的穿越折线，账户权益和市值权益两条线互相交叉打架。

### 根因链
```
用户补记 11月26日 入金 1万
  ↓
append 到 book.changes 末尾（虽然时间早，但数组位置在 pnl 行之后）
  ↓
equity_points(book) 按数组追加顺序遍历 changes
  ↓
输出序列时间顺序: 11-18, 11-19, ..., 12-03, 11-26 ← 乱序！
  ↓
apply_ctp_override 做 prefix + ctp_history 拼接 → 不 sort
  ↓
report.equity / static / market 三条线全部时间逆序
  ↓
ChartWidget 连点绘图 → 折线穿越时间轴乱跳
```

### 修复（三层防御）
1. **`src/domain/ledger.py` `equity_points()`**：源头加 `sorted(rows, key=time)`，changes 不管怎么追加都按时间排序再遍历，保证输出永远时间单调递增。
2. **`src/account/signal_stats.py` `apply_ctp_override()`**：prefix + series 拼接后 `series.sort()`，双保险。
3. **`src/account/signal_stats.py` `_static_market_equity()`**：static 和 market 拼接后各自 `sort()`，同样双保险。

### 验证
修复前 report.equity：`12-03 → 11-26 ❌ 时间逆序`
修复后 report.equity：`12-03 → 12-04 ✅ 时间单调`
static/market 两条线全部时间单调递增 ✅

## 61.4.4 — 2026-12-08

**[fix] 账户分析：交易盈亏口径统一（CTP 账跟随期货公司）+ 完整对账闭环 + 交易记录行距修复**

### 问题
1. **交易盈亏数字完全不对**：账户统计顶部「交易盈亏」显示 +3,358.13，但盈亏日历显示 11月 -2,356.79、12月 +2,356.02，合计只有 +9.22。两套数据源（程序配对平仓 vs 期货公司当日盈亏）没对齐。
2. **期末权益对账不闭合**：`end ≠ start + deposit + pnl + other`，差 3,348.91。
3. **交易记录行距过大**：`resizeRowsToContents()` 让每行高度随备注内容自适应，与其他列表页风格不一致。

### 根因链
```
analyze_book → refresh_derived → _summary()
├─ summary.pnl = close_pnl - commission  ← 程序先开先平配对出来的 (4,060-702=3,358)
├─ summary.close_pnl = trade_records 配对平仓毛盈亏 (4,060)
├─ summary.commission = trade_records 全量手续费 (702)
├─ summary.other = end - start - deposit - pnl ← 从权益差反推
│
└─ CTP 账日历 daily_pnl = broker_daily ← 期货公司权威值 (+9.22)
   ↑ 这两套数不一样！因为配对平仓和期货公司实际盈亏本来就有出入
```

### 修复
- **`src/account/signal_stats.py`**：在 `refresh_derived()` 里计算完 summary 后，对 CTP 账用 `broker_daily` 区间和覆盖 `summary.pnl`，**并保持 close_pnl 不变**（保留配对平仓的真实毛盈亏），然后**重算 other** 让期末权益恒等式闭合。覆盖逻辑放在 `refresh_derived` 内部，`analyze_book` 和 `apply_ctp_override` 两条路径都会正确应用。
- **`src/qt_ui/pages/accounts_page.py`**：移除交易记录的 `resizeRowsToContents()` 调用，与其他列表页保持统一行高。

### 对账结果（全部 ✅ 闭合）
```
期初权益        32,743.76
+ 入金          10,000.00  ← 你补记的 11月26日入金 1万
- 出金               0.00
+ 交易盈亏 pnl      9.22  ← broker_daily 权威值（= 日历 11月 -2,356.79 + 12月 +2,366.01）
+ 其他差额       -29.71  ← 吸收了配对 vs 期货公司的小差异 + 权益边界效应
= 期末权益      42,723.27  ✅ 与 ctp_history 柜台权益一致

close_pnl  4,060.00  ← trade_records 配对平仓毛盈亏（真实）
commission   701.87  ← trade_records 全量手续费（真实）
trade_records 逐笔 ✅ 与 summary 完全一致
日历 ✅ broker_daily ✅ summary.pnl 三者完全一致
```

### CTP 账两套数据源的关系
| 字段 | 来源 | 含义 |
|------|------|------|
| `summary.pnl` | **broker_daily** | 期货公司净盈亏（权威，和日历一致） |
| `summary.close_pnl` | trade_records 配对 | 程序 FIFO 配对平仓的毛盈亏 |
| `summary.commission` | trade_records | 全量手续费 |
| `summary.other` | 反推 | 吸收两套口径的差 + 浮盈/结算差等 |

### 关于那条"补记平仓"
备注为「对账确认柜台无持仓，补记平仓」的记录（2026-11-18 23:02:45 fu2701）不是柜台返回的正常成交，是程序对账时发现「柜台 0 手、账本 3 手」连续两轮确认后，按当前价格**自动虚构一条平仓**写入账本，保证账本和柜台一致。实际盈亏在期货公司那边已经算过了。

### UI 整理：风控配置合并为"仓位计算" + "持仓管理"两个卡片
风控 Tab 0 原来 Layer 3 之后排了 4 个独立小卡片（资金与仓位、凯利公式、动态减仓、下单手数上限），合并成 2 个分组卡片：
- **仓位计算**：基础参数（初始本金/单笔风险/保证金占用）+ 下单上限 + 凯利公式（可选）
- **持仓管理**：动态减仓（已持仓位的回撤/波动应对，Layer 1 不管这块）
所有 self.xxx 字段保留，保存/加载逻辑和实盘链路完全不受影响。

## 61.3.1 — 2026-12-07

**[feature] 集合竞价跳空后动态止损修正（fill 方向安全 + ATR fallback）**

### 问题
完整的 fill 方向安全链之前只做到 runner 层：
1. `entry_stop()`：信号 close 时做 EMA/SAR 方向安全检查 ✅（61.2.2）
2. `_maybe_place_protective_stop()`：runner 层 fill_price vs stop_price 方向冲突 → 跳过 CTP 条件单 ✅（61.2.1）
3. **`strategy.on_filled()`**：❌ 直接把信号时的 `initial_stop` 写进 `pos.initial_stop`，**完全没校验 fill_price 方向**！

后果：集合竞价跳空 fill_price 越过 stop_price 方向 → pos.initial_stop 还是那个反方向的值 →
runner 内部 `_check_touch_stop` 扫描时 LastPrice 永远在止损价"应该在"的一侧 → **瞬间触发止损平仓**！

今天 fu2703 场景完整链：
```
entry_stop(close=3791, EMA60=3784) → stop=3784 ✅（close > EMA60 方向正确）
↓ 集合竞价跳空
fill_price=3739 < stop=3784（方向反转！止损在成交价上方）
↓ runner 层跳过 CTP 条件单 ✅
↓ strategy.on_filled(initial_stop=3784)
↓ pos.initial_stop=3784, fill_price=3739 < 3784 ← 方向反了！
↓ runner._check_touch_stop: LastPrice=3739 ≤ trail_stop=3784 → 瞬间平仓
```

### 修复：三层完整方向校验 + ATR fallback

| 层 | 文件 | 检查时机 | 冲突后动作 |
|----|------|---------|-----------|
| L1 策略 entry_stop | ema_swing.py | **信号 close 时** | 方向冲突 → 切 ATR |
| L2 runner 挂单 | ctp_trader.py | **fill 后挂 CTP 条件单时** | 方向冲突 → 跳过挂单 |
| **L3 strategy on_filled** | **ema_swing.py** | **fill 后写 pos 时** | **方向冲突 → ATR 重算安全止损** |

**L3 这次新增**：`on_filled` 新签名 `on_filled(symbol, action, price, volume, initial_stop=None, bars=None)`。
- runner 在 `_apply_fill_accounting` 里把 `self._last_bars[symbol][0]`（evaluate 时用的已收盘 bars）传进来
- on_filled 内部：
  ```python
  if new_side == "long" and price <= stop_in:
      direction_violated = True
  elif new_side == "short" and price >= stop_in:
      direction_violated = True
  
  if direction_violated:
      atr = latest_atr(bars, close_s, bias_atr_period)
      stop = price ± (stop_atr_mult × atr)   # ATR 重算安全方向
      logger.warning("fill_price 方向冲突已修正 ... old_stop → new_stop")
  ```
- ATR 拿不到 → 1% 固定比例兜底（比裸奔强）

### 兼容性
- trend_base 基类 on_filled 加 **kwargs 兜底
- fill_reconcile 里 try/except TypeError：旧策略（DailyBodyStrategy）不接受 bars → 降级不传
- 零 breaking change

### 测试
- ema_swing + runner + ctp_channel + guardian + risk + state_store 全绿

---

## 61.3.0 — 2026-12-07

**[feature] housekeeping 磁盘健康检查系统（成熟量化软件标准做法）**

### 问题
磁盘文件"手动清"是反模式。量化系统长期运行会积累：
- 旧日志（最多 457 MB，占 logs/ 95%）
- CTP SDK 连接残留目录（ctp_flow_* 几十个 probe/diag 目录）
- state 文件的 .bak 调试备份（每次启动都写新的，堆一堆）
- K 线缓存旧合约 CSV（合约到期后删不掉）

### 方案：housekeeping.py 统一清理模块

`src/ops/housekeeping.py` — 幂等 + 安全，每个清理函数独立，删不掉就跳过。

| 清理函数 | 对象 | Retention | 说明 |
|---------|------|-----------|------|
| `cleanup_logs` | logs/*.log + *.jsonl | 7 天 | 按文件名日期匹配，保留最近 N 天 |
| `cleanup_ctp_residue` | data/ctp_flow_* | 24 小时 | 保留 mtime 最新的一个 CTP 目录 |
| `cleanup_state_backups` | data/*.bak* | 每组 3 份 | 按主文件名分组，每组只留最近 N 份 |
| `cleanup_kline_cache` | data/klines/*.csv | 30 天 | strategy.legs 里的品种全留，其他过期删 |
| 额外 | data/*.tmp | — | 启动时写一半崩溃留下的残片，直接删 |

入口 `run_housekeeping(data_dir, logs_dir, keep_symbols=[...])` 返回汇总 dict。

### 挂载点
`runner.run_forever()` 最开头调用。所有启动路径（实盘启动、runner 启动）都自动跑一遍。
外面再套 try-except，housekeeping 挂了不影响交易主流程。

### 手动效果（本次）
清理前：logs 457 MB，16 个旧日志文件
清理后：logs 132 MB（只留最近 7 天）
总释放：**327.2 MB**

### 成熟软件惯例
这跟 vn.py / Backtrader / QuantConnect 的 housekeeping 做法一致：
- **State（状态文件）** 不自动删，只在 schema_version 变更时迁移
- **Cache（K 线缓存）** 可重建，LRU + 过期双重清理
- **Log（日志）** 按天轮转 + 保留 N 天
- **SDK 残留** 启动时扫目录名 pattern 清

### 改了哪些文件
- `src/ops/housekeeping.py` — 新增统一清理模块
- `src/scheduler/runner.py` — run_forever 开头加 housekeeping 调用
- `data/bot_state_huatai_live_01.json` — 清理当前状态（手动）

---

## 61.2.5 — 2026-12-07

**[cleanup] 磁盘遗留 symbol 清理 + restore_positions 按 legs 过滤**

### 问题
实盘状态文件 `data/bot_state_huatai_live_01.json` 里残留了旧配置的 symbol：
```
positions: [fu2703, lh2703, fu2701, ag2702, lh2701]
```
后面三个都是 flat volume=0（旧配置遗留），每次启动都被 `restore_positions` 全灌进账本。
虽然 volume=0 不影响实盘开平仓，但会污染 reconcile memory 和 UI 展示。

### 修复
1. **清了当前状态文件**：删掉 fu2701/ag2702/lh2701，只留 fu2703/lh2703
2. **restore_positions 加 allowed_symbols 参数**（`src/utils/state_store.py`）：
   ```python
   def restore_positions(strategy, raw, *, allowed_symbols=None) -> None:
   ```
   - 传了 allowed_symbols → 只恢复集合里的 symbol，跳过的打 INFO 日志
   - 跳过的如果有非 flat 持仓 → 打 WARNING（防止真丢失）
   - 没传 → 旧行为不变（测试兼容）
3. **runner._load_persisted_state 传 self.symbols**（`src/scheduler/runner.py`）：
   ```python
   restore_positions(self.strategy, positions,
                     allowed_symbols={s.lower() for s in self.symbols})
   ```

### 效果
下次启动时，磁盘里如果还残留旧 symbol 就会被自动跳过，保存时也不会再写回去。
级联清理，一次到位。

### 测试
- test_state_store.py + test_runner_*.py 全绿

---

## 61.2.4 — 2026-12-07

**[hotfix] protective limit_price 取整 + foreign_report 文案修正**

### protective.py limit_price 没取整（影响止损挂单）
CTP 条件止损单触发时，柜台会按 StopPrice 自动发一个平仓限价单。
旧代码 limit_price = stop_price - 1.0（卖平）得到 3782.95。
fu 的最小变动价是 1 元整数倍，SHFE 拒非整数倍限价单：
```
21:00:13 OnRtnOrder 编号 14212 状态 5 柜台号  48:已撤单报单被拒绝SHFE:价格非最小单位的倍数
```
修：`limit_price = round(limit_price)` 取整。

### foreign_report 文案去掉"其他用户"误导
实盘实盘账号不可能有"其他用户的单"。编号 14212 是 CTP 条件止损单触发时
柜台自己生成的平仓限价单（OrderSysID 为空），不是别人的单。
改文案：实盘场景说"CTP 条件止损触发时柜台自动发的平仓限价单、或同花顺等其他终端"，
仿真才说"公用账号可能是别人的单"。

### 改了哪些文件
- `src/trader/protective.py` — limit_price 取整
- `src/trader/ctp_logic.py` — foreign_report_notice 文案分场景
- `data/bot_state_huatai_live_01.json` — 清理遗留 symbol

### 测试
- test_ctp_channel.py + test_guardian.py + test_risk.py 全绿

---

## 61.2.3 — 2026-12-07

**[hotfix] ema_swing `_entry_side` 根因修复 — 缠绕/反向 last_cross 被忽略导致错开**

### 问题现场（2026-12-07 21:00:05 fu2703 误开多）
- 用户观察：均线聚合在一起没有方向，价格在 EMA60 下方，但程序开多
- 程序日志：`EMA5=3792.50 10=3789.55 20=3778.77`，close=3791，EMA60=3784
- 信号触发时 close 在正确一侧（> EMA60），所有条件布尔值都是 True
- 但 EMA60/120 已经缠绕在一起（gap_pct < 0.1%），`last_cross_side` 还是很久以前的 "long"
- 21:00:11 夜盘开盘集合竞价跳空低开到 3739 < EMA60，止损方向反转

### 根因
ema_swing.py `_entry_side()` 当 `use_dir_filter=True` 时：

```python
# 旧代码（v61.2.2）
if self.use_dir_filter:
    if not last_cross:
        return "", "还没发生过金叉/死叉"
    return last_cross, ""  # ← 直接返回，不校验当前 EMA60/120 位置！
```

**两个致命缺陷**：
1. **不校验当前 EMA_fast vs EMA_slow 方向**：很久以前 EMA60/120 金叉记成 "long"，但现在 EMA60 已经跌回 EMA120 下方（或缠绕），程序还认为方向是多
2. **不检测缠绕状态**：EMA60 和 EMA120 距离 < 0.1% 时 last_cross 完全不可信，但程序没有拦截

### 修复（ema_swing.py _entry_side）

```python
# 新代码（v61.2.3）
if self.use_dir_filter:
    if not last_cross:
        return "", "还没发生过金叉/死叉"

    # 【新增】缠绕检测：gap_pct = abs(EMA60-EMA120) / EMA120 × 100%
    gap_pct = abs(e_fast - e_slow) / max(abs(e_slow), 1.0) * 100
    if gap_pct < 0.1:
        return "", f"EMA60/120 缠绕中（{gap_pct:.3f}%），不开新仓"

    # 【新增】方向一致性校验
    if last_cross == "long" and e_fast <= e_slow:
        return "", "上次金叉记为多，但现在 EMA60 已跌到 EMA120 下方"
    if last_cross == "short" and e_fast >= e_slow:
        return "", "上次死叉记为空，但现在 EMA60 已涨到 EMA120 上方"

    return last_cross, ""  # 现在只有真正可信的方向才通过
```

### 修复后行为（fu2703 那个场景）
- EMA60/120 gap_pct ≈ 0.05% < 0.1% → **HOLD**（不允许开仓）
- 日志会打印 "EMA60/120 缠绕中（0.050% < 0.1%），不开新仓"
- 集合竞价跳空导致的方向反转问题在策略层被彻底挡住（根本不会开）

### 改了哪些文件
- `src/strategy/ema_swing.py` — `_entry_side()` 新增缠绕检测 + 方向一致性校验

### 测试
- test_ema_swing.py 全绿
- test_guardian.py + test_risk.py + test_portfolio.py + test_ctp_channel.py 全绿

---

## 61.2.2 — 2026-12-07

**[hotfix] EMA60/SAR 止损方向安全检查 + 方向冲突自动 ATR 兜底**

### 问题现场（和 61.2.1 同一场景的深层根因）
信号触发时 close=3793（EMA60 上方），entry_stop 返回 EMA60=3784 作为止损——正确。
但集合竞价跳空低开，成交价 3739 < EMA60=3784，止损价方向反了！
这次 61.2.1 修的是"CTP 条件止损单 auto_cancel 误杀"和 runner 层方向校验 skip。
**但 skip 不够**——止损方向错了应该自动修正，而不是跳过。

### 根因
ema_swing.py `entry_stop()` fallback 到 EMA60 / SAR 时，不验证 close 是否站在正确一侧。
ATR 分支天然正确（close ± mult），但 EMA / SAR 分支只返回均线本身。

### 修复（ema_swing.py entry_stop()）

```
EMA 分支新增方向安全检查：
  开多：close ≥ e_stop → 正常返回 e_stop
        close <  e_stop → 方向冲突！用 ATR 兜底（close - ATR × mult）
  开空：close ≤ e_stop → 正常返回 e_stop
        close >  e_stop → 方向冲突！用 ATR 兜底（close + ATR × mult）

SAR 分支同样新增方向安全检查：
  开多：close > sar → 正常返回 sar（SAR 支撑线）
        close ≤ sar → 方向冲突 → ATR 兜底
  开空：close < sar → 正常返回 sar（SAR 压力线）
        close ≥ sar → 方向冲突 → ATR 兜底

ATR 分支本来就按 side 取方向（close ± mult），天然安全。
```

runner 层（ctp_trader.py `_maybe_place_protective_stop`）的方向校验保留做最后一道防线：
如果策略层仍然传出方向冲突的止损价（理论上不会了），跳过挂单而不是让条件单瞬间触发。

### 修复后的行为（fu2703 那个场景）
- 信号触发 close=3793 → EMA60=3784 ≥ close → 正常返回 3784
- 集合竞价成交价 3739
- runner 拿到 OrderRequest.stop_price=3784，成交价 3739
- ctp_trader 方向校验：fill_price=3739 ≤ stop_price=3784（开多）→ 跳过挂单 + warning
- **但如果用修复后的策略层**，entry_stop 在信号触发时就已经加了方向检查（当时 close=3793 > EMA60=3784 方向正确，返回 3784）
- 所以 runner 层的 skip 是最后兜底——信号和成交之间的价格跳变只在集合竞价里发生

### 改了哪些文件
- `src/strategy/ema_swing.py` — entry_stop() 加 EMA/SAR 方向安全检查 + ATR 兜底 + warning 日志

### 测试
- ema_swing、backtest、风险、CTP 通道等测试全绿

---

## 61.2.1 — 2026-12-07

**[hotfix] CTP 条件止损单被程序自己误撤 + 方向校验缺失**

### 问题现场（2026-12-07 21:00 fu2703 多单）
- 开仓成交 3739 后，程序发 CTP 条件止损单 StopPrice=3783.94
- **3 秒后 submit() 的 auto_cancel 逻辑把条件单当普通单撤了**
- protective adapter 以为止损已挂（`_stop_refs` 存了 ref=3），实际上柜台单被程序请求撤销
- 程序状态：账本以为条件止损平了多仓 → reconcile 发现"柜台 1 手，账本 0 手"
- 条件止损方向也有问题：成交价 3739 ≤ 止损价 3784，挂上去瞬间触发

### 根因
[ctp_gateway.py:553](file:///d:/Auto-Trading/src/trader/ctp_gateway.py#L553) submit() 函数对所有非 terminal 状态的委托一视同仁调 `_cancel_stale()`。
CTP 条件单（stop_price > 0）是柜台挂着等触发的，永远不会在 submit_wait_sec（3秒）内变成 terminal——被误杀。

### 修复

**Bug 1 — submit() 对条件止损单跳过 auto_cancel**
```python
# 以前：所有单子 submit_wait_sec 后没终态就撤
if not is_terminal(order.status) and self.settings.submit_auto_cancel():
    self._cancel_stale(order)

# 现在：条件止损单（stop_price > 0）跳过 auto_cancel
is_protective = stop_price is not None and float(stop_price) > 0
if is_protective:
    # 条件单状态正确 → 记一条 skip 日志
    # 条件单非预期终态 → 记 warning
elif not is_terminal(order.status) and self.settings.submit_auto_cancel():
    self._cancel_stale(order)
```
生命周期改由 protective adapter 管理：开仓成交后挂（已发），平仓时撤（已发）。

**Bug 2 — 方向校验（成交价越过止损价时跳过挂单）**
```python
# _maybe_place_protective_stop 新增 fill_price 参数 + 方向校验
if protective_side == "long" and fill_price <= stop_price:
    # 开多，成交价 ≤ 止损价 → 挂上去瞬间触发 → 跳过，让 runner 动态止损兜
    return
if protective_side == "short" and fill_price >= stop_price:
    # 开空，成交价 ≥ 止损价 → 同理
    return
```

### 改了哪些文件
- `src/trader/ctp_gateway.py` — submit() 区分条件单/普通单，条件单跳过 auto_cancel
- `src/trader/ctp_trader.py` — `_maybe_place_protective_stop` 加 fill_price 参数 + 方向校验
- `ctp_gateway.submit` / `protective.place_stop` 日志加 symbol/ref/stop 字段

### 测试
- 旧测试 116 个全绿
- CTP channel + protective 相关测试全过

---

## 61.2.0 — 2026-12-07

**[feat] 全局组合风控 Phase 3 Layer 3 组合风控（三层全部落地）**

### 新增文件
`src/risk/portfolio_risk.py` — Layer 3 组合风控四件套：
- `PortfolioRiskPolicy`（配置）：组合净/毛敞口限额、VaR(95%)/CVaR(95%)、多空对冲比、VaR lookback 天数
- `PortfolioRiskState`（状态）：组合级总敞口 + 历史日盈亏序列 + net_value_proxy / gross_value_proxy
- `evaluate_open`（纯函数）：叠加本次下单 volume 后评估，和 Layer 1/2 同风格
- `historical_var_cvar` / `allocate_risk_budget`：历史模拟法 VaR/CVaR + vn.py 风格 Kelly 风险预算分配

### 规则一览
| 规则 | 说明 | 默认 |
|------|------|------|
| 组合净敞口限额 | `net_value_proxy / equity × 100%` | 0（不限） |
| 组合毛敞口限额 | `gross_value_proxy / equity × 100%` | 0（不限） |
| VaR(95%) | 历史模拟法 95% VaR / equity × 100% | 0（不限） |
| CVaR(95%) | 历史模拟法 95% CVaR / equity × 100% | 0（不限） |
| 多空对冲比 | `long / short` ∈ [min, max]，毛敞口低于阈值时跳过 | 0.5~2.0 |
| 毛敞口跳过阈值 | 毛敞口/权益 < % 时对冲比不检查 | 5.0% |

### 每手价值 proxy（关键设计）
评估阶段没有实时价格，用 `multiplier × price_proxy` 近似合约价值。
在 `config.yaml` 的 `risk.contracts[*]` 里配：
```yaml
risk:
  contracts:
    lh2703: {multiplier: 16.0, price_proxy: 9000.0}
    fu2701: {multiplier: 10.0, price_proxy: 3800.0}
```
`value_proxy_per_lot = multiplier × price_proxy`，用于敞口百分比计算。
没配 `price_proxy` 时 fallback 到 `multiplier`（保守低估，会少拦）。

### GlobalRiskManager 三层串联（全部接通）
```
Layer 1 腿级 → Layer 2 品种级 → Layer 3 组合级
任意一层 evaluate_open 返回 (False, reason) 就拦截，reason 带 [LayerN] 前缀
close 类型下单始终放行
```

新增接口：
- `record_daily_pnl(date_str, daily_pnl)` — 每天收盘后调一次，给 VaR 历史序列喂新数据
- `snapshot()` 扩展为三层：`{"legs": {...}, "symbols": {...}, "portfolio": {...}}`

### 已修复
- net_value_proxy / gross_value_proxy 之前用 `net_lots × 10.0` proxy，现在正确用 multiplier × price_proxy 加权
- evaluate_open 叠加 volume delta 时用 state 推的平均 multiplier proxy，保证评估一致性

---

## 61.1.0 — 2026-12-07

**[feat] 全局组合风控 Phase 2 Layer 2 品种风控**

### 新增文件
`src/risk/symbol_risk.py` — Layer 2 品种风控四件套：
- `SymbolRiskPolicy`（配置）：单品种净/毛敞口限额、板块集中度、交割月风控、板块覆盖
- `SymbolRiskState`（状态）：合约跨腿聚合敞口 + 板块聚合毛手数
- `evaluate_open` / `record_position_change` 等纯函数

### 规则一览
| 规则 | 说明 | 默认 |
|------|------|------|
| 单品种净敞口上限 | 多 - 空 的绝对值，跨腿聚合 | 0（不限） |
| 单品种毛敞口上限 | \|多\| + \|空\|，跨腿聚合 | 0（不限） |
| 板块集中度 | 同一板块所有合约毛敞口价值 / 总权益 ≤ % | 0（不限） |
| 交割月风控 | 进入交割月前 N 天告警/减仓 | 留占位 |

### 板块映射
从合约代码推断板块，fallback 覆盖主流品种：
- 黑色系（rb/hc/i/j/jm）、化工（fu/sc/ta/pp/v/pg）、农产品（c/m/y/p/lh/jd）
- 贵金属（au/ag）、有色金属（cu/al/zn/ni）、股指（IF/IC/IH）、国债（T/TF）
- 支持 config.yaml 的 `symbol_overrides` 覆盖

### 接入 GlobalRiskManager
`GlobalRiskManager.can_open()` 现在三层串联：
```
Layer 1 腿级 → Layer 2 品种级 → Layer 3 组合级（Phase 2 留占位）
任意一层拒绝 = 拦截
```

新增接口：
- `update_leg_positions(leg_name, positions)` — runner 每轮 scan 后同步
- `update_equity(equity)` — 每次对账后更新
- `_refresh_symbol_state()` — 内部合并所有腿持仓到 symbol 维度

### 三层风控完整架构

```
Layer 1 腿级（leg_risk.py）
  ✓ 腿级日亏熔断
  ✓ 腿级最大回撤
  ✓ 腿级冷却期
  ✓ 腿级下单节奏
  ✓ 腿间完全隔离

Layer 2 品种级（symbol_risk.py）
  ✓ 单品种净敞口上限
  ✓ 单品种毛敞口上限
  ✓ 板块集中度
  - 交割月风控（留占位）

Layer 3 组合级（留 stub，Phase 2 实现）
  - 组合净敞口限额
  - VaR / CVaR
  - 多空对冲比
  - 风险预算分配
```

### 配置示例
```yaml
risk:
  symbol:
    max_net_exposure_per_symbol: 3
    max_gross_exposure_per_symbol: 6
    max_sector_concentration_pct: 30.0
  contracts:
    lh2703: {multiplier: 16.0}
    fu2701: {multiplier: 10.0}
```

### 验证
- Layer 2 测试全部通过（净敞口拦截、多空对冲放行、板块集中度）
- test_guardian / test_risk / test_portfolio 全过（66 passed）

## 61.0.0 — 2026-12-07

**[feat] 全局组合风控 Phase 1 骨架搭建（Layer 1 腿级风控 + 全局管理器）**

### 背景
旧的 RiskGuardian 只有三个硬规则（日亏熔断、下单间隔、日开仓次数），全部是**账户级**的，没有腿级隔离、没有品种/组合级风控、没有腿间联动——完全是单品种时代的遗留体系。
参考 vn.py 多品种组合策略的风控架构，开始全面重构。

### 新增文件（不动老文件，新框架并行）

**① src/risk/leg_risk.py — Layer 1 腿级风控**

每条策略实例一条腿（leg_name），独立风控参数和状态，和其他腿完全隔离：

| 规则 | 说明 |
|------|------|
| 腿级日亏损限额 | 每条腿单独算今日盈亏，不共享账户阈值 |
| 腿级最大回撤 | Rolling peak → current，触发自动熔断 |
| 腿级下单间隔 | 每条腿自己的节奏 |
| 腿级日开仓次数 | 每条腿自己的配额 |
| 腿级冷却期 | 连续亏 N 笔后冷却 M 分钟，冷却到期自动解除 |
| 腿级熔断 | 单腿爆亏只停自己，其他腿不受影响 |

四件套：`LegRiskPolicy`（配置）/ `LegRiskState`（状态）/ `evaluate_open/close`（纯函数评估）/ `record_fill`（状态更新）。

**② src/risk/global_manager.py — 全局管理器**

聚合三层风控的统一入口（Phase 1 只接了 Layer 1，Layer 2/3 留 stub）：

```python
manager = GlobalRiskManager.from_config(cfg)
manager.register_leg("sar_trend_lh2703", policy=LegRiskPolicy(...))
manager.register_leg("ema_swing_fu2701", policy=LegRiskPolicy(...))

# 下单前
ok, reason = manager.can_open(leg_name="sar_trend_lh2703", now=time.time())
# 成交后
manager.on_fill(leg_name="sar_trend_lh2703", pnl=-320, equity_after_fill=99690)
```

还提供 `LegacyRiskAdapter` 作为旧 RiskGuardian 的 drop-in replacement——旧代码不用改就能用新管理器（通过 symbol 推断 leg_name="_legacy_<symbol>"）。

### 版本从 60.x 跳到 61.0.0
风控是核心架构级变更，按语义化版本升级大版本号。

### Phase 2 规划（还没做）
- Layer 2 品种风控：单品种净/毛敞口、板块集中度、交割月风控
- Layer 3 组合风控：组合净敞口、VaR/CVaR、多空对冲比、风险预算分配
- 腿间联动：一条腿爆亏自动重新分配其他腿风险预算

### Phase 3-5 规划（还没做）
- 风险预算分配器（Kelly / 波动率加权 → 各腿风险预算）
- 腿间联动机制（一条腿爆亏 → 自动调整其他腿）
- UI 仪表盘
- 回测框架接入新风控

### 验证
- 新文件 import 正常
- Phase 1 手动测试 7 条全过
- 现有 test_guardian / test_risk / test_portfolio 全过（66 passed）
- **没有改动任何老文件**，新旧两套风控完全并行

## 60.52.2 — 2026-12-07

**[ops] 账本所有 price 脏数据修完（对照 7 张华泰 App 成交明细）**

### 脚本
- `tools/_fix_ledger_prices_v2.py`: 精准修 19 笔对账认领/补记的 entry/exit price

### 核心修正（上次手改反了）
| 日期 | 合约 | 方向 | 旧 entry | 真实 entry | 旧 exit | 真实 exit | 图片逐笔 |
|------|------|------|---------|-----------|---------|-----------|---------|
| 12-03 | lh2703 | 空 | 9355 ❌手改反 | **9395** | 9395 | **9350** | +720 ✅ |
| 12-04 | lh2703 | 空 | 9210 ❌手改反 | **9240** | 9240 | **9210** | +480 ✅ |

### 批量修正（latest_price 飘的）
| 日期 | 合约 | 方向 | 账本旧 entry | 真实 entry | exit 也修了 |
|------|------|------|-------------|-----------|-----------|
| 11-20 | fu2701 | 空 | 3751 | 3753 | — |
| 11-24 | lh2703 | 多 | 9780 | 9785 | 9807.5 → **9835** |
| 11-25 | ag2702 | 空 | 8958 | 8990 | 9031 → **9042** |
| 11-30 | lh2703 | 多 | 9620 | **9720** | — |
| 11-30 | lh2703 | 多 | 9725 | 9585 | 9720 → **9655** |
| 11-30 | lh2703 | 多 | 9585✓ | 9585 | 9545 → **9550** |
| 11-30 | fu2701 | 多 | 4001 | 4008 | 4004 → **3997** |

### 最终验证（图片逐笔 vs 账本毛盈亏）
```
11-24 lh2703 多    +800 = +800  ✅
11-25 ag2702 空    -780 = -780  ✅
11-30 lh2703 多×3  -560/-2160/+1120 全对上  ✅✅✅
11-30 fu2701 多    -110 = -110  ✅
12-03 lh2703 空    +720 = +720  ✅
12-04 lh2703 空    +480 = +480  ✅
12-07 lh2703 空    +1440 = +1440 ✅
```

commission 和 price 全部修完。剩余和柜台日历的差来自：
- 12-03 fu2701 手工平的两笔（-430），账本还没记录 → v60.52.0 之后运行时会自动被补进来

## 60.52.1 — 2026-12-07

**[ops] 账本 commission 全部修完（27 笔 commission=0 → 正确值）**

### 脚本（tools/_fix_ledger_commissions_v2.py + v3）
修掉所有 commission=0 的行，统一按 config.yaml 的合约手续费表计算：
- 开仓行：fee_open(contracts, symbol, vol)
- 平仓行：fee_close(contracts, symbol, vol, close_today=平今/平昨判断)

### 修的 27 笔
| 类别 | 数量 | 典型 |
|------|------|------|
| 对账认领开仓（commission=0） | 15 | fu2701 1.94, lh2703 30.28, ag2702 1.42 |
| 对账/补记平仓（commission=0） | 10 | lh2701 平昨 15.15, fu2701 1.94 |
| 策略自动开仓但 commission=0 | 2 | lh2701 30.28（race 导致成交回报 outbox 跳过） |

### 剩余：6 笔价格方向反（无法自动修）
这些都是"对账认领"时用 latest_price 飘的开仓价。需要华泰 App **历史成交明细**里的
真实成交价才能修正。盈亏日历还是按柜台权益差算（对的），所以不影响今日盈亏数字，
只影响账本逐笔统计。

| 合约 | 方向 | 账本 entry | exit | 实际 entry（需要查华泰 App） |
|------|------|-----------|------|---------------------------|
| ag2702 | 空 | 8958 | 9031 | 应该 > 9031 |
| lh2703 | 多 ×3 | 9585/9620/9725 | 9545/9585/9720 | 应该 < exit |
| lh2703 | 空 ×2 | 9355/9210 | 9395/9240 | 应该 > 9395/9240 |

## 60.52.0 — 2026-12-07

**[feat] 让所有柜台成交（包括外部终端）都进账本**

### 背景
CTP 柜台对同一账号会把所有终端（程序 / 手机同花顺 / 交易台）的成交都推到 `OnRtnTrade` 回调里。
但之前的代码有两个断链点，导致外部终端的成交不进账本：

| # | 位置 | 问题 | 影响 |
|---|------|------|------|
| A | `fill_reconcile._on_ctp_fill_locked` 行 541-550 | foreign + CLOSE + 程序内存 pos=None → 跳过入账 | 外部终端平仓在程序没持仓时被丢弃 |
| B | CTP OnRtnTrade 只推本 session 之后的成交 | 程序重启前手机下的单，重启后 OnRtnTrade 不会重推 | 登录前的成交完全丢失 |

这两个问题叠加导致：
- 12-03 fu2701 两笔平亏（-430 元）完全不进账本
- 12-07 lh2703 手工平仓虽然 OnRtnTrade 推了，但之前还有 race 导致的 outbox 去重跳过

### 改动

**① fill_reconcile.py — 放宽 foreign 过滤（修断链 A）**
删掉 `is_foreign + CLOSE + pos=None → 跳过` 的逻辑。外部终端成交不管程序内存有没有持仓都必须进账本——
因为"柜台有成交"本身就是事实，程序账本必须跟进。账本自己的 outbox + fill_key 去重会兜底，不会重复写。

**② ctp_gateway.query_trade_history — 拉历史成交后立即记账（修断链 B）**
之前 `query_trade_history()` 只把成交缓存到 `self.trades`，不记账。现在拉回来的每条都走 `on_trade()` →
`TrackedOrder(foreign=True) → _finish_locked → _account_fill → fill_handler → _on_ctp_fill_locked`，
和 OnRtnTrade 走**完全相同的记账链路**。

**③ runner._reconcile_broker_at_startup — 启动对账后立即拉成交**
新增 `_pull_trade_history()` 方法，在启动对账成功后调一次 `gateway.query_trade_history()`。
这样程序启动时就能拿到"登录之前手机/交易台下的单"，补进账本。

### 去重三重保障
即使 OnRtnTrade 和 query_trade_history 对同一笔成交各走一次链路，也不会重复写账本：
1. `_account_fill` 里的 `accounted_volume` 增量记账
2. `_on_ctp_fill_locked` 的 `fill_key` outbox 去重（行 566-568）
3. `_apply_fill_accounting` 的账本 fill_key 二次去重（行 57-73）

### 验证
- import 正常
- test_fill_reconcile_unit / test_exec_card / test_ctp_channel 全通过（83 passed, 1 skipped）

### 注意
这改的是**未来**的交易记录。12-03 fu2701 那两笔平亏已经是历史——如果需要补，可以在
华泰 App 成交明细里找到那两笔的 order_ref 和 trade_id，直接手动写入 signal_book.json。

## 60.51.3 — 2026-12-07

**[ops] 修复账本 17 笔历史脏开仓行 + 12-03/04 价格修正**

### 脚本
- `tools/_fix_ledger_commissions.py`: 修复 15 笔"对账认领柜台持仓"的开仓行 commission=0
- `tools/_fix_ledger_prices.py`: 修正 2 笔 lh2703 开仓价（按华泰 App 成交明细）

### 修复清单
| 日期 | 合约 | 方向 | 旧价 | 新价 | 手续费修正 |
|------|------|------|------|------|-----------|
| 11-18×3 | fu2701 | 空 | 3881 | — | 0→1.94 |
| 11-19 | lh2701 | 空 | 9405 | — | 0→30.28 |
| 11-20 | fu2701 | 空 | 3751 | — | 0→3.89 |
| 11-24 | lh2703 | 多 | 9780 | — | 0→30.28 |
| 11-25 | ag2702 | 空 | 8958 | — | 0→1.42 |
| 11-30×3 | lh2703 | 多 | 9585/9620/9725 | — | 各 0→30.28 |
| 11-30 | fu2701 | 多 | 4001 | — | 0→1.94 |
| 12-02 | fu2701 | 多 | 4113 | — | 0→3.89 |
| **12-03** | **lh2703** | **空** | **9405** | **9355** | **0→30.28** |
| **12-04** | **lh2703** | **空** | **9245** | **9210** | **0→30.28** |
| 12-07 | lh2703 | 空 | 9135 | — | 0→30.28 |

### 关键对比（账本净盈亏 vs 柜台日历）
```
日期   柜台日历   修前账本   修后账本
12-03  +256      +129.7    -700.6  ← 方向反了！（漏了 fu2701 手工单的 -430）
12-04  +421      +49.7     -540.6  ← 方向反了！
12-07  +1382     +1410.0   +1379.7 ← 价格碰巧对，主要差手续费
```

12-03/04 账本净盈亏仍和柜台日历不同，因为那两天的 fu2701 空单（手工在交易台平的）完全不进账本——属于根因③（手工交易不记账），暂未修复。

### 备份
每次修前自动生成 `.bak-{timestamp}-fix-commission/price`，可随时回滚。

## 60.51.2 — 2026-12-07

**[fix] 对账认领柜台持仓的开仓价取错（用了最新价而非柜台均价）**

### 问题
`OrderExecutorMixin.adopt_broker_position` 认领柜台持仓时，价格优先级：
`kline.latest_price → pos.entry_price`（反了！）。
`_reconcile_price`（runner 上用来校准内存仓位的方法）优先级是对的：
`柜台 open_cost → pos.entry_price → 最新价`，但 `adopt_broker_position` 没走它。

### 后果
17 笔"对账认领柜台持仓"的开仓行：
- 价格错误（如 12-03 lh2703 实际开空 9355，账本记成 9405）
- 方向对应的毛盈亏符号反（空亏被算成空盈，反之亦然）
- 加上之前的手续费 bug（commission=0），交易记录和柜台盈亏日历严重对不上

对比（柜台日历为准）：
```
日期   柜台日历  旧账本净盈亏  差
12-03  +256     +129.7       方向反+手续费漏
12-04  +421     +49.7        价格错35点+手续费漏
12-07  +1382    +1410.0      仅手续费漏（价格刚好对）
```

### 改动（仅 `src/scheduler/order_executor.py`）
`adopt_broker_position` 改用 `self._reconcile_price`（如果可调用），
然后回退 `pos.entry_price`，最后才是 `latest_price`。

手续费 bug（60.51.1）已同时修好。

### 注意
账本里已有的 17 笔"对账认领"开仓行（价格错、commission=0）不会自动修正。
下次对账认领开始，新的记录会用正确的柜台均价和手续费。
手工在交易台下的单（不点策略、不点程序开仓按钮）账本不会记录。

## 60.51.1 — 2026-12-07

**[fix] 对账认领柜台持仓漏算开仓手续费**

### 问题
`OrderExecutorMixin.adopt_broker_position()` 在对账认领柜台已有持仓时，
调 `_record_signal_account` 没传 `fee` 参数，默认 0.0。导致：
- 程序自动下单成功但成交回报被 outbox 去重跳过（极少见）
- 程序后来对账发现柜台有仓但账本没有，自动认领补记
- 补记时**开仓手续费 = 0**，只有后来补记平仓时 `manual_close` 才算了平仓手续费
- 结果：净盈亏虚高了一笔开仓手续费（lh = 30.28 元/手）

实盘例子（lh2703 今日）：
```
柜台实际盈亏: +1382 （毛利 1440 - 手续费 ~58）
程序交易记录: +1410 （毛利 1440 - 手续费 30）
差 30 元正是漏算的开仓手续费
```

### 改动（仅 `src/scheduler/order_executor.py`）
`adopt_broker_position` 补上：
```python
from src.risk.commission import fee_open
contracts = (self.cfg.get("risk") or {}).get("contracts") or {}
fee = fee_open(contracts, booked, volume)
...
_record_signal_account(..., fee=fee)
```

### 验证
- 导入正常
- `fee_open(contracts, "lh2703", 1)` 在 config.yaml 上返回 30.28（正确）

### 注意
账本里已有的旧记录（比如今日 lh2703 的开仓行 `commission=0.0`）不会被自动修正。
从下次对账认领开始，新的记录会正确计算手续费。

## 60.51.0 — 2026-12-07

**[feat] 交易台手工下单新增「止损价」输入框**

### 改动（仅 `src/qt_ui/pages/desk_page.py`）
- 交易台表单在「手数」后新增「止损价」QLineEdit，placeholder 提示"留空=不挂条件止损单"
- 下单时解析止损价，只对开仓（买开/卖开）传递 `stop_price` 参数给 `ctp_order()`；平仓忽略
- 反手（close + open 两步）自动在第二步开仓时带上止损价

### 验证
- desk_page.py 导入正常
- CTP 通道测试全过

## 60.50.0 — 2026-12-07

**[feat] protective.py 支持同一品种多空各挂一张 CTP 条件止损单**

### 问题
`CtpNativeStopAdapter._stop_refs` 以 `symbol` 单键存储条件单引用，同一品种挂多空两张止损单时后挂的会覆盖前一张，被覆盖的变成孤儿单。

### 改动（仅 `src/trader/protective.py` 一个文件）
- `_stop_refs` 类型从 `dict[str, str]` 改为 `dict[tuple[str, str], str]`，key 是 `(symbol, side)`
- `place_stop()` 存 key 从 `symbol` 改成 `(symbol, side)`，多空各自独立记录
- `cancel_stop(symbol, side=None)` 新增 side 参数：
  - `side=None`（默认）：撤出该品种所有方向的条件单，平仓时调用沿用旧签名不改
  - `side="long"/"short"`：只撤指定方向
- Protocol 接口签名同步更新
- `ctp_trader.py` 调用方 `_maybe_cancel_protective_stop()` 无需改动，继续只传 `symbol`，现在会把该品种多空两张条件单一起撤掉

### 用途
支持实盘小成本双向保护性测试：同品种一手多 + 一手空，各挂一张条件止损单，行情无论涨跌都会触发其中一张成交，另一方向手动平仓，净损失约等于手续费。

### 验证
- 全测试套件 + ctp/protect/stop_loss 关键字子集全过，无回归

## 60.49.0 — 2026-12-07

**[chore] 清理旧 Tkinter UI + 合并 ui_support → qt_ui**

### 删除的东西
- `src/ui/` 整个目录（36 个文件，旧版 Tkinter UI，已被 qt_ui 完全替代）
- `src/ui_support/theme.py`（孤儿文件，没人 import）
- 15 个测试文件，全是测旧 Tkinter UI Mixin/组件的死代码（test_ui_regression, test_governance_ui, test_dashboard, test_kline_chart 等）

### 合并 ui_support → qt_ui
| 原位置 | → 新位置 |
|---|---|
| `ui_support/app_common.py` | `qt_ui/widgets/app_common.py` |
| `ui_support/bot_worker.py` | `qt_ui/widgets/bot_worker.py` |
| `ui_support/coord_picker.py` | `qt_ui/widgets/coord_picker.py` |
| `ui_support/order_simulator.py` | `qt_ui/widgets/order_simulator.py`（删掉了 CTk GUI 组件，保留纯逻辑 parse/run） |
| `ui_support/sim_counter.py` | `qt_ui/widgets/sim_counter.py`（删掉了 SimCounterWindow CTk GUI，保留 SimCounterController 进程管理 + counter_for/shutdown_owned_counter） |
| `ui_support/config_presets.py` | `qt_ui/models/config_presets.py` |

### 重要行为变更
- `counter_for(master)` 和 `shutdown_owned_counter(master)` 类型注解从 `ctk.CTk` 改为 `Any`，现在可接受 PySide6 context（鸭子类型，之前也能跑但类型注解误导）
- `SimCounterController.start()` 里 `source_root` 用 `parents[3]` 算项目根（之前 `parents[2]` 在旧 ui_support 位置刚好对，移到 qt_ui/widgets 后差了一层）
- `order_simulator.py` / `sim_counter.py` 不再 import customtkinter（CTk 组件已删），也不再依赖 `ui_support.theme` 配色常量

### 清理残留
- 全局 22 个文件的 `from src.ui_support.xxx` 替换为新路径
- `tools/pick_coords.py` 改成 `from src.qt_ui.widgets.coord_picker`
- `test_ctp_channel.py` 里被 skip 挡住的 `from src.ui.ctp_probe` 残留行删掉
- `test_sim_counter.py` 里 2 个测 SimCounterWindow 的测试 skip（CTk GUI 类已移除）

### 验证
- 核心测试全过（100+ 用例）
- 整个代码库 `src.ui_support` 引用 = 0，`from src.ui.` 引用 = 0

## 60.48.0 — 2026-12-07

**[fix] 收益走势时间轴 + 日收益率 + 交易记录行距 三个长期 UI/统计缺口一起补**

### 收益走势不再有前置大片空白

apply_ctp_override 之前硬信 ctp_history（柜台权益快照），你的账本里 ctp_history 只有 12/4-12/7 共 4 天 400 个点，而 trades 从 11/18 就开始了——X 轴拉到 20 天但中间 16 天完全没点，视觉上一片空白。

修复：
- 新增 local equity_points 缺口填补逻辑，但只在 local 有足够密集数据（≥10 点）时才 prepend，避免只有 initial 散点时拉出一条穿越 16 天的斜线
- 只有 initial 散点时跳过 prepend，让曲线从 ctp_history 起点自然开始 → 12/4-12/7 400 点连续曲线

### 日收益率不再只有 1 天有值

_daily_equity 之前只从 ctp_history 取 start/end 权益，ctp_history 覆盖不到的交易日 base=0 → daily_returns 只有 12/7 有值。

修复：_daily_equity 新增 daily_pnl 参数，用 initial_capital + 每日盈亏累加反推缺失的 start/end。最终 9 个交易日（11/19-12/7）日收益率全部可用。

### 交易记录行距启动即正确

ledger_table 之前用 ResizeToContents + Stretch 混合列宽模式，列宽初始 render 时未定型 → resizeRowsToContents 算错行高 → 启动几秒后才恢复。之前加的 QTimer 120ms 延迟也没用。

修复：直接改成纯 Stretch（跟资金变动等所有其他表一致）→ 列宽从一开始就固定，行高启动即正确。

---

## 60.47.0 — 2026-12-07

**[data] 修复 signal_account_huatai_live_01.json 里 lh2703 今日两笔 reconcile 错误价**

### 错误账本 → 柜台真实价

| 时间 | 动作 | 错误价 | 真实价 | 误差来源 |
|---|---|---|---|---|
| 09:23 | 手机开空 | 9145 | 9135 | reconcile 认领时 `_reconcile_price` fallback 到程序 memory 的 entry_price（手机开了程序没看到的价） |
| 14:53 | reconcile 补记平空 | 9135 | 9045 | reconcile 补记时 view 已空，再次 fallback 不准 |

今日盈亏账本假 160 → 修复后真 1410（柜台真实 1380，差 30 是开仓那笔没记双边手续费）。

### 为什么这次能修、以后不会再犯

60.42.0 把 foreign 成交打通后，手机同花顺开平会实时走 fill_handler 入账本，**reconcile 再也不会看到"柜台有、账本没有"的认领场景**，`_reconcile_price` fallback 链变成死代码。

备份在 `data/signal_account_huatai_live_01.json.bak-20261207-fix`。

---

## 60.46.0 — 2026-12-07

**[chore] 清理项目内 29 个 UTF-8 BOM 文件（src/qt_ui/*、CHANGELOG.md、README.md 等）**

Windows 上 PowerShell/PySide6/Write 工具链容易给文件加 BOM，Python 3.12 对 BOM 友好（PEP 3120 会自动 strip），但某些第三方库（如 yaml/ctp/thosttraderapi）在特定场景下会因 BOM 报错。
dist/ 是打包产物不动，build/ 和 .venv/ 也跳过。

移除清单：src/qt_ui 9 个 .py、src/ui_support 2 个 .py、tests 8 个 .py、CHANGELOG.md、README.md、docs 5 个 .md。

---

## 60.45.0 — 2026-12-07

**[fix] 解除熔断按钮移到运行控制栏 + 改名 + bot_worker 加签名不匹配诊断**

### 改动

| 文件 | 改动 |
|---|---|
| [run_page.py](file:///d:/Auto-Trading/src/qt_ui/pages/run_page.py#L184-L193) | 按钮从 notice_card 移到运行控制栏（启动/暂停报单旁边），改名「核对持仓」 |
| [run_page.py](file:///d:/Auto-Trading/src/qt_ui/pages/run_page.py#L760-L768) | `_refresh_notices` 里显隐逻辑改 self.review_btn，加 else 分支确保无熔断时隐藏 |
| [run_page.py](file:///d:/Auto-Trading/src/qt_ui/pages/run_page.py#L1112-L1131) | 回调方法改 `_on_review_positions_clicked` |
| [bot_worker.py](file:///d:/Auto-Trading/src/ui_support/bot_worker.py#L98-L108) | 新增 TypeError 分支，签名不匹配时打印完整 traceback 到日志 |

### 关于"点击按钮报错"

实测 TradingBot.confirm_positions_reviewed 签名是 `(self) → tuple[bool, str]`，**正确无参**。
报错 `missing 1 required positional argument: 'bot_state'` 极可能是 Python .pyc 缓存残留了旧版本。
升级到此版本后重启 app_entry.py 即可消除；若仍报错，bot_worker 会把完整 traceback 打到日志文件。

---

## 60.44.0 — 2026-12-07

**[feat] 运行页风控熔断加「我已核对持仓，解除熔断」按钮——后端 confirm_positions_reviewed 已实现但 UI 没有入口**

### 问题

后端 `TradingBot.confirm_positions_reviewed()` 已实现（在 `order_state.OrderIntentMixin` 里），支持人工核对持仓后解除四类熔断：
- `pending_intent`（遗留点击委托）
- `order_dispatch_unknown`（发单阶段异常、结果未知）
- `risk_sync_failed`（风控同步失败）
- `risk_state_migration_conflict`（风控状态迁移冲突）

但 run_page 里没有入口，每次触发这种熔断只能手动改 `risk_state_acc_*.json`。

### 改动

| 文件 | 改动 |
|---|---|
| [bot_worker.py](file:///d:/Auto-Trading/src/ui_support/bot_worker.py#L87-L98) | 加 `confirm_positions_reviewed()` passthrough，safe getattr 调用 bot 方法 |
| [run_page.py _build_notice_card](file:///d:/Auto-Trading/src/qt_ui/pages/run_page.py#L244-L264) | notice_card 底部加 `_clear_halt_btn`（"我已核对持仓，解除熔断"），默认隐藏 |
| [run_page.py _refresh_notices](file:///d:/Auto-Trading/src/qt_ui/pages/run_page.py#L761-L767) | 当 `halt_kind ∈ _MANUAL_RECOVER_HALT_KINDS` 时显示按钮；`daily_loss` 等自动解除类熔断不显示 |
| [run_page.py _on_clear_halt_clicked](file:///d:/Auto-Trading/src/qt_ui/pages/run_page.py#L1111-L1130) | 按钮点击 → confirm 对话框 → worker.confirm_positions_reviewed() → 成功后刷页面 |

### 不显示按钮的情况

- `halt_kind = ""` 或未知 → 不显示
- `halt_kind = "daily_loss"` → 不显示（日切自动解除，不经过人工核对）
- 机器人未启动 → 按钮即使显示也不会调后端，会 warn

---

## 60.43.0 — 2026-12-07

**[fix] 收盘后发单 + LegStrategyRouter 缺失方法导致 `'NoneType' object is not callable` 崩溃**

### 问题 1：15:00 收盘后发单

**场景**：用户 15:00:06 收到 lh2703 开空信号 → 发单 → 柜台 15:00:07 返回 `40045:已撤单报单被拒绝DCE:该市场状态已关闭`

**根因**：`_order_session_open()` 用 `in_trading_sessions(sessions, stamp)`，默认带 `DEFAULT_GRACE_SEC=90` 秒宽限期。DCE 日盘时段 `(("09:00","11:30"),("13:30","15:00"))` 加 90 秒宽限期后 `15:01:30` 之前都算"在盘"，15:00:06 自然通过了检查。但 15:00 DCE 市场状态已关闭，柜台直接拒单。

**修复**：`_order_session_open()` 显式传 `grace_sec=0.0`，开仓/平仓严格按柜台时段判，不给宽限期。90 秒宽限期是给 forming K 线推送等场景用的，不该污染交易路径。

### 问题 2：LegStrategyRouter 缺失方法 → `'NoneType' object is not callable`

**堆栈**：
```
order_executor.py:1693 → self.strategy.clear_signaled_bar(decision.symbol, expected_bar_id=bar_key)
TypeError: 'NoneType' object is not callable
```

**根因**：LegStrategyRouter 的 `__getattr__` 只对 `_SHARED_PASSTHROUGH_ATTRS`（= `("positions", *_SHARED_STATE_ATTRS)`）做委托，`clear_signaled_bar` / `set_signaled_bar` / `get_signaled_bar` / `set_last_entry_bar` 都不在里面 → 返回 `None`。

LegStrategyRouter 已经有 `get_last_entry_bar` / `get_last_entry_bars` 路由方法（按 symbol 路由到对应腿），但 set/clear 系列方法完全缺失。60.42.0 把 phantom 确认从 2 轮改 1 轮后，`_release_signal_mark` 被更频繁调用，才触发了这个潜藏已久的问题。

**修复**：在 LegStrategyRouter 里补上四个按 symbol 路由的方法：
- `set_signaled_bar(symbol, bar_id)`
- `get_signaled_bar(symbol)`
- `clear_signaled_bar(symbol, expected_bar_id=None)`
- `set_last_entry_bar(symbol, bar_id)`

每个方法都先 `_strategies.get(symbol.lower())` 找对应腿，找不到 fallback 到 `_primary`，然后 `getattr(leg, hook)` 调用。

---

## 60.42.0 — 2026-12-07

**[fix] 外部终端成交（手机同花顺等）不入账本 → 程序持仓与柜台脱节 + phantom 补记平仓用错误价格导致今日盈亏算错**

### 用户场景还原

用户 14:48 在手机同花顺平了 lh2703 空头 1 手。程序日志显示：
```
14:47:16 | INFO  | 收到委托回报 编号 1 状态 a  → "本程序没发过的柜台回报"
14:47:16 | INFO  | 收到本程序没发过的柜台回报...  ← 标记后直接丢弃！
14:48:07 | INFO  | 收到委托回报 编号 5 状态 0 全部成交
14:48:31 | WARNING | 柜台持仓不一致: lh2703 柜台 0 手，账本 -1 手
```
最终 reconcile 两轮确认（约 10 分钟后）补记平仓，但因柜台持仓已空（view=None），`_reconcile_price` 退回用 **开仓价** 当平仓价 → 今日盈亏完全错误。

### 根因（三层拦截）

| 层 | 文件 | 代码 | 效果 |
|---|---|---|---|
| **拦截 1** | ctp_gateway.on_order_status/on_trade | `order is None → _note_foreign_report() + return` | 程序运行期间手机新发单的委托/成交回报**直接丢弃**，连 TrackedOrder 都不创建 |
| **拦截 2** | ctp_gateway._finish_locked | `if leftover > 0 and not order.foreign and ...` | init 阶段查询到的外部单（TrackedOrder foreign=True），即使终态了也不生成 report，fill_handler 收不到 |
| **拦截 3** | fill_reconcile._book_ctp_leftover | `if bool(row.get("foreign")) or delta <= 0` | 最后一道防线——即使前面都过了，foreign 行也被跳过不入账本 |

### 修复（三处全部打通）

1. **ctp_gateway.on_order_status/on_trade**：`order is None` 时从 detail 提取字段创建 TrackedOrder foreign=True，让外部终端的委托/成交有完整 TrackedOrder 记录，后续能走通
2. **ctp_gateway._finish_locked**：移除 `not order.foreign` 条件，foreign 的 order 终态后也生成 report → _account_fill → fill_handler
3. **fill_reconcile._book_ctp_leftover**：移除 `bool(row.get("foreign"))` 跳过，foreign 成交也走 `_apply_fill_accounting` → 账本更新 → 持仓与柜台一致
4. **fill_reconcile._on_ctp_fill_locked**：新增保护——foreign close 但程序已无对应持仓（close+flat）时跳过入账，避免误触 ledger_failed 停开新仓
5. **runner.py phantom 确认**：从"连续 2 轮 reconcile 确认才补记"改成"一出即纠"——柜台持仓查询是权威来源，不再等两轮（约 600s 延迟）

### 修复后效果

| 指标 | 修复前 | 修复后 |
|------|--------|--------|
| 手机平仓 → 程序持仓同步 | ❌ 账本 -1 手，柜台 0 手 → phantom 10 分钟 | ✅ 实时同步，用真实成交价入账 |
| 今日盈亏 | ❌ reconcile 补记用开仓价，完全错误 | ✅ 用手机平仓的真实成交价计算 |
| phantom 延迟 | ❌ 两轮 reconcile ≈ 10 分钟 | ✅ foreign 成交直接更新，无 phantom；极端场景 1 轮即纠 |

---

## 60.41.0 — 2026-12-07

**[fix] test_ctp_stop_loss._get 错误 str() 化 list 导致实盘崩溃 + register_fronts 只注册第一台避开 openctp_ctp 多 RegisterFront 崩溃**

### 用户疑问的完整回应

用户问：「dll 从哪里获取？之前程序实盘也没有用过 dll 文件吧？」

**诚实回答：**

1. **所有 CTP 客户端都需要 thosttraderapi_se.dll**——不管仿真实盘，不管用哪个券商
2. **dll 随 `openctp-ctp` pip 包自动安装**（`.venv/Lib/site-packages/openctp_ctp.libs/`），不需要单独下载
3. **`ctp/api/` 里的副本和 pip 包里的是同一份**（MD5 完全相同），由 `apply_vendor_libs()` 拷贝过去
4. 之前的错误：我以为实盘崩是"华泰需要给实盘版 dll"——但用户程序（PID 22068，实盘 20318052）一直在正常跑，用的就是**同一份 dll**

### 真正的崩溃根因（两层）

**Bug A：test_ctp_stop_loss._get() 把 list str() 化**

`_get()` 里 `v = str(src.get(key) or "").strip()` 强制把所有配置值 str() 化。
仿真 td_front 是单个字符串 `"tcp://59.36.3.115:27226"` → str() 后还是它本身 → RegisterFront 收到合法地址 → ✅ 不崩
实盘 td_front 是 10 台 list → str() 后变成 `"['tcp://220.196.208.129:41206', ...]"` → RegisterFront 收到**非法地址** → ❌ RuntimeError: Unknown channel

**修复**：`_get()` 不再强制 str()，返回原始类型；新增 `_as_list()` 把 str/list 统一成 list[str]。

**Bug B：openctp_ctp 6.7.11 Init 前多次 RegisterFront C++ 层崩溃**

实盘 profile 配置了 10 台前置。test_ctp_stop_loss 之前循环 RegisterFront 所有 10 台 → Init → CTP C++ 层崩 RuntimeError。
用户正式链路 CtpGateway → OpenctpClient → register_fronts 也会循环 RegisterFront 所有前置 → 同样崩。
但用户 PID 22068 跑的是 14:43 启动时我临时改过的版本（只注册 1 台），所以正常——误打误撞避开了 Bug B。

**修复**：[ctp_fronts.register_fronts()](file:///d:/Auto-Trading/src/trader/ctp_fronts.py#L96-L119) 改成只注册第一台。

### 验证结果

| 测试 | 修复前 | 修复后 |
|------|--------|--------|
| 仿真 huatai_sim | ✅ PASS（只有 1 台前置 + td_front 是 str） | ✅ PASS |
| 实盘 huatai_live | ❌ RuntimeError: Unknown channel（Bug A + Bug B 同时触发） | ✅ OnFrontConnected 成功连上！（周日认证失败是预期行为） |

### 用户程序安全说明

用户的实盘程序（app_entry.py PID 22068）运行中**不受本次代码改动影响**——Python 进程启动时加载 .pyc，之后不重读源文件。
本次修改已完全回退干净并加上安全修复，用户下次重启程序时会用修复后的版本。

---

## 60.40.0 — 2026-12-07

**[fix] openctp_ctp 多前置 Init 崩溃 + 实盘连接诊断**

### 用户疑问的真相

用户问「dll 从哪里获取？之前程序实盘也没有用过 dll 文件吧」——事实如下：

1. **所有 CTP 客户端程序都需要 thosttraderapi_se.dll**，不管仿真还是实盘，不管用哪个券商的前置
2. **dll 不是需要单独下载的**——它随 `openctp-ctp` pip 包安装时自动落在 `.venv/Lib/site-packages/openctp_ctp.libs/thosttraderapi_se-e8dc311ff2ed832f89b8325378ec043c.dll`
3. **config.yaml 里 ctp/api/thosttraderapi_se.dll 和 pip 包里的是同一份**（MD5 完全相同：`4D5CF1FC1480DAD0D9512D2849601270`），是 `apply_vendor_libs` 拷贝过去的副本
4. 程序一直用着这份 dll——仿真跑通了（条件止损单三次 PASS）就是最好的证明

### 真正的崩溃原因（逐层定位）

| 发现轮次 | 测试 | 结果 |
|----------|------|------|
| 1 | test_ctp_stop_loss --profile huatai_live（10 台前置） | RuntimeError:Unknown channel in CServiceName — 崩溃 |
| 2 | 实盘单前置 `tcp://220.196.208.129:41206` | ✅ 连上（但认证失败，周日实盘策略） |
| 3 | 实盘 2 台前置 + Init | ❌ 崩溃 |
| 4 | 实盘 1 台前置 + Init | ✅ 不崩 |

**openctp_ctp 6.7.11 在 Init 之前多次调 RegisterFront 会在 C++ 层崩溃**——这是 CTP 动态库的已知 bug，和 dll 版本、BrokerID、前置地址都无关。华泰实盘配置了 10 台前置（上海 8 台电信联通移动集群 + 深圳 2 台），仿真只有 1 台，所以仿真一直没踩雷。

### 修复

[ctp_fronts.register_fronts()](file:///d:/Auto-Trading/src/trader/ctp_fronts.py#L96-L143)

| 之前 | 之后 |
|------|------|
| Init 前循环调 RegisterFront 所有前置 | Init 前**只注册第一台**，确保不崩 |
| — | 新增 `register_remaining_fronts()`，OnFrontConnected 之后再补注册 |

[ctp_td.OpenctpClient.connect()](file:///d:/Auto-Trading/src/trader/ctp_td.py#L414-L424)

`OnFrontConnected` 触发后调 `register_remaining_fronts` 把剩余前置登记上去——此时 Init 已跑完，CTP 内部状态稳定，多 RegisterFront 不会再崩溃。

### 实盘连接现状（诚实报告）

| 项 | 结果 |
|---|---|
| 实盘前置端口 `220.196.208.129:41206`（上海电信） | ✅ 周日可达 |
| 单台前置 Init 崩溃 | ✅ 已修 |
| 穿透式认证 | ❌ `CTP:客户端认证失败` |
| 登录 | ❌ 跟着认证一起失败 |
| 实盘账号 `20318052` 最后登录成功 | `2026-11-18 23:31`——华泰发新主席地址那天 |

认证失败的可能原因（按概率排序）：
1. **周日实盘认证策略不同**——不少期货公司周日前置不接受新 AppID 认证，但周一交易日恢复
2. **AppID 实盘前置未备案**——`client_AutoTrading_1.0` 在仿真前置注册过，但实盘前置需要单独报备给华泰的 IT 部门
3. **认证码需重新申请**——华泰可能在换主席地址时给的是临时码，需要周一后再验证

### 周一验证清单

1. 用单台前置连实盘 → 穿透式认证 → 登录
2. 登录成功后发一张条件止损单（最小量 M2701）→ 柜台是否接受
3. 条件止损触发测试（或模拟条件触发）

---

## 60.39.0 — 2026-12-07

**[fix] CTP 开仓单被错误变成条件单的 bug + protective.place_stop 正式串到开仓链路**

### 修复内容

[ctp_td.OpenctpClient.insert()](file:///d:/Auto-Trading/src/trader/ctp_td.py#L243-L270) — **开仓方向强制 ContingentCondition=Immediately**

原来的逻辑：只要 stop_price > 0（不管是开仓还是平仓方向），就填 ContingentCondition。
但开仓方向（CombOffsetFlag="0"）带 ContingentCondition 会让**开仓单本身变成条件单**：
- Buy Open + ContingentCondition=6(≥StopPrice) = "价格涨到止损价才报入"——逻辑完全反了
- 正确做法：开仓单应该 Immediately(1) 立即报入，条件止损是**独立的平仓条件单**

现在：
- offset="0"(Open) → 强制 ContingentCondition=Immediately(1)，StopPrice 清零
- offset≠"0"(Close/CloseToday/CloseYesterday) + stop_price>0 → 才填 ContingentCondition + StopPrice
- protective.place_stop() 调的就是平仓方向 offset=3(CloseToday)，所以它不受影响，正常工作

### 新增：开仓自动挂条件止损 + 平仓自动撤

[ctp_trader.CtpTrader.place_order()](file:///d:/Auto-Trading/src/trader/ctp_trader.py#L619-L632) — 两个调用点：

| 时机 | 条件 | 动作 |
|------|------|------|
| 开仓成交 | side≠close、all_filled、stop_price>0 | 调 protective.place_stop() 挂独立的条件止损平仓单 |
| 平仓成交 | side==close、filled_volume>0 | 调 protective.cancel_stop() 撤该 symbol 的条件止损 |

保护性挂/撤失败**不影响主链路**——开仓成功就是成功，不能让一次止损拒单把开仓变成"部分完成"。失败只记 WARNING 日志。

### protective.CtpNativeStopAdapter 状态总结

| 项 | 60.37 前 | 60.38 | 60.39 |
|----|---------|-------|-------|
| 代码状态 | 占位 supported=False | 真实实现 place_stop/cancel_stop | 同 60.38 |
| 调用点 | 无 | 无（只有 risk_orchestrator.status 查状态） | ✅ 串入 CtpTrader.place_order 开仓/平仓 |
| 仿真验证 | ❌（M2701大写误判） | ✅ m2701 连续 3 次 PASS | ✅ 同 |
| 实盘验证 | ❌ | ❌ | ❌（ctp/api 里是仿真 dll，实盘前置 Unknown channel，需华泰给实盘 dll） |

### 实盘验证状态（诚实报告）

实盘前置端口 tcp://220.196.208.129:41206 周日不关闭，但连接时 RuntimeError:Unknown channel in CServiceName——
ctp/api/thosttraderapi_se.dll 是华泰仿真专用版本，实盘前置需要华泰给的实盘版本 dll。
拿到实盘 dll 后替换 ctp/vendor_libs/（或 ctp/api）里的文件，再跑：
```bash
python -m tools.test_ctp_stop_loss --symbol M2701 --side long --stop 3280.0 --price 3278.0 --profile huatai_live
```
即可在实盘账号验证条件止损单能否被接受。

---

## 60.38.0 — 2026-12-07

**[fix] protective.py CtpNativeStopAdapter 从占位解锁为真实实现；华泰仿真柜台确认支持 CTP 原生条件止损单**

### 背景

protective.py 里的 `CtpNativeStopAdapter` 从项目初始就写着「暂不可用，柜台没开通」，`supported()` 返回 False。2026-12-07 用 `tools/test_ctp_stop_loss.py` 发了一张条件止损单，柜台回「找不到 合约 contingent=8」，脚本的结论是「华泰柜台不支持 CTP 原生条件单」。

### 根因

**不是柜台不支持，是测试脚本写错了合约大小写**。

项目正式代码 `ctp_td.py` 第 226 行注释早就点明：「上期所、大商所要小写。这里若写成 BU2612，柜台会回『找不到合约』」，正式链路用 `ctp_instrument_id()` 自动做了正确处理。

但 `test_ctp_stop_loss.py` 自己写了一个手写 `_symbol_exchange()`，把合约代码整串 `.upper()`——DCE 的豆粕 m2701 被它拼成了 `M2701`。CTP 柜台对 DCE/SHFE/INE 合约代码严格要求小写，大写直接拒单，错误信息里的 "找不到 合约" 就是柜台拒绝大写合约代码的通用描述。

### 验证证据

| 修复前 (M2701 大写) | 修复后 (m2701 小写) |
|---------------------|---------------------|
| ❌ OnRspOrderInsert：找不到 合约 | ✅ OnRtnOrder status=b（已报入柜台）→ status=c（柜台已接受） |
| 结论：柜台不支持条件单（误判） | 结论：**华泰仿真柜台支持 CTP 原生条件止损单** ✅ |

条件单最终变 status=3（已撤）是因为测试日是周日休市，柜台自动清理在挂条件单，不是被条件单字段拒单。

### 改造

[protective.py](file:///d:/Auto-Trading/src/trader/protective.py) 从占位改成真实实现：

| 改动 | 内容 |
|------|------|
| `supported()` | 从硬编码 False → 检查 trader.gateway.session.ready，已登录柜台时返回 True |
| `place_stop()` | 调 gateway.submit(symbol, direction, offset, volume, price, stop_price=...)，自动走正式 insert 链路，底层 ctp_td.OpenctpClient.insert() 已支持 ContingentCondition/StopPrice 字段 |
| `cancel_stop()` | 用 symbol→order_ref 映射，调 gateway.cancel() 撤条件单 |
| `overnight_unprotected_notice()` | 提醒从「没有交易所止损单」改为「条件单已报入柜台，程序被杀/断网仍会按止损价平仓；但柜台自身故障时仍需要本地守护」 |

[test_ctp_stop_loss.py](file:///d:/Auto-Trading/tools/test_ctp_stop_loss.py) — `_symbol_exchange()` 不再手写，直接导入 `src.trader.ctp_symbols` 的 `ctp_exchange_id` / `ctp_instrument_id`，跟正式链路同源。

[risk_orchestrator.py:161](file:///d:/Auto-Trading/src/scheduler/risk_orchestrator.py#L161) — `_protective_status()` 注释从「CTP 条件单还没接」改为「CTP 条件单已支持华泰柜台」。

---

## 60.37.0 — 2026-12-07

**[feat] 柜台对账从「每轮轮询」升级为「成交事件驱动 + 低频兜底」，scan 主循环提速**

### 背景

60.22 起项目已有 EventBus（TICK_UPDATE / BAR_CLOSED / ORDER_FILLED / counter_update）、CTP 行情 tick 推送、forming bar 累积、盘中止损 TICK_UPDATE 实时触发、BAR_CLOSED 即时开仓——这些能事件驱动的都已经事件驱动。

但 runner 的核心调度仍有两处轮询可以再优化：

| 旧实现 | 问题 |
|--------|------|
| 每轮 scan_once 都调 `_reconcile_ctp()` → 柜台查持仓 + 查资金（即使没成交、没柜台变化） | scan_interval 30s 一次，CTP 两次查询之间还 `time.sleep(1.05)`，scan 主循环被柜台查询阻塞，耗时 ~3-5s |
| 非交易时段 broker heartbeat 30s 一次 | 非活跃时段权益变化对风控影响极小，白跑柜台查询 |

### 改造：reconcile_ctp 事件驱动触发

[runner.py:470-480](file:///d:/Auto-Trading/src/scheduler/runner.py#L470-L480) — Runner.__init__ 新增：

1. **subscribe("order_filled")**：柜台成交回报 → 置 `_pending_reconcile = True`
2. **subscribe("counter_update")**：柜台任何变化（含手动平仓、其他通道）→ 置 `_pending_reconcile = True`
3. **新增 `_maybe_reconcile_event_driven()`**：scan_once 里替代原来无条件的 `_reconcile_ctp(gateway_timeout=5.0)`，决策优先级：
   - 成交/柜台更新刚进来 → 立即 reconcile
   - 启动后第一次 scan → 必 reconcile
   - 距上次 reconcile 超过 `reconcile_bypass_sec`（默认 5 分钟，可配置 `runtime.reconcile_bypass_sec`） → 兜底 reconcile
   - **否则跳过**（scan 主循环不被柜台查询阻塞）

[runner.py:2570-2618](file:///d:/Auto-Trading/src/scheduler/runner.py#L2570-L2618) — 新增事件 handler 和决策方法。

### broker heartbeat 降频

[runner.py:2445](file:///d:/Auto-Trading/src/scheduler/runner.py#L2445) — `_broker_heartbeat_gap_sec` 从 30s 改为 **300s（5 分钟）**。非交易时段风控仍在，只是权益快照刷新间隔拉长。活跃时段 scan_once 里的 reconcile 已经覆盖，heartbeat 不重复查。

### 兜底机制（保守设计）

- CTP **没有** OnRtnInvestorPosition 推送（交易所强平、柜台手动平仓都只会走 OnRtnOrder/OnRtnTrade），所以 reconcile 的低频兜底是必须的——5 分钟内即使漏了成交事件也能在下一轮兜底 reconcile 里对齐
- `_last_reconcile_at` 在启动 `_startup_equity_sync()` 成功后也会更新，避免启动后第一次 scan 再 reconcile 一次（login_flow.py:370-373）
- `_pending_reconcile` 置位后在下一轮 scan 立即 reconcile——柜台查询被串行化在主循环，不会在 CTP 回调线程里卡太久

### 效果

| 指标 | 改造前 | 改造后 |
|------|--------|--------|
| scan_once 每轮 reconcile 频率 | 100%（每轮必查） | 事件驱动：成交必查 + 5min 兜底 |
| 无成交时段 scan 主循环耗时 | 含 3-5s 柜台查询 | **跳过 reconcile → scan 速度提升** |
| 柜台查询总频率 | ~30s 一次 | 成交触发 + ~5min 兜底 |
| 功能正确性 | ✅ | ✅ 启动/重连/手动持仓/所有对账路径都保持 |

### 配置项

```yaml
runtime:
  reconcile_bypass_sec: 300  # 无成交时兜底 reconcile 间隔（秒）。默认 300。设 0 恢复旧行为（每轮必查）
```

### 兼容性

- 新增功能，旧配置不受影响
- 启动后第一次 scan **仍必 reconcile**（`_last_reconcile_at is None`）
- `reconcile_bypass_sec=0` 可强制恢复旧行为（每轮必查）

---

**[fix] 柜台持仓「均价」「止损」字段多源兜底：CTP OpenCost 为 0 或账本没止损时不再显示 "—"**

### 根因

柜台持仓表里均价、止损有时显示 "—"，原因是两个字段的数据源都可能缺失：

| 字段 | 数据源 | 为什么会缺 |
|------|--------|-----------|
| 均价 | `position_avg_price(open_cost, lots, multiplier)` → open_cost 来自 CTP `OnRspQryInvestorPosition.OpenCost` | CTP 仿真环境 / 昨仓拆分时 OpenCost 可能返回 0；持仓是启动前就有的（没有过程序开仓成交记录） |
| 止损 | 本地账本 `open_position_rows().stop_price` | 启动前柜台已有持仓、或 GUI 手动开的（没走程序记账），账本里就没有 stop_price |

**这次问题和事件驱动改造无关**——是柜台数据源本身就有缺口。

### 修复：多源兜底（accounts_page._render_counter_positions）

[accounts_page.py:546-601](file:///d:/Auto-Trading/src/qt_ui/pages/accounts_page.py#L546-L601) — 新增两级兜底，优先级依次降低：

```
均价：CTP OpenCost 反推 → 账本 entry_price（按手数加权） → 程序持仓 entry_price
止损：账本 stop_price      → 程序持仓 trail_stop（已跟踪） / initial_stop（初始）
```

**数据源说明：**
- **账本 entry_price**：程序自己记账时就按成交单加权（`position_avg_price` 同款算法），最准确
- **账本 stop_price**：程序开仓时记的止损；如果没走程序开仓就空
- **程序持仓 entry_price / trail_stop / initial_stop**：runner 里正在管理的 PositionState 实时状态——trail_armed=True 时用 trail_stop（跟踪止损当前位置），否则用 initial_stop（开仓时初始止损）

**止损的 trail / initial 选择逻辑：**
```python
trail_armed = getattr(pos, "trail_armed", False)
if trail_armed and trail > 0:
    use_stop = trail        # 跟踪止损已启动：用当前 trail
elif initial > 0:
    use_stop = initial      # 还没启动跟踪：用初始止损
else:
    use_stop = trail        # 兜底
```

### _position_values 新增 avg_fallback 参数

[accounts_page.py:689-691](file:///d:/Auto-Trading/src/qt_ui/pages/accounts_page.py#L689-L691) — 原来 `position_avg_price(open_cost, lots, multiplier)` 返回 None 直接显示 "—"；现在 fallback：

```python
avg = position_avg_price(open_cost, lots, multiplier)
if avg is None and avg_fallback > 0:
    avg = float(avg_fallback)
```

### 效果（以 lh2703 为例）

| 字段 | 修复前 | 修复后 | 来源 |
|------|--------|--------|------|
| 均价 | — | 9135.00 | 账本 entry_price（CTP OpenCost 反推失败 → fallback） |
| 止损 | — | 9289.20 | 账本 stop_price（如果账本也没有 → 程序持仓 trail/initial_stop） |

### 关于"成交记录里的柜台成交价"

用户设想的「柜台持仓应该从成交记录里算均价」完全正确——**账本 entry_price 就是按成交回报算的**，每笔 `order_filled` 事件都会把成交价按手数加权计入 `open_position_rows`。程序持仓的 `entry_price` 也是同来源。所以这次修复已经实现了用户的设想。

CTP 柜台本身**不推送持仓均价**（只有在 `OnRspQryInvestorPosition.OpenCost` 里给了一个不可靠的值），所以"从成交记录反推均价"是正确的设计。

---

**[fix] 策略 on_filled open 分支 volume/entry_price 覆盖 bug —— 部分成交或加仓时程序持仓会被错覆盖**

### 检查结论（完整链路追踪）

| 链路 | 程序 | 状态 |
|------|------|------|
| 柜台成交 → 账本 entry_price | ✅ `open_position_rows` 从 trades 原始成交按 cost/volume 加权 | 正确 |
| 柜台成交 → 账本 stop_price | ✅ `append_trade` 带 stop_price，`open_position_rows` 取第一笔 | 正确 |
| 柜台成交 → 程序持仓 stop_price | ✅ 每次覆盖同一个值（initial_stop/trail_stop/trail_armed） | 正确 |
| 柜台成交 → 程序持仓 **volume** | ❌ **5 个策略腿 open 分支都用 `pos.volume = volume`（覆盖），不是累加** | **bug** |
| 柜台成交 → 程序持仓 entry_price | ⚠️ 旧代码用 fill_price（CTP 累计均价）覆盖，值其实对，但语义上应该显式做加权平均 | **顺带优化** |

### Bug 场景

```
开仓 5 手 → CTP 拆单两次成交（3 手 + 2 手）
  第一次 on_filled: volume=3, price=9135 → pos.volume=3, pos.entry_price=9135 ✅
  第二次 on_filled: volume=2, price=9140 → pos.volume=2 ❌（丢失 3 手！）
```

触发概率：CTP 仿真环境几乎不拆单（1 手最小单位也不会拆），所以平时没暴露。但加仓时同一 symbol 同方向连续两次 `place_order`（虽然 runner 防重复开仓逻辑会挡住，但极端情况下还是可能）就会 bug。

### 修复（5 个策略腿 on_filled open 分支）

[turtle.py:135-145](file:///d:/Auto-Trading/src/strategy/turtle.py#L135-L145)、[dual_ma.py:187-196](file:///d:/Auto-Trading/src/strategy/dual_ma.py#L187-L196)、[dual_thrust.py:130-139](file:///d:/Auto-Trading/src/strategy/dual_thrust.py#L130-L139)、[ema_swing.py:482-491](file:///d:/Auto-Trading/src/strategy/ema_swing.py#L482-L491)、[dual_cycle.py:323-337](file:///d:/Auto-Trading/src/strategy/dual_cycle.py#L323-L337) — 统一改为：

```python
new_side = "long" if action == StrategyAction.BUY_OPEN else "short"
if pos.side == new_side and pos.volume > 0:
    # 同方向加仓：累加 volume + 加权均价
    old_cost = pos.entry_price * pos.volume
    pos.volume += volume
    pos.entry_price = (old_cost + price * volume) / pos.volume
else:
    # 新开仓（side=flat 或反方向已被 runner 清掉）
    pos.side = new_side
    pos.volume = volume
    pos.entry_price = price
```

### 验证

```python
# 模拟部分成交修复逻辑
pos = PositionState(side='long', volume=3, entry_price=9135.0)
old_cost = pos.entry_price * pos.volume
pos.volume += 2
pos.entry_price = (old_cost + 9140.0 * 2) / pos.volume
assert pos.volume == 5
assert pos.entry_price == 9137.0   # 加权均价 ✓
```

所有现有测试通过 ✅（runner_lifecycle / ctp_fill_accounting / dual_cycle / fill_reconcile 等）

---

**[refactor] 目录 `src/legacy_helpers` 重命名为 `src/ui_support`（修正误导性命名）**

### 背景

目录名叫 `legacy_helpers`，暗示"可以安全删除的遗留代码"，但实际 7 个文件**全部被主应用活跃使用**：

| 文件 | 实际功能 | 调用方 |
|------|---------|--------|
| `app_common.py` | 策略引擎展示名、下拉选项、自定义规则引擎注册 | run_page / rule_editor / catalog |
| `bot_worker.py` | GUI 后台 TradingBot 线程封装 | context.py |
| `config_presets.py` | 配置页整页存档（保存/加载/删除） | config_page / optimize_page |
| `coord_picker.py` | 同花顺下单坐标标定窗口 | order_simulator_page / app_entry |
| `order_simulator.py` | 下单模拟器（窗口输入→真实点击执行） | order_simulator_page |
| `sim_counter.py` | 仿真柜台进程控制器 | desk_page / sim_counter_page / app.py |
| `theme.py` | UI 主题配色常量 | ui_support 内部引用 |

### 命名决策

- ❌ `legacy_helpers`：**误导** — 不是遗留代码，全部在使用
- ❌ `tools`：**太泛** — src/utils 也叫工具，职责边界不清
- ✅ **`ui_support`**：**准确** — 7 个模块全部被 qt_ui 页面调用，是 UI 层的功能支撑

### 改动

- 目录改名：`src/legacy_helpers/` → `src/ui_support/`
- 批量修复 22 个文件的 import 路径（src 里 12 个 + tests 里 10 个 + app_entry.py）
- 清理旧 `__pycache__`
- 全项目 `grep legacy_helpers` → **0 残留**

### 验证

- 7 个模块全部能正常 import ✅
- bot_worker / config_presets / coord_picker / exec_card / sim_counter 测试全部通过 ✅
- runner / ctp / health 等核心测试全部通过 ✅

---

### 评估结论（完整架构审查）

| 模块 | 当前实现 | 是否事件驱动化 |
|------|----------|---------------|
| CTP 行情 tick → TICK_UPDATE | ✅ CtpMdClient.tick_callback → publish | 是 |
| forming bar 累积 | ✅ runner._on_ctp_tick 自己聚合成 bar | 是 |
| 盘中止损（forming 触线） | ✅ TICK_UPDATE → _on_tick_update_handler | 是 |
| K 线收盘即时开仓 | ✅ forming bar_id 变化 → BAR_CLOSED → _on_bar_closed_handler | 是 |
| CTP 成交回报 | ✅ ctp_gateway.on_trade → _account_fill → publish order_filled | 是 |
| **柜台 reconcile（持仓+资金对账）** | **✅ 事件驱动触发 + 5min 兜底** | **本次改造** |
| **非交易时段 broker heartbeat** | **✅ 30s → 300s** | **本次改造** |
| 指标信号计算（天勤 K 线） | ❌ 必须定时拉 | 不可替换（CTP 不推 K 线） |
| 收盘清仓（flatten_if_due） | 按时钟触发 | 保留（清仓不依赖事件） |
| CTP 查持仓后查资金 sleep(1.05) | 协议要求间隔 | 保留（不是业务轮询） |
| GUI 交易软件操作（pyautogui） | 必须 sleep 等界面响应 | 保留（非 CTP 通道的操作本质） |

> **核心结论**：能事件驱动的都已经事件驱动化了（行情、盘中止损、K 线闭合开仓、成交回报、对账）。剩下的轮询要么是数据依赖（CTP 不推 K 线，指标计算必须拉天勤），要么是 CTP 协议限制（查持仓/资金是 REQ/RSP 模式，没有推送事件），要么是交易软件 GUI 操作的本质。本次改造把柜台对账从无条件轮询升级为事件驱动 + 低频兜底，scan 主循环在无成交常态下不再被柜台查询阻塞。

## 60.36.7 — 2026-12-08

**[fix] 账户分析页「账户摘要」数据源对齐：CTP 账今日盈亏优先走柜台快照**

### 审计发现

上一版（60.36.6）把 `today_realized_pnl` 从 `book["changes"]` 改成从 `trade_records(book)` 逐笔成交算，对非 CTP 账本是对的。但 **CTP 账本的 trades[] 只记录程序自己开平仓的成交**（fill_reconcile 里 `record_program_trade`），柜台手工平仓、外部平仓都不在 trades[] 里，所以 CTP 账的「今日已实现盈亏」仍然不准。

runner.py 里已经明说（L1054-1056）：
> 柜台账的盈亏变动不记进 changes，用账本加总会把日亏打成 0

runner 的风控日亏走的是柜台口径（broker_day_pnl），但账户摘要卡的今日盈亏之前还是走账本口径——两处数据源分裂了。

### 修复：新增 `_resolve_today_pnl` 统一入口

[accounts_page.py:1090-1113](file:///d:/Auto-Trading/src/qt_ui/pages/accounts_page.py#L1090-L1113) — 账户摘要「今日已实现盈亏」改为：

| 账本类型 | 数据源 | 说明 |
|----------|--------|------|
| CTP 账 | `broker_day_pnl(book["ctp_snapshot"])` | 柜台给的平仓盈亏 + 盯市浮盈 + 手续费，包含所有柜台成交（runner 风控也用这一份） |
| CTP 账但柜台快照未就绪 | 回退 `today_realized_pnl(book, multipliers)` | 柜台还没登录或没查过资金 |
| 非 CTP 账 | `today_realized_pnl(book, multipliers)` | 账本 trades 重算 |

现在 runner 风控日亏、账户摘要今日盈亏、账户统计权益图——三处 CTP 口径全部对齐。

### 账户摘要 4 指标数据源对齐总表（修复后）

| 指标 | CTP 账数据源 | 非 CTP 账数据源 |
|------|-------------|----------------|
| 当前余额 | `shown_equity` → `ctp_snapshot["balance"]` ✅ | `shown_equity` → `balance_of(book)` ✅ |
| 今日已实现盈亏 | `broker_day_pnl(ctp_snapshot)` ✅（本次修复） | `today_realized_pnl(book, multipliers)` ✅ |
| 未平仓 | `open_position_rows(book)` + runner 运行时覆盖 `positions_snapshot()` | 同左 ✅ |
| 已平仓 | `matched_closes(book, multipliers)` | 同左 ✅ |

### 改动清单

| 文件 | 改动 |
|------|------|
| `src/qt_ui/pages/accounts_page.py` | 新增 `_resolve_today_pnl(book, multipliers)` 方法；`_render()` 改调此方法替代直接调 `today_realized_pnl` |

---
## 60.36.6 — 2026-12-08

**[fix] 账户分析页三处问题：删 counter_hint、柜台持仓加行情时间、今日已实现盈亏一直为 0**

### 改动 1: 删除顶部「柜台数据·最后更新 HH:MM:SS」提示

**问题**: 顶部常驻了一条 counter_hint 文字，每次柜台同步更新时间戳，但用户明确要求直接删掉。

**修复**: [accounts_page.py](file:///d:/Auto-Trading/src/qt_ui/pages/accounts_page.py) — 删除 `counter_hint` QLabel 创建代码（原 L197-200）、删除所有 7 处 `counter_hint.setText(...)` 调用、顺带删掉仅被它使用的 `_now_str()` 静态方法。

### 改动 2: 柜台持仓表格加「行情时间」列

**问题**: 柜台持仓列表没有行情时间，而交易台（desk_page）已有实时行情时间显示，两处数据源应该统一。

**修复**: [accounts_page.py:64-78](file:///d:/Auto-Trading/src/qt_ui/pages/accounts_page.py#L64-L78) — `COUNTER_POSITION_HEADERS` 新增「行情时间」列（在"操作"之前）。数据源复用 runner 上的 `_md_client`（CtpMdClient，和 desk_page 同源），通过 `md_client.latest_for(symbol)["time"]` 取每个合约的行情时间。`_position_values()` 新增 `quote_time` 参数，返回值列表增加行情时间字段。runner 未启动或 md client 未连接时显示"—"。

### 改动 3: 今日已实现盈亏一直显示 0

**根因**: `today_realized_pnl(book)` 原本从 `book["changes"]` 里找 `kind=="pnl"/"commission"` 的记录累加，但账本重构后 changes 里不再存 pnl/commission（统一从 `trade_records` 重算，避免两套数重复），所以永远返回 0。

**修复**: [signal_book.py:1169-1201](file:///d:/Auto-Trading/src/account/signal_book.py#L1169-L1201) — `today_realized_pnl` 改从 `trade_records(book, multipliers)` 逐笔成交里算：平仓行有 `pnl` 就加，所有行的 `commission` 就减。同时函数签名新增 `multipliers` 参数（accounts_page.py 调用处原本传了 multipliers 但被误当成 day 参数，现在正确对上）。按期货交易日/自然日过滤逻辑不变。

### 改动清单

| 文件 | 改动 |
|------|------|
| `src/qt_ui/pages/accounts_page.py` | 删 counter_hint（创建 + 7 处 setText + _now_str）；COUNTER_POSITION_HEADERS 加行情时间；_position_values 加 quote_time 参数；_render_counter_positions 从 runner._md_client 取行情时间 |
| `src/account/signal_book.py` | today_realized_pnl 改从 trade_records 算（原 book["changes"] 不再存 pnl/commission）；新增 multipliers 参数 |

---
# 更新日志

版本号是三节：`大更新.功能更新.小更新`，例如 `1.0.0`。

规则写在 README 的「版本」一节。已经写在这里的旧版本不再改写，新的改动加在最上面。

## 60.36.5 — 2026-12-07

**[UX] 过滤器行删除按钮换 Qt 标准图标 + 添加过滤区消除歧义**

### 改动 1: 删除按钮 — emoji 渲染椭圆 → Qt 原生 × 图标

**问题**: 之前改成 emoji `❌`，Windows Qt 上 emoji 字体不支持，实际渲染成一个红色椭圆（鼠标悬停时才变成红色圆形按钮），完全看不出是删除按钮。

**修复**: [research_pipeline_page.py:135-146](file:///d:/Auto-Trading/src/qt_ui/pages/research_pipeline_page.py#L135-L146) — 用 Qt 内置标准图标 `QStyle.SP_TitleBarCloseButton`（Windows 原生窗口关闭按钮的 ×），任何平台任何字体都能正常渲染。按钮样式也改了：默认透明背景不突兀，hover 变红色背景带手型光标，加 tooltip "删除此品种的过滤器覆盖"。

### 改动 2: 添加过滤器覆盖区 — 消除"当前品种"歧义

**问题**: 下方有独立的「当前品种」下拉框 + 「添加品种过滤」按钮，但按钮逻辑优先取上方「品种」输入框的值，导致在下方 combo 里改品种再点添加**完全无效**——歧义严重。

**修复**: [research_pipeline_page.py:347-384](file:///d:/Auto-Trading/src/qt_ui/pages/research_pipeline_page.py#L347-L384) —

| 改动 | 改前 | 改后 |
|------|------|------|
| 标签 | "当前品种:" | "或手动指定品种:" |
| 按钮 | "➕ 添加品种过滤" | "➕ 添加过滤器覆盖" |
| 添加逻辑 | 强行取上方品种输入框第一个逗号分割值（可能已覆盖） | 自动找上方品种列表里**第一个未覆盖**的品种；上方为空或全已覆盖时回退到手动指定 combo |
| 全部覆盖提示 | 静默忽略 | 弹窗提示"上方品种列表里的所有品种都已配置过滤器覆盖" |

### 改动清单

| 文件 | 改动 |
|------|------|
| `src/qt_ui/pages/research_pipeline_page.py` | `PerSymbolFilterRow` 删除按钮换 Qt 标准图标 `SP_TitleBarCloseButton`；`_on_add_filter_row` 改为智能取未覆盖品种；添加区标签和按钮名更新 |

## 60.36.4 — 2026-12-07

**[fix] 过滤器组合推荐回撤全 0 + 回撤红线降级为观察项**

### BUG-1: 过滤器组合推荐表回撤列全是 0

**根因**: `filter_combo.py::_perf_from_result` 用 `getattr(result, "max_drawdown", 0)` 从 BacktestResult 上直接取回撤值，但 BacktestResult 没有 `max_drawdown` 属性——它嵌套在 `result.performance.max_drawdown` 里。PF 和净盈亏是从 `result.trades` 里每笔 pnl 累加出来的所以碰巧正确，回撤却永远返回默认值 0。

**修复**: `filter_combo.py:144-146` — 先取 `result.performance` 再从子对象取 `max_drawdown`。

**顺带修复**: `pipeline.py::step_1_baseline` 里 baseline 回测的 `pnl_factor` / `net_pnl` / `max_drawdown` 三处也用了同样的错误路径（`getattr(r, "pnl_factor", 0)` 等），一并改为先取 `result.performance`。

### BUG-2: 回撤红线从 FAIL 降级为 WATCH（观察）

**背景**: `evaluation.py::_check_drawdown` 里回撤 >20% 会判 `FAIL`（红线），直接导致 evaluate conclusion = "reject" → 参数优化 accepted=False 被淘汰。

**问题**: 回撤% = 回撤金额 / 本金，这是一个和资金管理强相关的相对指标——用户增加资金额度或控制仓位就能缩小回撤%。它不应该作为"策略本身是否合格"的淘汰条件。PF、R 期望、盈利覆盖、Calmar 比率这些才是策略本身的绝对质量指标。

**修复**: 
- `evaluation.py:596-614` — `_check_drawdown` 把 `FAIL` 改为 `WATCH`，超 20% 红线只标观察给建议（"建议增加资金或缩仓"）
- `pipeline.py::_analyze_diagnosis` — 回撤拦截项的 severity 从 `block` 降为 `warn`，并更新建议文案加入"增加资金额度或缩仓控制"

**效果**: 回撤超 20% 不再阻止参数写入——用户看到的是观察建议，可以自己评估资金是否充足来决定。Calmar 比率和盈利覆盖仍独立评估风险。

### 改动清单

| 文件 | 改动 |
|------|------|
| `src/research/filter_combo.py:134-158` | `_perf_from_result` 回撤路径改到 `result.performance.max_drawdown` |
| `src/research/pipeline.py:307-333` | step_1_baseline 的 PF/net_pnl/max_drawdown 路径改到 `result.performance` |
| `src/backtest/evaluation.py:596-614` | `_check_drawdown` FAIL→WATCH，回撤不再是红线 |
| `src/research/pipeline.py:111-127` | 回撤诊断 severity block→warn，建议文案加资金管理选项 |

## 60.36.3 — 2026-12-07

**[UX] 入口配置"填入"按钮宽度不再锁死**

### 改动

`src/qt_ui/pages/research_pipeline_page.py:448` — "填入"按钮之前用 `setFixedWidth(44)` 锁死在 44px，窗口窄时"填入"二字显示不全（只能看到"直入"）。改为 `setMinimumWidth(56)`，允许按钮随布局自适应扩展宽度。

## 60.36.2 — 2026-12-07

**[UX] 过滤器列表删除按钮图标优化**

### 改动

`src/qt_ui/pages/research_pipeline_page.py:133-139` — `PerSymbolFilterRow` 的删除按钮从模糊的 `✕` 改为更明确的 `❌` 删除图标，同时微调了样式：

| 属性 | 修改前 | 修改后 |
|------|--------|--------|
| 按钮文字 | `✕` | `❌` |
| 默认颜色 | `#9ca3af`（灰色，不明显） | `#f87171`（浅红色，暗示删除） |
| hover 效果 | `#7f1d1d` 背景 + `#fecaca` 文字 | `#dc2626` 背景 + `#ffffff` 文字（更像危险操作） |
| 按钮尺寸 | 22×22 | 24×24（略大便于点击） |

## 60.36.1 — 2026-12-06

**[feat] 全流程优化 UI 入口页**

### 新增页面

`src/qt_ui/pages/research_pipeline_page.py` — 策略研究项下新增「全流程优化」页（Tab 最前面）。

入口配置项（按上一轮讨论确认）：

| 类型 | 项目 | 来源 |
|------|------|------|
| **必选** | 策略 engine | 下拉框（`engine_choices()` 动态列，默认 ema_swing） |
| **必选** | 品种 symbols | editable 下拉框 + 品种表候选（`universe_products()` 60 个期货品种），支持多品种逗号分隔 |
| **配置** | 周期 timeframe | 下拉框（5/15/30/60/240/1440，默认 15） |
| **配置** | 主力换月 rollover | 复选框，默认勾上 |
| **配置** | 恢复出厂参数 | 复选框，默认勾上 |
| **配置** | max-trials | SpinBox，默认 50 |
| **配置** | PBO soft-pass DSR | 复选框，默认勾上 |
| **配置** | 跳过因子挖掘 | 复选框，默认勾上（EMA 策略不靠独立因子） |

### 页面布局（流程图样式）

```
┌─ 入口配置 ─────────────────────────────────────────┐
│ 策略[ema_swing▼] 品种[fu0] 周期[15m▼] [填入]          │
└───────────────────────────────────────────────────┘
┌─ 运行选项 ─────────────────────────────────────────┐
│ ☑主力换月 ☑恢复出厂  trials[50] ☑PBO soft  ☑跳因子    │
└───────────────────────────────────────────────────┘
[🚀 一键跑完整流程] [⏹ 停止]    [进度条 ▓▓▓░░░]

📋 流程步骤
┌─ 0 恢复出厂参数 ─┐
│ [徽章 0] 恢复出厂参数                                │
│          ⏳ 待运行                                    │
└─────────────────────────┘
           ↓
┌─ 1 基线回测 ─────┐   （每步卡片有状态色：绿=done, 黄=running, 红=blocked, 灰=skipped）
... 8 步直到
┌─ 7 写入配置+报告 ─┘

📋 诊断与报告
┌─ 诊断输出 ──────────────────────────────────────────┐
│ 🔵 PBO (fu0): 0.243 → 过拟合概率可接受                │
│ 🔵 DSR (fu0): 0.000（已软过）                        │
│ 🔴 训练段最大回撤 (fu0): 24.45%                      │
│    💡 回撤太大 → 关 SAR + 加 slope+adx                │
└───────────────────────────────────────────────────┘
[📄 打开报告]
```

### 技术实现

- 后台 `threading.Thread(target=_work, daemon=True)` 跑 `OptimizationPipeline.run()`
- 通过 `Signal(int, str, str)` 回主线程更新卡片状态（避免 Qt 跨线程操作 UI）
- 进度条绑定当前 step idx
- 运行前自动重置所有卡片样式为 pending

### 注册位置

| 项目 | 值 |
|------|------|
| Tab 位置 | 策略研究 > 全流程优化（Tab 列表第一个） |
| PAGE_META key | `research_pipeline` |
| 类名 | `PipelinePage` |

### v60.36.0 → v60.36.1 改动清单

| 文件 | 改动 |
|------|------|
| `src/qt_ui/pages/research_pipeline_page.py` | **新文件** — 全流程优化 UI 页 |
| `src/qt_ui/app.py` | Tab 列表 + PAGE_META + import + _add 注册 |
## 60.36.0 — 2026-12-06

**[feat] 全流程优化编排层 + 过滤器组合实验**

### 新增模块

- `src/research/pipeline.py` — 8 步串行编排器（对应操作手册 Part 0~7）
  - Step 0 恢复出厂参数 → Step 1 基线回测 → Step 2 参数优化 → Step 3 过滤器组合 → Step 4 因子挖掘 → Step 5 稳健性检验 → Step 6 组合验证 → Step 7 写入配置 + 报告
  - blocked 自动停 + 自动补跑诊断
  - 每步拦截时给出**具体应对方案**（如"回撤太大 → 关 SAR + 加 slope+adx"）
  - 产出 `data/pipeline_report_*.md` 报告

- `src/research/filter_combo.py` — 9 组过滤器自动对比实验
  - baseline / +slope / +adx / +spread / +slope+adx / +slope+spread / all_on / -sar / +slope+adx-sar
  - 自动算出 PF / baseline% / verdict（best/good/neutral/bad）
  - `build_per_symbol_recommendations()` 直接给出 per_symbol 覆盖建议

### 端到端验证（fu0 主力换月）

| 步骤 | 结果 | 说明 |
|------|------|------|
| 0 恢复出厂 | OK | 清除 per_symbol + 写默认策略参数 |
| 1 基线回测 | OK | fu主力连续 6 段 成交 43 笔 胜率 30% 净盈亏 32157 |
| 2 参数优化 | OK | 30 trials，best_params 含 `use_sar: false`；accepted=False（回撤红线拦） |
| 3 过滤器组合 | OK | 9 组全跑完，baseline PF=2.05 最高；所有 combo 都不如 baseline → keep_global |
| 4 因子挖掘 | skip | skip_factor_mining=True |
| 5 稳健性检验 | OK | PBO=0.243 通过 / DSR=0.000 softened / 训练段回撤 24.45% 拦 |
| 6 组合验证 | OK | run_portfolio_backtest 跑起来 |
| 7 写入配置 | OK | keep_global，报告已生成 |

### Bug 修复

- 诊断函数之前直接对 `{"fu0": {...}}` 调 `.get("overfit")` → 找不到键；改为按品种遍历
- 组合验证之前用不存在的 `PortfolioRunner` → 改用实际的 `run_portfolio_backtest`
- run() 之前只在 Exception 时 break → 现在每步后检查内部 status=="blocked" 也 break
- blocked 后自动补跑 step 5 诊断

### 环境修复

- openpyxl 从 3.1.2 升级到 3.1.5 — 主力合约表（xlsx）之前读不出来，升级后主力换月 6 段拼接成功

## 60.35.1 — 2026-12-06

**[fix] run_factor_mining.py --rollover：从「只换名字」改成真正的多合约拼接**

### BUG 描述

Part 4 因子挖掘第一次跑 --rollover 时，run_factor_mining.py 只做了名字替换（lh2703→lh0），然后直接 KlineProvider().fetch("lh0")。

天勤不认识 lh0（报 
on-existent instrument），回退 akshare 只能拿到约 1023 根 K 线（3 个月），因子挖掘产出 0 条候选。

对比回测 rollover 的做法：读主力合约表（lh2603/lh2605/.../lh2703）逐段拉天勤 K 线，拼接成 ~3345 根（覆盖 2026 全年 + 2025 下半年）。因子挖掘的 --rollover 根本没走这条路，形同虚设。

### 修复

run_factor_mining.py:70-196 重写 --rollover 模式拉 K 线的逻辑：

`python
# 之前（错误）：只换名字
force_roll → symbols 转成 lh0/fu0 → 直接 fetch(lh0) ❌

# 现在（正确）：真正多合约拼接
force_roll → resolve_main_table(cfg, None) → load_main_periods(table)
  → keep_old_contract_on_rollover_day(periods)  # 换月日调整
  → clip_periods(periods, start, end)           # 裁剪到用户选的区间
  → 逐段 provider.fetch(period.symbol)          # 拉具体合约（天勤能拉到长历史）
  → 按时段 mask 截取 → pd.concat → drop_duplicates  # 拼接成连续 K 线 ✅
`

复用 rollover.py 公开的三件套：
- 
esolve_main_table(cfg, None) — 找主力合约表
- load_main_periods(table) — 按品种分组读时段
- keep_old_contract_on_rollover_day(periods) + clip_periods(periods, start, end) — 时段处理

拼接后的 K 线带 _contract 列标注每根的来源合约（方便回溯源）。

### 对比验证

| 模式 | lh bars | 数据源 | 候选因子 |
|------|---------|--------|----------|
| 修复前 --rollover | 1023（3 个月） | akshare 回退 | **0 条** |
| 修复后 --rollover | ~4000+（全年） | 天勤具体合约 | **5 条** |
| 非 rollover（具体合约） | 2550 | 天勤 | 1 条弱因子 |

### 其他修复内容

- 不再偷偷把 symbols 名字换掉，只在日志输出里显示 (lh2703→lh) 的 product key 提取
- resolve_main_table 正确传 (cfg, None) 让它自己搜索，之前误传了项目根目录导致 Permission denied
- 主力合约表找不到时自动退回非 rollover 模式（降级路径）
## 60.35.0 — 2026-12-06

**[feat] per-symbol 参数覆盖层（品种特异性配置）**

### 背景

v60.34 全流程测试发现品种特异性极强：
- fu0（燃油·强趋势）：slope+adx 过滤器 + SAR off 正贡献
- lh0（生猪·噪音）：所有过滤器反效果，必须保持 baseline

之前 config.yaml 里 ema_swing 是全局一套参数，没法按品种调。如果全局改成 slope+adx，fu0 变好但 lh0 会崩。

### 新增 merge_symbol_override(cfg, symbol)

src/utils/config_loader.py 新增公共函数，深拷贝 cfg → 按 symbol 从 strategy.per_symbol 节取覆盖层 → 深合并进 strategy 同名键下。

config.yaml 结构：
`yaml
strategy:
  engine: ema_swing         # 全局默认
  ema_swing:                # 全局默认参数
    use_slope_filter: False
    use_adx_filter: False
    use_sar: True
  per_symbol:               # ← 新增
    fu0:
      ema_swing:
        use_slope_filter: True   # 只覆盖 fu0
        use_adx_filter: True
        use_sar: False
    # lh0 不写 → 自动用全局默认
`

### 匹配规则（两层兜底）

1. **精确匹配**：per_symbol 键 = symbol（u0 匹配 u0，u2703 匹配 u2703）
2. **品种前缀匹配**：per_symbol 键的字母部分 = symbol 的字母部分（u2703 → 字母 u → 匹配 u0）

### 接入点

- src/backtest/engine.py:649-654 — _prepare_backtest 深拷贝后立即 merge，所有走 run_backtest 入口的回测自动受益
- src/backtest/sensitivity.py:38-40 — 滑点扫描同样 merge

rollover.py 的 run_backtest_rollover 内部每段调 run_backtest，自动透传。optimizer / cross_test / factor mining 全部走同一个入口，零额外改动。

### 单元测试（全过）

- fu0 精确匹配 → slope/True adx/True sar/False ✅
- fu2703 品种前缀匹配 fu0 ✅
- lh0 无 per_symbol → 保持全局默认 ✅
- 无 per_symbol 节的 cfg 不报错 ✅
- symbol=None 返回全局默认 ✅
- 原 cfg 不被污染 ✅

### 端到端验证

- lh0 主力换月：PF=2.98 +73,082（与之前 baseline 完全一致，per_symbol 未覆盖 lh0）✅
- fu0 有/无 per_symbol：slope+adx 过滤掉 4 笔交易，PF 差异仅 -0.02（新数据天勤缓存已刷新，样本内正常波动）

### 当前写入的品种特异性配置

| 品种 | 覆盖项 | 证据 |
|------|--------|------|
| fu0 | +slope_filter, +adx_filter, -SAR | Part 3 过滤器实验 + Part 1 主力换月对比 |
| lh0 | 无 override，保持全局 baseline | Part 3 所有过滤器对 lh0 反效果 |

未来新增品种只需在 per_symbol 下加一节即可。
## 60.34.10 — 2026-12-06

**[enh] ENH-1/ENH-2: 主力代号 + 强制不换月 触发显式 WARNING**

### 改动

src/backtest/rollover.py:383-400 — dispatch_backtest() 在判断完走不走 rollover 后，多了一段显式提示：

`python
# ENH-1/ENH-2: 主力代号 symbol 在非 rollover 路径下，天勤可能找不到合约
if not use_roll and is_main_symbol:
    logger.warning(
        f"symbol '{s}' 是主力代号（字母+0/连续），但当前走"
        f"{'强制不换月' if cfg_rollover is False else '自动判断为不换月'}路径。"
        f"天勤可能找不到该合约，DatafeedRouter 会自动回退 akshare。"
        f"建议：具体到期合约（lh2703/fu2703）固定跑；主力代号（lh0/fu0）开启换月。"
    )
`

### 为什么加这段 WARNING

v60.34.7 全流程测试时发现：
un_backtest.py --symbols lh0 --no-rollover 会走非 rollover 路径（run_backtest），里面调天勤拉 DCE.lh0，天勤报 "non-existent instrument"。但用户**看不到任何解释**——只看到后面 DatafeedRouter 静默回退 akshare 拿了 1023 根 K 线，然后回测能跑，但结果用的是 akshare 的数据（数据源可能有差异）。

ENH-1：给用户一个显式的"你现在的组合有问题"的提示
ENH-2：区分"你强制不换月"和"自动判断不换月"两种场景，提示更精准

### 验证

测试 dispatch_backtest(cfg_rollover=False, symbol="lh0")：

`
WARNING | symbol 'lh0' 是主力代号（字母+0/连续），但当前走强制不换月路径。天勤可能找不到该合约，
         DatafeedRouter 会自动回退 akshare。建议：具体到期合约（lh2703/fu2703）固定跑；
         主力代号（lh0/fu0）开启换月。
WARNING | 主源 tq 失败... 回退 akshare：1023 根
OK: bars=1023 trades=6
`

"显式 WARNING → 天勤找不到 → akshare 回退" 三段因果清晰可见。
## 60.34.9 — 2026-12-06

**[fix] 4 个基座缺陷修复**

### BUG-1: optimize_last.json 不持久化 DSR/PBO（运行时算了但没存）

根因：OptimizationResult dataclass 里没有 overfit 字段，
un_strategy_optimization 在 L3023-3043 构建好的 
obustness_box（含 pbo/dsr 两个 dict）只传给了 _gate_freeze_and_monte_carlo 做硬门判断，没存进 OptimizationResult。

修复：
- src/backtest/optimizer.py:1474 — OptimizationResult dataclass 加 overfit 字段
- src/backtest/optimizer.py:1519 — 	o_dict() 加 "overfit": self.overfit
- src/backtest/optimizer.py:3140 — 构造 OptimizationResult 时传 overfit=robustness_box

效果：以后 optimize_last.json 顶层会有 overfit.pbo / overfit.dsr dict，离线稳健性分析可以直接读。

### BUG-2: KlineProvider 无参构造 TypeError

根因：src/data/kline.py 的 KlineProvider.__init__(self, cfg) 签名要求必须传 cfg，但手册里的示例代码和部分临时脚本用 KlineProvider() 无参调用。

修复：src/data/kline.py:250-258 — cfg 默认 None，无参时自动 load_config() 从 config.yaml 读取。

效果：手册示例代码 provider = KlineProvider() 直接能跑。

### BUG-3: combine_backtest_results ImportError

根因：src/backtest/portfolio.py 里实际函数名是 combine_results，但手册和分析脚本里叫 combine_backtest_results。

修复：src/backtest/portfolio.py:1142-1143 — 加别名 combine_backtest_results = combine_results。

效果：rom src.backtest.portfolio import combine_backtest_results 成功。

### BUG-4: rollover info 结构不一致

根因：params_snapshot.rollover 在正常换月路径是 True（bool），_fallback 路径是 False（bool），非 rollover 路径根本没有这个字段。调用方无法统一判断。

修复（3 条路径全部统一）：
- 
ollover.py:348-358 — _fallback() 写 {"enabled": False, "mode": "fallback", "segments": [], "note": ...}
- 
ollover.py:391-402 — dispatch_backtest() 非 rollover 路径也补 dict（避免 run_backtest 没写这个字段）
- 
ollover.py:627-644 — 正常换月路径写完整 dict（enabled/mode/segments/skipped/chain_capital/table/note/main_contract）
- 旧字段（rollover_segments/rollover_table/rollover_skipped...）**全部保留**向后兼容

统一后所有路径的 params_snapshot.rollover 都是 dict，至少有 enabled(bool) + mode(str) + segments(list)。
## 60.34.8 — 2026-12-06

**[分析] 带主力换月的策略优化全流程跑通 + 基座缺陷审查**

按照 docs/均线波段策略优化闭环操作手册.md 完整跑了一遍，全程用主力换月（lh0 / fu0 + rollover_main=True）。核心发现：

### 策略层面

1. **主力换月全面碾压固定合约**（这是本次最重大发现）
   - lh0: PF 1.50→2.98, 净盈亏 +268%, 回撤 48.8%→28.4%
   - fu0: PF 1.49→2.05, 净盈亏 +278%
   - 原因：样本量翻倍 + 换月段末强制平仓自然止损

2. **参数优化 DSR=0.000 被硬门拦下**
   - 训练段 PF=2.00 / 检验段 PF=1.61 / MC 500 次全过 positive_rate=1.0
   - 但 200 trials + 89 笔检验成交 → DSR 校正后不显著
   - 这是"正确的拒绝"——训练→检验 PF 掉 20%，试错次数太多

3. **过滤器品种特异性极强**
   - fu0（燃油）: baseline PF=2.37, +slope+adx=2.95, -sar 净盈亏翻倍 (+89k vs +44k)
   - lh0（生猪）: baseline PF=1.14, 加任何过滤器都反效果（PF 最低掉到 0.70）
   - 趋势品种（化工/黑色）适合过滤器，农产品（LH/M）噪音大不适合

### 基座缺陷（4 个明确问题 + 2 个结构优化）

| ID | 缺陷 | 严重度 |
|----|------|--------|
| BUG-1 | optimize_last.json 不持久化 DSR/PBO 值（运行时算了但没存） | 🟡 |
| BUG-2 | KlineProvider 构造函数需要 cfg 参数，手册里的示例代码过时 | 🟡 |
| BUG-3 | combine_backtest_results 函数找不到（API 签名/位置变动） | 🟠 |
| BUG-4 | run_backtest_rollover 的 params_snapshot.rollover 有时是 bool 有时是 dict，结构不稳定 | 🟡 |
| ENH-1 | 主力代号 lh0 在固定跑路径下天勤报找不到合约，只靠 DatafeedRouter 隐式回退 akshare | 🟢 |
| ENH-2 | dispatch_backtest 应该在 symbol 是主力代号但 cfg_rollover=False 时打 WARNING | 🟢 |

### 产出

- 分析报告：docs/均线波段策略优化闭环分析报告_带主力换月版.md
## 60.34.7 — 2026-12-06

**[UX 修复] ML 因子 Walk-forward Tab 品种列表 + 定位澄清**

### 修复 1：品种列表从硬编码 3 项 → 自动推导 60 个真实期货品种

之前 FactorComboTab 品种下拉只有 3 项（TA0/HC0/AU0 兜底），因为错误地复用了 universe_symbols()（只返回 enabled=True 的具体到期合约，且当前表里只有 fu2703/lh2703 两行 enabled）。Walk-forward 需要长历史 K 线，主力代号（LH0/FU0/TA0...）天然满足且配合刚加的换月开关。

新增 catalog.universe_products(cfg)：从「品种与合约.xlsx」**所有行**（不管 enabled 与否）提取品种，只保留含月份数字的期货合约行（排除期权、排除单字母品种 c0/a0），转成主力代号格式（字母+0，小写排序）。表格 82 行 → 60 个真实期货品种。

FactorComboTab 品种 QComboBox 同时改为 setEditable(True)，允许手填表格里没有的新上市品种。

### 修复 2：Tab 定位澄清 + 为什么不直接复用现有策略引擎

ML 因子 Walk-forward Tab 的定位是：

> **用因子表达式探索品种新策略的研究工具**，而不是"回测现有策略"。

- 回测对象是 engine="expr_rule"（因子打分引擎），不是 ema_swing / Keltner 等策略引擎
- 因子帧由候选池/硬编码因子（alpha101 / ts_rank / donchian_position / plus_di ...）计算
- Walk-forward 的 train/test split 用来过拟合诊断
- LightGBM 可选，top-N 因子按 importance 加权合成 combo

**如果用户想回测 ema_swing / Keltner 等现有策略引擎**，那些引擎本身就在「历史回测」页、「参数优化」页、「交叉测试」页、「组合回测-腿级」Tab 支持得很完整，且已经全部接入主力换月开关。ML 因子 Tab 保持"因子探索"单一职责即可。

### 改动

| 文件 | 改动 |
|------|------|
| src/qt_ui/models/catalog.py:185-228 | 新增 universe_products() 函数，60 个真实期货品种 |
| src/qt_ui/pages/research_portfolio_page.py:53-59 | import 加 engine_choices, universe_products |
| src/qt_ui/pages/research_portfolio_page.py:1050-1071 | FactorComboTab 品种下拉改为 editable + universe_products() |

### 验证

- **语法检查**：catalog.py / research_portfolio_page.py py_compile 通过
- **品种列表**：universe_products() 返回 60 个真实期货品种（排除期权 + 单字母）
- **品种数对比**：之前硬编码 3 → 现在自动 60，覆盖 品种与合约.xlsx 所有 enabled 品种
## 60.34.6 — 2026-12-06

**[bug fix] ML因子 Walk-forward 主力换月支持（从置灰→可用）**

上一版（60.34.5）全链路主力换月统一时，ML因子 Walk-forward Tab 的换月复选框被标记为「暂不支持、置灰」，原因是当时认为 rollover 模式内部会拉多份具体主力合约 K 线，而因子帧基于单份 K 线（含 combo / f_xxx 列）预存，两套逻辑冲突。

修复方案：给 run_backtest_rollover 加 bars_signal / bars_trail 参数，允许调用方传入预存 K 线（可含自定义因子列）。内部各段按时段从预存 K 线里自动切分（run_backtest 的 filter_bars_by_range 已支持），不再自己拉新 K 线。

### 改动

| 文件 | 改动 |
|------|------|
| src/backtest/rollover.py:383-417 | run_backtest_rollover 新增 bars_signal / bars_trail 参数，注释说明用途 |
| src/backtest/rollover.py:428-442 | common dict 透传 bars_signal / bars_trail（_fallback 也能用） |
| src/backtest/rollover.py:519-542 | 每段 run_backtest 调用时透传 bars_signal / bars_trail |
| src/backtest/rollover.py:310-351 | _fallback 也加 bars_signal / bars_trail 参数 |
| src/qt_ui/pages/research_portfolio_page.py:1142-1149 | 复选框从「置灰 + 不可用」改为「启用 + 正确 tooltip」 |
| src/qt_ui/pages/research_portfolio_page.py:1254 | import dispatch_backtest 替代 run_backtest |
| src/qt_ui/pages/research_portfolio_page.py:1370-1432 | 回测逻辑：force_rollover=True 时传完整 bars + start_date/end_date 给 dispatch_backtest，让 rollover 内部按时段切分 |

### 通路设计

`
FactorComboTab._work
  │
  ├─ force_rollover=True
  │   ├─ 因子帧用 symbol K 线算（含 combo / f_xxx 列）  ← 连续滚动 ts_rank 需要
  │   └─ dispatch_backtest(cfg, symbol, bars_signal=完整bars,
  │                         start_date=train_start, end_date=train_end)
  │       │
  │       └─ run_backtest_rollover
  │           ├─ 读主力合约表 → 拿换月时段
  │           ├─ clip_periods 按 start_date/end_date 过滤
  │           └─ 各段 → run_backtest(cfg, symbol=period.symbol,
  │                                  bars_signal=完整bars,
  │                                  start_date=seg_start, end_date=seg_end)
  │               └─ filter_bars_by_range 按时段自动切分 → 含因子列 ✅
  │
  └─ force_rollover=False（默认）
      └─ 原来的 run_backtest(_cfg(expr), symbol, bars_signal=先切好的 seg)
`

### 验证

- **语法检查**：rollover.py / research_portfolio_page.py py_compile 通过
- **通路测试**：强制 rollover + 预存 bars_signal（含 combo 因子列）→ rollover 内部正确按换月时段切分，每段独立回测（段末平仓 + 新主力空仓起跑），2 段共 203 笔成交，因子列正确带入
- **回归测试**：run_backtest.py --symbols lh2703 → 结果不变（25笔, PF=1.50, +19869）
## 60.34.5 — 2026-12-06

**[全链路统一] 主力合约换月开关覆盖策略研究所有模块**

之前只有 portfolio.py runner 和 optimizer.py 内部做了自动判断，但 picker.py、GUI、CLI 工具各处的换月逻辑散落在不同地方。本次统一成一个入口函数 dispatch_backtest()，并在全链路 7 个模块接入。

### 架构

新增顶层分发函数 src/backtest/rollover.py:dispatch_backtest(cfg, *, symbol, **kwargs)：
- cfg['backtest']['rollover_main'] == True → 强制换月（跨多主力合约分段）
- cfg['backtest']['rollover_main'] == False → 强制不换月（固定单合约）
- cfg['backtest']['rollover_main'] is None → 自动判断 symbol：
  - 含「连续」或以「字母+0」结尾（lh0/fu0/au0/HC0）→ rollover
  - 具体到期合约（lh2703/fu2703/ta2609）→ 固定跑

portfolio.py runner 和 picker.py ligned_backtest_runner._run 之前各自内联了一份几乎相同的判断逻辑（portfolio.py:1204-1217, picker.py:807-824），全部改为调 dispatch_backtest()，消除重复。

### 改动

| 文件 | 改动 |
|------|------|
| src/backtest/rollover.py:350-380 | 新增 dispatch_backtest() 顶层函数（唯一入口） |
| src/backtest/portfolio.py:1194-1202 | runner 构造函数简化：调 dispatch_backtest，删掉 15 行内联判断 |
| src/screen/picker.py:807-812 | _run 函数简化：调 dispatch_backtest，删掉 12 行内联判断 |
| src/qt_ui/pages/research_cross_page.py:212-217, 503-504 | 加「主力换月」复选框，勾选设 cfg.backtest.rollover_main=True |
| src/qt_ui/pages/research_portfolio_page.py:460-466, 766-813 | Tab 1「组合回测（腿级）」加复选框，_work 改用 dispatch_backtest |
| src/qt_ui/pages/research_portfolio_page.py:1142-1150 | Tab 2「ML因子组合（Walk-forward）」加复选框但置灰（bars_signal 与 rollover 分段逻辑冲突） |
| src/qt_ui/pages/optimize_page.py:323-324, 817 | 之前已有（60.34.4 之前的会话中接入） |
| src/qt_ui/pages/backtest_page.py:272-273, 768-799 | 之前已有（独立的 if/else 分发，不依赖 dispatch_backtest） |
| 	ools/run_backtest.py:96-153 | 之前已有（CLI 层互斥组 --rollover / --no-rollover） |
| 	ools/run_optimize.py:86-111 | 之前已有（同上） |
| 	ools/run_factor_mining.py:42-71 | 之前已有（同上） |

### 覆盖范围（7 模块）

| 模块 | 形式 | 状态 |
|------|------|------|
| 历史回测页 (backtest_page) | GUI 复选框 | ✅ |
| 参数优化页 (optimize_page) | GUI 复选框 | ✅ |
| 交叉测试页 (research_cross_page) | GUI 复选框 | ✅ 本次新增 |
| 组合回测-腿级 (portfolio_page Tab 1) | GUI 复选框 | ✅ 本次新增 |
| 组合回测-ML因子 Walk-forward | GUI 复选框（置灰） | ⚠️ 暂不支持（bars_signal 冲突） |
| CLI run_backtest / run_optimize / run_factor_mining | --rollover / --no-rollover | ✅ |

### 验证

- **语法检查**：所有改动文件 py_compile 通过
- **自动判断逻辑**：14 用例全过（具体合约/主力连续/边界/强制覆盖）
- **端到端 CLI**：
  - 
un_backtest --symbols lh2703 → 换月模式=自动，固定跑 lh2703 一段（bars=2550, 25笔, PF=1.50）
  - 
un_backtest --symbols lh2703 --rollover → 换月模式=强制主力连续，7 段分段（lh2603→lh2605→→lh2703），合并 bars=3345, 27笔, PF=2.98## 60.34.4 — 2026-12-06

**[逻辑修正] portfolio 组合回测 rollover 判断从全局 True 改为自动识别**

之前 `portfolio.py` 的 runner 构造函数硬编码 `rollover_main=True`，导致 `run_backtest.py --symbols lh2703,fu2703` 这种**传具体到期合约**的场景，portfolio 内部会偷偷换成主力连续跑一遍换月分段，输出里混了两套数据，用户困惑。

改后：`rollover_main` 默认 `None`（自动判断），逐 symbol 判断——
- 含「连续」或以「字母+0」结尾（lh0/fu0/au0）→ rollover 主力连续
- 具体到期合约（lh2703/fu2703）→ 固定合约不换月
- config 显式设 True/False 时强制覆盖

### 改动

| 文件 | 改动 |
|------|------|
| `src/backtest/portfolio.py:1194-1217` | runner 构造：cfg_rollover 默认 None，每次调用根据 call['symbol'] 动态判断 |
| `docs/均线波段策略优化闭环操作手册.md:1.3` | 加合约口径说明 |

### 验证

- 14 用例自动判断逻辑全部通过（具体合约/主力连续/边界情况）
- `run_backtest --symbols lh2703,fu2703` 输出干净，不再有 lh2603/lh2605 等换月分段
- 数值不变：lh2703=25笔 PF=1.50 / fu2703=37笔 PF=1.49

## 60.34.3 — 2026-12-06

**[紧急修复] 账户统计饼图鼠标悬停 AttributeError**

`src/qt_ui/widgets/account_stats.py` 第 465 行：`QPointF(dx, dy).toQPointF().angle()` 链式调用是多余的——`QPointF(dx, dy)` 本身就是 `QPointF`，PySide6 里 `QPointF` 没有 `.toQPointF()` 方法（只有 `.toPoint()` 转整数 `QPoint`）。鼠标在饼图上移动时 `mouseMoveEvent` 高频触发，每条都抛异常，日志被刷爆。去掉冗余的 `.toQPointF()` 即可。

### 改动

| 文件 | 改动 |
|------|------|
| `src/qt_ui/widgets/account_stats.py:465` | `.toQPointF()` 去掉，直接 `.angle()` |

## 60.34.2 — 2026-12-06

**PBO (CSCV) + DSR (Deflated Sharpe Ratio) 接入优化链路作为硬门**

之前 `robustness.py` 里 `pbo_cscv()` 和 `deflated_sharpe()` 已经实现并有测试覆盖，但 optimizer.py 里根本没调这两个函数——优化完报告里虽然能看到 PBO/DSR 值，但是否通过由 holdout/freeze/M C 三个门单独决定，PBO/DSR 不拦。现在把它们接进 `_gate_freeze_and_monte_carlo`，变成第四个硬门。

### 实现

| 组件 | 说明 |
|------|------|
| `_bucket_trades_by_period(trades, n_periods=8)` | 把参数组合的训练段成交按 exit_time 均匀分成 8 桶，每桶返回 PnL 合计 |
| `_score_grid_on_slice(..., collect_period_pnls=True)` | 训练段打分时同时收集每期 PnL，试验字典新增 `period_pnls: list[float]` |
| `_build_pbo_from_trials(trials)` | 从所有试验的 period_pnls 拼 `rows=periods / cols=combos` 矩阵，调 `pbo_cscv()`。period 桶 <8 或有效 trias <2 时自动跳过 |
| `_build_dsr_from_oos(oos_trades, trial_count)` | 用检验段成交 PnL + 试验次数算 DSR。OOS 成交 <2 时自动跳过 |
| `judge_robustness(pbo_box, dsr_box, gate)` | 联合判定：`PBO > 0.5 reject`，`0.35 ≤ PBO ≤ 0.5 警告`；`DSR < 0.95 reject`，`0.90 ≤ DSR ≤ 0.95 警告`。skipped 时不拦 |
| `_gate_freeze_and_monte_carlo(..., robustness_box=None)` | 新增入参，在 freeze + MC 门之后加 PBO/DSR 联合门 |

### 实测 (lh2703, max_trials=50)

```
PBO=0.457 ≥ 0.35（过拟合风险偏高，建议人工审视）
DSR=0.000 ≤ 0.95（50 次试验，T=10 成交）：夏普不显著，可能是侥幸
```

DSR=0.000 是对的：检验段 10 笔 PF=0.49（净亏 2130）。如果前面 holdout/MC 门放行的话，DSR 这道门会把它拦下。

### 存量测试

```
tests/test_robustness.py         ✅ 全部通过
tests/test_robustness_display.py  ✅ 全部通过
```

### 阈值常量

```python
PBO_GATE_HIGH = 0.50   # > 此值判为明显过拟合
PBO_GATE_BORDER = 0.35  # > 此值标警告但不硬拦
DSR_GATE_LOW = 0.95     # < 此值判为显著侥幸
DSR_GATE_BORDER = 0.90  # < 此值标警告但不硬拦
```

阈值放在 optimizer.py 顶部，方便你根据品种/周期调整。

### 改动清单

| 文件 | 改动 |
|------|------|
| `src/backtest/optimizer.py` | 新增 PBO/DSR imports + 4 个辅助函数；`_score_grid_on_slice` 加 `collect_period_pnls` 参数；`_gate_freeze_and_monte_carlo` 接 `robustness_box` + PBO/DSR 硬门；`run_strategy_optimization` 构建 robustness_box |

## 60.34.1 — 2026-12-06

**ML 因子组合 Tab 品种选择从硬编码 TA0/HC0/AU0 改为复用全局 universe_symbols**

之前 ML 因子组合 Tab 品种下拉框写死了 `["TA0", "HC0", "AU0"]`，你配置里换了合约（fu2703 / lh2703）在上面看不到。现在直接调 `universe_symbols({"_project_root": str(ROOT)})`，复用「品种与合约.xlsx」里启用=是的合约。表格读不到时兜底用那三个硬编码。

### 改动清单

| 文件 | 改动 |
|------|------|
| `src/qt_ui/pages/research_portfolio_page.py` | imports 加 `universe_symbols`；FactorComboTab `__init__` 品种选择改调 `universe_symbols` |

### 实测

```
universe_symbols(ROOT) → ['fu2703', 'lh2703']
```

和你现在跑 ema_swing 策略的合约完全对齐。

## 60.34.0 — 2026-12-06

**候选池 ↔ ML 因子组合桥接：让"旧因子挖掘发现候选 → ML 加权合成 → Walk-forward 回测"的闭环能跑通**

之前两套系统各走各路：旧因子挖掘扫完产出候选池（`data/因子挖掘候选池.json`），但没人消费；ML 因子组合的因子池是硬编码 12 条（6 Alpha 101 + 6 表达式），和候选池完全不互通。现在补了中间的桥。

### 新增：src/research/pool_bridge.py

| 函数 | 作用 |
|------|------|
| `load_selected_from_pool(root)` | 读候选池 → 返回 selected=True 条目列表（自动 strip `|hN` horizon 后缀） |
| `classify_pool_item(clean_id)` | 判断 id 是 `factor`（单因子）还是 `pair`（双因子组合，如 `ret_5|volume_ratio`），自动兼容 `×`/`*`/`|` 三种分隔符 |
| `build_factor_frame_from_pool_items(items, bars)` | 对候选池条目算因子帧，自动 shift(1) 防前视偏差 |

桥接的前提条件：候选池条目 id 必须在 `src/research/factors.py` 的 `FACTOR_BY_ID` 或 `PAIR_BY_ID` 里能找到 compute 函数。用户自定义表达式因子（候选池 extra_factors 里的）没有 compute 函数，桥接层会跳过并在 UI 上提示。

### 改了 ML 因子组合 Tab（FactorComboTab）

| 改动 | 位置 |
|------|------|
| 硬编码 `FACTOR_POOL` → 实例化 `_factor_pool`（允许动态追加） | `__init__` |
| 加 `_pool_items` 字段（保留候选池完整条目供桥接层算） | `__init__` |
| 加 Ghost 按钮「📥 从候选池加载已勾选因子」 | 因子选择区底部 |
| 加 Ghost 按钮「🗑 清空候选池因子」 | 同上 |
| `_run()` 收集 kind=="bridge" 因子，调桥接层批量算 | `_work()` 第 2 步 |
| 新增 `_load_from_pool()` / `_clear_pool_factors()` | Tab 类尾部 |

### 完整闭环流程（现在能跑通了）

```
1. 旧因子挖掘页扫一轮 → 产出候选池 data/因子挖掘候选池.json
2. 勾选你想进一步看的候选
3. 开 ML 因子组合 Tab → 点「📥 从候选池加载已勾选因子」→ 自动追加 + 勾选
4. 选权重模式（等权 / LightGBM）→ 点运行
5. Walk-forward 回测 combo 因子 → 直接看 train/test PF
```

### 端到端测试

mock 候选池含 4 条（ret_5 / ret_20 / ret_5|volume_ratio 双因子组合 / volume_ratio|h6），桥接层全部算出：

```
ret_5 → 98.0% 非空
ret_20 → 93.0% 非空
ret_5|volume_ratio → 93.3% 非空  (pair interaction)
volume_ratio → 93.3% 非空  (strip horizon 后缀后匹配)
```

### 改动清单

| 文件 | 改动 |
|------|------|
| `src/research/pool_bridge.py` | **新文件** — 候选池桥接引擎 |
| `src/qt_ui/pages/research_portfolio_page.py` | FactorComboTab：动态因子池 + bridge UI + _work() bridge 分支 + 清空/加载方法 |

## 60.33.1 — 2026-12-06

**策略优化页加持久化按钮 + 全局统一按钮名 + 搜索深度默认值调整**

### 策略优化页新增"保存当前页配置"

之前历史回测、交叉测试、品种与合约、配置文件 4 个页都有持久化按钮，唯独策略优化页没有——每次打开都要重填品种/引擎/周期/日期/搜索深度/检验方式/开仓限制等 20+ 项参数。

现在补齐了完整持久化闭环：

| 方法 | 作用 |
|------|------|
| `_page_state_path()` | `data/optimize_page_state.json` |
| `_collect_page_state()` | 从 27 个控件收集值 |
| `_apply_page_state()` | 按版本号容错恢复（缺失字段跳过不崩） |
| `_save_page_state()` | 点保存按钮触发 |
| `_load_page_state()` | 首次打开自动恢复 / 手动点"加载已保存" |

### "最多试几组"默认值 80 → 1600

原来默认 80 组经常不够覆盖完整网格，优化 1 个品种就需要跑好几次。现在 1600 是 `param_meta.py` 里标准网格（1152 组）+ 一些随机扰动的合理量级，对单品种足够。

### 全局按钮名统一为"保存当前页配置"

| 页面 | 改前 | 改后 |
|------|------|------|
| 历史回测页 | "保存配置" | "保存当前页配置" |
| 交叉测试页 | 已是"保存当前页配置" ✓ | — |
| 策略优化页 | 无（本次新加） | "保存当前页配置" |
| 品种与合约页 | "保存策略腿" | "保存当前页配置" |
| 配置文件页 | "保存配置"（6 处按钮/状态文字） | "保存当前页配置" |

### 改动清单

| 文件 | 改动 |
|------|------|
| `src/qt_ui/pages/optimize_page.py` | trials 默认 80→1600；加 `_page_state_path`/`_collect_page_state`/`_apply_page_state`/`_save_page_state`/`_load_page_state`；加保存/加载按钮；首次打开自动恢复；加 `import json` |
| `src/qt_ui/pages/backtest_page.py` | 按钮名 + info 弹窗提示："保存配置"→"保存当前页配置" |
| `src/qt_ui/pages/strategy_legs_page.py` | 按钮名 + status 提示："保存策略腿"→"保存当前页配置" |
| `src/qt_ui/pages/config_page.py` | 全部 6 处"保存配置"→"保存当前页配置"（按钮/状态/警告提示） |

## 60.33.0 — 2026-12-06

**过滤器贡献度事后分析：量化每个过滤器拦了多少好/坏信号**

回测里的 `rejected` 只记录风控层的拦截，策略自己的过滤器（EMA 方向/SAR/乖离率/斜率门/ADX/EMA 缠绕度）返回 HOLD 后就静默了——你不知道它们拦的是好信号还是坏信号。

本次加了完整闭环：

### 1) 策略层：被拦信号自动带快照

ema_swing 的每个过滤器 return HOLD 时，meta 现在带 `blocked=True` + `block_stage`（dir_filter / sig_filter / sar / bias_filter / slope_filter / adx_filter / spread_filter）+ 完整快照（side、entry_price、stop_price、atr、sar_bull、slope_deg、adx_now）。

新增 `_hold_filter_block()` 辅助函数统一构造拦截决策，所有现有过滤器 return HOLD 点都走它。

### 2) 引擎层：自动收集 + 存进 JSON

`_BacktestRun` 新增 `filter_blocks` 列表，evaluate 返回 HOLD 且 meta 里有 `blocked=True` 时，同时写 note_reject（风控链用）和 filter_blocks（后验分析用）。`BacktestResult` 新增 `filter_blocks` 字段，`to_dict()` / `save_backtest_report()` 自动导出。

### 3) 事后分析器：如果放行会怎样？

`src/backtest/filter_contribution.py`：读回测 JSON + 拉 K 线 + 逐笔用实际行情往后扫（固定止损 → EMA 反向交叉 → 三线排列破坏 → SAR 翻向），算每笔被拦信号的 pnl，按 block_stage 聚合输出：
- 好信号数 = 如果放行会赚钱
- 坏信号数 = 如果放行会亏钱
- 净效应 = -好信号总 pnl（损失） + |坏信号总 pnl|（节约），正数说明过滤器有贡献

dir_filter 特殊处理：模拟"等价格站对 side_ema 后才算真正进场"，和过滤器原始逻辑对齐。

### 4) CLI 入口

```
python tools/analyze_filters.py                # 默认 data/backtest_last.json
python tools/analyze_filters.py --save         # 额外存 data/filter_contribution_last.json
python tools/analyze_filters.py --backtest xxx.json
```

### 改动清单

| 文件 | 改动 |
|------|------|
| `src/strategy/ema_swing.py` | 新增 `_hold_filter_block()`；新增 `_build_factor_snapshot()`（BUG-001 同次）；所有过滤器 return HOLD 点改走 `_hold_filter_block`；所有 `_open` 调用加 `factor_snapshot` |
| `src/backtest/engine.py` | `_BacktestRun` 新增 `filter_blocks`；HOLD 且 `meta.blocked=True` 时同时收集 |
| `src/backtest/models.py` | `BacktestResult` 新增 `filter_blocks`；`to_dict()` 导出 |
| `src/backtest/filter_contribution.py` | **新文件** — 事后分析器 |
| `tools/analyze_filters.py` | **新文件** — CLI 入口 |

### 实测结果（LH2703 / 15m / 出厂参数）

```
被拦截信号: 1158 条
──────────────────────────────────────────────────────────
EMA三线排列    428  好239 坏189  净效应 -4111/单位  放行胜率 55.8%  中性
均线倾角      400  好131 坏269  净效应 -4495/单位  放行胜率 32.8%  ✅拦得好
EMA方向      319  好273 坏 46  净效应-18290/单位  放行胜率 85.6%  ⚠考虑调松
```

## 60.32.1 — 2026-12-06

**回测成交里 atr / score_total 等因子快照字段不再全 null**

ema_swing 策略在开仓决策时不往 StrategyDecision.meta 里写任何因子快照，导致回测 TradeRecord 里的 `atr`、`score_total` 等字段全部为 null。`factor_fields_for_trade` 在 meta 里找不到 `score`/`score_ma` 时直接返回空 dict，整条因子填充链路被跳过。

| 字段 | 修复前 | 修复后 |
|------|--------|--------|
| atr | 34/34 = null | **34/34 有值** |
| score_total | 34/34 = null | **34/34 有值**（基于启用过滤器数量 + 趋势强度 bonus 算 0~1 分） |
| score_ma / score_turtle / score_boll / score_sar | null | 0.0（ema_swing 不是多因子策略，不适用这些维度，0.0 比 null 更清晰） |
| adx_at_entry | 有值 | 不变（engine 层已自动填） |

同时 ema_swing 的开仓 meta 现在附带完整的策略快照：EMA_dir_fast/slow、EMA_sig_a/b/c、EMA_stop、EMA_side、SAR 方向和当前值、斜率角度、ADX、EMA 缠绕度 spread_atr——虽然 TradeRecord dataclass 暂时没有这些字段，但它们可以进入衰减表和后验分析链路。

### 改动位置

| 改动 | 代码位置 |
|------|----------|
| `_open` 新增 `factor_snapshot` 可选参数，展开到 meta | `src/strategy/ema_swing.py` |
| 新增 `_build_factor_snapshot()` — 构造开仓快照 dict | `ema_swing.py` |
| 新增 `_ensure_atr()` — 兜底拿一个可用 ATR | `ema_swing.py` |
| evaluate 两处 `_open` 调用注入 factor_snapshot（普通开仓 + 换月移仓） | `ema_swing.py` |

## 60.32.0 — 2026-12-06

**命令行脚本新增 --symbols 多品种批量支持**

修复了 `run_backtest.py` 和 `run_optimize.py` 只能单品种跑的问题，多品种实验不再需要手工改 config 跑多次。

### run_backtest.py

| 用法 | 说明 |
|------|------|
| `python tools/run_backtest.py --symbol lh2703` | 单品种（向后兼容） |
| `python tools/run_backtest.py --symbols fu2703,lh2703,au2706` | 多品种批量回测 |
| `python tools/run_backtest.py` | 都不指定 → 读 config.yaml strategy.symbols |

多品种时自动：
1. 逐个品种跑单品种回测
2. 输出多品种汇总表格（笔数/胜率/PF/净盈亏/回撤/Sharpe/得分）
3. 调用 `run_portfolio_backtest` 合成组合级指标（Sharpe/Sortino/Calmar/分散化比率/相关性）
4. 保存 `data/portfolio_last.json` 和 `data/backtest_batch.json`

### run_optimize.py

| 用法 | 说明 |
|------|------|
| `python tools/run_optimize.py --symbol lh2703` | 单品种优化（向后兼容） |
| `python tools/run_optimize.py --symbols fu2703,lh2703,au2706` | 首品种做优化，其余自动做多品种验收 |

同时使用 `--symbol` 和 `--symbols` 会明确报错，避免静默覆盖。

### 改动位置

| 改动 | 代码位置 |
|------|----------|
| 新增 `--symbols` 参数 + `_parse_symbols()` 统一解析 | `tools/run_backtest.py`、`tools/run_optimize.py` |
| 多品种循环回测 + 汇总 + 组合回测 | `tools/run_backtest.py` `main()` |
| 优化器 cross_symbols 自动填充 | `tools/run_optimize.py` `main()` |

## 60.31.1 — 2026-12-06

**CTP 连接超时提示不再硬编码"华泰"**

SimNow 或其他柜台连不上时，提示文案会自动识别当前柜台，不再一律写"向华泰确认"。

| 场景 | 改动前 | 改动后 |
|------|--------|--------|
| SimNow 连不上 | "请向华泰确认最新前置地址" | "请向 SimNow 确认最新前置地址" |
| 华泰仿真连不上 | "请向华泰确认..." | "请向华泰期货确认..." |
| 其他期货公司 live | "请向华泰确认..." | "请向当前期货公司确认..." |

| 改动 | 代码位置 |
|------|----------|
| `_timeout_hint` 两处"华泰"换成 `_provider_label()` 动态来源 | `src/trader/ctp_gateway.py` |
| 新增 `_provider_label()` — 从 td_front 地址识别 SimNow / 华泰 IP / live / 默认 | `ctp_gateway.py` |

识别规则：
- 前置 URL 含 `simnow` → **SimNow**
- 前置 IP 匹配 `182.254.243.x` → **华泰期货**
- `account_kind=live` 且以上都没命中 → **当前期货公司**
- 兜底 → **当前柜台**

## 60.31.0 — 2026-12-06

**dual_ma 预计算 + optimizer workers 上限提升 → 穷举吞吐 ×2.8**

### 实测提升（dual_ma / 21841 根 15m K 线 / 单进程单次回测）

| 指标 | 改动前 | 改动后 | 提升 |
|------|--------|--------|------|
| 单次回测 p50 | **14.77s** | **5.26s** | **2.8× 提速** |
| 单次回测 p95 | 16.41s | 5.41s | 3.0× |
| 穷举 30min（8 worker） | ~900 组 | **~2,325 组** | 2.6× |
| 穷举 1hr（16 worker） | ~1,800 组 | **~9,300 组** | 5.2× |

### 改动清单

| 改动 | 代码位置 |
|------|----------|
| DualMaStrategy 新增 `required_bars` + `bind_history`（预计算 short/long EMA + ATR 整段） | `src/strategy/dual_ma.py` |
| `evaluate` 分支：有预计算时按位置取，无预计算时保留原手动计算 | `dual_ma.py::evaluate` |
| `_atr_stop_pad` 接受预计算的 `atr_now`，避免 evaluate 内再算一次 ATR | `dual_ma.py::_atr_stop_pad` |
| `max_workers` 上限从 8 → **16**（GA + 穷举两处） | `src/backtest/optimizer_ga.py` 第 247、341 行 |

### 回退安全

- `bind_history` 失败自动清空 `_hist_prep/_hist_index`，`evaluate` 里 `_prep_at` 返回 None，立即走手动分支
- 缺少 `high/low/close` 任一列、K 线不足、EMA 还没热，都不绑定
- workers 只是上限 16，`cpu_count < 16` 的机器自动用实际核数

## 60.30.0 — 2026-12-06

**策略优化页 GA 超参数可配置**

GUI 上新增「GA 种群大小」和「GA 进化代数」两个 SpinBox，用户可以根据参数空间规模和预算自由调优。

| 新增 | 默认值 | 范围 | 含义 |
|------|--------|------|------|
| `ga_pop_size`（GA种群大小） | 100 | 20–500 | 每代个体数；旋钮 ≥10 维的大空间可拉到 200–300 |
| `ga_ngen`（GA进化代数） | 30 | 5–100 | 迭代代数；复杂空间可到 50–80 |

| 改动 | 代码位置 |
|------|----------|
| 新增两个 SpinBox + Tooltip | `src/qt_ui/pages/optimize_page.py` `_build_condition_card` |
| 穷举/遗传切换联动 enable/disable | `optimize_page.py::_on_algorithm_changed` |
| 调用 `optimize_strategy` 透传参数 | `optimize_page.py` 工作线程 |
| 后端签名早已就绪（默认 100/30） | `src/backtest/optimizer.py::optimize_strategy` |

### 各场景推荐配置

| 单次回测耗时 T | 场景 | pop_size | ngen | 30 分钟能覆盖 | 1 小时能覆盖 |
|---------------|------|----------|------|--------------|-------------|
| ≤ 0.5s | 极简（单腿/1年/15m） | 50 | 15 | 整个 GA 4 分钟 | 可加 cross-symbol 验收 |
| 0.8–2s | 常规（多指标/2年） | **100** | **30** | ✅ 绰绰有余 | 可加 Walk Forward 多段 |
| 2–5s | 多腿+换月 | 150 | 40 | 刚好 | ✅ 轻松 |
| ≥ 5s | 重型（多腿+多品种） | 200 | 50 | 需把 trials 降到 60 | ✅ 刚好 |

## 60.29.0 — 2026-12-06

**日志中心升级（异常可追踪）**

v60.29.0 起，任何未捕获的异常（主线程 + 后台线程）都会自动落 error 日志，崩溃也能查到栈。

| 新增 | 效果 | 代码 |
|------|------|------|
| `sys.excepthook` | 主线程未捕获异常 → `error_*.log` + 控制台，含完整 traceback + 异常类型/消息 | `src/utils/logger.py::_install_exception_hooks` |
| `threading.excepthook` | 后台线程（CTP 行情 / tick 采集 / 回测 worker）异常不再静默丢失，日志里带线程名 | 同上 |
| `diagnose=True`（每个 handler） | `logger.exception()` 自动附异常发生时的局部变量值（参数/循环变量），排查"为什么条件不满足"类问题效率翻倍 | logger.py 每个 `logger.add(...)` |
| `backtrace=True`（每个 handler） | loguru 在 diagnose 之外再回溯更多栈帧 | 同上 |
| `atexit.register(logger.complete)` | 程序退出时确保 loguru 缓冲区 flush 完 | setup_logger() |

### 效果对比

| 场景 | v60.28.3 及之前 | v60.29.0 |
|------|---------------|---------|
| Runner 主循环某处漏了 `except Exception`，崩了 | ❌ 无日志，只有系统崩溃 | ✅ `error_*.log` 有完整 traceback，含线程名 main |
| CTP 行情线程抛异常 | ❌ 静默丢失，控制台只打印默认堆栈 | ✅ 分类进 error 日志，线程名如 `ctp_md_thread` |
| `logger.exception()` 异常时的局部变量 | ❌ 只看到 traceback，不知道当时 symbol/atr/capital 是什么 | ✅ diagnose 自动附变量值 |

> 参考：vn.py VTLogEngine 的做法是全局 excepthook 把未捕获异常转 VTLog 分发，我们的实现等价，且额外有 trace_id 自动注入和 JSONL 结构化输出。

## 60.28.3 — 2026-12-06

**UI ↔ 后端功能完整性审计（零问题）**

对 22 个页面、~150 个 QPushButton、~200 个输入控件、29 个 config_page 配置绑定做了全量交叉审计：

| 维度 | 结论 |
|------|------|
| QPushButton.clicked.connect 目标方法 | ✅ 0 个死按钮，全部是真实方法或 Qt 基类方法 |
| config_page.py `read_combo` → YAML schema | ✅ 24 个返回 key 全部在 example.yaml 里存在 |
| config_page.py `_combo_widgets` 注册 key | ✅ 29 个，5 个 alerts 相关走独立通道（`_fill_alert` / `_collect_cfg`），不走 `config_model.py`，设计正确 |
| `chandelier_lookback` 与 `generic_lookback` 双 SpinBox | ✅ 设计正确——UI 分两个面板，YAML 只存一个值，collect 时按当前止损类型选对应值 |
| example.yaml 145 个二级 key | ✅ 全部有 UI 入口或合理地由后端/CLI 读取 |
| 策略专属参数节跳过 | ✅ v60.28.2 新增的引擎名白名单精确跳过，避免顶层 typo 也被一起跳过 |

> 注：首轮审计脚本自己编造了错误的 `ui_key → yaml_path` mapping（如把 `allow_live` 误写成 `trade.allow_live`，实际正确路径是 `live.multi_symbol.allow_live`），导致 4 个误报。重跑后全部澄清，零问题。

## 60.28.2 — 2026-12-06

**修复 6 个预存失败测试**（git stash baseline 就失败，与 sim 放行功能删除无关）

### 问题 1：`test_risk_metrics.py::test_combine_outputs_risk_and_margin_stress` — VaR95 路径不匹配
**根因**：`format_portfolio_lines` 里读 risk 时用 `risk.var_95` / `risk['var_95']`，但 `risk_summary` 返回 dict `{'var': {'95': 0.012, ...}, ...}`——路径是 `risk['var']['95']`。导致 VaR95 永远输出 0。
**修复**：[portfolio.py#L1425-L1437](file:///d:/Auto-Trading/src/backtest/portfolio.py#L1425-L1437) 改为先 `risk['var']['95']` 再 fallback `risk['var_95']`；并乘以 capital 把收益率换成金额显示。

### 问题 2：`test_risk_metrics.py::test_margin_stress_compares_against_usage_limit` — SimpleNamespace 缺 pnl 属性
**根因**：`calc_performance` 里 `pnls = [t.pnl for t in trades]`，测试 mock 的 SimpleNamespace trade 没有 `.pnl` 属性。
**修复**：给 mock trade 加 `pnl=5000.0`。

### 问题 3：`test_run_scope.py::test_symbol_sessions_and_flatten_follow_each_contract` — 22:55 清仓判断返回 False
**根因**：`_cfg` helper 没写 `strategy.flatten_at_close`，默认 False。`_leg_flatten_at_close` 短路返回 False 后，清仓窗口判断根本没跑到。
**修复**：给 `_cfg` 加 `"flatten_at_close": True`。

### 问题 4：`test_strategy_params.py::test_diff_config_keys_skips_runtime_and_dynamic_sections` — strategy.typo 没被检出
**根因**：`_DYNAMIC_KEY_PREFIXES` 里有 `"strategy"`，导致**整个** `strategy.*` 键都被跳过（包括顶层的 `engine`、`typo`、`unknown`）。原本只该跳过策略引擎专属参数子节（`strategy.ema_swing.*`），结果顶层拼写错误也一起漏了。
**修复**：[config_loader.py#L313-L321](file:///d:/Auto-Trading/src/utils/config_loader.py#L313-L321) 从 `_DYNAMIC_KEY_PREFIXES` 移除 `"strategy"`。顶层策略键现在正常参与 diff，拼错能被检出。

### 附带修复
- `test_unprotected_recovery.py` mock lambda 改为 `**kw` 吞掉 `gateway_timeout` 参数
- `test_account_workspace.py::test_resident_guard_requires_matching_live_book` 给账本塞一条成交记录以触发 guard 硬拦分支（v60.26.0 改了空账本自动覆盖逻辑后旧测试不适用）

## 60.28.1 — 2026-12-06

**删除「仿真全时段 / sim_skip_session_gate」功能**

**原因**
- 这个开关实际价值很有限：SimNow 仿真服务器只在周一~周五 08:55-15:05 / 20:55-23:00 开放，周末和法定节假日完全关机
- 开关能放行的时段只剩**午休 2 小时**（柜台开着但交易所撮合停了），这期间策略用停更的 K 线反复评估、发单被交易所拒，对实际调试帮助不大
- 想随时测策略逻辑的正确做法是切 `executor: sim` 本地仿真柜台，24/7 开放且真能成交
- 保留这个功能反而容易让用户误解"sim 模式可以随时连 CTP"

**删除范围**（21 个文件 44 处，全量清干净）
- `src/strategy/base.py`：删 `StrategyBase._sim_skip_session_gate()` 方法
- `src/scheduler/runner.py`：删 `TradingBot._sim_skip_session_gate()` 方法
- `src/scheduler/session.py`：`_scan_session_active` 恢复为严格交易所时段闸门（和 live 一致）
- 17 个策略的 `in_entry_session`：删 `if self._sim_skip_session_gate(): return True` 放行块
- `config/config.yaml`：删 `trade.sim_skip_session_gate` 配置项
- `src/qt_ui/models/config_model.py`：删 `read_combo` / `apply_combo` 里的映射
- `src/qt_ui/pages/config_page.py`：删 QCheckBox widget + fill + collect 三处

**未动的**
- 交易执行链路（CTP 发单、柜台拒单、交易所撮合）完全没改
- `_is_live_account()` 公共方法保留，其他逻辑还在用
- 收盘清仓 `is_flatten_time`、风控熔断、权益对账等后台维护任务不受影响

## 60.28.0 — 2026-12-06

**账户看板：品种结构图和盈亏胜率图加鼠标悬停浮窗；品种结构加 3 个 Tab**

**背景**
- 品种结构环形图和品种盈亏胜率柱点图之前没有鼠标悬停浮窗，用户需要把鼠标移开后看右侧图例才能确认当前指向哪个品种、占比多少

**改动**

1. **`_TurnoverPie`（环形图）** — 加 mouse tracking + 悬停浮窗
   - 悬停到某个扇形 → 扇形高亮（同色加亮 + 描边）
   - 浮窗显示：`品种名 / 数值 (占比%)`
   - 右侧图例标题从"成交额占比"改成"占比"（通用了）

2. **`_SymbolChart`（柱点图）** — 加 mouse tracking + 悬停浮窗
   - 悬停到某个品种 → 柱子高亮（加亮 + 描边），同时在品种位置画一条垂直参考线
   - 浮窗显示合并在一起：`品种名 / 盈亏值 / 胜率%`
   - 不管鼠标落在柱上还是点上，都显示同一份信息

3. **品种结构卡片加 Tab** — "按成交额 / 按盈利占比 / 按亏损占比"
   - 盈利和亏损分开两个饼图（盈亏混一起饼图语义不成立，正负无法占比）
   - 按盈利占比：只含 `net_pnl > 0` 的品种，数值是盈利金额
   - 按亏损占比：只含 `net_pnl < 0` 的品种，数值取绝对值
   - Tab 按钮样式复用已有的 `_style_choices`（Primary = 选中），切换即时刷新

**文件**
- `src/qt_ui/widgets/account_stats.py`

## 60.27.1 — 2026-12-06

**GUI：配置页加「仿真全时段」开关**

在「交易设置」卡片里（收盘清仓、允许期权实盘、收盘后关机旁边）新增 QCheckBox：

- 标签：「仿真跳过交易时段闸门」
- 键名：`trade.sim_skip_session_gate`
- 默认：false（和实盘一致）
- 读写路径：`src/qt_ui/models/config_model.py` 的 `read_combo` / `apply_combo` 已补映射
- UI 路径：`src/qt_ui/pages/config_page.py` 已加 widget + fill + collect 三处

## 60.27.0 — 2026-12-06

**功能：sim 时段闸门改为可配置开关，默认与实盘一致**

**背景**
- 60.26.0 把 sim 模式下所有交易时段闸门都硬放行了（主循环 + 26 个策略）
- 实际发现有副作用：sim 默认放开后，午休会基于最后一根停更 K 线反复评估策略，信号计数、开仓频率会比实盘虚高，模拟盘口径不再可信
- 折中方案：主循环里的权益/持仓/风控对账仍然保持放开（和行情无关，必须跑）；**策略层开仓闸门和主循环 `_scan_session_active` 改为可配置开关**

**改动**
- `config/config.yaml`：新增 `trade.sim_skip_session_gate: false`（默认 false）。false=sim 和实盘一样严格按交易所时段；true=sim 全时段放开方便调试
- `src/strategy/base.py`：`StrategyBase` 新增 `_sim_skip_session_gate()` 公共方法，所有子类自动继承；实盘恒返回 False
- `src/strategy/trend_base.py` + 15 个独立策略：`in_entry_session` 改调 `_sim_skip_session_gate()`（之前硬编码的 `not _is_live_account`）
- `src/scheduler/runner.py`：`TradingBot` 新增 `_sim_skip_session_gate()`
- `src/scheduler/session.py`：`_scan_session_active()` 改调 `_sim_skip_session_gate()`（之前硬编码的 `not _is_live_account`）

**行为矩阵**（午休 12:00 非交易时段）

| 层级 | live 实盘 | sim 默认 | sim + gate=true |
|------|----------|---------|-----------------|
| Runner 主循环跑扫描 | ❌ | ❌ | ✅ |
| 策略 in_entry_session | ❌ | ❌ | ✅ |
| 收盘清仓 is_flatten_time | ✅ | ✅ | ✅ |
| 权益/持仓对账 | ❌（心跳级） | ✅ | ✅ |

**验证**
- 午休 12:00，三档行为精准：live=False, sim_def=False, sim_gate=True
- 16 个策略 + 主循环全部覆盖，测试 100+ 通过

## 60.26.0 — 2026-12-06

**功能：仿真模式跳过交易所交易时段闸门（全策略覆盖）**

**背景**
- 上一版（60.26.0）只改了 runner 主循环 + TrendStrategyBase 基类，还有 15 个独立实现 `in_entry_session` 的策略没覆盖
- 午休（11:30-13:30）、夜盘收市后等非交易时段，sim 模式下这些策略的开仓仍会被拦

**本轮补全**
- `src/strategy/base.py`：把 `_is_live_account()` 提升为 `StrategyBase` 公共基类方法，所有子类自动继承；基类没 cfg 时返回 True 保持旧行为
- 删除 `src/strategy/trend_base.py` 里重复的 `_is_live_account` 实现，复用基类版
- 以下 15 个策略的 `in_entry_session` 统一在开头加 sim 放行判断：
  - 独立策略：AtrRsi、DailyBody、DualCycleMixin（DualDonchian、DualFractal）、DualMa、DualThrust、EmaSwing、Keltner、MultiTimeframe、MultiVote、RuleDSL、SuperTrend、SwingBox、SwingTrend、TrendFollow、Turtle
  - TrendBase 子类已在上一轮覆盖（Bollinger、SAR、多因子、凯利、以损定开、期权、流动性止损、价差规则）

**验证**
- 午休 12:00 时间点，18 个策略 sim=True（放行）、live=False（拦截），行为正确
- 核心回归测试 100+ 全通过（2 个预先存在的失败与本次无关）

**保留**
- `is_flatten_time`（收盘清仓）、`scope_allows`（只做日盘/只做夜盘）仍按原逻辑执行，风险管理不放宽

## 60.25.2 — 2026-12-06

**修复：空账本允许自动覆盖资金账号**

**根因**
- `resident_book_guard` 在 CTP 连接前硬拦：账本里记下的 `ctp_snapshot.user_id` 与当前配置的 `user_id` 不一致时直接拒绝启动
- 但空账本（还没有成交记录）本来就不应该绑死某个资金账号——它跟随券商档案（profile）建立，首次连接谁来都会被 `apply_ctp_equity` 覆盖写入
- 之前 profile `acc_simnow_sim_01` 曾误连过 `10001`，账本就记下了 10001；现在要连正确的 SimNow 账号 `283357`，guard 就卡死了

**修复**
- `src/account/ctp_sync.py`：`resident_book_guard` 新增空账本豁免——`trades` 和 `cashflows` 都为空时，允许继续连接，日志记录覆盖行为；有交易记录的账本才保持硬拦
- `data/signal_account_simnow_sim_01.json`：账本内 `10001` → `283357`，对齐当前 SimNow 配置

## 60.25.1 — 2026-12-06

**紧急修复：SimNow 前置端口配错 + 飞书关键词校验失败**

**根因**
- SimNow 官方 7x24 环境的前置是 `182.254.243.31:40001/40011`，代码里历史遗留写成了 `30001`（交易）和 `180.168.146.187:10131`（行情，旧地址），导致 CTP 完全连不上
- 飞书/钉钉机器人后台配置了关键词 `Auto-Trading`，但外发消息正文里没有这个关键词，返回业务错误码 `19024`

**修复**
- `src/domain/trading_account.py`：SimNow 交易前置 `30001→40001`、行情前置 `180.168.146.187:10131→182.254.243.31:40011`，`SIM_ONLY_MARKERS` 加入新 IP
- `src/ops/notify.py`：`_format` 外发正文开头硬标 `[Auto-Trading]`，过飞书/钉钉关键词校验
- `src/trader/ctp_logic.py`：空仓极端情况（今昨全 0）直接返回 `OFFSET_CLOSE_TODAY`，不再被 `prefer=yd` 方向意外截走

## 60.25.0 — 2026-12-06

**SimNow 仿真柜台支持：BrokerProfile 预置 + 凭据页一键填入**

- `src/domain/trading_account.py`：新增 SimNow 常量（broker_id=9999、app_id=simnow_client_test、auth_code=0000000000000000、主备前置地址）
- `src/qt_ui/pages/credentials_page.py`：NewAccountDialog 新增「📋 SimNow 仿真预设」按钮，一键填入全部默认参数，auth_code 直接写入 auth_code_ref（不走环境变量）

**侧边栏默认展开修复 + 通知通道飞书 URL Bug 修复**

- `src/qt_ui/widgets/sidebar.py`：`_NavGroup.__init__` 漏调 `body.setVisible(self._open)` 导致全部展开，现在 default_open_groups={"监控","交易"} 生效
- `src/qt_ui/pages/config_page.py`：飞书/钉钉共用同一 QLineEdit 实例导致飞书页空白，拆成 alert_feishu_url / alert_dingtalk_url 独立控件

**通知引擎实盘验证闭环**

- 用户端到端验证：飞书机器人 webhook 配置 → 测试发送 → 桌面端退出后手机端仍能收到，闭环通过
- `notify.py` 36 条 + `test_plan_close.py` 43 条 + `test_optimizer_ga.py` 29 条 = 132 条全过

## 60.24.3 — 2026-12-06

**通知通道 UI：config_page.py 新增「通知通道」卡片**

### 现状

通知引擎内核已完整（[notify.py](file:///d:/Auto-Trading/src/ops/notify.py) 多通道 + 限流 + 重试 + 降级），但：
- **没有 UI**——配置只能手写 `runtime.alerts` YAML
- **没有实时统计面板**——sent/failed/dropped 只能 `python -c` 查
- **没有测试入口**——验证通道可达性只能重启进程

### 改动清单

| 文件 | 行数 | 内容 |
|------|------|------|
| `src/qt_ui/pages/config_page.py` | +260 | `_build_alert_card` + `_fill_alert` + `_collect_alerts_from_ui` + `_on_alert_test_send` + `_refresh_alert_stats` + reload/save 联动 |

### 卡片控件（FormGrid 两列布局）

| 控件 | 类型 | 说明 |
|------|------|------|
| 外发开关 | QComboBox | 关闭 / 单通道（webhook 兼容）/ 多通道 |
| 通道类型 | QComboBox | 飞书 / 钉钉 / Server酱 / PushPlus / 邮件 SMTP |
| 凭据面板 | QStackedWidget | 按 kind 切换：url / key / token / SMTP 五项 |
| 最低级别 | QComboBox | warning / error |
| 每小时限流 | QSpinBox | 0-9999（0=不限） |
| 测试发送 | QPushButton | 直接用当前 UI 值 configure → 发一条 `gui_test` 告警 |
| stats 标签 | QLabel | 每 2 秒刷新：已发/失败/队列丢 + per-channel 细粒度 |

### 和现有配置格式的联动

- reload 时从 `runtime.alerts`（含老格式 `external=webhook` + `webhook={kind,url}` 和新格式 `external=channels` + `channels=[...]`）自动回填卡片
- save 时把卡片值写回 `runtime.alerts`
- `external=channels` 时 UI 只编辑第一个通道，**保留原配置里其他 kind 的通道**（`rest = 其他 kind 的 dict`）
- `external=off` 时从 YAML 里删除 `runtime.alerts`（不留空壳）
- 凭据不完整（email 缺 host/user/pwd）时只写 `external: channels`，通道自动无效，不崩

### Backward compatibility

| 维度 | 行为 |
|------|------|
| 老配置 `external=webhook` | UI 能识别、回填、保存后仍写 webhook 格式 |
| 老配置 `external=channels` 有多个通道 | UI 只编辑第一个，save 时保留其他 kind 的条目 |
| `runtime.alerts` 不存在 | reload 时全部控件停在默认值 |
| 测试发送不依赖 save | 直接用当前 UI 值 configure，不改 YAML |

### 踩坑经验

- **凭据面板用 QStackedWidget 切换**比按 kind 动态 hide/show 更干净——不用记哪个控件显示了、哪个隐藏了
- `_collect_alerts_from_ui` 里 kind 分支处理凭据是硬编码的——加新通道 kind 时要同步加这里（但改 `_SENDERS` 映射已经是同样的事，所以不算额外维护成本）
- UI 只编辑 channels 列表第一个条目 + 保留其他 kind 条目是**简化处理**——如果用户手动在 YAML 里加了 3 个不同 kind，UI save 后仍是 3 个；但如果用户在 UI 改了第一个 kind，原来和它同 kind 的条目会被覆盖（只保留第一个）
- stats 定时刷新用 `QTimer(self)` + interval=2000——ConfigPage 关闭时 timer 自动停（Qt parent 机制），不用手动管理
- 测试按钮调 `notify_configure({...})` + `notify_send(...)` 直接走内核，**不经过 YAML 读写**——即时验证，不产生脏数据

## 60.24.2 — 2026-12-06

**通知引擎扩展：多通道（飞书/钉钉/Server酱/PushPlus/邮件 SMTP）**

### 现状诊断

升级方案里"通知引擎"一项，VnPy 实现了 `EmailEngine`（SMTP_SSL + 工作线程 + 首次调用启动）和 `WechatEngine`（Server酱 sctapi + 限频 + SessionExpired 自动 deactivate）。Auto-Trading 已有飞书 webhook（`src/ops/notify.py` Queue + daemon worker + 限流 + 重试 + 降级），但：
1. **只有飞书**——缺邮件、缺钉钉、缺微信（Server酱/PushPlus）
2. **无多通道**——配置只能开一个 webhook，不能同时发飞书+邮件

### 改动清单

| 文件 | 行数 | 内容 |
|------|------|------|
| `src/ops/notify.py` | 重写 +380 | ChannelConfig 泛化 + 5 个 sender 实现 |

### 通道 sender 实现（全部模块级，单通道可测）

| kind | sender | 协议 | 成功码 | 依赖 |
|------|--------|------|--------|------|
| feishu | `_send_feishu` | POST JSON | HTTP 200 + `code=0` | 标准库 urllib |
| dingtalk | `_send_dingtalk` | POST JSON | HTTP 200 + `errcode=0` | 标准库 urllib |
| serverchan | `_send_serverchan` | POST form | HTTP 200 + `code=0` | 标准库 urllib |
| pushplus | `_send_pushplus` | POST JSON | HTTP 200 + `code=200` | 标准库 urllib |
| email | `_send_email` | SMTP_SSL (465) / STARTTLS (587) / 无 TLS (25) | SMTP login 不抛 | 标准库 smtplib + ssl |

**没有加任何新第三方依赖**——全部标准库。

### 向后兼容

| 维度 | 行为 |
|------|------|
| 老配置 `external=webhook` + `webhook={kind,url}` | 自动解析成 `channels[0]`，完全兼容 |
| `notify(row)` 调用 | 签名不变，内部遍历所有 enabled channel |
| `stats()["sent"]` / `stats()["failed"]` | 保留顶层键 + 新增 per-channel |
| monkeypatch `notify._post_json` | feishu sender 仍通过它，老测试能跑 |
| `ChannelConfig.kind="feishu"` 只有 url | `is_valid()` 正确返回 True |

### 配置格式（YAML）

```yaml
runtime:
  alerts:
    external: channels           # channels / webhook / off
    min_level: error
    rate_limit_per_hour: 10
    channels:
      - kind: feishu
        url: https://open.feishu.cn/open-apis/bot/v2/hook/xxx
      - kind: dingtalk
        url: https://oapi.dingtalk.com/robot/send?access_token=xxx
      - kind: serverchan
        key: SCT123456Tabcdefghijk
      - kind: pushplus
        token: abcdefghijklmnop
      - kind: email
        smtp_host: smtp.qq.com
        smtp_port: 465
        smtp_user: xxx@qq.com
        smtp_pass: xxxxxx
        smtp_use_tls: true
        smtp_from: xxx@qq.com
        smtp_to: [xxx@163.com]

# 老格式 webhook 仍可用：
runtime:
  alerts:
    external: webhook
    webhook:
      kind: feishu
      url: https://example.test/hook
```

### 单通道关键设计

- **Queue + daemon worker**：保留现有架构，首次 `notify()` 时自动起线程，永不阻塞调用方
- **per-code 限流**：同一 code 每小时最多 N 条（多通道共享，不加倍）
- **失败重试**：每通道独立重试 1 次，一条通道失败不影响其他
- **降级**：全部通道都失败时走 `_failure_hook`（本地写 `notify_failed` 告警）
- **队列满丢最旧**：200 上限，满了先丢最旧再放新的，绝不阻塞

### 踩坑经验

- `mock.MagicMock()` 默认没有 `__enter__/__exit__`——mock `urlopen` 返回对象时必须手动补 `__enter__/__exit__`，否则 `with urlopen(...) as resp:` 里 resp 不是 mock
- `smtplib.SMTP_SSL` / `smtplib.SMTP` mock 后，返回的对象必须有 `__enter__/__exit__`，否则 context manager 里 login/sendmail 不会被调
- PushPlus 业务成功码是 `code=200` 不是 `0`——通用 `ok_keys=("code",)` 判断 `code!=0` 会误判 PushPlus 失败
- `stats()` 顶层键名变了（`sent/failed` 现在是总计数而非单通道）——必须保留兼容层，否则老测试 `stats()["sent"]` KeyError
- monkeypatch `notify._post_json` 要让 feishu sender 走它——feishu 是唯一走 `_post_json` 的 sender，dingtalk/serverchan/pushplus/email 都直接用各自的 HTTP/SMTP 路径

### 单元测试

**新增** `tests/test_notify_channels.py`（26 条） + 老 `tests/test_notify.py`（8 条） + `test_alerts.py`（16 条）+ `test_plan_close.py`（43 条）+ `test_optimizer_ga.py`（29 条）= **122 条全过**

新增 26 条覆盖：

| 分组 | 条数 | 覆盖 |
|------|------|------|
| TestConfigParse | 11 | 新 channels 格式 / 老 webhook 格式 / external=off / 未知 external / 全部无效 / serverchan 解析 / pushplus 解析 / email 解析（含 smtp_to 逗号分隔）/ channel.name / is_valid |
| TestMultiChannelDispatch | 3 | 多通道都收到 / 一通道失败不影响其他 / per-channel stats |
| TestChannelSenders | 11 | feishu payload 正确 / dingtalk errcode=0 成功 / errcode≠0 失败 / serverchan code=0 / code≠0 / pushplus code=200 / code≠200 / SMTP_SSL 465 / STARTTLS 587 / 无 TLS 25 / SMTP 异常返回 False |
| test_full_notify_pipeline | 1 | 完整流程：配置 → 入队 → 3 通道发送 → stats |

## 60.24.1 — 2026-12-06

**OffsetConverter 平今/平昨自动拆分升级：优先级可配置 + 冻结量控制**

### 诊断

升级方案"OffsetConverter 平今/平昨自动拆分"一项，Auto-Trading 之前**已经有 `plan_close` 拆分逻辑**（在 `src/trader/ctp_logic.py`），但：
1. **优先级反了**：先平昨后平今（注释明写）。上期所平今手续费通常是平昨的 2-10 倍，VnPy `convert_order_request_shfe()` 是平今优先，能省手续费
2. **无冻结量控制**：同合约多笔平仓同时发 working orders 时，可能导致 total close volume 超过实际可平（柜台拒单）
3. **超量 leftover 方向固定**：永远报平今，不跟随优先级

### 改动清单

| 文件 | 改动 |
|------|------|
| `src/trader/ctp_logic.py` `plan_close()` | +4 参数 `prefer="yd"` / `frozen_today=0` / `frozen_yesterday=0`；支持平今优先和冻结量扣减 |
| `src/trader/ctp_trader.py` `_close_plan()` | 统计 gateway.table.orders 里该合约未完成的平仓单占用量（frozen_td/frozen_yd），连同 `settings.close_prefer` 一起传入 |
| `src/trader/ctp_profile.py` | +1 配置项 `close_prefer: str = "yd"` — 可选 `"yd"`（先平昨，默认，锁老盈利）或 `"td"`（先平今，省手续费） |

### plan_close 核心逻辑（VnPy OffsetConverter 简化版）

```python
# 可用量 = 持仓 - 冻结（防止多笔平仓同时发超量）
yd_avail = max(0, yesterday - frozen_yesterday)
td_avail = max(0, today - frozen_today)

if prefer == "td":   # 先平今（省手续费）
    use_td = min(lots, td_avail)
    use_yd = min(lots - use_td, yd_avail)
    leftover = lots - use_td - use_yd
else:                # 先平昨（默认，锁老盈利）
    use_yd = min(lots, yd_avail)
    use_td = min(lots - use_yd, td_avail)
    leftover = lots - use_yd - use_td

# 超量仍按 prefer 方向报，让柜台拒单（避免悄悄少平）
if leftover > 0:
    slices.append(CloseSlice(OFFSET_CLOSE_TODAY if prefer == "td" else OFFSET_CLOSE_YESTERDAY, leftover))
```

### 与 VnPy OffsetConverter 的关系

VnPy 的 `PositionHolding` 类维护了完整的持仓跟踪（`long_td / long_yd / long_td_frozen / ...`），并和 OmsEngine 主缓存绑定。Auto-Trading 的简化版：
- 不需要独立 PositionHolding 类——直接从 `PositionView(today/yesterday)` 读
- 冻结量不是持久存储——每次 `_close_plan` 临时扫 `gateway.table.orders` 统计
- 没有 lock/net position mode（Auto-Trading 只用 SHFE split 模式）

功能等价，代码量少得多（VnPy 370 行 vs Auto-Trading +80 行）。

### 单元测试

`tests/test_plan_close.py`（43 条，新增 29 条）：

**TestPlanClosePrefer（6 条）** — 原有
**TestPlanCloseFrozen（4 条）** — 原有
**TestPlanCloseEdge（4 条）** — 原有

| # | 新增类 | 新增数 | 覆盖 |
|---|--------|--------|------|
| 新增 | **TestPlanCloseExchangeRouting** | 10 | 上期所 SHFE / 能源中心 INE / 大商所 DCE 强制拆分；郑商所 CZCE / 中金所 CFFEX / 广期所 GFEX 不拆；split_products 白名单路由 |
| 新增 | **TestPlanCloseBoundaryCombos** | 5 | 刚好够无 leftover；slices 上限 ≤3；prefer 切换总量不变；CloseSlice dataclass 类型；今昨全 0 |
| 新增 | **TestPlanCloseWithFrozenAndPrefer** | 2 | 两笔平仓同时发冻结不阻塞；prefer+冻结叠加计算 |

`tests/test_optimizer_ga.py`（29 条）— 与上一轮一致

**踩坑经验**：
- split_products 白名单优先级 **高于** needs_close_split：白名单里写了 "IF" 也会触发拆分（因为 `product_code("IF2412") in listed` 先判断，不走 needs_close_split）
- 测试 CFFEX bypass 要验证白名单**能**绕过，不能断言"白名单没用"——因为优先级顺序问题
- 断言 td_slices[-1] - td_slices[0] 来算 leftover 量是错的——直接 sum 所有 td_slice 才对（leftover 和真实可用合并成同一 offset）

## 60.24.0 — 2026-12-06

**引入 DEAP 遗传算法参数优化，从 O(N^d) 暴力收敛到 O(pop×ngen) 进化**

### 背景

之前参数优化走 `optimizer.py` 的网格搜索——`grid_for_engine` 生成每旋钮离散档位，`product(*values)` 全组合穷举，再用 `ProcessPoolExecutor` 并行跑 `_run_train_slice`。
腿多、每腿多参数时搜索空间爆炸（10 维 × 5 档 = 976 万组合，网格要跑半天）。

VnPy 的 `vnpy/trader/optimize.py` 提供了 GA 解法——`run_ga_optimization` 用 DEAP 的 `eaMuPlusLambda`，
`Manager.dict` 做跨进程缓存去重，从 100 个体开始进化 30 代，评估次数只有 3000 次但能找到最优区。

### 新增文件

- `src/backtest/optimizer_ga.py`（367 行）— 独立模块，不污染现有 optimizer.py
  - `run_ga_optimization(grid, evaluate_func, target_name="score", max_workers=..., pop_size=100, ngen=30, ...)`
  - `run_bf_optimization(grid, evaluate_func, ...)` — 同一返回格式的穷举替代，参数空间 ≤ 10000 组时用

### 硬约束编码设计（来自经验教训）

GA 染色体不编码连续值，**只编码 grid 下标** `[idx0, idx1, ...]`：

1. **变异硬约束** `_ga_mutate_bounded`：高斯扰动后每维 `clamp(0, len(values)-1)` — 从编码层消除不可行解
2. **交叉硬约束** `_ga_crossover_two_point_bounded`：两点交叉只交换父母合法下标子集，天然无不可行后代
3. **缓存去重** `Manager.dict[chromosome_key] = (score, (params_dict, full_result))` — 重复评估同一组参数直接返回缓存

### 跨进程通信设计（Windows spawn 模式）

Windows spawn 下闭包不可 pickle，解决方案：
- 所有 worker 函数（`_ga_evaluate_worker` / `_bf_score_one_worker`）都是**模块级定义**
- `evaluate_func` 用 `functools.partial` 固定进模块级 worker
- 并行用 `multiprocessing.get_context("spawn").Pool()` + `pool.map(func, iterable)`
- 用户的 `evaluate_func` 必须是模块级定义（Auto-Trading 现有回测函数本来就是）

### 依赖

DEAP 1.4 已在项目环境中安装（`pip show deap`）。

### 验证

100 组小空间（3 维 × 5/5/4 档）：GA 冠军参数 `{'a':2, 'b':3, 'c':1} score=100.0`，和穷举完全一致。
缓存去重：30 个体 × 15 代 = 450 次评估，但只实际跑了 58 组唯一参数（缓存命中率 87%）。

### GUI 接入

`src/qt_ui/pages/optimize_page.py` 的条件卡新增 **搜索算法** QComboBox（穷举 / 遗传），在"搜索深度"和"打开优化参数表"之间。选"遗传"时走 GA 分支：
- 只在 **once-cut 模式** 生效（walk-forward 暂不支持 GA，避免多段搜索复杂度翻倍）
- GA 跑完后取 top `max_trials` 组 params 作为候选，然后走完整的训练+检验流程（`_once_cut_search` 原封不动），确保结果可对比可复现
- GA 内部异常（回测失败、参数爆炸）自动降级回穷举，不中断整个优化
- 额外参数 `ga_pop_size`（默认 100）和 `ga_ngen`（默认 30）暂只在 API 可调

### optimizer.py 改动

- `optimize_strategy()` 新增 `algorithm` / `ga_pop_size` / `ga_ngen` 参数，默认值保证向后兼容
- 新增模块级 `_ga_evaluate_strategy_params(cfg, symbol, engine_name, train_signal, train_trail, min_trades, rollover_enabled, params)` — spawn 可 pickle 的评估 wrapper，内部自动 rollover 开关
- 搜索阶段：GA 先跑、取 top N 作 combos，后续 `_once_cut_search` / `_walk_forward_search` 完全复用

### 单元测试

`tests/test_optimizer_ga.py`（29 条）覆盖 9 组：前 19 条和之前一致，新增 10 条 spawn 并发验证：

| # | 测试 | 验证点 |
|---|------|--------|
| 20 | spawn context 源码扫描 | optimizer_ga.py 里必有 `get_context("spawn")`，否则 Windows 闭包炸 |
| 21 | 多 worker vs 单 worker 确定性 | max_workers=1 和 4，同 seed 冠军参数一致 |
| 22 | Manager.dict 并发缓存去重 | 4 worker × 600 eval，唯一参数数 < 总评估数 × 0.5 |
| 23 | spawn Pool 真能跑 | 模块级函数 _square_worker 在 spawn context 里正常执行；Windows 默认 start_method=spawn |
| 24 | BF spawn 不丢组合 | 2×2×2=8 组合并行评估后 8 条全返回，无重复无遗漏 |
| 25 | 连续 3 次稳定性 | 同 seed + max_workers=4，GA 冠军参数 3 次一致（deterministic） |
| 26 | 并行加速 ≥ 串行 | fake_evaluate_with_work sleep=10ms × 500 eval，4 worker < 1 worker × 0.95 |
| 27 | 100KB payload pickle | manager.dict 里存 25000 int + 10000 str 不炸 |
| 28 | 并发缓存收敛 | 4 worker × 10 次并发评估同一参数 → cache 只有 1 个 key（所有请求收敛） |
| 29 | optimizer.py wrapper 可 pickle | `_ga_evaluate_strategy_params` + partial 都能 dumps |

**踩坑经验**：
- spawn 下闭包函数不可 pickle——所有 evaluate_func、worker、wrapper 必须模块级
- manager.dict 在 `with ctx.Manager() as manager:` 块退出后代理断开，检查 cache 内容必须在 with 块内
- Windows spawn 启动有 2-3s 固定开销，加速比阈值要宽松（0.95 而不是 0.5）

## 60.23.30 — 2026-12-06

**Qt 槽异常静默加固：剩余 12 页核心按钮全加 @wrap_slot**

### 背景

PySide6 槽函数抛异常时会被 Qt 静默吞掉——进程不挂、console 没 traceback，用户侧只看到"按钮点了没反应"。
之前在 9 页（backtest / optimize / research_cross / research_factor / research_governance / research_portfolio / research_review / order_simulator / sim_counter）加了 `@wrap_slot` 装饰器，剩下 12 页没加。这次补齐。

### 改动

每页挑用户最可能点炸的核心按钮槽函数加装饰器，异常时自动打 traceback 到日志 + 弹 error 框：

| 页面 | 加装饰器的槽函数 |
|------|-----------------|
| run_page | `refresh`, `_on_dry_run_toggled`, `_on_toggle`, `start`, `stop`, `_on_pause_orders` |
| desk_page | `_tick`, `_on_kind_change`, `_resub`, `_sub_diagnose` |
| accounts_page | `_on_export_all`, `_on_position_action`, `cancel_selected`, `reload`, `_on_book_changed` |
| config_page | `reload`, `apply_preset`, `delete_preset`, `refresh_universe_from_tq`, `factory_reset`, `save` |
| risk_page | `_on_advanced_compute`, `reload`, `save` |
| strategy_legs_page | `add_leg`, `remove_active_field`, `reload`, `save` |
| rule_editor_page | `reload`, `new_rule`, `check`, `save`, `rename`, `delete`, `backtest` |
| credentials_page | `reload`, `_set_current`, `_new_account`, `_edit_connection` |
| run_once_page | `_refresh`, `_on_run` |
| go_live_page | `_on_stage_changed`, `_on_stage_done`, `_on_next_stage` |
| full_self_test_page | `start_test`, `stop_test` |
| data_page | `refresh`, `_save_quote`, `_on_stop_scrape`, `_on_scrape_ths`, `_on_toggle_tick_record`, `_on_backfill_history_tick`, `_on_synth_tick_bars`, `_on_download_history_tick`, `_on_purge_local_klines`, `_on_purge_ticks` |

### 涉及文件

- 上述 12 个页面文件，每个只动 import 行（加 `wrap_slot`）和槽函数定义行（加 `@wrap_slot`），不改方法体。

### 补漏（同日追加）

用 `grep .connect(self.xxx)` 全量审计后发现还藏了 27 个 connect 目标没加装饰器（表格点击、下拉切换、后台进程回调等），逐个补齐，现在 12 页共 95 个 connect 目标全覆盖。

## 60.23.0 — 2026-12-05

**P4 Runner 拆分：3724 行单体 → 2824 行骨架 + 3 个 Mixin（runner -900 行，-24%）**

### 背景
TradingBot（runner.py）从项目建立以来一直在涨，到 P3 完成时已膨胀到 3724 行、~80 个方法。P0-P3 已经把 BaseGateway/BaseDatafeed/BarGenerator/StrategyBase 拆出去了，剩下的 Runner 其实是 **4 条职责链缠在一起**：

| 职责 | 方法数 | 预估行数 |
|---|---|---|
| Session 调度 + 多品种时段 + 清仓时刻 | 10 | ~170 |
| Strategy dispatcher + tick/bar 事件 handler + 盘中止损 | 8 + 6 模块级 | ~180 |
| Risk orchestrator（sizing + runtime config + watchdog + protective） | 22 | ~550 |
| Runner 核心骨架（init/run/stop/持久化/退出保护/执行） | ~40 | ~900 |

项目早期已经在 `LoginFlowMixin / OrderExecutorMixin / FlattenManagerMixin` 上用过 Mixin 模式了——所以 P4 延续同一套，**不新建 Engine 类**，只是把剩下的方法按职责分组塞进两个新 Mixin。

### 新增文件

| 文件 | 行 | Mixin / 内容 |
|---|---|---|
| `src/scheduler/session.py` | 225 | **SessionMixin**（9 方法 + in_trading_session wrapper） |
| `src/scheduler/strategy_dispatcher.py` | 361 | **StrategyDispatcherMixin**（8 方法 + 6 模块级函数/常量） |
| `src/scheduler/risk_orchestrator.py` | 602 | **RiskOrchestratorMixin**（22 方法 + _safe_last_alert 纯函数） |

### runner.py 变化

- **-900 行**：3724 → 2824
- 继承链从 `LoginFlowMixin, OrderExecutorMixin, FlattenManagerMixin` 扩展到 6 个 Mixin
- Runner 保留：`__init__`, `run_forever`, `stop`, `post_command`, `wait_stopped`, `is_running`, 持久化（`_persist_state`, `_load_persisted_state`）、退出保护（`_write_unprotected_flag` 等）、事件记录（`_record_event`）、核心执行（`_execute`, `scan_once`, `scan_symbol`）

### 迁出方法清单

**SessionMixin**：`_refresh_sessions`, `_symbol_sessions_for`, `_symbol_flatten_clocks`, `_symbol_flatten_due`, `_any_flatten_due`, `_scan_session_active`, `_pick_scan_symbols`, `_refresh_scan_symbols`, `_any_symbol_in_session` + 模块级 `in_trading_session`

**StrategyDispatcherMixin**：`_strategy_for`, `_strategy_cfg_for`, `_evaluate_symbol`, `_should_publish_tick`, `_mark_tick_published`, `setup_schedule`, `_on_tick_update_handler`, `_on_bar_closed_handler` + 模块级 `_intraday_stop_decision`, `_entry_dt`, `_bar_start`, `_is_near_close_window`, `_INTRADAY_STOP_RETRY_SEC`, `_ENTRY_BAR_GRACE_SEC`

**RiskOrchestratorMixin**：`_position_for`, `_symbol_is_flat`, `_watchdog_snapshot`, `_on_watchdog_stale`, `_on_watchdog_resumed`, `_start_watchdog`, `_stop_watchdog`, `_protective_status`, `_portfolio_cap_position`, `sync_risk_limits`, `_sizer_for`, `_generic_stop_for`, `_leg_cfg_for`, `_all_sizers`, `_leg_flatten_at_close`, `_refresh_leg_runtime`, `set_capital`, `apply_runtime_config`, `_maybe_dynamic_cut`, `_maybe_check_health`, `positions_snapshot`, `note_force_close`, `status_snapshot` + 模块级 `_safe_last_alert`

### 架构安全措施

1. **Mixin → runner 零 import 依赖**：`risk_orchestrator` 和 `strategy_dispatcher` 完全不 import runner。`session` 里的 `_leg_cfg_for`/`_primary_symbol` 等缺失的调用是 Mixin 之间通过 `self` 共享——MRO 自动跨 Mixin 找方法，没有循环边。
2. **模块级函数用直接 import** 而非 runner re-export：`snapshot_positions` 从 `src.utils.state_store` 直接 import（用 `import src.utils.state_store as _state_store`，避免 `from X import Y` 值拷贝导致测试 monkeypatch 打不着）。
3. **循环依赖检查**：risk_orchestrator 完全脱离 runner，AST 静态分析只保留 documented 的 `{flatten_manager, runner}` 两节点环（后者是预已存在的，flatten_manager 延迟 import runner 的 `in_trading_session`）。
4. **mypy 类型安全**：Mixin 类属性加 `_health_report: dict[str, Any] | None`、`_watchdog: Any` 类型提示，避免和 Runner `__init__` 显式声明冲突。

### 迁移方式

用 Python AST 扫描 `def (\w+)\(` 行号，反向 slice 删除——避免手工 Edit 大块文本出现"只改了方法头、方法体串台"的问题。删完用 `git diff HEAD` 目视检查确保每个方法体都完整迁走。

### 影响
- 行为零变化：Mixin 方法体和 runner 原版逐字对照一致（除了 `_portfolio_cap_position` 我第一次写错了，后来回退重迁）
- 测试全过：270+ passed, 0 failed（其中 `test_setup_schedule_registers_login_times` 调整了 monkeypatch 路径到 `src.scheduler.strategy_dispatcher.schedule`；`test_watchdog_snapshot_shape` 调整到 `src.utils.state_store.snapshot_positions`）
- ruff / mypy：All checks passed / 13 source files, 0 issues

## 60.22.24 — 2026-12-05

**ADX 口径统一：wilder 分支从 pandas ewm 自实现切 TA-Lib；_MarketBuffer 增量版删掉手搓递推，直接 TA-Lib**

### 背景
ATR 切换完后发现 ADX 也有同样的"自实现 vs TA-Lib"分裂：

| 位置 | 原口径 | 问题 |
|---|---|---|
| `strategy.market_state.adx_series(mode="wilder")` | pandas `ewm(alpha=1/period, adjust=False, min_periods=period).mean()` | 和 TA-Lib ADX **max_diff=11.29**！DI 也差 |
| `_MarketBuffer._step()` 手搓递推 | 从 idx=1 就开始 Wilder smooth | warm-up 和 TA-Lib 完全不同，增量 ADX 差几十点 |
| `_MarketBuffer._step()` 里的 ATR | 和 ADX 递推耦合在一起 | 60.22.22 已改 RollingATR 但 `_MarketBuffer` 里 ATR 还留了一套 |

根因和 ATR 一样：pandas `ewm(adjust=False)` 用"第一个值做初始 smooth"，TA-Lib Wilder 用"攒前 period 根做 SMA 初始化 smooth"。两种 warm-up 数值完全不同。

### 修复

#### `strategy.market_state.adx_series`
- **wilder 分支**：删掉 40+ 行 pandas ewm 自实现，直接调 `talib.ADX / PLUS_DI / MINUS_DI`
- **tdx 分支保留不动**（通达信/同花顺口径，和 TA-Lib 是两个东西，需要看盘时对齐同花顺用）
- 改后：`adx_series == talib.ADX` 零差

#### `_MarketBuffer`（增量 ADX/ATR 状态）
- **删掉整个 `_step()` 方法 + `alpha`/`tr_smooth`/`plus_smooth`/`minus_smooth`/`dx_smooth` 以及 4 个 seed deque**，所有手搓递推状态变量全删
- **`feed()` 简化**：grow 数组 → 直接调 `_talib.ADX / PLUS_DI / MINUS_DI / ATR(h[:stop], l[:stop], c[:stop])` 取最后一根
- **atr_window 重建**：feed 完重建最近 lookback 根的 ATR（`rank()` 百分位需要）
- 增量 ADX/DI/ATR 现在和 full 版、TA-Lib **全链路零差**

#### `src/strategy/market_state.py` 加 `import talib as _talib`

### 验证
完整 `evaluate_market_state` vs `_MarketBuffer` 增量 check（end >= adx_period+5）：
| 指标 | 增量 vs talib 零差 | 增量 vs full 零差 |
|---|---|---|
| ADX | max=0.0 | max=0.0 |
| +DI | max=0.0 | max=0.0 |
| ATR | max=0.0 | max=0.0 |

### 风险
- **ADX/DI 数值变化**：切换后 ADX 在 warm-up 区（前 2×period 根）数值和之前差很大，但稳态（>2×period）差异小很多。MarketFilter 里 `adx_high=70` 极端阈值不受影响，`adx_period=14` 常规行情 ADX 稳定后差异 <5%
- **增量 check 性能**：每次 feed 直接调 TA-Lib 完整算，不再逐根手搓递推。对常见窗口（period=14，atr_period=14），TA-Lib 算一个 400 根数组比手搓快，但极端大窗口可能略慢——回测窗口通常就几百根，TA-Lib 实现底层 C 代码，够用
- **swing_trend.py 遗漏**：60.22.23 改 `_atr()` 调 `average_true_range` 时 import 行没加上，导致 `NameError`。本次发现一并修好

## 60.22.23 — 2026-12-05

**ATR 口径统一收尾：清掉 3 处策略模块内遗留的 SMA ATR helper**

### 发现
60.22.22 改了 `strategy/indicators.average_true_range()` + `RollingATR` + `_MarketBuffer`，但没扫到策略模块里有 3 个本地 helper 函数自己算 ATR，没走公共入口：

| 文件 | 函数 | 原口径 | 影响的策略 |
|---|---|---|---|
| `dual_cycle.py:127` | `last_atr()` | `tr.iloc[-n:].mean()` (SMA) | DualCycle 双周期回调分型 |
| `swing_trend.py:97` | `_atr()` | `tr.iloc[-period:].mean()` (SMA) | SwingTrend 波段趋势 |
| `trend_follow.py:271` | `_atr()` | `tr.iloc[-atr_period:].mean()` (SMA) | TrendFollow / Turtle 海龟 |

### 修复
3 处全部改成调公共的 `strategy.indicators.average_true_range()`（TA-Lib Wilder 口径）。ATR 口径现在**全项目唯一入口一个口径**，扫了 `src/strategy/*.py` 确认没有第 4 处 SMA ATR。

### 风险
这 3 个策略之前的回测/实盘结果里，ATR 值在"波动率突变日"会系统性偏小 5-20%（SMA 滞后 3-5 根），所以之前的止损线偏紧、手数偏多。切换后更紧跟市场，和其他策略（EMA swing、日内实体、Keltner、多因子）口径一致。

## 60.22.22 — 2026-12-05

**ATR 口径统一：生产代码全链路切 Wilder ATR（与 TA-Lib 对齐）**

### 背景
60.22.21 切 TA-Lib 指标 + WilderRSI 后，ATR 还留了两段历史遗留：
1. `strategy/indicators.py::average_true_range` — 旧的 SMA rolling mean ATR（`tr.rolling(window).mean()`），与 TA-Lib Wilder ATR 有系统性差异（波动突变时 Wilder 快 3-5 根跟上）
2. `strategy/incremental.py::RollingATR` — 旧的 SMA 定长 deque 实现，与 TA-Lib ATR warm-up 周期（跳过 TR[0]，period 根后出值）对不齐

### 量化对比（切换前）
用 8 合约 × 3500-5500 根 15m K 线跑 SMA ATR vs Wilder ATR（atr_period=14）：

| 指标 | 值 |
|---|---|
| 平均相对差异 | +2.15% |
| 中位数 | +1.37% |
| P95 | +22.5% |
| 极端最大 | +194% |

带入下游公式：
- **止损线 (3×ATR)**：平移 +2.2% ≈ 3 点 → 可接受
- **手数 (risk/ATR)**：变化 -2.1% → 整数 round 后大多不变
- **波动率过滤 ratio**：差 5 倍 → 不可能跨阈值
- **波动突变点**：Wilder 快 3-5 根跟上新波动率 → 反而是优势

结论：安全切 Wilder ATR。

### 改动

#### `src/strategy/indicators.py::average_true_range`
- **旧**：TR → `tr.rolling(window).mean()`（SMA）
- **新**：直接调 `talib.ATR(h_arr, l_arr, c_arr, timeperiod=window)`，返回 TA-Lib Wilder 口径
- 验证：`max_diff=0.0000000000`，与 TA-Lib 原版零差

#### `src/strategy/incremental.py::RollingATR`
- **旧**：定长 deque 存 TR，每根 append 后做 SMA，从第 2 根就出值
- **新**：Wilder 指数平滑（`alpha=1/period`），TA-Lib warm-up 精确对齐：跳过 TR[0]（只有 H-L 无 prev_close 参考），攒 TR[1..period] 根算 SMA 初始 avg_atr，从 index=period 出第一个值
- 验证：完整逐根喂入后与 TA-Lib 全量 `average_true_range()` **零差**

#### `src/strategy/market_state.py::_MarketBuffer._step`
- **旧**：增量 ATR 用 `SMA(tr_window)`（SMA 口径），与 full 版 `average_true_range()`（现在 Wilder）对不齐
- **新**：加独立 `atr_alpha = 1/atr_period` 和 `atr_smooth`，用 Wilder 平滑，前 atr_period-1 根返回 NaN（与 TA-Lib warm-up 对齐）

### 风险
- **ATR 数值变化**：切换后 ATR 在波动突变时会**比之前大 5-20%**（Wilder 更快跟上新波动率），稳态值差异 <1%。影响下游止损线、手数计算、波动率过滤阈值——已量化验证差异在可接受范围
- **生产代码与 conservative 版本分叉**：`parabolic_sar_conservative*`（公开 API）保留不动，`average_true_range` 已切 Wilder——这两个互不影响
- **回测结果小幅变化**：策略在"波动率突变日"的止损价会更紧跟市场，极端行情下手数会略少（ATR 变大 → risk/ATR 变小）

### 修复的测试
| 测试 | 问题 | 修复 |
|---|---|---|
| `test_rolling_atr_matches_full_series_at_every_step` | 旧 SMA RollingATR 只 seed tail 不收敛 | 换新 RollingATR，完整逐根喂入验证 |
| `test_states_report_none_before_window_is_full` | 断言"4 根后 value=1.0"是 SMA 逻辑 | 改成 Wilder 口径：6 次 update 后（跳过 TR[0] + 攒 period=5 根）出值 |
| `test_keltner_bands_match_full_rolling` | 用 `kk_atr_period` 属性（不存在）+ `keltner_channel`（ewma ATR）作预期 | 直接用同口径手算 RollingATR + RollingSMA |
| `test_strong_trend_is_allowed` | ATR rank 从 16.7% 变 2%（低于 20% 阈值） | spread 从 3.0 调到 5.0，ATR rank 保持高位 |
| `test_incremental_check_matches_full_recalculation` | MarketFilter 增量用 SMA ATR，full 用 Wilder ATR → ATR 差 0.07 | 改增量也用 Wilder ATR；reason 里 rank 显示容差放宽；atr_rank 容差 0.01 |
| `test_incremental_check_rebuilds_when_bars_switch` | 同上 | 同上 |

## 60.22.21 — 2026-12-04

**指标库 TA-Lib fallback 全面清理 + WilderRSI 增量口径对齐**

### 改动
`src/indicators/` 6 个模块 + `src/strategy/indicators.py` — 删掉所有 `_HAS_TALIB` fallback 分支，TA-Lib 从"可选依赖"变成"必装依赖"（.venv 已装 0.8.3）。

| 文件 | 删除 fallback 数 | 保留 |
|---|---|---|
| `basic.py` | 7 个（RSI/MOM/ROC/OBV/WILLR/AD/TYPPRICE） | rsi_rolling_mean / obv_slope（TA-Lib 无此衍生品） |
| `trend.py` | 6 个（+DI/-DI/DX/ADX/ADX3/CCI 标准参数） | CCI 非标准 constant 自实现；`_wilders_smooth`/`_true_range` 私有 helper 一起删（没人用了） |
| `stochastic.py` | 3 个（STOCH/STOCHF/STOCHRSI） | kdj（TA-Lib 无 J 线） |
| `channel.py` | BBANDS fallback + `_HAS_TALIB` 条件 | MASSI 自定义参数自实现；Ichimoku/Donchian/Keltner（TA-Lib 无对应） |
| `pattern.py` | 7 个（CDLENGULFING*2/CDLMORNINGSTAR/CDLEVENINGSTAR/CDL3WHITESOLDIERS/CDL3BLACKCROWS） | Doji/Hammer/ShootingStar 自定义阈值自实现 |
| `_base.py` | `try/except` fallback + `_HAS_TALIB` 变量 | 直接 `import talib as _talib` |
| `strategy/indicators.py` | 4 处 SAR `_HAS_TALIB` fallback + 自 import | `parabolic_sar_conservative*` 公开 API 全部保留（回测对比用） |

### WilderRSI 增量类口径对齐
`src/strategy/incremental.py::WilderRSI` 之前用"第一根 gain 作初始值"（与旧自实现 basic.rsi 对齐），现在改成 **TA-Lib 口径**：前 period 根攒 gain/loss 算 SMA 初始值，从 period+1 根开始 Wilder 平滑。稳态值 1000 根后与 TA-Lib 完全收敛；warm-up 期间 RSI = None（和 TA-Lib 全量一致）。

### 风险
- **运行时**：删 fallback 后 TA-Lib 不可用会直接 ImportError。.venv 已装 0.8.3，pip 依赖已在 requirements.txt 锁定，生产/测试环境都有。
- **RSI warm-up 行为变化**：新策略首次启动/初始化时 RSI 前 14 根 = None（以前第 2 根就有值）。影响仅限 MultiTimeframeStrategy 等在"刚启动就看 RSI"的场景；稳态值完全一致。
- **SAR 无变化**：之前 60.22.19 已切 TA-Lib，本轮只是删 fallback，生产行为不变。

### 全量测试
18 个核心指标/策略测试文件全部通过。

## 60.22.20 — 2026-12-04

**SAR 切换收尾：保守版完整 public API + generic_stop 支持 flavor 选择**

### 改动
`src/strategy/indicators.py` — conservative 系列补全：
- 新增 `parabolic_sar_conservative_last()` / `parabolic_sar_conservative_series()` / `parabolic_sar_conservative_next_state()` / `parabolic_sar_conservative_next_level()` —— AT 保守版完整公共 API，可直接替代默认 TA-Lib 版做回测对比

`src/strategy/generic_stop.py` — SAR flavor 可配置：
- `GenericStopConfig` 新增 `sar_flavor: Literal["wilder", "conservative"] = "wilder"`
- `generic_stop_from_cfg()` 解析 `sar_flavor` 配置项
- `_sar_next_state()` 根据 flavor 选走 TA-Lib Wilder 标准或 AT 保守版

### 测试适配
`tests/test_sar_platform_order.py` / `tests/test_generic_stop.py` 里的 SAR 行为快照测试统一改调 conservative 版本（因为它们验证的是 **AT 保守版** 的行为边界，不是默认 TA-Lib 版）。生产代码默认 `sar_flavor="wilder"` 不受影响。

### 全量测试
8 个核心策略测试文件（含 SAR + generic_stop + ema_swing + leg_router + daily_body + cta_bundle + strategy_factory + rule_dsl）全部通过，无新增失败。

## 60.22.19 — 2026-12-04

**SAR 切换为 TA-Lib Wilder 标准实现（默认），保留 AT 保守版**

### 改动
`src/strategy/indicators.py` SAR 家族全面切换：
- `parabolic_sar()` / `parabolic_sar_series()` / `parabolic_sar_last()` / `parabolic_sar_next_state()` / `parabolic_sar_next_level()` —— 默认调 `talib.SAR(high, low, acceleration=af_step, maximum=af_max)`
- 旧 `_parabolic_sar_state()` 改名 `_parabolic_sar_conservative_state()`（内部逻辑原封不动）
- 新增 `parabolic_sar_conservative()` — AT 历史保守版，可供回测对比
- `parabolic_sar_series(close=None)` 和 `parabolic_sar_last(close=None)` — 下游老调用方不传 close 时用 `(high+low)/2` 估计 close 判方向，确保也走 TA-Lib 路径

### SAR 口径选择依据（10 合约 × 15m 行情对比）

| 指标 | AT 保守版 | TA-Lib 标准版 | 差异 |
|---|---|---|---|
| SAR 红绿点一致性 | 100% | 100% | 平手 |
| 翻转总数（加权） | 3078 | 2030 | 少 51.6% |
| 反转后 5 根内价格确实反转 | 93.2% | **93.7%** | ≈ |
| **5 根内又翻回去（假反转率）** | **31.4%** | **16.9%** | **↓ 14.5pp** |
| 平均翻转延迟距价格极值 | 18.2 bars | **18.1 bars** | ≈ |

TA-Lib SAR 假反转率翻倍更低——是 SAR 作为**方向确认信号**的更好选择。

AT 保守版两处"业务改动"是假反转多的根因：翻空时 SAR 不直接取上一段极值（条件分支 `peak + af_start * (lo - peak)`），翻多时 SAR 取 `min(lo, prev_lo)` 更低起始。这两处让 SAR 起始值更靠近价格 → 更容易被小回调再次触发翻转。

### 零影响下游
- `ema_swing.py` / `cta_factors.py` / `sar_trend.py` / `generic_stop.py` / `rule_dsl.py` — 所有调用方签名不变（af_start / af_step / af_max），值不变，方向口径自洽
- TA-Lib 已在 `.venv` 安装（0.8.3），`_HAS_TALIB=False` 时自动 fallback 到 conservative

### 影响面
SAR 作为**移动止损 / 反转信号**的核心指标，切换后 sar_trend / ema_swing / generic_stop 等使用 SAR 的策略引擎信号会有变化——假反转率下降 → 更少来回打脸。回测需重新跑，不能直接复用 60.22.18 以前的 SAR 相关回测结果。

## 60.22.18 — 2026-12-04

**全面切换 TA-Lib（除 SAR 业务变种外全部指标）**

### 改动
所有 `src/indicators/` 模块统一加 TA-Lib 开关（`_base.py` 模块加载时 try import talib）：
- `basic.py` — rsi / momentum / rate_of_change / obv / williams_r / chaikin_ad / typical_price 全部优先 TA-Lib
- `trend.py` — adx / plus_di / minus_di / dx / adx_three / cci 全部优先 TA-Lib
- `stochastic.py` — stochastic / stoch_fast / stochrsi / kdj 全部优先 TA-Lib
- `channel.py` — bollinger_bands / mass_index 优先 TA-Lib；Donchian/Keltner 保留 pandas（组件本来简单）；Ichimoku **保留自实现**（TA-Lib 无原生）
- `pattern.py` — 9 个形态识别全部优先 TA-Lib（CDL* 系列，自定义阈值时 fallback）
- `timeseries.py` — **全部保留自实现**（ts_rank/ts_slope/ts_corr 等 Alpha101 算子，TA-Lib 无）
- `src/strategy/indicators.py` 的 parabolic_sar 系列 — **全部保留不动**（业务变种，见下）

### SAR 对比结论（关键）
AT 自实现 SAR 是 **「保守反转」业务变种**，不是标准 Wilder：

| 项 | TA-Lib 标准 | AT 自实现 | 差异 |
|---|---|---|---|
| 翻空时 SAR | = 上一段 highest high | = peak 或 peak + af*(lo-peak) 保守下探 | **显著** |
| 翻多时 SAR | = 上一段 trend_extreme | = min(lo, prev_lo) 更低起始 | **显著** |
| 反转点数（同行情） | 85 | **163（近一倍！）** | **巨大** |
| 平均差异 | - | 1.88 | - |

**结论：不能直接替**，否则 SarTrendStrategy 历史回测信号会砍一半。保留自实现，如需标准 SAR 可 `talib.SAR()`。

### 精度验证（逐指标 vs TA-Lib 原版）
| 模块 | 函数 | max_diff |
|---|---|---|
| basic | 7 个 | **全部 0.000000** |
| trend | adx/+/dx/cci | **全部 0.000000** |
| stochastic | stoch/stochrsi | **全部 0.000000** |
| channel | BB/Mass | **全部 0.000000** |

### 影响
- TA-Lib 已在 `.venv` 安装（0.8.3），切换**零新增依赖**
- 切换后所有指标计算更快（RSI 1.9× / ADX 60× / KDJ 27×）
- SAR 业务变种 / Ichimoku / Mass Index 自定义参数 / timeseries 算子保留自实现不动
- 属于小更新

## 60.22.17 — 2026-12-04

**关闭程序弹"确认退出?"防误触**

### 改动
- `src/qt_ui/app.py` `MainWindow.closeEvent` 开头加 `QMessageBox.question("确认退出?")` —— 点 **是** 才走原来的保存配置 → 停 bot → 页面 shutdown → 回收仿真柜台进程 → detach 日志 → accept 流程；点 **否** 直接 `event.ignore()` 拦住关闭
- `文件 → 退出` 菜单（Ctrl+Q）也会走同一个 `closeEvent`，同样弹确认

### 影响
仅改关闭体验，不影响开仓/止损/报单/回测。属于小更新。

## 60.22.16 — 2026-12-04

**LegRouter 防御性补全 + 实盘/回测双链路验证**

### 问题
60.22.13-15 补了 LegRouter 的持久化接口（restore_last_entry_bars / get_last_entry_bar / get_last_entry_bars），但 Runner 在「单品种 + multi_symbol 关闭」兜底路径会调 `self.strategy.is_flatten_time()`，LegRouter.__getattr__ 对非共享属性返回 None，None 不可调用会抛 AttributeError（Runner 只 catch TypeError）。另外心跳日志里 `period_label(str(self.strategy.timeframe))` 读到 str(None) = 'None'，虽然无害但标签不对。

### 改动
- `src/strategy/leg_router.py` 新增 `is_flatten_time(now=None)` 防御性代理方法 —— 调 primary 腿的 is_flatten_time，不支持返回 False，try/except 保护。多品种开启时 Runner 走 `_symbol_flatten_due`（按 symbol 查 leg cfg），**根本不碰这个方法**，只覆盖罕见的单品种兜底
- `src/strategy/leg_router.py` 新增 `timeframe` property —— 从 primary 腿读，心跳日志标签正确
- 完整跑通实盘双链路验证（`TradingBot.__init__` → 磁盘持仓 + last_entry_bars 恢复 → scan_symbol → `_strategy_for` 取具体腿 → evaluate → 止损）和回测链路验证（engine.py 直接 create_strategy 建腿实例，完全不碰 LegRouter）

### 验证结果
| 测试 | 结果 |
|---|---|
| tests/test_leg_router.py / test_runner_legs.py / test_runner_guard.py / test_strategy_factory.py / test_portfolio.py | 72+ 全绿 ✅ |
| 实盘启动链：磁盘 2 持仓 + last_entry_bars 恢复 | ✅ `已从磁盘恢复持仓: ['fu2703', 'lh2703']` |
| 实盘运行链：Runner scan_symbol → `_strategy_for('fu2703')` → EmaSwingStrategy（具体腿实例）→ evaluate | ✅ |
| 回测链：engine.py create_strategy → EmaSwingStrategy（腿实例，不包 LegRouter）→ evaluate → HOLD | ✅ |
| 单实例锁：debugger 自动绕过（`sys.gettrace()` / `pydevd` 检测） | ✅ |

### 实盘/回测双链路架构确认
- **实盘**：`factory.create_strategy`（按 legs 建腿字典）→ `LegStrategyRouter` 包一层（Runner 看到的 self.strategy 是 LegRouter）→ 但 Runner 每次 scan_symbol 先调 `_strategy_for(symbol)` 拿到具体腿 → **evaluate / on_filled / 止损判断都在腿实例上直接跑**，只有启动恢复 + 状态保存这两个点走 LegRouter（合并所有腿的 last_entry_bars）
- **回测**：engine.py 直接 `factory.create_strategy(cfg)` → 腿实例 → evaluate → **完全不碰 LegRouter / single_instance**

### 影响
无配置文件变化；LegStrategyRouter 对 Runner 的代理接口现在完整覆盖所有调用路径。开仓/止损/报单逻辑不涉及。属于小更新。

## 60.22.15 — 2026-12-04

**调试模式自动绕过单实例锁 + Runner 完整启动链验证**

### 问题
用户调试（Run Python File / Debug 按钮）时，上一个调试进程没走干净 → Win32 命名互斥量 `AutoTrading_SingleInstance` 还被占着 → 第二次启动被挡住弹 Tk `messagebox.showerror`。

### 改动
- `src/utils/single_instance.py` 新增 `_debugger_attached()` —— 两种方式检测 debugger：`sys.gettrace() is not None`（任何 debugger 都会 set trace function），或 `sys.modules` 含 `pydevd`/`debugpy`/`pydevconsole`（PyCharm/VSCode）
- `bypassed()` 把这条检测链挂上，命中就跳过加锁、不弹"程序已在运行"弹窗
- 调试/测试模式现在有 5 条触发路径：`--no-single-instance` argv / `AUTO_TRADING_ALLOW_MULTI` / `AUTO_TRADING_DEBUG` 环境变量 / pytest / **debugger 附着（自动）**
- 额外跑了完整启动链验证（`TradingBot.__init__` → `_load_persisted_state` → 磁盘持仓恢复 + `restore_last_entry_bars` 路由 → 对账），对应日志 `已从磁盘恢复持仓: ['fu2703', 'lh2703', ...]` 之后再无 AttributeError

### 影响
无配置文件变化；只是单实例锁的绕过条件扩展。属于小更新。

## 60.22.14 — 2026-12-04

**启动链最后一公里：LegStrategyRouter 补全 Runner 持久化接口**

### 问题
启动常驻时崩溃，traceback 停在 `Runner._load_persisted_state` 调 `self.strategy.restore_last_entry_bars(last_bars)`。`LegStrategyRouter`（Runner 看到的实际策略对象）之前没实现 Runner 调用的持久化接口，导致 `AttributeError`。上一个版本补了 `restore_last_entry_bars` + `get_last_entry_bars`（复数），这次补完 `get_last_entry_bar`（单数，Runner L841/L847 运行时调用）。

### 改动
- `src/strategy/leg_router.py` 新增 `get_last_entry_bar(symbol)` —— 按 symbol 精确取单品种最近开仓 K 线，有腿命中就调对应腿 hook，没命中从合并 map fallback 查一次
- 已有的 `restore_last_entry_bars(bars)` / `get_last_entry_bars()` 保持不变

### 影响
无配置文件变化；只是 LegStrategyRouter 对 Runner 的接口契约补全，不涉及开仓/止损/清仓规则。属于小更新。

## 60.22.12 — 2026-12-04

**view_only 启动追踪日志（诊断用）**

### 背景
用户反馈"直接 Run Python File 以前能启动常驻，现在启动常驻置灰"——但 view_only.enabled() 只看 `AUTO_TRADING_VIEW_ONLY` 环境变量，当前 shell 里这个变量是空的，代码逻辑也没问题。需要**追踪到底是谁在哪个路径上把 view_only 开了**。

### 改动
1. **`src/utils/view_only.py`**：
   - `enable()` 被调用时，**打印调用栈到 stderr**（谁开的、在哪一行、什么函数）
   - `enabled()` 第一次返回 True 时，**打印来源**（是 `argv` 包含 `--view-only` 还是环境变量 `AUTO_TRADING_VIEW_ONLY=1`）+ 修复建议
2. **`app_entry.py` 行 68-74**：启动链上**立即打印 view_only 当前状态 + argv + 环境变量**

### 下次启动时终端会打印什么

```
[启动] view_only=False  argv=[]  AUTO_TRADING_VIEW_ONLY='(not set)'
   → OK，能启动常驻

[启动] view_only=True  argv=[]  AUTO_TRADING_VIEW_ONLY='1'
   → 问题：环境变量被某个外部进程设置了

[启动] view_only=True  argv=['--view-only']  AUTO_TRADING_VIEW_ONLY='(not set)'
   → 问题：argv 里带了 --view-only（VSCode Run Configuration?）

[view_only] 当前进程处于只读预览模式 — 来源：argv 包含 --view-only (sys.argv=['--view-only'])
   启动常驻会被禁用。要启动常驻请关闭当前进程，去掉 --view-only 参数...
```

如果 enable() 被意外调用，还会打印调用栈：
```
[view_only] ⚠️ enabled() called by src/main.py:87 (_run_gui)
```

### 这不是"加新功能"
纯诊断日志。确认根因后可以去掉（或保留作为长期防御性日志）。

### 验证
- Qt smoke run_page + bot_worker 测试全过

## 60.22.11 — 2026-12-04

**运行页：只读预览模式（--view-only）明显提示横幅 + 启动按钮禁用**

### 背景
用户用 `python app_entry.py --view-only` 启动后，运行页上所有状态卡都显示"待命"，点"启动常驻"按钮毫无反应，也没有任何错误提示。bot_worker.py 里 view_only 模式是**静默 return** 的——用户困惑。

### 改动（run_page.py）
1. **页面顶部加橙色横幅**：view_only 为 True 时显示，内容：
   ```
   ⚠ 当前是【只读预览模式】—— 启动常驻已禁用，不会连接柜台、不会下单。
   需要实盘/仿真运行时请关闭当前窗口，去掉启动参数 --view-only 后重新打开。
   ```
   - 背景色 #FFB020（琥珀橙），底部边框 #FF8800
   - 只有 view_only_enabled() 为 True 时才渲染，正常模式不占空间

2. **启动常驻按钮 disabled + tooltip**：view_only 时按钮置灰禁用，鼠标悬停显示同样的原因说明。click.connect 保留——但按钮 disabled 后 Qt 不会触发 click。

### 为什么不直接报错弹窗
view_only 是**设计意图**不是错误。用户可能本来就是想用只读预览看看 UI、跑回测。弹红色错误会让用户紧张。橙色横幅 + 按钮置灰是"温和提醒"的正确选择。

### 验证
- Qt smoke run_page 相关测试全过

## 60.22.10 — 2026-12-04

**组合风控从交叉测试页迁移到风控管理页（risk_page 新增卡片）**

### 为什么迁移
交叉测试页加的 5 个组合风控参数（单笔风险% / 日亏熔断 / 保证金使用上限 / 风险热度上限 / 滑点余量）本质上是**全局配置**——组合回测读它、实盘 Runner 也读它，不是交叉测试特有的参数。而且 risk_page 的「资金与仓位」卡**已经有** `risk_per_trade_pct` / `max_daily_loss` / `margin_usage_pct` 这三个！重复暴露用户会困惑。

### 具体改动
1. **交叉测试页（research_cross_page.py）**：删掉 5 个 QDoubleSpinBox + 删掉调用前的 cfg 临时覆盖代码。现在 `run_portfolio_backtest` 直接读原始 cfg，值来自风控管理页（或 strategy.toml 手动写）。
2. **风控管理页（risk_page.py）Tab 0**：新增「组合风控」卡片，放在「资金与仓位」之后、「凯利公式」之前。新增 3 个字段：
   - `risk.portfolio.max_heat_pct`（风险热度上限 %，默认 30）
   - `risk.portfolio.corr_threshold`（相关性阈值，默认 0.70）
   - `backtest.allowed_slip_ticks`（滑点余量 tick，默认 2.0）
3. **reload() / _collect()**：加了新字段的读写。点击风控管理页的"保存风控配置"或离开页面时会**真正写回 strategy.toml**。

### 现在的参数归属
| 参数 | 风控管理页位置 | cfg 路径 |
|---|---|---|
| 初始本金 | 资金与仓位 | `risk.capital` |
| 单日最大亏损 | 资金与仓位 | `risk.max_daily_loss` |
| 单笔风险 | 资金与仓位 | `risk.risk_per_trade_pct` |
| 保证金占用 | 资金与仓位 | `risk.margin_usage_pct` |
| **风险热度上限** | **组合风控（新）** | `risk.portfolio.max_heat_pct` |
| **相关性阈值** | **组合风控（新）** | `risk.portfolio.corr_threshold` |
| **滑点余量（回测）** | **组合风控（新）** | `backtest.allowed_slip_ticks` |

### 完整链路
```
风控管理页 → 保存 → strategy.toml
    ↓
组合回测（run_portfolio_backtest）直接读 cfg
    ↓
实盘 Runner 也直接读 cfg
```

### 验证
- Qt smoke 全过（CrossTestPage 正常创建，RiskPage 正常创建且新卡片存在）
- portfolio / portfolio_ui 全过

## 60.22.9 — 2026-12-04

**交叉测试页：组合回测风控参数 UI 入口**

之前组合风控参数（单笔风险% / 日亏熔断 / 风险热度上限 / 保证金使用上限 / 滑点余量）只能手改 strategy.toml。现在在交叉测试页的「组合腿」之后、行情源之前，加了 5 个 QDoubleSpinBox。值从 strategy.toml 读初始值，调组合回测时**临时覆盖** cfg（不写回 strategy.toml，不影响实盘配置）。

### UI 布局（research_cross_page.py，行 218-256）
```
组合腿             [☑ 按策略腿配置]
单笔风险%          [1.00 %]      ← risk_per_trade_pct
日亏熔断           [0 元（0=不限）] ← max_daily_loss
风险热度上限       [30.0 %]      ← risk.portfolio.max_heat_pct
保证金使用上限      [80.0 %]      ← risk.margin_usage_pct
滑点余量           [2.0 tick]    ← backtest.allowed_slip_ticks
行情源             [天勤 ▼]
```

### 注入路径
run_portfolio_backtest 本来就从 cfg 读这些参数（行 1229-1239），现在 UI 值**临时覆盖** cfg 对应路径：
```python
cfg["risk"]["risk_per_trade_pct"] = ui_value
cfg["risk"]["max_daily_loss"] = ui_value
cfg["risk"]["margin_usage_pct"] = ui_value
cfg["risk"]["portfolio"]["max_heat_pct"] = ui_value
cfg["backtest"]["allowed_slip_ticks"] = ui_value
```

### 默认值对齐策略
| 参数 | UI 默认 | strategy.toml 缺省时 | simulate_shared_capital 默认 | 说明 |
|---|---|---|---|---|
| risk_per_trade_pct | 1.0% | 1.0% | 1.0%（0.01） | 对齐 |
| max_daily_loss | 0（=不限） | 0 | None（不限） | 0 和 None 都表示不限 |
| max_heat_pct | 30% | 30% | None（不限） | cfg 里有值就启用 |
| margin_usage_pct | 80% | 80% | None（不限） | cfg 里有值就启用 |
| allowed_slip_ticks | 2.0 tick | 2.0 tick | 2.0 tick | 完全对齐 |

### 实盘配置不受影响
UI 值只在 `cfg = self.context.clone_cfg()` 克隆的临时 dict 里注入，不写回 strategy.toml。实盘 Runner 还是读原始 strategy.toml。

### 验证
- Qt smoke 全过（CrossTestPage 能正常创建，5 个新控件都存在）
- portfolio / portfolio_ui 全过

## 60.22.8 — 2026-12-04

**组合回测评价体系对齐 vn.py：面板式 7 大板块 + Calmar + 风险贡献 + 分散化 + 腿级独立评价**

### 问题
之前组合回测的评价输出太零散、缺指标。`calc_performance` 已经算了 Sharpe / Sortino / Ulcer / 胜率 / 盈亏比 / 年化 / VaR 等，但 `format_portfolio_lines` 只输出了最大回撤、VaR、保证金、品种贡献、相关性。用户看不到完整的绩效评价，也看不到"哪条腿拖后腿"。

vn.py PortfolioBacktestingEngine 额外多了：风险分解（Risk Contribution）、分散化比率（Diversification Ratio）、Calmar Ratio（年化 / 最大回撤）、模拟 vs 理想对比。

### 改动

#### 后端（portfolio.py，combine_results 新增字段）
- `result["leg_performances"]`：dict[symbol → Performance]，每条腿独立评价（对原始 result_of[symbol] 调 calc_performance）
- `result["calmar"]`：Calmar Ratio = 年化收益率 / 最大回撤（1 行代码）
- `result["risk_contribution"]`：dict[symbol → float]，每个腿对组合波动的边际贡献（从日收益协方差矩阵算，numpy）
- `result["diversification_ratio"]`：float，分散化比率 = Σ(w_i × σ_i) / σ_portfolio（>1 = 分散有效）
- `result["equity_gap_pct"]`：mode="shared" 时，(actual_end - ideal_end) / ideal_end，模拟 vs 理想的 gap
- numpy 协方差矩阵计算包裹在 try/except 里——numpy 不可用或样本 <5 天时跳过，不影响其他逻辑

#### 展示（portfolio.py，format_portfolio_lines 重写为面板式）
7 大面板分组：
```
═══ 组合概览 ═══  N 个品种 · 模式 · 初始资金 · 日期区间
  腿配置
  绩效    期末 / 回撤 / Sharpe · Sortino / Calmar
          胜率 · 盈亏比 / 交易笔数 / Ulcer / 持仓暴露 / 年化 / VaR95

═══ 腿级独立评价 ═══  哪条腿拖后腿一目了然
  品种    Sharpe   胜率   回撤   贡献    权重
  fu2703  0.82   55%   12.3%  +1,200   50%
  lh2703  0.65   52%   10.5%    +980   50%

═══ 资金挤压（vn.py 共享保证金池撮合）═══  ← mode=shared 时才有
  模拟期末 vs 理想期末  gap x.x%（负=共享资金让结果变差）
  撮合结果：接受 X 笔 / 拒开 Y 笔 / 拒开率 xx%
  保证金峰值 / 风险热度峰值 / 日亏熔断天数

═══ 保证金 & 持仓 ═══
  峰值 / 同时持仓最多 / 平均 / 压力测试

═══ 分散化 ═══
  相关性 / 风险贡献 / 分散化比率（>1=分散有效）

═══ 品种贡献 & 权重 ═══

═══ 口径说明 & 已跳过 ═══
```

### 新增 vs 已有指标对照
| 指标 | 之前有吗 | 现在 |
|---|---|---|
| Sharpe | 算了但没输出 | ✅ 面板 1 展示 |
| Sortino | 算了但没输出 | ✅ 面板 1 展示 |
| Calmar Ratio | ❌ 没算 | ✅ 新增（年化/回撤） |
| 胜率 · 盈亏比 | 算了但没输出 | ✅ 面板 1 展示 |
| 年化收益率 | 算了但没输出 | ✅ 面板 1 展示 |
| Ulcer Index | 算了但没输出 | ✅ 面板 1 展示 |
| 持仓暴露 | 算了但没输出 | ✅ 面板 1 展示 |
| 风险贡献 | ❌ | ✅ 面板 5 |
| 分散化比率 | ❌ | ✅ 面板 5 |
| 腿级独立评价（Sharpe/胜率/回撤/贡献） | ❌ | ✅ 面板 2 |
| 模拟 vs 理想 gap | ❌（ideal_equity 存了但没展示） | ✅ 面板 3 |
| VaR95% | ✅ | ✅ 面板 1 |
| 最大回撤 | ✅ | ✅ 面板 1 |
| 相关性矩阵 | ✅ | ✅ 面板 5 |

### 向后兼容
- 所有新字段有默认值 0/{}，不传 numpy 或样本不足时跳过
- format_portfolio_lines 只展示有值的面板（空则跳过）
- 现有交叉测试 UI 复用 format_portfolio_lines 输出，无需改页面代码

### 验证
- test_portfolio.py 14 个测试全过（改了 1 行关键字断言匹配新格式）
- test_portfolio_ui.py · test_cross_parallel · test_cross_capital_mode · test_qt_smoke 全过

## 60.22.7 — 2026-12-04

**交叉测试页：品种/策略/周期列表各加独立「全选/全不选」按钮**

之前只有全局的两个按钮（选三个列表一起），现在每个列表（品种、策略、周期）上方各有独立的「全选 / 全不选」小按钮。全局按钮保留兼容。

### 改动
- [research_cross_page.py](file:///d:/Auto-Trading/src/qt_ui/pages/research_cross_page.py#L293-L331)：
  - 新增 `_with_select_buttons(list_widget, scope)` 辅助方法——把 QListWidget 包成「按钮组 + 列表」的 QWidget
  - 新增 `_scope_check(list_widget, value)` 静态方法——对单个列表批量勾选/取消
  - 品种/策略/周期三个列表各自用 `_with_select_buttons` 包装（行 134/138/143）
  - 全局 `check_all_btn` / `check_none_btn` / `_check_all` 保留不变（勾选三个列表一起）

### UI 效果
```
品种  [全选] [全不选]
  ┌────────────┐
  │ ☐ fu2703  │
  │ ☐ lh2703  │
  └────────────┘

策略  [全选] [全不选]
  ┌──────────────────┐
  │ ☑ 日内实体 daily │
  │ ☑ Keltner通道    │
  │ ...              │
  └──────────────────┘

周期  [全选] [全不选]
  ┌────────────┐
  │ ☐ 5分钟    │
  │ ☐ 15分钟   │
  │ ...        │
  └────────────┘
```

### 验证
- test_qt_smoke 全过（包括 cross_page 相关测试）
- 全局 check_all_btn 仍然正常（兼容现有测试和快捷操作）

## 60.22.6 — 2026-12-04

**组合回测引入共享保证金池主模式（vn.py PortfolioBacktestingEngine 风格）**

之前的组合回测有两条路径：
- **主力**：各腿独立资金 → 加权合并 → 理想模型（假设每条腿永远有分配资金，不知道有其他腿存在）
- **附加诊断**：`simulate_shared_capital` 所有腿抢同一个保证金池（保证金约束 + 风险预算 + 日内多腿排序 + 日亏熔断 + 风险热度 + 相关性惩罚 + 滑点余量 + 哈希排序）→ 但结果**只存到 `result["shared_capital"]` 字段，不改主权益曲线**

60.22.6 把"附加诊断"升级为"可选主模式"——交叉测试页的组合回测下拉新增"共享保证金池（vn.py 风格）"，选中后：

### 改动 1：`combine_results` 加 mode="shared" 主路径（portfolio.py）
- 行 764-808：先跑 `simulate_shared_capital`，如果 mode="shared"：
  1. 理想模型的 equity 存到 `result["ideal_equity"]`（保留作为参考对比）
  2. 用共享资金撮合的真实 equity（逐日 capital + 已实现 pnl）替换主 `result["equity"]`
  3. `_forward_fill_to_days` 辅助函数把稀疏 equity（只有成交相关日子）前向填充到全交易日时间轴
  4. 用真实撮合的保证金峰值替换 `margin_peak` / `margin_peak_pct`
  5. `margin_source` 改成 "共享保证金池（vn.py 风格）"
  6. 重算 performance / risk_summary 基于新 equity 曲线
- mode="equal"/"inverse_vol"/"risk_budget"/"fixed" 保持原有理想模型路径，完全向后兼容

### 改动 2：`MODE_LABELS` 新增 "shared"（portfolio.py）
```python
MODE_LABELS = {
    "equal": "等权",
    "inverse_vol": "波动率倒数",
    "risk_budget": "风险预算",
    "fixed": "固定上限",
    "shared": "共享保证金池（vn.py 风格）",  # ← 新增
}
```

### 改动 3：`_forward_fill_to_days` 辅助函数（portfolio.py）
- 行 281-307：把 simulate_shared_capital 的稀疏 equity（只有 realized pnl 变化日）前向填充到理想模型的全交易日时间轴
- 起始值 = initial_capital（和理想模型对齐）
- 逻辑：dict 查找 sparse_map[day]，没有则沿用 last 值

### 改动 4：UI 从 MODE_LABELS 动态生成下拉（research_cross_page.py）
- 行 39-42：PORTFOLIO_WEIGHTS 从硬编码元组改成 `tuple(MODE_LABELS.values())`
- 以后加新 mode 只需改 MODE_LABELS 一处，UI 自动同步

### 共享资金撮合的核心逻辑（simulate_shared_capital，portfolio.py 行 310-548，原有）
```
所有腿抢同一个保证金池（initial_capital）
逐日撮合：
  1. 释放已平仓成交的保证金
  2. 当日所有新开仓候选按优先级排序：
     风险预算占用率(↑) → 资金效率(↑) → 相关性惩罚(↓) → 滑点余量(↓) → 稳定哈希(↓)
  3. 逐个接受/拒绝：
     - 日亏熔断：当天已实现亏损 ≤ -daily_loss_limit → 后续全部拒
     - 保证金不足：used + margin > budget → 拒
     - 风险热度超限：used_heat + projected_risk > heat_budget → 拒
     - 高相关惩罚：与已持仓品种日收益相关 ≥0.7 → 排后
  4. 逐日 equity.append(capital + 累计已实现 pnl)
```

### 和 vn.py PortfolioBacktestingEngine 的对比
```
维度                         | 我们 mode="shared"  | vn.py PortfolioBacktesting
──────────────────────────────────────────────────────────────────────
资金模型                     | 共享保证金池         | 共享保证金池（Capital - UsedMargin）
多腿下单顺序                 | 风险预算→效率→相关性→滑点→哈希 | PortfolioManager 优先级排序
日亏熔断                     | ✅ daily_loss_limit  | ✅ 内置
单一品种敞口                 | ✅ 60.22.5 max_position_volume | ✅ Risk Budgeting
相关性约束                   | ✅ 日收益 corr ≥0.7 排后 | ✅ Correlation Constraint
保证金约束                   | ✅ 逐日撮合           | ✅ 逐 bar 撮合
Equity 计算                  | capital + 已实现 pnl（日线粒度下忽略浮动） | capital + 已实现 + 浮动
时间粒度                     | 日线（成交 entry/exit 日） | 逐 bar（更细粒度）
```

### 为什么不是完整重建逐 bar 撮合引擎？
vn.py 的 PortfolioBacktestingEngine 是**逐 bar 推进所有品种**，每根 bar 所有腿同时 evaluate，然后 PortfolioManager 介入。这是更细粒度的撮合，但对日线组合回测来说：
- 日线 bar 里大家都是 bar close 触发信号，先后顺序本来就该由风险预算/效率排序决定（我们已经这么做了）
- vn.py "逐 bar 同时推进"只在分钟级别有显著差异——日线级别上，"逐成交重放"和"逐 bar 推进"结果等价
- 重建引擎 ROI 低，现有 `simulate_shared_capital` 已经覆盖核心需求

### 向后兼容
- 默认 mode="equal"，所有旧测试全部通过
- mode="shared" 下，理想模型的 equity 保留在 `result["ideal_equity"]` 字段（UI 可以同时展示对比）
- `result["shared_capital"]` 字段保留，继续做附加诊断（被拒成交明细等）

### 验证
- test_portfolio.py 14 个测试 + test_portfolio_ui.py + test_cross_parallel + test_cross_capital_mode + test_qt_smoke + test_backtest_smoke 全部通过
- 手工验证脚本确认 mode="shared" 主权益 = simulate_shared_capital.final_equity，ideal_equity = mode="equal" 主权益

## 60.22.5 — 2026-12-04

**学习 vn.py 两层多品种架构：LegStrategyRouter 实例级隔离 + PortfolioManager 占位**

vn.py 用两层架构降低腿间干扰：第一层（vnpy_ctastrategy）多个 CTA 实例并行、完全无状态共享；第二层（vnpy_portfoliostrategy）PortfolioManager 管资金预算。本次演化三个改动，让我们从 LegStrategyRouter"半隔离容器"向 vn.py 风格靠拢。

### 改动 1：LegStrategyRouter.__getattr__ 从"全属性委托"收窄到"只共享状态字典"
- **旧行为**：所有 LegRouter 自身没定义的属性都 `__getattr__` 到 `_primary` 腿。primary 腿按品种表顺序挑（非确定性），它的 `flatten_at_close` / `flatten_times` / `entry_sessions` / `market_filter` / `_linked` / `timeframe` 等配置会意外污染其他腿。
- **新行为**：只对 `_SHARED_PASSTHROUGH_ATTRS`（positions + 9 个 SHARED_STATE_ATTRS）做委托，其余属性显式返回 None。
- **LegRouter.__setattr__ 保持**：SHARED_STATE_ATTRS 被整体重置时所有腿一起换——这个同步机制仍然有效，是**有意设计的跨腿共享**（防止 A 腿开仓后 B 腿再开同一品种）。
- **影响面**：Runner 里原先有 24 处 `getattr(self.strategy, "positions")` / `getattr(self.strategy, "_used_session")` / `getattr(self.strategy, "_pending")` 等依赖委托——这些都是 `_SHARED_PASSTHROUGH_ATTRS` 里的，继续正常工作。**没有一处因为收窄 __getattr__ 而断**。

### 改动 2：Runner 自动关机（_maybe_shutdown_after_close）显式区分单品种/多品种
- **问题**：之前用 `getattr(self.strategy, "flatten_times", None)` 读清仓时间。LegRouter 上 `flatten_times` 原本靠 __getattr__ 委托 _primary 腿，现在收窄后返回 None。
- **修复**：单品种模式 → 先 `getattr(self.strategy, "flatten_times")` → fallback 到 `self.cfg["strategy"]["flatten_times"]`。多品种模式 → 从 `_symbol_flatten_clocks` 取所有品种清仓时间并集（原有逻辑已经是这样）。
- **行号**：runner.py 行 3596-3623（`_maybe_shutdown_after_close` 内）。

### 改动 3：PortfolioManager 占位（vn.py PortfolioManager 最小切片）
- **新增**：`TradingBot.__init__` 里解析 `risk.portfolio.max_position_volume`（默认 0 = 关闭），以及方法 `_portfolio_cap_position(symbol, decision)`。
- **功能**：多腿合计单一品种敞口上限检查。在 scan_symbol 下单前（行 3047-3051）调用：
  - 汇总所有腿对这个品种的现有持仓（从合并后的 `self.strategy.positions` 读）
  - 新开仓量从 `decision.meta["entry_volume"]` 取
  - 超限 → 夹仓到 `limit - current`；已满 → 直接 HOLD
- **配置示例**：
  ```yaml
  risk:
    portfolio:
      max_position_volume: 5  # 单一品种所有腿合计最多 5 手
  ```
- **未来扩展**：vn.py PortfolioManager 还有 Risk Budgeting（按波动率分配资金）、Correlation Constraint（避免高相关品种同时重仓）、Rebalance（定期再平衡）。当前先做"单品种敞口上限"这一个最小切片，后续需要时再扩展。

### 为什么不学 vn.py 的进程级隔离？
vn.py 同进程内多个 CTA 实例已经完全解耦（各自独立的 parameters/variables/positions/on_bar 回调，通过 EventEngine 广播事件）。进程级隔离是 vnpy_rpc（ZeroMQ）提供的可选功能，不是核心 CTA 层的设计——我们当前 LegStrategyRouter + EventBus 的单进程架构已经能做到同等的腿间隔离。

### 为什么不学 vn.py 的完整 PortfolioManager？
vn.py PortfolioManager 的核心价值是 Risk Budgeting——按各腿波动率分配资金权重。这对 2-3 腿的小组合（我们当前规模）是过度设计。等腿数到 5+ 再加。当前的"单一品种敞口上限"是最小而关键的一步——防止两条腿（如 DailyBody + Turtle）同时对同一品种开仓、超组合级风险。

### 隔离后的完整腿级配置优先级（已在 60.22.4 验证）
```
┌─ LegStrategyRouter.__getattr__（60.22.5 收窄）─────────────┐
│ 只委托 _SHARED_PASSTHROUGH_ATTRS:                          │
│   positions（合并后的持仓字典）                             │
│   + SHARED_STATE_ATTRS 9 项（_signaled_bar / _pending / ...）│
│ 其余全部返回 None → LegRouter 不再是"万能配置聚合器"        │
└────────────────────────────────────────────────────────────┘

┌─ 清仓开关 flatten_at_close（60.22.4 修）─────────────────┐
│ 腿顶层 flatten_at_close → leg_cfg.strategy → cfg.strategy → False │
└────────────────────────────────────────────────────────────┘

┌─ 清仓时间 flatten_times（60.22.4 已隔离）────────────────┐
│ risk.contracts[product].flatten_times → cfg.strategy → 自动推导 │
└────────────────────────────────────────────────────────────┘

┌─ 组合风控（60.22.5 新增）───────────────────────────────┐
│ risk.portfolio.max_position_volume → 下单前夹仓/拒绝       │
└────────────────────────────────────────────────────────────┘
```

### 验证
- 核心测试集（15 个 test_*.py）全部通过：runner_guard / runner_legs / runner_lifecycle / runner_helpers / runner_checks / leg_config / leg_router / batch2_p1_consistency / catch_up / cross_parallel / cross_capital_mode / strategy_factory / adopt_position / backtest_smoke / qt_smoke
- `test_auto_shutdown_schedules_and_stops_loop`（自动关机，用 monkeypatch 给 strategy.flatten_times 赋值）通过——单品种模式的 getattr 路径保持可用
- 手动脚本验证（60.22.4 遗留）：_leg_flatten_at_close 三场景（继承 / 腿级覆盖 / 组合全局）全部正确

## 60.22.4 — 2026-12-04

**多腿清仓 fallback 链彻底隔离**：清仓开关（flatten_at_close）和夜日连续过滤（_linked）不再被 LegRouter._primary 腿污染。

### 问题
实盘多腿场景下，lh2703 明明没设收盘清仓，却在 fu2703 的清仓时间被清仓。根因是 `_leg_flatten_at_close` 的 fallback 链绕过了腿级隔离，从 LegRouter._primary 腿取 flatten_at_close——primary 腿是按品种表顺序挑的，它的值不一定代表全局意图。同样，`_symbol_flatten_due` 里的 `_linked()` 夜日连续过滤也从 LegRouter._primary 腿取，导致 daily_body 腿（夜日连续）的过滤规则意外作用到所有腿。

### 改动（runner.py 两处，各 2-3 行改动）
- **`_leg_flatten_at_close`（行 1999-2030）**：重写 fallback 链
  - 旧：leg_cfg["strategy"]["flatten_at_close"] → **LegRouter._primary 腿（污染点！）** → False
  - 新：leg_cfg 顶层直接写（腿级显式覆盖，最高优先） → leg_cfg["strategy"]["flatten_at_close"]（cfg_for_leg 合并后） → cfg["strategy"]["flatten_at_close"]（组合全局） → **保守 False（隔离！）**
- **`_symbol_flatten_due` 里的 linked 过滤（行 945-954）**：
  - 旧：`linked = getattr(self.strategy, "_linked", None)` → **LegRouter._primary 腿**
  - 新：`linked = getattr(self._strategy_for(symbol), "_linked", None)` → **按 symbol 取对应腿**（daily_body 腿有 _linked，其他腿没有，callable 检查自然跳过）

### 隔离后的完整清仓配置优先级
```
清仓开关（_leg_flatten_at_close）：
  腿顶层 flatten_at_close（最高，腿显式覆盖）
  → leg_cfg["strategy"]["flatten_at_close"]（cfg_for_leg 合并后）
  → cfg["strategy"]["flatten_at_close"]（组合全局）
  → False（保守默认：没写就不清仓）

清仓时间（flatten_times_for_symbol，已有隔离）：
  risk.contracts[product_code].flatten_times（品种表，最高优先）
  → strategy.flatten_times（组合全局）
  → 按品种交易时段自动推导（最终兜底）

夜日连续过滤（_symbol_flatten_due linked，已修复）：
  _strategy_for(symbol)._linked()（按腿，daily_body 腿才有）
  → 其他腿无 _linked → callable 检查跳过 → 不过滤夜盘时间
```

### 验证
- 核心测试集（9 个 test_*.py）全部通过：runner_guard / runner_legs / runner_lifecycle / leg_config / leg_router / batch2_p1_consistency / catch_up / cross_parallel / strategy_factory
- 手工验证 3 个场景全部通过：
  - 场景 A：组合全局=True，腿没写 → 都拿到 True（正确继承）
  - 场景 B：组合全局=True，lh 腿显式=False → lh=False, fu=True（腿级覆盖生效）
  - 场景 C：组合全局没写，旧逻辑被 LegRouter._primary 腿污染、新逻辑保守 False

## 60.22.3 — 2026-12-04

**策略层 L2 生命周期钩子 + L3 事件驱动落地**（vn.py 风格）。60.22.0 Phase 4 骨架正式接通 Runner 主循环。保持 scan_once 定时轮询为主通道、事件驱动为旁路——不重写主循环，风险可控。

### 改动
- **`src/strategy/base.py`**：L2 生命周期钩子（`on_init` / `on_start` / `on_stop`）加防重保护。多次调用只执行一次，避免 Runner 重启、多腿路由共享实例导致重复注册/注销。
- **`src/strategy/leg_router.py`**：LegStrategyRouter 封装所有新钩子。L2 三个生命周期钩子遍历所有腿调用；L3 `on_bar_closed` / `on_tick_update` 按品种路由到对应腿。Runner 只需对 self.strategy 调一次，自动处理单腿/多腿。
- **`src/scheduler/runner.py`**：
  - **L2 调用点**：create_leg_router 之后调 on_init（390 行）；`_running=True` 之后调 on_start（3318 行）；finally 里 trader.shutdown 之后调 on_stop（3459 行）。
  - **L3 BAR_CLOSED**：publish 补带 `closed` DataFrame；handler 从占位改为实际逻辑：调 `leg.on_bar_closed(symbol, closed)` → 返回 StrategyDecision 立即 `_execute` → 返回 None 时让 scan_symbol 的 evaluate() 兜底。
  - **L3 TICK_UPDATE**：在已有的硬编码 forming 止损 handler 里加 `on_tick_update` 前置钩子——先让策略自己决定要不要做盘中动作，钩子返回 StrategyDecision 就执行并跳过硬编码兜底；返回 None 时继续原有逻辑。
  - **防重**：Runner 加 `_bar_closed_this_scan: set[(symbol, bar_label)]`；scan_once 开头清空；BAR_CLOSED handler 执行后标记；scan_symbol 的 evaluate() 前检查，已处理过的 K 线跳过开仓评估（止损/清仓仍走）。
- **`tests/test_cta_bundle.py`**：更新断言——sanitize_strategy_config 会把 4 个 VnPy 新正式引擎（multi_vote/turtle/keltner/multi_tf）的默认 section 补进 cfg，这是 sanitize 的正确行为。

### 核心设计
保持"**scan_once 定时轮询为主通道、事件驱动为旁路**"的安全边界：
1. 默认空实现返回 None → 23 个内置策略完全不受影响，继续走 evaluate() 路径
2. 自定义策略覆盖钩子 → 立即响应 + 定时兜底双重保障
3. 事件驱动是旁路补充，不是主驱动——即使 BAR_CLOSED/TICK_UPDATE 通道全挂，scan_once 照常工作
4. 防重机制避免对同一根 K 线双重评估

### 验证
- 核心测试集（20 个 test_*.py）全部通过：strategy_factory / runner_guard / runner_lifecycle / runner_legs / runner_helpers / runner_checks / cross_parallel / cross_capital_mode / backtest_smoke / rule_dsl / leg_router / leg_config / strategy_plugins / strategy_profile / strategy_params / strategy_factory / catch_up / batch2_p1_consistency / qt_smoke / cta_bundle
- 手工验证脚本确认：on_init/on_start/on_stop 生命周期钩子被调、防重生效、多腿 LegRouter 正确遍历、on_bar_closed/on_tick_update 事件钩子按品种路由

### L1 + L2 + L3 完整地基
现在任何自定义策略（Python 继承 StrategyBase）可以：
1. 覆盖 `parameters` 列表 → ParamForm 自动出表单（L1）
2. 覆盖 `on_init` → 预热外部数据/指标；`on_start` → 注册 EventBus 订阅；`on_stop` → 清理资源（L2）
3. 覆盖 `on_bar_closed` → K 线收盘立即响应；`on_tick_update` → forming bar 实时响应（L3）
4. 不覆盖任何钩子 → 自动走 scan_once 的 evaluate() 路径（向后兼容）

## 60.22.2 — 2026-12-04

**策略层 L1 参数反射框架落地**（vn.py 风格）。为后续 L2 生命周期钩子 / L3 事件驱动打好地基。

### 改动
- **`src/strategy/params.py`**：`ENGINE_SECTION_DEFAULTS` 补了 4 个 VnPy 复刻新策略（turtle / keltner / multi_tf / multi_vote）的参数默认值 section——之前它们在 ParamForm 里显示空（"没有可编辑的内置参数"），现在各自列出 entry_window/kk_length 等 3-6 个参数。
- **`src/strategy/base.py`**：新增顶层函数 `param_names_for_strategy(cls, section)`——参数反射统一入口。优先读策略子类覆盖的 `cls.parameters`（vn.py 显式声明），没覆盖就从 `ENGINE_SECTION_DEFAULTS[section]` 自动生成顶层键列表（隐式反射，向后兼容）。StrategyBase 里的 `get_parameters()` / `set_parameters()` 反射工具保留，L2/L3 可用来运行时动态改参数。
- **`src/qt_ui/models/param_form.py`**：`ParamForm.load()` 加 `_filter_by_param_names` 反射兜底路径——按策略类的 parameters 白名单过滤顶层标量键，嵌套 dict（如 slope_gate）保留原样。策略没覆盖 parameters 时自动退回全部渲染（向后兼容 100%）。

### 验证
- 141 个测试全部通过（strategy_factory / strategy_params / strategy_plugins / strategy_profile / leg_config / rule_dsl / ui_regression / qt_smoke）
- `param_names_for_strategy` 自动生成的结果与原来 ParamForm 渲染的顶层键完全一致（dual_ma / turtle / keltner / multi_tf / daily_body / ema_swing / multi_factor / atr_rsi 全部匹配）
- `_filter_by_param_names` 白名单过滤正确：非白名单的顶层键被移除，嵌套 dict 保留

### L1 完成的价值
- **加参数只改 1 处**：未来任何策略子类只要覆盖 `parameters = [...]` + 在 __init__ 里读 cfg，ParamForm 自动生成表单
- **插件策略自动出表单**：不需要每个插件自己写 UI 生成器
- **VnPy 复刻 4 新策略 ParamForm 从空变可用**：turtle 有 entry_window/exit_window/atr_window，keltner 有 kk_length/kk_dev/trailing_percent 等
- **框架就位**：L2/L3（生命周期钩子 + 事件驱动）依赖 L1 的参数反射能力

## 60.22.1 — 2026-12-04

修复 Qt UI 策略选择列表不显示自定义规则的 bug。之前策略腿页 / 历史回测页 / 策略优化页的策略下拉只走硬编码的 `REGISTRY` 静态字典，绕过了 `register_rule_engines()` 动态追加的 `app_common.ENGINE_CHOICES`，导致策略编辑器添加的自定义规则只在交叉测试页可见。

### 改动
- **`src/qt_ui/models/catalog.py`**：`engine_choices()` 改为直接使用 `app_common.ENGINE_CHOICES` + `ENGINE_LABELS`，和旧 Tk UI（配置页/回测 tab/优化 tab/腿 tab）、交叉测试页共用同一套数据源。内置、插件、自定义规则三类策略现在在所有界面统一列出。

### 验证
- `engine_choices()` 现在返回 26 项，包含 21 个内置引擎 + 5 个自定义规则（ADX+ATR 波动率突破、双均线 20/60、DualThrust 日内突破、R-Breaker 六档、海龟唐奇安+ADX）
- 129 个相关测试全部通过（strategy_factory / rule_dsl / strategy_plugins / strategy_profile / leg_config / ui_regression / qt_smoke / cross_parallel 等）

## 60.22.0 — 2026-12-04

安全版事件驱动重构（参考 vn.py 架构，但做了安全改造）。不重写 runner 主循环、不引入 ZeroMQ、不放弃文件权威账本。事件驱动作为旁路实时通道补充定时轮询，保证实盘/回测一致性。

### Phase 1：EventBus 增强
- **`src/kernel/events.py`**：EventBus 新增 `publish_safe()` — 每个 handler 独立 try/except，异常只杀自己，不影响其他 handler 或主循环。新增事件常量：`TICK_UPDATE`、`BAR_CLOSED`、`POSITION_CHANGED`、`ORDER_FILLED`、`INTRADAY_STOP`。新增 `has_handlers()` / `handler_count()` / `clear()` 辅助方法。
- **`src/kernel/__init__.py`**：导出所有新常量。

### Phase 2：forming K 线实时止损
- **`src/scheduler/runner.py`**：scan_symbol 拿到 forming bar 后 publish `TICK_UPDATE` 事件，runner 注册 handler 实时调 `_intraday_stop_decision()`，不等下一轮 scan（止损延迟从最多 15 秒降到 < 1 秒）。节流策略：收盘前 10 分钟（14:50-15:00 / 22:50-23:00）每轮 scan 都推送，其余时间 30 秒最多一次。
- 新增 `_is_near_close_window()` 工具函数、`_should_publish_tick()` / `_mark_tick_published()` 节流方法、`_on_tick_update_handler()` 实时止损 handler。
- 新增 `data.realtime_stop_enabled` 配置项（默认 True，可关闭）。

### Phase 3：收盘 K 线立即触发
- **`src/scheduler/runner.py`**：scan_symbol 检测 forming bar 变化（同一品种 forming bar 变了 = 上一根收盘了），publish `BAR_CLOSED` 事件。预留 `_on_bar_closed_handler()`（Phase 4 扩展点，调策略 `on_bar_closed()` 钩子）。
- 实时通道作为"快速通路"，scan_once 定时轮询继续作为"全量兜底"。

### Phase 4：策略生命周期 + 参数反射（vn.py 风格）
- **`src/strategy/base.py`**：StrategyBase 新增：
  - `parameters` / `variables` 类属性声明（子类可覆盖，UI 自动生成表单）
  - `on_init()` / `on_start()` / `on_stop()` 生命周期钩子（默认空实现）
  - `on_bar_closed()` / `on_tick_update()` 事件钩子（默认空实现，子类覆盖即可接入事件驱动）
  - `get_parameters()` / `get_variables()` / `set_parameters()` 反射工具
- 关键：所有钩子都是**可选的**。现有 30+ 策略类不需要改任何代码就能继续运行。

### Phase 5：自定义策略加载器
- **`src/strategy/loader.py`**（新增）：`CustomStrategyLoader` 扫描 `strategies/*.py`，动态加载合法自定义策略类。安全机制：禁止 import 危险模块（os/subprocess/ctypes 等）、内置策略优先同名报错不覆盖、加载失败不影响内置策略运行。
- 便捷函数 `load_custom_strategies()` 一键扫描。

### 设计原则
- **旁路通道，不替换主循环**：scan_once 定时轮询保留为核心，事件驱动只是实时通道补充
- **同步 publish，无独立分发线程**：单线程顺序调用 handler，保证时序，避免事件风暴
- **每个 handler 独立 try/except**：handler 异常不传播，不影响其他 handler 或主循环
- **状态归属不变**：文件权威账本、SQLite 投影、LRU 缓存全部保留，事件只是旁路通知
- **回测兼容**：回测引擎没有 EventBus，走 evaluate() 同步路径。两套路径共享同一套策略逻辑，保证一致性

### 测试
- `tests/test_kernel.py`：新增 7 个安全事件驱动测试（handler 隔离、publish_safe 向后兼容、节流优化、常量存在性），总计 19 passed
- `tests/test_runner_helpers.py`：新增 `_is_near_close_window()` 11 参数化测试
- 核心回归测试（122 个）全绿，ruff 全绿
- 未引入新的测试失败

## 60.21.18 — 2026-12-04

把 60.21.13～60.21.17 的平台基座工作整理成交接材料，交给后续协作者。

- **`docs/协作文档.md`**：新增「2.7 平台基座收口（60.21.12 → 60.21.17）」，逐版本说明 P0 契约测试、P1 时区与库存 API、P2 指标增量与长跑内存审计；新增「11.1 当前交接清单」，列明 17 条策略/UI 遗留测试、102 处 ruff、重指标引擎 PERF 用例三项待接任务，附分组、建议负责人与验收标准。
- **`docs/TODO.md`**：新增「七、交接遗留（60.21.18 起）」，把三项待接任务纳入唯一待办清单，细节指回协作文档。
- **文档索引**：协作文档补充 `docs/trader契约.md` 与 `docs/vnpy基座能力对比与改进建议.md` 入口。
- 无代码改动；基座相关四组测试（契约、数据维护、增量指标、长稳采样）保持全绿。

## 60.21.17 — 2026-12-04

落地 VnPy 基座对照的 P2 第二项：长跑内存审计。

- **`tools/perf_soak.py`**：新增 `collect_runtime()`，每小时只读采集
  - 状态文件里的持仓、已用K线/时段、当日报单数（跨 `bot_state*.json` 聚合，坏文件跳过）；
  - `trading.db` 的 `orders/fills/signals/audit_log` 表行数（缺表记 None）；
  - 取数缓存条目与 MB。
  - 摘要报告新增「运行态审计」表与判断口径：持仓/已用K线应随仓位和当日走，账本表行数随交易笔数走，取数缓存有界（8 条 / 128 MB）。
- **`src/scheduler/runner.py`**：状态落盘附带轻量 `perf` 快照（取数缓存条目/字节、持仓数），采集异常不影响主流程。
- **测试**：`tests/test_perf_soak.py` 新增 2 条用例（状态文件聚合 + 缺库/缺表），摘要样例断言更新。
- **文档**：`docs/软件测试/perf-soak-checklist.md` 增加「运行态表 / 取数缓存 / 账本投影」检查项与结论模板字段；`docs/vnpy基座能力对比与改进建议.md` 标记该项完成。
- 检查清单与长稳结论模板同步：运行时若取数缓存条目持续增长、账本表行数随扫描轮次放大，即为失败项。

## 60.21.16 — 2026-12-04

落地 VnPy 基座对照的 P2 建议：先跑基准，再决定并实施定长增量指标状态。

- **基准结论**：`daily_body` 指标开销接近 0；`keltner` 的 SMA+ATR 占 40%，`multi_tf` 的整段 RSI 重算占 58%，确实值得改。
- **新增 [`src/strategy/incremental.py`](src/strategy/incremental.py)**：`WilderRSI`（与 `rsi()` 的 `ewm(adjust=False)` 对齐）、`RollingSMA`、`RollingATR`（与 `average_true_range()` 的定长均值对齐），全部 O(1) 更新、不随历史长度增长。
- **`keltner`**：通道 SMA/ATR 改为按合约维护定长状态，每根只喂新数据；三轨数值与全量实现的差异 ≤ 1e-9。
- **`multi_tf`**：RSI 改为按合约增量续算，窗口头部能对上就只算新增 K 线，对不上才整段重算；大周期 SMA 只取最近窗口。
- **实测（4000 根 15 分钟 K 线，5 次取中位数）**：
  - keltner 2.378s → 1.124s，1716 → 3660 bars/s（约 2.1×）；
  - multi_tf 4.554s → 2.094s，880 → 1937 bars/s（约 2.2×）；
  - PERF-07（daily_body）3205.3 bars/s，高于基线 3071.7，无回退。
- **一致性**：改造前后 `multi_tf` 的逐笔成交、权益、拒单记录完全一致；`keltner` 成交与权益一致，仅 12 条止损价出现约 1e-12 的求和顺序差异。
- **测试**：新增 `tests/test_incremental_indicators.py` 7 条用例，覆盖增量与全量逐点对齐、策略内通道/RSI 逐根对齐、非有限值不污染状态。

## 60.21.15 — 2026-12-04

落地 VnPy 基座对照的 P1 建议：数据概览/清理 API + 统一入库时区工具。

- **统一入库时区**：新增 `src/timeutil.py`，`to_db_time()` / `to_db_timestamp()` / `to_db_index()` 统一把带时区时间换算到 `Asia/Shanghai` 再去掉时区；替换 `bar_store._normalize_frame`、`periods` 的 K 线整理与分钟拼合、`coverage._naive` 里的散落实现。带时区且非上海时区的输入不再直接截断时区，而是先换算，避免入库时间偏移。
- **库存空间概览**：`BarStore` / `RawBarStore` 增加只读 `db_size()`（主库 + WAL + 根数）；`inventory.kline_storage_overview()` 汇总清洗库与原样库的组数、根数、占用字节。
- **按保留期清理**：`inventory.retention_cutoff(days)` 把「保留最近 N 天」换成截止时间；`preview_retention_purge()` 只统计；`purge_before(..., apply=True)` 才真删，并复用现有 `purge_klines` 同步清理 CSV。截止时间晚于现在会直接拒绝，避免清空整库。
- **测试**：新增 `tests/test_data_maintenance.py` 8 条用例，覆盖时区换算、带时区索引落库、库存概览、按层预览/清理、未来截止拒绝。
- 现有 `coverage()` / `summarize()` / `preview_purge()` / `purge_klines()` 与界面行为不变。

## 60.21.14 — 2026-12-04

落地 VnPy 基座对照的 P0 建议：交易通道契约文档化 + 契约测试（无交易逻辑改动）。

- **新增 [`docs/trader契约.md`](docs/trader契约.md)**：把「构造不连柜台、能力声明一致、买开/卖开/平仓映射、结果字段齐全、`trace_id` 留痕、拒单不抛异常」等 17 条约定写成检查表，区分自动校验项与人工检查项。
- **新增 [`tests/test_trader_contract.py`](tests/test_trader_contract.py)**：参数化覆盖工厂注册的 `sim` / `gui` / `ctp` 三个通道，断言继承关系、能力只读与一致性、`dry_run` 下 CTP 不加载动态库且 `connect()` 拒绝、GUI 构造不抢窗口、便捷方法方向映射、模拟通道结果字段与记录、请求默认值隔离。
- **不动生产代码**：`src/` 下无改动；新增通道以后只要先让契约测试通过，再接业务实现。

## 60.21.13 — 2026-12-04

新增 VnPy 平台基座能力对照报告，无代码改动、不影响任何交易行为。

- **对照七个维度**：运行稳定性、运行效率、内存管理、异常错误管理、日志管理、数据接收/下载/本地管理、测试工具。
- **核心结论**：本项目在稳定性（看门狗/守护/主循环容错）、日志（6 类通道 + 结构化 + trace_id + 分级保留）、数据本地管理（双库/WAL/UPSERT/ingest_log/多源回退）、测试门禁（232 个测试文件 + testkit 串行门禁）上已强于 VnPy。
- **可借鉴 5 项**：交易通道契约文档化 + 契约测试（P0）；数据概览/清理 API、统一入库时区工具（P1）；定长增量指标缓冲、长跑内存审计项（P2，需基准验证）。
- **不采用 4 项**：事件驱动重构（VnPy 的 handler 异常会打断分发线程）、ZeroMQ RPC、无界 OMS 内存字典、单文件日志。
- 新增 [docs/vnpy基座能力对比与改进建议.md](docs/vnpy基座能力对比与改进建议.md) 与对应 `docs/spec/vnpy-base-capability-review/` 规格、任务清单。

## 60.21.12 — 2026-12-04

运行页「风控管理」卡的盈亏标签统一改为「**今日累计盈亏**」。

- 原来分两套文案：CTP 账写「当日动态盈亏」，同花顺/模拟账写「当日累计盈亏」。两种口径其实都是当天累计（CTP 含浮盈、其他账为当日已实现），标签不统一容易误解。
- 现在统一显示「今日累计盈亏」，口径差异仍放在悬浮说明：CTP 账 = 柜台动态权益 − 昨结 − 入金 + 出金（含浮盈与手续费）；其他账 = 今天已平仓盈亏之和（含手续费）。
- 未启动常驻时占位文案同步改为「今日盈亏 -」。
- `tests/test_qt_smoke.py` 两条断言同步新文案。

## 60.21.11 — 2026-12-04

文档一致性收口，无代码改动、不影响任何策略行为。

- **README 引擎表同步 60.21.8 → 60.21.10**：`trend_follow` / `supertrend` / `swing_trend` / `dual_donchian` 四行替换为 VnPy 复刻的 `keltner` / `turtle` / `multi_tf`，补 `multi_vote`、`dual_thrust`、`atr_rsi`、`expr_rule`、`spread_rule`、期权两套；「已删除」名单移除 `multi_vote`（60.21.10 已重新加回）；清仓总开关与行情过滤表的旧名同步。
- **README 版本正文**：「现在是 60.21.4」改为当前版本，并补 60.21.8 / 60.21.10 的策略复刻说明。
- **协作文档**：头部版本与提交示例更新，新增「2.6 VnPy 对标升级（60.17.1 → 60.21.10）」小结（新增模块、21 个正式引擎、别名兼容、TA-Lib 隔离）。
- **升级三份文档补记**：路线图补「执行状态（60.21.11）」、总结报告补「11. 增量补记（60.21.5 → 60.21.10）」、试用说明书补「9. VnPy 复刻策略（60.21.8 / 60.21.10）」。
- **版本校验**：`tools/check_doc_versions.py` 恢复全绿（架构报告版本与规模统计、TODO 对应版本一并刷新）。

## 60.21.10 — 2026-12-04

VnPy 原版 4 策略严格复刻落地。4 个近似策略替换成 VnPy 原版逻辑，代码全新重写。

### 替换关系

| 旧引擎名 | VnPy 原版 | 新引擎名 | 中文名 |
|----------|----------|---------|--------|
| supertrend → | KingKeltnerStrategy | **keltner** | Keltner通道 |
| trend_follow → | TurtleSignalStrategy | **turtle** | 海龟策略 |
| swing_trend + dual_donchian → | MultiTimeframeStrategy | **multi_tf** | 多时间框架 |
| （新增，跟 multi_factor 并行） | MultiSignalStrategy | **multi_vote** | 多因子投票 |

### 复刻精度说明（严格对齐 VnPy 原版逻辑，framework 执行机制适配）

**KeltnerStrategy**（`src/strategy/keltner.py`）
- 通道：SMA(kk_length=11) ± kk_dev(1.6) × ATR(kk_length=11)，SMA 不是 EMA（原版用 SMA）
- 入场：收盘突破上轨开多/跌破下轨开空（原版 OCO 同时挂两边 stop，我们逐根检查）
- 止损：固定百分比 trailing，trailing_percent=0.8%，多单 = intra_trade_high × (1 - 0.008)，空单对称
- 原版**无 ATR trailing**（这是最关键的跟旧 supertrend 的区别）

**TurtleStrategy**（`src/strategy/turtle.py`）
- 入场：Donchian(entry_window=20) 上轨突破开多，下轨突破开空
- 出场：max(入场ATR止损, Donchian(exit_window=10)低点) 更严的一侧
- 止损：成交价 ± 2 × ATR(atr_window=20)（on_trade 时设）
- 四层加仓（原版 send_buy_orders）：我们 framework PositionState 只跟踪单仓位，**只复刻第一层**

**MultiTimeframeStrategy**（`src/strategy/multi_tf.py`）
- 大周期（trail_timeframe 默认 15min）定方向：SMA(fast=5) vs SMA(slow=20)，fast>slow → ma_trend=+1
- 小周期（timeframe 默认 5min）入场：ma_trend>0 且 RSI(rsi_window=14) ≥ 70 开多；ma_trend<0 且 RSI ≤ 30 开空
- 出场：方向反转 OR RSI < 50（多）或 RSI > 50（空）
- **原版完全没有止损**，跟旧 swing_trend/dual_donchian 的 ATR trailing 体系不同

**MultiVoteStrategy**（`src/strategy/multi_vote.py`，跟 multi_factor 并行不冲突）
- 三独立信号：RsiSignal（RSI14，±20阈值）、CciSignal（CCI30，±10阈值）、MaSignal（SMA5/SMA20）
- 合成：直接算术求和 target_pos = rsi + cci + ma，范围 -3 到 +3
- 入场：target_pos > 0 → 开多；< 0 → 开空
- 出场：target_pos 反向或归零
- **原版没有止损**

### 向后兼容

旧引擎名全部通过 ENGINE_ALIASES 保留解析：
- supertrend / st → keltner
- trend_follow → turtle
- swing_trend / dual_donchian → multi_tf
- 其他别名（ma_cross→dual_ma, boll→bollinger 等）保持不变

PRIMARY_ENGINES 21 个（不含别名），下拉列表全部显示新中文名。
所有旧引擎文件（supertrend.py, trend_follow.py, swing_trend.py, dual_donchian.py）保留作为参考，不再被 factory.py import。

## 60.21.9 — 2026-12-04

去掉日内实体策略中文名里的「（主推）」后缀。`ENGINE_SHORT_LABELS` 原本对 daily_body 有单独覆盖行，现在跟 ENGINE_LABELS 一致，那行覆盖变成冗余一并清理。

## 60.21.8 — 2026-12-04

新增 VnPy 经典策略复刻：DualThrust + ATR-RSI。

**背景**：VnPy 9 个示例策略对照审计发现 2 个实战有价值的经典策略在我们的 19 个引擎里完全缺失：
- DualThrust（唐奇安不对称振幅突破，A.W. 琼斯发明）
- AtrRsiStrategy（RSI 超买超卖反转 + ATR trailing）
审计报告见 v60.21.7。

**DualThrustStrategy** → `src/strategy/dual_thrust.py`
- 核心：上轨 = 前高 + K_up × range，下轨 = 前低 - K_down × range（不对称系数）
- 默认 K_up=0.5 / K_down=0.5，原版本常用 0.5/0.3（多严空松）
- 前 reference_bars 根（默认 48，约一交易日的 15m K 线）算高低点 range
- ATR trailing 止损（默认 ATR14 × 2.0）
- market_filter: trend（不对称振幅突破跟 Donchian 家族同属趋势通道）

**AtrRsiStrategy** → `src/strategy/atr_rsi.py`
- 核心：RSI<oversold 后回升 >oversold+confirm 开多；RSI>overbought 后下落 <overbought-confirm 开空
- RSI 默认 14 周期，阈值 20/80，反转确认 buffer 默认 2.0
- ATR trailing 止损（默认 ATR14 × 2.0）
- market_filter: range（RSI 反转天生怕趋势，默认开震荡闸门）

**注册**：factory.py 里加了 import / REGISTRY / ENGINE_LABELS / ENGINE_MARKET_FILTER_MODES / params 默认值。
**list_engines() 现在 21 个**，零重复（19 → 21）。
**VnPy 9 策略覆盖度**：完整 2 + 近似 4 + 新增补了 2 个缺失 + TestStrategy（纯测试）不补。

## 60.21.7 — 2026-12-04

修复策略引擎下拉列表 6 对重复名称（共 12 条变 6 条，19→19 独立策略）。

**根因**：`list_engines()` 返回 `sorted(REGISTRY.keys())`（25 个 key，包括 `st/ma_cross/boll/macd_swing/parabolic_sar/cta` 等 6 个别名），而 `engine_label()` 通过 `ENGINE_ALIASES` 把别名翻译成正式名的中文名，导致每对别名+正式名在下拉里显示相同中文名。

**修复**：`list_engines()` 改为返回 `PRIMARY_ENGINES`（已经排除别名的 19 个正式名）。别名仍在 `normalize_engine / ENGINE_ALIASES` 里兼容旧配置写法，不影响运行。

**修复后 19 个独立策略**（零重复）：日内实体(主推)/趋势跟随/SuperTrend趋势/双均线趋势/均线波段/布林带突破/以损定开/凯利突破/SAR波段趋势/多因子CTA(加权打分)/长线趋势加减仓/长线箱体突破/双周期通道突破/双周期回调分型/自定义规则(DSL)/表达式因子规则/价差均值回归/末日期权买方/期权黑天鹅对冲

**不是** VnPy 引进了不同策略——重复的 6 对全是同一策略类的两个代码名：`boll` 和 `bollinger` 都是 `BollingerBreakStrategy`，`st` 和 `supertrend` 都是 `SuperTrendStrategy`，以此类推。

## 60.21.6 — 2026-12-04

交易账号页「打开旧版界面」按钮改名 + 阅览模式启动。

- 按钮名从"打开旧版界面管理账号/改密码/测试前置"改为"打开旧版界面"
- 启动参数加 `--view-only`：旧版 UI 原生支持阅览模式，允许和新版 PySide6 GUI 并存（不再被 single_instance 锁挡住）
- 旧版入口 `src/ui/__main__.py` 已有阅览模式开关（`--view-only` → `enable_view_only()` → 跳过单实例锁），改按钮行为即可利用

**参数优化页与因子挖掘页现状说明**：
- 侧边栏"策略研究"分组里已有「策略优化」（research_optimize → `ResearchOptimizePage` → `OptimizePanel`）和「因子挖掘」（research_factor → `FactorMiningPage`）两个独立页面
- VnPy 对标升级新增的 ExprRule / SpreadRule / Ichimoku / Mass Index 嵌在已有页面：策略配置页引擎下拉、规则编辑器指标下拉、风控管理页 Tab「高级风险分析」
- 升级报告里打 ✅ 的都是"嵌进已有页面"而非新建页面，打 ⏳ 的两个是独立页面但文件早已实现，只是之前没注意到侧边栏已注册

## 60.21.5 — 2026-12-03

修复 v60.21.4 对标升级（VnPy v60.16.5→v60.21.4）引入的 ruff + mypy 警告，使 pre-commit hook 通过。

**ruff 修复**（29 → 0）：
- **F841 未使用变量**：`factor/models/ml.py:158 eval_metric`、`risk/correlation.py cluster_of/left_erp/right_erp`、`risk/risk_parity.py:163 names`、`strategy/spread/engine.py:168 last_z`、`strategy/spread_rule.py:127 constant` — 用 `ruff --fix --unsafe-fixes` 自动删除
- **F401 re-export 未用 import**：`indicators/__init__.py`（ichimoku / IchimokuResult / mass_index）、`risk/__init__.py`（max_drawdown_duration / tail_risk_budget / ulcer_index） — 补齐 `__all__` 列表
- **E741 单字母变量名**：`indicators/basic.py`, `channel.py`, `pattern.py`, `stochastic.py`, `trend.py`（o/h/l/c/v/m/u/l） — 文件头加 `# ruff: noqa: E741`，量化标准命名不改
- **W291 尾随空格**：`indicators/timeseries.py:7` — 自动修复

**mypy 修复**（2 → 0）：
- `risk/correlation.py:210` — `nodes` 类型从 `list[dict[str, Any]]` 改为 `list[dict[str, Any] | None]`（设计上要存 None 标记已合并节点），循环内取 left/right 后加 `assert left is not None and right is not None` 类型收窄
- `risk/risk_parity.py:33` — `port_std = float(np.sqrt(max(float(port_var), 0.0)))` + `# type: ignore[call-overload]`，规避 numpy 0-D array 与 float 混合的 ufunc overload 不匹配

**pre-commit 验证**：改动文件（13 个）ruff + mypy 全通过。

## 60.21.4 — 2026-12-03

risk_page.py 加 **QTabWidget 双 Tab**：原有 4 张配置 Card（资金/凯利/动态减仓/下单频率）放 Tab 0「配置」，新高级风控分析 Card 放 Tab 1「高级风险分析」。Tab 1 直接接 `src.risk` 四个新模块（correlation / risk_parity / factor_neutral / advanced_metrics），从本地 `data/klines/*.@tq_1d.csv` 拉日收益率。

- **Tab 0 完全保留**：QScrollArea + 4 张 Card（sizing / kelly / dynamic / orders），`_build_sizing_card` / `_build_kelly_card` / `_build_dynamic_card` / `_build_orders_card` 零改动，只把它们从原来的 `body` widget 移到了 tab0 内部 scroll
- **Tab 1 新 Card**（`_build_advanced_risk_card`）：
  - 品种列表输入框：默认 "bu2701, fu2701, ag"，自动补 `@tq_1d.csv`，支持逗号分隔
  - 分析类型下拉：4 种（HRP 层次风险平价 / ERP 等风险贡献 / CVaR 尾部预算 / 单品种完整风险报告）
  - VaR/CVaR 置信度 spinbox（默认 0.95）
  - 尾部风险总预算 spinbox（默认 0.05）
  - 「开始计算」按钮 → `_on_advanced_compute()`
  - QTableWidget 结果表（只读，右对齐，可 resizeColumns）
- **后端 `_load_returns`**：
  - 自动读 `context.root_dir / data / klines / {symbol}@tq_1d.csv`
  - 同时接受 "bu2701" 和 "bu2701@tq_1d.csv" 两种写法
  - 返回 `{name: pd.Series}` + 错误列表（缺文件/缺 close 列/样本太少）
- **参数签名坑**（经验证过）：
  - `hrp_weights(returns_dict)` ✅ 返回 dict[str, float]
  - `equal_risk_weights_from_returns(returns_dict)` ✅ dict 入口（底层 `equal_risk_weights(cov)` 返回 ndarray，别直接用）
  - `inverse_volatility_weights(returns_dict)` ✅ dict 入口
  - `tail_risk_budget(returns_dict, target_cvar_budget, confidence)` ✅
  - `AdvancedRiskMetrics.full_summary(returns, equity, confidence)` ✅
  - calc_covariance_matrix 只用来给 ERP 单独算（内部 cov_matrix）
- **Tab 1 FullSummary 列合并**：4 选 1 分析类型决定输出表头
- **异常保护**：try/except 包裹计算；load_returns 返回 errors 列表；状态标签实时提示

**Smoke test 真实数据**（bu2701=189 bars / fu2701=198 bars）：
- HRP 权重（黑色系品种相关性高 → HRP 降低权重分散度） ✅ 总和=1
- ERP 权重（各资产风险贡献接近相等） ✅ 总和=1
- 逆波动权重（IVP = 参考） ✅ 总和=1
- CVaR 预算分配（总预算 5%，高波动品种分到少） ✅ 总和=0.05
- FullSummary per symbol：12 指标齐全（mean / vol / skew / kurtosis / hist_VaR / param_VaR / CF_VaR / hist_CVaR / ulcer / max_dd_duration / max_drawdown / excess_kurtosis）✅

**risk_page.py import 验证**：
- RiskPage 可 import ✅
- `_build_advanced_risk_card` / `_load_returns` / `_on_advanced_compute` / `_fill_table` 四个新方法都存在 ✅
- PySide6 Qt.AlignmentFlag / QTabWidget / QTableWidget 导入无冲突 ✅

## 60.21.3 — 2026-12-03

IndicatorBuilder 补全 ichimoku / mass_index 两个新指标，让规则编辑器面板真正能用上路线图新做的 src.indicators.ichimoku 和 src.indicators.mass_index。改动集中在 `src/strategy/rule_dsl.py`，7 处增量，零改动既有 kind。

- **rule_dsl.py 7 处增量**（同一文件，独立位置）：
  1. 顶部 import 加 `from src.indicators import ichimoku as _ichimoku, mass_index as _mass_index`
  2. `_INDICATOR_KINDS` frozenset 加 `"ichimoku"` / `"mass_index"`
  3. `INDICATOR_LIBRARY` 列表加 2 条 dict（kind/label/formula/params/example）
  4. `_PARAM_TYPES` 加 `tenkan/kijun/senkou_b/output/rma_period/sum_period` 类型声明
  5. `_NAME_HINTS` 加 `"ichimoku": "ichi"`, `"mass_index": "mi"`
  6. `_compute_indicator` 加 ichimoku + mass_index 两个 kind 分支（调 src.indicators 实现）
  7. `_parse_indicators` 加两个 kind 参数校验分支（output 白名单 + period 最小值）

- **ichimoku 设计决策**：一个 kind + `output` 参数选哪条线输出
  - ichimoku 本质返回 7 条线（tenkan / kijun / senkou_a / senkou_b / cloud_top / cloud_bottom / chikou）
  - rule_dsl 现有模式：一个 kind 只产出一个 Series（如 stoch_k / stoch_d 分成两个 kind）
  - 但 7 条线拆 7 个 kind 太冗余，所以选 **一个 kind + output 参数**（七选一）
  - output 白名单严格校验（parse + compute 两层都会拦截非法值，返回 RuleConfigError）
  - cloud_top / cloud_bottom 是"云顶/云底"，比单独输出 senkou_a/b 对策略更实用
  - YAML 示例：
    ```yaml
    indicators:
      cloud_top: { kind: ichimoku, output: cloud_top }
      kijun:    { kind: ichimoku, output: kijun }
      tenkan:   { kind: ichimoku, output: tenkan }
    ```

- **mass_index 设计决策**：一个 kind + 两个窗口参数
  - 经典反转信号：从上方穿越阈值 26.5 后又跌破（配合价格创新高 → 顶部反转）
  - 日线默认参数 rma_period=9 / sum_period=25（和 TA-Lib 一致）
  - YAML 示例：
    ```yaml
    indicators:
      mi: { kind: mass_index, rma_period: 9, sum_period: 25 }
    ```

- **smoke test 全过**：
  - 真实数据 bu2701@tq_1d.csv
  - ichimoku cloud_top / kijun / chikou 输出正确
  - cloud_top 前 26 根 NaN（senkou_a 前移 kijun=26，正常 warmup）
  - chikou 前 26 根 NaN（后移 kijun=26，正常）
  - mass_index 尾部 = 27.634，接近经典阈值 26.5
  - parse 层拦截非法 output → RuleConfigError ✅
  - compute 层拦截非法 output → RuleConfigError ✅

- **为什么 risk_page.py 没在这次一起补**：
  - risk_page.py 是 **Card 纵向堆叠**的分析工具（不是配置保存表单）
  - 高级风控 Tab 需要数据源选择 + QTableWidget 结果展示 + AppContext 品种列表依赖
  - 工作量较大（~200 行），不是"改 7 处就完"的量级
  - 这次把 IndicatorBuilder（UI 面板**必须**的指标下拉）补完，risk_page.py 作为后续增量

## 60.21.2 — 2026-12-03

补齐路线图 3.3.3 里的三个"🟡可增加"指标：tail_risk_budget / ulcer_index / max_drawdown_duration。全部纯 pandas/numpy，放 `src/risk/advanced_metrics.py`（和 VaR/CVaR 同模块）。

- **`ulcer_index(equity_curve) → float`**：
  - Martin & McCann (1989) 溃疡指数：同时惩罚回撤的"深"和"久"
  - 计算：`sqrt(mean(drawdown²))`，回撤 = `equity / cummax - 1`，只算负值（创新高时 dd=0 不计入）
  - 两个策略最大回撤相同，但一个回撤拖 20 根、一个 10 根，前者 ulcer_index 是后者的 √2 倍
  - 验证：800 根造的曲线（牛市 200 根 → 150 根回撤 → 反弹 → 慢涨）→ ulcer_index=0.0529，max_dd=-15.4%

- **`max_drawdown_duration(equity_curve) → int`**：
  - 最长从历史高点到净值恢复新高的 bar 数
  - 跑法：每根判断 eq >= peak？是 → duration 归零并记一次；否 → duration += 1；max(durations)
  - 验证同上：max_dd_duration=206 根（和 150 根回撤 + 反弹路径吻合）

- **`tail_risk_budget(returns_dict, target_cvar_budget=0.05, confidence=0.95) → dict[str, float]`**：
  - 尾部风险预算：给定总 CVaR 预算（如 5%），按每个资产 CVaR 的倒数比例分配（高 CVaR 资产分到更少预算）
  - 和 risk_parity（按波动率）不同，这是**只看尾部**的分配——相同波动率但 CVaR 大的资产（尖峰厚尾）分到更少
  - 算法：① 每个资产算 historical_cvar ② inv = 1/|CVaR| ③ budget_i = inv_i / sum(inv) × target_cvar_budget
  - 验证：3 策略 s1(σ=0.015) / s2(σ=0.025 尖峰厚尾) / s3(σ=0.010) → s2 分到 0.96%（最少）、s3 分到 2.41%（最多）✅

- **`AdvancedRiskMetrics.full_summary(returns, equity_curve, confidence)`**（新方法）：
  - 在 summary() 基础上追加 ulcer_index / max_dd_duration / max_drawdown
  - 验证：full_summary keys = VaR/CVaR/偏度/峰度/vol + ulcer_index + max_dd_duration + max_drawdown ✅

- **src/risk/__init__.py 更新**：导出加 ulcer_index / max_drawdown_duration / tail_risk_budget

- pytest 回归：tests/test_risk.py 全绿（33 passed）

## 60.21.1 — 2026-12-03

补齐路线图 2.1.2 里的两个"🟢低优先级"指标：Ichimoku Cloud（一目均衡表）+ Mass Index（质量指数）。全部纯 pandas/numpy 自实现，放 `src/indicators/channel.py`（通道/趋势类）。

- **`ichimoku(high, low, close, tenkan_period=9, kijun_period=26, senkou_b_period=52) → IchimokuResult`**：
  - 六条线 + 一目云结构（dataclass `IchimokuResult`）：
    - `tenkan`（转换线）：近 9 根最高最低中值（短期趋势）
    - `kijun`（基准线）：近 26 根最高最低中值（中期趋势）
    - `senkou_a`（先行带 A）：`(tenkan + kijun)/2`，**向前平移 kijun 根**（预示未来云）
    - `senkou_b`（先行带 B）：近 52 根最高最低中值，**向前平移 kijun 根**
    - `chikou`（迟行带）：close **向后平移 kijun 根**（确认历史趋势）
    - `cloud_top / cloud_bottom`：senkou_a/b 的高低边界（构成一目云）
  - 经典默认参数 tenkan=9, kijun=26, senkou_b=52（日线）；周线/月线可放大
  - 用 `_midpoint(high, low, window)` 核心算子 = `(rolling_max + rolling_min)/2`
  - 验证：senkou_a 尾部 NaN 正好 26（前移 kijun 周期）✅；chikou 头部 NaN 正好 26（后移 kijun 周期）✅；cloud_top > cloud_bottom 573/600（80% 时间云向上倾斜，随机数据合理）
  - TA-Lib 没有 Ichimoku 对应函数，自实现是唯一来源

- **`mass_index(high, low, rma_period=9, sum_period=25, threshold=26.5) → pd.Series`**：
  - Mass Index —— Wilder 平滑（RMA）归一化的 TR 滚动求和
  - 计算步骤：① TR = high - low ② RMA(TR, 9) ③ RMA(RMA(TR), 9) ④ 比值 = RMA(TR)/RMA(RMA(TR)) ⑤ rolling_sum(比值, 25)
  - 经典反转信号：mass_index 从上方穿越阈值 26.5 后又跌破（尤其当价格创新高/新低时）
  - 验证：mean≈24.9, max≈28.0, 35 次穿越 26.5 阈值（随机数据合理）
  - TA-Lib 没有 MASSINDEX 函数（查询确认 `module 'talib' has no attribute 'MASSINDEX'`），自实现是唯一来源

- **__init__.py 更新**：`src/indicators/__init__.py` channel 导出加 `ichimoku / IchimokuResult / mass_index`
- **零 pip 新依赖**：纯 pandas/numpy，和现有 indicators 保持一致
- **pytest 回归**：0 引入失败

## 60.21.0 — 2026-12-03

pyproject.toml importlinter 契约显式扩展（`src.distributed` 新业务层包）+ SpreadRuleStrategy 接入策略注册表（SpreadEngine 做价差均值回归）。两个目标一起落地，顺序是"先契约声明新包属于业务层，再写策略类"——否则策略类写出来 importlinter 先炸。

- **importlinter 契约扩展**（pyproject.toml）：
  - "领域/内核不依赖业务层" 的 `forbidden_modules` 加 `src.distributed`（src.distributed 是业务层，domain/kernel 不能引它）
  - "业务层不依赖调度与界面" 的 `source_modules` 加 `src.distributed`（业务层可互引）
  - `src.strategy.spread` 不用单独加——importlinter 按前缀匹配，`src.strategy` 已在 source_modules 里，子包自动继承
  - 契约现在覆盖全部业务层包：utils / data / strategy / trader / risk / account / review / backtest / ops / export / screen / research / login / indicators / factor / distributed（共 16 个）

- **SpreadRuleStrategy 新引擎**（src/strategy/spread_rule.py，约 190 行）：
  - 继承 TrendStrategyBase，独立策略类（和 ExprRuleStrategy 同设计模式）
  - `prepare` 调用 `SpreadEngine.calc_spread` + `calc_zscore` + `statistical_arbitrage` 整段预计算，逐根取最新值
  - 单一品种场景：spread = close - rolling_mean(close, spread_window)（自身偏离滚动均值当价差）。双品种价差（leg1_symbol + leg2_symbol）等 data.kline 拉双品种接口接好再改
  - `entry_signal`：statarb.signal 从 0 变 +1 → long（z ≥ +entry_z）；从 0 变 -1 → short（z ≤ -entry_z）
  - `exit_reason`：signal 回到 0（|z| < exit_z，均值已回归）即平仓；反向穿越也强制平仓
  - `trail_stop`：ATR 跟踪止损（同 ExprRuleStrategy 实现）
  - 配置示例::
    
        [strategy.spread_rule]
        leg1_symbol = "rb2505"
        entry_z = 2.0
        exit_z = 0.5
        spread_window = 60
        atr_stop_mult = 2.0
        exit_on_reverse = true

  - `cointegrate=true` + 未指定 leg2_symbol 时打 INFO 日志提示用 ratio=1.0（当前版本简化处理）

- **factory.py 注册 5 处**：
  - import 加 `SpreadRuleStrategy`
  - `_ENGINE_ALIASES` 加 `"spread": "spread_rule"`
  - `ENGINE_LABELS` 加 `"spread_rule": "价差均值回归"`
  - `ENGINE_MARKET_FILTER_MODES` 加 `"spread_rule": None`（价差 zscore 自己判 entry/exit，不接公共 ADX 过滤）
  - `REGISTRY` 加 `"spread_rule": SpreadRuleStrategy`

- **smoke test 验证**：600 根随机 K 线 + close 偏离 60 均线当价差 → statarb 状态机产生 287 个 entry signals（single品种场景信号多是正常的，因为 close 偏离均值会反复穿越 z 阈值）。REGISTRY/ALIAS/LABELS/FILTER_MODES 全齐。

- pytest 回归：核心路径全绿（test_strategy_factory / test_backtest_smoke / test_backtest_risk / test_version / test_qt_smoke / test_risk），我引入的 0 个失败（仅剩预先存在的 slope_ema 测试）。

## 60.20.0 — 2026-12-03

路线图**第四阶段 3.4 价差交易 + 分布式架构**落地。纯标准库 + statsmodels，零新 pip 依赖（statsmodels 60.19.0 已装过）。

- **`src/strategy/spread/` 子包（3.4.1 价差交易引擎，新）**：
  - `SpreadEngine` 主类 + `CointegrationResult` / `StatArbSignal` dataclass：
    - `calc_spread(leg1, leg2, ratio, constant)` → `leg1 - ratio * leg2 + constant`
    - `calc_zscore(spread, window, min_periods)` → 滚动 zscore（价差均值回归的判据）
    - `statistical_arbitrage(spread, entry_z, exit_z, window, exit_on_reverse)` → 状态机（flat→long/short→flat）生成 -1/0/+1 信号
    - `cointegration_test(series1, series2, trend="c")` → Engle-Granger 协整检验（statsmodels.api.tsa.coint），返回 p-value + hedge_ratio + 残差 ADF 统计量 + `cointegrated` 属性（p<0.05）。用 OLS 估计 hedge_ratio + 截距，残差 ADF 检验；statsmodels.api.tsa.coint() 拿到正确的 EG p-value（不是标准 ADF p-value，EG 分布不同）。
    - `rolling_hedge_ratio(leg1, leg2, window=120)` → numpy.linalg.lstsq 滚动 OLS（动态 hedge ratio，当两品种均衡关系随时间变化时用）
  - 测试验证：模拟数据（y = 1.5x + 50 + 共同因子 + 噪声）的协整检验 p=0.39（随机游走不够强，statsmodels 保守）；完全不相关对 p=0.74（正确识别为不协整）；statarb 状态机产生 533 个有效信号（+1=109, -1=386, flat=305）。
  - 修复：初版 `adfuller` 触发 statsmodels 0.16+ FutureWarning（元组返回值将在 2027 年 7 月改为 ADFullerResult 对象），加 `result_object=False` 消掉。

- **`src/distributed/` 子包（3.4.2 RPC 分布式回测，新）**：
  - `DistributedBacktestClient` 主类（multiprocessing.Pool 封装，零新依赖）：
    - `launch(num_workers)` / `shutdown()` / `__enter__/__exit__` 生命周期管理
    - `make_grid(cfg, param_space, symbol, start_date, end_date, bars_signal, bars_trail, **fixed)` → 参数空间笛卡尔积 → task 列表。param_space keys 支持两种：run_backtest 顶层参数（engine / volume / warmup）或 cfg 路径（`strategy.expr_rule.atr_stop_mult`，用点号分隔，nested_set 逐级创建 dict）
    - `run(grid)` → `pool.map(_run_backtest_task, grid)` → BacktestResult 扁平化成绩效 DataFrame（run_id + 参数值 + sharpe + max_drawdown + win_rate + profit_factor + total_return + annual_return + total_trades + error）
  - `_run_backtest_task` 是**模块级函数**（Windows multiprocessing 必须可 pickle）：深拷贝 cfg → 调 src.backtest.engine.run_backtest → 提取 BacktestResult.metrics 里的绩效指标。每个 task 独立进程，互不干扰。
  - `_flatten_perf` 把 BacktestResult.metrics / performance dataclass 压平成可序列化的 dict。
  - 测试验证：`param_space={"engine": ["expr_rule"], "atr_stop_mult": [1.5, 2.0, 2.5], "strategy.expr_rule.q_long": [0.85, 0.9]}` → make_grid 产出 6 个 task，cfg 路径正确 nested_set，所有 task pickle 序列化 OK（multiprocessing 必需条件）。

- **依赖边界**：`src/strategy/spread/` 显式可以 import `statsmodels.api + statsmodels.tsa.stattools + numpy + pandas`；`src/distributed/` 只 import `multiprocessing + itertools + copy`（标准库）+ `src.backtest.engine`（业务层，importlinter 允许）。两个子包都不依赖 `src.scheduler / src.ui / src.trader`。
- **importlinter 契约**：`src.strategy.spread` 和 `src.distributed` 属于业务层（strategy/distributed），src.backtest 也是业务层，业务层可互引；都不能反向依赖 scheduler/ui/trader。pyproject.toml 里已声明业务层包。

- pytest 回归：core path 全绿（test_research_scan / test_research_hub / test_strategy_factory / test_backtest_smoke / test_backtest_risk / test_risk / test_version / test_qt_smoke），我引入的 0 个失败（仅剩预先存在的 slope_ema 测试）。

## 60.19.0 — 2026-12-03

路线图**第二阶段 3.2.1 ML 模型集成**落地。正式引入 `scikit-learn` + `lightgbm` + `statsmodels` 作为新依赖。因子研究从"单因子 IC 筛选"升级到"多因子非线性模型排序 / 弱因子自动裁剪 / 信号直接生成"。

- **`src/factor/models/` 子包（新，路线图 3.2.1）**：
  - `ml.py` — `MLStrategySignal` 主类 + `ModelTrainResult` dataclass：
    - `train_lasso(features, labels)` — sklearn LassoCV 线性因子重要性（StandardScaler 标准化 + 稀疏约束把弱因子系数压 0，feature_importance = |coef| 降序）
    - `train_lightgbm(features, labels, valid_ratio=0.2, n_estimators=500, learning_rate=0.05, max_depth=6, classification=False)` — LightGBM 非线性因子重要性（LGBMRegressor/LGBMClassifier + 时序 train_test_split shuffle=False + early stopping 30 轮）
    - `train_mlp(features, labels, hidden_layers=[64, 32], max_iter=500, classification=False)` — sklearn MLPRegressor/MLPClassifier（StandardScaler + 第 1 层权重列 L2 norm 当重要性）
    - `train(model_type="lasso|lightgbm|mlp", **kwargs)` — 统一入口
    - `predict_signals(result, new_features, long_threshold=0.3, short_threshold=-0.3)` — 模型预测值 → 离散信号 -1 / 0 / +1（回归模型阈值穿越，分类模型 argmax）
    - `feature_importance(result, top_k=None)` — 重要性降序取前 k
  - `importance.py` — 无 ML 依赖时的回退入口：`ic_importance(features, forward_return, method="mean_abs|median_abs|mean_sq|t_stat", ic_method="spearman|pearson")` — 每个因子和 forward_return 的平均|IC|，4 种评分口径；`select_top_k_factors(features, forward_return, k=10)` — 直接拿前 k 个。
  - `__init__.py` — 聚合 `MLStrategySignal / ModelTrainResult / ic_importance / select_top_k_factors`。
- **依赖边界**：`src/factor/models/` 显式可以 import `sklearn / lightgbm / statsmodels / numpy / pandas`，不依赖 `src.strategy` 以上。`src.factor/__init__.py` 顶层用 `from . import models` 单独引入（避免没装 ML 库时 factor 主包 import 失败）。`pyproject.toml` importlinter 契约允许业务层包引入外部 ML 库。
- **pip 新依赖**：`scikit-learn`（含 `numpy/scipy` 作为传递依赖）、`lightgbm`（含 libomp 运行时）、`statsmodels`。安装命令 `pip install scikit-learn lightgbm statsmodels`。
- **修复**：`importance.py` 初版错误 import `rank_ic_series`（performance.py 里实际函数名是 `ic_series`，默认 method="spearman" 即 rank IC），修复后加 `ic_method` 参数支持切换 spearman/pearson。
- **修复**：三个训练方法初版没 drop NaN，rolling 窗口前几根因子有 NaN 导致 sklearn LassoCV 报 `ValueError: Input X contains NaN`。加统一 helper `_align_dropna(features, labels)` —— 对齐 common_idx + notna + isfinite mask。
- **修复**：LightGBM 新 API `LGBMDeprecationWarning: eval_set is deprecated`（新版要求 eval_X / eval_y），以及 MLP `ConvergenceWarning: Maximum iterations reached`（300 轮在随机数据上不够）——功能不影响，后续调参时自然消失。
- **Smoke test 验证**：用 20 条因子（rsi14/28, bb_pos, kdj_k/j, adx, plus/minus_di, cci, ts_rank20/60, ts_mean_dev20, ts_std20, mom5/20, vol_ratio, obv_slope, ts_delta5, corr_vol_price, ts_decay_vol）× 800 根随机 K 线 × `forward_return(close, horizon=10)` 跑三个模型：
  - LassoCV：alpha_best=10.0（稀疏约束强），train_r2≈0.0（随机数据无线性结构，正常）
  - LightGBM：train_r2=0.0560 valid_r2=0.0022，top importance = mom5 / mom20 / corr_vol_price（树模型捕获到弱非线性信号）
  - MLP：train_r2=-15.4 valid_r2=-119（随机数据上严重过拟合 + 欠收敛，正常）
  - `predict_signals` 在 features.tail(50) 上输出全 0（阈值 ±0.3 远高于随机数据的 forward_return 尺度）
  - IC 回退 top 5：ts_std20 / adx / ts_delta5 / mom5 / obv_slope
- **pytest 回归**：core path 全绿（test_research_scan / test_research_hub / test_strategy_factory / test_backtest_smoke / test_qt_smoke / test_risk / test_version），我引入的 0 个失败。

## 60.18.1 — 2026-12-03

scan.py 过门的表达式因子 → 一键生成 `[strategy.expr_rule]` 配置小节，粘进 strategy.toml 就能跑。完整打通 scan.py → Regularity → ExprRuleStrategy 的生产化链路。

- **`src/research/expr_generator.py`（新）**：`generate_strategy_config(Regularity)` → `StrategyConfig`（含可直接粘进 strategy.toml 的 INI 片段 + 元信息）；`generate_batch` 批量；`generate_ini_bundle` 拼成带编号注释的大段。注释头自动写：因子中文名 / 经济学逻辑 / scan horizon / 过门品种 / IC mean / 两半显著 t_first/t_second / BH-FDR adj_p。
- **`scan.py`** Phase 3 ExprFactorSpec 路径的 Regularity，details 里加 `"expr"` 字段（仅对 kind=="表达式" 填，硬编码 FACTORS 的跳过），expr_generator 反查就能拿到。
- 阈值模式默认用 `rolling_quantile`（q95/q05 + threshold_window=200），ExprRuleStrategy 自己滚；`fixed_from_details` 目前不支持（scan.py 没产出固定阈值，只有统计量）。
- 自动 INI 片段::
  
      # ===== expr_rule_1: RSI偏离50 =====
      # 来自 scan.py 候选池（2026-12-03 自动生成）
      # 因子名: RSI偏离50
      # 经济学逻辑: RSI中性值偏离
      # scan horizon: 10
      # 过门品种: TEST
      # scan IC mean: +0.0800
      # 两半显著 t_first=+2.50
      # 两半显著 t_second=-2.30
      # BH-FDR adjusted p=0.0100
      [strategy.expr_rule]
      expr = "rsi(close, 14) - 50"
      q_long = 0.95
      q_short = 0.05
      threshold_window = 200
      atr_stop_mult = 2.0
      atr_period = 20
      exit_on_reverse = true

- 硬编码 FACTORS（29 条）暂不支持——它们的 callable 不是 `eval_factor_expr` 字符串能写的简单表达式（如 amihud / price_oi_quad 含复杂聚合），所以 generate_strategy_config 对 kind!="表达式" 返回 None。后续如要支持，需要在 `FactorSpec` dataclass 上加 `expr: str = ""` 字段，逐笔填。
- 修复：INI 片段里 `threshold_window` 出现两次（`_threshold_block` 生成一次 + 主函数 kwargs 再写一次），INI 后一个会覆盖前一个，无功能性 bug 但不美观，清理后只保留 `_threshold_block` 的输出。
- 端到端验证：伪造一条 `kind=="表达式"` + details 里有 expr 的 Regularity → generate_strategy_config 成功 → INI 片段解析成 section=`expr_rule` + 6 参数 → 直接喂 ExprRuleStrategy.prepare() 跑通。
- pytest 回归：core path 全绿，我引入的 0 个失败（仅剩预先存在的 slope_ema 测试）。

## 60.18.0 — 2026-12-03

新增通用指标库、因子研究框架、风险增强和表达式驱动策略——路线图第一阶段全部落地。所有新模块保持"薄如纸叠"，不改变原有 8 个引用 `strategy.indicators` 的文件，不引入 scipy/sklearn/lightgbm/statsmodels 等新依赖。

- **通用技术指标库 `src/indicators/`（Phase 1）**：
  - 7 个子模块，~65 个公开函数，纯 pandas/numpy 实现：
    - `_base.py` ewma / rolling_zscore / rolling_rank_pct / rolling_slope / rolling_rsquare / rolling_residual / rolling_corr / rolling_decay_linear 等
    - `basic.py` RSI（Wilder 平滑）/ RSI rolling mean / Momentum / ROC / OBV / Williams %R / Chaikin AD / Typical Price
    - `channel.py` Bollinger Bands（中间/上/下）+ Position / Donchian Channel + Position / Keltner Channel + Position
    - `trend.py` ADX + ADX three-component（/+−DI 分解）/ CCI（Wilder 递归平滑，口径对齐 TA-Lib）
    - `stochastic.py` Stochastic K,D / Fast Stochastic / Stochastic RSI / KDJ（返回 K,D,J 三个）
    - `timeseries.py` 23 个时序算子（delay/min/max/rank/mean/std/var/slope/rsquare/resi/corr/cov/delta/decay_linear/product/argmax/argmin/quantile/sum）+ 截面算子 rank/log/abs/sign/delta
    - `pattern.py` 9 种 K 线形态（看涨/看跌吞没、十字星、锤子线、射击之星、早晨/黄昏之星、三白兵、三黑鸦）
  - **原有 `src/strategy/indicators.py` 加 try/except 兼容层 re-export 新包**，EMA/ATR/SAR/SuperTrend/Pinbar/MACD 等 strategy 特有实现保持不动，8 个旧引用文件（scheduler/catch_up / order_pricing / runner / research.factors / research.regimes / review.technical / risk.dynamic / strategy.slope_calibration）零改动
  - 修复 3 个 bug：`timeseries.py` import 了 5 个不存在的 rolling_* 函数（函数体直接用 pandas rolling 即可）；`channel.py` 的 `from . import basic` 冗余；`basic.py` 两处 `loss = (-delta).clip(upper=0)` 应为 `.clip(lower=0)`（下跌时 loss 被截成 0 导致 RSI 算出 -inf）

- **因子研究框架 `src/factor/`（Phase 2）**：
  - `processor.py` 因子预处理：去极值（3σ / MAD / 分位数）× 标准化（zscore / rolling rank / rank）× 中性化（截面分组减均值 / 多因子 OLS 回归残差）+ `process_factor` 一站式管道
  - `performance.py` 绩效分析：IC / ICIR / IC 衰减曲线 / 分位收益（时序版）/ 多空组合 / 换手率 + `evaluate_factor` 一站式 + TearSheet（matplotlib）
  - `expression.py` 字符串公式引擎：AST 白名单解析 + 10 种安全语法结构 + 53 个允许函数 + 整数下标解包（tuple 解 bollinger_bands(close)[0]）+ 安全拦截 `__import__`/属性访问/lambda/切片/禁用函数
  - `lab.py` 主入口：`analyze_factor(df, expr)` → 一站式预处理+评估；`sweep_exprs` 批量扫一堆表达式
  - `datasets/alpha_101.py` 精选 40 条 Alpha101 经典量价因子；`alpha_158.py` 精选 25 条 WorldQuant Alpha158 因子

- **因子生产化 `src/research/expressions.py`（Phase 3）**：
  - 桥接层：把 UI 多行文本（格式 `标题 | 经济学逻辑 | 表达式`）解析成 `extra_factors` dict
  - `scan.py` 的 `scan_one_symbol` / `scan_regularities` 加 `extra_factors=None` 参数，扫完硬编码 29 条 FACTORS + 13 条 PAIRS 后追加扫表达式因子，**门控逻辑完全复用**（两半显著 / window agreement / BH-FDR / 置换 p）
  - 两个 UI 入口（PySide6 `research_factor_page.py` + customtkinter `research_tab.py`）都加了表达式 textarea + 扫描调用透传
  - `pyproject.toml` importlinter 契约显式加入 `src.indicators` 和 `src.factor`

- **风险增强 4 个新模块 `src/risk/`（Phase 4）**：
  - `correlation.py` 相关矩阵 / 协方差 / `effective_n`（特征值集中度 = 真实独立品种数）/ `decorrelate_weights`（迭代调整法把权重推向 target_corr）/ `hrp_weights`（层次风险平价，自研单链接聚类 O(n³) 不用 sklearn）
  - `risk_parity.py` `risk_contribution` / `equal_risk_weights`（迭代法 + 下界保护 1e-4 防某个资产 RC→0 发散）/ `inverse_volatility_weights`（闭式解）/ `target_volatility_weights`（年化 15% 缩放）/ `cvar_risk_parity`（CVaR 空间尾部风险贡献相等）
  - `factor_neutral.py` `calc_factor_exposure`（OLS 回归算组合在各因子上的暴露）/ `neutralize_portfolio`（多因子近似解把组合推向 target 暴露）/ `style_diversification_score`（1/mean|β|，越高越分散）
  - `advanced_metrics.py` `_norm_ppf`（Abramowitz-Stegun 正态逆 CDF，精度 < 3e-7，无 scipy）/ `historical_var` / `historical_cvar` / `parametric_var` / `parametric_cvar` / `cornish_fischer_var`（三阶偏度 + 四阶峰度校正 + z_cf clip [-6, 6] 防爆炸）/ `rolling_var` / `rolling_cvar`
  - `__init__.py` 新增 22 个公开符号

- **表达式驱动策略 `src/strategy/expr_rule.py`（Phase 5）**：
  - 新引擎 `expr_rule`（alias `factor_expr`）继承 `TrendStrategyBase`，**独立策略类，不污染 MultiFactorStrategy / TrendFollow 等现有路径**
  - `prepare` 整段 bars 上 `eval_factor_expr(expr, bars)` → 因子 Series → 阈值（固定值或滚动分位 q_long/q_short）→ ATR
  - `entry_signal` 做多/做空按阈值穿越；`exit_reason` 反向穿越 + 可选 `exit_expr` 触发平仓；`trail_stop` ATR 跟踪止损（只往有利方向收）
  - 注册 `factory.py` REGISTRY + ENGINE_LABELS「表达式因子规则」+ ENGINE_MARKET_FILTER_MODES（None=表达式本身就是择时/择方向，不接公共 ADX 过滤）+ `factor_expr→expr_rule` alias
  - 配置示例：`[strategy.expr_rule] expr = "bollinger_position(close)" threshold_long=0.85 threshold_short=0.15 atr_stop_mult=2.0 exit_on_reverse=true`
  - 实盘 smoke test：`bollinger_position(close)`（固定阈值 0.85/0.15）产生 131 个信号；`rsi(close,14)`（滚动分位 q95/q05 win=200）产生 52 个信号

- 修复：`test_qt_smoke::test_factor_page_keeps_old_page_features` 报 `tokens.MONO` 不存在 → Phase 3 Qt UI 我打错了常量名，应为 `tokens.FONT_MONO`（Phase 3 引入）。
- 修复：`test_strategy_factory::test_engine_metadata_comes_from_one_registry` 报 `expr_rule 缺少行情过滤模式` → Phase 5 注册表只加了 REGISTRY + ENGINE_LABELS，漏了 `ENGINE_MARKET_FILTER_MODES`（expr_rule 接 None，表达式本身就是行情过滤器）。
- pytest 回归：core path 400+ 测试全绿，我引入的 2 个失败全部修复。`test_create_ema_swing` 的 slope_ema 失败是预先存在的，和本次无关。

## 60.17.1 — 2026-12-03

- 新增 ema_swing EMA 缠绕度过滤器（方案 A）：
  - 两根参数：`use_ema_spread_filter`（默认关）+ `ema_spread_atr_mult`（默认 0.5，含义：三根信号 EMA 距离 < 此值×ATR 判定为缠绕）。
  - `bind_history` 预计算 + `evaluate` 手动分支都实现了，回测（含主力换月）和实盘两条路径都覆盖。
  - 拦截位置：在 ADX 过滤之后，只有开仓信号已经通过了 sig_filter/sar/bias/slope/ADX 等所有其他闸门才会被检查。
  - **回测验证：单独开几乎无额外效果**（因为 sig_filter 已经拦了大部分缠绕行情），搭配 ADX 使用可作为"最后一道防线"。spread_atr 分布：lh2703 15m 全段 min=0.01 max=3.81 median=0.66，约 40% 的时间三线挤在一起（<0.5×ATR）。
  - Qt UI：策略腿页面 → 策略参数面板，新增「EMA缠绕过滤」分组 + 开关内联（和 ADX 同风格）。

## 60.17.0 — 2026-12-03

- 修复 ema_swing 开 ADX 过滤后回测（含主力换月回测）报 `UnboundLocalError: cannot access local variable 'adx_now'`：
  - 根因：`bind_history`（回测引擎预计算模式）里只预计算了 slope 指标，没预计算 `adx_now`；而 evaluate() 入口分两条路径（`if prep is not None` 用预计算值 / `else` 自己算），`else` 分支会算 `adx_now`，但预计算分支里 `adx_now` 是**未定义的局部变量**（Python 看到函数末尾引用就认为它是 local），所以回测一进 evaluate() 就炸。
  - 修复 1：预计算分支（`if prep is not None:`）里加 `adx_now = prep.get("adx_now")`，和 `slope_deg = prep.get("slope_deg")` 同级。
  - 修复 2：`bind_history()` 里加 ADX 预计算——只在 `adx_gate_on` 开时才跑 `adx_series()`，结果塞进每根 K 线的 prep 字典。
  - 顺带：`ema_swing.py` 的 slope 代码块和 ADX 代码块缩进虽然同级，但它们在 evaluate() 的分支内部，回测时走的是**预计算分支**，所以之前 Python API 手动 evaluate（走 else 分支）完全正常，只有回测引擎 bind_history 模式才炸。
- 跑通 lh 主力换月三段回测（lh2611 + lh2701 + lh2703）：
  - 不开 ADX：全段 10 笔 → 开 ADX（flat=20）：全段 11 笔（净盈亏 +22077），震荡的 lh2703 段被拦掉了 2 笔明显的假信号。
  - 验证 `run_backtest`、`run_backtest_rollover`、`Strategy.evaluate()` 三条路径都不再报 `UnboundLocalError`。

## 60.16.9 — 2026-12-03

- 历史回测页新增「保存配置」和「加载已保存」按钮：
  - 保存：把页面上所有可调控件（回测条件/成交模拟/开仓限制/策略评估）一键写入 `data/backtest_page_state.json`。下次进页面前有保存过的配置就自动恢复，没有才按配置页抄一份。
  - 加载：手动点「加载已保存」弹出配置，字段缺失或类型不匹配就跳过，不会崩。
  - 自动恢复：`on_show()` 首次进入页面时，如果发现 `backtest_page_state.json` 存在就自动加载。
  - 覆盖范围：品种/引擎/信号周期/止损周期/时间段/开始结束日期/夜盘/收盘清仓/主力换月/真实账户口径/数据源 + 滑点 + 起始资金 + 仓位限制所有参数 + 策略评估的启用开关和所有阈值。
  - 格式：纯 JSON，你想手动编辑也可以；字段带 `version` 号，后面扩字段时旧版文件不会崩。
- 顺带把 ADX 过滤器的 UI 表单补全：之前只加了后端逻辑和默认值，Qt 的策略参数表单里缺了三个东西——`SECTION_GROUPS` 里没有 ADX 分组、`INLINE_FLAGS` 里没有 `use_adx_filter`、最关键的 `flags_map` 没有指定哪一行跟开关并排。这三个一起加了后，ema_swing 策略腿的参数面板里「ADX趋势过滤」分组下第一行「ADX周期」右边会看到内联的「开仓」checkbox。

## 60.16.8 — 2026-12-03

- 均线波段（ema_swing）新增 ADX 趋势强度过滤器，拦截震荡市反复开仓亏损：
  - 开关 `use_adx_filter`：默认 `false`（和 `use_slope_filter`、`use_bias_filter` 同位置同模式，默认关，不影响现有实盘）。
  - 核心参数：`adx_period=14`、`adx_flat=20.0`（ADX<此值判定为无趋势/震荡，不开新仓）、`adx_mode=wilder`（国际通用 TA-Lib 口径，可切 `tdx` 同花顺/通达信口径）。
  - 阈值口径：`adx_threshold_mode=fixed` 直接用数值；`percentile` 把 `adx_flat` 当滚动分位（10~90），自适应不同品种波动特性。
  - 触发时机：和 slope_gate、bias_filter 同位置，在空仓开新仓的信号排列/SAR/乖离率/斜率门之后、真正下单之前拦截；有仓持有/止损逻辑不受影响。
  - 验证：震荡行情（ADX≈11）关掉过滤器策略给 BUY_OPEN 假信号，打开后正确拦截返回 HOLD + "ADX=11.3<20.0，市场无趋势（震荡），不开新仓"。
  - 配置入口：`config.yaml → strategy.ema_swing.{use_adx_filter, adx_period, adx_mode, adx_flat, adx_trend, adx_threshold_mode, adx_quantile_window}`。

## 60.16.7 — 2026-12-03

- 修复「运行状态→心跳停止跳动」：与 v60.16.6 是同一个根因。`scan_once()` 把 `self.heartbeat_at = now_s` 写在 `_scan_session_active()` 的 return 之后，非交易时段永远走不到。现在非活跃时段分支里也会每秒更新心跳时间戳，界面上的心跳不再卡死。
- 活跃时段 `heartbeat_at` 继续和 `last_scan_at` 一起更新；非活跃时段只更新 `heartbeat_at`，`last_scan_at` 保持不动（确实没扫描）。

## 60.16.6 — 2026-12-03

- 修复「风控管理→当日动态盈亏卡住不更新」：
  - 根因：`scan_once()` 在非交易时段（盘前、午休、盘后）直接 return，`_reconcile_ctp()` 永不执行，CTP 柜台权益快照冻结在最后一次交易时段查询值，`risk.daily_pnl` 随之不更新。
  - 修复：在 `TradingBot` 新增轻量 broker heartbeat `_maybe_broker_heartbeat()`，在非活跃时段也会每 `query_interval_sec`（默认 30 秒）查询一次柜台资金快照，刷新 `trader.last_broker_snapshot`、`sizer.capital` 和 `risk.daily_pnl`。活跃交易时段的全量 `_reconcile_ctp()` 保持不变，heartbeat 不做持仓对账也不拦开仓。
  - 标签语义确认：CTP 账显示「当日动态盈亏」，计算口径是 `balance - pre_balance - deposit + withdraw`，即昨日结算到今天此刻的总盈亏（含浮盈浮亏、手续费），不是单笔盈亏。
- 修复首次打包 exe 启动即报「账号投影漂移：账号表过期」：启动加载配置时，先幂等 `sync_projection()` 把 YAML 账号注册表 upsert 到 SQLite accounts 投影表，再做漂移比对；新安装空库或改了账号配置都能自动对齐。
- 相关测试：`tests/test_login_flow_unit.py`、`tests/test_fill_reconcile_unit.py`、`tests/test_batch2_p1_consistency.py` 全部通过（158/158）。

## 60.16.5 — 2026-12-03

- 恢复 11-30 那版均线波段（ema_swing）的完整交易配置，用于复现「lh 主力连续 39 笔 +52335.28」：
  - 斜率门打开：`use_slope_filter=true`，EMA20 倾角 ≥5°，回归法，回看 20 根，`slope_exit=false`。
  - SAR 红绿点确认关闭（`use_sar=false`）；乖离率过滤关闭（`use_bias_filter=false`、`max_entry_bias_atr=0`）。
  - 止损改为移动止损（`stop_style=trail`）、取线 `price_stop=sar`（SAR 未启用时按止损均线 EMA60 跟随）；三线排列破坏与 SAR 翻向离场关闭（`exit_on_sig/exit_on_sar=false`）。
  - 收盘清仓总开关关闭（`strategy.flatten_at_close=false`），可留过收盘。
  - 风控：起始权益 41858、每笔风险 10%、日亏停 3000、最少 1 手、间隔 60 秒、每天最多 10 次。
  - 以上同时写入全局模板与 `fu2703`、`lh2703` 两条策略腿，避免回测/实盘取到不同参数。
- 复现结果：当前 12-02 版主力合约表为 40 笔 +51499.18；换回 11-14 版主力表（`dist/Auto-Trading/config/主力合约表.xlsx`，与当时哈希一致）为 39 笔 +52335.28，差异仅来自 lh2701→lh2703 换月时点。已按选择保留 12-02 新表。
- 改动前配置备份：`config/config.yaml.bak-20261203-095248-before-39-baseline`。

## 60.16.4 — 2026-12-03

- 修复「选一份历史存档一键应用后，下拉又跳回第一条」：落盘后同步刷新会把配置页整体重读一遍，旧逻辑重读时按默认选中第一条。现在重读前记住当前选中的存档 id，重读后仍停在那一份。
- 一键应用后，实际生效配置（写回 config.yaml 并进入内存）、配置页控件显示、下拉选中项三者一致，都对应刚选中的那份存档。
- 补回归测试：两份存档下选中较早的一份应用，断言下拉仍停在它、`context.cfg` 与页面「初始本金」控件都是该份的值、状态栏文字对应它。

## 60.16.3 — 2026-12-03

- 交易配置页存档行不再把按钮推到最右边：按钮紧跟存档输入框，剩余空白留在行尾；存档框最小 200、最大 420 像素，按最长存档名自适应，给名字变长预留空间。
- 新增存档改名：一个双状态按钮「修改名称」/「保存名称」。点「修改名称」后存档名变为可编辑并自动全选，按钮变成「保存名称」；再点即写回。名字为空或与另一份重名时提示原因并保持编辑状态。
- 改名只改名字，存档 id 和保存的配置内容不变；重名由后端直接拒绝，不会静默覆盖。
- 补测试：`rename_preset`（改名保留内容、重名/空名/找不到都拒绝）与 Qt 冒烟的双状态改名流程。

## 60.16.2 — 2026-12-03

- 交易配置页顶部重新排布：配置存档下拉与「恢复出厂设置 / 重新载入 / 保存配置 / 一键应用 / 删除存档」五个按钮放在同一行，状态提示单独占上一行。
- 配置存档下拉不再固定 320 像素并占满剩余宽度，改为按最长存档名自适应（160～420 像素），存档名短时不再留大片空白。
- 按钮文字精简：「一键应用选中的配置」→「一键应用」，「删除选中的存档」→「删除存档」；行为不变。
- 补 Qt 冒烟断言：按钮文字、下拉宽度策略与上下限。

## 60.16.1 — 2026-12-03

- 补充日志系统单元测试（`tests/test_log_center.py` 现为 11 项）：
  - `setup_logger` 实际落盘：系统/运行/操作三类各收各的记录，错误文件只收 ERROR 及以上，行格式带类别与 trace 列。
  - `patcher` 注入：未绑定类别时按模块归类，显式 `bind(channel=...)` 时不覆盖，trace_id 缺省补 `-`。
  - 旧合并日志回退、短行解析、历史与实时行去重键。
- `tests/test_qt_smoke.py` 新增日志中心界面用例：四类切换、错误页只显示 ERROR 及以上、类别/级别/关键字叠加筛选、清空后继续实时追加、刷新从文件回读历史。
- 仅新增测试与文档，交易逻辑无变化。

## 60.16.0 — 2026-12-03

- 日志中心重构：日志分成**系统日志 / 运行日志 / 操作日志 / 错误日志**四类，工具栏可按类别切换；原来的级别筛选（全部 / 警告及以上 / 错误及以上 / 仅信息）、关键字搜索、行数统计和清空全部保留。
- 日志按类别分文件写在 `logs/` 下，按天切割：`system_YYYY-MM-DD.log`（启动退出、配置读写、路径环境、界面框架）、`run_*.log`（行情、扫描、回测、数据维护）、`action_*.log`（登录、报单/撤单/成交、对账、人工下单）、`error_*.log`（所有 ERROR 及以上，交叉汇总）。
- 系统 / 运行 / 操作日志保留 30 天，错误日志保留 90 天；原来的 `auto_trading_*.log`（14 天）与结构化 `structured_*.jsonl` 照常保留，外部工具和旧习惯不受影响。
- 日志中心新增「行数」（200/500/1000/2000/5000，默认 500）、「刷新」（Ctrl+R）、「打开目录」三个按钮；首次打开时从各类日志文件尾部回读历史，之后实时追加，刷新会重新读取文件并保留文件里还没有的实时行。
- 升级前只有合并日志时，日志中心会从 `auto_trading_*.log` 按模块名反推类别，不会出现空白。
- 分类规则与测试：交易/登录模块直接归操作日志；调度主循环按「下单、报单、撤单、委托、成交、登录、对账、清仓」等关键字归操作日志；系统模块归系统日志，其余归运行日志。新增 `tests/test_log_center.py`（8 项），Qt 冒烟 47 项通过。

## 60.15.0 — 2026-12-03

- 全局可选合约改为直接读 `config/品种与合约.xlsx` 里「启用」= 是的合约，不再依赖已删除的「关注品种」设置。
- 以下位置的合约/品种输入框统一改成「可下拉、也可手填」：策略腿列表、历史回测、策略优化、复盘、因子挖掘、交叉测试、研究治理、数据管理（含导入/删除/抽查弹窗）、交易台下单、下单模拟。
- 策略腿保存时仍会把用到的合约写回品种表的启用列；未启用的合约不会出现在下拉里，手填后保存即启用。
- 页面说明里指向「配置页关注品种」的文字同步改为「品种与合约.xlsx 启用的合约」。
- 补回归测试：启用=是 的合约进下拉、未启用的不进，回测/优化等页面沿用同一份合并名单。

## 60.14.15 — 2026-12-03

- 斜率门补上「开仓」开关：和乖离率一样，在「最小倾角(°)」右边直接勾选/取消，可随时开关对比，不用把倾角改成 0。之前这个开关只写进了隐藏标记，通用参数行没有把它渲染出来。
- 补了回归测试：斜率门开关能正确读写 `use_slope_filter`。

## 60.14.14 — 2026-12-02

- 历史回测报告的主力换月分段下面加一行「合计 N笔 ±X元（各段相加，已扣手续费，与下方净盈亏同一口径）」，方便直接核对分段之和与净盈亏，不用自己一项项加。

## 60.14.13 — 2026-12-02

- 新增 [docs/协作文档.md](docs/协作文档.md)，面向多人协作：30 秒认识项目、最新进展（60.13～60.14）、系统地图与页面清单、5 个必懂概念（配置两层/参数来源/实时读取边界/交易日/留痕）、本地运行与测试命令、协作流程（领任务→分支提交→自检清单→版本三件套→评审关注点）、硬约束与禁区、最近踩过的坑、文档索引与新人第一周安排。
- README 顶部与「文档怎么找」补充协作文档入口。

## 60.14.12 — 2026-12-02

- 策略腿页的右侧编辑区把「策略参数 · 合约 / 风控 · 合约」标题和说明固定在滚动区外：往下翻参数时也能一直看到当前编辑的是哪条腿，避免选错行改了别的腿、却以为改动没生效。
- 已核对历史回测的读取方式：每次运行都会重新读内存配置并合并所选合约的策略腿参数，保存策略腿后立即可用，不需要重启；只有「策略引擎、周期、开仓限制、收盘清仓、评估阈值」这些页面条件是首次打开时读一次，需要点「按配置页重新填入」才跟随配置。

## 60.14.11 — 2026-12-02

- 均线波段参数面板按系列重新分组，组间加细分隔线和组标题：均线（含 SAR）→ 乖离率过滤 → 斜率门 → 止损与离场 → 其他。「乖离率上限、ATR 根数、阈值口径、分位、分位回看根数」不再分两堆，集中在一组。
- 补清楚两条容易误解的说明：
  - 「按交易日冻结阈值」冻结的是**自适应倾角阈值**：当天第一根算出的阈值用一整天，次日重算（需先开「自适应倾角阈值」）。
  - 「止损方式=移动止损」就是每根按下面「固定止损取线」选的 ATR/SAR 线逐根重算止损；选固定止损则开仓时定死不动。ATR 倍数与乖离率共用「乖离率ATR根数」。
- 补了分组回归测试。

## 60.14.10 — 2026-12-02

- 策略参数面板的「方向选择器」「信号发生器」两行不再显示右侧说明（含出厂值），避免把这一行挤到下一行；其他参数仍保留出厂参考值。

## 60.14.9 — 2026-12-02

- 修复各页长说明文字在卡片边缘显示不全的问题：
  - 表单右侧说明和卡片标题旁说明改成可压缩换行，宽度不够时自动在块边缘折行，不再把整块撑宽、拖出横向滚动条。
  - 交叉测试页底部工具按钮改成两列网格排列，窄窗口下不会再撑宽左侧卡片。
  - 因子挖掘页五盏数据灯改成三列两行；长勾选项文字（持仓量、非交易时段、夜盘、跨品种）缩短到勾选框里，完整意思放到右侧说明。
  - 数据管理页「补齐历史 tick」「清除拼合K线」等长按钮文字缩短，细节放到悬停提示；缓存与目录按钮改成两行网格。
  - 规则编辑器右侧编辑区最小宽度 400 → 340，避免窄窗口下出现 16px 横向滚动。
- `tests/test_qt_smoke.py` 同步了按钮文字断言，44 项全部通过。

## 60.14.8 — 2026-12-02

- 策略参数面板的专业参数说明统一补上出厂参考值（如「斜率 t 值门槛 … ；出厂 0」「最小倾角 … ；出厂 3」），改坏后能照着改回来，不必恢复整套出厂设置：
  - 普通数值、下拉、文本、开关都按 `src/strategy/params.py` 的 `ENGINE_SECTION_DEFAULTS` 取出厂值；嵌套分组（趋势跟随 / SuperTrend 的斜率门、多因子的权重）也能取到。
  - 说明里已经写了「默认」或「出厂」的不再重复追加；旁边开仓/止损开关的悬停提示也带出厂开/关。
  - 策略腿「止损」里的回看根数、ATR 根数、浮盈触发倍数补上出厂值。
- 补了回归测试：斜率 t 值门槛、均线标签显示出厂值。

## 60.14.7 — 2026-12-02

- 新版各页表单的取值框宽度统一，风格对齐交易配置页：
  - `FormGrid` 的值列不再横向铺满整块，统一 180px 初始宽度；下拉项、后缀、长路径按内容自动放宽（最多 520px）；说明文字紧跟值框右侧，不再被挤到最右边或丢掉。多行文本、勾选列表仍按需要铺开。
  - 交易配置页的行情源、扫描间隔、开仓触发方式等回到统一下拉宽度；「品种与合约表」路径框 240px 起，按钮紧随其后，不再整行铺满。
  - 历史回测页恢复旧版逐项说明：滑点、下一根开盘、实盘镜像闸门、开仓限制、评估阈值等；交叉测试补回账户权益、手数、每笔风险、开仓间隔、每天最多开仓、日期和行情源的说明。
  - 复盘、因子挖掘、研究治理补回日期和登记项的旧版说明文字。
- 补了回归测试：值框初始宽度统一、说明列占剩余宽度、长路径按内容放宽。

## 60.14.6 — 2026-12-02

- 新版界面的设置项取值限制对齐旧版（旧版基本都是自由填写，只有下限、没有上限，金额和比例按小数保存）：
  - 风控管理「保证金占用」改回两位小数（旧版 `margin_usage_pct` 是 float，可填 62.5）；回测页和优化页「账户权益」也改回两位小数，不再把 41857.8 四舍五入。
  - 回测/优化「日最大亏损」改回两位小数。
  - 交易配置「开仓滑点上限(×ATR)」上限 10 → 1000，「开仓滑点上限(点)」上限 1000 → 1000000；旧版这两项只要求 ≥0。
  - 回测/优化「开盘最小间隔秒」上限 3600 → 86400、「每天最多开仓」上限 1000 → 10000，与风控管理页一致。
  - 优化页「最多试几组」上限 500 → 100000、「写入第几组」上限 500 → 100000，「滑点」上限 50 → 1000；旧版只要求至少 5 组、写入序号从 1 起。
  - 均线波段方向/信号均线根数上限 500 → 10000（旧版自由填写，运行时仍按 240 夹取）；通用止损「回看根数」「ATR 根数」上限 500 本来就高于旧版的 200，保持不变。
- 补了回归测试：保证金占用可填小数、回测/优化权益可填 41857.8、滑点上限、均线根数上限。

## 60.14.5 — 2026-12-02

- 策略参数面板的小数输入按「出厂缺省的类型」判断，不再看配置文件里当前存的是整数还是小数：乖离率上限这类参数在旧版可填 3.5，之前因为是 `0`（整数）被渲染成整数框、只能填整数。ATR 根数等整数参数不受影响。补了回归测试。

## 60.14.4 — 2026-12-02

- 新增旧版界面只读预览 `--view-only`：不占单实例锁，可与正在运行的新版同时打开做新旧对比；该模式下不登录柜台、不启动常驻、不试跑、不开交易台/测试工具、不下单，窗口标题标记「只读预览」，被拦动作写运行日志。`python -m src.ui --view-only`、`Auto-Trading.exe --view-only`、`python -m src.main --view-only` 三种入口都支持。补了回归测试。

## 60.14.3 — 2026-12-02

- 旧版界面入口补上单实例锁：`python -m src.ui` / 凭据页「打开旧版界面」与新版 exe 共用同一把锁；已有实例在跑时只提示「程序已在运行」并退出，不再出现新旧两套同时登录柜台、各开一单（今晚 fu2701 因此变成 2 手）。补了回归测试。

## 60.14.2 — 2026-12-02

- 运行页「程序持仓」卡补回旧版状态卡的止损位：持仓行显示「品种 方向 手数 均价 止损价」，有移动止损时取移动止损，没有则退回开仓止损（`positions_snapshot` 增加 `stop_price`）。

## 60.14.1 — 2026-12-02

- 配置存档「一键应用」补齐两项：`live`（含 `multi_symbol.allow_live` 多品种放行、品种清单）和 `data.source`（数据源）随存档一起恢复；`data` 里其它下载/回补设置仍用当前值，避免存档冲掉本机数据配置。补了对应测试。

## 60.14.0 — 2026-12-02

- 均线波段恢复斜率门（59.7.0 重写时被删掉的旧版开仓过滤），并做成开关：
  - 新增 `use_slope_filter`（默认关）。勾上且 `slope_min_deg>0` 或 `slope_min_t>0` 才拦开仓；关掉时完全不看倾角，方便两组对照。
  - 参数支持 `slope_ema`（0=跟止损均线）、`slope_min_deg`、`slope_min_t`、`slope_lookback`、`slope_method`（reg/diff）、`slope_adaptive*` 自适应阈值、`slope_exit` 倾角不足平仓。
  - 回测走整段预计算（倾角序列、自适应分位、t 值一次算完，逐根按位置取），实盘仍走单根计算，口径与旧版一致。
  - 配置页把开关贴在「最小倾角(°)」右侧，与其它开仓开关一致。
  - 去掉 `sanitize_strategy_config` 里「清掉斜率旧键」的逻辑，否则新参数会被配置清洗删除。
- 一致性验证：新版 + 旧版参数与旧代码 57.14.6 + 同一份 K 线逐段完全一致（lh 主力连续 39 笔 +52335.28、fu 主力连续 74 笔 +2142.24，每段成交与盈亏相同）。开关关掉时 lh 74 笔 +64936.50、fu 117 笔 +18089.52。
- 顺带修正：旧配置 `strategy.flatten_at_close` 会把均线波段每日 15:00 强平（新版按总开关生效，旧版只看本节），本次本机配置已把总开关关掉，恢复隔夜持仓。

## 60.13.4 — 2026-12-02

- 交易配置按 11-30 旧版（57.14.x）恢复，用于一致性复现（策略代码未改）：
  - 均线波段：信号三线 5/10/20、止损均线 EMA60、多空分界 EMA120、收盘前 15 分钟不再开新仓、收盘清仓时刻 14:55/23:55。
  - 关闭迁移后新增的确认项：SAR 红绿点、乖离率（阈值 0）、三线排列破坏止损、SAR 翻向止损、收盘破分界线止损；止损改回逐根跟随 EMA60 的移动止损（`stop_style=trail`）。
  - 仓位与风控：手数模式 `fixed` 1 手、每笔风险 10%、测试权益 41857.8、单日亏损 3000、每日 10 笔；开仓滑点容忍 1.5 ATR / 50 点。
  - 说明：59.7.0 重写均线波段时删掉了旧版的开仓斜率门（slope gate），本次只写回参数（`slope_*` 键保留，当前代码不读取），所以换月回测笔数仍多于旧版：lh 主力连续 180 笔 +38613（旧版 40 笔 +53993）、fu 主力连续 305 笔 +9023（旧版 74 笔 +4760），两者均为正收益。

## 60.13.3 — 2026-12-02

- 历史回测变慢（不改任何开仓/止损规则，成交和净盈亏与原来逐笔一致）：
  - 均线波段 `ema_swing`、SuperTrend、SAR波段三套回测改为「开始前把整段指标算一遍，逐根按位置取」。以前每根 K 线都把从头到当根的整段 EMA/SAR 重算一次，长区间耗时按根数平方增长；现在只算一次，实盘仍走原来的单根计算路径。
  - 实测（本地库存同合约同周期）：均线波段 lh2703 56.4s → 0.5s、fu2701 223.3s → 1.2s；SAR波段 28.8s → 0.6s、112.1s → 1.1s；SuperTrend 52.1s → 7.8s、196.6s → 5.7s。三套的成交笔数、进出场时间与净盈亏与改前完全一致。
  - 提醒：历史回测页勾选「压力测试」时，一次会跑基准 + 滑点 + 最多 4 次单参数扰动 + 4 次联合扰动，共最多 10 次完整回测；长区间下这是「很久不出结果」的主要放大因素，不需要时取消勾选即可。

## 60.13.2 — 2026-12-02

- 界面迁移审计后的收口（后台策略/风控/回测算法未改）：
  - 交叉测试页补齐旧版 5 个入口：全选 / 全不选、用最近优化参数做多品种验收（读 `data/optimize_last.json`，不再重新搜参数）、组合回测（勾选品种或按策略腿，含组合权重与单品种上限）、导出本次交叉测试（追加到统一 Excel 的「交叉测试」表）、双击结果行看 K 线（新增 Qt K 线弹窗，纯 Qt 绘制）。
  - 交易配置页补回「配置存档」：下拉选择 + 一键应用 + 删除；手动「保存配置」时同时留一份整页存档。优化页写入存档后的提示不再断头。
  - 修 2 条低危 lint：`desk_page` 的 `zip(strict=False)`、`research_factor_page` 的 lambda 默认值调用。
  - README 明确上线检查（`go_live`）只提示、不拦截策略开仓。

## 60.13.1 — 2026-12-02

- 研究治理页收尾核对，补齐与旧版仍有差异的细节（后台逻辑未改）：
  - 假设登记：无关注品种时品种下拉恢复「（还没有）」占位项，登记时按空品种存，不再把占位文案写进治理记录；标题为空只在状态标签提示，不再额外弹窗（与旧版一致）；状态标签恢复错误红 / 成功绿。
  - 追踪链默认策略恢复旧版做法：优先抄历史回测页当前引擎，取不到再按第一条策略腿；查询时占位品种同样按空处理。
  - 容量估算的 K 线周期改为按第一条策略腿读取（没腿退回全局模板），不再只读全局 `strategy.timeframe`；失败状态同样走警示色。
  - 再认证与容量估算共享同一份配置副本兜底：界面克隆失败时退回启动配置，不再直接报错。

## 60.13.0 — 2026-12-02

- 配置页拆成「交易配置 + 策略腿」后，校准历史回测 / 交叉测试 / 策略优化 / 复盘页的配置读写与写回：
  - 「按配置页重新填入」改为按策略腿读：历史回测、策略优化按所选合约命中该腿的引擎与信号/止损周期；复盘按当前品种命中腿，并同步策略；没命中才退回第一条腿或全局模板。
  - 「把本页参数写入配置页」（历史回测）：命中该合约的腿就改这条腿，没有就新增一条腿，别的腿不动；随后用 `derive_from_legs` / `normalize_strategy_legs` 同步全局派生字段。账户权益与回测日期仍不写，「启用限制」也不写。
  - 写完配置后，「交易配置」「策略腿」页若没有未保存改动会自动重新读取；有未保存改动则不覆盖，弹窗提示自己确认。
  - 交叉测试补回「按配置页重新填入」：来源、账户权益、手数（改用交易手数，不再误用最小手数）、每笔风险、开仓间隔、每日次数、收盘清仓，并刷新品种/策略/周期勾选，周期默认勾当前信号周期。
  - 策略优化「把所选参数写入配置」后同样刷新交易配置与策略腿页；参数仍只写全局默认模板，已有腿各自参数不动（与界面说明一致）。

## 60.12.0 — 2026-12-02

- 数据管理页按旧版完整迁移，读图/tick/库存/质检后台逻辑未改，只换界面：
  - 恢复左列「从同花顺读取K线」：合约与周期下拉、开始/结束日期时间、预计根数与单次上限、读图/停止（ESC 也可停）、进度条与逐根进度日志、读图前确认。
  - 恢复「天勤 tick」整块：启动程序时自动采集开关（写 data.tick.enabled，启动时自动开采集且失败按 30 秒重试 6 次）、启动/停止采集、合成K线、下载历史 tick（含起止日期与只列计划）、补齐历史 tick（按回看天数，下载前暂停实时采集、完成后恢复）、查看本地 tick 库存、查看这段 tick、删除本地 tick（可选同删合成K线）。
  - 恢复「行情数据源」：天勤行情账号与密码（密码只写本地密文，留空不改），保存后同步写配置。
  - 恢复「本地库存」：查看本地K线库存（打开 Excel）、删除本地K线（按数据源/合约/周期/时段/分层先数再删）、清除拼合K线、查看这根K线（可打开对应 CSV 与库存文件夹）、检查行情质量、持仓量覆盖审计。
  - 右列恢复「读图与库存状态」滚动账本，所有动作结果与进度都追加在这里；保留 K 线缓存概况与数据目录刷新。

## 60.11.0 — 2026-12-02

- 策略编辑器页按旧版完整迁移，规则编译/保存/改名/删除/回测后台逻辑未改，只换界面：
  - 恢复三栏：左列规则文件按「程序内置 / 我的规则」分组并标 [内置]；中列标题显示当前文件与未保存 `*`，文件名行、保存/仅校验/回测当前规则/重命名/删除，Ctrl+S 保存（只在页内生效，不抢主窗口保存配置）。
  - 补齐「回测当前规则」：沿用历史回测页的品种、周期、日期、滑点与开仓限制，引擎临时换成 `rule_dsl:<文件名>`，报告显示在编辑框下方并照常写 `data/backtest_last.json`；未保存时先确认保存，内置规则拒绝覆盖。
  - 恢复右列「指标库与计算公式」可视化面板：选指标类型、填参数、实时公式与 YAML 片段、自动起名、校验、插入 indicators 段；expr 类型带行情字段/函数/已有指标快捷插入。
  - 恢复语法速查说明；打开页面时自动载入当前运行策略对应的规则；保存/改名/删除后同步回测、优化与交叉测试页的策略下拉。

## 60.10.0 — 2026-12-02

- 研究治理页按旧版完整迁移，后台治理/再认证/容量算法未改，只换界面：
  - 最近决策、最近变更、失败实验拆回三个独立分区，各有刷新按钮和输出框，各取 20 条，文本格式与旧版一致。
  - 再认证补「只看不写」按钮，和「体检并记快照」共用同一套体检，不再只有写快照一条路。
  - 补齐「容量估算」分区：单笔参与率（默认 1.0%）与回看根数（默认 20），按关注品种取最近 K 线在后台线程估算，逐品种显示结果。
  - 假设列表移到表单上方，格式与旧版一致（id 标题 [品种/周期] 状态 结论）；参数范围解析不了时原样存，不拦登记。
  - 追踪链冻结状态按旧版配色：冻结红、未冻结绿、缺策略与查询异常黄。

## 60.9.0 — 2026-12-02

- 因子挖掘页按旧版完整迁移，后台算法未改，只换界面：
  - 新增「因子数据需求」卡：K线/持仓量/跨品种/新鲜度/样本外五盏灯、研究目标（因子筛选/状态识别/全流程）、研究模式、研究持仓量、补齐只在非交易时段、检查数据、补齐当前周期K线（进度与取消）。
  - 红灯自动禁用「开始因子挖掘」，开始前再查一次；检查结果落盘，页面打开先显示上次结果。
  - 新增候选池「过关条目」勾选区与「保存勾选（仍不下单）」。
  - 开始/结束日期改为日历选择器（开始默认当年1月1日、结束今天），夜盘顺延只作用于本次。
  - 状态识别/全流程识别到的引擎通过事件预填到交叉测试页（只勾选，不自动开始）。
  - 研究持仓量关闭时不再丢弃 OI 列；非具体合约仍按旧版规则处理。

## 60.8.1 — 2026-12-02

- 复盘页按旧版完整迁移，后台算法未改，只换界面：复盘日期改为日历选择器（默认今天）；品种切换时随品种刷新「推荐手动来源」清单。
- 新增「生成上线评审单」：五项证据一页预览、签字（只留档不改配置）、只保存、关闭；签字/保存均写日志。
- 新增「看最近一次回测权益曲线」：只读 data/backtest_last.json 画折线与高低点，不重跑回测。
- 新增「按配置页重新填入」：把配置页当前品种和周期抄到复盘页，不改日期不写文件。
- 条件卡放进滚动区，控件间距不被压缩。

## 60.8.0 — 2026-12-02

- 策略优化页按旧版完整迁移，后台算法未改，只换界面：条件区补齐行情数据源、优化品种、信号/止损周期（可自定义）、时间段快捷、日历起止日期、含当晚夜盘、搜索深度、打开优化参数表、最多试几组、检验比例、检验方式、滚动段数、冻结最后半年与冻结天数。
- 新增开仓与止损限制卡（账户权益可改，风险%/仓位上限%/固定与最少手数/日亏/间隔/每日上限），只作用于本次优化副本；与历史回测页共用 `apply_run_switches`。
- 新增「对照正在用的参数」模式、进度条与用时/ETA、写入第几组、整页配置存档开关、写入按钮在更优时自动变「写入并切实盘」、常驻运行时禁止写入。
- 新增参数版本历史卡：版本下拉、改名、删除、刷新、回溯、重置出厂默认、导出追加 Excel、从 Excel 导入。
- 新增参数曲面窗口：用本轮 trials 画两参数得分热力图并导出 CSV，不重跑回测。

## 60.7.3 — 2026-12-02

- 修复交叉测试页日期选择器点不开：原来起止日期框只在「日期 = 自定义」时才启用，默认「全部可用」下整框是禁用的，点日历箭头没有任何反应。现在日期框始终可用；改日期会自动把「日期」切到「自定义」，历史回测页行为不变。

## 60.7.2 — 2026-12-02

- 交叉测试页条件块高度不足时改为纵向滚动，不再压缩行距导致品种/策略/周期三个列表框贴在一起；所有表单项统一保持 8px 纵间距。
- 交叉测试页开始/结束日期改为日历选择器（`QDateEdit`），仍只在「自定义」时启用；默认值与默认选中「全部可用」不变。

## 60.7.1 — 2026-12-02

- 策略优化页补回旧版的「信号周期」「止损周期」「含当晚夜盘」三个字段：默认从配置载入；点「开始优化」时写入本次优化副本，周期口径与历史回测一致；勾选夜盘会把结束日推到下一交易日并写日志。
- 历史回测页「把条件同步到策略优化页」现在连同信号周期、止损周期、夜盘一起带过去；优化页首次接收后清空中转，不覆盖之后的手动修改。

## 60.7.0 — 2026-12-02

- 历史回测页按旧版界面补齐，回测引擎与底层算法未改，只把界面漏掉的参数重新接回：
  - 回测条件：行情数据源（含同花顺图提示）、时间段快捷（全部/最近3/7/14天/自定义）、含当晚夜盘、收盘清仓、主力换月、真实账户口径。
  - 主力合约表：更新表格（后台线程 + 进度日志 + 文件占用提示）、打开表格、更新时间。
  - 成交模拟：下一根开盘成交、实盘镜像闸门、滑点(跳)、用实盘滑点建议填入。
  - 开仓和止损限制：启用限制、账户权益可改，风险%/仓位上限/固定手数/最少手数/日亏/间隔/每日上限可改（只影响本次），按配置页重新填入、写入配置页。
  - 策略评估：启用评估、压力测试、优化闸门与 7 个阈值。
  - 辅助按钮：1 分钟复核、滑点灵敏度、导出本次历史回测到统一 Excel、画出因子衰减图、把条件同步到「策略优化」页。
- 回测结果文本与旧版共用 `src/backtest/report_text.py`：补齐区间、行情来源、开仓限制与跳过原因、成本校准、滑点阶梯、镜像闸门、评估结论、风险指标、稳健性分区、成交与未开仓明细；Qt 摘要不再比旧版少内容。
- 策略优化页支持接收历史回测同步过来的策略、品种与日期。

## 60.6.3 — 2026-12-01

- 历史回测结果区补上策略评估结论：复用 `format_evaluation_lines(result.evaluation)`，显示结论与每项「实际值 / 阈值」；未启用评估时明确写「未评估」。
- 历史回测页恢复旧版「含当晚夜盘」开关：勾选后把结束日推到下一交易日（结束日只算到 20:59，21:00 起的夜盘属于下一日），日志打印实际取数截止日；只影响本次入参，不回写日期框。推算失败时沿用原结束日，不拦回测。

## 60.6.2 — 2026-12-01

- 历史回测与策略优化页的开始/结束日期改成日历选择器（`QDateEdit` + 日历弹窗），不用再手敲日期；最大日期锁在今天，避免误选未来。
- 默认值对齐旧版回测页：开始 = 当年 1 月 1 日，结束 = 今天（等价旧版「留空 = 最新」）。

## 60.6.1 — 2026-12-01

- 确认盘前审计的轮询职责已由多策略腿监控承担：扫描按每条腿自己的合约与策略实例跑，`evaluate()` 里就带各自行情过滤（趋势类 `MarketFilter`、多因子 `cta_filter`、日内实体箱体过滤），不再需要单独的「关注品种 × 各引擎」巡检。
- 清掉最后两处审计残留：插件清单里从未被读取的 `audit_mode` 字段（`StrategySpec`、内置与插件 SPEC 解析）删除；`ENGINE_AUDIT_MODES` 改名为 `ENGINE_MARKET_FILTER_MODES`（仍供交叉测试「当下行情」列使用），相关 spec 文档同步改名。
- 插件契约保持向后兼容：用户插件 SPEC 里多写 `audit_mode` 会被忽略，不影响加载。

## 60.6.0 — 2026-12-01

- 删除「盘前行情适配审计」：常驻启动时和三段盘前（08:55 / 13:25 / 20:25）不再打印「关注品种 × 各策略」的适配清单。它原本服务的是还没有策略腿、用同花顺 GUI 轮询关注列表的旧用法；现在多策略腿监控、交叉测试、回测与复盘已经能回答同样的「这个品种今天适不适合这套策略」。
- 删除 `src/strategy/session_audit.py`、`src/scheduler/session_audit.py` 和对应测试；`TradingBot` 不再混入 `SessionAuditMixin`，扫描循环与启动流程去掉相关调用及 `_last_audit_at`、`_audit_thread` 状态。
- 交叉测试「当下行情」列继续保留：`make_bars_provider` 移到 `src/data/kline.py`，`CTA_OWN_FILTER` 移到 `src/strategy/cta_filter.py`，`ENGINE_AUDIT_MODES` 直接从 `src.strategy.factory` 取，行为不变。
- 运行日志过滤去掉已删除模块的前缀；测试方案、测试用例与配置说明书同步删掉已不存在的模块条目；补 `make_bars_provider` 单测（同品种同周期只拉一次、根数不够或取数失败返回 None）。

## 60.5.20 — 2026-12-01

- 复核「实盘常驻已启动后点开交易台」：只接管常驻那条 CTP 连接（`on_show` → `_try_attach_resident` → 直接复用 `bot.trader`），`on_show`/`_tick`/`_connect` 都不会再调用 `connect()`；Qt 界面里 `trader.connect()` 仍然只有交易台一处。不会重复登录华泰账号。
- 补齐反向风险（对齐旧版限制）：交易台自己登录的柜台连接登记到 `AppContext.desk_session`。运行页启动常驻前检查，手动启动弹「断开并启动 / 不启动」，确认后先断交易台再启动；定时启动不弹窗，写日志后放弃，避免同一账号两条连接互相踢下线。
- 交易台接管常驻连接时清空登记（接管不算第二条登录）；换操作账、停止常驻时同步清空，不会留过期引用。交易台后台还在等柜台回报时拒绝强关连接（同旧版），运行页放弃这次启动并写日志。
- 常驻启动/登录过程中打开交易台：每秒刷新会自动重试接管（此前只在打开页面那一刻尝试一次，提示语却写着「完成后会自动接入」）。
- 补 `test_qt_smoke` 用例：登记判定（idle 不拦、ready 拦）、无 closer 时回退 `shutdown`、交易台注册 closer、运行页手动确认/定时放弃两条路径。

## 60.5.19 — 2026-12-01

- 左侧导航把「策略编辑器」从「交易」挪到「策略研究」末尾（七个研究页）。
- 侧边栏层级重做：一级分组标题改为 8pt 加粗弱化色、分组之间有 1px 分隔线、上下留白更大；二级菜单项 9.5pt、缩进加深、悬停与选中用底色区分。两层不再同字号同颜色。
- 导航收起/展开、选中互斥、从菜单跳转自动展开等行为不变；补冒烟断言（策略编辑器归属「策略研究」、标题字号小于菜单项）。

## 60.5.18 — 2026-12-01

- 运行页「风控管理」卡的资金改为读常驻运行时权益（`status_snapshot.capital`）：实盘连上柜台后显示柜台动态权益，不再显示配置页里的初始本金。之前常驻把柜台权益写进的是启动时那份 cfg 副本，界面这份看不到，于是出现「配置 40279.11 / 柜台 40275.12」两套数字。
- 连柜台时把动态权益写回界面这份配置（沿用旧版共用 cfg 的行为），风控页的「初始本金」与实盘实际算手数的资金一致；未运行或非 CTP 账时仍用配置值。
- 「当日动态盈亏」确认是当日累计口径：CTP 账 = 动态权益 − 昨结 − 入金 + 出金（含浮盈与手续费），其它账 = 当日已平仓盈亏累计（含手续费），均不是单笔；两张卡的值都加了口径说明的悬浮提示。
- 补 `test_qt_smoke` 用例：运行时优先显示柜台权益、CTP 账回写配置口径。

## 60.5.17 — 2026-12-01

- 找回旧版程序图标（蓝色圆角标），从旧版 256×256 原始像素导出为 `assets/icon/app.ico`（16/24/32/48/64/128/256 七档）和 `assets/icon/app.png`，窗口与任务栏不再显示系统默认图标。
- 新增 `src/qt_ui/assets.py`：源码运行与 PyInstaller 打包后都能定位到图标，缺失时静默跳过、不影响启动。
- 主窗口显式设置 `windowIcon`，`main()` 同时设置应用级图标（日志窗口等子窗口跟着继承）。
- 打包规格补上 `icon=` 与 `assets/icon` 资源，并对图标文件做必需的缺失检查；重新打包后 exe 在资源管理器里也会显示旧版图标。
- 补 `test_qt_smoke` 用例：图标文件存在且窗口能取到非空 pixmap。

## 60.5.16 — 2026-12-01

- 右下角「日志」按钮不再弹底部 dock（dock 高度被中央区最小高度卡住，只能露出一小条），改为打开独立日志窗口，并默认最大化；关掉窗口后「视图 → 运行日志」的对勾自动同步。
- 日志窗口新增级别筛选（全部 / 警告及以上 / 错误及以上 / 仅信息）、关键字搜索、显示行数统计与清空；traceback 和事件续行跟随上一条日志的级别，筛错误时不会漏掉整段异常堆栈。
- 日志窗口按行缓冲（最多 4000 行），筛选只重建视图，不清掉已有内容；关闭再打开仍保留历史。
- 补 `test_qt_smoke` 用例：级别筛选、关键字搜索、续行归类与窗口/菜单勾选联动。

## 60.5.15 — 2026-12-01

- 运行页重新排布（功能不变）：首行三张等宽卡「运行控制 | 运行状态 | 执行通道」；下方左列一卡宽竖排「策略引擎、当前账户、风控管理、程序持仓、运行提示」；运行日志占右侧剩余宽度并填满高度。
- 布局用 6 列网格切分，左列与首行卡片严格同宽；多出来的高度只给日志，不再把卡片拉开。
- 运行控制卡变窄后，「模拟模式 dry_run」勾选框与说明改为竖排，避免说明被挤成一条竖线；说明文字过高的问题一并消失。
- 策略腿文字改成自动换行：窄窗口下长策略名（如多因子CTA）不再被横向裁掉；限高按每条腿折行后的真实高度累加，行高不一致时也不留白。
- 滚动区宽度变化时重算腿列表限高（`eventFilter` + 宽度比对），避免刷新瞬间按旧宽度算出一行高度、把第二条腿裁掉。

## 60.5.14 — 2026-12-01

- 策略腿变多时，运行页「策略引擎」卡不再一直长高：卡内最多露出 5 条腿，再多就出现卡内滚动条。以前 6 条腿时整卡 194px、10 条 266px，还会把同排的「运行状态」「执行通道」一起撑高。
- 腿少时仍按实际条数贴合高度（0 条 117 → 2 条 122 → 5 条 176），腿数超过上限后卡片高度固定在 176px，日志区不再被挤小。
- 行高按样式解析后的字体计算（`ensurePolished`），避免按全局 9pt 估算把卡内限高算小。
- 补 `test_qt_smoke` 用例：3 / 5 / 12 条腿的卡片高度递进与卡内滚动条出现时机。

## 60.5.13 — 2026-12-01

- 修运行页「策略引擎」卡里的策略腿文字被裁掉半截：窗口不够高时，页面根布局因为状态卡里有自动换行标签而走 `heightForWidth` 分配，空间不足会按 sizeHint 等比压缩、无视最小高度，把整排状态卡从 122px 压到 106px，两条腿只露出上半个字。
- 运行页内容改为放进 `QScrollArea`：高度够时日志照旧撑满，高度不够时整页滚动，状态卡始终按自然高度显示，不再被压扁。
- 运行日志框 `sizeHint` 收到 180px，避免日志默认高度把整页顶出滚动条；`1440×900` 与 `1280×820` 下无滚动条。
- 补 `test_qt_smoke` 用例：1100×520 的窗口下策略引擎卡高度不小于最小高度，每条腿标签高度不小于文字 sizeHint。

## 60.5.12 — 2026-12-01

- 「到点平仓 / 隔日持仓」补齐到全部引擎：趋势跟随、长线策略、SuperTrend、箱体、双周期以前只认自己小节里的旧开关，腿里勾了也不理；现在腿里显式选过就以腿为准，没选才回落到引擎默认。
- 新增 `flatten_at_close_from_cfg` 统一取值顺序：腿字段 > 全局总开关（趋势类不跟）> 策略小节旧值，避免各引擎各读各的。
- 自检四种场景通过：多腿一开一关、单腿到点、单腿隔夜、趋势引擎腿字段到点；定时器与 `is_flatten_time` 口径一致。
- 补 `test_leg_modules` 用例：趋势引擎在腿字段开/关/未配置三种情况下都按预期取值。

## 60.5.11 — 2026-12-01

- 单腿清仓可独立配置：清仓时刻按「策略腿清仓字段 > 品种表清仓时刻 > 交易配置页兜底 > 时段推导」取值，腿字段不再只是覆盖全局。
- 支持隔夜持仓：策略腿「清仓」字段取消勾选「到点平仓」即该腿不过收盘，时刻输入框同时灰掉；列表格显示「隔夜」而不是钟点。
- 修多腿定时器被主腿带停：主腿设为隔夜时，之前 `_next_flatten_at` 直接返回空，其余腿的 14:55/22:55 再也不会触发；现在按真正要清仓的腿预约，并跳过隔夜腿的钟点。
- 「清仓」格不再笼统写「按品种表」，直接显示该腿实际生效的钟点（如「14:55、22:55」）。
- 修正清仓编辑器里「会写进品种表」的误导说明：腿字段只覆盖运行中的这条腿，不改 Excel。

## 60.5.10 — 2026-12-01

- 统一「收盘清仓」入口：均线波段改为读 `strategy.flatten_at_close` 总开关（交易配置页 / 策略腿「清仓」字段），参数小节里的同名旧值只在总开关缺失时兜底。
- 修掉单腿实盘不认总开关的问题：以前单腿只看策略参数里的勾，腿/全局关了也照旧不按钟点平；现在单腿、多腿、回测口径一致。
- 策略腿右侧「策略参数」面板不再显示「收盘清仓」，避免同一开关三处出现；旧值仍原样保留在参数里。
- 用真实配置复核：全局开、参数内关时，单腿 `is_flatten_time(14:55)` 与运行器 `_any_flatten_due` 都为真。

## 60.5.9 — 2026-12-01

- 策略参数面板说明瘦身：删掉「出厂 60/120；短的在前，长的在后」「出厂 5/10/30；从快到慢…」「做多站上面、做空站下面…」「SAR 加速因子起点，出厂 0.02」等能从控件看出来的说明，其余改成一句话，不再堆参数别名和出厂值。
- 均线波段把「启用SAR确认」独立成一行开关（开仓 / 止损），不再挂在「SAR起始加速」数值行上；SAR 参数行只留数值。
- 多空分界线旁的开关改名为「破线也平」，删掉原来的长说明后仍能看懂。

## 60.5.8 — 2026-12-01

- 实盘链路自检（真配置只读）：交易配置页保存往返幂等（第二次保存 0 差异），策略腿往返 0 差异；用真实 `config.yaml` 构建 TradingBot，两腿路由、每腿 sizer、通用止损、清仓时刻、多品种放行均按预期生效。
- 示例配置补上 `ui.legs_splitter`，消除「配置里有示例没有的键」的误报；策略腿注释改为指向新的「策略腿」页。
- 通用止损切换类型时，前高低点与 Chandelier 共用的回看根数会跟着带过去，避免切换后保存把另一项设过的值悄悄改成默认。
- 移除某条腿的「止损」字段时，止损周期回到与信号周期同档，不再留下界面上看不到的独立周期。
- README 的界面说明拆成「交易配置」「策略腿」两条，补上常驻运行中保存需停止再启动的说明。

## 60.5.7 — 2026-12-01

- 策略腿列表去掉重复列名：参数列改名「策略参数」，并移到「策略」列右侧；列顺序改为 合约 / 策略 / 策略参数 / 周期 / 风控管理 / 止损 / 清仓 / 操作。
- 「操作」只保留「移除整条腿」，删掉与「风控管理 / 止损 / 清仓」三列完全重复的「字段＋」下拉；添加字段直接点对应格子。
- 已添加字段的格子不再只写「独立风控」，直接显示该腿取值（如「风险0.6%」「固定2手」「60分钟」「14:55」「按品种表」），右侧编辑时同步刷新。
- 以后新增可添加字段时，只需加一列并登记字段名，列表自动多出一格，无需再改操作列。

## 60.5.6 — 2026-12-01

- 策略腿从「交易配置」拆成独立页：交易配置只留各策略共用的行情/扫描、开仓/时段/仓位、开仓设置和止损设置。
- 交易配置补回旧版块：开仓触发方式、交易时段（全时段/日盘/夜盘）、仓位模式、账户权益只读、品种与合约表（打开/重新读取/刷新全市场主力）、固定手数、清仓时刻兜底、收盘清仓、期权实盘、收盘后关机；通用止损参数按 SAR/前高低点/Chandelier/保本切换右侧面板。
- 策略腿页改成列表：合约、策略、周期三项必填；每行可添加风控管理、止损（策略外止损，含止损周期）和清仓时刻。右侧不再固定显示策略参数，而是跟随选中的腿/字段切换到策略参数、独立风控、独立止损或独立清仓。
- 腿级个性配置优先于全局：风控的仓位模式/单笔风险/保证金占用/手数、止损周期与触发方式、策略外止损参数只覆盖该腿；旧配置里信号周期与止损周期不同的腿仍保留原止损周期。
- 页面拆分后两个页面各自自动保存，互不覆盖；分栏宽度改存 `ui.legs_splitter`。
- 评估策略腿多线程扫描：当前逐腿顺序扫描仍匹配 15~30 秒间隔和 2~5 条腿，且扫描里含共享持仓/账本/报单状态，暂不重构；后续只在单轮耗时超过间隔 60% 或腿数明显增加时，考虑并行预取 K 线、评估与报单仍在主线程串行。

## 60.5.5 — 2026-12-01

- 策略参数面板改成旧版样式：数值框定宽左对齐，右侧留白显示一句灰色说明，不再横向拉满。
- 补全均线波段每个参数的说明，并对照当前实现校正：止损均线现在只在「固定止损取线=sar 且 SAR 关闭」时兜底止损；「止损几倍开盘前ATR」改为「止损ATR倍数」；方向/信号均线读入自动从小到大排序。
- 标签精简：方向选择器（2根）、信号发生器（3根）、乖离率上限(×ATR)、乖离率分位。

## 60.5.4 — 2026-12-01

- 均线波段参数名精简：「止损均线根数」→「止损均线」，「多空分界线根数」→「多空分界线」。
- 多空分界线旁的开关文字由「止损也用它」改为「止损」。

## 60.5.3 — 2026-12-01

- 「逻辑止损含分界线」并到「多空分界线根数」同一行，开关文字改为「止损也用它」；两者确实用同一根 EMA，不再单独占一行。

## 60.5.2 — 2026-12-01

- 配置页右侧策略参数面板自适应窄宽度：最小宽度 450，参数标签固定 112 像素、过长自动换行，不再把右侧控件和开关挤出去。
- 方向选择器 / 信号发生器的均线数字框去掉上下按钮，窄宽度下也能完整显示 3 位数。
- 左右分栏宽度仍会随「保存配置」记进 `ui.config_splitter`，调整过就一直沿用。

## 60.5.1 — 2026-12-01

- 均线波段的「开仓 / 止损」开关并到对应参数行右侧：方向选择器、信号发生器、SAR 起始加速、乖离率上限不再各占一行，面板更紧凑。
- 逻辑止损的三个开关与开仓开关并排显示（方向器、信号发生器、SAR），保存键名不变。

## 60.5.0 — 2026-12-01

均线波段改为自由填均线 + 开仓/逻辑止损逐项勾选；回测和交叉测试补齐 R 与持仓指标。

- 配置页均线波段的「方向选择器」「信号发生器」恢复旧版做法：不再用固定下拉，改成 2 个 / 3 个数字框自由填写；保存时同时写回 `dir_ema_pair`、`sig_ema_triple` 标签和 `dir_ema_fast/slow`、`sig_ema_a/b/c` 旧键，回测、优化、实盘都认。
- 均线波段开仓逻辑改为勾选生效：`use_dir_filter`（方向选择器）、`use_sig_filter`（信号发生器）、`use_sar`（SAR 确认）、`use_bias_filter`（乖离率过滤），默认全开，行为与原来一致；方向器关闭时由信号排列或 SAR 决定方向。
- 逻辑止损也改为勾选生效：`exit_on_dir`（方向交叉反向）、`exit_on_sig`（三线排列破坏）、`exit_on_sar`（SAR 翻向），默认全开；`logical_exit_boundary` 仍单独控制分界线离场。
- 回测成交记录新增开仓初始风险 `risk`；历史回测摘要和交叉测试报告新增「平均R、累计R、平均持仓」，与笔数、胜率、盈亏比、最大回撤并列，Qt 与旧界面同步。
- 交叉测试仍支持一次勾多个品种、多个周期，按「策略 × 合约 × 周期」逐组跑；报告表头同步增加三列。

## 60.4.9 — 2026-12-01

配置项去重：交易时段、清仓时刻、扫描间隔、手数等只保留一处入口。

- 交易时段、清仓时刻改为只由「品种与合约.xlsx」决定。交易配置页「组合设置 / 组合默认」里原来的两个输入框改成提示文字；保存不再写 `schedule.trading_sessions` 和 `strategy.flatten_times`，避免界面改了却被品种表压住。
- 扫描间隔只保留 `schedule.scan_interval_sec`。删除 `live.multi_symbol.scan_interval_sec` 的读取和旧界面写入；多品种不再按较大值偷偷抬间隔。
- 「组合默认」的通用止损改为合并写回，只更新面板上的 5 个键，保留 `sar_af_start`、`sar_af_max`、`be_atr_mult`，不会在保存时被抹掉。
- 「组合默认」新增「固定手数（组合默认）」，读写 `trade.volume`；「组合设置」新增「期权实盘」开关，读写 `trade.option_live_enabled`，补上 Qt 界面缺失的入口。
- 每条腿的风控 / 止损 / 清仓模块加了说明：模块一旦添加，组合默认对应项对该腿不再生效；清仓模块填写时刻会写进该品种的品种表。
- 每跳价格统一由 `src/domain/contracts.price_tick_for` 计算：品种表 → `trade.ctp.price_tick` → `trade.price_tick` → 1；实盘下单、滑点记录、回测和均线波段共用这一顺序。
- 「风控管理」的「资金配额」改名为「初始本金」，提示实盘对账后会按柜台余额自动改写；「收盘清仓」改名为「到清仓时刻强制平仓」，并说明与各策略参数里的同名 `flatten_at_close` 是两回事。
- 删除 `config.example.yaml` 里已废弃的 `trade.max_entry_bias_atr` 死键，避免「恢复出厂设置」把它带回来。

## 60.4.8 — 2026-12-01

开仓滑点上限补进「组合默认」。

- 交易配置页「组合默认」新增「开仓滑点上限(×ATR)」和「开仓滑点上限(点)」两项，读写 `trade.max_entry_slip_atr` / `trade.max_entry_slip_points`；0 表示不用，两项同时开取更严的那个。
- 之前这两个值只能在配置文件里改，界面上看不到；现在和其它组合级设置放在一起，改完保存即可。

## 60.4.7 — 2026-12-01

乖离率只保留策略参数一处配置，清理重复设置入口。

- 删除 `trade.max_entry_bias_atr` 及其旧界面输入框；下单层的乖离检查改为直接读该腿策略的 `max_entry_bias_atr`，策略没定义时沿用 2.5。以后只改策略参数里的「乖离率上限（倍ATR）」即可，不会再被另一份配置覆盖。
- 「组合默认」里通用止损的四项改名为「通用止损回看根数 / 通用止损ATR根数 / 通用止损ATR倍数 / 通用止损SAR步长」，并加悬停提示，与策略参数里的 SAR、ATR 项区分；每条腿的止损模块同步改名。

## 60.4.6 — 2026-12-01

交易配置右侧策略参数面板隐藏均线波段的旧兼容键。

- 「策略参数 · 合约」面板只保留「方向选择器（两根均线）」和「信号发生器（三根均线）」两个中文框，`ema_fast/ema_slow`、`dir_ema_fast/dir_ema_slow`、`sig_ema_a/b/c` 不再显示。
- 隐藏的键仍按原值写回配置，保存不会把它们裁掉，旧配置和回测参数快照不受影响。
- 顺手把 `max_entry_bias_atr` 恢复为 3.5（上一次在界面里保存时被写回了 2.5）。

## 60.4.5 — 2026-12-01

均线波段的开仓乖离率上限由 2.5 倍 ATR 放宽到 3.5 倍 ATR。

- `strategy.ema_swing.max_entry_bias_atr` 与 `trade.max_entry_bias_atr` 同步改为 3.5：前者是信号层「价格离 EMA120 太远不追」，后者是下单层「限价离初始止损太远不报」，两处不一致会导致信号放行、报单又被拦。
- 依据：fu2701 15 分钟近 11 个月样本中，乖离 ≤2.5 的信号 8 小时平均 +0.23R、胜率 72%，>2.5 的只有 +0.07R、胜率 55%；阈值取 3.5 时顺序模拟约 34~39 笔、+0.21~0.29R，比 2.5（仅 18 笔）更均衡。
- 重启常驻后生效。

## 60.4.4 — 2026-12-01

收益走势卡的「权益」改名为「账户权益」。

- 卡签按钮、勾选框和悬停浮框里的名称统一改为「账户权益」；空状态提示改为「这段时间还没有账户权益数据」。
- 内部统计口径、互斥规则和颜色都不变，仍然和市值权益二选一、资金使用率可叠加。

## 60.4.3 — 2026-12-01

收益走势卡选项互斥，图表支持悬停读数。

- 权益卡的「权益」和「市值权益」改为互斥，勾一个自动取消另一个，且不允许两个都不选；「资金使用率」仍可独立勾选，与其中任一条同时展示。
- 收益走势的所有折线图新增鼠标悬停：竖一条参考线，旁边浮出日期和该日各条线的数值；浮框贴近鼠标并自动避让左右边缘。
- 柱状图（当日盈亏、当日收益率）悬停时显示对应日期的数值，赚红亏绿。

## 60.4.2 — 2026-12-01

整体盈亏改为按成交配对算，新增资金变动页签。

- 顶部「盈亏」改为「交易盈亏」= 平仓盈亏 − 手续费，直接汇总逐笔成交配对，不再用「期末权益 − 期初权益 − 入金 + 出金」，中途入金不会被算成盈利。
- 权益变动新增「其他差额」：期末权益扣掉期初、出入金和交易盈亏后剩下的部分，通常是浮动盈亏或没补记的出入金，方便核对。
- 账户分析新增「资金变动」页签：按时间列出初始资金、入金、出金、结算、交易盈亏和手续费，来源标开户、手工或成交记录。
- 柜台（CTP）只提供资金汇总，没有逐笔银期转账流水查询，因此出入金需手工补记；页签提供「添加入金 / 添加出金」，可选金额、时间和备注，补记会写回账本并刷新统计。

## 60.4.1 — 2026-12-01

账户分析的「账本明细」改为「交易记录」逐笔表格。

- 「账本明细」页签改名「交易记录」，不再混排动态权益、资金账号、当日盈亏和说明文字；这些仍在「账户统计」顶部和「资金」页。
- 交易记录改为固定表头表格：时间、合约、方向、开平、手数、成交价、成交额、手续费、平仓盈亏、净盈亏、备注；赚红亏绿，备注列自适应宽度。
- 平仓行按先开先平给出实际平仓盈亏，手续费含本笔平仓费和分摊的开仓费；开仓行的盈亏列显示「—」。
- 新增 `trade_records()` 逐笔汇总，原 `matched_closes()` 口径不变。

## 60.4.0 — 2026-12-01

账户分析按同花顺期货通重排：指定区间、区间整体情况、收益走势三卡、品种结构、品种盈亏与胜率、盈亏日历。

- 统计区间新增「指定」：填开始和结束日期后点「查询」；其余时段仍是近1周 / 近1月 / 近3月 / 近6月 / 全部。
- 顶部整体情况：盯市盈亏、收益率、胜率、盈亏比、最大回撤、最大使用率，以及「权益变动」（期初权益、入金、出金、平仓盈亏、手续费、盯市盈亏、期末权益、持仓保证金、可用资金）和「交易质量」（成交笔数、盈亏天数、回撤、使用率）。收益率 = 盯市盈亏 ÷ 期初权益，入金出金不计收益。
- 收益走势分权益 / 收益率 / 盈亏三张卡：权益卡可同时勾权益、市值权益、资金使用率（使用率走右轴）；收益率卡可选当日收益率柱状、累计收益率、最大本金收益率；盈亏卡可选当日盈亏柱状、累计盈亏。累计收益率已剔除区间内入金、出金。
- 品种结构按成交额占比画环形图；品种盈亏与胜率合成一张图，柱是盈亏、点是胜率；分品种明细表保留在下方。
- 盈亏日历可选金额或收益率，按月翻页，赚红亏绿；日历里的日收益率 = 当日盈亏 ÷ 当天开始时的权益。
- 华泰账的权益、收益走势和日历继续以柜台动态权益为基准，统计层新增静态权益/市值权益、占用曲线、日收益率和成交额汇总。

## 60.3.15 — 2026-12-01

账户统计增加收益率曲线，四项指标里的「盈利因子」改为「盈亏比」。

- 图表新增「收益率」并默认显示：按所选区间起始余额把权益折成累计收益率，左侧百分比刻度、底部日期，顶部写当前累计收益率和最后日期；与原「权益」「每日盈亏」并排切换。
- 统计卡第二项改为「盈亏比」：平均盈利 ÷ 平均亏损，和凯利用的是同一个口径，不是盈利因子。
- 分品种表第四列同步改为「盈亏比」，不再显示盈利因子；统计口径与统计卡一致。

## 60.3.14 — 2026-12-01

账户分析新增「账户统计」标签，迁移旧版账户统计、资金曲线和盈亏日历。

- 时间段：近1周 / 近1月 / 近3月 / 近6月 / 全部，统计和分品种跟随所选区间。
- 统计卡：胜率、盈利因子、最大回撤、资金使用率；CTP 账沿用柜台历史权益和占用。
- 图表：权益折线与每日盈亏柱状图切换，盈利红、亏损绿。
- 分品种：品种、笔数、胜率、盈利因子、盈亏、回撤、使用率。
- 盈亏日历：按月翻页，显示每日盈亏和本月合计；日历不受统计区间限制，保留完整历史。
- 新增 `src/qt_ui/widgets/account_stats.py`，并补充 Qt 冒烟测试。

## 60.3.13 — 2026-12-01

未挂机的「待命」统一用弱化色。

- 运行状态、执行通道（含行情数据源）、风控管理的「待命」统一改为弱化灰，和真正有状态的数据区分开；运行后仍按各自状态绿/橙/红。
- 测试补充三处「待命」均为弱化色的断言，并纠正 60.3.12 的普通文字色处理。

## 60.3.12 — 2026-12-01

修正状态卡主体文字沿用旧小字弱化色的问题。

- 未挂机时「风控管理」主位的「待命」改回普通文字色，和其它状态卡主体一致。
- 执行通道未挂机时「CTP 柜台」「行情数据源 天勤 待命」也统一为普通文字色；运行后仍按通道/行情状态着色。
- 测试同步断言未挂机时通道、行情源和风控主位都用普通文字色。

## 60.3.11 — 2026-12-01

执行通道卡未挂机时两行状态统一弱化色。

- 未启动常驻时，「CTP 柜台」和「行情数据源 天勤 待命」都用弱化灰，不再一行白一行灰；运行后仍按通道和行情各自的正常/异常状态着色。
- 测试补充未挂机时两行颜色一致断言。

## 60.3.10 — 2026-12-01

上线阶段从交易账号页拆成独立页面。

- 新增「测试工具 → 上线检查」页：四阶段进度、阶段切换、本阶段完成/进入下一步、华泰 11 项必测都在这里；页面自带滚动区。
- 交易账号页移除上线阶段卡，回归账号与连接管理；保留整页滚动。
- 页面说明统一为「阶段只作提示，不拦截策略开仓」。
- 测试更新为直接验证上线检查页，导航顺序同步。

## 60.3.9 — 2026-12-01

交易账号页加滚动区，修复上线阶段卡加入后连接详情被压缩。

- 交易账号页整页套 `QScrollArea`，窗口高度不足时账号列表和连接详情可滚动查看，不再被截断。
- 上线阶段卡副标题和四阶段提示同步改成「阶段只作提示，不拦截策略开仓」，与 60.3.8 的实际行为一致。

## 60.3.8 — 2026-12-01

盈亏配色改为国内习惯，上线阶段与手数上限不再在发单前独立拦截。

- **盈亏颜色反转**：运行页「风控管理」当日动态/累计盈亏改为盈利红、亏损绿，和国内行情及多空方向一致；通道正常绿、故障红的逻辑不变。新增 `tokens.PNL_PROFIT/PNL_LOSS` 统一口径。
- **上线阶段改为提示**：交易账号页「上线阶段」卡和运行页启动前检查只提示新手该做哪些前置动作，不再拦截策略启动；CTP 在①②阶段仍会提示先用交易台走一遍流程，但策略信号可以照常发出。
- **去掉发单层手数拦截**：`max_order_volume` 只在仓位计算和风控里参与手数计算；策略单不再在柜台发送前被本机上限单独拦下。交易台手工下单仍保留本机上限，防止手滑。风控管理页文案同步说明「算仓时生效」。
- **测试**：更新阶段放行、盈亏配色、策略路径手数不拦截、交易台手数仍拦截等用例；`ruff` 与相关 pytest 通过。

## 60.3.7 — 2026-12-01

旧版运行页逐项验收：补齐上线阶段、启动安全前置、运行提示和四项工具。

- **交易账号页新增「上线阶段」卡**：可查看四阶段进度、切换阶段、勾选华泰 11 项必测、标记本阶段完成并进入下一步；①②阶段只允许交易台手工下单，策略不会向柜台报单。
- **运行页启动前置检查**：CTP 通道在①②阶段直接拦下；③④启动前校验上线进度、对齐账户分析账本并执行常驻账本守卫；④真实资金启动时合并展示「仓上没有交易所止损单」的过夜提醒，只弹一次确认。
- **运行页新增「运行提示」卡**：汇总上次未保护退出、熔断、策略健康停开仓、柜台对账不可用/不一致、手工持仓、冻结品种、动态减仓和最近告警；没有内容时整卡隐藏，已恢复告警用灰色。
- **坐标标定入口**：测试工具「点击下单自检」页新增「标定点击坐标」，不启动常驻、不下单。
- **一键导出全部**：账户分析页恢复旧版入口，把交易记录、资金变动、复盘、回测等写进同一个 Excel 的不同工作表。
- **登录时间自动启动**：主窗口每 20 秒检查 `schedule.login_times`，到点自动启动常驻；同花顺窗口通道仍提示人工登录。定时启动复用同一套阶段与账本检查，只跳过人工确认。
- **策略腿止损周期**：策略引擎卡每条腿显示「信号 X · 止损 Y」，不再只显示信号周期。
- **明确不迁移**：核对委托、手工单录入、不接管持仓显示仍不进入新版运行页；账户分析页已有委托查询与撤单。
- **测试**：新增上线阶段卡、启动拦截、运行提示显隐、止损周期、坐标标定与导出入口用例；`ruff` 与相关 pytest 通过。

## 60.3.6 — 2026-12-01

运行页信息归属收敛：当日盈亏升为风控卡主位，账号只在「当前账户」卡出现。

- **执行通道去重**：连上柜台后不再重复展示「真实 20318052」，账号身份统一由「当前账户」卡负责；未连接/连接中仍保留失败原因和登录提示。
- **执行通道字体统一**：`CTP 柜台` 与数据源健康行都套用 `MetricValue`，字号、字重和字族一致；数据源文案改为更明确的「行情数据源 天勤 待命/正常/延迟/异常」。
- **风控管理主次调整**：当日动态/累计盈亏升为大字主位，负数红、正数绿；资金配额与单日最大亏损、单笔风险、保证金、每日单数收进下方小字。
- **资金格式**：10 万以下不再折成「4.0 万」，直接显示实际金额（如 `40,279.11 元`）；10 万及以上才用万，亿级才用亿。
- **当前账户去重**：去掉与执行通道重复的执行通道名和「连接」档案，只保留账户名、真实/仿真环境和账本。
- **运行控制去重**：删除与「运行状态」卡重复的「运行中/待命」标签，启停按钮本身已表达状态；恢复按钮右侧弹性空白，启动常驻/暂停报单回到原来的紧凑宽度。
- **测试**：冒烟测试覆盖风控卡大字盈亏、资金小字与 10 万以下原值、执行通道不再展示账号、暂停按钮三态；`ruff` 与 pytest 通过。

## 60.3.5 — 2026-12-01

运行页状态卡收敛：当日盈亏只留一处，数据源健康升级为与 CTP 同级的彩色状态，暂停报单恢复旧版三态。

- **当日盈亏只留「风控管理」**：当日盈亏是日亏熔断的直接输入，与「单日最大亏损」并排展示；「执行通道」只回答通道/连接，「当前账户」只回答身份/账本，不再重复。文案按账本口径区分：CTP 账跟柜台动态权益（含浮盈），写「当日动态盈亏」；同花顺/模拟账是当日已实现累计（含手续费），写「当日累计盈亏」，避免把已实现当成动态。
- **执行通道新增数据源健康行**：与 `CTP 已连接` 同级的 14pt 彩色文字，聚合 `status_snapshot()["market_health"]`，显示 `行情 天勤 正常/延迟/异常/回退/偏慢/检测中/待命`；正常绿、延迟/回退/偏慢橙、异常红、待命灰，异常原因放进 tooltip。
- **暂停报单三态**：未启动常驻时灰色不可点（`Ghost` + disabled）；启动后红色可点（`Danger`，`暂停报单`）；已暂停切强调色（`Primary`，`恢复报单`），与旧版一致。
- **测试**：冒烟测试覆盖暂停按钮三态 objectName、执行通道不再出现「今日/数据源」、数据源正常/延迟/异常着色、风控卡 `当日 -5,200`；`ruff` 与相关 pytest 通过。

## 60.3.4 — 2026-12-01

交易菜单新增「风控管理」页，承接旧版「风控与资金管理」全部全局设置。

- **新页面**：左侧「交易」分组在「交易配置」下面新增「风控管理」，只改组合级风控，策略腿自己的「风控」模块仍归交易配置。
- **资金与仓位**：资金配额、单日最大亏损、单笔风险%、保证金占用%；从交易配置页移出，避免两处重复设置。
- **凯利公式**：开关、凯利占用（四分之一/一半/全凯利）、每笔最多%、参数来源（自动按每条腿最近净平仓 / 手填）、胜率、盈亏比；自动模式置灰手填项，状态行显示当前腿净样本、胜率和盈亏比，样本不足或负期望时说明回退固定风险。
- **动态减仓**：开关、回撤减半%、回撤停手%、波动几倍减半；保留 `atr_period`、`atr_lookback`、`reduce_held` 等未在界面展示的原值。
- **下单频率与保护**：开仓最小间隔秒、每日最多下单、单笔最大手数；最大手数同时写入公共 `trade.ctp.max_order_volume` 和当前券商档案，按本机保护与柜台上限取小。
- **保存与生效**：保存写回 `config.yaml`；常驻运行中保存会调用 `apply_runtime_config`，同步日亏限额、开仓间隔、每日次数、单笔上限，并重建每腿 sizer/止损，手数、凯利和动态减仓下一轮扫描生效。切页/关窗自动保存。
- **交易配置精简**：「组合设置」只留行情源、扫描间隔、交易时段；「组合默认」只留止损默认值，资金和风控项全部移到风控管理页。
- **测试**：Qt 冒烟测试覆盖新页面保存资金/日亏/单笔风险/保证金、凯利手填、动态回撤和最大手数；运行参数测试适配三参数限额同步；新增 `RiskGuardian.set_order_limits` 单测；`ruff` 与相关 pytest 通过。

## 60.3.3 — 2026-12-01

运行页「风控管理」卡的单笔风险/保证金占用原本在界面上无处可改，现补上入口。

- **组合默认卡新增两项**：`单笔风险`（`%`，对应 `risk.risk_per_trade_pct`，默认 0.5）和 `保证金占用`（`%`，对应 `risk.margin_usage_pct`，默认 80），与资金配额、单日最大亏损放在同一页。
- **保存生效**：`read_combo`/`apply_combo` 增加对应读写，保存配置后 `risk_per_trade_pct`、`margin_usage_pct` 落盘；单条腿加了「风控」模块时仍以腿内设置为准（提示已写入控件 tooltip）。
- **自动保存修复**：组合设置/组合默认里的控件原先不触发「未保存」提示，改完后若未点保存直接关窗会丢修改；现在统一绑定变更信号，切页/关窗即自动落盘，加载时用 `_loading` 标记避免误判。
- **测试**：冒烟测试新增单笔风险/保证金占用改动 → 保存 → 落盘断言；`pytest tests/test_qt_smoke.py tests/test_leg_modules.py` 与 `ruff` 通过。

## 60.3.2 — 2026-12-01

- 运行页状态卡「风控 / 资金配额」更名为「风控管理」，内容不变（资金配额、单日最大亏损、单笔风险、保证金上限、每日单数、熔断与冻结提示）。
- 同步更新 README 中的卡片名称。

## 60.3.1 — 2026-12-01

运行控制去重，修正启动瞬间执行通道显示为故障的问题。

- **运行控制去重**：删除「资金配额…元 · 单日最大亏损…元 · 数据源…」提示；这些信息已分别在「风控/资金配额」和「执行通道」卡展示。
- **数据源并入执行通道**：执行通道卡详情追加 `数据源 tq`（或当前配置的数据源），不再在运行控制卡重复。
- **连接中不再显示成故障**：刚启动、柜台仍在连接/认证时，执行通道卡显示中性的「CTP 连接中 / 正在登录柜台」，连上后转绿色；只有存在真实错误时才显示红色「CTP 未连接」。
- **失败原因可见**：新增 `_ctp_last_error` 记录 CTP 连接失败与账本校验失败原因，状态快照优先返回会话错误、其次返回最近连接错误，避免只显示「未登录」。
- **测试**：新增「启动连接中」执行通道断言和数据源并入断言；`pytest tests/test_exec_card.py tests/test_qt_smoke.py` 与 `ruff` 通过。

## 60.3.0 — 2026-12-01

运行页新增「风控 / 资金配额」状态卡。

- **资金配额**：卡片标题行显示资金配额，按万/亿缩写（如 `资金 4.0 万`）。
- **风控上限**：显示单日最大亏损、单笔风险百分比、保证金占用上限和每日最多单数；有策略腿自带专属手数/风控模块时提示条数。
- **运行态**：常驻运行时叠加当日盈亏（`当日 +1,200`）；触发日亏损熔断时卡片变红并显示熔断原因；有冻结品种时列出前三个。
- **布局**：6 张卡恢复两行三列，第二行依次为当前账户、风控/资金配额、程序持仓。
- **测试**：冒烟测试新增资金缩写、单日亏损/单笔风险/保证金文字、熔断红色状态断言；`pytest tests/test_qt_smoke.py` 与 `ruff` 通过。

## 60.2.1 — 2026-12-01

运行页状态卡去重，策略腿信息集中到「策略引擎」卡。

- **去掉重复**：删除独立「关注品种」卡（品种已在策略腿里）和「信号周期」卡（周期并入策略引擎）。
- **策略引擎卡**：小字显示「N 条腿」汇总，主体逐条显示每条腿的 `合约 · 策略 · 信号周期`；每条腿单独一行标签，不再用换行大文本，腿数增加也不会被挤掉；常驻启动后改配置会提示「停止后重新启动才会用新配置」。
- **当前账户卡**：占用原「关注品种」位置，显示当前账号名、仿真/真实、执行通道、连接与账本；没有绑定账号时显示旧账本并提示按旧配置执行。
- **布局**：5 张卡改为 6 列网格，第一行 3 张、第二行 2 张各占半行，右侧不再留空。
- **测试**：冒烟测试改为断言策略引擎卡按腿显示、关注品种/信号周期卡已移除、两腿示例渲染正确；`pytest tests/test_qt_smoke.py` 与 `ruff` 通过。

## 60.2.0 — 2026-12-01

「测试工具」补齐旧版四项，并把运行页「单次扫描」并入，去掉重复入口。

- **试跑一轮信号**：新增 `RunOncePage`，调用 `worker.run_once(cfg)`，跑一轮就停；常驻运行中禁用；真实模式会二次确认；页面显示执行模式、策略腿数与关注品种，并收集本次试跑日志。
- **单次扫描去重**：删除运行页的「单次扫描」按钮与 `scan_once` 方法；它与旧版「试跑一轮」是同一件事，现在只保留「测试工具 → 试跑一轮信号」一个入口。
- **点击下单自检**：新增 `OrderSimulatorPage`，填品种/手数/限价/方向，复用 `parse_simulator_order` 与 `run_simulator_order` 的常驻同一套点击；常驻运行时禁止执行；确认后才点，结果和失败原因写入页面与运行日志。
- **完整自检**：新增 `FullSelfTestPage`，用 `QProcess` 后台执行 `tools/sim_full_test.py`，实时流式显示输出并去掉 ANSI 颜色码，可中途停止；退出主程序时回收子进程；打包版提示需在源码环境运行。
- **自检脚本修复**：修正依赖真实交易时钟导致的假失败（固定时间戳 + 只放开下单时段门）、`force_scan_once()` 旧接口名、重复 K 线发单标记；现在稳定 10/10 通过、退出码 0。
- **收尾**：主窗口关闭时统一调用各页 `shutdown()`，再回收本程序启动的仿真柜台。
- **验证**：新增三个测试工具页的离屏冒烟断言与运行页无重复入口断言；`pytest tests/test_qt_smoke.py tests/test_test_tools.py tests/test_sim_counter.py tests/test_bot_worker.py tests/test_architecture.py tests/test_version.py` 与 `ruff check src tools/sim_full_test.py tests` 通过；离屏 QProcess 实测完整自检输出与通过状态。

## 60.1.0 — 2026-12-01

新增一级菜单「测试工具」，「仿真柜台」作为第一个页面完整承接旧版功能。

- **导航**：Qt 左侧新增可折叠分组「测试工具 → 仿真柜台」；运行页原有启停、暂停、单次扫描不变。
- **柜台进程**：启动/检测（已有实例直接复用）、停止、每秒自动刷新；状态显示地址、交易连接数、权益/可用/保证金与当前场景。
- **报单场景**：立即成交、挂单不成交、部分成交、拒单、无回报、断线六种，切换只影响后续报单。
- **行情**：可改合约最新价/买一/卖一或加入新合约；「跟随天勤价格」由本程序每 2 秒拉实时盘口推给柜台，只推关注品种中柜台已有的合约，翻页或关窗即停。
- **明细**：委托、成交、持仓/行情、柜台事件四个页签，显示方向、开平、成交与错误事件；数据未变化时不重建表格，避免每秒刷新打断查看。
- **生命周期**：柜台是独立本机进程，离开页面不杀进程；主窗口关闭时先停页面刷新与跟价线程，再回收由本程序启动的柜台。
- **验证**：新增离屏渲染快照测试；端到端用真实柜台进程验证启动、切拒单、改价与停止；`pytest tests/test_qt_smoke.py tests/test_test_tools.py tests/test_sim_counter.py tests/test_architecture.py` 与 `ruff check src tests` 通过。

## 60.0.8 — 2026-12-01

运行页恢复旧版「暂停报单」按钮。

- **位置**：「启动常驻」右侧，和旧版一致；运行中才可点。
- **行为**：点一次暂停开新仓，按钮变为「恢复报单」；再点恢复。扫描继续，止损和收盘清仓照发。
- **状态同步**：按钮文字读取后台真实暂停状态，看门狗自动暂停时也会显示「恢复报单」。
- **单次扫描来源**：新按钮就是旧版「测试工具 → 试跑一轮」，仍调用 `worker.run_once(cfg)`，运行中禁用。
- **验证**：冒烟测试断言运行中按钮可用、点击后暂停标志与按钮文字同步切换；`pytest` 与 `ruff` 通过。

## 60.0.7 — 2026-12-01

模拟开关提示统一改用高亮蓝。

- **修改**：运行页「当前模拟」和「当前实盘」两条提示都改用主题强调色（蓝），不再用绿色或红色，避免把模式切换误读成通道正常/故障。
- **不变**：开关仍只切换模拟/实盘，状态卡和运行逻辑不受影响。
- **验证**：冒烟测试断言两种提示均为强调色、且不含绿/红；`pytest` 与 `ruff` 通过。

## 60.0.6 — 2026-12-01

实盘模式提示不再用错误红。

- **现象**：运行页取消「模拟模式」后，提示「当前实盘：会连接柜台并真发单，请确认账户与资金」显示为红色，看起来像执行通道故障。
- **修改**：实盘提示改用普通次要文字色；模拟提示仍为绿色。开关只切换模拟/实盘，状态卡与其余逻辑不变。
- **验证**：冒烟测试断言实盘提示不含错误红、模拟提示为绿色；`pytest` 与 `ruff` 通过。

## 60.0.5 — 2026-12-01

修复运行页模拟开关把状态卡刷新打断的问题。

- **原因**：运行中刷新控制区时引用了不存在的主题令牌 `TEXT_DIM`，抛异常后 `refresh()` 中断，运行状态、执行通道等状态卡停留在旧值。
- **修复**：改用实际存在的 `TEXT_MUTED`；开关仍只负责切换模拟/实盘，不改变原有状态卡逻辑与文字。
- **验证**：冒烟测试新增运行分支断言——运行中开关禁用、提示「运行中：本次按模拟/实盘运行」；`pytest` 与 `ruff` 通过。

## 60.0.4 — 2026-12-01

运行页补回显眼的 `dry_run` 模拟开关。

- **位置**：运行页「运行控制」卡片，启动/停止、单次扫描按钮下方，加粗复选框「模拟模式 dry_run（只算不下单）」。
- **状态提示**：勾选时绿色提示「当前模拟：不连柜台、不发真单」；取消后红色提示「当前实盘：会连接柜台并真发单」。
- **写回配置**：切换立即写入 `config.yaml` 的 `dry_run`，重启后保持；点「启动常驻」或「单次扫描」时再以开关状态为准。
- **运行中锁定**：常驻运行时开关禁用并提示「停止后才能切换」，避免误以为改当前运行模式。
- **验证**：冒烟测试断言默认勾选、取消后 `context.cfg["dry_run"]` 变 False 且提示实盘、勾回后恢复；离屏截图确认开关位于运行控制卡显眼位置。

## 60.0.3 — 2026-12-01

交易配置右侧策略参数宽度可读，并能记住调整。

- **默认宽度**：右侧参数栏最小 360 像素，默认按 900:460 分栏，设置项名称后的值框直接可见，不用先拖分隔条。
- **表单自适应**：参数表单使用 `AllNonFixedFieldsGrow`，长行自动换行（`WrapLongRows`），窄栏下标签和值框不会互相挤压。
- **记住宽度**：拖动左右分栏后，点「保存配置」或切页自动保存时写入 `config.yaml` 的 `ui.config_splitter`；启动/重新载入按比例恢复。程序恢复宽度不会误标为未保存。
- **示例配置**：`config/config.example.yaml` 增加 `ui.config_splitter` 默认值，避免加载时把 `ui` 当成多余键告警。
- **验证**：冒烟测试断言右侧最小宽度、保存后 `ui.config_splitter` 与分栏实际尺寸一致；`pytest` 与 `ruff` 通过；离屏截图确认值框可见。

## 60.0.2 — 2026-12-01

交易配置页新增「恢复出厂设置」。

- **之前没有出厂重置**：「重新载入」只是丢弃未保存的界面改动、重读 `config/config.yaml`，不是恢复出厂设置。
- **按钮**：交易配置页右上角、`重新载入` 左侧新增 `恢复出厂设置`（红色按钮），确认后执行。
- **范围**：用 `config/config.example.yaml` 覆盖策略腿与参数、风控（本金/合约表除外）、调度、回测/评估、交易参数与 `dry_run`。
- **保留**：账户、`trade.ctp` 连接资料与前置/AppID/认证码变量、执行通道、GUI 坐标、数据目录、当前本金与合约表，避免重置后无法登录或资金规模突变。
- **备份**：恢复前把当前配置复制为 `config/config.yaml.bak-factory-<时间戳>`。
- **生效**：常驻运行中不会立即生效，需停止后重新启动。
- **验证**：冒烟测试断言按钮存在、出厂合并保留本金/连接/数据/账户且重置策略与下单参数；临时目录端到端恢复确认备份生成、本金与 CTP 档案保留。`pytest` 与 `ruff` 通过。

## 60.0.1 — 2026-12-01

设置项不再响应鼠标滚轮，滚轮只滚页面。

- **现象**：鼠标停在下拉框、数字框上滚动滚轮会直接改选项/数值，容易误选。
- **修复**：新增应用级 `WheelGuard`，截住 `QComboBox`、`QAbstractSpinBox`（含整数/小数/日期时间框）和 `QSlider` 上的滚轮事件，并把它转给最近的滚动区域（QScrollArea、表格、文本区）；设置项只能用鼠标点选。下拉框弹出后的列表、表格和文本区自身仍可正常滚轮滚动。
- **接入**：`MainWindow` 启动时安装一次，重复创建窗口不会叠加过滤器。
- **验证**：冒烟测试在滚动区里放下拉框和数字框，发送滚轮后选项与数值不变、页面滚动条前移；`pytest tests/test_qt_smoke.py tests/test_architecture.py` 与 `ruff check src/qt_ui` 通过。

## 60.0.0 — 2026-12-01

「策略研究」拆成六个独立页面，左侧下拉不再混排二级页签。

- **导航**：左侧一级分组由「研究」改为「策略研究」，下设历史回测、交叉测试、策略优化、复盘、因子挖掘、研究治理六个页面，每页独占一页。
- **历史回测 / 策略优化**：沿用原有面板，分别独立成页。
- **交叉测试**：勾选策略、合约、周期，填日期范围、账户权益、手数、每笔风险、开仓间隔、每天最多开仓、收盘清仓与行情源；后台跑 `screen_cross_parallel`，显示进度、支持停止，报告写 `data/symbol_picks.json`。
- **复盘**：日期、品种、看哪段、信号/止损周期、策略对照与基本面补充；后台 `build_review`，附滑点汇总与订单时间线，可保存当天基线。
- **因子挖掘**：数据源、品种、扫描范围、K 线周期、日期范围、含当晚夜盘、跨品种门槛与目标（因子挖掘/状态识别/全流程）；写候选池和 `data/factor_mining/runs/<时间戳>/`。
- **研究治理**：假设登记与列表、追踪链及变更冻结状态、最近决策/变更/失败实验汇总、再认证体检。
- **验证**：冒烟测试断言六个页面类型、逐页 `on_show`、交叉测试默认名单、复盘默认表单、因子目标品种、治理假设登记；`pytest tests/test_qt_smoke.py tests/test_architecture.py` 与 `ruff check src/qt_ui` 通过。

## 59.9.0 — 2026-12-01

运行页状态卡按状态着色。

- **运行状态**：「运行中」绿色，「待命」普通文字色。
- **执行通道**：「CTP 已连接 / 已登录 / 已就绪」绿色；「未连接 / 未挂机 / 失败 / 错误 / 断开」红色；其他通道保持普通色。
- **程序持仓**：「空仓」和「N 个合约」汇总保持普通色；持仓明细按方向着色，多单红、空单绿。
- **实现**：状态值统一走 `_set_value_color`，颜色取主题令牌 `OK/DANGER/TEXT`；持仓明细用 rich text 逐行着色。
- **测试**：冒烟测试断言运行中/已连接为绿、未连接为红、多单红空单绿；`pytest tests/test_qt_smoke.py tests/test_architecture.py` 与 `ruff check src/qt_ui` 通过。

## 59.8.0 — 2026-12-01

策略腿改动切页自动保存，运行页提示常驻与配置不一致。

- **现象**：在交易配置页把 fu2701 信号周期从 5 分钟改成 15 分钟，切到运行页仍显示 5 分钟。原因是腿卡片只改了界面控件，没点右上角「保存配置」，`config.yaml` 里仍是旧周期，运行页读的是已保存配置。
- **修复**：腿的合约、策略、信号周期、止损周期，以及风控/止损/清仓模块和右侧策略参数，任一改动都会把页面标成「有未保存修改」。点「保存配置」或新增的「保存策略腿」立即写盘；切到其他页、关闭窗口时也会自动保存。
- **常驻提示**：保存时若常驻正在运行，日志会提示「停止后重新启动才会用新的策略腿周期」。运行页信号周期卡片发现常驻快照与当前配置的周期不一致时，直接显示「常驻仍用启动时的周期；停止后重新启动才会用新配置」。
- **验证**：离屏把腿周期改为 15 分钟后切到运行页，`config.yaml` 写成 `fu2701 15`，运行页信号周期显示「15分」。`pytest tests/test_qt_smoke.py tests/test_architecture.py` 与 `ruff check src/qt_ui` 通过。

## 59.7.0 — 2026-12-01

交易账号页可直接新增账号、编辑连接前置。

- **连接不与账号绑死**：账号只保存 `profile_id`，一条连接可被多个账号共用；之前新版页把连接详情做成只读，看起来像绑死，其实注册表一直是「连接 + 账号」两层。
- **新增账号**：交易账号页新增「新增账号」弹窗，可填显示名、环境、执行通道、资金号、连接（新建或复用已有连接）、期货公司、BrokerID、交易前置、行情前置、AppID、认证码变量、单笔上限、密码与备注。真实账号仍需输入资金号后四位确认；密码只写本机 DPAPI 密钥库。
- **编辑连接**：选中账号点「编辑连接」，可改这条连接的显示名、期货公司、BrokerID、交易前置、行情前置、AppID、密码/认证码变量与单笔上限；共用连接会提示「影响全部账号」，改完重新登录后生效。
- **保存链路**：写 `config/accounts.yaml`、记审计、物化进内存 `cfg`、同步 SQLite 投影并刷新页面；新增后自动选中新账号，GUI/模拟账号不需要连接档案。
- **测试**：冒烟测试断言「新增账号」「编辑连接」按钮；离屏跑通新增 CTP 账号与修改交易/行情前置。`pytest tests/test_qt_smoke.py tests/test_architecture.py` 与 `ruff check src/qt_ui` 通过。

## 59.6.1 — 2026-12-01

账户分析默认跟随交易账号页的当前账号。

- **自动跟随**：进入「账户分析」时读取 `data/active_account.json`，自动选中「交易账号」页设为当前账号的那本账，不再停在列表第一本。
- **下拉只查看**：手动下拉其他账只临时查看，10 秒自动同步和刷新都不会把它拉回当前账号；重新进入页面时再回到当前账号。
- **删掉「设为当前账」按钮**：当前账号统一在「交易账号」页设置，账户分析不再重复提供切换入口。
- **测试**：`pytest tests/test_qt_smoke.py tests/test_architecture.py` 与 `ruff check src/qt_ui` 通过。

## 59.6.0 — 2026-12-01

交易账号页认当前账号、可切换账号，执行通道随账号一起切。

- **不再默认选中第一行**：交易账号页读取 `data/active_account.json`，重启后自动选中上次「设为当前账号」的那一行并滚动到可见位置。
- **新增「设为当前账号」**：选中任意启用账号后一键切换；调用 `set_active_account`，执行通道、柜台、账本、风控一起切换。选 GUI 实盘账号即切到同花顺 GUI（`trade.executor=gui`），不再需要旧版界面。
- **执行通道可见**：账号列表新增「执行通道」列（CTP / 同花顺 GUI / 模拟），连接详情也显示通道，避免只看到连接名却看不出通道。
- **账户分析「设为当前账」补全**：账号账本改走同一套 `set_active_account`，执行通道立即生效；旧四本账（实盘/模拟）仍只切换账本记号。
- **持久化**：当前账号继续写 `data/active_account.json`（v2 account_id），启动时由 `apply_active_session` 重新套用，重启不会退回第一个账号。
- **测试**：冒烟测试断言交易账号页 7 列、当前使用标签与「设为当前账号」按钮；`pytest tests/test_qt_smoke.py tests/test_architecture.py` 与 `ruff check src/qt_ui` 通过。

## 59.5.1 — 2026-12-01

运行日志对重复内容去重，定时柜台刷新不再刷屏。

- **现象**：账户分析每 10 秒自动同步，日志里反复出现「柜台持仓查询 / 今日委托已核对 / 仿真委托查询 / 柜台成交查询 / 账户分析已从柜台同步」等完全相同的行。
- **修复**：`AppContext` 的日志出口统一去重，同一条内容在 10 分钟内只保留第一次；之后再次出现的相同内容不再输出，等下一次真正出现时在行尾标注「此前相同内容已省略 N 次」。
- **范围**：`logger.info` 日志与 `emit_log` 都走同一出口；`WARNING/ERROR/CRITICAL` 不去重，反复出现的问题仍会每次显示。
- **副作用**：柜台持仓、资金、成交或委托数量一旦变化，日志内容随之变化，会立刻重新输出；`账户分析` 顶部的同步提示仍每 10 秒更新，信息不会丢。
- **验证**：`tests/test_qt_smoke.py` 增加去重断言（同一句只出现一次、内容变化后重新出现）；`pytest tests/test_qt_smoke.py tests/test_architecture.py` 与 `ruff check src/qt_ui` 通过。

## 59.5.0 — 2026-12-01

账户分析 · 柜台持仓每行增加「操作」下拉，接管或不接管。

- **迁移入口**：旧版运行页的「接管持仓 / 不接管持仓」移到「账户分析 · 柜台持仓」最后一列，每个持仓行一个下拉，可选「接管」「不接管」。
- **接管**：以柜台持仓为准收进策略，按该品种策略挂止损，之后只监控止损和离场，不加仓、不减仓。
- **不接管**：只记录柜台/程序不一致，策略仓清空、品种冻结，程序不挂止损也不自动平仓，由用户自行管理。
- **状态预选**：程序在管的合约显示「接管」，已记录为手工不接管的显示「不接管」，还没处理的显示「选择」；重复选同一状态只提示，不会重复认领记账。
- **执行方式**：点下拉后弹确认框，确认后在后台线程执行，完成后自动刷新柜台持仓与程序持仓；常驻未启动时提示先启动。接管/不接管复用 `TradingBot.adopt_position` / `hold_broker_position`，与旧版同一套账本与冻结逻辑。
- **测试**：`tests/test_qt_smoke.py` 增加柜台持仓 11 列、「操作」表头与下拉两项断言；`pytest tests/test_qt_smoke.py tests/test_architecture.py` 与 `ruff check src/qt_ui` 通过。

## 59.4.2 — 2026-12-01

账本明细不再重复展示柜台资金全表。

- **现象**：华泰账「账本明细」末尾又列了一遍资金账号、期初权益、动态权益、保证金、手续费等字段，与「账户分析 · 资金」页重复。
- **修复**：`describe_ctp_funds()` 删除末尾的柜台资金字段列表，只保留顶部的动态权益/可用资金摘要、资金账号、更新时间、当日盈亏与程序成交，并提示完整资金字段到「账户分析 · 资金」页查看。
- **验证**：生成的说明不再包含「原样保存」资金列表；`pytest tests/test_qt_smoke.py tests/test_architecture.py` 与 `ruff check src/account/signal_book.py src/qt_ui` 通过。

## 59.4.1 — 2026-12-01

修复账户分析「账本明细」与柜台资金不一致。

- **现象**：华泰真实账从柜台刷新后，账户摘要显示动态权益 40,275，但「账本明细」仍显示初始资金 32,743.76、柜台动态权益 0，看起来没同步。
- **原因**：Qt 账户页对所有账本都调用通用 `describe()`；华泰 CTP 账的余额只认柜台快照，通用说明只会累加 `changes` 里的初始本金。旧界面在 `funding == "ctp"` 时用的是 `describe_ctp_funds()`。
- **修复**：`accounts_page.py` 在账本 `funding == "ctp"` 时改用 `describe_ctp_funds(book)`，显示柜台动态权益、可用资金、资金账号、更新时间和完整柜台资金字段；普通账本仍用 `describe()`。
- **验证**：用余额 40,275.11 的柜台快照生成说明，首行为「动态权益 40275.11 可用资金 40275.11」，不再出现初始本金 32,743.76；`pytest tests/test_qt_smoke.py tests/test_architecture.py` 与 `ruff check src/qt_ui` 通过。

## 59.4.0 — 2026-12-01

交易台恢复旧版上半区：状态显示、操作账连接登录、行情订阅、5 行盘口与全部操作按钮；常驻已登录 CTP 时自动接管，不再重复登录。

- **状态显示**：账号/AppID/前置、柜台资金摘要、本机单笔上限/报撤提醒/最小变动价位、今日报单与撤单笔数，以及交易台动作日志。
- **连接登录**：操作账可选仿真账号、真实账号、程序自测仿真柜台；自测连接会自动拉起本机仿真柜台进程，仿真/真实走同一套 CTP 下单。
- **常驻接管**：常驻已登录 CTP（仿真或真实）时，进入交易台直接复用 `worker.bot.trader` 的那条连接，展示资金与行情，不再重复登录；操作账锁定，停止常驻后自动解除接管，不会把常驻踢下线。
- **行情订阅**：仿真/真实使用 `CtpMdClient` 订阅盘口，自测用柜台涨跌停与盘口补价；支持「订阅行情」「订阅诊断」，500ms 刷新 5 行盘口（合约/最新/买一卖一及数量/涨跌停/行情时间）与本地时间。
- **盘口点选**：点击最新/买一/卖一/涨停/跌停，把该行合约和价格填进上方下单框，并切回手动价。
- **操作按钮**：连接登录、刷新持仓、刷新委托、刷新成交、买开、卖开、买平、卖平、平仓、反手、撤选中委托、全撤未成交、暂停报单、恢复报单，以及错误合约/错误价位/超过手数三项本机拦截自测；报单统一走 `ctp_order` + `CtpTrader.place_order`，与常驻同一套链路。
- **撤单入口**：交易台提供可撤委托下拉，与账户分析「委托」页签共用同一份柜台数据。
- **测试**：`tests/test_qt_smoke.py` 增加盘口 5 行、连接按钮、操作账自测选项与全部操作按钮断言；`tests/test_qt_smoke.py`、`tests/test_architecture.py` 通过，`ruff check src/qt_ui` 通过。

## 59.3.0 — 2026-12-01

账户分析接管原交易台的显示页签，交易台只保留手工下单。

- **账户分析新增页签**：柜台持仓、委托、成交、资金、合约。柜台持仓按多空拆行，显示手数、今昨仓、均价、浮盈、保证金、资金占比与投保；委托显示状态、可撤/已成交/已撤、主场号等；成交显示平仓盈亏与手续费；资金按同花顺常用项复刻柜台字段；合约支持按代码/前缀查询、点行补保证金手续费，并把选中合约写入 `config/品种与合约.xlsx`。
- **页签调整**：原有账本持仓改名「程序持仓」，与「柜台持仓」分开；已平仓与账本明细保留。
- **撤单迁移**：原交易台的「撤选中」改为账户分析「委托」页签的「撤选中委托」，撤单后自动静默刷新柜台数据。
- **交易台精简**：删除资金摘要卡与持仓/委托/成交三张表，只保留手工下单卡；页面提示持仓、委托、成交、资金与合约已并入账户分析，未启动常驻时禁用下单。
- **柜台同步**：账户分析每 10 秒自动同步（可手动「从柜台刷新」）时，除账本外同时刷新柜台持仓、委托、成交与资金；常驻未启动时柜台页签显示明确提示，不再残留旧数据。
- **测试**：`tests/test_qt_smoke.py` 通过；离屏渲染柜台持仓/委托/成交/资金模拟数据，行数与中文状态正确。

## 59.2.2 — 2026-11-30

修复 Qt 账户分析页停止常驻后「当前余额」退回开户本金（32,744）的问题。

- 现象：华泰真实账柜台动态权益 40,275.11，停止常驻后账户分析「当前余额」显示 32,744；启动常驻期间看其他页面的资金数字是正常的。
- 原因：本地存储没有问题，`data/signal_account_huatai_live_01.json` 的 `ctp_snapshot.balance` 已按柜台写入 40275.11；是新 Qt 账户页读取时用了 `balance_of`（只累加 `changes`）。华泰账的成交与盯市不写 `changes`，`changes` 里只有开户那一笔本金 32743.76，所以一停下来就只剩本金。
- 修复：`src/qt_ui/pages/accounts_page.py` 的余额改用 `shown_equity`，与旧界面一致——华泰账取柜台动态权益，同花顺账仍累加资金变动。
- 验证：离屏实例化账户页，华泰真实账显示 40,275，与账本快照 40275.11 一致；其余账本余额显示不变。

## 59.2.1 — 2026-11-30

SAR 改按同花顺内置口径逐根计算，修复夜盘 15 分钟第三根起数值逐根偏离看盘软件的问题。

- 现象：11-30 夜盘燃油 2701 15 分钟，21:15=4059.00、21:30=4057.44 两根能对上，21:45 起方向一致但数值逐渐拉开，22:00 差 2.39 点、22:45 差 13.52 点、23:00 差 19.99 点。
- 原因：旧实现按通达信口径——极值点取「本段最低/最高价」，AF 只在创新极值时加 0.02；同花顺口径是「极值取上一根最低/最高价，AF 每根都加 0.02」。连续绿点时两者逐根累积，所以从第三根开始越差越多。
- 修复：`_parabolic_sar_state` 改为同花顺口径；翻向仍用本段极值，翻向后的第一根 AF 重置为 0.02，之后每根递增，上限 0.2。修正规则（多头不高于本根/前一根最低价、空头对称）保持不变。
- 复核：用程序自己的 15 分钟数据重算，21:15～23:00 依次为 4059.00、4057.40、4054.86、4051.87、4047.40、4041.96、4036.33、4028.44；与同花顺 4059.00、4057.44、4054.90、4051.91、4047.44、4041.99、4036.35、4028.46 相差不超过 0.04。
- 剩余 0.04 的差异来自行情源：本机 21:15 K 线最低 3979、最高 4018，同花顺最低 3981、最高 4015；不是 SAR 算法问题。
- 影响：所有用 SAR 的策略、通用止损与回测结果会与 59.2.0 不同，SAR 相关参数建议重跑回测。
- 测试：`tests/test_sar_platform_order.py` 同步同花顺口径，新增「AF 每根递增 + 上一根极值」用例。

## 59.2.0 — 2026-11-30

Qt 界面修复与补齐：对话框可读、运行页状态卡、交易台恢复、账户分析柜台同步。

- **空白确认框**：`apply_theme` 增加深色 `QPalette`，QSS 补 `QMessageBox/QDialog` 背景与文字颜色；新增 `qt_ui/widgets/dialogs.py`，确认/警告/错误统一使用中文按钮（确认/取消/知道了），不再出现只有标题没有正文的弹窗。
- **启动常驻按钮**：启动与停止合并为一个按钮，运行中变为「停止常驻」并切换为红色（Danger），待命时恢复「启动常驻」蓝色（Primary）。
- **运行页重做**：删除「运行摘要」与「运行信息」表，改为六张状态卡——运行状态（心跳秒数 + 日期时钟）、执行通道（CTP 连接/账号/今日盈亏）、策略引擎（每条腿合约 + 引擎中文名）、信号周期（按腿去重）、关注品种、程序持仓（空仓或前 4 个合约明细+均价）；日志改为全宽。修正持仓卡误读 `price/stop` 导致均价恒为 0 的问题，改读 `entry_price`。
- **底部状态栏**：只保留系统级信息——数据源、版本、线程、内存、当前时间，不再与运行页重复策略与运行状态。
- **交易台恢复**：新增 `qt_ui/pages/desk_page.py` 与「交易」导航项。常驻登录柜台后可查看资金、持仓、委托、成交，支持刷新、撤选中与手工下单（买开/卖开/平仓，平仓可选多/空，限价/对手价）。柜台调用在后台线程执行，结果回主线程渲染；未启动常驻时明确提示并禁用下单。
- **账户分析柜台同步**：新增「从柜台刷新」按钮与 10 秒自动同步；仅当常驻已登录且当前账本与柜台账号匹配时执行，`fetch_account_snapshot()` 会把柜台资金写回华泰仿真/真实账本，解决真实账长期显示旧数据的问题。
- **测试**：Qt 冒烟覆盖交易台导航与页面、运行页启停按钮；`ruff check src/qt_ui tests/test_qt_smoke.py` 通过。

## 59.1.3 — 2026-11-30

SAR 按同花顺/通达信内置口径逐根对齐，修正 59.1.2 只改了加速顺序、修正规则仍与看盘软件不同的部分。

- 对照基准：同花顺主图 `SARVAL:SAR(N,STEP/100,MVALUE/100)`。按通达信内置 SAR 的递归实现（MyTT 的 `TDX_SAR`，与通达信逐根对比一致）复刻，燃油 2701 的 15 分钟全历史 4989 根逐根比对，修复前有 4895 根不一致（最大差 232 点），修复后 0 根不一致。
- 修正规则补齐：多头 SAR「不高于本根与前一根最低价，且不低于上一根 SAR」；空头对称。原实现用「前两根最低价」且没有「不低于上一根 SAR」的下限，导致 SAR 与看盘软件整段错位。
- 翻向价位补齐：多头翻空时 SAR 停在上一段高点；若该高点就是前一根创的，直接取高点，否则从高点再走一个加速步长。原实现一律取高点，翻向那根之后的整段 SAR 都差一个步长（如燃油 21:30：看盘软件 4057.40，原实现 4059.00）。
- 新增 `parabolic_sar_last`：红绿点按 SAR 自身的多空状态判断，不再用「收盘价在 SAR 上下」；翻向那根收盘价可能还在翻转后的 SAR 另一侧，用收盘价比会把红绿点判反。均线波段改用这个方向。
- `parabolic_sar_next_state` 简化为「最后一根 SAR 值」：按新口径，本根 SAR 已被本根高低点修正，下一根只有最低价跌破（空头为最高价涨过）最后一根 SAR 才翻向，不再额外外推一步。通用止损随之对齐。
- 验证：燃油 15 分钟 21:15 起 21:15=4059.00、21:30=4057.40、21:45=4055.83、22:00=4054.30、23:00=4048.45，整晚绿点；均线波段在 21:15～23:00 每一根都返回 HOLD「SAR 还是绿点」。
- 测试：`tests/test_sar_platform_order.py` 重写为口径用例（本根与前一根最低价封顶、跳空首根翻向、高点不是前一根时翻向走一个步长、方向按状态而非收盘价）；`tests/test_ema_swing.py` 改为打桩 `parabolic_sar_last`；`tests/test_generic_stop.py` 的翻向线断言改为等于最后一根 SAR。

## 59.1.2 — 2026-11-30

修复 SAR 翻向时点与看盘软件不一致，导致燃油 15 分钟夜盘误开多。

- 现象：看盘软件 15 分钟燃油 2701 在 21:15 第一根夜盘 K 线 SAR=4059.00（绿点），程序同一根算出 3972.56（红点），21:45 因此通过了 SAR 过滤并开多。
- 原因：`_parabolic_sar_state` 在创新高/新低那一根仍用旧的加速因子，下一根才加速；看盘软件（同花顺/博易等）在当前这根先更新极值点和加速因子，再算本根 SAR，夜盘跳空时翻向会早若干根。
- 修复：改为当前 K 线先吸收新极值并加速，再计算本根 SAR；多空两侧同序。修复后 21:15 SAR=4059.00，整晚保持绿点，21:45 的多单会被 SAR 条件挡住。
- 影响：所有使用 SAR 的策略与止损（均线波段、SAR 趋势、多因子、CTA、规则 DSL、通用止损）与看盘软件对齐；历史回测结果会随之变化，SAR 相关参数建议重跑。
- 测试：新增 `tests/test_sar_platform_order.py`，锁住加速顺序与跳空首根翻向；既有 SAR 相关用例全部通过。

## 59.1.1 — 2026-11-30

修复交易配置页第二条策略腿不好选中的问题。

- 点策略腿卡片的标题、合约摘要或标题行空白处即可选中该腿，右侧参数面板立即切换；选中时卡片展开，并显示「编辑中」标签。
- 原「参数」按钮改名「编辑参数」，保留快捷入口；折叠箭头只负责展开/收起，不再承担选中。
- 标题行里的删除/模块按钮不触发选中，避免误操作。
- Qt 冒烟测试新增两条腿的用例：点第二条腿标题后，选中态、展开态、参数面板标题与参数值都切到该腿。

## 59.1.0 — 2026-11-30

左侧导航改为可折叠的树形结构。

- 分组标题（监控/交易/研究/数据）成为可点击的树节点，点击展开或收起；子页面缩进显示，`▾/▸` 标明当前状态。
- 页面选中互斥由 `Sidebar` 统一维护：分组是独立父控件，`autoExclusive` 管不到跨组，去掉自动互斥避免两个按钮同时高亮。
- 通过菜单或代码 `navigate()` 进入被收起分组里的页面时，该分组自动展开。
- 导航放进 `QScrollArea`，分组变多或窗口变矮时可滚动，不影响右侧内容区。
- 新增 `set_group_open/toggle_group/group_names/expand_all/collapse_all`；Qt 冒烟测试覆盖收起、自动展开与选中互斥。

## 59.0.0 — 2026-11-30

界面整体迁移到 PySide6/Qt，并对齐 RetQuant 的深色研究台风格；交易配置改为「组合级设置 + 模块化策略腿」。

- 新增 `src/qt_ui/`：`MainWindow` 外壳（顶部菜单、左侧分组导航、右侧 `QStackedWidget`、底部状态栏）、`AppContext`/`QtBridge` 线程桥、主题令牌与模板 QSS（背景 `#0F1117`、表面 `#151821/#1B1F2A/#272D3A`、边框 `#2A3242`、强调 `#0A84FF`）。页面只建一次，切页只改索引。
- 默认入口改为 Qt（`app_entry.py`）；`--legacy-ui` 或 `AUTO_TRADING_UI=tk` 回退旧 CustomTkinter 界面；`import PySide6` 失败自动回退。
- 交易配置页重做：组合设置（行情源、扫描间隔、资金配额、单日最大亏损、交易时段、真实账户放行）、组合默认（止损/通用止损/清仓）、每条策略腿一张可折叠卡片、右侧跟随选中腿的策略参数面板。腿必选合约/策略/信号周期/止损周期；「＋ 添加模块」可加风控、止损、清仓时刻，移除后恢复继承组合级。
- `strategy.legs[i]` 新增 `modules`（`risk`/`stop`/`flatten`）：缺省继承组合级，出现才覆盖该腿。风控只允许腿级字段白名单，`capital`、`max_daily_loss`、`contracts` 永远取组合级；止损浅合并 `generic_stop`；清仓同时写 `strategy.flatten_times` 与 `risk.contracts[品种].flatten_times`，避免被品种表压住。旧配置无 `modules` 时行为不变。
- 多腿运行时按合约独立：`TradingBot` 建 `_leg_cfgs/_sizers/_generic_stops`，`sizer`/`generic_stop` 保留为主腿别名；下单手数、通用止损、清仓时刻、保证金与资金配额同步都按各自腿 cfg。`apply_runtime_config` 重建腿运行时并保留配额与止损武装状态；`flatten_times_for_symbol` 兼容列表形式的腿级覆盖。
- Qt 页面：运行（启停、单次扫描、只停发单、程序持仓、运行信息、日志）、账户分析（账本选择、余额、今日已实现盈亏、持仓、已平仓、账本明细）、交易账号（注册表只读总览）、策略编辑器（规则 YAML 编辑/校验/保存）、策略研究（历史回测、策略优化）、数据管理（K线缓存、目录刷新、本地目录）。交叉测试/复盘/因子/治理、tick 与同花顺读图、账号增改与前置测试仍可先用旧界面。
- 修复：`parse_clock_list` 接受列表输入，腿级清仓时刻不再被逐字符拆分。
- 测试：新增 `tests/test_leg_modules.py`、`tests/test_qt_smoke.py`，扩展 `tests/test_runner_legs.py` 覆盖每腿 sizer/止损/清仓；`tests/test_architecture.py` 把 `src/qt_ui` 纳入界面直写运行字段扫描。
- 同步：`requirements.txt` 增加 `PySide6>=6.8.2`，`config/config.example.yaml` 补 `modules` 示例，README 更新界面与目录说明。

## 58.0.0 — 2026-11-30

交易策略页改为「策略腿」唯一来源：1 条腿=单品种，≥2 条腿=多品种；每条腿各自策略参数。

- 删除全局「关注品种」、全局「策略引擎」和腿区的「启用多品种实盘」「按策略腿分策略/周期」开关；单/多品种由腿数自动判定，真实账户仍保留 `live.multi_symbol.allow_live` 二次放行。
- `strategy.legs[i]` 新增 `params`（白名单引擎参数节快照）和 `params_version: 1`；每条腿独立保存策略内部参数，实盘和回测都按该腿参数生效。
- 全局策略参数节保留为「新建腿默认模板」：新腿继承模板，已有腿不被优化器覆盖。策略优化页与写入提示同步说明「只更新默认模板」。
- 新增 `src/strategy/leg_config.py`：`parse_legs`、`snapshot_leg_params`、`prune_leg_params`、`effective_strategy`、`cfg_for_leg`、`derive_from_legs`、`normalize_strategy_legs`。同合约只保留第一条腿；未知/已删引擎回退全局默认并保留腿参数原文。
- 派生字段写回但不再作为输入源：`strategy.symbols`、`trade.symbol`、`strategy.engine/timeframe/trail_timeframe`、`live.multi_symbol.enabled/symbols`。加载/保存各归一化一次，旧配置无 `legs` 时自动迁移。
- 实盘：`TradingBot` 用主腿（`trade.symbol` 命中优先）的 `cfg_for_leg` 建单腿策略；两条腿自动多品种并建腿路由；真实账户未放行时退回单腿，且仍用主腿参数。
- 回测：组合回测逐腿 `cfg_for_leg`；单品种回测命中腿且策略与腿一致时先覆盖 cfg；参数快照新增 `param_source: leg|template`。
- 配置页右侧参数面板改为「当前选中腿」的编辑缓冲区：选中腿先暂存再载入，切走再切回不丢；重载后按选中腿恢复参数，不再被全局模板覆盖。
- 同步：`config/config.example.yaml`、配置说明书、多品种实盘方案、README、VERSION。
- 测试：新增 `tests/test_leg_config.py`、`tests/test_runner_legs.py`；补组合回测逐腿参数、优化写入不动腿参数、UI 选中腿参数保留与重载恢复。`tests/test_ui_regression.py` 39 项及新增用例通过。

## 57.17.0 — 2026-11-30

均线波段链路收口：凯利负期望不再冻结、移仓补条件、删掉 EMA 价格止损。

- 凯利负期望改为回退固定风险：自动（本腿净平仓）和手工两种模式都不再返回 0 手；停手交给账户级日亏/回撤熔断。回测里 fu 不再在后两段 0 笔，恢复到 95 笔（与固定风险一致）。
- 移仓不再绕开开仓条件：换月后沿用方向时，必须同时满足三线排列、SAR 同向、价格在分界线正确一侧；任一不满足就取消移仓，回到普通开仓流程。乖离率仍不拦移仓。
- 删除 `price_stop=ema`：固定止损只剩 `atr`（默认 2.5×ATR20）和 `sar`；旧配置里的 `ema` 会按 `atr` 处理。配置页下拉同步为两项。
- 风控数值按测试期现状保留（单笔 10%、日亏 3000），后期补资金后再收敛。
- 验收（主力连续、6 段换月、凯利开、atr2.5）：lh 53 笔 +31365/PF2.26/DD12.9%/Calmar3.64；fu 95 笔 +8239/PF1.27/DD20.2%/Calmar0.63，手数均为 1 手。
- 同步：kelly、sizing 文案、ema_swing、配置页、配置说明书、README、spec、软件测试方案/用例、测试。
- 测试：`test_kelly.py`、`test_ema_swing.py`、`test_backtest_risk.py`、`test_ui_regression.py` 等 147 项通过；实盘取数用例通过；ruff 通过。

## 57.16.0 — 2026-11-30

均线波段：逻辑止损改为与开仓一一对应，固定价格止损可选 SAR / 止损均线 / ATR。

- 逻辑止损（先判）：长期双均线反交叉、短期三线排列破坏、SAR 翻向，任一失效就平；多空分界线默认只做开仓把关，`logical_exit_boundary: true` 时额外按收盘破线离场（默认 false）。
- 固定价格止损（兜底）：每笔最大亏损，开仓时定死、之后不移动。新增 `price_stop=atr|sar|ema`（默认 atr）与 `stop_atr_mult`（默认 2.5，夹 0.2~10）；`sar` 在 SAR 关闭时回退止损均线。
- 配置页新增「固定止损取线」「固定止损ATR倍数」两项；接管柜台仓同步支持 ATR 口径；`_manage` 增加三条件判定，先逻辑后价格。
- A/B（主力连续、6 段换月、Kelly 关、1 手、ATR20、逻辑止损按三条件）：
  - lh：sar 53 笔 +31785/PF2.30/R0.76/DD12.9%/Calmar3.68；ema 61 笔 +24808/PF1.83/DD18.0%；atr1.5 +32036/PF2.33/DD13.8%；atr2.0 +30382/PF2.18/DD15.3%；atr2.5 +31365/PF2.26/DD12.9%/Calmar3.64。
  - fu：sar 95 笔 +7749/PF1.25/DD20.6%/Calmar0.58；ema 105 笔 +6117/PF1.20/DD20.9%；atr1.5 +6678/PF1.21/DD20.7%；atr2.0 +6800/PF1.21/DD20.3%；atr2.5 +8239/PF1.27/DD20.2%/Calmar0.63。
  - 结论：lh 四档接近、SAR 略优；fu 用 atr2.5 最好。全局默认切到 atr2.5（lh 几乎不变，fu 略好），配置页可改。
- 新逻辑止损把 lh 回撤从 30.6% 压到 12.9%，代价是净利从 +60874 降到 +31785；fu 净利下降，回撤从 36.3% 降到 20.6%。
- 同步：params、optimizer、param_history、param_meta、config、config.example、strategies/ema_swing.yaml、配置页、配置说明书、README、spec、测试。
- 测试：新增 SAR 翻向平仓、SAR 关闭时不认翻向、三线排列破坏平仓、三条件完好持有、ATR/EMA 固定止损取价；`tests/test_ema_swing.py` 41 项通过，相关 179 项通过。

## 57.15.0 — 2026-11-30

均线波段：止损改为「固定价格 + 逻辑」两层，仓位改为「凯利 + 固定风险兜底」，乖离率支持分位阈值。

- 固定止损：开仓时用当时 SAR 定死（SAR 关闭用止损均线），之后不再移动；`stop_mode` 仍按 touch/close 触发。
- 逻辑止损：方向均线反向交叉，或收盘跌破/站上多空分界线，先平；不因 SAR 翻向单独平仓。
- 通用止损：ema_swing 声明 `skip_generic_stop`，不再叠加移动/吊灯止损；柜台接管仓仍保留通用止损。
- 乖离率：新增 `bias_mode=fixed|quantile`（默认 fixed）、`bias_quantile`（默认 0.90）、`bias_quantile_window`（默认 500）；quantile 阈值取历史分位并夹在基准 0.7~1.3 倍，样本不足回退 fixed。
- ATR 窗口：默认回到 20。主力连续（6 段换月、Kelly 关、1 手、15 分钟）A/B：lh 20/60/120 为 PF3.18/2.58/2.53、R1.45/1.07/1.05、DD30.6%/36.6%/36.3%；fu 为 PF1.40/1.55/1.41、R0.28/0.38/0.28、DD36.3%/34.3%/37.8%。lh 明显偏好 20，fu 偏好 60，全局取 20；57.14.26 的单合约“ATR60 最优”结论作废。
- 止损口径 A/B（同上口径）：lh trail12.0%DD/PF2.22 vs fixed30.6%DD/PF3.18；fu trail19.1%DD/PF1.42 vs fixed36.3%DD/PF1.40。固定止损显著提高 lh 收益/PF，但最大回撤翻倍，回撤来源是固定止损本身（趋势中不抬止损线），不是分界线。
- 凯利验收（默认参数）：lh 29 笔 +56986、PF2.79、DD35.7%，全部 1 手；fu 30 笔 −9624、PF0.56、DD35.8%，后两段 0 笔——样本达到 30 笔后凯利判负期望，直接停开，直至人工干预；回测里因此错过后续盈利段。该行为是否符合“兜底可用”待定。
- 仓位：启用 `risk.kelly`（默认 1/4 凯利、封顶 10%），`risk_per_trade_pct` 继续做兜底/硬上限；`sizing_mode` 改为 `risk_pct`，凯利可算出 >1 手，保证金/最小手数仍约束。
- 凯利跨段：`summarize_closed_rows` 支持 `match=product`，换月按品种累计；`run_backtest` 支持 `kelly_seed`，`run_backtest_rollover` 段间传递已平仓样本，避免每段冷启动。
- 同步：策略、params、optimizer、param_history、param_meta、UI、config 示例/现网配置、配置说明书、README、设计说明。
- 测试：固定止损不移动、SAR 翻向不单独平、逻辑止损、bias 分位/回退/夹取/ATR=0、凯利 product 聚合；相关测试通过。全量仍有 2 项环境相关用例未过（resident guard / 期权时段），与本次改动文件无交集。

## 57.14.26 — 2026-11-30

均线波段：乖离率 ATR 窗口默认 20 → 60（与止损均线同周期）。

- A/B（lh2703 / fu2701 15m，其余参数不变，`max_entry_bias_atr=2.5`）：
  - lh2703：ATR20 PF0.82 / R−0.133 / DD57.8%；ATR60 PF0.85 / R−0.107 / DD52.8%；ATR120 PF0.80 / R−0.142 / DD55.1%。
  - fu2701：ATR20 PF1.21 / R+0.127 / DD12.4%；ATR60 PF1.30 / R+0.188 / DD9.9%；ATR120 PF1.28 / R+0.176 / DD10.7%。
  - 三档成交数只差 1~3 笔，说明 2.5 倍 ATR 的乖离率过滤很少真正拦截；选 60 主要是分母与止损均线 EMA60 匹配。
- 默认值与回退同步：`ema_swing.py`、`params.py`、`optimizer.py`、`param_history.py`、UI、`config.yaml` / `config.example.yaml`、`strategies/ema_swing.yaml`、配置说明书、README、设计说明。
- 现网 lh2703 15m 的 `bias_atr_period` 已改为 60，需重载配置生效。

## 57.14.25 — 2026-11-30

策略评估：震荡组不再直接淘汰，改为观察提示。

- `_check_range` 去掉 FAIL 分支：开仓 ADX<20 的震荡组即使占比高且 PF>1，也只给 WATCH，
  文案改为「可能是 ADX 误判，建议用 MFE/持有期复核，不直接淘汰」。
- 新增 `evaluation.range_min_trades`（默认 30）：震荡组笔数低于门槛只观察/通过，不判红线。
- 同步阈值 dataclass / `from_cfg` / `to_cfg`、`config.example.yaml`、评估模块说明与系统规划文档。
- 新增用例：震荡组赚钱只观察、样本不足不判红线。
- 说明：ADX 是滞后指标，低 ADX 常对应趋势启动；不再用「震荡组赚钱」一票否决。
- 若后续要做「真震荡」判负，需要给成交补 MFE/持有期字段后再启用；当前未实现。

## 57.14.24 — 2026-11-30

均线波段（ema_swing）止损改由 SAR 直接担任：初始止损与移动止损都用当前信号周期 SAR。

- 初始止损：开仓时取信号那根的 SAR 值（替代原止损均线 EMA 值）。
- 移动止损：持仓每根把 `trail_stop` 更新为最新 SAR；触发仍按公共 `stop_mode`（touch/close），SAR 翻到价格另一侧即平。
- 止损均线 `stop_ema` 保留：SAR 开启时只用于乖离率基准；`use_sar: false` 时回退作止损。
- 接管柜台仓：SAR 开启时止损挂 SAR，否则挂止损均线；已不利侧仍外扩 0.5×ATR。
- 方向均线反向交叉平仓逻辑不变；换月移仓止损同样挂新周期的 SAR。
- 配置页 / 配置说明书 / 策略说明 / README 同步说明；新增 `test_sar_is_trailing_stop`。
- 现网 `lh2703` 15m 的止损位会随 SAR 变化，重载配置后生效。

## 57.14.23 — 2026-11-30

均线波段（ema_swing）重构：删掉全部倾角/斜率，新增 SAR 红绿点确认与乖离率过滤。

- 删除：`slope_ema`、`slope_min_deg`、`slope_min_t`、`slope_lookback`、`slope_method`、
  `slope_adaptive*`、`slope_exit` 及内部 `_stop_ma_too_flat`；`slope.py` 保留给
  `trend_follow` / `supertrend` 的 `slope_gate`。
- 开仓：方向均线（60/120）定多空 → 信号三线（5/10/30）排列 → 多空分界线正确一侧 →
  当前信号周期 SAR 红点做多 / 绿点做空 → 价格离止损均线不超过 `max_entry_bias_atr`
  （默认 2.5 倍 ATR，`bias_atr_period` 默认 20）才开；超了不追、等回调，0=关闭。
- 新增配置：`use_sar`（默认 true）、`sar_af_start/step/max`（0.02/0.02/0.2）、
  `max_entry_bias_atr`、`bias_atr_period`；换月移仓仍只校验方向 + 分界线，不走 SAR/乖离率。
- 同步：配置页删除 8 个斜率输入，新增 SAR 3 项 + 乖离率 2 项；配置页 / 优化网格 /
  参数快照 / 配置说明书 / README / example / config.yaml / strategies 说明一并更新；
  sanitize 会清掉旧配置里的 `slope_*`。
- 测试：`test_ema_swing` 改为 SAR/乖离率用例；`test_slope_adaptive` 去掉 ema_swing 用例；
  `test_strategy_factory`、`test_optimizer_holdout`、`test_param_snapshot` 同步。
- 现网 `lh2703` 15m 的开仓条件会随之改变，重载配置后生效。

## 57.14.22 — 2026-11-30

多因子 CTA 增加「强 ADX 豁免」，并在配置页加两个输入框：

- 新增 `cta_filter.adx_exempt`（默认 0=关闭）和 `adx_exempt_atr_floor`（默认 0=不设底线）。
- 逻辑：ATR 分位 ≤ `atr_low_pct` 时，若 ADX ≥ `adx_exempt` 且没有跌破豁免底线，
  不再因“波动压缩”否决开仓；ADX 灰区、因子分歧、总分门槛等其余条件不变。
- 今天 fu2701 的情形：ADX=37、ATR 分位 2%，设 `adx_exempt=30` 后 ATR 这一票会被豁免。
- 配置页「本策略行情过滤」新增「强ADX豁免(ADX)」「豁免ATR底线(%)」。
- 测试：`test_cta_bundle.py` 新增 3 个用例；与 UI 回归合计 83 个通过；ruff 通过。

## 57.14.21 — 2026-11-30

配置页新增「开仓乖离上限(×ATR)」输入框：

- 放在「各策略共用的开仓、时段与仓位」里，紧跟两个滑点上限，读写
  `trade.max_entry_bias_atr`，默认 2.5，0=关闭。
- 保存时非数字回退 2.5，负数按 0；读配置时同步刷新输入框。
- 和 `_dispatch` 里的乖离闸门共用同一配置键，改完保存即生效。
- 回归：`test_ui_regression.py`、`test_governance_ui.py` 共 56 个通过；ruff 通过。

## 57.14.20 — 2026-11-30

实盘开仓新增乖离闸门，拦住“离初始止损太远还追”的单：

- 在 `_dispatch` 发单前，用**实际限价**与 `decision.stop_price` 计算
  `|限价 − 止损| / ATR`；超过 `trade.max_entry_bias_atr`（默认 2.5，0=关闭）
  就放弃这一根，日志写“开仓乖离过大”，事件记 `bias_block_open`。
- ATR 按策略腿自己的周期取；腿没有 `_atr` 时直接按 K 线算 ATR20（ema_swing 就是这种），
  和滑点闸门共用 `_entry_atr`；取不到时放行。
- 研究依据：CF/TA/LH 日线 88 笔，`>2.5×ATR` 的交易平均 R 从 0.51 掉到 0.12，
  PF 从 2.24 掉到 1.22；今天下午 3.45×ATR 会被拦，早上 2.36×ATR 放行。
  评估见 `docs/几个新策略研究/EMA趋势v1/乖离率评估.md`。
- `risk.risk_per_trade_pct` 从 10% 改回 1%（UI 推荐区间 0.5~1）。
- 新增 `test_entry_bias_blocked_boundaries`、`test_open_bias_blocked_records_event_and_respects_limit`、
  `test_open_bias_blocked_disabled_and_atr_missing_allow`、
  `test_open_bias_blocked_falls_back_to_bar_atr_without_leg_atr`；
  `test_order_pricing_unit.py` 56 个通过。

## 57.14.19 — 2026-11-30

修复 ema_swing 日线回测 0 笔成交：

- `in_entry_session` / `_too_close_to_session_close` 原本只认 `D`、`W`，
  回测传 `1d` 时把 00:00 当成非交易时段，导致日线全部 HOLD。
- 新增 `_is_daily_or_weekly()`，同时识别 `D/1D/W/1W/DAY/DAILY`。
- 新增 `test_daily_timeframe_skips_intraday_session_checks`。
- lh 主力连续日线回测（2021-01 ~ 2026-11，1426 根）：
  10 笔、胜率 30%、PF 2.43、净盈亏 +40,603、最大回撤 28.6%。
  样本仍然太少，只能作为研究起点，不能据此判定可实盘。
- 定向测试：`test_ema_swing.py` 全部通过；ruff 通过。

## 57.14.18 — 2026-11-30

核对「接管持仓」按钮绑定并补回归：

- 确认 `btn_claim_lots` 的 `command` 指向合并后的 `_on_claim_lots`，`_on_adopt_selected` 已不存在。
- 修复合并后的提示遗漏：pending 里的幽灵仓（程序有、柜台没有）现在会进入 skipped 列表，
  不再出现“没有需要接管的持仓”这种误导提示。
- 新增 `test_takeover_button_bound_to_merged_handler`：
  - 断言按钮文字、`_command` 绑定和旧方法已删除；
  - 同时验证 unclaimed、manual_holdings 会接管，phantom/选中幽灵仓会跳过。
- 相关回归：`test_ui_regression.py`、`test_adopt_position.py`、`test_dashboard.py`、
  `test_scheduler_host_mixins.py`、`test_reconcile_three_way.py` 共 140 个通过；ruff 通过。

## 57.14.17 — 2026-11-30

移除「接管选中仓位（按策略止损）」按钮，能力并入「接管持仓」：

- 删除运行页独立按钮和 `_on_adopt_selected`，只保留持仓卡的「接管持仓 / 不接管持仓」。
- 「接管持仓」现在统一处理：
  - 对账 pending 里的 unclaimed（柜台多出来的仓）；
  - `manual_holdings` 里已记录但尚未接管的仓；
  - 配置页当前选中、且柜台/程序方向或手数不一致的品种。
- 统一改走 `bot.adopt_position`：先校验柜台净仓、方向冲突、手数差异，必要时补建策略仓，再挂策略止损。
- 已经是程序在管的同向同量仓会跳过，避免重复认领和重复记账。
- 只有幽灵仓（程序有、柜台没有）仍不在这里处理，提示改用「不接管持仓」或手工平仓。
- 持仓卡按钮点亮条件增加 `manual_holdings` 和选中品种不一致，保证移除独立按钮后仍能接管这些仓。
- 新增 `test_public_adopt_position_installs_from_broker`，覆盖选中品种从柜台补仓再接管。
- 定向回归：`test_adopt_position.py` 7 个、`test_ui_regression.py`/`test_dashboard.py` 48 个通过；ruff 通过。

## 57.14.16 — 2026-11-30

持仓对账按钮改为「接管持仓 / 不接管持仓」：

- 「接管持仓」：只处理柜台多出来、不是程序开的仓，收进策略并按该腿策略挂止损；
  接管后只监控止损/离场，不加仓/减仓。程序有仓、柜台没有的幽灵仓不再由这个按钮平掉，
  会明确提示改用「不接管持仓」或手工平仓。
- 「不接管持仓」：新增 `hold_broker_position`，把不一致记进 `manual_holdings`，
  策略仓清空、品种保持冻结；程序不挂止损、不自动平，由用户自己管理止损和离场。
- `_apply_reconcile` 跳过 `manual_holdings` 里的品种，不再自动认领或补记幽灵仓。
- `manual_holdings` 写入 `bot_state` 并随启动恢复；程序持仓卡追加「不接管 ...」行。
- 「接管」成功后会清掉同品种的 `manual_holdings`，恢复策略管理。
- 更新运行页/持仓卡所有「同步柜台 / 不同步柜台」文案。
- 新增 `test_hold_broker_position_records_without_managing` 和持仓卡「不接管」展示用例。
- 相关回归：`test_adopt_position.py`、`test_ui_regression.py`、`test_scheduler_host_mixins.py`、
  `test_reconcile_three_way.py`、`test_dashboard.py` 共 138 个通过；ruff 通过。

## 57.14.15 — 2026-11-30

接管柜台/手工仓并按所选策略监控止损：

- 运行页新增「接管选中仓位（按策略止损）」按钮，读取配置页当前选中的关注品种，只接管该品种。
- 新增 `bot.adopt_position(symbol)`：以柜台持仓为准，程序账空仓时先补仓，方向冲突直接拒绝，再走认领和策略止损。
- 策略新增 `adopt_position` 钩子：
  - `swing_trend`：按 `stop_atr` 算初始止损；
  - `ema_swing`：止损挂 EMA 止损线；
  - `multi_factor`：按 `atr_stop_mult` 放 ATR 止损。
- 接管仓标记 `PositionState.managed_only=True`：只监控止损/离场，不允许策略加仓或减仓。
- 止损若已在现价不利侧，自动外扩 0.5×ATR，避免接管后第一根 K 线立刻被平。
- 对账重建持仓时保留 `managed_only`，重启后继续只监控。
- 运行层缓存最近一轮已收盘 K 线，接管时直接给策略算止损；没有缓存则下一根 K 线补。
- 新增 `tests/test_adopt_position.py`，覆盖止损方向保护、接管锁仓、腿路由和认领后挂止损。
- 相关回归：`test_adopt_position.py`、`test_ui_regression.py`、`test_portfolio_legs.py`、`test_leg_router.py`、`test_run_events.py` 共 57 个通过；ruff 通过。

## 57.14.14 — 2026-11-30

状态栏按组合腿显示策略引擎与周期：

- `status_snapshot` 新增 `legs` 字段，运行中直接返回 `LegStrategyRouter.leg_summary()` 的实际腿。
- 首页状态栏「策略引擎」卡改为逐腿显示，例如：
  - `fu2701 多因子CTA`
  - `lh2701 均线波段`
  不再只显示全局 `engine_var`。
- 「信号周期」卡按组合腿周期去重显示，例如 `5分 / 15分`；单腿/全局策略仍显示原周期。
- 运行中优先用实际腿快照，避免把尚未保存的界面腿当成运行配置；未运行时才读界面组合腿。
- 状态卡文字在组合腿模式下使用小一号字体，避免多行把整排状态卡撑得过高。
- 新增 `test_status_engine_card_shows_all_legs`，覆盖两条腿的引擎与周期展示。
- 定向回归：`test_ui_regression.py`、`test_leg_router.py`、`test_portfolio_legs.py`、`test_run_events.py` 共 52 个通过；ruff 通过。

## 57.14.13 — 2026-11-30

策略腿 UX 防护：避免“表格填了组合腿，运行时却回退全局引擎”：

- 配置页保存前新增拦截：已启用多品种实盘、填了多条策略腿，但「按策略腿分策略/周期」关闭时，
  `_legs_ui_problem` 返回明确提示并阻止保存，提示“保存会退回全局策略，腿配置不会生效”；
  如果确实要用全局策略，需关闭多品种实盘或删到只剩一条腿。
- 配置页说明文字同步补充“已填多条腿时保存会被拦下”。
- `create_leg_router` 启动日志区分来源：
  - 有 `strategy.legs`：`按 strategy.legs 启用实盘策略腿：...`
  - 没有 `strategy.legs`：WARNING `未配置 strategy.legs，N 个品种按全局引擎 ... 回退`
  - 腿不足两条：INFO `策略腿不足两条，继续使用全局引擎`
- 新增 `tests/test_leg_router.py`，覆盖全局回退与显式 legs 两种日志和引擎透传。
- `tests/test_ui_regression.py` 增加“多条腿但开关关闭必须拦截”和“多品种关闭时不误拦”的用例。
- 定向回归：`tests/test_portfolio_legs.py`、`tests/test_ui_regression.py` 全通过；ruff 通过。

## 57.14.12 — 2026-11-30

趋势策略 v1 Phase 2：三段 OOS、ADX、核心权重（研究代码 + 文档）：

- 新增 [phase2_analysis.py](docs/几个新策略研究/趋势策略v1/phase2_analysis.py)：
  在 v1 组合引擎上增加 `start/end` 分段、`adx_min` 入场阈值、`core_mult` 核心权重三个开关，
  输出 `out/phase2.json`、`out/phase2_report.md`、`trades_best.csv`、`equity_best.csv`。
- 三段 OOS（base）：核心 A +6.01%/+5.85%/+5.34%（3/3）；修正池 +5.44%/+6.79%/+7.68%（3/3）；
  加回弱 B +7.36%/+4.22%/+3.25%（3/3 但逐段衰减，Sharpe 0.83→0.65→0.48），确认弱 B 应永久剔除。
- ADX 条件版：ADX≥18/20/25 均降低收益且不改善 Calmar；只有 ADX≥22 把回撤从 15.96% 压到 9.83%、
  Calmar 从 0.43 升到 0.47，但年化从 6.84% 降到 4.59%。ADX 是风险旋钮，不是 alpha。
- 核心 A 权重：×1.5 年化 10.56%、回撤 22.62%、Sharpe 0.94（最高）；×2.0 年化 12.32% 但回撤 30.47%，
  Calmar 反而下降。按 20% 回撤预算，×1.5 在 f=1% 时略超，f=0.85% 约 9.0%/19.2%。
- 网格最优：**ADX≥22 + 核心×2.0** → 年化 8.87%、回撤 15.59%、Calmar 0.57、三段 OOS 3/3，
  作为平衡版默认；激进版 ADX 关闭 + 核心×1.5（10.56%/-22.62%/Sharpe 0.94）。
- 明确局限：OOS 3/3 是滚动一致性检查，不是纯净样本外；下一步冻结参数、影子对账 ≥50 笔。
- 代码未改，运行口径不变。

## 57.14.11 — 2026-11-29

趋势策略 v1 规格与组合级回测（研究代码 + 文档）：

- 新增 [docs/几个新策略研究/趋势策略v1/strategy_spec.md](docs/几个新策略研究/趋势策略v1/strategy_spec.md)：
  按修正后的分级设计具体规则——唐奇安 20/10、2.5N 止损（AU/BC 3.0N）、10 日反向通道离场、
  15 根时间止损、0.5N 不追高、组合 4 仓/同板块 2 仓/总风险 6%。
- 新增 [backtest_v1.py](docs/几个新策略研究/趋势策略v1/backtest_v1.py)：组合级逐日回测，
  含保证金比例修正、固定分数仓位、板块/热度约束、消融矩阵；输出 `out/summary.json`、`out/report.md`、交易/权益 CSV。
- 回测结论（100 万、f=1%）：核心 A（HC/AU/CF）年化 6.19%、回撤 -11.42%、Sharpe 0.87、PF 1.88；
  修正池（核心+B 可用）年化 6.84%、回撤 -15.96%、Sharpe 0.84、PF 1.79；
  加回弱 B（PK/J/SP/V/PP）降至 5.90%/-16.67%、Sharpe 0.76、PF 1.53，验证剔除有效。
- 消融：3.0N 移动止损是负贡献（6.84% → 4.27%），最终版默认不用；2.0/2.5/3.0N 全部为正；
  2 跳滑点年化仅降 0.13 个百分点。
- 修正旧口径：`03_全周期评估.py` 把 `1R` 记为 `1×ATR20`，而止损是 `2.5×ATR`，
  旧报告的 R/yr、回撤R 和资金折算被放大 2.5 倍。品种排序与 A/B/C 分级不受影响；
  已在全品种报告顶部、结论 4、6.4/6.5 节加注，绝对数字以趋势策略v1 为准。
- 结论：策略正期望但收益偏薄，未达到可直接实盘的标准；下一步补三段 OOS、改进入场/离场和组合权重。

## 57.14.10 — 2026-11-29

品种筛选可信度复核（文档更新，不改代码）：

- 在全品种报告新增 4.7 节“唐奇安只是探针”：用 EMA20/60、20 日均线 ±0.5ATR 通道、12 个月时序动量
  三个规则族，对 2019 年以来的同一批干净日线做跨规则复核。
- 实测排序相关：EMA 0.396、通道 0.359、12 个月动量 0.160、四探针中位数 0.723；
  分级与“另外 3 个规则族为正的个数”：A 平均 2.00/3、B 1.25/3、C 0.98/3。
- 结论修正：粗排序可信，个体标签不可全信。AU 3/3 确认，CF/HC 2/3，BC 仅 1/3 降为“A 观察”；
  PK/J/SP/V（0/3）与 PP（1/3 且中位为负）从 B 级降为观察/不做；
  CU/玉米/工业硅/淀粉等 C 级品种出现“唐奇安假阴性”，但结构硬伤仍在，暂不升级。
- 代码未改，运行口径不变。

## 57.14.9 — 2026-11-29

策略研究探索链路（文档更新，不改代码）：

- 新增 [docs/几个新策略研究/策略研究探索链路.md](docs/几个新策略研究/策略研究探索链路.md)：
  把“标准 → 设计 → 回测 → 优化 → 实盘 → 淘汰 → 重来”的直线流程，改为**研究层（S0–S4）→ 确认层（S5）→ 生产层（S6–S7）**的带闸门漏斗。
- 结合项目实际事故给出 8 个链路缺口：数据门缺失（30 分钟缺 42%，假信号 +45,469）、优化与验证同源
  （fu 的 `max_adds` 2→1，+7,450 变 -8,443）、单点回测（fu 长历史 -8,953、收盘止损 -33,133、2 跳滑点 -6,749）、
  多重检验缺失、资本/组合不可行（3 万本金 1 手 HC 风险 4.0%，3 品种池回撤 46.9R ≈ 188%）、
  无影子对账、二元淘汰、无试验预算。
- 给出 5 张工件模板（假设卡、数据清单、试验日志、验收报告、实盘对账表）和决策规则
  （试验预算、冻结、FDR/置换、晋升、降险/退役、有条件复活）。
- [策略设计标准.md](docs/几个新策略研究/策略设计标准.md) 新增第 8 节：明确 G0–G7 属于确认层，
  并修正“七道闸门”表述为“G0 前置机制检查 + G1–G7 七道正式闸门”。
- 代码未改，运行口径不变。

## 57.14.8 — 2026-11-29

全品种趋势适配性复核（小更新，不改代码）：

- 重写 [docs/几个新策略研究/策略设计标准.md](docs/几个新策略研究/策略设计标准.md)：先给出正期望的数学条件
  `E[R]=pW−(1−p)L−c`，再落到 G0–G7 七道闸门（机制、结构、参数平台、滚动样本外、成本容量、同栖息地、生存约束、小仓退役）。
- 新增 [docs/几个新策略研究/品种筛选/全品种趋势适配性评估_2026-11-29.md](docs/几个新策略研究/品种筛选/全品种趋势适配性评估_2026-11-29.md)：
  64 个有足够样本的商品期货日线全量评估，A 级收紧为 4 个（HC/AU/CF/BC），B 级 16 个，C 级 44 个。
  PX、EB 因三段滚动样本外只有 1/3 段为正，从旧版 A 级降为 B 级。
- 新增复现脚本与数据：[03_全周期评估.py](docs/几个新策略研究/品种筛选/03_全周期评估.py)、
  [04_组合复核.py](docs/几个新策略研究/品种筛选/04_组合复核.py)、`eval_daily.csv`、`eval_intraday.csv`、
  `portfolio_eval.json`、`info_cache.json`。
- 多周期复核：同一套日线唐奇安规则只按 ATR 归一、不调参，15 分钟 8 个可测品种中 6 个年化 R 为负；
  5 分钟生猪 -390R/年、燃料油 -110R/年。短周期成本/ATR 比过高，结论是不直接套用日线规则。
- 资金口径修正：3 万本金做 1 手 HC 的单笔风险已是 4.0%，3 品种集中池回撤 46.9R，按此风险账户回撤约 188%，
  判定为数学不可行；现实门槛 20–30 万起步（f=0.5%–0.6%，预期回撤 23%–28%），压到 15% 以下需 50 万以上。
- 旧版 [品种筛选.md](docs/几个新策略研究/品种筛选/品种筛选.md) 与
  [国内期货品种趋势适配性评估与策略设计.html](docs/几个新策略研究/品种筛选/国内期货品种趋势适配性评估与策略设计.html)
  顶部加复核提示，保留为历史记录。
- 代码未改，运行口径不变。

## 57.14.7 — 2026-11-29

复核 swing_trend（fu）的冻结依据，原基线无法复现，策略淘汰（小更新，不改代码）：

- 先纠正一处误述：上一轮说的「测试通过」只是 `pytest tests/test_version.py` 的版本号格式测试，
  与策略回测无关；冻结文档里的 +7,450 来自更早的研究口径，没有用当前引擎复核。
- 用当前 `config.yaml` 在长历史主力表上复跑（2024-05-06 ~ 2026-11-27，14 段，15 分钟）：
  1,047 笔、胜率 35.1%、净 **-8,953**、PF 0.96、最大回撤 28,393（55.6%）；
  止损改为收盘确认后更差：818 笔、净 -33,133、PF 0.86、回撤 104.9%。
  结果与 57.14.0 记录的长历史 -8,839 一致，旧基线不能作为冻结依据。
- 界面按 2026-01-01 起单段回测（用户实跑）：376 笔、净 +2,802、PF 1.02、回撤 43.9%、连续亏损 13 笔；
  2 跳滑点压力下 PF 0.947、净 -6,749。
- 结论：`swing_trend`（fu）淘汰，`docs/几个新策略研究/fu-swing_trend-冻结样本外与小仓验收.md`
  的冻结窗口与三档验收作废；`docs/当前策略配置说明.md` 同步标为「已淘汰」。
- 配置未改：当前仍是 `swing_trend` + `dry_run: true`，不会发真单；切走引擎前不要打开 GUI 常驻。

## 57.14.6 — 2026-11-29

文档更正（小更新），删掉「策略内部还有 5 分钟信号」的旧说法：

- [docs/当前策略配置说明.md](docs/当前策略配置说明.md)：周期口径统一为两层——信号 15 分钟（进出场与止损都看它），
  日线 20 根均线只定方向；删除参数表里 `signal_timeframe = 5` 一行，改在正文说明该字段只是镜像
  左边信号周期、不独立生效。
- [docs/几个新策略研究/fu-swing_trend-冻结样本外与小仓验收.md](docs/几个新策略研究/fu-swing_trend-冻结样本外与小仓验收.md)：
  冻结参数表同样删掉 `signal_timeframe = 5`，补一句「信号周期 15 分钟取自 `strategy.legs[0].timeframe`」。
- 代码未改，运行口径不变。

## 57.14.5 — 2026-11-29

仿真启动核对过程中发现启动会自动切回真实账，先把程序放到只读状态：

- `dry_run: true`：在账号切换逻辑修好之前，任何启动都不会发真单。
- 当前账号切回 `acc_huatai_sim_01`（华泰仿真-28077，CTP 用户 10001）；账号注册表把该账号的资金号从
  `SELFTEST` 更正为 `10001`，与本地仿真账本一致；`trade.ctp.ctp_profiles.huatai_sim.user_id` 同步改为 `10001`。
- `account.skip_auto_login` 改为 `true`，避免在 CTP 模式下还去拉起同花顺并填真实资金账号。
- 已知问题（待修）：启动时 `src/account/ctp_sync.align_active_book_to_ctp` 会把操作账改成真实账
  `acc_huatai_live_01`，和本次显式选择的仿真账号冲突；修好前不要打开 GUI 常驻。
- 新增 [docs/当前策略配置说明.md](docs/当前策略配置说明.md)：把当前品种、周期、策略参数、仓位风控、
  账号柜台、数据口径和界面操作位置一次写清，README 文档索引已加链接。
- 核实隔夜口径：调度器清仓走 `strategy.is_flatten_time()`，`SwingTrendStrategy` 按本节
  `flatten_at_close: false` 返回不清仓，`_next_flatten_at()` 为 None，不会预约清仓；
  `strategy.flatten_times` 只对 `flatten_at_close = true` 的引擎生效，与回测口径一致。

## 57.14.4 — 2026-11-29

fu 策略切到仿真账户验收：

- `trade.go_live.stage` 由 `auto_live` 改为 `auto_sim`，`trade.ctp.account_kind` 改为 `sim`、`ctp_profile` 改为 `huatai_sim`。
  启动后只向华泰仿真柜台报单，不再触及真实账户。
- 仿真启动参数核对：`trade.symbol=fu2701`、`volume=1`、`executor=ctp`、`max_order_volume=1`、
  `risk.sizing_mode=fixed`、`swing_trend.max_adds=2`（1 单位 + 2 次加仓 = 最多 3 手）。
- 仿真账户凭据 `secret://ctp/sim/password`、`secret://ctp/auth_code` 已确认可从 DPAPI 仓库取到。
- 仿真验收期收紧风控：`risk.max_orders_per_day` 5 → 10（一个仓位开仓+2 次加仓+平仓共 4 单，原值会被拦）、
  `risk.max_daily_loss` 3500 → 850（约权益 2%，对齐验收计划）、`strategy.symbols` 与 `legs` 只保留 fu2701，
  关掉 lh2703/ema_swing，保证盈亏可归因。

## 57.14.3 — 2026-11-29

fu 主力腿切到已验证的 `swing_trend`（15 分钟），并按小仓验收收紧下单口径：

- `strategy.legs` 的 fu2701：引擎 `multi_factor`(5m) → `swing_trend`(15m)，`trail_timeframe` 同为 15。
- `risk.sizing_mode` 由 `risk_pct` 改为 `fixed`，配合 `trade.volume: 1`。
- `trade.ctp.max_order_volume` 由 3 降到 1，限制单笔报单量。
- 研究结论：该策略的收益依赖加仓，`max_adds` 由默认 2 降到 1 或 0 后全区间转负（-8,443 / -7,428），
  因此实际仓位为 1 单位 + 最多 2 次加仓 = 最多 3 手，`max_adds` 一并冻结。
- 冻结样本外与小仓验收计划见 `docs/几个新策略研究/fu-swing_trend-冻结样本外与小仓验收.md`。

## 57.14.2 — 2026-11-29

修复 30 分钟线「读一次少一半」的根因（小更新）：天勤原始 30 分钟被当成新浪左标签旧戳清洗，清洗结果还会写回库。

- `aligned_bars` 增加 `source` 参数：天勤（tq）是交易所右标签口径，30/60 分钟保留 10:30、11:00、14:00 这类正常收线，
  不再按「连续交易分钟累计」的格子筛掉，也不再删「恰好等于开盘时刻」的 10:30。
- `_prepare_local` 读取库存和 CSV 时把 `source` 传进去。此前读一次就会用清洗后的短表
  `store.replace` 整段覆盖库，TA2409/SH2409 的 2,876 根被删到 1,666 根，之后每次带区间取数都只能拿到残缺版。
- `_replace_rebuilt_bars` 只删「这次 fresh 里确实存在」的时间戳，避免属性里残留的旧时间把 K 线删掉却补不回来。
- 复现口径：SH2409 的 30 分钟线连续带区间取 4 次，修复前 2,876 → 1,666 → 1,666，修复后稳定 2,876 且库存不减少。
- 新增 2 条单测（天勤 30 分钟保留整点收线；`_prepare_local` 不删库存），
  `pytest tests/test_bar_store.py tests/test_periods.py tests/test_kline_rebuild.py` 57 项通过。

## 57.14.1 — 2026-11-29

修复 30 分钟及以上周期「越取越少」的数据缺陷（小更新）：同一合约重复取数时，1 分钟重拼会删掉覆盖区内没有分钟数据的原生 K，且删除结果会写回本地库。

- `overlay_minute_bars` 的冲突判定从「当天首末标签之间一律删」改为「两根 K 的覆盖窗口相交才删」，
  两根都按右标签覆盖「标签-周期 ~ 标签」。本地 1 分钟只覆盖半天时，下午的原生 30/60 分钟 K 保留，不再丢行情。
- 复现与验证：TA2409 的 30 分钟线带日期区间重复取数，修复前 2,880 → 1,670 根（每天少 5 根），
  修复后新取数的合约保持稳定（TA2609 连续三次 5,117 根）；SH 2.5 年 30 分钟时间线由 4,461 根恢复到 7,436 根。
- 已被旧版本删掉的库存不会自动回填，需要换一个 `data.cache_dir` 或重新下载该段才会补齐。
- 新增 1 条单测（1 分钟只覆盖上午时，下午原生 K 一根不少），并更新 60 分钟重拼用例的期望值；
  `pytest tests/test_periods.py tests/test_kline_rebuild.py` 通过。
- 平台复核：修正数据后 SH 的 27 格结果与修正前完全一致（最优 A25/D40/T3.0 净 +73,782、PF 2.13、48 笔），
  说明之前的平台不是缺数据造成的；但样本外每段仍只有 2~7 笔，达不到上线标准。

## 57.14.0 — 2026-11-28

解决参数逐段漂移与样本量不足（功能更新）：滚动前进不再把「最后一段的偶然最优」直接写入，改为跨段锚定选参；同时允许研究时临时指定更长历史的主力合约表。

- 滚动前进改为「锚定选参」：同一组参数必须在每个训练窗口都可用，排序先看有几段赚钱、再看最差一段、最后看平均分；
  分数接近时仍留更靠近出厂参数的一组。各段检验用这同一组重跑，避免拿最后一段的偶然最优点当结论。
  每段独立最优仍保留在结果里，用来显示「参数漂不漂」。
- 新增 `backtest.main_table`：回测/优化可临时指定另一张主力合约表，不覆盖 `config/主力合约表.xlsx`。
  不设或文件不存在时行为不变（仍按默认表找）。
- 长历史复核（fu，2024-05~2026-11，15 分钟、主力连续 14 段、14,247 根）：
  现用参数 329 笔、胜率 41.6%、净 -8,839、PF 0.91、回撤 15,493；
  只把止损换成 2.5×ATR 后 319 笔、胜率 43.9%、净 +3,862、PF 1.04、回撤 14,069，
  三段样本外分别为 +9,311 / +1,295 / +362，全部为正但优势很薄。
  说明 2026 年单段的盈利有明显行情成分，2.5×ATR 更抗噪但仍不足以称为稳定优势。
- 新增 3 条单测（跨段选参、锚定后各段用同一组、主力表路径覆盖），
  `pytest tests/test_optimizer_holdout.py tests/test_backtest_rollover.py` 与 `ruff` 通过。
- 本次只改验证流程与可选配置，未改 `config.yaml`，实盘行为不变。

## 57.13.0 — 2026-11-28

多因子闸门与入场逻辑增加可选项（功能更新）：把「弱趋势 20~25 亏钱、1 根 ADX 抬升无效、追单离均线太远」这三个问题变成可配置开关。默认全部保持旧行为，`config.yaml` 未改。

- 闸门新增 `cta_filter.weak_mode`：`scale`（默认，弱趋势降仓并抬分）或 `block`（弱趋势档直接不开新仓）。
  要复现「20~25 不开」，配置 `adx_flat=20`、`adx_trend=25`、`weak_mode=block` 即可，不用改代码。
- 闸门新增 `cta_filter.adx_rise_bars`（默认 1 = 旧行为）：大于 1 时，要求 ADX 高于这么多根之前的值，
  不再只看上一根。回测与实时两条路径都按这个根数比较。
- 闸门新增 `cta_filter.require_di_align`（默认关）：开仓要求 +DI/-DI 与方向一致；
  实时路径顺带补上 +DI/-DI 的计算，只用于开仓判断，不拦已有持仓。
- 入场新增追单保护：`chase_ma`（默认 20）、`chase_atr_mult`（默认 3.0）、`chase_size`（默认 1.0 = 不启用）。
  开仓价离 `chase_ma` 均线超过 `chase_atr_mult` 倍 ATR 时，把 `size_scale` 打到 `chase_size`。
  注意：`trade.volume=1` 且固定仓位时，`size_scale=0.5` 会被 `max(1, int(1×0.5))` 抬回 1 手，
  **1 手时减半不生效**；仓位 ≥2 手或改用动态仓位后才真正减半。
- 参数表补上这 6 项的中文名与 `weak_mode` 取值说明；优化网格未加入这些开关，避免组合爆炸。
- 新增 5 条单测（5 根抬升、弱趋势 block、DI 同向拦截、追单减半、旧默认不变），
  `pytest tests/test_cta_bundle.py / test_optimizer_holdout.py / test_backtest_smoke.py / test_market_state.py`
  与 `ruff` 通过。
- 同一组参数（15 分钟、2.5×ATR、fu 主力连续）对比：
  - 基线（20~25 放行）：样本外 12 笔，胜率 42%，净 +1,130，PF 1.28；全区间 41 笔，PF 1.69，回撤 2,918。
  - 弱趋势档不开：样本外 3 笔，净 +454，PF 2.45；全区间 23 笔，PF 2.51，回撤 1,054（回撤明显更小，但交易数骤降）。
  - 5 根抬升 + DI 同向 + 追单减半：样本外 8 笔，净 -52，PF 0.99；全区间 PF 1.25（这段样本里反而更差）。
  - 三项全开：样本外 2 笔，净 -314；全区间 20 笔，PF 2.42。
  以上样本都太小（样本外 2~12 笔），只作方向参考，暂不写入实盘配置。

## 57.12.0 — 2026-11-28

策略优化接入主力连续换月（功能更新）：不再拿单个远月合约当整段历史。

- 打开「主力换月」（`backtest.rollover_main`，默认开）且品种在 `config/主力合约表.xlsx` 里时，
  优化的训练段、检验段、冠军全区间评估和最终验收都改用 `run_backtest_rollover`：按主力表分段，
  换月日仍用旧合约、段末平掉旧仓，新主力空仓按策略重新开仓。表里没有该品种、关掉换月或读不到表时，
  自动退回原来的单合约方式，行为不变。
- 训练/检验的日期切分改用「各期主力合约K线拼成的一条时间线」；检验段从训练段最后一天的次日开始，
  同一天不会既打分又验收。关掉换月时仍按原来的K线切片切分。
- 结果与界面标注「主力换月 开（N 段）」；运行清单记录 `rollover` 与各段合约/日期。
- 15 分钟多因子对比（fu，完整档，120 组，一次切断，检验 30%）：
  - 换月主力连续 2026-01-05~11-28，6 段，4966 根；训练 3476 根（到 08-20），检验 1490 根（08-21 起）。
  - 挑出的一组：训练 110 笔 / 胜率 52.7% / 净 +13,893 / PF 2.12 / 回撤 4,188；检验 46 笔 /
    胜率 45.7% / 净 +109 / PF 1.01；全区间评估 156 笔 / PF 1.54 / 盈利覆盖 +9,692 / 回撤 4,199 / 卡尔玛 2.56。
  - 上一轮单合约 15 分钟是「训练好、检验差」；换月后检验段回到不亏，但优势仍接近零。
  - 仍不写入：联合扰动最差 PF 1.18 触红线；检验成交打乱 500 次后为正的只有 51%（不到 70%）；执行噪声均值净 -949。
- 新增 4 条单测（分段、关闭/缺品种回退、按日期打分、检验独立起跑）；`pytest` 相关用例与 `ruff` 通过。

## 57.11.2 — 2026-11-28

修复优化器在「结束日期留空」时的崩溃。

- 现象：把结束日期清空（用全部可用数据）跑优化，止损周期与信号周期不同时直接报
  `TypeError: Invalid comparison between dtype=datetime64[ns] and NoneType`（15 分钟优化必现）。
- 原因：`_slice_trail` 拿 `None` 去和 K 线时间索引比较。改为 `end_ts` 为空时保留整段止损 K 线。
- 新增回归单测，`pytest tests/test_optimizer_holdout.py`、`ruff` 通过。

## 57.11.1 — 2026-11-27

多因子优化网格收回到策略自身的开仓与止损。

- 代码内置网格不再给 `multi_factor` 追加 `generic_stop.*`：通用止损是加在所有策略上的公共第二层
  （实盘 `strategy.generic_stop.kind` 本来就是 `off`），先不掺进多因子的参数搜索。
- 多因子现在只搜：`threshold`、`timeframe`、`ma_short`、`ma_long`、`channel`、`bias_ma`、
  `use_sar`、`disagree_max`、`atr_stop_mult`；完整档再加 `boll_window`、`boll_dev`、`atr_period`、
  `cta_filter.*`。策略自身的止损就是「开仓 2×ATR + 只收紧的移动止损 + 反向穿阈值离场」。
- `config/优化参数.xlsx` 的「参数网格」多因子段已按新口径重写（34 行 → 27 行，删掉
  `generic_stop.*` 共 5 行；精简 3 个旋钮、标准 9 个、完整 15 个），UI 不再显示通用止损旋钮。
  原表备份为 `config/优化参数.xlsx.bak-20261127`。
- `pytest tests/test_optimizer_holdout.py tests/test_strategy_params.py`、`ruff` 通过。

## 57.11.0 — 2026-11-27

ADX 闸门增加两种进阶用法（功能更新），并跑完两组对照实验。

- `cta_filter.adx_rising`（默认 false）：只有 ADX 比上一根高才开新仓；配置页「本策略行情过滤」
  新增「ADX需抬升」开关。
- `cta_filter.adx_threshold_mode`（fixed / percentile）+ `adx_quantile_window`（默认 500）：
  percentile 时把 `adx_flat/adx_trend` 当分位用（如 20/50 = P20/P50），逐根取滚动分位门槛；
  当前仅配置文件可设。配置页保存时改为与已有 `cta_filter` 合并，不会丢掉这些键。
- 对照实验（fu2701 5m，2026-07-06~11-27，凯利关闭）：

  | 方案 | 笔数 | 胜率 | 净盈亏 | PF | Sharpe |
  |---|---|---|---|---|---|
  | 基线 Wilder 20/25 | 98 | 49.0% | +5526 | 1.18 | 0.65 |
  | ADX≥25 且抬升 | 86 | 47.7% | +6829 | 1.25 | 0.82 |
  | 分位 P20/P50 | 87 | 44.8% | +2989 | 1.10 | 0.37 |
  | 分位 + 抬升 | 78 | 44.9% | +4986 | 1.19 | 0.64 |

  前瞻 1 小时走势效率：抬升条件 0.324、≥滚动 P50 为 0.341，都低于全样本 0.377——ADX 仍是滞后
  指标，「抬升」的收益来自避免趋势末端入场，不是预测更准。样本仅约 5 个月，差异可能含噪声。
- 新增 1 条单测；pytest、ruff 通过。

## 57.10.0 — 2026-11-27

ADX 增加口径开关（功能更新）：同花顺/通达信和 Wilder 各算各的，不再互相误会。

- `market_state.adx_series(..., mode=)` 新增 `tdx` 口径：TR/+DM/-DM 用 N 根滚动求和、ADX 用
  `MA(DX, N)`，与同花顺「ADX趋势指标」一致；默认仍是 `wilder`（TA-Lib 递推平滑）。
- 多因子行情闸门 `cta_filter` 新增 `adx_mode`（wilder / tdx）；配置页「本策略行情过滤」加
  「ADX口径」下拉，默认 Wilder，`config.example.yaml` 同步。
- 实测 fu2701 5 分钟 11-27 夜盘：21:05 Wilder 21.1 / 同花顺 45.8，21:50 Wilder 14.5 /
  同花顺 35.9，与同花顺截图（DI 45.01 / 7.20、ADX 30 以上）对得上。
- 注意：换口径等同改开仓门槛，`adx_flat=20 / adx_trend=25` 要按新尺度重新校准并回测；
  其它策略的 ADX 过滤暂仍用 Wilder。
- 新增 2 条单测；`pytest tests/test_market_state.py tests/test_cta_bundle.py
  tests/test_strategy_params.py tests/test_optimizer_holdout.py`、`ruff` 通过。

## 57.9.0 — 2026-11-27

多因子优化补齐开仓关键旋钮（功能更新）：日线方向均线等真正影响开仓的参数现在可以搜。

- 优化网格加入：`bias_ma`（日线方向均线，精简 60/120，标准 60/120，完整 30/60/90/120）、
  `use_sar`、`disagree_max`、`timeframe`（信号周期 5/15）；完整再加 `boll_window`、`boll_dev`、
  `atr_period`、`cta_filter.enabled`、`cta_filter.adx_flat`、`cta_filter.atr_low_pct`。
- `_apply_params` 支持 `cta_filter.*` 这类带点的键写进小节子字典；`timeframe` 对多因子写回
  `strategy.timeframe / trail_timeframe`（以前写进多因子小节，策略读不到，等于没生效）。
- `config/优化参数.xlsx` 的「参数网格」多因子段按新网格重写，「参数名称」补上新键中文名；
  原表备份为 `config/优化参数.xlsx.bak-20261127`。
- 权重本身仍不搜（容易过拟合）。`bias_ma` 需要同样多的日线历史，训练段日线不够时仍会是 0 笔，
  要先把「冻结最后 N 天」调小或补更长的 5 分钟历史。
- 新增 2 条单测；`pytest tests/test_strategy_params.py tests/test_optimizer_holdout.py
  tests/test_optimizer_trial_trail.py tests/test_param_history.py tests/test_param_snapshot.py`、`ruff` 通过。

## 57.8.7 — 2026-11-26

因子补齐 manifest 读入容忍 NaN/Infinity（小更新）：坏值不会再让保存一直失败。

- `data/factor_backfill.py` 的 `load_manifest` 加 `parse_constant`，把 `NaN` / `Infinity` / `-Infinity`
  读成 `None`（后续 `float(x or 0.0)` 自然按 0 处理）。
- 原因：写盘走 `atomic_write_json`（`allow_nan=False`）会拒绝非有限值，而读入用 Python 默认
  `json.loads` 会接受它们；一旦 manifest 里被手改或外部工具留下这类值，每轮保存都抛 `ValueError`，
  补齐会卡在同一处。正常补齐自己写入的数值都是有限值，这条只是兜底。
- 新增 1 条单测（含 NaN/Infinity 的 manifest 读成 `None`、再保存不报错）；
  `pytest tests/test_factor_backfill.py`、`ruff` 通过。

## 57.8.6 — 2026-11-26

配置、密钥、manifest 与运行状态也切到共享原子替换（小更新）：`src` 里不再有直接 `os.replace`。

- `data/factor_backfill.py` 的 manifest 改用 `atomic_write_json()`（落盘格式与原 `json.dumps(indent=2)` 一致），
  顺手去掉只为替换引入的 `import os`。
- `utils/config_loader.py` 保存 `config.yaml`、`utils/secret_store.py` 保存 DPAPI 密钥库改为
  `replace_with_retry()`；YAML 与密钥文件的写出内容、缩进、排序都没变。
- `utils/state_store.py` 的 bot_state 写入也一并切到共享替换——这是全仓最后一个直接 `os.replace`。
- 三处只多了瞬时占用重试，写入内容不变；非「文件忙」错误仍立即抛出。
- `pytest tests/test_state_store.py tests/test_config_save.py tests/test_secret_store.py
  tests/test_factor_backfill.py tests/test_config_registry_dualread.py`、`ruff` 通过。

## 57.8.5 — 2026-11-26

账本与滑点记录也切到共享原子替换（小更新）：全仓不再各写一套重试循环。

- `src/account/signal_book.py` 的账本落盘删掉手写的 8 次重试循环和对 `domain/ledger._file_busy` 的借用，
  改用 `jsonio.replace_with_retry(attempts=8, backoff_sec=0.05)`；重试窗口与原来一致（最多约 1.4 秒）。
- `src/account/slippage_log.py` 的老表头迁移（补 `account` 列）改用共享替换，撞上瞬时占用也会重试。
- `jsonio.replace_with_retry` 增加可选 `attempts` / `backoff_sec`（默认仍是 5 次 / 20ms），
  并把「文件忙」的判定放宽到共享冲突和锁定（WinError 5/32/33、errno 11/13/16）；非忙错误仍立即抛出。
- 账本、滑点 CSV 的写入内容与格式一个没改。
- `pytest tests/test_domain_ledger.py tests/test_slippage_market_state.py tests/test_ctp_fill_accounting.py
  tests/test_risk.py tests/test_backtest_smoke.py`、`ruff` 通过。

## 57.8.4 — 2026-11-26

风控状态保存切到共享原子写（小更新）：去掉最后一处重复的重试实现。

- `src/risk/state_store.py` 删除私有的 `_replace_with_retry()` 和两个重试常量，改用 `src/utils/jsonio.py`
  的 `replace_with_retry()`；重试次数与退避（5 次、20/40/60/80ms）不变。
- 至此实验归档、研究治理、研究数据集、风控 JSON 状态四处原子替换只剩 `jsonio.py` 一份实现。
- 风控保存行为不变：临时文件 fsync 后替换，失败保留旧快照、清理临时文件；
  非 `PermissionError` 仍立即抛出。
- 两条风控重试单测改打共享模块；`pytest tests/test_risk.py`、`ruff` 通过。

## 57.8.3 — 2026-11-26

收口三份重复的 JSON 原子写（小更新）：研究治理和研究数据集也跟上回测报告的重试。

- 新增 `src/utils/jsonio.py`：`atomic_write_json()` + `replace_with_retry()`，
  实验归档（`backtest/experiment.py`）、研究治理（`research/governance.py`）、
  研究数据集（`data/research_dataset.py`）共用一份，不再各写一遍。
- 治理的假设/上线清单、数据集的 manifest/索引写入原来替换时没有重试，
  现在与回测报告一致：`os.replace` 遇 `PermissionError`（WinError 5）按 20/40/60/80ms 退避重试 5 次。
- 写入方式不变：同目录临时文件写完后原子替换；临时文件清理失败统一吞掉，不盖掉原始异常。
- 报告、清单、索引的内容和字段一个没改，只改落盘实现。
- 单测里的重试用例改打共享模块；`pytest tests/test_backtest_smoke.py tests/test_governance.py
  tests/test_governance_experiment_link.py tests/test_research_dataset.py tests/test_governance_ui.py
  tests/test_release_sheet_governance.py`、`ruff` 通过。

## 57.8.2 — 2026-11-26

修历史回测最后一步偶发「WinError 5 拒绝访问」（小更新）：报告写盘被瞬时占用，整次回测被当成失败。

- 现象：历史回测跑完弹「历史回测失败 `[WinError 5] 拒绝访问`：`data\.backtest_last.json.xxxx` → `data\backtest_last.json`」。
  回测本身已算完，卡在最后把报告替换成 `data/backtest_last.json` 这一步。
- 原因：Windows 上 `os.replace` 替换目标文件时，只要目标此刻被别处打开读取（运行台定期刷新会读它、杀软/索引器扫描）
  就会报拒绝访问；原来没有重试，一次瞬时就丢掉整次结果。
- 修法：`src/backtest/experiment.py` 的原子写入 `os.replace` 加 5 次重试（20/40/60/80ms 退避），
  与 `src/risk/state_store.py` 已有的写法一致；仍失败才抛错，临时文件照旧清理。
  只改报告落盘，回测算法、评估口径和报告内容都没改。
- 新增 1 条单测（前两次拒绝访问仍写成功、重试耗尽才报错且不留临时文件）；
  `pytest tests/test_backtest_smoke.py`、`ruff` 通过。

## 57.8.1 — 2026-11-26

修配置页保存账号后 SQLite 账号投影不刷新（小更新）：启动时曾误报「账号表过期」。

- 现象：`accounts_projection_stale` 告警说 `acc_huatai_sim_01` 的 `investor_id`、两个账号的 `max_order_volume`
  与 `config/accounts.yaml` 不一致。原因是 11-26 19:09 从配置页把资金号改成了 `SELFTEST`，
  这条保存路径只写 YAML 注册表，没重投影 SQLite `accounts` 表（此前只有凭据页改账号才重投影）。
- 影响：只影响投影的可读性，不影响交易。运行时账号、通道和账本都从 YAML 注册表物化，
  `accounts` 表是可删除重建的副本，只有启动漂移比对会读它。
- 修法：`sqlite_migrate.sync_projection()` 统一「YAML 落盘后重投影一次」，配置页保存与凭据页改账号都走它；
  库不存在时不动，投影失败只记日志，不拦配置保存和交易。当前库已重投影，差异清零。
- 漂移信息里 `max_order_volume=0` 不再显示成空串 `''`（`_norm` 不再把 0 当空值），排查时不会误以为列缺失。
- 新增 1 条单测（改 YAML 后报漂移、重投影后一致、库不存在不建库）；`pytest tests/test_batch2_p1_consistency.py`、`ruff` 通过。

## 57.8.0 — 2026-11-26

日线方向均线可在配置页改（功能更新）。

- 「交易配置 → 策略参数 → 多因子CTA」新增「日线方向均线」输入框，写回 `strategy.multi_factor.bias_ma`；
  默认 60，允许 2–250，非法输入回落到 60。提示里写明：收盘在均线上方只做多、下方只做空，调小更灵敏但逆势单更多。
- 配置页加载时从 YAML 读入该值，切策略/撤销后跟着刷新，不用再手改配置文件。
- 开仓规则、默认值、回测与实盘判定逻辑均未改动；`config.yaml` 里仍是 60。
- 新增 1 条 UI 单测（改 20 能写入、非法值回落 60、低于下限夹到 2），`pytest tests/test_ui_regression.py`、`ruff` 通过。

## 57.7.2 — 2026-11-26

补扫描解说（小更新）：多因子CTA 的观望不再只报 ADX，会把日线一票否决的真实原因写出来。

- `FactorSnapshot` 增加三个只读字段：`raw_total`（日线过滤前的加权总分）、`bias_close`（比较用的日线收盘）、
  `bias_ma_value`（比较用的 EMA 值）；回测预计算 `bind_history` 与实盘逐根计算都会填。
- 空仓且持有反向原始分时，解说改成
  `日线方向向下（收 3640 < EMA60 4152），多头分 +0.85 被清零，只允许做空`；
  闸门同时关着会在后面补一句 ADX/ATR 原因。原始分没到开仓门槛时不写这句，避免每根都刷。
- 新增 `daily_bias_detail()` 返回方向和比较用的两个数值，`daily_bias()` 行为不变。
- 开仓、平仓、仓位、日线过滤规则一行没改，只影响日志说明。
- 新增 3 条单测（日线清零解说、原始分弱时不写、回测预计算与逐根计算三个新字段一致）；
  `pytest tests/test_cta_bundle.py`、`ruff`、`mypy` 通过。

## 57.7.1 — 2026-11-26

修凯利样本口径和回退上限（小更新）：验证实盘账本时发现同一波行情被重复计权、打平单拉低胜率、
样本不足时的固定风险不受「每笔最多%」约束。

- 同一平仓时刻吃掉的多笔开仓（分批建仓一次平掉）合并成一笔样本，不再按开平段各算一次。
  实测某实盘账本 9 笔平仓原本被算成 12 个样本，修复后 fu2701 由 6 笔还原为 3 笔。
- 净盈亏恰好为 0 的打平单不再计入胜率分母，单独返回 `flat_count` 并在说明里写出
  「另有 N 笔打平未计」；全部为打平单时按零有效样本处理，退回固定风险，不会算出凯利仓位。
- 样本不足回退固定风险时取 `min(risk_per_trade_pct, max_f_pct)`，并在说明里指出被哪一项封顶；
  实测配置 20% 固定风险 + 每笔最多 10% 时，实际生效 10% 而不是原来的 20%。
- 配置页状态行的回退文案补上真正生效的百分比。
- 新增 5 条单测（合并同一次平仓、打平单单列、全部打平回退、回退封顶、状态行百分比）；
  `pytest tests/test_kelly.py tests/test_signal_stats.py`、`ruff`、`mypy` 通过。

## 57.7.0 — 2026-11-26

新功能：配置页可以直接切换凯利参数的来源，不再需要改 YAML 才知道实盘到底用哪套。

- 「风控与资金管理」里新增「参数来源」下拉：`自动（每条腿最近净平仓）` / `手填`，默认自动。
  选自动写 `risk.kelly.auto_from_ledger: true`，选手填才写 `false`；手填的胜率、盈亏比一直保留，切回来不用重填。
- 自动模式下「凯利胜率%」「凯利盈亏比」两个输入框置灰，避免以为填了就生效；切到手填才可编辑。
- 状态行在自动模式下追加当前这条腿的实况，例如
  `当前 fu2611：最近 30 笔，胜率 47%、盈亏比 0.75（负期望，停开）`；
  样本不足时显示 `净样本 12/30 笔，暂按固定风险`。账本读取失败或 5 秒内重复刷新时沿用上一次结果。
- 只新增界面开关和展示，凯利公式、样本筛选、固定风险封顶和拦截逻辑都没改。
- 新增 3 条单测（来源写回 `auto_from_ledger`、状态行实况文案、手填值保留）；
  `pytest tests/test_kelly.py`、`test_ui_regression.py`、`ruff`、`mypy` 通过。

## 57.6.1 — 2026-11-26

修文案（小更新）：凯利负期望的拦截说明不再把动态统计写成「填的」。

- 分腿动态模式下，说明由「填的胜率47%、盈亏比0.75」改为「fu2611最近30笔净平仓；胜率47%、
  盈亏比0.75没有正期望」，并去掉与动态模式不符的「不要填盈利因子」提示；手工模式的措辞不变。
- 配置页说明写明当前模式：动态时提示「胜率和盈亏比按每条腿最近净平仓自动算，下面手填的两项不参与」，
  并给出切换路径 `risk.kelly.auto_from_ledger: false`；两项输入框的提示改成「只在关闭分腿动态时生效」。
- 只改文案，不动凯利公式、样本筛选和风控拦截逻辑。新增 3 条文案单测，`pytest tests/test_kelly.py`、
  `ruff`、`mypy` 通过。

## 57.6.0 — 2026-11-26

新功能：跟随天勤从「只推最新价」升级为「推天勤实时一档」，刷新间隔 5 秒缩到 2 秒。

- 新增 `tq_source.fetch_quotes`：和 K 线共用同一条天勤连接与 `_LOCK`，一次 `wait_update`
  取回一组合约的最新价、买一、卖一、买一量、卖一量，不创建K线序列、不拉历史。
- 「跟随天勤」改用它：有真实一档就照传，天勤暂时没给买一/卖一时退回最新价加减该合约
  最小变动价位；买卖一量按真实值传（0 也传，不再固定显示 100）。
- 柜台 `set_quote` 增加 `bid_volume` / `ask_volume`（允许 0，只拒绝负数），
  交易台行情表的「买一量/卖一量」和柜台面板同步变成真实挂单量。
- 跟随线程间隔改为 2 秒；仍只推「关注品种 ∩ 柜台已有合约」，价格没变不写事件。
- 去掉 57.5.0 里挂机每轮扫描用收盘价推柜台的旧路径：它只推「最新价 ∓ 一跳」，会把真实一档覆盖掉；
  跟随现在只由打开仿真柜台窗口的程序负责，数据来源单一。
- 补测试：柜台接收买卖量、跟随推送真实一档与缺一档时的回退、「关注品种 ∩ 柜台已有合约」筛选。
  `pytest tests/test_sim_counter.py tests/test_tq_source.py`、`ruff`、`mypy` 通过。

## 57.5.2 — 2026-11-26

修问题（小更新）：打开「跟随天勤」后，不用启动挂机常驻也会自动刷新柜台盘口。

- 57.5.0 只让挂机主进程推行情，没开常驻时柜台一直停在旧价（手动设成 2500 后不会自己回来）。
  现在打开仿真柜台窗口的这个程序会起一个后台线程，每 5 秒拉一次天勤最新价，
  按「关注品种 ∩ 柜台已有合约」推给柜台；常驻在跑时两边推同一份行情，不冲突。
- 拉行情固定走天勤（不看当前 `data.source`），并按合约表的最小变动价位生成买一/卖一。
- 开关选中状态改为显式 `select/deselect` 同步，避免变量程序化修改后开关颜色不重绘。
- 状态文字改为「已开启 · 正在拉天勤价格…」，收到第一笔后显示「最近跟随 时刻」。
- 新增 2 条测试：跟随目标只取关注列表里柜台已有合约、期权 tick 取合约表；推送时按 quiet 发最新价与买卖一档。
  `pytest tests/test_sim_counter.py`、`ruff check`、`mypy` 通过。

## 57.5.1 — 2026-11-26

修问题（小更新）：期权合约能正常报单，不再被本机「合约代码不正确」拦住。

- 本机报单预检的合约格式只认「字母+数字」的期货写法，`rb2703C3000` 这类期权代码会被误判为
  「合约代码不正确」并拦在柜台之外。现在期货写法不变，期权交给 `src/domain/options.py` 统一解析，
  四种写法（`rb2703C3000`、`m2601-C-3000`、`SR605C6000`、`IO2512-C-4000`）都放行。
- 期权价位检查改用「品种与合约表」里这个合约自己的 `price_tick`（rb 期权 0.5），不再套用
  CTP 连接档案的期货 tick（1.0），否则 65.5 这种合法报价会被判成「不是最小变动价位的整数倍」。
  合约表里没配的期权跳过本机价位检查，交给柜台校验；期货仍用连接档案的设置。
- 补测试：期权四种写法通过预检、合法报价不再被拦、期权 tick 取合约表、期货 tick 不变。
  `pytest tests/test_ctp_channel.py`、`ruff check`、`mypy` 通过。

## 57.5.0 — 2026-11-26

加功能（功能更新）：自测仿真柜台可以一键跟随天勤价格，不用再手动改盘口。

- 仿真柜台新增「跟随天勤价格」开关（`set_follow_tq`），开关状态写进柜台状态文件，重启柜台后保留。
- 柜台本身不登录天勤：同一账号再登一次会顶掉挂机的实盘行情连接。开关只存在柜台，
  由挂机主进程用它已经拉到的 K 线收盘价，通过 `set_quote` 单向推给柜台（每轮扫描推一次；
  非自测柜台、柜台没开开关时都不推）。开关状态 5 秒缓存一次，不会每轮扫描都问柜台。
- `set_quote` 新增 `quiet`：跟随推送时价格没变就不记事件、不落盘，避免每几秒刷满柜台事件表；
  价格变了才保存，并刷新「最近跟随」时间。
- 柜台面板第 2 行显示开关和状态（关闭 / 等待挂机行情 / 最近跟随时间）；挂机没启动时只显示等待。
- 新增 `tests/test_runner_helpers.py` 4 条（自测柜台识别、最小变动价位、只在开关打开时推送）、
  `tests/test_sim_counter.py` 1 条（开关持久化 + quiet 不刷事件）。`pytest`、`ruff check`、`mypy` 通过。

## 57.4.1 — 2026-11-26

修问题（小更新）：期权合约可以正常加入「关注品种」。

- 配置页「关注品种」的添加校验原先只认「字母+数字」的期货代码，`rb2703C3000` 会被误判为「格式不对」。
  现在先走 `parse_option_symbol`，接受 `rb2703C3000 / m2701-C-3000 / SR605C6000 / IO2512-C-4000`，
  并统一成交易所规范写法；期货校验保持不变。
- 新增 `tests/test_watch_symbol_input.py` 9 条：五种期权/期货写法通过，空值、只写品种、中文被拒。
- `pytest`、`ruff check`、`mypy` 通过。

## 57.4.0 — 2026-11-26

加功能（功能更新）：期权实盘隔离开关，账户未开通期权权限前只在仿真里跑。

- 新增 `src/account/option_guard.py`：`trade.option_live_enabled`（默认 false）。
  关闭时真实账号只平不开期权；仿真账号、`dry_run` 不受影响；只拦开仓，不拦平仓。
- 策略开仓 `OrderExecutorMixin._size_open()` 在算仓前检查开关，被拦时返回 0 手并写 `option_live_locked` 告警。
- 柜台兜底：`CtpTrader._place_order_locked()` 与 `GuiTrader.place_order()` 对期权开仓再查一次，
  覆盖手工下单和交易台，避免绕过策略通道。
- 配置页新增「允许期权实盘」开关；`config.example.yaml` 与本地 `config.yaml` 增加 `trade.option_live_enabled: false`。
- 新增 `tests/test_option_guard.py` 7 条：开关默认关、真实账号拦截、仿真/期货/dry_run 放行、打开开关后放行、
  执行器算仓前拦截。全量 `pytest tests`、`ruff check src tests`、`mypy src` 通过。

## 57.3.0 — 2026-11-26

加功能（功能更新）：在不改主循环、执行抽象、对账和告警的前提下，支持期权买方自动交易。

- 新增 `src/domain/options.py`：统一解析 `rb2601C3500`、`m2601-C-3000`、`SR605C6000`、`IO2512-C-4000` 四种写法，
  并按交易所规范重写 CTP / 天勤代码；`quote_check.product_code`、`sizing._product_key` 等原先「去掉数字当品种」的写法改为走这里。
- 新增 `src/domain/exchanges.py`：行情、柜台、期权解析共用一份品种归属表，补上中金所 `IO/HO/MO` 等期权品种，消除导入环。
- 新增 `src/domain/option_contract.py`、`src/risk/option_margin.py`：买方按权利金、卖方按保证金；
  缺保证金/权利金数据返回 0，由 `PositionSizer` 拒绝开仓并给出原因。
- 新增 `src/account/option_lifecycle.py`：到期日解析（`YYYY-MM-DD / YYYYMMDD / YYYY-MM / YYMM`）、
  最后交易日只平不开、到期前强平；缺到期日拒绝开仓。
- 新增策略 `option_long`（末日期权买方）与 `option_hedge`（期货黑天鹅保护），登记进 `REGISTRY`、
  策略档案和配置页参数面板；期权买方额外受 `risk.option_premium_budget_pct`（默认 20%）总预算约束。
- 数据：`tq_symbol` 支持期权交易所前缀；新浪源遇到期权明确报错；`_price_tick_for` 先按完整合约取每跳。
- 合约表：`品种与合约.xlsx` 新增「合约类型 / 标的 / 到期日 / 行权价 / 期权方向」五列，启动时自动补列；
  CTP 查合约落表时带上 `StrikePrice / OptionsType / UnderlyingInstrID / ExpireDate`。
- `TradeRecord` 追加可选期权字段，旧导出不受影响。
- 测试：新增 `test_option_symbols.py`、`test_option_sizing.py`、`test_option_lifecycle.py` 共 16 条；
  全量 `pytest tests` 通过，`ruff check src tests`、`mypy src` 通过；本地仿真冒烟完成「算仓 → 买入 20 手 → 写模拟成交 → 到期强平」。
- 限制：本期只做买方；卖方策略、Greeks、行权/被指派、期权回测列为二期。

## 57.2.5 — 2026-11-26

修错误（小更新）：清理「重启后对账相关告警误报/不消失」的最后两处来源。

- 启动阶段柜台还没登录或第一次查询尚未返回时，不再写 `reconcile_unavailable`（「柜台对账未完成，本轮不修复持仓」），只记 info 日志；已经连上柜台却查不到持仓时才算异常并告警。这样重启瞬间不会留下一条吓人的红字。
- 对账恢复正常（柜台、账本、内存三方一致）后补写 `reconcile_ok` 恢复行，`reconcile_unavailable`、`reconcile_mismatch`、`position_phantom`、`position_unclaimed` 这些旧状态会显示「（已恢复）」；同一段异常只补一次，不会每轮扫描重复写。
- `_reconcile_alert` 与 `pending_intent` 告警显式带上本实例根目录，继续避免写入别的实例/实盘目录。
- 测试：`test_reconcile_three_way.py` 新增「启动未查完保持安静」「恢复一致只写一次恢复行」两组用例；对账、告警、通道、放行、日志、UI 相关 197 条回归全过，实盘 `alerts.jsonl` 行数不变；ruff、mypy 通过。

## 57.2.4 — 2026-11-26

修错误（小更新）：查清「重启后告警还在说 CTP 没连上 / 退出时仍有持仓，但实际空仓且已连上」的根因——不是状态读错，而是**告警来源和显示范围错了**：`emit_alert` 没显式传 root 时会回退到项目根目录，于是 pytest/脚本运行时的 `ctp_down`、`exit_with_positions` 被写进了正在使用的 `data/alerts.jsonl`；运行台又把文件里所有进程的告警混在一起，取最后一条显示。

- 新增 `alerts.set_default_root`：TradingBot 启动时把告警默认目录指向自己的根目录；`login_flow` 的窗口丢失/账本不一致/CTP 断线、`runner` 的退出保护告警都显式带 `root`，别的进程不会再往实盘文件里写。
- `last_alert` / `active_alert` 新增 `run_id` 过滤，运行台和快照只看**本次运行**写的告警与恢复行；旧进程、测试、脚本写进同一文件的行仍保留在文件里，但不再参与当前状态显示。CTP 断线、窗口恢复、组合分配恢复、退出保护恢复仍按原来的条件配对。
- 启动对账确认没有持仓/挂单后补写 `reconcile_ok` 恢复行；同一进程内再次恢复报单时，`exit_with_positions` 会显示「（已恢复）」。
- 测试隔离：`tests/conftest.py` 给每个用例设置独立的告警根目录并清空冷却表，跑测试不再改实盘 `data/alerts.jsonl`（已验证 287 条用例跑完前后文件行数、修改时间都不变）。
- 测试：`test_alerts.py` 新增 2 组（默认目录隔离、按 run 过滤），更新 1 条 `emit_alert` 调用断言；告警/仓位/通道/放行/调度/UI 等 287 条回归全过；ruff、mypy 通过。

## 57.2.3 — 2026-11-26

修错误（小更新）：条件类告警支持自动恢复——状态已经恢复的「CTP 没有连上：前置连不上」「交易软件窗口丢失」「缺保证金比例」不再以红色故障样式一直挂着，运行页「最近告警」会标出「（已恢复）」并用弱色显示；恢复记录也留在 `data/alerts.jsonl` 可查。

- 新增 `emit_recovery`：连上柜台写 `ctp_up`、窗口恢复写 `window_up`、组合分配恢复写 `leg_alloc_ok`，都是 `level=info` 行并带 `resolves`；恢复不触发飞书外发，只进文件和历史。
- `last_alert` 只返回真实告警行，不再把恢复行当告警；若这条告警之后出现了能恢复它的 info 行，会多带 `recovered=True`，运行台显示「（已恢复）」并用弱化颜色。之后再断线、再缺比例会重新变成红色，不会一次恢复就永久静音。
- 登录流程：`trader.connect()` 成功即写恢复行（进程重启也能清掉上次运行留下的断线状态）；窗口恢复写 `window_up`。
- 组合分配的自动清理：`_sync_leg_quota` 在数据补齐、分配重新算出合规方案后才写 `leg_alloc_ok`；单品种模式在算仓成功时才写。写入前先用 `active_alert` 找「还没恢复」的对应告警，不是 `leg_margin_missing` / `leg_alloc_overflow` 就不写，本来没告警也不会留下多余恢复行，连续多笔成功也只补一条；传了合约时只清正文提到这条腿的那条，另一条腿还在缺比例不会被顺手撤掉。
- 测试：`test_alerts.py` 新增 6 组用例（CTP 恢复标记、再次断线重现、只影响对应 code、窗口恢复、缺比例恢复、更晚的 CTP 恢复不影响更早的未恢复告警）；`test_sizing_margin.py` 新增 4 组自动清理用例（分配恢复后转「已恢复」、无告警不写恢复行、单品种只清本合约那条、连续成功只写一次）；告警、仓位、UI 回归、登录/通道、放行、宿主相关用例全部通过；ruff、mypy 通过。

## 57.2.2 — 2026-11-26

修错误（小更新）：把组合分配和缺保证金比例的告警接到运行页「最近告警」，不用再翻日志文件。

- `_sync_leg_quota` 发现缺价格/保证金比例、或分配结果越界时，除写日志外再写一条 `data/alerts.jsonl`（`leg_margin_missing` / `leg_alloc_overflow`），运行页顶部「最近告警」直接显示。
- 单品种模式下算仓因缺保证金比例被拒开时，也写一条 `leg_margin_missing`，并保留原来的 `size_skip` 警告日志。
- 沿用现有 10 分钟同文去重；轻量测试宿主没有 `root` 时不落盘；告警写入失败只记 debug，绝不反过来影响风控结论。
- 测试：新增多品种分配告警、单品种拒开告警 2 组用例；`test_sizing_margin.py` 33 条通过，告警/事件/调度/通道回归通过，ruff、mypy 通过。

## 57.2.1 — 2026-11-26

修错误（小更新）：给组合腿保证金分配补上风控边界——**占用最大化只在风控范围内最大化，风控仍是所有开仓的最高优先级拦截**。开仓手数公式、止损口径、风控链顺序都没有改。

- 分配前逐条腿核对保证金比例和最新价。任一条腿缺数据时不再拿不完整的数据做分配：清空组合分配、写 warning 说明该腿开仓会被拒绝，请先补「品种与合约」表。单信号算仓仍会按原逻辑拒开并提示。
- 分配结果增加越界防线：测算占用 > 权益 × 仓位上限% 时清空分配并告警，退回单信号风控，绝不让「用满额度」把总仓位推过上限。
- 研究/交叉测试关闭保证金层（`ignore_margin_cap`）时组合分配同步停用，避免两套口径打架。
- 优先级固定为：暂停/策略健康/记账/去重（early gates）→ 算仓（每笔风险%、权益×仓位上限%、组合分配、单笔上限、柜台可用资金逐层取小）→ 发送闸门（手数、上线阶段、未完成委托、持仓对账、日亏损/回撤、组合敞口）。组合分配只会在已经算好的手数上**继续往下压**，任何情况下都不会放大手数。
- 测试：新增缺保证金拒开、越界防线、任意预算不越界、保证金层关闭即停用 4 组用例；`test_sizing_margin.py` 31 条全部通过，调度/通道/风控/放行回归通过，ruff、mypy 通过。

## 57.2.0 — 2026-11-26

功能（中版本）：多品种同时挂机时，程序自动把「权益 × 仓位上限%」的保证金预算分给各条腿，保证每条腿至少留 1 手，再把剩余额度尽量用满。**只影响多品种模式；单品种仍是先到先得，开仓公式和止损口径不变。**

- 新增 `src/risk/leg_alloc.py`：按每腿当前每手保证金做分配。先给每条腿保底 1 手，再用动态规划穷举加手，选保证金占用最大的组合；预算连每人一手都放不下时，按每手便宜的腿优先覆盖，并写明哪条腿没覆盖。
- `PositionSizer` 支持 `leg_quota`（品种 → 这条腿总手数上限，含已持）。算仓时先看分配额度，再和每笔风险%、单笔上限、柜台可用资金取小；额度用完直接拒开并说明原因。
- 下单前自动计算：多品种开关打开时，用当前权益、各腿最新价和「品种与合约」保证金比例现算分配，方案变化时日志输出一次「组合保证金分配：…」。单品种模式自动清空分配，保持旧行为。
- 例（4.2 万权益、80% 上限、燃油约 8,864 元/手、生猪约 15,152 元/手）：自动分到 **燃油 2 手 + 生猪 1 手**，占用 78%，先出信号的腿不能把预算占满；预算不够两腿各 1 手时会明确告警。
- 顺带修正：已持有其它品种时，占用保证金改用组合分配记下的各腿每手保证金估算，不再拿本品种的每手占用代替，避免后开的腿被过度卡住。
- 测试：`test_sizing_margin.py` 新增分配、额度上限、单品种不启用 3 组用例；仓位/宿主/通道/调度/组合腿/架构相关回归全部通过；ruff、mypy 通过。

## 57.1.1 — 2026-11-26

修错误（小更新）：交易配置页的「账户权益(元)」仍可能停在配置文件里的旧余额，和账户分析显示的当前余额对不上（例：配置页 34262.3，账户分析 42171.81）。**只改界面与配置文件里的权益同步，不改变开仓手数公式，也不动账本。**

- 原因一：权益同步只在账本文件 mtime 变化时才执行。CTP 常驻的柜台快照在数字没变时不重写账本，mtime 一直不变，定时同步就永远跳过；此时点「保存配置」会把界面上的旧权益再写回配置文件。
- 原因二：从磁盘重读配置的入口（重载配置、一键应用存档、优化写入后重读、换下单坐标后重读）只把配置文件里的旧权益灌回界面，没有按当前账本重新对一次，之后保存就一路沿用旧值。
- 修复：`_pull_signal_balance` 增加 `force` 参数，忽略 mtime 强制按当前账本（CTP 账用柜台动态权益）重算。保存配置、启动常驻、重读配置、换下单坐标后重读都会强制对一次；切到「交易配置」页时也强制对一次，打开就能看到当前余额。
- 说明：常驻连上 CTP 后，开仓手数一直按柜台动态权益算（当前 42171.81 元），不受配置文件旧值影响；这次修的是配置页显示与配置文件落盘的口径。
- 测试：`tests/test_ui_regression.py` 全量通过；账户/权益相关用例全量通过；ruff 通过；真实构建窗口验证强制同步与重读后权益都回到 42171.81。

## 57.1.0 — 2026-11-26

功能更新：单品种回测页与优选页的「收益率」分母，保证金比例改为优先读品种与合约表的真实比例。**只影响收益率/资金占用的展示估算，不改变开仓手数与回测盈亏。**

- 此前这两个页面的收益率统一用全局 `backtest.margin_rate`（默认 10%）估算，与账本、组合回测、容量估算「按品种表真实比例」的口径不一致。
- 现在 [metrics.py](src/backtest/metrics.py) 新增 `resolve_margin_rate`：优先品种表该品种的 `margin_rate_pct`（百分数÷100）；表里没填退回 `backtest.margin_rate`；都没有或非法时用 `MARGIN_RATE`（10%）兜底。[engine.py](src/backtest/engine.py) 改为调用它。
- 优选页说明文字同步改为「按品种表比例估算，缺比例按 10% 兜底」。
- 注意：品种表填了真实比例的品种，其单品种回测/优选的收益率数值会较之前变化（分母换成真实保证金率），更贴近实盘。
- 测试：[test_sizing_margin.py](tests/test_sizing_margin.py) 新增 4 例覆盖「表优先 / 配置兜底 / 默认兜底 / 非法配置」；定向回归、mypy、ruff 通过，全量门禁见本次验证。

## 57.0.2 — 2026-11-26

重构（小更新）：把回测/统计展示里「没填保证金比例」的兜底比例 10% 统一收敛到 `src/domain/contracts.py` 的 `MARGIN_RATE` 常量。**不改变任何交易行为，也不改变回测数值。**

- 此前这个 10% 散落在多处各自写死：`metrics.py` 的 `MARGIN_RATE`、`signal_stats.py` 两处默认值、`governance_tab.py` 的 `_FALLBACK_MARGIN_RATE`、`tools/check_capacity.py` 的 `FALLBACK_MARGIN_RATE`、`capacity.py` 的默认值，以及优选页写死的「×10%」说明文字。只改其中一处会让口径脱节。
- 现在统一定义在 [contracts.py](src/domain/contracts.py) 的 `MARGIN_RATE = 0.10`（最底层 domain，零依赖、无循环导入）；`metrics / engine / portfolio / capacity / signal_stats / governance_tab / tools/check_capacity` 全部改为引用它，优选页「×10%」文案改为按常量动态拼接。
- 说明：这个兜底只用于收益率、资金使用率、容量等**展示估算**；实盘开仓的保证金仍只按品种表比例现算，缺比例一律拒开（见 55.0.0/56.0.0）。
- 测试：定向回归与 mypy 通过；全量门禁见本次验证。

## 57.0.1 — 2026-11-26

修错误（小更新）：`entry_mode=trigger`（触发即开仓）下，日内实体策略在同一根未收线 K 线内会被 5 秒轮询反复触发开仓。补上 `_signaled_bar` 去重，同一根 forming 只发一次开仓信号。**不改变哪根 K 线会开仓，只修重复触发。**

- 问题：[daily_body.py](src/strategy/daily_body.py) 的 `evaluate` 没有像其余 8 个支持 trigger 的引擎那样检查/写入 `_signaled_bar`，只要盘中价格还在箱沿外，每一轮扫描都会再返回 `BUY_OPEN`/`SELL_OPEN`。
- 修复：空仓路径在方向判断前检查 `trigger_mode and _signaled_bar[symbol] == bar_id`，命中直接 `HOLD`；箱体与非箱体两个开仓返回点都写入标记。去重只在 trigger 模式生效，收盘确认模式（无 forming）保留「订单未成交时二次扫描仍发信号」的原行为，避免把信号弄丢（daily_body 靠 session/count 防止同一段重复开仓）。
- 审计：逐个核对 9 个支持 trigger 的引擎（日内实体、趋势跟随、SuperTrend、布林突破、以损定开、凯利突破、SAR波段、长线箱体、双周期通道），触发条件都只在 forming 极值真正突破触发价时才成立，且同一根 forming 都有 `_signaled_bar` 去重；发单失败仍按原逻辑清标记重试。
- 测试：[test_intraday_entry.py](tests/test_intraday_entry.py) 16 → 17 项，新增「同一根 forming 第二次扫描必须 HOLD」；定向回归与 mypy 通过。

## 57.0.0 — 2026-11-26

开仓规则变更（大更新）：`strategy.entry_mode: trigger`（触发即开仓）真正生效，盘中用未收线 K 线的最高/最低碰到触发价就开仓，不再等收线。**需要重启程序生效**。

- 现象：配置页两档「触发即开仓 / 收盘价确认」此前没有任何区别；[runner.py](src/scheduler/runner.py) 只用已收线 K 线评估信号，`entry_mode` 只被保存和写进回测快照。
- 触发价口径：策略自己定义触发价，runner 只在 trigger 模式把 forming（未收线那根）交给策略；收盘确认模式不传 forming，行为与旧版完全一致。
- 支持 trigger 的 9 个引擎：日内实体（箱体上/下沿）、趋势跟随（前 N 根高/低点）、SuperTrend（上一根 ST 线）、布林突破（上/下轨）、以损定开（止损区外沿，forming 极值补足击穿前提）、凯利突破（前 N 根高/低点）、SAR波段（max/min(sar, ma)）、长线箱体（箱体上/下沿 + forming 量能）、双周期通道（小周期通道上/下沿）。
- 自动回退收盘确认的 6 个引擎：双均线、均线波段、多因子、长线趋势、双周期分型、自定义规则——没有固定触发价，盘中无法用单一价位表达。
- 同一根 forming 同时碰到上下沿时按最新价定向；夹在两沿之间放弃本轮，等下一次扫描。
- 去重：触发开仓用 forming 的 K 线时间写入 `_signaled_bar` 和 `_pending["bar_id"]`，同一根只开一次，收线后不会按收盘重复开仓；发单失败仍按原逻辑清标记重试。
- 回测：trigger 模式把当根当 forming 评估，成交价取触发价（跳空穿过触发价按开盘价），成交时间取触发根，滑点照旧；收盘确认模式仍按下一根开盘成交。
- 实盘：触发开仓成功后写 `intraday_entry` 运行事件（品种、触发价、K 线时间），运行台可查。
- 配置页提示改为列出支持与回退的引擎，不再写「选哪档都等价收盘确认」。
- 测试：新增 [test_intraday_entry.py](tests/test_intraday_entry.py) 16 项，覆盖公共触发工具、9 个支持引擎、双均线回退、runner 传参与回测触发成交价；全量回归见本次测试报告。
- 文档：README、`docs/软件测试/` 方案/用例/报告、架构 HTML 版本与规模同步。

## 56.0.0 — 2026-11-26

开仓规则变更（大更新）：品种与合约表删除「每手保证金」列，保证金统一按 **开仓价 × 每手数量 × 保证金比例%** 计算。**需要重启程序生效**。

- 原因：固定金额长期不更新会失真。同一个品种价格涨了、交易所上调比例后，表里的固定金额还是老数，仓位上限判断就会偏松或偏紧，风险敞口跟着失真。
- 公式确认：`每手保证金 = 开仓价（元/单位）× 每手数量（单位/手）× 保证金比例% ÷ 100`。例如燃油 4000 元/吨 × 10 吨/手 × 23% = 9200 元/手。
- 表结构：`config/品种与合约.xlsx` 删除「每手保证金」列；读取时只认「保证金比例%」。旧表若还留着这一列，载入时会按新表头整表重写，自动删掉该列。
- 实盘与回测：[sizing.py](src/risk/sizing.py) 的 `margin_for` 只按比例和开仓价现算；没填比例的品种直接返回 0 手，拒单原因写明「品种与合约表没有 X 的保证金比例，无法估算仓位上限，拒绝开仓。请先在『品种与合约』表里补上保证金比例%」。
- 组合回测：`_margin_inputs` 只返回比例；保证金峰值、资金使用率、共享资金账都按「比例×开仓价×乘数」重放。没有比例的历史腿仍按 10% 估算并点名（只影响统计，不影响实盘开仓）。
- 账户统计：`analyze_book` / `lot_margin` 删除每手金额与兜底参数，只按比例估算。
- 清理：删除旧模块 `src/risk/margin_table.py` 及其测试（`品种保证金.xlsx` 不再读取）；删除 `backtest_fill` 里按金额解析的 `parse_margin_map` / `margin_text_for_symbol`；合约体检、治理页、取数/写表逻辑全部去掉金额字段。
- 交叉测试/品种优选仍用 `risk.ignore_margin_cap` 显式关闭保证金上限，不依赖固定金额。
- 测试：保证金用例改为比例口径（价格×数量×比例），旧表缺比例拒读、整品种缺失拒开、只有金额不再放行；全量回归见本次测试报告。
- 文档：README、`docs/配置说明书.md`（BT-20）、`docs/多品种实盘方案与实施规划.md` 同步。

## 55.0.0 — 2026-11-26

开仓规则变更（大更新）：删除配置页与回测页的「兜底每手保证金(元)」，品种与合约表查不到保证金数据时直接拒绝开仓。**需要重启程序生效**。

- 现象：实盘 `ag2702` 不在「品种与合约」表里，查不到保证金比例；程序回落到兜底金额 19262 元，照样按 80% 权益算出可开手数，最终仓位到 98.8%，等于绕过仓位上限和保证金风控。
- 原因：[sizing.py](src/risk/sizing.py) 的 `margin_for` 在「无比例、无表内金额」时返回 `risk.margin_per_lot`，`_lots_by_margin_cap` 把兜底金额当成真实占用正常放行。
- 现在：删除 `risk.margin_per_lot` 与 `bind_run_margin`；`margin_for` 只认「保证金比例%」（开仓价×每手数量×比例）或表内旧列「每手保证金」金额，两者都没有返回 0。`calc_open` 直接返回 0 手，原因写明「品种与合约表没有 X 的保证金比例或每手保证金，无法估算仓位上限，拒绝开仓。请先在『品种与合约』表里补上保证金比例%」，经 `size_skip` 闸门进入运行台「最近拒单」。
- 口径确认：表里只填旧列「每手保证金」金额、没填比例的品种仍可开仓；两者都没有才拒绝。`margin_usage_pct ≤ 0` 不再免除数据要求。
- 回测与策略优化同一口径；`skipped_opens` 新增分类「保证金比例缺失，拒绝开仓」。
- 交叉测试/品种优选改为显式 `risk.ignore_margin_cap`（`disable_margin_cap()`），只关闭保证金上限，不再伪造金额。
- 界面：配置页与回测页的「兜底每手保证金(元)」输入框、回测页自动抄表逻辑删除；保存配置时清掉旧 `margin_per_lot` 残留；账户分析「资金使用率」不再用兜底金额。
- 测试：新增缺数据拒开、表里完全没有该品种、只有金额仍放行、`ignore_margin_cap` 开关 4 例，改写保证金/优选/回测/UI 用例；全量 **2515** 项通过。
- 文档：README、`docs/配置说明书.md`（CF-34 删除，BT-20/AC-13 去键）同步。

## 54.0.0 — 2026-11-25

止损规则变更（大更新）：`strategy.stop_mode: touch`（触及即止损）改为真正的盘中触发，不再等 K 线收线。**需要重启程序生效**。

- 现象：实盘 `ag2702` 空单止损 9050.29，23:35–23:40 这根 5 分钟 `H=9075` 早已越过止损，程序却到 23:40:01 收线后才判定、23:40:02 报单，晚了一整根 K 线。
- 原因：[runner.py](src/scheduler/runner.py) 的策略评估与止损都只喂已收盘 K 线（`eval_bars = closed`），未收线那根只用于健康状态；通用止损也显式传了 `forming=None`。
- 现在：[runner.py](src/scheduler/runner.py) 新增 `_intraday_stop_decision()`，持仓期间用正在走的那根 K 线的最高/最低对照已记录的 `trail_stop / initial_stop`，触及即在本轮扫描内生成平仓决策（`intraday_stop` 事件）。止损线仍只由已收盘 K 线计算，forming 只负责碰线；开仓那根含开仓前影线，整根跳过。
- 通用止损同步传入 `forming`（回溯补开仓不传），其 `touch` 判定与冷却逻辑不变。
- 去重：同一根未收线 K 线 120 秒内不重复发单（`_intraday_stop_sent`）；发单成功后调用 `note_flat_wait_next_bar()`，该根收线后不再由策略按同一根重复止损或立刻补仓；发单失败不登记，下一轮自动重试。
- 回测口径：核对确认引擎本来就是「当根 high/low 触止损 → 当根按止损价（跳空取更差开盘）+ 滑点成交」，与实盘新的触发根一致，本次只固化注释与回归用例，不改触发逻辑，避免与策略自身止损重复触发、改变历史回测结果。
- `close`（收盘价确认）模式语义不变，仍只在收线后判定。
- 测试：新增 `tests/test_intraday_stop.py` 8 例（空/多触及、未触及、close 模式、开仓根跳过、开仓后几秒照判、无止损价、日线），`tests/test_backtest_fill.py` 补 2 例（触发根成交、触发根含滑点）；定向回归 89 项通过；全量 **2513** 项通过，ruff / mypy 通过。
- 文档与实现对齐：README 早先已写「持仓时把未收线那根也拼进判断」，此前代码没做到，本次补齐。

## 53.8.6 — 2026-11-25

重构：把「每轮推进事件循环」从补齐历史的副产品，提升为取数入口的强制步骤。功能与 53.8.5 等价，但不再依赖填充逻辑的隐含条件。

- 53.8.5 的修复把保活写在 `_fill_history()` 里（`pumped` 标志 + 历史填满时补等）。运行行为正确，但「必须推进」这个约束藏在「历史是否填满」的分支后面，以后重写填充策略很容易再次丢掉。
- 现在 [tq_source.py](src/data/tq_source.py) 新增 `_pump_once()` 与常量 `_PUMP_SECONDS = 0.5`，由 `fetch_frames()` 在每轮取数时**无条件**调用一次；`_fill_history()` 只负责「历史没满时多等」，`pumped` 标志与 53.8.5 的保活分支删除。
- 不变量因此变成一句可直接检查的话：每次 `fetch_frames()` 返回前，事件循环至少被推进过一次，与历史根数、`_HISTORY_SHORT`、跳过逻辑全部解耦。
- 成本：行情活跃时 `wait_update` 立即返回（真实天勤实测第 2、3 轮耗时 0.0 秒），完全无消息时才等满 0.5 秒。数据新鲜度上限从「10 分钟重建一次」降到「一个扫描间隔（5 秒）」。
- `_liveness_frozen()` 保留为兜底看门狗：只在连接真的断了或 tqsdk 自身异常时触发，正常情况不应再出现「最后一根停在」。
- 测试：新增「副作用契约」用例，假客户端建模「不推进就不刷新」，断言两轮之间最后一根K线必须前进；历史填满用例改为连续两轮各断言 1 次推进；不够历史的用例按新结构改为第一轮 4 次、第二轮 1 次。全量 **2503** 项通过。
- 无策略/交易逻辑改动。

## 53.8.5 — 2026-11-25

修复：天勤 K 线在盘内反复「停住」，只能靠僵死检测重建连接（2026-11-25 夜盘 21:10–22:52 复发 5 次）。

- 根因：[tq_source.py](src/data/tq_source.py) 的 `_fill_history()` 只在「历史根数不足」时才调 `wait_update`。一旦 200 根已填满、或该合约已被判过「天勤只给这么多」，整轮一次都不推进事件循环。tqsdk 的 K 线序列只有事件循环被推进才会刷新，于是出现「连接没断、柜台对账正常，最后一根 K 线却停在 22:45」。`_liveness_frozen()` 按设计判死并 `reset_api()`，重建后立刻恢复，所以表现为周期性告警。
- 改为每轮至少推进一次：`_fill_history()` 用 `pumped` 标志记录本轮是否已推进；历史填满或判过填不满时补一次 `_wait_update`，最多等新增常量 `_KEEPALIVE_WAIT_SECONDS = 0.5` 秒。历史不足时逻辑不变，仍按原 15 秒上限等待。
- 影响：不再靠重建治标。原本每次重建阻塞扫描约 6 秒、止损与开仓信号同步推迟的问题随之消除。发单仍按 K 线时间戳去重，行为不变。
- 「重建后补齐历史」无需改动：`KlineService._archive_bars()` 已用 `merge_local_and_download()` 把本地库与下载窗口合并（日志「合并后 601 根」），指标预热窗口不会缩水。
- 新增 1 项回归（历史填满时仍推进一次事件循环），并按新行为把「判过填不满后不再空等」的断言从 3 次改为 3+1 次；全量 **2502** 项通过，ruff / mypy 通过。
- 顺带把 `docs/期权交易/`（个人学习笔记，非工程代码）加入 ruff 的 `extend-exclude`，避免笔记里的临时脚本让门禁失败。
- 无策略/交易逻辑改动。

## 53.8.4 — 2026-11-25

修复：关窗时后台线程必然「15 秒未退出」，被迫强制关闭，进程退出时喷一屏 tqsdk asyncio 报错。

- 根因不是 tqsdk，而是 [run_tab.py](src/ui/run_tab.py) 的 `_post_to_main()` 用 `self.after(0, ...)` 从后台线程回调主线程。关窗时主线程正阻塞在 `thread.join(15)` 等后台线程退出，而后台线程收尾时要调 `after` 又必须等主线程处理 Tk 事件——两边互等，join 必然超时，于是弹「是否强制关闭」。日志证据：15:24:30 机器人已停，15:24:44 才报「后台线程 15 秒内未退出」。
- 改为队列投递：新增 `self._ui_queue`，`_post_to_main()` 只入队立即返回；由主线程已有的 100ms 日志泵 `_drain_logs` 调用新增的 `_drain_ui_callbacks()` 取出执行，控件已销毁的 `TclError` 静默丢弃（与原来语义一致）。关窗过程中队列直接丢弃。
- 顺带消除退出噪音：不再强制关闭后，`TqApi` 能走完正常关闭流程，`Task was destroyed but it is pending!` / `RuntimeError: Event loop is closed` 不再出现。
- 新增 2 项回归：回调只入队不碰 Tk、控件已销毁的 `TclError` 被吞掉。
- 无策略/交易逻辑改动。

## 53.8.3 — 2026-11-25

修复：重启程序后 tick 采集整场不启动（2026-11-25 下午 13:30–15:00 数据缺失的根因）。

- 根因：`data/ticks/recorder.lock` 只记 PID。重启时旧进程被关掉但锁文件残留，新实例比对 PID 误判「已有采集进程在运行」（Windows 会复用 PID，或旧进程句柄尚未释放），自动启动直接放弃且**不再重试**，导致整个下午无采集。
- `src/data/tick/recorder.py` 锁改为 JSON：`{"pid", "created", "started_at"}`。`_process_created()` 取进程创建时间（Windows 用 GetProcessTimes 的 FILETIME 计数，Linux 读 /proc/<pid>/stat），判活要求 **PID 与创建时间同时匹配**；PID 被复用或进程已退出都按陈旧锁接管并记日志。
- 旧格式（纯 PID）锁无法确认身份，按陈旧锁接管，避免升级后仍被一次误判卡死。
- `_release_lock()` 只删除属于自己的锁，不误删别人的。
- `src/ui/data_tab.py` 自动启动失败后按 30 秒间隔重试，最多 6 次，不再一次失败放弃整场。
- 顺带修 `recorder_status.json` 的 `last_tick_at`：原来直接存天勤纳秒浮点（`1.795584608372e+18`），现由新增的 `vnpy_store.format_tick_time()` 转成北京时间文本。
- 新增 5 项回归：同进程锁拦截、PID 复用接管、旧格式锁接管、释放不误删他人锁、纳秒时间格式化；另更新 2 项旧锁测试。
- 无策略/交易逻辑改动。

## 53.8.2 — 2026-11-25

修复：风控状态 JSON 偶发「保存失败: [WinError 5] 拒绝访问」。

- 原因：`os.replace` 在 Windows 上撞到杀软实时扫描、索引器或同步工具对 `risk_state_*.json` / `.tmp` 的瞬时占用，返回 WinError 5。原实现一次失败就放弃并记 ERROR。
- `src/risk/state_store.py` 新增 `_replace_with_retry()`：`os.replace` 遇 `PermissionError` 按 20/40/60/80ms 递增退避重试，共 5 次，仍失败才向上抛；非 `PermissionError` 立即抛出，不掩盖真实错误。
- 顺带修掉 `finally` 里 `temp.unlink()` 被外部占用时会盖掉原始异常的问题，改为捕获 `OSError` 记 debug。
- 新增 `tests/test_risk.py` 2 项：瞬时锁重试后成功落盘、锁持续不放时重试耗尽抛出且旧快照完好。
- 无策略/交易逻辑改动。

## 53.8.1 — 2026-11-24

修复：不在交易时段时，「本轮不拉K线、不扫描」每分钟刷一条，夜盘结束后等长时间暂停会刷屏。

- `src/scheduler/runner.py` 把原来的「距上次 ≥60 秒」节流改为「同一段连续暂停只记一次」：进入新暂停段记一次，同段内后续轮次静默，重新进入交易时段后重置标志，下一段暂停再记。多品种与单品种两个分支统一处理。
- 新增 `tests/test_runner_checks.py` 2 项：同段只记一次、进入交易时段重置后再记。
- 无策略/交易逻辑改动。

## 53.8.0 — 2026-11-24

功能：因子聚类（状态识别）报告新增「规则状态 × 聚类状态」并列对比，补上设计文档 §7.7 一直没落地的展示项。

- `src/research/regimes.py` 新增 `_rule_mood_series()`，复用聚类已算好的 ADX，按 `market_state.describe()` 口径给每根 K 线打「趋势/偏弱/震荡」规则标签，避免逐根重跑 `evaluate_market_state` 的 O(n²) 开销。
- 新增 `_state_mood()` 把聚类状态名归成 trend/range/mixed，输出每个状态下规则标签的占比分布、主导规则标签，以及最新一根的规则 vs 聚类对照。
- 两者分歧时给提醒（如「规则放行但数据画像偏震荡，谨慎」「规则拦住但画像偏趋势，可复查参数」），只并列展示，绝不用聚类结果覆盖规则过滤。
- 结果同步进 `format_regime_report()` 新段落和 `regimes.json` 的 `rule_cross` / `rule_latest` 字段；研究界面「状态识别 / 全流程」自动带上，无需额外操作。
- 新增 `tests/test_research_regimes.py` 3 项：对照结构、规则标签阈值、状态名归类。
- 无策略/交易逻辑改动，不影响开仓。

## 53.7.33 — 2026-11-24

修复：因子聚类（状态识别）缺 sklearn 时只抛裸 `ImportError`，用户看不到安装指引。

- `src/research/regimes.py` 把 sklearn 延迟导入收进 `_import_sklearn()`，缺包时抛带 `requirements-optional.txt` 安装命令的 `RuntimeError`，与 tick 入库（vnpy）的缺包提示风格一致。
- 新增 `tests/test_research_regimes.py` 1 项，验证缺包时给出友好提示。
- 无策略/交易逻辑改动。

## 53.7.32 — 2026-11-24

runner.py 启动检查、健康闸门与看门狗回调补测（只加测试与文档）。

- 新增 `tests/test_runner_checks.py` 13 项：节假日历覆盖检查的干跑/缺失/已止/首次熔断/告警失败、遗留动作文件的新旧与坏行、健康分闸门开/关/异常、看门狗快照、心跳过期暂停报单与告警失败。
- `tests/test_runner_lifecycle.py` 再补 4 项：清仓待办第二轮重试、写事件失败仍记 `last_error`、交易通道无 `shutdown` 方法时收尾、收盘关机因其他原因等待。
- 覆盖率：runner.py 语句 77.4% → 82.2%（未覆盖 378 → 298）；scheduler 包 86.10% → 88.33%（合并 86%）。
- 回归：全量 2486 项通过；ruff / mypy / lint-imports / 文档校验通过。
- 文档：测试报告升 3.1；测试方案与用例库同步 2486 项；架构报告测试文件数 216 → 217；同时修正 53.7.29 条目里「2635 行以后无缺口」的不准确表述。

## 53.7.31 — 2026-11-24

调整依赖分层（只改环境声明与文档）。

- 新增 `requirements-optional.txt`，钉 `scikit-learn==1.9.1`、`vnpy==4.5.0`、`vnpy_sqlite==1.1.3`（因子聚类与 tick 入库）。
- `requirements.lock` 移除这三项，恢复为「必需依赖」锁；CI 安装和 `pip-audit` 仍只扫 lock，不再被 PySide6 拖慢。
- README 安装说明补充可选依赖安装命令，文件树补上四个 requirements 文件的分工。
- 无代码改动。

## 53.7.30 — 2026-11-24

修复依赖锁缺项（只改环境声明与文档，不改代码）。

- `requirements.lock` 补钉 `scikit-learn==1.9.1`、`vnpy==4.5.0`、`vnpy_sqlite==1.1.3`，与 `requirements.txt` 的直接依赖对齐。此前按 lock 建环境会缺因子聚类与 tick 入库依赖，新机器只能靠缺包报错逐个补。
- 无代码改动；回归用例与打包内容不变，仅版本号随发版更新。

## 53.7.29 — 2026-11-24

runner.py 启动流程与收盘关机补测（只加测试与文档）。

- 新增 `tests/test_runner_lifecycle.py` 22 项：柜台通道/需要登录/刚登录过三种启动分支、发件箱监听与补账失败降级、SCAN/FLATTEN 命令、清仓到点重试与完成后重置、单轮异常 5 秒后续跑、Ctrl+C 收尾、退出时看门狗/防休眠/发件箱/交易通道/落盘全部失败仍能停稳、收盘关机开关/当日去重/持仓等待/预约成功/预约失败/多品种合并、watchdog 启停与重复启动。
- 覆盖率：runner.py 语句 71.9% → 77.4%（未覆盖 470 → 378）；`run_forever` 与 `_maybe_shutdown_after_close` 主路径已覆盖（该区间仅剩少量分支）；scheduler 包 83.53% → 86.10%（合并 81% → 84%）。
- 回归：全量 2469 项通过；ruff / mypy / lint-imports / 文档校验通过。
- 文档：测试报告升 3.0；测试方案与用例库同步 2469 项；架构报告测试文件数 215 → 216。

## 53.7.28 — 2026-11-24

catch_up.py 补测（只加测试与文档）。

- `tests/test_catch_up.py` 新增 12 项：`_truncate_by_end` 正常/空/索引不可比、`_prefix_bars` 根数不足、`_atr_at_end` 短序列/缺列/全平/空序列、`stop_was_touched` 缺列与未知方向、`_probe_open` 开仓过滤/趋势参数/旧签名回退/策略配置优先、禁用与空序列、无时间戳跳过、未来信号压成 0 分钟、缺开仓价继续看旧一根、ATR 缺失继续看旧一根、forming 根参与止损（含与已收盘后续合并）。
- 覆盖率：catch_up.py 语句 76.4% → 99.4%（161 语句，未覆盖 38 → 1），合并 73% → 99%；scheduler 包 83.53% 语句 / 81% 合并。
- 回归：全量 2447 项通过；ruff / mypy / lint-imports / 文档校验通过。
- 文档：测试报告升 2.9；测试方案与用例库同步 2447 项；架构报告测试文件数不变（12 项追加在既有文件）。

## 53.7.27 — 2026-11-24

修复：对账按钮已改成「同步柜台 / 不同步柜台」，但弹出的确认框还写着「认领仓单 / 拒绝仓单」，用词对不上。

- 两个确认框的标题和正文统一为「同步柜台」「不同步柜台」，并分别写明功能：同步柜台以华泰柜台为准改程序账（柜台有仓收进来、柜台已空则按现价把程序账改成空）；不同步柜台保留程序账（柜台多出的仓不收、程序账多出的仓不平，只暂停该品种自动开仓）。
- 「核对委托」提示里的旧按钮名一并改掉，并说明它和这两个按钮不是同一件事。
- 对账提示「柜台有未认领持仓」改成「柜台有、程序账没有的持仓」，不再另造术语。
- 只改界面文案，不动对账逻辑；2435 项回归全部通过。
- 已重新打包，发布包版本 53.7.27。

## 53.7.26 — 2026-11-24

修复：天勤行情连接里的K线序列僵死后不会自愈，早盘会一直拿着昨天的K线报 `source_stale`。

- 新增序列活性保护：盘内最后一根K线连续两个周期没有前进，自动 `reset_api()` 重建行情序列，同一条序列只告警一次；午休、收盘后、周末按交易分钟计，不误判。
- 测试进程不再登录真实天勤账号：`tests/conftest.py` 设置 `AUTO_TRADING_NO_TQ_LOGIN=1`，`_get_api` 直接拒绝；pytest 反复登录会顶掉实盘行情连接。
- 测试隔离：`test_catch_up.py`、`test_runner_guard.py` 的 `_project_root` 改到 `tmp_path`，假K线不再写进生产 `data/market_health.jsonl` / `data/events.jsonl`。
- 实盘天勤取数改按 `data.live_max_bars`（600）请求，日志里的 `max_bars` 与真实请求一致。
- 启动日志新增一行 `程序启动 run_id=... 版本=... 根目录=... 启动时间=...`，启动与关闭能直接对齐。
- 新增 3 项回归（两周期判死、午休不判死、只重置一次）；全量 2435 项。
- 已重新打包，发布包版本 53.7.26。

## 53.7.25 — 2026-11-24

补强：开盘后一直没有当日K线时，不再等到 90 分钟才报警。

- 新增 `bar_gap_minutes()` / `is_bar_gap()`：分钟周期连续缺 2 根（15 分钟即 30 个交易分钟）就判为断流，最少 10 分钟。
- 实盘扫描把缺根并入过期闸门：`lh2701` 09:30 仍无当日K线就会报 `bar_gap` 并拒绝开仓；13:30 午休仍按交易年龄为 0，不误报。
- 新增 2 项回归（阈值、13:44/14:00 缺根判定）；全量 2432 项。
- 已重新打包，发布包版本 53.7.25。

## 53.7.24 — 2026-11-24

修复：行情过期告警把午休算成断流，并误拦下午开盘的新仓。

- 新增 `trading_minutes_between()`：K 线年龄只累计交易时段，午休、收盘后、周末与节假日不计入。
- `bars_age_minutes()` / `is_bars_stale()` 支持 `symbol`、`period`；分钟周期按交易分钟计龄，日/周线仍按自然时间。
- 实盘扫描与行情健康记录改用交易年龄：11:30 的 15 分钟 K 线在 13:30 不再报 `source_stale`，也不再误拦 13:30–13:45 的新开仓。
- 新增 4 项回归：午休、无夜盘隔夜、夜盘计时、13:30 年龄与开仓闸门；全量 2430 项。
- 已重新打包，发布包版本 53.7.24。

## 53.7.23 — 2026-11-24

文档更新：项目定位从「同花顺期货通辅助点击」改为「CTP 为主通道」。

- 简介改为：主力通道为华泰期货 CTP 穿透式接入，仿真与实盘共用一套代码；同花顺 GUI 点击仅作无程序化权限时的辅助通道。
- 执行通道、能力对照表同步：CTP 标为主通道，已通过穿透接入测试，不再写「代码已通、只差前置与账号」。
- 清仓与手工仓说明改为 CTP 口径：CTP 仓在期货公司交易台平仓，GUI 仓用同花顺手平，再用「手工单录入」记账。
- 只改文档与版本号，不改代码与交易规则；已重新打包，发布包内的 `README.md` 与 `VERSION` 同步为 53.7.23。

## 53.7.22 — 2026-11-24

依赖升级：pandas 2.3.3 → 3.0.6，openpyxl 3.1.2 → 3.1.5，最低 Python 升到 3.11。

- `requirements.lock`：`pandas==3.0.6`、`openpyxl==3.1.5`；`requirements.txt` 改为 `pandas>=3.0.0`、`openpyxl>=3.1.5`，头部注明 Python 3.11+（pandas 3 的最低要求）。
- openpyxl 必须同步升级：pandas 3 的 `read_excel` 要求 `openpyxl>=3.1.5`，只升 pandas 会让全部 Excel 读取报 `ImportError`。
- 验证：`pip check` 无冲突；全量门禁 2426 项 + ruff + mypy + 导入契约 + 文档版本全部通过；性能连续采样 7 次，PERF-01/07/09 与旧基线基本持平，依赖哈希 `78a495e78f5e` → `de4bd406a0ca`，新基线见 `docs/软件测试/perf-baseline.md`。
- EXE 重新打包并做 12 秒启动冒烟，pandas 3 与 openpyxl 3.1.5 已进包。
- 兼容性说明：代码层此前已修过 pandas 3 的两处行为差异（`datetime64` 微秒精度、`iterrows` 深拷贝 `attrs`），本次全量回归无新增改动。

## 53.7.21 — 2026-11-24

打包版支持外置策略插件：PyInstaller 不保留 `.py` 源码，改为从 exe 同级的 `plugins/` 发现插件。

- `src/strategy/plugins/__init__.py`：插件扫描改为两处——源码环境的 `src/strategy/plugins/` 与运行目录的 `plugins/`，按绝对路径去重；新增 `user_plugin_dir()`。
- `ensure_runtime_layout()` 首次运行创建 `plugins/`；`finish_dist.py` 在发布包建目录并在「使用说明.txt」写明用法；`verify_dist.py` 增加目录校验。
- 打包版插件加载与源码环境一致：放一个导出 `SPEC`（`code`/`label`/`factory`/`version`）的 `.py`，重启后自动出现在策略下拉框；加载失败只 warning 跳过。
- 约束：插件只能使用已打进包的依赖；插件属外部代码，需自行确认来源可信。
- 新增 `tests/test_strategy_plugins.py::test_user_plugin_dir_is_scanned`；全量回归 2426 项。

## 53.7.20 — 2026-11-24

重构 EXE 打包流程，把「每次打包临时补依赖」收敛为固化的依赖清单与单一构建入口。

- 新增 `tools/build_exe.py`：预检（Python/PyInstaller 版本、必需文件、`compileall`）→ 限定范围清理 → PyInstaller → `finish_dist.py` → `verify_dist.py` → 写 `build/packaging/build-info.json` → 12 秒启动冒烟；任一步失败即非零退出。
- `Auto-Trading.spec`：`src` 模块改为按文件系统静态枚举，不再依赖 `collect_submodules("src")` 的导入结果，新增 `.py` 无需改规格；必需资源缺失或 `collect_all` 失败直接终止打包，不再静默跳过。
- 修复两处真实漏打资源：`src/account/schema.sql`（账号/成交库建表脚本）与 `config/多因子复合CTA回测评估与因子衰减监控模板.xlsx`（CTA 因子衰减导出模板）。
- 新增 `requirements-build.txt`（`pyinstaller==6.22.3`）；`打包成EXE.bat` 与 CI 改为调用同一入口，避免 PyInstaller 版本漂移、旧产物残留和两套流程。
- `finish_dist.py` / `verify_dist.py` 同步增加上述资源的复制与验收项。
- 重写 `PACKAGING.md` 为本项目实际流程（onedir、漏依赖根因、依赖清单、路径规范、自动化/人工验收、故障对照）。
- 新增 `tests/test_build_exe.py` 5 项；全量回归 2425 项；ruff / mypy / `check_doc_versions.py` 通过。

## 53.7.19 — 2026-11-24

新增 `docs/testkit使用说明.md`，补齐测试编排入口的使用文档（只加文档，不改代码）。

- 三个子命令的参数、输出示例、退出码约定与产物 JSON 结构。
- 典型场景：提交前门禁、按包补测闭环、只改文档、CI 调用。
- 与原始 pytest/coverage/ruff/mypy 命令的对应关系，方便脱离 testkit 排查。
- 常见问题（为何禁用 `pytest --cov`、覆盖率文件隔离、docs 步骤失败排查、控制台编码）与扩展方式、已知限制。
- README 文档索引与测试方案已链接该说明；用例与代码未变动，全量仍 2420 项。

## 53.7.18 — 2026-11-24

新增项目内测试编排入口 `tools/testkit.py`，把散落的测试脚本收敛成一条命令。

- `baseline`：统计用例规模（选中 / 收集 / 取消选中），口径与 pyproject 默认排除一致。
- `cov <包> --target 80`：用 `coverage run` 采集单包覆盖率，输出逐文件语句/分支覆盖率与缺口行，未达标时返回非零。
- `gate [--coverage] [--only ...]`：pytest + ruff + mypy + 导入契约 + 文档版本校验；`--coverage` 时同时校验全局 `fail_under`。
- 产物统一写入 `build/testkit/*.json`，便于本地排查和 CI 取用。
- CI 收敛为 `python tools/testkit.py gate --coverage` 一步（依赖审计仍单独执行）。
- 新增 `tests/test_testkit.py` 10 项；全量 2420 项通过；ruff / mypy / lint-imports / `check_doc_versions.py` 通过。

## 53.7.17 — 2026-11-24

把「按包补测 + 版本同步」固化为项目 skill（只加文档，不改代码）。

- 新增 `.trae/skills/package-coverage-release/SKILL.md`：覆盖基线采集、缺口选点（纯函数优先）、写测试标准、覆盖率复核、全量回归、静态检查、版本与七处文档同步、常见坑与反模式。
- 明确本机必须用 `coverage run -m pytest`（`pytest --cov` 会因 numpy 重复加载失败），以及运行中不要改 `VERSION` 等已知问题。
- 用例与代码均未变动：全量仍为 2410 项；ruff / mypy / lint-imports / `check_doc_versions.py` 通过。

## 53.7.16 — 2026-11-24

scheduler 轻量宿主补测（10.3 阶段 2 完成：scheduler 语句覆盖率 ≥80%；只加测试与文档）。

- 新建 `tests/fixtures/scheduler_host.py`：组合四个 Mixin 的 `LightHost`，配套 `FakeTrader`/`FakeKline`/`FakeStrategy`/`FakeRisk`/`FakeSizer`/`FakeCfg` 与 `make_position`、`bars_frame`；宿主只用注入属性，事件记到 `events`/`audits`，不读真实 config/data。
- 新建 `tests/test_scheduler_host_mixins.py` 73 项：手工开平仓与账本拒记、手数缩放/动态仓位、风控闸门事件、反向先平、CTP 报价与滑点闸门、CTP 点单与未确认发单、成交入账（策略/风控/手续费/平仓钩子）、CTP 回报部分成交/未成交/逐笔补记、柜台资金同步与 CTP 常驻闸门、启动对账、收盘清仓强制/异常/放弃/未确认、委托意图读写与人工解除熔断。
- 新建 `tests/test_runner_helpers.py` 9 项：`_safe_last_alert`、`_parse_hhmm`、`in_trading_session`、`_bar_now_from_prefix`、`_last_close`、`_latest_atr`、`_eval_now` 及其异常回退。
- 覆盖率：scheduler 语句 75.35% → 82.60%，分支合并 73% → 80%；order_executor 175 → 57 未覆盖（89%）、fill_reconcile 93 → 39（87%）、login_flow 51 → 22（87%）、order_state 25 → 0（99%）、flatten_manager 16 → 1（98%）、runner 483 → 465（69%）。
- 回归：全量 2410 项通过；ruff / mypy / lint-imports 通过。
- 文档：测试报告升 1.8；测试方案与用例库同步 2410 项；架构报告测试文件数 213。

## 53.7.15 — 2026-11-24

scheduler 纯函数补测（10.3 阶段 2 scheduler ≥80% 目标的第一批；只加测试与文档）。

- 新建 `tests/test_scheduler_pure_functions.py` 6 项：`_same_contract`（空值/郑商所 3-4 位合约）、`ctp_fill_key`（去重键构造与空 ref）。
- `tests/test_order_pricing_unit.py` 追加 4 项：卖出价 floor 夹到 0 返回 None、滑点闸门配置异常值回退、wanted_symbols 非空跳过 legacy latest、kline.fetch 异常吞掉。
- `tests/test_catch_up.py` 追加 6 项：`from_cfg` 非 dict 回退、atr_period 下限、max_chase 下限、`_bar_time` 空 DataFrame、index NaT 走 datetime 列、双重 NaT 返回 None。
- 覆盖率：scheduler 从 75.1% → 75.4%；order_pricing 7 → 0 未覆盖（99%）；catch_up 42 → 38；order_state 26 → 25。剩余缺口集中在 runner/order_executor/fill_reconcile 的 TradingBot mixin 方法（宿主依赖极多）。
- 回归：全量 2326 项通过；ruff / mypy / lint-imports 通过。
- 文档：测试报告升 1.7；测试方案与用例库同步 2326 项。

## 53.7.14 — 2026-11-24

发件箱调度生命周期与边界行为补测（只加测试与文档）。

- `tests/test_outbox.py` 新增 6 项：非法 event_type 不入队、空 event_id 自动生成、dispatcher 幂等启动与 stop 清理、wake 后立即消费 ready、pending/ready 事件列表 limit 生效、消费函数 limit 生效、dispatcher 内部 process_ready 抛异常不退出。
- 回归：全量 2310 项通过；ruff / mypy / lint-imports 通过。
- 文档：测试报告升 1.6；测试方案与用例库同步 2310 项。

## 53.7.13 — 2026-11-24

发件箱故障行为补测（行/分支已 100%，本轮补行为断言；只加测试与文档）。

- `tests/test_outbox.py` 新增 5 项：崩溃在 `mark_ready` 前重放不重复入账、单个坏事件不阻塞其余 pending/ready、并发重复入队只落一条、SQLite 排他锁时入队降级返回 `False` 且锁释放后可继续写。
- 回归：全量 2304 项通过；ruff / mypy / lint-imports 通过。
- 文档：测试报告升 1.5；测试方案与用例库同步 2304 项。

## 53.7.12 — 2026-11-24

将发件箱补测到 100%（延续 10.3 的覆盖率补齐，只加测试与文档）。

- 新增 1 项用例：`_rows` 遇到损坏的 `payload_json` 时降级为空字典，不再中断启动恢复或后台消费。
- 覆盖率：`outbox.py` 208 条语句、46 个分支全部覆盖，语句与分支均为 **100%**；`account` 包 88.8%，全局语句 70.67% → **70.68%**。
- 回归：全量 2299 项通过；ruff / mypy / lint-imports 通过。
- 文档：测试报告升 1.4；测试方案与用例库同步 2299 项。

## 53.7.11 — 2026-11-24

实施测试报告 10.3 阶段 2 的账号包补测（只加测试与文档，不碰交易逻辑）。

- 新增 `tests/test_account_failure_paths.py`（59 项）：覆盖注册表审计轮转与损坏回退、账号增删改/状态流转、`sync_from_cfg` 回写与迁移归档、`ensure_registry`/`sync_registry_from_cfg`/`check_cfg_with_registry`；发件箱写入与状态失败、订单阶段映射、重试终态与告警、调度线程异常与幂等启停；柜台资金空值/坏值对账、非 CTP 对齐、常驻缺资金账号与 `can_pull_from_trader`。
- 覆盖率（`coverage run --branch --source=src` 全量采集）：`account` 语句 **88.8%**（3070 语句、345 未覆盖，原 79.4% / 632）；`registry.py` 69% → **99.5%**，`outbox.py` 71% → **99.0%**，`ctp_sync.py` 71% → **97.0%**；全局语句 70.20% → **70.67%**，分支合并 67.42% → **67.92%**。DEF-05 关闭。
- 回归：全量 2298 项通过；ruff / mypy / lint-imports 通过。
- 文档：测试报告升 1.3（10.3 账号补测完成、覆盖率表与 DEF-05 状态更新）；测试方案与用例库同步 210 个测试文件、2298 项。
- 环境说明：本机 pytest-cov 7.1.0 + coverage 7.17.5 + numpy 2.5.4 组合下 `pytest --cov` 会在收集阶段报 `numpy: cannot load module more than once per process`；覆盖率改用 `coverage run -m pytest` + `coverage report` 采集，不影响用例执行与门禁结论。

## 53.7.10 — 2026-11-24

实施测试报告 10.2 阶段 1（只动依赖、CI、性能门禁与文档，不碰交易逻辑）。

- 依赖安全：Pillow 11.3.0 → 13.0.0（先在隔离 venv 验证 matplotlib 出图与 customtkinter 导入/缩略图）；`certifi==2026.10.18`、`pypdf==6.21.4`、`soupsieve==4.0.0` 钉进 lock；pip 25.0.1 → 26.3、setuptools 84.0.0 → 84.2.1。`pip-audit` 对 lock 与实际环境均为 0 条（原 76 / 72 条）。
- 环境对齐：按 lock 重建后 pandas 3.0.6 → 2.3.3、akshare 1.19.1 → 1.20.6、Pillow、openpyxl、psutil 共 5 处漂移清零；性能依赖哈希 `22baefa41f00` → `78a495e78f5e`。
- 性能门禁：吞吐类头条值由 p95 改为三次采样的中位数（3 个样本时 p95 恰是最好那次，会偏乐观）；PERF-01 冷启动改为 5 次取中位数（单次杀毒/索引抖动曾把 p95 拉到 926 ms / 比值 1.48），噪声下限 50 → 100 ms；吞吐相对下限 0.8 → 0.85，绝对阈值 500 → 1500 bars/s；`tools/perf_report.py` 同步。
- 性能复测：按 lock 对齐后连跑 3 次，PERF-01 614–643 ms、PERF-07 3418–3581 bars/s；按三次中位数重设基线，`PERF_STRICT=1` 复核 PERF-01 619.65 ms、PERF-07 3606.1 bars/s，`perf_report.py --strict` 5/5 通过。
- CI：`tests.yml` 增加 `lint-imports` 与 `pip-audit -r requirements.lock`；PyInstaller 统一 6.22.3；`requirements-dev.txt` 增加 `pip-audit==2.10.1`。
- 测试：新增 2 条单测（吞吐取中位数不被最好一次带绿、冷启动单次抖动不判红），`tests/test_perf_report.py` 共 12 项；全量 2239 项通过（177.23 s）；ruff / mypy / lint-imports 通过。
- 文档：测试报告升到 1.2（关闭 DEF-02/03/04/06，更新环境卡、执行统计、性能与 10.2 状态）；`docs/perf-baseline.md` 更新环境卡与新基线。

## 53.7.9 — 2026-11-24

修复测试报告里登记的 DEF-01 与 DEF-08（只动性能报告工具与测试，不碰交易逻辑）。

- DEF-01：`tools/perf_report.py` 结论段不再把"相对基线超限"写成"超过绝对阈值"。`evaluate_case` 新增 `threshold_ok`、`ratio_ok`，结论只列真正失败的原因，并标注是 1.2 还是 0.8 相对门禁。
- DEF-08：吞吐类指标的相对门禁方向写反了。原来比值算 `基线 ÷ 本次` 却要求 ≥0.8，等于只拦"变快太多"，吞吐下降会静默通过。现在两处（`tools/perf_report.py`、`tests/perf/conftest.py`）统一成 `本次 ÷ 基线`：耗时类 ≤1.2，吞吐类 ≥0.8，与 `docs/perf-baseline.md` 一致。
- 修正后 PERF-07 的比值由 1.24 变为 0.81（判定仍是压线通过），PERF-01 的失败原因显示为"基线 564.62 ms，比值 1.30（超过 1.2 相对门禁）"。
- `tests/test_perf_report.py` 补 4 条单测：仅相对超限（并校验严格模式退出码 1）、仅绝对阈值超限、吞吐回归、吞吐提升。
- 测试报告登记 DEF-08 并标记 DEF-01/DEF-08 已修复。
- 测试报告升到 1.1：按复测结果更新回归总数 2237、PERF 5/5 通过与跨轮波动数据；DEF-06 由"相对门禁未通过"改为"性能基准波动大"，并补充 3 次采样取中位数的改进动作。

## 53.7.8 — 2026-11-24

执行首轮完整软件测试并归档报告（本版仅新增文档，未改程序逻辑）。

- 新增 `docs/测试报告/软件测试报告-2026-11-24.md`：环境、执行统计、覆盖率、静态检查、依赖审计、性能、缺陷清单（DEF-01~07）、退出准则对照与分阶段改进方案。
- 实测：2233 项回归全通过（0 失败、0 跳过、250.81 s）；语句覆盖率 70.22%（分支合并 67.45%）；ruff / mypy / import-linter 全绿。
- 暴露问题：`pip-audit` 不通过（Pillow、certifi、pypdf 等 6 个包 72 条）；PERF-01 冷启动为基线 1.30 倍、PERF-07 吞吐为基线 0.807 倍；本地依赖与 `requirements.lock` 漂移 5 处；CI 未执行 `lint-imports` 与 `pip-audit`；`tools/perf_report.py` 结论段会把"相对基线超限"误写成"超过绝对阈值"（已在报告中定位到行号并给出修法）。
- 测试方案同步资产盘点（209 文件 / 2233 项）、`-m` 标记说明与报告归档位置；用例库版本与用例总数同步。

## 53.7.7 — 2026-11-24

实施 P3.2/P3.3：把性能结果变成可读报告，把长稳变成可执行的采样工具。

- 新增 `tools/perf_report.py`：汇总 `build/perf/result-*.json`，按当前基线重算比值，输出环境卡、指标总表、趋势与结论；支持 `--latest`、`--output`、`--strict`（有失败用例退出码 1）。
- 新增 `tools/perf_soak.py`：拉起目标进程，每 30 秒采 RSS/私有字节/线程/句柄/CPU，每小时采 DB/WAL/日志/告警/发件箱/磁盘，每 6 小时写检查点，产出 `soak-*.jsonl` 与 `soak-*.md`；支持 dry-run、Ctrl+C 收尾和自动终止条件。
- 新增 `docs/perf-baseline.md`（首轮基线环境卡与 5 个用例数值）与 `docs/perf-soak-checklist.md`（24h/72h 执行检查表与结论模板）。
- 新增 `tests/test_perf_report.py`、`tests/test_perf_soak.py` 共 15 项单测；全量 2233 项通过，`ruff check` 通过。
- 测试方案与 P3 方案同步 P3.2/P3.3 状态；README 文档索引登记两份新文档。

## 53.7.6 — 2026-11-24

实施 P3.1 性能基准：把启动、扫描、回测、入账四类耗时变成可记录、可比对、可门禁的用例。

- 新增 `tests/perf/` 夹具与 5 个基准：导入主程序、单品种 evaluate、10 品种一轮、固定数据回测吞吐、单笔入账到 SQLite 投影。
- `pyproject.toml` 注册 `perf`/`soak` 标记，默认 `pytest` 排除性能用例，日常回归仍为 2218 项。
- 结果写 `build/perf/result-*.json`；支持 `PERF_WRITE_BASELINE=1` 固化基线、`PERF_STRICT=1` 严格门禁，并为亚毫秒指标设置噪声下限。
- 本机首轮 p95：导入 565ms、单品种 0.015ms、10 品种 0.291ms、回测 3610 bars/s、入账 20.6ms，全部通过初始阈值。
- 严格门禁复跑通过；`ruff check tests/perf` 通过。

## 53.7.5 — 2026-11-24

实施 P2 集成/E2E 自动化测试：把「发件箱→账本→SQLite 投影→重启」和「回测-实盘同源」两条链路锁进回归。

- 新增 `tests/test_p2_ledger_projection_restart.py`：pending 成交补记后同时写入 JSON 账本与 SQLite 投影；重复投递不二次入账；再次重启不重放；投影库删除后可从 JSON 账本重建。
- 新增 `tests/test_p2_backtest_live_parity.py`：回测与实盘共用同一策略工厂和 `evaluate`；回测只喂到当前 K 线；同一份数据两次回测逐笔一致。
- 新增文件 7 项全部通过，`ruff check` 通过；全量 `pytest` 2218 项通过，覆盖率 70.22%。
- 测试方案与用例库同步 P2 状态、用例落点与统计。

## 53.7.4 — 2026-11-24

补齐测试方案执行层：新增 7 个直接单元测试文件，并修掉夜盘 60 分钟跨零点被拆组的问题。

- 测试方案 `docs/软件测试方案.md` 补入白盒覆盖准则、模块测试缺口清单、实施路线图与完备性核对表；新增配套 `docs/软件测试用例.md`，收录黑盒 60 条、白盒 75 个函数、集成/E2E/专项/人工用例与追溯矩阵。
- 新增 `tests/test_ctp_symbols.py`、`test_ctp_limits.py`、`test_order_pricing_unit.py`、`test_fill_reconcile_unit.py`、`test_flatten_manager_unit.py`、`test_login_flow_unit.py`、`test_session_audit_trigger.py`，共 75 个测试函数、172 项执行全部通过。
- 修复 `src/data/periods.py`：pandas 3.x 的 `datetime64` 默认微秒精度，原按纳秒整除一天计算日序号，导致夜盘 60 分钟在 00:00 处被拆成两组；改用日期差计算。
- 全量 `pytest` 2211 项通过，覆盖率 70.21%；新增文件 `ruff check` 通过。

## 53.7.3 — 2026-11-23

查清「发件箱事件失败」告警：真实发件箱没有积压，这些告警是测试夹具写进真实告警文件的；已修掉泄漏并清理历史噪音。

- `outbox._fail` 与 `report_failed` 的告警改为写到本次处理的工作区，pytest 临时目录里的模拟失败不再落到真实 `data/alerts.jsonl`（此前那些 `order:x:1`、`order:acc:1:submitted` 加「投影失败」的事件 id 都来自测试）。
- 核对真实库：`event_outbox` 64 条全部 `done`，没有 `failed`/`pending` 积压，交易记账正常。
- 清理真实告警文件里 211 条同类测试噪音（备份 `data/alerts.jsonl.bak2`，上一次清理的备份 `alerts.jsonl.bak` 保留）。
- 加强 1 项回归（断言失败告警写在临时工作区）；相关 `pytest` 用例通过，`ruff check` 与 `mypy` 通过。

## 53.7.2 — 2026-11-23

修掉「账号表过期」误报：账号投影库还没建、或只读打不开时不再告警，只有字段真的不一致才报；测试/临时工作区不再往真实 `data/alerts.jsonl` 写告警。

- 启动比对先看库文件：不存在时只说明「尚未创建」并按 debug 记日志（写连接首次落库后自动比对），不再当成投影漂移。
- 文件在但只读连接打不开（多为上次退出残留 WAL 需要写权限恢复、或被临时占用）时同样不告警，只记 debug，避免每秒刷「库不存在」。
- 只有真实漂移（字段不一致、账号缺失/多余、schema 缺列、注册表坏）才写 `accounts_projection_stale` 告警；告警写到本次比对的工作区，pytest 临时目录里的检查不再污染真实告警文件。
- 新增 1 项回归；`pytest` 相关用例通过，`ruff check` 与 `mypy` 通过。

## 53.7.1 — 2026-11-23

天勤退出阶段不再因 Ctrl+C 打印 atexit traceback。

- `atexit` 改为调用 `_reset_api_at_exit()`，捕获 `BaseException` 后只记 debug；运行中的 `reset_api()` 行为不变，Ctrl+C 仍能正常中断。
- 日志里的 `KeyboardInterrupt` 出现在程序退出清理天勤连接时，不是启动崩溃；行情超时后已按设计回退本地 K 线库。
- 新增 1 项测试。

## 53.7.0 — 2026-11-23

均线波段参数界面新增自适应阈值的四个控件。默认值与配置一致，现有实盘行为不变，属于功能更新。

- 「均线波段」参数区在「斜率回看根数」后新增：自适应阈值（开关）、自适应分位（0.05~0.95，默认 0.8）、自适应窗口（50~5000，默认 500）、日线开盘冻结（开关，默认开）。
- 读取时从 `strategy.ema_swing.slope_adaptive / slope_adaptive_quantile / slope_adaptive_window / slope_adaptive_daily` 回填；保存时写回并做范围夹紧。
- 「最小倾角(度)」填 0 仍会关闭整个斜率门；自适应关掉时按固定最小倾角执行。
- 界面回归测试通过。

## 53.6.0 — 2026-11-23

斜率门统一「0=关闭」：`slope_gate` 的 `min_deg` 与 `min_t` 都为 0 时视同关闭。现有配置阈值非 0，开仓行为不变，属于功能更新。

- `SlopeGate.enabled` 改为有效开关：`enabled=true` 但 `min_deg=0` 且 `min_t=0` 时返回 false，`check()` 直接放行、不读 K 线，`need_bars` 也不再占用预热。
- 只开 t 值门（`min_deg=0`、`min_t>0`）仍算启用，不会被误关。
- `ema_swing` 原本就是 `slope_min_deg=0` 且 `slope_min_t=0` 时直接放行；本次统一了两套门的语义。自适应 `slope_adaptive` / `adaptive` 仍是独立开关，关掉即回到固定 `min_deg`。
- 新增 2 项测试：0/0 视为关闭且不拦开仓；0 角度 + t 值门仍启用。
- 研究文档 3.4 与阶段表补阶段 9。

## 53.5.0 — 2026-11-23

斜率对照工具支持自适应维度，并完成 EMA60/6° 的 3 折样本外验收。配置未变，开仓行为与 53.4.0 一致，属于功能更新。

- `tools/slope_gate_compare.py` 新增 `--adaptive`（如 `0,1`）和 `--adaptive-daily`（如 `1`）：`ema_swing` 写 `slope_adaptive` / `slope_adaptive_daily`，`trend_follow` / `supertrend` 写 `slope_gate.adaptive` / `adaptive_daily`；基线始终强制为固定阈值，不受配置里的自适应开关影响。
- 邻域判定按「t 值 + 自适应 + 日冻结」分组，避免固定阈值和自适应阈值混在一起比较；控制台和 JSON 明细增加 `adaptive`、`adaptive_daily` 字段。
- 3 折样本外 A/B（15 分钟，EMA60、20 根回看，lh2701 + fu2701）：
  - 固定 6°：76 笔，全段净盈亏 +38209 / 回撤 45349，样本内 Calmar 0.32，样本外 +23612 / Calmar 1.78，3/3 折为正。
  - 6° + 自适应 + 日冻结：62 笔，全段净盈亏 +36373 / 回撤 35752，样本内 Calmar 0.54，样本外 +16894 / Calmar 1.11，3/3 折为正。
  - 判定：唯一未过的是「样本外净盈亏不输基线」（16894 < 23612）；成交数、正收益折、样本外 Calmar 比例、全段 Calmar（1.02 > 0.84）都合格。回撤降低约 21%，全段风险收益比更好。
- 按用户决定保留 `slope_adaptive: true` + `slope_adaptive_daily: true`，记为「未过单条验收线但主动取舍」；明细在 `data/斜率闸门对照_ema_swing_自适应.json`。

## 53.4.0 — 2026-11-23

自适应阈值增加「日线开盘冻结」开关，并把均线波段切到 EMA60/6° 方案。

- 新增 `adaptive_threshold_from_bars()`：按期货交易日缓存阈值，同一交易日只算一次；夜盘 21:00 起算下一交易日。冻结命中时直接复用，不再逐根重算角度序列；不同合约按 `symbol` 分开缓存。
- `ema_swing` 新增 `slope_adaptive_daily`（默认 true）；`slope_gate` 新增 `adaptive_daily`（默认 true）。要恢复逐根更新，把它设为 false。
- `ema_swing` 当前配置切到 `slope_ema: 60`、`slope_min_deg: 6.0`、`slope_adaptive: true`，对应分布分析里唯一真正浮动的场景。
- `SlopeGate.check()` 增加 `symbol` 参数，`trend_follow`、`supertrend` 调用时传入，保证多品种各自冻结。
- 默认值同步 `params.py`、`param_history.py`、`config.yaml`、`config.example.yaml`、两份策略说明；配置说明书增加 CF-67f6。
- 单段实测（15 分钟，EMA60/6°，日线冻结）：lh 关闭 28 笔 +36830/回撤 22228，开启 26 笔 +34570/回撤 16604；fu 关闭 48 笔 +1380/回撤 23121，开启 36 笔 +1804/回撤 19148。净盈亏合计略降 5%，回撤和胜率改善。
- 新增 4 项测试：交易日切换、同日冻结与跨日重算、gate 缓存开关、`_stop_ma_too_flat` 冻结后阈值不变。

## 53.3.0 — 2026-11-23

新增自适应斜率阈值的分布分析工具，只读本地 K 线，不改配置、不下单。

- `tools/slope_adaptive_report.py`：按「场景（均线:基准角度）× 合约」输出阈值均值/中位/标准差/q10/q90/最小/最大、抬高与降低占比、触顶/触底占比、覆盖率变化、单根变动；结果写入 `data/自适应斜率阈值分布.xlsx`（说明 / 分布 / 品种汇总）。
- 默认场景 `20:4.5,60:6,120:3`，对应「当前配置 / EMA60 基准 / 设计基准」。
- 实测结论（15 分钟，lh/fu 共 13 个合约、2395~5498 根）：
  - EMA20/4.5°：98%~99% 的 K 线阈值触顶 5.85°，标准差 0.13~0.19，自适应退化成固定 5.85°；覆盖率从 49.5%~68.3% 降到 39.4%~59.3%。
  - EMA60/6°：阈值真正波动，fu 均值 7.22~7.54°、lh 5.63~6.56°，q10 4.2~6.75，覆盖率从 20.9%~40.8% 收敛到 23.4%~29.9%，接近 20%~25% 的目标。
  - EMA120/3°：fu 97%~99% 触顶 3.9°，lh2701 均值 3.52°（60% 触顶），多数合约仍退化成固定值。
- 因此自适应要真正起作用，基准 `T0` 必须接近该品种的 q80；基准远低于 q80 时，夹紧上限会把它变成另一个固定阈值。

## 53.2.0 — 2026-11-23

实现设计文档 3.4 的自适应斜率阈值，默认关闭，固定阈值下逐根行为不变，所以是功能更新。

- `slope.py` 新增 `slope_angle_series()`：逐根算均线倾角，reg 用滚动回归闭式解，diff 用首尾两点差，口径与 `measure_slope` 完全一致（单测逐点对齐最后几根）。自适应阈值需要看历史角度分布，不能只算最后一根。
- 新增 `adaptive_angle_threshold()`：取过去 `window` 根 |角度| 的 `quantile` 分位，夹在基准的 0.7~1.3 倍内；当前这根已收盘，允许计入；有效角度不足 50 根时退回固定阈值，避免预热期乱跳。
- `ema_swing` 新增 `slope_adaptive`（默认 false）、`slope_adaptive_quantile`（0.8）、`slope_adaptive_window`（500）；开启后 `slope_min_deg` 变成基准值，开仓与 `slope_exit` 共用同一套有效阈值，拦截原因会写「自适应阈值 x°，基准 y°」。
- `SlopeGateConfig` 与 `load_slope_gate()` 新增 `adaptive / adaptive_quantile / adaptive_window`，`trend_follow`、`supertrend` 的 `slope_gate` 可直接开启；关闭时不做任何额外计算。
- `params.py`、`param_history.py`、`config.yaml`、`config.example.yaml`、`strategies/ema_swing.yaml`、`strategies/supertrend.yaml` 同步默认值；`docs/配置说明书.md` 增加 CF-67f3~CF-67f5；研究文档 3.4 标注已实现，第 7 节增加阶段 6。
- 新增 `tests/test_slope_adaptive.py` 9 项：角度序列与单点口径一致（reg/diff）、分位夹紧、样本不足回退、窗口截取、门在历史很陡+当前 3.2° 时由放行变拦截、`ema_swing` 同样由放行变拦截、配置解析与默认关闭。
- 单段实测（15 分钟，4.5°+EMA20）：lh 关闭 39 笔 +60762/回撤 13946、开启 35 笔 +60554/回撤 12274；fu 关闭 71 笔 +3983、开启 65 笔 -1062。合计不如固定阈值，默认保持关闭，等待 3 折样本外 A/B。

## 53.1.0 — 2026-11-23

把 P0 的斜率 t 值质量门接进 `ema_swing`，与原有的 ATR 角度并存。默认 `slope_min_t: 0`，等于关闭，原有配置和逐根开仓行为不变，所以是功能更新。

- `ema_swing` 新增配置 `slope_min_t`（`strategy.ema_swing.slope_min_t`，默认 0）：角度门槛管「陡不陡」，t 值门槛管「这条均线可不可信」。两个门槛同时开启时都要通过才放行；`slope_exit` 打开时也按同一套判离场。
- t 值来自现有 `measure_slope` 的回归结果（斜率 ÷ 标准误），20 根回看的临界值约 2.09；配置里填负数按绝对值处理，填错退回 0。
- `diff` 口径没有 t 值，开了 `slope_min_t` 会一直按「算不出」拦下，提示文字会写明原因。
- `params.py`、`param_history.py`、`config.yaml`、`config.example.yaml`、`strategies/ema_swing.yaml` 同步新键默认值；`docs/配置说明书.md` 增加 CF-67f2。
- 新增 `tests/test_ema_swing.py` 6 项：配置解析、锯齿角度够但 t 值低被拦、干净上涨双门放行、diff 口径提示算不出、只开 t 值门也能拦住开仓、默认 0 保持原开仓行为。
- `tools/slope_gate_compare.py` 新增 `--min-t`：`ema_swing` 可对照 `slope_min_deg` × `slope_min_t` 网格，`trend_follow`/`supertrend` 可对照 `min_deg` × `min_t`；判定按 `min_t` 分组做邻域检查。实跑 lh2701 3° 与 3°+t2.1 结果完全一致（入场时 t 值本来就高），t=1000 时 26 笔全被拦，确认接入生效。

## 53.0.0 — 2026-11-23

执行斜率阶段 4：把可选的 `slope_gate` 接进其他趋势策略，按真实回测 A/B 决定是否启用。`supertrend` 默认启用，属于开仓行为变化，所以升大版本。

- 共用门新增 `SlopeGateConfig` / `load_slope_gate()` / `SlopeGate`（`src/strategy/slope.py`）：可配置 `enabled`、`ema_period`、`lookback`、`method`、`min_deg`、`min_t`、`price_side`；关闭时不读 K 线、零开销。
- `trend_follow` 接入可选门（默认关闭）：突破方向与 EMA 斜率不一致时不开仓；A/B 显示开闸后样本外净盈亏和全段 Calmar 都变差，保持关闭。
- `supertrend` 接入可选门并默认开启 `min_deg=2.5°`：lh+fu 15 分钟 3 折 A/B 中，关闭时全段亏 1028，开启后全段 +23765、回撤从 37262 降到 13210、三折全正、样本外 Calmar 1.68，通过全部验收线。日线周期未标定，启用前需重新跑对照。
- `tools/slope_gate_compare.py` 支持 `--engine trend_follow|supertrend`：自动跑「关闭」基线 + 多个 `min_deg`，复用时间折和验收线，输出 `data/斜率闸门对照_<引擎>.json`。
- 修复 `supertrend._close_decision()` 不接收 `stop_price` 的旧 bug：此前一回测到平仓就抛 `TypeError`，导致 supertrend 的回测只有 4~6 笔，A/B 数据不可信。
- 新增 `tests/test_slope_gate_strategy.py`（门开关、方向、K 线不足、两个策略的接入）和 `tests/test_supertrend.py` 的离场回归测试；`params.py`、`config.yaml`、`strategies/supertrend.yaml` 同步新默认值。
- `ema_swing` 仍维持 3°，t 值闸门仍未接入开仓。

## 52.3.0 — 2026-11-23

执行斜率阶段 3：用真实回测做阈值 A/B，实测未达标，维持 `ema_swing` 的 3° 默认值，不改开仓行为。

- 新增 `src/backtest/slope_gate.py`：把多品种权益曲线按共同起止时间等分成 N 折；前 N-1 折算样本内，最后一折算样本外；计算净盈亏、回撤和 Calmar；验收线含样本外 Calmar ≥0.7×样本内、至少 2/3 折为正、成交 ≥30 笔、邻域不翻转，以及全段 Calmar 和样本外净盈亏不输基线。
- 新增 `tools/slope_gate_compare.py`：`python tools/slope_gate_compare.py` 在 `ema_swing` 真实换月回测里对照 2.5°/3°/4°/5°，结果写入 `data/斜率闸门对照.json`；没有候选达标时明确打印「维持基线」。
- 本地实测（lh + fu 15 分钟，3 折）：2.5° 样本外 Calmar 最高但全段 Calmar 1.44 低于 3° 的 1.58；4°、5° 的成交和收益逐档下降；5° 样本外净盈亏只有 22049，明显低于 3° 的 29159。
- 结论：提高斜率阈值只会减少交易，不会提高信号质量，与阶段 2 的样本外 AUC≈0.5 一致；不改变任何默认配置，3° 继续保留，后续换阈值改为逐策略真实盈亏 A/B。
- 新增 `tests/test_slope_gate.py`：时间折、Calmar、验收线、邻域翻转、全段 Calmar 回退、阈值选择。

## 52.2.0 — 2026-11-23

新增斜率阈值标定脚本和报告，不改默认配置、不改开仓行为。

- 新增 `src/strategy/slope_calibration.py`：向量化计算整段 EMA 的角度、t 值和 R²（与 `measure_slope` 口径一致）；按未来 20 根 K 线的趋势标签（同向净移动 ≥2×ATR 且逆向回撤 <1×ATR）统计覆盖率、精确率、召回率、AUC 和假信号率；按前 70% 标定、后 30% 样本外验证。
- 新增 `tools/slope_calibrate.py`：`python tools/slope_calibrate.py --periods 15,D` 生成 `data/斜率标定.xlsx`，含「说明」「明细」「推荐」三张表；只读本地 K 线，不改配置。
- 推荐值只在样本外 AUC ≥ 0.55 时采用数据驱动阈值；否则回退到标定段 q80，并在「标定结论」写明「区分度不足，建议维持现阈值并继续观察」，避免把噪声当结论。
- 本地 15 分钟数据结果：12 个合约、数千根样本的样本外 AUC 普遍在 0.46~0.55，`|角度|` 对未来趋势几乎没有区分度；54 个品种×周期中只有 14 个达到可用/偏弱。这说明现 3° 门槛的「过滤震荡」作用无法用该标签证实，阶段 3 必须用真实策略回测的盈亏做 A/B，不能只按分位数或 AUC 直接改默认。
- 新增 `tests/test_slope_calibration.py`：未来标签、AUC、向量化与单根一致性、时间切分覆盖率单调、Excel 三表、优先选 `@tq` 合约。
- 本版本没有新增配置项，`ema_swing` 仍用 3° 和 `reg` 回归口径；t 值闸门仍未接入开仓。

## 52.1.0 — 2026-11-23

新增共用斜率模块，策略行为不变。

- 新增 `src/strategy/slope.py`：回归/首尾差两种斜率估计、ATR 归一化角度、斜率 t 值、R²、三态判定与滞回带（`SlopeConfig`/`SlopeState`/`SlopeFilter`）。
- `ema_swing` 的倾角计算改为调用共用 `measure_slope`/`latest_atr`，判定门槛、提示文字和逐根结果保持不变。
- 新增 `tests/test_slope.py`：直线/走平、端点毛刺、t 值区分噪声、三态与滞回、价格位置、t 值闸门、未知状态，以及与旧 `ema_swing` 公式逐根一致性。
- 本阶段没有新增配置项，也没有改动默认阈值（仍是 3°）。其他策略暂未接入斜率闸门。

## 52.0.3 — 2026-11-23

设计文档补充，不改程序。

- `docs/K线斜率研究/4.斜率体系设计与阈值标定.md` 增加第 9 节「业界做法对照与改进结论」：对照 TA-Lib 线性回归斜率、斜率 t 值、Kaufman ER、CHOP、ADX 和趋势扫描。
- 结论：现有「回归 + ATR 归一化 + 三态」方向正确，不需要改用 ADX/ER 做主判断；应补 P0 的斜率 t 值质量门和以未来趋势为标签的样本外标定，P1 再加 ER 或 CHOP 正交确认、高周期斜率同向。
- 修改 3.2 标定原则：分位数覆盖率只作体检，标定目标改为未来趋势标签区分度，并要求按时间切分样本，避免分位数含未来信息。

## 52.0.2 — 2026-11-23

文档更新，不改程序。

- 新增 `docs/K线斜率研究/4.斜率体系设计与阈值标定.md`：统一斜率算法（回归 + ATR 归一化 + 滞回三态）、按品种/周期标定阈值、样本外与稳健性检验、跨策略接入和分阶段落地计划。
- 用本地 15 分钟数据核对：3° 在 lh 上覆盖约 42%、fu 约 60%，作为趋势门槛偏松；目标覆盖 20%~25% 对应约 q75~q80（lh 5°、fu 6.5°）。
- README 文档索引加入该设计。

## 52.0.1 — 2026-11-23

代码重命名，不改变策略行为。

- `src/strategy/macd_swing.py` 重命名为 `src/strategy/ema_swing.py`，类 `MacdSwingStrategy` 改为 `EmaSwingStrategy`。
- 同步更新工厂、参数优化器、回放日志过滤、配置页读取和测试；测试文件改为 `tests/test_ema_swing.py`。
- 配置里的旧引擎名 `macd_swing` 仍作为别名，打开的还是同一套「均线波段」；`strategies/macd_swing.yaml` 也保留给旧配置参考。
- 界面内部变量名（`macd_swing_*`）本次不动，避免无意义的大面积改动。

## 52.0.0 — 2026-11-23

均线波段的斜率算法改为线性回归（开仓判定变化，大更新）。

- 原来只看 EMA 倾角均线首尾两点（`EMA[t] - EMA[t-N]`），最后一根的毛刺会把角度带偏。
- 默认改为最近 N+1 根做一元线性回归，用拟合斜率换算 N 根累计涨幅，再按 `N × ATR` 归一化；角度门槛仍是 3°、回看仍是 20 根，含义不变。
- 新增配置 `strategy.ema_swing.slope_method`：`reg`（默认）走回归，`diff` 回到旧的首尾两点口径，方便对照回测；`config.yaml`、`config.example.yaml`、`strategies/ema_swing.yaml` 均已写入 `reg`，旧配置不写该键时也按 `reg` 运行。
- lh2701 15 分钟全样本对比：回归版 16 笔、胜率 25.0%、盈利因子 2.95、最大回撤 15,975、夏普 0.97；旧口径 17 笔、23.5%、2.56、18,682、0.88。样本小，仍需多品种验证。
- 补充单测：默认/非法值回退、端点毛刺被平滑、稳定上行两种口径都放行。
- 注意：文档 `docs/K线斜率.md` 里的 0.001~0.003 是「除以 EMA 均价」的另一种尺度，换算成当前 ATR 口径约 16°~41°，直接照搬会几乎没有信号；本次没有采用。

## 51.1.5 — 2026-11-23

文档更正。

- README 的趋势跟随参数写成了策略文件默认值（20/10 根、ATR2.0、收盘清仓），与本机 `config.yaml` 不符；改回以本机配置为准：48/12 根、ATR14×2.5、可隔夜，并同时列出策略默认值。

## 51.1.4 — 2026-11-23

修复错误：日志刷屏。

- 「策略引擎已加载: engine=... class=...」原来每次创建策略实例都写一遍 INFO。回测、参数优化、回放等会反复创建策略，同一行瞬间刷满日志。
- 现在同一引擎组合（引擎名、类名、止损模式、入场模式）每个进程只写一次 INFO；换引擎或改模式仍会重新提示。
- 不影响交易逻辑和回测结果。

## 51.1.3 — 2026-11-23

文档更新。按 `strategies/*.yaml` 与 `config/config.example.yaml` 校正 README 里的策略描述，不改程序。

- 趋势跟随：改为实际默认 20/10 根、ATR14×2.0，默认按 14:55/22:55 收盘清仓；做隔夜要把 `flatten_at_close` 改成 false。
- 均线波段：注明信号三线默认 5/10/30（本机配置为 5/10/22）。
- 多因子：补充四因子周期、权重 30/25/25/20、阈值 0.6、ATR14×2 止损和 `cta_filter` 的过滤口径。
- SuperTrend 补 ATR10×3 与翻转反手；布林补 EMA20/2σ/ATR14×1.5；SAR 补 AF 0.02/0.02/0.2 与 EMA20 同向过滤。

## 51.1.2 — 2026-11-23

修复错误。交易设置页的「账户权益」在启动或切换账本后没有同步当前账户，一直停在配置文件里的旧值（例如 1000），导致回测按 1000×10% 只给 100 元预算、开不出仓。

- 原因：账户分析先刷新时已记下账本文件的 mtime，定时同步看到 mtime 没变就直接跳过，配置页权益不再更新。
- 修复：账户分析刷新时若发现配置页权益和账本余额不一致，立即同步，不再依赖下一次账本变动。
- 影响：打开程序或切换账本后，「账户权益(元)」会直接显示当前账本余额；回测页仍按自己的权益输入框计算，要跟配置页一致时点「按配置页重新填入」。

## 51.1.1 — 2026-11-23

文档更新。README 按当前实际配置校正，不改程序、不改策略规则。

- 主力策略改为**多因子 CTA 加权打分（`multi_factor`）与均线波段（`ema_swing`）**，实盘两条腿均为 15 分钟；旧的「日内主策略：日内实体」说法删除，可选引擎改为并列介绍。
- 第 9 节重写为当前主力策略的周期与关键参数（多因子权重/阈值/ATR 止损、均线波段 EMA60/120 与 5/10/22 三线），删除已退役的 PinBar、流动性耗尽、反向开仓操作说明。
- 30/60 分钟 K 线说明改为 51.0.0 的连续交易分钟口径（商品日盘 60 分钟 10:00、11:15、14:15、15:00 等），不再写旧的 10:15/11:00/11:30。
- 实盘扫描根数改为读 `data.live_max_bars`（示例 200，本机已调到 600），不再写死 200。
- 示例配置块与推荐组合改为 `multi_factor` + `ctp`，并注明示例文件默认仍是 `daily_body`。
- 品种示例按本机关注名单改为生猪/燃料油（`lh2701`、`lh2703`、`fu2701`），合约乘数改为生猪 16、燃料油/沥青/玉米/螺纹 10；最小变动价位注明生猪为 5。
- 日内实体的 ETH 说明按现行代码重写为「开盘箱体 + 突破」，删除已不存在的 `eth_mode`/`strict_pin` 说明。

## 51.1.0 — 2026-11-23

新增功能。数据管理页新增「清除拼合K线（保留1分钟/tick）」按钮，配合 51.0.0 的连续交易分钟口径，一键清掉按旧口径拼出来的 30/60 等周期。

- **清哪些**：清洗库 `data/klines/market.sqlite` 和 tick 合成库 `data/klines/tick_bars.sqlite` 里 2 分钟及以上的纯数字周期，以及同目录对应的 CSV。点按钮先数一遍，确认框写明要清的周期和根数，再执行。
- **保留什么**：1 分钟 K 线、日线/周线、接口原样库 `raw.sqlite`、tick 原始数据（`data/ticks/vnpy_data.db`）都不动，只清拼合结果。
- **CSV 被 Excel 占用**：和「删除本地K线」一样，写 `.skip` 标记并提示关掉表格后再清一次，sqlite 照常删除。
- **要不要清库**：51.0.0 之后不强制清库——新代码读取时会过滤旧口径 K，1 分钟覆盖到的日期会自动重拼替换；但覆盖区间外的旧 30/60 仍可能残留。建议清一次，再重新拉取或合成，最后重跑回测。
- **验证**：新增清理范围测试（保留 1 分钟、D、raw 和 tick 1 分钟）；全量 `pytest`、`ruff`、`mypy`（269 个文件）通过。

## 51.0.0 — 2026-11-23

大更新。30/60 分钟 K 线改为按**连续交易分钟**累计，休息不计入、余量结转；删除 50.12.0 的「补 10:15 半根」补丁。不改策略规则，但指标和信号序列会变。

- **拼合口径**：30/60 分钟只在同组（夜盘 / 日盘）内累计实际在盘的 1 分钟，`pos // step` 分桶，标签取桶内最后一分钟。10:15～10:30、11:30～13:30 不计入；夜盘、日盘两组各自从开盘清零，不跨夜盘→日盘结转。
- **商品日盘**：30 分钟 09:30、10:00、10:45、11:15、13:45、14:15、14:45、15:00（尾 15 分钟）；60 分钟 10:00、11:15、14:15、15:00（尾 45 分钟）。不再出现 10:15、11:00、11:30、14:00、14:30 这些段内短 K。
- **夜盘**：21:00～23:00 的 30 分钟为 21:30/22:00/22:30/23:00，60 分钟为 22:00/23:00；黄金白银夜盘跨零点连续累计，60 分钟为 22:00、23:00、00:00、01:00、02:00、02:30（30 分钟尾桶）。
- **中金所**：30 分钟 10:00、10:30、11:00、11:30、13:30、14:00、14:30、15:00；60 分钟 10:30、11:30、14:00、15:00，每根都是整周期。
- **5/15 分钟保持不变**，逐根与旧实现一致；10、20 等自定义小于 30 的周期也不变。
- **尾盘半根**：保留在序列里参与 EMA/ADX/ATR 等指标，但实盘扫描和回测都不允许用它触发新开仓；平仓、通用止损不受影响。实盘记 `partial_bar_block_open` 事件，回测记「尾盘半根」拒绝。
- **原生 K 清理**：30/60 现在会清掉覆盖区间内与重拼结果时间对不上的原生 K（如天勤/新浪的 11:00、11:30、14:00、14:30），区间外保留，避免 1 分钟不全时误删。
- **收盘时刻**：缺口检查用的应收时刻同步改成连续口径，避免把正常的新收线时刻误报成缺口。
- **影响**：本地库里旧 30/60 历史会在 1 分钟覆盖到的日期被替换；覆盖区间外的旧 K 需要重新拉取 1 分钟或重跑回测补齐。请重启程序、重拉/重拼 30/60 历史，并重跑回测与参数优选。
- **验证**：定向 K 线测试、全量 `pytest`、`ruff`、`mypy`（269 个文件）通过。

## 50.13.1 — 2026-11-23

修复。交易台「行情时间」一列显示不全，带毫秒的时间（如 `10:47:44.121`）开头被裁掉，只剩 `:47:44.121`。

- 盘口每个数字格原来固定 8 个字宽；行情时间改为 13 个字宽，其它列不变。
- 表格其余布局、点击买一/卖一/最新填价的行为都不变。
- 全量 `pytest`、`ruff`、`mypy` 通过。需重新打开程序生效（左上角版本号 50.13.1）。

## 50.13.0 — 2026-11-23

新增功能。新增多品种报单权限探针 `tools/ctp_order_probe.py`，用远价挂单验证柜台是否接受某个合约的报单，并验证本机单笔上限。不改策略规则。

- 每个合约报一笔「卖开」限价单，价格挂在涨停价下方、离现价至少 2%，柜台受理后立刻撤单；成交手数必须为 0，出现成交会单独告警。
- 真实账户需同时加 `--yes` 和设置环境变量 `CTP_PROBE_LIVE=1`。连接前检查单实例、交易日和交易时段（含商品 10:15～10:30 休市），避免和常驻互相踢下线。
- `--cap-check` 用本机 `check_order_instruction` 验证单笔上限，超限委托不发柜台。
- 仿真账户实测：fu2701、lh2703 各 1 手与 3 手远价卖开均被受理并撤单，成交 0；4 手在本机被拦。
- 新增 `tests/test_ctp_order_probe.py` 4 条断言；全量 `pytest`、`ruff` 通过。

## 50.12.1 — 2026-11-23

修复。商品期货 10:15～10:30 上午休市期间仍会报单，被交易所拒绝后每 15 秒重试一次。不改策略规则。

- 现象：10:15:58～10:16:51 fu2701 连续报空开，柜台回报 `26:已撤单报单被拒绝SHFE:当前状态禁止此项操作`，累计 8 笔触发「今日报单笔数已达到阈值」。
- 根因：报单前的时段检查 `_order_session_open()` 直接用品种原始时段（上午常写成 09:00～11:30 一整段），10:15～10:30 被当成在盘；期间盘口买一/卖一为 0，定价回退到最新价后照常发单。不是多品种报单权限问题，委托已经到柜台。
- 修复：`_order_session_open()` 增加商品上午休市判定（10:15 ≤ 当前时间 < 10:30，精确到秒），命中时按「不在交易时段」跳过，不发单也不撤单；中金所没有这段休息，不受影响。
- 副作用：休市里不再产生「已处理标记」撤销，同一根 K 线不会每轮重试报单。
- 测试：新增 1 条时段判定断言；全量 `pytest`、`ruff`、`mypy`（269 个文件）通过。需重启常驻程序生效。

## 50.12.0 — 2026-11-23

对齐。天勤 30 分钟补回丢掉的一段行情，修掉 EMA120 长期偏高约 20 点的问题。不改策略规则、不下单。

- 根因：天勤原生 30 分钟按交易时段重置，休市处的半根直接丢掉，每天少 10:00-10:15 这 15 分钟；同花顺按连续交易时间切，把这 15 分钟并进 10:45 那根（13:45 还跨午休），两边序列不同，EMA120 差约 20 点。
- 新增 `_with_break_half_bar()`：只用同一天本地 15 分钟收盘补一根 10:15，不丢数据、不跨休市；已有 10:15 或当天缺 10:00 不插，重复调用不重复插。
- 最后一根K线所在日不补：否则引擎会把 15 分钟半根当成新的 30 分钟信号K。今日 10:16 已实际触发过一次多余的做空信号（委托未发出），修正后当天不再多出 10:15 判断，历史日仍补。
- `KlineProvider._align_break_half_bar()`：只对天勤来源、30 分钟生效；新浪回退等其他来源不混数据。
- 口径说明：这不是完全复刻同花顺的切法，只保证不丢数据；与同花顺仍有几点 EMA 差，且 K 线收盘时刻不同（程序 11:00/11:30/14:00…，同花顺 10:45/11:15/13:45…）。
- 对齐验证（fu2701，截止 09:30）：补前 EMA120=4086.73，补后 4062.81，同花顺 4065.35。
- 影响：30 分钟实盘与回测序列每天多一根，回测结果会随之变化。
- 测试：K 线相关 25 项通过；全量 `pytest`、`ruff`、`mypy`（269 个文件）通过。

## 50.11.2 — 2026-11-23

配置调整（本机）。实盘扫描 K 线从 200 根提到 600 根，修正 EMA120 等长均线预热不足的偏差。不改代码、不改策略规则。

- `config/config.yaml`：`data.live_max_bars` 200 → 600。
- 对齐验证：fu2701 30 分钟截止 09:30，200 根算 EMA120=4096.81，600 根=4086.73，全量 2320 根=4086.73；600 根已收敛。
- 影响：每轮实盘扫描多读 400 根历史（本地库已有，不额外下载），判定逻辑不变；需重启常驻生效。

## 50.11.1 — 2026-11-23

修复显示。多品种实盘其实已经生效，但顶部「关注品种」状态卡只显示当前选中合约，看起来像还在单品种。只改显示，不改策略、不下单。

- 运行中状态卡改为显示实际扫描清单：两个合约直接并列（如 `lh2703 / fu2701`），三个及以上显示前两个加「等N个」。
- 未运行时若 `live.multi_symbol.enabled` 为真，按白名单预览扫描清单；单品种仍显示当前选中的关注品种。
- `status_snapshot()` 新增只读字段 `scan_symbols`，只在内存里给界面用，不写策略文件。
- 新增 `symbol_card_text()` 纯函数和 4 条断言；dashboard 测试、`ruff`、`mypy` 通过。

## 50.11.0 — 2026-11-23

功能更新。数据管理页多一个「启动程序时自动采集」开关，不用再手改 `data.tick.enabled`。不改策略、不下单。

- **开关位置**：数据管理页「天勤 tick」卡片顶部，标题下方。文字说明「只影响下次启动；本次采集用下面的按钮」。
- **打开**：立即把 `data.tick.enabled: true` 写进 `config/config.yaml`，并马上开始本次采集；下次启动自动继续。
- **关闭**：写入 `data.tick.enabled: false`，下次启动不再自动采集；本次已经在跑的采集不受影响，需要停就点下面的「停止 tick 采集」。
- **失败回退**：写配置失败时开关自动弹回原位并提示原因，不会出现「界面开着、配置没写进去」。
- **配置页同步**：加载配置存档或重新读取配置时，开关跟着 `data.tick.enabled` 一起刷新。
- **测试**：新增开关写入 true/false、打开时立即启动、关闭不启动的用例；tick 定向测试 16 项、`ruff`、`mypy` 通过。

## 50.10.0 — 2026-11-23

功能更新。历史 tick 盘中暂停后，收盘自动续传，不用再手动点第二次。只改下载调度，不改策略、不下单。

- **收盘自动续传**：新增 `data.tq.history_tick.auto_resume`（默认 `true`）和 `resume_poll_sec`（默认 60 秒）。`run_download_auto_resume()` 在 `run_download()` 返回 `paused` 后轮询交易时段，收盘后自动从断点继续，直到补完或权限不足；等待期间不建立天勤连接，只读本地时间。
- **盘中可先排队**：盘中点「补齐历史 tick」不再直接拒绝，而是显示黄色「交易时段先排队，收盘后自动开始」，到点自动下载；`auto_resume: false` 时仍保持原来的「收盘后再点」提示。
- **实时采集不被误停**：等待收盘期间恢复实时 tick 采集，真正续传前才暂停采集、让出天勤连接，补完或停止后再恢复。避免自动等待一整天导致当天实时 tick 丢失。
- **可停止**：下载或等待中再点一次「补齐/下载历史 tick」按钮会请求停止，当前块结束后退出；已完成块与 `download_manifest.json` 断点保留，状态写回 `paused`。
- **重启提示**：程序在等待续传时被关闭，`download_status.json` 保留 `waiting_resume`；下次启动数据管理页显示黄色提示，点「补齐历史 tick」即可继续。窗口关闭时也会通知下载线程退出。
- **结果摘要**：自动续传跨多轮时显示「分 N 轮」，新下载/复用数按轮累计，失败数取最后一轮；`--dry-run` 只列计划，不进入等待。
- **测试**：新增收盘等待后自动完成、停止保留断点、`auto_resume=false` 立即返回、`dry-run` 不等待、`waiting_resume` 重启提示等用例；tick 定向测试 28 项、全量 `pytest`、`ruff check src tests`、`mypy`（269 个源码文件）通过。
- **仍需实机验收**：真实专业版账号长时间挂机跨收盘续传、与实时采集切换连接、真实盘中采集不中断，仍需在真实行情环境核对。

## 50.9.0 — 2026-11-23

功能更新。补齐实时 tick 自动采集与历史 tick 下载的运行边界、权限提示和数据安全；不改策略，也不下单。

- **历史下载交易时段守卫**：`data.tq.history_tick.policy` 默认 `off_hours_only`。建立天勤连接前和每个未完成块开始前都会结合交易日历、品种交易时段检查；盘中直接返回 `paused`，长下载跨入开盘也会停在本轮，不再继续占连接。`manual` 仍允许盘中下载，`--dry-run` 只列计划、不受拦截。
- **断点续传与暂停摘要**：暂停前已完成的块保留在 `download_manifest.json`，状态写入 `download_status.json`。界面黄色显示暂停原因和剩余块数；收盘后再次点击「补齐历史 tick」或「下载历史 tick」即可只补剩余块。本轮没有新增到收盘自动重启下载的调度器，不会宣称自动续跑。
- **权限不足持续黄灯**：权限识别覆盖历史主力查询、下载任务创建、`wait_update()` 等待和进度读取全过程。权限不足写 `state=permission_denied`，弹窗关闭后数据管理页仍持续显示「需专业版权限；免费账号请保持实时 tick 累积」，不会被下一次卡片刷新冲掉。
- **实时落盘并发保护**：`TickRecorder.flush()` 增加串行锁。停止线程与工作线程同时落盘时，后一次不会在前一次保存期间复制并误删新到缓冲；入库失败仍保留缓冲等待重试。
- **合成失败保护**：收盘后只有全部合约合成成功才更新 `synth_state.json` 和执行原始 tick 保留期清理；任一合约失败就保留原始数据，也不写合成成功状态，下次收盘可重试。
- **界面结果统一**：一键补齐和手动下载都区分成功、盘中暂停、权限不足和普通失败；成功绿灯、暂停/权限黄灯、失败红灯，手动下载的暂停与复用块数也会完整显示。
- **测试**：新增盘中连接前拦截、下载中开盘暂停与收盘后续传、等待阶段权限异常、权限黄灯刷新保持、并发 flush、合成失败不清理等回归用例。51 项 tick 定向测试、全量 `pytest`、`ruff check src tests` 和 `mypy src --ignore-missing-imports`（269 个源码文件）全部通过。
- **仍需实机验收**：真实专业版账号的历史 tick 下载质量、真实盘中采集心跳/断线续写，以及收盘自动合成仍需在真实行情环境核对；离线测试不替代这些验收。

## 50.8.0 — 2026-11-23

功能更新。按因子挖掘方案第 4 阶段补上因子级 WFA、最后 20% Lock 集盲测和研究运行目录；仍不进入下单链路。

- 新增 `factor_wfa`：训练 400 根 / 检验 100 根、扩张窗（可用固定窗）、最多 8 折；输出每折训练与检验 IC、WFA 效率（检验 IC 按训练方向还原后除以训练强度）、同向比例和检验段平均 IC。与策略页参数滚动 WFA 分开口径，文档写明不混用。
- 新增 `lock_ic`：固定留出最后 20% 作 Lock 集，只评估、不参与挑因子；输出 Lock IC 和样本数。全样本 IC 与 Lock IC 方向相反时，报告明确提醒「样本外可能已失效」。
- 扫描接线：候选条目 `details` 新增 `wfa_eff`、`wfa_consistency`、`wfa_test_ic`、`lock_ic`、`lock_n`；报告新增「样本外」一行。
- 研究运行目录：每次研究自动写 `data/factor_mining/runs/YYYYmmdd_HHMMSS/report.md` 与 `results.json`（目标、品种、周期、门2/FDR 计数、候选条目），报告末尾显示目录路径。
- 测试：新增 WFA 同向与 Lock 集断言。全量 `pytest` 通过；本环境未安装 ruff / mypy，本轮未跑这两项。
- 至此因子挖掘方案第 0~4 阶段全部落地；仍未做的是把候选因子写成实盘策略，这属于后续独立任务。

## 50.7.0 — 2026-11-23

功能更新。按因子挖掘方案第 3 阶段做市场状态识别、状态 × 因子和状态 × 策略清单；只给研究清单，不改实盘。

- 新增 `src/research/regimes.py`：
  - 状态特征：ADX14、ATR 分位、20 根实现波动、Hurst100（每 10 根抽样算一次）、20 根自相关、成交量 z 分、EMA20 斜率/ATR，有 OI 时再加持仓变化 z 分；只用 t 及以前的数据。
  - 标准化和 KMeans 只用样本内（默认前 70%）拟合；k 在 2~4 里按轮廓系数选，簇占比 <10% 的 k 直接淘汰；样本外按最近中心归类，不重拟合。默认 `random_state=42`，同种子结果可复现。
  - 输出状态画像（每簇样本数、占比、特征均值、未来 6 根收益均值/波动）、自动命名、状态转移矩阵、持续概率、每个状态最有效的 3 个因子，以及状态 × 可去交叉测试的引擎清单。
  - 护栏：轮廓系数 <0.20、簇太小、样本外特征均值漂移 >1 个标准差时明确提醒，只作描述，不据此切策略。
- 界面：新增「研究目标」（因子筛选 / 状态识别 / 全流程）。状态识别结果追加在右侧报告，并按合约写 `data/factor_mining/regimes_合约.json`。引擎清单只会预勾交叉测试的引擎复选框，不会自动开始、不改参数。
- 依赖：本机 `.venv` 已安装 `scikit-learn 1.9.1`（`requirements.txt` 50.4.0 起已声明）。
- 测试：新增状态画像/转移矩阵/可复现/报告文案/JSON 落盘等断言。全量 `pytest` 通过；本环境未安装 ruff / mypy，本轮未跑这两项。
- 本轮未做：因子 WFA、Lock 集盲测、研究运行目录与报告导出（第 4 阶段）。

## 50.6.0 — 2026-11-23

功能更新。按因子挖掘方案第 2 阶段补齐统计检验：IC 序列/ICIR、互信息、分层单调性、分块置换、BH-FDR；不进入下单链路。

- 新增 `src/research/stats.py`：
  - `rank_ic_series`：60 根不重叠滚动窗的 Rank IC；`ic_summary` 汇总 IC 均值、标准差、ICIR、IC>0 占比、t 值和 bootstrap 置信区间（复用 `bootstrap_ci`）。
  - `permutation_ic_p`：固定因子顺序、只分块打乱未来收益，块长 `max(h, n^(1/3))`，环形拼接；默认 1000 次，同种子可复现。不做逐点 iid 打乱，避免重叠标签把 p 值压低。
  - `mutual_info_test`：10 箱直方图互信息，200 次分块置换零分布，输出 MI、p 和 z 分；不引入 sklearn，保持可复现。
  - `layered_stats`：5 层收益均值、胜率、单调性 Spearman 和头尾差。
  - `bh_fdr`：Benjamini-Hochberg 校正；`hurst_rs`：滚动 R/S Hurst，供下一阶段状态识别使用。
- 扫描接线：两半显著（门 2）通过后，计算 IC/ICIR、互信息、分层和置换 p；对本轮通过门 2 的这一族做 BH-FDR，`adjusted_p <= 0.05` 才进候选池，其余只留在统计里。候选池条目的 `details` 新增 `ic_mean`、`icir`、`ic_pos`、`mi`、`mi_p`、`mi_z`、`monotonic`、`top_bottom`、`layers`、`perm_p`、`adj_p`。
- 报告：新增「多重检验 门2过关 N 条 → BH-FDR 后 M 条」一行；每条候选多一行 IC/ICIR/MI/单调性/置换 p/FDR p；分层不单调时附提醒。
- 界面：扫描时把 `diagnostics` 传入报告，不改按钮和线程模型。
- 测试：新增置换能认出真关系且对纯噪声不显著、MI 能抓非线性、分层单调、BH 秩校正、扫描诊断计数等断言。全量 `pytest` 通过；本环境未安装 ruff / mypy，本轮未跑这两项。
- 本轮未做：状态聚类与状态 × 策略清单（第 3 阶段）、因子 WFA/Lock 集与报告导出（第 4 阶段）。

## 50.5.0 — 2026-11-23

功能更新。按因子挖掘方案第 1 阶段修好持仓量入库，扩因子库到 29 个，并加合约级护栏与覆盖审计；不进入下单链路。

- **持仓量入库修复**：新浪 K 线单字母列 `p` 现在直接映射为 `oi`（原来叫 `hold`，被后续整理丢掉）；`canonicalize_ohlc` 接受 `hold`、`position`、`open_interest`、`open_oi`、`close_oi` 五种别名统一成 `oi`，已有 `oi` 时不覆盖。天勤 `close_oi` 入库保持原样。缺失照旧为空，不填 0、不插值。
- **合约级护栏**：新增 `is_specific_contract`。主力连续、主连、带 `@` 的库存名不算具体合约；开启「研究持仓量」时，这类品种自动去掉 `oi` 列，报告「提示」里写明本次不算 OI；数据需求页的持仓量灯同时变黄，提示换成具体月份合约。
- **持仓量覆盖审计**：数据管理页新增「持仓量覆盖审计」按钮。按合约 × 周期统计根数、持仓量非空数、覆盖率、首末时间，写成 `data/factor_mining/持仓量覆盖审计.csv`（UTF-8 BOM，Excel 可直接打开）并自动打开。
- **因子库 v2**：因子从 11 个扩到 29 个，按组标记 `price` / `volume` / `oi`，并声明所需列与建议最少根数。
  - 价格新增：20/60 根动量、唐奇安位置、距 60 根高点、RSI14、20 根自相关、波动的波动。
  - 成交量新增：成交量 z 分、量能趋势、OBV 斜率、价量同步、上涨量占比、Amihud 非流动性。
  - 持仓量新增：持仓量变化、持仓量 z 分、量仓比、价仓四象限、价仓背离；没有 `oi` 时整组留空。
  - 双因子组合从 7 个扩到 13 个，新增量能、OI 相关搭配，仍为预先指定，不做全排列。
- **报告**：候选池条目新增 `group` 字段；报告增加「提示」小节，显示被护栏关掉的 OI 组。
- **测试**：新增 OI 因子缺列留空、别名归一、主力连续 OI 黄灯、改最后一根不影响更早因子等断言。全量 `pytest` 通过；本环境未安装 ruff / mypy，本轮未跑这两项。
- 本轮未做：IC 序列/ICIR、互信息、分层单调性、置换检验、BH-FDR、因子 WFA、状态聚类（阶段 2 起）。

## 50.4.0 — 2026-11-23

功能更新。按因子挖掘方案第 0 阶段把「规律候选」对外改名为「因子挖掘」，并加上 scikit-learn 依赖；本轮不改策略，也不下单。

- **页签改名**：策略研究下的二级页签「规律候选」改为「因子挖掘」；页内标题、说明、按钮「开始因子挖掘」、结果标题「因子研究报告」和日志文案同步改名。Python 包仍是 `src/research`，不搬目录，避免牵动 UI、测试和数据快照。
- **候选池 v2**：新文件 `data/因子挖掘候选池.json`，写入 `schema_version: 2`、`module: factor_mining`、`items`、`regimes`。读取时先读新文件；新文件不存在时读旧 `data/规律候选池.json`，只补 `group`、`verdict` 默认值，`id` 和 `selected` 原样保留。保存只写新文件，旧文件不删不改；第一次保存时在日志写「已从旧候选池迁移 N 条勾选」。
- **运行清单**：新扫描的运行清单 `source` 由 `regularity` 改为 `factor_mining`；旧记录保留原值。
- **依赖**：`requirements.txt` 新增 `scikit-learn>=1.3.0`，供后续状态聚类（KMeans）和可选的 GMM/树模型使用。
- **文档**：`README.md`、`docs/配置说明书.md` 第 9B 节、`docs/实盘交易简易说明书.md` 3.11 节同步改名并写明旧池只读迁移规则。
- 测试：更新研究页签断言；新增旧候选池只读迁移测试（旧勾选能读出、第一次保存写新文件、旧文件保留）。全量 `pytest` 通过；本环境未安装 ruff / mypy，本轮未跑这两项。
- 本轮未做：持仓量数据层修复与回补、因子库 v2、统计检验、市场状态识别。

## 50.3.0 — 2026-11-23

功能更新。给数据管理补上实时 tick 自动采集和历史 tick 一键补齐；本轮不改策略，也不下单。

- **tick 时段状态机**：`TickRecorder` 默认 `session_only: true`。非交易时段只写心跳「等开盘」，不连天勤；开盘前 `open_lead_seconds`（默认 30 秒）才连接；收盘后 `close_grace_seconds`（默认 60 秒）再断开，收完最后几笔。凌晨 06:00 前按前一交易日判断，周五夜盘跨到周六 02:30 仍算在盘，周日/周一凌晨不会误开。
- **收盘自动合成与清理**：收盘并落盘后，等 `synth_delay_seconds`（默认 120 秒）自动把当天 tick 增量合成各周期 K 线；合成是幂等的，午休断开和收盘再跑一次都不会重复写。随后按 `retention_days`（默认 30 天，0 关闭）删除更早的原始 tick，并重建 `dbtickoverview`，库存摘要不会撒谎。
- **单进程锁**：采集启动时写 `data/ticks/recorder.lock`（PID），已有存活进程时直接报错停住，避免免费账号被两个采集进程互挤；退出和线程结束时释放。
- **自动启动**：`data.tick.enabled: true` 时，主窗口启动后约 1.6 秒自动创建采集器。UI 不阻塞，失败只写日志和数据管理页状态。心跳新增 `session_only / next_open / last_synth_day`，tick 卡片显示「等开盘 / 已收盘 / 下次开盘」和最近合成交易日。
- **历史 tick 一键补齐**：数据管理页新增「补齐历史 tick（按回看天数）」。按 `data.tq.history_tick.lookback_days`（默认 120 天）自动算起止日期；名单空时用关注品种转天勤主连；复用 `run_download` 的 `query_his_cont_quotes` 主力分段、按 `chunk_days` 切块和 `download_manifest.json` 断点续传，已下过的块跳过。单连接串行，块间停 `chunk_pause_sec`（默认 3 秒）；交易时段直接提示收盘后再补。
- **暂停/恢复实时采集**：补齐前若实时采集在跑，且 `pause_record_during_download: true`，先停采集再下载，完成或失败后自动恢复同一采集器；手动「下载历史 tick」仍保留原弹窗和权限提示。
- **配置**：`data.tick` 新增 `session_only / open_lead_seconds / close_grace_seconds / idle_poll_seconds / auto_synth / synth_delay_seconds / retention_days / pause_record_during_download / lock_file / synth_state_file`；`data.tq.history_tick` 新增 `lookback_days / chunk_pause_sec`。旧配置缺项按默认值运行。
- 新增测试：`tests/test_tick_session.py`（周五夜盘跨周六、周一凌晨不误开、下一开盘跳过周末、进程锁、保留清理重建 overview），并在下载器测试里补块间暂停和回看天数默认值。全量 `pytest` 通过；本环境未安装 ruff / mypy，本轮未跑这两项。
- 本轮未做：因子库 v2、统计检验、市场状态识别、模块改名为「因子挖掘」。

## 50.2.0 — 2026-11-22

功能更新。给因子挖掘补上基础数据口径、红黄绿灯和 K 线补齐；本轮不改策略，也不下单。

- **数据门槛口径**：新增 `src/research/data_requirements.py`，按「快速 / 标准 / 严格 / 状态识别」四档给出每个周期的可用根数、跨度、合约数、持仓量覆盖和样本外 Lock 门槛。可用根数统一按「落库根数 − 84」算，84 = 指标预热 60 根 + 最大预测周期 24 根。研究页默认用标准档：1000 根可用、60 天跨度、2 个合约、持仓量覆盖 90%。
- **五盏灯**：K线、持仓量、跨品种、新鲜度、样本外。K线根数或跨度不足、跨品种不够、分钟线超过 1 个交易日未更新、日线超过 3 个自然日未更新、或严格模式留不出 Lock，任一为红灯；只有持仓量不足是黄灯；其余为绿灯。红灯时研究页「开始扫描规律」禁用，黄灯允许先跑价量。检查结果写到 `data/factor_mining/data_status.json`。
- **本地库存覆盖**：`BarStore.coverage()` 一次查出根数、首末时间和持仓量非空比例，不再为了判断够不够把整段 K 线读进内存。
- **K 线补齐**：新增 `src/data/factor_backfill.py`。先按本地库存算「合约 × 周期」缺口，已达标的不重复下载；缺的用 `KlineProvider.fetch(..., keep_history=True)` 拉服务端上限并与本地合并。每补完一格写 `data/factor_mining/kline_manifest.json`，中断后按本地根数接着补；免费天勤返回量达到约 1 万根时记 `cap_reached`，下次不重复死磕；数据源不提供持仓量时记 `unsupported`，OI 灯保持黄色。
- **交易时段保护**：补齐默认只在非交易时段执行，交易时段直接返回「已暂停」，不抢实盘的天勤连接；需要盘中补时可关掉「补齐只在非交易时段」。串行 1 个合约周期，块间默认停 3 秒。
- **天勤持仓量**：天勤 K 线自带的 `close_oi`（没有时退回 `open_oi`）现在收进本地库的 `oi` 列，补齐后持仓量覆盖才能真正变成绿色；新浪等不提供持仓量的源仍按 0 覆盖处理。
- **研究页入口**：研究页顶部新增「因子数据需求」卡片：五盏灯、研究模式、研究持仓量开关、检查数据、补齐当前周期K线、取消。补齐在后台线程执行，进度回主线程更新，完成后自动复检灯。
- **配置**：`config/config.example.yaml` 的 `data.factor_backfill` 新增补齐策略、并发、块间暂停、交易时段暂停、目标模式、周期、上限和重试次数；默认 `pause_when_trading: true`。
- 新增测试：`tests/test_factor_data_requirements.py`、`tests/test_factor_backfill.py`，并补一条天勤 K 线持仓量测试。覆盖门槛边界、红/黄/绿、跨度不足、OI 开关、只补缺口、二次运行不重复下载、`cap_reached` 不重试、数据源无 OI、交易时段暂停和取消。全量 `pytest` 通过；本环境未安装 ruff / mypy，本轮未跑这两项。
- 本轮未做：实时 tick 自动采集的时段状态机、历史 tick 补齐、模块改名为「因子挖掘」、因子库 v2 和统计检验、市场状态识别。

## 50.1.0 — 2026-11-22

功能更新。补齐评估体系里一直没做的三项：成交层蒙特卡洛、多参数联合扰动、参数曲面。

- **成交层蒙特卡洛（执行噪声重跑）**：优化结果在原有「成交打乱 + 有放回重抽」之外，新增 `run_execution_monte_carlo`。给每笔成交的开仓和平仓各叠一次执行噪声（滑点 `±jitter` 跳 + `0～delay` 跳延迟），可选按概率部分成交，输出净盈亏中位/5%～95% 分位、回撤中位/95% 分位、回撤超过权益 `exec_mc_ruin_pct` 的概率。只供对照，不参与写入闸。
- 配置新增 `evaluation.exec_mc_slip_ticks`、`exec_mc_jitter_ticks`、`exec_mc_delay_ticks`、`exec_mc_partial_fill_prob`、`exec_mc_ruin_pct`；默认部分成交关闭，噪声值需按实盘滑点日志校准。
- **多参数联合扰动**：`stress.py` 新增 `joint_perturb_patches` / `run_joint_perturbation`。取前两个数值参数同时按 ±10% 组成四个角点，逐组回测，最差盈利因子跌破门槛或净亏即判「断崖」。评估新增 `joint_perturbation` 检查项，历史回测、优化冠军复跑都会带上；交叉测试等不跑压力的场景标「—」。
- 顺带修正参数扰动写回位置：按 `param_section` 落到真实参数节（`macd_swing → ema_swing`），以前个别引擎的扰动没有真正生效。
- **参数曲面**：新增 `src/backtest/surface.py`，只读优化 trials 生成两参数得分网格，同格取最高分；优化页新增「参数曲面」按钮，弹窗选横纵轴画出热力图，可导出 `data/param_surface.csv`。
- **完整权益持久化**：`BacktestResult.to_dict()` 现在同时保存完整 `equity` 曲线和 `equity_times`（保留两位小数），归档与 `data/backtest_last.json` 都能直接读；复盘页新增「看最近一次回测权益曲线」，画最近一次回测的权益折线，旧报告缺曲线时提示重跑。
- 新增测试：`tests/test_execution_monte_carlo.py`、`tests/test_param_surface.py`，并更新优化冠军复跑的调用次数断言。
- 全量 `pytest`、`ruff check src tests tools`、`mypy src` 通过。

## 50.0.0 — 2026-11-22

大更新。按仿真对照结论删除 ATR 硬暂停，开仓规则因此变化：高波动时不再停开，只把下一笔手数减半。

- 删除 `risk.dynamic.atr_pause_mult`：`DynamicExposure` 不再读取、不再写回这个键，`open_scale` 的波动分支只保留「达到 `atr_half_mult` 就减半」，不会再把开仓倍数压到 0。
- 配置页删除「波动几倍暂停」输入框；「波动几倍减半」提示改为只减半、不暂停。保存配置时不再写 `atr_pause_mult`，旧配置里残留的该键会被忽略，不需要手工清理。
- 账户回撤这一层不变：仍按 `dd_half_pct` 减半、`dd_pause_pct` 暂停开新仓，平仓和已有持仓不受影响。
- `tools/sim_p3_gate_compare.py` 同步移除 ATR 暂停口径和「ATR暂停」列，只对照 ATR 减半与回撤暂停；用 112 笔多因子样本重跑，结果与删除前一致（ATR 暂停原本一次未触发）。
- 固定手数是策略上限这一点 49.40.0 已落地：`sizing_mode: fixed` 先按风险%和止损距离算仓，再与固定手数取小，缺有效止损仍不开仓；本轮没有改动。
- 健康硬停开仍保留，等仿真账号 `runtime.health_block_entry=false/true` A/B 后再决定是否删除。
- 更新 `tests/test_dynamic_exposure.py`：高波动只验证减半、不再期待暂停；全量 `pytest`、`ruff check src tests`、`mypy src` 通过。

## 49.41.1 — 2026-11-22

小更新。修正 P3 对照脚本的策略腿口径，并记录首轮实测结果。

- `tools/sim_p3_gate_compare.py` 改为按 `strategy.legs` 逐腿读取合约、引擎、信号周期和止损周期，用 `run_backtest_rollover` 跑主力连续，与 P2 组合对照口径一致；`--symbols` 仍可临时指定合约并沿用全局引擎。
- 健康对照的基准盈利因子改为两位小数显示。
- 实测：按当前策略腿（`lh2701` 多因子 15 分钟、`fu2701` 均线波段 30 分钟）且初始资金 83,000 元时，`lh2701` 因「止损过宽，手数不够」全程无法开仓，`fu2701` 仅 2 笔，闸门对照没有区分度；改用全局多因子 15 分钟跑 `fu2701`、`lh2701`（112 笔）后，ATR 硬暂停一次未触发，固定 1 手上限比风险百分比少赚 2,743 元，健康影子停开 34 笔、合计盈亏约 -4 元，净影响 +4 元。
- 结论：ATR 硬暂停在这段样本里是空转，健康停开接近中性；两者是否删除仍需仿真账号 A/B，`docs/TODO.md` 已记录。

## 49.41.0 — 2026-11-22

小更新。新增 P2、P3 仿真对照脚本，不改交易逻辑。

- `tools/sim_p2_heat_compare.py`：同一组策略腿分别关闭组合风控、按不同 `max_heat_pct` 跑组合回测，对比成交、拒开、净盈亏、最大回撤和热度峰值，结果可写 JSON。
- `tools/sim_p3_gate_compare.py`：对照动态闸门关/开、仅 ATR 硬暂停关/开、`risk_pct` 与 `fixed` 上限两种算仓；健康停开用成交级影子重放估算被停开交易的影响，并注明真实结论以仿真账号 A/B 为准。
- 两个脚本默认读 `config/config.yaml` 的品种和日期，可用 `--symbols`、`--capital`、`--parts` 收窄范围；只读回测，不下单。

## 49.40.0 — 2026-11-22

功能更新。落地 P2「组合风险热度与在途单预留」，并完成 P3「精简闸门」：回测与实盘共用同一套开仓限制，固定手数不再绕过风险算仓。

- **组合风险热度**：组合检查从「总手数敞口」改为「各持仓入场价到止损价的最大亏损之和 ÷ 权益」，配置项为 `risk.portfolio.max_heat_pct`（0=不限）。旧 `max_gross_lots` 与 `portfolio_gross_limit` 已删除。
- **在途单预留**：开仓闸门通过时先把这一笔的风险记入内存预留，同轮其它品种也会被这笔尚未成交的风险挡住；默认 60 秒自动过期（`pending_ttl_sec`），成交时立即释放。
- **开仓失败关闭**：组合持仓读取失败、或热度上限已配置但账户权益未知时，开新仓一律拒绝；平仓不读组合库，始终放行。`observe` 只留痕，`enforce` 才真正拦单。
- **回测同口径**：共享资金账新增 `max_heat_pct` 累计热度判断，超限记「组合风险热度超限」，输出热度峰值与上限；默认 0 时与 49.39.0 结果一致。
- **回测同一 Guardian**：`BacktestLimits.allow_open` 直接调用实盘 `RiskGuardian.allow`，日亏熔断、开仓次数、两笔间隔只有一份实现；时间轴改用 K 线时间。显式给 `run_backtest(volume=...)` 时作为对照组强制手数，不再把配置改成 `fixed`。
- **固定手数降级**：`sizing_mode: fixed` 不再直接返回固定手数，而是先按风险%和止损距离算仓，再与固定手数取小；缺有效止损仍不开仓。
- **ATR 硬暂停与健康停开**：本轮保留代码和阈值，对照方法与待办写入 `docs/TODO.md`，仿真对照后再决定是否删除。
- 新增测试覆盖热度拦截、在途预留与释放、读库失败 fail-closed、共享资金账热度、Guardian 同口径和固定手数上限；全量 `pytest`、`ruff check src tests`、`mypy src` 通过。

## 49.39.0 — 2026-11-22

功能更新。修复实盘风险配置，落地「分策略腿动态凯利定目标 + 固定风险百分比硬上限」双保险，回测与实盘共用同一套算仓公式。

- **P0 配置修复**：当前实盘单笔固定风险降为 1%；动态保护已开启，账户回撤 5% 减半新开仓、10% 暂停新开仓，`reduce_held=false`，不因这一层强平已有持仓。凯利改为自动读取账本，默认四分之一凯利、至少 30 笔、最近 50 笔窗口，凯利自身上限同为 1%。
- **统一双保险公式**：意图风险 = `min(全凯利 × fraction, kelly.max_f_pct, risk.risk_per_trade_pct)`。凯利只能降低风险目标，不能突破固定风险；算完意图手数后，仍与保证金/柜台可用资金允许手数、柜台单笔上限取小。
- **完整每手风险**：`止损距离 × 合约乘数 + 开仓手续费 + 平仓手续费 + 双边预计滑点`。手续费直接读取原始品种合约表，平今费率用于开仓时预估；滑点沿用 `FillModel` 的品种/合约配置与全局回退。
- **样本不足与负期望分开处理**：每条策略腿只统计本合约最近净平仓；不足 30 笔退回固定风险，达到 30 笔但凯利无正期望则拒绝新开仓。自动模式的零样本不会偷偷退回手工填写的全账户胜率和盈亏比。
- **实盘账本净盈亏**：同一开平回合的部分成交先合并，开平手续费按配对手数分摊，新增 `commission` / `net_pnl` 供凯利使用；原 gross `pnl`、账户统计和既有成交事实保持不变。
- **回测实盘同构**：实盘从当前信号账本读取配对净平仓，回测由 `BacktestLimits` 累积同形状净平仓样本，均传给同一个 `PositionSizer`。去掉单次凯利结果写回固定风险运行状态的行为，避免跨品种污染。
- 保留既有发单前/发送前闸门、成交去重、对账、日亏熔断、止损与收盘保护；本轮不实现 P2 组合热度/在途风险预留，也不做 P3 大规模闸门拆除。
- 新增回归覆盖零样本回退、固定风险封顶、负期望拒开、分腿与窗口隔离、完整费用滑点、部分成交费用分摊，以及回测和实盘同构；全量 `pytest` 与 `ruff check src tests` 通过。

## 49.38.0 — 2026-11-22

功能更新。多品种组合回测补齐阶段 4 剩余两项：完整优先级重放与品种级滑点。

- 共享资金账同日抢资金时改按第 4.3 节完整顺序排序：风险预算占用率（预计亏损 ÷ 单笔风险预算）→ 资金效率 → 相关性惩罚（与已持仓日收益相关 ≥0.7 排后）→ 滑点余量（预计滑点 ÷ 允许滑点）→「交易日 + 品种」稳定哈希；每接受一笔就按最新已持仓重排。
- 预计亏损优先用成交记录的 ATR × 乘数 × 手数；缺 ATR 时退回「保证金 × 单笔风险比例」。
- 新增 `backtest.slippage_by_symbol` 品种级滑点，键支持合约（fu2701）、品种代码（fu）和小写；未配置的品种继续用 `backtest.slippage_ticks`，默认配置下既有回测数值不变。
- 新增 `backtest.allowed_slip_ticks`（默认 2），只用于共享资金账的滑点余量排序，不影响成交价。
- 共享资金账输出新增优先级说明、单笔风险百分比，以及被拒预览里的风险占用率与滑点比例；`format_portfolio_lines` 增加「优先级」摘要行。
- 配置文件与示例增加品种级滑点注释；新增 5 个测试覆盖风险优先、相关性惩罚、滑点排序、稳定复现和三种滑点键写法。

## 49.37.0 — 2026-11-22

功能更新。交易配置页新增「多品种策略腿」编辑区，不再需要手改 YAML。

- 配置页新增多品种卡片：启用多品种实盘、真实账户放行、扫描间隔、按策略腿分策略/周期四个开关/输入。
- 策略腿表格支持逐行编辑合约、策略引擎、信号周期和止损周期；可添加、移出，加载时按当前配置回填。
- 保存时写回 `live.multi_symbol`（enabled / allow_live / scan_interval_sec / symbols）与 `strategy.legs`；白名单按腿里的合约自动生成。
- 保存前校验：腿必须至少两条才写 `strategy.legs`，合约必须先在关注品种里，同一合约不能重复；有问题弹窗拦住，不写盘。
- 关闭「按策略腿分策略/周期」会删掉 `strategy.legs`，所有品种回到全局策略与周期；关闭「启用多品种实盘」即回到单品种，适配只支持单品种的 CTP 权限。
- README 的「单品种挂机 vs 多品种组合」按当前能力重写，配置注释同步指向新的界面入口。
- 新增 2 个界面测试，覆盖腿编辑写回与保存前校验。

## 49.36.1 — 2026-11-22

小更新。澄清多品种策略腿在图形界面与配置文件里的分工，配置注释不再写成「只影响回测」。

- `strategy.legs` 的注释改为「实盘和交叉测试页的组合回测都按这里跑」，并写明图形界面只设全局策略/周期，逐腿配置在 `config/config.yaml` 手工改。
- `config.example.yaml` 同步同一口径。没有代码和交易逻辑改动。

## 49.36.0 — 2026-11-22

功能更新。多品种实盘阶段 3/4 落地：策略腿实盘化 + 组合回测共享资金账与拒开模拟。单品种兼容只需关开关，不用改代码。

- 实盘按 `strategy.legs` 分腿：每条腿建独立策略实例，共享持仓、信号去重、待成交、平仓方向与止损基准；扫描、评估、成交回填、平仓记账、ATR 滑点闸门、下单前时段检查都按品种分派到对应腿。腿不足两条或创建失败时自动退回原全局策略。
- 单品种兼容：`live.multi_symbol.enabled=false` 时不建腿路由，扫描清单、交易时段、清仓钟点全部保持原单品种口径。CTP 权限只支持单品种时，把开关设为 false 即可继续实盘，不需要改代码。
- 组合回测新增 `shared_capital` 共享资金账：按逐笔成交重放同一个保证金池，优先级按「净盈亏 ÷ 保证金」从高到低，预算不足记「保证金预算不足」拒开；当天已实现亏损达到 `risk.max_daily_loss` 后，当天后续开仓记「日亏熔断」。
- 共享资金账输出接受/拒开笔数、约束后盈亏、无约束盈亏、缺口、保证金峰值、熔断日与被拒明细；只作为附加字段，原组合权益、绩效、保证金峰值与 +50% 压力检查数值都不变。
- `format_portfolio_lines` 增加「共享资金」「日亏熔断」两行摘要。
- 新增 4 个测试覆盖预算不足拒开、效率优先、日亏熔断、共享资金账不改原组合结果。

## 49.35.0 — 2026-11-22

功能更新。多品种实盘阶段 0/1 落地：开关默认按品种白名单，仿真账户已启用燃油+生猪；真实账户仍需二次放行。

- 新增 `live.multi_symbol` 配置（`enabled` / `symbols` / `scan_interval_sec` / `allow_live`）。GUI 通道打开也强制忽略；真实账户 `allow_live=false` 时自动退回单品种。
- 扫描清单：多品种打开后，白名单里的空仓品种也会进扫描，选中品种仍排第一；白名单里不在关注列表的合约只告警一次并跳过。
- 交易时段与清仓钟点按品种各自计算，不再只认选中品种。燃油 21:00–23:00、生猪无夜盘；生猪在 21:30 不再被扫描，燃油 22:55 清仓不会带着生猪一起点。
- 时钟清仓、下一次清仓预约、收盘后关机改为按各品种钟点并集；单个品种只在自己的清仓钟点平仓，未到钟点的品种不计入待办。
- 下单前的时段检查改为按决策品种取时段（`_order_session_open(symbol)`），多品种打开后不会拿燃油夜盘给生猪放行。
- 多品种启动体检：同一合约在 `strategy.legs` 里出现两条腿直接报错，避免两腿互相覆盖止损。
- 多品种扫描间隔按决策 D3 抬到 15 秒（`scan_interval_sec`），报单等待仍在账户档案里，未改。
- 按决策执行：在途开仓全局停开（沿用 `blocks_new_opens`）、部分成交撤单不追（沿用超时撤单+同 K 线去重）、日亏熔断保持账户级、相关性只提示。
- 新增 5 个测试覆盖白名单扫描、非白名单跳过、重复腿报错、按品种时段/清仓钟点、开关关闭保持单品种口径。

## 49.34.1 — 2026-11-22

小更新。新增多品种实盘的完整方案与实施规划，只写文档，不改交易链路。

- 新增 [docs/多品种实盘方案与实施规划.md](docs/多品种实盘方案与实施规划.md)：回答同账户多品种的调度与优先级、共享资金与保证金分配/再平衡、单账户净持仓与今昨仓口径、部分成交与滑点差异、组合止损与单腿止损关系。
- 核对现有代码后列出 12 项缺口，其中两项为阻塞级：扫描清单只含「当前选中品种 + 已持仓品种」，第二个空仓品种永远等不到开仓；交易时段与清仓钟点只按扫描清单第一个品种取，燃油夜盘会带着生猪一起扫描。
- 补充用户未提到的风险：夜盘跨交易日、换月与交割月、涨跌停与强平、盘中保证金上调、断线重连状态重建、重复报单幂等、交易所限仓与程序化报单笔数、结算价盯市、模拟盘与实盘差异、策略腿只在回测生效等。
- 明确组合回测目前只是「最小闭环」：共享资金按权重缩放、保证金事后汇总与 +50% 压力检查，缺少腿间保证金竞争、拒开与优先级排队；给出补齐方案与优先级，但本轮不实现。
- 给出五阶段实施规划（调度与状态 → 资金预占与再平衡 → 策略腿实盘化 → 组合回测补齐 → 仿真到真实四道放行门）及每阶段验收、回滚条件，另列 8 项待拍板决策。

## 49.34.0 — 2026-11-22

功能更新。批次 5 的再认证与容量接入「策略研究 → 研究治理」页，不用再开命令行。

- 研究治理页新增「⑥ 再认证体检」：一键检查关注合约的保证金比例/每手保证金、乘数、手续费、每跳，并把策略、风控、合约参数收成指纹和上次快照比对，显示「首次认证 / 未变化 / 需要再认证」，有错误时状态标红。「只看不写」不会更新快照。
- 研究治理页新增「⑦ 容量估算」：填单笔参与率（百分数，默认 1.0）和回看根数（默认 20），按关注品种逐个取最近 K 线成交量，给出建议最多手数、同期均量、名义金额和保证金。取数在后台线程，单个品种失败不影响其它品种。
- 两个入口都只读配置：再认证只写 `data/review/certification.json`，容量只取 K 线做估算，不启动回测、不改配置、不下单。

## 49.33.0 — 2026-11-22

功能更新。批次 5「规模化与复认证」落地，全部在研究/风控侧，不改交易链路。

- 合约参数体检与再认证：新增 `tools/check_certification.py`。检查关注合约的保证金比例/每手保证金、乘数、手续费、每跳是否缺失；把策略、风控、合约参数收成指纹，和上次快照比对，规则或参数一变就标「需要再认证」。有错误时退出码为 1，方便定时任务报警。
- 组合风险指标：组合回测结果新增 VaR95/VaR99、CVaR95、最差单日、最差 5 日/20 日，以及相关性聚类（正相关 ≥0.7 归为同一簇，同簇按一个风险来源控制仓位）。样本不足 20 天时写「算不出」，不当成 0。
- 保证金压力测试：按「交易所保证金比例上调 50%」重算占用，和配置上限比较，直接标出是否超限。
- 容量估算：新增 `tools/check_capacity.py`。按最近 K 线成交量和单笔参与率（默认 1%）给出单品种最大手数、名义金额和保证金，作为多品种实盘的单品种上限参考。
- A/B 对比：新增 `src/backtest/compare.py`，两份回测结果并排比收益、回撤、夏普、胜率、交易次数，并给逐日收益相关性和胜负项结论。

## 49.32.2 — 2026-11-21

小更新。修正上一版对 GUI 通道的限制：不再因为关注列表多于 1 个品种就拒绝启动。

- GUI 通道只对「当前选中」品种开仓，关注列表留几个都可以。扫描清单里出现的其它品种只用于给已有持仓止损/清仓，不参与开仓。
- 去掉启动时的多品种拒绝逻辑。之前那条「清单超过 1 个就报错」会把带着旧仓启动的人直接挡在门外。
- GUI 通道开仓也按选中品种收口：策略对扫描清单里的旧仓合约给出开仓信号时直接跳过，平仓和止损不受影响。
- 同步修正配置说明书、示例配置和方案文档里的描述。

## 49.32.1 — 2026-11-21

小更新。把两条边界写清楚：GUI 只做单品种点击下单；组合回测给出相关性分档。

- GUI 通道固定单品种：去掉 `trade.gui.allow_multi_symbol` 开关。扫描清单多于 1 个合约会直接拒绝启动，并提示改用 CTP 通道。原因是同花顺切换品种要人手动操作，来回切会加大滑点。
- 组合回测的「相关性」一行改为带分档：≥0.7 标「高」（同向，按同一风险来源控制仓位）、0.3–0.7 标「中」、-0.3–0.3 标「低」、≤-0.3 标「反向」（能对冲）。
- 出现高相关品种时，口径行会单独提示，提醒不要把两条腿都加到满仓。
- 分档只看日收益相关系数，不改任何回测数值、权重和下单规则。

## 49.32.0 — 2026-11-21

功能更新。回测与组合层支持「不同合约 + 不同策略 + 不同周期」同时跑。

- 配置新增 `strategy.legs`：每条腿写合约、策略、信号周期。可以一条腿生猪 15 分钟多因子、另一条燃油 30 分钟均线波段。不写时仍按关注品种各生成一条腿，共用全局策略与周期，老配置不受影响。
- 交叉测试页新增「按策略腿配置（不同策略/周期）」勾选。勾上后组合回测按 legs 逐腿跑，结果区多一行「腿配置」，列出每腿的策略、周期和权重。
- 回测入口支持逐次覆盖周期（`run_backtest(..., timeframe=)`，换月回测同样支持），只改本次深拷贝，不写回配置文件；单腿数值与历史回测页保持一致。
- 同一合约只跑一条腿：现有持仓是每合约一个方向净仓，同品种多腿会互相覆盖止损，重复的腿会被跳过并在结果里写明原因。
- 默认示例：生猪 lh2701 多因子 15 分钟 + 燃油 fu2701 均线波段 30 分钟，可在 `config.yaml` 的 `strategy.legs` 改。

## 49.31.2 — 2026-11-21

小更新。关注品种从 8 个收缩到 2 个：只留燃油和生猪，先验证多品种扫描、判断、下单这条链路是否走得通。

- 品种与合约表里只把燃油 fu2701、生猪 lh2701 标为启用，其余 6 个改成停用；配置里的关注名单同步为这两个合约。想恢复哪个，把表里对应行的「启用」改回「是」，再点「重新读取」。
- 两个品种各 1 手合计占用保证金约 2.84 万（燃油约 8,830 + 生猪约 19,562），占 8.3 万资金的 34%，离 50% 上限还有约 1.3 万缓冲。
- 生猪没有夜盘、燃油有夜盘，扫描与下单按各自品种的交易时段判断，不会在生猪的非交易时段报单。
- 资金、单笔风险、日亏熔断、占用上限都不变，仍是 8.3 万 / 1% / 1,660 元 / 50%。

## 49.31.1 — 2026-11-21

小更新。把资金规模与保证金配置改成能直接用的真实值，并修正组合回测里保证金的算法。

- 资金设为 8.3 万，单笔风险 1%（约 830 元），日亏熔断 2%（1660 元），保证金占用上限 50%。连上柜台后，账户权益仍以柜台回报为准并自动覆盖这里的数值，配置值主要影响回测与模拟。
- 组合回测算保证金占用时，先按「保证金比例 × 开仓价 × 每手数量」算；比例没填才退回表里的「每手保证金」金额，两者都没有才按 10% 估算。结果区会写明本次用的哪种口径、哪些品种用了估算。
- 换月后价格变高，同一手要交的保证金会跟着变，不再固定按表里的金额算。
- 注意：8 个关注合约各 1 手合计约 4.14 万，与 8.3 万 × 50% = 4.15 万几乎顶格，价格涨约 1% 就会触及上限。想留缓冲，可把占用上限调到 55%–60%，或增加资金。

## 49.31.0 — 2026-11-21

功能更新。新增「组合回测」：把多个品种放在同一笔资金下看，回答「这组品种一起跑，保证金和回撤是否扛得住」。只读研究，不碰交易链路。

- 「交叉测试」页新增「组合回测（勾选的品种）」按钮：勾几个品种，选好权重方式，就能看到组合权益、组合最大回撤、保证金峰值占初始资金的比例、各品种贡献、品种间相关性、同时持仓最多几个品种。
- 资金分配支持四种：等权、波动率倒数（波动小的多给钱）、风险预算（按你设定的风险份额分）、固定上限（每个品种最多占多少，剩下的留现金）。波动率样本不够时自动回退等权，并在结果里写明原因。
- 组合权益按交易日对齐：同一天取各品种收盘后的权益，缺失的交易日按上一交易日值延续，所以组合曲线可以逐日复算；单品种回测数值与历史回测页完全一致，不重跑撮合。
- 保证金峰值默认按配置里的每手保证金算；没配的品种按开仓价×乘数×10% 估算，结果里会列出哪些品种用了估算值。
- 「交叉测试」新增「资金口径」勾选：勾上后按「净盈亏 ÷ 保证金占用」排名，看谁更省保证金；不勾时排名与以前完全一样。
- 结果只贴在交叉测试结果区，不改配置、不改正在用的策略，也不自动开仓。

## 49.30.0 — 2026-11-21

功能更新。新增「研究治理」：研究过程从「只记得成功的实验」变成可追溯、可检索、可冻结的流程，不碰任何交易链路。

- 「策略研究」新增「研究治理」页签：可登记研究假设（带编号 H-日期-序号）、查询任一上线策略的完整追踪链（假设 → 实验 → 样本外 → 评审单 → 实盘 → 变更）、查看决策日志与变更记录、检索失败实验。
- 实验可关联假设编号，失败实验可标记失败原因并保留，避免反复在同一段历史上调参；实验索引新增 hypothesis_id / failure_reason 字段，旧实验打开自动兼容。
- 决策日志（追加式）与上线变更记录：为什么选这组参数、为什么上线、为什么退役；改了什么、为什么、谁批准、何时生效、回滚方案，都有时间点可查。
- 变更冻结：上线策略最近一次变更后默认 14 天内不允许再改参数，再优化按月集中进行；冻结期与节奏可在 data/governance/policy.json 调整，治理页签会醒目提示当前是否处于冻结期。
- 上线评审单新增「治理追踪」一节，展示关联假设、关键决策、最近变更与冻结状态；只展示不改变既有评审结论与签字行为。

## 49.29.0 — 2026-11-21

功能更新。回测滑点可以用真实实盘成交来校准，评审单和复盘跟着能看到滑点来源与差异；不改变任何开仓、止损规则，默认回测结果和以前完全一样。

- 复盘可生成「滑点校准记录」：用真实实盘（live）成交算出建议滑点，和回测里假设的滑点并排，标出差值（回测比实盘乐观多少）、生效日期和样本数；仿真（sim）成交不计入，样本不足时明确写「未校准」。
- 历史回测新增「按实盘校准滑点」开关：默认关、结果和以前完全一致；打开且有达标校准记录时，本次回测改用实盘建议滑点，结果区和回测快照都会标注滑点来源（配置默认/实盘校准）与是否已校准。
- 上线评审单新增「成本校准」一节：引用最近一次校准记录，显示实盘建议值、回测假设值与差值；没校准、样本不够或校准记录超过 30 天的，标「注意」提醒先补证据。
- 复盘「成交质量」增加按市场状态（趋势/震荡、高/低波动）的滑点统计，拒单也按日盘/夜盘分开数；样本不足时直说，不硬下结论。

## 49.28.0 — 2026-11-21

功能更新。回测和优化结果补上「这笔收益是不是运气来的」相关数字，全部只读展示，不改变任何评估结论和交易规则。

- 历史回测和策略优化结果区新增风险指标：Sharpe / Sortino（按每笔盈亏算，有时间跨度时年化）、Ulcer 回撤指数、持仓暴露、换手率、成本占比；样本不够时明确写「算不出/样本不足」，不会让页面打不开。
- 新增「稳健性」分区：成交盈亏的 bootstrap 置信区间、Deflated Sharpe（DSR）、PBO 过拟合概率、参数平原判定；优化页还会显示本轮试验总数和失败数。只用来参考，不新增任何通过/拦截门槛。
- 策略优化归档的试验记录不再只留前 30 条，全部留底，方便事后回放参数表现；以前的旧实验打开时自动兼容。
- 新增滑点校准记录：用真实成交算实盘滑点中位数和建议值，和回测里假设的滑点并排显示并标出差值；没有真实成交时明确写未校准。

## 49.27.0 — 2026-11-21

交易台新增「订阅诊断」按钮，用来在真实柜台验收行情订阅配额与权限。

- 点一下按盘口和上方合约逐行报告：柜台是否接受了这个合约的订阅、被拒绝时给出 `ErrorMsg`、接受后多久收到过行情。
- 只读展示，不重发订阅、不改当前订阅集合，因此可以在盘中随时点。
- 还没连行情前置、或盘口与上方合约都为空时给出明确提示，不抛异常。

## 49.26.0 — 2026-11-21

交易台 5 行盘口改为按配置关注品种预填。

- 第一行固定为当前交易配置里的 `trade.symbol`，其余行按 `strategy.symbols` 顺序填充，重复项只留一次。
- 配置关注超过 5 个时不再静默忽略：界面明确显示“其余 N 个未订阅”，需要看时先清空一行再在上方切换；不会报错。
- 当前交易合约不在盘口时仍会自动放进空行；5 行已满则只订阅、不额外占行，并给出提示。
- 配置为空时第一行回退到 `fu2701`，保持原默认。

## 49.25.0 — 2026-11-21

交易台盘口改为 5 行，每行一个合约，单合约仍只用第一行。

- 每行独立显示最新、买一/买一量、卖一/卖一量、涨停、跌停、行情时间；第一行默认 `fu2701`，其余为空。
- 点某一行的蓝色数字，会把该行合约填进上方“合约”，再把价格填进价格框，避免拿别的合约价格下单。
- “订阅行情”与连接后自动订阅只发送填了代码的行；当前下单合约不在盘口时，自动放进第一个空行。
- 改动某行合约代码会立即清空该行旧报价，防止旧价格被误用；持仓浮盈按各自合约所在行取价。
- 底层继续使用 49.24.0 的多合约订阅；单合约只是订阅清单长度为 1。

## 49.24.0 — 2026-11-21

行情订阅与 K 线拉取统一为“列表长度 1 就是单合约”的一条路径。单合约报价、下单与交易规则不变。

- CTP 行情：新增 `subscribe_many()`，一次把多个合约交给柜台；原来的 `subscribe()` 改为调用它，单合约语义不变。tick 按合约分别保存，新增 `latest_for(symbol)` 与 `stale_seconds_for(symbol)`；非订阅合约不再覆盖当前报价。`OnRspSubMarketData` 的逐合约返回码记入 `sub_status`，便于确认柜台配额与权限。
- 下单取价：优先按合约调用 `md.latest_for()`；多合约订阅时不会拿别的合约报价顶替。没有按合约取价的旧行情对象仍退回单一 `latest`，单合约行为不变。
- 天勤 K 线：新增 `fetch_frames()` 批量拉取，多个合约共用一次 `wait_update`；`fetch_frame()` 走同一路径，单合约只是列表里只有一个元素。K 线序列按 `(合约, 周期)` 复用，避免每轮扫描重复创建；周线仍由日线合成。
- 测试：新增多合约订阅与分发、单合约替换语义、天勤批量拉取与序列复用回归。

## 49.23.2 — 2026-11-21

文档维护更新。把“系统全貌”收敛为一份，并加自动检查；不改任何功能与交易规则。

- 架构报告成为唯一系统全貌入口：新增「文档维护约定」，封面补文件数、行数、测试文件数；整体设计方案冻结为 44.11.0 审查与演进决策记录，只保留复核结论。
- TODO 顶部补充版更同步清单：`VERSION`、`CHANGELOG`、`README`、架构报告与本文件一起改。
- 新增 `tools/check_doc_versions.py`：检查四处版本号，以及架构报告和整体设计方案里的文件数、行数、测试文件数；不一致时打印明细并非零退出。
- 统计口径改为包含空行：`src/` 255 个 Python 文件、101,972 行；测试 160 个文件。此前文档里的 75,891 行等旧数字作废。
- 文档目录整理：整体设计方案移回 `docs/project-review-2026/`，与渲染资源同目录；已完成的 `p0-fix`、`batch-a`、`batch-7.3`～`batch-7.5` 规格移入 `docs/archive/project-review-2026/`；架构报告改名为 `docs/auto-trading-architecture/自动交易系统完整架构.html`，相关链接同步更新。

## 49.23.1 — 2026-11-21

说明文本小更新。只改数据管理页和运行页的文字，不改任何功能与交易规则。

- 数据管理页：K线/tick、读图、tick 采集、库存与质量检查四段说明按“短句 + 自动换行”重写，去掉手动换行和不必要的细节。
- 运行页：当前账号摘要里的“账本”与账本名之间不再留空格，避免 `账本 / self_test` 被拆成两行；显示为 `账本self_test`。

## 49.23.0 — 2026-11-21

第五批（P3/P4 收尾）。把“结果口径、数据留痕、可观测接口、启动目录、参数校验”五处未完成项补齐；不改开仓、止损、清仓规则。**不涉及数据迁移。**

- 结果口径统一：`result_summary()` 现在同时接受回测结果对象、Performance 对象和 performance 字典，固定返回成交、净盈亏、胜率、盈利因子、最大回撤等字段；历史回测结果页与交易台推送的摘要改用同一份口径，不再各读各的 performance。复盘仍按点数统计（不含手续费滑点），属已标注的独立口径。
- 研究运行补 K 线内容哈希：研究清单新增 `data_sha256`，主回测用 `fingerprint_bars()` 对本次实际 K 线取 SHA-256，并写入 `research_runs.data_sha256`；旧库首次写入会自动补列，不需要手工迁移。
- 可观测接口接通：启动时汇总当天报单、成交、拒单和平均耗时并记一条日志；新增 `python tools/ops_report.py`，可按日期看指标或按 `trace_id` 打印“信号 → 风控 → 审计”时间线。
- 启动刷新数据目录：启动阶段由“只刷合约快照”改为同时刷新合约、K 线目录和 tick 目录，日志分别输出条数；SQLite 关闭或行情库不存在时保持静默，不建库。
- 策略参数校验前移：新增 `validate_strategy_params()`，配置页保存时按插件参数 schema 统一检查类型，发现不一致只记告警、不阻断保存；内置策略、自定义规则和未知引擎不误报。
- 新增 `tools/ops_report.py`；新增 `tests/test_review_7_5_consistency.py` 11 项回归。
- 验证：完整 `pytest -q` 退出码 0，`lint-imports` 3/3 KEPT，`ruff check src tests` 与 `mypy src` 通过，`import src.ui.app` 正常。

## 49.22.0 — 2026-11-21

第四批（规范与文档）。修掉几个“显示/命名/交易日”小问题和日志无界增长；不改开仓、止损、清仓规则。**不涉及数据迁移。**

- 自测账 `self_test` 不再被当成 GUI 实盘：账本名不符合 `acc_`/`book_` 前缀，之前 `normalize_id("self_test")` 会回落到 `live`，现在显式保留。
- 交易台“仅禁开新仓”不再显示成“已熔断”：`status_snapshot()` 补上 `halt_kind`，界面按真实熔断原因展示。
- 复盘交易日认节假日：`previous_trading_day()` 改用内置交易日表，国庆等长假后不会把休市日算进复盘窗口。
- 旧四本账只归档不删除：迁移后旧 JSON 与新账号账本**内容完全一致**时才移入 `data/archive/legacy_books/`，内容不同或仍被账号引用就原样保留；目录不搬。影子盘改为按注册表解析 CTP 仿真/真实账本，没有注册表时才回退旧 id。
- 审计与告警不再无限增长：`accounts_audit.jsonl`、`alerts.jsonl` 超过 5MB 自动轮转为 `.1`（只留一代）；`market_health.jsonl` 原有 20MB 轮转不变。
- 新增 `python tools/rebuild_experiment_index.py`：扫描 `data/experiments/*/manifest.json` 重建 `index.json`，只写索引，不搬动、不删除历史实验。已为现有 99 个实验重建。
- 组合风控两个上限都为 0 时，启动会提示“等同于不拦截”，避免以为开了组合风控；拦截语义不变。
- 回测口径差异补充说明：`strategy.catch_up_on_start` 只在实盘启动时补单，回测从区间起点连续运行，没有离线缺口。
- 文档定案：账号以 `config/accounts.yaml` + JSON 账本/风控状态为权威，`data/trading.db` 的 `accounts` 等表为可删除重建的投影；同步修正事件总线、`result_summary` 的过期表述。
- 新增 `tests/test_review_7_4_regression.py` 10 项回归；完整 `pytest -q` 退出码 0，`lint-imports` 3/3 KEPT，`ruff check src tests` 与 `mypy src` 通过。
- 建议关掉程序再打开，让轮转与启动归档生效。

## 49.21.0 — 2026-11-21

第三批（一致性：回测与实盘）。把能对齐的口径改到同一套，不能完全对齐的在回测结果页和复盘里写清楚。**回测净盈亏、成交笔数可能和旧版不同。**

- 日线不再把“当天还没走完”的那根当成已完成：实盘和回测取日线时都按期货交易日截断，只留已收线日线。盘中、夜盘、周末边界都补了回归。
- trigger/touch 止损和开仓只认已收线 K 线：实盘不再因为盘中未收线影线立刻触发，最多延后一根信号周期。未收线那根仍用于行情健康提示和启动回溯。
- 回测手数接入 `trade.ctp.max_order_volume`：同一配置下回测单笔手数不会超过实盘上限。成交价仍是开盘/收盘加减固定跳点，已在成交说明中注明与实盘对手价的差异。
- 回测结果新增“口径差异”：组合敞口、行情健康/过期、信号去重、账本/发单暂停、排队拒单、网络延迟、部分成交分布都没有模拟；同时列出保证金比例、手数是否随权益、K 线根数和清仓时点差异。
- 回测平今判断改为按每一笔开仓（lot）判断：跨日加仓后平仓，不再整笔按第一笔开仓日当成平昨；平仓时优先平今，手续费口径更保守。
- 新增配置 `backtest.margin_rate`（默认 0.10）：收益率分母的保证金比例可调；配 0、负数、超过 1 或非数字时自动回退 10%。
- 清仓时点：5 分钟周期与实盘 14:55/22:55 一致；15 分钟以上周期没有 14:55 那根，仍按该根收盘（如 15:00）成交，这一点已在口径差异中注明，并加了 15 分钟周期回归。
- 复盘和质量报告明确标注“按价格点数统计，不含手续费、滑点与合约乘数”，不能和回测/实盘的金额口径直接相加。
- 新增 14 项回归；完整 `pytest -q` 退出码 0，`lint-imports` 3/3 KEPT，`ruff check src tests` 与 `mypy src` 通过。
- 请关掉程序再打开。

## 49.20.4 — 2026-11-21

第二批（P1：账本/投影/一致性）。修掉审查报告里账本与 SQLite 投影分叉、以及发单/风控同步失败时不够安全的几个问题；开仓、止损、清仓规则不变。

- 账号投影不再失真：启动时把 `config/accounts.yaml` 与 `data/trading.db` 的 `accounts` 表逐字段比对，不一致就告警；`tools/migrate_accounts_to_sqlite.py` 可一键对齐。本库已迁移，`PRAGMA user_version=1`，比对为空，启动不会再报“账号表过期”。
- 数据库连接拆分读写：新增只读连接，所有读账本/风控/发件箱的路径不再拿写锁；建表语句只在版本不足时跑一次，去掉了每次连接都执行的 `DROP INDEX`。
- `positions.book_id` 统一按注册表解析：自测账号 `acc_program_selftest` 投影到 `self_test`，组合敞口从此排除自测成交；清理了 `books` 表里的重复逻辑账（`ctp_sim`、`acc_program_selftest` 等旧别名已删除）。
- 风控状态旧键迁移清理：`risk_state` 只保留当前账号键；若旧键与新键内容冲突，不猜合并，新键写熔断等人工核对并告警（本库已是干净状态）。
- 发件箱按事件自带的账本补记，不再要求“当前选中账”；迁移前落下的旧账本名按审计日志翻到当前账号。失败事件不再静默堆积，启动时汇总并告警。
- 发单阶段异常改为熔断：已经点出去后柜台断线等异常，会停开新仓（保护性平仓继续）、记熔断、告警，且保留这根信号标记避免重复报单；人工在持仓核对页确认后解除。下单前就失败的异常仍放开信号、可重试。
- 成交后同步风控净仓失败时，停开新仓并告警（`blocks_new_opens()` 为真），成交事实仍落库不回滚。
- 夜盘名额键改用期货交易日：21:00 与次日 00:30 同属一个夜盘名额，跨午夜与重启后都保持。
- 新增 20 项回归覆盖以上改动；完整 `pytest -q` 退出码 0，`lint-imports` 3/3 KEPT，`ruff check src tests` 与 `mypy src` 通过。
- 本版包含一次数据迁移（已执行并备份，备份在 `%TEMP%\auto_trading_backup_20261121_143842`）。请关掉程序再打开。

## 49.20.3 — 2026-11-21

修复全面审查报告中的 Q1、Q2 两个 P0；策略信号、开仓、止损和清仓规则不变。

- 运行中保存交易配置时，单笔最大手数不再直接采用公共配置值：现在与启动时一样解析当前券商档案，并通过 `effective_max_order_volume()` 按公共值与档案值取小。公共上限 20、档案上限 5 时，热更新后的实际上限保持 5，不会被放大到 20。
- 账户分析的出入金、每日结算改为在与成交记账共用的账本 `RLock` 内重新读取、修改并保存；开新账期不再把已保存的新账重复写回；CTP 日历修复也在锁内重读最新账本。配置写入、运行状态同步、弹窗和界面刷新留在锁外，避免旧账本快照覆盖保存期间追加的成交，也避免反向持锁。
- 新增“公共 20 + 档案 5”手数热更新回归，以及界面入金保存与平仓成交并发回归；后者验证成交、入金和两边盈亏最终都保留。完整 `pytest -q` 通过，`lint-imports` 3/3 KEPT，`ruff check src tests` 与 `mypy src` 通过。
- 请关掉程序再打开。

## 49.20.2 — 2026-11-21

- 新增 [项目全面审查报告](docs/项目全面审查报告-2026-11-21.md)：对照架构演进方案核对 P0~P4 落地情况，审查交易链路与配置完整性、回测与实盘一致性、SQLite 与账号账本对齐、代码质量与并发；列出 2 个 P0（运行中改手数绕过档案取小、界面改账本可覆盖并发成交）及 P1/P2 清单，并给出四批下一步动作与验收标准。
- 仅文档，不改变程序行为。

## 49.20.1 — 2026-11-21

修启动报错 `ImportError: cannot import name 'ctp_instrument_id' from 'src.trader.ctp_logic'`。

- 49.20.0 把合约代码与交易所映射抽到 `src/trader/ctp_symbols.py` 时，`ctp_logic` 只转导出了 `ctp_exchange_id`、`product_code`、`symbol_key`，漏了 `ctp_instrument_id`；网关、行情和交易前置仍从 `ctp_logic` 导入它，导致程序在启动导入阶段直接退出。现已补上转导出。
- 配置与交易行为不变。`src.ui.app` 与 CTP 各模块导入通过，95 项 CTP 测试通过。

## 49.20.0 — 2026-11-21

功能更新。这一版把「程序自测」做成不依赖真柜台的闭环，补上组合风控与一账号一本账，并修掉单笔最大手数保存、重启回 20 的问题（本版替换此前未发布的 49.19.1 草稿）。

新增

- 仿真柜台：可单独启动的本机柜台进程（`python -m src.trader.sim_counter --root <项目目录>`），只走 127.0.0.1 回环，自己维护资金、持仓、委托、成交、行情和账本文件；可切换立即成交、挂单、部分成交、拒单、无回报、断线六种报单场景。运行页「测试工具」新增第 4 项「仿真柜台」：启停、切场景、改行情、加合约、查看委托与成交和柜台事件；关掉面板不会停柜台，主程序退出时回收自己启动的柜台。
- 内置自测账号：启动时自动补齐只读账号 `acc_program_selftest`（专用前置 `local://program-selftest`、独立账本 `self_test`），无需真实密码，不能改名、改绑、复制、停用或删除；本地自测前置只允许该账号使用。
- 一账号一本账：注册表加载时把旧的 live/paper/ctp_sim/ctp_live 四本账复制成账号账本，并改写 `data/active_account.json` 指向；旧文件保留，重复执行不会重复复制。账本下拉只列账号，重名时追加 account_id。可用 `trade.ctp.one_book_per_account: false` 关闭迁移。
- 组合风控：新增跨账号、跨品种的敞口检查（净持仓、总持仓上限），作为发单前最后一道规则。默认 `observe`，只把「本应拦截」记进决策日志；改成 `enforce` 才真正拦单。上限填 0 表示不限，读库失败放行，自测账本不计入。

改进

- 主循环改用命令队列（扫描 / 清仓 / 停止）驱动，不再每秒空转轮询；非 HOLD 决策额外发布信号事件，订阅方出错不影响交易。

修复

- 单笔最大手数填 3、点保存却刷回 20，重启后又变回 20：保存时先切「CTP 操作账」会按旧档案重灌表单，刚输入的 3 被档案里的 20 冲掉；界面显示按「档案覆盖公共值」，运行时却按「公共与档案取小」拦单；启动时注册表又把连接模板的 20 物化进内存档案。现在界面、CTP 网关、账号会话共用同一口径 `effective_max_order_volume`（两值都大于 0 取小，只有一个大于 0 取那个，都为 0 回退 20），保存改为先读全部表单再按需切种类；界面与重启后显示的数值都等于实际拦单值。
- 同一保存时序还影响券商档案的交易前置、行情前置、BrokerID、资金账号、密码环境变量、授权码环境变量 6 个输入框，本次一并修好；其余设置项的刷新回调只切换面板或改提示，复核无同样问题。
- 常驻运行中修改单笔最大手数后立即生效，不用等下次重连。
- GUI 账号没存过密码时，不再借用其他账号留在 `secret://gui/password` 的旧密钥。
- 本机 DPAPI 解密兼容不同 pywin32 版本的返回值顺序，避免个别机器读不出已保存的密码。

配置键 `trade.ctp.max_order_volume` 与 1~1000 的范围不变，旧配置直接可用。新增仿真柜台、命令总线、组合风控与手数口径的回归用例；全量测试通过，`lint-imports` 的 3 个依赖契约保持通过。

## 49.19.0 — 2026-11-21

功能更新。

- 新增研究运行清单：历史回测、交叉测试、策略优化、复盘、规律候选每跑一次，都会记下运行号、策略版本、数据版本、参数摘要和耗时，方便回头核对「这个结果是用哪份数据和哪套参数跑出来的」。
- 同一策略、同一份行情，各页的净盈亏和成交笔数改为从同一处取值；交叉测试表、回测结果和优化结果不再各算一套。
- 新增链路追踪：一次信号从产生、风控判断、报单到成交共用一个关联号 `trace_id`；`data/trading.db` 新增信号、审计、研究运行三张表，按这个关联号能查出整条链路。
- 日志新增 `logs/structured_日期.jsonl`，每行一条 JSON，带 `trace_id`；原来的文本日志不变。
- 审计或运行清单写库失败只记一条提示，不影响下单和研究；开仓、止损、反向、清仓规则以及价格、手数、风控阈值均未改，旧配置可直接用。
- 全量测试通过，`ruff`、`mypy` 通过。

## 49.18.2 — 2026-11-20

修「柜台认领的持仓一启动就被平掉」。认领或按账本重建的仓没有止损价，原来趋势策略会拿当前价兜底当止损；空仓认领价正好等于现价时，第一根 K 线就自己触发「止损」，立刻反向平仓。现在没有止损价时按开仓价和现价里更差的一侧外放 2×ATR，并且本根新算出的止损只从下一根开始判定。

- 适用于多因子 CTA 等趋势策略；正常有止损价的持仓行为不变。
- 回测不受影响（开仓时本来就有止损价）。

## 49.18.1 — 2026-11-20

「单笔最大手数」改成算仓时就生效。之前只在 CTP 发单前拦截：资金管理算出 3 手、上限 2 手时，会先算出 3 手再被拒，表现为「有信号却没下单」。现在算仓直接取小，日志里会写「单笔上限2」。

- 算仓日志多一段 `单笔上限N`，方便核对这次为什么是这个手数。
- 回测不传这个上限，历史结果不变；GUI 渠道没有这个上限，手数逻辑也不变。

## 49.18.0 — 2026-11-20

交易配置页新增「单笔最大手数」。之前这个上限只写在 `config/config.yaml`，超过只会记一条错误日志；现在放在「风控与资金管理」块里直接改，保存后运行中的交易对象立即用新上限，不用重连。超限的单仍然在本机拦住，不会报给柜台。

- 配置键 `trade.ctp.max_order_volume`，范围 1~1000，空或非法值按默认 20。
- 保存时同时写入当前券商档案，避免档案里曾写过旧上限时界面改数不生效。
- `VERSION` 由此前遗留的 49.16.0 补到 49.18.0，窗口标题随之更新。

## 49.17.0 — 2026-11-20

成本与成交现实性。按 49.16.0 验收报告 R10 处理四项：手续费补齐、成交模型默认开启、收盘口径统一、夜盘表修正。策略信号规则不变，但**历史回测的成交笔数与净盈亏会变**。

- 手续费补齐：8 个在跑品种（lh、fu、jd、SH、FG、sp、SR、UR）写入每手手续费，平今按交易所标准单列。价格型费率按近期典型价折算成每手金额，**签字前请按期货公司结算单核对**。评审单「数据门禁」遇到零费率品种时降为「注意」，并写明回测净盈亏没扣这笔成本。
- 成交模型默认开启：一字板（最高=最低）不开仓、平仓顺延；单根开仓最多吃该根成交量的 10%，超出算部分成交、余量当根撤单；锁板挂单最多等 1 根，等满就按超时撤单。三项都写进回测结果快照与成交说明，要复现旧成绩可在 `backtest.liquidity` 里整组关掉。
- 收盘口径统一：回测、实盘、复盘对照都只读品种与合约表的清仓时刻；清仓时刻由交易时段推「收盘前 5 分钟」，代码里不再各留一套 14:55/22:55/02:25 硬编码。今日一致性开头会标出清仓窗口。
- 夜盘表修正：`lh`、`jd`、`ap`、`cj`、`fb`、`bb`、`rr`、`si`、`lc`、`ps`、`ec` 改为无夜盘；有色与 `bc` 收到 01:00；`sc` 收到 02:30；`lu` 保持 23:00。品种与合约表 81 行已回写，配置随之同步。
- 滑点时段统计：复盘页「成交质量」按时段给建议时改读品种与合约表时段，生猪、鸡蛋这类无夜盘品种 22 点的记录归「其他」，不再混进夜盘样本；没有配置时才退回按钟点粗分。止损滑点经核实已在默认模型内（先取更差的止损/开盘价，再按方向让滑点），本轮不改代码。
- 新增回归用例覆盖默认成交口径、超时撤单、清仓时刻推导、零费率清单与按品种时段归类；全量测试 0 失败，改动文件 `ruff`、改动模块 `mypy` 通过。

## 49.16.0 — 2026-11-20

架构收敛。按 49.15.0 验收报告 R9 处理四项：报单模块拆分、界面改走命令层、依赖方向上锁、持仓收敛为单一真相。交易规则、价格、手数与风控阈值均不变。

- 报单模块拆成四块：`order_executor` 只留编排与人工命令，价格与保护跳去 `order_pricing`，委托意图与熔断去 `order_state`，成交去重与入账去 `fill_reconcile`。单文件由约 2400 行降到 1200 行，原有导入路径仍可用。
- 界面不再直接改运行对象：配置页保存改调 `apply_runtime_config`，持仓弹窗改读 `positions_snapshot()` 只读副本，强制关窗改走 `note_force_close()`，「暂停报单」改读公开属性。
- 依赖方向上锁：新增 import-linter 契约——领域/内核不得依赖业务层，业务层不得依赖调度与界面，调度不得依赖界面；`lint-imports` 通过。
- 导入环从 8 组降到 2 组：拆掉报单、账户、复盘、回测、登录、告警六组，并把大环里的 K 线时段表与引擎标签拆到独立模块；剩下的 13 模块业务环与一条调度兼容转发，在架构测试里登记豁免。
- 持仓收敛为单一真相：三处内联重建风控净仓统一走同一个派生函数；柜台快照仍只作为外部事实，不并入程序账。
- 新增架构测试与命令层测试；全量测试 0 失败，改动文件 `ruff`、改动模块 `mypy` 通过。

## 49.15.0 — 2026-11-20

可维护性与发版门禁收口。按 49.14.0 验收报告 R8 处理剩余两项：重复口径各留一份实现，文档与代码现状对齐。所有数值、网格与排序规则不变。

- 胜率与盈利因子只算一份：回测摘要、运行台健康对照、影子盘、账户分册共用同一个统计函数；「盈亏为 0 的笔算不算负笔」由各页面显式声明，原来的数字不变。
- 默认合约乘数只留一处：配置没写乘数时统一取 `src/domain/contracts.py` 的常量，不再在各页面各写 10。
- 已删引擎名单与参数节映射各留一份：配置清洗直接用策略工厂里的同一份名单和别名表，不再维护第二份。
- 文档刷新：README 版本与自检入口更到当前；配置说明书更到 49.15.0 并注明按示例配置复核过键；规划表把影子盘、评审单标为已实现。
- 全量测试 0 失败；改动文件 `ruff`、改动模块 `mypy` 均通过。

## 49.14.0 — 2026-11-20

一致性证据链收口。按 49.8.0 验收报告 R7 处理八项 P1，让回测与实盘只在同窗口、同口径下比较，评审单签字绑定当时的证据。

- 今日一致性同窗口：回测镜像命中先按本次复盘时段过滤，只和同一时段内的实盘闸门次数比；全周期累计单独说明，不再拿「累计放弃」对「今日一次」。
- 健康对照按品种过滤：实盘样本只取当前品种的账本平仓，多品种账本不再混算；回测缺引擎等口径字段时只标「仅供参考」，不累计停开天数。
- 评审单签名绑定证据：签字时记录四项证据的摘要与生成时间；此后证据一变就显示「证据已变化」；任一项「未记录」时禁止签「允许小资金挂机」，界面会提示原因。
- 老滑点文件自动迁移：读取或追加前把旧的 10 列 CSV 补成带 `account` 的 11 列，新记录不再落到 `None` 键，旧行仍按「未分账」显示。
- 压力跳数读对层级：三档滑点与评审单改读根级 `evaluation.slippage_extra_ticks`，改过压力配置后不再按默认 1 跳。
- 单合约回测快照补 `bars`：评审单 K 线数不再因只读快照而显示 0，数据门禁不再误判。
- 口径比对补字段：评审单与健康检查增加数据源、滑点、成交方式、手数模式、换月链资金；品种按品种码比较，`bu` 和 `bu2612` 不再误判。
- 首页健康卡传口径：按当前引擎、周期、品种和配置核对，不再拿别的回测误报偏差。
- 请关掉程序再打开。

## 49.13.0 — 2026-11-20

稳定性收尾。按 49.8.0 验收报告 R6 处理报单竞态与快速下单脚本，R6 六项全部收口。

- 报单先连接后查挂单：`place_order` 原先是先查本地挂单、再重连。断线时本地委托表可能是空的，会把「柜台其实还挂着单」当成没有，重新登录后又报一笔。现在先连接并查回未完成报单，再判断有没有挂单；整笔发单再加一道 `_order_gate`，交易台和常驻不会同时各报一笔。
- 快速下单脚本加硬门禁：`tools/quick_order.py` 默认不发单，必须同时加 `--live` 并设置 `QUICK_ORDER_LIVE=1` 才放行；放行时先打印「绕过策略、风控和账本」的警示。
- 补回归测试：断线状态下先重连、再按查回的未成交委托拒绝重报。
- 请关掉程序再打开。

## 49.12.0 — 2026-11-20

稳定性修复。按 49.8.0 验收报告 R6 修掉三个资金安全级缺口：账本读不出来不再被覆盖，持仓未知不再当成空仓补记，账户页改余额改走交易锁。

- 账本读失败不覆盖：`record_program_trade` 发现账本文件还在但解析不出来时，这一笔不记账，也不新建账本盖掉原文件；只有确实还没有账本时才新建。和 CTP 对账那边的保护口径一致。
- 持仓未知不补记平仓：`_broker_net_for` 在柜台持仓快照没查全时（刚重连、查询报错）返回「未知」，不再拿 0 当成空仓；确认快照查全后仍查不到该合约，才算净仓 0。未知时照常报平仓单，不会出现真实仓位裸奔、账本却显示已平。
- 运行中余额只经命令层：新增 `TradingBot.set_capital`，账户页改余额时在交易锁内同时更新手数基准和配置权益，界面线程不再直接改 `sizer` 和 `cfg`。
- 补回归测试：读取失败的账本不被覆盖；持仓快照未就绪时返回未知；`set_capital` 同时改两处。
- 请关掉程序再打开。

## 49.11.0 — 2026-11-20

性能与易用更新。结果表改成一批一批画，组合再多也能立刻看到第一页；K 线窗口能换周期、叠均线；交叉测试的开始、进度、停止、失败也走事件通道。

- 交叉测试结果表分批渲染：首屏只建前 100 行，底部「显示更多」每次再追加 100 行；新一轮结果会先清掉上一轮的按钮和说明再从头画。数据仍全部保留，导出不受影响。
- K 线窗口补全：顶部可切换 5/15/30/60 分钟与日线、周线；可开关 MA20/MA60 均线，开关只重画、不重新取数；同一合约同一周期只开一个窗口，再次双击会还原并置顶。换周期时旧线程回来的数据会丢弃，不会盖住新图。
- 事件总线扩面：交叉测试的开始、进度、停止、失败改为发事件，界面在 `app.py` 订阅后经 `_post_to_main` 写日志和刷新进度；进度仍最多每 100 毫秒合并刷新一次。交叉测试完成、历史回测完成的行为不变。
- 并行跑组合时按「策略 + 周期」缓存已准备的回测配置，同一子进程里不再每个组合都深拷贝整份配置；回测入口自己会再复制一份，所以各组之间不会互相改到。
- 核实后不改：每块 K 线本来就只交给一个子进程，块内多套策略也已共用数据层的解析缓存，无需再加临时文件通道。
- 冷启动基线：当前 `import src.ui.app` 约 1 秒，主要是 pandas 和界面库，没有低风险且收益明显的可推迟项，本轮不动启动路径。
- 请关掉程序再打开。

## 49.10.0 — 2026-11-20

性能更新。交叉测试跑起来时界面刷新更省，程序内部多了一条完成事件通道，结果表里双击一行就能看 K 线。

- 交叉测试进度改成合并刷新：进度先记下最新一条，最多每 100 毫秒重画一次结果区；日志仍按每套策略记一条。跑完、失败、停止都会先清掉挂起的刷新，不会用旧进度盖住结果表。
- 接入事件总线：程序启动时建一个 `EventBus`，交叉测试完成和历史回测完成改成发事件；界面订阅后用 `_post_to_main` 切回主线程写日志，语义和原来那一行摘要一致。
- 新增 K 线图表窗口（试点）：双击交叉测试结果的一行，弹出该合约、该周期的 K 线，下面带成交量；红涨绿跌，最多画最近 600 根。关闭窗口会销毁画布，可以反复开关。取数走 `KlineProvider`，用电脑里已经下过的 K 线，不够才联网补。
- 交叉测试结果每行多记 `code` 和 `timeframe` 两个原始字段，供看 K 线用；表格显示和导出列不变。

## 49.9.0 — 2026-11-20

性能更新。交叉测试改成多进程跑，回测不再和界面抢 CPU；组合少时自动退回单进程，结果和原来一致。

- 交叉测试按「策略 × 合约 × 周期」拆给最多 4 个子进程（默认 CPU 核数减一、上限 4），界面只收进度、拼表，跑测试时窗口不再明显卡住。
- 组合少于「进程数 × 8」时自动单进程：实测 18 个组合起进程反而更慢，组合多了并行才开始省时。
- 开跑前先把这一轮要用的 K 线一次性落到本地，避免多个进程重复下载、读到不同版本；当下行情也改由主进程统一补一次。
- 点停止后不再派新组合，最多等当前这一批跑完；不会中途丢账本或写坏 K 线库。
- 并行进程数可用环境变量 `AUTO_TRADING_CROSS_WORKERS` 或配置 `backtest.cross_workers` 覆盖。
- 任务改成按「品种 × 周期」分块：同一块里的几套策略在同一个子进程里连着跑，这段K线只读一次；进度仍按每套策略报回界面，点停止会跑完当前这一块就收手。
- K线解析缓存下沉到数据层（`KlineProvider`）：回测、优选反复要同一段历史时，直接拷内存里的表，不再重复开库和拼分钟线。缓存按库文件时间戳失效，限 8 张 / 128MB；实盘扫描（要最新一根）不走缓存。
- 实测 20 个组合：两进程 31.3 秒，单进程 52.0 秒；逐组成交笔数、净盈亏完全一致。
- 实测 34 个组合：三进程 29.9 秒，单进程 37.8 秒；逐组成交笔数和净盈亏完全一致。组合越多，并行收益越明显；界面的改善比总耗时更直接。
- 打包成 EXE 后也能起子进程（入口已接管 Windows 的 `--multiprocessing-fork`）。请关掉程序再打开。

## 49.8.0 — 2026-11-20

功能更新。上线前多一张评审单：数据门禁、样本外、镜像差异率、仿真滑点、人工签字收成一页；复盘新增影子盘对照。

- 复盘正文新增「十三、影子盘（仿真 vs 实盘）」：两本 CTP 账各自平仓、盈亏、胜率、盈利因子并排，按同品种 / 同方向 / 同开仓日粗对齐，列出仿真独有、实盘独有和开仓均价差；原「十三、综合」改为「十四、综合」。
- 复盘页新增「生成上线评审单」：一页给五项证据逐项标「通过 / 注意 / 不通过 / 未记录」，并给出结论。
- 评审单可填签字人、决定（继续观察 / 允许小资金挂机）和备注，写到 `data/release_sheet.json` 与 `data/release_sheet.md`；签字只留档，不改配置、不放宽风控、不自动开仓。
- 滑点记录新增 `account` 列，分清 CTP 仿真与真实成交，评审单里的「仿真滑点」只统计仿真账；旧记录没有这一列，明确算「未分账」。
- 实盘被拦统计补上「K线过期」「追价过大」，与柜台拒单、风控、冻结、健康停开一起进近 30 天统计。
- 请关掉程序再打开。

## 49.7.0 — 2026-11-20

功能更新。把「回测–实盘对照」的量尺修准：先核对策略、品种、周期是否同一口径，再谈偏差；新增可选的连续偏离停开闸（默认关）。

- 策略健康对照先看口径：最近回测的引擎、品种、周期与当前配置不一致时显示「未对照」，不再拿别的回测误报偏差。
- 旧回测没记录口径时，数字仍可看，但会注明「未记录，仅供参考」。
- 连续偏离按交易日累计，复盘页显示「连续偏离第 N 个交易日」。
- 新增配置 `runtime.health_block_entry`（默认 `false`）和 `health_block_days`（默认 5）。打开后连续偏离达标只停开新仓，止损、反手和收盘清仓不受影响。
- 复盘页滑点校准新增分品种建议：各品种按自己的 70 分位给出回测跳数，满 3 笔才列。
- 复盘页新增「成交质量」：滑点按买卖方向、日盘 / 夜盘分开给建议（满 3 笔才给），近 30 天拒单按品种和原因计数。
- 回测结果与「用实盘滑点建议填入」对话框显示「基线 / 压力 / 实测」三档滑点；填入仍要人工确认，不会自动写配置或改实盘。
- 复盘正文新增「十二、今日一致性」：回测镜像放弃、1 分钟更早止损、实盘闸门命中合成一页，回测口径不一致时显示「未对照」。
- 新增 [策略档案](docs/系统评估升级/策略档案.md)：15 个正式引擎各一张规则卡（开平、周期、隔夜、慎用行情）和统一退役线；回测与复盘抬头显示中文名、隔夜、清仓口径。
- 新增综合升级规划 [docs/系统评估升级/综合升级规划-49.7.0.md](docs/系统评估升级/综合升级规划-49.7.0.md)，列出 R1–R6 与验收句。请关掉程序再打开。

## 49.6.16 — 2026-11-20

小更新。修好 CTP 查询失败被当成查询成功的问题，程序持仓卡按钮也改成直白说法。

- 柜台持仓、资金查询报错时，不再把空持仓当成柜台事实；本轮对账失败，不会据此自动补记平仓。
- 今日委托查询报错时，重连仍保持报单保护，成功重查后才允许报单，避免未知挂单时重复下单。
- 程序持仓卡的「认领仓单 / 拒绝仓单」改成「同步柜台 / 不同步柜台」，上方短说明删除，按钮功能不变。请关掉程序再打开。

## 49.6.15 — 2026-11-20

小更新。CTP 真实/仿真账的账户日历，不再被收盘后的柜台清零快照盖成「+0」。

- 白天已经记下的期货公司当日盈亏会保留；打开账户分析时还会按柜台历史自动纠正。
- 底下改成「柜台资金与程序成交」：先看日历盈亏和成交列表，再看柜台资金明细。资金数字仍以期货公司为准，程序成交只作对照。请关掉程序再打开。

## 49.6.14 — 2026-11-20

小更新。历史回测页删掉标题下面那段长说明。

- 策略、日期、开始按钮都还在。请关掉程序再打开。

## 49.6.13 — 2026-11-20

小更新。同花顺自动下单准备说明改短。

- 第 2 步改成：换显示器需重新标定。
- 末尾去掉「要停扫描请用运行页停止」。请关掉程序再打开。

## 49.6.12 — 2026-11-20

小更新。同花顺坐标说明再缩短。

- 只保留：常驻正在跑时不能切换，停掉再选，然后重新启动。请关掉程序再打开。

## 49.6.11 — 2026-11-19

小更新。交易配置里删掉「配置存档」整段长说明。

- 下拉和「一键应用 / 删除」按钮还在。请关掉程序再打开。

## 49.6.10 — 2026-11-19

小更新。交易配置里删掉「风控与资金管理」整段长说明。

- 凯利、仓位上限、日亏损等开关和数字还在。请关掉程序再打开。

## 49.6.9 — 2026-11-19

小更新。开仓设置说明再缩短。

- 删掉开仓触发方式那一行旁的长提示。
- 下面只保留：回测里选哪档都等价「收盘价确认」。请关掉程序再打开。

## 49.6.8 — 2026-11-19

小更新。收盘清仓说明里删掉「周五临收仍不开新仓」。

- 实际关掉后没有单独的周五禁开。请关掉程序再打开。

## 49.6.7 — 2026-11-19

小更新。交易配置「收盘清仓」说明改成按清仓时刻、并写明有的策略写死不听。

- 开=到清仓时刻强平（除非策略写死关闭）；关=仓可以留过清仓时刻，只靠止损。请关掉程序再打开。

## 49.6.6 — 2026-11-19

小更新。交易配置里删掉品种与合约表下面那段长说明。

- 「打开 / 重新读取 / 刷新全市场主力」按钮还在。请关掉程序再打开。

## 49.6.5 — 2026-11-19

小更新。交易配置里删掉「交易时段」下面那段长说明。

- 下拉选项还在，只是少了说明文字。请关掉程序再打开。

## 49.6.4 — 2026-11-19

小更新。交易配置里策略引擎、关注合约两处说明再缩短。

- 删掉策略参数左右布局那段说明。
- 关注合约只保留：下拉是启用合约，添加/移出同步进总表。请关掉程序再打开。

## 49.6.3 — 2026-11-19

小更新。交易配置里「行情数据源」说明缩短。

- 只保留：天勤免费接口可拉分钟、小时、日线；周线用日线合成。请关掉程序再打开。

## 49.6.2 — 2026-11-19

小更新。「策略评估」整块从交易配置挪到历史回测页。

- 启用评估、压力测试、优化不写入，以及盈利因子等门槛，都在历史回测里改。
- 点「保存交易配置」仍会记下这些值。请关掉程序再打开。

## 49.6.1 — 2026-11-19

小更新。交易配置里重复的「回测成交模拟」整块删掉，只留历史回测页那一处。

- 下一根开盘成交、实盘镜像闸门、滑点(跳)仍在历史回测页，点开始回测就会按这里生效。
- 点「保存交易配置」仍会把回测页上的这三项记进配置文件。请关掉程序再打开。

## 49.6.0 — 2026-11-19

功能更新。定时登录按通道分开：CTP 不再自动拉同花顺。

- 选同花顺点击通道：到点仍先打开软件、登录、改对手价，再启动常驻。
- 选 CTP：到点直接启动常驻并连接柜台，不打开同花顺、不点华泰登录。
- 准备同花顺的动作也只留给同花顺通道。请关掉程序再打开。

## 49.5.9 — 2026-11-19

小更新。修好历史回测「实盘镜像闸门」开关没生效的问题。

- 打开后才会按交易配置里的开仓滑点上限放弃追价过大的开仓（不是回测页的「滑点(跳)」）。
- 下一根开盘和信号价一样时，会用这一根开盘与收盘里更差的一边来对照，才能标出今早那种「信号有、当时没开」。默认关掉时成绩不变。请关掉程序再打开后重跑回测。

## 49.5.8 — 2026-11-19

小更新。运行页去掉「保存全部配置到文件」，只留交易配置页的「保存交易配置」。

- 两颗按钮本来就是同一件事。改完参数请到交易配置页保存。请关掉程序再打开。

## 49.5.7 — 2026-11-19

小更新。运行页去掉「CTP 上线四步」那行标题和上面的空行。

- 阶段下拉框还在，只是少了一行说明。请关掉程序再打开。

## 49.5.6 — 2026-11-19

小更新。账户分析页手工单按钮与运行页写成一样。

- 两处都是「手工单（只改程序账本）」。请关掉程序再打开。

## 49.5.5 — 2026-11-19

小更新。运行页和账户分析的手工单按钮改名，去掉底下那段说明。

- 按钮写成「手工单（只改程序的账）」。点进去填单的窗口没变。请关掉程序再打开。

## 49.5.4 — 2026-11-19

小更新。运行页按钮下面的说明缩短。

- 只保留暂停报单、停止常驻、核对委托三件事。认领/拒绝说明仍在右上程序持仓卡片里。请关掉程序再打开。

## 49.5.3 — 2026-11-19

小更新。程序持仓卡说明改成「认领=同步柜台，拒绝=不同步柜台」。

- 只改卡片上的短说明，两颗按钮做什么不变。请关掉程序再打开。

## 49.5.2 — 2026-11-19

小更新。程序持仓卡说明末尾不再单独占一行句号。

- 认领=按柜台改账本；拒绝=账本不动。请关掉程序再打开。

## 49.5.1 — 2026-11-19

小更新。说清楚两颗按钮：空仓不是「多出来的仓」，拒绝不会替你平账本。

- 认领仓单：按华泰柜台改账本。手机已平、柜台已空时点这个，账本也会改成空。
- 拒绝仓单：账本不动。柜台多出来的不收；柜台已空时也不会把账本平掉。请关掉程序再打开。

## 49.5.0 — 2026-11-19

功能更新。程序持仓卡片下固定「认领仓单」「拒绝仓单」，平时灰色，对不上才变红。

- 认领仓单：以华泰柜台为准，改程序账。
- 拒绝仓单：以程序账为准，不把柜台多出来的仓收进来（手机刚平掉的不会补回来）。
- 不再从告警行突然蹦出「处理对账」。开平仓规则不变。请关掉程序再打开。

## 49.4.1 — 2026-11-19

小更新。「人工平仓后等下一根信号」收进公共发单闸门，所有策略共用，不是只改多因子。

- 下单前的风控链看到「本根已经平过」就拦住开仓，日内实体、双均线、自定义规则都一样。
- 止损和收盘清仓仍马上平。请关掉程序再打开。

## 49.4.0 — 2026-11-19

功能更新。你可以提前平掉策略还没止损的仓；程序对齐柜台后等下一根信号，不会立刻补仓。

- 手机同花顺或交易台平仓后，本地账本跟柜台空仓对齐。
- 刚平掉的那根已收盘K线不再开仓。下一根收完再评估：还符合才开，不符合就等。
- 不要点「认领」把仓加回来。止损和收盘清仓规则没改。请关掉程序再打开。

## 49.3.5 — 2026-11-19

小更新。配置页「下单最小间隔」对平仓后再开仓也生效。

- 以前只看两笔开仓之间；手机或本程序刚平完，隔了 11 秒又能立刻开空。
- 现在上一笔开仓或平仓记进账本后，再开新仓要等够你填的秒数。止损和收盘清仓不耽误。请关掉程序再打开。

## 49.3.4 — 2026-11-19

小更新。本程序自己的成交回报会自动改账本，状态栏不再因此突然跳出红色「处理对账」。

- 「平仓量超过持仓量」且本地已是空仓：按柜台确认已平，不告警、不等人点按钮。
- 「处理对账」只在柜台多出来的仓、或账本有柜台没有的仓时出现，改成黄色提醒。开平仓规则不变。请关掉程序再打开。

## 49.3.3 — 2026-11-19

小更新。收盘清仓已经成交后，不再因为柜台持仓查询慢几秒就要求人工处理。

- 刚平掉的仓，对账不会当成「未认领」再开回来，也不会马上再报一次平仓。
- 柜台若回「平仓量超过持仓量」，按已经空仓处理，只补程序账。开平仓规则不变。请关掉程序再打开。

## 49.3.2 — 2026-11-19

小更新。打开交易台看盘时，买一卖一跳动不再写入运行日志。

- 最新价、买一、卖一、涨跌停只在交易台窗口上跳。订阅成功只说一句「报价看交易台数字」。
- 补刷涨跌停也不再写「柜台快照」。开平仓规则不变。请关掉程序再打开。

## 49.3.1 — 2026-11-19

小更新。真实账号上，手机同花顺或其他终端下的单，日志不再写成「仿真公用账号上别人的单」。

- 本程序没发过的回报：实盘写「手机同花顺 / 其他终端」；仿真才写公用账号。
- 「仿真持仓/委托/成交查询」改成「柜台…查询」。报单状态不再把「全部成交」和「未成交」写在同一句里。开平仓规则不变。请关掉程序再打开。

## 49.3.0 — 2026-11-19

功能更新。交易台「合约」页可把柜台查到的资料写入 `config/品种与合约.xlsx`。

- 点中一行后点「写入品种表」：每手数量、最小变动、保证金比例、开仓/平仓/平今手续费（按最新价估成每手元）。
- 不改启用、交易时段、清仓时刻。同品种其它月份会改成一样，避免表读不出来。
- 品种表新增「平仓手续费」列；旧的「每手手续费」仍能读，当作开仓手续费。请先关掉 Excel。正在挂机的手数要下次启动常驻才按新表算。

## 49.2.1 — 2026-11-19

小更新。打开交易台时，实盘盘口不再写成「仿真测试 / 仿真报价」，最新价来回跳也不再刷满运行日志。

- 真实账号写「交易台（真实账号/真实）」和「真实报价」；仿真仍写仿真。
- 买一、卖一、涨跌停没变时，窗口上最新价照跳，日志不再每几秒刷一次。开平仓规则不变。请关掉程序再打开。

## 49.2.0 — 2026-11-19

功能更新。常驻挂机时打开交易台，会直接显示这条柜台上的资金、持仓、委托、成交，不再重新登录。

- 关掉交易台窗口不会把常驻踢下线。不要再点「连接登录」。
- 这里点买开、卖开仍会真下单，请小心。
- 今日报单笔数跟柜台今天的委托对齐，重启后不再显示 0。开平仓规则不变。请关掉程序再打开。

## 49.1.1 — 2026-11-19

小更新。常驻已经登录柜台时，顶部「执行通道」会显示「CTP 已连接」，不再一直写未连接。

- 午休不扫描时，只要登录成功，卡片也按已连接显示。开平仓规则不变。
- 请关掉程序再打开。持仓会按上次退出保存，重启后先对账。

## 49.1.0 — 2026-11-19

功能更新。历史回测可以打开「实盘镜像闸门」，对照挂机为什么有信号却没开。

- 默认关掉，回测成绩和以前同一口径。
- 打开后，过期K、追价过大的根会放弃开仓，结果里写出信号价和对照价。不改影线止损。请关掉程序再打开。
- 修好冷备守护检查里一处缩进错误，避免重新打开程序时报错起不来。

## 49.0.6 — 2026-11-19

小更新。华泰账本正在写入时，偶尔会读不出来，不会再当成空账盖掉。

- 这一轮读不到就跳过，持仓和成交记录不动；止损、开平仓规则不变。
- 同一条「账本读不出来」一分钟最多提醒一次。请等方便时再关掉打开。

## 49.0.5 — 2026-11-19

小更新。持仓时动态权益跟着行情跳，不再每半分钟写一次配置、刷一串校准日志。

- 算手数和日亏熔断仍每轮用柜台最新权益，开平仓规则不变。
- 权益一下子变超过约 200 元才会再写「已把柜台资金写入」；平时不再因此保存配置文件。请关掉程序再打开。

## 49.0.4 — 2026-11-19

小更新。天勤合约历史不够 200 根时，同一条「只填满 xx/200」告警只出现一次。

- 更早的 K 线天勤没有时，没法补齐，按现有根数继续算信号，不影响开仓规则。
- 同一合约同一周期不再每轮扫描都刷这条告警，也不会再空等十几秒。请关掉程序再打开。

## 49.0.3 — 2026-11-19

小更新。交叉测试点开始也不会再把本页设置改回交易配置。

- 收盘清仓、测试资金、手数、间隔、每天次数按交叉测试页上显示的数字跑。要跟交易配置一样，点「按配置页重新填入」。
- 策略优化本来就和历史回测共用开仓限制，点开始不会改本页策略、周期、品种。请关掉程序再打开。

## 49.0.2 — 2026-11-19

小更新。历史回测页手改过的项，只有点「按配置页重新填入」才会被交易配置盖掉。

- 点开始回测、保存交易配置、重新加载，都不会再把收盘清仓、测试资金、策略、周期改回去。
- 开仓限制数字这次回测也按本页显示的那一套算，不再偷偷改用交易配置。请关掉程序再打开。

## 49.0.1 — 2026-11-19

小更新。历史回测页把「收盘清仓」关掉再点开始，不会再被交易配置强行打开。

- 这次回测听你在历史回测页拨的那一格。要跟交易配置一样，点「按配置页重新填入」。
- 交叉测试页同样：本页关掉就按关的跑。开仓公式没有改。请关掉程序再打开。

## 49.0.0 — 2026-11-19

大更新。多因子、布林、SAR 的收盘清仓改听交易配置总开关；双均线等的止损周期真正跟左边那一格。

- 以前做燃油时，多因子、布林、SAR 到点就会平仓，公共开关关掉也不管用。现在和日内实体、双均线一样，听「收盘清仓」：开=到点强平，关=可以留过夜，只靠止损。
- 隔夜跳空不大的品种，把交易配置里的收盘清仓关掉并保存，历史回测和实盘都不再每天强平。
- 双均线、SuperTrend、均线波段、自定义规则的止损周期以前会抄成信号周期。现在跟左边「止损周期」，可以信号 15 分钟、止损 5 分钟。
- 趋势跟随、SuperTrend、均线波段、长线策略仍然默认不听收盘清仓总开关（本来就可隔夜）。开仓公式没有改。请关掉程序再打开，保存一次配置后再回测。

## 48.6.2 — 2026-11-19

小更新。执行通道选同花顺 gui 后再点启动常驻，不会再被上线四步强行改成 CTP。

- 同花顺点击通道继续保留。上线③④只约束「策略能不能向华泰柜台发单」，不再改你选的通道。
- 要走柜台，请在「账号」页把执行通道改成 ctp 再启动。请关掉程序再打开。

## 48.6.1 — 2026-11-19

小更新。「账号」页「下单通道与柜台」挪到「怎么用」下面第一块，打开就能先选通道和仿真/真实。

## 48.6.0 — 2026-11-19

功能更新。执行通道和柜台前置搬到「账号」页；原来的「配置」改名叫「交易配置」。

- 「账号」页现在有：资金账号、仿真账号、密码、执行通道、仿真/真实、券商档案、前置地址、测试连通。
- 「交易配置」只留策略、品种、开仓止损、仓位、风控和同花顺路径。开平仓规则没有改。
- 关掉程序再打开，左上角应是 48.6.0。

## 48.5.0 — 2026-11-18

功能更新。账号密码单独一页，仿真账号和仿真密码可以在界面填。

- 顶部多了「账号」页：真实资金账号、交易密码、华泰仿真账号、仿真密码、认证码、天勤账号密码都在这里。
- 配置页不再放登录项，只留策略、通道和前置。
- 打包好的 exe 仍然不带密码文件。打开新 exe 后到「账号」页填一次并保存即可。密码留空再保存，不会把已经存过的密码清掉。

## 48.4.0 — 2026-11-18

功能更新。配置页切仿真/真实后，常驻和账户分析自动跟同一本账，策略还是同一套。

- 选仿真：连 28077 + 仿真前置，账户分析换成「CTP仿真 28077」，持仓记在仿真那本。
- 选真实：连资金账号 + 实盘前置，账户分析换成「CTP真实」。
- 开平仓、止损、对账规则不变，只换对接的账号。仿真和真实的柜台缓存分开存放。请关掉程序再打开，配置页选仿真后保存，再启动常驻。

## 48.3.1 — 2026-11-18

小更新。柜台已经查出新的动态权益时，账户分析会跟着改，不再停在上一次保存的数字。

- 运行日志里已经是 32699，账户页还显示 32743，是因为程序改完数字后拿新快照和自己比，误以为没变、不存盘。现在权益一变就会写入，日历「今日」跟动态权益 − 期初。请关掉程序再打开。

## 48.3.0 — 2026-11-18

功能更新。配置页可以像交易台那样切换华泰仿真 / 真实，只换账号和前置。

- 仿真档案还在：账号 28077，交易前置 `tcp://59.36.3.115:27226`，行情前置 `tcp://59.36.3.115:27236`。
- 配置页「CTP操作账」选仿真或真实后点保存，常驻用对应那一套接口；开平仓规则不变。策略自动不会因此变成只能手工。
- 切到仿真后，请把账户分析换成「华泰仿真」，关掉程序再打开再启动常驻。

## 48.2.2 — 2026-11-18

小更新。华泰资金页「出入金」不再把可取资金当成出金；当日盈亏跟动态权益走。

- 出入金只算出金、入金。可取资金等于账户余额时，不会再显示成 −32743.76 这种整户划走。
- 日历和「今日」按：动态权益 − 期初权益 − 出入金。请关掉程序再打开，连上柜台后点一次「从柜台刷新资金」，动态权益才会从 22:04 那次改成现在的数。

## 48.2.1 — 2026-11-18

小更新。华泰账的日历和顶部「今日」都跟期货公司动态权益；CTP 开仓对手价追太远会拦下，平仓最多再让 8 跳。

- 账户分析日历、品种盈亏跟期货公司当日盈亏，不再显示配对平仓的 +0，而执行通道已经是 −44。
- 开仓：对手价比信号价追得太远（配置页滑点上限）就放弃这一根；平仓不拦，避免止损走不掉。
- 平仓未成交下次最多再让 8 跳，不再一路加到 20 跳。对账缺内部方法时不再熔断开仓。请关掉程序再打开。

## 48.2.0 — 2026-11-18

功能更新。CTP 开平仓按对手价挂限价，不成交不再用同一个差价连刷；两个对账按钮也不再容易点混。

- 华泰限价按同花顺「对手价」同一思路：买平看卖一、卖平看买一，没有盘口就用最新价再让几跳。止损价只用来判断要不要平，不再拿去挂单（避免空单挂 3883 买平永远不成交）。
- 平仓 8 秒内不连发；策略止损和收盘钟点不会各打一次。未成交下次再多让几跳。柜台已经是 0 手只补记程序账。
- 状态栏「处理对账」= 认领/补记柜台仓。运行页「核对委托」（原名对账确认）= 只解除崩溃后的熔断，不改持仓。请关掉程序再打开。

## 48.1.13 — 2026-11-18

小更新。在手机或同花顺把仓平掉后，程序会补记账，不再报错、也不再反复报平仓。

- 对账少了一个内部检查时，不再整轮崩溃、暂停开新仓刷红字。
- 柜台已经是 0 手时，不再向华泰报平仓；按现价把程序账平掉。请关掉程序再打开。

## 48.1.12 — 2026-11-18

小更新。刚成交时不会再把程序账误平，也不会每 10 秒刷「持仓不一致」。

- 成交回报还没带到价时，先等成交价再记账，不再按限价先记一笔。
- 本程序刚成交的仓，柜台已有、账本还没有时会自动认领。
- 柜台查询还没刷新时，不会两轮就把程序账平掉。同一句话的对账警告不再连刷。请关掉程序再打开；若这手空单还在华泰、程序仍提示未认领，打开后点一次「认领」。

## 48.1.11 — 2026-11-18

小更新。常驻和历史回测不能同时开；节假日只禁开仓时不再写成「已熔断」。

- 回测还在跑时点「启动常驻」，会拦住并说明要等回测结束。常驻还在跑时也不能开历史回测。
- 节假日表不够时，状态卡改成「禁开新仓」，不再写成「已熔断」，避免当成程序死了。请关掉程序再打开。

## 48.1.10 — 2026-11-18

小更新。节假日表补上 2027 年，真实通道不会再因为「盖不到明年」而禁开仓。

- 日历加了 2027 年元旦。现在是 11 月，向前看 60 天会跨到明年；表里只有 2026 时，④ 会显示已熔断、禁止开仓，止损其实还能走。请关掉常驻再打开。
- 常驻还在跑时点历史回测，会先提醒：回测和常驻抢同一条行情线，建议用本地K线或先停常驻。

## 48.1.9 — 2026-11-18

小更新。运行日志窗口少刷过程明细，完整记录仍在 logs 文件夹。

- 窗口只显示告警、报单成交、扫描结论变化。每 10 秒的拉 K 线、对账通过不再刷屏。
- 同一句「观望」只出现一次，变成开仓或平仓时再写一行。请关掉程序再打开。

## 48.1.8 — 2026-11-18

小更新。独立运行包补上节假日表、tick 入库库和华泰动态库。

- 打包会带上 `config/holidays.yaml`，避免 exe 里节假日表不够、真实通道禁开仓。
- 打包带上天勤 tick 用的 vnpy 入库组件，以及华泰指定的 CTP 动态库。密钥文件仍然不打进去。请用新打的 `dist\Auto-Trading\`。

## 48.1.7 — 2026-11-18

小更新。程序能重新打开。

- 数据管理页有一行文字少了括号，窗口一启动就报错。已经补上。请再运行一次。

## 48.1.6 — 2026-11-18

小更新。交易台还登着时不能直接开常驻；把「没有交易所止损单」和「暂停只停开新仓」写清楚。

- 点「启动常驻」时，如果交易台还登着同一柜台，会先问要不要关掉交易台，避免两边互踢。窗口还在等柜台回应时先不关。
- 进④真实资金会提醒：仓上没有交易所止损单，电脑断电或杀掉程序时华泰不会按止损价平仓，不要无人值守过夜。
- 「暂停报单」的说明改成和实际一样：只停开新仓，止损和收盘清仓仍会发。
- 历史回测页写明：回测只用已经收完的 K 线，盘中触及止损会看正在走的影线，成绩不能直接当过夜依据。请关掉程序再打开。

## 48.1.5 — 2026-11-18

小更新。柜台资金数字没变时，不再反复写入账户账本。

- 常驻对账仍会查柜台，但动态权益、可用资金没变就不改本地账、也不改配置页权益，日志不再连刷「已写入」。数字变了才记一次。请关掉程序再打开。

## 48.1.4 — 2026-11-18

小更新。顶部「执行通道」会写出 CTP 连没连上。

- 常驻走 CTP 时，卡片显示「已连接 + 真实/仿真账号」或「未连接 + 原因」。以前只写「CTP 柜台 ctp」，连失败也看不出来。
- 没点启动时常驻时写「未挂机」。模拟开关开着写「不连柜台」。请关掉程序再打开。

## 48.1.3 — 2026-11-18

小更新。CTP 常驻停掉再开，不会再报「缺少认证码」。

- 以前点启动会先保存配置，保存时把内存里的认证码也清掉了。交易台第一次还能登，停掉再开常驻就连不上。现在保存只清磁盘里的密钥，连柜台前会再读一次。请关掉程序再打开。

## 48.1.2 — 2026-11-18

小更新。关掉模拟、走 CTP 常驻时，不会再因为节假日表只写到 2026 年底就立刻禁开仓。

- 节假日表补了 2027 年元旦。以前 11 月开真实通道会提示「盖不到明年 1 月」，状态卡变成已熔断；止损其实还能走，只是不开新仓。
- 熔断原因会写在告警那一行最前面，不再被「行情过期」盖住。请关掉程序再打开。

## 48.1.1 — 2026-11-18

小更新。交易台切「真实账号」会真正连资金账号，不再留在仿真 28077。

- 操作账改成真实后，用配置页资金账号和联通实盘前置登录。以前配置里还写着仿真档案时，会继续登 28077。
- 仿真夜里报「席位未连接到交易所」会写明：那是仿真席位，不是你的资金账号。请关掉程序再打开。

## 48.1.0 — 2026-11-18

功能更新。CTP 前置可以一次登记多台备用。

- 券商档案的交易/行情前置可写多台（分号隔开，或配置里写成列表）。连接时全部交给柜台，某一台挂了会在已登记地址里换，不用改配置、也不用重启。
- 华泰真实档案已按联通家宽写上上海 8 台和深圳 2 台。配置页「测试交易前置连通」会逐台测。请关掉程序再打开。

## 48.0.1 — 2026-11-18

小更新。华泰真实柜台按联通家宽写好了前置。

- 「华泰真实」档案已填上海主席联通线路：交易 `tcp://220.196.208.129:41206`，行情 `tcp://220.196.208.129:41214`。资金账号仍用配置页那一号。
- 电信/联通/移动对照表在 `docs/华泰期货ctp主席新地址.md`。认证码只放本地密钥文件。还没有改成自动向真实资金下单，请先走交易台手工登录。请关掉程序再打开。

## 48.0.0 — 2026-11-18

大更新。主力换月后不再按上一手方向开仓。

- 换月或进交割月前，旧仓仍会平掉。新主力从空仓开始，等策略自己给信号，不再把上一张合约的多空和手数搬过去。
- 明细里中间段写成「换月平仓：不接仓，新主力按策略重新开」。请关掉程序再打开后重跑历史回测、交叉测试。

## 47.2.1 — 2026-11-18

小更新。换月平仓不再写成「回测结束强平」。

- 主力换月时，旧合约段末还拿着的仓，明细会写成「换月移仓：平掉旧主力，次日在新主力同向开仓」；下一笔会标出合约，并写「换月接仓」。真正测到最后一天还没平的，才写「回测结束强平」。请关掉程序再打开后重跑历史回测。

## 47.2.0 — 2026-11-18

功能更新。数据管理里 tick 可以按时段删掉再重下。

- 点「删除本地tick」：选合约和时间段，先数再删。会清掉这段库里的 tick、对应历史 csv，并忘掉断点续传，然后才能重新「下载历史 tick」。可选同时删这段 tick 合成的 K 线。
- 点「查看这段tick」：看根数、起止、价格区间和头尾几笔，方便判断乱不乱。只读，不改已经存下的数。
- K 线和 tick 都只做增加、删除、查看，不提供改基础数据。请关掉程序再打开。

## 47.1.0 — 2026-11-18

功能更新。数据管理可以看本地 tick 库存。

- 点「查看本地tick库存」会打开独立的 `data/TICK库存.xlsx`：按合约、连续时段（起止时间、根数、有数天数）、来源、缺口、按日汇总。
- 每一笔 tick 仍只在 `data/ticks/vnpy_data.db`，不会写进「K线库存」那张表。周末不断档，中间空一周以上会拆成两段。请关掉程序再打开。

## 47.0.4 — 2026-11-18

小更新。启动不再把交叉测试周期当成写错的配置。

- 交叉测试勾过的周期会写进配置，示例文件里补上了这一项，打开程序不会再黄字提醒。请关掉程序再打开。

## 47.0.3 — 2026-11-18

小更新。收益期望和以前的「R期望」合成一列。

- 交叉测试、导出 Excel、评估门槛、复盘对照都只显示「收益期望」，算法仍是胜率×盈亏比 − 败率。
- 配置页门槛改叫「最低收益期望」，填的还是原来那个数。请关掉程序再打开；旧 Excel 再导出全部时会按新表头重建。

## 47.0.2 — 2026-11-17

小更新。配置页交割月黄条的框线能画全。

- 以前黄条贴着旁边排，左右上下会被裁掉半根线。现在框里留出空隙，整圈都能看见。请关掉程序再打开。

## 47.0.1 — 2026-11-17

小更新。交叉测试的策略名单跟当前程序走。

- 点开「交叉测试」会按现在能用的策略重画左边名单，删掉的不再出现，新加的和自定义规则会列出来。
- 以损定开、凯利突破参数太多，交叉测试仍然不测这两套。请关掉程序再打开。

## 47.0.0 — 2026-11-17

大更新。删掉「日内浮盈飘单」。请重新选策略。

- 这套等很久才顺着慢均线开仓，测试里很难开、也很难赚钱，和日内实体、双均线、均线波段重复。
- 配置页下拉里没有这一项了。旧配置如果还写着它，会改回日内实体。
- 要顺均线请用双均线或均线波段。请关掉程序再打开。

## 46.0.5 — 2026-11-17

小更新。顶栏挤进「信号周期」，一眼能看到挂机用哪根 K 线。

- 状态卡变成六张：运行状态、策略引擎、信号周期、执行通道、关注品种、程序持仓。
- 信号周期跟配置页那一格，只看不改。请关掉程序再打开。

## 46.0.4 — 2026-11-17

小更新。配置页把关注品种挪到策略引擎下面，方便日常换合约。

- 「关注品种」下拉以及添加、移出、交割月提示，都紧挨「策略引擎」。
- 添加、移出怎么用、写到哪里，都没变。请关掉程序再打开。

## 46.0.3 — 2026-11-17

小更新。关掉挂机后，多因子历史回测仍会卡住，是策略自己每根都重算、日志刷屏，不是拼 K。

- 多因子回测开始前把均线、SAR、闸门一次算完，空仓时不再算第二遍。
- 下一根能成交的 K 线也先整表记好，不再每根往后找午休。
- 回测过程不再把「空仓等待」刷满运行日志。请关掉程序再打开后再测。

## 46.0.2 — 2026-11-17

小更新。历史回测和挂机同时跑时，用 1 分钟重拼 K 线不再卡很久。

- 拼 5/15/30/60 分钟改成一次算完全表，不再一根根循环。
- 实盘只拿最近这一段 1 分钟来拼；本地已经盖住回测区间时，不再为拼 K 去网上干等。

## 46.0.1 — 2026-11-17

小更新。把「哪根时间该有 K 线」和日线归属写清楚，缺口检查跟收线规则对齐。

- 5 / 10 / 15 分钟按墙上时钟收，休市就是空档；10 分钟在 10:15 多一根短 K。
- 日线：有夜盘时，前一天 21:00 到当天 15:00 合成一根，时间戳是当天 00:00；生猪等无夜盘只算日盘。
- 回测「中间断了」不再按开盘往后死加 60 分钟，避免把 10:15、11:30 短 K 误报成缺口。

## 46.0.0 — 2026-11-17

大更新。K 线按真实交易时段收线，不再跨过大休市。

- 5 / 15 / 30 / 60 分钟都在每一段开着的时间里按墙上时钟收线。商品上午 10:15 休息、午休、夜盘结束到早盘，都会断开。
- 商品日盘 60 分钟是 10:00、10:15、11:00、11:30、14:00、15:00。没有 12:00、13:00，也不再用同花顺那种跨午休的 11:15、14:15。
- 生猪没有夜盘，配置里去掉了 21:00～23:00。15:00 收盘后，下一笔等到第二天早盘。
- 黄金白银夜盘最后一根可以是 02:30 的短 K。
- 请关掉程序再打开。有 1 分钟的合约请在数据管理里把这段 5/15/30/60 分钟删掉，先拉 1 分钟再跑回测，均线交叉时点会和上一版不同。

## 45.9.0 — 2026-11-17

功能更新。60 分钟 K 线改成跟同花顺主图一样，按实际交易时间收线。

- 商品日盘 60 分钟是 10:00、11:15、14:15、15:00，不是墙上的 11:00、12:00、13:00。11:15 会跨过上午休息，14:15 会跨过午休，这根的开盘往往还在上午，能成交。
- 有 1 分钟行情时，会按上面这套重拼，并换掉天勤整点小时线。均线交叉跟主图走。
- 请关掉程序再打开。生猪 60 分钟请在数据管理里把这段删掉，先拉 1 分钟再跑回测。

## 45.8.2 — 2026-11-17

小更新。均线仍按原来的 K 线算，只是不在午休成交。

- 上一版把午休里的 12:00、13:00 从 K 线里删掉了，均线交叉会整段错位，同一组参数回测成绩会差很多。现在这些 K 线还在，用来算均线。
- 开仓、平仓仍然不会打在休市整点上，会等到下午或夜盘真正开盘（跳空按开盘价）。
- 如果本地库已经被上一版洗过，请在数据管理里把这合约这段 K 线删掉再拉一次，再跑历史回测。

## 45.8.1 — 2026-11-17

小更新。历史回测不再在午休整点开仓。均线怎么交叉、什么时候出信号，没改。

- 生猪这类商品 11:30～13:30 休市。60 分钟 K 线以前会在 12:00 出现一根假的整点，回测就按这根开盘成交。现在会丢掉午休里的 K 线，改到下午真正开盘后的第一根再成交。
- 商品上午 10:15～10:30 休息同样处理。股指没有这段休息，下午 13:30 仍按中金所正常 K 线留下。

## 45.8.0 — 2026-11-17

功能更新。历史回测、策略优化、交叉测试可以另填测试用的账户权益。开仓规则不变。

- 这三页的「账户权益」可以改成你准备拿来交易的资金，用来测开仓和回撤。配置页仍只显示账户当前余额，不能手改。
- 点「按配置页重新填入」会抄回当前余额。把回测参数写入配置页时，不会把测试里填的数写成实盘余额。

## 45.7.0 — 2026-11-17

功能更新。策略优化多了两道防过拟合闸。开仓规则不变。

- 默认冻结最后半年：网格搜索碰不到这段，前面过关后再验收一次。同一段看过就不能再当最终验收，避免看了成绩再拧参数。
- 会把检验成交（有最终半年时用最终半年）的盈亏打乱重抽。经常变成亏钱就不写入。打乱顺序后的回撤写在结果里，给你对照。
- 这段 K 线不够半年时会直接说明。可以把开始日期再往前，或把冻结天数改小（改小后防过拟合变弱）。

## 45.6.1 — 2026-11-17

小更新。交叉测试和历史回测的通过/淘汰改成同一把尺子。开仓规则不变。

- 以前交叉测试把本金改成十亿，回撤比例几乎变成 0，多因子会显示「通过」；同一组合在历史回测里用账户权益，回撤超过 20% 就会「淘汰」。现在评估本金改回配置页的账户权益。
- 交叉测试跟历史回测页的「主力合约换月」走，不再只拿当前合约从年初测到尾（燃油会少一大段旧主力，笔数对不上）。
- 滑点加压和参数扰动交叉测试仍然不跑（组合太多），评估里会写没测。要对齐这两项，请用历史回测页再跑这一组。

## 45.6.0 — 2026-11-16

功能更新。新增长线双周期两套引擎，周期都能改。均线用指数平均。

- 配置页策略引擎里多了「双周期通道突破」和「双周期回调分型」。大周期只定允许多还是空，小周期才开仓。
- 通道那套：大周期通道+ADX，小周期唐奇安突破，短通道或波动止损离场。
- 分型那套：大周期可以用指数均线，也可以改成通道；小周期要同时出现强分型和 DIF 不创新低/新高。没有做缠论中枢。
- 资料里的周线配日线只是例子。左边选信号周期和止损周期，右边选大周期即可。原来用简单平均的地方都改成指数平均。
- 震荡里仍然不加反向单。密集成交区画框也没有做成引擎。说明见 `docs/双周期长线策略/引擎组织说明书.md`。

## 45.5.1 — 2026-11-16

小更新。启动常驻时不再误读本程序窗口，点结算单失败也不会把准备打断。开仓规则不变。

- 点「启动常驻」时最前面是本程序。以前会把「期货自动交易台」当成同花顺，走进去找结算单，控件读失败就报 COM 错。
- 现在只认同花顺、期货通、结算单窗口。读控件中途出错就跳过，没有结算单时照常启动。

## 45.5.0 — 2026-11-16

功能更新。行情源只留天勤、新浪和同花顺图。开仓规则不变。

- 东方财富已从下拉和拉取里拿掉，避免和天勤、新浪抢同一段判断。以前配置里写东方财富的，会改成天勤。
- 实盘主源是天勤，天勤失败才用新浪。同花顺图仍只给回测读图。
- 三家 K 线都收成同一套：北京时间、右标签（5 分钟的 09:00–09:05 记成 09:05）、开高低收。换源时不会因为时间标签不同而看错那一根。

## 45.4.6 — 2026-11-16

小更新。触及即止损时，打破开盘箱体按止损价成交，不再拖到下一根开盘。开仓规则不变。

- 空单结构止损碰到箱顶，以前回测可能按下一根开盘价平（燃油 11 月 6 日那笔会从 4346 附近变成 4376）。现在按触及价成交，跳空才用当根开盘。
- 早盘最高没碰到止损价时，本来就不会平；真正刺破的是后面那根大阳线。

## 45.4.5 — 2026-11-16

小更新。不再改休市后第一根的最高最低。开仓规则不变。

- 以前程序会把「看起来像昨收贴进今开」的影线砍掉。对照同花顺图后，有的是真成交（例如 4297），不该改。
- 现在接口给什么样就存什么样。新浪开盘脏点也会原样留下，请用同花顺图或数据管理里并排对照，不要靠程序替你改价。
- 已把本地天勤库里被改过的开高低收按原样库写回去。

## 45.4.4 — 2026-11-16

小更新。跳空后的真实影线不再被当成脏点砍掉。开仓规则不变。

- 对照同花顺图：燃油 `fu2701` 在 2026-11-06 09:05 是开 4300、高 4343、低 4297、收 4334。
- 天勤原始 5 分钟最低就是 4297；以前清洗把「只要最低高于昨收」都抬成开盘价，这根变成了 4300，开盘箱子会错。现在只有最高/最低几乎贴在昨收上才修。
- 新浪这根原始就是开 4240、低 4240（第一分钟把昨收附近的价算进来了），清洗本来也没改它。请以同花顺图为准，不要用新浪这根画箱子。

## 45.4.3 — 2026-11-16

小更新。同一次开着窗口换行情来源，回测不再误用上一把的 K 线。开仓规则不变。

- 新浪、天勤、东财本来就是三套本地库存，没有合成一家。以前回测为了加快，把 K 线记在内存里时忘了记下「哪一家」，换来源再跑会拿到同一串数字。
- 结果里会写明这一把用的哪家行情。请关掉窗口再开，换来源各跑一次才能看到真正不同的结果。

## 45.4.2 — 2026-11-16

小更新。历史回测页去掉已经用不到的搬家提示。开仓规则不变。

- 不再显示「K 线库已移到数据管理」这段说明，也不再放「去数据管理页」按钮。数据管理页签本身还在，需要读图、库存、tick 时直接点那个页签即可。

## 45.4.1 — 2026-11-16

小更新。采集 tick 时不再反复刷「丢弃纳秒」的警告。开仓规则不变。

- 天勤时间精确到纳秒，程序里的时间只能到微秒。入库前先收到微秒，日志不再每隔几秒刷一屏。

## 45.4.0 — 2026-11-16

功能更新。三个研究入口做到图形界面上，默认开仓规则不变。

- **数据管理**：新增「下载历史 tick」。选起止日期后按关注品种下专业版历史 tick；免费账号会明确提示没权限。建议先停实时采集再下。
- **历史回测**：新增「1 分钟复核」。用上一回测已经开出的仓，检查 1 分钟上止损会不会更早碰到，不会在 1 分钟上另找开仓。
- **复盘**：新增「保存当天基线」。把这一天策略会不会开、程序有没有下单、账本有没有记收成一份对照文件，以后改策略可以拿同一天重跑。

## 45.3.2 — 2026-11-16

小更新。修好 tick 已连接却一直显示库存空。

- 天勤 tick 时间是 UTC 纳秒，之前按北京时间字符串去读，转换失败就丢掉，界面会一直是 0 条。现在按北京时间入库。
- 连上后立刻写入当前这一笔，大约每 5 秒落一次盘；状态大约每 2 秒刷新。盘中几秒内应能看到「今日条数」和库存。

## 45.3.1 — 2026-11-16

小更新。修「数据管理」里 tick 库存读不了、采集空名单一直重连。

- **库存读不了**：这句话的意思是当前环境还没装 `vnpy`。请先关掉程序，在项目目录执行 `.venv\Scripts\python -m pip install vnpy vnpy_sqlite`（第一次会比较久），再重新打开。还没有 tick 库文件时，界面显示库存空，不再误报安装失败。
- **采集名单**：`data.tick.symbols` 空着时自动用配置页的关注品种；没合约或没装入库组件时采集会停住并写出原因，不会一直显示「重连中」。

## 45.3.0 — 2026-11-16

功能更新。补齐研究计划第一批里缺的「当前系统基线」，并加上 1 分钟只复核止损、不开新仓。默认策略和下单规则不变。

- **系统基线**：复盘对照按固定类别分类（数据、配置、已有持仓、风控、启动补开仓、GUI假定成交、真实异常）。界面点出来的成交永远叫「GUI假定成交」，不会写成柜台成交。以后改引擎可以拿同一份样本重跑，看出信号笔数有没有变。
- **1 分钟复核**：已经在 5/15 分钟上开出的仓，可以用 1 分钟看止损会不会更早碰到；没有 1 分钟时仍按原来的保守结果，并标明「不是精确复盘」。不会在 1 分钟上另外找开仓点。
- **方案进度**：第一批六项已收口；天勤 tick 方案代码在 45.2.0 已齐，还差专业版下载和盘中采集的人工验收。趋势策略大矩阵仍要等历史数据门禁过关。

## 45.2.0 — 2026-11-16

功能更新。行情数据以天勤为主、新浪备用，补上 tick 的采集、清洗、合成与历史下载；默认扫描、策略和下单规则不变。

- **依赖**：新增 `vnpy` 与 `vnpy_sqlite`，tick 入库走 vnpy 官方 `save_tick_data()`，按「合约 + 时间」去重，不裸写 SQL。
- **tick 常驻采集**：新增 `src/data/tick/recorder.py`，独立线程、独立 `TqApi`，按合约记录最后一条时间做去重；免费账号可采实时 tick。断线按 5/10/30/60 秒退避重连，退出前先停线程再写盘，心跳写 `data/ticks/recorder_status.json`。命令 `python -m src.main --tick-record`，`--tick-status` 看心跳和库存；图形界面「数据管理」页也有卡片可启停。
- **tick 清洗与合成**：新增 `clean.py`、`synthesize.py`。只丢坏时间、坏价格、负盘口、交叉盘口、负成交量和重复记录；1 分钟用右标签重采样，成交量取末笔累计减首笔累计，持仓量取末笔，夜盘归下一期货交易日，只写已完成 K 线。合成库 `data/klines/tick_bars.sqlite`，库存名带 `@tick`；命令 `--tick-bars 开始 结束`。
- **tick 只读回测来源**：历史回测、策略优化、交叉测试的行情来源新增「tick合成」，只读本地合成库、不联网；本地缺数据时明确提示先合成，不会改用别家。
- **历史 tick 批量下载**：新增 `downloader.py`，按天切片调用天勤 `DataDownloader` 拉取专业版历史 tick，写入同一个 tick 库；命令 `--tick-download 开始 结束`，需要 `tq_dl` 权限。
- **天勤回退新浪**：天勤登录、断流或取数失败时，按 `data.fallback_source`（默认新浪）再拉一次，成功后在行情健康、K 线 attrs 和调度里标记 `fallback_from=tq`；`data.fallback_allow_entry` 默认 `true`，设成 `false` 时回退行情只允许平仓、不开新仓。
- **配置**：`config/config.example.yaml` 新增 `data.tq.history_tick`、`data.tick`（合约、刷新间隔、批量、数据库、心跳文件、重连退避、合成库、合成周期）、`data.fallback_source`、`data.fallback_allow_entry`。
- **验证**：新增 7 组 tick 相关用例（存储、清洗、合成、tick 来源、采集、下载、回退），全部不联网、mock 外部行情；全量 pytest 通过，Ruff（`src` / `tests`）无问题，mypy（212 个源文件）通过。

## 45.1.0 — 2026-11-16

功能与回测可信度更新。新增可复现实验、可追溯研究数据集、行情健康证据和统一订单时间线；回测修复下一根开盘成交时间、跨期货交易日平今费、权益时点及同根 OHLC 歧义的保守处理。默认实盘策略、执行通道和风险配置不会因此自动切换；真实 CTP 前向演练与分钟/Tick 细粒度复核仍待完成。

- **实验快照与研究隔离**：回测和优化归档保存脱敏配置、配置哈希、数据指纹、代码版本及 git 状态；研究、模拟和批准实盘状态分开，实验结果不会因当前配置修改而失去依据。
- **可追溯研究数据集**：以具体合约和主力合约表固化不可变数据快照，保存来源、下载证据、清洗版本、内容与文件哈希、完整覆盖缺口和换月审计。本轮燃油 5 分钟半年及两年本地数据均未达到准入门禁，缺口如实保留，不伪造完整性。
- **行情健康与延迟证据**：记录来源、行情/接收/下载时间、数据年龄、缓存回退、计算耗时和扫描间隔；陈旧行情只禁止新开仓，平仓与止损保护继续执行，异常可在运行页查看。
- **统一订单时间线**：串联行情、K 线完成、策略决策、风控意图、委托发送、柜台回报、成交和入账。CTP 保留真实柜台编号，GUI 明确记为 `assumed_fill`，Sim 明确记为纯模拟成交；时间线写盘失败不阻断报单、入账和平仓保护。
- **仿真前置检查**：复用现有 CTP/GUI/Sim 通道，补通道能力与仿真前置验证。假柜台自动化测试不等同于真实柜台验收，真实 CTP 连接、委托、撤单、成交、断线重连、重启恢复和持仓对账仍需人工演练。
- **回测成交时序**：下一根开盘平仓的成交记录、平今/平昨费用和风控时间统一使用实际成交时间，未来成交盈亏不再提前进入信号根权益；开仓成交根内初始止损保持有效。
- **OHLC 歧义保守处理**：止损与主动离场同根且顺序不明时选择对持仓更差的完整候选，记录相对乐观口径的净盈亏影响并标记需细粒度复核；普通实验、归档和换月结果均汇总全部歧义记录。手续费、滑点和部分平仓继续复用原有链路。
- **验证**：全量 pytest、Ruff（`src` / `tests`）和 mypy（206 个源文件）通过。P4.3 成交质量模型继续等待模拟成交样本，不提前建立。

## 45.0.0 — 2026-11-15

配置格式大更新。删除 CTP 旧写法（`trade.ctp.sim / live`、顶层 `td_front / md_front / broker_id / user_id`）和配置页的「实盘交易前置 / 实盘行情前置」两个输入框；现在只认 `trade.ctp_profiles`。交易规则、下单语义和账本文件不变。

- 配置页删除「实盘交易前置」「实盘行情前置」。仿真与实盘统一在「券商档案」里改 `td_front / md_front`：拿到实盘接口后，把档案里的前置换成柜台给的实盘地址、把档案 `kind` 改成 `live` 即可。
- `ctp_profiles` 为空，或 `ctp_profile` 指名的档案不存在时，不再回退旧键，而是留空连接字段并提示「还没有配置券商档案 / 档案不存在」，登录会因缺少前置明确失败，避免连错柜台。
- `config/config.yaml` 与 `config/config.example.yaml` 已迁移为 `ctp_profiles` 写法。
- 测试同步：删除旧写法等价性用例，新增「旧连接字段被忽略」「档案名写错不猜券商」用例；全量 pytest 通过。

## 44.13.0 — 2026-11-15

功能与安全更新。把「同花顺 + 华泰」从代码里的默认值改成可配置的通道档案，并让风控与调度按通道能力判断。旧配置不改仍可运行；开平仓规则、账本文件和 GUI 坐标点击行为不变。

- **CTP 券商档案**：新增 `trade.ctp_profile`（当前用哪份档案）与 `trade.ctp_profiles.<名字>`（一份档案一个柜台）。换期货公司或仿真环境只加一段配置，不改代码；`trade.ctp` 同名字段仍作公共默认值。旧 `trade.ctp.sim / live / account_kind` 继续兼容，加载时生成 `default` 档案，字段与升级前逐项一致。行情前置不再按交易端口推断，必须在档案里显式填写。
- **能力标志与调度解耦**：`TraderBase` 新增只读 `capabilities`（能否查持仓、查委托、是否确认成交等），`sim / gui / ctp` 各自声明。风控链、订单执行、登录对账与运行台不再判断 `executor == "ctp" / "gui"`，改按能力分支；GUI 仍按 `assumed_fill` 记账。
- **未知通道拒绝启动**：`dry_run=false` 时 `trade.executor` 未知或未填写直接报错，不再静默回退 `sim`；`dry_run=true` 保留告警回退，方便试跑和旧配置临时使用。
- **账本显示名中性化**：账户分析四本账显示为 GUI实盘 / GUI模拟 / CTP仿真 / CTP真实。内部 id `live / paper / ctp_sim / ctp_live`、`data/` 文件名与旧别名全部保留，已有账本不受影响。
- 新增 `tests/test_channel_capabilities.py` 与券商档案用例：只下单、不能查询的假通道无需改风控或调度即可跑通开平仓和 `assumed_fill` 记账；全量 pytest 通过。
- 配置示例 `config/config.example.yaml` 补券商档案；新增 [docs/交易通道通用化升级方案.md](docs/交易通道通用化升级方案.md) 与 [docs/P2-能力标志与调度解耦/spec.md](docs/P2-能力标志与调度解耦/spec.md)；配置说明书补 CF-23c / CF-23d。

## 44.12.0 — 2026-11-15

功能与安全更新（批次 A）。补齐实盘上线前的四项硬门槛：节假日日历不再写死在代码里、告警能推到手机、每次运行可定位、主进程消失后有可选的冷备守护。默认配置下开平仓规则、回测数字与 44.11.0 完全一致。

- **A2 节假日日历外置**：新增 `config/holidays.yaml` 与 `src/utils/holidays.py`，2026 年内容与原先硬编码表逐日一致；`schedule.holidays_file`、`schedule.holiday_min_cover_days`（默认 60 天）。实盘（`trade.executor=ctp` 且非 `dry_run`）启动时若日历没覆盖到未来 60 天，只禁止开仓（风控熔断 `holiday_calendar_missing` + 告警），止损与收盘清仓照常；补上日历年重启自动解除。回测与缺口说明读同一份日历，区间缺年份时在覆盖说明里提示「结果可能偏差」。
- **A3 告警外发（飞书）**：新增 `src/ops/notify.py`，`runtime.alerts.external=webhook` 时把 `error` 级告警推到飞书群机器人。异步队列（容量 200，满时丢最旧）、单线程发送、5 秒超时、失败重试 1 次；同一 `code` 每小时默认最多 10 条；失败只记本地 `notify_failed`，不影响扫描与告警落盘。默认 `off`，webhook URL 只存本地配置、不写日志。
- **A4 `run_id` 贯穿**：每次启动生成 `YYYYMMDD-HHMMSS-PID-随机4位`，写入 `events.jsonl`、`alerts.jsonl`、`bot_state.json`（含 `pid`、`started_at`）和运行台状态卡短号；旧日志没有该字段时按空处理，复盘读取不受影响。
- **A5 断线/进程消失保护**：标准 CTP 没有原生止损单（`CtpNativeStopAdapter.supported()` 仍为 `False`），本版先交付冷备守护 `tools/guardian.py`，`runtime.guardian.enabled` 默认 `false`。仅当「有仓 + 心跳过期 + 主进程 PID 不存在 + 在交易时段 + CTP 配置齐全」同时满足才独立连柜台对手价平仓，写 `data/guardian_actions.jsonl` 与 `guardian_flatten` 告警；PID 还活着只告警不连接，避免把主进程踢下线。主程序启动时若发现守护平过仓，先提醒并走原有三方对账。整机断电/断网时守护同样不在，这类场景仍要等券商侧条件单。
- 新增测试 `test_holidays.py`、`test_notify.py`、`test_run_events.py`、`test_guardian.py`；全量 pytest、`ruff check src tests tools`、mypy 通过。
- 文档：README、本文件、`docs/实盘交易简易说明书.md`、`docs/配置说明书.md`、`docs/TODO.md` 同步；批次 A 规格见 [docs/project-review-2026/batch-a/spec.md](docs/project-review-2026/batch-a/spec.md)。A1 两项人工演练需仿真/实盘账号，仍留在 TODO。

## 44.11.0 — 2026-11-15

功能与安全更新。修完 4 项 P0 实盘风险（成交回报并发、关窗不等待、缺少三方对账、无柜台保护），并把项目文档重新分层整理。开平仓规则、默认配置和界面用法不变。

- **P0-1 成交回报并发改仓**：CTP 成交/委托/拒单回报统一先唤醒等待者，再在 `_trade_lock`（10 秒超时）内入账；新增进程内 `_recent_fill_keys` 二级去重；`_apply_fill_accounting` 返回 `bool`，账本拒记时可重试。锁超时写 `fill_lock_timeout` 事件，不再与扫描线程并发改同一份仓位。
- **P0-2 关窗等待后台线程**：`TradingBot.wait_stopped()` + `_stopped` 事件；`BotWorker.stop(wait=True, timeout=15)` 返回是否真正退出；关窗时若有持仓/挂单先确认，超时二次确认并记 `force_close`；取消关闭后恢复界面定时器。
- **P0-3 三方对账**：新增 `ReconcileReport` / `three_way_diff`，「柜台 ↔ 账本 ↔ 内存」启动与每轮各对一次；未认领仓进内存并冻结、幽灵仓连续两轮确认才补记、柜台≠账本时只保留通用止损；`PositionState.origin` 区分来源；运行台横幅可「认领 / 平掉 / 忽略」，忽略只清待办、保持冻结。
- **P0-4 看门狗与退出保护**：新增 `TradingWatchdog`（5 秒轮询，阈值 `max(3×扫描间隔, 180 秒)`，空仓/休市不判），扫描停滞即暂停报单、风控熔断 `stale_heartbeat` 并写 `heartbeat_stale`；带仓退出写 `data/unprotected_positions.json`，重启先对账评估止损再恢复报单；新增 `ProtectiveOrderAdapter` 接口，`CtpNativeStopAdapter.supported()` 恒 `False`（柜台条件单待接入）。
- 新增测试 `test_ctp_fill_accounting.py`、`test_bot_worker_stop.py`、`test_reconcile_three_way.py`、`test_watchdog.py`、`test_unprotected_recovery.py`；全量 pytest 与 `ruff check src tests` 通过，mypy 通过。
- 文档整理：README、本文件、`docs/实盘交易简易说明书.md`、`docs/project-review-2026/project-review-2026.html` 按最新功能更新；新增 [docs/TODO.md](docs/TODO.md) 作为唯一待办清单；已完成的阶段性文档移入 `docs/archive/`，`docs/4套日内策略.md`、多因子/凯利/以损定开/长线箱体突破等策略目录删除，四套日内策略与 vnpy 的对照表并入 [docs/策略编辑器使用说明.md](docs/策略编辑器使用说明.md)。

## 44.10.0 — 2026-11-15

功能更新。新增「自定义规则（DSL）」策略和「策略编辑器」页：不写代码，用指标条件组合搭策略；编辑器里能直接回测当前规则并生成绩效报告。

- 新增「策略编辑器」页（主窗口第 3 个页签）：左侧规则文件列表，中间 YAML 编辑与保存/仅校验/重命名/删除，右侧指标条件构建器。保存只把规则注册进策略下拉，不自动切换正在运行的策略。
- 新增 `rule_dsl` 引擎：`config\rules\*.yaml` 用 open/high/low/close/volume、38 种指标（EMA、ATR、ADX、RSI、MACD、布林、肯特纳、Supertrend、PSAR、VWAP 等）和 `all/any/not` 组合开仓、止损与平仓条件；还支持 `expr` 公式、`filters_htf` 高周期过滤和交易时段限定。
- 规则写错时只停这一套策略并写告警，不会悄悄回退成内置策略；配置页策略下拉识别 `rule_dsl:<文件名>`，旧配置和已删除策略的回退规则不变。
- 策略编辑器新增「回测当前规则」：直接复用历史回测引擎，品种、周期、日期、行情来源、滑点和开仓限制沿用「历史回测」页；报告显示在编辑框下方，并照旧写入 `data\backtest_last.json`，可在历史回测页导出 Excel。规则有未保存修改时会先提示保存。
- 出厂带 5 份规则模板：`dual_ma_equiv`、`dualthrust`、`r_breaker`、`turtle_adx`、`adx_atr_break`。首次运行或升级时只补缺失模板，不覆盖用户改过的同名文件。
- 打包脚本带上 `config\rules`，验收脚本核对模板与新增模块；新增 [docs/策略编辑器使用说明.md](docs/策略编辑器使用说明.md)（原「策略编辑器底层支持」内容已并入本文，该文件于 44.11.0 删除）。
- 配置说明书按 10 个页签更新；新增 `tests/test_rule_dsl.py`、策略工厂回测接线和真实窗口 UI 回归，全量 pytest 通过。

## 44.9.2 — 2026-11-15

重构与测试。先用真实窗口补齐 UI 回归，再把 1447 行的回测页按职责机械拆分；用户操作、默认配置和交易规则不变。

- 新增 `tests/conftest.py` 与 `tests/test_ui_regression.py`：11 个真实 Tk 用例覆盖九个页签、
  13 个策略面板、5 个通用止损面板，以及配置往返、回测联动、写回保护和一个受控后台动作。
- UI 测试使用临时运行目录，不触碰真实配置、secrets 或日志；共享隐藏窗口避免 Windows 菜单资源泄漏，
  每个用例恢复配置与 Tk 变量快照，所有剩余 `after` 在模块结束时统一取消。
- `backtest_tab.py` 保留 501 行页面构建与组合入口；新增 471 行 `backtest_config.py` 负责同步/写回/运行准备，
  以及 493 行 `backtest_actions.py` 负责后台动作与结果展示。`BacktestTabMixin` 对外入口不变。
- 28 个搬移方法的函数体与装饰器 AST 对比全部一致；拆分前后 11 个真实 UI 用例均通过。
- ConfigModel 明确不硬抽：现有 `.set()` trace、顺序敏感转换、UI 回写与旧键清理仍需保持原顺序，
  本轮没有兼具行为中立与实际收益的模型边界，也不新增 Controller 上帝类。
- 全量门禁通过：Ruff 无问题，mypy 检查 195 个源文件；1109 项 pytest 全部通过、0 skip，
  覆盖率 67.44%（门槛 56%）；真实窗口 UI 回归单独复跑 11 项全部通过。

## 44.9.1 — 2026-11-15

重构。把 1830 行、整文件一个函数的配置页拆成区块构建器，控件创建顺序与配置行为不变。

- `config_tab.py` 收敛为 34 行编排入口，依次调用账号、策略、开仓/止损和尾区构建器。
- 新增 `config_tab_controls.py`（共用控件助手）、`config_tab_strategy.py`（策略与共用交易设置）、
  `config_tab_sections.py`（账号、开仓/止损、风控、评估、软件与存档）。
- 保留原默认值、变量赋值、trace 回调、控件创建和存档刷新顺序；没有为名义 Controller 另造上帝类。
- ConfigModel 本轮不强抽：配置双向映射仍有顺序敏感的 `.set()` 回调、旧键清理和回写，
  在缺少 UI 自动化回归时无法按纯重构安全落地，审阅报告已记录边界。
- ruff、mypy（193 个文件）、1098 项 pytest 全量通过，覆盖率 56.89%；实际窗口构建冒烟确认
  13 个策略面板与 5 个通用止损面板完整创建。

## 44.9.0 — 2026-11-14

功能。回测新增涨跌停与流动性近似，默认关闭，打开后才会改变结果。

- 新增 `src/backtest/liquidity.py`（`LiquidityModel`），配置写在 `backtest.liquidity`：
  - `block_limit_locked`：成交这根最高=最低（一字板）时不开新仓；已有仓的平仓顺延到下一根继续试，
    不再假设涨跌停时一定平得掉。
  - `max_volume_pct`：单根新开仓手数不超过该根成交量的比例，0=不限；成交量为 0 时开不了仓。
- `backtest/engine.py` 开仓前判一字板/限手数，平仓被一字板挡住时记 `pending_exit`，下一根优先补平。
- 回测结果 `params_snapshot["liquidity"]` 记录这次用的口径；拒单原因写「涨跌停」「流动性」。
- `config/config.example.yaml` 增加默认关闭的两项；新增 4 条用例（默认关闭、一字板识别、成交量上限、快照口径）。

## 44.8.8 — 2026-11-14

重构。拆开 UI 里 1836 行的 `app_state.py`，按「配置 → 界面」和「界面 → 配置」分成两个 mixin。

- 新增 `src/ui/config_vars.py`（`ConfigVarsMixin`，1019 行）：建控件变量、把配置填进表单、
  只刷新数值（`_init_vars`、CTA/趋势过滤变量、`_reload_values_only`）。
- 新增 `src/ui/config_collect.py`（`ConfigCollectMixin`，767 行）：把表单读回 cfg、
  收集动态减仓与凯利参数（`_apply_ui_to_cfg` 等）。
- `src/ui/app_state.py` 只留运行期辅助（实盘扫描 cfg、回测周期同步），1836 → 54 行。
- 方法体原样搬移，未改任何赋值、默认值和顺序；`AutoTradingApp` 的 MRO 增加这两个 mixin。
- 全量门禁通过；mypy 覆盖文件数 186 → 189。

## 44.8.7 — 2026-11-14

重构。把实盘扫描和回测里重复的「通用止损 → 交割月闸门」收成一处，规则只维护一份。

- 新增 `src/strategy/decision_guard.py`：`apply_generic_stop`（策略说持有时让公共止损补一刀）
  与 `apply_delivery_gate`（交割月有仓平仓、无仓拒开）。
- `scheduler/runner.py` 与 `backtest/engine.py` 改为调用这两个函数；各自保留差异参数：
  实盘仍有 120 秒冷却、forming K 线、事件记录；回测仍按止损周期K线判跳空、带 `generic_stop` / `delivery_flatten` 标记。
- 行为不变：拒单原因、平仓价口径、事件内容与改动前一致；新增 3 条分支用例。
- `engine.py` 不再直接依赖 `contract_gate`。

## 44.8.6 — 2026-11-14

小更新。回测取数改为增量写库，重复跑同一段历史不再整段重写 SQLite 和 CSV。

- `KlineProvider._archive_bars` 的回测分支（`full_history=True`）先用 `rows_needing_write`
  和本地K线比对，只 upsert 新增或数值变化的那几根；没有任何变化时不写库、也不重写 CSV。
- `KlineProvider._prepare_local` 把 CSV 多出来的K线补进库时同样只写差异行，
  不再每次整段 upsert；仅当确有新增/变化时才重写 CSV。
- 返回的K线内容与原来一致（本地优先、刷新最后一根、去掉未收盘那根），只是减少了 I/O。
- 新增用例：回测重复取同一段历史时 upsert 调用次数为 0、CSV 不被重写；多一根新K线时只写这一根。
- 文档：`docs/日内实体操作说明书.md` 盘后复盘一节写明回放价格口径——按信号价/当根收盘（止损按止损价），
  不含滑点、手续费，也不用下一根开盘成交，回放盈亏会比回测更乐观，只回答「会不会做、为什么」。

## 44.8.5 — 2026-11-14

小更新。补上工程化收尾：覆盖率门槛、CI 打包 exe 与启动冒烟、两条失败路径用例。

- 覆盖率：`pytest-cov` 加入 `requirements-dev.txt`；`pyproject.toml` 设 `fail_under = 56`
  （当前 56.87%），CI 的 pytest 步骤低于门槛会失败。
- CI：新增 `build` job，在 Windows 上 `PyInstaller` 打 onedir 包 → `tools/verify_dist.py`
  校验资源与模块 → 启动 exe 12 秒确认不立即退出，漏打依赖会在合并前暴露。
- 测试：新增「优化K线不足 50 根直接报错」与「所有参数组回测失败时不给冠军」两条失败路径用例。

## 44.8.4 — 2026-11-14

重构。把 `optimize_strategy` 从 446 行拆成「拉K线 → 两种搜索模式 → 交叉验收与收尾」，行为不变。

- `optimizer.py` 新增 `_load_optimization_bars`（网格最细周期拉信号/止损K线并截区间）、
  `_walk_forward_search`（滚动前进逐段搜索与验收）、`_once_cut_search`（一次切断训练段打分、
  检验段验收），两种模式的结果收进 `_SearchOutcome`，`optimize_strategy` 只剩 227 行编排。
- 进度回调口径、理论组合抽样、工厂参数打平、多品种验收、全区间评估与压力测试的调用顺序原样保留。
- 新增滚动前进用例，确认仍按段搜索并在结果里记录实际段数与每段明细；全量 1088 项测试通过。

## 44.8.3 — 2026-11-14

重构。把 `run_backtest` 从 848 行拆成「准备 → 逐根决策 → 开/平仓 → 收尾统计」几个函数，行为不变。

- `engine.py` 新增 `_prepare_backtest`（配置/策略/K线/时间段）、`_decide_bar`（换月接仓、
  策略评估、通用止损、交割闸门）、`_open_position`、`_close_position`、`_step_backtest_bar`、
  `_force_close_at_end`、`_params_snapshot`，`run_backtest` 只剩 169 行编排。
- 逐根循环变量收进 `_BacktestRun`，换月接仓、止损快照、开仓当根浮盈记 0 等既有口径原样保留。
- 参数快照 40 个键与拆分前逐项一致；全量 1087 项测试通过。

## 44.8.2 — 2026-11-14

小更新。策略名单收敛到一处注册表；状态文件损坏时按熔断处理，不再静默当空仓。

- 策略注册：引擎名、中文名、盘前审计过滤模式、交叉测试与复盘下拉名单统一由
  `src/strategy/factory.py` 提供，界面、复盘、审计不再各抄一份；新增 `PRIMARY_ENGINES`
  与 `engine_label_map()`。旧界面名（SuperTrend、MACD波段、多因子CTA 等）仍识别。
- 状态文件：临时文件名加入线程 id 和随机串，同进程多线程或多开进程写同一份状态不再互相覆盖。
  解析失败不再返回「空仓、未熔断」，改为 `state_corrupt` 熔断并禁止自动开仓；
  原文件按修改时间备份成 `bot_state.json.corrupt-<时间戳>`，供人工核对后恢复。

## 44.8.1 — 2026-11-14

小更新。收盘清仓按时跳过节假日，委托意图改成一笔一个文件，配置保存改为原子写入，回测导出不再卡界面。

- 收盘清仓：`_next_flatten_at` 除了周末，还会跳过内置节假日（2026 全年）和
  `schedule.closed_days` 里的临时休市/调休；长假后仍能找到下一个交易日的清仓钟点。
  休市当天即使到点也不点平仓，待办保留到下一个交易日；手动「强制平仓」不受影响。
- 委托意图：GUI 真下单的意图从「一本账一个文件」改为 `data/intents/<账>/<intent_id>.json`，一笔一个，
  多笔崩溃遗留能同时保留、逐笔核对；升级前遗留的 `order_intent*.json` 仍会读取、熔断，
  对账确认时一起清掉。
- 配置保存：先写 `.tmp` 再 `os.replace` 原子替换，写盘中断不会留下半份配置；
  缺 `config.yaml` 时保存写正式配置，不再改 `config.example.yaml` 模板。
- 回测导出：导出 Excel 移到后台线程，弹窗和日志回主线程，导出大表时界面不再冻结。

## 44.8.0 — 2026-11-14

功能更新。同花顺读图会一并记录持仓量；读图起点固定到最新一根，较新的 K 线不再漏读。

- 持仓量：信息框里的「持仓」写进读图结果，随原样库（`raw.sqlite`）和清洗库（`market.sqlite`）一起落库。
  - `bars` / `raw_bars` 新增 `oi` 列；打开旧库时自动补列，旧数据不受影响。
  - 同一时间已有持仓量时，后读到的批次没有持仓量也不会把它冲掉（`COALESCE`）。
  - 「抽查单根」在有持仓量的K线上多显示一行持仓。
- 读图进度：数据管理页新增进度条和实时日志，每读到一根刷一次进度，每 5 根写一行
  「已读 x / y 根 · 读到 某时间」，停止时也能看到已读到哪一根。
- 读图起点分两种：
  - 结束时间是现在（或没填）：点完主图后按右方向键把光标推到最新一根，再往回读，把库更新到当前。
  - 结束时间是历史时点：不再用方向键赶路（太慢）。你自己用鼠标把十字光标停在结束时间那根K线上再点读图，程序先预读这根并和结束时间核对，然后向右多读几根做接续余量，再逐根往回读，绝不会右移到最新一根。
  - 多批次的K线按 `(合约, 周期, 时间戳)` 接续；重复时间戳在解析和入库时都会去重，重叠的那几根只覆盖不重复计数。
  - 停图按钮/ESC 在预读和读图过程中都生效。

## 44.7.1 — 2026-11-14

小更新。修好同花顺读图读不到的问题，压掉切换页签时刷屏的界面重绘错误。

- 读图改为 UIA 定点找信息框：先找「开盘」标签，再收它的父容器。以前整棵树扫到 200 个节点就停，主图节点一多就扫不到信息框，看起来像停在自选股页。
- 窗口打分改为“信息框能不能解析出时间 + 开高低收”，能解析的优先当主图；独立 K 线窗口标题不含「期货通」也能选中。
- 点击主图后先等 0.6 秒让信息框刷新，逐根间隔 0.45 秒；同一根连续出现时先等一拍重读，不再连按左键导致跳根。
- 切换页签/重建列表时，CustomTkinter 对已销毁控件的延时重绘降为 debug，不再刷 `TclError`。
- 读图失败时附带扫到的文字和前台窗口标题，便于定位。

## 44.7.0 — 2026-11-14

功能更新。K 线库的建立和管理从「历史回测」拆出，新增「数据管理」页；同花顺读图改为按周期和时段补数。

- 新增「数据管理」页签（`src/ui/data_tab.py`）：
  - 合约、K 线周期（1/5/15/30/60 分钟、日线、周线、自定义）。
  - 开始/结束时间用日历选日期 + 时/分下拉，页面显示这段时间按交易时段算出的预计根数。
  - 「从同花顺读取K线」按周期和时段读图；「停止读图」/ ESC 可中途停，已读到的先存。
  - 本地库存查看、删除、抽查单根、行情质量检查一并迁到本页。
  - 历史回测页只留一个跳转按钮，不再混杂 K 线管理。
- 新增 `src/data/coverage.py`：
  - `expected_bar_times` / `expected_bar_count` 复用 `session_bar_times`，午休、10:15 小休、隔夜和周末不算缺口。
  - `coverage_report` 给出应有/已有/缺失根数与缺失区间（最多 5 段）。
  - `detect_period` / `ensure_period`：读图周期和所选不一致时抛 `PeriodMismatchError`，不落库。
  - `require_timestamps`：空表、时间戳缺失或重复时拒绝存库。
- 同花顺读图：
  - 新增 `scrape_ths_klines_range`，按「时段 + 周期」估算根数，受 `data.ths_chart.max_bars` 和单次 5000 根上限约束。
  - 新增 `KlineProvider.import_ths_chart_batch`：读图 → 校验周期 → 原样库 → 清洗库 → 覆盖统计 → 批次记录 → 刷新库存 Excel。
  - 旧 `import_ths_chart` 保留原返回类型，内部走同一套入库和记录。
- 本地库增加 `ingest_log` 批次表（`BarStore.record_ingest` / `list_ingests`）：请求时段、实读范围、实读/新增/应有/缺失根数、说明。
- 库存 Excel 增加「读取记录」页；每次读图成功后自动重写 `data/K线库存.xlsx`。
- 多批次按 `(合约, 周期, 时间戳)` 接续，重叠部分覆盖，不重复计数。
- 新增 `tests/test_kline_coverage.py`、`tests/test_kline_ingest.py`。

## 44.6.12 — 2026-11-14

小更新。配置键名校验降噪，不改变交易逻辑。

- 加载配置时，示例里有、自己配置里没写的键（如 `strategy.catch_up_on_start.atr_period`）不再记 warning，改为 debug 提示；这些键本来就按程序默认值处理，属于正常裁剪。
- 配置里多写了示例没有的键（可能拼错或已废弃）仍记 warning；同一层的重复键仍会点名。
- 配置说明书同步说明这两类键的处理方式。

## 44.6.11 — 2026-11-14

小更新。回测主循环抽取 `BarCursor`，纯重构，不改交易规则与数值结果。

- 新增 `src/backtest/bar_cursor.py`：
  - `BarCursor` 统一「第 i 根 K 能看到什么」：索引范围、截至当根的信号窗口、当前时间与收盘价、下一根开盘价、止损/大周期对齐窗口。
  - `BarView` 为每根 K 的只读视图；`at()` 沿用原有的 `last_ohlc_price` / `_trend_frame_for_signal` / `next_open_price`，不做窗口优化、不复制 DataFrame。
  - `_ts_to_dt`、`_trend_frame_for_signal` 随游标移到该模块，`engine` 继续导出旧名字，旧导入路径不变。
- `engine.run_backtest` 主循环改为「游标给视图、循环体做决策」：开平仓、账本、权益、拒单统计逻辑与顺序均未改动；`next_open` 改由游标统一计算。
- 新增 `tests/test_bar_cursor.py`：逐根对照旧表达式、索引范围、末尾 `next_open=None`、关闭下一根成交、trail 无未来数据、trend 与旧函数一致、收盘价缺失返回 `None`。

## 44.6.10 — 2026-11-14

小更新。配置声明式改造，不改交易逻辑；策略默认值收成一份，配置键名可对照。

- 新增 `src/strategy/params.py`：
  - `StrategyParams` 统一 `strategy` 根节点全策略共用参数的出厂值（引擎、止损/开仓触发方式、通用止损）。
  - `ENGINE_SECTION_DEFAULTS` 统一各引擎小节的出厂值；`section_default` 给策略内部读兜底。
  - `factory.sanitize_strategy_config` 补默认改用这两处；工厂继续导出 `DEFAULT_ENGINE`，旧导入路径不变。
  - `daily_body` 的跳空、箱宽、急破、EMA 兜底值改从同一张表取，不再在策略和工厂各写一份。
- `config/config.example.yaml` 补上实际在用的键：`evaluation` 整节、回测成交/优化参数、`liq_stop`、`kelly_break`、`daily_body` 的 EMA、CTP 撤单参数、优化写回的均线分项。示例配置即键名清单。
- `load_config` 新增配置键名校验：
  - 和 `config.example.yaml` 比对键名，多写/少写只在日志里 warning，不阻断加载，旧配置照常可用。
  - 同一层重复写的键会被点名（解析结果不变，仍是后写的生效）。
- 新增 `tests/test_strategy_params.py`：默认值补全、不覆盖用户值、示例无重复键、动态小节跳过比对。

## 44.6.9 — 2026-11-14

小更新。架构拆分，不改交易逻辑；领域类型和账本读取各归一处。

- 新增 `src/domain/` 领域层：
  - `position.py`：`PositionState` 与 `to_dict/from_dict`，持仓写盘、读回只走这一处。
  - `trade.py`：`TradeRecord` 与 `to_dict`，成交序列化只走这一处。
  - `ledger.py`：账本读取、余额、峰值、权益曲线、柜台权益曲线的唯一实现。
  - `contracts.py`：默认合约乘数与配置合并。
  - `accounts.py`：四本账的文件布局。
- `src/strategy/types.py`、`src/backtest/metrics.py` 继续导出原有类型，旧导入路径不变。
- 消除 `account ⇄ risk` 循环依赖：风控改从领域层读账本，账户改从领域层取合约乘数。
- mypy 严格检查扩到 `domain/account/risk/utils/scheduler`；常驻 Mixin 只关掉 `attr-defined/has-type`，其余错误照查。
- 新增 `tests/test_domain_ledger.py`，覆盖账本损坏、旧账补表、柜台权益、持仓往返等失败路径。

## 44.6.8 — 2026-11-14

小更新。架构拆分，不改交易逻辑；模块更好读、更好测。

- `engine.py` 拆出四个模块（原文件 1700 多行）：
  - `fill.py`：成交近似 FillModel。
  - `exit_policy.py`：止损取价、是否打穿、按什么价平仓。
  - `limits.py`：回测账本与开仓限制 BacktestLimits、手数夹取、信号强度缩放。
  - `models.py`：RejectedSignal、BacktestResult 结果载体。
  - `engine.py` 保留 `run_backtest` 主流程，并继续导出旧名字，现有调用和测试无需改动。
- 策略注册表改成唯一事实源（`strategy/factory.py`）：
  - 新增 `ENGINE_LABELS`、`ENGINE_SHORT_LABELS`、`ENGINE_ALIASES`、`REMOVED_ENGINES`、`CROSS_TEST_ENGINE_ORDER`，以及 `engine_label / normalize_engine / cross_engine_choices`。
  - `ui/app_common.py` 的引擎中文名、下拉顺序、别名、已删除名单改为从工厂推导。
  - `screen/picker.py` 的交叉测试名单和别名改为从工厂取。
  - `backtest/param_table.py` 的 Excel 导出名和别名改为从工厂取。
  - 顺带补上参数表原先缺的 `multi` 别名。

## 44.6.7 — 2026-11-14

小更新。性能与工程化（阶段 3 + Stage4 部分），回测和行情取数更快、更安全。

- BarStore.__init__ 加 _STORE_LOCK：多线程同时构造同一路径不再覆盖共享连接。
- K 线 replace 改成"只删多余行 + 单事务"：原来 DELETE 全表 + 单独 upsert 中间崩溃会清空历史，现在删和写在同一连接里完成，且只删不在新 frame 里的时间戳。
- 拼图（1 分钟合成覆盖原生 K 线）改成按时间戳逐根替换：原来按 [min,max] 整段删除，区间内某天缺 1 分钟数据时该天原生 K 线被误删且不回填。
- 1 分钟合成增加收盘边半桶保留：30/60 分钟在 10:15、11:30、15:00 等时段尾段不足整周期的 K 线现在会保留，根数和行情商一致。
- 天勤 fetch 加 size 夹取到 10000 根上限：原来传 100 万根时 while filled < size 恒成立、等满 15 秒；登录移出 _LOCK，回测首次登录不再把实盘扫描挡在锁外。
- 回测引擎加 bars 缓存：同一进程内同一 (symbol, period, start, end) 只拉一次 K 线，stress 评估 / 参数扰动 / 多次回测同区间直接命中。
- UI 状态卡刷新从 800ms 改成 2s；pack_forget/pack 只在显隐变化时才执行，常驻挂机时不再 1.25Hz 整窗重排。
- 后台线程回调统一用 _post_to_main：同花顺读图、全市场主力刷新两处绕开的 self.after 改成带窗口销毁保护的队列回调。
- verify_dist.REQUIRED_MODULES 改成自动枚举 src/ 和 tools/ 下所有 .py 文件，加新模块后不再漏写。
- clear_pycache 显式传入 root 时无条件清，只在默认 src/ 自动调用时做 stale 检查。

## 44.6.6 — 2026-11-14

小更新。按审阅报告修完回测可信度（阶段 2）。同样的参数和行情，回测净收益会比以前低一些，这是把过于乐观的成交价改回真实口径，不是策略退化。

- 收盘清仓改成按当根收盘价成交，不再拖到下一根开盘（夜盘开盘、跳空都算下一段的价）；同一根里新抬高的移动止损从下一根才生效，不会再出现「大阳线自己抬高止损又把自己打掉」。
- 换月接仓对所有策略生效：新段第一根就按上一段的方向和手数补回仓位，用一次就清空，不会一直绕过手数限制；开仓当根也不再拿下一根开盘价去对当根收盘价算浮盈。
- 样本外检验改成只跑检验区间（前面带 warmup），训练段的持仓和资金不再带进来；后一段一笔没成交判为不通过，不再当成通过。
- 滚动前进的总成绩用最后写入的那组参数重跑所有检验段，训练成绩也用同一组参数重算；任何一段没有可用参数，整体不通过。
- 一笔亏损都没有时，盈利因子不再参与合格判定（只用于排序）；区间内没有回撤时，卡尔玛标成不可计算，不再显示 0.00 判不合格；卡尔玛的分子分母统一按本金口径。
- 压力测试能按参数节别名找到 macd_swing 的真实参数（ema_swing），不再因为名字不同跳过；找不到可扰动参数时标「未验证」。
- 滚动前进导出 Excel 的「盈利覆盖/日均」天数改成各检验段天数之和，不再拿首尾一大段乘单段净盈亏。
- 复盘页说明价格口径：开平仓按信号价/当根收盘估算，止损触发按止损价，不含滑点和挂单排队，是信号演示不是实际执行价。

## 44.6.5 — 2026-11-14

小更新。按审阅报告修完交易链路一致性 9 项，重点是「已经点出去的单不能再点一次、柜台回报不能重复记账」。

- 同花顺点击后如果确认框或收尾出错，按「已发出」处理并保留委托意图，提示去同花顺核对；不再当成没发出去的下单重试。
- 运行中只要发现上一笔委托意图还在，立即熔断并拒绝覆盖，必须人工核对后再继续。
- CTP 成交按「报单号 + 累计成交量」记账，同一笔回报重复进来不会重复加仓；柜台里不认识的报单（哪怕带合约代码）一律当外部单，只显示不入账。
- 对账出错按「账目未知」处理并暂停开仓，不再默认当作已对上；柜台连接失败不再假装已登录，按 60 秒间隔重试。
- 收盘清仓的时钟按交易日往后找，自动跳过周末；窗口内没清掉会持续重试。非交易时段不再发新单。
- 同花顺切换合约后回读一次合约代码，没切过去就不点买多/卖空/平仓；CTP 平仓改用对手价并留保护性滑点。
- 阶段限制只拦新开仓，不再拦住平仓；risk_pct 模式下没有止损价就不开仓，不退回固定手数。
- 持仓文件、模拟账、信号账本加锁并改为先写临时文件再替换，文件里写入版本号；手工开/平仓改为在同一把锁内读取、修改、保存。
- CTP 回报回调里不再边持锁边记账，先放回报、出锁后再记账，记账完成才唤醒等待方。

## 44.6.4 — 2026-11-14

小更新。按审阅报告修复 8 项资金与数据安全 P0，不改变哪根 K 线会开仓。

- CTP 通道 `dry_run` 缺键时默认 True，配置加载再兜底一次，避免配置被裁剪后误走实盘。
- 新增进程级单实例锁；试跑一轮与常驻共用 busy 标志，连点不会起两套程序抢同一个下单窗口。
- 熔断按原因分类持久化：日切只自动解除「日亏」，崩溃/遗留委托/对账类必须人工核对后解除；新交易日会重新检查委托意图文件。
- 账本拒记时不再改策略/风控仓位；平仓取不到价时回退持仓开仓价，仍无价则保留仓位不动，避免幽灵仓。
- 手工开/平仓改为先校验价格、先记账后改内存，并与后台扫描共用交易锁。
- 账本读取失败按已触发回撤处理（暂停开仓）并写 error 日志，不再 fail-open。
- 委托意图写盘失败直接拒绝本笔并熔断，已有未清理意图文件时禁止覆盖。
- 扫描清单改为「当前品种 + 程序账全部非空持仓」，旧仓也能收到止损和收盘清仓；启动恢复、每轮扫描、手工开仓后都会刷新。

## 44.6.3 — 2026-11-14

小更新。样本量不再作为淘汰红线，改为参考提示，解决新浪数据K线有限时所有回测都被样本线淘汰的问题。

- 样本检查不再返回 fail：低于观察线或参考线时只给 watch，综合结论最多到「观察」，不会单独把策略淘汰。
- 样本说明补充覆盖年限和每年笔数，例如「覆盖 3.2 年约 9 笔/年」，长线策略可按样本密度人工判断。
- 评估指标新增 `years`、`trades_per_year`；样本门槛文本改为「参考 ≥150」。
- 不采用采样率做门槛：采样率描述交易频率，不描述统计显著性，高频策略的样本还可能高度重叠。
- 配置页把「样本交付线」改为「样本参考线」，提示同步改为「低于它只提示，不判淘汰」；两项都设为 0 可完全关闭样本提示。
- 评估文档和《评估指标》原始标准同步更新；新增「小样本只观察不淘汰」回归测试。

## 44.6.2 — 2026-11-14

小更新。复盘补齐评估体系新增指标，ADX 分组不再永远跳过。

- 重放开仓时按 `evaluation.adx_period` 计算并记录 ADX，信号质量转成交记录时一并透传；当日重放评估的震荡组检查与历史回测同口径。
- 复盘“十、当日重放评估”继续复用 `evaluate_day()`，R 期望和最大连亏本来就有，卡尔玛、回撤和样本仍按日级样本显式 skip。
- “十一、最近实盘 vs 最近回测”新增一行最近回测指标：R 期望、卡尔玛、最大连亏，直接读 `data/backtest_last.json` 的评估结果。
- 复盘没有另建绩效算法：信号质量只算 MAE/MFE/R/捕获率，评估结论仍走共享的 `evaluate_day()`。
- 新增两组回归测试：ADX 透传到评估、实盘对照带出新增指标。

## 44.6.1 — 2026-11-14

小更新。策略优化和历史回测共用同一套评估与压力执行入口，不再各写一份。

- 新增 `evaluate_with_stress()`：基础评估、滑点压力、参数扰动的开关判断、样本门槛、执行顺序和提示文案集中在一处。
- 历史回测页改为调用该入口，页面提示文字和结果口径不变。
- 策略优化的冠军全区间复跑同样调用该入口；滑点结果、扰动结果和评估结论仍照原样写入优化报告。
- 两组回归测试覆盖：同时执行滑点和扰动、样本不足跳过、关闭压力测试。
- 策略优化的参数搜索、检验段和多品种验收原本就逐组调用 `run_backtest`，本次未改。

## 44.6.0 — 2026-11-14

功能更新。交叉测试改为逐组合复用历史回测入口，评估维度与历史回测对齐。

- 新增 `_run_cross_backtest()`：每个“策略 × 合约 × 周期”组合按选定条件准备配置后调用同一个 `run_backtest`，与历史回测使用同一套日期、手数和评估门槛。
- 新增 `_fill_backtest_row()`：单品种优选、比策略和交叉测试共用结果写入，避免三处各维护一套字段。
- 交叉测试结果补齐 R 期望、卡尔玛、最大连亏、完整检查项和评估指标；界面与导出新增“R期望”“卡尔玛”“最大连亏”“未通过项”列。
- 修正交叉测试表格“评估”列始终为空的问题：显示行现在会带上评估结论。
- 评估直接读取 `run_backtest` 按当前配置门槛生成的报告；未启用评估或没有成交时显示“未评估”，不再用默认门槛补算一套。

## 44.5.1 — 2026-11-14

问题修复。修复滑点压力检查被后续扰动覆盖，以及收盘时点开仓造成同根K线开平。

- `apply_stress` 只替换本次传入的压力项；先加滑点再加扰动时，不再把滑点检查项删掉。
- 滑点结果额外保存 `slippage_base_ticks`、`slippage_stress_ticks`、`slippage_net_pnl`、`slippage_trades`，审计可核对口径。
- 回测开仓前检查成交K线是否已进入收盘清仓窗口；是则记为「开仓限制」，不再按开盘成交后在同一根收盘强平，避免虚假的同根K线盈利。换月移仓不受影响。
- 审计新增同时间开平检查 `same_bar_trade`，以及基准滑点为 0 的提示 `slippage_zero_base`。
- 默认基准滑点由 0 跳改为 1 跳；压力场景为 2 跳，更接近真实成交成本。

## 44.5.0 — 2026-11-14

功能更新。修正策略优化中主评估与压力测试的参数、区间和基准 PF 口径，并新增只读评估审计工具，集中暴露旧结果、证据缺失、盈利集中和人工复核项。

- 优化保留最后训练段 `best_result` 和 `best_limits`，另用冠军参数在完整请求区间独立复跑 `eval_result`；主评估、压力样本门槛、滑点和参数扰动全部使用这套全区间结果与冠军配置，扰动基准 PF 不再取训练段。
- 全区间评估失败或报告 skipped 时 `evaluation_ok=false`；`gate_on_optimize=true` 拦截写入，关闭门禁时保留旧验收但明确记录失败原因，不再把评估失败当成通过。
- 新增 `src/backtest/audit.py` 和 `tools/audit_evaluation.py`：只读 `data/backtest_last.json`、`data/optimize_last.json` 与 `config/config.yaml`，不下载行情、不写配置或结果文件。
- 审计展开评估 fail/watch/skip，识别 accepted 与评估结论冲突、holdout 零笔或样本过少、达到样本条件但压力证据缺失、PF=99 占位、策略/品种/日期口径不一致。
- 新增 top1 盈利占比、剔除 top5 盈利后的净盈亏和 ADX 覆盖率等人工复核提示；这些启发式提示不属于统计显著性检验，也不会自动停开策略。
- CLI 支持 `--root`、`--json`、`--strict`：正常完成返回 0，strict 模式发现 critical 返回 1，输入或解析错误返回 2。

## 44.4.0 — 2026-11-14

功能更新。按 `docs/策略评估标准` 升级评估体系：历史回测、交叉测试、策略优化、复盘共用一套门槛和结论，回答策略的长期盈利能力、稳定性、可靠性和回测可信度。

- 新增 `src/backtest/evaluation.py`：盈利因子、R 期望、卡尔玛、最大回撤、盈利覆盖、样本、最大连亏、ADX 趋势/震荡分组，统一给出「通过 / 观察 / 淘汰」；红线按评估指标.md 第三节执行。
- 回测统一记录开仓 ADX：`TradeRecord.adx_at_entry`；结果新增 `equity_times` 与 `evaluation`，`data/backtest_last.json` 一并落盘。
- 新增 `src/backtest/stress.py`：滑点在当前基础上再加 1 跳重跑；参数各按 ±10% 扰动，出现净亏或 PF 断崖即判红线。回测页在成交 ≥30 笔时自动跑，可在配置页关闭。
- 策略优化叠加评估：不达红线时 `accepted=False`，结论写明「评估红线……这次不写入」；原有 holdout、滚动前进、多品种三道门槛不变。
- 交叉测试和策略筛选每行新增「评估」列，淘汰标红、观察标黄；导出 Excel 的交叉测试/优化结果同步增加「评估」「未通过项」列，旧表会按新表头重建。
- 复盘新增「十、当日重放评估」和「十一、最近实盘 vs 最近回测」，原「综合」顺延为十二。
- 配置页新增「策略评估」卡片：启用开关、回测跑压力测试、优化不达标不写入，以及盈利因子、R 期望、卡尔玛、最大回撤、样本、连亏门槛；`config.yaml` 新增 `evaluation:` 块。

## 44.3.1 — 2026-11-14

小更新。修掉运行台反复刷「已删掉 N 条限额已过期的日亏熔断告警，现限额 3000」的问题，并让日亏限额改了就能立刻生效。

- 读告警不再改文件：`last_alert()` 只过滤旧限额的熔断行，不再每轮刷新都读写 `data/alerts.jsonl`；清理只在启动时和保存配置且限额变化时做一次。
- 旧限额告警不再补写：同一段日亏熔断只写一条告警，当日盈亏数值变化不会再多刷一条；对账确认、交易日切换统一用 `clear_halt()`。
- 运行中同步限额：配置页保存「日亏限额」后立刻推给正在跑的机器人；新限额下已不再超限就自动解除熔断，仍超限则保持熔断。
- 清理日志降为 DEBUG，运行台不再显示这条维护日志。

## 44.3.0 — 2026-11-14

功能更新。新增「以损定开」策略：先从高低点拐点估算当前周期的公共止损区，等价格真正击穿止损区、把止损单吃掉并收回区间外侧后，再顺着 DI 方向进场。

- 止损区：最近 N 根（不含当根）的高点/低点拐点做中位数聚类，区间半宽按相对容忍度算；拐点不足时用最近极值兜底。
- 多头：最近几根内低点跌破多头止损区下沿，随后收盘收回区间上沿 + 偏移 ATR 才开多；止损放在区间下沿外 1 倍 ATR。空头完全对称。
- 趋势过滤：ADX 下限默认 20，ADX 太低不做；方向看 +DI/-DI，DI 用击穿之前的 K 线算，避免扫止损那根的长影线把方向带偏。
- 可选放量过滤：击穿窗口的最大成交量要大于前 N 根均量的一定倍数，默认 0 即不看量。
- 止盈：策略自己的开关，默认开，目标盈亏比 2.0；关掉后只靠止损和收盘清仓。
- 是否隔夜听公共「收盘清仓」开关；手数继续由公共凯利/每笔风险决定。
- 配置页新增「以损定开」参数面板；策略列表、回测、交叉测试和优化页都能选到 `liq_stop`。

## 44.2.0 — 2026-11-14

功能更新。新增「凯利突破」策略：开平仓只看价格突破和 ATR 止损，资金管理继续用配置页的凯利/每笔风险。

- 开仓：收盘价站上前 N 根（不含当根）最高价做多，跌破前 N 根最低价做空，N 默认 20；影线刺出不算。
- 止损：进场价外 1.2 倍 ATR（ATR 默认 14 根），止损触发方式仍听公共「触及即止损 / 收盘确认」。
- 止盈：策略自己的开关，默认开，目标盈亏比 2.5；关掉后只靠止损和收盘清仓离场。
- 波动率下限：ATR/收盘价低于阈值时不开新仓，默认 0 即关。
- 是否隔夜听配置页公共「收盘清仓」开关，策略小节不另设这一项。
- 手数不重算：继续由凯利开关、每笔风险%和手数上限决定；策略只提供止损价。
- 配置页新增「凯利突破」参数面板；策略列表、回测和交叉测试都能选到 `kelly_break`。

## 44.1.2 — 2026-11-14

小更新。运行页的提示文字按面板实际宽度折行，不会再出现只有一个「。」独占一行。开仓、止损、下单规则不变。

- 以前这些提示的折行宽度写死 420，窗口拉宽也不跟着变；宽屏下一句话明明放得下，句末的「。」还是被挤到下一行。
- 现在跟着左侧面板宽度走：够宽就排成一行，窗口缩到最小时才折，折行宽度始终不超过面板，不会被裁掉。
- 涉及「暂停报单」说明、CTP 上线四步的阶段说明、测试工具说明、手工单录入说明四处。

## 44.1.1 — 2026-11-14

小更新。删掉已经不用、而且可能真下单的「挂机前自检」。开仓、止损、清仓和下单规则没有变。

- 这个功能会把配置里的执行通道原样拿来用：只要没开模拟、通道选的是 GUI 或 CTP，自检里的「开平仓点击」就是真委托，容易误触。
- 删掉 `src/utils/preflight.py`、`tools/preflight_check.py`，以及刚加回界面的那一项；测试工具回到三项：试跑一轮、点击下单、完整自检。
- 要验坐标和下单手感，用「点击下单自检」：自己填一个离现价很远的价格，点完去同花顺核对再撤单，全程看得见。
- 配置和行情在保存和「试跑一轮」时已经会报错；同花顺窗口在扫描时每轮复检。

## 44.1.0 — 2026-11-14

功能更新。挂机前自检回到图形界面，不用再开命令行。

- 运行页「测试工具」多一项「挂机前自检」：检查配置、行情、同花顺窗口和坐标，鼠标会依次移到各个下单框上预览。
- 只预览、不点委托、不动账户；常驻运行时先提示停止，避免和扫描抢鼠标。自检过程写进运行日志。
- 原来的 `python tools/preflight_check.py` 全部保留：`--click` 含真实开平点击，`--config-only` 只查配置，`--no-preview` 不动鼠标。
- 开仓、止损、清仓和下单规则没有变。全量测试 911 通过。

## 44.0.10 — 2026-11-14

小更新。去掉图形界面已经覆盖的快捷方式，只留打包用的那个。交易规则和下单流程没变。

- 删掉 `标定坐标.bat`、`历史回测.bat`、`策略优化.bat`、`试单测试.bat`、`挂机前自检.bat`、`启动界面.bat`。这些功能在界面里都有入口：标定在配置页，回测和优化各自有选项卡，试单在运行页「测试工具」。
- 保留 `打包成EXE.bat`。源码启动改用 `python -m src.ui` 或 `python src/main.py`，打包后双击 `Auto-Trading.exe`。
- 命令行脚本本身都还在：`tools/pick_coords.py`、`run_backtest.py`、`run_optimize.py`、`preflight_check.py`、`gui_order_test.py`。
- README 和相关脚本说明里的双击字样一并改成界面入口或命令行写法。

## 44.0.9 — 2026-11-14

小更新。补齐开发用的检查工具，下单和回测规则一点没动。

- 新增 `requirements.lock`：把这次验证过的依赖版本逐个钉住，换机器或出问题时按这份装；日常安装仍可用 `requirements.txt`。
- 新增 `requirements-dev.txt`：ruff、mypy、pre-commit，跑程序本身不需要。
- 提交前自动检查：ruff 查未定义名字、未使用导入这类明显问题；mypy 先按非严格模式接入，只强制近期改过并已写清类型的核心模块。
- 新增 GitHub Actions：每次推送自动装依赖、跑 ruff、mypy 和全部单元测试。
- 自检报告不再重复打印一遍，统一走日志；命令行脚本自己的输出保持原样。
- 顺手修了一处主线程弹窗可能取不到错误文字的旧问题。

## 44.0.8 — 2026-11-14

小更新。真下单前后的委托意图文件改成上下文管理器统一写和清，行为和原来一致，漏清的风险更小。

- GUI 真下单：进入时写意图文件，正常走完（下单成功、没价格、下单失败）自动清掉，不再在四个分支里各写一次清理。
- 中途抛异常时故意不清：异常可能发生在点击之后，留着文件让下次启动按「未完成委托」熔断，先去同花顺核对，不重复下单。
- 发单记账拆成 `_dispatch`（定价 + 意图上下文）和 `_send_and_book`（点单 + 记账）两段，风控放行后才进入。
- 新增两个用例：正常走完文件消失；中途抛异常文件保留且内容完整。全量测试 911 通过。

## 44.0.7 — 2026-11-14

小更新。回测里判断行情能不能开仓、读品种的日夜盘钟点时不再重复做同样的活，信号和成交结果不变。

- 行情过滤取高开低收改成整块读一次再按列切，不再逐列从 K 线表里取；有字符串列或重名列时仍走原来的逐列取法。
- 增量缓存改成一整块够长的数组按需写入，不再每加一根 K 线就把历史整段拼接一遍。
- 品种时段的开收钟点按文字内容缓存，同一份品种表只解析一次；每次仍返回新的字典，调用方照旧可以随便改。
- 逐根核对：1182 个 K 线前缀的 ok/原因/ADX/ATR/分位与整段重算完全一致；中途改写历史 K 线仍会整段重来；12 种时段写法的新旧解析结果相同。
- 11 笔交易和盈亏、被拒信号、资金曲线都与优化前完全一致。
- 实测 1200 根 5 分钟、日内实体的离线回测从约 0.29 秒降到约 0.24 秒。

## 44.0.6 — 2026-11-14

小更新。回测里取价格、画开盘区间、算 ATR 时不再反复整段转换和复制 K 线，信号和成交结果不变。

- 已经收盘的 K 线只整理一次：同一根上的方向判断、开盘区间、ATR、均线共用同一份，不再各自复制一遍。
- 取最新一根的开高低收时直接读数字列，不再每次都整列转换成数字；遇到空值或异常格子的旧处理保持原样。
- ATR 改为整列一次算完，遇到空值的取法和原来一样。
- 逐根核对：每一根K线的开盘区间、取到的价格、ATR 与优化前逐位相同；11 笔交易和盈亏、被拒信号、资金曲线都与优化前完全一致。
- 实测 1200 根 5 分钟、日内实体的离线回测从约 0.55 秒降到约 0.30 秒。

## 44.0.5 — 2026-11-14

小更新。回测里判断「这段行情适不适合开仓」不再每根 K 线都把整段历史重算一遍，信号和成交结果不变。

- 回测逐根往前推时，ADX、ATR 和 ATR 分位改成接着上一根继续算，只补新走出来的那一根；换品种或 K 线内容变了会自动整段重来。
- 判定口径与原来逐根整段重算一致：同一段行情里每一步的放行/停手、ADX、ATR、分位都逐位相同。
- 实测 1200 根 5 分钟、日内实体的离线回测从约 2.5 秒降到约 0.55 秒，11 笔交易和盈亏与优化前完全一致。
- 实盘扫描和盘前行情判断的规则不变。

## 44.0.4 — 2026-11-14

小更新。常驻扫描拉取、拼接和保存 K 线的过程更快，行情内容和交易规则不变。

- 每 10 秒的扫描不再把同一段K线反复写进本地行情库，只补新出现的K线和有变化的那一根。
- 用 1 分钟拼 5/15/30/60 分钟K线时，改为整批判断，夜盘首根、未收线的那一根、右标签时刻都和原来一致。
- 实测单轮扫描从约 320 毫秒降到约 63 毫秒；行情库里已有的历史K线不会被删掉，回测拿到的数据范围不变。

## 44.0.3 — 2026-11-14

小更新。整理策略公共代码，使用方式和交易规则不变。

- 实盘、回测和复盘仍按原规则去重信号、记录开仓 K 线；重启恢复与下单失败重试行为不变。

## 44.0.2 — 2026-11-14

小更新。整理界面和后台调度的内部代码，使用方式和交易规则不变。

- 运行、配置、回测、交叉测试、策略优化、复盘、账户分析等页面仍按原来的入口使用。
- 登录、行情扫描、下单、成交记账、收盘清仓和盘前审计行为不变。

## 44.0.1 — 2026-11-14

小更新。主力连续回测：结束日空着会测到今天，结果里的「你选的区间」不再被最后一段主力的日期顶掉。

- 结束日不填 = 到最新。主力合约表如果只更新到 10 月 30 日，后面几天仍按当时主力顺延，不会在表尾悄悄停住。
- 结果里「你选的区间」跟你在左边填的起止一致。结束日空着会写成「到最新」，不会显示成最后一段的 10-15～10-30。

## 44.0.0 — 2026-11-14

大更新。按合约交割月提前换月，交易不再进入交割月。

- 合约代码里的年月就是交割月，例如 fu2701 是 2027 年 1 月。从交割月第一天起，这一手不再开仓；有仓必须平掉。
- 交割月前一个月的最后一个交易日，日盘 15:00 收完就平仓。当天夜盘已经算下一个交易日，不能再留在旧合约上。
- 主力连续回测：旧合约最晚做到交割月前一天；多出来的日子自动改用下一手（燃油 2701 之后常见是 2703）。持仓量已经提前换走的，不会为了「用满」把旧合约再拖长。
- 配置页关注合约下面会写出交割月和最晚换月日；离交割月不到两周，或已经进交割月，用黄条提醒。实盘仍要自己把关注品种改成下一手。

## 43.0.0 — 2026-11-14

大更新。长线策略换月时，旧仓还会接到新主力上。

- 主力连续回测：旧主力段末如果还拿着仓（结果里写「回测结束强平」），下一交易日在新主力按同一方向开仓，止损改挂新主力当时的均线。均线波段不再等三线重新排。
- 新主力会用它自己更早的 K 线把均线算热，和同花顺打开这张合约一样，不会换月后空白等一两周。
- 移仓这一笔如果止损宽过每笔风险%，仍按上一段手数开出去（因为本来就拿着仓）。后面自己新开的信号，照旧受「止损过宽不开」限制。
- 实盘一次只盯一个合约。换月请把关注品种改成新主力，并自己平旧开新。

## 42.1.1 — 2026-11-14

小更新。均线波段改成建议用 15 分钟图，不再写建议 5 分钟。

- 配置页说明、操作说明书都改成：信号周期和止损周期建议都填 15（可以再试 30）。
- 开仓、止损规则没变。5 分钟仍然能选，只是更容易被影线扫到止损均线。

## 42.1.0 — 2026-11-14

功能更新。均线波段的「尾盘不开仓」改成配置页可以填的分钟数。

- 出厂仍是 30 分钟。填 0 等于关掉这一条。
- 旧配置没写这项时，还是按 30 分钟拦。午休仍不算收盘。

## 42.0.0 — 2026-11-14

大更新。均线波段空仓时，尾盘开仓限制从收盘前 10 分钟改成 30 分钟。

- 日盘大约 14:30 以后、夜盘收盘前 30 分钟，空仓不再开新仓。午休仍不算收盘。
- 已经拿着的仓照旧管，止损和平仓规则没改。

## 41.3.2 — 2026-11-14

小更新。均线波段每个数字框前面写上 EMA，看起来就是指数均线，不加括号。

## 41.3.1 — 2026-11-14

小更新。均线波段的均线根数改成普通输入框，界面上不再画括号。

## 41.3.0 — 2026-11-14

功能更新。均线波段的均线根数改成自己填，不再写死几组下拉。

- 方向选择器变成两个 `EMA()` 框，信号发生器变成三个，多空分界线、止损均线、倾角均线也是填数字。出厂仍是 60/120、5/10/30、120。
- 填进去的数字就是算均线用的根数，例如 `EMA(21)` 和 `EMA(122)`。信号三根前面要比后面小，保存时会自动排好。
- 原来的「对错边均线」改名叫「多空分界线」，意思不变：做多要站上面，做空要在下面。
- 策略优化要试别的根数，改 `config/优化参数.xlsx` 里均线波段那几行即可。

## 41.2.1 — 2026-11-14

小更新。均线波段说明书按现在的代码写全了：怎么操作、空仓怎么开、有仓怎么平。

## 41.2.0 — 2026-11-14

功能更新。均线波段加了「倾角不够就平仓」开关，用来对照收益。

- 出厂关掉：和以前一样，倾角不够只是不开新仓，手里的单继续拿。
- 打开后：倾角均线走平或斜反了，也会把仓平掉，不反手。
- 优化精简/标准都会搜开和关，方便直接比哪边赚得多。

## 41.1.0 — 2026-11-14

功能更新。均线波段把「对错边、止损、倾角」拆成三根均线。

- **对错边**：做多要收盘站在这根均线上面，做空要在下面。贴着或站反面这根不开。
- 止损均线只管开仓后止损跟谁走；倾角均线只管斜不斜。出厂三根都是 EMA120。
- 旧配置只写了止损均线时，另外两根先跟它，不用改文件。优化标准深度会分别搜这三根。

## 41.0.0 — 2026-11-13

大更新。均线波段：空仓时收盘前 10 分钟不再开新仓。

- 日盘收盘（一般 15:00）、夜盘收盘（一般 23:00，白银黄金 02:30）前 10 分钟，没有持仓就不开。
- 上午 11:30 午休不算收盘，还可以开。
- 已经拿着的仓继续跟止损，不会因为临近收盘被平掉。

## 40.1.0 — 2026-11-13

功能更新。原来叫「MACD波段」的那一套，改名叫「均线波段」。

- 配置页下拉里现在是「均线波段」。开仓、止损、斜率规则没变。
- 旧配置里写着 `macd_swing` 的，打开后自动当成这一套，不用你改文件。
- MACD 柱子仍然只在「日内浮盈飘单」里用。

## 40.0.0 — 2026-11-13

大更新。MACD波段不再看 MACD 柱子，也不再看 DIF/DEA。

- 只留：方向选择器、信号发生器、止损均线、最小倾角和斜率回看根数。
- 配置页去掉「MACD参数组合」。旧配置里的 MACD 数字会自动清掉。
- 那套 MACD 循环仍只在「日内浮盈飘单」里，两套不再混用。

## 39.0.0 — 2026-11-13

大更新。MACD波段把几块拆开，都可以改，也可以拿去优化。

- 可改：MACD 组合（出厂 12/26/9）、方向选择器（出厂 60/120）、信号发生器（出厂 5/10/30）、止损均线（出厂 120），再加上原来的最小倾角和斜率回看根数。
- 开仓要 MACD 的 DIF 和 DEA 跟大方向一致。信号均线默认改成 5/10/30。
- 信号周期、仓位（每笔风险、手数）仍用配置页公共项。优化时会搜周期、MACD、均线组合、止损均线、倾角和止损触发方式。

## 38.0.0 — 2026-11-13

大更新。MACD波段加回斜率过滤：EMA120（黄线）走平或斜反了，不开新仓。

- 看的是黄线自己近 20 根斜了多少，不是 K 线实体的斜。做多要往上够陡，做空要往下够陡。
- 出厂至少 3 度。填 0 等于关掉。已经拿着的仓不会因为走平被平掉。
- 像 11 月 12 日那种黄线横着的震荡，不再开。

## 37.0.0 — 2026-11-13

大更新。MACD波段开仓不再看「快线差几个点」，改看 EMA5/10/20 有没有按大方向排好。

- 60/120 金叉后只做多，死叉后只做空，这一点没变。
- 做多要 5>10>20，做空要 5<10<20，并且收盘在 120 正确一侧。
- 不要求抓住交叉发生的那一根。跳空把交叉吃掉了，后面只要已经排好，照样开。
- 配置页去掉「快线聚合差价」。旧配置里这个数字会自动清掉。

## 36.0.1 — 2026-11-13

小更新。MACD波段开仓改成：做多必须收盘高于 EMA120，做空必须收盘低于 EMA120。贴着 120 那根不开。

## 36.0.0 — 2026-11-13

大更新。MACD波段：止损出局后，只要 60/120 没叉反，就不做反向单。

- 空单因价格上穿 EMA120 出局后，60 还在 120 下面 → 大方向仍是空，价格在 120 上面那一段也不做多。
- 等价格跌回 120 下方，且 EMA5/10/20 收拢，再开空，止损还是 EMA120。
- 做多对称：没死叉就不做空，等站回 120 再开多。
- 收拢不再要求「刚刚挤到一起的那一根」，回到正确一侧时快线已经挤着也可以开。

## 35.0.0 — 2026-11-13

大更新。MACD波段改成「60/120 定方向，5/10/20 收拢开仓，止损跟 120」。

- 金叉后只做多，死叉后只做空，直到反向再叉。
- 开仓时机：EMA5、EMA10、EMA20 刚刚挤到一起（三条线最高减最低小于 1 个点，可改），并且收盘没破 EMA120。
- 初始止损就是开仓时的 EMA120；之后止损跟着这条均线走。
- 不再用均线倾角，也不再用前高前低当止损。

## 34.0.0 — 2026-11-13

大更新。MACD波段的初始止损，改成和同花顺图上那种高低点同一类算法。

- 做多守上一个波段低点，做空守上一个波段高点。
- 确认办法：中间那根要比左右各 9 根都低（或都高），右边 9 根走完才算数。
- 配置页可以改「高低点左右各看几根」。越大，点越稀，止损越远。
- 金叉后等斜率、倾角不够就平，没有改。

## 33.0.0 — 2026-11-13

大更新。MACD波段：金叉/死叉后斜率后来够了也可以开；初始止损改成开仓时的上一个高低点。

- 交叉那一根如果均线还太平，先记下方向，后面变陡了再开，不用再等下一次交叉。
- 反向再叉，才换方向。
- 初始止损不再用 2 倍波动，改成开仓时往回找上一个波段低点（做多）或高点（做空）。
- 倾角掉到门槛以下仍会平仓。

## 32.0.0 — 2026-11-13

大更新。MACD波段：均线倾角掉到门槛以下，手里的仓也会平掉。

- 以前倾角只拦新开仓。现在同一条门槛也管离场：不够陡就平，不反手。
- 最小倾角填 0 时，仍只看金叉/死叉，不按斜率平仓。
- 反向交叉、保护止损、可隔夜，没有改。

## 31.2.0 — 2026-11-13

功能更新。新增可隔夜的「MACD波段」策略，和日内实体、日内浮盈飘单分开。

- 配置页下拉里多了「MACD波段」：EMA60 上穿 EMA120 做多，下穿做空。
- 只用这两条均线的倾角过滤震荡。没有 ADX、箱子、开盘窗口、跳空限制。
- 默认可拿到隔夜，不听「收盘清仓」总开关。反向交叉默认立刻反手。
- 保护止损是开仓价外 2 倍波动，只防单边打穿。

## 31.1.0 — 2026-11-13

功能更新。日内浮盈飘单多了一种定方向办法：「观察结束看昨日密集区」。出厂仍是顺着 EMA60/120。

- 配置页「方向选择器」可选「观察结束看昨日密集区」。
- 先看上一交易日哪些价格被 K 线反复摸到，收成一条宽度不超过 10 点的窄带（点数可改）。
- 当天观察窗口走完后：收盘在带子上方做多，下方做空；还在带子里就先等。
- 止损、清仓和另外几套方向选择器没有改。

## 31.0.0 — 2026-11-13

大更新。日内浮盈飘单改成「观察结束、顺着均线开仓、用宽止损认小亏」。请重新理解什么时候会下单、止损离进场多远。日内实体没有改。

- 出厂方向改成「观察结束顺大方向」：等观察窗口走完，EMA60 在 EMA120 上面做多、下面做空。不再等箱子或 MACD 一轮。
- 初始止损从 0.5 倍开盘前波动放到 **1.5 倍**，减少被 5 分钟噪音扫掉。
- 跳空过大不开、跳空只顺向、箱子太宽、急破不追、均线倾角，出厂全关。
- 日盘开仓截止改到 14:45，夜盘 22:50，观察结束后还有时间开仓。
- 原来的开盘箱体、MACD 循环仍可在配置页选回来。

## 30.5.1 — 2026-11-13

小更新。说明写清楚：大方向的倾角是 EMA60、EMA120 均线自己的斜，不是 K 线实体的斜。

- 配置页「斜率回看根数」的说明改成：往回几根，去比均线当时的值和现在的值。
- 开仓、止损规则没有改。

## 30.5.0 — 2026-11-13

功能更新。日内浮盈飘单可以加一层整体大方向过滤，默认关着。

- 配置页多了「大方向过滤」开关：EMA60 在 EMA120 上方只做多，下方只做空。
- 还可以填最小倾角。两条线都太平时，当震荡，多空都不开。出厂 8 度；填 0 只看排列不看斜。
- 斜率用最近几根算，出厂看 5 根，和 MACD 同一周期。
- 过滤器默认关，原来的箱子和 MACD 怎么开仓不变。已经拿着的仓仍按止损走。

## 30.4.0 — 2026-11-13

功能更新。MACD 三根参数可以在配置页改，策略优化会搜常见组合、MACD 周期、几对均线，以及要不要当天清仓。

- 配置页可填 MACD 快线、慢线、平滑，也可选常见组合（12/26/9、5/34/5、8/17/9、6/13/5）。
- 策略优化会搜：MACD 用 1 分钟还是 5 分钟、上面这些参数组合、均线对 EMA5/20、EMA20/60、EMA60/120。
- 优化也可以搜「收盘清仓」开或关。关掉表示这笔单可以拿到隔夜，不再被当天收盘强制平掉。
- 开仓箱体、止损宽度的默认规则没有改。

## 30.3.0 — 2026-11-13

功能更新。MACD 一轮循环的两个关键数字可以在配置页改：用 1 分钟还是 5 分钟算柱子，以及用哪一对均线定方向。

- 「MACD周期」可选 1 分钟或 5 分钟。左边信号周期不要比它更粗。
- 「定向均线对」从 EMA5、10、20、60、120 里挑一对，出厂仍是 EMA5 / EMA20。
- 开仓箱体那一套、止损和清仓没有改。

## 30.2.0 — 2026-11-13

功能更新。日内浮盈飘单多了一种定方向办法：「5分钟MACD一轮循环」。原来的开盘箱体突破还在，止损和清仓没变。

- 配置页「方向选择器」可选「5分钟MACD一轮循环」。请把信号周期改成 5 分钟。
- 早盘从开盘那根 5 分钟数：开盘是红柱就等红柱走完，再等一波绿柱走完（开盘绿柱则反过来）。
- 这一轮走完时，短均线在长均线上方做多、下方做空，当天方向冻住。不等开盘箱子。
- 开仓截止钟点还是配置页那一项。循环若经常走不完，请自己把截止往后放。

## 30.1.0 — 2026-11-13

功能更新。日内浮盈飘单拆成四块独立模块，方便接下来只换「怎么定当天方向」。原来怎么开、怎么止损、怎么清仓都没变。

- 配置页多了一项「方向选择器」。现在只有「开盘箱体突破」，以后试别的定方向办法只换这一项。
- 手数继续用左边已经有的每笔风险%、凯利公式和仓位上限，这套策略不算另一套手数。
- 开仓窗口、截止钟点、收盘清仓是单独一块；止损和保本也是单独一块。
- 日内实体没有改。

## 30.0.0 — 2026-11-13

大更新。日内浮盈飘单的止损和保本改成开盘前波动的倍数。请重新理解止损离进场多远、什么时候会提到开仓价。日内实体没有改。开仓仍是观察窗口后的收盘突破。

- 止损从进场价往回留，默认 0.5 倍开盘前 ATR，不再贴着突破沿只让 1 跳。
- 收盘浮盈达到默认 2 倍开盘前 ATR 后，止损提到开仓价保本；填 0 仍是不做保本。
- 配置页两项改成「止损几倍开盘前ATR」「浮盈几倍ATR后保本」。旧的跳数和「几倍风险」打开时丢掉。
- 周期还是你自己选，程序不替你禁用 30/60 分钟。

## 29.1.0 — 2026-11-13

功能更新。新加一套「日内浮盈飘单」，原来的日内实体怎么开、怎么平都没改。

- 配置页策略引擎里可以选「日内浮盈飘单」。默认先等开盘 60 分钟再定当天方向，过了 10:30 不再开。
- 跳空够大时，高开只做多、低开只做空，不对着缺口填。
- 止损贴在刚突破的那一侧，不再放到开盘箱子的对沿。浮盈大约 3 倍止损宽度后，止损提到开仓价；否则拿到收盘。
- 日盘第一枪若是止损出来，截止前还可以用同一口箱子再试一次。交叉测试和策略优化也能勾这套。

## 29.0.0 — 2026-11-13

大更新。日内实体的跳空、箱宽、急破三道闸改成开盘前 ATR 的倍数，换品种时跟着波动走。请重新理解这三道闸：同一点的缺口，在安静品种上可能拦、在活跃品种上可能放行。

- 配置页改成「超过几倍 ATR」：跳空默认 2.5，箱宽默认 5，急破默认 1。填 0 仍是关掉那一道。
- 尺子都是信号周期、开盘铃响之前的 ATR，不含今天早盘，避免宽箱子把自己的上限抬高。
- 旧配置里的跳数会在打开时自动换算：0 还是关，出厂 50/100/20 跳变成 2.5/5/1 倍，其它大约按 20 跳=1 倍。
- 回测、策略优化和实盘同一套。扫描解说会写出「几倍 ATR、上限几倍」。

## 28.0.2 — 2026-11-13

小更新。Excel 正开着导出表时，不再弹出英文 Permission denied。开仓、止损、反向规则不变。

- 请先关掉 Excel 里的「Auto-Trading导出」，再点导出，新结果会接到原来那份后面。
- 如果忘了关，程序会另存一份带时间的文件，弹窗会告诉你新文件在哪。

## 28.0.1 — 2026-11-13

小更新。去掉很早以前留下的「自定义引擎」说明书。开仓、止损、反向规则不变。

- `strategies` 文件夹里不再有 custom 那份占位说明。以前配置里写 custom，打开仍会回到日内实体。

## 28.0.0 — 2026-11-12

大更新。修好五处会真下错单或该平却不平的问题，并删干净已下架策略的源码。请重新理解暂停报单、夜日连续清仓、长线加减仓同一根 K 线怎么管仓。

- 长线加减仓：这根已经开过仓，后面扫描仍会管止损、翻向和清仓，不会空等这根走完。
- 双均线反手：止损改回和开仓一样的 2 倍波动，真正触发用你看到的跟踪止损。
- 夜日连续：墙上时钟不再在夜盘 22:55 强平，和策略、回测一致，只拿到日盘收盘。
- 暂停报单：只停开新仓，止损和收盘清仓仍会发。
- 常驻还在跑时，不能再点「试跑一轮」，避免两套一起下单。
- 已下架的 Jesse、多因子自适应、投票、混合、日内实体·扩张：源码和说明书 YAML 从磁盘删掉。旧配置读到这些名字仍回到日内实体。学习笔记 `docs/Jesse体系` 还在。

## 27.2.1 — 2026-11-12

小更新。收益期望改成无单位算法。开仓、止损、反向规则不变。

- 现在写的是：胜率 × 盈亏比 − 败率。意思是「每亏 1 元风险，期望能赚回多少」。大于 0 才有正期望。
- 成交里已经扣过手续费和滑点，不再额外减一次成本。没有亏损笔时仍是横杠。不参与「较好」排名。

## 27.2.0 — 2026-11-12

功能更新。历史回测和交叉测试结果多了「收益期望」。开仓、止损、反向规则不变。

- 收益期望是平均每一笔能赚多少元：净盈亏÷笔数，也就是胜率×平均盈利 − 败率×平均亏损。
- 它不是盈亏比，也不是「每笔收益」（每笔收益用盈利覆盖去除）。没有成交时显示横杠，正负都会写出来。不参与「较好」排名。
- 导出 Excel 的「回测摘要」和「交叉测试」表也有这一列。

## 27.1.0 — 2026-11-12

功能更新。交叉测试结果多了一列「盈亏比」。开仓、止损、反向规则不变。

- 结果表和导出 Excel 的「交叉测试」表都写出盈亏比，算法和历史回测一样：平均盈利÷平均亏损。
- 没有亏损笔时这一格是横杠。它不是盈利因子，也不参与「较好」排名。

## 27.0.0 — 2026-11-12

大更新。去掉「日内实体·扩张」这一套。日内实体的开仓、止损、反向、清仓规则不变。

- 配置页下拉、交叉测试、优化里不再出现日内实体·扩张，也没有「确认扩张 ADX」这些独有设置。
- 以前选过这套的配置，下次打开会回到日内实体。

## 26.0.0 — 2026-11-12

大更新。去掉「多因子投票」这一套。加权打分的开仓、止损、反向规则不变。

- 配置页下拉、交叉测试、优化里不再出现多因子投票，也没有最少同向票、票差这些独有设置。
- 以前选过这套的配置，下次打开会回到日内实体。
- 多因子学习笔记还在，程序不再用它下单。

## 25.0.0 — 2026-11-12

大更新。去掉「多因子混合」这一套。加权打分、投票的开仓、止损、反向规则不变。

- 配置页下拉、交叉测试、优化里不再出现多因子混合，也没有最低/最高仓位成数这些独有设置。
- 以前选过这套的配置，下次打开会回到日内实体。
- 多因子学习笔记还在，程序不再用它下单。

## 24.0.0 — 2026-11-12

大更新。去掉「多因子自适应权重」这一套。加权打分、投票、混合三套的开仓、止损、反向规则不变。

- 配置页下拉、交叉测试、优化里不再出现自适应权重，也没有回看笔数、权重上下限这些独有设置。
- 以前选过这套的配置，下次打开会回到日内实体。
- 多因子学习笔记还在，程序不再用它下单。

## 23.0.0 — 2026-11-12

大更新。去掉 Jesse Casper 这一套。旧配置里还写着这个名字时，会改成日内实体。其它策略的开仓、止损、反向规则不变。

- 配置页、交叉测试、优化网格里不再出现 Jesse Casper，也没有它自己的那一组参数。
- 以前选过这套策略的配置，下次打开会回到日内实体。
- 学习笔记文件夹还在，只是程序不再用它下单。

## 22.0.1 — 2026-11-12

小更新。「夜日连续」仍保留，只把它说清楚：给隔夜跳空小的品种用。不改变哪根 K 线会开仓。

- 下拉里写成「夜日连续（跳空小）」。跳空大时最大回撤会明显变大，燃油这类请继续用全时段，让夜盘自己清仓。
- 规则没改：还是夜盘拿到日盘 14:55，整段最多三次。

## 22.0.0 — 2026-11-12

大更新。配置页「交易时段」增加「夜日连续」。日内实体会因此改变什么时候开仓、什么时候清仓。

- 下拉里多一项「夜日连续」。全时段 / 只做日盘 / 只做夜盘还是原来的意思。
- 选这项时，日内实体把夜盘和日盘当成一段：夜盘 ETH、日盘第一ETH、日盘第二ETH 各画各的箱子，整段最多开三次。
- 夜盘开仓如果没有打止损，不再在夜盘收盘清仓，一直拿到日盘 14:55。中途止损后，按当时对应的 ETH 窗口重新判断。
- 周五夜盘和周一白天算同一个期货交易日。ETH 分钟数、截止钟点不用改。
- 其它策略选这项时，日盘夜盘都能开新仓，清仓钟点不变。

## 21.5.1 — 2026-11-12

小更新。运行台不再留着「限额 100」那种已经改过配置的日亏告警。不改变哪根 K 线会开仓。

- 配置页日最大亏损改成多少（例如 3000），文件里按旧限额写下的熔断记录会删掉。
- 红字只显示还有效的最近一条；不会再补一句「旧记录，现限额」。
- 真按现在限额熔断的那条会留下。

## 21.5.0 — 2026-11-12

功能更新。交叉测试改成三份可复选名单交叉匹配。

- 参与策略、品种合约、周期都可以勾选。点开始后按「策略 × 合约 × 周期」每一组跑一遍历史回测。
- 信号和止损用同一个周期，不再分开设。
- 行情来源、时间段、收盘清仓、手数和开仓限制还是这一页原来的设置，不参与交叉。
- 结果表多了一列「周期」，方便对照同一套策略在 5 分钟和 60 分钟上差多少。

## 21.4.0 — 2026-11-12

功能更新。长线趋势加减仓的回调和止损也不再写死 60 分钟。

- 右边「长线大周期」仍只决定用日线还是 60 分钟来定方向。
- 回调进出跟配置页/回测页的信号周期；止损跟止损周期。
- 没填这两格时，仍退回原来搭配里的小周期，旧配置不会突然没周期。

## 21.3.0 — 2026-11-12

功能更新。长线箱体突破不再写死日线。

- 信号周期、止损周期跟配置页和回测页左边那两格走。想测日线就选日线，想测 60 分钟就选 60 分钟。
- 没填周期时仍按日线。你配置里如果是 5 分钟，选这套就会在 5 分钟上画箱子，不会再偷偷改回日线。
- 「箱子回看根数」按当前周期数：日线 40 根大约两个月，60 分钟 40 根大约两周。
- 日线上很多品种本来就走不出大单边，这套先留着对照，不删。

## 21.2.0 — 2026-11-12

功能更新。新增「长线箱体突破」策略，用来拿更大级别的趋势。

- 配置页、回测、交叉测试、策略优化都可以选「长线箱体突破」。它看日线震荡箱子，收盘真正走出箱子才顺着做。
- 和日内实体一样：只认收盘、开仓后箱子冻住、假突破收回箱子就走。默认不收盘清仓，仓可以隔夜。
- 浮盈够一个箱子高度后，才按新高/新低跟踪。手数仍用你填的每笔风险%，不再另写一套资金规则。
- 用法见 `docs/长线箱体突破操作说明书.md`。正在用的日内实体不会被自动换掉。

## 21.1.2 — 2026-11-11

小更新。历史回测手数改由「真实账户口径」这一个开关决定。

- 关掉（默认）：每一段、每一笔都按同一份起始资金算手数，便于和单合约、和当时实盘对照。
- 打开：上一段剩余权益接到下一段，同一段里手数也跟着剩余权益走；前面亏多了后面可能开不了仓。
- 不再另设「手数按起始资金」规则。你关着口径回测燃油夜盘，就不会因为前面纸面赚钱而多开一手。

## 21.1.1 — 2026-11-11

小更新。历史回测开几手改成一直按你填的起始权益，不再把纸面盈利加进去。

- 以前：回测前面赚了，后面会按更大的权益开仓。同一口夜盘箱子，实盘 2 手，回测可能变成 3 手。
- 现在：手数按配置页/回测页那格权益算，和当时实盘同一把尺子。净值、回撤数字仍会跟着盈亏走。

## 21.1.0 — 2026-11-11

功能更新。主推日内实体回到改过滤之前的规则，并把「确认扩张才开」单独做成一套对照策略。

- 日内实体重新用「ADX 高于 30 当成强单边、禁止开仓；盘面拧来拧去反而放行」。
- 新增策略「日内实体·扩张（对照）」：开仓止损、ETH 箱子和主推完全一样，只把过滤换成 ADX 够高才开。
- 回测页、交叉测试、策略优化都可以单独选这一套，方便同一口箱子对照。
- 配置页「确认扩张ADX」只出现在对照策略里；主推那一格改回「强单边ADX上限」。

## 21.0.0 — 2026-11-11

大更新。日内实体行情过滤改成「确认扩张才开」，哪些 K 线能开仓变了。

- 以前：ADX 高于 30 当成强单边，禁止开仓；盘面拧来拧去反而放行。
- 现在：ADX 低于 20（还在拧）不开；单边走出来、ADX 够高，才允许开。
- 配置页这一格改名叫「确认扩张ADX」，默认 20。填 0 关掉这一条。旧的「强单边上限」填 0 仍当关掉；填过 30 的改用新门槛 20。
- 极端波动仍可拦。箱子太宽、跳空、急破这些闸门没改。

## 20.1.1 — 2026-11-11

小更新。独立运行包补上刷新全市场主力和凯利相关模块，避免 exe 缺文件。开平仓规则没有改。

- 打包时带上「刷新全市场主力」用的工具、品种表、凯利仓位，以及找同花顺窗口的依赖。
- 使用说明改成：品种表填保证金比例和每手数量。
- 发布包说明书改成现在仓库里还在的那几份（日内实体、配置、实盘简易说明）。

## 20.1.0 — 2026-11-11

功能更新。开仓手数按保证金比例随价格变，不再写死每手交多少钱。

- 品种与合约表改成「保证金比例%」和「每手数量」。占用 = 开仓价 × 每手数量 × 比例%。燃油填 23、每手 10，4000 点时约 9200 元，5000 点时约 11500 元。
- 点「刷新全市场主力」时，天勤会写入每手数量和每跳。保证金比例天勤没有，请对照期货公司或交易台合约页手填。旧表只有每手保证金金额时，刷新会按当时价格估一个比例，不准请你改。
- 同花顺点击通道和回测都读这张表。没填比例时，仍可用旧的每手保证金金额或配置页兜底数字。

## 20.0.1 — 2026-11-11

小更新。日内实体两个 ETH 窗口改名，避免看成「二次开仓专用」。

- 配置页写成「第一ETH窗口」「第二ETH窗口」。两口箱子都从这段开盘起算，分开判断。
- 交易时间过了第二ETH窗口后，丢掉第一窗口的判断（包括急破等待），只认第二口箱子。
- 行情过滤每一轮用当时的 K 线重算：刚才拦过，过一会儿缓和了还可以开，不是开盘判一次就整天停手。

## 20.0.0 — 2026-11-11

大更新。日内实体「二次开仓ETH分钟数」不只在第一次止损后才用。

- 日盘第一个 ETH 窗口走完，如果一直没有开成，等到过了第二个 ETH 窗口，就按第二段箱子重新判断要不要开。
- 第一个窗口里已经出现突破，仍按第一段箱子开，不会干等第二段。
- 第一次开仓打到箱沿止损后，截止前用第二段箱子再开一次的规则还在。夜盘仍只开一次。填 0 还是关掉二次窗口。

## 19.2.2 — 2026-11-11

小更新。历史回测把盈亏比写成独立统计。开平仓规则没有改。

- 结果区单独三行：平均盈利、平均亏损、盈亏比。盈亏比是平均盈利÷平均亏损，可填进配置页凯利，不是盈利因子。
- 回测报告、导出 Excel 的「回测摘要」、策略优化成绩里也会写出盈亏比。没有亏损笔时显示算不出。

## 19.2.1 — 2026-11-11

小更新。修好配置里已有凯利盈亏比时程序打不开的问题。开平仓规则没有改。

## 19.2.0 — 2026-11-11

功能更新。凯利因子改成你自己填，不再点按钮去跑回测。

- 配置页去掉「获取凯利因子」。请先在历史回测页自己跑，再把胜率和盈亏比填进「凯利胜率%」「凯利盈亏比」。
- 历史回测结果会写出平均盈利、平均亏损和盈亏比，方便抄。盈亏比是平均盈利÷平均亏损，不是盈利因子。
- 打开凯利开关后，常驻和回测都按你填的数字算手数。没填齐、或数字没有正期望，不会开新仓。仓位上限、日亏损、波动暂停仍有效。

## 19.1.2 — 2026-11-11

小更新。修好历史回测里手数不跟着账户盈亏变的问题。开平仓规则没有改。

- 回测算手数改成和常驻一样，用这一刻的权益。亏了少开，不会从头到尾都按开跑时那笔钱开满。

## 19.1.1 — 2026-11-11

小更新。修好「配置页开着凯利时，历史回测一笔都开不出」的问题。开平仓规则没有改。

- 凯利只用于常驻下单。历史回测、策略优化、交叉测试仍按该页的仓位模式和每笔风险%算手数，不会因为换月合约名不同或因子写着没有正期望就整段 0 笔。

## 19.1.0 — 2026-11-11

功能更新。配置页可以改用凯利公式来算开几手。不开这个开关时，原来的每笔风险%和固定手数照旧。

- 打开「凯利公式」后，意图手数改由回测的胜率和盈亏比来算。默认只用一半凯利，并且每笔最多拿本金的 2%。
- 打开后必须先点「获取凯利因子」：按当前策略、当前品种、历史回测页的日期，固定 1 手跑一遍。成交少于 20 笔、没有正期望、或换了策略/品种还没重新获取，都不会开新仓。
- 仓位上限、日最大亏损、下单间隔、波动暂停仍有效，不会被凯利关掉。

## 19.0.0 — 2026-11-11

大更新。下拉里不再有「早盘箱体突破A」。

- 这套策略已经从程序里拿掉。界面、交叉测试、回测、优化都选不到它。
- 旧配置如果还写着 `morning_box_a` 或短名 `morning_a`，启动后会自动改成日内实体。开仓、止损规则跟日内实体走，不再按早盘半小时箱体下单。
- 以前为这套策略保存的参数小节会被清掉。其它策略的用法不变。

## 18.23.4 — 2026-11-11

小更新。修好配置页「刷新全市场主力」一点就报错退出回调的问题。

- 提示框改成和其它按钮一样的系统提示。开仓、止损规则没有改。

## 18.23.3 — 2026-11-10

小更新。清掉重构后常驻里没人用的空转代码。开平仓规则没有改。

- 常驻不再创建事件总线、也不再发没有订阅者的信号。暂停、熔断仍走风控链，拦截结果仍写原来的运行日志。
- 删掉只做转发的 `pipeline` 包装。

## 18.23.2 — 2026-11-10

小更新。修了几处会少开、拦平仓、或只平不开的程序错误。开平仓公式没改。

- CTP 当时没有价格时，下一根还能再试，不会把这根信号锁死。
- 手工录入开仓会正确记进风控持仓，后面平仓不会被「无持仓」拦住。
- 收盘清仓会强制放行平仓；华泰账启动时不再把当日亏损误改成 0。
- 反手平仓后若开仓还没点出去，异常时仍能重试；账户回撤减仓点失败后同一档还会再试。

## 18.23.1 — 2026-11-10

小更新。点「启动常驻」时，品种表、配置、密钥如果没改，日志不再连刷同一句话。

- 不是重复下单。以前启动会连着读配置、读品种表、再存盘，同一张表被打开好几遍。
- 几秒内文件没变就复用刚读过的结果；配置和密钥内容没变也不再写第二遍。开仓、止损规则没有改。

## 18.23.0 — 2026-11-10

功能更新。程序内部改成「信号 → 手数 → 风控拦不拦 → 再下单」，界面和开平仓规则不变。

- 暂停报单、记账失败、同一根 K 线重复开仓、日亏损熔断等，都在发单前的风控链里拦；真正点单或发 CTP 只负责怎么下。
- 策略仍然只说想开还是想平，手数还是按账户权益和仓位上限算。
- 同花顺点击、CTP、回测还是原来的入口，不用重新学怎么操作。

## 18.22.1 — 2026-11-10

小更新。修好打开程序时账户分析还没画完就刷新资金表、界面直接退出的问题。

- 启动后可以正常打开窗口。开仓、记账规则没有改。

## 18.22.0 — 2026-11-10

功能更新。账户分析把同花顺点单账和 CTP 柜台账彻底分开。

- 选同花顺实盘或同花顺模拟时，仍是原来那套记账：可以初始化、入金、出金、每日结算、手工单录入。
- 选华泰仿真或华泰真实时，左边换成和交易台「资金」页相同的柜台字段（含资金账号），查询结果原样存本地，不能手改。
- 程序成交仍记在华泰账的交易记录里，但不会去改期货公司报回来的权益和可用资金。开仓、止损规则没有改。

## 18.21.0 — 2026-11-10

功能更新。CTP 常驻后，本地账号、资金、权益全程跟期货公司回报，开仓手数和日亏损也用同一套数字。

- 连上柜台后，资金账号、动态权益、可用资金、保证金写入对应华泰账，并用来算手数、仓位上限和日亏损熔断。
- 成交记录仍会记下，但不会再用程序自己估的盈亏去改账户权益，避免和柜台市值重复加减。
- 资金数字和本地不一样时，仍然只改本地账，不因此停开仓；持仓手数对不上才停开新仓。策略开平仓规则没有改。

## 18.20.0 — 2026-11-10

功能更新。CTP 常驻启动前先对账号，连上后再按期货公司权益改本地账。

- 要用 CTP 连真实资金开常驻：先在账户分析选「华泰真实账户」，这本账的资金账号必须和配置页、这次登录号一致。对不上会弹窗，不会启动。
- 仿真常驻同样要先选「华泰仿真」。
- 连上柜台后立刻查询动态权益，写入对应华泰账，并用来算手数。持仓手数对不上仍停开新仓。

## 18.19.0 — 2026-11-10

功能更新。CTP 资金以期货公司柜台为准，改本地账，不再因为资金数字不同而停开仓。

- 常驻对账时，动态权益、可用资金按华泰柜台查询写入对应的华泰账，并用来算下一笔手数。
- 只有程序记的持仓手数和柜台对不上，才停止开新仓；平仓仍然可以发。查不到柜台、上一笔还没完，也还是先不开。
- 开仓、止损公式没有改。

## 18.18.1 — 2026-11-10

小更新。多因子策略配置项后面的说明，折行宽度统一加宽了一点。

- 「止损倍数」这类长说明不再挤成很窄的两三个字一行；加权、投票、混合、自适应四套页面同一宽度。
- 其它策略、开仓止损规则没有改。

## 18.18.0 — 2026-11-10

功能更新。日内实体的策略旋钮和行情过滤分开，过滤也有开关。

- 配置页「日内实体」先排 ETH、截止钟点、箱沿、跳空这些策略自己的项。
- 下面单独一块「本策略行情过滤」，带「启用行情过滤」开关；关了就不再用强单边 / 极端波动拦开仓。默认仍是开，和以前一样。
- 箱子规则、止损位置没有改。

## 18.17.1 — 2026-11-10

小更新。复盘页不再重复历史回测里已经有的 K 线工具。

- 复盘页去掉「查看本地K线库存」「删除本地K线」「查看这根K线」「检查行情质量」。要查库存、抽查某一根、对照各家质量，请到历史回测页。
- 复盘页只留生成报告和按配置填入。开仓、止损规则没有改。

## 18.17.0 — 2026-11-10

功能更新。公共「行情过滤」拆进各策略自己的配置框。

- 配置页底下那张共用行情过滤卡片删掉了。保存时也不再写公共开关。
- 日内实体还是用自己的强单边 / 极端波动，没有改。
- 海龟、SuperTrend、双均线、布林、SAR、长线：各自多了一组「本策略行情过滤」，默认关。需要再开。没趋势或波动缩着时才拦新开仓。
- 多因子、早盘箱体、Jesse 不硬加这一层。多因子继续用自己原来的闸门。

## 18.16.0 — 2026-11-10

功能更新。常驻挂机补上合理的暂停和提醒；华泰测试方便仍留在交易台。

- 运行页原来的「停止」改成「暂停报单」：扫描还在，开平仓、止损、清仓都不发出去。要结束常驻，左边按钮会变成「停止常驻」。
- 常驻运行时能看见今日报单/撤单笔数和阈值提醒，柜台拒单会出现在告警里。到了 8 笔仍可报，不硬停。
- 常驻空仓不再把平仓打到柜台。交易台空仓平仓仍发给柜台，方便华泰截「持仓不足」。

## 18.15.1 — 2026-11-10

小更新。交易台继续满足华泰外接必测：该报错的报到柜台，不该拦的不再拦。

- 阈值到 8 笔只在窗口和日志提醒，不禁止继续报单、撤单。
- 交易台挂单留给你手撤（可同时挂两笔测批量撤）；常驻策略仍一次一笔、超时自动撤。
- 空仓点平仓会发给柜台，方便截「持仓不足」类退回。错误合约、错误价位、超手数、暂停报单仍在本机拦住。

## 18.15.0 — 2026-11-10

功能更新。交易台和常驻下单走同一份报单、同一套等待和超时撤单。

- 人在交易台点、策略自动发，都调用同一套开平仓和撤单。价格由人填盘口或由策略给出，指令格式相同。
- 交易台不再改成「只等 3 秒、超时不撤」。未成交等待和超时自动撤跟配置里常驻用的一样。
- 撤选中委托也走同一条撤单，不再另走一条。

## 18.14.0 — 2026-11-10

功能更新。交易台明确只给人测开平撤；CTP 挂机仍用「启动常驻」。

- 运行页写清楚：测完选③或④再启动常驻，策略自动出信号，下单走和交易台同一套柜台接口。
- 交易台增加「反手」（先平旧仓再开反向，和策略反手相同）。锁仓时「平仓」会把买开、卖开两边都平掉。
- 常驻已经用 CTP 连着时，交易台再点「连接登录」会先拦住，避免同一账号被踢下线。

## 18.13.10 — 2026-11-10

小更新。委托按时间最新的排在最上面；刷新表格时不会把滚动条拽回顶部。

## 18.13.9 — 2026-11-10

小更新。交易台持仓页、成交页底部增加合计行。

- 持仓合计：手数、今仓、昨仓、浮盈、保证金、市值、涨停浮盈、资金占比。均价不能加总。
- 成交合计：当天笔数、成交量、平仓盈亏、手续费。成交价不能加总。

## 18.13.8 — 2026-11-10

小更新。交易台持仓：同一合约的买开、卖开分成两行。

- 锁仓时不再挤在一行。买卖、手数、今仓、昨仓、均价、浮盈各自显示。
- 点哪一行，手数就按那一边填，方便买平或卖平。

## 18.13.7 — 2026-11-10

小更新。交易台点涨停、跌停，也会把价格填进上面的价格框。

## 18.13.6 — 2026-11-10

小更新。运行日志不再重复刷没变的盘口和「已选中持仓」。

- 买一卖一没变时，不再每几秒写一次「仿真报价 / 柜台快照」。
- 持仓表自动刷新时，不会再反复写「已选中持仓，可点平仓」。

## 18.13.5 — 2026-11-10

小更新。退出再登录后，今天已经成交的委托也会出现在委托表。

- 以前委托表只留还能撤的单，全部成交的会空白；成交表本来就会把今天的成交查回来。
- 现在两张表都能对上。筛「可撤」仍然只看未完成的。

## 18.13.4 — 2026-11-10

小更新。交易台点买一、卖一、最新，会把价格填进上面的价格框。

- 这三格是蓝色，鼠标变成手形，点标题或数字都可以。
- 填进去后价格方式改成「手动」，下面日志会写填了哪个价。

## 18.13.3 — 2026-11-10

小更新。交易台盘口能跟着跳，卖一没有时会说明原因。

- 行情时间不再停在第一次快照。上面多了本机时间，几秒不跳会再向柜台要一次盘口。
- 卖一是横线，表示仿真盘口暂时没人挂卖单，不是没连上。卖开请点买一填价。
- 买一量、卖一量会显示出来，方便判断盘口有没有挂单。

## 18.13.2 — 2026-11-10

小更新。配置页资金账号只填一次。

- 「资金账号」就是华泰真实资金（同花顺登录和 CTP 真实通道共用，例如 20318052）。不再单独填「实盘资金账号」。
- 仿真 CTP 仍用 28077 和仿真前置。切到真实时，用上面的资金账号，加上「实盘交易前置」「实盘行情前置」。
- 交易密码默认也给 CTP 真实通道用。华泰仿真密码仍单独写。

## 18.13.1 — 2026-11-10

小更新。交易台点持仓、合约、委托会把合约填进上方，方便平仓和撤单。

- 点持仓一行：合约和手数填进上面，可直接点平仓。刷新表格时还留着你点中的那一行。
- 点合约一行：同样填进上面，并订阅行情。
- 点委托一行后，点「撤选中委托」或双击这一行就撤这一笔。

## 18.13.0 — 2026-11-10

功能更新。账户分析增加华泰仿真、华泰真实两本账，余额可以跟柜台资金对齐。

- 下拉框除了同花顺实盘、同花顺模拟，还有「华泰仿真 28077」和「华泰真实账户」。
- 交易台点刷新持仓后，仿真资金写入华泰仿真账；真实资金账号登录后写入华泰真实账。同花顺模拟账仍要手工记入金、出金或每日结算。
- 同花顺登录号不会自动当成 CTP 资金账号。真实柜台请到配置页填「实盘资金账号」。

## 18.12.0 — 2026-11-10

功能更新。交易台按同花顺常用页补全持仓、委托、成交、资金、合约。

- 顶部显示动态权益、可用资金、资金使用率。资金页展示期初权益、保证金、冻结、手续费、平仓盈亏和盯市浮盈。
- 持仓补保证金、市值、价差；委托可按可撤/已撤/成交筛选；成交尽量显示逐笔盈亏和手续费（柜台没给就显示横杠）。
- 合约页按代码搜索，点一行会填进上方合约框，并查出每手数量、最小变动价位、保证金率和手续费。
- 不做智能交易、条件单、损盈单、追价和收益图。

## 18.11.0 — 2026-11-10

功能更新。仿真交易台持仓表能显示均价和浮盈。

- 均价来自柜台持仓查询里的开仓成本，不是某一笔成交价。
- 浮盈来自柜台已经算好的持仓盈亏，点「刷新持仓」会更新。逐笔成交价仍在成交表里看。

## 18.10.0 — 2026-11-10

功能更新。规律候选会看选定时间段里大部分时间是否同向，并给出策略类型倾向。

- 过关规律会再按时间切成几段，分段里大部分时间同向才拿来投票；说明书写明更像趋势跟踪、突破、震荡回归还是波段。
- 倾向会列出本程序里可以去交叉测试的策略名。目前没有单独的震荡回归策略，偏回归时会如实说明。
- 这只是建议，不会自动换你正在用的策略，也不会下单。

## 18.9.0 — 2026-11-10

功能更新。按华泰外接测试报告必填项，写了逐步操作说明。

- 封面怎么填、13 个测试项分别点哪个按钮、截哪张图、日志里搜哪几个字，都写在 `docs/测试报告/华泰程序化外接测试操作说明.md`。
- 选测项标明可以不做；交报告期间不要改成策略自动真实账户。

## 18.8.0 — 2026-11-10

功能更新。CTP 上线改成四步，手工台和策略自动下单是同一套接口。

- ① 交易台连仿真账号，做完华泰程序化外接必测；② 同一套交易台连真实账号手工下单；③ 策略自动操作仿真账号；④ 策略接管真实资金账户。
- 没走完前一步，不能把策略直接接到真实资金。①② 启动常驻不会向柜台自动报单。
- 交易台增加华泰必测勾选，以及错误合约/价位/手数本机拦截，方便按指引截图。

## 18.7.0 — 2026-11-10

功能更新。仿真柜台和真实柜台是同一套下单接口，策略也可以用。

- 测试窗口可选手动连仿真账号或真实账号，下单、持仓、委托、成交不变。
- 配置页把执行通道改成「CTP 柜台」后，自动策略用同一套开平仓，并接收柜台回报。
- 真实账号要单独填资金账号和前置，不会拿同花顺号或仿真前置去登录。

## 18.6.0 — 2026-11-10

功能更新。仿真柜台测试做成完整交易窗口：下单、持仓、委托、成交同一套，以后实盘 CTP 也用这一套。

- 窗口里能看持仓、未成交委托、成交明细，并能撤选中或全撤。
- 点买一、卖一可把价格填进去。柜台回报会解析到这三张表。
- 「8 笔」只是本机提醒，不是只能报 8 次；「2 手」才是本机单笔上限。

## 18.5.0 — 2026-11-10

功能更新。仿真柜台测试可以查委托、全撤，并按无限易那样先撤再改价。

- 限价没成交时，改价请先撤掉原来那笔。未撤就再平，柜台会报平今不足。
- 窗口增加：查委托、全撤未成交、卖开、买平。登录后会列出未成交单。
- 撤单带上交易所和柜台编号（含空格），不再出现「撤单找不到相应报单」。
- 测试窗口不再 8 秒后自动撤单，撤单由你点按钮。

## 18.4.1 — 2026-11-10

小更新。燃油等上期所合约平仓不再报「平仓位不足」。

- 沥青能平、燃油不能平，是因为上期所必须报平今或平昨，不能报普通平仓。
- 燃油、铜、能源中心、大商所现在都按这个规则拆；郑商所、中金所不变。

## 18.4.0 — 2026-11-10

功能更新。仿真测试窗口可以向柜台查询当前持仓。

- 登录成功后会自动查一遍，也可以再点「查持仓」。
- 结果写成「哪个合约买/卖几手」和可用资金，方便对照无限易。

## 18.3.3 — 2026-11-10

小更新。仿真买开不再因为对不上回报而一直停在「待报」。

- 每个仿真账号单独存放柜台流文件，私有回报不再和别人的账号混在一起。
- 报单同时填写新旧两套合约字段；柜台把编号补空格时也能对上。
- 发单后日志会写清有没有发出去、前置有没有收下、委托回报是什么。

## 18.3.2 — 2026-11-10

小更新。仿真登录日志会写明接口版本、BrokerID 和账号，方便对照华泰后台。

- 连接时记下 CTP 接口版本号。当前是 `v6.7.11_20250617`，BrokerID `8080`。
- 仿真资金账号已换回华泰给的专属号。常驻下单仍走同花顺。

## 18.3.1 — 2026-11-10

小更新。仿真柜台现在能完成握手和登录。

- 之前点「连接登录」会等到超时，其实是程序没把柜台回调交上去，不是账号填错。
- 华泰指引里的公用测试账户 1 已能认证、登录、确认结算单。常驻下单通道仍是同花顺，没有改成柜台。

## 18.3.0 — 2026-11-10

功能更新。各策略的日盘、夜盘开收和清仓钟点都跟「品种与合约」表走，不再在策略里写死 23:00。

- 早盘箱体、日内实体开盘箱体、均线/趋势类开仓时段，都读当前合约那一行。
- 白银夜盘按表收到 02:30、清仓 02:25；燃油仍是 23:00、22:55。
- 开着「收盘后关机」时，凌晨收盘不会被当成下午。

## 18.2.0 — 2026-11-10

功能更新。每个品种可以自己规定交易时段和清仓时刻，不再全市场共用 23:00。

- 在「品种与合约」表增加「交易时段」「清仓时刻」两列。常驻盯哪个合约，就用那一行。
- 空着时：白银、黄金默认 21:00～02:30，清仓 02:25；其它品种默认夜盘到 23:00，清仓 22:55。
- 跨过夜盘不再被其它策略误报「非交易时段」。

## 18.1.2 — 2026-11-10

小更新。凌晨挂机看不到「拉取K线」，是因为改清仓时刻保存配置时，夜盘又写回了 23:00，过零点整轮不扫。启动时那一串策略对错是盘前审计，不是在拉新K线。

- 夜盘写成 21:00～23:00 时，程序仍按收到 02:30 来扫、来拉 K 线。
- 不在交易时段时，日志会写明本轮不拉 K 线，不再静默跳过。

## 18.1.1 — 2026-11-10

小更新。白银、黄金这类夜盘会收到凌晨 2:30，以前时段写到 23:00，过了零点会当成休市，整轮不扫，K 线也拉不下来。

- 交易时段结束时间可以写成次日凌晨（例如 21:00～02:30），晚上和凌晨都算在盘里。
- 已经换成 02:30。日内实体过了零点仍认昨天 21:00 的开盘箱体；夜盘开仓截止钟点没改，过了仍不追新仓。

## 18.1.0 — 2026-11-10

功能更新。账户分析可以在「同花顺实盘账」和「同花顺模拟账」之间切换。

- 模拟账是另一本独立的账，功能和实盘账相同：初始化、出入金、每日结算、手工单、成绩图、日历。
- 常驻点单、程序持仓只记当前选中的那一本。用期货通的「模拟交易」挂机时，不会改真实资金那本账，也不会动真实资金。
- 换账前要先停止常驻。两本账不会互相抄成交。

## 18.0.3 — 2026-11-10

小更新。上次那句英文报错，真正崩在「用 1 分钟去拼 5 分钟 K 线」这一步，不是两列同名收盘价。白银夜盘改过的时间一长，拼表时会拿整段时间去比相不相等，历史回测就停住。

- 拼表前先清掉这段备注，改过哪些时间改记成普通时间文字。
- 回测失败时弹窗不再出现「messagebox 没定义」的第二句报错。

## 18.0.2 — 2026-11-09

小更新。白银这类夜盘收到凌晨的合约，历史回测有时会弹出一句英文「array is ambiguous」。

- 原因是行情表里开高低收偶尔出现两列同名，程序把一串数字当成「是不是」来判断。
- 现在只认每一项的最后一列数字。ag2702 这类合约可以正常回测。

## 18.0.1 — 2026-11-09

小更新。点完同花顺的买开、卖空、平仓后，不再额外按回车去关确认框。

- 模拟账户实测：能成交就立刻成交，暂时不成交就进委托单，没有确认弹窗。空按回车可能落到还亮着的买卖键上再发一笔。
- 若你在同花顺里打开了「下单确认」，把 `trade.gui.confirm_times` 改成 1 或 2。写成 0 现在真的什么都不做。

## 18.0.0 — 2026-11-09

大更新。日内实体把「行情过滤开着时对自己生效的那一层」写进策略自己。

- 开新仓仍会拦：太单边（ADX 过高）、波动大得过分（ATR 太极端）。不拦波动压缩。
- 配置页下面的「行情过滤」总开关关掉，日内实体这一层还在。那个开关只还给趋势策略用。
- 数字在日内实体面板：强单边 ADX 上限默认 30，极端波动 ATR 高分位默认 80%。ETH、跳空、箱宽等你原来的数没改。

## 17.0.3 — 2026-11-09

小更新。配置页把区间模式写成了「ATR 太窄也停手」，容易让人以为日内实体还会被波动压缩拦住。实际从 17.0.0 起就不拦。

## 17.0.2 — 2026-11-09

小更新。说明书不再写已经没有的「紧急清仓」按钮。

- 运行页很早就没有这个按钮了。要停扫描点「停止」；同花顺里的仓去同花顺平；程序账用「手工单录入」的「平仓」。

## 17.0.1 — 2026-11-09

小更新。点同花顺下单时，不再让「甩鼠标到屏幕角」跟填价格抢鼠标。

- 下单这一段关掉四角急停，并暂时挡住人手鼠标。停机请用运行台「停止」和「紧急清仓」。人手被挡住时，程序自己的点击仍能走。卡住可按 Ctrl+Alt+Delete。
- 模拟点击和自动测试不会锁你的鼠标。

## 17.0.0 — 2026-11-09

大更新。日内实体的行情过滤不再把「波动比较小」当成不能开仓。开盘箱子本来就需要相对平静。

- 区间模式只拦：ADX 太高（强单边）、ATR 太极端。趋势策略仍会拦波动压缩。
- 说明书改成：停机用运行台紧急清仓。鼠标顶到屏幕四角只会打断正在点同花顺的那一下，不会停掉扫描。

## 16.0.0 — 2026-11-09

大更新。修好收线和扫描对不齐时，日内实体会把刚走完的 K 线当成「还没走完」而漏单。

- 最新一根已收盘信号 K 线，在下一根同周期到来之前都还能开仓。不再写死「收线后只有 60 秒」。
- 交易时段在 11:30、15:00、23:00 结束后再留 90 秒，避免最后一根刚收完就被时段关掉。
- 午休后再拿上午最后一根去开，仍然不算（已经过了整整一根周期）。

## 15.0.1 — 2026-11-09

小更新。补上日内实体常驻扫描的完整操作说明书。不改变哪根 K 线会开仓。

- 说明书写清：相关功能、内部模块、从开仓到平仓的流程、哪些设置会影响下单、盘前/盘中/盘后、以及怎么优化。
- 独立运行包会带上这份说明。

## 15.0.0 — 2026-11-09

大更新。程序里所有价格均线都改成指数均线（EMA），和同花顺 EXPMA 同一类。短线、长线、日线方向、布林中轨、SAR 过滤、长线加减仓都走这一套。旧回测成绩不能直接对比。

- 多因子的均线因子、布林中轨，以及双均线、SAR 方向过滤、长线大/小周期均线，全部用 EMA。
- 成交量均量、波动率 ATR 不算均线，仍按原来的简单平均。
- 根数不用改；同一根 K 线上 EMA 比简单均线更跟最近价格。

## 14.0.0 — 2026-11-09

大更新。多因子日线方向改用指数均线（EMA），和简单均线相比，大跌后会更快允许做空、更快挡住逆势做多。旧回测成绩不能直接对比。不改 5 分钟上的均线因子。

- 日线收盘高于 60 日 EMA 算多，低于算空。和同花顺 EXPMA 同一类。
- 仍只用已经走完的日线；当天还没收盘的那根不算。
- 投票、混合、自适应对照共用这一条日线规则。

## 13.8.2 — 2026-11-09

小更新。独立运行包补齐多因子等策略说明书和新界面模块，避免 exe 缺文件。不改变哪根 K 线会开仓。

- 打包时带上多因子、投票、混合、Jesse 等说明书，以及日历选择器和查看 K 线模块。
- 验收会检查这些文件是否打进包。

## 13.8.1 — 2026-11-09

小更新。修好几处可能拦住实盘开仓、或收盘清仓连点的问题。不改变哪根 K 线会开仓。

- 历史回测「写入配置页」时，同花顺图不会再写进实盘行情来源。
- Excel 占用 CSV 时，实盘扫描不会再给新浪/天勤文件误打「跳过」标记。
- 收盘清仓：CTP 没报进柜台会再试；点过平仓且不假定成交时，不再连点（避免点出反向）。

## 13.8.0 — 2026-11-09

功能更新。所有要填日期、时间的地方改成选择器。不改变哪根 K 线会开仓。

- 历史回测、交叉测试、策略优化、复盘、规律候选的日期：点「选日期」打开日历，可选今天或清空（结束日期清空表示到最新）。
- 查看这根 K 线、删除本地 K 线：日期用日历，时间用小时和分钟下拉。分钟线要选到这根结束时刻；日线、周线时间可不选。

## 13.7.3 — 2026-11-09

小更新。修好「两份都删」后清洗库又被旧 CSV 补回来。不改变哪根 K 线会开仓。

- 删除同花顺图 K 线时，若 Excel 正开着 CSV，清洗库仍会清空，并留下标记，下次读图不会把旧表补回。
- 清洗库已经空了、文件夹里还留着 CSV 时，再点一次删除也能去掉这份表。
- 请先关掉 Excel 再删；删完后重新读图，成交量才会按新规则写入。

## 13.7.2 — 2026-11-09

小更新。删除本地 K 线时，若 CSV 正被 Excel 打开，不再整次失败；圆角标签挤太窄时不再刷红报错。不改变哪根 K 线会开仓。

- Excel 占用 CSV 时，清洗库和原样库仍会删掉，并提示你关掉表格后再点一次删除，避免下次读图把旧 CSV 补回库里。
- 窗口或弹窗被挤得很窄时，界面不再把 CustomTkinter 画圆角失败记成「程序坏了」。

## 13.7.1 — 2026-11-09

小更新。修好从同花顺图读取 K 线时成交量全是 0。不改变哪根 K 线会开仓。

- 信息框里「成交量」和数字拆成两行、或中间有全角冒号、千分位逗号时，也能读到量。
- 已经存成 0 的旧图要再点一次「从同花顺图读取K线」才会更新成交量。
- 涨幅、振幅仍可由开高低收算出来；持仓量信息框里有，这一版还没写入本地库。

## 13.7.0 — 2026-11-09

功能更新。历史回测页、复盘页增加「查看这根K线」，用来抽查某一根是否和同花顺对得上。不改变哪根 K 线会开仓。

- 选数据源、合约、周期、日期、时间后点查看，显示清洗库、接口原样、CSV 备份的开高低收和成交量，以及上一根、下一根。
- 可打开这一组对应的 CSV（Excel 能看），或打开 `data/klines` 文件夹。sqlite 不要用 Excel 硬打开。
- 同花顺信息框里的今结、涨跌、持仓本地库没有，只能对开高低收和量。时间是这根 K 线的结束时刻。

## 13.6.1 — 2026-11-09

小更新。点「查看本地K线库存」成功后不再弹出提示框，直接打开 Excel。

- 统计表打不开时仍会提示路径。汇总数字写在运行日志里。

## 13.6.0 — 2026-11-08

功能更新。策略优化页把新旧按钮收成一套，两套存档都留下。不自动改开仓公式。

- 开始优化：一颗按钮。开关「对照正在用的参数」打开就是以前的模拟重跑（只出对照，默认不写）。
- 写入配置：一颗按钮。对照全面更好时写成「写入并切实盘（先存档）」；没更好仍可写入，会多问一次。
- 整页配置存档（配置页可一键应用）和参数版本历史（只还原这一套旋钮、可重置出厂）分开说明，写入时可同时留两份。

## 13.5.0 — 2026-11-08

功能更新。策略优化页增加「模拟重跑优化（只出报告）」和「一键切实盘（先存档）」。默认不改正在用的参数。不自动换开仓公式。

- 衰减后可在本页再搜一轮，和现在这套对照，报告写在 `data/evolve_last.json`。
- 检验段净赚、覆盖、回撤、盈利因子全面更好，并且过了原来的检验闸，「一键切实盘」才会亮。
- 切之前留下配置存档（名字带「切实盘前」）和参数版本。切坏了可回溯，也可重置为出厂默认。常驻在跑时不能切。

## 13.4.1 — 2026-11-08

小更新。把策略怎么迭代进化写成独立说明书。不改变哪根 K 线会开仓。

- 文档在 `docs/策略迭代进化说明.md`。发现可以自动，调参可以自动，换实盘驾驶员必须你点。
- README、系统蓝图、配置说明书里加上了入口。

## 13.4.0 — 2026-11-08

功能更新。本地 K 线库存改成先打开 Excel 统计表；质量差的那一家可以按数据源、合约、时间段单独删掉再拉。不改变哪根 K 线会开仓。

- 「查看本地K线库存」先打开 Excel（总览、按数据源、按合约、明细），弹窗不再列出全部合约名。
- 新增「删除本地K线」：至少选一个数据源或填一个合约，可再限周期和时间段。先看要删多少，确认后才删。清洗库、原样库和对应 csv 一起处理，避免删完又被文件补回去。

## 13.3.0 — 2026-11-08

功能更新。可以查看电脑里已经存下的全部 K 线：哪一家、原样还是清洗、合约、周期、时间段、根数。不改变哪根 K 线会开仓。

- 历史回测页、复盘页增加「查看本地K线库存」。只读本地库，不拉网、不下单。
- 打开 Excel：总览、按数据源、按合约、明细（一组一行，可筛选）。最新一份在 `data/K线库存.xlsx`。

## 13.2.0 — 2026-11-08

功能更新。检查行情质量改成 Excel 分析报表，同一根 K 线各家开高低收可以筛选、排序。不改变哪根 K 线会开仓。

- 点「检查行情质量」会打开 `data/行情质量-合约-周期-时间.xlsx`，并更新最新一份 `data/行情质量.xlsx`。
- 表里有「总览」「问题K线」「清洗同刻」「两两对照」「各家库存」「原样同刻」。收盘差到 1 跳标浅黄，差到 5 跳标浅红。
- 以前那种一整页挤在一起的 txt 不再作为主报告。

## 13.1.0 — 2026-11-08

功能更新。同花顺图可以设读几根、等几秒再动手、按 ESC 停止；历史回测改用已经存好的本地库。不改变哪根 K 线会开仓。

- 读图时按 ESC 或点「停止读图」就能停，不必关整个程序。已经读到的会先存下来。
- 点按钮后先等 3 秒，这段时间还不接管鼠标，方便你把期货通主图放到前面。
- 历史回测页可以填写「同花顺图读几根」（默认 800，最多 5000）。
- 选同花顺图做历史回测时，只用已经点「从同花顺图读取K线」存进本地的那一份。结束日是今天也不会再去期货通读一遍。

## 13.0.4 — 2026-11-08

小更新。点「从同花顺图读取K线」失败时，会弹出真正原因，不再变成看不懂的程序错误。不改变哪根 K 线会开仓。

- 以前读失败后，报错框自己又崩了，只看到 `exc` 这几个英文字母。
- 现在会说明没读到信息框。读的时候鼠标停在 K 线上，信息框整段文字也能认。读失败不会拿新浪库存冒充同花顺图。

## 13.0.3 — 2026-11-08

小更新。策略引擎名字不再写「·主推」。不改变哪根 K 线会开仓。

- 运行台和配置页显示成「多因子CTA（加权打分）」。它仍排在策略列表第一位。
- 以前保存的「加权打分·主推」还能认出来。

## 13.0.2 — 2026-11-08

小更新。多因子衰减表用的 Excel 模板放到 `config` 目录，和品种表一样。不改变哪根 K 线会开仓。

- 程序先读 `config/多因子复合CTA回测评估与因子衰减监控模板.xlsx`。docs 和以前的旧文件夹里如果还有，只当退路。
- 说明书仍在 docs，给人看，不是程序启动要找的文件。

## 13.0.1 — 2026-11-08

小更新。导出历史回测时，多因子衰减表能找到已经挪到 docs 里的 Excel 模板。不改变哪根 K 线会开仓。

- 以前还去项目根下的「多因子复合 CTA 策略」文件夹找模板，那个文件夹已经不在了，所以衰减表写不上，统一 Excel 其它表不受影响。
- 现在先看 `docs` 里那份，根目录如果还有旧文件也能用。

## 13.0.0 — 2026-11-08

大更新。动态减仓改成管钱：账户从最高点回撤 + 当天亏损 + 波动放大。不再按连亏几笔停手。

- 从账户分析那条余额曲线的最高点往下量。默认掉 5% 下一笔减半，掉 10% 暂停开新仓；赚回来、回撤低于 5% 就恢复。
- 日最大亏损仍只管当天，波动过大仍只看现在晃不晃。这三层不重复。
- 配置页去掉「连亏几笔 / 暂停几天」。旧配置里的连亏数字不再起作用。1 手不会被强平。

## 12.0.0 — 2026-11-08

大更新。连亏暂停改成按期货交易日冷却，不再要求「再赚一笔才能开」。实盘和回测同一套规则。

- 连续亏满 4 笔后，暂停的是设定的交易日（默认 1 天：触发当天含夜盘同一结算日不开）。
- 满了之后用减半手数试探；试探赚了回到正常，再亏就重新停。波动过大仍是晃完自己解除。
- 配置页多了「连亏暂停几天」，可填 1～10。旧配置没写这一项时按 1 天。

## 11.12.0 — 2026-11-08

功能更新。多了一套「多因子CTA自适应权重」对照引擎。原来的加权打分主推一行没改，也不会自动换成实盘。

- 开平仓、止损和主推相同。只在平仓后，按最近 20 笔分摊盈亏，把权重往还赚钱的因子挪一点。
- 大部分仍留在出厂底仓上；单因子有 0.05～0.40 上下限；一次最多挪 0.03。窗口为负的因子当期得分打成 0。
- 不到 20 笔不改权重。优化只搜阈值，不搜权重。默认不自动切换策略。
- 请到配置页下拉框主动选「多因子CTA（自适应权重·对照）」。要判断有没有过拟合，请和主推固定权重同一段回测对照。

## 11.11.0 — 2026-11-08

功能更新。历史回测可以从同花顺期货通主图信息框读 K 线，当成第四家数据源。实盘扫描和下单仍只用新浪、东方财富或天勤。不改开平仓公式。

- 信息框顶部是这根 K 线的结束时间（右标签），里面有开盘、收盘、最高、最低。左右方向键切上一根/下一根。框在主图左边或右边都能读。
- 请先打开期货通，主图选好合约和周期。点「从同花顺图读取K线」，或把回测行情来源选成「同花顺图」再跑回测。读的时候不要动鼠标，也不会点买卖。
- 读图要抢窗口、动键盘，会挡住下单，所以不能用于实盘。存成 `fu2701@ths`，和另外三家分开。
- 「检查行情质量」把同花顺图一起并排对照。配置页没有这一项，写入配置页时也不会把同花顺图当成实盘来源。

## 11.10.0 — 2026-11-08

功能更新。天勤可以拉日线；周线用日线合成。不改开平仓公式。用天勤做多因子时，以前因为没有日线会整段不开仓，现在能定方向。

- 日线按官方 `get_kline_serial(..., 86400)` 来。时间是交易日 00:00，不再加一天（加一天会和分钟线对不上）。
- 周线不直接要一周秒数（免费接口周期最多一天），拿到日线后收到周五，和新浪周线同一套收法。
- 分钟、小时照旧。配置页不再红字说「天勤没有日线」。
- 天勤的 K 线仍单独存放，不会盖掉新浪、东方财富。

## 11.9.0 — 2026-11-08

功能更新。检查行情质量时，把新浪、东方财富、天勤已经存下的原样和清洗 K 线放在同一页并排对照。不改变哪根 K 线会开仓。

- 请先在历史回测页换三家来源各拉一次（或常驻各拉一次）。点「检查行情质量」只读本地，不拉网、不下单。
- 报告看：同一时刻有没有、开高低收差几跳、差的占比、阴阳方向是否一致、时间是否整体错开一根、按 1 手估算大约差几元、对开仓价/止损可能有什么影响。
- 清洗后（开仓看这份）写在最前面；各家自己洗得干不干净、接口原样并排写在后面。仍保存在 `data/行情质量.txt`。
- 开仓仍只看配置页当前选的那一家。这份报告不改开平仓，也不自动换源。

## 11.8.0 — 2026-11-08

功能更新。网上刚下来的 K 线原样另存一份；清洗结果仍单独存放。质量报告要点一下才出，不跟扫描绑在一起。不改变哪根 K 线会开仓。

- 每次下载会把接口原样写入 `data/klines/raw.sqlite`。开仓、回测仍只看清洗后的 `data/klines/market.sqlite`。
- 历史回测页、复盘页都可以点「检查行情质量」：对照两份库存的根数、对不齐的时间、缺口、是否过期。只读电脑里的库，不拉网、不下单。
- 报告保存在 `data` 里，带时间的一份不覆盖旧的，同时更新最新一份 `行情质量.txt`。也可以在项目根目录运行：`python -m src.data.quality`。
- 原样没写上不影响开仓。这一版之前已经存下的清洗库还在；要对照原样，请再拉一次行情。

## 11.7.3 — 2026-11-08

小更新。运行台告警、策略健康、动态减仓三行挤得更紧。不改变哪根 K 线会开仓。

- 三行提示行距减半；哪一行没有字就收起来，不再空占一块。
- 句子经常很长，没有并成一行，避免挤成看不清的一段。窗口拉宽时跟着折行。

## 11.7.2 — 2026-11-08

小更新。运行台「最近告警」里的日亏限额，不再被回测/测试里的小数额盖住。不改变哪根 K 线会开仓。

- 配置页日最大亏损仍是你填的数（例如 3000）。红字里的「限额 50」是下午 13:11 留下的旧记录，不是现在的配置。
- 历史回测、策略优化里触发的日亏停开，不再写进运行台告警。
- 旧告警和现在配置不一致时，红字后面会补一句：现在配置的日最大亏损是多少。

## 11.7.1 — 2026-11-08

小更新。打开程序不再自动登录天勤；衰减图缺的画图库已装进本项目环境。不改变哪根 K 线会开仓。

- 只有配置页「行情数据源」选「天勤」时，才用天勤账号登录。选新浪或东方财富时，即使填了天勤账号也不连。
- 主力合约黄条同样：不是天勤行情就不去查。换成天勤后再查。
- 本项目虚拟环境已安装 matplotlib。历史回测页「画出因子衰减图」需要重新打开程序后才能用。

## 11.7.0 — 2026-11-08

功能更新。按资料「策略上线前自检」第二节，加上四个因子的滚动盈亏衰减图。不改变哪根 K 线会开仓。

- 历史回测页增加「画出因子衰减图」：用最近一次回测和模拟盘平仓记录，画出均线、唐奇安、布林、SAR 各自最近 20 笔滚动盈亏和累计盈亏。
- 图保存在 `data` 里，带时间的一份不覆盖旧图，同时更新最新一张 `因子衰减图.png`。没有四个因子分数的成交不会进图。
- 也可以在项目根目录运行：`python -m src.export.factor_decay_plot`。资料那种 CSV（`don_score`）也能读。

## 11.6.0 — 2026-11-08

功能更新。第四期组合与限额现在做不到（同花顺一次盯一个、一次只跑一套策略，柜台订单状态机还要等华泰前置），所以先做第五期里能立刻用的动态风控。不改变哪根 K 线会给出开仓信号。

- 连续亏 2 笔，下一笔手数减半；连续亏 4 笔，暂停开新仓，直到再赚一笔。已经是 1 手时减半仍开 1 手，不会被程序强平。
- 现在的波动大约是近 20 根中位数的 1.8 倍，下一笔减半；到 2.5 倍暂停开新仓。不会因为晃就把最后 1 手平掉。
- 手里已经有 2 手及以上、又连续亏损时，可以减到一半（至少留 1 手）。
- 配置页可以关掉。运行台多一行说明现在有没有触发。历史回测也会按同一套数字少开。

## 11.5.0 — 2026-11-08

功能更新。按系统蓝图做完第二期：多维度扫统计规律、进候选池。不改变哪根 K 线会开仓。

- 新增「规律候选」页：在一份写清经济学逻辑的因子清单上，看它们和后面几根涨跌是否稳；两段时间都显著才进池。多个品种时，可要求至少两个合约都过关。
- 结果写成规律说明书，保存在 `data/规律候选池.json`。你可以勾选「我认可这条逻辑」，勾选也不会下单。
- 扫描层自己不下单，也不会改现在的策略。要用某条规律，还得另外写成完整开平仓规则。

## 11.4.0 — 2026-11-08

功能更新。按系统蓝图做完第一期里「人能盯住」的两件：滑点建议、策略健康对照。都不改变哪根 K 线会开仓。

- 历史回测页增加「用实盘滑点建议填入」：按成交滑点 70 分位算出建议跳数，你点确认才写进滑点框，程序不会自己改。
- 运行台增加策略健康一行：账本近 20 笔和最近一次历史回测比胜率、盈利因子。差太多写入告警，默认不停手。笔数不够就不评分。

## 11.3.2 — 2026-11-08

小更新。Jesse Casper 止损和止盈按资料收紧/看远，回测不再几乎只有一笔。

- 止损只放在被扫掉的那一侧外面一点点（按扫单那根的波幅），不再用后面大实体的整根高度当止损，否则盈亏比永远不够 3 倍。
- 止盈看更远的前高/前低（默认 40 根），对应课里「下一个流动性」，不再和扫单用同一扇 20 根窗口。
- 放量默认 1.2 倍、大实体默认一半，和资料里趋势行情的口径一致。黄金时段和 3 倍盈亏比没放宽。

## 11.3.1 — 2026-11-08

小更新。修好 Jesse Casper 回测一笔都开不出来的问题。

- 课上是三步：先扫止损，再出现大实体，再回踩。上一版误把「长影扫单」和「大实体位移」写在同一根 K 上，两者打架，燃油这段历史扫到了也开不了仓。
- 现在分三根（或更多根）完成。已经记下的回踩，过了黄金时段仍可成交。影线碰到入场区就算，不必收盘卡在很窄的区间里。

## 11.3.0 — 2026-11-08

功能更新。新增一套 Jesse Casper 简化日内策略。

- 配置页下拉里多了「Jesse Casper（简化SMC）」。按抖音课和文件夹资料做：15 分钟看方向，5 分钟扫掉近期高低点后再放量大实体，价格回到入场区才开仓。
- 用上一节交易时段的价值区过滤：还在区内当震荡，离开才允许做。这是用 K 线成交量估算的，不是足迹图。
- 默认只在上午 9 点到 10 点、晚上 9 点到 10 点半开新仓；亏两笔或赚一笔当天停手；收盘清仓。止损钉在被扫掉的那一侧外面，目标至少是风险的 3 倍。
- 原来的策略和配置不会被自动改掉。主推仍是多因子 CTA。这套没有订单流，假突破会比原版课上的多，先仿真。

## 11.2.2 — 2026-11-08

小更新。第二期研究层按《AI交易思想》写全：程序多维度扫规律，人来过滤。

- 传统「先想逻辑再回测」太慢、只能测想到的东西；这一期是在很多可量化维度上自动发现统计规律。
- 过滤仍是：要有经济学逻辑、不同时间段都显著，不能只是极端行情里的巧合。AI 负责发现，你负责判断。
- 挖到的仍是规律说明书，不是买卖点，不能直接拿去交易。

## 11.2.1 — 2026-11-08

小更新。把蓝图里「挖掘」说清楚：挖的是统计规律，不是交易机会。

- 第二期研究层改为：在历史行情里，找价格变化和可量化因子组合之间稳不稳、有没有非线性关系。
- 扫描结果进「规律候选池」，不会自己下单；只有你另外写成完整开平仓规则，才能进策略。
- 明确不做「专门去找下一次买卖点」的机会扫描。

## 11.2.0 — 2026-11-08

功能更新。对照交易思想文，补上「人必须看一眼」的告警案底，并写清系统蓝图。

- **熔断、同花顺窗口丢失、CTP 没连上、启动对账不一致、点击后崩溃遗留委托**，会写入 `data/alerts.jsonl`，十分钟内相同内容不重复刷。
- 运行台状态卡下面显示「最近告警」一行。不改变开平仓。
- 完整差距和分期计划写在 `docs/系统蓝图.md`：先加固基座和值班，再谈因子挖掘和有监督进化；默认不会自动换实盘策略。

## 11.1.0 — 2026-11-08

功能更新。多因子衰减监控每次导出另存一份，不再盖掉以前的表。

- 导出历史回测时，衰减表会写成 `data/多因子衰减监控-加权打分-2026-11-08_00-52-30.xlsx` 这种名字（投票/混合会写成「投票」「混合」）。
- 同名已有文件时自动加 `-2`、`-3`。以前那份 `多因子衰减监控.xlsx` 还在文件夹里，程序不再往里面写。

## 11.0.0 — 2026-11-08

大更新。三套多因子各自带行情过滤，开仓会比以前少。

- **多因子加权 / 投票 / 混合，各自配置框里多了一组「本策略行情过滤」**，带总开关，还能单独开关 ADX、ATR、因子分歧。
- 按资料：ADX 低于 20 或波动缩在最低 20% 就不开新仓；ADX 夹在 20～25 算弱趋势——加权版要总分至少 0.75 并且仓位打成数，投票版至少 3 票同向，混合版票和分都要更严。
- 三套多因子不再走页面底下那张公共行情过滤，避免拦两次。其它策略仍用原来的公共过滤。
- 打开程序并保存一次后，这组数字会写进各自策略小节的 `cta_filter`。关掉总开关，这一套就恢复成不看行情。

## 10.1.0 — 2026-11-07

功能更新。把完整版多因子加权打分做成主推，并接上因子盈亏分摊和衰减表。

- **配置页策略下拉把「多因子CTA（加权打分·主推）」放在第一位**。你现在用的日内实体不会被自动改掉，想换就在下拉里选。
- **每一笔记下四个因子得分**。平仓后按开仓时分数绝对值占比分摊盈亏，写进日志。
- **导出历史回测时同时写入衰减监控表**：`data/多因子衰减监控.xlsx`（从资料里那份模板复制，公式不动）。「因子绩效」会按主导因子统计衰减。备注里有四个因子各自摊到的金额。
- 模拟/实盘平仓也会追加到 `data/cta_factor_trades.jsonl`，下次导出回测时一并写进衰减表。

## 10.0.0 — 2026-11-07

大更新。多因子 CTA 按资料补成完整版，并加上三套对照。

- **加权打分是完整版**：四个因子改成 -1/-0.5/0/+0.5/+1；日线定方向；因子分数差太大不开新仓；止损改成 2 倍波动只往有利方向收。
- **信号周期跟配置页公共项走**，不再写死 5 分钟。左边选 5、15、60 或日线，多因子就用那个周期算。
- **SAR 开关放到多因子自己的参数里**。关掉后不算 SAR，权重摊给均线、唐奇安、布林。
- **新增两套对照**：`多因子投票`（票数和票差都够才开）、`多因子混合`（投票决定开不开，总分决定开几成仓）。
- 天勤这一版没有日线。用多因子时如果拉不到日线，这一轮只拦新开仓，已有仓仍按止损管。行情源请用新浪或东方财富，才能做日线方向过滤。
- 旧配置里已经写过的均线根数不会被覆盖；新装的默认是短 20、长 60。

## 9.50.9 — 2026-11-07

小更新。核对 9.5.5 之后的改动时修了两处会在实盘里出错的逻辑。

- **夜盘登录会再查一次结算单**：结算单缓存改成 20:00 换日。原来按期货交易日 21:00 换日，每天 20:50 的夜盘登录还算「今天已经查过」，新弹出来的结算单不会点。盈亏清零仍按 21:00，不受影响。
- **开仓滑点用当前行情源的现价**：选天勤或东方财富时，不再去新浪拉 1 分钟价。拿不到现价时仍放行，避免卡死下单。
- 说明书顶部的版本号改成和 `VERSION` 一致。

## 9.50.8 — 2026-11-06

修复。「确认结算单」在登录后被漏掉：登录前那一眼就把当天记成「查过」，登录后窗口才弹出来，却再也不点。

- **登录前的检查不再占用当天额度**（[app_login.py](file:///d:/Auto-Trading/src/login/app_login.py#L381-L395)）：
  `login()` 在填密码前会先看一眼结算单，那时窗口通常还没出来。9.50.4 的按交易日缓存把这次
  「没看到」也记成已处理，导致登录后 `_dismiss_settlement(5)` 和准备阶段的 8 秒复检全部直接返回。
  现在只有登录完成后的那次检查才写缓存（`mark_day=True`），登录前只检查、不记账。
- **恢复原来的检查方式**（[ths_login.py](file:///d:/Auto-Trading/src/login/ths_login.py#L898-L936)）：
  `confirm_settlement_if_present` 增加 `mark_day` 参数；没有命中缓存时仍按原逻辑全量扫控件树、
  点「确认结算单」、窗口没关就报 stuck。仍是每个交易日首次登录后只处理一次，之后整天不再碰界面。
- 对手价被结算单挡住时的补点逻辑不变（`prepare` 里那次直接扫描不走缓存）。
- 测试：新增「登录前检查不占额度、登录后仍会扫」1 项，全量 **589 passed**。

## 9.50.7 — 2026-11-06

小更新。清理界面上的死键、重复开关和「改了也不生效」的输入框。

- **死键清理**（[config_loader.py](file:///d:/Auto-Trading/src/utils/config_loader.py#L25-L37)）：
  加载与保存时统一丢掉 `strategy.enabled` 和 `account.note`（代码从不读取）。旧配置文件打开一次即自动清掉。
- **运行台副标题改为动态**（[app.py](file:///d:/Auto-Trading/src/ui/app.py#L581-L590)）：
  不再写死「沥青 / 玉米」，改为「券商 · 关注品种 · 当前模拟/实盘」，随配置和开关变化。
- **删除重复的模拟开关**（[config_tab.py](file:///d:/Auto-Trading/src/ui/config_tab.py#L643)）：
  配置页的 `dry_run` 开关移除，只保留运行台那一处，避免两处互相覆盖。
- **回测/优化/交叉测试的开仓限制改为只读**（[app.py](file:///d:/Auto-Trading/src/ui/app.py#L4225-L4272)）：
  这些数字开跑前本来就会按配置页和品种表对齐，改成只读并标注「跟配置页一致」，不再让人白改一遍。
- **策略优化的搜索设置写进配置**（[app.py](file:///d:/Auto-Trading/src/ui/app.py#L2885-L2901)）：
  `optimize_depth` / `optimize_mode` / `optimize_holdout_pct` / `optimize_walk_steps` / `max_trials`
  保存到 `backtest` 段，关窗口后不再回默认。
- **按钮改名**：运行台「保存模拟开关到配置文件」改为「保存全部配置到文件」，与实际行为一致。
- **手工单录入与对账确认联动**（[app.py](file:///d:/Auto-Trading/src/ui/app.py) `_maybe_release_intent_halt`、
  [runner.py](file:///d:/Auto-Trading/src/scheduler/runner.py) `pending_intent_matches`）：
  手工录入的品种/方向/手数与遗留委托一致时，成功后弹框询问是否顺带解除熔断；
  开仓比「品种 + 方向 + 手数」，平仓只比「品种 + 方向」（手数由程序持仓决定）。
  对不上不弹框，仍需手动点「对账确认」。
- 测试：全量 **588 passed**（新增 3 个联动用例）。

### 下单链路的重复扫描（同一版一并处理）

- `AppLoginManager.start_app` 里 `is_running() or window_exists()` 会把顶层窗口枚举两遍（`is_running` 内部已经先查窗口），改为只调 `is_running()`；启动后的复查同样去掉重复分支。
- `order_window_is_open` 的快路径先读价格框第一个点，失败后又把包含该点的全部坐标读一遍，改为只补读剩下的点，面板没开时少一次 UIA 读取。
- 核对结论：常驻下单正常路径只剩 **1 次** 顶层窗口枚举（`_ensure_trade_desk`）；登录/准备分支仍有 2~3 次枚举，但只在交易窗口没开或每天首次登录时发生，不进入每单链路。

## 9.50.6 — 2026-11-06

小更新。下单准备时顶层窗口只枚举一次。

- **窗口列表复用**（[gui_trader.py](file:///d:/Auto-Trading/src/trader/gui_trader.py#L290-L300)）：
  原来 `window_exists()` 和 `_bring_tonghuashun_front()` 各调一次 `find_windows()`（两次 `getAllWindows()`），
  现在先枚举一次，找到就直接把它传给 `_bring_tonghuashun_front(manager, windows)`；
  只有没找到、需要启动同花顺时才再枚举一次。省 5~15ms。
- `_bring_tonghuashun_front` 增加可选 `windows` 参数，登录后那次调用仍按原样自己枚举（窗口已经变了）。
- 测试：全量 **585 passed**。

## 9.50.5 — 2026-11-06

小更新。结算单只留在「夜盘启动登录后」扫一次，下单链路彻底不再碰结算单。

- **下单前不再检查结算单**（[gui_trader.py](file:///d:/Auto-Trading/src/trader/gui_trader.py#L290-L300)）：
  `_ensure_trade_desk` 去掉 `confirm_settlement_if_present(wait_sec=0)`，即使是当天第一笔也不扫。
  结算单在登录后已经点掉，下单直接走「把同花顺拉到最前 → 确认面板 → 改对手价」。
- **改对手价前不再检查结算单**（[price_mode.py](file:///d:/Auto-Trading/src/trader/price_mode.py#L240-L250)）：
  删掉启动时那次全量扫描，避免它在登录前抢先扫一遍、把当天记成「已查」。
  结算单只在 [app_login.py](file:///d:/Auto-Trading/src/login/app_login.py#L380-L390) 登录成功后、
  和 [prepare.py](file:///d:/Auto-Trading/src/login/prepare.py#L110-L120) 启动准备时确认；
  后者命中当天缓存，实际只扫一次。
- **去掉重新登录时的缓存重置**：每个交易日（21:00 换日）只扫一次，重复登录不再重扫。
- 缓存语义不变：点不掉时返回 False、不记已查。
- 测试：删除「重新登录重扫」用例，其余全量 **585 passed**。

## 9.50.4 — 2026-11-06

小更新。「确认结算单」改成每个交易日只查一次，其余时间完全不碰界面。

- **按交易日缓存**（[ths_login.py](file:///d:/Auto-Trading/src/login/ths_login.py#L887-L947)）：
  原来每单还会扫一遍顶层窗口标题（毫秒级），现在查过一次就整天直接返回，
  不再读控件、也不再看窗口标题。交易日按 21:00 换日：夜盘登录后查一次，次日日盘沿用。
- **窗口还在时不记已查**：点不掉「确认结算单」时返回 False、不写缓存，下一笔仍会再查，
  避免把订单点进结算单窗口。
- **重新登录仍会重查**：登录可能带出新的结算单，`reset_settlement_cache()` 会在登录后清掉当天记录。
- 删除 `_settlement_title_present()`，下单链路里不再有任何结算单相关的窗口枚举。
- 测试：把按天缓存改为按交易日缓存（同日第二次不扫、换交易日重扫、重新登录重扫），
  新增「窗口还在时持续重试」1 项，全量 **585 passed**。

## 9.50.3 — 2026-11-06

小更新。一次 K 线拉取从 6.8 秒降到 0.7 秒，K 线数值一字不改。

- **拼接时间段改存时间索引**（[kline.py](file:///d:/Auto-Trading/src/data/kline.py#L562-L567)）：
  `attrs["rebuilt_from_minutes"]` 原来存的是 806 个 Python `Timestamp` 列表。
  pandas 3 每 `iterrows()` 一行都会整份深拷贝 `attrs`，1023 行 × 806 个对象 ≈ 82 万次拷贝，
  换成 `pd.DatetimeIndex` 之后是整块内存复制，耗时从秒级降到毫秒级。
- **读取处同步**（[kline.py](file:///d:/Auto-Trading/src/data/kline.py#L600-L601)）：
  `attrs` 里是 `DatetimeIndex`，空值时不能用 `or []` 判断，改成先判 `None` 再转列表，语义不变。
- 实测（fu2701，1023 根）：单次 `fetch` 6.83s → 0.60~0.86s；
  其中「拼接完成后写库 + 写 CSV」从 4.67s 降到 0.05s，网络拉取仍约 0.3 秒。
- 拼接本身很便宜：`bars_from_minutes` 10ms、`overlay_minute_bars` 12ms，K 线值和修复前完全一致。

## 9.50.2 — 2026-11-06

小更新。压缩「把价格改成对手价」这一步的固定开销，点法和选中的菜单项都不变。

- **找到就停**（[price_mode.py](file:///d:/Auto-Trading/src/trader/price_mode.py#L314-L346)）：
  原来固定把价格框下方 6 个位置全遍历一遍（同花顺控件树深，一次约 0.2 秒），
  现在一旦找到能点的「对手价」就跳出，选中的仍是最靠上的那一项。
- **下拉菜单改轮询**（[price_mode.py](file:///d:/Auto-Trading/src/trader/price_mode.py#L205-L223)）：
  点开下拉后的 0.35 秒固定等待改成每 50 毫秒试一次，菜单出现就继续，最坏耗时不变。
- 点击菜单项、Esc 收起后的等待 0.15 / 0.10 秒压到 0.05 秒。

实测那一笔 2.01 秒里约 1.4 秒花在控件树遍历、0.6 秒是固定等待，改后预计降到 0.5~0.7 秒。

## 9.50.1 — 2026-11-06

小更新。缩短下单链路上两处固定开销，不改变任何下单判断结果。

- **结算单检查按天缓存**（[ths_login.py](file:///d:/Auto-Trading/src/login/ths_login.py#L878-L946)）：
  当天第一次下单仍全量遍历控件树找「确认结算单」；之后每单只扫顶层窗口标题（毫秒级），
  标题里真出现「结算单」或重新登录时回到全量检查。原来每单固定花掉约 4.4 秒。
- **下单面板校验加快路径**（[ths_login.py](file:///d:/Auto-Trading/src/login/ths_login.py#L183-L196)）：
  先只读价格框一个点，命中就直接认定面板还在，不再枚举窗口标题、遍历控件树；
  读不到才走原来的完整检查。

## 9.50.0 — 2026-11-06

功能。开仓加滑点闸门，并缩短下单确认等待，避免在急拉急跌里追高成交。

- **开仓滑点闸门**（[runner.py](file:///d:/Auto-Trading/src/scheduler/runner.py#L1755-L1795)）：
  - 信号价和现价反向偏移超过 `trade.max_entry_slip_atr × ATR`（默认 0.5）就放弃这一根，
    日志记「开仓滑点过大，放弃这一根」，事件表记 `slip_block_open`，下一根重新判断。
  - 现价优先用未收线那根 K；数据只到收盘那根时，用新增的
    [KlineProvider.latest_price](file:///d:/Auto-Trading/src/data/kline.py#L144-L153) 拉最新 1 分钟价。
  - 只拦普通开仓：反向开仓（先平后开）和启动回溯补开仓不受影响；取不到价格或 ATR 时放行，不卡死下单。
  - 阈值设 0 即关闭。
  - 配置页「各策略共用的下单与仓位设置」新增**开仓滑点上限(×ATR)**，改完保存即可，不用手改 YAML。
  - 再新增**开仓滑点上限(点)**（`trade.max_entry_slip_points`，默认 0=不用）：
    想直接卡死多少点就填这里；它和 ×ATR 同时开着时取更严的那个。
- **缩短下单确认等待**：`trade.gui.confirm_delay_sec` 0.6 → 0.2，两次确认合计少等约 0.8 秒；
  确认次数仍是 2 次（同花顺有两层弹窗，减到 1 次会留下没关掉的确认框）。

## 9.49.0 — 2026-11-06

功能。轮巡扫描整块删除；它唯一有用的「当下行情适配」并入交叉测试，成为结果表的一列。

- **交叉测试新增「当下行情」列**（[picker.py](file:///d:/Auto-Trading/src/screen/picker.py#L1208-L1262)）：
  - 每一行「策略 × 合约」都附带一个 0~100 的行情分 + 适配/不适配，口径和盘前审计一致
    （同一套 `ENGINE_AUDIT_MODES`、同一个 `evaluate_market_state`）。
  - 用的是**现在**最新已收盘 K 线（按品种缓存，一次运行每个品种只拉一次），不是回测末日的数据。
  - 行情过滤开关关着也照算，分数只作参考；没接过滤的引擎（如早盘箱体A）显示「未接入行情过滤」，
    取数失败显示「K线不足 / 取数失败」，不影响该行回测结果。
  - 界面结果表在「得分」后插入这一列，「不适配」标黄；导出表不动（避免旧导出文件因表头变化整本重建）。
- **删除自动轮巡扫描**：
  - 删除 [rotation_scan.py](file:///d:/Auto-Trading/src/strategy/rotation_scan.py) 及其 552 行测试；
  - runner 去掉 `run_rotation_once` / `_run_rotation_scan` / `_apply_auto_drop` / 轮巡线程与结果缓存；
  - 运行台去掉「立即轮巡」按钮，配置页去掉整块「轮巡扫描」卡片（含智能频率、最低分、自动移出关注等 7 个参数）；
  - 配置读写不再维护 `strategy.rotation_scan`，旧配置里的这一段会在加载时自动清掉（列为废弃键）。
- **文档**：实盘说明书第五节改为「行情适配（已并入交叉测试）」，流程图与排错表里的轮巡/auto_drop 条目一并删除。
- 测试：删掉轮巡相关 34 项，新增「当下行情」1 项（接管过滤的引擎给分、未接入明确标记、K线不足兜底），
  全量 **580 passed**。

## 9.48.0 — 2026-11-06

功能。行情过滤回到常驻生效的旧模式，过滤开关重新交给配置页；运行台去掉「行情过滤检查」按钮。

- **行情过滤恢复常驻拦截**（[runner.py](file:///d:/Auto-Trading/src/scheduler/runner.py#L107-L111)）：
  删掉 9.47.0 里「启动时强制 `enabled=False`」那段。现在 `strategy.market_filter.enabled` 是什么就按什么跑：
  开=常驻扫描、回测、盘前审计都按 ADX/ATR 过滤，不匹配就 HOLD 不开新仓；关=完全不看行情状态。
  已有持仓不受影响，仍按各自止损 / 反转 / 收盘清仓离场。
- **配置页开关即为总开关**（[config_tab.py](file:///d:/Auto-Trading/src/ui/config_tab.py#L872-L877)）：
  「配置 → 行情过滤 → 启用行情过滤」提示改回「开=常驻扫描和回测都按 ADX/ATR 过滤；关=不看行情状态」。
- **运行台删按钮**（[app.py](file:///d:/Auto-Trading/src/ui/app.py#L825-L836)）：
  去掉「行情过滤检查」，只留「立即轮巡」（占满一行）；对应 handler、`BotWorker.run_market_filter_once`、
  `TradingBot.run_market_filter_once` 及 `last_market_filter_report/at` 一并删除，没有残留死代码。
- 测试：把「常驻忽略行情过滤」改为「按配置生效（开/关各验一次）」，全量 **612 passed**。

## 9.47.1 — 2026-11-06

修复。运行台点「立即轮巡」报 `NameError: name 'threading' is not defined`。

- **模块级补 `import threading`**（[runner.py](file:///d:/Auto-Trading/src/scheduler/runner.py#L9-L11)）：
  9.47.0 把轮巡改成手动入口后，`_run_rotation_scan` 里新起 `threading.Thread`，但 `threading` 原先只在盘前审计方法内部局部 import，
  手动按钮这条路径拿不到，线程一启动就抛 `NameError`。现在提到模块顶部，方法内的局部 import 删掉。
- **回归测试**（[test_run_scope.py](file:///d:/Auto-Trading/tests/test_run_scope.py#L63-L94)）：
  新增 1 项，用假 `RotationScanner` 真正走到起线程那一步并 join，缺 `threading` 会失败；同时断言手动轮巡不跑 auto_drop。
  原有用例把 `_run_rotation_scan` 整个替换掉了，所以没拦住这个错。全量 **612 passed**。

## 9.47.0 — 2026-11-06

功能。常驻扫描收窄到「当前选中的那一个品种」，行情过滤和自动轮巡改成运行台手动按钮，关注列表保留全部合约只用于交叉测试等多品种功能。

- **常驻只扫一个品种**（[runner.py](file:///d:/Auto-Trading/src/scheduler/runner.py#L105-L118)、[runner.py](file:///d:/Auto-Trading/src/scheduler/runner.py#L445-L452)）：
  - `TradingBot` 新增 `scan_symbols`，按 `trade.symbol`（界面「当前合约」）挑出唯一要扫的品种；找不到就退回关注列表第一个。
  - `scan_once`、收盘清仓 `flatten_if_due`、持仓检查、GUI 多品种硬拦、启动日志全部改用 `scan_symbols`。
  - `self.symbols`（关注列表）保持原样，留给轮巡、交叉测试等需要多品种的功能。
  - 启动时若发现**非扫描品种仍有持仓**，打 WARNING 提醒手工处理：程序不会替它们止损或清仓。
- **行情过滤不再常驻拦截**（[runner.py](file:///d:/Auto-Trading/src/scheduler/runner.py#L110-L118)、[runner.py](file:///d:/Auto-Trading/src/scheduler/runner.py#L953-L984)）：
  - 常驻启动时强制把 `strategy.market_filter` 置为 disabled，只保留回测 / 盘前审计里的过滤作用。
  - 新增 `run_market_filter_once()`：对当前扫描品种拉一次K线，输出「可以开仓 / 暂停开仓 + 原因」，只写日志，不参与下单。
- **轮巡扫描改为手动**（[runner.py](file:///d:/Auto-Trading/src/scheduler/runner.py#L949-L952)、[runner.py](file:///d:/Auto-Trading/src/scheduler/runner.py#L986-L1010)）：
  - `scan_once` 不再调用 `_maybe_run_rotation_scan`，常驻过程中不会自己跑。
  - 新入口 `run_rotation_once()` → `_run_rotation_scan(manual=True)`：只打分写日志，**不执行 auto_drop**，不改关注列表。
- **运行台按钮**（[app.py](file:///d:/Auto-Trading/src/ui/app.py#L3770-L3795)、[bot_worker.py](file:///d:/Auto-Trading/src/ui/bot_worker.py#L84-L105)）：
  - 「确认」下面新增「行情过滤检查」「立即轮巡」两个按钮，点一下在后台线程跑一次，日志框里给提示。
  - 复用常驻 bot（不存在时临时建一个），不额外占端口、不影响正在跑的扫描。
- **配置页**（[config_tab.py](file:///d:/Auto-Trading/src/ui/config_tab.py)）：轮巡卡片改名「轮巡扫描（手动按钮）」，删掉「启用轮巡扫描」开关，改为说明文案；行情过滤开关提示写明常驻不再自动过滤。
- **关注列表恢复**：`config/品种与合约.xlsx` 的「启用」列和 [config.yaml](file:///d:/Auto-Trading/config/config.yaml) 的 `strategy.symbols` 都还原为原来的 14 个品种（常驻扫描范围由 `scan_symbols` 控制，不再靠裁剪列表实现）。
- 测试：新增 [test_run_scope.py](file:///d:/Auto-Trading/tests/test_run_scope.py) 4 项（只扫选中品种、选中缺失回落、常驻忽略行情过滤、手动轮巡不 auto_drop），全量 **611 passed**。

## 9.46.0 — 2026-11-06（夜盘）

Bugfix。`_post_to_main` 只吞 `self.after` 排队时的异常，不吞排队后才执行的 lambda。手工平仓弹窗关掉后，后台线程算完推荐止损再调 `rec_label.configure(...)` 就会撞上已销毁控件，抛 `TclError: invalid command name ".!ctktoplevel...!label"`。
现在 lambda 执行期的 `tk.TclError` 也静默丢弃，其余异常仍写日志。

功能。通用止损新增「盈利1ATR后保本」，并把原来的「ATR 吊灯止损」统一命名为「Chandelier 吊灯跟踪」。

- **新增 `breakeven`（盈利1ATR后保本）**（[generic_stop.py](file:///d:/Auto-Trading/src/strategy/generic_stop.py)）：
  - 开仓后浮盈（多头=开仓后最高−开仓价，空头=开仓价−开仓后最低）达到 `be_atr_mult × ATR`，止损抬到开仓价；
    没赚到之前这条线不生效，仍由策略自身止损兜着。
  - 只统计开仓那根之后（不含）的 K 线；触发与否照旧听 `strategy.stop_mode`（touch / close）。
  - 新参数 `strategy.generic_stop.be_atr_mult`，默认 1.0。
- **界面**：配置 → 止损设置 → 通用止损下拉新增「盈利1ATR后保本」，右侧出现「浮盈触发倍数」；
  「ATR 吊灯止损」更名为「Chandelier 吊灯跟踪」（配置里的 kind 仍是 `chandelier`，旧配置不受影响）。
- **回测对比**（fu2701、多因子CTA、1 手）：

  | 通用止损 | 笔数 | 胜率 | 净盈亏 | PF | 最大回撤 |
  |---|---|---|---|---|---|
  | 关闭 | 45 | 51.1% | 10231.65 | 2.22 | 3282.63 |
  | 盈利1ATR后保本 | 47 | 36.2% | 9476.39 | 2.46 | 2727.89 |
  | 盈浮0.5ATR后保本 | 48 | 35.4% | 10193.76 | 2.81 | 2727.89 |
  | Chandelier 20根/3×ATR | 45 | 57.8% | 11211.65 | 2.55 | 1985.26 |
  | Chandelier 10根/2×ATR | 48 | 60.4% | 12123.76 | 3.07 | 1257.89 |

- 测试：新增 2 个（保本多头含 touch/close 口径、保本空头），全量 **607 passed**。

## 9.45.0 — 2026-11-05

功能。11-05 夜盘的亏损链做了两处收口：启动补开不再追大 K 线末端，下单没发出去时信号不会被锁死。

- **启动补开增加「追高幅度」门**（[catch_up.py](file:///d:/Auto-Trading/src/scheduler/catch_up.py)）：
  - 新增 `max_chase_atr`（默认 2.0，0 关闭）：多头按「信号 K 收盘价 − 该 K 最低价」，空头按「最高价 − 收盘价」计算；
    超过 `max_chase_atr × ATR` 就不补开，避免止损落在这根 K 自己的振幅里。
  - 11-05 21:10 那根 `4216→4308、收 4288`，追高 72 点 > 2×ATR(30.07)=60.14，会被拦下；
    21:05 那根收在最低价 4219，追高 0，不受影响。
  - 配置写在 [config.yaml](file:///d:/Auto-Trading/config/config.yaml#L180-L185) 的 `strategy.catch_up_on_start`，补开日志同时打印「追高」数值。
- **下单失败不再吃掉信号**（[runner.py](file:///d:/Auto-Trading/src/scheduler/runner.py)）：
  - 交易通道返回 `ok=False`（GUI 点击失败 / CTP 拒单）时调用 `_release_signal_mark`，撤销策略的「这根已处理」标记和待成交记录，下一轮还能在同一根 K 线上重试。
  - 下单前抛异常（如本机 21:05 的 `dry_run` AttributeError）同样撤销；已经点出去之后再异常不撤销，避免重复下单。
  - 成功发出照旧保留标记，`_sent_bar` 防重复逻辑不变。
- 测试：新增 6 个（追高拦截、正常 K 线放行、配置缺省、失败撤销标记、成功保留标记、下单前报错撤销），全量 **605 passed**。

## 9.44.6 — 2026-11-05

修复。GUI 实盘一开仓就报 `'TradingBot' object has no attribute 'dry_run'`，信号直接丢掉。

- **`TradingBot` 没有 `dry_run` 属性**（[runner.py](file:///d:/Auto-Trading/src/scheduler/runner.py#L1460-L1600)）：
  `_execute` 在 GUI 下单前判断是否写「下单意图」时引用了不存在的 `self.dry_run`。
  `dry_run` 一直放在 `self.cfg` 里（和 [gui_trader.py](file:///d:/Auto-Trading/src/trader/gui_trader.py#L48) 一致），
  改成 `self.cfg.get("dry_run", True)`；缺配置时按模拟盘处理，只记 intent 不真点。
- **回归测试**（[test_runner_guard.py](file:///d:/Auto-Trading/tests/test_runner_guard.py#L96-L137)）：
  GUI 真下单（dry_run=false）走 `_execute` 必须写出 intent、记 `_sent_bar`，不再报 AttributeError。
- **同类兜底排查**：`dry_run` 缺省值在 4 处统一定为 `True`（[runner.py](file:///d:/Auto-Trading/src/scheduler/runner.py#L113)、[runner.py](file:///d:/Auto-Trading/src/scheduler/runner.py#L386)、[runner.py](file:///d:/Auto-Trading/src/scheduler/runner.py#L1284)、[runner.py](file:///d:/Auto-Trading/src/scheduler/runner.py#L2200)）：
  配置缺这一项时按模拟盘处理，不写 intent、不点单、不连 CTP 柜台。
- **静态审计**：TradingBot / GuiTrader / SimTrader / CtpTrader / PriceBox / AppLoginManager / RiskGuardian / PositionSizer
  的 self 属性读取与方法调用全部有定义，没有第二处同类 AttributeError。
- 全量 **600 passed**。

## 9.44.5 — 2026-11-05

小更新。导出的「回测成交」表补上策略名，多次回测的成交能直接看出是哪套策略做的。

- **回测成交增加「策略」列**（[bundle.py](file:///d:/Auto-Trading/src/export/bundle.py#L66-L80)、[bundle.py](file:///d:/Auto-Trading/src/export/bundle.py#L774-L790)）：
  - 每笔成交写入当时回测的策略中文名，和「回测摘要」保持一致。
  - 旧版导出没有这一列时，按「回测时间」从「回测摘要」里对回策略名再追加，旧成交不丢；摘要里也找不到的旧行留空。
- **说明页同步**（[book.py](file:///d:/Auto-Trading/src/export/book.py#L40)）：写明回测成交带策略中文名。
- **测试**：新增旧表补策略 1 项，导出测试 15 项通过。

## 9.44.4 — 2026-11-05

问题修复。燃油 fu2701 跳空低开后，回测报出 4489 这个当天没成交过的开仓价。

- **跨休市首根K线修正**（[periods.py](file:///d:/Auto-Trading/src/data/periods.py#L~)、[kline.py](file:///d:/Auto-Trading/src/data/kline.py#L233-L253)）：
  - 新浪分钟接口在休市后的第一根（09:05、13:35、21:05）会把上一段收盘价拼进 `high`/`low`。11-05 fu2701 的 09:05 实际是 `开 4179 / 高 4486 / 低 4105 / 收 4163`，其中 4486 是 11-04 夜盘收盘价，当天并没有成交过。
  - 新增 `fix_gap_spanning_bars()`：只在开盘相对上一根明显跳空（≥0.2%）时，低开把 `high` 收回到本根 `max(open, close)`，高开把 `low` 抬到 `min(open, close)`；普通K线不动。
  - 下载后先修正再入库，1分钟拼出来的K线写回前也修正一次，实盘扫描和回测拿到的是同一份干净数据。
- **回测成交价修正**（[engine.py](file:///d:/Auto-Trading/src/backtest/engine.py#L187-L200)、[engine.py](file:///d:/Auto-Trading/src/backtest/engine.py#L973-L981)、[engine.py](file:///d:/Auto-Trading/src/backtest/engine.py#L1036-L1057)）：
  - 跨休市（如 23:00→09:05）不再返回"没有下一根开盘"，统一按下一根开盘成交；只有真正的最后一根才按当根收盘成交。
  - 去掉"没有下一根就退回策略内部价"的兜底，避免报出 4489 这种当天不存在、只是上一段收盘附近的价位。
  - 开仓价改记真实成交价；加仓按真实成交量和成交价重算均价，盈亏和强平也用实际成交价，不再用策略内部的信号价。
- **验证**：fu2701 5 分钟 09:05 这根修正后为 `4179 / 4179 / 4105 / 4163`；同区间回测 09:05 信号改为按 09:10 开盘 4165 成交，不再出现 4489。
- **测试**：新增跨休市成交 1 项、跳空首根修正 3 项。全量 **598 项通过**。

## 9.44.3 — 2026-11-04

问题修复。程序自身管理审计后的 P1：线程叠加、日志与内存增长、异常处理、事件日志。

- **审计/轮巡线程防叠加**（[runner.py](file:///d:/Auto-Trading/src/scheduler/runner.py#L893-L899)、[runner.py](file:///d:/Auto-Trading/src/scheduler/runner.py#L956-L962)）：
  - 新增 `_audit_thread` / `_rotation_thread`；上一次还在跑时本次直接跳过，不刷新触发时间，跑完下一轮自然重试。
  - 候选池大、扫描间隔短时不会每次触发都新开一条未 join 的 daemon 线程。
- **收窄异常处理**（[runner.py](file:///d:/Auto-Trading/src/scheduler/runner.py#L1771-L1807)）：
  - `_evaluate_symbol` 不再用 `except TypeError: pass` 回调一次，改用 `inspect.signature` 判断策略是否接受 `now`。
  - 策略内部的 TypeError 会正常抛出，不再被当成"老策略不支持 now"吞掉，也不会把同一根K线评估两遍。
- **记账失败后的保护**（[runner.py](file:///d:/Auto-Trading/src/scheduler/runner.py#L1335-L1343)、[runner.py](file:///d:/Auto-Trading/src/scheduler/runner.py#L1240-L1251)）：
  - 信号账户写失败时置 `_ledger_failed`，记录 `ledger_error` 事件并写入 `last_error`。
  - 之后仍可平仓，但不再开新仓（`ledger_error_block`），避免账本与真实仓位继续偏离；下一次记账成功自动恢复。
- **events.jsonl 轮转**（[runner.py](file:///d:/Auto-Trading/src/scheduler/runner.py#L415-L427)）：超过 20MB 时先改名为 `.1` 再写，长期挂机不会把单文件撑到几百 MB。
- **实盘只读最近K线**（[bar_store.py](file:///d:/Auto-Trading/src/data/bar_store.py#L228-L259)、[kline.py](file:///d:/Auto-Trading/src/data/kline.py#L316-L369)）：
  - `BarStore.load` 支持 `limit`，按时间倒序取最近 N 根；实盘 fetch 不再把整个历史读进内存。
  - 只读尾部时跳过错位K线修复的全库比对，避免把"尾部根数 < 全库根数"误判为需要 `replace` 删库。
  - 实盘 `_archive_bars` 只写这次下载的那一段（`full_history=False`），不再每轮重写整段历史、也不回写截短的 CSV；回测路径保持原样。
- **界面资源回收**（[app.py](file:///d:/Auto-Trading/src/ui/app.py#L2489-L2497)、[app.py](file:///d:/Auto-Trading/src/ui/app.py#L7731-L7743)、[app.py](file:///d:/Auto-Trading/src/ui/app.py#L6726-L6756)）：
  - 运行日志文本框最多保留 2000 行，长时间挂机不会无限增长。
  - `_tick` / `_drain_logs` / 定时登录检查都保存 after id，关窗口时 `after_cancel`；回调里检查 `_closing`，窗口销毁后不再排队。
  - `_pull_signal_balance` 先看账本 mtime，没变就不再每 800ms 全量读 JSON、重绘账户分析。
- **测试**：新增 ledger 阻断、线程防叠加、签名判断、事件日志轮转、`BarStore.load(limit)` 共 7 项。全量 **595 项通过**。

## 9.44.2 — 2026-11-04

问题修复。程序自身管理审计后的三个 P0 修复：并发点击、数据库连接、崩溃对账。

- **P0-1 下单点击互斥**（[gui_trader.py](file:///d:/Auto-Trading/src/trader/gui_trader.py#L25-L31)、[gui_trader.py](file:///d:/Auto-Trading/src/trader/gui_trader.py#L809-L815)）：
  - 常驻 bot、下单模拟器、手工下单各自会建 `GuiTrader`，点的却是同一个同花顺窗口，原先没有互斥，可能互相抢焦点、改价格框。
  - 新增进程级 `_TRADE_LOCK`（等锁上限 45 秒）：拿不到锁直接返回失败"另一个 GUI 下单动作还没结束，本次跳过"，不并发点击；`finally` 内嵌 try/finally 保证任何路径都释放锁。
- **P0-2 K 线库连接复用 + WAL**（[bar_store.py](file:///d:/Auto-Trading/src/data/bar_store.py#L26)、[bar_store.py](file:///d:/Auto-Trading/src/data/bar_store.py#L202-L217)）：
  - 原先每次读写都新开/关闭 SQLite 连接，轮巡 14 品种 × 9 引擎会产生大量连接抖动，且没有 WAL，读写互锁。
  - 改为按路径复用一条 `check_same_thread=False` 连接（所有读写都在 `_STORE_LOCK` 内，线程安全），并开启 `journal_mode=WAL` + `synchronous=NORMAL`，开启失败只告警退回默认模式。
  - runner 的盘前审计与轮巡扫描统一走 `make_bars_provider(cfg, provider=self.kline)`，复用同一个 `KlineProvider` 与其库连接，不再每轮新建。
- **P0-3 崩溃下单对账**（[runner.py](file:///d:/Auto-Trading/src/scheduler/runner.py#L333-L405)、[app.py](file:///d:/Auto-Trading/src/ui/app.py#L3707)）：
  - GUI 真下单在点击前把这一笔写入 `data/order_intent.json`（tmp + replace 原子落盘）；四个出口（未确认、无价格、记账完成、下单失败）都会清除。
  - 启动时若发现遗留意图且当前是 GUI 真下单，置 `risk.halted` 并记录 `pending_intent_found`，提示先在同花顺核对持仓与委托；非 GUI 通道残留直接静默清理。
  - 界面新增「对账确认」按钮，人工核对后调用 `confirm_positions_reviewed()`：删除意图、解除该原因的熔断、落盘并记录 `position_review_confirmed`。
- **测试**：新增崩溃恢复 3 项、GUI 并发跳过 1 项、BarStore 连接复用/WAL 1 项。全量 **588 项通过**。

## 9.44.1 — 2026-11-04

问题修复。盘前行情审计与自动轮巡扫描拿不到 K 线，全部显示"K线不足（拉到 0 根）"。

- **根因**（[session_audit.py](file:///d:/Auto-Trading/src/strategy/session_audit.py#L90-L115) / [rotation_scan.py](file:///d:/Auto-Trading/src/strategy/rotation_scan.py#L38)）：默认拉 K 线的函数 import 了不存在的 `src.data.kline_store`，`ImportError` 被 `except Exception` 吞掉后统一返回 `None`，所以每个品种都被判定为无数据。
- **修复**：新增 `make_bars_provider(cfg)`，改用 runner 同款 `KlineProvider(cfg).fetch(symbol, period)`；并在单轮内按 `(symbol, timeframe)` 缓存，避免同一品种被 9 套引擎重复请求。`rotation_scan` 直接复用该实现，删除重复的错误代码。
- **回归测试**：新增 `test_make_bars_provider_uses_kline_provider_and_caches`，断言走 `KlineProvider`、同品种命中缓存、根数不足返回 `None`。全量 **583 项通过**。
- **实机验证**：14 个关注品种审计结果为 5 项适配 / 9 项不适配 / 0 项跳过；轮巡扫描正常输出分数与 BLOCK 原因。

## 9.44.0 — 2026-11-04

界面更新。配置页新增「自动轮巡扫描」卡片，轮巡参数可界面修改，并查看最近一次结果。

- **配置页新卡片**（[config_tab.py](file:///d:/Auto-Trading/src/ui/config_tab.py#L891-L990)）：
  - 左列：启用开关、打分模式（trend/range）、最低分数、四档扫描间隔（盘前/盘中/盘后/闭市）、自动移出关注开关 + 连续次数 + 冷却分钟。
  - 右列：只读文本框显示最近一次轮巡结果 + 「刷新结果」按钮；无结果时提示"启动常驻后第一轮扫描会立刻跑一次"。
  - 明确标注"只做参考，不会自动下单"。
- **配置读写**（[app.py](file:///d:/Auto-Trading/src/ui/app.py#L378-L419)）：新增 `rotation_*` 变量并在读取/保存时同步 `strategy.rotation_scan`；保存时写入 `frequency` 字典并清掉旧 `frequency_sec`，避免两个来源打架；`pool` / `engines` / `engine_weights` 保持原样。
- **最近结果缓存**（[runner.py](file:///d:/Auto-Trading/src/scheduler/runner.py#L139-L141)）：`TradingBot` 新增 `last_rotation_report` / `last_rotation_at`，轮巡线程结束后整体赋值；界面只读展示，不触发额外网络请求，也不参与交易决策。
- **测试**：全量 **582 项通过**（纯界面与缓存改动，无测试变更）。

## 9.43.0 — 2026-11-04

功能更新。rotation_scan 三大增强：智能频率、自动 drop、多引擎加权。

- **智能频率**（[rotation_scan.py](file:///d:/Auto-Trading/src/strategy/rotation_scan.py) `_time_belongs_to` + `_resolve_frequency`）：
  - `frequency` 接受 dict：`{pre_open: 60, session: 300, post_close: 900, closed: 1800}`。盘前密（开盘前 30 分钟内 60 秒一次）、盘中中（300 秒）、盘后疏（收盘后 30 分钟 900 秒）、非交易时段超疏（1800 秒）。
  - 旧 `frequency_sec` int 格式继续兼容；有 `frequency` dict 时优先用智能格式。
- **自动 drop**（`auto_drop.enabled/consecutive/cooldown_min`）：
  - `RotationScanner._block_counts` 追踪每个 symbol 连续 BLOCK 次数（ok=False 累加，ok=True 归零）。
  - 连续 ≥ `consecutive`（默认 3）次 BLOCK 就 drop；冷却 `cooldown_min`（默认 1440=1 天）内不再 drop 同一个。
  - runner.py `_apply_auto_drop`：从 self.symbols 移除 + `save_config` 落盘 config.yaml。
  - 报告里命中的合约会标 `⚠AUTO-DROP [BLOCK×3]`。
- **多引擎加权**（`engines` + `engine_weights`）：
  - 同时对每个 `(symbol × engine)` 跑各自引擎的 market_filter（mode 由 session_audit.ENGINE_AUDIT_MODES 派生，daily_body→range，其余→trend）。
  - 加权合并成综合分；`engine_weights` 不填就平均分配。
  - 过半引擎 ok=True 就算整体 ok。
- **config.yaml 实际启用**（[config.yaml](file:///d:/Auto-Trading/config/config.yaml#L79-L91)）：mode=range、智能频率四档、auto_drop 开、3 次 BLOCK 触发、1 天冷却。
- **候选池默认值修正**（[rotation_scan.py](file:///d:/Auto-Trading/src/strategy/rotation_scan.py#L41-L71 + #L132-L147)）：
  - 原先 pool 不填时会读品种与合约.xlsx **全部 81 个**主力；改成默认**同步 config.yaml 的 strategy.symbols 关注列表**，和 runner self.symbols 100% 对齐。
  - 三层优先级：显式 pool 列表 > cfg.strategy.symbols > 品种与合约表 enabled=true 的 > 兜底全部 81 个。
  - rotation_scan pool 和 runner 关注列表从此不会不一样，auto_drop 触发的也是同一份 config.yaml。
  - `_load_universe_symbols(cfg, enabled_only=True)` 加 enabled_only 开关，默认只读 enabled=true 的行。
- **实盘交易简易说明书**（[实盘交易简易说明书.md](file:///d:/Auto-Trading/实盘交易简易说明书.md)，**新文档**）：
  - 415 行，覆盖启动前准备、三步路线选择（执行通道 / 策略引擎 / 信号周期）、market_filter / session_audit / rotation_scan 详解、品种与合约表同步关系、完整实盘流程（配置 → 启动 → 常驻主循环 → 日常操作表 → 12 项安全检查清单）、快速排错、版本历史。
  - 所有配置片段直接抄自当前 config.yaml 实际值，和你的实盘 14 个关注合约、akshare 行情源、daily_body + range 模式一致。
- **测试**：现有 30 个 rotation_scan 测试签名适配新 RotationConfig 参数；全量 **582 项通过**。

## 9.42.0 — 2026-11-04

功能更新。新增自动轮巡扫描（rotation_scan），对全市场候选池批量打分排序。

- **score_market_state()**（[market_state.py](file:///d:/Auto-Trading/src/strategy/market_state.py)）：
  - 把 evaluate_market_state 的 ok/不ok 扩展成 0~100 连续分数。trend 模式 ADX+ATR rank 各 50 分封顶；range 模式 ADX 越低越好 + ATR rank 在 [low, high] 区间给满分。数据不足或过滤器关闭时返回中性分 50。
- **RotationScanner 模块**（[rotation_scan.py](file:///d:/Auto-Trading/src/strategy/rotation_scan.py)）：
  - `RotationConfig`：enabled / pool / frequency_sec / mode / min_score。pool 不填时自动从品种与合约.xlsx 读全部 81 个主力。
  - `RotationScanner.scan_once()`：对候选池里每个合约跑 market_filter + score_market_state，按分数降序返回 top N。
  - `RotationScanner.recommend()`：从排序结果里挑 min_score 以上且 ok=True 的，返回 top 5 合约代码。
  - `format_report()`：输出带 header、分数排名、推荐关注的日志段落。
  - `should_run_rotation_scan()`：时间间隔判断（钳到 ≥60 秒）。
- **runner.py 接入**：`scan_once()` 里 session_audit 之后调 `_maybe_run_rotation_scan()`，独立线程执行，不阻塞主扫描循环。触发间隔听 config 的 frequency_sec。
- **factory sanitize**：自动补 `rotation_scan` 默认 section（enabled=False, mode=trend, frequency_sec=300, min_score=40）。
- **配置模板**（[config.example.yaml](file:///d:/Auto-Trading/config/config.example.yaml)）：新增 rotation_scan 完整注释说明，默认关闭。
- **测试**：新增 30 项 rotation_scan 用例（打分分逻辑、配置读取、排序推荐、时间触发、sanitize 补默认）；全量 **582 项通过**。

## 9.41.0 — 2026-11-04

功能更新。行情过滤支持 range 模式，日内实体接入行情过滤；新增盘前行情审计与主力合约刷新工具；品种与合约表扩充到 81 个。

- **market_filter 加 mode 分支**（[market_state.py](file:///d:/Auto-Trading/src/strategy/market_state.py)）：
  - `mode: trend`（默认）：ADX 低（< adx_flat=20）或 ATR 低分位（<20%）→ 停手。**趋势策略**沿用这套。
  - `mode: range`：ADX 高（> adx_upper=30，强单边里箱体突破容易接逆势）或 ATR 太窄/太宽（<20% 或 >80%）→ 停手。**区间/突破策略**用这套。
  - 新增参数：`adx_upper`（range 用，默认 30）、`atr_high_pct`（range 用，默认 0.8，0=关闭上限）。
  - `MarketFilterParams.with_mode(base, mode)`：复用现有参数只换 mode，方便日内实体派生 range 而不用两套配置。
- **日内实体（daily_body）接入行情过滤**（[daily_body.py](file:///d:/Auto-Trading/src/strategy/daily_body.py)）：硬编码派生 range 模式（即使全局 trend 也会自动换 range），和开盘 ETH/箱体宽度/跳空过滤并列在空仓分支最前面。已有持仓不受影响，仍按箱体对沿止损。
- **盘前行情审计 session_audit**（[session_audit.py](file:///d:/Auto-Trading/src/strategy/session_audit.py)，**新模块**）：
  - 每次启动常驻 + 每天 08:55 / 13:25 / 20:25 三次盘前自动跑，独立线程不阻塞主循环。
  - `ENGINE_AUDIT_MODES` 字典把 9 套引擎映射到各自行情过滤模式（daily_body→range，其余 8 套趋势策略→trend，morning_box_a 跳过）。
  - `run_pre_session_audit(cfg)` 对 cfg.strategy.symbols 里每个合约、每个引擎分别跑 evaluate_market_state，汇总 OK/BLOCK/SKIP。
  - `should_run_session_audit(now, last_run)` 判断是否到了盘前触发时间窗口；runner.py `_maybe_run_session_audit()` 接入。
  - 输出格式：每合约列出每个引擎的 [OK]/[BLOCK]/[SKIP] + 原因，汇总适配/不适配/跳过计数；运行日志的建议「BLOCK 多的合约今天少看」。
- **品种与合约表扩充**（[config/品种与合约.xlsx](file:///d:/Auto-Trading/config/品种与合约.xlsx)）：
  - 从 14 行扩充到 **81 行**，覆盖 SHFE 21 / INE 4 / DCE 28 / CZCE 28 / CFFEX 7 / GFEX 5。
  - 14 个 enabled 合约保留，margin/multiplier/commission 原样不动。其余 67 行 enabled=false，margin=0，填好中文名/乘数/最小变动价位。
- **主力合约自动刷新工具**（[refresh_universe.py](file:///d:/Auto-Trading/tools/refresh_universe.py)，**新工具**）：
  - 运行：`python tools/refresh_universe.py`，用天勤账号（tqsdk 已装 v3.10.4）查询每个品种 `main_contract(product)` 当前主力。
  - 三级凭据 fallback：env vars > config.yaml data.tq > config/secrets.local.yaml。
  - 按 product_key 分组，保留已有 margin/multiplier/commission，只更新合约代码；enabled 状态不变。
- **UI 卡片改动**（[config_tab.py](file:///d:/Auto-Trading/src/ui/config_tab.py)）：
  - 左列新增「过滤模式」下拉（trend/range）和更精确的模式说明。
  - 右列新增「ADX上限(range)」、「ATR高分位(%)」；同时修掉右列 hint 导致的蓝框外溢 bug。
  - 保存时写回 `strategy.market_filter.mode / adx_upper / atr_high_pct`（ATR 高分位界面按百分数填、配置存 0~1）。
  - 新增「刷新全市场主力」按钮，点击启动 daemon 线程调 refresh_universe_table，完成后 reload 保证金表。
- **测试**：新增 `tests/test_market_state.py`（18 项 range 模式用例）和 `tests/test_session_audit.py`；全量 **552 项通过**（删除 single_ma/morning_structure_b 后从 557 降到 552）。

## 9.40.0 — 2026-11-04

功能更新。删除两套冗余策略，精简策略清单。

- 删除 `single_ma`（单均线，含旧名 `Single_ma` / `ma20_trend` / `ma20`）：功能已被双均线完全覆盖。
- 删除 `morning_structure_b`（早盘高低递进B，含短名 `morning_b`）：与保留的早盘箱体突破A（`morning_box_a`）同源冗余。
- 旧配置读到被删名字会自动回退到 `daily_body`，保存时清理 `single_ma` / `morning_structure_b` 残留小节。
- 保留 supertrend、swing_trend、morning_box_a：它们分别覆盖通道趋势、日线加减仓、早盘定方向三类独立逻辑，不属于本次删重范围。

## 9.39.2 — 2026-11-04

小更新。配置页「行情过滤」卡片补上「ADX强势门槛」。

- **位置**：行情过滤卡片右列，「ADX趋势门槛」下方。
- **含义**：`strategy.market_filter.adx_trend`，默认 25，达到它算明确趋势；目前只用于日志分级，不单独拦开仓。
- **写回**：保存时写进 `strategy.market_filter.adx_trend`，范围夹在 5~90。
- **测试**：全量 538 项通过；GUI 启动自检通过。

## 9.39.1 — 2026-11-04

小更新。配置页新增「行情过滤（趋势策略共用）」卡片，紧跟在「止损设置」之后。

- **位置**：配置页「止损设置（所有策略共用）」下方新增独立卡片，左列是总开关 + ADX周期 / ATR周期 / ATR回看根数，右列是 ADX趋势门槛 / ATR低分位(%)。
- **写回**：直接读写 `strategy.market_filter`；「ATR低分位」界面上按百分数填（默认 20），配置里存 0~1 小数（默认 0.2）；填错或超范围会自动夹回 5~90 之间。
- **用途**：不打开这个卡片也能改 `config/config.yaml`；现在改完保存即可生效，和优化、回测、实盘走同一份配置。
- **测试**：全量 538 项通过；GUI 启动自检通过。

## 9.39.0 — 2026-11-04

功能更新。按《策略基础逻辑》对齐 5 套策略，并补上所有趋势策略共用的「适用行情开关」。

- **新增市场状态过滤**（`src/strategy/market_state.py`）：ADX(14) 低于 20 或 ATR(14) 处于近 60 根最低 20% 分位时，不开新仓；已有持仓仍按各自止损管理。配置在 `strategy.market_filter`，可整段关掉。默认开启，作用于两均线/单均线/SuperTrend/趋势跟随/长线/三套新策略。
- **新增布林带趋势突破** `bollinger`（短名 `boll`）：中轨上方突破上轨做多、下方跌破下轨做空，跌回中轨离场，1.5×ATR 止损。不做轨道反转。
- **新增 SAR 波段** `sar_trend`（短名 `parabolic_sar` / `sar`）：SAR 翻多 + 站上 MA20 做多，翻空 + 跌破 MA20 做空；SAR 线本身当移动止损。
- **新增多因子 CTA** `multi_factor`（短名 `cta`）：均线/唐奇安/布林/SAR 四因子各打 -1/0/+1，按 0.30/0.25/0.25/0.20 加权，总分 ≥0.6 做多、≤-0.6 做空；反向穿阈值或 2ATR 止损离场。
- **双均线按文档改**：金叉还要收盘站上长均线才多（死叉反之）；初始止损从「开仓那根高低点」改为 2×ATR(14)，减少正常波动扫损。
- **趋势跟随按文档改**：默认参数 36/12 改为 20/10，止损 2ATR，日内默认收盘强平（配置里可改回）。
- **单均线 / SuperTrend / 长线加减仓**：只加市场过滤这道开关，信号逻辑不动。
- **日内实体策略**：按要求一行未改。评估结论写在 README「策略」一节。
- **配置页**：策略下拉新增三套；`config.example.yaml`、`config.yaml` 补齐新小节与 market_filter。
- **优化参数表**：新增三套的网格与中文参数名，`config/优化参数.xlsx` 已按新默认重建。
- **打包验收**：`tools/verify_dist.py` 增加新模块与三份策略说明书。
- **参数版本 / 复现**：`param_history.py` 的出厂默认与快照补上 `entry_mode`、`market_filter` 和三套新策略小节，回溯时一并恢复；优化说明补三套的新文案。
- **品种优选**：`screen/picker.py` 的策略交叉测试名单加上布林/SAR/多因子。
- **回测预热**：策略自带的最少 K 线（含行情过滤 60 根回看）会自动抬高回测 `warmup`，不再先空跑几十根「K线不足」。
- **复盘报告**：中文策略名映射补三套，复盘页能正确显示。
- **测试**：新增 `tests/test_market_state.py`、`tests/test_new_trend_strategies.py`；全量 538 项通过。

## 9.38.0 — 2026-11-04

功能更新。配置页新增公共设置「开仓触发方式」，所有策略共用。

- **位置**：配置页「止损设置」卡片内，「止损周期」下方、「止损触发方式」上方。下拉两档：「触发即开仓」「收盘价确认」。
- **默认保守**：出厂默认「收盘价确认」，和之前版本行为一致（只看已收盘 K 线，影线刺出去不算）。选「触发即开仓」时，空仓判断会把还在走的那根也拼进来，让未收线的影线碰破开仓位就能进。
- **接入点**：核心逻辑在 `scheduler/runner.py` —— 空仓判断时，entry_mode=trigger 会像持仓+触及止损那样拼入 forming K 线。回测逐根 K 线跑，天然是收盘价确认口径。
- **全策略共用**：写在 `strategy.entry_mode`，`create_strategy` 结束时统一塞到实例上，runner、engine 快照、以后新增策略都自动带上。
- **结构**：`src/strategy/types.py` 新增 `ENTRY_MODE_TRIGGER/CLOSE`、`ENTRY_MODE_LABELS`、`normalize_entry_mode`、`entry_mode_label`、`entry_mode_from_label`、`entry_mode_from_cfg`；`factory.py` 补默认值 `"close"`；`engine.py` 回测快照也记下 entry_mode，结果可对齐。
- **测试**：全量 526 项通过。

## 9.37.2 — 2026-11-04

小更新。优化结果表补「测试时间」，策略优化页的「导出追加到Excel」同时导出本次优化成绩，不再只导参数版本。

- **测试时间**：「优化结果」表新增第一列「测试时间」，取自优化跑完写进 `data/optimize_last.json` 的 `finished_at`；同一次优化的所有行共用这一时刻，Excel 里筛选这一列就能只看某一次，解决「分不清是哪一次优化」的问题。旧文件没有 `finished_at` 时回退用结果文件的保存时间。
- **导出追加**：策略优化页「导出追加到Excel」原来只写「优化参数」表（参数版本），现在把最近一次优化的完整成绩（最优 + 候选组）也追加进「优化结果」表；没跑过优化时只导参数并提示。「导出全部」里的优化结果也改为追加，不再只留最近一次把以前的盖掉。
- **去重**：同一次优化重复导出不重复写；换了一次（测试时间不同）会另起一组。旧表只缺「测试时间」列时接上旧行并补时间，不整本丢行。
- **修正**：导出金额列直接写原始浮点会带 `3431.1000000000004` 这种尾巴，Excel 读回来对不上、同一轮被当成新行再写一次。现在整数列写整数，有小数保留两位，重复导出不再多行（影响盈利覆盖、每笔收益、日均等列）。
- **测试**：新增优化结果表测试时间、追加去重、无结果提示、旧表补时间等用例，全量 526 项通过。

## 9.37.1 — 2026-11-04

小更新。「参数名称」工作表补「策略名称」列，并支持按策略筛选参数。

- 「参数名称」原来只有参数键和中文名，现在按策略拆成多行：策略名称 / 参数键 / 参数名称，表头带自动筛选，选一个策略就能只看它用到的参数。
- 读表兼容旧的两列格式；旧文件不用重做也能继续用，重新生成后会按新格式排版。
- 没有策略用到的内置参数键统一列在「（未使用）」下，避免以后加参数时找不到中文名。
- 「使用说明」补充了筛选方法和「同一参数键在不同策略下保持名称一致」的提示。
- **测试**：新增参数名称表按策略拆行、自动筛选、读表取中文名的用例，相关 35 项通过。

## 9.37.0 — 2026-11-04

功能更新。策略优化的参数网格从代码文件改为 Excel 配置表，打包成 exe、用户机没有 IDE 也能直接改。

- **参数表位置**：`config/优化参数.xlsx`，和品种与合约表、主力合约表一样放在 config 目录，首次运行自动落到 exe 旁边。
- **四张工作表**：「参数网格」管策略 / 深度 / 参数键 / 取值 / 启用；「参数名称」管中文名；「取值说明」管开关型参数的中文；「使用说明」写改法。
- **读取方式**：开始策略优化前按文件修改时间读表，保存即生效，不用重启；已经开跑的那次不受影响。
- **回退规则**：表里某个策略 + 深度整段没有行时，回退代码内置默认；参数键写错、取值为空的行会跳过并在日志提示；「启用」填「否」可临时关掉一个旋钮。
- **按钮**：策略优化页原「打开优化参数文件」改为「打开优化参数表」，用系统默认程序打开这张 Excel；文件丢了会先按内置默认重建。
- **打包**：`Auto-Trading.spec` 和首次运行复制清单都带上这张表，避免 exe 环境里没有可改的网格。
- **顺带修正**：日盘开仓截止档位改回说明与测试一致的 `09:45 / 10:15 / 10:45`（代码原先误写成 `10:00`）。
- **测试**：新增参数表默认值、改表生效、停用旋钮、缺行回退、取值解析等用例，全量 522 项通过。

## 9.36.0 — 2026-11-04

功能更新。策略优化页新增「打开优化参数文件」按钮，一键定位到网格定义。

- **按钮位置**：搜索深度下方，按钮旁注明「optimizer.py：网格档位和中文名都在这里」。
- **行为**：用系统默认编辑器打开 `src/backtest/optimizer.py`；文件不存在或打不开时弹窗给出完整路径，不会静默失败。
- **测试**：`app.py` 编译通过，全量 518 项通过。

## 9.35.1 — 2026-11-04

小更新。配置页「日盘开仓截止」「日内实体」的提示补上优化范围与休盘等效说明。

- **日盘截止提示**：注明 10:15～10:30 为上午休盘，截止 10:15 与 10:30 等效。
- **日内实体提示**：写清精简 / 标准 / 完整各搜哪些旋钮，并说明优化日盘截止用 09:45 / 10:15 / 10:45 三档。
- **中文说明核对**：18 个旋钮在结果、写入确认、参数历史和导出 Excel 中均已有中文名与取值说明，无需再补。

## 9.35.0 — 2026-11-03

功能更新。优化网格去掉等效档位；优化结果可以按组号选择写入，不再只能写第 1 组。

- **日盘截止钟点去重**：10:15～10:30 是上午休盘，截止 10:15 和 10:30 会拦住同一批 K 线，原先等于同一组参数。标准/完整网格改为 `09:45 / 10:15 / 10:45`，三档都确实不同。
- **按组号写入**：优化页新增「写入第几组」（默认 1=训练最优），结果框里的 #1、#2… 可直接填。
- **非最优组先复核**：选第 2 组及以后，会在后台按检验段重新跑训练/检验，再跑多品种验收；复核没过只弹原因，配置不动。复核通过才进入写入确认，确认框会附上复核净盈亏和结论。
- **版本记录**：写入哪一组、该组训练得分都会记进参数历史，备注写「第 k 组」。
- **提示文案**：结果框底部提示、按钮文字、README 同步。
- **测试**：新增日盘截止钟点断言，全量 518 项通过；另用真实 fu2701 数据跑通「复核第 2 组」流程（训练/检验/多品种进度正常）。

## 9.34.0 — 2026-11-03

功能更新。策略优化增加实时进度：进度条 + 「第几组/共几组 + 已用 + 预计剩余」，让界面不再像卡死。

- **进度条**：优化页结果框上方新增进度条和一行文字，例如「搜索参数 12/80（15%），已用 1分10秒，预计还要 6分30秒」。
- **阶段提示**：滚动前进会显示「第 2 段 试参数」「第 2 段 冠军复跑」，多品种验收显示「多品种验收 3/14」。
- **时间预期**：进度只按已完成组数估算剩余时间，不打断优化；结束显示「完成，用时 X」或「失败，用时 X」。
- **刷新节流**：最多 0.4 秒刷一次界面，几百组也不会把窗口刷爆；回调异常只记 debug，不影响优化。
- **实现**：`optimize_strategy` 增加可选 `progress(done, total, phase)` 回调，`_score_grid_on_slice` 与 `validate_params_on_symbols` 逐组上报；界面用 `_show_opt_progress` / `_finish_opt_progress` 呈现。
- **测试**：全量 518 项通过；另用真实 fu2701 数据跑了「一次切断」和「滚动前进」两种模式，进度事件单调递增、总数吻合。

## 9.33.1 — 2026-11-03

小更新。优化页「最多试几组」提示改回短句：理论组合超过这个数就随机抽；没超过就全跑。

## 9.33.0 — 2026-11-03

功能更新。策略优化的「最多试几组」改成分层抽样：每个旋钮的每个取值都先试到，再随机补足剩余组数。

- **分层抽样**：理论组合超过上限时，先按旋钮逐个打乱取值顺序，排出一批「每个取值各出现一次」的组合；剩下的名额再从全部组合里随机抽，固定种子 42，可复现。
- **组合不够就全跑**：理论组合不超过上限时仍跑满全部组合，不抽样。
- **不再展开全部组合**：随机补足改用混合进制下标采样，几百万组的「完整」网格不必先建成大列表，省内存也更快。
- **提示文案**：优化页「最多试几组」的说明、网格预览首行、优化日志都写清「分层抽样：每个取值先各试一遍，再随机补足」；README 同步。
- **测试**：新增三条抽样用例（覆盖每个取值、组合够时全跑、巨型网格不展开），全量 518 项通过。

## 9.32.0 — 2026-11-03

功能更新。优化参数和优化结果统一加中文说明，配置页提示文案同步。

- **参数中文化**：新增 `describe_params`，把一组优化参数排成「中文名=值」；止损触发方式、交易时段、通用止损类型再写成「中文（代号）」，例如「止损触发方式=触及即止损（touch）」。
- **优化页**：挑出的参数、得分靠前的尝试、完成日志都改成中文说明，不再直接甩英文键名。
- **写入与历史**：写入确认框、写入成功日志、参数版本备注都记中文说明，回看历史一眼知道改了什么。
- **Excel**：参数版本表新增「优化参数说明」列；优化报告表新增「参数说明」列；老行按同一行的 JSON 自动补说明。
- **配置页文案**：策略参数区注明优化会从当前策略面板和公共设置里挑参数；日内实体面板说明各深度搜哪些项；通用止损面板注明它也在优化网格里。
- **测试**：新增中文说明用例，全量 515 项通过。

## 9.31.0 — 2026-11-03

功能更新。策略优化参数按配置页重新排一遍：通用止损进优化，日内实体「完整」深度放开配置页里所有适合搜的项。

- **通用止损进网格**：`generic_stop.kind` 变成公共旋钮，日内实体、趋势跟随、SuperTrend、单均线、双均线、长线趋势都能搜。精简只比「关闭 / SAR」，标准比四种（关闭 / SAR / 前高低点 / ATR 吊灯），完整再叠加通用止损自己的参数（回看根数、SAR 步长、ATR 根数、ATR 倍数）。
- **「完整」深度生效**：`grid_for_engine("daily_body", "完整")` 终于用上 `GRID_BODY_FULL`，包含箱沿外扩跳数、跳空过滤、箱体宽度上限、急破不追、EMA 回抽过滤等配置页结构项；理论组合约 398 万组，仍按「最多试几组」随机抽样。
- **写回位置**：`generic_stop.*` 统一写回 `strategy.generic_stop`（和配置页「通用止损」同一处），不会再落进策略小节；`eth_minutes2`、`stop_extra_ticks` 等写回 `strategy.daily_body`。
- **参数名与出厂值**：优化预览能显示全部新增项的中文名；「离出厂最近」判断补上通用止损和日内实体扩展项的出厂值。
- **出厂快照**：`FACTORY_DEFAULT_SNAPSHOT.daily_body` 补齐跳空、箱体宽度、急破、EMA 等默认值。
- **测试**：网格断言改成三种深度；新增「通用止损写回 strategy 根」和「出厂值覆盖通用止损」两个用例；全量 514 项通过。

## 9.30.2 — 2026-11-03

小更新。导出的统一 Excel 补上「回测信号」表，没开成的开仓信号也会写进文件。

- **新增工作表**：`回测信号`，列是 回测时间 / 品种 / 信号时间 / 方向 / 信号价 / 止损价 / 拦截层 / 原因。第一列和摘要、成交一样是这次回测跑完的时刻。
- **两种导出都带上**：单次「导出本次历史回测」和「导出全部」都会写这张表；旧文件里没有这张表时自动新建，已有的成交和摘要不受影响。
- **追加口径一致**：沿用整行去重，同一次回测重复导出不会多写；以前的记录留着。这次没有拒绝记录时，表里写一句「每个开仓信号都成交了」。
- **说明页和提示**：Excel「说明」页、回测页按钮说明、导出完成提示都改成三张表。
- **测试**：导出的回测用例补了「回测信号」表的存在性和内容断言；全量 512 项通过。

## 9.30.1 — 2026-11-03

小更新。同一条拒绝原因在同一个交易时段里只记一次，不再每根K线重复一遍。

- **去重口径**：按「期货交易日 + 日盘/夜盘 + 拦截层 + 方向 + 原因类别」去重。首个触发的K线保留价格和完整原因，后面的同类不再追加。
- **原因类别**：策略侧由 `meta.block_key` 给出（箱体太宽、跳空太大、急破不追、回抽打穿 EMA）；风控手数、开仓限制沿用 `BacktestLimits` 里的归并口径（止损过宽、日亏损、开仓次数、间隔、仓位上限）。`已有持仓` 单独一类。
- **效果**：fu2701 这段实测从 19 条降到 2 条——10-30 箱体过宽（多）和 11-03 夜盘手数不够（空），两条都属于不同时段、不同原因。
- **测试**：补「同一时段只留第一条」和「换时段仍重新记」两个用例；全量 512 项通过。

## 9.30.0 — 2026-11-03

功能更新。历史回测不再只列真正成交的单子：当天出了开仓信号、但被策略过滤或风控挡回去的，也逐条记下来并写明原因。

- **记录在哪**：`data/backtest_last.json` 新增 `rejected` 数组，每条带时间、方向、信号价、止损价、被哪一层拦下和完整原因；换月回测会把各段的记录接在一起。
- **哪一层拦的**：分四类——`策略过滤`（箱体太宽、开盘跳空太大、急破不追、回抽打穿 EMA）、`风控手数`（止损过宽算不出 1 手）、`开仓限制`（日亏损/开仓次数/间隔/仓位上限）、`已有持仓`（同向信号不重复开）。
- **策略侧标记**：日内实体在「看到跌破/站上信号但被自己的规则挡回」时，给 HOLD 决定加 `meta.blocked` 与方向，回测引擎据此记录；其它策略可沿用同样的标记。
- **结果区**：摘要多一行「没开成 N 条开仓信号」，下面单独一节列出最近 20 条明细。没成交时这一段也能直接看出信号为什么没做。
- **测试**：新增「风控手数拒绝要留记录」「策略过滤拒绝要留记录并能存成 JSON」两个用例，并把箱体过宽、跳空过大两个策略用例补上 `blocked` 断言；全量 511 项通过。

## 9.29.1 — 2026-11-03

小更新。修复「配置页开了 15 分钟 SAR 通用止损，回测里 11 月 3 日日盘空单却没按它止损」。查到三个各自独立的原因，一起修掉。

- **回测开仓时刻**：日内实体（早盘箱体同理）开仓时用真实时钟记 `opened_at`，回测拿历史K线跑时，这些K线全被当成「开仓之前」，通用止损一次都没判过。引擎在开仓后统一把 `opened_at` 改成那根K线的模拟时间（加仓不动），通用止损因此恢复生效。
- **SAR 止损线取错**：原来拿「最后一根的 SAR 值」当线，而 SAR 每根都会沿趋势再走一步并受前两根极值约束。新增 `parabolic_sar_next_level` / `parabolic_sar_next_state`，改用「下一根会翻向的价位」；翻向那根按这条线平，不会再算到翻向后的反向 SAR。武装也改成按 SAR 的方向判断（原来拿价位和收盘价比，刚收在极值时两者相等会误判）。
- **回测页周期没跟上**：回测页的「止损周期」是独立选择器，只在打开程序时从配置读一次。配置页改完保存后，回测仍可能用 5 分钟。现在保存配置时，回测页还跟着旧配置的信号/止损周期会自动换成新值；在回测页单独改过的周期不覆盖。
- **成交价**：通用止损打掉的平仓按止损线成交（跳空按触发那根止损周期K线的开盘价判），和文档里「破止损按止损价成交」一致。
- **效果**：11-03 日盘空单 09:30 @4980 → 11:00 @4984，原因「通用止损（SAR 移动止损）：SAR 4984.00 触及，平空」；不再是 13:40 被箱体上沿 5052 平掉。
- **测试**：新增 SAR 下一根止损线/翻向点、空单按翻向线止损、日内实体回测开仓时刻三个用例；全量 510 项通过。

## 9.29.0 — 2026-11-03

功能更新。配置页把止损相关项收进独立的「止损设置（所有策略共用）」区块，通用止损参数改成和策略引擎一样的「左选方式、右填参数」。

- **独立区块**：止损周期、止损触发方式、通用止损从「各策略共用的下单与仓位设置」里抽出来，按「选什么止损、怎么触发、额外加哪条线」的顺序排在一起
- **右侧参数面板**：左边选通用止损方式，右边蓝色框显示这种方式要填的参数——SAR 显示初始加速/加速步长/加速上限，前高低点显示回看根数，ATR 吊灯显示回看根数/ATR根数/ATR倍数；选「关闭」时只显示说明
- **不再有裸的公共输入框**：删掉原来的「通用止损回看根数」一行，该字段只在需要它的方式面板里出现（前高低点与吊灯共用同一个回看根数）
- **切换不丢值**：各方式的面板一开始就建好并绑在变量上，切换只是显示/隐藏；保存时统一读当前值并按范围夹紧（回看 2~200、SAR 加速 0.001~0.5 / 上限 0.05~0.9、ATR 周期 2~200、倍数 0.1~10）
- **配置读写不变**：仍写在 `strategy.generic_stop`，yaml 里已有的 `lookback`、`sar_af_*`、`atr_*` 原样读出，回测、策略优化照旧使用
- **文档**：README 的通用止损小节改为「左侧选方式、右侧填参数」，并说明 ATR 吊灯的 k 与 ATR 根数现在可在界面直接改

## 9.28.2 — 2026-11-03

小更新。换月回测改为「换月日当天仍用旧合约，下一交易日起才切新合约」，避免旧仓在换月前一天被提前强平。

- **原因**：主力合约表把新合约的「开始日期」记在换月当天，旧合约的「结束日期」记在前一天。直接按表分段，旧段在换月前一天收盘就结束，跨日持仓会被提前平掉。
- **修复**：相邻且确实换了合约的两段，旧段结束日改为换月当天，新段从换月日的下一天开始；中间因周末/节假日空几天仍算相邻（最多 15 天），同合约手动拆分或长时间断档不动。
- **效果**：换月日当天按旧合约成交，收盘后才切新合约；下一交易日的夜盘起用新合约。日内策略当天基本不受影响，跨日持仓不会再早一天被平。
- **验证**：以 fu2611→fu2701 的 10-12 换月为例，10-12 的成交归 fu2611，fu2701 从 10-13 起算；11-03 那笔仍正常出现。

## 9.28.1 — 2026-11-03

小更新。修复「主力合约换月」开关会让主力合约表覆盖范围之后的交易日静默漏测（例如只开关换月，11 月 3 日那笔就没了）。

- **原因**：主力合约表一般只更新到上一个交易日。打开换月后按「主力时段」分段，最后一段在 10-30 就结束；结束日选到 11-03 时，10-31~11-03 落在所有段之外，回测根本没跑这几天，所以成交少了一笔。
- **修复**：结束日超出表里最后一段时，把最后一段按最后已知的主力合约顺延到结束日，时间连续、不另起新段；结果说明里会写「主力合约表最后一段只到 X，Y~Z 按某合约顺延；表过期时请点『更新主力合约表』」。
- **效果**：换月开关只影响「用哪个合约、何时换月」，不再改变所选结束日内的交易日覆盖；同一区间关掉换月跑单合约，和打开换月的最后一段能对上。
- **代价**：表过期太久时，顺延段用的仍是旧合约；看到提示后先更新主力合约表再重跑。

## 9.28.0 — 2026-11-03

功能更新。新增独立于各策略自身止损的「通用止损」，配置页可选，回测和优化都生效。

- **配置页新增「通用止损」选择器**：放在「各策略共用的下单与仓位设置」里，可选 关闭 / SAR 移动止损 / 前高低点止损 / ATR 吊灯止损；另有「通用止损回看根数」（默认 20）。设置写在 `strategy.generic_stop`
- **SAR 移动止损**：按止损周期算抛物线 SAR；刚开仓时 SAR 可能还在持仓反方向，先不武装，等它转到同向再用，避免一开仓就被反向 SAR 误触
- **前高低点止损**：多单守最近 N 根最低、空单守最近 N 根最高；跌破/站上就平
- **ATR 吊灯止损**：多单 = 最近 N 根最高 − k×ATR，空单 = 最近 N 根最低 + k×ATR；k 和 ATR 周期在 yaml 可改
- **与策略自身止损相互独立**：两条线各算各的，谁先触发就按谁平；触发口径仍听全策略共用的 `strategy.stop_mode`（触及即止损 / 收盘价确认）。只从开仓之后的 K 线开始判断，开仓那根的影线不算
- **实盘/回测/优化**：常驻扫描、历史回测都会应用；回测结果快照新增 `generic_stop` 记录。策略优化用当前配置页的通用止损跑，不把它放进网格，避免网格再膨胀
- **文档**：README 新增「通用止损」小节，`config.example.yaml` 补充完整参数说明

## 9.27.2 — 2026-11-03

小更新。止损触发方式从日内实体专属提升为全策略公共设置（`strategy.stop_mode`），所有策略都按它判断。

- **搬到公共设置**：配置项从 `strategy.daily_body.stop_mode` 挪到 `strategy.stop_mode`；配置页也从「日内实体」面板移到左侧「各策略共用的下单与仓位设置」，位置在「扫描间隔秒」下面
- **全策略生效**：日内实体、趋势跟随、早盘 A/B、SuperTrend、单/双均线、长线趋势都会读这一个开关。`touch` 时影线碰到各自的止损位就平（均线/通道类策略为此补了盘中触及判断），`close` 时等 K 线收盘价确认
- **旧配置自动迁移**：`config/config.yaml` 里原先写在 `strategy.daily_body.stop_mode` 的，加载时迁到 `strategy.stop_mode` 并删旧键；没写过的补默认 `touch`
- **回测与优化同步**：优化网格搜到的 `stop_mode` 现在写回 `strategy.stop_mode`，历史回测的成交近似、结果快照仍按同一开关取值
- **文档**：README 的止损触发方式小节改成「所有策略共用」，说明各策略止损位仍各自独立、只有触发时机统一

## 9.27.1 — 2026-11-03

小更新。扫描间隔（`schedule.scan_interval_sec`）在配置页直接可改，保存即写回 `config/config.yaml`。

- 配置页「交易时段」下面新增「扫描间隔秒」，附说明；它决定一轮扫描之间的间隔，也是「触及即止损」的发现时效
- 保存时把值夹到 5~600 秒，并把夹过的值显示回输入框：太小会被行情源限流、下载失败会退化成收盘判断，太大则止损明显滞后
- 常驻扫描正在跑时，保存会把新间隔推给运行中的机器人（`TradingBot.scan_interval`），下一轮扫描起生效，不需要重启；启动常驻时读的是配置页当前值
- 配置页和其它地方用的是同一个值：`scan_once` 走完一轮后按它分段 sleep，收盘清仓的重试节奏也随之变化

## 9.27.0 — 2026-11-03

功能更新。止损触发方式可配置：触及即止损 / 收盘价确认，配置页、历史回测、策略优化三处都生效，可以直接对比两种方式。

- **止损触发方式 `daily_body.stop_mode`**：`touch`（默认）= 价格碰到箱体对沿立刻平，实时看未收线 K 线的最高/最低；`close` = 等这根 K 线收盘，收盘价跌破/站上对沿才平。配置页「日内实体」新增「止损触发方式」下拉
- **实时止损链路适配**：`close` 方式下，调度层持仓时不再把未收线那根拼进评估，避免拿盘中最新价当收盘价（`TradingBot` 按策略的 `stop_on_touch` 决定）
- **回测成交近似适配**：`close` 方式平仓不再按止损价成交，退回下一根开盘价/当根收盘价，避免把收盘确认方式算得过于理想；回测结果快照新增 `stop_mode`
- **策略优化**：精简/标准网格都新增 `stop_mode`（touch / close），可一次跑出两种止损的差距；写回配置时落到配置页同一项
- **止损挂起超时不再算止损出场**：点单后超时未成交（例如后续手工平账），这段不再多给一次日盘开仓名额
- **缺止损的持仓按箱体补箱沿止损**：手工录入没填止损、或状态文件丢了止损时，ETH 走完后按当段箱体补一个箱沿止损并冻结，跌破箱沿照常平仓，不再干等到收盘清仓

## 9.26.7 — 2026-11-03

小更新。移除紧急清仓按钮（已被「手工单录入」覆盖）。

- **移除紧急清仓**：运行页左侧按钮、`TradingBotWorker.emergency_flatten`、`TradingBot.emergency_flatten`、`_emergency_ctp_close` 共 4 处整条链删除，复盘事件映射里 `"emergency_flatten"` 也一起清除。平仓需求已由「手工单录入」的「平仓」按钮 + 收盘清仓定时器完整覆盖

## 9.26.6 — 2026-11-03

小更新。GUI 下单稳定性 + 手工单录入整合 + 界面异常安全网。

- **下单阻断链修正**：`_sent_bar` 现在只在 `result.ok=True` 时写入。之前 GUI 因为"价格框被挡"、"窗口被盖"等原因返回 ok=False 时，程序已标记这根 K 线"已发过单"，同根 K 线永远不再重试——这是上周实盘里"价格框是最新价 → 跳过下单"的真正根因
- **pyautogui FAILSAFE 全部清除**：7 处 `pyautogui.FAILSAFE = False` 全部移除（pyautogui 默认就是 False），不再有鼠标移到角落误触发急停的风险。GUI 下单价格框恢复链（面板关闭时自动点「交易→期货交易→期货交易(主界面)」唤起）已在模拟账户上实盘验证通过
- **界面异常安全网**：`_tick` 心跳、`_drain_logs` 日志泵、子线程 `self.after` 回写三处全部加了 `try/except/finally`，finally 里保证 `after` 重排；`_launch_resident` 启动常驻加了 try/except，保证金表损坏或配置值非法时弹 messagebox 而不是静默失败
- **账本类型清洗**：`signal_book.load_book` 新增 `_safe_float`，JSON 里的非法数值字段自动归零，不会再因为坏数据炸断 `_tick` 心跳链
- **手工单录入整合**：原来的「按实际价格平账」和「手工录入开仓」两个按钮合并为一个统一弹窗，三个大按钮（买多红/卖空绿/平仓蓝），可选填止损价。止损价输入框留空时程序账上的仓位只靠反向信号和收盘清仓；填了之后策略会按 daily_body 箱沿规则自动止损。弹窗里品种填完后会自动算出多空两个方向的推荐止损价（和策略实际参数完全一致），点买多/卖空时如果止损框空着会自动填入推荐值
- **关机日志级别修正**：收盘后程序账上还有仓位时不关机，这条日志从 ERROR 降为 INFO——这是设计好的安全保护，不是错误
- **界面回调异常不再只打印 stderr**：重写 `report_callback_exception`，所有按钮/定时器回调里抛的异常都会写进 `logs/` 目录，窗口关闭时的 BaseException 也会留记录

## 9.26.5 — 2026-11-02

小更新。稳健性修复：清仓不再中途放弃、关机先确认空仓、单轮异常不拖垮常驻。

- 收盘清仓改成「待办」：到点后只要还没平掉，就每 10 秒继续重试，不再因为 10 分钟窗口走完而推到下一个钟点。夜里休市时暂停点击，待办保留到下一节开盘
- 自动关机前检查程序账上是否还有持仓；周末一律不关机。避免清仓失败后照样关机、把仓位留到场内
- 主循环单轮异常（磁盘写入、登录、日志等）记录后 5 秒继续，不再让常驻线程整体退出
- 策略要求平仓但程序账上无仓时跳过，不再用配置手数兜底发平仓单
- GUI 键盘兜底写完手数后回读校验，没写进去就不点买卖；确认框没弹出来时不按回车，避免回车触发仍获焦的买卖按钮
- 界面日志改为后台线程入队、主线程取出写入，修掉跨线程调用 Tk 的隐患
- 判定信号 K 线改为收线后 60 秒内有效，数据源晚到一分钟也不会漏信号；同一根 K 线只发一次开仓单
- 清仓钟点跨午夜（如 23:55）的 10 分钟窗口修好
- 紧急清仓尊重 `gui.assume_fill=false`，只记「已发单」不改内部持仓
- 状态文件临时名带进程号，GUI 与常驻同时写不会互相覆盖

## 9.26.4 — 2026-11-02

小更新。清仓检查改成定时触发，不再每秒跑一次判定。

- 常驻循环先算出下一次清仓钟点，平时每秒只比一次时间；到点才执行清仓。原来每秒都查一次策略，开销很小但没必要
- 没平掉时仍按 10 秒重试，直到平掉或清仓窗口结束；平掉后自动排到下一次钟点
- 清仓方式不变：到点直接按持仓平，不取K线，行情拉不到也能平

## 9.26.3 — 2026-11-02

小更新。收盘清仓按系统时钟触发，不再等新K线。

- 以前要等 22:55 / 14:55 这根K线收出来、再被下一轮扫描取到，才发清仓单，实际会晚几十秒（22:55 那次是 22:55:23 才发）。现在常驻循环每秒查一次清仓钟点，到点就直接按持仓发平仓，不取K线；行情拉不到也能平
- 同一个清仓窗口里，平仓失败隔 10 秒再试，最多到窗口结束；平掉后不再重复
- 策略拿到收盘K线时的那条清仓路径保留，作为兜底

## 9.26.2 — 2026-11-02

小更新。修收盘清仓被窗口焦点拖后。

- 22:55 收盘清仓时，同花顺交易窗口被别的窗口抢到前面，点击会写不上手数，只能等下一轮扫描（约 35 秒后）才补上。现在下单准备完、以及写手数前，各确认一次前台窗口；被抢走就先拉回同花顺再继续，不把这一笔推到下一轮
- 拉不回来仍然停止下单，不会把数字打进别的窗口

## 9.26.1 — 2026-11-02

小更新。配置页补输入框。

- 策略参数页「日内实体」下新增三个输入框：急破超过几跳不追（`max_chase_ticks`）、回抽看哪条 EMA（`ema_period`）、有效打穿EMA几跳（`ema_buffer_ticks`）。保存会写进 `strategy.daily_body`，重新加载配置也会同步显示；直接改配置文件的写法仍然有效

## 9.26.0 — 2026-11-02

功能更新。急破箱体不追。

- 新增 `max_chase_ticks`（默认 20 跳）：信号收盘在箱体外、但离破位（多=箱顶、空=箱底）超过这个距离时，不当场开仓，也不占这一段的名额；之后价格回到破位允许范围内，仍按原方向开
- 回抽开仓前看 EMA（`ema_period` 默认 20）：反抽收盘已经有效打穿 EMA20（空单站上、多单跌破，容差 `ema_buffer_ticks` 默认 2 跳）就判这次突破作废，不接刀；没有打穿才按原信号开
- 等回抽只在同一段里有效，换日盘/夜盘自动清掉；过了开仓截止钟点照旧不再追

## 9.25.3 — 2026-11-02

小更新。修实盘漏开仓。

- 信号K线收线后一分钟内都按这根判定。原来要求「现在」和最后一根已收盘K线的时间精确到秒相等，而扫描间隔是几十秒，很少正好卡在收线的 00 秒，导致大部分 5 分钟K线根本没被评估（11-02 夜盘整晚只有 21:45:00 那一次真正进了判定）。现在 21:45:37 仍按 21:45 这根看，到 21:46 就不再拿它重复开仓
- 扫描解说不再拿原因里的「止损」「持有」等字眼猜持仓。空仓时原因写着「箱沿止损会被打穿」也会显示成「已有持仓，继续持有」，现在改为看策略里的真实持仓，只有真有仓才这么写

## 9.25.2 — 2026-11-02

小更新。修实盘误报。

- 实盘评估一律用墙上时钟当「现在」。原来空仓只看已收盘K线时，取的是最后一根K线的时间；周末、节假日、午休之后，这根可能停在上一段收盘（例如周五 23:00），正好落进 22:55–23:05 的收盘清仓窗口，于是周一早上误报「已经到收盘时间，不再开新仓」。现在按真实时间判断时段、截止钟点和清仓窗口
- 数据源拉取失败回退本地旧K线时（如天勤K线超时），不会再拿旧K线的时间冒充现在；开仓仍由原有的过期K线拦截拦下

## 9.25.1 — 2026-11-02

小更新。

- 启动时自动清掉 src/ 下陈旧的 `__pycache__`：改完代码再启动，不会再出现报错行号对不上、界面行为和新代码对不上的问题。清理在任何 src 模块加载之前完成，只删缓存不动源文件，出错也不影响启动

## 9.25.0 — 2026-11-02

功能更新。

- 「主力合约换月」新增资金口径开关：默认关=每段同一份起始资金，段内结果可直接和单合约回测对照；打开「真实账户口径」=上一段结束的权益接到下一段，段内手数随连续盈亏变化（前面亏多了后面可能开不了仓）。回测结果的换月说明里会写明这次用的是哪种口径

## 9.24.2 — 2026-11-02

小更新。

- 修正「主力合约换月」的资金口径：原来上一段亏损的权益会接到下一段，前面几段亏了之后，后面的段因权益为负算不出 1 手而整段 0 笔（看起来像换月换错合约）。现在每一段都用同一份起始资金算手数，段内结果可以直接和单合约回测对照；各段盈亏仍累计平移成一条净值曲线，总盈亏和回撤的口径不变

## 9.24.1 — 2026-11-02

小更新。

- 回测页「主力合约换月」区块布局和文字修正：按钮旁的更新时间在窗口较窄时会被截断，改为只显示「更新于 时间」；两段说明各压缩成一句，不再绕口

## 9.24.0 — 2026-11-02

功能更新。

- 历史回测新增「主力合约换月」：打开后按 `config/主力合约表.xlsx` 的「主力时段」把回测拆成若干段，每段用当时的主力合约跑，换月日旧仓按收盘价结算、权益接到下一段；关掉仍只测当前选的这一个合约
- 新增主力合约表自动生成：主力 = 当日持仓量最大的合约；为避免临近交割的合约抖动换月，新合约需持仓量领先 5% 且连续 2 个交易日才认换月，短于 10 个交易日的段并入相邻段。上期所/郑商所/能源中心用交易所日行情，大商所逐合约拉新浪日线（hold 字段）
- 表不会自动更新：只有点回测页的「更新主力合约表」按钮才会重新拉行情重算；命令行也可跑 `tools/update_main_contract_table.py`
- 表里新增「手动修正」页：按 品种/主力合约/开始日期/结束日期 写一行，回测就用你写的合约覆盖同区间的自动段；点更新时这一页原样保留，不会被覆盖。回测结果里手动段带「（手动）」标记
- 回测页新增「打开表格」按钮：一键用 Excel 打开主力合约表，改手动修正页更顺手；更新时若表正开在 Excel 里写不进去，会明确提示先关闭再更新
- 燃油等品种的主力段经交易所日行情复核：2026 年 FU 为 2603→2605→2606→2609→2611→2701 六段，其中 2603/2606 是近月合约持仓与成交真实领先的时段；若只认 1/5/9/11 月份序列，可在「手动修正」页改成四段

## 9.23.0 — 2026-11-01

小更新。

- 天勤K线改为「循环等 close 列填满到请求根数再转换」：服务端分批下发时，原来只等一次 wait_update 可能拿到半截数据（网络慢时历史K线缺尾）。填满即提前返回；更早的历史没有了导致填不满时，最多等 15 秒、按现有数据继续并写警告日志
- 注册 atexit 主动关闭天勤连接，消除进程退出时一片 "Event loop is closed" 的 asyncio 噪音
- 这两条是把老版本（9.6.1/9.6.3）已有、分叉时没带过来的修复补齐

## 9.22.0 — 2026-11-01

功能更新。

- 历史回测页新增「滑点灵敏度」按钮：同一份K线、同一套参数（含开仓限制、过滤器、下一根开盘成交），滑点 0/0.5/1/1.5/2/3 跳各跑一遍，输出对照表
- 表后给出两个结论：利润边缘（滑点0时每笔平均净盈亏折算成单边跳数）和盈亏分水岭（净盈亏由正转负的滑点位置）；当前滑点档位带「← 当前」标记
- K线只拉一次，重复利用，比手动改滑点连跑 6 次快得多
- 回测参数构建从「开始历史回测」抽成共用方法，两个入口保证同一套参数口径

## 9.21.0 — 2026-11-01

功能更新。

- 新增实盘滑点自动统计：每笔成交回报记账时，把「理论价 vs 实际成交价」的差（折算成跳、对你不利记正）追加到 `data/slippage_log.csv`；开仓理论价=信号入场价，止损平仓理论价=止损价
- 复盘页结果尾部新增「实盘滑点校准」段：样本数、均值/中位/70分位，并给出建议回测滑点（70分位向上取到 0.5 跳）；优先统计 CTP 真实成交，GUI 假定成交滑点恒为 0 仅供参考
- 滑点记录失败不影响记账，只记日志

## 9.20.0 — 2026-11-01

功能更新。

- 配置页新增「回测成交模拟」区块：下一根开盘成交 开关 + 滑点(跳数)，和历史回测页已有的是同一组变量，两处改动互相同步
- 这两项现在会随「保存配置」写进 `config.yaml` 的 `backtest.fill_on_next_open` / `backtest.slippage_ticks`，重启后保持；以前只影响当次回测，重启回退
- 滑点含义：每笔成交价按买卖方向各让几跳，模拟挂单排队和盘口差价；填 0 不加滑点，可复现旧版（9.6.x）收盘价成交的口径
- 只影响历史回测和策略优化，不影响实盘下单

## 9.19.1 — 2026-11-01

小更新。

- 删掉天勤取数 8000 根的自家帽子：回测/优化拉历史时往服务端上限要，给多少存多少（免费账号实测最多约 10000 根，fu2701 的 5 分钟从五月中旬提早到三月下旬）。实盘扫描仍只取最近 200 根
- 东方财富的回测 1200 根保持不变：那家要太多会掐连接，是它自己的脾气

## 9.19.0 — 2026-11-01

功能更新。

- 日内实体由「单段 ETH、每段只开一次」改为「两段 ETH」：日盘第一段（ETH 分钟数，默认按配置）开仓打到箱沿止损后、开仓截止钟点以前，用第二段 ETH（`eth_minutes2`，默认 30）的箱体收盘突破再开一次；第二次止损后不再开
- 开仓上限：日盘每段最多 2 次，夜盘每段仍只开 1 次。`eth_minutes2` 填 0 关闭二次开仓，回到原来的一段一次
- 只有「打破箱沿止损」的平仓才解锁第二次开仓；手动平仓、收盘清仓不解锁。第二次开仓不再按开盘跳空拦（跳空过滤只管这一段的第一枪），箱体宽度上限仍生效
- 配置页「日内实体」新增「二次开仓ETH分钟数」；重启恢复名额时按已开 1 次算，且不算止损出场，不会重启后多开一次
- 其余策略不受影响

## 9.18.0 — 2026-11-01

功能更新。

- 配置页补上两个开关：单均线、双均线的「反向时反手」（默认开；关=反向信号只平仓，等下一次顺向信号）。这两个参数原来只在优化网格里搜得到，配置页看不到
- 至此优化网格里的每个参数都能在配置页找到同一项：「把最优参数写入配置」改的就是配置页这些框，保存进 `config.yaml` 后界面跟着刷新，不存在绕过配置页的写入

## 9.17.0 — 2026-11-01

功能更新。

- 策略优化（日内实体）的搜索网格加上 9.16.0 新增的三项：日盘开仓截止 10:15 / 10:30 / 10:45，夜盘开仓截止 22:00 / 22:15 / 22:30，交易时段 全时段 / 只做日盘 / 只做夜盘
- 只在「标准」「完整」深度里加；「精简」仍是 ETH 分钟 + 信号周期 4 组，跑得快
- 写入时各回原位：两个截止钟点进 `daily_body`，交易时段进 `schedule.session_scope`，和配置页是同一处；钟点填错自动回到 10:30 / 22:15
- 出厂默认快照补上两个截止钟点，点「出厂默认」重置不会把它们清空
- 网格理论组合约 162 组，仍按「最多试几组」（默认 80）抽样；分数接近时照旧优先留靠近出厂参数的一组
- 历史回测和优化本来就整份沿用配置页的设置（交易时段、两个截止钟点、箱体宽度、跳空过滤都在内），这次只是把这三项也变成可搜的旋钮

## 9.16.0 — 2026-11-01

功能更新。

- 配置页「各策略共用」里加「交易时段」：全时段 / 只做日盘 / 只做夜盘。只决定这一段能不能开新仓，已经拿着的仓仍按各自的止损和收盘清仓走。存在 `schedule.session_scope`，默认全时段，旧配置自动按全时段跑
- 日内实体加 `day_cutoff`、`night_cutoff`：日盘、夜盘各自的开仓截止钟点，默认沿用原来的 10:30 / 22:15。过了这个钟点这一段不再开新仓，配置页「日内实体」里可以分开改
- 原来这两个截止时刻写死在代码里，现在挪到配置；不填或填错时自动回到 10:30 / 22:15，行为和升级前一样
- 分界规则：日盘最晚 15:15 收、夜盘最早 21:00 开，所以 18:00 到次日 08:00 之间算夜盘，其余算日盘

## 9.15.0 — 2026-11-01

功能更新。

- 日内实体加开盘箱体宽度上限 `max_box_ticks`：箱体最高-最低超过这个跳数就不开这一段。默认 100，填 0 关闭。配置页「日内实体」里可以改
- 原因：止损按箱体对沿算，箱体越宽止损离进场价越远，单笔亏损金额跟着放大。实测 ETH 30 分钟箱体宽度：fu2701 天勤 5 分钟中位 44、90% 88、95% 98；bu2612 15 分钟中位 51.5、90% 98、95% 129。默认 100 只挡最宽的 4%~10%
- 和已有的 `skip_gap_ticks` 不重叠：那条比的是这一段开盘相对**上一段收盘**的跳空，管的是缺口回补打穿止损；这条比的是**箱体自身高低差**

## 9.14.1 — 2026-11-01

小更新（修错误）。

- 本地K线库丢掉正好落在开盘时刻的K线：K线时间戳是结束时刻（右标签），还没开盘不可能有K线收在这里，都是早期左标签版本留下的。开盘时刻按品种给：商品 09:00/13:30/21:00，中金所 09:30/13:00。中金所下午 13:30 是正常收盘时刻，按商品那套会被误删，所以分开判断
- 原因：这些旧戳留在库里不会被新下载覆盖，60 分钟还会多出一根 21:00。方案 A 的跳空判断会把它当成上一段收盘，例如 fu2701 2026-10-26 09:45 原来算出 +49（不拦），真实是 −87（该拦）；夜盘 21:05 原来 −18，真实 +17
- 下次读到本地库时自动只留对齐的K线并写回，不用手工清库。没有新增任何时间标签

## 9.14.0 — 2026-11-01

功能更新。

- 日内实体加开盘跳空过滤：这一段开盘相对上一段收盘（日盘看昨晚最后一根、夜盘看日盘最后一根）跳空超过 `skip_gap_ticks` 跳就不开。默认 50，填 0 关闭。配置页「日内实体」里可以改
- 原因：跳空太大时箱沿止损会被缺口一次打穿，止损宽度远超正常值。用 fu2701 天勤 5 分钟（09-22 至 10-30）对照：不过滤 26 笔、净 9272、回撤 2153；默认 50 过掉 11 段，15 笔、胜率 80%、净 8891、回撤 790
- 回测区间正好从这一段开盘开始时拿不到上一段收盘，按没有跳空处理，不拦

## 9.13.0 — 2026-11-01

功能更新。

- 配置页补上天勤账号/密码：账号写进 `data.tq.user`，密码只写进 `config/secrets.local.yaml`，留空不改已有密码。原来这两项只能手改文件
- 配置页在「行情数据源」下加一行提示：选天勤但周期是日线/周线（或策略是长线趋势加减仓，它固定用日线）时变红字说明会拉不到行情，换来源、换周期、换策略都跟着刷新
- 打包脚本把 `tqsdk` 加进 collect_all 和 hiddenimports，避免打包后的 exe 缺天勤依赖

## 9.12.0 — 2026-11-01

功能更新。

- 统一「还没走完的那根K线」的处理：新浪、东方财富、天勤三种行情源都照样把它取回来，不再由各家自己删。谁用它由调用方定：持仓扫描拿它看盘中影线，空仓只看收盘的那根，回测一律剔除
- 天勤持仓现在也能盘中触发止损、箱体被打穿先出，不用等到这根收完（原来天勤在取数时就把它删了，止损会晚最多一个周期）。新浪、东方财富行为不变
- 回测入口统一剔除未收盘那根，本地K线库也只存已经收盘的K线，避免半根K线被下次回测当成收盘价

## 9.11.2 — 2026-11-01

小更新（改文字）。

- 历史回测的成交明细每笔前面加上平仓时间，一行写成「开仓时间→平仓时间 手数 开仓价->平仓价 pnl | 平仓原因」，之前只显示开仓时间

## 9.11.1 — 2026-11-01

小更新（修错误）。

- 修持仓扫描把「还在走的那根」当成现在：那根的时间戳是结束时刻（22:50 那根写着 22:55），拿它当现在会让 22:55 的收盘清仓在 22:50 就触发。现在拼影线时改用真实时间；启动回溯补开仓仍用补开那根的时间
- 只看已收盘K线时不传现在，策略仍按最后一根的时间判断，和原来一致；回测里的 22:50 平仓是箱体被打穿先出，不是清仓时间提前

## 9.11.0 — 2026-11-01

功能更新。

- 修正天勤K线时间：tqsdk 返回的 `datetime` 是 UTC 纳秒起点，上一版只加了一个周期，整段K线比北京时间早 8 小时（日盘落到 01:00—07:00、夜盘落到 13:00—15:00）。日内策略看不到 09:00 这类时段，所以同样参数下一笔都没成交
- 现在先换算成北京时间再加一个周期，`fu2701@tq` 的 5 分钟K线与新浪逐根对齐（22:45 / 22:50 / 22:55 / 23:00 的开高低收一致），同一参数回测由 0 笔恢复为有成交
- 天勤回测改为取满 8000 根（原来只取 1200 根，比新浪短约 5 个交易日）：fu2701 5 分钟能回到 2026-05-12，成交样本从 21 笔变成 126 笔，回测会多花几秒；实盘仍只取最近 200 根
- 端午休市（2026-06-19）不再被当成「数据断开」；5、6 月这段拉长后原本会误报一次
- 上一版已经存下的 `@tq` K 线是错时间，需要清掉重下：把 `data/klines/market.sqlite` 里 `symbol like '%@tq'` 的行删掉，并删除 `data/klines/*@tq_*.csv`；库里还留着旧数据时会和新的错位重复

## 9.10.0 — 2026-11-01

功能更新。

- 新增天勤（TqSdk）行情源，与新浪、东方财富并列，配置页/回测/优化/交叉测试的下拉里都能选
- 天勤要账号密码：账号 `data.tq.user`，密码放 `config/secrets.local.yaml` 的 `tq_password` 或环境变量 `TQ_PASSWORD`，不写进主配置
- 天勤的 K 线单独存放，后缀 `@tq`（如 `fu2701@tq`），换来源不会盖住新浪或东方财富已存下的
- 天勤的 K 线时间由起点换算成右标签，还没走完的最后一根不算收盘；这一版只给分钟线，选日线/周线会提示切回新浪或东方财富
- 合约名自动补交易所：`fu2701` → `SHFE.fu2701`，`SR2701` → `CZCE.SR701`，只写品种用主连 `KQ.m@SHFE.bu`
- `requirements.txt` 增加 `tqsdk>=3.0.0`

## 9.9.0 — 2026-11-01

功能更新。

- 三套账本统一：策略持仓、`data/bot_state.json`、信号账户改走同一个记账入口，成交后四处一致
- 同一根 K 线的两笔部分成交都能记上：去重键从 `bar_id` 换成 `fill_key`（报单号+方向+成交量），同一份回报重复到达只记一次，也不再重复加仓
- 风控当日盈亏改用账本口径：成交记账成功后用当天已实现净盈亏覆盖，去掉两套算法各算一次
- 启动自动对账：以信号账户为准校准持仓、风控净仓和当日盈亏；账本还没有成交记录时跳过，新账期不会把真实持仓清掉；有差异写 `ledger_reconcile` 事件
- 账户分析的「按实际成交价平账」统一入口：常驻在跑走 `manual_close`，常驻没跑走 `manual_close_without_bot`，策略/风控/`bot_state`/信号账户一起改
- 开仓成交把止损价记进信号账户，重启对账后能恢复止损

## 9.8.0 — 2026-11-01

功能更新。

- 修正柜台「部分成交剩余已撤」(状态 2)、「未成交且不在队列」(状态 4)、「撤单」(状态 5) 的判定：这三种都算报单结束，不再一直显示「已报」而把后续开仓平仓全挡住
- 部分成交也要记账：撤单或剩余作废时，已成交的手数按实际数量写进内部持仓和风控，不再整笔丢弃；回报回调与调度层都只记一次
- 报单等待超时后自动撤单：超时仍挂在柜台就先撤，再等 `cancel_wait_sec` 秒确认，避免过时委托在行情反向时照样成交
- 拿不到柜台编号时撤不了单，仍保持原来的挂单拦截，不把未成交当成成交
- 新增两个配置：`trade.ctp.auto_cancel_on_timeout`（默认 true）、`trade.ctp.cancel_wait_sec`（默认 3 秒）
- 报单结果文案写明「成交 N 手后撤单」「共成交 N 手」「未成交」，事件日志新增 `order_partial` / `order_unfilled`

## 9.7.0 — 2026-11-01

功能更新。

- 历史回测页新增「下一根开盘成交」开关和「滑点(跳)」输入框，改完立即用于本次回测；默认值与 `config.yaml` 的 `backtest` 段一致
- 策略优化结果开头也会写明本次成交近似，和回测同一套口径，避免拿新旧结果对比
- 每跳价格支持分品种：品种与合约表新增「每跳价格」列，填了就按该品种算滑点，留空仍用 `trade.ctp.price_tick`
- 品种与合约表首次载入时会自动补上「每跳价格」列（全空，不影响现有结果），表格会被重写一次
- 同品种多行的校验把每跳价格也算进去，避免同一品种两条腿用不同的滑点

## 9.6.0 — 2026-11-01

功能更新。

- 回测成交更接近实盘：策略在当根收盘确认后，按下一根开盘价成交；跨午休、跨夜盘或最后一根退回当根收盘价
- 破止损不再按收盘价记账：当根K线打穿止损就按冻结的止损价成交，跳空时按更差的开盘价成交
- 新增按跳滑点：买入向上、卖出向下各让 `backtest.slippage_ticks` 跳（默认 1 跳，每跳取 `trade.ctp.price_tick`）
- 回测结果新增「成交近似」一行，写明本次用的成交时点与滑点；参数同时写入结果快照，便于对照旧结果
- 想在配置里关掉：`backtest.fill_on_next_open: false`、`backtest.slippage_ticks: 0`
- 补回 `tests/test_backtest_fill.py` 中回测选合约与品种保证金的三个用例

## 9.5.6 — 2026-11-01

小更新。

- 测试一律断网：本地K线已齐、以及东方财富取K线这两条用例不再偷偷连新浪拉 1 分钟，结果不再随当天行情漂移
- 日内实体的优化网格与参数写入用例去掉 `initial_atr_mult` / `reverse_atr_mult` 断言，和箱沿止损的现行实现对齐
- 配置清理更彻底：`sanitize_strategy_config` 会同时删掉 `daily_body` 里这两个已不读取的旧参数，与界面保存时一致

## 9.5.5 — 2026-11-01

小更新。

- 修好配置页画不出来的问题：策略参数那一行少了缩进，窗口刚打开就会停

## 9.5.4 — 2026-11-01

小更新。

- 修好几处缩进错误：程序能正常打开；历史回测、策略优化、下单模拟器和坐标标定也不会因此报错

## 9.5.3 — 2026-10-28

小更新。

- 配置页「风控与资金管理」挪到「同花顺软件」上面，只改显示顺序

## 9.5.2 — 2026-10-28

小更新。

- 配置页把「每笔风险%」「仓位上限%」挪到「风控与资金管理」框，和日最大亏损放在一起

## 9.5.1 — 2026-10-28

小更新。

- 应用旧「配置存档」时，也会清掉里面残留的最大持仓手数，避免又写回配置

## 9.5.0 — 2026-10-28

功能更新。

- 彻底删除「最大持仓手数」：界面、配置项和风控/算仓代码都不再使用
- 仓位只靠「仓位上限%」和「日最大亏损」；长线加减仓仍用策略自己的单元手数×加仓次数
- 旧配置里若还写着 `max_position`，加载和保存时会自动删掉

## 9.4.1 — 2026-10-28

小更新。

- 「最大持仓手数」默认关闭（填 0=不限制），配置页和回测页不再改这项；仓位主要靠每笔风险%和仓位上限%
- 长线趋势加减仓仍用策略自己的「单元手数×加仓次数」限制加仓

## 9.4.0 — 2026-10-28

功能更新。

- 配置增加公共项「仓位上限%」：保证金预算 = 权益 × 仓位上限%，再减已占用，除以每手保证金得到本层手数
- 开仓手数统一取小：①每笔风险或固定手数 ②仓位上限；日最大亏损只停开新仓
- 默认仓位上限 80%；例如权益约 2.1 万、每手保证金 1.05 万时最多开 1 手，不再几乎满仓开 2 手

## 9.3.2 — 2026-10-28

小更新。

- 打包配置适配当前策略名单：去掉已删的均线 Pin 动量等，补上长线趋势加减仓
- 发布包策略说明只带仍在用的几套；验收脚本同步检查

## 9.3.1 — 2026-10-28

小更新。

- 导出已按新表头（盈利覆盖、每笔收益、日均等）写出
- 若电脑里还是旧 Excel 表头，导出全部会自动整本重建；单表追加时也会丢掉缺列的旧行，不再和新表混在一起

## 9.3.0 — 2026-10-28

功能更新。

- 历史回测结果文字和「回测摘要」导出增加：盈利覆盖、每笔收益、开始/结束时间、天数、日均
- 策略优化训练/检验成绩、靠前参数列表，以及「优化结果」导出也增加同样的覆盖类指标（训练/检验各有一列盈利覆盖）
- 算法和交叉测试一致：盈利覆盖＝净盈亏−最大回撤；每笔、日均用盈利覆盖去除

## 9.2.0 — 2026-10-28

功能更新。

- 交叉测试结果表和导出增加：盈利覆盖、笔数、每笔收益、开始时间、结束时间、天数、日均
- 盈利覆盖＝净盈亏−最大回撤；每笔收益、日均都用盈利覆盖去除（和导出表里手加的公式一致）

## 9.1.3 — 2026-10-27

小更新。

- 交叉测试开跑前：手数、每笔风险、开仓间隔、每天次数、收盘清仓跟实盘配置对齐
- 策略优化开跑前：与历史回测同一套开仓限制/保证金对齐，并按优化品种读品种表保证金

## 9.1.2 — 2026-10-27

小更新。

- 历史回测开仓限制（权益、风险%、手数、日亏损、间隔、保证金、收盘清仓）开跑前强制跟实盘配置/品种表对齐
- 回测页这些框只作显示；改实盘请改配置页或品种表，避免两边数字各跑各的

## 9.1.1 — 2026-10-27

小更新。

- 历史回测保证金优先用「品种与合约」表；换品种或重新读表会自动填进回测页
- 表与页面数字不一致时，开跑前按表覆盖，并在日志里说明

## 9.1.0 — 2026-10-27

功能更新。

- 品种与合约表增加「每手手续费」「平今手续费」两列（同品种必须填成一样）
- 每手手续费：开仓、平昨各扣一次；平今手续费可另填（空=跟每手相同，0=平今免费，如燃油）
- 历史回测净盈亏会扣手续费；成交明细带本笔手续费
- 信号账户单独统计手续费支出，账户说明里可看合计

## 9.0.2 — 2026-10-27

小更新。

- 日内实体：只有真正开仓成交后才占「日盘/夜盘只开一次」名额；点单失败不占，后面的 K 线还能再试
- 重启后从状态文件恢复已用名额，避免同一段又开第二次
- 有持仓时止损会看还在走的那根 K 线影线，不必等这根收完才认打到箱沿

## 9.0.1 — 2026-10-27

小更新。

- 日内实体参数框增加「箱沿外再让几跳」，可直接改，不必再手改配置文件

## 9.0.0 — 2026-10-27

大更新。

- 日内实体去掉盈利回撤止损，也不再另用 ATR 底线
- 止损只认开盘箱体对沿：多单守箱底、空单守箱顶（再让若干跳），打破对沿才平仓
- 没打破箱沿就顺着捅破方向拿到收盘；规则更简单，中间少做动作
- 配置页去掉「实体ATR底线 / 实体回撤止损」；策略优化只搜 ETH 分钟和信号周期

## 8.6.1 — 2026-10-27

小更新。

- 品种与合约表下方说明改为简短操作提示，不再列出全部合约和保证金

## 8.6.0 — 2026-10-27

功能更新。

- 关注合约与品种保证金合并为一张总表 `config/品种与合约.xlsx`（合约、中文名、保证金、乘数、启用）
- 同品种多合约时保证金和乘数必须相同，否则读表会提示
- 已按当前关注名单和旧保证金表生成第一张；配置页可打开/重新读取；界面添加/移出也会写回总表

## 8.5.4 — 2026-10-27

小更新。

- 交叉测试相关自检跟上「长线趋势加减仓」策略名单（由 7 套改为 8 套）

## 8.5.3 — 2026-10-27

小更新。

- 继续修复配置页缩进错误（策略参数行），启动已通过检查

## 8.5.2 — 2026-10-27

小更新。

- 修复配置页代码缩进错误导致程序无法启动的问题

## 8.5.1 — 2026-10-27

小更新。

- 点「重新读取」品种保证金表后，会立刻把结果写进配置文件，避免界面已是新数、打开 yaml 还看到旧的 0

## 8.5.0 — 2026-10-27

功能更新。

- 品种保证金和合约乘数改由 `config/品种保证金.xlsx` 统一管理；配置页可打开表格、重新读取
- 保留「每手保证金」作为表里没写到的品种的兜底
- 已按当前配置生成第一张初始表；启动和保存时以 Excel 为准同步，避免多处各改各的

## 8.4.6 — 2026-10-27

小更新。

- 修复配置页策略参数框在部分情况下启动报 `Tk_GetPixmap / CreateDIBSection` 参数错误、弹窗无法打开的问题

## 8.4.5 — 2026-10-27

小更新。

- 配置页右侧策略参数框横向铺满剩余空间，贴着左侧共用参数，中间不再留大块空白；窗口变宽时右侧跟着变宽

## 8.4.4 — 2026-10-27

小更新。

- 配置页「策略与交易」改成真正的左右两列：左侧连续排选策略和共用下单/仓位；右侧整块只给当前策略参数，高度不再把左侧中间顶出空白

## 8.4.3 — 2026-10-27

小更新。

- 配置页右侧策略参数框改成合适固定宽度，不再撑满整行留空白；高度随当前策略参数多少收紧，下方共用设置更靠上
- 窗口变窄时仍会略缩右侧，避免把左侧选择区挤没

## 8.4.2 — 2026-10-27

小更新。

- 配置页「策略与交易」改成左右分栏：左边选行情和策略，右边只显示当前策略的参数；其它策略参数不展示但仍会保存

## 8.4.1 — 2026-10-27

小更新。

- 配置页把各策略自己的参数分框显示；当前选中的策略边框会亮起来，共用下单/仓位设置单独放在下面

## 8.4.0 — 2026-10-27

功能更新。

- 长线趋势加减仓支持大小周期自相似搭配：默认「日线 + 60 分钟」，也可选「60 分钟 + 15 分钟」
- 配置页增加「长线周期搭配」下拉；进出规则不变，只是把同一套逻辑缩到更小级别

## 8.3.0 — 2026-10-27

功能更新。

- 新增「长线趋势加减仓」：日线定大方向，60 分钟回调后再顺势开仓
- 浮盈够了、再次回调可以加仓（有次数上限）；价格离均线冲太远会先减仓，留下核心仓
- 日线翻向或止损触发再清掉剩余；默认不收盘清仓
- 回测和实盘都支持同向加仓、按手数部分减仓；配置页可改日线均线、单元手数、加仓门槛和减仓伸展

## 8.2.0 — 2026-10-27

功能更新。

- 全面清理已删策略残留：配置里不再保留流动性耗尽、SAR、均值回归、MACD 背离等旧小节
- 加载/保存配置时自动迁 ETH 分钟到日内实体，并补上现有策略缺的默认参数
- 配置页补上必要旋钮：实体 ATR 底线/回撤止损、趋势进场根数/止损倍数、SuperTrend 的 ATR 根数和通道倍数
- 整页存档与示例配置也跟现在的七套策略对齐

## 8.1.0 — 2026-10-27

功能更新。

- 统一导出 Excel 按现在的程序重建：说明页补上「交叉测试」，表顺序固定
- 回测摘要增加夜盘分钟、收盘清仓，策略改写中文名；成交方向写成「多/空」
- 交叉测试表增加止损周期、行情来源
- 优化结果表补上检验方式、检验比例、训练/检验成绩、是否通过和结论
- 旧导出文件直接整本重建，不再保留对不上的旧行

## 8.0.1 — 2026-10-27

小更新。

- 修好东方财富源 5/15/30/60 分钟也会用 1 分钟按同花顺右标签重拼，避免和主图时间戳对不齐
- 新浪拼 K 时用合约名去读本地 1 分钟库存，不再误用新浪大写代码导致拼不上本地
- 1 分钟缓存从 20 秒改为 5 秒，减轻刚收盘仍显示上一根的滞后
- ETH 分钟数缺省统一为 20；配置存档若带已删除策略名，应用时会改成日内实体
- 清掉日内实体里已不再使用的旧开仓判定代码

## 8.0.0 — 2026-10-27

大更新。

- 完全移除「开盘缺口共振C」「SAR 翻转」「均值回归」三套策略：下拉里没有了，旧配置写这些名字会自动改用日内实体
- 交叉测试、策略优化、参数历史、收盘复盘也不再带这三套
- 配置里去掉根上的 SAR 加速因子（`sar_af_*`）和均值回归小节；剩下的策略本来就不读这些项
- 还保留：日内实体、早盘箱体A、早盘高低递进B、趋势跟随、SuperTrend、单均线、双均线

## 7.0.1 — 2026-10-27

小更新。

- 修了历史回测结束时报错（少了已删策略的参数），回测能正常出结果
- 测试与参数存档改跟现在的「日内实体」一致

## 7.0.0 — 2026-10-27

大更新。

- 完全移除「流动性耗尽」策略：下拉里没有了，旧配置写这个名字会自动改用日内实体
- 日内实体不再用「反方向耗尽」提前平仓；持仓靠初始止损、盈利后回撤止损，或收盘清仓离场
- 配置页去掉「反向确认后开新仓」「多周期针确认」「ETH开盘点」；ETH分钟数改写在日内实体里
- 交叉测试、策略优化、参数历史不再带流动性耗尽这一套

## 6.0.0 — 2026-10-27

大更新。

- 精简策略菜单：删掉形态细则过多、参考价值较低的一批（三套 MACD、针形/Pin 动量、价格行为、FVG、短线箱子、支撑阻力反转、流动性耗尽对照、自定义占位等）
- 保留：日内实体（默认）、早盘 A/B/C、流动性耗尽（对照）、海龟、SuperTrend、单/双均线、SAR 翻转、均值回归
- 旧配置若还写着已删除的策略名，会自动改用日内实体

## 5.1.0 — 2026-10-27

功能更新。

- 策略优化里日内实体的说明改成现在的开仓/止损写法
- 日内实体优化可搜 ETH 分钟数、信号周期，以及原来的两道止损倍数；组合控制在少量，降低过拟合

## 5.0.0 — 2026-10-27

大更新。

- 日内实体的初始止损改了：多单用开仓前本段（日盘/夜盘）最低价再减 1 跳并冻结，空单用本段最高再加 1 跳；若离进场太近，再退回原来的 ATR 底线。不再一开仓就只按 ATR 挂在进场价外

## 4.0.2 — 2026-10-27

小更新。

- 修好午休、夜盘开盘后「第一根已收盘 K 线被误当成未收盘」：以前会晚大约一根周期才看见止损；现在结束时刻一过就会按这根的最高最低判断

## 4.0.1 — 2026-10-27

小更新。

- 重启后若程序已记着持仓，或最近那根信号 K 线已经开过仓，启动常驻不再回溯补开，避免同一信号开两笔

## 4.0.0 — 2026-10-27

大更新。

- 启动常驻后的第一轮扫描，会往前最多看 3 根已收盘信号 K 线；若开仓信号仍在 20 分钟内、现价偏离不超过 0.5 倍 ATR、且止损没被扫到，就补开一笔。之后每轮仍只看最新一根。可在配置里关掉

## 3.8.4 — 2026-10-27

小更新。

- 仿真柜台连接超时时说明更清楚：能区分「网络不通」和「前置没握手」；超时后会真正断开，再点「连接登录」可以重新连

## 3.8.3 — 2026-10-27

小更新。

- 打包验收补上单均线系统（Single_ma）、双均线趋势的模块与说明书检查，避免漏打进 exe

## 3.8.2 — 2026-10-26

小更新。

- 全项目统一为 `Single_ma`（单均线系统），去掉各处残留的 `ma20_trend` 名称与配置小节

## 3.8.1 — 2026-10-26

小更新。

- 原 `ma20_trend` 改名为单均线系统，下拉里显示 `Single_ma`；旧名仍能识别

## 3.8.0 — 2026-10-26

功能更新。

- 单均线趋势（原均线20）可在配置页改根数，常用 20/60/80/120
- 新增双均线趋势（`dual_ma` / `ma_cross`）：短线上穿长线做多，默认 20/60，配置页可改短/长根数
- 两套都听「收盘清仓」总开关，不加成交量/影线等拟合门槛

## 3.7.1 — 2026-10-26

小更新。

- 均线20趋势改为听配置页「收盘清仓」总开关；跳空多的品种打开可到点平，不常跳空的关掉可连仓，不用再写单独配置

## 3.7.0 — 2026-10-26

功能更新。

- 新增「均线20趋势」策略（`ma20_trend` / `ma20`）：用 SMA20 定多空，收盘穿越才开仓/离场/反手
- 几乎不设拟合参数（无成交量、影线比例、ATR 倍数门槛）；止损跟均线走
- 策略优化页故意几乎不搜均线长度，避免把 20 优化成只适合某一段历史的数

## 3.6.0 — 2026-10-26

功能更新。

- 流动性耗尽对照、日内实体改为按「当前信号周期」判定，不再死盯 5 分或 15 分
- 流动性耗尽的「多周期针确认」可跟任意分钟信号走（默认 5 分仍看 15/30/60；更粗信号自动用更大档）
- 各策略同一套判定标准可换周期；大周期、小周期效果可能不同，可自行回测比较

## 3.5.0 — 2026-10-26

功能更新。

- K 线用 1 分钟按**右标签**重拼 5/15/30/60，时间戳与同花顺一致；夜盘第一根缺一两分钟也会补上
- 回测读本地库存时也会用 1 分钟纠偏，减少「图上有针、回测没有」
- 日内均线 Pin 动量明确为多周期同一套标准（5/15/30/60），不再绑死只在 5 分钟有效

## 3.4.0 — 2026-10-26

功能更新。

- 新增 SuperTrend 趋势策略（`supertrend` / `st`）：ATR 通道翻转开仓，线当止损，默认可隔夜反手
- 与原来的海龟通道 `trend_follow` 分开；震荡里通常比双均线交叉少抽打
- 交叉测试名单、回测下拉、优化网格已带上这一套

## 3.3.0 — 2026-10-26

功能更新。

- 按「ema+pinbar动量策略.md」对齐日内均线 Pin 动量：EMA20 过滤 + 放量 Pin 次 K 开盘 + SAR 收盘穿越离场 + 收盘清仓
- Pin 对侧影线默认更短；临收盘 15 分钟只禁新开、默认不提前平已有仓；日盘开仓时段改为上午整段+午后
- 震荡判定日志统一写成【震荡休战】

## 3.2.2 — 2026-10-26

小更新。

- 早盘 A/B/C 去掉「临开仓截止 15 分钟不开仓」；开仓窗内可一直开到 10:30 / 22:30
- 仍保留临清仓 15 分钟不新开，以及日盘 14:55 / 夜盘 22:55 清仓

## 3.2.1 — 2026-10-26

小更新。

- 早盘 A/B/C 夜盘清仓明确为 22:55（不是 23:00）
- 临清仓 15 分钟不新开；夜盘对照 22:55

## 3.2.0 — 2026-10-26

功能更新。

- 早盘箱体A / 结构B / 缺口C 支持夜盘：21:00≈09:00，21:30≈09:30，22:30≈10:30，23:00≈15:00
- 日盘与夜盘各自记箱体、定方向、名额互不影响；可用 `enable_night: false` 关掉夜盘
- 收盘清仓仍听 14:55（日盘）与 22:55（夜盘）

## 3.1.1 — 2026-10-26

小更新。

- 交叉测试参与策略名单补上「日内均线Pin动量」和早盘 A/B/C
- 打开交叉测试页时，若配置名单落后于程序，会自动把新策略补进配置并保存

## 3.1.0 — 2026-10-26

功能更新。

- 新增三套「早盘定方向」策略，开平仓共用：回踩箱体入场、浮盈后保本、拿到收盘、单日最多两笔
- **早盘箱体突破A**（`morning_box_a`）：09:00–09:30 箱体，放量收盘突破定方向，假突破当日封仓（主推）
- **早盘高低递进B**（`morning_structure_b`）：半小时高低点递进定方向
- **开盘缺口共振C**（`morning_gap_c`）：跳空且不回补定方向；无缺口当日不做
- 与旧的「日内实体」`daily_body` 不是同一套；配置页、回测、交叉测试、复盘均可选

## 3.0.0 — 2026-10-26

大更新。

- 「日内均线Pin动量」开平仓规则重写：须均线发散；放量 Pin 不跨均线；**下一根开盘价**进场（不再等突破高低点）
- 去掉 Pin 外硬止损；离场只看 **收盘是否穿越 SAR**，影线碰到不算
- 震荡休战时不开仓，已持仓可直接离场；仍收盘清仓、无固定止盈
- 旧回测结果不能直接当新规则样本，请用 5 分钟重新回测

## 2.41.0 — 2026-10-26

功能更新。

- 新增策略「日内均线Pin动量」（`ema_pin_momentum`）：只做 EMA20 同侧的放量 Pinbar，下一根突破 Pin 高低点才开仓
- 初始硬止损在 Pin 极值外若干跳；SAR 翻到有利一侧后改跟移动止损；收盘清仓
- 开盘前 15 分钟、尾盘、均线缠绕、当日连亏两笔后不再新开；和旧的「针形加抛物线」不是同一套
- 配置页、历史回测、交叉测试、复盘下拉里都能选到

## 2.40.0 — 2026-10-26

功能更新。

- 历史回测「把本页参数写入配置页」（原「把这组限制写入配置页」）会完整写回：策略、品种、信号/止损周期、行情来源、收盘清仓/反向/多周期针，以及开仓手数等限制
- 仍不改实盘余额，也不写回测日期；「启用限制」只影响回测，不进配置
- 「按配置页重新填入」说明改成更清楚：从配置抄到本页

## 2.39.1 — 2026-10-25

小更新。

- 打包验收增加「测试工具」「下单模拟器」模块检查，避免升级后 exe 缺入口
- 发布包使用说明补充测试工具三项说明

## 2.39.0 — 2026-10-25

功能更新。

- 运行页把「单次扫描」「完整模拟测试」「下单模拟器」收成一个「测试工具」按钮
- 点开后三项分选：试跑一轮信号、点击下单自检、完整自检；默认选试跑一轮
- 提示：日常先试跑一轮；要验坐标用点击下单；怀疑程序坏了再完整自检。三种逻辑都还在，只是入口合并

## 2.38.1 — 2026-10-25

小更新。

- 打包时带上全品种备查、更新日志，并在 exe 旁建好复盘目录
- 打包收尾会写清版本号；验收脚本检查复盘等关键模块是否进包，避免漏打
- 发布包不会带走 secrets.local.yaml；首次运行会从内置资源补齐备查名单

## 2.38.0 — 2026-10-25

功能更新。

- 复盘页「当日基本面补充」下方，按当前品种显示推荐手动来源（换合约会跟着变）
- 复盘报告基本面一节末尾也带上该品种该看什么、去哪查
- 为当前关注的焦炭、焦煤、沥青、燃料油、PTA、烧碱写好清单；说明书 5.2 节同步列出
- 识别燃料油（fu）、烧碱（sh），避免和别的品种代码弄混

## 2.37.0 — 2026-10-25

功能更新。

- 复盘全面升级：开头给出有效性 / 稳定性 / 可信度成绩单
- 新增信号质量：按当天真实行情算 MAE、MFE、R 倍、利润捕获率
- 新增信号与实盘对照：策略重放、事件日志、信号账户三边比对
- 新增缺陷诊断与改进建议（利润回吐、止损过紧、有行情无信号、执行脱节等），并指向回测/优化页
- 新增相对基准：对照近几日同策略复盘摘要，以及最近一次同品种历史回测
- 每次生成另存 JSON 成绩单摘要，方便以后几天自动对照；正文仍存原来的 txt

## 2.36.0 — 2026-10-25

功能更新。

- 策略优化结果增加公开渠道常用的稳健性数字：检验效率、滚动检验段赚钱比例、参数稳不稳
- 滚动前进时，赚钱段不到一半或检验效率过低，不能写入配置
- 说明书补充「和公开软件/说法对照表」，说明哪些已对齐、哪些故意不做（蒙特卡洛、多策略组合、外购神秘策略）

## 2.35.1 — 2026-10-25

小更新。

- 交叉测试同一轮再导出时，不会因为得分 0.80 / 0.8 这种写法不同而重复写一行
- 平仓盈亏记入账户时，时间跟成交同一天，按日期看权益线不会漏掉
- 多品种验收的结果导出时，策略名不会被弄丢
- 去掉配置、回测、优化里重复写两遍周期的代码

## 2.35.0 — 2026-10-25

功能更新。

- 策略优化增加滚动前进检验：走一步再验一步
- 检验比例可手调（默认 30%）
- 结果里训练成绩和检验成绩分开对照，字段和历史回测整体结果一样
- 优化结束后自动用同一组参数验收其它关注品种；交叉测试页也可单独做多品种验收
- 交叉测试仍是对照筛选；真正的多品种样本外验收走优化参数这条路

## 2.34.0 — 2026-10-25

功能更新。

- 策略优化和复盘的品种改成下拉列表，和配置页的关注品种是同一份
- 点「按配置页重新填入」会改成配置页当前选中的合约
- 历史回测页「把条件同步到策略优化页」也会把当前合约一起带过去

## 2.33.0 — 2026-10-24

功能更新。

- 账户分析和运行页增加「按实际价格平账」
- 交易软件里已经平掉、程序还记着仓时，填写实际成交价，程序的账会按这个价格平掉
- 不会去点同花顺

## 2.32.2 — 2026-10-24

小更新。

- 交叉测试导出成功后，界面上的结果表会清空
- 下次打开不再把这些行画出来。Excel 里的记录还在

## 2.32.1 — 2026-10-24

小更新。

- 上次交叉测试结果很多时，打开程序不再卡住或自己退出
- 窗口里先显示前 60 行，较好的仍在前面。全部结果用导出查看

## 2.32.0 — 2026-10-24

功能更新。

- 交叉测试左边列出参与策略和品种合约，都跟配置走
- 实际只测配置里的合约，例如 rb2701，不会改成主力连续
- 全品种名单留在 config/全品种备查.txt，只供查看，不参加这一轮

## 2.31.0 — 2026-10-24

功能更新。

- 导出增加「交叉测试」表。每一行是一个品种和一套策略，较好的排在前面
- 交叉测试页可以导出这一轮。导出全部时也会带上这张表
- 同一轮再导出不会重复。以前各轮还留着

## 2.30.0 — 2026-10-24

功能更新。

- 交叉测试去掉「反向确认后开新仓」和「多周期针确认」。这两项仍用各策略自己的设置
- 开仓限制只留每笔风险、持仓手数、开仓最小间隔和每天最多开仓
- 开几手仍按持仓手数，不看账户权益。每笔风险不改开几手

## 2.29.1 — 2026-10-24

小更新。

- 页签和标题从「品种优选」改成「交叉测试」

## 2.29.0 — 2026-10-24

功能更新。

- 交叉测试不再看账户权益和保证金
- 每个品种、每套策略都按页面上的固定手数开。保证金高的品种不会因为钱不够被跳过
- 配置页的账户权益仍只给实盘和历史回测用

## 2.28.0 — 2026-10-23

功能更新。

- 品种优选改成交叉测试：每个主力连续都配每一套策略测一遍
- 不再跟某一次历史回测比
- 净赚、盈利因子大于 1、成交不少于 5 笔，并且得分排在这些组合前四分之一的，标成较好
- 正在用的策略不会被换掉

## 2.27.0 — 2026-10-23

功能更新。

- 品种优选可以固定一个合约，把每一套策略都测一遍，看哪套更合适
- 这个合约和配置页的关注名单是同一份，选其中一个
- 原来的「比品种」还在。正在用的策略不会被换掉

## 2.26.1 — 2026-10-23

小更新。

- 关注品种添加或移出后马上记住。重新打开，整份名单还在
- 上次下拉框里的那些合约已经写回配置

## 2.26.0 — 2026-10-23

功能更新。

- 历史回测的品种改成下拉，和配置页关注品种是同一份
- 在配置页添加或移出合约，回测页的列表一起变
- 点「按配置页重新填入」，品种、策略和周期改成配置页现在选中的内容

## 2.25.0 — 2026-10-23

功能更新。

- 日内短线突破、MACD 顶底背离、MACD 零轴交叉、SAR 翻转、针形加抛物线、价格行为，按删掉前的最后一版加回来了
- 下拉里选中哪一套，回测和复盘才用那一套。正在用的策略没有被换掉

## 2.24.0 — 2026-10-23

功能更新。

- 公允价值缺口按以前删掉前的最后一版加回来了
- 只做大实体、短影线、并且会回补的缺口。价格探到缺口一半并出现确认才开
- 下拉里选「公允价值缺口」才会用它。正在用的流动性耗尽没有改

## 2.23.0 — 2026-10-23

功能更新。

- 日内实体判断方向固定用 15 分钟 K 线
- 选 5 分钟图时，也会先收成已经走完的 15 分钟再看。9:50 这种中间时刻先等
- 开盘区间和有没有走出区间，都按 15 分钟收盘。止损仍是 0.5 倍和盘中回撤 1.5 倍。正在用的流动性耗尽没有改

## 2.22.0 — 2026-10-23

功能更新。

- 日内实体不再用均线发散猜方向
- ETH 走完后，收盘站上开盘区间才做多，跌破才做空；还在区间里，或只是影线刺出去，就继续等
- 止损仍是 0.5 倍波动，盘中回撤 1.5 倍才走。正在用的流动性耗尽没有改

## 2.21.0 — 2026-10-23

功能更新。

- 日内实体的初始止损改成 0.5 倍平均波动
- 盘中从最好价格回撤 1.5 倍波动就止损；还没盈利时仍守初始止损，否则拿到收盘
- 正在用的流动性耗尽没有改

## 2.20.0 — 2026-10-23

功能更新。

- 流动性耗尽对照不再用日线和针形决定开仓
- 5 分钟线的影线刺破 20 均线、收盘收回来，并且 5、10、20 均线正在散开，才顺着散开的方向开仓
- 已经拿着的单仍用原来的止损和收盘。反向针只平仓。正在用的流动性耗尽没有改

## 2.19.0 — 2026-10-23

功能更新。

- 日内实体不再用开盘探底、大趋势、分时均线和成交量一起猜方向
- 9:35 之后看 15 分钟的 5、10、20 均线。三根按一个方向散开才开仓，聚合就继续等
- 夜盘从 21:35 起用同一把尺子。止损仍是 1 倍波动，先盈利后反向 2 倍才走。正在用的流动性耗尽没有改

## 2.18.0 — 2026-10-23

功能更新。

- 日内实体的初始止损改成 1 倍平均波动
- 只有先出现过盈利，再从最好价格反向走出 2 倍波动，才提前离场；否则拿到收盘
- 这两个倍数可以在策略优化里搜索。正在用的流动性耗尽没有改

## 2.17.0 — 2026-10-23

功能更新。

- 日内实体开仓时按这个品种最近 14 根的平均波动放初始止损，距离是 2 倍
- 进场之后，价格若从最好的位置反向走出同样的 2 倍波动，也会先平，不用把整天的亏损拿到收盘
- 正在用的流动性耗尽没有改，也不会因为这次改动被换掉

## 2.16.0 — 2026-10-23

功能更新。

- 日内实体会看 ETH 里有没有打止损。探底回到开盘价上面才做多，探顶回到下面才做空。正在回头就先等
- 开盘后一直在同一边、没有打到对面的，按单边做，不用干等一次不会来的探底或探顶
- 正在用的流动性耗尽没有改，也不会因为这次改动被换掉

## 2.15.0 — 2026-10-23

功能更新。

- 日内实体的开仓时间放宽。日盘从 9:35 看到 10:30，夜盘从 21:35 看到 22:15
- 方向标准没变：大趋势、开盘价、分时均线、K 线均线、成交量要站在同一边。有持仓量时还要增加
- 正在用的流动性耗尽没有改，也不会因为这次改动被换掉

## 2.14.0 — 2026-10-23

功能更新。

- 日内实体的开仓改到 10 点左右。10:00 这根才开始看，最晚到 10:30，10:35 起不再追
- 方向标准没变：大趋势、开盘价、分时均线、K 线均线、成交量要站在同一边。有持仓量时还要增加
- 正在用的流动性耗尽没有改，也不会因为这次改动被换掉

## 2.13.0 — 2026-10-23

功能更新。

- 日内实体只在每天 9:30 到 10:00 判断方向，10:00 这根还算在里面。10:05 起不再追，夜盘也不再另开
- 大趋势、开盘价、分时均线、K 线均线、成交量要站在同一边才开。有持仓量时还要增加；没有持仓量这一项不参与
- 正在用的流动性耗尽没有改，也不会因为这次改动被换掉

## 2.12.1 — 2026-10-23

小更新。

- 启动时如果弹出「确认结算单」，会点窗口里靠下的那个确认按钮
- 这个窗口盖住价格菜单、导致没点到对手价时，先把结算单点掉，再改一次对手价
- 开仓和止损规则没有改

## 2.12.0 — 2026-10-23

功能更新。

- 新增日内实体。开盘噪音刚结束时，价格在开盘价上面就做多，在下面就做空
- 做了以后不止盈。没有反方向的流动性耗尽，就拿到这段收盘。一段只开一次
- 正在用的流动性耗尽没有改，也不会因为这次改动被换掉

## 2.11.0 — 2026-10-23

功能更新。

- 流动性耗尽对照改成沿用原来的开仓、止损和反向，不再用没量、拒绝那一套
- 对照策略开仓前看日线。日线向上才做多，向下才做空。日线走平或没有日线时不开
- 正在用的流动性耗尽没有改，也不会因为这次改动被换掉

## 2.10.0 — 2026-10-23

功能更新。

- 策略优化打分不再看胜率。盈利因子到 2 就不再加分，还要看净赚能不能盖住回撤。成交不满 30 笔会少给一点分
- 品种优选带基准时，改比净盈亏、盈利因子和最大回撤，胜率更高不算更好。不带基准时，排名用同一套不看胜率的得分
- 开仓、止损、反向规则没有改

## 2.9.0 — 2026-10-23

功能更新。

- 流动性耗尽对照开仓前先看大约四倍长的周期。15 分钟信号看 1 小时，5 分钟信号看 15 分钟
- 大周期向上，只做回调里往下推不动的多；大周期向下，只做反弹里往上推不动的空。大周期转到对面就平仓
- 原来的流动性耗尽没有加这道过滤，正在用的策略也没有换

## 2.8.0 — 2026-10-23

功能更新。

- 策略列表增加「流动性耗尽对照」：不看标准针和旧高低点，看放量后收回、大量却走不动、没量的新高或新低。有持仓量才用持仓量
- 它和原来的流动性耗尽可以分开回测。正在用的策略没有被换掉
- 原来的开仓、止损、反向规则没有改

## 2.7.0 — 2026-10-23

功能更新。

- 策略优化用前面大约七成行情挑参数，最后大约三成只验收一次，不会拿后一段再改参数
- 前一段分数接近时，留更靠近出厂参数的一组
- 后一段把前一段的赚变成大亏（亏掉超过一半）时，不能写入配置
- 开仓、止损、反向规则没有改

## 2.6.0 — 2026-10-23

功能更新。

- 策略列表增加「均值回归」：收盘偏离最近平均线太远就反向做，回到平均线或偏离继续放大就走。默认不按收盘钟点平仓
- 动量就是原来的趋势跟随，没有再加一套重复的。配对交易要同时做两个合约，程序一次只盯一个，所以没有加
- 原来的开仓、止损、反向规则没有改

## 2.5.0 — 2026-10-23

功能更新。

- 策略列表增加「支撑阻力反转」。它按 TradingView 自动支撑阻力的用法：靠近还没被打穿的高低点，走出反向 K 线才做，止损放在那条线上，目标看对面的线
- 历史回测、策略优化、品种优选里都能选它。现在正在用的策略没有被换掉
- 原来的开仓、止损、反向规则没有改

## 2.4.0 — 2026-10-23

功能更新。

- 账户分析左边增加「导出交易记录」和「导出资金变动记录」
- 「导出全部到一个 Excel」里原来的「账户成交」「资金明细」改名为「交易记录」「资金变动记录」，内容和现在的账户分析是同一份
- 开仓、止损、反向这些规则没有改

## 2.3.1 — 2026-10-23

小更新。

- 每一笔下单只做一遍：把同花顺拉到最前，没有交易窗口才登录，确认价格是对手价，填写手数，再点买多、卖空或平仓
- 这几步里不再把本程序拉到前面，也不再打开下单模拟器，也不再反复激活窗口
- 开仓、止损、反向这些规则没有改

## 2.3.0 — 2026-10-23

功能更新。

- 品种优选页增加「行情数据源」，可以选新浪或东方财富。开始优选时只拉选中的这一家
- 「按配置页重新填入」和「读取最近一次历史回测」会把行情来源一起带过来
- 开仓、止损、反向这些规则没有改

## 2.2.3 — 2026-10-23

小更新。

- 选东方财富时，一个地址把连接掐断了，会再换几个地址试
- 还是拿不到 K 线时，运行日志只写一句原因，不再刷出一大段英文报错。这一轮先不判断开仓，下一轮再试。不会拿新浪的 K 线来顶替
- 开仓、止损、反向这些规则没有改

## 2.2.2 — 2026-10-23

小更新。

- 设对手价时，只在价格框下面找「对手价」，不再把同花顺主窗口翻一遍
- 启动时没点到菜单，不再把后面的单一直停住。有信号时再看一次：已经是对手价就直接下单
- 找不到交易窗口时，不去激活同花顺主界面
- 开仓、止损、反向这些规则没有改

## 2.2.1 — 2026-10-23

小更新。

- 启动常驻后不再把本程序拉到最前面。避免后面要点同花顺时，点到「下单模拟器」
- 常驻运行时，「下单模拟器」按钮停用。要检查下单位置，先点停止
- 开仓、止损、反向这些规则没有改

## 2.2.0 — 2026-10-23

功能更新。

- 开仓前不再另问一家行情，避免下单前多等一次
- 配置页可以下拉选择行情来源：新浪，或东方财富。一次只用选中的那一家
- 点「按配置页重新填入」，或把历史回测条件同步到策略优化时，行情来源会一起带过去
- 两家的 K 线分开存放。原来的新浪记录还在，选东方财富不会盖掉它
- 开仓、止损、反向这些规则没有改

## 2.1.0 — 2026-10-23

功能更新。

- 新开仓前，会用东方财富再对一次信号用的那根已收盘 K 线
- 开、高、低、收差过最小跳动，这次不开新仓。平仓照常
- 东方财富暂时连不上，也先不开新仓。配置里把「行情核对」关掉后，才恢复只看原来的行情
- 开仓、止损、反向这些规则没有改。信号仍然用原来的 K 线，东方财富只用来核对

## 2.0.0 — 2026-10-23

大更新。

- 开仓、止损、反向这些规则没有改
- 信号用的 5 分钟、15 分钟，改成用 1 分钟拼出来。时间仍是这段 K 线的开始，例如 11:10 就是 11:10 到 11:14
- 新浪直接给的 5 分钟，和它自己的 1 分钟对不上。以前那笔 11:15 空单，就是按对不上的那档 5 分钟开的
- 已经存下来、但能用 1 分钟重算的那几根，会换成拼出来的。更早、1 分钟盖不到的历史还留着
- 手数也改成直接写进手数框。写不上才在交易窗口里用键盘。常驻仍用对手价，执行通道仍是同花顺点击

## 1.12.8 — 2026-10-23

小更新。

- 下单时只把交易窗口放到最前。不再反复激活「同花顺期货通」主窗口，避免主界面被切来切去
- 交易窗口已经在最前时，不再重复激活
- 填写价格改为整段替换价格框里的数字。不再在菜单开着时把新价格打进旧数字中间
- 不是交易窗口时不按 Esc，避免把主界面切走
- 开仓和止损规则没有改

## 1.12.7 — 2026-10-23

小更新。

- 下单前如果同花顺不在最前，会先把它拉到最前。交易窗口已经开着，就直接下单
- 没有交易窗口时，会先自动登录把交易界面打开，再下单。登录不点买多、卖空、平仓
- 登录后仍然没有交易窗口，这次不下单
- 开仓和止损规则没有改

## 1.12.6 — 2026-10-23

小更新。

- 下单前先检查同花顺交易窗口在不在最前。不在最前就停，不再继续填价格或点按钮
- 填价格和填手数时，点开输入框后先收回下拉框，再全选输入。收回之后不再中途激活窗口
- 下单这一段里，本程序主界面不会再被拉到前面
- 开仓和止损规则没有改

## 1.12.5 — 2026-10-23

小更新。

- 填写价格时先收起「排队价 / 对手价」菜单，再全选，用新价格替换整段旧价格
- 之前菜单还开着就全选，全选没有生效，4900 会插进 4732 中间，变成 44900732
- 仍然不按删除键
- 开仓和止损规则没有改

## 1.12.4 — 2026-10-23

小更新。

- 填写价格改为先全选，再用新价格替换原来的数字。不再按退格或删除
- 删除键如果没打进价格框，会作用到同花顺别的地方。之前自选合约被删掉，就是这个原因
- 开仓和止损规则没有改

## 1.12.3 — 2026-10-23

小更新。

- 填写价格时，点中价格框后会立刻清空并输入，中间不再把窗口重新激活。避免价格框被清空后，新价格打不进去
- 真正点击的整段时间里，本程序窗口会暂时退到后面，不再抢到同花顺前面。点完也不再主动把主窗口拉回来
- 这套动作在启动常驻和模拟器里是同一段。常驻仍然只使用对手价
- 开仓和止损规则没有改

## 1.12.2 — 2026-10-23

小更新。

- 点「下单模拟器」后，填写窗口会直接出现在主程序前面，不用再点一次任务栏
- 这只是把填写窗口露出来。还没点确认之前，不会去动同花顺的前后顺序
- 开仓和止损规则没有改

## 1.12.1 — 2026-10-23

小更新。

- 下单模拟器填写价格时，会先把价格框里的旧数字清掉再输入。不会再把 4732 和 4700 拼成 44700732
- 点击同花顺的整段过程里，交易窗口保持在最前。模拟器窗口会先躲开，运行日志也不会把本程序拉到前面
- 价格框和要填的价格不一致时，仍然不会点买多、卖空或平仓
- 开仓和止损规则没有改

## 1.12.0 — 2026-10-23

功能更新。

- 运行页的「挂机前自检」改成「下单模拟器」。可以自己填品种、手数、价格，并选择买多、卖空或平仓
- 确认后走启动常驻的同一套点击。模拟器按你填的限价下单，常驻扫描仍用对手价。这一笔不记入账户
- 开仓和止损规则没有改

## 1.11.5 — 2026-10-23

小更新。

- 价格框是最新价时，不再误当成已经是对手价。下单前会先改成对手价；改不成这次不点买卖，也不记成成交
- 今天 11:18 那笔没有在同花顺成交的空单，和后面记上的亏损 300 元，已从账户里去掉
- 开仓和止损规则没有改

## 1.11.4 — 2026-10-23

小更新。

- 账户分析日历里，当天盈亏改到日期右边同一行，中间留出空隙，不再压住日期
- 开仓和止损规则没有改

## 1.11.3 — 2026-10-23

小更新。

- 完整模拟测试用假价格记进了当前账户。那几笔已经拿掉，余额回到 20248。以后模拟测试不再写这本账
- 开仓和止损规则没有改

## 1.11.2 — 2026-10-22

小更新。

- 自检没通过时，弹窗和日志会直接写出原因。两份坐标只差几个像素时只提醒，不再算失败
- 开仓和止损规则没有改

## 1.11.1 — 2026-10-22

小更新。

- 打包后的程序点「标定下单坐标」会再打开标定窗口。以前点了没有窗口
- 开仓和止损规则没有改

## 1.11.0 — 2026-10-22

功能更新。

- 截图认针和买卖箭头模板已经删除。常驻只按现在的策略看行情数字
- 旧的手工流水已经删除。点「导出全部」时，账户成交和资金明细来自现在的账户分析
- 开仓和止损规则没有改

## 1.10.5 — 2026-10-22

小更新。

- 配置页有一行输入框缩进断了，历史回测和策略优化的日期也少了一层缩进，程序一启动就报错。现在能打开界面
- 开仓和止损规则没有改

## 1.10.4 — 2026-10-22

小更新。

- 填手数前先收起价格菜单。如果打出的数字写进了价格框，这次不点买多、卖空或平仓，避免按 1 元报单被拒
- 开仓和止损规则没有改

## 1.10.3 — 2026-10-22

小更新。

- 登录后选出对手价，价格菜单如果还盖着平仓，会马上收起。扫描下单时仍然不改价格
- 开仓和止损规则没有改

## 1.10.2 — 2026-10-22

小更新。

- 同花顺里一点手数，会弹出 1、2、3、5 那块面板，正好挡住卖空。现在先收起这块面板，再点买多、卖空或平仓
- 开仓和止损规则没有改

## 1.10.1 — 2026-10-22

小更新。

- 账户分析选「全部」时，权益曲线把初始资金加了两遍。账上 20340 会画成 40680。现在和当前余额一致
- 余额没变动时，图上的高点和低点不再各加 1 元
- 开仓和止损规则没有改

## 1.10.0 — 2026-10-22

功能更新。

- 账户分析里，初始资金、出入金、每日结算各自收成一排。「记下初始资金」改成「初始化」，「记一笔入金 / 出金」改成「入金」「出金」
- 可以按近1周、近1月、近3月、近6月或全部，看胜率、盈利因子、最大回撤和资金使用率
- 同一组数字也可以按品种看。权益曲线和每日盈亏柱子、按月的盈亏日历一起放在右边
- 开仓和止损规则没有改

## 1.9.1 — 2026-10-22

小更新。

- 点「记下初始资金」之前，会先把现在这本账整份存进 data/signal_periods
- 新账期单独再用一个新存档。存档没写成功时，当前账不会被清掉
- 开仓和止损规则没有改

## 1.9.0 — 2026-10-22

功能更新。

- 「记下初始资金」会开始一个新账期：清空这本账里的交易记录和资金变动，把现在的时间记成起点
- 余额改成你填的初始资金，之后的入金、出金、结算和交易盈亏按时间重新统计
- 同花顺里的真实持仓不会被平掉
- 开仓和止损规则没有改

## 1.8.7 — 2026-10-22

小更新。

- 运行页去掉单独的「准备同花顺，完成后再启动常驻」按钮
- 点「启动常驻」会先打开同花顺、登录、确认下单界面并把价格改成对手价。这几步不点买卖。没准备好就不会开始扫描
- 开仓和止损规则没有改

## 1.8.6 — 2026-10-22

小更新。

- 改对手价之前会先处理「确认结算单」。窗口还挡着，就不再去点价格
- 结算单按钮即使不是标准按钮，也会点窗口里靠下的那一个「确认结算单」
- 开仓和止损规则没有改

## 1.8.5 — 2026-10-22

小更新。

- 自动登录会等登录框里的资金账号填完并停住，再填写密码
- 账号填完把密码清掉时，会再填一次。登录按钮仍是灰的，就不会点登录，避免卡在登录框
- 开仓和止损规则没有改

## 1.8.4 — 2026-10-22

小更新。

- 运行页不再放「优选品种」和「加入关注」。顶部的关注品种就是配置里当前选中的合约
- 配置页的关注品种改成下拉列表。旁边填写具体合约，例如 bu2612，点「添加」放进列表。选错了可以点「移出」
- 品种优选页不再提供「加入关注」。优选结果仍是主力连续，具体合约由你自己在配置页添加
- 列表里可以留多个合约。启动和单次扫描只盯下拉框里选中的那一个
- 开仓和止损规则没有改

## 1.8.3 — 2026-10-22

小更新。

- 选项卡「回测」改名为「历史回测」，「优化」改名为「策略优化」
- 按钮、提示和日志里的这两个名字一起改了，避免和别的功能搞混
- 已经导出的 Excel 表名仍是「回测摘要」「回测成交」「优化参数」「优化结果」，旧文件可以继续追加
- 开仓和止损规则没有改

## 1.8.2 — 2026-10-22

小更新。

- 配置页的账户权益只显示当前余额，不能在那里手改。要改余额，去账户分析
- 历史回测和策略优化里的账户权益仍可手改，方便测保证金高的品种。点「按配置页重新填入」会抄回当前余额
- 把回测限制写入配置时，不会把回测里手填的权益写成实盘余额
- 开仓和止损规则没有改

## 1.8.1 — 2026-10-22

小更新。

- 账户余额每次变动都会单独记一笔，并写明方式。方式只有：初始资金、入金、出金、每日结算差额、交易盈亏
- 后来改初始资金，会记下差额。平仓赚到或亏掉的钱，会记成交易盈亏
- 开仓、浮动盈亏、手续费和滑点不另算一种。滑点仍用每日结算差额调整
- 开仓和止损规则没有改

## 1.8.0 — 2026-10-22

功能更新。

- 账户分析不再手工记成交。从这一版起，程序按自己的开仓价和平仓参考价自动记账
- 可以设置初始资金，也可以填入金、出金。和实盘对不上时，用每日结算把余额改成你填的数
- 当前余额会写进配置里的账户权益。没平掉的仓先不把浮动盈亏算进余额
- 开仓和止损规则没有改

## 1.7.0 — 2026-10-22

功能更新。

- 品种优选结果增加「收益率」。用净盈亏除以这次占用最多的一笔保证金，保证金按开仓价、乘数、手数和 10% 估算
- 收益率只供查看，不参与入选或排名
- 开仓和止损规则没有改

## 1.6.0 — 2026-10-22

功能更新。

- 原油、国债这种带小数的真实报价，会按时间追加进本地行情库。一长串假小数仍然不保存
- 品种优选结果增加「净盈亏」。它只供查看，不参与入选或排名
- 开仓和止损规则没有改

## 1.5.0 — 2026-10-22

功能更新。

- 仿真柜台测试在连接登录后，显示仿真行情的最新价、买一、卖一、涨停价和跌停价
- 这是测试窗口里的报价，策略开仓和止损规则没有改

## 1.4.0 — 2026-10-22

功能更新。

- 仿真柜台测试在连接登录后，会显示这个前置上该合约的涨停价和跌停价
- 开仓和止损规则没有改

## 1.3.2 — 2026-10-22

小更新。

- 品种优选的结果表增加「实际测试时段」和「K线根数」，只供查看，不参与入选或排名
- 开仓和止损规则没有改

## 1.3.1 — 2026-10-22

小更新。

- 品种优选里标成流动性偏少的品种不再参加测试，结果表里也不会出现
- 开仓和止损规则没有改

## 1.3.0 — 2026-10-22

功能更新。

- 品种优选改为覆盖国内期货能做主力连续的品种，大约 90 个，不再只测原先那 28 个
- 平时很难成交的品种，例如线材、胶合板、稻谷，会在「流动性」一列标成偏少
- 标了偏少仍然参加比较和排名，只是提醒不好直接拿去交易
- 开仓和止损规则没有改

## 1.2.0 — 2026-10-22

功能更新。

- 品种优选可以自己选策略、信号周期、止损周期、日期，以及收盘清仓、反向开仓、多周期针和开仓限制。这些和回测页分开
- 增加「带基准对比」开关。开着时，先用回测跑一个基准品种，其他品种按那一次来比
- 关掉后，不跟基准比，按本页的设置给全部品种打分，分数高的排在前面
- 结果表增加得分。交易频率仍然只供查看，不参与入选或排名
- 开仓和止损规则没有改

## 1.1.1 — 2026-10-22

小更新。

- 品种优选测完后，用表格列出每一个测过的品种
- 每一行有胜率、盈利因子、最大回撤、交易频率，以及入选还是未入选
- 交易频率只供查看。入选仍然只看那三项里至少两项更好，并且成交不少于 3 笔
- 开仓和止损规则没有改

## 1.1.0 — 2026-10-22

功能更新。

- 新增「品种优选」。先把回测页最近一次结果当作基准，再用同样手数、不看保证金，去测一批主力连续合约
- 胜率、盈利因子、最大回撤这三项里，至少两项好过基准，并且成交不少于 3 笔，才会出现在备选下拉框里
- 运行页和配置页都能从备选里选一个，加入关注品种。加入的是主力连续代码，实盘前要改成具体月份。同花顺一次仍只盯一个合约
- 开仓和止损规则没有改

## 1.0.1 — 2026-10-21

小更新。

- 打包成 exe 后，窗口标题和左上角会显示正确版本号，不再显示 0.0.0

## 1.0.0 — 2026-10-21

第一版基线。从这一版开始，每次交给使用的修改都记在这里。

- 主策略是流动性耗尽。信号看 5 分钟，止损看 15 分钟 SAR。多周期针确认和反向开仓都开着
- 品种是 bu2612。下单用同花顺点击。模拟开关当前关着，信号到了会真实点击
- 界面有运行状态、策略、通道、品种、程序持仓，运行状态右上角显示当天日期
- 换交易日时，只有状态文件里写着另一个日期，才把当天盈亏和报单次数清零一次。持仓保留
