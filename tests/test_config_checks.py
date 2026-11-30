"""Startup validation of PostgreSQL connection settings."""
import unittest
from types import SimpleNamespace

from fastapi import FastAPI

import config

from function import func_config_api_check
from function import func_config_extend_alias_check
from function import func_config_extend_atom_check
from function import func_config_database_check
from function import func_config_log_api_table_check
from function import func_config_runtime_check
from function.postgres_schema import func_postgres_schema_config_validate

URL = "postgresql://user@localhost:5432/db"


def state(**changes):
    return SimpleNamespace(**({"config_postgres_pool_min_size": 1, "config_postgres_pool_max_size": 5, "config_postgres_url_dict": {},
                               } | changes))



def users_schema(*token):
    """A users table with these columns (id always); the token holds them through config_users_token_column (users_token)."""
    return {"table": {"users": {"column": [{"name": "id", "datatype": "bigint", "is_primary_key": True}, *[{"name": name, "datatype": "text"} for name in token if name != "id"]]}}}

class IndexSortOrderTests(unittest.TestCase):
    def validate(self, index):
        func_postgres_schema_config_validate(config_postgres_schema={"table": {"item": {"column": [{"name": "id", "datatype": "bigint", "is_primary_key": True}, {"name": "score", "datatype": "text", "index": [index]}]}}})

    def test_a_btree_column_may_name_its_sort_order(self):
        for index in ("btree(score desc nulls last,id)", "btree(score asc,id)", "btree(score nulls first)", "btree(score,id)", "gin_trgm(score)"): self.validate(index)

    def test_a_wrong_order_or_an_order_on_another_type_stops_startup(self):
        for index, message in (("btree(score downward,id)", "only asc or desc"), ("gin_trgm(score desc)", "only on btree"), ("btree(scores desc)", "non-existent column 'scores'")):
            with self.subTest(index=index), self.assertRaisesRegex(Exception, message): self.validate(index)


class ConfigExtendKeepsAtomTests(unittest.TestCase):
    BASE = SimpleNamespace(config_api={"GET /health": {"id": 1}, "GET /info": {"id": 2}}, config_postgres_schema_master={"table": {"users": [], "log_api": []}, "sql": {}, "control": {"global": {"extension": ["postgis", "pg_trgm"], "is_truncate_disabled": True}}},
                           config_users_role_label={1: "Admin"})

    def check(self, **extend):
        func_config_extend_atom_check(config_module=self.BASE, config_extend_module=SimpleNamespace(**extend))

    def test_extending_any_way_passes(self):
        postgres = {**self.BASE.config_postgres_schema_master, "table": {**self.BASE.config_postgres_schema_master["table"]}}    # Atom's top level and tables, as config_extend.py writes it
        postgres["table"].update({"task": [], "users": [{"name": "id"}]})    # a new table, and Atom's users columns changed
        self.check(config_api={**self.BASE.config_api, "GET /health": {"id": 1, "is_active": False}, "GET /task": {"id": 200}}, config_postgres_schema_master=postgres)
        self.check(config_api=dict(self.BASE.config_api))    # a copy works as well as **base
        self.check(config_options={})    # other dicts are not checked
        self.check()
        func_config_extend_atom_check(config_module=self.BASE, config_extend_module=None)

    def test_postgres_keeps_every_part_and_entry_atom_defines(self):
        base = self.BASE.config_postgres_schema_master
        self.check(config_postgres_schema_master={**base, "control": {"global": {"extension": [*base["control"]["global"]["extension"], "hstore"], "is_truncate_disabled": False, "is_new": True}}, "table": {**base["table"], "task": []}})    # values change, additions are free
        with self.assertRaisesRegex(Exception, r"config_postgres_schema_master drops 3 of Atom's entries \(sql, control, table.log_api\)"):
            self.check(config_postgres_schema_master={"table": {"users": []}})    # written from scratch: Atom's parts are gone
        with self.assertRaisesRegex(Exception, r"drops 2 of Atom's entries \(control.global.is_truncate_disabled, control.global.extension.pg_trgm\)"):
            self.check(config_postgres_schema_master={**base, "control": {"global": {"extension": ["postgis"]}}})

    def test_access_lists_keep_atom_tables_unless_moved(self):
        base = {**self.BASE.config_postgres_schema_master, "control": {**self.BASE.config_postgres_schema_master["control"], "tier": {"my": {"read": ["log_api", "message"]}}}}
        atom = SimpleNamespace(**{**vars(self.BASE), "config_postgres_schema_master": base})
        check = lambda **extend: func_config_extend_atom_check(config_module=atom, config_extend_module=SimpleNamespace(**extend))
        check(config_postgres_schema_master={**base, "control": {**base["control"], "tier": {"my": {"read": [*base["control"]["tier"]["my"]["read"], "task"]}}}})    # added to
        with self.assertRaisesRegex(Exception, r"drops 2 of Atom's entries \(control.tier.my.read.log_api, control.tier.my.read.message\)"):
            check(config_postgres_schema_master={**base, "control": {**base["control"], "tier": {"my": {"read": ["task"]}}}})
        with self.assertRaisesRegex(Exception, r"drops 1 of Atom's entries \(control.tier.my\)"):
            check(config_postgres_schema_master={**base, "control": {**base["control"], "tier": {}}})    # a tier left out
        moved = {**base, "table": {"users": []}, "control": {**base["control"], "tier": {"my": {"read": ["message"]}}}}    # log_api lives in the logs database now
        check(config_postgres_schema_master=moved, config_postgres_schema_logs={"table": {"log_api": []}})

    def test_role_labels_keep_atom_codes_but_labels_and_additions_are_free(self):
        self.check(config_users_role_label={1: "Owner", 2: "User"})
        with self.assertRaisesRegex(Exception, r"config_users_role_label drops 1 of Atom's codes \(1\); fix: \{\*\*base_config_users_role_label, 2: \"User\"\}"):
            self.check(config_users_role_label={2: "User"})

    def test_dropping_atom_routes_or_tables_stops_startup(self):
        with self.assertRaisesRegex(Exception, r"config_api drops 2 of Atom's routes \(GET /health, GET /info\); fix: \{\*\*base_config_api, \.\.\.\}"):
            self.check(config_api={"GET /task": {"id": 200}})
        with self.assertRaisesRegex(Exception, r"config_postgres_schema_master drops 1 of Atom's entries \(table.log_api\); fix: \{\*\*base_config_postgres_schema_master, \"table\": \{\*\*base_config_postgres_schema_master\[\"table\"\], \.\.\.\}\}"):
            self.check(config_postgres_schema_master={**self.BASE.config_postgres_schema_master, "table": {"users": [], "task": []}})

    def test_an_atom_table_may_live_in_another_database(self):
        self.check(config_postgres_schema_master={**self.BASE.config_postgres_schema_master, "table": {"users": []}}, config_postgres_schema_logs={"table": {"log_api": []}})    # log_api with config_postgres_db_log_api = "logs"


