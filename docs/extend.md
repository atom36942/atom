# 🧩 Extending Atom

Atom is opinionated but not closed. You extend it **without editing core files**, so you can pull framework updates (via `sync.py`) at any time without losing your work.

## The Golden Rule

Atom owns all contents of `docs/`, `router/`, `function/`, `script/`, `static/`, and `files/`, plus `config.py` and selected core files. Sync replaces these folders completely, removing local-only files even on the first run. Keep your work in separate extension paths:

| Atom path | Developer path | Purpose |
|-----------|----------------|---------|
| `config.py` | `config_extend.py` | Configuration overrides |
| `router/` | `router_extend/` | Custom API endpoints |
| `function/` | `function_extend/` | Custom `func_*` business logic |
| `script/` | `script_extend/` | Standalone workers and jobs |
| `static/` | `static_extend/` | Web assets, served at `/static/<name>` together with Atom's `static/` |
| `docs/` | `docs_extend/` | Project documentation |
| `tests/` (Atom's, not synced) | `tests_extend/` | Project tests (`venv/bin/python -m script.check` runs them with ruff) |
| `files/` | `files_extend/` | Anything extra: constants and reusable `param_specs`, sample JSON, AI prompts and contexts, templates, seed CSVs |

One rule: Atom owns every unsuffixed folder and sync fully replaces it, deleting any other file inside; the project owns every `<name>_extend` folder. A file with the same path in `static/` and `static_extend/`, or two pages with one name (`<name>.html` and `<name>/index.html`, in either folder), stops startup, so a project cannot shadow an Atom page and every name means one page. Names compare ignoring case (`logo.png` and `Logo.png` clash), so a project behaves the same on Linux, macOS and Windows; hidden OS files (`.DS_Store`, `Thumbs.db`, `desktop.ini`) are ignored.

Every file in `static/` and `static_extend/`, of any type and at any depth, is served at `/static/<path>`: `static_extend/logo.png` is `/static/logo.png`. `/static_extend/...` is not a URL, and no `.env` setting is needed. Restart the app after creating `static_extend/` for the first time; new files in an existing folder are served right away. Each top-level `.html` file there, and each top-level folder with an `index.html` (a page split into several files), opens by name at `/page/<name>` and gets a row on the home page at `/`, whatever the name (lowercase `a-z`, `0-9`, `-`, `_` keeps URLs clean); nested files and other file types are never pages but stay at `/static/...`; a folder page links its own files absolutely (`/static/<name>/js/app.js`), because relative links would resolve under `/page/`. A page has no sub-paths: put state such as a tab in the query (`/page/<name>?tab=overview`) and read it in the page's JS.

Sync creates each missing `_extend` folder locally with a short `readme.md` (`tests_extend/` also gets an `__init__.py`), a starter `config_extend.py` and a commented `.env`; it never modifies existing files. Git commits a folder only once it holds a file. `.env` is also preserved.

`files_extend/` holds anything extra the project needs. Python modules there are imported as `files_extend.<module>`; other files are opened by path from the project root, where Atom runs:

```python
# files_extend/specs.py
ORDER_ID = [{"name": "order_id", "type": "int", "required": True}]

# router_extend/order.py (inside a route)
from files_extend.specs import ORDER_ID
oq = await app_state.func_request_param_read(request=request, mode="query", param_specs=ORDER_ID, strict=True, reject_unknown=True)
```

Imported `param_specs`, alone or combined (`param_specs=ORDER_ID + [{...}]`), appear in the API docs (`/openapi.json`) like inline ones, as long as they are plain lists and dicts.

```python
# function_extend/summary.py
import json
from pathlib import Path

def func_summary_prompt() -> str:
    return Path("files_extend/prompts/summary.txt").read_text()

def func_sample_orders() -> list:
    return json.loads(Path("files_extend/sample/orders.json").read_text())
```

For a project's own Redis, add `config_redis_url_<name>` to `.env` and use `request.app.state.client_redis_dict["<name>"]`; see [redis.md](redis.md#project-redis-connections).

Files in `files_extend/` are committed and included in the Docker image. Runtime output such as uploads and exports belongs in `tmp/` or blob storage, not `files_extend/`; keep secrets in `.env`.

Configuration extensions are loaded after the defaults in `main.py`:

```python
config_modules = [config] + ([importlib.import_module("config_extend")] if importlib.util.find_spec("config_extend") else [])
config_values = {key: value for module in config_modules for key, value in vars(module).items() if key.startswith("config_")}
```

`config_extend.py` is read after `config.py`, so its `config_*` values override the defaults. Only `config_*` names are taken from it: functions defined there are ignored, so they cannot replace core functions. It is kept out of the sync list. The `function` package discovers both Atom functions and modules directly inside the optional `function_extend/` folder; no `__init__.py` is required there.

## Reuse what Atom provides

Before writing a helper, client or pool, check what Atom already has. Databases come from `.env`, any number per type: each line `config_<db>_url_<name>=<url>` (`config_postgres_url_master`, `config_postgres_url_reports`, `config_mssql_url_master`, ...) fills `config_<db>_url_dict` in `config.py`, and Atom opens one pool per entry at startup in `app.state.client_postgres_dict["<name>"]`, `client_mssql_dict["<name>"]`, `client_redis_dict["<name>"]` or `client_clickhouse_dict["<name>"]` (`master` is the default), and closes it at shutdown. Adding a database is one `.env` line, no code. Atom also creates `client_s3`, `client_ses`, `client_openai`, `client_gemini`, `client_http` and the rest. Routes and functions use them; they never open a second pool or SDK client. Atom's `func_*` helpers cover request params, errors, table CRUD, SQL runners, CSV export and import, file storage, email and SMS, queues and background tasks; [backend.md](backend.md) lists them under "Reuse Atom". When something is missing, write a project `func_<feature>_*` or propose it for Atom.

Data users can change from a page (an option list, a setting) belongs in the database, never in a tracked file, which a deploy or `git pull` would silently replace: a setting is one row in Atom's `config` table (`key`, jsonb `value`), other data gets its own table in `config_postgres_schema_master`. Option lists: lists developers change go in `config_options`; lists users change from a page go in a table the project designs, written only through the feature's own routes (the table is in no `create`, `update` or `delete` list of `control.tier.my`).

### Claude

With `config_anthropic_key` in `.env`, Atom opens `app_state.client_anthropic` (the official SDK's async client). `func_anthropic_json` sends a prompt and returns JSON that always matches the schema you pass; a feature's own `func_<feature>_*` calls it. Example: read a resume PDF into fields.

```python
# function_extend/resume.py
import base64
from function.ai import func_anthropic_json

RESUME_SCHEMA = {"type": "object", "additionalProperties": False, "required": ["name", "email", "skills", "years_experience"],
                 "properties": {"name": {"type": "string"}, "email": {"type": "string"}, "skills": {"type": "array", "items": {"type": "string"}}, "years_experience": {"type": "integer"}}}

async def func_resume_read(*, client_anthropic, pdf: bytes) -> dict:
    content = [{"type": "document", "source": {"type": "base64", "media_type": "application/pdf", "data": base64.standard_b64encode(pdf).decode()}},
               {"type": "text", "text": "Extract the candidate's details from this resume."}]
    return await func_anthropic_json(client_anthropic=client_anthropic, content=content, schema=RESUME_SCHEMA)
```

The default model is Claude Opus 5.5 (`claude-opus-5-5`); pass `model=` for another (`claude-haiku-5-5` for high-volume, simple extraction). A request Claude declines is rerun on Anthropic's fallback model; if that declines too, the result is `{}`. For anything beyond JSON (chat, streaming, tools), call `client_anthropic` directly.

## Project clients: `func_extend_client`

Atom opens its own clients from one registry (`func_client_registry` in `function/clients.py`): each client is defined once as `name: (open, close)`. A project adds its own clients the same way, without touching `main.py`: define `func_extend_client(*, app_state)` (sync) in any `function_extend/` module and return more entries.

```python
# function_extend/clients_extend.py
def func_extend_client(*, app_state):
    return {"client_example": (lambda: func_clients_extend_example_open(app_state=app_state), lambda c: c.close())}

def func_clients_extend_example_open(*, app_state):
    if not app_state.config_example_key: return None    # settings empty: no client, its package never imported
    from example_sdk import ExampleClient
    return ExampleClient(api_key=app_state.config_example_key)

# any route or function
example = app_state.client_example
```

- **open** takes nothing and returns the client, or `None` when its settings are empty; it may be sync or async. Import the SDK inside it, so a project that leaves the settings empty never loads it. Its package goes under `# extend` in `requirements.txt`, its settings in `config_extend.py`.
- **close** takes the client and may be sync or async; `None` when there is nothing to close.
- Names start with `client_` and are not Atom's (startup stops otherwise). Each becomes `app_state.client_<name>`, `None` when not configured.
- All clients, Atom's and the project's, open at once at startup, before the schema and caches. When one fails, the ones that opened are closed and startup stops with its error. At shutdown each is closed, the project's first, after `func_extend_shutdown`; one failing to close is printed and the others still close.
- An open runs before Atom's clients exist, so it uses only settings. A client built from Atom's clients (a pool on `client_postgres_dict`, say) goes in `func_extend`.

## Startup and shutdown: `func_extend`

`main.py` is Atom's. To load data once at startup (or build something from Atom's clients), define `func_extend` in any `function_extend/` module; Atom calls it after its own clients and caches are ready and stores the return value, whatever it is, in `app.state.extend` (`None` when `func_extend` is not defined). `func_extend_shutdown` runs on shutdown before Atom closes its clients, so it can still use them. Both are optional, take `app_state`, and may be sync or async.

```python
# function_extend/extend.py
async def func_extend(*, app_state):
    return {"stripe": StripeClient(api_key=app_state.config_stripe_key), "plans": await func_plans_load(app_state=app_state)}

async def func_extend_shutdown(*, app_state):
    await app_state.extend["stripe"].close()

# router_extend/billing.py (inside a route)
plans = app_state.extend["plans"]
```

An error in `func_extend` stops startup. An error in `func_extend_shutdown` is printed and Atom's own shutdown continues. With several workers, each worker runs both once. Restart the app to rebuild `extend`; `/admin/sync` does not touch it.

## Extend Atom's dictionaries

`config.py` has four dictionary settings a project extends: `config_options`, `config_users_role_label`, `config_postgres_schema_master` and `config_api`. Define each one you change once in `config_extend.py`; `main.py` uses that value in place of Atom's and does not merge for you, so start from Atom's value and add or override keys:

- spread Atom's base at the top level only: `{**base_config_x, "key": value}`. To change one of Atom's keys, write that key's whole value (copy from `config.py` what you keep); never spread a nested base like `**base_config_x["users"]`, so every override shows its full value in one place;
- `config_postgres_schema_master` is the one exception, because its tables and control lists sit further down: `{**base_config_postgres_schema_master, "table": {**base_config_postgres_schema_master["table"], "task": {"column": [...]}}, "control": {**base_config_postgres_schema_master["control"], "tier": {**base_config_postgres_schema_master["control"]["tier"], "my": {**base_config_postgres_schema_master["control"]["tier"]["my"], "read": [*base_config_postgres_schema_master["control"]["tier"]["my"]["read"], "task"]}}}}`; an Atom list changed is written whole: `"public": {"create": [], "read": []}`.

Keep Atom's keys when you extend: a dict defined from scratch replaces Atom's completely. For three of them startup checks it: if `config_api`, `config_postgres_schema_master` or `config_users_role_label` in `config_extend.py` is missing any of Atom's routes, Postgres setup (tables, `control` keys and extensions, SQL entries) or role codes, it stops and names them. Changing their values (a route's policy, a table's columns) is fine; how you write the dict (`**base`, a copy) doesn't matter.

Lay the file out in three sections: `# base` (imports of Atom's values, `from config import config_api as base_config_api`), `# atom` (every setting Atom's `config.py` defines: its dicts, each starting from its base, and plain overrides such as `config_root_html_path`) and `# extend` (settings only your project has, such as `config_schedule_script_<script>`). A name in Atom's `config.py` goes in `# atom`, any other in `# extend`. When `config_extend.py` is missing, sync creates it in this layout, with `config_users_role_label`, `config_postgres_schema_master` and `config_api` already defined from their bases and commented examples; add other Atom dicts to `# base` and `# atom` the same way.

```python
# config_extend.py
from config import config_users_role_label as base_config_users_role_label
from config import config_api as base_config_api
from config import config_postgres_schema_master as base_config_postgres_schema_master

# 1. Label the project's roles.
config_users_role_label = {**base_config_users_role_label, 10: "Editor", 11: "Viewer"}

# 2. Add a route policy and turn off a core route (its whole policy, with is_active added).
config_api = {
    **base_config_api,
    "/custom/hello": {"id": 200, "auth": []},
    "/my/object-read": {"id": 26, "auth": ["jwt"], "is_connection_param": True, "is_active": False},
}

# 3. Add a table (labels on its columns, its access in control), and a column to Atom's users table (Atom's columns plus yours).
config_postgres_schema_master = {
    **base_config_postgres_schema_master,
    "table": {
        **base_config_postgres_schema_master["table"],
        "task": {"column": [
            {"name": "id", "datatype": "bigint", "identity": "always", "is_primary_key": True},
            {"name": "created_by_id", "datatype": "bigint", "index": ["btree(created_by_id,id)"]},
            {"name": "title", "datatype": "text"},
            {"name": "status", "datatype": "smallint", "default": 1, "allowed_values": [1, 2, 3], "int_mapping": {1: "To Do", 2: "In Progress", 3: "Done"}},
            {"name": "priority", "datatype": "smallint", "int_mapping": {1: "Low", 2: "Medium", 3: "High"}},
        ]},
        "users": {"column": [*base_config_postgres_schema_master["table"]["users"]["column"], {"name": "department", "datatype": "text"}]},
    },
    "control": {
        **base_config_postgres_schema_master["control"],
        "tier": {
            **base_config_postgres_schema_master["control"]["tier"],
            "private": {"read": [*base_config_postgres_schema_master["control"]["tier"]["private"]["read"], "task"]},
            "my": {**base_config_postgres_schema_master["control"]["tier"]["my"], **{action: [*base_config_postgres_schema_master["control"]["tier"]["my"][action], "task"] for action in ("create", "read", "update", "delete")}},
        },
    },
}
```

These examples are alternatives to existing definitions: merge the snippets into your current dictionaries rather than assigning the same configuration name again later. Choose an unused API ID. The custom route policy needs a matching router, as shown below. `int_mapping` provides labels; it does not change role permissions or validate database values (`allowed_values` does).

### What startup checks in `config_extend.py`

Three variables are checked, and only when `config_extend.py` defines them:

| Variable | Checked | Startup stops when |
|---|---|---|
| `config_api` | every route Atom defines is still a key | an Atom route is missing (e.g. `/health`) |
| `config_postgres_schema_master` | Atom's parts (`table`, `control`, `sql`) and, inside each, every table, `control` part and key (switches, numbers, guards, tier lists), name in `control.global.extension` and SQL entry Atom defines | any of them is missing (e.g. `table.users`, `control.tier.my.read.message`, `control.global.extension.pg_trgm`); a table moved to another database's `config_postgres_schema_<name>` (`log_api` for a log database) counts as kept. What an admin list holds is not checked, and the admin lists (`["*"]` in Atom's) may be narrowed |
| `config_users_role_label` | Atom's role codes are still there | code `1` is missing |

Values are not checked: change a route's policy, a table's columns or access, or a label, and add your own routes, tables, roles and labels, freely. What counts as Atom's is read from `config.py` on every start, so entries Atom adds later are covered without changing the check. How the dict is written does not matter either: `{**base_config_api, ...}` or a copy both pass. The message names the missing entries and the fix, for example `config_extend.py: config_postgres_schema_master drops 3 of Atom's entries (table.users, control.tier.my.read.message, control.global.extension.pg_trgm); fix: {**base_config_postgres_schema_master, "table": {**base_config_postgres_schema_master["table"], ...}}`.

Not checked: `config_options` and any `config_*` the project adds; a missing key there only removes that option.

One more check covers the whole file: a base imported under a name starting with `config_` (`config_api_base = ...` instead of `base_config_api`) stops startup, because every `config_*` name is read as a setting.

The final settings, whichever file set them, also go through Atom's general startup checks (route policies, database URLs, limits); see [config.md](config.md).

### Override one of Atom's keys

Dictionary unpacking (`**base`) copies Atom's entries into the new dictionary; a later duplicate key replaces Atom's value. Write that key's whole value, as in the `/my/object-read` entry above: start from the value in `config.py`, keep what you need and change the rest. For a route, include its `id` and `auth`. This changes policy, not the route handler.

### Replace or modify a core table's columns

`**base_config_postgres_schema_master["table"]` copies only the table map: Atom's tables and column lists are shared with `config.py`, so never change them in place (`config_postgres_schema_master["table"]["users"]["column"].append(...)` would change Atom's own list). Give the table a new object instead, keeping its other keys:

```python
# Add columns: Atom's users columns plus yours, so later Atom columns are still inherited.
"users": {"column": [*base_config_postgres_schema_master["table"]["users"]["column"], {"name": "department", "datatype": "text"}]},

# Change a column: copy the list with that column replaced.
"users": {"column": [{**column, "datatype": "varchar(200)"} if column["name"] == "job_title" else column for column in base_config_postgres_schema_master["table"]["users"]["column"]]},

# Change access: in control, keep the rest of Atom's lists.
"control": {**base_config_postgres_schema_master["control"], "tier": {**base_config_postgres_schema_master["control"]["tier"], "public": {"create": [], "read": []}}},
```

Writing the complete column list by hand also works, but then you maintain every column Atom's authentication and other features need. Do not add a column name that already exists; change its definition instead. These settings only describe the schema; PostgreSQL changes happen during schema initialization when enabled. Review schema changes before applying them to existing data.

## Complete flow: config → router → function

For a custom endpoint, create these three files in order. This example adds `GET /custom/hello`, which returns a greeting. Finish all three steps before restarting Atom.

## 1. Add `config_extend.py`

Create this optional file in the project root. Merge the default route configuration so existing endpoints keep their policies:

```python
# config_extend.py
from config import config_api as base_config_api

config_custom_greeting = "Hello"
config_api = {
    **base_config_api,
    "/custom/hello": {"id": 200, "auth": []},
}
```

Choose an unused API ID. The `config_api` entry defines the endpoint's auth, roles, rate limits, and caching; it does not create the endpoint. This example is public. Set `auth` to `["jwt"]` for a route that needs a login (`["api_key"]` or `["jwt", "api_key"]` for API keys), and configure role checks as needed.

Only `config_*` names from this file are loaded. They override defaults from `config.py` and are available through `request.app.state`. Use `.env` for secrets and connection strings; see the [configuration guide](config.md).

## 2. Add the router file

Create a uniquely named Python file directly in `router_extend/`, with a module-level `router = APIRouter()`:

```python
# router_extend/custom_greeting.py
from fastapi import APIRouter, Request

router = APIRouter()

@router.get("/custom/hello")
async def func_api_custom_hello(*, request: Request):
    app_state = request.app.state
    name = request.query_params.get("name", "World")
    message = await app_state.func_custom_greeting(
        name=name,
        greeting=app_state.config_custom_greeting,
    )
    return {"status": 1, "message": message}
```

Use the same path in the router and `config_api`. Keep request handling in the router and business logic in `function_extend/`. Atom discovers router files automatically; no edits to `main.py` are needed. Files beginning with `_` or `.` are skipped. Extension routers load alphabetically after all core routers. Keep route paths unique; extensions do not replace existing core routes.

## 3. Add the function file

Create a uniquely named Python file directly in `function_extend/`:

```python
# function_extend/custom_greeting.py
async def func_custom_greeting(*, name: str, greeting: str):
    return f"{greeting}, {name}!"
```

Atom automatically exports functions defined in these modules whose names start with `func_`, then registers them on `app.state`. The router calls `request.app.state.func_custom_greeting`; no edits to Atom's loader are needed.

The loader imports modules alphabetically. Files beginning with `_` and nested packages are not auto-loaded. Imported helpers are not exported a second time. Duplicate function names defined in different modules stop startup with an error naming both files, so use unique `func_*` names.

Inside a function module, import shared helpers from their defining module (for example, `from function.request import func_query_bool_parse`), rather than from `function`, whose exports are still being assembled during loading. Keep module dependencies acyclic.

### Restart and verify

Restart Atom after creating the three files:

```bash
venv/bin/uvicorn main:app --reload
```

Call the endpoint:

```bash
curl "http://localhost:8000/custom/hello?name=Atom"
```

Expected response:

```json
{"status": 1, "message": "Hello, Atom!"}
```

At runtime, Atom loads configuration and functions onto `app.state`, mounts the router, applies the route policy to the request, and runs the router handler. The handler reads the request, calls the business function, and returns the response. You can also inspect the endpoint in the API console at `/`.

## Migrating existing custom files

Before the first sync with this layout, move custom functions, routers, scripts, and docs out of Atom folders into their matching `*_extend/` folders. Update imports and worker commands to use the new paths. Keep `config_extend.py` in the project root. Restart and verify your endpoints before syncing. Files left inside Atom folders will be replaced or removed.

See the [sync guide](sync.md) for update behavior and recovery.

## 4. Add or change database tables

Tables are declared as data in `config.py` under `config_postgres_schema_master["table"]` and created automatically on startup when `config_is_postgres_schema_init = True`. Each table is `{"column": [...]}`; who may use it through Atom's object routes is in the schema's `control` (closed unless listed, [config.md](config.md#control)). To add your own table without editing `config.py`, extend the structure in `config_extend.py`:

```python
# config_extend.py
from config import config_postgres_schema_master as base_config_postgres_schema_master

config_postgres_schema_master = {
**base_config_postgres_schema_master,
"table": {
**base_config_postgres_schema_master["table"],
"product": {"column": [
    {"name": "id", "datatype": "bigint", "identity": "always", "is_primary_key": True},
    {"name": "created_at", "datatype": "timestamptz", "default": "now()", "index": ["btree(created_at)"]},
    {"name": "created_by_id", "datatype": "bigint", "index": ["btree(created_by_id,id)"]},
    {"name": "title", "datatype": "text", "is_not_null": True, "index": ["gin_trgm(title)"]},
    {"name": "price", "datatype": "numeric(10,2)"},
]},
},
"control": {
**base_config_postgres_schema_master["control"],
"tier": {
**base_config_postgres_schema_master["control"]["tier"],
"private": {"read": [*base_config_postgres_schema_master["control"]["tier"]["private"]["read"], "product"]},
"my": {**base_config_postgres_schema_master["control"]["tier"]["my"], **{action: [*base_config_postgres_schema_master["control"]["tier"]["my"][action], "product"] for action in ("create", "read", "update", "delete")}},
},
},
}
```

**Another database** gets its own schema with the same name as its URL (`config_postgres_url_telematics` in `.env`): `config_postgres_schema_telematics = {"table": {...}, "control": {"global": {"extension": [...]}, "tier": {"admin": {"read": ["*"]}}}, "sql": {...}}` in `config_extend.py`, applied to that database at startup, after master. It holds only the project's tables (nothing of Atom's) and is written whole, its own `control` included: login and permissions stay on master, and its tables are open to `/public`, `/private`, `/my` and `/admin` only as that `control` lists them (no schema: closed to every table route) ([adding a database](database.md#adding-a-database-end-to-end)). `id` is optional on every table: give one when Atom's routes should update, delete or relation-fetch it; a table keyed by other columns (`is_primary_key` on each, e.g. `device` and `time`) is read with an `order` and created as usual. See [database.md](database.md#2-declarative-schema-management) and, for time-series, [timescaledb.md](timescaledb.md).

`config.py` holds Atom core tables; keep application tables in `config_extend.py`. Spreading the base keeps Atom's tables and leaves `config.py`'s own dictionaries unchanged (see [Replace or modify a core table's columns](#replace-or-modify-a-core-tables-columns) for Atom's tables).

Column specs support `identity`, `is_primary_key`, `is_not_null`, `default`, `generated`, `unique`, `check`, `allowed_values`, `regex` and `regex_message`, `index` (btree / gin / gist / gin_trgm / hnsw), array types, PostGIS geography, `old_name` (for renames), `int_mapping` (labels), `read_blocked`, `write_blocked` and `ownership` ([column keys](config.md#column-keys)); any other key stops startup. A table with a `created_by_id` column in the `control.tier.my` lists works with the generic `/my/object-*` ownership flow out of the box. Give the owner column an index on (owner, `id`), e.g. `"index": ["btree(created_by_id,id)"]` (and `btree(received_by_id,id)` etc. for other owner columns you read by): `/my/object-read` filters by owner and sorts by `id`, and without it Postgres scans the table, which gets slower as it grows (see [performance.md](performance.md#9-owner-index-and-json-encoding)).

## 5. Add background workers

New standalone processes go in `script_extend/` and are run as separate processes (they're not part of the API). Use them for queue consumers or batch jobs; they can load `config.py` and optional overrides from `config_extend.py`, and import from `function`, `function_extend` and `files_extend` (move helpers into `function_extend` when a script grows). Run them from the project root with `python3 -m script_extend.<worker_name>` so project imports are available. Scripts and docs are not auto-loaded by the API.

Every script has the same sections, in this order, so anyone can see at a glance how to run it, what it reads from outside, and what is fixed:

```python
# command: venv/bin/python -m script_extend.order_sync --dry-run

# info: Copies new orders to the warehouse database every minute.

# import
import argparse
import asyncio
import os
from dotenv import load_dotenv
from config import config_batch_item_limit                          # settings with a default in code come from config.py
from function import func_client_postgres

# config
load_dotenv(os.environ.get("ATOM_ENV_FILE", ".env"))                               # only what differs per machine, by its exact .env key
postgres_url_master = os.getenv("config_postgres_url_master")
postgres_url_warehouse = os.getenv("config_postgres_url_warehouse")

# setting
BATCH_SIZE = 500
POLL_INTERVAL_SEC = 60

# logic
def args_read():
    parser = argparse.ArgumentParser()
    parser.add_argument("--dry-run", action="store_true")          # command-line flags are read here, not in # config
    return parser.parse_args()

async def batch_fetch(*, pool, batch_size: int) -> list:
    ...

async def batch_copy(*, warehouse_url: str, rows: list, dry_run: bool) -> int:
    ...

async def main():
    args = args_read()
    pool = await func_client_postgres(dsn=postgres_url_master, min_size=1, max_size=2)
    try:
        while True:
            rows = await batch_fetch(pool=pool, batch_size=min(BATCH_SIZE, config_batch_item_limit))
            copied = await batch_copy(warehouse_url=postgres_url_warehouse, rows=rows, dry_run=args.dry_run)
            print(f"copied {copied}")
            await asyncio.sleep(POLL_INTERVAL_SEC)
    finally:
        await pool.close()

# main
if __name__ == "__main__":
    asyncio.run(main())
```

`# import` holds packages and project code, including settings that have a default in code (`from config import ...`); `# config` holds only what differs per machine, read from `.env` by its exact key (`load_dotenv(os.environ.get("ATOM_ENV_FILE", ".env"))`, then `os.getenv("<key>")`), and the script's `# script.<name>` section in `.env` lists the same keys (see [config.md](config.md#layout)); `# setting` holds values hard-coded in the file (UPPER_CASE). Command-line flags are read in `# logic` (an `args_read()` helper called by `main()`). Keep every section, even an empty one.

In `# logic`, write one small helper per step, named `noun_verb`, with keyword-only arguments; pass `# config` values in as arguments (`# setting` constants can be read directly). `main()` comes last and reads like a list of steps: read the config, open clients, call the helpers, close the clients in `finally`. Keep it short (Atom's own scripts keep it under 30 lines) and don't define functions inside it.

## Summary

| Goal | Do this |
|------|---------|
| Change a setting | Set it in `config_extend.py` |
| Add functions | New `function_extend/custom_<your>.py` with unique `func_*` names |
| Add an endpoint | New file in `router_extend/` + entry in `config_api` |
| Add a table | Extend `config_postgres_schema_master["table"]` in `config_extend.py` |
| Add a worker | New script in `script_extend/` |
| Enable a service | Set its `config_*_url` / key (in `.env` or `config_extend.py`) |
| Update Atom | See the separate [sync guide](sync.md) |

---

📚 [Back to README](../README.md)
