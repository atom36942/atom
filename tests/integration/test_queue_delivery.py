"""Queue jobs are done at least once on every broker: a job counts as done only after its function returns, a failed job is retried up to retry_max times and then kept (Postgres: status 2 in queue_job; brokers: <task>_failed), and a consumer that is killed mid-job loses nothing. Real Postgres (ATOM_TEST_POSTGRES_URL, a throwaway database), Redis (ATOM_TEST_REDIS_URL) and RabbitMQ (ATOM_TEST_RABBITMQ_URL), each consumer in its own process; Kafka and Celery with fakes."""
import asyncio
import os
import secrets
import signal
import subprocess
import sys
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock
from unittest.mock import MagicMock
from unittest.mock import patch

import orjson

from function.producer import func_producer_send
from function.queue import func_queue_celery_job_finish
from function.queue import func_queue_kafka_job_finish
from function.queue import func_queue_redis_job_finish
from function.queue import func_queue_redis_lock_keep
from function.queue import func_queue_redis_lock_release
from function.queue import func_queue_retry_wait_sec
from function.consumer import func_consumer_broker_run
from function.queue import func_queue_redis_recover
from tests.support import service_setting

ROOT = Path(__file__).resolve().parents[2]
POSTGRES_URL = service_setting("ATOM_TEST_POSTGRES_URL")
REDIS_URL = service_setting("ATOM_TEST_REDIS_URL")
RABBITMQ_URL = service_setting("ATOM_TEST_RABBITMQ_URL")
WAIT_SEC = 20
# a consumer process: job "fail" always raises, job "slow" waits until the file SLOW_GO exists (so the test can kill it mid-job)
CONSUMER = """
import asyncio, os, sys
from pathlib import Path
from function.consumer import func_consumer_broker_run
queue, task, url_key, url, done_file = sys.argv[1:6]
async def setup(): return (None,)
async def execute(payload, client):
    with open(done_file + ".started", "a") as file: file.write(payload["job"] + "\\n")
    if payload["job"] == "fail": raise ValueError("job failed on purpose")
    while payload["job"] == "slow" and not Path(os.environ["SLOW_GO"]).exists(): await asyncio.sleep(0.1)
    with open(done_file, "a") as file: file.write(payload["job"] + "\\n")
func_consumer_broker_run(broker=queue, task=task, broker_settings={url_key: url}, setup_callback=setup, execute_callback=execute, concurrency=2, retry_max=1, retry_wait_sec=0.1)
"""


def wait_until(check, message):
    deadline = time.monotonic() + WAIT_SEC
    while time.monotonic() < deadline:
        if check(): return
        time.sleep(0.05)
    raise AssertionError(f"waited {WAIT_SEC} s: {message}")


