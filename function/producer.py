# import
import asyncio
from typing import Any
import orjson
from .client import func_client_check

# function
QUEUE_POSTGRES_INSERT = "WITH job AS (INSERT INTO queue_job (task, payload) VALUES ($1, $2::jsonb) RETURNING id) SELECT (SELECT id FROM job), pg_notify('atom_queue_job', $1)"    # the notify channel is QUEUE_POSTGRES_NOTIFY

async def func_producer_send_postgres(*, client: Any, task: str, payload: dict) -> int:
    """A queue_job row for task: its id; the notify wakes the task's consumers when the insert commits."""
    return await client.fetchval(QUEUE_POSTGRES_INSERT, task, orjson.dumps(payload).decode())

async def func_producer_send_celery(*, client: Any, task: str, payload: dict) -> str:
    """A Celery job on queue task: its id (Celery's client is sync: sent from a thread)."""
    return (await asyncio.to_thread(client.send_task, task, kwargs=payload, queue=task)).id

async def func_producer_send_rabbitmq(*, client: Any, task: str, payload: dict) -> Any:
    """A persistent RabbitMQ message on queue task."""
    import aio_pika
    return await client.default_exchange.publish(aio_pika.Message(body=orjson.dumps(payload), delivery_mode=aio_pika.DeliveryMode.PERSISTENT), routing_key=task)

async def func_producer_send_kafka(*, client: Any, task: str, payload: dict) -> Any:
    """A Kafka message on topic task."""
    return await client.send_and_wait(task, orjson.dumps(payload))

async def func_producer_send_redis(*, client: Any, task: str, payload: dict) -> int:
    """A Redis job on list task, with its attempt count."""
    return await client.lpush(task, orjson.dumps({"payload": payload, "attempt": 0}))

PRODUCER = {"postgres": func_producer_send_postgres, "redis": func_producer_send_redis, "rabbitmq": func_producer_send_rabbitmq, "kafka": func_producer_send_kafka, "celery": func_producer_send_celery}    # one send per broker

async def func_producer_send(*, broker: str, client_celery_producer: Any, client_kafka_producer: Any, client_rabbitmq_producer: Any, client_redis_producer: Any, task: str, payload: dict, client_postgres: Any = None) -> Any:
    """Send payload for task on broker through its own client (PRODUCER): postgres (a queue_job row; returns its id), redis, rabbitmq, kafka or celery."""
    if broker not in PRODUCER: raise Exception(f"invalid broker: {broker}. allowed: {list(PRODUCER)}")
    client = {"postgres": client_postgres, "redis": client_redis_producer, "rabbitmq": client_rabbitmq_producer, "kafka": client_kafka_producer, "celery": client_celery_producer}[broker]
    return await PRODUCER[broker](client=func_client_check(client=client, name="postgres" if broker == "postgres" else f"{broker} producer"), task=task, payload=payload)
