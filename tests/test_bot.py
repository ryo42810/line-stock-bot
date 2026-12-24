"""キーや通信を使わない動作確認。プルリクエストを出すと check.yml から自動で動く。
手元で動かすとき: python -m unittest discover -s tests -v
"""
import datetime
import io
import os
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import pandas as pd  # noqa: E402
from openpyxl import Workbook  # noqa: E402

import app  # noqa: E402
import earnings_calendar  # noqa: E402
import kujira_posts  # noqa: E402
import news_posts  # noqa: E402
import note_topics  # noqa: E402
import ai  # noqa: E402
import x_media  # noqa: E402
import x_queue  # noqa: E402

JST = app.JST


def at(day, hour, minute):
    return datetime.datetime(2026, 11, day, hour, minute, tzinfo=JST)


def hm(text):
    """ "HH:MM" を、0時からの分にする"""
    h, m = map(int, text.split(":"))
    return h * 60 + m


class ScheduleGateTest(unittest.TestCase):
    """定時実行のずれ対策"""

    def gate(self, mode, now, done=""):
        waited = []
        result = app.schedule_gate(mode, now, True, done, sleep=waited.append)
        return result, waited

    def test_manual_run_never_waits(self):
        self.assertEqual(app.schedule_gate("morning", at(16, 3, 0), False), (datetime.date(2026, 11, 16), True))

    def test_too_early_does_nothing(self):
        (day, _), waited = self.gate("morning", at(16, 0, 43))
        self.assertIsNone(day)
        self.assertEqual(waited, [])

    def test_early_waits_until_target(self):
        (day, allow_x), waited = self.gate("morning", at(16, 4, 43))
        self.assertEqual((day, allow_x), (datetime.date(2026, 11, 16), True))
        self.assertEqual(waited, [2 * 60 * 60])

    def test_on_time_posts(self):
        (day, allow_x), waited = self.gate("morning", at(16, 7, 30))
        self.assertEqual((day, allow_x, waited), (datetime.date(2026, 11, 16), True, []))

    def test_late_morning_skips_x(self):
        (day, allow_x), _ = self.gate("morning", at(16, 10, 50))
        self.assertEqual((day, allow_x), (datetime.date(2026, 11, 16), False))

    def test_already_done_does_nothing(self):
        (day, _), _ = self.gate("morning", at(16, 7, 0), done="2026-11-16")
        self.assertIsNone(day)

    def test_evening_after_midnight_is_previous_day(self):
        # 金曜の夕方の回が、土曜の0:42に起動したとき → 金曜の分として動く（休場日扱いにしない）
        (day, allow_x), _ = self.gate("evening", at(14, 0, 42))
        self.assertEqual((day, allow_x), (datetime.date(2026, 11, 13), False))
        self.assertFalse(app.is_market_holiday(day))

    def test_latest_done_falls_back_to_local(self):
        # git が使えないところでは、手元の記録を使う（落ちない）
        old = app.subprocess.run
        app.subprocess.run = lambda *a, **k: (_ for _ in ()).throw(OSError("no git"))
        try:
            self.assertEqual(app.latest_done("morning"), app.load_state()["done"].get("morning", ""))
        finally:
            app.subprocess.run = old

    def test_evening_early_waits(self):
        (day, allow_x), waited = self.gate("evening", at(16, 14, 55))
        self.assertEqual((day, allow_x, waited), (datetime.date(2026, 11, 16), True, [2 * 60 * 60]))


