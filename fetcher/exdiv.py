"""除權除息、減資與面額變更（股票分割）的官方參考價，用來還原 K 線。

每筆存成比例 = 減除股利參考價 ÷ 除權息前收盤價。用「減除股利參考價」而不是「除權息參考價」，
因為現金增資不是發股利，除權日開盤基準也不會因此下調。
減資、面額變更存成 恢復買賣參考價 ÷ 停止買賣前收盤價。
"""
import os
import re
from datetime import date

from common import HISTORY_YEARS, RAW_DIR, http_get, log, num, read_json, write_json

DIR = os.path.join(RAW_DIR, "exdiv")
CORP_DIR = os.path.join(RAW_DIR, "corp")
SOURCES = {
    # 市場: (網址, 前收盤欄位, 減除股利參考價欄位)；兩邊第 0、1 欄都是日期與代號
    "twse": ("https://www.twse.com.tw/rwd/zh/exRight/TWT49U?startDate={y}0101&endDate={y}1231&response=json", 3, 10),
    "tpex": ("https://www.tpex.org.tw/www/zh-tw/bulletin/exDailyQ?startDate={y}/01/01&endDate={y}/12/31&response=json", 3, 12),
}

CORP = {   # 減資、面額變更、ETF 分割；第 0、1 欄都是恢復買賣日、代號
    "twse_cut": "https://www.twse.com.tw/rwd/zh/reducation/TWTAUU?startDate={y}0101&endDate={y}1231&response=json",
    "twse_par": "https://www.twse.com.tw/rwd/zh/change/TWTB8U?startDate={y}0101&endDate={y}1231&response=json",
    "twse_etf": "https://www.twse.com.tw/rwd/zh/split/TWTCAU?startDate={y}0101&endDate={y}1231&response=json",
    "tpex_cut": "https://www.tpex.org.tw/www/zh-tw/bulletin/revivt?startDate={y}/01/01&endDate={y}/12/31&response=json",
    "tpex_par": "https://www.tpex.org.tw/www/zh-tw/bulletin/pvChgRslt?startDate={y}/01/01&endDate={y}/12/31&response=json",
}


def parse_corp(j):
    table = j if "data" in j else (j.get("tables") or [{}])[0]
    rows = table.get("data") or []
    if not rows:
        return {}
    f = table["fields"]
    ip, ir = (next((i for i, x in enumerate(f) if w in x), None) for w in ("收盤價", "參考價"))
    if ip is None or ir != ip + 1:
        raise RuntimeError("欄位格式改變")
    out = {}
    for r in rows:
        t = re.sub(r"\D", "", str(r[0]))   # 114/02/12 或 1140212
        prev, ref = num(r[ip]), num(r[ir])
        if len(t) == 7 and prev and ref:
            out.setdefault(f"{int(t[:3]) + 1911}-{t[3:5]}-{t[5:]}", {})[str(r[1]).strip()] = round(ref / prev, 6)
    return out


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
    jobs = [(m, url, lambda j, m=m: parse(m, j)) for m, (url, _, _) in SOURCES.items()] + [(m, url, parse_corp) for m, url in CORP.items()]
    for y in range(today.year - HISTORY_YEARS, today.year + 1):
        for name, url, fn in jobs:
            path = os.path.join(DIR if name in SOURCES else CORP_DIR, f"{name}_{y}.json")
            if read_json(path, {}).get("fetched", "") > f"{y}-12-31":
                continue
            try:
                write_json(path, {"fetched": today.isoformat(), "days": fn(http_get(url.format(y=y), timeout=90))})
            except Exception as e:  # noqa: BLE001
                log(f"⚠ 除權息／減資資料 {name} {y} 抓取失敗，沿用快取（{e}）")


def load(*folders):
    """{"div": 除權息, "corp": 減資與面額變更}，各為 {日期: {代號: 比例}}。folders 是額外的資料夾（longtest.py 用）。"""
    out = {"div": {}, "corp": {}}
    for kind, dirs in (("div", (DIR, *folders)), ("corp", (CORP_DIR, *folders))):
        for folder in dirs:
            for fn in sorted(os.listdir(folder)) if os.path.isdir(folder) else ():
                if fn.endswith(".json") and (fn[:-10] in CORP) == (kind == "corp"):
                    for d, m in read_json(os.path.join(folder, fn), {}).get("days", {}).items():
                        out[kind].setdefault(d, {}).update(m)
    return out
