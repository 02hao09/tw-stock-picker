"""族群熱度與「補漲推薦」規則（回測用的 Python 版本）。

⚠ 這裡的規則必須與 assets/app.js 的 computeHeat / recommend 保持一致。
"""
import numpy as np

DEFAULTS = {
    # 族群熱度權重（%）
    "w_inst": 35, "w_ret": 25, "w_vol": 25, "w_up": 15,
    "top_groups": 5,      # 取熱度前 N 名族群
    "lag_gap": 2.0,       # 個股近 3 日漲幅至少落後族群平均幾個百分點
    "min_vol": 500,       # 20 日均量（張）
    "min_tech": 2,        # 技術面至少符合幾項
    "rsi_lo": 40, "rsi_hi": 60,
    "top_n": 20,
}


def pct_rank(x):
    """0~100 百分位；NaN 視為最低。"""
    x = np.where(np.isnan(x), -np.inf, x)
    order = x.argsort().argsort()
    return order / max(len(x) - 1, 1) * 100


def group_heat(ret3, amt3, base3, inst3, M, p):
    valid = ~np.isnan(ret3)
    r = np.nan_to_num(ret3)
    cnt = valid.astype(float) @ M
    g_ret = np.where(cnt > 0, (r * valid) @ M / np.maximum(cnt, 1), np.nan)
    g_up = np.where(cnt > 0, ((r > 0) & valid).astype(float) @ M / np.maximum(cnt, 1), np.nan)
    g_amt = np.nan_to_num(amt3) @ M
    g_base = np.nan_to_num(base3) @ M
    g_vol = np.where(g_base > 0, g_amt / np.maximum(g_base, 1e-9), np.nan)
    g_inst = np.nan_to_num(inst3) @ M
    wsum = p["w_inst"] + p["w_ret"] + p["w_vol"] + p["w_up"] or 1
    heat = (pct_rank(g_inst) * p["w_inst"] + pct_rank(g_ret) * p["w_ret"]
            + pct_rank(g_vol) * p["w_vol"] + pct_rank(g_up) * p["w_up"]) / wsum
    heat = np.where(cnt >= 3, heat, -1)
    return heat, g_ret


def recommend_cross_section(x, M, p):
    """回傳被推薦個股的欄位索引（依分數排序）。x 為各欄位的 numpy 陣列。"""
    heat, g_ret = group_heat(x["ret3"], x["amt3"], x["base3"], x["inst3"], M, p)
    top = np.argsort(-heat)[: p["top_groups"]]
    top = top[heat[top] >= 0]
    if len(top) == 0:
        return np.array([], dtype=int)

    # 每檔股票所屬的最熱族群
    Mt = M[:, top]
    member = Mt.sum(1) > 0
    best_heat = np.where(Mt > 0, heat[top][None, :], -1).max(1)
    best_idx = top[np.where(Mt > 0, heat[top][None, :], -1).argmax(1)]
    lead_ret = g_ret[best_idx]

    ret3 = x["ret3"]
    lag = ret3 <= lead_ret - p["lag_gap"]
    liquid = x["avgvol20"] >= p["min_vol"]

    t1 = x["d_sig_recent"]
    t2 = x["w_state"] == 1
    t3 = (x["rsi"] >= p["rsi_lo"]) & (x["rsi"] <= p["rsi_hi"])
    t4 = ((x["hist_prev"] <= 0) & (x["hist"] > 0)) | ((x["hist"] < 0) & (x["hist"] > x["hist_prev"]))
    t5 = ((x["pctb"] >= 0.45) & (x["pctb"] <= 0.65)) | x["crossed_mid"]
    tech = sum(np.nan_to_num(t).astype(int) for t in (t1, t2, t3, t4, t5))

    c1 = np.nan_to_num(x["inst3"]) > 0
    c2 = (x["t_streak"] >= 1) & (x["t_streak"] <= 3)
    chip = c1.astype(int) + c2.astype(int)

    ok = member & lag & liquid & (tech >= p["min_tech"]) & ~np.isnan(ret3)
    if "rev_yoy" in x:
        ok &= np.nan_to_num(x["rev_yoy"], nan=-1) > 0
    if "eps" in x:
        ok &= np.nan_to_num(x["eps"], nan=-1) > 0

    score = best_heat * 0.3 + tech * 10 + chip * 8
    if "news_score" in x:
        score = score + (np.nan_to_num(x["news_score"]) > 0) * 5
    if "rev_streak" in x:
        score = score + (np.nan_to_num(x["rev_streak"]) >= 3) * 5
    idx = np.nonzero(ok)[0]
    idx = idx[np.argsort(-score[idx])]
    return idx[: p["top_n"]]
