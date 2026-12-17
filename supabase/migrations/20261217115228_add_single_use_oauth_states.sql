-- Applied to HT STUDIO Supabase project on 2026-12-17.
-- Raw OAuth state is never persisted; only its SHA-256 digest is stored.
begin;
create table if not exists public.oauth_states (
    state_hash text primary key,
    owner_user_id uuid not null references auth.users(id) on delete cascade,
    platform text not null check (platform in ('youtube', 'facebook', 'instagram')),
    redirect_uri text not null,
    expires_at timestamptz not null,
    consumed_at timestamptz,
    created_at timestamptz not null default now(),
    constraint oauth_states_hash_format check (length(state_hash) = 64)
);
create index if not exists oauth_states_expiry_idx on public.oauth_states (expires_at);
alter table public.oauth_states enable row level security;
revoke all privileges on table public.oauth_states from anon, authenticated;
grant all privileges on table public.oauth_states to service_role;
commit;
