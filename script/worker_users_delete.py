# type: continuous

# command: venv/bin/python -m script.worker_users_delete

# info: Permanently hard-deletes soft-deleted user data and its storage files after the data retention window expires.
# - every POLL_INTERVAL_SEC: claim and run pending log_users_delete tasks
# - every PURGE_INTERVAL_SEC (and at start): re-read the owned tables, then purge rows past the retention window

# import
import asyncio
import sys
import time
import asyncpg
from function import func_client_postgres
from function import func_config_read
from function import func_postgres_table_rule_dict
from function import func_client_azure_blob
from function import func_client_aws_close
from function import func_client_aws
from function import func_blob_objects_delete
from function import func_blob_url_parse
from function import func_postgres_ident
from function import func_postgres_schema_tables_read
from function import func_postgres_row_count

# config
config = func_config_read()    # config.py, config_extend.py and .env, as the app reads them
config_aws_access_key_id = config.get("config_aws_access_key_id")
config_aws_secret_access_key = config.get("config_aws_secret_access_key")
config_azure_account_key = config.get("config_azure_account_key")
config_azure_account_name = config.get("config_azure_account_name")
config_aws_s3_region_name = config.get("config_aws_s3_region_name")
config_postgres_url_master = (config.get("config_postgres_url_dict") or {}).get("master")
config_postgres_schema_master = config.get("config_postgres_schema_master") or {}
config_retention_day_user_soft_deleted = config["config_retention_day_user_soft_deleted"]

# setting
USERS_DELETE_BATCH_LIMIT = 100
WORKER_RETRY_DELAY_SEC = [60, 300, 900, 3600, 21600]
BLOB_PURGE_BATCH_LIMIT = 5000
BLOB_PURGE_AZURE_CONCURRENCY = 256
POLL_INTERVAL_SEC = 5
PURGE_INTERVAL_SEC = 3600    # a 30-day window needs no 5-second purge: idle, each purge is a catalog read and one DELETE probe per owned table

# logic
def retry_delay_sec(*, retry_count: int) -> int:
    return WORKER_RETRY_DELAY_SEC[min(max(retry_count, 0), len(WORKER_RETRY_DELAY_SEC) - 1)]

async def storage_client_open(*, aws_region: str, aws_key_id: str, aws_secret: str, azure_name: str, azure_key: str) -> dict:
    clients = {"s3": None, "azure": None}
    if aws_region: clients["s3"] = await func_client_aws(service="s3", region_name=aws_region, aws_access_key_id=aws_key_id, aws_secret_access_key=aws_secret)
    if azure_name and azure_key: clients["azure"] = func_client_azure_blob(account_name=azure_name, account_key=azure_key)
    return clients

def owned_table_list(*, schema: dict, table_include: set, ownership_column: dict) -> list:
    """(table, ownership columns, has is_protected) for every table a user's rows can be soft-deleted in: only tables of config_postgres_schema_master, never users or log_users_delete.
    ownership_column: {table: [columns]}, each table's delete owners (created_by_id, plus its columns whose ownership lists delete)."""
    tables = []
    for table, columns in schema.items():
        if table not in table_include: continue
        ownership_columns = [col for col in ownership_column.get(table) or [] if col in columns]
        if "deleted_at" not in columns or not ownership_columns: continue
        tables.append((table, ownership_columns, "is_protected" in columns))
    return tables

async def task_claim(*, conn: asyncpg.Connection, batch_limit: int) -> list:
    return await conn.fetch("WITH claim AS (SELECT id FROM log_users_delete WHERE (worker_status IS NULL OR worker_status IN (1, 3)) AND (worker_next_retry_at <= NOW() OR worker_next_retry_at IS NULL) ORDER BY created_at, id LIMIT $1 FOR UPDATE SKIP LOCKED) UPDATE log_users_delete l SET worker_status = 1, worker_next_retry_at = NOW() + INTERVAL '15 minutes' FROM claim WHERE l.id = claim.id RETURNING l.id, l.user_id, l.type, l.worker_retry_count", batch_limit)

async def task_complete(*, conn: asyncpg.Connection, task_id: int) -> None:
    await conn.execute("UPDATE log_users_delete SET worker_status = 2, worker_processed_at = NOW(), worker_last_error = NULL WHERE id = $1", task_id)

