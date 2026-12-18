# import
import ipaddress
import re
import sys
from typing import Any
from fastapi import FastAPI
from starlette.routing import WebSocketRoute
from starlette.datastructures import State
from .ai import AI_CLIENT
from .api import API_METHODS
from .api import func_api_route_split
from .app import func_app_route_list
from .app import func_app_state_values
from .client import PASSWORD_HASH_PROFILE
from .postgres_schema import CONTROL_ACCESS
from .postgres_schema import func_postgres_control_flat
from .postgres_schema import func_postgres_control_path
from .postgres_schema import func_postgres_schema_config_validate
from .postgres_schema import func_postgres_schema_dict
from .postgres_schema import func_postgres_users_access
from .schedule import func_schedule_read
from .webhook import func_webhook_verify_scheme_check

# function
def func_config_int_check(*, value, key: str, min_value: int = 1, max_value: int | None = None, is_strict: bool = False) -> int:
    """A setting or config_api value as an int from min_value to max_value (None: no maximum), for the startup checks: a bool always fails; is_strict also refuses text and floats ("10", 1.5) instead of converting them."""
    message = f"{key} must be an integer" + (f" from {min_value} to {max_value}" if max_value is not None else f" of at least {min_value}")
    if isinstance(value, bool) or (is_strict and not isinstance(value, int)): raise ValueError(message)
    try: value = int(value)
    except (TypeError, ValueError): raise ValueError(message) from None
    if value < min_value or (max_value is not None and value > max_value): raise ValueError(message)
    return value

def func_config_log_api_table_check(*, app_state: State) -> None:
    """Stop startup when API logging is on but the log database has no log_api table (rows would be dropped silently)."""
    log_db = getattr(app_state, "cache_log_api_database", None)
    if not app_state.config_is_log_api or app_state.config_is_read_only or log_db not in app_state.client_postgres_dict: return
    if "log_api" not in app_state.cache_postgres_schema_dict.get(log_db, {}): raise Exception(f"database {log_db} has no log_api table (it is in config_postgres_schema_{log_db})")

def func_config_database_check(*, app_state: State) -> None:
    """Validate database pool sizing and named PostgreSQL connections."""
    pool_min = func_config_int_check(value=getattr(app_state, "config_postgres_pool_min_size", None), key="config_postgres_pool_min_size")
    pool_max = func_config_int_check(value=getattr(app_state, "config_postgres_pool_max_size", None), key="config_postgres_pool_max_size")
    if pool_max < pool_min: raise Exception("config_postgres_pool_max_size must be greater than or equal to config_postgres_pool_min_size")
    for key, example in (("config_postgres_url", "master"), ("config_redis_url", "api_response"), ("config_clickhouse_url", "master"), ("config_mssql_url", "master")):
        if getattr(app_state, key, None) is not None: raise Exception(f"{key} needs a name suffix, e.g. {key}_{example}")
    url_dict_value = getattr(app_state, "config_postgres_url_dict", None)
    if url_dict_value is not None and not isinstance(url_dict_value, dict): raise Exception("config_postgres_url_dict must be dict or None")
    url_dict = url_dict_value or {}
    for name, url in url_dict.items():
        if not isinstance(name, str) or not re.fullmatch(r"[A-Za-z][A-Za-z0-9_]*", name): raise Exception(f"invalid config_postgres_url_dict name: {name}")
        if not isinstance(url, str) or not url.strip().lower().startswith(("postgres://", "postgresql://")): raise Exception(f"invalid PostgreSQL URL for config_postgres_url_dict '{name}'")
    if url_dict and "master" not in url_dict: raise Exception("config_postgres_url_master is required: master is the default database")
    for key in ("config_clickhouse_url_dict", "config_mssql_url_dict"):
        named_url_dict = getattr(app_state, key, None)
        if named_url_dict is not None and not isinstance(named_url_dict, dict): raise Exception(f"{key} must be dict or None")
        for name, url in (named_url_dict or {}).items():
            if not isinstance(name, str) or not re.fullmatch(r"[A-Za-z][A-Za-z0-9_]*", name): raise Exception(f"invalid {key} name: {name}")
            if url is not None and not isinstance(url, str): raise Exception(f"invalid URL for {key} '{name}'")
    # per-database pool sizes: config_<db>_pool_min_size_<name> / _max_size_<name> must name a database that has a URL, a typo would be silently ignored
    values = func_app_state_values(app_state=app_state)    # Starlette's State keeps its values in _state
    for db in ("postgres", "mssql"):
        names = set(getattr(app_state, f"config_{db}_url_dict", None) or {})
        for key in sorted(values):
            match = re.fullmatch(rf"config_{db}_pool_(min|max)_size_(\w+)", key)
            if not match: continue
            if match.group(2) not in names: raise Exception(f"{key}: no database named {match.group(2)} (config_{db}_url_{match.group(2)} is not set)")
            func_config_int_check(value=values[key], key=key)
        for name in names:
            if values.get(f"config_{db}_pool_min_size_{name}") is None and values.get(f"config_{db}_pool_max_size_{name}") is None: continue
            size_min, size_max = (int(values.get(f"config_{db}_pool_{size}_size_{name}") or values.get(f"config_{db}_pool_{size}_size")) for size in ("min", "max"))
            if size_max < size_min: raise Exception(f"config_{db}_pool_max_size_{name} ({size_max}) must be at least its min size ({size_min})")
    # per-database buffer flush interval: config_postgres_buffer_flush_auto_sec_<name> must name a database that has a URL
    for key in sorted(values):
        match = re.fullmatch(r"config_postgres_buffer_flush_auto_sec_(\w+)", key)
        if not match: continue
        if match.group(1) not in set(getattr(app_state, "config_postgres_url_dict", None) or {}): raise Exception(f"{key}: no database named {match.group(1)} (config_postgres_url_{match.group(1)} is not set)")
        func_config_int_check(value=values[key], key=key)

