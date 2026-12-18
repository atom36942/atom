# import
import asyncio
import math
import re
from typing import Any
from collections import defaultdict
from datetime import date
from datetime import datetime
from datetime import timedelta
import asyncpg
import orjson
from argon2 import PasswordHasher
from .api import func_api_error
from .request import func_request_bool_parse

# function
IDENTIFIER_PATTERN = re.compile(r"[a-zA-Z_][a-zA-Z0-9_]*")
IDENTIFIER_LOOSE_PATTERN = re.compile(r"[a-zA-Z0-9_\s\(\)\-\.]+")

def func_postgres_identifier_check(*, name: Any, is_loose: bool = False) -> Any:
    """name as a SQL identifier (the caller quotes it): letters, digits and _, not starting with a digit; is_loose also lets spaces, ( ) - and . through, for names checked against the schema anyway. Anything else is 400 "invalid identifier <name>"."""
    if not (IDENTIFIER_LOOSE_PATTERN if is_loose else IDENTIFIER_PATTERN).fullmatch(str(name)): raise Exception(f"invalid identifier {name}")
    return name

def func_postgres_ident(*, parts: list) -> str:
    """Quote PostgreSQL identifiers: any name a table or column can have (capitals, spaces, hyphens, quotes), embedded quotes doubled; empty parts are skipped."""
    out = []
    for item in parts:
        if item in (None, ""): continue
        item = str(item)
        if "\x00" in item: raise Exception(f"invalid identifier: {item!r}")
        out.append('"' + item.replace('"', '""') + '"')
    return ".".join(out)

POSTGRES_SCALAR_KIND = {
    **dict.fromkeys(("boolean", "bool"), "bool"),
    **dict.fromkeys(("smallint", "integer", "bigint", "int", "int2", "int4", "int8", "smallserial", "serial", "bigserial"), "int"),
    **dict.fromkeys(("real", "double precision", "numeric", "decimal", "float4", "float8"), "float"),
    **dict.fromkeys(("timestamp", "timestamptz", "timestamp without time zone", "timestamp with time zone"), "timestamp"),
    "date": "date", "interval": "interval", "point": "point",
    "int4range": "range:integer", "int8range": "range:bigint", "numrange": "range:numeric", "daterange": "range:date", "tsrange": "range:timestamp", "tstzrange": "range:timestamptz",
}    # base type -> how func_postgres_serialize converts a value; any other type (text, uuid, PostGIS geography) passes as given

INTERVAL_UNIT_SEC = {"microsecond": 0.000001, "us": 0.000001, "millisecond": 0.001, "ms": 0.001, "second": 1, "sec": 1, "s": 1, "minute": 60, "min": 60, "m": 60, "hour": 3600, "hr": 3600, "h": 3600, "day": 86400, "d": 86400, "week": 604800, "w": 604800}

def func_postgres_interval_parse(*, value: Any) -> timedelta:
    """An interval value as asyncpg binds it: a timedelta, seconds as a number, or text of "<n> <unit>" parts (microseconds to weeks) and/or [-]HH:MM[:SS[.f]] ("1 day 02:30:00", "90 minutes")."""
    if isinstance(value, timedelta): return value
    if isinstance(value, (int, float)) and not isinstance(value, bool): return timedelta(seconds=value)
    text, seconds = str(value).strip().lower(), 0.0
    if re.fullmatch(r"-?\d+(\.\d+)?", text): return timedelta(seconds=float(text))
    if clock := re.search(r"(-?)(\d+):(\d{2})(?::(\d{2}(?:\.\d+)?))?$", text):
        seconds += (-1 if clock[1] else 1) * (int(clock[2]) * 3600 + int(clock[3]) * 60 + float(clock[4] or 0))
        text = text[:clock.start()].strip()
    for part in re.finditer(r"(-?\d+(?:\.\d+)?)\s*([a-z]+)|(\S+)", text):
        unit = part[2] if part[2] in INTERVAL_UNIT_SEC else (part[2] or "")[:-1]    # plural: days, minutes
        if part[3] or unit not in INTERVAL_UNIT_SEC: raise ValueError(f"invalid interval: {value} (use <n> microseconds to weeks, or HH:MM:SS)")
        seconds += float(part[1]) * INTERVAL_UNIT_SEC[unit]
    if not text and not clock: raise ValueError(f"invalid interval: {value}")
    return timedelta(seconds=seconds)

