"""The one shared helper behind each repeated rule: bool text, client guard, identifier check, paging tail, connection and transaction, row count, constraint names, error table, removed settings, config_api format, AI client, read SQL, producers, blob delete, email providers."""
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock
from unittest.mock import patch
import asyncpg
from function import func_ai_client
from function import func_blob_objects_delete
from function import func_request_bool_parse
from function import func_config_api_route_check
from function import func_config_int_check
from function import func_config_removed_check
from function import func_client_check
from function import func_email_send
from function import func_middleware_error_rule
from function import func_otp_send_email
from function import func_postgres_page_keys
from function import func_postgres_page_limit_sql
from function import func_postgres_page_tail
from function import func_postgres_conn
from function import func_postgres_identifier_check
from function import func_postgres_relation_parse
from function import func_postgres_row_count
from function import func_postgres_schema_constraint_set
from function import func_postgres_transaction_if
from function import func_producer_send
from function import func_query_runner_is_read_sql
from function.request import PARAM_TYPE
from function.request import PARAM_TYPE_OPENAPI
from tests.support import database


class SharedHelperTests(unittest.IsolatedAsyncioTestCase):
    def test_one_set_of_true_and_false_words(self):
        for text in ("true", "TRUE", " 1 ", "yes", "on", "t", "y", True, 1):
            with self.subTest(text=text): self.assertIs(func_request_bool_parse(value=text), True)
        for text in ("false", "0", "No", "off", "f", "n", False, 0):
            with self.subTest(text=text): self.assertIs(func_request_bool_parse(value=text), False)
        self.assertIs(func_request_bool_parse(value=None, default=False), False)
        for text in ("ok", "", "maybe", 2):
            with self.subTest(text=text), self.assertRaisesRegex(ValueError, "invalid boolean value"): func_request_bool_parse(value=text)

    def test_a_missing_client_is_one_500_message(self):
        client = object()
        self.assertIs(func_client_check(client=client, name="postgres"), client)
        with self.assertRaisesRegex(Exception, "^redis client not initialized$") as caught: func_client_check(client=None, name="redis")
        self.assertEqual(caught.exception.status_code, 500)

    def test_identifiers_are_checked_whole(self):
        self.assertEqual(func_postgres_identifier_check(name="created_by_id"), "created_by_id")
        self.assertEqual(func_postgres_identifier_check(name="Order Total (net)", is_loose=True), "Order Total (net)")
        for name in ("1abc", "a-b", "a;drop", "name\n", ""):
            with self.subTest(name=name), self.assertRaisesRegex(Exception, "invalid identifier"): func_postgres_identifier_check(name=name)
        with self.assertRaisesRegex(Exception, "invalid identifier"): func_postgres_identifier_check(name='a"b', is_loose=True)

    def test_paging_tail_binds_limit_and_offset(self):
        values = ["x"]
        self.assertEqual(func_postgres_page_limit_sql(limit=20, offset=0, values=values), "LIMIT $2")
        self.assertEqual(values, ["x", 21])
        values = []
        self.assertEqual(func_postgres_page_limit_sql(limit=20, offset=40, values=values), "LIMIT $1 OFFSET $2")
        self.assertEqual(values, [21, 40])
        keys = func_postgres_page_keys(order="id desc", columns={"id": {"datatype": "bigint", "is_nullable": "NO"}})
        values = []
        after_sql, tail = func_postgres_page_tail(keys=keys, after='["9"]', page=None, limit=10, values=values, offset_max=1000)
        self.assertEqual((after_sql, tail, values), ('"id" < $1::text::bigint', 'ORDER BY "id" DESC LIMIT $2', ["9", 11]))
        with self.assertRaisesRegex(Exception, "send page or after, not both"): func_postgres_page_tail(keys=keys, after='["9"]', page=2, limit=10, values=[], offset_max=1000)

    async def test_connection_is_the_callers_or_borrowed_and_a_transaction_only_when_needed(self):
        pool, conn = database()
        async with func_postgres_conn(client_postgres=pool) as borrowed: self.assertIs(borrowed, conn)
        pool.acquire.assert_called_once()
        held = object()
        async with func_postgres_conn(client_postgres=None, client_postgres_conn=held) as given: self.assertIs(given, held)
        pool.acquire.assert_called_once()    # the caller's connection is used as it is
        with self.assertRaisesRegex(Exception, "postgres client not initialized"): func_postgres_conn(client_postgres=None)
        async with func_postgres_transaction_if(conn=conn, is_needed=False): pass
        conn.transaction.assert_not_called()
        async with func_postgres_transaction_if(conn=conn, is_needed=True): pass
        conn.transaction.assert_called_once()
        conn.is_in_transaction.return_value = True    # already inside the caller's transaction: no nested one
        async with func_postgres_transaction_if(conn=conn, is_needed=True): pass
        conn.transaction.assert_called_once()

    def test_row_count_and_relation_parts(self):
        self.assertEqual([func_postgres_row_count(status=status) for status in ("DELETE 3", "INSERT 0 5", "UPDATE 0", None, "BEGIN")], [3, 5, 0, 0, 0])
        self.assertEqual(func_postgres_relation_parse(relation=" id , comment, task_id, fetch|2, body,title "), ["id", "comment", "task_id", "fetch|2", "body,title"])

    async def test_a_constraint_is_kept_renamed_or_added(self):
        conn = SimpleNamespace(execute=AsyncMock())
        meta = {"check_t_a_in_1"}
        self.assertFalse(await func_postgres_schema_constraint_set(conn=conn, table="t", name="check_t_a_in_1", old_name="check_t_a_in_1", definition="CHECK (a > 0)", existing_meta=meta))
        conn.execute.assert_not_awaited()
        self.assertFalse(await func_postgres_schema_constraint_set(conn=conn, table="t", name="check_t_b_in_1", old_name="check_t_a_in_1", definition="CHECK (b > 0)", existing_meta=meta))
        self.assertEqual(conn.execute.await_args.args[0], 'ALTER TABLE "t" RENAME CONSTRAINT "check_t_a_in_1" TO "check_t_b_in_1"')
        self.assertEqual(meta, {"check_t_b_in_1"})
        self.assertTrue(await func_postgres_schema_constraint_set(conn=conn, table="t", name="unique_t_c", old_name="unique_t_c", definition='UNIQUE ("c")', existing_meta=meta))
        self.assertEqual(conn.execute.await_args.args[0], 'ALTER TABLE "t" ADD CONSTRAINT "unique_t_c" UNIQUE ("c");')

    def test_error_rules_match_a_subclass_before_its_parent(self):
        self.assertEqual(func_middleware_error_rule(exception=asyncpg.exceptions.DeadlockDetectedError("x")), ("database conflict deadlock detected", 409))
        self.assertEqual(func_middleware_error_rule(exception=asyncpg.exceptions.UndefinedTableError("x")), ("database request failed", None))
        self.assertEqual(func_middleware_error_rule(exception=TimeoutError()), ("service unavailable", 503))
        self.assertIsNone(func_middleware_error_rule(exception=ValueError("plain")))

    def test_int_settings_and_removed_settings(self):
        self.assertEqual(func_config_int_check(value="5", key="k"), 5)
        for value, changes in ((True, {}), ("5", {"is_strict": True}), (0, {}), (11, {"max_value": 10})):
            with self.subTest(value=value), self.assertRaisesRegex(ValueError, "^k must be an integer"): func_config_int_check(value=value, key="k", **changes)
        func_config_removed_check(values={"config_api": {}})
        with self.assertRaisesRegex(ValueError, "config_sql was removed in Atom 9.0.0"): func_config_removed_check(values={"config_sql": {}})
        with self.assertRaisesRegex(ValueError, "config_buffer_limit_task was removed: use control.table.buffer_limit"): func_config_removed_check(values={"config_buffer_limit_task": 10})

    def test_config_api_user_checks_take_only_the_dict_form(self):
        route = lambda cfg: func_config_api_route_check(path="/my/x", cfg={"id": 1, "auth": ["jwt"], **cfg}, is_websocket=False, token_columns=["role", "deleted_at"], webhook_schemes={})
        self.assertEqual(route({"user_check_role": {"mode": "redis", "roles": [2]}, "cache": {"mode": "inmemory", "ttl_sec": 60}}), {"redis": {"user_state"}, "inmemory": ["/my/x cache"]})
        for cfg in ({"user_check_role": ["token", [2]]}, {"user_check_deleted": ["token"]}, {"user_check_role": {"mode": "token"}}):
            with self.subTest(cfg=cfg), self.assertRaisesRegex(Exception, "the list form was removed"): route(cfg)

    def test_ai_client_is_chosen_by_name_with_no_fallback(self):
        state = SimpleNamespace(client_gemini=None, client_openai="openai-client", client_anthropic=None)
        self.assertEqual(func_ai_client(app_state=state, ai="openai"), "openai-client")
        with self.assertRaisesRegex(Exception, "gemini client not initialized") as caught: func_ai_client(app_state=state, ai="gemini")
        self.assertEqual(caught.exception.status_code, 500)
        with self.assertRaisesRegex(Exception, "unknown ai: llama") as caught: func_ai_client(app_state=state, ai="llama")
        self.assertEqual(caught.exception.status_code, 400)

    def test_read_statements_by_first_word(self):
        for sql in ("select 1", " (SELECT 1)", "WITH a AS (SELECT 1) SELECT 1", "explain select 1", "show search_path", "describe t"):
            with self.subTest(sql=sql): self.assertTrue(func_query_runner_is_read_sql(sql=sql))
        for sql in ("insert into t values (1)", "update t set a = 1 where id = 1", "", "selected"):
            with self.subTest(sql=sql): self.assertFalse(func_query_runner_is_read_sql(sql=sql))

    async def test_producer_sends_through_the_brokers_own_client(self):
        redis = SimpleNamespace(lpush=AsyncMock(return_value=1))
        clients = dict(client_celery_producer=None, client_kafka_producer=None, client_rabbitmq_producer=None, client_redis_producer=redis)
        self.assertEqual(await func_producer_send(broker="redis", task="jobs", payload={"a": 1}, **clients), 1)
        self.assertEqual(redis.lpush.await_args.args[0], "jobs")
        with self.assertRaisesRegex(Exception, "kafka producer client not initialized"): await func_producer_send(broker="kafka", task="jobs", payload={}, **clients)
        with self.assertRaisesRegex(Exception, "invalid broker: sqs"): await func_producer_send(broker="sqs", task="jobs", payload={}, **clients)

    async def test_blob_delete_batches_s3_and_raises_its_errors(self):
        s3 = SimpleNamespace(delete_objects=AsyncMock(return_value={}))
        await func_blob_objects_delete(client_s3=s3, client_azure_blob=None, service="s3", objects=[("b1", f"k{i}") for i in range(1001)] + [("b2", "x")])
        self.assertEqual(sorted((call.kwargs["Bucket"], len(call.kwargs["Delete"]["Objects"])) for call in s3.delete_objects.await_args_list), [("b1", 1), ("b1", 1000), ("b2", 1)])
        s3.delete_objects = AsyncMock(return_value={"Errors": [{"Key": "k0"}]})
        with self.assertRaisesRegex(Exception, "S3 delete failed"): await func_blob_objects_delete(client_s3=s3, client_azure_blob=None, service="s3", objects=[("b1", "k0")])
        with self.assertRaisesRegex(Exception, "azure blob client not initialized"): await func_blob_objects_delete(client_s3=s3, client_azure_blob=None, service="azure", objects=[("c", "k")])
        with self.assertRaisesRegex(Exception, "unsupported blob service: gcs"): await func_blob_objects_delete(client_s3=s3, client_azure_blob=None, service="gcs", objects=[])

    async def test_an_otp_email_goes_through_the_email_provider_as_text(self):
        ses = SimpleNamespace(send_email=AsyncMock(return_value={"MessageId": "m1"}))
        state = SimpleNamespace(client_ses=ses)
        self.assertEqual(await func_email_send(app_state=state, service="ses", sender="a@x.test", to=["b@x.test"], subject="s", text="t"), {"id": "m1"})
        self.assertEqual(await func_otp_send_email(app_state=state, service="ses", sender="a@x.test", email="b@x.test", otp=123456), "done")
        self.assertEqual(ses.send_email.await_args.kwargs["Message"]["Body"], {"Text": {"Data": "Your OTP code is 123456."}})
        with self.assertRaisesRegex(Exception, "email service sendgrid not supported"): await func_email_send(app_state=state, service="sendgrid", sender="a", to=[], subject="s", text="t")
        with patch("function.email.EMAIL_SEND", {}), self.assertRaisesRegex(Exception, "not supported"): await func_otp_send_email(app_state=state, service="ses", sender="a", email="b", otp=1)

    def test_every_param_type_has_its_openapi_name(self):
        self.assertEqual(set(PARAM_TYPE_OPENAPI), set(PARAM_TYPE))
