"""把原始資料整理成面板，計算個股摘要、族群資金流向與回測。"""
import json
import os
from datetime import date

import numpy as np
import pandas as pd

import indicators as ind
from holidays import month_done, week_done, week_last
from strategy import DEFAULTS, outflow_cross_section, recommend_cross_section

WIN = 3  # 近 3 個交易日


# ---------------- 面板 ----------------
def build_price_panel(price_by_date, exdiv=None):
    dates = sorted(price_by_date)
    codes = sorted({c for d in dates for c in price_by_date[d]})
    arr = np.full((6, len(dates), len(codes)), np.nan)
    cidx = {c: i for i, c in enumerate(codes)}
    for di, d in enumerate(dates):
        for code, row in price_by_date[d].items():
            j = cidx[code]
            for k in range(6):
                if row[k] is not None:
                    arr[k, di, j] = row[k]
    idx = pd.DatetimeIndex(dates)
    P = {k: pd.DataFrame(arr[i], index=idx, columns=codes) for i, k in enumerate(["o", "h", "l", "c", "v", "a"])}
    # 無成交（暫停交易或當日無量）時沿用前收盤，量為 0
    no_trade = P["c"].isna()
    P["c"] = P["c"].ffill()
    for k in ("o", "h", "l"):
        P[k] = P[k].where(~no_trade, P["c"]).where(P["c"].notna())
    P["v"] = P["v"].fillna(0).where(P["c"].notna())
    P["a"] = P["a"].fillna(0).where(P["c"].notna())
    return adjust_corporate_actions(P, exdiv)


LIMIT_GAP = 0.11   # 台股漲跌幅限制 ±10%，開盤跳空超過 11% 視為分割/減資/面額變更等公司行動


def adjust_corporate_actions(P, exdiv=None):
    """把除權息、股票分割、減資等造成的價格斷層往前還原，避免回測與日出日落出現假訊號。

    除權息：用交易所公布的參考價比例（exdiv.load()），還原後的報酬等於股利再投入。
    分割、減資等：開盤價相對前收盤跳空超過 ±11%（超出漲跌停），且已上市滿 5 個交易日（新上市前 5 日無漲跌幅限制）。
    以「當日開盤 ÷ 前日收盤」作為調整比例，套用到之前所有 K 棒（成交量反向調整）。
    P["div"] 是只含除權息的還原係數，還原價 ÷ div ＝ 當時實際看到的價格（分割除外）。
    """
    c, o = P["c"], P["o"]
    gap = o / c.shift(1)
    listed_days = c.notna().cumsum()
    event = ((gap - 1).abs() > LIMIT_GAP) & (listed_days > 5)
    div = pd.DataFrame(1.0, index=c.index, columns=c.columns)
    for d, m in (exdiv or {}).items():
        d = pd.Timestamp(d)
        if d in div.index:
            cs = [x for x in m if x in div.columns]
            div.loc[d, cs] = [m[x] for x in cs]
    div = div.where(c.shift(1).notna(), 1.0)
    event &= div == 1   # 有交易所公布的除權息就以它為準
    split = gap.where(event, 1.0).fillna(1.0)
    back = lambda r: r.iloc[::-1].cumprod().iloc[::-1].shift(-1).fillna(1.0)
    P["div"] = back(div)
    P["raw"] = c   # 未還原的收盤價：法人買賣超是原始股數，換算金額要用當時的價格
    # 某日的調整係數 = 之後所有事件比例的乘積
    factor = back(split) * P["div"]
    for k in ("o", "h", "l", "c"):
        P[k] = P[k] * factor
    P["v"] = P["v"] / back(split.where((div - 1).abs() <= LIMIT_GAP, div))   # 大比例配股也要調整成交量
    P["adj_events"] = int(event.values.sum())
    P["div_events"] = int((div != 1).values.sum())
    return P


def build_chip_panel(chip_by_date, price_index, codes):
    dates = [d for d in sorted(chip_by_date) if pd.Timestamp(d) in price_index]
    arr = np.zeros((4, len(dates), len(codes)))
    cidx = {c: i for i, c in enumerate(codes)}
    for di, d in enumerate(dates):
        for code, row in chip_by_date[d].items():
            j = cidx.get(code)
            if j is not None:
                arr[:, di, j] = row
    idx = pd.DatetimeIndex(dates)
    return {k: pd.DataFrame(arr[i], index=idx, columns=codes) for i, k in enumerate(["f", "t", "d", "all"])}


def streak(df):
    """連續買超（正）或連續賣超（負）天數，以最後一列為準。"""
    sgn = np.sign(df.values)
    out = np.zeros(sgn.shape[1], dtype=int)
    last = sgn[-1]
    for j in range(sgn.shape[1]):
        s = last[j]
        if s == 0:
            continue
        n = 0
        for i in range(sgn.shape[0] - 1, -1, -1):
            if sgn[i, j] == s:
                n += 1
            else:
                break
        out[j] = int(s * n)
    return pd.Series(out, index=df.columns)


