"""因子成绩单。

功能：给一条已经算好的因子打一张研究用的成绩单，看它和后面的涨跌有没有关系。
这张表只给人看、给研究脚本看，不会生成订单，也不会改实盘候选池的通过规则。

原理（对齐 Alphalens 的做法，但去掉它默认带前视的极值过滤）：
1. 因子和价格按同一根 K 线的时间对齐。
2. 前向收益 = 未来若干根的涨跌幅。计算时用到了当时还没发生的价格，
   所以结果里固定写着 uses_future_return=True。这段数字不能拿去当开仓条件。
3. 每个交易日（这里是每一根 K 线）上，用 Spearman 秩相关衡量因子和前向收益是否同向。
4. 把因子切成若干个人数相近的组，看最高组和最低组之后的平均涨跌是否分开。
5. 单合约没有「一篮子股票」可以算换手，所以换手改成：相邻两根是否换了分组。
6. 不做「按全样本标准差删点」。Alphalens 默认删掉 20 倍标准差之外的点，
   那个阈值用了整段样本，等于偷看了未来的波动，这里明确关掉。

可交易候选只是这张成绩单自己的研究标记：样本够、1 期秩相关绝对值达到门槛、
并且最高组的前向收益与秩相关同号。随机噪声通常过不了这道门槛。
即使标成候选，也仍然不下单。现有因子扫描的「可交易候选」门槛不读这个字段。
"""

from __future__ import annotations

from typing import Any

import numpy as np
import pandas as pd


def factor_scorecard(
    factor: pd.Series,
    price: pd.Series,
    *,
    periods: tuple[int, ...] = (1, 5, 10),
    quantiles: int = 5,
    min_obs: int = 60,
    min_abs_ic: float = 0.03,
) -> dict[str, Any]:
    """计算一张因子成绩单。

    参数:
        factor: 因子值，索引是 K 线时间。
        price: 同一索引上的价格（建议用收盘价）。
        periods: 向前看几根。默认 1、5、10。
        quantiles: 分成几组。样本太少时会自动减少组数。
        min_obs: 1 期有效样本少于此数时，不能标成研究候选。
        min_abs_ic: 1 期秩相关绝对值低于此数时，不能标成研究候选。

    返回:
        字典。uses_future_return 恒为 True。tradable_candidate 只表示研究标记。
        zscore_filter 恒为 False，表示没有做全样本极值过滤。
    """
    aligned = _align(factor, price)
    report: dict[str, Any] = {
        "uses_future_return": True,
        "zscore_filter": False,
        "places_orders": False,
        "n": int(len(aligned)),
        "periods": {},
        "quantiles": int(max(2, quantiles)),
        "quantile_mean_forward": {},
        "top_bottom_spread": None,
        "turnover": None,
        "tradable_candidate": False,
        "reason": "",
    }
    if aligned.empty or not periods:
        report["reason"] = "没有对齐上的因子和价格"
        return report

    # 分组只用当期因子，不使用未来收益。未来收益只出现在评价列里。
    labels = _quantile_labels(aligned["factor"], quantiles)
    report["quantiles"] = int(labels.max()) if labels.notna().any() else 0
    if labels.notna().any():
        changed = labels.ne(labels.shift(1))
        # 第一根没有「上一根」，不计入换手。
        report["turnover"] = float(changed.iloc[1:].mean()) if len(changed) > 1 else 0.0

    primary_ic = None
    primary_n = 0
    primary_spread = None
    for period in periods:
        step = int(period)
        if step <= 0:
            continue
        forward = aligned["price"].pct_change(step).shift(-step)
        pair = pd.DataFrame({"factor": aligned["factor"], "forward": forward}).dropna()
        ic = _spearman(pair["factor"], pair["forward"]) if len(pair) >= 3 else None
        entry: dict[str, Any] = {
            "n": int(len(pair)),
            "spearman_ic": ic,
            "forward_column": f"forward_{step}",
        }
        report["periods"][str(step)] = entry
        if step == int(periods[0]):
            primary_ic = ic
            primary_n = int(len(pair))
            if labels.notna().any():
                grouped = pair.assign(q=labels.reindex(pair.index)).dropna(subset=["q"])
                means = grouped.groupby("q")["forward"].mean()
                report["quantile_mean_forward"] = {str(int(k)): float(v) for k, v in means.items()}
                if len(means) >= 2:
                    primary_spread = float(means.iloc[-1] - means.iloc[0])
                    report["top_bottom_spread"] = primary_spread

    candidate, reason = _candidate(
        n=primary_n,
        ic=primary_ic,
        spread=primary_spread,
        min_obs=min_obs,
        min_abs_ic=min_abs_ic,
    )
    report["tradable_candidate"] = candidate
    report["reason"] = reason
    return report


