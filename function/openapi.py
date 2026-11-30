# import
import ast
import inspect
import re
from typing import Any
from starlette.datastructures import State
from .request import PARAM_TYPE_OPENAPI

# function
BEARER_SECURITY = {"BearerAuth": {"type": "http", "scheme": "bearer", "bearerFormat": "JWT"}}
CONNECTION_PARAM = {"name": "connection", "in": "query", "required": False, "description": "connection name from config_postgres_url_<name>; default master", "schema": {"type": "string", "default": "master"}}

def _openapi_plain(value: Any) -> bool:
    """A value the spec may show as it is: None, text, numbers, booleans, and lists and dicts of them (a module constant such as function/route_param_spec.py's)."""
    if isinstance(value, (list, tuple)): return all(_openapi_plain(item) for item in value)
    if isinstance(value, dict): return all(isinstance(key, str) and _openapi_plain(item) for key, item in value.items())
    return value is None or isinstance(value, (str, int, float, bool))

def _openapi_eval(node: Any, scope: dict) -> Any:
    """The value of a route's literal expression (its param_specs, a returned dict), evaluated without running the route: constants, the route module's plain names, app_state.<name>, lists, dicts,
    a + b, x if c else y, comparisons, and a filtered list comprehension; None for anything else. scope: {"globals": the route module's names, "app_state"}."""
    evaluate = lambda child: _openapi_eval(child, scope)
    if isinstance(node, ast.Constant): return node.value
    if isinstance(node, ast.Name) and node.id in scope["globals"] and _openapi_plain(scope["globals"][node.id]): return scope["globals"][node.id]
    if isinstance(node, (ast.List, ast.Tuple)): return [evaluate(item) for item in node.elts]
    if isinstance(node, ast.Dict): return {evaluate(key): evaluate(value) for key, value in zip(node.keys, node.values, strict=True)}
    if isinstance(node, ast.Attribute) and getattr(node.value, "id", None) == "app_state" and scope["app_state"]: return getattr(scope["app_state"], node.attr, None)
    if isinstance(node, ast.IfExp): return evaluate(node.body) if evaluate(node.test) else evaluate(node.orelse)
    if isinstance(node, ast.Compare):
        left = evaluate(node.left)
        for operator, right_node in zip(node.ops, node.comparators, strict=True):
            right = evaluate(right_node)
            if (isinstance(operator, ast.NotEq) and left == right) or (isinstance(operator, ast.Eq) and left != right) or (isinstance(operator, ast.In) and left not in right) or (isinstance(operator, ast.NotIn) and left in right): return False
        return True
    if isinstance(node, ast.ListComp) and len(node.generators) == 1:
        generator = node.generators[0]
        items = evaluate(generator.iter)
        if not isinstance(items, list): return None
        if len(generator.ifs) == 1 and isinstance(condition := generator.ifs[0], ast.Compare) and isinstance(condition.left, ast.Name) and condition.left.id == generator.target.id and len(condition.ops) == 1 and isinstance(other := evaluate(condition.comparators[0]), (list, tuple, set)):
            if isinstance(condition.ops[0], ast.NotIn): return [item for item in items if item not in other]
            if isinstance(condition.ops[0], ast.In): return [item for item in items if item in other]
        return items
    if isinstance(node, ast.BoolOp):
        values = [evaluate(value) for value in node.values]
        return all(values) if isinstance(node.op, ast.And) else any(values)
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add):
        left, right = evaluate(node.left), evaluate(node.right)
        if left is not None and right is not None: return left + right
    if isinstance(node, ast.Call) and getattr(node.func, "id", None) == "list" and node.args and (value := evaluate(node.args[0])) is not None: return list(value)
    return None

def _openapi_ast_schema(node: Any, scope: dict) -> dict:
    """A JSON schema of a route's returned expression: objects and arrays from its literal shape, a typed default for anything _openapi_eval can read, else a string."""
    if isinstance(node, ast.Dict): return {"type": "object", "properties": {key: _openapi_ast_schema(value, scope) for key_node, value in zip(node.keys, node.values, strict=True) if (key := _openapi_eval(key_node, scope))}}
    if isinstance(node, (ast.List, ast.Tuple)): return {"type": "array", "items": _openapi_ast_schema(node.elts[0], scope) if node.elts else {"type": "string"}}
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.BitOr): return {"type": "object", "properties": {**_openapi_ast_schema(node.left, scope).get("properties", {}), **_openapi_ast_schema(node.right, scope).get("properties", {})}}
    value = _openapi_eval(node, scope)
    if isinstance(value, (int, float, bool)): return {"type": "boolean" if isinstance(value, bool) else "integer" if isinstance(value, int) else "number", "default": value}
    if isinstance(value, list): return {"type": "array", "items": {"type": "string"}}
    if isinstance(value, dict): return {"type": "object", "properties": {key: {"type": "string", "default": str(item)} for key, item in value.items()}}
    return {"type": "string", "default": str(value) if value is not None else None}

