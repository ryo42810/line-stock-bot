"""値下がりアラート（price_alert.py）の動作確認。キーや通信は使わない"""
import datetime
import os
import sys
import tempfile
import unittest
from types import SimpleNamespace

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

import openpyxl  # noqa: E402
import pandas as pd  # noqa: E402

import alert_image  # noqa: E402
import app  # noqa: E402
import price_alert as pa  # noqa: E402

JST = app.JST
TODAY = datetime.date(2026, 11, 25)  # 水曜


def at(hour, minute, day=25):
    return datetime.datetime(2026, 11, day, hour, minute, tzinfo=JST)


def bars(prev, last, high, last_day=TODAY):
    """日足2本（前日・当日）。high は52週高値として前日の高値に入れる"""
    index = pd.DatetimeIndex([last_day - datetime.timedelta(days=1), last_day], tz=JST)
    return pd.DataFrame({"Close": [prev, last], "High": [high, last]}, index=index)


STOCKS = {
    "5288": {"name": "アジアパイルHD", "groups": [pa.DIEGO], "div": 70.0, "max_yield": 5.63, "verdict": "◎ 合格"},
    "3922": {"name": "PRTIMES", "groups": [pa.GROWTH], "div": None, "max_yield": None, "verdict": ""},
}


class FakeTools:
    """株価を決まった数字で返す。prices: {コード or "^N225": (前日の終値, 今日の終値, 52週高値)}"""

    def __init__(self, prices, last_day=TODAY, tdnet=(), image_dir=None):
        self.prices, self.last_day, self.tdnet, self.sent, self.images = prices, last_day, list(tdnet), [], []
        if image_dir:  # 画像を作る回（公開はせず、URLだけ決まった形で返す）
            self.x_media = SimpleNamespace(
                image_path=lambda day, kind: os.path.join(image_dir, f"{day:%Y-%m-%d}-{kind}.png"),
                publish_images=lambda paths, day: {p: "https://example.com/" + os.path.basename(p) for p in paths},
                line_image_message=lambda url: {"type": "image", "originalContentUrl": url, "previewImageUrl": url},
            )
        self.yf = SimpleNamespace(Ticker=lambda symbol: SimpleNamespace(history=lambda **kw: self._bars(symbol)))

    def _bars(self, symbol):
        key = symbol[:-2] if symbol.endswith(".T") else symbol
        if key not in self.prices:
            return pd.DataFrame({"Close": [], "High": []}, index=pd.DatetimeIndex([], tz=JST))
        return bars(*self.prices[key], last_day=self.last_day)

    def is_market_holiday(self, day):
        return day.weekday() >= 5

    def fetch_tdnet(self, days):
        return self.tdnet

    def push_line(self, messages):
        self.sent += [m["text"] for m in messages if m["type"] == "text"]
        self.images += [m["originalContentUrl"] for m in messages if m["type"] == "image"]

    def send_line_text(self, text):
        self.sent.append(text)


def fresh_state(**extra):
    state = {"done": {}, "dd": {}, "yield": {}, "drop": {}, "seeded": "2026-11-24", "dd_levels": list(pa.DD_LEVELS), "yield_levels": list(pa.YIELD_LEVELS)}
    state.update(extra)
    return state


