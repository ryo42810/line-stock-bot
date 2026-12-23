"""LINEに届けている「注目株」まわりの内容を、Xにも一覧の形で出す（2026/12/23に追加。AIは使わない）

本人の指示：LINEに届く「今日の注目株」「朝の注目株の結果」「明日決算の注目銘柄」を、Xにも出す。
3案を見比べて「一覧でそのまま出す」形に決定。朝の注目株は、好材料の銘柄だけを出す（懸念材料・決算は出さない）。
- 朝の注目株（7:15ごろ）：その日の好材料の銘柄を、ひとこと付きで並べる
- 朝の注目株の結果（17:35ごろ）：朝に出した好材料の銘柄が、その日にどう動いたかを並べる。悪い日もそのまま出す
- 明日決算（18:05ごろ）：決算を出す会社と、決算の種類を並べる（それまでの「明日決算の〇〇、どこを見る？」の3社版と差し替え）
文章はどれも決まった型で組む。社名・コード・ひとこと・騰落率は、LINEに届けたものと同じ値を使う（AIに書き直させない）
"""
import unicodedata

MORNING_BASE, MORNING_UNTIL = "07:13", "09:30"  # 朝の注目株：出す時刻（日ごとに数分ずらす）と、遅れたときに見送る時刻
RESULT_BASE, RESULT_UNTIL = "17:33", "19:30"  # 朝の注目株の結果
GOOD = "好材料"  # 朝の注目株は、この区分の銘柄だけをXに出す
MAX_ROWS = 10  # 1本に並べる銘柄の数の上限
FLAT = 0.05  # これより小さい動きは「変わらず」（LINEの結果と同じ）


def short_name(name):
    """全角の英数字を半角にし、長い社名を縮める（途中で切らない）"""
    text = unicodedata.normalize("NFKC", str(name or "")).strip()
    return " ".join(text.split()).replace("ホールディングス", "HD").replace("フィナンシャルグループ", "FG")


def _label(entry):
    return f"{short_name(entry.get('name'))}({entry.get('code')})"


def good_entries(entries):
    """朝の注目株のうち、好材料の銘柄"""
    return [e for e in entries or [] if isinstance(e, dict) and e.get("category") == GOOD and e.get("code") and e.get("name")]


def morning_post(today, picks):
    """朝の注目株（好材料だけ）。好材料が無い日は空文字"""
    rows = good_entries(picks)[:MAX_ROWS]
    if not rows:
        return ""
    lines = [f"{today.month}/{today.day}の注目株、好材料が出た{len(rows)}社📋", ""]
    for e in rows:
        note = str(e.get("headline") or "").strip().rstrip("。")
        lines.append(f"・{_label(e)} {note}".rstrip())
    return "\n".join(lines)


def result_post(today, rows):
    """朝の注目株（好材料だけ）の、その日の結果。rows は app.performance の戻り値。
    今日の終値がまだ入っていない銘柄が1つでもあれば、空文字（まちがった数字を出さない）"""
    rows = [r for r in rows or [] if r.get("category") == GOOD][:MAX_ROWS]
    if not rows or any(r.get("last_date") != today for r in rows):
        return ""
    rows = sorted(rows, key=lambda r: r["change"], reverse=True)
    ups = sum(1 for r in rows if r["change"] > FLAT)
    downs = sum(1 for r in rows if r["change"] < -FLAT)
    flat = len(rows) - ups - downs
    avg = sum(r["change"] for r in rows) / len(rows)
    summary = f"平均 {avg:+.1f}%（上昇{ups}社／下落{downs}社" + (f"／変わらず{flat}社" if flat else "") + "）"
    lines = [f"今朝の注目株（好材料の{len(rows)}社）、今日の答え合わせ📊", summary, ""]
    for r in rows:
        mark = "📈" if r["change"] > FLAT else "📉" if r["change"] < -FLAT else "➖"
        lines.append(f"{mark} {r['change']:+.1f}% {_label(r)}")
    return "\n".join(lines)


def earnings_post(today, tomorrow, earnings):
    """次の営業日に決算を出す会社の一覧。earnings は夕方のAIが一覧から選んだ [{code, name, note}]（LINEに届けるものと同じ）"""
    rows = [e for e in earnings or [] if isinstance(e, dict) and e.get("code") and e.get("name")][:MAX_ROWS]
    if not rows:
        return ""
    day = f"{tomorrow.month}/{tomorrow.day}"
    when = f"明日{day}" if (tomorrow - today).days == 1 else f"{day}（{'月火水木金土日'[tomorrow.weekday()]}）"
    lines = [f"{when}に決算を出す会社📅", ""]
    for e in rows:
        note = str(e.get("note") or "").strip().rstrip("。")
        lines.append(f"・{_label(e)} {note}".rstrip())
    return "\n".join(lines)
