"""Local HTTP contract tests. Never contact Moon or a billable provider."""

import argparse
import base64
import contextlib
import hashlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import io
import json
import os
from pathlib import Path
import tempfile
import threading
import subprocess
import sys
import unittest
from unittest import mock

import moon_image as moon


PNG = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAIAAAACCAIAAAD91JpzAAAAFklEQVR4nGPUqLjDwMDAxMDAwMDAAAARRgGA5vn8vwAAAABJRU5ErkJggg=="
)
TEST_KEY = "sk-local-test-only-never-a-live-key"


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
                        {"id": "gpt-image-2"}, {"id": "gpt-image-2.5-ext-flare"},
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
        self.temp = tempfile.TemporaryDirectory(prefix="moon-image-contract-")
        self.root = Path(self.temp.name)
        self.fake = FakeMoon()
        self.environment = mock.patch.dict(os.environ, {
            "MOON_IMAGE_HOME": str(self.root / "state"),
            "MOON_IMAGE_API_KEY": TEST_KEY,
            "MOON_IMAGE_BASE_URL": self.fake.base,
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
        options = dict(base_url=None, prompt='一只猫，文字 "Moon" $literal `safe`', prompt_file=None,
                       model=None, size=None, resolution=None, output_dir=str(self.root / "images"),
                       wait_seconds=0, no_setup=False)
        options.update(extra)
        return moon.generate(argparse.Namespace(**options))

    def job_path(self):
        return next((self.root / "state/jobs").glob("*.json"))

    def test_normalize_base(self):
        self.assertEqual(moon.normalize_base("https://zkee.ai"), moon.DEFAULT_BASE)
        self.assertEqual(moon.normalize_base("https://zkee.ai/v1/"), moon.DEFAULT_BASE)
        for value in ["https://zkee.ai/v1/v1", "http://zkee.ai", "https://user:key@zkee.ai/v1"]:
            with self.subTest(value=value), self.assertRaises(moon.MoonError):
                moon.normalize_base(value)

    def test_status_is_read_only_and_redacts_key(self):
        self.assertEqual(moon.status(argparse.Namespace(check=True)), 0)
        self.assertEqual(self.fake.posts, [])
        self.assertNotIn(TEST_KEY, self.output.getvalue())
        self.assertIn('"group_verified": false', self.output.getvalue())

    def test_all_three_models_submit_selected_ratio_and_fixed_resolution(self):
        for model, ratio in [("gpt-image-2", "16:9"), ("gpt-image-2.5-ext-flare", "9:16"),
                             ("gpt-image-2.5-ext-sunburst", "3:2")]:
            with self.subTest(model=model):
                self.assertEqual(self.generate(model=model, size=ratio), 3)
                payload = self.fake.posts[-1][1]
                self.assertEqual((payload["model"], payload["size"], payload["resolution"]),
                                 (model, ratio, "1k"))

    def test_removed_model_and_other_resolutions_cannot_open_setup_or_submit(self):
        for extra in [{"model": "nano-banana-pro-ext"}, {"resolution": "2k"}, {"resolution": "4k"}]:
            with self.subTest(extra=extra), mock.patch.object(moon, "configure_gui") as setup:
                with self.assertRaises(moon.MoonError) as raised:
                    self.generate(**extra)
                if "resolution" in extra:
                    self.assertIn(moon.options.RESOLUTION_NOTICE, str(raised.exception))
                setup.assert_not_called()
        self.assertFalse(self.fake.posts)

    def test_cli_resolution_rejection_contains_canvas_reminder(self):
        runner = str(Path(moon.__file__).resolve())
        for resolution in ("2k", "4k"):
            result = subprocess.run([sys.executable, runner, "generate", "--prompt", "test",
                                     "--resolution", resolution], capture_output=True,
                                    encoding="utf-8", timeout=10)
            self.assertEqual(result.returncode, 2)
            self.assertIn(moon.options.RESOLUTION_NOTICE, result.stderr)
        self.assertFalse(self.fake.posts)

    def test_old_saved_resolution_cannot_override_fixed_request(self):
        with mock.patch.object(moon, "load_config", return_value={"resolution": "4k"}):
            self.generate()
            moon.status(argparse.Namespace(check=False))
        self.assertEqual(self.fake.posts[0][1]["resolution"], "1k")
        self.assertEqual(json.loads(self.output.getvalue().splitlines()[-1])["resolution"], "1k")

    def test_markdown_parameters_are_read_only_and_omit_credentials(self):
        with mock.patch.object(moon, "load_config", return_value={"protected_api_key": TEST_KEY}):
            with mock.patch.object(moon, "configure_gui") as setup:
                self.assertEqual(moon.parameters(argparse.Namespace()), 0)
                setup.assert_not_called()
        summary = self.output.getvalue()
        self.assertIn("| 参数 |", summary)
        self.assertIn("gpt-image-2.5-ext-flare", summary)
        self.assertIn("gpt-image-2.5-ext-sunburst", summary)
        self.assertIn(moon.options.RESOLUTION_NOTICE, summary)
        self.assertNotIn(TEST_KEY, summary)
        self.assertFalse(self.fake.posts)
        self.assertFalse((self.root / "state").exists())

    def test_onboard_existing_key_shows_parameters_without_window_or_generation(self):
        with mock.patch.object(moon, "configure_gui") as setup:
            self.assertEqual(moon.onboard(argparse.Namespace()), 0)
            setup.assert_not_called()
        events = [json.loads(line) for line in self.output.getvalue().splitlines()]
        self.assertEqual([event["event"] for event in events], ["configured", "parameters"])
        self.assertNotIn(TEST_KEY, self.output.getvalue())
        self.assertFalse(self.fake.posts)

    def test_cancelled_install_does_not_save_key_or_generate(self):
        with mock.patch.dict(os.environ, {"MOON_IMAGE_API_KEY": ""}):
            with mock.patch.object(moon, "configure_gui", return_value=1):
                with self.assertRaises(moon.SetupCancelled):
                    moon.onboard(argparse.Namespace())
        self.assertFalse(self.fake.posts)
        self.assertFalse((self.root / "state").exists())

    @unittest.skipUnless(os.name == "nt", "Windows encrypted installation")
    def test_fresh_install_initializes_zkee_and_shows_markdown_after_save(self):
        def fake_window(args, load, save, default_base, normalize):
            self.assertIsNone(args.base_url)
            self.assertEqual(default_base, "https://zkee.ai/v1")
            save(default_base, TEST_KEY, defaults={"model": "gpt-image-2.5-ext-sunburst",
                                                 "size": "9:16", "resolution": "1k"})
            return 0

        with mock.patch.dict(os.environ, {"MOON_IMAGE_API_KEY": "", "MOON_IMAGE_BASE_URL": ""}):
            with mock.patch("setup_gui.run", side_effect=fake_window):
                self.assertEqual(moon.onboard(argparse.Namespace()), 0)
        events = [json.loads(line) for line in self.output.getvalue().splitlines()]
        self.assertEqual(events[-2]["event"], "configured")
        self.assertEqual(events[-1]["event"], "parameters")
        self.assertEqual(events[-1]["phase"], "after_configuration")
        self.assertIn("9:16", events[-1]["markdown"])
        self.assertNotIn(TEST_KEY, (self.root / "state/config.json").read_text(encoding="utf-8"))
        self.assertNotIn(TEST_KEY, self.output.getvalue())
        self.assertFalse(self.fake.posts)

    @unittest.skipUnless(os.name == "nt", "Windows encrypted first-use defaults")
    def test_first_generation_uses_model_and_ratio_chosen_during_setup(self):
        def fake_window(args):
            moon.save_config(self.fake.base, TEST_KEY, defaults={
                "model": "gpt-image-2.5-ext-flare", "size": "9:16", "resolution": "1k"})
            return 0

        with mock.patch.dict(os.environ, {"MOON_IMAGE_API_KEY": ""}):
            with mock.patch.object(moon, "configure_gui", side_effect=fake_window):
                self.generate()
        payload = self.fake.posts[0][1]
        self.assertEqual((payload["model"], payload["size"]), ("gpt-image-2.5-ext-flare", "9:16"))

    @unittest.skipUnless(os.name == "nt", "Windows encrypted default persistence")
    def test_changing_key_preserves_model_and_ratio(self):
        moon.save_config(self.fake.base, TEST_KEY, defaults={
            "model": "gpt-image-2.5-ext-sunburst", "size": "16:9", "resolution": "1k"})
        config = moon.save_config(self.fake.base, TEST_KEY)
        self.assertEqual((config["model"], config["size"], config["resolution"]),
                         ("gpt-image-2.5-ext-sunburst", "16:9", "1k"))

    def test_old_higher_resolution_task_can_poll_but_cannot_replay_post(self):
        self.generate()
        path = self.job_path()
        job = moon.read_json(path)
        job["request"]["resolution"] = "4k"
        moon.save_json(path, job)
        self.fake.ready = True
        self.assertEqual(moon.process_job(path, 0), 0)
        self.assertEqual(len(self.fake.posts), 1)
        job = moon.read_json(path)
        job.pop("task_id")
        job.pop("files", None)
        job["status"] = "submission_unknown"
        moon.save_json(path, job)
        with self.assertRaisesRegex(moon.MoonError, moon.options.RESOLUTION_NOTICE):
            moon.process_job(path, 0)
        self.assertEqual(len(self.fake.posts), 1)
        self.assertEqual(moon.read_json(path)["submit_attempts"], 1)

    @unittest.skipUnless(os.name == "nt", "Windows first-use credential persistence")
    def test_first_generation_configures_once_then_continues_same_prompt(self):
        self.fake.ready = True
        prompt = "保留首次请求的提示词，不需要用户重发。"

        def save_from_window(args):
            self.assertTrue(args.continue_generation)
            self.assertEqual(args.base_url, self.fake.base)
            self.assertFalse(self.fake.posts)
            moon.save_config(args.base_url, TEST_KEY, "test-images")
            return 0

        with mock.patch.dict(os.environ, {"MOON_IMAGE_API_KEY": ""}):
            with mock.patch.object(moon, "configure_gui", side_effect=save_from_window) as setup:
                self.assertEqual(self.generate(prompt=prompt), 0)
                self.assertEqual(self.fake.posts[0][1]["prompt"], prompt)
                self.assertEqual(self.generate(prompt="第二次请求直接生图"), 0)
                setup.assert_called_once()
        self.assertEqual(len(self.fake.posts), 2)
        self.assertNotIn(TEST_KEY, self.output.getvalue())

    def test_existing_credentials_skip_first_use_window(self):
        with mock.patch.object(moon, "configure_gui") as setup:
            self.assertEqual(self.generate(), 3)
            setup.assert_not_called()
        self.assertEqual(len(self.fake.posts), 1)

    def test_cancelled_setup_does_not_create_or_submit_task(self):
        with mock.patch.dict(os.environ, {"MOON_IMAGE_API_KEY": ""}):
            with mock.patch.object(moon, "configure_gui", return_value=1) as setup:
                with self.assertRaises(moon.SetupCancelled):
                    self.generate()
                setup.assert_called_once()
        self.assertFalse(self.fake.posts)
        self.assertFalse((self.root / "state/jobs").exists())
        self.assertFalse((self.root / "images").exists())

    def test_unconfigured_status_check_does_not_open_window(self):
        with mock.patch.dict(os.environ, {"MOON_IMAGE_API_KEY": ""}):
            with mock.patch.object(moon, "configure_gui") as setup:
                self.assertEqual(moon.status(argparse.Namespace(check=False)), 1)
                self.assertEqual(moon.status(argparse.Namespace(check=True)), 1)
                setup.assert_not_called()
        self.assertFalse(self.fake.posts)

    def test_noninteractive_generation_does_not_open_window(self):
        with mock.patch.dict(os.environ, {"MOON_IMAGE_API_KEY": ""}):
            with mock.patch.object(moon, "configure_gui") as setup:
                with self.assertRaises(moon.CredentialsMissing):
                    self.generate(no_setup=True)
                setup.assert_not_called()
        self.assertFalse(self.fake.posts)

    def test_invalid_prompt_does_not_open_window(self):
        with mock.patch.dict(os.environ, {"MOON_IMAGE_API_KEY": ""}):
            with mock.patch.object(moon, "configure_gui") as setup:
                with self.assertRaisesRegex(moon.MoonError, "提示词"):
                    self.generate(prompt=" ")
                setup.assert_not_called()
        self.assertFalse(self.fake.posts)

    def test_cancelled_setup_has_distinct_cli_result(self):
        with mock.patch.dict(os.environ, {"MOON_IMAGE_API_KEY": ""}):
            with mock.patch.object(moon, "configure_gui", return_value=1):
                with mock.patch.object(sys, "argv", ["moon_image.py", "generate", "--prompt", "test"]):
                    self.assertEqual(moon.main(), 2)
        event = json.loads(self.output.getvalue().splitlines()[-1])
        self.assertEqual(event["event"], "cancelled")
        self.assertFalse(self.fake.posts)

    def test_unavailable_model_prevents_submission(self):
        self.fake.model_visible = False
        with self.assertRaisesRegex(moon.MoonError, "看不到模型"):
            self.generate()
        self.assertFalse(self.fake.posts)

    def test_generate_resume_download_and_local_reuse(self):
        self.assertEqual(self.generate(), 3)
        path = self.job_path()
        state = moon.read_json(path)
        self.assertEqual(state["task_id"], "task_local_0")
        self.assertNotIn(TEST_KEY, path.read_text(encoding="utf-8"))
        self.assertEqual(self.fake.posts[0][1]["resolution"], "1k")
        self.assertEqual(self.fake.posts[0][1]["size"], "1:1")
        self.assertEqual(self.fake.posts[0][1]["n"], 1)
        self.assertNotIn("quality", self.fake.posts[0][1])
        self.fake.ready = True
        self.assertEqual(moon.process_job(path, 0), 0)
        state = moon.read_json(path)
        image_path = Path(state["files"][0]["path"])
        self.assertEqual(image_path.read_bytes(), PNG)
        self.assertEqual(len(self.fake.posts), 1)
        self.assertEqual(self.fake.downloads, [None])
        query_count = self.fake.queries
        self.assertEqual(moon.process_job(path, 0), 0)
        self.assertEqual(self.fake.queries, query_count)
        self.assertNotIn(TEST_KEY, self.output.getvalue())

    def test_lost_submit_response_replays_identical_request(self):
        self.fake.lose_responses = 1
        with self.assertRaises(moon.MoonError):
            self.generate()
        path = self.job_path()
        self.assertEqual(moon.read_json(path)["status"], "submission_unknown")
        self.fake.ready = True
        self.assertEqual(moon.process_job(path, 0), 0)
        self.assertEqual(len(self.fake.posts), 2)
        self.assertEqual(self.fake.posts[0], self.fake.posts[1])
        self.assertEqual(len(self.fake.tasks), 1)

    def test_uncertain_submission_has_bounded_replay(self):
        self.fake.lose_responses = 2
        with self.assertRaises(moon.MoonError):
            self.generate()
        path = self.job_path()
        with self.assertRaises(moon.MoonError):
            moon.process_job(path, 0)
        with self.assertRaisesRegex(moon.MoonError, "各一次"):
            moon.process_job(path, 0)
        self.assertEqual(len(self.fake.posts), 2)
        self.assertEqual(len(self.fake.tasks), 1)

    def test_expired_signed_image_url_refreshes_without_auth(self):
        self.fake.ready = True
        self.fake.media_expirations = 1
        self.assertEqual(self.generate(), 0)
        self.assertEqual(self.fake.queries, 2)
        self.assertEqual(self.fake.downloads, [None, None])
        self.assertEqual(len(self.fake.posts), 1)

    def test_poll_error_preserves_task_for_get_only_resume(self):
        self.fake.poll_errors = 1
        self.assertEqual(self.generate(), 3)
        path = self.job_path()
        self.fake.ready = True
        self.assertEqual(moon.process_job(path, 0), 0)
        self.assertEqual(len(self.fake.posts), 1)

    def test_completed_without_image_is_not_success(self):
        self.fake.ready, self.fake.empty_images = True, True
        with self.assertRaisesRegex(moon.MoonError, "没有图片"):
            self.generate()
        self.assertNotEqual(moon.read_json(self.job_path())["status"], "completed")
        self.assertFalse(list((self.root / "images").glob("*")))

    def test_failed_task_never_resubmits(self):
        self.fake.failure = True
        with self.assertRaisesRegex(moon.MoonError, "生图任务失败"):
            self.generate()
        with self.assertRaisesRegex(moon.MoonError, "已经失败"):
            moon.process_job(self.job_path(), 0)
        self.assertEqual(len(self.fake.posts), 1)

    def test_html_cannot_be_saved_as_image(self):
        self.fake.ready, self.fake.bad_image = True, True
        with self.assertRaisesRegex(moon.MoonError, "不是支持"):
            self.generate()
        self.assertFalse(list((self.root / "images").glob("*")))

    def test_new_requests_with_same_prompt_get_new_idempotency_keys(self):
        self.fake.ready = True
        self.generate()
        self.generate()
        self.assertEqual(len(self.fake.tasks), 2)
        self.assertNotEqual(self.fake.posts[0][2], self.fake.posts[1][2])

    def test_api_redirect_is_not_followed(self):
        self.fake.redirect = True
        with self.assertRaisesRegex(moon.MoonError, "重定向"):
            self.generate()
        self.assertFalse(self.fake.redirect_followed)
        self.assertFalse(self.fake.posts)

    def test_existing_file_is_not_overwritten(self):
        self.generate()
        path = self.job_path()
        job = moon.read_json(path)
        destination = self.root / "images" / f"moon-{job['id']}-1.png"
        destination.write_bytes(b"existing user file")
        self.fake.ready = True
        self.assertEqual(moon.process_job(path, 0), 0)
        self.assertEqual(destination.read_bytes(), b"existing user file")
        self.assertNotEqual(moon.read_json(path)["files"][0]["path"], str(destination))

    def test_error_message_redacts_credentials_and_signed_urls(self):
        result = moon.safe_message(f"Bearer {TEST_KEY} https://example.com/image?signature=secret sk-another-token", TEST_KEY)
        self.assertNotIn(TEST_KEY, result)
        self.assertNotIn("signature=", result)
        self.assertNotIn("sk-another", result)

    @unittest.skipUnless(os.name == "nt", "Windows credential encryption")
    def test_dpapi_persistence_and_endpoint_binding(self):
        moon.save_config(moon.DEFAULT_BASE, TEST_KEY, "image-group")
        stored = (self.root / "state/config.json").read_text(encoding="utf-8")
        self.assertNotIn(TEST_KEY, stored)
        with mock.patch.dict(os.environ, {"MOON_IMAGE_API_KEY": "", "MOON_IMAGE_BASE_URL": moon.DEFAULT_BASE}):
            base, key, source, config = moon.credentials()
            self.assertEqual((base, key, source), (moon.DEFAULT_BASE, TEST_KEY, "windows-dpapi"))
            self.assertEqual(config["group_label"], "image-group")
            with self.assertRaisesRegex(moon.MoonError, "地址已改变"):
                moon.credentials("https://other.example/v1")
        encrypted = base64.b64decode(json.loads(stored)["protected_api_key"])
        with self.assertRaises(moon.MoonError):
            moon.dpapi(encrypted, "https://other.example/v1", decrypt=True)

    def test_prompt_file_keeps_literal_text(self):
        path = self.root / "prompt.txt"
        prompt = '第一行\n$HOME 和 `backtick` "literal"'
        path.write_text(prompt, encoding="utf-8")
        self.fake.ready = True
        self.generate(prompt=None, prompt_file=str(path))
        self.assertEqual(self.fake.posts[0][1]["prompt"], prompt)

    def test_prompt_limit_counts_utf8_bytes_before_submission(self):
        with self.assertRaisesRegex(moon.MoonError, "4000"):
            self.generate(prompt="猫" * 1334)
        self.assertFalse(self.fake.posts)

    def test_cli_process_restart_resumes_and_returns_download(self):
        runner = str(Path(moon.__file__).resolve())
        result = subprocess.run([sys.executable, runner, "generate", "--prompt", "CLI test",
                                 "--output-dir", str(self.root / "images"), "--wait-seconds", "0"],
                                capture_output=True, text=True, encoding="utf-8", timeout=10)
        self.assertEqual(result.returncode, 3, result.stdout + result.stderr)
        events = [json.loads(line) for line in result.stdout.splitlines()]
        self.assertEqual(events[-1]["event"], "pending")
        path = events[-1]["job_file"]
        self.fake.ready = True
        result = subprocess.run([sys.executable, runner, "resume", "--job", path, "--wait-seconds", "0"],
                                capture_output=True, text=True, encoding="utf-8", timeout=10)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        event = json.loads(result.stdout.splitlines()[-1])
        self.assertEqual(event["event"], "completed")
        self.assertEqual(Path(event["files"][0]).read_bytes(), PNG)
        self.assertEqual(len(self.fake.posts), 1)
        self.assertNotIn(TEST_KEY, result.stdout + result.stderr)

    def test_job_lock_blocks_concurrent_processing(self):
        self.generate()
        path = self.job_path()
        with moon.job_lock(path):
            with self.assertRaisesRegex(moon.MoonError, "已有进程"):
                moon.process_job(path, 0)
        self.assertEqual(len(self.fake.posts), 1)

    def test_reference_generation_uses_auto_ratio_and_returns_original_plus_preview(self):
        reference = self.root / "input.png"
        reference.write_bytes(PNG)
        self.fake.ready = True
        with mock.patch.object(moon, "load_config", return_value={"size": "16:9"}):
            self.assertEqual(self.generate(references=[{"path": str(reference)}]), 0)
        payload = self.fake.posts[0][1]
        self.assertEqual(payload["size"], "auto")
        self.assertEqual(base64.b64decode(payload["image_urls"][0].split(",", 1)[1]), PNG)
        job = moon.read_json(self.job_path())
        self.assertEqual((job["operation"], job["reference_count"]), ("edit", 1))
        self.assertNotIn("image_urls", job["request"])
        self.assertLess(self.job_path().stat().st_size, 3_000)
        self.assertEqual(moon.request_for_job(self.job_path(), job), payload)
        completed = json.loads(self.output.getvalue().splitlines()[-1])
        self.assertEqual(Path(completed["files"][0]).read_bytes(), PNG)
        self.assertNotEqual(completed["previews"][0], completed["files"][0])
        self.assertLessEqual(Path(completed["previews"][0]).stat().st_size, 512_000)
        self.assertNotIn(base64.b64encode(PNG).decode(), self.output.getvalue())

    def test_explicit_reference_ratio_and_public_url_are_preserved(self):
        url = "https://images.example.com/guide.png?signature=reference-secret"
        self.generate(references=[{"url": url}], size="3:2")
        self.assertEqual(self.fake.posts[0][1]["size"], "3:2")
        self.assertEqual(self.fake.posts[0][1]["image_urls"], [url])
        self.assertNotIn("reference-secret", self.output.getvalue())

    def test_invalid_reference_is_rejected_before_setup_or_post(self):
        path = self.root / "broken.png"
        path.write_bytes(b"not an image")
        with mock.patch.dict(os.environ, {"MOON_IMAGE_API_KEY": ""}):
            with mock.patch.object(moon, "configure_gui") as setup:
                with self.assertRaises(moon.media.MediaError):
                    self.generate(references=[{"path": str(path)}])
                setup.assert_not_called()
        self.assertFalse(self.fake.posts)
        self.assertFalse((self.root / "state/jobs").exists())

    def test_missing_image_dependency_and_oversized_body_cannot_submit(self):
        with mock.patch.object(moon.media, "require_pillow", side_effect=moon.media.MediaError("Pillow missing")):
            with self.assertRaises(moon.media.MediaError):
                self.generate()
        with mock.patch.object(moon.media, "MAX_REQUEST_BYTES", 50):
            with self.assertRaises(moon.media.MediaError):
                self.generate()
        self.assertFalse(self.fake.posts)
        self.assertFalse((self.root / "state/jobs").exists())

    def test_lost_reference_submission_replays_frozen_bytes_after_source_changes(self):
        reference = self.root / "input.png"
        reference.write_bytes(PNG)
        self.fake.lose_responses = 1
        with self.assertRaises(moon.MoonError):
            self.generate(references=[{"path": str(reference)}])
        reference.write_bytes(b"the original source was changed after submission")
        self.fake.ready = True
        self.assertEqual(moon.process_job(self.job_path(), 0), 0)
        self.assertEqual(self.fake.posts[0], self.fake.posts[1])
        self.assertEqual(len(self.fake.tasks), 1)

    def test_modified_frozen_reference_request_prevents_replay(self):
        self.fake.lose_responses = 1
        with self.assertRaises(moon.MoonError):
            self.generate(references=[{"url": "https://images.example.com/input.png"}])
        path = self.job_path()
        job = moon.read_json(path)
        request_path = path.parent / job["request_file"]
        request_path.write_bytes(request_path.read_bytes().replace(b'"auto"', b'"16:9"'))
        with self.assertRaisesRegex(moon.MoonError, "冻结请求文件已改变"):
            moon.process_job(path, 0)
        self.assertEqual(len(self.fake.posts), 1)
        self.assertEqual(moon.read_json(path)["submit_attempts"], 1)

    def test_accepted_reference_task_resumes_with_get_even_if_request_file_is_missing(self):
        self.generate(references=[{"url": "https://images.example.com/input.png"}])
        path = self.job_path()
        (path.parent / moon.read_json(path)["request_file"]).unlink()
        self.fake.ready = True
        self.assertEqual(moon.process_job(path, 0), 0)
        self.assertEqual(len(self.fake.posts), 1)

    def test_preview_failure_preserves_completed_original_and_can_be_repaired_locally(self):
        self.fake.ready = True
        with mock.patch.object(moon.media, "make_preview", side_effect=moon.media.MediaError("preview temporarily unavailable")):
            self.assertEqual(self.generate(), 0)
        completed = json.loads(self.output.getvalue().splitlines()[-1])
        self.assertEqual(completed["previews"], [])
        self.assertEqual(Path(completed["files"][0]).read_bytes(), PNG)
        counts = len(self.fake.posts), self.fake.queries, len(self.fake.downloads)
        self.assertEqual(moon.process_job(self.job_path(), 0), 0)
        completed = json.loads(self.output.getvalue().splitlines()[-1])
        self.assertTrue(Path(completed["previews"][0]).is_file())
        self.assertEqual(counts, (len(self.fake.posts), self.fake.queries, len(self.fake.downloads)))

    def test_cached_preview_corruption_is_repaired_without_network_or_overwriting_user_file(self):
        self.fake.ready = True
        self.generate()
        preview = Path(moon.read_json(self.job_path())["files"][0]["preview_path"])
        preview.write_bytes(b"user-edited-preview")
        counts = len(self.fake.posts), self.fake.queries, len(self.fake.downloads)
        self.assertEqual(moon.process_job(self.job_path(), 0), 0)
        self.assertEqual(preview.read_bytes(), b"user-edited-preview")
        replacement = Path(json.loads(self.output.getvalue().splitlines()[-1])["previews"][0])
        self.assertNotEqual(replacement, preview)
        self.assertEqual(counts, (len(self.fake.posts), self.fake.queries, len(self.fake.downloads)))

    def test_inline_reference_data_is_redacted_from_provider_errors(self):
        encoded = base64.b64encode(PNG).decode()
        detail = moon.error_detail({"error": {"message": "invalid data:image/png;base64," + encoded}}, TEST_KEY)
        self.assertNotIn(encoded, detail)
        self.assertIn("image data omitted", detail)

    def test_reference_cli_manifest_and_mixed_flags_keep_order(self):
        reference = self.root / "输入 $literal & `safe`.png"
        reference.write_bytes(PNG)
        url = "https://images.example.com/style.png?signature=hidden-reference"
        manifest = self.root / "references.json"
        manifest.write_text(json.dumps([{"url": url}, {"path": reference.name}], ensure_ascii=False), encoding="utf-8")
        runner = str(Path(moon.__file__).resolve())
        self.fake.ready = True
        for extra in (["--references-file", str(manifest)], ["--image-url", url, "--image", str(reference)]):
            result = subprocess.run([sys.executable, runner, "generate", "--prompt", "CLI reference test",
                                     "--output-dir", str(self.root / "images"), "--wait-seconds", "0", *extra],
                                    capture_output=True, text=True, encoding="utf-8", timeout=15)
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            payload = self.fake.posts[-1][1]
            self.assertEqual(payload["image_urls"][0], url)
            self.assertEqual(base64.b64decode(payload["image_urls"][1].split(",", 1)[1]), PNG)
            self.assertEqual(payload["size"], "auto")
            self.assertNotIn("hidden-reference", result.stdout)
            self.assertNotIn(base64.b64encode(PNG).decode(), result.stdout)
            self.assertTrue(json.loads(result.stdout.splitlines()[-1])["previews"])


if __name__ == "__main__":
    unittest.main()
