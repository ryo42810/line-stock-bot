"""LINEの注目株まわりを、Xに一覧で出す文章（chumoku_posts.py）のテスト"""
import datetime
import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

import chumoku_posts as cp  # noqa: E402
import kujira_rules  # noqa: E402

TODAY = datetime.date(2026, 12, 23)
PICKS = [
    {"code": "3776", "name": "ブロードバンドタワー", "category": "好材料", "price": 245.0, "headline": "通期業績を上方修正、特別配当実施で増配。"},
    {"code": "1518", "name": "三井松島ホールディングス", "category": "好材料", "price": 2353.0, "headline": "自己株式の取得枠設定を発表"},
    {"code": "9366", "name": "サンリツ", "category": "懸念材料", "price": 1245.0, "headline": "期末配当予想を無配に修正"},
    {"code": "2354", "name": "YE DIGITAL", "category": "決算", "price": 827.0, "headline": "本日第3四半期決算を発表予定"},
]


class MorningTest(unittest.TestCase):
    def test_lists_only_good_news(self):
        post = cp.morning_post(TODAY, PICKS)
        self.assertEqual(post, "12/23の注目株、好材料が出た2社📋\n\n・ブロードバンドタワー(3776) 通期業績を上方修正、特別配当実施で増配\n・三井松島HD(1518) 自己株式の取得枠設定を発表")
        self.assertNotIn("サンリツ", post)  # 懸念材料・決算は出さない
        self.assertEqual(kujira_rules.problem_of(post), "")

    def test_no_good_news_means_no_post(self):
        self.assertEqual(cp.morning_post(TODAY, [p for p in PICKS if p["category"] != "好材料"]), "")
        self.assertEqual(cp.morning_post(TODAY, []), "")

    def test_limits_rows(self):
        many = [{"code": str(1000 + i), "name": f"会社{i}", "category": "好材料", "headline": "増配"} for i in range(15)]
        post = cp.morning_post(TODAY, many)
        self.assertIn("好材料が出た10社", post)
        self.assertEqual(post.count("・"), 10)


class ResultTest(unittest.TestCase):
    def rows(self, changes, last=TODAY):
        return [{**p, "change": c, "last_date": last} for p, c in zip(PICKS, changes)]

    def test_result_of_good_news_only(self):
        post = cp.result_post(TODAY, self.rows([-1.26, 3.44, 24.1, 0.0]))
        self.assertEqual(post, "今朝の注目株（好材料の2社）、今日の答え合わせ📊\n平均 +1.1%（上昇1社／下落1社）\n\n📈 +3.4% 三井松島HD(1518)\n📉 -1.3% ブロードバンドタワー(3776)")

    def test_flat_is_counted(self):
        post = cp.result_post(TODAY, self.rows([0.0, 2.0, 0, 0]))
        self.assertIn("（上昇1社／下落0社／変わらず1社）", post)
        self.assertIn("➖ +0.0% ブロードバンドタワー(3776)", post)

    def test_waits_for_todays_close(self):
        # 今日の終値がまだ入っていない銘柄があれば、出さない
        rows = self.rows([1.0, 2.0, 0, 0])
        rows[1]["last_date"] = TODAY - datetime.timedelta(days=1)
        self.assertEqual(cp.result_post(TODAY, rows), "")
        self.assertEqual(cp.result_post(TODAY, []), "")


class EarningsTest(unittest.TestCase):
    EARNINGS = [{"code": "8227", "name": "しまむら", "note": "第3四半期"}, {"code": "8276", "name": "平和堂", "note": "第3四半期。"}]

    def test_tomorrow(self):
        post = cp.earnings_post(TODAY, datetime.date(2026, 12, 24), self.EARNINGS)
        self.assertEqual(post, "明日12/24に決算を出す会社📅\n\n・しまむら(8227) 第3四半期\n・平和堂(8276) 第3四半期")

    def test_next_business_day_after_weekend(self):
        friday = datetime.date(2026, 12, 25)
        post = cp.earnings_post(friday, datetime.date(2026, 12, 28), self.EARNINGS)
        self.assertTrue(post.startswith("12/28（月）に決算を出す会社📅"))  # 金曜の夕方は「明日」と書かない

    def test_empty(self):
        self.assertEqual(cp.earnings_post(TODAY, datetime.date(2026, 12, 24), []), "")


if __name__ == "__main__":
    unittest.main()
