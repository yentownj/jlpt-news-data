import glob
import json
import os
import random
import re

# 本地硬拦截词库（涉政、涉华敏感、军事、恶性案件、高伤亡事故、成人低俗）
BLOCKED_PATTERNS = [
    r"首相|内閣|国会|選挙|政党|自民党|外交|領土|領海|制裁|大使館|首脳会談|靖国",
    r"中国|台湾|香港|新疆|チベット|北朝鮮|ロシア|ウクライナ|イスラエル|ガザ|大統領",
    r"自衛隊|軍隊|ミサイル|核兵器|原発処理水|防衛費|基地|軍事|戦闘機|軍艦",
    r"殺人|殺害|死体|遺体|自殺|放火|強盗|暴行|逮捕|容疑者|覚醒剤|大麻|薬物|テロ|銃撃",
    r"性犯罪|わいせつ|児童ポルノ|風俗|不倫|カルト|デモ|暴動|ストライキ",
    r"死者|行方不明|犠牲者|墜落|大破|爆発",
]
COMPILED_BLOCKLIST = [re.compile(p) for p in BLOCKED_PATTERNS]

# 当所有当日 RSS 均不适合 B站时的常青兜底选题
EVERGREEN_TOPICS = [
    {
        "title": "日本のコンビニの便利なサービスと新しい工夫",
        "summary": "日本のコンビニではキャッシュレス決済や健康志向の弁当、セルフレジなど日々の生活を便利にする工夫が広がっています。",
    },
    {
        "title": "日本の四季と季節の食べ物を楽しむ文化",
        "summary": "日本では春から冬までそれぞれの季節に合わせた旬の食材や行事を楽しむ文化が大切にされています。",
    },
    {
        "title": "日本の鉄道の正確さとICカードによる快適な移動",
        "summary": "日本の電車は時間に正確なことで知られ、交通系ICカードやスマホ決済で通勤や旅行がさらに快適になっています。",
    },
]


def _normalize_text(text: str) -> str:
    return re.sub(r"[\s　「」『』【】（）()・、。！？!?.,:：\-—/]+", "", (text or "").lower())


def _bigrams(text: str) -> set[str]:
    norm = _normalize_text(text)
    if len(norm) < 2:
        return {norm} if norm else set()
    return {norm[i : i + 2] for i in range(len(norm) - 1)}


def _is_similar_to_history(title: str, summary: str, history_items: list[dict]) -> bool:
    cand_norm = _normalize_text(title)
    cand_bg = _bigrams(title)
    cand_full_bg = _bigrams(f"{title}{summary[:120]}")
    if not cand_norm:
        return False

    for h in history_items:
        for field in ("source_title", "title_ja", "title"):
            past = h.get(field, "")
            past_norm = _normalize_text(past)
            if not past_norm:
                continue
            if cand_norm == past_norm or cand_norm in past_norm or past_norm in cand_norm:
                return True
            past_bg = _bigrams(past)
            if not past_bg or not cand_bg:
                continue
            overlap = len(cand_bg & past_bg) / min(len(cand_bg), len(past_bg))
            if overlap >= 0.42:
                return True
            if cand_full_bg:
                overlap_full = len(cand_full_bg & past_bg) / min(len(cand_full_bg), len(past_bg))
                if overlap_full >= 0.50:
                    return True
    return False


def load_recent_history(data_dir: str = "data", limit: int = 30) -> list[dict]:
    """读取近期已发布新闻记录，用于 URL/标题/语义级防重复选题"""
    items: list[dict] = []
    seen_dates: set[str] = set()

    index_path = os.path.join(data_dir, "index.json")
    if os.path.exists(index_path):
        try:
            for row in json.load(open(index_path, encoding="utf-8"))[:limit]:
                d = row.get("date", "")
                if d:
                    seen_dates.add(d)
                items.append({
                    "date": d,
                    "title": row.get("title", ""),
                    "title_ja": row.get("title_ja", ""),
                    "source_title": row.get("source_title", ""),
                    "source_link": row.get("source_link", ""),
                })
        except Exception:
            pass

    hist_files = sorted(glob.glob(os.path.join(data_dir, "history", "*.json")), reverse=True)[:limit]
    for path in hist_files:
        try:
            row = json.load(open(path, encoding="utf-8"))
            d = row.get("date", "")
            # Enrich existing entry or append
            matched = next((x for x in items if x.get("date") == d), None)
            if matched:
                if row.get("source_title") and not matched.get("source_title"):
                    matched["source_title"] = row["source_title"]
                if row.get("source_link") and not matched.get("source_link"):
                    matched["source_link"] = row["source_link"]
            elif d not in seen_dates:
                seen_dates.add(d)
                items.append({
                    "date": d,
                    "title": row.get("title", ""),
                    "title_ja": row.get("title_ja", ""),
                    "source_title": row.get("source_title", ""),
                    "source_link": row.get("source_link", ""),
                })
        except Exception:
            continue
    return items[:limit]