class StageTest(unittest.TestCase):
    def test_each_stage_is_reported_once(self):
        recorded, hit = pa.step(0, 10.5, pa.DD_LEVELS, pa.DD_RESET)
        self.assertEqual((recorded, hit), (10, 10))
        self.assertEqual(pa.step(recorded, 12.0, pa.DD_LEVELS, pa.DD_RESET), (10, None))  # 同じ段階は知らせない
        self.assertEqual(pa.step(recorded, 15.2, pa.DD_LEVELS, pa.DD_RESET), (15, 15))  # 次の段階は知らせる

    def test_jumping_two_stages_reports_the_deepest_only(self):
        self.assertEqual(pa.step(0, 21.0, pa.DD_LEVELS, pa.DD_RESET), (20, 20))
        self.assertEqual(pa.step(20, 31.0, pa.DD_LEVELS, pa.DD_RESET), (30, 30))
        self.assertEqual(pa.step(30, 45.0, pa.DD_LEVELS, pa.DD_RESET), (40, 40))

    def test_stage_is_reported_again_after_recovering(self):
        self.assertEqual(pa.step(20, 18.0, pa.DD_LEVELS, pa.DD_RESET), (20, None))  # 少し戻っただけでは外さない
        self.assertEqual(pa.step(20, 16.0, pa.DD_LEVELS, pa.DD_RESET), (15, None))  # 3ポイント以上戻ったら -20% の記録を外す
        self.assertEqual(pa.step(15, 20.1, pa.DD_LEVELS, pa.DD_RESET), (20, 20))  # もう一度 -20% まで下がったら知らせる
        self.assertEqual(pa.step(10, 5.0, pa.DD_LEVELS, pa.DD_RESET), (0, None))


