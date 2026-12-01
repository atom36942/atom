# Ownership

How `/my/object-*` limits a user to their own rows. The client may pick which ownership column to match; the user id always comes from the verified token, and the server adds `WHERE "<ownership_column>" = <token user id>` to the SQL.

## Routes

| Route | Ownership |
|---|---|
| `POST /my/object-create` | Always stamps `created_by_id`; no `ownership_column` |
| `GET /my/object-read`, `/my/object-read-export` | `created_by_id`, or a column whose `ownership` lists `read` |
| `PUT /my/object-update` | `created_by_id`, or a column whose `ownership` lists `update` |
| `DELETE /my/object-delete?table=&ids=` | `created_by_id`, or a column whose `ownership` lists `delete`; a soft delete is an update sending `deleted_at` ([delete.md](delete.md)) |
| `DELETE /my/object-delete-all` | The same `delete` owners, plus `control.tier.my.delete_all` |

Each action also needs the table in its `control.tier.my` list, else 403 ([control](config.md#control)). A column the table lacks, or whose `ownership` does not list the action, is refused (403).

```http
PUT /my/object-update?table=task&ownership_column=assigned_to_id
{"id": 135, "status": 2}
```
runs `UPDATE task SET status = 2, updated_by_id = <user> WHERE id = 135 AND assigned_to_id = <user> RETURNING id`.

## Setting it

`ownership` is a column key listing the `/my` actions that may find a user's rows by that column; `created_by_id` is always an owner and takes no key:
```python
{"name": "assigned_to_id", "datatype": "bigint", "index": ["btree(assigned_to_id)"], "ownership": ["read", "update"]},
```
Atom's own: `message.received_by_id` and `notification.received_by_id` `["read", "delete"]`; `log_users_password.user_id` and `log_users_delete.user_id` `["read"]`.

List an action only when the column's meaning grants it: `assigned_to_id` (responsible: read, update), `received_by_id` (received: read, delete, not update), `user_id` (broad: read only).

The users-delete worker uses only the `delete` owners (and `created_by_id`) to find a deleted user's rows in master's tables that have `deleted_at`.

## Results

- Update returns the ids actually updated, delete the number deleted: a row that is not the caller's is skipped, not an error. A client needing all-or-nothing checks the result.
- `received_by_id` reads mark the returned rows read (tables with `id` and `read_at`), in the background, on the database they were read from (a read-only replica refuses it, so read messages from master); `id` must be among the read columns. The export does not mark them.
- `users` is refused by the object routes: `/my/user-update` and `/my/user-delete` change the caller's account.
- `/private` and `/admin` have no ownership condition ([tier.md](tier.md)).
