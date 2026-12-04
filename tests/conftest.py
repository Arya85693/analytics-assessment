"""Shared fixtures: one real pipeline build of the synthetic fixture per test session."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT))

import pipeline  # noqa: E402


@pytest.fixture(scope="session")
def built(tmp_path_factory) -> dict:
    """Run the real CLI full pipeline (no mode flag) on the fixture into a temp database."""
    work = tmp_path_factory.mktemp("built")
    db = work / "fixture.duckdb"
    env = {k: v for k, v in os.environ.items() if k not in (pipeline.DB_ENV_VAR, pipeline.SOURCE_ENV_VAR)}
    env.update(DBT_TARGET_PATH=str(work / "dbt_target"), DBT_LOG_PATH=str(work / "dbt_logs"))
    completed = subprocess.run(
        [sys.executable, str(REPO_ROOT / "pipeline.py"), "--source", "tests/fixtures/retail_fixture.csv", "--db", str(db)],
        cwd=work, env=env, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=600,
    )
    assert completed.returncode == 0, completed.stderr[-4000:]
    return {"db": db, "result": json.loads(completed.stdout), "stderr": completed.stderr}
