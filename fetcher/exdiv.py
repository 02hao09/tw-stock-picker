"""除權除息、減資與面額變更（股票分割）的官方參考價，用來還原 K 線。

每筆存成比例 = 減除股利參考價 ÷ 除權息前收盤價。用「減除股利參考價」而不是「除權息參考價」，
因為現金增資不是發股利，除權日開盤基準也不會因此下調。
減資、面額變更存成 恢復買賣參考價 ÷ 停止買賣前收盤價。
另外存一份 info（每股發多少現金、1 股變幾股），給網頁「我的持股」提醒股利入帳與股數變動用，不影響還原。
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


def _date(x):
    """115年01月06日、115/01/05、1150112 → 2026-01-06"""
    t = re.sub(r"\D", "", str(x))
    return f"{int(t[:3]) + 1911}-{t[3:5]}-{t[5:]}" if len(t) == 7 else None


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
    if market == "twse" and "fields" not in j and "沒有符合條件" in str(j.get("stat")):
        return {}   # 年初還沒有任何公司除權息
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


def info(name, j):
    """{日期: {代號: [種類, 每股現金, 1 股變幾股]}}；官方表格看不出來的填 None，由使用者照券商通知填。"""
    table = j if "data" in j else (j.get("tables") or [{}])[0]
    out = {}
    for r in table.get("data") or []:
        d, code, cash, k = _date(r[0]), str(r[1]).strip(), 0, 1
        if not d or not re.fullmatch(r"\d{4}", code):
            continue
        if name in SOURCES:
            _, ip, ir = SOURCES[name]
            prev, ref = num(r[ip]), num(r[ir])
            if not (prev and ref and ref < prev):   # 只有現金增資，沒有發股利
                continue
            if name == "tpex":
                cash, k = num(r[13]) or 0, 1 + (num(r[14]) or 0) / 1000
            elif r[6] == "息":
                cash = num(r[5])
            elif r[6] == "權":
                k = prev / (prev - num(r[5])) if num(r[4]) == ref else prev / ref   # 同時有現金增資時，權值不只是配股
            else:
                cash = k = None
            kind = "權息" if cash is None or (cash and k > 1) else "息" if cash else "權"
        else:
            ip = next(i for i, x in enumerate(table["fields"]) if "收盤價" in x)
            prev, ref, detail = num(r[ip]), num(r[ip + 1]), str(r[-1])
            if not (prev and ref):
                continue
            kind, k = "減資" if name.endswith("_cut") else "分割", prev / ref
            got = lambda w: re.search(w + r"[^<]*</th><td>([\d.,]+)", detail)
            if got("換發新股票"):
                k = num(got("換發新股票").group(1)) / 1000
                cash = num(got("退還股款").group(1)) if got("退還股款") else None
            elif got("換股率"):
                k = num(got("換股率").group(1))
            elif kind == "減資" and "彌補虧損" not in r:   # 有退還股款，上市的表格沒列金額
                cash = k = None
            elif kind == "分割":   # 參考價只到小數兩位，還原成整數倍
                k = next((x for n in range(2, 101) for x in (n, 1 / n) if abs(prev / x - ref) < 0.0051), k)
        out.setdefault(d, {})[code] = [kind, cash and round(cash, 6), k and round(k, 6)]
    return out


def refresh():
    """今年每次重抓；往年抓過一次完整的就用快取（去年的缺 info 時補抓一次）。"""
    today = date.today()
    jobs = [(m, url, lambda j, m=m: parse(m, j)) for m, (url, _, _) in SOURCES.items()] + [(m, url, parse_corp) for m, url in CORP.items()]
    for y in range(today.year - HISTORY_YEARS, today.year + 1):
        for name, url, fn in jobs:
            path = os.path.join(DIR if name in SOURCES else CORP_DIR, f"{name}_{y}.json")
            old = read_json(path, {})
            if old.get("fetched", "") > f"{y}-12-31" and ("info" in old or y < today.year - 1):
                continue
            try:
                j = http_get(url.format(y=y), timeout=90)
                days = fn(j)
                if old.get("days") and not days:
                    raise RuntimeError("官方回傳空白")
                write_json(path, {"fetched": today.isoformat(), "days": days, "info": info(name, j)})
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


def events(since, until, codes):
    """since～until 之間的除權息、減資與分割：{代號: [[日期, 種類, 每股現金, 1 股變幾股], ...]}，舊到新。"""
    out = {}
    for folder in (DIR, CORP_DIR):
        for fn in sorted(os.listdir(folder)) if os.path.isdir(folder) else ():
            for d, m in (read_json(os.path.join(folder, fn), {}).get("info") or {}).items() if fn.endswith(".json") else ():
                if since <= d <= until:
                    for code, x in m.items():
                        if code in codes:
                            out.setdefault(code, []).append([d, *x])
    return {c: sorted(v, key=lambda x: x[0]) for c, v in out.items()}
