# Tasks：ema_swing 删斜率 + SAR + 乖离率

> 每个任务完成后更新状态；最后统一升版本。

## A. 策略核心
- [x] A1 `src/strategy/ema_swing.py`
  - [x] 更新模块 docstring
  - [x] 调整导入（保留 latest_atr；加 parabolic_sar；去 slope 相关）
  - [x] `__init__` 删 slope 属性，加 `use_sar`/`sar_af_*`/`max_entry_bias_atr`/`bias_atr_period`
  - [x] 新增 `parse_bias_atr`
  - [x] `required_bars` 改为 `max(slow,stop,side,sig_c)+5`
  - [x] `evaluate` 加 SAR 确认 + 乖离率，删 slope 判定
  - [x] `_manage` 删 slope_exit 分支及无用入参
  - [x] 删除 `_stop_ma_too_flat`
  - [x] `_open` 文案更新

## B. 默认值与工厂
- [x] B1 `src/strategy/params.py` 更新 `ENGINE_SECTION_DEFAULTS["ema_swing"]`
- [x] B2 `src/strategy/factory.py`：sanitize 清理 slope 死键、去掉 slope_ema 补默认；更新 audit 注释

## C. 回测/优化
- [x] C1 `src/backtest/param_meta.py`：网格、参数中文名、取值标签
- [x] C2 `src/backtest/optimizer.py`：`_factory_values`、`_apply_params`、`format_param_value`、`engine_toggle_note`
- [x] C3 `src/backtest/param_history.py`：默认快照

## D. UI
- [x] D1 `src/ui/config_vars.py`：删 slope 变量、加 SAR/乖离率变量（初始化 + 重载两处）
- [x] D2 `src/ui/config_tab_strategy.py`：删 slope 行、加 SAR/乖离率行、更新文案
- [x] D3 `src/ui/config_collect.py`：删 slope 写回、加 SAR/乖离率写回

## E. 配置与说明
- [x] E1 `config/config.example.yaml`
- [x] E2 `config/config.yaml`
- [x] E3 `strategies/ema_swing.yaml`
- [x] E4 `docs/配置说明书.md`

## F. 测试
- [x] F1 `tests/test_ema_swing.py`：基线、删 slope 用例、加 SAR/乖离率用例、优化器用例
- [x] F2 `tests/test_slope_adaptive.py`：删 `_stop_ma_too_flat` 导入与 2 个 ema_swing 用例
- [x] F3 `tests/test_optimizer_holdout.py`：期望键列表
- [x] F4 `tests/test_param_snapshot.py`：快照键

## G. 验证与发版
- [x] G1 导入自检 + 定向 pytest（194 passed）
- [x] G2 全量相关 pytest（UI/斜率/工厂/快照/基线）
- [x] G3 冒烟回测（lh 日线 10 开 10 平，SAR/乖离率拦截均有触发）
- [x] G4 `VERSION` → 57.14.23
- [x] G5 `CHANGELOG.md` 加条目
- [x] G6 `README.md` 更新均线波段描述
