# import
import re
from typing import Any
import asyncpg
import orjson
from argon2 import PasswordHasher
from starlette.datastructures import State
from .api import func_api_error
from .client import func_client_check
from .postgres_connection import func_postgres_conn
from .postgres_connection import func_postgres_transaction_if
from .postgres_page import func_postgres_page_after_next
from .postgres_page import func_postgres_page_after_where
from .postgres_page import func_postgres_page_keys
from .postgres_page import func_postgres_page_limit_check
from .postgres_page import func_postgres_page_limit_sql
from .postgres_page import func_postgres_page_offset
from .postgres_page import func_postgres_page_order_sql
from .postgres_query import func_postgres_identifier_check
from .postgres_query import func_postgres_read_blocked
from .postgres_query import func_postgres_relation
from .postgres_query import func_postgres_search_query
from .postgres_query import func_postgres_serialize
from .postgres_query import func_postgres_value_text
from .postgres_query import func_postgres_vector_text
from .postgres_query import func_postgres_where_build
from .postgres_schema import RETENTION_BLOCKED_TABLES
from .postgres_schema import func_postgres_column_regex_check
from .runtime import func_runtime_error_record

# function
def func_postgres_table_check(*, table: str, cache_postgres_schema: dict | None) -> None:
    """The table a create, update or delete names: a plain identifier, not PostGIS's spatial_ref_sys, and in cache_postgres_schema when one is given."""
    func_postgres_identifier_check(name=table)
    if table == "spatial_ref_sys": raise Exception("system table protected")
    if cache_postgres_schema is not None and table not in cache_postgres_schema: raise Exception(f"table '{table}' not found")

CONNECTION_PATTERN = re.compile(r"[a-zA-Z][a-zA-Z0-9_]*")    # a database name (config_postgres_url_<name>)
UPDATE_UNNEST_TYPE = re.compile(r"(smallint|integer|bigint|real|double precision|boolean|text|uuid|date|numeric(\(\d+(,\d+)?\))?|character( varying)?(\(\d+\))?|(timestamp|time)(\(\d\))? with(out)? time zone)")    # column types func_postgres_update sends as typed arrays through unnest
BATCH_ROWS = 5000    # rows per INSERT, UPDATE or DELETE statement, so a long list never builds one huge query

def func_postgres_row_count(*, status: Any) -> int:
    """The rows a statement changed, from the command tag asyncpg's execute returns ("DELETE 3", "UPDATE 2", "INSERT 0 5", "COPY 10"); 0 for anything else."""
    last = str(status or "").rsplit(" ", 1)[-1]
    return int(last) if last.isdigit() else 0

def func_postgres_buffer_key(*, connection: str, table: str, columns: list, on_conflict: str | None) -> str:
    """The create buffer's key: rows of one database, table, column set and conflict rule are inserted together."""
    return f"{connection}|{table}|{','.join(sorted(columns))}|{on_conflict or ''}"

def func_postgres_buffer_key_read(*, key: str) -> dict:
    """{"connection", "table", "on_conflict"} of a create buffer key (func_postgres_buffer_key)."""
    connection, table, _, on_conflict = key.split("|")
    return {"connection": connection, "table": table, "on_conflict": on_conflict or None}

