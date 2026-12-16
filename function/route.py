# import
from typing import Any
from fastapi import Request
from fastapi.responses import StreamingResponse
from .auth import func_auth_login_otp
from .auth import func_auth_login_password
from .export import func_export_csv_response
from .api import func_api_error
from .object import func_object_access
from .object import func_object_batch_check
from .object import func_object_read_blocked
from .object import func_object_deleted_at_stamp
from .object import func_object_table_users_check
from .postgres_aggregate import func_postgres_table_column_distinct_read
from .postgres_aggregate import func_postgres_table_column_groupby_read
from .postgres_crud import func_postgres_create
from .postgres_crud import func_postgres_delete
from .postgres_crud import func_postgres_read
from .postgres_crud import func_postgres_update
from .postgres_export import func_postgres_read_export
from .postgres_owner import func_postgres_mark_read
from .postgres_schema import func_postgres_buffer_limit_read
from .postgres_schema import func_postgres_column_regex_read
from .postgres_schema import func_postgres_table_column_check
from .producer import func_producer_send
from .totp import func_totp_login_finish

# function
BROKER_REMOVED = {"broker": "send the broker as mode (mode=redis)"}
DELETE_MODE_REMOVED = {"mode": "a delete always deletes; soft delete or restore with an update sending deleted_at (any value, or null)"}

def func_route_param_removed_check(*, request: Request, names: dict) -> None:
    """400 for a query param the route no longer takes (names: {param: what to send instead}), so an old call never runs with another meaning (a delete with mode=soft would hard delete)."""
    if sent := [name for name in names if name in request.query_params]: raise func_api_error(message="; ".join(f"{name} was removed in Atom 36.0.0: {names[name]}" for name in sent), status_code=400)

def func_route_delete_mode_check(*, request: Request) -> None:
    """The delete routes (/my and /admin object-delete and user-delete) take no mode since Atom 36.0.0: an old mode=soft gets 400, never a hard delete."""
    func_route_param_removed_check(request=request, names=DELETE_MODE_REMOVED)

async def func_route_object_create(*, request: Request, table: str, mode: str, obj_list: list) -> Any:
    """The write of /public, /my and /admin object-create, after each route's own gate and audit fields: mode now or buffer, func_postgres_create on the request's database with the table's formats and buffer limit; a broker mode, one object_create job (written by its consumer)."""
    app_state, connection = request.app.state, request.state.connection
    func_route_param_removed_check(request=request, names=BROKER_REMOVED)
    if mode in app_state.config_queue_brokers: return await func_route_producer(request=request, broker=mode, task="object_create", payload={"table": table, "obj_list": obj_list, "connection": connection})
    return await func_postgres_create(client_postgres=request.state.client_postgres, client_postgres_conn=None, client_password_hasher=app_state.client_password_hasher, cache_postgres_schema=request.state.cache_postgres_schema, buffer_postgres=app_state.buffer_postgres_create, buffer_rows_max=app_state.config_buffer_rows_max, buffer_full_mode="reject", column_regex=func_postgres_column_regex_read(app_state=app_state, table=table, connection=connection), buffer_limit=func_postgres_buffer_limit_read(app_state=app_state, table=table, connection=connection), mode=mode, table=table, obj_list=obj_list, connection=connection)

async def func_route_object_update(*, request: Request, table: str, mode: str, obj_list: list, owner_id: int | None = None, ownership_column: str = "created_by_id") -> Any:
    """The write of /my and /admin object-update, after each route's own gate and audit fields: deleted_at stamped (soft delete or restore, func_object_deleted_at_stamp), then mode now, func_postgres_update on the request's database with the table's formats (the ids updated), or a broker mode, one object_update job.
    owner_id (for /my, the user) limits it to rows whose ownership_column is theirs."""
    app_state = request.app.state
    func_route_param_removed_check(request=request, names=BROKER_REMOVED)
    obj_list = await func_object_deleted_at_stamp(client_postgres=request.state.client_postgres, cache_postgres_schema=request.state.cache_postgres_schema, table=table, obj_list=obj_list, user_id=request.state.user["id"])
    if mode in app_state.config_queue_brokers: return await func_route_producer(request=request, broker=mode, task="object_update", payload={"table": table, "obj_list": obj_list, "created_by_id": owner_id, "ownership_column": ownership_column, "connection": request.state.connection})
    return await func_postgres_update(client_postgres=request.state.client_postgres, client_postgres_conn=None, client_password_hasher=app_state.client_password_hasher, cache_postgres_schema=request.state.cache_postgres_schema, column_regex=func_postgres_column_regex_read(app_state=app_state, table=table, connection=request.state.connection), table=table, obj_list=obj_list, created_by_id=owner_id, ownership_column=ownership_column)

