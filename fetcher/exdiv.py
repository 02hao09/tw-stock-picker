"""除權除息資料（證交所、櫃買中心的「除權除息計算結果表」），用來還原 K 線。

每筆存成比例 = 減除股利參考價 ÷ 除權息前收盤價。用「減除股利參考價」而不是「除權息參考價」，
因為現金增資不是發股利，除權日開盤基準也不會因此下調。
"""
import os
import re
from datetime import date

from common import HISTORY_YEARS, RAW_DIR, http_get, log, num, read_json, write_json

DIR = os.path.join(RAW_DIR, "exdiv")
SOURCES = {
    # 市場: (網址, 前收盤欄位, 減除股利參考價欄位)；兩邊第 0、1 欄都是日期與代號
    "twse": ("https://www.twse.com.tw/rwd/zh/exRight/TWT49U?startDate={y}0101&endDate={y}1231&response=json", 3, 10),
    "tpex": ("https://www.tpex.org.tw/www/zh-tw/bulletin/exDailyQ?startDate={y}/01/01&endDate={y}/12/31&response=json", 3, 12),
}


def parse(market, j):
    _, ip, ir = SOURCES[market]
    table = j if market == "twse" else j["tables"][0]
    if "除權息前收盤價" not in table["fields"][ip] or "減除股利參考價" not in table["fields"][ir]:
        raise RuntimeError("欄位格式改變")
    out = {}
    for r in table["data"]:
        y, m, d = map(int, re.findall(r"\d+", r[0])[:3])
        prev, ref = num(r[ip]), num(r[ir])
        if prev and ref and 0.2 < ref / prev < 1:
            out.setdefault(f"{y + 1911}-{m:02d}-{d:02d}", {})[r[1].strip()] = round(ref / prev, 6)
    return out


def refresh():
    """今年每次重抓；往年抓過一次完整的就用快取。"""
    today = date.today()
    for y in range(today.year - HISTORY_YEARS, today.year + 1):
        for market, (url, _, _) in SOURCES.items():
            path = os.path.join(DIR, f"{market}_{y}.json")
            if read_json(path, {}).get("fetched", "") > f"{y}-12-31":
                continue
            try:
                days = parse(market, http_get(url.format(y=y), timeout=90))
                write_json(path, {"fetched": today.isoformat(), "days": days})
            except Exception as e:  # noqa: BLE001
                log(f"⚠ 除權息資料 {market} {y} 抓取失敗，沿用快取（{e}）")


def load():
    """{日期: {代號: 比例}}"""
    out = {}
    if os.path.isdir(DIR):
        for fn in sorted(os.listdir(DIR)):
            if fn.endswith(".json"):
                for d, m in read_json(os.path.join(DIR, fn), {}).get("days", {}).items():
                    out.setdefault(d, {}).update(m)
    return out
