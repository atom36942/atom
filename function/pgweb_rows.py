# import
import asyncio
import re
import time
from typing import Any
import asyncpg
import orjson
from .pgweb_common import PGWEB_CUT_BYTES
from .pgweb_common import PGWEB_CUT_PREVIEW
from .pgweb_common import func_pgweb_column_type
from .pgweb_common import func_pgweb_cut_kind
from .pgweb_common import func_pgweb_cut_python
from .pgweb_common import func_pgweb_ident
from .pgweb_common import func_pgweb_latest_first
from .pgweb_common import func_pgweb_orjson_dumps
from .pgweb_common import func_pgweb_pack
from .pgweb_common import func_pgweb_regclass
from .postgres_page import func_postgres_page_after_next
from .postgres_page import func_postgres_page_after_where
from .postgres_page import func_postgres_page_order_sql

# function
PGWEB_FILTER_OPS = ("=", "<>", ">", "<", ">=", "<=", "LIKE", "ILIKE", "IS NULL", "IS NOT NULL")
PGWEB_FILTER_MAX = 10    # conditions in one filter

PGWEB_PAGE_ROWS, PGWEB_PAGE_ROWS_MAX = 1000, 5000    # rows in one table page: the default and the most a page may ask for

async def func_pgweb_rows(*, pool: asyncpg.Pool, table: str, limit: int = PGWEB_PAGE_ROWS, after: Any = None,
                          filters: list = None, filter_join: str = "and", is_desc: bool = False, pk: str = None, is_meta: bool = False,
                          cache_table: dict = None, timeout_sec: int = 30) -> dict:
    """Read one public table page and optional grid metadata: {"cols", "rows", "after", "ms"[, "meta"]}, ordered by the single-column primary key (is_desc: newest first)
    and paged after the cursor with Atom's func_postgres_page_* helpers (after: the previous page's after, None on the last page), never OFFSET. cache_table (one per pgweb connection) keeps each table's key and column types: opening a table reads its columns and rows at the same time, and later pages and filters skip the type lookup.
    filters: up to PGWEB_FILTER_MAX conditions [{"col", "op", "value"}], all of them (filter_join "and") or any of them ("or"); each column must be the table's, each operator one of PGWEB_FILTER_OPS, and every value goes as a parameter."""
    if not table: raise Exception("table is required")
    limit = max(1, min(int(limit or PGWEB_PAGE_ROWS), PGWEB_PAGE_ROWS_MAX))
    cache_table = {} if cache_table is None else cache_table
    async def column_type(column):
        return (cache_table.get(table) or {}).get("types", {}).get(column) or await func_pgweb_column_type(pool=pool, table=table, column=column, timeout_sec=timeout_sec)
    async def page(pk, is_desc):
        args, clauses, keys = [], [], []
        if pk:
            pk_type = await column_type(pk)
            if not pk_type: raise Exception(f"unknown primary key column: {pk}")
            keys = [{"name": pk, "sql": func_pgweb_ident(parts=[pk]), "desc": bool(is_desc), "type": pk_type, "nullable": False}]
        if after not in (None, ""):
            if not keys: raise Exception("paging needs a single-column primary key")
            clauses.append(func_postgres_page_after_where(keys=keys, after=after, values=args))
        if filters:
            if not isinstance(filters, list) or len(filters) > PGWEB_FILTER_MAX: raise Exception(f"filters: a list of at most {PGWEB_FILTER_MAX} conditions")
            join = str(filter_join or "and").lower()
            if join not in ("and", "or"): raise Exception("filter_join must be and or or")
            conditions = []
            for item in filters:
                item = item if isinstance(item, dict) else {}
                column, operator, value = item.get("col"), str(item.get("op") or "=").upper(), item.get("value")
                if operator not in PGWEB_FILTER_OPS: raise Exception("invalid filter operator")
                filter_type = await column_type(column) if column else None
                if not filter_type: raise Exception(f"unknown filter column: {column}")
                column_sql = func_pgweb_ident(parts=[column])
                if operator.startswith("IS "):
                    conditions.append(f"{column_sql} {operator}")
                    continue
                args.append("" if value is None else str(value))
                if operator.endswith("LIKE"): conditions.append(f"{column_sql}{'' if re.fullmatch(r'(text|citext|character( varying)?)(\(\d+\))?', filter_type) else '::text'} {operator} ${len(args)}::text")    # any column type compares as text (uuid, json, arrays, enums, dates)
                else: conditions.append(f"{column_sql} {operator} (${len(args)}::text)::{filter_type}")
            clauses.append("(" + f" {join.upper()} ".join(conditions) + ")")
        where_sql = (" WHERE " + " AND ".join(clauses)) if clauses else ""
        order_sql = f" ORDER BY {func_postgres_page_order_sql(keys=keys)}" if keys else ""
        # a table with a key: values over PGWEB_CUT_BYTES come as a preview, measured in SQL without reading them, so a page of large json or text stays small
        # (the page reads the whole row by its key when it needs it); before the column types are known, the values are cut after reading
        types = (cache_table.get(table) or {}).get("types") if keys else None
        cuttable = [(index, name, func_pgweb_cut_kind(column_type=kind)) for index, (name, kind) in enumerate(types.items()) if name != pk and func_pgweb_cut_kind(column_type=kind)] if types else []
        select_sql = "*"
        if cuttable:
            cut_sql = {name: (f"{measure}({func_pgweb_ident(parts=[name])}) > {PGWEB_CUT_BYTES}", func_pgweb_ident(parts=[name])) for _, name, measure in cuttable}
            select_sql = ", ".join(f"CASE WHEN {cut_sql[name][0]} THEN NULL ELSE {cut_sql[name][1]} END AS {cut_sql[name][1]}" if name in cut_sql else func_pgweb_ident(parts=[name]) for name in types)
            select_sql += "".join(f", CASE WHEN {cut_sql[name][0]} THEN left({cut_sql[name][1]}::text, {PGWEB_CUT_PREVIEW}) END AS \"__pgweb_cut_{index}\"" for index, name, _ in cuttable)
        started = time.perf_counter()
        sql_from = f" FROM {func_pgweb_ident(parts=["public", table])}{where_sql}{order_sql} LIMIT {limit + 1}"
        try: records = await pool.fetch(f"SELECT {select_sql}{sql_from}", *args, timeout=timeout_sec)    # identifiers via func_pgweb_ident, sizes and limit are integers
        except asyncpg.UndefinedColumnError:
            if select_sql == "*": raise
            cache_table.get(table, {}).pop("types", None)    # a column changed since the types were read: read every column and cut after reading
            cuttable, select_sql = [], "*"
            records = await pool.fetch(f"SELECT *{sql_from}", *args, timeout=timeout_sec)
        if cuttable:
            names = list(types)
            out = {"cols": names, "rows": [[record[index] for index in range(len(names))] for record in records[:limit]]}
            cut = []
            for row_index, (record, row) in enumerate(zip(records[:limit], out["rows"], strict=True)):
                for index, _, _ in cuttable:
                    preview = record[f"__pgweb_cut_{index}"]
                    if preview is not None: row[index] = preview; cut.append([row_index, index])
        else:
            out = func_pgweb_pack(records=records[:limit])
            cut = func_pgweb_cut_python(rows=out["rows"]) if keys else []
        if cut: out["cut"] = cut
        out["after"] = func_postgres_page_after_next(keys=keys, rows=records, limit=limit) if keys else None
        out["ms"] = round((time.perf_counter() - started) * 1000, 1)    # the page query alone, so the page can explain a slow filter
        return out
    if not is_meta: return await page(pk, is_desc)
    def plan(key):
        """The key and direction of the first page: a table keyed by an integer id opens newest first."""
        return (pk or key["pk"], True if key["latest_first"] and not pk else is_desc)
    async def read_catalog():
        return await pool.fetch("""
            SELECT a.attnum AS position, a.attname AS name, format_type(a.atttypid, a.atttypmod) AS type,
                   NOT a.attnotnull AS nullable,
                   pg_get_expr(d.adbin, d.adrelid) AS default_value,
                   (SELECT string_agg(k.label, ', ' ORDER BY k.rank)
                    FROM (SELECT DISTINCT
                                 CASE con.contype WHEN 'p' THEN 'Primary' WHEN 'f' THEN 'Foreign' WHEN 'u' THEN 'Unique' END AS label,
                                 CASE con.contype WHEN 'p' THEN 1 WHEN 'f' THEN 2 WHEN 'u' THEN 3 END AS rank
                          FROM pg_constraint con
                          WHERE con.conrelid = c.oid AND a.attnum = ANY(con.conkey) AND con.contype IN ('p','f','u')) k) AS key_type,
                   CASE a.attidentity WHEN 'a' THEN 'Identity always' WHEN 'd' THEN 'Identity by default'
                     ELSE CASE WHEN a.attgenerated <> '' THEN pg_get_expr(d.adbin, d.adrelid) END END AS generated,
                   (SELECT pa.attname FROM pg_index i JOIN pg_attribute pa ON pa.attrelid = i.indrelid AND pa.attnum = ANY(i.indkey)
                    WHERE i.indrelid = a.attrelid AND i.indisprimary AND i.indnkeyatts = 1
                    ORDER BY array_position(i.indkey::smallint[], pa.attnum) LIMIT 1) AS pk,
                   to_char((c.relpages::bigint * 8192)/1048576.0, CASE WHEN (c.relpages::bigint * 8192) < 10485760 THEN 'FM999,999,990.00' ELSE 'FM999,999,990.0' END) || ' MB' AS total_size, c.reltuples::bigint AS estimated_rows,
                   (SELECT array_agg(t.tgname::text ORDER BY t.tgname) FROM pg_trigger t
                    WHERE t.tgrelid = c.oid AND NOT t.tgisinternal AND t.tgenabled <> 'D' AND (t.tgtype & 4) <> 0) AS insert_triggers
            FROM pg_attribute a JOIN pg_class c ON c.oid = a.attrelid
            LEFT JOIN pg_attrdef d ON d.adrelid = a.attrelid AND d.adnum = a.attnum
            WHERE a.attrelid = $1::regclass AND a.attnum > 0 AND NOT a.attisdropped ORDER BY a.attnum""", func_pgweb_regclass(table=table), timeout=timeout_sec)
    known = cache_table.get(table)
    guess = plan(known) if known else None
    if guess:
        catalog, out = await asyncio.gather(read_catalog(), page(*guess), return_exceptions=True)
        if isinstance(catalog, BaseException): raise catalog
    else:
        catalog, out = await read_catalog(), None
    first_meta = catalog[0] if catalog else None
    detected_pk = first_meta["pk"] if first_meta else None
    pk_type = next((row["type"] for row in catalog if row["name"] == detected_pk), "")
    meta = {"columns": [{k: row[k] for k in ("position", "name", "type", "key_type", "nullable", "default_value", "generated")} for row in catalog],
            "pk": detected_pk, "latest_first": func_pgweb_latest_first(pk=detected_pk, pk_type=pk_type),
            "stats": {"total_size": first_meta["total_size"] if first_meta else "0 bytes",
                      "estimated_rows": first_meta["estimated_rows"] if first_meta and first_meta["estimated_rows"] >= 0 else None},    # PostgreSQL's estimate (pg_class.reltuples, kept by VACUUM and ANALYZE): instant at any size; None before the table was first analyzed
            "insert_triggers": list(first_meta["insert_triggers"] or []) if first_meta else []}
    cache_table[table] = {"pk": meta["pk"], "latest_first": meta["latest_first"], "types": {row["name"]: row["type"] for row in catalog}}
    if plan(meta) != guess or isinstance(out, BaseException): out = await page(*plan(meta))    # the remembered key was out of date: read the page again with the real one
    out["meta"] = meta
    return out

