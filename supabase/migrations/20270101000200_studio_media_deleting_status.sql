-- Allow the deleting transition state used by delete_studio_media before marking an asset deleted.
begin;

alter table public.studio_media_assets
  drop constraint if exists studio_media_assets_status_check;

alter table public.studio_media_assets
  add constraint studio_media_assets_status_check
  check (status in ('upload_pending', 'ready', 'failed', 'deleting', 'deleted'));

commit;
