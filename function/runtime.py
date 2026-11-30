# import

# function
def func_runtime_error_record(*, runtime_error_count: dict, key: str, error: Exception, print_every: int = 1) -> None:
    """Count a background failure (shown on the monitor's App tab, /admin/monitor?view=app) and print it; print_every > 1 thins out per-request errors."""
    runtime_error_count[key] = runtime_error_count.get(key, 0) + 1
    if runtime_error_count[key] == 1 or runtime_error_count[key] % print_every == 0: print(f"❌ {key} error #{runtime_error_count[key]}: {error!r}")
