-- The worker's publisher checks every claimed job against its snapshot:
-- job.payload_fingerprint must equal payload ->> 'payload_fingerprint'
-- (workers/publishers/common.py, validate_publish_snapshot). This function
-- never returned that column, so the first approved job that reached a live
-- slot (1 January 2027) failed with publish_snapshot_fingerprint_mismatch
-- before anything was sent to the provider.
--
-- The body is unchanged apart from the extra returned column. A function's
-- return type cannot be altered in place, so it is dropped and created again,
-- and its owner and grants are restored exactly as they were.

drop function if exists public.claim_studio_publish_job(uuid, uuid);

create function public.claim_studio_publish_job(
    p_owner_user_id uuid,
    p_job_id uuid
)
returns table (
    job_id uuid,
    owner_user_id uuid,
    platform text,
    target_key text,
    payload jsonb,
    media_asset_id uuid,
    draft_id text,
    approval_id uuid,
    execution_mode text,
    scheduled_for timestamptz,
    idempotency_key text,
    fencing_token bigint,
    payload_fingerprint text
)
language plpgsql
security definer
set search_path = pg_catalog
as $function$
begin
    return query
    with candidate as (
        select job.id
          from public.studio_publish_jobs as job
         where job.id = p_job_id
           and job.owner_user_id = p_owner_user_id
           and job.target_key is not null
           and job.execution_mode in ('dry_run', 'live')
           and exists (
                select 1
                  from public.studio_automation_schedules as schedule
                 where schedule.owner_user_id = job.owner_user_id
                   and schedule.target_key = job.target_key
                   and schedule.enabled is true
                   and schedule.require_approval is true
                   and schedule.execution_mode = job.execution_mode
                   and (
                        job.target_key not in ('facebook_news_publish', 'instagram_reels_publish')
                        or exists (
                            select 1
                              from public.studio_workflow_events as event
                             where event.owner_user_id = job.owner_user_id
                               and event.approval_id = job.approval_id
                               and event.event_type = case
                                    when schedule.approval_mode = 'auto' then 'auto_approved'
                                    else 'approval_approved'
                               end
                        )
                   )
           )
           and job.attempts < job.max_attempts
           and (
                job.target_key not in ('facebook_news_publish', 'instagram_reels_publish')
                or (
                    job.approval_id is not null
                    and job.draft_id is not null
                    and job.payload_fingerprint is not null
                    and exists (
                        select 1
                          from public.studio_approvals as approval
                          join public.studio_drafts as draft
                            on draft.id = approval.draft_id
                           and draft.owner_user_id = approval.owner_user_id
                         where approval.id = job.approval_id
                           and approval.owner_user_id = p_owner_user_id
                           and approval.draft_id = job.draft_id
                           and approval.status = 'approved'
                           and approval.scheduled_for = job.scheduled_for
                           and approval.scheduled_for <= pg_catalog.now()
                           and approval.target_platforms @> array[job.platform]::text[]
                           and draft.status = 'draft'
                           and draft.archived_at is null
                           and draft.payload_fingerprint = approval.payload_fingerprint
                           and job.payload_fingerprint = approval.payload_fingerprint
                           and job.media_asset_id is not distinct from draft.media_asset_id
                           and job.target_key = case
                               when job.platform = 'facebook' then 'facebook_news_publish'
                               when job.platform = 'instagram' then 'instagram_reels_publish'
                               else null
                           end
                           and job.payload ->> 'schema_version' = '1'
                           and job.payload ->> 'schema_version' = '1'
                           and job.payload ->> 'snapshot_source' = 'studio_approval'
                           and job.payload ->> 'approval_id' = approval.id::text
                           and job.payload ->> 'draft_id' = draft.id
                           and job.payload ->> 'target_key' = job.target_key
                           and job.payload ->> 'platform' = job.platform
                           and job.payload ->> 'execution_mode' = job.execution_mode
                           and job.payload ->> 'payload_fingerprint' = approval.payload_fingerprint
                           and job.payload ->> 'preflight_idempotency_key' = approval.preflight_idempotency_key
                           and (job.payload ->> 'scheduled_for')::timestamptz = job.scheduled_for
                           and job.payload -> 'draft_snapshot' = draft.payload
                           and job.payload ->> 'media_asset_id' is not distinct from job.media_asset_id::text
                    )
                )
           )
           and (
                job.status in ('queued', 'failed_retryable')
                or (job.status = 'preparing'
                    and job.locked_until is not null
                    and job.locked_until < pg_catalog.now()
                    and job.publish_started_at is null)
           )
           and (job.scheduled_for is null or job.scheduled_for <= pg_catalog.now())
         for update of job skip locked
    )
    update public.studio_publish_jobs as job
       set status = 'preparing',
           attempts = job.attempts + 1,
           locked_until = pg_catalog.now() + interval '10 minutes',
           publish_started_at = null,
           fencing_token = job.fencing_token + 1,
           updated_at = pg_catalog.now()
      from candidate
     where job.id = candidate.id
       and job.owner_user_id = p_owner_user_id
    returning
        job.id, job.owner_user_id, job.platform, job.target_key, job.payload,
        job.media_asset_id, job.draft_id, job.approval_id, job.execution_mode,
        job.scheduled_for, job.idempotency_key, job.fencing_token,
        job.payload_fingerprint;
end;
$function$;

alter function public.claim_studio_publish_job(uuid, uuid) owner to postgres;
revoke all on function public.claim_studio_publish_job(uuid, uuid) from public, anon, authenticated;
grant execute on function public.claim_studio_publish_job(uuid, uuid) to service_role;
