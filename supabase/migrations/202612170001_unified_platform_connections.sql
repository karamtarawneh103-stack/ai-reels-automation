-- HT STUDIO CONTROL: YouTube, Facebook Pages, and Instagram only.
-- Draft migration. Review before applying to the live Supabase project.
-- OAuth tokens must be encrypted by the backend before storage.
-- Never store plaintext tokens or secrets in metadata.

begin;

-- A new connection belongs to one authenticated owner. The backend uses
-- service_role and must still enforce owner_user_id on every request.
create table if not exists public.platform_connections (
    id uuid primary key default gen_random_uuid(),
    owner_user_id uuid not null references auth.users(id) on delete cascade,
    platform text not null
        check (platform in ('youtube', 'facebook', 'instagram')),
    external_account_id text not null,
    account_name text,
    connection_status text not null default 'pending'
        check (connection_status in ('pending', 'connected', 'reauthorization_required', 'revoked', 'error')),
    access_token_ciphertext text,
    refresh_token_ciphertext text,
    token_expires_at timestamptz,
    granted_scopes text[] not null default '{}',
    metadata jsonb not null default '{}'::jsonb,
    last_verified_at timestamptz,
    last_error_code text,
    created_at timestamptz not null default now(),
    updated_at timestamptz not null default now(),
    constraint platform_connections_owner_platform_external_key
        unique (owner_user_id, platform, external_account_id)
);

create index if not exists platform_connections_owner_status_idx
    on public.platform_connections (owner_user_id, platform, connection_status);

-- Preserve historical records while adding ownership attribution for new data.
-- Existing rows remain NULL until they can be safely attributed to an auth user.
alter table public.content_history
    add column if not exists owner_user_id uuid
    references auth.users(id) on delete set null;

alter table public.platform_publications
    add column if not exists owner_user_id uuid
    references auth.users(id) on delete set null;

create index if not exists content_history_owner_created_idx
    on public.content_history (owner_user_id, created_at desc);

create index if not exists platform_publications_owner_status_idx
    on public.platform_publications (owner_user_id, status);

-- Extend publication routing to support multiple accounts on the same platform,
-- while preserving the existing one-row legacy route for records without a connection.
alter table public.platform_publications
    drop constraint if exists platform_publications_platform_check;

alter table public.platform_publications
    add constraint platform_publications_platform_check
    check (platform in ('youtube', 'facebook', 'instagram'));

alter table public.platform_publications
    add column if not exists platform_connection_id uuid
    references public.platform_connections(id) on delete set null;

alter table public.platform_publications
    add column if not exists platform_metadata jsonb not null default '{}'::jsonb;

alter table public.platform_publications
    drop constraint if exists platform_publications_job_id_platform_key;

create unique index if not exists platform_publications_legacy_job_platform_uidx
    on public.platform_publications (job_id, platform)
    where platform_connection_id is null;

create unique index if not exists platform_publications_connection_job_uidx
    on public.platform_publications (job_id, platform, platform_connection_id)
    where platform_connection_id is not null;

-- RLS is enabled on the existing application tables. The current automation
-- uses the server-side service_role; browser roles should not access credentials
-- or bypass the backend. No client-facing token policies are created here.
alter table public.platform_connections enable row level security;
alter table public.instagram_credentials enable row level security;
alter table public.content_history enable row level security;
alter table public.platform_publications enable row level security;

revoke all on table public.platform_connections from anon, authenticated;
revoke all on table public.instagram_credentials from anon, authenticated;
revoke all on table public.content_history from anon, authenticated;
revoke all on table public.platform_publications from anon, authenticated;

grant all on table public.platform_connections to service_role;
grant all on table public.instagram_credentials to service_role;
grant all on table public.content_history to service_role;
grant all on table public.platform_publications to service_role;

commit;
