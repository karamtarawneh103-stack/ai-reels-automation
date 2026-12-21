from __future__ import annotations
import logging
from typing import Any, Callable
from uuid import UUID
from fastapi import APIRouter, Depends, HTTPException, Query, Response, status
from supabase import Client
from .studio_ai_program_models import AIProgramCreateRequest, AIProgramTopicCreateRequest, AIProgramTopicUpdateRequest, AIProgramUpdateRequest
from .studio_ai_programs import AIProgramInput, AIProgramValidationError, build_new_program_record, compute_topic_fingerprint

logger = logging.getLogger(__name__)
PROGRAM_FIELDS = ("id","name","description","enabled","execution_mode","approval_mode","require_approval","content_source","target_platforms","timezone","schedule_slots","posts_per_day","domain_focus","target_audience","tone","writing_style","custom_prompt","allowed_topics","forbidden_topics","required_hashtags","cta_guidelines","platform_rules","last_run_at","last_success_at","next_run_at","last_error_code","success_count","failure_count","created_at","updated_at")
TOPIC_FIELDS = ("id","program_id","title","main_topic","notes","priority","status","used_at","created_at","updated_at")
LOG_FIELDS = ("id","topic_id","status","execution_mode","approval_verified","summary","error_code","started_at","finished_at")

def _rows(result: Any) -> list[dict[str, Any]]:
    data = getattr(result, "data", None) or []
    if isinstance(data, dict):
        return [data]
    return [dict(row) for row in data if isinstance(row, dict)]

def _public(row: dict[str, Any], fields: tuple[str, ...]) -> dict[str, Any]:
    return {key: row.get(key) for key in fields if key in row}

def _program_query(supabase: Client, owner_id: str, program_id: UUID) -> dict[str, Any]:
    result = supabase.table("studio_ai_programs").select("*").eq("id", str(program_id)).eq("owner_user_id", owner_id).limit(1).execute()
    found = _rows(result)
    if not found:
        raise HTTPException(status_code=404, detail="برنامج النشر غير موجود.")
    return found[0]

def _domain_input(payload: dict[str, Any]) -> AIProgramInput:
    values = dict(payload)
    values["schedule_slots"] = [item.model_dump(mode="json") if hasattr(item, "model_dump") else item for item in (values.get("schedule_slots") or [])]
    allowed = set(AIProgramInput.__dataclass_fields__)
    return AIProgramInput(**{key: value for key, value in values.items() if key in allowed})

def _validation(exc: AIProgramValidationError) -> None:
    raise HTTPException(status_code=422, detail={"code": exc.code, "message": exc.message}) from exc

def _db_error(exc: Exception, operation: str) -> HTTPException:
    code = str(getattr(exc, "code", "") or "")
    message = str(exc).lower()
    if code == "23505" or "duplicate key" in message or "unique constraint" in message:
        return HTTPException(status_code=409, detail="هذا العنصر موجود مسبقاً.")
    logger.error("Studio AI program %s failed: %s", operation, type(exc).__name__)
    return HTTPException(status_code=503, detail="تعذر إكمال العملية حالياً.")

