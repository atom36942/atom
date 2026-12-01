# import
import asyncio
from fastapi import APIRouter
from fastapi import Request
from function.route_param_spec import OBJECT_READ
from function.route_param_spec import OBJECT_READ_EXPORT
from function.route_param_spec import TABLE_COLUMN_DISTINCT
from function.route_param_spec import TABLE_COLUMN_GROUPBY

# router
router = APIRouter()

# api
@router.post("/public/object-create")
async def func_api_public_object_create(*, request: Request):
    app_state = request.app.state
    oq = await app_state.func_request_param_read(request=request, mode="query", param_specs=[{"name": "table", "type": "str", "required": True}, {"name": "mode", "type": "str", "allowed": ["now", "buffer"] + app_state.config_queue_brokers, "default": "now"}])
    obj_list = app_state.func_object_honeypot_check(app_state=app_state, obj_list=await app_state.func_request_object_list_read(request=request))
    app_state.func_object_batch_check(app_state=app_state, items=obj_list)
    app_state.func_object_access(app_state=app_state, connection=request.state.connection, table=oq["table"], group="public", action="create", obj_list=obj_list)
    app_state.func_postgres_table_column_check(app_state=app_state, cache_postgres_schema=request.state.cache_postgres_schema, table=oq["table"], column="created_by_id", purpose="ownership tracking")
    obj_list = app_state.func_request_audit_fields_add(request=request, obj_list=obj_list, field="created_by_id")
    return {"status": 1, "message": await app_state.func_route_object_create(request=request, table=oq["table"], mode=oq["mode"], obj_list=obj_list)}

@router.get("/public/object-read")
async def func_api_public_object_read(*, request: Request):
    app_state = request.app.state
    oq = await app_state.func_request_param_read(request=request, mode="query", param_specs=OBJECT_READ + [{"name": "limit", "type": "int", "default": app_state.config_sql_read_rows_default}])
    return {"status": 1, "message": await app_state.func_route_object_read(request=request, group="public", params=oq)}

@router.get("/public/object-read-export")
async def func_api_public_object_read_export(*, request: Request):
    app_state = request.app.state
    oq = await app_state.func_request_param_read(request=request, mode="query", param_specs=OBJECT_READ_EXPORT, strict=True, strict_types=True, reject_unknown=True)
    return await app_state.func_route_object_read_export(request=request, group="public", params=oq)
    
@router.get("/public/number-convert")
async def func_api_public_number_convert(*, request: Request):
    app_state = request.app.state
    oq = await app_state.func_request_param_read(request=request, mode="query", param_specs=[{"name": "datatype", "type": "str", "required": True, "allowed": ["smallint", "int", "bigint"]}, {"name": "mode", "type": "str", "required": True, "allowed": ["encode", "decode"]}, {"name": "x", "type": "str", "required": True}])
    res = app_state.func_number_convert(datatype=oq["datatype"], mode=oq["mode"], x=oq["x"])
    return {"status": 1, "message": res}

@router.post("/public/otp-verify")
async def func_api_public_otp_verify(*, request: Request):
    app_state = request.app.state
    oq = await app_state.func_request_param_read(request=request, mode="body", param_specs=[{"name": "type", "type": "str", "required": True, "allowed": ["email", "mobile"]}, {"name": "value", "type": "str", "required": True}, {"name": "otp", "type": "int", "required": True}])
    return {"status": 1, "message": await app_state.func_otp_verify(client_postgres=request.state.client_postgres, otp=oq["otp"], email=oq["value"] if oq["type"] == "email" else None, mobile=oq["value"] if oq["type"] == "mobile" else None, config_otp_expire_sec=app_state.config_otp_expire_sec, config_otp_static=app_state.config_otp_static, config_otp_attempt_max=app_state.config_otp_attempt_max)}

@router.post("/public/otp-send-email")
async def func_api_public_otp_send_email(*, request: Request):
    app_state = request.app.state
    ob = await app_state.func_request_param_read(request=request, mode="body", param_specs=[{"name": "service", "type": "str", "required": True, "allowed": app_state.config_email_services}, {"name": "email", "type": "str", "required": True}], strict=True, strict_types=True, reject_unknown=True)
    return {"status": 1, "message": await app_state.func_otp_send(app_state=app_state, client_postgres=request.state.client_postgres, service=ob["service"], email=ob["email"])}

