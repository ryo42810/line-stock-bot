"""LINEに送れないときの動き（line_send.py と、送ったあとの流れ）。キーや通信は使わない"""
import datetime
import os
import sys
import tempfile
import unittest
from types import SimpleNamespace
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import requests  # noqa: E402

import app  # noqa: E402
import line_send  # noqa: E402
import note_topics  # noqa: E402
import notion_log  # noqa: E402
import price_alert as pa  # noqa: E402
from test_alert import STOCKS, FakeTools, at  # noqa: E402

TEXT = [{"type": "text", "text": "a"}]
LIMIT = SimpleNamespace(status_code=429, text='{"message":"You have reached your monthly limit."}')
DAY = datetime.date(2026, 12, 29)


def res(code):
    return SimpleNamespace(status_code=code, text="")


class PushTest(unittest.TestCase):
    def push(self, results, messages=TEXT):
        with mock.patch.object(line_send.requests, "post", side_effect=results) as post:
            try:
                line_send.push("t", "u", messages, sleep=lambda s: None)
                return post, None
            except line_send.LineSendError as e:
                return post, str(e)

    def test_monthly_limit_is_not_retried(self):
        post, error = self.push([LIMIT])
        self.assertEqual((post.call_count, error), (1, "LINE送信失敗: 429"))

    def test_temporary_error_is_retried_with_the_same_key(self):
        post, error = self.push([res(500), requests.ConnectionError(), res(200)])
        self.assertIsNone(error)
        self.assertEqual(len({c.kwargs["headers"]["X-Line-Retry-Key"] for c in post.call_args_list}), 1)

    def test_conflict_after_retry_means_already_accepted(self):
        self.assertIsNone(self.push([requests.Timeout(), res(409)])[1])

    def test_gives_up_after_three_tries(self):
        post, error = self.push([res(500)] * 3)
        self.assertEqual((post.call_count, error), (3, "LINE送信失敗: 500"))

    def test_five_messages_per_request(self):
        post, _ = self.push([res(200), res(200)], TEXT * 6)
        self.assertEqual(post.call_count, 2)


