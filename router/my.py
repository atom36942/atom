# import
from fastapi import APIRouter
from fastapi import Request
from function.route_param_spec import OBJECT_READ
from function.route_param_spec import OBJECT_READ_EXPORT
from function.route_param_spec import PAGE
from fastapi import WebSocket

# router
router = APIRouter()

# api
@router.post("/my/blob-preview-url-read")
async def func_api_my_blob_preview_url_read(*, request: Request):
    app_state = request.app.state
    ob = await app_state.func_request_param_read(request=request, mode="body", param_specs=[{"name": "service", "type": "str", "required": True, "allowed": app_state.config_blob_services}, {"name": "urls", "type": "list", "required": True}])
    res = await app_state.func_blob_preview_url_read(client_s3=app_state.client_s3, client_azure_blob=app_state.client_azure_blob, config_azure_account_name=app_state.config_azure_account_name, config_azure_account_key=app_state.config_azure_account_key, config_blob_preview_expire_sec=app_state.config_blob_preview_expire_sec, service=ob["service"], urls=ob["urls"], user_id=request.state.user["id"], config_blob_container_allowed=app_state.config_blob_container_allowed)
    return {"status": 1, "message": res}

@router.get("/my/profile")
async def func_api_my_profile(*, request: Request):
    app_state = request.app.state
    user_id = request.state.user["id"]
    user = await app_state.func_user_read_single(client_postgres=request.state.client_postgres, user_id=user_id)
    last_active_at = user.get("last_active_at")    # read before any column is hidden from the response
    for column in app_state.func_postgres_read_blocked(read_blocked=app_state.func_object_read_blocked(app_state=app_state, table="users", group="my")): user.pop(column, None)
    metadata = {k: [dict(r) for r in await request.state.client_postgres.fetch(v, user_id)] for k, v in (app_state.config_profile_metadata_sql or {}).items()}
    user["metadata"] = metadata
    if app_state.config_is_profile_update_last_active_at and not app_state.config_is_read_only and app_state.func_user_last_active_is_due(last_active_at=last_active_at): app_state.func_background_run(app_state=app_state, coroutine=app_state.func_user_last_active_update(client_postgres=app_state.client_postgres_dict.get("master"), user_id=user_id))
    return {"status": 1, "message": user}

@router.websocket("/my/message-socket")
async def func_api_my_message_socket(*, websocket: WebSocket):
    await websocket.app.state.func_message_socket(app_state=websocket.app.state, websocket=websocket)

@router.post("/my/ping")
async def func_api_my_ping(*, request: Request):
    app_state = request.app.state
    await app_state.func_user_last_active_update(client_postgres=app_state.client_postgres_dict.get("master"), user_id=request.state.user["id"])
    return {"status": 1, "message": "pong"}

@router.post("/my/token-refresh")
async def func_api_my_token_refresh(*, request: Request):
    app_state = request.app.state
    app_state.func_client_check(client=request.state.client_postgres, name="postgres")
    user = await app_state.func_user_read_single(client_postgres=request.state.client_postgres, user_id=request.state.user["id"])
    app_state.func_auth_user_active_check(user=user)    # a deleted or deactivated account gets no new tokens, as at login
    app_state.func_auth_token_issued_check(user=user, issued_at=request.state.user.get("_issued_at"))    # a refresh token from before the last password change gets none either
    return {"status": 1, "message": await app_state.func_token_issue(app_state=app_state, user=user)}

@router.get("/my/api-usage-read")
async def func_api_my_api_usage_read(*, request: Request):
    app_state = request.app.state
    oq = await app_state.func_request_param_read(request=request, mode="query", param_specs=[{"name": "days", "type": "int", "required": True}])
    if not app_state.client_postgres_log_api: raise app_state.func_api_error(message="API logging is off (config_is_log_api)", status_code=503)
    return {"status": 1, "message": await app_state.func_user_api_usage_read(client_postgres=app_state.client_postgres_log_api, user_id=request.state.user["id"], days=oq["days"], config_api=app_state.config_api)}

