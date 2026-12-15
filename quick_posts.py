"""AIを使わない投稿：「〇万円あったら」（毎日2本）、大型株の値動き（平日の引け後に1本）、少額×還元（1日1本）

2026/11/22に追加。伸びている株アカウントで読まれていた「予算から考える投稿」と
「持っている人が多い会社の値動き」を、株価と配当のデータだけで作る（文章の枠は決まった型。AIは使わない）。
- 「〇万円あったら」：毎日 8:26ごろ・21:13ごろ（時刻は日ごとに数分ずらす。x_queue.slot_time）
- 大型株の値動き　：平日の引け後 16時すぎ。今日いちばん動いた会社が ±2% 以上のときだけ。
  「株価がいくらなら利回り何%か」の早見表をつける（2026/12/15。配当は少額×還元と同じ会社予想）
- 少額×還元　　　：9:33ごろ。20万円以下で100株買える大型株を1社（2026/12/15に追加。この形を1日2本以上出すため）。
  火・木は「今日の1銘柄」（kujira_posts）が同じ形で出るので休む。その予約が朝に入っていない日（祝日・失敗）は代わりに出す
- x_queue.py の回（1時間おき）が、待ちから戻るたびに prepare を呼び、その日の分を予約に並べる

数字のあつかい
- 株価は yfinance の終値。年間配当は yfinance の「予想（dividendRate）」と「実績（trailingAnnualDividendRate）」の
  両方が取れて、差が35%以内で、利回りが0.8〜6.5%に収まる会社だけ使う（どちらかがおかしいデータをはじくため）
- 投稿には「年間配当を1株〇円として」と、計算の前提を書く。売買のすすめ・株価の予想・保有や売買の体験談は書かない
- スプシの状況が「購入済」の銘柄を出すときは、最後に「※保有中の銘柄です」と書く
- ハッシュタグは付けない（伸びているアカウントが付けていないので、新しい型はタグなしで試す。2026/12/6に比べる）
"""
import datetime
import json
import math
import random
import re

import kujira_posts
import x_queue

STATE_FILE = "quick_state.json"
YOSAN_SLOTS = (("08:26", "10:30"), ("21:13", "23:30"))  # （出す時刻のもと, これより遅れたら見送る）
UGOKI_BASE, UGOKI_UNTIL = "15:58", "18:30"  # 15:30の引けから、終値のデータが入るまで少し待つ
UGOKI_MIN_CHANGE = 2.0  # 今日の騰落率がこれ以上（±）の会社があるときだけ出す
UGOKI_RETRY_MIN = 20  # 今日の終値がまだ取れないとき、次に試すまでの間隔
SHOGAKU_SLOT = ("09:33", "13:00")  # 少額×還元を出す時刻のもとと、これより遅れたら見送る時刻
SHOGAKU_DECIDE = "08:20"  # 火・木は、この時刻を過ぎても「今日の1銘柄」の予約が無ければ、代わりに出す
HASHTAGS = ""  # 付けるなら "#株 #株クラ"
HELD_NOTE = "※保有中の銘柄です"
BUDGETS = (50_000, 100_000, 300_000, 500_000, 1_000_000)
TARGETS = (10_000, 30_000, 60_000)  # 「配当で年〇円ほしいなら」の金額（kujira_posts.EVERYDAY_BANDS の区切りに合わせる）
YIELD_RANGE = (0.8, 6.5)
DIV_GAP_MAX = 0.35
BUDGET_USE_MIN = 0.6  # 予算のうち、これ以上を使える株数になる予算だけ使う

# 持っている人が多い会社（個人株主が多い大型株）。値動きはこの中から選ぶ
WIDE = [
    ("9432", "NTT"), ("9434", "ソフトバンク"), ("9433", "KDDI"), ("8306", "三菱UFJ"), ("8316", "三井住友FG"),
    ("8411", "みずほFG"), ("2914", "JT"), ("8591", "オリックス"), ("8593", "三菱HCキャピタル"), ("8766", "東京海上HD"),
    ("8058", "三菱商事"), ("8031", "三井物産"), ("8001", "伊藤忠商事"), ("8053", "住友商事"), ("7203", "トヨタ自動車"),
    ("7267", "ホンダ"), ("4502", "武田薬品"), ("4503", "アステラス製薬"), ("1605", "INPEX"), ("5020", "ENEOS"),
    ("6178", "日本郵政"), ("7182", "ゆうちょ銀行"), ("8729", "ソニーFG"), ("1928", "積水ハウス"), ("8750", "第一生命HD"),
    ("8725", "MS&AD"), ("5108", "ブリヂストン"), ("7751", "キヤノン"), ("4452", "花王"), ("2503", "キリンHD"),
    ("9101", "日本郵船"), ("5401", "日本製鉄"), ("2702", "日本マクドナルドHD"), ("8267", "イオン"), ("4755", "楽天グループ"),
    ("7974", "任天堂"), ("6758", "ソニーグループ"), ("9984", "ソフトバンクグループ"),
]

