# VnPy vs Auto-Trading 对比分析与升级改进方案

> 生成日期：2026-12-03
> 基于 VnPy 主仓库 (vnpy-master) 和 Auto-Trading 实盘项目的深度源码研究

---

## 一、两个项目技术架构概述

### 1.1 VnPy 核心架构

VnPy 是一个基于 Python 的开源量化交易框架，采用**事件驱动架构**，具有以下核心特点：

| 组件 | 说明 | 关键技术 |
|------|------|----------|
| **EventEngine** | 通用事件驱动引擎 | 队列式事件分发、定时事件、handler注册 |
| **MainEngine** | 主控引擎 | Gateway/App/FunctionEngine 挂载、统一API入口 |
| **OmsEngine** | 订单管理引擎 | 内存状态缓存、事件订阅更新、多合约并行 |
| **Gateway** | 网关抽象层 | 标准化 on_tick/on_order/on_trade 回调契约 |
| **Data Object** | 核心数据结构 | dataclass、vt_symbol 统一标识 |
| **AlphaLab** | Alpha 因子实验室 | Polars + TA-Lib、时间序列算子、截面算子、ML模型 |
| **Optimization** | 参数优化 | 穷举法 + DEAP遗传算法、多进程并行 |
| **RPC** | 分布式通信 | ZeroMQ REQ/SUB 模式 |

**VnPy 核心技术栈**: Polars (高性能DataFrame)、TA-Lib (技术指标)、Scipy (统计)、SKLearn/LightGBM (机器学习)、Plotly (可视化)、DEAP (遗传算法)、ZeroMQ (RPC)

### 1.2 Auto-Trading 现有架构

Auto-Trading 是自建的期货自动化交易系统，已实现较完整的功能：

| 模块 | 关键实现 | 完成度 |
|------|----------|--------|
| **回测引擎** | 逐K线推进、多周期、组合回测 | ★★★★☆ |
| **参数优化** | 网格搜索、滚动前进、多品种验收 | ★★★★☆ |
| **稳健性检验** | CSCV(PBO)、参数平原、蒙特卡洛 | ★★★★☆ |
| **风险管理** | Kelly、波动率风控、动态暴露、组合风控 | ★★★★☆ |
| **策略库** | 10+ 趋势/震荡/波段策略 | ★★★☆☆ |
| **技术指标** | EMA/MACD/ATR/SAR/SuperTrend/Pinbar | ★★★☆☆ |
| **实盘交易** | CTP网关、模拟柜台、订单状态跟踪 | ★★★★☆ |
| **因子研究** | 衰减监控、多因子评分 | ★★☆☆☆ |
| **ML模型** | 无 | ☆☆☆☆☆ |

---

## 二、详细技术对比分析

### 2.1 技术指标算法 — Auto-Trading 缺失项

VnPy 的 `ta_function.py`、`ts_function.py`、`alpha_101.py`、`alpha_158.py` 实现了完整的因子算子库，对比 Auto-Trading 的差距：

#### 2.1.1 Auto-Trading 已有指标
- ✅ EMA / MACD / ATR / Parabolic SAR / SuperTrend
- ✅ Pinbar 形态识别 / 顶底背离检测
- ✅ 均线斜率（线性回归 + ATR归一化）

#### 2.1.2 Auto-Trading 缺失的高级技术指标

**A. 基础技术指标扩展（TA-Lib全覆盖）**

| 指标名称 | 算法核心 | 交易用途 | 优先级 |
|----------|----------|----------|--------|
| **RSI** | 100 - 100/(1+平均涨/平均跌) | 超买超卖、背离 | 🔴高 |
| **Bollinger Bands** | MA ± k×std | 波动率通道、突破 | 🔴高 |
| **Stochastic (KDJ)** | (close-low)/(high-low) 随机指标 | 超买超卖 | 🔴高 |
| **ADX** | +DI/-DI 趋势强度指数 | 趋势过滤 | 🔴高 |
| **CCI** | (price-MA)/(0.015×MAD) 商品通道 | 超买超卖 | 🟡中 |
| **William's %R** | (high-close)/(high-low) | 超买超卖 | 🟡中 |
| **Momentum (MOM)** | close - close[N] | 价格动量 | 🔴高 |
| **Rate of Change (ROC)** | (close/close[N]-1)×100 | 变化率 | 🔴高 |
| **OBV** | 累计成交量（涨跌加/减） | 量能趋势 | 🔴高 |
| **AD Line** | Accumulation/Distribution 能量线 | 资金流向 | 🟡中 |
| **Keltner Channel** | EMA ± ATR通道 | 波动率通道 | 🔴高 |
| **Donchian Channel** | N周期最高/最低 | 海龟突破 | 🔴高 |
| **Ichimoku Cloud** | 一目均衡表（转换线/基准线/先行带） | 趋势综合判断 | 🟡中 |
| **DMI/PDI/NDI** | 方向指标（+DI/-DI单独计算） | 趋势方向 | 🟡中 |
| **Chaikin Volatility** | (H-L)/(H+L) 的MA标准差 | 波动率 | 🟢低 |
| **Mass Index** | 9周期ATR的25周期指数和 | 趋势反转 | 🟢低 |
| **True Strength Index (TSI)** | 双平滑动量 | 趋势确认 | 🟡中 |