async def func_postgres_insert(*, conn: asyncpg.Connection, cache_postgres_schema: dict | None, table: str, rows: list, on_conflict: str | None = None) -> Any:
    """Insert rows serialised one way (func_postgres_serialize is_base=False, or trusted rows) on conn: one row as VALUES with json values dumped, several through jsonb_to_recordset,
    BATCH_ROWS per statement (one transaction when there are more). The new ids; "created" when the table has no id column (a TimescaleDB hypertable often has none).
    on_conflict "nothing" adds ON CONFLICT DO NOTHING: rows that hit a primary or unique key are skipped, not an error."""
    columns = list(rows[0])
    for column in columns: func_postgres_identifier_check(name=column, is_loose=True)
    schema = (cache_postgres_schema or {}).get(table)
    datatypes = {c: str((schema or {}).get(c, {}).get("datatype", "text")).lower() for c in columns}
    columns_sql = ",".join(f'"{c}"' for c in columns)
    tail = (" ON CONFLICT DO NOTHING" if on_conflict == "nothing" else "") + (" RETURNING id" if schema is None or "id" in schema else "")    # an unknown table is taken to have an id
    if len(rows) == 1:
        sql = f'INSERT INTO "{table}" ({columns_sql}) VALUES ({",".join(f"${i + 1}" for i in range(len(columns)))}){tail};'  # noqa: S608 - identifiers pattern-checked and quoted, values bound as $n
        records = await conn.fetch(sql, *[orjson.dumps(v, default=str).decode() if datatypes[c] in ("json", "jsonb") and v is not None else v for c, v in rows[0].items()])
    else:
        casts = []
        for c, datatype in datatypes.items():
            if datatype in ("json", "jsonb"): casts.append(f'"{c}"::{datatype}')    # objects and arrays kept as they are
            elif "[]" in datatype: casts.append(f'CASE WHEN "{c}" IS NULL THEN NULL ELSE ARRAY(SELECT jsonb_array_elements_text("{c}")) END::{datatype}')    # null stays NULL, not {}
            else: casts.append(f'("{c}"->>0)::{datatype}')
        sql = f'INSERT INTO "{table}" ({columns_sql}) SELECT {",".join(casts)} FROM jsonb_to_recordset($1::jsonb) AS x({",".join(f'"{c}" jsonb' for c in columns)}){tail}'  # noqa: S608 - identifiers pattern-checked and quoted, values bound as $n
        records = []
        async with func_postgres_transaction_if(conn=conn, is_needed=len(rows) > BATCH_ROWS):
            for i in range(0, len(rows), BATCH_ROWS): records += await conn.fetch(sql, orjson.dumps(rows[i:i + BATCH_ROWS], default=lambda value: func_postgres_value_text(value=value)).decode())
    return [r["id"] for r in records] if records and "id" in records[0].keys() else "created"

async def func_postgres_buffer_add(*, client_postgres: asyncpg.Pool | None, client_postgres_conn: asyncpg.Connection | None = None, cache_postgres_schema: dict, buffer_postgres: dict, buffer_limit: int, table: str, rows: list, connection: str = "master", on_conflict: str | None = None, buffer_rows_max: int = None, buffer_full_mode: str = "reject", runtime_error_count: dict = None) -> str:
    """Add serialised rows to buffer_postgres under their key (func_postgres_buffer_key): "buffered"; once the key holds buffer_limit rows they are inserted now, "buffered released".
    buffer_rows_max caps the rows pending in buffer_postgres (None: no cap), so a long outage cannot exhaust memory. When full, buffer_full_mode "reject" raises 503 (user data is never
    dropped silently) and "drop_oldest" drops the oldest rows of that key, counted as runtime_error_count["buffer_dropped"] (for best-effort logs).
    Rows are taken out of the buffer before the insert and put back at the front if it fails, so concurrent requests never insert the same rows twice or lose rows added meanwhile."""
    if buffer_full_mode not in ("reject", "drop_oldest"): raise Exception(f"invalid buffer_full_mode: {buffer_full_mode}")
    key = func_postgres_buffer_key(connection=connection, table=table, columns=list(rows[0]), on_conflict=on_conflict)
    excess = sum(len(pending) for pending in buffer_postgres.values()) + len(rows) - buffer_rows_max if buffer_rows_max is not None else 0
    if excess > 0 and buffer_full_mode == "reject": raise func_api_error(message="buffer full, retry later", status_code=503)
    buffer_postgres.setdefault(key, []).extend(rows)
    if excess > 0:
        dropped = min(excess, len(buffer_postgres[key]))
        del buffer_postgres[key][:dropped]
        if runtime_error_count is not None: runtime_error_count["buffer_dropped"] = runtime_error_count.get("buffer_dropped", 0) + dropped
    if len(buffer_postgres[key]) < buffer_limit: return "buffered"
    items = buffer_postgres.pop(key)
    try:
        async with func_postgres_conn(client_postgres=client_postgres, client_postgres_conn=client_postgres_conn) as conn: await func_postgres_insert(conn=conn, cache_postgres_schema=cache_postgres_schema, table=table, rows=items, on_conflict=on_conflict)
    except Exception:
        buffer_postgres[key] = items + buffer_postgres.get(key, [])
        raise
    return "buffered released"

