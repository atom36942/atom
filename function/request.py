# import
import math
from typing import Any
import orjson
from fastapi import Request

import csv
import io

# function
BOOL_TEXT = {"true": True, "1": True, "yes": True, "on": True, "t": True, "y": True, "false": False, "0": False, "no": False, "off": False, "f": False, "n": False}    # the one set of true/false words: query strings, bodies, .env, filters and CSV cells (t/f as Postgres writes them)

def func_request_bool_parse(*, value: Any, default: bool | None = None) -> bool | None:
    """value as True or False: a bool, or text of BOOL_TEXT in any case (true/false, 1/0, yes/no, on/off, t/f, y/n); None gives default; anything else is a ValueError (400)."""
    if value is None: return default
    if isinstance(value, bool): return value
    if (parsed := BOOL_TEXT.get(str(value).strip().lower())) is None: raise ValueError(f"invalid boolean value: {value!r}; use true or false")
    return parsed

async def func_request_form_close(*, request: Request) -> None:
    """Close the upload temp files of forms read by func_request_param_read; FastAPI only closes forms it parses itself."""
    for form_data in getattr(request.state, "form_list", []): await form_data.close()
    request.state.form_list = []

def func_request_param_types(*, strict_types: bool) -> dict:
    """func_request_param_read's converters by spec type, built once per strict_types at import (not per call): strict_types refuses lossy numbers and a non-object dict."""
    def smart_dict(value):
        if value is None: return {}
        if isinstance(value, dict): return value
        if isinstance(value, str):
            value = value.strip()
            if value.startswith("{"):
                parsed = orjson.loads(value)
                if isinstance(parsed, dict): return parsed
        if strict_types: raise ValueError("expected an object")
        return {}
    def smart_list(value):
        if value is None: return []
        if isinstance(value, list): return value
        if isinstance(value, str):
            value = value.strip()
            if not value: return []
            if value.startswith(("[", "{")):
                parsed = orjson.loads(value)
                return parsed if isinstance(parsed, list) else [parsed]
            return [x.strip() for x in value.split(",") if x.strip()]
        return [value]
    def smart_int(value):
        if strict_types:
            if isinstance(value, bool): raise ValueError("boolean is not an integer")
            if not isinstance(value, (int, str)):
                if not isinstance(value, float) or not value.is_integer():
                    raise ValueError("expected a whole number")
            if isinstance(value, str) and "_" in value: raise ValueError("underscore digit separators not allowed")
        return int(value)
    def smart_float(value):
        if strict_types and isinstance(value, bool): raise ValueError("boolean is not a number")
        val = float(value)
        if not math.isfinite(val): raise ValueError("number must be finite")
        return val
    return {
        "int": smart_int, "bigint": smart_int, "smallint": smart_int, "integer": smart_int, "int4": smart_int, "int8": smart_int,
        "float": smart_float, "number": smart_float, "numeric": smart_float,
        "str": str, "any": lambda value: value,
        "bool": lambda v: func_request_bool_parse(value=v),
        "dict": smart_dict, "object": smart_dict,
        "file": lambda value: [item for item in (value if isinstance(value, list) else [value] if value is not None else []) if hasattr(item, "file")],
        "list": smart_list
    }

PARAM_TYPE, PARAM_TYPE_STRICT = func_request_param_types(strict_types=False), func_request_param_types(strict_types=True)
PARAM_TYPE_OPENAPI = {**dict.fromkeys(("int", "bigint", "smallint", "integer", "int4", "int8"), "integer"), **dict.fromkeys(("float", "number", "numeric"), "number"), "str": "string", "any": "string", "bool": "boolean", "dict": "object", "object": "object", "file": "string", "list": "array"}    # each spec type as the OpenAPI spec names it (func_openapi_spec_generate): the same names as PARAM_TYPE