async def func_pgweb_row(*, pool: asyncpg.Pool, table: str, pk: str, pk_value: Any, cache_table: dict = None, timeout_sec: int = 30) -> dict:
    """One whole row of a public table, found by its single-column primary key: the grid's row when some of its values came as a preview."""
    if not table or not pk: raise Exception("table and pk are required")
    if isinstance(pk_value, bool) or pk_value in (None, ""): raise Exception("primary key value is required")
    pk_type = ((cache_table or {}).get(table) or {}).get("types", {}).get(pk) or await func_pgweb_column_type(pool=pool, table=table, column=pk, timeout_sec=timeout_sec)
    if not pk_type: raise Exception(f"unknown primary key column: {pk}")
    records = await pool.fetch(f"SELECT * FROM {func_pgweb_ident(parts=['public', table])} WHERE {func_pgweb_ident(parts=[pk])} = ($1::text)::{pk_type}", str(pk_value), timeout=timeout_sec)  # noqa: S608 - identifiers via func_pgweb_ident, type from pg_catalog
    return func_pgweb_pack(records=records)

async def func_pgweb_editable_table(*, pool: asyncpg.Pool, table: str, pk_value: Any, column: str = None, is_read_only: bool = False, timeout_sec: int = 30) -> dict:
    """Checks shared by cell edits and row deletes: not read-only, a real table with a single-column primary key, and (for edits) an editable column; a key beyond 2**53 comes as text, so it is exact."""
    if is_read_only: raise Exception("read-only mode: turn it off to change data")
    if isinstance(pk_value, bool) or pk_value in (None, ""): raise Exception("primary key value is required")
    func_pgweb_ident(parts=[table])
    if column is not None: func_pgweb_ident(parts=[column])
    info = await pool.fetchrow("""
        SELECT c.relkind::text AS relkind, k.pk, k.pk_type,
               format_type(a.atttypid, a.atttypmod) AS column_type, a.attidentity::text AS attidentity, a.attgenerated::text AS attgenerated, t.typcategory::text AS typcategory
        FROM pg_class c
        LEFT JOIN LATERAL (SELECT pa.attname AS pk, format_type(pa.atttypid, pa.atttypmod) AS pk_type
                           FROM pg_index i JOIN pg_attribute pa ON pa.attrelid = i.indrelid AND pa.attnum = i.indkey[0]
                           WHERE i.indrelid = c.oid AND i.indisprimary AND i.indnkeyatts = 1) k ON true
        LEFT JOIN pg_attribute a ON a.attrelid = c.oid AND a.attname = $2 AND a.attnum > 0 AND NOT a.attisdropped
        LEFT JOIN pg_type t ON t.oid = a.atttypid
        WHERE c.oid = $1::regclass""", func_pgweb_regclass(table=table), column, timeout=timeout_sec)
    if not info or info["relkind"] not in ("r", "p"): raise Exception("only tables can be changed here")
    if not info["pk"]: raise Exception("this needs a single-column primary key; use the SQL runner")
    if column is not None:
        if not info["column_type"]: raise Exception(f"unknown column: {column}")
        if column == info["pk"]: raise Exception("the primary key column cannot be edited here")
        if info["attgenerated"] or info["attidentity"]: raise Exception("generated and identity columns cannot be edited")
    return dict(info)

