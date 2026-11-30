"""Periodic tasks start and stop, and retention settings are checked, without database access."""
import asyncio
import contextlib
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock
from unittest.mock import patch

from function.background import func_background_tasks_start
from function.background import func_background_tasks_stop
from function.config_check import func_config_runtime_check


class CleanupTests(unittest.IsolatedAsyncioTestCase):
    async def test_shutdown_includes_the_schedule_task(self):
        state = SimpleNamespace(runtime_task_schedule=object())
        with patch("function.background.func_background_tasks_cancel", new=AsyncMock()) as cancel: await func_background_tasks_stop(app_state=state)
        self.assertIn(state.runtime_task_schedule, cancel.call_args.kwargs['task_list'])


    async def test_tasks_start_respects_read_only_and_stop_cancels_them(self):
        async def forever(**kwargs): await asyncio.Event().wait()
        names = ("runtime_task_postgres_buffer_flush", "runtime_task_schedule", "runtime_task_webhook", "runtime_task_memory_history", "runtime_task_inmemory_cache_cleanup")
        for is_read_only, expected in ((False, names), (True, ("runtime_task_memory_history", "runtime_task_inmemory_cache_cleanup"))):
            with self.subTest(is_read_only=is_read_only):
                state = SimpleNamespace(config_is_read_only=is_read_only, client_postgres_dict={"master": object()}, client_postgres_log_api=object(), runtime_error_count={},
                    buffer_postgres_create={}, buffer_postgres_log_api={}, cache_api_response={}, cache_api_response_bytes={"total": 0}, cache_ratelimiter={}, cache_token={},
                    config_postgres_buffer_flush_auto_sec=1, config_schedule_timezone="UTC", client_http=object(), config_is_webhook_active=True)
                stubs = {"func_webhook_deliver_periodic_task": forever, "func_background_buffer_flush_periodic_task": forever, "func_schedule_periodic_task": forever, "func_background_cache_cleanup_periodic_task": forever, "func_memory_history_periodic_task": forever,
                         "func_schedule_read": lambda **kwargs: {"postgres_cleanup": {}}, "func_schedule_timezone": lambda **kwargs: None}    # background imports them directly
                with contextlib.ExitStack() as stack:
                    for name, stub in stubs.items(): stack.enter_context(patch(f"function.background.{name}", new=stub))
                    func_background_tasks_start(app_state=state)
                self.assertEqual(tuple(name for name in names if hasattr(state, name)), expected)
                tasks = [getattr(state, name) for name in expected]
                await func_background_tasks_stop(app_state=state)
                self.assertTrue(all(task.cancelled() for task in tasks))

class RetentionCleanupTests(unittest.IsolatedAsyncioTestCase):
    async def test_queue_job_keeps_waiting_jobs_and_ages_out_failed_ones(self):
        """queue_job status 1 is a job still waiting: only failed jobs (status 2) are deleted by age, like script_run keeps a run still going."""
        import config
        from function.postgres_crud import func_postgres_retention_delete
        self.assertEqual(config.config_postgres_schema_master["control"]["table"]["retention_day"]["queue_job"], 30)
        for table, keep in (("queue_job", True), ("script_run", True), ("log_api", False)):
            with self.subTest(table=table):
                conn = SimpleNamespace(execute=AsyncMock(return_value="DELETE 0"))
                await func_postgres_retention_delete(conn=conn, table=table, cutoff=None, timeout_sec=1)
                self.assertEqual("AND status <> 1" in conn.execute.await_args.args[0], keep)


