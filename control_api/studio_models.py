from __future__ import annotations

from datetime import datetime
from enum import Enum
from typing import Literal, Optional
import uuid

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator


class StudioPlatform(str, Enum):
    YOUTUBE = "youtube"
    FACEBOOK = "facebook"
    INSTAGRAM = "instagram"


class WorkflowState(str, Enum):
    DRAFT = "draft"
    PREFLIGHT_CHECKED = "preflight_checked"
    READY_FOR_APPROVAL = "ready_for_approval"
    APPROVED_SCHEDULED = "approved_scheduled"
    DRY_RUN_COMPLETED = "dry_run_completed"
    BLOCKED_NEEDS_PERMISSION = "blocked_needs_permission"
    FAILED = "failed"


class MediaType(str, Enum):
    NONE = "none"
    IMAGE = "image"
    VIDEO = "video"
    CAROUSEL = "carousel"


class MediaSpec(BaseModel):
    model_config = ConfigDict(extra="forbid")

    media_type: MediaType = MediaType.NONE
    mime_type: Optional[str] = Field(default=None, max_length=128)
    size_mb: Optional[float] = Field(default=None, ge=0)
    duration_sec: Optional[float] = Field(default=None, gt=0)
    aspect_ratio: Optional[float] = Field(default=None, gt=0)
    has_public_url: bool = False
    asset_id: Optional[uuid.UUID] = None
    item_count: Optional[int] = Field(default=None, ge=1, le=100)


class YouTubeVariant(BaseModel):
    model_config = ConfigDict(extra="forbid")

    title: Optional[str] = Field(default=None, max_length=500)
    description: Optional[str] = Field(default=None, max_length=20_000)
    tags: list[str] = Field(default_factory=list, max_length=100)
    privacy_status: Literal["private", "unlisted", "public"] = "private"
    is_short: bool = False
    has_thumbnail: bool = False

    @field_validator("title", "description")
    @classmethod
    def trim_text(cls, value: Optional[str]) -> Optional[str]:
        return value.strip() if value is not None else None

    @field_validator("tags")
    @classmethod
    def trim_tags(cls, values: list[str]) -> list[str]:
        return [value.strip() for value in values if value.strip()]


class FacebookVariant(BaseModel):
    model_config = ConfigDict(extra="forbid")

    message: Optional[str] = Field(default=None, max_length=20_000)
    post_type: Literal["text", "photo", "video", "reel"] = "text"
    link_url: Optional[str] = Field(default=None, max_length=2_048)
    first_comment: Optional[str] = Field(default=None, max_length=20_000)
    facebook_page_id: Optional[str] = Field(default=None, max_length=128)

    @field_validator("message", "first_comment", "facebook_page_id")
    @classmethod
    def trim_text(cls, value: Optional[str]) -> Optional[str]:
        cleaned = value.strip() if value is not None else None
        return cleaned or None

    @field_validator("link_url")
    @classmethod
    def require_safe_link_url(cls, value: Optional[str]) -> Optional[str]:
        if value is None or not value.strip():
            return None
        from urllib.parse import urlsplit
        parsed = urlsplit(value.strip())
        if parsed.scheme != "https" or not parsed.netloc or parsed.username or parsed.password:
            raise ValueError("link_url must be an absolute HTTPS URL without embedded credentials")
        return value.strip()


class InstagramVariant(BaseModel):
    model_config = ConfigDict(extra="forbid")

    caption: Optional[str] = Field(default=None, max_length=20_000)
    post_type: Literal["feed", "reel", "carousel"] = "feed"
    hashtags: list[str] = Field(default_factory=list, max_length=60)
    has_cover: bool = False
    instagram_account_id: Optional[str] = Field(default=None, max_length=128)

    @field_validator("caption", "instagram_account_id")
    @classmethod
    def trim_caption(cls, value: Optional[str]) -> Optional[str]:
        cleaned = value.strip() if value is not None else None
        return cleaned or None

    @field_validator("hashtags")
    @classmethod
    def normalize_hashtags(cls, values: list[str]) -> list[str]:
        normalized = [value.strip().lstrip("#") for value in values if value.strip().lstrip("#")]
        if len(set(normalized)) != len(normalized):
            raise ValueError("hashtags must be unique")
        return normalized


class StudioPostPayload(BaseModel):
    model_config = ConfigDict(extra="forbid")

    master_text: str = Field(default="", max_length=20_000)
    target_platforms: list[StudioPlatform] = Field(min_length=1, max_length=3)
    scheduled_for: Optional[datetime] = None
    media: MediaSpec = Field(default_factory=MediaSpec)
    variants: dict[str, YouTubeVariant | FacebookVariant | InstagramVariant] = Field(
        default_factory=dict
    )

    @field_validator("master_text")
    @classmethod
    def trim_master_text(cls, value: str) -> str:
        return value.strip()

    @model_validator(mode="after")
    def validate_targets_and_variants(self) -> "StudioPostPayload":
        if len(set(self.target_platforms)) != len(self.target_platforms):
            raise ValueError("target_platforms must not contain duplicates")
        invalid_keys = set(self.variants) - {platform.value for platform in self.target_platforms}
        if invalid_keys:
            raise ValueError("variants may only contain selected target platforms")
        if self.scheduled_for is not None and (
            self.scheduled_for.tzinfo is None or self.scheduled_for.utcoffset() is None
        ):
            raise ValueError("scheduled_for must include a timezone offset")
        return self