def func_pgweb_same_value(*, loaded: Any, original: Any) -> bool:
    """Compare a value as the page received it (same JSON encoding) with what the page sent back; numbers compare by value, an integer beyond 2**53 by its text (as func_pgweb_pack sent it)."""
    if loaded == original: return True
    if type(loaded) is int and isinstance(original, str): return str(loaded) == original
    if isinstance(loaded, (int, float)) and isinstance(original, (int, float)) and not isinstance(loaded, bool) and not isinstance(original, bool): return float(loaded) == float(original)
    return False

async def func_pgweb_password(*, value: Any, is_hash: bool, client_password_hasher: Any) -> str:
    """users.password as it is stored: Atom's argon2 hash of the value (is_hash), or, with is_hash off, only a value that already is an argon2 hash, so a plain password is never stored."""
    if is_hash:
        if not client_password_hasher: raise Exception("password hashing is unavailable")
        return await asyncio.to_thread(client_password_hasher.hash, str(value or ""))
    if not str(value or "").startswith("$argon2"): raise Exception("with hashing off, paste an existing argon2 hash ($argon2…); a plain password is never stored")
    return str(value)

async def func_pgweb_row_insert(*, pool: asyncpg.Pool, table: str, values: dict = None, is_hash: bool = True, client_password_hasher: Any = None, is_read_only: bool = False, timeout_sec: int = 30) -> dict:
    """Add one row and return it. values is {column: text or None}: PostgreSQL converts each text to the column's type (arrays as '{a,b}', bytea as '\\x0a1b'),
    None is NULL, and a column left out gets its default (or NULL). Generated and identity-always columns are refused; users.password is hashed as in update_cell."""
    if is_read_only: raise Exception("read-only mode: turn it off to change data")
    values = values or {}
    if not isinstance(values, dict): raise Exception("values must be an object of column: value")
    func_pgweb_ident(parts=[table])
    for column in values: func_pgweb_ident(parts=[column])
    catalog = await pool.fetch("""
        SELECT c.relkind::text AS relkind, a.attname AS name, format_type(a.atttypid, a.atttypmod) AS type, a.attidentity::text AS attidentity, a.attgenerated::text AS attgenerated
        FROM pg_class c LEFT JOIN pg_attribute a ON a.attrelid = c.oid AND a.attnum > 0 AND NOT a.attisdropped
        WHERE c.oid = $1::regclass""", func_pgweb_regclass(table=table), timeout=timeout_sec)
    if not catalog or catalog[0]["relkind"] not in ("r", "p"): raise Exception("rows can be created only in tables")
    columns = {row["name"]: row for row in catalog if row["name"]}
    for column in values:
        if column not in columns: raise Exception(f"unknown column: {column}")
        if columns[column]["attgenerated"] or columns[column]["attidentity"] == "a": raise Exception(f"{column} is filled by the database and cannot be set")
    values = dict(values)
    if table == "users" and values.get("password") not in (None, ""):
        values["password"] = await func_pgweb_password(value=values["password"], is_hash=is_hash, client_password_hasher=client_password_hasher)
    table_sql, names = func_pgweb_ident(parts=["public", table]), list(values)
    if names:
        cols_sql = ", ".join(func_pgweb_ident(parts=[name]) for name in names)
        values_sql = ", ".join(f"(${i}::text)::{columns[name]['type']}" for i, name in enumerate(names, 1))
        sql, args = f"INSERT INTO {table_sql} ({cols_sql}) VALUES ({values_sql}) RETURNING *", [None if values[name] is None else str(values[name]) for name in names]  # noqa: S608 - identifiers via func_pgweb_ident, types from pg_catalog, values as parameters
    else:
        sql, args = f"INSERT INTO {table_sql} DEFAULT VALUES RETURNING *", []  # noqa: S608 - identifier via func_pgweb_ident
    return func_pgweb_pack(records=await pool.fetch(sql, *args, timeout=timeout_sec))

