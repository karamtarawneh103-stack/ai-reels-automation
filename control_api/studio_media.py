"""Owner-scoped media upload validation for HT STUDIO.

Files are uploaded directly to a private Supabase Storage bucket using short-lived
signed upload URLs. This module never accepts remote URLs or trusts MIME headers
without checking the stored object's leading bytes.
"""
from __future__ import annotations

from pathlib import PurePosixPath
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

MAX_MEDIA_BYTES = 50 * 1024 * 1024
ALLOWED_MEDIA_TYPES = {
    "image/jpeg": ("image", {".jpg", ".jpeg"}),
    "image/png": ("image", {".png"}),
    "video/mp4": ("video", {".mp4"}),
    "video/quicktime": ("video", {".mov"}),
}


class StudioMediaUploadRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    filename: str = Field(min_length=1, max_length=240)
    media_type: Literal["image", "video"]
    mime_type: Literal["image/jpeg", "image/png", "video/mp4", "video/quicktime"]
    size_bytes: int = Field(gt=0, le=MAX_MEDIA_BYTES)

    @model_validator(mode="after")
    def validate_media_descriptor(self) -> "StudioMediaUploadRequest":
        # Treat the supplied filename as a label only; never use it as a storage path.
        filename = self.filename.replace("\\", "/").split("/")[-1].strip()
        suffix = PurePosixPath(filename).suffix.lower()
        expected_type, allowed_extensions = ALLOWED_MEDIA_TYPES[self.mime_type]
        if self.media_type != expected_type or suffix not in allowed_extensions:
            raise ValueError("امتداد الملف ونوعه لا يتطابقان مع صيغة وسائط مسموحة.")
        if not filename or filename in {".", ".."}:
            raise ValueError("اسم الملف غير صالح.")
        self.filename = filename
        return self


def has_valid_media_signature(mime_type: str, header: bytes) -> bool:
    """Validate file magic bytes; do not trust the browser's Content-Type."""
    if mime_type == "image/jpeg":
        return header.startswith(b"\xff\xd8\xff")
    if mime_type == "image/png":
        return header.startswith(b"\x89PNG\r\n\x1a\n")
    if mime_type in {"video/mp4", "video/quicktime"}:
        return len(header) >= 12 and header[4:8] == b"ftyp"
    return False


def _normalized_storage_path(value: object) -> str:
    return str(value).replace("\\", "/").lstrip("/")


def classify_storage_remove_result(result: object, expected_path: str | None = None) -> str:
    """Classify storage3 remove() JSON; reject structured errors and mismatched paths."""
    if isinstance(result, list):
        if not result:
            # storage3 returns response.json(); deleting an absent object is an
            # empty successful response and is safe to retry idempotently.
            return "not_found_idempotent"
        for item in result:
            if not isinstance(item, dict) or any(
                key in item for key in ("error", "status", "statusCode")
            ):
                return "error"
            returned_path = item.get("name", item.get("path", item.get("Key")))
            if expected_path and returned_path is not None:
                if _normalized_storage_path(returned_path) != _normalized_storage_path(expected_path):
                    return "error"
        return "removed"
    if isinstance(result, dict):
        status_value = result.get("status", result.get("status_code", result.get("statusCode")))
        try:
            status_code = int(str(status_value).strip()) if status_value is not None else None
        except (TypeError, ValueError):
            status_code = None
        code = str(result.get("code", "")).strip().lower()
        message = str(result.get("message", "")).strip().lower()
        if status_code == 404 or code in {"not_found", "object_not_found"} or message in {
            "object not found", "no such key", "not_found"
        }:
            return "not_found_idempotent"
        if result.get("error") or (status_code is not None and status_code >= 400):
            return "error"
    return "error"


def is_storage_remove_not_found_exception(exc: BaseException) -> bool:
    """Treat only explicit storage 404/not-found exceptions as idempotent."""
    status_value = getattr(
        exc, "status", getattr(exc, "status_code", getattr(exc, "statusCode", None))
    )
    try:
        if status_value is not None and str(status_value).strip() == "404":
            return True
    except (TypeError, ValueError):
        pass
    code = str(getattr(exc, "code", "")).strip().lower()
    message = str(getattr(exc, "message", str(exc))).strip().lower()
    return (
        code in {"not_found", "object_not_found"}
        or message in {"object not found", "no such key", "not_found"}
    )


__all__ = [
    "MAX_MEDIA_BYTES",
    "ALLOWED_MEDIA_TYPES",
    "StudioMediaUploadRequest",
    "has_valid_media_signature",
    "classify_storage_remove_result",
    "is_storage_remove_not_found_exception",
]

