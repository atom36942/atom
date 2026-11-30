"""The users-delete worker's loop, with its database and storage mocked: tasks are claimed on every poll (the owned-table list read again for each claimed batch), the retention purge runs at start and then once per PURGE_INTERVAL_SEC."""
import unittest
from unittest.mock import AsyncMock
from unittest.mock import patch

import script.worker_users_delete as worker


class StopLoop(Exception):
    pass


class WorkerLoopTests(unittest.IsolatedAsyncioTestCase):
    async def run_loop(self, *, polls, clock):
        """Runs worker_loop for polls idle sleeps (the clock gives time.monotonic, one value per read); returns the mocks."""
        sleeps = AsyncMock(side_effect=[None] * (polls - 1) + [StopLoop()])
        mocks = {"owned_tables_read": AsyncMock(return_value=[("note", ["created_by_id"], False)]), "retained_purge": AsyncMock(return_value=0), "worker_run_once": AsyncMock(return_value=0)}
        pool = AsyncMock()
        with patch.object(worker, "func_client_postgres", AsyncMock(return_value=pool)), patch.object(worker, "storage_client_open", AsyncMock(return_value={"s3": None, "azure": None})), \
             patch.multiple(worker, **mocks), patch.object(worker.asyncio, "sleep", sleeps), patch.object(worker.time, "monotonic", side_effect=clock):
            with self.assertRaises(StopLoop): await worker.worker_loop(postgres_url="postgresql://unused", storage={}, table_include={"note"}, ownership_column={"note": ["created_by_id"]}, retention_day=30)
        pool.close.assert_awaited_once()
        return mocks

    async def test_tasks_every_poll_purge_once_per_interval(self):
        hour = worker.PURGE_INTERVAL_SEC
        clock = iter([0, 5, 10, hour - 1, hour + 1, hour + 1, hour + 6])    # purge at 0, polls at 5, 10 and hour - 1 skip it, the poll past the hour purges again
        mocks = await self.run_loop(polls=5, clock=clock)
        self.assertEqual(mocks["worker_run_once"].await_count, 5)
        self.assertEqual(mocks["owned_tables_read"].await_count, 2)
        self.assertEqual(mocks["retained_purge"].await_count, 2)
        self.assertEqual(mocks["worker_run_once"].await_args.kwargs["table_include"], {"note"})

    async def test_a_claimed_batch_reads_the_owned_tables_again(self):
        conn = AsyncMock()
        conn.transaction = AsyncMock
        pool = type("Pool", (), {"acquire": lambda self: AsyncMock(__aenter__=AsyncMock(return_value=conn))})()
        owned = AsyncMock(return_value=[("note", ["created_by_id"], False), ("added_by_a_deploy", ["created_by_id"], False)])
        process = AsyncMock()
        for tasks, reads in (([], 0), ([{"id": 1, "user_id": 7, "type": 1, "worker_retry_count": 0}], 1)):
            owned.reset_mock()
            with self.subTest(tasks=len(tasks)), patch.multiple(worker, task_claim=AsyncMock(return_value=tasks), owned_tables_read=owned, task_process=process, task_complete=AsyncMock()):
                self.assertEqual(await worker.worker_run_once(pool=pool, table_include={"note"}, ownership_column={}), len(tasks))
                self.assertEqual(owned.await_count, reads)
        self.assertEqual(process.await_args.kwargs["owned_tables"], owned.return_value, "the batch uses the list read just now")
