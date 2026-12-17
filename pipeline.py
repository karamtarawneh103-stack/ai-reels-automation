
import os
import time
import logging
from datetime import datetime, timezone

import requests
from supabase import create_client, Client

from recovery_manager import InstagramTokenManager


logger = logging.getLogger("pipeline")

IG_API_VERSION = "v22.0"
IG_GRAPH_BASE = f"https://graph.facebook.com/{IG_API_VERSION}"

IG_PLATFORM = "instagram"
STORAGE_BUCKET = "reels"

PENDING = "PENDING"
PUBLISHING = "PUBLISHING"
PUBLISHED = "PUBLISHED"
FAILED = "FAILED"


# ---------------------------------------------------------
# Supabase
# ---------------------------------------------------------

def get_supabase_client() -> Client:
    url = os.environ["SUPABASE_URL"].strip()
    key = os.environ["SUPABASE_SERVICE_KEY"].strip()

    if not url or not key:
        raise RuntimeError(
            "SUPABASE_URL or SUPABASE_SERVICE_KEY is missing."
        )

    return create_client(url, key)


# ---------------------------------------------------------
# Helpers
# ---------------------------------------------------------

def utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def get_ig_headers(access_token: str) -> dict:
    if not access_token:
        raise RuntimeError("Instagram access token is empty.")

    return {
        "Authorization": f"Bearer {access_token}",
    }


# ---------------------------------------------------------
# Safe Graph API error handling
# ---------------------------------------------------------

def raise_graph_error(
    resp: requests.Response,
    operation: str,
) -> None:

    error_code = None
    error_type = None

    try:
        payload = resp.json()
        error = payload.get("error") or {}

        error_code = error.get("code")
        error_type = error.get("type")

    except (ValueError, AttributeError):
        pass

    raise RuntimeError(
        f"{operation} failed. "
        f"HTTP status={resp.status_code}, "
        f"Meta error code={error_code}, "
        f"Meta error type={error_type}."
    )


# ---------------------------------------------------------
# Content selection
# ---------------------------------------------------------

def fetch_content_history(
    supabase: Client,
    target_job_id: str | None = None,
) -> list:
    """Fetch one explicitly requested job or the newest footage-based jobs first."""
    query = supabase.table("content_history").select(
        "id,job_id,category,topic,angle,script_text,ig_caption,"
        "final_video_url,created_at"
    )
    if target_job_id:
        result = query.eq("job_id", target_job_id).limit(1).execute()
    else:
        query = query.like(
            "angle",
            "Modern Standard Arabic spoken educational Reel; footage_source=%; version=5",
        )
        requested_category = os.getenv("PUBLISH_CATEGORY", "").strip()
        if requested_category:
            query = query.eq("category", requested_category)
        result = query.order("created_at", desc=True).limit(100).execute()
    return result.data or []


# ---------------------------------------------------------
# Publication record management
# ---------------------------------------------------------

def get_publication(
    supabase: Client,
    job_id: str,
) -> dict | None:

    result = (
        supabase.table("platform_publications")
        .select("*")
        .eq("job_id", job_id)
        .eq("platform", IG_PLATFORM)
        .limit(1)
        .execute()
    )

    items = result.data or []

    return items[0] if items else None


def ensure_publication_record(
    supabase: Client,
    item: dict,
) -> dict:

    job_id = item.get("job_id")

    if not job_id:
        raise RuntimeError(
            "Content record has no job_id."
        )

    existing = get_publication(
        supabase,
        job_id,
    )

    if existing:
        return existing

    try:
        supabase.table("platform_publications").insert(
            {
                "job_id": job_id,
                "platform": IG_PLATFORM,
                "status": PENDING,
                "attempts": 0,
            }
        ).execute()

    except Exception:
        # Another worker may have inserted the same
        # (job_id, platform) record concurrently.
        existing = get_publication(
            supabase,
            job_id,
        )

        if existing:
            return existing

        raise

    created = get_publication(
        supabase,
        job_id,
    )

    if not created:
        raise RuntimeError(
            "Publication record was not found after insertion."
        )

    return created


# ---------------------------------------------------------
# Atomic publication claim
# ---------------------------------------------------------

