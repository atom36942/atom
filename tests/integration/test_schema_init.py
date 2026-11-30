"""func_postgres_schema_init on a real database: a second start changes nothing, hand-made changes to managed triggers are repaired, and a failed init leaves the database as it was."""
import asyncio
import re
import unittest
from types import SimpleNamespace
from unittest.mock import patch

import asyncpg
from argon2 import PasswordHasher
import asyncpg.connection

import function
from function import func_postgres_schema_init
from tests.integration.support import config_postgres_schema_master
from tests.integration.support import create_database
from tests.integration.support import drop_database
from tests.integration.support import requires_postgres

PASSWORD_HASH = "$argon2id$v=19$m=1024,t=1,p=1$c2FsdHNhbHQ$aGFzaGhhc2hoYXNoaGFzaA"
ROOT_PASSWORD = "root-test-password"
HASHER = PasswordHasher(time_cost=1, memory_cost=1024, parallelism=1)
CHANGES = re.compile(r"\b(CREATE TABLE|ALTER TABLE|CREATE INDEX|DROP INDEX|CREATE TRIGGER|DROP TRIGGER|ANALYZE)\b")


@requires_postgres
class SchemaInitTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.db_name, self.url = await asyncio.to_thread(create_database)
        self.pool = await asyncpg.create_pool(self.url, min_size=1, max_size=2)

    async def asyncTearDown(self):
        await self.pool.close()
        await asyncio.to_thread(drop_database, self.db_name)

    async def init(self, app_state=None):
        app_state = app_state or SimpleNamespace(**{name: getattr(function, name) for name in function.__all__})
        return await func_postgres_schema_init(app_state=app_state, client_postgres=self.pool, config_postgres_schema=config_postgres_schema_master(), root_user_password=ROOT_PASSWORD, client_password_hasher=HASHER)

    async def recorded_init(self):
        statements = []
        originals = {name: getattr(asyncpg.connection.Connection, name) for name in ("execute", "fetch", "fetchval", "fetchrow")}
        def recorder(original):
            async def run(conn, query, *args, **kwargs):
                statements.append(str(query))
                return await original(conn, query, *args, **kwargs)
            return run
        with patch.multiple(asyncpg.connection.Connection, **{name: recorder(original) for name, original in originals.items()}):
            await self.init()
        return statements

    async def triggers(self):
        return {(r[0], r[1]): r[2] for r in await self.pool.fetch("SELECT c.relname, t.tgname, pg_get_triggerdef(t.oid) FROM pg_trigger t JOIN pg_class c ON t.tgrelid = c.oid WHERE NOT t.tgisinternal")}

    async def test_a_second_start_reads_but_changes_nothing(self):
        first = await self.recorded_init()
        self.assertTrue([s for s in first if CHANGES.search(s)], "the first start creates the schema")
        trigger_ids = await self.pool.fetch("SELECT oid, tgname FROM pg_trigger WHERE NOT tgisinternal ORDER BY oid")
        second = await self.recorded_init()
        self.assertEqual([s[:80] for s in second if CHANGES.search(s) and not s.startswith("DO $$")], [], "no table, index or trigger is touched when nothing changed (the DO blocks only drop obsolete objects)")
        self.assertLessEqual(len(second), 25, f"{len(second)} statements on an unchanged start")
        self.assertEqual(await self.pool.fetch("SELECT oid, tgname FROM pg_trigger WHERE NOT tgisinternal ORDER BY oid"), trigger_ids, "no trigger was recreated (same oids)")

    async def test_root_password_is_written_only_when_it_changes(self):
        await self.init()
        stored = await self.pool.fetchrow("SELECT password, password_changed_at FROM users WHERE id = 1")
        self.assertTrue(HASHER.verify(stored["password"], ROOT_PASSWORD))
        await self.init()
        self.assertEqual(tuple(await self.pool.fetchrow("SELECT password, password_changed_at FROM users WHERE id = 1")), tuple(stored), "the same .env password: no write, so root's refresh tokens live on")
        app_state = SimpleNamespace(**{name: getattr(function, name) for name in function.__all__})
        await func_postgres_schema_init(app_state=app_state, client_postgres=self.pool, config_postgres_schema=config_postgres_schema_master(), root_user_password="another-password", client_password_hasher=HASHER)
        changed = await self.pool.fetchrow("SELECT password, password_changed_at FROM users WHERE id = 1")
        self.assertTrue(HASHER.verify(changed["password"], "another-password"))
        self.assertIsNotNone(changed["password_changed_at"])
        await self.pool.execute("UPDATE users SET deactivated_at = now() WHERE id = 1")
        await func_postgres_schema_init(app_state=app_state, client_postgres=self.pool, config_postgres_schema=config_postgres_schema_master(), root_user_password="another-password", client_password_hasher=HASHER)
        self.assertIsNone(await self.pool.fetchval("SELECT deactivated_at FROM users WHERE id = 1"), "a deactivated root is restored")

    async def test_long_names_are_clamped_so_constraints_stay(self):
        config = config_postgres_schema_master()
        table = "a_table_name_long_enough_that_constraint_names_pass_63_bytes"
        config["table"][table] = {"column": [{"name": "id", "datatype": "bigint", "identity": "always", "is_primary_key": True}, {"name": "code_of_the_item", "datatype": "text", "unique": [["code_of_the_item", "kind_of_the_item"]], "allowed_values": ["a", "b"]}, {"name": "kind_of_the_item", "datatype": "text", "regex": "^[a-z]+$"}]}
        app_state = SimpleNamespace(**{name: getattr(function, name) for name in function.__all__})
        for _ in range(2):
            await func_postgres_schema_init(app_state=app_state, client_postgres=self.pool, config_postgres_schema=config, root_user_password=ROOT_PASSWORD, client_password_hasher=HASHER)
            names = {r[0] for r in await self.pool.fetch("SELECT conname FROM pg_constraint WHERE conrelid = $1::regclass AND contype IN ('u', 'c')", table)}
            self.assertEqual(len(names), 3, names)    # the unique, the allowed values and the regex check, still there after a second start
            self.assertTrue(all(len(name) <= 63 for name in names))
        with self.assertRaises(asyncpg.UniqueViolationError):
            await self.pool.execute(f'INSERT INTO "{table}" (code_of_the_item, kind_of_the_item) VALUES (\'a\', \'x\'), (\'a\', \'x\')')  # noqa: S608 - a constant test table
        with self.assertRaises(asyncpg.CheckViolationError):
            await self.pool.execute(f'INSERT INTO "{table}" (code_of_the_item) VALUES (\'c\')')  # noqa: S608 - a constant test table

    async def test_type_modifier_default_and_expression_index_changes_apply(self):
        config = config_postgres_schema_master()
        config["table"]["typed_item"] = {"column": [{"name": "id", "datatype": "bigint", "identity": "always", "is_primary_key": True}, {"name": "code", "datatype": "varchar(10)", "default": "'x'"}, {"name": "score", "datatype": "integer", "default": "10"}, {"name": "tags", "datatype": "int[]"}, {"name": "email", "datatype": "text", "index": ["btree(lower(email),code)"]}]}
        app_state = SimpleNamespace(**{name: getattr(function, name) for name in function.__all__})
        init = lambda: func_postgres_schema_init(app_state=app_state, client_postgres=self.pool, config_postgres_schema=config, root_user_password=ROOT_PASSWORD, client_password_hasher=HASHER)
        await init()
        self.assertIn("(lower(email), code)", await self.pool.fetchval("SELECT indexdef FROM pg_indexes WHERE indexname = 'idx_typed_item_lower_email_code_btree'"))
        columns = {c["name"]: c for c in config["table"]["typed_item"]["column"]}
        columns["code"]["datatype"], columns["score"]["default"] = "varchar(20)", "1"
        await init()
        rows = {r[0]: r[1:] for r in await self.pool.fetch("SELECT a.attname, format_type(a.atttypid, a.atttypmod), pg_get_expr(d.adbin, d.adrelid) FROM pg_attribute a LEFT JOIN pg_attrdef d ON d.adrelid = a.attrelid AND d.adnum = a.attnum WHERE a.attrelid = 'typed_item'::regclass AND a.attnum > 0")}
        self.assertEqual((rows["code"][0], rows["score"][1], rows["tags"][0]), ("character varying(20)", "1", "integer[]"))
        second = await self.recorded_init_with(init)
        self.assertEqual([s[:80] for s in second if CHANGES.search(s) and not s.startswith("DO $$")], [], "int[] matches integer[] and the defaults match: nothing to change")

    async def recorded_init_with(self, init):
        statements = []
        original = asyncpg.connection.Connection.execute
        async def run(conn, query, *args, **kwargs):
            statements.append(str(query))
            return await original(conn, query, *args, **kwargs)
        with patch.object(asyncpg.connection.Connection, "execute", run): await init()
        return statements

    async def test_format_rules_are_database_checks_except_the_hashed_password(self):
        await self.init()
        checks = {row["conname"] for row in await self.pool.fetch("SELECT conname FROM pg_constraint WHERE conrelid = 'users'::regclass AND contype = 'c'")}
        self.assertTrue(any(name.startswith("check_users_username_regex_") for name in checks), checks)
        self.assertFalse(any(name.startswith("check_users_password_regex_") for name in checks), "the stored password is its hash: only the API checks the typed one")
        with self.assertRaises(asyncpg.exceptions.CheckViolationError): await self.pool.execute("INSERT INTO users (username, role) VALUES ('has space', 5)")

    async def test_an_index_column_keeps_its_sort_order(self):
        config = config_postgres_schema_master()
        config["table"]["sorted_item"] = {"column": [{"name": "id", "datatype": "bigint", "identity": "always", "is_primary_key": True}, {"name": "score", "datatype": "numeric", "index": ["btree(score desc nulls last,id)", "btree(score,id)"]}]}
        await func_postgres_schema_init(app_state=SimpleNamespace(**{name: getattr(function, name) for name in function.__all__}), client_postgres=self.pool, config_postgres_schema=config, root_user_password=ROOT_PASSWORD, client_password_hasher=HASHER)
        definitions = {r["indexname"]: r["indexdef"] for r in await self.pool.fetch("SELECT indexname, indexdef FROM pg_indexes WHERE tablename = 'sorted_item'")}
        self.assertIn("(score DESC NULLS LAST, id)", definitions["idx_sorted_item_score_desc_nulls_last_id_btree"])
        self.assertIn("(score, id)", definitions["idx_sorted_item_score_id_btree"])

    async def test_root_holds_exactly_the_admin_route_ids(self):
        config_api = {"GET /admin/a": {"id": 6, "user_check_permission": {"mode": "token"}}, "DELETE /admin/b": {"id": 132, "user_check_permission": {"mode": "realtime"}}, "PUT /task/edit": {"id": 212, "user_check_permission": {"mode": "token"}}, "GET /health": {"id": 1}}
        await self.init()
        self.assertIsNone(await self.pool.fetchval("SELECT permissions FROM users WHERE id = 1"), "schema init no longer sets them")
        self.assertTrue(await function.func_user_root_permissions_sync(client_postgres=self.pool, config_api=config_api))
        self.assertEqual(await self.pool.fetchval("SELECT permissions FROM users WHERE id = 1"), [6, 132], "every /admin route id; a project's other permission routes are never root's")
        self.assertFalse(await function.func_user_root_permissions_sync(client_postgres=self.pool, config_api=config_api), "unchanged: no write")
        await self.pool.execute("UPDATE users SET permissions = '{6,59,300}' WHERE id = 1")    # stale ids granted by hand
        await function.func_user_root_permissions_sync(client_postgres=self.pool, config_api=config_api)
        self.assertEqual(await self.pool.fetchval("SELECT permissions FROM users WHERE id = 1"), [6, 132], "reset to exactly that list")

    async def test_a_guard_removed_or_changed_by_hand_is_put_back(self):
        await self.init()
        triggers = await self.triggers()
        await self.pool.execute("DROP TRIGGER trigger_delete_disable_users ON users")
        await self.pool.execute("DROP TRIGGER trigger_delete_disable_bulk_users ON users; CREATE TRIGGER trigger_delete_disable_bulk_users AFTER DELETE ON users REFERENCING OLD TABLE AS deleted_rows FOR EACH STATEMENT EXECUTE FUNCTION func_delete_disable_bulk('100000')")
        await self.init()
        self.assertEqual(await self.triggers(), triggers)
        with self.assertRaisesRegex(asyncpg.RaiseError, "operation not allowed on users"):
            await self.pool.execute("DELETE FROM users WHERE id = 1")

    async def test_append_only_logs_refuse_updates_but_take_inserts(self):
        await self.init()
        log_id = await self.pool.fetchval("INSERT INTO log_api (api_id, status_code) VALUES (1, 200) RETURNING id")
        with self.assertRaisesRegex(asyncpg.RaiseError, "operation not allowed on log_api"):
            await self.pool.execute("UPDATE log_api SET status_code = 500 WHERE id = $1", log_id)
        await self.pool.execute("UPDATE users SET password = $1 WHERE id = 1", PASSWORD_HASH + "x")    # the password log is written by its trigger
        with self.assertRaisesRegex(asyncpg.RaiseError, "operation not allowed on log_users_password"):
            await self.pool.execute("UPDATE log_users_password SET password = 'x'")
        self.assertEqual(await self.pool.fetchval("DELETE FROM log_api WHERE id = $1 RETURNING id", log_id), log_id, "retention cleanup can still delete old rows")

    async def test_a_failed_init_leaves_tables_and_triggers_as_they_were(self):
        await self.init()
        triggers = await self.triggers()
        await self.pool.execute("DROP TRIGGER trigger_updated_at_set_test ON test; ALTER TABLE test DROP COLUMN description")
        async def failing_cleanup(**kwargs): raise RuntimeError("cleanup failed")
        with patch("function.postgres_schema.func_postgres_schema_cleanup", new=failing_cleanup), self.assertRaisesRegex(RuntimeError, "cleanup failed"):
            await self.init()
        self.assertNotIn(("test", "trigger_updated_at_set_test"), await self.triggers(), "nothing from the failed run is kept")
        self.assertIsNone(await self.pool.fetchval("SELECT 1 FROM information_schema.columns WHERE table_name = 'test' AND column_name = 'description'"))
        await self.init()
        self.assertEqual(await self.triggers(), triggers)
