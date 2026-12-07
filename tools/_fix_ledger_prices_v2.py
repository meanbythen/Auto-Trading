"""最终版价格修复：用 7 张图片里的真实成交价替换账本里飘的 price."""
import json, os, sys, shutil
from datetime import datetime
sys.path.insert(0, os.getcwd())

BOOK = r'd:\Auto-Trading\data\signal_account_huatai_live_01.json'

ts = datetime.now().strftime('%Y%m%d%H%M%S')
bak = BOOK + f'.bak-{ts}-fix-prices-v2'
shutil.copy2(BOOK, bak)
print(f'备份: {bak}')

book = json.load(open(BOOK, 'r', encoding='utf-8'))
trades = book.get('trades', [])

# 每条 (index, new_price) — 精准匹配账本行
# 图片来源: 用户上传的 7 张华泰 App 成交明细（11-18 到 12-07）
FIXES = [
    (2, 4040.0),      # 11-18 fu2701 认领开仓 → 真实卖开 4040
    (3, 4049.0),      # 11-18 fu2701 认领开仓 → 真实卖开 4049
    (12, 3753.0),     # 11-20 fu2701 认领开仓 → 真实卖开 3753
    (16, 9785.0),     # 11-24 lh2703 认领开仓 → 真实买开 9785
    (18, 9835.0),     # 11-24 lh2703 补记平仓 → 真实卖平 9835
    (19, 8990.0),     # 11-25 ag2702 认领开仓 → 真实卖开 8990
    (20, 9042.0),     # 11-25 ag2702 补记平仓 → 真实买平 9042
    (21, 9585.0),     # 11-30 lh2703 认领开仓 → 真实买开 9585
    (22, 9550.0),     # 11-30 lh2703 补记平仓 → 真实卖平 9550
    (23, 9720.0),     # 11-30 lh2703 认领开仓 → 真实买开 9720
    (24, 9585.0),     # 11-30 lh2703 补记平仓 → 真实卖平 9585
    (25, 9585.0),     # 11-30 lh2703 认领开仓 → 真实买开 9585
    (26, 9655.0),     # 11-30 lh2703 补记平仓 → 真实卖平 9655
    (27, 4008.0),     # 11-30 fu2701 认领开仓 → 真实买开 4008
    (28, 3997.0),     # 11-30 fu2701 补记平仓 → 真实卖平 3997
    (31, 9395.0),     # 12-03 lh2703 上次手改反了！entry=9395(卖开) exit=9350(买平+720)
    (32, 9350.0),     # 12-03 lh2703 平仓
    (33, 9240.0),     # 12-04 lh2703 上次手改反了！entry=9240(卖开) exit=9210(买平+480)
    (34, 9210.0),     # 12-04 lh2703 平仓
]

print(f'\n需修 {len(FIXES)} 笔 price:')
fixed = 0
for idx, new_price in FIXES:
    if idx < 0 or idx >= len(trades):
        print(f"  ⚠ [{idx}] 越界")
        continue
    t = trades[idx]
    old = float(t.get('price') or 0)
    print(f"  [{idx}] {t.get('time')} {t.get('offset')} {t.get('direction')} {t.get('symbol')} {old} → {new_price}")
    t['price'] = new_price
    fixed += 1

print(f'\n修复 {fixed} 笔 price。')

book['last_fixed'] = {
    'at': datetime.now().isoformat(timespec='seconds'),
    'version': '60.52.1 fix',
    'rows_fixed': fixed,
    'note': '对照华泰 App 成交明细（7 张图片）修正所有对账认领/补记的 price',
}
with open(BOOK, 'w', encoding='utf-8') as f:
    json.dump(book, f, ensure_ascii=False, indent=2)
print(f'已保存')