class ConsumerProcess:
    """Starts and kills a consumer for one test; done jobs are written one per line to a file under tmp/."""
    def __init__(self, test, *, broker, task, url_key, url):
        folder = ROOT / "tmp" / "test_queue_delivery"
        folder.mkdir(parents=True, exist_ok=True)
        self.done_file, self.slow_go = folder / f"{task}.done", folder / f"{task}.go"
        self.args = [sys.executable, "-c", CONSUMER, broker, task, url_key, url, str(self.done_file)]
        self.process = None
        test.addCleanup(self.cleanup)

    def start(self):
        self.process = subprocess.Popen(self.args, cwd=ROOT, env={**os.environ, "SLOW_GO": str(self.slow_go)}, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

    def kill(self):
        self.process.kill()
        self.process.wait()

    def stop(self):
        """SIGTERM, as a deploy or scale-down sends it."""
        self.process.send_signal(signal.SIGTERM)

    def started(self):
        path = Path(f"{self.done_file}.started")
        return path.read_text().split() if path.exists() else []

    def done(self):
        return sorted(self.done_file.read_text().split()) if self.done_file.exists() else []

    def cleanup(self):
        if self.process and self.process.poll() is None: self.kill()
        for path in (self.done_file, self.slow_go, Path(f"{self.done_file}.started")): path.unlink(missing_ok=True)


@unittest.skipUnless(POSTGRES_URL, "set ATOM_TEST_POSTGRES_URL to run Postgres queue tests")
class PostgresDeliveryTests(unittest.TestCase):
    """The Postgres queue on a throwaway database holding only queue_job (as config_postgres_schema_master defines it)."""
    @classmethod
    def setUpClass(cls):
        from tests.integration.support import config_postgres_schema_master
        from tests.integration.support import create_database
        from tests.integration.support import drop_database
        cls.db_name, cls.url = create_database()
        cls.addClassCleanup(drop_database, cls.db_name)
        columns = {column["name"]: column for column in config_postgres_schema_master()["table"]["queue_job"]["column"]}
        def ddl(column): return f'"{column['name']}" {column['datatype']}' + (" GENERATED ALWAYS AS IDENTITY PRIMARY KEY" if column.get("identity") else "") + (" NOT NULL" if column.get("is_mandatory") else "") + (f" DEFAULT {column['default']}" if "default" in column else "")
        cls.sql(f"CREATE TABLE queue_job ({', '.join(ddl(column) for column in columns.values())})")

    @classmethod
    def sql(cls, query, *args):
        async def run():
            conn = await asyncpg_connect(cls.url)
            try: return [dict(row) for row in await conn.fetch(query, *args)]
            finally: await conn.close()
        return asyncio.run(run())

    def setUp(self):
        self.channel = f"atom_test_{secrets.token_hex(4)}"

    def push(self, *jobs):
        async def run():
            pool = await asyncpg_pool(self.url)
            try: return [await func_producer_send(broker="postgres", client_celery_producer=None, client_kafka_producer=None, client_rabbitmq_producer=None, client_redis_producer=None, client_postgres=pool, task=self.channel, payload={"job": job}) for job in jobs]
            finally: await pool.close()
        return asyncio.run(run())

    def rows(self):
        return self.sql("SELECT payload, status, attempt, error FROM queue_job WHERE task = $1 ORDER BY id", self.channel)

    def consumer(self):
        return ConsumerProcess(self, broker="postgres", task=self.channel, url_key="config_postgres_url_master", url=self.url)

    def test_the_producer_returns_the_new_job_id(self):
        ids = self.push("a", "b")
        self.assertEqual(len(set(ids)), 2)
        self.assertEqual([(orjson.loads(row["payload"]), row["status"], row["attempt"]) for row in self.rows()], [({"job": "a"}, 1, 0), ({"job": "b"}, 1, 0)])

    def test_retry_then_failed_and_a_killed_consumer_loses_nothing(self):
        consumer = self.consumer()
        self.push("ok", "fail", "slow")
        consumer.start()
        wait_until(lambda: consumer.done() == ["ok"] and [row["status"] for row in self.rows()] == [2, 1] and "slow" in consumer.started(), "ok done, fail kept as failed, slow running")
        failed = self.rows()[0]
        self.assertEqual((orjson.loads(failed["payload"]), failed["attempt"]), ({"job": "fail"}, 2), "run once, retried once (retry_max=1), then kept")
        self.assertIn("ValueError: job failed on purpose", failed["error"])
        consumer.kill()    # mid-job: its transaction rolls back, so "slow" is waiting again
        consumer.slow_go.touch()
        consumer.start()
        wait_until(lambda: consumer.done() == ["ok", "slow"], "the restarted consumer finishes the job the killed one left")
        self.assertEqual([row["status"] for row in self.rows()], [2], "only the failed job is left")

    def test_sigterm_finishes_the_running_job_then_exits(self):
        consumer = self.consumer()
        consumer.start()
        self.push("slow")
        wait_until(lambda: consumer.started() == ["slow"], "the slow job is running (woken by the notify)")
        consumer.stop()
        time.sleep(0.5)    # long enough for a wrongly exiting consumer to be gone
        self.assertIsNone(consumer.process.poll(), "it waits for the running job")
        self.push("ok")
        consumer.slow_go.touch()
        self.assertEqual(consumer.process.wait(timeout=WAIT_SEC), 0)
        self.assertEqual(consumer.done(), ["slow"], "the running job finished; the new one was not taken")
        self.assertEqual([orjson.loads(row["payload"]) for row in self.rows()], [{"job": "ok"}], "the new job waits in the table")

    def test_a_dropped_database_connection_never_stops_the_consumer(self):
        consumer = self.consumer()
        consumer.start()
        self.push("a")
        wait_until(lambda: consumer.done() == ["a"], "the first job is done")
        self.sql("SELECT pg_terminate_backend(pid) FROM pg_stat_activity WHERE datname = current_database() AND pid <> pg_backend_pid()")    # a failover: every connection of the consumer, LISTEN included, is cut
        self.push("b")
        wait_until(lambda: consumer.done() == ["a", "b"], "the workers log the error, back off and take the next job")
        self.assertIsNone(consumer.process.poll(), "still running")

    def test_two_consumers_share_a_channel_and_run_each_job_once(self):
        first, second = self.consumer(), self.consumer()
        jobs = [f"job{n:02}" for n in range(20)]
        self.push(*jobs)
        first.start()
        second.start()
        wait_until(lambda: first.done() == sorted(jobs), "every job done")
        time.sleep(0.5)
        self.assertEqual(sorted(first.started()), sorted(jobs), "each job ran once across both consumers")
        self.assertEqual(self.rows(), [])


async def asyncpg_connect(url):
    import asyncpg
    return await asyncpg.connect(url)


async def asyncpg_pool(url):
    from function.client import func_client_postgres
    return await func_client_postgres(dsn=url, min_size=1, max_size=2)


@unittest.skipUnless(REDIS_URL, "set ATOM_TEST_REDIS_URL to run Redis tests")
class RedisDeliveryTests(unittest.TestCase):
    def setUp(self):
        import redis
        self.redis = redis.Redis.from_url(REDIS_URL)
        self.channel = f"atom_test_{secrets.token_hex(4)}"
        self.addCleanup(self.redis.close)
        self.addCleanup(lambda: self.redis.delete(*[f"{self.channel}{suffix}" for suffix in ("", "_processing", "_failed", "_consumer")]))

    def push(self, *jobs):
        for job in jobs: self.redis.lpush(self.channel, orjson.dumps({"payload": {"job": job}, "attempt": 0}))

    def failed(self):
        return [orjson.loads(item) for item in self.redis.lrange(f"{self.channel}_failed", 0, -1)]

    def test_retry_then_failed_queue_and_a_killed_consumer_loses_nothing(self):
        consumer = ConsumerProcess(self, broker="redis", task=self.channel, url_key="config_redis_url_queue", url=REDIS_URL)
        self.push("ok", "fail", "slow")
        consumer.start()
        wait_until(lambda: consumer.done() == ["ok"] and len(self.failed()) == 1 and self.redis.llen(f"{self.channel}_processing") == 1, "ok done, fail in _failed, slow running")
        failed = self.failed()[0]
        self.assertEqual((failed["payload"], failed["attempt"]), ({"job": "fail"}, 2), "run once, retried once (retry_max=1), then kept")
        self.assertIn("ValueError: job failed on purpose", failed["error"])
        consumer.kill()    # mid-job: "slow" is still running
        self.assertEqual(self.redis.llen(f"{self.channel}_processing"), 1, "the unfinished job is still in Redis")
        self.redis.delete(f"{self.channel}_consumer")    # a killed consumer's lock would otherwise hold its restart for up to 60 s
        consumer.slow_go.touch()
        consumer.start()
        wait_until(lambda: consumer.done() == ["ok", "slow"], "the restarted consumer finishes the job the killed one left")
        wait_until(lambda: (self.redis.llen(self.channel), self.redis.llen(f"{self.channel}_processing")) == (0, 0), "both lists empty: a job counts as done before the consumer removes it from _processing")

    def test_sigterm_finishes_the_running_job_then_exits_and_frees_the_channel(self):
        consumer = ConsumerProcess(self, broker="redis", task=self.channel, url_key="config_redis_url_queue", url=REDIS_URL)
        consumer.start()
        self.push("slow")
        wait_until(lambda: consumer.started() == ["slow"], "the slow job is running")
        consumer.stop()
        time.sleep(1.5)    # past the 1 s blmove already waiting when SIGTERM came, so no new job can arrive through it
        self.assertIsNone(consumer.process.poll(), "it waits for the running job")
        self.push("ok")
        consumer.slow_go.touch()
        self.assertEqual(consumer.process.wait(timeout=WAIT_SEC), 0)
        self.assertEqual(consumer.done(), ["slow"], "the running job finished; the new one was not taken")
        self.assertEqual((self.redis.llen(self.channel), self.redis.llen(f"{self.channel}_processing"), self.redis.exists(f"{self.channel}_consumer")), (1, 0, 0), "the new job waits in Redis and the channel is free for a restart")

    def test_a_second_consumer_waits_while_one_runs(self):
        first = ConsumerProcess(self, broker="redis", task=self.channel, url_key="config_redis_url_queue", url=REDIS_URL)
        second = ConsumerProcess(self, broker="redis", task=self.channel, url_key="config_redis_url_queue", url=REDIS_URL)
        first.start()
        wait_until(lambda: self.redis.exists(f"{self.channel}_consumer"), "the first consumer holds the channel")
        second.start()
        time.sleep(1)    # past its start-up, so it has met the held lock
        self.assertIsNone(second.process.poll(), "the second one keeps running, as a standby")
        self.push("ok")
        wait_until(lambda: first.done() == ["ok"], "the job runs once, in the first consumer")
        second.stop()
        self.assertEqual(second.process.wait(timeout=5), 0, "a standby stops at the first SIGTERM")

    def test_finish_and_recover(self):
        import redis.asyncio as redis_async
        async def run():
            client = redis_async.Redis.from_url(REDIS_URL)
            try:
                processing = f"{self.channel}_processing"
                for job in (b'{"payload":{"job":1},"attempt":0}', b'{"payload":{"job":2},"attempt":0}', b"not json"): await client.lpush(processing, job)
                outcomes = [await func_queue_redis_job_finish(client=client, task=self.channel, raw=b'{"payload":{"job":1},"attempt":0}', error=None, retry_max=3),
                            await func_queue_redis_job_finish(client=client, task=self.channel, raw=b"not json", error=ValueError("bad"), retry_max=3)]
                recovered = await func_queue_redis_recover(client=client, task=self.channel)
                return outcomes, recovered, await client.lrange(self.channel, 0, -1), await client.llen(f"{self.channel}_failed")
            finally: await client.aclose()
        outcomes, recovered, queued, failed = asyncio.run(run())
        self.assertEqual(outcomes, ["done", "failed"], "an unreadable job goes straight to _failed")
        self.assertEqual((recovered, queued, failed), (1, [b'{"payload":{"job":2},"attempt":0}'], 1))

    def test_the_lock_is_kept_and_released_only_by_its_owner(self):
        import redis.asyncio as redis_async
        key = f"{self.channel}_consumer"
        async def run():
            client = redis_async.Redis.from_url(REDIS_URL)
            try:
                await client.set(key, "mine", ex=60)
                kept = await func_queue_redis_lock_keep(client=client, key=key, token="mine", ttl_sec=90)
                ttl = await client.ttl(key)
                await client.set(key, "standby", ex=60)    # this consumer stalled, the lock expired and a standby took it
                kept_after = await func_queue_redis_lock_keep(client=client, key=key, token="mine", ttl_sec=90)
                released = await func_queue_redis_lock_release(client=client, key=key, token="mine")
                return kept, ttl, kept_after, released, await client.get(key), await client.ttl(key)
            finally: await client.aclose()
        kept, ttl, kept_after, released, owner, owner_ttl = asyncio.run(run())
        self.assertEqual((kept, ttl > 60), (True, True), "the owner extends it")
        self.assertEqual((kept_after, released), (False, False), "the old owner can neither extend nor delete the new owner's lock")
        self.assertEqual((owner, owner_ttl <= 60), (b"standby", True))

    def test_a_retry_waits_before_the_job_goes_back(self):
        import redis.asyncio as redis_async
        raw = b'{"payload":{"job":1},"attempt":1}'
        async def run():
            client = redis_async.Redis.from_url(REDIS_URL)
            try:
                await client.lpush(f"{self.channel}_processing", raw)
                with patch("function.queue.asyncio.sleep", new=AsyncMock()) as sleep:
                    outcome = await func_queue_redis_job_finish(client=client, task=self.channel, raw=raw, error=ValueError("db down"), retry_max=3, retry_wait_sec=2)
                return outcome, sleep.await_args.args[0], await client.lrange(self.channel, 0, -1)
            finally: await client.aclose()
        outcome, waited, queued = asyncio.run(run())
        self.assertEqual((outcome, waited), ("retry", 4), "second retry waits 4 s")
        self.assertEqual(queued, [b'{"payload":{"job":1},"attempt":2}'])


@unittest.skipUnless(RABBITMQ_URL, "set ATOM_TEST_RABBITMQ_URL to run RabbitMQ tests")
class RabbitmqDeliveryTests(unittest.TestCase):
    def setUp(self):
        self.channel = f"atom_test_{secrets.token_hex(4)}"
        self.addCleanup(lambda: self.rabbitmq(self.queues_delete))

    def rabbitmq(self, action, *args):
        async def run():
            import aio_pika
            connection = await aio_pika.connect(RABBITMQ_URL)
            try: return await action(await connection.channel(), *args)
            finally: await connection.close()
        return asyncio.run(run())

    async def publish(self, channel, *jobs):
        import aio_pika
        await channel.declare_queue(self.channel, durable=True)
        for job in jobs: await channel.default_exchange.publish(aio_pika.Message(body=orjson.dumps({"job": job}), delivery_mode=aio_pika.DeliveryMode.PERSISTENT), routing_key=self.channel)

    async def failed(self, channel):
        queue = await channel.declare_queue(f"{self.channel}_failed", durable=True)
        message = await queue.get(fail=False)
        if message: await message.ack()
        return message and (orjson.loads(message.body), message.headers)

    async def counts(self, channel):
        return [(await channel.declare_queue(name, durable=True)).declaration_result.message_count for name in (self.channel, f"{self.channel}_failed")]

    async def queues_delete(self, channel):
        for name in (self.channel, f"{self.channel}_failed"): await channel.queue_delete(name)

    def test_retry_then_failed_queue_and_a_killed_consumer_loses_nothing(self):
        consumer = ConsumerProcess(self, broker="rabbitmq", task=self.channel, url_key="config_rabbitmq_url", url=RABBITMQ_URL)
        self.rabbitmq(self.publish, "ok", "fail", "slow")
        consumer.start()
        wait_until(lambda: consumer.done() == ["ok"] and self.rabbitmq(self.counts)[1] == 1, "ok done, fail in _failed")
        body, headers = self.rabbitmq(self.failed)
        self.assertEqual((body, headers["x-attempt"]), ({"job": "fail"}, 2), "run once, retried once (retry_max=1), then kept")
        self.assertIn("ValueError: job failed on purpose", headers["x-error"])
        consumer.kill()    # mid-job: "slow" was taken but never acknowledged
        consumer.slow_go.touch()
        consumer.start()
        wait_until(lambda: consumer.done() == ["ok", "slow"], "RabbitMQ gives the unacknowledged job to the restarted consumer")
        self.assertEqual(self.rabbitmq(self.counts), [0, 0])

    def test_sigterm_finishes_the_running_job_then_exits(self):
        consumer = ConsumerProcess(self, broker="rabbitmq", task=self.channel, url_key="config_rabbitmq_url", url=RABBITMQ_URL)
        self.rabbitmq(self.publish, "slow")
        consumer.start()
        wait_until(lambda: consumer.started() == ["slow"], "the slow job is running")
        consumer.stop()
        time.sleep(0.5)    # long enough for a wrongly exiting consumer to be gone
        self.assertIsNone(consumer.process.poll(), "it waits for the running job")
        consumer.slow_go.touch()
        self.assertEqual(consumer.process.wait(timeout=WAIT_SEC), 0)
        self.assertEqual(consumer.done(), ["slow"])
        self.assertEqual(self.rabbitmq(self.counts), [0, 0], "acknowledged before it exited: nothing runs twice")




@unittest.skipUnless(REDIS_URL, "set ATOM_TEST_REDIS_URL to run Redis tests")
class CeleryWorkerTests(unittest.TestCase):
    """A real Celery worker, with Redis as its broker: it runs jobs at all (the prefork pool failed every task on Python 3.14), retries a failed one after 1 s and then keeps it."""
    def test_retry_then_failed_queue(self):
        import redis
        from celery import Celery
        client = redis.Redis.from_url(REDIS_URL)
        channel = f"atom_test_{secrets.token_hex(4)}"
        self.addCleanup(client.close)
        self.addCleanup(lambda: [client.delete(key) for key in client.scan_iter(f"*{channel}*")])
        consumer = ConsumerProcess(self, broker="celery", task=channel, url_key="config_celery_url", url=REDIS_URL)
        consumer.start()
        app = Celery("atom", broker=REDIS_URL)
        for job in ("ok", "fail"): app.send_task(channel, kwargs={"job": job}, queue=channel)
        wait_until(lambda: consumer.done() == ["ok"] and client.llen(f"{channel}_failed") == 1, "ok done, fail kept after its retry")
        headers = orjson.loads(client.lindex(f"{channel}_failed", 0))["headers"]
        self.assertEqual(headers["x-attempt"], 2)
        self.assertEqual(headers["x-error"], "ValueError: job failed on purpose")

class KafkaDeliveryTests(unittest.TestCase):
    """No Kafka server here: aiokafka is replaced by fakes that record what the consumer does, in order."""
    def test_a_batch_is_committed_only_after_every_job_is_finished(self):
        events = []
        def message(job, attempt=None): return SimpleNamespace(value=orjson.dumps({"job": job}), headers=((("x-attempt", attempt),) if attempt else ()))
        batch = {"partition-0": [message("ok"), message("fail"), message("fail", b"1")]}
        consumer = MagicMock(start=AsyncMock(), stop=AsyncMock(), commit=AsyncMock(side_effect=lambda: events.append("commit")), getmany=AsyncMock(side_effect=[batch, RuntimeError("stop the test")]))
        producer = MagicMock(start=AsyncMock(), stop=AsyncMock(), send_and_wait=AsyncMock(side_effect=lambda topic, value, headers: events.append((topic, dict(headers)))))
        fake = SimpleNamespace(AIOKafkaConsumer=MagicMock(return_value=consumer), AIOKafkaProducer=MagicMock(return_value=producer))
        async def setup(): return (None,)
        async def execute(payload, client):
            events.append(payload["job"])
            if payload["job"] == "fail": raise ValueError("job failed on purpose")
        with patch.dict(sys.modules, {"aiokafka": fake}), self.assertRaises(SystemExit):
            func_consumer_broker_run(broker="kafka", task="jobs", broker_settings={"config_kafka_url": "kafka:9092"}, setup_callback=setup, execute_callback=execute, retry_max=1, retry_wait_sec=0)
        self.assertEqual(fake.AIOKafkaConsumer.call_args.kwargs["enable_auto_commit"], False)
        self.assertEqual(events[-1], "commit", "committed last, once")
        self.assertEqual(events.count("commit"), 1)
        sent = [event for event in events if isinstance(event, tuple)]
        self.assertEqual(sorted(topic for topic, _ in sent), ["jobs", "jobs_failed"], "first failure retried, second failure kept")
        self.assertEqual(dict(sent)["jobs_failed"]["x-attempt"], b"2")
        self.assertIn(b"ValueError: job failed on purpose", dict(sent)["jobs_failed"]["x-error"])

    def test_finish_done_sends_nothing(self):
        producer = MagicMock(send_and_wait=AsyncMock())
        outcome = asyncio.run(func_queue_kafka_job_finish(producer=producer, task="jobs", message=SimpleNamespace(value=b"{}", headers=()), error=None, retry_max=3))
        self.assertEqual(outcome, "done")
        producer.send_and_wait.assert_not_awaited()


class CeleryDeliveryTests(unittest.TestCase):
    def task(self, retries):
        class Retry(Exception): pass
        return SimpleNamespace(request=SimpleNamespace(retries=retries), retry=MagicMock(return_value=Retry())), Retry

    def test_a_failed_job_is_retried_with_backoff(self):
        app = MagicMock()
        task, retry = self.task(retries=1)
        with self.assertRaises(retry): func_queue_celery_job_finish(app=app, celery_task=task, task="jobs", payload={"job": 1}, error=ValueError("x"), retry_max=3)
        self.assertEqual(task.retry.call_args.kwargs["countdown"], 4, "second retry: 2 s, then doubled")
        app.send_task.assert_not_called()

    def test_after_the_last_retry_it_goes_to_the_failed_queue(self):
        app = MagicMock()
        task, _ = self.task(retries=3)
        self.assertEqual(func_queue_celery_job_finish(app=app, celery_task=task, task="jobs", payload={"job": 1}, error=ValueError("x"), retry_max=3), "failed")
        self.assertEqual(app.send_task.call_args.kwargs["queue"], "jobs_failed")
        self.assertEqual(app.send_task.call_args.kwargs["kwargs"], {"job": 1})
        self.assertEqual(app.send_task.call_args.kwargs["headers"], {"x-attempt": 4, "x-error": "ValueError: x"})

class RetryWaitTests(unittest.TestCase):
    def test_the_wait_doubles_each_retry(self):
        self.assertEqual([func_queue_retry_wait_sec(attempt=attempt, retry_wait_sec=2) for attempt in (1, 2, 3)], [2, 4, 8])
        self.assertEqual(func_queue_retry_wait_sec(attempt=3, retry_wait_sec=0), 0)
