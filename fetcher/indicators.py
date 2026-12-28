"""技術指標（以 pandas 面板計算：列=日期、欄=股票代號，一次算完全市場）。

日出日落（依蔡正華分析師公開說法整理）：
  日出：收盤價站上前一根 K 線的最高價 → 空翻多
  日落：收盤價跌破前一根 K 線的最低價 → 多翻空
  狀態延續到出現反向訊號為止。
  週、月級別：用週 K、月 K 比較；當週/當月尚未結束時，以「到目前為止」的 K 棒判斷（暫定）。
"""
import numpy as np
import pandas as pd

RSI_N = 14
MACD_FAST, MACD_SLOW, MACD_SIG = 12, 26, 9
BB_N, BB_K = 20, 2
KD_N = 9   # KD(9,3,3)：台股常用參數
STAMINA_BARS = 3

MIN_BARS = {"rsi": RSI_N + 1, "macd": MACD_SLOW + MACD_SIG, "boll": BB_N, "kd": KD_N, "sun": 2}


# ---------------- 基本指標 ----------------
def rsi(c):
    d = c.diff()
    up = d.clip(lower=0).ewm(alpha=1 / RSI_N, adjust=False, min_periods=RSI_N).mean()
    dn = (-d.clip(upper=0)).ewm(alpha=1 / RSI_N, adjust=False, min_periods=RSI_N).mean()
    rs = up / dn.replace(0, np.nan)
    out = 100 - 100 / (1 + rs)
    return out.where(~((dn == 0) & (up > 0)), 100.0)


def macd(c):
    ema_f = c.ewm(span=MACD_FAST, adjust=False, min_periods=MACD_FAST).mean()
    ema_s = c.ewm(span=MACD_SLOW, adjust=False, min_periods=MACD_SLOW).mean()
    dif = ema_f - ema_s
    dea = dif.ewm(span=MACD_SIG, adjust=False, min_periods=MACD_SIG).mean()
    return dif, dea, dif - dea


def kd(h, l, c):
    """台股慣用 KD(9,3,3)：RSV = (收盤-9日最低)/(9日最高-9日最低)×100；
    K = 2/3×前K + 1/3×RSV；D = 2/3×前D + 1/3×K；起始值 50。RSV 無法計算（高低相同）時沿用前值。"""
    ll = l.rolling(KD_N, min_periods=KD_N).min()
    hh = h.rolling(KD_N, min_periods=KD_N).max()
    rsv = ((c - ll) / (hh - ll).replace(0, np.nan) * 100).values
    K, D = np.full(rsv.shape, np.nan), np.full(rsv.shape, np.nan)
    k = np.full(rsv.shape[1], 50.0)
    d = k.copy()
    started = np.zeros(rsv.shape[1], dtype=bool)
    for i in range(len(rsv)):
        ok = ~np.isnan(rsv[i])
        k = np.where(ok, k * 2 / 3 + rsv[i] / 3, k)
        d = np.where(ok, d * 2 / 3 + k / 3, d)
        started |= ok
        K[i] = np.where(started, k, np.nan)
        D[i] = np.where(started, d, np.nan)
    return pd.DataFrame(K, index=c.index, columns=c.columns), pd.DataFrame(D, index=c.index, columns=c.columns)


def boll(c):
    mid = c.rolling(BB_N, min_periods=BB_N).mean()
    sd = c.rolling(BB_N, min_periods=BB_N).std(ddof=0)
    up, lo = mid + BB_K * sd, mid - BB_K * sd
    pctb = (c - lo) / (up - lo).replace(0, np.nan)
    return mid, up, lo, pctb


# ---------------- 日出日落 ----------------
def sun_signal(h, l, c):
    """+1 日出、-1 日落、0 無訊號。"""
    ph, pl = h.shift(1), l.shift(1)
    sig = np.where(c > ph, 1, np.where(c < pl, -1, 0))
    return pd.DataFrame(sig, index=c.index, columns=c.columns).where(ph.notna(), 0)


def _last_nonzero(x):
    """每格往上找最近一個非 0 的列號（含自己），沒有則為 -1。"""
    return np.maximum.accumulate(np.where(x != 0, np.arange(len(x))[:, None], -1), axis=0)


