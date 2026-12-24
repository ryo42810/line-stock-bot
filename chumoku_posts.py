"""LINEに届けている「注目株」まわりの内容を、Xにも一覧の形で出す（2026/12/23に追加。AIは使わない）

本人の指示：LINEに届く「今日の注目株」「朝の注目株の結果」「明日決算の注目銘柄」を、Xにも出す。
3案を見比べて「一覧でそのまま出す」形に決定。朝の注目株は、好材料の銘柄だけを出す（懸念材料・決算は出さない）。
- 朝の注目株（7:15ごろ）：その日の好材料の銘柄を、ひとこと付きで並べる
- 朝の注目株の結果（17:35ごろ）：朝に出した好材料の銘柄が、その日にどう動いたかを並べる。悪い日もそのまま出す
- 明日決算（18:05ごろ）：決算を出す会社と、決算の種類を並べる（それまでの「明日決算の〇〇、どこを見る？」の3社版と差し替え）
- 権利付き最終日のお知らせ（前の営業日の20:35ごろ。2026/12/23に追加）：次の営業日が権利付き最終日の優待株を、時価総額の大きい順に10社まで並べる
文章はどれも決まった型で組む。社名・コード・ひとこと・騰落率は、LINEに届けたものと同じ値を使う（AIに書き直させない）
"""
import re
import unicodedata

MORNING_BASE, MORNING_UNTIL = "07:13", "09:30"  # 朝の注目株：出す時刻（日ごとに数分ずらす）と、遅れたときに見送る時刻
RESULT_BASE, RESULT_UNTIL = "17:33", "19:30"  # 朝の注目株の結果
KENRI_BASE, KENRI_UNTIL = "20:33", "22:00"  # 権利付き最終日のお知らせ（前の営業日の夜）
KENRI_NOTE_MAX = 44  # 優待のひとことの長さの上限（字）
KENRI_SKIP = ("記載なし", "後日公表", "不明")  # 優待の中身がはっきりしない銘柄は、Xには出さない
GOOD = "好材料"  # 朝の注目株は、この区分の銘柄だけをXに出す
MAX_ROWS = 10  # 1本に並べる銘柄の数の上限
FLAT = 0.05  # これより小さい動きは「変わらず」（LINEの結果と同じ）


def short_name(name):
    """全角の英数字を半角にし、長い社名を縮める（途中で切らない）。
    配信の記録には「(株)アドウェイズ」「2 NTT」「ヤーマン(株) 6630 東証PRM 501 …」のような名前が混ざるので、社名だけにする"""
    text = " ".join(unicodedata.normalize("NFKC", str(name or "")).split())
    text = re.sub(r"\s+\d{3}[0-9A-Z]\s+東証.*$", "", text)  # 社名のあとに付いた、コード・市場・株価
    text = re.sub(r"^\d{1,3}\s+", "", text)  # 先頭に付いた順位
    text = re.sub(r"\(株\)|㈱|株式会社", "", text).strip()
    return text.replace("ホールディングス", "HD").replace("フィナンシャルグループ", "FG")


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


def yutai_note(text, month, limit=KENRI_NOTE_MAX):
    """優待のひとこと。「9月:〜。3月:〜」のように月ごとに書かれているときは、その月の分だけにする。長いときは切る"""
    text = unicodedata.normalize("NFKC", str(text or "")).strip()
    parts = [p.strip() for p in text.split("。") if p.strip()]
    head = re.compile(rf"^{month}月\s*[:：]\s*")
    hit = [head.sub("", p) for p in parts if head.match(p)]
    note = "。".join(hit) if hit else "。".join(parts)
    note = re.sub(r"^その他[（(](.*)[)）]$", r"\1", note)
    return note if len(note) <= limit else note[: limit - 1] + "…"


def kenri_post(tomorrow, found, rank=None):
    """次の営業日（tomorrow）が権利付き最終日の優待株の一覧。found は [(配信の記録, 権利の月), ...]（LINEのお知らせと同じもの）。
    数が多い月は、時価総額の大きい順に MAX_ROWS 社まで（rank は コード→順位。無ければ配信した順）"""
    rank = rank or {}
    unknown = max(rank.values(), default=-1) + 1  # 順位が分からない会社は、分かる会社のあと
    rows, seen = [], set()
    for e, month in found or []:
        code = str(e.get("code") or "")
        note = yutai_note(e.get("yutai"), month)
        if not code or code in seen or not note or note == "その他" or any(w in note for w in KENRI_SKIP):
            continue
        seen.add(code)
        rows.append((rank.get(code, unknown), len(rows), e, note))
    if not rows:
        return ""
    total = len(rows)
    rows = sorted(rows, key=lambda r: r[:2])[:MAX_ROWS]
    day = f"{tomorrow.month}/{tomorrow.day}（{'月火水木金土日'[tomorrow.weekday()]}）"
    count = f"主な{len(rows)}社" if total > len(rows) else f"{len(rows)}社"
    lines = [f"{day}が権利付き最終日の優待、{count}🎁", ""]
    lines += [f"・{_label(e)} {note}" for _, _, e, note in rows]
    lines += ["", "権利が付くのは、この日の大引け時点で持っている株です。", "保有期間の条件がある優待もあります。"]
    return "\n".join(lines)
