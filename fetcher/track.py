"""實盤追蹤：把每次更新當下的推薦名單寫進 track/picks.jsonl，之後只追加、不修改，再用實際股價計算成績。

這是唯一「規則真的沒看過」的資料。原則：
  - 同一個資料日只記第一次（之後重跑、改規則都不會覆蓋）
  - 必須在下一個交易日 09:00 開盤前記錄才算數，事後補跑的不採用
  - 該週最後交易日沒有有效記錄時，那週不買新股（續抱與出場規則照常執行）
  - 帳戶規則（檔數、大盤濾網、成本）在第一行凍結，之後改程式設定也不影響這裡的計算
突破策略（breakout.py）另外計算：它的規則已凍結、不看人工挑選的族群，可以事後用每日資料補算。
推薦名單用的是網頁的預設條件（含 EPS、新聞、營收連增），live_picks 必須與 assets/app.js 的 recommend 一致。
"""
import hashlib
import inspect
import json
import os
from datetime import datetime

import numpy as np
import pandas as pd

import analyze
import breakout
import indicators as ind
from common import CONFIG_DIR, RAW_DIR, ROOT, ensure_dir, log
from holidays import biweek_on, week_done
from strategy import DEFAULTS, TRUST_BONUS, rank_picks

DATA_VERSION = "full1"   # 計算指標用的資料處理方式有變時更新（exdiv1：K 線還原除權息；full1：用未四捨五入的數字判斷）
PATH = os.path.join(ROOT, "track", "picks.jsonl")


def live_picks(result, p=DEFAULTS):
    """網頁預設條件下的推薦名單 [(代號, 分數)]，規則同 assets/app.js 的 computeHeat / recommend。"""
    G = result["groups"]
    f = lambda k, na=np.nan: np.array([g.get(k) if g.get(k) is not None else na for g in G], dtype=float)
    ws = p["w_inst"] + p["w_ret"] + p["w_vol"] + p["w_up"]

    def rank(x):   # 與 JS 的穩定排序一致
        x = np.where(np.isnan(x), -np.inf, x)
        out = np.empty(len(x))
        out[np.argsort(x, kind="stable")] = np.arange(len(x))
        return out / max(len(x) - 1, 1) * 100

    heat = (rank(f("i3_amt", 0)) * p["w_inst"] + rank(f("ret3")) * p["w_ret"]
            + rank(f("vol_ratio")) * p["w_vol"] + rank(f("up_ratio")) * p["w_up"]) / ws
    top = {G[i]["id"]: (heat[i], G[i]["ret3"]) for i in np.argsort(-heat, kind="stable")[: p["top_groups"]]}
    out = []
    for s in result["stocks"]:
        mine = [top[g] for g in s["groups"] if g in top]
        if not mine or s["ret3"] is None:
            continue
        lead_heat, lead_ret = max(mine, key=lambda x: x[0])
        d, w, m = (s["tf"].get(k) or {} for k in ("d", "w", "m"))
        t_sun = d.get("state") == 1 and d.get("since") is not None and d["since"] <= 2
        t_week = w.get("state") == 1
        inst = (s.get("i3_amt") or 0) > 0
        if not (s["ret3"] <= lead_ret - p["lag_gap"] and (s["avgvol20"] or 0) >= p["min_vol"] and (t_sun or t_week) and inst
                and m.get("state") == 1 and s["ma60"] is not None and s["close"] > s["ma60"]
                and (s.get("rev_yoy") or 0) > 0 and (s.get("eps") or 0) > 0
                and (p["rev_hi"] <= 0 or (s.get("rev_hi") or 0) >= p["rev_hi"])):
            continue
        score = (t_sun * 10 + t_week * 10 + 8 + (1 <= (s.get("t_streak") or 0) <= 3) * 8 + lead_heat * 0.1
                 + ((s.get("news_score") or 0) > 0) * 5 + ((s.get("rev_yoy_streak") or 0) >= 3) * 5
                 + ((s.get("t3_amt") or 0) > 0) * TRUST_BONUS)
        out.append((s["code"], float(score), s.get("rev_hi") or 0, s["i3_amt"] / s["amt3"] if s["amt3"] else 0))
    if not out:
        return []
    order = rank_picks(*(np.array([x[i] for x in out], dtype=float) for i in (1, 2, 3)))
    return [out[i][:2] for i in order[: p["top_n"]]]


def rule_id():
    """選股規則指紋：規則、參數或自訂族群有變動時會改變，用來標示「規則變更」。"""
    with open(os.path.join(CONFIG_DIR, "concepts.json"), encoding="utf-8") as fh:
        concepts = json.load(fh)
    src = json.dumps([DEFAULTS, TRUST_BONUS, concepts, DATA_VERSION], sort_keys=True, ensure_ascii=False) + inspect.getsource(live_picks) + inspect.getsource(rank_picks)
    return hashlib.sha1(src.encode()).hexdigest()[:8]