def func_postgres_point_parse(*, value: Any) -> asyncpg.Point:
    """A native point value (not PostGIS) as asyncpg binds it: [x, y], (x, y) or the text "(x,y)" / "x,y"."""
    if isinstance(value, str): value = value.strip().strip("()").split(",")
    if not isinstance(value, (list, tuple)) or len(value) != 2: raise ValueError(f"invalid point: {value} (use [x, y] or \"(x,y)\")")
    return asyncpg.Point(float(value[0]), float(value[1]))

def func_postgres_range_parse(*, value: Any, cast_bound: Any) -> asyncpg.Range:
    """A range value (int4range, numrange, daterange, tstzrange, ...) as asyncpg binds it: [lower, upper] (lower included, upper not), the text "[1,10)" / "empty", each bound cast by cast_bound; an empty bound is unbounded."""
    if isinstance(value, asyncpg.Range): return value
    if isinstance(value, (list, tuple)) and len(value) == 2: return asyncpg.Range(cast_bound(value[0]) if value[0] is not None else None, cast_bound(value[1]) if value[1] is not None else None)
    text = str(value).strip()
    if text.lower() == "empty": return asyncpg.Range(empty=True)
    found = re.fullmatch(r'([\[(])\s*"?([^,"]*)"?\s*,\s*"?([^,"]*)"?\s*([\])])', text)
    if not found: raise ValueError(f"invalid range: {value} (use [lower, upper] or \"[lower,upper)\")")
    return asyncpg.Range(cast_bound(found[2]), cast_bound(found[3]), lower_inc=found[1] == "[", upper_inc=found[4] == "]")

def func_postgres_value_text(*, value: Any) -> Any:
    """A value orjson can't write, as Postgres text (a bulk insert's JSON, read back by ::<type>): bytes as hex (\\x...), timedelta as seconds, a point as (x,y), a range as [lower,upper); anything else as str (Decimal)."""
    if isinstance(value, (bytes, bytearray, memoryview)): return "\\x" + bytes(value).hex()
    if isinstance(value, timedelta): return f"{value.total_seconds()} seconds"
    if isinstance(value, asyncpg.Point): return f"({value.x},{value.y})"
    if isinstance(value, asyncpg.Range):
        if value.isempty: return "empty"
        bound = lambda b: "" if b is None else f'"{b.isoformat() if isinstance(b, (date, datetime)) else b}"'
        return f"{'[' if value.lower_inc else '('}{bound(value.lower)},{bound(value.upper)}{']' if value.upper_inc else ')'}"
    return str(value)

POSTGRES_ARRAY_ALIAS = {"_int2": "smallint[]", "_int4": "integer[]", "_int8": "bigint[]", "_float4": "real[]", "_float8": "double precision[]", "_numeric": "numeric[]", "_bool": "boolean[]", "_text": "text[]", "_varchar": "character varying[]", "_bpchar": "character[]", "_date": "date[]", "_timestamp": "timestamp without time zone[]", "_timestamptz": "timestamp with time zone[]"}    # catalog array names -> their SQL type
POSTGRES_CONVERTER_CACHE = {}    # (datatype, is_base) -> func_postgres_serialize's converter; one per column type in the schemas, so it stays small

def func_postgres_dtype_normalize(*, datatype: Any) -> str:
    """A column datatype as func_postgres_serialize compares it: lowercase, catalog array names (_int4) as SQL (integer[])."""
    datatype = str(datatype).lower().strip()
    return POSTGRES_ARRAY_ALIAS.get(datatype, datatype)

