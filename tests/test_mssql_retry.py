"""func_mssql_run tries a dropped connection (08S01) again on a fresh pooled connection, up to MSSQL_ATTEMPTS in all; any other error is raised at once."""
import unittest
from contextlib import asynccontextmanager
from unittest.mock import AsyncMock
from unittest.mock import patch

from function.mssql import MSSQL_ATTEMPTS
from function.mssql import func_mssql_run


class Pool:
    """An aioodbc-like pool that counts each connection it lends."""
    def __init__(self):
        self.acquired = 0

    @asynccontextmanager
    async def acquire(self):
        self.acquired += 1
        yield f"conn{self.acquired}"


class MssqlRetryTests(unittest.IsolatedAsyncioTestCase):
    async def run_with(self, errors):
        pool, seen = Pool(), []
        async def run(conn):
            seen.append(conn)
            if errors: raise errors.pop(0)
            return "rows"
        with patch("function.mssql.asyncio.sleep", new=AsyncMock()):
            try: return await func_mssql_run(client_mssql=pool, run=run), seen
            except Exception as error: return error, seen

    async def test_a_dropped_connection_is_tried_again_on_a_fresh_connection(self):
        self.assertEqual(await self.run_with([Exception("[08S01] Communication link failure")]), ("rows", ["conn1", "conn2"]))

    async def test_it_gives_up_after_the_last_attempt(self):
        error, seen = await self.run_with([Exception("08S01 link failure") for _ in range(MSSQL_ATTEMPTS)])
        self.assertIn("08S01", str(error))
        self.assertEqual(len(seen), MSSQL_ATTEMPTS)

    async def test_any_other_error_is_raised_at_once(self):
        error, seen = await self.run_with([Exception("[42000] Incorrect syntax")])
        self.assertIn("42000", str(error))
        self.assertEqual(seen, ["conn1"])