async def task_fail(*, conn: asyncpg.Connection, task_id: int, retry_count: int, error: Exception) -> None:
    if retry_count >= len(WORKER_RETRY_DELAY_SEC):
        await conn.execute("UPDATE log_users_delete SET worker_status = 4, worker_retry_count = worker_retry_count + 1, worker_last_error = $2 WHERE id = $1", task_id, str(error)[:5000])
    else:
        await conn.execute("UPDATE log_users_delete SET worker_status = 3, worker_retry_count = worker_retry_count + 1, worker_next_retry_at = NOW() + ($2 * INTERVAL '1 second'), worker_last_error = $3 WHERE id = $1", task_id, retry_delay_sec(retry_count=retry_count), str(error)[:5000])

async def deleted_at_set(*, conn: asyncpg.Connection, table: str, ownership_columns: list, has_is_protected: bool, user_id: int, value_sql: str, require_null: bool) -> int:
    table_sql = func_postgres_ident(parts=[table])
    owner_where = " OR ".join(f"{func_postgres_ident(parts=[col])} = $1" for col in ownership_columns)
    protected_where = ' AND ("is_protected" IS NULL OR "is_protected" IS FALSE)' if has_is_protected else ""
    null_where = ' AND "deleted_at" IS NULL' if require_null else ' AND "deleted_at" IS NOT NULL'
    result = await conn.execute(f'UPDATE {table_sql} SET "deleted_at" = {value_sql} WHERE ({owner_where}) {null_where} {protected_where}', user_id)  # noqa: S608 - identifiers quoted by func_postgres_ident, value is NOW() or NULL
    return func_postgres_row_count(status=result)

async def task_process(*, conn: asyncpg.Connection, task: asyncpg.Record, owned_tables: list) -> None:
    """Type 1 and 3 soft-delete the user's rows, type 2 restores them."""
    if task["type"] not in (1, 2, 3): raise Exception(f"invalid log_users_delete type: {task['type']}")
    value_sql, require_null = ("NULL", False) if task["type"] == 2 else ("NOW()", True)
    for table, ownership_columns, has_is_protected in owned_tables:
        await deleted_at_set(conn=conn, table=table, ownership_columns=ownership_columns, has_is_protected=has_is_protected, user_id=task["user_id"], value_sql=value_sql, require_null=require_null)

async def retained_row_purge(*, conn: asyncpg.Connection, table: str, has_is_protected: bool, retention_day: int) -> int:
    table_sql = func_postgres_ident(parts=[table])
    protected_where = ' AND ("is_protected" IS NULL OR "is_protected" IS FALSE)' if has_is_protected else ""
    result = await conn.execute(f'DELETE FROM {table_sql} WHERE ctid IN (SELECT ctid FROM {table_sql} WHERE "deleted_at" < NOW() - ($1 * INTERVAL \'1 day\') {protected_where} LIMIT 5000)', retention_day)  # noqa: S608 - identifiers quoted by func_postgres_ident
    return func_postgres_row_count(status=result)

async def retained_owned_row_purge(*, conn: asyncpg.Connection, owned_tables: list, retention_day: int) -> int:
    total_deleted = 0
    for table, _ownership_columns, has_is_protected in owned_tables:
        if table == "blob": continue
        while (deleted_count := await retained_row_purge(conn=conn, table=table, has_is_protected=has_is_protected, retention_day=retention_day)):
            total_deleted += deleted_count
            await asyncio.sleep(0.05)
    return total_deleted

async def blob_storage_delete(*, rows: list, clients: dict) -> None:
    objects = {}
    for row in rows:
        if not (location := func_blob_url_parse(service=row["service"], url=row["file_url"])): raise Exception(f"invalid {row['service']} blob url: {row['file_url']}")
        objects.setdefault(row["service"], []).append(location)
    for service, service_objects in objects.items(): await func_blob_objects_delete(client_s3=clients["s3"], client_azure_blob=clients["azure"], service=service, objects=service_objects, azure_concurrency=BLOB_PURGE_AZURE_CONCURRENCY)

async def retained_blob_row_purge(*, conn: asyncpg.Connection, clients: dict, retention_day: int) -> int:
    """Deletes the stored file first, then its blob row, so no file is left without a row pointing at it."""
    total_deleted = 0
    while (rows := await conn.fetch('SELECT id, service, file_url FROM "blob" WHERE "deleted_at" < NOW() - ($1 * INTERVAL \'1 day\') LIMIT $2', retention_day, BLOB_PURGE_BATCH_LIMIT)):
        await blob_storage_delete(rows=rows, clients=clients)
        result = await conn.execute('DELETE FROM "blob" WHERE id = ANY($1::bigint[]) AND "deleted_at" < NOW() - ($2 * INTERVAL \'1 day\')', [row["id"] for row in rows], retention_day)
        deleted_count = func_postgres_row_count(status=result)
        if not deleted_count: break
        total_deleted += deleted_count
        await asyncio.sleep(0.05)
    return total_deleted

