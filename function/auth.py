# import
import asyncio
import re
import secrets
from typing import Any
import asyncpg
from argon2 import PasswordHasher
from starlette.datastructures import State
from .api import func_api_error
from .client import func_client_check
from .otp import func_otp_verify
from .postgres_query import func_postgres_identifier_check
from .token import func_token_secret_key_check

# function
def func_auth_user_column_sql(*, field: str) -> str:
    """The users column a login looks a user up by, as SQL: lower("email"), so an email matches whatever its case; any other field quoted after the identifier check."""
    func_postgres_identifier_check(name=field)
    return 'lower("email")' if field == "email" else f'"{field}"'

async def func_auth_user_login_rows(*, conn: asyncpg.Connection, field: str, value: Any, role: Any) -> list:
    """The users matching a login field (username, email, mobile or id_ext; email in any case) and role (None: any role), newest first, at most 2 (2 means the role is needed to pick one)."""
    allowed_fields = ("username", "email", "mobile", "id_ext")
    if field not in allowed_fields: raise Exception(f"invalid auth field: {field}")
    column = func_auth_user_column_sql(field=field)
    return [dict(record) for record in await conn.fetch(f'SELECT * FROM users WHERE {column}=$2 AND ($1::smallint IS NULL OR role=$1) ORDER BY id DESC LIMIT 2;', role, str(value).lower() if field == "email" else value)]  # noqa: S608 - column from a fixed allow-list

async def func_auth_user_login_read(*, conn: asyncpg.Connection, field: str, value: Any, role: Any, is_missing_ok: bool = False) -> dict:
    """Fetch a single login user by a unique-ish field with optional role. Raise on ambiguity (role omitted but multiple rows) and on not-found unless is_missing_ok, which returns None."""
    records = await func_auth_user_login_rows(conn=conn, field=field, value=value, role=role)
    if not records:
        if is_missing_ok: return None
        raise Exception(f"{field} not found")
    if role is None and len(records) > 1: raise Exception("role is mandatory")
    return records[0]

AUTH_DUMMY_HASH = {}    # one hash of a random password per hasher, made on first use: what a missing hash is verified against

def func_auth_password_verify(*, client_password_hasher: PasswordHasher, password_hash: str | None, password: str) -> bool:
    """argon2 verify (blocking: run it in a thread); a missing hash (unknown user, account without a password) is verified against a dummy hash of the same cost and fails, so every failure takes as long and response time tells nothing about which accounts exist."""
    dummy = AUTH_DUMMY_HASH.get(client_password_hasher) or AUTH_DUMMY_HASH.setdefault(client_password_hasher, client_password_hasher.hash(secrets.token_urlsafe(16)))
    try: return client_password_hasher.verify(password_hash or dummy, str(password)) and bool(password_hash)
    except Exception: return False

def func_auth_user_active_check(*, user: dict) -> None:
    """Refuse login for a deleted or deactivated user (checked after their credentials, so it reveals nothing to a stranger)."""
    if user.get("deleted_at"): raise func_api_error(message="account deleted", status_code=403)
    if user.get("deactivated_at"): raise func_api_error(message="account deactivated", status_code=403)

AUTH_CLOCK_SKEW_SEC = 5    # how far the database clock (password_changed_at) may run ahead of the app's (a token's iat)

def func_auth_token_issued_check(*, user: dict, issued_at: int | None) -> None:
    """Refuse (401) a token issued before the user's last password change (users.password_changed_at, set by the database whenever the password changes), so a reset ends every session at its next renewal; a token without iat counts as issued before it.
    A token issued up to AUTH_CLOCK_SKEW_SEC before the change still passes: the change is dated by the database's clock, the token by the app's, so a login right after a change is never refused."""
    changed_at = user.get("password_changed_at")
    if changed_at and (not isinstance(issued_at, (int, float)) or issued_at + AUTH_CLOCK_SKEW_SEC < int(changed_at.timestamp())): raise func_api_error(message="password changed since this token was issued: log in again", status_code=401)

def func_auth_signup_role_check(*, role: int, config_signup_allowed_roles: list) -> None:
    """Validate that public signup is enabled and the requested role is permitted."""
    if not config_signup_allowed_roles: raise func_api_error(message="signup disabled", status_code=403)
    if role == 1 or role not in config_signup_allowed_roles: raise func_api_error(message=f"signup not allowed for role {role}", status_code=403)

