# import
import asyncpg
from starlette.datastructures import State
from .api import func_api_error
from .postgres_connection import func_postgres_conn
from .postgres_query import func_postgres_relation_parse

# function
AUDIT_COLUMNS = {    # never sent by a request: Atom or the database fills them, in every table that has them
"created_at": "database: default now(), on create",
"created_by_id": "Atom: the token's user, on create (also always a row's owner for /my)",
"updated_at": "database: trigger (control.global.is_updated_at_set), on update",
"updated_by_id": "Atom: the token's user, on update",
"deleted_at": "database clock: now(), on soft delete; an update may send it (any value soft deletes, null restores: func_object_deleted_at_stamp)",
"deleted_by_id": "Atom: the token's user, on soft delete",
}
AUDIT_COLUMNS_UPDATE = ("deleted_at",)    # the audit columns an update may send: Atom replaces the value (func_object_deleted_at_stamp)
OBJECT_ACTIONS = {"read": "read", "create": "write", "update": "write", "delete": "delete", "delete_all": "delete"}    # action -> what the gate checks besides table access

def func_object_rule(*, app_state: State, table: str, connection: str = None) -> dict:
    """One table's rules from config_postgres_schema_<connection> (cache_postgres_table_rule): access lists, read_blocked, write_blocked, ownership; {} when the schema doesn't name the table."""
    return ((getattr(app_state, "cache_postgres_table_rule", None) or {}).get(connection or "master") or {}).get(table) or {}

def func_object_access(*, app_state: State, connection: str = None, table: str, group: str, action: str, relation: list = None, ownership_column: str = None, obj_list: list = None) -> list:
    """The one gate of Atom's table routes (/public, /private, /my, /admin object and table-column routes, CSV import); a project route uses it only if it calls it.
    group: the route's prefix (my, public, private, admin). action: read, create, update, delete, delete_all.
    Checks, in order: the table (and every table a read joins) is open to the tier (its list in control.tier.<tier>.<action>), 403;
    for /my, ownership_column is created_by_id or a column of the table whose ownership lists the action, 403;
    for create / update, no row sends an audit column (AUDIT_COLUMNS; an update may send deleted_at) or a column whose write_blocked lists the group, 400;
    an update sending deleted_at (soft delete or restore) also needs the table in control.tier.<tier>.delete, 403.
    Returns the columns the group may not read for read (the read_blocked of the table, and of every joined table, for the group); [] otherwise."""
    if action not in OBJECT_ACTIONS: raise ValueError(f"func_object_access: action {action!r}; one of {', '.join(OBJECT_ACTIONS)}")
    func_object_table_access_check(app_state=app_state, connection=connection, table=table, group=group, action=action, relation=relation)
    rule = func_object_rule(app_state=app_state, table=table, connection=connection)
    if group == "my" and ownership_column is not None:
        if action == "create": raise ValueError("func_object_access: a create has no ownership_column (Atom sets created_by_id)")
        owners = (rule.get("ownership") or {}).get({"read": "read", "update": "update", "delete": "delete", "delete_all": "delete"}[action]) or []
        if ownership_column not in owners: raise func_api_error(message=f"ownership_column {ownership_column} not allowed for my {action} on {table}: created_by_id, or a column whose ownership lists {action if action != 'delete_all' else 'delete'}" + (f" ({', '.join(owners)})" if owners else ""), status_code=403)
    if OBJECT_ACTIONS[action] == "write":
        audit = set(AUDIT_COLUMNS) - (set(AUDIT_COLUMNS_UPDATE) if action == "update" else set())
        blocked = audit | set((rule.get("write_blocked") or {}).get(group) or [])
        if columns := sorted({column for obj in obj_list or [] if isinstance(obj, dict) for column in obj if column in blocked}): raise func_api_error(message=f"{', '.join(columns)}: not writable by {group} ({'set by Atom' if set(columns) <= set(AUDIT_COLUMNS) else 'write_blocked'})", status_code=400)
        if action == "update" and any(isinstance(obj, dict) and "deleted_at" in obj for obj in obj_list or []): func_object_table_access_check(app_state=app_state, connection=connection, table=table, group=group, action="delete")    # soft delete and restore are deletes
    if OBJECT_ACTIONS[action] == "read":    # the table's read_blocked for the group, plus that of every table the read joins (relation "key,table,..."), so a joined users row never shows its password
        joined = [parts[1] for rel in relation or [] if len(parts := func_postgres_relation_parse(relation=rel)) >= 2]
        blocked = []
        for name in [table, *joined]:
            blocked += [column for column in ((func_object_rule(app_state=app_state, table=name, connection=connection).get("read_blocked") or {}).get(group) or []) if column not in blocked]
        return blocked
    return []

def func_object_write_blocked(*, app_state: State, table: str, group: str, connection: str = None) -> list:
    """The columns a group may not update in a table: AUDIT_COLUMNS but deleted_at, plus the columns whose write_blocked lists the group (the user update routes use it for users)."""
    return [*[column for column in AUDIT_COLUMNS if column not in AUDIT_COLUMNS_UPDATE], *[column for column in (func_object_rule(app_state=app_state, table=table, connection=connection).get("write_blocked") or {}).get(group) or [] if column not in AUDIT_COLUMNS]]

