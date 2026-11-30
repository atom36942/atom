# import
import json
import re
from typing import Any
import asyncpg
from .ai import func_ai_sql_generate
from .ai import func_ai_sql_limit
from .client import func_client_check
from .postgres_connection import func_postgres_acquire_clean
from .postgres_metadata import func_postgres_schema_ai_view
from .postgres_metadata import func_postgres_schema_read
from .query_runner import func_query_runner_is_read_sql
from .query_runner import func_query_runner_read_sql_check

# function
def func_postgres_query_ai_schema_prompt(*, cache_postgres_schema_ai: dict) -> list:
    """The schema as the Postgres query AI's prompt shows it: each table with its columns, types and indexes."""
    return [{"table": table_key, "relation_type": table.get("relation_type"), "columns": [{"name": column_name, "data_type": column.get("data_type"), "is_indexed": bool(column.get("is_indexed")), "index_methods": column.get("index_methods") or [], "is_primary": bool(column.get("is_primary")), "is_unique": bool(column.get("is_unique"))} for column_name, column in sorted(table.get("columns", {}).items())]} for table_key, table in sorted((cache_postgres_schema_ai or {}).items())]

def func_postgres_query_ai_blocked_message(*, message: str) -> str:
    """The message shown when the AI returned no SQL: its own, unless empty or claiming success."""
    message = str(message or "").strip()
    if not message or re.search(r"\b(success|successfully|generated|done|created)\b", message, flags=re.IGNORECASE): return "Could not generate a safe SQL query. Please mention a valid object. Filters must use indexed columns."
    return message

def func_postgres_query_ai_table_key(*, value: str, cache_postgres_schema_ai: dict) -> str:
    """The schema key ("public.users") of a table name the AI wrote, quoted or not, any case; "" when unknown."""
    value = re.sub(r"\s*\.\s*", ".", str(value or "").strip().strip('"'))
    if not value: return ""
    lookup = {key.lower(): key for key in (cache_postgres_schema_ai or {})}
    lookup.update({str(table.get("table_name") or key.split(".")[-1]).lower(): key for key, table in (cache_postgres_schema_ai or {}).items()})
    return lookup.get(value.lower(), "")

def func_postgres_query_ai_column_name(*, table_key: str, value: str, cache_postgres_schema_ai: dict) -> str:
    """The real name of a column the AI wrote (quoted or not, any case) in table_key; "" when unknown."""
    value = str(value or "").strip().strip('"')
    if not table_key or not value: return ""
    return {column.lower(): column for column in (cache_postgres_schema_ai.get(table_key, {}).get("columns") or {})}.get(value.lower(), "")