@router.post("/my/object-create")
async def func_api_my_object_create(*, request: Request):
    app_state = request.app.state
    oq = await app_state.func_request_param_read(request=request, mode="query", param_specs=[{"name": "table", "type": "str", "required": True}, {"name": "mode", "type": "str", "allowed": ["now", "buffer"], "default": "now"}, {"name": "broker", "type": "str", "allowed": app_state.config_queue_brokers}])
    obj_list = await app_state.func_request_object_list_read(request=request)
    app_state.func_object_batch_check(app_state=app_state, items=obj_list)
    app_state.func_object_access(app_state=app_state, connection=request.state.connection, table=oq["table"], group="my", action="create", obj_list=obj_list)
    app_state.func_postgres_table_column_check(app_state=app_state, cache_postgres_schema=request.state.cache_postgres_schema, table=oq["table"], column="created_by_id", purpose="ownership tracking")
    obj_list = app_state.func_request_audit_fields_add(request=request, obj_list=obj_list, field="created_by_id")
    if oq["broker"]: return {"status": 1, "message": await app_state.func_route_producer(request=request, broker=oq["broker"], task="object_create", payload={"mode": oq["mode"], "table": oq["table"], "obj_list": obj_list, "connection": request.state.connection})}
    return {"status": 1, "message": await app_state.func_route_object_create(request=request, table=oq["table"], mode=oq["mode"], obj_list=obj_list)}

@router.get("/my/object-read")
async def func_api_my_object_read(*, request: Request):
    app_state = request.app.state
    oq = await app_state.func_request_param_read(request=request, mode="query", param_specs=OBJECT_READ + [{"name": "limit", "type": "int", "default": app_state.config_sql_read_rows_default}, {"name": "ownership_column", "type": "str", "allowed": app_state.cache_ownership_column_read, "default": "created_by_id"}])
    return {"status": 1, "message": await app_state.func_route_object_read(request=request, group="my", params=oq)}

@router.get("/my/object-read-export")
async def func_api_my_object_read_export(*, request: Request):
    app_state = request.app.state
    oq = await app_state.func_request_param_read(request=request, mode="query", param_specs=OBJECT_READ_EXPORT + [{"name": "ownership_column", "type": "str", "allowed": app_state.cache_ownership_column_read, "default": "created_by_id"}], strict=True, strict_types=True, reject_unknown=True)
    return await app_state.func_route_object_read_export(request=request, group="my", params=oq)

@router.put("/my/object-update")
async def func_api_my_object_update(*, request: Request):
    app_state = request.app.state
    oq = await app_state.func_request_param_read(request=request, mode="query", param_specs=[{"name": "table", "type": "str", "required": True}, {"name": "ownership_column", "type": "str", "allowed": app_state.cache_ownership_column_update, "default": "created_by_id"}, {"name": "broker", "type": "str", "allowed": app_state.config_queue_brokers}])
    app_state.func_object_table_users_check(table=oq["table"])
    obj_list = await app_state.func_request_object_list_read(request=request)
    app_state.func_object_batch_check(app_state=app_state, items=obj_list)
    app_state.func_object_access(app_state=app_state, connection=request.state.connection, table=oq["table"], group="my", action="update", ownership_column=oq["ownership_column"], obj_list=obj_list)
    app_state.func_postgres_table_column_check(app_state=app_state, cache_postgres_schema=request.state.cache_postgres_schema, table=oq["table"], column="updated_by_id", purpose="update tracking")
    obj_list = app_state.func_request_audit_fields_add(request=request, obj_list=obj_list, field="updated_by_id")
    created_by_id = request.state.user["id"]
    app_state.func_postgres_table_column_check(app_state=app_state, cache_postgres_schema=request.state.cache_postgres_schema, table=oq["table"], column=oq["ownership_column"], purpose="ownership tracking")
    if oq["broker"]: return {"status": 1, "message": await app_state.func_route_producer(request=request, broker=oq["broker"], task="object_update", payload={"table": oq["table"], "obj_list": obj_list, "created_by_id": created_by_id, "ownership_column": oq["ownership_column"], "connection": request.state.connection})}
    return {"status": 1, "message": await app_state.func_route_object_update(request=request, table=oq["table"], obj_list=obj_list, owner_id=created_by_id, ownership_column=oq["ownership_column"])}