async def func_request_param_read(*, request: Request, mode: str, param_specs: list, strict: bool = False, strict_types: bool = False, reject_unknown: bool = False) -> dict:
    """Read and validate parameters from query, form, body or header.

    strict selects specified fields only; reject_unknown rejects extra fields.
    strict_types rejects malformed/non-object JSON bodies, lossy integer conversion
    and invalid objects. Specs support minimum/maximum and min_length/max_length after conversion.
    """
    if not isinstance(strict, bool): raise Exception("strict must be bool")
    for name, value in (("strict_types", strict_types), ("reject_unknown", reject_unknown)):
        if not isinstance(value, bool): raise Exception(f"{name} must be bool")
    params_dict = {}
    if mode == "query":
        params_dict = {k: v for k, v in request.query_params.items() if k not in ("is_disable_cache", "is_background", "connection")}    # the middleware's params (connection: the database, checked against is_connection_param), never route params
    elif mode == "form":
        form_data = await request.form()
        request.state.form_list = [*getattr(request.state, "form_list", []), form_data]    # upload temp files, closed by func_request_form_close
        params_dict = {key: val for key, val in form_data.items() if isinstance(val, str)}
        for key in form_data.keys():
            files = [x for x in form_data.getlist(key) if not isinstance(x, str)]
            if files:
                params_dict[key] = files
    elif mode == "body":
        try:
            json_payload = await request.json()
        except Exception as e:
            if getattr(e, "status_code", None) == 413: raise    # body over config_request_body_max_kb
            if strict_types: raise Exception("request body must contain valid JSON") from None
            json_payload = None
        if strict_types and not isinstance(json_payload, dict):
            raise Exception("request body must be a JSON object")
        params_dict = json_payload if isinstance(json_payload, dict) else {"body": json_payload}
    elif mode == "header":
        params_dict = {k.lower(): v for k, v in request.headers.items()}
    else:
        raise Exception(f"invalid mode: {mode}")
    if param_specs is None:
        if reject_unknown: raise Exception("reject_unknown requires parameter specifications")
        return params_dict
    TYPE_MAP = PARAM_TYPE_STRICT if strict_types else PARAM_TYPE
    names = {spec["name"] for spec in param_specs}
    if reject_unknown and set(params_dict) - names: raise Exception("request contains unknown parameters")
    output_dict = params_dict.copy() if not strict else {}
    for param_spec in param_specs:
        if not isinstance(param_spec, dict): raise Exception(f"invalid parameter specification: expected dict, got {type(param_spec)}")
        if "name" not in param_spec or "type" not in param_spec: raise Exception("parameter specification requires 'name' and 'type'")
        key = param_spec["name"]
        dtype = param_spec["type"]
        is_required = param_spec.get("required", False)
        if not isinstance(is_required, bool): raise Exception(f"parameter '{key}' required must be bool")
        allowed_values = param_spec.get("allowed")
        default_value = param_spec.get("default")
        if not isinstance(dtype, str) or (dtype not in TYPE_MAP and not (dtype.startswith("list:") and dtype[5:] in TYPE_MAP and dtype[5:] not in ("list", "file"))): raise Exception(f"parameter '{key}' has invalid dtype '{dtype}': use one of {', '.join(TYPE_MAP)} or list:<one of them but list and file>")
        if is_required and default_value is not None: raise Exception(f"parameter '{key}' is required, default must be None")
        if allowed_values is not None and not isinstance(allowed_values, (list, tuple)): raise Exception(f"parameter '{key}' allowed_values must be a list or tuple")    # checked before it is used below
        if default_value is not None and allowed_values is not None and default_value not in allowed_values:
            raise Exception(f"parameter '{key}' default '{default_value}' violating allowed_values: {allowed_values}")
        val = params_dict.get(key)
        if val is None:
            val = default_value
        if isinstance(val, str) and val.lower() in ("null", "undefined"):
            val = default_value
        if dtype == "file" and isinstance(val, str):
            hint = f" received '{val}'" if val else ""
            raise Exception(f"parameter '{key}' expected file upload but received text field{hint}; use curl -F '{key}=@/path/to/file'")
        if is_required:
            if val is None:
                raise Exception(f"parameter '{key}' missing")
            if isinstance(val, str) and not val.strip():
                raise Exception(f"parameter '{key}' cannot be empty")
        if val is not None:
            try:
                if dtype.startswith("list:"):
                    inner_type = dtype[5:]
                    val_list = TYPE_MAP["list"](val)
                    val = [TYPE_MAP[inner_type](x) for x in val_list]
                else:
                    val = TYPE_MAP[dtype](val)
            except Exception:
                raise Exception(f"parameter '{key}' invalid type {dtype}") from None
        if is_required:
            if dtype == "file" and (not isinstance(val, list) or len(val) == 0):
                raise Exception(f"parameter '{key}' missing or invalid file upload")
            if dtype == "list" and (not isinstance(val, list) or len(val) == 0):
                 raise Exception(f"parameter '{key}' missing or empty list")
        if val is not None and allowed_values is not None and val not in allowed_values: raise Exception(f"parameter '{key}' value not allowed, allowed: {allowed_values}")
        if val is not None:
            for bound, operator in (("minimum", "lower"), ("maximum", "upper")):
                limit = param_spec.get(bound)
                if limit is not None:
                    if isinstance(val, bool) or not isinstance(val, (int, float)):
                        raise Exception(f"parameter '{key}' {bound} requires a number")
                    if (operator == "lower" and not val >= limit) or (operator == "upper" and not val <= limit):
                        raise Exception(f"parameter '{key}' violates {bound} {limit}")
            for bound, operator in (("min_length", "lower"), ("max_length", "upper")):
                limit = param_spec.get(bound)
                if limit is not None:
                    if not isinstance(val, (str, list, dict)):
                        raise Exception(f"parameter '{key}' {bound} requires text, a list or an object")
                    if (operator == "lower" and len(val) < limit) or (operator == "upper" and len(val) > limit):
                        raise Exception(f"parameter '{key}' violates {bound} {limit}")
        output_dict[key] = val
    return output_dict

