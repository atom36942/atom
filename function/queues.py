# import
import asyncio
import contextlib
import os
import secrets
import signal
import sys
from datetime import datetime
from datetime import UTC
from itertools import count
from typing import Any
import orjson
from .clients import func_client_password_hasher
from .clients import func_client_postgres
from .middleware import func_api_error
from .postgres_crud import func_postgres_create
from .postgres_crud import func_postgres_update
from .postgres_metadata import func_postgres_schema_read

# function
QUEUE_POSTGRES_NOTIFY = "atom_queue_job"
QUEUE_POSTGRES_INSERT = "WITH job AS (INSERT INTO queue_job (task, payload) VALUES ($1, $2::jsonb) RETURNING id) SELECT (SELECT id FROM job), pg_notify('atom_queue_job', $1)"    # the notify channel is QUEUE_POSTGRES_NOTIFY
QUEUE_POSTGRES_TAKE = "SELECT id, payload, attempt FROM queue_job WHERE task = $1 AND status = 1 AND run_at <= now() ORDER BY run_at, id LIMIT 1 FOR UPDATE SKIP LOCKED"
QUEUE_POSTGRES_POLL_SEC = 1

async def func_producer(*, broker: str, client_celery_producer: Any, client_kafka_producer: Any, client_rabbitmq_producer: Any, client_redis_producer: Any, task: str, payload: dict, client_postgres: Any = None) -> Any:
    """Send payload for task on broker: postgres (a queue_job row; returns its id), redis, rabbitmq, kafka or celery, each with its own client."""
    allowed_brokers = ["postgres", "redis", "rabbitmq", "kafka", "celery"]
    if not broker: raise Exception("invalid broker format: broker missing")
    if broker not in allowed_brokers: raise Exception(f"invalid broker: {broker}. allowed: {allowed_brokers}")
    if broker == "postgres":
        if not client_postgres: raise func_api_error(message="postgres client missing", status_code=500)
        return await client_postgres.fetchval(QUEUE_POSTGRES_INSERT, task, orjson.dumps(payload).decode())    # the notify wakes the task's consumers when the insert commits
    if broker == "celery":
        if not client_celery_producer: raise func_api_error(message="celery producer not initialized", status_code=500)
        return (await asyncio.to_thread(client_celery_producer.send_task, task, kwargs=payload, queue=task)).id
    if broker == "rabbitmq":
        import aio_pika
        if not client_rabbitmq_producer: raise func_api_error(message="rabbitmq producer not initialized", status_code=500)
        return await client_rabbitmq_producer.default_exchange.publish(aio_pika.Message(body=orjson.dumps(payload), delivery_mode=aio_pika.DeliveryMode.PERSISTENT), routing_key=task)
    if broker == "kafka":
        if not client_kafka_producer: raise func_api_error(message="kafka producer not initialized", status_code=500)
        return await client_kafka_producer.send_and_wait(task, orjson.dumps(payload))
    if broker == "redis":
        if not client_redis_producer: raise func_api_error(message="redis producer not initialized", status_code=500)
        return await client_redis_producer.lpush(task, orjson.dumps({"payload": payload, "attempt": 0}))
    return None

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
    """Take task's oldest due job and run it (run(payload) returns its error or None), holding the row's lock in one transaction until it is finished: done → deleted; failed → waiting again with attempt + 1 and run_at func_queue_retry_wait_sec later, or status 2 (failed) with its error once retried retry_max times. A consumer that stops mid-job rolls back, so the job is taken again. Returns done, retry or failed, or None when no job is due."""
    async with client_postgres.acquire() as conn, conn.transaction():
        row = await conn.fetchrow(QUEUE_POSTGRES_TAKE, task)
        if not row: return None
        error = await run(row["payload"])
        attempt = row["attempt"] + 1
        outcome = await func_queue_job_outcome(error=error, attempt=attempt, retry_max=retry_max, retry_wait_sec=None)
        if outcome == "done": await conn.execute("DELETE FROM queue_job WHERE id = $1", row["id"])
        elif outcome == "retry": await conn.execute("UPDATE queue_job SET attempt = $2, run_at = now() + make_interval(secs => $3), error = $4, updated_at = now() WHERE id = $1", row["id"], attempt, float(func_queue_retry_wait_sec(attempt=attempt, retry_wait_sec=retry_wait_sec)), func_queue_error_text(error=error))
        else: await conn.execute("UPDATE queue_job SET attempt = $2, status = 2, error = $3, updated_at = now() WHERE id = $1", row["id"], attempt, func_queue_error_text(error=error))
        return outcome

