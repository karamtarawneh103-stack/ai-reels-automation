"""Isolated, deterministic simulation adapters. No network or persistence access."""
from __future__ import annotations

import hashlib
import json
from datetime import datetime, timezone
from typing import Protocol

from .preflight import evaluate_studio_preflight
from .studio_models import (
    FacebookVariant,
    InstagramVariant,
    PlatformPreflightResult,
    PlatformSimulationResult,
    SimulationStep,
    StudioDryRunReport,
    StudioPlatform,
    StudioPostPayload,
    YouTubeVariant,
)


class SimulationAdapter(Protocol):
    platform: StudioPlatform

    def simulate(self, payload: StudioPostPayload) -> PlatformSimulationResult: ...


class YouTubeSimulationAdapter:
    platform = StudioPlatform.YOUTUBE

    def simulate(self, payload: StudioPostPayload) -> PlatformSimulationResult:
        variant = payload.variants.get("youtube")
        if not isinstance(variant, YouTubeVariant):
            raise ValueError("A validated YouTube variant is required for simulation.")
        steps = [
            SimulationStep(code="youtube_metadata_validated", description="تم التحقق من العنوان والوصف والوسوم وإعداد الخصوصية."),
            SimulationStep(code="youtube_upload_request_prepared", description="تم تجهيز مخطط طلب رفع الفيديو دون إرساله."),
            SimulationStep(code="youtube_visibility_checked", description="تم فحص إعدادات الظهور وخيار Shorts دون استدعاء YouTube."),
        ]
        return PlatformSimulationResult(platform=self.platform, status="simulated", summary="اكتملت محاكاة مسار YouTube دون رفع أو نشر.", steps=steps)


class FacebookSimulationAdapter:
    platform = StudioPlatform.FACEBOOK

    def simulate(self, payload: StudioPostPayload) -> PlatformSimulationResult:
        variant = payload.variants.get("facebook")
        if not isinstance(variant, FacebookVariant):
            raise ValueError("A validated Facebook variant is required for simulation.")
        steps = [
            SimulationStep(code="facebook_page_target_resolved", description="تم التحقق من هدف صفحة Facebook المرتبطة ضمن بيانات الاتصال المصرح بها."),
            SimulationStep(code="facebook_post_payload_prepared", description="تم تجهيز مخطط المنشور ونوعه دون إرساله إلى Meta."),
            SimulationStep(code="facebook_link_media_checked", description="تم فحص حقول الرابط والوسيط محلياً دون جلب الرابط أو رفع ملف."),
        ]
        return PlatformSimulationResult(platform=self.platform, status="simulated", summary="اكتملت محاكاة مسار Facebook دون إنشاء منشور.", steps=steps)


class InstagramSimulationAdapter:
    platform = StudioPlatform.INSTAGRAM

    def simulate(self, payload: StudioPostPayload) -> PlatformSimulationResult:
        variant = payload.variants.get("instagram")
        if not isinstance(variant, InstagramVariant):
            raise ValueError("A validated Instagram variant is required for simulation.")
        steps = [
            SimulationStep(code="instagram_account_target_resolved", description="تم التحقق من هدف حساب Instagram المهني ضمن بيانات الاتصال."),
            SimulationStep(code="instagram_media_container_planned", description="تم تجهيز خطة حاوية الوسائط نظرياً دون إنشائها على Instagram."),
            SimulationStep(code="instagram_caption_media_checked", description="تم فحص الكابتشن والوسيط والهاشتاغات محلياً دون رفع أو نشر."),
        ]
        return PlatformSimulationResult(platform=self.platform, status="simulated", summary="اكتملت محاكاة مسار Instagram دون إنشاء حاوية أو نشر.", steps=steps)


SIMULATION_ADAPTERS: dict[StudioPlatform, SimulationAdapter] = {
    StudioPlatform.YOUTUBE: YouTubeSimulationAdapter(),
    StudioPlatform.FACEBOOK: FacebookSimulationAdapter(),
    StudioPlatform.INSTAGRAM: InstagramSimulationAdapter(),
}


def _blocked_result(result: PlatformPreflightResult) -> PlatformSimulationResult:
    blocking_checks = [check.code for check in result.checks if check.severity.value == "error" and check.code != "publish_permission_missing"]
    if result.missing_permissions:
        summary = "المحاكاة غير متاحة بسبب حالة الاتصال أو فحوص المحتوى؛ صلاحيات النشر الحي الناقصة موضحة بشكل مستقل."
    else:
        summary = "المحاكاة محجوبة حتى إصلاح حالة الاتصال أو أخطاء التحقق."
    return PlatformSimulationResult(
        platform=result.platform,
        status="blocked",
        summary=summary,
        missing_permissions=result.missing_permissions,
        blocking_checks=blocking_checks,
        steps=[],
    )


def build_studio_simulation(
    payload: StudioPostPayload,
    connections: list[dict],
) -> StudioDryRunReport:
    """Build a deterministic simulation report; this function has no side effects."""
    preflight = evaluate_studio_preflight(payload, connections)
    simulation_ready = bool(preflight.results) and all(result.simulation_ready for result in preflight.results)
    missing_permissions = sorted({scope for result in preflight.results for scope in result.missing_permissions})
    if simulation_ready:
        results = [SIMULATION_ADAPTERS[result.platform].simulate(payload) for result in preflight.results]
        overall_status = "completed"
    else:
        results = [_blocked_result(result) for result in preflight.results]
        overall_status = "blocked"
    simulation_signature = {"idempotency_key": preflight.idempotency_key, "simulation_status": preflight.simulation_status, "platforms": [{"platform": result.platform.value, "simulation_ready": result.simulation_ready, "status": result.status.value, "missing_permissions": sorted(result.missing_permissions), "blocking_checks": sorted(check.code for check in result.checks if check.severity.value == "error" and check.code != "publish_permission_missing")} for result in preflight.results]}
    simulation_id = hashlib.sha256(json.dumps(simulation_signature, sort_keys=True, separators=(",", ":")).encode("utf-8")).hexdigest()[:24]
    live_publish_ready = bool(preflight.results) and all(result.status.value == "ready_for_dry_run" for result in preflight.results)
    return StudioDryRunReport(
        simulation_id=simulation_id,
        idempotency_key=preflight.idempotency_key,
        overall_status=overall_status,
        simulation_only=True,
        live_publish_ready=live_publish_ready,
        missing_permissions=missing_permissions,
        external_side_effects=False,
        publish_attempted=False,
        external_network_requests=0,
        database_writes=0,
        retry_safe=True,
        persistence_mode="none",
        generated_at=datetime.now(timezone.utc),
        preflight=preflight,
        results=results,
    )
