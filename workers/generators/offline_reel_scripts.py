from __future__ import annotations

import hashlib
import re
import unicodedata
from typing import Any, Mapping


def normalize_arabic_text(value: Any) -> str:
    text = unicodedata.normalize("NFKC", str(value or ""))
    text = re.sub(r"[\u064B-\u065F\u0670\u0640]", "", text)
    text = text.translate(str.maketrans({
        "أ": "ا", "إ": "ا", "آ": "ا", "ٱ": "ا",
        "ى": "ي", "ة": "ه",
    }))
    return " ".join(re.sub(r"[^\w\s]", " ", text).lower().split())


def tashkeel_ratio(value: str) -> float:
    letters = len(re.findall(r"[\u0621-\u064A]", value or ""))
    marks = len(re.findall(r"[\u064B-\u065F\u0670]", value or ""))
    return marks / max(1, letters)


_ARABIC_DIACRITICS_RE = re.compile(r"[\u064B-\u065F\u0670\u0640]")
DISPLAY_BODY_MAX_WORDS = 14


def strip_arabic_diacritics(value: Any) -> str:
    """Remove tashkeel and tatweel, keeping every letter and punctuation mark as written."""
    return _ARABIC_DIACRITICS_RE.sub("", str(value or ""))


def split_narration_for_display(narration: str, parts: int = 5) -> list[str]:
    """Split a narration into consecutive on-screen segments, one per scene.

    Words stay in order and every word is used once; each segment is capped at
    DISPLAY_BODY_MAX_WORDS so it fits the caption card.
    """
    words = strip_arabic_diacritics(narration).split()
    count = max(1, int(parts))
    if not words:
        return [""] * count
    base, extra = divmod(len(words), count)
    segments: list[str] = []
    cursor = 0
    for index in range(count):
        size = base + (1 if index < extra else 0)
        chunk = words[cursor: cursor + size]
        cursor += size
        segments.append(" ".join(chunk[:DISPLAY_BODY_MAX_WORDS]))
    return segments


def offline_display_scenes(script: Mapping[str, Any]) -> list[dict[str, str]]:
    """Arabic on-screen text for an offline-bank script.

    The bank stores English scene headings and descriptions that exist only to find
    background footage. They must never be drawn on an Arabic reel, so the card shows
    the Arabic topic as its heading and the matching part of the narration as its body.
    """
    scenes = script.get("scenes")
    if not isinstance(scenes, list):
        return []
    topic = " ".join(strip_arabic_diacritics(script.get("topic")).split())
    segments = split_narration_for_display(str(script.get("narration") or ""), parts=len(scenes) or 1)
    display: list[dict[str, str]] = []
    for index, scene in enumerate(scenes):
        query = scene.get("search_query") if isinstance(scene, Mapping) else ""
        display.append({
            "heading": topic,
            "body": segments[index] if index < len(segments) else "",
            "search_query": str(query or ""),
        })
    return display


def _scene(heading: str, body: str, query: str) -> dict[str, str]:
    return {"heading": heading, "body": body, "search_query": query}


