# import
import re
from typing import Any
from .api import func_api_error

# function
def func_query_runner_client_read(*, client_dict: dict, name: str, user: dict | None = None) -> Any:
    """Return the named MSSQL pool or ClickHouse client from its client_<db>_dict; 404 for a name not in it, None when none are configured.
    With user (the caller), only role 1 may pick a connection other than master: a project that opens this admin route to other roles never hands them its other logins."""
    if user is not None and name != "master" and user.get("role") != 1: raise func_api_error(message="only an admin can choose the connection", status_code=403)
    if client_dict and name not in client_dict: raise func_api_error(message=f"connection '{name}' not found", status_code=404)
    return client_dict.get(name)

def func_query_runner_read_sql_check(*, sql: str) -> str:
    """The one rule for SQL that must only read (PostgreSQL, MSSQL, ClickHouse read runners, exports and query AI): one SELECT or WITH statement; returns it without a trailing ;."""
    sql = str(sql or "").strip().rstrip(";").strip()
    if not sql: raise Exception("SQL is required")
    if ";" in sql: raise Exception("Only one SQL statement is allowed")
    if not re.match(r"^\(*\s*(select|with)\b", sql, re.IGNORECASE): raise Exception("Only SELECT/WITH queries are supported")
    return sql

READ_SQL_WORDS = ("select", "with", "explain", "show", "describe", "desc", "exists", "table", "values")    # first words of a statement that only reads

def func_query_runner_is_read_sql(*, sql: str) -> bool:
    """Whether a statement only reads, by its first word (READ_SQL_WORDS): the write runners refuse those and name the read runner instead."""
    words = str(sql or "").strip().lstrip("(").split(None, 1)
    return bool(words) and words[0].lower() in READ_SQL_WORDS

