"""Layer 2: 品种级风控（Per-Symbol Risk）.

跨腿聚合到同一合约/品种的风控。Layer 1 只管每条腿自己，
Layer 2 把所有腿在同一合约上的多空敞口加总，检查净/毛敞口、板块集中度、交割月等。

设计风格和 leg_risk.py 完全一致：Policy / State / evaluate_* / record_*。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

# ─── 板块映射 ─────────────────────────────────────────────────────────────
# 从合约代码（如 "lh2703"）推断板块。fallback 规则覆盖主流品种。
# 完整映射由 config.yaml 的 contracts[*].sector 提供，这里只做兜底。

_SECTOR_FALLBACK: dict[str, str] = {
    # 黑色系
    "rb": "black", "hc": "black", "ss": "black", "wr": "black", "i": "black",
    "j": "black", "jm": "black",
    # 化工
    "fu": "chemical", "sc": "chemical", "ta": "chemical", "ma": "chemical",
    "pp": "chemical", "v": "chemical", "pg": "chemical", "eg": "chemical",
    "eb": "chemical", "ur": "chemical",
    # 农产品
    "c": "agri", "m": "agri", "y": "agri", "p": "agri", "oi": "agri",
    "rs": "agri", "a": "agri", "b": "agri", "jd": "agri", "lh": "agri",
    # 贵金属
    "au": "metal", "ag": "metal",
    # 有色金属
    "cu": "nonfer", "al": "nonfer", "zn": "nonfer", "pb": "nonfer",
    "ni": "nonfer", "sn": "nonfer", "bc": "nonfer",
    # 股指
    "if": "equity", "ic": "equity", "ih": "equity", "im": "equity",
    # 国债
    "t": "bond", "tf": "bond", "ts": "bond", "tl": "bond",
}


def infer_sector(symbol: str) -> str:
    """从合约代码推断板块，返回 'unknown' 表示没匹配上。

    优先 2 字符（rb/hc/fu/lh/ag/cu），再 3 字符（IF/IC/IH/TF/TS），
    最后 1 字符兜底（T 等单字母品种）。全部 key 转小写查 fallback map，
    避免 IF/if/iF 这种大小写差异漏匹配。
    """
    s = symbol.upper().lstrip("Kk")
    # 先尝试 2 字符（rb/hc/ag）
    if len(s) >= 2:
        key = s[:2].lower()
        if key in _SECTOR_FALLBACK:
            return _SECTOR_FALLBACK[key]
    # 再尝试 3 字符（IF2 / IC2 / TF2 ... 带月份首位的）
    if len(s) >= 3:
        key3 = s[:3].lower()
        if key3 in _SECTOR_FALLBACK:
            return _SECTOR_FALLBACK[key3]
    # 最后 1 字符兜底（T / IF 单字符品种，纯指数代码）
    if len(s) >= 1:
        key1 = s[:1].lower()
        if key1 in _SECTOR_FALLBACK:
            return _SECTOR_FALLBACK[key1]
    return "unknown"


# ─── 数据模型 ─────────────────────────────────────────────────────────────

@dataclass(frozen=True)
class SymbolRiskPolicy:
    """品种级风控配置。"""

    # 单品种敞口（单位：手）
    max_net_exposure_per_symbol: int = 0     # 0 = 不限；多 - 空 的绝对值
    max_gross_exposure_per_symbol: int = 0   # 0 = 不限；|多| + |空|

    # 板块集中度（% 总权益）
    max_sector_concentration_pct: float = 0.0  # 0 = 不限

    # 交割月风控
    delivery_warn_days_before: int = 7   # 进入交割月前 N 天告警
    delivery_flatten_days_before: int = 3  # 进入交割月前 N 天自动减仓到 0

    # 板块覆盖（允许覆盖 fallback 推断）
    sector_overrides: dict[str, str] = field(default_factory=dict)

    @classmethod
    def from_dict(cls, raw: dict[str, Any] | None) -> "SymbolRiskPolicy":
        r = raw or {}
        return cls(
            max_net_exposure_per_symbol=int(r.get("max_net_exposure_per_symbol") or 0),
            max_gross_exposure_per_symbol=int(r.get("max_gross_exposure_per_symbol") or 0),
            max_sector_concentration_pct=float(r.get("max_sector_concentration_pct") or 0),
            delivery_warn_days_before=int(r.get("delivery_warn_days_before") or 7),
            delivery_flatten_days_before=int(r.get("delivery_flatten_days_before") or 3),
            sector_overrides=dict(r.get("sector_overrides") or {}),
        )

    def sector_of(self, symbol: str) -> str:
        return self.sector_overrides.get(symbol) or infer_sector(symbol)


@dataclass
class PositionSnapshot:
    """某合约的跨腿聚合敞口。全局管理器每次评估前刷新一次。"""

    symbol: str
    long_lots: int = 0
    short_lots: int = 0

    @property
    def net(self) -> int:
        return self.long_lots - self.short_lots

    @property
    def gross(self) -> int:
        return self.long_lots + self.short_lots


@dataclass
class SymbolRiskState:
    """品种级运行时状态。"""

    # symbol -> PositionSnapshot
    positions: dict[str, PositionSnapshot] = field(default_factory=dict)

    # 当前权益（板块集中度分母）
    equity: float = 0.0

    # 板块聚合：sector -> total_gross_lots
    sector_gross: dict[str, int] = field(default_factory=dict)


# ─── 快照刷新 ─────────────────────────────────────────────────────────────

def refresh_positions(
    state: SymbolRiskState,
    positions_by_symbol: dict[str, PositionSnapshot],
    *,
    equity: float,
    multiplier: dict[str, float] | None = None,
    policy: SymbolRiskPolicy | None = None,
) -> SymbolRiskState:
    """从各腿汇总位置，刷新 state.positions 和 state.sector_gross。

    multiplier 是 symbol -> multiplier 映射（用于按板块统计毛敞口的价值）。
    policy.sector_of() 用于板块映射。
    """
    state = SymbolRiskState(
        positions=dict(positions_by_symbol),
        equity=equity,
    )
    # 板块聚合
    sector_gross: dict[str, int] = {}
    for sym, snap in state.positions.items():
        sector = policy.sector_of(sym) if policy else infer_sector(sym)
        sector_gross[sector] = sector_gross.get(sector, 0) + snap.gross
    state.sector_gross = sector_gross
    return state


# ─── 纯函数评估 ───────────────────────────────────────────────────────────

def _check_symbol_net_exposure(
    policy: SymbolRiskPolicy,
    state: SymbolRiskState,
    symbol: str,
    new_long: int,
    new_short: int,
) -> str:
    limit = int(policy.max_net_exposure_per_symbol or 0)
    if limit <= 0:
        return ""
    net = abs(new_long - new_short)
    if net > limit:
        return f"品种[{symbol}]净敞口 {net} 手已超限额 {limit}"
    return ""


def _check_symbol_gross_exposure(
    policy: SymbolRiskPolicy,
    state: SymbolRiskState,
    symbol: str,
    new_long: int,
    new_short: int,
) -> str:
    limit = int(policy.max_gross_exposure_per_symbol or 0)
    if limit <= 0:
        return ""
    gross = new_long + new_short
    if gross > limit:
        return f"品种[{symbol}]毛敞口 {gross} 手已超限额 {limit}"
    return ""


def _check_sector_concentration(
    policy: SymbolRiskPolicy,
    state: SymbolRiskState,
    symbol: str,
    new_long: int,
    new_short: int,
    multiplier: dict[str, float] | None = None,
) -> str:
    limit_pct = float(policy.max_sector_concentration_pct or 0)
    if limit_pct <= 0:
        return ""
    if state.equity <= 0:
        return ""
    multiplier = multiplier or {}
    sector = policy.sector_of(symbol)
    # 当前板块毛手数（不包含本 symbol）
    current_sector_gross = state.sector_gross.get(sector, 0) - state.positions.get(symbol, PositionSnapshot(symbol)).gross
    # 加上本次下单后本 symbol 的毛手数
    new_symbol_gross = new_long + new_short
    new_sector_gross = current_sector_gross + new_symbol_gross
    # 近似按合约价值估算板块集中度：每手价值 = price * multiplier；简化用手数 × multiplier 总和
    # 但评估阶段我们没有 price，只能用手数 × multiplier 做 proxy
    mult = float(multiplier.get(symbol, 10.0) or 10.0)
    # 当前板块已占用价值（不含本 symbol）
    current_sector_value = sum(
        state.positions.get(s, PositionSnapshot(s)).gross * float(multiplier.get(s, 10.0) or 10.0)
        for s in state.positions
        if policy.sector_of(s) == sector and s != symbol
    )
    # 加上本次下单后本 symbol 的新增价值
    new_sector_value = current_sector_value + new_symbol_gross * mult
    pct = new_sector_value / state.equity * 100.0
    if pct > limit_pct:
        return f"板块[{sector}]集中度 {pct:.1f}% 已超限额 {limit_pct:.1f}%"
    return ""


def evaluate_open(
    policy: SymbolRiskPolicy,
    state: SymbolRiskState,
    *,
    symbol: str,
    side: str,            # "buy_open" | "sell_open"
    volume: int = 1,
    multiplier: dict[str, float] | None = None,
) -> tuple[bool, str]:
    """评估某合约此刻能不能开仓。纯函数。

    把本次下单 volume 叠加到 state.positions 上看会不会超。
    """
    current = state.positions.get(symbol, PositionSnapshot(symbol=symbol))
    if side in ("buy_open", "long", "buy"):
        new_long = current.long_lots + volume
        new_short = current.short_lots
    elif side in ("sell_open", "short", "sell"):
        new_long = current.long_lots
        new_short = current.short_lots + volume
    else:
        return False, f"未知 side: {side}"

    reason = _check_symbol_net_exposure(policy, state, symbol, new_long, new_short) \
        or _check_symbol_gross_exposure(policy, state, symbol, new_long, new_short) \
        or _check_sector_concentration(policy, state, symbol, new_long, new_short, multiplier)
    if reason:
        return False, reason
    return True, "通过"


def evaluate_close(
    policy: SymbolRiskPolicy,
    state: SymbolRiskState,
    *,
    symbol: str,
    side: str,
    volume: int = 1,
) -> tuple[bool, str]:
    """平仓始终放行——即使品种级超了也要允许减仓。"""
    return True, "通过"


# ─── 状态更新（下单后或成交后调） ────────────────────────────────────────────

def record_position_change(
    state: SymbolRiskState,
    *,
    symbol: str,
    long_delta: int = 0,
    short_delta: int = 0,
    policy: SymbolRiskPolicy | None = None,
) -> SymbolRiskState:
    """某合约的多/空手数变化后刷新快照。"""
    current = state.positions.get(symbol, PositionSnapshot(symbol=symbol))
    new_snap = PositionSnapshot(
        symbol=symbol,
        long_lots=max(0, current.long_lots + long_delta),
        short_lots=max(0, current.short_lots + short_delta),
    )
    new_positions = dict(state.positions)
    if new_snap.gross == 0:
        new_positions.pop(symbol, None)
    else:
        new_positions[symbol] = new_snap
    # 刷新板块聚合
    sector_gross: dict[str, int] = {}
    for sym, snap in new_positions.items():
        sector = policy.sector_of(sym) if policy else infer_sector(sym)
        sector_gross[sector] = sector_gross.get(sector, 0) + snap.gross
    return SymbolRiskState(positions=new_positions, equity=state.equity, sector_gross=sector_gross)


def record_equity(state: SymbolRiskState, equity: float) -> SymbolRiskState:
    return SymbolRiskState(
        positions=state.positions,
        equity=float(equity),
        sector_gross=state.sector_gross,
    )


# ─── 组合净敞口辅助函数（被 Layer 3 复用） ───────────────────────────────────

def total_net_exposure(state: SymbolRiskState) -> int:
    """所有合约的净敞口合计（Σ(多-空)）。"""
    return sum(snap.net for snap in state.positions.values())


def total_gross_exposure(state: SymbolRiskState) -> int:
    """所有合约的毛敞口合计。"""
    return sum(snap.gross for snap in state.positions.values())


def net_exposure_pct(state: SymbolRiskState, multiplier: dict[str, float] | None = None) -> float:
    """组合净敞口占权益的比例（%）。权益为 0 返回 0。"""
    if state.equity <= 0:
        return 0.0
    multiplier = multiplier or {}
    net_value = sum(
        snap.net * float(multiplier.get(sym, 10.0) or 10.0) * 1.0
        for sym, snap in state.positions.items()
    )
    return net_value / state.equity * 100.0
