# import
from urllib.parse import urlsplit

# function
def func_redis_key_prefix(*, postgres_url: str | None) -> str:
    """The app's Redis key prefix: its master database name and a colon (shop -> "shop:"), "" without one. Apps on one Redis have different databases, so their keys differ with nothing to set."""
    try: parts = urlsplit(postgres_url or "")
    except ValueError: return ""
    name = parts.path.strip("/") if parts.scheme else ""
    return f"{name}:" if name else ""

def func_redis_key(*, client_redis, key: str) -> str:
    """A Redis key with the client's app prefix (func_client_redis key_prefix); unchanged for a client without one or None (the in-memory modes)."""
    return getattr(client_redis, "atom_key_prefix", "") + key