@router.post("/public/otp-send-mobile")
async def func_api_public_otp_send_mobile(*, request: Request):
    app_state = request.app.state
    ob = await app_state.func_request_param_read(request=request, mode="body", param_specs=[{"name": "service", "type": "str", "required": True, "allowed": app_state.config_mobile_services}, {"name": "mobile", "type": "str", "required": True}], strict=True, strict_types=True, reject_unknown=True)
    return {"status": 1, "message": await app_state.func_otp_send(app_state=app_state, client_postgres=request.state.client_postgres, service=ob["service"], mobile=ob["mobile"])}

@router.post("/public/otp-send-mobile-sns-template")
async def func_api_public_otp_send_mobile_sns_template(*, request: Request):
    app_state = request.app.state
    ob = await app_state.func_request_param_read(request=request, mode="body", param_specs=[{"name": "mobile", "type": "str", "required": True}], strict=True, strict_types=True, reject_unknown=True)
    return {"status": 1, "message": await app_state.func_otp_send(app_state=app_state, client_postgres=request.state.client_postgres, service="sns", mobile=ob["mobile"], is_sns_template=True)}

@router.get("/public/table-column-groupby")
async def func_api_public_table_column_groupby(*, request: Request):
    app_state = request.app.state
    oq = await app_state.func_request_param_read(request=request, mode="query", param_specs=TABLE_COLUMN_GROUPBY)
    return {"status": 1, "message": await app_state.func_route_table_column_groupby(request=request, group="public", params=oq)}

@router.get("/public/table-column-distinct")
async def func_api_public_table_column_distinct(*, request: Request):
    app_state = request.app.state
    oq = await app_state.func_request_param_read(request=request, mode="query", param_specs=TABLE_COLUMN_DISTINCT)
    return {"status": 1, "message": await app_state.func_route_table_column_distinct(request=request, group="public", params=oq)}

@router.post("/public/blob-upload-file")
async def func_api_public_blob_upload_file(*, request: Request):
    app_state = request.app.state
    of = await app_state.func_request_param_read(request=request, mode="form", param_specs=[{"name": "service", "type": "str", "required": True, "allowed": app_state.config_blob_services}, {"name": "container", "type": "str", "required": True}, {"name": "file", "type": "file", "required": True}])
    res = await app_state.func_blob_upload_file(app_state=app_state, service=of["service"], container=of["container"], files=of["file"], user_id=request.state.user.get("id"))
    return {"status": 1, "message": res}

@router.post("/public/blob-upload-presigned")
async def func_api_public_blob_upload_presigned(*, request: Request):
    app_state = request.app.state
    oq = await app_state.func_request_param_read(request=request, mode="query", param_specs=[{"name": "service", "type": "str", "required": True, "allowed": app_state.config_blob_services}, {"name": "container", "type": "str", "required": True}, {"name": "count", "type": "int", "default": 1}])
    res = await app_state.func_blob_upload_url(app_state=app_state, service=oq["service"], container=oq["container"], count=oq["count"], user_id=request.state.user.get("id"))
    return {"status": 1, "message": res}

@router.post("/public/password-set")
async def func_api_public_password_set(*, request: Request):
    app_state = request.app.state
    ob = await app_state.func_request_param_read(request=request, mode="body", param_specs=[{"name": "role", "type": "int", "required": True, "allowed": app_state.func_auth_role_allowed_values(roles=app_state.config_login_allowed_roles)}, {"name": "email", "type": "str"}, {"name": "mobile", "type": "str"}, {"name": "otp", "type": "int", "required": True}, {"name": "password", "type": "str", "required": True}], strict=True, reject_unknown=True)
    res = await app_state.func_user_password_set(client_postgres=request.state.client_postgres, client_password_hasher=app_state.client_password_hasher, cache_postgres_schema=request.state.cache_postgres_schema, column_regex=app_state.func_postgres_column_regex_read(app_state=app_state, table="users"), role=ob["role"], email=ob.get("email"), mobile=ob.get("mobile"), otp=ob["otp"], password=ob["password"], config_otp_expire_sec=app_state.config_otp_expire_sec, config_otp_static=app_state.config_otp_static, config_otp_attempt_max=app_state.config_otp_attempt_max)
    return {"status": 1, "message": res}

@router.post("/public/password-hash")
async def func_api_public_password_hash(*, request: Request):
    app_state = request.app.state
    ob = await app_state.func_request_param_read(request=request, mode="body", param_specs=[{"name": "password", "type": "str", "required": True}])
    return {"status": 1, "message": await asyncio.to_thread(app_state.client_password_hasher.hash, str(ob["password"]))}
