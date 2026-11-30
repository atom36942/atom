"""The docs stay honest: every relative link and #anchor resolves, and every setting, function and route they name exists in the code."""
import ast
import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DOCS = [ROOT / name for name in ("AGENTS.md", "README.md", "CONTRIBUTING.md", "SECURITY.md", "tests/README.md")] + sorted((ROOT / "docs").glob("*.md"))
LINK = re.compile(r"\[[^\]]*\]\(([^)\s]+)\)")
HEADING = re.compile(r"^#{1,6} +(.+?) *#*$", re.M)
FENCE = re.compile(r"^```.*?^```", re.M | re.S)
CODE_SPAN = re.compile(r"`([^`\n]+)`")
ROUTE = re.compile(r"^(?:(?:GET|POST|PUT|PATCH|DELETE|WS) +)?(/(?:public|private|my|admin|auth|page)/[a-z0-9\-{}]+)")
NAME_ALLOWED = {"config_extend", "config_check", "config_api_method", "func_extend", "func_extend_client", "func_extend_shutdown"}    # module names, and the hooks a project defines
# settings named per connection or per script (config_postgres_url_<name>, ...): any name after the prefix
NAME_FAMILY = ("config_postgres_url_", "config_postgres_schema_", "config_postgres_pool_min_size_", "config_postgres_pool_max_size_", "config_postgres_buffer_flush_auto_sec_", "config_mssql_url_", "config_mssql_pool_min_size_", "config_mssql_pool_max_size_", "config_clickhouse_url_", "config_redis_url_", "config_webhook_token_", "config_webhook_secret_", "config_schedule_script_")
# a project example's own names count when the same doc defines them (`config_x = `, `def func_x`)
NAME_DEFINED = re.compile(r"\b((?:config|func)_[a-z0-9_]+)\s*=[^=]|def (func_[a-z0-9_]+)")


def text_read(path):
    return path.read_text(encoding="utf-8")


def slug(heading):
    """GitHub's anchor for a heading: lower case, markup and punctuation dropped, spaces to hyphens."""
    heading = re.sub(r"\[([^\]]*)\]\([^)]*\)", r"\1", heading).replace("`", "").lower()
    return re.sub(r"[^\w\- ]", "", heading).replace(" ", "-")


def anchors(path):
    """Every #anchor a Markdown file defines (repeated headings get -1, -2, as on GitHub; <a id> tags count too)."""
    seen, found = {}, set()
    for heading in HEADING.findall(FENCE.sub("", text_read(path))):
        base = slug(heading)
        found.add(base if base not in seen else f"{base}-{seen[base]}")
        seen[base] = seen.get(base, 0) + 1
    return found | set(re.findall(r"<a (?:id|name)=\"([^\"]+)\"", text_read(path)))


def code_names():
    """Every function and module-level name defined in Atom's Python code."""
    names = set()
    for path in [*ROOT.glob("function/*.py"), *ROOT.glob("router/*.py"), *ROOT.glob("script/*.py"), ROOT / "main.py", ROOT / "sync.py", ROOT / "config.py"]:
        for node in ast.walk(ast.parse(text_read(path))):
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)): names.add(node.name)
            elif isinstance(node, ast.Assign): names |= {target.id for target in node.targets if isinstance(target, ast.Name)}
    return names


def route_paths():
    """config_api's paths plus /page/<name> for each page in static/."""
    tree = ast.parse(text_read(ROOT / "config.py"))
    api = next(node.value for node in tree.body if isinstance(node, ast.Assign) and getattr(node.targets[0], "id", "") == "config_api")
    return {key.value.partition(" ")[2] for key in api.keys} | {f"/page/{path.stem}" for path in (ROOT / "static").glob("*.html")}    # keys are "METHOD /path"


class DocsTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.texts = {path: text_read(path) for path in DOCS}
        cls.names = code_names() | NAME_ALLOWED

    def test_relative_links_and_anchors_resolve(self):
        cache = {}
        for path, text in self.texts.items():
            for target in LINK.findall(FENCE.sub("", text)):
                if re.match(r"[a-z]+:", target): continue
                file, _, anchor = target.partition("#")
                linked = (path.parent / file).resolve() if file else path
                with self.subTest(doc=path.relative_to(ROOT).as_posix(), link=target):
                    self.assertTrue(linked.exists(), "the linked file does not exist")
                    if anchor and linked.suffix == ".md":
                        if linked not in cache: cache[linked] = anchors(linked)
                        self.assertIn(anchor, cache[linked], "no heading has this anchor")

    def test_named_settings_and_functions_exist(self):
        for path, text in self.texts.items():
            known = self.names | {name for pair in NAME_DEFINED.findall(text) for name in pair if name}
            for name in sorted(set(re.findall(r"\b((?:config|func)_[a-z0-9_]+)", text)) - known):
                if name.startswith(NAME_FAMILY): continue
                with self.subTest(doc=path.relative_to(ROOT).as_posix(), name=name):
                    self.assertTrue(name.endswith("_") and any(other.startswith(name) for other in known), "not in the code (a pattern ends with _)")

    def test_named_routes_exist(self):
        paths = route_paths()
        for path, text in self.texts.items():
            for span in CODE_SPAN.findall(text):
                if not (match := ROUTE.match(span.strip())): continue
                route = match.group(1)
                with self.subTest(doc=path.relative_to(ROOT).as_posix(), route=route): self.assertTrue(any(known.startswith(route) for known in paths) if route.endswith("-") else route in paths)

