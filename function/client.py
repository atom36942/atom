# import
import asyncio
import inspect
import asyncpg
from asyncpg.pool import Pool
from asyncpg.pool import PoolConnectionProxy
import httpx
from argon2 import PasswordHasher
from starlette.datastructures import State

from typing import Any
from .api import func_api_error
from .redis import func_redis_key_prefix

# function
PASSWORD_HASH_PROFILE = {
    "owasp": {"memory_cost": 19456, "time_cost": 2, "parallelism": 1},     # OWASP's recommended argon2id minimum: 19 MiB per hash
    "strong": {"memory_cost": 65536, "time_cost": 3, "parallelism": 4},    # argon2-cffi's default (RFC 9106 low-memory): 64 MiB per hash
}

def func_client_password_hasher(*, profile: str = "owasp"):
    """Argon2id password hasher with the settings of one PASSWORD_HASH_PROFILE (config_password_hash_profile). Each hash records its own settings, so a hash made under another profile still verifies."""
    if profile not in PASSWORD_HASH_PROFILE: raise ValueError(f"config_password_hash_profile must be one of {', '.join(PASSWORD_HASH_PROFILE)}, got {profile!r}")
    return PasswordHasher(**PASSWORD_HASH_PROFILE[profile])

class _HttpTransportLazy(httpx.AsyncBaseTransport):
    """httpx's default transport, made on the client's first request: its CA bundle and proxy settings (3-4 MB and 10 ms per worker) are loaded only by a worker that calls out."""
    def __init__(self): self.transport = None
    async def handle_async_request(self, request):
        if self.transport is None: self.transport = httpx.AsyncHTTPTransport()    # no await before it is set: two first requests share one
        return await self.transport.handle_async_request(request)
    async def aclose(self):
        if self.transport is not None: await self.transport.aclose()

def func_client_http():
    """Initialize HTTP async client (httpx's defaults; its transport is made on the first request)."""
    return httpx.AsyncClient(transport=_HttpTransportLazy())

def func_client_pool_size(*, app_state: State, db: str, name: str) -> dict:
    """{"min_size", "max_size"} of one database's pool: config_<db>_pool_min_size_<name> / config_<db>_pool_max_size_<name> when set, else the shared config_<db>_pool_min_size / config_<db>_pool_max_size. db: postgres or mssql."""
    return {f"{size}_size": int(getattr(app_state, f"config_{db}_pool_{size}_size_{name}", None) or getattr(app_state, f"config_{db}_pool_{size}_size")) for size in ("min", "max")}

async def func_client_dict_open(*, url_dict: dict, client_open, client_close) -> dict:
    """Open one client per named URL at once (client_open(name=, url=)), skipping empty URLs; returns name -> client. When one fails, or startup is cancelled, the ones that opened are closed (client_close(client)) and the error is raised, so nothing is left open."""
    return await func_client_open_all(opens={name: (lambda name=name, url=url: client_open(name=name, url=url)) for name, url in (url_dict or {}).items() if url}, close=lambda clients: func_client_dict_close(clients=clients, client_close=client_close))

async def func_client_dict_close(*, clients: dict, client_close) -> None:
    """Close every client of a named dict (client_close(client), sync or async); one failing is printed and the others still close."""
    for name, client in (clients or {}).items(): await func_client_close_one(name=name, client=client, client_close=client_close)

async def func_client_close_one(*, name: str, client, client_close) -> None:
    """Close one client with client_close(client), sync or async; a failure is printed, never raised, so the clients after it still close."""
    try:
        result = client_close(client)
        if inspect.isawaitable(result): await result
    except Exception as e: print(f"❌ close {name}: {e}")

class _FairPool(Pool):
    """asyncpg pool that hands connections to waiting requests in the order they asked: a request first takes a place at a first-come-first-served gate (asyncio.Semaphore, one place per connection), so a request that just arrived never takes a freed connection ahead of one already waiting. Without it, a connection released without a reset query goes back so fast that new requests overtake waiting ones: about the same throughput, but a slow tail (p95 at 50 users on 10 connections: 46 vs 18 ms; at 200 users: 242 vs 91 ms)."""
    __slots__ = ("_gate", "atom_read_only")

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self._gate = asyncio.Semaphore(kwargs["max_size"])
        self.atom_read_only = (kwargs.get("server_settings") or {}).get("default_transaction_read_only") == "on"    # every transaction on it is read-only: callers skip BEGIN READ ONLY

    async def _acquire(self, timeout):  # noqa: ASYNC109 - asyncpg's own signature, overridden
        async with asyncio.timeout(timeout):
            await self._gate.acquire()
            try: return await super()._acquire(timeout)
            except BaseException:
                self._gate.release()
                raise

    async def release(self, connection, *, timeout=None):  # noqa: ASYNC109 - asyncpg's own signature, overridden
        is_held = type(connection) is PoolConnectionProxy and connection._holder._pool is self and connection._con is not None
        try: return await super().release(connection, timeout=timeout)
        finally:
            if is_held: self._gate.release()

