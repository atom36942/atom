# import
import contextlib
import importlib
import importlib.util
import os
import re
import orjson
from dotenv import load_dotenv
from .oidc import func_oidc_config_apply
from .request import BOOL_TEXT
from .request import func_request_bool_parse

# function
CONFIG_TEXT_NAME = re.compile(r"_(?:password|key|secret|token|dsn|url|username|user|number)(?:_|$)")    # a setting with one of these words in its name (credentials, URLs, phone numbers: config_kafka_password, config_webhook_secret_<name>) is text whatever it looks like: a digit-only password is never an int, a "true" token never a bool

def func_config_options_file_read(*, key: str, path: str) -> list:
    """Read a config_options file, relative to the project root whatever the working directory: .txt one item per line (blank lines skipped) or .json list."""
    if not path.endswith((".txt", ".json")): raise ValueError(f"config_options '{key}': use a .txt or .json file, got {path}")
    full_path = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), path)
    if not os.path.isfile(full_path): raise ValueError(f"config_options '{key}': file not found {path}")
    with open(full_path, encoding="utf-8") as file: text = file.read()
    if path.endswith(".txt"): return [line.strip() for line in text.splitlines() if line.strip()]
    try: items = orjson.loads(text)
    except orjson.JSONDecodeError: raise ValueError(f"config_options '{key}': invalid JSON in {path}") from None
    if not isinstance(items, list): raise ValueError(f"config_options '{key}': {path} must hold a JSON list")
    return items

def func_config_load(*, global_dict: dict) -> None:
    """Override config_* values in global_dict from .env and the environment; a setting without a typed default (None, or a key only in .env) is read by its look (digits an int, true/false a bool, JSON a list or dict) unless its name has a CONFIG_TEXT_NAME word (credentials, URLs, phone numbers: always text); config_postgres_url_<name>, config_redis_url_<name>, config_clickhouse_url_<name>, and config_mssql_url_<name> fill the matching *_url_dict; a config_options value that is a file path is loaded into its list. The caller then applies OIDC (func_oidc_config_apply), as main.py and func_config_read do.
    ATOM_ENV_FILE (environment only) names another file to read instead of .env, such as an agent's local.env for a local run against a throwaway database; it must exist."""
    env_file = os.environ.get("ATOM_ENV_FILE", ".env")
    if env_file != ".env" and not os.path.isfile(env_file): raise ValueError(f"ATOM_ENV_FILE {env_file} not found")
    load_dotenv(env_file)
    env = {k.lower(): v for k, v in os.environ.items()}
    env.update({k: v for k, v in os.environ.items() if k == k.lower()})
    for k, v in list(global_dict.items()):
        if k.startswith("config_") and (ev := env.get(k)) is not None:
            if isinstance(v, bool):
                try: global_dict[k] = func_request_bool_parse(value=ev)
                except ValueError: raise ValueError(f"invalid boolean value for {k}: {ev!r}; expected true or false") from None
            elif isinstance(v, float):
                try: global_dict[k] = float(ev)
                except ValueError: raise ValueError(f"invalid number for {k}: {ev!r}") from None
            elif isinstance(v, (list, tuple, dict)):    # a list or dict setting takes JSON of the same kind: anything else stops startup, never keeps the default silently
                try: loaded = orjson.loads(ev)
                except orjson.JSONDecodeError: raise ValueError(f"invalid JSON for {k} in .env: {ev[:80]!r}; expected a JSON {'object' if isinstance(v, dict) else 'list'}") from None
                if not isinstance(loaded, dict if isinstance(v, dict) else list): raise ValueError(f"{k} in .env must be a JSON {'object' if isinstance(v, dict) else 'list'}, got {ev[:80]!r}")
                global_dict[k] = loaded
            elif isinstance(v, int):
                try: global_dict[k] = int(ev)
                except ValueError: raise ValueError(f"invalid integer for {k}: {ev!r}") from None
            else: global_dict[k] = int(ev) if ev.lstrip("-").isdigit() and not CONFIG_TEXT_NAME.search(k) else ev
            if isinstance(global_dict[k], list): global_dict[k] = tuple(global_dict[k])
    url_dicts = {"config_postgres_url_": "config_postgres_url_dict", "config_redis_url_": "config_redis_url_dict", "config_clickhouse_url_": "config_clickhouse_url_dict", "config_mssql_url_": "config_mssql_url_dict"}
    for k, ev in env.items():
        if k.startswith("config_") and not k.startswith(tuple(url_dicts)) and k not in global_dict:
            val = ev.strip()
            if CONFIG_TEXT_NAME.search(k): global_dict[k] = ev
            elif val.lower() in BOOL_TEXT and not val.isdigit():    # a new key: true/false words, but 1 and 0 stay numbers
                global_dict[k] = BOOL_TEXT[val.lower()]
            elif val.lstrip("-").isdigit():
                global_dict[k] = int(val)
            else:
                with contextlib.suppress(Exception):
                    loaded = orjson.loads(val)
                    global_dict[k] = tuple(loaded) if isinstance(loaded, list) else loaded
                if k not in global_dict:
                    global_dict[k] = ev
            if isinstance(global_dict.get(k), list):
                global_dict[k] = tuple(global_dict[k])
    for k, v in env.items():
        for prefix, dict_key in url_dicts.items():
            if k == prefix: raise ValueError(f"{prefix} needs a name, e.g. {prefix}master")
            if k.startswith(prefix) and k != dict_key:
                if not isinstance(global_dict.get(dict_key), dict):
                    global_dict[dict_key] = {}
                global_dict[dict_key][k.removeprefix(prefix)] = v
    options = global_dict.get("config_options")
    if isinstance(options, dict): global_dict["config_options"] = {key: func_config_options_file_read(key=key, path=value) if isinstance(value, str) else value for key, value in options.items()}

def func_config_read() -> dict:
    """Every config_* value as the app sees it: config.py, then config_extend.py when the project has one, then .env and the environment (func_config_load), then each OIDC provider's users column (func_oidc_config_apply).
    The one way settings are read: main.py at startup and Atom's scripts, which need the project's own settings (its tables) and may not import them directly."""
    modules = [importlib.import_module("config")] + ([importlib.import_module("config_extend")] if importlib.util.find_spec("config_extend") else [])
    values = {key: value for module in modules for key, value in vars(module).items() if key.startswith("config_")}
    func_config_load(global_dict=values)
    func_oidc_config_apply(values=values)
    return values
