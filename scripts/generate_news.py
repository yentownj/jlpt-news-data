import datetime
import glob
import json
import os
import re
import shutil
from xml.sax.saxutils import escape as xml_escape
import feedparser
import azure.cognitiveservices.speech as speechsdk
from openai import OpenAI
from PIL import Image, ImageDraw, ImageFont
from news_filter import (
    prefilter_candidates,
    select_best_news_with_llm,
    final_audit_content,
    load_recent_history,
)

# 主站 8 国语言标准代码（含 ja，前端按主站实际代码映射）
SUPPORTED_LANGS = ["zh-CN", "zh-TW", "en", "ja", "ko", "vi", "th", "id"]

# 周一至周日固定分级课表 + 各等级专属参数（字数、句数、SSML 语速、徽章色、教研规范）
LEVEL_PROFILES = {
    "N5": {
        "char_range": "140~190",
        "sentence_range": "4~5",
        "tts_rate": "-15%",
        "badge_color": (26, 135, 84),
        "guide": "仅使用 JLPT N5 基础词汇与简单句型（です・ます体、〜ました、〜ています、〜たい、〜から 等），句子简短直观，避免复杂汉字和长定语从句。",
    },
    "N4": {
        "char_range": "190~240",
        "sentence_range": "5~6",
        "tts_rate": "-10%",
        "badge_color": (13, 132, 150),
        "guide": "使用 JLPT N4/N5 常用词汇与基础语法（〜ようになる、〜ことができる、〜てみる、〜ため 等），礼貌体（です・ます）为主，自然流畅。",
    },
    "N3": {
        "char_range": "240~300",
        "sentence_range": "5~7",
        "tts_rate": "-5%",
        "badge_color": (43, 73, 188),
        "guide": "使用 JLPT N3 核心词汇与中级表达（〜によって、〜について、〜おかげで、〜だけでなく 等），兼顾日常易懂与新闻报道感。",
    },
    "N2": {
        "char_range": "300~360",
        "sentence_range": "6~7",
        "tts_rate": "0%",
        "badge_color": (109, 40, 217),
        "guide": "使用 JLPT N2 核心词汇与正式新闻书面语（〜に伴い、〜をはじめ、〜をめぐって、〜一方で 等），句式有一定长度与逻辑层次。",
    },
    "N1": {
        "char_range": "360~430",
        "sentence_range": "6~8",
        "tts_rate": "+5%",
        "badge_color": (180, 42, 36),
        "guide": "使用 JLPT N1 高级书面词汇、抽象表达与深度新闻句式（〜を踏まえ、〜つつある、〜に至るまで、〜を余儀なくされる 等），结构严谨、信息密度高。",
    },
}

# weekday(): 0=周一 .. 5=周六；周日(6)按 ISO 周数奇偶在 N4 / N5 间交替
# 排班保证全年任意相邻两天绝不重复同一等级：
# 周一 N3 -> 周二 N4 -> 周三 N5 -> 周四 N2 -> 周五 N3 -> 周六 N1 -> 周日 N4/N5
WEEKLY_SCHEDULE = {
    0: "N3",
    1: "N4",
    2: "N5",
    3: "N2",
    4: "N3",
    5: "N1",
}


def pick_target_level(now_jst: datetime.datetime) -> str:
    override = (os.environ.get("TARGET_LEVEL") or "").strip().upper()
    if override in LEVEL_PROFILES:
        return override
    wd = now_jst.weekday()
    if wd in WEEKLY_SCHEDULE:
        return WEEKLY_SCHEDULE[wd]
    iso_week = now_jst.isocalendar()[1]
    return "N4" if iso_week % 2 == 1 else "N5"

# 温和分区 RSS（科学、经济、文化、IT、生活）
RSS_FEEDS = [
    "https://www.nhk.or.jp/rss/news/cat3.xml",
    "https://www.nhk.or.jp/rss/news/cat2.xml",
    "https://www.nhk.or.jp/rss/news/cat5.xml",
    "https://news.yahoo.co.jp/rss/topics/science.xml",
    "https://news.yahoo.co.jp/rss/topics/it.xml",
    "https://news.yahoo.co.jp/rss/topics/life.xml",
]