def func_config_postgres_schema_check(*, app_state: State) -> None:
    """Stop startup on a wrong config_postgres_schema_<name>: master missing, a name without a database (config_postgres_url_<name>), an invalid table,
    or API logging on while config_postgres_db_log_api names no database, or log_api ends up in no schema or in two (Atom places it in the one config_postgres_db_log_api names)."""
    values = func_app_state_values(app_state=app_state)
    schemas = func_postgres_schema_dict(values=values)
    if not isinstance(schemas.get("master"), dict): raise Exception("config_postgres_schema_master is required: Atom's tables live there")
    url_names = set(values.get("config_postgres_url_dict") or {})
    if values.get("config_is_log_api", True):    # the log's database first: its schema may exist only because Atom placed log_api there
        target = values.get("config_postgres_db_log_api") or "master"
        if not isinstance(target, str) or not re.fullmatch(r"[A-Za-z][A-Za-z0-9_]*", target): raise Exception(f"config_postgres_db_log_api must be a database name (config_postgres_url_<name>), got {target!r}")
        if url_names and target not in url_names: raise Exception(f"config_postgres_db_log_api is {target}: no database named {target} (add config_postgres_url_{target} to .env)")
    for name, schema in schemas.items():
        if not re.fullmatch(r"[A-Za-z][A-Za-z0-9_]*", name): raise Exception(f"invalid config_postgres_schema_ name: {name!r}")
        if url_names and name not in url_names: raise Exception(f"config_postgres_schema_{name}: no database named {name} (config_postgres_url_{name} is not set)")
        try: func_postgres_schema_config_validate(config_postgres_schema=schema)
        except Exception as e: raise Exception(f"config_postgres_schema_{name}: {e}") from None
    if values.get("config_is_log_api", True):
        holders = [name for name, schema in schemas.items() if "log_api" in (schema.get("table") or {})]
        if not holders: raise Exception("config_is_log_api is on but no config_postgres_schema_<name> has log_api: keep Atom's log_api in config_postgres_schema_master and pick its database with config_postgres_db_log_api: docs/database.md, Storing Logs in an Isolated Database")
        if len(holders) > 1: raise Exception(f"log_api is in config_postgres_schema_{holders[0]} and config_postgres_schema_{holders[1]}: keep Atom's log_api in master only and pick its database with config_postgres_db_log_api")

