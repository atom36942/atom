# 📦 Generic CRUD Engine & Ownership Architecture

Atom provides a powerful, high-performance generic CRUD engine that operates across any PostgreSQL table without requiring individual repetitive boilerplate handlers.

Endpoints are split into **[tiers](about.md#tiers)** (`/my/*`, `/public/*`, `/private/*`, `/admin/*`) backed by strict schema validation, ownership guards, and batch limit controls.

---

## 1. Access Tiers

| Tier | Base Path | Target Audience | Ownership Enforcement |
| :--- | :--- | :--- | :--- |
| **User** | `/my/object-*` | Authenticated users | Create stamps the creator; read, update, and delete default to creator ownership and accept an operation-approved `ownership_column`. |
| **Public** | `/public/object-*` | Anonymous / Unauthenticated | All rows. |
| **Private** | `/private/object-*` | Any logged-in user | All rows, read only. |
| **Admin** | `/admin/object-*` | Root and users granted the route's id | Any row. |

Each schema's `control` lists the tables each tier may use per action (`"tier": {"public": {"read": ["task"]}, "my": {"create": ["task"]}, "admin": {"read": ["*"]}}`); a table not listed is refused with 403, `/admin` included, and so is every table of a database without a schema ([control](config.md#control)). `["*"]` (every table of the database) is allowed only in the admin lists. A `relation=` read needs the same tier's `read` on every joined table.

---

## 2. The `/my/*` Ownership Matrix

For a focused explanation of ownership conventions, configuration policy, SQL enforcement, and failure behavior, see [ownership.md](ownership.md).

Atom uses ownership-column conventions to scope generic user CRUD without trusting a user ID supplied by the client. `/my/object-read`, `/my/object-update`, `/my/object-delete`, and `/my/object-delete-all` accept an optional `ownership_column` query parameter. It defaults to `created_by_id`. The authenticated user ID always comes from the verified token.

Besides `created_by_id`, a column is accepted for an action when its `ownership` key lists it: `"ownership": ["read", "update", "delete"]` ([column keys](config.md#column-keys)). Read covers `/my/object-read` and its export, update `/my/object-update`, delete `/my/object-delete` and `/my/object-delete-all`; the `delete` owners are also how the users-delete worker finds a deleted user's rows.

Create does not accept `ownership_column`; `/my/object-create` always stamps `created_by_id` from the authenticated user.

| Operation | Default ownership (`created_by_id`) | Custom ownership (`ownership_column`) | Description |
| :--- | :--- | :--- | :--- |
| **Create** | `POST /my/object-create` | *(N/A)* | Stamped with `created_by_id = current_user.id`. |
| **Read** | `GET /my/object-read` | `GET /my/object-read?ownership_column=received_by_id` | Query records created by or assigned to current user. |
| **Export** | `GET /my/object-read-export` | `GET /my/object-read-export?ownership_column=received_by_id` | Download the same records as CSV. |
| **Update** | `PUT /my/object-update` | `PUT /my/object-update?ownership_column=assigned_to_id` | Updates matching owned/assigned records; stamps `updated_by_id`. |
| **Delete (IDs)** | `POST /my/object-delete` | `POST /my/object-delete?ownership_column=received_by_id` | Deletes specific IDs matching ownership. |
| **Delete (All)** | `DELETE /my/object-delete-all` | `DELETE /my/object-delete-all?ownership_column=received_by_id` | Bulk wipes matching user rows (allowlist guarded). |
| **Self Delete** | `DELETE /my/user-delete` | *(N/A)* | Self-account deletion (the object routes refuse `table=users`). |

The server validates that the requested ownership column is allowed for that operation and exists on the requested table. It then adds `<ownership_column> = current_user.id` to the SQL condition. A caller may choose the ownership relationship but cannot choose the user ID. Table permissions remain a separate authorization layer.

For reads, table/relation permissions, blocked columns, filters, pagination, and `connection` selection still apply. Reading through `received_by_id` also marks fetched records as read when the table has `id` and `read_at` columns, on the database it read from (a read-only replica refuses it, so read messages from master).

---

## 3. Record Creation (`POST /*/object-create`)

Inserts single records or bulk batches into PostgreSQL.

### Features:
- **Single or Bulk Payload**: Automatically accepts either a single JSON dictionary or a list under `obj_list`.
- **Batch Limit Protection**: Enforces `config_batch_item_limit` (default 1,000 items) to prevent memory exhaustion.
- **Audit Stamping**: `/my` and `/admin` creates stamp `created_by_id = current_user.id` (`/public`: the caller's id when logged in, else empty) and the database fills `created_at`. `/my` and `/public` creates need a `created_by_id` column (400 otherwise); `/admin` creates and updates set `created_by_id` / `updated_by_id` only when the table has them, so an admin can write a table without them (a time-series table).
- **Refused columns (400)**: a row that sends an audit column (`created_at`, `created_by_id`, `updated_at`, `updated_by_id`, `deleted_at`, `deleted_by_id`) or a column whose `write_blocked` lists the route's group ([column keys](config.md#column-keys)). A column's `regex` is checked on every create and update.
- **Buffered Writes (`mode=buffer`)**: When `mode=buffer` is supplied, writes append to in-memory `buffer_postgres_create` and flush asynchronously in bulk, to the request's database (`?connection=` on a flagged route, else master; [database.md](database.md#4-in-memory-write-buffering)).

### Request Example:
```bash
# Immediate single insert
curl -X POST "http://localhost:8000/my/object-create?table=tasks"   -H "Authorization: Bearer <token>"   -H "Content-Type: application/json"   -d '{"title": "Complete documentation", "priority": 1}'

# Buffered bulk insert
curl -X POST "http://localhost:8000/my/object-create?table=logs&mode=buffer"   -H "Authorization: Bearer <token>"   -H "Content-Type: application/json"   -d '{"obj_list": [{"event": "click"}, {"event": "scroll"}]}'
```

---

## 4. Record Reading & Query Engine (`GET /my/object-read`)

The examples below assume `tasks`, `users`, and `comments` tables with the illustrated columns. Adapt table/column names to your schema and permissions. Set `BASE_URL` and `TOKEN` before running authenticated examples:

```bash
BASE_URL=http://localhost:8000
TOKEN='<access-token>'
```

Use `curl -G --data-urlencode` for query parameters containing spaces, JSON, commas, or `%`. Send `filter` and `relation` as JSON arrays, not as raw comma-separated query strings.

### Query parameters

| Parameter | Type | Default | Description |
| :--- | :--- | :--- | :--- |
| `table` | `str` | Required | Target table. |
| `column` | `str` | `*` | Comma-separated selected columns, e.g. `id,title,created_by_id`. This is singular `column`, not `columns`. |
| `filter` | JSON list | `[]` | Conditions as strings or structured objects; examples below. |
| `relation` | JSON list of strings | `[]` | Related row fetches or aggregates using the five-part syntax below. |
| `order` | `str` | `id desc` | Comma-separated `column [asc\|desc] [nulls first\|last]`, e.g. `priority desc,due_date asc nulls first`; each column in its own direction, `id` added last when missing. Array, JSON and blocked columns cannot be sorted. |
| `after` | `str` | none (first page) | The previous response's `after`: the next page (the default way). See [Paging](#paging). |
| `page` | `int` | none | Optional jump to page N (OFFSET), within the first `config_page_offset_max` rows; not with `after`. See [Paging](#paging). |
| `limit` | `int` | `config_sql_read_limit_default` (100) | Positive page size. Requests exceeding `config_sql_read_limit_max` (10,000) are rejected. |
| `connection` | `str` | master | Configured database name, e.g. `read` for `config_postgres_url_read` (routes flagged `is_connection_param`; unknown name is 404). The table must be in that database's `control` for the tier (no fallback to master; a database without a schema is 403). |
| `ownership_column` | `str` | `created_by_id` | `/my/object-read` only: `created_by_id` or a column of the table whose `ownership` lists `read`, matched to the logged-in user's ID. |
| `group_column` + `group_values` | `str` + JSON list | none | The first page of each value instead of one list, in one statement (a board: a column per status): `group_column=status&group_values=[1,2,3]` returns `{"groups": {"1": {"obj_list", "after"}, ...}}`, every value present (empty ones too), at most 50 values; filters, `order`, `column` and `limit` apply to each value. A value's next page is a plain read with `filter` `status = 1` added and that value's `after`. Not with `after`, `page` or `relation`; not on array or JSON columns. An index on (`group_column`, the order columns) serves each value without a scan. |

`/public/object-read`, `/private/object-read` and `/admin/object-read` accept the same parameters except `ownership_column`. Public reads require permitted tables and relations; admin reads require admin authorization and do not add user ownership filtering. Blocked columns cannot be explicitly selected or filtered; `column=*` removes them from results.

`/private/user-read` (token) is the user list for any logged-in user: `filter`, `order`, `after`, `page` and `limit` as above, always on `users` and always the `users` columns in `config_users_private_read_column` (`id`, `username`, `name`, `role`, `permissions`, `created_at`, `deactivated_at`). Every other `users` column is blocked from its columns, filters and order, so `filter=["role = 2","deactivated_at is null","username ilike %ann%"]` works and `filter=["mobile ilike %98%"]` is a 400. A project that adds a column to `config_users_private_read_column` makes it readable to every logged-in user.

### Basic selection and sorting

```bash
curl -G "$BASE_URL/my/object-read" \
  -H "Authorization: Bearer $TOKEN" \
  --data-urlencode 'table=tasks' \
  --data-urlencode 'column=id,title,priority,created_by_id' \
  --data-urlencode 'order=priority desc' \
  --data-urlencode 'limit=20'
```

This returns the first 20 tasks created by the logged-in user, highest priority first (ties by `id desc`):

```json
{"status": 1, "message": {"obj_list": [{"id": 41, "title": "...", "priority": 3, "created_by_id": 7}], "after": "[\"2\",\"17\"]"}}
```

### Paging

Every list in Atom pages **after a cursor** by default, and can **jump to a page number** within the first rows; never with a total count. The same rule holds for `object-read`, `/private/user-read`, `table-column-groupby`, `table-column-distinct`, `/my/message-inbox`, `/my/message-thread`, pgweb's rows and every project list route.

| | |
|---|---|
| Request | `limit`, `order` (default `id desc`), and at most one of `after` or `page` (neither: the first page) |
| Response | the rows and `after`: the cursor of the next page, `null` on the last page (also after a `page` jump) |
| Next page | send the response's `after` unchanged, with the same `order`, `limit` and filters |
| Previous page | the client keeps the `after` it sent for each page it has shown (`[null, a1, a2, ...]`) and sends that one again |
| Jump to page N | `page=N` (OFFSET), while `(N - 1) × limit` ≤ `config_page_offset_max` (10,000); then go on with its `after`. Deeper: a 400, use `after` or a filter |

```text
GET /my/object-read?table=task&limit=3                          → ids 7, 6, 5   after ["5"]
GET /my/object-read?table=task&limit=3&after=["5"]              → ids 4, 3, 2   after ["2"]
GET /my/object-read?table=task&limit=3&after=["2"]              → id 1          after null
GET /my/object-read?table=task&limit=3&order=amount desc        → after ["300","9"]   (amount, id of the last row)
GET /my/object-read?table=task&limit=3&page=2                   → ids 4, 3, 2   after ["2"]   (OFFSET 3, then on with after)
```

- **Which way:** the client chooses by the param it sends; the server never counts rows to decide. Use `after` for Next and Previous, infinite scroll, sync and scripts: every page costs what page 1 costs and nothing repeats while rows change. Use `page` only to jump to a page near the start (a page-number box); OFFSET reads every skipped row, so it is capped, the cap checked from the params alone (`(page - 1) × limit`, no query), and a row can repeat or be missed between jumps while data changes. `page` with `after` is a 400 `send page or after, not both`; past the cap, `page reaches past 10,000 rows: page on with after`.

- **What `after` is:** the order's values of the page's last row, `id` last, as JSON text. Treat it as opaque: copy it, never build or read it. A cursor that does not fit the list (another order, edited by hand) is a 400 `after does not belong to this list: start from the first page`; `page` is a 400 too.
- **How it reads:** `WHERE <filters> AND <after the cursor> ORDER BY <order>, id LIMIT limit + 1`. The extra row only says whether a next page exists. The condition is written so an index on the order columns (`btree(col,id)`) starts at the cursor, so page 1,000 costs what page 1 costs, and rows added or deleted meanwhile never repeat or skip. On 5,000,000 rows: 0.2 ms on any page, against 28 ms (`id`) and 234 ms (another column) for `OFFSET` at row 500,000 ([performance.md](performance.md#13-paging-after-a-cursor-60)).
- **The order:** `id` is added last when the order omits it, in the direction of the last column, so every row has exactly one place. Each column keeps its own direction; NULLs go where the order says (`nulls first|last`), else last ascending and first descending (Postgres's own order), and the cursor follows them.
- **In code:** `func_postgres_read(..., after=..., page=...)` returns `{"obj_list", "after"}`. A project's own list route builds its query with `func_page_keys` (the order, checked against the table's columns), `func_page_order_sql` (its `ORDER BY`), `func_page_after_where` (its cursor condition, values bound), `func_page_offset` (the OFFSET of an optional `page`, checked and capped) and `func_page_after_next` (the response's `after` from `limit + 1` rows), and returns `{"rows" or "obj_list", "after"}`.
- **Group-by and distinct:** the cursor is the sort value and the group values (a group appears once, so they identify it as `id` identifies a row): `after=["310","404"]` after `count 310, status 404`. A group-by counts every matching row before it sorts, so its pages cost about the same with or without a cursor.

### Filters: comparisons, text search, lists, ranges, and nulls

Separate list entries are combined with AND. Put spaces between the column, operator, and value. These are supported filter expressions, not arbitrary SQL. An entry that does not parse is rejected with `invalid filter`, never ignored, and repeating a column keeps every condition.

```bash
curl -G "$BASE_URL/my/object-read" \
  -H "Authorization: Bearer $TOKEN" \
  --data-urlencode 'table=tasks' \
  --data-urlencode 'filter=["status = pending","priority >= 2","title ilike %report%"]'
```

Replace the `filter` value with any of these JSON examples. Columns must exist and support the operator for their datatype:

| Purpose | `filter` value |
| :--- | :--- |
| Equality / inequality | `["status = pending","priority != 0"]` |
| Numeric comparisons | `["priority >= 2","priority < 5"]` |
| Case-sensitive pattern | `["title like Report%"]` |
| Case-insensitive pattern | `["title ilike %report%"]` |
| IDs in a set | `["id in 1,2,3"]` |
| Exclude IDs | `["id not in 4,5"]` |
| Inclusive range | `["priority between 2 AND 5"]` |
| Missing value | `["completed_at is null"]` |
| Present value | `["completed_at is not null"]` |
| Null equality | `["completed_at = null"]` → `IS NULL`, `!= null` → `IS NOT NULL`; other operators reject `null` |
| Date/time range | `["created_at >= 2026-09-01T00:00:00Z","created_at < 2026-10-01T00:00:00Z"]` |
| Simple OR | `["status = pending OR status = active","priority >= 2"]` |
| Full-text search | `["search @@ printer working -toner"]` on a `tsvector` column, ranked with `order=search desc` ([crud-search.md](crud-search.md)) |
| Nearest rows | `["embedding <=> [0.12,-0.4,...]"]` on a `vector` column, closest first with `order=embedding` ([crud-vector.md](crud-vector.md)) |

For nested logic, use `_and` / `_or` objects. Leaf values use `operator,value`; list/range values in this form use `|` separators:

```bash
curl -G "$BASE_URL/my/object-read" \
  -H "Authorization: Bearer $TOKEN" \
  --data-urlencode 'table=tasks' \
  --data-urlencode 'filter=[{"_and":[{"_or":[{"status":"=,pending"},{"status":"=,active"}]},{"priority":">=,2"},{"id":"in,1|2|3"}]}]'
```

For array or JSONB columns, use structured expressions to preserve punctuation:

| Column type / purpose | `filter` value |
| :--- | :--- |
| Array contains all values | `[{"tags":"contains,urgent|work"}]` |
| Array overlaps any value | `[{"tags":"overlap,urgent|work"}]` |
| Array contains one value | `[{"tags":"any,urgent"}]` |
| JSONB contains an object | `[{"metadata":"contains,{\"archived\":false}"}]` |
| JSONB contains a key | `[{"metadata":"exists,archived"}]` |

The server appends the ownership condition on `/my/object-read`; client filters do not replace it. Use structured nested logic rather than SQL parentheses for grouped expressions.

### Relations: five-part syntax

Each `relation` item has this format:

```text
source_col,target_table,target_col,op,val
```

| Part | Meaning | Example |
| :--- | :--- | :--- |
| `source_col` | Column in each base record; include it in `column` if selecting fields. | `created_by_id` |
| `target_table` | Related table to read. | `users` |
| `target_col` | Target column matched to the source value. | `id` |
| `op` | `fetch|N`, `count`, `sum`, `avg`, `min`, or `max`. | `fetch|1` |
| `val` | Fetch columns (comma-separated or `*`); aggregate column (`*` is useful for count). | `id,name` |

The first four commas separate the parts; remaining commas belong to `val`. Related rows are fetched in batches for the base rows. There are no `join_table`, `join_column`, or `join_columns` parameters.

**Fetch the creator of each task (many-to-one):**

```bash
curl -G "$BASE_URL/my/object-read" \
  -H "Authorization: Bearer $TOKEN" \
  --data-urlencode 'table=tasks' \
  --data-urlencode 'column=id,title,created_by_id' \
  --data-urlencode 'relation=["created_by_id,users,id,fetch|1,id,name"]'
```

When `target_col` is `id`, a fetched relation is attached as one object (or `null`) under the target table name:

```json
{"id": 12, "title": "Write report", "created_by_id": 7, "users": {"id": 7, "name": "Asha"}}
```

**Fetch up to five comments per task and count all matching comments:**

```bash
curl -G "$BASE_URL/my/object-read" \
  -H "Authorization: Bearer $TOKEN" \
  --data-urlencode 'table=tasks' \
  --data-urlencode 'column=id,title' \
  --data-urlencode 'relation=["id,comments,task_id,fetch|5,id,body,task_id","id,comments,task_id,count,*"]'
```

When `target_col` is not `id`, fetched rows appear as a list under the target table name. Aggregates appear as `<target_table>_<operation>`:

```json
{"id": 12, "title": "Write report", "comments": [{"id": 91, "body": "Ready", "task_id": 12}], "comments_count": 1}
```

**Other aggregates**, assuming comments have a numeric `score` column:

```bash
curl -G "$BASE_URL/my/object-read" \
  -H "Authorization: Bearer $TOKEN" \
  --data-urlencode 'table=tasks' \
  --data-urlencode 'column=id,title' \
  --data-urlencode 'relation=["id,comments,task_id,sum,score","id,comments,task_id,avg,score","id,comments,task_id,min,score","id,comments,task_id,max,score"]'
```

These add `comments_sum`, `comments_avg`, `comments_min`, and `comments_max`. With no matches, count is `0`, other aggregates are `null`, and a to-many fetch is `[]`.

Relation details:

- `fetch` requires an explicit per-source limit, e.g. `fetch|5`, no higher than `config_sql_read_relation_fetch_limit_max` (100 by default). Related rows are ordered by `id desc` independently of the base `order`.
- Include every `source_col` in the base `column` selection; missing source columns are rejected.
- Base `filter`, `after`, and `limit` select base records, not related rows. Relations do not support their own filter or paging.
- Table permissions and blocked-column rules apply. The base ownership filter is not automatically added to related tables; relation rows are selected by the source-to-target key match.
- There are no relation aliases or recursive relation definitions. Fetching the same target table twice overwrites its output key; two aggregates with the same table and operation also share an output key.

### Ownership and database selection

Read received notifications from a configured `read` pool:

```bash
curl -G "$BASE_URL/my/object-read" \
  -H "Authorization: Bearer $TOKEN" \
  --data-urlencode 'table=notification' \
  --data-urlencode 'ownership_column=received_by_id' \
  --data-urlencode 'filter=["read_at is null"]' \
  --data-urlencode 'column=id,title,received_by_id,read_at' \
  --data-urlencode 'connection=read' \
  --data-urlencode 'limit=20'
```

`connection=read` requires a configured named database; omit it for master. Base reads and relations use the selected pool. For `received_by_id`, tables with `id` and `read_at` automatically schedule mark-as-read updates for the rows returned, on the database it read from. Include `id` in the projection for that update.

### All main parameters together

```bash
curl -G "$BASE_URL/my/object-read" \
  -H "Authorization: Bearer $TOKEN" \
  --data-urlencode 'table=tasks' \
  --data-urlencode 'ownership_column=assigned_to_id' \
  --data-urlencode 'column=id,title,priority,created_by_id,assigned_to_id' \
  --data-urlencode 'filter=["status = active","priority >= 2"]' \
  --data-urlencode 'relation=["created_by_id,users,id,fetch|1,id,name","id,comments,task_id,count,*"]' \
  --data-urlencode 'order=priority desc,id asc' \
  --data-urlencode 'limit=20' \
  --data-urlencode 'connection=read'
```

### Board: the first page of each value (`group_column`)

```bash
# A Kanban board: the first 20 tasks of each status, in one call
curl -G "$BASE_URL/private/object-read" \
  -H "Authorization: Bearer $TOKEN" \
  --data-urlencode 'table=task' \
  --data-urlencode 'group_column=status' \
  --data-urlencode 'group_values=[1,2,3,4,5]' \
  --data-urlencode 'filter=["priority >= 2"]' \
  --data-urlencode 'order=id desc' \
  --data-urlencode 'limit=20'

# Load more in status 2: a plain read with that value's filter and its after
curl -G "$BASE_URL/private/object-read" \
  -H "Authorization: Bearer $TOKEN" \
  --data-urlencode 'table=task' \
  --data-urlencode 'filter=["priority >= 2", "status = 2"]' \
  --data-urlencode 'order=id desc' \
  --data-urlencode 'limit=20' \
  --data-urlencode 'after=<groups.2.after>'
```

Returns `{"groups": {"1": {"obj_list": [...], "after": "..."}, "2": {...}, ...}}`, one key per value in the order sent, empty values included. The same works on `/my`, `/public` and `/admin` object-read. Other uses: latest rows per user (`assigned_to_id`), per country, per category, per chat.

### CSV export (`GET /*/object-read-export`)

Each object-read route has a CSV export with the same access and rules, downloaded as `<table>.csv`:

| Export | Access | Rows |
|---|---|---|
| `/my/object-read-export` | token | the caller's rows (ownership condition from the token; accepts `ownership_column`) |
| `/private/object-read-export` | token | tables in the private read policy |
| `/public/object-read-export` | none | tables in the public read policy |
| `/admin/object-read-export` | the route's id in `users.permissions` | tables in `control.tier.admin.read` (Atom's master: `["*"]`, every table) |

They accept `table`, `filter`, `order`, `column`, and `connection` with the same meaning as the matching object-read route, plus an optional `limit` (rows wanted, 1 to `config_export_limit`; larger is a 400), and nothing else: no `after` or `relation`. Blocked columns such as `password` are never exported, including by admins.

```bash
curl -G "$BASE_URL/my/object-read-export" \
  -H "Authorization: Bearer $TOKEN" \
  --data-urlencode "table=task" \
  --data-urlencode "column=id,title,status,created_at" \
  --data-urlencode 'filter=["status = 2"]' \
  -o task.csv
```

The export is one query read with a cursor in a read-only transaction and streamed in 64 KB chunks, up to `config_export_limit` rows (default 1,000,000), whatever the sort: no count, no `OFFSET`, flat memory, and one snapshot, so rows added during the download never repeat or shift. Invalid input returns a normal JSON error before the download starts. Every export in Atom and in projects goes through the same functions (`func_postgres_export`, `func_mssql_export`, `func_clickhouse_export`). Dates are ISO 8601, JSON and array columns are JSON text, and text starting with `=`, `+`, `-`, `@`, tab, or carriage return gets a leading `'` so spreadsheets show it instead of running it as a formula. Unlike `/my/object-read`, `/my/object-read-export` with `received_by_id` does not mark messages as read.

### Distinct and group-by (separate admin endpoints)

These are not `object-read` parameters. Each exists under `/public`, `/private` and `/admin` (`table-column-distinct`, `table-column-groupby`), with the same table access as that tier's object-read; the examples use the admin ones:

```bash
# Distinct values of one column
curl -G "$BASE_URL/admin/table-column-distinct" \
  -H "Authorization: Bearer $TOKEN" \
  --data-urlencode 'table=tasks' \
  --data-urlencode 'col=status' \
  --data-urlencode 'order=item asc' \
  --data-urlencode 'limit=20'

# Count tasks per status
curl -G "$BASE_URL/admin/table-column-groupby" \
  -H "Authorization: Bearer $TOKEN" \
  --data-urlencode 'table=tasks' \
  --data-urlencode 'col=["status"]' \
  --data-urlencode 'agg=count' \
  --data-urlencode 'agg_col=*' \
  --data-urlencode 'filter=["priority >= 2"]' \
  --data-urlencode 'order=count desc' \
  --data-urlencode 'limit=20'
```

Distinct returns `{"item_list", "after"}`, group-by `{"obj_list", "after"}`; the next page sends that `after` ([Paging](#paging)). Both accept optional `connection` and `filter`. Distinct takes a string `col`; group-by takes a JSON list `col` and supports `agg=count|sum|avg|min|max`. For a numeric sum, use `agg=sum&agg_col=priority&order=sum desc`.


### Which route for which screen

Use these before writing a project route; most screens need nothing else.

| Screen | Route | Key params |
|---|---|---|
| A list or table, filtered, sorted, paged | `object-read` | `table`, `filter`, `order`, `column`, `limit`, `after` |
| A board, or the latest rows per person, country or category | `object-read` | `group_column`, `group_values` |
| Counts or totals per value (dashboard cards, charts, calendar) | `table-column-groupby` | `col` (one or more columns), `agg`, `filter` |
| The values of a dropdown | `table-column-distinct` | `col`, `filter`, `limit`, `after` |
| CSV download of a list | `object-read-export` | the same as the list |
| Users of the app (user management) | `/private/user-read` | `filter`, `limit`, `after`; the `config_users_private_read_column` columns |
| Create, change, delete your own rows | `/my/object-create`, `/my/object-update`, `/my/object-delete` | `table`; update and delete only the caller's rows |
| Selected users read, change or delete anyone's rows (a support team, a shared task list) | `/admin/object-create`, `-read`, `-read-export`, `-update`, `-delete` | `table`; the user holds that route's id in `users.permissions` |

Pick the tier by who calls: `/my` (own rows), `/private` (any logged-in user, all rows), `/public` (no login), `/admin` (root and users granted the route's id); the table must be in that tier's list in `control.tier` (`tier.admin` in Atom's master is `["*"]`, every table). Hide columns with `read_blocked` on the column. Write a project route only for joins, several different lists in one statement, computed filters or business checks.

---

## 5. Record Updating (`PUT /*/object-update`)

Executes single or bulk updates in one transaction, up to 5,000 rows per statement.

### Features:
- **Bulk Updates**: Each row can get different values. When every updated column has a simple type (numbers, boolean, text, uuid, dates and times), each column is sent as one array and joined on `id` (`UPDATE ... FROM unnest($1::bigint[], $2::text[], ...)`), so cost grows in a straight line with the rows; JSON, array and PostGIS columns use a `CASE` per column. If an `id` repeats in one request, its first values are used.
- **Audit Stamping**: Stamps `updated_by_id = current_user.id` (the table needs that column) and the database trigger sets `updated_at` (`control.global.is_updated_at_set`). Audit and `write_blocked` columns in the body are refused (400).
- **Ownership Verification**: `/my/object-update` defaults to `created_by_id` and accepts only a column whose `ownership` lists `update`. The selected column is matched to the authenticated user ID.

### Request Example:
```bash
curl -X PUT "http://localhost:8000/my/object-update?table=tasks"   -H "Authorization: Bearer <token>"   -H "Content-Type: application/json"   -d '{"obj_list": [
        {"id": 1, "title": "Updated Task 1", "status": "done"},
        {"id": 2, "title": "Updated Task 2", "status": "in_progress"}
      ]}'
```

To update a task assigned to the current user:

```bash
curl -X PUT "http://localhost:8000/my/object-update?table=task&ownership_column=assigned_to_id" \
  -H "Authorization: Bearer <token>" \
  -H "Content-Type: application/json" \
  -d '{"id": 135, "status": 2}'
```

The effective condition is `id = 135 AND assigned_to_id = current_user.id`. If ownership does not match, the returned updated-ID list does not contain that ID. Supplying an ownership column that is not allowed for updates, or that does not exist on the table, is rejected. `table=users` is refused (`write disabled for table: users`): a user changes their account with `/my/user-update`.


### Anyone's rows, for selected users (the admin object routes)

A user granted an admin object route's id may call it, whatever their role: 67 `/admin/object-read`, 65 `-create`, 66 `-update`, 72 `-delete`; nobody but root holds them until granted. The route works on the tables in `control.tier.admin.read`, `create`, `update` or `delete` of the database it runs on (Atom's master: `["*"]`, every table; `users` is never written through it); protected columns cannot change, `created_by_id`/`updated_by_id` is the caller, the batch limit applies. A grant is the whole route, every table its admin list opens ([auth-permission.md](auth-permission.md#admin-routes-one-id-each)).

```bash
# grant a user update and delete of anyone's rows (an admin, PUT /admin/user-update)
curl -X PUT "$BASE_URL/admin/user-update" -H "Authorization: Bearer $ADMIN_TOKEN" -H "Content-Type: application/json" -d '{"id": 4, "permissions": [66, 72]}'
```

---

## 6. Record Deletion (`POST/DELETE /*/object-delete*`)

Atom supports ID-targeted deletions as well as guarded bulk table purges.

### 1. Delete Specific Records by ID (`POST /my/object-delete`)
Body contains an explicit array of integer `ids`:
```json
{"table": "test", "ids": [1, 2, 3]}
```
For ordinary tables, deletes rows where `id = ANY()` AND `created_by_id = current_user.id` by default; the table must be in `control.tier.my.delete`. `table=users` is refused: a user deletes their account with `DELETE /my/user-delete`.

### 2. Delete Consumer / Owned Records (`POST /my/object-delete?ownership_column=received_by_id`)
Pass the optional `ownership_column` query parameter to select a column whose `ownership` lists `delete`; it defaults to `created_by_id` when omitted. Keep `table` and `ids` in the JSON body, for example `{"table": "message", "ids": [1, 2, 3]}`. Rows must match both a supplied ID and `<ownership_column> = current_user.id`. `table=users` is refused; a user deletes their account with `DELETE /my/user-delete`.

### Soft delete and restore (`?mode=soft`)
`mode` on the delete routes: `hard` (default) deletes the rows; `soft` sets `deleted_at = now()` and `deleted_by_id` = the token's user (and `updated_by_id`) on rows not yet deleted; `restore` sets `deleted_at` (and `deleted_by_id`) back to `NULL`. The table needs a `deleted_at` column (400 otherwise); the request never sends these columns ([audit columns](config.md#column-keys)).

| Route | Modes | Rows |
|---|---|---|
| `POST /admin/object-delete?mode=` | `hard`, `soft`, `restore` | Body `{"table", "ids"}`, any rows |
| `POST /my/object-delete?mode=` | `hard`, `soft` | Body `{"table", "ids"}`, the user's own (by `ownership_column`) |
| `DELETE /admin/user-delete?id=&mode=` | `hard`, `soft`, `restore` | One user (never id 1) |
| `DELETE /my/user-delete?mode=` | `hard`, `soft` | The user's own account; only an admin restores it |

### 3. Bulk Wipe User Records (`DELETE /my/object-delete-all`)
Wipes all records belonging to the current user in a table in batches capped by `config_batch_item_limit` (1,000 by default) to prevent database locks and gateway timeouts on very large tables. Guarded by:
- The table must be in `control.tier.my.delete_all`.
- The ownership column must be `created_by_id` or a column of the table whose `ownership` lists `delete`.

The optional `ownership_column` query parameter defaults to `created_by_id`. Rows must belong to the logged-in user through the selected column. Bulk deletion of `users` is always rejected.

**Response Format**:
```json
{
  "status": 1,
  "message": {
    "deleted_count": 1000,
    "has_more": true
  }
}
```
The client can call the exact same endpoint in a loop while `has_more` is `true`. No extra pagination parameters are needed from the client.

### 4. User Account Deletion

The generic object APIs never write `users`: they refuse `table=users` (`write disabled for table: users`). Users are created, updated and deleted with `/admin/user-create`, `/admin/user-update`, `/admin/user-delete`, `/my/user-update` and `/my/user-delete` (see [Managing Users](auth.md#4-managing-users)); `/admin/object-read?table=users` still reads them.
