"""HTTP coverage for the remaining routes: permissions, CRUD, messages, admin tools, auth, missing services.

Same real-app boot as test_http.py (support.AppTestCase), against a throwaway database.
"""
import csv
import functools
import gc
import io
import json
import time
import warnings
from contextlib import redirect_stdout
from urllib.parse import urlsplit

from fastapi.routing import APIRoute

from tests.integration.support import AppTestCase
from tests.integration.support import REPO_ROOT
from tests.integration.support import app_login
from tests.integration.support import fetch
from tests.integration.support import requires_postgres

FILE = ("rows.csv", b"key\n1\n", "text/csv")

# Routes that need a service the test app does not configure: (method, path, request kwargs, expected 500 message).
MISSING_SERVICE_ROUTES = [
    ("post", "/admin/blob-container-sas-create", {"params": {"service": "azure", "container": "c"}}, "azure blob client not initialized"),
    ("post", "/admin/blob-preview-url-read", {"json": {"service": "s3", "urls": ["https://b.s3.amazonaws.com/x"]}}, "s3 blob client not initialized"),
    ("get", "/admin/blob-container-read", {"params": {"service": "s3"}}, "s3 blob client not initialized"),
    ("post", "/admin/blob-container-write", {"params": {"service": "s3", "mode": "create", "container": "c"}}, "s3 blob client not initialized"),
    ("post", "/admin/blob-delete-url", {"json": {"service": "s3", "url": ["https://b.s3.amazonaws.com/x"]}}, "s3 blob client not initialized"),
    ("post", "/admin/postgres-query-ai", {"json": {"question": "count users"}}, "gemini client not initialized"),
    ("post", "/admin/mssql-query-runner-write", {"json": {"sql": "select 1"}}, "MSSQL client not initialized"),
    ("post", "/admin/mssql-query-runner-read", {"json": {"sql": "select 1"}}, "MSSQL client not initialized"),
    ("post", "/admin/mssql-query-runner-read-export", {"json": {"sql": "select 1"}}, "MSSQL client not initialized"),
    ("post", "/admin/clickhouse-query-runner-write", {"json": {"sql": "select 1"}}, "clickhouse client not initialized"),
    ("post", "/admin/clickhouse-query-runner-read", {"json": {"sql": "select 1"}}, "clickhouse client not initialized"),
    ("post", "/admin/clickhouse-query-runner-read-export", {"json": {"sql": "select 1"}}, "clickhouse client not initialized"),
    ("post", "/admin/clickhouse-query-ai", {"json": {"question": "q"}}, "clickhouse client not initialized"),
    ("post", "/my/blob-preview-url-read", {"json": {"service": "s3", "urls": ["x"]}}, "s3 blob client not initialized"),
    ("post", "/my/blob-delete-url", {"json": {"service": "s3", "url": ["x"]}}, "s3 blob client not initialized"),
    ("post", "/my/object-create", {"params": {"table": "test", "mode": "redis"}, "json": {"title": "queued"}}, "redis producer client not initialized"),
    ("post", "/private/email-send", {"json": {"service": "ses", "sender": "a@b.test", "to": ["x@y.test"], "subject": "s", "text": "t"}}, "SES client not initialized"),
    ("post", "/private/blob-upload-file", {"data": {"service": "s3", "container": "c"}, "files": {"file": FILE}}, "s3 blob client not initialized"),
    ("post", "/private/blob-upload-presigned", {"params": {"service": "s3", "container": "c"}}, "s3 blob client not initialized"),
    ("post", "/public/otp-send-email", {"json": {"service": "ses", "email": "x@y.test"}}, "config_otp_email_sender not configured"),
    ("post", "/public/otp-send-mobile", {"json": {"service": "sns", "mobile": "+911234567890"}}, "SNS client not initialized"),
    ("post", "/public/otp-send-mobile-sns-template", {"json": {"mobile": "+911234567890"}}, "config_sns_otp_template not configured"),
    ("post", "/auth/login-password", {"json": {"password": "x"}}, "config_login_password not configured"),
]