**B. VnPy 时间序列算子（ts_function.py 全集合）**

| 算子 | 功能 | 因子构造用途 |
|------|------|--------------|
| ts_delay | 固定窗口延迟值 | 构造N日前收益 |
| ts_min/max | 滚动极值 | 价格触顶/触底因子 |
| ts_argmin/argmax | 极值位置 | 距最近极值的距离 |
| ts_rank | 滚动百分位排名 | 价格在历史中的位置 |
| ts_sum/mean/std | 滚动统计量 | 波动率/趋势强度 |
| ts_slope | 线性回归斜率 | 趋势速度（已有，可复用） |
| ts_rsquare | 回归R² | 趋势稳定性 |
| ts_resi | 回归残差 | 价格偏离趋势程度 |
| ts_corr | 两序列相关系数 | 量价背离检测 |
| ts_cov | 协方差 | 联合波动 |
| ts_delta | 差分 | 动量加速度 |
| ts_decay_linear | 线性衰减加权 | 近期数据权重放大 |
| ts_product | 滚动乘积 | 复利累计效果 |
| ts_quantile | 分位数 | 极值因子 |

**C. Alpha-101/Alpha-158 因子公式**

VnPy 实现了完整的 **101个经典Alpha因子** 和 **158个扩展因子**。关键因子示例：

```python
# Alpha-001: 空头力量因子
alpha_001 = -1 * ts_rank(ts_sum(abs(close-open), 5), 20)

# Alpha-006: 非对称量价因子
alpha_006 = -1 * correlation(open, volume, 10)

# Alpha-018: 波动率调整动量
alpha_018 = -1 * rank(std(abs(close-open), 5)) * correlation(open, volume, 10)

# Alpha-024: 趋势强度因子（综合高低收量）
alpha_024 = (-1 * ts_corr(low, volume, 30)) * rank(rank(-1 * ts_delta(volume, 5)))

# Alpha-030: 反转因子
alpha_030 = -1 * rank(delta((close - open) / (high - low + 0.0001), 9))
```

**D. 可补全的形态识别**
- 🔴 **K线形态**: 吞没、早晨/黄昏之星、锤子线、射击之星、十字星、三只乌鸦/白鸽
- 🔴 **量能形态**: 放量突破、缩量整理、量价背离
- 🟡 **价格形态**: 双顶/底、头肩、三角形、旗形

### 2.2 因子研究框架 — Auto-Trading 重大缺失

VnPy 的 `AlphaLab` 实现了完整的**因子研究闭环**，Auto-Trading 仅有基础的衰减监控，差距巨大：

| 功能 | VnPy 实现 | Auto-Trading 现状 | 重要性 |
|------|-----------|-------------------|--------|
| **因子数据预处理** | 去极值(3σ/Z-Score)、截面/时序标准化、缺失值填充、中性化 | 简单YAML配置 | 🔴极高 |
| **因子绩效分析** | IC/IR/月度IC、分位收益曲线、Top-Bottom Spread、Alpha/Beta、因子换手率、秩自相关 | 因子衰减图 | 🔴极高 |
| **因子Tear Sheet** | 12张子图可视化（累计收益/IC分布/QQ图/分位统计/稳定性） | 无 | 🔴高 |
| **机器学习模型** | Lasso (SKLearn)、LightGBM、MLP神经网络 | 无 | 🔴高 |
| **模型回测** | 开仓/VWAP成交模式、逐日盯市PnL | 无 | 🟡中 |
| **因子表达式引擎** | 可组合因子（如 `ts_rank(close, 20) * (1 - ts_rank(volume, 20))`） | 硬编码策略逻辑 | 🔴高 |

