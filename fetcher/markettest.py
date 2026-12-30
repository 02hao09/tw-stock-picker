"""大盤進出的長期檢驗：用 1999 年至今的大盤指數檢查「跌破 200 日均線就空手」與「0050＋正2」，結果存成 config/markettest.json 供網頁顯示。

資料是證交所官方指數：2003 年起用「發行量加權股價報酬指數」（含息），之前只有不含息的加權指數。
涵蓋 2000 年網路泡沫與 2008 年金融海嘯。這不是每日流程的一部分，想更新時才手動執行：
「0050＋正2」（網頁「我的持股」的試算）另外用 0050 與 00631L 的實際價格檢查 2019 年至今：正2 主要持有大盤期貨，用 0050 × 2 估會高估。
  python fetcher/markettest.py fetch   下載指數（約 340 個月、13 分鐘，可中斷續跑）與兩檔 ETF 的價格（不到 1 分鐘）
  python fetcher/markettest.py         計算（幾秒）
"""
import os
import sys
from datetime import date

import numpy as np
import pandas as pd

import exdiv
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
CORE = 0.3                   # 0050＋正2：站上均線時正2 佔的比例，其餘是 0050（同 assets/app.js 的 CORE_W）
CHECKS = range(18)           # 每月檢查的成績和選哪一天檢查有關，所以取 18 種檢查日的平均，不挑最好的
ETF = os.path.join(DATA_DIR, "hist", "etf.json")   # {"0050": {"px": {日期: 收盤}, "adj": {日期: 還原比例}}, "00631L": ...}
ETF_URL = "https://api.finmindtrade.com/api/v4/data?dataset=TaiwanStockPrice&data_id={c}&start_date=2018-01-01"
REAL_FROM = "2019-04-19"     # 和選股的長期檢驗（longtest.py）同一天開始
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
    fetch_etf()


def fetch_etf():
    """0050 與 00631L 的實際收盤價（FinMind），以及證交所的除息、分割參考價。"""
    out = {c: {"px": {r["date"]: r["close"] for r in http_get(ETF_URL.format(c=c))["data"] if r["close"]}, "adj": {}} for c in ("0050", "00631L")}
    for y in range(2018, date.today().year + 1):
        days = [exdiv.parse("twse", http_get(exdiv.SOURCES["twse"][0].format(y=y), timeout=90)),
                exdiv.parse_corp(http_get(exdiv.CORP["twse_etf"].format(y=y), timeout=90))]
        for d, m in (x for t in days for x in t.items()):
            for c in out:
                if c in m:
                    out[c]["adj"][d] = out[c]["adj"].get(d, 1) * m[c]
    write_json(ETF, out)
    log("已下載 0050 與 00631L 的價格")


def load_etf():
    """還原除息與分割後的收盤價：日期 × (0050, 00631L)。"""
    out = {}
    for c, x in read_json(ETF).items():
        s = pd.Series(x["px"]).sort_index()
        for d, k in x["adj"].items():
            s[s.index < d] *= k
        s.index = pd.DatetimeIndex(s.index)
        out[c] = s
    return pd.DataFrame(out).ffill().dropna()   # 正2 分割前暫停交易的日子沿用前一天的價格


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


def core(r1, r2, above, w=CORE):
    """0050＋正2：站上均線時正2 佔 w、其餘 0050；跌破時把正2 換成 0050，不留現金。

    r1、r2：0050 與正2 的每日報酬。above：檢查後的狀態（monthly()），隔天收盤換手；平常放著不調整，每年初調回比例。"""
    a, b, on, yr = r1.values, r2.values, above.shift(1, fill_value=True).values, r1.index.year
    cur, lev, etf, nav = True, w, 1 - w, []
    for i in range(len(a)):
        lev, etf = lev * (1 + b[i]), etf * (1 + a[i])
        if on[i] != cur or (i and yr[i] != yr[i - 1] and on[i]):
            cur, total = on[i], lev + etf
            move = (total * w if cur else 0.0) - lev   # 正數＝賣 0050 買正2
            cost = abs(move) * (BUY + SELL)
            lev, etf = lev + move, etf - move - cost
        nav.append(lev + etf)
    nav = np.r_[1.0, nav]
    return pd.Series(nav[1:] / nav[:-1] - 1, index=r1.index)


def evaluate_real():
    """用 0050 與 00631L 的實際價格檢查 0050＋正2。"""
    px = load_etf()
    r = px.pct_change().fillna(0)
    above = px["0050"] > px["0050"].rolling(MA).mean()
    above[px["0050"].rolling(MA).mean().isna()] = True
    total = lambda x: round((float((1 + x[REAL_FROM:]).prod()) - 1) * 100, 1)
    one = lambda x: {"total": total(x), "mdd": metric(x[REAL_FROM:])["mdd"]}
    cut = lambda x: core(r["0050"][REAL_FROM:], r["00631L"][REAL_FROM:], x[REAL_FROM:])
    runs = [cut(monthly(above, k)) for k in CHECKS]
    tot = [total(x) for x in runs]
    return {"from": px[REAL_FROM:].index[0].strftime("%Y-%m-%d"), "to": px.index[-1].strftime("%Y-%m-%d"),
            "hold": one(r["0050"]), "lev": one(r["00631L"]),
            "core": {"total": round(float(np.mean(tot)), 1), "mdd": round(float(np.mean([one(x)["mdd"] for x in runs])), 1), "min": min(tot), "max": max(tot), "end": tot[0]}}


def metric(r):
    nav = np.r_[1.0, (1 + r).cumprod()]
    yrs = (r.index[-1] - r.index[0]).days / 365.25
    return {"cagr": round((nav[-1] ** (1 / yrs) - 1) * 100, 1), "mdd": round((nav / np.maximum.accumulate(nav) - 1).min() * 100, 1)}


def evaluate(s):
    above, start = s > s.rolling(MA).mean(), s.index[MA]
    months = [monthly(above, k) for k in CHECKS]
    runs = {"hold": ([None], 1), "day": ([above], 1), "month": (months, 1),
            "lev": ([None], 2), "lev_day": ([above], 2)}
    out = {"made": date.today().isoformat(), "from": start.strftime("%Y-%m-%d"), "to": s.index[-1].strftime("%Y-%m-%d"),
           "periods": [{"key": k, "name": n, "from": max(a, start.strftime("%Y-%m-%d"))[:7], "to": min(b, s.index[-1].strftime("%Y-%m-%d"))[:7]}
                       for k, n, a, b in PERIODS], "rows": {}}
    r1, r2 = simulate(s)[0], simulate(s, lev=2)[0]
    done = {k: [simulate(s, g, lev) for g in gs] for k, (gs, lev) in runs.items()}
    done["core"] = [(core(r1[start:], r2[start:], g[start:]), int(g[start:].ne(g[start:].shift()).iloc[1:].sum())) for g in months]
    out["core_w"], out["real"] = CORE, evaluate_real()
    log(f"0050＋正2（實際價格）：{out['real']}")
    for key, rs in done.items():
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