async def func_pgweb_cell_update(*, pool: asyncpg.Pool, table: str, column: str, pk_value: Any, original: Any = None, value: Any = None, is_null: bool = False, is_default: bool = False,
                                 is_hash: bool = True, client_password_hasher: Any = None, is_read_only: bool = False, timeout_sec: int = 30) -> dict:
    """Change one cell, finding the row by its single-column primary key; returns the updated row. The value is text that PostgreSQL converts to the column's type
    (arrays as '{a,b}', bytea as '\\x0a1b'); is_null sets NULL, is_default the column's default. users.password is saved as Atom's argon2 hash (is_hash, the default),
    or, with is_hash off, only a value that already is an argon2 hash, so a plain password is never stored.

    The row is locked and the cell compared with the value the page loaded, so a change made meanwhile is never overwritten;
    any update that would not change exactly one row is rolled back.
    """
    if table == "users" and column == "password" and not is_null and not is_default:
        value = await func_pgweb_password(value=value, is_hash=is_hash, client_password_hasher=client_password_hasher)
    info = await func_pgweb_editable_table(pool=pool, table=table, pk_value=pk_value, column=column, is_read_only=is_read_only, timeout_sec=timeout_sec)
    table_sql, column_sql, pk_sql = func_pgweb_ident(parts=["public", table]), func_pgweb_ident(parts=[column]), func_pgweb_ident(parts=[info["pk"]])
    pk_cast, column_cast = info["pk_type"], info["column_type"]
    async with pool.acquire() as conn, conn.transaction():
        current = await conn.fetchrow(f"SELECT {column_sql} AS value FROM {table_sql} WHERE {pk_sql} = ($1::text)::{pk_cast} FOR UPDATE", str(pk_value), timeout=timeout_sec)  # noqa: S608 - identifiers via func_pgweb_ident, types from pg_catalog
        if current is None: raise Exception("row not found: it was deleted or its key changed; reload the rows")
        if not func_pgweb_same_value(loaded=orjson.loads(func_pgweb_orjson_dumps(payload={"value": current["value"]}))["value"], original=original): raise Exception("this cell changed since the rows were loaded; reload and try again")
        set_sql = "NULL" if is_null else "DEFAULT" if is_default else f"($2::text)::{column_cast}"
        args = [str(pk_value)] + ([] if is_null or is_default else ["" if value is None else str(value)])
        records = await conn.fetch(f"UPDATE {table_sql} SET {column_sql} = {set_sql} WHERE {pk_sql} = ($1::text)::{pk_cast} RETURNING *", *args, timeout=timeout_sec)  # noqa: S608 - identifiers via func_pgweb_ident, types from pg_catalog, values as parameters
        if len(records) != 1: raise Exception(f"expected to change 1 row, would change {len(records)}; nothing was saved")
    return func_pgweb_pack(records=records)

