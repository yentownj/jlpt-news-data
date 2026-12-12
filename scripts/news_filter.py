import json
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


def prefilter_candidates(rss_entries: list[dict], max_candidates: int = 8) -> list[dict]:
    """第一道防线：本地正则快速过滤明显高危条目"""
    safe_list = []
    seen_titles = set()
    for item in rss_entries:
        title = item.get("title", "").strip()
        summary = item.get("summary", "").strip()
        if not title or title in seen_titles:
            continue
        text = f"{title} {summary}"
        if any(p.search(text) for p in COMPILED_BLOCKLIST):
            continue
        seen_titles.add(title)
        safe_list.append({"title": title, "summary": summary[:240]})
        if len(safe_list) >= max_candidates:
            break
    return safe_list


def select_best_news_with_llm(candidates: list[dict], call_llm_json) -> dict:
    """第二道防线：LLM 合规审核与 JLPT 选题择优；全军覆没时返回常青选题"""
    if not candidates:
        return random.choice(EVERGREEN_TOPICS)

    system_prompt = """你是面向中国大陆 B站日语学习区的合规审核与选题编辑。
请从候选日本新闻中挑选【B站过审率最高、最适合 JLPT 考生学习】的 1 条新闻。

一票否决（严禁选择）：
1. 涉及中国、中日关系、台湾/港澳、国际政治、战争、军事、政府领导人或政党争端；
2. 历史/宗教/民族争议、游行示威、容易引发评论区对立的话题；
3. 恶性犯罪、自杀、毒品、赌博、低俗擦边、娱乐圈丑闻；
4. 人员伤亡灾难事故或投资理财/医疗偏方。

优先选择：日常生活、科技数码、科学发现、铁道交通、季节气候、饮食文化、教育职场、环保节能。

严格返回 JSON：
{"selected_index": 0, "risk_level": "low", "reason": "简短说明"}
若全部不合规，selected_index 返回 -1。"""

    indexed = [{"index": i, **c} for i, c in enumerate(candidates)]
    res = call_llm_json(system_prompt, json.dumps(indexed, ensure_ascii=False))
    idx = res.get("selected_index", -1)

    if isinstance(idx, int) and 0 <= idx < len(candidates) and res.get("risk_level") == "low":
        return candidates[idx]
    return random.choice(EVERGREEN_TOPICS)


def final_audit_content(title: str, jp_text: str, cn_text: str, call_llm_json) -> bool:
    """第三道防线：改写后复检，决定是否触发 B站发布熔断"""
    system_prompt = """你是 B站内容安全审核员。检查以下即将发布的日语学习标题、日文正文与中文翻译。
若包含政治敏感、涉华争议、军事外交、暴力犯罪、低俗色情或煽动对立表述，返回 safe: false。
严格返回 JSON：{"safe": true, "issue": ""}"""

    payload = json.dumps({"title": title, "jp": jp_text, "cn": cn_text}, ensure_ascii=False)
    res = call_llm_json(system_prompt, payload)
    return bool(res.get("safe", False))
