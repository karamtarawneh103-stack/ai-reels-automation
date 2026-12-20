-- Align the already-provisioned media table with the upload lifecycle used by the API.
begin;
alter table public.studio_media_assets
  drop constraint if exists studio_media_assets_status_check;
alter table public.studio_media_assets
  add constraint studio_media_assets_status_check
  check (status in ('upload_pending','ready','failed','deleted'));
alter table public.studio_media_assets
  add constraint studio_media_assets_media_type_matches_mime
  check (
    (media_type='image' and mime_type in ('image/jpeg','image/png'))
    or
    (media_type='video' and mime_type in ('video/mp4','video/quicktime'))
  ) not valid;
alter table public.studio_media_assets
  validate constraint studio_media_assets_media_type_matches_mime;
create index if not exists studio_media_assets_owner_created_idx
  on public.studio_media_assets(owner_user_id, created_at desc);
revoke all on table public.studio_media_assets from anon, authenticated;
grant all on table public.studio_media_assets to service_role;
commit;
