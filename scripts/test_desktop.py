import os
import subprocess
import tempfile
import unittest
from unittest import mock

import desktop
import moon_image as moon


class DesktopTests(unittest.TestCase):
    @mock.patch("sys.platform", "darwin")
    @mock.patch("desktop.subprocess.run")
    def test_mac_dialog(self, run):
        for text, expected in [("OK:private-test\n", "private-test"), ("CANCEL\n", None)]:
            run.return_value = subprocess.CompletedProcess([], 0, text, "")
            self.assertEqual(desktop.ask_key(moon.DEFAULT_BASE), expected)
            self.assertNotIn("private-test", repr(run.call_args))
            self.assertIn("with hidden answer", run.call_args.args[0][2])

    def test_system_store_bound_to_endpoint(self):
        for platform in ("darwin", "linux"):
            with self.subTest(platform=platform), tempfile.TemporaryDirectory() as folder, \
                    mock.patch.dict(os.environ, MOON_IMAGE_HOME=folder, MOON_IMAGE_API_KEY="", MOON_IMAGE_BASE_URL=""), \
                    mock.patch("sys.platform", platform), mock.patch("desktop.system_key") as store:
                moon.save_config(moon.DEFAULT_BASE, "test-secret")
                account = store.call_args.args[0]
                self.assertNotIn("test-secret", str(moon.load_config()))
                store.return_value = "test-secret"
                self.assertEqual(moon.credentials()[1], "test-secret")
                store.assert_called_with(account)
                with self.assertRaises(moon.MoonError):
                    moon.credentials("https://other.example/v1")
                self.assertEqual(store.call_count, 2)
                store.return_value = None
                with self.assertRaises(moon.CredentialsMissing):
                    moon.credentials()
