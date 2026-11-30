"""Route keys ip_allow and token_verify: callers that can't sign (some device and IoT clouds) are checked by IP and a shared token."""
import unittest
from types import SimpleNamespace
from fastapi import FastAPI
import config
from function import func_config_api_check
from function import func_config_database_check
from function import func_middleware_ip_allow_check
from function import func_middleware_token_verify_check


class IpAllowTests(unittest.TestCase):
    def test_listed_addresses_and_ranges_pass(self):
        for client_ip in ("203.0.113.9", "198.51.100.7", "2001:db8::5"):
            with self.subTest(client_ip=client_ip): func_middleware_ip_allow_check(client_ip=client_ip, ip_allow=["203.0.113.0/24", "198.51.100.7", "2001:db8::/32"])

    def test_other_missing_or_invalid_addresses_get_403(self):
        for client_ip in ("203.0.114.1", None, "", "testclient"):
            with self.subTest(client_ip=client_ip), self.assertRaisesRegex(Exception, "caller ip not allowed") as raised:
                func_middleware_ip_allow_check(client_ip=client_ip, ip_allow=["203.0.113.0/24"])
            self.assertEqual(raised.exception.status_code, 403)


class TokenVerifyTests(unittest.TestCase):
    def request(self, headers=None, query=None):
        return SimpleNamespace(headers=headers or {}, query_params=query or {})

    def test_header_token(self):
        verify = {"secret": "config_webhook_token_devices"}
        func_middleware_token_verify_check(request=self.request(headers={"x-webhook-token": "s3cret"}), token_verify=verify, secret="s3cret")
        for headers in ({}, {"x-webhook-token": "wrong"}, {"x-other": "s3cret"}):
            with self.subTest(headers=headers), self.assertRaisesRegex(Exception, "invalid token") as raised:
                func_middleware_token_verify_check(request=self.request(headers=headers), token_verify=verify, secret="s3cret")
            self.assertEqual(raised.exception.status_code, 403)

    def test_query_token_with_its_own_name(self):
        verify = {"secret": "config_webhook_token_devices", "in": "query", "name": "push_token"}
        func_middleware_token_verify_check(request=self.request(query={"push_token": "s3cret"}), token_verify=verify, secret="s3cret")
        with self.assertRaisesRegex(Exception, "invalid token"):
            func_middleware_token_verify_check(request=self.request(query={"token": "s3cret"}), token_verify=verify, secret="s3cret")

    def test_unset_secret_is_a_server_error_not_an_open_route(self):
        with self.assertRaisesRegex(Exception, "token secret not set: config_webhook_token_devices") as raised:
            func_middleware_token_verify_check(request=self.request(headers={"x-webhook-token": ""}), token_verify={"secret": "config_webhook_token_devices"}, secret=None)
        self.assertEqual(raised.exception.status_code, 500)


class CallerConfigCheckTests(unittest.TestCase):
    def app(self, cfg):
        app = FastAPI(openapi_url=None, docs_url=None, redoc_url=None)
        app.post("/device/push")(lambda: None)
        app.state.config_api = {"POST /device/push": {"id": 200, "auth": [], **cfg}}
        app.state.config_uvicorn_workers = 1
        app.state.config_webhook_verify_scheme = config.config_webhook_verify_scheme
        return app

    def test_valid_entries_pass(self):
        for cfg in ({"ip_allow": ["203.0.113.0/24", "2001:db8::1"]}, {"token_verify": {"secret": "config_webhook_token_devices"}},
                    {"token_verify": {"secret": "config_webhook_token_devices", "in": "query", "name": "token"}}, {"ip_allow": ["10.0.0.1"], "token_verify": {"secret": "config_x", "in": "header", "name": "x-push-token"}}):
            with self.subTest(cfg=cfg): func_config_api_check(app=self.app(cfg))

    def test_invalid_entries_stop_startup(self):
        for cfg, message in (({"ip_allow": []}, "invalid ip_allow"), ({"ip_allow": "10.0.0.1"}, "invalid ip_allow"), ({"ip_allow": ["10.0.0.300"]}, "invalid ip_allow entry"),
                             ({"token_verify": {"in": "header"}}, "invalid token_verify"), ({"token_verify": {"secret": "s3cret"}}, "secret must name a config_ setting"),
                             ({"token_verify": {"secret": "config_x", "in": "body"}}, "in must be header or query"), ({"token_verify": {"secret": "config_x", "name": "bad name"}}, "invalid name"),
                             ({"token_verify": {"secret": "config_x", "in": "query", "name": "key"}}, "must contain 'token'"), ({"token_verify": {"secret": "config_x", "extra": 1}}, "invalid token_verify")):
            with self.subTest(cfg=cfg), self.assertRaisesRegex(Exception, message): func_config_api_check(app=self.app(cfg))


