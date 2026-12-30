"""正2（00631L 元大台灣50正2）的實際收盤價：大盤趨勢的正2 報酬、「我的持股」的 0050／正2 試算用。

正2 主要持有大盤期貨，不等於 0050 每日漲跌 × 2（2024 年起台積電獨強時，每年少約兩成），所以不能用公式估。
證交所一次只給一個月，每個月存一份；過去的月份在月底之後抓過一次就不再抓。
"""
import os
from datetime import date

import pandas as pd

from common import RAW_DIR, http_get, log, num, read_json, write_json

CODE = "00631L"
PATH = os.path.join(RAW_DIR, "lev.json")   # {"2026-12": {"fetched": "2026-12-30", "days": {"2026-12-30": 24.69}}}，未還原的收盤價
URL = "https://www.twse.com.tw/rwd/zh/afterTrading/STOCK_DAY?date={ym}01&stockNo=" + CODE + "&response=json"


def refresh(today=None):
    """從去年 12 月（算今年以來報酬要用）補到這個月。抓不到時沿用快取。"""
    today = today or date.today()
    data = read_json(PATH, {})
    for ym in [f"{today.year - 1}-12"] + [f"{today.year}-{m:02d}" for m in range(1, today.month + 1)]:
        old = data.get(ym, {})
        if old.get("fetched", "")[:7] > ym:
            continue
        try:
            j = http_get(URL.format(ym=ym.replace("-", "")), retries=2)
            days = {}
            for r in j.get("data") or []:   # 月初第一個交易日收盤前沒有資料
                y, m, d = r[0].strip().split("/")
                if num(r[6]):
                    days[f"{int(y) + 1911}-{m}-{d}"] = num(r[6])
            if any(not k.startswith(ym) for k in days) or len(days) < len(old.get("days", {})):
                raise RuntimeError("官方回傳的內容不完整")
            if days:
                data[ym] = {"fetched": today.isoformat(), "days": days}
        except Exception as e:  # noqa: BLE001
            log(f"⚠ 正2 價格 {ym} 抓取失敗，沿用快取（{e}）")
    write_json(PATH, data)


def load(ex):
    """還原分割後的收盤價，最新一天等於實際價格。ex：exdiv.load() 的結果。"""
    px = {d: c for m in read_json(PATH, {}).values() for d, c in m["days"].items()}
    s = pd.Series(px, dtype=float).sort_index()
    s.index = pd.DatetimeIndex(s.index)
    for kind in ("div", "corp"):
        for d, m in ex.get(kind, {}).items():
            if CODE in m:
                s[s.index < pd.Timestamp(d)] *= m[CODE]
    return s


def splits(ex, since):
    """since 之後 0050 與正2 的分割：[[恢復買賣日, 代號, 1 股變幾股]]，網頁提醒使用者更新股數用。"""
    out = []
    for d, m in sorted(ex.get("corp", {}).items()):
        out += [[d, c, round(1 / m[c]) if m[c] < 1 else 1 / round(m[c])] for c in ("0050", CODE) if d >= since and c in m]
    return out