class XQueueTest(unittest.TestCase):
    """Xの予約投稿：株ニュースは朝6:50ごろ、くじら枠は昼11:50ごろ、夕方は17:05ごろから1時間おき（日ごとに数分ずらす）"""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.old = x_queue.QUEUE_FILE
        x_queue.QUEUE_FILE = os.path.join(self.tmp.name, "x_queue.json")
        self.posted, self.lines, self.now = [], [], at(17, 7, 50)

    def tearDown(self):
        x_queue.QUEUE_FILE = self.old
        self.tmp.cleanup()

    def run_queue(self, start, relay=False):
        self.now = start

        def sleep(sec):
            self.now += datetime.timedelta(seconds=sec)

        def post(posts):
            self.posted.append((f"{self.now:%H:%M}", posts[0][0], posts[0][1]))
            return ""

        return x_queue.run(lambda: self.now, post, self.lines.append, sleep=sleep, relay=relay)

    def test_earlier_item_added_while_waiting_is_posted_on_time(self):
        # 8:29の予約を待っているあいだに、朝の回が7:21の予約を並べる（2026/12/24に実際に起きた。8:29まで気づかれずに遅れた）
        today = datetime.date(2026, 11, 24)
        x_queue.enqueue(today, [("08:29", "〇万円あったら", None)], "10:30")
        old_sync = x_queue.sync

        def arrive():
            if self.now >= at(24, 6, 45) and not any(i["post"] == "朝の注目株" for i in x_queue.load()):
                x_queue.sync = old_sync
                x_queue.enqueue(today, [("07:21", "朝の注目株", None)], "09:30")
                x_queue.sync = arrive

        x_queue.sync = arrive
        try:
            self.run_queue(at(24, 6, 20))
        finally:
            x_queue.sync = old_sync
        self.assertEqual([(t, p) for t, p, _ in self.posted], [("07:21", "朝の注目株"), ("08:29", "〇万円あったら")])

    def test_first_post_waits_until_its_time(self):
        waited = []
        day = datetime.date(2026, 11, 16)
        morning = hm(x_queue.slot_time(day, app.FIRST_POST_BASE["morning"]))
        evening = hm(x_queue.slot_time(day, app.FIRST_POST_BASE["evening"]))
        self.assertEqual(app.wait_for_first_post_time("morning", at(16, 6, 44), sleep=waited.append), (morning - (6 * 60 + 44)) * 60)
        self.assertEqual(app.wait_for_first_post_time("evening", at(16, 16, 57), sleep=waited.append), (evening - (16 * 60 + 57)) * 60)
        # 時刻を過ぎていたら待たない。ずっと前（手動実行など）も待たない
        self.assertEqual(app.wait_for_first_post_time("morning", at(16, 6, 58), sleep=waited.append), 0)
        self.assertEqual(app.wait_for_first_post_time("morning", at(16, 3, 0), sleep=waited.append), 0)
        self.assertEqual(len(waited), 2)

    def test_slot_time_avoids_round_minutes_and_moves_day_by_day(self):
        seen = set()
        for i in range(60):
            day = datetime.date(2026, 11, 1) + datetime.timedelta(days=i)
            for base in ("06:46", "11:47", "17:03", "18:04", "19:08", "07:21", "12:34", "18:39", "08:26", "21:13", "15:52", "17:52", "17:22"):
                t = hm(x_queue.slot_time(day, base))
                self.assertNotEqual(t % 5, 0)  # きりのいい分（:00・:05・:10…）は予約っぽく見えるので出さない
                self.assertTrue(hm(base) <= t <= hm(base) + x_queue.JITTER_MIN + 1)
                self.assertEqual(x_queue.slot_time(day, base), x_queue.slot_time(day, base))  # 同じ日は同じ時刻
            seen.add(x_queue.slot_time(day, "18:04"))
        self.assertGreater(len(seen), 4)  # 日によって分が変わる

    def test_midday_post_goes_out_at_its_time(self):
        today = datetime.date(2026, 11, 17)
        midday = x_queue.midday_time(today)
        x_queue.enqueue(today, [(midday, "今日の1銘柄", os.path.join(self.tmp.name, "none.png"))], x_queue.MIDDAY_UNTIL)
        self.run_queue(at(17, 7, 50))  # 4時間前に起動 → 昼の時刻まで待って出す（画像が無ければ文章だけ）
        self.assertEqual(self.posted, [(midday, "今日の1銘柄", None)])
        self.run_queue(at(17, 12, 10))  # 出したあとの回は何もしない（夕方の分は5時間より先）
        self.assertEqual(len(self.posted), 1)

    def test_waits_for_posts_that_arrive_later(self):
        # 13:20に起動した回は、まだ何も並んでいなくても夕方まで待つ。そのあいだに夕方の回が並べる
        today = datetime.date(2026, 11, 17)
        first, second = x_queue.evening_times(today)[:2]
        old_sync = x_queue.sync
        def arrive():
            if self.now >= at(17, 17, 0) and not x_queue.load():
                x_queue.sync = old_sync
                x_queue.enqueue(today, [(first, "明日の決算", None), (second, "株ニュース", None)], x_queue.EVENING_UNTIL)

        x_queue.sync = arrive
        try:
            self.run_queue(at(17, 13, 20))
        finally:
            x_queue.sync = old_sync
        # 2本目は、1回の起動の長さ（320分）を超えるので次の回に任せる
        self.assertEqual(self.posted, [(first, "明日の決算", None)])
        self.run_queue(at(17, 18, 32))
        self.assertEqual([p[:2] for p in self.posted], [(first, "明日の決算"), (second, "株ニュース")])

    def test_too_early_and_too_late(self):
        today = datetime.date(2026, 11, 17)
        x_queue.enqueue(today, [(x_queue.midday_time(today), "今日の1銘柄", None)], x_queue.MIDDAY_UNTIL)
        self.run_queue(at(17, 6, 0))  # 5時間より前 → 何もしない
        self.assertEqual(self.posted, [])
        self.run_queue(at(17, 14, 0))  # 13:30より後 → Xは見送ってLINEで知らせる
        self.assertEqual(self.posted, [])
        self.assertEqual(len(self.lines), 1)
        self.assertEqual(x_queue.load()[0]["status"], "skipped")

    def test_late_posts_keep_a_gap(self):
        # 夕方の回が遅れて、18:00と19:00の分がどちらも過ぎていたら、30分あけて出す
        today = datetime.date(2026, 11, 17)
        x_queue.enqueue(today, [("18:00", "A", None), ("19:00", "B", None)], x_queue.EVENING_UNTIL)
        self.run_queue(at(17, 20, 10))
        self.assertEqual([p[:2] for p in self.posted], [("20:10", "A"), ("20:40", "B")])

    def test_relay_hands_over_when_the_next_post_is_too_far(self):
        # 12/1の形：12:34に出したあと、次は18:44。1回の起動（320分）では待ち切れないので、待てるだけ待って次の回に引き継ぐ
        today = datetime.date(2026, 11, 17)
        x_queue.enqueue(today, [("12:34", "共感", None), ("18:44", "仮の数字", None)], "21:30")
        started = at(17, 12, 20)
        self.assertEqual(self.run_queue(started, relay=True), "relay")
        self.assertEqual([p[:2] for p in self.posted], [("12:34", "共感")])
        self.assertLessEqual(self.now - started, datetime.timedelta(minutes=x_queue.MAX_RUN_MIN))
        self.assertGreater(self.now - started, datetime.timedelta(minutes=x_queue.MAX_RUN_MIN - 2))  # すぐには終わらない（起動の空回りを防ぐ）
        # 引き継いだ回が18:44に出す。予約が無くなっても、夜のあいだ待ってから次の回に引き継ぐ（改善案 #6）
        second = self.now
        self.assertEqual(self.run_queue(self.now, relay=True), "relay")
        self.assertEqual([p[:2] for p in self.posted], [("12:34", "共感"), ("18:44", "仮の数字")])
        self.assertGreater(self.now - second, datetime.timedelta(minutes=x_queue.MAX_RUN_MIN - 2))

    def test_relay_keeps_going_overnight_and_posts_next_morning(self):
        # 12/3の形：夜に予約が無くなっても回を切らさず、次の朝の予約（8:34）を出す
        day2 = datetime.date(2026, 11, 18)
        x_queue.enqueue(day2, [("08:34", "〇万円", None)], "10:30")
        now = at(17, 22, 0)
        for _ in range(4):  # 22:00から320分ずつ引き継ぐ
            if self.run_queue(now, relay=True) != "relay":
                break
            now = self.now
        self.assertEqual([p[:2] for p in self.posted], [("08:34", "〇万円")])

    def test_relay_picks_up_a_post_added_while_waiting(self):
        # 引き継ぎを待つあいだに、早い時刻の予約が入ったら（夕方の回が18:04を並べた）、そちらを先に出す
        today = datetime.date(2026, 11, 17)
        x_queue.enqueue(today, [("21:18", "〇万円", None)], "23:30")
        old_sync = x_queue.sync

        def arrive():
            if self.now >= at(17, 17, 0) and len(x_queue.load()) == 1:
                x_queue.sync = old_sync
                x_queue.enqueue(today, [("17:30", "株ニュース", None)], x_queue.EVENING_UNTIL)

        x_queue.sync = arrive
        try:
            self.assertEqual(self.run_queue(at(17, 13, 0), relay=True), "relay")
        finally:
            x_queue.sync = old_sync
        self.assertEqual([p[:2] for p in self.posted], [("17:30", "株ニュース")])

    def test_without_relay_nothing_changes(self):
        # relay を付けない（手元で動かす）ときは、今までどおりすぐ終わって、あとの回に任せる
        today = datetime.date(2026, 11, 17)
        x_queue.enqueue(today, [("18:44", "仮の数字", None)], "21:30")
        started = at(17, 12, 40)
        self.assertIsNone(self.run_queue(started))
        self.assertEqual(self.now, started)
        self.assertEqual(self.posted, [])

    def test_morning_booking_from_the_evening_before(self):
        # 朝の回の予約は前の日の18:43から入っている。その回は次の日の分として扱い、早すぎるので何もしない
        self.assertEqual(app.target_day("morning", at(16, 18, 43)), datetime.date(2026, 11, 17))
        self.assertIsNone(app.schedule_gate("morning", at(16, 18, 43), True, "2026-11-16")[0])
        waited = []
        self.assertEqual(app.schedule_gate("morning", at(17, 1, 43), True, "2026-11-16", sleep=waited.append), (datetime.date(2026, 11, 17), True))
        self.assertEqual(waited, [5 * 60 * 60])