def _read(path):
    if not os.path.exists(path):
        return None, []
    with open(path, encoding="utf-8") as fh:
        rows = [json.loads(x) for x in fh if x.strip()]
    return rows[0], rows[1:]


def record(result, path=PATH, now=None):
    """把今天的推薦追加到檔案（同一資料日只記一次；法人資料未到齊不記）。"""
    now = now or datetime.now()
    head, snaps = _read(path)
    meta = result["meta"]
    if not meta["chip_ok"] or any(s["date"] == meta["date"] for s in snaps):
        return False
    lines = []
    if head is None:
        lines.append({"started": meta["date"], "account": {"port_n": analyze.PORT_N, **analyze.ACCOUNT}})
    # 名單記下後就不能改，基本面缺太多時（來源暫時掛掉）寧可先不記，等重跑
    liquid = [s for s in result["stocks"] if (s["avgvol20"] or 0) >= DEFAULTS["min_vol"]]
    for k, name in (("eps", "EPS"), ("rev_yoy", "月營收"), ("rev_hi", "近一年營收")):
        have = sum(s.get(k) is not None for s in liquid)
        if have < 0.9 * len(liquid):
            log(f"⚠ 實盤追蹤：{name}只抓到 {have}/{len(liquid)} 檔，這次先不記錄名單。請稍後再執行一次 update.bat")
            return False
    close = {s["code"]: s["close"] for s in result["stocks"]}
    # 對照組：只用官方產業分類，族群不受 concepts.json 的人工挑選影響
    official = {**result, "groups": [g for g in result["groups"] if g["type"] == "產業"]}
    as_rows = lambda ps: [[c, round(sc, 1), close[c]] for c, sc in ps]
    lines.append({"date": meta["date"], "at": now.strftime("%Y-%m-%d %H:%M"), "rule": rule_id(),
                  "picks": as_rows(live_picks(result)), "official": as_rows(live_picks(official))})
    ensure_dir(os.path.dirname(path))
    with open(path, "a", encoding="utf-8", newline="\n") as fh:
        for x in lines:
            fh.write(json.dumps(x, ensure_ascii=False, separators=(",", ":")) + "\n")
    return True


def evaluate(P, path=PATH, now=None, key="picks", every=1):
    """用凍結的名單與實際股價重播帳戶。每週最後交易日收盤決定、下個交易日開盤成交；最新一天以收盤價計算市值。

    key：picks＝網頁推薦（含概念股族群）；official＝只用官方產業分類的對照組。
    every=2：每兩週換股，只在換股週（holidays.biweek_on）決定買賣，中間那週完全不動。"""
    head, snaps = _read(path)
    if head is None:
        return None
    acc = head["account"]
    n = acc["port_n"]
    c = P["c"]
    idx, codes = c.index, list(c.columns)
    Cl = c.values
    col = {x: i for i, x in enumerate(codes)}
    pos = {d.strftime("%Y-%m-%d"): i for i, d in enumerate(idx)}
    last = len(idx) - 1
    wk = ind.period_keys(idx, "W").values
    week_end = np.append(wk[1:] != wk[:-1], week_done(idx[-1], now))
    if every == 2:
        week_end = week_end & np.array([biweek_on(d) for d in idx])
    # 下一個交易日 09:00 前記錄的才有效
    ok = {}
    for s in snaps:
        k = pos.get(s["date"])
        if k is None or key not in s:
            continue
        if k == last or pd.Timestamp(s["at"]) < idx[k + 1] + pd.Timedelta(hours=9):
            ok[k] = s
    out = {"started": head["started"], "port_n": n, "snaps": len(snaps),
           "latest": snaps[-1], "weeks": [], "holdings": [], "asof": idx[-1].strftime("%Y-%m-%d")}
    first = next((k for k in sorted(ok) if week_end[k]), None)
    if first is None:
        return out
    rb = [k for k in range(first, last + 1) if week_end[k]]
    used = [ok[k] for k in rb if k in ok]   # 只看真正用來換股的名單
    out["rule_changes"] = [b["date"] for a, b in zip(used, used[1:]) if a["rule"] != b["rule"]]
    picks = {k: [col[x[0]] for x in ok[k][key] if x[0] in col] if k in ok else [] for k in rb}
    # 只看季線的出場規則在 2026-12-27 訂定，早於第一次成交（12/28 開盤）；之後再改的話，成績必須重新起算
    hold_ok = analyze.hold_ok(Cl, c.rolling(60).mean().values)
    with np.errstate(invalid="ignore"):
        liquid = analyze.avg_lots(P).values >= DEFAULTS["min_vol"]
    out.update(_replay(P, acc, first, rb, picks, hold_ok, liquid))
    for w, k in zip(out["weeks"], rb):
        s = ok.get(k)
        w.update({"at": s["at"] if s else None, "picks": [x[0] for x in s[key]][:n] if s else []})
    out["missed"] = sum(1 for w in out["weeks"] if not w["at"])
    return out