SETTINGS_REMOVED = {
    "config_is_pgweb_enabled": "was removed in Atom 37.0.0 with PgWeb: use pgquark (https://github.com/atom36942/pgquark), a standalone Postgres client",
    "config_mongodb_url": "was removed in Atom 36.0.0 with MongoDB: keep documents in Postgres jsonb, or open a project client with func_extend_client",
    "config_mongodb_my_create_allowed": "was removed in Atom 36.0.0 with MongoDB (/my/mongodb-object-create is gone)",
    "config_table": "was removed in Atom 9.0.0: set a table's buffer size in control.table.buffer_limit of config_postgres_schema_<name> ({table: rows})",
    "config_sql": "was removed in Atom 9.0.0: its queries are Atom's own; set config_cache_rows_max_config, config_cache_rows_max_users_role, config_cache_rows_max_users_deactivated, config_cache_rows_max_users_deleted and config_profile_metadata_sql instead",
    **{key: f"was removed: use {path} in config_postgres_schema_<name>" for key, path in {"config_table_public_create_allowed": "control.tier.public.create", "config_table_public_read_allowed": "control.tier.public.read", "config_table_private_read_allowed": "control.tier.private.read", "config_table_my_create_blocked": "control.tier.my.create", "config_table_my_read_blocked": "control.tier.my.read", "config_table_my_delete_all_allowed": "control.tier.my.delete_all", "config_table_write_blocked": "nothing (the /admin routes reach every table; control.tier.my opens tables to users)", "config_table_exclude_from_users_delete": "nothing (the users-delete worker skips users and log_users_delete)", "config_column_private_read_blocked": "read_blocked: [\"private\"] on the column", "config_column_int_mapping": "int_mapping on the column (users role: config_users_role_label; permissions: from config_api)"}.items()},
    "config_column_regex": "was removed in Atom 24.0.0: set regex and regex_message on each column in config_postgres_schema_<name> (users.password included: checked before it is hashed)",
    **dict.fromkeys(("config_column_token_encode", "config_column_users_private_read", "config_column_single_update", "config_column_users_my_blocked", "config_column_users_blocked"), "was removed in Atom 24.0.0: list the users columns in config_users_token_column, config_users_private_read_column, config_users_update_alone_column; a column only an admin may change gets \"write_blocked\": [\"my\"], one no request may change \"write_blocked\": [\"my\", \"public\", \"private\", \"admin\"]"),
    **{key: f"was removed in Atom 24.0.0: use {use} in config_postgres_schema_<name>" for key, use in {"config_column_read_blocked": "\"read_blocked\": [\"my\", \"public\", \"private\", \"admin\"] on each column to hide", "config_column_audit_blocked": "nothing: the audit columns (created_at, created_by_id, updated_at, updated_by_id, deleted_at, deleted_by_id) are always set by Atom", "config_column_admin": "\"write_blocked\": [\"my\", \"public\"] on each column only an admin may set", "config_column_ownership_read": "\"ownership\": [\"read\", ...] on each owner column (created_by_id is always the owner)", "config_column_ownership_update": "\"ownership\": [\"update\", ...] on each owner column", "config_column_ownership_delete": "\"ownership\": [\"delete\", ...] on each owner column"}.items()},
    **dict.fromkeys(("config_inmemory_cache_cleanup_auto_sec", "config_schedule_check_sec"), "was removed in Atom 22.0.0: fixed in code (cache cleanup every 300 s, schedule check every 600 s)"),
    **dict.fromkeys(("config_webhook_timeout_sec", "config_webhook_retry_max", "config_webhook_retry_wait_sec", "config_webhook_poll_sec", "config_webhook_verify_tolerance_sec"), "was removed in Atom 22.0.0: webhook timing is fixed (10 s timeout, 8 retries from 60 s doubling, 5 s poll, 300 s signature tolerance)"),
    **dict.fromkeys(("config_permission_table", "config_permission_user_roles", "config_permission_user_column_blocked", "config_permission_table_write_allowed", "config_permission_user_create_roles", "config_table_permission_write_allowed", "config_column_users_permission_blocked"), "was removed in Atom 22.0.0 with the /permission routes: grant a user the id of the /admin route instead (users.permissions holds route ids only)"),
    **{key: f"was renamed to {new}" for key, new in {"config_otp_retention_day": "control.table.retention_day.otp", "config_log_api_retention_day": "control.table.retention_day.log_api", "config_users_delete_retention_day": "config_retention_day_user_soft_deleted", "config_retention_day_otp": "control.table.retention_day.otp", "config_retention_day_log_api": "control.table.retention_day.log_api", "config_retention_day_script_run": "control.table.retention_day.script_run", "config_retention_day_users_delete": "config_retention_day_user_soft_deleted", "config_webhook_is_active": "config_is_webhook_active", "config_sftp_is_host_verify": "config_is_sftp_host_verify", "config_cors_allow_credentials": "config_is_cors_allow_credentials"}.items()},
    **{key: f"was renamed in Atom 34.0.0 to {new}" for key, new in {"config_access_token_expires_sec": "config_access_token_expire_sec", "config_refresh_token_expires_sec": "config_refresh_token_expire_sec", "config_otp_expiry_sec": "config_otp_expire_sec", "config_otp_max_attempt": "config_otp_attempt_max", "config_otp_max_send_per_hour": "config_otp_send_per_hour_max", "config_blob_expire_sec_preview": "config_blob_preview_expire_sec", "config_blob_expire_sec_upload": "config_blob_upload_expire_sec", "config_blob_expire_sec_container_sas": "config_blob_container_sas_expire_sec", "config_blob_limit_size_kb": "config_blob_size_max_kb", "config_blob_limit_upload": "config_blob_upload_max", "config_export_limit": "config_export_rows_max", "config_batch_item_limit": "config_batch_items_max", "config_query_runner_read_limit": "config_query_runner_rows_max", "config_sql_read_limit_default": "config_sql_read_rows_default", "config_sql_read_limit_max": "config_sql_read_rows_max", "config_sql_read_relation_fetch_limit_max": "config_sql_read_relation_rows_max", "config_cache_row_limit_config": "config_cache_rows_max_config", "config_cache_row_limit_users_role": "config_cache_rows_max_users_role", "config_cache_row_limit_users_deactivated": "config_cache_rows_max_users_deactivated", "config_cache_row_limit_users_deleted": "config_cache_rows_max_users_deleted", "config_ai_model_claude": "config_ai_model_anthropic"}.items()},
}    # a setting Atom no longer reads -> what replaced it: startup names it instead of ignoring it
SETTINGS_REMOVED_PREFIX = {"config_buffer_limit_": "was removed: use control.table.buffer_limit in config_postgres_schema_<name>", "config_retention_day_table_": "was removed: use control.table.retention_day in config_postgres_schema_<name>"}

def func_config_removed_check(*, values: dict) -> None:
    """Stop startup on a setting Atom no longer reads (SETTINGS_REMOVED, SETTINGS_REMOVED_PREFIX), naming what replaced it, so a project's old value is never ignored silently."""
    found = [key for key in values if key in SETTINGS_REMOVED or key.startswith(tuple(SETTINGS_REMOVED_PREFIX))]
    if not found: return
    key = sorted(found)[0]
    message = SETTINGS_REMOVED.get(key) or next(text for prefix, text in SETTINGS_REMOVED_PREFIX.items() if key.startswith(prefix))
    raise ValueError(f"{key} {message}" + (f" (and {len(found) - 1} more: {', '.join(sorted(found)[1:4])}{', ...' if len(found) > 4 else ''})" if len(found) > 1 else "") + "; delete or rename it in config_extend.py and .env")

