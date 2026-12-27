"""Application configuration, loaded from environment variables / .env."""
from __future__ import annotations

import os
from pathlib import Path

from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parents[1]
load_dotenv(ROOT / ".env")

APP_NAME = "DataOps Copilot"
DATA_DIR = Path(os.getenv("DATA_DIR", ROOT / "data")).resolve()
UPLOAD_DIR = DATA_DIR / "uploads"
RUNS_DIR = DATA_DIR / "runs"
EVAL_DIR = DATA_DIR / "eval"


def _normalize_database_url(url: str) -> str:
    """Accept Render/Heroku-style postgres:// and SQLAlchemy psycopg URLs."""
    if url.startswith("postgres://"):
        return "postgresql+psycopg://" + url[len("postgres://") :]
    if url.startswith("postgresql://"):
        return "postgresql+psycopg://" + url[len("postgresql://") :]
    return url


DATABASE_URL = _normalize_database_url(
    os.getenv("DATABASE_URL", "postgresql+psycopg://postgres@127.0.0.1:55432/dataops")
)
PSYCOPG_URL = DATABASE_URL.replace("postgresql+psycopg://", "postgresql://")

LLM_BASE_URL = os.getenv("LLM_BASE_URL", "")
LLM_API_KEY = os.getenv("LLM_API_KEY", "")
LLM_MODEL = os.getenv("LLM_MODEL", "qwen-plus")
# Optional cost estimation; leave 0 if you do not want a number in trace.
LLM_PRICE_INPUT_PER_1M = float(os.getenv("LLM_PRICE_INPUT_PER_1M", "0"))
LLM_PRICE_OUTPUT_PER_1M = float(os.getenv("LLM_PRICE_OUTPUT_PER_1M", "0"))
USE_MOCK_LLM = os.getenv("USE_MOCK_LLM", "0").lower() in {"1", "true", "yes"}

AUTO_APPROVE_DEFAULT = os.getenv("AUTO_APPROVE_DEFAULT", "0").lower() in {"1", "true", "yes"}
# Public deployments should set ALLOW_AUTO_APPROVE=0; the UI checkbox is hidden.
ALLOW_AUTO_APPROVE = os.getenv("ALLOW_AUTO_APPROVE", "1").lower() in {"1", "true", "yes"}
PERSIST_DB = os.getenv("PERSIST_DB", "1").lower() in {"1", "true", "yes"}

MAX_ROWS = int(os.getenv("MAX_ROWS", "100000"))
MAX_COLS = int(os.getenv("MAX_COLS", "50"))
MAX_UPLOAD_BYTES = int(os.getenv("MAX_UPLOAD_BYTES", str(5 * 1024 * 1024)))
ALLOWED_UPLOAD_SUFFIXES = {".csv", ".parquet", ".pq", ".xlsx"}

MAX_REPAIR_ROUNDS = int(os.getenv("MAX_REPAIR_ROUNDS", "2"))
MAX_PLAN_CALLS = int(os.getenv("MAX_PLAN_CALLS", "3"))
MAX_CONTEXT_CHARS = int(os.getenv("MAX_CONTEXT_CHARS", "8000"))
MAX_PREVIEW_ROWS = int(os.getenv("MAX_PREVIEW_ROWS", "500"))
# Safety: when the prompt had to be truncated, do not let an incomplete LLM
# view drive execution; use the deterministic plan built from ALL issues.
FALLBACK_ON_TRUNCATION = os.getenv("FALLBACK_ON_TRUNCATION", "1").lower() in {
    "1",
    "true",
    "yes",
}
# Bounded column paging: when the full prompt is truncated, give the LLM a
# page of columns at a time, then merge its page plan with fallback coverage
# for everything else. MAX_PLAN_PAGES is a hard cap (initial page included).
PAGED_PLANNING = os.getenv("PAGED_PLANNING", "1").lower() in {"1", "true", "yes"}
PLAN_PAGE_COLUMNS = int(os.getenv("PLAN_PAGE_COLUMNS", "20"))
MAX_PLAN_PAGES = int(os.getenv("MAX_PLAN_PAGES", "2"))

# Optional read-only semantic review on a tiny sample of rows.
# Off by default. Only small tables; PII-looking / high-cardinality columns excluded.
ENABLE_SEMANTIC_SAMPLING = os.getenv("ENABLE_SEMANTIC_SAMPLING", "0").lower() in {
    "1",
    "true",
    "yes",
}
SEMANTIC_SAMPLE_ROWS = int(os.getenv("SEMANTIC_SAMPLE_ROWS", "5"))
SEMANTIC_MAX_ROWS = int(os.getenv("SEMANTIC_MAX_ROWS", "2000"))
SEMANTIC_MAX_COLUMNS = int(os.getenv("SEMANTIC_MAX_COLUMNS", "8"))
SEMANTIC_COLUMN_ALLOWLIST = [
    c.strip() for c in os.getenv("SEMANTIC_COLUMN_ALLOWLIST", "").split(",") if c.strip()
]
SEMANTIC_COLUMN_DENYLIST = [
    c.strip() for c in os.getenv("SEMANTIC_COLUMN_DENYLIST", "").split(",") if c.strip()
]

# Beta gate: if set, all business API endpoints require X-Access-Code.
BETA_ACCESS_CODE = os.getenv("BETA_ACCESS_CODE", "").strip()
RATE_LIMIT_ENABLED = os.getenv("RATE_LIMIT_ENABLED", "0").lower() in {"1", "true", "yes"}
RATE_LIMIT_RUNS_PER_HOUR = int(os.getenv("RATE_LIMIT_RUNS_PER_HOUR", "30"))
RATE_LIMIT_UPLOADS_PER_HOUR = int(os.getenv("RATE_LIMIT_UPLOADS_PER_HOUR", "30"))
RATE_LIMIT_WINDOW_SECONDS = int(os.getenv("RATE_LIMIT_WINDOW_SECONDS", "3600"))

CORS_ORIGINS = [
    origin.strip()
    for origin in os.getenv("CORS_ORIGINS", "*").split(",")
    if origin.strip()
]

for directory in (DATA_DIR, UPLOAD_DIR, RUNS_DIR, EVAL_DIR):
    directory.mkdir(parents=True, exist_ok=True)
