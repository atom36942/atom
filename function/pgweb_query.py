# import
import asyncio
import csv
import io
import re
from contextlib import nullcontext
from contextlib import suppress
from datetime import UTC
from datetime import datetime
from typing import Any
import asyncpg
import orjson
from .export import func_export_stream_started
from .pgweb_common import CHUNK_BYTES
from .pgweb_common import func_pgweb_ident
from .pgweb_common import func_pgweb_jsonable
from .pgweb_common import func_pgweb_orjson_dumps
from .pgweb_common import func_pgweb_pack
from .pgweb_common import func_pgweb_select_body
from .pgweb_common import func_pgweb_write_check
from .postgres_connection import func_postgres_acquire_clean

# function
PGWEB_RESULT_MAX_ROWS = 10000    # the query runner shows at most this many rows ...
PGWEB_RESULT_MAX_BYTES = 16 * 1024 * 1024    # ... and at most this much data (as JSON), whichever comes first; Download streams every row
PGWEB_WRAP_ERRORS = (asyncpg.PostgresSyntaxError, asyncpg.FeatureNotSupportedError)    # SQL that reads rows but cannot be wrapped (SELECT INTO, a WITH that writes, a script): it runs as typed instead

async def func_pgweb_query(*, pool: asyncpg.Pool, sql: str, is_confirmed: bool = False, is_read_only: bool = False, is_explain: bool = False,
                           query_id: str = None, active_queries: dict = None, timeout_sec: int = 30) -> dict:
    """Execute query-runner SQL with write guards and optional read-only mode. is_explain: the page's Explain, which must stay one statement
    (a script would run its other statements, which Explain promises not to).
    SQL that reads rows runs as SELECT * FROM (<sql>) LIMIT 10001 in one cached statement: no cursor, so PostgreSQL may use parallel workers (it never does for a cursor:
    count(*) of 1M rows 17 vs 37 ms), no transaction, and a query run again takes one round trip. Read-only mode on the read-only pool (pool.atom_read_only) needs no transaction either;
    on another pool it runs in a read-only transaction. Other SQL (writes, DDL, scripts, EXPLAIN, SHOW) is prepared and run as typed.
    Rows come back up to PGWEB_RESULT_MAX_ROWS and PGWEB_RESULT_MAX_BYTES, so a result never outgrows the browser: {"truncated": True, "limit": "rows" or "size"} says it was cut.
    The rows of a result set are an orjson.Fragment (their JSON array, serialised once while measuring), which the response embeds without serialising them again."""
    func_pgweb_write_check(sql=sql, is_confirmed=is_confirmed, is_read_only=is_read_only)
    result_limit = PGWEB_RESULT_MAX_ROWS
    body = None if is_explain else func_pgweb_select_body(sql=sql)
    read_only_tx = bool(is_read_only) and not getattr(pool, "atom_read_only", False)
    def rows(records):
        out = func_pgweb_pack(records=records[:result_limit])
        out["truncated"], out["limit"] = len(records) > result_limit, "rows" if len(records) > result_limit else None
        size, dumped = 0, []
        for row in out["rows"]:    # a page the browser can hold: big values could make 10,000 rows hundreds of MB
            dumped.append(func_pgweb_orjson_dumps(payload=row))
            size += len(dumped[-1])
            if size > PGWEB_RESULT_MAX_BYTES:
                dumped.pop()
                out["truncated"], out["limit"] = True, "size"
                break
        out["rows"] = orjson.Fragment(b"[" + b",".join(dumped) + b"]")    # each row was serialised once to measure it; the response embeds those bytes as they are
        return out
    async with func_postgres_acquire_clean(client_postgres=pool) as conn:
        backend_pid = conn.get_server_pid()    # known since the connection opened: no round trip
        if query_id and active_queries is not None: active_queries[query_id] = backend_pid
        try:
            if body is not None:
                try:
                    async with conn.transaction(readonly=True) if read_only_tx else nullcontext():
                        return rows(await conn.fetch(f"SELECT * FROM ({body}\n) AS pgweb_query LIMIT {result_limit + 1}", timeout=timeout_sec))  # noqa: S608 - SQL console by design
                except PGWEB_WRAP_ERRORS: pass
            # prepared outside any transaction (preparing runs nothing), so a script of several statements needs no savepoint to try it
            try: statement = await conn.prepare(sql, timeout=timeout_sec)
            except Exception as exc:
                if "multiple commands" not in str(exc).lower(): raise
                if is_explain: raise Exception("Explain takes one statement; run the script with Execute") from exc
                statement = None
            is_cursor = statement is not None and bool(statement.get_attributes())
            async with conn.transaction(readonly=bool(is_read_only)) if read_only_tx or is_cursor else nullcontext():    # a cursor needs a transaction; a script is one transaction anyway
                if statement is None:
                    status = await conn.execute(sql, timeout=timeout_sec)
                    return {"cols": ["status"], "rows": [[status]], "truncated": False}
                if not is_cursor:    # a write without RETURNING, DDL: its status (e.g. UPDATE 500), not "0 rows"
                    await statement.fetch(timeout=timeout_sec)
                    return {"cols": ["status"], "rows": [[statement.get_statusmsg()]], "truncated": False}
                cursor = await statement.cursor(timeout=timeout_sec)    # INSERT ... RETURNING, EXPLAIN, SHOW: read only the rows shown
                return rows(await cursor.fetch(result_limit + 1))
        finally:
            if query_id and active_queries is not None and active_queries.get(query_id) == backend_pid:
                active_queries.pop(query_id, None)

