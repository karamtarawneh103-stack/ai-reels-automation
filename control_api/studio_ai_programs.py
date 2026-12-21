"""Pure domain logic for HT STUDIO AI Automation Programs, Topic Queue, and Execution Logs.

Safety invariants:
- New programs ALWAYS default to execution_mode="dry_run", approval_mode="manual", require_approval=True.
- require_approval=True ALWAYS takes precedence over approval_mode (including "auto").
- When approval is required, approval_status MUST be explicitly "approved" (revoked, rejected,
  expired, pending, missing, or unknown statuses are always denied).
- Both payload_fingerprint and recorded_approval_fingerprint are stripped, checked non-empty,
  and compared using constant-time hmac.compare_digest.
- Topics and execution attempts are deduplicated via deterministic SHA-256 fingerprints / idempotency keys.
- No Threads platform is allowed.
"""
from __future__ import annotations

import hashlib
import hmac
import re
from dataclasses import dataclass, field
from typing import Any, Iterable, Mapping

ALLOWED_PLATFORMS: frozenset[str] = frozenset({"facebook", "instagram", "youtube"})
ALLOWED_EXECUTION_MODES: frozenset[str] = frozenset({"dry_run", "live"})
ALLOWED_APPROVAL_MODES: frozenset[str] = frozenset({"manual", "auto"})
ALLOWED_CONTENT_SOURCES: frozenset[str] = frozenset({"fixed", "user_topics", "custom_prompt"})
ALLOWED_TOPIC_STATUSES: frozenset[str] = frozenset({"new", "used", "postponed"})
DENIED_APPROVAL_STATUS_CODES: Mapping[str, tuple[str, str]] = {
    "revoked": ("approval_revoked", "تم إلغاء الموافقة السابقة؛ أعد الموافقة قبل النشر."),
    "rejected": ("approval_rejected", "تم رفض هذا المنشور ولا يمكن نشره."),
    "expired": ("approval_expired", "انتهت صلاحية الموافقة؛ أعد الموافقة قبل النشر."),
}
ALLOWED_LOG_STATUSES: frozenset[str] = frozenset(
    {
        "draft",
        "ai_generated",
        "preflight",
        "pending_approval",
        "scheduled",
        "published",
        "failed",
        "skipped",
    }
)
MAX_SCHEDULE_SLOTS = 5
_HHMM_RE = re.compile(r"^([01]\d|2[0-3]):([0-5]\d)$")
_WHITESPACE_RE = re.compile(r"\s+")


