# Atom

[![Release](https://img.shields.io/github/v/release/atom36942/atom?label=release&sort=semver)](https://github.com/atom36942/atom/releases) [![tests](https://github.com/atom36942/atom/actions/workflows/tests.yml/badge.svg)](https://github.com/atom36942/atom/actions/workflows/tests.yml) ![Python 3.14](https://img.shields.io/badge/python-3.14-blue) [![License: MIT](https://img.shields.io/badge/license-MIT-green)](https://github.com/atom36942/atom/blob/main/LICENSE)

Batteries-included FastAPI framework for production backends: auth, CRUD over any table, caching, rate limits, queues, workers, web pages and optional integrations, all driven by config. Your code lives in `*_extend` paths, so updating Atom never overwrites it.

Why it is built this way: [docs/about.md](docs/about.md) · Changes: [CHANGELOG.md](CHANGELOG.md) · On any running app: `/page/atom`

# Installation (new project)
```bash
# 1. Python 3.14 (once; Linux: apt or dnf install python3.14)
brew install python@3.14

# 2. project
mkdir <project> && cd <project>
git init
curl -fsSL -o sync.py https://raw.githubusercontent.com/atom36942/atom/main/sync.py
python3 sync.py                                 # Atom's files and venv/

# 3. run (http://localhost:8000)
venv/bin/python main.py                         # PORT=8001 for another port
venv/bin/uvicorn main:app --reload              # restart on file change
```

An existing project: clone it, then `python3 sync.py` and run. Windows: [docs/windows.md](docs/windows.md).

# Env
Atom starts without `.env`: pages, `/health` and routes that don't use the database work. For the database, users and login:
```env
config_postgres_url_master=postgresql://postgres:postgres@localhost:5432/postgres
config_root_user_password=your-strong-root-password
config_token_secret_key=your-secret-key-at-least-32-chars
```

Then log in as `admin` with that password. Everything else is optional (`config_is_prod=false` on a developer machine, `config_redis_url_<name>`, cloud keys, ...): [docs/config.md](docs/config.md).

# Extend
Atom owns every unsuffixed path; you own the `*_extend` ones.

| What | Where |
|---|---|
| Settings, tables and who may use them, route rules | `config_extend.py` |
| API routes | `router_extend/<feature>.py` |
| Logic (`func_*`) | `function_extend/<feature>.py` |
| Constants, param specs, templates | `files_extend/` |
| Web pages | `static_extend/<name>.html` or `static_extend/<name>/index.html` |
| Scripts and workers | `script_extend/<name>.py` |
| Tests | `tests_extend/test_<feature>.py` |
| Docs | `docs_extend/<feature>.md` |
| Packages | `requirements.txt` under `# extend`, pinned `==` |

How: [docs/extend.md](docs/extend.md). Rules every project and AI agent follows: [AGENTS.md](AGENTS.md).

# Update
Every project on Atom shares most of its code and the same rules, so any developer can open any project and know where things are. Two steps, after an Atom release or monthly:

| Step | What it does | Run |
| :--- | :--- | :--- |
| 1. Sync | Replaces Atom's own files with the latest, exactly; the project's code is never touched | `python3 sync.py` (commit first, app stopped; [options](docs/sync.md)) |
| 2. Rules | An AI agent brings the project's own code in line with `AGENTS.md` (structure, security, speed, pages, clean-up), proposing first | `Update this repo to the latest Atom: follow Update in AGENTS.md.` |

# Check
```bash
venv/bin/python -m script.check
```
Startup checks, ruff, the enforced rules, every `app_state.func_*` and page route the project calls, the pages' JavaScript and the tests, in one summary line plus only the failures.

# Contributing
Setup, tests and the release steps: [CONTRIBUTING.md](https://github.com/atom36942/atom/blob/main/CONTRIBUTING.md) · [Code of Conduct](https://github.com/atom36942/atom/blob/main/CODE_OF_CONDUCT.md) · [tests/README.md](https://github.com/atom36942/atom/blob/main/tests/README.md)

# Docs
| Area | Doc | About |
|---|---|---|
| Start | [quickstart](docs/quickstart.md) | Sign up, log in and write your first rows |
|  | [about](docs/about.md) | Design decisions, startup and the request path |
|  | [config](docs/config.md) | Every setting, `config_api` and the schema format |
|  | [extend](docs/extend.md) | A project's own routes, tables, clients and code |
|  | [sync](docs/sync.md) | Updating, pinning a version, recovery |
|  | [windows](docs/windows.md) | The same on Windows |
| Auth | [auth](docs/auth.md) | Users, roles, every login method, tokens, password reset |
|  | [auth-permission](docs/auth-permission.md) | Give selected users an admin route, one id each |
|  | [auth-api-key](docs/auth-api-key.md) | API keys for other systems |
|  | [auth-totp](docs/auth-totp.md) | Two-factor login (TOTP) |
|  | [auth-oidc](docs/auth-oidc.md) | Sign in with Google, Microsoft or any OIDC provider |
|  | [user-management](docs/user-management.md) | A page that manages an app's users |
| Data | [tier](docs/tier.md) | Route groups and the four tiers that open tables |
|  | [crud](docs/crud.md) | Create, read, update, delete any table: filters, paging, export |
|  | [write-mode](docs/write-mode.md) | Write now, buffered or through a queue |
|  | [delete](docs/delete.md) | Delete, soft delete and restore |
|  | [crud-search](docs/crud-search.md) | Ranked text search |
|  | [crud-vector](docs/crud-vector.md) | Find rows by meaning (pgvector) |
|  | [ownership](docs/ownership.md) | Users reach only the rows they own |
|  | [database](docs/database.md) | Connections, schema sync, buffered writes, the API log |
|  | [timescaledb](docs/timescaledb.md) | Time-series data |
|  | [storage](docs/storage.md) | Files in S3 or Azure Blob |
| Jobs | [queue](docs/queue.md) | Background jobs on Postgres, Redis, RabbitMQ, Kafka or Celery |
|  | [schedule](docs/schedule.md) | Scripts on a schedule |
|  | [webhook](docs/webhook.md) | Signed webhooks out, verified webhooks in |
|  | [messaging](docs/messaging.md) | In-app messages, email and SMS |
|  | [redis](docs/redis.md) | Cache, rate limits and shared state |
| Build | [backend](docs/backend.md) | Routes, functions, SQL and scripts the Atom way |
|  | [frontend](docs/frontend.md) | Pages: login, storage, lists, export |
| Operate | [admin](docs/admin.md) | Built-in pages and admin APIs |
|  | [performance](docs/performance.md) | Tuning and profiling |
|  | [benchmark](docs/benchmark.md) | Measured throughput and latency |
|  | [security](docs/security.md) | How requests are checked, what is protected |
|  | [tests](https://github.com/atom36942/atom/blob/main/tests/README.md) | Running Atom's tests |

# License
MIT.
