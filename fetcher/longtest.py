"""長期檢驗：用 2019 年至今的資料檢查現行規則，結果存成 config/longtest.json 供網頁顯示。

選股規則是看 2024/3 之後的資料訂的，2019～2024/3 當時沒看過。
但網頁推薦的出場規則（只看季線，2026-12-27）和「營收接近一年新高」條件（2026-12-29）都是看過全部期間才改的，成績偏樂觀；
真正沒看過的只有實盤追蹤。
只用官方產業分類（概念股清單是現在整理的，有後見之明），股票包含後來下市的公司。

這不是每日流程的一部分，update.bat 不會執行；規則有修改、想重新檢驗時才手動執行：
  python fetcher/longtest.py fetch   下載 2019～2023 資料到 data/hist（約 180 MB、數小時，可中斷續跑）
  python fetcher/longtest.py         計算並寫入 config/longtest.json（約 1 分鐘）
⚠ 看過結果再回頭改規則，這段資料就不再是「沒看過」的了，改了要在網頁和這裡註明。
"""
import hashlib
import inspect
import json
import os
import re
import sys
from collections import Counter
from datetime import date, datetime, timedelta

import numpy as np
import pandas as pd

import analyze
import breakout
import daily
import exdiv
import fundamentals
import strategy
from common import CONFIG_DIR, DATA_DIR, RAW_DIR, http_get, log, read_json, write_json
from holidays import biweek_on

HIST = os.path.join(DATA_DIR, "hist")
OUT = os.path.join(CONFIG_DIR, "longtest.json")
FIRST, LAST = date(2019, 1, 2), date(2023, 12, 13)   # 之後的資料在 data/raw
SEEN = "2024-03-22"     # 這天之後的資料，訂選股規則時看過
SLIP = 0.003            # 假設滑價：買、賣各 0.3%
OUT_DAYS = (5, 10, 20)  # 資金流出清單的觀察天數
BI_FRI = [(0, 0), (0, 1)]                              # 每兩週換股：單週、雙週兩種排法各放一半資金
BI_SPLIT = [(q, w) for q in range(5) for w in (0, 1)]
RUNS = {                # 名稱 -> (名單, 換股時機)
    "base_fri": ("rec", 0), "base_split": ("rec", "split"),
    "bi_fri": ("rec", BI_FRI), "bi_split": ("rec", BI_SPLIT),
    "bk_day": ("bk", "daily"), "bk_split": ("bk", "split"),
}


def rule_id():
    """受檢驗規則的指紋；和 config/longtest.json 記的不同時，網頁會提示結果已過期。"""
    src = json.dumps([strategy.DEFAULTS, analyze.ACCOUNT, analyze.PORT_N, breakout.RULE, breakout.ACCOUNT], sort_keys=True)
    src += inspect.getsource(strategy.recommend_cross_section) + inspect.getsource(analyze.hold_ok) + inspect.getsource(analyze._sim_account) + inspect.getsource(breakout.signals)
    return hashlib.sha1(src.replace("\r\n", "\n").encode()).hexdigest()[:8]


def load():
    """網頁用的檢驗結果；沒有檔案時回傳 None。"""
    r = read_json(OUT, None)
    if r:
        r["stale"] = r["rule"] != rule_id()
    return r


# ---------------- 下載 ----------------
def fetch():
    bad, d = 0, LAST
    while d >= FIRST:
        for m in ("twse", "tpex") if d.weekday() < 5 else ():
            for kind in ("price", "chip"):
                p = os.path.join(HIST, kind, f"{d:%Y%m%d}_{m}.json")
                if os.path.exists(p):
                    continue
                if kind == "chip" and read_json(os.path.join(HIST, "price", f"{d:%Y%m%d}_{m}.json"), None) == {}:
                    write_json(p, {})   # 休市日不用再查法人
                    continue
                try:
                    write_json(p, daily.JOBS[(kind, m)][1](d) or {})
                    bad = 0
                except Exception as e:  # noqa: BLE001
                    bad += 1
                    log(f"失敗 {d} {m} {kind}：{e}")
                    if bad >= 3:
                        sys.exit("連續失敗，先停止以免被封鎖；稍後重新執行會從中斷處繼續")
        if d.day == 1:
            log(f"已下載到 {d}")
        d -= timedelta(days=1)
    for y in range(FIRST.year, LAST.year + 1):
        for m, (url, _, _) in exdiv.SOURCES.items():
            p = os.path.join(HIST, "exdiv", f"{m}_{y}.json")
            if not os.path.exists(p):
                write_json(p, {"days": exdiv.parse(m, http_get(url.format(y=y), timeout=90))})
        for m, url in exdiv.CORP.items():
            p = os.path.join(HIST, "exdiv", f"{m}_{y}.json")
            if not os.path.exists(p):
                write_json(p, {"days": exdiv.parse_corp(http_get(url.format(y=y), timeout=90))})
    for y, mo in [(2018, x) for x in (10, 11, 12)] + [(y, x) for y in range(2019, 2024) for x in range(1, 13)]:
        p = os.path.join(HIST, "revenue", f"{y}{mo:02d}.json")
        if not os.path.exists(p):
            r = fundamentals._fetch_revenue_month(y, mo)
            if r:
                write_json(p, r)
    log("歷史資料下載完成")