client = OpenAI(
    api_key=os.environ["LLM_API_KEY"],
    base_url=os.environ.get("LLM_BASE_URL", "https://api.openai.com/v1"),
)
MODEL_NAME = os.environ.get("LLM_MODEL", "gpt-4o-mini")


def call_llm_json(system_prompt: str, user_prompt: str) -> dict:
    # LLM 偶尔返回未转义引号等非法 JSON：重试 3 次，并要求只输出合法 JSON
    last_err = None
    for attempt in range(3):
        resp = client.chat.completions.create(
            model=MODEL_NAME,
            temperature=0.3 if attempt == 0 else 0.1,
            response_format={"type": "json_object"},
            messages=[
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": user_prompt},
            ],
        )
        content = resp.choices[0].message.content or ""
        content = re.sub(r"^```(?:json)?\s*|\s*```$", "", content.strip())
        try:
            return json.loads(content)
        except json.JSONDecodeError as e:
            last_err = e
            print(f"LLM JSON 解析失败（第 {attempt + 1}/3 次）: {e}")
            user_prompt = user_prompt + "\n\n注意：上次输出不是合法 JSON。只输出合法 JSON，字符串内的引号必须转义，不要输出任何解释文字。"
    raise last_err


def fetch_rss_entries() -> list[dict]:
    entries = []
    for url in RSS_FEEDS:
        try:
            feed = feedparser.parse(url)
            for e in feed.entries[:10]:
                entries.append({
                    "title": e.get("title", ""),
                    "summary": re.sub(r"<[^>]+>", "", e.get("summary", "")),
                    "link": e.get("link", ""),
                })
        except Exception as err:
            print(f"RSS 获取跳过 {url}: {err}")
    return entries


