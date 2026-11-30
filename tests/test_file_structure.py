"""Atom's Python files (routers, functions, scripts and sync.py) keep the section headers docs/backend.md describes, so every file reads the same way."""
import ast
import io
import os
import re
import sys
import tokenize
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPT_SECTIONS = ["import", "config", "setting", "logic", "main"]
MAIN_LINES_MAX = 30
SCRIPT_PATHS = [*sorted((ROOT / "script").glob("*.py")), ROOT / "sync.py"]


def tokens(path):
    return list(tokenize.generate_tokens(io.StringIO(path.read_text()).readline))


def headers(path):
    """{line number: name} of section headers ('# import' comments; text inside strings doesn't count)."""
    return {token.start[0]: match.group(1) for token in tokens(path) if token.type == tokenize.COMMENT and token.start[1] == 0 and (match := re.fullmatch(r"# ([a-z_]+)", token.string))}


def sections(path):
    """The file's section headers, in order."""
    return list(headers(path).values())


def section_lines(path, name):
    """(first, last) line numbers of a section's body."""
    found = headers(path)
    start = next(line for line, header in found.items() if header == name)
    following = [line for line in found if line > start]
    return start + 1, following[0] - 1 if following else len(path.read_text().splitlines())


def section_body(path, name):
    first, last = section_lines(path, name)
    return "\n".join(path.read_text().splitlines()[first - 1:last]) + "\n"


def python_files():
    """Every .py file of the project, without walking into venv, tmp, caches or hidden folders."""
    found = []
    for folder, directories, files in os.walk(ROOT):
        directories[:] = sorted(name for name in directories if not name.startswith(".") and name not in ("venv", "__pycache__", "tmp"))
        found += [Path(folder, name) for name in files if name.endswith(".py")]
    return sorted(found)