async def func_postgres_buffer_flush(*, client_postgres: asyncpg.Pool | None, cache_postgres_schema: dict, buffer_postgres: dict, connection: str = "master") -> str:
    """Insert every row buffer_postgres holds for one database (connection: the database client_postgres and cache_postgres_schema belong to), one insert per key: "flushed".
    Another database's rows wait for their own pool. A failed key's rows go back to the front of its buffer; the other keys are still flushed and the first error is raised after them."""
    func_client_check(client=client_postgres, name="postgres")
    error = None
    for key in list(buffer_postgres):
        key_info = func_postgres_buffer_key_read(key=key)
        if key_info["connection"] != connection or not (rows := buffer_postgres.pop(key, None)): continue
        try:
            async with client_postgres.acquire() as conn: await func_postgres_insert(conn=conn, cache_postgres_schema=cache_postgres_schema, table=key_info["table"], rows=rows, on_conflict=key_info["on_conflict"])
        except Exception as e:
            buffer_postgres[key] = rows + buffer_postgres.get(key, [])
            error = error or e
    if error: raise error
    return "flushed"

async def func_postgres_create(*, client_postgres: asyncpg.Pool | None, client_postgres_conn: asyncpg.Connection | None, client_password_hasher: PasswordHasher | None, cache_postgres_schema: dict, buffer_postgres: dict, column_regex: dict, buffer_limit: int, mode: str, table: str, obj_list: list, buffer_rows_max: int = None, buffer_full_mode: str = "reject", runtime_error_count: dict = None, is_trusted: bool = False, connection: str = "master", on_conflict: str | None = None) -> Any:
    """Create rows: checked (table, columns, regex) and serialised, then inserted now (mode "now": the new ids, or "created" for a table without id) or added to the buffer (mode "buffer": func_postgres_buffer_add, flushed later by func_postgres_buffer_flush).
    BATCH_ROWS rows per statement, one transaction when there are more. connection is the database name (config_postgres_url_<name>) client_postgres and cache_postgres_schema belong to:
    buffered rows keep it, so each is flushed to its own database. on_conflict "nothing" skips rows that hit a primary or unique key.
    is_trusted skips column, regex and type checks for rows Atom builds itself (API logs). Never set it for request data: table and column names are still validated, but values reach Postgres unchecked."""
    if client_postgres_conn is None: func_client_check(client=client_postgres, name="postgres")
    if mode not in ("now", "buffer"): raise Exception(f"invalid mode: {mode}, allowed: now, buffer")
    if on_conflict not in (None, "nothing"): raise Exception(f"invalid on_conflict: {on_conflict}, allowed: nothing")
    if not CONNECTION_PATTERN.fullmatch(str(connection)): raise Exception(f"invalid connection {connection}")
    if not obj_list: raise Exception("object list required")
    if len(obj_list) == 1 and not obj_list[0]: raise Exception("object data required")
    obj_list = [{k: v for k, v in item.items() if k != "id"} for item in obj_list]
    if any(item.keys() != obj_list[0].keys() for item in obj_list): raise Exception("object keys mismatch")    # one column list per insert: a missing key would override the default with NULL
    func_postgres_table_check(table=table, cache_postgres_schema=cache_postgres_schema)
    if cache_postgres_schema is not None and table in cache_postgres_schema and not is_trusted and (missing := [c for c in obj_list[0] if c not in cache_postgres_schema[table]]): raise Exception(f"column '{missing[0]}' not found in table: {table}")
    async def serialized_batches():
        for i in range(0, len(obj_list), BATCH_ROWS):
            batch = obj_list[i:i + BATCH_ROWS]
            if not is_trusted:
                func_postgres_column_regex_check(column_regex=column_regex, obj_list=batch)
                batch = await func_postgres_serialize(client_password_hasher=client_password_hasher, cache_postgres_schema=cache_postgres_schema, table=table, obj_list=batch, is_base=False)    # one form for every path: a buffered row may later be flushed alone or with others
            yield batch
    if mode == "buffer":
        result = "buffered"
        async for rows in serialized_batches():
            if await func_postgres_buffer_add(client_postgres=client_postgres, client_postgres_conn=client_postgres_conn, cache_postgres_schema=cache_postgres_schema, buffer_postgres=buffer_postgres, buffer_limit=buffer_limit, table=table, rows=rows, connection=connection, on_conflict=on_conflict, buffer_rows_max=buffer_rows_max, buffer_full_mode=buffer_full_mode, runtime_error_count=runtime_error_count) == "buffered released": result = "buffered released"
        return result
    ids = []
    async with func_postgres_conn(client_postgres=client_postgres, client_postgres_conn=client_postgres_conn) as conn, func_postgres_transaction_if(conn=conn, is_needed=len(obj_list) > BATCH_ROWS):
        async for rows in serialized_batches():
            if isinstance(created := await func_postgres_insert(conn=conn, cache_postgres_schema=cache_postgres_schema, table=table, rows=rows, on_conflict=on_conflict), list): ids += created
    return ids or "created"

