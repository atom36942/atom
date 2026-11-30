"""Regression cases for the SQL, storage, and credential-handling audit."""
import json
import io
from contextlib import redirect_stderr
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock
from unittest.mock import MagicMock
from unittest.mock import patch

import asyncpg
import httpx
from starlette.datastructures import Headers
from starlette.datastructures import QueryParams
from starlette.requests import Request
from function import func_postgres_query_runner_read
from function import func_mssql_query_runner_read
from function import func_mssql_export
from function import func_query_runner_client_read
from function import func_clickhouse_query_runner_read
from function import func_clickhouse_export
from function import func_postgres_relation
from function import func_blob_upload_file
from function import func_blob_preview_url_read
from function import func_blob_upload_url
from function import func_middleware_log_detail_row
from function import func_middleware_api_response_error
from function import func_middleware_client_ip
from function import func_middleware_security_headers
from function import func_middleware_log_api_write
from function import func_postgres_buffer_limit_read
from function import func_postgres_column_regex_read
from function import func_middleware_api_config
from function import func_middleware_log_detail_is_text
from function import func_middleware_log_detail_header
from function import func_middleware_log_detail_body
from function import func_middleware_api_lookup_read
from function import func_request_param_read
from tests.support import database


def clickhouse_stream(columns, blocks):
    """A stand-in for clickhouse_connect's row-block StreamContext: async context, async blocks, source.column_names."""
    class Stream:
        source = SimpleNamespace(column_names=columns)
        async def __aenter__(self): return self
        async def __aexit__(self, *exc): return False
        def __aiter__(self):
            async def gen():
                for block in blocks: yield block
            return gen()
    return Stream()


