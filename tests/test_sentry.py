"""func_app_sentry_init with a DSN: the installed sentry-sdk accepts every option Atom passes (tests run without a DSN otherwise)."""
import os
import unittest
from unittest.mock import patch

import sentry_sdk

from function.app import func_app_sentry_init


class SentryInitTests(unittest.TestCase):
    def test_init_with_dsn_starts_a_client_without_user_info(self):
        with patch.dict(os.environ, {"SENTRY_AGENT_HINTS": "0"}):
            try:
                func_app_sentry_init(config_sentry_dsn="https://key@o0.ingest.sentry.io/0", config_sentry_traces_sample_rate=0.05)
                client = sentry_sdk.get_client()
                self.assertTrue(client.is_active())
                self.assertFalse(client.options["data_collection"]["user_info"])
            finally:
                sentry_sdk.get_client().close(timeout=0)
                sentry_sdk.init()

    def test_no_dsn_is_off(self):
        self.assertIsNone(func_app_sentry_init(config_sentry_dsn=None))


if __name__ == "__main__":
    unittest.main()