def _align(factor: pd.Series, price: pd.Series) -> pd.DataFrame:
    """把因子和价格对齐到同一时间索引，丢掉缺值。"""
    left = pd.Series(factor, copy=False).astype(float)
    right = pd.Series(price, copy=False).astype(float)
    frame = pd.concat([left.rename("factor"), right.rename("price")], axis=1, join="inner")
    return frame.replace([np.inf, -np.inf], np.nan).dropna()


def _quantile_labels(values: pd.Series, quantiles: int) -> pd.Series:
    """按因子值分组。样本不够分成这么多组时减少组数；仍然分不开就全部为空。"""
    clean = values.dropna()
    groups = int(max(2, quantiles))
    while groups >= 2:
        try:
            labels = pd.qcut(clean, groups, labels=False, duplicates="drop")
        except ValueError:
            groups -= 1
            continue
        if labels.nunique(dropna=True) >= 2:
            return labels.astype(float)
        groups -= 1
    return pd.Series(np.nan, index=values.index)


def _spearman(left: pd.Series, right: pd.Series) -> float | None:
    """Spearman 秩相关。常数序列没有秩相关，返回 None。"""
    if left.nunique(dropna=True) < 2 or right.nunique(dropna=True) < 2:
        return None
    value = left.corr(right, method="spearman")
    if value is None or pd.isna(value):
        return None
    return float(value)


def _candidate(
    *,
    n: int,
    ic: float | None,
    spread: float | None,
    min_obs: int,
    min_abs_ic: float,
) -> tuple[bool, str]:
    """研究候选规则。任何一条不满足都保持 False，避免噪声被写成可交易。"""
    if ic is None or n < int(min_obs):
        return False, "样本不足或因子、收益没有秩相关，不标成研究候选"
    if abs(ic) < float(min_abs_ic):
        return False, "1 期秩相关绝对值低于门槛，不标成研究候选"
    if spread is None:
        return False, "分组收益算不出来，不标成研究候选"
    # 秩相关为正时期望最高组更好；为负时期望最高组更差。方向相反说明分组和相关矛盾。
    if ic > 0 and spread <= 0:
        return False, "秩相关为正但最高组并不更好，不标成研究候选"
    if ic < 0 and spread >= 0:
        return False, "秩相关为负但最高组并不更差，不标成研究候选"
    return True, "仅研究标记：样本和秩相关过门槛。不下单，也不改现有因子池规则"


def preserve_scan_verdict(verdict: str, report: dict[str, Any]) -> str:
    """成绩单不能改扫描结论。

    原理：扫描里的「可交易 / 观察」来自 FDR 和样本外。成绩单自己的
    tradable_candidate 只是另一张研究表的标记，即使为 True 也必须把原来的
    结论原样返回。调用方不许拿返回值去写 Regularity.verdict。
    """
    del report  # 故意不读成绩单，避免以后有人靠这个函数改结论
    return str(verdict or "")


def _factor_series(item: Any, bars: pd.DataFrame) -> pd.Series | None:
    """按扫描条目取出一条因子。取不到就返回 None，不发明数值。

    单因子用研究目录里已经登记的算法重算一列。带表达式的用表达式。
    双因子组合和 Alpha 批量没有单独一列，调用方改写成说明，不改结论。
    """
    key = str(getattr(item, "id", "") or "")
    base = key.split("|h", 1)[0]
    details = getattr(item, "details", None) or {}
    expr = str(details.get("expr") or "")
    if expr and not expr.startswith("__alpha__:"):
        from src.factor.expression import eval_factor_expr

        # 与扫描相同，默认先移位，避免成绩单比扫描多看一根未来。
        return eval_factor_expr(expr, bars, shift_protection=True)
    from src.research.factors import FACTOR_BY_ID, compute_factor_frame

    if base not in FACTOR_BY_ID:
        return None
    frame = compute_factor_frame(bars)
    if base not in frame.columns:
        return None
    return frame[base]


