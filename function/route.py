# import
from typing import Any
from fastapi import Request
from fastapi.responses import StreamingResponse

# function
async def func_route_object_create(*, request: Request, table: str, mode: str, obj_list: list) -> Any:
    """The write of /public, /my and /admin object-create, after each route's own gate and audit fields: func_postgres_create on the request's database, with the table's formats and buffer limit (mode now or buffer)."""
    app_state, connection = request.app.state, request.state.connection
    return await app_state.func_postgres_create(client_postgres=request.state.client_postgres, client_postgres_conn=None, client_password_hasher=app_state.client_password_hasher, cache_postgres_schema=request.state.cache_postgres_schema, buffer_postgres=app_state.buffer_postgres_create, buffer_rows_max=app_state.config_buffer_rows_max, buffer_full_mode="reject", column_regex=app_state.func_column_regex(app_state=app_state, table=table, connection=connection), buffer_limit=app_state.func_buffer_limit(app_state=app_state, table=table, connection=connection), mode=mode, table=table, obj_list=obj_list, connection=connection)

def func_route_owner_filter(*, request: Request, params: dict) -> list:
    """For /my reads: the table has the ownership column (params ownership_column), and the read's filters keep only the user's rows."""
    app_state = request.app.state
    app_state.func_check_table_column_exists(app_state=app_state, cache_postgres_schema=request.state.cache_postgres_schema, table=params["table"], column=params["ownership_column"], purpose="ownership tracking")
    return [*params["filter"], f"""{params["ownership_column"]} = {request.state.user["id"]}"""]

async def func_route_object_read(*, request: Request, group: str, params: dict) -> dict:
    """/<group>/object-read for public, private, my and admin: the gate (func_object_access), then func_postgres_read.
    For my, only the user's rows (params ownership_column), and rows a user reads as their receiver (received_by_id, with id and read_at) are marked read."""
    app_state, table = request.app.state, params["table"]
    ownership_column = params["ownership_column"] if group == "my" else None
    blocked = app_state.func_object_access(app_state=app_state, connection=request.state.connection, table=table, relation=params["relation"], group=group, action="read", ownership_column=ownership_column)
    filters = func_route_owner_filter(request=request, params=params) if group == "my" else params["filter"]
    res = await app_state.func_postgres_read(config_page_offset_max=app_state.config_page_offset_max, client_postgres=request.state.client_postgres, client_password_hasher=app_state.client_password_hasher, cache_postgres_schema=request.state.cache_postgres_schema, config_sql_read_limit_max=app_state.config_sql_read_limit_max, config_sql_read_relation_fetch_limit_max=app_state.config_sql_read_relation_fetch_limit_max, table=table, filter=filters, limit=params["limit"], order=params["order"], column=params["column"], relation=params["relation"], read_blocked=blocked, after=params.get("after"), page=params.get("page"), group_column=params.get("group_column"), group_values=params.get("group_values"))
    columns = request.state.cache_postgres_schema.get(table, {})
    if ownership_column == "received_by_id" and "id" in columns and "read_at" in columns:
        rows = res["obj_list"] if "obj_list" in res else [row for item in res["groups"].values() for row in item["obj_list"]]
        app_state.func_postgres_mark_read(client_postgres=request.state.client_postgres, table=table, ownership_column=ownership_column, user_id=request.state.user["id"], runtime_error_count=app_state.runtime_error_count, ids=[row.get("id") for row in rows if isinstance(row, dict)])
    return res

async def func_route_object_read_export(*, request: Request, group: str, params: dict) -> StreamingResponse:
    """/<group>/object-read-export for public, private, my and admin: the gate, then the rows streamed as <table>.csv (up to config_export_limit); for my, only the user's rows."""
    app_state, table = request.app.state, params["table"]
    blocked = app_state.func_object_access(app_state=app_state, connection=request.state.connection, table=table, group=group, action="read", ownership_column=params["ownership_column"] if group == "my" else None)
    filters = func_route_owner_filter(request=request, params=params) if group == "my" else params["filter"]
    generator = await app_state.func_postgres_read_export(client_postgres=request.state.client_postgres, client_password_hasher=app_state.client_password_hasher, cache_postgres_schema=request.state.cache_postgres_schema, config_export_limit=app_state.config_export_limit, table=table, filter=filters, order=params["order"], column=params["column"], read_blocked=blocked, limit=params.get("limit"))
    return app_state.func_csv_response(content=generator, filename=f"{table}.csv")

async def func_route_object_delete(*, request: Request, group: str, mode: str, table: str, ids: list, ownership_column: str = None) -> str:
    """/my and /admin object-delete: the gate, then mode hard (rows deleted), soft (deleted_at, deleted_by_id set) or restore (admin only; cleared); for my, only the user's rows by ownership_column."""
    app_state, user_id = request.app.state, request.state.user["id"]
    app_state.func_check_table_not_users(table=table)
    app_state.func_object_access(app_state=app_state, connection=request.state.connection, table=table, group=group, action="delete", ownership_column=ownership_column)
    app_state.func_check_batch_limit(app_state=app_state, items=ids)
    if group == "my": app_state.func_check_table_column_exists(app_state=app_state, cache_postgres_schema=request.state.cache_postgres_schema, table=table, column=ownership_column, purpose="ownership tracking")
    owner = {"ownership_column": ownership_column, "owner_id": user_id} if group == "my" else {}
    if mode in ("soft", "restore"):    # deleted_at and deleted_by_id: Atom fills both (now(), the user), never the request
        changed = await app_state.func_object_soft_delete(client_postgres=request.state.client_postgres, cache_postgres_schema=request.state.cache_postgres_schema, table=table, ids=ids, user_id=user_id, mode=mode, **owner)
        return f"{changed} ids {'soft deleted' if mode == 'soft' else 'restored'}"
    deleted_count = await app_state.func_postgres_delete(client_postgres=request.state.client_postgres, client_postgres_conn=None, cache_postgres_schema=request.state.cache_postgres_schema, table=table, ids=ids, created_by_id=owner.get("owner_id"), ownership_column=ownership_column or "created_by_id")
    return f"{deleted_count} ids deleted"

async def func_route_table_column_groupby(*, request: Request, group: str, params: dict) -> dict:
    """/<group>/table-column-groupby for public, private and admin: the gate, then func_postgres_table_column_groupby_read."""
    app_state = request.app.state
    blocked = app_state.func_object_access(app_state=app_state, connection=request.state.connection, table=params["table"], group=group, action="read")
    return await app_state.func_postgres_table_column_groupby_read(app_state=app_state, client_postgres=request.state.client_postgres, cache_postgres_schema=request.state.cache_postgres_schema, table=params["table"], col=params["col"], limit=params["limit"], after=params.get("after"), page=params.get("page"), agg=params["agg"], agg_col=params["agg_col"], order=params["order"], filter=params["filter"], read_blocked=blocked)

async def func_route_table_column_distinct(*, request: Request, group: str, params: dict) -> dict:
    """/<group>/table-column-distinct for public, private and admin: the gate, then func_postgres_table_column_distinct_read."""
    app_state = request.app.state
    blocked = app_state.func_object_access(app_state=app_state, connection=request.state.connection, table=params["table"], group=group, action="read")
    return await app_state.func_postgres_table_column_distinct_read(app_state=app_state, client_postgres=request.state.client_postgres, cache_postgres_schema=request.state.cache_postgres_schema, table=params["table"], col=params["col"], limit=params["limit"], after=params.get("after"), page=params.get("page"), order=params["order"], filter=params["filter"], read_blocked=blocked)
