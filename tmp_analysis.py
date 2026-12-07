import json, yaml
from src.account.signal_book import trade_records

data = json.load(open(r'd:\Auto-Trading\data\signal_account_huatai_live_01.json', 'r', encoding='utf-8'))
trades = data.get('trades', [])

zero_open = [t for t in trades if t.get('offset') == '开仓' and float(t.get('commission') or 0) < 0.01]
print(f'=== 开仓行 commission=0 的 ({len(zero_open)} 笔) ===')
for t in zero_open:
    print(f"  {t.get('time')} {t.get('symbol')} {t.get('direction')} @{t.get('price')} {t.get('volume')}手  reason={t.get('reason')}")

cfg = yaml.safe_load(open(r'config\config.yaml', 'r', encoding='utf-8'))
contracts = (cfg.get('risk') or {}).get('contracts') or {}
mults = {k: v.get('multiplier', 10.0) for k, v in contracts.items()}
rows = trade_records(data, mults)
closes = [r for r in rows if r.get('pnl') is not None]
by_day = {}
for r in closes:
    day = str(r.get('time') or '')[:10]
    by_day.setdefault(day, []).append(r)

print('\n=== 按日统计已配对平仓的净盈亏 ===')
for day, rs in sorted(by_day.items()):
    net = sum(float(r.get('net_pnl') or 0) for r in rs)
    pnl = sum(float(r.get('pnl') or 0) for r in rs)
    fee = sum(float(r.get('fee') or 0) for r in rs)
    print(f'{day}: 毛={pnl:.1f} 费={fee:.1f} 净={net:.1f}  ({len(rs)}笔)')
    for r in rs:
        sym = r.get('symbol'); d = r.get('direction'); p = r.get('price'); v = r.get('volume'); n = (r.get('note') or '')[:40]
        print(f'    {sym} {d} @{p} v={v} | {n}')

# 12-03/04/07 对比
print('\n=== 关键日对比（柜台 vs 账本） ===')
print('柜台日历: 12-03=+256  12-04=+421  12-07=+1382')
for d in ['2026-12-03','2026-12-04','2026-12-07']:
    rs = by_day.get(d, [])
    net = sum(float(r.get('net_pnl') or 0) for r in rs)
    pnl = sum(float(r.get('pnl') or 0) for r in rs)
    fee = sum(float(r.get('fee') or 0) for r in rs)
    print(f'账本 {d}: 毛={pnl:.1f} 费={fee:.1f} 净={net:.1f}')
