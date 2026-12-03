# 新功能 GUI 入口现状审计

> 审计日期：2026-12-03  
> UI 框架：PySide6（`src/qt_ui/`，42 个文件）  
> 审计方法：逐个 grep + 追踪 `list_engines()` / `INDICATOR_LIBRARY` / `engine_choices()` / scan.py 调用链

---

## ✅ 已有 GUI 入口

### 1. 两个新策略引擎 — 下拉**自动出现**

```
strategy_legs_page.py / backtest_page.py / config_page.py
  → src.qt_ui.models.catalog.engine_choices()
    → src.strategy.factory.list_engines()
      → sorted(REGISTRY.keys())   ← 我们注册过的引擎自动出现！
```

实际验证：
```
ema_swing      → 均线波段
expr_rule      → 表达式因子规则    ✅ 自动出现！
...
spread_rule    → 价差均值回归      ✅ 自动出现！
...
trend_follow   → 趋势跟随
共 18 个引擎
```

**结论**：策略下拉**完全覆盖** ExprRuleStrategy / SpreadRuleStrategy，零额外 UI 改动。

### 2. 表达式因子 textarea — scan.py 桥接已接

`research_factor_page.py` 第 273/713/722 行：
```python
extra_factors = _parse_expr_text(self.expr_edit.toPlainText()) if hasattr(self, "expr_edit") else None
# ...
scan_regularities(..., extra_factors=extra_factors, ...)
```

**结论**：Phase 3 做的 scan.py → expr_generator 桥接，**UI 端 textarea 已接上**，用户在因子研究页的输入框写表达式，点"扫描"就自动进 ExprRuleStrategy 的 `extra_factors` 参数。

---

## ❌ 零 GUI 入口（需要手动补）

### A. IndicatorBuilder — 新指标不在下拉

**现象**：规则编辑器（rule_editor_page.py）的指标构建器面板，下拉里只有老指标（EMA/SMA/ATR/ADX/RSI/CCI/BB 等），**没有**：
- Ichimoku Cloud
- Mass Index
- KDJ / StochRSI
- Donchian Channel（完整）
- ts_* 20 个时间序列算子
- 9 种 K 线形态识别

**原因**：`src/qt_ui/widgets/indicator_builder.py` 第 62 行硬编码：
```python
from src.strategy.rule_dsl import INDICATOR_LIBRARY  # ← 只从这里读
```
`src/strategy/rule_dsl.INDICATOR_LIBRARY` 是手工维护的 list，**没有从 `src/indicators/` 动态扫描**。新指标没加进去。

**需要补的内容**：
```python
# src/strategy/rule_dsl.py 的 INDICATOR_LIBRARY list 里追加：
{
    "kind": "ichimoku",
    "label": "一目均衡表",
    "formula": "...",
    "params": [...],
    "example": "...",
},
{
    "kind": "mass_index",
    "label": "质量指数",
    ...
},
# + KDJ, StochRSI, ts_delay, ts_rank, ts_slope, is_bullish_engulfing 等
```
以及 `_parse_indicators()` 里加对应的 kind 分支（调用 src.indicators 新函数）。

**工作量**：~200 行，约 1 小时。
**优先级**：🟡 中（策略开发者手动写 YAML 也能用 IndicatorBuilder 之外的方式）

---

### B. DistributedBacktestClient — 完全没有 UI

**现象**：`optimize_page.py`（参数优化页）和 `backtest_page.py`（回测页）没有任何"并行 worker 数"、"参数网格生成"、"批量回测表格"的入口。

**原因**：`DistributedBacktestClient` 是 Phase 4 最后加的，完全没有接 UI。

**需要补的内容**（三选一）：

| 方案 | 改法 | 工作量 |
|------|------|--------|
| **轻量补丁** | optimize_page.py 加一行 `worker_count` 输入框 + `run_in_parallel` 复选框，勾选后用 DistributedBacktestClient 替代单进程循环 | ~100 行 |
| **完整页签** | backtest_page.py 加 Tab "批量参数扫描"，内含 param_space builder（嵌套 dict 编辑）、进度条、结果表格、按 sharpe 排序导出 | ~300 行 |
| **独立页面** | 新建 `src/qt_ui/pages/distributed_page.py`，侧栏加入口 | ~400 行 |

**优先级**：🟢 低（分布式只在 50+ 参数组合时才有意义，大部分场景单进程够快）

---

### C. risk 新模块 — risk_page.py 没接

**现象**：risk_page.py 现有内容是什么？让我确认：

让我查一下实际内容再给结论。