def func_postgres_query_ai_validate_sql(*, sql: str, default_limit: int, max_limit: int, cache_postgres_schema_ai: dict) -> str:
    """The AI's Postgres SQL, checked: one read statement (func_query_runner_read_sql_check), only known tables, WHERE filters only on indexed columns; its LIMIT kept within max_limit (func_ai_sql_limit)."""
    sql = func_query_runner_read_sql_check(sql=sql)
    known_tables = set(cache_postgres_schema_ai or {})
    alias_to_table = {}
    for raw_table, raw_alias in re.findall(r'\b(?:from|join)\s+((?:"[^"]+"|\w+)(?:\s*\.\s*(?:"[^"]+"|\w+))?)(?:\s+(?:as\s+)?("[^"]+"|\w+))?', sql, flags=re.IGNORECASE):
        parts = [part.strip().strip('"') for part in raw_table.split(".")]
        table_key = ".".join(parts) if len(parts) > 1 else f"public.{parts[0]}"
        table_key = func_postgres_query_ai_table_key(value=table_key, cache_postgres_schema_ai=cache_postgres_schema_ai) or table_key
        if table_key not in known_tables: raise Exception(f"AI generated SQL for unknown object: {table_key}")
        alias = raw_alias.strip().strip('"') if raw_alias else parts[-1]
        if alias.lower() in {"where", "join", "on", "group", "order", "limit"}: alias = parts[-1]
        alias_to_table[alias] = table_key
    if where_match := re.search(r'\bwhere\b(.+?)(?:\bgroup\s+by\b|\border\s+by\b|\blimit\b|$)', sql, flags=re.IGNORECASE | re.DOTALL):
        for quoted_alias, plain_alias, quoted_column, plain_column, _operator in re.findall(r'(?:(?:"([^"]+)"|(\w+))\s*\.\s*)?(?:"([^"]+)"|(\w+))\s*(=|<>|!=|>=|<=|>|<|\bILIKE\b|\bLIKE\b|\bIN\b|\bBETWEEN\b)', where_match.group(1), flags=re.IGNORECASE):
            alias, column = quoted_alias or plain_alias, quoted_column or plain_column
            candidate_tables = [alias_to_table[alias]] if alias and alias in alias_to_table else list(alias_to_table.values())
            matches = [cache_postgres_schema_ai[table_key]["columns"][name] for table_key in candidate_tables if (name := func_postgres_query_ai_column_name(table_key=table_key, value=column, cache_postgres_schema_ai=cache_postgres_schema_ai))]
            if not matches: raise Exception(f"AI generated filter on unknown column: {column}")
            if not any(match.get("is_indexed") for match in matches): raise Exception(f"AI generated filter on non-indexed column: {column}")
    return f"{func_ai_sql_limit(sql=sql, default_limit=default_limit, max_limit=max_limit).rstrip(';')};"

async def func_postgres_query_ai(*, ai: str, client_ai: Any, model: str, client_postgres: asyncpg.Pool | None, cache_postgres_schema: dict, config_query_runner_rows_max: int, question: str, execute: bool = False) -> dict:
    """A safe PostgreSQL SELECT for a question, from one model (ai, its client_ai from func_ai_client, model from config_ai_model_<ai>) given the database schema, checked by func_postgres_query_ai_validate_sql.
    With execute, also runs it through func_postgres_query_runner_read (read-only transaction, 30 s timeout, row limit) and returns its rows."""
    func_client_check(client=client_postgres, name="postgres")
    default_limit, max_limit = 10, config_query_runner_rows_max
    cache_postgres_schema_ai = func_postgres_schema_ai_view(cache_postgres_schema=cache_postgres_schema or await func_postgres_schema_read(client_postgres=client_postgres))
    prompt = "\n".join([
        "You generate safe PostgreSQL SELECT SQL for an internal read-only query runner.",
        "",
        "Rules:",
        "1. Return JSON only in the requested schema.",
        "2. If the request cannot be answered safely, return sql null and a short message.",
        "3. Generate only SELECT or WITH SQL.",
        "4. Use only objects and columns from the schema below.",
        f"5. If the user asks for a limit, use that LIMIT up to {max_limit}. If the user does not ask for a limit, use LIMIT {default_limit}.",
        "6. Prefer public schema objects without schema qualification when schema_name is public.",
        "7. Do not drop user intent. If the user asks for a specific value, place, customer, port, country, status, date, or other filter, include that filter.",
        "8. WHERE filters must use indexed columns. If the request requires filtering on a non-indexed column or no matching indexed column is clear, return sql null and ask admin to create an index or mention the indexed column.",
        "9. For text prefix search, use ILIKE 'value%'. Avoid broad contains search unless the column has a gin index.",
        "10. Limit-only SELECT from an explicitly named object is allowed and does not need an indexed filter.",
        "11. Do not use INSERT, UPDATE, DELETE, DROP, ALTER, CREATE, TRUNCATE, COPY, or multiple statements.",
        "",
        "User question:",
        str(question or "").strip(),
        "",
        "Schema:",
        json.dumps(func_postgres_query_ai_schema_prompt(cache_postgres_schema_ai=cache_postgres_schema_ai), separators=(",", ":")),
    ])
    data = await func_ai_sql_generate(ai=ai, client=client_ai, model=model, prompt=prompt, name="postgres_query_generator")
    if not data.get("sql"): return {"sql": None, "message": func_postgres_query_ai_blocked_message(message=data.get("message")), "warnings": data.get("warnings") or []}
    sql = func_postgres_query_ai_validate_sql(sql=data.get("sql"), default_limit=default_limit, max_limit=max_limit, cache_postgres_schema_ai=cache_postgres_schema_ai)
    if not execute: return {"sql": sql, "message": "SQL generated in the editor. Review before Run or Export.", "warnings": data.get("warnings") or []}
    rows = await func_postgres_query_runner_read(client_postgres=client_postgres, config_query_runner_rows_max=config_query_runner_rows_max, sql=sql)
    return {"sql": sql, "message": f"SQL generated and run read-only: {len(rows)} rows.", "warnings": data.get("warnings") or [], "rows": rows}

