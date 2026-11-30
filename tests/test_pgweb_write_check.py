"""pgweb's guard against unbounded writes in the query runner."""
import unittest

from function.pgweb_common import func_pgweb_write_check


class PgwebWriteCheckTests(unittest.TestCase):
    def refused(self, sql):
        with self.assertRaisesRegex(Exception, "unbounded_write"): func_pgweb_write_check(sql=sql)

    def test_bounded_and_read_statements_pass(self):
        for sql in ("SELECT 1", "UPDATE t SET a = 1 WHERE id = 2", "DELETE FROM t WHERE id = 2", "EXPLAIN DELETE FROM t", "WITH x AS (SELECT 1) SELECT * FROM x"):
            func_pgweb_write_check(sql=sql)

    def test_unbounded_writes_are_refused_however_written(self):
        for sql in ("DELETE FROM t", "update t set a = 1", "TRUNCATE t", "DROP TABLE t", "-- note\nDELETE FROM t", "/* x */ delete from t",
                    "SELECT 1; DELETE FROM t", "EXPLAIN ANALYZE DELETE FROM t", "EXPLAIN (ANALYZE, BUFFERS) UPDATE t SET a = 1",
                    "WITH x AS (DELETE FROM t RETURNING 1) SELECT 1"):
            self.refused(sql)

    def test_literals_never_split_or_hide_a_statement(self):
        for sql in ("UPDATE t SET note = 'drop table x; delete from t' WHERE id = 3", "SELECT $$; truncate t$$", "SELECT E'it\\'s; drop table t'", 'SELECT 1 AS "a;drop table t"'):
            with self.subTest(sql=sql): func_pgweb_write_check(sql=sql)

    def test_read_only_refuses_transaction_control_anywhere_in_a_script(self):
        read_only = lambda sql: func_pgweb_write_check(sql=sql, is_read_only=True)
        for sql in ("SELECT 1", "WITH x AS (SELECT 1) SELECT * FROM x", "SELECT 'commit; begin'", "SELECT 1 -- then commit", "EXPLAIN SELECT 1", "SELECT end_date FROM t", "SELECT * FROM do_log"):
            with self.subTest(allowed=sql): read_only(sql)
        for sql in ("BEGIN READ WRITE; DROP TABLE t; COMMIT", "commit; drop table t", "SELECT 1;\n  /* x */ COMMIT", "START TRANSACTION READ WRITE", "END; DELETE FROM t", "ROLLBACK", "ABORT", "SAVEPOINT a", "RELEASE a", "SET TRANSACTION READ WRITE",
                    "set session characteristics as transaction read write", "SET default_transaction_read_only = off", "SELECT set_config('default_transaction_read_only', 'off', false)", "SET LOCAL transaction_read_only TO off", "DO $$ BEGIN COMMIT; END $$", "CALL p()", "PREPARE TRANSACTION 'x'"):
            with self.subTest(refused=sql), self.assertRaisesRegex(Exception, "read-only mode refuses transaction control"): read_only(sql)

    def test_confirmed_or_read_only_skips_the_guard_but_not_empty_sql(self):
        func_pgweb_write_check(sql="DELETE FROM t", is_confirmed=True)
        func_pgweb_write_check(sql="DELETE FROM t", is_read_only=True)
        with self.assertRaisesRegex(Exception, "sql is required"): func_pgweb_write_check(sql="  ")