SINGLE_HOOKS = (
    "{budget}あったら、{name}が{shares}株買える計算。",
    "手元に{budget}あるとして。{name}なら{shares}株。",
    "{budget}の置き場所を配当で考えてみる。{name}なら{shares}株。",
)
SINGLE_TAILS = (
    "この数字、高いと見る？ふつうと見る？🤔",
    "同じ{budget}、みんなならどこに置くんだろう🤔",
    "配当だけで見るか、値動きも見るか。迷うところ🤔",
)

# 少額×還元（正本は team/guideline.md の7）。会社がどんな会社かの短い説明。無い会社は、説明を使わない書き出しだけにする
ABOUT = {
    "9432": "日本の通信インフラを支える会社", "9434": "スマホでおなじみの通信大手", "8766": "損害保険の最大手グループ",
    "5401": "国内最大手の鉄鋼メーカー", "5020": "ガソリンスタンドでおなじみの石油元売り大手", "8267": "全国に店がある流通大手",
    "8053": "5大商社の一角", "8001": "5大商社の一角", "8750": "生命保険の大手グループ", "7267": "世界で車とバイクを売る会社", "8729": "ソニーの名前がつく金融グループ",
}
SHOGAKU_HOOKS = (
    "{name}って、約{cost}で100株買えるの、冷静にすごくない？🤔",
    "気づいてしまった…。{name}、100株で約{cost}だった👀",
    "{about}の株が、約{cost}で100株買えるって意外じゃない？🤔",
    "{name}の100株が約{cost}って、思ってたより手が届く金額なのでは？👀",
    "大型株は高いイメージだったけど、{name}は約{cost}で100株なの？🤔",
    "約{cost}で{about}の株主になれるって、よく考えたらおもしろくない？👀",
    "正直、{name}が約{cost}から100株持てるの、知ってた？🤔",
)
SHOGAKU_TAILS = (
    "配当目線だと、この数字は高い？ふつう？",
    "買える金額と利回り、どっちを先に見るかで印象が変わるかも？",
    "金額の軽さだけじゃなくて、配当が続くかまで見たいところかも？",
    "同じ金額を預金に置くのと比べると、どう見えるんだろう？",
    "派手さはないけど、じわっと効いてくる数字なのでは？",
)
# 手で出した同じ形の投稿（12/7〜12/14）。始めてすぐに同じ会社が続かないように、出した日を入れておく
SHOGAKU_START = {"9432": "2026-12-09", "8766": "2026-12-12", "8593": "2026-12-14"}
HAYAMI_ROWS = 3  # 大型株の値動きの早見表で、「今ここ」の下に並べる行の数
UP_TAILS = (
    "同じ配当でも、株価が上がるほど利回りは下がる。上がった日こそ、今が何%かを見ておきたい🐳",
    "「上がったから気になる」の前に、利回り何%なら納得できるかを決めておくと迷いにくい🐳",
    "株価だけ見ると勢いに目がいくけど、利回りに直すと落ち着いて比べやすい🐳",
)
DOWN_TAILS = (
    "下げた日は「何%下がったか」より「利回り何%になったか」で見ると、買い時を決めやすい🐳",
    "利回り何%なら納得できるかを先に決めておくと、急に下げた日も迷いにくい🐳",
    "利回りが上がって見えるのは、予想どおり配当が出ればの話。下げた日は配当予想が変わっていないかも見ておきたい🐳",
)


# ---------------------------------------------------------------
# 数字の書き方
# ---------------------------------------------------------------
def yen(value):
    """金額の書き方。1万円以上は「約12.3万円」、それより小さければ「約8,400円」"""
    if value >= 10_000:
        text = f"{value / 10_000:.1f}".rstrip("0").rstrip(".")
        return f"約{text}万円"
    return f"約{round(value, -1 if value >= 1000 else 0):,.0f}円"


def budget_text(value):
    return f"{value // 10_000}万円"