def claim_publication(
    supabase: Client,
    publication: dict,
) -> dict | None:
    """
    Atomically claim a PENDING publication.

    Only one worker can successfully change the same row
    from PENDING to PUBLISHING.
    """

    publication_id = publication.get("id")

    if not publication_id:
        raise RuntimeError(
            "Publication record has no ID."
        )

    attempts = int(
        publication.get("attempts") or 0
    )

    result = (
        supabase.table("platform_publications")
        .update(
            {
                "status": PUBLISHING,
                "attempts": attempts + 1,
                "error_message": None,
                "updated_at": utc_now_iso(),
            }
        )
        .eq("id", publication_id)
        .eq("status", PENDING)
        .select("*")
        .execute()
    )

    claimed = result.data or []

    if not claimed:
        logger.info(
            "Publication already claimed or no longer pending. "
            "Publication ID=%s",
            publication_id,
        )
        return None

    return claimed[0]


# ---------------------------------------------------------
# Select next content
# ---------------------------------------------------------

def select_and_claim_content(
    supabase: Client,
    target_job_id: str | None = None,
) -> tuple[dict, dict] | None:

    items = fetch_content_history(supabase, target_job_id=target_job_id)

    if target_job_id:
        if not items:
            raise RuntimeError(
                "Requested test job_id was not found in content_history."
            )

    if not items:
        logger.info(
            "content_history is empty. Nothing to publish."
        )
        return None

    for item in items:

        job_id = item.get("job_id")

        if not job_id:
            logger.warning(
                "Skipping content record without job_id. "
                "Content ID=%s",
                item.get("id"),
            )
            continue

        publication = ensure_publication_record(
            supabase,
            item,
        )

        status = publication.get("status")

        if status == PUBLISHED:
            continue

        if status == PUBLISHING:
            logger.warning(
                "Skipping publication requiring reconciliation. "
                "job_id=%s",
                job_id,
            )
            continue

        if status == FAILED:
            logger.info(
                "Skipping FAILED publication. "
                "Manual review is required before retry. "
                "job_id=%s",
                job_id,
            )
            continue

        if status != PENDING:
            logger.warning(
                "Skipping publication with unexpected status=%s",
                status,
            )
            continue

        claimed = claim_publication(
            supabase,
            publication,
        )

        if claimed is None:
            continue

        return item, claimed

    return None


# ---------------------------------------------------------
# Resolve video URL
# ---------------------------------------------------------

def resolve_video_url(record: dict) -> str:

    video_url = (
        record.get("final_video_url") or ""
    ).strip()

    if not video_url.startswith("https://"):
        raise ValueError(
            "final_video_url must contain a public or signed HTTPS URL."
        )

    return video_url


# ---------------------------------------------------------
# Build Instagram caption
# ---------------------------------------------------------

def build_caption(record: dict) -> str:

    caption = (
        record.get("ig_caption") or ""
    ).strip()

    if not caption:
        caption = (
            record.get("topic") or ""
        ).strip()

    if not caption:
        caption = (
            record.get("script_text") or ""
        ).strip()

    if not caption:
        raise ValueError(
            "No Instagram caption is available for this content."
        )

    return caption[:2200]


# ---------------------------------------------------------
# Create Instagram Reel container
# ---------------------------------------------------------

def create_ig_reel_container(
    ig_user_id: str,
    access_token: str,
    video_url: str,
    caption: str,
) -> str:

    url = f"{IG_GRAPH_BASE}/{ig_user_id}/media"

    payload = {
        "media_type": "REELS",
        "video_url": video_url,
        "caption": caption,
        "share_to_feed": "true",
    }

    resp = requests.post(
        url,
        data=payload,
        headers=get_ig_headers(access_token),
        timeout=60,
    )

    if not resp.ok:
        raise_graph_error(
            resp,
            "Creating Instagram Reel container",
        )

    try:
        container_id = resp.json().get("id")
    except (ValueError, AttributeError):
        container_id = None

    if not container_id:
        raise RuntimeError(
            "Meta did not return an Instagram container ID."
        )

    return str(container_id)


# ---------------------------------------------------------
# Wait for container processing
# ---------------------------------------------------------