def build_scorecard_notes(
    items: list[Any],
    bars_by_symbol: dict[str, pd.DataFrame],
) -> list[dict[str, Any]]:
    """给已经扫完的条目附上成绩单说明。不修改条目的 verdict。

    原理：先记住扫描结论，再算成绩单，最后用 preserve_scan_verdict 把结论原样带回。
    只展示每个条目的第一个有 K 线的品种，避免同一条因子在页面上重复很多遍。
    算不出来时写明原因，仍然把原来的可交易/观察留在结果里。
    """
    notes: list[dict[str, Any]] = []
    # 同一个品种的 K 线只取一次。某一条算失败只跳过这一条，不丢掉其余成绩单。
    factor_frames: dict[str, pd.DataFrame] = {}
    for item in items or []:
        verdict = str(getattr(item, "verdict", "") or "")
        title = str(getattr(item, "title", "") or getattr(item, "id", "") or "未命名")
        symbol = ""
        series = None
        failed = ""
        for name in list(getattr(item, "symbols", None) or []):
            bars = bars_by_symbol.get(str(name))
            if bars is None or len(bars) == 0 or "close" not in getattr(bars, "columns", []):
                continue
            symbol = str(name)
            if symbol not in factor_frames:
                factor_frames[symbol] = bars
            try:
                series = _factor_series(item, factor_frames[symbol])
            except Exception as exc:  # noqa: BLE001  单条算失败只跳过这一条
                series = None
                failed = str(exc)
            break
        if series is None or not symbol:
            report = {
                "uses_future_return": False,
                "places_orders": False,
                "tradable_candidate": False,
                "reason": failed or "这条没有单独一列因子（组合因子或缺少 K 线），不重算成绩单",
            }
        else:
            price = pd.to_numeric(factor_frames[symbol]["close"], errors="coerce")
            report = factor_scorecard(series, price)
        kept = preserve_scan_verdict(verdict, report)
        # 防御：就算上面的函数被改坏，也不把成绩单写回扫描对象。
        if hasattr(item, "verdict"):
            item.verdict = verdict
        periods = report.get("periods") if isinstance(report.get("periods"), dict) else {}
        primary = periods.get("1") if isinstance(periods.get("1"), dict) else {}
        ic = primary.get("spearman_ic") if isinstance(primary, dict) else None
        ic_text = "算不出" if ic is None else f"{float(ic):+.3f}"
        tag = {"tradable": "可交易", "observe": "观察"}.get(kept, "候选" if kept else "未分类")
        if report.get("uses_future_return"):
            research_tag = "是" if report.get("tradable_candidate") else "否"
            line = (
                f"{title}（{symbol or '无品种'}）· 扫描结论仍是「{tag}」。"
                f"成绩单研究候选：{research_tag}。用了未来涨跌，不会下单。"
                f"1 期秩相关 {ic_text}。{report.get('reason') or ''}"
            )
        else:
            line = (
                f"{title}（{symbol or '无品种'}）· 扫描结论仍是「{tag}」。"
                f"这条不单独出成绩单，不会下单，也不改结论。{report.get('reason') or ''}"
            )
        notes.append(
            {
                "title": title,
                "symbol": symbol,
                "scan_verdict": kept,
                "scorecard_candidate": bool(report.get("tradable_candidate")),
                "uses_future_return": bool(report.get("uses_future_return")),
                "places_orders": False,
                "line": line,
            }
        )
    return notes


def format_scorecard_section(notes: list[dict[str, Any]] | None) -> str:
    """研究页底部的成绩单文字。第一句固定声明用了未来涨跌、不会下单。"""
    lines = [
        "",
        "因子成绩单（用了未来涨跌，只给人看，不会下单，也不改上面的可交易/观察）",
    ]
    if not notes:
        lines.append("这次没有可展示的成绩单。扫描结论保持原样。")
        return "\n".join(lines)
    lines.extend(str(item.get("line") or "") for item in notes)
    return "\n".join(lines)