def func_postgres_scalar_converter(*, datatype: str) -> Any:
    """The converter of one scalar value to what asyncpg binds for datatype (POSTGRES_SCALAR_KIND by the base type, modifiers dropped); "" and "null" become None."""
    kind = POSTGRES_SCALAR_KIND.get(re.sub(r"\(.*?\)", "", func_postgres_dtype_normalize(datatype=datatype)).strip(), "raw")    # the base type exactly, modifiers dropped: interval or point is not an int
    cast_bound = func_postgres_scalar_converter(datatype=kind.removeprefix("range:")) if kind.startswith("range:") else None
    def cast_val(value):
        text = str(value).strip()
        if not text or text.lower() == "null": return None
        if kind == "raw": return value
        if kind == "int": return int(text)
        if kind == "float": return float(text)
        if kind == "bool": return func_request_bool_parse(value=text)
        if kind == "timestamp": return datetime.fromisoformat(text.replace("Z", "+00:00")) if isinstance(value, str) else value
        if kind == "date": return date.fromisoformat(text) if isinstance(value, str) else value
        if kind == "interval": return func_postgres_interval_parse(value=value)
        if kind == "point": return func_postgres_point_parse(value=value)
        return func_postgres_range_parse(value=value, cast_bound=cast_bound)
    return cast_val

def func_postgres_value_converter(*, datatype: Any, is_base: bool) -> Any:
    """func_postgres_serialize's converter for a column type (is_base: the form a filter binds, json as text), made once per (datatype, is_base) and kept in POSTGRES_CONVERTER_CACHE."""
    if (convert := POSTGRES_CONVERTER_CACHE.get((datatype, is_base))) is not None: return convert
    dtype = func_postgres_dtype_normalize(datatype=datatype)
    if dtype.startswith("vector"): convert = lambda val: func_postgres_vector_text(value=val, datatype=dtype)
    elif dtype in ("json", "jsonb"):
        def convert(val):
            if is_base: return orjson.dumps(val).decode("utf-8") if not isinstance(val, str) else val
            if isinstance(val, str):
                val_str = val.strip()
                return orjson.loads(val_str) if val_str.startswith(("{", "[")) else val_str
            return val
    elif "[]" in dtype or "array" in dtype:
        cast_element = func_postgres_scalar_converter(datatype=dtype.replace("[]", "").replace("array", "").strip())
        def convert(v):
            if isinstance(v, (list, tuple)): return [cast_element(x) for x in v]
            v_arr = str(v).strip().strip("{}")
            return [cast_element(x.strip()) for x in v_arr.split(",")] if v_arr else []
    elif not is_base and "bytea" in dtype: convert = lambda val: val.encode() if isinstance(val, str) else val
    else: convert = func_postgres_scalar_converter(datatype=dtype)
    POSTGRES_CONVERTER_CACHE[(datatype, is_base)] = convert
    return convert

async def func_postgres_serialize(*, client_password_hasher: PasswordHasher | None, cache_postgres_schema: dict, table: str, obj_list: list, is_base: bool) -> list:
    """Serialize Python objects (JSON, Arrays, Geog) to PostgreSQL compatible formats using schema-aware injection; each column's converter comes from func_postgres_value_converter, made once per column type."""
    if table not in cache_postgres_schema: return obj_list
    output_list, schema, converters = [], cache_postgres_schema[table], {}
    for item in obj_list:
        new_item = {}
        for col, val in item.items():
            if table == "users" and col == "password" and val:
                val = await asyncio.to_thread(client_password_hasher.hash, str(val))
            if col not in schema:
                if col == "id":
                    new_item[col] = val
                    continue
                raise Exception(f"column '{col}' does not exist in table '{table}'")
            if val is None:
                new_item[col] = val
                continue
            convert = converters.get(col)
            if convert is None: convert = converters[col] = func_postgres_value_converter(datatype=schema[col]["datatype"], is_base=is_base)
            try: new_item[col] = convert(val)
            except Exception as e: raise Exception(f"column '{col}': invalid value: {e}") from None    # a client's input (400 with the column), never a 500
        output_list.append(new_item)
    return output_list