class BufferIntervalConfigCheckTests(unittest.TestCase):
    def state(self, **settings):
        return SimpleNamespace(config_postgres_url_dict={"master": "postgresql://x", "telemetry": "postgresql://y"}, config_postgres_pool_min_size=1, config_postgres_pool_max_size=5, **settings)

    def test_an_interval_per_database(self):
        func_config_database_check(app_state=self.state(config_postgres_buffer_flush_auto_sec_telemetry=2))

    def test_an_unknown_database_or_bad_value_stops_startup(self):
        with self.assertRaisesRegex(Exception, r"config_postgres_buffer_flush_auto_sec_telemtry: no database named telemtry"):
            func_config_database_check(app_state=self.state(config_postgres_buffer_flush_auto_sec_telemtry=2))
        with self.assertRaisesRegex(Exception, "config_postgres_buffer_flush_auto_sec_telemetry must be an integer of at least 1"):
            func_config_database_check(app_state=self.state(config_postgres_buffer_flush_auto_sec_telemetry=0))


class ConfigApiKeyTests(unittest.TestCase):
    def app(self):
        app = FastAPI(openapi_url=None, docs_url=None, redoc_url=None)
        app.state.config_uvicorn_workers, app.state.config_webhook_verify_scheme = 1, config.config_webhook_verify_scheme
        app.add_api_route("/hook/whatsapp", lambda: 1, methods=["GET"])
        app.add_api_route("/hook/whatsapp", lambda: 1, methods=["POST"])
        app.add_api_route("/user", lambda: 1, methods=["GET"])
        app.websocket("/user/socket")(lambda websocket: None)
        return app

    HOOK = {"GET /hook/whatsapp": {"id": 901, "auth": []}, "POST /hook/whatsapp": {"id": 902, "auth": [], "webhook_verify": {"scheme": "meta", "secret": "config_webhook_secret_whatsapp"}}}
    BASE = {"GET /user": {"id": 900, "auth": []}, "WS /user/socket": {"id": 903}, **HOOK}

    def check(self, api):
        app = self.app()
        app.state.config_api = api
        func_config_api_check(app=app)

    def test_one_entry_per_method_starts(self):
        self.check(self.BASE)

    def test_a_plain_path_key_names_its_new_keys(self):
        with self.assertRaisesRegex(Exception, '^"/user" must be "GET /user" since Atom 35.0.0 \\(config_api keys are "METHOD /path"\\); run venv/bin/python -m script.config_api_method$'): self.check({"/user": {"id": 900, "auth": []}, "WS /user/socket": {"id": 903}, **self.HOOK})
        with self.assertRaisesRegex(Exception, '^"/hook/whatsapp" must be "GET /hook/whatsapp" and "POST /hook/whatsapp", "/user/socket" must be "WS /user/socket" since'): self.check({"GET /user": {"id": 900, "auth": []}, "/hook/whatsapp": {"id": 901, "auth": []}, "/user/socket": {"id": 903}})

    def test_an_unknown_method_or_a_method_with_no_route_stops_startup(self):
        with self.assertRaisesRegex(Exception, "invalid config_api key: 'FETCH /user', expected \"METHOD /path\" with METHOD one of GET, POST, PUT, PATCH, DELETE, WS"): self.check({**self.BASE, "FETCH /user": {"id": 904, "auth": []}})
        with self.assertRaisesRegex(Exception, "invalid config_api key: 'HEAD /user'"): self.check({**self.BASE, "HEAD /user": {"id": 904, "auth": []}})    # HEAD gets the GET entry
        with self.assertRaisesRegex(Exception, "unused configuration in config_api: DELETE /user \\(route not found; /user answers GET\\)"): self.check({**self.BASE, "DELETE /user": {"id": 904, "auth": []}})
        with self.assertRaisesRegex(Exception, "unused configuration in config_api: GET /user/socket"): self.check({**self.BASE, "GET /user/socket": {"id": 904, "auth": []}})

    def test_every_method_of_a_route_needs_its_entry(self):
        with self.assertRaisesRegex(Exception, "Route 'POST /hook/whatsapp' is missing from config_api"): self.check({key: cfg for key, cfg in self.BASE.items() if key != "POST /hook/whatsapp"})
        with self.assertRaisesRegex(Exception, "duplicate api id: 901"): self.check({**self.BASE, "POST /hook/whatsapp": {"id": 901, "auth": []}})    # each method its own id
        with self.assertRaisesRegex(Exception, "websocket routes accept only id and is_active"): self.check({**self.BASE, "WS /user/socket": {"id": 903, "auth": []}})