class SecurityTests(unittest.IsolatedAsyncioTestCase):
    async def test_middleware_flags_are_not_route_params(self):
        request = Request({"type": "http", "method": "GET", "path": "/", "query_string": b"limit=5&is_disable_cache=true&is_background=false", "headers": []})
        self.assertEqual(await func_request_param_read(request=request, mode="query", param_specs=[{"name": "limit", "type": "int"}], strict=True, strict_types=True, reject_unknown=True), {"limit": 5})
        with self.assertRaisesRegex(Exception, "unknown parameters"):
            await func_request_param_read(request=Request({"type": "http", "method": "GET", "path": "/", "query_string": b"other=1", "headers": []}), mode="query", param_specs=[], reject_unknown=True)

    async def test_a_bad_param_spec_says_what_is_wrong(self):
        request = Request({"type": "http", "method": "GET", "path": "/", "query_string": b"ids=1,2", "headers": []})
        self.assertEqual(await func_request_param_read(request=request, mode="query", param_specs=[{"name": "ids", "type": "list:int"}]), {"ids": [1, 2]})
        for spec, message in (({"name": "ids", "type": "list:foo"}, "invalid dtype 'list:foo'"), ({"name": "ids", "type": "list:list"}, "invalid dtype"), ({"name": "ids", "type": 5}, "invalid dtype"),
                              ({"name": "ids", "type": "str", "default": "a", "allowed": "abc"}, "allowed_values must be a list or tuple")):
            with self.subTest(spec=spec), self.assertRaisesRegex(Exception, message):
                await func_request_param_read(request=request, mode="query", param_specs=[spec])

    async def test_log_api_write_skips_when_off_and_counts_write_errors(self):
        request = Request({"type": "http", "method": "GET", "path": "/my/profile", "query_string": b"token=abc&limit=5", "headers": [], "client": ("1.2.3.4", 5000)})
        def state(**changes):
            return SimpleNamespace(**{"config_is_read_only": False, "client_postgres_log_api": object(), "runtime_error_count": {}, "client_password_hasher": None,
                "cache_postgres_schema_dict": {}, "cache_log_api_database": "master", "buffer_postgres_log_api": {}, "config_buffer_rows_max": 10, **changes})
        write = lambda app_state: func_middleware_log_api_write(app_state=app_state, request=request, api_id=31, response_type="error", status_code=401, start=0.0, error="token missing")
        with patch("function.middleware.func_postgres_create", new=AsyncMock()) as create:
            for app_state in (state(config_is_read_only=True), state(client_postgres_log_api=None)):
                await write(app_state)
                create.assert_not_awaited()
            app_state = state()
            await write(app_state)
        row = create.call_args.kwargs["obj_list"][0]
        self.assertEqual(row, {**row, "api_id": 31, "method": 1, "status_code": 401, "response_type": 5, "error": "token missing", "ip_address": "1.2.3.4"})    # codes, not text
        self.assertTrue({"path", "query_param", "request_header"}.isdisjoint(row))    # no path; the query string only with config_is_log_api_detail
        app_state = state()
        with patch("function.middleware.func_postgres_create", new=AsyncMock(side_effect=RuntimeError("log db down"))), patch("builtins.print"): await write(app_state)
        self.assertEqual(app_state.runtime_error_count, {"log_api_write": 1})

    def test_security_headers_are_added_without_replacing_route_headers(self):
        headers = func_middleware_security_headers(headers=[(b"content-type", b"text/csv"), (b"X-Frame-Options", b"SAMEORIGIN")])
        self.assertEqual(headers, [(b"content-type", b"text/csv"), (b"X-Frame-Options", b"SAMEORIGIN"), (b"x-content-type-options", b"nosniff"), (b"referrer-policy", b"strict-origin-when-cross-origin"), (b"x-xss-protection", b"0")])
        self.assertEqual(func_middleware_security_headers(headers=[], is_prod=True)[-1], (b"strict-transport-security", b"max-age=31536000"))    # production only: a local http server is not pinned to HTTPS

    async def test_page_csp_is_report_only_until_turned_on(self):
        import asyncio
        import os
        import tempfile
        from pathlib import Path
        from function import func_app_page_response
        os.makedirs("tmp/test_security", exist_ok=True)
        with tempfile.TemporaryDirectory(dir="tmp/test_security") as folder:
            path = os.path.join(folder, "page.html")
            await asyncio.to_thread(Path(path).write_text, "<p>x</p>")
            request, policy = SimpleNamespace(headers={}), "default-src 'self'"
            self.assertEqual((await func_app_page_response(request=request, path=path, cache_static_version={}, config_page_csp=policy)).headers["content-security-policy-report-only"], policy)
            enforced = await func_app_page_response(request=request, path=path, cache_static_version={}, config_page_csp=policy, config_is_page_csp_report_only=False)
            self.assertEqual((enforced.headers["content-security-policy"], "content-security-policy-report-only" in enforced.headers), (policy, False))

    def test_client_ip_trusts_forwarded_header_only_from_private_proxies(self):
        def ip(connection, forwarded=None):
            headers = Headers({"X-Forwarded-For": forwarded} if forwarded is not None else {})
            return func_middleware_client_ip(request=SimpleNamespace(client=SimpleNamespace(host=connection) if connection else None, headers=headers))
        for connection, forwarded, expected in [
            ("10.0.0.4", "49.36.10.5:54321", "49.36.10.5"),                  # Azure App Service appends ip:port
            ("10.0.0.4", "1.1.1.1, 49.36.10.5:54321", "49.36.10.5"),         # client-supplied entries are ignored
            ("169.254.1.2", "49.36.10.5", "49.36.10.5"),                     # link-local front end, no port
            ("10.0.0.4", "[2001:db8::1]:443", "2001:db8::1"),                # IPv6 with port
            ("10.0.0.4", "2001:db8::1", "2001:db8::1"),                      # IPv6 without port
            ("127.0.0.1", None, "127.0.0.1"),                                # local dev, no header
            ("5.6.7.8", "9.9.9.9", "5.6.7.8"),                               # direct public client cannot spoof
            ("10.0.0.4", "not-an-ip", "10.0.0.4"),                           # garbage header falls back
            ("testclient", "9.9.9.9", "testclient"),                         # non-IP connection host is not trusted
            (None, "9.9.9.9", None),                                         # no connection info
        ]:
            with self.subTest(connection=connection, forwarded=forwarded):
                self.assertEqual(ip(connection, forwarded), expected)

    async def test_mssql_read_and_export_reject_batches_and_permission_changes(self):
        client = MagicMock()
        for sql in ("SELECT 1; GRANT CONTROL TO public", "SELECT 1 GRANT CONTROL TO public",
                    "SELECT 1 REVOKE SELECT TO public", "SELECT 1 DENY SELECT TO public",
                    "SELECT 1; WAITFOR DELAY '00:01:00'", "SELECT * FROM OPENROWSET('provider','secret','query')"):
            for runner, limit in ((func_mssql_query_runner_read, "config_query_runner_rows_max"),
                                  (func_mssql_export, "config_export_rows_max")):
                with self.subTest(sql=sql, runner=runner.__name__), self.assertRaisesRegex(Exception, "Only one SQL statement is allowed|read mode restricted"):
                    await runner(client_mssql=client, sql=sql, **{limit: 10})
        client.acquire.assert_not_called()

    async def test_postgres_read_uses_readonly_transaction_and_bounded_query(self):
        pool, conn = database()
        statement = MagicMock()
        statement.fetch = AsyncMock(return_value=[{"id": 1}])
        conn.prepare = AsyncMock(return_value=statement)
        self.assertEqual(await func_postgres_query_runner_read(client_postgres=pool,
                         config_query_runner_rows_max=10, sql="SELECT id FROM product"), [{"id": 1}])
        conn.transaction.assert_called_once_with(readonly=True)
        self.assertIn("LIMIT $1", conn.prepare.await_args.args[0])
        statement.fetch.assert_awaited_once_with(10, timeout=30)
        self.assertIn("statement_timeout", conn.execute.await_args.args[0])

    def test_query_runner_client_read_picks_by_name(self):
        master, erp = object(), object()
        self.assertIs(func_query_runner_client_read(client_dict={"master": master, "erp": erp}, name="erp"), erp)
        self.assertIsNone(func_query_runner_client_read(client_dict={}, name="master"))
        with self.assertRaises(Exception) as caught:
            func_query_runner_client_read(client_dict={"erp": erp}, name="master")
        self.assertEqual((caught.exception.status_code, str(caught.exception)), (404, "connection 'master' not found"))

    def test_only_admin_picks_a_runner_connection(self):
        # a project may open a query runner to other roles: they always get master, never its other logins
        master, events = object(), object()
        clients = {"client_dict": {"master": master, "events": events}}
        self.assertIs(func_query_runner_client_read(**clients, name="events", user={"id": 1, "role": 1}), events)
        self.assertIs(func_query_runner_client_read(**clients, name="master", user={"id": 7, "role": 2}), master)
        with self.assertRaises(Exception) as caught: func_query_runner_client_read(**clients, name="events", user={"id": 7, "role": 2})
        self.assertEqual(caught.exception.status_code, 403)

    async def test_clickhouse_read_and_export_request_readonly_timeout(self):
        client = MagicMock()
        client.query = AsyncMock(return_value=SimpleNamespace(column_names=["id"], result_rows=[(1,)]))
        self.assertEqual(await func_clickhouse_query_runner_read(client_clickhouse=client,
                         config_query_runner_rows_max=10, sql="SELECT id FROM product"), [{"id": 1}])
        self.assertEqual(client.query.await_args.kwargs["settings"], {"readonly": 1, "max_execution_time": 30})
        await func_clickhouse_query_runner_read(client_clickhouse=client, config_query_runner_rows_max=10, sql="SELECT id FROM product -- note")
        self.assertIn("-- note\n) AS clickhouse_query", client.query.await_args.args[0])    # a trailing comment never eats the closing paren
        client.query_row_block_stream = AsyncMock(return_value=clickhouse_stream(["id"], [[(1,)]]))
        output = await func_clickhouse_export(client_clickhouse=client, config_export_rows_max=20, sql="SELECT id FROM product")
        self.assertEqual("".join([chunk async for chunk in output]), "\ufeffid\r\n1\r\n")
        self.assertEqual(client.query_row_block_stream.await_args.kwargs["settings"], {"readonly": 1, "max_execution_time": 30})

    async def test_clickhouse_read_and_export_preserve_server_readonly_profiles(self):
        for readonly in ("1", "2"):
            with self.subTest(readonly=readonly):
                client = MagicMock()
                client.server_settings = {"readonly": SimpleNamespace(value=readonly, readonly=True)}
                client.query = AsyncMock(return_value=SimpleNamespace(column_names=["uptime()"], result_rows=[(42,)]))
                rows = await func_clickhouse_query_runner_read(client_clickhouse=client,
                    config_query_runner_rows_max=10, sql="SELECT uptime();")
                self.assertEqual(rows, [{"uptime()": 42}])
                self.assertEqual(client.query.await_args.kwargs["settings"], {"max_execution_time": 30})
                self.assertIn("LIMIT 10", client.query.await_args.args[0])
                client.query_row_block_stream = AsyncMock(return_value=clickhouse_stream(["uptime()"], [[(42,)]]))
                output = await func_clickhouse_export(client_clickhouse=client, config_export_rows_max=20, sql="SELECT uptime();")
                self.assertEqual("".join([chunk async for chunk in output]), "\ufeffuptime()\r\n42\r\n")
                self.assertEqual(client.query_row_block_stream.await_args.kwargs["settings"], {"max_execution_time": 30})
                self.assertIn("LIMIT 20", client.query_row_block_stream.await_args.args[0])

    async def test_relations_cannot_join_on_secrets_or_bypass_wildcard_block(self):
        client = MagicMock()
        for relation, blocked in [("id,users,password,count,*", []),
                                  ("password,users,id,count,*", []), ("id,users,id,count,*", ["*"])]:
            with self.subTest(relation=relation, blocked=blocked), self.assertRaisesRegex(Exception, "restricted|disabled"):
                await func_postgres_relation(client_postgres=client, obj_list=[{"id": 1, "password": "secret"}],
                    relation=[relation], config_sql_read_relation_rows_max=10, blocked_tables=blocked)
        client.fetch.assert_not_called()

    def storage_state(self):
        create = AsyncMock()    # storage writes blob rows through func_postgres_create, imported directly
        patcher = patch("function.blob.func_postgres_create", create)
        patcher.start()
        self.addCleanup(patcher.stop)
        return SimpleNamespace(client_postgres_dict={"master": object()}, client_s3=SimpleNamespace(put_object=AsyncMock()),
            client_azure_blob=None, config_blob_upload_max=2, config_blob_size_max_kb=1,
            config_aws_s3_region_name="ap-south-1", config_blob_container_allowed=["bucket"],
            func_postgres_create=create, client_password_hasher=None, cache_postgres_schema_dict={"master": {}}, buffer_postgres_create={},
            func_postgres_column_regex_read=func_postgres_column_regex_read, func_postgres_buffer_limit_read=func_postgres_buffer_limit_read)

    async def test_oversized_upload_reads_only_limit_plus_one_and_does_not_upload(self):
        state = self.storage_state()
        file = SimpleNamespace(filename="file.txt", read=AsyncMock(return_value=b"x" * 1025))
        with self.assertRaisesRegex(Exception, "file size exceeds"):
            await func_blob_upload_file(app_state=state, service="s3", container="bucket", files=[file], user_id=7)
        file.read.assert_awaited_once_with(1025)
        state.client_s3.put_object.assert_not_awaited()
        state.func_postgres_create.assert_not_awaited()

    async def test_upload_cannot_inject_path_segments_through_extension(self):
        state = self.storage_state()
        file = SimpleNamespace(filename="name.txt/../../other", read=AsyncMock(return_value=b"file"))
        result = await func_blob_upload_file(app_state=state, service="s3", container="bucket", files=[file], user_id=7)
        key = state.client_s3.put_object.await_args.kwargs["Key"]
        self.assertRegex(key, r"^user_7/[a-f0-9]{32}\.bin$")
        expected_url = f"https://bucket.s3.ap-south-1.amazonaws.com/{key}"
        self.assertEqual(result[file.filename], expected_url)
        self.assertEqual(state.func_postgres_create.await_args.kwargs["obj_list"][0]["file_url"], expected_url)

    async def test_private_previews_reject_other_users_before_signing(self):
        client = SimpleNamespace(generate_presigned_url=AsyncMock(return_value="signed"))
        args = dict(client_s3=client, client_azure_blob=MagicMock(), config_azure_account_name="account",
                    config_azure_account_key="dummy", config_blob_preview_expire_sec=60, user_id=7, config_blob_container_allowed=["bucket", "container"])
        for service, url in [("s3", "https://bucket.s3.amazonaws.com/user_8/file.bin"),
                             ("s3", "https://bucket.s3.amazonaws.com/user_70/file.bin"),
                             ("azure", "https://account.blob.core.windows.net/container/user_8/file.bin")]:
            with self.subTest(service=service, url=url), patch("azure.storage.blob.generate_blob_sas") as sign:
                with self.assertRaisesRegex(Exception, "only for own files"):
                    await func_blob_preview_url_read(**args, service=service, urls=[url])
                sign.assert_not_called()
        client.generate_presigned_url.assert_not_awaited()
        url = "https://bucket.s3.amazonaws.com/user_7/file.bin"
        self.assertEqual(await func_blob_preview_url_read(**args, service="s3", urls=[url]), ["signed"])
        client.generate_presigned_url.assert_awaited_once()

    async def test_preview_lists_preserve_order_and_duplicates_for_both_services(self):
        keys = ["user_7/b.pdf", "user_7/a.pdf", "user_7/b.pdf"]
        client = SimpleNamespace(generate_presigned_url=AsyncMock(
            side_effect=lambda **kwargs: "signed/" + kwargs["Params"]["Key"]))
        args = dict(client_s3=client, client_azure_blob=MagicMock(), config_azure_account_name="account",
                    config_azure_account_key="dummy", config_blob_preview_expire_sec=60, user_id=7, config_blob_container_allowed=["bucket", "container"])
        result = await func_blob_preview_url_read(**args, service="s3",
                    urls=["https://bucket.s3.ap-south-1.amazonaws.com/" + key for key in keys])
        self.assertEqual(result, ["signed/" + key for key in keys])
        self.assertEqual(client.generate_presigned_url.await_count, 3)
        with patch("azure.storage.blob.generate_blob_sas", return_value="signature") as sign:
            urls = ["https://account.blob.core.windows.net/container/" + key for key in keys]
            self.assertEqual(await func_blob_preview_url_read(**args, service="azure", urls=urls),
                             [url + "?signature" for url in urls])
            self.assertEqual(sign.call_count, 3)

    async def test_invalid_preview_entry_fails_whole_batch_before_signing(self):
        client = SimpleNamespace(generate_presigned_url=AsyncMock(return_value="signed"))
        args = dict(client_s3=client, client_azure_blob=MagicMock(), config_azure_account_name="account",
                    config_azure_account_key="dummy", config_blob_preview_expire_sec=60, user_id=7, config_blob_container_allowed=["bucket", "container"])
        for service, valid in [("s3", "https://bucket.s3.amazonaws.com/user_7/file"),
                               ("azure", "https://account.blob.core.windows.net/container/user_7/file")]:
            for invalid in ("", None, 123, "not-a-url", "https://s3.amazonaws.com/", valid.replace("user_7", "user_8")):
                with self.subTest(service=service, invalid=invalid), patch("azure.storage.blob.generate_blob_sas") as sign:
                    with self.assertRaisesRegex(Exception, "allowed only for own files|invalid blob URL"):
                        await func_blob_preview_url_read(**args, service=service, urls=[valid, invalid])
                    sign.assert_not_called()
        client.generate_presigned_url.assert_not_awaited()

    async def test_preview_signer_failure_returns_no_partial_list(self):
        client = SimpleNamespace(generate_presigned_url=AsyncMock(side_effect=["signed", RuntimeError("signing failed")]))
        with self.assertRaisesRegex(RuntimeError, "signing failed"):
            await func_blob_preview_url_read(client_s3=client, client_azure_blob=None,
                config_azure_account_name=None, config_azure_account_key=None, config_blob_preview_expire_sec=60,
                service="s3", user_id=7, config_blob_container_allowed=["bucket"], urls=["https://bucket.s3.amazonaws.com/user_7/a", "https://bucket.s3.amazonaws.com/user_7/b"])

    async def test_preview_route_passes_authenticated_owner(self):
        from router.my import func_api_my_blob_preview_url_read
        state = SimpleNamespace(func_request_param_read=AsyncMock(return_value={"service": "s3", "urls": ["file"]}),
            func_blob_preview_url_read=AsyncMock(return_value=["signed"]), client_s3=None, client_azure_blob=None,
            config_blob_services=["s3"], config_azure_account_name=None, config_azure_account_key=None,
            config_blob_preview_expire_sec=60, config_blob_container_allowed=["bucket"])
        request = SimpleNamespace(app=SimpleNamespace(state=state), state=SimpleNamespace(user={"id": 7}))
        response = await func_api_my_blob_preview_url_read(request=request)
        self.assertEqual(response, {"status": 1, "message": ["signed"]})
        self.assertEqual((state.func_blob_preview_url_read.await_args.kwargs["user_id"], state.func_blob_preview_url_read.await_args.kwargs["config_blob_container_allowed"]), (7, ["bucket"]))

    async def test_admin_preview_allows_other_users_files_for_both_services(self):
        from router.admin import func_api_admin_blob_preview_url_read
        client = SimpleNamespace(generate_presigned_url=AsyncMock(return_value="signed-s3"))
        state = SimpleNamespace(func_request_param_read=AsyncMock(), func_blob_preview_url_read=func_blob_preview_url_read,
            client_s3=client, client_azure_blob=MagicMock(), config_blob_services=["s3", "azure"],
            config_azure_account_name="account", config_azure_account_key="dummy", config_blob_preview_expire_sec=60)
        request = SimpleNamespace(app=SimpleNamespace(state=state), state=SimpleNamespace(user={"id": 1, "role": 1}))
        for service, url, expected in [
            ("s3", "https://bucket.s3.ap-south-1.amazonaws.com/user_8/file", "signed-s3"),
            ("azure", "https://account.blob.core.windows.net/container/user_8/file",
             "https://account.blob.core.windows.net/container/user_8/file?signature"),
        ]:
            with self.subTest(service=service), patch("azure.storage.blob.generate_blob_sas", return_value="signature"):
                state.func_request_param_read.return_value = {"service": service, "urls": [url, url]}
                result = await func_api_admin_blob_preview_url_read(request=request)
                self.assertEqual(result, {"status": 1, "message": [expected, expected]})

    def test_preview_route_is_registered_only_in_my_router(self):
        from router.my import router as my_router
        from router.private import router as private_router
        routes = [route for route in my_router.routes if route.path == "/my/blob-preview-url-read"]
        self.assertEqual(len(routes), 1)
        self.assertIn("POST", routes[0].methods)
        self.assertFalse(any("blob-preview-url-read" in route.path for route in private_router.routes))

    async def test_s3_upload_signing_is_awaited_and_size_bounded(self):
        state = self.storage_state()
        state.client_s3.generate_presigned_post = AsyncMock(return_value={"url": "upload", "fields": {"key": "file"}})
        state.config_blob_upload_expire_sec = 60
        state.config_aws_s3_region_name = "test-region"
        result = await func_blob_upload_url(app_state=state, service="s3", container="bucket", count=1, user_id=7)
        self.assertEqual(result[0]["upload_url"], "upload")
        self.assertIn(["content-length-range", 1, 1024], state.client_s3.generate_presigned_post.await_args.kwargs["Conditions"])

    async def test_user_blob_routes_reach_only_allowed_containers(self):
        state = self.storage_state()
        file = SimpleNamespace(filename="a.txt", read=AsyncMock(return_value=b"x"))
        for call in (func_blob_upload_file(app_state=state, service="s3", container="website", files=[file], user_id=7), func_blob_upload_url(app_state=state, service="s3", container="website", count=1, user_id=7),
                     func_blob_preview_url_read(client_s3=state.client_s3, client_azure_blob=None, config_azure_account_name=None, config_azure_account_key=None, config_blob_preview_expire_sec=60, service="s3", urls=["https://website.s3.amazonaws.com/user_7/a"], user_id=7, config_blob_container_allowed=["bucket"])):
            with self.assertRaisesRegex(Exception, "container 'website' not allowed: list it in config_blob_container_allowed") as caught: await call
            self.assertEqual(caught.exception.status_code, 403)
        state.client_s3.put_object.assert_not_awaited()

    async def test_a_multi_file_upload_checks_every_size_before_uploading_any(self):
        state = self.storage_state()
        files = [SimpleNamespace(filename="a.txt", read=AsyncMock(return_value=b"x")), SimpleNamespace(filename="b.txt", read=AsyncMock(return_value=b"x" * 1025))]
        with self.assertRaisesRegex(Exception, "file size exceeds"): await func_blob_upload_file(app_state=state, service="s3", container="bucket", files=files, user_id=7)
        state.client_s3.put_object.assert_not_awaited()    # the first file is not left in the bucket without a blob row
        files[1].read.return_value = b"y"
        result = await func_blob_upload_file(app_state=state, service="s3", container="bucket", files=files, user_id=7)
        self.assertEqual((list(result), state.client_s3.put_object.await_count, len(state.func_postgres_create.await_args.kwargs["obj_list"])), (["a.txt", "b.txt"], 2, 2))

    async def test_s3_delete_errors_are_raised(self):
        from function import func_blob_url_delete
        state = SimpleNamespace(client_s3=SimpleNamespace(delete_objects=AsyncMock(return_value={"Errors": [{"Key": "user_7/a", "Code": "AccessDenied"}]})), client_azure_blob=None)
        with self.assertRaisesRegex(Exception, "S3 delete failed"): await func_blob_url_delete(app_state=state, service="s3", urls=["https://bucket.s3.amazonaws.com/user_7/a"], user_id=7)

    async def test_presigned_upload_count_must_be_positive(self):
        state = self.storage_state()
        for count in (0, -1, True):
            with self.subTest(count=count), self.assertRaisesRegex(Exception, "positive integer"):
                await func_blob_upload_url(app_state=state, service="s3", container="bucket", count=count, user_id=7)
        state.func_postgres_create.assert_not_awaited()

    def test_query_log_redacts_repeated_and_encoded_sensitive_keys(self):
        request = Request({"type": "http", "method": "GET", "path": "/", "query_string": b"table=product&limit=10&otp=123456&OTP=999999&access_token=private&password=secret&api%5Fkey=hidden&dsn=credentials&filter=private", "headers": []})
        detail = {"response_header": {}, "request": bytearray(), "request_size": 0, "request_type": "", "response": bytearray(), "response_size": 0, "response_type": "", "is_response_text": False, "max_bytes": 1024, "is_mask": False}
        output = QueryParams(func_middleware_log_detail_row(request=request, detail=detail)["query_param"])
        self.assertEqual(output["table"], "product")
        self.assertEqual(output["limit"], "10")
        for key in ("otp", "OTP", "access_token", "password", "api_key", "dsn", "filter"):
            self.assertEqual(output[key], "[REDACTED]")

    async def test_error_responses_and_console_do_not_echo_database_or_url_secrets(self):
        for error in (asyncpg.PostgresError("query detail password=secret-value"),
                      httpx.ConnectError("https://service.test/?token=secret-value"),
                      Exception("connection postgres://user:secret-value@host/db failed password=secret-value")):
            with self.subTest(error_type=type(error).__name__), redirect_stderr(io.StringIO()) as stderr:
                message, response = func_middleware_api_response_error(exception=error, is_traceback=True, sentry_dsn=None)
                self.assertNotIn("secret-value", message)
                self.assertNotIn(b"secret-value", response.body)
                self.assertNotIn("secret-value", stderr.getvalue())


