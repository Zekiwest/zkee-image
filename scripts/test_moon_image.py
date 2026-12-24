"""Cross-platform zero-dependency contract tests for moon_image.py."""

import argparse
import base64
import contextlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import io
import json
import os
from pathlib import Path
import stat
import struct
import subprocess
import sys
import tempfile
import threading
import unittest
from unittest import mock
import zlib

import moon_image as moon


PNG = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAIAAAACCAIAAAD91JpzAAAAFklEQVR4nGPUqLjDwMDAxMDAwMDAAAARRgGA5vn8vwAAAABJRU5ErkJggg=="
)
JPEG = b"\xff\xd8\xff\xe0\x00\x10JFIF\x00\x01\x01\x00\x00\x01\x00\x01\x00\x00\xff\xd9"
WEBP_STATIC = b"RIFF\x1a\x00\x00\x00WEBPVP8X\x0a\x00\x00\x00\x00\x00\x00\x00\x01\x00\x00\x01\x00\x00"
WEBP_ANIMATED = b"RIFF\x1a\x00\x00\x00WEBPVP8X\x0a\x00\x00\x00\x02\x00\x00\x00\x01\x00\x00\x01\x00\x00"
TEST_KEY = "sk-local-test-only-never-a-live-key"


def make_apng() -> bytes:
    def chunk(kind: bytes, data: bytes) -> bytes:
        crc = zlib.crc32(kind + data) & 0xFFFFFFFF
        return struct.pack(">I4s", len(data), kind) + data + struct.pack(">I", crc)

    ihdr = struct.pack(">IIBBBBB", 1, 1, 8, 2, 0, 0, 0)
    actl = struct.pack(">II", 2, 0)
    idat = zlib.compress(b"\x00\x00\x00\x00")
    return b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", ihdr) + chunk(b"acTL", actl) + chunk(b"IDAT", idat) + chunk(b"IEND", b"")


class FakeMoon:
    def __init__(self):
        self.posts = []
        self.queries = 0
        self.downloads = []
        self.tasks = {}
        self.ready = False
        self.model_visible = True
        self.lose_responses = 0
        self.media_expirations = 0
        self.poll_errors = 0
        self.failure = False
        self.empty_images = False
        self.bad_image = False
        self.redirect = False
        self.redirect_followed = False
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def send(self, status, data, content_type="application/json"):
                body = json.dumps(data).encode() if content_type == "application/json" else data
                self.send_response(status)
                self.send_header("Content-Type", content_type)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def do_POST(self):
                payload = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                operation = self.headers.get("Idempotency-Key")
                outer.posts.append((self.path, payload, operation, self.headers.get("Authorization")))
                if self.path != "/v1/images/generations":
                    self.send(404, {"error": {"message": "wrong path"}})
                    return
                task_id = outer.tasks.setdefault(operation, "task_local_" + str(len(outer.tasks)))
                if outer.lose_responses:
                    outer.lose_responses -= 1
                    self.close_connection = True
                    return
                self.send(202, {"code": 200, "data": [{"status": "pending", "task_id": task_id}]})

            def do_GET(self):
                if self.path == "/v1/models":
                    if outer.redirect:
                        self.send_response(302)
                        self.send_header("Location", outer.base + "/redirect-target")
                        self.send_header("Content-Length", "0")
                        self.end_headers()
                        return
                    self.send(200, {"object": "list", "data": [
                        {"id": "gpt-image-2"},
                        {"id": "gpt-image-2.5-ext-flare"},
                        {"id": "gpt-image-2.5-ext-sunburst"},
                    ] if outer.model_visible else []})
                elif self.path == "/v1/redirect-target":
                    outer.redirect_followed = True
                    self.send(200, {})
                elif self.path.startswith("/v1/tasks/"):
                    outer.queries += 1
                    if outer.poll_errors:
                        outer.poll_errors -= 1
                        self.send(503, {"error": {"message": "temporarily unavailable"}})
                        return
                    task_id = self.path.rsplit("/", 1)[-1]
                    data = {"id": task_id, "status": "processing", "progress": 25}
                    if outer.failure:
                        data.update(status="failed", error={"message": "generation failed"})
                    elif outer.ready:
                        images = [] if outer.empty_images else [{"url": [outer.base + "/media/image.png?signature=local-test"]}]
                        data.update(status="completed", progress=100, cost=0.1, credits_cost=50000,
                                    result={"images": images})
                    self.send(200, {"code": 200, "data": data})
                elif self.path.startswith("/v1/media/image.png"):
                    outer.downloads.append(self.headers.get("Authorization"))
                    if outer.media_expirations:
                        outer.media_expirations -= 1
                        self.send(403, {"error": "expired"})
                    elif outer.bad_image:
                        self.send(200, b"<html>not an image</html>", "text/html")
                    else:
                        self.send(200, PNG, "image/png")
                else:
                    self.send(404, {"error": {"message": "not found"}})

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.base = "http://127.0.0.1:" + str(self.server.server_address[1]) + "/v1"
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    def close(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=3)


class MoonTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="zkee-image-test-")
        self.root = Path(self.temp.name)
        self.fake = FakeMoon()
        self.environment = mock.patch.dict(os.environ, {
            "ZKEE_IMAGE_HOME": str(self.root / "state"),
            "MOON_IMAGE_HOME": "",
            "ZKEE_API_KEY": TEST_KEY,
            "ZKEE_BASE_URL": self.fake.base,
            "MOON_IMAGE_API_KEY": "",
            "MOON_IMAGE_BASE_URL": "",
            "NO_PROXY": "127.0.0.1,localhost",
        })
        self.environment.start()
        self.output = io.StringIO()
        self.redirect = contextlib.redirect_stdout(self.output)
        self.redirect.__enter__()

    def tearDown(self):
        self.redirect.__exit__(None, None, None)
        self.environment.stop()
        self.fake.close()
        self.temp.cleanup()

    def generate(self, **extra):
        opts = dict(
            base_url=None,
            prompt='一只猫，文字 "Zkee" $literal `safe`',
            prompt_file=None,
            model=None,
            size=None,
            resolution=None,
            output_dir=str(self.root / "images"),
            wait_seconds=0,
        )
        opts.update(extra)
        return moon.generate(argparse.Namespace(**opts))

    def job_path(self):
        return next((self.root / "state/jobs").glob("*.json"))

    def test_normalize_base(self):
        self.assertEqual(moon.normalize_base("https://zkee.ai"), moon.DEFAULT_BASE)
        self.assertEqual(moon.normalize_base("https://zkee.ai/v1/"), moon.DEFAULT_BASE)
        for value in ["https://zkee.ai/v1/v1", "http://zkee.ai", "https://user:key@zkee.ai/v1"]:
            with self.subTest(value=value), self.assertRaises(moon.MoonError):
                moon.normalize_base(value)

    def test_configure_file_persistence_permissions_and_redaction(self):
        with mock.patch.dict(os.environ, {"ZKEE_API_KEY": "", "ZKEE_BASE_URL": ""}):
            args = argparse.Namespace(
                api_key="Bearer " + TEST_KEY,
                api_key_stdin=False,
                from_env=False,
                base_url="https://zkee.ai",
                model="gpt-image-2.5-ext-flare",
                size="16:9",
            )
            self.assertEqual(moon.configure(args), 0)
            self.assertNotIn(TEST_KEY, self.output.getvalue())
            cfg_file = moon.config_path()
            self.assertTrue(cfg_file.is_file())
            if os.name != "nt":
                self.assertEqual(stat.S_IMODE(cfg_file.stat().st_mode), 0o600)
            base, key, source, saved = moon.credentials()
            self.assertEqual((base, key, source), ("https://zkee.ai/v1", TEST_KEY, "config"))
            self.assertEqual((saved["model"], saved["size"]), ("gpt-image-2.5-ext-flare", "16:9"))
            # Endpoint binding prevents leaking saved key to a different host
            with self.assertRaisesRegex(moon.MoonError, "不一致"):
                moon.credentials("https://other.example.com/v1")

    def test_configure_via_stdin_cli(self):
        runner = str(Path(moon.__file__).resolve())
        env = {
            **os.environ,
            "ZKEE_IMAGE_HOME": str(self.root / "stdin-state"),
            "ZKEE_API_KEY": "",
            "ZKEE_BASE_URL": "",
        }
        res = subprocess.run(
            [sys.executable, runner, "configure", "--base-url", "https://zkee.ai/v1", "--api-key-stdin"],
            input=TEST_KEY,
            capture_output=True,
            text=True,
            encoding="utf-8",
            env=env,
            timeout=10,
        )
        self.assertEqual(res.returncode, 0, res.stdout + res.stderr)
        self.assertNotIn(TEST_KEY, res.stdout + res.stderr)
        saved = json.loads((self.root / "stdin-state/config.json").read_text(encoding="utf-8"))
        self.assertEqual(saved["api_key"], TEST_KEY)
        self.assertEqual(saved["base_url"], "https://zkee.ai/v1")

    def test_unconfigured_generate_and_status_return_clean_guidance(self):
        runner = str(Path(moon.__file__).resolve())
        env = {
            **os.environ,
            "ZKEE_IMAGE_HOME": str(self.root / "empty-state"),
            "ZKEE_API_KEY": "",
            "ZKEE_BASE_URL": "",
        }
        for cmd, expected_event in [
            (["status"], "unconfigured"),
            (["generate", "--prompt", "test cat"], "configuration_required"),
        ]:
            res = subprocess.run(
                [sys.executable, runner, *cmd],
                capture_output=True,
                text=True,
                encoding="utf-8",
                env=env,
                timeout=10,
            )
            self.assertEqual(res.returncode, 1)
            event = json.loads(res.stdout.splitlines()[-1])
            self.assertEqual(event["event"], expected_event)
            self.assertEqual(event["default_base_url"], "https://zkee.ai/v1")
        self.assertFalse(self.fake.posts)

    def test_status_is_read_only_and_redacts_key(self):
        self.assertEqual(moon.status(argparse.Namespace(check=True)), 0)
        self.assertEqual(self.fake.posts, [])
        self.assertNotIn(TEST_KEY, self.output.getvalue())
        event = json.loads(self.output.getvalue().splitlines()[-1])
        self.assertEqual(event["event"], "ready")

    def test_all_three_models_and_fixed_1k_resolution(self):
        for model, ratio in [
            ("gpt-image-2", "16:9"),
            ("gpt-image-2.5-ext-flare", "9:16"),
            ("gpt-image-2.5-ext-sunburst", "3:2"),
        ]:
            with self.subTest(model=model):
                self.assertEqual(self.generate(model=model, size=ratio), 3)
                payload = self.fake.posts[-1][1]
                self.assertEqual((payload["model"], payload["size"], payload["resolution"]), (model, ratio, "1k"))
                self.assertNotIn("quality", payload)

    def test_other_resolutions_rejected_with_canvas_reminder(self):
        runner = str(Path(moon.__file__).resolve())
        for resolution in ("2k", "4k"):
            res = subprocess.run(
                [sys.executable, runner, "generate", "--prompt", "test", "--resolution", resolution],
                capture_output=True,
                text=True,
                encoding="utf-8",
                timeout=10,
            )
            self.assertEqual(res.returncode, 2)
            self.assertIn(moon.RESOLUTION_NOTICE, res.stderr)
        self.assertFalse(self.fake.posts)

    def test_generate_resume_download_and_expired_url_refresh(self):
        self.assertEqual(self.generate(), 3)
        path = self.job_path()
        self.fake.ready = True
        self.fake.media_expirations = 1
        self.assertEqual(moon.process_job(path, 0), 0)
        self.assertEqual(len(self.fake.posts), 1)
        self.assertEqual(self.fake.downloads, [None, None])
        state = moon.read_json(path)
        self.assertEqual(Path(state["files"][0]["path"]).read_bytes(), PNG)

    def test_lost_submit_response_replays_once_with_same_idempotency_key(self):
        self.fake.lose_responses = 1
        with self.assertRaises(moon.MoonError):
            self.generate()
        path = self.job_path()
        self.assertEqual(moon.read_json(path)["status"], "submission_unknown")
        self.fake.ready = True
        self.assertEqual(moon.process_job(path, 0), 0)
        self.assertEqual(len(self.fake.posts), 2)
        self.assertEqual(self.fake.posts[0], self.fake.posts[1])

    def test_reference_formats_order_and_animation_rejection(self):
        png_file = self.root / "ref.png"
        jpg_file = self.root / "ref.jpg"
        webp_file = self.root / "ref.webp"
        png_file.write_bytes(PNG)
        jpg_file.write_bytes(JPEG)
        webp_file.write_bytes(WEBP_STATIC)
        url = "https://images.example.com/style.png?sig=secret"

        self.fake.ready = True
        self.assertEqual(
            self.generate(references=[{"url": url}, {"path": str(png_file)}, {"path": str(jpg_file)}, {"path": str(webp_file)}]),
            0,
        )
        payload = self.fake.posts[-1][1]
        self.assertEqual(payload["size"], "auto")
        self.assertEqual(payload["image_urls"][0], url)
        self.assertTrue(payload["image_urls"][1].startswith("data:image/png;base64,"))
        self.assertTrue(payload["image_urls"][2].startswith("data:image/jpeg;base64,"))
        self.assertTrue(payload["image_urls"][3].startswith("data:image/webp;base64,"))
        self.assertNotIn("sig=secret", self.output.getvalue())

        for bad_name, bad_bytes in [("anim.png", make_apng()), ("anim.webp", WEBP_ANIMATED), ("bad.txt", b"not image")]:
            bad_path = self.root / bad_name
            bad_path.write_bytes(bad_bytes)
            with self.subTest(bad=bad_name), self.assertRaises(moon.MoonError):
                self.generate(references=[{"path": str(bad_path)}])

    def test_api_redirect_not_followed_and_secrets_redacted(self):
        self.fake.redirect = True
        with self.assertRaisesRegex(moon.MoonError, "重定向"):
            self.generate()
        self.assertFalse(self.fake.redirect_followed)
        redacted = moon.safe_message(f"Bearer {TEST_KEY} https://example.com/img?sig=1 sk-other123", TEST_KEY)
        self.assertNotIn(TEST_KEY, redacted)
        self.assertNotIn("sig=1", redacted)
        self.assertNotIn("sk-other123", redacted)


if __name__ == "__main__":
    unittest.main()
