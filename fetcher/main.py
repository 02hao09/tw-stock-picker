"""每日更新主程式：抓資料 → 計算 → 輸出給 index.html 使用的 data/out/*.js。

用法：
  python main.py               完整更新（第一次會補抓 3 年歷史，約 40 分鐘，可中斷後續跑）
  python main.py --skip-fetch  不抓新資料，只用快取重新計算（調整規則後使用）
"""
import argparse
import json
import os
import sys
import time
from concurrent.futures import ThreadPoolExecutor

import pandas as pd

import analyze
import auto
import daily
import exdiv
import fundamentals
import longtest
import holidays
import lev
import news as news_mod
import track
from common import CHIP_DAYS, CONFIG_DIR, HISTORY_YEARS, OUT_DIR, RAW_DIR, log, read_json, update_lock, weekdays_back, write_js, write_json, write_text
from universe import load_universe


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--skip-fetch", action="store_true")
    args = ap.parse_args()
    lock = update_lock()  # noqa: F841  執行期間要一直拿著
    t0 = time.time()

    # 不同網站同時抓；同一網站的間隔由 common.http_get 統一控制，不會因此變密集
    pool = ThreadPoolExecutor(8)
    if not args.skip_fetch:
        holidays.refresh()   # 抓行情時要用來判斷休市日
        log("同步行情、法人、除權息、基本面與新聞…（第一次執行會比較久）")
        jobs = {k: pool.submit(fn) for k, fn in (("exdiv", exdiv.refresh), ("revenue", fundamentals.fetch_revenue),
                                                 ("epsm", fundamentals.fetch_eps_margin), ("news", news_mod.fetch_news), ("lev", lev.refresh))}
    universe_job = pool.submit(load_universe, refresh=not args.skip_fetch)
    concepts = read_json(os.path.join(CONFIG_DIR, "concepts.json"), {})

    price_dates = weekdays_back(365 * HISTORY_YEARS + 10)
    chip_dates = weekdays_back(int(CHIP_DAYS * 7 / 5) + 20)
    sync_job = pool.submit(lambda: (daily.sync("price", price_dates), daily.sync("chip", chip_dates))) if not args.skip_fetch else None

    # 等網路的同時先讀舊的快取，抓完後只補讀有變動的日期
    price, chip = daily.load("price", price_dates), daily.load("chip", chip_dates)
    if sync_job:
        for old, kind, days in zip((price, chip), ("price", "chip"), sync_job.result()):
            for d in days:
                old.pop(d, None)
            old.update(daily.load(kind, days))
        jobs["exdiv"].result()
    universe = universe_job.result()
    if len(price) < 60:
        log("✖ 價格資料不足 60 個交易日，請再執行一次 update.bat 補抓")
        sys.exit(1)
    ex = exdiv.load()
    if not ex["div"]:
        log("⚠ 沒有除權息資料，K 線不會還原權息；請執行一次 update.bat（不加 --skip-fetch）")
    P = analyze.build_price_panel(price, ex)
    C = analyze.build_chip_panel(chip, P["c"].index, list(P["c"].columns))
    last_date = P["c"].index[-1].date()
    log(f"還原除權息 {P['div_events']} 次、股票分割／減資等價格斷層 {P['adj_events']} 次")
    guess = [x for x in P["guess"] if x[0] >= P["c"].index[-20].strftime("%Y-%m-%d")]
    if guess:
        log(f"⚠ 最近一個月有股票價格大幅跳空但查不到官方公告，用開盤價推估還原：{guess}")
    log(f"價格資料 {len(P['c'])} 個交易日（{P['c'].index[0].date()} ~ {last_date}），法人資料 {len(C['all'])} 日")

    fund_cache = os.path.join(RAW_DIR, "fundamentals.json")
    if args.skip_fetch:
        f = read_json(fund_cache, {})
        valuation, revenue, epsm, news = (f.get(k, {}) for k in ("valuation", "revenue", "epsm", "news"))
        disp = f.get("disp")
    else:
        jobs["valuation"], jobs["disp"] = (pool.submit(fn, last_date) for fn in (fundamentals.fetch_valuation, fundamentals.fetch_disposition))
        valuation, revenue, epsm, news, disp = (jobs[k].result() for k in ("valuation", "revenue", "epsm", "news", "disp"))
        # 某個來源暫時抓不到時沿用上次的資料：少了 EPS 或營收，推薦名單會整批消失
        old = read_json(fund_cache, {})
        valuation, revenue, epsm = ({**old.get(k, {}), **x} for k, x in (("valuation", valuation), ("revenue", revenue), ("epsm", epsm)))
        write_json(fund_cache, {"valuation": valuation, "revenue": revenue, "epsm": epsm, "news": news, "disp": disp})

    log("計算指標、族群與推薦…")
    result = analyze.compute(P, C, universe, concepts, valuation, revenue, epsm, news)
    for s in result["stocks"]:   # 處置股只標示，不影響選股
        if disp and s["code"] in disp:
            s["disp"] = disp[s["code"]]
    result["meta"]["disp_ok"] = disp is not None
    # 近 400 天的除權息與股數變動，網頁「我的持股」提醒用
    events = exdiv.events((last_date - pd.Timedelta(days=400)).isoformat(), last_date.isoformat(), {s["code"] for s in result["stocks"]} | {"0050"})
    etf_div = [[d, cash] for d, kind, cash, _ in events.pop("0050", []) if kind == "息" and cash]
    result["events"] = events
    log("回測中…")
    result["backtest"] = analyze.backtest_both(P, C, universe, concepts, rev_dir=os.path.join(RAW_DIR, "revenue"))
    result["longtest"] = longtest.load()   # 事先算好的 2019 年至今檢驗結果，這裡只讀取
    if not args.skip_fetch:
        jobs["lev"].result()
    result["market"] = analyze.market_status(P, lev.load(ex))
    if result["market"]:
        result["market"]["splits"] = lev.splits(ex, (last_date - pd.Timedelta(days=400)).isoformat())
        result["market"]["divs"] = etf_div   # 0050 的配息：[除息日, 每股現金]；正2 不配息
    result["markettest"] = read_json(os.path.join(CONFIG_DIR, "markettest.json"))   # 同上，由 markettest.py 產生
    result["track"] = track.run(result, P, C)
    result["meta"]["generated"] = pd.Timestamp.now().strftime("%Y-%m-%d %H:%M")
    result["meta"]["auto"] = os.path.exists(auto.MARK)   # 有沒有開啟每天自動更新
    write_js(os.path.join(OUT_DIR, "data.js"), "DATA", result)

    log("輸出 K 線資料…")
    kdir = os.path.join(OUT_DIR, "kline")
    date_str = [d.strftime("%Y-%m-%d") for d in P["c"].index]
    def write_kline(code):
        rows = analyze.kline_payload(P, code, date_str)
        write_text(os.path.join(kdir, f"{code}.js"), f'window.__kline&&window.__kline("{code}",{json.dumps(rows, separators=(",", ":"))});\n')

    list(pool.map(write_kline, [s["code"] for s in result["stocks"]]))
    pool.shutdown()

    bt = result["backtest"]
    if bt:
        names = {"oos": "較早期間", "is": "近一年"}
        for pp, info in bt["periods"].items():
            sm = info["summary"]
            log(f"回測 {names[pp]}（{info['from']}~{info['to']}，{info['days']} 日）：")
            for k in ("5", "10"):
                s_ = sm[k]
                if s_.get("trades"):
                    log(f"  持有{k}日：平均 {s_['avg']}%、勝率 {s_['win_rate']}%、{s_['trades']} 筆（基準 {s_.get('bench_avg')}%）")
            for k in analyze.EXITS:
                s_ = sm[k]
                if s_.get("trades"):
                    log(f"  {s_['label']}：平均 {s_['avg']}%、勝率 {s_['win_rate']}%、超額 {s_['excess']}%、平均持有 {s_['avg_hold']} 日")
            acc = bt["accounts"].get(pp)
            if acc:
                for k, lbl in (("weekly", "每週全換"), ("hold", "每週＋續抱（含概念股族群，偏樂觀）"), ("official", "每週＋續抱（只用官方產業）"), ("etf", "0050"), ("ew", "流動股等權")):
                    m = acc.get(k)
                    if m:
                        log(f"  模擬帳戶 {lbl}：總報酬 {m['total']}%、最大回撤 {m['mdd']}%")
    mk = result.get("market")
    if mk:
        log(f"大盤：0050 {mk['close']}，200 日均線 {mk['ma200']}（{'站上' if mk['above'] else '跌破'}，乖離 {mk['dist']}%）")
    log(f"✔ 完成，共 {result['meta']['n_stocks']} 檔，耗時 {time.time() - t0:.0f} 秒。請開啟 index.html")


if __name__ == "__main__":
    main()