class ConfigExtendAliasTests(unittest.TestCase):
    def test_alias_starting_with_config_is_rejected(self):
        base = SimpleNamespace(config_options={"gender": []}, config_is_prod=True)
        with self.assertRaisesRegex(Exception, "config_options_base is an alias of config_options; name it base_config_options"):
            func_config_extend_alias_check(config_module=base, config_extend_module=SimpleNamespace(config_options_base=base.config_options))

    def test_normal_extend_names_pass(self):
        base = SimpleNamespace(config_options={"gender": []}, config_is_prod=True)
        extend = SimpleNamespace(base_config_options=base.config_options, config_options={**base.config_options}, config_new_flag=True, config_new_list=[1])
        func_config_extend_alias_check(config_module=base, config_extend_module=extend)
        func_config_extend_alias_check(config_module=base, config_extend_module=SimpleNamespace(config_options=base.config_options))
        func_config_extend_alias_check(config_module=base, config_extend_module=None)


class DatabaseConfigCheckTests(unittest.TestCase):
    def test_valid_setups_pass(self):
        for url_dict in ({}, {"master": URL}, {"master": URL, "logs": URL}):
            with self.subTest(url_dict=url_dict):
                func_config_database_check(app_state=state(config_postgres_url_dict=url_dict))

    def test_url_without_name_suffix_is_rejected(self):
        for key in ("config_postgres_url", "config_redis_url", "config_clickhouse_url", "config_mssql_url"):
            with self.subTest(key=key), self.assertRaisesRegex(Exception, f"{key} needs a name suffix"):
                func_config_database_check(app_state=state(**{key: "x"}))

    def test_master_is_required_once_any_database_is_set(self):
        with self.assertRaisesRegex(Exception, "config_postgres_url_master is required"):
            func_config_database_check(app_state=state(config_postgres_url_dict={"logs": URL}))

    def test_a_pool_size_per_database(self):
        from starlette.datastructures import State
        from function import func_client_pool_size
        settings = {"config_postgres_url_dict": {"master": URL, "test": URL}, "config_postgres_pool_max_size_test": 3, "config_postgres_pool_min_size_test": 1,
                    "config_mssql_url_dict": {"erp": "Driver=x"}, "config_mssql_pool_min_size": 1, "config_mssql_pool_max_size": 10, "config_mssql_pool_max_size_erp": 4}
        func_config_database_check(app_state=state(**settings))
        app_state = State()
        for key, value in state(**settings).__dict__.items(): setattr(app_state, key, value)    # Starlette's State, as at startup
        func_config_database_check(app_state=app_state)
        self.assertEqual(func_client_pool_size(app_state=app_state, db="postgres", name="test"), {"min_size": 1, "max_size": 3})
        self.assertEqual(func_client_pool_size(app_state=app_state, db="postgres", name="master"), {"min_size": 1, "max_size": 5}, "no override: the shared sizes")
        self.assertEqual(func_client_pool_size(app_state=app_state, db="mssql", name="erp"), {"min_size": 1, "max_size": 4})

    def test_a_pool_size_for_an_unknown_database_or_below_its_min_stops_startup(self):
        urls = {"config_postgres_url_dict": {"master": URL, "test": URL}}
        with self.assertRaisesRegex(Exception, r"config_postgres_pool_max_size_tset: no database named tset \(config_postgres_url_tset is not set\)"):
            func_config_database_check(app_state=state(**urls, config_postgres_pool_max_size_tset=3))
        with self.assertRaisesRegex(Exception, r"config_postgres_pool_max_size_test \(2\) must be at least its min size \(4\)"):
            func_config_database_check(app_state=state(**urls, config_postgres_pool_min_size_test=4, config_postgres_pool_max_size_test=2))
        with self.assertRaisesRegex(Exception, "config_postgres_pool_min_size_test must be an integer of at least 1"):
            func_config_database_check(app_state=state(**urls, config_postgres_pool_min_size_test=0))

    def test_the_connection_warning_adds_up_each_pools_own_size_per_server(self):
        import asyncio
        import io
        from contextlib import redirect_stdout
        from unittest.mock import AsyncMock
        from unittest.mock import MagicMock
        from function import func_config_postgres_connections_check
        def pool(max_size, server="10.0.0.1:5432"):
            conn = MagicMock(fetchrow=AsyncMock(return_value={"max_connections": 25, "reserved": 3, "server": server}))
            return MagicMock(get_max_size=MagicMock(return_value=max_size), acquire=MagicMock(return_value=MagicMock(__aenter__=AsyncMock(return_value=conn), __aexit__=AsyncMock(return_value=False))))
        def warnings(pools):
            printed = io.StringIO()
            with redirect_stdout(printed): asyncio.run(func_config_postgres_connections_check(app_state=SimpleNamespace(config_uvicorn_workers=1), client_postgres_dict=pools))
            return printed.getvalue()
        self.assertIn("master, test: 1 workers x 23 connections across 2 pools on one server = up to 23, above max_connections 25 minus 3 reserved", warnings({"master": pool(20), "test": pool(3)}))
        self.assertEqual(warnings({"master": pool(18), "test": pool(3)}), "", "21 fits in 22")
        self.assertEqual(warnings({"master": pool(20), "test": pool(20, server="10.0.0.2:5432")}), "", "two servers: each has its own 22")

    def test_clickhouse_dict_names_and_urls_are_checked(self):
        func_config_database_check(app_state=state(config_clickhouse_url_dict={"master": "clickhouse://localhost", "events": "https://ch:8443"}))
        with self.assertRaisesRegex(Exception, "invalid config_clickhouse_url_dict name"):
            func_config_database_check(app_state=state(config_clickhouse_url_dict={"bad-name": "clickhouse://localhost"}))
        with self.assertRaisesRegex(Exception, "must be dict"):
            func_config_database_check(app_state=state(config_clickhouse_url_dict="clickhouse://localhost"))

    def test_mssql_dict_names_are_checked(self):
        func_config_database_check(app_state=state(config_mssql_url_dict={"master": "SERVER=m", "erp": "SERVER=e"}))
        with self.assertRaisesRegex(Exception, "invalid config_mssql_url_dict name"):
            func_config_database_check(app_state=state(config_mssql_url_dict={"1erp": "SERVER=e"}))

    def test_log_database_must_have_log_api_table(self):
        log_state = lambda schema, **changes: SimpleNamespace(**({"cache_log_api_database": "logs", "config_is_read_only": False, "client_postgres_dict": {"master": object(), "logs": object()}, "cache_postgres_schema_dict": {"master": {}, "logs": schema}, "config_is_log_api": True} | changes))
        with self.assertRaisesRegex(Exception, "database logs has no log_api table"):
            func_config_log_api_table_check(app_state=log_state({"other": {}}))
        func_config_log_api_table_check(app_state=log_state({"log_api": {}}))
        func_config_log_api_table_check(app_state=log_state({}, config_is_read_only=True))    # no logging in read-only mode
        func_config_log_api_table_check(app_state=log_state({}, config_is_log_api=False))    # logging off
        func_config_log_api_table_check(app_state=log_state({}, client_postgres_dict={}))    # no databases configured

    def test_removed_settings_stop_startup(self):
        limits = dict.fromkeys(("config_query_runner_rows_max", "config_export_rows_max", "config_sql_read_rows_default", "config_sql_read_rows_max", "config_sql_read_relation_rows_max", "config_postgres_buffer_flush_auto_sec", "config_uvicorn_workers", "config_request_body_max_kb", "config_request_form_max_kb", "config_api_cache_inmemory_max_kb"), 100)
        state = lambda: SimpleNamespace(**limits, config_buffer_rows_max=1000)
        func_config_runtime_check(app_state=state())
        for key in ("config_permission_table", "config_permission_user_roles", "config_permission_user_column_blocked", "config_permission_user_create_roles", "config_permission_table_write_allowed"):
            with self.subTest(key=key), self.assertRaisesRegex(Exception, f"{key} was removed in Atom 22.0.0 with the /permission routes: grant a user the id of the /admin route"): func_config_runtime_check(app_state=SimpleNamespace(**vars(state()), **{key: []}))
        with self.assertRaisesRegex(Exception, r"config_schedule_check_sec was removed in Atom 22.0.0: fixed in code"): func_config_runtime_check(app_state=SimpleNamespace(**vars(state()), config_schedule_check_sec=600))
        with self.assertRaisesRegex(Exception, r"config_webhook_poll_sec was removed in Atom 22.0.0: webhook timing is fixed .* \(and 1 more: config_webhook_retry_max\)"): func_config_runtime_check(app_state=SimpleNamespace(**vars(state()), config_webhook_retry_max=3, config_webhook_poll_sec=1))

    def test_sns_otp_template_must_hold_otp_and_every_field(self):
        limits = dict.fromkeys(("config_query_runner_rows_max", "config_export_rows_max", "config_sql_read_rows_default", "config_sql_read_rows_max", "config_sql_read_relation_rows_max", "config_postgres_buffer_flush_auto_sec", "config_uvicorn_workers", "config_request_body_max_kb", "config_request_form_max_kb", "config_api_cache_inmemory_max_kb"), 100)
        check = lambda template: func_config_runtime_check(app_state=SimpleNamespace(**limits, config_buffer_rows_max=1000, config_sns_otp_template=template))
        good = {"message": "Your code is {otp}", "template_id": "t", "entity_id": "e", "sender_id": "ATOM"}
        check(None)
        check(good)
        for template in ({**good, "message": "Your code"}, {k: v for k, v in good.items() if k != "sender_id"}, {**good, "extra": "x"}, {**good, "template_id": ""}, "Your code is {otp}"):
            with self.subTest(template=template), self.assertRaisesRegex(ValueError, "config_sns_otp_template must be"): check(template)

    def test_password_hash_profile_must_be_a_known_profile(self):
        limits = dict.fromkeys(("config_query_runner_rows_max", "config_export_rows_max", "config_sql_read_rows_default", "config_sql_read_rows_max", "config_sql_read_relation_rows_max", "config_postgres_buffer_flush_auto_sec", "config_uvicorn_workers", "config_request_body_max_kb", "config_request_form_max_kb", "config_api_cache_inmemory_max_kb"), 100)
        check = lambda profile: func_config_runtime_check(app_state=SimpleNamespace(**limits, config_buffer_rows_max=1000, config_password_hash_profile=profile))
        for profile in ("owasp", "strong"): check(profile)
        for profile in ("weak", "OWASP", None, 19456):
            with self.subTest(profile=profile), self.assertRaisesRegex(ValueError, "config_password_hash_profile must be one of owasp, strong"): check(profile)
        self.assertEqual(config.config_password_hash_profile, "owasp")

    def test_buffer_rows_max_must_be_an_integer_of_at_least_1000(self):
        limits = dict.fromkeys(("config_query_runner_rows_max", "config_export_rows_max", "config_sql_read_rows_default", "config_sql_read_rows_max", "config_sql_read_relation_rows_max", "config_postgres_buffer_flush_auto_sec", "config_uvicorn_workers", "config_request_body_max_kb", "config_request_form_max_kb", "config_api_cache_inmemory_max_kb"), 100)
        runtime_state = lambda value: SimpleNamespace(**limits, config_buffer_rows_max=value)
        for value in (1000, 100000):
            func_config_runtime_check(app_state=runtime_state(value))
        for value in (999, "100000", True):
            with self.subTest(value=value), self.assertRaisesRegex(Exception, "config_buffer_rows_max must be an integer of at least 1000"):
                func_config_runtime_check(app_state=runtime_state(value))


