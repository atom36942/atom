# import
from starlette.datastructures import State
from .app import func_app_cache_refresh
from .openapi import func_openapi_spec_generate
from .postgres_crud import func_postgres_buffer_flush_all

# function
async def func_admin_cache_sync(*, app_state: State, app_routes: list = None) -> str:
    """Refresh what follows the databases without a restart (/admin/cache-sync): buffered rows are written first (with the schema they were checked against), then func_app_cache_refresh, then the OpenAPI spec."""
    if not app_state.config_is_read_only: await func_postgres_buffer_flush_all(app_state=app_state)
    await func_app_cache_refresh(app_state=app_state)
    if app_routes is not None: app_state.cache_openapi = func_openapi_spec_generate(app_routes=app_routes, app_state=app_state)
    return "done"
