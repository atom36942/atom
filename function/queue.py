# import
import asyncio
from datetime import datetime
from datetime import UTC
from typing import Any
import orjson

# function
QUEUE_POSTGRES_NOTIFY = "atom_queue_job"
QUEUE_POSTGRES_TAKE = "SELECT id, payload, attempt FROM queue_job WHERE task = $1 AND status = 1 AND run_at <= now() ORDER BY run_at, id LIMIT 1 FOR UPDATE SKIP LOCKED"
def func_queue_retry_wait_sec(*, attempt: int, retry_wait_sec: float) -> float:
    """Seconds to wait before retry number attempt: retry_wait_sec, then doubled each time (2, 4, 8 s by default), so a dependency that is down for a moment does not use up every retry at once."""
    return retry_wait_sec * 2 ** (attempt - 1)

async def func_queue_job_outcome(*, error: Exception | None, attempt: int, retry_max: int, retry_wait_sec: float | None) -> str:
    """A finished job's outcome: done (no error), retry (attempt at most retry_max) or failed. With retry_wait_sec, a retry first waits func_queue_retry_wait_sec; None for a broker that delays the retry itself (the Postgres queue's run_at)."""
    outcome = "done" if error is None else "retry" if attempt <= retry_max else "failed"
    if outcome == "retry" and retry_wait_sec is not None: await asyncio.sleep(func_queue_retry_wait_sec(attempt=attempt, retry_wait_sec=retry_wait_sec))
    return outcome

def func_queue_error_text(*, error: Exception) -> str:
    """A failed job's error as stored with it on every broker: "<type>: <message>", at most 1000 characters."""
    return f"{type(error).__name__}: {error}"[:1000]

REDIS_LOCK_KEEP = "if redis.call('get', KEYS[1]) == ARGV[1] then return redis.call('expire', KEYS[1], ARGV[2]) else return 0 end"
REDIS_LOCK_RELEASE = "if redis.call('get', KEYS[1]) == ARGV[1] then return redis.call('del', KEYS[1]) else return 0 end"

async def func_queue_redis_lock_keep(*, client: Any, key: str, token: str, ttl_sec: int = 60) -> bool:
    """Extend the consumer lock only while this consumer still owns it (one atomic step); False when another consumer has taken it over."""
    return bool(await client.eval(REDIS_LOCK_KEEP, 1, key, token, ttl_sec))

async def func_queue_redis_lock_release(*, client: Any, key: str, token: str) -> bool:
    """Delete the consumer lock only if this consumer still owns it (one atomic step)."""
    return bool(await client.eval(REDIS_LOCK_RELEASE, 1, key, token))

async def func_queue_redis_recover(*, client: Any, task: str) -> int:
    """Put back on the queue the jobs a stopped consumer was running: a job stays in <task>_processing until it is done. Oldest first."""
    moved = 0
    while await client.lmove(f"{task}_processing", task, "LEFT", "RIGHT"): moved += 1
    return moved

async def func_queue_redis_job_finish(*, client: Any, task: str, raw: bytes, error: Exception | None, retry_max: int, retry_wait_sec: float = 2) -> str:
    """After a Redis job, in one transaction (a job is never in two lists): done → removed from <task>_processing; failed → back on the queue with attempt + 1 after func_queue_retry_wait_sec (the job stays in <task>_processing meanwhile), or to <task>_failed once it has been retried retry_max times. Returns done, retry or failed."""
    try: job = orjson.loads(raw)
    except orjson.JSONDecodeError: job = {"payload": raw.decode("utf-8", "replace"), "attempt": retry_max}    # unreadable: straight to failed
    attempt = job.get("attempt", 0) + 1
    outcome = await func_queue_job_outcome(error=error, attempt=attempt, retry_max=retry_max, retry_wait_sec=retry_wait_sec)
    async with client.pipeline(transaction=True) as pipe:
        pipe.lrem(f"{task}_processing", 1, raw)
        if outcome == "retry": pipe.lpush(task, orjson.dumps({"payload": job.get("payload"), "attempt": attempt}))
        if outcome == "failed": pipe.lpush(f"{task}_failed", orjson.dumps({"payload": job.get("payload"), "attempt": attempt, "error": func_queue_error_text(error=error), "failed_at": datetime.now(UTC).isoformat()}))
        await pipe.execute()
    return outcome

