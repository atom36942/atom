# type: job

# command: venv/bin/python -m script.config_api_method

# info: Rewrites config_extend.py's plain config_api keys "/path" to "METHOD /path" (Atom 35.0.0), each with its route's method, read from the project's routers without starting the app (no database, no lifespan); API key scopes in a config_extend.py setting named *scope* too.
# - changes only those string keys in config_extend.py's text: formatting and comments stay; prints each change; a second run changes nothing
# - refuses, writing nothing, when a plain key has no route, its path answers several methods (give each method its own entry by hand), or the new key already exists

# import
import ast
import sys
from pathlib import Path
from fastapi import FastAPI
from starlette.routing import WebSocketRoute
from function import func_app_route_list
from function import func_app_router_add
from function import func_app_static_add

# config

# setting
CONFIG_EXTEND = "config_extend.py"
COMMAND = "venv/bin/python -m script.config_api_method"

# logic
def route_methods_read() -> dict:
    """{path: {method}} of every route the project serves (Atom's routers, router_extend/, the /static mount), as config_api keys name them: WS for a websocket, GET for a mount, HEAD never."""
    app = FastAPI(openapi_url=None, docs_url=None, redoc_url=None)
    func_app_router_add(app=app, router_dir=Path("router"), router_order={})
    func_app_static_add(app=app)
    methods = {}
    for route in func_app_route_list(app=app):
        if hasattr(route, "path"): methods.setdefault(route.path, set()).update({"WS"} if isinstance(route, WebSocketRoute) else set(route.methods) - {"HEAD"} if getattr(route, "methods", None) else {"GET"})
    return methods


def literal_find(*, tree) -> tuple:
    """([config_api's string keys], [string items under a setting named *scope*]) as ast.Constant nodes; config_api must be a dict literal ({**base_config_api, ...})."""
    keys, scopes = [], []
    for node in tree.body:
        if not isinstance(node, ast.Assign): continue
        names = [target.id for target in node.targets if isinstance(target, ast.Name)]
        if "config_api" in names:
            if not isinstance(node.value, ast.Dict): raise Exception(f"{CONFIG_EXTEND}: config_api is not a dict literal; change its keys by hand")
            keys += [key for key in node.value.keys if isinstance(key, ast.Constant) and isinstance(key.value, str)]
        if any("scope" in name for name in names): scopes += [item for item in ast.walk(node.value) if isinstance(item, ast.Constant) and isinstance(item.value, str) and item.value.startswith("/")]
    return keys, scopes


def change_plan(*, keys, scopes, methods) -> tuple:
    """([(node, new value)], [problem]): each plain "/path" with its route's one method; a key already "METHOD /path" is left as it is."""
    changes, problems, existing = [], [], {key.value for key in keys}
    for node, kind in [*((key, "key") for key in keys), *((item, "scope") for item in scopes)]:
        path = node.value
        if not path.startswith("/"): continue
        found = sorted(methods.get(path, ()))
        if not found: problems.append(f'line {node.lineno}: {kind} "{path}": no route has this path (renamed or removed? see CHANGELOG.md)')
        elif len(found) > 1: problems.append(f'line {node.lineno}: {kind} "{path}": the path answers {", ".join(found)}; write one entry per method by hand: ' + ", ".join(f'"{method} {path}"' for method in found))
        elif kind == "key" and f"{found[0]} {path}" in existing: problems.append(f'line {node.lineno}: key "{path}": "{found[0]} {path}" is already in config_api; keep one of them')
        else: changes.append((node, f"{found[0]} {path}"))
    return changes, problems


def text_rewrite(*, text, changes) -> str:
    """text with each changed string literal's value replaced in place (the same quotes; ast columns are UTF-8 byte offsets), right to left on each line."""
    lines = text.splitlines(keepends=True)
    for node, value in sorted(changes, key=lambda change: (change[0].lineno, change[0].col_offset), reverse=True):
        line = lines[node.lineno - 1].encode()
        literal = line[node.col_offset:node.end_col_offset].decode()
        if node.end_lineno != node.lineno or literal[:1] not in ("'", '"') or literal[1:2] != "/": raise Exception(f"{CONFIG_EXTEND} line {node.lineno}: {literal} is not a plain string; change it by hand")
        lines[node.lineno - 1] = (line[:node.col_offset] + (literal[0] + value + literal[-1]).encode() + line[node.end_col_offset:]).decode()
    return "".join(lines)


def main():
    path = Path(CONFIG_EXTEND)
    if not path.is_file(): sys.exit(f"Error: no {CONFIG_EXTEND} here: run {COMMAND} from the project's root")
    text = path.read_text(encoding="utf-8")
    try:
        keys, scopes = literal_find(tree=ast.parse(text))
        changes, problems = change_plan(keys=keys, scopes=scopes, methods=route_methods_read())
    except Exception as e: sys.exit(f"Error: {e}")
    if problems: sys.exit(f"Nothing changed: {len(problems)} to fix by hand in {CONFIG_EXTEND}, then run again:\n" + "\n".join(f"- {problem}" for problem in problems))
    if not changes: return print(f"{CONFIG_EXTEND}: every config_api key is already \"METHOD /path\"; nothing to change")
    path.write_text(text_rewrite(text=text, changes=changes), encoding="utf-8")
    for node, value in sorted(changes, key=lambda change: change[0].lineno): print(f"line {node.lineno}: \"{node.value}\" -> \"{value}\"")
    print(f"{CONFIG_EXTEND}: {len(changes)} changed; next: venv/bin/python -m script.check")

# main
if __name__ == "__main__":
    main()
