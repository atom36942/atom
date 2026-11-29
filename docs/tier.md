# 🪜 Tiers

Atom's routes follow the path a user takes through the app, one router file per step, always in this order (`router/`, `router_order` in `main.py`, the sections of `config_api`, these docs):

| # | File | Needs | What it is for |
|---|---|---|---|
| 1 | `index.py` (`/`, `/health`, `/info`, `/page/{name}`, `/static`) | Nothing | The entry: health, server info, pages, static files |
| 2 | `auth.py` (`/auth/*`) | Nothing (rate limit) | Signup and every login method: the user gets a token |
| 3 | `my.py` (`/my/*`) | Token | The user's own things: profile, own rows, messages, files, own account |
| 4 | `public.py` (`/public/*`) | Nothing | What anyone may use without a token: public tables, OTP, small tools |
| 5 | `private.py` (`/private/*`) | Token (any role) | What every logged-in user shares: shared lists, counts, users, email, uploads |
| 6 | `admin.py` (`/admin/*`) | Token + the route's permission id, or a role (the developer's choice in `config_api`) | The backend admin: every table, users, SQL, imports, storage, monitor |

On every route with a token Atom also refuses deactivated and deleted users.

## The four tiers

Steps 3 to 6, `my`, `public`, `private` and `admin`, are the **tiers**: the access levels of Atom's table routes. `index` and `auth` are the way in and reach no tables. Each tier sets who may call it and which rows they reach:

| Tier | Who calls | Rows | Actions | Table routes |
|---|---|---|---|---|
| `my` | A logged-in user | Own rows only: `created_by_id`, or a column whose `ownership` lists the action ([ownership.md](ownership.md)) | create, read, update, delete, delete_all | `/my/object-create`, `-read`, `-read-export`, `-update`, `-delete`, `-delete-all` |
| `public` | Anyone, no token | All | create, read | `/public/object-create`, `-read`, `-read-export`, `/public/table-column-groupby`, `-distinct` |
| `private` | Any logged-in user | All, read only | read | `/private/object-read`, `-read-export`, `/private/table-column-groupby`, `-distinct` |
| `admin` | Users granted the route (root holds every grant) | Any | create, read, update, delete | `/admin/object-create`, `-read`, `-read-export`, `-update`, `-delete`, `/admin/table-column-groupby`, `-distinct` |

## Opening a table to a tier

Every table is closed until a tier lists it, per action, in its database's schema: `control.tier.<tier>.<action>` ([config.md](config.md#control)). A table not listed is refused with 403 and the message names what to add (`add "task" to control.tier.my.create in config_postgres_schema_master`).

```python
"control": {**base_config_postgres_schema_master["control"], "tier": {**base_config_postgres_schema_master["control"]["tier"],
    "my": {**base_config_postgres_schema_master["control"]["tier"]["my"], "create": [*base_config_postgres_schema_master["control"]["tier"]["my"]["create"], "task"]},
    "private": {**base_config_postgres_schema_master["control"]["tier"]["private"], "read": [*base_config_postgres_schema_master["control"]["tier"]["private"]["read"], "task"]}}},
```

- `["*"]` (every table of the database) only in `tier.admin`; Atom's master opens every table to admin this way.
- `users` is never in a write list: its rows change only through `/my/user-*` and `/admin/user-*`.
- A `relation=` read needs the same tier's `read` on every joined table.
- A database without its own schema is closed to every table route.
- A project keeps Atom's tables in the `my`, `public` and `private` lists (startup names any it drops); the `admin` lists are the project's to narrow.

## Hiding columns per tier

A column lists the tiers that may not read or write it: `read_blocked` / `write_blocked` ([config.md](config.md#column-keys)).

```python
{"name": "note", "datatype": "text", "read_blocked": ["public", "private"], "write_blocked": ["my"]}
```

## Which tier to pick

| Need | Tier |
|---|---|
| A user's own rows (tasks, messages, files) | `my` |
| Everyone logged in reads the same list | `private` |
| Visitors without an account read or submit | `public` |
| Selected users act on anyone's rows | `admin`, granting the route's id |
| A business rule (only some columns, a check across tables, a side effect) | A project route with its own id, in its own group |

A project's own group (`/<app>/*`, e.g. `/order/*`, in `config_extend.py` with its role, and permission where only some users may act) is not a tier: its routes do their own checks ([crud.md](crud.md#which-route-for-which-screen)).
