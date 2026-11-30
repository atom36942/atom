# Extending Atom
How a project adds its own settings, tables, routes, logic, clients and files without editing Atom's core, so `sync.py` can update it at any time. Where each kind of file goes: [AGENTS.md](../AGENTS.md) (project structure) and [backend.md](backend.md#where-code-goes).

## Loading
- `config_extend.py` is read after `config.py`; only its `config_*` names are taken (functions there are ignored). Sync never touches it.
- Every module directly in `function_extend/` is imported alphabetically after `function/` (no `__init__.py` needed; `_*.py` and subfolders are skipped); each `func_*` it defines is registered on `app_state`. A name defined twice, here or in Atom, stops startup naming both files. Inside a function module import helpers from their defining module (`from function.request import func_request_bool_parse`), never from the `function` package, which is still loading.
- Every file directly in `router_extend/` with a module-level `router = APIRouter()` is mounted after Atom's routers, alphabetically (`_*` and `.*` skipped). A path Atom already has is not replaced.
- `files_extend/`: Python modules import as `files_extend.<module>`; other files open by path from the project root (where Atom runs). Imported `param_specs` (plain lists and dicts, alone or `SPECS + [{...}]`) appear in `/openapi.json` like inline ones. Committed and in the Docker image; runtime output belongs in `tmp/` or blob storage.
- `static_extend/`: pages and files ([frontend.md](frontend.md)). A file at the same path in `static/` and `static_extend/`, or two pages with one name (`<name>.html` and `<name>/index.html`), stops startup; names compare ignoring case; `.DS_Store`, `Thumbs.db` and `desktop.ini` are ignored. Restart after creating the folder; new files in it are served at once.
- Sync creates each missing `*_extend` folder with a short `readme.md` (`tests_extend/` also gets `__init__.py`), a starter `config_extend.py` and a commented `.env`, and never changes existing ones.

## Extend Atom's dictionaries
`config_options`, `config_users_role_label`, `config_postgres_schema_master` and `config_api` are dicts a project extends. Define each one you change once, in the `# atom` section of `config_extend.py`, starting from Atom's value imported in `# base`; the value replaces Atom's, nothing is merged for you.

- Spread Atom's base at the top level only: `{**base_config_x, "key": value}`. To change one of Atom's keys write that key's whole value (copy from `config.py` what you keep); never spread a nested base, so every override shows its full value.
- `config_postgres_schema_master` goes one level deeper for its tables and `control` lists. Atom's lists and column lists are shared with `config.py`: never `.append` to them; build new ones (`[*base[...], "task"]`).
- A base imported under a `config_` name instead of `base_config_<name>` stops startup: every `config_*` name is read as a setting.

```python
# base
from config import config_users_role_label as base_config_users_role_label
from config import config_api as base_config_api
from config import config_postgres_schema_master as base_config_postgres_schema_master

# atom
config_users_role_label = {**base_config_users_role_label, 2: "User", 3: "Manager"}
config_api = {**base_config_api,
"GET /task/task-read": {"id": 200, "auth": ["jwt"], "user_check_role": {"mode": "token", "roles": [2, 3]}},
"GET /my/object-read": {"id": 26, "auth": ["jwt"], "is_connection_param": True, "is_active": False},    # an Atom route's whole policy, turned off
}
config_postgres_schema_master = {**base_config_postgres_schema_master,
"table": {**base_config_postgres_schema_master["table"],
"task": {"column": [
{"name": "id", "datatype": "bigint", "identity": "always", "is_primary_key": True},
{"name": "created_at", "datatype": "timestamptz", "default": "now()"},
{"name": "created_by_id", "datatype": "bigint", "index": ["btree(created_by_id,id)"]},
{"name": "updated_at", "datatype": "timestamptz"},
{"name": "updated_by_id", "datatype": "bigint"},
{"name": "title", "datatype": "text", "is_not_null": True, "index": ["gin_trgm(title)"]},
{"name": "status", "datatype": "smallint", "default": 1, "allowed_values": [1, 2, 3], "int_mapping": {1: "To Do", 2: "In Progress", 3: "Done"}, "index": ["btree(status,id)"]},
]},
"users": {"column": [*base_config_postgres_schema_master["table"]["users"]["column"], {"name": "department", "datatype": "text"}]},
},
"control": {**base_config_postgres_schema_master["control"], "tier": {**base_config_postgres_schema_master["control"]["tier"],
"private": {"read": [*base_config_postgres_schema_master["control"]["tier"]["private"]["read"], "task"]},
"my": {**base_config_postgres_schema_master["control"]["tier"]["my"], **{action: [*base_config_postgres_schema_master["control"]["tier"]["my"][action], "task"] for action in ("create", "read", "update", "delete")}},
}},
}
```

Change one of Atom's columns by copying the list with it replaced: `[{**column, "datatype": "varchar(200)"} if column["name"] == "job_title" else column for column in base_config_postgres_schema_master["table"]["users"]["column"]]`. Another database gets its own schema, written whole ([config.md](config.md#parts), [database.md](database.md)).

## What startup checks in config_extend.py
Only when `config_extend.py` defines them, and only that Atom's entries are still there; values may change and additions are free. What counts as Atom's is read from `config.py` on every start, so later Atom entries are covered.

