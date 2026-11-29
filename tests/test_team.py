"""くじらチームの共通ルール（kujira_rules.py）とNotionへの写し（team_sync.py）の動作確認。キーや通信は使わない"""
import os
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import kujira_rules  # noqa: E402
import kyokan_posts  # noqa: E402
import team_sync  # noqa: E402
import x_media  # noqa: E402


class RulesTest(unittest.TestCase):
    def test_common_rules_come_from_guideline(self):
        self.assertIn("関西弁は使わない", kujira_rules.COMMON_RULES)
        self.assertIn("反応を頼む言い方をしない", kujira_rules.COMMON_RULES)
        self.assertNotIn("bot-common", kujira_rules.COMMON_RULES)
        self.assertNotIn("{", kujira_rules.COMMON_RULES)  # 依頼文に足しても形が崩れないように

    def test_fallback_when_guideline_is_missing(self):
        self.assertEqual(kujira_rules.common_rules("/no/such/file.md"), kujira_rules.FALLBACK_RULES)
        with tempfile.NamedTemporaryFile("w", suffix=".md", encoding="utf-8", delete=False) as f:
            f.write("# 印のないファイル\n- なにか\n")
        self.assertEqual(kujira_rules.common_rules(f.name), kujira_rules.FALLBACK_RULES)
        os.unlink(f.name)

    def test_problem_of(self):
        self.assertEqual(kujira_rules.problem_of("配当金が入ったの、みんな毎回確認してます？"), "")
        self.assertIn("反応を頼む", kujira_rules.problem_of("1位と理由を教えてください👀"))
        self.assertIn("NGワード", kujira_rules.problem_of("この株は絶対上がる"))

    def test_every_post_passes_the_same_gate(self):
        self.assertEqual(x_media.check_post("東宝、年初来高値かぁ。\n\n#株 #株クラ"), "")
        self.assertIn("反応を頼む", x_media.check_post("気になる人はフォローしてね"))
        self.assertIn("NGワード", x_media.check_post("今すぐ買え"))
        self.assertTrue(x_media.check_post(" "))

    def test_lists_are_shared(self):
        self.assertIs(kyokan_posts.ASK_WORDS, kujira_rules.ASK_WORDS)
        self.assertEqual(kyokan_posts.HASHTAGS, kujira_rules.HASHTAGS)
        self.assertEqual(x_media.X_NG_WORDS, list(kujira_rules.NG_WORDS))


class SyncTest(unittest.TestCase):
    def test_to_blocks(self):
        md = "# 題\n\n説明の文\n\n## 見出し\n- 一つ目\n  - 中の行\n<!-- 印 -->\n### 小見出し\n"
        kinds = [(b["type"], b[b["type"]]["rich_text"][0]["text"]["content"]) for b in team_sync.to_blocks(md)]
        self.assertEqual(kinds, [
            ("paragraph", "説明の文"), ("heading_2", "見出し"), ("bulleted_list_item", "一つ目"),
            ("bulleted_list_item", "└ 中の行"), ("heading_3", "小見出し"),
        ])

    def test_real_files_convert(self):
        for _, path in team_sync.PAGES:
            with open(path, encoding="utf-8") as f:
                blocks = team_sync.to_blocks(f.read())
            self.assertGreater(len(blocks), 3)
            for b in blocks:
                self.assertLessEqual(len(b[b["type"]]["rich_text"][0]["text"]["content"]), team_sync.TEXT_LIMIT)

    def test_sync_does_nothing_without_keys(self):
        with mock.patch.dict(os.environ, {"NOTION_TOKEN": "", "NOTION_PAGE_ID": ""}), mock.patch.object(team_sync.requests, "get") as get:
            self.assertEqual(team_sync.sync(), 0)
            get.assert_not_called()

    def test_sync_replaces_pages(self):
        calls = []

        def fake(method):
            def run(url, **kwargs):
                calls.append((method, url.replace(team_sync.API, ""), kwargs.get("json")))
                res = mock.Mock()
                res.raise_for_status = lambda: None
                if method == "get" and url.endswith("/blocks/" + "a" * 32 + "/children"):
                    res.json = lambda: {"results": [{"id": "p1", "type": "child_page", "child_page": {"title": "くじらチーム｜共通ガイドライン"}}], "has_more": False}
                elif method == "get":
                    res.json = lambda: {"results": [{"id": "old", "type": "paragraph"}], "has_more": False}
                else:
                    res.json = lambda: {"id": "p2"}
                return res
            return run

        env = {"NOTION_TOKEN": "t", "NOTION_PAGE_ID": "https://www.notion.so/x-" + "a" * 32}
        with mock.patch.dict(os.environ, env), mock.patch.object(team_sync.requests, "get", fake("get")), \
                mock.patch.object(team_sync.requests, "post", fake("post")), mock.patch.object(team_sync.requests, "patch", fake("patch")), \
                mock.patch.object(team_sync.requests, "delete", fake("delete")):
            self.assertEqual(team_sync.sync(), 2)
        self.assertEqual([c[1] for c in calls if c[0] == "post"], ["/pages"])  # 指摘ログのページだけ新しく作る
        self.assertEqual(len([c for c in calls if c[0] == "delete"]), 2)  # 古い中身を消してから入れ直す
        first_patch = next(c for c in calls if c[0] == "patch")
        self.assertEqual(first_patch[2]["children"][0]["type"], "quote")


class DoLogTest(unittest.TestCase):
    """Xに出した・はじいた・失敗した投稿を、1行ずつ記録する"""

    def test_log_rows(self):
        import datetime
        import json
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "do_log.jsonl")
            posts = [("東宝、年初来高値かぁ。\n映画の優待って強い。", None), ("気になる人はフォローしてね", None), ("失敗する投稿", None)]

            def fake_post(text, image=None):
                if "失敗" in text:
                    raise RuntimeError("投稿失敗 500")
                return "123"

            with mock.patch.object(x_media, "DO_LOG_FILE", path), mock.patch.object(x_media, "x_enabled", lambda: True), \
                    mock.patch.object(x_media, "post_to_x", fake_post), mock.patch.object(x_media.time, "sleep", lambda s: None):
                x_media.post_all_to_x(posts)
            rows = [json.loads(line) for line in open(path, encoding="utf-8")]
        self.assertEqual([r["result"] for r in rows], ["posted", "blocked", "failed"])
        self.assertEqual(rows[0]["head"], "東宝、年初来高値かぁ。 映画の優待って強い。")
        self.assertTrue(rows[0]["detail"].endswith("/status/123"))
        self.assertIn("反応を頼む", rows[1]["detail"])
        self.assertRegex(rows[0]["date"], r"^\d{4}-\d{2}-\d{2}$")

    def test_log_failure_does_not_stop_posting(self):
        with mock.patch.object(x_media, "DO_LOG_FILE", "/no/such/dir/do_log.jsonl"):
            x_media.log_do("本文", "posted")  # 例外を出さない


if __name__ == "__main__":
    unittest.main()
