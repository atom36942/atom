"""func_memory_report sizes Atom's in-memory data without exposing values; func_memory_trace starts and stops allocation tracing."""
import asyncio
import json
import os
import subprocess
import sys
import tempfile
import tracemalloc
import unittest
from unittest.mock import patch

import httpx

from starlette.datastructures import State

from function.memory import func_memory_deep_size
from function.memory import func_memory_code_source
from function.memory import func_memory_history_periodic_task
from function.memory import func_memory_report
from function.memory import func_memory_trace
from function.client import func_client_http

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
OPTIONAL_SDKS = ("aiobotocore", "botocore", "openai", "anthropic", "google.genai", "aiokafka", "celery", "aio_pika", "pymongo", "clickhouse_connect", "aioodbc", "pyodbc", "redis", "asyncssh", "azure", "sentry_sdk")    # imported only by the client or feature that is configured
STARTUP_PROBE = """
import gc, json, sys
import main
imported = [name for name in sys.argv[1:] if name in sys.modules]
from fastapi.testclient import TestClient
with TestClient(main.app):
    print(json.dumps({"after_import": imported, "after_startup": [name for name in sys.argv[1:] if name in sys.modules], "frozen": gc.get_freeze_count(), "http_transport": main.app.state.client_http._transport.transport}))
"""