def func_run_broker(*, broker: str, task: str, broker_settings: dict, setup_callback: callable, execute_callback: callable, concurrency: int = 10, retry_max: int = 3, retry_wait_sec: float = 2, stop_wait_sec: int = 60):
    if not task: raise Exception("task name required")
    url_key = {"postgres": "config_postgres_url_master", "redis": "config_redis_url_queue", "rabbitmq": "config_rabbitmq_url", "kafka": "config_kafka_url", "celery": "config_celery_url"}.get(broker)
    if not url_key: raise Exception(f"invalid broker: {broker}; use postgres, redis, rabbitmq, kafka or celery")
    if not broker_settings.get(url_key): raise Exception(f"{broker} consumer needs {url_key}: set it in .env")
    _run_counter = count(1)
    if broker == "celery":
        from celery import Celery
        app = Celery("atom", broker=broker_settings.get("config_celery_url"), backend=broker_settings.get("config_celery_url"))
        app.conf.update(worker_prefetch_multiplier=1, task_acks_late=True, task_reject_on_worker_lost=True)
        setup_data, worker_loop = None, None    # opened by the first job
        def run_async(celery_task, *args, **kwargs):
            n = next(_run_counter)
            print(f"task started #{n}: {task}", flush=True)
            nonlocal worker_loop, setup_data
            payload = kwargs.get("payload", {}) if "payload" in kwargs else kwargs
            if not worker_loop:
                worker_loop = asyncio.new_event_loop()
                asyncio.set_event_loop(worker_loop)
                setup_data = worker_loop.run_until_complete(setup_callback())
            try:
                worker_loop.run_until_complete(execute_callback(payload, *setup_data))
                print(f"task completed #{n}: {task}", flush=True)
                return
            except Exception as e:
                print(f"task failed #{n}: {task} error: {str(e)}", flush=True)
                func_queue_celery_job_finish(app=app, celery_task=celery_task, task=task, payload=payload, error=e, retry_max=retry_max, retry_wait_sec=retry_wait_sec)
                raise
        @app.task(name=task, bind=True)
        def celery_task(self, *args, **kwargs): return run_async(self, *args, **kwargs)
        app.worker_main(argv=["worker", "--loglevel=info", "--pool=solo", "-Q", task, "-n", f"celery_{task}@%h"])    # solo: one process running the asyncio loop; the prefork pool fails every task on Python 3.14
        return
    async def async_runner():
        setup_data = await setup_callback()
        client_primary = setup_data[0]
        semaphore = asyncio.Semaphore(concurrency)
        running = set()    # keeps a reference to each job task until it ends
        async def run_job(n, raw, payload_read):
            """Run one job; returns its error, or None when it succeeded."""
            try:
                await execute_callback(payload_read(raw), *setup_data)
                print(f"task completed #{n}: {task}", flush=True)
                return None
            except Exception as e:
                print(f"task failed #{n}: {task} error: {str(e)}", flush=True)
                return e
        def job_start(coroutine):
            job_task = asyncio.create_task(coroutine)
            running.add(job_task)
            job_task.add_done_callback(running.discard)
        # SIGTERM (a deploy, a scale-down) or Ctrl+C: take no new job, let the running ones finish, then exit; a second signal exits at once
        stopping = asyncio.Event()
        def on_stop_signal():
            if stopping.is_set(): os._exit(1)
            print(f"{broker} consumer stopping on {task}: no new jobs, waiting up to {stop_wait_sec} s for {len(running)} running", flush=True)
            stopping.set()
        for stop_signal in (signal.SIGTERM, signal.SIGINT):
            with contextlib.suppress(NotImplementedError, RuntimeError): asyncio.get_running_loop().add_signal_handler(stop_signal, on_stop_signal)    # Windows has no loop signal handlers
        async def jobs_finish():
            if running: await asyncio.wait(set(running), timeout=stop_wait_sec)    # a job still running after that runs again on the next start
        try:
            if broker == "postgres":
                import asyncpg
                url = broker_settings.get("config_postgres_url_master")
                pool = await func_client_postgres(dsn=url, min_size=1, max_size=concurrency)    # one connection per running job: it holds the job's lock
                listener = await asyncpg.connect(url)
                wake = {"event": asyncio.Event()}
                def on_notify(connection, pid, name, payload):
                    if payload != task: return
                    event, wake["event"] = wake["event"], asyncio.Event()    # a fresh event per notify: a worker that looked before it never misses it
                    event.set()
                await listener.add_listener(QUEUE_POSTGRES_NOTIFY, on_notify)
                print(f"postgres consumer started on {task}", flush=True)
                async def postgres_run(raw):
                    n = next(_run_counter)
                    print(f"task started #{n}: {task}", flush=True)
                    return await run_job(n, raw, orjson.loads)
                async def worker():
                    while not stopping.is_set():
                        event = wake["event"]
                        if await func_queue_postgres_job_take(client_postgres=pool, task=task, run=postgres_run, retry_max=retry_max, retry_wait_sec=retry_wait_sec) is None:
                            with contextlib.suppress(TimeoutError): await asyncio.wait_for(event.wait(), QUEUE_POSTGRES_POLL_SEC)    # a notify, or a retry's run_at coming due
                try:
                    for _ in range(concurrency): job_start(worker())
                    await stopping.wait()
                    await jobs_finish()
                    for job_task in list(running): job_task.cancel()    # still running after stop_wait_sec: rolled back, taken again on the next start
                    await asyncio.gather(*running, return_exceptions=True)
                finally:
                    await listener.close()
                    await pool.close()
            elif broker == "redis":
                import redis.asyncio as redis
                client = redis.Redis.from_pool(redis.ConnectionPool.from_url(broker_settings.get("config_redis_url_queue"))) if broker_settings.get("config_redis_url_queue") else None
                lock_key, lock_token = f"{task}_consumer", secrets.token_hex(8)    # one Redis consumer per task: a second one waits as a standby
                while not await client.set(lock_key, lock_token, nx=True, ex=60):
                    print(f"redis consumer waiting: another consumer runs {task}", flush=True)
                    await asyncio.sleep(10)
                async def lock_keep():
                    while not stopping.is_set():
                        await asyncio.sleep(20)
                        if not await func_queue_redis_lock_keep(client=client, key=lock_key, token=lock_token, ttl_sec=60):    # this consumer was stalled for over 60 s and a standby took over: two must not run at once
                            print(f"redis consumer lost {task} to another consumer: no new jobs, finishing the {len(running)} running", flush=True)
                            stopping.set()
                keeper = asyncio.create_task(lock_keep())
                recovered = await func_queue_redis_recover(client=client, task=task)
                print(f"redis consumer started on {task}" + (f", {recovered} unfinished jobs put back" if recovered else ""), flush=True)
                async def redis_job(n, raw):
                    try:
                        error = await run_job(n, raw, lambda r: orjson.loads(r)["payload"])
                        await func_queue_redis_job_finish(client=client, task=task, raw=raw, error=error, retry_max=retry_max, retry_wait_sec=retry_wait_sec)
                    finally: semaphore.release()
                try:
                    while not stopping.is_set():
                        await semaphore.acquire()    # take a job only when a worker is free, so waiting jobs stay in Redis, not in memory
                        raw = None if stopping.is_set() else await client.blmove(task, f"{task}_processing", 1, src="RIGHT", dest="LEFT")    # 1 s, so a stop is noticed
                        if raw is None:
                            semaphore.release()
                            continue
                        n = next(_run_counter)
                        print(f"task started #{n}: {task}", flush=True)
                        job_start(redis_job(n, raw))
                    await jobs_finish()
                finally:
                    keeper.cancel()
                    await func_queue_redis_lock_release(client=client, key=lock_key, token=lock_token)    # released: a restart takes over at once
                    await client.aclose()
            elif broker == "rabbitmq":
                import aio_pika
                conn = await aio_pika.connect_robust(broker_settings.get("config_rabbitmq_url"))
                ch = await conn.channel()
                await ch.set_qos(prefetch_count=concurrency)    # RabbitMQ sends at most this many unacknowledged jobs
                rq = await ch.declare_queue(task, durable=True)
                await ch.declare_queue(f"{task}_failed", durable=True)
                print(f"rabbitmq consumer started on {task}", flush=True)
                async def _execute_rmq(n, m):
                    error = await run_job(n, m.body, orjson.loads)
                    await func_queue_rabbitmq_job_finish(rabbitmq_channel=ch, task=task, message=m, error=error, retry_max=retry_max, retry_wait_sec=retry_wait_sec)
                try:
                    async with rq.iterator() as queue_iter:
                        async def iterator_close():
                            await stopping.wait()
                            await queue_iter.close()    # ends the loop below; jobs sent but not started go back to the queue when the channel closes
                        closer = asyncio.create_task(iterator_close())
                        async for msg in queue_iter:
                            n = next(_run_counter)
                            print(f"task started #{n}: {task}", flush=True)
                            job_start(_execute_rmq(n, msg))
                        closer.cancel()
                    await jobs_finish()
                finally:
                    await conn.close()
            elif broker == "kafka":
                from aiokafka import AIOKafkaConsumer
                from aiokafka import AIOKafkaProducer
                url = broker_settings.get("config_kafka_url")
                auth = {"security_protocol": "SASL_SSL", "sasl_mechanism": "PLAIN", "sasl_plain_username": broker_settings.get("config_kafka_username"), "sasl_plain_password": broker_settings.get("config_kafka_password")} if broker_settings.get("config_kafka_username") else {}
                consumer = AIOKafkaConsumer(task, bootstrap_servers=url, group_id="atom", enable_auto_commit=False, **auth)    # offsets move only after a batch is finished
                producer = AIOKafkaProducer(bootstrap_servers=url, **auth)    # retries and failed jobs
                await consumer.start()
                await producer.start()
                print(f"kafka consumer started on {task}", flush=True)
                async def kafka_job(msg):
                    n = next(_run_counter)
                    print(f"task started #{n}: {task}", flush=True)
                    error = await run_job(n, msg.value, orjson.loads)
                    await func_queue_kafka_job_finish(producer=producer, task=task, message=msg, error=error, retry_max=retry_max, retry_wait_sec=retry_wait_sec)
                try:
                    while not stopping.is_set():    # a batch in progress always finishes and is committed first
                        batch = await consumer.getmany(timeout_ms=1000, max_records=concurrency)    # at most concurrency jobs at once
                        jobs = [kafka_job(msg) for messages in batch.values() for msg in messages]
                        if not jobs: continue
                        await asyncio.gather(*jobs)
                        await consumer.commit()    # after every job is done, retried or kept: a consumer that stops before this gets the batch again
                finally:
                    await consumer.stop()
                    await producer.stop()
            else:
                print(f"unknown broker: {broker}")
                sys.exit(1)
        finally:
            if client_primary: await client_primary.close()
            for pool in [p for item in setup_data[1:] if isinstance(item, dict) for name, p in (item.get("client_postgres_dict") or {}).items() if p is not client_primary]: await pool.close()    # pools a job opened for another database
    try: asyncio.run(async_runner())
    except KeyboardInterrupt: sys.exit(0)
    except Exception as e:
        print(f"critical error: {str(e)}")
        sys.exit(1)

