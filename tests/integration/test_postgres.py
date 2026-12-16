"""Real SQL against a throwaway PostgreSQL database built by Atom's own schema init."""
import asyncio
import csv
import io
import time
import unittest
from types import SimpleNamespace

import asyncpg
from argon2 import PasswordHasher

import function
from function import func_auth_login_password
from function import func_auth_signup_password
from function import func_otp_generate
from function import func_otp_save
from function import func_otp_verify
from function import func_postgres_buffer_flush
from function import func_postgres_create
from function import func_postgres_delete
from function import func_postgres_export
from function import func_postgres_query_runner_read
from function import func_postgres_read
from function import func_postgres_read_export
from function import func_postgres_schema_init
from function import func_postgres_schema_ai_view
from function import func_postgres_schema_read
from function import func_postgres_update
from tests.integration.support import config_postgres_schema_master
from tests.integration.support import create_database
from tests.integration.support import drop_database
from tests.integration.support import requires_postgres
from datetime import UTC

HASHER = PasswordHasher(time_cost=1, memory_cost=1024, parallelism=1)


async def schema_init(url):
    pool = await asyncpg.create_pool(url, min_size=1, max_size=2)
    try:
        app_state = SimpleNamespace(**{name: getattr(function, name) for name in function.__all__})
        return await func_postgres_schema_init(app_state=app_state, client_postgres=pool, config_postgres_schema=config_postgres_schema_master(),
                                               root_user_password="root-test-password", client_password_hasher=HASHER)
    finally:
        await pool.close()


