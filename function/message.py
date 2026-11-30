# import
import asyncio
from typing import Any
import time
from collections import deque
import jwt
import orjson
from starlette.datastructures import State
from starlette.websockets import WebSocket
from starlette.websockets import WebSocketDisconnect
from .client import func_client_check
from .middleware import func_middleware_user_row_reader
from .middleware import func_middleware_user_status_check
from .postgres_page import func_postgres_page_after_next
from .postgres_page import func_postgres_page_keys
from .postgres_page import func_postgres_page_limit_check
from .postgres_page import func_postgres_page_tail
from .token import func_token_secret_key_check

# function
MESSAGE_INBOX_WHERE = {"all": "TRUE", "read": "received_by_id=$1 AND read_at IS NOT NULL", "unread": "received_by_id=$1 AND read_at IS NULL"}

async def func_message_inbox_read(*, client_postgres: Any, cache_postgres_schema: dict, user_id: int, mode: str, order: str, limit: int, after: Any, page: Any, read_blocked: list, config_sql_read_rows_max: int, config_page_offset_max: int) -> dict:
    """The user's inbox: the latest message of each conversation they are in (mode all, unread or read: as receiver), one page after the cursor: {"obj_list", "after"}, read_blocked columns left out."""
    func_client_check(client=client_postgres, name="postgres")
    if mode not in MESSAGE_INBOX_WHERE: raise Exception(f"invalid mode: {mode}, allowed: {', '.join(MESSAGE_INBOX_WHERE)}")
    limit = func_postgres_page_limit_check(limit=limit, max_limit=config_sql_read_rows_max)
    keys = func_postgres_page_keys(order=order, columns=cache_postgres_schema.get("message", {}))
    values = [user_id]
    after_sql, tail_sql = func_postgres_page_tail(keys=keys, after=after, page=page, limit=limit, values=values, offset_max=config_page_offset_max)
    sql = f"WITH chat_summary AS (SELECT id, LEAST(created_by_id, received_by_id) AS user_low_id, GREATEST(created_by_id, received_by_id) AS user_high_id FROM message WHERE (created_by_id=$1 OR received_by_id=$1) AND deleted_at IS NULL), latest_messages AS (SELECT MAX(id) AS id FROM chat_summary GROUP BY user_low_id, user_high_id), inbox_data AS (SELECT m.* FROM latest_messages LEFT JOIN message AS m ON latest_messages.id=m.id) SELECT * FROM inbox_data WHERE {MESSAGE_INBOX_WHERE[mode]}{' AND ' + after_sql if after_sql else ''} {tail_sql};"  # noqa: S608 - ORDER BY and the cursor built by func_postgres_page_keys from the message columns, values bound
    rows = await client_postgres.fetch(sql, *values)
    return {"obj_list": [{k: v for k, v in row.items() if k not in read_blocked} for row in rows[:limit]], "after": func_postgres_page_after_next(keys=keys, rows=rows, limit=limit)}

async def func_message_thread_read(*, client_postgres: Any, cache_postgres_schema: dict, user_id: int, other_user_id: int, order: str, limit: int, after: Any, page: Any, read_blocked: list, config_sql_read_rows_max: int, config_page_offset_max: int) -> dict:
    """The messages between the user and other_user_id, one page after the cursor: {"obj_list", "after"}; the other user's messages to them are marked read."""
    func_client_check(client=client_postgres, name="postgres")
    limit = func_postgres_page_limit_check(limit=limit, max_limit=config_sql_read_rows_max)
    keys = func_postgres_page_keys(order=order, columns=cache_postgres_schema.get("message", {}))
    values = [user_id, other_user_id]
    after_sql, tail_sql = func_postgres_page_tail(keys=keys, after=after, page=page, limit=limit, values=values, offset_max=config_page_offset_max)
    sql = f"SELECT * FROM message WHERE ((created_by_id=$1 AND received_by_id=$2) OR (created_by_id=$2 AND received_by_id=$1)) AND deleted_at IS NULL{' AND ' + after_sql if after_sql else ''} {tail_sql};"  # noqa: S608 - ORDER BY and the cursor built by func_postgres_page_keys from the message columns, values bound
    async with client_postgres.acquire() as conn:
        rows = await conn.fetch(sql, *values)
        await conn.execute("UPDATE message SET read_at=now() WHERE created_by_id=$1 AND received_by_id=$2 AND read_at IS NULL AND deleted_at IS NULL;", other_user_id, user_id)
    return {"obj_list": [{k: v for k, v in row.items() if k not in read_blocked} for row in rows[:limit]], "after": func_postgres_page_after_next(keys=keys, rows=rows, limit=limit)}

async def func_message_thread_delete(*, client_postgres: Any, user_id: int, other_user_id: int) -> int:
    """Delete every message between the user and other_user_id, both ways: the number deleted."""
    func_client_check(client=client_postgres, name="postgres")
    return await client_postgres.fetchval("WITH deleted AS (DELETE FROM message WHERE (created_by_id=$1 AND received_by_id=$2) OR (created_by_id=$2 AND received_by_id=$1) RETURNING 1) SELECT COUNT(*) FROM deleted;", user_id, other_user_id)