class RankingParseTest(unittest.TestCase):
    YUTAI = (
        "12月\n"
        "1 楽天グループ(株) 4755 東証PRM その他 最低投資金額 6.37万円 優待発生株数 100株 配当利回り（会社予想） --- 権利確定日 12月末日 <https://finance.yahoo.co.jp/quote/4755.T/incentive>\n"
        "3 ヒューリック(株) 3003 東証PRM 飲食料品 その他 最低投資金額 59.61万円 優待発生株数 300株 配当利回り（会社予想） 3.52% 権利確定日 12月末日 <https://finance.yahoo.co.jp/quote/3003.T/incentive>\n"
    )
    HAITO = (
        "153\n(株)サンゲツ <https://finance.yahoo.co.jp/quote/8130.T>\n8130\n東証PRM\n掲示板 <https://finance.yahoo.co.jp/quote/8130.T/forum>\n"
        "3,225\n11/13\n2027/03\n155.00\n+4.81\n%\n"
        "154\nいちごオフィスリート投資法人 <https://finance.yahoo.co.jp/quote/8975.T>\n8975\n東証\n掲示板 <https://finance.yahoo.co.jp/quote/8975.T/forum>\n"
        "90,000\n11/13\n2027/04\n4,500.00\n+5.00\n%\n"
    )

    def test_yutai_ranking(self):
        rows = kujira_posts.parse_yutai_ranking(self.YUTAI)
        self.assertEqual([r["code"] for r in rows], ["4755", "3003"])
        self.assertEqual(rows[0]["name"], "楽天グループ")
        self.assertIsNone(rows[0]["page_yield"])
        self.assertEqual((rows[1]["min_shares"], rows[1]["page_yield"], round(rows[1]["min_yen"])), (300, 3.52, 596100))

    def test_haito_ranking_skips_reit(self):
        rows = kujira_posts.parse_haito_ranking(self.HAITO)
        self.assertEqual(len(rows), 1)
        self.assertEqual((rows[0]["code"], rows[0]["name"], rows[0]["dividend"], rows[0]["page_yield"]), ("8130", "サンゲツ", 155.0, 4.81))

    def test_numbers_must_come_from_facts(self):
        facts = "配当利回り（会社予想）: 4.81%\n1株配当: 155円\n配当性向: 55%"
        self.assertTrue(kujira_posts.numbers_ok("利回り4.81%💰\n1株配当は155円", facts))
        self.assertFalse(kujira_posts.numbers_ok("利回り6.2%で過去最高", facts))

    def test_everyday_compare(self):
        import datetime
        day = datetime.date(2026, 11, 19)
        line = kujira_posts.everyday_compare(15500, day)
        self.assertEqual(line, "身近なものに置きかえると: 2人でちょっといいディナー1回分くらい")
        # 置きかえの言葉は材料に入るので、AIの文章にそのまま使える
        self.assertTrue(kujira_posts.numbers_ok("年間の配当で、2人でちょっといいディナー1回分くらい", line))
        # 金額ごとの区切り（100株の年間配当）
        for yen, label in [(1500, "ランチ1回分"), (4000, "ランチ数回分"), (8000, "1人のディナー1回分"),
                           (17500, "2人でちょっといいディナー1回分"), (30000, "温泉宿の1泊分"), (60000, "国内旅行1回分")]:
            self.assertEqual(kujira_posts.everyday_compare(yen, day), f"身近なものに置きかえると: {label}くらい")
        self.assertEqual(kujira_posts.everyday_compare(0, day), "")
        self.assertEqual(kujira_posts.everyday_compare(300, day), "")

    def one_haito(self, price, ai_post=None):
        """「今日の1銘柄」（高配当）を、通信なしで1本作る"""
        row = {"code": "8130", "name": "サンゲツ", "dividend": 155.0, "page_yield": 4.81, "fiscal": "2027/03"}
        day = datetime.date(2026, 12, 17)

        def enrich(tools, client, picks, today):
            for p in picks:
                p.update({"price": price, "price_date": datetime.date(2026, 12, 16), "signals": [], "yield_fmt": "配当4.8%"})
            return picks

        info = {"marketCap": 2e11, "payoutRatio": 0.5, "fiveYearAvgDividendYield": 4.7}
        writer = mock.patch.object(kujira_posts, "write_post", side_effect=lambda t, c, m, item, d: ai_post or item["fallback"])
        with mock.patch.object(app, "fetch_page_text", return_value=""), \
                mock.patch.object(kujira_posts, "parse_haito_ranking", return_value=[row]), \
                mock.patch.object(kujira_posts, "enrich", side_effect=enrich), \
                mock.patch.object(kujira_posts.yf, "Ticker", return_value=mock.Mock(info=info)), writer:
            return kujira_posts.build(app, None, "x", day, {"featured": {}})

    def test_one_stock_is_shogaku_kangen(self):
        # 少額×還元の形：合図・ハッシュタグ・銘柄コードなし、株価に日付、数字は材料にあるものだけ
        for price, cheap in ((1260.0, True), (3225.0, False)):
            item = self.one_haito(price)
            post, first = item["post"], item["post"].splitlines()[0]
            self.assertNotIn(kujira_posts.X_GO, post)
            self.assertNotIn("#", post)
            self.assertNotIn("8130", post)
            self.assertIn("円（12/16終値）", post)
            self.assertIn("■予想利回り 4.81%", post)
            self.assertIn("ただ、", post)
            self.assertTrue(kujira_posts.numbers_ok(post, item["facts"]), post)
            self.assertEqual("万円" in first, cheap)  # 高い銘柄では、1行目に金額を使わない
            self.assertEqual("買える金額" in item["facts"], cheap)

    def test_one_stock_removes_go_and_tags_from_ai(self):
        post = self.one_haito(1260.0, "すごくない？🤔\nじゃ、見ていこう🐳\n\nサンゲツ\n\n#株 #株クラ")["post"]
        self.assertEqual(post, "すごくない？🤔\n\nサンゲツ")

    def one_yutai(self, price, shares):
        row = {"code": "3003", "name": "ヒューリック", "min_shares": shares, "page_yield": 3.52, "min_yen": 1.0}

        def enrich(tools, client, picks, today):
            for p in picks:
                p.update({"price": price, "price_date": datetime.date(2026, 12, 14), "signals": [], "yield_fmt": "配当3.5%", "yutai": "カタログギフト3,000円相当", "min_shares": shares})
            return picks

        with mock.patch.object(app, "fetch_page_text", return_value=""), \
                mock.patch.object(kujira_posts, "parse_yutai_ranking", return_value=[row]), \
                mock.patch.object(kujira_posts, "enrich", side_effect=enrich):
            return kujira_posts.build(app, None, "x", datetime.date(2026, 12, 15), {"featured": {}})

    def test_one_yutai_uses_min_shares(self):
        item = self.one_yutai(1987.5, 300)
        self.assertIn("300株で約59.6万円", item["post"])
        self.assertIn("株価1,987.5円（12/14終値）", item["post"])
        self.assertNotIn("万円", item["post"].splitlines()[0])
        self.assertTrue(kujira_posts.numbers_ok(item["post"], item["facts"]), item["post"])
        self.assertNotIn("#", item["post"])
        self.assertIn("約9.0万円で優待", self.one_yutai(900.0, 100)["post"].splitlines()[0])

    def test_post_entry_and_go(self):
        # 合図はどこでも同じ言い回し。投稿の種類ごとに入り方を指定している
        self.assertEqual(app.X_GO, kujira_posts.X_GO)
        self.assertEqual(app.X_GO, news_posts.X_GO)
        self.assertIn(app.X_GO, app.X_POST_STYLE)
        for kind in ("matome", "kaisetsu", "news", "movers", "earnings", "buy"):
            self.assertIn(kind, app.X_ENTRY)
        self.assertNotIn("↓↓", app.X_EXAMPLE_NEWS + app.X_EXAMPLE_BUY)
        # 1行目に銘柄名が入っていても、問いかけなら補わない／銘柄名だけなら補う
        self.assertEqual(app.ensure_x_format("今日+15%の〇〇(1234)、なんで上がった？🚀\n本文", "H"), "今日+15%の〇〇(1234)、なんで上がった？🚀\n本文")
        self.assertTrue(app.ensure_x_format("①カネコ種苗(1376)\n本文", "H").startswith("H\n"))
        lines = kujira_posts.build_kaisetsu(datetime.date(2026, 11, 18))["fallback"].splitlines()
        self.assertEqual(lines[1], app.X_GO)

    def test_kaisetsu_has_no_stock_codes(self):
        for topic in kujira_posts.KAISETSU_TOPICS:
            self.assertFalse(x_media.codes_in_post(" ".join(topic["facts"])))
            self.assertGreaterEqual(len(topic["facts"]), 3)

    def test_plan_covers_monday_to_thursday(self):
        self.assertEqual(sorted(kujira_posts.PLAN), [0, 1, 2, 3])