async def owned_tables_read(*, pool, table_include: set, ownership_column: dict) -> list:
    """owned_table_list from the live catalog (one information_schema read)."""
    async with pool.acquire() as conn: return owned_table_list(schema=await func_postgres_schema_tables_read(conn=conn), table_include=table_include, ownership_column=ownership_column)

async def retained_purge(*, pool, clients: dict, owned_tables: list, retention_day: int) -> int:
    """Purges rows (and blob files) past the retention window; returns the rows deleted."""
    async with pool.acquire() as conn:
        purged = await retained_owned_row_purge(conn=conn, owned_tables=owned_tables, retention_day=retention_day)
        if any(table == "blob" for table, *_ in owned_tables): purged += await retained_blob_row_purge(conn=conn, clients=clients, retention_day=retention_day)
    if purged: print(f"[users-delete-worker] purged {purged} retained deleted row(s)")
    return purged

async def worker_run_once(*, pool, table_include: set, ownership_column: dict) -> int:
    """Claims and processes one batch of tasks; returns the tasks claimed. The owned-table list is read again for every claimed batch, so a table a deploy just added is never missed."""
    async with pool.acquire() as conn:
        async with conn.transaction(): tasks = await task_claim(conn=conn, batch_limit=USERS_DELETE_BATCH_LIMIT)
    if not tasks: return 0
    print(f"[users-delete-worker] claimed {len(tasks)} task(s)")
    owned_tables = await owned_tables_read(pool=pool, table_include=table_include, ownership_column=ownership_column)
    for task in tasks:
        label = f"task_id={task['id']} user_id={task['user_id']} type={task['type']}"
        async with pool.acquire() as conn:
            try:
                async with conn.transaction():
                    await task_process(conn=conn, task=task, owned_tables=owned_tables)
                    await task_complete(conn=conn, task_id=task["id"])
                print(f"[users-delete-worker] completed {label}")
            except Exception as exc:
                async with conn.transaction(): await task_fail(conn=conn, task_id=task["id"], retry_count=task["worker_retry_count"], error=exc)
                print(f"[users-delete-worker] failed {label} error={str(exc)[:300]}")
    return len(tasks)

async def worker_loop(*, postgres_url, storage, table_include, ownership_column, retention_day):
    """Claims tasks every POLL_INTERVAL_SEC (at once again after a busy round); the retention purge, with its own read of the owned-table list, every PURGE_INTERVAL_SEC, starting now."""
    pool = await func_client_postgres(dsn=postgres_url, min_size=1, max_size=5)
    clients = await storage_client_open(**storage)
    try:
        idle_count, purged_at = 0, None
        while True:
            if purged_at is None or time.monotonic() - purged_at >= PURGE_INTERVAL_SEC:
                await retained_purge(pool=pool, clients=clients, owned_tables=await owned_tables_read(pool=pool, table_include=table_include, ownership_column=ownership_column), retention_day=retention_day)
                purged_at = time.monotonic()
            if await worker_run_once(pool=pool, table_include=table_include, ownership_column=ownership_column):
                idle_count = 0
                await asyncio.sleep(1)
                continue
            idle_count += 1
            if idle_count == 1 or idle_count % 12 == 0: print("[users-delete-worker] no pending tasks; sleeping...")
            await asyncio.sleep(POLL_INTERVAL_SEC)
    finally:
        if clients["azure"]: await clients["azure"].close()
        if clients["s3"]: await func_client_aws_close(client=clients["s3"])
        await pool.close()

def main():
    if not config_postgres_url_master: sys.exit("Error: config_postgres_url_master is not set in .env")
    print("Starting Users Delete Worker Script...")
    storage = {"aws_region": config_aws_s3_region_name, "aws_key_id": config_aws_access_key_id, "aws_secret": config_aws_secret_access_key, "azure_name": config_azure_account_name, "azure_key": config_azure_account_key}
    master = config_postgres_schema_master
    table_include = set(master.get("table") or {}) - {"users", "log_users_delete"}    # the user's own row and its deletion log stay
    ownership_column = {table: rule["ownership"]["delete"] for table, rule in func_postgres_table_rule_dict(schemas={"master": master}).get("master", {}).items() if rule["is_managed"]}
    asyncio.run(worker_loop(postgres_url=config_postgres_url_master, storage=storage, table_include=table_include, ownership_column=ownership_column, retention_day=config_retention_day_user_soft_deleted))

# main
if __name__ == "__main__":
    main()