def sun_state(sig):
    x = sig.values
    i = _last_nonzero(x)
    st = np.where(i >= 0, np.take_along_axis(x, np.maximum(i, 0), axis=0), 0).astype(float)
    return pd.DataFrame(st, index=sig.index, columns=sig.columns)


def sun_flip(sig, state):
    """真正的翻轉點：空方(或無狀態)→日出、多方(或無狀態)→日落。多方中再出現的『日出』只是延續，不算翻轉。"""
    prev = state.shift(1).fillna(0)
    return sig.where((sig != 0) & (sig != prev), 0)


def bars_since_signal(sig):
    i = _last_nonzero(sig.values)
    out = np.where(i >= 0, np.arange(len(sig))[:, None] - i, np.nan)
    return pd.DataFrame(out, index=sig.index, columns=sig.columns)


def period_keys(index, freq):
    idx = pd.DatetimeIndex(index)
    if freq == "W":
        iso = idx.isocalendar()
        return pd.Series((iso.year * 100 + iso.week).values, index=index)
    return pd.Series(idx.year * 100 + idx.month, index=index)


def resample(o, h, l, c, v, freq):
    """日 K 面板 → 週/月 K 面板（最後一根可能未完成）。索引為該期最後一個交易日。"""
    key = period_keys(c.index, freq)
    g = lambda df: df.groupby(key.values)  # noqa: E731
    last_date = pd.Series(c.index, index=c.index).groupby(key.values).last()
    out = {
        "o": g(o).first(), "h": g(h).max(), "l": g(l).min(), "c": g(c).last(), "v": g(v).sum(min_count=1),
    }
    for k in out:
        out[k].index = pd.DatetimeIndex(last_date.values)
    return out, key


def asof_period_state(h, l, c, freq):
    """每個交易日當下的週/月級別日出日落狀態（用『到今天為止』的當期 K 棒與上一期比較）。

    回傳 (state, sig_today)：state 為當日狀態，sig_today 為當日當期 K 棒是否構成日出(+1)/日落(-1)。
    """
    key = period_keys(c.index, freq)
    kv = key.values
    ph = h.groupby(kv).max()
    pl = l.groupby(kv).min()
    pc = c.groupby(kv).last()
    psig = sun_signal(ph, pl, pc)
    pstate = sun_state(psig)
    prev_h = ph.shift(1).reindex(kv)
    prev_l = pl.shift(1).reindex(kv)
    prev_state = pstate.shift(1).reindex(kv).fillna(0)
    for df in (prev_h, prev_l, prev_state):
        df.index = c.index
    sig = pd.DataFrame(np.where(c > prev_h, 1, np.where(c < prev_l, -1, 0)), index=c.index, columns=c.columns)
    state = sig.where(sig != 0, prev_state)
    return state, sig


def stamina(h, l, c, s, flip):
    """單一股票（各參數為一維陣列）最近一次翻轉的續航力：翻轉後 3 根內沒有反向訊號，且收盤沒回到翻轉 K 棒的另一端。"""
    nz = np.nonzero(flip)[0]
    if len(nz) == 0:
        return None
    i = nz[-1]
    after = slice(i + 1, min(i + 1 + STAMINA_BARS, len(s)))
    cc = c[after]
    if s[i] == 1:
        failed = (s[after] == -1).any() or (cc < l[i]).any()
    else:
        failed = (s[after] == 1).any() or (cc > h[i]).any()
    if failed:
        return "失敗"
    return "確認" if len(cc) >= STAMINA_BARS else "觀察中"


