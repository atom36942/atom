# import
from fastapi import APIRouter
from fastapi import Request
from function.route_param_spec import OBJECT_READ
from function.route_param_spec import OBJECT_READ_EXPORT
from function.route_param_spec import PAGE
from function.route_param_spec import TABLE_COLUMN_DISTINCT
from function.route_param_spec import TABLE_COLUMN_GROUPBY

# router
router = APIRouter()

# api
@router.post("/private/email-send")
async def func_api_private_email_send(*, request: Request):
    app_state = request.app.state
    ob = await app_state.func_request_param_read(request=request, mode="body", param_specs=[{"name": "service", "type": "str", "required": True, "allowed": app_state.config_email_services}, {"name": "sender", "type": "str", "required": True}, {"name": "to", "type": "list", "required": True}, {"name": "subject", "type": "str", "required": True}, {"name": "text", "type": "str", "required": True}, {"name": "cc", "type": "list", "default": []}, {"name": "bcc", "type": "list", "default": []}, {"name": "reply_to", "type": "list", "default": []}])
    res = await app_state.func_email_send(app_state=app_state, service=ob["service"], sender=ob["sender"], to=ob["to"], subject=ob["subject"], text=ob["text"], cc=ob["cc"], bcc=ob["bcc"], reply_to=ob["reply_to"])
    return {"status": 1, "message": res}

@router.post("/private/blob-upload-file")
async def func_api_private_blob_upload_file(*, request: Request):
    app_state = request.app.state
    of = await app_state.func_request_param_read(request=request, mode="form", param_specs=[{"name": "service", "type": "str", "required": True, "allowed": app_state.config_blob_services}, {"name": "container", "type": "str", "required": True}, {"name": "file", "type": "file", "required": True}])
    res = await app_state.func_blob_upload_file(app_state=app_state, service=of["service"], container=of["container"], files=of["file"], user_id=request.state.user["id"])
    return {"status": 1, "message": res}

@router.post("/private/blob-upload-presigned")
async def func_api_private_blob_upload_presigned(*, request: Request):
    app_state = request.app.state
    oq = await app_state.func_request_param_read(request=request, mode="query", param_specs=[{"name": "service", "type": "str", "required": True, "allowed": app_state.config_blob_services}, {"name": "container", "type": "str", "required": True}, {"name": "count", "type": "int", "default": 1}])
    res = await app_state.func_blob_upload_url(app_state=app_state, service=oq["service"], container=oq["container"], count=oq["count"], user_id=request.state.user["id"])
    return {"status": 1, "message": res}

@router.get("/private/object-read")
async def func_api_private_object_read(*, request: Request):
    app_state = request.app.state
    oq = await app_state.func_request_param_read(request=request, mode="query", param_specs=OBJECT_READ + [{"name": "limit", "type": "int", "default": app_state.config_sql_read_rows_default}])
    return {"status": 1, "message": await app_state.func_route_object_read(request=request, group="private", params=oq)}

@router.get("/private/object-read-export")
async def func_api_private_object_read_export(*, request: Request):
    app_state = request.app.state
    oq = await app_state.func_request_param_read(request=request, mode="query", param_specs=OBJECT_READ_EXPORT, strict=True, strict_types=True, reject_unknown=True)
    return await app_state.func_route_object_read_export(request=request, group="private", params=oq)

@router.get("/private/user-read")
async def func_api_private_user_read(*, request: Request):
    app_state = request.app.state
    oq = await app_state.func_request_param_read(request=request, mode="query", param_specs=[{"name": "limit", "type": "int", "default": app_state.config_sql_read_rows_default}] + PAGE + [{"name": "order", "type": "str", "default": "id desc"}, {"name": "filter", "type": "list", "default": []}], reject_unknown=True)
    return {"status": 1, "message": await app_state.func_route_user_read(request=request, params=oq)}

@router.get("/private/table-column-groupby")
async def func_api_private_table_column_groupby(*, request: Request):
    app_state = request.app.state
    oq = await app_state.func_request_param_read(request=request, mode="query", param_specs=TABLE_COLUMN_GROUPBY)
    return {"status": 1, "message": await app_state.func_route_table_column_groupby(request=request, group="private", params=oq)}

@router.get("/private/table-column-distinct")
async def func_api_private_table_column_distinct(*, request: Request):
    app_state = request.app.state
    oq = await app_state.func_request_param_read(request=request, mode="query", param_specs=TABLE_COLUMN_DISTINCT)
    return {"status": 1, "message": await app_state.func_route_table_column_distinct(request=request, group="private", params=oq)}
