# import

# function
def func_api_error(*, message: str, status_code: int) -> Exception:
    """Build an exception that func_middleware_api_response_error returns with this HTTP status; a plain Exception stays 400."""
    error = Exception(message)
    error.status_code = status_code
    return error