class MemoryTests(unittest.TestCase):
    def state(self):
        state = State()
        state.cache_api_response = {f"key{i}": {"data": b"x" * 100, "expire_at": 1} for i in range(200)}
        state.cache_users_role = {1: 1}
        state.config_token_secret_key = "secret value"
        state.func_something = len
        state.client_postgres_dict = {"master": object(), "replica": object()}
        return state

    def test_deep_size_counts_contents_once_and_stops_at_the_limit(self):
        shared = "x" * 1000
        size = lambda obj, **kw: asyncio.run(func_memory_deep_size(obj=obj, **kw))
        self.assertLess(size([shared, shared])[0], size([shared, "y" * 1000])[0])
        self.assertGreater(size({"a": [1, 2, {"b": "c" * 500}]})[0], 500)
        self.assertEqual(size([[1], [2], [3]], max_objects=2)[1], True)

    def test_report_sizes_app_state_without_values(self):
        report = asyncio.run(func_memory_report(app_state=self.state()))
        items = {item["name"]: item for item in report["app_state"]}
        self.assertEqual(items["cache_api_response"]["entries"], 200)
        self.assertGreater(items["cache_api_response"]["bytes"], 200 * 100)
        self.assertEqual(report["app_state"][0]["name"], "cache_api_response")    # biggest first
        self.assertNotIn("func_something", items)
        self.assertEqual(items["config_* (all settings)"]["entries"], 1)
        self.assertNotIn("client_postgres_dict", items)    # clients are skipped; the monitor app view lists them
        self.assertNotIn("secret value", str(report))
        self.assertGreater(report["process"]["rss_bytes"], 0)
        self.assertGreater(report["system"]["total_bytes"], report["system"]["available_bytes"])
        self.assertEqual(report["trace"], {"is_tracing": False})
        self.assertIn("function", {o["type"] for o in report["objects"]["top"]})
        self.assertTrue(report["objects"]["gc"])
        self.assertGreaterEqual(report["objects"]["tracked"], report["objects"]["frozen"])
        self.assertEqual(report["history"], [])    # no history task in this test

    def test_history_records_ram_every_interval_and_keeps_the_last_points(self):
        state = self.state()
        async def run():
            task = asyncio.create_task(func_memory_history_periodic_task(app_state=state, interval_sec=0.01, max_points=3))
            await asyncio.sleep(0.1)
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
            return list(state.runtime_memory_history)
        points = asyncio.run(run())
        self.assertEqual(len(points), 3, "only the last max_points are kept")
        self.assertTrue(all(isinstance(t, int) and rss > 0 for t, rss in points))

    def test_code_source_tells_atom_project_and_packages_apart(self):
        root = "/srv/app"
        source = lambda path: func_memory_code_source(filename=path, root=root)
        self.assertEqual(source("/srv/app/function/auth.py"), "atom")
        self.assertEqual(source("/srv/app/function_extend/billing.py"), "project")
        self.assertEqual(source("/srv/app/config_extend.py"), "project")
        self.assertIsNone(source("/srv/app/venv/lib/python3.14/site-packages/fastapi/routing.py"))
        self.assertIsNone(source("/usr/lib/python3.14/json/__init__.py"))
        self.assertIsNone(source(None))

    def test_report_lets_other_requests_run_while_it_builds(self):
        state = self.state()
        state.cache_big = {i: [i] * 5 for i in range(30000)}
        async def run():
            ticks = 0
            async def other_request():
                nonlocal ticks
                while True:
                    ticks += 1
                    await asyncio.sleep(0)
            task = asyncio.create_task(other_request())
            report = await func_memory_report(app_state=state, yield_every=1000)
            task.cancel()
            return ticks, report
        ticks, report = asyncio.run(run())
        self.assertGreater(ticks, 10)    # the other task ran many times during one report
        self.assertEqual(next(item for item in report["app_state"] if item["name"] == "cache_big")["entries"], 30000)

    def test_trace_starts_reports_and_stops(self):
        state = self.state()
        async def run():
            started = func_memory_trace(app_state=state, action="start", duration_sec=60)
            held = [bytearray(2000) for _ in range(200)]
            trace = (await func_memory_report(app_state=state))["trace"]
            stopped = func_memory_trace(app_state=state, action="stop")
            return started, trace, stopped, len(held)
        started, trace, stopped, _ = asyncio.run(run())
        self.assertTrue(started["is_tracing"])
        self.assertTrue(trace["is_tracing"])
        self.assertTrue(any(line["file"] == "tests/test_memory.py" and line["source"] == "atom" for line in trace["top"]))    # paths relative to the project root
        self.assertTrue(all(line["source"] in ("atom", "project", "package") for line in trace["top"]))
        self.assertEqual(stopped, {"is_tracing": False, "stops_at": None})
        self.assertFalse(tracemalloc.is_tracing())
        with self.assertRaisesRegex(Exception, "invalid action"): func_memory_trace(app_state=state, action="later")

    def test_startup_imports_no_unconfigured_sdk_and_freezes_its_objects(self):
        with tempfile.TemporaryDirectory() as workdir:    # no .env: only the test secret is set
            env = {key: value for key, value in os.environ.items() if not key.lower().startswith("config_")} | {"config_token_secret_key": "atom-memory-test-secret-key-at-least-32-bytes", "PYTHONPATH": ROOT}
            done = subprocess.run([sys.executable, "-c", STARTUP_PROBE, *OPTIONAL_SDKS], capture_output=True, text=True, timeout=60, cwd=workdir, env=env, check=False)
        self.assertEqual(done.returncode, 0, done.stderr[-2000:])
        result = json.loads(done.stdout.strip().splitlines()[-1])
        self.assertEqual(result["after_import"], [])
        self.assertEqual(result["after_startup"], [])
        self.assertGreater(result["frozen"], 10000)    # main.py's gc.freeze after startup
        self.assertIsNone(result["http_transport"])    # client_http loads its CA bundle on its first request

    def test_http_client_makes_its_transport_once_on_first_request(self):
        made = []
        def transport():
            made.append(httpx.MockTransport(lambda request: httpx.Response(200, text=request.url.path)))
            return made[-1]
        async def run():
            with patch.object(httpx, "AsyncHTTPTransport", transport):
                client = func_client_http()
                self.assertEqual(made, [])
                answers = await asyncio.gather(client.get("https://example.test/a"), client.get("https://example.test/b"))
                await client.aclose()
            return [answer.text for answer in answers]
        self.assertEqual(asyncio.run(run()), ["/a", "/b"])
        self.assertEqual(len(made), 1)