def price_text(price):
    return f"{price:,.0f}円" if price >= 1000 else f"{price:,.1f}円".replace(".0円", "円")


def div_text(div):
    return f"{div:,.1f}".rstrip("0").rstrip(".") + "円"


def everyday_label(annual):
    """年間配当の金額を、身近なものに置きかえた言葉（kujira_posts の置きかえ表）。無ければ空"""
    for floor, label in kujira_posts.EVERYDAY_BANDS:
        if annual >= floor:
            return label
    return ""


# ---------------------------------------------------------------
# データ
# ---------------------------------------------------------------
def facts(tools, code, name, today, need_today=False, before_today=False):
    """株価と配当。使えないデータなら None。need_today: 今日の終値が入っているときだけ返す（値動き用）
    before_today: 今日の途中の株価を使わず、前の営業日までの終値にする（「〇/〇終値」と書く投稿用）"""
    try:
        hist = tools.get_history(code)
        closes = hist["Close"].dropna()
        if before_today:
            closes = closes[closes.index.date < today]
        if len(closes) < 2:
            return None
        last_day = closes.index[-1].date()
        if need_today and last_day != today:
            return None
        if (today - last_day).days > 6:
            return None
        price, prev = float(closes.iloc[-1]), float(closes.iloc[-2])
        if price <= 0 or prev <= 0:
            return None
        data = {"code": code, "name": name, "price": price, "day": last_day, "change": (price - prev) / prev * 100, "div": None, "yield": None}
        info = tools.yf.Ticker(f"{code}.T").info or {}
        rate, trail = info.get("dividendRate"), info.get("trailingAnnualDividendRate")
        if rate and trail and rate > 0 and trail > 0 and abs(rate - trail) / rate <= DIV_GAP_MAX:
            y = rate / price * 100
            if YIELD_RANGE[0] <= y <= YIELD_RANGE[1]:
                data["div"], data["yield"] = float(rate), y
        return data
    except Exception as e:
        print(f"株価・配当を取れませんでした ({code}):", type(e).__name__, str(e)[:120])
        return None


PER_DAY = 4  # 1日に使う会社の数（朝2社・夜2社）
_div_cache = {}


def dividend_stocks(tools, today, count, skip=0):
    """配当のデータが使える会社を、その日の順番で count 社返す（skip 社は飛ばす）。
    順番は期間ごとに並べかえ、1日に PER_DAY 社ずつ進む（同じ会社が続けて出ないように）"""
    if today not in _div_cache:
        rows = [f for f in (facts(tools, code, name, today) for code, name in WIDE) if f and f["div"]]
        _div_cache.clear()
        _div_cache[today] = rows
    rows = _div_cache[today][:]
    if not rows:
        return []
    cycle, pos = divmod(today.toordinal(), len(WIDE))
    random.Random(cycle).shuffle(rows)
    start = (pos * PER_DAY + skip) % len(rows)
    rows = rows[start:] + rows[:start]
    return rows[:count]


