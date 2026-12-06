"""
因子表达式引擎：把字符串公式（如 "ts_rank(close, 20) - ts_mean(close, 60)"）解析并安全执行。

设计：
- 用 ast 模块解析字符串，严格白名单检查（只允许允许的函数/变量/运算符）
- 不允许 import / lambda / 属性访问 / 下标 等任意 Python 结构
- 在受限 namespace 里 eval，namespace = {"close": Series, "open": Series, "ts_rank": fn, ...}
- 出错时给出清晰的中文报错，方便写因子的人定位
"""

from __future__ import annotations

import ast
from typing import Any

import numpy as np
import pandas as pd


# ── 允许的函数名 → 实现 ──────────────────────────────────────────────────────

_ALLOWED_FN_NAMES: tuple[str, ...] = (
    # timeseries 算子（高频使用）
    "ts_delay", "ts_min", "ts_max", "ts_rank", "ts_mean", "ts_std", "ts_var",
    "ts_slope", "ts_rsquare", "ts_resi", "ts_corr", "ts_cov", "ts_delta",
    "ts_decay_linear", "ts_product", "ts_argmax", "ts_argmin", "ts_quantile", "ts_sum",
    # 截面算子（单品种退化版）
    "rank", "log", "abs_", "sign", "delta",
    # 基础指标
    "rsi", "momentum", "rate_of_change", "obv", "obv_slope", "williams_r",
    "chaikin_ad", "typical_price",
    # 通道
    "bollinger_bands", "bollinger_position", "bollinger_bandwidth",
    "donchian_channel", "donchian_position",
    "keltner_channel", "channel_position",
    # 趋势
    "adx", "plus_di", "minus_di", "cci",
    # 随机指标
    "stochastic", "stoch_fast", "stochrsi", "kdj",
    # Python 内置（安全的数学）
    "min", "max", "abs", "sum", "pow",
    # 常数
    "np",
)


def _build_namespace(df: pd.DataFrame) -> dict[str, Any]:
    """构造 eval 用的受限 namespace。

    变量名 = DataFrame 列名，函数名从 src.indicators 导入。
    """
    from src.indicators import (
        ts_delay, ts_min, ts_max, ts_rank, ts_mean, ts_std, ts_var,
        ts_slope, ts_rsquare, ts_resi, ts_corr, ts_cov, ts_delta,
        ts_decay_linear, ts_product, ts_argmax, ts_argmin, ts_quantile, ts_sum,
        rank, log, abs_, sign, delta,
        rsi, momentum, rate_of_change, obv, obv_slope, williams_r,
        chaikin_ad, typical_price,
        bollinger_bands, bollinger_position, bollinger_bandwidth,
        donchian_channel, donchian_position,
        keltner_channel, channel_position,
        adx, plus_di, minus_di, cci,
        stochastic, stoch_fast, stochrsi, kdj,
    )

    ns: dict[str, Any] = {
        # Python 内置数学（安全）
        "min": min, "max": max, "abs": abs, "sum": sum, "pow": pow,
        "np": np,
        # 指标函数
        "ts_delay": ts_delay, "ts_min": ts_min, "ts_max": ts_max,
        "ts_rank": ts_rank, "ts_mean": ts_mean, "ts_std": ts_std,
        "ts_var": ts_var, "ts_slope": ts_slope, "ts_rsquare": ts_rsquare,
        "ts_resi": ts_resi, "ts_corr": ts_corr, "ts_cov": ts_cov,
        "ts_delta": ts_delta, "ts_decay_linear": ts_decay_linear,
        "ts_product": ts_product, "ts_argmax": ts_argmax, "ts_argmin": ts_argmin,
        "ts_quantile": ts_quantile, "ts_sum": ts_sum,
        "rank": rank, "log": log, "abs_": abs_, "sign": sign, "delta": delta,
        "rsi": rsi, "momentum": momentum, "rate_of_change": rate_of_change,
        "obv": obv, "obv_slope": obv_slope, "williams_r": williams_r,
        "chaikin_ad": chaikin_ad, "typical_price": typical_price,
        "bollinger_bands": bollinger_bands, "bollinger_position": bollinger_position,
        "bollinger_bandwidth": bollinger_bandwidth,
        "donchian_channel": donchian_channel, "donchian_position": donchian_position,
        "keltner_channel": keltner_channel, "channel_position": channel_position,
        "adx": adx, "plus_di": plus_di, "minus_di": minus_di, "cci": cci,
        "stochastic": stochastic, "stoch_fast": stoch_fast, "stochrsi": stochrsi,
        "kdj": kdj,
    }
    # DataFrame 列名 → Series
    for col in df.columns:
        ns[str(col)] = pd.to_numeric(df[col], errors="coerce")
    return ns


