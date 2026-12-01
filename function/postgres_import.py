# import
from typing import Any
import asyncpg
from starlette.datastructures import State
from .client import func_client_check
from .object import func_object_access
from .object import func_object_deleted_at_stamp
from .postgres_crud import func_postgres_create
from .postgres_crud import func_postgres_delete
from .postgres_crud import func_postgres_update
from .postgres_schema import func_postgres_buffer_limit_read
from .postgres_schema import func_postgres_column_regex_read
from .request import CSV_BATCH_ROWS
from .request import func_request_csv_chunks_read

# function
async def func_postgres_import(*, app_state: State, mode: str, table: str, file: Any, client_postgres: asyncpg.Pool | None = None, cache_postgres_schema: dict = None, user_id: int | None = None, connection: str | None = None) -> str:
    """Imports, updates, or deletes records in PostgreSQL from a CSV upload file in batches, all in one transaction.
    Columns admin may not write (the audit columns Atom sets and write_blocked admin) in the CSV are refused (func_object_access); the importing admin (user_id) is set as created_by_id on created rows and updated_by_id on updated rows, when the table has that column."""
    client_postgres = client_postgres or app_state.client_postgres_dict.get("master")
    cache_postgres_schema = cache_postgres_schema if cache_postgres_schema is not None else app_state.cache_postgres_schema_dict.get("master", {})
    func_client_check(client=client_postgres, name="postgres")
    count = 0
    async with client_postgres.acquire() as conn:
        async with conn.transaction():
            async for ol in func_request_csv_chunks_read(upload_file=file, chunk_size=CSV_BATCH_ROWS):
                if not ol: continue
                if mode in ("update", "delete") and any("id" not in obj for obj in ol): raise Exception(f"CSV format error: Postgres {mode} requires 'id' column")
                if mode in ("create", "update"): func_object_access(app_state=app_state, connection=connection, table=table, group="admin", action=mode, obj_list=ol)
                if (audit := {"create": "created_by_id", "update": "updated_by_id"}.get(mode)) and user_id is not None and audit in cache_postgres_schema.get(table, {}): ol = [{**obj, audit: user_id} for obj in ol]
                if mode == "update": ol = await func_object_deleted_at_stamp(client_postgres=None, client_postgres_conn=conn, cache_postgres_schema=cache_postgres_schema, table=table, obj_list=ol, user_id=user_id)    # a deleted_at column soft deletes (any value) or restores (empty)
                if mode == "create":
                    await func_postgres_create(client_postgres=client_postgres, client_postgres_conn=conn, client_password_hasher=app_state.client_password_hasher, cache_postgres_schema=cache_postgres_schema, buffer_postgres=app_state.buffer_postgres_create, column_regex=func_postgres_column_regex_read(app_state=app_state, table=table, connection=connection), buffer_limit=func_postgres_buffer_limit_read(app_state=app_state, table=table, connection=connection), mode="now", table=table, obj_list=ol)
                elif mode == "update":
                    await func_postgres_update(client_postgres=client_postgres, client_postgres_conn=conn, client_password_hasher=app_state.client_password_hasher, cache_postgres_schema=cache_postgres_schema, column_regex=func_postgres_column_regex_read(app_state=app_state, table=table, connection=connection), table=table, obj_list=ol, created_by_id=None)
                elif mode == "delete":
                    await func_postgres_delete(client_postgres=client_postgres, client_postgres_conn=conn, cache_postgres_schema=cache_postgres_schema, table=table, ids=[obj["id"] for obj in ol], created_by_id=None)
                count += len(ol)
    return f"{count} rows processed"