def build_studio_ai_program_router(authenticated_context: Callable[..., tuple[Any, Client]]) -> APIRouter:
    router = APIRouter(prefix="/api/v1/studio/ai-programs", tags=["studio-ai-programs"])

    @router.get("")
    async def list_programs(response: Response, context: tuple[Any, Client] = Depends(authenticated_context)):
        user, supabase = context
        owner_id = str(user.id)
        response.headers["Cache-Control"] = "private, no-store"
        try:
            result = supabase.table("studio_ai_programs").select("*").eq("owner_user_id", owner_id).order("created_at", desc=True).limit(100).execute()
            items = [_public(row, PROGRAM_FIELDS) for row in _rows(result)]
            return {"items": items, "count": len(items), "persistence_mode": "supabase", "execution_mode": "dry_run", "approval_mode": "manual", "require_approval": True}
        except Exception as exc:
            raise _db_error(exc, "list") from exc

    @router.post("", status_code=status.HTTP_201_CREATED)
    async def create_program(payload: AIProgramCreateRequest, response: Response, context: tuple[Any, Client] = Depends(authenticated_context)):
        user, supabase = context
        response.headers["Cache-Control"] = "private, no-store"
        try:
            record = build_new_program_record(str(user.id), _domain_input(payload.model_dump()))
            record["description"] = payload.description.strip()
            created = _rows(supabase.table("studio_ai_programs").insert(record).select("*").execute())
            if not created:
                raise HTTPException(status_code=503, detail="تعذر حفظ البرنامج.")
            return {"item": _public(created[0], PROGRAM_FIELDS), "persistence_mode": "supabase"}
        except AIProgramValidationError as exc:
            _validation(exc)
        except HTTPException:
            raise
        except Exception as exc:
            raise _db_error(exc, "create") from exc

    @router.get("/{program_id}")
    async def get_program(program_id: UUID, response: Response, context: tuple[Any, Client] = Depends(authenticated_context)):
        user, supabase = context
        response.headers["Cache-Control"] = "private, no-store"
        try:
            return {"item": _public(_program_query(supabase, str(user.id), program_id), PROGRAM_FIELDS)}
        except HTTPException:
            raise
        except Exception as exc:
            raise _db_error(exc, "get") from exc

    @router.patch("/{program_id}")
    async def update_program(program_id: UUID, payload: AIProgramUpdateRequest, response: Response, context: tuple[Any, Client] = Depends(authenticated_context)):
        user, supabase = context
        owner_id = str(user.id)
        response.headers["Cache-Control"] = "private, no-store"
        changes = payload.model_dump(exclude_unset=True, exclude_none=True)
        if not changes:
            raise HTTPException(status_code=422, detail="لم يتم إرسال أي إعدادات للتحديث.")
        try:
            current = _program_query(supabase, owner_id, program_id)
            merged = {key: current.get(key) for key in AIProgramInput.__dataclass_fields__}
            merged.update(changes)
            record = build_new_program_record(owner_id, _domain_input(merged))
            record["description"] = changes.get("description", current.get("description", ""))
            record["platform_rules"] = current.get("platform_rules") or {}
            rows = _rows(supabase.table("studio_ai_programs").update(record).eq("id", str(program_id)).eq("owner_user_id", owner_id).select("*").execute())
            if not rows:
                raise HTTPException(status_code=404, detail="برنامج النشر غير موجود.")
            return {"item": _public(rows[0], PROGRAM_FIELDS)}
        except AIProgramValidationError as exc:
            _validation(exc)
        except HTTPException:
            raise
        except Exception as exc:
            raise _db_error(exc, "update") from exc

    @router.get("/{program_id}/topics")
    async def list_topics(program_id: UUID, response: Response, context: tuple[Any, Client] = Depends(authenticated_context)):
        user, supabase = context
        owner_id = str(user.id)
        response.headers["Cache-Control"] = "private, no-store"
        try:
            _program_query(supabase, owner_id, program_id)
            rows = _rows(supabase.table("studio_topic_queue").select("*").eq("owner_user_id", owner_id).eq("program_id", str(program_id)).order("priority", desc=False).order("created_at", desc=False).limit(500).execute())
            items = [_public(row, TOPIC_FIELDS) for row in rows]
            return {"items": items, "count": len(items)}
        except HTTPException:
            raise
        except Exception as exc:
            raise _db_error(exc, "list_topics") from exc

    @router.post("/{program_id}/topics", status_code=status.HTTP_201_CREATED)
    async def add_topic(program_id: UUID, payload: AIProgramTopicCreateRequest, response: Response, context: tuple[Any, Client] = Depends(authenticated_context)):
        user, supabase = context
        owner_id = str(user.id)
        response.headers["Cache-Control"] = "private, no-store"
        try:
            _program_query(supabase, owner_id, program_id)
            record = {"owner_user_id": owner_id, "program_id": str(program_id), "title": payload.title.strip(), "main_topic": payload.main_topic.strip(), "notes": payload.notes.strip(), "topic_fingerprint": compute_topic_fingerprint(payload.title, payload.main_topic), "priority": payload.priority, "status": "new"}
            rows = _rows(supabase.table("studio_topic_queue").insert(record).select("*").execute())
            if not rows:
                raise HTTPException(status_code=503, detail="تعذر حفظ الموضوع.")
            return {"item": _public(rows[0], TOPIC_FIELDS)}
        except AIProgramValidationError as exc:
            _validation(exc)
        except HTTPException:
            raise
        except Exception as exc:
            raise _db_error(exc, "add_topic") from exc

    @router.patch("/{program_id}/topics/{topic_id}")
    async def update_topic(program_id: UUID, topic_id: UUID, payload: AIProgramTopicUpdateRequest, response: Response, context: tuple[Any, Client] = Depends(authenticated_context)):
        user, supabase = context
        owner_id = str(user.id)
        response.headers["Cache-Control"] = "private, no-store"
        changes = payload.model_dump(exclude_unset=True, exclude_none=True)
        if not changes:
            raise HTTPException(status_code=422, detail="لم يتم إرسال أي بيانات للتحديث.")
        try:
            _program_query(supabase, owner_id, program_id)
            existing = _rows(supabase.table("studio_topic_queue").select("*").eq("id", str(topic_id)).eq("program_id", str(program_id)).eq("owner_user_id", owner_id).limit(1).execute())
            if not existing:
                raise HTTPException(status_code=404, detail="الموضوع غير موجود.")
            current = existing[0]
            if "title" in changes or "main_topic" in changes:
                changes["topic_fingerprint"] = compute_topic_fingerprint(str(changes.get("title", current.get("title") or "")), str(changes.get("main_topic", current.get("main_topic") or "")))
            rows = _rows(supabase.table("studio_topic_queue").update(changes).eq("id", str(topic_id)).eq("program_id", str(program_id)).eq("owner_user_id", owner_id).select("*").execute())
            if not rows:
                raise HTTPException(status_code=404, detail="الموضوع غير موجود.")
            return {"item": _public(rows[0], TOPIC_FIELDS)}
        except AIProgramValidationError as exc:
            _validation(exc)
        except HTTPException:
            raise
        except Exception as exc:
            raise _db_error(exc, "update_topic") from exc

    @router.get("/{program_id}/logs")
    async def list_logs(program_id: UUID, response: Response, limit: int = Query(default=100, ge=1, le=200), context: tuple[Any, Client] = Depends(authenticated_context)):
        user, supabase = context
        owner_id = str(user.id)
        response.headers["Cache-Control"] = "private, no-store"
        try:
            _program_query(supabase, owner_id, program_id)
            rows = _rows(supabase.table("studio_program_execution_logs").select("id,topic_id,status,execution_mode,approval_verified,summary,error_code,started_at,finished_at").eq("owner_user_id", owner_id).eq("program_id", str(program_id)).order("started_at", desc=True).limit(limit).execute())
            items = [_public(row, LOG_FIELDS) for row in rows]
            return {"items": items, "count": len(items)}
        except HTTPException:
            raise
        except Exception as exc:
            raise _db_error(exc, "list_logs") from exc

    return router