class CheckSeverity(str, Enum):
    ERROR = "error"
    WARNING = "warning"
    INFO = "info"


class PreflightStatus(str, Enum):
    READY_FOR_DRY_RUN = "ready_for_dry_run"
    BLOCKED_NEEDS_PERMISSION = "blocked_needs_permission"
    BLOCKED_VALIDATION_ERROR = "blocked_validation_error"
    BLOCKED_DISCONNECTED = "blocked_disconnected"
    BLOCKED_REAUTHORIZATION_REQUIRED = "blocked_reauthorization_required"


class PreflightCheck(BaseModel):
    code: str
    severity: CheckSeverity
    field: Optional[str] = None
    message: str


class PlatformPreflightResult(BaseModel):
    platform: StudioPlatform
    status: PreflightStatus
    connection_status: str
    simulation_ready: bool = False
    missing_permissions: list[str] = Field(default_factory=list)
    checks: list[PreflightCheck] = Field(default_factory=list)
    normalized_preview: dict[str, object] = Field(default_factory=dict)


class PreflightReport(BaseModel):
    overall_status: str
    simulation_status: Literal["ready", "blocked"] = "blocked"
    idempotency_key: str
    persistence_mode: Literal["browser_local_only", "supabase"] = "browser_local_only"
    payload_fingerprint: Optional[str] = None
    publishing_mode: Literal["dry_run_only"] = "dry_run_only"
    results: list[PlatformPreflightResult]

class SimulationStep(BaseModel):
    code: str
    description: str
    status: Literal["simulated"] = "simulated"
    external_call: Literal[False] = False


class PlatformSimulationResult(BaseModel):
    platform: StudioPlatform
    status: Literal["simulated", "blocked"]
    summary: str
    missing_permissions: list[str] = Field(default_factory=list)
    blocking_checks: list[str] = Field(default_factory=list)
    steps: list[SimulationStep] = Field(default_factory=list)


class StudioDryRunReport(BaseModel):
    simulation_id: str
    idempotency_key: str
    overall_status: Literal["completed", "blocked"]
    simulation_only: Literal[True] = True
    live_publish_ready: bool = False
    missing_permissions: list[str] = Field(default_factory=list)
    external_side_effects: Literal[False] = False
    publish_attempted: Literal[False] = False
    external_network_requests: Literal[0] = 0
    database_writes: Literal[0] = 0
    retry_safe: Literal[True] = True
    persistence_mode: Literal["none"] = "none"
    generated_at: datetime
    preflight: PreflightReport
    results: list[PlatformSimulationResult] = Field(default_factory=list)

class StudioDraftUpsert(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str = Field(min_length=1, max_length=128)
    title: Optional[str] = Field(default=None, max_length=200)
    asset_url: Optional[str] = Field(default=None, max_length=2048)
    payload: StudioPostPayload

    @field_validator("id")
    @classmethod
    def validate_id(cls, value: str) -> str:
        value = value.strip()
        if not value:
            raise ValueError("Draft id is required.")
        return value

    @field_validator("asset_url")
    @classmethod
    def validate_asset_url(cls, value: Optional[str]) -> Optional[str]:
        if value is None or not value.strip():
            return None
        from urllib.parse import urlsplit
        parsed = urlsplit(value.strip())
        if parsed.scheme.lower() != "https" or not parsed.hostname or parsed.username or parsed.password:
            raise ValueError("Media URL must be a valid HTTPS URL.")
        return value.strip()


class StudioApprovalDecision(BaseModel):
    model_config = ConfigDict(extra="forbid")

    decision: Literal["approved", "rejected"]
    decision_note: Optional[str] = Field(default=None, max_length=500)


class StudioScheduleSlot(BaseModel):
    model_config = ConfigDict(extra="forbid")

    local_time: str = Field(pattern=r"^(?:[01]\d|2[0-3]):[0-5]\d$")
    weekdays: list[int] = Field(min_length=1, max_length=7)

    @field_validator("weekdays")
    @classmethod
    def validate_weekdays(cls, value: list[int]) -> list[int]:
        if any(type(day) is not int or day < 0 or day > 6 for day in value):
            raise ValueError("Weekdays must use Monday=0 through Sunday=6.")
        if len(set(value)) != len(value):
            raise ValueError("Weekdays must be unique.")
        return sorted(value)


class StudioAutomationScheduleUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    enabled: bool = False
    execution_mode: Literal["dry_run", "live"] = "dry_run"
    approval_mode: Literal["manual", "auto"] = "manual"
    require_approval: bool = True
    timezone: Literal["Asia/Amman"] = "Asia/Amman"
    schedule_slots: list[StudioScheduleSlot] = Field(default_factory=list, max_length=32)

    @model_validator(mode="after")
    def validate_enabled_slots(self) -> "StudioAutomationScheduleUpdate":
        if self.enabled and not self.schedule_slots:
            raise ValueError("At least one schedule slot is required when scheduling is enabled.")
        merged: dict[str, set[int]] = {}
        for slot in self.schedule_slots:
            merged.setdefault(slot.local_time, set()).update(slot.weekdays)
        if len(merged) > 5:
            raise ValueError("A schedule can contain at most five unique times.")
        self.schedule_slots = [
            StudioScheduleSlot(local_time=local_time, weekdays=sorted(weekdays))
            for local_time, weekdays in sorted(merged.items())
        ]
        return self