| Setting | Startup stops when it drops |
|---|---|
| `config_api` | any of Atom's routes |
| `config_postgres_schema_master` | any of Atom's tables, `control` parts and keys, extensions or `sql` entries, or a table from Atom's `my`, `public` and `private` lists (a table moved to another database's schema counts as kept; the `admin` lists may be narrowed) |
| `config_users_role_label` | role `1` |

The message names what is missing and the fix (`config_extend.py: config_postgres_schema_master drops 1 of Atom's entries (table.users); fix: {**base_config_postgres_schema_master, ...}`). The merged settings then go through Atom's general checks ([config.md](config.md)).

## A route end to end
`GET /task/task-read`: the tasks of one status, a page at a time, for roles 2 and 3. The `config_api` entry and the table are in the example above.

```python
# router_extend/task.py
from fastapi import APIRouter
from fastapi import Request

router = APIRouter()

@router.get("/task/task-read")
async def func_api_task_task_read(*, request: Request):
    app_state = request.app.state
    oq = await app_state.func_request_param_read(request=request, mode="query", param_specs=[{"name": "status", "type": "int", "allowed": [1, 2, 3]}, {"name": "limit", "type": "int", "default": 50, "maximum": 200}, {"name": "after", "type": "str"}], strict=True, strict_types=True, reject_unknown=True)
    return {"status": 1, "message": await app_state.func_task_read(client_postgres=request.state.client_postgres, status=oq["status"], limit=oq["limit"], after=oq["after"])}
```

```python
# function_extend/task.py
from function.api import func_api_error

async def func_task_read(*, client_postgres, status: int | None, limit: int, after: str | None) -> dict:
    if not client_postgres: raise func_api_error(message="postgres client not initialized", status_code=500)
    ...    # one SQL statement, values bound as $1, paged after a cursor (backend.md, Scale and speed)
```

The route reads params and calls one function; the role check is the `config_api` entry, never code. `func_task_read` is then `app_state.func_task_read`. Restart, then call it with a role 2 token: `curl -H "Authorization: Bearer $TOKEN" "http://localhost:8000/task/task-read?status=1"`. A page that only lists and edits its user's own tasks needs no project route: `/my/object-*` with the table in `control.tier.my` does it.

## Project clients: func_extend_client
Atom opens its clients from one registry (`func_client_registry` in `function/client.py`), each `name: (open, close)`. A project adds its own, without touching `main.py`, with a sync `func_extend_client(*, app_state)` in any `function_extend/` module:

```python
# function_extend/payment.py
def func_payment_client_open(*, app_state):
    if not app_state.config_payment_key: return None    # not configured: no client, the SDK never imported
    from payment_sdk import AsyncPaymentClient
    return AsyncPaymentClient(api_key=app_state.config_payment_key)

def func_extend_client(*, app_state):
    return {"client_payment": (lambda: func_payment_client_open(app_state=app_state), lambda client: client.close())}
```

- `open` takes nothing and returns the client, or `None` when its settings are empty; sync or async. Import the SDK inside it. Its package goes under `# extend` in `requirements.txt`, its key in `.env` (`config_payment_key=<key>`).
- `close` takes the client, sync or async; `None` when there is nothing to close.
- Names start with `client_` and are not Atom's (startup stops otherwise); each becomes `app_state.client_<name>`, `None` when not configured.
- All clients open at once at startup, before the schema and caches; when one fails, the opened ones close and startup stops. At shutdown the project's close first, after `func_extend_shutdown`; a failing close is printed and the rest still close.
- An open runs before Atom's clients exist: a client built from them (a pool on `client_postgres_dict`) goes in `func_extend`.

## Startup and shutdown: func_extend
`func_extend(*, app_state)` runs once after Atom's clients and caches are ready; its return, whatever it is, is `app_state.extend` (`None` when not defined). `func_extend_shutdown(*, app_state)` runs before Atom closes its clients. Both optional, sync or async, in any `function_extend/` module. An error in `func_extend` stops startup; one in `func_extend_shutdown` is printed and shutdown continues. Each worker runs both once. `/admin/cache-sync` does not rebuild `extend`: restart.

```python
from pathlib import Path

def func_extend(*, app_state):
    return {"summary_prompt": Path("files_extend/prompt/summary.txt").read_text()}
```

## Claude JSON
With `config_anthropic_key` set, `app_state.client_anthropic` is the official SDK's async client and `func_ai_anthropic_json(client_anthropic=, content=, schema=, model=, system=)` returns JSON that always matches the schema (`content` is text or content blocks, such as a base64 PDF document block and a text block). Default model `claude-opus-5-5`. A declined request is rerun on Anthropic's fallback model; declined again, the result is `{}`. For chat, streaming or tools, call `client_anthropic` directly.

```python
from function.ai import func_ai_anthropic_json

RESUME_SCHEMA = {"type": "object", "additionalProperties": False, "required": ["name", "skills"], "properties": {"name": {"type": "string"}, "skills": {"type": "array", "items": {"type": "string"}}}}

async def func_resume_read(*, client_anthropic, text: str) -> dict:
    return await func_ai_anthropic_json(client_anthropic=client_anthropic, content=text, schema=RESUME_SCHEMA)
```

## Scripts
A job or worker is one file in `script_extend/`, run as its own process from the project root (`venv/bin/python -m script_extend.<name>`), with Atom's script sections: [backend.md](backend.md#scripts). Its keys are listed in its own `# script.<name>` section of `.env` ([config.md](config.md#layout)).