def rewrite_for_jlpt(topic: dict, date_str: str, target_level: str) -> dict:
    langs_str = ", ".join(SUPPORTED_LANGS)
    prof = LEVEL_PROFILES.get(target_level, LEVEL_PROFILES["N3"])
    system_prompt = f"""你是专业的 JLPT 日语教研老师。请根据提供的新闻线索，原创改写一篇严格匹配 **JLPT {target_level}** 难度的每日日语新闻短文，并同时提供 8 国语言翻译（{langs_str}）。
要求：
1. 必须完全用自己的语言重新组织（严禁照抄原句），长度约 {prof['char_range']} 日文字符，分为 {prof['sentence_range']} 个自然句（每句以「。」结尾）。
2. 难度规范（JLPT {target_level}）：{prof['guide']}
3. 提供带 HTML <ruby> 标签的完整假名注音版本，格式如：<ruby>天気<rt>てんき</rt></ruby>。
4. 提炼 6~8 个核心词汇（含读音、JLPT 等级与 8 国语言释义 meaning_i18n，词汇难度以 {target_level} 为主）和 2 个 {target_level} 核心语法点（含 pattern、8 国语言说明 meaning_i18n、例句）。
5. 设计 1~2 道仿 JLPT {target_level} 阅读理解四选一选择题（quiz），含题干、选项、正确选项索引与 8 国语言解析 explanation_i18n。【硬性要求】quiz 中的 "question" 和 "options" 必须 100% 使用纯日语编写（符合 JLPT 真题风格，严禁出现任何中文或英文句子！），仅 "explanation_i18n" 使用 8 国语言。
6. 标题 title_i18n、导读 summary_i18n、每句 translations 必须完整覆盖全部 8 国语言键值（{langs_str}，不可留空），其中 ja 可提供やさしい日本語説明，同时保留 title (zh-CN)、summary (zh-CN)、每句 cn 字段兼容老系统。
7. 严格输出 JSON（"level" 字段必须为 "{target_level}"）：
{{
  "title": "简短清晰的中文标题（不超过28字）",
  "title_ja": "纯日文标题",
  "title_i18n": {{"zh-CN": "...", "zh-TW": "...", "en": "...", "ja": "...", "ko": "...", "vi": "...", "th": "...", "id": "..."}},
  "level": "{target_level}",
  "category": "科技生活",
  "summary": "一句话中文导读",
  "summary_i18n": {{"zh-CN": "...", "zh-TW": "...", "en": "...", "ja": "...", "ko": "...", "vi": "...", "th": "...", "id": "..."}},
  "sentences": [
    {{
      "ja": "日文原句。",
      "ruby": "带<ruby>注音</ruby>的日文句。",
      "cn": "自然流畅的简体中文翻译。",
      "translations": {{"zh-CN": "...", "zh-TW": "...", "en": "...", "ja": "...", "ko": "...", "vi": "...", "th": "...", "id": "..."}}
    }}
  ],
  "vocab": [
    {{
      "word": "単語",
      "reading": "たんご",
      "meaning": "单词",
      "meaning_i18n": {{"zh-CN": "单词", "zh-TW": "單詞", "en": "word", "ja": "ことば", "ko": "단어", "vi": "từ vựng", "th": "คำศัพท์", "id": "kosakata"}},
      "level": "N4"
    }}
  ],
  "grammar": [
    {{
      "pattern": "〜ようになる",
      "meaning": "变得……",
      "meaning_i18n": {{"zh-CN": "变得……", "zh-TW": "變得……", "en": "to come to do / become...", "ja": "〜という状態に変わる", "ko": "~하게 되다", "vi": "trở nên...", "th": "กลายเป็น...", "id": "mulai menjadi..."}},
      "example": "例句说明"
    }}
  ],
  "quiz": [
    {{
      "question": "本文の内容と合っているものはどれですか。（必ず自然な日本語のみで書くこと）",
      "options": ["日本語の選択肢A", "日本語の選択肢B", "日本語の選択肢C", "日本語の選択肢D"],
      "answer_index": 0,
      "explanation": "中文解析说明正误理由。",
      "explanation_i18n": {{"zh-CN": "...", "zh-TW": "...", "en": "...", "ja": "...", "ko": "...", "vi": "...", "th": "...", "id": "..."}}
    }}
  ]
}}"""
    article = call_llm_json(system_prompt, json.dumps(topic, ensure_ascii=False))
    # 防呆校验：确保 quiz 题干与选项 100% 为纯日语（防止部分模型误用中文出题）
    zh_only_re = re.compile(r"[为因这们没么吗个让说读还进计网电过对从时种将把给被里后吗呢啊呀]")
    kana_re = re.compile(r"[\u3040-\u30ff]")
    def _quiz_needs_ja_fix(qs: list) -> bool:
        for q in qs or []:
            texts = [str(q.get("question", ""))] + [str(o) for o in (q.get("options") or [])]
            for t in texts:
                if not t or not kana_re.search(t) or zh_only_re.search(t):
                    return True
        return False
    if _quiz_needs_ja_fix(article.get("quiz")):
        print("检测到 quiz 含非日语文本，正在自动修正为纯日语题干与选项…")
        fix_prompt = (
            f"你是 JLPT {target_level} 出题老师。请将下面 quiz 数组中的每一道题的 question 和 options "
            f"严格改写为 100% 自然纯日语（适合 JLPT {target_level}，严禁出现任何中文或英文），"
            f"保持 answer_index 与 explanation / explanation_i18n 含义完全一致。只输出 JSON：{{\"quiz\": [...]}}。"
        )
        fixed = call_llm_json(fix_prompt, json.dumps({"jp_article": "".join(s["ja"] for s in article.get("sentences", [])), "quiz": article.get("quiz", [])}, ensure_ascii=False))
        if isinstance(fixed.get("quiz"), list) and fixed["quiz"] and not _quiz_needs_ja_fix(fixed["quiz"]):
            article["quiz"] = fixed["quiz"]
    article["level"] = target_level
    article["date"] = date_str
    article["jp_text"] = "".join(s["ja"] for s in article["sentences"])
    article["cn_text"] = "".join(
        s.get("cn", s.get("translations", {}).get("zh-CN", "")) for s in article["sentences"]
    )
    return article