async def func_pgweb_row_delete(*, pool: asyncpg.Pool, table: str, pk_value: Any, original: dict = None, is_read_only: bool = False, timeout_sec: int = 30) -> dict:
    """Delete one row, found by its single-column primary key, only if it still matches the row the page showed (original: {column: value}).

    The row is locked first; a row changed meanwhile is refused, and any delete that would not remove exactly one row is rolled back.
    """
    info = await func_pgweb_editable_table(pool=pool, table=table, pk_value=pk_value, is_read_only=is_read_only, timeout_sec=timeout_sec)
    if not isinstance(original, dict) or not original: raise Exception("the row as shown is required, to check it did not change")
    table_sql, pk_sql, pk_cast = func_pgweb_ident(parts=["public", table]), func_pgweb_ident(parts=[info["pk"]]), info["pk_type"]
    async with pool.acquire() as conn, conn.transaction():
        current = await conn.fetchrow(f"SELECT * FROM {table_sql} WHERE {pk_sql} = ($1::text)::{pk_cast} FOR UPDATE", str(pk_value), timeout=timeout_sec)  # noqa: S608 - identifiers via func_pgweb_ident, type from pg_catalog
        if current is None: raise Exception("row not found: it was already deleted or its key changed; reload the rows")
        loaded = orjson.loads(func_pgweb_orjson_dumps(payload=dict(current)))
        if set(loaded) != set(original) or not all(func_pgweb_same_value(loaded=loaded[key], original=original[key]) for key in loaded): raise Exception("this row changed since it was loaded; reload and try again")
        records = await conn.fetch(f"DELETE FROM {table_sql} WHERE {pk_sql} = ($1::text)::{pk_cast} RETURNING {pk_sql}", str(pk_value), timeout=timeout_sec)  # noqa: S608 - identifiers via func_pgweb_ident, type from pg_catalog
        if len(records) != 1: raise Exception(f"expected to delete 1 row, would delete {len(records)}; nothing was deleted")
    return {"deleted": 1}
