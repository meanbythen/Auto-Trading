import re
import json
import requests
S = requests.Session(); S.trust_env = False
UA = {"User-Agent":"Mozilla/5.0","Referer":"https://finance.sina.com.cn"}
def _jsonp(t):
    m = re.search(r"\((\[.*\])\)\s*;?\s*$", t.strip(), re.S)
    return json.loads(m.group(1)) if m else []
def daily(sym):
    url=("https://stock2.finance.sina.com.cn/futures/api/jsonp.php/var%20_t=/"
         f"InnerFuturesNewService.getDailyKLine?symbol={sym}")
    try:
        rows=_jsonp(S.get(url,headers=UA,timeout=12).content.decode("utf-8","ignore"))
    except Exception as e:
        return None,f"ERR {e}"
    if not rows: return [],"empty"
    return rows,None
for sym in ["LH0","JD0","C0","M0","FU0","LU0","BU0"]:
    rows,err=daily(sym)
    if err: print(f"{sym}: {err}"); continue
    if rows:
        print(f"{sym}: n={len(rows)}  first={rows[0]['d']}  last={rows[-1]['d']}  sample={rows[-1]}")
    else:
        print(f"{sym}: empty")
