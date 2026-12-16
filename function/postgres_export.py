# import
from collections.abc import AsyncIterator
import asyncpg
from .client import func_client_check
from .export import CURSOR_ROWS
from .export import func_export_csv_stream
from .export import func_export_limit_check
from .export import func_export_stream_started
from .postgres_connection import func_postgres_acquire_clean
from .postgres_query import func_postgres_read_blocked
from .postgres_crud import func_postgres_read_sql
from .postgres_query import func_postgres_identifier_check
from .postgres_query import func_postgres_relation_parse
from .query_runner import func_query_runner_read_sql_check

# function
async def func_postgres_export(*, client_postgres: asyncpg.Pool | None, config_export_rows_max: int, sql: str, limit: int | None = None, values: list | tuple = (), timeout_sec: int = 60, labels: dict | None = None) -> AsyncIterator[str]:
    """Every PostgreSQL CSV export (Atom's and a project's): one SELECT/WITH (values bound as $1, $2), at most limit rows (a user's choice, default and maximum config_export_rows_max), read with a cursor in a read-only transaction (timeout_sec per fetch, and as the longest wait for a slow reader between fetches) and streamed through func_export_csv_stream; no count, no OFFSET. The header is the query's column names, the values as stored; labels ({column: {code: word}}) writes those columns' codes as words (func_export_csv_stream)."""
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
                async for chunk in func_export_csv_stream(batches=batches(), columns=[attribute.name for attribute in statement.get_attributes()], labels=labels): yield chunk
    return await func_export_stream_started(chunks=chunks())

async def func_postgres_read_export(*, client_postgres: asyncpg.Pool | None, cache_postgres_schema: dict, config_export_rows_max: int, table: str, filter: list, order: str, column: str, read_blocked: list = None, limit: int | None = None, relation: list | None = None, labels: dict | None = None) -> AsyncIterator[str]:
    """A table as CSV through func_postgres_export, with every read rule of func_postgres_read (blocked columns, filters, order); "*" means every column a reader may see (func_postgres_read_sql lists them).
    relation: each one column after the row's (func_postgres_export_relation_sql); labels ({column: {code: word}}): those columns' codes written as words."""
    extra = func_postgres_export_relation_sql(cache_postgres_schema=cache_postgres_schema, table=table, relation=relation, read_blocked=read_blocked)
    sql, values, _ = await func_postgres_read_sql(cache_postgres_schema=cache_postgres_schema, table=table, filter=filter, order=order, column=column, read_blocked=read_blocked, is_rank_selected=False, extra_columns=extra)
    return await func_postgres_export(client_postgres=client_postgres, config_export_rows_max=config_export_rows_max, sql=sql, values=values, limit=limit, labels=labels)

EXPORT_RELATION_OPS = ("count", "sum", "avg", "min", "max")

def func_postgres_export_relation_sql(*, cache_postgres_schema: dict, table: str, relation: list | None, read_blocked: list = None) -> list:
    """An export's relations ("source_col,target_table,target_col,op,val", as a read's) as SQL columns, one each, in the same query: "fetch" (or "fetch|1") with one column is that column of the matching row, newest first,
    named "<source_col>_<val>" ("created_by_id,users,id,fetch,username" -> created_by_id_username, empty when none); count, sum, avg, min, max are "<target_table>_<op>" (count 0 when none). Several rows in a cell are refused."""
    blocked = func_postgres_read_blocked(read_blocked=read_blocked)
    columns, names = [], set()
    for item in relation or []:
        parts = func_postgres_relation_parse(relation=item)
        if len(parts) < 5: raise Exception("relation must have 5 parts: source_col,target_table,target_col,op,val")
        source_col, target_table, target_col, op, val = parts
        for name in (source_col, target_table, target_col): func_postgres_identifier_check(name=name)
        target = (cache_postgres_schema or {}).get(target_table)
        if target is None: raise Exception(f"table '{target_table}' not found")
        if source_col not in cache_postgres_schema[table]: raise Exception(f"relation source column not found in table {table}: {source_col}")
        if target_col not in target: raise Exception(f"relation column not found in table {target_table}: {target_col}")
        if {source_col, target_col, val} & set(blocked): raise Exception("relation contains restricted column")
        joined = f'FROM "{target_table}" r WHERE r."{target_col}" = "{table}"."{source_col}"'
        op_main = op.lower()
        if op_main in ("fetch", "fetch|1"):
            if val == "*" or "," in val: raise Exception(f"an export's relation is one column of the file: fetch one column of {target_table} (\"{source_col},{target_table},{target_col},fetch,username\")")
            func_postgres_identifier_check(name=val)
            if val not in target: raise Exception(f"relation column not found in table {target_table}: {val}")
            order = ' ORDER BY r."id" DESC' if "id" in target else ""
            name, sql = f"{source_col}_{val}", f'(SELECT r."{val}" {joined}{order} LIMIT 1)'
        elif op_main in EXPORT_RELATION_OPS:
            if val != "*": func_postgres_identifier_check(name=val)
            if val != "*" and val not in target: raise Exception(f"relation column not found in table {target_table}: {val}")
            if val == "*" and op_main != "count": raise Exception(f"{op_main} needs a column, not *")
            name, sql = f"{target_table}_{op_main}", f'(SELECT {op_main}({"*" if val == "*" else f"r.{chr(34)}{val}{chr(34)}"}) {joined})'
        else: raise Exception("an export's relation is one column of the file: op fetch (one column), count, sum, avg, min or max")
        if name in names or name in cache_postgres_schema[table]: raise Exception(f"relation column '{name}' is in the file already")
        names.add(name)
        columns.append(f'{sql} AS "{name}"')
    return columns