def streak_panel(df):
    """每一天的連買天數（只算買超，賣超或 0 歸零）。供回測用。"""
    pos = (df.values > 0).astype(int)
    out = np.zeros_like(pos)
    for i in range(len(pos)):
        out[i] = (out[i - 1] + 1) * pos[i] if i else pos[i]
    return pd.DataFrame(out, index=df.index, columns=df.columns)


# ---------------- 族群 ----------------
def build_groups(universe, concepts, codes):
    groups = {}
    for code in codes:
        s = universe.get(code)
        if s:
            groups.setdefault("產業:" + s["industry"], []).append(code)
    cs = set(codes)
    for name, lst in concepts.items():
        if name.startswith("_"):
            continue
        members = [c for c in dict.fromkeys(lst) if c in cs]
        if members:
            groups["概念:" + name] = members
    return {g: m for g, m in groups.items() if len(m) >= 3}


# ---------------- 主計算 ----------------
def compute(P, C, universe, concepts, valuation, revenue, epsm, news):
    o, h, l, c, v, a = (P[k] for k in ("o", "h", "l", "c", "v", "a"))
    codes = [x for x in c.columns if x in universe]
    o, h, l, c, v, a = (x[codes] for x in (o, h, l, c, v, a))
    C = {k: df.reindex(columns=codes, fill_value=0) for k, df in C.items()}
    last_date = c.index[-1]

    # 日 / 週 / 月
    tf = {"d": ind.timeframe_summary(h, l, c)}
    for f, key in (("W", "w"), ("M", "m")):
        bars, _ = ind.resample(o, h, l, c, v, f)
        tf[key] = ind.timeframe_summary(bars["h"], bars["l"], bars["c"])
    provisional = {"w": not week_done(last_date), "m": not month_done(last_date)}

    ma20 = c.rolling(20).mean().iloc[-1]
    ma60 = c.rolling(60).mean().iloc[-1]
    ma20_prev = c.rolling(20).mean().iloc[-2]
    ma60_prev = c.rolling(60).mean().iloc[-2]

    close = c.iloc[-1]
    chg1 = (c.iloc[-1] / c.iloc[-2] - 1) * 100
    ret3 = (c.iloc[-1] / c.iloc[-1 - WIN] - 1) * 100
    ret5 = (c.iloc[-1] / c.iloc[-6] - 1) * 100
    ret20 = (c.iloc[-1] / c.iloc[-21] - 1) * 100
    vol_lots = v.iloc[-1] / 1000
    avgvol20 = v.iloc[-20:].mean() / 1000
    amt3 = a.iloc[-WIN:].sum() / 1e8
    base_amt = a.iloc[-20 - WIN:-WIN].mean() / 1e8
    vol_ratio = amt3 / (base_amt * WIN).replace(0, np.nan)

    chip_ok = len(C["all"]) >= WIN and C["all"].index[-1] == last_date
    chip_amt = {}
    if chip_ok:
        px = P["raw"][codes].reindex(C["all"].index)
        for k in ("f", "t", "d", "all"):
            chip_amt[k] = (C[k].iloc[-WIN:] * px.iloc[-WIN:]).sum() / 1e8   # 億元
        chip_lots = {k: C[k].iloc[-WIN:].sum() / 1000 for k in ("f", "t", "d", "all")}
        f_streak, t_streak = streak(C["f"]), streak(C["t"])
        chip_1d = {k: C[k].iloc[-1] / 1000 for k in ("f", "t", "d")}

    groups = build_groups(universe, concepts, codes)
    stock_groups = {}
    for g, mem in groups.items():
        for m in mem:
            stock_groups.setdefault(m, []).append(g)

    stocks = []
    for code in codes:
        if pd.isna(close[code]) or code not in tf["d"]:
            continue
        u = universe[code]
        rec = {
            "code": code, "name": u["name"], "market": u["market"], "industry": u["industry"],
            "groups": stock_groups.get(code, []),
            "close": _r(close[code]), "chg": _r(chg1[code]), "ret3": _r(ret3[code]), "ret5": _r(ret5[code]),
            "ret20": _r(ret20[code]), "vol": _r(vol_lots[code], 0), "avgvol20": _r(avgvol20[code], 0),
            "amt3": _r(amt3[code]), "vol_ratio": _r(vol_ratio[code]),
            "ma20": _r(ma20[code]), "ma60": _r(ma60[code]),
            "ma20_up": None if pd.isna(ma20_prev[code]) else bool(ma20[code] > ma20_prev[code]),
            "ma60_up": None if pd.isna(ma60_prev[code]) else bool(ma60[code] > ma60_prev[code]),
            "tf": {k: tf[k].get(code) for k in ("d", "w", "m")},
        }
        if chip_ok:
            rec.update({
                "f3": _r(chip_lots["f"][code], 0), "t3": _r(chip_lots["t"][code], 0), "d3": _r(chip_lots["d"][code], 0),
                "i3": _r(chip_lots["all"][code], 0),
                "f3_amt": _r(chip_amt["f"][code]), "t3_amt": _r(chip_amt["t"][code]),
                "d3_amt": _r(chip_amt["d"][code]), "i3_amt": _r(chip_amt["all"][code]),
                "f1": _r(chip_1d["f"][code], 0), "t1": _r(chip_1d["t"][code], 0), "d1": _r(chip_1d["d"][code], 0),
                "f_streak": int(f_streak[code]), "t_streak": int(t_streak[code]),
            })
        rec.update(valuation.get(code, {}))
        rec.update(revenue.get(code, {}))
        rec.update(epsm.get(code, {}))
        nw = news.get(code)
        if nw:
            rec.update(nw)
        stocks.append(rec)

    by_code = {s["code"]: s for s in stocks}
    group_rows = []
    for g, mem in groups.items():
        ms = [by_code[m] for m in mem if m in by_code and by_code[m]["ret3"] is not None]
        if len(ms) < 3:
            continue
        r3 = [m["ret3"] for m in ms]
        amt = sum(m["amt3"] or 0 for m in ms)
        base = sum((base_amt.get(m["code"]) or 0) * WIN for m in ms)
        row = {
            "id": g, "type": g.split(":")[0], "name": g.split(":", 1)[1], "n": len(ms),
            "ret3": _r(float(np.mean(r3))), "ret3_med": _r(float(np.median(r3))),
            "up_ratio": _r(sum(1 for x in r3 if x > 0) / len(ms), 3),
            "amt3": _r(amt), "vol_ratio": _r(amt / base) if base else None,
            "members": [m["code"] for m in sorted(ms, key=lambda m: -m["ret3"])],
        }
        if chip_ok:
            for k in ("f3_amt", "t3_amt", "d3_amt", "i3_amt"):
                row[k] = _r(sum(m.get(k) or 0 for m in ms))
            row["trust_buyers"] = sum(1 for m in ms if (m.get("t_streak") or 0) >= 2)
        group_rows.append(row)

    meta = {
        "date": last_date.strftime("%Y-%m-%d"),
        "chip_date": C["all"].index[-1].strftime("%Y-%m-%d") if len(C["all"]) else None,
        "chip_ok": bool(chip_ok),
        "provisional": provisional, "week_last": week_last(last_date).strftime("%Y-%m-%d"),
        "n_stocks": len(stocks),
        "history_from": c.index[0].strftime("%Y-%m-%d"),
    }
    return {"meta": meta, "stocks": stocks, "groups": group_rows}


