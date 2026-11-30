# import
from typing import Any
import asyncpg
from .client import func_client_check
from .postgres_page import func_postgres_page_after_next
from .postgres_page import func_postgres_page_keys
from .postgres_page import func_postgres_page_limit_check
from .postgres_page import func_postgres_page_tail
from .postgres_query import func_postgres_identifier_check
from .postgres_query import func_postgres_read_blocked
from .postgres_query import func_postgres_where_build

# function
async def func_postgres_table_column_groupby_read(*, client_postgres: asyncpg.Pool | None, config_sql_read_rows_max: int, config_page_offset_max: int = 10000, cache_postgres_schema: dict, table: str, column: Any, limit: int, after: Any = None, page: int | None = None, agg: str = "count", agg_column: str = "*", order: str = "count desc", filter: list = None, read_blocked: list | None = None) -> dict:
    """Rows per value of one or more columns with an aggregate (count, sum, avg, min, max): {"obj_list", "after"}, one page after the cursor (func_postgres_page_keys over the result columns, the group columns as tie-breakers), or page N with page (OFFSET, within config_page_offset_max rows)."""
    func_client_check(client=client_postgres, name="postgres")
    func_postgres_page_limit_check(limit=limit, max_limit=config_sql_read_rows_max)
    if table not in cache_postgres_schema: raise Exception(f"table '{table}' not found")
    cols = [column] if isinstance(column, str) else list(column or [])
    if not cols: raise Exception("at least one column must be specified")
    blocked_cols = func_postgres_read_blocked(read_blocked=read_blocked)    # Atom's routes pass the table's read_blocked for their group (func_object_access)
    for c in cols:
        func_postgres_identifier_check(name=c)
        if c in blocked_cols: raise Exception(f"reading column '{c}' is blocked")
        if c not in cache_postgres_schema[table]: raise Exception(f"column '{c}' not found in table: {table}")
    agg = (agg or "count").lower()
    if agg not in ["count", "sum", "avg", "min", "max"]: raise Exception(f"unsupported agg: {agg}")
    if agg_column != "*":
        func_postgres_identifier_check(name=agg_column)
        if agg_column in blocked_cols: raise Exception(f"reading column '{agg_column}' is blocked")
        if agg_column not in cache_postgres_schema[table]: raise Exception(f"column '{agg_column}' not found in table: {table}")
    where_clause, values = await func_postgres_where_build(cache_postgres_schema=cache_postgres_schema, table=table, filter=filter or [], prefix="x.", read_blocked=[*blocked_cols])
    select_exprs, group_exprs, unnest_clauses = [], [], []
    for c in cols:
        dt = cache_postgres_schema.get(table, {}).get(c, {}).get("datatype", "text").lower()
        is_array = "[]" in dt or "array" in dt
        if is_array:
            alias_c = f"{c}_item"
            unnest_clauses.append(f'CROSS JOIN LATERAL unnest(x."{c}") "{alias_c}"')
            select_exprs.append(f'"{alias_c}" AS "{c}"')
            group_exprs.append(f'"{alias_c}"')
        else:
            select_exprs.append(f'x."{c}" AS "{c}"')
            group_exprs.append(f'x."{c}"')
    agg_field = "count" if agg == "count" and agg_column == "*" else (f"{agg}_{agg_column}" if agg_column != "*" else agg)
    agg_col_sql = f'x."{agg_column}"' if agg_column != "*" else "*"
    select_exprs.append(f'{agg.upper()}({agg_col_sql}) AS "{agg_field}"')
    agg_type = {"count": "bigint", "sum": "numeric", "avg": "numeric"}.get(agg) or cache_postgres_schema[table].get(agg_column, {}).get("datatype", "numeric")
    columns = {c: {"datatype": str(cache_postgres_schema[table][c].get("datatype", "text")).removesuffix("[]"), "is_nullable": "YES"} for c in cols}
    columns[agg_field] = {"datatype": agg_type, "is_nullable": "YES"}
    words = (order or "count desc").strip().lower().split()
    direction = "desc" if "desc" in words else "asc"
    if words and words[0] in ("count", agg, agg_field): first = agg_field
    elif words and words[0] == "item": first = cols[0]
    elif words and words[0] in cols: first = words[0]
    else: first, direction = agg_field, "desc"
    keys = func_postgres_page_keys(order=", ".join([f"{first} {direction}", *[f"{c} asc" for c in cols if c != first]]), columns=columns, alias="g.")
    select_sql = ", ".join(select_exprs)
    group_sql = ", ".join(group_exprs)
    source_sql = f' {" ".join(unnest_clauses)}' if unnest_clauses else ""
    after_sql, tail_sql = func_postgres_page_tail(keys=keys, after=after, page=page, limit=limit, values=values, offset_max=config_page_offset_max)
    sql = f'SELECT * FROM (SELECT {select_sql} FROM "{table}" x{source_sql} {where_clause} GROUP BY {group_sql}) g {"WHERE " + after_sql if after_sql else ""} {tail_sql}'  # noqa: S608 - identifiers pattern-checked and quoted, values bound as $n
    async with client_postgres.acquire() as conn:
        rows = await conn.fetch(sql, *values)
    return {"obj_list": [dict(row) for row in rows[:limit]], "after": func_postgres_page_after_next(keys=keys, rows=rows, limit=limit)}

