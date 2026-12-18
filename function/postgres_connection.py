# import
import asyncio
import contextlib
from contextlib import asynccontextmanager
from typing import Any
import asyncpg
from .client import func_client_check

# function
class _ConnHeld:
    """func_postgres_conn's context for a connection the caller already holds: yields it and releases nothing."""
    __slots__ = ("conn",)
    def __init__(self, conn): self.conn = conn
    async def __aenter__(self): return self.conn
    async def __aexit__(self, *exc_info): return False

def func_postgres_conn(*, client_postgres: asyncpg.Pool | None, client_postgres_conn: asyncpg.Connection | None = None) -> Any:
    """`async with` a connection: the caller's client_postgres_conn (e.g. inside its own transaction), else one borrowed from client_postgres for the block; 500 when neither is set."""
    if client_postgres_conn is not None: return _ConnHeld(client_postgres_conn)
    return func_client_check(client=client_postgres, name="postgres").acquire()

def func_postgres_transaction_if(*, conn: asyncpg.Connection, is_needed: bool) -> Any:
    """`async with` a transaction when several statements must succeed together (is_needed) and conn is in none yet; else nothing: one statement is all-or-nothing by itself, and BEGIN/COMMIT cost two round trips."""
    return conn.transaction() if is_needed and not conn.is_in_transaction() else contextlib.nullcontext()

POSTGRES_RESET_TASKS = set()    # resets running after their request answered; kept so they are not garbage collected

async def func_postgres_reset_release(*, acquire_context, conn) -> None:
    """Reset a borrowed connection's session (rolls back an open transaction, RESET ALL, UNLISTEN, unlocks), close it when that fails, then give it back to the pool (leaving its acquire context)."""
    try: await conn.reset(timeout=5)
    except Exception: conn.terminate()
    finally: await acquire_context.__aexit__(None, None, None)

@asynccontextmanager
async def func_postgres_acquire_clean(*, client_postgres: asyncpg.Pool):
    """Borrow a pool connection for SQL someone typed (query runners, exports): its session (SET, SET ROLE, advisory locks, LISTEN) is reset before it goes back, and a connection that cannot be reset is closed.
    The reset runs in the background once the caller is done, so the response does not wait for its round trip; the pool gets the connection back only when it is clean."""
    acquire_context = client_postgres.acquire()
    conn = await acquire_context.__aenter__()
    try: yield conn
    finally:
        task = asyncio.create_task(func_postgres_reset_release(acquire_context=acquire_context, conn=conn))
        POSTGRES_RESET_TASKS.add(task)
        task.add_done_callback(POSTGRES_RESET_TASKS.discard)

ADVISORY_LOCK_NAMESPACE = 1096044365    # the first key of Atom's pg_advisory_lock(namespace, lock_id): lock ids are free for a project's own sections
ADVISORY_LOCK_SCHEMA_INIT = 3    # startup's schema init (and script.postgres_schema_plan --apply): one worker at a time

@asynccontextmanager
async def func_postgres_advisory_lock(*, client_postgres: asyncpg.Pool, lock_id: int):
    """Hold a session advisory lock so only one app worker runs the block at a time; others wait their turn."""
    async with client_postgres.acquire(timeout=30) as conn:
        await conn.execute("SELECT pg_advisory_lock($1, $2)", ADVISORY_LOCK_NAMESPACE, lock_id)
        try: yield
        finally:
            try: await conn.execute("SELECT pg_advisory_unlock($1, $2)", ADVISORY_LOCK_NAMESPACE, lock_id, timeout=5)
            except Exception: conn.terminate()    # pools skip the reset query, so a lock that cannot be released ends with its session