# ---------------- 單一週期的全市場摘要 ----------------
def timeframe_summary(h, l, c):
    """回傳 dict(code -> 摘要)，用各面板最後一列。

    週/月面板的最後一根是「到今天為止」的暫定 K 棒，因此最後一列的日出日落即為當下的暫定狀態。
    """
    sig = sun_signal(h, l, c)
    state = sun_state(sig)
    flip = sun_flip(sig, state)
    since = bars_since_signal(flip)
    r = rsi(c)
    dif, dea, hist = macd(c)
    mid, up, lo, pctb = boll(c)
    kk, dd = kd(h, l, c)
    above = c > mid
    mid_cross = (above & (~above.shift(1, fill_value=False) | ~above.shift(2, fill_value=False)
                          | ~above.shift(3, fill_value=False))).iloc[-1]
    nbars = c.notna().sum()

    # 逐檔取值時用 dict 和一維陣列，比每次查 pandas 快很多
    last_state, last_sig, nbars, mid_cross = (x.to_dict() for x in (state.iloc[-1], flip.iloc[-1], nbars, mid_cross))
    H_, L_, C_, SIG, FLIP = (x.values.T for x in (h, l, c, sig, flip))

    def last(df, n=1):
        return (df.iloc[-n] if len(df) >= n else pd.Series(np.nan, index=df.columns)).to_dict()

    L = {k: last(x) for k, x in dict(r=r, dif=dif, dea=dea, hist=hist, mid=mid, up=up, lo=lo, pctb=pctb, c=c, k=kk, d=dd).items()}
    P = {k: last(x, 2) for k, x in dict(r=r, dif=dif, dea=dea, hist=hist, k=kk, d=dd).items()}
    since_last = since.iloc[-1].to_dict()
    sig_dates = sig.index

    out = {}
    for j, code in enumerate(c.columns):
        n = int(nbars[code])
        if n == 0 or pd.isna(L["c"][code]):
            continue
        insufficient = [k for k, m in MIN_BARS.items() if n < m]
        st = int(last_state[code])
        sg = int(last_sig[code])
        bs = since_last[code]
        sig_idx = None if pd.isna(bs) else len(sig_dates) - 1 - int(bs)

        cross = None
        if not any(pd.isna(x) for x in (L["dif"][code], L["dea"][code], P["dif"][code], P["dea"][code])):
            if P["dif"][code] <= P["dea"][code] and L["dif"][code] > L["dea"][code]:
                cross = "黃金交叉"
            elif P["dif"][code] >= P["dea"][code] and L["dif"][code] < L["dea"][code]:
                cross = "死亡交叉"

        kd_cross = None
        kv = (L["k"][code], L["d"][code], P["k"][code], P["d"][code])
        if not any(pd.isna(x) for x in kv):
            if kv[2] <= kv[3] and kv[0] > kv[1]:
                kd_cross = "黃金交叉"
            elif kv[2] >= kv[3] and kv[0] < kv[1]:
                kd_cross = "死亡交叉"

        cl, md, u, lw = L["c"][code], L["mid"][code], L["up"][code], L["lo"][code]
        if pd.isna(md):
            bpos = None
        elif cl > u:
            bpos = "突破上軌"
        elif cl >= md:
            bpos = "中軌之上"
        elif cl >= lw:
            bpos = "中軌之下"
        else:
            bpos = "跌破下軌"

        out[code] = {
            "state": st,
            "sig": sg,
            "since": None if pd.isna(bs) else int(bs),
            "sig_date": None if sig_idx is None else sig_dates[sig_idx].strftime("%Y-%m-%d"),
            "sig_type": None if sig_idx is None else int(FLIP[j][sig_idx]),
            "stamina": stamina(H_[j], L_[j], C_[j], SIG[j], FLIP[j]),
            "rsi": _r(L["r"][code]), "rsi_prev": _r(P["r"][code]),
            "dif": _r(L["dif"][code], 3), "dea": _r(L["dea"][code], 3),
            "hist": _r(L["hist"][code], 3), "hist_prev": _r(P["hist"][code], 3),
            "cross": cross,
            "bb_mid": _r(md), "bb_up": _r(u), "bb_lo": _r(lw), "pctb": _r(L["pctb"][code], 3),
            "bpos": bpos,
            "k": _r(L["k"][code], 1), "d": _r(L["d"][code], 1), "k_prev": _r(P["k"][code], 1), "d_prev": _r(P["d"][code], 1),
            "kd_cross": kd_cross,
            "mid_cross": bool(mid_cross[code]),
            "bars": n,
            "insufficient": insufficient,
        }
    return out


def _r(x, nd=2):
    if x is None or pd.isna(x):
        return None
    return round(float(x), nd)
