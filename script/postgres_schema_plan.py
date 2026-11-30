# type: job

# command: venv/bin/python -m script.postgres_schema_plan
# command: venv/bin/python -m script.postgres_schema_plan --apply
# command: venv/bin/python -m script.postgres_schema_plan --db telematics

# info: Prints the SQL Atom's next start would run on each database to match its config_postgres_schema_<name> (config.py and config_extend.py), and flags statements that lock or rewrite a table; --apply then runs it.
# - without --apply: reads the database catalog on a read-only connection; changes nothing
# - run it with the new code before a deploy; a flagged statement on a big table is better run by hand when it is quiet
# - --apply: runs exactly what startup runs with config_is_postgres_schema_init on (one transaction, the same lock and lock timeout); for projects that set it off, so startup only checks

# import
import argparse
import asyncio
import sys
from types import SimpleNamespace
import function
from function import func_client_password_hasher
from function import func_client_postgres
from function import func_config_read
from function import func_postgres_advisory_lock
from function import func_postgres_schema_dict
from function import func_postgres_schema_init
from function import func_postgres_schema_plan
from function.postgres_connection import ADVISORY_LOCK_SCHEMA_INIT

# config
config = func_config_read()    # config.py, config_extend.py and .env, as the app reads them
config_postgres_url_dict = config.get("config_postgres_url_dict") or {}
config_root_user_password = config.get("config_root_user_password")
config_postgres_lock_timeout_sec = config["config_postgres_lock_timeout_sec"]

# setting
SQL_PREVIEW_CHARS = 300

# logic
def args_read():
    parser = argparse.ArgumentParser(description="Show the schema changes the next start would run on each database; --apply runs them.")
    parser.add_argument("--db", help="only this database (a config_postgres_schema_<name>); default every one")
    parser.add_argument("--apply", action="store_true", help="run the changes, as startup does with config_is_postgres_schema_init on")
    return parser.parse_args()


def app_state_build(*, settings=None):
    """Atom's functions, plus the merged config_* settings (the users setup switches such as config_is_root_user are read from them)."""
    return SimpleNamespace(**{name: getattr(function, name) for name in function.__all__}, **{key: value for key, value in (settings or {}).items() if key.startswith("config_")})


async def plan_read(*, postgres_url, config, database, settings=None):
    """The plan for one database, with its merged config_postgres_schema_<name>."""
    pool = await func_client_postgres(dsn=postgres_url, min_size=1, max_size=1, is_read_only=True)
    try: return await func_postgres_schema_plan(app_state=app_state_build(settings=settings), client_postgres=pool, config_postgres_schema=config, database=database)
    finally: await pool.close()


def plan_print(*, plan):
    """One line per change, flagged ones first with their table's estimated rows; statements that run on every start are only counted. Returns the number of changes."""
    changes = [step for step in plan if not step["is_routine"]]
    risky = [step for step in changes if step["risk"]]
    for step in [*risky, *[step for step in changes if not step["risk"]]]:
        sql = " ".join(step["sql"].split())
        flag = f"!! {step['risk']}" + (f" ({step['table']}: about {step['rows']:,} rows)" if step["table"] else "") + "\n   " if step["risk"] else "   "
        print(f"{flag}{sql[:SQL_PREVIEW_CHARS]}{'…' if len(sql) > SQL_PREVIEW_CHARS else ''}")
    routine = len(plan) - len(changes)
    print(("\n" if changes else "") + (f"{len(changes)} changes, {len(risky)} flagged" if changes else "No changes: the database already matches its config_postgres_schema_<name>") + f" (plus {routine} statements that run on every start)")
    return len(changes)


async def plan_apply(*, postgres_url, config, database, root_user_password, lock_timeout_sec, settings=None):
    """Run the schema steps as startup does: one app at a time (the same advisory lock), each table lock waited for at most config_postgres_lock_timeout_sec."""
    pool = await func_client_postgres(dsn=postgres_url, min_size=1, max_size=2)    # one connection holds the lock, one runs the steps
    try:
        async with func_postgres_advisory_lock(client_postgres=pool, lock_id=ADVISORY_LOCK_SCHEMA_INIT):
            return await func_postgres_schema_init(app_state=app_state_build(settings=settings), client_postgres=pool, config_postgres_schema=config, database=database, root_user_password=root_user_password, client_password_hasher=func_client_password_hasher(profile=(settings or {}).get("config_password_hash_profile") or "owasp"), lock_timeout_sec=lock_timeout_sec)
    finally: await pool.close()


def main():
    args = args_read()
    if not config_postgres_url_dict.get("master"): sys.exit("Error: config_postgres_url_master is not set in .env")
    urls = config_postgres_url_dict
    schemas = {name: schema for name, schema in func_postgres_schema_dict(values=config).items() if args.db in (None, name)}
    if args.db and args.db not in schemas: sys.exit(f"Error: no config_postgres_schema_{args.db}")
    for name, schema in schemas.items():
        if name not in urls:
            print(f"== {name}: skipped, config_postgres_url_{name} is not set\n")
            continue
        print(f"== {name}")
        changes = plan_print(plan=asyncio.run(plan_read(postgres_url=urls[name], config=schema, database=name, settings=config)))
        if args.apply and not changes: print("Nothing to apply.")
        elif args.apply:
            asyncio.run(plan_apply(postgres_url=urls[name], config=schema, database=name, settings=config, root_user_password=config_root_user_password, lock_timeout_sec=config_postgres_lock_timeout_sec))
            print(f"Applied {changes} changes.")
        print()

# main
if __name__ == "__main__":
    main()
