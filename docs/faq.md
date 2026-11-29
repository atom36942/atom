# ❓ FAQ

Practical answers to common "how do I…" questions. Open a question for the steps, examples, and links to the full documentation.

<details>
<summary><strong>How do I enable or disable user deletion?</strong></summary>

Hard deletion is **off by default** and needs **two switches**, because Atom guards the `users` table twice: once in the API and once with a database trigger. Soft delete (`?mode=soft`: sets `deleted_at`, restorable by an admin with `?mode=restore`) needs neither.

| Switch | Where | Default | To enable deletion |
|---|---|---|---|
| `config_is_user_delete` | `.env` | `false` | `config_is_user_delete=true` |
| `users` in `control.row.delete_disabled` | `config_postgres_schema_master["control"]` | listed (trigger blocks every `DELETE` on `users`) | drop it in `config_extend.py` (below), then restart |

```python
# config_extend.py, under # atom
config_postgres_schema_master = {
**base_config_postgres_schema_master,
"control": {**base_config_postgres_schema_master["control"], "row": {**base_config_postgres_schema_master["control"]["row"], "delete_disabled": [t for t in base_config_postgres_schema_master["control"]["row"]["delete_disabled"] if t != "users"]}},
}
```

With only the first switch on, the delete APIs answer `users hard delete blocked in the database: users is in control.row.delete_disabled of config_postgres_schema_master (soft delete with mode=soft instead)`. Leave either switch off to keep users undeletable; other tables are unaffected.

Users are deleted only through `DELETE /my/user-delete` (own account, token only) and `DELETE /admin/user-delete?id=7` (one user), each with `mode=hard` (default) or `soft` (`/admin` also `restore`). The root user (`id` 1) is never deleted. The generic `/my/object-delete` and `/admin/object-delete` always refuse `table=users`.

</details>

<details>
<summary><strong>How do I add a new API? (Development Guidelines)</strong></summary>

Keep the router small: accept and validate the request, call a reusable `func_*` helper, and return the standard response format.

### 1. Create a router file

Create a Python file inside `router_extend/`, for example: `router_extend/product.py`. Router files are discovered automatically. Every router file must define a module-level `router = APIRouter()`.

### 2. Import the required packages

Only import packages used by the router:

```python
from fastapi import APIRouter, Request

router = APIRouter()
```

Put imports needed only by core logic in `function_extend/custom_business.py`, not in the router.

### 3. Add the route and follow existing naming conventions

- Route path: `/<group>/<thing>-<verb>` (kebab case)
- Function name: `func_api_<group>_<path words>`, the path in snake case (`/order/invoice-read` → `func_api_order_invoice_read`)
- Function signature: `async def func_api_...(*, request: Request)`
- Use `GET` for reads and `POST` for operations that create or change data.

Example:

```python
@router.post("/my/product-create")
async def func_api_my_product_create(*, request: Request):
    app_state = request.app.state
```