SCHEMA_COLUMN_KIND_CACHE = {}    # id(table schema) -> (that schema, its search and vector columns); a schema read at startup or /admin/cache-sync is a new dict, so it gets its own entry

def func_postgres_column_kinds(*, schema: dict) -> tuple:
    """(search columns, vector columns) of a table's schema: tsvector columns (filters and order only, never returned) and pgvector ones (returned only when named); worked out once per schema dict, not on every read."""
    cached = SCHEMA_COLUMN_KIND_CACHE.get(id(schema))
    if cached is not None and cached[0] is schema: return cached[1]
    kinds = ([name for name, meta in schema.items() if str(meta.get("datatype")) == "tsvector"], [name for name, meta in schema.items() if str(meta.get("datatype") or "").lower().startswith("vector")])
    if len(SCHEMA_COLUMN_KIND_CACHE) >= 10000: SCHEMA_COLUMN_KIND_CACHE.clear()    # bounded: old schemas after many syncs are let go
    SCHEMA_COLUMN_KIND_CACHE[id(schema)] = (schema, kinds)
    return kinds

def func_postgres_vector_rows(*, schema: dict, rows: list) -> list:
    """Vector values as lists of numbers (Postgres sends them as text)."""
    for name in func_postgres_column_kinds(schema=schema)[1]:
        for row in rows:
            if isinstance(row.get(name), str): row[name] = orjson.loads(row[name])
    return rows

async def func_postgres_read_sql(*, cache_postgres_schema: dict, table: str, filter: list, order: str, column: str, read_blocked: list = None, after: Any = None, is_key_selected: bool = False, condition: str | None = None, is_rank_selected: bool = True, extra_columns: list | None = None) -> tuple:
    """The SELECT behind func_postgres_read and func_postgres_read_export, without LIMIT: (sql, values, keys), the table, columns, filters and order checked; values bound as $1, $2.
    The order (default id desc, id added last) comes from func_postgres_page_keys; after limits it to the rows after that cursor; is_key_selected adds the order columns a column list leaves out (func_postgres_read removes them again).
    column "*" is every column the reader may see, listed in the SQL: blocked columns (password always) never leave the database, search (tsvector) and vector columns are returned only when named."""
    blocked_cols = func_postgres_read_blocked(read_blocked=read_blocked)
    func_postgres_identifier_check(name=table)
    if table not in (cache_postgres_schema or {}): raise Exception(f"table '{table}' not found")
    schema = cache_postgres_schema[table]
    search_cols, vector_cols = func_postgres_column_kinds(schema=schema)    # search columns: used in filters and order, never returned; vector columns: returned only when named
    keys = func_postgres_page_keys(order=order, columns=schema)
    for key in keys:
        if key["name"] in blocked_cols: raise Exception(f"column '{key['name']}' is restricted from reading")
        if key["name"] in search_cols: key.update(is_rank=True, type="float4", nullable=False, field=f"__rank_{key['name']}")    # ordered by how well each row matches the search
        if key["name"] in vector_cols: key.update(is_rank=True, type="float8", nullable=False, field=f"__rank_{key['name']}")    # ordered by distance to the filter's vector
    column_list = "*"
    if column != "*":
        cols = []
        for c in column.split(","):
            c_strip = c.strip()
            if c_strip in blocked_cols: raise Exception(f"column '{c_strip}' is restricted from reading")
            func_postgres_identifier_check(name=c_strip)
            if c_strip not in schema: raise Exception(f"column '{c_strip}' not found in table: {table}")
            if c_strip in search_cols: raise Exception(f"column '{c_strip}' is for search only: use it in a filter or the order")
            cols.append(c_strip)
        if is_key_selected: cols += [key["name"] for key in keys if key["name"] not in cols and not key.get("is_rank")]
        column_list = ",".join([f'"{c}"' for c in cols])
    elif hidden := {*blocked_cols, *search_cols, *vector_cols} & set(schema):    # never * when a column must stay in the database
        column_list = ",".join(f'"{c}"' for c in schema if c not in hidden)
        if not column_list: raise Exception(f"table '{table}' has no column this reader may see")
    if extra_columns: column_list += ", " + ", ".join(extra_columns)    # an export's relations (func_postgres_export_relation_sql): checked SQL, after the row's columns
    where_statement, values = await func_postgres_where_build(cache_postgres_schema=cache_postgres_schema, table=table, filter=filter, prefix="", read_blocked=read_blocked)
    for key in (key for key in keys if key.get("is_rank")):
        is_vector = key["name"] in vector_cols
        operator = "<=>" if is_vector else "@@"
        found = next((found[1] for item in (filter or []) if isinstance(item, str) and (found := re.match(rf'^\s*"?{key["name"]}"?\s+{re.escape(operator)}\s+(.+)$', item, re.IGNORECASE))), None)
        if not found: raise func_api_error(message=f"order by {key['name']} needs its {'vector' if is_vector else 'search'}: a filter '{key['name']} {operator} {'[0.1,...]' if is_vector else '<words>'}'", status_code=400)
        values.append(func_postgres_vector_text(value=found.strip(), datatype=str(schema[key["name"]].get("datatype"))) if is_vector else found.strip())
        key["sql"] = f'("{key["name"]}" <=> ${len(values)}::vector)' if is_vector else f'ts_rank("{key["name"]}", {func_postgres_search_query(column=schema[key["name"]], bind=len(values))})'
        if is_rank_selected: column_list += f', {key["sql"]} AS "{key["field"]}"'    # the cursor of the next page needs it
    after_sql = func_postgres_page_after_where(keys=keys, after=after, values=values)
    for extra in (after_sql, condition):    # condition: SQL built by the caller from checked identifiers (func_postgres_read's group_column)
        if extra: where_statement = f"WHERE ({where_statement[len('WHERE '):]}) AND {extra}" if where_statement else f"WHERE {extra}"
    return f'SELECT {column_list} FROM "{table}" {where_statement} ORDER BY {func_postgres_page_order_sql(keys=keys)}', values, keys  # noqa: S608 - identifiers pattern-checked and quoted, values bound as $n