async def func_consumer_postgres(*, context: dict, connection: str) -> tuple:
    """(pool, schema) of the database a job names (its payload's connection, master when absent): opened on the first job for it, from config_postgres_url_<name>."""
    if connection not in context["client_postgres_dict"]:
        async with context["lock_postgres_open"]:
            if connection not in context["client_postgres_dict"]:
                url = (context.get("postgres_url_dict") or {}).get(connection)
                if not url: raise Exception(f"connection '{connection}' not found: set config_postgres_url_{connection} in .env")
                client_postgres = await func_client_postgres(dsn=url, min_size=1, max_size=5)
                context["cache_postgres_schema_dict"][connection] = await func_postgres_schema_read(client_postgres=client_postgres)
                context["client_postgres_dict"][connection] = client_postgres
    return context["client_postgres_dict"][connection], context["cache_postgres_schema_dict"][connection]

async def func_consumer_object_create(*, payload: dict, context: dict) -> Any:
    """Task object_create: the rows POST /my/object-create?broker=... sent, written to the database the request used (payload connection)."""
    table, connection = payload.get("table"), payload.get("connection") or "master"
    client_postgres, cache_postgres_schema = await func_consumer_postgres(context=context, connection=connection)
    return await func_postgres_create(client_postgres=client_postgres, client_postgres_conn=None, client_password_hasher=context["client_password_hasher"], cache_postgres_schema=cache_postgres_schema, connection=connection, buffer_postgres=context["buffer_postgres_create"], buffer_rows_max=context["config_buffer_rows_max"], buffer_full_mode="reject", column_regex=((context.get("cache_column_regex") or {}).get(connection) or {}).get(table) or {}, buffer_limit=((context.get("config_postgres_table_rule") or {}).get(connection) or {}).get(table, {}).get("buffer_limit") or 100, mode="now", table=table, obj_list=payload.get("obj_list"))    # always now: rows buffered in the consumer would be lost if it stopped after the job counted as done

