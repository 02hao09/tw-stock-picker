"""股票清單與官方產業別（來源：證交所 ISIN 公告頁）。只保留普通股（CFI=ESVUFR；TPK-KY 是 ESVTFR）。"""
import os
import re

from common import RAW_DIR, http_get, log, read_json, write_json

URLS = {
    "上市": "https://isin.twse.com.tw/isin/C_public.jsp?strMode=2",
    "上櫃": "https://isin.twse.com.tw/isin/C_public.jsp?strMode=4",
}
CACHE = os.path.join(RAW_DIR, "universe.json")


def fetch_universe():
    stocks = {}
    for market, url in URLS.items():
        html = http_get(url, encoding="cp950", as_json=False)
        rows = re.findall(r"<tr>(.*?)</tr>", html, flags=re.S)
        for row in rows:
            cells = [re.sub(r"<[^>]+>", "", c).strip()
                     for c in re.findall(r"<td[^>]*>(.*?)</td>", row, flags=re.S)]
            if len(cells) < 6 or cells[5] not in ("ESVUFR", "ESVTFR"):
                continue
            m = re.match(r"^(\w+)\s+(.+)$", cells[0].replace("　", " "))
            if not m:
                continue
            code, name = m.group(1), m.group(2).strip()
            if not re.fullmatch(r"\d{4}", code):
                continue
            stocks[code] = {
                "code": code,
                "name": name,
                "market": market,
                "industry": cells[4] or "其他",
            }
    if len(stocks) < 1000:
        raise RuntimeError(f"股票清單數量異常：{len(stocks)}")
    write_json(CACHE, stocks)
    log(f"股票清單：{len(stocks)} 檔（上市＋上櫃普通股）")
    return stocks


def load_universe(refresh=True):
    if refresh:
        try:
            return fetch_universe()
        except Exception as e:  # noqa: BLE001
            log(f"⚠ 股票清單更新失敗，改用快取：{e}")
    data = read_json(CACHE)
    if not data:
        raise RuntimeError("沒有股票清單快取，請確認網路後重試")
    return data