class EarningsCalendarTest(unittest.TestCase):
    def test_parse_workbook(self):
        wb = Workbook()
        ws = wb.active
        ws.append(["９月に四半期末又は期末を迎えた決算発表予定会社の一覧"])
        ws.append(["決算発表予定日", "コード", "会社名", "Issue Name", "決算期末", "業種名", "Industry", "種別", "Fiscal", "市場区分", "Market"])
        ws.append([datetime.datetime(2026, 11, 16), 2158, "ＦＲＯＮＴＥＯ", "FRONTEO", None, "サービス業", "", "第２四半期", "", "グロース", ""])
        ws.append([datetime.datetime(2026, 11, 16), "130A", "あい　ホールディングス", "", None, "", "", "本決算", "", "プライム", ""])
        buf = io.BytesIO()
        wb.save(buf)
        rows = earnings_calendar.parse_workbook(buf.getvalue())
        self.assertEqual([(r["code"], r["name"], r["market"]) for r in rows], [("2158", "FRONTEO", "グロース"), ("130A", "あいホールディングス", "プライム")])
        earnings_calendar._cache = rows
        try:
            found = earnings_calendar.scheduled_on(datetime.date(2026, 11, 16), ["2158"])
            self.assertEqual(found[0]["code"], "2158")
            self.assertIn("★FRONTEO(2158)", earnings_calendar.as_text(found, ["2158"]))
            self.assertEqual(earnings_calendar.scheduled_on(datetime.date(2026, 11, 17)), [])
        finally:
            earnings_calendar._cache = None