# ── AST 白名单检查 ────────────────────────────────────────────────────────────

def _check_ast(node: ast.AST, allowed_vars: set[str]) -> None:
    """递归检查 AST 节点，遇到不允许的结构抛 ValueError。"""
    allowed_binop = (
        ast.Add, ast.Sub, ast.Mult, ast.Div, ast.FloorDiv, ast.Mod, ast.Pow,
    )
    allowed_unary = (ast.UAdd, ast.USub)
    allowed_cmp = (ast.Lt, ast.LtE, ast.Gt, ast.GtE, ast.Eq, ast.NotEq)
    allowed_bool = (ast.And, ast.Or)

    if isinstance(node, ast.Expression):
        _check_ast(node.body, allowed_vars)
    elif isinstance(node, ast.Constant):
        return  # 数字/字符串常量 OK
    elif isinstance(node, ast.Name):
        if node.id not in allowed_vars:
            raise ValueError(f"不允许使用变量名 '{node.id}'，允许的列: {sorted(allowed_vars)}")
    elif isinstance(node, ast.Call):
        if isinstance(node.func, ast.Name):
            if node.func.id not in _ALLOWED_FN_NAMES:
                raise ValueError(f"不允许调用函数 '{node.func.id}'。允许的: {sorted(_ALLOWED_FN_NAMES)}")
        else:
            raise ValueError("只允许直接调用函数名（不允许 f(...)(...) 这种嵌套调用语法）")
        for arg in node.args:
            _check_ast(arg, allowed_vars)
        for kw in node.keywords:
            _check_ast(kw.value, allowed_vars)
    elif isinstance(node, ast.BinOp):
        if not isinstance(node.op, allowed_binop):
            raise ValueError(f"不允许运算符 {type(node.op).__name__}")
        _check_ast(node.left, allowed_vars)
        _check_ast(node.right, allowed_vars)
    elif isinstance(node, ast.UnaryOp):
        if not isinstance(node.op, allowed_unary):
            raise ValueError(f"不允许一元运算符 {type(node.op).__name__}")
        _check_ast(node.operand, allowed_vars)
    elif isinstance(node, ast.Subscript):
        # 只允许 Tuple[0] / fn(...)[1] 这种整数下标解包
        if not isinstance(node.slice, ast.Constant) or not isinstance(node.slice.value, int):
            raise ValueError("只允许整数下标访问（不允许 [1:5] 或变量下标）")
        _check_ast(node.value, allowed_vars)
    elif isinstance(node, ast.Compare):
        if not isinstance(node.ops[0], allowed_cmp):
            raise ValueError(f"不允许比较运算符 {type(node.ops[0]).__name__}")
        _check_ast(node.left, allowed_vars)
        for c in node.comparators:
            _check_ast(c, allowed_vars)
    elif isinstance(node, ast.BoolOp):
        if not isinstance(node.op, allowed_bool):
            raise ValueError(f"不允许布尔运算符 {type(node.op).__name__}")
        for v in node.values:
            _check_ast(v, allowed_vars)
    elif isinstance(node, ast.IfExp):
        # 允许三元表达式 a if cond else b
        _check_ast(node.test, allowed_vars)
        _check_ast(node.body, allowed_vars)
        _check_ast(node.orelse, allowed_vars)
    else:
        raise ValueError(f"不允许的语法结构: {type(node).__name__}")