async def func_client_postgres(*, dsn: str, min_size: int = 5, max_size: int = 20, is_read_only: bool = False, query_timeout_sec: float = 0):
    """Initialize a single asyncpg Postgres connection pool; query_timeout_sec above 0 cancels any query running longer (asyncpg command_timeout, the query is cancelled on the server too). A released connection skips asyncpg's reset query (RESET ALL, UNLISTEN, unlock): Atom's code leaves no session state, an open transaction is still rolled back, and SQL someone typed runs through func_postgres_acquire_clean, so each request saves a round trip. Waiting requests get connections in the order they asked (_FairPool)."""
    if not dsn: return None
    async def keep_session(conn): return None
    pool_kwargs = {"min_size": min_size, "max_size": max_size, "reset": keep_session}
    if is_read_only: pool_kwargs["server_settings"] = {"default_transaction_read_only": "on"}
    if query_timeout_sec: pool_kwargs["command_timeout"] = query_timeout_sec
    # the same arguments asyncpg.create_pool passes, with its defaults
    return await _FairPool(dsn, connection_class=asyncpg.Connection, record_class=asyncpg.Record, max_queries=50000, max_inactive_connection_lifetime=300.0, loop=None, **pool_kwargs)

def func_client_redis(*, url: str, max_connections: int = 100, timeout_sec: float = 5, key_prefix: str = ""):
    """Initialize a single Redis connection pool: when all max_connections are busy, a command waits up to timeout_sec for one instead of failing at once; connecting and each reply are bounded by timeout_sec too, so a Redis that stops answering fails requests in seconds (503) instead of holding them. key_prefix (kept on the client as atom_key_prefix) starts every cache, user-state and rate-limit key, so apps sharing one Redis never read each other's keys."""
    if not url: return None
    import redis.asyncio as redis    # the SDK only when a Redis URL is set
    client = redis.Redis.from_pool(redis.BlockingConnectionPool.from_url(url, max_connections=max_connections, timeout=timeout_sec, socket_connect_timeout=timeout_sec, socket_timeout=timeout_sec))
    client.atom_key_prefix = key_prefix
    return client

def func_client_mongodb(*, url: str):
    """pymongo's asyncio client (it connects on first use; close() is awaited)."""
    if not url: return None
    from pymongo import AsyncMongoClient
    return AsyncMongoClient(url)

async def func_client_mssql(*, dsn: str, min_size: int = 1, max_size: int = 10, recycle_sec: int = 1800):
    """Initialize MSSQL connection pool; idle connections older than recycle_sec are reopened. Autocommit: aioodbc returns a connection to the pool without a rollback, so a read or a failed write must not leave a transaction open for the next request."""
    if not dsn: return None
    import pyodbc
    import aioodbc
    pyodbc.pooling = False
    return await aioodbc.create_pool(dsn=dsn, minsize=min_size, maxsize=max_size, pool_recycle=recycle_sec, autocommit=True)

async def func_client_clickhouse(*, dsn: str):
    """Initialize ClickHouse async client."""
    if not dsn: return None
    import clickhouse_connect
    return await clickhouse_connect.get_async_client(dsn=dsn)

async def func_client_aws(*, service: str, region_name: str, aws_access_key_id: str, aws_secret_access_key: str):
    """Open one async AWS client (aiobotocore) for service (s3, sns, ses); None without a region. Close it with func_client_aws_close."""
    if not region_name: return None
    import aiobotocore.session
    context = aiobotocore.session.get_session().create_client(service, region_name=region_name, aws_access_key_id=aws_access_key_id, aws_secret_access_key=aws_secret_access_key)
    client = await context.__aenter__()
    client._context = context
    return client

async def func_client_aws_close(*, client) -> None:
    """Close an AWS client opened by func_client_aws."""
    await client._context.__aexit__(None, None, None)

AI_TIMEOUT_SEC, AI_RETRY_MAX = 600, 2    # each AI call: a long answer (16000 tokens) fits, a provider that stopped answering does not hold a request forever

