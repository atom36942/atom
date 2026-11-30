# import
from collections import Counter
from typing import Any
import asyncpg
from argon2 import PasswordHasher
from datetime import UTC
from datetime import datetime
from .api import func_api_error
from .auth import func_auth_user_active_check
from .auth import func_auth_user_login_read
from .client import func_client_check
from .otp import func_otp_verify
from .postgres_crud import func_postgres_update
from .postgres_query import func_postgres_serialize
from .postgres_schema import func_postgres_api_name_dict
from .postgres_schema import func_postgres_column_regex_check

# function
async def func_user_create(*, client_postgres: asyncpg.Pool | None, client_password_hasher: PasswordHasher | None, cache_postgres_schema: dict, column_regex: dict, role: int, username: str, password: str, created_by_id: int = None, columns: dict | None = None, columns_blocked: list | None = None) -> int:
    """Create a username + password user in one insert and return its id; columns adds other users columns (a project's own, profile fields).
    A column in columns_blocked (sign-up, login, verification, permission and system columns), id or deactivated_at is refused by name; an unknown column fails in serialization; values get the users column rules (regex, types) and the password is hashed.
    A taken username in that role fails as "username, role already exists"."""
    func_client_check(client=client_postgres, name="postgres")
    func_client_check(client=client_password_hasher, name="password hasher")
    if "users" not in (cache_postgres_schema or {}): raise func_api_error(message="users table not in the schema cache", status_code=500)    # serialization hashes the password only through it
    columns = dict(columns or {})
    if refused := [c for c in columns if c in ("id", "role", "username", "password", "deactivated_at") or c in (columns_blocked or [])]: raise func_api_error(message=f"{', '.join(refused)} cannot be set when creating a user", status_code=400)
    obj = {**columns, "role": role, "username": username.strip(), "password": password, "created_by_id": created_by_id}
    func_postgres_column_regex_check(column_regex=column_regex, obj_list=[obj])
    row = (await func_postgres_serialize(client_password_hasher=client_password_hasher, cache_postgres_schema=cache_postgres_schema, table="users", obj_list=[obj], is_base=True))[0]
    names = list(row)
    sql = f'INSERT INTO users ({", ".join(f'"{n}"' for n in names)}) VALUES ({", ".join(f"${i + 1}" for i in range(len(names)))}) RETURNING id;'  # noqa: S608 - names are users columns checked by serialization, values bound as $n
    return await client_postgres.fetchval(sql, *[row[n] for n in names])

def func_user_root_permissions(*, config_api: dict) -> list:
    """The permission ids the root user (id 1) holds: every /admin/* route's id (each has user_check_permission), sorted."""
    return sorted(cfg["id"] for key, cfg in (config_api or {}).items() if key.partition(" ")[2].startswith("/admin/") and isinstance(cfg, dict) and cfg.get("user_check_permission") and isinstance(cfg.get("id"), int))

async def func_user_root_permissions_sync(*, client_postgres: asyncpg.Pool, config_api: dict) -> bool:
    """At every start: set the root user's permissions to exactly func_user_root_permissions, so a new /admin route reaches root without a manual grant; True when the row changed (root's next login carries the new ids)."""
    permissions = func_user_root_permissions(config_api=config_api)
    result = await client_postgres.execute("UPDATE users SET permissions = $1::smallint[] WHERE id = 1 AND permissions IS DISTINCT FROM $1::smallint[]", permissions)
    return result != "UPDATE 0"

