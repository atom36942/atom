"""static/api.html (the API console at /) is edited by tooling and has no browser test run, so check the wiring a typo would break."""
import json
import re
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

PAGE = (Path(__file__).resolve().parents[1] / "static" / "api.html").read_text()
SCRIPT = "\n".join(re.findall(r"<script>(.*?)</script>", PAGE, re.S))
MARKUP = re.sub(r"<script>.*?</script>", "", PAGE, flags=re.S)
DEFINED = set(re.findall(r'\bid="([\w-]+)"', PAGE)) | set(re.findall(r'\.id = "([\w-]+)"', SCRIPT))
BUTTONS = re.findall(r"<button\b[^>]*>.*?</button>", MARKUP, re.S)


def run_script(names, code):
    """Run code in node with the page's top-level const definitions named (each up to the next top-level statement) and a plain esc and location."""
    parts = [re.search(rf"^const {name} = .*?(?=^(?:const |let |function |async |/\*|//))", SCRIPT, re.M | re.S).group(0) for name in names]
    prelude = 'const esc = v => String(v ?? "").replace(/[&<>"\']/g, c => ({"&": "&amp;", "<": "&lt;", ">": "&gt;", \'"\': "&quot;", "\'": "&#39;"})[c]); const location = { origin: "http://localhost" };'
    result = subprocess.run(["node", "-e", "\n".join([prelude, *parts, code])], capture_output=True, text=True, check=False)
    if result.returncode: raise AssertionError(result.stderr)
    return json.loads(result.stdout)