class EvaluateTest(unittest.TestCase):
    def quotes(self, prices):
        return {code: pa.quote(bars(*p), TODAY) for code, p in prices.items()}

    def test_big_drop_is_reported_once_a_day(self):
        quotes = self.quotes({"5288": (1500, 1350, 1600), "3922": (2300, 2290, 2400)})
        nikkei = pa.quote(bars(50000, 49800, 52000), TODAY)
        state = fresh_state(dd={"5288": 15, "3922": 0}, **{"yield": {"5288": 4.5}})
        hits = pa.evaluate(STOCKS, quotes, state, TODAY, nikkei)
        self.assertEqual(hits, {"drops": ["5288"], "dd": [], "yield": [], "ranking": []})
        text = "\n".join(pa.summary_lines(STOCKS, quotes, hits, nikkei, {"5288": ["業績予想の修正に関するお知らせ"]}, True))
        self.assertIn("急落 1（くわしくは下の表）", text)
        self.assertIn("■ 急落：相場全体は大きく下げていません。銘柄ごとの材料を確認", text)
        self.assertIn("・アジアパイルHD −10.0%　開示：「業績予想の修正に関するお知らせ」", text)
        self.assertNotIn("PRTIMES", text)
        # 同じ日の次の回では、同じ銘柄の急落を知らせない
        self.assertFalse(pa.has_hits(pa.evaluate(STOCKS, quotes, state, TODAY, nikkei)))

    def test_drop_under_threshold_is_not_reported(self):
        quotes = self.quotes({"5288": (1500, 1385, 1500)})  # -7.7%
        state = fresh_state(dd={"5288": 0}, **{"yield": {"5288": 4.5}})
        self.assertFalse(pa.has_hits(pa.evaluate(STOCKS, quotes, state, TODAY, None)))

    def test_drawdown_stage_and_yield_level(self):
        # 52週高値 2000 → 1690（-15.5%）。1株配当70円 → 利回り4.14%（4.0%の段階に届く）
        quotes = self.quotes({"5288": (1700, 1690, 2000)})
        state = fresh_state(dd={"5288": 10}, **{"yield": {"5288": 0}})
        hits = pa.evaluate(STOCKS, quotes, state, TODAY, None)
        self.assertEqual((hits["dd"], hits["yield"]), ([(15, "5288")], [(4, "5288")]))
        self.assertEqual((state["dd"]["5288"], state["yield"]["5288"]), (15, 4.0))
        sections = pa.build_sections(STOCKS, quotes, hits, None)
        self.assertEqual([title for title, _ in sections], ["52週高値から −15%に到達", "配当利回り 4%超え（Diego式・マスター）"])
        row = sections[0][1][0]
        self.assertEqual((row["name"], row["groups"], row["hot"]), ("アジアパイルHD", [pa.DIEGO], {"dd", "yield"}))
        self.assertAlmostEqual(row["yield"], 70 / 1690 * 100)
        # 画像を作れなかったときは、文章に銘柄を1行ずつ書く
        text = "\n".join(pa.summary_lines(STOCKS, quotes, hits, None, {}, False))
        self.assertIn("■ 52週高値から −15%に到達\n・アジアパイルHD 1,690円 −0.6%｜高値から −15.5%｜利回り 4.14%", text)
        self.assertFalse(pa.has_hits(pa.evaluate(STOCKS, quotes, state, TODAY, None)))  # 2回目は知らせない

    def test_buy_price_follows_the_sheet_rule(self):
        q = {"low": 1339.0, "price": 1423.0}
        # Diego式：1株配当÷実績4期の最高利回り（70÷5.63%＝1243.3円）。52週安値は使わない（2026/12/23にスプシが変わった）
        self.assertAlmostEqual(pa.buy_target(STOCKS["5288"], q), 70 / 0.0563)
        self.assertAlmostEqual(pa.buy_gap(STOCKS["5288"], q), 14.45, places=1)
        ncd = {"name": "NCD", "groups": [pa.DIEGO, pa.GROWTH], "div": 140.0, "max_yield": 4.26}
        self.assertAlmostEqual(pa.buy_target(ncd, {"low": 2254.0, "price": 2314.0}), 140 / 0.0426)  # スプシは 3286.4円（前は安値×115%の2592.1円）
        # 最高利回りが3%より低い銘柄は、3%で計算する（スプシのコアは 1株配当÷3%）
        self.assertAlmostEqual(pa.buy_target({**STOCKS["5288"], "max_yield": 2.1}, q), 70 / 0.03)
        # 利回りのデータが無いDiego式の銘柄と、成長株は、買いたい価格を出さない
        self.assertIsNone(pa.buy_target({**STOCKS["5288"], "max_yield": None}, q))
        self.assertIsNone(pa.buy_gap({**STOCKS["5288"], "max_yield": None}, q))
        self.assertIsNone(pa.buy_target(STOCKS["3922"], {"low": 1971.0, "price": 2298.0}))
        self.assertIsNone(pa.buy_gap(STOCKS["3922"], {"low": 1971.0, "price": 2100.0}))

    def test_table_cell_for_buy_column(self):
        import alert_image

        base = {"price": 1000.0, "change": -1.0, "dd": 12.0, "yield": None}
        cell = lambda **kw: alert_image.cells({**base, **kw})["gap"][0]  # noqa: E731
        self.assertEqual(cell(gap=-3.0), "買い時")
        self.assertEqual(cell(gap=-3.0, caution=True), "要確認")  # 安いが、スプシの「決算の注意」が要確認
        self.assertEqual(cell(gap=4.2, caution=True), "あと4.2%")
        self.assertEqual(cell(gap=None, judge="業績OK"), "業績OK")  # 成長株は、スプシの判定を書く
        self.assertEqual(cell(gap=None), "—")
        self.assertEqual([pa.growth_judge(t) for t in ("🔵 業績OK(分割で検討)", "🟡 業績OKだが注意の印あり", "⚪ 待ち(減益予想)", None)], ["業績OK", "注意あり", "減益予想", ""])

    def test_changing_stages_only_records_position(self):
        # -30%・-40% を足す前の記録（-20%まで通知済み）で、すでに -35% にいる銘柄：足した回は知らせず、記録だけ進める
        quotes = self.quotes({"5288": (1310, 1300, 2000)})
        state = fresh_state(dd={"5288": 20}, **{"yield": {"5288": 4.5}})
        state.pop("dd_levels")
        self.assertFalse(pa.has_hits(pa.evaluate(STOCKS, quotes, state, TODAY, None)))
        self.assertEqual((state["dd"]["5288"], state["dd_levels"]), (30, list(pa.DD_LEVELS)))
        # 次の回からは、新しい段階に届いたら知らせる
        quotes = self.quotes({"5288": (1300, 1190, 2000)})  # -40.5%
        self.assertEqual(pa.evaluate(STOCKS, quotes, state, TODAY, None)["dd"], [(40, "5288")])

    def test_growth_stock_has_no_yield_alert(self):
        stocks = {"3922": {"name": "PRTIMES", "groups": [pa.GROWTH], "div": 100.0, "max_yield": None, "verdict": ""}}
        quotes = self.quotes({"3922": (2000, 1990, 2050)})
        state = fresh_state(dd={"3922": 0})
        self.assertFalse(pa.has_hits(pa.evaluate(stocks, quotes, state, TODAY, None)))
        self.assertEqual(state["yield"], {})

    def test_first_run_and_new_stock_only_record_position(self):
        quotes = self.quotes({"5288": (1700, 1690, 2000)})
        state = fresh_state()
        state.pop("seeded")
        self.assertFalse(pa.has_hits(pa.evaluate(STOCKS, quotes, state, TODAY, None)))  # 初回は記録するだけ
        self.assertEqual(state["dd"]["5288"], 15)
        state = fresh_state()  # 2回目以降に足した銘柄も、記録するだけ
        self.assertFalse(pa.has_hits(pa.evaluate(STOCKS, quotes, state, TODAY, None)))
        self.assertEqual(state["dd"]["5288"], 15)

    def test_market_wide_fall_sends_ranking_once_a_day(self):
        quotes = self.quotes({"5288": (1500, 1440, 1500), "3922": (2300, 2150, 2300)})
        nikkei = pa.quote(bars(50000, 48400, 52000), TODAY)  # -3.2%
        state = fresh_state(dd={"5288": 0, "3922": 0}, **{"yield": {"5288": 4.5}})
        hits = pa.evaluate(STOCKS, quotes, state, TODAY, nikkei)
        self.assertEqual(hits["ranking"], ["3922", "5288"])
        self.assertEqual(pa.build_sections(STOCKS, quotes, hits, nikkei)[0][0], "相場全体の下げ（日経平均 −3.2%）：下げ幅ランキング")
        self.assertFalse(pa.has_hits(pa.evaluate(STOCKS, quotes, state, TODAY, nikkei)))