class ApiIdCheckTests(unittest.TestCase):
    def app(self, api_id):
        app = FastAPI(openapi_url=None, docs_url=None, redoc_url=None)
        def project(): pass
        project.__module__ = "router_extend.feature"
        app.get("/x")(project)
        app.state.config_api = {"GET /x": {"id": api_id, "auth": []}}
        app.state.config_uvicorn_workers = 1
        return app

    def test_project_routes_use_ids_from_200(self):
        func_config_api_check(app=self.app(200))
        with self.assertRaisesRegex(Exception, "project routes use ids from 200"):
            func_config_api_check(app=self.app(199))


class AdminPermissionCheckTests(unittest.TestCase):
    def app(self, cfg):
        app = FastAPI(openapi_url=None, docs_url=None, redoc_url=None)
        app.get("/admin/x")(lambda: None)
        app.state.config_api = {"GET /admin/x": {"id": 205, "auth": ["jwt"], **cfg}}
        app.state.config_postgres_schema_master = users_schema("id", "role", "permissions")
        app.state.config_users_token_column = ["id", "role", "permissions"]
        app.state.config_uvicorn_workers = 1
        return app

    def test_admin_routes_need_a_permission_or_a_role(self):
        for cfg in ({"user_check_permission": {"mode": "token"}}, {"user_check_permission": {"mode": "realtime"}}, {"user_check_role": {"mode": "token", "roles": [1, 2]}}, {"user_check_role": {"mode": "token", "roles": [2]}, "user_check_permission": {"mode": "token"}}):
            with self.subTest(cfg=cfg): func_config_api_check(app=self.app(cfg))    # a project may open an admin route to a role instead of per-user grants
        for cfg in ({}, {"user_check_deactivated": {"mode": "token"}}):
            with self.subTest(cfg=cfg), self.assertRaisesRegex(Exception, "admin routes need user_check_permission or user_check_role"): func_config_api_check(app=self.app(cfg))
        with self.assertRaisesRegex(Exception, "invalid user_check_permission"): func_config_api_check(app=self.app({"user_check_permission": {"mode": "token", "action": "read"}}))    # an id, no action


