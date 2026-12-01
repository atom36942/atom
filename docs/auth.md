# Auth

Users, logins and tokens: stateless HS256 JWTs, Argon2 password hashes, several identity columns and a protected root user. Every `/auth/*` route is public (`"auth": []`): it issues a token rather than needing one.

| Topic | Doc |
|---|---|
| Users, signup and login, managing users, OTP, forgot password, tokens, root | this page |
| Per-user permission ids on routes and tables | [auth-permission.md](auth-permission.md) |
| API keys for scripts and other systems | [auth-api-key.md](auth-api-key.md) |
| Two-factor login (TOTP) | [auth-totp.md](auth-totp.md) |
| Single sign-on (Google, Microsoft, any OIDC provider) | [auth-oidc.md](auth-oidc.md) |
| Pages for user management | [user-management.md](user-management.md) |

## Users and roles

Users live in the `users` table of the `master` database only: logins, tokens, API keys, 2FA, permissions and the user routes all use `master`. A `users` table in another database is a plain table that logs nobody in ([database.md](database.md#master-holds-auth-other-databases-hold-data)).

- `role` (`smallint`): the user's level; a route allows roles with `user_check_role`. Role `1` is the root/admin role and can never sign up publicly.
- `permissions` (`smallint[]`): `config_api` ids of routes with `user_check_permission` the user may call ([auth-permission.md](auth-permission.md)).
- Identity columns, each with its login route:

| Column | Login |
|---|---|
| `username` | `/auth/signup-username-password`, `/auth/login-username-password` |
| `email` | `/auth/login-email-password`, `/auth/login-email-otp` |
| `mobile` | `/auth/login-mobile-password`, `/auth/login-mobile-otp` |
| `id_ext` (employee or ERP id) | `/auth/login-id-ext-password` |
| `oidc_<provider>` (the provider's `sub`) | `/auth/login-oidc` ([auth-oidc.md](auth-oidc.md)) |

Uniqueness is the column's `unique` key in `config_postgres_schema_master["table"]["users"]`, one list per constraint: `[["email", "role"]]` (Atom's default: one identity per role), `[["email"]]` (global), `[["email", "org_id"]]` (per tenant), or several, e.g. `[["username"], ["username", "tenant_id"]]`. Uniqueness among non-deleted users only is a partial index in the schema's `sql` part: `CREATE UNIQUE INDEX IF NOT EXISTS idx_users_email_active_unique ON users (email) WHERE deleted_at IS NULL;`.

A new identity: an OIDC provider brings its column with `config_oidc_provider`. Anything else: add the column to `users` in `config_extend.py` (e.g. `{"name": "github_login_id", "datatype": "text", "unique": [["github_login_id", "role"]], "write_blocked": ["my"]}`) and a login route in `router_extend/` that ends with `func_totp_login_finish(app_state=app_state, user=user)`, so 2FA applies.

## Signup and login

| Setting | Default | Meaning |
|---|---|---|
| `config_signup_allowed_roles` | `[]` (signup off) | Roles a new user may take: username signup, and new users from OTP or OIDC login. Role 1 is always refused (403 `signup not allowed for role 1`) |
| `config_login_allowed_roles` | `["*"]` (every role) | `["*"]` or a list of role numbers; checks the `role` sent to every password, OTP and OIDC login |

- OTP and OIDC login require `role`; a new user they create must pass both lists. Password login may omit `role`: the list is then not applied and the identity must match one user (when it matches several, each is tried against the password).
- Emails match in any case and are saved in lowercase.
- A deleted or deactivated user gets 403 `account deleted` / `account deactivated`, only after valid credentials, so a stranger learns nothing.
- An unknown user, or one without a password, is checked against a dummy Argon2 hash, so the answer takes the same time as for a real user.
- `/auth/login-password {password}` is a static shared password: compared in constant time with `config_login_password`; 500 when unset, 401 `incorrect password`, `"ok"` on success (no token, no user).
- `/auth/login-totp {mfa_token, code}` is the second step for a user with 2FA ([auth-totp.md](auth-totp.md)).

## Managing users

Rows of `users` are written only through these routes. The generic object routes refuse `table=users` (400 `write disabled for table: users`) and startup refuses `users` in any write list of `control.tier`. One exception: `/admin/postgres-import` (admins, any table) can create or update users from a CSV, hashing its `password` cells. Reads stay generic: `GET /my/profile` (own row plus `config_profile_metadata_sql`) and `/admin/object-read?table=users`; `password` is never readable.

| Route | Input | Rules |
|---|---|---|
| `POST /admin/user-create` | body `{role, username, password, ...columns}` | Any other `users` column in the same insert, except those `write_blocked` for `my` or `admin`, the `config_users_update_alone_column` ones, `id` and `deactivated_at` (set them with an update); returns `{"id": ...}` |
| `PUT /admin/user-update` | body `{id, ...columns}` or `{"obj_list": [...]}` | Up to `config_batch_items_max` users, unique ids, one transaction: a missing id (404) or a refused user updates none. `email`/`mobile` need `otp` only with `config_is_otp_require_users_update`. Root's `role`, `deactivated_at` and `deleted_at` never change; an admin never changes their own. `deleted_at` soft deletes (any value) or restores (`null`) ([delete.md](delete.md)). `permissions` must be ids of routes with `user_check_permission` |
| `DELETE /admin/user-delete` | query `id` | Deletes the user (needs the two switches below); never root (403) |
| `PUT /my/user-update` | body: own columns | Own row from the token (an `id` sent must be one's own). `email`/`mobile` always need `otp` sent to the new value (`/public/otp-send-email` / `-mobile`) and cannot be set to null (400 `email cannot be removed`). `deleted_at` (any value) soft deletes one's own account; only an admin restores it |
| `DELETE /my/user-delete` | none | Deletes one's own account (needs the two switches) |

Both updates:
- A `config_users_update_alone_column` column (`username`, `password`, `email`, `mobile`) is updated alone: `{password}`, `{email, otp}`, never `{password, name}`.
- Audit columns (`created_*`, `updated_*`, `deleted_by_id`) and columns `write_blocked` for `admin` are refused by both; columns `write_blocked` for `my` only by `/my/user-update`. A project's own columns are allowed unless it blocks them ([users columns](config.md#users-columns)).
- `password` is hashed and logged in `log_users_password`; `email` is lowercased; each column's `regex` applies, with its `regex_message` as the error.

### Deactivated or deleted accounts

`deactivated_at` blocks a user and keeps the account (clear it to restore); soft delete sets `deleted_at` (an update; restorable); delete removes the row ([delete.md](delete.md)). Atom answers 403 `account deactivated` or `account deleted`:

| Where | When |
|---|---|
| Login, `/my/token-refresh` | At once |
| Any route with a credential | Per `config_api_global_user_check_deleted` / `_deactivated` or the route's `user_check_*`: `token` (default) refuses tokens issued after the block, so in practice at the next renewal; `realtime` refuses at once with one `users` read per request |
| `GET /my/profile` | Always returns the current row, so the block shows at once |

How a page reacts is in [frontend.md](frontend.md). An access token issued before the block works until it expires (`config_access_token_expire_sec`, 7 days); use `realtime` on routes that must stop at once.

### Hard delete

Two switches, because the database guards `users` too: `config_is_user_delete=true`, and `users` removed from `control.row.delete_disabled` in `config_postgres_schema_master` (listed by default; otherwise the answer is "users hard delete blocked in the database"). Soft delete needs neither. Root (`id` 1) is never deleted. Soft delete, restore and hard delete are recorded in `log_users_delete` (`type` 1, 2, 3) while `config_is_users_delete_log` is on (default); the users-delete worker reads it to clean a deleted user's rows (`config_retention_day_user_soft_deleted` days after a soft delete).

### Activity

`POST /my/ping` sets the user's `last_active_at`; `GET /my/profile` does too, in the background, unless `config_is_profile_update_last_active_at` is off. Both write at most once per 5 minutes per user, so `last_active_at` is accurate to 5 minutes and never changes `updated_at`. A page pings every few minutes while focused, not on every input.

## OTP

1. Send: `POST /public/otp-send-email {service, email}` or `/public/otp-send-mobile {service, mobile}` (or `/public/otp-send-mobile-sns-template {mobile}`). The sender and text come from settings ([messaging.md](messaging.md#otp)); at most `config_otp_send_per_hour_max` codes per email or mobile an hour (429). A code of `config_otp_length` digits is sent, and only after a successful send stored in `otp`, valid `config_otp_expire_sec`.
2. Log in: `/auth/login-email-otp {role, email, otp}` or `/auth/login-mobile-otp`; the user is created on first login when signup allows the role. Each code takes at most `config_otp_attempt_max` guesses (`otp.attempt`), then even the right code gets 429.
3. Check only: `POST /public/otp-verify {type, value, otp}` (`type` `email` or `mobile`), no token.

`config_otp_static` accepts one fixed code for every account: for tests only.

### Forgot password and invites

`POST /public/password-set {role, email or mobile, otp, password}` (5 a minute) sets the password of the user with that email or mobile and role, after a code from the send route. The code is checked first, so without it the answer is the same whether the account exists; it works once.

| Need | Steps |
|---|---|
| Forgot password | Send a code, then `/public/password-set` with it and the new password |
| Invite | Admin creates the user with a random password nobody is told, sets `email` or `mobile`, and tells them to use Forgot password |

Refused: role 1 (root's password is `config_root_user_password`), deleted or deactivated users (403), unknown fields. The user is found by `email` or `mobile` only. Refresh tokens issued before the change get 401 at their next renewal (below); access tokens run until they expire.

## Tokens

`func_token_encode` issues an HS256 pair signed with `config_token_secret_key`: `access_token`, `refresh_token` and their `*_expires_at` (Unix seconds); lifetimes `config_access_token_expire_sec` (7 days) and `config_refresh_token_expire_sec` (30 days), applied when issued.

- Claims: `id`, `type` (`access` or `refresh`), `iat`, and the `users` columns in `config_users_token_column`. A route reads them from `request.state.user`.
- `POST /my/token-refresh` with the refresh token re-reads the user and issues a new pair: 403 for a deleted or deactivated user; 401 when the token was issued before the user's last password change (`users.password_changed_at`, set by a trigger on every change; 5 s of tolerance for the database's clock), so a reset ends every session at its next renewal.

### Your own token check

A credential Atom doesn't know (a partner's token, any custom logic): make the route public (`"auth": []`, rate-limited) and check it first thing in a `function_extend/` function, compared with `hmac.compare_digest`, failing with `func_api_error(message="invalid token", status_code=401)`. Atom's user checks (role, permission, deactivated, deleted) can't run on a public route; that code owns them.

- Send it in its own header (`X-Partner-Token: ...`) or `Authorization: Token ...`, never `Authorization: Bearer ...`: Atom reads `Bearer` on every route, public ones too, as its JWT or `atk_` API key, and refuses anything else with 401 before the route runs. Not in the query string: URLs end up in logs.
- A fixed shared secret needs no code: the route's `token_verify` (403 on mismatch, [config.md](config.md)):

```python
# .env
config_partner_token=<a random string>

# config_extend.py
"POST /partner/order-create": {"id": 240, "auth": [], "token_verify": {"in": "header", "name": "x-partner-token", "secret": "config_partner_token"}},
```

## Root user

With `config_is_root_user` on (default), Atom keeps user `id` 1, `username` `admin`, `role` 1, in `master`:
- At each start it is created or restored (undeleted, reactivated), and its password set from `config_root_user_password`; the hash is written only when the stored one does not verify or was made under another `config_password_hash_profile`, so restarts keep root's refresh tokens valid.
- Its `permissions` are set to every `/admin/*` route id at each start (`func_user_root_permissions_sync`), so it reaches every admin route ([auth-permission.md](auth-permission.md#admin-routes-one-id-each)).
- The trigger `trigger_protect_root_users` refuses any `DELETE` of `id` 1, by API or SQL.

With it off, Atom neither creates `admin` nor installs the guard.
