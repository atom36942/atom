# import
import asyncio
import contextlib
import os
import secrets
import signal
import sys
from itertools import count
from types import SimpleNamespace
from typing import Any
import orjson
from .client import func_client_password_hasher
from .client import func_client_postgres
from .postgres_crud import func_postgres_create
from .postgres_crud import func_postgres_update
from .postgres_metadata import func_postgres_schema_read
from .postgres_schema import func_postgres_column_regex_dict
from .postgres_schema import func_postgres_schema_dict
from .postgres_schema import func_postgres_table_rule_dict
from .queue import QUEUE_POSTGRES_NOTIFY
from .queue import func_queue_celery_job_finish
from .queue import func_queue_error_text
from .queue import func_queue_kafka_job_finish
from .queue import func_queue_postgres_job_take
from .queue import func_queue_rabbitmq_job_finish
from .queue import func_queue_redis_job_finish
from .queue import func_queue_redis_lock_keep
from .queue import func_queue_redis_lock_release
from .queue import func_queue_redis_recover

# function
QUEUE_POSTGRES_POLL_SEC = 1
QUEUE_BACKOFF_MAX_SEC = 30    # the longest wait between retries after a broker error (doubling from 1 s)
BROKER_URL_KEY = {"postgres": "config_postgres_url_master", "redis": "config_redis_url_queue", "rabbitmq": "config_rabbitmq_url", "kafka": "config_kafka_url", "celery": "config_celery_url"}    # broker -> the setting its consumer needs

def func_consumer_celery_run(*, task: str, broker_settings: dict, setup_callback: callable, execute_callback: callable, retry_max: int, retry_wait_sec: float) -> None:
    """func_consumer_broker_run for celery: a solo Celery worker on queue task, one asyncio loop opened by the first job (setup_callback), each job retried by Celery (func_queue_celery_job_finish)."""
    from celery import Celery
    app = Celery("atom", broker=broker_settings.get("config_celery_url"), backend=broker_settings.get("config_celery_url"))
    app.conf.update(worker_prefetch_multiplier=1, task_acks_late=True, task_reject_on_worker_lost=True)
    job_number, state = count(1), {"loop": None, "setup": None}    # the loop and setup opened by the first job
    @app.task(name=task, bind=True)
    def celery_task(self, *args, **kwargs):
        n = next(job_number)
        print(f"task started #{n}: {task}", flush=True)
        payload = kwargs.get("payload", {}) if "payload" in kwargs else kwargs
        if not state["loop"]:
            state["loop"] = asyncio.new_event_loop()
            asyncio.set_event_loop(state["loop"])
            state["setup"] = state["loop"].run_until_complete(setup_callback())
        try:
            state["loop"].run_until_complete(execute_callback(payload, *state["setup"]))
            print(f"task completed #{n}: {task}", flush=True)
        except Exception as e:
            print(f"task failed #{n}: {task} error: {str(e)}", flush=True)
            func_queue_celery_job_finish(app=app, celery_task=self, task=task, payload=payload, error=e, retry_max=retry_max, retry_wait_sec=retry_wait_sec)
            raise
    app.worker_main(argv=["worker", "--loglevel=info", "--pool=solo", "-Q", task, "-n", f"celery_{task}@%h"])    # solo: one process running the asyncio loop; the prefork pool fails every task on Python 3.14

