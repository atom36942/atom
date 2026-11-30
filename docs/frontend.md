# Front end
How a page works with Atom: the routes it calls, login and token, storage, lists and export. A page's look, layout, words, build and framework are the project's own (a family of apps keeps its shared look in its `docs_extend/`). Only how Atom serves pages and the route paths they call are enforced; the rest are Defaults, kept because breaking one gives a page that leaks, breaks or slows down at scale. A page that differs on purpose says why in `docs_extend/`.

## Pages (enforced)
- A page is `static_extend/<name>.html` or `static_extend/<name>/index.html` (its other files inside `<name>/`): served at `/page/<name>`, listed on `/`, no route or `config_api` entry; `/` serves `config_root_html_path`. Every other file is served at `/static/<path>` only (`/static_extend/...` is not a URL); Atom's `static/` follows the same rule ([extend.md](extend.md)).
- Link local files by full path (`/static/<name>/js/app.js`; relative links would resolve under `/page/`): Atom stamps `?v=<fingerprint>`.
- Pages are sent with `config_page_csp` (report-only by default): a page that loads from another origin extends it ([config.md](config.md)).
- A page calls routes by their full `config_api` path, written whole (values only after `?`, or as `${...}` where the route has `{name}`); `script.check` fails on a path not in `config_api`. When a route is renamed or removed, the page follows `CHANGELOG.md`, never `config_api` the page.

## Defaults
- Security: escape every value from the database or another system before `innerHTML`; nothing secret or personal in a URL. Hiding a button is not access control: `config_api` and the routes refuse what a user may not do.
- Use Atom's routes before writing one: login `/auth/login-*`, renewal `/my/token-refresh`, the user `/my/profile`, own password and profile `/my/user-update`, own rows `/my/object-*`, selected users' rows the admin object routes (granted per route), labels and limits `/info`, files `/private/blob-upload-file` and `-presigned`, messages `/my/message-*`, users `/admin/user-create` and `/admin/user-update` ([user-management.md](user-management.md)).
- Labels (a role, a status) come from `/info` `int_mapping` (`info.int_mapping.master.users.role[2]`), never written in the page; before `/info` loads, show the number.
- One page per app; state such as a tab lives in the page's storage or the query (`/page/<name>?tab=<tab>`), never a sub-path. Pages share no CSS or JS files.
- Calls that don't need each other's result go out together (`Promise.all`); one screen task, one route.
- No script or style from another site; a viewport meta tag, so it works on a phone.