class RetentionConfigTests(unittest.TestCase):
    def state(self, retention):
        return SimpleNamespace(config_query_runner_rows_max=10, config_export_rows_max=10,
            config_sql_read_rows_default=10, config_sql_read_rows_max=10, config_sql_read_relation_rows_max=10,
            config_postgres_buffer_flush_auto_sec=60, config_uvicorn_workers=1, config_request_body_max_kb=10240, config_request_form_max_kb=102400, config_api_cache_inmemory_max_kb=102400,
            config_retention_day_user_soft_deleted=retention, config_otp_expire_sec=600,
            config_users_private_read_column=["username"],
            config_postgres_schema_master={"table": {"users": {"column": [{"name": "id"}, {"name": "username"}, {"name": "password", "read_blocked": ["my", "public", "private", "admin"]}]}, "otp": {"column": [{"name": "created_at"}]}}, "control": {"table": {"retention_day": {"otp": 1}}}})

    def test_retention_validation(self):
        for value in (None, 1, 30):
            func_config_runtime_check(app_state=self.state(value))
        for value in (0, -1, True, 1.5, '1', 36501):
            with self.subTest(value=value), self.assertRaises(ValueError):
                func_config_runtime_check(app_state=self.state(value))
        state = self.state(1)
        state.config_otp_expire_sec = 86400    # control.table.retention_day.otp (1 day) must outlast a code
        with self.assertRaisesRegex(ValueError, "control.table.retention_day.otp must exceed the OTP expiry window"):
            func_config_runtime_check(app_state=state)

    def test_flat_regex_setting_stops_startup(self):
        state = self.state(1); state.config_column_regex = {"email": ["^.+$", "x"]}
        with self.assertRaisesRegex(ValueError, "config_column_regex was removed in Atom 24.0.0: set regex and regex_message on each column"):
            func_config_runtime_check(app_state=state)

    def test_login_roles_are_every_role_or_a_list(self):
        from function import func_auth_role_allowed_values
        import config
        self.assertEqual(config.config_login_allowed_roles, ["*"], "Atom's default: every role may log in")
        self.assertIsNone(func_auth_role_allowed_values(roles=["*"]))
        self.assertEqual(func_auth_role_allowed_values(roles=[1, 2]), [1, 2])
        for value in (["*"], [1, 2], (1,)):
            state = self.state(1); state.config_login_allowed_roles = value
            func_config_runtime_check(app_state=state)
        for value in ([], ["*", 1], ["1"], [True], "*", None):
            state = self.state(1); state.config_login_allowed_roles = value
            with self.subTest(value=value), self.assertRaisesRegex(ValueError, "config_login_allowed_roles must be"):
                func_config_runtime_check(app_state=state)

    def test_removed_users_and_column_settings_stop_startup(self):
        for key in ("config_column_token_encode", "config_column_users_private_read", "config_column_single_update", "config_column_users_my_blocked", "config_column_users_blocked"):
            state = self.state(1); setattr(state, key, ["id"])
            with self.subTest(key=key), self.assertRaisesRegex(ValueError, f"{key} was removed in Atom 24.0.0: list the users columns in config_users_token_column"):
                func_config_runtime_check(app_state=state)
        for key in ("config_column_read_blocked", "config_column_audit_blocked", "config_column_admin", "config_column_ownership_read", "config_column_ownership_update", "config_column_ownership_delete"):
            state = self.state(1); setattr(state, key, ["id"])
            with self.subTest(key=key), self.assertRaisesRegex(ValueError, f"{key} was removed in Atom 24.0.0: use "):
                func_config_runtime_check(app_state=state)
        for key, value, message in (("config_users_private_read_column", ["password"], "users.password is read_blocked for private"), ("config_users_token_column", ["city"], "config_users_token_column: city is not a column of users"),
                                    ("config_users_update_alone_column", "email", "must be a list of users column names"), ("config_is_root_user", "yes", "config_is_root_user must be True or False")):
            state = self.state(1); setattr(state, key, value)
            with self.subTest(key=key), self.assertRaisesRegex(ValueError, message):
                func_config_runtime_check(app_state=state)
        state = self.state(1); state.config_users_token_column = ("id",)    # a .env override loads as a tuple
        func_config_runtime_check(app_state=state)

    def test_removed_config_sql_stops_startup_and_cache_limits_are_checked(self):
        state = self.state(1)
        state.config_sql = {}
        with self.assertRaisesRegex(ValueError, "config_sql was removed in Atom 9.0.0"):
            func_config_runtime_check(app_state=state)
        for value in (-1, True, 1.5, "10"):
            state = self.state(1)
            state.config_cache_rows_max_users_role = value
            with self.subTest(value=value), self.assertRaisesRegex(ValueError, "config_cache_rows_max_users_role must be an integer"):
                func_config_runtime_check(app_state=state)
        state = self.state(1)
        state.config_cache_rows_max_users_role = 0
        func_config_runtime_check(app_state=state)

    def test_settings_renamed_in_34_stop_startup_naming_the_new_name(self):
        for old_key, new_key in (("config_access_token_expires_sec", "config_access_token_expire_sec"), ("config_otp_expiry_sec", "config_otp_expire_sec"), ("config_blob_expire_sec_upload", "config_blob_upload_expire_sec"), ("config_export_limit", "config_export_rows_max"), ("config_sql_read_limit_max", "config_sql_read_rows_max"), ("config_cache_row_limit_config", "config_cache_rows_max_config"), ("config_ai_model_claude", "config_ai_model_anthropic")):
            state = self.state(1)
            setattr(state, old_key, 1)
            with self.subTest(key=old_key), self.assertRaisesRegex(ValueError, f"^{old_key} was renamed in Atom 34.0.0 to {new_key}"): func_config_runtime_check(app_state=state)

    def test_unknown_ai_service_stops_startup(self):
        state = self.state(1)
        state.config_ai_services = ["gemini", "claude"]
        with self.assertRaisesRegex(ValueError, "config_ai_services: unknown claude, allowed: gemini, openai, anthropic \\(claude was renamed to anthropic"): func_config_runtime_check(app_state=state)
        state.config_ai_services = ["gemini", "openai", "anthropic"]
        func_config_runtime_check(app_state=state)

    def test_old_retention_names_stop_startup(self):
        state = self.state(1)
        state.config_otp_retention_day = 1
        with self.assertRaisesRegex(ValueError, "config_otp_retention_day was renamed to control.table.retention_day.otp"):
            func_config_runtime_check(app_state=state)
        for key in ("config_retention_day_table_otp", "config_retention_day_table_log_api"):    # 23.0.0: a table's retention is retention_day on the table
            state = self.state(1)
            setattr(state, key, 1)
            with self.assertRaisesRegex(ValueError, f"{key} was removed: use control.table.retention_day in config_postgres_schema_<name>"):
                func_config_runtime_check(app_state=state)
        for old_key, new_key in (("config_retention_day_otp", "control.table.retention_day.otp"), ("config_retention_day_users_delete", "config_retention_day_user_soft_deleted"), ("config_webhook_is_active", "config_is_webhook_active"), ("config_sftp_is_host_verify", "config_is_sftp_host_verify"), ("config_cors_allow_credentials", "config_is_cors_allow_credentials")):
            state = self.state(1)
            setattr(state, old_key, 1)
            with self.assertRaisesRegex(ValueError, f"{old_key} was renamed to {new_key}"):
                func_config_runtime_check(app_state=state)