async def func_consumer_loop_postgres(*, consumer: Any) -> None:
    """func_consumer_broker_run for postgres: concurrency workers, each taking the task's oldest due job in its own transaction (func_queue_postgres_job_take), woken by LISTEN/NOTIFY or every QUEUE_POSTGRES_POLL_SEC.
    A database error never ends a worker (logged, retried with a doubling wait); a dropped LISTEN connection is opened again."""
    import asyncpg
    task, url = consumer.task, consumer.broker_settings.get("config_postgres_url_master")
    pool = await func_client_postgres(dsn=url, min_size=1, max_size=consumer.concurrency)    # one connection per running job: it holds the job's lock
    wake = {"event": asyncio.Event()}
    def on_notify(connection, pid, name, payload):
        if payload != task: return
        event, wake["event"] = wake["event"], asyncio.Event()    # a fresh event per notify: a worker that looked before it never misses it
        event.set()
    listener = {"conn": await asyncpg.connect(url)}
    await listener["conn"].add_listener(QUEUE_POSTGRES_NOTIFY, on_notify)
    print(f"postgres consumer started on {task}", flush=True)
    async def listen():
        failures = 0
        while not consumer.stopping.is_set():
            if listener["conn"].is_closed():
                try:
                    conn = await asyncpg.connect(url)
                    await conn.add_listener(QUEUE_POSTGRES_NOTIFY, on_notify)
                    listener["conn"], failures = conn, 0
                except Exception as e:
                    failures += 1
                    print(f"postgres consumer on {task}: LISTEN reconnect failed: {func_queue_error_text(error=e)}", flush=True)
            await consumer.stop_wait(min(2 ** failures, QUEUE_BACKOFF_MAX_SEC))
    async def job_run(raw, _conn):
        n = next(consumer.job_number)
        print(f"task started #{n}: {task}", flush=True)
        return await consumer.run_job(n, raw, orjson.loads)
    async def worker():
        failures = 0
        while not consumer.stopping.is_set():
            event = wake["event"]
            try: outcome = await func_queue_postgres_job_take(client_postgres=pool, task=task, run=job_run, retry_max=consumer.retry_max, retry_wait_sec=consumer.retry_wait_sec)
            except Exception as e:    # a database error (failover, a reset connection) never ends the worker: logged, then retried, waiting longer each time; the job rolled back and is taken again
                failures += 1
                wait_sec = min(2 ** failures, QUEUE_BACKOFF_MAX_SEC)
                print(f"postgres consumer on {task}: {func_queue_error_text(error=e)}; retrying in {wait_sec} s", flush=True)
                await consumer.stop_wait(wait_sec)
                continue
            failures = 0
            if outcome is None:
                with contextlib.suppress(TimeoutError): await asyncio.wait_for(event.wait(), QUEUE_POSTGRES_POLL_SEC)    # a notify, or a retry's run_at coming due
    listen_task = asyncio.create_task(listen())
    try:
        for _ in range(consumer.concurrency): consumer.job_start(worker())
        await consumer.stopping.wait()
        await consumer.jobs_finish()
        for job_task in list(consumer.running): job_task.cancel()    # still running after stop_wait_sec: rolled back, taken again on the next start
        await asyncio.gather(*consumer.running, return_exceptions=True)
    finally:
        listen_task.cancel()
        with contextlib.suppress(Exception): await listener["conn"].close()
        await pool.close()