def func_postgres_vector_text(*, value: Any, datatype: str = "vector") -> str:
    """A vector value as pgvector text ("[0.1,0.2]"): from a list of numbers or that text, as many as the column's datatype says (vector(1536)); anything else, an empty list or a non-finite number is refused."""
    try: numbers = orjson.loads(value) if isinstance(value, str) else value
    except orjson.JSONDecodeError: numbers = None
    if not isinstance(numbers, list) or not numbers or not all(isinstance(x, (int, float)) and not isinstance(x, bool) and math.isfinite(x) for x in numbers): raise Exception("a vector is a list of numbers: [0.12,-0.4,...]")
    if (size := re.search(r"\((\d+)\)", str(datatype))) and len(numbers) != int(size[1]): raise Exception(f"the vector has {len(numbers)} numbers, the column {datatype} takes {size[1]}")
    return "[" + ",".join(repr(float(x)) for x in numbers) + "]"

def func_postgres_search_language(*, column: dict) -> str:
    """The text search language of a tsvector column, read from its generated expression (to_tsvector('english', ...)), so a search reads words the way the column stored them; 'simple' when none is named."""
    found = re.search(r"to_tsvector\('([a-z_]+)'", str(column.get("default") or ""))
    return found[1] if found else "simple"

def func_postgres_search_query(*, column: dict, bind: int) -> str:
    """The tsquery of a search for a tsvector column: the words bound as $bind, read as a search box reads them (websearch: "a phrase", -excluded, or)."""
    return f"websearch_to_tsquery('{func_postgres_search_language(column=column)}', ${bind})"

def func_postgres_read_blocked(*, read_blocked: list | None) -> set:
    """The columns a read may not return, filter, sort or join on: the caller's read_blocked (the table's for the route's tier, func_object_access) plus password, always, so a project's own list never unblocks the hash."""
    return {"password", *(read_blocked or [])}

FILTER_PATTERN = re.compile(r'^((?:"[^"]+")|[a-zA-Z_][a-zA-Z0-9_]*)\s+(is\s+not\s+distinct\s+from|is\s+distinct\s+from|is\s+not|not\s+in|@@|<=>|>=|<=|==|!=|<>|~\*|=|>|<|eq|neq|gt|lt|gte|lte|is|in|between|like|ilike|~|contains|exists|overlap|any|point)\s+(.*)$', re.IGNORECASE)    # "<column> <operator> <value>"
FILTER_VALUE_OPS = {"=":"=","==":"=","eq":"=","!=":"!=","<>":"!=","neq":"!=",">":">","gt":">","<":"<","lt":"<",">=":">=","gte":">=","<=":"<=","lte":"<=","is":"IS","is not":"IS NOT","in":"IN","not in":"NOT IN","between":"BETWEEN","is distinct from":"IS DISTINCT FROM","is not distinct from":"IS NOT DISTINCT FROM"}
FILTER_STRING_OPS = {"like":"LIKE","ilike":"ILIKE","~":"~","~*":"~*"}