async def func_user_update_check(*, client_postgres: asyncpg.Pool | None, obj: dict, is_admin: bool, actor_id: int | None = None, is_otp_required: bool, update_alone_column: list, write_blocked_all: list, write_blocked_my: list, config_otp_expire_sec: int, config_otp_static: int = None, config_otp_attempt_max: int = 5, config_permission_label: dict | None = None) -> dict:
    """The columns of one user update after its rules: permissions a list of ids of routes with user_check_permission (config_permission_label: {id: path}), or null; write_blocked_all refused for everyone (deletion has its own API), write_blocked_my refused for the user's own update,
    the caller's own role, permissions or deactivation refused (actor_id: another admin must change them), a single-update column (password, email, ...) sent alone, email or mobile never removed by the user, verified with the otp sent to the new value when is_otp_required, email lowercased."""
    obj = dict(obj)
    otp, user_id = obj.pop("otp", None), obj.pop("id", None)
    if not obj: raise Exception("update field required")
    if column := next((c for c in obj if c in (write_blocked_all or [])), None): raise Exception(f"{column} cannot be updated")
    if not is_admin and (column := next((c for c in obj if c in (write_blocked_my or [])), None)): raise Exception(f"{column} can be updated only by an admin")
    if obj.get("totp_enabled_at") is not None: raise Exception("totp_enabled_at can only be cleared (null), which turns the user's 2FA off; the user turns it on with /my/totp-setup")
    if (column := next((c for c in obj if c in (update_alone_column or [])), None)) and len(obj) > 1: raise Exception(f"{column} must be updated alone")
    if obj.get("permissions") is not None:
        permissions = obj["permissions"]
        if not isinstance(permissions, list) or any(isinstance(p, bool) or not isinstance(p, int) for p in permissions): raise Exception("permissions must be a list of route ids")
        if unknown := sorted({p for p in permissions if p not in (config_permission_label or {})}): raise Exception(f"permissions {unknown} are not ids of routes with user_check_permission in config_api")
        obj["permissions"] = sorted(set(permissions))
    if user_id == 1 and (column := next((c for c in obj if c in ("role", "deactivated_at")), None)): raise Exception(f"root user {column} cannot be updated")
    if actor_id is not None and user_id == actor_id and (column := next((c for c in obj if c in ("role", "permissions", "deactivated_at")), None)): raise func_api_error(message=f"you cannot change your own {column}: another admin must", status_code=403)
    if isinstance(obj.get("email"), str): obj["email"] = obj["email"].strip().lower()
    if not is_admin and (column := next((c for c in ("email", "mobile") if c in obj and obj[c] is None), None)): raise Exception(f"{column} cannot be removed")    # a user changes it (verified), never empties it
    if is_otp_required and ("email" in obj or "mobile" in obj):
        if otp is None: raise Exception(f"{'email' if 'email' in obj else 'mobile'} update needs otp")
        await func_otp_verify(client_postgres=client_postgres, otp=otp, email=obj.get("email"), mobile=obj.get("mobile"), config_otp_expire_sec=config_otp_expire_sec, config_otp_static=config_otp_static, config_otp_attempt_max=config_otp_attempt_max)
    return obj

async def func_user_update(*, client_postgres: asyncpg.Pool | None, client_password_hasher: PasswordHasher | None, cache_postgres_schema: dict, column_regex: dict, obj_list: list, updated_by_id: int, is_otp_required: bool, update_alone_column: list, write_blocked_all: list, write_blocked_my: list, config_otp_expire_sec: int, config_otp_static: int = None, config_otp_attempt_max: int = 5, config_permission_label: dict | None = None) -> list:
    """Admin update of one or more users ({id, ...columns} each, ids unique), each checked by func_user_update_check; returns the updated ids.
    Users changing the same columns share one UPDATE, all in one transaction: a missing id (404) or any failed rule writes nothing."""
    func_client_check(client=client_postgres, name="postgres")
    if not isinstance(obj_list, list) or not obj_list: raise Exception("object list required")
    if any(not isinstance(obj, dict) for obj in obj_list): raise Exception("object data invalid")
    if any(obj.get("id") is None or isinstance(obj["id"], bool) for obj in obj_list): raise Exception("missing required field: 'id'")
    try: obj_list = [{**obj, "id": int(obj["id"]), **({"otp": int(obj["otp"])} if obj.get("otp") is not None else {})} for obj in obj_list]
    except (TypeError, ValueError): raise Exception("id and otp must be integers") from None
    ids = [obj["id"] for obj in obj_list]
    if repeated := sorted(i for i, n in Counter(ids).items() if n > 1): raise Exception(f"id repeated: {repeated}")
    groups = {}
    for obj in obj_list:
        values = await func_user_update_check(client_postgres=client_postgres, obj=obj, is_admin=True, actor_id=updated_by_id, is_otp_required=is_otp_required, update_alone_column=update_alone_column, write_blocked_all=write_blocked_all, write_blocked_my=write_blocked_my, config_otp_expire_sec=config_otp_expire_sec, config_otp_static=config_otp_static, config_otp_attempt_max=config_otp_attempt_max, config_permission_label=config_permission_label)
        groups.setdefault(tuple(sorted(values)), []).append({**values, "id": obj["id"], "updated_by_id": updated_by_id})
    updated = []
    async with client_postgres.acquire() as connection, connection.transaction():
        for group in groups.values():
            updated += await func_postgres_update(client_postgres=None, client_postgres_conn=connection, client_password_hasher=client_password_hasher, cache_postgres_schema=cache_postgres_schema, column_regex=column_regex, table="users", obj_list=group, created_by_id=None)
        if missing := sorted(set(ids) - set(updated)): raise func_api_error(message="user not found" if len(ids) == 1 else f"user not found: {missing}", status_code=404)
    return ids

