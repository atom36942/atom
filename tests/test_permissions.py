"""Permission policy tests independent of external services."""
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock
from unittest.mock import patch

from function import func_object_table_access_check
from function import func_object_table_users_check
from function import func_middleware_api_user_check_fill
from function import func_user_update_check
from function import func_user_update
from function import func_user_delete
from function import func_object_access
from function import func_object_batch_check
from function import func_object_honeypot_check
from function import func_request_audit_fields_add
from function import func_middleware_role_check
from function import func_middleware_permission_check
from function import func_middleware_user_status_check


class PermissionTests(unittest.IsolatedAsyncioTestCase):
    def test_a_table_is_closed_unless_its_schema_lists_the_action(self):
        state = SimpleNamespace(cache_postgres_table_rule={"master": {"product": {"public": ["read"]}, "users": {}}})
        func_object_table_access_check(app_state=state, table="product", group="public", action="read")
        for kwargs in ({"table": "users", "group": "public", "action": "read"}, {"table": "product", "group": "public", "action": "read", "relation": ["user,users,id,created_by_id"]}, {"table": "product", "group": "public", "action": "create"}, {"table": "orders", "group": "my", "action": "read"}):
            with self.subTest(kwargs=kwargs), self.assertRaisesRegex(Exception, "not allowed for table"): func_object_table_access_check(app_state=state, **kwargs)
        with self.assertRaisesRegex(Exception, "not allowed for table: product"):
            func_object_table_access_check(app_state=SimpleNamespace(), table="product", group="public", action="read")    # no rules at all: closed

    def test_the_gate_refuses_a_write_blocked_or_audit_column_anywhere_in_the_batch(self):
        state = SimpleNamespace(cache_postgres_table_rule={"master": {"task": {"write_blocked": {"my": ["status"], "public": [], "private": [], "admin": []}}}})
        with patch("function.object.func_object_table_access_check"):    # the table's access list is checked elsewhere: here only its columns
            for row, message in (({"status": 1}, "status: not writable by my"), ({"created_by_id": 9}, "created_by_id: not writable by my .set by Atom")):
                with self.subTest(row=row), self.assertRaisesRegex(Exception, message): func_object_access(app_state=state, table="task", group="my", action="create", obj_list=[{"title": "ok"}, row])
            func_object_access(app_state=state, table="task", group="admin", action="update", obj_list=[{"status": 1}])

    def test_every_generic_object_api_checks_the_table_access(self):
        import inspect
        import router.admin
        import router.my
        import router.private
        import router.public
        routes = {"/admin/object-create": "admin create", "/admin/object-read": "admin read", "/admin/object-read-export": "admin read", "/admin/table-column-groupby": "admin read", "/admin/table-column-distinct": "admin read", "/admin/object-update": "admin update", "/admin/object-delete": "admin delete", "/admin/postgres-import": "admin",
                  "/my/object-create": "my create", "/my/object-read": "my read", "/my/object-read-export": "my read", "/my/object-update": "my update", "/my/object-delete": "my delete", "/my/object-delete-all": "my delete_all",
                  "/private/object-read": "private read", "/private/object-read-export": "private read", "/private/table-column-groupby": "private read", "/private/table-column-distinct": "private read",
                  "/public/object-create": "public create", "/public/object-read": "public read", "/public/object-read-export": "public read", "/public/table-column-groupby": "public read", "/public/table-column-distinct": "public read"}
        import function.route
        found = {route.path: inspect.getsource(route.endpoint) for module in (router.admin, router.my, router.private, router.public) for route in module.router.routes if route.path in routes}
        self.assertEqual(set(found), set(routes))
        for path, access in routes.items():
            group, _, action = access.partition(" ")
            with self.subTest(path=path):    # every Atom table route goes through the one gate, with its own prefix as the group: in the route, or in the shared func_route_* body it calls with group=
                helper = next((name for name in dir(function.route) if name.startswith("func_route_") and f"app_state.{name}(" in found[path]), None)
                if helper and "func_object_access(" in inspect.getsource(getattr(function.route, helper)):
                    self.assertIn(f'group="{group}"', found[path])
                    self.assertIn("group=group" + (f', action="{action}"' if action else ""), inspect.getsource(getattr(function.route, helper)))
                    continue
                self.assertIn("func_object_access(", found[path])
                self.assertIn(f'group="{group}"' + (f', action="{action}"' if action else ""), found[path])

    def test_global_user_checks_fill_every_route_with_a_credential_unless_it_sets_its_own(self):
        config_api = {"/public": {"id": 1, "auth": []}, "/my/x": {"id": 2, "auth": ["jwt"]}, "/admin/x": {"id": 3, "auth": ["jwt"], "user_check_role": {"mode": "token", "roles": [1]}},
                      "/my/own": {"id": 4, "auth": ["jwt"], "user_check_deleted": {"mode": "realtime"}}, "/my/off": {"id": 5, "auth": ["jwt"], "user_check_deactivated": None}}
        filled = func_middleware_api_user_check_fill(config_api=config_api, config_api_global_user_check_deleted="token", config_api_global_user_check_deactivated="token")
        self.assertEqual(filled["/public"], {"id": 1, "auth": []})
        for path in ("/my/x", "/admin/x"):
            self.assertEqual((filled[path]["user_check_deleted"], filled[path]["user_check_deactivated"]), ({"mode": "token"}, {"mode": "token"}), path)
        self.assertEqual(filled["/my/own"]["user_check_deleted"], {"mode": "realtime"})
        self.assertIsNone(filled["/my/off"]["user_check_deactivated"])
        self.assertNotIn("user_check_deleted", config_api["/my/x"], "config_api itself is not changed")
        off = func_middleware_api_user_check_fill(config_api=config_api, config_api_global_user_check_deleted=None, config_api_global_user_check_deactivated=None)
        self.assertNotIn("user_check_deleted", off["/my/x"])

    def test_global_user_check_defaults_are_token(self):
        import config
        self.assertEqual((config.config_api_global_user_check_deleted, config.config_api_global_user_check_deactivated), ("token", "token"))
        from function import func_postgres_users_access
        self.assertTrue({"deleted_at", "deactivated_at"} <= set(func_postgres_users_access(config_users_token_column=config.config_users_token_column)["token"]))

    def test_atom_tables_nobody_edits_are_locked(self):
        import config
        control = config.config_postgres_schema_master["control"]
        self.assertEqual(sorted(control["row"]["update_disabled"]), ["api_key", "log_api", "log_users_password"])
        self.assertEqual(sorted(control["row"]["delete_disabled"]), ["config", "log_users_delete", "log_users_password", "users"])

    def test_generic_object_apis_refuse_the_users_table(self):
        func_object_table_users_check(table="orders")
        with self.assertRaisesRegex(Exception, "write disabled for table: users"):
            func_object_table_users_check(table="users")

    async def update_check(self, obj, **changes):
        args = dict(client_postgres=object(), obj=obj, is_admin=False, is_otp_required=True,
                    update_alone_column=["username", "password", "email", "mobile"], write_blocked_all=["created_by_id", "deleted_at"], write_blocked_my=["role", "deactivated_at"],
                    config_otp_expire_sec=300, config_otp_static=None, config_otp_attempt_max=5)
        return await func_user_update_check(**(args | changes))

    async def test_user_update_rules(self):
        self.assertEqual(await self.update_check({"name": "Ravi", "city": "Pune"}), {"name": "Ravi", "city": "Pune"})
        self.assertEqual(await self.update_check({"password": "new-secret"}), {"password": "new-secret"})
        for obj, message, changes in [({}, "update field required", {}),
                                      ({"otp": 1}, "update field required", {}),
                                      ({"created_by_id": 2}, "created_by_id cannot be updated", {}),
                                      ({"deleted_at": "2026-01-01"}, "deleted_at cannot be updated", {"is_admin": True}),
                                      ({"role": 1}, "role can be updated only by an admin", {}),
                                      ({"password": "x", "name": "y"}, "password must be updated alone", {}),
                                      ({"password": "x", "name": "y"}, "password must be updated alone", {"is_admin": True}),
                                      ({"email": "a@x.test"}, "email update needs otp", {}),
                                      ({"mobile": "+911"}, "mobile update needs otp", {}),
                                      ({"email": None}, "email cannot be removed", {}),
                                      ({"mobile": None, "otp": 123456}, "mobile cannot be removed", {}),
                                      ({"id": 1, "role": 2}, "root user role cannot be updated", {"is_admin": True})]:
            with self.subTest(obj=obj, changes=changes), self.assertRaisesRegex(Exception, message):
                await self.update_check(obj, **changes)
        # an admin may update admin-only columns, and email without otp when config_is_otp_require_users_update is off
        self.assertEqual(await self.update_check({"id": 7, "role": 3}, is_admin=True), {"role": 3})
        self.assertEqual(await self.update_check({"id": 7, "email": " Ravi@X.test "}, is_admin=True, is_otp_required=False), {"email": "ravi@x.test"})

    async def test_admin_grants_only_labelled_route_ids_and_root_may_hold_them(self):
        labels = {205: "Task delete", 206: "Task export"}
        self.assertEqual(await self.update_check({"id": 1, "permissions": [206, 205, 205]}, is_admin=True, config_permission_label=labels), {"permissions": [205, 206]})
        self.assertEqual(await self.update_check({"id": 7, "permissions": None}, is_admin=True, config_permission_label=labels), {"permissions": None})
        for value, message in [([207], "not ids of routes with user_check_permission"), (["205"], "list of route ids"), ([True], "list of route ids"), ("205", "list of route ids")]:
            with self.subTest(value=value), self.assertRaisesRegex(Exception, message):
                await self.update_check({"id": 7, "permissions": value}, is_admin=True, config_permission_label=labels)
        with self.assertRaisesRegex(Exception, "permissions can be updated only by an admin"):
            await self.update_check({"permissions": [205]}, write_blocked_my=["permissions"], config_permission_label=labels)

    async def test_permission_check_needs_the_route_id_in_the_token_permissions(self):
        check = {"mode": "token"}
        await func_middleware_permission_check(user_dict={"id": 7, "role": 2, "permissions": [205]}, user_check_permission=check, api_id=205)
        await func_middleware_permission_check(user_dict={"id": 7}, user_check_permission=None, api_id=205)    # route without the key
        for user, status in [({"id": 1, "role": 1, "permissions": None}, 403),    # admins are not exempt
                             ({"id": 7, "role": 2, "permissions": [206]}, 403),
                             ({"id": 7, "role": 2, "permissions": []}, 403),
                             ({"id": 7, "role": 2}, 500),    # permissions not encoded in the token
                             ({}, 401)]:
            with self.subTest(user=user), self.assertRaises(Exception) as caught:
                await func_middleware_permission_check(user_dict=user, user_check_permission=check, api_id=205)
            self.assertEqual(caught.exception.status_code, status)

    def test_api_key_route_gets_the_global_checks_too(self):
        filled = func_middleware_api_user_check_fill(config_api={"/x": {"id": 205, "auth": ["api_key"]}}, config_api_global_user_check_deleted="token", config_api_global_user_check_deactivated="token")
        self.assertEqual(filled["/x"]["user_check_deleted"], {"mode": "token"})

    async def test_email_update_verifies_the_otp_sent_to_the_new_email(self):
        from unittest.mock import patch
        with patch("function.user.func_otp_verify", AsyncMock()) as verify:
            self.assertEqual(await self.update_check({"email": "New@X.test", "otp": 123456}), {"email": "new@x.test"})
            self.assertEqual((verify.await_args.kwargs["otp"], verify.await_args.kwargs["email"]), (123456, "new@x.test"))
            verify.side_effect = ValueError("invalid otp")
            with self.assertRaisesRegex(ValueError, "invalid otp"):
                await self.update_check({"email": "new@x.test", "otp": 1})

    async def test_user_delete_needs_the_setting_and_never_deletes_root(self):
        pool = SimpleNamespace(execute=AsyncMock(return_value="DELETE 1"))
        self.assertEqual(await func_user_delete(client_postgres=pool, user_id=7, config_is_user_delete=True), "user deleted")
        for user_id, enabled, message in [(7, False, "users hard delete disabled"), (1, True, "root user cannot be deleted")]:
            with self.subTest(user_id=user_id), self.assertRaisesRegex(Exception, message):
                await func_user_delete(client_postgres=pool, user_id=user_id, config_is_user_delete=enabled)
        pool.execute.return_value = "DELETE 0"
        with self.assertRaisesRegex(Exception, "user not found"):
            await func_user_delete(client_postgres=pool, user_id=8, config_is_user_delete=True)

    async def test_admin_user_update_batches_by_columns_in_one_transaction(self):
        class Context:
            def __init__(self, value=None): self.value = value
            async def __aenter__(self): return self.value
            async def __aexit__(self, *exc): return False
        connection = SimpleNamespace(transaction=Context)
        pool = SimpleNamespace(acquire=lambda: Context(connection))
        args = dict(client_postgres=pool, client_password_hasher=None, cache_postgres_schema={}, column_regex={}, updated_by_id=1, is_otp_required=False,
                    update_alone_column=["password"], write_blocked_all=["created_by_id"], write_blocked_my=["role"], config_otp_expire_sec=300)
        update = AsyncMock(side_effect=lambda **kwargs: [obj["id"] for obj in kwargs["obj_list"]])
        with patch("function.user.func_postgres_update", new=update):
            self.assertEqual(await func_user_update(obj_list=[{"id": 7, "name": "a"}, {"id": "8", "role": 3}, {"id": 9, "name": "c"}], **args), [7, 8, 9])
            self.assertEqual([[obj["id"] for obj in call.kwargs["obj_list"]] for call in update.await_args_list], [[7, 9], [8]])    # one UPDATE per set of columns
            self.assertTrue(all(call.kwargs["client_postgres_conn"] is connection and call.kwargs["obj_list"][0]["updated_by_id"] == 1 for call in update.await_args_list))
            update.reset_mock()
            for obj_list, message in [([], "object list required"), ([{"name": "a"}], "missing required field"), ([{"id": "x", "name": "a"}], "must be integers"),
                                      ([{"id": 7, "name": "a"}, {"id": 7, "city": "b"}], r"id repeated: \[7\]"), ([{"id": 9, "name": "a"}, {"id": 7, "name": "b"}, {"id": 9, "name": "c"}, {"id": 8, "name": "d"}, {"id": 7, "name": "e"}], r"id repeated: \[7, 9\]"), ([{"id": 7, "name": "a"}, {"id": 1, "role": 2}], "root user role cannot be updated")]:
                with self.subTest(obj_list=obj_list), self.assertRaisesRegex(Exception, message):
                    await func_user_update(obj_list=obj_list, **args)
            update.assert_not_awaited()    # rules are checked before anything is written
            update.side_effect = lambda **kwargs: [7]
            with self.assertRaisesRegex(Exception, r"user not found: \[9\]"):
                await func_user_update(obj_list=[{"id": 7, "name": "a"}, {"id": 9, "name": "c"}], **args)

    async def test_role_policy_allows_authorized_and_rejects_other_roles(self):
        args = dict(user_check_role={"mode": "token", "roles": [5]}, client_postgres=None,
                    client_redis=None, cache_users_role={}, config_redis_cache_ttl_sec=60)
        await func_middleware_role_check(user_dict={"id": 7, "role": 5}, **args)
        for user, message in [({}, "authorization missing"), ({"id": 7}, "role missing"), ({"id": 7, "role": 9}, "access denied")]:
            with self.subTest(user=user), self.assertRaisesRegex(Exception, message):
                await func_middleware_role_check(user_dict=user, **args)

    async def test_deactivated_and_deleted_users_are_rejected(self):
        for field in ("deactivated_at", "deleted_at"):
            args = {"user_check": {"mode": "token"}, "column": field, "cache_users": {}, "client_postgres": None,
                    "client_redis": None, "config_redis_cache_ttl_sec": 60}
            func = func_middleware_user_status_check
            await func(user_dict={"id": 7, field: None}, **args)
            for user in ({"id": 7, field: "2026-01-01"}, {"id": 7}):
                with self.subTest(field=field, user=user), self.assertRaisesRegex(Exception, "missing deactivated_at|missing deleted_at|account deleted|account deactivated"):
                    await func(user_dict=user, **args)

    def test_audit_owner_cannot_be_spoofed_and_input_is_not_mutated(self):
        request = SimpleNamespace(state=SimpleNamespace(user={"id": 7}))
        objects = [{"name": "item", "created_by_id": 999}]
        result = func_request_audit_fields_add(request=request, obj_list=objects)
        self.assertEqual(result[0]["created_by_id"], 7)
        self.assertEqual(objects[0]["created_by_id"], 999)

    def test_honeypot_refuses_a_filled_field_and_drops_an_empty_one(self):
        state = SimpleNamespace(config_public_create_honeypot="website")
        self.assertEqual(func_object_honeypot_check(app_state=state, obj_list=[{"title": "a", "website": ""}, {"title": "b"}]), [{"title": "a"}, {"title": "b"}])
        with self.assertRaisesRegex(Exception, "refused"):
            func_object_honeypot_check(app_state=state, obj_list=[{"title": "a"}, {"title": "spam", "website": "http://x"}])
        self.assertEqual(func_object_honeypot_check(app_state=SimpleNamespace(config_public_create_honeypot=None), obj_list=[{"website": "x"}]), [{"website": "x"}])

    def test_batch_limit_boundary(self):
        state = SimpleNamespace(config_batch_items_max=2)
        func_object_batch_check(app_state=state, items=[{}, {}])
        with self.assertRaisesRegex(Exception, "maximum 2"):
            func_object_batch_check(app_state=state, items=[{}, {}, {}])
