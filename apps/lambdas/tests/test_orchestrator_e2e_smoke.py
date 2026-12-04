from pathlib import Path

import pytest

MIGRATIONS_DIR = Path(__file__).resolve().parents[3] / "infra" / "supabase" / "migrations"


@pytest.mark.parametrize(
    "filename",
    [
        "0001_jobs.sql",
        "0002_service_role_grants.sql",
        "0003_rls_auto_enable_revoke.sql",
        "0004_versions_agent_runs.sql",
        "0005_jobs_daily_limit_submitted_at.sql",
        "0006_jobs_attempt_id.sql",
    ],
    ids=lambda name: name,
)
def test_migration_file_is_wellformed(filename):
    raw = (MIGRATIONS_DIR / filename).read_bytes()
    text = raw.decode("utf-8", errors="strict")
    assert text.strip(), f"{filename} has no non-whitespace content"
    assert raw.endswith(b"\n"), f"{filename} does not end with a newline byte"