def format_srt_time(seconds: float) -> str:
    ms = max(0, int(round(seconds * 1000)))
    h, rem = divmod(ms, 3600000)
    m, rem = divmod(rem, 60000)
    s, ms = divmod(rem, 1000)
    return f"{h:02d}:{m:02d}:{s:02d},{ms:03d}"


def synthesize_audio_and_srt(sentences: list[dict], mp3_path: str, srt_path: str, level: str = "N3"):
    """使用 Azure TTS 合成 64kbps 单声道日语播报并捕获精准句级时间轴"""
    tts_rate = LEVEL_PROFILES.get(level, LEVEL_PROFILES["N3"])["tts_rate"]
    speech_config = speechsdk.SpeechConfig(
        subscription=os.environ["AZURE_SPEECH_KEY"],
        region=os.environ["AZURE_SPEECH_REGION"],
    )
    speech_config.speech_synthesis_voice_name = "ja-JP-NanamiNeural"
    speech_config.set_speech_synthesis_output_format(
        speechsdk.SpeechSynthesisOutputFormat.Audio16Khz64KBitRateMonoMp3
    )
    speech_config.set_property(
        speechsdk.PropertyId.SpeechServiceResponse_RequestSentenceBoundary, "true"
    )
    audio_config = speechsdk.audio.AudioOutputConfig(filename=mp3_path)
    synthesizer = speechsdk.SpeechSynthesizer(speech_config=speech_config, audio_config=audio_config)

    timings = []

    def on_boundary(evt):
        if evt.boundary_type == speechsdk.SpeechSynthesisBoundaryType.Sentence:
            start_s = evt.audio_offset / 10_000_000.0
            dur_s = evt.duration.total_seconds()
            timings.append((start_s, start_s + dur_s, evt.text.strip()))

    synthesizer.synthesis_word_boundary.connect(on_boundary)

    # SSML 合成：逐句 <s> + 固定句间停顿 + 略放慢语速，避免纯文本逐句起调造成的语气中断
    def tts_text(ja):
        # 合成专用文本：去掉引号，避免 」と 处被当作短语边界停顿+重新起调（画面字幕仍用原文）
        return ja.translate(str.maketrans("", "", "「」『』"))

    ssml_sentences = "".join(
        f"<s>{xml_escape(tts_text(s['ja']))}</s>" + ('<break time="350ms"/>' if i < len(sentences) - 1 else "")
        for i, s in enumerate(sentences)
    )
    ssml = (
        '<speak version="1.0" xmlns="http://www.w3.org/2001/10/synthesis" xml:lang="ja-JP">'
        f'<voice name="ja-JP-NanamiNeural"><prosody rate="{tts_rate}">'
        f"{ssml_sentences}</prosody></voice></speak>"
    )
    result = synthesizer.speak_ssml_async(ssml).get()
    if result.reason != speechsdk.ResultReason.SynthesizingAudioCompleted:
        raise RuntimeError(f"Azure TTS 合成失败: {result.reason}")

    # 兜底：若句级事件未触发则按字符比例估算字幕时间轴
    if len(timings) != len(sentences):
        timings = []
        total_dur = max(10.0, result.audio_duration.total_seconds())
        total_chars = sum(len(s["ja"]) for s in sentences) or 1
        cur = 0.0
        for s in sentences:
            dur = total_dur * (len(s["ja"]) / total_chars)
            timings.append((cur, cur + dur, s["ja"]))
            cur += dur

    # 生成双语对照 SRT（上方日文，下方中文）
    with open(srt_path, "w", encoding="utf-8") as f:
        for idx, (start_s, end_s, ja_line) in enumerate(timings, 1):
            cn_line = sentences[idx - 1]["cn"] if idx <= len(sentences) else ""
            subtitle_body = f"{ja_line}\n{cn_line}" if cn_line else ja_line
            f.write(f"{idx}\n{format_srt_time(start_s)} --> {format_srt_time(end_s)}\n{subtitle_body}\n\n")
    return timings


def find_cjk_font() -> str:
    candidates = (
        glob.glob("/usr/share/fonts/**/NotoSansCJK*Bold*.ttc", recursive=True)
        + glob.glob("/usr/share/fonts/**/NotoSansCJK*.ttc", recursive=True)
    )
    if not candidates:
        raise FileNotFoundError("未找到 NotoSansCJK 字体，请确认已安装 fonts-noto-cjk")
    return candidates[0]