def func_client_openai(*, api_key: str):
    """Initialize the async OpenAI client (await its calls), with an explicit timeout and retry count (AI_TIMEOUT_SEC, AI_RETRY_MAX)."""
    if not api_key: return None
    import openai
    return openai.AsyncOpenAI(api_key=api_key, timeout=AI_TIMEOUT_SEC, max_retries=AI_RETRY_MAX)

def func_client_gemini(*, api_key: str):
    """Initialize the Google Gemini client (timeout AI_TIMEOUT_SEC; its SDK has none by default): in async code call client.aio (await client.aio.models.generate_content(...)), never the sync client.models, which blocks the event loop."""
    if not api_key: return None
    from google import genai
    return genai.Client(api_key=api_key, http_options={"timeout": AI_TIMEOUT_SEC * 1000})

def func_client_anthropic(*, api_key: str):
    """Initialize the async Anthropic (Claude) client, with an explicit timeout and retry count (AI_TIMEOUT_SEC, AI_RETRY_MAX)."""
    if not api_key: return None
    import anthropic
    return anthropic.AsyncAnthropic(api_key=api_key, timeout=AI_TIMEOUT_SEC, max_retries=AI_RETRY_MAX)

def func_client_celery(*, url: str):
    """Initialize Celery producer client."""
    if not url: return None
    from celery import Celery
    return Celery("atom", broker=url, backend=url)

async def func_client_kafka(*, url: str, username: str = None, password: str = None):
    """Initialize and start AIOKafkaProducer."""
    if not url: return None
    from aiokafka import AIOKafkaProducer
    producer = (AIOKafkaProducer(bootstrap_servers=url, security_protocol="SASL_SSL", sasl_mechanism="PLAIN", sasl_plain_username=username, sasl_plain_password=password) if username else AIOKafkaProducer(bootstrap_servers=url))
    await producer.start()
    return producer

async def func_client_rabbitmq(*, url: str):
    """Initialize aio_pika RabbitMQ robust connection and channel."""
    if not url: return None, None
    import aio_pika
    connection = await aio_pika.connect_robust(url)
    try: channel = await connection.channel()
    except BaseException:
        await connection.close()
        raise
    return connection, channel

async def func_client_sftp(*, host: str, port: int, username: str, password: str, known_hosts_path: str | None = None, is_host_verify: bool = True):
    """Initialize SFTP asyncssh connection. The server's key is checked against known_hosts_path (default ~/.ssh/known_hosts), so a server pretending to be it is refused; is_host_verify=False skips the check."""
    if not host: return None
    import asyncssh
    known_hosts = (known_hosts_path or ()) if is_host_verify else None    # () is asyncssh's default file
    return await asyncssh.connect(host=host, port=int(port), username=username, password=password, known_hosts=known_hosts)

def func_client_azure_email(*, connection_string: str):
    """Initialize the async Azure EmailClient."""
    if not connection_string: return None
    from azure.communication.email.aio import EmailClient
    return EmailClient.from_connection_string(connection_string)

def func_client_azure_sms(*, connection_string: str):
    """Initialize the async Azure SmsClient."""
    if not connection_string: return None
    from azure.communication.sms.aio import SmsClient
    return SmsClient.from_connection_string(connection_string)

def func_client_azure_blob(*, account_name: str, account_key: str):
    """Initialize Azure BlobServiceClient."""
    if not (account_name and account_key): return None
    from azure.storage.blob.aio import BlobServiceClient
    return BlobServiceClient.from_connection_string(f"DefaultEndpointsProtocol=https;AccountName={account_name};AccountKey={account_key};EndpointSuffix=core.windows.net")

async def func_client_rabbitmq_close(*, connection, channel) -> None:
    """Close the RabbitMQ producer channel, then its connection."""
    if channel is not None and not getattr(channel, "is_closed", True): await channel.close()
    if connection is not None and not getattr(connection, "is_closed", True): await connection.close()

async def func_client_wait_close(*, client) -> None:
    """Close a client whose close() only starts closing, then wait for it (an aioodbc pool, an asyncssh connection)."""
    client.close()
    await client.wait_closed()

async def func_client_gemini_close(*, client) -> None:
    """Close the Gemini client's async side, then its sync side."""
    await client.aio.aclose()
    client.close()

def func_client_sync_close(*, client) -> None:
    """Close a client whose close() is optional and sync (Celery)."""
    if hasattr(client, "close"): client.close()