async def func_postgres_read(*, client_postgres: asyncpg.Pool | None, cache_postgres_schema: dict, config_sql_read_rows_max: int, config_sql_read_relation_rows_max: int, table: str, filter: list, limit: int, order: str, column: str, relation: list, read_blocked: list = None, blocked_tables: list = None, after: Any = None, page: int | None = None, config_page_offset_max: int = 10000, group_column: str | None = None, group_values: list | None = None) -> dict:
    """One page of a table with filters, order and relations: {"obj_list", "after"}. after (the previous page's after) reads the rows after that cursor, the default way;
    page jumps to page N with OFFSET, within config_page_offset_max rows (func_postgres_page_offset). The response's after is the cursor of the next page either way, None on the last one (one extra row is read to know).
    group_column with group_values: the first page of each value instead, in one statement (a board: one column per status), {"groups": {value: {"obj_list", "after"}}}; a value's next page is
    a plain read with filter "<group_column> = <value>" and that value's after."""
    func_client_check(client=client_postgres, name="postgres")
    func_postgres_page_limit_check(limit=limit, max_limit=config_sql_read_rows_max)
    if group_column is not None or group_values is not None: return await func_postgres_read_group(client_postgres=client_postgres, cache_postgres_schema=cache_postgres_schema, table=table, filter=filter, limit=limit, order=order, column=column, relation=relation, read_blocked=read_blocked, after=after, page=page, group_column=group_column, group_values=group_values)
    offset = func_postgres_page_offset(page=page, after=after, limit=limit, offset_max=config_page_offset_max)
    sql, values, keys = await func_postgres_read_sql(cache_postgres_schema=cache_postgres_schema, table=table, filter=filter, order=order, column=column, read_blocked=read_blocked, after=after, is_key_selected=True)
    sql = f"{sql} {func_postgres_page_limit_sql(limit=limit, offset=offset, values=values)}"
    async with client_postgres.acquire() as conn:
        records = await conn.fetch(sql, *values)
        next_after = func_postgres_page_after_next(keys=keys, rows=records, limit=limit)
        names = list(records[0].keys()) if records else []
        result_list = func_postgres_vector_rows(schema=cache_postgres_schema[table], rows=[dict(zip(names, r.values(), strict=True)) for r in records[:limit]])    # a third faster than dict(record), which looks up each key
        added = [key["field"] if key.get("is_rank") else key["name"] for key in keys if key.get("is_rank") or (column != "*" and key["name"] not in [c.strip() for c in column.split(",")])]
        for r in result_list:
            for name in added: r.pop(name, None)
        if relation and result_list:
            result_list = await func_postgres_relation(client_postgres=client_postgres, client_postgres_conn=conn, obj_list=result_list, relation=relation, config_sql_read_relation_rows_max=config_sql_read_relation_rows_max, blocked_tables=blocked_tables, read_blocked=read_blocked, cache_postgres_schema=cache_postgres_schema)
        return {"obj_list": result_list, "after": next_after}

