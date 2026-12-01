# Delete

A delete deletes. A soft delete, a restore or a deactivation changes a column, so it is an update.

| Want | Route | Send |
|---|---|---|
| Delete rows | `DELETE /my/object-delete`, `/admin/object-delete` | `table`, `ids` |
| Delete a user | `DELETE /my/user-delete` (own account), `/admin/user-delete` | `id` (admin) |
| Soft delete | `PUT /my/object-update`, `/admin/object-update`, `/my/user-update`, `/admin/user-update` | `{"id": 5, "deleted_at": <any value>}` |
| Restore | the same update routes | `{"id": 5, "deleted_at": null}` |
| Deactivate, reactivate a user | `PUT /admin/user-update` | `deactivated_at`: any value, or `null` |

`mode` was removed from the delete routes in Atom 36.0.0: a delete with `mode` gets 400, never a hard delete.

## Delete

The rows are removed. The database guards it:
- `control.row.delete_disabled` lists tables whose rows are never deleted; `control.row.delete_max` caps rows per statement ([config.md](config.md#control)).
- `/my` deletes only the caller's rows (`ownership_column`, [ownership.md](ownership.md)); `/my/object-delete-all` deletes them all, page by page ([crud.md](crud.md#delete)).
- Users need two switches: `config_is_user_delete=true`, and `users` out of `control.row.delete_disabled` (listed by default). The root user (id 1) is never deleted (403).

## Soft delete and restore

`deleted_at` is the one audit column an update may send. Atom replaces the value, never trusting the request:

| Sent | Stored |
|---|---|
| Any value (a timestamp, `true`, a CSV cell) | `deleted_at` = the database's `now()`, `deleted_by_id` = the caller; a row already deleted keeps its first deletion |
| `null` (or an empty CSV cell) | `deleted_at` and `deleted_by_id` = `NULL` |

- It needs the table in `control.tier.<tier>.delete` as well as `update` (403): editing a row does not grant deleting it. `/my` reaches only the caller's rows, by the update's `ownership_column`.
- The table needs `deleted_at` (400 otherwise); `deleted_by_id` is set when the table has it and is never sent (400).
- Rows of one update share their keys, so send `deleted_at` on every row of the list (a bulk soft delete is one update).
- Works with every write mode ([write-mode.md](write-mode.md)): the values are stamped in the request, before a job is queued.
- A CSV `update` with a `deleted_at` column does the same; a CSV `delete` deletes ([admin.md](admin.md)).

Users: a user soft deletes their own account with `/my/user-update`; only an admin restores it (a deleted user cannot log in). An admin never changes their own `deleted_at`, and the root user's never changes (403). Logs and cleanup: `log_users_delete` records each soft delete, restore and delete (`config_is_users_delete_log`), and `script/worker_users_delete.py` purges a soft-deleted user's data after `config_retention_day_user_soft_deleted` days ([auth.md](auth.md#managing-users)).

## Reading

Object reads return soft-deleted rows like any other: a page filters on `deleted_at` (`filter=["deleted_at is null"]`). Logins refuse a soft-deleted user with 403 `account deleted`, a deactivated one with `account deactivated` ([auth.md](auth.md)).

```bash
curl -X PUT "http://localhost:8000/my/object-update?table=task" -H "Authorization: Bearer $TOKEN" -H "Content-Type: application/json" -d '{"obj_list": [{"id": 1, "deleted_at": "now"}, {"id": 2, "deleted_at": "now"}]}'
curl -X PUT "http://localhost:8000/admin/object-update?table=task" -H "Authorization: Bearer $TOKEN" -H "Content-Type: application/json" -d '{"id": 1, "deleted_at": null}'
curl -X DELETE "http://localhost:8000/my/object-delete?table=task&ids=1,2" -H "Authorization: Bearer $TOKEN"
```
