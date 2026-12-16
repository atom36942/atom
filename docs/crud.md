# CRUD

The generic table routes: create, read (filters, relations, paging, boards), export, group-by, distinct, update and delete on any table a schema opens, under the four [tiers](tier.md).

## Access

Tiers: `/my/object-*` (the caller's own rows, [ownership.md](ownership.md)), `/public/object-*` (no login), `/private/object-*` (any logged-in user, read only), `/admin/object-*` (users granted the route's id). Each schema's `control.tier` lists the tables each tier may use per action (`"tier": {"public": {"read": ["task"]}, "my": {"create": ["task"]}, "admin": {"read": ["*"]}}`); a table not listed is 403, `/admin` included, and so is every table of a database without a schema ([control](config.md#control)). `["*"]` is allowed only in the admin lists. A `relation=` read needs the tier's `read` on every joined table. Every table route takes `?connection=<name>` ([database.md](database.md#picking-a-database-per-request-connectionname)).

The object routes never write `users` (`write disabled for table: users`): users change through the user routes ([auth.md](auth.md#managing-users)); `/admin/object-read?table=users` still reads them.

### Which route for which screen

| Screen | Route | Key params |
|---|---|---|
| A list or table, filtered, sorted, paged | `object-read` | `table`, `filter`, `order`, `column`, `limit`, `after` |
| A board, or the latest rows per person, country or category | `object-read` | `group_column`, `group_values` |
| Counts or totals per value (cards, charts, calendar) | `table-column-groupby` | `column`, `agg`, `agg_column`, `filter` |
| The values of a dropdown | `table-column-distinct` | `column`, `filter`, `limit`, `after` |
| CSV download of a list | `object-read-export` | the same as the list |
| Users of the app | `/private/user-read` | `filter`, `limit`, `after` |
| Create, change, delete your own rows | `/my/object-create`, `/my/object-update`, `/my/object-delete` | `table` |
| Selected users change anyone's rows (a support team) | `/admin/object-create`, `-read`, `-read-export`, `-update`, `-delete` | `table`; the route's id in `users.permissions` |

Hide columns with `read_blocked`. Write a project route only for joins, several lists in one statement, computed filters or business checks.

## Create

`POST /<tier>/object-create?table=<t>` (`/my`, `/public`, `/admin`), body one object or `{"obj_list": [...]}`; returns the new ids.
- At most `config_batch_items_max` rows (1,000); rows of one request must have the same keys.
- `/my` and `/admin` stamp `created_by_id` with the caller (`/public`: the caller when logged in, else empty); the database fills `created_at`. `/my` and `/public` need a `created_by_id` column (400); `/admin` sets `created_by_id` / `updated_by_id` only when the table has them.
- Refused (400): audit columns in the body (`created_at`, `created_by_id`, `updated_at`, `updated_by_id`, `deleted_at`, `deleted_by_id`) and columns whose `write_blocked` lists the tier ([column keys](config.md#column-keys)); a column's `regex` is checked on create and update.
- `mode`: `now` (default), `buffer` (kept in memory, inserted in bulk later) or a broker (`redis`, ...: written by a consumer) ([write-mode.md](write-mode.md)). `?is_background=1` runs the write after the answer (opted in on `/my` and `/admin` create and update).

```bash
curl -X POST "http://localhost:8000/my/object-create?table=task" -H "Authorization: Bearer $TOKEN" -H "Content-Type: application/json" -d '{"title": "Write docs", "priority": 1}'
curl -X POST "http://localhost:8000/my/object-create?table=event&mode=buffer" -H "Authorization: Bearer $TOKEN" -H "Content-Type: application/json" -d '{"obj_list": [{"name": "click"}, {"name": "scroll"}]}'
```

## Read

`GET /<tier>/object-read`. Use `curl -G --data-urlencode` for values with spaces, JSON, commas or `%`; send `filter` and `relation` as JSON lists.

| Param | Default | Meaning |
|---|---|---|
| `table` | required | |
| `column` | `*` | Comma-separated columns (`column`, not `columns`); `*` leaves out blocked, tsvector and vector columns |
| `filter` | `[]` | Conditions, below |
| `relation` | `[]` | Related rows or aggregates, below |
| `order` | `id desc` | `col [asc\|desc] [nulls first\|last]`, comma-separated, each its own direction; `id` added last. Not on array, JSON or blocked columns |
| `after` / `page` | first page | [Paging](#paging) |
| `limit` | `config_sql_read_rows_default` (100) | Up to `config_sql_read_rows_max` (10,000) |
| `connection` | master | Database name |
| `ownership_column` | `created_by_id` | `/my` only ([ownership.md](ownership.md)) |
| `group_column` + `group_values` | | A board, [below](#board) |

Response: `{"obj_list": [...], "after": ...}`. Blocked columns cannot be selected, filtered or sorted.

`/private/user-read` (token) lists users for any logged-in user: `filter`, `order`, `after`, `page`, `limit`, always the `config_users_private_read_column` columns; any other `users` column in a filter or order is a 400.

### Paging

Every list in Atom pages after a cursor by default and can jump to a page number near the start; never with a total count. The same holds for `object-read`, `/private/user-read`, `table-column-groupby`, `table-column-distinct`, `/my/message-inbox-read`, `/my/message-thread-read`, PgWeb's rows and every project list route.

| | |
|---|---|
| Request | `limit`, `order`, and at most one of `after` or `page` (neither: first page) |
| Response | the rows and `after`: the next page's cursor, `null` on the last page |
| Next page | send `after` back unchanged, with the same `order`, `limit` and filters |
| Previous page | the client keeps the `after` it sent for each page (`[null, a1, a2, ...]`) |
| Jump to page N | `page=N` (OFFSET) while `(N - 1) × limit` ≤ `config_page_offset_max` (10,000); deeper is a 400, continue with `after` |

```text
GET /my/object-read?table=task&limit=3                    → ids 7, 6, 5   after ["5"]
GET /my/object-read?table=task&limit=3&after=["5"]        → ids 4, 3, 2   after ["2"]
GET /my/object-read?table=task&limit=3&after=["2"]        → id 1          after null
GET /my/object-read?table=task&limit=3&order=amount desc  → after ["300","9"]   (amount, id of the last row)
GET /my/object-read?table=task&limit=3&page=2             → ids 4, 3, 2   after ["2"]
```

- `after` is the last row's order values, `id` last, as JSON text: opaque, copy it. One that does not fit the list is 400 `after does not belong to this list: start from the first page`; `page` with `after` is 400 `send page or after, not both`.
- SQL: `WHERE <filters> AND <after the cursor> ORDER BY <order>, id LIMIT limit + 1` (the extra row says whether a next page exists), so an index on the order columns (`btree(col,id)`) starts at the cursor: page 1,000 costs what page 1 costs, and rows added meanwhile never repeat or skip. OFFSET and `limit` are bound parameters.
- `id` is added last in the direction of the last column; NULLs go where the order says, else Postgres's default, and the cursor follows them.
- Group-by and distinct: the cursor is the sort value and the group values (`after=["310","404"]`); a group-by counts every matching row first, so its pages cost about the same either way.
- In code: `func_postgres_read(..., after=, page=)` returns `{"obj_list", "after"}`. A project list route uses `func_postgres_page_keys`, `func_postgres_page_order_sql`, `func_postgres_page_after_where`, `func_postgres_page_offset` and `func_postgres_page_after_next`, and returns `{"rows" or "obj_list", "after"}`.

### Filters

Entries are combined with AND; spaces between column, operator and value. An entry that does not parse is 400 `invalid filter`, never ignored.

| Purpose | `filter` |
|---|---|
| Compare | `["status = pending","priority >= 2","priority != 0"]` |
| Pattern | `["title like Report%"]`, `["title ilike %report%"]` |
| In a set | `["id in 1,2,3"]`, `["id not in 4,5"]` (one bound array) |
| Range | `["priority between 2 AND 5"]` |
| Null | `["done_at is null"]`, `["done_at is not null"]`; `= null` / `!= null` mean the same, other operators refuse `null` |
| Time range | `["created_at >= 2026-09-01T00:00:00Z","created_at < 2026-10-01T00:00:00Z"]` |
| OR | `["status = pending OR status = active"]`: split on OR outside quotes only when every part is a filter |
| Full-text | `["search @@ printer working -toner"]` ([crud-search.md](crud-search.md)) |
| Nearest | `["embedding <=> [0.12,-0.4,...]"]` ([crud-vector.md](crud-vector.md)) |

Commas and AND split values only for `in`, `not in`, `between`, `overlap` and array `contains`. Nested logic uses objects, `operator,value` with `|` between list values:
```text
filter=[{"_and":[{"_or":[{"status":"=,pending"},{"status":"=,active"}]},{"priority":">=,2"},{"id":"in,1|2|3"}]}]
```
Arrays and JSONB: `[{"tags":"contains,urgent|work"}]`, `[{"tags":"overlap,urgent|work"}]`, `[{"tags":"any,urgent"}]`, `[{"metadata":"contains,{\"archived\":false}"}]`, `[{"metadata":"exists,archived"}]`. On `/my` the ownership condition is always added.

### Relations

Each item is `source_col,target_table,target_col,op,val`; the first four commas split the parts, the rest belong to `val`.

| Part | Meaning |
|---|---|
| `source_col` | Column of the base row; it must be in `column` |
| `target_table`, `target_col` | The related table and the column matched to the source value |
| `op` | `fetch\|N` (N ≤ `config_sql_read_relation_rows_max`, 100), `count`, `sum`, `avg`, `min`, `max` |
| `val` | Fetched columns (`*` or a list), or the aggregate column |

```bash
curl -G "$BASE_URL/my/object-read" -H "Authorization: Bearer $TOKEN" --data-urlencode 'table=task' --data-urlencode 'column=id,title,created_by_id' \
  --data-urlencode 'relation=["created_by_id,users,id,fetch|1,id,name","id,comment,task_id,fetch|5,id,body,task_id","id,comment,task_id,count,*"]'
```
```json
{"id": 12, "title": "Write report", "created_by_id": 7, "users": {"id": 7, "name": "Asha"}, "comment": [{"id": 91, "body": "Ready", "task_id": 12}], "comment_count": 1}
```
- `target_col` `id`: one object (or `null`) under the table name; otherwise a list (`[]` when none). Aggregates are `<table>_<op>`: count `0`, others `null` when none.
- Related rows are fetched in batches, `id desc`; `filter`, `after` and `limit` apply to base rows only. Table access and blocked columns apply; the base ownership condition does not.
- No aliases: the same table fetched twice shares one output key.

### Board

`group_column` + `group_values` return the first page of each value in one statement: `group_column=status&group_values=[1,2,3]` → `{"groups": {"1": {"obj_list", "after"}, ...}}`, every value present (empty ones too), at most 50 values, deduplicated (`1` and `"1"` are one), `null` refused. Filters, `order`, `column` and `limit` apply to each value. A value's next page is a plain read with `filter` `status = 1` added and that value's `after`. Not with `after`, `page` or `relation`, nor on array or JSON columns. An index on (`group_column`, order columns) serves each value without a scan.

## Export

`GET /<tier>/object-read-export` streams the matching rows as `<table>.csv`, with the access of the tier's object-read (`/my` takes `ownership_column` and does not mark messages read). Params: `table`, `filter`, `order`, `column`, `connection`, optional `limit` (1 to `config_export_rows_max`, 1,000,000), `label` and `relation`; no `after`. Blocked columns (`password`) are never exported.
- `label=true`: a column with an `int_mapping` is written as the word of its code (`status` 2 → `Approved`), the same words `/info` gives pages; a code without a word stays the number, null stays empty. `filter` and `order` still take codes.
- `relation`: a read's relation strings, each one column after the row's, in the same query (the file still streams): `fetch` with one column is that column of the matching row, named `<source_col>_<column>` (`created_by_id,users,id,fetch,username` → `created_by_id_username`, empty when none); `count`, `sum`, `avg`, `min`, `max` are `<table>_<op>`. A list of rows (`fetch|5`, several columns) is refused. Table access and blocked columns apply as in a read.

```bash
curl -G "$BASE_URL/admin/object-read-export" -H "Authorization: Bearer $TOKEN" --data-urlencode 'table=task' --data-urlencode 'label=true' \
  --data-urlencode 'relation=["created_by_id,users,id,fetch,username","assigned_to_id,users,id,fetch,username"]'
```

One query in a read-only transaction, read in batches of 5,000 rows and streamed: no count, no OFFSET, flat memory, one snapshot. Bad input is a JSON error before the download starts. Dates are ISO 8601, JSON and arrays JSON text, and text starting with `=`, `+`, `-`, `@`, tab or carriage return gets a leading `'`. Every export (Atom's and projects') goes through `func_postgres_export`, `func_mssql_export` or `func_clickhouse_export`.

## Group-by and distinct

`table-column-groupby` and `table-column-distinct` exist under `/public`, `/private` and `/admin`, with the tier's object-read access, and take `filter`, `connection`, `limit` (default 1,000), `after`, `page`.

| Route | Params | Returns |
|---|---|---|
| `table-column-groupby` | `column` (JSON list), `agg` (`count`, `sum`, `avg`, `min`, `max`), `agg_column` (`*`), `order` (`count desc`) | `{"obj_list", "after"}` |
| `table-column-distinct` | `column` (one; an array column gives its elements), `order` (`item asc` or `item desc`) | `{"item_list", "after"}` |

```bash
curl -G "$BASE_URL/admin/table-column-groupby" -H "Authorization: Bearer $TOKEN" --data-urlencode 'table=task' --data-urlencode 'column=["status"]' --data-urlencode 'agg=sum' --data-urlencode 'agg_column=priority' --data-urlencode 'order=sum desc'
```
`?is_disable_cache=1` skips the response cache on the `/private` and `/admin` ones.

## Update

`PUT /<tier>/object-update?table=<t>` (`/my`, `/admin`), body one object or `{"obj_list": [...]}`, each with `id`. Returns the list of updated ids (`[]` when none matched).
- One transaction. When every updated column has a simple type, each column is one array joined on `id` (`UPDATE ... FROM unnest(...)`); JSON, array and PostGIS columns use a `CASE`. A repeated `id` keeps its first values.
- Stamps `updated_by_id` (the table needs it); the trigger sets `updated_at` (`control.global.is_updated_at_set`). Audit and `write_blocked` columns are refused.
- `/my` matches `<ownership_column> = caller`: a row that is not the caller's is simply not in the returned ids.

```bash
curl -X PUT "http://localhost:8000/my/object-update?table=task" -H "Authorization: Bearer $TOKEN" -H "Content-Type: application/json" -d '{"obj_list": [{"id": 1, "status": 2}, {"id": 2, "status": 3}]}'
```

## Delete

| Route | Params | Rows |
|---|---|---|
| `DELETE /my/object-delete` | `table`, `ids` (`1,2,3` or a JSON list), `ownership_column` | The caller's, in `control.tier.my.delete` |
| `DELETE /admin/object-delete` | `table`, `ids` | Any, in `control.tier.admin.delete` |
| `DELETE /my/object-delete-all` | `table`, `ownership_column` | All the caller's rows, in `control.tier.my.delete_all`, `config_batch_items_max` per call: `{"deleted_count", "has_more"}`; call again while `has_more` |

A delete always deletes. A soft delete or restore is an update sending `deleted_at` (any value, or `null`): Atom stores `now()` and `deleted_by_id` ([delete.md](delete.md)). Users are deleted with `/my/user-delete` and `/admin/user-delete` ([auth.md](auth.md#managing-users)).

```bash
curl -X DELETE "http://localhost:8000/my/object-delete?table=notification&ids=10,11&ownership_column=received_by_id" -H "Authorization: Bearer $TOKEN"
```

## Admin object routes

Ids 67 `/admin/object-read`, 65 `-create`, 66 `-update`, 72 `-delete`: nobody but root holds them until granted (`PUT /admin/user-update` with `{"id": 4, "permissions": [66, 72]}`), whatever the user's role. A grant is the whole route, every table its admin list opens ([auth-permission.md](auth-permission.md#admin-routes-one-id-each)).
