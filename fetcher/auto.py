"""每天自動更新（只支援 Windows，用內建的「工作排程器」）。

用法（平常用 auto_on.bat、auto_off.bat 就好）：
  python auto.py on    開啟：平日 20:30 自動執行；電腦當時沒開，下次開機登入後補跑
  python auto.py off   關閉
  python auto.py run   由排程呼叫：在背景更新，過程寫到 data/auto.log
"""
import os
import re
import subprocess
import sys
import tempfile
import time
from datetime import datetime
from xml.sax.saxutils import escape

import holidays
from common import DATA_DIR, OUT_DIR, ROOT, ensure_dir

NAME = "tw-stock-picker"
AT = "20:30"
LOG = os.path.join(DATA_DIR, "auto.log")
MARK = os.path.join(DATA_DIR, "auto.on")   # 有這個檔案＝已開啟，網頁用來顯示
TRIES, WAIT = 4, 15 * 60   # 沒抓齊時隔 15 分鐘再試，最多 4 次
NO_WINDOW = 0x08000000     # CREATE_NO_WINDOW：更新時不跳出黑色視窗


def task_xml(python, script, root):
    days = "".join(f"<{d} />" for d in ("Monday", "Tuesday", "Wednesday", "Thursday", "Friday"))
    return f"""<?xml version="1.0" encoding="UTF-16"?>
<Task version="1.2" xmlns="http://schemas.microsoft.com/windows/2004/02/mit/task">
  <RegistrationInfo><Description>台股選股系統：平日晚上自動更新資料（用 auto_off.bat 關閉）</Description></RegistrationInfo>
  <Triggers><CalendarTrigger><StartBoundary>2026-01-01T{AT}:00</StartBoundary><Enabled>true</Enabled>
    <ScheduleByWeek><DaysOfWeek>{days}</DaysOfWeek><WeeksInterval>1</WeeksInterval></ScheduleByWeek></CalendarTrigger></Triggers>
  <Principals><Principal id="Author"><LogonType>InteractiveToken</LogonType><RunLevel>LeastPrivilege</RunLevel></Principal></Principals>
  <Settings>
    <MultipleInstancesPolicy>IgnoreNew</MultipleInstancesPolicy>
    <DisallowStartIfOnBatteries>false</DisallowStartIfOnBatteries>
    <StopIfGoingOnBatteries>false</StopIfGoingOnBatteries>
    <StartWhenAvailable>true</StartWhenAvailable>
    <ExecutionTimeLimit>PT3H</ExecutionTimeLimit>
  </Settings>
  <Actions Context="Author"><Exec><Command>{escape(python)}</Command><Arguments>"{escape(script)}" run</Arguments><WorkingDirectory>{escape(root)}</WorkingDirectory></Exec></Actions>
</Task>
"""


def schtasks(*args):
    r = subprocess.run(["schtasks", *args], capture_output=True, text=True, errors="replace", creationflags=NO_WINDOW)
    return r.returncode, (r.stdout + r.stderr).strip()


def on():
    fd, path = tempfile.mkstemp(suffix=".xml")
    os.close(fd)
    try:
        with open(path, "w", encoding="utf-16") as f:
            f.write(task_xml(os.path.join(os.path.dirname(sys.executable), "pythonw.exe"), os.path.abspath(__file__), ROOT))
        code, msg = schtasks("/Create", "/TN", NAME, "/XML", path, "/F")
    finally:
        os.remove(path)
    if code:
        print(f"✖ 開啟失敗：{msg}")
        return 1
    ensure_dir(DATA_DIR)
    with open(MARK, "w", encoding="utf-8") as f:
        f.write(AT)
    print(f"✔ 已開啟：平日 {AT} 自動更新。電腦當時沒開，下次開機登入後會補跑。")
    print("  更新時不會跳出視窗；結果記在 data\\auto.log。要關閉請雙擊 auto_off.bat。")
    return 0


def off():
    code, msg = schtasks("/Delete", "/TN", NAME, "/F")
    gone = code and schtasks("/Query", "/TN", NAME)[0]   # 本來就沒有這個排程，也算關閉成功
    if code and not gone:
        print(f"✖ 關閉失敗：{msg}")
        return 1
    if os.path.exists(MARK):
        os.remove(MARK)
    print("✔ 已關閉自動更新。之後請自己雙擊 update.bat。")
    return 0


def expected(now):
    """這個時間應該已經有的資料日；還沒收盤、或今天休市時不要求，回傳 None。"""
    return now.strftime("%Y-%m-%d") if now.hour >= 17 and not holidays.closed(now.date()) else None


def complete(head, want):
    """data.js 開頭的 meta 是否顯示行情和法人資料都到齊。"""
    got = re.search(r'"date":"(\d{4}-\d\d-\d\d)"', head)
    return bool(got) and '"chip_ok":true' in head and (not want or got[1] >= want)


def head_of(path, n=1000):
    if not os.path.exists(path):
        return ""
    with open(path, encoding="utf-8") as f:
        return f.read(n)


def trim(path, keep=400):
    """紀錄檔超過 1 MB 時只留最後幾百行。"""
    if os.path.exists(path) and os.path.getsize(path) > 1_000_000:
        with open(path, encoding="utf-8", errors="replace") as f:
            last = f.readlines()[-keep:]
        with open(path, "w", encoding="utf-8") as f:
            f.writelines(last)


def run(sleep=time.sleep):
    ensure_dir(DATA_DIR)
    trim(LOG)
    want = expected(datetime.now())
    python = os.path.join(os.path.dirname(sys.executable), "python.exe" if os.name == "nt" else "python")
    env = {**os.environ, "PYTHONIOENCODING": "utf-8"}
    with open(LOG, "a", encoding="utf-8") as f:
        def say(t):
            f.write(f"===== {datetime.now():%Y-%m-%d %H:%M:%S} {t}\n")
            f.flush()
        for i in range(1, TRIES + 1):
            say(f"自動更新，第 {i} 次")
            code = subprocess.call([python, os.path.join(ROOT, "fetcher", "main.py")], cwd=ROOT, env=env, stdin=subprocess.DEVNULL,
                                   stdout=f, stderr=subprocess.STDOUT, creationflags=NO_WINDOW if os.name == "nt" else 0)
            if code == 0 and complete(head_of(os.path.join(OUT_DIR, "data.js")), want):
                say("完成，資料已到齊")
                return 0
            say(f"更新失敗（代碼 {code}）" if code else "資料還沒到齊")
            if i < TRIES:
                sleep(WAIT)
        say("這次沒有抓齊，下次排程會再試；也可以自己執行 update.bat")
    return 1


def main():
    cmd = sys.argv[1] if len(sys.argv) > 1 else ""
    if cmd not in ("on", "off", "run"):
        print(__doc__)
        return 1
    if os.name != "nt" and cmd != "run":
        print("✖ 自動排程只支援 Windows。其他系統請自己設定排程執行 fetcher/auto.py run。")
        return 1
    return {"on": on, "off": off, "run": run}[cmd]()


if __name__ == "__main__":
    sys.exit(main())
