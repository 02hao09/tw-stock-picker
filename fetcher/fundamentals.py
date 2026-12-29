"""基本面：本益比/殖利率/淨值比（每日）、月營收（公開資訊觀測站，近 13 個月）、EPS 與毛利率（最新一季）。"""
import os
import re
from datetime import date

from common import HISTORY_YEARS, RAW_DIR, http_get, log, num, read_json, write_json

REV_DIR = os.path.join(RAW_DIR, "revenue")
HI_MONTHS, HI_MIN = 12, 6   # 營收新高：看近 12 個月，至少要有 6 個月資料（剛上市的不算）


# ---------------- 本益比 / 殖利率 / 淨值比 ----------------
def fetch_valuation(d):
    out = {}
    try:
        j = http_get("https://www.twse.com.tw/rwd/zh/afterTrading/BWIBBU_d?response=json"
                     f"&date={d:%Y%m%d}&selectType=ALL")
        if j.get("stat") == "OK":
            f = j["fields"]
            i_y, i_pe, i_pb = f.index("殖利率(%)"), f.index("本益比"), f.index("股價淨值比")
            for row in j["data"]:
                out[row[0].strip()] = {"pe": num(row[i_pe]), "yield": num(row[i_y]), "pb": num(row[i_pb])}
    except Exception as e:  # noqa: BLE001
        log(f"⚠ 上市本益比抓取失敗：{e}")
    try:
        j = http_get(f"https://www.tpex.org.tw/www/zh-tw/afterTrading/peQryDate?date={d:%Y/%m/%d}&response=json")
        t = (j.get("tables") or [{}])[0]
        f = t.get("fields") or []
        if f:
            i_pe, i_y, i_pb = f.index("本益比"), f.index("殖利率(%)"), f.index("股價淨值比")
            for row in t.get("data", []):
                out[row[0].strip()] = {"pe": num(row[i_pe]), "yield": num(row[i_y]), "pb": num(row[i_pb])}
    except Exception as e:  # noqa: BLE001
        log(f"⚠ 上櫃本益比抓取失敗：{e}")
    for v in out.values():          # 本益比 0 代表虧損/無意義
        if v["pe"] is not None and v["pe"] <= 0:
            v["pe"] = None
    return out


# ---------------- 月營收 ----------------
def _months_back(n):
    t = date.today()
    y, m = t.year, t.month
    out = []
    for _ in range(n):
        m -= 1
        if m == 0:
            y, m = y - 1, 12
        out.append((y, m))
    return out  # 新到舊


def _fetch_revenue_month(y, m):
    """回傳 {code: {rev, yoy, mom}}；若該月尚未公布回傳 None。"""
    out = {}
    for mk in ("sii", "otc"):
        for kind in (0, 1):  # 0 國內公司、1 國外公司（KY）
            url = f"https://mopsov.twse.com.tw/nas/t21/{mk}/t21sc03_{y - 1911}_{m}_{kind}.html"
            html = http_get(url, encoding="cp950", as_json=False)
            for code, _name, rest in re.findall(
                    r"<tr align=right><td align=center>(\w+)</td><td align=left>(.*?)</td>(.*?)</tr>", html, re.S):
                cells = [re.sub(r"<[^>]+>", "", c).strip() for c in re.findall(r"<td[^>]*>(.*?)</td>", rest, re.S | re.I)]
                if len(cells) < 5:
                    continue
                out[code] = {"rev": num(cells[0]), "mom": num(cells[3]), "yoy": num(cells[4])}
    return out or None


def rev_hi(revs):
    """最新月營收是近 12 個月最高的幾 %。revs：由舊到新的月營收，最後一個是最新月份，沒有資料的月份放 None。"""
    w = [x for x in revs[-HI_MONTHS:] if x is not None]
    if not revs or revs[-1] is None or len(w) < HI_MIN or max(w) <= 0:
        return None
    return round(revs[-1] / max(w) * 100, 1)