@router.put("/my/user-update")
async def func_api_my_user_update(*, request: Request):
    app_state, user_id = request.app.state, request.state.user["id"]
    # only otp is typed; every other field passes through (strict off) and is checked against the users table
    ob = await app_state.func_request_param_read(request=request, mode="body", param_specs=[{"name": "otp", "type": "int"}])
    if "id" in ob and str(ob["id"]) != str(user_id): raise app_state.func_api_error(message="ownership issue: cannot update other users", status_code=403)
    write_blocked_my = app_state.func_object_write_blocked(app_state=app_state, table="users", group="my")
    values = await app_state.func_user_update_check(client_postgres=request.state.client_postgres, obj=ob, is_admin=False, is_otp_required=True, update_alone_column=app_state.cache_users_access["update_alone"], write_blocked_all=[c for c in write_blocked_my if c in app_state.func_object_write_blocked(app_state=app_state, table="users", group="admin")], write_blocked_my=write_blocked_my, config_otp_expire_sec=app_state.config_otp_expire_sec, config_otp_static=app_state.config_otp_static, config_otp_attempt_max=app_state.config_otp_attempt_max)
    await app_state.func_postgres_update(client_postgres=request.state.client_postgres, client_password_hasher=app_state.client_password_hasher, cache_postgres_schema=request.state.cache_postgres_schema, column_regex=app_state.func_postgres_column_regex_read(app_state=app_state, table="users"), table="users", obj_list=[{**values, "id": user_id, "updated_by_id": user_id}], created_by_id=None, client_postgres_conn=None)
    return {"status": 1, "message": "user updated"}

@router.delete("/my/user-delete")
async def func_api_my_user_delete(*, request: Request):
    app_state = request.app.state
    oq = await app_state.func_request_param_read(request=request, mode="query", param_specs=[{"name": "mode", "type": "str", "allowed": ["hard", "soft"], "default": "hard"}])
    if oq["mode"] == "soft":    # the user deletes their own account: deleted_at = now(), deleted_by_id = themselves; only an admin restores it
        return {"status": 1, "message": await app_state.func_user_soft_delete(client_postgres=request.state.client_postgres, user_id=request.state.user["id"], actor_id=request.state.user["id"], mode="soft")}
    return {"status": 1, "message": await app_state.func_user_delete(client_postgres=request.state.client_postgres, user_id=request.state.user["id"], config_is_user_delete=app_state.config_is_user_delete)}

@router.delete("/my/object-delete")
async def func_api_my_object_delete(*, request: Request):
    app_state = request.app.state
    oq = await app_state.func_request_param_read(request=request, mode="query", param_specs=[{"name": "table", "type": "str", "required": True}, {"name": "ids", "type": "list:int", "required": True}, {"name": "ownership_column", "type": "str", "allowed": app_state.cache_ownership_column_delete, "default": "created_by_id"}, {"name": "mode", "type": "str", "allowed": ["hard", "soft"], "default": "hard"}])
    return {"status": 1, "message": await app_state.func_route_object_delete(request=request, group="my", mode=oq["mode"], table=oq["table"], ids=oq["ids"], ownership_column=oq["ownership_column"])}