### 2.3 回测引擎技术对比

| 维度 | VnPy | Auto-Trading | 改进方向 |
|------|------|--------------|----------|
| **K线回放** | 逐Bar推进 | ✅逐Bar+多周期合成 | Auto-Trading更优 |
| **滑点模型** | 简化为固定值 | ✅按市场状态自适应 | Auto-Trading更优 |
| **蒙特卡洛** | 无 | ✅已实现 | Auto-Trading更优 |
| **CSCV稳健性** | 无 | ✅已实现PBO | Auto-Trading更优 |
| **参数平原** | 无 | ✅已实现 | Auto-Trading更优 |
| **机器学习集成** | ✅ML模型预测→信号 | ❌无 | 🔴需引入 |
| **组合回测** | ✅已有Portfolio模块 | ✅已实现 | 相当 |
| **价差回测** | ✅Spread Trading模块 | ❌无 | 🟡可考虑 |
| **跨周期回测** | 单周期 | ✅双周期/多腿 | Auto-Trading更优 |
| **Walk Forward** | 基础GA优化 | ✅滚动前进优化 | Auto-Trading更优 |
| **分布式回测** | ✅ZeroMQ RPC | ❌单机 | 🟢可选 |

### 2.4 风险与资金管理对比

| 功能 | VnPy | Auto-Trading | 可增加 |
|------|------|--------------|--------|
| **Kelly公式** | 基础 | ✅已实现 | - |
| **组合风控** | 基础 | ✅已实现动态暴露 | - |
| **波动率目标** | 基础 | ✅ATR+滚动波动率 | - |
| **熔断机制** | 基础 | ✅已实现 | - |
| **因子中性化风险** | ✅Alpha框架内置 | ❌无 | 🔴高 |
| **相关性约束** | 无 | 部分实现 | 🔴高 |
| **尾部风险(CVaR)** | 无 | ❌无 | 🟡中 |
| **流动性调整敞口** | 无 | 部分考虑 | 🔴高 |
| **多层风控链** | 无 | ✅已实现risk_chain | Auto-Trading更优 |

---

## 三、升级改进方案（分阶段实施）

### 第一阶段：基础指标补全 + 因子研究框架

**目标**：在现有策略系统上补全完整技术指标库，并引入Alpha因子研究闭环

#### 3.1.1 技术指标库扩展

创建 `src/indicators/universal.py`：

```python
# 基于TA-Lib的完整指标封装
class UniversalIndicators:
    """统一技术指标计算接口"""
    
    # === 补全基础指标 ===
    def rsi(close: pd.Series, period: int = 14) -> pd.Series
    def bollinger_bands(close, period=20, nbdevup=2, nbdevdn=2) -> tuple[upper, middle, lower]
    def stochastic(high, low, close, fastk=14, slowk=3, slowd=3) -> tuple[k, d]
    def adx(high, low, close, period=14) -> pd.Series  # + plus_di, minus_di
    def momentum(close, period=10) -> pd.Series
    def rate_of_change(close, period=10) -> pd.Series
    def obv(close, volume) -> pd.Series
    def donchian_channel(high, low, period=20) -> tuple[upper, lower]
    def keltner_channel(high, low, close, ema_period=20, atr_period=10, mult=2) -> tuple[upper, middle, lower]
    def cci(high, low, close, period=20) -> pd.Series
    def williams_r(high, low, close, period=14) -> pd.Series
    def chaikin_ad(high, low, close, volume) -> pd.Series
    def ichimoku(high, low, close, tenkan=9, kijun=26, senkou=52) -> IchimokuResult
    
    # === K线形态识别 ===
    def detect_pattern(open, high, low, close) -> PatternResult
    # 吞没、十字星、锤子、射击之星、早晨/黄昏之星、三只乌鸦/白鸽
    
    # === VnPy时间序列算子 ===
    class TimeSeriesOps:
        @staticmethod
        def ts_delay(series: pd.Series, window: int) -> pd.Series
        @staticmethod
        def ts_min(series, window) -> pd.Series
        @staticmethod
        def ts_max(series, window) -> pd.Series
        @staticmethod
        def ts_rank(series, window) -> pd.Series
        @staticmethod
        def ts_slope(series, window) -> pd.Series
        @staticmethod
        def ts_rsquare(series, window) -> pd.Series
        @staticmethod
        def ts_resi(series, window) -> pd.Series
        @staticmethod
        def ts_corr(series1, series2, window) -> pd.Series
        @staticmethod
        def ts_decay_linear(series, window) -> pd.Series
```