def _r(x, nd=2):
    if x is None:
        return None
    try:
        if pd.isna(x):
            return None
    except (TypeError, ValueError):
        pass
    return round(float(x), nd) if nd else int(round(float(x)))


# ---------------- 回測 ----------------
COST = 0.585        # 來回交易成本 %：手續費 0.1425%×2 + 證交稅 0.3%（未計折扣）
TUNE_START = "2025-12-19"   # 分段日。最初的規則用這天之後的資料訂定，但後來的調整（投信加分、大盤濾網等）
                            # 兩段都看過才選，所以前段（oos）也不是真正的樣本外；沒看過的資料只有 track.py 的實盤追蹤
# 出場規則：名稱 -> (說明, 最長持有交易日)
EXITS = {
    "hold20": ("固定持有 20 日", 20),
    "sunset": ("日級別翻日落", 20),
    "w_sunset_close": ("週級別日落（週 K 收完確認）", 60),
    "trend": ("續抱：每週五檢查，週級別轉空或跌破季線才出場", 120),
}
OUT_DAYS = (5, 10, 20)   # 資金流出清單的觀察天數
PORT_N = 10   # 模擬帳戶持股檔數
LIMIT = 0.095  # 漲跌停判斷門檻（台股 ±10%，留一點 tick 誤差）
# 模擬帳戶預設設定（2026-12 驗證：0050 跌破 200 日線時持股上限 5 檔，樣本外最大回撤 -28%→-17%、報酬 +60%→+66%；
# 樣本內報酬 +120%→+115%、回撤不變。空頭時不買新股或全部出清在樣本外更好，但樣本內傷害大，故取折衷）
ACCOUNT = {"fill": "open", "bear": "ma200", "bear_n": 5}


