"""Ensure every studio_media_assets status written by code is allowed by the latest DB migration."""
from __future__ import annotations

import ast
import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
MIGRATIONS_DIR = ROOT / "supabase" / "migrations"
CHECK_PATTERN = re.compile(
    r"add\s+constraint\s+studio_media_assets_status_check\s+check\s*\(\s*status\s+in\s*\(([^)]+)\)\s*\)",
    re.IGNORECASE | re.DOTALL,
)


def _latest_allowed_media_statuses() -> set[str]:
    latest_match = None
    for path in sorted(MIGRATIONS_DIR.glob("*.sql")):
        text = path.read_text(encoding="utf-8-sig")
        for match in CHECK_PATTERN.finditer(text):
            latest_match = match
    if latest_match is None:
        raise AssertionError("No studio_media_assets_status_check constraint found in supabase/migrations.")
    return set(re.findall(r"'([^']+)'", latest_match.group(1)))


def _call_chain_targets_media_table(node: ast.AST) -> bool:
    cur = node
    while isinstance(cur, (ast.Call, ast.Attribute)):
        if isinstance(cur, ast.Call):
            if (
                isinstance(cur.func, ast.Attribute)
                and cur.func.attr == "table"
                and cur.args
                and isinstance(cur.args[0], ast.Constant)
                and cur.args[0].value == "studio_media_assets"
            ):
                return True
            cur = cur.func
        else:
            cur = cur.value
    return False


def _status_values_written_by_code() -> set[str]:
    statuses: set[str] = set()
    for folder in (ROOT / "control_api", ROOT / "workers"):
        if not folder.exists():
            continue
        for py_path in sorted(folder.rglob("*.py")):
            tree = ast.parse(py_path.read_text(encoding="utf-8-sig"), filename=str(py_path))
            for node in ast.walk(tree):
                if not (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)):
                    continue
                if node.func.attr not in {"insert", "update"}:
                    continue
                if not _call_chain_targets_media_table(node.func.value):
                    continue
                if not node.args or not isinstance(node.args[0], ast.Dict):
                    continue
                for key, val in zip(node.args[0].keys, node.args[0].values):
                    if isinstance(key, ast.Constant) and key.value == "status":
                        if isinstance(val, ast.Constant) and isinstance(val.value, str):
                            statuses.add(val.value)
    return statuses


class MediaStatusConstraintTests(unittest.TestCase):
    def test_latest_migration_allows_all_media_statuses_written_by_code(self):
        allowed = _latest_allowed_media_statuses()
        self.assertEqual(
            allowed,
            {"upload_pending", "ready", "failed", "deleting", "deleted"},
        )
        written = _status_values_written_by_code()
        self.assertTrue({"upload_pending", "ready", "deleting", "deleted"}.issubset(written), written)
        missing = written - allowed
        self.assertEqual(
            missing,
            set(),
            f"Code writes studio_media_assets statuses not allowed by latest migration: {sorted(missing)}",
        )


if __name__ == "__main__":
    unittest.main()
