"""長期檢驗：用 2019 年至今的資料檢查現行規則，結果存成 config/longtest.json 供網頁顯示。

選股規則是看 2024/3 之後的資料訂的，2019～2024/3 當時沒看過。
但網頁推薦的出場規則（只看季線，2026-12-27）和「營收接近一年新高」條件（2026-12-29）都是看過全部期間才改的，成績偏樂觀；
真正沒看過的只有實盤追蹤。
只用官方產業分類（概念股清單是現在整理的，有後見之明），股票包含後來下市的公司（營收與產業由 fetch 另外補齊）。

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
from concurrent.futures import ThreadPoolExecutor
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
BI_FRI, BI_ALT = (0, 0), (0, 1)   # 每兩週換股：網頁和實盤實際用的換股週（holidays.BIWEEK），以及剛好錯開一週的排法
BI_SPLIT = [(q, w) for q in range(5) for w in (0, 1)]   # 五種換股日 × 兩種換股週，資金分十份
RUNS = {                # 名稱 -> (名單, 換股時機)
    "base_fri": ("rec", 0), "base_split": ("rec", "split"),
    "bi_fri": ("rec", BI_FRI), "bi_alt": ("rec", BI_ALT), "bi_split": ("rec", BI_SPLIT),
    "bk_day": ("bk", "daily"), "bk_split": ("bk", "split"),
    "bw_fri": ("bw", 0), "bw_split": ("bw", "split"), "b90_fri": ("b90", 0), "b90_split": ("b90", "split"),   # breakout.WEEKLY
}


def rule_id():
    """受檢驗規則的指紋；和 config/longtest.json 記的不同時，網頁會提示結果已過期。"""
    src = json.dumps([strategy.DEFAULTS, analyze.ACCOUNT, analyze.PORT_N, breakout.RULE, breakout.ACCOUNT, breakout.WEEKLY], sort_keys=True)
    src += inspect.getsource(strategy.group_heat) + inspect.getsource(strategy.rank_picks) + inspect.getsource(strategy.recommend_cross_section) + inspect.getsource(analyze.hold_ok) + inspect.getsource(analyze._sim_account) + inspect.getsource(breakout.signals) + inspect.getsource(breakout.weekly_signals)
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
    fetch_delisted()
    log("歷史資料下載完成")


# 已下市的公司：公開資訊觀測站的月營收頁、證交所的股票清單都只列現在還在的公司，要另外補，否則這些股票一開始就被營收條件排除
GONE_REV = os.path.join(HIST, "delisted_revenue.json")        # {代號: {"201901": 千元}}，來源 FinMind
GONE_IND = os.path.join(HIST, "delisted_industry.json")       # {代號: 產業}，來源是交易所下市那年的分類行情表
FINMIND = "https://api.finmindtrade.com/api/v4/data?dataset=TaiwanStockMonthRevenue&data_id={c}&start_date=2017-10-01"
QUOTES = {
    "twse": "https://www.twse.com.tw/exchangeReport/MI_INDEX?response=json&date={d:%Y%m%d}&type={t}",
    "tpex": "https://www.tpex.org.tw/www/zh-tw/afterTrading/otc?date={d:%Y/%m/%d}&type={t}&response=json",
}
SECTORS = {   # 交易所的分類代碼 -> 現在股票清單用的產業名稱
    "24": "半導體業", "26": "光電業", "28": "電子零組件業", "22": "生技醫療業", "25": "電腦及週邊設備業", "27": "通信網路業",
    "31": "其他電子業", "05": "電機機械", "20": "其他業", "14": "建材營造業", "17": "金融保險業", "30": "資訊服務業", "04": "紡織纖維",
    "21": "化學工業", "29": "電子通路業", "10": "鋼鐵工業", "02": "食品工業", "16": "觀光餐旅", "15": "航運業", "03": "塑膠工業",
    "18": "貿易百貨業", "12": "汽車工業", "32": "文化創意業", "34": "數位雲端", "36": "數位雲端", "35": "綠能環保", "37": "運動休閒",
    "38": "居家生活", "06": "電器電纜", "23": "油電燃氣業", "11": "橡膠工業", "09": "造紙工業", "08": "玻璃陶瓷", "01": "水泥工業", "33": "農業科技業",
}


def is_common(code):
    return bool(re.fullmatch(r"[1-8]\d{3}|9[02-9]\d{2}", code))   # 00xx 是 ETF、91xx 是存託憑證


def delisted_spans():
    """已不在股票清單、但行情裡出現過的普通股：{代號: (市場, 第一天, 最後一天)}，市場以最後出現的為準。"""
    U, span = read_json(os.path.join(RAW_DIR, "universe.json")), {}
    for root in (os.path.join(HIST, "price"), os.path.join(RAW_DIR, "price")):
        for fn in sorted(os.listdir(root)) if os.path.isdir(root) else ():
            if fn.endswith(".json"):
                d, m = datetime.strptime(fn[:8], "%Y%m%d").date(), fn[9:13]
                for c in read_json(os.path.join(root, fn)):
                    if c not in U and is_common(c):
                        first = span[c][1] if c in span and span[c][0] == m else d
                        span[c] = (m, first, d)
    return span


def fetch_delisted():
    span = delisted_spans()
    with ThreadPoolExecutor(3) as pool:   # 三個不同的網站，各自照間隔抓
        jobs = [pool.submit(_delisted_industry, m, span) for m in QUOTES]
        rev = read_json(GONE_REV, {})
        for c in sorted(set(span) - set(rev)):
            j = http_get(FINMIND.format(c=c), retries=2)
            if j.get("status") != 200:
                raise RuntimeError(f"FinMind：{j.get('msg')}")
            rev[c] = {f"{r['revenue_year']}{r['revenue_month']:02d}": r["revenue"] / 1000 for r in j["data"] if r.get("revenue") is not None}
            write_json(GONE_REV, rev)
        found = {}
        for x in jobs:
            found.update(x.result())
    ind = {**{c: None for c in span}, **read_json(GONE_IND, {}), **found}   # None＝官方分類表裡也沒有，不再重查
    write_json(GONE_IND, ind)
    miss = sorted(c for c in span if not rev.get(c)), sorted(c for c in span if not ind[c])
    log(f"已下市 {len(span)} 檔：查不到營收 {miss[0]}、查不到產業 {miss[1]}")


def _delisted_industry(market, span):
    """用交易所的分類行情表，查出每檔股票下市那一年屬於哪個產業。"""
    known, need, out = read_json(GONE_IND, {}), {}, {}
    for c, (m, first, last) in sorted(span.items(), key=lambda x: x[1][2]):
        if m == market and c not in known:   # 同一年下市的一起查，用其中最早下市那檔的最後一天
            days = need.setdefault(last.year, [])
            hit = next((x for x in days if x[0] >= first), None)
            hit[1].add(c) if hit else days.append((last, {c}))
    for d, codes in (x for v in need.values() for x in v):
        for t, name in SECTORS.items():
            if not codes:
                break
            for tb in http_get(QUOTES[market].format(d=d, t=t)).get("tables") or []:
                if "代號" in ((tb.get("fields") or [""])[0] or ""):
                    hit = codes & {str(r[0]).strip() for r in tb.get("data") or []}
                    out.update({c: name for c in hit})
                    codes -= hit
        log(f"  產業分類 {market} {d} 查完，剩 {len(codes)} 檔沒有找到")
    return out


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
    """data/raw 與 data/hist 的月營收合併到同一個資料夾（重疊的月份以 data/raw 為準），並補上已下市公司的營收。"""
    gone = read_json(GONE_REV, {})
    dst = os.path.join(HIST, "revenue_all")
    os.makedirs(dst, exist_ok=True)
    for src in (os.path.join(HIST, "revenue"), os.path.join(RAW_DIR, "revenue")):
        for fn in os.listdir(src):
            if fn.endswith(".json"):
                x, ym = read_json(os.path.join(src, fn)), fn[:6]
                for c, rev in gone.items():
                    if c not in x and ym in rev:
                        base = rev.get(f"{int(ym) - 100}")
                        x[c] = {"rev": rev[ym], "mom": None, "yoy": round((rev[ym] / base - 1) * 100, 2) if base and base > 0 else None}
                write_json(os.path.join(dst, fn), x)
    return dst


def prepare():
    price, chip = load_days("price"), load_days("chip")
    diff = sorted(set(price) ^ set(chip))
    if diff:
        log(f"⚠ 行情與法人日期不一致：{diff[:5]}")
    P = analyze.build_price_panel(price, exdiv.load(os.path.join(HIST, "exdiv")))
    C = analyze.build_chip_panel(chip, P["c"].index, list(P["c"].columns))
    rev = revenue_dir()

    # 已下市的公司：產業用交易所當年的分類；查不到的不放進任何族群（寧可選不到，也不要猜錯而影響整個族群的熱度）
    U = read_json(os.path.join(RAW_DIR, "universe.json"))
    common = [x for x in P["c"].columns if is_common(x)]
    gone, ind, rv = [x for x in common if x not in U], read_json(GONE_IND, {}), read_json(GONE_REV, {})
    miss = [x for x in gone if x not in ind or x not in rv]
    if miss:
        log(f"⚠ 已下市的 {len(miss)} 檔缺產業或營收，成績會偏樂觀；請先執行 longtest.py fetch：{miss[:10]}")
    for x in gone:
        U[x] = {"code": x, "name": x, "market": "", "industry": ind.get(x)}

    D = {}
    analyze.backtest(P, C, U, {}, rev_dir=rev, detail=D)
    sig_all, rs, hold_bk, _ = breakout.signals(P, C, rev)
    cols = {x: i for i, x in enumerate(P["c"].columns)}
    pos = [cols[x] for x in D["codes"]]
    sig, rs = sig_all[:, pos], rs[:, pos]
    weekly, hold_bw = breakout.weekly_signals(P, sig_all, rev)
    D["hold"] = {"rec": D["hold"], "bk": hold_bk[:, pos], **{k: hold_bw[:, pos] for k in weekly}}   # 各策略的出場規則不同
    D.update({w: {k: breakout.picks_on(x[:, pos], rs, k) for k in range(len(x))} for w, x in weekly.items()})
    D.update(idx=P["c"].index, bear=analyze.market_bear(P, P["c"].index), etf=P["o"]["0050"].values,
             bk={k: breakout.picks_on(sig, rs, k) for k in range(len(sig))}, n_stocks=len(common), n_gone=len(gone))
    return D


# ---------------- 評分 ----------------
def account(D, p, rb, i0, i1, slip):
    """p：rec＝網頁推薦、bk＝突破、bw 與 b90＝突破每週檢查版。回傳每日報酬（開盤到開盤）。"""
    r = analyze._sim_account(rb, i0, list(range(i0 + 1, i1 + 1)), D[p], D["O"], D["H"], D["L"], D["Cl"], D["hold"][p], D["liquid"],
                             buffer=True, fill="open", bear=D["bear"], bear_n=analyze.ACCOUNT["bear_n"], slip=slip, traded=D["traded_on"], gone=D["gone"])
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

    只檢驗一套規則時大於 2 算明顯；這裡前後試過約 300 種規則，光靠運氣就可能超過 2，所以網頁用「計入滑價後 >= 3」判斷。"""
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
        for name, w in (("bi", 0), ("bi_alt", 1)):
            out["shift"][name] = [met(series(D, "rec", (q, w), i0, i1))["total"] for q in range(5)]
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