class GroupGateCheckTests(unittest.TestCase):
    def app(self, path, cfg):
        app = FastAPI(openapi_url=None, docs_url=None, redoc_url=None)
        app.get(path)(lambda: None)
        app.state.config_api = {f"GET {path}": {"id": 205, **cfg}}
        app.state.config_postgres_schema_master = users_schema("id", "role", "permissions")
        app.state.config_users_token_column = ["id", "role", "permissions"]
        app.state.config_uvicorn_workers = 1
        return app

    def test_a_role_permission_or_user_check_needs_a_credential(self):
        for cfg in ({"user_check_role": {"mode": "token", "roles": [2]}}, {"user_check_permission": {"mode": "token"}}, {"user_check_deactivated": {"mode": "token"}}, {"user_check_deleted": {"mode": "token"}}):
            with self.subTest(cfg=cfg), self.assertRaisesRegex(Exception, "needs a credential"): func_config_api_check(app=self.app("/x/y", {"auth": [], **cfg}))


class PermissionConfigCheckTests(unittest.TestCase):
    def app(self, cfg, labels=None, token_encode=("id", "role", "permissions")):
        app = FastAPI(openapi_url=None, docs_url=None, redoc_url=None)
        app.get("/x")(lambda: None)
        app.state.config_api = {"GET /x": {"id": 205, "auth": ["jwt"], **cfg}}
        app.state.config_postgres_schema_master = users_schema(*token_encode)
        app.state.config_users_token_column = list(token_encode)
        app.state.config_uvicorn_workers = 1
        return app

    def test_permission_route_is_checked_at_startup(self):
        func_config_api_check(app=self.app({"user_check_permission": {"mode": "token"}}))
        func_config_api_check(app=self.app({"user_check_permission": {"mode": "token"}, "user_check_role": {"mode": "token", "roles": [1, 2]}}))
        func_config_api_check(app=self.app({"user_check_permission": {"mode": "realtime"}}, None, ("id", "role")))    # realtime reads the users row, so the token needn't carry permissions
        for cfg, labels, token_encode, message in [
            ({"user_check_permission": {"mode": "inmemory"}}, None, ("permissions",), "allowed: token, realtime"),
            ({"user_check_permission": {"mode": "token", "id": 9}}, None, ("permissions",), "invalid user_check_permission"),
            ({"user_check_permission": True}, None, ("permissions",), "invalid user_check_permission"),
            ({"user_check_permission": {"mode": "token"}}, None, ("id", "role"), "add \"permissions\" to config_users_token_column"),
        ]:
            with self.subTest(cfg=cfg, labels=labels), self.assertRaisesRegex(Exception, message):
                func_config_api_check(app=self.app(cfg, labels, token_encode))


