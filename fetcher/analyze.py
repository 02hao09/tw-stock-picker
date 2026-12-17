"""把原始資料整理成面板，計算個股摘要、族群資金流向與回測。"""
from datetime import date

import numpy as np
import pandas as pd

import indicators as ind
from strategy import DEFAULTS, recommend_cross_section

WIN = 3  # 近 3 個交易日


# ---------------- 面板 ----------------
def build_price_panel(price_by_date):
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
    provisional = {"w": last_date.weekday() != 4, "m": _month_has_more_weekdays(last_date)}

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
        px = c.reindex(C["all"].index)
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
            "members": [m["code"] for m in sorted(ms, key=lambda m: -(m["ret3"] or -999))],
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
        "provisional": provisional,
        "n_stocks": len(stocks),
        "history_from": c.index[0].strftime("%Y-%m-%d"),
    }
    return {"meta": meta, "stocks": stocks, "groups": group_rows}


def _month_has_more_weekdays(d):
    nd = d + pd.Timedelta(days=1)
    while nd.month == d.month:
        if nd.weekday() < 5:
            return True
        nd += pd.Timedelta(days=1)
    return False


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
def backtest(P, C, universe, concepts, horizons=(5, 10), lookback=240):
    """用預設參數重跑每一天的補漲推薦，計算推薦後 N 日報酬。

    限制：基本面與消息面沒有歷史資料，回測時不納入；進場價以推薦當天收盤價計。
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
    w_state, _ = ind.asof_period_state(h, l, c, "W")
    r = ind.rsi(c)
    _, _, hist = ind.macd(c)
    mid, _, _, pctb = ind.boll(c)
    above_mid = (c > mid)
    crossed_mid = above_mid & (~above_mid.shift(1, fill_value=False) | ~above_mid.shift(2, fill_value=False)
                               | ~above_mid.shift(3, fill_value=False))
    ret3 = (c / c.shift(WIN) - 1) * 100
    avgvol20 = v.rolling(20).mean() / 1000
    base_amt = a.shift(WIN).rolling(20).mean()
    amt3 = a.rolling(WIN).sum()
    px = c.reindex(cidx)
    inst3 = (Cx["all"] * px).rolling(WIN).sum() / 1e8
    t_streak = streak_panel(Cx["t"])

    groups = build_groups(universe, concepts, codes)
    gnames = list(groups)
    col = {cd: i for i, cd in enumerate(codes)}
    M = np.zeros((len(codes), len(gnames)))
    for gi, g in enumerate(gnames):
        for m in groups[g]:
            M[col[m], gi] = 1

    maxh = max(horizons)
    test_days = [d for d in cidx[-lookback:] if c.index.get_loc(d) + maxh < len(c.index) and cidx.get_loc(d) >= WIN]
    picks_ret = {hz: [] for hz in horizons}
    base_ret = {hz: [] for hz in horizons}
    daily = []
    for d in test_days:
        i = c.index.get_loc(d)
        x = {
            "ret3": ret3.iloc[i].values, "amt3": amt3.iloc[i].values, "base3": base_amt.iloc[i].values * WIN,
            "inst3": inst3.loc[d].values, "avgvol20": avgvol20.iloc[i].values,
            "w_state": w_state.iloc[i].values,
            "rsi": r.iloc[i].values, "hist": hist.iloc[i].values, "hist_prev": hist.iloc[i - 1].values,
            "pctb": pctb.iloc[i].values, "crossed_mid": crossed_mid.iloc[i].values,
            "t_streak": t_streak.loc[d].values,
        }
        # 日出要「最近 3 根內出現，且目前仍為多方」（狀態為多方代表最後一個訊號是日出）
        x["d_sig_recent"] = (state.iloc[i].values == 1) & (since.iloc[i].values <= 2)
        picks = recommend_cross_section(x, M, DEFAULTS)
        fwd = {hz: (c.iloc[i + hz].values / c.iloc[i].values - 1) * 100 for hz in horizons}
        valid = ~np.isnan(c.iloc[i].values) & (avgvol20.iloc[i].values >= DEFAULTS["min_vol"])
        row = {"date": d.strftime("%Y-%m-%d"), "n": int(len(picks))}
        for hz in horizons:
            fr = fwd[hz]
            fv = fr[valid]
            fv = fv[~np.isnan(fv)]
            b = float(fv.mean()) if len(fv) else float("nan")
            if len(fv):
                base_ret[hz].append(b)
            if len(picks):
                pr = fr[picks]
                pr = pr[~np.isnan(pr)]
                picks_ret[hz].extend(pr.tolist())
                row[f"r{hz}"] = round(float(np.mean(pr)), 2) if len(pr) else None
            row[f"b{hz}"] = _r(b)
        daily.append(row)

    summary = {}
    for hz in horizons:
        pr = np.array(picks_ret[hz])
        summary[str(hz)] = {
            "trades": int(len(pr)),
            "avg": _r(pr.mean()) if len(pr) else None,
            "median": _r(np.median(pr)) if len(pr) else None,
            "win_rate": _r((pr > 0).mean() * 100) if len(pr) else None,
            "bench_avg": _r(np.mean(base_ret[hz])) if base_ret[hz] else None,
        }
    return {
        "from": test_days[0].strftime("%Y-%m-%d") if test_days else None,
        "to": test_days[-1].strftime("%Y-%m-%d") if test_days else None,
        "days": len(test_days),
        "summary": summary,
        "daily": daily,
        "note": "使用預設參數；基本面、消息面無歷史資料未納入；以推薦當日收盤價進場、不含交易成本。基準為同日所有日均量≥門檻個股的平均報酬。",
    }


def kline_payload(P, code, date_str):
    o, h, l, c, v = (P[k][code].values for k in ("o", "h", "l", "c", "v"))
    ok = ~np.isnan(c)
    return [[date_str[i], round(o[i], 2), round(h[i], 2), round(l[i], 2), round(c[i], 2), int(v[i] // 1000)]
            for i in np.nonzero(ok)[0]]


def today():
    return date.today()