class ImageTest(unittest.TestCase):
    """画像が落ちずに作れるか（見た目は人が確認する）"""

    @staticmethod
    def history(code):
        idx = pd.date_range("2025-11-17", periods=250, freq="B")
        return pd.DataFrame({"Close": [1000 + i * 2 + (i % 7) * 15 for i in range(250)]}, index=idx)

    def test_render_all(self):
        stock = {"code": "8130", "name": "サンゲツ", "category": "高配当", "price": 3225.0, "change": -0.4,
                 "yield_fmt": "配当4.8%", "headline": "1株配当155円（会社予想）・配当性向55%", "signals": ["25日線から-3.2%"]}
        with tempfile.TemporaryDirectory() as d:
            for theme in (True, False):
                x_media.MIDNIGHT = theme
                card = x_media.render_stock_card(os.path.join(d, "card.png"), "今朝のニュース銘柄", "材料が出た注目の3銘柄", [stock, stock], x_media.COLORS["green"], self.history, "2026.11.16（月）")
                perf = x_media.render_performance_chart(os.path.join(d, "perf.png"), [{"name": "サンゲツ", "code": "8130", "change": 2.5}, {"name": "東名", "code": "4439", "change": -1.0}], "買い場候補の成績", "2026.11.13")
                self.assertGreater(os.path.getsize(card), 10000)
                self.assertGreater(os.path.getsize(perf), 10000)
            x_media.MIDNIGHT = True
            single = x_media.render_single_card(
                os.path.join(d, "single.png"), "今日の1銘柄", "高配当株", stock,
                [("株価（前営業日終値）", "3,225", "円"), ("配当利回り（会社予想）", "4.81", "%"), ("配当性向", "", "%")],
                [("利回りの水準", "4.81%", "過去5年の平均は4.5%（いまは0.3ポイント高い）"), ("株主優待", "", "自社商品の詰め合わせ" * 6), ("PBR", "", ""),
                 ("気になる点", "", "配当性向は55%でやや高め")], self.history, "2026.11.19（木）", "配当を見るときのチェック表",
            )
            self.assertGreater(os.path.getsize(single), 10000)
            six = x_media.render_points_card(os.path.join(d, "weekly.png"), "今週の株ニュース", "11/09〜11/13の会社発表を集計", ["優待の新設・再開：8社（A社、B社、C社など）"] * 6, "2026.11.14（土）")
            self.assertGreater(os.path.getsize(six), 10000)
            for topic in kujira_posts.KAISETSU_TOPICS:
                points = x_media.render_points_card(os.path.join(d, "points.png"), topic["title"], "配当・優待の見方", topic["facts"], "2026.11.18（水）")
                self.assertGreater(os.path.getsize(points), 10000)


