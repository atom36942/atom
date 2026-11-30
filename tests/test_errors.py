"""HTTP status codes from func_api_error, middleware checks, and known infrastructure failures."""
import io
import inspect
import unittest
from unittest.mock import patch
from contextlib import redirect_stderr
import asyncpg
import httpx
import jwt
import orjson
import redis.exceptions

from function import func_api_error
from function import func_middleware_api_response_error
from function import func_middleware_active_check
from function import func_middleware_ratelimiter_check
from function import func_middleware_role_check
from function import func_middleware_auth_check
from function import func_middleware_user_status_check
from function import func_auth_signup_role_check
from function import func_token_decode
from function import func_postgres_query_runner_read
from function import func_producer_send
from function import func_consumer_broker_run


async def status_of(error):
    message, response = func_middleware_api_response_error(exception=error, is_traceback=False, sentry_dsn=None)
    return response.status_code, orjson.loads(response.body)


class BrokerConfigTests(unittest.TestCase):
    def test_consumer_without_its_broker_url_stops_with_the_setting_to_add(self):
        settings = {"config_redis_url_queue": None, "config_rabbitmq_url": None, "config_kafka_url": None, "config_celery_url": None}
        for broker, key in (("redis", "config_redis_url_queue"), ("rabbitmq", "config_rabbitmq_url"), ("kafka", "config_kafka_url"), ("celery", "config_celery_url")):
            with self.subTest(broker=broker), self.assertRaisesRegex(Exception, f"{broker} consumer needs {key}: set it in .env"):
                func_consumer_broker_run(broker=broker, task="c", broker_settings=settings, setup_callback=None, execute_callback=None)
        with self.assertRaisesRegex(Exception, "invalid broker: sqs"):
            func_consumer_broker_run(broker="sqs", task="c", broker_settings=settings, setup_callback=None, execute_callback=None)


