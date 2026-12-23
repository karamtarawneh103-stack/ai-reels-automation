from __future__ import annotations
from typing import Literal
from pydantic import BaseModel, ConfigDict, Field, field_validator

class ProgramScheduleSlotInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    local_time: str = Field(min_length=4, max_length=5)
    weekdays: list[int] = Field(default_factory=lambda: list(range(7)), min_length=1, max_length=7)
    @field_validator("weekdays")
    @classmethod
    def validate_weekdays(cls, value: list[int]) -> list[int]:
        if any(day < 0 or day > 6 for day in value) or len(set(value)) != len(value):
            raise ValueError("weekdays must be unique integers from 0 to 6")
        return value

class AIProgramCreateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str = Field(min_length=2, max_length=120)
    description: str = Field(default="", max_length=2000)
    content_source: Literal["fixed", "user_topics", "custom_prompt"] = "fixed"
    target_platforms: list[Literal["facebook", "instagram", "youtube"]] = Field(default_factory=lambda: ["facebook"], min_length=1, max_length=3)
    execution_mode: Literal["dry_run", "live"] = "dry_run"
    approval_mode: Literal["manual", "auto"] = "manual"
    require_approval: bool = True
    enabled: bool = False
    schedule_slots: list[ProgramScheduleSlotInput] = Field(default_factory=list, max_length=5)
    posts_per_day: int = Field(default=1, ge=1, le=5)
    timezone: str = Field(default="Asia/Amman", min_length=1, max_length=64)
    domain_focus: str = Field(default="", max_length=500)
    target_audience: str = Field(default="", max_length=500)
    tone: str = Field(default="", max_length=120)
    writing_style: str = Field(default="", max_length=500)
    custom_prompt: str = Field(default="", max_length=5000)
    allowed_topics: list[str] = Field(default_factory=list, max_length=100)
    forbidden_topics: list[str] = Field(default_factory=list, max_length=100)
    required_hashtags: list[str] = Field(default_factory=list, max_length=30)
    cta_guidelines: str = Field(default="", max_length=2000)

class AIProgramUpdateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str | None = Field(default=None, min_length=2, max_length=120)
    description: str | None = Field(default=None, max_length=2000)
    content_source: Literal["fixed", "user_topics", "custom_prompt"] | None = None
    target_platforms: list[Literal["facebook", "instagram", "youtube"]] | None = Field(default=None, min_length=1, max_length=3)
    schedule_slots: list[ProgramScheduleSlotInput] | None = Field(default=None, max_length=5)
    posts_per_day: int | None = Field(default=None, ge=1, le=5)
    timezone: str | None = Field(default=None, min_length=1, max_length=64)
    domain_focus: str | None = Field(default=None, max_length=500)
    target_audience: str | None = Field(default=None, max_length=500)
    tone: str | None = Field(default=None, max_length=120)
    writing_style: str | None = Field(default=None, max_length=500)
    custom_prompt: str | None = Field(default=None, max_length=5000)
    allowed_topics: list[str] | None = Field(default=None, max_length=100)
    forbidden_topics: list[str] | None = Field(default=None, max_length=100)
    required_hashtags: list[str] | None = Field(default=None, max_length=30)
    cta_guidelines: str | None = Field(default=None, max_length=2000)

class AIProgramTopicCreateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    title: str = Field(min_length=2, max_length=240)
    main_topic: str = Field(default="", max_length=500)
    notes: str = Field(default="", max_length=2000)
    priority: int = Field(default=100, ge=1, le=1000)

class AIProgramTopicUpdateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    title: str | None = Field(default=None, min_length=2, max_length=240)
    main_topic: str | None = Field(default=None, max_length=500)
    notes: str | None = Field(default=None, max_length=2000)
    priority: int | None = Field(default=None, ge=1, le=1000)
    status: Literal["new", "used", "postponed"] | None = None