class ApiConfigLookupTests(unittest.TestCase):
    def reader(self, config_api):
        by_path, templates = func_middleware_api_lookup_read(config_api=config_api)
        return lambda method, path: func_middleware_api_config(path=path, method=method, cache_config_api_path=by_path, cache_config_api_template=templates)

    def test_path_parameter_routes_get_their_entry_and_other_paths_none(self):
        read = self.reader({"GET /x/list": {"id": 201, "auth": []}, "GET /x/{id}": {"id": 202, "auth": ["jwt"], "user_check_role": {"mode": "token", "roles": [1, 2]}}})
        self.assertEqual(read("GET", "/x/7"), ("GET /x/{id}", {"id": 202, "auth": ["jwt"], "user_check_role": {"mode": "token", "roles": [1, 2]}}))    # the token and role checks apply to every id; the key names the route
        self.assertEqual(read("GET", "/x/list")[1]["id"], 201)    # an exact path wins over a template
        self.assertEqual((read("GET", "/x/7/more"), read("GET", "/favicon.ico")), ((None, {}), (None, {})))    # not a route: no entry

    def test_a_path_with_several_methods_gets_each_methods_entry_and_head_gets_get(self):
        read = self.reader({"GET /hook/whatsapp": {"id": 230, "auth": []}, "POST /hook/whatsapp": {"id": 231, "auth": [], "webhook_verify": {"scheme": "meta", "secret": "config_webhook_secret_whatsapp"}},
                            "GET /hook/{name}": {"id": 232, "auth": []}, "POST /hook/{name}": {"id": 233, "auth": ["jwt"]}, "PUT /hook/{name}": {"id": 234, "auth": ["jwt"]}, "WS /ws/socket": {"id": 235}})
        ids = lambda method, path: read(method, path)[1].get("id")
        self.assertEqual([ids("GET", "/hook/whatsapp"), ids("POST", "/hook/whatsapp"), ids("HEAD", "/hook/whatsapp")], [230, 231, 230])    # HEAD runs the GET route: it gets the GET checks
        self.assertEqual([ids("GET", "/hook/slack"), ids("POST", "/hook/slack"), ids("HEAD", "/hook/slack")], [232, 233, 232])    # path parameters, per method
        self.assertEqual(read("PUT", "/hook/whatsapp"), ("PUT /hook/{name}", {"id": 234, "auth": ["jwt"]}))    # the exact path lacks PUT: the router runs the template's PUT route, so its entry applies
        self.assertEqual([ids("DELETE", "/hook/whatsapp"), ids("GET", "/ws/socket")], [None, None])    # a method no route answers (the router answers 405); a websocket is not an HTTP entry

    def test_root_path_is_stripped_before_the_lookup(self):
        from function import func_middleware_route_path
        route_path = lambda path, root_path="": func_middleware_route_path(scope={"path": path, "root_path": root_path})
        self.assertEqual([route_path("/api/admin/cache-sync", "/api"), route_path("/api", "/api"), route_path("/apix/admin/cache-sync", "/api"), route_path("/admin/cache-sync", "/api"), route_path("/admin/cache-sync")], ["/admin/cache-sync", "/", "/apix/admin/cache-sync", "/admin/cache-sync", "/admin/cache-sync"])    # as Starlette's router strips it