@requires_postgres
class HttpRouteTests(AppTestCase):
    @classmethod
    def setUpClass(cls):
        cls.db_name, cls.url = cls.database_create()
        # "/" serves config_root_html_path, which is relative to the working directory; the test app runs from a temp dir
        cls.app_boot(env={"config_root_html_path": str(REPO_ROOT / "static" / "home.html")})
        cls.app.state.config_api["POST /admin/postgres-query-runner-write"]["is_active"] = True    # shipped off; a project turns it on in config_extend.py
        cls.admin = app_login(cls.client, path="/auth/login-username-password", body={"username": "admin", "password": "root-test-password"})
        cls.alice = app_login(cls.client, path="/auth/signup-username-password", body={"role": 5, "username": "alice", "password": "alice-pass"})
        cls.bob = app_login(cls.client, path="/auth/signup-username-password", body={"role": 5, "username": "bob", "password": "bob-pass"})
        cls.alice_id = cls.client.get("/my/profile", headers=cls.auth(cls.alice)).json()["message"]["id"]
        cls.bob_id = cls.client.get("/my/profile", headers=cls.auth(cls.bob)).json()["message"]["id"]

    @staticmethod
    def auth(token):
        return {"Authorization": f"Bearer {token}"}

    def message(self, response, status=200):
        self.assertEqual(response.status_code, status, response.text)
        return response.json()["message"]

    # 1. admin permission matrix
    def test_every_admin_route_is_401_without_token_and_403_for_users(self):
        admin_routes = [(route.path, method.lower()) for route in self.app.state.func_app_route_list(app=self.app) if isinstance(route, APIRoute) and route.path.startswith("/admin/") for method in route.methods]
        self.assertGreater(len(admin_routes), 20)
        for path, method in admin_routes:
            with self.subTest(path=path):
                anonymous = getattr(self.client, method)(path)
                self.assertEqual(anonymous.status_code, 401, anonymous.text)
                user = getattr(self.client, method)(path, headers=self.auth(self.alice))
                self.assertEqual((user.status_code, user.json()["message"]), (403, "permission denied"))

    def test_openapi_dropdowns_come_from_the_schema(self):
        paths = self.client.get("/openapi.json").json()["paths"]
        enum = lambda path, method, name: next(p["schema"].get("enum") for p in paths[path][method]["parameters"] if p["name"] == name)
        self.assertEqual(enum("/my/object-read", "get", "ownership_column"), ["created_by_id", "received_by_id", "user_id"])    # created_by_id, then every column whose ownership lists read
        self.assertEqual(enum("/my/object-update", "put", "ownership_column"), ["created_by_id"])
        self.assertEqual(enum("/my/object-delete", "delete", "ownership_column"), ["created_by_id", "received_by_id"])
        brokers = self.app.state.config_queue_brokers
        self.assertEqual((enum("/my/object-create", "post", "mode"), enum("/admin/object-update", "put", "mode")), (["now", "buffer", *brokers], ["now", *brokers]))
        for path in ("/my/object-delete", "/admin/object-delete", "/my/user-delete", "/admin/user-delete"):
            with self.subTest(path=path): self.assertNotIn("mode", [p["name"] for p in paths[path]["delete"]["parameters"]])    # a delete deletes

    def test_a_user_soft_delete_and_restore_are_updates_filled_by_atom(self):
        carol = app_login(self.client, path="/auth/signup-username-password", body={"role": 5, "username": "carol", "password": "carol-pass"})
        carol_id = self.client.get("/my/profile", headers=self.auth(carol)).json()["message"]["id"]
        self.assertEqual(self.message(self.client.put("/admin/user-update", json={"id": carol_id, "deleted_at": "2020-01-01"}, headers=self.auth(self.admin))), "user updated")
        [row] = fetch(self.url, "SELECT deleted_at > now() - interval '1 minute' AS now_stamped, deleted_by_id FROM users WHERE id = $1", carol_id)
        self.assertEqual(row, {"now_stamped": True, "deleted_by_id": 1})    # the database clock, not the request's 2020; the admin from the token
        self.assertEqual(fetch(self.url, "SELECT type, created_by_id FROM log_users_delete WHERE user_id = $1 ORDER BY id", carol_id), [{"type": 1, "created_by_id": 1}])
        first = fetch(self.url, "SELECT deleted_at FROM users WHERE id = $1", carol_id)
        self.message(self.client.put("/admin/user-update", json={"id": carol_id, "deleted_at": "again"}, headers=self.auth(self.admin)))
        self.assertEqual(fetch(self.url, "SELECT deleted_at FROM users WHERE id = $1", carol_id), first)    # already deleted: keeps its first deletion
        self.assertIn("deleted_by_id", self.message(self.client.put("/admin/user-update", json={"id": carol_id, "deleted_by_id": 5}, headers=self.auth(self.admin)), 400))
        self.message(self.client.put("/admin/user-update", json={"id": carol_id, "deleted_at": None}, headers=self.auth(self.admin)))
        self.assertEqual(fetch(self.url, "SELECT deleted_at, deleted_by_id FROM users WHERE id = $1", carol_id), [{"deleted_at": None, "deleted_by_id": None}])
        self.message(self.client.put("/my/user-update", json={"deleted_at": "now"}, headers=self.auth(carol)))
        self.assertEqual(fetch(self.url, "SELECT deleted_by_id FROM users WHERE id = $1", carol_id), [{"deleted_by_id": carol_id}])    # the user themself
        self.assertIn("root user deleted_at cannot be updated", self.message(self.client.put("/admin/user-update", json={"id": 1, "deleted_at": "now"}, headers=self.auth(self.admin)), 400))
        for path, params in (("/admin/user-delete", {"id": carol_id, "mode": "soft"}), ("/my/user-delete", {"mode": "soft"})):
            with self.subTest(path=path): self.assertIn("mode was removed", self.message(self.client.delete(path, params=params, headers=self.auth(self.alice if path.startswith("/my") else self.admin)), 400))
        self.assertEqual(fetch(self.url, "SELECT count(*) AS n FROM users WHERE id = $1", carol_id), [{"n": 1}])    # an old mode=soft never hard deletes

    def test_an_object_soft_delete_is_an_update_and_a_delete_deletes(self):
        ids = self.message(self.client.post("/my/object-create", params={"table": "message"}, json={"obj_list": [{"received_by_id": self.bob_id, "description": "soft 1"}, {"received_by_id": self.bob_id, "description": "soft 2"}]}, headers=self.auth(self.alice)))
        update = lambda token, body, params=None, status=200: self.message(self.client.put("/my/object-update", params={"table": "message", **(params or {})}, json=body, headers=self.auth(token)), status)
        self.assertEqual(sorted(update(self.alice, {"obj_list": [{"id": i, "deleted_at": "2020-01-01"} for i in ids]})), sorted(ids))
        rows = fetch(self.url, "SELECT deleted_at > now() - interval '1 minute' AS now_stamped, deleted_by_id, updated_by_id FROM message WHERE id = ANY($1::bigint[])", ids)
        self.assertEqual(rows, [{"now_stamped": True, "deleted_by_id": self.alice_id, "updated_by_id": self.alice_id}] * 2)
        self.assertEqual(update(self.bob, {"id": ids[0], "deleted_at": None}), [])    # /my reaches only the caller's rows
        update(self.alice, {"id": ids[0], "deleted_at": None})
        self.assertEqual(fetch(self.url, "SELECT deleted_at, deleted_by_id FROM message WHERE id = $1", ids[0]), [{"deleted_at": None, "deleted_by_id": None}])
        self.assertIn("broker was removed", update(self.alice, {"id": ids[0], "description": "x"}, params={"broker": "redis"}, status=400))
        self.assertIn("deleted_at", self.message(self.client.post("/my/object-create", params={"table": "message"}, json={"received_by_id": self.bob_id, "description": "x", "deleted_at": "now"}, headers=self.auth(self.alice)), 400))    # a create never sends it
        rule = self.app.state.cache_postgres_table_rule["master"]["message"]["my"]
        rule.remove("delete")
        try: self.assertIn("my delete not allowed for table: message", update(self.alice, {"id": ids[0], "deleted_at": "now"}, status=403))    # update alone is not enough
        finally: rule.append("delete")
        self.assertIn("mode was removed", self.message(self.client.delete("/my/object-delete", params={"table": "message", "ids": ids[0], "mode": "soft"}, headers=self.auth(self.alice)), 400))
        self.assertEqual(self.message(self.client.delete("/my/object-delete", params={"table": "message", "ids": ",".join(map(str, ids))}, headers=self.auth(self.alice))), "2 ids deleted")
        self.assertEqual(fetch(self.url, "SELECT count(*) AS n FROM message WHERE id = ANY($1::bigint[])", ids), [{"n": 0}])

    def test_audit_columns_never_come_from_a_my_or_public_request(self):
        for path, params in (("/my/object-create", {"table": "test"}), ("/public/object-create", {"table": "test"})):
            with self.subTest(path=path): self.assertIn("deleted_at: not writable by", self.message(self.client.post(path, params=params, json={"title": "x", "deleted_at": "2020-01-01"}, headers=self.auth(self.alice)), 400))


    def test_admin_routes_root_holds_every_id_others_need_a_grant(self):
        admin_ids = sorted(cfg["id"] for key, cfg in self.app.state.config_api.items() if key.partition(" ")[2].startswith("/admin/"))
        self.assertEqual(fetch(self.url, "SELECT permissions FROM users WHERE id = 1"), [{"permissions": admin_ids}])    # set at startup
        # a role is nothing: another role 1 user without grants is refused
        self.message(self.client.post("/admin/user-create", json={"role": 1, "username": "admin2", "password": "admin2-pass"}, headers=self.auth(self.admin)))
        admin2 = app_login(self.client, path="/auth/login-username-password", body={"username": "admin2", "password": "admin2-pass"})
        self.assertEqual(self.message(self.client.get("/admin/object-read", params={"table": "test"}, headers=self.auth(admin2)), 403), "permission denied")
        # a user granted one route id gets that route only
        [row_id] = self.message(self.client.post("/my/object-create", params={"table": "test"}, json={"title": "alice's"}, headers=self.auth(self.alice)))
        self.message(self.client.put("/admin/user-update", json={"id": self.bob_id, "permissions": [66]}, headers=self.auth(self.admin)))    # /admin/object-update
        self.assertEqual(self.message(self.client.put("/admin/user-update", json={"id": self.bob_id, "permissions": [999]}, headers=self.auth(self.admin)), 400).count("not ids of routes with user_check_permission"), 1)
        bob = app_login(self.client, path="/auth/login-username-password", body={"username": "bob", "password": "bob-pass"})
        self.assertEqual(self.message(self.client.put("/admin/object-update", params={"table": "test"}, json={"id": row_id, "title": "by bob"}, headers=self.auth(bob))), [row_id])
        self.assertEqual(fetch(self.url, "SELECT title, created_by_id, updated_by_id FROM test WHERE id = $1", row_id), [{"title": "by bob", "created_by_id": self.alice_id, "updated_by_id": self.bob_id}])
        self.assertEqual(self.message(self.client.get("/admin/object-read", params={"table": "test"}, headers=self.auth(bob)), 403), "permission denied")    # update only: no read
        self.assertEqual(self.message(self.client.put("/admin/user-update", json={"id": self.alice_id, "city": "Goa"}, headers=self.auth(bob)), 403), "permission denied")
        # revoked: the write route checks live, so the same token stops at once
        self.message(self.client.put("/admin/user-update", json={"id": self.bob_id, "permissions": None}, headers=self.auth(self.admin)))
        self.assertEqual(self.message(self.client.put("/admin/object-update", params={"table": "test"}, json={"id": row_id, "title": "again"}, headers=self.auth(bob)), 403), "permission denied")
        [admin2_id] = [row["id"] for row in fetch(self.url, "SELECT id FROM users WHERE username = 'admin2'")]
        self.message(self.client.put("/admin/user-update", json={"id": admin2_id, "role": 9}, headers=self.auth(self.admin)))    # other tests expect admin as the only role 1 user

    def test_public_create_honeypot(self):
        self.assertEqual(self.message(self.client.post("/public/object-create", params={"table": "test"}, json={"title": "bot", "website": "http://spam.test"}), 400), "refused")    # the hidden honeypot field, filled
        [public_id] = self.message(self.client.post("/public/object-create", params={"table": "test"}, json={"title": "person", "website": ""}))
        self.assertEqual(fetch(self.url, "SELECT title, created_by_id FROM test WHERE id = $1", public_id), [{"title": "person", "created_by_id": None}])    # an empty one is dropped

    def test_admin_user_update_obj_list_is_all_or_nothing(self):
        users = "SELECT id, city, job_title, updated_by_id FROM users WHERE id = ANY($1) ORDER BY id"
        ids = sorted([self.alice_id, self.bob_id])
        body = {"obj_list": [{"id": self.alice_id, "city": "Pune"}, {"id": self.bob_id, "job_title": "Lead"}]}    # different columns per user
        self.assertEqual(self.message(self.client.put("/admin/user-update", json=body, headers=self.auth(self.admin))), "2 users updated")
        self.assertEqual(fetch(self.url, users, ids), sorted([{"id": self.alice_id, "city": "Pune", "job_title": None, "updated_by_id": 1}, {"id": self.bob_id, "city": None, "job_title": "Lead", "updated_by_id": 1}], key=lambda r: r["id"]))
        body = {"obj_list": [{"id": self.alice_id, "city": "Delhi"}, {"id": 999999, "city": "Goa"}]}
        self.assertEqual(self.message(self.client.put("/admin/user-update", json=body, headers=self.auth(self.admin)), 404), "user not found: [999999]")
        self.assertEqual(fetch(self.url, "SELECT city FROM users WHERE id = $1", self.alice_id), [{"city": "Pune"}])    # rolled back
        self.message(self.client.put("/admin/user-update", json={"obj_list": [{"id": self.alice_id, "city": None}, {"id": self.bob_id, "job_title": None}]}, headers=self.auth(self.admin)))

    def test_admin_user_create_takes_other_users_columns_in_one_go(self):
        create = lambda body: self.client.post("/admin/user-create", json={"role": 5, "password": "dave-pass", **body}, headers=self.auth(self.admin))
        for column, value in (("oidc_google", "g1"), ("email", "d@x.io"), ("permissions", [86]), ("created_at", "2026-01-01"), ("verified_at", "2026-01-01"), ("deactivated_at", "2026-01-01"), ("id", 5)):
            with self.subTest(column=column):
                self.assertIn(f"{column} cannot be set when creating a user", self.message(create({"username": "dave", column: value}), 400))
        self.assertIn("does not exist", self.message(create({"username": "dave", "no_such_column": 1}), 400))
        self.assertEqual(fetch(self.url, "SELECT count(*) AS n FROM users WHERE username = 'dave'"), [{"n": 0}])    # nothing half-created
        user_id = self.message(create({"username": "dave", "city": "Pune", "job_title": "Lead"}))["id"]
        self.assertEqual(fetch(self.url, "SELECT role, city, job_title, created_by_id FROM users WHERE id = $1", user_id), [{"role": 5, "city": "Pune", "job_title": "Lead", "created_by_id": 1}])
        self.assertTrue(fetch(self.url, "SELECT password FROM users WHERE id = $1", user_id)[0]["password"].startswith("$argon2"))    # hashed, never stored as sent

    # 2. CRUD lifecycle and ownership
    def test_my_crud_lifecycle_and_ownership(self):
        [row_id] = self.message(self.client.post("/my/object-create", params={"table": "test"}, json={"title": "mine"}, headers=self.auth(self.alice)))
        self.assertEqual(self.message(self.client.put("/my/object-update", params={"table": "test"}, json={"id": row_id, "title": "hacked"}, headers=self.auth(self.bob))), [])
        self.assertEqual(self.message(self.client.delete("/my/object-delete", params={"table": "test", "ids": [row_id]}, headers=self.auth(self.bob))), "0 ids deleted")
        self.assertEqual(fetch(self.url, "SELECT title FROM test WHERE id = $1", row_id), [{"title": "mine"}])
        self.assertEqual(self.message(self.client.put("/my/object-update", params={"table": "test"}, json={"id": row_id, "title": "edited"}, headers=self.auth(self.alice))), [row_id])
        read = self.message(self.client.get("/my/object-read", params={"table": "test", "filter": json.dumps([f"id = {row_id}"])}, headers=self.auth(self.alice)))
        self.assertEqual([(r["title"], r["updated_by_id"]) for r in read["obj_list"]], [("edited", self.alice_id)])
        self.assertEqual(self.message(self.client.delete("/my/object-delete", params={"table": "test", "ids": [row_id]}, headers=self.auth(self.alice))), "1 ids deleted")

    def test_object_read_pages_after_the_last_id(self):
        ids = self.message(self.client.post("/my/object-create", params={"table": "test"}, json={"obj_list": [{"title": f"page-{i}"} for i in range(5)]}, headers=self.auth(self.alice)))
        read = lambda **params: self.message(self.client.get("/my/object-read", params={"table": "test", "filter": json.dumps(["title ilike page-%"]), "order": "id desc", "limit": 2, **params}, headers=self.auth(self.alice)))
        seen, after = [], None
        while True:
            page = read(**({"after": after} if after else {}))
            seen += [r["id"] for r in page["obj_list"]]
            if page["after"] is None: break
            after = page["after"]
        self.assertEqual(seen, sorted(ids, reverse=True))    # every row once, newest first, no OFFSET
        self.assertEqual(self.message(self.client.get("/my/object-read", params={"table": "test", "order": "title asc", "after": after}, headers=self.auth(self.alice)), 400), "after does not belong to this list: start from the first page")
        jump = read(page=2)    # page jumps with OFFSET; its after goes on with the cursor
        self.assertEqual([r["id"] for r in jump["obj_list"]], sorted(ids, reverse=True)[2:4])
        self.assertEqual([r["id"] for r in read(after=jump["after"])["obj_list"]], sorted(ids, reverse=True)[4:])
        self.assertEqual(self.message(self.client.get("/my/object-read", params={"table": "test", "page": 2, "after": jump["after"]}, headers=self.auth(self.alice)), 400), "send page or after, not both")
        self.assertEqual(self.message(self.client.get("/my/object-read", params={"table": "test", "limit": 100, "page": 102}, headers=self.auth(self.alice)), 400), "page reaches past 10,000 rows: page on with after")

    def test_object_read_export_streams_only_the_callers_rows_as_csv(self):
        self.client.post("/my/object-create", params={"table": "test"}, json={"obj_list": [{"title": "alice-export-1"}, {"title": "=HYPERLINK(1)"}]}, headers=self.auth(self.alice))
        self.client.post("/my/object-create", params={"table": "test"}, json={"title": "bob-export"}, headers=self.auth(self.bob))
        response = self.client.get("/my/object-read-export", params={"table": "test", "column": "id,title,created_by_id"}, headers=self.auth(self.alice))
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.headers["content-type"].split(";")[0], "text/csv")
        self.assertIn('filename="test.csv"', response.headers["content-disposition"])
        rows = list(csv.DictReader(io.StringIO(response.text)))
        titles = {r["title"] for r in rows}
        self.assertIn("alice-export-1", titles)
        self.assertIn("'=HYPERLINK(1)", titles)    # spreadsheet formulas are neutralised
        self.assertNotIn("bob-export", titles)
        self.assertEqual({r["created_by_id"] for r in rows}, {str(self.alice_id)})

    def test_object_read_export_rejects_bad_input_before_streaming(self):
        self.assertEqual(self.client.get("/my/object-read-export", params={"table": "test"}).status_code, 401)
        self.assertEqual(self.message(self.client.get("/my/object-read-export", params={"table": "users"}, headers=self.auth(self.alice)), 403), "my read not allowed for table: users (add \"users\" to control.tier.my.read in config_postgres_schema_master)")
        self.assertEqual(self.message(self.client.get("/my/object-read-export", params={"table": "test", "page": 2}, headers=self.auth(self.alice)), 400), "request contains unknown parameters")
        self.assertEqual(self.message(self.client.get("/my/object-read-export", params={"table": "test", "limit": 0}, headers=self.auth(self.alice)), 400), "Rows must be between 1 and 1,000,000.")
        self.assertEqual(self.client.get("/my/object-read-export", params={"table": "test", "column": "password"}, headers=self.auth(self.alice)).status_code, 400)

    def test_public_private_admin_exports_follow_their_read_rules(self):
        self.client.post("/my/object-create", params={"table": "test"}, json={"title": "shared-export"}, headers=self.auth(self.alice))
        csv_rows = lambda response: list(csv.DictReader(io.StringIO(response.text)))
        public = self.client.get("/public/object-read-export", params={"table": "test", "column": "id,title"})
        self.assertEqual(public.status_code, 200, public.text)
        self.assertIn("shared-export", {r["title"] for r in csv_rows(public)})
        self.assertEqual(self.message(self.client.get("/public/object-read-export", params={"table": "users"}), 403), "public read not allowed for table: users (add \"users\" to control.tier.public.read in config_postgres_schema_master)")
        self.assertEqual(self.client.get("/private/object-read-export", params={"table": "test"}).status_code, 401)
        private = self.client.get("/private/object-read-export", params={"table": "test", "column": "id,title"}, headers=self.auth(self.bob))
        self.assertIn("shared-export", {r["title"] for r in csv_rows(private)})
        self.assertEqual(self.client.get("/admin/object-read-export", params={"table": "users"}, headers=self.auth(self.alice)).status_code, 403)
        admin = self.client.get("/admin/object-read-export", params={"table": "users"}, headers=self.auth(self.admin))
        self.assertEqual(admin.status_code, 200, admin.text)
        header = admin.text.splitlines()[0].split(",")
        self.assertIn("username", header)
        self.assertNotIn("password", header)    # blocked columns never leave, even for admins
        # label=true writes int_mapping codes as words; a relation is one more column (a user id as its username)
        labeled = self.client.get("/admin/object-read-export", params={"table": "users", "column": "id,role", "filter": '["id = 1"]', "label": "true"}, headers=self.auth(self.admin))
        self.assertEqual([r["role"] for r in csv_rows(labeled)], ["Admin"])
        related = self.client.get("/admin/object-read-export", params={"table": "test", "column": "title", "filter": '["title = shared-export"]', "relation": '["created_by_id,users,id,fetch,username"]'}, headers=self.auth(self.admin))
        self.assertEqual(related.status_code, 200, related.text)
        self.assertEqual({r["created_by_id_username"] for r in csv_rows(related)}, {"alice"})

    def test_my_delete_all_only_removes_own_rows(self):
        self.client.post("/my/object-create", params={"table": "test"}, json={"obj_list": [{"title": "bob-1"}, {"title": "bob-2"}]}, headers=self.auth(self.bob))
        self.client.post("/my/object-create", params={"table": "test"}, json={"title": "alice-keeps"}, headers=self.auth(self.alice))
        result = self.message(self.client.delete("/my/object-delete-all", params={"table": "test"}, headers=self.auth(self.bob)))
        self.assertEqual((result["deleted_count"], result["has_more"]), (2, False))
        self.assertEqual(fetch(self.url, "SELECT count(*) AS n FROM test WHERE created_by_id = $1", self.bob_id), [{"n": 0}])
        self.assertEqual(fetch(self.url, "SELECT count(*) AS n FROM test WHERE title = 'alice-keeps'"), [{"n": 1}])

    def test_admin_crud_lifecycle(self):
        [row_id] = self.message(self.client.post("/admin/object-create", params={"table": "test"}, json={"title": "by admin"}, headers=self.auth(self.admin)))
        self.assertEqual(self.message(self.client.put("/admin/object-update", params={"table": "test"}, json={"id": row_id, "title": "admin edit"}, headers=self.auth(self.admin))), [row_id])
        self.assertEqual(fetch(self.url, "SELECT title FROM test WHERE id = $1", row_id), [{"title": "admin edit"}])
        self.assertEqual(self.message(self.client.delete("/admin/object-delete", params={"table": "test", "ids": [row_id]}, headers=self.auth(self.admin))), "1 ids deleted")

    def test_public_and_private_reads_respect_table_allowlists(self):
        self.message(self.client.post("/public/object-create", params={"table": "test"}, json={"title": "public row"}))
        self.assertEqual(self.message(self.client.post("/public/object-create", params={"table": "task"}, json={"title": "x"}), 403), "public create not allowed for table: task (add \"task\" to control.tier.public.create in config_postgres_schema_master)")
        titles = [r["title"] for r in self.message(self.client.get("/private/object-read", params={"table": "test"}, headers=self.auth(self.alice)))["obj_list"]]
        self.assertIn("public row", titles)
        self.assertEqual(self.message(self.client.get("/private/object-read", params={"table": "users"}, headers=self.auth(self.alice)), 403), "private read not allowed for table: users (add \"users\" to control.tier.private.read in config_postgres_schema_master)")
        users = self.message(self.client.get("/private/user-read", headers=self.auth(self.alice)))["obj_list"]
        self.assertTrue({"alice", "bob"} <= {u["username"] for u in users})
        self.assertEqual({k for u in users for k in u}, {"id", "username", "name", "role", "permissions", "created_at", "deactivated_at"})

    def test_user_read_filters_pages_and_blocks_other_columns(self):
        def users(**params):
            return self.message(self.client.get("/private/user-read", params={key: json.dumps(value) if key == "filter" else value for key, value in params.items()}, headers=self.auth(self.alice)))

        expected_role_users = fetch(self.url, "SELECT id, username FROM users WHERE role = 5 ORDER BY id")
        self.assertEqual(sorted(({"id": u["id"], "username": u["username"]} for u in users(filter=["role = 5"])["obj_list"]), key=lambda user: user["id"]), expected_role_users)
        self.assertEqual([u["username"] for u in users(filter=["role = 1"])["obj_list"]], ["admin"])
        self.assertEqual({u["id"] for u in users(filter=["role in 1,5"], limit=1000)["obj_list"]}, {u["id"] for u in fetch(self.url, "SELECT id FROM users WHERE role IN (1, 5)")})
        self.assertEqual(users(filter=["role = 20"]), {"obj_list": [], "after": None})
        active = fetch(self.url, "SELECT id FROM users WHERE deactivated_at IS NULL")
        self.assertEqual({u["id"] for u in users(filter=["deactivated_at is null"], limit=1000)["obj_list"]}, {u["id"] for u in active})
        self.assertEqual({u["id"] for u in users(filter=["username ilike %alic%"])["obj_list"]}, {u["id"] for u in fetch(self.url, "SELECT id FROM users WHERE username ILIKE '%alic%'")})
        all_users = users(limit=1000)["obj_list"]
        self.assertEqual([u["id"] for u in all_users], [u["id"] for u in fetch(self.url, "SELECT id FROM users ORDER BY id DESC")])
        # one user a page, after the cursor: every user once, in the order of one big page
        seen, after = [], None
        while True:
            result = users(limit=1, **({"after": after} if after else {}))
            seen += result["obj_list"]
            if (after := result["after"]) is None: break
        self.assertEqual(seen, all_users)
        # other users columns are hidden from the filter and the order too, so their values can't be guessed
        for params in ({"filter": ["password is not null"]}, {"filter": ["email is null"]}, {"filter": [{"_or": [{"email": "is,null"}, {"id": ">,0"}]}]}, {"order": "email desc"}):
            with self.subTest(params=params):
                self.message(self.client.get("/private/user-read", params={key: json.dumps(value) if key == "filter" else value for key, value in params.items()}, headers=self.auth(self.alice)), 400)
        for params in ({"role": "5"}, {"table": "test"}, {"column": "password"}, {"relation": "[]"}):
            with self.subTest(params=params):
                self.message(self.client.get("/private/user-read", params=params, headers=self.auth(self.alice)), 400)
        self.message(self.client.get("/private/user-read"), 401)

    def test_object_read_group_column_gives_the_first_page_of_each_value(self):
        # a board: the first page of each value of a column in one call, every asked value present; a value's next page is a plain read with its after
        self.message(self.client.post("/public/object-create", params={"table": "test"}, json={"obj_list": [{"title": "board", "type": 7}] * 3 + [{"title": "board", "type": 8}]}))
        def read(**params):
            return self.message(self.client.get("/private/object-read", params={key: json.dumps(value) if key in ("filter", "group_values") else value for key, value in params.items()}, headers=self.auth(self.alice)))
        result = read(table="test", group_column="type", group_values=[7, 8, 9, "7"], filter=["title = board"], limit=2, column="id,type")    # 7 and "7" are one group
        expected = {value: [r["id"] for r in fetch(self.url, "SELECT id FROM test WHERE title = 'board' AND type = $1 ORDER BY id DESC", value)] for value in (7, 8, 9)}
        self.assertEqual(set(result["groups"]), {"7", "8", "9"})
        self.assertEqual([r["id"] for r in result["groups"]["7"]["obj_list"]], expected[7][:2])
        self.assertEqual({k for r in result["groups"]["7"]["obj_list"] for k in r}, {"id", "type"})
        self.assertEqual([r["id"] for r in result["groups"]["8"]["obj_list"]], expected[8])
        self.assertEqual(result["groups"]["9"], {"obj_list": [], "after": None})
        self.assertIsNone(result["groups"]["8"]["after"])
        rest = read(table="test", filter=["title = board", "type = 7"], after=result["groups"]["7"]["after"], limit=2)
        self.assertEqual([r["id"] for r in rest["obj_list"]], expected[7][2:])
        for params, status in (({"group_column": "type"}, 400), ({"group_column": "password", "group_values": [1]}, 400), ({"group_column": "type", "group_values": [7], "page": 2}, 400), ({"group_column": "nope", "group_values": [1]}, 400), ({"group_column": "type", "group_values": list(range(51))}, 400), ({"group_column": "type", "group_values": [7, None]}, 400)):
            with self.subTest(params=params):
                self.message(self.client.get("/private/object-read", params={"table": "test", **{key: json.dumps(value) if key == "group_values" else value for key, value in params.items()}}, headers=self.auth(self.alice)), status)

    def test_groupby_and_distinct_on_public_and_private(self):
        self.message(self.client.post("/public/object-create", params={"table": "test"}, json={"obj_list": [{"title": "grouped"}, {"title": "grouped"}]}))
        filter_grouped = json.dumps(["title = grouped"])
        for scope, headers in (("public", {}), ("private", self.auth(self.alice))):
            with self.subTest(scope=scope):
                groupby = self.message(self.client.get(f"/{scope}/table-column-groupby", params={"table": "test", "column": json.dumps(["title"]), "filter": filter_grouped}, headers=headers))
                self.assertEqual(groupby["obj_list"], [{"title": "grouped", "count": 2}])
                distinct = self.message(self.client.get(f"/{scope}/table-column-distinct", params={"table": "test", "column": "title", "filter": filter_grouped}, headers=headers))
                self.assertEqual(distinct["item_list"], ["grouped"])

    # 3. messages
    def test_message_inbox_thread_and_mark_read(self):
        self.message(self.client.post("/my/object-create", params={"table": "message"}, json={"received_by_id": self.bob_id, "description": "hi bob"}, headers=self.auth(self.alice)))
        unread = self.message(self.client.get("/my/message-inbox-read", params={"mode": "unread"}, headers=self.auth(self.bob)))["obj_list"]
        self.assertEqual([m["description"] for m in unread], ["hi bob"])
        thread = self.message(self.client.get("/my/message-thread-read", params={"user_id": self.alice_id}, headers=self.auth(self.bob)))["obj_list"]
        self.assertEqual([m["description"] for m in thread], ["hi bob"])
        self.assertEqual(self.message(self.client.get("/my/message-inbox-read", params={"mode": "unread"}, headers=self.auth(self.bob)))["obj_list"], [])
        self.assertEqual(fetch(self.url, "SELECT read_at IS NOT NULL AS is_read FROM message WHERE description = 'hi bob'"), [{"is_read": True}])

    def test_message_inbox_keeps_each_pair_apart_and_skips_soft_deleted(self):
        # alice's chats with alice-2 and alice+2 have the same id difference: they are still two conversations
        low, high, gone = self.alice_id - 2, self.alice_id + 2, self.alice_id + 3
        for sender, receiver, text in ((self.alice_id, low, "pair low"), (high, self.alice_id, "pair high"), (self.alice_id, gone, "pair gone")):
            fetch(self.url, "INSERT INTO message (created_by_id, received_by_id, description) VALUES ($1, $2, $3)", sender, receiver, text)
        fetch(self.url, "UPDATE message SET deleted_at = now() WHERE description = 'pair gone'")
        inbox = self.message(self.client.get("/my/message-inbox-read", params={"mode": "all", "limit": 100}, headers=self.auth(self.alice)))["obj_list"]
        self.assertEqual(sorted(m["description"] for m in inbox if m["description"].startswith("pair ")), ["pair high", "pair low"])
        self.assertEqual(self.message(self.client.get("/my/message-thread-read", params={"user_id": gone}, headers=self.auth(self.alice)))["obj_list"], [])

    def test_my_user_update_refuses_another_users_id_with_403(self):
        self.assertEqual(self.message(self.client.put("/my/user-update", json={"id": self.bob_id, "name": "x"}, headers=self.auth(self.alice)), 403), "ownership issue: cannot update other users")

    def test_message_delete_thread_removes_only_that_conversation(self):
        dave = app_login(self.client, path="/auth/signup-username-password", body={"role": 5, "username": "thread-dave", "password": "dave-pass"})
        dave_id = self.client.get("/my/profile", headers=self.auth(dave)).json()["message"]["id"]
        erin = app_login(self.client, path="/auth/signup-username-password", body={"role": 5, "username": "thread-erin", "password": "erin-pass"})
        erin_id = self.client.get("/my/profile", headers=self.auth(erin)).json()["message"]["id"]
        for sender, receiver_id, text in ((self.alice, dave_id, "thread a to d"), (dave, self.alice_id, "thread d to a"), (self.alice, erin_id, "thread a to e"), (erin, dave_id, "thread e to d")):
            self.message(self.client.post("/my/object-create", params={"table": "message"}, json={"received_by_id": receiver_id, "description": text}, headers=self.auth(sender)))
        self.assertEqual(self.message(self.client.delete("/my/message-thread-delete", params={"user_id": dave_id}, headers=self.auth(self.alice))), {"deleted_count": 2})    # both directions, sent and received
        self.assertEqual([r["description"] for r in fetch(self.url, "SELECT description FROM message WHERE description LIKE 'thread %' ORDER BY id")], ["thread a to e", "thread e to d"])    # other conversations stay
        self.assertEqual(self.message(self.client.delete("/my/message-thread-delete", params={"user_id": dave_id}, headers=self.auth(self.alice))), {"deleted_count": 0})
        self.assertEqual(self.client.delete("/my/message-thread-delete", params={"user_id": dave_id}).status_code, 401)
        self.message(self.client.delete("/my/message-thread-delete", headers=self.auth(self.alice)), 400)

    # 4. postgres admin tools
    def test_postgres_query_runners(self):
        self.assertEqual(self.message(self.client.post("/admin/postgres-query-runner-read", json={"sql": "SELECT count(*) AS n FROM users WHERE username = 'alice'"}, headers=self.auth(self.admin))), [{"n": 1}])
        self.assertEqual(self.message(self.client.post("/admin/postgres-query-runner-read", json={"sql": "DELETE FROM test"}, headers=self.auth(self.admin)), 400), "Only SELECT/WITH queries are supported")
        export = self.client.post("/admin/postgres-query-runner-read-export", json={"sql": "SELECT username FROM users WHERE username IN ('alice', 'bob') ORDER BY username"}, headers=self.auth(self.admin))
        self.assertEqual((export.status_code, export.headers["content-type"].split(";")[0]), (200, "text/csv"))
        self.assertEqual(export.text.lstrip("\ufeff").split(), ["username", "alice", "bob"])
        self.message(self.client.post("/public/object-create", params={"table": "test"}, json={"title": "runner target"}))
        self.assertEqual(self.message(self.client.post("/admin/postgres-query-runner-write", json={"sql": "UPDATE test SET title = 'runner wrote' WHERE title = 'runner target'"}, headers=self.auth(self.admin))), "UPDATE 1")

    def test_admin_cannot_forge_audit_columns_run_ddl_or_change_itself(self):
        created = self.message(self.client.post("/admin/object-create", params={"table": "test"}, json={"title": "audit target"}, headers=self.auth(self.admin)))
        row_id = created[0] if isinstance(created, list) else fetch(self.url, "SELECT id FROM test WHERE title = 'audit target'")[0]["id"]
        for column, value in (("created_by_id", self.bob_id), ("created_at", "2020-01-01"), ("deleted_by_id", 1)):    # deleted_at alone is sendable on an update (a soft delete)
            with self.subTest(column=column):
                self.assertIn(f"{column}: not writable by admin (set by Atom)", self.message(self.client.put("/admin/object-update", params={"table": "test"}, json={"id": row_id, column: value}, headers=self.auth(self.admin)), 400))
                self.assertIn(f"{column}: not writable by admin (set by Atom)", self.message(self.client.post("/admin/object-create", params={"table": "test"}, json={"title": "x", column: value}, headers=self.auth(self.admin)), 400))
        upload = lambda mode, csv: self.client.post("/admin/postgres-import", params={"mode": mode}, data={"table": "test"}, files={"file": ("rows.csv", csv.encode(), "text/csv")}, headers=self.auth(self.admin))
        self.assertIn("created_by_id: not writable by admin (set by Atom)", self.message(upload("create", f"title,created_by_id\nforged,{self.bob_id}\n"), 400))
        self.assertEqual(fetch(self.url, "SELECT count(*) AS n FROM test WHERE title = 'forged'"), [{"n": 0}])
        self.message(upload("create", "title\nimported by admin\n"))
        self.assertEqual(fetch(self.url, "SELECT created_by_id FROM test WHERE title = 'imported by admin'"), [{"created_by_id": 1}])    # the importing admin, set by Atom
        write = lambda sql: self.client.post("/admin/postgres-query-runner-write", json={"sql": sql}, headers=self.auth(self.admin))
        for sql, message in (("DROP TABLE test", "DROP is not allowed"), ("TRUNCATE test", "TRUNCATE is not allowed"), ("DELETE FROM test", "DELETE needs a WHERE"), ("UPDATE test SET title = 'a' WHERE id = 1; DROP TABLE test", "one statement only")):
            with self.subTest(sql=sql): self.assertIn(message, self.message(write(sql), 400))
        self.assertIn("you cannot change your own permissions", self.message(self.client.put("/admin/user-update", json={"id": 1, "permissions": None}, headers=self.auth(self.admin)), 403))
        for column, value in (("role", 9), ("deactivated_at", "2026-01-01T00:00:00+00:00")):    # root's role and deactivation are refused by the root rule first
            with self.subTest(own=column): self.assertIn(f"root user {column} cannot be updated", self.message(self.client.put("/admin/user-update", json={"id": 1, column: value}, headers=self.auth(self.admin)), 400))

    def test_postgres_info_schema_and_sync(self):
        info = self.message(self.client.get("/admin/postgres-info-read", headers=self.auth(self.admin)))
        self.assertEqual(info["database_name"], self.db_name)
        self.assertIn("users", self.message(self.client.get("/admin/postgres-schema-read", headers=self.auth(self.admin))))
        self.assertEqual(self.message(self.client.post("/admin/cache-sync", headers=self.auth(self.admin))), "done")

    # 5. auth variants
    def test_email_mobile_and_id_ext_password_logins(self):
        fetch(self.url, "UPDATE users SET email = 'alice@example.test', mobile = '+910000000001', id_ext = 'ext-alice' WHERE id = $1", self.alice_id)
        for path, field, value in (("/auth/login-email-password", "email", "alice@example.test"), ("/auth/login-mobile-password", "mobile", "+910000000001"), ("/auth/login-id-ext-password", "id_ext", "ext-alice")):
            with self.subTest(path=path):
                token = self.message(self.client.post(path, json={field: value, "password": "alice-pass"}))["access_token"]
                self.assertEqual(self.message(self.client.get("/my/profile", headers=self.auth(token)))["id"], self.alice_id)
                self.assertEqual(self.message(self.client.post(path, json={field: value, "password": "wrong-pass"}), 400), "invalid credentials")

    def test_otp_verify_and_otp_logins(self):
        # otp rows are inserted directly, as the send routes would after delivering the code
        fetch(self.url, "INSERT INTO otp (otp, email) VALUES (111111, 'verify@example.test')")
        self.assertEqual(self.message(self.client.post("/public/otp-verify", json={"type": "email", "value": "verify@example.test", "otp": 222222}), 400), "invalid otp code")
        self.assertEqual(self.message(self.client.post("/public/otp-verify", json={"type": "email", "value": "verify@example.test", "otp": 111111})), "done")
        self.assertEqual(self.client.get("/public/otp-verify", params={"type": "email", "value": "verify@example.test", "otp": 111111}).status_code, 405)    # the code travels in the body, never the URL
        fetch(self.url, "INSERT INTO otp (otp, email) VALUES (333333, 'otp-user@example.test')")
        email_token = self.message(self.client.post("/auth/login-email-otp", json={"role": 5, "email": "otp-user@example.test", "otp": 333333}))["access_token"]
        self.assertEqual(self.message(self.client.get("/my/profile", headers=self.auth(email_token)))["email"], "otp-user@example.test")
        fetch(self.url, "INSERT INTO otp (otp, mobile) VALUES (444444, '+910000000099')")
        mobile_token = self.message(self.client.post("/auth/login-mobile-otp", json={"role": 5, "mobile": "+910000000099", "otp": 444444}))["access_token"]
        self.assertEqual(self.message(self.client.get("/my/profile", headers=self.auth(mobile_token)))["mobile"], "+910000000099")
        self.assertEqual(fetch(self.url, "SELECT count(*) AS n FROM otp WHERE otp IN (111111, 333333, 444444)"), [{"n": 0}])    # used codes are deleted

    def test_token_refresh_needs_the_refresh_token(self):
        tokens = self.message(self.client.post("/auth/login-username-password", json={"username": "bob", "password": "bob-pass"}))
        self.assertEqual(self.message(self.client.post("/my/token-refresh", headers=self.auth(tokens["access_token"])), 401), "refresh token required")
        refreshed = self.message(self.client.post("/my/token-refresh", headers=self.auth(tokens["refresh_token"])))
        self.assertEqual(self.message(self.client.get("/my/profile", headers=self.auth(refreshed["access_token"])))["id"], self.bob_id)

    def test_token_refresh_refuses_tokens_from_before_a_password_change(self):
        tokens = self.message(self.client.post("/auth/login-username-password", json={"username": "bob", "password": "bob-pass"}))
        password = fetch(self.url, "SELECT password FROM users WHERE id = $1", self.bob_id)[0]["password"]
        try:
            fetch(self.url, "UPDATE users SET password = 'changed elsewhere' WHERE id = $1", self.bob_id)    # any change, even raw SQL, is dated by the database
            self.assertIsNotNone(fetch(self.url, "SELECT password_changed_at FROM users WHERE id = $1", self.bob_id)[0]["password_changed_at"])
            fetch(self.url, "UPDATE users SET password_changed_at = now() + interval '10 seconds' WHERE id = $1", self.bob_id)    # the change after the token, past its whole-second iat and the 5 s clock tolerance
            self.assertEqual(self.message(self.client.post("/my/token-refresh", headers=self.auth(tokens["refresh_token"])), 401), "password changed since this token was issued: log in again")
        finally:
            fetch(self.url, "UPDATE users SET password = $2 WHERE id = $1", self.bob_id, password)
            fetch(self.url, "UPDATE users SET password_changed_at = NULL WHERE id = $1", self.bob_id)

    def test_token_refresh_refuses_a_deleted_or_deactivated_account(self):
        tokens = self.message(self.client.post("/auth/login-username-password", json={"username": "bob", "password": "bob-pass"}))
        for column, expected in (("deactivated_at", "account deactivated"), ("deleted_at", "account deleted")):
            with self.subTest(column=column):
                fetch(self.url, "UPDATE users SET deactivated_at = CASE WHEN $2 = 'deactivated_at' THEN now() END, deleted_at = CASE WHEN $2 = 'deleted_at' THEN now() END WHERE id = $1", self.bob_id, column)
                try: self.assertEqual(self.message(self.client.post("/my/token-refresh", headers=self.auth(tokens["refresh_token"])), 403), expected)
                finally: fetch(self.url, "UPDATE users SET deactivated_at = NULL, deleted_at = NULL WHERE id = $1", self.bob_id)

    # 6. missing external services
    def test_routes_needing_unconfigured_services_return_500(self):
        for method, path, kwargs, expected in MISSING_SERVICE_ROUTES:
            token = self.admin if path.startswith("/admin/") else self.alice
            with self.subTest(path=path):
                response = getattr(self.client, method)(path, headers=self.auth(token), **kwargs)
                self.assertEqual((response.status_code, response.json()["message"]), (500, expected))

    def test_message_socket_saves_a_message_and_pushes_it_to_both_users(self):
        self.app.state.config_api["WS /my/message-socket"]["is_active"] = True    # shipped off; a project turns it on in config_extend.py
        try:
            with self.client.websocket_connect("/my/message-socket") as alice, self.client.websocket_connect("/my/message-socket") as bob:
                for socket, token, user_id in ((alice, self.alice, self.alice_id), (bob, self.bob, self.bob_id)):
                    socket.send_text(json.dumps({"token": token}))
                    self.assertEqual(json.loads(socket.receive_text()), {"type": "connected", "message": {"user_id": user_id}})
                alice.send_text(json.dumps({"received_by_id": self.alice_id, "description": "to myself"}))
                self.assertEqual(json.loads(alice.receive_text()), {"type": "error", "message": "received_by_id must be another user's id"})
                alice.send_text(json.dumps({"received_by_id": self.bob_id, "description": "hello bob"}))
                sent, received = json.loads(alice.receive_text()), json.loads(bob.receive_text())
            self.assertEqual((sent["type"], sent["message"]["description"]), ("message", "hello bob"))
            self.assertEqual(received, sent)
            self.assertEqual(fetch(self.url, "SELECT created_by_id, received_by_id FROM message WHERE id = $1", sent["message"]["id"]), [{"created_by_id": self.alice_id, "received_by_id": self.bob_id}])
        finally: self.app.state.config_api["WS /my/message-socket"]["is_active"] = False

    def test_pgweb_connects_runs_streams_a_dump_and_disconnects_through_its_route(self):
        self.app.state.config_is_pgweb_enabled = True    # off by default; the test client's Host (testserver) counts as this machine
        def pgweb(status=200, **body):
            response = self.client.post("/pgweb", json=body)
            self.assertEqual(response.status_code, status, response.text)
            return response
        try:
            self.assertEqual(pgweb(400, action="query", sql="SELECT 1").json()["message"], "not_connected")
            connected = pgweb(action="connect", dsn=self.url).json()["message"]
            self.assertIn(urlsplit(connected["connection_url"]).password, (None, "***"))    # the password never comes back: masked, or absent when the URL has none (it may equal the user name, as in CI)
            self.assertEqual(pgweb(action="query", sql="SELECT 2 AS two", is_read_only=True).json()["message"]["rows"], [[2]])
            self.assertIn("invalid action", pgweb(400, action="nope").json()["message"])
            dump = pgweb(action="stream", sql="SELECT id, username FROM users WHERE id = 1", file_format="insert", table_name="users_copy")
            self.assertIn("attachment", dump.headers["content-disposition"])
            self.assertRegex(dump.text, r'INSERT INTO "?users_copy"?')
            self.assertEqual(pgweb(action="disconnect").json()["message"], {})
            self.assertEqual(pgweb(400, action="query", sql="SELECT 1").json()["message"], "not_connected")
        finally:
            self.client.post("/pgweb", json={"action": "disconnect"})
            self.app.state.config_is_pgweb_enabled = False

    def test_blob_delete_all_with_nothing_stored_and_public_uploads_shipped_off(self):
        self.assertEqual(self.message(self.client.delete("/my/blob-delete-all", headers=self.auth(self.bob))), {"deleted_count": 0, "has_more": False})
        for path in ("/public/blob-upload-file", "/public/blob-upload-presigned"):
            with self.subTest(path=path): self.assertEqual(self.message(self.client.post(path, params={"service": "s3", "container": "c"}), status=404), "API endpoint is disabled")

    def test_failed_otp_send_stores_no_code(self):
        response = self.client.post("/public/otp-send-mobile", json={"service": "sns", "mobile": "+910000000099"})
        self.assertEqual(response.status_code, 500, response.text)
        self.assertEqual(fetch(self.url, "SELECT count(*) AS n FROM otp WHERE mobile = '+910000000099'"), [{"n": 0}])

    def test_otp_send_takes_no_sender_and_is_limited_per_recipient(self):
        state = self.app.state
        state.config_otp_email_sender = "otp@example.test"
        try:
            send = lambda **extra: self.client.post("/public/otp-send-email", json={"service": "ses", "email": "Busy@Example.test", **extra})
            self.assertEqual(send(sender="spoof@evil.test").status_code, 400)    # the sender comes from config_otp_email_sender only
            self.assertEqual(send().json()["message"], "SES client not initialized")    # under the limit: reaches the provider
            fetch(self.url, "INSERT INTO otp (otp, email) SELECT 123456, 'busy@example.test' FROM generate_series(1, $1::int)", state.config_otp_send_per_hour_max)
            limited = send()
            self.assertEqual((limited.status_code, limited.json()["message"]), (429, "too many codes sent to this recipient, try again later"))
        finally: state.config_otp_email_sender = None

    def test_upload_temp_files_are_closed_after_the_request(self):
        def unclosed_files(call):
            with warnings.catch_warnings(record=True) as caught:
                warnings.simplefilter("always", ResourceWarning)
                call()
                gc.collect()
            return [str(w.message) for w in caught if "Unclosed file" in str(w.message)]
        upload = lambda table: self.client.post("/admin/postgres-import", params={"mode": "create"}, data={"table": table}, files={"file": ("rows.csv", b"title\nimported\n", "text/csv")}, headers=self.auth(self.admin))
        self.assertEqual(unclosed_files(lambda: self.assertEqual(upload("test").status_code, 200)), [])
        self.assertEqual(unclosed_files(lambda: self.assertEqual(upload("missing_table").status_code, 400)), [])    # admin_create ["*"]: allowed, then table not found
        self.assertEqual(fetch(self.url, "SELECT count(*) AS n FROM test WHERE title = 'imported'"), [{"n": 1}])

    # background mode
    def wait_for_rows(self, sql):
        deadline, rows = time.time() + 5, []
        while time.time() < deadline and not rows:
            rows = fetch(self.url, sql)
            time.sleep(0.1)
        return rows

    def test_background_request_returns_202_and_runs_later(self):
        response = self.client.post("/my/object-create", params={"table": "test", "is_background": "true"}, json={"title": "created in background"}, headers=self.auth(self.alice))
        self.assertEqual(self.message(response, 202), "added in background")
        self.assertEqual(self.wait_for_rows("SELECT created_by_id FROM test WHERE title = 'created in background'"), [{"created_by_id": self.alice_id}])

    def test_background_and_cache_bypass_only_on_routes_that_opt_in(self):
        for path, name in (("/public/object-read", "is_background"), ("/public/object-read", "is_disable_cache"), ("/public/table-column-distinct", "is_disable_cache")):
            with self.subTest(path=path, name=name):
                self.assertEqual(self.message(self.client.get(path, params={"table": "test", "column": "title", name: "true"}), 400), f"{name} is not enabled on this route (config_api {name}: True)")
        self.message(self.client.get("/public/object-read", params={"table": "test", "is_background": "false"}))    # false is no request: allowed anywhere
        self.message(self.client.get("/private/table-column-distinct", params={"table": "test", "column": "title", "is_disable_cache": "true"}, headers=self.auth(self.alice)))
        tasks, maximum = self.app.state.runtime_request_background_tasks, self.app.state.config_background_task_max
        self.app.state.config_background_task_max = 1
        internal = [object() for _ in range(3)]    # Atom's own background work (last_active_at, mark-read) never fills the cap
        self.app.state.runtime_background_tasks.update(internal)
        try:
            self.assertEqual(self.message(self.client.post("/my/object-create", params={"table": "test", "is_background": "true"}, json={"title": "under the cap"}, headers=self.auth(self.alice)), 202), "added in background")
            self.wait_for_rows("SELECT id FROM test WHERE title = 'under the cap'")
            self.app.state.config_background_task_max = len(tasks)    # full
            self.assertEqual(self.message(self.client.post("/my/object-create", params={"table": "test", "is_background": "true"}, json={"title": "over the cap"}, headers=self.auth(self.alice)), 503), "too many background tasks running, try again later")
        finally:
            self.app.state.config_background_task_max = maximum
            self.app.state.runtime_background_tasks.difference_update(internal)

    def test_background_upload_runs_and_closes_its_temp_files(self):
        with warnings.catch_warnings(record=True) as caught:
            warnings.simplefilter("always", ResourceWarning)
            response = self.client.post("/admin/postgres-import", params={"is_background": "true", "mode": "create"}, data={"table": "test"}, files={"file": ("rows.csv", b"title\nimported in background\n", "text/csv")}, headers=self.auth(self.admin))
            self.assertEqual(self.message(response, 202), "added in background")
            self.assertEqual(len(self.wait_for_rows("SELECT id FROM test WHERE title = 'imported in background'")), 1)
            gc.collect()
        self.assertEqual([str(w.message) for w in caught if "Unclosed file" in str(w.message)], [])

    def test_monitor_is_admin_only_and_traces_on_demand(self):
        self.assertEqual(self.client.get("/admin/monitor").status_code, 401)
        self.assertEqual(self.client.get("/admin/monitor", headers=self.auth(self.alice)).status_code, 403)
        report = self.message(self.client.get("/admin/monitor", params={"view": "memory"}, headers=self.auth(self.admin)))
        self.assertGreater(report["process"]["rss_bytes"], 0)
        names = {item["name"] for item in report["app_state"]}
        self.assertIn("cache_users_role", names)
        self.assertFalse(any(name.startswith(("func_", "client_")) for name in names))    # functions are skipped, clients only counted
        self.assertNotIn("clients", report)    # clients are listed once, in the app view
        memory = lambda **params: self.message(self.client.get("/admin/monitor", params={"view": "memory", **params}, headers=self.auth(self.admin)))
        self.assertTrue(memory(trace="start")["trace"]["is_tracing"])
        self.assertTrue(memory()["trace"]["is_tracing"])    # still on until stopped (or 5 minutes)
        self.assertFalse(memory(trace="stop")["trace"]["is_tracing"])
        self.assertEqual(self.client.get("/admin/monitor", params={"trace": "forever"}, headers=self.auth(self.admin)).status_code, 400)

    def test_monitor_views(self):
        view = lambda name, **params: self.message(self.client.get("/admin/monitor", params={"view": name, **params}, headers=self.auth(self.admin)))
        users = self.message(self.client.get("/admin/monitor", headers=self.auth(self.admin)))    # view=users by default
        self.assertGreaterEqual(users["totals"]["users"], 1)
        self.assertIn(1, {row["role"] for row in users["roles"]})
        self.assertIn("GET /admin/monitor", {row["api"] for row in users["permissions"]})    # every route with user_check_permission, with the users holding it
        log_api = view("log_api")
        self.assertTrue(log_api["is_enabled"])
        self.assertEqual(len(log_api["timeline"]), 7)    # its own window: one bucket per day for the last 7 days, quiet days as zero
        self.assertEqual(len(view("log_api", group="month")["timeline"]), 24)
        self.assertEqual(len(view("users", group="week")["created"]), 12)    # users created per week, the last 12
        self.assertIn("p95_ms", log_api["totals"])
        self.assertIn("groups", log_api["errors"])    # its failed requests come with it
        self.assertNotIn("background", log_api["errors"])    # background counters are listed once, in the app view
        database = view("database")
        self.assertGreater(database["info"]["size_bytes"], 0)
        self.assertEqual(database["info"]["name"], fetch(self.url, "SELECT current_database() AS name")[0]["name"])    # the upgrade request names the database, never None
        self.assertNotIn("None", database["upgrade"]["request"])
        self.assertEqual([pool["name"] for pool in database["pools"]], ["master"])    # only the database it shows: this app's pool to master
        self.assertIn("users", {table["name"].split(".")[-1] for table in database["tables"]})
        self.assertEqual(self.client.get("/admin/monitor", params={"view": "database", "connection": "missing"}, headers=self.auth(self.admin)).status_code, 404)    # unknown connection: 404, as on every route
        app = self.client.get("/admin/monitor", params={"view": "app"}, headers=self.auth(self.admin))
        background = self.message(app)["background"]
        self.assertIn("Buffer flush", {task["name"] for task in background["tasks"]})
        self.assertIn("log_api_write", {item["name"] for item in background["errors"]})
        self.assertIn("connections", self.message(app)["redis"])
        config = {item["name"]: item["value"] for item in self.message(app)["config"]}
        self.assertIn("client_postgres_dict", {client["name"] for client in self.message(app)["clients"]})
        self.assertEqual(config["config_postgres_url_dict"], "set")    # secrets and URLs are masked
        self.assertFalse([name for name, value in config.items() if "postgresql://" in str(value)])
        self.assertNotRegex(app.text, r"postgresql://[^:@/\"]+:(?!\*\*\*@)[^@\"]*@")    # the master DB line's URL comes masked, never with its password
        self.assertEqual(self.client.get("/admin/monitor", params={"view": "secrets"}, headers=self.auth(self.admin)).status_code, 400)
        self.assertEqual(self.client.get("/admin/monitor", params={"view": "requests", "hours": 5}, headers=self.auth(self.admin)).status_code, 400)

    def runtime_status(self):
        """This worker's background error counters and buffered rows, from the monitor's app view."""
        background = self.message(self.client.get("/admin/monitor", params={"view": "app"}, headers=self.auth(self.admin)))["background"]
        rows = lambda name: sum(item["rows"] for item in background["buffers"] if item["buffer"] == name)
        return {"error_count": {item["name"]: item["count"] for item in background["errors"]}, "buffer_rows_pending": {"create": rows("create"), "log_api": rows("log_api")}}

    def test_log_database_outage_is_counted_buffered_and_recovered(self):
        before = self.runtime_status()["error_count"]
        requests_sent = self.client.app.state.cache_postgres_table_rule["master"]["log_api"]["buffer_limit"] + 5    # enough to fill the buffer, so a request writes too
        info_logged = lambda: fetch(self.url, "SELECT count(*) AS n FROM log_api WHERE api_id = $1", self.client.app.state.config_api["GET /info"]["id"])[0]["n"]
        state = self.client.app.state
        self.client.portal.call(functools.partial(state.func_postgres_buffer_flush_all, app_state=state))    # earlier requests' rows written now (after any flush in flight: it holds the flush lock), so the baseline is complete
        logged_before = info_logged()
        fetch(self.url, "ALTER TABLE log_api RENAME TO log_api_offline")
        try:
            with redirect_stdout(io.StringIO()):
                self.assertEqual({self.client.get("/info").status_code for _ in range(requests_sent)}, {200})    # the API keeps answering
                is_outage_seen = lambda status: status["error_count"]["log_api_write"] > before["log_api_write"] and status["error_count"]["buffer_flush"] > before["buffer_flush"] and status["buffer_rows_pending"]["log_api"] > 0
                deadline, during = time.time() + 10, self.runtime_status()
                while time.time() < deadline and not is_outage_seen(during):    # a periodic flush (config_postgres_buffer_flush_auto_sec=1) fails; a snapshot taken while its insert is in flight sees 0 rows, so poll
                    time.sleep(0.1)
                    during = self.runtime_status()
        finally:
            fetch(self.url, "ALTER TABLE log_api_offline RENAME TO log_api")
        self.assertGreater(during["error_count"]["log_api_write"], before["log_api_write"])
        self.assertGreater(during["error_count"]["buffer_flush"], before["buffer_flush"])
        self.assertGreater(during["buffer_rows_pending"]["log_api"], 0)    # rows wait in memory instead of being lost
        deadline, logged = time.time() + 5, 0
        while time.time() < deadline and logged < logged_before + requests_sent:
            logged = info_logged()
            time.sleep(0.2)
        self.assertGreaterEqual(logged, logged_before + requests_sent)    # the outage's rows are written once the table is back

    def test_background_error_is_logged_with_its_type(self):
        count_before = self.runtime_status()["error_count"]["background_task"]
        log = io.StringIO()
        with redirect_stdout(log):
            response = self.client.post("/my/object-create", params={"table": "no_such_table", "is_background": "true"}, json={"title": "x"}, headers=self.auth(self.alice))
            self.assertEqual(response.status_code, 202, response.text)
            deadline = time.time() + 5
            while time.time() < deadline and "background_task error" not in log.getvalue(): time.sleep(0.05)
        self.assertIn("background_task error #", log.getvalue())
        self.assertIn("my create not allowed for table: no_such_table", log.getvalue())
        self.assertEqual(self.runtime_status()["error_count"]["background_task"], count_before + 1)
        self.assertEqual(self.message(self.client.get("/health")), "ok")

    # 7. small routes
    def test_root_health_info_ping_and_converter(self):
        root = self.client.get("/")
        self.assertEqual((root.status_code, root.headers["content-type"].split(";")[0]), (200, "text/html"))
        self.assertIn('fetch("/static-pages")', root.text)
        self.assertEqual((root.headers["content-security-policy-report-only"], root.headers["strict-transport-security"], "content-security-policy" in root.headers), (self.app.state.config_page_csp, "max-age=31536000", False))    # report-only first; HSTS in production (config_is_prod defaults on)
        self.assertNotIn("content-security-policy-report-only", self.client.get("/health").headers)    # pages only
        self.assertIsInstance(self.message(self.client.get("/static-pages")), list)    # the app runs from a temp dir, so its static/ is empty
        self.assertEqual(self.message(self.client.get("/health")), "ok")
        self.assertIn("/health", self.message(self.client.get("/info"))["api_list"])
        ready = self.message(self.client.get("/health-ready"))
        self.assertTrue(ready["postgres.master"]["is_ok"], ready)
        self.assertEqual(self.message(self.client.post("/my/ping", headers=self.auth(self.alice))), "pong")
        self.assertEqual(fetch(self.url, "SELECT last_active_at IS NOT NULL AS is_set FROM users WHERE id = $1", self.alice_id), [{"is_set": True}])
        encoded = self.message(self.client.get("/public/number-convert", params={"datatype": "int", "mode": "encode", "x": "12345"}))
        self.assertEqual(str(self.message(self.client.get("/public/number-convert", params={"datatype": "int", "mode": "decode", "x": str(encoded)}))), "12345")