def func_request_audit_fields_add(*, request: Request, obj_list: list, field: str = "created_by_id") -> list:
    """Inject current user ID into payload objects for audit field tracking."""
    user_id = getattr(getattr(request, "state", None), "user", {}).get("id")
    if user_id:
        return [dict(item, **{field: user_id}) for item in obj_list]
    return obj_list

async def func_request_object_list_read(*, request: Request) -> list:
    """Extract single or batch object payload list from request body."""
    ob = await func_request_param_read(request=request, mode="body", strict=False, param_specs=[])
    return ob.get("obj_list", [ob])

CSV_BATCH_ROWS = 5000    # CSV rows read and written per batch, so memory stays flat at any file size

async def func_request_csv_chunks_read(*, upload_file: Any, chunk_size: int):
    """Generator: reads an uploaded CSV file in chunks and yields lists of dictionaries."""
    is_wrapped_upload = hasattr(upload_file, "file")
    if is_wrapped_upload:
        await upload_file.seek(0)
        f = io.TextIOWrapper(upload_file.file, encoding="utf-8-sig", newline="")    # utf-8-sig: a BOM (Atom's own export, Excel) is not part of the first column's name
    else:
        content = await upload_file.read()
        try: f = io.StringIO(content.decode("utf-8-sig"))
        except UnicodeDecodeError as e: raise Exception(f"the CSV file is not UTF-8: {e}") from None
    chunk = []
    try:
        reader = csv.DictReader(f)
        try:
            for row in reader:
                chunk.append(row)
                if len(chunk) >= chunk_size:
                    yield chunk
                    chunk = []
        except (UnicodeDecodeError, csv.Error) as e: raise Exception(f"the CSV file is not UTF-8 CSV: {e}") from None    # a client's file (400), never a 500
        if chunk: yield chunk
    finally:
        if is_wrapped_upload: f.detach()
