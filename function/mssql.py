# import
import asyncio
import re
from typing import Any
from collections.abc import AsyncIterator
from .client import func_client_check
from .export import CURSOR_ROWS
from .export import func_export_csv_stream
from .export import func_export_limit_check
from .export import func_export_stream_started
from .query_runner import func_query_runner_is_read_sql
from .query_runner import func_query_runner_read_sql_check

# function
def func_mssql_read_sql_check(*, sql: str) -> str:
    """func_query_runner_read_sql_check, and no write or batch keyword anywhere: defense in depth, since the database login must also have read-only grants."""
    sql = func_query_runner_read_sql_check(sql=sql)
    if re.search(r"\b(insert|update|delete|merge|drop|alter|create|truncate|exec|execute|into|grant|revoke|deny|backup|restore|dbcc|set|use|waitfor|shutdown|kill|reconfigure|openrowset|opendatasource|openquery)\b", sql, re.IGNORECASE):
        raise Exception("read mode restricted")
    return sql

MSSQL_ATTEMPTS = 3    # a dropped connection (08S01) is tried this many times in all

async def func_mssql_retry_wait(*, error: Exception, attempt: int) -> bool:
    """Whether an MSSQL call that failed on attempt (0-based) is tried again: only a dropped connection (08S01) with attempts left, after 0.5 s."""
    if "08S01" not in str(error) or attempt >= MSSQL_ATTEMPTS - 1: return False
    await asyncio.sleep(0.5)
    return True

async def func_mssql_run(*, client_mssql: Any, run: Any) -> Any:
    """Run await run(conn) on a pooled MSSQL connection, again on a fresh one after a dropped connection (func_mssql_retry_wait)."""
    for attempt in range(MSSQL_ATTEMPTS):
        try:
            async with client_mssql.acquire() as conn: return await run(conn)
        except Exception as e:
            if await func_mssql_retry_wait(error=e, attempt=attempt): continue
            raise

async def func_mssql_query_runner_read(*, client_mssql: Any, config_query_runner_rows_max: int, sql: str) -> list:
    """Runs a read-only MSSQL query and returns matching records up to the configured limit."""
    func_client_check(client=client_mssql, name="MSSQL")
    sql = func_mssql_read_sql_check(sql=sql)
    limit = config_query_runner_rows_max
    async def run(conn):
        cursor = await conn.cursor()
        await cursor.execute(sql)
        columns = [column[0] for column in cursor.description]
        result = []
        while len(result) < limit:
            rows = await cursor.fetchmany(min(500, limit - len(result)))
            if not rows: break
            result.extend(dict(zip(columns, row, strict=True)) for row in rows)
        return result
    return await func_mssql_run(client_mssql=client_mssql, run=run)

async def func_mssql_query_runner_write(*, client_mssql: Any, sql: str) -> str:
    """Runs a write SQL query against the MSSQL instance and commits the transaction."""
    func_client_check(client=client_mssql, name="MSSQL")
    if func_query_runner_is_read_sql(sql=sql): raise Exception("read SQL must use /admin/mssql-query-runner-read")
    async def run(conn):
        cursor = await conn.cursor()
        await cursor.execute(sql)
        await conn.commit()
        return "done"
    return await func_mssql_run(client_mssql=client_mssql, run=run)

async def func_mssql_export(*, client_mssql: Any, config_export_rows_max: int, sql: str, limit: int | None = None) -> AsyncIterator[str]:
    """Every MSSQL CSV export: one read-only SELECT/WITH, at most config_export_rows_max rows, fetched in batches and streamed through func_export_csv_stream; a dropped connection (08S01) is retried until the first row goes out."""
    func_client_check(client=client_mssql, name="MSSQL")
    limit = func_export_limit_check(config_export_rows_max=config_export_rows_max, limit=limit)
    sql = func_mssql_read_sql_check(sql=sql)
    async def chunks():
        for attempt in range(MSSQL_ATTEMPTS):
            sent = False
            try:
                async with client_mssql.acquire() as conn:
                    cursor = await conn.cursor()
                    await cursor.execute(sql)
                    async def batches(cursor=cursor):
                        count = 0
                        while count < limit:
                            batch = await cursor.fetchmany(min(CURSOR_ROWS, limit - count))
                            if not batch: return
                            count += len(batch)
                            yield batch
                    async for chunk in func_export_csv_stream(batches=batches(), columns=[column[0] for column in cursor.description]):
                        sent = True
                        yield chunk
                return
            except Exception as e:
                if not sent and await func_mssql_retry_wait(error=e, attempt=attempt): continue
                raise
    return await func_export_stream_started(chunks=chunks())