async def func_postgres_read_group(*, client_postgres: asyncpg.Pool, cache_postgres_schema: dict, table: str, filter: list, limit: int, order: str, column: str, relation: list, read_blocked: list | None, after: Any, page: Any, group_column: str | None, group_values: list | None) -> dict:
    """func_postgres_read's group_column: the first page of each of group_values (at most 50), one statement: unnest the values, then for each a LATERAL read with the filters,
    the order and limit + 1 rows, so an index on (group_column, order columns) serves each value without scanning the table. {"groups": {value: {"obj_list", "after"}}}, every value present."""
    blocked_cols = func_postgres_read_blocked(read_blocked=read_blocked)
    if not group_column or not isinstance(group_values, list) or not group_values: raise Exception("group_column and group_values go together: a column and a list of its values")
    if len(group_values) > 50: raise Exception("group_values: at most 50 values")
    if after not in (None, "") or page is not None: raise Exception("group_column reads the first page of each value; read a value's next page without it, filtered to that value, with its after")
    if relation: raise Exception("group_column does not take relation")
    func_postgres_identifier_check(name=group_column)
    meta = (cache_postgres_schema or {}).get(table, {}).get(group_column)
    if meta is None: raise Exception(f"column '{group_column}' not found in table: {table}")
    if group_column in blocked_cols: raise Exception(f"column '{group_column}' is restricted from reading")
    datatype = str(meta.get("datatype", "")).lower()
    if not re.match(r"^[a-z][a-z0-9 _]*(\(\d+(,\d+)?\))?$", datatype) or datatype in ("json", "jsonb"): raise Exception(f"group_column {group_column}: a {datatype or 'unknown'} column can't group")
    if any(value is None for value in group_values): raise Exception("group_values: null is not a value; read the rows without one with filter '<group_column> is null'")
    texts = list(dict.fromkeys(str(value) for value in group_values))    # 1 and "1" are one group
    sql, values, keys = await func_postgres_read_sql(cache_postgres_schema=cache_postgres_schema, table=table, filter=filter, order=order, column=column, read_blocked=read_blocked, is_key_selected=True, condition=f'"{group_column}" = g.value::{datatype}')
    values += [texts, limit + 1]
    # identifiers pattern-checked and quoted, the datatype from the schema cache, values bound as $n
    statement = f'SELECT g.value AS "__group", t.* FROM unnest(${len(values) - 1}::text[]) g(value) CROSS JOIN LATERAL ({sql} LIMIT ${len(values)}) t'  # noqa: S608
    records = await client_postgres.fetch(statement, *values)
    added = [key["field"] if key.get("is_rank") else key["name"] for key in keys if key.get("is_rank") or (column != "*" and key["name"] not in [c.strip() for c in column.split(",")])]
    groups, found_by_text = {}, {}
    for record in records: found_by_text.setdefault(record["__group"], []).append(record)    # one pass over the rows
    for text in texts:
        found = found_by_text.get(text, [])
        rows = func_postgres_vector_rows(schema=cache_postgres_schema[table], rows=[{k: v for k, v in dict(record).items() if k != "__group" and k not in added} for record in found[:limit]])
        groups[text] = {"obj_list": rows, "after": func_postgres_page_after_next(keys=keys, rows=found, limit=limit)}
    return {"groups": groups}

