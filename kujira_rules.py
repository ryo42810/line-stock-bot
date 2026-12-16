"""くじらチームの共通ルール（文章のルールを1か所にまとめたもの）。

正本は team/guideline.md。このファイルは、そこからbotが使う分を読み出す。
- COMMON_RULES … guideline.md の「4. 書かないこと」（bot-common の印のあいだ）。AIに渡す依頼文の最後に足す
- problem_of  … Xに出す前の、最後の機械チェック（反応を頼む言い方・株価の断定など）
- HASHTAGS    … 投稿の最後に付けるハッシュタグ（2026/12/16から付けない。空にしてある）
- strip_hashtags … ハッシュタグだけの行を消す（AIが書いたもの・前の決まりで付けたものを外す）

guideline.md を読めないときは、下の FALLBACK_RULES を使う（botは止めない）。
"""
import os
import re

GUIDELINE_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "team", "guideline.md")
START, END = "<!-- bot-common:start -->", "<!-- bot-common:end -->"

HASHTAGS = ""  # どの投稿にもハッシュタグを付けない（2026/12/16に決定。それまでは "#株 #株クラ"）
TAG_LINE = re.compile(r"\s*([#＃]\S+\s*)+")  # ハッシュタグだけの行

# 反応を頼む言い方（Xの収益化のルールで、反応を繰り返し頼むことが禁じられている）
ASK_WORDS = ("教えて", "リプで", "リプして", "いいねして", "フォローして", "リポストして", "保存して")
# 株価の断定・売買のすすめ
NG_WORDS = ("絶対上がる", "必ず上がる", "絶対に上がる", "今すぐ買え", "買うべき", "儲かる", "爆益確定")

FALLBACK_RULES = """- 関西弁は使わない
- くじら・海のたとえは使わない（🐳は合図か、文の終わりに1つまで）
- 保有・売買・受け取りの体験談を作らない
- 経験の浅さを書かない（「初心者」「投資を始めて〇か月」など）
- 反応を頼む言い方をしない（「教えてください」「いいねして」「フォローして」など）
- 株価の断定や売買のすすめをしない
- 実在の人の発言や口コミを作らない"""


def common_rules(path=GUIDELINE_FILE):
    """guideline.md の、botにも渡す共通ルール（印のあいだの箇条書き）を返す"""
    try:
        with open(path, encoding="utf-8") as f:
            text = f.read()
    except OSError:
        return FALLBACK_RULES
    found = re.search(re.escape(START) + r"(.*?)" + re.escape(END), text, re.S)
    rules = found.group(1).strip() if found else ""
    return rules or FALLBACK_RULES


COMMON_RULES = common_rules()


def prompt_block():
    """AIへの依頼文の最後に足す、共通ルールのかたまり"""
    return f"## くじらチームの共通ルール（上の書き方と食い違うときは、こちらを優先する）\n{COMMON_RULES}"


def strip_hashtags(text):
    """ハッシュタグだけの行を消す（本文の中の「#」には触らない）"""
    if not text:
        return ""
    return "\n".join(l for l in text.strip().splitlines() if not TAG_LINE.fullmatch(l)).rstrip()


def problem_of(text):
    """Xに出してはいけない言い方が入っていれば、理由を返す（どの投稿にも当てる）"""
    asked = [w for w in ASK_WORDS if w in text]
    if asked:
        return f"反応を頼む言い方が入っている {asked}"
    hit = [w for w in NG_WORDS if w in text]
    if hit:
        return f"NGワード {hit}"
    return ""
