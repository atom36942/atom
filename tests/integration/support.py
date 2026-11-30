"""Throwaway PostgreSQL databases for integration tests.

Set ATOM_TEST_POSTGRES_URL to a server where the user may CREATE DATABASE and
install extensions (postgis, pg_trgm, btree_gin). Each test class gets its own
database, dropped afterwards. Atom's schema blocks TRUNCATE and user deletes, so
tests get isolation by cloning a schema-initialised template database instead of
cleaning tables. Without the variable these tests are skipped.
"""
import ast
import asyncio
import os
import secrets
import unittest
from pathlib import Path
from urllib.parse import urlsplit
from urllib.parse import urlunsplit

import asyncpg

from tests.support import service_setting

ADMIN_URL = service_setting("ATOM_TEST_POSTGRES_URL")
REPO_ROOT = Path(__file__).resolve().parents[2]
requires_postgres = unittest.skipUnless(ADMIN_URL, "set ATOM_TEST_POSTGRES_URL to run PostgreSQL integration tests")


def config_postgres_schema_master():
    """Read the schema literal from config.py without importing it (importing would load .env)."""
    tree = ast.parse((REPO_ROOT / "config.py").read_text())
    node = next(n for n in tree.body if isinstance(n, ast.Assign) and getattr(n.targets[0], "id", "") == "config_postgres_schema_master")
    return ast.literal_eval(node.value)


def database_url(name):
    parts = urlsplit(ADMIN_URL)
    return urlunsplit((parts.scheme, parts.netloc, f"/{name}", parts.query, parts.fragment))


def create_database(template=None):
    name = f"atom_test_{secrets.token_hex(4)}"
    async def run():
        conn = await asyncpg.connect(ADMIN_URL)
        try: await conn.execute(f'CREATE DATABASE "{name}"' + (f' TEMPLATE "{template}"' if template else ""))
        finally: await conn.close()
    asyncio.run(run())
    return name, database_url(name)


def drop_database(name):
    async def run():
        conn = await asyncpg.connect(ADMIN_URL)
        try: await conn.execute(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)')
        finally: await conn.close()
    asyncio.run(run())


def fetch(url, sql, *args):
    """Run one query on a fresh connection; usable from sync code and other event loops."""
    async def run():
        conn = await asyncpg.connect(url)
        try: return [dict(r) for r in await conn.fetch(sql, *args)]
        finally: await conn.close()
    return asyncio.run(run())


APP_TEST_ENV = {
    "config_token_secret_key": "atom-http-test-secret-key-at-least-32-bytes",
    "config_root_user_password": "root-test-password",
    "config_signup_allowed_roles": "[5]",
    "config_postgres_buffer_flush_auto_sec": "1",
    "config_schedule_script_postgres_cleanup": "off",    # no scheduled script starts against the test database
}


def app_start(*, env, config_extend=None):
    """Boot the real app (lifespan included) from a temp working directory with only APP_TEST_ENV + env.

    config.py loads .env from the working directory and startup resets ./tmp, so running
    from the repo root would read developer secrets and wipe tmp/. config_extend: the text of a
    project's config_extend.py, written to that directory. Returns a handle for app_stop; a failed
    start is undone (directory, environment, modules) before it raises, so later tests are unaffected.
    """
    import io
    import sys
    import tempfile
    from contextlib import redirect_stderr
    from unittest.mock import patch
    handle = {"workdir": tempfile.TemporaryDirectory(), "previous_cwd": os.getcwd()}
    os.chdir(handle["workdir"].name)
    handle["env"] = patch.dict(os.environ, {**APP_TEST_ENV, **env})
    handle["env"].start()
    for key in [k for k in os.environ if k.lower().startswith("config_") and k not in APP_TEST_ENV and k not in env]:
        del os.environ[key]
    # The app prints a traceback for every handled error; these tests trigger 4xx on purpose.
    handle["stderr"] = io.StringIO()
    handle["quiet"] = redirect_stderr(handle["stderr"])
    handle["quiet"].__enter__()
    sys.path.insert(0, str(REPO_ROOT))
    if config_extend is not None:
        with open(os.path.join(handle["workdir"].name, "config_extend.py"), "w") as file: file.write(config_extend)
        sys.path.insert(0, handle["workdir"].name)
    for module in ("main", "config", "config_extend"): sys.modules.pop(module, None)
    try:
        import main
        from fastapi.testclient import TestClient
        handle["app"], handle["client"] = main.app, TestClient(main.app)
        handle["client"].__enter__()
    except BaseException:
        handle["client"] = None
        app_stop(handle)
        raise
    return handle


def app_stop(handle):
    import sys
    try:
        if handle.get("client") is not None: handle["client"].__exit__(None, None, None)
    finally:
        handle["quiet"].__exit__(None, None, None)
        os.chdir(handle["previous_cwd"])
        handle["env"].stop()
        sys.path.remove(str(REPO_ROOT))
        if handle["workdir"].name in sys.path: sys.path.remove(handle["workdir"].name)
        for module in ("main", "config", "config_extend"): sys.modules.pop(module, None)
        handle["workdir"].cleanup()


def api_set(app, entries):
    """Set config_api entries on a started app, as config_extend.py would, and rebuild the middleware's lookup (built once at startup)."""
    app.state.config_api.update(entries)
    app.state.cache_config_api_path, app.state.cache_config_api_template = app.state.func_middleware_api_lookup_read(config_api=app.state.config_api)


def app_login(client, *, path, body):
    response = client.post(path, json=body)
    assert response.status_code == 200, response.text
    return response.json()["message"]["access_token"]


class AppTestCase(unittest.TestCase):
    """The real app, booted once per class on throwaway databases. A class's setUpClass makes its master with cls.database_create() (cls.db_name, cls.url) and any other database the same way,
    then calls cls.app_boot(env=..., config_extend=...) for cls.app and cls.client; tearDownClass stops the app and drops every database the class made."""
    @classmethod
    def database_create(cls):
        if "database_names" not in cls.__dict__: cls.database_names = []
        name, url = create_database()
        cls.database_names.append(name)
        return name, url

    @classmethod
    def app_boot(cls, *, env=None, config_extend=None):
        try: cls.handle = app_start(env={"config_postgres_url_master": cls.url, **(env or {})}, config_extend=config_extend)
        except BaseException:
            cls.databases_drop()
            raise
        cls.app, cls.client = cls.handle["app"], cls.handle["client"]

    @classmethod
    def databases_drop(cls):
        for name in cls.__dict__.get("database_names", []): drop_database(name)

    @classmethod
    def tearDownClass(cls):
        try:
            if "handle" in cls.__dict__: app_stop(cls.handle)
        finally: cls.databases_drop()

    @classmethod
    def bearer_login(cls, *, username="admin", password=None, role=None):
        """{"Authorization": "Bearer <token>"} of a login (admin with APP_TEST_ENV's root password by default), or of a new sign-up when role is given."""
        password = password or APP_TEST_ENV["config_root_user_password"]
        path, body = ("/auth/signup-username-password", {"role": role}) if role else ("/auth/login-username-password", {})
        return {"Authorization": "Bearer " + app_login(cls.client, path=path, body={"username": username, "password": password, **body})}
