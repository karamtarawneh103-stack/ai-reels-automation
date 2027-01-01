"""The claim function must hand the worker the column its publisher checks."""

import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
MIGRATIONS = ROOT / "supabase" / "migrations"
DEFINITION = re.compile(
    r"create\s+(?:or\s+replace\s+)?function\s+public\.claim_studio_publish_job\(",
    re.IGNORECASE,
)


def latest_claim_definition() -> tuple[str, str]:
    """Return (file name, function text) of the newest migration that defines the function."""
    for path in sorted(MIGRATIONS.glob("*.sql"), reverse=True):
        sql = path.read_text(encoding="utf-8")
        match = DEFINITION.search(sql)
        if match:
            end = sql.index("$function$;", match.start()) + len("$function$;")
            return path.name, sql[match.start():end]
    raise AssertionError("claim_studio_publish_job is not defined in any migration")


class ClaimReturnsFingerprintTests(unittest.TestCase):
    def test_claim_returns_the_column_the_publisher_compares(self) -> None:
        name, function = latest_claim_definition()
        returns = function[function.lower().index("returns table"):function.index("language plpgsql")]
        self.assertRegex(returns, r"payload_fingerprint\s+text", name)
        returning = function[function.rindex("returning"):]
        self.assertIn("job.payload_fingerprint;", returning, name)

        publisher = (ROOT / "workers" / "publishers" / "common.py").read_text(encoding="utf-8")
        self.assertIn('str(job.get("payload_fingerprint") or "") != fingerprint', publisher)

    def test_recreated_function_keeps_its_owner_and_grants(self) -> None:
        sql = (MIGRATIONS / "20270101000300_studio_claim_returns_fingerprint.sql").read_text(encoding="utf-8")
        self.assertIn("drop function if exists public.claim_studio_publish_job(uuid, uuid);", sql)
        self.assertIn("security definer", sql)
        self.assertIn("set search_path = pg_catalog", sql)
        self.assertIn(
            "alter function public.claim_studio_publish_job(uuid, uuid) owner to postgres;", sql
        )
        self.assertIn(
            "revoke all on function public.claim_studio_publish_job(uuid, uuid) from public, anon, authenticated;",
            sql,
        )
        self.assertIn(
            "grant execute on function public.claim_studio_publish_job(uuid, uuid) to service_role;", sql
        )


if __name__ == "__main__":
    unittest.main()