def wait_for_container_ready(
    container_id: str,
    access_token: str,
    timeout_sec: int = 300,
) -> None:

    url = f"{IG_GRAPH_BASE}/{container_id}"

    params = {
        "fields": "status_code,status",
    }

    headers = get_ig_headers(access_token)

    deadline = time.monotonic() + timeout_sec

    while time.monotonic() < deadline:

        resp = requests.get(
            url,
            params=params,
            headers=headers,
            timeout=30,
        )

        if not resp.ok:
            raise_graph_error(
                resp,
                "Checking Instagram container status",
            )

        try:
            data = resp.json()
        except ValueError as exc:
            raise RuntimeError(
                "Meta returned an invalid container status response."
            ) from exc

        status_code = data.get("status_code")

        logger.info(
            "Instagram container %s status: %s",
            container_id,
            status_code,
        )

        if status_code == "FINISHED":
            return

        if status_code in ("ERROR", "EXPIRED"):
            raise RuntimeError(
                f"Instagram container processing failed: {status_code}"
            )

        time.sleep(10)

    raise TimeoutError(
        "Timed out waiting for Instagram container processing."
    )


# ---------------------------------------------------------
# Publish Instagram Reel
# ---------------------------------------------------------

def publish_ig_container(
    ig_user_id: str,
    access_token: str,
    container_id: str,
) -> str:

    url = f"{IG_GRAPH_BASE}/{ig_user_id}/media_publish"

    payload = {
        "creation_id": container_id,
    }

    resp = requests.post(
        url,
        data=payload,
        headers=get_ig_headers(access_token),
        timeout=60,
    )

    if not resp.ok:
        raise_graph_error(
            resp,
            "Publishing Instagram Reel",
        )

    try:
        media_id = resp.json().get("id")
    except (ValueError, AttributeError):
        media_id = None

    if not media_id:
        raise RuntimeError(
            "Meta did not return the published Instagram media ID."
        )

    return str(media_id)


def get_published_media_permalink(
    media_id: str,
    access_token: str,
) -> str | None:
    """Best-effort permalink lookup after Meta confirms publication."""

    try:
        resp = requests.get(
            f"{IG_GRAPH_BASE}/{media_id}",
            params={"fields": "id,permalink"},
            headers=get_ig_headers(access_token),
            timeout=30,
        )
        if not resp.ok:
            logger.warning(
                "Published media permalink lookup returned HTTP %s.",
                resp.status_code,
            )
            return None
        return (resp.json().get("permalink") or None)
    except (requests.RequestException, ValueError, AttributeError) as exc:
        logger.warning(
            "Could not retrieve published media permalink. Error type=%s",
            type(exc).__name__,
        )
        return None


# ---------------------------------------------------------
# Record publication failure
# ---------------------------------------------------------

def record_publication_failure(
    supabase: Client,
    publication_id: str,
    exc: Exception,
) -> None:

    safe_error = (
        f"{type(exc).__name__}: "
        "Instagram publishing operation failed."
    )[:1000]

    supabase.table("platform_publications").update(
        {
            "status": FAILED,
            "error_message": safe_error,
            "updated_at": utc_now_iso(),
        }
    ).eq(
        "id",
        publication_id,
    ).eq(
        "status",
        PUBLISHING,
    ).execute()


# ---------------------------------------------------------
# Record successful publication
# ---------------------------------------------------------

def record_publication_success(
    supabase: Client,
    publication_id: str,
    media_id: str,
    permalink: str | None = None,
) -> None:

    result = (
        supabase.table("platform_publications")
        .update(
            {
                "status": PUBLISHED,
                "platform_media_id": media_id,
                "platform_post_url": permalink,
                "published_at": utc_now_iso(),
                "error_message": None,
                "updated_at": utc_now_iso(),
            }
        )
        .eq("id", publication_id)
        .eq("status", PUBLISHING)
        .select("*")
        .execute()
    )

    if not result.data:
        raise RuntimeError(
            "Instagram publication succeeded, but its "
            "database record could not be confirmed as PUBLISHED. "
            "The record remains protected from automatic retry."
        )


# ---------------------------------------------------------
# Main pipeline
# ---------------------------------------------------------

