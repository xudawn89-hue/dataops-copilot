"""Start only the project's embedded PostgreSQL (for SQL learning / psql).

    python scripts/start_pg.py

Leave this terminal open. Ctrl+C stops PostgreSQL. If the server is already
running (for example because scripts/run_dev.py is open), it simply reports
that and exits.
"""
from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

from run_dev import PORT, ensure_embedded_pg  # noqa: E402


def main() -> None:
    process = ensure_embedded_pg(PORT)
    if process is None:
        print(f"PostgreSQL already running on 127.0.0.1:{PORT} (database: dataops)")
        return
    print(f"PostgreSQL started on 127.0.0.1:{PORT} (database: dataops)")
    print("Leave this terminal open. Press Ctrl+C to stop.")
    try:
        process.wait()
    except KeyboardInterrupt:
        process.terminate()
        try:
            process.wait(timeout=10)
        except Exception:  # noqa: BLE001
            process.kill()


if __name__ == "__main__":
    main()