# ── 主入口 ───────────────────────────────────────────────────────────────────

def eval_factor_expr(
    expr: str,
    df: pd.DataFrame,
    shift_protection: bool = True,
) -> pd.Series:
    """把表达式字符串解析成因子值 Series。

    用法：
        factor = eval_factor_expr("ts_rank(close, 20) - ts_mean(close, 60)", df)
        # 默认自动 shift(1) 防前视偏差：用昨天收盘时能算出的因子值，预测今天开始的未来收益

    约束：
    - 只允许 src.indicators 里 ~55 个函数
    - 变量名只能是 df 的列名
    - 不允许属性访问、下标、lambda、import、生成器表达式
    - 数学运算符仅允许 + - * / // % ** 和一元 +/-

    shift_protection:
        True  (默认) → 返回结果 .shift(1)，把因子值对齐到"t-1 根"，
                       避免用当前 bar 的 close/high/low/volume 直接预测未来收益。
                       这是防因子泄露的核心机制：因子和未来收益时间轴互斥。
        False → 不 shift，返回表达式原生结果（仅当你确定表达式本身已含滞后时使用，
                       例如 ts_delay(close, 5) 或已手动 .shift(2)）。
    """
    if not isinstance(expr, str) or not expr.strip():
        raise ValueError("因子表达式必须是非空字符串")

    # AST 解析 + 白名单
    try:
        tree = ast.parse(expr.strip(), mode="eval")
    except SyntaxError as e:
        raise ValueError(f"表达式语法错误: {e.msg} (行 {e.lineno})") from None

    allowed_vars = set(df.columns.astype(str)) | {"np"} | set(_ALLOWED_FN_NAMES)
    _check_ast(tree, allowed_vars)

    # 构造 namespace
    ns = _build_namespace(df)

    # 安全 eval（compile 后 globals=ns）
    try:
        result = eval(compile(tree, "<factor_expr>", "eval"), ns)  # noqa: S307 白名单已校验
    except Exception as e:  # noqa: BLE001
        raise ValueError(f"表达式运行错误: {e}") from None

    # 结果必须是 Series（或能转 Series）
    if isinstance(result, tuple):
        raise ValueError(
            "该函数返回 tuple，请取单个元素（例如 bollinger_bands(close, 20)[0] → middle）。"
            "或者改用 bollinger_position(close) 这样直接返回 Series 的函数。"
        )
    # 统一转 Series（如果是纯数值常量）
    if isinstance(result, (int, float, np.integer, np.floating)):
        result = pd.Series(float(result), index=df.index)
    if not isinstance(result, pd.Series):
        raise ValueError(f"表达式结果类型 {type(result).__name__} 不是 Series/数值，无法用作因子")

    # ── 前视偏差防护 ────────────────────────────────────────────────────────
    # 把因子值整体向后移 1 根：因子在 bar t 收盘时才算完，
    # 用它预测 bar t+1 → t+N 的收益。避免用 close[t] 直接预测 forward_return(t)。
    # rolling 窗口的前几根天然是 NaN，shift(1) 最多让 NaN 多 1 根，对因子有效样本数影响微乎其微。
    if shift_protection:
        result = result.shift(1)

    return result


def build_factor_frame_from_exprs(
    exprs: dict[str, str],
    df: pd.DataFrame,
    shift_protection: bool = True,
) -> pd.DataFrame:
    """批量算多条表达式因子，返回 DataFrame。key=因子名，value=Series。

    shift_protection: 透传给 eval_factor_expr，默认 True（自动 shift(1) 防泄露）。
    """
    out = pd.DataFrame(index=df.index)
    for name, expr in exprs.items():
        try:
            out[name] = eval_factor_expr(expr, df, shift_protection=shift_protection)
        except Exception:  # noqa: BLE001
            out[name] = np.nan
    return out


def list_available_functions() -> list[str]:
    """返回允许的函数名清单（给 UI 或文档用）。"""
    return sorted(_ALLOWED_FN_NAMES)
