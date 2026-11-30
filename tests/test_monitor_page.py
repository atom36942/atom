"""The monitor page stands alone: its own login and storage, so it works without any other page."""
import re
import unittest
from pathlib import Path

import config
from router import admin

ROOT = Path(__file__).resolve().parents[1]
PAGE = (ROOT / "static" / "monitor.html").read_text()


class MonitorPageTests(unittest.TestCase):
    def test_every_element_the_script_looks_up_exists(self):
        used = set(re.findall(r'\$\("([\w-]+)"\)', PAGE))
        self.assertEqual(sorted(used - set(re.findall(r'\bid="([\w-]+)"', PAGE))), [])

    def test_page_keeps_its_own_login_and_storage(self):
        # its own key "monitor" and role 1 login, through the page standard's account block (tests/test_page_auth.py)
        self.assertIn('const PAGE = { key: "monitor", title: "Monitor", role: 1, loginRequired: true', PAGE)
        self.assertNotIn("store.username", PAGE)

    def test_the_route_the_page_calls_exists_and_is_admin_only(self):
        self.assertIn("api(`/admin/monitor?", PAGE)
        self.assertIn(("/admin/monitor", {"GET"}), [(route.path, route.methods) for route in admin.router.routes])
        self.assertEqual((config.config_api["GET /admin/monitor"]["auth"], config.config_api["GET /admin/monitor"]["user_check_permission"]), (["jwt"], {"mode": "token"}))

    def test_every_tab_has_a_view_the_route_allows(self):
        tabs = re.findall(r'data-tab="(\w+)"', PAGE)
        allowed = re.search(r'"name": "view", "type": "str", "allowed": \[([^\]]+)\]', (ROOT / "router" / "admin.py").read_text()).group(1)
        self.assertEqual(tabs, re.findall(r'"(\w+)"', allowed))

    def test_report_text_is_escaped(self):
        # names come from the server; every interpolated name or file goes through esc()
        self.assertNotRegex(PAGE, r"\$\{(item|o|c|t)\.(name|type|file)\}")

    def test_a_newer_load_wins_over_an_older_answer(self):
        # tab switches, Refresh and Day / Week / Month each start a load; an older answer, error or finish must not touch the tab now shown
        load = PAGE[PAGE.index("const load = async"):PAGE.index("const openTab = ")]
        self.assertIn("const run = ++loadRun", load)
        self.assertIn("if (run !== loadRun) return;", load)
        self.assertIn("if (error.status === 401 || run !== loadRun) return;", load)
        self.assertIn('if (run === loadRun) $("refreshBtn").disabled = false;', load)
        self.assertNotIn("loading = ", PAGE)