def func_config_runtime_check(*, app_state: State) -> None:
    """Validate query limits, buffer bounds, and background-task intervals."""
    values = {key: func_config_int_check(value=getattr(app_state, key, None), key=key) for key in ("config_query_runner_rows_max", "config_export_rows_max", "config_sql_read_rows_default", "config_sql_read_rows_max", "config_sql_read_relation_rows_max", "config_postgres_buffer_flush_auto_sec", "config_uvicorn_workers", "config_request_body_max_kb", "config_request_form_max_kb", "config_api_cache_inmemory_max_kb")}
    if values["config_sql_read_rows_default"] > values["config_sql_read_rows_max"]: raise Exception("config_sql_read_rows_default must not exceed config_sql_read_rows_max")
    values = func_app_state_values(app_state=app_state)
    func_config_removed_check(values=values)
    login_roles = values.get("config_login_allowed_roles")
    if "config_login_allowed_roles" in values and not (isinstance(login_roles, (list, tuple)) and (list(login_roles) == ["*"] or login_roles and all(isinstance(role, int) and not isinstance(role, bool) for role in login_roles))): raise ValueError('config_login_allowed_roles must be ["*"] (every role) or a list of roles, e.g. [1, 2]')
    role_label = values.get("config_users_role_label")
    if "config_users_role_label" in values and (not isinstance(role_label, dict) or not all(isinstance(code, int) and not isinstance(code, bool) and isinstance(label, str) for code, label in role_label.items())): raise ValueError("config_users_role_label must be {role: \"label\"}, e.g. {1: \"Admin\", 2: \"User\"}")
    for key in ("config_is_root_user", "config_is_users_password_log", "config_is_users_delete_log", "config_is_totp_clear"):
        if key in values and not isinstance(values[key], bool): raise ValueError(f"{key} must be True or False")
    if "config_password_hash_profile" in values and values["config_password_hash_profile"] not in PASSWORD_HASH_PROFILE: raise ValueError(f"config_password_hash_profile must be one of {', '.join(PASSWORD_HASH_PROFILE)}")
    users_columns = {col.get("name"): col for col in ((((values.get("config_postgres_schema_master") or {}).get("table") or {}).get("users") or {}).get("column") or []) if isinstance(col, dict)}
    for key in ("config_users_token_column", "config_users_private_read_column", "config_users_update_alone_column"):
        listed = values.get(key)
        if key in values and (not isinstance(listed, (list, tuple)) or not all(isinstance(column, str) for column in listed) or len(set(listed)) != len(listed)): raise ValueError(f"{key} must be a list of users column names, each once")
        if users_columns and (wrong := [column for column in listed or [] if column not in users_columns]): raise ValueError(f"{key}: {', '.join(wrong)} is not a column of users in config_postgres_schema_master")
    for column in values.get("config_users_private_read_column") or []:
        if column == "password" or "private" in ((users_columns.get(column) or {}).get("read_blocked") or []): raise ValueError(f"config_users_private_read_column: users.{column} is read_blocked for private, so /private/user-read can never show it")
    for key in ("config_cache_rows_max_config", "config_cache_rows_max_users_role", "config_cache_rows_max_users_deactivated", "config_cache_rows_max_users_deleted"):
        if values.get(key) is not None: func_config_int_check(value=values[key], key=key, min_value=0, is_strict=True)
    if (retention := getattr(app_state, "config_retention_day_user_soft_deleted", None)) is not None: func_config_int_check(value=retention, key="config_retention_day_user_soft_deleted", max_value=36500, is_strict=True)
    otp_retention = (func_postgres_control_flat(control=(values.get("config_postgres_schema_master") or {}).get("control")).get("retention_day") or {}).get("otp")
    if otp_retention and otp_retention * 86400 <= getattr(app_state, "config_otp_expire_sec", 0): raise ValueError("control.table.retention_day.otp must exceed the OTP expiry window (config_otp_expire_sec)")
    func_config_int_check(value=getattr(app_state, "config_uvicorn_timeout_keep_alive_sec", 250), key="config_uvicorn_timeout_keep_alive_sec", is_strict=True)
    query_timeout = getattr(app_state, "config_postgres_query_timeout_sec", 0)
    if isinstance(query_timeout, bool) or not isinstance(query_timeout, (int, float)) or query_timeout < 0: raise Exception("config_postgres_query_timeout_sec must be a number, 0 or more (0 means no limit)")
    func_config_int_check(value=getattr(app_state, "config_token_cache_max", 0), key="config_token_cache_max", min_value=0, is_strict=True)    # 0 turns the token cache off
    if unknown := [name for name in getattr(app_state, "config_ai_services", None) or [] if name not in AI_CLIENT]: raise ValueError(f"config_ai_services: unknown {', '.join(map(str, unknown))}, allowed: {', '.join(AI_CLIENT)}" + (" (claude was renamed to anthropic in Atom 34.0.0)" if "claude" in unknown else ""))
    if (buffer_rows_max := getattr(app_state, "config_buffer_rows_max", None)) is not None: func_config_int_check(value=buffer_rows_max, key="config_buffer_rows_max", min_value=1000, is_strict=True)
    for key, default in (("config_otp_send_per_hour_max", 5), ("config_background_task_max", 100)): func_config_int_check(value=getattr(app_state, key, default), key=key)
    sns_template = getattr(app_state, "config_sns_otp_template", None)
    if sns_template is not None and not (isinstance(sns_template, dict) and set(sns_template) == {"message", "template_id", "entity_id", "sender_id"} and all(isinstance(value, str) and value for value in sns_template.values()) and "{otp}" in sns_template["message"]): raise ValueError('config_sns_otp_template must be None or {"message": "... {otp} ...", "template_id": "...", "entity_id": "...", "sender_id": "..."}, its message holding {otp}')
    secret = getattr(app_state, "config_token_secret_key", None)
    if getattr(app_state, "config_is_prod", True) is not False and secret not in (None, "") and len(str(secret).encode()) < 32:
        raise Exception("config_token_secret_key must be at least 32 bytes in production (a short key lets tokens be forged); generate one with: python3 -c \"import secrets; print(secrets.token_urlsafe(48))\"")