OFFLINE_SCRIPT_BANK: tuple[dict[str, Any], ...] = (
    {
        "script_id": "technical-passwords-01",
        "category": "technical",
        "topic": "حماية الحسابات بكلمات مرور قوية",
        "narration": (
            "لَا تَجْعَلْ كَلِمَةَ الْمُرُورِ الْوَاحِدَةَ مِفْتَاحًا لِكُلِّ حَيَاتِكَ الرَّقْمِيَّةِ. "
            "اِخْتَرْ كَلِمَةً طَوِيلَةً وَفَرِيدَةً لِكُلِّ حِسَابٍ، وَفَعِّلِ الْمُصَادَقَةَ الثُّنَائِيَّةَ، "
            "وَلَا تُشَارِكْ رُمُوزَ التَّحَقُّقِ مَعَ أَيِّ شَخْصٍ. "
            "خُطْوَاتٌ بَسِيطَةٌ تَجْعَلُ حِمَايَةَ حِسَابَاتِكَ أَقْوَى."
        ),
        "caption": "اِبْدَأْ بِكَلِمَةِ مُرُورٍ فَرِيدَةٍ، وَاجْعَلِ الْمُصَادَقَةَ الثُّنَائِيَّةَ خَطْوَتَكَ التَّالِيَةَ. #أَمَان_رَقْمِيّ #تِقْنِيَة",
        "hashtags": ["أمان_رقمي", "تقنية", "حماية_الحسابات"],
        "scenes": [
            _scene("Digital Identity", "A person reviewing account settings on a laptop", "person laptop account security settings"),
            _scene("Unique Password", "Close view of a password manager interface, no readable credentials", "password manager interface computer"),
            _scene("Two Factor Security", "A phone receiving a generic authentication prompt", "smartphone two factor authentication"),
            _scene("Safe Verification", "A user protecting a phone screen in a public place", "person protecting smartphone screen"),
            _scene("Secure Routine", "A calm workspace with laptop and phone", "secure digital workspace laptop phone"),
        ],
    },
    {
        "script_id": "services-custom-apps-01",
        "category": "services_ad",
        "topic": "تحويل الفكرة إلى تطبيق عملي",
        "narration": (
            "هَلْ تَمْلِكُ فِكْرَةً تُرِيدُ تَحْوِيلَهَا إِلَى خِدْمَةٍ رَقْمِيَّةٍ؟ "
            "لَا تَبْدَأْ بِالْكُودِ مُبَاشَرَةً؛ اِبْدَأْ بِفَهْمِ الْمُشْكِلَةِ وَاحْتِيَاجَاتِ الْمُسْتَخْدِمِ. "
            "ثُمَّ حَدِّدِ الْمِيزَاتِ الْأَسَاسِيَّةَ، وَصَمِّمْ تَجْرِبَةً وَاضِحَةً، وَاخْتَبِرْهَا قَبْلَ التَّوَسُّعِ. "
            "الْحَلُّ النَّاجِحُ يَبْدَأُ بِخُطَّةٍ ذَكِيَّةٍ."
        ),
        "caption": "فِكْرَتُكَ تَسْتَحِقُّ تَخْطِيطًا وَتَنْفِيذًا يَضَعَانِ الْمُسْتَخْدِمَ فِي الْمُقَدِّمَةِ. #تَطْوِير_تَطْبِيقَات #خِدْمَات_رَقْمِيَّة",
        "hashtags": ["تطوير_تطبيقات", "خدمات_رقمية", "حلول_ذكية"],
        "scenes": [
            _scene("The Idea", "A founder sketching an app concept in a notebook", "entrepreneur sketching mobile app idea notebook"),
            _scene("User Needs", "A designer reviewing a simple user journey on a board", "UX designer user journey whiteboard"),
            _scene("Product Planning", "A team arranging feature cards on a planning board", "software product planning sticky notes"),
            _scene("Prototype", "A mobile app wireframe displayed on a tablet", "mobile app wireframe prototype tablet"),
            _scene("Launch Ready", "A small team reviewing a finished app on devices", "team reviewing mobile application devices"),
        ],
    },
    {
        "script_id": "ai-tools-01",
        "category": "ai_tools",
        "topic": "استخدام الذكاء الاصطناعي بوعي",
        "narration": (
            "الذَّكَاءُ الِاصْطِنَاعِيُّ أَدَاةٌ تُسَاعِدُكَ، وَلَيْسَ بَدِيلًا عَنْ حُكْمِكَ وَخِبْرَتِكَ. "
            "اِشْرَحْ لَهُ الْمَهَمَّةَ بِوُضُوحٍ، وَحَدِّدِ السِّيَاقَ وَالنَّتِيجَةَ الْمَطْلُوبَةَ، "
            "ثُمَّ رَاجِعِ الْمُخْرَجَاتِ وَتَحَقَّقْ مِنْ مَصَادِرِ الْمَعْلُومَاتِ الْمُهِمَّةِ. "
            "اِسْتَخْدِمِ التِّقْنِيَةَ لِتُحَسِّنَ قَرَارَكَ، لَا لِتُسَلِّمَهَا قَرَارَكَ."
        ),
        "caption": "اِسْتَفِدْ مِنَ الذَّكَاءِ الِاصْطِنَاعِيِّ، وَاحْتَفِظْ بِدَوْرِكَ فِي الْمُرَاجَعَةِ وَالْقَرَارِ. #ذَكَاء_اصْطِنَاعِي #تَعَلُّم",
        "hashtags": ["ذكاء_اصطناعي", "تعلم", "إنتاجية"],
        "scenes": [
            _scene("Human And AI", "A person working alongside an abstract AI interface", "person working with artificial intelligence interface"),
            _scene("Clear Instructions", "A laptop showing a structured prompt outline without readable text", "structured prompt laptop workspace"),
            _scene("Review Results", "A professional reviewing generated material on screen", "professional reviewing digital content screen"),
            _scene("Verify Sources", "A researcher comparing notes and source documents", "researcher checking source documents"),
            _scene("Human Decision", "A person making a considered decision at a desk", "professional thoughtful decision workspace"),
        ],
    },
    {
        "script_id": "technical-backups-02",
        "category": "technical",
        "topic": "النسخ الاحتياطي وحماية الملفات",
        "narration": (
            "مَلَفَّاتُكَ الْمُهِمَّةُ تَسْتَحِقُّ خُطَّةَ حِمَايَةٍ، لَا مُجَرَّدَ أَمَلٍ بِأَنْ تَبْقَى سَلِيمَةً. "
            "اِحْفَظْ نُسْخَةً اِحْتِيَاطِيَّةً فِي مَكَانٍ مُنْفَصِلٍ، وَحَدِّثْهَا بِانْتِظَامٍ، "
            "وَاخْتَبِرْ إِمْكَانِيَّةَ اسْتِعَادَةِ الْمَلَفَّاتِ. "
            "النُّسْخَةُ الَّتِي لَا تُخْتَبَرُ قَدْ لَا تُسَاعِدُكَ عِنْدَ الْحَاجَةِ."
        ),
        "caption": "اِحْفَظْ نُسَخَكَ الِاحْتِيَاطِيَّةَ، وَاخْتَبِرِ اسْتِعَادَتَهَا قَبْلَ أَنْ تَحْتَاجَ إِلَيْهَا. #نُسَخ_اِحْتِيَاطِيَّة #أَمَان_رَقْمِيّ",
        "hashtags": ["نسخ_احتياطية", "أمان_رقمي", "ملفات"],
        "scenes": [
            _scene("Important Files", "A person organizing digital files on a computer", "organizing digital files computer"),
            _scene("Backup Storage", "An external drive beside a laptop", "external hard drive laptop backup"),
            _scene("Cloud Copy", "A secure cloud storage concept on a screen", "cloud storage data backup concept"),
            _scene("Restore Test", "A person restoring files from a backup interface", "data restore backup computer"),
            _scene("Peace Of Mind", "A tidy workspace with protected storage devices", "organized secure office storage devices"),
        ],
    },
    {
        "script_id": "technical-phishing-03",
        "category": "technical",
        "topic": "تمييز الروابط والرسائل الاحتيالية",
        "narration": (
            "لَا تَضْغَطْ عَلَى كُلِّ رَابِطٍ يَصِلُ إِلَى هَاتِفِكَ، حَتَّى لَوْ بَدَا الرِّسَالَةُ مُقْنِعَةً. "
            "تَفَقَّدِ الْمُرْسِلَ، وَاقْرَأِ الْعُنْوَانَ بِتَأَنٍّ، وَلَا تُدْخِلْ بَيَانَاتِكَ فِي صَفْحَةٍ مُشْتَبَهٍ بِهَا. "
            "عِنْدَ الشَّكِّ، اِفْتَحِ الْمَوْقِعَ الرَّسْمِيَّ بِنَفْسِكَ. "
            "التَّمَهُّلُ خُطْوَةٌ مُهِمَّةٌ لِحِمَايَةِ بَيَانَاتِكَ."
        ),
        "caption": "تَمَهَّلْ قَبْلَ فَتْحِ الرَّوَابِطِ، وَتَحَقَّقْ مِنَ الْمُرْسِلِ وَعُنْوَانِ الْمَوْقِعِ. #تَوْعِيَة_رَقْمِيَّة #حِمَايَة",
        "hashtags": ["توعية_رقمية", "حماية", "تصيد_احتيالي"],
        "scenes": [
            _scene("Suspicious Message", "A smartphone showing a generic unknown message", "smartphone suspicious message notification"),
            _scene("Check Sender", "A close-up of a person inspecting sender details", "checking email sender details phone"),
            _scene("Inspect Link", "A laptop browser address bar being examined", "browser address bar security check"),
            _scene("Official Website", "A user manually typing a known website address", "typing website address browser"),
            _scene("Stay Alert", "A calm user securing a phone and laptop", "person securing phone laptop cybersecurity"),
        ],
    },
    {
        "script_id": "services-automation-02",
        "category": "services_ad",
        "topic": "أتمتة الأعمال المتكررة",
        "narration": (
            "إِذَا كَانَ فَرِيقُكَ يُكَرِّرُ الْمَهَمَّةَ نَفْسَهَا كُلَّ يَوْمٍ، فَقَدْ تَكُونُ مُرَشَّحَةً لِلْأَتْمَتَةِ. "
            "اِبْدَأْ بِفَهْمِ خُطُوَاتِ الْعَمَلِ، وَحَدِّدْ مَوَاضِعَ التَّأْخِيرِ وَالْإِدْخَالِ الْيَدَوِيِّ، "
            "ثُمَّ صَمِّمْ تَدَفُّقًا يَرْبِطُ الْأَدَوَاتِ بِوُضُوحٍ. "
            "الْأَتْمَتَةُ الْجَيِّدَةُ تُوَفِّرُ الْوَقْتَ وَتُبْقِي الْقَرَارَ لِلْإِنْسَانِ."
        ),
        "caption": "حَوِّلِ الْخُطُوَاتِ الْمُتَكَرِّرَةَ إِلَى تَدَفُّقِ عَمَلٍ أَوْضَحَ وَأَسْهَلَ. #أَتْمَتَة #تَطْوِير_أَعْمَال",
        "hashtags": ["أتمتة", "تطوير_أعمال", "حلول_رقمية"],
        "scenes": [
            _scene("Repeated Tasks", "A professional handling repetitive office paperwork", "office repetitive paperwork task"),
            _scene("Map The Process", "A workflow diagram on a whiteboard", "business workflow diagram whiteboard"),
            _scene("Connect Tools", "Different business apps represented on a computer screen", "business software integrations dashboard"),
            _scene("Automated Flow", "A visual automation workflow running on a monitor", "workflow automation software screen"),
            _scene("Human Oversight", "A team member reviewing an automated task summary", "professional reviewing automation report"),
        ],
    },
    {
        "script_id": "services-web-experience-03",
        "category": "services_ad",
        "topic": "تجربة المستخدم في المواقع",
        "narration": (
            "الْمَوْقِعُ الْجَيِّدُ لَا يَكْتَفِي بِمَظْهَرٍ جَمِيلٍ؛ بَلْ يُسَاعِدُ الزَّائِرَ عَلَى فَهْمِ الْخِدْمَةِ وَاتِّخَاذِ الْخُطْوَةِ التَّالِيَةِ. "
            "اِجْعَلِ الْمَعْلُومَاتِ وَاضِحَةً، وَالْقَوَائِمَ بَسِيطَةً، وَالْأَزْرَارَ مَفْهُومَةً. "
            "اِخْتَبِرِ التَّجْرِبَةَ عَلَى الْهَاتِفِ وَالْحَاسُوبِ. "
            "كُلُّ تَفْصِيلٍ وَاضِحٍ يُقَرِّبُ الْمُسْتَخْدِمَ مِنْ هَدَفِهِ."
        ),
        "caption": "صَمِّمْ مَوْقِعًا يَقُودُ الزَّائِرَ بِوُضُوحٍ مِنَ الْمَعْلُومَةِ إِلَى الْخُطْوَةِ التَّالِيَةِ. #تَجْرِبَة_مُسْتَخْدِم #تَصْمِيم_مَوَاقِع",
        "hashtags": ["تجربة_مستخدم", "تصميم_مواقع", "تطوير_ويب"],
        "scenes": [
            _scene("First Impression", "A visitor opening a business website on a laptop", "business website laptop first impression"),
            _scene("Clear Navigation", "A clean website navigation menu on screen", "clean website navigation menu"),
            _scene("Mobile Layout", "A responsive website displayed on a smartphone", "responsive website smartphone mockup"),
            _scene("Usability Test", "A person testing a website on a tablet", "website usability testing tablet"),
            _scene("Clear Action", "A simple call to action button on a website", "website clear call to action button"),
        ],
    },
    {
        "script_id": "ai-prompts-02",
        "category": "ai_tools",
        "topic": "كتابة تعليمات واضحة للذكاء الاصطناعي",
        "narration": (
            "لِتَحْصُلَ عَلَى نَتِيجَةٍ أَفْضَلَ مِنَ الذَّكَاءِ الِاصْطِنَاعِيِّ، لَا تَكْتَفِ بِطَلَبٍ عَامٍّ. "
            "حَدِّدِ الْمَهَمَّةَ، وَاذْكُرِ السِّيَاقَ، وَاشْرَحِ الْجُمْهُورَ، وَصِفْ شَكْلَ الْإِجَابَةِ الَّتِي تَحْتَاجُهَا. "
            "إِذَا كَانَتِ النَّتِيجَةُ غَيْرَ وَاضِحَةٍ، حَسِّنِ التَّعْلِيمَاتِ. "
            "الطَّلَبُ الْوَاضِحُ يُسَاعِدُ عَلَى عَمَلٍ أَكْثَرَ فَائِدَةً."
        ),
        "caption": "مَهَمَّةٌ وَسِيَاقٌ وَجُمْهُورٌ وَنَتِيجَةٌ مَطْلُوبَةٌ؛ هَذِهِ أُسُسُ التَّعْلِيمَةِ الْوَاضِحَةِ. #مَهَارَات_ذَكَاء_اصْطِنَاعِي",
        "hashtags": ["مهارات_ذكاء_اصطناعي", "إنتاجية", "تعلم"],
        "scenes": [
            _scene("Vague Prompt", "A person looking at a blank prompt field", "blank prompt input computer"),
            _scene("Add Context", "A notebook with task context and audience notes", "notebook task context planning"),
            _scene("Define Output", "A structured document outline on a laptop", "structured document outline laptop"),
            _scene("Refine Instructions", "A person editing a prompt on screen", "editing AI prompt computer screen"),
            _scene("Useful Result", "A professional reviewing a clear organized result", "organized digital work result review"),
        ],
    },
    {
        "script_id": "ai-verification-03",
        "category": "ai_tools",
        "topic": "التحقق من مخرجات الذكاء الاصطناعي",
        "narration": (
            "قَدْ تُقَدِّمُ أَدَوَاتُ الذَّكَاءِ الِاصْطِنَاعِيِّ إِجَابَةً مُقْنِعَةً، وَلَكِنَّ الْإِقْنَاعَ لَا يَعْنِي الصِّحَّةَ. "
            "رَاجِعِ الْأَسْمَاءَ وَالتَّوَارِيخَ وَالْأَرْقَامَ، وَاطْلُبِ الْمَصَادِرَ عِنْدَ الْحَاجَةِ، "
            "وَقَارِنِ الْمَعْلُومَاتِ بِمَرَاجِعَ مَوْثُوقَةٍ. "
            "اِجْعَلِ الْمُرَاجَعَةَ جُزْءًا مِنَ الْعَمَلِ، لَا خُطْوَةً اِخْتِيَارِيَّةً."
        ),
        "caption": "لَا تَعْتَمِدْ عَلَى صِيَاغَةٍ مُقْنِعَةٍ وَحْدَهَا؛ تَحَقَّقْ مِنَ الْمَعْلُومَاتِ وَمَصَادِرِهَا. #تَحَقُّق #ذَكَاء_اصْطِنَاعِي",
        "hashtags": ["تحقق", "ذكاء_اصطناعي", "معلومات"],
        "scenes": [
            _scene("Confident Answer", "A person reading a generated answer on a screen", "person reading AI generated answer screen"),
            _scene("Check Details", "A close view of notes with dates and figures being checked", "checking dates figures research notes"),
            _scene("Find Sources", "A researcher reviewing reference books and documents", "researcher reference documents books"),
            _scene("Compare Evidence", "Two documents being compared side by side", "comparing information documents desk"),
            _scene("Responsible Use", "A professional approving a reviewed report", "professional reviewing final report"),
        ],
    },
)