class LimitReachedTest(unittest.TestCase):
    """月の上限に達しているとき（LINEは全部429）"""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        old = os.getcwd()
        os.chdir(self.tmp.name)  # 記録のファイルは、一時フォルダに書く
        self.addCleanup(os.chdir, old)
        self.logged = []
        for p in (
            mock.patch.object(line_send.requests, "post", return_value=LIMIT),
            mock.patch.object(notion_log, "log_messages", lambda m, now=None, undelivered=False: self.logged.append(undelivered)),
            mock.patch.object(app, "LINE_FAILED", False),
        ):
            p.start()
            self.addCleanup(p.stop)

    def main(self, mode, **patches):
        env = mock.patch.dict(os.environ, {"GITHUB_EVENT_NAME": "schedule"})
        with env, mock.patch.object(sys, "argv", ["app.py", mode]), mock.patch.object(app, "schedule_gate", lambda *a, **k: (DAY, True)), \
                mock.patch.object(app, "latest_done", lambda mode: ""), mock.patch.multiple(app, **patches):
            app.main()

    def test_text_goes_to_notion_and_does_not_stop(self):
        self.assertFalse(app.send_line_text("a"))
        app.send_line_flex_message([], {"type": "bubble"}, DAY, False, TEXT)  # 朝の配信のカード
        self.assertEqual(self.logged, [True, True])

    def test_evening_posts_to_x_and_is_marked_done(self):
        posted = []
        news = {"post": "ニュース", "stocks": []}
        media = mock.patch.multiple(app.x_media, publish_images=lambda *a: {}, x_enabled=lambda: False, post_all_to_x=lambda posts: posted.extend(posts) or "")
        queue = mock.patch.object(app.x_queue, "enqueue", lambda *a, **k: None)
        with media, queue, mock.patch.object(app.news_posts, "build", lambda *a, **k: news), mock.patch.object(app.ai, "Client", lambda *a: None):
            with self.assertRaises(SystemExit) as stop:
                self.main(
                    "evening", load_history=lambda: {}, is_market_holiday=lambda d: False, evening_with_claude=lambda *a: ("まとめ", "なぜ動いたか", ""),
                    fetch_tdnet=lambda d: [], load_held=lambda: set(), fetch_market_data=lambda: [], kenri_found=lambda *a: (None, []),
                )
        self.assertEqual(stop.exception.code, 1)  # GitHub上では失敗として残る
        self.assertEqual(posted, [("なぜ動いたか", None)])
        self.assertEqual(app.load_state()["done"]["evening"], DAY.isoformat())  # あとの回がAIで作り直さない
        self.assertTrue(os.path.exists(app.NOTIFIED_FLAG))
        self.assertEqual(self.logged, [True])

    def test_topics_are_kept_for_kujira_note(self):
        topics = [{"title": f"ネタ{i}", "summary": "s", "outline": []} for i in range(note_topics.MIN_TOPICS)]
        with mock.patch.object(note_topics, "ask_claude", lambda *a: topics) as _, mock.patch.object(note_topics, "format_message", lambda *a: "候補"), \
                mock.patch.object(note_topics, "disclosure_text", lambda *a, **k: ("", [])), mock.patch.object(note_topics.ai, "Client", lambda *a: SimpleNamespace(model="m")):
            with self.assertRaises(SystemExit):
                self.main("topics", fetch_tdnet=lambda d: [], fetch_market_data=lambda: [])
        state = note_topics.load_state()
        self.assertEqual((state["done"], state["latest"]["date"], len(state["latest"]["topics"])), (DAY.isoformat(), DAY.isoformat(), len(topics)))

    def test_queue_run_does_not_fail(self):
        with mock.patch.object(app.x_queue, "run", lambda now, post, notify, *a, **k: notify("⏭ 見送り")):
            self.main("xqueue", now_jst=app.now_jst)  # 失敗で終わると、次の回への引き継ぎが止まる


class AlertTest(unittest.TestCase):
    def test_undelivered_alert_is_sent_again(self):
        tools = FakeTools({"5288": (1500, 1350, 1600), "3922": (2300, 2290, 2400), "^N225": (50000, 49900, 52000)})
        ok_push, calls = tools.push_line, []

        def push(messages):
            calls.append(messages)
            if len(calls) == 1:
                raise line_send.LineSendError("LINE送信失敗: 429")
            ok_push(messages)

        tools.push_line = push
        box = {"now": at(11, 52)}

        def sleep(sec):
            box["now"] += datetime.timedelta(seconds=sec)

        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(pa, "STATE_FILE", os.path.join(tmp, "a.json")), mock.patch.object(pa, "load_watchlist", lambda: STOCKS):
            with open(pa.STATE_FILE, "w", encoding="utf-8") as f:
                f.write('{"seeded": "2026-11-24", "done": {"close": "2026-11-24"}, "dd": {"5288": 0, "3922": 0}, "yield": {"5288": 5.0}}')
            pa.run(tools, lambda: box["now"], True, sleep=sleep)
            state = pa.load_state()
        self.assertEqual(len(calls), 2)  # 昼は届かず、引け後にもう一度
        self.assertIn("・アジアパイルHD −10.0%", tools.sent[0])
        self.assertEqual(state["drop"], {"5288": "2026-11-25"})
        self.assertEqual(state["done"], {"midday": "2026-11-25", "close": "2026-11-25"})


class NotionMarkTest(unittest.TestCase):
    def test_undelivered_mark(self):
        entry = {"title": "t", "kind": "朝の配信", "lines": [], "x_draft": False, "images": []}
        now = datetime.datetime(2026, 12, 29, 6, 45)
        self.assertEqual(notion_log.toggle_heading(entry, now), "06:45 朝｜t")
        self.assertEqual(notion_log.toggle_heading({**entry, "undelivered": True}, now), "06:45 【LINE未着】朝｜t")


if __name__ == "__main__":
    unittest.main()