#### 3.1.2 因子研究模块重构

创建 `src/factor/` 目录：

```
src/factor/
├── __init__.py
├── lab.py               # FactorLab 主实验室
├── expression.py        # 因子表达式解析引擎
├── processor.py         # 因子预处理（去极值/标准化/中性化/缺失值）
├── performance.py       # 因子绩效分析（IC/IR/分位收益/换手率/Alpha-Beta）
├── tear_sheet.py        # Tear Sheet 可视化（Plotly 12+子图）
├── datasets/
│   ├── __init__.py
│   ├── alpha_101.py     # 经典 Alpha101 因子公式集
│   ├── alpha_158.py     # 扩展 Alpha158 因子
│   └── custom.py        # 用户自定义因子集合
└── models/
    ├── __init__.py
    ├── template.py      # ML模型基类
    ├── lasso.py         # Lasso回归
    ├── lightgbm.py      # LightGBM
    └── mlp.py           # MLP神经网络
```

**关键实现要点**：

1. **因子预处理流水线** (`processor.py`)：
```python
class FactorProcessor:
    def winsorize_zscore(self, factor, z=3) -> pd.Series  # 3σ去极值
    def winsorize_mad(self, factor, k=3) -> pd.Series  # MAD去极值（更稳健）
    def standardize_cs(self, factor) -> pd.Series  # 截面Z-Score标准化
    def standardize_rank(self, factor) -> pd.Series  # 截面排名标准化
    def neutralize_market(self, factor, market_cap=None) -> pd.Series  # 市值中性化
    def fill_missing(self, factor, method='forward') -> pd.Series
```

2. **因子绩效分析** (`performance.py`)：
```python
class FactorAnalyzer:
    def calc_ic(self, factor, forward_return, method='spearman') -> pd.Series
    def calc_ic_summary(self, ic_series) -> dict
        # ic_mean, ic_std, ic_ir, ic_skew, ic_kurtosis, ic_jb_pvalue
    def quantile_returns(self, factor, forward_return, n_quantiles=10) -> pd.DataFrame
    def calc_turnover(self, factor_quantile, period) -> pd.Series
    def calc_rank_autocorrelation(self, factor, period=1) -> pd.Series
    def calc_alpha_beta(self, factor_returns, benchmark_returns) -> dict
    def create_full_tear_sheet(self, factor, forward_return) -> go.Figure
```

### 第二阶段：机器学习集成 + 因子驱动策略

**目标**：引入ML模型增强因子研究，实现因子→信号→交易的完整闭环

#### 3.2.1 ML模型集成

```python
# src/factor/models/
class MLStrategySignal:
    def train_lasso(self, features, labels) -> LassoModel
    def train_lightgbm(self, features, labels, valid_ratio=0.2) -> LightGBMModel
    def train_mlp(self, features, labels, hidden_layers=[64, 32]) -> MLPModel
    
    def predict_signals(self, model, new_features) -> pd.Series  # -1, 0, 1
    def feature_importance(self, model) -> pd.Series  # 因子重要性排序
```

#### 3.2.2 因子驱动策略模式

在现有策略框架中增加因子信号模式：

```yaml
# config/strategies/factor_momentum.yaml
strategy_type: factor_signal
params:
  factors:
    - name: alpha_momentum_024
      expression: "-1 * ts_corr(low, volume, 30) * rank(rank(-1 * ts_delta(volume, 5)))"
      weight: 0.4
    - name: alpha_residual_momentum
      expression: "ts_rank(ts_resi(close, 20), 10)"
      weight: 0.3
    - name: rsi_filter
      expression: "rsi(close, 14)"
      weight: 0.3
  
  signal_combine: weighted_sum  # weighted_sum / vote / ml
  entry_threshold: 0.3
  exit_threshold: 0.0
  ml_model: lightgbm
  label_horizon: 5
```

### 第三阶段：风险增强 + 组合优化

#### 3.3.1 相关系数约束与风险平价

