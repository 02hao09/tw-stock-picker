"""族群熱度與「族群帶動推薦」規則（回測用的 Python 版本）。

⚠ 這裡的規則必須與 assets/app.js 的 computeHeat / recommend 保持一致。

規則依 1 年歷史資料的因子拆解調整（2026-12）：
  - 有效：族群熱度、法人 3 日買超、日級別剛翻日出、週級別多方、月級別多方、站上季線、投信剛開始買
  - 無效或反效果（已移出推薦條件，只留在篩選頁參考）：RSI 40~60、MACD 柱翻正/縮腳、布林中軌附近
  - 「落後族群」與否差異不大，預設落後幅度改為 0（只要不比族群平均強即可），網頁上可調
2026-12 用 3 年資料分「樣本外／調規則期間」兩段驗證後再調整：
  - 營收年增 > 0（排除地雷）在兩段都有幫助 → 回測也套用（用當時已公布的月營收）
  - 投信 3 日買超金額 > 0 在兩段都明顯提高勝率 → 分數 +30，等同優先排序
  - KD、RSI>60、接近 52 週新高只在其中一段有效，不納入
2026-12-29 新增「最新月營收 >= 近 12 個月最高的 80%」（rev_hi）：
  - 用 2019/4 起的資料試了一百多種改法，只有這一條在五段期間、五種換股日都比原規則好，門檻 60～100% 都有改善；
    沒被推薦的股票也有同樣現象。門檻選寬鬆的 80%，不選分數最高的 95%（可選的股票太少）
  - 本益比、淨值比、殖利率、融資融券、低波動、接近 52 週新高、限制每族群檔數，加上去都沒有穩定幫助，不納入
2026-12-30 修正算法（選股條件與門檻不變）：
  - 網頁、實盤、回測都用未四捨五入的數字判斷；成員不足 3 檔的族群不參與熱度排名
  - 分數相同時不再是代號小的優先，改看營收接近新高的程度，再看法人買超佔成交金額的比例（rank_picks）。
    這個順序是先決定才回測的，不是挑成績好的
  - 同時修正回測資料後，上面 rev_hi 的幫助變小：2019/4 起加計滑價、分五天換股 +317% → +370%，2024/3 之後反而 +93% → +70%
"""
import numpy as np

DEFAULTS = {
    # 族群熱度權重（%）
    "w_inst": 35, "w_ret": 25, "w_vol": 25, "w_up": 15,
    "top_groups": 5,       # 取熱度前 N 名族群
    "lag_gap": 0.0,        # 個股近 3 日漲幅至少落後族群平均幾個百分點（0 = 不比族群平均強）
    "min_vol": 500,        # 20 日均量（張）
    "req_inst": True,      # 必要：法人 3 日合計買超
    "req_month": True,     # 必要：月級別多方
    "req_ma60": True,      # 必要：收盤站上季線（60MA）
    "rev_hi": 80,          # 必要：最新月營收至少是近 12 個月最高的幾 %（0 = 不限）
    "rsi_lo": 0, "rsi_hi": 100,  # RSI(日) 範圍，預設不限制
    "top_n": 20,
}


def pct_rank(x):
    """0~100 百分位；NaN 視為最低。"""
    x = np.where(np.isnan(x), -np.inf, x)
    order = x.argsort(kind="stable").argsort()   # 同值時照原順序，與 JS 的穩定排序一致
    return order / max(len(x) - 1, 1) * 100


def group_stats(ret3, amt3, base3, inst3, M):
    """各族群的 (有效檔數, 平均漲幅, 上漲家數比, 量能倍數, 法人買賣超)。"""
    valid = ~np.isnan(ret3)
    r = np.nan_to_num(ret3)
    cnt = valid.astype(float) @ M
    g_ret = np.where(cnt > 0, (r * valid) @ M / np.maximum(cnt, 1), np.nan)
    g_up = np.where(cnt > 0, ((r > 0) & valid).astype(float) @ M / np.maximum(cnt, 1), np.nan)
    g_amt = np.nan_to_num(amt3) @ M
    g_base = np.nan_to_num(base3) @ M
    g_vol = np.where(g_base > 0, g_amt / np.maximum(g_base, 1e-9), np.nan)
    g_inst = np.nan_to_num(inst3) @ M
    return cnt, g_ret, g_up, g_vol, g_inst


def group_heat(ret3, amt3, base3, inst3, M, p):
    cnt, g_ret, g_up, g_vol, g_inst = group_stats(ret3, amt3, base3, inst3, M)
    wsum = p["w_inst"] + p["w_ret"] + p["w_vol"] + p["w_up"] or 1
    real = cnt >= 3   # 與網頁相同：成員不足 3 檔的族群不參與排名
    heat = np.full(len(cnt), -1.0)
    heat[real] = (pct_rank(g_inst[real]) * p["w_inst"] + pct_rank(g_ret[real]) * p["w_ret"]
                  + pct_rank(g_vol[real]) * p["w_vol"] + pct_rank(g_up[real]) * p["w_up"]) / wsum
    return heat, g_ret


TRUST_BONUS = 30


