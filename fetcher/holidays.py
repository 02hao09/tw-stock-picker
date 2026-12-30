"""台股休市日（證交所公開日曆），用來判斷「這週／這個月是否已經沒有交易日」。"""
import os
from datetime import date, datetime, timedelta

from common import RAW_DIR, http_get, log, read_json, write_json

_PATH = os.path.join(RAW_DIR, "holidays.json")
_URL = "https://www.twse.com.tw/rwd/zh/holidaySchedule/holidaySchedule?date={y}0101&response=json"
_days = None


def refresh():
    """重抓今年的日曆（7 天內抓過就不用）；明年的 12 月才公布，抓得到就存。失敗時沿用快取。"""
    global _days
    cache = read_json(_PATH, {})
    today = date.today()
    years = [today.year] + ([today.year + 1] if today.month == 12 else [])
    if all(str(y) in cache for y in years) and (today - date.fromtimestamp(os.path.getmtime(_PATH))).days < 7:
        return
    for y in years:
        try:
            j = http_get(_URL.format(y=y), retries=2)
            if j.get("stat") != "ok" or j.get("queryYear") != y:
                continue
            # 日曆裡夾雜「春節前最後交易日」「開始交易日」，那幾天有開市
            cache[str(y)] = sorted({r[0] for r in j["data"] if "開始交易日" not in r[1] and "最後交易日" not in r[1]})
        except Exception as e:  # noqa: BLE001
            log(f"休市日曆 {y} 抓取失敗，沿用快取（{e}）")
    write_json(_PATH, cache)
    _days = None


def closed(d):
    global _days
    if _days is None:
        _days = {x for v in read_json(_PATH, {}).values() for x in v}
    return d.weekday() >= 5 or d.strftime("%Y-%m-%d") in _days


def week_done(last, now=None):
    """last（最後一筆資料日）是否為該週最後一個交易日。週五或之前遇到臨時停市時，到了週六也視為結束。"""
    last = date(last.year, last.month, last.day)
    sat = last + timedelta(days=5 - last.weekday())
    if (now or datetime.now()).date() >= sat:
        return True
    return all(closed(last + timedelta(days=i)) for i in range(1, (sat - last).days))


def week_last(last):
    """last 所在那週的最後一個交易日（依日曆）。"""
    d = date(last.year, last.month, last.day)
    fri = d + timedelta(days=4 - d.weekday())
    while fri > d and closed(fri):
        fri -= timedelta(days=1)
    return fri


BIWEEK = date(2026, 12, 28)   # 每兩週換股：這一週是換股週，之後每隔一週一次。改了會讓實盤追蹤的成績跟著變，不要改


def biweek_on(d):
    """d 所在那週是不是「每兩週換股」的換股週。"""
    d = date(d.year, d.month, d.day)
    return ((d - timedelta(days=d.weekday()) - BIWEEK).days // 7) % 2 == 0


def biweek_next(last, now=None):
    """last（最後一筆資料日）之後，下一個「每兩週換股」的決定日；整週休市就再順延兩週。"""
    if biweek_on(last) and not week_done(last, now):
        return week_last(last)
    d = date(last.year, last.month, last.day)
    d += timedelta(days=(14 if biweek_on(d) else 7) - d.weekday())
    while closed(week_last(d)):
        d += timedelta(days=14)
    return week_last(d)


def next_sessions(last, n=10):
    """last 之後的 n 個交易日（依日曆），網頁用來判斷資料是不是過期。"""
    d, out = date(last.year, last.month, last.day), []
    while len(out) < n:
        d += timedelta(days=1)
        if not closed(d):
            out.append(d.strftime("%Y-%m-%d"))
    return out


def month_last(d):
    """d 所在月份的最後一個交易日（依日曆）。"""
    d = date(d.year + d.month // 12, d.month % 12 + 1, 1) - timedelta(days=1)
    while closed(d):
        d -= timedelta(days=1)
    return d


def month_check(last):
    """0050／正2 每月檢查一次：最後一筆資料日之後，下一個檢查日（該月最後一個交易日）。"""
    if not month_done(last):
        return month_last(last)
    return month_last(date(last.year + last.month // 12, last.month % 12 + 1, 1))


def month_done(last):
    d = date(last.year, last.month, last.day) + timedelta(days=1)
    while d.month == last.month:
        if not closed(d):
            return False
        d += timedelta(days=1)
    return True
