"""修账本：平仓行 commission=0 + 再扫一遍还有没有漏的开仓行."""
import json, os, sys, shutil
from datetime import datetime
sys.path.insert(0, os.getcwd())
import yaml
from src.risk.commission import fee_open, fee_close, is_close_today

BOOK = r'd:\Auto-Trading\data\signal_account_huatai_live_01.json'

ts = datetime.now().strftime('%Y%m%d%H%M%S')
bak = BOOK + f'.bak-{ts}-fix-close-commission'
shutil.copy2(BOOK, bak)
print(f'备份: {bak}')

cfg = yaml.safe_load(open(r'config\config.yaml', 'r', encoding='utf-8'))
contracts = (cfg.get('risk') or {}).get('contracts') or {}

book = json.load(open(BOOK, 'r', encoding='utf-8'))
trades = book.get('trades', [])

# 先找所有 commission=0 的平仓行
# 需要知道对应的开仓 opened_at 来判断平今/平昨
fixes: list[tuple[int, str, str, int, float]] = []  # (index, symbol, date_prefix, vol, new_fee)

for i, t in enumerate(trades):
    if float(t.get('commission') or 0) >= 0.01:
        continue
    symbol = str(t.get('symbol') or '')
    direction = str(t.get('direction') or '')
    offset = str(t.get('offset') or '')
    if offset == '开仓':
        # 开仓行 commission=0 且还没被修过 → fee_open
        if '对账认领' in str(t.get('reason') or ''):
            fee = fee_open(contracts, symbol, int(t.get('volume') or 0))
            fixes.append((i, symbol, '', int(t.get('volume') or 0), fee))
        continue
    if offset == '平仓':
        # 平仓行 commission=0 → 找开仓的 opened_at
        opened_at = ''
        for j in range(i-1, -1, -1):
            prev = trades[j]
            if prev.get('symbol') == symbol and prev.get('direction') == direction and prev.get('offset') == '开仓':
                opened_at = str(prev.get('time') or '')
                break
        today = is_close_today(opened_at, datetime.now()) if opened_at else True
        fee = fee_close(contracts, symbol, int(t.get('volume') or 0), close_today=today)
        fixes.append((i, symbol, opened_at, int(t.get('volume') or 0), fee))

print(f'\n需修 {len(fixes)} 笔 commission=0:')
fixed = 0
for idx, symbol, opened_at, vol, new_fee in fixes:
    t = trades[idx]
    old = float(t.get('commission') or 0)
    print(f"  [{idx}] {t.get('time')} {t.get('offset')} {symbol} {t.get('direction')}@{t.get('price')} v={vol} fee {old:.2f}→{new_fee:.2f}")
    t['commission'] = round(new_fee, 2)
    fixed += 1

print(f'\n修复 {fixed} 笔 commission。')

# 保存
book['last_fixed'] = {
    'at': datetime.now().isoformat(timespec='seconds'),
    'version': '60.52.0 fix',
    'rows_fixed': fixed,
    'note': '修复所有 commission=0 的行（开仓+平仓）',
}
with open(BOOK, 'w', encoding='utf-8') as f:
    json.dump(book, f, ensure_ascii=False, indent=2)
print(f'已保存: {BOOK}')
