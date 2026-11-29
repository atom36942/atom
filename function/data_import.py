# import
import csv
import io
from typing import Any
import asyncpg
from starlette.datastructures import State
from .middleware import func_api_error
from .object import func_object_access

# function
BATCH_ROWS = 5000    # CSV rows read and written per batch, so memory stays flat at any file size

async def func_mongodb_import(*, client_mongodb: Any, mode: str, database: str, table: str, file: Any) -> str:
    """Imports, updates, or deletes records in MongoDB from a CSV upload file in batches."""
    from pymongo import UpdateOne
    from pymongo import DeleteOne
    if not client_mongodb: raise func_api_error(message="mongodb client not initialized", status_code=500)
    count = 0
    collection = client_mongodb[database][table]
    def _mongodb_import_id(item, mode_name):
        if "id" not in item and "_id" not in item: raise Exception(f"CSV format error: MongoDB {mode_name} requires 'id' or '_id' column")
        oid = item.get("id") or item.get("_id")
        if not oid: raise Exception(f"CSV format error: MongoDB {mode_name} requires non-empty 'id' or '_id'")
        return oid
    async for ol in func_api_file_to_chunks(upload_file=file, chunk_size=BATCH_ROWS):
        if not ol: continue
        if mode == "create":
            await collection.insert_many(ol)
        elif mode == "update":
            operations = []
            for item in ol:
                oid = _mongodb_import_id(item, mode)
                item = dict(item)
                item.pop("id", None); item.pop("_id", None)
                operations.append(UpdateOne({"_id": oid}, {"$set": item}))
            await collection.bulk_write(operations, ordered=True)
        elif mode == "delete":
            operations = [DeleteOne({"_id": _mongodb_import_id(item, mode)}) for item in ol]
            await collection.bulk_write(operations, ordered=True)
        count += len(ol)
    return f"{count} rows processed"

async def func_postgres_import(*, app_state: State, mode: str, table: str, file: Any, client_postgres: asyncpg.Pool | None = None, cache_postgres_schema: dict = None, user_id: int | None = None, connection: str | None = None) -> str:
    """Imports, updates, or deletes records in PostgreSQL from a CSV upload file in batches, all in one transaction.
    Columns admin may not write (the audit columns Atom sets and write_blocked admin) in the CSV are refused (func_object_access); the importing admin (user_id) is set as created_by_id on created rows and updated_by_id on updated rows, when the table has that column."""
    client_postgres = client_postgres or app_state.client_postgres_dict.get("master")
    cache_postgres_schema = cache_postgres_schema if cache_postgres_schema is not None else app_state.cache_postgres_schema_dict.get("master", {})
    if not client_postgres: raise func_api_error(message="postgres client not initialized", status_code=500)
    count = 0
    async with client_postgres.acquire() as conn:
        async with conn.transaction():
            async for ol in func_api_file_to_chunks(upload_file=file, chunk_size=BATCH_ROWS):
                if not ol: continue
                if mode in ("update", "delete") and any("id" not in obj for obj in ol): raise Exception(f"CSV format error: Postgres {mode} requires 'id' column")
                if mode in ("create", "update"): func_object_access(app_state=app_state, connection=connection, table=table, group="admin", action=mode, obj_list=ol)
                if (audit := {"create": "created_by_id", "update": "updated_by_id"}.get(mode)) and user_id is not None and audit in cache_postgres_schema.get(table, {}): ol = [{**obj, audit: user_id} for obj in ol]
                if mode == "create":
                    await app_state.func_postgres_create(client_postgres=client_postgres, client_postgres_conn=conn, client_password_hasher=app_state.client_password_hasher, cache_postgres_schema=cache_postgres_schema, buffer_postgres=app_state.buffer_postgres_create, column_regex=app_state.func_column_regex(app_state=app_state, table=table, connection=connection), buffer_limit=app_state.func_buffer_limit(app_state=app_state, table=table, connection=connection), mode="now", table=table, obj_list=ol)
                elif mode == "update":
                    await app_state.func_postgres_update(client_postgres=client_postgres, client_postgres_conn=conn, client_password_hasher=app_state.client_password_hasher, cache_postgres_schema=cache_postgres_schema, column_regex=app_state.func_column_regex(app_state=app_state, table=table, connection=connection), table=table, obj_list=ol, created_by_id=None)
                elif mode == "delete":
                    await app_state.func_postgres_delete(client_postgres=client_postgres, client_postgres_conn=conn, cache_postgres_schema=cache_postgres_schema, table=table, ids=[obj["id"] for obj in ol], created_by_id=None)
                count += len(ol)
    return f"{count} rows processed"

async def func_api_file_to_chunks(*, upload_file: Any, chunk_size: int):
    """Generator: reads an uploaded CSV file in chunks and yields lists of dictionaries."""
    is_wrapped_upload = hasattr(upload_file, "file")
    if is_wrapped_upload:
        await upload_file.seek(0)
        f = io.TextIOWrapper(upload_file.file, encoding="utf-8", newline="")
    else:
        content = await upload_file.read()
        f = io.StringIO(content.decode("utf-8"))
    chunk = []
    try:
        reader = csv.DictReader(f)
        for row in reader:
            chunk.append(row)
            if len(chunk) >= chunk_size:
                yield chunk
                chunk = []
        if chunk: yield chunk
    finally:
        if is_wrapped_upload: f.detach()