async def func_consumer_loop_redis(*, consumer: Any) -> None:
    """func_consumer_broker_run for redis: one consumer per task (a lock; a second one waits as a standby), jobs moved to <task>_processing while they run (func_queue_redis_job_finish), unfinished ones put back at start."""
    import redis.asyncio as redis
    task = consumer.task
    client = redis.Redis.from_pool(redis.ConnectionPool.from_url(consumer.broker_settings.get("config_redis_url_queue")))
    lock_key, lock_token, keeper = f"{task}_consumer", secrets.token_hex(8), None
    async def lock_keep():
        while not consumer.stopping.is_set():
            await consumer.stop_wait(20)
            if consumer.stopping.is_set(): return
            try: is_kept = await func_queue_redis_lock_keep(client=client, key=lock_key, token=lock_token, ttl_sec=60)
            except Exception as e:    # Redis away for a moment: the lock lasts 60 s, so the next try still keeps it
                print(f"redis consumer on {task}: lock renewal failed: {func_queue_error_text(error=e)}", flush=True)
                continue
            if not is_kept:    # this consumer was stalled for over 60 s and a standby took over: two must not run at once
                print(f"redis consumer lost {task} to another consumer: no new jobs, finishing the {len(consumer.running)} running", flush=True)
                consumer.stopping.set()
    async def redis_job(n, raw):
        try:
            error = await consumer.run_job(n, raw, lambda r: orjson.loads(r)["payload"])
            await func_queue_redis_job_finish(client=client, task=task, raw=raw, error=error, retry_max=consumer.retry_max, retry_wait_sec=consumer.retry_wait_sec)
        except Exception as e: consumer.finish_failed(n, e, f"it stays in {task}_processing and runs again on the next start")
        finally: consumer.semaphore.release()
    try:
        while not consumer.stopping.is_set() and not await client.set(lock_key, lock_token, nx=True, ex=60):
            print(f"redis consumer waiting: another consumer runs {task}", flush=True)
            await consumer.stop_wait(10)    # a stop (SIGTERM) ends a standby at once
        if not consumer.stopping.is_set():
            keeper = asyncio.create_task(lock_keep())
            recovered = await func_queue_redis_recover(client=client, task=task)
            print(f"redis consumer started on {task}" + (f", {recovered} unfinished jobs put back" if recovered else ""), flush=True)
        while not consumer.stopping.is_set():
            await consumer.semaphore.acquire()    # take a job only when a worker is free, so waiting jobs stay in Redis, not in memory
            raw = None if consumer.stopping.is_set() else await client.blmove(task, f"{task}_processing", 1, src="RIGHT", dest="LEFT")    # 1 s, so a stop is noticed
            if raw is None:
                consumer.semaphore.release()
                continue
            n = next(consumer.job_number)
            print(f"task started #{n}: {task}", flush=True)
            consumer.job_start(redis_job(n, raw))
        await consumer.jobs_finish()
    finally:
        if keeper: keeper.cancel()
        await func_queue_redis_lock_release(client=client, key=lock_key, token=lock_token)    # released: a restart takes over at once (only this consumer's own lock)
        await client.aclose()

async def func_consumer_loop_rabbitmq(*, consumer: Any) -> None:
    """func_consumer_broker_run for rabbitmq: a durable queue task (and <task>_failed), at most concurrency unacknowledged jobs, each acknowledged after func_queue_rabbitmq_job_finish."""
    import aio_pika
    task = consumer.task
    conn = await aio_pika.connect_robust(consumer.broker_settings.get("config_rabbitmq_url"))
    channel = await conn.channel()
    await channel.set_qos(prefetch_count=consumer.concurrency)    # RabbitMQ sends at most this many unacknowledged jobs
    queue = await channel.declare_queue(task, durable=True)
    await channel.declare_queue(f"{task}_failed", durable=True)
    print(f"rabbitmq consumer started on {task}", flush=True)
    async def rabbitmq_job(n, message):
        error = await consumer.run_job(n, message.body, orjson.loads)
        try: await func_queue_rabbitmq_job_finish(rabbitmq_channel=channel, task=task, message=message, error=error, retry_max=consumer.retry_max, retry_wait_sec=consumer.retry_wait_sec)
        except Exception as e: consumer.finish_failed(n, e, "not acknowledged: RabbitMQ sends it again")
    try:
        async with queue.iterator() as queue_iter:
            async def iterator_close():
                await consumer.stopping.wait()
                await queue_iter.close()    # ends the loop below; jobs sent but not started go back to the queue when the channel closes
            closer = asyncio.create_task(iterator_close())
            async for message in queue_iter:
                n = next(consumer.job_number)
                print(f"task started #{n}: {task}", flush=True)
                consumer.job_start(rabbitmq_job(n, message))
            closer.cancel()
        await consumer.jobs_finish()
    finally:
        await conn.close()

