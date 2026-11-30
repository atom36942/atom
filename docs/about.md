# About Atom
Atom's design decisions with the reason for each, then how the app starts, stops and handles a request. Route groups and tiers: [tier.md](tier.md); where files go: [AGENTS.md](../AGENTS.md).

## Design decisions
Atom is an opinionated async Python framework on FastAPI, Starlette, Uvicorn and asyncpg, for small teams building internal apps and APIs, with much of the code written by AI agents. Each decision says why and what was chosen against, so a later change can check itself against the reason instead of "improving" something deliberate.

| Decision | Why | Not chosen |
|---|---|---|
| One rules entry, `AGENTS.md`, the same in every project: each rule in short, marked Enforced, Rule or Default, linking the doc with the detail | One short place to read in full before any work; the detail stays next to its feature; every project follows the same rules | Every rule in full in one long file; per-project rule files (they drift apart) |
| Route policy in `config_api` (credential, roles, permissions, user checks, cache, rate limit), enforced by one middleware before the route | A route's behaviour is visible in one place without opening its code; startup fails on a route without an entry, so nothing is unprotected by accident | Decorators or checks inside each route (easy to forget one, nothing to validate at startup) |
| Every function is `func_*`, keyword-only, unique across Atom and the project, named after its file; routers and `main.py` call `app_state.func_*` | One calling style in every route and project; one search finds any definition; project functions register the same way as Atom's | Free-form helper names and per-file import styles |
| `sync.py` copies Atom's files into each project instead of installing a package | The framework's code is in the project, readable and searchable like its own; one command updates files, requirements and the venv; `*_extend` paths are never touched | A pip package (code hidden in `venv/`, needs publishing) |
| One line of history: projects sync Atom's latest `main`, versioned by `ATOM_VERSION` (semver); each version is a tag and a GitHub Release, and `--ref vX.Y.Z` pins one | One maintainer, many projects: one line to keep working, CI on every push; tags give a readable pin and rollback | Release branches (old versions maintained in parallel) |
| All integrations installed in every project (`requirements.txt` `# atom`) | Any feature works by adding its `.env` line; no project fails on a missing package | Optional extras per project (a missing-package failure mode, per-project lists) |
| Integrations, databases and clients turn on by `.env` lines (`config_<db>_url_<name>`), opened once at startup and closed at shutdown | A new database or service is configuration, never code; app code never opens its own pools | Clients opened in feature code (leaked pools, one per request) |
| Tables only in `config_postgres_schema_<name>` (one per database), created and updated at startup in one transaction each | The schema is code, reviewed with the change that needs it; every environment converges on start; `script.postgres_schema_plan` previews a change, and production can make it a deliberate step | Migration files (ordering and history to manage, environments drift when one is skipped) |
| Auth lives in `master` only: one `users` table, one token type, one set of user routes; other databases hold data (`?connection=<name>`) | One login per app, nothing to cross between databases, simple to secure and test; separate projects are separate apps | Auth per database (every auth piece database-aware; a missed check lets one project's user into another) |
| Postgres only through asyncpg, rows through `func_postgres_create/read/update/delete` | Fast, explicit SQL; one helper checks columns, types and ownership in one round trip | An ORM (hidden queries, slower, a second way to the database) |
| User checks pick a mode per route (`token`, `redis`, `realtime`, `inmemory`) | Each route chooses its trade-off between speed and freshness: admin and destructive routes `realtime`, busy reads `token` or `redis` | One global mode (slow everywhere or stale everywhere) |
| One simple rule over exceptions, no backward-compatibility shims | Fewer cases to remember and test; a rename changes every caller at once, and startup names the replacement | Aliases and deprecation paths (two ways to do one thing, forever) |
| Every list pages after a cursor (`after` in and out, `null` at the end; limit + 1 rows read), `page` only within the first 10,000 rows, with an index matching each filter and sort | Every page costs the same at row 10 and row 10 million | A total `count(*)` (scans the table on every page) and a growing `OFFSET` |
| Every CSV export goes through one function per database (`func_<db>_export`): one read query, a cursor, streamed and gzipped, at most `config_export_rows_max` rows, no count first, the data as stored | Constant memory for a million rows; one limit in one place; a project writes only its query | CSV code per project, a count before the download |
| Atom shares the backend only; pages are each project's own, guided by `docs/frontend.md` defaults | Projects choose their own look and build; an update never changes a page | Shared front-end files |
| Postgres is the base: background jobs go on Atom's Postgres queue (`queue_job`, `FOR UPDATE SKIP LOCKED`, woken by `LISTEN/NOTIFY`); Redis, RabbitMQ, Kafka and Celery are optional drivers | One service to run, back up and monitor; a job and the rows it writes live in one database | A broker by default |
| Every rule code can check is Enforced by `script.check` (its `rules` step) | Agents write most of the code and forget prose; a failing check can't be missed | Rules kept as text and reviewed by hand |
| Startup checks over runtime surprises | Bad config, a missing `config_api` entry, duplicate `func_*` names or a weak production secret stop startup with a plain message | Failing on the first request that hits the problem |

## Lifespan
`func_lifespan` in `main.py` runs once at startup (before `yield`) and once at shutdown.

Startup, in order (a failure closes what opened and stops):
1. `func_config_check`: every setting, schema and `config_api` entry ([config.md](config.md)).
2. Folders: `tmp/` and `secret/` in the project folder (`venv/bin/python main.py` switches there first); `tmp/` is wiped only with `config_is_tmp_reset`.
3. Clients: Atom's registry and the project's `func_extend_client`, opened at once ([extend.md](extend.md)); then Postgres pool sizes are checked against the servers.
4. Schemas: each `config_postgres_schema_<name>` is read into table rules, labels, column formats and ownership choices; then, unless `config_is_read_only`, each database is changed to match under an advisory lock (master also gets the users setup: root user, password and delete logs, 2FA clear), or only compared when `config_is_postgres_schema_init` is off.
5. Caches: each database's tables and columns, the `config` table, users' role and status for `inmemory` checks (the same refresh as `/admin/cache-sync`); every table a `control` list names must exist; root gets every admin route id.
6. Clients, caches and buffers go on `app.state` (`func_*` and `config_*` were added at import), the OpenAPI spec is built, `func_extend` runs (`app.state.extend`).
7. Periodic tasks start: buffer flush per database, scheduled scripts ([schedule.md](schedule.md)), webhook delivery when `config_is_webhook_active` ([webhook.md](webhook.md)), memory history and cache cleanup.

Shutdown: stop the periodic tasks, flush every write buffer, run `func_extend_shutdown`, close every client.

## Request
One plain ASGI middleware in `main.py` handles every HTTP request (about a third faster than `@app.middleware("http")`); WebSockets and `OPTIONS` (CORS) skip it, and gzip wraps it from outside. In order:
1. Body limit (413 past `config_request_body_max_kb` / `config_request_form_max_kb`), the route path without the ASGI `root_path`, its `config_api` entry, a request id (the caller's `x-request-id` when it is a plain token, else a new one).
2. `is_active` (404), then `ip_allow` and `token_verify` (403) and `webhook_verify` (401) where the route sets them.
3. The credential from `Authorization: Bearer`: a JWT, else an `atk_` API key (its owner looked up and cached) → `request.state.user`. Checked against the route's `auth` (401), then role, permission, deleted and deactivated (403; one shared `users` query), then the rate limit (429).
4. Database: master, or `?connection=` on routes with `is_connection_param` → `request.state.client_postgres`, `cache_postgres_schema`, `connection`.
5. `?is_disable_cache` and `?is_background` (400 unless the route opts in), then the response cache: a hit is sent at once.
6. The route runs inline, or in a background task (202) with `?is_background=true`; a 200 is stored when the route has `cache`.
7. An error becomes `{"status": 0, "message": ...}` with its status (Sentry when set). Security headers ([security.md](security.md)) and `x-request-id` go on every response.
8. After the response, one `log_api` row is buffered ([database.md](database.md)).
