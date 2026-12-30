"""把原始資料整理成面板，計算個股摘要、族群資金流向與回測。"""
import json
import os
from datetime import date

import numpy as np
import pandas as pd

import indicators as ind
from fundamentals import rev_hi
from holidays import biweek_next, biweek_on, month_check, month_done, next_sessions, week_done, week_last
from strategy import DEFAULTS, outflow_cross_section, recommend_cross_section

WIN = 3  # 近 3 個交易日
FULL = 10   # 選股會用到的欄位保留的小數位數：網頁和實盤用輸出的數字判斷，先四捨五入會和回測不同（顯示時才取整）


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
    # traded：當天真的有成交（模擬買賣只能用這些日子）；quoted：當天在行情表上；gone：從第幾天起視為下市
    quoted = np.zeros((len(dates), len(codes)), dtype=bool)
    for di, d in enumerate(dates):
        quoted[di, [cidx[x] for x in price_by_date[d]]] = True
    P["traded"] = ~no_trade & (P["v"] > 0)
    P["quoted"] = pd.DataFrame(quoted, index=idx, columns=codes)
    P["gone"] = pd.Series(len(dates) - quoted[::-1].argmax(0) + GONE_DAYS, index=codes)
    return adjust_corporate_actions(P, exdiv, ~no_trade)


GONE_DAYS = 20   # 連續這麼多個交易日不在行情表上才視為下市；減資、合併的暫停交易通常比這短，之後會恢復
BIG_GAP = 0.3   # 開盤跳空超過 ±30%、官方公告又查不到時，視為漏掉的分割或減資（一般股票單日漲跌停 ±10%）


def adjust_corporate_actions(P, exdiv=None, traded=None):
    """把除權息、股票分割、減資等造成的價格斷層往前還原，避免回測與日出日落出現假訊號。

    除權息、減資、面額變更：用交易所公布的參考價比例（exdiv.load()），還原後的報酬等於股利再投入。
    基準日遇到颱風停市或該股暫停交易時，價格在下一個實際交易日才反映，所以還原也放在那一天。
    官方清單沒有的：開盤價相對前收盤跳空超過 ±30%，且已上市滿 5 個交易日（新上市前 5 日無漲跌幅限制）時，
    以「當日開盤 ÷ 前日收盤」作為調整比例，套用到之前所有 K 棒（成交量反向調整）。
    P["div"] 是只含除權息的還原係數，還原價 ÷ div ＝ 當時實際看到的價格（分割除外）。
    """
    c, o = P["c"], P["o"]
    gap = o / c.shift(1)
    listed_days = c.notna().cumsum()
    event = ((gap - 1).abs() > BIG_GAP) & (listed_days > 5)
    has_prev = c.shift(1).notna()
    traded = (P["v"] > 0) if traded is None else traded

    def place(table):
        out, col, t = np.ones(c.shape), {x: j for j, x in enumerate(c.columns)}, traded.values
        for d, m in (table or {}).items():
            d = pd.Timestamp(d)
            if d < c.index[0]:
                continue
            i = int(c.index.searchsorted(d))
            for code, ratio in m.items():
                j = col.get(code)
                nxt = np.nonzero(t[i:, j])[0] if j is not None else ()
                if len(nxt):   # 還沒恢復交易的先不調整
                    out[i + nxt[0], j] *= ratio
        return pd.DataFrame(out, index=c.index, columns=c.columns).where(has_prev, 1.0)

    exdiv = exdiv or {}
    div, corp = place(exdiv.get("div")), place(exdiv.get("corp"))
    event &= (div == 1) & (corp == 1)   # 有交易所公布的資料就以它為準
    split = gap.where(event, 1.0).fillna(1.0) * corp
    back = lambda r: r.iloc[::-1].cumprod().iloc[::-1].shift(-1).fillna(1.0)
    P["div"] = back(div)
    P["raw"] = c   # 未還原的收盤價：法人買賣超是原始股數，換算金額要用當時的價格
    # 某日的調整係數 = 之後所有事件比例的乘積
    factor = back(split) * P["div"]
    for k in ("o", "h", "l", "c"):
        P[k] = P[k] * factor
    P["vadj"] = back(split.where((div - 1).abs() <= 0.11, div))   # 大比例配股也要調整成交量
    P["v"] = P["v"] / P["vadj"]   # 換算成現在的股數；要當時的股數時再乘回 vadj（見 avg_lots）
    P["adj_events"] = int(event.values.sum() + (corp != 1).values.sum())
    P["guess"] = [(c.index[i].strftime("%Y-%m-%d"), c.columns[j]) for i, j in zip(*np.nonzero(event.values))]   # 官方沒有、靠跳空推估的
    P["div_events"] = int((div != 1).values.sum())
    return P