async def func_consumer_loop_kafka(*, consumer: Any) -> None:
    """func_consumer_broker_run for kafka: batches of at most concurrency messages on topic task, the batch's offsets committed after every job in it is finished (func_queue_kafka_job_finish)."""
    from aiokafka import AIOKafkaConsumer
    from aiokafka import AIOKafkaProducer
    task, settings = consumer.task, consumer.broker_settings
    url = settings.get("config_kafka_url")
    auth = {"security_protocol": "SASL_SSL", "sasl_mechanism": "PLAIN", "sasl_plain_username": settings.get("config_kafka_username"), "sasl_plain_password": settings.get("config_kafka_password")} if settings.get("config_kafka_username") else {}
    kafka_consumer = AIOKafkaConsumer(task, bootstrap_servers=url, group_id=f"atom_{task}", auto_offset_reset="earliest", enable_auto_commit=False, **auth)    # a group per task (a restart rebalances only that task); a new group reads from the oldest kept message; offsets move only after a batch is finished
    producer = AIOKafkaProducer(bootstrap_servers=url, **auth)    # retries and failed jobs
    await kafka_consumer.start()
    await producer.start()
    print(f"kafka consumer started on {task}", flush=True)
    async def kafka_job(message):
        n = next(consumer.job_number)
        print(f"task started #{n}: {task}", flush=True)
        error = await consumer.run_job(n, message.value, orjson.loads)
        try: await func_queue_kafka_job_finish(producer=producer, task=task, message=message, error=error, retry_max=consumer.retry_max, retry_wait_sec=consumer.retry_wait_sec)
        except Exception as e:
            consumer.finish_failed(n, e, "the batch is not committed: the consumer stops and gets it again on the next start")
            raise
    try:
        while not consumer.stopping.is_set():    # a batch in progress always finishes and is committed first
            batch = await kafka_consumer.getmany(timeout_ms=1000, max_records=consumer.concurrency)    # at most concurrency jobs at once
            jobs = [kafka_job(message) for messages in batch.values() for message in messages]
            if not jobs: continue
            await asyncio.gather(*jobs)
            await kafka_consumer.commit()    # after every job is done, retried or kept: a consumer that stops before this gets the batch again
    finally:
        await kafka_consumer.stop()
        await producer.stop()

CONSUMER_LOOP = {"postgres": func_consumer_loop_postgres, "redis": func_consumer_loop_redis, "rabbitmq": func_consumer_loop_rabbitmq, "kafka": func_consumer_loop_kafka}    # celery runs its own worker: func_consumer_celery_run

def func_consumer_broker_run(*, broker: str, task: str, broker_settings: dict, setup_callback: callable, execute_callback: callable, concurrency: int = 10, retry_max: int = 3, retry_wait_sec: float = 2, stop_wait_sec: int = 60):
    """Run a consumer process on task until stopped: setup_callback() opens what jobs need (its first item is closed at the end), execute_callback(payload, *setup) runs one job.
    broker picks the loop (CONSUMER_LOOP, or func_consumer_celery_run); this sets up what every loop shares: at most concurrency jobs at once, retries up to retry_max (func_queue_job_outcome),
    and a stop on SIGTERM or Ctrl+C that takes no new job and waits up to stop_wait_sec for the running ones (a second signal exits at once)."""
    if not task: raise Exception("task name required")
    url_key = BROKER_URL_KEY.get(broker)
    if not url_key: raise Exception(f"invalid broker: {broker}; use postgres, redis, rabbitmq, kafka or celery")
    if not broker_settings.get(url_key): raise Exception(f"{broker} consumer needs {url_key}: set it in .env")
    if broker == "celery": return func_consumer_celery_run(task=task, broker_settings=broker_settings, setup_callback=setup_callback, execute_callback=execute_callback, retry_max=retry_max, retry_wait_sec=retry_wait_sec)
    async def async_runner():
        setup_data = await setup_callback()
        consumer = SimpleNamespace(task=task, broker_settings=broker_settings, concurrency=concurrency, retry_max=retry_max, retry_wait_sec=retry_wait_sec, job_number=count(1), running=set(), semaphore=asyncio.Semaphore(concurrency), stopping=asyncio.Event())    # what every loop shares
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
            consumer.running.add(job_task)    # a reference to each job task until it ends
            job_task.add_done_callback(consumer.running.discard)
        async def jobs_finish():
            if consumer.running: await asyncio.wait(set(consumer.running), timeout=stop_wait_sec)    # a job still running after that runs again on the next start
        async def stop_wait(sec):
            """Sleep sec seconds, or less when a stop comes."""
            with contextlib.suppress(TimeoutError): await asyncio.wait_for(consumer.stopping.wait(), sec)
        def finish_failed(n, error, then): print(f"task finish failed #{n}: {task} error: {func_queue_error_text(error=error)} ({then})", flush=True)
        consumer.run_job, consumer.job_start, consumer.jobs_finish, consumer.stop_wait, consumer.finish_failed = run_job, job_start, jobs_finish, stop_wait, finish_failed
        def on_stop_signal():
            if consumer.stopping.is_set(): os._exit(1)
            print(f"{broker} consumer stopping on {task}: no new jobs, waiting up to {stop_wait_sec} s for {len(consumer.running)} running", flush=True)
            consumer.stopping.set()
        for stop_signal in (signal.SIGTERM, signal.SIGINT):
            with contextlib.suppress(NotImplementedError, RuntimeError): asyncio.get_running_loop().add_signal_handler(stop_signal, on_stop_signal)    # Windows has no loop signal handlers
        try: await CONSUMER_LOOP[broker](consumer=consumer)
        finally:
            client_primary = setup_data[0]
            if client_primary: await client_primary.close()
            for pool in [p for item in setup_data[1:] if isinstance(item, dict) for name, p in (item.get("client_postgres_dict") or {}).items() if p is not client_primary]: await pool.close()    # pools a job opened for another database
    try: asyncio.run(async_runner())
    except KeyboardInterrupt: sys.exit(0)
    except Exception as e:
        print(f"critical error: {str(e)}")
        sys.exit(1)