def _sim_account(rb, i0, days, picks_by_day, O, H, L, Cl, hold_ok, liquid, *, n=PORT_N, buffer=True,
                 bear=None, bear_n=None, fill=None, slot=True):
    """模擬帳戶：rb 日收盤選股，隔日開盤成交。

    buffer：續抱（持股仍符合 hold_ok 就不賣）；False＝每週全部換新。
    bear / bear_n：bear[k] 為 True（大盤空頭）時，持股上限改為 bear_n 檔（仍符合續抱的不會被迫賣出）；
                   bear_n=-1 表示空頭時全部出清。
    fill："open"＝開盤就漲停視為買不到（跌停開盤賣不掉，隔天再賣）；"locked"＝只有一字漲跌停才算；None＝不考慮。
          買不到時依推薦排名往下遞補。
    slot：每檔固定 1/n 資金，不足 n 檔時其餘放現金（False＝持股不足時平均分配全部資金）。
    """
    n_days = len(Cl)
    rbset = set(rb)
    eq, cur, nav, turns = 1.0, [], [], []
    pending, entered, stuck = None, {}, set()
    skipped = 0

    def blocked(k, j, up):
        if fill is None:
            return False
        if np.isnan(O[k, j]):
            return True
        if up:   # 一字漲停＝最低價也在漲停價
            return (O[k, j] if fill == "open" else L[k, j]) >= Cl[k - 1, j] * (1 + LIMIT)
        return (O[k, j] if fill == "open" else H[k, j]) <= Cl[k - 1, j] * (1 - LIMIT)

    for k in [i0] + days:
        if k > i0:
            target = None
            if pending is not None:
                keep, cands, tgt = pending
                target = list(keep)
                for j in cands:
                    if len(target) >= tgt:
                        break
                    if j in target:
                        continue
                    if j not in cur and blocked(k, j, True):
                        skipped += 1
                        continue
                    target.append(j)
            elif stuck:
                target = [j for j in cur if j not in stuck]
            if target is not None:
                sells = [j for j in cur if j not in target]
                stay = [j for j in sells if blocked(k, j, False)]
                stuck = set(stay)
                new = target + stay
                ns, nb = len(sells) - len(stay), len([j for j in new if j not in cur])
                ds = (max(n, len(cur)) if slot else len(cur)) or 1
                db = (max(n, len(new)) if slot else len(new)) or 1
                eq *= 1 - (ns / ds * (0.001425 + 0.003) + nb / db * 0.001425)
                if pending is not None:
                    turns.append((ns / ds + nb / db) / 2)
                entered = {j: entered.get(j, k) for j in new}
                cur, pending = new, None
            if cur and k + 1 < n_days:
                rr = np.clip(np.nan_to_num(O[k + 1, cur] / O[k, cur] - 1), -0.5, 1.0)
                eq *= 1 + float(rr.sum()) / (max(n, len(cur)) if slot else len(cur))
            nav.append(eq)
        if k in rbset:
            pending = _plan(k, cur, picks_by_day, hold_ok, liquid, n, buffer, bear, bear_n)
    return {"nav": nav, "turns": turns, "cur": cur, "entered": entered, "pending": pending, "skipped": skipped}


def _plan(k, cur, picks_by_day, hold_ok, liquid, n, buffer, bear, bear_n):
    """k 日收盤的換股計畫：(續抱名單, 依排名的候選, 目標檔數)。"""
    cands = [int(j) for j in picks_by_day[k]]
    keep = [j for j in cur if hold_ok[k, j] and liquid[k, j]] if buffer else []
    tgt = n
    if bear is not None and bear[k]:
        if bear_n < 0:
            keep, tgt = [], 0
        else:
            tgt = bear_n
    return keep, cands, max(tgt, len(keep))


def _stats(arr):
    pr = np.asarray(arr, dtype=float)
    if not len(pr):
        return {"trades": 0}
    return {"trades": int(len(pr)), "avg": _r(pr.mean()), "median": _r(np.median(pr)),
            "win_rate": _r((pr > 0).mean() * 100), "p10": _r(np.percentile(pr, 10)), "p90": _r(np.percentile(pr, 90))}


def _nav_metrics(nav, dates):
    nav = np.asarray(nav, dtype=float)
    if len(nav) < 2:
        return None
    yrs = max((dates[-1] - dates[0]).days / 365.25, 1e-9)
    dr = nav[1:] / nav[:-1] - 1
    sharpe = dr.mean() / dr.std() * np.sqrt(252) if dr.std() > 0 else None
    return {"total": _r((nav[-1] / nav[0] - 1) * 100, 1), "cagr": _r(((nav[-1] / nav[0]) ** (1 / yrs) - 1) * 100, 1),
            "mdd": _r((nav / np.maximum.accumulate(nav) - 1).min() * 100, 1), "sharpe": _r(sharpe)}


def revenue_panel(rev_dir, index, codes):
    """月營收年增率（%）的時間面板：第 m 月營收視為第 m+1 月 11 日起才公布（法定期限 10 日），避免偷看未來。"""
    out = pd.DataFrame(np.nan, index=index, columns=codes)
    if not os.path.isdir(rev_dir):
        return out
    avail = {}
    for fn in sorted(os.listdir(rev_dir)):
        if not fn.endswith(".json") or not fn[:6].isdigit():
            continue
        y, m = int(fn[:4]), int(fn[4:6])
        with open(os.path.join(rev_dir, fn), encoding="utf-8") as fh:
            avail[pd.Timestamp(y + (m == 12), m % 12 + 1, 11)] = json.load(fh)
    ds = sorted(avail)
    for i, d in enumerate(ds):
        end = ds[i + 1] if i + 1 < len(ds) else index[-1] + pd.Timedelta(days=1)
        mask = (index >= d) & (index < end)
        if mask.any():
            out.loc[mask] = pd.Series({k: v.get("yoy") for k, v in avail[d].items()}, dtype=float).reindex(codes).values
    return out


