# import
import csv
import io
from collections.abc import AsyncIterator
from datetime import date
from datetime import datetime
from decimal import Decimal
from typing import Any
import orjson
from fastapi.responses import StreamingResponse
from .api import func_api_error

# function
CURSOR_ROWS = 5000    # rows fetched per cursor round trip
CHUNK_BYTES = 65536    # CSV is sent in 64 KB chunks
CSV_FORMULA_START = ("=", "+", "-", "@", "\t", "\r")    # text a spreadsheet would run as a formula
CSV_PLAIN_TYPES = (int, float, bool, Decimal)    # written as they are
CSV_WRITE_ROWS = 500    # rows formatted per writerows call, so a chunk stays near CHUNK_BYTES

def func_export_csv_cell(*, value: Any) -> Any:
    """Format one value for CSV: JSON for dicts and lists, ISO dates, and a leading ' on text that spreadsheets would run as a formula."""
    if value is None: return ""
    if isinstance(value, (dict, list, tuple)): value = orjson.dumps(value, default=str).decode()
    elif isinstance(value, (date, datetime)): return value.isoformat()
    if isinstance(value, str) and value[:1] in CSV_FORMULA_START: return "'" + value
    return value

def func_export_csv_row(*, row: Any) -> list:
    """One row's cells, as func_export_csv_cell writes them; numbers and plain text skip the call (type-checked first: it runs for every value of a million-row export)."""
    cells = []
    for value in row:
        kind = type(value)
        if value is None: cells.append("")
        elif kind is str: cells.append("'" + value if value[:1] in CSV_FORMULA_START else value)
        elif kind in CSV_PLAIN_TYPES: cells.append(value)
        elif kind is datetime or kind is date: cells.append(value.isoformat())
        else: cells.append(func_export_csv_cell(value=value))
    return cells

async def func_export_csv_stream(*, batches: AsyncIterator[list], columns: list) -> AsyncIterator[str]:
    """CSV text from any database's rows, given as batches (lists of rows, each an iterable of values): a UTF-8 BOM (so Excel reads accents), the header (the query's own column names), then every row's values as stored, through func_export_csv_row, sent in chunks of about CHUNK_BYTES so memory stays flat at any size. Nothing is renamed or relabelled: an export is the data as it is in the database."""
    buffer = io.StringIO()
    writer = csv.writer(buffer)
    writer.writerow(columns)
    yield "\ufeff" + buffer.getvalue()
    buffer.seek(0); buffer.truncate(0)
    async for batch in batches:
        for start in range(0, len(batch), CSV_WRITE_ROWS):
            writer.writerows([func_export_csv_row(row=row) for row in batch[start:start + CSV_WRITE_ROWS]])
            if buffer.tell() >= CHUNK_BYTES:
                yield buffer.getvalue()
                buffer.seek(0); buffer.truncate(0)
        del batch    # let it go before the next one is fetched: one batch in memory at a time
    if buffer.tell(): yield buffer.getvalue()

async def func_export_stream_started(*, chunks: AsyncIterator) -> AsyncIterator:
    """Run a download (CSV export, PgWeb stream) up to its first chunk before the response starts, so a bad query or a missing connection is a normal API error, not a broken download."""
    first = await chunks.__anext__()
    async def stream():
        try:
            yield first
            async for chunk in chunks: yield chunk
        finally: await chunks.aclose()
    return stream()

def func_export_limit_check(*, config_export_rows_max: int, limit: int | None = None) -> int:
    """The rows an export may send: the caller's limit (a user's choice), never more than config_export_rows_max; a bigger one is a 400 that names the maximum."""
    if limit is None: return config_export_rows_max
    if not 1 <= int(limit) <= config_export_rows_max: raise func_api_error(message=f"Rows must be between 1 and {config_export_rows_max:,}.", status_code=400)
    return int(limit)

def func_export_csv_response(*, content: AsyncIterator[str], filename: str) -> StreamingResponse:
    """The download response for a func_*_export stream."""
    return StreamingResponse(content, media_type="text/csv; charset=utf-8", headers={"Content-Disposition": f'attachment; filename="{filename}"', "Cache-Control": "no-store"})