class FileStructureTests(unittest.TestCase):
    def test_every_import_names_one_thing(self):
        for path in python_files():
            lines = [node.lineno for node in ast.walk(ast.parse(path.read_text())) if isinstance(node, (ast.Import, ast.ImportFrom)) and len(node.names) > 1]
            with self.subTest(path=str(path.relative_to(ROOT))):
                self.assertEqual(lines, [], "one import per line: from x import a, then from x import b")

    def test_routers_and_functions_have_their_headers(self):
        for folder, expected in (("router", ["import", "router", "api"]), ("function", ["import", "function"])):
            for path in sorted((ROOT / folder).glob("*.py")):
                if path.name == "__init__.py": continue
                with self.subTest(file=f"{folder}/{path.name}"): self.assertEqual(sections(path), expected)

    def test_function_names_start_with_their_file(self):
        # function/<f>.py and function/<f>_<part>.py define only func_<f>_* (func_<f> for a module's one entry point), so a name says which file holds it
        for path in sorted((ROOT / "function").glob("*.py")):
            prefix = "func_" + path.stem.split("_")[0]
            names = [node.name for node in ast.parse(path.read_text()).body if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name.startswith("func_")]
            with self.subTest(file=path.name): self.assertEqual([name for name in names if name != prefix and not name.startswith(prefix + "_")], [])

    def test_delete_routes_read_only_query_params(self):
        # a DELETE body has no defined meaning (RFC 9110): Atom's DELETE routes take query params only; a delete needing a body is POST
        for path in sorted((ROOT / "router").glob("*.py")):
            for node in ast.parse(path.read_text()).body:
                if isinstance(node, ast.AsyncFunctionDef) and any(isinstance(d, ast.Call) and getattr(d.func, "attr", None) == "delete" for d in node.decorator_list):
                    modes = [ast.unparse(keyword.value) for call in ast.walk(node) if isinstance(call, ast.Call) for keyword in call.keywords if keyword.arg == "mode" and ast.unparse(call.func).endswith("func_request_param_read")]
                    with self.subTest(route=node.name): self.assertEqual([mode for mode in modes if mode != "'query'"], [])

    def test_route_handlers_are_named_after_their_path(self):
        # func_api_<group>_<path words>: /my/object-delete -> func_api_my_object_delete; the index group's paths (/, /info, /page/{name}) -> func_api_index[_<words>]
        checked = 0
        for path in sorted((ROOT / "router").glob("*.py")):
            for node in ast.walk(ast.parse(path.read_text())):
                if not isinstance(node, ast.AsyncFunctionDef): continue
                for decorator in node.decorator_list:
                    if not (isinstance(decorator, ast.Call) and getattr(decorator.func, "attr", None) in ("get", "post", "put", "delete", "patch", "websocket")): continue
                    route = decorator.args[0].value
                    words = re.sub(r"[/.-]+", "_", re.sub(r"\{\w+\}", "", route).strip("/")).strip("_")
                    expected = "func_api_" + words if route.split("/")[1] in ("auth", "my", "public", "private", "admin") else "func_api_index" + (f"_{words}" if words else "")
                    with self.subTest(route=route): self.assertEqual(node.name, expected)
                    checked += 1
        self.assertGreater(checked, 90)

    def test_ci_never_drops_a_main_run_or_a_release(self):
        """GitHub keeps one pending run per concurrency group and cancels the rest, whatever cancel-in-progress says: each main push needs its own group, and the release workflow none."""
        tests_yml, release_yml = ((ROOT / ".github" / "workflows" / name).read_text() for name in ("tests.yml", "release.yml"))
        self.assertIn("group: tests-${{ github.event_name == 'pull_request' && github.ref || github.sha }}", tests_yml)
        self.assertNotIn("concurrency:", release_yml)
        self.assertIn('if git rev-parse -q --verify "refs/tags/$tag"', release_yml, "a release run for a tag that exists stops")

    def test_scripts_have_every_section_in_order(self):
        for path in SCRIPT_PATHS:
            with self.subTest(script=path.name):
                lines = path.read_text().splitlines()
                header = [line for line in lines if line.strip()]
                self.assertRegex(header[0], r"^# type: (job|continuous)$", "first line: # type: job (runs once and exits) or # type: continuous (runs until stopped)")
                self.assertRegex(header[1], r"^# command: \S", "# command lines after # type")
                self.assertRegex(next(line for line in header[1:] if not line.startswith("# command")), r"^# info: \S", "# info: <one line> after the # command lines")
                self.assertEqual(sections(path), SCRIPT_SECTIONS)

    def test_script_headers_follow_a_blank_line(self):
        for path in SCRIPT_PATHS:
            lines = path.read_text().splitlines()
            after = [line for number, line in enumerate(lines[1:], 1) if (line.startswith("# info:") or re.fullmatch(r"# ([a-z_]+)", line) or line.startswith("# command:") and not lines[number - 1].startswith("# command:")) and lines[number - 1] != ""]
            with self.subTest(script=path.name):
                self.assertEqual(after, [], "one blank line before the # command lines, # info and every section header")

    def test_script_settings_are_upper_case_constants(self):
        for path in SCRIPT_PATHS:
            names = [target.id for node in ast.parse(section_body(path, "setting")).body if isinstance(node, ast.Assign) for target in node.targets if isinstance(target, ast.Name)]
            with self.subTest(script=path.name): self.assertEqual([name for name in names if not name.isupper()], [])

    def test_script_config_and_settings_are_compact(self):
        for path in SCRIPT_PATHS:
            for name in ("config", "setting"):
                first, last = section_lines(path, name)
                blank = [token.start[0] for token in tokens(path) if token.type == tokenize.NL and not token.line.strip() and first <= token.start[0] < last]    # blank lines inside strings make no NL token
                with self.subTest(script=path.name, section=name): self.assertEqual(blank, [])

    def test_script_config_reads_only_settings(self):
        def is_env_read(node):    # .env through load_dotenv and os.getenv, or every setting as the app reads it through func_config_read() (config = func_config_read(), then config["config_x"])
            return any((isinstance(call, ast.Call) and ast.unparse(call.func) in ("os.getenv", "os.environ.get", "load_dotenv", "func_config_read")) or (isinstance(call, ast.Name) and call.id == "config") for call in ast.walk(node))
        for path in SCRIPT_PATHS:
            body = ast.parse(section_body(path, "config")).body
            other = [ast.unparse(node)[:60] for node in body if not (isinstance(node, (ast.Assign, ast.Expr)) and is_env_read(node))]
            with self.subTest(script=path.name): self.assertEqual(other, [], "# config holds only reads of settings: func_config_read() and the values taken from it (os.getenv only for a variable that is not a setting)")
            raw = [ast.unparse(node)[:60] for node in body for call in ast.walk(node) if isinstance(call, ast.Call) and (ast.unparse(call.func) == "load_dotenv" or (ast.unparse(call.func) in ("os.getenv", "os.environ.get") and call.args and isinstance(call.args[0], ast.Constant) and str(call.args[0].value).startswith("config_")))]
            with self.subTest(script=path.name, read="settings"): self.assertEqual(raw, [], "every script reads settings one way, typed as the app reads them: func_config_read()")

    def test_script_main_only_starts_main(self):
        for path in SCRIPT_PATHS:
            body = ast.parse(section_body(path, "main")).body
            with self.subTest(script=path.name):
                self.assertEqual(len(body), 1)
                self.assertIn("__name__", ast.unparse(body[0].test))
                self.assertIn("main()", ast.unparse(body[0]))
                self.assertTrue(any(isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name == "main" for node in ast.parse(path.read_text()).body), "a main() function in # logic")

    def test_scripts_import_only_packages_config_and_function(self):
        local = {path.stem for path in ROOT.iterdir() if path.suffix == ".py" or (path.is_dir() and not path.name.startswith("."))}
        for path in SCRIPT_PATHS:
            tree = ast.parse(path.read_text())
            modules = {alias.name.split(".")[0] for node in ast.walk(tree) if isinstance(node, ast.Import) for alias in node.names} | {node.module.split(".")[0] for node in ast.walk(tree) if isinstance(node, ast.ImportFrom) and node.module}
            allowed = set() if path.name == "sync.py" else {"config", "function"}    # sync.py runs on the system Python before venv/ exists: stdlib only
            folders = [node.value for node in ast.walk(tree) if isinstance(node, ast.Constant) and isinstance(node.value, str) and re.match(r"(files|static|router|function|script|docs)(_extend)?/", node.value)]
            with self.subTest(script=path.name):
                self.assertEqual(sorted({module for module in modules if module in local or module.endswith("_extend")} - allowed), [], "Atom scripts import only packages, config and function")
                if path.name == "sync.py": self.assertEqual(sorted(modules - set(sys.stdlib_module_names)), [], "sync.py imports only the standard library")
                else: self.assertEqual(folders, [], "scripts write only to tmp/")

    def test_script_logic_is_small_helpers_then_main(self):
        for path in SCRIPT_PATHS:
            text = path.read_text()
            functions = [node for node in ast.parse(text).body if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))]
            callbacks = set(re.findall(r"_callback=(\w+)", text))    # func_consumer_broker_run calls these positionally
            with self.subTest(script=path.name):
                self.assertEqual(functions[-1].name, "main", "main() is the last function")
                main = functions[-1]
                self.assertLessEqual(main.end_lineno - main.lineno + 1, MAIN_LINES_MAX, "main() reads like steps; move work into helpers")
                self.assertEqual([node.name for node in ast.walk(main) if node is not main and isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))], [], "no functions defined inside main()")
                self.assertEqual([node.name for node in functions if node.args.args and node.name not in callbacks], [], "helpers take keyword-only arguments")