# ---------------------------------------------------------------
# 「〇万円あったら」
# ---------------------------------------------------------------
def shares_for(budget, price):
    return int(budget // (price * 100)) * 100


def fits(budget, price):
    """その予算の6割以上を使える株数が買えるか（100万円で100株＝50万円分、のような半端な例を出さないため）"""
    return shares_for(budget, price) * price >= budget * BUDGET_USE_MIN


def single_post(f, today, slot):
    seed = today.toordinal() + slot
    budgets = [b for b in BUDGETS if fits(b, f["price"])]
    if not budgets:
        return ""
    budget = budgets[seed % min(len(budgets), 3)]  # 小さい予算から3つまでを回す（大きすぎる予算は身近でないため）
    shares = shares_for(budget, f["price"])
    annual = shares * f["div"]
    ctx = {"budget": budget_text(budget), "name": f["name"], "shares": f"{shares:,}"}
    lines = [
        SINGLE_HOOKS[seed % len(SINGLE_HOOKS)].format(**ctx),
        "",
        f"株価{price_text(f['price'])}、年間配当を1株{div_text(f['div'])}として",
        f"年の配当は{yen(annual)}💰",
    ]
    label = everyday_label(annual)
    if label:
        lines.append(f"{label}くらい。")
    lines += ["", f"利回りにすると約{f['yield']:.1f}%。", SINGLE_TAILS[(seed // 3) % len(SINGLE_TAILS)].format(**ctx)]
    return "\n".join(lines)


def compare_post(a, b, today):
    budgets = [x for x in BUDGETS if fits(x, a["price"]) and fits(x, b["price"])]
    if not budgets or a["code"] == b["code"]:
        return ""
    budget = budgets[0]
    na, nb = shares_for(budget, a["price"]), shares_for(budget, b["price"])
    if na == nb:
        return ""
    return "\n".join([
        f"同じ{budget_text(budget)}でも、{a['name']}なら{na:,}株、{b['name']}なら{nb:,}株。",
        "",
        f"・{a['name']}（株価{price_text(a['price'])}）",
        f"　年の配当 {yen(na * a['div'])}",
        f"・{b['name']}（株価{price_text(b['price'])}）",
        f"　年の配当 {yen(nb * b['div'])}",
        "",
        f"年間配当は1株{div_text(a['div'])}・{div_text(b['div'])}として計算。",
        "株数が多いほうが配当も多い、とは限らないのがおもしろい🐳",
    ])


def target_post(f, today, slot):
    target = TARGETS[(today.toordinal() + slot) % len(TARGETS)]
    shares = math.ceil(target / f["div"] / 100) * 100
    cost = shares * f["price"]
    if cost > 5_000_000:
        return ""
    label = everyday_label(target)
    lines = [
        f"配当で年{budget_text(target)}ほしいなら、{f['name']}は{shares:,}株で{yen(cost)}。",
        "",
        f"株価{price_text(f['price'])}、年間配当を1株{div_text(f['div'])}として計算。",
    ]
    if label:
        lines.append(f"「{label}」くらいを、毎年配当でまかなう形。")
    lines += ["", "この金額、思ったより多い？少ない？🤔"]
    return "\n".join(lines)


def with_note(post, codes, held):
    if not post:
        return ""
    if any(c in held for c in codes):
        post += f"\n\n{HELD_NOTE}"
    return f"{post}\n\n{HASHTAGS}" if HASHTAGS else post


def build_yosan(tools, today, slot, held=()):
    """「〇万円あったら」の投稿を1本。slot: 0＝朝、1＝夜（型と会社が重ならないようにする）。作れなければ空"""
    kind = ("single", "compare", "target")[(today.toordinal() + slot * 2) % 3]
    stocks = dividend_stocks(tools, today, 2, skip=slot * 2)
    if kind != "compare" and len(stocks) == 2 and not any(fits(b, stocks[0]["price"]) for b in BUDGETS):
        stocks = stocks[::-1]  # 1社目がどの予算にも合わない値がさ株なら、2社目を使う
    if not stocks:
        return ""
    post, codes = "", []
    if kind == "compare" and len(stocks) == 2:
        post, codes = compare_post(stocks[0], stocks[1], today), [s["code"] for s in stocks]
    elif kind == "target":
        post, codes = target_post(stocks[0], today, slot), [stocks[0]["code"]]
    if not post:
        post, codes = single_post(stocks[0], today, slot), [stocks[0]["code"]]
    return with_note(post, codes, held)


# ---------------------------------------------------------------
# 少額×還元
# ---------------------------------------------------------------
QUOTE_URL = "https://finance.yahoo.co.jp/quote/{code}.T"
FORECAST_PATTERN = re.compile(r"1株配当\s*（会社予想）\s*(?:用語\s*)?([\d,]+(?:\.\d+)?)\s*円\s*\(\s*(\d{4})/(\d{2})\s*\)")


def forecast_div(tools, code):
    """Yahoo!ファイナンスの「1株配当（会社予想）」。戻り値は (円, "2027年3月期")。読めなければ None
    yfinance の配当は会社予想と少しずれることがある（2026/12/15に東京海上・イオンで確認）ので、配当を大きく見せるこの投稿では使わない"""
    text = tools.fetch_page_text(QUOTE_URL.format(code=code), max_chars=60000, keep_links=False)
    found = FORECAST_PATTERN.search(text or "")
    return (float(found[1].replace(",", "")), f"{found[2]}年{int(found[3])}月期") if found else None


def add_forecast(tools, f):
    """f の配当と利回りを、会社予想の数字に入れ替える。使えない数字なら False（少額×還元と大型株の値動きで使う）"""
    forecast = forecast_div(tools, f["code"])
    if not forecast:
        print(f"会社予想の配当を読めないので、{f['name']}は使いません")
        return False
    div, term = forecast
    if div <= 0 or (f["div"] and abs(div - f["div"]) / div > DIV_GAP_MAX):
        return False  # 無配か、株式分割の前後などで株価と配当の基準がずれているおそれがある
    f.update({"div": div, "term": term, "yield": div / f["price"] * 100})
    return YIELD_RANGE[0] <= f["yield"] <= YIELD_RANGE[1]


def shogaku_post(f, no):
    """買える金額と配当で見せる投稿。no は通し番号（書き出しと締めを順番に回す）"""
    cost = yen(f["price"] * 100).removeprefix("約")
    hooks = [h for h in SHOGAKU_HOOKS if f["code"] in ABOUT or "{about}" not in h]
    lines = [
        hooks[no % len(hooks)].format(name=f["name"], cost=cost, about=ABOUT.get(f["code"], "")),
        "", f["name"], f"株価{price_text(f['price'])}（{f['day'].month}/{f['day'].day}終値）", f"100株で約{cost}", "",
        f"■配当予想 年{f['div']:g}円（{f['term']}）", f"■予想利回り 約{f['yield']:.1f}%", f"■100株の年間配当 {yen(f['div'] * 100)}（税引き前）",
    ]
    if f["price"] < 500:  # 株価が安い会社は、株数を増やしたときの配当も見せる
        lines.append(f"■1,000株なら年 {yen(f['div'] * 1000)}")
    return "\n".join(lines + ["", SHOGAKU_TAILS[no % len(SHOGAKU_TAILS)]])


def build_shogaku(tools, today, shown, no=0, held=()):
    """20万円以下で100株買える会社から、いちばん長く出していない1社。shown: {コード: 最後に出した日}。戻り値は (文章, コード)"""
    avoid = {s["code"] for s in dividend_stocks(tools, today, PER_DAY)}  # 今日の「〇万円あったら」で使う会社は重ねない
    order = {code: i for i, (code, _) in enumerate(WIDE)}
    for code, name in sorted((w for w in WIDE if w[0] not in avoid), key=lambda w: (shown.get(w[0], ""), order[w[0]])):
        f = facts(tools, code, name, today, before_today=True)
        if not f or f["price"] * 100 > kujira_posts.CHEAP_YEN:
            continue
        if add_forecast(tools, f):
            return with_note(shogaku_post(f, no), [code], held), code
    return "", ""


# ---------------------------------------------------------------
# 大型株の値動き
# ---------------------------------------------------------------
def price_for_yield(div, target):
    """利回りが target% に届く株価。キリよく切り捨てる（切り捨てるので、書いた利回りを下回らない）"""
    unit = 10 if div / target * 100 >= 1000 else 1
    return math.floor(div / target * 100 / unit + 1e-9) * unit


def ugoki_post(f, no):
    """値動きと「株価がいくらなら利回り何%か」の早見表。no は通し番号（締めを順番に回す）"""
    up = f["change"] > 0
    first = math.ceil(round((f["yield"] + 0.1) * 2, 6)) / 2  # 今の利回りより0.1以上高い、0.5%きざみの最初の数字
    targets = [first + 0.5 * i for i in range(HAYAMI_ROWS)]
    prices = [price_for_yield(f["div"], t) for t in targets]
    drop = (1 - prices[-1] / f["price"]) * 100
    tails = UP_TAILS if up else DOWN_TAILS
    return "\n".join([
        f"{f['name']}が今日{f['change']:+.1f}%、終値{price_text(f['price'])}{'📈' if up else '📉'}",
        "",
        f"年間配当は1株{f['div']:g}円の予想（{f['term']}）。",
        "株価がいくらなら利回り何%か、並べてみた👇",
        "",
        f"■{price_text(f['price'])} → 約{f['yield']:.1f}%（今ここ）",
        *(f"■{p:,}円 → 約{t:.1f}%" for p, t in zip(prices, targets)),
        "",
        f"{targets[-1]:.1f}%になるのは、今より約{drop:.0f}%下。",
        tails[no % len(tails)],
    ])


def build_ugoki(tools, today, held=()):
    """今日大きく動いた大型株の、利回りの早見表つきの投稿。戻り値は (文章, 今日の終値が取れたか)
    会社予想の配当を読めない会社は早見表を作れないので、次に大きく動いた会社にする"""
    rows = [f for f in (facts(tools, code, name, today, need_today=True) for code, name in WIDE) if f]
    if len(rows) < len(WIDE) // 2:
        return "", False  # 今日の終値がまだそろっていない
    movers = [f for f in rows if abs(f["change"]) >= UGOKI_MIN_CHANGE]
    for f in sorted(movers, key=lambda f: -abs(f["change"])):
        if add_forecast(tools, f):
            return with_note(ugoki_post(f, today.toordinal()), [f["code"]], held), True
    return "", True


# ---------------------------------------------------------------
# 予約に並べる
# ---------------------------------------------------------------
def load_state(today):
    try:
        with open(STATE_FILE, encoding="utf-8") as f:
            state = json.load(f)
    except Exception:
        state = {}
    if state.get("date") != today.isoformat():
        state = {"date": today.isoformat(), "done": [], "ugoki_tried": "", **{k: state[k] for k in ("shogaku", "shogaku_count") if k in state}}
    return state


def save_state(state):
    with open(STATE_FILE, "w", encoding="utf-8") as f:
        json.dump(state, f, ensure_ascii=False, indent=1)
        f.write("\n")


def shogaku_open(tools, today, now, done):
    """いま少額×還元を作るか。戻り値は (作るか, 今日はもう決まったか)"""
    if "shogaku" in done:
        return False, True
    if now > x_queue._at(today, SHOGAKU_SLOT[1], now.tzinfo):
        return False, True
    if kujira_posts.PLAN.get(today.weekday(), "").startswith("one_") and not tools.is_market_holiday(today):
        midday = x_queue.midday_time(today)
        if any(i.get("date") == today.isoformat() and i.get("time") == midday for i in x_queue.load()):
            return False, True  # 「今日の1銘柄」が同じ形で出る
        if now < x_queue._at(today, SHOGAKU_DECIDE, now.tzinfo):
            return False, False  # 朝の回がこれから並べるかもしれないので、あとで決める
    return True, True


def prepare(tools, now):
    """x_queue.py の回が、待ちから戻るたびに呼ぶ。今日の分でまだ並べていないものを予約に並べる（済んでいれば何もしない）"""
    today = now.date()
    state = load_state(today)
    done = state["done"]
    todo = [f"yosan{i}" for i in range(len(YOSAN_SLOTS)) if f"yosan{i}" not in done]
    ugoki_open = (
        "ugoki" not in done and today.weekday() < 5 and not tools.is_market_holiday(today)
        and x_queue._at(today, UGOKI_BASE, now.tzinfo) <= now <= x_queue._at(today, UGOKI_UNTIL, now.tzinfo)
    )
    if ugoki_open and state.get("ugoki_tried"):
        last = datetime.datetime.fromisoformat(state["ugoki_tried"])
        ugoki_open = (now - last).total_seconds() >= UGOKI_RETRY_MIN * 60
    shogaku, decided = shogaku_open(tools, today, now, done)
    if not todo and not ugoki_open and not shogaku:
        return
    try:
        held = tools.load_held()
    except Exception:
        held = set()
    entries = []
    for i, (base, until) in enumerate(YOSAN_SLOTS):
        key = f"yosan{i}"
        if key in done:
            continue
        done.append(key)
        if now > x_queue._at(today, until, now.tzinfo):
            continue
        post = build_yosan(tools, today, i, held)
        if post:
            entries.append((x_queue.slot_time(today, base), until, post))
        else:
            print(f"「〇万円あったら」を作れませんでした（{base}の分）")
    if decided and "shogaku" not in done:
        done.append("shogaku")
    if shogaku:
        shown, count = state.get("shogaku") or dict(SHOGAKU_START), state.get("shogaku_count", 0)
        post, code = build_shogaku(tools, today, shown, count, held)
        if post:
            entries.append((x_queue.slot_time(today, SHOGAKU_SLOT[0]), SHOGAKU_SLOT[1], post))
            state["shogaku"], state["shogaku_count"] = {**shown, code: today.isoformat()}, count + 1
        else:
            print("少額×還元: 条件に合う会社が無いので、今日は出しません")
    if ugoki_open:
        post, ready = build_ugoki(tools, today, held)
        state["ugoki_tried"] = now.isoformat()
        if ready:
            done.append("ugoki")
        if post:
            entries.append((x_queue.slot_time(today, UGOKI_BASE), UGOKI_UNTIL, post))
        elif ready:
            print(f"大型株の値動き: ±{UGOKI_MIN_CHANGE}%以上で、配当の会社予想を使える会社が無いので、今日は出しません")
    save_state(state)
    for hhmm, until, post in entries:
        x_queue.enqueue(today, [(hhmm, post, None)], until)
    x_queue.push("「〇万円あったら」・少額×還元・大型株の値動きの記録を更新", files=(STATE_FILE,))