class WebsocketConfigCheckTests(unittest.TestCase):
    def app(self, socket_cfg, http_cfg=None):
        app = FastAPI(openapi_url=None, docs_url=None, redoc_url=None)
        app.get("/x")(lambda: None)
        async def socket(websocket): pass
        app.websocket("/ws")(socket)
        app.state.config_api = {"GET /x": http_cfg or {"id": 1, "auth": []}, "WS /ws": socket_cfg}
        app.state.config_uvicorn_workers = 1
        app.state.config_webhook_verify_scheme = config.config_webhook_verify_scheme
        return app

    def test_websocket_entry_takes_only_id_and_is_active(self):
        func_config_api_check(app=self.app({"id": 2}))
        func_config_api_check(app=self.app({"id": 2, "is_active": False}))
        for key, value in (("auth", []), ("user_check_role", {"mode": "token", "roles": [1]}), ("rate_limit", {"mode": "inmemory", "limit": 5, "window_sec": 60})):
            with self.subTest(key=key), self.assertRaisesRegex(Exception, f"websocket routes accept only id and is_active \\({key} is HTTP-only"):
                func_config_api_check(app=self.app({"id": 2, key: value}))

    def test_is_log_api_must_be_a_boolean(self):
        func_config_api_check(app=self.app({"id": 2}, http_cfg={"id": 1, "auth": [], "is_log_api": False}))
        with self.assertRaisesRegex(Exception, "invalid GET /x is_log_api: expected bool"):
            func_config_api_check(app=self.app({"id": 2}, http_cfg={"id": 1, "auth": [], "is_log_api": "no"}))

    def test_http_entry_needs_a_valid_auth_list(self):
        with self.assertRaisesRegex(Exception, "/x missing required key: auth"):
            func_config_api_check(app=self.app({"id": 2}, http_cfg={"id": 1}))
        for auth in (True, ["bearer"], ["jwt", "jwt"], "jwt"):
            with self.subTest(auth=auth), self.assertRaisesRegex(Exception, "/x invalid auth"):
                func_config_api_check(app=self.app({"id": 2}, http_cfg={"id": 1, "auth": auth}))
        for auth in ([], ["jwt"], ["api_key"], ["jwt", "api_key"]):
            with self.subTest(auth=auth): func_config_api_check(app=self.app({"id": 2}, http_cfg={"id": 1, "auth": auth}))

    def test_webhook_verify_needs_a_known_scheme_a_config_secret_and_no_auth(self):
        ok = {"scheme": "stripe", "secret": "config_webhook_secret_stripe"}
        func_config_api_check(app=self.app({"id": 2}, http_cfg={"id": 1, "auth": [], "webhook_verify": ok}))
        for cfg, message in (({"auth": [], "webhook_verify": {**ok, "scheme": "paypal"}}, "unknown scheme 'paypal'"), ({"auth": [], "webhook_verify": {**ok, "secret": "whsec_x"}}, "secret must name a config_ setting"),
                             ({"auth": ["jwt"], "webhook_verify": ok}, "auth must be \\[\\]"), ({"auth": [], "webhook_verify": {"scheme": "stripe"}}, "invalid webhook_verify")):
            with self.subTest(cfg=cfg), self.assertRaisesRegex(Exception, message): func_config_api_check(app=self.app({"id": 2}, http_cfg={"id": 1, **cfg}))

    def test_old_is_token_and_is_api_key_say_how_to_upgrade(self):
        for cfg in ({"id": 1, "is_token": True}, {"id": 1, "auth": ["jwt"], "is_api_key": True}):
            with self.subTest(cfg=cfg), self.assertRaisesRegex(Exception, "replaced by auth in Atom 17"):
                func_config_api_check(app=self.app({"id": 2}, http_cfg=cfg))


