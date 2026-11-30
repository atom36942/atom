# import
import asyncio
import datetime
import os
import re
import socket
import sys
from typing import Any
from zoneinfo import ZoneInfo
from zoneinfo import ZoneInfoNotFoundError
import asyncpg
from .runtime import func_runtime_error_record
from .script import SCHEDULE_LOCK_NAMESPACE
from .script import func_script_type

# function
def func_schedule_parse(*, value: Any, key: str = "schedule") -> dict | None:
    """Read a schedule value: off (also None or False) gives None; every Nh (N divides 24), daily HH:MM, every Nd HH:MM (N 2-30), weekly mon,thu HH:MM and monthly D HH:MM (D 1-28) give a dict; anything else raises, naming the key."""
    if value is None or value is False: return None
    text = value.strip().lower() if isinstance(value, str) else None
    if text == "off": return None
    days = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")
    def clock(hour, minute):
        if int(hour) > 23 or int(minute) > 59: raise ValueError(f"{key}: {value!r} has no such time; use HH:MM from 00:00 to 23:59")
        return int(hour), int(minute)
    if text and (match := re.fullmatch(r"every (\d+)h", text)):
        if int(match.group(1)) not in (1, 2, 3, 4, 6, 8, 12): raise ValueError(f"{key}: {value!r}: hours must be 1, 2, 3, 4, 6, 8 or 12 (they divide the day evenly)")
        return {"kind": "hour", "every": int(match.group(1)), "time": (0, 0)}
    if text and (match := re.fullmatch(r"daily (\d\d):(\d\d)", text)): return {"kind": "day", "every": 1, "time": clock(*match.groups())}
    if text and (match := re.fullmatch(r"every (\d+)d (\d\d):(\d\d)", text)):
        if not 2 <= int(match.group(1)) <= 30: raise ValueError(f"{key}: {value!r}: days must be 2 to 30 (use daily for every day)")
        return {"kind": "day", "every": int(match.group(1)), "time": clock(*match.groups()[1:])}
    if text and (match := re.fullmatch(r"weekly ([a-z,]+) (\d\d):(\d\d)", text)):
        names = match.group(1).split(",")
        if not names or any(name not in days for name in names): raise ValueError(f"{key}: {value!r}: weekdays are {', '.join(days)}, comma separated")
        return {"kind": "week", "weekdays": sorted({days.index(name) for name in names}), "time": clock(*match.groups()[1:])}
    if text and (match := re.fullmatch(r"monthly (\d+) (\d\d):(\d\d)", text)):
        if not 1 <= int(match.group(1)) <= 28: raise ValueError(f"{key}: {value!r}: the day must be 1 to 28 (every month has it)")
        return {"kind": "month", "day": int(match.group(1)), "time": clock(*match.groups()[1:])}
    raise ValueError(f"{key}: {value!r} is not a schedule; use off, every 6h, daily 02:00, every 3d 02:00, weekly sun 02:00 or monthly 1 02:00")

def func_schedule_timezone(*, name: Any) -> datetime.tzinfo:
    """The tzinfo for config_schedule_timezone: UTC, or a zone name such as Asia/Kolkata; an unknown name raises."""
    if name == "UTC": return datetime.UTC
    try: return ZoneInfo(str(name))
    except (ZoneInfoNotFoundError, ValueError): raise ValueError(f"config_schedule_timezone: unknown time zone {name!r}; use UTC or a name such as Asia/Kolkata") from None

