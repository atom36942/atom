# import
import re
from decimal import Decimal
from typing import Any
from urllib.parse import urlsplit
from urllib.parse import urlunsplit
import asyncpg
import orjson

# function
CHUNK_BYTES = 65536    # copies, dumps and CSV exports are streamed in 64 KB chunks

def func_pgweb_ident(*, parts: list) -> str:
    """Quote PostgreSQL identifiers: any name a table or column can have (capitals, spaces, hyphens, quotes), embedded quotes doubled; empty parts are skipped."""
    out = []
    for item in parts:
        if item in (None, ""): continue
        item = str(item)
        if "\x00" in item: raise Exception(f"invalid identifier: {item!r}")
        out.append('"' + item.replace('"', '""') + '"')
    return ".".join(out)

def func_pgweb_regclass(*, table: str) -> str:
    """A public table's name as regclass text, quoted, so capitals and other characters name the table exactly."""
    return func_pgweb_ident(parts=["public", table])

PGWEB_CUT_BYTES = 16384    # a grid cell over this size comes as a preview; the page reads the whole row when it needs the real value
PGWEB_CUT_PREVIEW = 1000    # characters in a cut value's preview (the grid shows 500)

def func_pgweb_cut_kind(*, column_type: str) -> str:
    """How a column's size is measured without reading the value: octet_length for text types (the stored size), pg_column_size for json, jsonb and xml; '' for columns never cut."""
    column_type = str(column_type or "").lower()
    if column_type == "text" or column_type.startswith("character varying"): return "octet_length"
    if column_type in ("json", "jsonb", "xml"): return "pg_column_size"
    return ""

def func_pgweb_cut_python(*, rows: list) -> list:
    """Cut long values of rows already read (a first page read before the table's column types are known); returns [[row, column], ...] of the cells now holding a preview."""
    cut = []
    for row_index, row in enumerate(rows):
        for column_index, value in enumerate(row):
            if isinstance(value, str): text = value
            elif isinstance(value, (dict, list)): text = orjson.dumps(value, default=lambda value: func_pgweb_jsonable(value=value)).decode()
            else: continue
            if len(text) > PGWEB_CUT_BYTES // 4 and len(text.encode()) > PGWEB_CUT_BYTES:
                row[column_index] = text[:PGWEB_CUT_PREVIEW]
                cut.append([row_index, column_index])
    return cut

def func_pgweb_jsonable(*, value: Any) -> Any:
    """Convert PostgreSQL values unsupported by the JSON encoder; numeric (Decimal, the commonest) is checked first."""
    if type(value) is Decimal: return str(value)
    if value is None or isinstance(value, (bool, float, str)): return value
    if isinstance(value, int): return value if abs(value) <= PGWEB_INT_SAFE else str(value)
    if isinstance(value, (bytes, bytearray, memoryview)): return "\\x" + bytes(value).hex()
    if isinstance(value, dict): return {str(key): func_pgweb_jsonable(value=item) for key, item in value.items()}
    if isinstance(value, (list, tuple, set)): return [func_pgweb_jsonable(value=item) for item in value]
    if hasattr(value, "isoformat"):
        try: return value.isoformat()
        except (TypeError, ValueError): pass
    return str(value)

def func_pgweb_orjson_dumps(*, payload: dict) -> bytes:
    """Fast C/Rust JSON serialization with automatic fallback for PostgreSQL data types."""
    return orjson.dumps(payload, default=lambda value: func_pgweb_jsonable(value=value))

PGWEB_INT_SAFE = 9007199254740991    # 2**53 - 1: the largest integer a browser's JSON.parse keeps exactly

def func_pgweb_pack(*, records: Any) -> dict:
    """Pack asyncpg records for the browser grid: {cols, rows as lists}. An integer beyond 2**53 (bigint ids, counters) becomes its decimal text, since orjson writes it
    as a JSON number the browser would round; only integer columns are scanned (found by their first non-null value), so other columns cost nothing."""
    if not records: return {"cols": [], "rows": []}
    cols = [str(k) for k in records[0].keys()]
    rows = [list(r.values()) for r in records]
    for index in range(len(cols)):
        first = next((row[index] for row in rows if row[index] is not None), None)
        if type(first) is not int: continue
        for row in rows:
            value = row[index]
            if type(value) is int and not -PGWEB_INT_SAFE <= value <= PGWEB_INT_SAFE: row[index] = str(value)
    return {"cols": cols, "rows": rows}