def backtest(P, C, universe, concepts, horizons=(5, 10), rev_dir=None, variants=None):
    """用預設參數重跑每一天的推薦，分「較早期間（oos）」與「近一年（is）」兩段統計。

    (1) 單筆交易：推薦隔天開盤進場，持有 5/10 日或依出場規則；報酬已扣來回成本。
    (2) 模擬帳戶：每週最後一個交易日收盤後選股，隔日開盤等權重換股，扣實際換股成本。
    基準為同日所有日均量≥門檻個股以相同方式進出的平均（未扣成本），以及 0050 買進持有。
    基本面只套用「營收年增 > 0」（用當時已公布的月營收）；EPS 與消息面沒有歷史資料不納入。
    股票清單是目前上市櫃的公司（有倖存者偏差）。
    """
    codes = [x for x in P["c"].columns if x in universe]
    o, h, l, c, v, a = (P[k][codes] for k in ("o", "h", "l", "c", "v", "a"))
    if len(C["all"]) < 30:
        return None
    Cx = {k: df.reindex(columns=codes, fill_value=0) for k, df in C.items()}
    cidx = Cx["all"].index

    sig = ind.sun_signal(h, l, c)
    state = ind.sun_state(sig)
    since = ind.bars_since_signal(ind.sun_flip(sig, state))
    w_state, w_sig = ind.asof_period_state(h, l, c, "W")
    m_state, _ = ind.asof_period_state(h, l, c, "M")
    r = ind.rsi(c)
    ma60 = c.rolling(60).mean()
    ret3 = (c / c.shift(WIN) - 1) * 100
    avgvol20 = v.rolling(20).mean() / 1000
    base_amt = a.shift(WIN).rolling(20).mean()
    amt3 = a.rolling(WIN).sum()
    px = P["raw"][codes].reindex(cidx)
    inst3 = (Cx["all"] * px).rolling(WIN).sum() / 1e8
    t_streak = streak_panel(Cx["t"])
    trust3 = (Cx["t"] * px).rolling(WIN).sum() / 1e8
    yoy = revenue_panel(rev_dir, c.index, codes) if rev_dir else None

    groups = build_groups(universe, concepts, codes)
    gnames = list(groups)
    col = {cd: i for i, cd in enumerate(codes)}
    M = np.zeros((len(codes), len(gnames)))
    for gi, g in enumerate(gnames):
        for m in groups[g]:
            M[col[m], gi] = 1

    O, Hi, Lo, Cl = o.values, h.values, l.values, c.values
    divf = P["div"][codes].values
    n_days = len(c.index)
    wk = ind.period_keys(c.index, "W").values
    week_end = np.append(wk[1:] != wk[:-1], week_done(c.index[-1]))
    hold_ok = (w_state.values == 1) & (Cl > ma60.values)          # 續抱條件
    exit_mask = {
        "hold20": np.zeros_like(Cl, dtype=bool),
        "sunset": state.values == -1,
        "w_sunset_close": (w_sig.values == -1) & week_end[:, None],
        "trend": ~hold_ok & week_end[:, None],
    }
    split = pd.Timestamp(TUNE_START)
    maxh = max(horizons)
    # 需要 60 日均線與月線暖機
    # 選股日：每個有法人資料的交易日（含最近幾天，模擬帳戶要用到今天）；單筆統計只用之後還有 maxh 日價格的日子
    pick_days = [d for d in cidx if cidx.get_loc(d) >= WIN and c.index.get_loc(d) >= 60]
    test_days = [d for d in pick_days if c.index.get_loc(d) + maxh < n_days]
    PERIODS = ("oos", "is")
    per = lambda d: "oos" if d < split else "is"
    trades = {pp: {str(hz): [] for hz in horizons} for pp in PERIODS}
    bench = {pp: {str(hz): [] for hz in horizons} for pp in PERIODS}
    ex = {pp: {k: {"ret": [], "excess": [], "hold": [], "open": 0} for k in EXITS} for pp in PERIODS}
    picks_by_day = {}
    outflow = {pp: {hz: {"ret": [], "excess": [], "day": []} for hz in OUT_DAYS} for pp in PERIODS}
    for d in pick_days:
        i = c.index.get_loc(d)
        pp = per(d)
        x = {
            "ret3": ret3.iloc[i].values, "amt3": amt3.iloc[i].values, "base3": base_amt.iloc[i].values * WIN,
            "inst3": inst3.loc[d].values, "avgvol20": avgvol20.iloc[i].values,
            "d_sig_recent": (state.iloc[i].values == 1) & (since.iloc[i].values <= 2),
            "w_state": w_state.iloc[i].values, "m_state": m_state.iloc[i].values,
            "rsi": r.iloc[i].values, "close": c.iloc[i].values, "ma60": ma60.iloc[i].values,
            "t_streak": t_streak.loc[d].values, "trust3": trust3.loc[d].values,
        }
        if yoy is not None:
            x["rev_yoy"] = yoy.iloc[i].values
        picks = recommend_cross_section(x, M, DEFAULTS)
        picks_by_day[i] = picks
        weak = outflow_cross_section(x, M, DEFAULTS)
        for hz in OUT_DAYS:   # 資金流出清單之後的漲跌：隔日開盤算起，與同日流動股平均比較（未計成本）
            if len(weak) and i + hz < n_days:
                gross = (Cl[i + hz] / O[i + 1] - 1) * 100
                g = gross[weak][~np.isnan(gross[weak])]
                if len(g):
                    b_ = np.nanmean(gross[x["avgvol20"] >= DEFAULTS["min_vol"]])
                    outflow[pp][hz]["ret"].extend(g.tolist())
                    outflow[pp][hz]["excess"].extend((g - b_).tolist())
                    outflow[pp][hz]["day"].append(float(g.mean() - b_))
        if i + maxh >= n_days:
            continue
        entry = O[i + 1]
        valid = ~np.isnan(entry) & (avgvol20.iloc[i].values >= DEFAULTS["min_vol"])
        for hz in horizons:
            gross = (Cl[i + hz] / entry - 1) * 100
            gv = gross[valid & ~np.isnan(gross)]
            if len(gv):
                bench[pp][str(hz)].append(float(gv.mean()))
            pr = gross[picks]
            trades[pp][str(hz)].extend((pr[~np.isnan(pr)] - COST).tolist())
        bench_cache = {}

        def bench_to(k):
            if k not in bench_cache:
                br = (Cl[k] / entry - 1) * 100
                bench_cache[k] = np.nanmean(br[valid]) if valid.any() else np.nan
            return bench_cache[k]

        for j in picks:
            if np.isnan(entry[j]):
                continue
            for name, (_, max_hold) in EXITS.items():
                k_end = min(i + max_hold, n_days - 1)
                hit = np.nonzero(exit_mask[name][i + 1:k_end + 1, j])[0]
                if len(hit):
                    exit_k = i + 1 + hit[0]
                else:
                    exit_k = k_end
                    if k_end < i + max_hold:
                        ex[pp][name]["open"] += 1   # 尚未出場：以最後收盤價計算（未平倉）
                gross = (Cl[exit_k, j] / entry[j] - 1) * 100
                if np.isnan(gross):
                    continue
                ex[pp][name]["ret"].append(gross - COST)
                ex[pp][name]["excess"].append(gross - bench_to(exit_k))
                ex[pp][name]["hold"].append(exit_k - i)

    periods = {}
    for pp in PERIODS:
        ds = [d for d in test_days if per(d) == pp]
        sm = {}
        for hz in horizons:
            k = str(hz)
            sm[k] = _stats(trades[pp][k])
            if bench[pp][k]:
                sm[k]["bench_avg"] = _r(np.mean(bench[pp][k]))
        for name, (label, max_hold) in EXITS.items():
            e = ex[pp][name]
            sm[name] = _stats(e["ret"])
            sm[name].update({"label": label, "max_hold": max_hold, "open": e["open"],
                             "avg_hold": _r(np.mean(e["hold"])) if e["hold"] else None,
                             "excess": _r(np.mean(e["excess"])) if e["excess"] else None})
        periods[pp] = {"from": ds[0].strftime("%Y-%m-%d") if ds else None, "to": ds[-1].strftime("%Y-%m-%d") if ds else None,
                       "days": len(ds), "summary": sm,
                       "outflow": {str(hz): {"n": len(q["ret"]), "days": len(q["day"]), "avg": _r(np.mean(q["ret"])), "excess": _r(np.mean(q["excess"])),
                                             "down": _r((np.array(q["ret"]) < 0).mean() * 100, 1),
                                             "lag": _r((np.array(q["excess"]) < 0).mean() * 100, 1)}
                                   for hz, q in outflow[pp].items() if q["ret"]}}

    # ---------- 模擬帳戶 ----------
    reb_days = [i for i in sorted(picks_by_day) if week_end[i]]
    etf = P["c"]["0050"].values if "0050" in P["c"] else None
    liquid = (avgvol20.values >= DEFAULTS["min_vol"])
    bear = market_bear(P, c.index, ACCOUNT["bear"] or "ma200")
    bears = {m: market_bear(P, c.index, m) for m in ("ma200", "week")} if variants else {}
    if variants:   # 變體裡的 bear 可用字串指定
        variants = {k: dict(kw, bear=bears[kw["bear"]]) if isinstance(kw.get("bear"), str) else kw for k, kw in variants.items()}
    var_out = {}
    accounts = {}
    for pp in PERIODS:
        rb = [i for i in reb_days if per(c.index[i]) == pp]
        if len(rb) < 4:
            continue
        i0, i1 = rb[0], (rb[-1] if pp == "oos" else n_days - 2)
        if pp == "oos":   # 樣本外接到樣本內開始前
            nxt = [i for i in reb_days if per(c.index[i]) == "is"]
            i1 = nxt[0] if nxt else i1
        days = list(range(i0 + 1, i1 + 1))
        dates = [c.index[k] for k in days]
        out = {}
        sim = lambda **kw: _sim_account(rb, i0, days, picks_by_day, O, Hi, Lo, Cl, hold_ok, liquid, **kw)
        if variants:
            for vn, kw in variants.items():
                s_ = sim(**kw)
                m = _nav_metrics([1.0] + s_["nav"], [c.index[i0]] + dates)
                m["turnover"] = _r(np.mean(s_["turns"]) * 100, 0) if s_["turns"] else None
                m["skipped"] = s_["skipped"]
                var_out.setdefault(vn, {})[pp] = m
        acc_kw = dict(fill=ACCOUNT["fill"], bear=bear if ACCOUNT["bear"] else None, bear_n=ACCOUNT["bear_n"])
        for key, buffer in (("weekly", False), ("hold", True)):
            s_ = sim(buffer=buffer, **acc_kw)
            nav, turns, cur, entered, pending = s_["nav"], s_["turns"], s_["cur"], s_["entered"], s_["pending"]
            if key == "hold" and pp == PERIODS[-1]:
                # 目前持股（最新一天收盤計算報酬），以及下一次換股的買賣清單
                last = n_days - 1
                if pending is None and rb[-1] > i1:   # 今天剛好是週五：今天收盤選股
                    pending = _plan(rb[-1], cur, picks_by_day, hold_ok, liquid, PORT_N, True,
                                    acc_kw["bear"], acc_kw["bear_n"])
                out["holdings"] = [{
                    "code": codes[j], "entry": c.index[entered[j]].strftime("%Y-%m-%d"), "entry_px": _r(O[entered[j], j] / divf[entered[j], j]),
                    "close": _r(Cl[last, j]), "ret": _r((Cl[last, j] / O[entered[j], j] - 1) * 100),
                    "hold_ok": bool(hold_ok[last, j]),
                } for j in cur]
                out["holdings"].sort(key=lambda x: x["entry"])
                out["holdings_asof"] = c.index[last].strftime("%Y-%m-%d")
                out["last_rebalance"] = c.index[max(r_ for r_ in rb if r_ <= i1)].strftime("%Y-%m-%d")
                out["slots"] = PORT_N
                if pending is not None:
                    keep, cands, tgt = pending
                    plan = list(keep)
                    for j in cands:
                        if len(plan) < tgt and j not in plan:
                            plan.append(j)
                    out["next"] = {"date": c.index[rb[-1]].strftime("%Y-%m-%d"),
                                   "buy": [codes[j] for j in plan if j not in cur],
                                   "sell": [codes[j] for j in cur if j not in plan],
                                   "backup": [codes[j] for j in cands if j not in plan and j not in cur][:5],
                                   "target": tgt, "bear": bool(bear[rb[-1]])}
            m = _nav_metrics([1.0] + nav, [c.index[i0]] + dates)
            m["turnover"] = _r(np.mean(turns) * 100, 0) if turns else None
            m["skipped"] = s_["skipped"]
            out[key] = m
            out[key + "_nav"] = nav
        # 換股日敏感度：把每次換股往前移 0~4 個交易日，看成績是不是剛好選到週五
        end = days[-1]
        out["shift"] = []
        for off in range(5):
            rs_ = [i - off for i in rb if i <= end and i - off >= i0]
            nv = _sim_account(rs_, i0, days, picks_by_day, O, Hi, Lo, Cl, hold_ok, liquid, buffer=True, **acc_kw)["nav"]
            out["shift"].append(_nav_metrics([1.0] + nv, [c.index[i0]] + dates)["total"])
        # 基準：0050 與流動股等權（開盤到開盤）
        if etf is not None:
            e = np.array([etf[k] for k in [i0] + days], dtype=float)
            out["etf"] = _nav_metrics(e / e[0], [c.index[i0]] + dates)
            out["etf_nav"] = list(e[1:] / e[0])
        ew, eq = [], 1.0
        for k in days:
            if k + 1 < n_days:
                rr = O[k + 1] / O[k] - 1
                ok = liquid[i0] & ~np.isnan(rr)
                eq *= 1 + float(np.clip(rr[ok], -0.5, 1.0).mean()) if ok.any() else 1
            ew.append(eq)
        out["ew"] = _nav_metrics([1.0] + ew, [c.index[i0]] + dates)
        # 曲線只保留每週一點，減少檔案大小
        step = [n for n, k in enumerate(days) if week_end[k] or n == len(days) - 1]
        out["curve"] = {"dates": [dates[n].strftime("%Y-%m-%d") for n in step],
                        **{k: [_r(out[k + "_nav"][n], 4) for n in step] for k in ("weekly", "hold", "etf") if k + "_nav" in out}}
        for k in ("weekly_nav", "hold_nav", "etf_nav"):
            out.pop(k, None)
        out["from"], out["to"] = c.index[i0].strftime("%Y-%m-%d"), dates[-1].strftime("%Y-%m-%d")
        accounts[pp] = out

    return {
        "cost": COST, "tune_start": TUNE_START, "port_n": PORT_N,
        "periods": periods, "accounts": accounts, "variants": var_out,
        "account_rule": dict(ACCOUNT),
        "note": (f"使用預設參數；推薦隔日開盤進場，報酬已扣來回成本 {COST}%；基準為同日所有日均量≥門檻個股以相同方式進出的平均（未扣成本）。"
                 "模擬帳戶：每檔固定 1/10 資金（不足 10 檔的部分放現金）；開盤漲停視為買不到、依排名遞補，開盤跌停賣不掉、隔天再賣；0050 跌破 200 日均線時持股上限 5 檔。"
                 "基本面只套用營收年增>0（用當時已公布的月營收），EPS、消息面無歷史資料未納入；股票清單為目前上市櫃公司，下市股票不在其中（倖存者偏差，結果會偏樂觀）。"),
    }