```python
# src/risk/correlation.py
class CorrelationConstraint:
    def calc_correlation_matrix(self, returns_dict) -> pd.DataFrame
    def decorrelate_portfolio(self, strategies_returns, target_corr=0.3) -> dict[str, float]

# src/risk/risk_parity.py
class RiskParityAllocator:
    def risk_contribution(self, weights, covariance) -> pd.Series
    def equal_risk_weights(self, covariance_matrix) -> pd.Series
    def inverse_volatility_weights(self, volatilities) -> pd.Series
    def cvoc_weights(self, returns, target_vol=0.15) -> pd.Series
```

#### 3.3.2 因子中性化风控

```python
# src/risk/factor_neutral.py
class FactorNeutralRisk:
    def calc_factor_exposure(self, portfolio_returns, factor_returns) -> pd.DataFrame
    def neutralize_portfolio(self, weights, factor_exposures, target_exposure=0) -> pd.Series
    def style_diversification_score(self, factor_exposures) -> float
```

#### 3.3.3 高级风险度量

```python
# src/risk/advanced_metrics.py
class AdvancedRiskMetrics:
    def historical_var(self, returns, confidence=0.95) -> float
    def historical_cvar(self, returns, confidence=0.95) -> float
    def parametric_var(self, returns, confidence=0.95) -> float
    def cornish_fischer_var(self, returns, confidence=0.95) -> float
    def tail_risk_budget(self, returns_dict, total_cvar_budget=0.05) -> dict[str, float]
    def ulcer_index(self, equity_curve) -> float
    def max_drawdown_duration(self, equity_curve) -> int
```

### 第四阶段：价差交易 + 分布式架构（可选）

#### 3.4.1 价差交易模块

```python
# src/strategy/spread/
class SpreadEngine:
    def calc_spread(self, leg1, leg2, ratio=1) -> pd.Series
    def calc_zscore(self, spread, window=60) -> pd.Series
    def statistical_arbitrage(self, spread, entry_z=2, exit_z=0.5)
    def cointegration_test(self, series1, series2) -> float
```

#### 3.4.2 RPC分布式回测

```python
# src/distributed/ （参考 vnpy/rpc）
class DistributedBacktestClient:
    def launch_worker(self, num_workers=4, strategies=[])
    def submit_task(self, parameter_grid) -> AsyncResult
    def collect_results(self, async_results) -> pd.DataFrame
```

---

## 四、实施优先级与预估工作量

| 阶段 | 内容 | 优先级 | 预估工作量 | 核心价值 |
|------|------|--------|-----------|----------|
| **3.1.1** | 技术指标补全（20+指标） | 🔴紧急 | 1-2周 | 策略表达能力倍增 |
| **3.1.2** | 因子研究框架 | 🔴紧急 | 3-4周 | 从"拍脑袋"到"科学因子研究" |
| **3.2.1** | ML模型集成 | 🔴高 | 2-3周 | 非线性Alpha挖掘 |
| **3.2.2** | 因子驱动策略 | 🔴高 | 2周 | 策略开发效率提升10倍 |
| **3.3.1** | 风险平价/相关性约束 | 🟡中 | 2周 | 组合层面风险控制 |
| **3.3.2** | 因子中性化风控 | 🟡中 | 1-2周 | 风格暴露管理 |
| **3.3.3** | 高级风险度量 | 🟡中 | 1周 | 尾部风险量化 |
| **3.4.1** | 价差交易模块 | 🟢低 | 2-3周 | 策略范围扩展 |
| **3.4.2** | RPC分布式 | 🟢低 | 2周 | 大规模优化加速 |

---

## 五、总结

### 5.1 Auto-Trading 的核心优势（保持）

✅ **稳健性检验体系**（CSCV/PBO/参数平原/蒙特卡洛）— VnPy 没有  
✅ **多周期组合回测**（双周期/多腿并行）— VnPy 没有  
✅ **滚动前进参数优化**（Walk Forward）— VnPy 基础GA无法比  
✅ **多层风控链**（EARLY_RULES → SEND_RULES）— VnPy 没有  
✅ **自适应滑点模型** — VnPy 简化处理  
✅ **CTP实盘对接** — 成熟稳定

### 5.2 VnPy 带来的核心价值（必须引入）

