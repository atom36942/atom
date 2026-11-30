# import
import asyncio
import os
import socket
import sys
from contextlib import asynccontextmanager
import asyncpg

# function
SCHEDULE_LOCK_NAMESPACE = 1096044366    # the first key of a script run's advisory lock (the second: hashtext of the script's name), so one run of a script at a time across workers and servers

def func_script_type(*, path: str) -> str | None:
    """A script's kind from its header line '# type: job' (runs once and exits) or '# type: continuous' (runs until stopped); None when the line is missing."""
    with open(path, encoding="utf-8") as file:
        for _, line in zip(range(20), file, strict=False):
            if line.startswith("# type:"): return line.removeprefix("# type:").strip()
    return None

def func_script_run_message(*, error: BaseException) -> str | None:
    """The plain message a failed run keeps: the error's own text (first line, 500 characters), the exit code, or how it was stopped; None for a clean exit."""
    if isinstance(error, SystemExit):
        if error.code in (None, 0): return None
        return str(error.code)[:500] if not isinstance(error.code, int) else f"exit code {error.code}"
    if isinstance(error, KeyboardInterrupt): return "stopped by hand"
    if isinstance(error, asyncio.CancelledError): return "stopped"
    text = next((line.strip() for line in str(error).splitlines() if line.strip()), "")
    return (text or type(error).__name__)[:500]

class _ScriptOutput:
    """Passes the script's prints through and keeps the latest 'step: ...' line and the latest other line."""
    def __init__(self, stream):
        self.stream, self.step, self.last, self.partial = stream, None, None, ""
    def write(self, text):
        self.partial += text
        *lines, self.partial = self.partial.split("\n")
        for line in (line.strip() for line in lines):
            if line.lower().startswith("step:"): self.step = line[5:].strip()[:200] or None
            elif line: self.last = line[:500]
        return self.stream.write(text)
    def __getattr__(self, name): return getattr(self.stream, name)

def _script_peak_memory_mb() -> int | None:
    try: import resource
    except ImportError: return None    # Windows
    peak = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    return round(peak / 1048576) if sys.platform == "darwin" else round(peak / 1024)

@asynccontextmanager
async def func_script_run(*, postgres_url: str, script: str):
    """Wrap a script's work: take its Postgres lock (another run of it anywhere exits at once, code 75), record it in script_run (Running, started by schedule or by hand, host), keep the latest printed 'step: ...' line as its step, then mark it Done (message: its last printed line) or Failed (message: the error)."""
    conn = await asyncpg.connect(postgres_url)
    if not await conn.fetchval("SELECT pg_try_advisory_lock($2, hashtext($1))", script, SCHEDULE_LOCK_NAMESPACE):
        await conn.close()
        print(f"{script} is already running", file=sys.stderr, flush=True)
        raise SystemExit(75)
    output = _ScriptOutput(sys.stdout)
    sync_task = None
    try:
        await conn.execute("UPDATE script_run SET status = 3, message = 'stopped before finishing', finished_at = now() WHERE script = $1 AND status = 1", script)
        started_by = "schedule" if os.environ.get("ATOM_SCRIPT_STARTED_BY") == "schedule" else "manual"
        run_id = await conn.fetchval("INSERT INTO script_run (script, started_by, host, status) VALUES ($1, $2, $3, 1) RETURNING id", script, started_by, socket.gethostname())
        async def step_sync():    # writes the step when it changes, and keeps the lock's connection busy so it is not dropped as idle
            written, idle_sec = None, 0
            while True:
                await asyncio.sleep(1)
                idle_sec += 1
                if output.step != written or idle_sec >= 30:
                    written, idle_sec = output.step, 0
                    await conn.execute("UPDATE script_run SET step = $2, updated_at = now() WHERE id = $1", run_id, written)
        sys.stdout = output
        sync_task = asyncio.create_task(step_sync())
        error = None
        try: yield run_id
        except BaseException as e:
            error = e
            raise
        finally:
            sys.stdout = output.stream
            sync_task.cancel()
            await asyncio.gather(sync_task, return_exceptions=True)
            message = func_script_run_message(error=error) if error is not None else None
            status = 3 if message is not None else 2
            try: await conn.execute("UPDATE script_run SET status = $2, step = $3, message = $4, peak_memory_mb = $5, finished_at = now(), updated_at = now() WHERE id = $1", run_id, status, output.step, message if status == 3 else output.last, _script_peak_memory_mb(), timeout=10)
            except Exception as e: print(f"❌ {script}: could not record the run's end: {e!r}", file=sys.stderr, flush=True)
    finally:
        sys.stdout = output.stream
        await conn.close()    # closing the session releases the lock
