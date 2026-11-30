# import
import time
from collections import OrderedDict
import jwt
import orjson
from starlette.datastructures import State
from .api import func_api_error

# function
def func_token_secret_key_check(*, config_token_secret_key: str) -> None:
    """Reject missing JWT configuration before authentication side effects."""
    if config_token_secret_key in (None, ""): raise func_api_error(message="token secret key missing", status_code=500)

def func_token_encode(*, user: dict, config_token_secret_key: str, config_access_token_expire_sec: int, config_refresh_token_expire_sec: int, token_column: list) -> dict:
    """Generate access and refresh JWT tokens for a user object."""
    if user is None: return None
    func_token_secret_key_check(config_token_secret_key=config_token_secret_key)
    token_secret_key = str(config_token_secret_key)
    payload_dict = {k: user.get(k) for k in token_column} if token_column else dict(user) if isinstance(user, dict) else user
    serialized_payload = orjson.dumps(payload_dict, default=str).decode("utf-8")
    now_ts = int(time.time())
    access_token_expires_at = now_ts + config_access_token_expire_sec
    refresh_token_expires_at = now_ts + config_refresh_token_expire_sec
    access_token = jwt.encode({"exp": access_token_expires_at, "iat": now_ts, "data": serialized_payload, "type": "access"}, token_secret_key, algorithm="HS256")
    refresh_token = jwt.encode({"exp": refresh_token_expires_at, "iat": now_ts, "data": serialized_payload, "type": "refresh"}, token_secret_key, algorithm="HS256")
    return {"access_token": access_token, "refresh_token": refresh_token, "access_token_expires_at": access_token_expires_at, "refresh_token_expires_at": refresh_token_expires_at}

async def func_token_issue(*, app_state: State, user: dict) -> dict:
    """Access and refresh tokens for user with the app's token settings (func_token_encode): every place that hands out tokens (signup, login, refresh, login-totp) calls this one."""
    return func_token_encode(user=user, config_token_secret_key=app_state.config_token_secret_key, config_access_token_expire_sec=app_state.config_access_token_expire_sec, config_refresh_token_expire_sec=app_state.config_refresh_token_expire_sec, token_column=app_state.cache_users_access["token"])

def func_token_cache_get(*, cache_token: OrderedDict, key: str) -> dict | None:
    """A cached decoded user (JWT or API key) still before its expiry, as a copy (its lists and dicts copied, so a route that edits request.state.user leaves the cache alone), moved to the newest end (least recently used is dropped first); an expired entry is dropped; None on a miss."""
    entry = cache_token.get(key)
    if entry and entry[1] > time.time():
        cache_token.move_to_end(key)
        return {k: v.copy() if isinstance(v, (list, dict)) else v for k, v in entry[0].items()}
    cache_token.pop(key, None)
    return None

def func_token_cache_set(*, cache_token: OrderedDict, key: str, user: dict, expires_at: float, config_token_cache_max: int) -> dict:
    """Cache a decoded user until expires_at, dropping the least recently used entries past config_token_cache_max; returns a copy for the request."""
    while len(cache_token) >= config_token_cache_max: cache_token.popitem(last=False)
    cache_token[key] = (user, expires_at)
    return {k: v.copy() if isinstance(v, (list, dict)) else v for k, v in user.items()}

def func_token_decode(*, headers: dict, config_token_secret_key: str, cache_token: OrderedDict | None = None, config_token_cache_max: int = 0) -> dict:
    """Decode a Bearer JWT if present (an atk_ API key is left to func_api_key_decode); return decoded user dict or empty dict. With a cache, a verified token is reused until its own exp (the key is the full signed token, so an edited token misses and is verified again)."""
    auth_header = headers.get("Authorization")
    token = auth_header.split("Bearer ", 1)[1] if auth_header and auth_header.startswith("Bearer ") else None
    if not token or token.startswith("atk_"): return {}    # an API key (func_api_key_decode)
    is_cache = cache_token is not None and config_token_cache_max > 0
    if is_cache and (cached := func_token_cache_get(cache_token=cache_token, key=token)) is not None: return cached
    func_token_secret_key_check(config_token_secret_key=config_token_secret_key)
    decoded_payload = jwt.decode(token, str(config_token_secret_key), algorithms="HS256")
    user = orjson.loads(decoded_payload["data"])
    if isinstance(user, dict): user["_token_type"], user["_issued_at"] = decoded_payload.get("type"), decoded_payload.get("iat")
    if is_cache and isinstance(user, dict) and isinstance(decoded_payload.get("exp"), (int, float)): return func_token_cache_set(cache_token=cache_token, key=token, user=user, expires_at=decoded_payload["exp"], config_token_cache_max=config_token_cache_max)
    return user
