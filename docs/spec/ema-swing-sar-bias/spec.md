# 均线波段（ema_swing）改造：删斜率 + SAR 确认 + 乖离率过滤

## 1. 目标与边界

### 目标
把 `ema_swing` 从「均线方向 + 信号排列 + 倾角过滤」改成「均线方向 + 信号排列 + SAR 红绿点 + 乖离率过滤」。

保留（基础逻辑不变）：
- 方向选择器：长期均线交叉（`dir_ema_pair`，出厂 60/120）定多空。
- 信号发生器：短期均线顺方向排列（`sig_ema_triple`，出厂 5/10/30）。
- 多空分界线：`side_ema`（出厂 120）。
- 止损均线：`stop_ema`（出厂 120）。作乖离率基准；SAR 关闭时 `price_stop=sar` 回退到它。
- 交易日历/收盘清仓/尾盘不开仓/换月移仓/接管柜台仓等公共逻辑。

删除：
- 所有均线倾角、斜率相关内容：`slope_ema`、`slope_min_deg`、`slope_min_t`、`slope_lookback`、`slope_method`、`slope_adaptive`、`slope_adaptive_quantile`、`slope_adaptive_window`、`slope_adaptive_daily`、`slope_exit`，以及 `_stop_ma_too_flat` 与其在 UI、配置、优化、文档里的全部引用。
- `slope.py` 本身保留不动：`trend_follow` / `supertrend` 的 `slope_gate` 仍在用。

新增开仓条件（必须同时满足）：
1. 方向选择器：最近一次交叉定方向（多/空）。
2. 多空分界线：做多收盘在 `side_ema` 上方，做空在下方（沿用 `_broke_stop_ma`）。
3. 信号发生器：三条信号均线顺方向排列（沿用 `_fast_stacked`）。
4. SAR 确认（当前信号周期）：做多要求 SAR 红点（收盘价在 SAR 之上）；做空要求 SAR 绿点（收盘价在 SAR 之下）。
5. 乖离率过滤：`|收盘 − stop_ema| / ATR(bias_atr_period) ≤ max_entry_bias_atr`。超过则不追、等回调。`max_entry_bias_atr=0` 关闭该过滤。

### 1.1 止损两层（57.16.0 起）
- 逻辑止损（先判）：与开仓一一对应，三条件任一失效就平——长期双均线反交叉、短期三线排列破坏、SAR 翻向。多空分界线默认只做开仓把关；`logical_exit_boundary=true` 时额外包含收盘破分界线。
- 固定价格止损（兜底）：每笔能接受的最大亏损，开仓时定死、之后不移动。`price_stop=atr`（开仓价±`stop_atr_mult` 倍 ATR，默认 2.5）/ `sar`（开仓 SAR）。
- 判定顺序：逻辑止损 → 固定价格止损（`stop_mode` touch/close）。

### 不在本次范围
- 公共风控（仓位、止损触发方式、通用止损、最后交易时段等）不改。
- `slope.py`、`trend_follow`、`supertrend` 的斜率门不改。
- 换月移仓沿用现有行为：只校验方向 + 分界线，不走 SAR / 乖离率（与原来不走排列/倾角一致）。

## 2. 关键设计决策

### 2.1 SAR 口径
- 复用 `src/strategy/indicators.py::parabolic_sar(high, low, af_start, af_step, af_max)`。
- `bull = close[-1] > sar[-1]`：SAR 在价格下方 = 红点 = 多头；`bear = close[-1] < sar[-1]`：绿点 = 空头。
- 参数：`use_sar`（出厂 True）、`sar_af_start`（0.02）、`sar_af_step`（0.02）、`sar_af_max`（0.2）。
- SAR 使用传入 `evaluate(symbol, bars, ...)` 的 bars，即当前信号周期，不另拉数据。

