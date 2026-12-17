"""消息面：鉅亨網台股新聞（近 3 天），依新聞附帶的股票代號對應個股，再用關鍵字計算利多/利空分數。"""
import html
import os
import time

from common import CONFIG_DIR, http_get, log, read_json

KEYWORDS = os.path.join(CONFIG_DIR, "news_keywords.json")
CATEGORIES = ["tw_stock", "headline"]


def _score(text, pos, neg):
    p = [k for k in pos if k in text]
    n = [k for k in neg if k in text]
    return len(p) - len(n), p, n


def fetch_news(days=3, max_pages=15):
    kw = read_json(KEYWORDS, {"positive": [], "negative": []})
    pos, neg = kw["positive"], kw["negative"]
    since = time.time() - days * 86400
    seen = set()
    by_stock = {}
    total = 0
    for cat in CATEGORIES:
        for page in range(1, max_pages + 1):
            try:
                j = http_get(f"https://api.cnyes.com/media/api/v1/newslist/category/{cat}?limit=30&page={page}")
            except Exception as e:  # noqa: BLE001
                log(f"⚠ 新聞抓取失敗 {cat} p{page}：{e}")
                break
            items = (j.get("items") or {}).get("data") or []
            if not items:
                break
            oldest = min(it.get("publishAt", 0) for it in items)
            for it in items:
                nid = it.get("newsId")
                if nid in seen or it.get("publishAt", 0) < since:
                    continue
                seen.add(nid)
                codes = [c for c in (it.get("stock") or []) if len(c) == 4 and c.isdigit()]
                if not codes:
                    continue
                total += 1
                title = html.unescape(it.get("title", ""))
                summary = html.unescape(it.get("summary", "") or "")
                s, p, n = _score(title + " " + summary, pos, neg)
                rec = {
                    "t": title,
                    "ts": it.get("publishAt"),
                    "url": f"https://news.cnyes.com/news/id/{nid}",
                    "s": s,
                    "kw": p + ["-" + x for x in n],
                }
                for c in codes:
                    by_stock.setdefault(c, []).append(rec)
            if oldest < since:
                break
    out = {}
    for c, lst in by_stock.items():
        lst.sort(key=lambda r: -r["ts"])
        out[c] = {"news_score": sum(r["s"] for r in lst), "news_count": len(lst), "news": lst[:8]}
    log(f"新聞：{total} 則有對應個股，涵蓋 {len(out)} 檔")
    return out
