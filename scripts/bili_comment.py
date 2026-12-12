#!/usr/bin/env python3
"""在 B站视频下发布带链接的评论并置顶。

网址只出现在置顶评论中，不进视频画面和简介。
用法: python scripts/bili_comment.py <BVID> <DATE>
Cookie 从环境变量 BILI_COOKIES（biliup 的 cookies.json 内容）读取，不打印任何值。
"""
import json
import os
import sys
import time
import urllib.parse
import urllib.request

UA = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)


def load_cookies() -> dict:
    raw = os.environ["BILI_COOKIES"]
    data = json.loads(raw)
    cookies = {}

    def collect(obj):
        if isinstance(obj, dict):
            if "name" in obj and "value" in obj:
                cookies[obj["name"]] = obj["value"]
            for v in obj.values():
                collect(v)
        elif isinstance(obj, list):
            for v in obj:
                collect(v)

    collect(data)
    if isinstance(data, dict):
        for k, v in data.items():
            if isinstance(v, str) and k not in cookies:
                cookies[k] = v
    return cookies


def request(url, cookies, form=None, referer="https://www.bilibili.com/"):
    headers = {
        "User-Agent": UA,
        "Referer": referer,
        "Cookie": "; ".join(f"{k}={v}" for k, v in cookies.items()),
    }
    body = None
    if form is not None:
        body = urllib.parse.urlencode(form).encode()
        headers["Content-Type"] = "application/x-www-form-urlencoded"
    req = urllib.request.Request(url, data=body, headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=20) as resp:
            return json.load(resp)
    except Exception as e:
        return {"code": -1, "message": f"请求异常: {e}"}


def main():
    bvid, date = sys.argv[1], sys.argv[2]
    aid_arg = sys.argv[3] if len(sys.argv) > 3 else ""
    cookies = load_cookies()
    csrf = cookies.get("bili_jct", "")
    if not csrf or "SESSDATA" not in cookies:
        raise SystemExit("BILI_COOKIES 中缺少 bili_jct/SESSDATA，无法发评论")

    referer = f"https://www.bilibili.com/video/{bvid}"
    # 视频刚上传还在审核时 view 接口查不到，先重试等它可见
    aid = int(aid_arg) if aid_arg.isdigit() else None
    for attempt in range(20 if not aid else 0):
        view = request(
            f"https://api.bilibili.com/x/web-interface/view?bvid={bvid}", cookies
        )
        if view.get("code") == 0 and view.get("data"):
            aid = view["data"]["aid"]
            break
        print(f"视频尚未可见重试 {attempt + 1}/20: code={view.get('code')} {view.get('message')}")
        time.sleep(30)
    if not aid:
        raise SystemExit(f"B站视频长时间不可见，无法发置顶评论: {bvid}")
    message = (
        f"完整假名注音、单词解析与免费精读：https://jlpt.toolyoyo.com/news/{date}"
    )

    # 视频刚上传可能还在审核，评论接口会拒绝；重试等待
    rpid = None
    last = None
    for attempt in range(20):
        last = request(
            "https://api.bilibili.com/x/v2/reply/add",
            cookies,
            form={
                "oid": aid,
                "type": 1,
                "message": message,
                "plat": 1,
                "csrf": csrf,
            },
            referer=referer,
        )
        if last.get("code") == 0:
            rpid = last["data"]["rpid"]
            break
        print(f"评论发布重试 {attempt + 1}/20: code={last.get('code')} {last.get('message')}")
        time.sleep(30)
    if not rpid:
        raise SystemExit(f"B站评论发布失败: {last}")

    # 视频未过审可见时置顶接口返回 -404，重试等待
    top = None
    for attempt in range(20):
        top = request(
            "https://api.bilibili.com/x/v2/reply/top",
            cookies,
            form={"oid": aid, "type": 1, "rpid": rpid, "action": 1, "csrf": csrf},
            referer=referer,
        )
        if top.get("code") == 0:
            break
        print(f"置顶重试 {attempt + 1}/20: code={top.get('code')} {top.get('message')}")
        time.sleep(30)
    if not top or top.get("code") != 0:
        raise SystemExit(f"B站评论已发布但置顶失败: {top}")
    print(f"B站置顶评论发布成功: {bvid} rpid={rpid}")


if __name__ == "__main__":
    main()