USER_CHECK_MODES = ("redis", "realtime", "inmemory", "token")    # how a route reads the user's role, deactivated and deleted columns
API_CACHE_MODES = ("redis", "inmemory")
API_KEYS = ("id", "is_active", "auth", "is_connection_param", "user_check_role", "user_check_permission", "user_check_deactivated", "user_check_deleted", "cache", "rate_limit", "is_log_api", "is_background", "is_disable_cache", "webhook_verify", "ip_allow", "token_verify")

def func_config_api_route_check(*, path: str, cfg: Any, is_websocket: bool, token_columns: list, webhook_schemes: dict) -> dict:
    """Check one config_api entry (all but its id, which func_config_api_check checks across routes): {"redis": the Redis clients it needs (api_response, user_state, ratelimiter), "inmemory": its per-worker parts}."""
    needs = {"redis": set(), "inmemory": []}
    if "is_token" in cfg or "is_api_key" in cfg: raise Exception(f'{path}: is_token and is_api_key were replaced by auth in Atom 17 ("is_token": True -> "auth": ["jwt"], "is_token": False -> "auth": [], "is_api_key": True -> add "api_key" to auth)')
    if unknown := [key for key in cfg if key not in API_KEYS]: raise Exception(f"{path} invalid config key: {unknown[0]}")
    for key in ("is_active", "is_connection_param", "is_log_api", "is_background", "is_disable_cache"):
        if key in cfg and not isinstance(cfg[key], bool): raise Exception(f"invalid {path} {key}: expected bool")
    if is_websocket:    # the HTTP middleware never runs for websockets, so only id and is_active (checked inside the socket) mean anything
        if extra := [key for key in cfg if key not in ("id", "is_active")]: raise Exception(f"config_api {path}: websocket routes accept only id and is_active ({extra[0]} is HTTP-only; check it inside the socket)")
        return needs
    if "auth" not in cfg: raise Exception(f'{path} missing required key: auth ([] public, ["jwt"], ["api_key"] or ["jwt", "api_key"])')
    auth = cfg["auth"]
    if not isinstance(auth, (list, tuple)) or len(set(auth)) != len(auth) or any(a not in ("jwt", "api_key") for a in auth): raise Exception(f'{path} invalid auth: {auth!r}, expected a list of "jwt" and/or "api_key" ([] for public)')
    if not auth and any(cfg.get(key) for key in ("user_check_role", "user_check_permission", "user_check_deactivated", "user_check_deleted")): raise Exception(f"{path}: a role, permission, deactivated or deleted check needs a credential (a non-empty auth)")
    if func_api_route_split(key=path)[1].startswith("/admin/") and not (cfg.get("user_check_permission") or cfg.get("user_check_role")): raise Exception(f"{path}: admin routes need user_check_permission or user_check_role (Atom's use the permission; an admin route never opens to every logged-in user)")
    for key in ("user_check_role", "user_check_deactivated", "user_check_deleted"):    # {"mode": m} (and "roles" for the role check): the only format
        if not (value := cfg.get(key)): continue
        expected = {"mode", "roles"} if key == "user_check_role" else {"mode"}
        if not isinstance(value, dict) or set(value) != expected: raise Exception(f'{path} invalid {key}: expected {{"mode": "token"' + (', "roles": [2]}' if key == "user_check_role" else "}") + " (the list form was removed in Atom 34.0.0)")
        if value["mode"] not in USER_CHECK_MODES: raise Exception(f"{path} invalid {key} mode: {value['mode']}")
        if key == "user_check_role":
            if not isinstance(value["roles"], list) or not value["roles"]: raise Exception(f"{path} invalid user_check_role roles")
            for role in value["roles"]: func_config_int_check(value=role, key=f"{path} user_check_role role")
        if value["mode"] == "redis": needs["redis"].add("user_state")
        if value["mode"] == "inmemory": needs["inmemory"].append(f"{path} {key}")
    if "user_check_permission" in cfg:
        permission = cfg["user_check_permission"]
        if not isinstance(permission, dict) or set(permission) != {"mode"}: raise Exception(f"{path} invalid user_check_permission: expected {{\"mode\": \"token\"}} or {{\"mode\": \"realtime\"}}")
        if permission["mode"] not in ("token", "realtime"): raise Exception(f"{path} invalid user_check_permission mode: {permission['mode']}, allowed: token, realtime")
        if permission["mode"] == "token" and "permissions" not in token_columns: raise Exception(f"{path} user_check_permission: add \"permissions\" to config_users_token_column")
    if "webhook_verify" in cfg:
        verify = cfg["webhook_verify"]
        if not isinstance(verify, dict) or set(verify) != {"scheme", "secret"}: raise Exception(f'{path} invalid webhook_verify: expected {{"scheme": <name in config_webhook_verify_scheme>, "secret": <config_ setting holding the secret>}}')
        if verify["scheme"] not in webhook_schemes: raise Exception(f"{path} webhook_verify: unknown scheme {verify['scheme']!r}; add it to config_webhook_verify_scheme")
        if not isinstance(verify["secret"], str) or not verify["secret"].startswith("config_"): raise Exception(f"{path} webhook_verify: secret must name a config_ setting (the secret itself goes in .env), such as config_webhook_secret_stripe")
        if auth: raise Exception(f"{path} webhook_verify: auth must be [] (the signature is the credential)")
    if "ip_allow" in cfg:
        ip_allow = cfg["ip_allow"]
        if not isinstance(ip_allow, list) or not ip_allow or not all(isinstance(item, str) for item in ip_allow): raise Exception(f'{path} invalid ip_allow: expected a non-empty list of IP addresses or CIDR ranges, such as ["203.0.113.0/24"]')
        for item in ip_allow:
            try: ipaddress.ip_network(item, strict=False)
            except ValueError: raise Exception(f"{path} invalid ip_allow entry: {item!r}") from None
    if "token_verify" in cfg:
        token_verify = cfg["token_verify"]
        if not isinstance(token_verify, dict) or "secret" not in token_verify or set(token_verify) - {"secret", "in", "name"}: raise Exception(f'{path} invalid token_verify: expected {{"secret": <config_ setting holding the token>, "in": "header" or "query", "name": <header or query name>}}')
        if not isinstance(token_verify["secret"], str) or not token_verify["secret"].startswith("config_"): raise Exception(f"{path} token_verify: secret must name a config_ setting (the token itself goes in .env), such as config_webhook_token_devices")
        if token_verify.get("in", "header") not in ("header", "query"): raise Exception(f"{path} token_verify: in must be header or query")
        if "name" in token_verify and not (isinstance(token_verify["name"], str) and re.fullmatch(r"[A-Za-z0-9_-]+", token_verify["name"])): raise Exception(f"{path} token_verify: invalid name {token_verify['name']!r}")
        if token_verify.get("in") == "query" and "token" not in str(token_verify.get("name") or "token").lower(): raise Exception(f"{path} token_verify: a query name must contain 'token', so request logs hide its value")
    for key, keys, bound_key, bound_max, redis_name, shape in (("cache", ("mode", "ttl_sec", "is_per_user"), "ttl_sec", 315360000, "api_response", '"ttl_sec": n, "is_per_user": bool'), ("rate_limit", ("mode", "limit", "window_sec"), "window_sec", 31536000, "ratelimiter", '"limit": n, "window_sec": n')):
        if not (value := cfg.get(key)): continue
        if not isinstance(value, dict): raise Exception(f'{path} invalid {key} format: {{"mode": "inmemory" or "redis", {shape}}}')
        if unknown := sorted(set(value) - set(keys)): raise Exception(f"{path} {key}: unknown key {', '.join(unknown)} ({', '.join(keys)})")
        if value.get("mode") not in API_CACHE_MODES: raise Exception(f"{path} invalid {key} mode: {value.get('mode')}")
        func_config_int_check(value=value.get(bound_key, 0), key=f"{path} {key} {bound_key}", max_value=bound_max)
        if key == "cache" and not isinstance(value.get("is_per_user", False), bool): raise Exception(f"invalid {path} cache is_per_user: expected bool")
        if key == "rate_limit": func_config_int_check(value=value.get("limit", 0), key=f"{path} rate_limit limit")
        if value["mode"] == "redis": needs["redis"].add(redis_name)
        if value["mode"] == "inmemory": needs["inmemory"].append(f"{path} {key}")
    return needs

