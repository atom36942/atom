"""Shared test helpers: database doubles that record calls without executing SQL, and the settings that turn on tests against real services."""
import os
from unittest.mock import AsyncMock
from unittest.mock import MagicMock


def service_setting(name):
    """An ATOM_TEST_* setting, read only from the environment: never from .env."""
    return os.environ.get(name) or None


def database():
    conn = MagicMock()
    conn.fetch = AsyncMock(return_value=[])
    conn.fetchval = AsyncMock(return_value=0)
    conn.execute = AsyncMock(return_value="DELETE 0")
    conn.is_in_transaction = MagicMock(return_value=False)
    transaction = MagicMock()
    transaction.__aexit__.return_value = False
    conn.transaction.return_value = transaction
    pool = MagicMock()
    pool.acquire.return_value.__aenter__.return_value = conn
    pool.acquire.return_value.__aexit__.return_value = False
    return pool, conn


def control(flat=None, **keys):
    """A schema's control from flat keys (my_read, row_update_disabled, buffer_limit, extension, ...), placed under global, table, row and tier; any other key is kept as given."""
    from function.postgres_schema import CONTROL_PATH
    from function.postgres_schema import func_postgres_control_set
    result = {}
    for key, value in {**(flat or {}), **keys}.items():
        if key in CONTROL_PATH: result = func_postgres_control_set(control=result, key=key, value=value)
        else: result[key] = value
    return result
