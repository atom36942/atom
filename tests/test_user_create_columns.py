"""User create takes other users columns in one insert; every Atom users column is either allowed there or refused by a block list, so a new sign-up or login column can never be set at creation by accident."""
import asyncio
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock

import config
from function import func_postgres_table_rule_dict
from function.object import AUDIT_COLUMNS

WRITE_BLOCKED = func_postgres_table_rule_dict(schemas={"master": config.config_postgres_schema_master})["master"]["users"]["write_blocked"]
ACCESS = {"my_update_blocked": WRITE_BLOCKED["my"], "update_alone": config.config_users_update_alone_column}
READ_ONLY = set(AUDIT_COLUMNS) | set(WRITE_BLOCKED["admin"])
REFUSED_ALWAYS = {"id", "role", "username", "password", "deactivated_at"}    # role, username and password are the create params; the rest never at creation
ALLOWED = {"name", "country", "state", "city", "email_secondary", "mobile_secondary", "address", "job_title", "about", "gender", "date_of_birth", "dashboard", "postal_code", "language", "timezone", "currency", "avatar_url", "website",
           "x_url", "linkedin_url", "facebook_url", "instagram_url", "github_url", "youtube_url", "behance_url"}


class UserCreateColumnsTests(unittest.TestCase):
    def test_every_users_column_is_allowed_or_blocked_on_create(self):
        columns = {column["name"] for column in config.config_postgres_schema_master["table"]["users"]["column"]}
        blocked = REFUSED_ALWAYS | set(ACCESS["my_update_blocked"]) | set(ACCESS["update_alone"]) | READ_ONLY
        self.assertEqual(sorted(columns - blocked - ALLOWED), [], "a new users column: give it \"write_blocked\": [\"my\"] (or all four groups), or add it to ALLOWED here")
        self.assertEqual(sorted(ALLOWED & blocked), [])

    def test_sign_up_and_login_columns_are_blocked(self):
        blocked = set(ACCESS["my_update_blocked"]) | set(ACCESS["update_alone"]) | READ_ONLY
        for column in ("email", "mobile", "oidc_google", "id_ext", "source", "parent_id", "verified_at", "permissions", "created_at", "last_active_at", "is_protected"):
            with self.subTest(column=column): self.assertIn(column, blocked)

    def test_the_create_route_passes_the_block_lists(self):
        from router.admin import func_api_admin_user_create
        state = SimpleNamespace(func_request_param_read=AsyncMock(return_value={"role": 2, "username": "ann", "password": "pw", "name": "Ann"}), func_user_create=AsyncMock(return_value=7), client_password_hasher=None,
                                func_postgres_column_regex_read=lambda **kwargs: {}, func_object_write_blocked=lambda *, app_state, table, group: [f"{group}_blocked"], cache_users_access={"update_alone": ["email"]})
        request = SimpleNamespace(app=SimpleNamespace(state=state), state=SimpleNamespace(client_postgres=None, cache_postgres_schema={}, user={"id": 1}))
        self.assertEqual(asyncio.run(func_api_admin_user_create(request=request))["message"], {"id": 7})
        call = state.func_user_create.call_args.kwargs
        self.assertEqual((call["columns"], call["columns_blocked"]), ({"name": "Ann"}, ["my_blocked", "email", "admin_blocked"]))
