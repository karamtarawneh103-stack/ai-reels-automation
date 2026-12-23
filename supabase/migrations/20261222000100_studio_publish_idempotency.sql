-- Durable idempotency ledger for owner-confirmed Publish Now.
-- Apply only through a separately approved production migration after backup.
create table if not exists public.studio_publish_idempotency (
    owner_user_id uuid not null references auth.users(id) on delete cascade,
    idempotency_key text not null check (length(idempotency_key) = 64),
    request_fingerprint text not null check (length(request_fingerprint) = 64),
    status text not null default 'in_progress'
        check (status in ('in_progress', 'completed', 'uncertain')),
    response_json jsonb,
    created_at timestamptz not null default now(),
    updated_at timestamptz not null default now(),
    primary key (owner_user_id, idempotency_key)
);

alter table public.studio_publish_idempotency enable row level security;
revoke all on table public.studio_publish_idempotency from anon, authenticated;
grant select, insert, update, delete on table public.studio_publish_idempotency to service_role;

comment on table public.studio_publish_idempotency is
'Permanent owner-scoped Publish Now idempotency ledger. Never expire completed or uncertain keys; uncertain requests require manual reconciliation before retry.';