def backtest_both(P, C, universe, concepts, **kw):
    """回測，另外附上「只用官方產業分類」的結果。

    config/concepts.json 的概念股族群是事後整理的，拿來回測過去等於提早知道哪些題材會紅，成績會偏高；
    官方產業分類沒有這個問題，兩者的差距就是可能的高估幅度。
    """
    bt = backtest(P, C, universe, concepts, **kw)
    if not bt:
        return bt
    of = backtest(P, C, universe, {}, **kw)
    for pp, a in bt["accounts"].items():
        a["official"] = of["accounts"][pp]["hold"]
        a["official_shift"] = of["accounts"][pp]["shift"]
        a["curve"]["official"] = of["accounts"][pp]["curve"]["hold"]
    for pp, info in bt["periods"].items():
        info["official"] = {k: of["periods"][pp]["summary"][k] for k in ("10", "trend")}
        info["official_outflow"] = of["periods"][pp]["outflow"]
    return bt


def market_bear(P, index, mode="ma200"):
    """每天收盤時大盤是否空頭（以 0050 判斷）。ma200＝收盤低於 200 日均線；week＝週級別日落。資料不足時視為多頭。"""
    if "0050" not in P["c"]:
        return np.zeros(len(index), dtype=bool)
    if mode == "week":
        h, l, c = (P[k][["0050"]] for k in ("h", "l", "c"))
        st, _ = ind.asof_period_state(h, l, c, "W")
        return (st["0050"].reindex(index) == -1).values
    s = P["c"]["0050"]
    return (s < s.rolling(200).mean()).reindex(index).fillna(False).values.astype(bool)


