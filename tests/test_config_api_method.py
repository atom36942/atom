"""script.config_api_method rewrites a project's plain config_api keys "/path" to "METHOD /path" from its routes, in config_extend.py's text only, and refuses what it cannot decide."""
import contextlib
import io
import os
import tempfile
import unittest
from pathlib import Path

from script import config_api_method

ROUTER = '''from fastapi import APIRouter
router = APIRouter()

@router.get("/shop/order-read")
async def func_api_shop_order_read(): return 1

@router.delete("/shop/order-delete")
async def func_api_shop_order_delete(): return 1

@router.get("/hook/whatsapp")
async def func_api_hook_whatsapp_verify(): return 1

@router.post("/hook/whatsapp")
async def func_api_hook_whatsapp_receive(): return 1

@router.websocket("/shop/socket")
async def func_api_shop_socket(websocket): return None
'''

CONFIG = '''# base
from config import config_api as base_config_api

# atom
config_api = {**base_config_api,
"/shop/order-read": {"id": 200, "auth": ["jwt"]},    # the list
'/shop/order-delete': {"id": 201, "auth": ["jwt"], "rate_limit": {"mode": "inmemory", "limit": 5, "window_sec": 60}},
"/shop/socket": {"id": 202},
"GET /hook/whatsapp": {"id": 203, "auth": []}, "POST /hook/whatsapp": {"id": 204, "auth": []},
}

# extend
config_shop_api_key_scopes = ["/shop/order-read", "GET /hook/whatsapp"]
'''


class ConfigApiMethodTests(unittest.TestCase):
    def run_in(self, config_text):
        """(exit message or None, printed text, config_extend.py after) of the script run in a temporary project with ROUTER."""
        with tempfile.TemporaryDirectory() as root:
            Path(root, "router_extend").mkdir()
            Path(root, "router_extend", "shop.py").write_text(ROUTER)
            Path(root, "config_extend.py").write_text(config_text)
            previous, output, error = os.getcwd(), io.StringIO(), None
            os.chdir(root)
            try:
                with contextlib.redirect_stdout(output): config_api_method.main()
            except SystemExit as exit: error = str(exit.code)
            finally: os.chdir(previous)
            return error, output.getvalue(), Path(root, "config_extend.py").read_text()

    def test_plain_keys_and_scopes_get_their_method_and_the_rest_stays(self):
        error, output, text = self.run_in(CONFIG)
        self.assertIsNone(error)
        self.assertEqual(text, CONFIG.replace('"/shop/order-read": {', '"GET /shop/order-read": {').replace("'/shop/order-delete'", "'DELETE /shop/order-delete'").replace('"/shop/socket"', '"WS /shop/socket"').replace('["/shop/order-read",', '["GET /shop/order-read",'))
        self.assertIn('line 6: "/shop/order-read" -> "GET /shop/order-read"', output)
        self.assertIn("4 changed", output)
        self.assertEqual(self.run_in(text)[:2], (None, "config_extend.py: every config_api key is already \"METHOD /path\"; nothing to change\n"))    # a second run changes nothing

    def test_a_path_with_several_methods_or_no_route_is_refused_and_nothing_is_written(self):
        config_text = CONFIG.replace('"GET /hook/whatsapp": {"id": 203, "auth": []}, "POST /hook/whatsapp": {"id": 204, "auth": []},', '"/hook/whatsapp": {"id": 203, "auth": []}, "/shop/gone": {"id": 205, "auth": []},')
        error, _, text = self.run_in(config_text)
        self.assertEqual(text, config_text)
        self.assertIn('key "/hook/whatsapp": the path answers GET, POST; write one entry per method by hand: "GET /hook/whatsapp", "POST /hook/whatsapp"', error)
        self.assertIn('key "/shop/gone": no route has this path', error)

    def test_a_key_already_converted_beside_its_plain_twin_is_refused(self):
        error, _, _ = self.run_in(CONFIG.replace('"/shop/socket": {"id": 202},', '"/shop/socket": {"id": 202}, "WS /shop/socket": {"id": 206},'))
        self.assertIn('"WS /shop/socket" is already in config_api', error)