async def func_auth_signup_password(*, client_postgres: asyncpg.Pool | None, client_password_hasher: PasswordHasher | None, role: int, username: str, password: str, source: int = None, config_signup_allowed_roles: list = None) -> dict:
    """Create a new user with hashed password after enforcing signup and role safety checks."""
    func_client_check(client=client_postgres, name="postgres")
    func_auth_signup_role_check(role=role, config_signup_allowed_roles=config_signup_allowed_roles)
    func_client_check(client=client_password_hasher, name="password hasher")
    hashed_password = await asyncio.to_thread(client_password_hasher.hash, str(password))
    async with client_postgres.acquire() as conn:
        records = await conn.fetch('INSERT INTO users (role, username, password, source) VALUES ($1, $2, $3, $4) RETURNING *;', role, username, hashed_password, source)
        return dict(records[0])

async def func_auth_login_password(*, client_postgres: asyncpg.Pool | None, client_password_hasher: PasswordHasher | None, field: str, value: Any, password: str, role: Any) -> dict:
    """Fetch user by identifier field and verify password hash; unknown users and wrong passwords get the same error in the same time (func_auth_password_verify). The password is checked before 'role is mandatory' (the same login in two roles without a role), so that message needs the right password."""
    func_client_check(client=client_postgres, name="postgres")
    func_client_check(client=client_password_hasher, name="password hasher")
    async with client_postgres.acquire() as conn:
        users = await func_auth_user_login_rows(conn=conn, field=field, value=value, role=role)
    user = None
    for candidate in users or [{}]:
        if await asyncio.to_thread(func_auth_password_verify, client_password_hasher=client_password_hasher, password_hash=candidate.get("password"), password=password):
            user = candidate
            break
    if not user: raise Exception("invalid credentials")
    if role is None and len(users) > 1: raise Exception("role is mandatory")
    func_auth_user_active_check(user=user)
    return user

async def func_auth_user_find_or_create(*, client_postgres: asyncpg.Pool | None, field: str, value: Any, role: int, source: int = None, config_signup_allowed_roles: list = None, extra_cols: dict = None) -> dict:
    """Find existing user or create a new user (for OTP logins) with signup policy enforcement."""
    func_client_check(client=client_postgres, name="postgres")
    if field == "email": value = str(value).strip().lower()
    column = func_auth_user_column_sql(field=field)
    async with client_postgres.acquire() as conn:
        records = await conn.fetch(f'SELECT * FROM users WHERE {column}=$1 AND role=$2 ORDER BY id DESC LIMIT 1;', value, role)  # noqa: S608 - column name pattern-checked
        if records:
            func_auth_user_active_check(user=dict(records[0]))
            return dict(records[0])
        func_auth_signup_role_check(role=role, config_signup_allowed_roles=config_signup_allowed_roles)
        insert_dict = {"role": role, field: value, "source": source}
        if extra_cols:
            for k, v in extra_cols.items():
                if re.match(r"^[a-zA-Z_][a-zA-Z0-9_]*$", str(k)):
                    insert_dict[k] = v
        cols = list(insert_dict.keys())
        placeholders = [f"${i+1}" for i in range(len(cols))]
        sql = f'INSERT INTO users ({", ".join(f"{c}" for c in cols)}) VALUES ({", ".join(placeholders)}) RETURNING *;'  # noqa: S608 - column names pattern-checked
        created = await conn.fetch(sql, *list(insert_dict.values()))
        return dict(created[0])

async def func_auth_login_otp(*, app_state: State, client_postgres: asyncpg.Pool | None, field: str, value: str, otp: int, role: int, source: int = None) -> dict:
    """An OTP login (field email or mobile): the code checked (func_otp_verify), then the user found, or created when signup allows the role (func_auth_user_find_or_create)."""
    await func_otp_verify(client_postgres=client_postgres, otp=otp, email=value if field == "email" else None, mobile=value if field == "mobile" else None, config_otp_expire_sec=app_state.config_otp_expire_sec, config_otp_static=app_state.config_otp_static, config_otp_attempt_max=app_state.config_otp_attempt_max)
    return await func_auth_user_find_or_create(client_postgres=client_postgres, field=field, value=value, role=role, source=source, config_signup_allowed_roles=app_state.config_signup_allowed_roles)

def func_auth_config_check(*, client_postgres: asyncpg.Pool | None, config_token_secret_key: str) -> None:
    """Check authentication prerequisites in order before any side effects."""
    func_client_check(client=client_postgres, name="postgres")
    func_token_secret_key_check(config_token_secret_key=config_token_secret_key)

def func_auth_role_allowed_values(*, roles: list) -> list | None:
    """The allowed values of a role parameter: None (any role) when roles is ["*"], else the list itself."""
    return None if "*" in (roles or []) else roles