🔴 **完整的因子研究闭环** — 从因子构造→预处理→绩效分析→可视化→模型训练→策略生成  
🔴 **机器学习增强** — Lasso/LightGBM/MLP 三种模型覆盖线性到非线性因子  
🔴 **101+158个世界级Alpha因子库** — 直接可用的因子公式集  
🔴 **表达式引擎** — 让策略开发从"写代码"变成"写因子公式"  
🔴 **20+补全的技术指标** — RSI/BOLL/KDJ/ADX等现代交易必备

### 5.3 实施建议

1. **先做第一阶段** — 这是后续所有工作的基础
2. **TA-Lib 依赖可先用纯Python/Pandas自实现替代** — 减少环境依赖
3. **因子预处理和绩效分析** 是最关键的"科学因子研究"环节
4. **保留 Auto-Trading 现有架构不动**，新模块作为可选插件层

---

## 六、关键源码参考

### VnPy 关键文件
- `vnpy/alpha/dataset/ta_function.py` — TA因子入口（RSI、ATR）
- `vnpy/alpha/dataset/ts_function.py` — 时间序列算子（ts_delay/ts_rank/ts_corr/ts_slope等20+）
- `vnpy/alpha/dataset/cs_function.py` — 截面算子
- `vnpy/alpha/dataset/alpha_101.py` — 经典101因子公式
- `vnpy/alpha/dataset/alpha_158.py` — 扩展158因子
- `vnpy/alpha/dataset/processor.py` — 因子预处理
- `vnpy/alpha/dataset/factor_performance.py` — 因子绩效分析（IC/分位收益/Alpha-Beta）
- `vnpy/alpha/strategy/backtesting.py` — Alpha策略回测
- `vnpy/alpha/model/models/lasso_model.py` — Lasso模型
- `vnpy/alpha/model/models/lgb_model.py` — LightGBM模型
- `vnpy/alpha/model/models/mlp_model.py` — MLP模型
- `vnpy/trader/optimize.py` — 参数优化（穷举+遗传算法）
- `vnpy/event/engine.py` — 事件驱动引擎
- `vnpy/rpc/` — ZeroMQ分布式通信

### Auto-Trading 关键文件
- `src/strategy/indicators.py` — 现有技术指标（EMA/MACD/ATR/SAR/SuperTrend）
- `src/strategy/cta_factors.py` — CTA因子
- `src/risk/service.py` — 风险管理服务
- `src/risk/kelly.py` — Kelly公式
- `src/backtest/engine.py` — 回测引擎
- `src/backtest/robustness.py` — CSCV/PBO稳健性
- `src/backtest/monte_carlo.py` — 蒙特卡洛

---

## 七、执行状态（2026-12-04，版本 60.21.11）

第一至第三阶段已全部落地，第四阶段（价差 + 分布式）已实现基础版本；另有超出原计划的一轮 VnPy 示例策略原版复刻。

| 计划项 | 状态 | 落地位置 |
|--------|------|----------|
| 3.1.1 技术指标补全 | ✅ | `src/indicators/` 7 子包 ~70 函数 |
| 3.1.2 因子研究框架 | ✅ | `src/factor/` + `datasets/` + `models/` |
| 3.2.1 ML 模型集成 | ✅ | LassoCV / LightGBM / MLP（`src/factor/models/ml.py`） |
| 3.2.2 因子驱动策略 | ✅ | `ExprRuleStrategy` + `src/research/expr_generator.py` |
| 3.3.1 风险平价/相关性约束 | ✅ | `src/risk/correlation.py` / `risk_parity.py` |
| 3.3.2 因子中性化风控 | ✅ | `src/risk/factor_neutral.py` |
| 3.3.3 高级风险度量 | ✅ | `src/risk/advanced_metrics.py` |
| 3.4.1 价差交易模块 | ✅ 基础版 | `SpreadEngine` + `SpreadRuleStrategy`（双品种待接） |
| 3.4.2 分布式回测 | ✅ 基础版 | `src/distributed/client.py`（无 GUI 入口） |
| （新增）VnPy 示例策略复刻 | ✅ | `keltner` / `turtle` / `multi_tf` / `multi_vote` / `dual_thrust` / `atr_rsi` |

**尚未完成**：SpreadRuleStrategy 双品种价差、DistributedBacktestClient 的 GUI 入口、Alpha101/158 批量与 tear_sheet 的 GUI 入口、`datasets/custom.py`。详见 `docs/路线图升级最终总结报告.md` 第 9 节与第 11 节。