def _replay(P, acc, first, rb, picks, hold_ok, liquid):
    """從 first 日收盤開始重播帳戶：rb 日決定、下個交易日開盤成交；最新一天以收盤價計算市值。weeks 為每週最後決定日的累計報酬。"""
    n, c = acc["port_n"], P["c"]
    idx, codes, last = c.index, list(c.columns), len(c) - 1
    O, H, L, Cl = P["o"].values, P["h"].values, P["l"].values, c.values
    bear = analyze.market_bear(P, idx, acc["bear"] or "ma200")
    sim = analyze._sim_account(rb, first, list(range(first + 1, last + 1)), picks, O, H, L, Cl, hold_ok, liquid,
                               n=n, fill=acc["fill"], bear=bear if acc["bear"] else None, bear_n=acc["bear_n"],
                               traded=P["traded"].values, gone=P["gone"].values)
    nav, cur, entered = list(sim["nav"]), sim["cur"], sim["entered"]
    if nav and cur:   # 模擬以開盤價計值；最新一天補上「開盤→收盤」
        nav[-1] = sim["cash"] + sum(x * float(np.nan_to_num(Cl[last, j] / O[last, j], nan=1.0)) for j, x in sim["pos"].items())
    e = P["c"]["0050"].values, P["o"]["0050"].values
    # nav[i] 對應第 first+1+i 日結束後、下一個開盤時的淨值；0050 用同樣的時間點
    etf = lambda k: (e[1][k + 1] if k < last else e[0][last]) / e[1][first + 1]
    mark = [1.0] + nav
    wk = ind.period_keys(idx, "W").values
    out = {"weeks": [{"date": idx[k].strftime("%Y-%m-%d"), "bear": bool(bear[k]),
                      "nav": analyze._r((mark[k - first] - 1) * 100), "etf": analyze._r((etf(k) - 1) * 100) if k > first else 0.0}
                     for i, k in enumerate(rb) if i + 1 == len(rb) or wk[rb[i + 1]] != wk[k]]}
    out["holdings"] = [{"code": codes[j], "entry": idx[entered[j]].strftime("%Y-%m-%d"),
                        "entry_px": analyze._r(O[entered[j], j] / P["div"].values[entered[j], j]), "close": analyze._r(Cl[last, j]),
                        "ret": analyze._r((Cl[last, j] / O[entered[j], j] - 1) * 100)} for j in cur]
    if nav:
        mk = np.array(mark)
        out.update({"from": idx[first + 1].strftime("%Y-%m-%d"), "days": len(nav), "total": analyze._r((mk[-1] - 1) * 100),
                    "etf": analyze._r((etf(last) - 1) * 100), "mdd": analyze._r((mk / np.maximum.accumulate(mk) - 1).min() * 100)})
    return out


def evaluate_breakout(P, C, rev_dir, start=breakout.START, weekly_start=breakout.WEEKLY_START, now=None):
    """突破策略（觀察用）：規則已凍結，直接用每日資料從 start 重播。

    原版每天檢查一次；out["weekly"] 是每週最後交易日才檢查的兩種版本（breakout.WEEKLY）。"""
    idx, codes = P["c"].index, list(P["c"].columns)
    last = len(idx) - 1
    sig, rs, hold_ok, liquid = breakout.signals(P, C, rev_dir)

    def play(start, sig, hold_ok, days):
        picks = lambda k: breakout.picks_on(sig, rs, k)
        out = {"start": start, "asof": idx[-1].strftime("%Y-%m-%d"), "signals": [codes[j] for j in picks(last)], "weeks": [], "holdings": []}
        rb = [k for k in range(int(idx.searchsorted(pd.Timestamp(start))), last + 1) if days[k]]
        if rb:
            out.update(_replay(P, breakout.ACCOUNT, rb[0], rb, {k: picks(k) for k in rb}, hold_ok, liquid))
        return out

    out = play(start, sig, hold_ok, np.ones(len(idx), bool))
    wk = ind.period_keys(idx, "W").values
    week_end = np.append(wk[1:] != wk[:-1], week_done(idx[-1], now))
    sigs, hold = breakout.weekly_signals(P, sig, rev_dir)
    out["weekly"] = {k: play(weekly_start, x, hold, week_end) for k, x in sigs.items()}
    return out


def run(result, P, C):
    if record(result):
        log(f"實盤追蹤：已記錄 {result['meta']['date']} 的推薦名單（track/picks.jsonl）")
    out = evaluate(P)
    out["official"] = evaluate(P, key="official")
    out["biweek"] = evaluate(P, every=2)
    out["breakout"] = evaluate_breakout(P, C, os.path.join(RAW_DIR, "revenue"))
    return out