### 2.2 乖离率口径
- 用价格到 **止损均线** 的 ATR 倍数，不用固定百分比（跨周期/跨品种不可移植）。
- `atr = average_true_range(high, low, close, bias_atr_period)`；`bias = abs(close - stop_ema_now) / atr`。
- `max_entry_bias_atr` 出厂 `2.5`（依据 `docs/几个新策略研究/EMA趋势v1/乖离率评估.md`：止损距离 >2.5×ATR 的入场平均 R 明显更差）。`0` = 关闭。
- `atr <= 0` 或算不出时不拦（避免因预热不足误杀）。
- 只在开仓时检查，持仓管理不因乖离率平仓。

### 2.3 开仓判定顺序
收盘清仓时段 → 交易时段 → 尾盘保护 → 本根已处理 → 方向交叉 → 分界线 → 信号排列 → SAR 确认 → 乖离率 → `_open`。

### 2.4 行情过滤
`factory.ENGINE_MARKET_FILTER_MODES["ema_swing"]` 仍为 `None`（不接公共 ADX 过滤），仅更新注释措辞。

## 3. 配置键与默认值

`strategy.ema_swing` 新默认（`src/strategy/params.py` 单一事实源）：

| 键 | 默认 | 说明 |
|---|---|---|
| `dir_ema_pair` | `60/120` | 方向选择器 |
| `dir_ema_fast` / `dir_ema_slow` | 60 / 120 | 方向根数（标签拆开后的实际值） |
| `sig_ema_triple` | `5/10/30` | 信号发生器 |
| `sig_ema_a` / `b` / `c` | 5 / 10 / 30 | 信号根数 |
| `stop_ema` | 120 | 止损均线 |
| `side_ema` | 120 | 多空分界线 |
| `use_sar` | `true` | SAR 红绿点确认开关 |
| `sar_af_start` | `0.02` | SAR 起始加速 |
| `sar_af_step` | `0.02` | SAR 加速步长 |
| `sar_af_max` | `0.2` | SAR 加速上限 |
| `max_entry_bias_atr` | `2.5` | 乖离率上限（倍 ATR），0=关 |
| `bias_atr_period` | `20` | 乖离率 ATR 根数（先按 20 基准；20/60/120 待主力连续 A/B 定稿） |
| `no_open_before_close_min` | 30 | 尾盘空仓不开 |
| `flatten_at_close` | `false` | 可隔夜 |

旧配置里残留的 `slope_*` 键由 `sanitize_strategy_config` 清掉。

## 4. 逐文件改动

### 4.1 `src/strategy/ema_swing.py`（核心）
- 模块 docstring 更新为 SAR + 乖离率版本。
- 导入：去掉 `adaptive_threshold_from_bars`、`measure_slope`，保留 `latest_atr`；新增 `parabolic_sar`、`average_true_range`（若需要）与 `config_flag`。
- `__init__`：
  - 删除全部 `slope_*` 属性与 `_adaptive_cache`（`slope_ema` 的解析也删除）。
  - 新增 `use_sar`、`sar_af_start/step/max`、`max_entry_bias_atr`、`bias_atr_period`。
  - 侧线默认仍跟 `stop_ema`：`self.side_ema = parse_ema_len(box.get("side_ema", self.stop_ema), self.stop_ema)`。
- 新增 `parse_bias_atr(value, default=2.5) -> float`：识别数字，夹在 `0..20`，非数字用默认。
- `required_bars`：`max(slow_ma, stop_ema, side_ema, sig_c) + 5`（去掉 `slope_ema`/`slope_lookback`）。
- `evaluate`：
  - 计算 EMA 系列；`use_sar` 时计算 SAR（`high/low` 缺失时用 close 兜底或视为不算稳，返回 HOLD）。
  - 删除 `ema_slope` 计算与 `_stop_ma_too_flat` 调用。
  - 在 `stacked` 通过后：SAR 确认不通过 → HOLD，reason 含「SAR 红点/绿点」；再算乖离率，超阈值 → HOLD，reason 含「乖离率」。都通过才 `_open`。
  - `_manage` 调用去掉 `bars` / `close_s` / `ema_slope` 参数（如仅被 slope 使用）。
