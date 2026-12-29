"""LINEへの送信（push）。送れなかったことは LineSendError で知らせる

- LINE側の一時的なエラー（5xx）と通信エラーは、少し待ってやり直す。
  やり直しで同じものが2回届かないように、同じリトライキーを付ける
- 月の送信上限（429）など、待っても直らないものはやり直さない
"""
import json
import time
import uuid

import requests

URL = "https://api.line.me/v2/bot/message/push"
PER_REQUEST = 5  # LINEは1回の送信で5メッセージまで
TRIES = 3
WAIT_SEC = 10


class LineSendError(RuntimeError):
    """LINEに送れなかった"""


def _post(token, to, messages, sleep):
    headers = {"Content-Type": "application/json", "Authorization": f"Bearer {token}", "X-Line-Retry-Key": str(uuid.uuid4())}
    body = json.dumps({"to": to, "messages": messages})
    reason = ""
    for i in range(TRIES):
        if i:
            sleep(WAIT_SEC * i)
        try:
            res = requests.post(URL, headers=headers, data=body, timeout=30)
        except requests.RequestException as e:
            reason = type(e).__name__
            print("LINEとの通信に失敗:", reason)
            continue
        print("送信ステータス:", res.status_code)
        if res.status_code == 200 or (res.status_code == 409 and i):  # 409は、前の試みがもう受け付けられていた
            return
        print("レスポンス:", res.text)
        reason = str(res.status_code)
        if res.status_code < 500:
            break
    raise LineSendError(f"LINE送信失敗: {reason}")


def push(token, to, messages, sleep=time.sleep):
    for i in range(0, len(messages), PER_REQUEST):
        _post(token, to, messages[i : i + PER_REQUEST], sleep)