async def func_postgres_where_build(*, cache_postgres_schema: dict, table: str, filter: list, prefix: str = "", read_blocked: list = None) -> tuple:
    """Build a SQL WHERE clause with support for recursion, logical operators (_or, _and), flat SQL strings, and explicit operator syntax."""
    if not table: raise Exception("table required")
    if cache_postgres_schema is not None and table not in cache_postgres_schema: raise Exception(f"table '{table}' not found")
    values = []
    blocked_cols = func_postgres_read_blocked(read_blocked=read_blocked)
    filter_pattern, value_ops, string_ops = FILTER_PATTERN, FILTER_VALUE_OPS, FILTER_STRING_OPS
    table_schema = cache_postgres_schema.get(table, {})
    def normalize_filter_value(column, operator, raw_val):
        if operator in ("@@", "<=>"): return raw_val.strip()    # the search words as typed (quotes mark a phrase), or the vector
        raw_val = raw_val.strip().strip("'").strip('"').strip("(").strip(")")
        datatype = str(table_schema.get(column, {}).get("datatype", ""))
        is_list = operator in ("between", "in", "not in", "overlap") or (operator == "contains" and ("[]" in datatype or "array" in datatype))    # list operators only: a text or JSON value keeps its commas
        return raw_val.replace(" AND ", "|").replace(" and ", "|").replace(",", "|") if is_list else raw_val
    def parse_filter_item(item):
        match = filter_pattern.match(item.strip())
        if not match: raise Exception(f"invalid filter: {item.strip()}")
        col, operator, raw_val = match.groups()
        col, operator = col.strip('"'), operator.lower()
        return {col: f"{operator},{normalize_filter_value(col, operator, raw_val)}"}
    def split_or(item):
        """The parts of "a = 1 OR b = 2": split on OR outside quotes, and only when every part is a filter, so a value such as %cats or dogs% stays whole."""
        if "or" not in item.lower() or re.match(r"^\s*\S+\s+@@\s", item): return [item]    # no OR to split on; a search's own "or" stays in it
        parts = re.split(r"""\s+OR\s+(?=(?:[^'"]|'[^']*'|"[^"]*")*$)""", item, flags=re.IGNORECASE)
        return parts if len(parts) > 1 and all(filter_pattern.match(part.strip()) for part in parts) else [item]
    def parse_filter_list(filter_list):
        # Every entry is ANDed; a repeated key moves into _and rather than overwriting the earlier condition.
        converted_filters = {}
        def add_filter(key, val):
            if key == "_and":
                if not isinstance(val, list): raise Exception("_and must be a list of objects")
                converted_filters.setdefault("_and", []).extend(val)
            elif key in converted_filters:
                converted_filters.setdefault("_and", []).append({key: converted_filters.pop(key)})
                converted_filters["_and"].append({key: val})
            elif "_and" in converted_filters:
                converted_filters["_and"].append({key: val})
            else:
                converted_filters[key] = val
        for item in filter_list:
            if isinstance(item, dict):
                for key, val in item.items(): add_filter(key, val)
                continue
            if not isinstance(item, str): raise Exception(f"invalid filter: {item!r}")
            or_parts = split_or(item)
            if len(or_parts) > 1:
                add_filter("_and", [{"_or": [parse_filter_item(part) for part in or_parts]}])
                continue
            add_filter(*next(iter(parse_filter_item(item).items())))
        return converted_filters
    def bind_next(val):
        bind_idx = len(values) + 1
        values.append(val)
        return bind_idx
    def validate_filter_column(filter_key):
        norm_key = str(filter_key).strip().strip('"')
        if norm_key in blocked_cols: raise Exception(f"filtering on column '{norm_key}' is blocked")
        if filter_key not in table_schema: raise Exception(f"invalid filter column: {filter_key} for table: {table}")
        func_postgres_identifier_check(name=filter_key, is_loose=True)
    def allowed_operators(datatype, is_json, is_array):
        if datatype == "tsvector": return ["@@"]    # a search column takes words, nothing else
        if datatype.startswith("vector"): return ["<=>", "is", "is not"]    # a vector column: its nearest rows, or whether it is filled
        allowed_ops = list(value_ops.keys())
        if any(x in datatype for x in ("text", "char", "varchar")): allowed_ops += list(string_ops.keys())
        if is_array: allowed_ops += ["contains", "overlap", "any"]
        if is_json: allowed_ops += ["contains", "exists"]
        return allowed_ops
    async def serialize_filter_many(col, val_list, is_base_type=False, schema_override=None):
        obj_list = [{col: None if str(val).lower() == "null" else val} for val in val_list]
        serialized = await func_postgres_serialize(client_password_hasher=None, cache_postgres_schema=schema_override or cache_postgres_schema, table=table, obj_list=obj_list, is_base=is_base_type)
        return [item[col] for item in serialized]
    async def serialize_filter(col, val, is_base_type=False):
        return (await serialize_filter_many(col, [val], is_base_type))[0]
    async def serialize_filter_value(filter_key, operator, raw_val, datatype, is_json, is_array):
        if operator == "contains":
            if is_json:
                if "|" in raw_val and not raw_val.startswith(("{", "[")):
                    parts = raw_val.split("|")    # key|value|type: {"key": value} with the value typed
                    key, text, value_type = parts[0], parts[1], parts[2].lower() if len(parts) > 2 else "str"
                    value = int(text) if value_type == "int" else func_request_bool_parse(value=text) if value_type == "bool" else float(text) if value_type == "float" else text
                    return orjson.dumps({key: value}).decode()
                try: return orjson.dumps(orjson.loads(raw_val)).decode('utf-8')
                except orjson.JSONDecodeError: return raw_val
            if is_array:
                parts = raw_val.split("|")
                elem_type = datatype.replace("[]", "").replace("array", "").replace("int4", "int").replace("_", "").strip()
                fake_schema = {table: {**cache_postgres_schema.get(table, {}), filter_key: {"datatype": elem_type}}}
                return await serialize_filter_many(filter_key, [x.strip() for x in parts], 1, fake_schema)
            return await serialize_filter(filter_key, raw_val)
        if operator == "overlap":
            fake_schema = {table: {**cache_postgres_schema.get(table, {}), filter_key: {"datatype": datatype.replace("[]", "").replace("array", "").strip()}}}
            return await serialize_filter_many(filter_key, [x.strip() for x in raw_val.split("|")], 1, fake_schema)
        if operator in ("in", "not in", "between"):
            return await serialize_filter_many(filter_key, [x.strip() for x in raw_val.split("|")], 1 if is_array else 0)
        if operator == "any":
            fake_schema = {table: {**cache_postgres_schema.get(table, {}), filter_key: {"datatype": datatype.replace("[]", "").replace("array", "").strip()}}}
            return (await serialize_filter_many(filter_key, [raw_val], 1, fake_schema))[0]
        return await serialize_filter(filter_key, raw_val, 1 if is_json and operator == "exists" else 0)
    def build_condition_sql(filter_key, operator, serialized_val, is_json, is_array=False):
        if serialized_val is None:
            if operator in ("is", "is not", "is distinct from", "is not distinct from"): return f'{prefix}"{filter_key}" {value_ops[operator]} NULL'
            if value_ops.get(operator) in ("=", "!="): return f'{prefix}"{filter_key}" {"IS" if value_ops[operator] == "=" else "IS NOT"} NULL'
            raise Exception(f"operator {operator} cannot compare {filter_key} with null; use 'is null' or 'is not null'")
        if operator == "contains":
            bind_idx = bind_next(serialized_val)
            return f'{prefix}"{filter_key}" @> ${bind_idx}{"::jsonb" if is_json else ""}'
        if operator == "exists":
            bind_idx = bind_next(serialized_val)
            return f'{prefix}"{filter_key}" ? ${bind_idx}'
        if operator == "overlap":
            bind_idx = bind_next(serialized_val)
            return f'{prefix}"{filter_key}" && ${bind_idx}'
        if operator == "any":
            bind_idx = bind_next(serialized_val)
            return f'${bind_idx} = ANY({prefix}"{filter_key}")'
        if operator in ("in", "not in") and not is_json and not is_array:    # one array bind: the same SQL text for any number of values, so asyncpg's statement cache serves every list length (NULLs compare as in IN)
            return f'{prefix}"{filter_key}" {"= ANY" if operator == "in" else "<> ALL"}(${bind_next(serialized_val)})'
        if operator in ("in", "not in"):    # whole arrays or JSON values: one placeholder each (ANY would walk into an array's elements)
            bind_idx = len(values) + 1
            placeholders = [f"${bind_idx + i}" for i in range(len(serialized_val))]
            values.extend(serialized_val)
            return f'{prefix}"{filter_key}" {value_ops[operator]} ({",".join(placeholders)})'
        if operator == "between":
            bind_idx = len(values) + 1
            values.extend(serialized_val)
            return f'{prefix}"{filter_key}" BETWEEN ${bind_idx} AND ${bind_idx+1}'
        bind_idx = bind_next(serialized_val)
        # IS only accepts literals; the DISTINCT FROM forms keep null-safe semantics with a bound value.
        if operator in ("is", "is not"): return f'{prefix}"{filter_key}" {"IS NOT DISTINCT FROM" if operator == "is" else "IS DISTINCT FROM"} ${bind_idx}'
        return f'{prefix}"{filter_key}" {(value_ops.get(operator) or string_ops.get(operator))} ${bind_idx}'
    async def build_filter(filter_obj, is_root=True):
        if not filter_obj: return ""
        if isinstance(filter_obj, list) and is_root:
            filter_obj = parse_filter_list(filter_obj)
        conditions = []
        for filter_key, expression in filter_obj.items():
            if filter_key in ("_or", "_and"):
                if not isinstance(expression, list): raise Exception(f"{filter_key} must be a list of objects")
                inner_conditions = []
                for sub_filter in expression:
                    sub_where = await build_filter(sub_filter, is_root=False)
                    if sub_where: inner_conditions.append(sub_where)
                if inner_conditions:
                    logic_op = " OR " if filter_key == "_or" else " AND "
                    joined_conditions = (f' {logic_op} ').join(inner_conditions)
                    conditions.append(joined_conditions if filter_key == "_and" and len(inner_conditions) == 1 else f"({joined_conditions})")
                continue
            validate_filter_column(filter_key)
            clean_expr = str(expression)
            if clean_expr.lower().startswith("=,"): clean_expr = clean_expr[2:]
            if clean_expr.lower().startswith("point,"):
                _, coords = clean_expr.split(",", 1)
                lon, lat, min_meter, max_meter = [float(x) for x in coords.split("|")]
                bind_idx = len(values) + 1
                point = f"ST_Point(${bind_idx}, ${bind_idx+1})::geography"
                conditions.append(f'(ST_DWithin({prefix}"{filter_key}", {point}, ${bind_idx+3}) AND ST_Distance({prefix}"{filter_key}", {point}) BETWEEN ${bind_idx+2} AND ${bind_idx+3})')    # ST_DWithin lets the gist index find the rows; the same results
                values.extend([lon, lat, min_meter, max_meter])
                continue
            if "," not in str(expression): raise Exception(f"invalid expression for {filter_key}: {expression}. Expected 'operator,value'")
            datatype = table_schema.get(filter_key, {}).get("datatype", "text").lower()
            is_json, is_array = "json" in datatype, "[]" in datatype or "array" in datatype
            operator, raw_val = [x.strip() for x in expression.split(",", 1)]
            operator = operator.lower()
            if operator not in allowed_operators(datatype, is_json, is_array): raise Exception(f"invalid operator: {operator} for {filter_key}")
            if operator == "@@":    # full-text search: the words as typed, read in the column's own language
                conditions.append(f'{prefix}"{filter_key}" @@ {func_postgres_search_query(column=table_schema[filter_key], bind=bind_next(raw_val))}'); continue
            if operator == "<=>":    # nearest rows: the vector is checked here and bound by the order (order=<column>); the filter keeps rows that have one
                func_postgres_vector_text(value=raw_val, datatype=datatype)
                conditions.append(f'{prefix}"{filter_key}" IS NOT NULL'); continue
            serialized_val = await serialize_filter_value(filter_key, operator, raw_val, datatype, is_json, is_array)
            condition_sql = build_condition_sql(filter_key, operator, serialized_val, is_json, is_array)
            if condition_sql: conditions.append(condition_sql)
        prefix_sql = "WHERE " if is_root else ""
        return (prefix_sql + " AND ".join(conditions)) if conditions else ""
    where_sql = await build_filter(filter)
    return where_sql, values

