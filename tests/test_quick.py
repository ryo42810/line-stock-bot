"""AIを使わない投稿（quick_posts.py：「〇万円あったら」・大型株の値動き）の動作確認。キーや通信は使わない"""
import datetime
import os
import re
import sys
import tempfile
import unittest
from types import SimpleNamespace
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

import pandas as pd  # noqa: E402

import app  # noqa: E402
import quick_posts as q  # noqa: E402
import x_queue  # noqa: E402

JST = app.JST
TODAY = datetime.date(2026, 11, 24)  # 火曜


def at(hour, minute, day=24):
    return datetime.datetime(2026, 11, day, hour, minute, tzinfo=JST)


class FakeTools:
    """株価と配当を、決まった数字で返す。prices: {コード: (前日の終値, 今日の終値)} / divs: {コード: (予想, 実績)}"""

    def __init__(self, prices=None, divs=None, held=(), last_day=TODAY):
        self.prices, self.divs, self.held, self.last_day = prices or {}, divs or {}, set(held), last_day
        self.yf = SimpleNamespace(Ticker=lambda symbol: SimpleNamespace(info=self._info(symbol[:-2])))

    def _info(self, code):
        rate, trail = self.divs.get(code, (4.0, 4.0))
        return {"dividendRate": rate, "trailingAnnualDividendRate": trail}

    def get_history(self, code):
        prev, last = self.prices.get(code, (100.0, 100.0))
        index = pd.DatetimeIndex([self.last_day - datetime.timedelta(days=1), self.last_day], tz=JST)
        return pd.DataFrame({"Close": [prev, last]}, index=index)

    def is_market_holiday(self, day):
        return day.weekday() >= 5

    def fetch_page_text(self, url, **kwargs):
        rate = self.divs.get(re.search(r"/quote/(\w+)\.T", url)[1], (4.0, 4.0))[0]
        return f"2.99\n%\n1株配当 （会社予想）\n用語\n{rate:.2f}\n円\n(\n2027/03\n)\nPER （会社予想）"

    def load_held(self):
        return self.held


class QuickPostsTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.old = (q.STATE_FILE, x_queue.QUEUE_FILE)
        q.STATE_FILE = os.path.join(self.tmp.name, "quick_state.json")
        x_queue.QUEUE_FILE = os.path.join(self.tmp.name, "x_queue.json")

    def tearDown(self):
        q.STATE_FILE, x_queue.QUEUE_FILE = self.old
        self.tmp.cleanup()

    def test_numbers_are_calculated_from_price_and_dividend(self):
        f = {"code": "9432", "name": "NTT", "price": 167.7, "div": 5.4, "yield": 5.4 / 167.7 * 100, "change": 0.0}
        post = q.single_post(f, datetime.date(2026, 11, 22), 0)
        budget = int(re.search(r"(\d+)万円", post).group(1)) * 10_000
        shares = int(budget // 16_770) * 100
        self.assertIn("NTT", post.splitlines()[0])  # 1行目に会社名と数字
        self.assertIn(f"{shares:,}株", post.splitlines()[0])
        self.assertIn(q.yen(shares * 5.4), post)
        self.assertIn("年間配当を1株5.4円として", post)  # 計算の前提を書く
        self.assertIn("約3.2%", post)
        self.assertNotIn("#", post)  # 新しい型はハッシュタグなし
        for ng in ("教えて", "買うべき", "おすすめ", "買いました", "保有して"):
            self.assertNotIn(ng, post)

    def test_everyday_label_uses_the_same_table_as_kujira(self):
        self.assertEqual(q.everyday_label(12_000), "2人でちょっといいディナー1回分")
        self.assertEqual(q.everyday_label(40_000), "温泉宿の1泊分")
        self.assertEqual(q.everyday_label(500), "")

    def test_bad_dividend_data_is_not_used(self):
        # 予想と実績が大きく違う・利回りが高すぎる会社は、配当の数字を使わない
        tools = FakeTools(prices={"9432": (100, 100), "9434": (100, 100)}, divs={"9432": (10.0, 3.0), "9434": (20.0, 20.0)})
        self.assertIsNone(q.facts(tools, "9432", "NTT", TODAY)["div"])
        self.assertIsNone(q.facts(tools, "9434", "ソフトバンク", TODAY)["div"])
        self.assertEqual(q.facts(tools, "8306", "三菱UFJ", TODAY)["div"], 4.0)
        # 株価が古い（1週間より前）ときは、その会社ごと使わない
        self.assertIsNone(q.facts(FakeTools(last_day=TODAY - datetime.timedelta(days=10)), "8306", "三菱UFJ", TODAY))

    def test_two_posts_a_day_use_different_companies(self):
        tools = FakeTools()
        first, second = q.build_yosan(tools, TODAY, 0), q.build_yosan(tools, TODAY, 1)
        self.assertTrue(first and second)
        names = [name for _, name in q.WIDE]
        used = lambda post: {n for n in names if n in post}  # noqa: E731
        self.assertFalse(used(first) & used(second))
        # 3日続けて見ても、同じ文面にならない
        posts = {q.build_yosan(tools, TODAY + datetime.timedelta(days=i), s) for i in range(3) for s in (0, 1)}
        self.assertEqual(len(posts), 6)

    def test_held_stock_gets_a_note(self):
        tools = FakeTools()
        code = q.dividend_stocks(tools, TODAY, 1)[0]["code"]
        self.assertTrue(q.build_yosan(tools, TODAY, 0, held={code}).endswith(q.HELD_NOTE))

    def test_ugoki_picks_the_biggest_mover_and_skips_quiet_days(self):
        tools = FakeTools(prices={"2914": (5857, 5265), "9432": (166, 167.7)}, divs={"2914": (204.0, 230.0)})
        post, ready = q.build_ugoki(tools, TODAY)
        self.assertTrue(ready)
        self.assertTrue(post.startswith("JTが今日-10.1%、終値5,265円📉"))
        self.assertIn("■5,265円 → 約3.9%（今ここ）", post)
        # ±2%以上の会社が無い日は出さない
        self.assertEqual(q.build_ugoki(FakeTools(prices={"9432": (166, 167.7)}), TODAY), ("", True))
        # 今日の終値がまだ入っていないときは、あとでやり直す
        self.assertEqual(q.build_ugoki(FakeTools(last_day=TODAY - datetime.timedelta(days=1)), TODAY), ("", False))

    def test_ugoki_shows_yield_table(self):
        f = {"code": "8411", "name": "みずほFG", "price": 7026.0, "change": -2.835, "div": 200.0, "yield": 200 / 7026 * 100, "term": "2027年3月期"}
        post = q.ugoki_post(f, 0)
        for line in ("■7,026円 → 約2.8%（今ここ）", "■6,660円 → 約3.0%", "■5,710円 → 約3.5%", "■5,000円 → 約4.0%", "4.0%になるのは、今より約29%下。"):
            self.assertIn(line, post.splitlines())
        # どの株価・配当でも、書いた株価での利回りは書いた数字以上で、今の株価より下に並ぶ
        for price in (167.7, 560.0, 999.0, 1850.0, 8906.0, 23000.0):
            for y in (0.8, 1.45, 2.4, 2.9, 2.96, 3.5, 6.5):
                g = {**f, "price": price, "div": price * y / 100, "yield": y}
                rows = re.findall(r"■([\d,.]+)円 → 約([\d.]+)%", q.ugoki_post(g, 1))
                prices, yields = [float(p.replace(",", "")) for p, _ in rows], [float(t) for _, t in rows]
                self.assertEqual(len(rows), 4)
                self.assertEqual(prices, sorted(set(prices), reverse=True))
                self.assertEqual(yields, sorted(set(yields)))
                for p, t in zip(prices[1:], yields[1:]):
                    self.assertGreaterEqual(g["div"] / p * 100, t - 1e-6)

    def test_ugoki_uses_next_mover_when_forecast_is_missing(self):
        tools = FakeTools(prices={"2914": (5857, 5265), "8411": (7231, 7026)}, divs={"2914": (204.0, 230.0), "8411": (200.0, 200.0)})
        page = tools.fetch_page_text
        with mock.patch.object(tools, "fetch_page_text", lambda url, **k: "" if "2914" in url else page(url)):
            self.assertTrue(q.build_ugoki(tools, TODAY)[0].startswith("みずほFGが今日-2.8%"))
        with mock.patch.object(tools, "fetch_page_text", lambda url, **k: ""):
            self.assertEqual(q.build_ugoki(tools, TODAY), ("", True))

    def test_prepare_books_each_post_once_at_shifted_times(self):
        tools = FakeTools(prices={"2914": (5857, 5265)}, divs={"2914": (204.0, 230.0)})
        q.prepare(tools, at(6, 30))
        queue = x_queue.load()
        self.assertEqual([i["time"] for i in queue], [x_queue.slot_time(TODAY, base) for base, _ in q.YOSAN_SLOTS])
        x_queue.enqueue(TODAY, [(x_queue.midday_time(TODAY), "今日の1銘柄", None)], x_queue.MIDDAY_UNTIL)  # 火曜の朝の回の分
        q.prepare(tools, at(9, 0))  # もう一度呼んでも二重には並べない。値動きは引け後まで作らない
        self.assertEqual(len(x_queue.load()), 3)
        q.prepare(tools, at(16, 25))  # 引け後の回で、値動きを1本並べる
        queue = x_queue.load()
        self.assertEqual(len(queue), 4)
        self.assertTrue(queue[-1]["post"].startswith("JTが今日"))
        q.prepare(tools, at(17, 25))
        self.assertEqual(len(x_queue.load()), 4)

    def test_prepare_skips_ugoki_on_weekends_and_late_slots(self):
        tools = FakeTools(prices={"2914": (5857, 5265)}, last_day=datetime.date(2026, 11, 20))
        q.prepare(tools, at(16, 25, day=22))  # 日曜：朝の分は時刻を過ぎたので見送り、夜の分だけ。値動きは出さない
        queue = x_queue.load()
        self.assertEqual(len(queue), 1)
        self.assertEqual(queue[0]["time"], x_queue.slot_time(datetime.date(2026, 11, 22), q.YOSAN_SLOTS[1][0]))

    def shogaku(self, day):
        slot = x_queue.slot_time(day, q.SHOGAKU_SLOT[0])
        return [i["post"] for i in x_queue.load() if i["date"] == day.isoformat() and i["time"] == slot]

    def test_shogaku_uses_previous_close_and_cheap_stocks_only(self):
        # 今日の途中の株価（999円）は使わず、前の日の終値と日付を書く
        tools = FakeTools(prices={c: (1500.0, 999.0) for c, _ in q.WIDE}, divs={c: (40.0, 40.0) for c, _ in q.WIDE})
        history = tools.get_history
        tools.get_history = lambda code: pd.concat([history(code).iloc[:1].set_axis([pd.Timestamp("2026-11-20", tz=JST)]), history(code)])
        post, code = q.build_shogaku(tools, TODAY, {})
        self.assertIn("株価1,500円（11/23終値）", post)
        self.assertIn("100株で約15万円", post)
        self.assertIn("■予想利回り 約2.7%", post)
        self.assertIn("■100株の年間配当 約4,000円（税引き前）", post)
        for ng in ("#", "じゃ、見ていこう", code, "999"):
            self.assertNotIn(ng, post)
        self.assertNotIn(code, {s["code"] for s in q.dividend_stocks(tools, TODAY, q.PER_DAY)})
        # 100株で20万円を超える会社しか無ければ出さない
        dear = FakeTools(prices={c: (2500.0, 2500.0) for c, _ in q.WIDE}, divs={c: (50.0, 50.0) for c, _ in q.WIDE}, last_day=TODAY - datetime.timedelta(days=1))
        q._div_cache.clear()
        self.assertEqual(q.build_shogaku(dear, TODAY, {}), ("", ""))

    def test_shogaku_rotates_companies_and_hooks(self):
        names = {n for _, n in q.WIDE}
        firsts, posts = [], []
        for i in range(7):
            day = datetime.date(2026, 11, 25) + datetime.timedelta(days=i)
            q.prepare(FakeTools(last_day=day - datetime.timedelta(days=1)), datetime.datetime.combine(day, datetime.time(8, 30), tzinfo=JST))
            posts += self.shogaku(day)
        self.assertEqual(len(posts), 7)  # 木曜は「今日の1銘柄」の予約が無いので、代わりに出る
        firsts = [p.splitlines()[0] for p in posts]
        companies = [p.splitlines()[2] for p in posts]
        self.assertEqual((len(set(firsts)), len(set(companies))), (7, 7))
        self.assertTrue(set(companies) <= names)

    def test_shogaku_rests_when_one_stock_is_booked(self):
        tools = FakeTools(last_day=TODAY - datetime.timedelta(days=1))
        q.prepare(tools, at(6, 0))
        self.assertEqual(self.shogaku(TODAY), [])  # 火曜の早朝は、まだ決めない
        x_queue.enqueue(TODAY, [(x_queue.midday_time(TODAY), "今日の1銘柄", None)], x_queue.MIDDAY_UNTIL)
        q.prepare(tools, at(8, 30))
        self.assertEqual(self.shogaku(TODAY), [])

    def test_shogaku_uses_company_forecast_not_yfinance(self):
        day = TODAY - datetime.timedelta(days=1)
        tools = FakeTools(prices={"8766": (560.0, 560.0)}, last_day=day)
        shown = {c: "2026-11-01" for c, _ in q.WIDE if c != "8766"}
        page = "1株配当 （会社予想）\n用語\n16.34\n円\n(\n2027/03\n)"
        with mock.patch.object(q, "dividend_stocks", return_value=[]), mock.patch.object(tools, "fetch_page_text", lambda url, **k: page), \
                mock.patch.object(tools, "divs", {"8766": (15.67, 15.67)}):
            post, code = q.build_shogaku(tools, TODAY, shown)
            self.assertEqual(code, "8766")
            self.assertIn("■配当予想 年16.34円（2027年3月期）", post)
        # 会社予想を読めないときは、yfinance の数字で埋めずに出さない
        with mock.patch.object(tools, "fetch_page_text", lambda url, **k: ""):
            self.assertEqual(q.build_shogaku(tools, TODAY, {}), ("", ""))

    def test_every_shogaku_hook_shows_the_amount(self):
        self.assertTrue(set(q.ABOUT) <= {c for c, _ in q.WIDE})
        self.assertTrue(all("{cost}" in h for h in q.SHOGAKU_HOOKS))


if __name__ == "__main__":
    unittest.main()