def market_status(P):
    """大盤趨勢：0050 相對 200 日均線、日週月日出日落，以及模擬 2 倍槓桿的近期報酬。"""
    if "0050" not in P["c"]:
        return None
    o, h, l, c = (P[k][["0050"]] for k in ("o", "h", "l", "c"))
    s = c["0050"].dropna()
    if len(s) < 210:
        return None
    ma200 = s.rolling(200).mean()
    above = (s > ma200)[ma200.notna()]
    flips = above.ne(above.shift()).iloc[1:]
    last_flip = flips[flips].index[-1] if flips.any() else above.index[0]
    tf = {"d": ind.timeframe_summary(h, l, c).get("0050")}
    for f, key in (("W", "w"), ("M", "m")):
        bars, _ = ind.resample(o, h, l, c, P["v"][["0050"]], f)
        tf[key] = ind.timeframe_summary(bars["h"], bars["l"], bars["c"]).get("0050")
    dr = s.pct_change().fillna(0)
    lev = (1 + 2 * dr - 0.01 / 252).cumprod()

    def ret(series, n):
        return _r((series.iloc[-1] / series.iloc[-1 - n] - 1) * 100, 1) if len(series) > n else None

    ytd0 = s.index[s.index.year < s.index[-1].year]
    ytd = {}
    if len(ytd0):
        b = ytd0[-1]
        ytd = {"etf": _r((s.iloc[-1] / s.loc[b] - 1) * 100, 1), "lev": _r((lev.iloc[-1] / lev.loc[b] - 1) * 100, 1)}
    # 近 2 年：0050 vs 模擬正2 vs 加 200MA 濾網的正2
    n2 = min(len(s) - 200, 500)
    seg = dr.iloc[-n2:]
    filt = above.astype(float).shift(1).reindex(seg.index).fillna(0) > 0
    lev_f = (1 + (2 * seg - 0.01 / 252) * filt).cumprod()
    lev2 = (1 + 2 * seg - 0.01 / 252).cumprod()
    etf2 = (1 + seg).cumprod()
    mdd = lambda x: _r((x / x.cummax() - 1).min() * 100, 1)
    return {
        "code": "0050", "date": s.index[-1].strftime("%Y-%m-%d"), "close": _r(s.iloc[-1]), "ma200": _r(ma200.iloc[-1]),
        "dist": _r((s.iloc[-1] / ma200.iloc[-1] - 1) * 100), "above": bool(above.iloc[-1]),
        "since": last_flip.strftime("%Y-%m-%d"), "since_days": int(len(above.loc[last_flip:])),
        "ma200_up": bool(ma200.iloc[-1] > ma200.iloc[-21]),
        "tf": tf, "ret20": {"etf": ret(s, 20), "lev": ret(lev, 20)}, "ytd": ytd,
        "study": {"from": seg.index[0].strftime("%Y-%m-%d"), "to": seg.index[-1].strftime("%Y-%m-%d"),
                  "etf": {"total": _r((etf2.iloc[-1] - 1) * 100, 1), "mdd": mdd(etf2)},
                  "lev": {"total": _r((lev2.iloc[-1] - 1) * 100, 1), "mdd": mdd(lev2)},
                  "lev_f": {"total": _r((lev_f.iloc[-1] - 1) * 100, 1), "mdd": mdd(lev_f)}},
    }


def kline_payload(P, code, date_str):
    o, h, l, c, v = (P[k][code].values for k in ("o", "h", "l", "c", "v"))
    ok = ~np.isnan(c)
    i = np.nonzero(ok)[0]
    px = [np.round(x[i], 2).tolist() for x in (o, h, l, c)]
    return [list(r) for r in zip([date_str[k] for k in i], *px, (v[i] // 1000).astype(int).tolist())]


def today():
    return date.today()