def func_schedule_slot(*, schedule: dict, now: datetime.datetime) -> tuple:
    """(start, end) of the slot holding now, in now's time zone: start is the latest scheduled time at or before now, end the next one. every Nd counts days from 1 Jan 2026, so its dates never move."""
    hour, minute = schedule["time"]
    def at(day): return datetime.datetime(day.year, day.month, day.day, hour, minute, tzinfo=now.tzinfo)
    today = now.date()
    if schedule["kind"] == "hour":
        start = at(today) + datetime.timedelta(hours=now.hour // schedule["every"] * schedule["every"])
        return start, start + datetime.timedelta(hours=schedule["every"])
    if schedule["kind"] == "day":
        day = today - datetime.timedelta(days=(today - datetime.date(2026, 1, 1)).days % schedule["every"])
        if at(day) > now: day -= datetime.timedelta(days=schedule["every"])
        return at(day), at(day + datetime.timedelta(days=schedule["every"]))
    if schedule["kind"] == "week":
        start = next(at(day) for back in range(8) if (day := today - datetime.timedelta(days=back)).weekday() in schedule["weekdays"] and at(day) <= now)
        end = next(at(day) for ahead in range(1, 8) if (day := start.date() + datetime.timedelta(days=ahead)).weekday() in schedule["weekdays"])
        return start, end
    month = today.replace(day=schedule["day"])
    if at(month) > now: month = (month.replace(day=1) - datetime.timedelta(days=1)).replace(day=schedule["day"])
    following = (month.replace(day=28) + datetime.timedelta(days=4)).replace(day=schedule["day"])
    return at(month), at(following)

def func_schedule_decide(*, now: datetime.datetime, slot: tuple, is_running: bool, done_count: int, failed_count: int, try_max: int = 2, late_sec: int = 14400) -> str:
    """start, or why not: running (a run holds the lock), done (this slot already succeeded), tries (try_max runs failed in this slot) or late (past the slot's first late_sec, or its whole length when shorter)."""
    if is_running: return "running"
    if done_count: return "done"
    if failed_count >= try_max: return "tries"
    start, end = slot
    if now >= start + min(datetime.timedelta(seconds=late_sec), end - start): return "late"
    return "start"

def func_schedule_read(*, values: dict, root: str = None) -> dict:
    """{script: {"schedule": dict, "module": "script.x" or "script_extend.x"}} for every config_schedule_script_<script> that is not off; raises on a bad value, a bad timezone or interval, a missing script, one in both folders, or one whose header is not '# type: job' (a continuous script runs as its own process)."""
    root = root or os.path.dirname(os.path.dirname(os.path.abspath(__file__)))    # the project folder, wherever the app is started from
    func_schedule_timezone(name=values.get("config_schedule_timezone", "UTC"))
    schedules = {}
    for key in sorted(values):
        if not key.startswith("config_schedule_") or key == "config_schedule_timezone": continue
        if not key.startswith("config_schedule_script_"): raise ValueError(f"{key}: a script's schedule is config_schedule_script_<script>; rename it to config_schedule_script_{key.removeprefix('config_schedule_')} (docs/sync.md)")
        script = key.removeprefix("config_schedule_script_")
        schedule = func_schedule_parse(value=values[key], key=key)
        found = [folder for folder in ("script", "script_extend") if os.path.isfile(os.path.join(root, folder, f"{script}.py"))]
        if len(found) == 2: raise ValueError(f"{key}: {script}.py is in both script/ and script_extend/; rename one")
        if schedule is None: continue
        if not found: raise ValueError(f"{key}: no script named {script} (script/{script}.py or script_extend/{script}.py)")
        kind = func_script_type(path=os.path.join(root, found[0], f"{script}.py"))
        if kind == "continuous": raise ValueError(f"{key}: {script} is '# type: continuous' (runs until stopped): run it as its own process, not on a schedule (docs/schedule.md); set it to off")
        if kind != "job": raise ValueError(f"{key}: {found[0]}/{script}.py needs the header line '# type: job' under its # command lines to be scheduled")
        schedules[script] = {"schedule": schedule, "module": f"{found[0]}.{script}"}
    return schedules

async def func_schedule_check(*, client_postgres: asyncpg.Pool, script: str, schedule: dict, timezone: datetime.tzinfo) -> str:
    """Decide whether a scheduled script starts now (func_schedule_decide); a Running row whose lock is free belongs to a run that died, so it is marked Failed first."""
    async with client_postgres.acquire(timeout=10) as conn:
        is_running = await conn.fetchval("SELECT CASE WHEN pg_try_advisory_lock($2, hashtext($1)) THEN NOT pg_advisory_unlock($2, hashtext($1)) ELSE true END", script, SCHEDULE_LOCK_NAMESPACE, timeout=10)
        if not is_running: await conn.execute("UPDATE script_run SET status = 3, message = 'stopped before finishing', finished_at = now() WHERE script = $1 AND status = 1", script, timeout=10)
        now = datetime.datetime.now(timezone)
        slot = func_schedule_slot(schedule=schedule, now=now)
        row = await conn.fetchrow("SELECT count(*) FILTER (WHERE status = 2) AS done, count(*) FILTER (WHERE status = 3) AS failed FROM script_run WHERE script = $1 AND created_at >= $2", script, slot[0], timeout=10)
    return func_schedule_decide(now=now, slot=slot, is_running=is_running, done_count=row["done"], failed_count=row["failed"])

def _schedule_log_open(*, script: str):
    os.makedirs(f"tmp/{script}", exist_ok=True)
    return open(f"tmp/{script}/schedule.log", "wb")    # closed by func_schedule_script_start

def _schedule_log_last_line(*, path: str) -> str:
    with open(path, encoding="utf-8", errors="replace") as file: return next((line.strip() for line in reversed(file.read().splitlines()) if line.strip()), "")

def _schedule_env() -> dict:
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))    # python -m script.<name> is found from any working folder
    return {**os.environ, "ATOM_SCRIPT_STARTED_BY": "schedule", "PYTHONUNBUFFERED": "1", "PYTHONPATH": os.pathsep.join(filter(None, (root, os.environ.get("PYTHONPATH"))))}

