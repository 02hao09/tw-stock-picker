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

import pandas as pd

import analyze
import daily
import fundamentals
import news as news_mod
from common import CHIP_DAYS, CONFIG_DIR, HISTORY_YEARS, OUT_DIR, RAW_DIR, log, read_json, weekdays_back, write_js, write_json
from universe import load_universe


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--skip-fetch", action="store_true")
    args = ap.parse_args()
    t0 = time.time()

    universe = load_universe(refresh=not args.skip_fetch)
    concepts = read_json(os.path.join(CONFIG_DIR, "concepts.json"), {})

    price_dates = weekdays_back(365 * HISTORY_YEARS + 10)
    chip_dates = weekdays_back(int(CHIP_DAYS * 7 / 5) + 20)
    if not args.skip_fetch:
        log("同步三大法人資料…")
        daily.sync("chip", chip_dates)
        log("同步日 K 資料…（第一次執行會比較久）")
        daily.sync("price", price_dates)

    price = daily.load("price", price_dates)
    chip = daily.load("chip", chip_dates)
    if len(price) < 60:
        log("✖ 價格資料不足 60 個交易日，請再執行一次 update.bat 補抓")
        sys.exit(1)
    P = analyze.build_price_panel(price)
    C = analyze.build_chip_panel(chip, P["c"].index, list(P["c"].columns))
    last_date = P["c"].index[-1].date()
    log(f"價格資料 {len(P['c'])} 個交易日（{P['c'].index[0].date()} ~ {last_date}），法人資料 {len(C['all'])} 日")

    fund_cache = os.path.join(RAW_DIR, "fundamentals.json")
    if args.skip_fetch:
        f = read_json(fund_cache, {})
        valuation, revenue, epsm, news = (f.get(k, {}) for k in ("valuation", "revenue", "epsm", "news"))
    else:
        log("抓取基本面與新聞…")
        valuation = fundamentals.fetch_valuation(last_date)
        revenue = fundamentals.fetch_revenue()
        epsm = fundamentals.fetch_eps_margin()
        news = news_mod.fetch_news()
        write_json(fund_cache, {"valuation": valuation, "revenue": revenue, "epsm": epsm, "news": news})

    log("計算指標、族群與推薦…")
    result = analyze.compute(P, C, universe, concepts, valuation, revenue, epsm, news)
    log("回測中…")
    result["backtest"] = analyze.backtest(P, C, universe, concepts)
    result["meta"]["generated"] = pd.Timestamp.now().strftime("%Y-%m-%d %H:%M")
    write_js(os.path.join(OUT_DIR, "data.js"), "DATA", result)

    log("輸出 K 線資料…")
    kdir = os.path.join(OUT_DIR, "kline")
    date_str = [d.strftime("%Y-%m-%d") for d in P["c"].index]
    for s in result["stocks"]:
        rows = analyze.kline_payload(P, s["code"], date_str)
        path = os.path.join(kdir, f"{s['code']}.js")
        os.makedirs(kdir, exist_ok=True)
        with open(path, "w", encoding="utf-8") as fh:
            fh.write(f'window.__kline&&window.__kline("{s["code"]}",')
            fh.write(json.dumps(rows, separators=(",", ":")))
            fh.write(");\n")

    bt = result["backtest"]
    if bt:
        sm = bt["summary"]
        log(f"回測（{bt['from']}~{bt['to']}，隔日開盤進場、扣成本 {bt['cost']}%）：")
        for k, label in (("5", "持有5日"), ("10", "持有10日"), ("sunset", "日落出場")):
            s_ = sm[k]
            if s_.get("trades"):
                log(f"  {label}：平均 {s_['avg']}%、勝率 {s_['win_rate']}%、{s_['trades']} 筆（基準 {s_.get('bench_avg')}%）")
        st = bt["stability"]
        log(f"  10日超額報酬：前半年 {st['first']}%、後半年 {st['second']}%")
    log(f"✔ 完成，共 {result['meta']['n_stocks']} 檔，耗時 {time.time() - t0:.0f} 秒。請開啟 index.html")


if __name__ == "__main__":
    main()
