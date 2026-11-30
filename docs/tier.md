# Tiers
The route path a user takes through the app, and the four tiers that open tables to Atom's table routes.

## Route groups
One router file per step, always in this order (`router/`, `router_order` in `main.py`, the sections of `config_api`, these docs):

| Group | Needs | What it is for |
|---|---|---|
| `index` (`/`, `/health`, `/health-ready`, `/info`, `/openapi.json`, `/static-pages`, `/page/{name}`, `/static`, `/pgweb`) | Nothing | Pages, static files, server info, the API spec, health. `/health` answers without touching anything (liveness); `/health-ready` asks every configured database and Redis (2 s each, cached 5 s) and is 503 naming the ones that did not answer (readiness) |
| `/auth/*` | Nothing (rate limited) | Signup and every login method ([auth.md](auth.md)) |
| `/my/*` | Token | The user's own things: profile, own rows, messages, files, account |
| `/public/*` | Nothing | Anyone: public tables, OTP, small tools (`/public/number-convert` turns short text into an int and back, `?datatype=smallint\|int\|bigint&mode=encode\|decode&x=`; `/public/password-hash` returns the argon2 hash of a body `password`, 5 a minute) |
| `/private/*` | Token, any role | What every logged-in user shares: lists, counts, users, email, uploads |
| `/admin/*` | Token + the route's permission id (or a role a project sets) | The backend admin: every table, users, SQL, imports, storage, monitor ([auth-permission.md](auth-permission.md)) |

On every route with a credential Atom also refuses deactivated and deleted users. A project adds its own group (`/<app>/*`, e.g. `/order/*`) in `config_extend.py` with its role, and a permission where only some users may act; it is not a tier: its routes do their own checks.

## The four tiers
`my`, `public`, `private` and `admin` are the access levels of Atom's table routes; `index` and `auth` reach no tables.

| Tier | Who calls | Rows | Actions | Table routes |
|---|---|---|---|---|
| `my` | A logged-in user | Own rows: `created_by_id`, or a column whose `ownership` lists the action ([ownership.md](ownership.md)) | create, read, update, delete, delete_all | `/my/object-create`, `-read`, `-read-export`, `-update`, `-delete`, `-delete-all` |
| `public` | Anyone | All | create, read | `/public/object-create`, `-read`, `-read-export`, `/public/table-column-groupby`, `-distinct` |
| `private` | Any logged-in user | All, read only | read | `/private/object-read`, `-read-export`, `/private/table-column-groupby`, `-distinct` |
| `admin` | Users granted the route (root holds every grant) | Any | create, read, update, delete | `/admin/object-create`, `-read`, `-read-export`, `-update`, `-delete`, `/admin/table-column-groupby`, `-distinct` |

## Opening a table to a tier
Every table is closed until its database's schema lists it per action in `control.tier.<tier>.<action>` ([config.md](config.md#control)); otherwise 403 naming what to add.

```python
"control": {**base_config_postgres_schema_master["control"], "tier": {**base_config_postgres_schema_master["control"]["tier"],
"my": {**base_config_postgres_schema_master["control"]["tier"]["my"], "create": [*base_config_postgres_schema_master["control"]["tier"]["my"]["create"], "task"]},
"private": {**base_config_postgres_schema_master["control"]["tier"]["private"], "read": [*base_config_postgres_schema_master["control"]["tier"]["private"]["read"], "task"]}}},
```

- `["*"]` (every table) only in `tier.admin`; Atom's master opens every table to admin this way, and a project may narrow it.
- `users` is in no write list: its rows change only through `/my/user-*` and `/admin/user-*`.
- A `relation=` read needs the tier's `read` on every joined table. A database without a schema is closed to every table route.
- A column hides from tiers with `read_blocked` / `write_blocked` ([config.md](config.md#column-keys)): `{"name": "note", "datatype": "text", "read_blocked": ["public", "private"], "write_blocked": ["my"]}`.

## Which tier to pick
| Need | Use |
|---|---|
| A user's own rows (tasks, messages, files) | `my` |
| Everyone logged in reads the same list | `private` |
| Visitors without an account read or submit | `public` |
| Selected users act on anyone's rows | `admin`, granting the route's id |
| A business rule (some columns only, a check across tables, a side effect) | A project route in its own group |