def script_fingerprint(script: Mapping[str, Any]) -> str:
    source = f"{script.get('topic', '')}\n{script.get('narration', '')}"
    return hashlib.sha256(normalize_arabic_text(source).encode("utf-8")).hexdigest()


def _existing_texts(history: list[dict[str, Any]], drafts: list[dict[str, Any]]) -> list[str]:
    values: list[str] = []
    for row in history:
        for key in ("topic", "angle", "script_text", "ig_caption", "script_hash"):
            value = row.get(key)
            if isinstance(value, str) and value.strip():
                values.append(value)
    for draft in drafts:
        if isinstance(draft.get("title"), str):
            values.append(draft["title"])
        payload = draft.get("payload")
        if isinstance(payload, str):
            try:
                import json
                payload = json.loads(payload)
            except ValueError:
                payload = {}
        if isinstance(payload, Mapping):
            for key in ("master_text",):
                if isinstance(payload.get(key), str):
                    values.append(payload[key])
            variants = payload.get("variants")
            if isinstance(variants, Mapping):
                instagram = variants.get("instagram")
                if isinstance(instagram, Mapping) and isinstance(instagram.get("caption"), str):
                    values.append(instagram["caption"])
    return values


def select_offline_reel_scripts(
    history: list[dict[str, Any]],
    drafts: list[dict[str, Any]],
    *,
    count: int = 3,
) -> list[dict[str, Any]]:
    existing = [normalize_arabic_text(value) for value in _existing_texts(history, drafts)]
    existing_hashes = {value for value in existing if re.fullmatch(r"[a-f0-9]{64}", value)}
    selected: list[dict[str, Any]] = []
    for item in OFFLINE_SCRIPT_BANK:
        narration = str(item["narration"])
        topic = normalize_arabic_text(item["topic"])
        fingerprint = script_fingerprint(item)
        if fingerprint in existing_hashes:
            continue
        duplicate = False
        for value in existing:
            if not value:
                continue
            if topic == value or topic in value or value in topic:
                duplicate = True
                break
            topic_tokens = set(topic.split())
            existing_tokens = set(value.split())
            if len(topic_tokens) >= 3 and len(topic_tokens & existing_tokens) / len(topic_tokens) >= 0.85:
                duplicate = True
                break
            if normalize_arabic_text(narration) == value:
                duplicate = True
                break
        if duplicate:
            continue
        if not 0.55 <= tashkeel_ratio(narration) <= 2.0:
            continue
        if len(item.get("scenes") or []) != 5:
            continue
        selected.append(dict(item))
        if len(selected) >= max(1, min(int(count), 3)):
            break
    return selected