class ImageTest(unittest.TestCase):
    def row(self, i):
        return {"code": f"{1000 + i}", "name": f"銘柄{i}", "groups": [pa.DIEGO], "price": 1000.0 + i, "change": -8.5, "dd": 21.0, "gap": 3.0, "yield": 4.2, "hot": {"change"}}

    def test_table_image_is_drawn(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "alert.png")
            rows = [self.row(1), {**self.row(2), "name": "とても長い名前の会社ホールディングスグループ", "groups": [pa.DIEGO, pa.GROWTH], "yield": None, "gap": None}]
            alert_image.render(path, "値下がりアラート 11/25（水）引け後（終値）", "日経平均 48,123（−1.2%）", [("急落（前日比 −8%以上）", rows)])
            self.assertGreater(os.path.getsize(path), 10000)

    def test_long_table_is_split_into_pages(self):
        sections = [("急落", [self.row(i) for i in range(20)]), ("高値から", [self.row(i) for i in range(20)])]
        paged = alert_image.pages(sections, max_rows=28)
        self.assertEqual([[(title, len(rows)) for title, rows in page] for page in paged], [[("急落", 20), ("高値から", 8)], [("高値から（続き）", 12)]])


class WatchlistTest(unittest.TestCase):
    def workbook(self):
        wb = openpyxl.Workbook()
        ws = wb.active
        ws.title = "Diego式"
        ws.append([None, "Diego式スクリーニング（…）", "条件：…"])
        ws.append(["めも", "判定", "買い時", "銘柄名", "配当利回り(みんかぶ)", "株価", "コード", "1株配当(11/16の利回り×株価から逆算)", "52週安値", "買いたい価格(1株配当÷「実績4期の最高利回り」。利回りは3%を下限にする。52週安値は参考で、価格には使わない)", "決算の注意"])
        ws.append([None, "◎ 合格", "🟢 買い時", "ＮＣＤ", 0.0608, 2304.0, 4783.0, 140.0, 2254.0, 3286.4, None])
        ws.append([None, "○ 合格（BPS未確認）", "⚪ 待ち", "構造計画研究所ホールディングス", 0.0424, 2595.0, "208A", 110.0, 2513.0, None, "要確認"])
        ws.append(["即買い", "△ BPSで不合格", "⚪ 待ち", "佐藤商事", 0.0428, 2454.0, 8065.0, 105.0, 2107.0, None, None])
        ws.append([None, "× 利回り3%未満", "🟢 買い時", "日宣", 0.028, 1179.0, 6543.0, 33.0, 1130.0, 1100.0, None])
        ws.append([None, "◎ 合格", "🟡 圏内(決算要確認)", "ロジネット ジャパン", 0.0346, 1240.0, 9027.0, 43.0, 932.5, 1000.0, "要確認"])
        ws = wb.create_sheet("成長株スクリーニング")
        ws.append(["コード", "銘柄名", "業種", "買い時の判定(注意の印で判定。価格は参考)"])
        ws.append(["【抽出条件】2026-11-14時点", None, None, None])
        ws.append([3922.0, "ＰＲＴＩＭＥＳ", "商業サービス", "🔵 業績OK(分割で検討)"])
        ws.append(["285A", "キオクシアホールディングス", "半導体", "⚪ 待ち(減益予想)"])
        ws.append([8065.0, "佐藤商事", "卸売", "🟡 業績OKだが注意の印あり"])
        ws = wb.create_sheet("実績利回り")
        ws.append(["コード", "銘柄名", "実績4期の最高利回り(判定に使用)", "使った期数"])
        ws.append([4783, "ＮＣＤ", 0.0426, 4])
        ws.append([9999, "一覧に無い会社", 0.05, 4])
        ws.append([8065, "佐藤商事", None, 1])
        ws.append([9027, "ロジネット ジャパン", 0.043, 4])
        ws.append(["208A", "構造計画研究所ホールディングス", 0.045, 4])
        return wb

    def test_reads_both_tabs(self):
        stocks = pa.parse_workbook(self.workbook())
        self.assertEqual(set(stocks), {"4783", "208A", "8065", "3922", "285A", "9027"})  # 判定が × の日宣は対象外
        self.assertEqual(stocks["4783"], {"name": "NCD", "groups": [pa.DIEGO], "div": 140.0, "max_yield": 4.26, "verdict": "◎ 合格", "caution": False, "judge": ""})
        self.assertIsNone(stocks["8065"]["max_yield"])  # 利回りのデータが無い銘柄
        self.assertNotIn("9999", stocks)
        # スプシが買いたい価格を出していない（空欄の）銘柄は、利回りのデータがあっても使わない（スプシに合わせる）
        self.assertIsNone(stocks["208A"]["max_yield"])
        self.assertIsNone(pa.buy_target(stocks["208A"]))
        self.assertAlmostEqual(pa.buy_target(stocks["9027"]), 43 / 0.043)  # スプシと同じ 1000円
        # 決算の注意（Diego式）と、成長株の判定
        self.assertEqual((stocks["9027"]["caution"], stocks["4783"]["caution"]), (True, False))
        self.assertEqual((stocks["3922"]["judge"], stocks["285A"]["judge"], stocks["8065"]["judge"]), ("業績OK", "減益予想", "注意あり"))
        self.assertEqual(stocks["208A"]["name"], "構造計画研究所HD")
        self.assertEqual(stocks["8065"]["groups"], [pa.DIEGO, pa.GROWTH])
        self.assertEqual(stocks["285A"]["groups"], [pa.GROWTH])
        self.assertIsNone(stocks["3922"]["div"])

    def test_master_watching_stocks_are_added(self):
        wb = self.workbook()
        ws = wb.create_sheet("マスター")
        ws.append(["企業名", "証券コード", "1株配当", "状況", "業績チェック(○良い/△まちまち/×悪い。決算ごとに更新。空欄=未確認)", "業績チェックの状態(自動。OK/要更新/未確認)"])
        ws.append(["山洋電気", 6516.0, 200.0, "検討中", "○", "OK"])
        ws.append(["ジャックス", 8584.0, 205.0, "検討中", "×", "OK"])
        ws.append(["ベルパーク", 9441.0, 144.0, "検討中", None, "未確認"])
        ws.append(["パーク24", 4666.0, 65.0, "検討中", "×", "OK"])
        ws.append(["フジクラ", 5803.0, 80.0, "購入済", None, "未確認"])
        ws.append(["ＮＣＤ", 4783.0, 999.0, "検討中", "×", "OK"])
        ws.append(["ＰＲＴＩＭＥＳ", 3922.0, None, "検討中", "△", "OK"])
        ws = wb.create_sheet("買い時チェック")
        ws.append(["企業名", "現在株価", "買いたい価格(採用)：手入力→希望利回り→1株配当÷「実績4期の最高利回り(下限3%)」", "注意点"])
        ws.append(["山洋電気", 4855.0, 6666.7, "増配30%超の直後(過去の利回りと比べにくい)"])
        ws.append(["ジャックス", 3405.0, 4024.1, "業績×"])
        ws.append(["ベルパーク", 3210.0, 3096.8, "業績未確認 増配30%超の直後(過去の利回りと比べにくい)"])
        ws.append(["パーク24", 1818.5, None, "業績×"])
        ws.append(["ＮＣＤ", 2423.0, 1.0, "業績×"])
        ws.append(["ＰＲＴＩＭＥＳ", 2298.0, None, "業績△"])
        stocks = pa.parse_workbook(wb)
        self.assertNotIn("5803", stocks)  # 「検討中」でない銘柄は入れない
        sanyo = stocks["6516"]
        self.assertEqual((sanyo["name"], sanyo["groups"], sanyo["div"], sanyo["caution"]), ("山洋電気", [pa.MASTER], 200.0, False))
        self.assertAlmostEqual(pa.buy_target(sanyo), 6666.7)
        self.assertAlmostEqual(pa.yield_of(sanyo, {"price": 4000.0}), 5.0)  # マスターの銘柄も、配当利回りを出す
        self.assertEqual((stocks["8584"]["caution"], stocks["9441"]["caution"]), ("要注意", "未確認"))
        self.assertEqual((pa.buy_target(stocks["4666"]), stocks["4666"]["judge"]), (None, "業績×"))  # 買いたい価格が無い銘柄は、業績チェックを書く
        # Diego式にもある銘柄は、区分を足すだけ（買いたい価格・配当・注意はDiego式のまま）
        ncd = stocks["4783"]
        self.assertEqual((ncd["groups"], ncd["div"], ncd["caution"]), ([pa.DIEGO, pa.MASTER], 140.0, False))
        self.assertAlmostEqual(pa.buy_target(ncd), 140 / 0.0426)
        self.assertEqual((stocks["3922"]["groups"], stocks["3922"]["judge"]), ([pa.GROWTH, pa.MASTER], "業績△"))
        import alert_image

        cell = lambda **kw: alert_image.cells({"price": 1000.0, "change": -1.0, "dd": 12.0, "yield": None, **kw})["gap"][0]  # noqa: E731
        self.assertEqual((cell(gap=-3.0, caution="要注意"), cell(gap=-3.0, caution="未確認"), cell(gap=-3.0, caution=True)), ("要注意", "未確認", "要確認"))

    def test_missing_tab_is_an_error(self):
        wb = self.workbook()
        del wb["成長株スクリーニング"]
        with self.assertRaises(pa.WatchlistError):
            pa.parse_workbook(wb)

    def test_clean_code(self):
        self.assertEqual([pa.clean_code(v) for v in (4783.0, "208a", " 1301 ", "【抽出条件】", None, 12345)], ["4783", "208A", "1301", "", "", ""])