async def func_message_socket_auth(*, websocket: WebSocket, config_token_secret_key: str, auth_timeout_sec: int) -> tuple:
    """Read the first websocket message {"token": "<access token>"}; return (user, token_expires_at), user the token's users columns, or raise ValueError with the close reason."""
    try: first = orjson.loads(await asyncio.wait_for(websocket.receive_text(), timeout=auth_timeout_sec))
    except TimeoutError: raise ValueError("token not sent") from None
    except orjson.JSONDecodeError: raise ValueError("first message must be {\"token\": \"...\"}") from None
    token = first.get("token") if isinstance(first, dict) else None
    if not isinstance(token, str) or not token: raise ValueError("first message must be {\"token\": \"...\"}")
    func_token_secret_key_check(config_token_secret_key=config_token_secret_key)
    try: payload = jwt.decode(token, str(config_token_secret_key), algorithms="HS256")
    except jwt.ExpiredSignatureError: raise ValueError("token expired") from None
    except jwt.PyJWTError: raise ValueError("invalid token") from None
    if payload.get("type") != "access": raise ValueError("access token required")
    user = orjson.loads(payload.get("data") or "{}")
    if not isinstance(user, dict) or not isinstance(user.get("id"), int): raise ValueError("invalid token")
    return user, payload["exp"]

async def func_message_socket_send(*, sockets: dict, user_ids: tuple, payload: dict) -> None:
    """Push a payload to every open socket of the given users in this worker; a socket that fails is dropped."""
    text = orjson.dumps(payload).decode()
    for user_id in set(user_ids):
        for socket in list(sockets.get(user_id, ())):
            try: await socket.send_text(text)
            except Exception: sockets.get(user_id, set()).discard(socket)

async def func_message_socket(*, app_state: State, websocket: WebSocket, auth_timeout_sec: int = 5, description_length_max: int = 4000, rate_limit_per_minute: int = 60, connection_per_user_max: int = 5) -> None:
    """Live chat over the message table: authenticate with a first {"token"} message, then each {"received_by_id", "description"} is saved and pushed to both users' open sockets.

    Limits: auth_timeout_sec to send the token, description_length_max characters per message, rate_limit_per_minute messages per connection, connection_per_user_max open sockets per user.
    """
    # accept before any close, so browsers receive the code and reason instead of a bare 1006 handshake failure
    await websocket.accept()
    if not app_state.config_api.get(f"WS {websocket.url.path}", {}).get("is_active", True): return await websocket.close(code=1008, reason="endpoint disabled")
    client_postgres = app_state.client_postgres_dict.get("master")
    if not client_postgres: return await websocket.close(code=1011, reason="postgres client not initialized")
    try: user, token_expires_at = await func_message_socket_auth(websocket=websocket, config_token_secret_key=app_state.config_token_secret_key, auth_timeout_sec=auth_timeout_sec)
    except ValueError as e: return await websocket.close(code=1008, reason=str(e))
    # deleted and deactivated users are refused as on HTTP routes: config_api_global_user_check_* modes (token: the token's claims, no query), once at connect, never per message
    user_id, user_row_read = user["id"], func_middleware_user_row_reader(client_postgres=client_postgres, user_dict=user)
    for column, mode, cache_users in (("deleted_at", app_state.config_api_global_user_check_deleted, app_state.cache_users_deleted), ("deactivated_at", app_state.config_api_global_user_check_deactivated, app_state.cache_users_deactivated)):
        try: await func_middleware_user_status_check(user_dict=user, user_check={"mode": mode} if mode else None, column=column, client_postgres=client_postgres, client_redis=app_state.client_redis_dict.get("user_state"), cache_users=cache_users, config_redis_cache_ttl_sec=app_state.config_redis_cache_ttl_sec, user_row_read=user_row_read)
        except Exception as e: return await websocket.close(code=1011 if getattr(e, "status_code", 500) >= 500 else 1008, reason=str(e))
    sockets = app_state.runtime_message_socket
    if len(sockets.get(user_id, ())) >= connection_per_user_max: return await websocket.close(code=1008, reason="too many connections")
    sockets.setdefault(user_id, set()).add(websocket)
    sent_at = deque()
    try:
        await websocket.send_text(orjson.dumps({"type": "connected", "message": {"user_id": user_id}}).decode())
        while True:
            try: text = await asyncio.wait_for(websocket.receive_text(), timeout=max(token_expires_at - time.time(), 0))
            except TimeoutError: return await websocket.close(code=1008, reason="token expired")
            now = time.monotonic()
            while sent_at and now - sent_at[0] > 60: sent_at.popleft()
            try:
                if len(sent_at) >= rate_limit_per_minute: raise ValueError("rate limit exceeded")
                ob = orjson.loads(text) if text else None
                if not isinstance(ob, dict): raise ValueError("message must be {\"received_by_id\": int, \"description\": str}")
                received_by_id, description = ob.get("received_by_id"), ob.get("description")
                if not isinstance(received_by_id, int) or isinstance(received_by_id, bool) or received_by_id == user_id: raise ValueError("received_by_id must be another user's id")
                if not isinstance(description, str) or not description.strip(): raise ValueError("description is required")
                if len(description) > description_length_max: raise ValueError(f"description is longer than {description_length_max} characters")
                async with client_postgres.acquire() as conn:
                    if not await conn.fetchval("SELECT 1 FROM users WHERE id=$1", received_by_id): raise ValueError("received_by_id not found")
                    row = dict(await conn.fetchrow("INSERT INTO message (created_by_id, received_by_id, description) VALUES ($1, $2, $3) RETURNING *", user_id, received_by_id, description))
            except (ValueError, orjson.JSONDecodeError) as e:
                await websocket.send_text(orjson.dumps({"type": "error", "message": str(e) if isinstance(e, ValueError) else "invalid JSON"}).decode())
                continue
            sent_at.append(now)
            await func_message_socket_send(sockets=sockets, user_ids=(user_id, received_by_id), payload={"type": "message", "message": row})
    except WebSocketDisconnect:
        return None
    finally:
        sockets.get(user_id, set()).discard(websocket)
        if not sockets.get(user_id): sockets.pop(user_id, None)
