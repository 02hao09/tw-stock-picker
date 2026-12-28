"""update.bat 的啟動程式：建立 .venv、安裝套件，再執行 main.py。

只用標準函式庫，讓系統上任何 Python 3.9+ 都能執行。
（中文訊息放在這裡而不是 update.bat，因為 cmd 讀取 UTF-8 中文批次檔時會解析錯誤。）
"""
import os
import subprocess
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
VENV = os.path.join(ROOT, ".venv")
VENV_PY = os.path.join(VENV, "Scripts", "python.exe") if os.name == "nt" else os.path.join(VENV, "bin", "python")
REQ = os.path.join(ROOT, "requirements.txt")
MAIN = os.path.join(ROOT, "fetcher", "main.py")
MINUTE = os.path.join(ROOT, "fetcher", "minute.py")


def deps_ok():
    if not os.path.exists(VENV_PY):
        return False
    return subprocess.call([VENV_PY, "-c", "import requests, pandas, numpy"],
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL) == 0


def start_minute():
    """在背景啟動分 K 小服務（已經在執行的話它會自己結束）。"""
    exe = os.path.join(VENV, "Scripts", "pythonw.exe") if os.name == "nt" else VENV_PY
    flags = 0x00000008 | 0x00000200 if os.name == "nt" else 0   # DETACHED_PROCESS | CREATE_NEW_PROCESS_GROUP
    try:
        subprocess.Popen([exe, MINUTE], cwd=ROOT, creationflags=flags, close_fds=True,
                         stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    except OSError as e:
        print(f"⚠ 分 K 服務沒有啟動（{e}），其他功能不受影響")


def main():
    if sys.version_info < (3, 9):
        print(f"✖ 需要 Python 3.9 以上，目前是 {sys.version.split()[0]}")
        return 1
    if not deps_ok():
        print("[首次執行] 建立 Python 環境並安裝套件，約需 1~3 分鐘…")
        if not os.path.exists(VENV_PY):
            if subprocess.call([sys.executable, "-m", "venv", VENV]) != 0:
                print("✖ 建立 Python 環境失敗")
                return 1
        if subprocess.call([VENV_PY, "-m", "pip", "install", "-q", "--disable-pip-version-check", "-r", REQ]) != 0:
            print("✖ 套件安裝失敗，請確認網路連線後重試")
            return 1
        print("✔ 環境建立完成")

    print("============================================")
    print(" 台股選股系統 資料更新")
    print(" 建議在交易日 16:30 以後執行（三大法人資料公布後）")
    print(" 第一次執行會補抓 3 年歷史，約 40 分鐘；中斷後重跑會接續")
    print("============================================")
    code = subprocess.call([VENV_PY, MAIN, *sys.argv[1:]])
    if code != 0:
        print("\n更新失敗，請查看上方訊息。")
    else:
        start_minute()
        print("\n更新完成，開啟 index.html …")
    return code


if __name__ == "__main__":
    sys.exit(main())