- `_manage`：删除 `slope_exit` 分支；保留反向交叉平仓 + 止损均线触发。
- `adopt_position`：`latest_atr` 仍用于外扩止损，保留。
- 删除函数 `_stop_ma_too_flat`。
- `_open`：reason 文案体现「信号排列 + SAR」。换月移仓文案不变。

### 4.2 `src/strategy/params.py`
`ENGINE_SECTION_DEFAULTS["ema_swing"]` 按第 3 节替换：删 `slope_*`，加 SAR/乖离率键。`no_open_before_close_min`、`flatten_at_close` 保留。

### 4.3 `src/strategy/factory.py`
- `sanitize_strategy_config` 的 ema_swing 分支：删除 `if "slope_ema" not in ema_box` 补默认；新增 pop 全部 `slope_*` 死键（列表见第 1 节）。
- `ENGINE_MARKET_FILTER_MODES["ema_swing"]` 注释由「只用均线斜率」改为「SAR + 乖离率，不接公共 ADX」。

### 4.4 `src/backtest/param_meta.py`
- `GRID_MACD_SWING_LIGHT`：删 slope；保留 timeframe/方向/信号/stop/side；加 `use_sar:[True]`、`max_entry_bias_atr:[2.5,3.5]`。
- `GRID_MACD_SWING`：删 slope；加 `use_sar:[True,False]`、`max_entry_bias_atr:[2.0,2.5,3.5]`、`sar_af_step:[0.01,0.02]`；保留 stop_mode。
- `PARAM_LABELS_CN`：删 `slope_min_deg`、`slope_lookback`、`slope_exit`、`slope_ema`；加 `use_sar`、`max_entry_bias_atr`、`bias_atr_period`、`sar_af_start`、`sar_af_step`、`sar_af_max`。
- `PARAM_VALUE_LABELS_CN`：删 `slope_exit`；加 `use_sar`。

### 4.5 `src/backtest/optimizer.py`
- `_factory_values` 的 ema_swing 分支：删 `slope_ema` / `slope_exit` 的 setdefault；加 `use_sar`、`max_entry_bias_atr`、`bias_atr_period`、`sar_af_step`。
- `_apply_params`：
  - 删 `slope_exit` 分支。
  - `("stop_ema","side_ema","slope_ema")` → `("stop_ema","side_ema")`。
  - 新增 `use_sar` 布尔写回；`max_entry_bias_atr`/`sar_af_*` 数值写回；`bias_atr_period` 整数夹取写回。
- `format_param_value`：删除 `slope_exit` 特判。
- `engine_toggle_note` 的 ema_swing 文案改为「方向 + 信号排列 + SAR 红绿点 + 乖离率；默认可隔夜」。

### 4.6 `src/backtest/param_history.py`
`ema_swing` 默认快照同步：删 `slope_*`，加 SAR/乖离率键。

### 4.7 UI（`src/ui/`）
- `config_vars.py`（初始化 + 重载两处）：
  - 删 `macd_swing_slope_*` 变量。
  - 新增 `macd_swing_use_sar_var`（Boolean）、`macd_swing_sar_af_start_var`、`macd_swing_sar_af_step_var`、`macd_swing_sar_af_max_var`、`macd_swing_bias_atr_var`（`max_entry_bias_atr`）、`macd_swing_bias_atr_period_var`。
- `config_tab_strategy.py`：
  - 删除「倾角均线 / 最小倾角 / 斜率回看 / 自适应阈值 / 自适应分位 / 自适应窗口 / 日线开盘冻结 / 倾角不够就平仓」8 行 UI。
  - 在「止损均线」后新增：启用 SAR（switch）、SAR 起始加速、SAR 加速步长、SAR 加速上限、乖离率上限（倍 ATR，0=关）、乖离率 ATR 根数。
  - 更新面板说明与 note_block 文案：去掉倾角，加入 SAR 红/绿点与乖离率逻辑。
- `config_collect.py`：
  - 删除 slope 字段写回。
  - 写回 `use_sar`、`sar_af_start/step/max`（数值夹取）、`max_entry_bias_atr`（0~20）、`bias_atr_period`（2~120）。
  - 保留 `side_ema`/`stop_ema`/方向/信号/尾盘分钟写回。