@requires_postgres
class PostgresIntegrationTests(unittest.IsolatedAsyncioTestCase):
    @classmethod
    def setUpClass(cls):
        cls.template, template_url = create_database()
        asyncio.run(schema_init(template_url))

    @classmethod
    def tearDownClass(cls):
        drop_database(cls.template)

    async def asyncSetUp(self):
        # A fresh copy of the initialised schema per test; Atom blocks TRUNCATE, so tests never clean up tables.
        self.db_name, self.url = await asyncio.to_thread(create_database, self.template)
        self.pool = await asyncpg.create_pool(self.url, min_size=1, max_size=25)
        self.schema = await func_postgres_schema_read(client_postgres=self.pool)

    async def asyncTearDown(self):
        await self.pool.close()
        await asyncio.to_thread(drop_database, self.db_name)

    async def create(self, table, rows, mode="now", buffer=None):
        return await func_postgres_create(client_postgres=self.pool, client_postgres_conn=None, client_password_hasher=HASHER,
                                          cache_postgres_schema=self.schema, buffer_postgres={} if buffer is None else buffer,
                                          column_regex={}, buffer_limit=10, mode=mode, table=table, obj_list=rows)

    async def page(self, **changes):
        args = dict(client_postgres=self.pool, cache_postgres_schema=self.schema,
                    config_sql_read_rows_max=1000, config_sql_read_relation_rows_max=100, table="test", filter=[],
                    limit=100, order="id asc", column="*", relation=[], read_blocked=["password"])
        return await func_postgres_read(**(args | changes))

    async def read(self, **changes):
        return (await self.page(**changes))["obj_list"]

    async def titles(self, *filters, **changes):
        return [r["title"] for r in await self.read(filter=list(filters), **changes)]

    async def seed_tests(self):
        return await self.create("test", [
            {"title": "alpha", "status": 1, "rating": 4.5, "tags": ["api", "db"], "metadata": {"k": "v"}, "created_by_id": 1},
            {"title": "beta", "status": 2, "rating": 2.0, "tags": ["ui"], "metadata": {"k": "w"}, "created_by_id": 1},
            {"title": "gamma", "status": None, "rating": None, "tags": [], "metadata": {}, "created_by_id": 2},
        ])

    async def test_schema_init_is_idempotent_and_seeds_root_admin(self):
        self.assertEqual(await schema_init(self.url), "database init done")
        self.assertIn("attempt", self.schema["otp"])
        admin = await self.pool.fetchrow("SELECT role, password FROM users WHERE username = 'admin'")
        self.assertEqual(admin["role"], 1)
        self.assertTrue(HASHER.verify(admin["password"], "root-test-password"))

    async def test_ai_schema_view_is_derived_from_the_full_schema(self):
        view = func_postgres_schema_ai_view(cache_postgres_schema=self.schema)
        self.assertEqual(set(view), {f"public.{table}" for table in self.schema})
        test = view["public.test"]
        self.assertEqual((test["schema_name"], test["table_name"], test["relation_type"]), ("public", "test", "table"))
        columns = test["columns"]
        self.assertEqual(columns["id"], {"data_type": "bigint", "is_indexed": True, "index_methods": ["btree"], "is_primary": True, "is_unique": True})
        self.assertEqual(columns["title"]["index_methods"], ["gin"])
        self.assertEqual(columns["coordinate"]["index_methods"], ["gist"])
        self.assertTrue(columns["code"]["is_unique"])
        self.assertEqual((columns["description"]["is_indexed"], columns["description"]["index_methods"]), (False, []))

    async def test_filters_run_as_real_sql(self):
        await self.seed_tests()
        for filters, expected in [
            (["status = 1"], ["alpha"]), (["status in 1,2"], ["alpha", "beta"]), (["rating between 2 AND 4"], ["beta"]),
            (["title ilike %AL%"], ["alpha"]), (["status = null"], ["gamma"]), (["status != null"], ["alpha", "beta"]),
            ([{"tags": "overlap,api|ui"}], ["alpha", "beta"]), ([{"tags": "contains,api|db"}], ["alpha"]),
            ([{"metadata": "contains,k|v"}], ["alpha"]), ([{"metadata": "exists,k"}], ["alpha", "beta"]),
            (["title = alpha OR title = gamma"], ["alpha", "gamma"]), (["status >= 1", "title != alpha"], ["beta"]),
            (["status not in 1"], ["beta"]), (["status in 1,null"], ["alpha"]), (["status not in 2,null"], []),    # = ANY / <> ALL: NULLs behave as in IN and NOT IN
            (["title in alpha,gamma"], ["alpha", "gamma"]), (["rating in 4.5,2"], ["alpha", "beta"]), (["created_by_id not in 2"], ["alpha", "beta"]),
            (["created_at in 2001-01-01T00:00:00Z"], []), (["tags in ui"], ["beta"]),    # an array column compares whole arrays
        ]:
            with self.subTest(filters=filters):
                self.assertEqual(await self.titles(*filters), expected)

    async def test_is_true_and_blocked_password_on_users(self):
        await self.create("users", [{"username": "u1", "role": 5, "is_protected": True, "password": "secret"},
                                    {"username": "u2", "role": 5, "is_protected": False, "password": "secret"},
                                    {"username": "u3", "role": 5, "is_protected": None, "password": "secret"}])
        read = lambda *f: self.read(table="users", filter=["username in u1,u2,u3", *f], order="username asc")
        self.assertEqual([r["username"] for r in await read("is_protected is true")], ["u1"])
        self.assertEqual([r["username"] for r in await read("is_protected is not true")], ["u2", "u3"])
        self.assertTrue(all("password" not in r for r in await read()))
        stored = await self.pool.fetchval("SELECT password FROM users WHERE username = 'u1'")
        self.assertTrue(HASHER.verify(stored, "secret"))

    async def test_in_filters_and_pages_reuse_one_statement(self):
        await self.seed_tests()
        pool = await asyncpg.create_pool(self.url, min_size=1, max_size=1)    # one connection, so one statement cache to look at
        try:
            for size in range(1, 30): await self.read(client_postgres=pool, filter=["id in " + ",".join(str(n) for n in range(size))], limit=1)
            for page in range(1, 30): await self.read(client_postgres=pool, page=page, limit=1)
            async with pool.acquire() as conn: cached = [key for key in conn._con._stmt_cache._entries if '"test"' in key[0]]    # asyncpg's per-connection cache: one entry per SQL text (the others are its own type lookups)
        finally: await pool.close()
        self.assertEqual(len(cached), 3, "the in filter, page 1 (no OFFSET) and every later page: one statement each, whatever the list length or page number")

    async def test_pages_follow_the_cursor_in_any_order_and_end_with_none(self):
        await self.seed_tests()
        for order, expected in (("title desc", ["gamma", "beta", "alpha"]), ("title asc", ["alpha", "beta", "gamma"]), ("id desc", ["gamma", "beta", "alpha"])):
            seen, after = [], None
            while True:
                page = await self.page(order=order, limit=1, **({"after": after} if after else {}))
                seen += [r["title"] for r in page["obj_list"]]
                after = page["after"]
                if after is None: break
            with self.subTest(order=order): self.assertEqual(seen, expected)
        await self.create("test", [{"title": "n1", "description": "b"}, {"title": "n2", "description": "a"}])    # the seeded rows have no description: NULLs sort last ascending and first descending, ties broken by id, and every row still comes once
        for order in ("description asc", "description desc", "description desc nulls last, title asc", "description nulls first, id desc", "description asc nulls first, title desc"):
            seen, after = [], None
            while True:
                page = await self.page(order=order, limit=1, **({"after": after} if after else {}))
                seen += [r["id"] for r in page["obj_list"]]
                if (after := page["after"]) is None: break
            with self.subTest(order=order): self.assertEqual(seen, [r["id"] for r in await self.read(order=order)])

    async def csv_lines(self, generator):
        body = "".join([chunk async for chunk in generator])
        self.assertTrue(body.startswith("\ufeff"))
        return list(csv.reader(io.StringIO(body[1:])))

    async def test_export_streams_any_query_in_order_up_to_the_limit(self):
        sql = "SELECT g AS id, 'n' || g AS name FROM generate_series(1, $1) g ORDER BY g DESC"
        lines = await self.csv_lines(await func_postgres_export(client_postgres=self.pool, config_export_rows_max=2100, sql=sql, values=[2500]))
        self.assertEqual((lines[0], lines[1], len(lines) - 1), (["id", "name"], ["2500", "n2500"], 2100))
        fewer = await func_postgres_export(client_postgres=self.pool, config_export_rows_max=2100, sql=sql, values=[2500], limit=7)
        self.assertEqual(len(await self.csv_lines(fewer)) - 1, 7)
        with self.assertRaises(asyncpg.PostgresError):    # a bad query fails before the download starts
            await func_postgres_export(client_postgres=self.pool, config_export_rows_max=10, sql="SELECT missing FROM test")
        with self.assertRaises(asyncpg.PostgresError):    # read-only: a write inside the query is refused
            await self.csv_lines(await func_postgres_export(client_postgres=self.pool, config_export_rows_max=10, sql="WITH x AS (INSERT INTO test (title) VALUES ('w') RETURNING id) SELECT * FROM x"))

    async def test_a_query_ending_in_a_line_comment_runs(self):
        sql = "SELECT 1 AS id -- the last line is a comment"
        self.assertEqual(await func_postgres_query_runner_read(client_postgres=self.pool, config_query_runner_rows_max=10, sql=sql), [{"id": 1}])
        self.assertEqual(await self.csv_lines(await func_postgres_export(client_postgres=self.pool, config_export_rows_max=10, sql=sql)), [["id"], ["1"]])

    async def test_export_whose_reader_stops_is_ended_by_the_server(self):
        generator = await func_postgres_export(client_postgres=self.pool, config_export_rows_max=1000000, sql="SELECT g FROM generate_series(1, 500000) g", timeout_sec=1)
        await generator.__anext__()
        await asyncio.sleep(1.5)    # the client stops reading: idle in the export's transaction past timeout_sec
        with self.assertRaises((asyncpg.PostgresError, asyncpg.InterfaceError)):
            async for _ in generator: pass
        self.assertEqual(await self.pool.fetchval("SELECT 1"), 1)    # the pool still serves

    async def test_export_of_a_million_rows_streams_fast(self):
        start = time.perf_counter()
        generator = await func_postgres_export(client_postgres=self.pool, config_export_rows_max=1000000, sql="SELECT g AS id, md5(g::text) AS name FROM generate_series(1, 2000000) g ORDER BY g")
        rows = sum(chunk.count("\n") for chunk in [chunk async for chunk in generator]) - 1
        self.assertEqual(rows, 1000000)
        self.assertLess(time.perf_counter() - start, 30)

    async def test_table_export_keeps_read_rules_in_any_order(self):
        await self.seed_tests()
        lines = await self.csv_lines(await func_postgres_read_export(client_postgres=self.pool, cache_postgres_schema=self.schema, config_export_rows_max=10, table="test", filter=["status != null"], order="title desc", column="id,title", read_blocked=["password"]))
        self.assertEqual([line[1] for line in lines], ["title", "beta", "alpha"])
        lines = await self.csv_lines(await func_postgres_read_export(client_postgres=self.pool, cache_postgres_schema=self.schema, config_export_rows_max=10, table="users", filter=[], order="id asc", column="*", read_blocked=["password"]))
        self.assertNotIn("password", lines[0])
        self.assertEqual(lines[1][lines[0].index("username")], "admin")

    async def test_table_export_writes_labels_and_relations_as_columns(self):
        await self.seed_tests()
        export = lambda **extra: func_postgres_read_export(client_postgres=self.pool, cache_postgres_schema=self.schema, config_export_rows_max=10, table="test", filter=[], order="title asc", column="title,status", read_blocked=["password"], **extra)
        # labels: a code with a word written as the word, one without as stored, null empty; relations one column each after the row's
        lines = await self.csv_lines(await export(labels={"status": {1: "Open"}}, relation=["created_by_id,users,id,fetch,username", "id,test,id,count,*"]))
        self.assertEqual(lines, [["title", "status", "created_by_id_username", "test_count"], ["alpha", "Open", "admin", "1"], ["beta", "2", "admin", "1"], ["gamma", "", "", "1"]])
        for relation, words in ((["created_by_id,users,id,fetch,id,username"], "one column of the file"), (["created_by_id,users,id,fetch,password"], "restricted"), (["created_by_id,users,id,fetch|5,username"], "one column of the file"), (["created_by_id,nothing,id,fetch,username"], "not found")):
            with self.assertRaisesRegex(Exception, words):
                await export(relation=relation)

    async def test_update_and_delete_respect_ownership(self):
        alpha_id, beta_id, gamma_id = await self.seed_tests()
        update = lambda owner: func_postgres_update(client_postgres=self.pool, client_postgres_conn=None, client_password_hasher=HASHER,
                                                    cache_postgres_schema=self.schema, column_regex={}, table="test",
                                                    obj_list=[{"id": gamma_id, "title": "renamed"}], created_by_id=owner)
        self.assertEqual(await update(1), [])
        self.assertEqual(await func_postgres_update(client_postgres=self.pool, client_postgres_conn=None, client_password_hasher=HASHER, cache_postgres_schema=self.schema, column_regex={}, table="test",
                                                    obj_list=[{"id": alpha_id, "title": "x"}, {"id": beta_id, "title": "y"}], created_by_id=2), [])    # several rows, none the owner's: still the id list
        self.assertEqual(await update(2), [gamma_id])
        self.assertEqual(await self.titles(f"id = {gamma_id}"), ["renamed"])
        delete = lambda owner: func_postgres_delete(client_postgres=self.pool, client_postgres_conn=None, cache_postgres_schema=self.schema,
                                                    table="test", ids=[alpha_id], created_by_id=owner)
        self.assertEqual(await delete(2), 0)
        self.assertEqual(await delete(1), 1)
        self.assertEqual(await self.titles(), ["beta", "renamed"])

    async def test_a_failed_create_saves_no_row(self):
        before = await self.pool.fetchval("SELECT count(*) FROM test")
        for rows in ([{"title": f"t{i}", "created_by_id": 1} for i in range(9)] + [{"title": None, "created_by_id": 1}],    # one INSERT, no transaction
                     [{"title": f"t{i}", "created_by_id": 1} for i in range(5000)] + [{"title": None, "created_by_id": 1}]):    # two INSERTs in one transaction
            with self.subTest(rows=len(rows)), self.assertRaises(asyncpg.NotNullViolationError):
                await self.create("test", rows)
        self.assertEqual(await self.pool.fetchval("SELECT count(*) FROM test"), before)

    async def test_a_failed_update_or_blocked_delete_changes_nothing(self):
        ids = await self.create("test", [{"title": f"t{i}", "created_by_id": 1} for i in range(10)])
        rows = [{"id": i, "title": f"new{n}"} for n, i in enumerate(ids)]
        rows[-1]["title"] = None    # violates title NOT NULL: the one UPDATE fails as a whole
        with self.assertRaises(asyncpg.NotNullViolationError):
            await func_postgres_update(client_postgres=self.pool, client_postgres_conn=None, client_password_hasher=HASHER, cache_postgres_schema=self.schema, column_regex={}, table="test", obj_list=rows, created_by_id=1)
        self.assertEqual(sorted(await self.titles(f"id in {','.join(map(str, ids))}")), sorted(f"t{i}" for i in range(10)))
        with self.assertRaisesRegex(asyncpg.RaiseError, "operation not allowed on users"):
            await func_postgres_delete(client_postgres=self.pool, client_postgres_conn=None, cache_postgres_schema=self.schema, table="users", ids=[1], created_by_id=None)
        self.assertEqual(await self.pool.fetchval("SELECT count(*) FROM users WHERE id = 1"), 1)

    async def test_update_many_rows_keeps_each_value_and_type(self):
        ids = await self.create("test", [{"title": f"t{i}", "created_by_id": 1} for i in range(1500)])
        update = lambda rows: func_postgres_update(client_postgres=self.pool, client_postgres_conn=None, client_password_hasher=HASHER,
                                                   cache_postgres_schema=self.schema, column_regex={}, table="test", obj_list=rows, created_by_id=1)
        rows = [{"id": str(i), "type": str(n % 3), "rating": "7.5" if n % 2 else None, "description": f"d{n}"} for n, i in enumerate(ids)]
        self.assertEqual(sorted(await update(rows)), sorted(ids))
        stored = {r["id"]: r for r in await self.pool.fetch('SELECT id, type, rating, description FROM test WHERE id = ANY($1::bigint[])', ids)}
        for n, i in enumerate(ids):
            self.assertEqual((stored[i]["type"], stored[i]["rating"] and float(stored[i]["rating"]), stored[i]["description"]), (n % 3, 7.5 if n % 2 else None, f"d{n}"))
        self.assertEqual(await update([{"id": ids[0], "tags": "a,b", "metadata": '{"k": 1}'}]), [ids[0]])
        self.assertEqual(tuple(await self.pool.fetchrow("SELECT tags, metadata FROM test WHERE id = $1", ids[0])), (["a", "b"], '{"k": 1}'))

    async def test_relations_count_fetch_and_one_to_one(self):
        alpha_id, beta_id, _ = await self.seed_tests()
        await self.create("test_comment", [{"test_id": alpha_id, "description": f"c{i}", "created_by_id": 1} for i in range(3)])
        rows = await self.read(filter=[f"id in {alpha_id},{beta_id}"], relation=["id,test_comment,test_id,count,*", "id,test_comment,test_id,fetch|2,id,description"])
        self.assertEqual([(r["title"], r["test_comment_count"]) for r in rows], [("alpha", 3), ("beta", 0)])
        self.assertEqual([c["description"] for c in rows[0]["test_comment"]], ["c2", "c1"])
        self.assertEqual(rows[1]["test_comment"], [])
        comments = await self.read(table="test_comment", relation=["test_id,test,id,fetch|1,id,title"])
        self.assertEqual({c["test"]["title"] for c in comments}, {"alpha"})

    async def test_buffered_create_writes_only_on_flush(self):
        buffer = {}
        self.assertEqual(await self.create("test", [{"title": f"b{i}", "created_by_id": 1} for i in range(3)], mode="buffer", buffer=buffer), "buffered")
        self.assertEqual(await self.pool.fetchval("SELECT count(*) FROM test"), 0)
        self.assertEqual(await func_postgres_buffer_flush(client_postgres=self.pool, cache_postgres_schema=self.schema, buffer_postgres=buffer), "flushed")
        self.assertEqual(await self.titles(), ["b0", "b1", "b2"])

    async def test_create_stores_the_same_values_on_every_path(self):
        await self.pool.execute("CREATE TABLE typed (id bigserial PRIMARY KEY, j json, jb jsonb, arr integer[], iv interval, pt point, r4 int4range, nr numrange, dr daterange, tr tstzrange, b bytea, t text DEFAULT 'dflt')")
        self.schema = await func_postgres_schema_read(client_postgres=self.pool)
        row = {"j": {"a": [1, 2]}, "jb": {"k": "v"}, "arr": [1, 2], "iv": "1 day 02:00:00", "pt": "(1.5,2)", "r4": "[1,10)", "nr": [1.5, 2.5], "dr": "[2026-01-01,2026-02-01)", "tr": ["2026-01-01T00:00:00Z", None], "b": "hi", "t": "x"}
        empty = dict.fromkeys(row)
        expected = ('{"a": [1, 2]}', '{"k": "v"}', [1, 2], 93600, "(1.5,2)", "[1,10)", "[1.5,2.5)", "[2026-01-01,2026-02-01)", '["2026-01-01 00:00:00+00",)', b"hi", "x")
        read = "SELECT j::jsonb::text, jb::text, arr, extract(epoch FROM iv)::int, pt::text, r4::text, nr::text, dr::text, tr::text, b, t FROM typed WHERE id = ANY($1::bigint[]) ORDER BY id"
        await self.pool.execute("SET TIME ZONE 'UTC'")
        for name, rows, mode in (("one now", [row], "now"), ("two now", [row, empty], "now"), ("one buffered", [row], "buffer"), ("two buffered", [row, empty], "buffer")):
            with self.subTest(name):
                before = await self.pool.fetchval("SELECT coalesce(max(id), 0) FROM typed")
                buffer = {}
                await self.create("typed", rows, mode=mode, buffer=buffer)
                if mode == "buffer": await func_postgres_buffer_flush(client_postgres=self.pool, cache_postgres_schema=self.schema, buffer_postgres=buffer)
                async with self.pool.acquire() as conn:
                    await conn.execute("SET TIME ZONE 'UTC'")
                    stored = await conn.fetch(read, list(range(before + 1, before + 3)))
                self.assertEqual(tuple(stored[0]), expected)
                if len(rows) == 2: self.assertEqual(tuple(stored[1]), (None,) * 11)    # a null array stays NULL, not {}
        with self.assertRaisesRegex(Exception, "object keys mismatch"):    # a missing key would write NULL over the default
            await self.create("typed", [{"t": "a", "arr": [1]}, {"arr": [2]}])
        buffer = {}    # a trusted row (an API log) flushed alone: its dict goes to jsonb as an object
        await func_postgres_create(client_postgres=self.pool, client_postgres_conn=None, client_password_hasher=None, cache_postgres_schema=self.schema, buffer_postgres=buffer, column_regex={}, buffer_limit=10, mode="buffer", table="typed", obj_list=[{"jb": {"trusted": [1]}, "t": "log"}], is_trusted=True)
        await func_postgres_buffer_flush(client_postgres=self.pool, cache_postgres_schema=self.schema, buffer_postgres=buffer)
        self.assertEqual(await self.pool.fetchval("SELECT jb::text FROM typed WHERE t = 'log'"), '{"trusted": [1]}')

    async def verify_otp(self, code, email="a@example.test"):
        try:
            return await func_otp_verify(client_postgres=self.pool, otp=code, email=email, mobile=None, config_otp_expire_sec=600, config_otp_attempt_max=5)
        except Exception as error:
            return getattr(error, "status_code", 400), str(error)

    async def test_cleanup_age_boundary_and_table_isolation(self):
        from datetime import datetime
        from datetime import timedelta
        from function.postgres_crud import func_postgres_retention_delete
        cutoff = datetime.now(UTC) - timedelta(days=1)
        async with self.pool.acquire() as conn:
            for created_at in (cutoff - timedelta(seconds=1), cutoff, cutoff + timedelta(seconds=1)):
                await conn.execute("INSERT INTO otp (otp, created_at) VALUES (123456, $1)", created_at)
                await conn.execute("INSERT INTO log_api (created_at) VALUES ($1)", created_at)
            self.assertEqual(await func_postgres_retention_delete(conn=conn, table="otp", cutoff=cutoff, timeout_sec=5), 1)
            self.assertEqual(await conn.fetchval("SELECT count(*) FROM log_api"), 3)
            self.assertEqual(await func_postgres_retention_delete(conn=conn, table="log_api", cutoff=cutoff, timeout_sec=5), 1)
            self.assertEqual(await conn.fetchval("SELECT count(*) FROM otp"), 2)
            self.assertEqual(await conn.fetchval("SELECT count(*) FROM log_api"), 2)

    async def test_script_run_locks_records_and_fails_with_a_sentence(self):
        from function.schedule import func_schedule_check
        from function.schedule import func_schedule_parse
        from function.script import func_script_run
        await self.pool.execute("INSERT INTO script_run (script, started_by, status) VALUES ('job', 'manual', 1)")    # a run that died
        async with func_script_run(postgres_url=self.url, script="job"):
            with self.assertRaises(SystemExit) as second: await func_script_run(postgres_url=self.url, script="job").__aenter__()
            self.assertEqual(second.exception.code, 75)
            self.assertEqual(await func_schedule_check(client_postgres=self.pool, script="job", schedule=func_schedule_parse(value="every 1h"), timezone=UTC), "running")
            print("step: download")
            print("downloaded 3 rows")
        with self.assertRaisesRegex(Exception, "reach the source"):
            async with func_script_run(postgres_url=self.url, script="job"): raise Exception("Can't reach the source\ndetail")
        rows = [dict(row) for row in await self.pool.fetch("SELECT started_by, status, step, message FROM script_run WHERE script = 'job' ORDER BY id")]
        self.assertEqual(rows, [{"started_by": "manual", "status": 3, "step": None, "message": "stopped before finishing"},
                                {"started_by": "manual", "status": 2, "step": "download", "message": "downloaded 3 rows"},
                                {"started_by": "manual", "status": 3, "step": None, "message": "Can't reach the source"}])
        self.assertEqual(await func_schedule_check(client_postgres=self.pool, script="job", schedule=func_schedule_parse(value="every 1h"), timezone=UTC), "done")

    async def test_scheduled_cleanup_runs_as_a_script(self):
        import os
        import tempfile
        from datetime import datetime
        from datetime import timedelta
        from unittest.mock import patch
        from function.schedule import func_schedule_script_start
        await self.pool.execute("INSERT INTO otp (otp, created_at) VALUES (111111, $1), (222222, now())", datetime.now(UTC) - timedelta(days=2))
        old = datetime.now(UTC) - timedelta(days=100)
        await self.pool.execute("INSERT INTO script_run (script, started_by, status, created_at) VALUES ('job', 'manual', 2, $1), ('job', 'manual', 1, $1), ('job', 'manual', 2, now())", old)    # old done, old still running, new done
        await self.pool.execute("INSERT INTO queue_job (task, payload, status, created_at) VALUES ('cleanup_test', '{\"n\": 1}', 2, $1), ('cleanup_test', '{\"n\": 2}', 1, $1), ('cleanup_test', '{\"n\": 3}', 2, now())", old)    # old failed, old still waiting, new failed
        cwd = os.getcwd()
        with tempfile.TemporaryDirectory() as folder, patch.dict(os.environ, {"config_postgres_url_master": self.url}):
            os.chdir(folder)
            try: code = await func_schedule_script_start(client_postgres=self.pool, script="postgres_cleanup", module="script.postgres_cleanup", timeout_sec=120)
            finally: os.chdir(cwd)
        self.assertEqual(code, 0)
        self.assertEqual(await self.pool.fetchval("SELECT count(*) FROM otp"), 1)
        row = await self.pool.fetchrow("SELECT started_by, status, step, message FROM script_run WHERE script = 'postgres_cleanup'")
        self.assertEqual(dict(row), {"started_by": "schedule", "status": 2, "step": "master.queue_job", "message": "deleted rows: master.otp 1, master.log_api 0, master.script_run 1, master.queue_job 1"})
        self.assertEqual([r["status"] for r in await self.pool.fetch("SELECT status FROM script_run WHERE script = 'job' ORDER BY id")], [1, 2])    # the old finished run is gone; a run still going is kept
        self.assertEqual([(r["payload"], r["status"]) for r in await self.pool.fetch("SELECT payload::text, status FROM queue_job WHERE task = 'cleanup_test' ORDER BY id")], [('{"n": 2}', 1), ('{"n": 3}', 2)])    # the old failed job is gone; a job still waiting is kept, whatever its age

    async def test_otp_success_consumes_code_and_wrong_guesses_are_capped(self):
        code = func_otp_generate(client_postgres=self.pool, config_otp_length=6)
        await func_otp_save(client_postgres=self.pool, otp=code, email="a@example.test", mobile=None)
        self.assertEqual(await self.verify_otp(code + 1 if code < 999999 else code - 1), (400, "invalid otp code"))
        self.assertEqual(await self.verify_otp(code), "done")
        self.assertEqual(await self.pool.fetchval("SELECT count(*) FROM otp"), 0)
        code = func_otp_generate(client_postgres=self.pool, config_otp_length=6)
        await func_otp_save(client_postgres=self.pool, otp=code, email="a@example.test", mobile=None)
        wrong = code + 1 if code < 999999 else code - 1
        results = await asyncio.gather(*[self.verify_otp(wrong) for _ in range(20)])
        self.assertEqual(sum(r == (400, "invalid otp code") for r in results), 5)
        self.assertEqual(sum(r[0] == 429 for r in results), 15)
        self.assertEqual((await self.verify_otp(code))[0], 429)

    async def test_expired_otp_does_not_spend_attempts(self):
        await self.pool.execute("INSERT INTO otp (otp, email, created_at) VALUES (123456, 'old@example.test', now() - interval '1 hour')")
        self.assertEqual(await self.verify_otp(123456, "old@example.test"), (400, "otp code expired"))
        self.assertEqual(await self.pool.fetchval("SELECT attempt FROM otp"), 0)

    async def test_password_signup_and_login(self):
        user = await func_auth_signup_password(client_postgres=self.pool, client_password_hasher=HASHER, role=5, username="alice",
                                               password="correct", config_signup_allowed_roles=[5])
        login = lambda **c: func_auth_login_password(**(dict(client_postgres=self.pool, client_password_hasher=HASHER, field="username",
                                                             value="alice", password="correct", role=5) | c))
        self.assertEqual((await login())["id"], user["id"])
        for changes in ({"password": "wrong"}, {"value": "nobody"}, {"role": 6}):
            with self.subTest(changes=changes), self.assertRaisesRegex(Exception, "^invalid credentials$"):
                await login(**changes)
