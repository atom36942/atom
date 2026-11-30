# import
from collections.abc import AsyncIterator
import asyncpg
from .client import func_client_check
from .export import CURSOR_ROWS
from .export import func_export_csv_stream
from .export import func_export_limit_check
from .export import func_export_stream_started
from .postgres_connection import func_postgres_acquire_clean
from .postgres_crud import func_postgres_read_sql
from .query_runner import func_query_runner_read_sql_check

# function
async def func_postgres_export(*, client_postgres: asyncpg.Pool | None, config_export_rows_max: int, sql: str, limit: int | None = None, values: list | tuple = (), timeout_sec: int = 60) -> AsyncIterator[str]:
    """Every PostgreSQL CSV export (Atom's and a project's): one SELECT/WITH (values bound as $1, $2), at most limit rows (a user's choice, default and maximum config_export_rows_max), read with a cursor in a read-only transaction (timeout_sec per fetch, and as the longest wait for a slow reader between fetches) and streamed through func_export_csv_stream; no count, no OFFSET. The header is the query's column names, the values as stored."""
    func_client_check(client=client_postgres, name="postgres")
    limit = func_export_limit_check(config_export_rows_max=config_export_rows_max, limit=limit)
    sql = func_query_runner_read_sql_check(sql=sql)
    async def chunks():
        async with func_postgres_acquire_clean(client_postgres=client_postgres) as conn:
            async with conn.transaction(readonly=True):
                await conn.execute(f"SET LOCAL statement_timeout = '{int(timeout_sec) * 1000}ms'; SET LOCAL idle_in_transaction_session_timeout = '{int(timeout_sec) * 1000}ms'")    # one round trip; the idle limit ends a download whose client stopped reading, which would otherwise hold a pool connection
                statement = await conn.prepare(f"SELECT * FROM ({sql}\n) AS export_query LIMIT ${len(values) + 1}")  # noqa: S608 - one read-only statement; the caller's values are bound
                async def batches():
                    cursor = await statement.cursor(*values, limit, timeout=timeout_sec)
                    while True:
                        batch = await cursor.fetch(CURSOR_ROWS, timeout=timeout_sec)
                        if not batch: return
                        yield batch
                        del batch    # one batch in memory at a time
                async for chunk in func_export_csv_stream(batches=batches(), columns=[attribute.name for attribute in statement.get_attributes()]): yield chunk
    return await func_export_stream_started(chunks=chunks())

async def func_postgres_read_export(*, client_postgres: asyncpg.Pool | None, cache_postgres_schema: dict, config_export_rows_max: int, table: str, filter: list, order: str, column: str, read_blocked: list = None, limit: int | None = None) -> AsyncIterator[str]:
    """A table as CSV through func_postgres_export, with every read rule of func_postgres_read (blocked columns, filters, order); "*" means every column a reader may see (func_postgres_read_sql lists them)."""
    sql, values, _ = await func_postgres_read_sql(cache_postgres_schema=cache_postgres_schema, table=table, filter=filter, order=order, column=column, read_blocked=read_blocked, is_rank_selected=False)
    return await func_postgres_export(client_postgres=client_postgres, config_export_rows_max=config_export_rows_max, sql=sql, values=values, limit=limit)
