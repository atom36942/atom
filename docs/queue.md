# Queue

Background jobs. Postgres is the default broker (table `queue_job`, no other service, up to a few hundred jobs a second); Redis, RabbitMQ, Kafka and Celery are there for a project that outgrows it. Consumers are separate processes in `script/`.

## Brokers

| Broker | Setting | Producer client | Notes |
|---|---|---|---|
| Postgres (default) | `config_postgres_url_master` | the master pool | Sent by a project's own code (`func_producer_send(broker="postgres", ...)`), run by its own consumer; webhooks use it. Not a `mode` value |
| Redis | `config_redis_url_queue` | `client_redis_dict["queue"]` | Lists; one consumer per task |
| RabbitMQ | `config_rabbitmq_url` | `client_rabbitmq_producer` | Acknowledged queues |
| Kafka | `config_kafka_url` (`config_kafka_username`, `config_kafka_password`) | `client_kafka_producer` | Partitioned log |
| Celery | `config_celery_url` | `client_celery_producer` | Celery workers |

## Sending a job

A broker `mode` on an object create or update (`POST /my/object-create?table=report&mode=redis`, `PUT /admin/object-update?...&mode=kafka`, [write-mode.md](write-mode.md)) sends the write as a job (task `object_create` / `object_update`) and answers at once, after every check of the route. The broker must be in `config_queue_brokers` (`redis`, `rabbitmq`, `kafka`, `celery`); a single create or update on Postgres is written in the request, since queuing it there only adds writes. A request on another database (`?connection=`) puts that database's name in the payload, and the consumer writes there.

In-process instead: `?is_background=true` on a route that opts in (`"is_background": True`; Atom's: `/my/object-create`, `/my/object-update`, `/admin/object-create`, `/admin/object-update`, `/admin/postgres-import`; elsewhere 400). The answer is `202 added in background`, the route runs in a tracked task (cancelled at shutdown), at most `config_background_task_max` per worker (503 past it). Errors are only printed and never retried: use a queue for work that must not be lost.

## Tasks

`func_consumer_tasks` (`function/consumer.py`) maps each task name to its function. A task name says what the job does, `<feature>_<verb>` (`object_create`, `webhook_deliver`); on Postgres it is `queue_job.task`.

| Task | Sent by | Handled by |
|---|---|---|
| `object_create` | `POST /<tier>/object-create?mode=<broker>` | `func_consumer_object_create` |
| `object_update` | `PUT /<tier>/object-update?mode=<broker>` | `func_consumer_object_update` |

A new task is one `func_consumer_<name>(*, payload, context)` plus its line in `func_consumer_tasks`; every broker script then runs it. A project's own consumer goes in `script_extend/` and calls `func_consumer_broker_run` with its own function.

## Consumers

One process per broker and task: `venv/bin/python -m script.consumer_redis object_create` (also `consumer_rabbitmq`, `consumer_kafka`, `consumer_celery`; each file's `# command` lines list its tasks). Each reads its settings with `func_config_read()` (so `config_extend.py` and `.env` apply) and calls `func_consumer_script_run` → `func_consumer_task_run` (opens the Postgres pool, schema cache and password hasher once) → `func_consumer_broker_run(broker, task, broker_settings, setup_callback, execute_callback, concurrency, retry_max, retry_wait_sec)`.

| Setting | Default | Meaning |
|---|---|---|
| `config_queue_concurrency` | 10 | Jobs running at once per consumer |
| `config_queue_retry_max` | 3 | Retries after the first failure |
| `config_queue_retry_wait_sec` | 2 | First retry wait, doubled each time (2, 4, 8 s); the job goes to the back of the queue |

## Delivery

At least once: a job counts as done only after its function returns. After the last retry it is kept with its error, to inspect and send again.

| Broker | Taken | Done | Kept after the last retry |
|---|---|---|---|
| Postgres | oldest due row (`status` 1, `run_at` passed), `FOR UPDATE SKIP LOCKED` in a transaction held until finished; one connection per running job | row deleted; a retry moves `run_at` | the row, `status` 2, with `attempt` and `error` |
| Redis | `BLMOVE` to `<task>_processing`, only when a worker is free | removed from `<task>_processing`; a starting consumer puts back what a stopped one left | list `<task>_failed`: `{"payload", "attempt", "error", "failed_at"}` |
| RabbitMQ | at most `concurrency` unacknowledged | acknowledged (a retry is published again with header `x-attempt`) | queue `<task>_failed`, headers `x-attempt`, `x-error` |
| Kafka | batches of at most `concurrency`, auto-commit off | offsets committed when the whole batch is finished | topic `<task>_failed`, headers `x-attempt`, `x-error` |
| Celery | one job per worker process (`solo` pool), acknowledged late | done; retried by Celery with the same waits | queue `<task>_failed` |

- A job may run twice (a consumer stopping between the work and the "done"): make every job safe to repeat; for creates, a unique column turns a repeat into a failed job instead of a duplicate row.
- Postgres: any number of consumers per task. A new job wakes them through `pg_notify('atom_queue_job', <task>)` on commit, otherwise they look every second. A killed consumer's transaction rolls back and the job waits again. A server `idle_in_transaction_session_timeout` shorter than the longest job makes it run again. Resend a failed job: `UPDATE queue_job SET status = 1, attempt = 0, run_at = now() WHERE id = <id>`.
- Redis: one consumer per task, holding a `<task>_consumer` key renewed every 20 s (60 s expiry). A second one waits as a standby and takes over when the first stops, or within 60 s after a crash; a consumer that finds its task taken after a stall stops taking jobs. Scale with `config_queue_concurrency`, or use RabbitMQ for several consumers. Redis queue lists are not prefixed with the app name: give each app its own `config_redis_url_queue`, and never let that Redis evict keys.
- Kafka: one group per task (`atom_<task>`); its consumers split the partitions. A new group starts at the oldest message.
- Broker errors (a Postgres connection lost, a Redis lock renewal or a requeue failing) are logged and retried with a growing wait (at most 30 s), never a silent stop. A Kafka finish failure exits the consumer so the batch is read again on restart.
- Stopping: SIGTERM or Ctrl+C takes no new job, waits up to 60 s for running ones (`stop_wait_sec`), then exits; a Redis consumer releases its key, and a standby stops at once. A second Ctrl+C exits at once; a job cut short runs again on the next start.

## Buffer flushes

Buffered writes (`mode="buffer"` creates and `log_api` rows) live in each web process and are flushed there, not by a consumer ([database.md](database.md)).