def func_pgweb_dsn_safe(*, dsn: str) -> str:
    """Return connection context without exposing the password."""
    try:
        parsed = urlsplit(dsn)
        if not parsed.scheme: return dsn
        auth = parsed.username or ""
        if parsed.password is not None: auth += ":***"
        if auth: auth += "@"
        host = parsed.hostname or ""
        if ":" in host and not host.startswith("["): host = f"[{host}]"
        port = f":{parsed.port}" if parsed.port else ""
        return urlunsplit((parsed.scheme, f"{auth}{host}{port}", parsed.path, parsed.query, parsed.fragment))
    except Exception: return "connection URL unavailable"

PGWEB_SQL_SKIP = re.compile(r"""--[^\n]*|/\*.*?\*/|(?<![\w$])[eE]'(?:[^'\\]|\\.|'')*'|'(?:[^']|'')*'|"(?:[^"]|"")*"|(\$(?:[A-Za-z_][A-Za-z0-9_]*)?\$).*?\1""", re.S)    # comments, string literals (E'', dollar-quoted), quoted names
PGWEB_TRANSACTION_CONTROL = re.compile(r"(begin|start\s+transaction|commit|end|rollback|abort|savepoint|release|prepare\s+transaction|set\s+transaction|set\s+session\s+characteristics|do|call)\b")    # statements that end, open or redefine the read-only transaction (DO and CALL can COMMIT inside)

def func_pgweb_sql_statements(*, sql: str) -> list:
    """The statements of a script, lower case on one line each, with comments removed and literals and quoted names blanked, so a ; or keyword inside a string never splits or hides a statement."""
    text = PGWEB_SQL_SKIP.sub(lambda match: " " if match.group(0).startswith(("--", "/*")) else " '' ", sql).lower()
    return [statement for part in text.split(";") if (statement := " ".join(part.split()))]

def func_pgweb_write_check(*, sql: str, is_confirmed: bool = False, is_read_only: bool = False) -> None:
    """Refuse empty SQL; in read-only mode any transaction control (BEGIN, COMMIT, ROLLBACK, SET TRANSACTION, SET SESSION CHARACTERISTICS, DO, CALL, ...) or a mention of transaction_read_only, which could end or lift the read-only transaction; otherwise DROP, TRUNCATE or UPDATE/DELETE without WHERE unless confirmed.
    Each statement of a script is checked, comments and literals removed; EXPLAIN ANALYZE runs its statement, and a WITH can hide an UPDATE or DELETE, so both count."""
    if not sql or not sql.strip(): raise Exception("sql is required")
    statements = func_pgweb_sql_statements(sql=sql)
    if is_read_only:
        if "transaction_read_only" in sql.lower() or any(PGWEB_TRANSACTION_CONTROL.match(statement) for statement in statements): raise Exception("read-only mode refuses transaction control (BEGIN, COMMIT, ROLLBACK, SET TRANSACTION, DO, CALL, ...): turn read-only off to run it")
        return
    if is_confirmed: return
    for statement in statements:
        statement = re.sub(r"^explain\s+(\([^)]*analyze[^)]*\)|analyze)\s*(verbose\s+)?", "", statement)    # EXPLAIN ANALYZE executes what follows
        writes = statement.startswith(("update ", "delete ")) or (statement.startswith("with ") and re.search(r"\b(update|delete)\b", statement))
        if statement.startswith(("truncate", "drop ")) or (writes and " where " not in statement): raise Exception("unbounded_write")

def func_pgweb_select_body(*, sql: str) -> str | None:
    """The SQL without trailing semicolons when it reads rows (SELECT, WITH, VALUES, TABLE, or one in parentheses), so it can run inside SELECT * FROM (...) or COPY (...); None for anything else."""
    body = str(sql or "").strip()
    while body.endswith(";"): body = body[:-1].rstrip()
    lead = re.sub(r"^(?:\s+|--[^\n]*(?:\n|$)|/\*.*?\*/|\()*", "", body, flags=re.S)
    return body if re.match(r"(select|with|values|table)\b", lead[:8], re.I) else None

async def func_pgweb_column_type(*, pool: asyncpg.Pool, table: str, column: str, timeout_sec: int = 30) -> str:
    """Full type of a public table's column (e.g. numeric(10,2)), or None when the column does not exist."""
    return await pool.fetchval("SELECT format_type(atttypid, atttypmod) FROM pg_attribute WHERE attrelid = $1::regclass AND attname = $2 AND attnum > 0 AND NOT attisdropped", func_pgweb_regclass(table=table), column, timeout=timeout_sec)

def func_pgweb_latest_first(*, pk: str, pk_type: str) -> bool:
    """A table keyed by an integer id opens newest first."""
    return bool(pk == "id" and any(kind in str(pk_type or "").lower() for kind in ("smallint", "integer", "bigint", "smallserial", "serial", "bigserial")))
