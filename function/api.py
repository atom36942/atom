# import

# function
def func_api_error(*, message: str, status_code: int) -> Exception:
    """Build an exception that func_middleware_api_response_error returns with this HTTP status; a plain Exception stays 400."""
    error = Exception(message)
    error.status_code = status_code
    return error

API_METHODS = ("GET", "POST", "PUT", "PATCH", "DELETE", "WS")    # the methods a config_api key "METHOD /path" names (WS: a websocket route)

def func_api_route_split(*, key: str) -> tuple:
    """(method, path) of a config_api key "METHOD /path" ("GET /info" -> ("GET", "/info")); (None, key) when it is not that form (a plain "/path", an unknown method), which startup refuses."""
    method, _, path = key.partition(" ")
    return (method, path) if method in API_METHODS and path.startswith("/") else (None, key)
