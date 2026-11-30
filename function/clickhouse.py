# import
import json
import re
from typing import Any
from collections.abc import AsyncIterator
from .ai import func_ai_sql_generate
from .ai import func_ai_sql_limit
from .client import func_client_check
from .export import func_export_csv_stream
from .export import func_export_limit_check
from .export import func_export_stream_started
from .query_runner import func_query_runner_is_read_sql
from .query_runner import func_query_runner_read_sql_check

# function
def func_clickhouse_query_runner_read_sql(*, sql: str, limit: int) -> str:
    """Validate a ClickHouse read query and wrap it with a server-side row limit."""
    sql = func_query_runner_read_sql_check(sql=sql)
    return f"SELECT * FROM ({sql}\n) AS clickhouse_query LIMIT {int(limit)}"  # noqa: S608 - admin SQL runner by design, limit is an integer

def func_clickhouse_read_settings(*, client_clickhouse: Any) -> dict:
    """Keep server-enforced read-only profiles without trying to change them."""
    settings = {"readonly": 1, "max_execution_time": 30}
    readonly = client_clickhouse.server_settings.get("readonly")
    if readonly is not None and str(readonly.value) in {"1", "2"}:
        # Both modes prohibit writes; mode 2 also prohibits changing readonly.
        settings.pop("readonly")
    return settings

async def func_clickhouse_query_runner_read(*, client_clickhouse: Any, config_query_runner_rows_max: int, sql: str) -> list:
    """Run a read-only ClickHouse query and return row mappings up to the configured limit."""
    func_client_check(client=client_clickhouse, name="clickhouse")
    sql = func_clickhouse_query_runner_read_sql(sql=sql, limit=config_query_runner_rows_max)
    result = await client_clickhouse.query(sql, settings=func_clickhouse_read_settings(client_clickhouse=client_clickhouse))
    return [dict(zip(result.column_names, row, strict=True)) for row in result.result_rows]

async def func_clickhouse_query_runner_write(*, client_clickhouse: Any, sql: str) -> str:
    """Run one non-read ClickHouse statement and return its command result."""
    func_client_check(client=client_clickhouse, name="clickhouse")
    sql = str(sql or "").strip().rstrip(";").strip()
    if not sql: raise Exception("SQL is required")
    if ";" in sql: raise Exception("Only one SQL statement is allowed")
    if func_query_runner_is_read_sql(sql=sql): raise Exception("read SQL must use /admin/clickhouse-query-runner-read")
    result = await client_clickhouse.command(sql, settings={"max_execution_time": 30})
    return str(result)

async def func_clickhouse_schema_read(*, client_clickhouse: Any) -> dict:
    """Read the ClickHouse schema: {table: {column: {data_type, is_primary_key, is_sorting_key}}}; compact enough for AI prompts as is."""
    func_client_check(client=client_clickhouse, name="clickhouse")
    result = await client_clickhouse.query("""
        SELECT database, table, name, type, is_in_primary_key, is_in_sorting_key
        FROM system.columns
        WHERE database = currentDatabase()
        ORDER BY database, table, position
    """)
    schema = {}
    for database, table, name, data_type, is_primary, is_sorting in result.result_rows:
        schema.setdefault(f"{database}.{table}", {})[name] = {"data_type": data_type, "is_primary_key": bool(is_primary), "is_sorting_key": bool(is_sorting)}
    return schema

def func_clickhouse_query_ai_validate_sql(*, sql: str, schema: dict, default_limit: int, max_limit: int) -> str:
    """The AI's ClickHouse SQL, checked: one read statement (func_query_runner_read_sql_check), no FORMAT, INTO OUTFILE or SETTINGS, only known tables; its LIMIT kept within max_limit (func_ai_sql_limit)."""
    sql = func_query_runner_read_sql_check(sql=sql)
    if re.search(r"\b(format|into\s+outfile|settings)\b", sql, flags=re.IGNORECASE): raise Exception("AI generated unsupported ClickHouse SQL.")
    known = {name.lower(): name for name in schema} | {name.split(".", 1)[-1].lower(): name for name in schema}
    for raw_table in re.findall(r"\b(?:from|join)\s+(`[^`]+`|[A-Za-z_]\w*(?:\s*\.\s*(?:`[^`]+`|[A-Za-z_]\w*))?)", sql, flags=re.IGNORECASE):
        if (table_name := re.sub(r"\s*\.\s*", ".", raw_table.replace("`", ""))).lower() not in known: raise Exception(f"AI generated SQL for unknown object: {table_name}")
    return func_ai_sql_limit(sql=sql, default_limit=default_limit, max_limit=max_limit)