async def func_route_user_read(*, request: Request, params: dict) -> dict:
    """/private/user-read: one page of users with only the columns config_users_private_read_column lists and the private tier may read (password never), by func_postgres_read."""
    app_state = request.app.state
    allowed = [column for column in app_state.cache_users_access["private_read"] if column not in func_object_read_blocked(app_state=app_state, table="users", group="private")]
    blocked = [column for column in request.state.cache_postgres_schema.get("users", {}) if column not in allowed]
    return await func_postgres_read(config_page_offset_max=app_state.config_page_offset_max, client_postgres=request.state.client_postgres, cache_postgres_schema=request.state.cache_postgres_schema, config_sql_read_rows_max=app_state.config_sql_read_rows_max, config_sql_read_relation_rows_max=app_state.config_sql_read_relation_rows_max, table="users", filter=params["filter"], limit=params["limit"], after=params.get("after"), page=params.get("page"), order=params["order"], column=",".join(allowed), relation=[], read_blocked=[*blocked, "password"])

def func_route_owner_filter(*, request: Request, params: dict) -> list:
    """For /my reads: the table has the ownership column (params ownership_column), and the read's filters keep only the user's rows."""
    app_state = request.app.state
    func_postgres_table_column_check(app_state=app_state, cache_postgres_schema=request.state.cache_postgres_schema, table=params["table"], column=params["ownership_column"], purpose="ownership tracking")
    return [*params["filter"], f"""{params["ownership_column"]} = {request.state.user["id"]}"""]

async def func_route_object_read(*, request: Request, group: str, params: dict) -> dict:
    """/<group>/object-read for public, private, my and admin: the gate (func_object_access), then func_postgres_read.
    For my, only the user's rows (params ownership_column), and rows a user reads as their receiver (received_by_id, with id and read_at) are marked read."""
    app_state, table = request.app.state, params["table"]
    ownership_column = params["ownership_column"] if group == "my" else None
    blocked = func_object_access(app_state=app_state, connection=request.state.connection, table=table, relation=params["relation"], group=group, action="read", ownership_column=ownership_column)
    filters = func_route_owner_filter(request=request, params=params) if group == "my" else params["filter"]
    res = await func_postgres_read(config_page_offset_max=app_state.config_page_offset_max, client_postgres=request.state.client_postgres, cache_postgres_schema=request.state.cache_postgres_schema, config_sql_read_rows_max=app_state.config_sql_read_rows_max, config_sql_read_relation_rows_max=app_state.config_sql_read_relation_rows_max, table=table, filter=filters, limit=params["limit"], order=params["order"], column=params["column"], relation=params["relation"], read_blocked=blocked, after=params.get("after"), page=params.get("page"), group_column=params.get("group_column"), group_values=params.get("group_values"))
    columns = request.state.cache_postgres_schema.get(table, {})
    if ownership_column == "received_by_id" and "id" in columns and "read_at" in columns:
        rows = res["obj_list"] if "obj_list" in res else [row for item in res["groups"].values() for row in item["obj_list"]]
        func_postgres_mark_read(app_state=app_state, client_postgres=request.state.client_postgres, table=table, ownership_column=ownership_column, user_id=request.state.user["id"], ids=[row.get("id") for row in rows if isinstance(row, dict)])
    return res

async def func_route_object_read_export(*, request: Request, group: str, params: dict) -> StreamingResponse:
    """/<group>/object-read-export for public, private, my and admin: the gate, then the rows streamed as <table>.csv (up to config_export_rows_max); for my, only the user's rows."""
    app_state, table = request.app.state, params["table"]
    blocked = func_object_access(app_state=app_state, connection=request.state.connection, table=table, relation=params["relation"], group=group, action="read", ownership_column=params["ownership_column"] if group == "my" else None)
    filters = func_route_owner_filter(request=request, params=params) if group == "my" else params["filter"]
    labels = ((getattr(app_state, "cache_int_mapping", None) or {}).get(request.state.connection) or {}).get(table) if params["label"] else None    # label=true: int_mapping codes as words, as /info gives them
    generator = await func_postgres_read_export(client_postgres=request.state.client_postgres, cache_postgres_schema=request.state.cache_postgres_schema, config_export_rows_max=app_state.config_export_rows_max, table=table, filter=filters, order=params["order"], column=params["column"], read_blocked=blocked, limit=params.get("limit"), relation=params["relation"], labels=labels)
    return func_export_csv_response(content=generator, filename=f"{table}.csv")