async def func_schedule_script_start(*, client_postgres: asyncpg.Pool, script: str, module: str, timeout_sec: int = 14400) -> int | None:
    """Run python -m <module> with no terminal (it records itself as started by the schedule), output to tmp/<script>/schedule.log, stopped after timeout_sec; a run that ends without writing its script_run row gets a Failed one. Returns the exit code."""
    started_at = await client_postgres.fetchval("SELECT now()", timeout=10)
    async def fail(message):
        await client_postgres.execute("UPDATE script_run SET status = 3, message = $3, finished_at = now() WHERE script = $1 AND status = 1 AND created_at >= $2", script, started_at, message, timeout=10)
    log_file = await asyncio.to_thread(_schedule_log_open, script=script)
    try:
        process = await asyncio.create_subprocess_exec(sys.executable, "-m", module, stdin=asyncio.subprocess.DEVNULL, stdout=log_file, stderr=asyncio.subprocess.STDOUT, env=_schedule_env())
        try: code = await asyncio.wait_for(process.wait(), timeout=timeout_sec)
        except TimeoutError:
            process.kill()
            await process.wait()
            await fail(f"stopped after the {timeout_sec // 3600}-hour limit")
            return None
        except asyncio.CancelledError:
            process.kill()
            try:
                await asyncio.wait_for(process.wait(), timeout=2)
                await asyncio.wait_for(fail("stopped by an app restart"), timeout=2)
            except Exception as e: print(f"❌ schedule: {script} stopped, its run not marked: {e!r}", flush=True)
            raise
    finally: log_file.close()
    if code == 75: return code    # another run held the lock: nothing ran
    if not await client_postgres.fetchval("SELECT count(*) FROM script_run WHERE script = $1 AND created_at >= $2", script, started_at, timeout=10):
        last = await asyncio.to_thread(_schedule_log_last_line, path=log_file.name)
        message = f"exited with code {code} without recording its run (wrap its work in func_script_run); {log_file.name}: {last}"[:500]
        await client_postgres.execute("INSERT INTO script_run (script, started_by, host, status, message, finished_at) VALUES ($1, 'schedule', $2, 3, $3, now())", script, socket.gethostname(), message, timeout=10)
    return code

async def func_schedule_periodic_task(*, client_postgres: asyncpg.Pool, schedules: dict, timezone: datetime.tzinfo, runtime_error_count: dict, check_sec: int = 600) -> None:
    """Every check_sec (first a minute after startup), start each scheduled script whose slot is due and that is not running in this worker; at shutdown, stop the scripts it started."""
    running = {}
    try:
        await asyncio.sleep(min(60, check_sec))
        while True:
            for script, item in schedules.items():
                if script in running and not running[script].done(): continue
                try:
                    if await func_schedule_check(client_postgres=client_postgres, script=script, schedule=item["schedule"], timezone=timezone) == "start":
                        print(f"schedule: starting {script}", flush=True)
                        running[script] = asyncio.create_task(func_schedule_script_start(client_postgres=client_postgres, script=script, module=item["module"]))
                        running[script].add_done_callback(lambda task, script=script: task.cancelled() or not task.exception() or func_runtime_error_record(runtime_error_count=runtime_error_count, key="schedule", error=task.exception()))
                except Exception as e: func_runtime_error_record(runtime_error_count=runtime_error_count, key="schedule", error=e)
            await asyncio.sleep(check_sec)
    except asyncio.CancelledError:
        tasks = [task for task in running.values() if not task.done()]
        for task in tasks: task.cancel()
        if tasks: await asyncio.wait(tasks, timeout=4)
