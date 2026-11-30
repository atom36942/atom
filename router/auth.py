# import
import hmac
from fastapi import APIRouter
from fastapi import Request

# router
router = APIRouter()

# api
@router.post("/auth/signup-username-password")
async def func_api_auth_signup_username_password(*, request: Request):
    app_state = request.app.state
    app_state.func_auth_config_check(client_postgres=request.state.client_postgres, config_token_secret_key=app_state.config_token_secret_key)
    ob = await app_state.func_request_param_read(request=request, mode="body", param_specs=[{"name": "role", "type": "int", "required": True, "allowed": app_state.config_signup_allowed_roles}, {"name": "username", "type": "str", "required": True}, {"name": "password", "type": "str", "required": True}, {"name": "source", "type": "int"}])
    app_state.func_postgres_column_regex_check(column_regex=app_state.func_postgres_column_regex_read(app_state=app_state, table="users"), obj_list=[app_state.func_route_login_value_clean(ob=ob, field="username")])
    user = await app_state.func_auth_signup_password(client_postgres=request.state.client_postgres, client_password_hasher=app_state.client_password_hasher, role=ob["role"], username=ob["username"], password=ob["password"], source=ob.get("source"), config_signup_allowed_roles=app_state.config_signup_allowed_roles)
    return {"status": 1, "message": await app_state.func_token_issue(app_state=app_state, user=user)}

@router.post("/auth/login-username-password")
async def func_api_auth_login_username_password(*, request: Request):
    app_state = request.app.state
    app_state.func_auth_config_check(client_postgres=request.state.client_postgres, config_token_secret_key=app_state.config_token_secret_key)
    ob = await app_state.func_request_param_read(request=request, mode="body", param_specs=[{"name": "role", "type": "int", "allowed": app_state.func_auth_role_allowed_values(roles=app_state.config_login_allowed_roles)}, {"name": "username", "type": "str", "required": True}, {"name": "password", "type": "str", "required": True}])
    app_state.func_postgres_column_regex_check(column_regex=app_state.func_postgres_column_regex_read(app_state=app_state, table="users"), obj_list=[app_state.func_route_login_value_clean(ob=ob, field="username")])
    return {"status": 1, "message": await app_state.func_route_login_password(request=request, ob=ob, field="username")}

@router.post("/auth/login-email-password")
async def func_api_auth_login_email_password(*, request: Request):
    app_state = request.app.state
    app_state.func_auth_config_check(client_postgres=request.state.client_postgres, config_token_secret_key=app_state.config_token_secret_key)
    ob = await app_state.func_request_param_read(request=request, mode="body", param_specs=[{"name": "role", "type": "int", "allowed": app_state.func_auth_role_allowed_values(roles=app_state.config_login_allowed_roles)}, {"name": "email", "type": "str", "required": True}, {"name": "password", "type": "str", "required": True}])
    app_state.func_postgres_column_regex_check(column_regex=app_state.func_postgres_column_regex_read(app_state=app_state, table="users"), obj_list=[app_state.func_route_login_value_clean(ob=ob, field="email")])
    return {"status": 1, "message": await app_state.func_route_login_password(request=request, ob=ob, field="email")}

@router.post("/auth/login-mobile-password")
async def func_api_auth_login_mobile_password(*, request: Request):
    app_state = request.app.state
    app_state.func_auth_config_check(client_postgres=request.state.client_postgres, config_token_secret_key=app_state.config_token_secret_key)
    ob = await app_state.func_request_param_read(request=request, mode="body", param_specs=[{"name": "role", "type": "int", "allowed": app_state.func_auth_role_allowed_values(roles=app_state.config_login_allowed_roles)}, {"name": "mobile", "type": "str", "required": True}, {"name": "password", "type": "str", "required": True}])
    app_state.func_postgres_column_regex_check(column_regex=app_state.func_postgres_column_regex_read(app_state=app_state, table="users"), obj_list=[app_state.func_route_login_value_clean(ob=ob, field="mobile")])
    return {"status": 1, "message": await app_state.func_route_login_password(request=request, ob=ob, field="mobile")}

@router.post("/auth/login-id-ext-password")
async def func_api_auth_login_id_ext_password(*, request: Request):
    app_state = request.app.state
    app_state.func_auth_config_check(client_postgres=request.state.client_postgres, config_token_secret_key=app_state.config_token_secret_key)
    ob = await app_state.func_request_param_read(request=request, mode="body", param_specs=[{"name": "role", "type": "int", "allowed": app_state.func_auth_role_allowed_values(roles=app_state.config_login_allowed_roles)}, {"name": "id_ext", "type": "str", "required": True}, {"name": "password", "type": "str", "required": True}])
    app_state.func_postgres_column_regex_check(column_regex=app_state.func_postgres_column_regex_read(app_state=app_state, table="users"), obj_list=[app_state.func_route_login_value_clean(ob=ob, field="id_ext")])
    return {"status": 1, "message": await app_state.func_route_login_password(request=request, ob=ob, field="id_ext")}