def prefilter_candidates(
    rss_entries: list[dict],
    max_candidates: int = 12,
    recent_history: list[dict] | None = None,
) -> list[dict]:
    """第一道防线：本地正则过滤高危条目 + 历史链接/标题/相似度去重"""
    history = recent_history or []
    used_links = {h.get("source_link", "").strip() for h in history if h.get("source_link")}

    safe_list = []
    seen_titles = set()
    for item in rss_entries:
        title = item.get("title", "").strip()
        summary = item.get("summary", "").strip()
        link = item.get("link", "").strip()
        if not title or title in seen_titles:
            continue
        if link and link in used_links:
            continue
        text = f"{title} {summary}"
        if any(p.search(text) for p in COMPILED_BLOCKLIST):
            continue
        if _is_similar_to_history(title, summary, history):
            print(f"跳过与历史重复/相似选题: {title}")
            continue
        seen_titles.add(title)
        safe_list.append({"title": title, "summary": summary[:240], "link": link})
        if len(safe_list) >= max_candidates:
            break
    return safe_list


def select_best_news_with_llm(
    candidates: list[dict],
    call_llm_json,
    recent_history: list[dict] | None = None,
) -> dict:
    """第二道防线：LLM 合规审核、历史主题避重与 JLPT 选题择优；全军覆没时返回未用常青选题"""
    history = recent_history or []
    if not candidates:
        fresh_evergreen = [
            t for t in EVERGREEN_TOPICS if not _is_similar_to_history(t["title"], t["summary"], history)
        ]
        return random.choice(fresh_evergreen or EVERGREEN_TOPICS)

    recent_lines = [
        f"- {h.get('date', '')}: {h.get('title_ja') or h.get('title', '')}（{h.get('title', '')}）"
        for h in history[:14]
        if h.get("title") or h.get("title_ja")
    ]
    recent_block = "\n".join(recent_lines) if recent_lines else "（暂无历史记录）"

    system_prompt = f"""你是面向中国大陆 B站日语学习区的合规审核与选题编辑。
请从候选日本新闻中挑选【B站过审率最高、最适合 JLPT 考生学习、且与近期已发布选题完全不同】的 1 条新闻。

【严禁重复选题】以下为近期已发布过的新闻，严禁选择与它们同一事件、同一核心事物或高度相似的候选条目：
{recent_block}

一票否决（严禁选择）：
1. 与上方近期已发布新闻主题重复或高度相似（例如已报道过鸡蛋/某位获奖者等，严禁再选）；
2. 涉及中国、中日关系、台湾/港澳、国际政治、战争、军事、政府领导人或政党争端；
3. 历史/宗教/民族争议、游行示威、容易引发评论区对立的话题；
4. 恶性犯罪、自杀、毒品、赌博、低俗擦边、娱乐圈丑闻；
5. 人员伤亡灾难事故或投资理财/医疗偏方。

优先选择：日常生活、科技数码、科学发现、铁道交通、季节气候、饮食文化、教育职场、环保节能。

严格返回 JSON：
{{"selected_index": 0, "risk_level": "low", "reason": "简短说明"}}
若全部不合规或全部与历史重复，selected_index 返回 -1。"""

    indexed = [{"index": i, "title": c["title"], "summary": c["summary"]} for i, c in enumerate(candidates)]
    res = call_llm_json(system_prompt, json.dumps(indexed, ensure_ascii=False))
    idx = res.get("selected_index", -1)

    if isinstance(idx, int) and 0 <= idx < len(candidates) and res.get("risk_level") == "low":
        return candidates[idx]

    fresh_evergreen = [
        t for t in EVERGREEN_TOPICS if not _is_similar_to_history(t["title"], t["summary"], history)
    ]
    return random.choice(fresh_evergreen or EVERGREEN_TOPICS)


def final_audit_content(title: str, jp_text: str, cn_text: str, call_llm_json) -> bool:
    """第三道防线：改写后复检，决定是否触发 B站发布熔断"""
    system_prompt = """你是 B站内容安全审核员。检查以下即将发布的日语学习标题、日文正文与中文翻译。
若包含政治敏感、涉华争议、军事外交、暴力犯罪、低俗色情或煽动对立表述，返回 safe: false。
严格返回 JSON：{"safe": true, "issue": ""}"""

    payload = json.dumps({"title": title, "jp": jp_text, "cn": cn_text}, ensure_ascii=False)
    res = call_llm_json(system_prompt, payload)
    return bool(res.get("safe", False))
