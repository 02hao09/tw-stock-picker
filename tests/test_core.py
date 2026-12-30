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
import auto  # noqa: E402
import breakout  # noqa: E402
import common  # noqa: E402
import daily  # noqa: E402
import exdiv  # noqa: E402
import fundamentals  # noqa: E402
import holidays  # noqa: E402
import lev  # noqa: E402
import longtest  # noqa: E402
import markettest  # noqa: E402
import minute  # noqa: E402
import strategy  # noqa: E402
import track  # noqa: E402

DAY = "2026-12-24"


def stock(i, **kw):
    s = {"code": f"{1000 + i}", "close": 100.0, "avgvol20": 1000, "eps": 1.0, "rev_yoy": 10.0, "rev_hi": 90.0, "rev_yoy_streak": 0, "ret3": 1.0, "amt3": 10.0,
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

    def test_ties_do_not_depend_on_code(self):
        ps = track.live_picks(result([stock(0), stock(1, i3_amt=2.0), stock(2, rev_hi=100.0), stock(3, i3_amt=0.5)]))
        self.assertEqual([c for c, _ in ps], ["1002", "1001", "1000", "1003"])   # 營收較接近新高 → 法人買超佔比較高
        self.assertEqual(strategy.rank_picks(np.array([0.1 + 0.2, 0.3]), np.array([80.0, 90.0]), np.zeros(2)).tolist(), [1, 0])   # 浮點誤差不算分數差

    def test_live_rule_equals_backtest_rule(self):
        """網頁／實盤用的 live_picks 和回測用的 recommend_cross_section，同一份資料要選出同樣的名單和順序。"""
        rng, n, ng = np.random.default_rng(1), 400, 12
        total = 0
        for _ in range(30):
            gi = rng.integers(0, ng, n)
            x = {"ret3": rng.normal(0, 4, n), "amt3": rng.uniform(.1, 50, n), "base3": rng.uniform(.1, 50, n), "inst3": rng.normal(.001, .01, n),
                 "trust3": rng.normal(0, .004, n), "avgvol20": rng.uniform(300, 5000, n), "d_sig_recent": rng.random(n) < .5,
                 "w_state": rng.choice([1, -1], n, p=[.8, .2]), "m_state": rng.choice([1, -1], n, p=[.8, .2]), "close": rng.uniform(98, 110, n), "ma60": np.full(n, 100.0),
                 "rsi": np.full(n, 50.0), "rev_yoy": rng.normal(20, 20, n), "rev_hi": rng.choice([70.0, 85.0, 100.0], n), "eps": rng.normal(2, 1, n), "t_streak": rng.integers(0, 6, n)}
            M = np.eye(ng)[gi]
            M[np.nonzero(gi == ng - 1)[0][2:], ng - 1] = 0   # 最後一個族群只剩 2 檔：不能參與排名
            back = strategy.recommend_cross_section(x, M, strategy.DEFAULTS)
            cnt, gr, gu, gv, gin = strategy.group_stats(*(x[k] for k in ("ret3", "amt3", "base3", "inst3")), M)
            groups = [{"id": str(g), "type": "產業", "ret3": gr[g], "up_ratio": gu[g], "vol_ratio": gv[g], "i3_amt": gin[g]} for g in range(ng) if cnt[g] >= 3]
            stocks = [stock(j, ret3=x["ret3"][j], amt3=x["amt3"][j], i3_amt=x["inst3"][j], t3_amt=x["trust3"][j], avgvol20=x["avgvol20"][j], close=x["close"][j], ma60=100.0,
                            rev_yoy=x["rev_yoy"][j], rev_hi=x["rev_hi"][j], eps=x["eps"][j], t_streak=int(x["t_streak"][j]), groups=[str(g) for g in np.nonzero(M[j])[0] if cnt[g] >= 3],
                            tf={"d": {"state": 1 if x["d_sig_recent"][j] else -1, "since": 0}, "w": {"state": int(x["w_state"][j])}, "m": {"state": int(x["m_state"][j])}}) for j in range(n)]
            live = [int(c) - 1000 for c, _ in track.live_picks({"groups": groups, "stocks": stocks})]
            self.assertEqual(back.tolist(), live)
            total += len(live)
        self.assertGreater(total, 100)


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

    def test_no_trade_day_cannot_fill(self):
        O = np.full((6, 2), 10.0)
        traded = np.ones((6, 2), bool)
        traded[1, 0] = False
        self.assertEqual(self.run_sim(O, O.copy(), traded=traded)["cur"], [1])   # 隔天沒成交：買不到，往下遞補
        ok, hold = np.ones(O.shape, bool), np.ones(O.shape, bool)
        hold[2, 0] = False   # 第 2 天跌破季線要賣，第 3 天沒成交，第 4 天才賣掉
        traded = np.ones((6, 2), bool)
        traded[3, 0] = False
        sim = lambda days: analyze._sim_account([0, 2], 0, days, {0: [0], 2: []}, O, O, O, O, hold, ok, n=1, traded=traded)["cur"]
        self.assertEqual((sim([1, 2, 3]), sim([1, 2, 3, 4])), ([0], []))

    def test_delisted_position_becomes_cash(self):
        O = np.full((6, 2), 10.0)
        ok, traded = np.ones(O.shape, bool), np.ones(O.shape, bool)
        traded[2:, 0] = False
        r = analyze._sim_account([0, 2], 0, [1, 2, 3, 4], {0: [0], 2: [0, 1]}, O, O, O, O, ok, ok, n=1, traded=traded, gone=np.array([4, 6]))
        self.assertEqual(r["cur"], [])
        self.assertAlmostEqual(r["cash"], (1 - 0.004425) / 1.001425)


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

    def test_volume_threshold_uses_shares_of_that_day(self):
        days = [d.date() for d in pd.bdate_range("2026-06-01", periods=40)]
        price = {d: {"5904": [600, 600, 600, 600, 443000, 1] if i < 30 else [60, 60, 60, 60, 4430000, 1], "1101": [10, 10, 10, 10, 1000, 1]} for i, d in enumerate(days)}
        price[days[-1]].pop("1101")   # 最後一天下市
        price[days[20]]["1101"] = [None, None, None, None, 0, 0]
        P = analyze.build_price_panel(price, {"corp": {days[30].isoformat(): {"5904": 0.1}}})
        v = analyze.avg_lots(P)["5904"]
        self.assertAlmostEqual(v.iloc[29], 443)     # 分割前一天看到的是 443 張，不能提早變成 4,430 張
        self.assertAlmostEqual(v.iloc[30], 4430)    # 分割後，之前的量也換算成新股數
        self.assertAlmostEqual(P["v"]["5904"].iloc[0], 4430000)
        self.assertEqual((P["traded"]["1101"].iloc[20], P["traded"]["1101"].iloc[19]), (False, True))
        self.assertEqual(P["gone"].to_dict(), {"1101": 39 + analyze.GONE_DAYS, "5904": 40 + analyze.GONE_DAYS})   # 剛消失可能只是暫停交易
        self.assertEqual((P["quoted"]["1101"].iloc[-1], P["quoted"]["1101"].iloc[20]), (False, True))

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
        P = {**{k: f(10.0) for k in "ohlc"}, "v": f(1e6), "vadj": f(1.0), "div": f(1.0), "traded": f(1.0) > 0, "gone": pd.Series(len(days), index=["0050", "1101", "1102"])}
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


class Core(unittest.TestCase):
    """0050／正2：真實價格、每月檢查日、換手方式。"""
    def setUp(self):
        holidays._days = {"2026-12-25", "2027-01-01"}

    def tearDown(self):
        holidays._days = None

    def test_month_check_day(self):
        self.assertEqual(holidays.month_last(date(2027, 1, 4)), date(2027, 1, 29))    # 1/30、1/31 是週末
        self.assertEqual(holidays.month_check(date(2026, 12, 30)), date(2026, 12, 31))
        self.assertEqual(holidays.month_check(date(2026, 12, 31)), date(2027, 1, 29))   # 當天已經檢查完，看下個月

    def test_price_is_split_adjusted(self):
        with tempfile.TemporaryDirectory() as d, mock.patch.object(lev, "PATH", os.path.join(d, "lev.json")):
            common.write_json(lev.PATH, {"2026-03": {"fetched": "2026-04-01", "days": {"2026-03-24": 440.0, "2026-03-31": 21.0}}})
            ex = {"div": {}, "corp": {"2026-03-31": {"00631L": 0.045447, "1101": 0.5}, "2025-06-18": {"0050": 0.249987}}}
            self.assertAlmostEqual(lev.load(ex).iloc[0], 440 * 0.045447)
            self.assertEqual(lev.load(ex).iloc[-1], 21.0)
            self.assertEqual(lev.splits(ex, "2025-01-01"), [["2025-06-18", "0050", 4], ["2026-03-31", "00631L", 22]])
            self.assertEqual(lev.splits(ex, "2026-01-01"), [["2026-03-31", "00631L", 22]])

    def test_finished_months_are_fetched_once(self):
        asked = []

        def get(url, **kw):
            ym = url.split("date=")[1][:6]
            asked.append(ym)
            if ym == "202702":
                raise RuntimeError("HTTP 500")
            return {"data": [[f"{int(ym[:4]) - 1911}/{ym[4:]}/01", "", "", "", "", "", "20.5"]]}
        with tempfile.TemporaryDirectory() as d, mock.patch.object(lev, "PATH", os.path.join(d, "lev.json")), mock.patch.object(lev, "http_get", get), mock.patch.object(lev, "log"):
            lev.refresh(date(2027, 1, 15))
            lev.refresh(date(2027, 2, 1))
            self.assertEqual(asked, ["202612", "202701", "202701", "202702"])   # 1 月中抓的不完整，2 月要再抓一次；12 月不用
            self.assertEqual(sorted(common.read_json(lev.PATH)), ["2026-12", "2027-01"])   # 抓失敗不留下空的月份

    def test_market_uses_last_finished_month(self):
        days = [d for d in pd.bdate_range("2026-01-01", "2026-12-31") if not holidays.closed(d)]
        c = pd.DataFrame({"0050": np.linspace(50, 100, len(days))}, index=pd.DatetimeIndex(days))
        c.loc["2026-12-10":, "0050"] = 60.0   # 11 月底還在 200 日線上，12 月才跌破
        P = {**{k: c for k in "ohlc"}, "v": c * 0 + 1e6}
        lv = pd.Series(np.linspace(10, 20, len(days)), index=c.index)
        a = analyze.market_status({k: x[:-1] for k, x in P.items()}, lv[:-1])
        self.assertEqual((a["above"], a["month"]), (False, {"date": "2026-11-30", "above": True, "done": False, "next": "2026-12-31"}))
        b = analyze.market_status(P, lv[:-1])   # 12/31 收盤：檢查日，而且正2 那天的價格還沒抓到
        self.assertEqual(b["month"], {"date": "2026-12-31", "above": False, "done": True, "next": "2027-01-29"})
        self.assertEqual((b["lev"]["date"], b["ret20"]["lev"]), ("2026-12-30", None))   # 缺的不用公式補
        self.assertIsNone(analyze.market_status(P)["lev"])

    def test_core_switches_next_day_and_keeps_no_cash(self):
        ix = pd.to_datetime(["2026-03-02", "2026-03-03", "2026-03-04", "2026-03-05"])
        r1, r2 = pd.Series([0, .1, 0, .1], ix), pd.Series([0, .2, 0, -.5], ix)
        r = markettest.core(r1, r2, pd.Series([True, False, False, False], ix), w=0.3)
        lv, etf = .3 * 1.2, .7 * 1.1
        cost = lv * (markettest.BUY + markettest.SELL)
        self.assertAlmostEqual((1 + r).prod(), (lv + etf - cost) * 1.1)   # 第 2 天跌破、第 3 天收盤換掉，第 4 天正2 腰斬時已全是 0050

    def test_ratio_matches_page(self):
        js = text(os.path.join(ROOT, "assets", "app.js"))
        self.assertIn(f"const CORE_W = {markettest.CORE * 100:.0f};", js)


class BreakoutWeekly(unittest.TestCase):
    def test_weekly_versions(self):
        """每週版只在每週最後交易日買賣、跌破季線才賣；b90 另外要求營收達近一年最高的 90%。"""
        holidays._days = set()
        self.addCleanup(setattr, holidays, "_days", None)
        days, codes = pd.bdate_range("2026-09-01", "2026-12-30"), ["0050", "1101", "1102"]
        f = lambda v: pd.DataFrame(v, index=days, columns=codes)
        P = {**{k: f(10.0) for k in "ohlc"}, "v": f(1e6), "vadj": f(1.0), "div": f(1.0), "traded": f(1.0) > 0, "gone": pd.Series(len(days), index=codes)}
        sig = np.zeros((len(days), 3), bool)
        sig[:, 1:] = True
        yes = np.ones(sig.shape, bool)
        hi = f(np.tile([np.nan, 95.0, 85.0], (len(days), 1)))
        hold = yes.copy()
        hold[days.get_loc(pd.Timestamp("2026-12-15")):, 1] = False   # 1101 在週二跌破季線
        with mock.patch.object(breakout, "signals", lambda *a: (sig, sig * 1.0, yes, yes)), mock.patch.object(analyze, "rev_hi_panel", lambda *a: hi), \
                mock.patch.object(analyze, "hold_ok", lambda c, m: hold), mock.patch.object(analyze, "avg_lots", lambda P: f(1000.0)):
            run = lambda now: track.evaluate_breakout(P, None, "", start="2026-12-01", weekly_start="2026-12-01", now=now)
            out = run(datetime(2026, 12, 30, 17))
        bw, b90 = out["weekly"]["bw"], out["weekly"]["b90"]
        self.assertEqual([w["date"] for w in bw["weeks"]], ["2026-12-04", "2026-12-11", "2026-12-18", "2026-12-25"])
        self.assertEqual(out["from"], "2026-12-02")   # 原版第一天就開始
        self.assertEqual({h["code"]: h["entry"] for h in bw["holdings"]}["1102"], "2026-12-07")   # 週五收盤決定、週一開盤成交
        self.assertEqual((bw["signals"], b90["signals"]), (["1101", "1102"], ["1101"]))
        self.assertNotIn("1102", [h["code"] for h in b90["holdings"]])

    def test_not_started_yet(self):
        days = pd.bdate_range("2026-09-01", "2026-12-30")
        f = lambda v: pd.DataFrame(v, index=days, columns=["0050"])
        P, no = {"c": f(10.0)}, np.zeros((len(days), 1), bool)
        with mock.patch.object(breakout, "signals", lambda *a: (no, no * 1.0, no, no)), mock.patch.object(analyze, "rev_hi_panel", lambda *a: f(1.0)):
            out = track.evaluate_breakout(P, None, "", start="2027-01-01", now=datetime(2026, 12, 30, 17))
        self.assertEqual([x["weeks"] for x in out["weekly"].values()], [[], []])
        self.assertEqual(out["weekly"]["bw"]["start"], breakout.WEEKLY_START)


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

    def test_delisted_companies_get_their_revenue_back(self):
        with tempfile.TemporaryDirectory() as d:
            for sub, ym in (("hist", "202001"), ("raw", "202101")):
                common.write_json(os.path.join(d, sub, "revenue", f"{ym}.json"), {"1101": {"rev": 1, "yoy": 1}})
            common.write_json(os.path.join(d, "gone.json"), {"2448": {"202001": 100, "202101": 150}, "1101": {"202101": 9}})
            with mock.patch.multiple(longtest, HIST=os.path.join(d, "hist"), RAW_DIR=os.path.join(d, "raw"), GONE_REV=os.path.join(d, "gone.json")):
                x = common.read_json(os.path.join(longtest.revenue_dir(), "202101.json"))
        self.assertEqual(x, {"1101": {"rev": 1, "yoy": 1}, "2448": {"rev": 150, "mom": None, "yoy": 50.0}})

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

    def test_auto_task(self):
        from xml.etree import ElementTree
        x = ElementTree.fromstring(auto.task_xml(r"C:\a & b\pythonw.exe", r"C:\選股\auto.py", r"C:\選股").split("?>", 1)[1])
        ns = "{http://schemas.microsoft.com/windows/2004/02/mit/task}"
        self.assertEqual(x.find(f".//{ns}Command").text, r"C:\a & b\pythonw.exe")
        self.assertEqual(x.find(f".//{ns}Arguments").text, r'"C:\選股\auto.py" run')
        self.assertEqual(x.find(f".//{ns}StartWhenAvailable").text, "true")   # 沒開機時，開機後補跑
        self.assertEqual(len(x.find(f".//{ns}DaysOfWeek")), 5)

    def test_auto_complete(self):
        head = '{"meta":{"date":"2026-12-31","chip_date":"2026-12-31","chip_ok":true'
        self.assertTrue(auto.complete(head, "2026-12-31"))
        self.assertTrue(auto.complete(head, None))
        self.assertFalse(auto.complete(head, "2027-01-04"))                        # 行情還停在前一天
        self.assertFalse(auto.complete(head.replace("true", "false"), None))       # 法人資料還沒到
        self.assertFalse(auto.complete("", None))
        with mock.patch.object(holidays, "closed", lambda d: d == date(2027, 1, 1)):
            self.assertEqual(auto.expected(datetime(2026, 12, 31, 20, 30)), "2026-12-31")
            self.assertIsNone(auto.expected(datetime(2027, 1, 1, 20, 30)))
            self.assertIsNone(auto.expected(datetime(2027, 1, 4, 8, 0)))           # 早上開機補跑，當天還沒開盤

    def test_auto_retries_until_complete(self):
        with tempfile.TemporaryDirectory() as d:
            out, waits, codes = os.path.join(d, "data.js"), [], [1, 0, 0]

            def fake(*a, **kw):   # 第 1 次失敗、第 2 次法人沒到齊、第 3 次才完整
                n = 3 - len(codes)
                common.write_text(out, f'window.DATA={{"meta":{{"date":"2026-12-31","chip_ok":{"true" if n == 2 else "false"}')
                return codes.pop(0)
            with mock.patch.multiple(auto, DATA_DIR=d, OUT_DIR=d, LOG=os.path.join(d, "auto.log")), \
                    mock.patch.object(auto, "expected", lambda now: "2026-12-31"), mock.patch.object(auto.subprocess, "call", fake):
                self.assertEqual(auto.run(waits.append), 0)
            self.assertEqual(waits, [auto.WAIT] * 2)
            self.assertIn("完成", text(os.path.join(d, "auto.log")))

    def test_update_lock_waits(self):
        with tempfile.TemporaryDirectory() as d, mock.patch.object(common, "DATA_DIR", d), mock.patch.object(common.time, "sleep") as nap, mock.patch.object(common, "log") as log:
            first, got = common.update_lock(), []
            nap.side_effect = lambda s: first.close()   # 等待期間前一個更新結束
            got.append(common.update_lock())
            self.assertEqual((nap.call_count, log.call_count), (1, 1))
            got[0].close()

    def test_defaults_match_page(self):
        js = text(os.path.join(ROOT, "assets", "app.js"))
        for k in ("w_inst", "w_ret", "w_vol", "w_up", "top_groups", "min_vol", "top_n", "rev_hi"):
            self.assertRegex(js, rf"\b{k}: {json.dumps(strategy.DEFAULTS[k])}\b", k)


if __name__ == "__main__":
    unittest.main()