async def func_route_object_delete(*, request: Request, group: str, table: str, ids: list, ownership_column: str = None) -> str:
    """/my and /admin object-delete: the gate, then the rows deleted (a soft delete is an update sending deleted_at); for my, only the user's rows by ownership_column."""
    app_state, user_id = request.app.state, request.state.user["id"]
    func_route_delete_mode_check(request=request)
    func_object_table_users_check(table=table)
    func_object_access(app_state=app_state, connection=request.state.connection, table=table, group=group, action="delete", ownership_column=ownership_column)
    func_object_batch_check(app_state=app_state, items=ids)
    if group == "my": func_postgres_table_column_check(app_state=app_state, cache_postgres_schema=request.state.cache_postgres_schema, table=table, column=ownership_column, purpose="ownership tracking")
    deleted_count = await func_postgres_delete(client_postgres=request.state.client_postgres, client_postgres_conn=None, cache_postgres_schema=request.state.cache_postgres_schema, table=table, ids=ids, created_by_id=user_id if group == "my" else None, ownership_column=ownership_column or "created_by_id")
    return f"{deleted_count} ids deleted"

async def func_route_table_column_groupby(*, request: Request, group: str, params: dict) -> dict:
    """/<group>/table-column-groupby for public, private and admin: the gate, then func_postgres_table_column_groupby_read."""
    app_state = request.app.state
    blocked = func_object_access(app_state=app_state, connection=request.state.connection, table=params["table"], group=group, action="read")
    return await func_postgres_table_column_groupby_read(client_postgres=request.state.client_postgres, config_sql_read_rows_max=app_state.config_sql_read_rows_max, config_page_offset_max=app_state.config_page_offset_max, cache_postgres_schema=request.state.cache_postgres_schema, table=params["table"], column=params["column"], limit=params["limit"], after=params.get("after"), page=params.get("page"), agg=params["agg"], agg_column=params["agg_column"], order=params["order"], filter=params["filter"], read_blocked=blocked)

async def func_route_table_column_distinct(*, request: Request, group: str, params: dict) -> dict:
    """/<group>/table-column-distinct for public, private and admin: the gate, then func_postgres_table_column_distinct_read."""
    app_state = request.app.state
    blocked = func_object_access(app_state=app_state, connection=request.state.connection, table=params["table"], group=group, action="read")
    return await func_postgres_table_column_distinct_read(client_postgres=request.state.client_postgres, config_sql_read_rows_max=app_state.config_sql_read_rows_max, config_page_offset_max=app_state.config_page_offset_max, cache_postgres_schema=request.state.cache_postgres_schema, table=params["table"], column=params["column"], limit=params["limit"], after=params.get("after"), page=params.get("page"), order=params["order"], filter=params["filter"], read_blocked=blocked)

def func_route_login_value_clean(*, ob: dict, field: str) -> dict:
    """A login's body with its identifier field trimmed (an email also lowercased), before its format check and lookup: the same value whatever spaces or case the caller typed."""
    if ob.get(field): ob[field] = ob[field].strip().lower() if field == "email" else ob[field].strip()
    return ob

async def func_route_login_password(*, request: Request, ob: dict, field: str) -> dict:
    """The /auth/login-<field>-password routes after their param read and format check: the password checked for the user found by field (username, email, mobile, id_ext), then tokens (or the 2FA step)."""
    app_state = request.app.state
    user = await func_auth_login_password(client_postgres=request.state.client_postgres, client_password_hasher=app_state.client_password_hasher, field=field, value=ob[field], password=ob["password"], role=ob["role"])
    return await func_totp_login_finish(app_state=app_state, user=user)

async def func_route_login_otp(*, request: Request, ob: dict, field: str) -> dict:
    """The /auth/login-<field>-otp routes after their param read and format check: the code checked, the user found or signed up (field email or mobile), then tokens (or the 2FA step)."""
    app_state = request.app.state
    user = await func_auth_login_otp(app_state=app_state, client_postgres=request.state.client_postgres, field=field, value=ob[field], otp=ob["otp"], role=ob["role"], source=ob.get("source"))
    return await func_totp_login_finish(app_state=app_state, user=user)

async def func_route_producer(*, request: Request, broker: str, task: str, payload: dict) -> Any:
    """A route's job sent on broker (a broker mode) with the app's producers (func_producer_send): the queue_job id for postgres, the broker's answer for the others."""
    app_state = request.app.state
    return await func_producer_send(broker=broker, client_celery_producer=app_state.client_celery_producer, client_kafka_producer=app_state.client_kafka_producer, client_rabbitmq_producer=app_state.client_rabbitmq_producer, client_redis_producer=app_state.client_redis_dict.get("queue"), client_postgres=app_state.client_postgres_dict.get("master"), task=task, payload=payload)
