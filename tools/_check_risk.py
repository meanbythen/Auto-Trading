"""
对比：策略腿 RiskEditor 字段 vs 全局组合风控 risk section vs 运行时仓位分配实际读哪些。
"""
import yaml
import json

cfg = yaml.safe_load(open("config/config.yaml", encoding="utf-8").read())
risk = cfg.get("risk", {})
print("="*70)
print("  config.yaml 里的 risk section")
print("="*70)
print(json.dumps(risk, indent=2, ensure_ascii=False))

# 查 leg.modules.risk 存的实际值
print("\n" + "="*70)
print("  当前 legs 里 modules.risk 的实际值（腿级风控覆盖）")
print("="*70)
legs = cfg.get("strategy", {}).get("legs", [])
for i, leg in enumerate(legs):
    sym = leg.get("symbol")
    modules = leg.get("modules") or {}
    risk_mod = modules.get("risk")
    params = leg.get("params", {})
    print(f"\n  leg[{i}] {sym}:")
    print(f"    modules.risk: {json.dumps(risk_mod, ensure_ascii=False) if risk_mod else '(无)'}")
    print(f"    risk_per_leg: {leg.get('risk_per_leg', '(无)')}")

# 查运行时仓位分配逻辑
print("\n" + "="*70)
print("  策略腿 RiskEditor 字段集合（来自 strategy_legs_page.py）")
print("="*70)
editor_fields = {
    "sizing_mode": "risk_pct 或 fixed — 仓位模式",
    "risk_per_trade_pct": "单笔风险%",
    "margin_usage_pct": "保证金占用%",
    "min_volume": "最小手数",
    "ignore_margin_cap": "不设保证金上限（可选）",
    "fixed_volume": "固定手数（仅 fixed 模式）",
}
for k, v in editor_fields.items():
    print(f"  {k}: {v}")

print("\n" + "="*70)
print("  运行时仓位分配逻辑（需要 grep）")
print("="*70)
print("  TODO: grep sizing_mode 在哪里被读取")