def func_postgres_relation_parse(*, relation: Any) -> list:
    """The parts of one relation string "source_col,target_table,target_col,op,val" (val may hold commas), trimmed; the gate (func_object_access) and func_postgres_relation read it the same way."""
    return [part.strip() for part in str(relation).split(",", 4)]

async def func_postgres_relation(*, client_postgres: asyncpg.Pool | None, client_postgres_conn: asyncpg.Connection | None = None, obj_list: list, relation: list, config_sql_read_relation_rows_max: int, blocked_tables: list = None, read_blocked: list = None, cache_postgres_schema: dict = None) -> list:
    """Standardized relationship logic: handles both aggregates (count, sum, etc) and associations (fetching rows) from source to target."""
    if not relation or not obj_list: return obj_list
    blocked_tables_set = set(blocked_tables) if blocked_tables is not None else set()
    blocked_columns = func_postgres_read_blocked(read_blocked=read_blocked)
    relations = relation if isinstance(relation, (list, tuple)) else [relation]
    for rel_str in relations:
        if not rel_str: continue
        parts = func_postgres_relation_parse(relation=rel_str)
        if len(parts) < 5: raise Exception("relation must have 5 parts: source_col,target_table,target_col,op,val")
        source_col, target_table, target_col, op, val = parts
        if source_col in blocked_columns or target_col in blocked_columns: raise Exception("relation contains restricted column")
        if "*" in blocked_tables_set or target_table in blocked_tables_set: raise Exception(f"relation read disabled for table: {target_table}")
        op_parts = op.split("|")
        op_main = op_parts[0].lower()
        for name in (target_table, op_main): func_postgres_identifier_check(name=name)
        for name in (source_col, target_col, *([] if val == "*" else [v.strip() for v in val.split(",")])): func_postgres_identifier_check(name=name, is_loose=True)
        if val != "*" and any(v.strip() in blocked_columns for v in val.split(",")): raise Exception("relation contains restricted column")
        if val in blocked_columns: raise Exception("relation contains restricted column")
        if any(source_col not in r for r in obj_list): raise Exception(f"relation source column missing from selected columns: {source_col}")
        source_ids = {r.get(source_col) for r in obj_list if r.get(source_col) is not None}
        if not source_ids: continue
        client = client_postgres_conn or client_postgres
        if op_main in ("count", "sum", "avg", "min", "max"):
            val_sql = "*" if val == "*" else f'"{val}"'
            sql = f'SELECT "{target_col}" AS id, {op_main}({val_sql}) AS value FROM "{target_table}" WHERE "{target_col}" = ANY($1) GROUP BY "{target_col}";'  # noqa: S608 - identifiers pattern-checked and quoted, values bound as $n
            rows = await client.fetch(sql, list(source_ids))
            mapping = {str(r["id"]): r["value"] for r in rows}
            for obj in obj_list:
                sid = str(obj.get(source_col))
                obj[f"{target_table}_{op_main}"] = mapping.get(sid, 0 if op_main == "count" else None)
        elif op_main == "fetch":
            if len(op_parts) < 2 or not op_parts[1].isdigit(): raise Exception("explicit limit required in relation fetch (e.g. fetch|10)")
            custom_limit = int(op_parts[1])
            if custom_limit > config_sql_read_relation_rows_max: raise Exception(f"relation fetch limit {custom_limit} exceeds maximum allowed: {config_sql_read_relation_rows_max}")
            if cache_postgres_schema and target_table in cache_postgres_schema and "id" not in cache_postgres_schema[target_table]: raise func_api_error(message=f"table '{target_table}' has no id: relation fetch needs one (it takes the newest rows by id)", status_code=400)
            cols_sql = "*" if val == "*" else ",".join([f'"{v.strip()}"' for v in val.split(",")])
            if val != "*" and "id" not in val.split(",") and target_col != "id": cols_sql += f',"{target_col}"'
            sql = f'SELECT * FROM (SELECT {cols_sql}, "{target_col}" AS relation_id, ROW_NUMBER() OVER(PARTITION BY "{target_col}" ORDER BY id DESC) as rn FROM "{target_table}" WHERE "{target_col}" = ANY($1)) t WHERE rn <= $2'  # noqa: S608 - identifiers pattern-checked and quoted, values bound as $n
            rows = await client.fetch(sql, list(source_ids), custom_limit)
            mapping = defaultdict(list)
            for row in rows:
                fetched = dict(row)
                fetched.pop("rn", None)
                relation_id = str(fetched.pop("relation_id", None))
                for column in blocked_columns: fetched.pop(column, None)
                mapping[relation_id].append(fetched)
            for obj in obj_list:
                sid = str(obj.get(source_col))
                if target_col == "id": obj[target_table] = mapping[sid][0] if mapping[sid] else None
                else: obj[target_table] = mapping[sid]
        else: raise Exception(f"invalid operator: {op}")
    return obj_list
