"""くじらチームの共通ガイドラインと指摘ログ（team/*.md）を、個人のNotionに写す。

正本はリポジトリの team/guideline.md と team/shiteki_log.md。Notionは読むための写しで、毎回まるごと上書きする。
使うもの（GitHubのSecrets。LINEの転記と同じもの）:
  NOTION_TOKEN   … Notionの連携（インテグレーション）のトークン
  NOTION_PAGE_ID … 写し先の親ページのURLかID。この中に、下の PAGES の題のページを作る
どちらかが無いときは、何もしない。

使い方: python team_sync.py
"""
import datetime
import os
import re
import sys

import requests

import notion_log

API = notion_log.API
ROOT = os.path.dirname(os.path.abspath(__file__))
PAGES = (
    ("くじらチーム｜共通ガイドライン", os.path.join(ROOT, "team", "guideline.md")),
    ("くじらチーム｜指摘ログ", os.path.join(ROOT, "team", "shiteki_log.md")),
)
CHUNK = 100  # 1回に入れられるブロックの数
TEXT_LIMIT = 2000  # Notionの1つのテキストの上限
JST = datetime.timezone(datetime.timedelta(hours=9))


def _text_block(kind, text):
    return {"object": "block", "type": kind, kind: {"rich_text": [{"type": "text", "text": {"content": text[:TEXT_LIMIT]}}]}}


def to_blocks(markdown):
    """Markdownを、Notionのブロックの並びに変える（見出し・箇条書き・ふつうの文だけ。表や飾りは使わない前提）"""
    blocks = []
    for raw in markdown.splitlines():
        line = raw.rstrip()
        if not line.strip() or line.strip().startswith("<!--"):
            continue
        if line.startswith("# "):
            continue  # いちばん上の題は、ページの題にするので本文には入れない
        if line.startswith("## "):
            blocks.append(_text_block("heading_2", line[3:].strip()))
        elif line.startswith("### "):
            blocks.append(_text_block("heading_3", line[4:].strip()))
        elif re.match(r"^\s+- ", line):
            blocks.append(_text_block("bulleted_list_item", "└ " + line.strip()[2:].strip()))
        elif line.startswith("- "):
            blocks.append(_text_block("bulleted_list_item", line[2:].strip()))
        else:
            blocks.append(_text_block("paragraph", line.strip()))
    return blocks


def _children(headers, block_id):
    """ブロックのすぐ下にあるものを、すべて取る"""
    out, cursor = [], None
    while True:
        params = {"page_size": 100}
        if cursor:
            params["start_cursor"] = cursor
        res = requests.get(f"{API}/blocks/{block_id}/children", headers=headers, params=params, timeout=15)
        res.raise_for_status()
        data = res.json()
        out += data.get("results", [])
        if not data.get("has_more"):
            return out
        cursor = data.get("next_cursor")


def find_or_create_page(headers, parent_id, title):
    """親ページの中から、同じ題のページを探す。無ければ作る"""
    for block in _children(headers, parent_id):
        if block.get("type") == "child_page" and block["child_page"].get("title") == title:
            return block["id"]
    payload = {
        "parent": {"type": "page_id", "page_id": parent_id},
        "properties": {"title": {"title": [{"type": "text", "text": {"content": title}}]}},
    }
    res = requests.post(f"{API}/pages", headers=headers, json=payload, timeout=15)
    res.raise_for_status()
    print(f"Notionに「{title}」のページを作りました")
    return res.json()["id"]


def replace_content(headers, page_id, blocks):
    """ページの中身を、まるごと入れ替える"""
    for block in _children(headers, page_id):
        requests.delete(f"{API}/blocks/{block['id']}", headers=headers, timeout=15).raise_for_status()
    for i in range(0, len(blocks), CHUNK):
        res = requests.patch(f"{API}/blocks/{page_id}/children", headers=headers, json={"children": blocks[i:i + CHUNK]}, timeout=30)
        res.raise_for_status()


def sync(now=None):
    token = (os.environ.get("NOTION_TOKEN") or "").strip()
    parent_id = notion_log.page_id_from(os.environ.get("NOTION_PAGE_ID"))
    if not token or not parent_id:
        print("NOTION_TOKEN か NOTION_PAGE_ID が無いので、Notionへの写しは行いません")
        return 0
    now = now or datetime.datetime.now(JST)
    headers = notion_log._headers(token)
    done = 0
    for title, path in PAGES:
        with open(path, encoding="utf-8") as f:
            blocks = to_blocks(f.read())
        note = f"このページは写しです。正本は GitHub の team/{os.path.basename(path)}。ここで直しても、次の更新で上書きされます（最終更新 {now:%Y/%m/%d %H:%M}）"
        page_id = find_or_create_page(headers, parent_id, title)
        replace_content(headers, page_id, [_text_block("quote", note)] + blocks)
        print(f"Notionの「{title}」を更新しました（{len(blocks)}ブロック）")
        done += 1
    return done


if __name__ == "__main__":
    try:
        sync()
    except Exception as e:  # 写しに失敗しても、正本（リポジトリ）は変わらない
        print("Notionへの写しに失敗:", e)
        sys.exit(1)
