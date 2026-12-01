# Write mode

When the rows of an object create or update are written: `?mode=` on the five object write routes. One param for one choice; the default writes in the request.

| Route | `mode` values (default `now`) |
|---|---|
| `POST /public/object-create`, `/my/object-create`, `/admin/object-create` | `now`, `buffer`, `redis`, `rabbitmq`, `kafka`, `celery` |
| `PUT /my/object-update`, `/admin/object-update` | `now`, `redis`, `rabbitmq`, `kafka`, `celery` |

The broker values are `config_queue_brokers` ([config.md](config.md)): a project that drops one drops it from every route. `?broker=` was removed in Atom 36.0.0 and gets 400 naming its `mode`.

## Values

| Mode | Written | Answer | Lost when | Use for |
|---|---|---|---|---|
| `now` | In the request, one bulk insert or update | The ids | Never once answered | Business data: almost everything |
| `buffer` | In memory, inserted in bulk at the table's `control.table.buffer_limit` or every `config_postgres_buffer_flush_auto_sec` (60), whichever comes first; at shutdown | `buffered` | The process crashes or is killed before a flush (up to one interval per worker) | Many small rows a sender can lose: events, device points, logs |
| `redis`, `rabbitmq`, `kafka`, `celery` | As one job (task `object_create` / `object_update`), written `now` by the broker's consumer process | The broker's answer | Never once queued (the broker keeps it; a failing job is kept as failed after the retries) | Writes that may wait, with the broker already running |

- Every check runs in the request first, whatever the mode: the tier gate, ownership, audit and `write_blocked` columns (400), `deleted_at` stamped ([delete.md](delete.md)). A bad row is never buffered or queued.
- `buffer` and broker modes answer before the rows are in the database: a read right after may not see them, and a row that fails later (a constraint) is counted on Monitor (`buffer_flush`) or kept as a failed job, never shown to the caller.
- Several rows in one request are one insert in every mode: send a list (`obj_list`) rather than one request per row. A consumer writes each job on its own; it does not merge jobs.
- Update has no `buffer`: merging updates in memory would lose data (columns sent by different calls, rows of different owners on `/my`). A broker keeps each job's rows and owner apart and in order.
- No Postgres queue value: queuing a write in the same database only doubles the writes. The Postgres queue is for slow work from a project's own route ([queue.md](queue.md)).

Detail: [buffered writes](database.md#buffered-writes), [queue](queue.md).

```bash
curl -X POST "http://localhost:8000/my/object-create?table=event&mode=buffer" -H "Authorization: Bearer $TOKEN" -H "Content-Type: application/json" -d '{"obj_list": [{"name": "click"}, {"name": "scroll"}]}'
curl -X PUT "http://localhost:8000/admin/object-update?table=report&mode=redis" -H "Authorization: Bearer $TOKEN" -H "Content-Type: application/json" -d '{"id": 7, "status": 2}'
```