async def func_pgweb_copy_chunks(*, conn, body: str, timeout_sec: int, chunk_bytes: int = CHUNK_BYTES, copy_format: str = "csv"):
    """PostgreSQL's own output of a query that reads rows (COPY (<body>) TO STDOUT, CSV with a header or COPY's text format), in chunks of about chunk_bytes;
    the server writes it in C, while a bounded queue keeps a slow download from buffering the result."""
    queue = asyncio.Queue(maxsize=16)
    buffer = bytearray()
    async def sink(data):
        buffer.extend(data)
        if len(buffer) >= chunk_bytes:
            await queue.put(bytes(buffer))
            buffer.clear()
    async def run():
        try:
            await conn.copy_from_query(f"{body}\n", output=sink, format=copy_format, header=True if copy_format == "csv" else None, timeout=timeout_sec)
            if buffer: await queue.put(bytes(buffer))
            await queue.put(None)
        except Exception as exc: await queue.put(exc)
    task = asyncio.create_task(run())
    try:
        while (item := await queue.get()) is not None:
            if isinstance(item, Exception): raise item
            yield item
    finally:
        task.cancel()
        with suppress(BaseException): await task

PGWEB_STREAM_FORMATS = {"csv": ("text/csv", "csv"), "copy": ("application/sql", "sql"), "insert": ("application/sql", "sql"), "jsonl": ("application/x-ndjson", "jsonl")}
PGWEB_INSERT_ROWS = 500
PGWEB_DUMP_TYPE_SQL = """SELECT CASE o WHEN 1042 THEN 'bpchar' WHEN 1014 THEN 'bpchar[]' WHEN 1560 THEN 'bit varying' WHEN 1561 THEN 'bit varying[]' WHEN 705 THEN 'text' WHEN 2249 THEN 'text'
    ELSE format_type(o, NULL) END FROM unnest($1::oid[]) WITH ORDINALITY AS u(o, n) ORDER BY n"""    # no length on char(n) / bit(n) means 1: unbounded instead; unknown and record as text

def func_pgweb_dump_target(*, table_name: str) -> str:
    """The table a SQL dump loads into, quoted: schema.table when typed so (plain names on both sides), else one name; query_result when empty."""
    name = str(table_name or "").strip() or "query_result"
    match = re.fullmatch(r"([A-Za-z_]\w*)\.([A-Za-z_]\w*)", name)
    return func_pgweb_ident(parts=list(match.groups())) if match else func_pgweb_ident(parts=[name])