async def func_consumer_postgres_open(*, context: dict, connection: str) -> tuple:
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
    """Task object_create: the rows an object-create with a broker mode (mode=redis, ...) sent, written to the database the request used (payload connection)."""
    table, connection = payload.get("table"), payload.get("connection") or "master"
    client_postgres, cache_postgres_schema = await func_consumer_postgres_open(context=context, connection=connection)
    return await func_postgres_create(client_postgres=client_postgres, client_postgres_conn=None, client_password_hasher=context["client_password_hasher"], cache_postgres_schema=cache_postgres_schema, connection=connection, buffer_postgres=context["buffer_postgres_create"], buffer_rows_max=context["config_buffer_rows_max"], buffer_full_mode="reject", column_regex=((context.get("cache_column_regex") or {}).get(connection) or {}).get(table) or {}, buffer_limit=((context.get("config_postgres_table_rule") or {}).get(connection) or {}).get(table, {}).get("buffer_limit") or 100, mode="now", table=table, obj_list=payload.get("obj_list"))    # always now: rows buffered in the consumer would be lost if it stopped after the job counted as done

async def func_consumer_object_update(*, payload: dict, context: dict) -> Any:
    """Task object_update: the rows an object-update with a broker mode sent (deleted_at already stamped; created_by_id: the /my owner, None for admin), written to the database the request used (payload connection)."""
    client_postgres, cache_postgres_schema = await func_consumer_postgres_open(context=context, connection=payload.get("connection") or "master")
    return await func_postgres_update(client_postgres=client_postgres, client_postgres_conn=None, client_password_hasher=context["client_password_hasher"], cache_postgres_schema=cache_postgres_schema, column_regex=((context.get("cache_column_regex") or {}).get(payload.get("connection") or "master") or {}).get(payload.get("table")) or {}, table=payload.get("table"), obj_list=payload.get("obj_list"), created_by_id=payload.get("created_by_id"), ownership_column=payload.get("ownership_column", "created_by_id"))

def func_consumer_tasks() -> dict:
    """The only place a task name maps to the function that handles its messages; producers send on these names."""
    return {"object_create": func_consumer_object_create, "object_update": func_consumer_object_update}