class NewsPostsTest(unittest.TestCase):
    """優待・配当ニュース"""

    @staticmethod
    def item(code, name, title, pubdate="2026-11-13 15:30:00"):
        return {"code": code, "name": name, "title": title, "pubdate": pubdate, "url": ""}

    def test_classify(self):
        cases = {
            "株主優待制度の再導入に関するお知らせ": "優待新設",
            "配当予想の修正（無配）及び株主優待制度の廃止に関するお知らせ": "優待廃止",
            "株主優待制度の変更（拡充）に関するお知らせ": "優待拡充",
            "株主優待制度の一部変更に関するお知らせ": "優待変更",
            "配当予想の修正(増配）及び記念株主優待実施に関するお知らせ": "増配",
            "通期業績予想および配当予想の修正（増配）に関するお知らせ": "増配",
            "自己株式の取得及び自己株式立会外買付取引（ToSTNeT-3）による自己株式の買付けに関するお知らせ": "自社株買い",
            "自己株式の取得状況に関するお知らせ": None,
            "通期業績予想の上方修正に関するお知らせ": "上方修正",
            "業績予想の修正に関するお知らせ": "業績修正",
            "株式会社Ａに対する公開買付けの開始に関するお知らせ": "TOB・MBO",
            "自己株式の公開買付けの結果に関するお知らせ": None,
            "株式分割及び株式分割に伴う定款の一部変更に関するお知らせ": "株式分割",
            "Ｂ社との資本業務提携に関するお知らせ": "提携・M&A",
            "株主優待実施の見送りに関するお知らせ": None,
            "2027年3月期 第2四半期決算短信": None,
        }
        for title, kind in cases.items():
            self.assertEqual(news_posts.classify(title), kind, title)

    def test_pick_news_orders_and_skips_posted(self):
        items = [
            self.item("1111", "Ａ社", "配当予想の修正（増配）に関するお知らせ"),
            self.item("2222", "Ｂ社", "株主優待制度の廃止に関するお知らせ"),
            self.item("3333", "Ｃ社", "株主優待制度の導入に関するお知らせ"),
            self.item("3333", "Ｃ社", "配当予想の修正（増配）に関するお知らせ"),
        ]
        news = news_posts.pick_news(items)
        self.assertEqual([(d["code"], d["kind"]) for d in news], [("3333", "優待新設"), ("2222", "優待廃止"), ("1111", "増配")])
        self.assertEqual(news[0]["name"], "C社")
        posted = {news_posts.doc_key(items[1]): "2026-11-13"}
        self.assertNotIn("2222", [d["code"] for d in news_posts.pick_news(items, posted=posted)])

    def test_choose_keeps_axis_and_prefers_known_companies(self):
        news = news_posts.pick_news([
            self.item("1111", "小さい優待", "株主優待制度の導入に関するお知らせ"),
            self.item("2222", "大きい修正", "業績予想の修正に関するお知らせ"),
            self.item("3333", "小さい修正", "業績予想の修正に関するお知らせ"),
            self.item("4444", "中くらいTOB", "Ｃ社に対する公開買付けの開始に関するお知らせ"),
            self.item("5555", "大きい増配", "配当予想の修正（増配）に関するお知らせ"),
        ])
        picked = news_posts.choose(news, {"2222": 0, "5555": 1, "4444": 2})
        # 1社1論点：知られた会社（順位のある会社）の中で、優待・配当・自社株買いのニュースを先にする
        self.assertEqual([d["code"] for d in picked], ["5555"])
        # 知られた会社に軸のニュースが無ければ、知られた会社のほかのニュース
        picked = news_posts.choose(news, {"2222": 0, "4444": 2})
        self.assertEqual([d["code"] for d in picked], ["2222"])
        # 知られた会社が1社も無ければ、今までどおり軸のニュースから
        picked = news_posts.choose(news, {})
        self.assertEqual([d["code"] for d in picked], ["1111"])

    def test_market_line(self):
        rows = [{"symbol": "^N225", "name": "日経平均", "value": "50,123", "change": 0.82}]
        self.assertEqual(news_posts.market_line(rows), "日経平均は50,123円（+0.82%）")
        self.assertEqual(news_posts.market_line([]), "")
        # 決まった型の文章は、1行目に会社名が入る（相場の行は入れない）
        post = news_posts.fallback_post([{"name": "A社", "code": "1111", "kind": "増配", "point": "年間配当を60円から70円に増額"}], "今日", rows)
        self.assertTrue(post.startswith("A社(1111)が増配を発表"))
        self.assertIn("年間配当を60円から70円に増額", post)
        self.assertNotIn("日経平均", post)

    def test_numbers_must_come_from_pdf(self):
        source = "年間配当金 60円 → 70円"
        self.assertTrue(news_posts.numbers_ok("①A社(1111)\n年間配当を60円から70円に増額", source + " 1111"))
        self.assertFalse(news_posts.numbers_ok("年間配当を80円に増額", source))

    def test_weekly_summary(self):
        sat = datetime.date(2026, 11, 14)
        self.assertEqual(news_posts.week_days(sat)[0], datetime.date(2026, 11, 9))
        items = [
            self.item("3333", "Ｃ社", "株主優待制度の導入に関するお知らせ"),
            self.item("2222", "Ｂ社", "株主優待制度の廃止に関するお知らせ"),
            self.item("1111", "Ａ社", "配当予想の修正（増配）に関するお知らせ"),
        ]
        news_posts._cap_rank = {}
        weekly = news_posts.build_weekly(app, items, sat, {})
        self.assertIn("優待の新設・再開 1社", weekly["post"])
        self.assertIn("11/09〜11/13", weekly["post"])
        self.assertEqual(weekly["points"][0], "優待の新設・再開：1社（C社）")
        self.assertEqual(news_posts.build_weekly(app, [], sat, {}), {})