def rank_picks(score, rev_hi, inst_ratio):
    """推薦排序：分數高的優先；同分時看營收接近近一年新高的程度，再看法人 3 日買超佔成交金額的比例。

    分數取到小數 6 位再比，避免加總順序不同造成的極小誤差被當成高低。全部相同才照原順序（代號）。"""
    return np.lexsort((-np.nan_to_num(inst_ratio), -np.nan_to_num(rev_hi, nan=-1), -np.round(score, 6)))

# 資金流出頁：族群帶動推薦的反向版（同 assets/app.js 的 computeOutflow / outflowStocks），權重沿用族群熱度
OUTFLOW = {"groups": 5}


def outflow_cross_section(x, M, p):
    """資金流出且正在下跌的個股索引，依「法人賣超 ÷ 成交金額」由大到小排序。

    族群：近 3 日法人合計賣超且平均下跌，取流出強度（賣超、跌幅、量能放大、下跌家數比）前 N 名。
    個股：近 3 日下跌、法人 3 日賣超、週級別空方、收盤在季線下、20 日均量達門檻。
    """
    cnt, g_ret, g_up, g_vol, g_inst = group_stats(x["ret3"], x["amt3"], x["base3"], x["inst3"], M)
    ws = p["w_inst"] + p["w_ret"] + p["w_vol"] + p["w_up"] or 1
    real = cnt >= 3   # 與網頁相同：成員不足 3 檔的族群不參與排名
    out = np.full(len(cnt), -1.0)
    out[real] = (pct_rank(-g_inst[real]) * p["w_inst"] + pct_rank(-g_ret[real]) * p["w_ret"]
                 + pct_rank(g_vol[real]) * p["w_vol"] + pct_rank(-g_up[real]) * p["w_up"]) / ws
    out[~((g_inst < 0) & (np.nan_to_num(g_ret) < 0))] = -1
    top = np.argsort(-out, kind="stable")[: OUTFLOW["groups"]]
    top = top[out[top] >= 0]
    with np.errstate(invalid="ignore", divide="ignore"):
        ok = ((M[:, top].sum(1) > 0) & (x["ret3"] < 0) & (x["inst3"] < 0) & (x["w_state"] == -1)
              & (x["close"] < x["ma60"]) & (x["avgvol20"] >= p["min_vol"]))
        ratio = np.nan_to_num(-x["inst3"] / x["amt3"])
    idx = np.nonzero(ok)[0]
    return idx[np.argsort(-ratio[idx], kind="stable")]


def recommend_cross_section(x, M, p):
    """回傳被推薦個股的欄位索引（依分數排序）。x 為各欄位的 numpy 陣列。"""
    heat, g_ret = group_heat(x["ret3"], x["amt3"], x["base3"], x["inst3"], M, p)
    top = np.argsort(-heat, kind="stable")[: p["top_groups"]]
    top = top[heat[top] >= 0]
    if len(top) == 0:
        return np.array([], dtype=int)

    # 每檔股票所屬的最熱族群
    Mt = M[:, top]
    member = Mt.sum(1) > 0
    hm = np.where(Mt > 0, heat[top][None, :], -1)
    best_heat = hm.max(1)
    lead_ret = g_ret[top[hm.argmax(1)]]

    ret3 = x["ret3"]
    ok = member & ~np.isnan(ret3) & (ret3 <= lead_ret - p["lag_gap"]) & (x["avgvol20"] >= p["min_vol"])

    t_sun = x["d_sig_recent"]                 # 日級別 3 根內翻日出
    t_week = x["w_state"] == 1                # 週級別多方
    ok &= t_sun | t_week
    c_inst = np.nan_to_num(x["inst3"]) > 0
    if p["req_inst"]:
        ok &= c_inst
    if p["req_month"]:
        ok &= x["m_state"] == 1
    if p["req_ma60"]:
        ok &= np.nan_to_num(x["close"]) > np.nan_to_num(x["ma60"], nan=np.inf)
    rsi = x["rsi"]
    ok &= (np.nan_to_num(rsi, nan=50) >= p["rsi_lo"]) & (np.nan_to_num(rsi, nan=50) <= p["rsi_hi"])
    if "rev_yoy" in x:   # 只有即時推薦有基本面資料
        ok &= np.nan_to_num(x["rev_yoy"], nan=-1) > 0
    if "rev_hi" in x and p["rev_hi"] > 0:
        ok &= np.nan_to_num(x["rev_hi"], nan=-1) >= p["rev_hi"]
    if "eps" in x:
        ok &= np.nan_to_num(x["eps"], nan=-1) > 0

    c_trust = (x["t_streak"] >= 1) & (x["t_streak"] <= 3)
    score = t_sun * 10 + t_week * 10 + c_inst * 8 + c_trust * 8 + best_heat * 0.1
    if "trust3" in x:   # 投信 3 日買超金額 > 0：優先
        score = score + (np.nan_to_num(x["trust3"]) > 0) * TRUST_BONUS
    if "news_score" in x:
        score = score + (np.nan_to_num(x["news_score"]) > 0) * 5
    if "rev_streak" in x:
        score = score + (np.nan_to_num(x["rev_streak"]) >= 3) * 5
    idx = np.nonzero(ok)[0]
    with np.errstate(invalid="ignore", divide="ignore"):
        ratio = x["inst3"][idx] / x["amt3"][idx]
    hi = x["rev_hi"][idx] if "rev_hi" in x else np.zeros(len(idx))
    return idx[rank_picks(score[idx], hi, ratio)][: p["top_n"]]