# ---------------- 準備 ----------------
def load_days(kind):
    parts = {}
    for root in (os.path.join(HIST, kind), os.path.join(RAW_DIR, kind)):
        for fn in os.listdir(root):
            if fn.endswith(".json"):
                parts.setdefault(fn[:8], {})[fn[9:13]] = os.path.join(root, fn)
    out = {}
    for d in sorted(parts):
        if len(parts[d]) < 2:
            continue
        a, b = (read_json(parts[d][m]) for m in ("twse", "tpex"))
        if a and b:
            out[datetime.strptime(d, "%Y%m%d").date()] = {**a, **b}
        elif a or b:
            log(f"⚠ {kind} {d} 只有一個市場有資料，略過")
    return out


def revenue_dir():
    """data/raw 與 data/hist 的月營收合併到同一個資料夾（重疊的月份以 data/raw 為準）。"""
    dst = os.path.join(HIST, "revenue_all")
    os.makedirs(dst, exist_ok=True)
    for src in (os.path.join(HIST, "revenue"), os.path.join(RAW_DIR, "revenue")):
        for fn in os.listdir(src):
            if fn.endswith(".json"):
                write_json(os.path.join(dst, fn), read_json(os.path.join(src, fn)))
    return dst


def prepare():
    price, chip = load_days("price"), load_days("chip")
    diff = sorted(set(price) ^ set(chip))
    if diff:
        log(f"⚠ 行情與法人日期不一致：{diff[:5]}")
    P = analyze.build_price_panel(price, exdiv.load(os.path.join(HIST, "exdiv")))
    C = analyze.build_chip_panel(chip, P["c"].index, list(P["c"].columns))
    rev = revenue_dir()

    # 已下市的公司：產業用代號前兩碼相同的公司中最多的那一類代替
    U = read_json(os.path.join(RAW_DIR, "universe.json"))
    common = [x for x in P["c"].columns if re.fullmatch(r"[1-8]\d{3}|9[02-9]\d{2}", x)]
    gone = [x for x in common if x not in U]
    for x in gone:
        cnt = Counter(u["industry"] for k, u in U.items() if k[:2] == x[:2])
        U[x] = {"code": x, "name": x, "market": "", "industry": cnt.most_common(1)[0][0] if cnt else "其他"}

    D = {}
    analyze.backtest(P, C, U, {}, rev_dir=rev, detail=D)
    sig, rs, hold_bk, _ = breakout.signals(P, C, rev)
    cols = {x: i for i, x in enumerate(P["c"].columns)}
    pos = [cols[x] for x in D["codes"]]
    sig, rs = sig[:, pos], rs[:, pos]
    D["hold"] = {"rec": D["hold"], "bk": hold_bk[:, pos]}   # 兩套策略的出場規則不同
    D.update(idx=P["c"].index, bear=analyze.market_bear(P, P["c"].index), etf=P["o"]["0050"].values,
             bk={k: breakout.picks_on(sig, rs, k) for k in range(len(sig))}, n_stocks=len(common), n_gone=len(gone))
    return D


# ---------------- 評分 ----------------
def account(D, p, rb, i0, i1, slip):
    """p：rec＝網頁推薦、bk＝突破。回傳每日報酬（開盤到開盤）。"""
    r = analyze._sim_account(rb, i0, list(range(i0 + 1, i1 + 1)), D[p], D["O"], D["H"], D["L"], D["Cl"], D["hold"][p], D["liquid"],
                             buffer=True, fill="open", bear=D["bear"], bear_n=analyze.ACCOUNT["bear_n"], slip=slip)
    nav = np.array([1.0] + r["nav"])
    D.setdefault("traded", {})[(p, i0, i1)] = 2 * sum(r["turns"]) / ((i1 - i0) / 252)   # 每年買賣總額是資金的幾倍
    return nav[1:] / nav[:-1] - 1


def series(D, p, when, i0, i1, slip=0.0):
    """when：daily＝每天檢查；0～4＝每週最後交易日往前移幾天；split＝資金分五份，各用一個換股日。

    每兩週換股：(天數, 0 或 1)＝每週最後交易日往前移幾天、用哪一週換股。傳入清單時，資金平均分成幾份，各用其中一種。"""
    if when == "daily":
        return account(D, p, list(range(i0, i1)), i0, i1, slip)
    parts = list(range(5)) if when == "split" else when
    if isinstance(parts, list):   # 各份資金獨立累積，不互相搬動
        navs, traded = [], []
        for q in parts:
            navs.append(np.cumprod(1 + series(D, p, q, i0, i1, slip)))
            traded.append(D["traded"][(p, i0, i1)])
        nav, D["traded"][(p, i0, i1)] = np.mean(navs, axis=0), float(np.mean(traded))
        return nav / np.r_[1.0, nav[:-1]] - 1
    q, week = when if isinstance(when, tuple) else (when, None)
    rb = [k - q for k in range(i0, i1 + 1) if D["week_end"][k] and i0 <= k - q < i1 and (week is None or biweek_on(D["idx"][k]) == (week == 0))]
    return account(D, p, rb, i0, i1, slip)