async def func_postgres_table_column_distinct_read(*, client_postgres: asyncpg.Pool | None, config_sql_read_rows_max: int, config_page_offset_max: int = 10000, cache_postgres_schema: dict, table: str, column: str, limit: int, after: Any = None, page: int | None = None, order: str = "item asc", filter: list = None, read_blocked: list | None = None) -> dict:
    """The distinct values of one column (each element of an array column): {"item_list", "after"}, one page after the cursor, or page N with page (OFFSET, within config_page_offset_max rows)."""
    func_client_check(client=client_postgres, name="postgres")
    func_postgres_page_limit_check(limit=limit, max_limit=config_sql_read_rows_max)
    if table not in cache_postgres_schema: raise Exception(f"table '{table}' not found")
    blocked_cols = func_postgres_read_blocked(read_blocked=read_blocked)    # Atom's routes pass the table's read_blocked for their group (func_object_access)
    if column in blocked_cols: raise Exception(f"reading column '{column}' is blocked")
    func_postgres_identifier_check(name=column)
    if column not in cache_postgres_schema[table]: raise Exception(f"column '{column}' not found in table: {table}")
    where_clause, values = await func_postgres_where_build(cache_postgres_schema=cache_postgres_schema, table=table, filter=filter or [], prefix="x.", read_blocked=[*blocked_cols])
    datatype = cache_postgres_schema[table][column].get("datatype", "text").lower()
    is_array = "[]" in datatype or "array" in datatype
    q_col = f'"{column}"'
    keys = func_postgres_page_keys(order=f'item {"desc" if "desc" in (order or "").lower() else "asc"}', columns={"item": {"datatype": datatype.removesuffix("[]"), "is_nullable": "YES"}}, alias="d.")
    source_sql = f'CROSS JOIN LATERAL unnest(x.{q_col}) item_col' if is_array else ""
    item_sql = "item_col" if is_array else f'x.{q_col}'
    after_sql, tail_sql = func_postgres_page_tail(keys=keys, after=after, page=page, limit=limit, values=values, offset_max=config_page_offset_max)
    sql = f'SELECT d.item FROM (SELECT DISTINCT {item_sql} AS item FROM "{table}" x {source_sql} {where_clause}) d {"WHERE " + after_sql if after_sql else ""} {tail_sql}'  # noqa: S608 - identifiers pattern-checked and quoted, values bound as $n
    async with client_postgres.acquire() as conn:
        rows = await conn.fetch(sql, *values)
    return {"item_list": [row["item"] for row in rows[:limit]], "after": func_postgres_page_after_next(keys=keys, rows=rows, limit=limit)}
