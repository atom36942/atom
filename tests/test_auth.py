"""Authentication contracts using real password hashing and JWT validation."""
import asyncio
import statistics
import time
import unittest
from datetime import UTC
from datetime import datetime
from datetime import timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock

from argon2 import PasswordHasher
import jwt

from function import func_user_last_active_is_due
from function import func_user_last_active_update
from function import func_background_run
from function import func_auth_config_check
from function import func_auth_login_password
from function import func_auth_password_verify
from function import func_client_password_hasher
from function import func_auth_signup_password
from function import func_auth_user_find_or_create
from function import func_otp_verify
from function import func_token_encode
from function import func_token_decode
from function import func_api_key_decode
from function import func_api_key_hash
from function import func_middleware_auth_check
from function import func_api_error
from tests.support import database
from router.auth import router


class AuthTests(unittest.IsolatedAsyncioTestCase):
    async def test_last_active_update_writes_to_the_given_pool(self):
        pool = SimpleNamespace(execute=AsyncMock())
        await func_user_last_active_update(client_postgres=pool, user_id=7)
        pool.execute.assert_awaited_once_with("UPDATE users SET last_active_at=NOW() WHERE id=$1 AND (last_active_at IS NULL OR last_active_at < NOW() - make_interval(secs => $2))", 7, 300)
        with self.assertRaisesRegex(Exception, "postgres client not initialized"):
            await func_user_last_active_update(client_postgres=None, user_id=7)

    def test_last_active_is_due_only_after_the_interval(self):
        now = datetime.now(UTC)
        self.assertTrue(func_user_last_active_is_due(last_active_at=None), "never recorded")
        self.assertFalse(func_user_last_active_is_due(last_active_at=now - timedelta(minutes=4)))
        self.assertTrue(func_user_last_active_is_due(last_active_at=now - timedelta(minutes=6)))
        self.assertFalse(func_user_last_active_is_due(last_active_at=(now - timedelta(minutes=1)).replace(tzinfo=None)), "a naive value is read as UTC")

    async def test_background_run_is_tracked_and_counts_failures(self):
        app_state = SimpleNamespace(runtime_background_tasks=set(), runtime_error_count={"background_task": 0})
        done = asyncio.Event()
        async def work(): done.set()
        async def fail(): raise RuntimeError("db down")
        func_background_run(app_state=app_state, coroutine=work())
        func_background_run(app_state=app_state, coroutine=fail())
        self.assertEqual(len(app_state.runtime_background_tasks), 2)
        await asyncio.wait_for(done.wait(), 1)
        for _ in range(5): await asyncio.sleep(0)
        self.assertEqual((app_state.runtime_background_tasks, app_state.runtime_error_count["background_task"]), (set(), 1))

    def test_password_hash_profiles_set_the_cost_and_old_hashes_still_verify(self):
        owasp, strong = func_client_password_hasher(), func_client_password_hasher(profile="strong")
        self.assertEqual((owasp.memory_cost, owasp.time_cost, owasp.parallelism), (19456, 2, 1))
        self.assertEqual((strong.memory_cost, strong.time_cost, strong.parallelism), (65536, 3, 4))
        old_hash = strong.hash("secret")    # made under the earlier default
        self.assertTrue(func_auth_password_verify(client_password_hasher=owasp, password_hash=old_hash, password="secret"))
        self.assertFalse(func_auth_password_verify(client_password_hasher=owasp, password_hash=old_hash, password="wrong"))
        self.assertTrue(owasp.check_needs_rehash(old_hash))    # root's hash is rewritten once at startup
        self.assertIn("m=19456,t=2,p=1", owasp.hash("secret"))
        with self.assertRaisesRegex(ValueError, "config_password_hash_profile must be one of owasp, strong"): func_client_password_hasher(profile="weak")

    def setUp(self):
        self.pool, self.conn = database()
        self.hasher = PasswordHasher(time_cost=1, memory_cost=1024, parallelism=1)
        self.user = {"id": 7, "role": 5, "username": "alice", "password": self.hasher.hash("correct")}
        self.conn.fetch.return_value = [self.user]
        self.secret = "atom-test-secret-that-is-at-least-32-bytes-long"

    async def login(self, **changes):
        args = dict(client_postgres=self.pool, client_password_hasher=self.hasher,
                    field="username", value="alice", password="correct", role=5)
        return await func_auth_login_password(**(args | changes))

    async def tokens(self, **changes):
        args = dict(user=self.user, config_token_secret_key=self.secret,
                    config_access_token_expire_sec=60, config_refresh_token_expire_sec=120,
                    token_column=["id", "role"])
        return func_token_encode(**(args | changes))

    async def decode(self, token, **changes):
        return func_token_decode(**(dict(headers={"Authorization": "Bearer " + token},
                                              config_token_secret_key=self.secret) | changes))

    async def test_token_cache_reuses_verified_tokens_until_exp(self):
        from collections import OrderedDict
        cache, token = OrderedDict(), (await self.tokens())["access_token"]
        first = await self.decode(token, cache_token=cache, config_token_cache_max=10)
        self.assertEqual(list(cache), [token])
        first["permissions"] = "changed"
        second = await self.decode(token, cache_token=cache, config_token_cache_max=10)
        self.assertNotEqual(second.get("permissions"), "changed")
        self.assertEqual(second["id"], self.user["id"])
        cache[token] = (cache[token][0], time.time() - 1)
        with self.assertRaises(jwt.ExpiredSignatureError):
            await self.decode(self.expired_copy(token), cache_token=cache, config_token_cache_max=10)

    def expired_copy(self, token):
        payload = jwt.decode(token, self.secret, algorithms="HS256")
        return jwt.encode({**payload, "exp": int(time.time()) - 5}, self.secret, algorithm="HS256")

    async def test_token_cache_never_trusts_an_edited_or_expired_entry(self):
        from collections import OrderedDict
        cache, token = OrderedDict(), (await self.tokens())["access_token"]
        await self.decode(token, cache_token=cache, config_token_cache_max=10)
        with self.assertRaises(jwt.InvalidSignatureError):
            await self.decode(token[:-2] + ("AA" if not token.endswith("AA") else "BB"), cache_token=cache, config_token_cache_max=10)
        cache[token] = (cache[token][0], time.time() - 1)
        await self.decode(token, cache_token=cache, config_token_cache_max=10)
        self.assertGreater(cache[token][1], time.time())

    async def test_token_cache_cap_and_off_switch(self):
        from collections import OrderedDict
        cache = OrderedDict()
        tokens = [(await self.tokens(user={**self.user, "id": i}))["access_token"] for i in range(1, 5)]
        for token in tokens: await self.decode(token, cache_token=cache, config_token_cache_max=3)
        self.assertEqual(list(cache), tokens[1:])
        await self.decode(tokens[1], cache_token=cache, config_token_cache_max=3)    # a hit: now the most recently used
        await self.decode(tokens[0], cache_token=cache, config_token_cache_max=3)
        self.assertEqual(list(cache), [tokens[3], tokens[1], tokens[0]], "the least recently used (tokens[2]) is dropped, not the oldest added")
        off = OrderedDict()
        await self.decode(tokens[0], cache_token=off, config_token_cache_max=0)
        self.assertEqual(len(off), 0)

    async def test_password_login_verifies_real_hash(self):
        self.assertEqual(await self.login(), self.user)
        self.assertEqual(self.conn.fetch.await_args.args[1:], (5, "alice"))
        with self.assertRaisesRegex(Exception, "invalid credentials"):
            await self.login(password="wrong")

    async def test_unknown_user_and_missing_hash_fail_like_a_wrong_password(self):
        for rows in ([], [{**self.user, "password": None}]):
            with self.subTest(rows=len(rows)):
                self.conn.fetch.return_value = rows
                with self.assertRaisesRegex(Exception, "^invalid credentials$"):
                    await self.login()

    async def test_unknown_user_costs_one_argon2_verify_like_a_known_one(self):
        from unittest.mock import patch
        for rows in ([], [{**self.user, "password": None}], [self.user]):
            with self.subTest(rows=rows and rows[0]["password"] is not None), patch.object(PasswordHasher, "verify", autospec=True, side_effect=PasswordHasher.verify) as verify:
                self.conn.fetch.return_value = rows
                with self.assertRaisesRegex(Exception, "^invalid credentials$"): await self.login(password="wrong")
                self.assertEqual(verify.call_count, 1)

    async def test_tokens_carry_iat_and_a_refresh_from_before_a_password_change_is_refused(self):
        from datetime import UTC
        from datetime import datetime
        from function import func_auth_token_issued_check
        user = await self.decode((await self.tokens())["refresh_token"])
        self.assertLessEqual(abs(user["_issued_at"] - time.time()), 2)
        func_auth_token_issued_check(user={"password_changed_at": None}, issued_at=user["_issued_at"])    # never changed
        func_auth_token_issued_check(user={"password_changed_at": datetime.fromtimestamp(user["_issued_at"], UTC)}, issued_at=user["_issued_at"])    # changed in the same second, then logged in
        func_auth_token_issued_check(user={"password_changed_at": datetime.fromtimestamp(user["_issued_at"] + 5, UTC)}, issued_at=user["_issued_at"])    # the database clock 5 s ahead of the app's
        for issued_at in (user["_issued_at"] - 6, None):    # before the change by more than the clock tolerance, or a token without iat
            with self.subTest(issued_at=issued_at), self.assertRaisesRegex(Exception, "password changed since this token was issued") as caught:
                func_auth_token_issued_check(user={"password_changed_at": datetime.fromtimestamp(user["_issued_at"], UTC)}, issued_at=issued_at)
            self.assertEqual(caught.exception.status_code, 401)

    async def test_role_is_mandatory_only_after_the_right_password(self):
        other = {**self.user, "id": 8, "role": 6, "password": self.hasher.hash("other")}
        self.conn.fetch.return_value = [other, self.user]    # the same username in two roles, no role sent
        with self.assertRaisesRegex(Exception, "^invalid credentials$"): await self.login(role=None, password="wrong")
        for password in ("correct", "other"):
            with self.subTest(password=password), self.assertRaisesRegex(Exception, "^role is mandatory$"): await self.login(role=None, password=password)

    async def test_login_rejects_missing_ambiguous_and_invalid_identifiers(self):
        for rows, changes, message in [([self.user, self.user], {"role": None}, "role is mandatory"),
                                     ([self.user], {"field": "username; DROP TABLE users"}, "invalid auth field")]:
            with self.subTest(message=message):
                self.conn.fetch.reset_mock()
                self.conn.fetch.return_value = rows
                with self.assertRaisesRegex(Exception, message):
                    await self.login(**changes)
                if "field" in changes:
                    self.conn.fetch.assert_not_awaited()

    async def test_signup_hashes_password_before_insert(self):
        result = await func_auth_signup_password(
            client_postgres=self.pool, client_password_hasher=self.hasher,
            role=5, username="alice", password="new-password", config_signup_allowed_roles=[5])
        self.assertEqual(result["id"], 7)
        sql, role, username, hashed, source = self.conn.fetch.await_args.args
        self.assertTrue(self.hasher.verify(hashed, "new-password"))
        self.assertNotIn("new-password", sql)
        self.assertEqual((role, username, source), (5, "alice", None))

    async def test_signup_denials_never_insert(self):
        for role, allowed in [(5, []), (1, [1, 5]), (9, [5])]:
            with self.subTest(role=role, allowed=allowed):
                with self.assertRaisesRegex(Exception, "signup"):
                    await func_auth_signup_password(
                        client_postgres=self.pool, client_password_hasher=self.hasher,
                        role=role, username="alice", password="secret", config_signup_allowed_roles=allowed)
        self.conn.fetch.assert_not_awaited()

    async def test_existing_social_user_can_login_when_signup_disabled(self):
        args = dict(client_postgres=self.pool,
                    field="email", value="a@example.test", role=5, config_signup_allowed_roles=[])
        self.assertEqual(await func_auth_user_find_or_create(**args), self.user)
        self.conn.fetch.return_value = []
        with self.assertRaisesRegex(Exception, "signup disabled"):
            await func_auth_user_find_or_create(**args)
        self.assertEqual(self.conn.fetch.await_count, 2)  # Both calls only looked up a user.

    async def test_deleted_or_deactivated_users_cannot_login(self):
        for column, message in (("deleted_at", "account deleted"), ("deactivated_at", "account deactivated")):
            with self.subTest(column=column):
                self.conn.fetch.return_value = [{**self.user, column: "2026-01-01"}]
                with self.assertRaisesRegex(Exception, message): await self.login()
                with self.assertRaisesRegex(Exception, "^invalid credentials$"): await self.login(password="wrong")    # a stranger learns nothing
                with self.assertRaisesRegex(Exception, message):
                    await func_auth_user_find_or_create(client_postgres=self.pool, field="mobile", value="+911", role=5, config_signup_allowed_roles=[5])

    async def test_emails_match_whatever_their_case(self):
        self.user["email"] = "alice@example.test"
        await self.login(field="email", value="Alice@Example.TEST")
        self.assertIn('lower("email")=$2', self.conn.fetch.await_args.args[0])
        self.assertEqual(self.conn.fetch.await_args.args[2], "alice@example.test")
        self.conn.fetch.reset_mock()
        self.conn.fetch.side_effect = [[], [self.user]]    # not found, then created
        await func_auth_user_find_or_create(client_postgres=self.pool, field="email", value=" Alice@Example.TEST ", role=5, config_signup_allowed_roles=[5])
        self.assertIn('lower("email")=$1', self.conn.fetch.await_args_list[0].args[0])
        self.assertEqual(self.conn.fetch.await_args_list[0].args[1], "alice@example.test")
        self.assertEqual(self.conn.fetch.await_args.args[1:], (5, "alice@example.test", None))    # created with the lowercase email

    async def test_tokens_round_trip_without_password_and_enforce_token_type(self):
        tokens = await self.tokens()
        for token_type, path in [("access", "GET /my/profile"), ("refresh", "POST /my/token-refresh")]:
            user = await self.decode(tokens[token_type + "_token"])
            self.assertEqual(user, {"id": 7, "role": 5, "_token_type": token_type, "_issued_at": user["_issued_at"]})
            func_middleware_auth_check(user_dict=user, api_route=path, auth=["jwt"])
            wrong_path = "GET /my/profile" if token_type == "refresh" else "POST /my/token-refresh"
            with self.assertRaisesRegex(Exception, "token required"):
                func_middleware_auth_check(user_dict=user, api_route=wrong_path, auth=["jwt"])

    async def test_expired_and_wrongly_signed_tokens_are_rejected(self):
        expired = await self.tokens(config_access_token_expire_sec=-60)
        with self.assertRaises(jwt.ExpiredSignatureError):
            await self.decode(expired["access_token"])
        tokens = await self.tokens()
        with self.assertRaises(jwt.InvalidSignatureError):
            await self.decode(tokens["access_token"], config_token_secret_key="a-different-test-secret-at-least-32-bytes")

    async def test_each_credential_works_only_where_auth_lists_it(self):
        key_user = {"id": 7, "role": 5, "_token_type": "api_key", "_api_key_id": 1, "_api_key_scopes": []}
        jwt_user = {"id": 7, "role": 5, "_token_type": "access"}
        for auth, user, error in ((["jwt"], jwt_user, None), (["api_key"], key_user, None), (["jwt", "api_key"], jwt_user, None), (["jwt", "api_key"], key_user, None), ([], key_user, None), ([], jwt_user, None),
                                  (["jwt"], key_user, "api_key not allowed"), (["api_key"], jwt_user, "jwt not allowed")):
            with self.subTest(auth=auth, credential=user["_token_type"]):
                if error is None: self.assertIs(func_middleware_auth_check(user_dict=user, api_route="GET /my/profile", auth=auth), user)
                else:
                    with self.assertRaisesRegex(Exception, error): func_middleware_auth_check(user_dict=user, api_route="GET /my/profile", auth=auth)
        with self.assertRaisesRegex(Exception, "api_key not allowed"):
            func_middleware_auth_check(user_dict=key_user, api_route="POST /my/token-refresh", auth=["jwt"])
        scoped = {**key_user, "_api_key_scopes": ["GET /hook/x"]}    # a scope is one config_api key: one method of a path
        func_middleware_auth_check(user_dict=scoped, api_route="GET /hook/x", auth=["jwt", "api_key"])
        for other in ("POST /hook/x", "GET /my/profile"):
            with self.subTest(route=other), self.assertRaisesRegex(Exception, "scopes do not include"): func_middleware_auth_check(user_dict=scoped, api_route=other, auth=["jwt", "api_key"])

    async def test_on_a_public_route_only_an_access_token_or_api_key_identifies_the_caller(self):
        for token_type, expected in (("access", True), ("api_key", True), ("refresh", False), ("mfa", False), (None, False)):
            user = {"id": 7, "role": 5, "_token_type": token_type}
            with self.subTest(token_type=token_type): self.assertEqual(func_middleware_auth_check(user_dict=user, api_route="POST /public/object-create", auth=[]), user if expected else {}, "a refresh or 2FA token proves no session: it never stamps created_by_id or keys the rate limit")

    async def test_bearer_api_key_is_not_read_as_a_jwt(self):
        self.assertEqual(func_token_decode(headers={"Authorization": "Bearer atk_abc"}, config_token_secret_key=self.secret), {})

    async def test_api_key_decode_ignores_other_headers_and_stores_only_a_hash(self):
        self.assertEqual(await func_api_key_decode(headers={"Authorization": "Bearer x"}, client_postgres=None, cache_token=None, config_token_cache_max=0, config_api_key_cache_sec=60, token_column=["id"]), {})
        self.assertEqual(await func_api_key_decode(headers={}, client_postgres=None, cache_token=None, config_token_cache_max=0, config_api_key_cache_sec=60, token_column=["id"]), {})
        self.assertEqual(len(func_api_key_hash(key="atk_x")), 64)
        self.assertNotIn("atk_x", func_api_key_hash(key="atk_x"))

    async def test_missing_auth_is_public_only(self):
        self.assertEqual(func_token_decode(headers={}, config_token_secret_key=self.secret), {})
        self.assertEqual(func_middleware_auth_check(user_dict={}, api_route="GET /public/example", auth=[]), {})
        for auth in (["jwt"], ["api_key"], ["jwt", "api_key"]):
            with self.subTest(auth=auth), self.assertRaisesRegex(Exception, "authorization missing"):
                func_middleware_auth_check(user_dict={}, api_route="GET /my/profile", auth=auth)

    async def test_missing_secret_stops_auth_routes_before_side_effects(self):
        for route in router.routes:
            if route.path == "/auth/login-password":
                continue
            for secret in (None, ""):
                with self.subTest(path=route.path, secret=secret):
                    state = SimpleNamespace(
                        config_token_secret_key=secret,
                        func_auth_config_check=func_auth_config_check,
                        func_request_param_read=AsyncMock(),
                        func_auth_signup_password=AsyncMock(),
                        func_auth_user_find_or_create=AsyncMock(),
                        func_auth_login_password=AsyncMock(),
                        func_otp_verify=AsyncMock(),
                        func_token_encode=AsyncMock())
                    request = SimpleNamespace(app=SimpleNamespace(state=state), state=SimpleNamespace(client_postgres=self.pool))
                    with self.assertRaisesRegex(Exception, "token secret key missing") as caught:
                        await route.endpoint(request=request)
                    self.assertEqual(caught.exception.status_code, 500)
                    for value in vars(state).values():
                        if isinstance(value, AsyncMock):
                            value.assert_not_awaited()

    async def test_missing_postgres_is_reported_before_missing_token_secret(self):
        for route in router.routes:
            if route.path == "/auth/login-password":
                continue
            for secret in (None, "", self.secret):
                with self.subTest(path=route.path, secret=secret):
                    read = AsyncMock()
                    request = SimpleNamespace(
                        app=SimpleNamespace(state=SimpleNamespace(
                            config_token_secret_key=secret, func_auth_config_check=func_auth_config_check, func_request_param_read=read)),
                        state=SimpleNamespace(client_postgres=None))
                    with self.assertRaisesRegex(Exception, "postgres client not initialized") as caught:
                        await route.endpoint(request=request)
                    self.assertEqual(caught.exception.status_code, 500)
                    read.assert_not_awaited()

    async def test_static_login_password_wrong_is_401(self):
        endpoint = next(route.endpoint for route in router.routes if route.path == "/auth/login-password")
        for password, result in (("right", "ok"), ("wrong", 401)):
            with self.subTest(password=password):
                state = SimpleNamespace(config_login_password="right", func_api_error=func_api_error, func_request_param_read=AsyncMock(return_value={"password": password}))
                request = SimpleNamespace(app=SimpleNamespace(state=state))
                if result == "ok": self.assertEqual((await endpoint(request=request))["message"], "ok")
                else:
                    with self.assertRaisesRegex(Exception, "incorrect password") as caught: await endpoint(request=request)
                    self.assertEqual(caught.exception.status_code, 401)

    async def test_missing_secret_fails_token_creation(self):
        with self.assertRaisesRegex(Exception, "token secret key missing"):
            await self.tokens(config_token_secret_key="")

    async def test_static_otp_still_needs_exactly_one_identifier(self):
        verify = lambda **kw: func_otp_verify(client_postgres=self.pool, otp=111111, config_otp_expire_sec=300, config_otp_static=111111, **kw)
        self.assertEqual(await verify(email="a@example.test", mobile=None), "done")
        for kw, message in ((dict(email=None, mobile=None), "missing both email and mobile"), (dict(email="a@example.test", mobile="+91"), "provide only one identifier")):
            with self.subTest(message=message), self.assertRaisesRegex(Exception, message): await verify(**kw)
        self.conn.fetch.assert_not_awaited()

    async def test_otp_success_normalizes_identifier_and_consumes_code(self):
        self.conn.fetch.return_value = [{"id": 8, "otp": 123456, "is_valid": True}]
        result = await func_otp_verify(client_postgres=self.pool, otp=123456,
                                      email=" A@Example.Test ", mobile=None, config_otp_expire_sec=300)
        self.assertEqual(result, "done")
        self.assertEqual(self.conn.fetch.await_args.args[1:], ("a@example.test", 300.0))
        self.conn.execute.assert_awaited_once_with("DELETE FROM otp WHERE id = $1;", 8)

    async def test_missing_wrong_and_expired_otps_are_not_consumed(self):
        for rows, message in [([], "not found"),
                              ([{"id": 8, "otp": 654321, "is_valid": True}], "invalid otp"),
                              ([{"id": 8, "otp": 123456, "is_valid": False}], "expired")]:
            with self.subTest(message=message):
                self.conn.fetch.return_value = rows
                with self.assertRaisesRegex(Exception, message):
                    await func_otp_verify(client_postgres=self.pool, otp=123456,
                                          email="a@example.test", mobile=None, config_otp_expire_sec=300)
        self.conn.execute.assert_not_awaited()

    async def test_each_guess_is_counted_against_the_attempt_cap_before_comparing(self):
        self.conn.fetch.return_value = [{"id": 8, "otp": 654321, "is_valid": True}]
        with self.assertRaisesRegex(Exception, "invalid otp"):
            await func_otp_verify(client_postgres=self.pool, otp=123456, email="a@example.test", mobile=None,
                                  config_otp_expire_sec=300, config_otp_attempt_max=3)
        sql, otp_id, cap = self.conn.fetchval.await_args.args
        self.assertIn("SET attempt = attempt + 1 WHERE id = $1 AND attempt < $2", sql)
        self.assertEqual((otp_id, cap), (8, 3))

    async def test_exhausted_code_is_rejected_with_429_even_when_correct(self):
        self.conn.fetch.return_value = [{"id": 8, "otp": 123456, "is_valid": True}]
        self.conn.fetchval.return_value = None
        with self.assertRaisesRegex(Exception, "attempts exceeded") as caught:
            await func_otp_verify(client_postgres=self.pool, otp=123456, email="a@example.test", mobile=None, config_otp_expire_sec=300)
        self.assertEqual(caught.exception.status_code, 429)
        self.conn.execute.assert_not_awaited()

    async def test_expired_code_does_not_spend_an_attempt(self):
        self.conn.fetch.return_value = [{"id": 8, "otp": 123456, "is_valid": False}]
        with self.assertRaisesRegex(Exception, "expired"):
            await func_otp_verify(client_postgres=self.pool, otp=123456, email="a@example.test", mobile=None, config_otp_expire_sec=300)
        self.conn.fetchval.assert_not_awaited()

    async def test_password_verify_does_not_block_the_event_loop(self):
        hasher = PasswordHasher()    # production cost, about 30 ms per verify
        password_hash = hasher.hash("correct")
        started = time.perf_counter()
        hasher.verify(password_hash, "correct")
        one_verify = time.perf_counter() - started
        self.conn.fetch.return_value = [self.user | {"password": password_hash}]
        gaps, done = [], asyncio.Event()
        async def ticker():
            last = time.perf_counter()
            while not done.is_set():
                await asyncio.sleep(0.001)
                now = time.perf_counter()
                gaps.append(now - last)
                last = now
        task = asyncio.create_task(ticker())
        await asyncio.gather(*(func_auth_login_password(client_postgres=self.pool, client_password_hasher=hasher, field="username", value="alice", password="correct", role=5) for _ in range(5)))
        done.set()
        await task
        self.assertLess(statistics.median(gaps), one_verify / 4)    # blocking verifies make every gap a whole verify long