def func_consumer_task_run(*, broker: str, task: str, broker_settings: dict, postgres_url: str, config_buffer_rows_max: int, cache_column_regex: dict = None, config_postgres_table_rule: dict = None, config_queue_concurrency: int = 10, config_queue_retry_max: int = 3, config_queue_retry_wait_sec: float = 2, postgres_url_dict: dict = None, config_password_hash_profile: str | None = None):
    """Runs one consumer process: listens on task through broker and hands each message to that task's function.
    postgres_url_dict ({name: url}) is every database a job may name (its request's ?connection); by default every config_postgres_url_<name> in the environment the script loaded."""
    handler = func_consumer_tasks().get(task)
    if not handler: raise Exception(f"unknown task: {task}; use one of {', '.join(func_consumer_tasks())}")
    if not postgres_url: raise Exception("consumer needs config_postgres_url_master: set it in .env")
    async def setup():
        client_postgres = await func_client_postgres(dsn=postgres_url, min_size=1, max_size=5)
        context = {"client_postgres": client_postgres, "client_postgres_dict": {"master": client_postgres}, "cache_postgres_schema_dict": {"master": await func_postgres_schema_read(client_postgres=client_postgres)}, "postgres_url_dict": {**(postgres_url_dict if postgres_url_dict is not None else {key.removeprefix("config_postgres_url_"): value for key, value in os.environ.items() if key.startswith("config_postgres_url_") and value}), "master": postgres_url}, "lock_postgres_open": asyncio.Lock(), "client_password_hasher": func_client_password_hasher(profile=config_password_hash_profile or "owasp"), "buffer_postgres_create": {}, "cache_column_regex": cache_column_regex or {}, "config_postgres_table_rule": config_postgres_table_rule or {}, "config_buffer_rows_max": config_buffer_rows_max}
        return client_postgres, context    # func_consumer_broker_run closes the first item on exit
    async def execute(payload, client_postgres, context):
        return await handler(payload=payload, context=context)
    func_consumer_broker_run(broker=broker, task=task, broker_settings=broker_settings, setup_callback=setup, execute_callback=execute, concurrency=config_queue_concurrency, retry_max=config_queue_retry_max, retry_wait_sec=config_queue_retry_wait_sec)

def func_consumer_script_run(*, broker: str, config: dict, broker_settings: dict, postgres_url: str | None, config_buffer_rows_max: int, config_queue_concurrency: int, config_queue_retry_max: int, config_queue_retry_wait_sec: float) -> None:
    """The main of every script/consumer_<broker>: the task from the command line (one of func_consumer_tasks), the broker's setting and the master database checked, then func_consumer_task_run with the project's schemas and databases.
    config is func_config_read(): config.py, config_extend.py and .env, as the app reads them; the script lists the values it passes under its # config."""
    task = sys.argv[1] if len(sys.argv) > 1 else None    # the task to listen on
    if task not in func_consumer_tasks(): sys.exit(f"Error: task is required. Usage: venv/bin/python -m script.consumer_{broker} <{'|'.join(func_consumer_tasks())}>")
    if missing := [key for key, value in (("config_postgres_url_master", postgres_url), (BROKER_URL_KEY[broker], broker_settings.get(BROKER_URL_KEY[broker]))) if not value]: sys.exit(f"Error: {', '.join(missing)} is not set in .env")
    schemas = func_postgres_schema_dict(values=config)
    func_consumer_task_run(broker=broker, task=task, broker_settings=broker_settings, postgres_url=postgres_url, postgres_url_dict=config.get("config_postgres_url_dict") or {}, config_postgres_table_rule=func_postgres_table_rule_dict(schemas=schemas), cache_column_regex=func_postgres_column_regex_dict(schemas=schemas), config_buffer_rows_max=config_buffer_rows_max, config_queue_concurrency=config_queue_concurrency, config_queue_retry_max=config_queue_retry_max, config_queue_retry_wait_sec=config_queue_retry_wait_sec, config_password_hash_profile=config.get("config_password_hash_profile") or "owasp")