async def func_clickhouse_query_ai(*, ai: str, client_ai: Any, model: str, client_clickhouse: Any, cache_clickhouse_schema: dict, config_query_runner_rows_max: int, question: str, execute: bool = False) -> dict:
    """Schema-aware, read-only ClickHouse SQL for a question from one model (ai, client_ai, model as func_postgres_query_ai), checked by func_clickhouse_query_ai_validate_sql; with execute, also its rows."""
    func_client_check(client=client_clickhouse, name="clickhouse")
    default_limit, max_limit = 10, int(config_query_runner_rows_max)
    schema = cache_clickhouse_schema or await func_clickhouse_schema_read(client_clickhouse=client_clickhouse)
    if not schema: raise Exception("clickhouse schema is empty")
    prompt = "\n".join([
        "You generate safe ClickHouse SQL for an internal read-only query runner.",
        "Return JSON only in the requested schema.",
        "Generate exactly one SELECT or WITH statement. Never generate mutations, DDL, settings, or FORMAT clauses.",
        "Use only tables and columns in the supplied schema and use ClickHouse syntax and functions.",
        f"Use LIMIT {default_limit} unless requested; never exceed LIMIT {max_limit}.",
        "Prefer sorting-key or primary-key columns for filters when they satisfy the request.",
        "If the request cannot be answered from the schema, return sql null and explain briefly.",
        f"User question: {str(question or '').strip()}",
        f"Schema: {json.dumps(schema, separators=(',', ':'))}",
    ])
    data = await func_ai_sql_generate(ai=ai, client=client_ai, model=model, prompt=prompt, name="clickhouse_query_generator")
    if not data.get("sql"): return {"sql": None, "message": str(data.get("message") or "").strip() or "Could not generate a safe ClickHouse query for the supplied schema.", "warnings": data.get("warnings") or []}
    sql = func_clickhouse_query_ai_validate_sql(sql=data["sql"], schema=schema, default_limit=default_limit, max_limit=max_limit)
    if not execute: return {"sql": f"{sql};", "message": "SQL generated in the editor. Review before Run or Export.", "warnings": data.get("warnings") or []}
    rows = await func_clickhouse_query_runner_read(client_clickhouse=client_clickhouse, config_query_runner_rows_max=config_query_runner_rows_max, sql=sql)
    return {"sql": f"{sql};", "message": f"SQL generated and run read-only: {len(rows)} rows.", "warnings": data.get("warnings") or [], "rows": rows}

async def func_clickhouse_export(*, client_clickhouse: Any, config_export_rows_max: int, sql: str, limit: int | None = None) -> AsyncIterator[str]:
    """Every ClickHouse CSV export: one read-only SELECT/WITH, at most config_export_rows_max rows (a server-side LIMIT), read as row blocks and streamed through func_export_csv_stream."""
    func_client_check(client=client_clickhouse, name="clickhouse")
    sql = func_clickhouse_query_runner_read_sql(sql=sql, limit=func_export_limit_check(config_export_rows_max=config_export_rows_max, limit=limit))
    async def chunks():
        stream = await client_clickhouse.query_row_block_stream(sql, settings=func_clickhouse_read_settings(client_clickhouse=client_clickhouse))
        async with stream:
            async for chunk in func_export_csv_stream(batches=stream, columns=list(stream.source.column_names)): yield chunk    # each block is a batch of rows
    return await func_export_stream_started(chunks=chunks())