def alpha_t(y, m, lag=10):
    """扣掉跟著 0050 漲跌的部分後，剩餘報酬的 t 值（Newey-West）。

    只檢驗一套規則時大於 2 算明顯；這裡前後試過近 200 種規則，光靠運氣就可能超過 2，所以網頁用「計入滑價後 >= 3」判斷。"""
    X = np.column_stack([np.ones(len(y)), m])
    b, *_ = np.linalg.lstsq(X, y, rcond=None)
    Z = X * (y - X @ b)[:, None]
    S = Z.T @ Z
    for q in range(1, lag + 1):
        G = Z[q:].T @ Z[:-q]
        S += (1 - q / (lag + 1)) * (G + G.T)
    V = np.linalg.inv(X.T @ X)
    return round(float(b[0] / np.sqrt((V @ S @ V)[0, 0])), 1)


def outflow_stats(D, i0, i1):
    """資金流出清單上榜後的漲跌：隔日開盤算起，和同日流動股平均比較（未計成本）。"""
    O, Cl, out = D["O"], D["Cl"], {}
    for hz in OUT_DAYS:
        ret, exc = [], []
        for k in range(i0, i1 - hz):
            w = D["weak"].get(k)
            if w is None or not len(w):
                continue
            with np.errstate(invalid="ignore", divide="ignore"):
                g = (Cl[k + hz] / O[k + 1] - 1) * 100
            x = g[w][~np.isnan(g[w])]
            ret.extend(x)
            exc.extend(x - np.nanmean(g[D["liquid"][k]]))
        ret, exc = np.array(ret), np.array(exc)
        out[str(hz)] = {"down": round(float((ret < 0).mean() * 100), 1), "lag": round(float((exc < 0).mean() * 100), 1),
                        "excess": round(float(exc.mean()), 2)}
    return out


def evaluate(D):
    idx, n = D["idx"], len(D["idx"])
    first, seen, last = min(D["rec"]) + 5, int(idx.searchsorted(pd.Timestamp(SEEN))), n - 2
    day = lambda k: idx[k].strftime("%Y-%m-%d")
    res = {"made": date.today().isoformat(), "rule": rule_id(), "slip": SLIP * 100, "stocks": D["n_stocks"], "gone": D["n_gone"], "periods": {}}
    for key, i0, i1 in (("new", first, seen), ("seen", seen, last), ("all", first, last)):
        ds = list(idx[i0: i1 + 1])
        etf = D["etf"][i0 + 2: i1 + 2] / D["etf"][i0 + 1: i1 + 1] - 1   # 與模擬帳戶相同：開盤到開盤，含息
        met = lambda r: analyze._nav_metrics(np.r_[1.0, np.cumprod(1 + r)], ds)
        runs = {k: series(D, p, w, i0, i1) for k, (p, w) in RUNS.items()}
        out = {"from": day(i0 + 1), "to": day(i1), "etf": met(etf)}
        for k, (p, w) in RUNS.items():
            sl = series(D, p, w, i0, i1, SLIP)
            out[k] = {**met(runs[k]), "t": alpha_t(runs[k], etf), "slip": {**met(sl), "t": alpha_t(sl, etf)}, "traded": round(D["traded"][(p, i0, i1)], 1)}
        out["shift"] = {p: [met(series(D, p, q, i0, i1))["total"] for q in range(5)] for p in ("rec", "bk")}
        out["shift"]["bi"] = [met(series(D, "rec", [(q, 0), (q, 1)], i0, i1))["total"] for q in range(5)]
        out["outflow"] = outflow_stats(D, i0, i1)
        res["periods"][key] = out
        if key == "all":
            all_r = {"etf": etf, **runs}
            yr = np.array([d.year for d in ds[1:]])
            res["years"] = [{"y": int(y), **{k: round(float(np.prod(1 + r[yr == y]) - 1) * 100, 1) for k, r in all_r.items()}} for y in np.unique(yr)]
            step = [j for j in range(len(etf)) if D["week_end"][i0 + 1 + j] or j == len(etf) - 1]   # 曲線每週一點
            res["curve"] = {"dates": [day(i0 + 1 + j) for j in step],
                            **{k: [round(float(x), 3) for x in np.cumprod(1 + all_r[k])[step]] for k in ("etf", "base_split", "bk_day")}}
        log(f"{key} {out['from']}～{out['to']}：" + "、".join(f"{k} {out[k]['total']}%／{out[k]['mdd']}%" for k in ("etf", *RUNS)))
    return res


if __name__ == "__main__":
    if sys.argv[1:] == ["fetch"]:
        fetch()
    else:
        log("整理 2019 年至今的資料…")
        data = prepare()
        log("計算中…")
        write_json(OUT, evaluate(data))
        log(f"已寫入 {OUT}")
