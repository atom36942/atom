"""Admin routes need their permission id (root holds every one); admin writes check the permission and deactivation live and are rate limited, audit columns are Atom's, the write runner takes one INSERT, UPDATE or DELETE (with a WHERE)."""
import re
import unittest
import config
from function.postgres_query_runner import func_postgres_write_sql_check

API = {key.partition(" ")[2]: cfg for key, cfg in config.config_api.items()}    # Atom's entries by path (each of its paths answers one method)
ADMIN_WRITES = {"blob-container-update", "blob-delete-url", "blob-container-sas-create", "clickhouse-query-runner-write", "mssql-query-runner-write", "postgres-query-runner-write", "mongodb-import", "object-create", "object-delete", "object-update", "postgres-import", "postgres-slow-queries-reset", "user-create", "user-delete", "user-update", "webhook-create"}


class AdminGuardTests(unittest.TestCase):
    def test_every_admin_write_checks_live_and_is_rate_limited(self):
        for name in sorted(ADMIN_WRITES):
            with self.subTest(route=name):
                cfg = API[f"/admin/{name}"]
                self.assertEqual(cfg["user_check_permission"], {"mode": "realtime"})
                self.assertNotIn("user_check_role", cfg)
                self.assertEqual(cfg["user_check_deactivated"], {"mode": "realtime"})
                self.assertIn("rate_limit", cfg)

    def test_public_reads_that_scan_or_stream_are_rate_limited(self):
        for path in ("/public/object-read-export", "/public/table-column-groupby", "/public/table-column-distinct"):
            with self.subTest(path=path): self.assertIn("rate_limit", API[path])

    def test_sql_write_runner_ships_inactive(self):
        self.assertIs(API["/admin/postgres-query-runner-write"]["is_active"], False)    # a project turns it on in config_extend.py

    def test_a_new_admin_write_route_is_listed_here(self):
        # an /admin route that is not a read must be in ADMIN_WRITES, so it gets the guards above
        reads = {"monitor", "object-read", "object-read-export", "postgres-info-read", "postgres-schema-read", "postgres-slow-queries-read", "postgres-query-runner-read", "postgres-query-runner-read-export", "postgres-query-ai", "mssql-query-runner-read", "mssql-query-runner-read-export", "clickhouse-query-runner-read", "clickhouse-query-runner-read-export", "clickhouse-query-ai", "table-column-groupby", "table-column-distinct", "blob-container-read", "blob-preview-url-read", "cache-sync"}
        routes = {path.removeprefix("/admin/") for path in API if path.startswith("/admin/")}
        self.assertEqual(sorted(routes - reads - ADMIN_WRITES), [])

    def test_every_table_route_and_postgres_tool_takes_connection(self):
        # one rule: a route with a table checks that database's control lists, so it may run on any database; the Postgres tools are gated by their permission id
        routes = []
        for name in ("my", "public", "private", "admin"):
            path = None
            with open(f"router/{name}.py") as file: lines = file.readlines()
            for line in lines:
                if (match := re.match(r'@router\.\w+\("([^"]+)"', line)): path = match.group(1)
                if ("func_object_access(" in line or "func_route_object_" in line or "func_route_table_" in line) and path: routes.append(path); path = None    # the gate, called in the route or in its shared func_route_object_* or func_route_table_* body
        routes = sorted({*routes, *[path for path in API if path.startswith("/admin/postgres-")]})
        self.assertGreaterEqual(len(routes), 30)
        self.assertEqual([path for path in routes if not API[path].get("is_connection_param")], [])

    def test_audit_columns_are_atoms(self):
        from function.object import AUDIT_COLUMNS
        self.assertEqual(list(AUDIT_COLUMNS), ["created_at", "created_by_id", "updated_at", "updated_by_id", "deleted_at", "deleted_by_id"])
        self.assertFalse(hasattr(config, "config_column_audit_blocked"))
        for table, spec in config.config_postgres_schema_master["table"].items():    # every Atom table's created_at is filled by the database
            for col in spec["column"]:
                if col["name"] == "created_at":
                    with self.subTest(table=table): self.assertEqual(col.get("default"), "now()")

    def test_write_runner_takes_one_insert_update_or_delete(self):
        for sql in ("UPDATE t SET a = 1 WHERE id = 2", "insert into t (a) values (1)", "DELETE FROM t WHERE id = 3;", "update t set note = 'drop table x; truncate' where id = 3"):
            with self.subTest(ok=sql): func_postgres_write_sql_check(sql=sql)
        for sql, message in (("DROP TABLE t", "DROP is not allowed"), ("TRUNCATE t", "TRUNCATE is not allowed"), ("ALTER TABLE t ADD c int", "ALTER is not allowed"), ("CREATE TABLE x (a int)", "CREATE is not allowed"), ("GRANT ALL ON t TO x", "GRANT is not allowed"),
                             ("DO $$ BEGIN DROP TABLE t; END $$", "DO is not allowed"), ("DELETE FROM t", "DELETE needs a WHERE"), ("UPDATE t SET a = 1", "UPDATE needs a WHERE"), ("UPDATE t SET a = 1 WHERE id = 1; DROP TABLE t", "one statement only"),
                             ("INSERT INTO t (a) VALUES (1) RETURNING id", "RETURNING"), ("SELECT 1", "read SQL"), ("update t set a = 'x where'", "UPDATE needs a WHERE"), ("", "SQL required")):
            with self.subTest(refused=sql):
                with self.assertRaisesRegex(Exception, message): func_postgres_write_sql_check(sql=sql)