async def func_pgweb_dump_chunks(*, conn, body: str, file_format: str, table_name: str = None, is_create: bool = True, timeout_sec: int = 300, chunk_bytes: int = CHUNK_BYTES):
    """A query's rows as a file another PostgreSQL loads (inside a transaction, for the cursor):
    copy: a psql script as pg_dump writes it (optional CREATE TABLE, COPY ... FROM stdin, the rows in COPY's text format from PostgreSQL itself, \\.); psql -f file.sql loads it;
    insert: the same with multi-row INSERT statements (PGWEB_INSERT_ROWS a statement), which any SQL client runs; jsonl: one JSON object a line (row_to_json).
    Columns keep the query's names (a repeated name gets _2, _3) and types (format_type without length, so every value fits); constraints and indexes are not part of a result."""
    statement = await conn.prepare(f"SELECT * FROM ({body}\n) AS pgweb_query", timeout=timeout_sec)  # noqa: S608 - SQL console by design
    attrs = statement.get_attributes()
    if not attrs: raise Exception("query returned no columns")
    if file_format == "jsonl":
        lines = []
        async for record in conn.cursor(f"SELECT row_to_json(pgweb_query)::text FROM ({body}\n) AS pgweb_query", prefetch=2000, timeout=timeout_sec):  # noqa: S608
            lines.append(record[0])
            if len(lines) >= 2000: yield ("\n".join(lines) + "\n").encode(); lines = []
        if lines: yield ("\n".join(lines) + "\n").encode()
        return
    names, seen = [], set()
    for attr in attrs:
        name = base = attr.name or "column"
        number = 1
        while name in seen: number += 1; name = f"{base}_{number}"
        seen.add(name); names.append(name)
    types = [row[0] for row in await conn.fetch(PGWEB_DUMP_TYPE_SQL, [attr.type.oid for attr in attrs], timeout=timeout_sec)]
    target, columns = func_pgweb_dump_target(table_name=table_name), ", ".join(func_pgweb_ident(parts=[name]) for name in names)
    head = [f"-- PostgreSQL data from pgweb, {datetime.now(UTC).strftime('%Y-%m-%d %H:%M:%S UTC')}", "-- Load it with: psql -d <database> -f <this file>",
            "SET client_encoding = 'UTF8';", "SET standard_conforming_strings = on;", ""]
    if is_create: head += [f"CREATE TABLE {target} (", ",\n".join(f"    {func_pgweb_ident(parts=[name])} {kind}" for name, kind in zip(names, types, strict=True)), ");", ""]
    if file_format == "copy":
        yield ("\n".join(head) + f"\nCOPY {target} ({columns}) FROM stdin;\n").encode()
        async for chunk in func_pgweb_copy_chunks(conn=conn, body=body, timeout_sec=timeout_sec, chunk_bytes=chunk_bytes, copy_format="text"): yield chunk
        yield b"\\.\n"
        return
    yield ("\n".join(head) + "\n").encode()
    aliases = ", ".join(func_pgweb_ident(parts=[f"c{index}"]) for index in range(len(attrs)))    # by position: a result may repeat a name
    def as_text(index, oid):    # char(n) keeps its padding (::text trims it); NULL stays NULL
        column = func_pgweb_ident(parts=[f"c{index}"])
        return f"CASE WHEN {column} IS NULL THEN NULL ELSE concat({column}) END" if oid == 1042 else f"{column}::text"
    values = ", ".join(as_text(index, attr.type.oid) for index, attr in enumerate(attrs))
    literal = lambda value: "NULL" if value is None else "'" + value.replace("'", "''") + "'"    # every value as PostgreSQL writes it as text; the column's type reads it back
    statement_head, batch, size = f"INSERT INTO {target} ({columns}) VALUES\n", [], 0
    out = []
    async for record in conn.cursor(f"SELECT {values} FROM ({body}\n) AS pgweb_query({aliases})", prefetch=2000, timeout=timeout_sec):  # noqa: S608
        batch.append("(" + ", ".join(literal(value) for value in record.values()) + ")")
        if len(batch) >= PGWEB_INSERT_ROWS:
            out.append(statement_head + ",\n".join(batch) + ";\n"); batch = []
            size += len(out[-1])
            if size >= chunk_bytes: yield "".join(out).encode(); out, size = [], 0
    if batch: out.append(statement_head + ",\n".join(batch) + ";\n")
    if out: yield "".join(out).encode()