## Login and token
Atom's own pages do exactly this.
- Storage: one localStorage key named after the page (never a general name like `token`: apps share `localhost` in development), holding one JSON object `{v, token, user, info, synced_at, ...}`. `token` is what `/auth/login-*` and `/my/token-refresh` return: `{access_token, refresh_token, access_token_expires_at, refresh_token_expires_at}` (unix seconds). `user` is `GET /my/profile`, the only copy of the user. `info` is what the page uses of `/info`. `v` is the layout version: a stored object with another `v` is dropped (the user logs in again; theme settings are kept). Larger data in an IndexedDB database of the same name; memory for what is on screen.
- Logged in means a valid token object: both tokens non-empty, both expiry times numbers, `refresh_token_expires_at` in the future. Anything else is logged out: clear the key and the IndexedDB database, show the login. An expired access token alone is not a logout: renew first.
- Login: `POST /auth/login-username-password` `{role, username, password}` with the page's one role, store `token`, then `GET /my/profile` into `user` and check the role (else refuse: "<App> access is unavailable."), `deactivated_at` and `deleted_at`. Role 1 is Atom's admin, never a project page's user.
- Keep it alive: on open, every minute and when the tab comes back, renew with `POST /my/token-refresh` (refresh token as Bearer) when 5 minutes or less are left. A refused renewal (401/403) or an expired refresh token logs out with a plain sentence; a network failure keeps the token and retries. A request that gets 401 renews once (one shared renewal for every request in flight) and retries; refused again, log out.
- Blocked account: 403 `account deactivated` / `account deleted` (at login, renewal or any route), or `/my/profile` with `deactivated_at` / `deleted_at`: log out, clear storage, say which and to contact the admin ([auth.md](auth.md)).
- Refresh what the browser keeps (token, `/my/profile` with the user check, `/info`, reference data) on a timer (Atom's pages: every 3 hours) and on request; a browser with no `info` loads it at once.
- Logout: remove the key, delete the IndexedDB database, clear memory; other tabs get the `storage` event and show the login. A download finishing after a logout saves nothing.
- Passwords: 6-120 characters without spaces, checked in the page as Atom checks them.

## Lists, search and export
- Every list pages after a cursor ([crud.md](crud.md)): send `after` (none for the first page); the server returns the rows and the next `after`, `null` on the last page. Keep each shown page's `after` (`[null, a1, a2, ...]`) for Previous; a new filter, sort or page size starts again. Never a total count.
- Search asks the server (on Enter, a button, or a short pause in typing), never filters downloaded rows; every filter and sort column has a matching index.
- Option lists from data (users, tags, customers): one route, `/<app>/option-read`, all lists in one call, kept in IndexedDB and refreshed with the rest. A list that grows returns a capped number of rows plus `<list>_has_more`; past about 10,000 options or 1 MB the dropdown becomes a server search. Fixed lists come from `/info`.
- Export: the feature's `/<feature>/export` returns `func_postgres_export` (or `func_mssql_export`, `func_clickhouse_export`) through `func_export_csv_response`: streamed, compressed, at most `config_export_rows_max` rows. The page offers up to `/info` `export_limit` rows, reads the response as a stream to show progress, with no count first, and writes large files straight to disk where the browser allows (`showSaveFilePicker`).
- The browser never downloads a table that grows; counts, totals and dashboards are computed in SQL. IndexedDB holds only bounded reference data; memory caches are bounded.

## Reference code
Atom's pages in `static/` implement all of the above and are synced into every project: `monitor.html` (one-role login, renewal, live reads, a cursor list in a dialog), `api.html` (the IndexedDB cache with a timed refresh), `message.html` (live messages). A page may copy their code or write its own; their look is Atom's, not a standard.

Each logged-in Atom page carries five identical blocks (`tests/test_page_auth.py` fails when a copy differs): theme (`<!-- ==== atom page: theme ==== -->`, in `<head>`), look (`/* ==== atom page: look ==== */`, first in `<style>`), account (`/* ==== atom page: account ==== */`, first in `<script>`, after `PAGE`), account header (`<!-- ==== atom page: account header ==== -->`) and dialogs (`<!-- ==== atom page: dialogs ==== -->`, end of `<body>`). The theme block reads its storage key from `<html data-storage-key="<key>">` (the same as `PAGE.key`), its default from `data-default-theme`, and exposes `window.atomSettings` (`get`, `set`, `apply`).

`PAGE`, set just above the account block, is all that differs: `key` (the localStorage key and IndexedDB database), `title`, `role` (the login role; `null` for any), `loginRequired`, `idb` (whether it keeps data in IndexedDB), and the hooks `refresh` (downloads the page's data), `onIn`, `onOut`, `onSynced`, `login` (optional own login) and `intro` (login text). The page calls `Page.start()` last.

`Page` members: `start`, `api(path, options)` (Atom's `{status, message}`, token added, a 401 renewed once), `request` (the raw response, for downloads), `read()` / `save(changes)` (the localStorage object), `user()`, `loggedIn()`, `signIn(token)`, `logOut(message)`, `loginOpen`, `loginValid(token)`, `tokenFresh()`, `tokenRefresh()`, `syncData()`, `syncOpen`, `cacheGet(name)` / `cacheSet(name, data)` (IndexedDB records `{name, user_id, saved_at, data}`), `dialog`, `dialogClose`, `dialogError`, `dialogLock`, `form({title, body, ok, tone, submit})`, `confirm(title, text, ok, danger)`, `toast(text, isError)`, `kv(rows)`, `esc`, `dash`, `eyeToggle`, `initials`, `agoText`, `EXPIRED`.

| Page | `PAGE` | IndexedDB |
|---|---|---|
| Monitor | `key: "monitor", role: 1, loginRequired: true, idb: false` | none (every tab reads live) |
| API | `key: "api", role: null, loginRequired: false, idb: true` | `openapi`: `/openapi.json` |
| Message | `key: "message", role: null, loginRequired: true, idb: false` | none (messages are live) |