async def func_user_delete(*, client_postgres: asyncpg.Pool | None, user_id: int, config_is_user_delete: bool) -> str:
    """Hard-delete one user, when config_is_user_delete allows it; never the root user."""
    func_client_check(client=client_postgres, name="postgres")
    if not config_is_user_delete: raise func_api_error(message="users hard delete disabled", status_code=403)
    if int(user_id) == 1: raise func_api_error(message="root user cannot be deleted", status_code=403)
    try: result = await client_postgres.execute("DELETE FROM users WHERE id=$1;", user_id)
    except asyncpg.exceptions.RaiseError as error:
        # the database's own guard: users is in control.row.delete_disabled of config_postgres_schema_master
        if "not allowed on users" in str(error): raise func_api_error(message="users hard delete blocked in the database: users is in control.row.delete_disabled of config_postgres_schema_master (soft delete with mode=soft instead)", status_code=403) from None
        raise
    if result == "DELETE 0": raise func_api_error(message="user not found", status_code=404)
    return "user deleted"

async def func_user_soft_delete(*, client_postgres: asyncpg.Pool | None, user_id: int, actor_id: int, mode: str = "soft") -> str:
    """Soft delete (mode soft: deleted_at = now(), deleted_by_id = actor_id) or restore (mode restore: deleted_at = NULL) one user; never the root user. Atom fills both columns, never a request;
    the users delete log (config_is_users_delete_log) records it, and the users-delete worker later cleans the user's rows."""
    func_client_check(client=client_postgres, name="postgres")
    if int(user_id) == 1: raise func_api_error(message="root user cannot be deleted", status_code=403)
    if mode == "soft": result = await client_postgres.execute("UPDATE users SET deleted_at = now(), deleted_by_id = $2, updated_by_id = $2 WHERE id = $1 AND deleted_at IS NULL;", user_id, actor_id)
    elif mode == "restore": result = await client_postgres.execute("UPDATE users SET deleted_at = NULL, deleted_by_id = NULL, updated_by_id = $2 WHERE id = $1 AND deleted_at IS NOT NULL;", user_id, actor_id)
    else: raise ValueError(f"func_user_soft_delete: mode {mode!r}; soft or restore")
    if result == "UPDATE 0": raise func_api_error(message="user not found" + (" or already deleted" if mode == "soft" else " or not deleted"), status_code=404)
    return "user soft deleted" if mode == "soft" else "user restored"