@router.delete("/my/object-delete-all")
async def func_api_my_object_delete_all(*, request: Request):
    app_state, user_id = request.app.state, request.state.user["id"]
    oq = await app_state.func_request_param_read(request=request, mode="query", param_specs=[{"name": "table", "type": "str", "required": True}, {"name": "ownership_column", "type": "str", "allowed": app_state.cache_ownership_column_delete, "default": "created_by_id"}])
    app_state.func_object_table_users_check(table=oq["table"])
    app_state.func_object_access(app_state=app_state, connection=request.state.connection, table=oq["table"], group="my", action="delete_all", ownership_column=oq["ownership_column"])
    app_state.func_postgres_table_column_check(app_state=app_state, cache_postgres_schema=request.state.cache_postgres_schema, table=oq["table"], column=oq["ownership_column"], purpose="ownership tracking")
    res = await app_state.func_postgres_delete_all(client_postgres=request.state.client_postgres, cache_postgres_schema=request.state.cache_postgres_schema, table=oq["table"], ownership_column=oq["ownership_column"], user_id=user_id, limit=app_state.config_batch_items_max)
    return {"status": 1, "message": {"deleted_count": res["deleted_count"], "has_more": res["has_more"]}}

@router.get("/my/message-inbox-read")
async def func_api_my_message_inbox_read(*, request: Request):
    app_state = request.app.state
    oq = await app_state.func_request_param_read(request=request, mode="query", param_specs=[{"name": "mode", "type": "str", "required": True, "allowed": ["all", "unread", "read"]}, {"name": "order", "type": "str", "default": "id desc"}, {"name": "limit", "type": "int", "default": app_state.config_sql_read_rows_default}] + PAGE)
    blocked = app_state.func_object_access(app_state=app_state, connection=request.state.connection, table="message", group="my", action="read")
    return {"status": 1, "message": await app_state.func_message_inbox_read(client_postgres=request.state.client_postgres, cache_postgres_schema=request.state.cache_postgres_schema, user_id=request.state.user["id"], mode=oq["mode"], order=oq["order"], limit=oq["limit"], after=oq.get("after"), page=oq.get("page"), read_blocked=blocked, config_sql_read_rows_max=app_state.config_sql_read_rows_max, config_page_offset_max=app_state.config_page_offset_max)}

@router.get("/my/message-thread-read")
async def func_api_my_message_thread_read(*, request: Request):
    app_state = request.app.state
    oq = await app_state.func_request_param_read(request=request, mode="query", param_specs=[{"name": "user_id", "type": "int", "required": True}, {"name": "order", "type": "str", "default": "id desc"}, {"name": "limit", "type": "int", "default": app_state.config_sql_read_rows_default}] + PAGE)
    blocked = app_state.func_object_access(app_state=app_state, connection=request.state.connection, table="message", group="my", action="read")
    return {"status": 1, "message": await app_state.func_message_thread_read(client_postgres=request.state.client_postgres, cache_postgres_schema=request.state.cache_postgres_schema, user_id=request.state.user["id"], other_user_id=oq["user_id"], order=oq["order"], limit=oq["limit"], after=oq.get("after"), page=oq.get("page"), read_blocked=blocked, config_sql_read_rows_max=app_state.config_sql_read_rows_max, config_page_offset_max=app_state.config_page_offset_max)}

@router.delete("/my/message-thread-delete")
async def func_api_my_message_thread_delete(*, request: Request):
    app_state = request.app.state
    oq = await app_state.func_request_param_read(request=request, mode="query", param_specs=[{"name": "user_id", "type": "int", "required": True}])
    app_state.func_object_access(app_state=app_state, connection=request.state.connection, table="message", group="my", action="delete_all")
    return {"status": 1, "message": {"deleted_count": await app_state.func_message_thread_delete(client_postgres=request.state.client_postgres, user_id=request.state.user["id"], other_user_id=oq["user_id"])}}

@router.post("/my/mongodb-object-create")
async def func_api_my_mongodb_object_create(*, request: Request):
    app_state = request.app.state
    oq = await app_state.func_request_param_read(request=request, mode="query", param_specs=[{"name": "database", "type": "str", "required": True}, {"name": "table", "type": "str", "required": True}], strict=True, reject_unknown=True)
    obj_list = await app_state.func_request_object_list_read(request=request)
    app_state.func_object_batch_check(app_state=app_state, items=obj_list)
    return {"status": 1, "message": await app_state.func_mongodb_create(client_mongodb=app_state.client_mongodb, config_mongodb_my_create_allowed=app_state.config_mongodb_my_create_allowed, database=oq["database"], table=oq["table"], obj_list=obj_list, user_id=request.state.user["id"])}