def avg_lots(P):
    """20 日均量（張），用當天的股數計算。P["v"] 已換算成現在的股數，直接拿來比門檻，等於提早知道之後會分割或減資。"""
    return P["v"].rolling(20).mean() * P["vadj"] / 1000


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
        if s and s["industry"]:   # 下市股票可能查不到產業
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
    ret3 = ((c.iloc[-1] / c.iloc[-1 - WIN] - 1) * 100).where(P["quoted"][codes].iloc[-1])   # 不在今天行情表上的，不算進族群也不推薦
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
            "close": _r(close[code]), "chg": _r(chg1[code]), "ret3": _r(ret3[code], FULL), "ret5": _r(ret5[code]),
            "ret20": _r(ret20[code]), "vol": _r(vol_lots[code], 0), "avgvol20": _r(avgvol20[code], FULL),
            "amt3": _r(amt3[code], FULL), "vol_ratio": _r(vol_ratio[code]),
            "ma20": _r(ma20[code]), "ma60": _r(ma60[code], FULL),
            "ma20_up": None if pd.isna(ma20_prev[code]) else bool(ma20[code] > ma20_prev[code]),
            "ma60_up": None if pd.isna(ma60_prev[code]) else bool(ma60[code] > ma60_prev[code]),
            "tf": {k: tf[k].get(code) for k in ("d", "w", "m")},
        }
        if chip_ok:
            rec.update({
                "f3": _r(chip_lots["f"][code], 0), "t3": _r(chip_lots["t"][code], 0), "d3": _r(chip_lots["d"][code], 0),
                "i3": _r(chip_lots["all"][code], 0),
                "f3_amt": _r(chip_amt["f"][code]), "t3_amt": _r(chip_amt["t"][code], FULL),
                "d3_amt": _r(chip_amt["d"][code]), "i3_amt": _r(chip_amt["all"][code], FULL),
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
            "ret3": _r(float(np.mean(r3)), FULL), "ret3_med": _r(float(np.median(r3))),
            "up_ratio": _r(sum(1 for x in r3 if x > 0) / len(ms), FULL),
            "amt3": _r(amt), "vol_ratio": _r(amt / base, FULL) if base else None,
            "members": [m["code"] for m in sorted(ms, key=lambda m: -m["ret3"])],
        }
        if chip_ok:
            for k in ("f3_amt", "t3_amt", "d3_amt", "i3_amt"):
                row[k] = _r(sum(m.get(k) or 0 for m in ms), FULL)
            row["trust_buyers"] = sum(1 for m in ms if (m.get("t_streak") or 0) >= 2)
        group_rows.append(row)

    meta = {
        "date": last_date.strftime("%Y-%m-%d"),
        "chip_date": C["all"].index[-1].strftime("%Y-%m-%d") if len(C["all"]) else None,
        "chip_ok": bool(chip_ok),
        "provisional": provisional, "week_last": week_last(last_date).strftime("%Y-%m-%d"), "sessions": next_sessions(last_date),
        "biweek": {"on": biweek_on(last_date), "next": biweek_next(last_date).strftime("%Y-%m-%d")},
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
    "trend": ("續抱：每週五檢查，跌破季線才出場", 120),
}
PORT_N = 10   # 模擬帳戶持股檔數
MIN_SLOT = 0.05   # 剩餘現金不到一檔份額的 5% 就不買（同 assets/app.js 的 holdPlan）
LIMIT = 0.095  # 漲跌停判斷門檻（台股 ±10%，留一點 tick 誤差）
# 模擬帳戶預設設定（2026-12 驗證：0050 跌破 200 日線時持股上限 5 檔，樣本外最大回撤 -28%→-17%、報酬 +60%→+66%；
# 樣本內報酬 +120%→+115%、回撤不變。空頭時不買新股或全部出清在樣本外更好，但樣本內傷害大，故取折衷）
ACCOUNT = {"fill": "open", "bear": "ma200", "bear_n": 5}


def hold_ok(close, ma60):
    """網頁推薦的續抱條件：收盤站上季線（每週最後交易日檢查）。必須與 assets/app.js 的 holdOk 一致。

    2026-12-27 起拿掉「週級別多方」：買賣量從每年約 22 倍本金降到約 10 倍，2019～2024/3 與之後兩段的報酬都提高。
    突破策略（breakout.py）的出場規則已凍結，不使用這個函式。
    """
    with np.errstate(invalid="ignore"):
        return close > ma60


def _sim_account(rb, i0, days, picks_by_day, O, H, L, Cl, hold_ok, liquid, *, n=PORT_N, buffer=True,
                 bear=None, bear_n=None, fill=None, slip=0.0, traded=None, gone=None):
    """模擬帳戶：rb 日收盤選股，隔日開盤成交。資金算法和網頁「我的持股」的換股清單相同：
    買進時投入總資產的 1/n（現金不夠就用剩下的），之後放著不調整，漲多的部位會自然變大。
    （2026-12-28 以前是每天免費調回每檔 1/n，和實際操作不同。）

    buffer：續抱（持股仍符合 hold_ok 就不賣）；False＝每週全部換新。
    bear / bear_n：bear[k] 為 True（大盤空頭）時，持股上限改為 bear_n 檔（仍符合續抱的不會被迫賣出）；
                   bear_n=-1 表示空頭時全部出清。
    fill："open"＝開盤就漲停視為買不到（跌停開盤賣不掉，隔天再賣）；"locked"＝只有一字漲跌停才算；None＝不考慮。
          買不到時依推薦排名往下遞補。
    slip：每次買、賣各多付的滑價比例（0.003＝0.3%）。
    traded：每天每檔是否真的有成交；沒成交的日子不能買賣（要賣的隔天再賣、要買的往下遞補）。
    gone：每檔從第幾天起視為下市；還持有的話，以最後成交價換回現金（合併換股、現金收購的對價通常和最後成交價接近）。
    """
    n_days, rbset = len(Cl), set(rb)
    buy_fee, sell_fee = 0.001425 + slip, 0.004425 + slip
    cash, pos, entered, nav, turns = 1.0, {}, {}, [], []   # pos：每檔目前的市值
    pending, stuck, skipped = None, set(), 0

    def blocked(k, j, up):
        if traded is not None and not traded[k, j]:
            return True
        if fill is None:
            return False
        if np.isnan(O[k, j]):
            return True
        if up:   # 一字漲停＝最低價也在漲停價
            return (O[k, j] if fill == "open" else L[k, j]) >= Cl[k - 1, j] * (1 + LIMIT)
        return (O[k, j] if fill == "open" else H[k, j]) <= Cl[k - 1, j] * (1 - LIMIT)

    for k in [i0] + days:
        if k > i0:
            for j in [j for j in pos if gone is not None and gone[j] <= k]:
                cash += pos.pop(j) * (1 - sell_fee)
                del entered[j]
                stuck.discard(j)
                if pending is not None and j in pending[0]:
                    pending[0].remove(j)
            target = None
            if pending is not None:
                keep, cands, tgt = pending
                target = list(keep)
                for j in cands:
                    if len(target) >= tgt:
                        break
                    if j in target:
                        continue
                    if j not in pos and blocked(k, j, True):
                        skipped += 1
                        continue
                    target.append(j)
            elif stuck:
                target = [j for j in pos if j not in stuck]
            if target is not None:
                total, moved = cash + sum(pos.values()), 0.0
                sells = [j for j in pos if j not in target]
                stuck = {j for j in sells if blocked(k, j, False)}
                for j in sells:
                    if j not in stuck:
                        moved += pos[j]
                        cash += pos.pop(j) * (1 - sell_fee)
                        del entered[j]
                slot = (cash + sum(pos.values())) / n
                for j in target:
                    amt = min(slot, cash)
                    if j in pos or amt < slot * MIN_SLOT:
                        continue
                    cash -= amt
                    pos[j], entered[j] = amt / (1 + buy_fee), k
                    moved += amt
                if pending is not None:
                    turns.append(moved / total / 2)
                elif turns:   # 跌停延後賣出的，算進上一次換股
                    turns[-1] += moved / total / 2
                pending = None
            if k + 1 < n_days:
                for j in pos:
                    r = O[k + 1, j] / O[k, j] - 1
                    pos[j] *= 1 + (min(max(r, -0.5), 1.0) if r == r else 0.0)
            nav.append(cash + sum(pos.values()))
        if k in rbset:
            pending = _plan(k, list(pos), picks_by_day, hold_ok, liquid, n, buffer, bear, bear_n)
    return {"nav": nav, "turns": turns, "cur": list(pos), "pos": pos, "cash": cash, "entered": entered, "pending": pending, "skipped": skipped}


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


def rev_hi_panel(rev_dir, index, codes):
    """最新月營收是近 12 個月最高的幾 %（時間面板）；公布時間的假設同 revenue_panel。"""
    out = pd.DataFrame(np.nan, index=index, columns=codes)
    if not os.path.isdir(rev_dir):
        return out
    data = {}
    for fn in os.listdir(rev_dir):
        if fn.endswith(".json") and fn[:6].isdigit():
            with open(os.path.join(rev_dir, fn), encoding="utf-8") as fh:
                data[int(fn[:4]) * 12 + int(fn[4:6]) - 1] = json.load(fh)
    months = sorted(data)
    for i, m in enumerate(months):
        start = pd.Timestamp((m + 1) // 12, (m + 1) % 12 + 1, 11)
        end = pd.Timestamp((months[i + 1] + 1) // 12, (months[i + 1] + 1) % 12 + 1, 11) if i + 1 < len(months) else index[-1] + pd.Timedelta(days=1)
        mask = (index >= start) & (index < end)
        if mask.any():
            win = [data.get(k, {}) for k in range(m - 11, m + 1)]
            out.loc[mask] = np.array([rev_hi([(w.get(c) or {}).get("rev") for w in win]) for c in codes], dtype=float)
    return out


def _signals(P, C, universe, rev_dir):
    """回測要用的每日指標（日 × 股票 的陣列）。和族群分類無關，兩份回測共用一次計算。"""
    codes = [x for x in P["c"].columns if x in universe]
    h, l, c, a = (P[k][codes] for k in ("h", "l", "c", "a"))
    Cx = {k: C[k].reindex(columns=codes, fill_value=0) for k in ("t", "all")}
    px = P["raw"][codes].reindex(Cx["all"].index)
    sig = ind.sun_signal(h, l, c)
    state = ind.sun_state(sig)
    since = ind.bars_since_signal(ind.sun_flip(sig, state))
    w_state, w_sig = ind.asof_period_state(h, l, c, "W")
    m_state, _ = ind.asof_period_state(h, l, c, "M")
    daily = {   # 以價格日期為列
        "ret3": ((c / c.shift(WIN) - 1) * 100).where(P["quoted"][codes]),   # 下市或暫停交易時價格只是沿用，不能算進族群的漲幅
        "amt3": a.rolling(WIN).sum(), "base3": a.shift(WIN).rolling(20).mean() * WIN,
        "avgvol20": avg_lots(P)[codes], "d_sig_recent": (state == 1) & (since <= 2),
        "w_state": w_state, "m_state": m_state, "rsi": ind.rsi(c), "close": c, "ma60": c.rolling(60).mean(),
    }
    if rev_dir:
        daily["rev_yoy"] = revenue_panel(rev_dir, c.index, codes)
        daily["rev_hi"] = rev_hi_panel(rev_dir, c.index, codes)
    chip = {    # 以法人資料日期為列
        "inst3": (Cx["all"] * px).rolling(WIN).sum() / 1e8, "trust3": (Cx["t"] * px).rolling(WIN).sum() / 1e8,
        "t_streak": streak_panel(Cx["t"]),
    }
    return {"daily": {k: x.values for k, x in daily.items()}, "chip": {k: x.values for k, x in chip.items()},
            "state": state.values, "w_sig": w_sig.values}


def backtest(P, C, universe, concepts, horizons=(5, 10), rev_dir=None, variants=None, detail=None, signals=None):
    """用預設參數重跑每一天的推薦，分「較早期間（oos）」與「近一年（is）」兩段統計。

    (1) 單筆交易：推薦隔天開盤進場，持有 5/10 日或依出場規則；報酬已扣來回成本。
    (2) 模擬帳戶：每週最後一個交易日收盤後選股，隔日開盤等權重換股，扣實際換股成本。
    基準為同日所有日均量≥門檻個股以相同方式進出的平均（未扣成本），以及 0050 買進持有。
    基本面只套用營收年增 > 0 與營收接近一年新高（用當時已公布的月營收）；EPS 與消息面沒有歷史資料不納入。
    股票清單是目前上市櫃的公司（有倖存者偏差）。
    detail：傳入空 dict 時只算每日名單與續抱條件並存進去，不做統計（longtest.py 用）。
    """
    codes = [x for x in P["c"].columns if x in universe]
    o, h, l, c = (P[k][codes] for k in ("o", "h", "l", "c"))
    if len(C["all"]) < 30:
        return None
    cidx = C["all"].index
    S = signals or _signals(P, C, universe, rev_dir)
    avgvol20 = S["daily"]["avgvol20"]

    groups = build_groups(universe, concepts, codes)
    gnames = list(groups)
    col = {cd: i for i, cd in enumerate(codes)}
    M = np.zeros((len(codes), len(gnames)))
    for gi, g in enumerate(gnames):
        for m in groups[g]:
            M[col[m], gi] = 1

    O, Hi, Lo, Cl = o.values, h.values, l.values, c.values
    divf = P["div"][codes].values
    traded, gone = P["traded"][codes].values, P["gone"][codes].values
    n_days = len(c.index)
    wk = ind.period_keys(c.index, "W").values
    week_end = np.append(wk[1:] != wk[:-1], week_done(c.index[-1]))
    hold = hold_ok(Cl, S["daily"]["ma60"])
    exit_mask = {
        "hold20": np.zeros_like(Cl, dtype=bool),
        "sunset": S["state"] == -1,
        "w_sunset_close": (S["w_sig"] == -1) & week_end[:, None],
        "trend": ~hold & week_end[:, None],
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
    weak_by_day = {}
    for d in pick_days:
        i = c.index.get_loc(d)
        pp = per(d)
        ci = cidx.get_loc(d)
        x = {**{k: a[i] for k, a in S["daily"].items()}, **{k: a[ci] for k, a in S["chip"].items()}}
        picks = recommend_cross_section(x, M, DEFAULTS)
        picks_by_day[i] = picks
        if detail is not None:
            weak_by_day[i] = outflow_cross_section(x, M, DEFAULTS)
            continue
        if i + maxh >= n_days:
            continue
        entry = O[i + 1]
        valid = traded[i + 1] & (avgvol20[i] >= DEFAULTS["min_vol"])
        for hz in horizons:
            gross = (Cl[i + hz] / entry - 1) * 100
            gv = gross[valid & ~np.isnan(gross)]
            if len(gv):
                bench[pp][str(hz)].append(float(gv.mean()))
            pr = gross[[j for j in picks if traded[i + 1, j]]]
            trades[pp][str(hz)].extend((pr[~np.isnan(pr)] - COST).tolist())
        bench_cache = {}

        def bench_to(k):
            if k not in bench_cache:
                br = (Cl[k] / entry - 1) * 100
                bench_cache[k] = np.nanmean(br[valid]) if valid.any() else np.nan
            return bench_cache[k]

        for j in picks:
            if not traded[i + 1, j]:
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

    if detail is not None:
        detail.update(codes=codes, O=O, H=Hi, L=Lo, Cl=Cl, hold=hold, week_end=week_end, rec=picks_by_day, weak=weak_by_day,
                      liquid=avgvol20 >= DEFAULTS["min_vol"], traded_on=traded, gone=gone)
        return None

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
                       "days": len(ds), "summary": sm}

    # ---------- 模擬帳戶 ----------
    reb_days = [i for i in sorted(picks_by_day) if week_end[i]]
    etf = P["c"]["0050"].values if "0050" in P["c"] else None
    liquid = (avgvol20 >= DEFAULTS["min_vol"])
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
        sim = lambda **kw: _sim_account(rb, i0, days, picks_by_day, O, Hi, Lo, Cl, hold, liquid, traded=traded, gone=gone, **kw)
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
                    pending = _plan(rb[-1], cur, picks_by_day, hold, liquid, PORT_N, True,
                                    acc_kw["bear"], acc_kw["bear_n"])
                out["holdings"] = [{
                    "code": codes[j], "entry": c.index[entered[j]].strftime("%Y-%m-%d"), "entry_px": _r(O[entered[j], j] / divf[entered[j], j]),
                    "close": _r(Cl[last, j]), "ret": _r((Cl[last, j] / O[entered[j], j] - 1) * 100),
                    "hold_ok": bool(hold[last, j]),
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
        # 基準：0050 與流動股等權（開盤到開盤）
        if etf is not None:
            e = np.array([etf[k] for k in [i0] + days], dtype=float)
            out["etf"] = _nav_metrics(e / e[0], [c.index[i0]] + dates)
        ew, eq = [], 1.0
        for k in days:
            if k + 1 < n_days:
                rr = O[k + 1] / O[k] - 1
                ok = liquid[i0] & ~np.isnan(rr)
                eq *= 1 + float(np.clip(rr[ok], -0.5, 1.0).mean()) if ok.any() else 1
            ew.append(eq)
        out["ew"] = _nav_metrics([1.0] + ew, [c.index[i0]] + dates)
        out["from"], out["to"] = c.index[i0].strftime("%Y-%m-%d"), dates[-1].strftime("%Y-%m-%d")
        accounts[pp] = out

    return {
        "cost": COST, "tune_start": TUNE_START, "port_n": PORT_N,
        "periods": periods, "accounts": accounts, "variants": var_out,
        "account_rule": dict(ACCOUNT),
        "note": (f"使用預設參數；推薦隔日開盤進場，報酬已扣來回成本 {COST}%；基準為同日所有日均量≥門檻個股以相同方式進出的平均（未扣成本）。"
                 "模擬帳戶：買進時每檔投入總資金的 1/10，之後放著不調整（不足 10 檔的部分放現金）；開盤漲停或當天沒有成交視為買不到、依排名遞補，開盤跌停或沒有成交賣不掉、隔天再賣；0050 跌破 200 日均線時持股上限 5 檔。"
                 "基本面只套用營收年增>0 與營收接近一年新高（用當時已公布的月營收），EPS、消息面無歷史資料未納入；股票清單為目前上市櫃公司，下市股票不在其中（倖存者偏差，結果會偏樂觀）。"),
    }


def backtest_both(P, C, universe, concepts, **kw):
    """回測，另外附上「只用官方產業分類」的結果。

    config/concepts.json 的概念股族群是事後整理的，拿來回測過去等於提早知道哪些題材會紅，成績會偏高；
    官方產業分類沒有這個問題，兩者的差距就是可能的高估幅度。
    """
    kw["signals"] = _signals(P, C, universe, kw.get("rev_dir"))
    bt = backtest(P, C, universe, concepts, **kw)
    if not bt:
        return bt
    of = backtest(P, C, universe, {}, **kw)
    for pp, a in bt["accounts"].items():
        a["official"] = of["accounts"][pp]["hold"]
    for pp, info in bt["periods"].items():
        info["official"] = {k: of["periods"][pp]["summary"][k] for k in ("10", "trend")}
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


def market_status(P, lev=None):
    """大盤趨勢：0050 相對 200 日均線、日週月日出日落、正2 的近期報酬，以及每月檢查一次的結果。

    lev：正2 還原分割後的實際收盤價（lev.load()）；缺資料的欄位是 None，不用公式估。"""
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
    lv = (pd.Series(dtype=float) if lev is None else lev).reindex(s.index)
    have = lv.dropna()
    # 每月最後一個交易日收盤檢查一次；這個月還沒結束時，看上個月的結果
    done = month_done(s.index[-1])
    ends = s.index[-1:] if done else s.index[s.index.to_period("M") < s.index[-1].to_period("M")][-1:]

    def ret(series, n):
        return _r((series.iloc[-1] / series.iloc[-1 - n] - 1) * 100, 1) if len(series) > n else None

    ytd0 = s.index[s.index.year < s.index[-1].year]
    ytd = {}
    if len(ytd0):
        b = ytd0[-1]
        ytd = {"etf": _r((s.iloc[-1] / s.loc[b] - 1) * 100, 1), "lev": _r((lv.iloc[-1] / lv.loc[b] - 1) * 100, 1)}
    return {
        "code": "0050", "date": s.index[-1].strftime("%Y-%m-%d"), "close": _r(s.iloc[-1]), "ma200": _r(ma200.iloc[-1]),
        "dist": _r((s.iloc[-1] / ma200.iloc[-1] - 1) * 100), "above": bool(above.iloc[-1]),
        "since": last_flip.strftime("%Y-%m-%d"), "since_days": int(len(above.loc[last_flip:])),
        "ma200_up": bool(ma200.iloc[-1] > ma200.iloc[-21]),
        "tf": tf, "ret20": {"etf": ret(s, 20), "lev": ret(lv, 20)}, "ytd": ytd,
        "lev": {"date": have.index[-1].strftime("%Y-%m-%d"), "close": _r(have.iloc[-1])} if len(have) else None,
        "month": {"date": ends[0].strftime("%Y-%m-%d"), "above": bool(s[ends[0]] > ma200[ends[0]]), "done": done, "next": month_check(s.index[-1]).strftime("%Y-%m-%d")},
    }


def kline_payload(P, code, date_str):
    o, h, l, c, v = (P[k][code].values for k in ("o", "h", "l", "c", "v"))
    ok = ~np.isnan(c)
    i = np.nonzero(ok)[0]
    px = [np.round(x[i], 2).tolist() for x in (o, h, l, c)]
    return [list(r) for r in zip([date_str[k] for k in i], *px, (v[i] // 1000).astype(int).tolist())]


def today():
    return date.today()