class WorkerConfigCheckTests(unittest.TestCase):
    def app(self, workers, cfg):
        app = FastAPI(openapi_url=None, docs_url=None, redoc_url=None)
        app.get("/x")(lambda: None)
        app.state.config_api = {"GET /x": {"id": 1, "auth": ["jwt"] if any(key.startswith("user_check_") for key in cfg) else [], **cfg}}
        app.state.config_uvicorn_workers = workers
        app.state.config_redis_url_dict = {"api_response": "redis://localhost", "ratelimiter": "redis://localhost", "user_state": "redis://localhost"}
        return app

    def test_inmemory_is_rejected_only_with_several_workers(self):
        for cfg, label in (({"rate_limit": {"mode": "inmemory", "limit": 5, "window_sec": 60}}, "/x rate_limit"),
                           ({"cache": {"mode": "inmemory", "ttl_sec": 10}}, "/x cache"),
                           ({"user_check_role": {"mode": "inmemory", "roles": [1]}}, "/x user_check_role"),
                           ({"user_check_deleted": {"mode": "inmemory"}}, "/x user_check_deleted")):
            with self.subTest(label=label):
                func_config_api_check(app=self.app(1, cfg))
                with self.assertRaisesRegex(Exception, f"config_uvicorn_workers=4 .*{label}"):
                    func_config_api_check(app=self.app(4, cfg))

    def test_cache_and_rate_limit_take_only_their_dict(self):
        for cfg, message in (({"cache": ["inmemory", 10]}, "invalid cache format"), ({"cache": {"mode": "inmemory", "ttl_sec": 10, "is_user_cache": True}}, "cache: unknown key is_user_cache"),
                             ({"rate_limit": ["inmemory", 5, 60]}, "invalid rate_limit format"), ({"rate_limit": {"mode": "inmemory", "limit": 5, "window": 60}}, "rate_limit: unknown key window"),
                             ({"api_cache_sec": {"mode": "inmemory", "ttl_sec": 10}}, "api_cache_sec"), ({"api_ratelimiting_times_sec": {"mode": "inmemory", "limit": 5, "window_sec": 60}}, "api_ratelimiting_times_sec")):
            with self.subTest(cfg=cfg), self.assertRaisesRegex(Exception, message): func_config_api_check(app=self.app(1, cfg))

    def test_redis_modes_need_their_role_in_the_redis_dict(self):
        for cfg, role in (({"cache": {"mode": "redis", "ttl_sec": 10}}, "api_response"), ({"rate_limit": {"mode": "redis", "limit": 5, "window_sec": 60}}, "ratelimiter"), ({"user_check_role": {"mode": "redis", "roles": [1]}}, "user_state")):
            with self.subTest(role=role):
                app = self.app(1, cfg)
                app.state.config_redis_url_dict = {"sessions": "redis://localhost"}    # a project's own Redis does not satisfy a role
                with self.assertRaisesRegex(Exception, f"config_redis_url_{role} is missing"):
                    func_config_api_check(app=app)
                app.state.config_redis_url_dict = {role: "http://not-redis"}
                with self.assertRaisesRegex(Exception, f"config_redis_url_{role} must be a valid Redis URL"):
                    func_config_api_check(app=app)
                app.state.config_redis_url_dict = {role: "redis://localhost"}
                func_config_api_check(app=app)

    def test_shared_modes_pass_with_several_workers(self):
        func_config_api_check(app=self.app(4, {"rate_limit": {"mode": "redis", "limit": 5, "window_sec": 60}, "cache": {"mode": "redis", "ttl_sec": 10}, "user_check_role": {"mode": "realtime", "roles": [1]}, "user_check_deleted": {"mode": "token"}}))

    def test_production_rejects_short_token_secret(self):
        limits = dict.fromkeys(("config_query_runner_rows_max", "config_export_rows_max", "config_sql_read_rows_default", "config_sql_read_rows_max", "config_sql_read_relation_rows_max", "config_postgres_buffer_flush_auto_sec", "config_uvicorn_workers", "config_request_body_max_kb", "config_request_form_max_kb", "config_api_cache_inmemory_max_kb"), 100)
        check = lambda **values: func_config_runtime_check(app_state=SimpleNamespace(**limits, config_buffer_rows_max=1000, **values))
        for secret in ("short", 123456, "x" * 31):
            with self.subTest(secret=secret), self.assertRaisesRegex(Exception, "at least 32 bytes"):
                check(config_is_prod=True, config_token_secret_key=secret)
        check(config_is_prod=True, config_token_secret_key="x" * 32)
        check(config_is_prod=True, config_token_secret_key=None)
        check(config_is_prod=False, config_token_secret_key="short")

    def test_keep_alive_must_be_a_positive_integer(self):
        limits = dict.fromkeys(("config_query_runner_rows_max", "config_export_rows_max", "config_sql_read_rows_default", "config_sql_read_rows_max", "config_sql_read_relation_rows_max", "config_postgres_buffer_flush_auto_sec", "config_uvicorn_workers", "config_request_body_max_kb", "config_request_form_max_kb", "config_api_cache_inmemory_max_kb"), 100)
        check = lambda value: func_config_runtime_check(app_state=SimpleNamespace(**limits, config_buffer_rows_max=1000, config_uvicorn_timeout_keep_alive_sec=value))
        for value in (0, True, "75", 1.5):
            with self.subTest(value=value), self.assertRaisesRegex(Exception, "config_uvicorn_timeout_keep_alive_sec"): check(value)
        check(75)

    def test_request_size_limits_must_be_positive_integers(self):
        limits = dict.fromkeys(("config_query_runner_rows_max", "config_export_rows_max", "config_sql_read_rows_default", "config_sql_read_rows_max", "config_sql_read_relation_rows_max", "config_postgres_buffer_flush_auto_sec", "config_uvicorn_workers", "config_request_body_max_kb", "config_request_form_max_kb", "config_api_cache_inmemory_max_kb"), 100)
        for key in ("config_request_body_max_kb", "config_request_form_max_kb"):
            for value in (0, True, None):
                with self.subTest(key=key, value=value), self.assertRaisesRegex(Exception, key):
                    func_config_runtime_check(app_state=SimpleNamespace(**{**limits, key: value}, config_buffer_rows_max=1000))

    def test_workers_must_be_a_positive_integer(self):
        limits = dict.fromkeys(("config_query_runner_rows_max", "config_export_rows_max", "config_sql_read_rows_default", "config_sql_read_rows_max", "config_sql_read_relation_rows_max", "config_postgres_buffer_flush_auto_sec", "config_request_body_max_kb", "config_request_form_max_kb", "config_api_cache_inmemory_max_kb"), 100)
        for value in (0, True, None):
            with self.subTest(value=value), self.assertRaisesRegex(Exception, "config_uvicorn_workers"):
                func_config_runtime_check(app_state=SimpleNamespace(**limits, config_uvicorn_workers=value, config_buffer_rows_max=1000))