def _openapi_param_schema(spec: dict, regex: tuple | None) -> dict:
    """The schema of one param spec (func_request_param_read): its type (PARAM_TYPE_OPENAPI), default, allowed values as enum, bounds, and the users column's regex as pattern."""
    datatype = spec.get("type", "str")
    schema = {"type": PARAM_TYPE_OPENAPI.get(datatype.split(":")[0], "string"), "format": "binary" if datatype == "file" else None, "default": spec.get("default"), "pattern": regex[0] if regex else None}
    if ":" in datatype: schema["items"] = {"type": PARAM_TYPE_OPENAPI.get(datatype.split(":")[1], "string")}
    if isinstance(spec.get("allowed"), (list, tuple)): schema["enum"] = list(spec["allowed"])
    is_array = schema["type"] == "array"
    for key, name in {"minimum": "minimum", "maximum": "maximum", "min_length": "minItems" if is_array else "minLength", "max_length": "maxItems" if is_array else "maxLength"}.items():
        if spec.get(key) is not None: schema[name] = spec[key]
    return {key: value for key, value in schema.items() if value is not None}

def _openapi_route_params(*, op: dict, tree: Any, scope: dict, path: str) -> None:
    """Add a route's params to op from its source: each literal func_request_param_read(mode=..., param_specs=...) call (query and header params, or a JSON or form body), and an object body for func_request_object_list_read.
    A route that calls func_postgres_column_regex_check takes users fields: their regex and message are shown on the params of the same name. This is why route helpers never read params: the spec comes from the literal call in the route."""
    nodes = list(ast.walk(tree))    # walked once, read twice
    is_regex = any(isinstance(node, ast.Call) and "func_postgres_column_regex_check" in (getattr(node.func, "id", None), getattr(node.func, "attr", None)) for node in nodes)
    users_regex = ((getattr(scope["app_state"], "cache_column_regex", None) or {}).get("master") or {}).get("users") or {} if is_regex else {}
    for node in nodes:
        if isinstance(node, ast.Return):
            try: op["responses"]["200"]["content"] = {"application/json": {"schema": _openapi_ast_schema(node.value, scope)}}
            except Exception as e: print(f"⚠️ openapi {path}: response schema skipped: {e}")
        if not isinstance(node, ast.Call): continue
        name = getattr(node.func, "id", None) or getattr(node.func, "attr", None)
        if name == "func_request_object_list_read":
            schema = op.setdefault("requestBody", {}).setdefault("content", {}).setdefault("application/json", {}).setdefault("schema", {"type": "object", "properties": {}, "required": []})
            op["requestBody"].update(required=True, description="A single record object, or an object with an obj_list array for batch operations. Record fields depend on the selected table.")
            schema["additionalProperties"] = True
            continue
        if name != "func_request_param_read": continue
        try:
            keywords = {keyword.arg: keyword.value for keyword in node.keywords}
            mode = _openapi_eval(keywords["mode"], scope) if "mode" in keywords else (_openapi_eval(node.args[1], scope) if len(node.args) > 1 else None)
            specs = _openapi_eval(keywords["param_specs"], scope) if "param_specs" in keywords else (_openapi_eval(node.args[2], scope) if len(node.args) > 2 else None)
            if specs is None: continue
            specs = [spec for spec in specs if isinstance(spec, dict) and "name" in spec]
            if mode in ("header", "query"):
                for spec in specs:
                    regex = users_regex.get(spec["name"])
                    op["parameters"] = [param for param in op["parameters"] if param["name"] != spec["name"]] + [{"name": spec["name"], "in": mode, "required": bool(spec.get("required", False)), **({"description": regex[1]} if regex and len(regex) > 1 else {}), "schema": _openapi_param_schema(spec, regex)}]
            elif mode in ("body", "form"):
                media_type = "application/json" if mode == "body" else "multipart/form-data"
                schema = op.setdefault("requestBody", {"content": {media_type: {"schema": {"type": "object", "properties": {}, "required": []}}}})["content"][media_type]["schema"]
                if "reject_unknown" in keywords and _openapi_eval(keywords["reject_unknown"], scope) is True: schema["additionalProperties"] = False
                for spec in specs:
                    regex = users_regex.get(spec["name"])
                    schema["properties"][spec["name"]] = {**_openapi_param_schema(spec, regex), **({"description": regex[1]} if regex and len(regex) > 1 else {})}
                    if bool(spec.get("required", False)): schema["required"].append(spec["name"])
        except Exception as e: print(f"⚠️ openapi {path}: parameters skipped: {e}")

