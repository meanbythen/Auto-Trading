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
    # 黑色/建材/铁合金/煤炭
    "rb": "black", "hc": "black", "ss": "black", "wr": "black", "i": "black",
    "j": "black", "jm": "black", "sf": "black", "sm": "black", "fg": "black",
    "sa": "black", "zc": "black",
    # 化工/能源/橡胶/聚酯/造纸原料
    "fu": "chemical", "sc": "chemical", "lu": "chemical", "bu": "chemical",
    "ru": "chemical", "br": "chemical", "nr": "chemical", "ta": "chemical",
    "ma": "chemical", "pp": "chemical", "l": "chemical", "v": "chemical",
    "pg": "chemical", "eg": "chemical", "eb": "chemical", "ur": "chemical",
    "sh": "chemical", "px": "chemical", "pl": "chemical", "pr": "chemical",
    "pf": "chemical", "bz": "chemical",
    # 农产品/油脂油料/软商品/林产
    "c": "agri", "cs": "agri", "m": "agri", "y": "agri", "p": "agri",
    "a": "agri", "b": "agri", "jd": "agri", "lh": "agri", "rr": "agri",
    "fb": "agri", "bb": "agri", "lg": "agri", "sr": "agri", "cf": "agri",
    "cy": "agri", "oi": "agri", "rm": "agri", "rs": "agri", "ap": "agri",
    "cj": "agri", "pk": "agri", "jr": "agri", "lr": "agri", "pm": "agri",
    "ri": "agri", "wh": "agri", "sp": "agri", "op": "agri",
    # 贵金属
    "au": "metal", "ag": "metal", "pt": "metal", "pd": "metal",
    # 有色金属/新能源金属/铝硅链
    "cu": "nonfer", "al": "nonfer", "zn": "nonfer", "pb": "nonfer",
    "ni": "nonfer", "sn": "nonfer", "bc": "nonfer", "ao": "nonfer",
    "ad": "nonfer", "si": "nonfer", "lc": "nonfer", "ps": "nonfer",
    # 股指/股指期权
    "if": "equity", "ic": "equity", "ih": "equity", "im": "equity",
    "io": "equity", "ho": "equity", "mo": "equity",
    # 国债
    "t": "bond", "tf": "bond", "ts": "bond", "tl": "bond",
    # 航运指数
    "ec": "shipping",
}


def product_key(symbol: str) -> str:
    """从合约代码取品种代码：lh2703 → lh，IF2601 → if，rb2601C3500 → rb。"""
    s = str(symbol or "").strip().lower()
    i = 0
    while i < len(s) and s[i].isalpha():
        i += 1
    return s[:i] or s


def _proxy_value(mapping: dict[str, float] | None, symbol: str, default: float = 10.0) -> float:
    """按完整合约代码优先、品种代码兜底读取每手价值/乘数代理。"""
    if not mapping:
        return default
    key = str(symbol or "").strip().lower()
    if key in mapping:
        return float(mapping[key] or default)
    prod = product_key(key)
    if prod in mapping:
        return float(mapping[prod] or default)
    return default


def infer_sector(symbol: str) -> str:
    """从合约代码推断板块，返回 'unknown' 表示没匹配上。

    用完整品种代码精确匹配（product_key：lh2703 → lh、rb2601C3500 → rb、
    IF2503 → if），不再用前缀猜，避免 br/pf/pl/io/ao 等被错分到别的板块。
    """
    key = product_key(symbol)
    return _SECTOR_FALLBACK.get(key, "unknown")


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
            sector_overrides={
                str(k).strip().lower(): str(v).strip().lower()
                for k, v in (r.get("sector_overrides") or {}).items()
                if str(k).strip() and str(v).strip()
            },
        )

    def sector_of(self, symbol: str) -> str:
        key = str(symbol or "").strip().lower()
        prod = product_key(key)
        for candidate in (key, prod):
            if candidate in self.sector_overrides:
                return self.sector_overrides[candidate]
        return infer_sector(key)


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

    # 板块聚合：sector -> 毛敞口价值（每手价值 proxy × 手数）
    sector_value: dict[str, float] = field(default_factory=dict)


# ─── 快照刷新 ─────────────────────────────────────────────────────────────