def wrap_text(text: str, max_chars: int = 18) -> list[str]:
    return [text[i : i + max_chars] for i in range(0, len(text), max_chars)]


def load_background(w=1280, h=720):
    """网站同款配色背景：米白纸面 + 赭黄/玉绿/天蓝/粉色几何装饰 + 中央白卡。"""
    img = Image.new("RGB", (w, h), (253, 250, 245))  # --canvas
    draw = ImageDraw.Draw(img, "RGBA")
    # 四角柔和色块（网站 visual-theme 色板）
    draw.ellipse([(-220, -260), (420, 300)], fill=(255, 212, 127, 150))    # ochre
    draw.ellipse([(980, -240), (1520, 260)], fill=(131, 176, 230, 130))    # sky
    draw.ellipse([(-200, 470), (340, 900)], fill=(121, 198, 179, 120))     # jade
    draw.ellipse([(1020, 500), (1500, 920)], fill=(255, 184, 187, 130))    # rose
    draw.ellipse([(1080, 60), (1180, 160)], fill=(238, 88, 35, 200))       # orange 点缀
    draw.ellipse([(90, 560), (150, 620)], fill=(43, 73, 188, 200))         # blue 点缀
    # 中央白卡
    draw.rounded_rectangle([(70, 92), (1210, 602)], radius=28, fill=(255, 255, 255, 242),
                           outline=(226, 217, 206, 255), width=2)  # --hair
    # 新闻主播人物（右下角，正在播报）
    anchor_path = os.path.join(os.path.dirname(__file__), "..", "assets", "anchor.png")
    if os.path.exists(anchor_path):
        anchor = Image.open(anchor_path).convert("RGBA")
        anchor.thumbnail((240, 300))
        img.paste(anchor, (w - anchor.width - 18, h - anchor.height), anchor)
    return img

def ruby_to_reading(ruby_html: str) -> str:
    """<ruby>役割<rt>やくわり</rt></ruby> -> 役割（やくわり），其余标签去掉。"""
    text = re.sub(r"<ruby>(.*?)<rt>(.*?)</rt></ruby>", r"\1（\2）", ruby_html or "")
    return re.sub(r"<[^>]+>", "", text)