class NoteTopicsTest(unittest.TestCase):
    """徹底解説のネタ候補（毎日16:00）"""

    def test_gate_targets_1600(self):
        waited = []
        day, _ = app.schedule_gate("topics", at(16, 14, 3), True, "", sleep=waited.append)
        self.assertEqual((day, waited), (datetime.date(2026, 11, 16), [(57 + 60) * 60]))
        self.assertIsNone(app.schedule_gate("topics", at(16, 18, 0), True, "2026-11-16")[0])
        # 4時間より早い回は何もしない。日付をまたいで起動した回は、前の日の分として動く
        self.assertIsNone(app.schedule_gate("topics", at(16, 10, 3), True, "")[0])
        self.assertEqual(app.schedule_gate("topics", at(17, 0, 40), True, "")[0], datetime.date(2026, 11, 16))

    def test_relay_when_too_early_and_not_sent(self):
        # 改善案 #16：8:37に起動した回（12/11）は、前の日の分は送信済みで、16:00までは7時間以上ある
        # → 16:00の4時間50分前（11:10）まで待ってから次の回に引き継ぐ
        self.assertEqual(app.topics_relay_wait(at(16, 8, 37), "2026-11-15"), (7 * 60 + 23 - 290) * 60)
        # とても早い回（4:03）は待てるだけ（320分）待って、もう一度引き継ぐ
        self.assertEqual(app.topics_relay_wait(at(16, 4, 3), "2026-11-15"), app.TOPICS_RELAY_MAX_MIN * 60)
        # 引き継いだ先の回は、5時間前より後に始まるので、ふつうに16:00まで待って送る
        self.assertEqual(app.schedule_gate("topics", at(16, 11, 10), True, "2026-11-15", sleep=[].append)[0], datetime.date(2026, 11, 16))

    def test_no_relay_when_sent_or_at_night_or_in_time(self):
        self.assertEqual(app.topics_relay_wait(at(16, 8, 37), "2026-11-16"), 0)  # 今日の分は送信済み
        self.assertEqual(app.topics_relay_wait(at(16, 2, 0), "2026-11-15"), 0)  # 夜中は引き継がない
        self.assertEqual(app.topics_relay_wait(at(16, 12, 0), "2026-11-15"), 0)  # 5時間前より後は、その回が待って送る
        self.assertEqual(app.topics_relay_wait(at(16, 18, 40), "2026-11-15"), 0)  # 16:00を過ぎた回は、その回が送る

    def test_parse_topics(self):
        text = '結果です。\n{"topics": [{"title": "日銀が利上げ", "summary": "銀行株に追い風", "related": "銀行"}, {"title": "", "summary": "x", "related": ""}]}'
        self.assertEqual(note_topics.parse_topics(text), [{"title": "日銀が利上げ", "summary": "銀行株に追い風", "related": "銀行", "outline": []}])
        with_outline = '{"topics": [{"title": "A", "summary": "B", "related": "", "outline": ["何が起きたか", "背景", "影響"]}]}'
        self.assertEqual(note_topics.parse_topics(with_outline)[0]["outline"], ["何が起きたか", "背景", "影響"])
        self.assertEqual(note_topics.parse_topics("JSONなし"), [])

    def test_text_after_search_only(self):
        from types import SimpleNamespace as N
        response = N(content=[N(type="text", text="調べます"), N(type="server_tool_use"), N(type="web_search_tool_result"), N(type="text", text="答え")])
        self.assertEqual(note_topics.text_of(response), ("答え", True))

    def test_fallback_mixes_kinds(self):
        news = [
            {"code": "1111", "name": "A", "kind": "自社株買い", "title": "自己株式の取得"},
            {"code": "2222", "name": "B", "kind": "自社株買い", "title": "自己株式の取得"},
            {"code": "3333", "name": "C", "kind": "増配", "title": "増配"},
        ]
        self.assertEqual([t["related"] for t in note_topics.fallback_topics(news)], ["A(1111)", "C(3333)", "B(2222)"])

    def test_message(self):
        topics = [{"title": f"ネタ{i}", "summary": "サマリ", "related": ""} for i in range(5)]
        text = note_topics.format_message(datetime.date(2026, 11, 16), datetime.date(2026, 11, 16), topics, True)
        self.assertIn("11/16の時事ネタ", text)
        self.assertIn("⑤ ネタ4", text)
        self.assertIn("note：トピック", text)
        long = [{"title": "長い" * 20, "summary": "あ" * 400, "related": "", "outline": ["構成" * 30] * 3} for _ in range(7)]
        self.assertLessEqual(len(note_topics.format_message(datetime.date(2026, 11, 16), datetime.date(2026, 11, 15), long, True)), 4900)


class BudgetTest(unittest.TestCase):
    """使いすぎ防止（ai.py）"""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.old_dir = ai.BUDGET_DIR
        ai.BUDGET_DIR = ai.Path(self.tmp.name) / "budget"

    def tearDown(self):
        ai.BUDGET_DIR = self.old_dir
        self.tmp.cleanup()

    def test_cycle_starts_on_credit_day(self):
        self.assertEqual(ai.cycle_start(datetime.date(2026, 11, 15)), datetime.date(2026, 11, 9))
        self.assertEqual(ai.cycle_start(datetime.date(2026, 12, 8)), datetime.date(2026, 11, 9))
        self.assertEqual(ai.cycle_start(datetime.date(2026, 12, 9)), datetime.date(2026, 12, 9))
        self.assertEqual(ai.cycle_start(datetime.date(2027, 1, 3)), datetime.date(2026, 12, 9))

    def test_switches_to_saver_over_budget(self):
        day = datetime.date(2026, 11, 20)
        self.assertEqual(ai.choose_model(day), ai.PRIMARY_MODEL)
        ai.record("morning", day, ai.BUDGET_USD - 1)
        ai.record("topics", day, 0.5)
        self.assertEqual(ai.choose_model(day), ai.PRIMARY_MODEL)
        ai.record("evening", day, 0.6)
        self.assertEqual(ai.choose_model(day), ai.SAVER_MODEL)
        # 次の期間になったら、また Fable に戻る
        self.assertEqual(ai.choose_model(datetime.date(2026, 12, 9)), ai.PRIMARY_MODEL)

    def test_cost(self):
        from types import SimpleNamespace as N
        usage = N(input_tokens=1_000_000, output_tokens=100_000, server_tool_use=N(web_search_requests=3))
        self.assertAlmostEqual(ai.cost_of(N(model="claude-fable-5-2", usage=usage)), 8 + 4 + 0.03)
        self.assertAlmostEqual(ai.cost_of(N(model="claude-sonnet-5-5", usage=usage)), 2 + 1 + 0.03)

    def test_client_falls_back_and_records(self):
        from types import SimpleNamespace as N
        calls = []

        class Raw:
            def __init__(self):
                self.messages = self

            def stream(self, **kw):
                calls.append((kw["model"], kw["max_tokens"], kw.get("output_config", {}).get("effort")))
                if kw["model"] == ai.PRIMARY_MODEL:
                    raise ai.anthropic.APIConnectionError(request=None)
                message = N(model=kw["model"], usage=N(input_tokens=1000, output_tokens=100), content=[N(type="text", text="ok")])

                class Stream:
                    def __enter__(self):
                        return N(get_final_message=lambda: message)

                    def __exit__(self, *a):
                        return False

                return Stream()

        day = datetime.date(2026, 11, 20)
        client = ai.Client("morning", day, raw=Raw())
        res = client.messages.create(model="x", max_tokens=600, messages=[{"role": "user", "content": "hi"}], effort="high")
        self.assertEqual(ai.text_of(res), "ok")
        self.assertEqual(calls, [(ai.PRIMARY_MODEL, ai.THINKING_MIN_TOKENS, "high"), (ai.SAVER_MODEL, 8000, None)])
        self.assertGreater(ai.spent(day), 0)


