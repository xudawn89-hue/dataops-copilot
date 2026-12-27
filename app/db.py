"""Database engine, session helpers, and audit helpers."""
from __future__ import annotations

import uuid
from contextlib import contextmanager
from typing import Any, Iterator

from sqlalchemy import create_engine
from sqlalchemy.orm import Session, sessionmaker

from . import config
from .models import AuditLog, Base

_engine = None
_SessionLocal = None


def make_id(prefix: str = "") -> str:
    value = uuid.uuid4().hex
    return f"{prefix}_{value}" if prefix else value


def configure(database_url: str | None = None, echo: bool = False):
    """(Re)configure the engine. Tests call this with a temporary SQLite DB."""
    global _engine, _SessionLocal
    url = database_url or config.DATABASE_URL
    kwargs: dict[str, Any] = {"echo": echo, "future": True}
    if url.startswith("sqlite"):
        kwargs["connect_args"] = {"check_same_thread": False}
    else:
        kwargs["pool_pre_ping"] = True
    _engine = create_engine(url, **kwargs)
    _SessionLocal = sessionmaker(bind=_engine, expire_on_commit=False, future=True)
    return _engine


def get_engine():
    if _engine is None:
        configure()
    return _engine


def get_sessionmaker():
    if _SessionLocal is None:
        configure()
    return _SessionLocal


def init_db() -> None:
    Base.metadata.create_all(get_engine())


@contextmanager
def session_scope() -> Iterator[Session]:
    session = get_sessionmaker()()
    try:
        yield session
        session.commit()
    except Exception:
        session.rollback()
        raise
    finally:
        session.close()


def audit(
    session: Session,
    event_type: str,
    payload: dict[str, Any] | None = None,
    *,
    run_id: str | None = None,
    actor: str = "system",
) -> None:
    session.add(
        AuditLog(
            id=make_id("aud"),
            run_id=run_id,
            actor=actor,
            event_type=event_type,
            payload_json=payload or {},
        )
    )