def wrap_by_width(draw, text, font, max_width):
    if " " in text and all(ord(c) < 128 for c in text):
        lines, cur = [], ""
        for word in text.split():
            trial = f"{cur} {word}".strip()
            if draw.textlength(trial, font=font) > max_width and cur:
                lines.append(cur)
                cur = word
            else:
                cur = trial
        if cur:
            lines.append(cur)
        return lines
    lines, cur = [], ""
    max_chars = max(8, int(max_width // max(1, font.size)))
    for ch in text:
        if cur and (len(cur) >= max_chars or draw.textlength(cur + ch, font=font) > max_width):
            lines.append(cur)
            cur = ch
        else:
            cur += ch
    if cur:
        lines.append(cur)
    # 标点不单独成行
    merged = []
    for line in lines:
        # 行首标点只把标点本身并到上一行，不能整行合并
        while merged and line and line[0] in "。、！？」）”’":
            merged[-1] += line[0]
            line = line[1:]
        if line:
            merged.append(line)
    return merged


def draw_centered(draw, lines, y, font, fill, line_h, stroke_fill=(255, 255, 255), stroke=2, center_x=500):
    for line in lines:
        w = draw.textlength(line, font=font)
        draw.text((center_x - w / 2, y), line, font=font, fill=fill,
                  stroke_width=stroke, stroke_fill=stroke_fill)
        y += line_h
    return y


def draw_left(draw, lines, x, y, font, fill, line_h):
    for line in lines:
        draw.text((x, y), line, font=font, fill=fill)
        y += line_h
    return y


def render_visuals(article: dict, bg_path: str, cover_path: str):
    """封面图：网站配色背景 + 主播 + 标题（无网址）。"""
    font_path = find_cjk_font()
    img = load_background()
    draw = ImageDraw.Draw(img)
    x = 110
    badge = f"JLPT {article['level']} 毎日ニュース | {article['date']}"
    badge_color = LEVEL_PROFILES.get(article.get("level"), LEVEL_PROFILES["N3"])["badge_color"]
    bf = ImageFont.truetype(font_path, 28)
    draw.rounded_rectangle([(x, 128), (x + draw.textlength(badge, font=bf) + 36, 182)],
                           radius=12, fill=badge_color)
    draw.text((x + 18, 138), badge, font=bf, fill=(255, 255, 255))
    y = draw_left(draw, wrap_by_width(draw, article["title_ja"], ImageFont.truetype(font_path, 56), 1040)[:3],
                  x, 224, ImageFont.truetype(font_path, 52), (41, 35, 35), 68)
    draw.line([(x, y + 14), (x + 120, y + 14)], fill=(238, 88, 35), width=5)
    draw_left(draw, wrap_by_width(draw, article["title"], ImageFont.truetype(font_path, 38), 860)[:2],
              x, y + 40, ImageFont.truetype(font_path, 36), (188, 57, 14), 48)
    img.save(bg_path, quality=92)
    img.save(cover_path, quality=92)

def render_frames(article: dict, timings: list):
    """逐句画面：上方假名读音行、中间日文原句、下方中文翻译，底部留波形区。"""
    font_path = find_cjk_font()
    os.makedirs("build/frames", exist_ok=True)
    entries = []
    for idx, sentence in enumerate(article["sentences"]):
        img = load_background()
        draw = ImageDraw.Draw(img)
        x, width = 110, 1040  # 读音/日文拉满白框；中文/英文收窄避开主播
        badge = f"JLPT {article['level']} 毎日ニュース"
        badge_color = LEVEL_PROFILES.get(article.get("level"), LEVEL_PROFILES["N3"])["badge_color"]
        bf = ImageFont.truetype(font_path, 26)
        draw.rounded_rectangle([(x, 120), (x + draw.textlength(badge, font=bf) + 32, 168)],
                               radius=11, fill=badge_color)
        draw.text((x + 16, 129), badge, font=bf, fill=(255, 255, 255))
        reading = ruby_to_reading(sentence.get("ruby", "")) or sentence["ja"]
        en_text = sentence.get("translations", {}).get("en", "")
        # 自适应字号：从大到小试，直到整块文字装进白卡（底部留给波形）
        for r_size, j_size, c_size, e_size in [(32, 54, 36, 30), (30, 50, 34, 28), (28, 46, 32, 26), (26, 43, 30, 25), (24, 40, 29, 24), (22, 37, 27, 22), (20, 34, 25, 20)]:
            r_lines = wrap_by_width(draw, reading, ImageFont.truetype(font_path, r_size), width)
            j_lines = wrap_by_width(draw, sentence["ja"], ImageFont.truetype(font_path, j_size), width)
            c_lines = wrap_by_width(draw, sentence.get("cn", ""), ImageFont.truetype(font_path, c_size), 860)
            e_lines = wrap_by_width(draw, en_text, ImageFont.truetype(font_path, e_size), 860) if en_text else []
            total = (len(r_lines) * (r_size + 12) + 14 + len(j_lines) * (j_size + 14) + 34
                     + len(c_lines) * (c_size + 12) + (10 + len(e_lines) * (e_size + 9) if e_lines else 0))
            if 180 + total <= 596:
                break
        y = draw_left(draw, r_lines, x, 180, ImageFont.truetype(font_path, r_size), (43, 73, 188), r_size + 12)
        y = draw_left(draw, j_lines, x, y + 14, ImageFont.truetype(font_path, j_size), (41, 35, 35), j_size + 14)
        draw.line([(x, y + 10), (x + 120, y + 10)], fill=(238, 88, 35), width=5)
        y = draw_left(draw, c_lines, x, y + 32, ImageFont.truetype(font_path, c_size), (188, 57, 14), c_size + 12)
        if e_lines:
            draw_left(draw, e_lines, x, y + 10, ImageFont.truetype(font_path, e_size), (89, 81, 78), e_size + 9)
        frame_path = f"build/frames/frame_{idx:02d}.jpg"
        img.save(frame_path, quality=90)
        start_s, end_s = timings[idx][0], timings[idx][1]
        next_start = timings[idx + 1][0] if idx + 1 < len(timings) else end_s + 0.4
        entries.append((frame_path, max(0.5, next_start - start_s)))
    with open("build/frames.txt", "w", encoding="utf-8") as f:
        for frame_path, dur in entries:
            f.write(f"file '{os.path.abspath(frame_path)}'\nduration {dur:.3f}\n")
        f.write(f"file '{os.path.abspath(entries[-1][0])}'\n")

def attach_audio_and_timings(article: dict, timings: list, mp3_src: str) -> None:
    date_str = article.get("date") or datetime.date.today().isoformat()
    os.makedirs("data/audio", exist_ok=True)
    mp3_dst = f"data/audio/{date_str}.mp3"
    if os.path.exists(mp3_src):
        shutil.copyfile(mp3_src, mp3_dst)
        article["audio_path"] = f"audio/{date_str}.mp3"
    for idx, sentence in enumerate(article.get("sentences", [])):
        if idx < len(timings):
            sentence["start"] = round(float(timings[idx][0]), 3)
            sentence["end"] = round(float(timings[idx][1]), 3)


def main():
    jst = datetime.timezone(datetime.timedelta(hours=9))
    now_jst = datetime.datetime.now(jst)
    date_str = now_jst.strftime("%Y-%m-%d")
    target_level = pick_target_level(now_jst)

    if os.environ.get("REUSE_LATEST") == "true" and os.path.exists("data/latest.json"):
        with open("data/latest.json", encoding="utf-8") as f:
            article = json.load(f)
        if article.get("date") == date_str:
            print(f"复用今日已发布新闻重新合成 ({article.get('level', 'N3')}): {article['title']}")
            article["youtube_id"] = None
            article["bvid"] = None
            os.makedirs("build", exist_ok=True)
            timings = synthesize_audio_and_srt(
                article["sentences"], "build/audio.mp3", "build/sub.srt", article.get("level", "N3")
            )
            attach_audio_and_timings(article, timings, "build/audio.mp3")
            render_frames(article, timings)
            render_visuals(article, "build/bg.jpg", "build/cover.jpg")
            with open("data/latest.json", "w", encoding="utf-8") as f:
                json.dump(article, f, ensure_ascii=False, indent=2)
            print(f"重新生成完成，B站合规结果: {article['bili_safe']}")
            return

    print(f"今日目标难度: JLPT {target_level} (语速 {LEVEL_PROFILES[target_level]['tts_rate']})")
    recent_history = load_recent_history("data", limit=30)
    print(f"已加载近期历史选题 {len(recent_history)} 条用于防重复")
    raw_entries = fetch_rss_entries()
    candidates = prefilter_candidates(raw_entries, max_candidates=12, recent_history=recent_history)
    chosen = select_best_news_with_llm(candidates, call_llm_json, recent_history=recent_history)
    print(f"选中选题: {chosen['title']}")

    article = rewrite_for_jlpt(chosen, date_str, target_level)
    article["source_title"] = chosen.get("title", "")
    article["source_link"] = chosen.get("link", "")
    article["bili_safe"] = final_audit_content(
        article["title"], article["jp_text"], article["cn_text"], call_llm_json
    )
    article["youtube_id"] = None
    article["bvid"] = None

    os.makedirs("build", exist_ok=True)
    os.makedirs("data/history", exist_ok=True)

    timings = synthesize_audio_and_srt(
        article["sentences"], "build/audio.mp3", "build/sub.srt", target_level
    )
    attach_audio_and_timings(article, timings, "build/audio.mp3")
    render_frames(article, timings)
    render_visuals(article, "build/bg.jpg", "build/cover.jpg")

    with open("data/latest.json", "w", encoding="utf-8") as f:
        json.dump(article, f, ensure_ascii=False, indent=2)
    print(f"生成完成，B站合规结果: {article['bili_safe']}")


if __name__ == "__main__":
    main()