class PostFormatTest(unittest.TestCase):
    def test_hashtags_replace_ai_tags(self):
        # 2026/12/16から、どの投稿にもハッシュタグを付けない。AIが書いた分も消す
        self.assertEqual(kujira_posts.HASHTAGS, "")
        text = app.add_hashtags("今日の1銘柄はサンゲツ(8130)💰\n#適当なタグ", kujira_posts.HASHTAGS)
        self.assertEqual(text, "今日の1銘柄はサンゲツ(8130)💰")
        # 付けると決めたときは、最後の行に付く
        self.assertTrue(app.add_hashtags("本文\n#適当なタグ", "#株 #株クラ").endswith("本文\n\n#株 #株クラ"))

    def test_diary_template_is_not_auto_posted_text(self):
        self.assertIn("自動投稿はしません", kujira_posts.DIARY_TEMPLATE)


if __name__ == "__main__":
    unittest.main()


def test_week_ahead_schedule():
    import week_ahead
    sunday = datetime.date(2026, 11, 22)
    days = week_ahead.next_week(sunday)
    assert days[0] == datetime.date(2026, 11, 23) and days[-1] == datetime.date(2026, 11, 27)
    lines = week_ahead.schedule_lines(app, days)
    assert lines[0].startswith("・11/23（月） 休場")
    assert any("11月末権利の権利付き最終日" in l for l in lines)
    sq = week_ahead.schedule_lines(app, week_ahead.next_week(datetime.date(2026, 12, 6)))
    assert any("メジャーSQ" in l for l in sq)


class NotionLogTest(unittest.TestCase):
    def test_page_id_from_url(self):
        import notion_log
        url = "https://www.notion.so/LINE-bot-0123456789abcdef0123456789abcdef?pvs=4"
        self.assertEqual(notion_log.page_id_from(url), "0123456789abcdef0123456789abcdef")
        self.assertEqual(notion_log.page_id_from("01234567-89ab-cdef-0123-456789abcdef"), "0123456789abcdef0123456789abcdef")
        self.assertEqual(notion_log.page_id_from(""), "")

    def test_to_entries(self):
        import notion_log
        flex = {
            "type": "flex",
            "altText": "【11/16(月)】今日の注目株 1銘柄",
            "contents": {"type": "carousel", "contents": [
                {"type": "bubble", "body": {"type": "box", "layout": "vertical", "contents": [
                    {"type": "text", "text": "楽天 (4755)"},
                    {"type": "box", "layout": "vertical", "contents": [{"type": "text", "text": "利回り: 1.0%"}]},
                ]}},
            ]},
        }
        messages = [
            flex,
            {"type": "text", "text": "ぶっちゃけ優待が強い👀\n\n①楽天\n\n#株クラ #NISA"},
            {"type": "image", "originalContentUrl": "https://example.com/a.png", "previewImageUrl": "https://example.com/a.png"},
            {"type": "text", "text": "📝 ネタ候補\n・NVIDIAの決算\n・円安"},
            {"type": "text", "text": "⚠️ エラーが起きました"},
        ]
        entries = notion_log.to_entries(messages, "朝の配信")
        self.assertEqual(len(entries), 4)
        self.assertEqual(entries[0]["title"], "【11/16(月)】今日の注目株 1銘柄")
        self.assertEqual(entries[0]["lines"], ["楽天 (4755)", "利回り: 1.0%"])
        self.assertTrue(entries[1]["x_draft"])
        # ハッシュタグの無いX下書きは、送る側が知らせたものだけX下書きとして扱う（2026/12/16）
        plain = "東宝、年初来高値かぁ。\n\n配当も増えてる👀"
        self.assertFalse(notion_log.to_entries([{"type": "text", "text": plain}], "朝の配信")[0]["x_draft"])
        notion_log.mark_x_draft(plain)
        self.addCleanup(notion_log.X_DRAFTS.clear)
        self.assertTrue(notion_log.to_entries([{"type": "text", "text": plain}], "朝の配信")[0]["x_draft"])
        self.assertEqual(entries[1]["images"], ["https://example.com/a.png"])
        self.assertEqual(entries[3]["kind"], "通知")

        now = datetime.datetime(2026, 11, 17, 6, 45, tzinfo=JST)
        card = notion_log.toggle_block(entries[0], now)
        self.assertEqual(card["toggle"]["rich_text"][0]["text"]["content"], "06:45 朝｜【11/16(月)】今日の注目株 1銘柄")
        self.assertEqual([b["type"] for b in card["toggle"]["children"]], ["bulleted_list_item"] * 2)
        x = notion_log.toggle_block(entries[1], now)
        self.assertTrue(x["toggle"]["rich_text"][0]["text"]["content"].startswith("06:45 朝｜X下書き："))
        self.assertEqual([b["type"] for b in x["toggle"]["children"]], ["paragraph", "image"])
        topics = notion_log.toggle_children(entries[2])
        self.assertEqual([b["bulleted_list_item"]["rich_text"][0]["text"]["content"] for b in topics], ["NVIDIAの決算", "円安"])
        self.assertEqual(notion_log.day_title(now.date()), "11/17(火)の配信")

    def test_long_line_is_split(self):
        import notion_log
        entry = {"title": "t", "kind": "朝の配信", "lines": ["あ" * 4500], "x_draft": False, "images": []}
        blocks = notion_log.toggle_children(entry)
        self.assertEqual(len(blocks), 3)
        self.assertTrue(all(len(b["bulleted_list_item"]["rich_text"][0]["text"]["content"]) <= 2000 for b in blocks))

    def test_no_keys_does_nothing(self):
        import notion_log
        old = {k: os.environ.pop(k, None) for k in ("NOTION_TOKEN", "NOTION_PAGE_ID")}
        try:
            notion_log.log_messages([{"type": "text", "text": "test"}])  # 通信せずに終わる
        finally:
            for k, v in old.items():
                if v is not None:
                    os.environ[k] = v
