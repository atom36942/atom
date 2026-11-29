# type: continuous

# command: venv/bin/python -m script.consumer_kafka object_create
# command: venv/bin/python -m script.consumer_kafka object_update

# info: Listens on one Kafka task and runs that task's function (func_consumer_tasks) for each message.

# import
import os
import sys
from dotenv import load_dotenv
from config import config_buffer_rows_max
from config import config_queue_concurrency
from config import config_queue_retry_max
from config import config_queue_retry_wait_sec
from function import func_consumer_tasks
from function import func_consumer_run
from function import func_config_read
from function import func_postgres_schema_dict
from function import func_postgres_table_rule_dict
from function import func_postgres_column_regex_dict

# config
load_dotenv(os.environ.get("ATOM_ENV_FILE", ".env"))
config_postgres_url_master = os.getenv("config_postgres_url_master")
config_kafka_url = os.getenv("config_kafka_url")
config_kafka_username = os.getenv("config_kafka_username")
config_kafka_password = os.getenv("config_kafka_password")

# setting

# logic
def main():
    task = sys.argv[1] if len(sys.argv) > 1 else None    # the task to listen on
    if task not in func_consumer_tasks(): sys.exit(f"Error: task is required. Usage: venv/bin/python -m script.consumer_kafka <{'|'.join(func_consumer_tasks())}>")
    if missing := [key for key, value in (("config_postgres_url_master", config_postgres_url_master), ("config_kafka_url", config_kafka_url)) if not value]: sys.exit(f"Error: {', '.join(missing)} is not set in .env")
    func_consumer_run(broker="kafka", task=task, broker_settings={"config_kafka_url": config_kafka_url, "config_kafka_username": config_kafka_username, "config_kafka_password": config_kafka_password}, postgres_url=config_postgres_url_master, config_postgres_table_rule=func_postgres_table_rule_dict(schemas=(schemas := func_postgres_schema_dict(values=func_config_read()))), cache_column_regex=func_postgres_column_regex_dict(schemas=schemas), config_buffer_rows_max=config_buffer_rows_max, config_queue_concurrency=config_queue_concurrency, config_queue_retry_max=config_queue_retry_max, config_queue_retry_wait_sec=config_queue_retry_wait_sec)

# main
if __name__ == "__main__":
    main()