async def func_postgres_update(*, client_postgres: asyncpg.Pool | None, client_postgres_conn: asyncpg.Connection | None, client_password_hasher: PasswordHasher | None, cache_postgres_schema: dict, column_regex: dict, table: str, obj_list: list, created_by_id: int, ownership_column: str = "created_by_id") -> Any:
    """Update rows by id now (owner checked when created_by_id is set): the list of ids updated, [] when none matched (missing, or not the owner's)."""
    if client_postgres_conn is None: func_client_check(client=client_postgres, name="postgres")
    if not obj_list: raise Exception("object list required")
    if len(obj_list) == 1 and not obj_list[0]: raise Exception("object data required")
    if any(not isinstance(obj, dict) for obj in obj_list): raise Exception("object data invalid")
    func_postgres_table_check(table=table, cache_postgres_schema=cache_postgres_schema)
    if cache_postgres_schema is not None and "id" not in cache_postgres_schema[table]: raise func_api_error(message=f"table '{table}' has no id: update needs one", status_code=400)
    if any("id" not in obj for obj in obj_list): raise Exception("missing required field: 'id' for update operation")
    func_postgres_identifier_check(name=ownership_column)
    update_columns = [func_postgres_identifier_check(name=c, is_loose=True) for c in obj_list[0] if c != "id"]
    if not update_columns: raise Exception("update field required")
    if cache_postgres_schema is not None and table in cache_postgres_schema and (missing := [c for c in update_columns if c not in cache_postgres_schema[table]]): raise Exception(f"column '{missing[0]}' not found in table: {table}")
    if any(set(obj.keys()) != set(obj_list[0].keys()) for obj in obj_list): raise Exception("object keys mismatch")
    # simple column types go through unnest: one array per column joined on id, a straight join with the same SQL for the same columns; other types (json, arrays, PostGIS) use CASE
    column_types = [str(((cache_postgres_schema or {}).get(table) or {}).get(c, {}).get("datatype", "")).lower() for c in ["id", *update_columns]]
    is_unnest = column_types[0] in ("smallint", "integer", "bigint") and all(UPDATE_UNNEST_TYPE.fullmatch(t) for t in column_types[1:])
    batch_size = BATCH_ROWS if is_unnest else max(1, (BATCH_ROWS - (1 if created_by_id is not None else 0)) // ((2 * len(update_columns)) + 1))
    owner = [created_by_id] if created_by_id is not None else []
    updated_ids = []
    async with func_postgres_conn(client_postgres=client_postgres, client_postgres_conn=client_postgres_conn) as conn, func_postgres_transaction_if(conn=conn, is_needed=len(obj_list) > batch_size):
        for i in range(0, len(obj_list), batch_size):
            batch = obj_list[i:i + batch_size]
            func_postgres_column_regex_check(column_regex=column_regex, obj_list=batch)
            batch = await func_postgres_serialize(client_password_hasher=client_password_hasher, cache_postgres_schema=cache_postgres_schema, table=table, obj_list=batch, is_base=True)
            if is_unnest:
                first = {}
                for obj in batch: first.setdefault(obj["id"], obj)    # a repeated id keeps its first values, as CASE did
                arrays = [[obj[c] for obj in first.values()] for c in ["id", *update_columns]]
                casts = ", ".join(f"${j + 1}::{t}[]" for j, t in enumerate(["bigint", *column_types[1:]]))
                names = ", ".join(f'"{c}"' for c in ["id", *update_columns])
                where_sql = 't."id" = v."id"' + (f' AND t."{ownership_column}" = ${len(arrays) + 1}' if owner else "")
                sql = f'UPDATE "{table}" AS t SET {", ".join(f'"{c}" = v."{c}"' for c in update_columns)} FROM unnest({casts}) AS v({names}) WHERE {where_sql} RETURNING t."id";'  # noqa: S608 - identifiers pattern-checked and quoted, values bound as $n
                updated_ids += [r["id"] for r in await conn.fetch(sql, *arrays, *owner)]
                continue
            values, set_sql = [], []
            for c in update_columns:
                cases = []
                for obj in batch:
                    values += [obj["id"], obj[c]]
                    cases.append(f'WHEN "id"=${len(values) - 1}::bigint THEN ${len(values)}')
                set_sql.append(f'"{c}" = CASE {" ".join(cases)} ELSE "{c}" END')
            values.append([obj["id"] for obj in batch])
            where_sql = f'"id" = ANY(${len(values)}::bigint[])' + (f' AND "{ownership_column}"=${len(values) + 1}' if owner else "")
            sql = f'UPDATE "{table}" SET {", ".join(set_sql)} WHERE {where_sql} RETURNING id;'  # noqa: S608 - identifiers pattern-checked and quoted, values bound as $n
            updated_ids += [r["id"] for r in await conn.fetch(sql, *values, *owner)]
    return updated_ids

async def func_postgres_delete(*, client_postgres: asyncpg.Pool | None, client_postgres_conn: asyncpg.Connection | None, cache_postgres_schema: dict = None, table: str, ids: list, created_by_id: int, ownership_column: str = "created_by_id") -> int:
    """Delete rows by id (owner checked when created_by_id is set), BATCH_ROWS per statement, one transaction when there are more: the number deleted."""
    if client_postgres_conn is None: func_client_check(client=client_postgres, name="postgres")
    func_postgres_table_check(table=table, cache_postgres_schema=cache_postgres_schema)
    schema = (cache_postgres_schema or {}).get(table, {})
    if schema and "id" not in schema: raise func_api_error(message=f"table '{table}' has no id: delete needs one", status_code=400)
    if not ids or not isinstance(ids, (list, tuple)): raise Exception("ids required")
    id_list = [int(x) for x in ids]
    owner = [created_by_id] if created_by_id is not None else []
    if owner:
        func_postgres_identifier_check(name=ownership_column)
        if schema and ownership_column not in schema: raise Exception(f"table '{table}' lacks required '{ownership_column}' column")
    sql = f'WITH deleted AS (DELETE FROM "{table}" WHERE "id" = ANY($1::bigint[]){f' AND "{ownership_column}"=$2::bigint' if owner else ""} RETURNING 1) SELECT COUNT(*) FROM deleted;'  # noqa: S608 - identifiers pattern-checked and quoted, values bound as $n
    deleted_count = 0
    async with func_postgres_conn(client_postgres=client_postgres, client_postgres_conn=client_postgres_conn) as conn, func_postgres_transaction_if(conn=conn, is_needed=len(id_list) > BATCH_ROWS):
        for i in range(0, len(id_list), BATCH_ROWS): deleted_count += await conn.fetchval(sql, id_list[i:i + BATCH_ROWS], *owner)
    return deleted_count

def func_postgres_buffer_flush_interval(*, app_state: State, connection: str) -> int:
    """Seconds between periodic flushes of one database's buffered rows: config_postgres_buffer_flush_auto_sec_<name>, else config_postgres_buffer_flush_auto_sec."""
    return int(getattr(app_state, f"config_postgres_buffer_flush_auto_sec_{connection}", None) or app_state.config_postgres_buffer_flush_auto_sec)

async def func_postgres_buffer_flush_all(*, app_state: State, connections: set = None) -> None:
    """Flush the create buffer and the log_api buffer, each database's rows through its own pool (the key's connection); connections limits it to those databases.
    A database without a pool, or a failed insert, keeps its rows for the next flush and is counted under buffer_flush; the other databases are still flushed."""
    for buffer in (app_state.buffer_postgres_create, app_state.buffer_postgres_log_api):
        for name in sorted({func_postgres_buffer_key_read(key=key)["connection"] for key in list(buffer)}):
            if connections is not None and name not in connections: continue
            try:
                client_postgres = app_state.client_postgres_dict.get(name)
                if not client_postgres: raise Exception(f"buffered rows for '{name}' wait: no pool (config_postgres_url_{name} is not set)")
                async with app_state.runtime_lock_postgres_buffer_flush:
                    await func_postgres_buffer_flush(client_postgres=client_postgres, cache_postgres_schema=app_state.cache_postgres_schema_dict.get(name, {}), buffer_postgres=buffer, connection=name)
            except Exception as e: func_runtime_error_record(runtime_error_count=app_state.runtime_error_count, key="buffer_flush", error=e)

async def func_postgres_retention_delete(*, conn: asyncpg.Connection, table: str, cutoff, timeout_sec: float) -> int:
    """Delete at most 5,000 rows of table created before cutoff (the table's days in control.table.retention_day of its schema; script/postgres_cleanup.py calls it until done). script_run keeps a run still going and queue_job a job still waiting: only finished runs and failed jobs age out. Rows are found by (tableoid, ctid), so tables without id and partitioned ones work too."""
    if table in RETENTION_BLOCKED_TABLES: raise Exception(f"retention cleanup refused for {table}: its rows are never deleted by age")
    keep = " AND status <> 1" if table in ("script_run", "queue_job") else ""    # status 1: a run going, a job waiting
    result = await conn.execute(f'DELETE FROM "{table}" WHERE (tableoid, ctid) IN (SELECT tableoid, ctid FROM "{table}" WHERE created_at < $1{keep} ORDER BY created_at LIMIT 5000 FOR UPDATE SKIP LOCKED)', cutoff, timeout=timeout_sec)    # noqa: S608 - table names come from config_postgres_schema, not requests
    return func_postgres_row_count(status=result)
