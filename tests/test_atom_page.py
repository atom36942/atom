"""static/atom.html (/page/atom): the public page about Atom, for anyone, with no login."""
import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PAGE = (ROOT / "static" / "atom.html").read_text()
THEME = re.compile(r"<!-- ==== atom page: theme ==== -->.*?<!-- ==== end atom page: theme ==== -->", re.S)


class AtomPageTests(unittest.TestCase):
    def test_theme_block_is_atom_s_own(self):
        self.assertEqual(THEME.search(PAGE).group(0), THEME.search((ROOT / "static" / "home.html").read_text()).group(0))
        self.assertIn('data-storage-key="atom"', PAGE)

    def test_needs_no_login_and_no_outside_server(self):
        self.assertNotIn("Authorization", PAGE)
        self.assertNotIn("localStorage.setItem", PAGE.split("<!-- ==== end atom page: theme ==== -->")[1])
        self.assertIsNone(re.search(r"<(script|link)[^>]+(src|href)=\"https?://", PAGE), "no script or style from another site")

    def test_calls_no_route(self):
        self.assertNotIn("fetch(", PAGE, "a display page: it shows the same to everyone, whatever the server")

    def test_links_to_the_public_repository(self):
        self.assertIn('href="https://github.com/atom36942/atom"', PAGE)

    def test_animation_glides_home_and_idles_when_still(self):
        frame = PAGE[PAGE.index("function frame(now)"):PAGE.index("let from = 0, to = 0, mix = 1;")]
        self.assertIn("if (still) { from = to = g; mix = 1 }", frame, "only reduced motion jumps: going back to the atom glides like any other change")
        self.assertNotRegex(frame, r"\bp = g\b")
        self.assertRegex(frame, r"pending = !still \|\| mix < 1 \|\| settle-- > 0;.*\n\s*if \(pending\) requestAnimationFrame\(frame\);", "the next frame only while something moves")
        self.assertNotIn("getComputedStyle(document.body).fontFamily}", frame, "the font is read once, not every frame")