@router.post("/auth/login-email-otp")
async def func_api_auth_login_email_otp(*, request: Request):
    app_state = request.app.state
    app_state.func_auth_config_check(client_postgres=request.state.client_postgres, config_token_secret_key=app_state.config_token_secret_key)
    ob = await app_state.func_request_param_read(request=request, mode="body", param_specs=[{"name": "role", "type": "int", "required": True, "allowed": app_state.func_auth_role_allowed_values(roles=app_state.config_login_allowed_roles)}, {"name": "email", "type": "str", "required": True}, {"name": "otp", "type": "int", "required": True}, {"name": "source", "type": "int"}])
    app_state.func_postgres_column_regex_check(column_regex=app_state.func_postgres_column_regex_read(app_state=app_state, table="users"), obj_list=[app_state.func_route_login_value_clean(ob=ob, field="email")])
    return {"status": 1, "message": await app_state.func_route_login_otp(request=request, ob=ob, field="email")}

@router.post("/auth/login-mobile-otp")
async def func_api_auth_login_mobile_otp(*, request: Request):
    app_state = request.app.state
    app_state.func_auth_config_check(client_postgres=request.state.client_postgres, config_token_secret_key=app_state.config_token_secret_key)
    ob = await app_state.func_request_param_read(request=request, mode="body", param_specs=[{"name": "role", "type": "int", "required": True, "allowed": app_state.func_auth_role_allowed_values(roles=app_state.config_login_allowed_roles)}, {"name": "mobile", "type": "str", "required": True}, {"name": "otp", "type": "int", "required": True}, {"name": "source", "type": "int"}])
    app_state.func_postgres_column_regex_check(column_regex=app_state.func_postgres_column_regex_read(app_state=app_state, table="users"), obj_list=[app_state.func_route_login_value_clean(ob=ob, field="mobile")])
    return {"status": 1, "message": await app_state.func_route_login_otp(request=request, ob=ob, field="mobile")}

@router.post("/auth/login-oidc")
async def func_api_auth_login_oidc(*, request: Request):
    app_state = request.app.state
    app_state.func_auth_config_check(client_postgres=request.state.client_postgres, config_token_secret_key=app_state.config_token_secret_key)
    if not app_state.config_oidc_provider: raise app_state.func_api_error(message="OIDC not configured: set config_oidc_provider", status_code=400)
    ob = await app_state.func_request_param_read(request=request, mode="body", param_specs=[{"name": "provider", "type": "str", "required": True, "allowed": list(app_state.config_oidc_provider)}, {"name": "id_token", "type": "str", "required": True}, {"name": "role", "type": "int", "required": True, "allowed": app_state.func_auth_role_allowed_values(roles=app_state.config_login_allowed_roles)}, {"name": "nonce", "type": "str"}, {"name": "source", "type": "int"}])
    provider = app_state.config_oidc_provider[ob["provider"]]
    claims = await app_state.func_oidc_verify(client_http=app_state.client_http, cache_oidc=app_state.cache_oidc, provider=provider, id_token=ob["id_token"], nonce=ob.get("nonce"))
    user = await app_state.func_oidc_user_find_or_create(client_postgres=request.state.client_postgres, name=ob["provider"], provider=provider, claims=claims, role=ob["role"], source=ob.get("source"), config_signup_allowed_roles=app_state.config_signup_allowed_roles)
    return {"status": 1, "message": await app_state.func_totp_login_finish(app_state=app_state, user=user)}

@router.post("/auth/login-totp")
async def func_api_auth_login_totp(*, request: Request):
    app_state = request.app.state
    app_state.func_auth_config_check(client_postgres=request.state.client_postgres, config_token_secret_key=app_state.config_token_secret_key)
    ob = await app_state.func_request_param_read(request=request, mode="body", param_specs=[{"name": "mfa_token", "type": "str", "required": True}, {"name": "code", "type": "str", "required": True}], strict=True, reject_unknown=True)
    return {"status": 1, "message": await app_state.func_totp_login(app_state=app_state, client_postgres=app_state.client_postgres_dict.get("master"), mfa_token=ob["mfa_token"], code=ob["code"])}

@router.post("/auth/login-password")
async def func_api_auth_login_password(*, request: Request):
    app_state = request.app.state
    ob = await app_state.func_request_param_read(request=request, mode="body", param_specs=[{"name": "password", "type": "str", "required": True}])
    if not app_state.config_login_password: raise app_state.func_api_error(message="config_login_password not configured", status_code=500)
    if not hmac.compare_digest(str(ob["password"]), str(app_state.config_login_password)): raise app_state.func_api_error(message="incorrect password", status_code=401)
    return {"status": 1, "message": "ok"}