class ApiPageTests(unittest.TestCase):
    def test_every_element_the_script_looks_up_exists(self):
        self.assertEqual(sorted(set(re.findall(r'UI\("([\w-]+)"\)', SCRIPT)) - DEFINED), [])

    def test_element_ids_are_unique(self):
        ids = re.findall(r'\bid="([\w-]+)"', MARKUP)
        self.assertEqual(sorted({i for i in ids if ids.count(i) > 1}), [])

    def test_every_icon_named_in_markup_exists(self):
        icons = set(re.findall(r"^  (\w+): s => SVG", SCRIPT, re.M))
        self.assertEqual(sorted(set(re.findall(r'data-icon="(\w+)"', MARKUP)) - icons), [])

    def test_every_icon_only_button_has_a_tooltip(self):
        # buttons with a visible word explain themselves; an icon or a single symbol (×, +) needs data-tip for the hover label
        missing = [re.search(r'id="([\w-]+)"', b).group(1) for b in BUTTONS if len(re.sub(r"<[^>]+>|\s", "", b)) <= 1 and "data-tip=" not in b]
        self.assertEqual(missing, [])

    def test_no_inline_handlers_or_styles_in_markup(self):
        self.assertNotRegex(MARKUP, r"\son[a-z]+=")
        self.assertNotRegex(MARKUP, r'\sstyle="')

    def test_main_controls_are_present(self):
        for element in ("catalogSearch", "catalogTable", "apiRunnerModal", "apiForm", "runBtn", "responseBox", "wsRunnerModal", "apiDetailModal", "infoModal", "pasteCurlModal", "paramInfoModal", "loginOpenBtn"):
            with self.subTest(element=element): self.assertIn(element, DEFINED)

    @unittest.skipUnless(shutil.which("node"), "node is not installed (CI runners have it)")
    def test_highlight_wraps_tokens_and_keeps_every_value(self):
        text = json.dumps({"at": "2026-01-01T10:30:00", "s": "x: 5 <b>", "neg": -3, "f": 1.5e3, "ok": True, "none": None}, indent=2)
        html = run_script(["JSON_TOKEN", "highlight"], f"console.log(JSON.stringify(highlight({json.dumps(text)})))")
        self.assertEqual(re.sub(r"<[^>]+>", "", html).replace("&quot;", '"').replace("&lt;", "<").replace("&gt;", ">"), text)
        for token in ('<span class="jk">&quot;at&quot;</span>:', '<span class="js">&quot;2026-01-01T10:30:00&quot;</span>', '<span class="jn">-3</span>', '<span class="jn">1500.0</span>', '<span class="jb">true</span>', '<span class="jl">null</span>', "&lt;b&gt;"):
            with self.subTest(token=token): self.assertIn(token, html)

    @unittest.skipUnless(shutil.which("node"), "node is not installed (CI runners have it)")
    def test_curl_quoting_round_trips_and_paste_keeps_other_bodies(self):
        values = ["it's \"quoted\"", "line one\nline two", "$HOME `x` \\ back", ""]
        names = ["shellQuote", "CURL_DATA_FLAGS", "CURL_FLAGS_WITH_ARG", "ANSI_ESCAPES", "tokenizeShell", "parseCurlCommand"]
        pastes = {"form": "curl -X POST 'http://localhost/x' -d 'a=1&b=2'", "list": "curl -X POST http://localhost/x -d '[1,2]'", "object": """curl http://localhost/x -d '{"k": 5}'""",
                  "ansi": r"curl http://localhost/x --data $'a\nb\'c'", "method": "curl -X '<img src=x onerror=alert(1)>' http://localhost/x",
                  "lines": "curl -X POST \\\n  'http://localhost/x' \\\n  -d 'line one\nline two'", "formString": "curl -X POST http://localhost/x --form-string 'note=@not a file' -F 'file=@a.csv'"}
        code = f"""const values = {json.dumps(values)}, pastes = {json.dumps(pastes)};
const paste = s => {{ try {{ return parseCurlCommand(s) }} catch (e) {{ return {{ error: e.message }} }} }};
const out = Object.fromEntries(Object.entries(pastes).map(([k, s]) => [k, paste(s)]));
out.roundTrip = values.map(v => tokenizeShell("curl " + shellQuote(v)).slice(1));
console.log(JSON.stringify(out));"""
        out = run_script(names, code)
        self.assertEqual(out["roundTrip"], [[v] for v in values])
        self.assertEqual((out["form"]["method"], out["form"]["raw"], out["form"]["jsonRows"]), ("POST", "a=1&b=2", []))
        self.assertEqual(out["list"]["raw"], "[1,2]")
        self.assertEqual((out["object"]["raw"], out["object"]["jsonRows"]), (None, [{"k": "k", "v": "5", "t": "int"}]))
        self.assertEqual(out["ansi"]["raw"], "a\nb'c")
        self.assertEqual((out["lines"]["method"], out["lines"]["path"], out["lines"]["raw"]), ("POST", "/x", "line one\nline two"))
        self.assertIn("Invalid method", out["method"]["error"])
        self.assertEqual(out["formString"]["formData"], [{"k": "note", "v": "@not a file"}, {"k": "file", "v": "@a.csv"}], "Copy cURL's --form-string text fields paste back")

    @unittest.skipUnless(shutil.which("node"), "node is not installed (CI runners have it)")
    def test_a_typed_or_added_authorization_row_is_sent_as_it_is_and_a_spec_row_gets_the_token(self):
        code = """console.log(JSON.stringify([isTyped({ v: "x" }), isTyped({ v: "Bearer t", filled: "Bearer t" }), isTyped({ v: "abc", filled: "Bearer t" }), isTyped({ v: "abc", filled: null }), authHeader("abc"), authHeader("Basic abc")]));"""
        self.assertEqual(run_script(["authHeader", "isTyped"], code), [False, False, True, True, "Bearer abc", "Basic abc"])

    @unittest.skipUnless(shutil.which("node"), "node is not installed (CI runners have it)")
    def test_script_parses(self):
        with tempfile.NamedTemporaryFile("w", suffix=".js", delete=False) as script: script.write(SCRIPT)
        result = subprocess.run(["node", "--check", script.name], capture_output=True, text=True, check=False)
        Path(script.name).unlink()
        self.assertEqual(result.returncode, 0, result.stderr)