class AIProgramValidationError(ValueError):
    """Raised when an AI automation program, topic, or authorization check fails."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


@dataclass(frozen=True)
class AuthorizationDecision:
    allowed: bool
    reason_code: str
    message: str


def normalize_text_for_fingerprint(text: str) -> str:
    cleaned = _WHITESPACE_RE.sub(" ", (text or "").strip().lower())
    return cleaned


def compute_topic_fingerprint(title: str, main_topic: str = "") -> str:
    norm_title = normalize_text_for_fingerprint(title)
    norm_main = normalize_text_for_fingerprint(main_topic)
    if not norm_title:
        raise AIProgramValidationError("invalid_topic_title", "عنوان الموضوع مطلوب.")
    digest = hashlib.sha256(f"{norm_title}|{norm_main}".encode("utf-8")).hexdigest()
    return digest


def evaluate_publish_authorization(
    *,
    execution_mode: str,
    require_approval: bool,
    approval_mode: str,
    recorded_approval_fingerprint: str | None,
    payload_fingerprint: str | None,
    approval_status: str | None = None,
) -> AuthorizationDecision:
    """Enforce that require_approval overrides approval_mode, requires explicit 'approved'
    status, and matches non-empty stripped fingerprints via constant-time comparison.
    """
    mode = (execution_mode or "dry_run").strip().lower()
    appr_mode = (approval_mode or "manual").strip().lower()

    if mode not in ALLOWED_EXECUTION_MODES:
        return AuthorizationDecision(False, "invalid_execution_mode", "وضع التنفيذ غير صالح.")
    if appr_mode not in ALLOWED_APPROVAL_MODES:
        return AuthorizationDecision(False, "invalid_approval_mode", "نمط الموافقة غير صالح.")

    # Fail-closed invariant: dry_run never publishes externally.
    if mode != "live":
        return AuthorizationDecision(False, "dry_run_only", "البرنامج في وضع المحاكاة DRY_RUN ولا ينشر خارجياً.")

    # Hard invariant: require_approval=True ALWAYS overrides approval_mode="auto".
    must_verify_approval = bool(require_approval) or appr_mode == "manual"
    if must_verify_approval:
        norm_status = str(approval_status or "").strip().lower()
        if norm_status in DENIED_APPROVAL_STATUS_CODES:
            code, msg = DENIED_APPROVAL_STATUS_CODES[norm_status]
            return AuthorizationDecision(False, code, msg)
        if norm_status != "approved":
            return AuthorizationDecision(
                False,
                "approval_not_approved",
                "النشر الحي يتطلب حالة موافقة صريحة (approved).",
            )

        clean_payload_fp = str(payload_fingerprint or "").strip()
        clean_recorded_fp = str(recorded_approval_fingerprint or "").strip()
        if not clean_payload_fp or not clean_recorded_fp:
            return AuthorizationDecision(
                False,
                "approval_required",
                "النشر الحي يتطلب موافقة مسجلة ومرتبطة ببصمة المنشور.",
            )
        if not hmac.compare_digest(
            clean_recorded_fp.encode("utf-8"),
            clean_payload_fp.encode("utf-8"),
        ):
            return AuthorizationDecision(
                False,
                "approval_fingerprint_mismatch",
                "بصمة الموافقة لا تطابق محتوى المنشور الحالي؛ أعد الموافقة قبل النشر.",
            )

    return AuthorizationDecision(True, "authorized", "النشر مصرح به بموافقة مطابقة.")


def normalize_schedule_slots(slots: Iterable[Any]) -> list[dict[str, Any]]:
    seen: set[str] = set()
    normalized: list[dict[str, Any]] = []
    for raw in slots:
        value = raw.get("local_time") if isinstance(raw, Mapping) else raw
        text = str(value or "").strip()
        if len(text) == 4 and text[1:2] == ":":
            text = f"0{text}"
        elif len(text) >= 5 and text[2:3] == ":":
            text = text[:5]
        if not _HHMM_RE.fullmatch(text):
            raise AIProgramValidationError(
                "schedule_time_invalid",
                "صيغة الوقت غير صالحة. استخدم HH:MM مثل 08:23.",
            )
        if text in seen:
            continue
        seen.add(text)
        weekdays = list(raw.get("weekdays", [0, 1, 2, 3, 4, 5, 6])) if isinstance(raw, Mapping) else [0, 1, 2, 3, 4, 5, 6]
        normalized.append({"local_time": text, "weekdays": weekdays})
    if len(normalized) > MAX_SCHEDULE_SLOTS:
        raise AIProgramValidationError(
            "too_many_schedule_slots",
            f"الحد الأقصى هو {MAX_SCHEDULE_SLOTS} أوقات لكل برنامج.",
        )
    return normalized


@dataclass
class AIProgramInput:
    name: str
    content_source: str = "fixed"
    target_platforms: list[str] = field(default_factory=lambda: ["facebook"])
    execution_mode: str = "dry_run"
    approval_mode: str = "manual"
    require_approval: bool = True
    schedule_slots: list[Any] = field(default_factory=list)
    posts_per_day: int = 1
    timezone: str = "Asia/Amman"
    domain_focus: str = ""
    target_audience: str = ""
    tone: str = ""
    writing_style: str = ""
    custom_prompt: str = ""
    allowed_topics: list[str] = field(default_factory=list)
    forbidden_topics: list[str] = field(default_factory=list)
    required_hashtags: list[str] = field(default_factory=list)
    cta_guidelines: str = ""
    enabled: bool = False


def build_new_program_record(owner_user_id: str, payload: AIProgramInput) -> dict[str, Any]:
    """Validate and construct a new DB row with safe defaults enforced."""
    owner_id = (owner_user_id or "").strip()
    if not owner_id:
        raise AIProgramValidationError("owner_required", "معرّف المالك مطلوب.")
    name = (payload.name or "").strip()
    if len(name) < 2 or len(name) > 120:
        raise AIProgramValidationError("invalid_program_name", "اسم البرنامج يجب أن يكون بين 2 و120 حرفاً.")
    if payload.content_source not in ALLOWED_CONTENT_SOURCES:
        raise AIProgramValidationError("invalid_content_source", "مصدر المحتوى غير مدعوم.")

    platforms = [str(p).strip().lower() for p in payload.target_platforms if str(p).strip()]
    if not platforms or any(p not in ALLOWED_PLATFORMS for p in platforms):
        raise AIProgramValidationError(
            "invalid_platform",
            "المنصات المدعومة فقط: facebook, instagram, youtube.",
        )

    # New programs ALWAYS start dry_run + manual + require_approval=True
    slots = normalize_schedule_slots(payload.schedule_slots)
    posts_per_day = int(payload.posts_per_day)
    if posts_per_day < 1 or posts_per_day > MAX_SCHEDULE_SLOTS:
        raise AIProgramValidationError("invalid_posts_per_day", "عدد المنشورات اليومي يجب أن يكون بين 1 و5.")

    return {
        "owner_user_id": owner_id,
        "name": name,
        "enabled": False,
        "execution_mode": "dry_run",
        "approval_mode": "manual",
        "require_approval": True,
        "content_source": payload.content_source,
        "target_platforms": sorted(set(platforms)),
        "timezone": (payload.timezone or "Asia/Amman").strip() or "Asia/Amman",
        "schedule_slots": slots,
        "posts_per_day": posts_per_day,
        "domain_focus": (payload.domain_focus or "").strip(),
        "target_audience": (payload.target_audience or "").strip(),
        "tone": (payload.tone or "").strip(),
        "writing_style": (payload.writing_style or "").strip(),
        "custom_prompt": (payload.custom_prompt or "").strip(),
        "allowed_topics": [t.strip() for t in payload.allowed_topics if t and t.strip()],
        "forbidden_topics": [t.strip() for t in payload.forbidden_topics if t and t.strip()],
        "required_hashtags": [h.strip() for h in payload.required_hashtags if h and h.strip()],
        "cta_guidelines": (payload.cta_guidelines or "").strip(),
    }


def select_next_topic(topics: Iterable[Mapping[str, Any]], published_fingerprints: set[str]) -> Mapping[str, Any] | None:
    """Return the highest-priority 'new' topic whose fingerprint has not been published yet."""
    candidates = [
        t for t in topics
        if str(t.get("status") or "").lower() == "new"
        and str(t.get("topic_fingerprint") or "") not in published_fingerprints
    ]
    if not candidates:
        return None
    candidates.sort(key=lambda t: (int(t.get("priority") or 100), str(t.get("created_at") or "")))
    return candidates[0]


def can_record_execution(existing_idempotency_keys: set[str], idempotency_key: str) -> bool:
    key = (idempotency_key or "").strip()
    if len(key) < 8:
        raise AIProgramValidationError("invalid_idempotency_key", "مفتاح منع التكرار غير صالح.")
    return key not in existing_idempotency_keys