async def func_postgres_query_runner_read(*, client_postgres: asyncpg.Pool | None, config_query_runner_rows_max: int, sql: str) -> list:
    """Runs a read-only PostgreSQL SELECT/WITH query and returns row mappings up to the configured limit."""
    sql = func_query_runner_read_sql_check(sql=sql)
    func_client_check(client=client_postgres, name="postgres")
    timeout_sec = 30
    async with func_postgres_acquire_clean(client_postgres=client_postgres) as conn:
        async with conn.transaction(readonly=True):
            await conn.execute(f"SET LOCAL statement_timeout = '{timeout_sec * 1000}ms'")
            stmt = await conn.prepare(f"SELECT * FROM ({sql}\n) AS postgres_query LIMIT $1")  # noqa: S608 - admin SQL runner by design, read-only transaction
            records = await stmt.fetch(config_query_runner_rows_max, timeout=timeout_sec)
    return [dict(row) for row in records]

def func_postgres_write_sql_check(*, sql: str) -> str:
    """The admin write runner's rule, admin's included: one INSERT, UPDATE or DELETE (the schema comes only from config_postgres_schema_<name>, so no DROP, TRUNCATE, ALTER, CREATE, GRANT, DO or other commands), UPDATE and DELETE with a WHERE, no RETURNING.
    Quoted text, dollar-quoted text and comments are stripped first, so a value never trips the check. Returns the SQL to run (a trailing ; dropped)."""
    bare = re.sub(r"--[^\n]*|/\*.*?\*/|\$(\w*)\$.*?\$\1\$|'(?:[^']|'')*'|\"(?:[^\"]|\"\")*\"", " ", str(sql or ""), flags=re.S).strip().rstrip(";").strip()
    if not bare: raise Exception("SQL required")
    if ";" in bare: raise Exception("one statement only")
    if func_query_runner_is_read_sql(sql=bare): raise Exception("read SQL must use /admin/postgres-query-runner-read")
    first = bare.lstrip("(").split(None, 1)[0].lower()
    if first not in ("insert", "update", "delete"): raise Exception(f"{first.upper()} is not allowed: the write runner takes INSERT, UPDATE or DELETE only (the schema comes from config_postgres_schema_<name>)")
    if re.search(r"\breturning\b", bare, re.I): raise Exception("RETURNING is not allowed in write mode")
    if first in ("update", "delete") and not re.search(r"\bwhere\b", bare, re.I): raise Exception(f"{first.upper()} needs a WHERE")
    return str(sql).strip().rstrip(";").strip()

async def func_postgres_query_runner_write(*, client_postgres: asyncpg.Pool | None, sql: str) -> str:
    """Runs one write SQL statement (func_postgres_write_sql_check) against the PostgreSQL instance and returns the result command tag."""
    func_client_check(client=client_postgres, name="postgres")
    sql = func_postgres_write_sql_check(sql=sql)
    async with func_postgres_acquire_clean(client_postgres=client_postgres) as conn:
        result = await conn.execute(sql, timeout=15)
    return result
