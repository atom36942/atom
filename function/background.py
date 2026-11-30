# import
import asyncio
import time
from typing import Any
from starlette.datastructures import State
from .app import func_app_state_values
from .memory import func_memory_history_periodic_task
from .postgres_crud import func_postgres_buffer_flush_all
from .postgres_crud import func_postgres_buffer_flush_interval
from .runtime import func_runtime_error_record
from .schedule import func_schedule_periodic_task
from .schedule import func_schedule_read
from .schedule import func_schedule_timezone
from .webhook import func_webhook_deliver_periodic_task

# function
def func_background_run(*, app_state: State, coroutine: Any, key: str = "background_task") -> None:
    """Run a coroutine without blocking the response; tracked so shutdown waits for it, failures counted under key (background_task, or the caller's own such as mark_read)."""
    async def run():
        try: await coroutine
        except asyncio.CancelledError: raise
        except Exception as e: func_runtime_error_record(runtime_error_count=app_state.runtime_error_count, key=key, error=e)
    task = asyncio.create_task(run())
    app_state.runtime_background_tasks.add(task)
    task.add_done_callback(app_state.runtime_background_tasks.discard)

async def func_background_buffer_flush_periodic_task(*, app_state: State) -> None:
    """Flush buffered rows in a background loop, each database every func_postgres_buffer_flush_interval seconds (config_postgres_buffer_flush_auto_sec_<name>, else config_postgres_buffer_flush_auto_sec)."""
    names = set(app_state.client_postgres_dict)
    tick = min(func_postgres_buffer_flush_interval(app_state=app_state, connection=name) for name in names | {"master"})
    flushed_at = {name: time.monotonic() for name in names}
    while True:
        try:
            await asyncio.sleep(tick)
            now = time.monotonic()
            due = {name for name in names if now - flushed_at[name] >= func_postgres_buffer_flush_interval(app_state=app_state, connection=name) - tick / 2}    # half a tick early, so sleep's drift never skips a round
            if due: await func_postgres_buffer_flush_all(app_state=app_state, connections=due)
            for name in due: flushed_at[name] = now
        except asyncio.CancelledError: break
        except Exception as e: func_runtime_error_record(runtime_error_count=app_state.runtime_error_count, key="buffer_flush", error=e)

async def func_background_cache_cleanup_periodic_task(*, cache_api_response: dict, cache_ratelimiter: dict, runtime_error_count: dict, cache_token: dict = None, cache_api_response_bytes: dict = None, interval_sec: int = 300) -> None:
    """Periodically purges expired items from the in-memory response cache, ratelimiter, and token cache in a background task loop."""
    while True:
        try:
            await asyncio.sleep(interval_sec)
            now = time.time()
            expired_api_keys = [k for k, v in cache_api_response.items() if isinstance(v, dict) and v.get("expire_at", 0) <= now]
            for k in expired_api_keys:
                if (item := cache_api_response.pop(k, None)) and cache_api_response_bytes is not None: cache_api_response_bytes["total"] -= len(item["data"])
            expired_rl_keys = [k for k, v in cache_ratelimiter.items() if isinstance(v, dict) and v.get("expire_at", 0) <= now]
            for k in expired_rl_keys: cache_ratelimiter.pop(k, None)
            for k in [k for k, (_, expires_at) in (cache_token or {}).items() if expires_at <= now]: cache_token.pop(k, None)
        except asyncio.CancelledError: break
        except Exception as e: func_runtime_error_record(runtime_error_count=runtime_error_count, key="cleanup", error=e)

async def func_background_tasks_cancel(*, task_list: list, timeout_sec: int = 5) -> None:
    """Cancel asynchronous tasks and wait up to the configured timeout for them to finish."""
    task_list = [task for task in task_list if task]
    for task in task_list: task.cancel()
    if task_list: await asyncio.wait(task_list, timeout=timeout_sec)

RUNTIME_TASKS = ("runtime_task_postgres_buffer_flush", "runtime_task_inmemory_cache_cleanup", "runtime_task_schedule", "runtime_task_webhook", "runtime_task_memory_history")    # the periodic tasks func_background_tasks_start may start and func_background_tasks_stop cancels

def func_background_tasks_start(*, app_state: State) -> None:
    """Start the periodic system tasks that func_background_tasks_stop cancels; call after clients and caches are on app_state."""
    app_state.runtime_lock_postgres_buffer_flush = asyncio.Lock()
    postgres_master = app_state.client_postgres_dict.get("master")
    if not app_state.config_is_read_only:
        app_state.runtime_task_postgres_buffer_flush = asyncio.create_task(func_background_buffer_flush_periodic_task(app_state=app_state))
        schedules = func_schedule_read(values=func_app_state_values(app_state=app_state))
        if postgres_master is not None and schedules:
            app_state.runtime_task_schedule = asyncio.create_task(func_schedule_periodic_task(client_postgres=postgres_master, schedules=schedules, timezone=func_schedule_timezone(name=app_state.config_schedule_timezone), runtime_error_count=app_state.runtime_error_count))
        if postgres_master is not None and app_state.config_is_webhook_active:
            app_state.runtime_task_webhook = asyncio.create_task(func_webhook_deliver_periodic_task(client_postgres=postgres_master, runtime_error_count=app_state.runtime_error_count))
    app_state.runtime_task_memory_history = asyncio.create_task(func_memory_history_periodic_task(app_state=app_state))
    app_state.runtime_task_inmemory_cache_cleanup = asyncio.create_task(func_background_cache_cleanup_periodic_task(cache_api_response=app_state.cache_api_response, cache_api_response_bytes=app_state.cache_api_response_bytes, cache_ratelimiter=app_state.cache_ratelimiter, cache_token=app_state.cache_token, runtime_error_count=app_state.runtime_error_count))

async def func_background_tasks_stop(*, app_state: State, timeout_sec: int = 5) -> None:
    """Cancel all runtime background tasks and periodic system tasks on app_state."""
    runtime_tasks = [*getattr(app_state, "runtime_background_tasks", set()), *getattr(app_state, "runtime_request_background_tasks", set())]
    periodic_tasks = [getattr(app_state, name, None) for name in RUNTIME_TASKS]
    await func_background_tasks_cancel(task_list=runtime_tasks + periodic_tasks, timeout_sec=timeout_sec)
