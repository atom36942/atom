"""Full HTTP requests through the real app, lifespan included, against a throwaway database.

The app starts from a temporary working directory with test-only environment
variables: config.py loads .env from the working directory and startup resets
./tmp, so running from the repo root would read developer secrets and wipe tmp/.
"""
import json
import os
import time

from tests.integration.support import api_set
from tests.integration.support import AppTestCase
from tests.integration.support import app_login
from tests.integration.support import fetch
from tests.integration.support import requires_postgres


LOG_API_ON_REPORTS = """from config import config_postgres_schema_master as base_config_postgres_schema_master
from function.postgres_schema import func_postgres_control_flat
from tests.support import control
config_postgres_schema_master = {**base_config_postgres_schema_master, "table": {k: v for k, v in base_config_postgres_schema_master["table"].items() if k != "log_api"}, "control": control({k: ([t for t in v if t != "log_api"] if isinstance(v, list) and k != "extension" else {t: n for t, n in v.items() if t != "log_api"} if isinstance(v, dict) else v) for k, v in func_postgres_control_flat(control=base_config_postgres_schema_master["control"]).items()})}
config_postgres_schema_reports = {"table": {"log_api": base_config_postgres_schema_master["table"]["log_api"], "report": {"column": [{"name": "id", "datatype": "bigint", "identity": "always", "is_primary_key": True}, {"name": "title", "datatype": "text"}]}}, "control": {"table": {"buffer_limit": {"log_api": 1000}, "retention_day": {"log_api": 7}}, "row": {"update_disabled": ["log_api"]}, "tier": {"admin": {"read": ["*"], "create": ["report"]}}}}
"""    # API logs go to the reports database: log_api out of master's schema, into reports'; its report table admins may read


