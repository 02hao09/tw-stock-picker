"""核心邏輯的自動測試（不連網路、不動正式資料）。執行：.venv\\Scripts\\python -m unittest discover tests"""
import json
import os
import sys
import tempfile
import threading
import unittest
from datetime import date, datetime, timedelta
from unittest import mock

import numpy as np
import pandas as pd

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "fetcher"))
import analyze  # noqa: E402
import common  # noqa: E402
import daily  # noqa: E402
import exdiv  # noqa: E402
import fundamentals  # noqa: E402
import holidays  # noqa: E402
import longtest  # noqa: E402
import minute  # noqa: E402
import strategy  # noqa: E402
import track  # noqa: E402

DAY = "2026-12-24"


def stock(i, **kw):
    s = {"code": f"{1000 + i}", "close": 100.0, "avgvol20": 1000, "eps": 1.0, "rev_yoy": 10.0, "rev_hi": 90.0, "rev_yoy_streak": 0, "ret3": 1.0,
         "groups": ["g"], "i3_amt": 1.0, "t3_amt": 0.0, "t_streak": 0, "news_score": 0, "ma60": 90.0,
         "tf": {"d": {"state": 1, "since": 0}, "w": {"state": 1}, "m": {"state": 1}}}
    return {**s, **kw}


def result(stocks, day=DAY, chip_ok=True):
    g = {"id": "g", "type": "產業", "ret3": 5.0, "i3_amt": 1.0, "vol_ratio": 1.0, "up_ratio": 1.0}
    return {"meta": {"date": day, "chip_ok": chip_ok}, "groups": [g], "stocks": stocks}


def text(path):
    with open(path, encoding="utf-8") as fh:
        return fh.read()