async def func_pgweb_stream(*, pool: asyncpg.Pool, sql: str, is_confirmed: bool = False, is_read_only: bool = False, timeout_sec: int = 300,
                            file_format: str = "csv", table_name: str = None, is_create: bool = True) -> Any:
    """Stream every row returned by one query without buffering the result set, its errors raised before the download starts. file_format: csv, or copy / insert / jsonl
    (func_pgweb_dump_chunks: files another PostgreSQL loads; SQL that reads rows only).
    SQL that reads rows goes through COPY (func_pgweb_copy_chunks; 1M rows 1.7 vs 10.2 s through Python), values in PostgreSQL's text format (arrays {a,b}, booleans t/f, NULL empty, an empty string "");
    other row-returning SQL (INSERT ... RETURNING, SHOW, EXPLAIN) is prepared and read through a cursor into Python's csv. Read-only mode as in func_pgweb_query."""
    func_pgweb_write_check(sql=sql, is_confirmed=is_confirmed, is_read_only=is_read_only)
    if file_format not in PGWEB_STREAM_FORMATS: raise Exception(f"unknown file format: {file_format}")
    body = func_pgweb_select_body(sql=sql)
    if file_format != "csv" and body is None: raise Exception("SQL dumps and JSON Lines need SQL that reads rows (SELECT, WITH, VALUES or TABLE)")
    read_only_tx = bool(is_read_only) and not getattr(pool, "atom_read_only", False)

    async def _iter():
        async with func_postgres_acquire_clean(client_postgres=pool) as conn:
            if file_format != "csv":
                async with conn.transaction(readonly=bool(is_read_only)):
                    async for chunk in func_pgweb_dump_chunks(conn=conn, body=body, file_format=file_format, table_name=table_name, is_create=bool(is_create), timeout_sec=timeout_sec): yield chunk
                return
            if body is not None:
                is_started = False
                try:
                    async with conn.transaction(readonly=True) if read_only_tx else nullcontext():
                        async for chunk in func_pgweb_copy_chunks(conn=conn, body=body, timeout_sec=timeout_sec):
                            is_started = True
                            yield chunk
                    return
                except PGWEB_WRAP_ERRORS:
                    if is_started: raise
            async with conn.transaction(readonly=bool(is_read_only)):
                await conn.execute(f"SET LOCAL statement_timeout = '{int(timeout_sec) * 1000}ms'")
                try: statement = await conn.prepare(sql, timeout=timeout_sec)
                except Exception as exc:
                    if "multiple commands" in str(exc).lower(): raise Exception("stream supports one row-returning statement") from exc
                    raise
                columns = [attr.name for attr in statement.get_attributes()]
                if not columns: raise Exception("query returned no downloadable rows")
                buffer = io.StringIO()
                writer = csv.writer(buffer)
                writer.writerow(columns)
                async for record in statement.cursor(prefetch=1000, timeout=timeout_sec):
                    writer.writerow([func_pgweb_jsonable(value=value) for value in record.values()])
                    if buffer.tell() >= CHUNK_BYTES:
                        yield buffer.getvalue().encode("utf-8")
                        buffer.seek(0); buffer.truncate(0)
                if buffer.tell(): yield buffer.getvalue().encode("utf-8")

    return await func_export_stream_started(chunks=_iter())    # the first rows: a bad query is answered as an error, not as a broken download
