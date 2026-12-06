from __future__ import annotations

from collections.abc import Generator
from contextlib import contextmanager

from sqlalchemy import Engine, create_engine, event
from sqlalchemy.orm import DeclarativeBase, Session, sessionmaker

from mise.config import Settings, get_settings


class Base(DeclarativeBase):
    """Base declarative class for all multi-tenant Mise tables."""


def build_engine(database_url: str) -> Engine:
    """Build SQLAlchemy engine supporting SQLite WAL (prototype) and PostgreSQL (scale)."""
    is_sqlite = database_url.startswith("sqlite")
    connect_args = {"check_same_thread": False} if is_sqlite else {}
    engine = create_engine(
        database_url,
        connect_args=connect_args,
        future=True,
        pool_pre_ping=True,
    )

    if is_sqlite:

        @event.listens_for(engine, "connect")
        def _set_sqlite_pragmas(dbapi_connection, _connection_record):
            cursor = dbapi_connection.cursor()
            cursor.execute("PRAGMA foreign_keys=ON;")
            cursor.execute("PRAGMA journal_mode=WAL;")
            cursor.execute("PRAGMA synchronous=NORMAL;")
            cursor.close()

    return engine


class Database:
    """Encapsulates engine + session factory so tests and production stay cleanly isolated."""

    def __init__(self, database_url: str):
        self.database_url = database_url
        self.engine = build_engine(database_url)
        self.session_factory = sessionmaker(
            bind=self.engine,
            autoflush=False,
            autocommit=False,
            expire_on_commit=False,
            class_=Session,
        )

    def create_all(self) -> None:
        Base.metadata.create_all(bind=self.engine)

    @contextmanager
    def session(self) -> Generator[Session, None, None]:
        db = self.session_factory()
        try:
            yield db
            db.commit()
        except Exception:
            db.rollback()
            raise
        finally:
            db.close()


_default_db: Database | None = None


def get_database(settings: Settings | None = None) -> Database:
    global _default_db
    if _default_db is None:
        cfg = settings or get_settings()
        cfg.ensure_sqlite_dir()
        _default_db = Database(cfg.mise_database_url)
        _default_db.create_all()
    return _default_db


def reset_default_database(database_url: str | None = None) -> Database:
    global _default_db
    if _default_db is not None:
        _default_db.engine.dispose()
    cfg = get_settings()
    url = database_url or cfg.mise_database_url
    _default_db = Database(url)
    _default_db.create_all()
    return _default_db
