"""領漲股突破策略：只放在實盤追蹤觀察，不影響網頁推薦。

每個交易日收盤後檢查，隔日開盤成交：
  進場：收盤創 60 日新高、成交量 >= 前 20 日均量 1.5 倍、近 60 日漲幅在流動股前 10%、法人 3 日買超、營收年增 > 0，漲幅大者優先
  出場：週級別轉空或跌破季線（網頁推薦在 2026-12-27 改成只看季線，這裡維持凍結時的規則）

⚠ 規則在 2026-12-23 凍結，START 之後的成績才是規則沒看過的資料，所以可以事後用每日資料補算，不必天天更新。
  RULE、START 或 signals() 有任何修改，都必須把 START 改成修改之後的日期重新計算。
  例外：2026-12-30 只把 20 日均量改成用當天的股數計算（原本會被之後的分割、減資影響）。規則沒變，
  且逐日核對過 START 之後的訊號、買賣與成績完全相同，所以沒有重設 START。
另有兩種每週檢查一次的版本（WEEKLY，2026-12-30 固定，只觀察）：進場條件相同，每週最後交易日才檢查，跌破季線才賣；
  bw 不加條件，b90 再要求月營收至少是近 12 個月最高的 90%。它們是看過 2019 年至今全部資料後才挑的，b90 在 2024/3 之後看不出幫助。
  修改 WEEKLY 或 weekly_signals() 時，要把 WEEKLY_START 改成修改之後的日期。
股票範圍直接取行情裡的普通股代號，不用目前的上市櫃清單，之後有股票下市才不會讓過去的成績跟著改變。
"""
import re

import numpy as np

import analyze
import indicators as ind

START = "2026-12-24"   # 第一個決定日（收盤後選股，下個交易日開盤買進）
RULE = {"high": 60, "vol": 1.5, "rs_days": 60, "rs_pct": 90, "min_vol": 500, "top_n": 20}
ACCOUNT = {"port_n": 10, "fill": "open", "bear": "ma200", "bear_n": 5}
WEEKLY_START = "2026-12-31"        # 每週檢查版的第一個決定日
WEEKLY = {"bw": 0, "b90": 90}      # 名稱 -> 最新月營收至少是近 12 個月最高的幾 %（0＝不限）


def signals(P, C, rev_dir):
    """回傳 (訊號, 近 60 日漲幅, 續抱條件, 流動性)，皆為 日 × P 全部欄位 的陣列；非普通股一律為 False。"""
    h, l, c, v = (P[k] for k in ("h", "l", "c", "v"))
    idx, codes = c.index, list(c.columns)
    common = np.array([bool(re.fullmatch(r"[1-8]\d{3}|9[02-9]\d{2}", x)) for x in codes])   # 00xx 是 ETF、91xx 是存託憑證
    w_state, _ = ind.asof_period_state(h, l, c, "W")
    inst = (C["all"] * c.reindex(C["all"].index)).rolling(3).sum().reindex(idx).values
    yoy = analyze.revenue_panel(rev_dir, idx, codes).values
    with np.errstate(invalid="ignore"):
        hold_ok = (w_state.values == 1) & (c.values > c.rolling(60).mean().values)
        liquid = common & (analyze.avg_lots(P).values >= RULE["min_vol"])
        rs = np.where(liquid, (c / c.shift(RULE["rs_days"]) - 1).values, np.nan)
        cut = np.full(len(idx), np.inf)
        has = ~np.isnan(rs).all(axis=1)
        cut[has] = np.nanpercentile(rs[has], RULE["rs_pct"], axis=1)
        sig = ((c > c.shift(1).rolling(RULE["high"]).max()).values
               & ((v / v.shift(1).rolling(20).mean()).values >= RULE["vol"])
               & (rs >= cut[:, None]) & (inst > 0) & (yoy > 0) & liquid & hold_ok)
    return sig, rs, hold_ok, liquid


def weekly_signals(P, sig, rev_dir):
    """每週檢查版的 ({名稱: 訊號}, 續抱條件)；sig 是 signals() 的訊號。續抱只看季線，和網頁推薦相同。"""
    hi = np.nan_to_num(analyze.rev_hi_panel(rev_dir, P["c"].index, list(P["c"].columns)).values, nan=-1)
    hold = analyze.hold_ok(P["c"].values, P["c"].rolling(60).mean().values)
    return {k: sig & (hi >= x) if x else sig for k, x in WEEKLY.items()}, hold


def picks_on(sig, rs, k):
    """第 k 日的名單（欄位索引），近 60 日漲幅大者優先。"""
    j = np.nonzero(sig[k])[0]
    return [int(x) for x in j[np.argsort(-rs[k, j], kind="stable")][: RULE["top_n"]]]
