# import
from typing import Any
import asyncpg
from .background import func_background_run
from .client import func_client_check
from .postgres_connection import func_postgres_conn
from .postgres_crud import func_postgres_row_count
from .postgres_crud import func_postgres_table_check
from .postgres_query import func_postgres_identifier_check

# function
async def func_postgres_delete_all(*, client_postgres: asyncpg.Pool | None, client_postgres_conn: asyncpg.Connection | None = None, cache_postgres_schema: dict = None, table: str, ownership_column: str, user_id: int, limit: int = 5000) -> dict:
    """Delete records in a table matching an ownership column for a user in safe batches."""
    if client_postgres_conn is None: func_client_check(client=client_postgres, name="postgres")
    func_postgres_table_check(table=table, cache_postgres_schema=cache_postgres_schema)
    func_postgres_identifier_check(name=ownership_column)
    schema = (cache_postgres_schema or {}).get(table, {})
    if schema and ownership_column not in schema: raise Exception(f"table '{table}' lacks required '{ownership_column}' column")
    id_col = '"id"' if (not schema or "id" in schema) else "ctid"
    batch_limit = limit if limit and limit > 0 else 5000
    sql = f'WITH to_delete AS (SELECT {id_col} FROM "{table}" WHERE "{ownership_column}"=$1 LIMIT $2) DELETE FROM "{table}" WHERE {id_col} IN (SELECT {id_col} FROM to_delete)'  # noqa: S608 - identifiers pattern-checked and quoted, values bound as $n
    async with func_postgres_conn(client_postgres=client_postgres, client_postgres_conn=client_postgres_conn) as conn:
        deleted_count = func_postgres_row_count(status=await conn.execute(sql, user_id, batch_limit))
        has_more = deleted_count >= batch_limit and bool(await conn.fetchval(f'SELECT EXISTS(SELECT 1 FROM "{table}" WHERE "{ownership_column}"=$1 LIMIT 1)', user_id))  # noqa: S608 - identifiers pattern-checked and quoted, values bound as $n
    return {"deleted_count": deleted_count, "has_more": has_more}

def func_postgres_mark_read(*, app_state: Any, client_postgres: asyncpg.Pool | None, table: str, ownership_column: str, user_id: int, ids: list) -> None:
    """Schedule a non-blocking read_at update for fetched objects owned by a user (func_background_run: tracked, so shutdown waits for it); a failure is counted under mark_read (monitor's App tab)."""
    if not ids: return
    for identifier in (table, ownership_column): func_postgres_identifier_check(name=identifier)
    read_ids = list(dict.fromkeys(int(obj_id) for obj_id in ids if obj_id is not None))
    if not read_ids: return
    async def update_read_at():
        async with client_postgres.acquire() as conn:
            await conn.execute(f'UPDATE "{table}" SET read_at=now() WHERE "{ownership_column}"=$1 AND "id"=ANY($2::bigint[]) AND read_at IS NULL', user_id, read_ids)  # noqa: S608 - identifiers pattern-checked and quoted, values bound as $n
    func_background_run(app_state=app_state, coroutine=update_read_at(), key="mark_read")
