"""Test configuration: mock LLM, no DB persistence, SQLite + MemorySaver for API tests."""
from __future__ import annotations

import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

os.environ["USE_MOCK_LLM"] = "1"
os.environ["PERSIST_DB"] = "0"
os.environ["USE_MEMORY_CHECKPOINTER"] = "1"
os.environ["DATABASE_URL"] = f"sqlite:///{ROOT / 'data' / 'test_api.sqlite'}"
