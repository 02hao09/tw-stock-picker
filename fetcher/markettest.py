"""大盤進出的長期檢驗：用 1999 年至今的大盤指數檢查「跌破 200 日均線就空手」，結果存成 config/markettest.json 供網頁顯示。

資料是證交所官方指數：2003 年起用「發行量加權股價報酬指數」（含息），之前只有不含息的加權指數。
涵蓋 2000 年網路泡沫與 2008 年金融海嘯。這不是每日流程的一部分，想更新時才手動執行：
  python fetcher/markettest.py fetch   下載指數（約 340 個月、13 分鐘，可中斷續跑）
  python fetcher/markettest.py         計算（幾秒）
"""
import os
import sys
from datetime import date

import numpy as np
import pandas as pd

from common import CONFIG_DIR, DATA_DIR, http_get, log, num, read_json, write_json

SRC = os.path.join(DATA_DIR, "hist", "index.json")
OUT = os.path.join(CONFIG_DIR, "markettest.json")
URLS = {   # 種類: (網址, 收盤欄位)
    "px": ("https://www.twse.com.tw/rwd/zh/TAIEX/MI_5MINS_HIST?date={}&response=json", 4),
    "tr": ("https://www.twse.com.tw/rwd/zh/TAIEX/MFI94U?date={}&response=json", 1),
}
BUY, SELL = 0.0019, 0.0029   # ETF 手續費 0.1425%、證交稅 0.1%，再加 0.05% 滑價
LEV_COST = 0.025             # 正2 每年的費用與耗損：以 2014 年至今 00631L 的實際報酬校準
MA = 200
PERIODS = [("dotcom", "網路泡沫", "1999-11-01", "2003-04-30"), ("gfc", "金融海嘯前後", "2003-05-01", "2009-02-28"),
           ("bull", "長期多頭", "2009-03-01", "2019-12-31"), ("now", "2020 年至今", "2020-01-01", "2099-12-31")]


def fetch():
    data = read_json(SRC, {"px": {}, "tr": {}})
    this = date.today().strftime("%Y-%m")
    for y in range(date.today().year, 1998, -1):
        for m in range(12, 0, -1):
            ym, kind = f"{y}-{m:02d}", "tr" if y >= 2003 else "px"
            if ym > this or (ym != this and any(d.startswith(ym) for d in data[kind])):
                continue
            url, col = URLS[kind]
            for r in http_get(url.format(f"{y}{m:02d}01")).get("data") or []:
                a, b, c = r[0].strip().split("/")
                data[kind][f"{int(a) + 1911}-{b}-{c}"] = num(r[col])
        write_json(SRC, data)
        log(f"已下載到 {y} 年")


def load_index():
    """含息指數；2003 年以前用不含息的加權指數接上。"""
    data = read_json(SRC)
    px, tr = (pd.Series(data[k]).sort_index() for k in ("px", "tr"))
    for s in (px, tr):
        s.index = pd.DatetimeIndex(s.index)
    px = px[px.index < tr.index[0]]
    return pd.concat([px * tr.iloc[0] / px.iloc[-1], tr])   # 銜接那一天的漲跌視為 0


def simulate(s, signal=None, lev=1):
    """signal：每天收盤的判斷（True＝持有），隔天收盤才換手。回傳 (每日報酬, 換手次數)。"""
    r = s.pct_change().fillna(0)
    if lev > 1:
        r = lev * r - LEV_COST / 245
    if signal is None:
        return r, 0
    pos = signal.astype(float).shift(2, fill_value=1.0)
    chg = pos.diff().fillna(0)
    return pos * r - chg.clip(lower=0) * BUY + chg.clip(upper=0) * SELL, int(chg.abs().sum())


def monthly(above, k):
    """每月只在倒數第 k+1 個交易日檢查一次，其他日子維持原狀。"""
    left = above.groupby(above.index.to_period("M")).cumcount(ascending=False)
    held, out = True, []
    for a, n in zip(above, left):
        held = bool(a) if n == k else held
        out.append(held)
    return pd.Series(out, index=above.index)


def metric(r):
    nav = np.r_[1.0, (1 + r).cumprod()]
    yrs = (r.index[-1] - r.index[0]).days / 365.25
    return {"cagr": round((nav[-1] ** (1 / yrs) - 1) * 100, 1), "mdd": round((nav / np.maximum.accumulate(nav) - 1).min() * 100, 1)}


def evaluate(s):
    above, start = s > s.rolling(MA).mean(), s.index[MA]
    # 每月檢查的成績和選哪一天檢查有關，所以取不同檢查日的平均，不挑最好的
    runs = {"hold": ([None], 1), "day": ([above], 1), "month": ([monthly(above, k) for k in range(0, 18)], 1),
            "lev": ([None], 2), "lev_day": ([above], 2)}
    out = {"made": date.today().isoformat(), "from": start.strftime("%Y-%m-%d"), "to": s.index[-1].strftime("%Y-%m-%d"),
           "periods": [{"key": k, "name": n, "from": max(a, start.strftime("%Y-%m-%d"))[:7], "to": min(b, s.index[-1].strftime("%Y-%m-%d"))[:7]}
                       for k, n, a, b in PERIODS], "rows": {}}
    for key, (gs, lev) in runs.items():
        rs = [simulate(s, g, lev) for g in gs]
        avg = lambda a, b: {m: round(float(np.mean([metric(r[a:b])[m] for r, _ in rs])), 1) for m in ("cagr", "mdd")}
        out["rows"][key] = {"all": avg(start, None), "trades": round(float(np.mean([n for _, n in rs]))),
                            **{k: avg(max(pd.Timestamp(a), start), b) for k, _, a, b in PERIODS}}
        log(f"{key}: {out['rows'][key]}")
    return out


if __name__ == "__main__":
    if sys.argv[1:] == ["fetch"]:
        fetch()
    else:
        write_json(OUT, evaluate(load_index()))
        log(f"已寫入 {OUT}")