async def func_queue_rabbitmq_job_finish(*, rabbitmq_channel: Any, task: str, message: Any, error: Exception | None, retry_max: int, retry_wait_sec: float = 2) -> str:
    """After a RabbitMQ job: done → acknowledged; failed → published again with x-attempt + 1 after func_queue_retry_wait_sec (unacknowledged meanwhile), or to <task>_failed once retried retry_max times, then acknowledged. Returns done, retry or failed."""
    import aio_pika
    attempt = int((message.headers or {}).get("x-attempt", 0)) + 1
    outcome = await func_queue_job_outcome(error=error, attempt=attempt, retry_max=retry_max, retry_wait_sec=retry_wait_sec)
    if outcome != "done":
        headers = {"x-attempt": attempt, **({"x-error": func_queue_error_text(error=error)} if outcome == "failed" else {})}
        await rabbitmq_channel.default_exchange.publish(aio_pika.Message(body=message.body, headers=headers, delivery_mode=aio_pika.DeliveryMode.PERSISTENT), routing_key=task if outcome == "retry" else f"{task}_failed")
    await message.ack()    # after the republish: a crash in between runs the job again rather than losing it
    return outcome

async def func_queue_kafka_job_finish(*, producer: Any, task: str, message: Any, error: Exception | None, retry_max: int, retry_wait_sec: float = 2) -> str:
    """After a Kafka job: failed → produced again with header x-attempt + 1 after func_queue_retry_wait_sec, or to topic <task>_failed once retried retry_max times; the batch's offsets are committed after every job in it is finished. Returns done, retry or failed."""
    attempt = int(dict(message.headers or ()).get("x-attempt", b"0")) + 1
    outcome = await func_queue_job_outcome(error=error, attempt=attempt, retry_max=retry_max, retry_wait_sec=retry_wait_sec)
    if outcome != "done":
        headers = [("x-attempt", str(attempt).encode()), *([("x-error", func_queue_error_text(error=error).encode())] if outcome == "failed" else [])]
        await producer.send_and_wait(task if outcome == "retry" else f"{task}_failed", message.value, headers=headers)
    return outcome

def func_queue_celery_job_finish(*, app: Any, celery_task: Any, task: str, payload: dict, error: Exception, retry_max: int, retry_wait_sec: float = 2) -> str:
    """After a failed Celery job: retried by Celery after func_queue_retry_wait_sec (celery_task.retry raises), or sent to queue <task>_failed once retried retry_max times. Returns failed."""
    if celery_task.request.retries < retry_max: raise celery_task.retry(exc=error, countdown=func_queue_retry_wait_sec(attempt=celery_task.request.retries + 1, retry_wait_sec=retry_wait_sec), max_retries=retry_max)
    app.send_task(task, kwargs=payload, queue=f"{task}_failed", headers={"x-attempt": celery_task.request.retries + 1, "x-error": func_queue_error_text(error=error)})
    return "failed"

async def func_queue_postgres_job_take(*, client_postgres: Any, task: str, run: callable, retry_max: int, retry_wait_sec: float = 2) -> str | None:
    """Take task's oldest due job and run it (run(payload, conn) returns its error or None; conn is the job's own connection, inside its transaction, so a job needs no second pool connection), holding the row's lock in one transaction until it is finished: done → deleted; failed → waiting again with attempt + 1 and run_at func_queue_retry_wait_sec later, or status 2 (failed) with its error once retried retry_max times. A consumer that stops mid-job rolls back, so the job is taken again. Returns done, retry or failed, or None when no job is due."""
    async with client_postgres.acquire() as conn, conn.transaction():
        row = await conn.fetchrow(QUEUE_POSTGRES_TAKE, task)
        if not row: return None
        error = await run(row["payload"], conn)
        attempt = row["attempt"] + 1
        outcome = await func_queue_job_outcome(error=error, attempt=attempt, retry_max=retry_max, retry_wait_sec=None)
        if outcome == "done": await conn.execute("DELETE FROM queue_job WHERE id = $1", row["id"])
        elif outcome == "retry": await conn.execute("UPDATE queue_job SET attempt = $2, run_at = now() + make_interval(secs => $3), error = $4, updated_at = now() WHERE id = $1", row["id"], attempt, float(func_queue_retry_wait_sec(attempt=attempt, retry_wait_sec=retry_wait_sec)), func_queue_error_text(error=error))
        else: await conn.execute("UPDATE queue_job SET attempt = $2, status = 2, error = $3, updated_at = now() WHERE id = $1", row["id"], attempt, func_queue_error_text(error=error))
        return outcome
