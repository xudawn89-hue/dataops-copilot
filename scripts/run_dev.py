"""One-command local dev launcher.

Starts the bundled PostgreSQL (via the `pgserver` wheel) if no server is
reachable on port 55432, then runs FastAPI with uvicorn. Use an external
PostgreSQL by setting DATABASE_URL to a reachable server.

    python scripts/run_dev.py
    python scripts/run_dev.py --reload
"""
from __future__ import annotations

import argparse
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

PORT = 55432
USER = "postgres"
DB_NAME = "dataops"


def _pg_bin() -> Path:
    import pgserver

    return Path(pgserver.__file__).resolve().parent / "pginstall" / "bin"


def _can_connect(port: int, dbname: str = "postgres") -> bool:
    try:
        import psycopg

        with psycopg.connect(
            host="127.0.0.1", port=port, user=USER, dbname=dbname, connect_timeout=1
        ):
            return True
    except Exception:
        return False


def _ensure_database(port: int) -> None:
    import psycopg

    with psycopg.connect(
        host="127.0.0.1", port=port, user=USER, dbname="postgres", autocommit=True
    ) as conn:
        exists = conn.execute(
            "SELECT 1 FROM pg_database WHERE datname = %s", (DB_NAME,)
        ).fetchone()
        if not exists:
            conn.execute(f'CREATE DATABASE "{DB_NAME}"')


def ensure_embedded_pg(port: int = PORT):
    """Return a Popen if we started Postgres, otherwise None."""
    data_dir = ROOT / "data" / "pgdata"
    data_dir.mkdir(parents=True, exist_ok=True)
    if _can_connect(port):
        _ensure_database(port)
        return None

    bin_dir = _pg_bin()
    initdb = bin_dir / "initdb.exe"
    postgres = bin_dir / "postgres.exe"
    psql = bin_dir / "psql.exe"
    if not postgres.exists():
        raise RuntimeError(
            f"bundled postgres not found at {bin_dir}; install pgserver or use an external DATABASE_URL"
        )
    if not (data_dir / "PG_VERSION").exists():
        print("[dev] initializing embedded PostgreSQL...", flush=True)
        subprocess.run(
            [str(initdb), "-D", str(data_dir), "-U", USER, "-A", "trust", "-E", "UTF8"],
            check=True,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.STDOUT,
        )
    log_path = data_dir / "postgres.log"
    print(f"[dev] starting embedded PostgreSQL on port {port}...", flush=True)
    log = log_path.open("a", encoding="utf-8")
    process = subprocess.Popen(
        [str(postgres), "-D", str(data_dir), "-h", "127.0.0.1", "-p", str(port)],
        stdout=log,
        stderr=log,
    )
    for _ in range(40):
        if _can_connect(port):
            break
        if process.poll() is not None:
            raise RuntimeError(f"PostgreSQL exited; see {log_path}")
        time.sleep(0.5)
    else:
        raise RuntimeError(f"PostgreSQL did not become ready; see {log_path}")
    _ensure_database(port)
    return process


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8000)
    parser.add_argument("--reload", action="store_true")
    args = parser.parse_args()

    external = os.getenv("DATABASE_URL", "").strip()
    use_embedded = not external or "127.0.0.1:55432" in external
    process = None
    if use_embedded:
        process = ensure_embedded_pg(PORT)
        os.environ["DATABASE_URL"] = f"postgresql+psycopg://{USER}@127.0.0.1:{PORT}/{DB_NAME}"
    from dotenv import load_dotenv

    load_dotenv(ROOT / ".env", override=False)
    # load_dotenv must not override the embedded URL we just decided on
    if use_embedded:
        os.environ["DATABASE_URL"] = f"postgresql+psycopg://{USER}@127.0.0.1:{PORT}/{DB_NAME}"

    import uvicorn

    try:
        uvicorn.run("app.main:app", host=args.host, port=args.port, reload=args.reload)
    finally:
        if process is not None:
            process.terminate()
            try:
                process.wait(timeout=10)
            except subprocess.TimeoutExpired:
                process.kill()


if __name__ == "__main__":
    main()