_SCENE_BLUEPRINTS = {
    "technical": [
        ("Spot The Risk", "A person checking a digital device setting", "digital device security settings"),
        ("Review Details", "A close view of a phone or computer settings screen", "smartphone computer privacy settings"),
        ("Take Action", "A user following a careful step on a device", "person using laptop practical technology"),
        ("Secure Routine", "A professional organizing protected digital files", "secure digital files organized workspace"),
        ("Stay Prepared", "A calm modern workspace with protected devices", "protected devices modern workspace"),
    ],
    "services_ad": [
        ("Business Need", "A small business owner reviewing a daily process", "small business owner office workflow"),
        ("Plan The Solution", "A team planning a clear digital service", "team planning digital service whiteboard"),
        ("Build The Experience", "A designer working on a digital product interface", "designer digital product interface"),
        ("Review Quality", "A professional testing a service on devices", "professional testing website mobile devices"),
        ("Ready To Grow", "A team reviewing a completed digital solution", "team reviewing digital business solution"),
    ],
    "ai_tools": [
        ("Define The Goal", "A person planning a task beside a computer", "person planning task computer workspace"),
        ("Guide The Tool", "A structured instruction outline on a screen", "structured AI instruction computer"),
        ("Review The Output", "A professional reviewing generated content", "professional reviewing digital content"),
        ("Check The Details", "A researcher comparing notes and references", "researcher checking documents references"),
        ("Human Direction", "A person making a considered final decision", "human decision professional workspace"),
    ],
}


