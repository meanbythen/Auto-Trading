"""修剩余 2 笔策略自动下单但 commission=0 的开仓行."""
import json, os, sys, shutil
from datetime import datetime
sys.path.insert(0, os.getcwd())
import yaml
from src.risk.commission import fee_open

BOOK = r'd:\Auto-Trading\data\signal_account_huatai_live_01.json'

ts = datetime.now().strftime('%Y%m%d%H%M%S')
bak = BOOK + f'.bak-{ts}-fix-last-commission'
shutil.copy2(BOOK, bak)
print(f'备份: {bak}')

cfg = yaml.safe_load(open(r'config\config.yaml', 'r', encoding='utf-8'))
contracts = (cfg.get('risk') or {}).get('contracts') or {}

book = json.load(open(BOOK, 'r', encoding='utf-8'))
trades = book.get('trades', [])

# 找 11-19 lh2701 那两笔
for i, t in enumerate(trades):
    if str(t.get('time') or '').startswith('2026-11-19') \
            and str(t.get('symbol') or '').lower().startswith('lh') \
            and t.get('offset') == '开仓' \
            and float(t.get('commission') or 0) < 0.01:
        fee = fee_open(contracts, str(t.get('symbol') or ''), int(t.get('volume') or 0))
        print(f"  {t.get('time')} {t.get('symbol')} {t.get('direction')}@{t.get('price')} fee 0→{fee:.2f}")
        t['commission'] = round(fee, 2)

book['last_fixed'] = {
    'at': datetime.now().isoformat(timespec='seconds'),
    'version': '60.52.0 fix',
    'note': '修剩余 2 笔 lh2701 策略开仓 commission=0',
}
with open(BOOK, 'w', encoding='utf-8') as f:
    json.dump(book, f, ensure_ascii=False, indent=2)
print(f'已保存')
