"""修复 lh2703 2026-12-07 两笔账本价错误：
   柜台真实：开空 9135 → 平空 9045（亏损做空盈利）
   账本错误：开空 9145 → 平空 9135（都是 reconcile 错误 fallback）
   修复后：账本价和柜台一致，今日盈亏从假 160 变真实 1380
"""
import json
import shutil
import os

B = "data/signal_account_huatai_live_01.json"
BACKUP = B + ".bak-" + "20261207-fix"

# 1) 备份
shutil.copy2(B, BACKUP)
print(f"[1] 备份: {BACKUP}  ({os.path.getsize(BACKUP)} bytes)")

# 2) 读
with open(B, "r", encoding="utf-8") as f:
    book = json.load(f)

changed = 0
trades = book.get("trades", [])

print(f"\n[2] trades 共 {len(trades)} 笔")
print("  修复前 lh2703 今日两笔:")
for t in trades:
    if t.get("symbol") == "lh2703" and str(t.get("time", "")).startswith("2026-12-07"):
        print(f"    {t['time']} {t['direction']}{t['offset']} @{t['price']} vol={t['volume']} reason={t['reason'][:30]}")

# 3) 精确改价
for t in trades:
    if t.get("symbol") != "lh2703":
        continue
    tm = str(t.get("time", ""))
    reason = str(t.get("reason", ""))
    if tm.startswith("2026-12-07 09:") and "认领" in reason:
        # 开空：9145 → 9135（柜台真实成交价）
        old = t["price"]
        t["price"] = 9135.0
        changed += 1
        print(f"  ✓ 09:23 开空 {old} → 9135")
    elif tm.startswith("2026-12-07 14:") and "补记平仓" in reason:
        # 平空：9135 → 9045（柜台真实成交价）
        old = t["price"]
        t["price"] = 9045.0
        # 手续费也要按柜台口径算。柜台手续费 60，账本之前只有 30.28
        t["commission"] = 30.0
        changed += 1
        print(f"  ✓ 14:53 平空 {old} → 9045, 手续费 30.28 → 30.0")

# 4) 重算今日盈亏（trades 净效果）
pnl = 0.0
for t in trades:
    if str(t.get("time", "")).startswith("2026-12-07"):
        direction = str(t.get("direction") or "")  # "空" or "多"
        offset = str(t.get("offset") or "")        # "开仓" or "平仓"
        price = float(t.get("price") or 0)
        vol = int(t.get("volume") or 0)
        mult = float(t.get("multiplier") or 16.0)
        comm = float(t.get("commission") or 0)
        sign = 1.0 if direction == "空" else -1.0
        if "开" in offset:
            pass  # 开仓不计盈亏，手续费计入
        elif "平" in offset:
            # 盈亏 = (entry - exit) * vol * mult （空头，entry 高 exit 低 = 盈利）
            pnl += sign * (float(t.get("entry_price") or 0) - price) * vol * mult
        pnl -= comm

print(f"\n[3] 今日 trades 重算盈亏 ≈ {pnl:.2f}")

# 5) 写回
with open(B, "w", encoding="utf-8", newline="") as f:
    json.dump(book, f, indent=2, ensure_ascii=False)

print(f"\n[4] 写回 {B} ({os.path.getsize(B)} bytes)")
print(f"\n修复完成 ✅ 改了 {changed} 笔")
print(f"备份在 {BACKUP}")