class StartupCheckTableIdTests(unittest.TestCase):
    def test_func_check_takes_tables_without_id_and_refuses_a_non_integer_id(self):
        import io
        from contextlib import redirect_stdout
        with redirect_stdout(io.StringIO()):
            import main
        state = main.app.state
        original = state.config_postgres_schema_master
        try:
            main.app.state.func_config_check(app=main.app)    # Atom's own tables pass
            for columns in ([{"name": "title", "datatype": "text"}], [{"name": "title", "datatype": "text"}, {"name": "id", "datatype": "bigint", "is_primary_key": True}],
                            [{"name": "time", "datatype": "timestamptz", "is_primary_key": True}, {"name": "device", "datatype": "text", "is_primary_key": True}, {"name": "value", "datatype": "float8"}]):
                with self.subTest(columns=columns):
                    state.config_postgres_schema_master = {**original, "table": {**original["table"], "note": {"column": columns}}}
                    main.app.state.func_config_check(app=main.app)
            state.config_postgres_schema_master = {**original, "table": {**original["table"], "note": {"column": [{"name": "id", "datatype": "text", "is_primary_key": True}]}}}
            with self.assertRaisesRegex(Exception, r"config_postgres_schema_master: note.id must be an integer column"): main.app.state.func_config_check(app=main.app)
        finally:
            state.config_postgres_schema_master = original


