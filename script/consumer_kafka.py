# type: continuous

# command: venv/bin/python -m script.consumer_kafka object_create
# command: venv/bin/python -m script.consumer_kafka object_update

# info: Listens on one Kafka task and runs that task's function (func_consumer_tasks) for each message.

# import
from function import func_config_read
from function import func_consumer_script_run

# config
config = func_config_read()    # config.py, config_extend.py and .env, as the app reads them
config_postgres_url_master = (config.get("config_postgres_url_dict") or {}).get("master")
config_kafka_url = config.get("config_kafka_url")
config_kafka_username = config.get("config_kafka_username")
config_kafka_password = config.get("config_kafka_password")
config_buffer_rows_max = config["config_buffer_rows_max"]
config_queue_concurrency = config["config_queue_concurrency"]
config_queue_retry_max = config["config_queue_retry_max"]
config_queue_retry_wait_sec = config["config_queue_retry_wait_sec"]

# setting

# logic
def main():
    func_consumer_script_run(broker="kafka", config=config, broker_settings={"config_kafka_url": config_kafka_url, "config_kafka_username": config_kafka_username, "config_kafka_password": config_kafka_password}, postgres_url=config_postgres_url_master, config_buffer_rows_max=config_buffer_rows_max, config_queue_concurrency=config_queue_concurrency, config_queue_retry_max=config_queue_retry_max, config_queue_retry_wait_sec=config_queue_retry_wait_sec)

# main
if __name__ == "__main__":
    main()