def func_config_api_check(*, app: FastAPI) -> None:
    """Validate config_api against the app's routes: keys "METHOD /path" (a plain "/path" names the key to use), every route and method listed once with a unique id (a project's from 200), each entry valid (func_config_api_route_check), and the Redis clients and worker count its modes need."""
    config_api = getattr(app.state, "config_api", {})
    schemes = getattr(app.state, "config_webhook_verify_scheme", None) or {}
    if not isinstance(schemes, dict): raise Exception("config_webhook_verify_scheme must be a dict of scheme name to scheme")
    for name, scheme in schemes.items(): func_webhook_verify_scheme_check(name=name, scheme=scheme)
    if not isinstance(config_api, dict): raise Exception("config_api must be dict")
    routes = [route for route in func_app_route_list(app=app) if hasattr(route, "path")]
    # one config_api entry per route and method, keyed "METHOD /path": a websocket's method is WS, a mount's (static files) GET; HEAD never has its own (it gets GET's)
    methods_by_path = {}
    for route in routes: methods_by_path.setdefault(route.path, set()).update({"WS"} if isinstance(route, WebSocketRoute) else set(route.methods) - {"HEAD"} if getattr(route, "methods", None) else {"GET"})
    route_keys = {f"{method} {path}" for path, methods in methods_by_path.items() for method in methods}
    if plain := [key for key in config_api if isinstance(key, str) and key.startswith("/")]: raise Exception(", ".join(f'"{key}" must be ' + " and ".join(f'"{method} {key}"' for method in sorted(methods_by_path.get(key) or {"METHOD"})) for key in plain) + ' since Atom 35.0.0 (config_api keys are "METHOD /path"); run venv/bin/python -m script.config_api_method')
    project_paths = {route.path for route in routes if getattr(getattr(route, "endpoint", None), "__module__", "").startswith("router_extend")}    # ids under 200 belong to Atom, so a new Atom route never takes a project's id
    token_columns = func_postgres_users_access(config_users_token_column=getattr(app.state, "config_users_token_column", None))["token"]
    for key in ("config_api_global_user_check_deleted", "config_api_global_user_check_deactivated"):
        value = getattr(app.state, key, None)
        if value is not None and value not in USER_CHECK_MODES: raise Exception(f"invalid {key}: {value!r}, allowed: {', '.join(USER_CHECK_MODES)} or None")
        if value == "token" and (column := key.removeprefix("config_api_global_user_check_") + "_at") not in token_columns: raise Exception(f"{key} is token: add \"{column}\" to config_users_token_column")
    api_ids, redis_needed, inmemory_list = set(), set(), []
    for key, cfg in config_api.items():
        method, path = func_api_route_split(key=key) if isinstance(key, str) else (None, key)
        if method is None: raise Exception(f'invalid config_api key: {key!r}, expected "METHOD /path" with METHOD one of {", ".join(API_METHODS)}')
        if key not in route_keys: raise Exception(f"unused configuration in config_api: {key} (route not found{f'; {path} answers ' + ', '.join(sorted(methods_by_path[path])) if path in methods_by_path else ''})")
        if not isinstance(cfg, dict): raise Exception(f"{key} config must be dict")
        if "id" not in cfg: raise Exception(f"{key} missing required key: id")
        api_id = func_config_int_check(value=cfg["id"], key=f"{key} id")
        if api_id in api_ids: raise Exception(f"duplicate api id: {api_id}")
        if path in project_paths and api_id < 200: raise Exception(f"{key} id {api_id}: project routes use ids from 200 (below 200 is Atom's)")
        api_ids.add(api_id)
        needs = func_config_api_route_check(path=key, cfg=cfg, is_websocket=method == "WS", token_columns=token_columns, webhook_schemes=schemes)
        redis_needed |= needs["redis"]
        inmemory_list += needs["inmemory"]
    if missing := sorted(route_keys - set(config_api)): raise Exception(f"CRITICAL: Route '{missing[0]}' is missing from config_api. All routes must be explicitly configured, one entry per method.")
    redis_url_dict = getattr(app.state, "config_redis_url_dict", None) or {}
    for name in sorted(redis_needed):    # api_response (cache), ratelimiter, user_state
        url = redis_url_dict.get(name)
        if not url: raise Exception(f"config_api uses redis {name} but config_redis_url_{name} is missing")
        if not isinstance(url, str) or not url.strip().lower().startswith(("redis://", "rediss://", "unix://")): raise Exception(f"config_redis_url_{name} must be a valid Redis URL")
    workers = int(getattr(app.state, "config_uvicorn_workers", 1) or 1)
    if workers > 1 and (socket := config_api.get("WS /my/message-socket")) is not None and socket.get("is_active", True): raise Exception(f"config_uvicorn_workers={workers}: /my/message-socket delivers only to sockets in the same worker; keep it inactive or run 1 worker")
    if workers > 1 and inmemory_list: raise Exception(f"config_uvicorn_workers={workers} needs state shared across workers; inmemory is per worker. Switch these to redis (user checks may also use realtime or token): {', '.join(inmemory_list)}")

