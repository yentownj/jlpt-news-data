import json
import os
import time
from google.oauth2.credentials import Credentials
from google.auth.transport.requests import Request
from googleapiclient.discovery import build
from googleapiclient.http import MediaFileUpload
from googleapiclient.errors import HttpError

DATA_FILE = "data/latest.json"
VIDEO_FILE = "build/output.mp4"
COVER_FILE = "build/cover.jpg"


def get_youtube_service():
    creds = Credentials(
        token=None,
        refresh_token=os.environ["YT_REFRESH_TOKEN"],
        token_uri="https://oauth2.googleapis.com/token",
        client_id=os.environ["YT_CLIENT_ID"],
        client_secret=os.environ["YT_CLIENT_SECRET"],
        scopes=["https://www.googleapis.com/auth/youtube.upload"],
    )
    creds.refresh(Request())
    return build("youtube", "v3", credentials=creds)


def main():
    with open(DATA_FILE, "r", encoding="utf-8") as f:
        data = json.load(f)

    youtube = get_youtube_service()
    summary_en = data.get("summary_i18n", {}).get("en", "")
    title_en = data.get("title_i18n", {}).get("en", "")
    # YouTube 全球平台：标题英文在前、中文在后
    if title_en:
        # 标题限 100 字：英文截断保中文完整
        prefix = f"【JLPT News {data['level']}】"
        budget = 100 - len(prefix) - len(data["title"]) - 3
        en_short = title_en if len(title_en) <= budget else title_en[:budget - 1].rsplit(" ", 1)[0] + "…"
        title = f"{prefix}{en_short} | {data['title']}"
    else:
        title = f"【JLPT每日日语新闻】{data['title']}（{data['level']}精听）"[:100]
    # 简介英文在前（折叠区外可见）、中文在后
    description = (
        f"Full furigana, vocabulary breakdown and free close reading:\n"
        f"https://jlpt.toolyoyo.com/news/{data['date']}\n\n"
        + (f"{title_en}\n" if title_en else "")
        + (f"{summary_en}\n\n" if summary_en else "")
        + f"完整假名注音、单词解析与免费精读请访问：\n"
        f"https://jlpt.toolyoyo.com/news/{data['date']}\n\n"
        f"导读：{data.get('summary', '')}\n\n"
        f"#日语学习 #JLPT #日语听力 #日语新闻 #LearnJapanese #JapaneseListening"
    )

    body = {
        "snippet": {
            "title": title,
            "description": description,
            "tags": ["日语学习", "JLPT", "日语听力", "日语新闻", data.get("level", "N3")],
            "categoryId": "27",
            "defaultLanguage": "ja",
            "defaultAudioLanguage": "ja",
        },
        "status": {
            "privacyStatus": "public",
            "selfDeclaredMadeForKids": False,
        },
    }

    media = MediaFileUpload(VIDEO_FILE, mimetype="video/mp4", chunksize=1024 * 1024, resumable=True)
    request = youtube.videos().insert(part="snippet,status", body=body, media_body=media)

    response, retry = None, 0
    while response is None:
        try:
            _, response = request.next_chunk()
        except HttpError as e:
            if e.resp.status in (500, 502, 503, 504) and retry < 5:
                retry += 1
                time.sleep(2 ** retry)
            else:
                raise

    video_id = response["id"]
    print(f"YouTube 上传成功: {video_id}")

    if os.path.exists(COVER_FILE):
        try:
            youtube.thumbnails().set(
                videoId=video_id,
                media_body=MediaFileUpload(COVER_FILE, mimetype="image/jpeg"),
            ).execute()
        except HttpError as e:
            print(f"跳过自定义封面（频道需先完成手机号验证）: {e}")

    data["youtube_id"] = video_id
    with open(DATA_FILE, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)


if __name__ == "__main__":
    main()