### 4.8 配置文件
- `config/config.example.yaml`：ema_swing 段删 slope、加 SAR/乖离率，更新注释。
- `config/config.yaml`：同上（会影响现网 `lh2703` 15m，执行后需重载配置）。

### 4.9 策略说明
- `strategies/ema_swing.yaml`：`principle` / `defaults` 去掉 slope，加 SAR 与乖离率。

### 4.10 文档
- `docs/配置说明书.md`：
  - 231–250 行表格：用 SAR/乖离率行替换 CF-67d3 / CF-67e/f/f2/f3/f4/f5/f6/i/h 的 slope 行；保留尾盘行。
  - 366 行「均线波段 | 两条均线倾角；没有 ADX | 出厂 3 度」改为 SAR/乖离率描述。
- `README.md`：均线波段描述改为「方向 + 信号排列 + SAR 红绿点 + 乖离率」。
- `CHANGELOG.md`：新增 57.14.23 条目。
- `VERSION`：57.14.22 → 57.14.23。

### 4.11 测试
- `tests/test_ema_swing.py`：
  - `_cfg` 基线加 `use_sar=False`、`max_entry_bias_atr=0`（保持既有开仓用例稳定）。
  - 删除全部 slope 用例（`_stop_ma_too_flat` 相关、`test_side_stop_slope_*`、`test_slope_exit_*`、`test_slope_method_switch`、`test_slope_reg_*`、`test_slope_t_gate_*`、`test_blocks_open_when_ema120_flat`、`test_create_via_factory` 中 slope 断言等）。
  - 新增：
    - SAR：默认 `use_sar is True`；`use_sar=True` 时缺失红/绿点不开，红点做多、绿点做空（构造单调序列）。
    - 乖离率：`max_entry_bias_atr=2.5` 时，价格远离止损均线 → HOLD 且 reason 含「乖离率」；`=0` 时不拦。
    - 默认值解析：`max_entry_bias_atr==2.5`、`bias_atr_period==20`、SAR 参数默认。
  - `test_optimizer_accepts_free_ema_numbers`：把 `slope_ema` 换成 `use_sar` / `max_entry_bias_atr` 断言。
- `tests/test_slope_adaptive.py`：删除 `_stop_ma_too_flat` 导入与 `test_ema_swing_adaptive_raises_threshold`、`test_ema_swing_daily_freeze_keeps_threshold`（slope.py 自身用例保留）。
- `tests/test_optimizer_holdout.py`：期望键列表删 `slope_min_deg`/`slope_lookback`/`slope_exit`/`slope_ema`，加 `use_sar`/`max_entry_bias_atr`/`bias_atr_period`。
- `tests/test_param_snapshot.py`：`("ema_swing","ema_swing","slope_min_deg",3.0)` → `("ema_swing","ema_swing","max_entry_bias_atr",2.5)`。

## 5. 验证步骤
1. 静态导入：`python -c "from src.strategy.ema_swing import EmaSwingStrategy"`。
2. 定向单测：
   `python -m pytest tests/test_ema_swing.py tests/test_slope_adaptive.py tests/test_optimizer_holdout.py tests/test_param_snapshot.py tests/test_strategy_factory.py -q`
3. 全量相关回归（可选）：`python -m pytest tests -q`。
4. 冒烟：用现有回测入口跑 `lh2703` 15 分钟一小段，确认能产生开仓且 reason 含 SAR/乖离率；若本地无数据则跳过并说明。
5. 版本三件套：确认 `VERSION`、`CHANGELOG.md`、`README.md` 已同步。

## 6. 风险与说明
- 现网 `config/config.yaml` 的 `ema_swing` 用于 `lh2703` 15m；本次改动会改变该腿开仓条件，需重载配置后生效。
- 删除 `_stop_ma_too_flat` 后，`tests/test_slope_adaptive.py` 必须同步移除引用，否则导入失败。
- 旧配置/存档中的 `slope_*` 键由 sanitize 清理；旧参数快照恢复时以新默认补齐。