def fetch_revenue():
    # 抓 3 年供回測使用，再往前多抓一年才算得出回測初期的「近 12 個月最高」；連續年增月數只看最近 14 個月
    months = _months_back(HISTORY_YEARS * 12 + 14)
    history = {}  # (y,m) -> data
    for i, (y, m) in enumerate(months):
        path = os.path.join(REV_DIR, f"{y}{m:02d}.json")
        cached = read_json(path)
        # 最近兩個月可能還在陸續公布，每次重抓；更早的用快取。快取若是公布期間抓的（之後很久沒更新），也要重抓一次
        full = date(y + (m + 1) // 12, (m + 1) % 12 + 1, 1)   # 兩個月後的 1 日，當月營收一定已全部公布
        if cached and i >= 2 and date.fromtimestamp(os.path.getmtime(path)) >= full:
            if i < 14:
                history[(y, m)] = cached
            continue
        try:
            data = _fetch_revenue_month(y, m)
        except Exception as e:  # noqa: BLE001
            log(f"⚠ 月營收 {y}/{m} 抓取失敗：{e}")
            data = cached
        if data:
            write_json(path, data)
            if i < 14:
                history[(y, m)] = data
    if not history:
        return {}
    ordered = sorted(history.keys(), reverse=True)  # 新到舊
    out = {}
    codes = set().union(*[set(v.keys()) for v in history.values()])
    for code in codes:
        latest = next((k for k in ordered if code in history[k]), None)
        if latest is None:
            continue
        cur = history[latest][code]
        streak = 0
        for k in ordered[ordered.index(latest):]:
            v = history[k].get(code)
            if v and v["yoy"] is not None and v["yoy"] > 0:
                streak += 1
            else:
                break
        y, m = latest
        window = [((y * 12 + m - 1 - i) // 12, (y * 12 + m - 1 - i) % 12 + 1) for i in range(HI_MONTHS - 1, -1, -1)]
        out[code] = {
            "rev_hi": rev_hi([(history.get(k, {}).get(code) or {}).get("rev") for k in window]),
            "rev_month": f"{latest[0]}/{latest[1]:02d}",
            "rev_yoy": cur["yoy"],
            "rev_mom": cur["mom"],
            "rev_yoy_streak": streak,
        }
    log(f"月營收：{len(out)} 檔，最新月份 {ordered[0][0]}/{ordered[0][1]:02d}")
    return out


# ---------------- EPS / 毛利率（最新一季） ----------------
def fetch_eps_margin():
    out = {}

    def put(code, **kw):
        out.setdefault(code, {}).update({k: v for k, v in kw.items() if v is not None})

    try:
        for r in http_get("https://openapi.twse.com.tw/v1/opendata/t187ap14_L"):
            put(r["公司代號"], eps=num(r.get("基本每股盈餘(元)")), eps_q=f'{r.get("年度")}Q{r.get("季別")}')
        for r in http_get("https://openapi.twse.com.tw/v1/opendata/t187ap17_L"):
            put(r["公司代號"], gm=num(r.get("毛利率(%)(營業毛利)/(營業收入)")),
                opm=num(r.get("營業利益率(%)(營業利益)/(營業收入)")))
    except Exception as e:  # noqa: BLE001
        log(f"⚠ 上市 EPS/毛利率抓取失敗：{e}")
    try:
        for r in http_get("https://www.tpex.org.tw/openapi/v1/mopsfin_t187ap14_O"):
            put(r["SecuritiesCompanyCode"], eps=num(r.get("基本每股盈餘")), eps_q=f'{r.get("Year")}Q{r.get("季別")}')
        for r in http_get("https://www.tpex.org.tw/openapi/v1/mopsfin_187ap17_O"):
            put(r["SecuritiesCompanyCode"], gm=num(r.get("毛利率")), opm=num(r.get("營業利益率")))
    except Exception as e:  # noqa: BLE001
        log(f"⚠ 上櫃 EPS/毛利率抓取失敗：{e}")
    log(f"EPS/毛利率：{len(out)} 檔")
    return out

# ---------------- 處置股 ----------------
def fetch_disposition(d):
    """d 日之後仍在處置中的股票 {代號: {from, to, every}}；every 為撮合間隔（分鐘，原文）。抓取失敗回傳 None。"""
    out = {}

    def put(code, period, text):
        t = [f"{int(y) + 1911}-{m}-{x}" for y, m, x in re.findall(r"(\d{3})/?(\d{2})/?(\d{2})", period or "")]
        if len(t) != 2 or t[1] <= d.isoformat():   # 到今天為止的處置，下個交易日已恢復正常
            return
        k = re.search(r"約每\s*(.{1,4}?)\s*分鐘", text or "")
        if code not in out or t[1] > out[code]["to"]:
            out[code] = {"from": t[0], "to": t[1], "every": k.group(1) if k else None}

    try:
        for r in http_get("https://openapi.twse.com.tw/v1/announcement/punish", retries=2):
            put(r["Code"], r["DispositionPeriod"], r["Detail"])
        for r in http_get("https://www.tpex.org.tw/openapi/v1/tpex_disposal_information", retries=2):
            put(r["SecuritiesCompanyCode"], r["DispositionPeriod"], r["DisposalCondition"])
    except Exception as e:  # noqa: BLE001
        log(f"⚠ 處置股名單抓取失敗，網頁不會標示處置股：{e}")
        return None
    return out