class Track(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.path = os.path.join(self.dir.name, "picks.jsonl")

    def tearDown(self):
        self.dir.cleanup()

    def rec(self, r):
        return track.record(r, path=self.path, now=datetime(2026, 12, 24, 17))

    def test_first_write_wins(self):
        self.assertTrue(self.rec(result([stock(i) for i in range(10)])))
        before = text(self.path)
        self.assertFalse(self.rec(result([stock(50)])))
        self.assertEqual(before, text(self.path))

    def test_incomplete_data_is_not_recorded(self):
        few = [stock(i, eps=None if i < 3 else 1.0) for i in range(10)]
        self.assertFalse(self.rec(result(few)))
        self.assertFalse(self.rec(result([stock(i, rev_yoy=None) for i in range(10)])))
        self.assertFalse(self.rec(result([stock(1)], chip_ok=False)))
        self.assertFalse(os.path.exists(self.path))

    def test_picks_rule(self):
        bad = [dict(eps=-1), dict(rev_yoy=-5), dict(rev_hi=79.9), dict(rev_hi=None), dict(i3_amt=-1), dict(ma60=110.0), dict(ret3=6.0), dict(avgvol20=100),
               dict(tf={"d": {"state": 1, "since": 0}, "w": {"state": 1}, "m": {"state": -1}})]
        ps = track.live_picks(result([stock(0), stock(1, t3_amt=1.0)] + [stock(10 + i, **b) for i, b in enumerate(bad)]))
        self.assertEqual([c for c, _ in ps], ["1001", "1000"])   # 投信買超排前面，其餘都不合格


class Account(unittest.TestCase):
    def run_sim(self, O, Cl, **kw):
        n, m = O.shape
        ok = np.ones((n, m), bool)
        return analyze._sim_account([0], 0, list(range(1, n - 1)), {0: [0, 1]}, O, O, O, Cl, ok, ok, n=1, **kw)

    def test_buy_next_open_with_cost(self):
        O = np.array([[10, 10], [20, 10], [22, 10], [22, 10]], float)
        r = self.run_sim(O, O.copy())
        self.assertAlmostEqual(r["nav"][-1], 1.1 / 1.001425)      # 第 1 天開盤 20 買進，不是決定日的 10
        r = self.run_sim(O, O.copy(), slip=0.003)
        self.assertAlmostEqual(r["nav"][-1], 1.1 / 1.004425)

    def test_limit_up_open_goes_to_backup(self):
        O = np.array([[10, 10], [11, 10], [11, 10], [11, 10]], float)
        self.assertEqual(self.run_sim(O, O.copy(), fill="open")["cur"], [1])


    def test_positions_are_not_rebalanced(self):
        # 兩檔各買一半，A 漲一倍後再漲一倍、B 不動：放著不調整是 0.5×4＋0.5＝2.5 倍，每天調回一半一半會是 2.25 倍
        O = np.array([[10, 10], [10, 10], [20, 10], [40, 10], [40, 10]], float)
        ok = np.ones(O.shape, bool)
        r = analyze._sim_account([0], 0, [1, 2, 3], {0: [0, 1]}, O, O, O, O, ok, ok, n=2)
        self.assertAlmostEqual(r["nav"][-1], 2.5 / 1.001425)
        self.assertAlmostEqual(sum(r["pos"].values()) + r["cash"], r["nav"][-1])


class DailyCache(unittest.TestCase):
    """官方資料會更正、也會暫時查不到，不能把這兩種情況永久存下來。"""
    D = date.today() - timedelta(days=30)
    FULL = {"1101": [1, 1, 1, 1]}

    def sync(self, kind, twse, tpex):
        jobs = {(kind, "twse"): (None, lambda d: twse), (kind, "tpex"): (None, lambda d: tpex)}
        with mock.patch.dict(daily.JOBS, {k: (daily.JOBS[k][0], fn) for k, (_, fn) in jobs.items()}), mock.patch.object(daily, "log"):
            return daily.sync(kind, [self.D])

    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        jobs = {(k, m): (os.path.join(self.dir.name, k), None) for k, m in daily.JOBS}
        for p in (mock.patch.dict(daily.JOBS, jobs), mock.patch.object(daily.holidays, "closed", lambda d: False)):
            p.start()
            self.addCleanup(p.stop)
        self.addCleanup(self.dir.cleanup)

    def path(self, kind, m):
        return daily.cache_path(kind, m, self.D)

    def test_same_day_file_is_fetched_again_once(self):
        self.sync("chip", self.FULL, self.FULL)
        t = datetime(self.D.year, self.D.month, self.D.day, 18).timestamp()
        os.utime(self.path("chip", "twse"), (t, t))   # 資料日當晚存的
        new = {"1101": [2, 2, 2, 2]}
        self.assertEqual(self.sync("chip", new, new), {self.D})
        self.assertEqual(common.read_json(self.path("chip", "twse")), new)
        self.assertEqual(common.read_json(self.path("chip", "tpex")), self.FULL)   # 隔天以後存的不用再抓
        self.assertEqual(self.sync("chip", self.FULL, self.FULL), set())

    def test_failed_refetch_keeps_old_file(self):
        self.sync("chip", self.FULL, self.FULL)
        t = datetime(self.D.year, self.D.month, self.D.day, 18).timestamp()
        os.utime(self.path("chip", "twse"), (t, t))
        self.sync("chip", None, None)
        self.assertEqual(common.read_json(self.path("chip", "twse")), self.FULL)

    def test_temporary_gap_is_not_a_holiday(self):
        self.sync("price", self.FULL, None)            # 上櫃暫時查不到
        self.assertFalse(os.path.exists(self.path("price", "tpex")))
        self.assertEqual(daily.load("price", [self.D]), {})
        self.sync("chip", None, None)                  # 有行情卻沒有法人資料
        self.assertFalse(os.path.exists(self.path("chip", "twse")))
        self.sync("price", self.FULL, self.FULL)
        self.assertEqual(list(daily.load("price", [self.D])), [self.D])

    def test_both_markets_empty_is_a_holiday(self):
        self.sync("price", None, None)
        self.assertEqual(common.read_json(self.path("price", "twse")), {})
        self.assertFalse(daily._need("price", "twse", self.D))


class Adjust(unittest.TestCase):
    def panel(self, closes, days, table):
        price = {d: {"1101": [c, c, c, c, 1000, 1]} for d, c in zip(days, closes) if c}
        price.setdefault(days[2], {"9999": [1, 1, 1, 1, 1, 1]})   # 讓停牌那天仍是交易日
        return analyze.build_price_panel(price, table)["c"]["1101"].tolist()

    def test_dividend_on_closed_or_halted_day_moves_to_next_trade(self):
        days = [date(2026, 7, d) for d in (6, 7, 8, 13)]
        for ex_day in ("2026-07-10", "2026-07-13"):   # 7/10 颱風停市
            self.assertEqual(self.panel([100, 100, 100, 95], days, {"div": {ex_day: {"1101": 0.95}}}), [95, 95, 95, 95])
        self.assertEqual(self.panel([100, 100, None, 95], days, {"div": {"2026-07-08": {"1101": 0.95}}}), [95, 95, 95, 95])   # 該股當天停牌

    def test_split_uses_official_reference_price(self):
        days = [date(2026, 7, d) for d in (6, 7, 8, 13)]
        self.assertEqual(self.panel([100, 100, 100, 26], days, {"corp": {"2026-07-13": {"1101": 0.25}}}), [25, 25, 25, 26])
        self.assertEqual(self.panel([100, 100, 100, 112], days, {}), [100, 100, 100, 112])   # 冷門股的真實跳空不能被抹掉


class CorporateEvents(unittest.TestCase):
    """網頁「我的持股」提醒用的每股現金與股數倍數。"""
    def test_dividend_kinds(self):
        row = lambda code, prev, ref, val, kind, cut: ["115年07月01日", code, "", prev, ref, val, kind, "", "", "", cut]
        j = {"data": [row("1101", "100.00", "95.00", "5.000000", "息", "95.00"), row("1102", "110.00", "100.00", "10.000000", "權", "100.00"),
                      row("1103", "100.00", "90.00", "10.000000", "權息", "90.00"), row("1104", "24.80", "24.12", "0.671598", "權", "24.80"),
                      row("00878", "20.00", "19.00", "1.000000", "息", "19.00")]}
        self.assertEqual(exdiv.info("twse", j)["2026-07-01"],
                         {"1101": ["息", 5.0, 1], "1102": ["權", 0, 1.1], "1103": ["權息", None, None]})   # 1104 只有現金增資；ETF 不列

    def test_split_and_capital_reduction(self):
        f = ["恢復買賣日期", "股票代號", "名稱", "停止買賣前收盤價格", "恢復買賣參考價", "減資原因", "詳細資料"]
        one = lambda name, *r: exdiv.info(name, {"fields": f, "data": [["115/09/07", "1101", "", *r]]})["2026-09-07"]["1101"]
        self.assertEqual(one("twse_par", "145.50", "36.38", "", ""), ["分割", 0, 4])
        self.assertEqual(one("twse_cut", "10.00", "20.00", "彌補虧損", ""), ["減資", 0, 0.5])
        self.assertEqual(one("twse_cut", "17.45", "18.27", "退還股款", ""), ["減資", None, None])
        detail = "<th>每壹仟股換發新股票:</th><td>600.00000000&nbsp股</td><th>每股退還股款:</th><td>4.00000000&nbsp元/股</td>"
        self.assertEqual(one("tpex_cut", "13.00", "15.00", "退還股款", detail), ["減資", 4.0, 0.6])

    def test_new_year_without_dividends_is_not_an_error(self):
        self.assertEqual(exdiv.parse("twse", {"stat": "很抱歉，沒有符合條件的資料!"}), {})
        with self.assertRaises(KeyError):
            exdiv.parse("twse", {"stat": "系統忙碌"})


class Calendar(unittest.TestCase):
    def setUp(self):
        holidays._days = {"2026-12-25", "2027-01-01"}

    def tearDown(self):
        holidays._days = None

    def test_week_done_and_sessions(self):
        self.assertTrue(holidays.week_done(date(2026, 12, 24), datetime(2026, 12, 24, 17)))   # 週五休市，週四就是最後交易日
        self.assertFalse(holidays.week_done(date(2026, 12, 23), datetime(2026, 12, 23, 17)))
        self.assertEqual(holidays.next_sessions(date(2026, 12, 24), 5), ["2026-12-28", "2026-12-29", "2026-12-30", "2026-12-31", "2027-01-04"])


class Biweekly(unittest.TestCase):
    """每兩週換股：換股週固定、中間那週完全不動。"""
    def setUp(self):
        holidays._days = {"2026-12-25", "2027-01-01"} | {f"2027-02-{d:02d}" for d in range(8, 13)}

    def tearDown(self):
        holidays._days = None

    def test_calendar(self):
        on = [d for d in (date(2026, 12, 24), date(2026, 12, 31), date(2027, 1, 8), date(2027, 1, 15), date(2026, 12, 28), date(2026, 12, 18)) if holidays.biweek_on(d)]
        self.assertEqual(on, [date(2026, 12, 31), date(2027, 1, 15), date(2026, 12, 28), date(2026, 12, 18)])
        nx = lambda *d: holidays.biweek_next(date(*d), datetime(*d, 17)).isoformat()
        self.assertEqual(nx(2026, 12, 29), "2026-12-31")   # 週五休市，週四就是換股日
        self.assertEqual(nx(2026, 12, 31), "2027-01-15")   # 當天收盤後，下一次是兩週後
        self.assertEqual(nx(2027, 1, 5), "2027-01-15")
        self.assertEqual(nx(2027, 1, 29), "2027-02-26")    # 2/8 那週整週休市，再順延兩週

    def test_account_only_trades_on_its_weeks(self):
        days = [d for d in pd.bdate_range("2026-09-01", "2027-01-19") if not holidays.closed(d)]
        f = lambda v: pd.DataFrame(v, index=pd.DatetimeIndex(days), columns=["0050", "1101", "1102"])
        P = {**{k: f(10.0) for k in "ohlc"}, "v": f(1e6), "div": f(1.0)}
        with tempfile.TemporaryDirectory() as d:
            p = os.path.join(d, "x.jsonl")
            rows = [{"started": "2026-12-24", "account": {"port_n": 10, **analyze.ACCOUNT}}]
            for day, code in (("2026-12-24", "1101"), ("2026-12-31", "1102"), ("2027-01-08", "1101"), ("2027-01-15", "1101")):
                rows.append({"date": day, "at": day + " 18:00", "rule": "x", "picks": [[code, 1, 10.0]]})
            common.write_text(p, "".join(json.dumps(r) + "\n" for r in rows))
            with mock.patch.object(analyze, "hold_ok", lambda c, m: np.ones(c.shape, bool)):
                a, b = (track.evaluate(P, path=p, now=datetime(2027, 1, 19, 17), every=e) for e in (1, 2))
        self.assertEqual([w["date"] for w in a["weeks"]], ["2026-12-24", "2026-12-31", "2027-01-08", "2027-01-15"])
        self.assertEqual([w["date"] for w in b["weeks"]], ["2026-12-31", "2027-01-15"])
        self.assertEqual({h["code"]: h["entry"] for h in a["holdings"]}, {"1101": "2026-12-28", "1102": "2027-01-04"})
        self.assertEqual({h["code"]: h["entry"] for h in b["holdings"]}, {"1102": "2027-01-04", "1101": "2027-01-18"})


class Misc(unittest.TestCase):
    def test_write_survives_file_lock(self):
        with tempfile.TemporaryDirectory() as d:
            p = os.path.join(d, "a.json")
            common.write_json(p, 1)
            fh = open(p, encoding="utf-8")   # Windows 上開著檔案時無法取代
            threading.Timer(0.5, fh.close).start()
            common.write_json(p, 2)
            self.assertEqual(common.read_json(p), 2)
            self.assertFalse(os.path.exists(p + ".tmp"))

    def test_revenue_not_visible_before_deadline(self):
        with tempfile.TemporaryDirectory() as d:
            common.write_json(os.path.join(d, "202610.json"), {"1101": {"yoy": 5}})
            x = analyze.revenue_panel(d, pd.to_datetime(["2026-11-10", "2026-11-11"]), ["1101"])["1101"]
            self.assertTrue(np.isnan(x.iloc[0]))
            self.assertEqual(x.iloc[1], 5)

    def test_revenue_near_one_year_high(self):
        self.assertEqual(fundamentals.rev_hi([500] + [100] * 10 + [50, 80]), 80)   # 超過 12 個月前的高點不算
        self.assertEqual(fundamentals.rev_hi([None] * 6 + [100] * 5 + [120]), 100)
        self.assertIsNone(fundamentals.rev_hi([100] * 5))            # 資料不到 6 個月
        self.assertIsNone(fundamentals.rev_hi([100] * 11 + [None]))   # 最新月份還沒公布
        with tempfile.TemporaryDirectory() as d:
            for m in range(1, 11):
                common.write_json(os.path.join(d, f"2026{m:02d}.json"), {"1101": {"rev": 200 if m == 9 else 100}})
            x = analyze.rev_hi_panel(d, pd.to_datetime(["2026-06-10", "2026-10-11", "2026-11-10", "2026-11-11"]), ["1101", "1102"])
            np.testing.assert_equal(x["1101"].values, [np.nan, 100, 100, 50])   # 次月 11 日才看得到新資料
            self.assertTrue(x["1102"].isna().all())

    def test_longtest_matches_current_rules(self):
        self.assertFalse(longtest.load()["stale"], "選股規則改過了：請重跑 fetcher/longtest.py，或確認網頁有顯示過期提示")

    def test_exit_rule_is_ma60_only(self):
        self.assertEqual(analyze.hold_ok(np.array([11.0, 9.0, 11.0]), np.array([10.0, 10.0, np.nan])).tolist(), [True, False, False])
        js = text(os.path.join(ROOT, "assets", "app.js"))
        self.assertIn("const holdOk = (s) => isNum(s.close) && isNum(s.ma60) && s.close > s.ma60;", js)

    def test_minute_parse(self):
        t = 1798419600   # 2026-12-28 09:00 台灣時間
        q = {"open": [10.0, None, 10.049999], "high": [11, None, 12], "low": [9, None, 10], "close": [10, None, 11], "volume": [5000, None, None]}
        got = minute.parse({"chart": {"result": [{"timestamp": [t, t + 60, t + 127], "indicators": {"quote": [q]}}]}})
        self.assertEqual(got, [[t + 28800, 10.0, 11, 9, 10, 5.0], [t + 28920, 10.05, 12, 10, 11, 0.0]])
        got = minute.parse({"chart": {"result": [{"timestamp": [t, t + 60, t + 127], "indicators": {"quote": [q]}}]}}, 5)
        self.assertEqual(got, [[t + 28800, 10.0, 12, 9, 11, 5.0]])   # 同一根 5 分 K 內的報價要合併
        self.assertIn(f"127.0.0.1:{minute.PORT}/min", text(os.path.join(ROOT, "assets", "app.js")))

    def test_defaults_match_page(self):
        js = text(os.path.join(ROOT, "assets", "app.js"))
        for k in ("w_inst", "w_ret", "w_vol", "w_up", "top_groups", "min_vol", "top_n", "rev_hi"):
            self.assertRegex(js, rf"\b{k}: {json.dumps(strategy.DEFAULTS[k])}\b", k)


if __name__ == "__main__":
    unittest.main()
