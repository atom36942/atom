"""Webhooks end to end: admin create, send in the caller's transaction, signed delivery, retry, failure, skips.

Same real-app boot as test_http.py (support.AppTestCase), against a throwaway database. Deliveries go to an
httpx.MockTransport, and the URL check is patched where a test needs a local URL, so nothing leaves the machine.
"""
import asyncio
import hashlib
import hmac
from unittest.mock import AsyncMock
from unittest.mock import patch

import asyncpg
import httpx
import orjson

import function.webhook as webhook
from tests.integration.support import AppTestCase
from tests.integration.support import fetch
from tests.integration.support import requires_postgres

URL = "https://partner.test/hook"
ADDRESS = "93.184.215.14"    # the address the URL check passed: the delivery connects to it, with the URL's host name
SECRET = webhook.func_webhook_secret_create()    # made per run: no secret-shaped string in the repo


@requires_postgres
class WebhookTests(AppTestCase):
    @classmethod
    def setUpClass(cls):
        cls.db_name, cls.url = cls.database_create()
        cls.app_boot()
        cls.admin = cls.bearer_login()
        cls.alice = cls.bearer_login(username="alice", password="alice-pass", role=5)

    def setUp(self):
        fetch(self.url, "DELETE FROM queue_job WHERE task = 'webhook_deliver'")
        fetch(self.url, "DELETE FROM webhook")
        self.requests = []
        self.answer = 200

    def message(self, response, status=200):
        self.assertEqual(response.status_code, status, response.text)
        return response.json()["message"]

    def webhook_add(self, events, is_active=True, url=URL):
        return fetch(self.url, "INSERT INTO webhook (created_by_id, url, events, secret, is_active) VALUES (1, $1, $2, $3, $4) RETURNING id", url, events, SECRET, is_active)[0]["id"]

    def jobs(self):
        return fetch(self.url, "SELECT payload, status, attempt, error FROM queue_job WHERE task = 'webhook_deliver' ORDER BY id")

    def run_async(self, steps, pool_max=3):
        async def run():
            pool = await asyncpg.create_pool(self.url, min_size=1, max_size=pool_max)
            def receive(request):
                self.requests.append(request)
                return httpx.Response(self.answer)
            http = httpx.AsyncClient(transport=httpx.MockTransport(receive))
            try: return await steps(pool, http)
            finally:
                await http.aclose()
                await pool.close()
        return asyncio.run(run())

    def take(self, pool, http, retry_max=3):
        async def run(payload, conn):
            try: await webhook.func_webhook_deliver(client_postgres=conn, client_http=http, payload=payload, timeout_sec=5)
            except Exception as e: return e
        return webhook.func_queue_postgres_job_take(client_postgres=pool, task="webhook_deliver", run=run, retry_max=retry_max, retry_wait_sec=60)

    def test_admin_creates_a_webhook_and_sees_its_secret_once(self):
        with patch.object(webhook, "func_webhook_url_check", AsyncMock(return_value=ADDRESS)):
            created = self.message(self.client.post("/admin/webhook-create", json={"url": URL, "events": ["shipment.delivered", "shipment.delivered"]}, headers=self.admin))
        self.assertTrue(created["secret"].startswith("whsec_"))
        self.assertEqual((created["events"], created["is_active"]), (["shipment.delivered"], True))
        [row] = self.message(self.client.get("/admin/object-read", params={"table": "webhook"}, headers=self.admin))["obj_list"]
        self.assertNotIn("secret", row)
        self.assertIn("https", self.message(self.client.post("/admin/webhook-create", json={"url": "http://partner.test/hook", "events": ["a"]}, headers=self.admin), 400))
        self.assertIn("invalid webhook event", self.message(self.client.post("/admin/webhook-create", json={"url": URL, "events": ["Bad Event"]}, headers=self.admin), 400))
        self.assertEqual(self.client.post("/admin/webhook-create", json={"url": URL, "events": ["a"]}, headers=self.alice).status_code, 403)
        self.assertEqual(self.client.post("/my/object-create", params={"table": "webhook"}, json={"url": URL, "events": ["a"], "secret": "x"}, headers=self.alice).status_code, 403)

    def test_send_queues_one_delivery_per_active_subscriber_and_delivers_it_signed(self):
        self.webhook_add(["shipment.delivered", "shipment.created"])
        self.webhook_add(["shipment.created"])
        self.webhook_add(["shipment.delivered"], is_active=False)
        async def steps(pool, http):
            queued = await webhook.func_webhook_send(client_postgres=pool, event="shipment.delivered", data={"shipment_id": 881})
            with patch.object(webhook, "func_webhook_url_check", AsyncMock(return_value=ADDRESS)): outcome = await self.take(pool, http)
            return queued, outcome
        self.assertEqual(self.run_async(steps), (1, "done"))
        self.assertEqual(self.jobs(), [])
        [request] = self.requests
        self.assertEqual((str(request.url), request.headers["host"]), (URL, "partner.test"))
        body = orjson.loads(request.content)
        self.assertEqual((body["type"], body["data"]), ("shipment.delivered", {"shipment_id": 881}))
        self.assertTrue(request.headers["webhook-id"].startswith("msg_"))
        expected = webhook.func_webhook_sign(secret=SECRET, message_id=request.headers["webhook-id"], timestamp=int(request.headers["webhook-timestamp"]), body=request.content)
        self.assertEqual(request.headers["webhook-signature"], expected)

    def test_a_failing_receiver_is_retried_then_kept_as_failed_with_its_error(self):
        self.webhook_add(["task.closed"])
        self.answer = 500
        async def steps(pool, http):
            await webhook.func_webhook_send(client_postgres=pool, event="task.closed", data={})
            with patch.object(webhook, "func_webhook_url_check", AsyncMock(return_value=ADDRESS)):
                first = await self.take(pool, http, retry_max=1)
                await pool.execute("UPDATE queue_job SET run_at = now() WHERE task = 'webhook_deliver'")
                second = await self.take(pool, http, retry_max=1)
            return first, second
        self.assertEqual(self.run_async(steps), ("retry", "failed"))
        [job] = self.jobs()
        self.assertEqual((job["status"], job["attempt"], job["error"]), (2, 2, "Exception: webhook answered 500"))
        self.assertEqual(len({r.headers["webhook-id"] for r in self.requests}), 1)    # a retry keeps its id, so the receiver can drop a duplicate

    def test_the_delivery_loops_deliver_on_a_one_connection_pool(self):
        self.webhook_add(["task.closed"])
        async def steps(pool, http):
            for n in range(3): await webhook.func_webhook_send(client_postgres=pool, event="task.closed", data={"n": n})
            with patch.object(webhook, "func_webhook_url_check", AsyncMock(return_value=ADDRESS)), patch.object(webhook, "func_webhook_client", lambda: http):
                task = asyncio.create_task(webhook.func_webhook_deliver_periodic_task(client_postgres=pool, runtime_error_count={}, poll_sec=0.05))
                try:
                    for _ in range(200):    # before 34.0.0's fix a delivery waited forever for a second connection
                        if len(self.requests) >= 3: break
                        await asyncio.sleep(0.05)
                    return await pool.fetchval("SELECT count(*) FROM queue_job WHERE task = 'webhook_deliver'")
                finally:
                    task.cancel()
                    await asyncio.gather(task, return_exceptions=True)
        self.assertEqual(self.run_async(steps, pool_max=1), 0)

    def test_rollback_queues_nothing(self):
        self.webhook_add(["task.closed"])
        async def steps(pool, http):
            async with pool.acquire() as conn:
                try:
                    async with conn.transaction():
                        self.assertEqual(await webhook.func_webhook_send(client_postgres=conn, event="task.closed", data={}), 1)
                        raise RuntimeError("the change failed")
                except RuntimeError: pass
        self.run_async(steps)
        self.assertEqual(self.jobs(), [])

    def test_a_webhook_turned_off_after_sending_is_skipped_and_a_private_url_is_refused(self):
        off = self.webhook_add(["a"])
        self.webhook_add(["b"], url="https://127.0.0.1/hook")
        async def steps(pool, http):
            await webhook.func_webhook_send(client_postgres=pool, event="a", data={})
            await pool.execute("UPDATE webhook SET is_active = false WHERE id = $1", off)
            skipped = await self.take(pool, http)
            await webhook.func_webhook_send(client_postgres=pool, event="b", data={})
            refused = await self.take(pool, http)
            return skipped, refused
        self.assertEqual(self.run_async(steps), ("done", "retry"))
        self.assertEqual(self.requests, [])
        self.assertIn("not public", self.jobs()[0]["error"])

    def test_incoming_webhook_is_verified_before_the_route_and_the_route_still_reads_the_body(self):
        route = self.app.state.config_api["POST /public/object-create"]
        saved = dict(route)
        route["webhook_verify"] = {"scheme": "github", "secret": "config_webhook_secret_test"}    # a project sets this in config_extend.py
        route["rate_limit"] = {"mode": "inmemory", "limit": 1000, "window_sec": 60}
        self.app.state.config_webhook_secret_test = "partner-secret"
        try:
            body = orjson.dumps({"title": "from partner"})
            sign = lambda secret, content: "sha256=" + hmac.new(secret.encode(), content, hashlib.sha256).hexdigest()
            post = lambda headers, content=body: self.client.post("/public/object-create", params={"table": "test"}, content=content, headers={"content-type": "application/json", **headers})
            self.message(post({"X-Hub-Signature-256": sign("partner-secret", body)}))
            self.assertEqual(fetch(self.url, "SELECT count(*) AS n FROM test WHERE title = 'from partner'"), [{"n": 1}])
            for label, headers, content in (("no signature", {}, body), ("wrong secret", {"X-Hub-Signature-256": sign("guess", body)}, body), ("changed body", {"X-Hub-Signature-256": sign("partner-secret", body)}, body.replace(b"partner", b"hacker"))):
                with self.subTest(label): self.assertIn("webhook signature invalid", self.message(post(headers, content), 401))
            del self.app.state.config_webhook_secret_test
            self.assertIn("webhook secret not set", self.message(post({"X-Hub-Signature-256": sign("partner-secret", body)}), 500))
        finally:
            route.clear()
            route.update(saved)