def func_client_registry(*, app_state: State) -> dict:
    """Atom's clients: name -> (open, close). open() returns the client, or None when its settings are empty (its SDK is then never imported); close(client) may be sync or async, None when there is nothing to close. Each client is defined here once: startup opens them all at once, shutdown and a failed startup close them."""
    aws = {"aws_access_key_id": app_state.config_aws_access_key_id, "aws_secret_access_key": app_state.config_aws_secret_access_key}
    redis_key_prefix = func_redis_key_prefix(postgres_url=getattr(app_state, "config_postgres_url_master", None) or (app_state.config_postgres_url_dict or {}).get("master"))    # the master database name: apps sharing one Redis keep apart
    rabbitmq = {}    # the connection behind the producer channel, closed with it
    async def rabbitmq_open():
        connection, channel = await func_client_rabbitmq(url=app_state.config_rabbitmq_url)
        rabbitmq["connection"] = connection
        return channel
    return {
        "client_password_hasher": (lambda: func_client_password_hasher(profile=app_state.config_password_hash_profile), None),
        "client_http": (func_client_http, lambda client: client.aclose()),
        # pool sizes per database: config_<db>_pool_min_size_<name> / config_<db>_pool_max_size_<name> when set, else the shared config_<db>_pool_min_size / config_<db>_pool_max_size
        "client_postgres_dict": (lambda: func_client_dict_open(url_dict=app_state.config_postgres_url_dict, client_open=lambda name, url: func_client_postgres(dsn=url, **func_client_pool_size(app_state=app_state, db="postgres", name=name), is_read_only=app_state.config_is_read_only, query_timeout_sec=app_state.config_postgres_query_timeout_sec), client_close=lambda client: client.close()), lambda clients: func_client_dict_close(clients=clients, client_close=lambda client: client.close())),
        "client_postgres_pgweb": (dict, lambda clients: func_client_dict_close(clients=clients, client_close=lambda client: client.close())),    # pgweb sessions, opened on demand
        "client_redis_dict": (lambda: {name: func_client_redis(url=url, key_prefix=redis_key_prefix) for name, url in (app_state.config_redis_url_dict or {}).items() if url}, lambda clients: func_client_dict_close(clients=clients, client_close=lambda client: client.aclose())),
        "client_mssql_dict": (lambda: func_client_dict_open(url_dict=app_state.config_mssql_url_dict, client_open=lambda name, url: func_client_mssql(dsn=url, **func_client_pool_size(app_state=app_state, db="mssql", name=name), recycle_sec=app_state.config_mssql_pool_recycle_sec), client_close=lambda client: func_client_wait_close(client=client)), lambda clients: func_client_dict_close(clients=clients, client_close=lambda client: func_client_wait_close(client=client))),
        "client_clickhouse_dict": (lambda: func_client_dict_open(url_dict=app_state.config_clickhouse_url_dict, client_open=lambda name, url: func_client_clickhouse(dsn=url), client_close=lambda client: client.close()), lambda clients: func_client_dict_close(clients=clients, client_close=lambda client: client.close())),
        "client_mongodb": (lambda: func_client_mongodb(url=app_state.config_mongodb_url), lambda client: client.close()),
        "client_s3": (lambda: func_client_aws(service="s3", region_name=app_state.config_aws_s3_region_name, **aws), lambda client: func_client_aws_close(client=client)),
        "client_sns": (lambda: func_client_aws(service="sns", region_name=app_state.config_aws_sns_region_name, **aws), lambda client: func_client_aws_close(client=client)),
        "client_ses": (lambda: func_client_aws(service="ses", region_name=app_state.config_aws_ses_region_name, **aws), lambda client: func_client_aws_close(client=client)),
        "client_openai": (lambda: func_client_openai(api_key=app_state.config_openai_key), lambda client: client.close()),
        "client_gemini": (lambda: func_client_gemini(api_key=app_state.config_gemini_key), lambda client: func_client_gemini_close(client=client)),
        "client_anthropic": (lambda: func_client_anthropic(api_key=app_state.config_anthropic_key), lambda client: client.close()),
        "client_celery_producer": (lambda: func_client_celery(url=app_state.config_celery_url), lambda client: func_client_sync_close(client=client)),
        "client_kafka_producer": (lambda: func_client_kafka(url=app_state.config_kafka_url, username=app_state.config_kafka_username, password=app_state.config_kafka_password), lambda client: client.stop()),
        "client_rabbitmq_producer": (rabbitmq_open, lambda client: func_client_rabbitmq_close(connection=rabbitmq.get("connection"), channel=client)),
        "client_sftp": (lambda: func_client_sftp(host=app_state.config_sftp_host, port=app_state.config_sftp_port, username=app_state.config_sftp_username, password=app_state.config_sftp_password, known_hosts_path=app_state.config_sftp_known_hosts_path, is_host_verify=app_state.config_is_sftp_host_verify), lambda client: func_client_wait_close(client=client)),
        "client_azure_email": (lambda: func_client_azure_email(connection_string=app_state.config_azure_email_connection_string), lambda client: client.close()),
        "client_azure_sms": (lambda: func_client_azure_sms(connection_string=app_state.config_azure_sms_connection_string), lambda client: client.close()),
        "client_azure_blob": (lambda: func_client_azure_blob(account_name=app_state.config_azure_account_name, account_key=app_state.config_azure_account_key), lambda client: client.close()),
    }