def _build_extra_script(row: Mapping[str, Any]) -> dict[str, Any]:
    keywords = str(row["keywords"])
    blueprints = _SCENE_BLUEPRINTS[str(row["category"])]
    scenes = [
        _scene(
            heading,
            body,
            f"{keywords} {query}",
        )
        for heading, body, query in blueprints
    ]
    return {
        "script_id": row["script_id"],
        "category": row["category"],
        "topic": row["topic"],
        "narration": row["narration"],
        "caption": row["caption"],
        "hashtags": list(row["hashtags"]),
        "scenes": scenes,
    }


_EXTRA_SCRIPT_ROWS: tuple[dict[str, Any], ...] = (
    {
        "script_id": "technical-updates-04", "category": "technical",
        "topic": "تحديث الأنظمة والتطبيقات",
        "keywords": "software update operating system",
        "narration": "لَا تُؤَجِّلْ تَحْدِيثَاتِ النِّظَامِ وَالتَّطْبِيقَاتِ دُونَ سَبَبٍ. اِحْرِصْ عَلَى تَثْبِيتِهَا مِنَ الْمَصَادِرِ الرَّسْمِيَّةِ، وَرَاجِعِ الصَّلَاحِيَّاتِ بَعْدَ التَّحْدِيثِ، وَأَعِدْ تَشْغِيلَ الْجِهَازِ عِنْدَ الْحَاجَةِ. التَّحْدِيثُ الْمُنْتَظَمُ جُزْءٌ مِنْ عِنَايَتِكَ بِجِهَازِكَ وَبَيَانَاتِكَ.",
        "caption": "حَافِظْ عَلَى تَحْدِيثِ أَنْظِمَتِكَ مِنَ الْمَصَادِرِ الرَّسْمِيَّةِ، وَرَاجِعِ الصَّلَاحِيَّاتِ دَائِمًا.",
        "hashtags": ["تحديثات", "أمان_رقمي", "تقنية"],
    },
    {
        "script_id": "technical-permissions-05", "category": "technical",
        "topic": "مراجعة صلاحيات التطبيقات",
        "keywords": "mobile app permissions privacy",
        "narration": "لَيْسَ كُلُّ تَطْبِيقٍ بِحَاجَةٍ إِلَى الْوُصُولِ لِلْكَامِيرَا وَالْمِيكْرُوفُونِ وَالْمَوْقِعِ. اِفْتَحْ إِعْدَادَاتِ الْخُصُوصِيَّةِ، وَرَاجِعِ الصَّلَاحِيَّاتِ تَطْبِيقًا تَطْبِيقًا، وَأَوْقِفْ مَا لَا تَحْتَاجُ إِلَيْهِ. مَنْحُ الْوُصُولِ بِقَدْرِ الْحَاجَةِ خُطْوَةٌ بَسِيطَةٌ لِحِمَايَةِ خُصُوصِيَّتِكَ.",
        "caption": "اِمْنَحِ التَّطْبِيقَاتِ الصَّلَاحِيَّاتِ الَّتِي تَحْتَاجُهَا فَقَطْ، وَرَاجِعْهَا بِانْتِظَامٍ.",
        "hashtags": ["خصوصية", "صلاحيات_التطبيقات", "أمان"],
    },
    {
        "script_id": "technical-public-wifi-06", "category": "technical",
        "topic": "الاستخدام الآمن لشبكات الواي فاي العامة",
        "keywords": "public wifi safe internet",
        "narration": "عِنْدَ اِسْتِخْدَامِ شَبَكَةِ وَايْ فَاي عَامَّةٍ، تَجَنَّبْ إِدْخَالَ الْمَعْلُومَاتِ الْحَسَّاسَةِ إِذَا لَمْ تَكُنْ مُتَأَكِّدًا مِنْ أَمَانِ الِاتِّصَالِ. أَوْقِفِ الِاتِّصَالَ التِّلْقَائِيَّ بِالشَّبَكَاتِ الْمَجْهُولَةِ، وَاسْتَخْدِمْ بَدِيلًا مَوْثُوقًا عِنْدَ الْحَاجَةِ. اِنْتَبِهْ لِمَا تُرْسِلُهُ عَلَى الشَّبَكَةِ.",
        "caption": "اِتَّصِلْ بِالشَّبَكَاتِ الْعَامَّةِ بِحَذَرٍ، وَلَا تُدْخِلْ بَيَانَاتِكَ الْحَسَّاسَةَ دُونَ تَحَقُّقٍ.",
        "hashtags": ["واي_فاي", "أمان_رقمي", "خصوصية"],
    },
    {
        "script_id": "technical-file-organization-07", "category": "technical",
        "topic": "تنظيم الملفات الرقمية",
        "keywords": "digital file organization computer",
        "narration": "عِنْدَمَا تَتَرَاكَمُ الْمَلَفَّاتُ بِأَسْمَاءٍ غَيْرِ وَاضِحَةٍ، يَصْعُبُ الْعُثُورُ عَلَى مَا تَحْتَاجُ إِلَيْهِ. اِسْتَخْدِمْ مَجَلَّدَاتٍ مُنَظَّمَةً، وَاخْتَرْ أَسْمَاءً تَدُلُّ عَلَى الْمُحْتَوَى وَالتَّارِيخِ، وَاحْفَظْ النُّسَخَ النِّهَائِيَّةَ فِي مَكَانٍ مَعْرُوفٍ. التَّنْظِيمُ يُوَفِّرُ وَقْتَكَ وَيُسَهِّلُ عَمَلَكَ.",
        "caption": "اِجْعَلْ لِمَلَفَّاتِكَ نِظَامًا وَاضِحًا؛ فَالتَّرْتِيبُ يُسَهِّلُ الْعَمَلَ كُلَّ يَوْمٍ.",
        "hashtags": ["تنظيم_رقمي", "ملفات", "إنتاجية"],
    },
    {
        "script_id": "technical-device-choice-08", "category": "technical",
        "topic": "اختيار الجهاز المناسب لاحتياجاتك",
        "keywords": "laptop tablet device selection",
        "narration": "قَبْلَ شِرَاءِ جِهَازٍ جَدِيدٍ، اِسْأَلْ نَفْسَكَ: مَا الْمَهَامُّ الَّتِي سَأُؤَدِّيهَا عَلَيْهِ؟ حَدِّدْ أَوْلَوِيَّاتِكَ مِنَ الْأَدَاءِ وَحَجْمِ الشَّاشَةِ وَعُمْرِ الْبَطَّارِيَّةِ وَالدَّعْمِ الْفَنِّيِّ. لَا تَدْفَعْ مُقَابِلَ مِيزَاتٍ لَنْ تَسْتَخْدِمَهَا. اِخْتَرْ مَا يُنَاسِبُ عَمَلَكَ فِعْلًا.",
        "caption": "اِخْتَرْ جِهَازَكَ وَفْقَ اِحْتِيَاجَاتِكَ الْفِعْلِيَّةِ، لَا وَفْقَ الْمَوَاصَفَاتِ وَحْدَهَا.",
        "hashtags": ["أجهزة", "تقنية", "اختيار_ذكي"],
    },
    {
        "script_id": "technical-data-privacy-09", "category": "technical",
        "topic": "تقليل مشاركة البيانات الشخصية",
        "keywords": "personal data privacy computer",
        "narration": "قَبْلَ مُشَارَكَةِ أَيِّ بَيَانٍ شَخْصِيٍّ، تَوَقَّفْ وَاسْأَلْ: هَلْ هَذِهِ الْمَعْلُومَةُ ضَرُورِيَّةٌ لِلْخِدْمَةِ؟ تَجَنَّبْ نَشْرَ التَّفَاصِيلِ الَّتِي لَا تَلْزَمُ، وَرَاجِعْ إِعْدَادَاتِ الْخُصُوصِيَّةِ، وَاخْتَرْ مَنْ يَسْتَطِيعُ رُؤْيَةَ مُحْتَوَاكَ. حِمَايَةُ الْبَيَانَاتِ تَبْدَأُ بِقَرَارٍ وَاعٍ.",
        "caption": "شَارِكْ مِنَ الْبَيَانَاتِ مَا تَحْتَاجُهُ الْخِدْمَةُ فَقَطْ، وَاحْمِ خُصُوصِيَّتَكَ.",
        "hashtags": ["بيانات_شخصية", "خصوصية", "أمان_رقمي"],
    },
    {
        "script_id": "services-brand-04", "category": "services_ad",
        "topic": "بناء هوية بصرية متناسقة",
        "keywords": "brand identity visual design",
        "narration": "الْهُوِيَّةُ الْبَصَرِيَّةُ لَيْسَتْ شِعَارًا فَقَطْ؛ إِنَّهَا لُغَةٌ مُتَنَاسِقَةٌ تَظْهَرُ فِي الْأَلْوَانِ وَالْخُطُوطِ وَالصُّوَرِ وَطَرِيقَةِ الْعَرْضِ. حَدِّدْ شَخْصِيَّةَ مَشْرُوعِكَ، وَاخْتَرْ عَنَاصِرَ تُعَبِّرُ عَنْهُ، وَحَافِظْ عَلَى اِسْتِخْدَامِهَا بِاتِّسَاقٍ. هَكَذَا يَسْهُلُ تَعَرُّفُ الْجُمْهُورِ عَلَى عَلامَتِكَ.",
        "caption": "اِبْنِ هُوِيَّةً بَصَرِيَّةً مُتَنَاسِقَةً تَعْكِسُ شَخْصِيَّةَ مَشْرُوعِكَ فِي كُلِّ تَفْصِيلٍ.",
        "hashtags": ["هوية_بصرية", "تصميم", "علامة_تجارية"],
    },
    {
        "script_id": "services-landing-page-05", "category": "services_ad",
        "topic": "تصميم صفحة هبوط واضحة",
        "keywords": "landing page web design",
        "narration": "صَفْحَةُ الْهُبُوطِ الْفَعَّالَةُ تُجِيبُ عَنْ أَسْئِلَةِ الزَّائِرِ بِسُرْعَةٍ: مَا الْخِدْمَةُ؟ وَلِمَنْ تُقَدَّمُ؟ وَمَا الْخُطْوَةُ التَّالِيَةُ؟ اِكْتُبْ عُنْوَانًا وَاضِحًا، وَاعْرِضِ الْفَوَائِدَ بِبَسَاطَةٍ، وَاجْعَلْ زِرَّ الْإِجْرَاءِ بَارِزًا. ثُمَّ اِخْتَبِرِ الصَّفْحَةَ عَلَى الْهَاتِفِ.",
        "caption": "اِجْعَلْ صَفْحَةَ الْهُبُوطِ وَاضِحَةَ الْهَدَفِ، وَسَهْلَةَ الِاسْتِخْدَامِ عَلَى كُلِّ شَاشَةٍ.",
        "hashtags": ["صفحة_هبوط", "تسويق_رقمي", "تصميم_ويب"],
    },
    {
        "script_id": "services-customer-followup-06", "category": "services_ad",
        "topic": "تنظيم متابعة العملاء",
        "keywords": "customer relationship management business",
        "narration": "لَا تَتْرُكْ رَسَائِلَ الْعُمَلَاءِ وَطَلَبَاتِهِمْ مُتَفَرِّقَةً بَيْنَ الْهَاتِفِ وَالْبَرِيدِ وَالْمُلَاحَظَاتِ. اِجْمَعِ الْمُتَابَعَاتِ فِي سِجِلٍّ وَاضِحٍ، وَحَدِّدْ مَسْؤُولِيَّةَ الرَّدِّ، وَسَجِّلِ الْخُطْوَةَ التَّالِيَةَ لِكُلِّ طَلَبٍ. التَّنْظِيمُ يُسَاعِدُ فَرِيقَكَ عَلَى تَقْدِيمِ تَجْرِبَةٍ أَفْضَلَ.",
        "caption": "نَظِّمْ تَوَاصُلَكَ مَعَ الْعُمَلَاءِ، وَاجْعَلْ كُلَّ طَلَبٍ مَعْرُوفَ الْحَالَةِ وَالْخُطْوَةِ التَّالِيَةِ.",
        "hashtags": ["إدارة_عملاء", "خدمة_العملاء", "أعمال"],
    },
    {
        "script_id": "services-booking-07", "category": "services_ad",
        "topic": "تسهيل الحجوزات إلكترونياً",
        "keywords": "online appointment booking service",
        "narration": "عِنْدَمَا يَحْتَاجُ الْعَمِيلُ إِلَى اِتِّصَالَاتٍ طَوِيلَةٍ لِحَجْزِ مَوْعِدٍ، قَدْ تَكُونُ الْخُطُوَاتُ أَكْثَرَ مِنَ اللَّازِمِ. وَفِّرْ نَمُوذَجَ حَجْزٍ وَاضِحًا، وَأَظْهِرِ الْأَوْقَاتَ الْمُتَاحَةَ، وَأَرْسِلْ تَأْكِيدًا بِالتَّفَاصِيلِ. التَّجْرِبَةُ السَّهْلَةُ تَبْدَأُ مِنْ أَوَّلِ خُطْوَةٍ.",
        "caption": "بَسِّطْ حَجْزَ الْمَوَاعِيدِ بِخُطُوَاتٍ وَاضِحَةٍ وَتَأْكِيدٍ سَهْلِ الْوُصُولِ.",
        "hashtags": ["حجوزات_إلكترونية", "خدمات_رقمية", "تجربة_عميل"],
    },
    {
        "script_id": "services-dashboard-08", "category": "services_ad",
        "topic": "لوحة بيانات تساعد على القرار",
        "keywords": "business analytics dashboard",
        "narration": "لَا تَجْعَلْ تَقَارِيرَ مَشْرُوعِكَ مُجَرَّدَ أَرْقَامٍ مُتَنَاثِرَةٍ. اِخْتَرِ الْمُؤَشِّرَاتِ الَّتِي تَرْتَبِطُ بِأَهْدَافِكَ، وَاعْرِضْهَا فِي لَوْحَةٍ سَهْلَةِ الْقِرَاءَةِ، وَحَدِّثِ الْبَيَانَاتِ بِمَصْدَرٍ مَعْرُوفٍ. اللَّوْحَةُ الْجَيِّدَةُ تُسَاعِدُكَ عَلَى فَهْمِ الْوَضْعِ وَاخْتِيَارِ الْخُطْوَةِ التَّالِيَةِ.",
        "caption": "اِخْتَرْ مُؤَشِّرَاتٍ وَاضِحَةً، وَحَوِّلِ الْبَيَانَاتِ إِلَى فَهْمٍ وَقَرَارٍ.",
        "hashtags": ["لوحات_بيانات", "تحليل_أعمال", "إدارة"],
    },
    {
        "script_id": "services-integrations-09", "category": "services_ad",
        "topic": "ربط الأدوات والأنظمة",
        "keywords": "business software integration workflow",
        "narration": "إِذَا كَانَ فَرِيقُكَ يَنْقُلُ الْمَعْلُومَاتِ يَدَوِيًّا بَيْنَ أَنْظِمَةٍ مُتَعَدِّدَةٍ، فَابْحَثْ عَنْ فُرْصَةٍ لِلرَّبْطِ بَيْنَهَا. اِفْهَمْ مَصَادِرَ الْبَيَانَاتِ، وَحَدِّدْ مَا يَجِبُ مُشَارَكَتُهُ، وَاخْتَبِرِ التَّدَفُّقَ قَبْلَ تَعْمِيمِهِ. التَّكَامُلُ الْمُنَظَّمُ يُقَلِّلُ الْإِدْخَالَ الْمُتَكَرِّرَ وَيُوَضِّحُ الْعَمَلَ.",
        "caption": "اِرْبِطْ أَدَوَاتِكَ بِخُطَّةٍ وَاضِحَةٍ، وَقَلِّلْ نَقْلَ الْمَعْلُومَاتِ يَدَوِيًّا.",
        "hashtags": ["تكامل_الأنظمة", "أتمتة", "حلول_رقمية"],
    },
    {
        "script_id": "ai-doc-summary-04", "category": "ai_tools",
        "topic": "تلخيص المستندات بمساعدة الذكاء الاصطناعي",
        "keywords": "document summarization laptop office",
        "narration": "عِنْدَ طَلَبِ تَلْخِيصِ مُسْتَنَدٍ، حَدِّدْ أَوَّلًا مَا تُرِيدُ اسْتِخْرَاجَهُ: الْأَفْكَارَ الرَّئِيسِيَّةَ، أَمِ الْقَرَارَاتِ، أَمِ الْمَهَامَّ؟ اطْلُبْ تَرْتِيبَ النَّتِيجَةِ فِي نِقَاطٍ، وَحَافِظْ عَلَى السِّيَاقِ الْمُهِمِّ، ثُمَّ قَارِنِ الْمُلَخَّصَ بِالنَّصِّ الْأَصْلِيِّ. الْمُرَاجَعَةُ تَبْقَى ضَرُورِيَّةً.",
        "caption": "حَدِّدْ هَدَفَ التَّلْخِيصِ، وَرَاجِعِ النَّتِيجَةَ مَعَ الْمُسْتَنَدِ الْأَصْلِيِّ.",
        "hashtags": ["تلخيص", "ذكاء_اصطناعي", "إنتاجية"],
    },
    {
        "script_id": "ai-planning-05", "category": "ai_tools",
        "topic": "التخطيط بمساعدة الذكاء الاصطناعي",
        "keywords": "project planning digital assistant",
        "narration": "اِسْتَخْدِمِ الذَّكَاءَ الِاصْطِنَاعِيَّ لِتَرْتِيبِ الْأَفْكَارِ وَتَقْسِيمِ الْمَشْرُوعِ إِلَى خُطُوَاتٍ، لَا لِيَتَّخِذَ الْقَرَارَ عَنْكَ. زَوِّدْهُ بِالْهَدَفِ وَالْمُدَّةِ وَالْمَوَارِدِ الْمُتَاحَةِ، وَاطْلُبْ خُطَّةً أَوَّلِيَّةً، ثُمَّ رَاجِعْهَا وَعَدِّلْهَا وَفْقَ الْوَاقِعِ. أَنْتَ مَنْ يُحَدِّدُ الْأَوْلَوِيَّاتِ.",
        "caption": "دَعِ الْأَدَاةَ تُسَاعِدُكَ فِي التَّرْتِيبِ، وَاحْتَفِظْ أَنْتَ بِالْقَرَارِ وَتَحْدِيدِ الْأَوْلَوِيَّاتِ.",
        "hashtags": ["تخطيط", "ذكاء_اصطناعي", "إدارة_مشاريع"],
    },
    {
        "script_id": "ai-data-06", "category": "ai_tools",
        "topic": "تحليل البيانات بمسؤولية",
        "keywords": "data analysis spreadsheet computer",
        "narration": "قَبْلَ إِرْسَالِ بَيَانَاتِكَ إِلَى أَيِّ أَدَاةٍ ذَكِيَّةٍ، تَأَكَّدْ مِنْ أَنَّكَ لَا تُشَارِكُ مَعْلُومَاتٍ شَخْصِيَّةً أَوْ سِرِّيَّةً دُونَ تَصْرِيحٍ. أَزِلِ الْمُعَرِّفَاتِ غَيْرَ الضَّرُورِيَّةِ، وَافْحَصِ الْمُدْخَلَاتِ، وَرَاجِعِ الْحِسَابَاتِ وَالنَّتَائِجَ. الْفَائِدَةُ تَحْتَاجُ إِلَى حِمَايَةِ الْبَيَانَاتِ.",
        "caption": "اِحْمِ بَيَانَاتِكَ قَبْلَ تَحْلِيلِهَا، وَرَاجِعِ الْمُدْخَلَاتِ وَالنَّتَائِجَ.",
        "hashtags": ["تحليل_بيانات", "خصوصية", "ذكاء_اصطناعي"],
    },
    {
        "script_id": "ai-image-07", "category": "ai_tools",
        "topic": "كتابة وصف واضح لتوليد الصور",
        "keywords": "AI image generation creative workspace",
        "narration": "عِنْدَ طَلَبِ صُورَةٍ مِنْ أَدَاةٍ ذَكِيَّةٍ، صِفِ الْمَوْضُوعَ وَالْمَكَانَ وَالْإِضَاءَةَ وَزَاوِيَةَ الْمَشْهَدِ وَنِسْبَةَ الْأَبْعَادِ. اِذْكُرِ الْعَنَاصِرَ الَّتِي تُرِيدُ ظُهُورَهَا، وَمَا يَجِبُ تَجَنُّبُهُ، ثُمَّ رَاجِعِ النَّتِيجَةَ وَحَقَّ اسْتِخْدَامِ الْمَوَادِّ الْمُدْخَلَةِ.",
        "caption": "وَصْفٌ دَقِيقٌ يَشْمَلُ الْمَوْضُوعَ وَالْإِضَاءَةَ وَالتَّرْكِيبَ يُسَاعِدُ عَلَى نَتِيجَةٍ أَوْضَحَ.",
        "hashtags": ["توليد_صور", "ذكاء_اصطناعي", "تصميم"],
    },
    {
        "script_id": "ai-privacy-08", "category": "ai_tools",
        "topic": "حماية الخصوصية عند استخدام أدوات الذكاء الاصطناعي",
        "keywords": "AI privacy secure computer",
        "narration": "لَا تَضَعْ كَلِمَاتِ الْمُرُورِ أَوْ مَلَفَّاتِ الْعُمَلِ السِّرِّيَّةَ فِي مُحَادَثَةٍ مَعَ أَدَاةٍ ذَكِيَّةٍ. اِسْتَخْدِمْ بَيَانَاتٍ مَجْهُولَةً عِنْدَ التَّجْرِبَةِ، وَرَاجِعْ سِيَاسَةَ الْخِدْمَةِ وَإِعْدَادَاتِ الْحِفْظِ، وَاتَّبِعْ قَوَاعِدَ مَؤَسَّسَتِكَ. الْإِبْدَاعُ وَالْإِنْتَاجِيَّةُ لَا يَتَطَلَّبَانِ كَشْفَ الْأَسْرَارِ.",
        "caption": "اِسْتَخْدِمِ الْأَدَوَاتِ الذَّكِيَّةَ بِوَعْيٍ، وَلَا تُدْخِلْ أَسْرَارَكَ أَوْ بَيَانَاتِكَ الْحَسَّاسَةَ.",
        "hashtags": ["خصوصية", "ذكاء_اصطناعي", "أمان_رقمي"],
    },
    {
        "script_id": "ai-content-plan-09", "category": "ai_tools",
        "topic": "بناء خطة محتوى بمساعدة الذكاء الاصطناعي",
        "keywords": "content planning social media calendar",
        "narration": "لَا تَطْلُبْ مِنَ الذَّكَاءِ الِاصْطِنَاعِيِّ أَفْكَارًا عَشْوَائِيَّةً فَقَطْ. حَدِّدْ جُمْهُورَكَ وَهَدَفَكَ وَالْمِنَصَّةَ وَنَوْعَ الْمُحْتَوَى، ثُمَّ اطْلُبْ تَقْوِيمًا أَوَّلِيًّا يُوَزِّعُ الْمَوَاضِيعَ بِتَوَازُنٍ. رَاجِعِ الْأَفْكَارَ وَاخْتَرْ مَا يُنَاسِبُ هُوِيَّتَكَ وَجُمْهُورَكَ فِي الْوَاقِعِ.",
        "caption": "حَدِّدِ الْجُمْهُورَ وَالْهَدَفَ قَبْلَ بِنَاءِ خُطَّةِ الْمُحْتَوَى، وَرَاجِعِ الْأَفْكَارَ بِنَفْسِكَ.",
        "hashtags": ["خطة_محتوى", "تسويق_رقمي", "ذكاء_اصطناعي"],
    },
)


OFFLINE_SCRIPT_BANK = OFFLINE_SCRIPT_BANK + tuple(
    _build_extra_script(row) for row in _EXTRA_SCRIPT_ROWS
)
