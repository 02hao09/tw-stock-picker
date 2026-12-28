"""分 K 小服務：網頁點「1分／5分／15分／30分／60分」時，向 Yahoo 抓資料。

瀏覽器不能直接讀 Yahoo（跨網域限制），所以在本機開一個只有這台電腦連得到的服務轉接。
由 update.bat／open.bat 在背景啟動，8 小時沒人使用就自動結束。

單獨測試：python fetcher/minute.py 2330 TW 5
"""
import json
import re
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

import requests

from common import HEADERS

PORT = 18917                 # 要和 assets/app.js 的 MIN_URL 相同
IDLE = 8 * 3600
LOCAL = ("null", "file://")   # 用檔案開啟的網頁，瀏覽器送出的來源標頭（依瀏覽器設定而不同）
KEEP = 30                    # 同一檔 30 秒內重複查詢用快取
TZ = 8 * 3600                # K 線圖把時間當 UTC 顯示，先加 8 小時就會顯示台灣時間
URL = "https://query1.finance.yahoo.com/v8/finance/chart/{}.{}?interval={}m&range={}"
RANGE = {1: "5d", 5: "1mo", 15: "60d", 30: "60d", 60: "6mo"}   # 每種週期抓多長（1 分 K 最多只給幾天）

_cache = {}
_last = time.time()


def parse(js, iv=1):
    """Yahoo 回應 → [[時間, 開, 高, 低, 收, 張], ...]；沒成交的略過，盤中多出來的最新報價併進所屬的那根。"""
    res = js["chart"]["result"][0]
    q = res["indicators"]["quote"][0]
    rows = {}
    for t, o, h, l, c, v in zip(res.get("timestamp") or [], q.get("open") or [], q.get("high") or [],
                                q.get("low") or [], q.get("close") or [], q.get("volume") or []):
        if None in (o, h, l, c):
            continue
        k = t // (iv * 60) * (iv * 60) + TZ
        o, h, l, c, v = [round(x, 2) for x in (o, h, l, c)] + [round((v or 0) / 1000, 3)]
        p = rows.get(k)
        rows[k] = [p[0], max(p[1], h), min(p[2], l), c, round(p[4] + v, 3)] if p else [o, h, l, c, v]
    return [[t, *rows[t]] for t in sorted(rows)]


def fetch(code, mkt, iv=1):
    hit = _cache.get((code, mkt, iv))
    if hit and time.time() - hit[0] < KEEP:
        return hit[1]
    r = requests.get(URL.format(code, mkt, iv, RANGE[iv]), headers=HEADERS, timeout=15)
    r.raise_for_status()
    rows = parse(r.json(), iv)
    _cache[(code, mkt, iv)] = (time.time(), rows)
    return rows


class Handler(BaseHTTPRequestHandler):
    def do_GET(self):  # noqa: N802
        global _last
        _last = time.time()
        u = urlparse(self.path)
        q = {k: v[0] for k, v in parse_qs(u.query).items()}
        code, mkt, iv = q.get("code", ""), q.get("m", ""), q.get("iv", "")
        if self.headers.get("Origin", "null") not in LOCAL:    # 只給直接用檔案開啟的 index.html
            return self.reply(403, {"error": "origin"})
        if u.path != "/min" or not re.fullmatch(r"[0-9A-Z]{4,6}", code) or mkt not in ("TW", "TWO") or iv not in map(str, RANGE):
            return self.reply(404, {"error": "not found"})
        try:
            rows = fetch(code, mkt, int(iv))
        except (requests.RequestException, KeyError, TypeError, IndexError, ValueError) as e:
            return self.reply(502, {"error": type(e).__name__})
        self.reply(200, {"rows": rows})

    def reply(self, status, obj):
        body = json.dumps(obj, separators=(",", ":")).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Access-Control-Allow-Origin", self.headers.get("Origin") if self.headers.get("Origin") in LOCAL else "null")
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *a):   # 背景執行沒有視窗可以印
        pass


class Server(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = False  # Windows 上設 True 會讓兩個服務同時佔用同一個埠


def main():
    try:
        srv = Server(("127.0.0.1", PORT), Handler)
    except OSError:
        return                   # 已經有一個在執行

    def watch():
        while time.time() - _last < IDLE:
            time.sleep(60)
        srv.shutdown()

    threading.Thread(target=watch, daemon=True).start()
    srv.serve_forever()


if __name__ == "__main__":
    if len(sys.argv) == 4:
        got = fetch(sys.argv[1], sys.argv[2], int(sys.argv[3]))
        print(len(got), "根", got[:1], got[-1:])
    else:
        main()