@router.post("/my/blob-delete-url")
async def func_api_my_blob_delete_url(*, request: Request):
    app_state = request.app.state
    ob = await app_state.func_request_param_read(request=request, mode="body", param_specs=[{"name": "service", "type": "str", "required": True, "allowed": app_state.config_blob_services}, {"name": "url", "type": "list:str", "required": True, "max_length": 500}])
    await app_state.func_blob_url_delete(app_state=app_state, service=ob["service"], urls=ob["url"], user_id=request.state.user["id"])
    return {"status": 1, "message": f"{len(ob['url'])} {ob['service']} URLs processed"}

@router.delete("/my/blob-delete-all")
async def func_api_my_blob_delete_all(*, request: Request):
    app_state = request.app.state
    user_id = request.state.user["id"]
    res = await app_state.func_blob_delete_all(app_state=app_state, user_id=user_id, limit=500)
    return {"status": 1, "message": res}

@router.post("/my/api-key-create")
async def func_api_my_api_key_create(*, request: Request):
    app_state = request.app.state
    ob = await app_state.func_request_param_read(request=request, mode="body", param_specs=[{"name": "name", "type": "str", "required": True}, {"name": "scopes", "type": "list:str"}, {"name": "expire_days", "type": "int", "minimum": 1, "maximum": 3650}], strict=True, strict_types=True, reject_unknown=True)
    unknown = [s for s in ob["scopes"] or [] if "api_key" not in ((app_state.config_api.get(s) or {}).get("auth") or [])]
    if unknown: raise app_state.func_api_error(message=f"scopes must be config_api keys (\"METHOD /path\") whose auth has api_key: {', '.join(unknown)}", status_code=400)
    res = await app_state.func_api_key_create(client_postgres=app_state.client_postgres_dict.get("master"), user_id=request.state.user["id"], name=ob["name"].strip()[:100], scopes=ob["scopes"], expire_days=ob["expire_days"], config_api_key_max=app_state.config_api_key_max)
    return {"status": 1, "message": res}

@router.post("/my/totp-setup")
async def func_api_my_totp_setup(*, request: Request):
    app_state = request.app.state
    issuer = app_state.config_totp_issuer or app_state.func_redis_key_prefix(postgres_url=getattr(app_state, "config_postgres_url_master", None) or (app_state.config_postgres_url_dict or {}).get("master")).rstrip(":") or "Atom"
    res = await app_state.func_totp_setup(client_postgres=app_state.client_postgres_dict.get("master"), user_id=request.state.user["id"], config_totp_encryption_key=app_state.config_totp_encryption_key, issuer=issuer)
    return {"status": 1, "message": res}

@router.post("/my/totp-enable")
async def func_api_my_totp_enable(*, request: Request):
    app_state = request.app.state
    ob = await app_state.func_request_param_read(request=request, mode="body", param_specs=[{"name": "code", "type": "str", "required": True}], strict=True, reject_unknown=True)
    res = await app_state.func_totp_enable(client_postgres=app_state.client_postgres_dict.get("master"), user_id=request.state.user["id"], code=ob["code"], config_totp_encryption_key=app_state.config_totp_encryption_key)
    return {"status": 1, "message": res}

@router.post("/my/totp-disable")
async def func_api_my_totp_disable(*, request: Request):
    app_state = request.app.state
    ob = await app_state.func_request_param_read(request=request, mode="body", param_specs=[{"name": "code", "type": "str", "required": True}], strict=True, reject_unknown=True)
    res = await app_state.func_totp_disable(client_postgres=app_state.client_postgres_dict.get("master"), user_id=request.state.user["id"], code=ob["code"], config_totp_encryption_key=app_state.config_totp_encryption_key)
    return {"status": 1, "message": res}