async def func_user_password_set(*, client_postgres: asyncpg.Pool | None, client_password_hasher: PasswordHasher | None, cache_postgres_schema: dict, column_regex: dict, role: int, email: str | None, mobile: str | None, otp: int, password: str, config_otp_expire_sec: int, config_otp_static: int = None, config_otp_attempt_max: int = 5) -> str:
    """Forgot password, and an invited user's first password: the code sent to the email or mobile (/public/otp-send-email or -mobile) proves the person owns it, then the user of that email or mobile and role gets the new password (password rules, hashed, logged in log_users_password).
    The code is checked before the account, so without it nothing tells whether an account exists. Role 1 is refused: the root user's password is config_root_user_password. A deleted or deactivated user is refused as at login."""
    func_client_check(client=client_postgres, name="postgres")
    if role == 1: raise func_api_error(message="password set not allowed for role 1", status_code=403)
    if bool(email) == bool(mobile): raise Exception("provide one of email or mobile")
    func_postgres_column_regex_check(column_regex=column_regex, obj_list=[{"password": password}])
    await func_otp_verify(client_postgres=client_postgres, otp=otp, email=email, mobile=mobile, config_otp_expire_sec=config_otp_expire_sec, config_otp_static=config_otp_static, config_otp_attempt_max=config_otp_attempt_max)
    async with client_postgres.acquire() as conn:
        user = await func_auth_user_login_read(conn=conn, field="email" if email else "mobile", value=(email or mobile).strip(), role=role, is_missing_ok=True)
    if not user: raise func_api_error(message=f"no account with this {'email' if email else 'mobile'} for role {role}", status_code=404)
    func_auth_user_active_check(user=user)
    await func_postgres_update(client_postgres=client_postgres, client_password_hasher=client_password_hasher, cache_postgres_schema=cache_postgres_schema, column_regex=column_regex, table="users", obj_list=[{"id": user["id"], "password": password, "updated_by_id": user["id"]}], created_by_id=None, client_postgres_conn=None)
    return "password set"

async def func_user_api_usage_read(*, client_postgres: Any, user_id: int, days: int, config_api: dict) -> list:
    """The user's calls per route over the last days, from log_api (client_postgres: its database), most used first (at most 1000 routes): [{"api_id", "api" (the route's config_api key, "GET /my/profile"), "count"}]."""
    func_client_check(client=client_postgres, name="log_api postgres")
    records = await client_postgres.fetch("SELECT api_id, count(*) FROM log_api WHERE created_at >= NOW() - ($1 * INTERVAL '1 day') AND created_by_id=$2 GROUP BY api_id ORDER BY count DESC LIMIT 1000;", days, user_id)
    names = func_postgres_api_name_dict(config_api=config_api)    # api_id -> the route's config_api key
    return [{"api_id": r["api_id"], "api": names.get(r["api_id"]), "count": r["count"]} for r in records]

def func_user_last_active_is_due(*, last_active_at: datetime | None, interval_sec: int = 300) -> bool:
    """Whether last_active_at (as just read with the user's row) is old enough for func_user_last_active_update to write: a caller that already has the row skips the update, and its round trip, within interval_sec. A replica's older copy only means one update that writes nothing."""
    if last_active_at is None: return True
    if last_active_at.tzinfo is None: last_active_at = last_active_at.replace(tzinfo=UTC)
    return (datetime.now(UTC) - last_active_at).total_seconds() >= interval_sec

async def func_user_last_active_update(*, client_postgres: asyncpg.Pool | None, user_id: int, interval_sec: int = 300) -> None:
    """Set users.last_active_at to now for one user, at most once per interval_sec: a page open within it writes nothing (no new row version, no triggers), so last_active_at is accurate to 5 minutes. Pass the master pool, since read replicas cannot write."""
    func_client_check(client=client_postgres, name="postgres")
    await client_postgres.execute("UPDATE users SET last_active_at=NOW() WHERE id=$1 AND (last_active_at IS NULL OR last_active_at < NOW() - make_interval(secs => $2))", user_id, interval_sec)

async def func_user_read_single(*, client_postgres: asyncpg.Pool | None, user_id: int) -> dict:
    """Read a single user by ID from PostgreSQL, raises Exception if not found."""
    func_client_check(client=client_postgres, name="postgres")
    async with client_postgres.acquire() as conn:
        record = await conn.fetchrow("SELECT * FROM users WHERE id=$1;", user_id)
    if not record: raise Exception("user not found")
    return dict(record)