@requires_postgres
class HttpIntegrationTests(AppTestCase):
    @classmethod
    def setUpClass(cls):
        cls.db_name, cls.url = cls.database_create()
        cls.reports_db_name, cls.reports_url = cls.database_create()    # second database: ?connection= switching and the separate log_api database
        fetch(cls.reports_url, "CREATE TABLE report (id bigserial PRIMARY KEY, title text)")
        fetch(cls.reports_url, "INSERT INTO report (title) VALUES ('from reports')")
        cls.app_boot(env=cls.database_env(), config_extend=LOG_API_ON_REPORTS)
        cls.workdir = cls.handle["workdir"]
        cls.token = app_login(cls.client, path="/auth/signup-username-password", body={"role": 5, "username": "alice", "password": "alice-pass"})
        cls.admin_token = app_login(cls.client, path="/auth/login-username-password", body={"username": "admin", "password": "root-test-password"})

    @classmethod
    def database_env(cls):
        return {"config_postgres_url_master": cls.url, "config_postgres_url_reports": cls.reports_url}

    def auth(self, token=None):
        return {"Authorization": f"Bearer {token or self.token}"}

    def test_a_body_over_its_limit_is_refused_before_it_is_read(self):
        state = self.app.state
        limits = state.config_request_body_max_kb, state.config_request_form_max_kb
        state.config_request_body_max_kb, state.config_request_form_max_kb = 1, 2
        try:
            big = {"title": "x" * 2000}
            self.assertEqual(self.client.post("/public/object-create", params={"table": "test"}, json=big).status_code, 413, "declared Content-Length")
            chunked = self.client.post("/public/object-create", params={"table": "test"}, content=iter([json.dumps(big).encode()]), headers={"Content-Type": "application/json"})
            self.assertEqual((chunked.status_code, chunked.json()["message"]), (413, "request body too large, limit 1 KB"), "no Content-Length: counted as it arrives")
            self.assertEqual(self.client.post("/my/object-create", params={"table": "test"}, json=big, headers=self.auth()).status_code, 413)
            self.assertEqual(fetch(self.url, "SELECT count(*) AS n FROM test WHERE length(title) = 2000")[0]["n"], 0)
            upload = lambda size: self.client.post("/admin/postgres-import", params={"mode": "create"}, data={"table": "test", "padding": "y" * size}, files={"file": ("rows.csv", b"title\n")}, headers=self.auth(self.admin_token))    # a header-only CSV: no rows left behind
            self.assertEqual(upload(1500).status_code, 200, "an upload uses the larger form limit")
            self.assertEqual(upload(3000).status_code, 413)
            self.assertEqual(self.client.post("/public/object-create", params={"table": "test"}, json={"title": "small"}).status_code, 200)
        finally:
            state.config_request_body_max_kb, state.config_request_form_max_kb = limits

    def test_app_started_with_test_settings_only(self):
        self.assertEqual(self.app.state.config_postgres_url_dict, {"master": self.url, "reports": self.reports_url})
        self.assertEqual(sorted(self.app.state.client_postgres_dict), ["master", "reports"])
        self.assertIsNone(self.app.state.client_redis_dict.get("api_response"))
        self.assertTrue(os.path.isdir(os.path.join(self.workdir.name, "tmp")))

    def test_info_says_2fa_is_off_without_its_key(self):
        self.assertIs(self.client.get("/info").json()["message"]["is_totp_enabled"], False)

    def test_profile_with_token_and_security_headers(self):
        response = self.client.get("/my/profile", headers=self.auth())
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.json()["message"]["username"], "alice")
        self.assertNotIn("password", response.json()["message"])
        self.assertEqual(response.headers["x-content-type-options"], "nosniff")
        self.assertEqual(response.headers["x-frame-options"], "DENY")

    def test_missing_or_invalid_token_is_401(self):
        for headers, message in [({}, "authorization missing"), (self.auth("not-a-jwt"), "authentication token malformed")]:
            with self.subTest(message=message):
                response = self.client.get("/my/profile", headers=headers)
                self.assertEqual((response.status_code, response.json()), (401, {"status": 0, "message": message}))

    def test_wrong_password_is_400_invalid_credentials(self):
        response = self.client.post("/auth/login-username-password", json={"username": "alice", "password": "wrong-password"})
        self.assertEqual((response.status_code, response.json()["message"]), (400, "invalid credentials"))

    def test_admin_route_is_403_for_users_and_200_for_root_admin(self):
        denied = self.client.get("/admin/object-read", params={"table": "test"}, headers=self.auth())
        self.assertEqual((denied.status_code, denied.json()["message"]), (403, "permission denied"))
        allowed = self.client.get("/admin/object-read", params={"table": "test"}, headers=self.auth(self.admin_token))
        self.assertEqual(allowed.status_code, 200, allowed.text)

    def test_auth_holds_under_a_root_path(self):
        from fastapi.testclient import TestClient
        client = TestClient(self.app, root_path="/api")    # uvicorn --root-path /api: the scope path keeps the prefix, the router strips it (its own loop: only routes without the database)
        denied = client.get("/api/admin/object-read", params={"table": "test"})
        self.assertEqual((denied.status_code, denied.json()["message"]), (401, "authorization missing"))
        self.assertEqual(client.get("/api/health").json(), {"status": 1, "message": "ok"})

    def test_create_then_read_own_objects(self):
        created = self.client.post("/my/object-create", params={"table": "test"}, json={"title": "from http"}, headers=self.auth())
        self.assertEqual(created.status_code, 200, created.text)
        profile_id = self.client.get("/my/profile", headers=self.auth()).json()["message"]["id"]
        read = self.client.get("/my/object-read", params={"table": "test", "filter": json.dumps(["title = from http"])}, headers=self.auth())
        self.assertEqual(read.status_code, 200, read.text)
        rows = read.json()["message"]["obj_list"]
        self.assertEqual([(r["title"], r["created_by_id"]) for r in rows], [("from http", profile_id)])
        self.assertIsNone(read.json()["message"]["after"])

    def test_no_response_ever_contains_a_password_hash(self):
        def keys(value):
            if isinstance(value, dict): return set(value) | {k for v in value.values() for k in keys(v)}
            if isinstance(value, list): return {k for v in value for k in keys(v)}
            return set()
        self.client.post("/my/object-create", params={"table": "test"}, json={"title": "owned by alice"}, headers=self.auth())
        user_relation = json.dumps(["created_by_id,users,id,fetch|1,*"])
        for label, method, path, params, token in [
            ("profile", "get", "/my/profile", {}, self.token),
            ("user read", "get", "/private/user-read", {}, self.token),
            ("admin read users", "get", "/admin/object-read", {"table": "users"}, self.admin_token),
            ("admin read users, all columns", "get", "/admin/object-read", {"table": "users", "column": "*"}, self.admin_token),
            ("admin read with users relation", "get", "/admin/object-read", {"table": "test", "relation": user_relation}, self.admin_token),
            ("my read with users relation", "get", "/my/object-read", {"table": "test", "relation": user_relation}, self.token),
            ("distinct password", "get", "/admin/table-column-distinct", {"table": "users", "column": "password"}, self.admin_token),
            ("group by password", "get", "/admin/table-column-groupby", {"table": "users", "column": json.dumps(["password"])}, self.admin_token),
            ("max of password", "get", "/admin/table-column-groupby", {"table": "users", "column": json.dumps(["role"]), "agg": "max", "agg_column": "password"}, self.admin_token),
            ("filter on password", "get", "/admin/object-read", {"table": "users", "filter": json.dumps(["password is not null"])}, self.admin_token),
        ]:
            with self.subTest(label):
                response = getattr(self.client, method)(path, params=params, headers=self.auth(token))
                self.assertNotIn("$argon2", response.text)
                self.assertNotIn("password", keys(response.json()))

    def test_postgres_query_param_switches_database_on_flagged_routes(self):
        read = self.client.get("/admin/object-read", params={"connection": "reports", "table": "report"}, headers=self.auth(self.admin_token))
        self.assertEqual(read.status_code, 200, read.text)
        self.assertEqual([r["title"] for r in read.json()["message"]["obj_list"]], ["from reports"])
        master = self.client.get("/admin/object-read", params={"table": "report"}, headers=self.auth(self.admin_token))
        self.assertEqual((master.status_code, master.json()["message"]), (400, "table 'report' not found"), master.text)    # master's admin_read is ["*"], but report is only in the reports database

    def test_unknown_postgres_is_404(self):
        response = self.client.get("/admin/object-read", params={"connection": "nope", "table": "test"}, headers=self.auth(self.admin_token))
        self.assertEqual((response.status_code, response.json()["message"]), (404, "connection 'nope' not found"))

    def test_postgres_on_unflagged_route_is_400(self):
        response = self.client.get("/my/profile", params={"connection": "reports"}, headers=self.auth())
        self.assertEqual((response.status_code, response.json()["message"]), (400, "connection not allowed on this route"))

    def test_openapi_lists_postgres_only_on_flagged_routes(self):
        paths = self.client.get("/openapi.json").json()["paths"]
        names = lambda path, method: [p["name"] for p in paths[path][method]["parameters"]]
        self.assertIn("connection", names("/admin/object-read", "get"))
        self.assertIn("connection", names("/admin/postgres-import", "post"))
        self.assertIn("connection", names("/my/object-create", "post"))    # every route with a table
        self.assertNotIn("connection", names("/my/profile", "get"))

    def test_malformed_filter_is_400(self):
        response = self.client.get("/my/object-read", params={"table": "test", "filter": json.dumps(["title"])}, headers=self.auth())
        self.assertEqual((response.status_code, response.json()["message"]), (400, "invalid filter: title"))

    def test_public_read_is_served_from_cache_the_second_time(self):
        params = {"table": "test", "order": "id desc"}
        first, second = self.client.get("/public/object-read", params=params), self.client.get("/public/object-read", params=params)
        self.assertEqual((first.status_code, second.status_code), (200, 200))
        self.assertNotEqual(first.headers.get("x-cache"), "hit")
        self.assertEqual(second.headers.get("x-cache"), "hit")
        self.assertEqual(first.json(), second.json())
        deadline, types = time.time() + 10, set()
        while time.time() < deadline and not {2, 3} <= types:    # cache set, then cache hit
            types = {r["response_type"] for r in fetch(self.reports_url, "SELECT response_type FROM log_api WHERE api_id = $1", self.api_id("/public/object-read"))}
            time.sleep(0.1)
        self.assertTrue({2, 3} <= types, types)

    def test_cache_hit_is_sent_gzipped_only_to_clients_that_accept_it(self):
        params = {"table": "test", "order": "id asc"}
        first = self.client.get("/public/object-read", params=params)
        gzipped = self.client.get("/public/object-read", params=params, headers={"accept-encoding": "gzip"})
        plain = self.client.get("/public/object-read", params=params, headers={"accept-encoding": "identity"})
        self.assertEqual((gzipped.headers.get("x-cache"), gzipped.headers.get("content-encoding")), ("hit", "gzip"))
        self.assertEqual((plain.headers.get("x-cache"), plain.headers.get("content-encoding")), ("hit", None))
        self.assertEqual(first.json(), gzipped.json())    # the client unzips it: same body either way
        self.assertEqual(first.json(), plain.json())
        self.assertTrue(all(r.headers.get("vary") == "accept-encoding" for r in (first, gzipped, plain)))    # shared caches key on it

    def test_only_successful_responses_are_cached(self):
        params = {"table": "no_such_table"}
        first, second = self.client.get("/public/object-read", params=params), self.client.get("/public/object-read", params=params)
        self.assertEqual((first.status_code, second.status_code), (403, 403))
        self.assertNotEqual(second.headers.get("x-cache"), "hit")

    def test_security_headers_on_errors_and_unknown_paths(self):
        for path in ["/no-such-path", "/my/profile"]:
            with self.subTest(path=path):
                response = self.client.get(path)
                self.assertIn(response.status_code, (401, 404))
                self.assertEqual(response.headers["x-content-type-options"], "nosniff")

    def test_two_methods_on_one_path_are_two_entries_with_their_own_checks_limit_and_log(self):
        self.app.add_api_route("/test-hook", lambda: {"status": 1, "message": "get"}, methods=["GET", "HEAD"])
        self.app.add_api_route("/test-hook", lambda: {"status": 1, "message": "post"}, methods=["POST"])
        api_set(self.app, {"GET /test-hook": {"id": 9005, "auth": [], "rate_limit": {"mode": "inmemory", "limit": 2, "window_sec": 60}}, "POST /test-hook": {"id": 9006, "auth": ["jwt"], "rate_limit": {"mode": "inmemory", "limit": 5, "window_sec": 60}}})
        self.assertEqual(self.client.get("/test-hook").json()["message"], "get")    # public
        self.assertEqual(self.client.post("/test-hook").status_code, 401)    # POST's own auth
        self.assertEqual(self.client.head("/test-hook").status_code, 200)    # HEAD gets GET's entry: its second request
        self.assertEqual(self.client.get("/test-hook").status_code, 429)    # GET's limit is reached ...
        self.assertEqual(self.client.post("/test-hook", headers=self.auth()).json()["message"], "post")    # ... POST counts on its own
        deadline, rows = time.time() + 10, []
        while time.time() < deadline and len(rows) < 2:
            rows = fetch(self.reports_url, "SELECT DISTINCT api_id FROM log_api WHERE api_id IN (9005, 9006) ORDER BY api_id")
            time.sleep(0.1)
        self.assertEqual(rows, [{"api_id": 9005}, {"api_id": 9006}])

    def test_error_after_response_started_is_logged_without_a_second_response(self):
        from fastapi.responses import StreamingResponse
        async def rows():
            yield "id\n1\n"
            raise RuntimeError("export failed midway")
        self.app.add_api_route("/test-stream-error", lambda: StreamingResponse(rows(), media_type="text/csv"))
        api_set(self.app, {"GET /test-stream-error": {"id": 9001, "auth": []}})    # only config_api routes are logged
        response = self.client.get("/test-stream-error")
        self.assertEqual(response.status_code, 200)    # the started CSV response stands; no JSON error is sent after it
        self.assertNotIn("export failed", response.text)
        deadline, rows_logged = time.time() + 10, []
        while time.time() < deadline and not rows_logged:
            rows_logged = fetch(self.reports_url, "SELECT status_code, response_type, error FROM log_api WHERE api_id = 9001")
            time.sleep(0.1)
        self.assertEqual(rows_logged, [{"status_code": 200, "response_type": 5, "error": "export failed midway"}])    # 5: error

    def test_rate_limit_returns_429(self):
        statuses = [self.client.post("/public/password-hash", json={"password": "x"}).status_code for _ in range(6)]
        self.assertEqual(statuses, [200] * 5 + [429])

    def test_rate_limit_and_log_use_the_forwarded_client_ip_behind_a_private_proxy(self):
        from fastapi.testclient import TestClient
        proxy = TestClient(self.app, client=("10.0.0.4", 50000))    # like Azure App Service's front end
        direct = TestClient(self.app, client=("5.6.7.8", 50000))    # public client reaching the app directly
        hash_as = lambda client, forwarded: client.post("/public/password-hash", json={"password": "x"}, headers={"X-Forwarded-For": forwarded}).status_code
        self.assertEqual([hash_as(proxy, "49.36.10.5:54321") for _ in range(6)], [200] * 5 + [429])
        self.assertEqual(hash_as(proxy, "103.21.4.9:1234"), 200)     # another user keeps their own limit
        self.assertEqual([hash_as(direct, f"9.9.9.{i}") for i in range(6)], [200] * 5 + [429])   # fake headers do not help
        deadline, rows = time.time() + 10, []
        while time.time() < deadline and not rows:
            rows = fetch(self.reports_url, "SELECT host(ip_address) AS ip_address FROM log_api WHERE ip_address = '49.36.10.5' LIMIT 1")
            time.sleep(0.1)
        self.assertEqual(rows, [{"ip_address": "49.36.10.5"}])

    def test_separate_log_database_gets_only_the_log_api_table(self):
        tables = {r["tablename"] for r in fetch(self.reports_url, "SELECT tablename FROM pg_tables WHERE schemaname = 'public'")}
        self.assertEqual(tables, {"report", "log_api"})
        triggers = fetch(self.reports_url, "SELECT tgname FROM pg_trigger WHERE tgrelid = 'report'::regclass AND NOT tgisinternal")
        self.assertEqual(triggers, [{"tgname": "trigger_truncate_disable_report"}])    # only control.is_truncate_disabled (on by default in every database): no users or root triggers outside master

    def test_api_usage_reads_the_log_database_and_rejects_postgres_param(self):
        self.client.get("/my/profile", headers=self.auth())
        deadline, usage = time.time() + 10, []
        while time.time() < deadline and "GET /my/profile" not in [r["api"] for r in usage]:
            usage = self.client.get("/my/api-usage-read", params={"days": 1}, headers=self.auth()).json()["message"]
            time.sleep(0.1)
        self.assertIn("GET /my/profile", [r["api"] for r in usage])
        response = self.client.get("/my/api-usage-read", params={"days": 1, "connection": "reports"}, headers=self.auth())
        self.assertEqual((response.status_code, response.json()["message"]), (400, "connection not allowed on this route"))

    def test_requests_are_written_to_log_api(self):
        self.client.get("/my/profile", headers=self.auth())
        self.client.get("/my/profile")
        deadline, rows = time.time() + 10, []
        while time.time() < deadline:
            rows = fetch(self.reports_url, "SELECT status_code, response_type, method FROM log_api WHERE api_id = $1", self.api_id("/my/profile"))
            if {200, 401} <= {r["status_code"] for r in rows}: break
            time.sleep(0.1)
        self.assertTrue({200, 401} <= {r["status_code"] for r in rows}, rows)
        self.assertIn(5, {r["response_type"] for r in rows})    # 5: error
        self.assertEqual({r["method"] for r in rows}, {1})    # 1: GET

    def test_each_response_has_a_request_id_that_leads_to_its_log_row(self):
        own = self.client.get("/my/profile").headers["x-request-id"]
        self.assertRegex(own, r"^[0-9a-f]{16}$", "a new id when the caller sends none")
        passed = self.client.get("/my/profile", headers={"x-request-id": "proxy-abc-12345"}).headers["x-request-id"]
        self.assertEqual(passed, "proxy-abc-12345", "a proxy's id is kept")
        unsafe = self.client.get("/my/profile", headers={"x-request-id": "<script>"}).headers["x-request-id"]
        self.assertRegex(unsafe, r"^[0-9a-f]{16}$", "an unsafe one is replaced")
        deadline, rows = time.time() + 10, []
        while time.time() < deadline and not rows:
            rows = fetch(self.reports_url, "SELECT status_code FROM log_api WHERE request_id = $1", own)
            time.sleep(0.1)
        self.assertEqual(rows, [{"status_code": 401}])

    def api_id(self, path):
        return next(cfg["id"] for key, cfg in self.app.state.config_api.items() if key.partition(" ")[2] == path)

    def logged_count(self, path):
        return fetch(self.reports_url, "SELECT count(*) AS n FROM log_api WHERE api_id = $1", self.api_id(path))[0]["n"]

    def wait_logged(self, path):
        deadline = time.time() + 10
        while time.time() < deadline and not self.logged_count(path): time.sleep(0.1)
        return self.logged_count(path)

    def test_route_with_is_log_api_false_is_not_logged(self):
        self.client.post("/pgweb", json={"action": "schema"})    # config_api /pgweb: is_log_api False (pgweb itself is off here, so it answers 404)
        self.client.get("/health")    # is_log_api False too
        self.client.get("/info")    # logged as usual; once it is in log_api, the rows above would be too if they were written
        self.assertTrue(self.wait_logged("/info"))
        self.assertEqual((self.logged_count("/pgweb"), self.logged_count("/health")), (0, 0))

    def test_config_is_log_api_detail_stores_text_bodies_and_headers_with_secrets_masked(self):
        from fastapi import Request
        from fastapi.responses import PlainTextResponse
        async def echo(request: Request): return {"status": 1, "message": len(await request.body())}
        self.app.add_api_route("/test-detail-json", echo, methods=["POST"])
        self.app.add_api_route("/test-detail-csv", lambda: PlainTextResponse("id\n1\n", media_type="text/csv"))
        self.app.add_api_route("/test-detail-xml", lambda: PlainTextResponse("<Ack><Token>t</Token><Id>7</Id></Ack>", media_type="application/xml"))
        api_set(self.app, {"POST /test-detail-json": {"id": 9002, "auth": []}, "GET /test-detail-csv": {"id": 9003, "auth": []}, "GET /test-detail-xml": {"id": 9004, "auth": []}})
        self.app.state.config_is_log_api_detail, self.app.state.config_is_log_api_detail_mask = True, True
        try:
            self.client.post("/test-detail-json", params={"note": "a=1", "token": "q"}, json={"password": "secret-1"}, headers={"X-Api-Key": "abc", "x-request-id": "detail-json-0001"})
            self.client.get("/test-detail-csv", headers={"x-request-id": "detail-csv-00001"})
            self.client.get("/test-detail-xml", headers={"x-request-id": "detail-xml-00001"})
        finally: self.app.state.config_is_log_api_detail, self.app.state.config_is_log_api_detail_mask = False, False
        self.client.get("/info", headers={"x-request-id": "detail-off-00001"})
        read = lambda request_id: fetch(self.reports_url, "SELECT query_param, request_header, response_header, request_body, response_body FROM log_api WHERE request_id = $1", request_id)
        deadline = time.time() + 10
        while time.time() < deadline and not (read("detail-json-0001") and read("detail-csv-00001") and read("detail-xml-00001") and read("detail-off-00001")): time.sleep(0.5)
        row = read("detail-json-0001")[0]
        self.assertEqual(row["query_param"], "note=a%3D1&token=%5BREDACTED%5D")
        self.assertEqual(json.loads(row["request_header"])["x-api-key"], "[REDACTED]")
        self.assertEqual(json.loads(row["request_body"]), {"password": "[REDACTED]"})
        self.assertEqual(json.loads(row["response_body"]), {"status": 1, "message": 23})
        self.assertEqual(json.loads(row["response_header"])["content-type"], "application/json")
        csv = read("detail-csv-00001")[0]
        self.assertEqual((csv["request_body"], csv["response_body"]), (None, "[skipped: text/csv, 5 bytes]"))
        self.assertEqual(read("detail-xml-00001")[0]["response_body"], "<Ack><Token>[REDACTED]</Token><Id>7</Id></Ack>")
        off = read("detail-off-00001")[0]
        self.assertEqual((off["request_header"], off["response_header"], off["request_body"], off["response_body"]), (None, None, None, None))

    def test_only_config_api_routes_are_logged(self):
        self.client.get("/favicon.ico")    # not a route: 404, never logged
        self.client.get("/my/profile")
        self.assertTrue(self.wait_logged("/my/profile"))
        self.assertEqual(fetch(self.reports_url, "SELECT count(*) AS n FROM log_api WHERE api_id IS NULL")[0]["n"], 0)    # every row names a config_api route

@requires_postgres
class LogApiOffIntegrationTests(AppTestCase):
    @classmethod
    def setUpClass(cls):
        cls.db_name, cls.url = cls.database_create()
        cls.app_boot(env={"config_is_log_api": "false"})
        cls.token = app_login(cls.client, path="/auth/signup-username-password", body={"role": 5, "username": "alice", "password": "alice-pass"})

    def test_config_is_log_api_false_writes_no_rows(self):
        self.assertIsNone(self.app.state.client_postgres_log_api)
        self.client.get("/health")
        self.assertEqual(self.app.state.buffer_postgres_log_api, {}, "nothing buffered, so no flush can write a row")
        self.assertEqual(fetch(self.url, "SELECT count(*) AS n FROM log_api"), [{"n": 0}])
        response = self.client.get("/my/api-usage-read?days=1", headers={"Authorization": f"Bearer {self.token}"})
        self.assertEqual(response.status_code, 503, response.text)
