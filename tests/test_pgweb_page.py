"""static/pgweb.html is edited by hand-free tooling and has no browser test run, so check the wiring a typo would break."""
import re
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

PAGE = (Path(__file__).resolve().parents[1] / "static" / "pgweb.html").read_text()
SCRIPT = "\n".join(re.findall(r"<script>(.*?)</script>", PAGE, re.S))
DEFINED = set(re.findall(r'\bid="([\w-]+)"', PAGE)) | set(re.findall(r"\.id\s*=\s*'([\w-]+)'", PAGE)) | set(re.findall(r'id=\\"([\w-]+)\\"', PAGE))


class PgwebPageTests(unittest.TestCase):
    def test_every_element_the_script_looks_up_exists(self):
        used = set(re.findall(r"\$\('([\w-]+)'\)", SCRIPT))
        self.assertEqual(sorted(used - DEFINED), [])

    def test_element_ids_are_unique(self):
        # the fixed markup only: dialogs reuse ids like dyes in innerHTML, one dialog at a time
        ids = re.findall(r'\bid="([\w-]+)"', re.sub(r"<script>.*?</script>", "", PAGE, flags=re.S))
        self.assertEqual(sorted({i for i in ids if ids.count(i) > 1}), [])

    def test_main_controls_are_present(self):
        for element in ("home-dsn", "tree", "sidetabs", "sidefoot", "gridcard", "filterbtn", "fclearbtn", "fdlg", "fconds", "fjoin", "vp", "rows", "rowpanel", "rp-body", "sql", "run", "resetsql", "pagesize", "pagenav", "fslow", "connbtn", "dlg", "moremenu"):
            with self.subTest(element=element): self.assertIn(element, DEFINED)

    @unittest.skipUnless(shutil.which("node"), "node is not installed (CI runners have it)")
    def test_script_parses(self):
        with tempfile.NamedTemporaryFile("w", suffix=".js", delete=False) as script: script.write(SCRIPT)
        result = subprocess.run(["node", "--check", script.name], capture_output=True, text=True, check=False)
        Path(script.name).unlink()
        self.assertEqual(result.returncode, 0, result.stderr)

    @unittest.skipUnless(shutil.which("node"), "node is not installed (CI runners have it)")
    def test_one_confirm_dialog_and_the_server_decides_unbounded_writes(self):
        # Execute, Explain, Analyze and Download ask through confirmBox, and only after the server answers unbounded_write (no client copy of its rule)
        self.assertNotIn("explainQuery", SCRIPT)
        self.assertEqual(SCRIPT.count("err.message.includes('unbounded_write')"), 2)
        self.assertNotIn("normalized.startsWith('truncate')", SCRIPT)
        for old in ("modeyes", "histyes", "streamyes", "analyzeyes", "id=\"yes\""): self.assertNotIn(old, SCRIPT)
        self.assertNotIn("too large for the browser", SCRIPT, "a key beyond 2**53 comes as text and round-trips exactly")
        self.assertNotRegex(PAGE, r"id=\"st-|\$\('st-", "the never shown status bar is gone")

    def test_download_writes_straight_to_the_file_where_the_browser_allows(self):
        stream = SCRIPT[SCRIPT.index("async function streamQuery("):SCRIPT.index("$('stream').onclick")]
        self.assertIn("showSaveFilePicker({suggestedName:filename})", stream)
        self.assertIn("await stream.pipeTo(file)", stream)
        self.assertIn("saveFile(chunks,", stream, "the fallback keeps the rows in memory and saves them at the end")
        self.assertLess(stream.index("if(!response.ok)"), stream.index("showSaveFilePicker("), "the file is picked only once the server answered: a refused or unconfirmed query leaves no empty file and asks once")

    def test_a_connection_saved_without_remember_password_keeps_no_password(self):
        self.assertRegex(PAGE, r'<input type="checkbox" id="home-remember" checked>')    # ticked by default
        functions = "\n".join(re.search(rf"^function {name}\(.*?^}}$", SCRIPT, re.S | re.M).group(0) for name in ("cleanDsn", "copyUrl", "maskDsn", "withPassword"))
        harness = functions + "\n" + re.search(r"^const dsnKey = .*$", SCRIPT, re.M).group(0) + """
const dsn = 'postgresql://app:s3cret@db.example:5433/sales?sslmode=require';
console.log(JSON.stringify([copyUrl(dsn), dsnKey(dsn) === dsnKey(copyUrl(dsn)), withPassword(copyUrl(dsn), 'p@ss')]));"""
        result = subprocess.run(["node", "-e", harness], capture_output=True, text=True, check=False)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout.strip(), '["postgresql://app@db.example:5433/sales?sslmode=require",true,"postgresql://app:p%40ss@db.example:5433/sales?sslmode=require"]')

    def test_api_actions_the_page_calls_exist_on_the_server(self):
        server = (Path(__file__).resolve().parents[1] / "function" / "pgweb.py").read_text()
        called = set(re.findall(r"action:\s*'([a-z_]+)'", SCRIPT))
        known = set(re.findall(r'"([a-z_]+)": func_pgweb_', server)) | set(re.findall(r'action == "([a-z_]+)"', server)) | set(re.findall(r'"action"\) == "([a-z_]+)"', server))
        self.assertEqual(sorted(called - known), [])