def func_openapi_spec_generate(*, app_routes: list, app_state: State) -> dict:
    """An OpenAPI 3.0.0 spec of the app's routes (GET /openapi.json, the API page): each operation's config_api rules as x- fields, its path and signature params, and its params, body and response read from the route's source (_openapi_route_params)."""
    config_api = getattr(app_state, "config_api", {}) or {}
    spec = {"openapi": "3.0.0", "info": {"title": "API Documentation", "version": "1.0.0"}, "paths": {}, "components": {"securitySchemes": BEARER_SECURITY}}
    for route in app_routes:
        if not hasattr(route, "path") or not hasattr(route, "endpoint"): continue
        path = route.path
        spec["paths"].setdefault(path, {})
        for method in list(getattr(route, "methods", [])) or (["WS"] if "WebSocket" in type(route).__name__ else []):
            api_cfg = config_api.get(f"{'GET' if method == 'HEAD' else method} {path}") or {}    # each method's own entry, "METHOD /path" (HEAD gets GET's)
            auth = list(api_cfg.get("auth") or [])
            op = {"tags": [path.split("/")[1] or "system" if len(path.split("/")) > 1 else "system"], "parameters": [], "responses": {"200": {"description": "Successful Response"}},
                  "x-auth-required": bool(auth), "x-auth": auth, "x-webhook-verify": (api_cfg.get("webhook_verify") or {}).get("scheme"), "x-ip-allow": bool(api_cfg.get("ip_allow")),
                  "x-token-verify": (api_cfg["token_verify"].get("in", "header") if api_cfg.get("token_verify") else None), "x-roles-allowed": api_cfg.get("user_check_role", None),
                  "x-permission": api_cfg.get("id") if api_cfg.get("user_check_permission") else None,    # the permission id is the route id
                  "x-check-deactivated": "user_check_deactivated" in api_cfg, "x-check-deleted": "user_check_deleted" in api_cfg, "x-id": api_cfg.get("id"), "x-active": api_cfg.get("is_active", True) is not False,
                  "x-cache": {key: api_cfg["cache"].get(key) for key in ("ttl_sec", "mode", "is_per_user")} if isinstance(api_cfg.get("cache"), dict) else None,
                  "x-rate-limit": {key: api_cfg["rate_limit"].get(key) for key in ("limit", "window_sec", "mode")} if isinstance(api_cfg.get("rate_limit"), dict) else None}
            if auth:
                op["security"] = [{"BearerAuth": []}]
                op["parameters"].append({"name": "Authorization", "in": "header", "required": True, "schema": {"type": "string", "default": "Bearer {token}"}})
            op["parameters"] += [{"name": name, "in": "path", "required": True, "schema": {"type": "string"}} for name in re.findall(r"\{(\w+)\}", path)]
            try:
                for name, parameter in inspect.signature(route.endpoint).parameters.items():
                    annotation = parameter.annotation.__name__ if hasattr(parameter.annotation, "__name__") else str(parameter.annotation)
                    if name in ("request", "websocket", "req") or any(word in annotation for word in ("Request", "Response", "WebSocket", "BackgroundTasks")) or any(param["name"] == name for param in op["parameters"]): continue
                    op["parameters"].append({"name": name, "in": "query", "required": parameter.default == inspect.Parameter.empty, "schema": {"type": "integer" if annotation == "int" else "string", "default": None if parameter.default == inspect.Parameter.empty else parameter.default}})
                _openapi_route_params(op=op, tree=ast.parse(inspect.getsource(route.endpoint)), scope={"globals": inspect.unwrap(route.endpoint).__globals__, "app_state": app_state}, path=path)    # names in the route's module (function/route_param_spec.py, files_extend/) resolve too
            except Exception as e: print(f"⚠️ openapi {path}: route skipped: {e}")
            if api_cfg.get("is_connection_param"): op["parameters"] = [param for param in op["parameters"] if param["name"] != "connection"] + [CONNECTION_PARAM]    # the middleware picks master when ?connection= is left out; a route's own spec for the param must not hide that
            spec["paths"][path][method.lower()] = op
    return spec