class SlotTest(unittest.TestCase):
    def holiday(self, day):
        return day.weekday() >= 5

    def test_slots_through_the_day(self):
        self.assertEqual(pa.next_slot(at(9, 0), {"close": "2026-11-24"}, self.holiday)[:2], ("midday", TODAY))
        self.assertEqual(pa.next_slot(at(12, 0), {"midday": "2026-11-25", "close": "2026-11-24"}, self.holiday)[:2], ("close", TODAY))
        self.assertEqual(pa.next_slot(at(14, 31), {"close": "2026-11-24"}, self.holiday)[:2], ("close", TODAY))  # 昼の分は14:30で見送る
        self.assertIsNone(pa.next_slot(at(18, 0), {"midday": "2026-11-25", "close": "2026-11-25"}, self.holiday))

    def test_yesterdays_close_is_kept_until_morning(self):
        self.assertEqual(pa.next_slot(at(7, 0), {"close": "2026-11-21"}, self.holiday)[:2], ("close", datetime.date(2026, 11, 24)))
        self.assertEqual(pa.next_slot(at(8, 31), {"close": "2026-11-21"}, self.holiday)[:2], ("midday", TODAY))

    def test_weekend_has_nothing(self):
        saturday = at(12, 0, day=28)
        self.assertIsNone(pa.next_slot(saturday, {"midday": "2026-11-27", "close": "2026-11-27"}, self.holiday))


class RunTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.old = (pa.STATE_FILE, pa.load_watchlist)
        pa.STATE_FILE = os.path.join(self.tmp.name, "alert_state.json")
        pa.load_watchlist = lambda: STOCKS

    def tearDown(self):
        pa.STATE_FILE, pa.load_watchlist = self.old
        self.tmp.cleanup()

    def clock(self, start):
        """sleep で進む時計。(いまの時刻を返す関数, sleep, 待った秒数の記録) を返す"""
        box, slept = {"now": start}, []

        def sleep(sec):
            slept.append(sec)
            box["now"] += datetime.timedelta(seconds=sec)

        return (lambda: box["now"]), sleep, slept

    def test_first_run_sends_position_then_only_changes(self):
        tools = FakeTools({"5288": (1700, 1690, 2000), "3922": (2300, 2290, 2400), "^N225": (50000, 49900, 52000)})
        now_fn, sleep, slept = self.clock(at(11, 0))
        pa.run(tools, now_fn, True, sleep=sleep)
        self.assertEqual(slept, [52 * 60, 243 * 60])  # 11:52 まで待って昼の分、15:55 まで待って引け後の分
        self.assertEqual(len(tools.sent), 1)
        self.assertIn("🔰 値下がりアラートを始めました（対象 2銘柄：Diego式 1／成長株 1）", tools.sent[0])
        self.assertIn("52週高値から：−40%以下 0／−30%台 0／−20%台 0／−15%台 1／−10%台 0（銘柄数）\n・アジアパイルHD −15.5%", tools.sent[0])
        self.assertIn("配当利回り（Diego式・マスター）：4.5%以上 0／4%台 1（銘柄数）\n・アジアパイルHD 4.14%", tools.sent[0])
        self.assertEqual(tools.images, [])  # 初回の「いまの位置」は文章だけ
        # 引け後の分は、変化が無いので送っていない
        self.assertEqual(pa.load_state()["done"], {"midday": "2026-11-25", "close": "2026-11-25"})
        # 同じ日のあとの回は、何もしない
        tools.sent.clear()
        now_fn, sleep, slept = self.clock(at(17, 37))
        pa.run(tools, now_fn, True, sleep=sleep)
        self.assertEqual((tools.sent, slept), ([], []))

    def test_waits_for_todays_prices(self):
        tools = FakeTools({"5288": (1700, 1690, 2000), "3922": (2300, 2290, 2400)}, last_day=TODAY - datetime.timedelta(days=1))
        now_fn, sleep, slept = self.clock(at(12, 0))
        pa.run(tools, now_fn, True, sleep=sleep)
        self.assertEqual(slept, [pa.READY_WAIT_SEC] * (pa.READY_RETRIES - 1))
        self.assertEqual(tools.sent, [])
        self.assertEqual(pa.load_state()["done"], {})  # 済みにしない（あとの回でやり直す）

    def test_early_run_exits_without_waiting(self):
        tools = FakeTools({})
        with open(pa.STATE_FILE, "w", encoding="utf-8") as f:
            f.write('{"done": {"close": "2026-11-24"}}')  # 前の日の引け後の分は済み
        now_fn, sleep, slept = self.clock(at(1, 37))
        pa.run(tools, now_fn, True, sleep=sleep)
        self.assertEqual((slept, tools.sent), ([], []))

    def test_unreadable_sheet_is_reported_once_a_day(self):
        def broken():
            raise pa.WatchlistError("スプシの共有が「リンクを知っている全員・閲覧者」になっていません（401/403）")

        pa.load_watchlist = broken
        tools = FakeTools({})
        now_fn, sleep, _ = self.clock(at(12, 0))
        pa.run(tools, now_fn, True, sleep=sleep)  # 昼の分 → そのまま引け後の分まで待って動く
        self.assertEqual(pa.load_state()["done"], {"midday": "2026-11-25", "close": "2026-11-25"})
        self.assertEqual(len(tools.sent), 1)
        self.assertIn("対象の銘柄を読めませんでした", tools.sent[0])

    def test_manual_run_uses_latest_prices(self):
        tools = FakeTools({"5288": (1500, 1350, 1600), "3922": (2300, 2290, 2400), "^N225": (50000, 49000, 52000)}, tdnet=[{"code": "5288", "title": "業績予想の修正に関するお知らせ"}], image_dir=self.tmp.name)
        with open(pa.STATE_FILE, "w", encoding="utf-8") as f:
            f.write('{"seeded": "2026-11-24", "dd": {"5288": 15, "3922": 0}, "yield": {"5288": 5.0}}')
        pa.run(tools, self.clock(at(10, 15))[0], False)
        self.assertEqual(len(tools.sent), 1)
        self.assertIn("📉 値下がりアラート 11/25（水）手動（10:15時点）\n日経平均 49,000（−2.0%）", tools.sent[0])
        self.assertIn("急落 1（くわしくは下の表）", tools.sent[0])
        self.assertIn("■ 急落：相場全体も下げています\n・アジアパイルHD −10.0%　開示：「業績予想の修正に関するお知らせ」", tools.sent[0])
        self.assertEqual(tools.images, ["https://example.com/2026-11-25-alert-manual-1015.png"])  # 表の画像を1枚添える
        self.assertTrue(os.path.exists(os.path.join(self.tmp.name, "2026-11-25-alert-manual-1015.png")))
        self.assertEqual(pa.load_state()["done"], {})  # 手動実行は、定時の回の「済み」にしない

    def test_text_only_when_image_cannot_be_made(self):
        tools = FakeTools({"5288": (1500, 1350, 1600), "3922": (2300, 2290, 2400), "^N225": (50000, 49900, 52000)})  # 画像の部品が無い
        with open(pa.STATE_FILE, "w", encoding="utf-8") as f:
            f.write('{"seeded": "2026-11-24", "dd": {"5288": 15, "3922": 0}, "yield": {"5288": 5.0}}')
        pa.run(tools, self.clock(at(10, 15))[0], False)
        self.assertEqual(tools.images, [])
        self.assertIn("急落 1\n", tools.sent[0])
        self.assertIn("・アジアパイルHD −10.0%　今日の開示なし", tools.sent[0])

    def test_long_message_is_split(self):
        parts = pa.chunks(["あ" * 100] * 100, limit=1000)
        self.assertTrue(all(len(p) <= 1000 for p in parts))
        self.assertEqual(sum(p.count("あ") for p in parts), 10000)


if __name__ == "__main__":
    unittest.main()