def func_object_read_blocked(*, app_state: State, table: str, group: str, connection: str = None) -> list:
    """The columns a group may not read in a table: the columns whose read_blocked lists the group."""
    return list((func_object_rule(app_state=app_state, table=table, connection=connection).get("read_blocked") or {}).get(group) or [])

async def func_object_deleted_at_stamp(*, client_postgres: asyncpg.Pool | None, client_postgres_conn: asyncpg.Connection | None = None, cache_postgres_schema: dict, table: str, obj_list: list, user_id: int | None) -> list:
    """Soft delete and restore through an update: rows sending deleted_at get Atom's values, never the request's. Any value soft deletes (a CSV cell too): deleted_at = the database's now(), deleted_by_id = user_id
    (a row already deleted keeps its first deletion); null or "" restores (both NULL). deleted_by_id is set in every row when the table has it (one update needs the same keys). Rows without deleted_at pass unchanged."""
    if not any(isinstance(obj, dict) and "deleted_at" in obj for obj in obj_list or []): return obj_list
    columns = (cache_postgres_schema or {}).get(table) or {}
    if "deleted_at" not in columns: raise func_api_error(message=f"table {table} has no deleted_at column: soft delete needs one", status_code=400)
    is_by = "deleted_by_id" in columns
    try: ids = [int(obj["id"]) for obj in obj_list if obj.get("deleted_at") not in (None, "") and obj.get("id") is not None]
    except (TypeError, ValueError): raise Exception("id must be an integer") from None
    async with func_postgres_conn(client_postgres=client_postgres, client_postgres_conn=client_postgres_conn) as conn:
        now = await conn.fetchval("SELECT now()")
        sql = f'SELECT "id", "deleted_at"{', "deleted_by_id"' if is_by else ""} FROM "{table}" WHERE "id" = ANY($1::bigint[]) AND "deleted_at" IS NOT NULL'  # noqa: S608 - table is a cached schema table, values bound
        kept = {row["id"]: dict(row) for row in await conn.fetch(sql, ids)} if ids else {}
    stamped = []
    for obj in obj_list:
        if "deleted_at" not in obj: stamped.append(obj); continue    # its keys differ: the update refuses the list
        if obj["deleted_at"] in (None, ""): values = {"deleted_at": None, **({"deleted_by_id": None} if is_by else {})}
        elif (old := kept.get(int(obj["id"]) if obj.get("id") is not None else None)): values = {"deleted_at": old["deleted_at"], **({"deleted_by_id": old["deleted_by_id"]} if is_by else {})}
        else: values = {"deleted_at": now, **({"deleted_by_id": user_id} if is_by else {})}
        stamped.append({**obj, **values})
    return stamped

def func_object_table_access_check(*, app_state: State, connection: str = None, table: str, group: str, action: str, relation: list = None) -> None:
    """Refuse a table (and every table a read joins through relation) not listed in control.tier.<tier>.<action> (tier.public.create, tier.private.read, tier.my.update, tier.admin.read, ...) of config_postgres_schema_<connection>: a table is closed unless listed, for every group, admin included (["*"] in admin_read: every table of that database). A database without a schema is closed to every table route (403)."""
    database = connection or "master"
    rules = (getattr(app_state, "cache_postgres_table_rule", None) or {}).get(database)
    tables = [(table, action)] + [(parts[1], "read") for rel in relation or [] if len(parts := func_postgres_relation_parse(relation=rel)) >= 2]
    for name, needed in tables:
        if rules is None: raise func_api_error(message=f"{group} {needed} not allowed for table: {name} (database {database} has no config_postgres_schema_{database}: add one whose control lists the tables to open)", status_code=403)
        if needed in ((rules.get(name) or {}).get(group) or []) or needed in ((rules.get("*") or {}).get(group) or []): continue
        raise func_api_error(message=f"{group} {needed} not allowed for table: {name} (add \"{name}\" to control.tier.{group}.{needed} in config_postgres_schema_{database})", status_code=403)

def func_object_table_users_check(*, table: str) -> None:
    """Refuse the users table in a generic object API: users rows are written only through their own APIs (/my/user-*, /admin/user-*)."""
    if table == "users": raise Exception("write disabled for table: users")

def func_object_honeypot_check(*, app_state: State, obj_list: list) -> list:
    """Refuse public rows whose hidden honeypot field (config_public_create_honeypot) was filled, as only bots fill it; drop the field from the rest."""
    key = getattr(app_state, "config_public_create_honeypot", None)
    if not key:
        return obj_list
    if any(str(item.get(key) or "").strip() for item in obj_list):
        raise Exception("refused")
    return [{column: value for column, value in item.items() if column != key} for item in obj_list]

def func_object_batch_check(*, app_state: State, items: list) -> None:
    """Ensure batch item list length does not exceed config_batch_items_max."""
    limit = getattr(app_state, "config_batch_items_max", None)
    if limit and len(items) > limit:
        raise Exception(f"maximum {limit} objects allowed")
