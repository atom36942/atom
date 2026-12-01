"""Queue tasks: the routes send on names func_consumer_tasks knows, and each consumer script listens through its own broker."""
import re
import unittest
from pathlib import Path
from unittest.mock import AsyncMock
from unittest.mock import patch

from function import func_consumer_tasks
from function import func_consumer_task_run
from function import func_consumer_script_run
from function import func_consumer_object_update

ROOT = Path(__file__).resolve().parent.parent


class QueueTaskTests(unittest.TestCase):
    def test_every_task_a_route_sends_on_has_a_consumer(self):
        sent = set(re.findall(r'task="(\w+)"', (ROOT / "function" / "route.py").read_text()))
        self.assertEqual(sent, {"object_create", "object_update"})
        self.assertEqual(sorted(sent - set(func_consumer_tasks())), [])

    def test_task_names_are_plain(self):
        """A task name says what the job does, <feature>_<verb>, with no prefix: object_create, webhook_deliver."""
        self.assertEqual([name for name in func_consumer_tasks() if not re.fullmatch(r"[a-z][a-z0-9_]*", name) or name.startswith("channel_")], [])

    def test_unknown_task_stops_before_connecting(self):
        with patch("function.consumer.func_consumer_broker_run") as run_broker, self.assertRaisesRegex(Exception, "unknown task: func_postgres_create"):
            func_consumer_task_run(broker="redis", task="func_postgres_create", broker_settings={}, postgres_url="postgresql://x", config_buffer_rows_max=1)
        run_broker.assert_not_called()

    def test_each_broker_script_runs_its_own_broker_with_settings_from_func_config_read(self):
        for broker in ("redis", "rabbitmq", "kafka", "celery"):
            text = (ROOT / "script" / f"consumer_{broker}.py").read_text()
            with self.subTest(broker=broker):
                self.assertIn(f'func_consumer_script_run(broker="{broker}"', text)
                self.assertIn("config = func_config_read()", text)
                self.assertNotRegex(text, r"os\.getenv|from config import|load_dotenv", "config_extend.py and .env apply as in the app")
                listed = re.findall(r"^(config_\w+) = ", text, re.M)
                self.assertEqual(re.findall(r'"(config_\w+)": ', text), [key for key in listed if re.match(r"config_(redis|rabbitmq|kafka|celery)_", key)], "the broker keys it lists under # config are the ones it passes")

    def test_script_runner_checks_the_task_and_settings_then_runs_with_the_project_config(self):
        config = {"config_postgres_url_dict": {"master": "postgresql://m", "telemetry": "postgresql://t"}, "config_postgres_schema_master": {"table": {"post": {"column": [{"name": "title", "datatype": "text", "regex": "^a"}]}}, "control": {"table": {"buffer_limit": {"post": 50}}}}}
        args = dict(broker="redis", config=config, broker_settings={"config_redis_url_queue": "redis://q"}, postgres_url="postgresql://m", config_buffer_rows_max=1, config_queue_concurrency=2, config_queue_retry_max=3, config_queue_retry_wait_sec=4)
        with patch("function.consumer.func_consumer_task_run") as consumer_run, patch("sys.argv", ["consumer_redis", "object_create"]):
            func_consumer_script_run(**args)
        kwargs = consumer_run.call_args.kwargs
        self.assertEqual((kwargs["task"], kwargs["postgres_url_dict"], kwargs["cache_column_regex"]["master"]["post"]["title"][0], kwargs["config_postgres_table_rule"]["master"]["post"]["buffer_limit"], kwargs["config_queue_concurrency"]), ("object_create", config["config_postgres_url_dict"], "^a", 50, 2))
        for argv, changes, message in ((["consumer_redis"], {}, "task is required"), (["consumer_redis", "object_create"], {"broker_settings": {"config_redis_url_queue": None}}, "config_redis_url_queue is not set"), (["consumer_redis", "object_create"], {"postgres_url": None}, "config_postgres_url_master is not set")):
            with self.subTest(argv=argv, changes=changes), patch("function.consumer.func_consumer_task_run") as consumer_run, patch("sys.argv", argv), self.assertRaisesRegex(SystemExit, message):
                func_consumer_script_run(**(args | changes))
            consumer_run.assert_not_called()


class QueueChannelDispatchTests(unittest.IsolatedAsyncioTestCase):
    async def test_update_message_reaches_func_postgres_update_with_its_owner(self):
        context = {"client_postgres_dict": {"master": object()}, "cache_postgres_schema_dict": {"master": {}}, "client_password_hasher": None, "cache_column_regex": {"master": {"post": {"title": ["^.{1,9}$", "short title"]}}}}
        with patch("function.consumer.func_postgres_update", new=AsyncMock(return_value="ok")) as update:
            result = await func_consumer_object_update(payload={"table": "post", "obj_list": [{"id": 1}], "created_by_id": 7}, context=context)
        self.assertEqual(result, "ok")
        self.assertEqual((update.await_args.kwargs["table"], update.await_args.kwargs["created_by_id"], update.await_args.kwargs["ownership_column"]), ("post", 7, "created_by_id"))
        self.assertEqual(update.await_args.kwargs["column_regex"], {"title": ["^.{1,9}$", "short title"]}, "the job's table's format rules")


class QueueValueTests(unittest.TestCase):
    def test_postgres_is_not_a_queue_value_on_the_object_routes(self):
        """A single create or update queued on Postgres only adds writes: ?queue= takes the brokers, the Postgres queue is for a project's own jobs."""
        import config
        self.assertNotIn("postgres", config.config_queue_brokers)


class QueueChannelConnectionTests(unittest.IsolatedAsyncioTestCase):
    def context(self):
        import asyncio
        return {"client_postgres_dict": {"master": "master-pool"}, "cache_postgres_schema_dict": {"master": {}}, "postgres_url_dict": {"master": "postgresql://m", "telemetry": "postgresql://t"},
                "lock_postgres_open": asyncio.Lock(), "client_password_hasher": None, "cache_column_regex": {}, "buffer_postgres_create": {}, "config_buffer_rows_max": 10, "config_postgres_table_rule": {"telemetry": {"reading": {"buffer_limit": 500}}}}

    async def test_a_job_writes_to_the_database_its_request_used(self):
        from function import func_consumer_object_create
        context = self.context()
        with patch("function.consumer.func_client_postgres", new=AsyncMock(return_value="telemetry-pool")) as open_pool, patch("function.consumer.func_postgres_schema_read", new=AsyncMock(return_value={"reading": {}})), patch("function.consumer.func_postgres_create", new=AsyncMock(return_value="created")) as create:
            for _ in range(2): await func_consumer_object_create(payload={"table": "reading", "obj_list": [{"value": 1}], "connection": "telemetry"}, context=context)
            await func_consumer_object_create(payload={"table": "post", "obj_list": [{"title": "x"}]}, context=context)
        open_pool.assert_awaited_once_with(dsn="postgresql://t", min_size=1, max_size=5)    # opened on the first job, reused after
        self.assertEqual([(c.kwargs["client_postgres"], c.kwargs["connection"]) for c in create.await_args_list], [("telemetry-pool", "telemetry"), ("telemetry-pool", "telemetry"), ("master-pool", "master")])

    async def test_an_unknown_database_fails_the_job(self):
        from function import func_consumer_object_create
        with self.assertRaisesRegex(Exception, "connection 'gone' not found: set config_postgres_url_gone"):
            await func_consumer_object_create(payload={"table": "reading", "obj_list": [{"value": 1}], "connection": "gone"}, context=self.context())