async def func_consumer_object_update(*, payload: dict, context: dict) -> Any:
    """Task object_update: the rows PUT /my/object-update?broker=... sent, written to the database the request used (payload connection)."""
    client_postgres, cache_postgres_schema = await func_consumer_postgres(context=context, connection=payload.get("connection") or "master")
    return await func_postgres_update(client_postgres=client_postgres, client_postgres_conn=None, client_password_hasher=context["client_password_hasher"], cache_postgres_schema=cache_postgres_schema, column_regex=((context.get("cache_column_regex") or {}).get(payload.get("connection") or "master") or {}).get(payload.get("table")) or {}, table=payload.get("table"), obj_list=payload.get("obj_list"), created_by_id=payload.get("created_by_id"), ownership_column=payload.get("ownership_column", "created_by_id"))

def func_consumer_tasks() -> dict:
    """The only place a task name maps to the function that handles its messages; producers send on these names."""
    return {"object_create": func_consumer_object_create, "object_update": func_consumer_object_update}

def func_consumer_run(*, broker: str, task: str, broker_settings: dict, postgres_url: str, config_buffer_rows_max: int, cache_column_regex: dict = None, config_postgres_table_rule: dict = None, config_queue_concurrency: int = 10, config_queue_retry_max: int = 3, config_queue_retry_wait_sec: float = 2, postgres_url_dict: dict = None):
    """Runs one consumer process: listens on task through broker and hands each message to that task's function.
    postgres_url_dict ({name: url}) is every database a job may name (its request's ?connection); by default every config_postgres_url_<name> in the environment the script loaded."""
    handler = func_consumer_tasks().get(task)
    if not handler: raise Exception(f"unknown task: {task}; use one of {', '.join(func_consumer_tasks())}")
    if not postgres_url: raise Exception("consumer needs config_postgres_url_master: set it in .env")
    async def setup():
        client_postgres = await func_client_postgres(dsn=postgres_url, min_size=1, max_size=5)
        context = {"client_postgres": client_postgres, "client_postgres_dict": {"master": client_postgres}, "cache_postgres_schema_dict": {"master": await func_postgres_schema_read(client_postgres=client_postgres)}, "postgres_url_dict": {**(postgres_url_dict if postgres_url_dict is not None else {key.removeprefix("config_postgres_url_"): value for key, value in os.environ.items() if key.startswith("config_postgres_url_") and value}), "master": postgres_url}, "lock_postgres_open": asyncio.Lock(), "client_password_hasher": func_client_password_hasher(), "buffer_postgres_create": {}, "cache_column_regex": cache_column_regex or {}, "config_postgres_table_rule": config_postgres_table_rule or {}, "config_buffer_rows_max": config_buffer_rows_max}
        return client_postgres, context    # func_run_broker closes the first item on exit
    async def execute(payload, client_postgres, context):
        return await handler(payload=payload, context=context)
    func_run_broker(broker=broker, task=task, broker_settings=broker_settings, setup_callback=setup, execute_callback=execute, concurrency=config_queue_concurrency, retry_max=config_queue_retry_max, retry_wait_sec=config_queue_retry_wait_sec)
