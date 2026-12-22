"""Connection handling. Turns low-level database failures into clear errors."""

import asyncio
import logging
import threading
from typing import Callable, TypeVar

from sqlalchemy import create_engine, text
from sqlalchemy.engine import URL, Engine
from sqlalchemy.exc import SQLAlchemyError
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
                self._schema_ready = True
                log.info("Database tables are ready (%s).", self.description)

    def _work(self, fn: Callable[[Session], T]) -> T:
        try:
            self.ensure_schema()
            with self._sessions.begin() as session:  # commits, or rolls back on error
                return fn(session)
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