class LogApiDetailTests(unittest.TestCase):
    def test_only_text_content_types_are_kept(self):
        types = ("application/json", "application/json; charset=utf-8", "application/problem+json", "application/xml", "application/soap+xml", "text/xml; charset=utf-8", "text/plain", "multipart/mixed; boundary=x", "text/csv", "text/event-stream", "multipart/form-data; boundary=x", "application/x-www-form-urlencoded", "application/pdf", "")
        kept = [t for t in types if func_middleware_log_detail_is_text(content_type=t)]
        self.assertEqual(kept, ["application/json", "application/json; charset=utf-8", "application/problem+json", "application/xml", "application/soap+xml", "text/xml; charset=utf-8", "text/plain", "multipart/mixed; boundary=x"])

    def test_body_masks_secrets_cuts_long_ones_and_names_other_types(self):
        body = lambda raw, **kw: func_middleware_log_detail_body(body=bytearray(raw[:kw.get("max_bytes", 1024)]), size=len(raw), content_type=kw.get("content_type", "application/json"), is_text=kw.get("is_text", True), max_bytes=kw.get("max_bytes", 1024), is_mask=kw.get("is_mask", True))
        self.assertEqual(body(b'{"username": "a@b.com", "password": "x1", "otp": 123456, "filter": "code=7", "access_token": "t"}'), '{"username": "a@b.com", "password": "[REDACTED]", "otp": "[REDACTED]", "filter": "code=7", "access_token": "[REDACTED]"}')
        self.assertEqual(body(b'<Login><UserName>a</UserName><Password>x1</Password><ns:AuthToken a="1">t</ns:AuthToken></Login>', content_type="application/xml"), '<Login><UserName>a</UserName><Password>[REDACTED]</Password><ns:AuthToken a="1">[REDACTED]</ns:AuthToken></Login>')
        self.assertEqual(body(b'{"password": "x1"}', is_mask=False), '{"password": "x1"}')    # masking off (the default): stored as sent
        self.assertEqual(body(b'{"a": "' + b"x" * 30 + b'"}', max_bytes=10), '{"a": "xxx…[cut at 0 KB of 39 bytes]')
        self.assertEqual(body(b"id\n1\n", content_type="text/csv; charset=utf-8", is_text=False), "[skipped: text/csv, 5 bytes]")
        self.assertIsNone(body(b""))

    def test_headers_are_lower_case_joined_and_secrets_masked(self):
        self.assertEqual(func_middleware_log_detail_header(headers=[(b"Content-Type", b"application/xml"), (b"set-cookie", b"s=1"), (b"Vary", b"a"), (b"vary", b"b")]), {"content-type": "application/xml", "set-cookie": "[REDACTED]", "vary": "a, b"})


