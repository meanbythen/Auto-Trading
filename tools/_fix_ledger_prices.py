"""修 12-03/04/07 三笔 lh2703 对账认领的 entry_price.
数据源: 华泰 App 成交明细截图
- 12-03 lh2703: 卖开 9355（账本 9405）
- 12-04 lh2703: 卖开 9210（账本 9245）
- 12-07 lh2703: 卖开 9135（账本 9135，对的，跳过）
"""
import json, os, sys, shutil
from datetime import datetime
sys.path.insert(0, os.getcwd())

BOOK = r'd:\Auto-Trading\data\signal_account_huatai_live_01.json'

ts = datetime.now().strftime('%Y%m%d%H%M%S')
bak = BOOK + f'.bak-{ts}-fix-price'
shutil.copy2(BOOK, bak)
print(f'备份: {bak}')

book = json.load(open(BOOK, 'r', encoding='utf-8'))
trades = book.get('trades', [])

# 精准匹配 (time_prefix, symbol, direction, old_price) → new_price
FIXES = [
    ('2026-12-03 10:07', 'lh2703', '空', 9405.0, 9355.0),
    ('2026-12-04 09:15', 'lh2703', '空', 9245.0, 9210.0),
]

fixed = 0
for t in trades:
    time_prefix, symbol, direction, old_price, new_price = None, None, None, None, None
    for tp, sym, d, op, np_ in FIXES:
        if str(t.get('time') or '').startswith(tp) \
                and str(t.get('symbol') or '') == sym \
                and str(t.get('direction') or '') == d \
                and float(t.get('price') or 0) == op:
            time_prefix, symbol, direction, old_price, new_price = tp, sym, d, op, np_
            break
    if new_price is None:
        continue
    print(f"  {t.get('time')} {symbol} {direction} @{old_price} -> @{new_price}")
    t['price'] = new_price
    t['reason'] = str(t.get('reason') or '') + f' [价格修正: {old_price}→{new_price}]'
    fixed += 1

print(f'\n修复 {fixed} 笔 entry_price。')

with open(BOOK, 'w', encoding='utf-8') as f:
    json.dump(book, f, ensure_ascii=False, indent=2)
print(f'已保存: {BOOK}')
