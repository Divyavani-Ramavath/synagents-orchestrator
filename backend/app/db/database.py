"""Connection handling. Turns low-level database failures into clear errors."""

import asyncio
import logging
import threading
from typing import Callable, TypeVar

from sqlalchemy import create_engine, inspect, text
from sqlalchemy.engine import URL, Engine
from sqlalchemy.exc import IntegrityError, SQLAlchemyError
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import StaticPool

from .models import Base

log = logging.getLogger(__name__)
T = TypeVar("T")


class DatabaseError(Exception):
    """The database cannot be used. Same code/message/hint shape as MonitoringError."""

    def __init__(self, message: str, hint: str, code: str = "database_unreachable"):
        super().__init__(message)
        self.code, self.message, self.hint = code, message, hint

    def to_dict(self) -> dict[str, str]:
        return {"code": self.code, "message": self.message, "hint": self.hint}


class Database:
    """One engine (connection pool) shared by the whole backend.

    SQLAlchemy's classic API is blocking, so `run()` executes each unit of work
    in a worker thread. That keeps the web server and scheduler responsive.
    """

    def __init__(self, url: URL | str):
        self.description = self._describe(url)
        kwargs = {}
        # The in-memory SQLite used by the tests is ONE shared connection, so
        # two worker threads must not use it at once. PostgreSQL needs no such
        # lock: every unit of work gets its own pooled connection.
        self._serial = threading.Lock() if str(url).startswith("sqlite") else None
        if str(url).startswith("sqlite"):
            # In-memory SQLite (used by tests only) lives in one connection.
            kwargs = {"poolclass": StaticPool, "connect_args": {"check_same_thread": False}}
        else:
            # Fail in 3 seconds instead of hanging when Postgres is not running.
            kwargs = {"connect_args": {"connect_timeout": 3}, "pool_pre_ping": True}
        self.engine: Engine = create_engine(url, **kwargs)
        self._sessions = sessionmaker(self.engine, expire_on_commit=False)
        self._schema_ready = False
        self._schema_lock = threading.Lock()

    @staticmethod
    def _describe(url: URL | str) -> str:
        """Address for messages. Never includes the password."""
        if isinstance(url, str):
            return url.split("@")[-1] if "@" in url else url
        return f"{url.host}:{url.port}/{url.database}"

    def ensure_schema(self) -> None:
        """Create any missing tables. Safe to call again and again.

        It runs before the first use, so the backend can start before Postgres
        does and still heal itself once Postgres is up.
        """
        if self._schema_ready:
            return
        with self._schema_lock:
            if not self._schema_ready:
                Base.metadata.create_all(self.engine)
                self._add_missing_columns()
                self._schema_ready = True
                log.info("Database tables are ready (%s).", self.description)

    # Columns added after a table first shipped: (table, column, SQL type).
    # create_all() creates missing TABLES but never alters existing ones, so a
    # database made by an earlier phase gets these added here, once.
    LATER_COLUMNS = [
        ("incidents", "target", "VARCHAR(64)"),
        ("predictions", "target", "VARCHAR(64)"),
        ("predicted_incidents", "target", "VARCHAR(64)"),
    ]

    def _add_missing_columns(self) -> None:
        inspector = inspect(self.engine)
        with self.engine.begin() as conn:
            for table, column, sql_type in self.LATER_COLUMNS:
                existing = {c["name"] for c in inspector.get_columns(table)}
                if column not in existing:
                    conn.execute(text(f"ALTER TABLE {table} ADD COLUMN {column} {sql_type}"))
                    log.info("Added column %s.%s (database from an earlier phase).", table, column)

    def _work(self, fn: Callable[[Session], T]) -> T:
        if self._serial is None:
            return self._unit(fn)
        with self._serial:
            return self._unit(fn)

    def _unit(self, fn: Callable[[Session], T]) -> T:
        try:
            self.ensure_schema()
            with self._sessions.begin() as session:  # commits, or rolls back on error
                return fn(session)
        except IntegrityError as exc:
            # A unique rule refused the write, e.g. a second active remediation
            # for the same incident. The database did its job: say so plainly.
            raise DatabaseError(
                "The database refused a duplicate row.",
                "Another request did the same thing first; reload to see it.",
                code="conflict",
            ) from exc
        except SQLAlchemyError as exc:
            raise DatabaseError(
                f"Cannot use the database at {self.description}.",
                "Start it with: docker compose up -d postgres  "
                "(check the port and password in .env)",
            ) from exc

    async def run(self, fn: Callable[[Session], T]) -> T:
        """Run `fn(session)` as one transaction, without blocking the event loop."""
        return await asyncio.to_thread(self._work, fn)

    async def ping(self) -> None:
        """Raise DatabaseError if the database cannot be used."""
        # A session connects lazily, so an empty one proves nothing. Run a query.
        await self.run(lambda session: session.execute(text("SELECT 1")))

    def close(self) -> None:
        self.engine.dispose()
