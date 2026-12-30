"""共用工具：路徑、HTTP（含節流與重試）、日期、數字解析。"""
import json
import os
import re
import sys
import threading
import time
from datetime import date, datetime, timedelta

import requests

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CONFIG_DIR = os.path.join(ROOT, "config")
DATA_DIR = os.path.join(ROOT, "data")
RAW_DIR = os.path.join(DATA_DIR, "raw")
OUT_DIR = os.path.join(DATA_DIR, "out")

HISTORY_YEARS = 3          # 價格歷史長度（Q15：3 年）
CHIP_DAYS = 760            # 法人資料歷史長度（約 3 年，供回測分「樣本外／調規則期間」兩段驗證）

HEADERS = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64)"}

# 每個網站各自節流，避免被證交所封鎖（證交所約 3 次/5 秒會擋）
_MIN_INTERVAL = {
    "www.twse.com.tw": 2.2,
    "www.tpex.org.tw": 1.2,
    "mopsov.twse.com.tw": 1.5,
}
_last_call = {}
_lock = threading.Lock()
_session = requests.Session()
_session.headers.update(HEADERS)


if hasattr(sys.stdout, "reconfigure"):   # 輸出被導向檔案時可能是 cp950，印不出 ⚠ 這類符號也不要中斷程式
    sys.stdout.reconfigure(errors="replace")


def log(msg):
    print(f"[{datetime.now():%H:%M:%S}] {msg}", flush=True)


def _throttle(url):
    host = re.sub(r"^https?://([^/]+).*$", r"\1", url)
    gap = _MIN_INTERVAL.get(host, 0.5)
    while True:
        with _lock:
            now = time.time()
            wait = _last_call.get(host, 0) + gap - now
            if wait <= 0:
                _last_call[host] = now
                return
        time.sleep(wait)


def http_get(url, encoding=None, as_json=True, retries=4, timeout=40):
    last_err = None
    for attempt in range(retries):
        _throttle(url)
        try:
            r = _session.get(url, timeout=timeout)
            if r.status_code != 200:
                raise RuntimeError(f"HTTP {r.status_code}")
            if encoding:
                r.encoding = encoding
            if as_json:
                return r.json()
            return r.text
        except Exception as e:  # noqa: BLE001
            last_err = e
            # 被擋時多等一下
            time.sleep(5 * (attempt + 1))
    raise RuntimeError(f"抓取失敗 {url}: {last_err}")


def ensure_dir(path):
    os.makedirs(path, exist_ok=True)
    return path


def update_lock():
    """同一時間只讓一個更新執行：自動更新和 update.bat 撞在一起時，後來的等前一個結束。

    回傳的檔案物件要留著，程式結束（或當掉）時系統會自動解鎖。"""
    f = open(os.path.join(ensure_dir(DATA_DIR), "update.lock"), "a+b")
    told = False
    while True:
        try:
            if os.name == "nt":
                import msvcrt
                f.seek(0)
                msvcrt.locking(f.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
            return f
        except OSError:
            if not told:
                log("另一個更新正在執行，等它結束再開始…")
                told = True
            time.sleep(1)


def read_json(path, default=None):
    if not os.path.exists(path):
        return default
    with open(path, encoding="utf-8") as f:
        return json.load(f)


def write_text(path, text):
    """先寫暫存檔再取代，中途中斷也不會留下半個檔案。

    Windows 上防毒或索引程式會短暫鎖住剛寫好的檔案，遇到時等一下再試（最多約 10 秒）。"""
    ensure_dir(os.path.dirname(path))
    tmp = path + ".tmp"
    for attempt in range(10):
        try:
            with open(tmp, "w", encoding="utf-8") as f:
                f.write(text)
            os.replace(tmp, path)
            return
        except PermissionError:
            if attempt == 9:
                raise
            time.sleep(0.2 * (attempt + 1))


def write_json(path, obj):
    write_text(path, json.dumps(obj, ensure_ascii=False, separators=(",", ":")))


def write_js(path, var_name, obj):
    """輸出成 window.X = {...}; 讓 HTML 用 file:// 開啟也能載入（不受 CORS 限制）。"""
    write_text(path, f"window.{var_name}={json.dumps(obj, ensure_ascii=False, separators=(',', ':'))};\n")


def num(s):
    """把 '1,234.5'、'--'、'X0.00'、' 12 ' 之類轉成 float，失敗回傳 None。"""
    if s is None:
        return None
    if isinstance(s, (int, float)):
        return float(s)
    s = re.sub(r"<[^>]+>", "", str(s)).replace(",", "").strip()
    if s in ("", "--", "---", "-", "N/A", "除權息", "除權", "除息"):
        return None
    try:
        return float(s)
    except ValueError:
        return None


def weekdays_back(n_days, end=None):
    """從 end 往回 n_days 個日曆天內的所有平日（新到舊）。"""
    end = end or date.today()
    out = []
    d = end
    stop = end - timedelta(days=n_days)
    while d >= stop:
        if d.weekday() < 5:
            out.append(d)
        d -= timedelta(days=1)
    return out