class ErrorStatusTests(unittest.IsolatedAsyncioTestCase):
    async def raised(self, call):
        try:
            result = call()
            if inspect.isawaitable(result): await result    # the middleware checks are sync or async
        except Exception as error:
            return await status_of(error)
        self.fail("expected an exception")

    async def test_plain_exceptions_stay_400_with_the_same_envelope(self):
        self.assertEqual(await status_of(Exception("invalid limit")), (400, {"status": 0, "message": "invalid limit"}))

    async def test_the_printed_error_names_its_request(self):
        printed = io.StringIO()
        with redirect_stderr(printed): func_middleware_api_response_error(exception=Exception("invalid limit"), is_traceback=True, sentry_dsn=None, request_id="3f2a9c1b7d4e6f80")
        self.assertEqual(printed.getvalue().strip(), "400 Exception: invalid limit (request 3f2a9c1b7d4e6f80)")

    async def test_func_api_error_sets_status_and_keeps_message(self):
        error = func_api_error(message="access denied", status_code=403)
        self.assertIsInstance(error, Exception)
        self.assertEqual(await status_of(error), (403, {"status": 0, "message": "access denied"}))

    async def test_middleware_checks_return_their_http_status(self):
        role = dict(client_postgres=None, client_redis=None, cache_users_role={}, config_redis_cache_ttl_sec=60)
        user_state = dict(client_postgres=None, client_redis=None, cache_users={}, config_redis_cache_ttl_sec=60)
        limiter = {"cache_ratelimiter": {}, "client_redis": None, "api_id": 201, "identifier": "7"}
        for label, coro, expected in [
            ("disabled endpoint", lambda: func_middleware_active_check(is_active=False), 404),
            ("missing credential", lambda: func_middleware_auth_check(user_dict={}, api_route="GET /my/x", auth=["jwt"]), 401),
            ("refresh token on access route", lambda: func_middleware_auth_check(user_dict={"_token_type": "refresh"}, api_route="GET /my/x", auth=["jwt"]), 401),
            ("wrong role", lambda: func_middleware_role_check(user_dict={"id": 7, "role": 9}, user_check_role={"mode": "token", "roles": [1]}, **role), 403),
            ("role claim not in token", lambda: func_middleware_role_check(user_dict={"id": 7}, user_check_role={"mode": "token", "roles": [1]}, **role), 500),
            ("deactivated user", lambda: func_middleware_user_status_check(user_dict={"id": 7, "deactivated_at": "2026-01-01"}, user_check={"mode": "token"}, column="deactivated_at", **user_state), 403),
            ("redis limiter without redis", lambda: func_middleware_ratelimiter_check(rate_limit={"mode": "redis", "limit": 1, "window_sec": 60}, **limiter), 500),
        ]:
            with self.subTest(label):
                self.assertEqual((await self.raised(coro))[0], expected)

    async def test_missing_clients_are_server_errors(self):
        for label, coro in [
            ("postgres", lambda: func_postgres_query_runner_read(client_postgres=None, config_query_runner_rows_max=10, sql="SELECT 1")),
            ("redis queue", lambda: func_producer_send(broker="redis", client_celery_producer=None, client_kafka_producer=None,
                                                  client_rabbitmq_producer=None, client_redis_producer=None, task="c", payload={})),
        ]:
            with self.subTest(label):
                status, body = await self.raised(coro)
                self.assertEqual(status, 500)
                self.assertRegex(body["message"], "not initialized")

    async def test_rate_limit_returns_429_after_the_limit(self):
        args = dict(client_redis=None, rate_limit={"mode": "inmemory", "limit": 1, "window_sec": 60}, api_id=201, identifier="7", cache_ratelimiter={})
        await func_middleware_ratelimiter_check(**args)
        self.assertEqual((await self.raised(lambda: func_middleware_ratelimiter_check(**args)))[0], 429)
        await func_middleware_ratelimiter_check(**{**args, "api_id": 202})    # another entry (another method of the path) counts on its own

    async def test_in_memory_rate_limiter_stays_bounded_between_sweeps(self):
        import function.middleware as middleware
        cache = {}
        with patch.object(middleware, "RATELIMITER_INMEMORY_KEY_MAX", 100):
            for n in range(250): await func_middleware_ratelimiter_check(client_redis=None, rate_limit={"mode": "inmemory", "limit": 5, "window_sec": 60}, api_id=201, identifier=str(n), cache_ratelimiter=cache)
        self.assertLessEqual(len(cache), 100)
        self.assertIn("ratelimiter:201:249", cache)    # the newest caller is counted

    async def test_signup_policy_denials_are_403(self):
        for allowed in ([], [5]):
            with self.subTest(allowed=allowed):
                try:
                    func_auth_signup_role_check(role=1, config_signup_allowed_roles=allowed)
                except Exception as error:
                    self.assertEqual((await status_of(error))[0], 403)
                else:
                    self.fail("expected an exception")

    async def test_bad_or_expired_tokens_are_401(self):
        expired = jwt.encode({"exp": 1, "data": "{}", "type": "access"}, "k" * 32)
        wrong_signature = jwt.encode({"data": "{}", "type": "access"}, "x" * 32)
        for token, message in [("not-a-jwt", "authentication token malformed"),
                               (expired, "authentication token expired"),
                               (wrong_signature, "authentication token signature invalid")]:
            with self.subTest(token=token[:12]):
                status, body = await self.raised(lambda token=token: func_token_decode(headers={"Authorization": f"Bearer {token}"}, config_token_secret_key="k" * 32))
                self.assertEqual((status, body), (401, {"status": 0, "message": message}))

    async def test_other_token_validation_errors_keep_generic_401(self):
        self.assertEqual(await status_of(jwt.InvalidAudienceError("details")),
                         (401, {"status": 0, "message": "authentication token invalid"}))

    async def test_infrastructure_failures_are_server_side_statuses(self):
        request = httpx.Request("GET", "https://service.test")
        for error, expected in [
            (asyncpg.exceptions.DeadlockDetectedError("deadlock"), 409), (asyncpg.exceptions.SerializationError("conflict"), 409),
            (asyncpg.exceptions.ConnectionDoesNotExistError("closed"), 503), (asyncpg.exceptions.TooManyConnectionsError("full"), 503),
            (asyncpg.exceptions.InterfaceError("pool closed"), 503), (ConnectionRefusedError("refused"), 503), (TimeoutError(), 503),
            (redis.exceptions.ConnectionError("down"), 503), (redis.exceptions.ResponseError("bad command"), 500),
            (httpx.ConnectError("down", request=request), 502),
            (httpx.HTTPStatusError("bad", request=request, response=httpx.Response(503, request=request)), 502),
            (asyncpg.exceptions.UniqueViolationError("duplicate"), 400), (asyncpg.PostgresError("syntax"), 400),
        ]:
            with self.subTest(error=type(error).__name__):
                self.assertEqual((await status_of(error))[0], expected)
