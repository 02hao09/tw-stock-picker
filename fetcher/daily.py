"""逐日抓取全市場：日 K（OHLCV）與三大法人買賣超。每日每市場一個快取檔，可中斷續跑。"""
import os
import threading
from datetime import date

from common import RAW_DIR, http_get, is_final_for_cache, log, num, read_json, write_json

PRICE_DIR = os.path.join(RAW_DIR, "price")
CHIP_DIR = os.path.join(RAW_DIR, "chip")


def _roc(d):
    return f"{d.year - 1911}/{d.month:02d}/{d.day:02d}"


def _check_roc_date(table_date, d):
    return (table_date or "").strip() == _roc(d)


# ---------------- 日 K ----------------
def fetch_price_twse(d):
    url = ("https://www.twse.com.tw/exchangeReport/MI_INDEX?response=json"
           f"&date={d:%Y%m%d}&type=ALLBUT0999")
    j = http_get(url)
    if j.get("stat") != "OK" and "tables" not in j:
        return None
    if j.get("date") and j["date"] != f"{d:%Y%m%d}":
        return None
    for t in j.get("tables", []):
        f = t.get("fields") or []
        if f and f[0] == "證券代號" and "收盤價" in f:
            idx = {k: f.index(k) for k in ("證券代號", "成交股數", "成交金額", "開盤價", "最高價", "最低價", "收盤價")}
            out = {}
            for row in t.get("data", []):
                code = row[idx["證券代號"]].strip()
                if len(code) != 4 or not code.isdigit():
                    continue
                o, h, l, c = (num(row[idx[k]]) for k in ("開盤價", "最高價", "最低價", "收盤價"))
                v, a = num(row[idx["成交股數"]]), num(row[idx["成交金額"]])
                out[code] = [o, h, l, c, v or 0, a or 0]
            return out or None
    return None


def fetch_price_tpex(d):
    url = f"https://www.tpex.org.tw/www/zh-tw/afterTrading/otc?date={d:%Y/%m/%d}&type=EW&response=json"
    j = http_get(url)
    tables = j.get("tables") or []
    if not tables or not tables[0].get("data"):
        return None
    t = tables[0]
    if not _check_roc_date(t.get("date"), d):
        return None
    out = {}
    for row in t["data"]:
        code = row[0].strip()
        if len(code) != 4 or not code.isdigit():
            continue
        c, o, h, l = num(row[2]), num(row[4]), num(row[5]), num(row[6])
        v, a = num(row[7]), num(row[8])
        out[code] = [o, h, l, c, v or 0, a or 0]
    return out or None


# ---------------- 三大法人（股數）：[外資, 投信, 自營商, 合計] ----------------
def fetch_chip_twse(d):
    url = ("https://www.twse.com.tw/rwd/zh/fund/T86?response=json"
           f"&date={d:%Y%m%d}&selectType=ALLBUT0999")
    j = http_get(url)
    if j.get("stat") != "OK" or not j.get("data"):
        return None
    if j.get("date") and j["date"] != f"{d:%Y%m%d}":
        return None
    f = j["fields"]
    i_f1 = f.index("外陸資買賣超股數(不含外資自營商)")
    i_f2 = f.index("外資自營商買賣超股數") if "外資自營商買賣超股數" in f else None
    i_t = f.index("投信買賣超股數")
    i_d = f.index("自營商買賣超股數")
    i_all = f.index("三大法人買賣超股數")
    out = {}
    for row in j["data"]:
        code = row[0].strip()
        if len(code) != 4 or not code.isdigit():
            continue
        fo = (num(row[i_f1]) or 0) + ((num(row[i_f2]) or 0) if i_f2 is not None else 0)
        out[code] = [fo, num(row[i_t]) or 0, num(row[i_d]) or 0, num(row[i_all]) or 0]
    return out or None


def fetch_chip_tpex(d):
    url = ("https://www.tpex.org.tw/www/zh-tw/insti/dailyTrade?type=Daily&sect=EW"
           f"&date={d:%Y/%m/%d}&response=json")
    j = http_get(url)
    tables = j.get("tables") or []
    if not tables or not tables[0].get("data"):
        return None
    t = tables[0]
    if not _check_roc_date(t.get("date"), d):
        return None
    out = {}
    for row in t["data"]:
        code = row[0].strip()
        if len(code) != 4 or not code.isdigit() or len(row) < 24:
            continue
        # 欄位：外資(不含自營)3、外資自營3、外資合計3、投信3、自營(自行)3、自營(避險)3、自營合計3、三大合計
        out[code] = [num(row[10]) or 0, num(row[13]) or 0, num(row[22]) or 0, num(row[23]) or 0]
    return out or None


JOBS = {
    ("price", "twse"): (PRICE_DIR, fetch_price_twse),
    ("price", "tpex"): (PRICE_DIR, fetch_price_tpex),
    ("chip", "twse"): (CHIP_DIR, fetch_chip_twse),
    ("chip", "tpex"): (CHIP_DIR, fetch_chip_tpex),
}


def cache_path(kind, market, d):
    folder = JOBS[(kind, market)][0]
    return os.path.join(folder, f"{d:%Y%m%d}_{market}.json")


def _run_queue(kind, market, dates, progress):
    folder, fn = JOBS[(kind, market)]
    todo = [d for d in dates if not os.path.exists(cache_path(kind, market, d))]
    total = len(todo)
    for i, d in enumerate(todo, 1):
        try:
            data = fn(d)
        except Exception as e:  # noqa: BLE001
            log(f"⚠ {kind}/{market} {d} 失敗（下次會重試）：{e}")
            continue
        if data:
            write_json(cache_path(kind, market, d), data)
        elif is_final_for_cache(d):
            write_json(cache_path(kind, market, d), {})  # 休市日：記下來，不再重抓
        if i % 20 == 0 or i == total:
            progress(f"{kind}/{market} {i}/{total}（{d}）")


def sync(kind, dates):
    """上市、上櫃兩個網站各一條執行緒並行抓。"""
    def progress(msg):
        log(f"  進度 {msg}")
    threads = [threading.Thread(target=_run_queue, args=(kind, m, dates, progress)) for m in ("twse", "tpex")]
    for t in threads:
        t.start()
    for t in threads:
        t.join()


def load(kind, dates):
    """回傳 {date: {code: [...]}}，只含上市、上櫃都已取得且有交易的日期（舊到新）。"""
    out = {}
    for d in sorted(dates):
        parts = [read_json(cache_path(kind, m, d)) for m in ("twse", "tpex")]
        # 兩個市場都要有快取（含休市標記）才採用，避免某一邊抓失敗時被補成假的平盤 K 棒
        if any(p is None for p in parts) or not any(parts):
            continue
        merged = {}
        for p in parts:
            merged.update(p)
        out[d] = merged
    return out


def today():
    return date.today()