The route groups are `index`, `auth`, `my`, `public`, `private`, and `admin`; `my`, `public`, `private` and `admin` are the [tiers](about.md#tiers).

### 4. Accept parameters with `func_request_param_read`

Do not read `request.query_params`, `request.json()`, or `request.form()` directly. Use `func_request_param_read`:

```python
oq = await app_state.func_request_param_read(
    request=request,
    mode="query",
    strict=False,
    param_specs=[
        {"name": "category", "type": "str", "required": True},
        {"name": "active", "type": "bool", "default": 1},
    ],
)

ob = await app_state.func_request_param_read(
    request=request,
    mode="body",
    strict=True,
    param_specs=[
        {"name": "name", "type": "str", "required": True},
        {"name": "quantity", "type": "int", "default": 1},
        {"name": "tags", "type": "list:str", "default": []},
    ],
)
```

Use:
- `mode="query"` for URL query parameters
- `mode="body"` for a JSON object
- `mode="form"` for multipart form data and file uploads
- `mode="header"` for headers
- `strict=True` to return only declared parameters

### 5. Move core logic to `function_extend/custom_business.py`

Business logic, database work, and reusable transformations belong in a `func_*` helper in `function_extend/custom_business.py`. Use keyword-only arguments and pass dependencies explicitly:

```python
# function_extend/custom_business.py
async def func_product_create(
    *,
    client_postgres,
    name: str,
    quantity: int,
    category: str,
    active: int,
    tags: list,
    user_id: int,
):
    if not client_postgres:
        raise Exception("postgres client not initialized")

    async with client_postgres.acquire() as conn:
        row = await conn.fetchrow(
            """
            INSERT INTO product
                (name, quantity, category, active, tags, created_by_id)
            VALUES ($1, $2, $3, $4, $5, $6)
            RETURNING *
            """,
            name, quantity, category, active, tags, user_id,
        )
    return dict(row)
```

Access functions via `request.app.state`:

```python
app_state = request.app.state
product = await app_state.func_product_create(
    client_postgres=app_state.client_postgres_dict["master"],
    name=ob["name"],
    quantity=ob["quantity"],
    category=oq["category"],
    active=oq["active"],
    tags=ob["tags"],
    user_id=request.state.user["id"],
)
```

### 6. Return the standard response format

Every JSON response must contain `status` and `message`:

```python
return {"status": 1, "message": product}
```

- `status: 1` means success.
- On failure, raise an exception with a clear message. The middleware converts it to `{"status": 0, "message": "..."}`.

If the API needs authentication, roles, rate limiting, or caching, also add its path to `config_api` in `config_extend.py`. See [about.md](about.md) and [config.md](config.md).

</details>

<details>
<summary><strong>How do I check request logs?</strong></summary>

Every request to a `config_api` route is recorded in the **`log_api`** table: the route's id (`api_id`), method, response status, execution time, authenticated user, IP and any captured error, stored as small codes. The Monitor page's Log API tab reads it with the names filled in.

Use an admin SQL read query to inspect the newest requests:

```sql
SELECT * FROM log_api ORDER BY id DESC LIMIT 50;
```

Filter by `api_id` (the route's `config_api` id), `status_code` or `created_by_id` when investigating a specific route or user. For ongoing production monitoring, forward application errors to Sentry and use `log_api` for request-level detail.

</details>

<details>
<summary><strong>How do I see all available APIs?</strong></summary>

Atom exposes the API in three useful formats:

- Open `/` for the interactive API console. It lists routes and lets you send requests from the browser.
- Request `GET /info` for Atom's live route list, column mappings, and configuration metadata.
- Request `GET /openapi.json` when you need the standard OpenAPI document for a client generator, API tool, or frontend integration.

The console reads `/info` and `/openapi.json`, so restart the app after changing routes. If only cached schema or policy information is stale, run `GET /admin/sync`.

</details>

<details>
<summary><strong>What is the page at `/`, and the API console?</strong></summary>

`/` serves the home page, which links every page in `static/` and `static_extend/` (a `.html` file, or a folder with an `index.html`). Atom's **built-in API console** opens at `/page/api`. It discovers endpoints from `/info` and `/openapi.json`, then provides fields for path/query parameters, request bodies, and bearer tokens so you can test the API without Postman or another external tool.

To brand the console, copy the console's file from `static/` to `static_extend/` under a new name (sync replaces `static/`); it appears on the home page. Any HTML file works as the root page: point `config_root_html_path` at it. This affects the browser UI only; the API routes and OpenAPI document continue to work independently.

</details>

<details>
<summary><strong>Why is my new endpoint public / ignoring auth?</strong></summary>

Atom applies authentication and authorization from `config_api`, not from the router filename. Current versions require **every registered route** to have a matching entry; startup fails if a route is missing so an accidentally unprotected endpoint cannot silently go live.

Add the exact route path and enable the checks you need:

```python
config_api["/my/report"] = {
    "id": 210,
    "auth": ["jwt"],
    "user_check_role": {"mode": "token", "roles": [2]},
    "user_check_deactivated": {"mode": "realtime"},
}
```

For an intentionally public route, still register it with `"auth": []`. Make sure the path exactly matches the registered route, every entry has a unique positive `id`, and protected routes list their credentials (`"auth": ["jwt"]`, `["api_key"]` or both). Then restart the app so startup validation can check the policy. See [config.md](config.md#config_api) and [about.md](about.md).

</details>

<details>
<summary><strong>How do I disable specific endpoints or admin APIs in production?</strong></summary>

Set `"is_active": False` in the route's `config_api` policy in `config_extend.py`:

```python
# config_extend.py: the route's whole entry from config.py, with is_active added
config_api = {
    **base_config_api,
    "/admin/postgres-query-runner-write": {"id": 86, "is_active": False, "auth": ["jwt"], "user_check_permission": {"mode": "realtime"}, "user_check_deactivated": {"mode": "realtime"}, "rate_limit": {"mode": "inmemory", "limit": 60, "window_sec": 60}},
}
```

When `"is_active": False` is set, the HTTP middleware checks it immediately via `func_middleware_check_active` before decoding tokens or querying the database, instantly rejecting the request with an exception (`"API endpoint is disabled"`). If `"is_active"` is omitted, it defaults to `True`. See [config.md](config.md#config_api) and [about.md](about.md).

</details>

<details>
<summary><strong>How do I make an admin user?</strong></summary>

On startup, Atom seeds the root administrator `admin` (id 1, role 1) from `config_root_user_password` and gives it every `/admin/*` route id; set a strong value in `.env` before deploying.

Admin routes check route ids, not the role: each `/admin/*` route is open to users whose `users.permissions` hold its `config_api` id. To let an existing user call some, an admin calls `PUT /admin/user-update` with `{"id": 7, "permissions": [67, 66]}` (`/admin/object-read`, `/admin/object-update`); the labels are in `/info` `int_mapping.master.users.permissions`. Grant only the routes the person needs: `/admin/user-update` (70) can change anyone's role and permissions. See [auth-permission.md](auth-permission.md).

Public signup cannot create role `1` users, which prevents callers from granting themselves administrator access.

</details>

<details>
<summary><strong>Why do I get "signup disabled"?</strong></summary>

`config_signup_allowed_roles` is empty (the default `[]`). Then password signup is rejected, and OTP or OIDC login cannot create a user on their first login.

List the roles a new user may sign up with, in `.env` or `config_extend.py`, then restart Atom (role `1` is always refused):

```python
config_signup_allowed_roles = [2]
```

If signup should remain closed, create the user through an administrator workflow instead; existing users can still log in. See [auth.md](auth.md).

</details>

<details>
<summary><strong>How do I change how long login tokens last?</strong></summary>

Set the lifetimes in seconds with `config_access_token_expires_sec` and `config_refresh_token_expires_sec`. For example, this gives access tokens a 15-minute lifetime and refresh tokens a 30-day lifetime:

```python
config_access_token_expires_sec = 900
config_refresh_token_expires_sec = 2592000
```

The values apply when a token pair is issued, so changing them does not rewrite tokens that already exist. Before the access token expires, the client can send its refresh token to `POST /my/token-refresh` to receive a new pair. Keep access tokens relatively short-lived and store refresh tokens more carefully.

</details>

<details>
<summary><strong>How do I keep a user's activity timestamp current?</strong></summary>

Send an authenticated ping while the user is active. `POST /my/ping` updates the current user's `last_active_at` timestamp and is useful for presence indicators, inactivity rules, and basic activity reporting.

```bash
curl -X POST http://localhost:8000/my/ping \
  -H "Authorization: Bearer <access_token>"
```

`GET /my/profile` also updates `last_active_at` by default, in the background on the master database, so apps that load the profile on open get it for free; set `config_is_profile_update_last_active_at = False` to turn that off. Both write at most once per 5 minutes per user (a call within 5 minutes of the stored time changes nothing), so `last_active_at` is accurate to 5 minutes; recording it never changes `updated_at`, which marks real edits only.

Call it on a reasonable interval—such as every few minutes while the app is focused—instead of on every mouse movement or keystroke. Stop pinging when the user logs out or the app becomes inactive.

</details>

<details>
<summary><strong>An integration (Redis, S3, …) isn't working — why?</strong></summary>

Integrations are optional and their clients remain `None` until the matching `config_*` values are present. Start by checking that the required URL, credentials, region, or provider setting is available to the running process—not only in your terminal.

Add the values to `.env`, restart Atom, and watch the startup output for connection or permission errors. Then verify the external service is reachable from the same machine or container. For example, Redis needs the relevant `config_redis_url*`, while S3 needs its region and AWS credentials.

Do not commit secrets to `config.py`. Use `.env` for environment-specific credentials and see [config.md](config.md) for the available integrations.

</details>

<details>
<summary><strong>How do I add a new table?</strong></summary>

Define the table under `config_postgres_schema_master["table"]` (or `config_postgres_schema_<name>["table"]` for another database), from `config_extend.py` so framework updates do not overwrite your customization. Start it with Atom's standard key `id` when Atom's routes should update, delete or page it by id; a table without id (time-series rows keyed by device and time) works too, see [timescaledb.md](timescaledb.md):

```python
config_postgres_schema_master = {
**base_config_postgres_schema_master,
"table": {
**base_config_postgres_schema_master["table"],
"project": {"column": [
    {"name": "id", "datatype": "bigint", "identity": "always", "is_primary_key": True},
    {"name": "created_at", "datatype": "timestamptz", "default": "now()"},
    {"name": "created_by_id", "datatype": "bigint", "index": ["btree(created_by_id,id)"]},
    {"name": "title", "datatype": "varchar(200)", "is_not_null": True},
]},
},
"control": {**base_config_postgres_schema_master["control"], "tier": {**base_config_postgres_schema_master["control"]["tier"], "my": {**base_config_postgres_schema_master["control"]["tier"]["my"], **{action: [*base_config_postgres_schema_master["control"]["tier"]["my"][action], "project"] for action in ("create", "read", "update", "delete")}}}},
}
```

Atom's object routes reach the table only as the `control.tier` lists allow (`public.read`, `private.read`, `my.create`, ...); the admin routes reach it for users granted their ids ([control](config.md#control)).

Restart Atom after the change. Startup schema initialization creates the table and missing columns, then refreshes the schema cache used by generic CRUD routes. Review data types, defaults, indexes, and uniqueness rules before applying changes to production. See [extend.md](extend.md#4-add-or-change-database-tables).

</details>

<details>
<summary><strong>How do I cache an endpoint's response?</strong></summary>

Add `cache` to the route's `config_api` policy. The format is `{"mode": "inmemory", "ttl_sec": 60, "is_per_user": False}`:

```python
config_api["/public/catalog"] = {
    "id": 211,
    "auth": [],
    "cache": {"mode": "inmemory", "ttl_sec": 60, "is_per_user": False},
}
```

This example caches matching responses for 60 seconds. Cache keys include the route and query string; set `is_per_user` to `True` when responses must also be isolated by authenticated user. Use `"redis"` instead of `"inmemory"` when multiple Atom processes need to share the same cache, and configure Redis first.

Cache read-heavy endpoints whose responses may safely be slightly stale. Avoid caching rapidly changing or side-effecting responses.

</details>

<details>
<summary><strong>How do I rate-limit an endpoint?</strong></summary>

Add `rate_limit` to the route's `config_api` entry. Its format is `{"mode": "inmemory", "limit": 10, "window_sec": 60}`:

```python
config_api["/public/otp-send-email"] = {
    "id": 212,
    "auth": [],
    "rate_limit": {"mode": "inmemory", "limit": 10, "window_sec": 60},
}
```

This permits at most 10 requests in 60 seconds. Authenticated traffic is keyed by user ID; anonymous traffic is keyed by client IP. Use `"redis"` for a shared limit across multiple workers or servers, because each process has its own in-memory counters.

Choose tighter limits for sensitive or costly routes such as login, OTP, uploads, and AI calls. See [security.md](security.md).

</details>

<details>
<summary><strong>How do I run a raw SQL query?</strong></summary>

Use the administrator query-runner endpoints, choosing the narrowest operation that fits:

- `POST /admin/postgres-query-runner-read` executes a read query and returns rows.
- `POST /admin/postgres-query-runner-write` executes a data-changing query.
- `POST /admin/postgres-query-runner-read-export` returns read results as CSV.

These routes use the configured Postgres connection and require the appropriate admin policy/token. Prefer parameterized application functions for normal product behavior; the query runner is best for trusted administration, diagnostics, and one-off maintenance. Test write statements as reads or inside a transaction before modifying production data. See [admin.md](admin.md).

</details>

<details>
<summary><strong>How do I refresh caches without restarting?</strong></summary>

Call `GET /admin/sync` with an authorized token. It reloads runtime caches for the database schema, configuration, user roles/status, and generated OpenAPI document without requiring a full process restart.

Use it after an out-of-band database or configuration-table change when Atom's cached view is stale. It does **not** reload edited Python source files or recreate external clients; restart the application for code changes, `.env` changes, or integration connection changes.

</details>

<details>
<summary><strong>How do I keep my own clients or data on app.state?</strong></summary>

A client Atom doesn't have (any SDK or connection): return it from `func_extend_client` in `function_extend/` as `{"client_<name>": (open, close)}`; Atom opens and closes it with its own, and it is `app_state.client_<name>`. See [project clients](extend.md#project-clients-func_extend_client).

Other data loaded once: define `func_extend` in `function_extend/`. Atom calls it once at startup, after its own clients are ready, and stores whatever it returns in `app.state.extend`. Routes read it as `request.app.state.extend`. See [startup and shutdown hooks](extend.md#startup-and-shutdown-func_extend). Restart the app to rebuild it.

</details>

<details>
<summary><strong>Where do failed background jobs go?</strong></summary>

A job that still fails after `config_queue_retry_max` retries is kept in `<task>_failed` in its broker (a Redis list, a RabbitMQ queue, a Kafka topic or a Celery queue), with the payload, the attempt count and the error.

Inspect the error, correct the underlying data or service problem, and replay only the jobs you have verified are safe. Be careful with non-idempotent operations: blindly replaying a partially completed create or external call can produce duplicates.

The `tmp` directory is runtime storage and is recreated when Atom starts, so forward or archive failures elsewhere if you need durable production retention. See [queue.md](queue.md).

</details>

<details>
<summary><strong>How do I increase the max upload size?</strong></summary>

Adjust both upload controls:

```python
config_blob_limit_size_kb = 2048  # 2 MB per file
config_blob_limit_upload = 20     # files per request
```

`config_blob_limit_size_kb` applies to each file, while `config_blob_limit_upload` caps the number of files in one request. Restart Atom after changing the configuration.

Also check limits imposed by your reverse proxy, hosting platform, and storage provider; a request rejected before it reaches Atom cannot be fixed by Atom's settings alone. Larger uploads increase memory, bandwidth, and storage exposure, so keep the limits no higher than the product requires. See [storage.md](storage.md).

</details>

<details>
<summary><strong>How do I inspect the database schema or size?</strong></summary>

Use the two authenticated inspection endpoints:

- `GET /admin/postgres-schema` returns Atom's view of tables and columns, which is useful when building CRUD requests or checking whether a migration was detected.
- `GET /admin/postgres-info` reports database-level information such as storage and connection details exposed by the framework.

Both responses are cached by default. If you changed the database directly and the result looks stale, call `GET /admin/sync` or wait for the cache TTL before checking again.

</details>

<details>
<summary><strong>How do I update Atom to the latest version?</strong></summary>

```bash
venv/bin/python sync.py
```

Run the command from the project root and review its output. The updater refreshes framework-managed files while preserving your `.env`, `config_extend.py`, `function_extend/custom_business.py`, and `router_extend/` routers.

Commit or back up your work first, then review the Git diff after syncing and run the application/tests before deploying. Keeping custom behavior in the extension files reduces conflicts with future framework updates. See [sync.md](sync.md).

</details>

<details>
<summary><strong>How do I disable a user without deleting them?</strong></summary>

Set `deactivated_at` on the user's row instead of deleting it. This preserves the account, ownership relationships, and audit history while marking the user as inactive.

Login and `/my/token-refresh` refuse the user at once. Every route with a credential checks it with `config_api_global_user_check_deactivated` (default `"token"`: the user's current token keeps working until it expires); set it to `"realtime"`, or set `user_check_deactivated` on a sensitive route, to block at once.

To restore access, clear `deactivated_at` and refresh the relevant caches with `GET /admin/sync` if necessary.

</details>

<details>
<summary><strong>How do I send a request's work to the background?</strong></summary>

Create endpoints support two ways to move work off the request path:

- Add `?is_background=true` for an in-process background task. This is simple and fast, but the task can be lost if the API process stops. Boolean query flags use `true`/`false`; legacy `1`/`0` values remain accepted for compatibility.
- Add `?broker=redis` (or another configured broker) to publish the payload for a separate worker. This is the better choice for durable, scalable, or slow workloads.

Make sure the selected queue client is configured and its consumer process is running before publishing jobs. Design handlers to be idempotent so retries cannot create duplicates, and watch `<channel>_failed` for jobs that failed for good. See [Object Queues](queue.md) for object API details and [Background Workers](queue.md) for broader worker patterns.

</details>

<details>
<summary><strong>I'm getting CORS errors in the browser — how do I fix them?</strong></summary>

CORS errors occur when the browser's frontend origin is not allowed by the API. Add the exact origin—including scheme and port—to `config_cors_allow_origins`:

```python
config_cors_allow_origins = [
    "https://app.example.com",
    "http://localhost:3000",
]
```

Alternatively, use a narrowly scoped `config_cors_allow_origin_regex` for controlled subdomains. The default `.*` is convenient in development but should be restricted in production, especially when credentials are allowed.

Restart Atom after changing these values. If the preflight still fails, inspect the browser network panel and verify that the requested method and headers are permitted and that a reverse proxy is not stripping CORS headers. See [security.md](security.md).

</details>

<details>
<summary><strong>Login returns "invalid credentials" — what's wrong?</strong></summary>

Atom looks up password logins by both the supplied identity and **role**. An unknown identity, a wrong role, a missing password hash, and a wrong password all return the same `invalid credentials` error, so the message never reveals which accounts exist.

Check that:

- the request uses the same role selected when the user was created;
- the correct login endpoint and identity field are being used;
- the user exists and has a password hash;
- the submitted password has not been altered by whitespace or client-side encoding.

Passwords are Argon2 hashes and cannot be recovered from the database. Reset the password through an authorized workflow rather than editing the hash manually. See [auth.md](auth.md).

</details>

<details>
<summary><strong>How do I change the OTP length or expiry?</strong></summary>

Set the number of generated digits and the validity window in seconds:

```python
config_otp_length = 6
config_otp_expiry_sec = 600  # 10 minutes
```

The new length applies to codes generated after restart, while verification uses the configured expiry against the code's creation time. If you change the length, also update any frontend validation and message templates that assume six digits.

Shorter windows reduce the time available for abuse but can frustrate users when email or SMS delivery is delayed. Pair OTP endpoints with rate limits and avoid logging codes in production. See [config.md](config.md#otp).

</details>

<details>
<summary><strong>How do I read/write a second (external) database?</strong></summary>

Add it as another named database in `.env`, next to the required `master`:

```dotenv
config_postgres_url_master=postgresql://atom:pass@main-host:5432/atom
config_postgres_url_external=postgresql://reader:pass@other-host:5432/other
```

Atom opens a pool for each name in `app.state.client_postgres_dict` and caches its schema in `app.state.cache_postgres_schema_dict`. Custom code can use `app_state.client_postgres_dict["external"]` directly. Atom's table routes reach a table there (`?connection=external`) only as that database's `config_postgres_schema_external` (in `config_extend.py`) `control` lists allow, `/admin` included (`"admin": {"read": ["*"]}`); without that schema every table route refuses it. For tables made outside Atom, a control-only schema is enough (`{"control": {"tier": {"admin": {"read": ["*"]}}}}`). Login stays on master. Keep credentials in `.env`, use parameterized queries, and give the second database account only the permissions it needs. Step by step: [adding a database](database.md#adding-a-database-end-to-end).

</details>

<details>
<summary><strong>Why is a config value from `.env` being ignored?</strong></summary>

Atom only loads environment overrides whose names start with `config_` and match a configuration variable. Matching is case-insensitive for Windows compatibility, although lowercase `config_*` is the canonical style. Environment values are parsed according to the original value's type.

Check the common causes:

- the variable name has a typo or incorrect capitalization;
- `.env` is not in the process working directory or is not available inside the container;
- lists and dictionaries are not valid JSON;
- the process was not restarted after the change;
- `config_extend.py` overrides the value later during startup.

For example:

```dotenv
config_is_user_delete=true
config_cors_allow_origins=["https://app.example.com"]
```

Booleans accept case-insensitive `true` and `false`; `1`/`0`, `yes`/`no`, and `on`/`off` are also accepted; structured values must use JSON with double-quoted strings. Never print secret values while debugging—confirm only whether they were loaded. See [config.md](config.md#how-config-is-loaded--overridden).

</details>

<details>
<summary><strong>A user reports a failed request: how do I find it?</strong></summary>

Every response carries an `x-request-id` header (a proxy's own `x-request-id` is kept when it is a plain 8-64 character token). The same id is in `log_api.request_id`, in the error line Atom prints (`400 Exception: invalid limit (request 3f2a9c1b7d4e6f80)`) and as the `request_id` tag in Sentry. A page can show it with its error message; then `SELECT * FROM log_api WHERE request_id = '<id>' AND created_at > now() - interval '1 day'` finds the row (the `created_at` index keeps it fast, so `request_id` needs no index of its own).
</details>

<details>
<summary><strong>Which URL should a load balancer or App Service health check call?</strong></summary>

`/health-ready`. It answers `200` only when every configured database (each Postgres, Redis, MSSQL and ClickHouse pool) responds to a trivial query within 2 seconds, checked at the same time, and `503 not ready: <kind>.<name> did not answer` otherwise, so traffic moves away from an instance that lost its database. It names pools only, never hosts or errors, keeps its answer for 5 seconds and is not written to `log_api`. `/health` answers `200` whenever the process runs: use it where only "is the app up" matters.
</details>

<details>
<summary><strong>Does Atom require Postgres, Redis, or every listed integration to start?</strong></summary>

No. Integrations are opt-in: if a connection URL or credential is unset, Atom leaves that client as `None` and continues starting. A bare installation can serve `/`, `/health`, `/info`, and other routes that do not depend on a missing service.

Features still require their backing service. Generic CRUD, authentication records, request logs, and the example WebSocket need Postgres. Shared caching and rate limits need Redis, while queues, blob storage, email, SMS, and AI features need their selected provider.

Custom routes should check the client they depend on and return a clear error when it is unavailable. See [about.md](about.md) for the component overview.

</details>

<details>
<summary><strong>What is the difference between `/public`, `/my`, and `/admin` CRUD?</strong></summary>

The prefixes represent data-access scope, not just route organization:

- `/public/object-*` is anonymous and limited to the tables in its schema's `control.tier.public.create` / `read` (closed unless listed; `/private` reads use `tier.private.read`, `/my` the `tier.my` lists).
- `/my/object-*` requires a user and scopes rows through `ownership_column = authenticated_user.id`. Read, update, and delete each validate `ownership_column` against their own configured allowlist; create always stamps `created_by_id`.
- `/admin/object-*` can operate on any row of the tables in the schema's `control.tier.admin` lists (`create`, `read`, `update`, `delete`; Atom's master: `["*"]`, every table), for users granted the route's id.

Use `/my` for normal user-owned product data and `/admin` only for trusted operations. Do not expose a table publicly merely to avoid ownership configuration; add an ownership column and use the `my` tier instead.

The client chooses only an allowed ownership relationship, such as `assigned_to_id`; it never supplies the ownership user ID. The server takes that ID from the verified token and verifies that the selected column exists on the table.

For endpoint-by-endpoint curl examples, filter options, and relation details across all four tiers, see **[crud.md](crud.md)**.

</details>

<details>
<summary><strong>How do filtering, sorting, and pagination work on object reads?</strong></summary>

Pass `table`, `filter`, `order`, `limit`, and `page` to an object-read endpoint. Filters are a list of conditions; separate list items are combined with `AND`, while `OR` can appear inside a condition:

```text
GET /my/object-read?table=test&filter=["type = 1","title ilike %atom%"]&order=id desc&limit=20
```

The response contains `obj_list` and `after`: send that `after` for the next page, until it is `null` (Atom reads one extra row to know, never a count; [Paging](crud.md#paging)). The limit is capped by `config_sql_read_limit_max`.

Table and column names are validated against the live schema, and filter values are parameter-bound. Supported operators include comparisons, ranges, text matching, arrays, and JSON operations. See [Reading Objects](crud.md) for encoding and examples.

</details>

<details>
<summary><strong>How do I include related rows without creating an N+1 query problem?</strong></summary>

Use the `relation` parameter on object reads. A relation describes the local key, related table, and foreign key; Atom collects the relevant IDs and fetches related rows in a batched query instead of issuing one query per result.

Relation result size is capped by `config_sql_read_relation_fetch_limit_max`. On public reads, the related table must also be present in the public read allow-list, so a relation cannot bypass table access rules.

Keep relation payloads focused and select only the columns the client needs. For deeply nested or domain-specific projections, a custom endpoint and purpose-built query may be clearer and more efficient. See [Reading Objects](crud.md) for the five-part syntax and examples.

</details>

<details>
<summary><strong>What does `mode=buffer` do, and when should I use it?</strong></summary>

The `/public/object-create`, `/my/object-create`, and `/admin/object-create` APIs accept `mode=now` or `mode=buffer`. The default, `mode=now`, inserts into PostgreSQL during the request and normally returns the created IDs. `mode=buffer` validates and serializes the objects, then keeps them temporarily in the API process's memory so multiple rows can be inserted as a batch:

```bash
curl -X POST "http://localhost:8000/my/object-create?table=test&mode=buffer" \
  -H "Authorization: Bearer <access_token>" \
  -H "Content-Type: application/json" \
  -d '{"title":"Buffered object","type":1}'
```

A successful response with `"message": "buffered"` means the row is accepted in memory but is **not yet committed or readable from PostgreSQL**. `"buffered released"` means that buffer group reached its limit and was inserted immediately.

Pending groups are flushed when they reach the table's buffer limit, approximately every 60 seconds, by `GET /admin/sync`, and during graceful shutdown. A table's entry in its schema's `control.table.buffer_limit` (Atom's `log_api`: `1000`) overrides the default of 100. Rows are grouped by table and column shape, so differently shaped objects can reach their limits independently.

Use buffering for high-volume, low-urgency records where delayed visibility and possible loss during a crash or forced shutdown are acceptable. Use `mode=now` when the caller needs the inserted ID, must read the row immediately, or requires database persistence before success is returned.

`mode=buffer` is process-local batching, not a durable queue. For broker-backed asynchronous work, use the supported `broker` parameter and keep queued creates on their default `mode=now`; combining `queue` with `mode=buffer` can leave records only in consumer memory. See [PostgreSQL Buffers](database.md) and [Object Queues](queue.md#queue-versus-modebuffer).

</details>

<details>
<summary><strong>How should I add custom code without making future updates painful?</strong></summary>

Keep project-specific changes outside framework-managed files:

- Put configuration overrides in `config_extend.py`.
- Put new `func_*` logic with unique names in `function_extend/custom_<your>.py`.
- Add endpoints in a new `router_extend/<name>.py` containing an `APIRouter`.
- Add standalone consumers and jobs under `script_extend/`.

Register every custom route in `config_api`; use `"auth": []` for an intentionally public route, then add role checks, caching, or rate limiting as needed. `sync.py` overwrites core files and the shipped documentation, but preserves `*_extend/` folders, `config_extend.py`, and `.env`.

If you are fixing Atom itself for everyone, edit the core source and submit a pull request instead. See [extend.md](extend.md).

</details>

<details>
<summary><strong>How do I start Atom with a read-only PostgreSQL URL?</strong></summary>

Enable Atom's global read-only mode and use read-only database credentials as the primary connection:

```dotenv
config_postgres_url_master=postgresql://readonly_user:password@host:5432/database
config_is_read_only=true
```

When read-only mode is enabled, Atom:

- configures the primary and named asyncpg pools with `default_transaction_read_only=on`;
- skips PostgreSQL schema initialization, regardless of `config_is_postgres_schema_init`;
- does not start the periodic PostgreSQL buffer-flush task;
- does not buffer request records into `log_api`; and
- skips final primary and API-log buffer flushes during shutdown.

Read routes continue to work normally. Write-capable routes remain registered, including generic CRUD, OTP generation, first-login user creation, message read-marking, blob metadata operations, the WebSocket example, and the admin write-query runner. If one is called, PostgreSQL rejects its write because every transaction on Atom's pools is read-only.

Use an actual read-only PostgreSQL role as well. `config_is_read_only` prevents Atom's expected lifecycle writes and makes its pools read-only, while database permissions provide an independent enforcement boundary for custom code, separately configured clients, workers, and scripts.

The setting only controls PostgreSQL activity created through the pools initialized by `main.py`. It does not disable writes to Redis, MongoDB, object storage, queues, local files, or independent PostgreSQL connections opened by standalone workers and scripts. Do not run write consumers, ingestion scripts, or deletion workers as part of a read-only deployment.

Use the read-only URL as `config_postgres_url_master`, rather than configuring only another name such as `config_postgres_url_read`: startup builds the schema and authorization caches from `master`. Other names are for explicitly selected read endpoints.

</details>

<details>
<summary><strong>How do I select a database pool or read-replica using `?connection=`?</strong></summary>

Atom supports connecting to multiple PostgreSQL connection pools or read-replicas configured via environment variables (`config_postgres_url_<name>`).

Routes flagged `"is_connection_param": True` in `config_api` accept the optional **`?connection=<name>`** query parameter (one rule: every route that takes a `table`, reads and writes, under `/public`, `/private`, `/my` and `/admin`, checked against that database's `control` lists; and the Postgres tools, the write runner included, checked by permission id).

**How it works:** the middleware picks the pool once per request and sets it on `request.state`; routes just use it:

```python
res = await app_state.func_postgres_read(client_postgres=request.state.client_postgres, cache_postgres_schema=request.state.cache_postgres_schema, ...)
```

- No `connection` means master: `client_postgres_dict["master"]`.
- `?connection=read_india` on a flagged route uses `client_postgres_dict["read_india"]`.
- An unknown name returns `404 connection '<name>' not found`.
- Routes without the flag reject `?connection=` with `400 connection not allowed on this route`; they always use master.
- User, role and OTP checks and the user routes (`/my/profile`, `/private/user-read` included) always use master and take no `connection`.
- The table routes check that database's own `control`, never master's: a replica needs `config_postgres_schema_<name>` with the lists each group reads there (`{"control": {"tier": {"public": {"read": ["product"]}, "admin": {"read": ["*"]}}}}`); without one, every table route answers 403. Mark-as-read is written to the database it read from ([database.md](database.md#read-replicas-and-other-databases-closed-until-their-schema-opens-them)).
- `/my/api-usage` always reads the log database (`config_postgres_db_log_api`, master by default).

Example API calls:
```bash
curl "http://localhost:8000/my/object-read?connection=read&table=task" \
  -H "Authorization: Bearer <access-token>"
```
```bash
curl "http://localhost:8000/public/object-read?connection=read_india&table=products&limit=20"
```

</details>

<details>
<summary><strong>Will automatic schema initialization delete or alter existing database objects?</strong></summary>

It can alter, never drop data. When `config_is_postgres_schema_init = True`, startup compares each `config_postgres_schema_<name>` with its database and applies the configured tables, columns, constraints, indexes, extensions and triggers: it adds what is missing, changes a column's type (`USING col::type`), `NOT NULL` and default to match, rebuilds a `generated` column whose expression changed, and removes the indexes, checks, unique constraints and triggers it made that the schema no longer lists. It never drops a table or a plain column, and never touches a table that is not in the schema.

To make schema changes a deliberate step instead, set `config_is_postgres_schema_init = False`: startup then only compares and stops if the database differs, and `venv/bin/python -m script.postgres_schema_plan --apply` runs the changes. Review those controls carefully before pointing Atom at an existing or production database. Back up the database, test schema changes on a copy, and use a database account with appropriately limited privileges. For a safe column rename, set the column's `old_name` key instead of removing one name and adding another. See [config.md](config.md#control).

</details>

<details>
<summary><strong>Can I run multiple API workers or multiple Atom instances?</strong></summary>

Yes, but in-memory state is local to each process. Response caches, rate-limit counters, and buffered writes are not automatically shared between workers.

Use Redis modes for response caching and rate limiting when behavior must be consistent across instances. Use a configured external queue and separate consumers for durable background work. Graceful shutdown is especially important because each process performs a final flush of its own write buffer.

Run schema initialization in a controlled deployment phase when possible rather than letting many new instances race to change the schema simultaneously. Postgres remains the shared source of truth, while Redis or another external system coordinates the features that must be shared.

</details>

<details>
<summary><strong>Is the built-in `/my/message-socket` WebSocket ready for production use?</strong></summary>

It is a live chat over the `message` table for a single worker: token sent as the first message, sender taken from the token, per-connection rate limit, size limit, and a cap on connections per user. It is off by default (`is_active: True` turns it on). It does not deliver across workers or servers, recheck deactivated or deleted users during a connection, or provide rooms and delivery receipts; offline users read messages through `/my/message-inbox` and `/my/message-thread`. See [messaging](messaging.md#live-chat-mymessage-socket-websocket). Its `config_api` entry accepts only `id` and `is_active`.

</details>

<details>
<summary><strong>Why does Atom fail during startup after I change configuration or a table definition?</strong></summary>

Startup intentionally validates configuration before serving traffic. It rejects duplicate API IDs, unknown `config_api` keys or modes, invalid table definitions, duplicate/reserved column names, incompatible index types, unsafe schema-control combinations, and other inconsistent settings.

Read the first startup exception rather than the later shutdown noise. Check recent edits in `config_extend.py`, `config_api`, and `config_postgres_schema_master`, then compare them with [config.md](config.md). Common mistakes include a key removed in a recent Atom version (the message names its replacement), a `control` list naming a table that is not in the schema, referencing a nonexistent index column, using malformed JSON in `.env`, or registering a policy path that does not match a route.

</details>

<details>
<summary><strong>What should I change before deploying Atom publicly?</strong></summary>

At minimum:

- Configure strong secrets for `config_token_secret_key`, `config_root_user_password`, and `config_login_password`.
- Ensure `config_is_prod = True` (FastAPI debug mode disabled).
- Restrict CORS origins and review every public table allow-list.
- Use short, intentional token lifetimes and realtime checks for destructive admin operations.
- Rate-limit authentication, OTP, upload, write, and costly integration routes.
- Use TLS at the proxy/load balancer and keep secrets in the deployment environment.
- Configure monitoring, database backups, graceful shutdown, and durable handling for failed jobs.

Also review automatic schema controls and remove or protect example data/routes you do not need. Work through the full [production hardening checklist](security.md#production-hardening-checklist) before exposing the service.

</details>

<details>
<summary><strong>How can a user see their API usage?</strong></summary>

Call `GET /my/api-usage?days=30` with the user's bearer token. It always reads the log database (`config_postgres_db_log_api`, master by default). The required `days` parameter defines the reporting window, and the response groups the authenticated user's `log_api` records by API (`api_id` and its path, `api`) with a request count for each. This can support an account dashboard or basic usage troubleshooting.

Because request logs are buffered, the newest calls may not appear until the buffer is flushed. Treat this as operational usage information rather than a billing-grade meter: define explicit retention, aggregation, timezone, and idempotency rules before using it for quotas or invoices. For platform-wide reporting, query `log_api` through an authorized admin workflow or export it to your observability system.

</details>

<details>
<summary><strong>Can I use Atom in a commercial project, and how can I contribute?</strong></summary>

Atom is released under the [MIT License](../LICENSE), which permits commercial use, modification, distribution, and private use subject to the license's notice requirements. Review the license itself for the authoritative terms.

For project-specific behavior, prefer extension files and custom routers so your work remains easy to maintain. For changes that improve Atom generally, open an issue describing the problem or submit a focused pull request. Keep route handlers thin, place reusable logic in functions, preserve the standard `{"status": 1, "message": ...}` response shape, update relevant documentation, and include a reproducible verification path. See [Development Guidelines](#how-do-i-add-a-new-api-development-guidelines).

</details>

---

📚 [Back to README](../README.md)
