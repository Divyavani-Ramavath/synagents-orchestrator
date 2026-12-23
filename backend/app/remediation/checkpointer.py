"""Where paused approval workflows are stored: PostgreSQL.

LangGraph's interrupt() pauses a workflow and saves its state through a
"checkpointer". With the PostgreSQL checkpointer, that state is a row in the
same database as everything else, so a pending approval survives a backend
restart: after the restart, Approve resumes the SAME workflow from the saved
point.

Why a small wrapper instead of LangGraph's AsyncPostgresSaver: the async
saver needs psycopg's async mode, which does not work with the event loop
that uvicorn uses on Windows (ProactorEventLoop). So we use the normal
PostgresSaver and run each of its calls in a worker thread - the same thing
Database.run() does for every other query in this project.

The tables (checkpoints, checkpoint_writes, checkpoint_blobs,
checkpoint_migrations) are created by LangGraph's own setup() the first time
it is used, so the backend can start before PostgreSQL and heal itself later.
"""

import asyncio
import logging
import threading
from collections.abc import AsyncIterator, Sequence
from typing import Any

from langgraph.checkpoint.base import BaseCheckpointSaver
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.checkpoint.postgres import PostgresSaver
from psycopg.conninfo import make_conninfo
from psycopg.rows import dict_row
from psycopg_pool import ConnectionPool
from sqlalchemy.engine import URL, make_url

log = logging.getLogger(__name__)


class ThreadedPostgresSaver(PostgresSaver):
    """PostgresSaver whose async methods run the sync ones in a worker thread."""

    def __init__(self, pool: ConnectionPool):
        super().__init__(pool)
        self._pool = pool
        self._ready = False
        self._ready_lock = threading.Lock()

    def _ensure_ready(self) -> None:
        """Open the pool and create the tables on first use (retried until it works)."""
        if self._ready:
            return
        with self._ready_lock:
            if not self._ready:
                self._pool.open(wait=False)
                self.setup()
                self._ready = True
                log.info("LangGraph checkpoint tables are ready in PostgreSQL.")

    async def _call(self, fn, *args, **kwargs):
        def work():
            self._ensure_ready()
            return fn(*args, **kwargs)
        return await asyncio.to_thread(work)

    async def aget_tuple(self, config):
        return await self._call(self.get_tuple, config)

    async def alist(self, config, *, filter=None, before=None, limit=None) -> AsyncIterator:
        items = await self._call(
            lambda: list(self.list(config, filter=filter, before=before, limit=limit))
        )
        for item in items:
            yield item

    async def aput(self, config, checkpoint, metadata, new_versions):
        return await self._call(self.put, config, checkpoint, metadata, new_versions)

    async def aput_writes(self, config, writes: Sequence[tuple[str, Any]], task_id: str,
                          task_path: str = "") -> None:
        return await self._call(self.put_writes, config, writes, task_id, task_path)

    async def adelete_thread(self, thread_id: str) -> None:
        return await self._call(self.delete_thread, thread_id)

    def close(self) -> None:
        self._pool.close()


def make_checkpointer(database_url: URL | str) -> BaseCheckpointSaver:
    """PostgreSQL in the real app. In-memory only for SQLite (the tests)."""
    url = make_url(database_url) if isinstance(database_url, str) else database_url
    if url.get_backend_name() != "postgresql":
        log.warning("Not PostgreSQL: pending approvals will NOT survive a restart.")
        return InMemorySaver()
    conninfo = make_conninfo(
        host=url.host, port=url.port, user=url.username, password=url.password,
        dbname=url.database, connect_timeout=3,
    )
    pool = ConnectionPool(
        conninfo, min_size=1, max_size=4, open=False, timeout=5,
        # The settings LangGraph's PostgresSaver requires.
        kwargs={"autocommit": True, "prepare_threshold": 0, "row_factory": dict_row},
    )
    return ThreadedPostgresSaver(pool)