class LogDatabaseTests(unittest.TestCase):
    def test_config_postgres_db_log_api_moves_log_api_and_its_control_entries(self):
        from function import func_postgres_schema_dict
        log_table = {"column": [{"name": "id", "datatype": "bigint"}]}
        master = {"table": {"users": {}, "log_api": log_table}, "control": {"table": {"retention_day": {"otp": 1, "log_api": 7}}, "row": {"update_disabled": ["log_api"]}, "tier": {"my": {"read": ["test", "log_api"]}, "admin": {"read": ["*"]}}}}
        same = func_postgres_schema_dict(values={"config_postgres_schema_master": master})    # default "master": nothing moves
        self.assertIn("log_api", same["master"]["table"])
        schemas = func_postgres_schema_dict(values={"config_postgres_schema_master": master, "config_postgres_db_log_api": "xyz", "config_postgres_schema_xyz": {"table": {"report": {}}}})
        self.assertEqual(list(schemas), ["master", "xyz"])
        self.assertNotIn("log_api", schemas["master"]["table"])
        self.assertEqual(schemas["master"]["control"], {"table": {"retention_day": {"otp": 1}}, "row": {"update_disabled": []}, "tier": {"my": {"read": ["test"]}, "admin": {"read": ["*"]}}})
        self.assertEqual(schemas["xyz"]["table"], {"report": {}, "log_api": log_table})
        self.assertEqual(schemas["xyz"]["control"], {"table": {"retention_day": {"log_api": 7}}, "row": {"update_disabled": ["log_api"]}, "tier": {"my": {"read": ["log_api"]}, "admin": {"read": ["log_api"]}}})

    def test_a_log_database_without_its_url_stops_startup(self):
        with self.assertRaisesRegex(Exception, "config_postgres_db_log_api is xyz: no database named xyz"):
            from function import func_config_postgres_schema_check
            func_config_postgres_schema_check(app_state=SimpleNamespace(config_postgres_schema_master=config.config_postgres_schema_master, config_postgres_url_dict={"master": "postgresql://x"}, config_postgres_db_log_api="xyz"))
