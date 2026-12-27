"""组合风控起步预设（个人双腿商品账户）。

功能：给风控页「一键起步」提供可写入配置的字典，不直接改磁盘。
原理：0 表示该维关闭；预设只填「双腿小账户」常用的非零项，
      热度用 observe 先观察，确认日志合理后再改成 enforce。

约 4 万权益时：燃油/生猪 1 手到止损常要几百～两千元，
单笔风险必须够「至少算出 1 手」，再用「单笔最大手数=1」和热度总闸压总敞口。
"""

from __future__ import annotations

from typing import Any

# 面向约 4 万权益、燃油+生猪两腿、常见 1 手的起步包。
DUAL_LEG_COMMODITY_ID = "dual_leg_commodity"
DUAL_LEG_COMMODITY_LABEL = "双腿商品起步（约4万权益）"

# 精简实盘：靠策略止损 + 日亏/手数/间隔；高级闸门全关（填 0）。
SIMPLE_LIVE_ID = "simple_live"
SIMPLE_LIVE_LABEL = "精简实盘"


def simple_live_preset() -> dict[str, Any]:
    """
    个人单腿/双腿「够用就好」补丁：不改开仓公式，只关掉多余闸门。

    对齐常见零售软件：日亏、间隔、每日次数、单品种 1 手、单笔上限；
    凯利 / 回撤熔断 / 连亏冷却 / 热度 / VaR / 对冲比 / 动态减仓 一律关。
    """
    return {
        "risk_per_trade_pct": 10.0,
        "margin_usage_pct": 80.0,
        "kelly": {
            "enabled": False,
            "auto_from_ledger": True,
            "fraction": 0.25,
            "max_f_pct": 10.0,
            "min_samples": 30,
            "window": 50,
            "match": "product",
        },
        "leg": {
            "default": {
                "max_daily_loss": 3000.0,
                "max_drawdown_pct": 0.0,
                "min_order_interval_sec": 60,
                "max_orders_per_day": 10,
                "cool_down_after_consecutive_losses": 0,
                "cool_down_duration_sec": 0,
            }
        },
        "symbol": {
            "max_net_exposure_per_symbol": 1.0,
            "max_gross_exposure_per_symbol": 1.0,
            "max_sector_concentration_pct": 0.0,
        },
        "portfolio": {
            "mode": "off",
            "max_heat_pct": 0.0,
            "pending_ttl_sec": 60.0,
            "max_net_exposure_pct": 0.0,
            "max_gross_exposure_pct": 0.0,
            "max_var_95_pct": 0.0,
            "max_cvar_95_pct": 0.0,
            "var_lookback_days": 60,
            "hedge_ratio_min": 0.0,
            "hedge_ratio_max": 0.0,
            "hedge_ratio_min_gross_pct": 0.0,
        },
        "dynamic": {
            "enabled": False,
        },
    }


def dual_leg_commodity_preset() -> dict[str, Any]:
    """
    返回写入 risk 段的补丁（浅层键）。

    调用方应 merge 进现有 risk，而不是整段替换，以免丢掉 contracts 等表。
    """
    return {
        # ~4% × 4.2万 ≈ 1660 元：生猪常见止损距下仍可能算出 1 手；再靠 max_volume=1 封顶
        "risk_per_trade_pct": 4.0,
        "margin_usage_pct": 60.0,
        "kelly": {
            "enabled": True,
            "auto_from_ledger": True,
            "fraction": 0.25,
            # 与单笔风险同量级；凯利不会突破固定风险硬顶
            "max_f_pct": 4.0,
            "min_samples": 30,
            "window": 50,
            "match": "product",
        },
        "leg": {
            "default": {
                "max_daily_loss": 1600.0,
                "max_drawdown_pct": 10.0,
                "min_order_interval_sec": 90,
                "max_orders_per_day": 4,
                "cool_down_after_consecutive_losses": 3,
                "cool_down_duration_sec": 1800,
            }
        },
        "symbol": {
            "max_net_exposure_per_symbol": 1.0,
            "max_gross_exposure_per_symbol": 1.0,
            "max_sector_concentration_pct": 0.0,
        },
        "portfolio": {
            # 两腿各 1 手时止损风险可能叠到 6～8%；先观察
            "mode": "observe",
            "max_heat_pct": 8.0,
            "pending_ttl_sec": 60.0,
            "max_net_exposure_pct": 0.0,
            "max_gross_exposure_pct": 0.0,
            "max_var_95_pct": 0.0,
            "max_cvar_95_pct": 0.0,
            "var_lookback_days": 60,
            "hedge_ratio_min": 0.0,
            "hedge_ratio_max": 0.0,
            "hedge_ratio_min_gross_pct": 0.0,
        },
    }


def merge_risk_preset(risk: dict[str, Any] | None, patch: dict[str, Any]) -> dict[str, Any]:
    """把起步包合并进现有 risk 字典（保留 contracts 等未触及键）。"""
    out: dict[str, Any] = dict(risk) if isinstance(risk, dict) else {}
    for key, value in patch.items():
        if key in ("leg", "symbol", "portfolio", "kelly", "dynamic", "budget") and isinstance(value, dict):
            raw_base = out.get(key)
            base: dict[str, Any] = raw_base if isinstance(raw_base, dict) else {}
            merged = dict(base)
            if key == "leg":
                raw_default = merged.get("default")
                default = dict(raw_default) if isinstance(raw_default, dict) else {}
                patch_default = value.get("default")
                if isinstance(patch_default, dict):
                    default.update(patch_default)
                merged["default"] = default
                # 保留 legs_by_name
            else:
                merged.update(value)
            out[key] = merged
        else:
            out[key] = value
    return out


def preset_help_text() -> str:
    """双腿起步模板旁说明。"""
    return (
        "只把「约 4 万双腿商品」推荐数填进表单，不自动存档。"
        "单笔约 4%、热度 8%（先观察）、单品种 1 手。"
        "核对后点「保存到配置文件」才会真正生效；想留底再点「存为新档」。"
    )


def simple_live_help_text() -> str:
    """精简一键说明。"""
    return (
        "一键：填入精简数 → 写入正在用的配置 → 再留一份「精简实盘」存档。"
        "开：日亏 3000、间隔 60 秒、每天 10 次、单品种/单笔 1 手；"
        "关：凯利、热度、VaR、连亏冷却、动态减仓等。不改策略止损与开仓公式。"
    )
