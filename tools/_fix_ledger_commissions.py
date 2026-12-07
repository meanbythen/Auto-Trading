"""修复账本里 commission=0 的历史脏开仓行."""
import json, os, sys, shutil
from datetime import datetime
sys.path.insert(0, os.getcwd())
import yaml
from src.risk.commission import fee_open

BOOK = r'd:\Auto-Trading\data\signal_account_huatai_live_01.json'

# 1) 备份
ts = datetime.now().strftime('%Y%m%d%H%M%S')
bak = BOOK + f'.bak-{ts}-fix-commission'
shutil.copy2(BOOK, bak)
print(f'备份: {bak}')

# 2) 加载配置算手续费
cfg = yaml.safe_load(open(r'config\config.yaml', 'r', encoding='utf-8'))
contracts = (cfg.get('risk') or {}).get('contracts') or {}

# 3) 分析
book = json.load(open(BOOK, 'r', encoding='utf-8'))
trades = book.get('trades', [])
fixed = 0

for t in trades:
    if t.get('offset') != '开仓':
        continue
    reason = str(t.get('reason') or '')
    # 只修"对账认领"的；CTP成交回报本来就是对的
    if '对账认领' not in reason:
        continue
    old_fee = float(t.get('commission') or 0)
    symbol = str(t.get('symbol') or '')
    vol = int(t.get('volume') or 0)
    new_fee = fee_open(contracts, symbol, vol)
    if abs(old_fee - new_fee) < 0.01:
        continue
    print(f"  {t.get('time')} {symbol} @{t.get('price')} {vol}手: fee {old_fee:.2f} -> {new_fee:.2f}")
    t['commission'] = round(new_fee, 2)
    fixed += 1

print(f'\n修复 {fixed} 笔 commission。')

# 4) 保存
book['last_fixed'] = {
    'at': datetime.now().isoformat(timespec='seconds'),
    'version': '60.51.1/60.51.2 fix',
    'rows_fixed': fixed,
    'note': '修复对账认领开仓行 commission=0',
}
with open(BOOK, 'w', encoding='utf-8') as f:
    json.dump(book, f, ensure_ascii=False, indent=2)
print(f'已保存: {BOOK}')