async def func_config_postgres_connections_check(*, app_state: State, client_postgres_dict: dict) -> None:
    """Warn when every worker's pools to one Postgres server together could exceed that server's max_connections (pools on other servers don't count against it)."""
    workers = int(getattr(app_state, "config_uvicorn_workers", 1) or 1)
    servers = {}    # server -> {"limit", "reserved", "pools": {name: max size}}
    for name, pool in client_postgres_dict.items():
        if pool is None: continue
        try:
            async with pool.acquire(timeout=5) as conn:
                row = await conn.fetchrow("SELECT current_setting('max_connections')::int AS max_connections, current_setting('superuser_reserved_connections')::int AS reserved, coalesce(host(inet_server_addr()) || ':' || inet_server_port(), 'a local socket') AS server", timeout=5)
        except Exception as e:
            print(f"⚠️ postgres {name}: connection limit check skipped: {e}")
            continue
        server = servers.setdefault(row["server"], {"limit": row["max_connections"], "reserved": row["reserved"], "pools": {}})
        server["pools"][name] = pool.get_max_size()    # each pool's own size (config_postgres_pool_max_size_<name> or the shared one)
    for server in servers.values():
        pools_max = sum(server["pools"].values())
        needed = workers * pools_max
        if needed > server["limit"] - server["reserved"]:
            print(f"⚠️ postgres {', '.join(server['pools'])}: {workers} workers x {pools_max} connections across {len(server['pools'])} pools on one server = up to {needed}, above max_connections {server['limit']} minus {server['reserved']} reserved; lower config_postgres_pool_max_size (or config_postgres_pool_max_size_<name>) or config_uvicorn_workers")

