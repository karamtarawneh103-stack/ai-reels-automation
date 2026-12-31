"""Modern Standard Arabic (MSA / الفصحى) directive and anti-dialect guard.

Enforces clear, natural Modern Standard Arabic as the default for Arabic content,
video scripts, and voiceover narration while rejecting unintended drift into
Egyptian colloquial dialect unless Egyptian dialect is explicitly selected.
"""
from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Iterable

_ARABIC_DIACRITICS_RE = re.compile(r"[\u064B-\u065F\u0670\u0640]")
_ARABIC_LETTER_RE = re.compile(r"[\u0621-\u064A]")
_ARABIC_WORD_RE = re.compile(r"[\u0621-\u064A]+")

_RULES_PATH = (
    Path(__file__).resolve().parents[2]
    / "control_api"
    / "static"
    / "data"
    / "arabic_msa_rules.json"
)


def _load_shared_rules() -> dict[str, list[str]]:
    with _RULES_PATH.open("r", encoding="utf-8") as handle:
        data = json.load(handle)
    return {
        "strict_egyptian_markers": list(data["strict_egyptian_markers"]),
        "msa_exact_exclusions": list(data["msa_exact_exclusions"]),
        "allowed_egyptian_dialect_keys": list(data["allowed_egyptian_dialect_keys"]),
    }


_SHARED_RULES = _load_shared_rules()

# High-confidence Egyptian colloquial markers loaded from the single canonical
# rule file shared with the frontend studio guard.
STRICT_EGYPTIAN_MARKERS: frozenset[str] = frozenset(_SHARED_RULES["strict_egyptian_markers"])
EGYPTIAN_DIALECT_MARKERS: tuple[str, ...] = tuple(_SHARED_RULES["strict_egyptian_markers"])

# Valid MSA surface forms that would otherwise collide with a normalized marker
# (e.g. "آية" / "أية" normalizing to "ايه").
MSA_EXACT_EXCLUSIONS: frozenset[str] = frozenset(_SHARED_RULES["msa_exact_exclusions"])

ALLOWED_EGYPTIAN_DIALECT_KEYS: frozenset[str] = frozenset(
    _SHARED_RULES["allowed_egyptian_dialect_keys"]
)

MSA_PROMPT_DIRECTIVE: str = (
    "اللغة الإلزامية: اكتب باللغة العربية الفصحى الواضحة والسليمة افتراضياً. "
    "يُمنع منعاً باتاً استخدام اللهجة المصرية (مثل: عايز، عشان، كده، دلوقتي، إيه، ليه، مش، بتاع، أوي، مفيش، إزاي) "
    "أو أي لهجة عامية محلية إلا إذا طلب المستخدم لهجة محددة صراحةً. "
    "استخدم تشكيلاً متوازناً ومناسباً فقط على الكلمات والعبارات التي قد يلتبس معناها أو نطقها في التسجيل الصوتي، "
    "وتجنّب التشكيل المبالغ فيه الذي يثقل النص. "
    "صُغ الجمل بسلاسة ووضوح لتناسب القراءة والتعليق الصوتي مع الحفاظ التام على المعنى الدقيق دون تحريف."
)


class ArabicLanguageQualityError(ValueError):
    """Raised when generated Arabic content violates MSA or dialect rules."""

    def __init__(self, error_code: str, details: Iterable[str] = ()) -> None:
        self.error_code = error_code
        self.markers = tuple(details)
        detail_suffix = f": {', '.join(self.markers)}" if self.markers else ""
        super().__init__(f"{error_code}{detail_suffix}")


def _normalize_token(token: str) -> str:
    clean = _ARABIC_DIACRITICS_RE.sub("", str(token or ""))
    clean = clean.replace("أ", "ا").replace("إ", "ا").replace("آ", "ا")
    clean = clean.replace("ى", "ي").replace("ة", "ه")
    return clean


def _normalize_dialect_name(dialect: str | None) -> str:
    raw = str(dialect or "").strip().lower()
    if not raw:
        return ""
    raw = _normalize_token(raw)
    raw = re.sub(r"\s+", " ", raw).strip()
    return raw


def is_egyptian_dialect_allowed(explicit_dialect: str | None = None) -> bool:
    """Return True ONLY when the explicitly selected dialect is Egyptian.

    Selecting another dialect (e.g. Jordanian, Levantine, Gulf) must NOT disable
    Egyptian dialect detection.
    """
    norm = _normalize_dialect_name(explicit_dialect)
    if not norm:
        return False
    return norm in ALLOWED_EGYPTIAN_DIALECT_KEYS


def arabic_diacritics_ratio(text: str) -> float:
    """Return ratio of Arabic diacritic marks to Arabic base letters."""
    raw = str(text or "")
    letters = len(_ARABIC_LETTER_RE.findall(raw))
    if letters == 0:
        return 0.0
    marks = len(_ARABIC_DIACRITICS_RE.findall(raw))
    return marks / letters


def detect_egyptian_dialect_markers(text: str) -> list[str]:
    """Return ordered unique strict Egyptian dialect words found in `text`."""
    raw = str(text or "")
    found: list[str] = []
    seen: set[str] = set()
    # Strip diacritics first so a diacritic inside a word does not split the regex match.
    plain = _ARABIC_DIACRITICS_RE.sub("", raw)
    for match in _ARABIC_WORD_RE.finditer(plain):
        word = match.group(0)
        if word in MSA_EXACT_EXCLUSIONS:
            continue
        norm = _normalize_token(word)
        if norm in STRICT_EGYPTIAN_MARKERS and norm not in seen:
            seen.add(norm)
            found.append(word)
    return found


def build_arabic_language_instruction(explicit_dialect: str | None = None) -> str:
    """Return prompt instructions enforcing MSA by default or an explicit dialect."""
    dialect = str(explicit_dialect or "").strip()
    if dialect:
        return (
            f"اللغة المطلوبة بناءً على اختيار المستخدم الصريح: {dialect}. "
            "حافظ على سلاسة النص ومناسبته للقراءة والتعليق الصوتي دون تحريف المعنى، "
            "ولا تنتقل إلى اللهجة المصرية إلا إذا كانت هي اللهجة المختارة صراحةً."
        )
    return MSA_PROMPT_DIRECTIVE


def validate_arabic_msa_output(
    text: str,
    *,
    allow_dialect: str | None = None,
    check_excessive_tashkeel: bool = False,
    max_diacritics_ratio: float = 0.55,
    error_code: str = "arabic_egyptian_dialect_detected",
) -> dict[str, object]:
    """Validate that Arabic text adheres to MSA and does not drift to Egyptian dialect.

    Egyptian dialect markers are permitted ONLY when `allow_dialect` explicitly
    selects Egyptian dialect (`is_egyptian_dialect_allowed(allow_dialect)`).
    """
    dialect = str(allow_dialect or "").strip()
    markers = detect_egyptian_dialect_markers(text)
    ratio = round(arabic_diacritics_ratio(text), 3)

    if markers and not is_egyptian_dialect_allowed(dialect):
        raise ArabicLanguageQualityError(error_code, markers)

    if check_excessive_tashkeel and ratio > max_diacritics_ratio:
        raise ArabicLanguageQualityError(
            "arabic_tashkeel_excessive",
            (f"ratio={ratio}",),
        )

    return {
        "ok": True,
        "dialect_allowed": dialect or None,
        "egyptian_allowed": is_egyptian_dialect_allowed(dialect),
        "egyptian_markers": markers,
        "diacritics_ratio": ratio,
    }