def refresh_positions(
    state: SymbolRiskState,
    positions_by_symbol: dict[str, PositionSnapshot],
    *,
    equity: float,
    multiplier: dict[str, float] | None = None,
    policy: SymbolRiskPolicy | None = None,
    value_proxy_per_lot: dict[str, float] | None = None,
) -> SymbolRiskState:
    """从各腿汇总位置，刷新 state.positions、sector_gross 和 sector_value。

    value_proxy_per_lot（每手价值 = 乘数 × 价格）优先，没有时退回 multiplier。
    policy.sector_of() 用于板块映射。
    """
    state = SymbolRiskState(
        positions=dict(positions_by_symbol),
        equity=equity,
    )
    proxy_map = value_proxy_per_lot or multiplier or {}
    # 板块聚合
    sector_gross: dict[str, int] = {}
    sector_value: dict[str, float] = {}
    for sym, snap in state.positions.items():
        sector = policy.sector_of(sym) if policy else infer_sector(sym)
        sector_gross[sector] = sector_gross.get(sector, 0) + snap.gross
        sector_value[sector] = sector_value.get(sector, 0.0) + snap.gross * _proxy_value(
            proxy_map, sym
        )
    state.sector_gross = sector_gross
    state.sector_value = {k: round(v, 2) for k, v in sector_value.items()}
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
    value_proxy_per_lot: dict[str, float] | None = None,
) -> str:
    limit_pct = float(policy.max_sector_concentration_pct or 0)
    if limit_pct <= 0:
        return ""
    if state.equity <= 0:
        return ""
    # 与 Layer 3 统一口径：优先用每手价值 proxy（乘数 × 价格），没有时退回乘数。
    proxy_map = value_proxy_per_lot or multiplier or {}
    sector = policy.sector_of(symbol)
    # 加上本次下单后本 symbol 的毛手数；集中度按价值占比，不再单独用毛手数闸门
    new_symbol_gross = new_long + new_short
    per_lot = _proxy_value(proxy_map, symbol)
    # 当前板块已占用价值（不含本 symbol）
    current_sector_value = sum(
        state.positions.get(s, PositionSnapshot(s)).gross * _proxy_value(proxy_map, s)
        for s in state.positions
        if policy.sector_of(s) == sector and s != symbol
    )
    # 加上本次下单后本 symbol 的新增价值
    new_sector_value = current_sector_value + new_symbol_gross * per_lot
    pct = new_sector_value / state.equity * 100.0
    if pct > limit_pct:
        return (
            f"板块[{sector}]集中度 {pct:.1f}%（价值 {new_sector_value:.0f} 元 / 权益 "
            f"{state.equity:.0f} 元）已超限额 {limit_pct:.1f}%"
        )
    return ""


def evaluate_open(
    policy: SymbolRiskPolicy,
    state: SymbolRiskState,
    *,
    symbol: str,
    side: str,            # "buy_open" | "sell_open"
    volume: int = 1,
    multiplier: dict[str, float] | None = None,
    value_proxy_per_lot: dict[str, float] | None = None,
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
        or _check_sector_concentration(
            policy, state, symbol, new_long, new_short, multiplier, value_proxy_per_lot
        )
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
    multiplier: dict[str, float] | None = None,
    value_proxy_per_lot: dict[str, float] | None = None,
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
    proxy_map = value_proxy_per_lot or multiplier or {}
    sector_gross: dict[str, int] = {}
    sector_value: dict[str, float] = {}
    for sym, snap in new_positions.items():
        sector = policy.sector_of(sym) if policy else infer_sector(sym)
        sector_gross[sector] = sector_gross.get(sector, 0) + snap.gross
        sector_value[sector] = sector_value.get(sector, 0.0) + snap.gross * _proxy_value(
            proxy_map, sym
        )
    return SymbolRiskState(
        positions=new_positions,
        equity=state.equity,
        sector_gross=sector_gross,
        sector_value={k: round(v, 2) for k, v in sector_value.items()},
    )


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


def net_exposure_pct(
    state: SymbolRiskState,
    multiplier: dict[str, float] | None = None,
    value_proxy_per_lot: dict[str, float] | None = None,
) -> float:
    """组合净敞口占权益的比例（%）。权益为 0 返回 0。"""
    if state.equity <= 0:
        return 0.0
    proxy_map = value_proxy_per_lot or multiplier or {}
    net_value = sum(
        snap.net * _proxy_value(proxy_map, sym)
        for sym, snap in state.positions.items()
    )
    return net_value / state.equity * 100.0