def func_config_extend_alias_check(*, config_module, config_extend_module) -> None:
    """Stop startup when config_extend.py names an imported base value config_*: every config_* name is read as a setting, so aliases must not start with config_."""
    if config_module is None or config_extend_module is None: return
    base = {id(value): key for key, value in vars(config_module).items() if key.startswith("config_") and isinstance(value, (dict, list, set, tuple))}
    for key, value in vars(config_extend_module).items():
        if key.startswith("config_") and key not in vars(config_module) and id(value) in base:
            raise Exception(f"config_extend.py: {key} is an alias of {base[id(value)]}; name it base_{base[id(value)]} (names starting with config_ are read as settings)")

def func_config_extend_atom_check(*, config_module, config_extend_module) -> None:
    """Stop startup when config_extend.py defines config_api, config_postgres_schema_master or config_users_role_label without Atom's entries.

    config_api: Atom's routes. config_postgres_schema_master: Atom's parts (table, sql, control) and, inside each, Atom's
    tables, SQL entries, switches and control.global.extension names; one of Atom's tables may live in another database's config_postgres_schema_<name> instead (log_api in the database for logs). config_users_role_label: Atom's role codes. Values and labels may change and anything may be added.
    What counts as Atom's is read from config.py on every start, so new entries there are covered without changing this check.
    """
    if config_module is None or config_extend_module is None: return
    def missing(atom, extended, path):    # Atom's entries absent from extended: dict keys, or list items
        if isinstance(atom, dict): return [f"{path}{key}" for key in atom if not isinstance(extended, dict) or key not in extended]
        if isinstance(atom, list): return [f"{path}{item}" for item in atom if not isinstance(extended, (list, tuple)) or item not in extended]
        return []
    fixes = {"config_api": "{**base_config_api, ...}", "config_postgres_schema_master": "{**base_config_postgres_schema_master, \"table\": {**base_config_postgres_schema_master[\"table\"], ...}}", "config_users_role_label": "{**base_config_users_role_label, 2: \"User\"}"}
    for name, fix in fixes.items():
        if name not in vars(config_extend_module): continue
        atom, extended = getattr(config_module, name), getattr(config_extend_module, name)
        if name == "config_postgres_schema_master":    # two levels: each part, then each entry inside it; a table may be in another database's schema
            elsewhere = {table for key, schema in vars(config_extend_module).items() if key.startswith("config_postgres_schema_") and key != name and isinstance(schema, dict) for table in schema.get("table") or {}}
            dropped = missing(atom, extended, "")
            dropped += [item for part, value in atom.items() if isinstance(extended, dict) and part in extended for item in missing(value, extended[part], f"{part}.") if not (part == "table" and item.removeprefix("table.") in elsewhere)]
            if isinstance(extended, dict) and isinstance(extended.get("control"), dict):    # extensions and the non-admin access lists keep Atom's (a project adds its own with [*base_config_postgres_schema_master["control"]["tier"]["my"]["read"], ...]), except a table moved to another database
                for part in ("global", "table", "row", "tier"):    # each part keeps Atom's keys (switches, numbers, guards, tiers), one level down; each tier keeps its actions
                    if isinstance(extended["control"].get(part), dict): dropped += missing((atom.get("control") or {}).get(part), extended["control"][part], f"control.{part}.")
                for tier, actions in (((atom.get("control") or {}).get("tier")) or {}).items():
                    if isinstance((extended["control"].get("tier") or {}).get(tier), dict): dropped += missing(actions, extended["control"]["tier"][tier], f"control.tier.{tier}.")
                atom_flat, extended_flat = func_postgres_control_flat(control=atom.get("control")), func_postgres_control_flat(control=extended["control"])
                for key in ["extension", *sorted(key for key, (group, _) in CONTROL_ACCESS.items() if group != "admin")]:    # admin lists are the project's to narrow (Atom's are ["*"])
                    if key in extended_flat: dropped += [item for item in missing(atom_flat.get(key), extended_flat[key], f"{func_postgres_control_path(key=key)}.") if item.removeprefix(f"{func_postgres_control_path(key=key)}.") not in elsewhere]
            label = "entries"
        elif name == "config_users_role_label":
            dropped, label = missing(atom, extended, ""), "codes"
        else:
            dropped, label = missing(atom, extended, ""), "routes"
        if dropped: raise Exception(f"config_extend.py: {name} drops {len(dropped)} of Atom's {label} ({', '.join(str(item) for item in dropped[:5])}{', ...' if len(dropped) > 5 else ''}); fix: {fix}")

def func_config_check(*, app: FastAPI) -> None:
    """Validate database, runtime, and API configuration before client initialization."""
    func_config_postgres_schema_check(app_state=app.state)    # every database's schema: caught here, in script.check and CI, before any database
    func_config_extend_alias_check(config_module=sys.modules.get("config"), config_extend_module=sys.modules.get("config_extend"))
    func_config_extend_atom_check(config_module=sys.modules.get("config"), config_extend_module=sys.modules.get("config_extend"))
    func_config_database_check(app_state=app.state)
    func_config_runtime_check(app_state=app.state)
    func_schedule_read(values=func_app_state_values(app_state=app.state))    # a bad config_schedule_* value or a missing script stops startup
    func_config_api_check(app=app)