def func_client_registry_build(*, app_state: State) -> dict:
    """Atom's registry plus the project's: the optional func_extend_client(*, app_state) in function_extend/ returns more entries in the same shape (name -> (open, close)). A project name must start with client_ and not be one of Atom's."""
    registry = func_client_registry(app_state=app_state)
    extend_client = getattr(app_state, "func_extend_client", None)
    if extend_client is None: return registry
    extend = extend_client(app_state=app_state)
    if not isinstance(extend, dict): raise Exception("func_extend_client must return a dict: name -> (open, close)")
    for name, entry in extend.items():
        if not isinstance(name, str) or not name.startswith("client_"): raise Exception(f"func_extend_client: {name!r} must start with client_")
        if name in registry: raise Exception(f"func_extend_client: {name} is Atom's client, choose another name")
        if not (isinstance(entry, tuple) and len(entry) == 2 and callable(entry[0]) and (entry[1] is None or callable(entry[1]))): raise Exception(f"func_extend_client: {name} must be (open, close), close may be None")
        registry[name] = entry
    return registry

async def func_client_open_one(*, client_open) -> object:
    """Call one open (sync or async) and return its client."""
    result = client_open()
    return await result if inspect.isawaitable(result) else result

async def func_client_open_all(*, opens: dict, close) -> dict:
    """Run every open (name -> open(), sync or async) at once; returns name -> client. When any fails, or startup is cancelled, await close(opened) closes the ones that opened first; one failure raises its own error, several raise one error naming each."""
    names = list(opens)
    tasks = [asyncio.ensure_future(func_client_open_one(client_open=opens[name])) for name in names]
    def opened(): return {name: task.result() for name, task in zip(names, tasks, strict=True) if task.done() and not task.cancelled() and task.exception() is None}
    try: await asyncio.gather(*tasks, return_exceptions=True)
    except BaseException:
        for task in tasks: task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        await close(opened())
        raise
    failed = [(name, task.exception()) for name, task in zip(names, tasks, strict=True) if task.exception() is not None]
    if not failed: return opened()
    await close(opened())
    if len(failed) == 1: raise failed[0][1]
    raise Exception("clients failed to open: " + "; ".join(f"{name}: {error}" for name, error in failed)) from failed[0][1]

async def func_client_registry_open(*, registry: dict) -> dict:
    """Open every client of the registry at once (func_client_open_all); returns name -> client (None when its settings are empty)."""
    return await func_client_open_all(opens={name: registry[name][0] for name in registry}, close=lambda clients: func_client_close(registry=registry, clients=clients))

async def func_client_close(*, registry: dict, clients: dict) -> None:
    """Close each client of clients (name -> client) with its registry close, the project's first (reverse registry order); a client that is None or has no close is skipped, and one failing to close is printed while the rest still close."""
    for name in reversed(list(registry)):
        client, close = clients.get(name), registry[name][1]
        if client is None or close is None: continue
        await func_client_close_one(name=name, client=client, client_close=close)

async def func_client_close_all(*, app_state: State, registry: dict) -> None:
    """Close every client of registry that is on app_state (func_client_close): at shutdown, and after a failed startup for those already open."""
    await func_client_close(registry=registry, clients={name: getattr(app_state, name, None) for name in registry})

def func_client_check(*, client: Any, name: str) -> Any:
    """The client, or 500 "<name> client not initialized" when it is not set (its settings are missing): the one guard for every pool and SDK client."""
    if not client: raise func_api_error(message=f"{name} client not initialized", status_code=500)
    return client