class MessageSocketAuthTests(unittest.IsolatedAsyncioTestCase):
    async def auth(self, first, wait_sec=1):
        import asyncio
        from function import func_message_socket_auth
        async def silent(): await asyncio.sleep(5)
        socket = SimpleNamespace(receive_text=AsyncMock(return_value=first) if first is not None else silent)
        return await func_message_socket_auth(websocket=socket, config_token_secret_key="k" * 32, auth_timeout_sec=wait_sec)

    def token(self, kind="access", exp=None, data='{"id": 7}'):
        import time as _time
        return jwt_encode({"exp": exp or int(_time.time()) + 60, "data": data, "type": kind})

    async def test_valid_access_token_returns_user_and_expiry(self):
        user, expires_at = await self.auth(json.dumps({"token": self.token()}))
        self.assertEqual(user, {"id": 7})
        self.assertGreater(expires_at, 0)

    async def test_bad_first_messages_are_rejected_with_a_reason(self):
        import time as _time
        cases = (("hi", "first message"), ('{"x": 1}', "first message"), ('{"token": "a.b.c"}', "invalid token"), (json.dumps({"token": self.token(kind="refresh")}), "access token required"), (json.dumps({"token": self.token(exp=int(_time.time()) - 5)}), "token expired"), (json.dumps({"token": self.token(data='{"id": "x"}')}), "invalid token"))
        for first, reason in cases:
            with self.subTest(first=first[:20]), self.assertRaisesRegex(ValueError, reason):
                await self.auth(first)

    async def test_deleted_or_deactivated_users_are_refused_at_connect(self):
        from function import func_message_socket
        pool, conn = database()
        def socket_run(data, mode="token"):
            socket = SimpleNamespace(accept=AsyncMock(), close=AsyncMock(), send_text=AsyncMock(), url=SimpleNamespace(path="/my/message-socket"), receive_text=AsyncMock(return_value=json.dumps({"token": self.token(data=json.dumps(data))})))
            state = SimpleNamespace(config_api={"WS /my/message-socket": {"id": 33, "is_active": True}}, client_postgres_dict={"master": pool}, config_token_secret_key="k" * 32, runtime_message_socket={}, client_redis_dict={},
                config_api_global_user_check_deleted=mode, config_api_global_user_check_deactivated=mode, cache_users_deleted={}, cache_users_deactivated={}, config_redis_cache_ttl_sec=60)
            return socket, func_message_socket(app_state=state, websocket=socket)
        for data, reason in (({"id": 7, "deleted_at": "2026-01-01", "deactivated_at": None}, "account deleted"), ({"id": 7, "deleted_at": None, "deactivated_at": "2026-01-01"}, "account deactivated")):
            socket, run = socket_run(data)
            await run
            with self.subTest(reason=reason): socket.close.assert_awaited_once_with(code=1008, reason=reason)
        conn.fetch.assert_not_awaited()    # token mode: from the token's claims, no query
        conn.fetch.return_value = [{"role": 2, "permissions": None, "deactivated_at": None, "deleted_at": "2026-01-01"}]
        socket, run = socket_run({"id": 7}, mode="realtime")
        await run
        socket.close.assert_awaited_once_with(code=1008, reason="account deleted")
        self.assertEqual(conn.fetch.await_count, 1)    # one users read for both checks

    async def test_missing_token_times_out(self):
        with self.assertRaisesRegex(ValueError, "token not sent"):
            await self.auth(None, wait_sec=0.05)


def jwt_encode(payload):
    import jwt
    return jwt.encode(payload, "k" * 32, algorithm="HS256")
