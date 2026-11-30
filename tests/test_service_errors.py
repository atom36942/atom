"""Configuration failures precede service calls; failed deliveries never look successful."""
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock
from unittest.mock import MagicMock

import httpx

from function import func_auth_login_password
from function import func_auth_signup_password
from function import func_user_read_single
from function import func_postgres_query_ai
from function import func_otp_send_email
from function import func_otp_send_mobile
from tests.support import database
from tests.test_errors import status_of


class ServiceErrorTests(unittest.IsolatedAsyncioTestCase):
    async def test_missing_hasher_is_configuration_error_before_database_access(self):
        pool, conn = database()
        for operation, args in [
            (func_auth_login_password, dict(field="username", value="alice", password="x", role=2)),
            (func_auth_signup_password, dict(username="alice", password="x", role=2, config_signup_allowed_roles=[2])),
        ]:
            with self.subTest(operation=operation.__name__):
                with self.assertRaisesRegex(Exception, "password hasher client not initialized") as caught:
                    await operation(client_postgres=pool, client_password_hasher=None, **args)
                self.assertEqual(caught.exception.status_code, 500)
                conn.fetch.assert_not_awaited()
                pool.acquire.assert_not_called()

    async def test_missing_database_precedes_ai_client_and_profile_read(self):
        for operation, args in [
            (func_user_read_single, dict(user_id=7)),
            (func_postgres_query_ai, dict(model="test-model", client_ai=None,
                cache_postgres_schema={}, config_query_runner_rows_max=10, ai="openai", question="x")),
        ]:
            with self.subTest(operation=operation.__name__):
                with self.assertRaisesRegex(Exception, "postgres client not initialized") as caught:
                    await operation(client_postgres=None, **args)
                self.assertEqual(caught.exception.status_code, 500)

    async def test_missing_delivery_keys_prevent_network_calls(self):
        for operation, args, state, message in [
            (func_otp_send_email, dict(service="resend", sender="a", email="b", otp=123456),
             SimpleNamespace(config_resend_key=None), "resend API key not configured"),
            (func_otp_send_mobile, dict(service="fast2sms", mobile="123", otp=123456),
             SimpleNamespace(config_fast2sms_key=None), "fast2sms API key not configured"),
        ]:
            with self.subTest(service=args["service"]):
                state.client_http = MagicMock(post=AsyncMock(), get=AsyncMock())
                with self.assertRaisesRegex(Exception, message) as caught:
                    await operation(app_state=state, **args)
                self.assertEqual(caught.exception.status_code, 500)
                state.client_http.post.assert_not_called()
                state.client_http.get.assert_not_called()

    async def test_delivery_failures_are_502_without_provider_body(self):
        cases = [
            (func_otp_send_email, dict(service="resend", sender="a", email="b", otp=123456),
             SimpleNamespace(config_resend_key="key", config_resend_url="https://service.test"),
             "post", httpx.Response(401, text="private provider details")),
            (func_otp_send_mobile, dict(service="fast2sms", mobile="123", otp=123456),
             SimpleNamespace(config_fast2sms_key="key", config_fast2sms_url="https://service.test"),
             "post", httpx.Response(503, text="private provider details")),
            (func_otp_send_mobile, dict(service="fast2sms", mobile="123", otp=123456),
             SimpleNamespace(config_fast2sms_key="key", config_fast2sms_url="https://service.test"),
             "post", httpx.Response(200, json={"return": False})),
        ]
        for operation, args, state, method, response in cases:
            with self.subTest(service=args["service"], status=response.status_code):
                state.client_http = MagicMock(**{method: AsyncMock(return_value=response)})    # the app's shared HTTP client
                with self.assertRaises(Exception) as caught:
                    await operation(app_state=state, **args)
                status, body = await status_of(caught.exception)
                self.assertEqual(status, 502)
                self.assertNotIn("private provider details", body["message"])

    async def test_fast2sms_key_and_code_stay_out_of_the_url(self):
        state = SimpleNamespace(config_fast2sms_key="secret-key", config_fast2sms_url="https://service.test/dev/bulkV2", client_http=MagicMock(post=AsyncMock(return_value=httpx.Response(200, json={"return": True}))))
        await func_otp_send_mobile(app_state=state, service="fast2sms", mobile="9999999999", otp=123456)
        args, kwargs = state.client_http.post.await_args
        self.assertEqual((args, kwargs["headers"], kwargs["json"]), (("https://service.test/dev/bulkV2",), {"authorization": "secret-key"}, {"route": "otp", "variables_values": "123456", "numbers": "9999999999"}))
        self.assertNotIn("params", kwargs)

    async def test_otp_send_uses_only_settings_and_limits_each_recipient(self):
        from function import func_otp_send
        pool, conn = database()
        pool.fetchval = AsyncMock(return_value=0)
        sns = SimpleNamespace(publish=AsyncMock())
        state = SimpleNamespace(client_sns=sns, client_ses=None, config_otp_email_sender=None, config_sns_otp_template=None, config_otp_send_per_hour_max=2, config_otp_length=6)
        for args, message in ((dict(service="ses", email="a@b.test"), "config_otp_email_sender not configured"), (dict(service="sns", mobile="+911234567890", is_sns_template=True), "config_sns_otp_template not configured")):
            with self.subTest(message=message), self.assertRaisesRegex(Exception, message) as caught:
                await func_otp_send(app_state=state, client_postgres=pool, **args)
            self.assertEqual(caught.exception.status_code, 500)
        pool.fetchval.assert_not_awaited()    # not configured: answered before the database
        state.config_sns_otp_template = {"message": "Code {otp} for Atom", "template_id": "t", "entity_id": "e", "sender_id": "ATOM"}
        await func_otp_send(app_state=state, client_postgres=pool, service="sns", mobile=" +911234567890 ", is_sns_template=True)
        self.assertRegex(sns.publish.await_args.kwargs["Message"], r"^Code \d{6} for Atom$")
        self.assertEqual(sns.publish.await_args.kwargs["MessageAttributes"]["AWS.SNS.SMS.SenderID"]["StringValue"], "ATOM")
        self.assertEqual(pool.fetchval.await_args.args[1:], ("+911234567890",))    # counted by the stored (trimmed) recipient
        pool.fetchval.return_value = 2
        sns.publish.reset_mock()
        with self.assertRaisesRegex(Exception, "too many codes") as caught:
            await func_otp_send(app_state=state, client_postgres=pool, service="sns", mobile="+911234567890")
        self.assertEqual(caught.exception.status_code, 429)
        sns.publish.assert_not_awaited()

    async def test_programming_errors_are_generic_500(self):
        for error in (AttributeError("private state"), KeyError("private field"), TypeError("private type"), IndexError("private"), OSError("/srv/private/path"), RuntimeError("private"), ZeroDivisionError("private"), UnicodeDecodeError("utf-8", b"\xff", 0, 1, "private")):
            with self.subTest(error=type(error).__name__):
                self.assertEqual(await status_of(error), (500, {"status": 0, "message": "internal server error"}))

    async def test_client_messages_stay_400_and_timeouts_are_503(self):
        self.assertEqual(await status_of(Exception("title required")), (400, {"status": 0, "message": "title required"}))
        self.assertEqual(await status_of(ValueError("invalid boolean query value")), (400, {"status": 0, "message": "invalid boolean query value"}))
        for error in (TimeoutError(), ConnectionError("host unreachable")):
            with self.subTest(error=type(error).__name__): self.assertEqual(await status_of(error), (503, {"status": 0, "message": "service unavailable"}))