def run_pipeline() -> None:

    logger.info(
        "Starting Instagram publishing pipeline."
    )

    # 1. Connect to Supabase

    supabase = get_supabase_client()

    # 2. Verify Instagram token

    token_manager = InstagramTokenManager(supabase)

    access_token = token_manager.get_valid_token()

    ig_user_id = os.environ["IG_USER_ID"].strip()

    if not ig_user_id:
        raise RuntimeError(
            "IG_USER_ID is empty."
        )

    logger.info(
        "Instagram authentication completed successfully."
    )

    # 3. Select and atomically claim content

    target_job_id = os.getenv("TARGET_JOB_ID", "").strip() or None

    selected = select_and_claim_content(
        supabase,
        target_job_id=target_job_id,
    )

    if selected is None:
        if target_job_id:
            raise RuntimeError(
                "The generated test Reel has no claimable Instagram publication. "
                "It may already be published or require manual reconciliation."
            )
        logger.info(
            "NO_CONTENT: no claimable Instagram publications found."
        )
        output_file = os.getenv("GITHUB_OUTPUT")
        if output_file:
            with open(output_file, "a", encoding="utf-8") as handle:
                handle.write("publish_status=no_content\n")
        return

    item, publication = selected

    publication_id = publication["id"]
    job_id = item["job_id"]

    logger.info(
        "Claimed Instagram publication. job_id=%s",
        job_id,
    )

    # This flag becomes True immediately before calling
    # Meta's media_publish endpoint.
    #
    # If anything fails after that point, the result may be
    # uncertain. Never automatically mark it FAILED or retry.
    publish_request_started = False

    try:

        # 4. Resolve actual video URL

        video_url = resolve_video_url(item)

        caption = build_caption(item)

        # 5. Create Reel container

        container_id = create_ig_reel_container(
            ig_user_id=ig_user_id,
            access_token=access_token,
            video_url=video_url,
            caption=caption,
        )

        logger.info(
            "Instagram Reel container created. job_id=%s",
            job_id,
        )

        # 6. Wait for Meta processing

        wait_for_container_ready(
            container_id=container_id,
            access_token=access_token,
        )

        # 7. Publish Reel
        #
        # From this point onward, failures are treated as
        # potentially ambiguous to protect against duplicates.

        publish_request_started = True

        published_media_id = publish_ig_container(
            ig_user_id=ig_user_id,
            access_token=access_token,
            container_id=container_id,
        )

        logger.info(
            "Instagram Reel published. job_id=%s media_id=%s",
            job_id,
            published_media_id,
        )

        permalink = get_published_media_permalink(
            media_id=published_media_id,
            access_token=access_token,
        )

        # 8. Save successful publication

        record_publication_success(
            supabase=supabase,
            publication_id=publication_id,
            media_id=published_media_id,
            permalink=permalink,
        )

        # Expose confirmed publication details to later GitHub Actions steps.
        output_file = os.getenv("GITHUB_OUTPUT")
        if output_file:
            with open(output_file, "a", encoding="utf-8") as handle:
                handle.write("publish_status=success\n")
                handle.write(f"instagram_media_id={published_media_id}\n")
                if permalink:
                    handle.write(f"instagram_post_url={permalink}\n")

        logger.info(
            "Publication successfully recorded. job_id=%s",
            job_id,
        )

    except Exception as exc:

        logger.error(
            "Pipeline failed for job_id=%s. Error type=%s",
            job_id,
            type(exc).__name__,
        )

        if publish_request_started:

            logger.critical(
                "Publication outcome may be uncertain. "
                "Keeping status PUBLISHING to prevent duplicate publishing. "
                "Manual reconciliation is required. job_id=%s",
                job_id,
            )

        else:

            try:
                record_publication_failure(
                    supabase=supabase,
                    publication_id=publication_id,
                    exc=exc,
                )

                logger.info(
                    "Publication marked FAILED. job_id=%s",
                    job_id,
                )

            except Exception as db_exc:

                logger.error(
                    "Could not update publication failure status. "
                    "Database error type=%s",
                    type(db_exc).__name__,
                )

        raise

    logger.info(
        "Instagram publishing pipeline completed."
    )


# ---------------------------------------------------------
# Entry point
# ---------------------------------------------------------

if __name__ == "__main__":

    try:
        run_pipeline()

    except Exception as exc:

        logger.critical(
            "Pipeline stopped. Error type=%s",
            type(exc).__name__,
        )

        raise
