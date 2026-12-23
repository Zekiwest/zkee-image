"""Offline tests for real image decoding, request budgets, and previews."""

import base64
import io
import json
from pathlib import Path
import random
import tempfile
import unittest
from unittest import mock

from PIL import Image

import image_media as media


def image_bytes(size=(180, 120), mode="RGB", format_name="PNG", noisy=False):
    channels = len(mode)
    raw = random.Random(71).randbytes(size[0] * size[1] * channels) if noisy else bytes([120] * (size[0] * size[1] * channels))
    with Image.frombytes(mode, size, raw) as image:
        buffer = io.BytesIO()
        image.save(buffer, format=format_name)
        return buffer.getvalue()


class MediaTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="zkee-image-media-")
        self.root = Path(self.temp.name)
        self.payload = {"model": "gpt-image-2", "prompt": "保持主体", "n": 1, "size": "auto", "resolution": "1k"}

    def tearDown(self):
        self.temp.cleanup()

    def reference(self, data, name="input.png"):
        path = self.root / name
        path.write_bytes(data)
        return {"path": str(path)}

    def test_small_original_bytes_and_reference_order_are_preserved(self):
        for format_name in ("PNG", "JPEG", "WEBP"):
            with self.subTest(format=format_name):
                raw = image_bytes(format_name=format_name)
                reference = self.reference(raw, "wrong-extension.bin")
                url = "https://images.example.com/style.png?signature=keep-this-value"
                payload, summary = media.attach_references(self.payload, [{"url": url}, reference])
                self.assertEqual(payload["image_urls"][0], url)
                header, encoded = payload["image_urls"][1].split(",", 1)
                self.assertEqual(header, "data:" + media.MIME_TYPES[format_name] + ";base64")
                self.assertEqual(base64.b64decode(encoded), raw)
                self.assertEqual(summary, {"count": 2, "compressed": 0})

    def test_combined_json_budget_compresses_multiple_inputs_without_changing_files(self):
        first = image_bytes(noisy=True)
        second = image_bytes(size=(100, 220), noisy=True)
        references = [self.reference(first, "first.png"), self.reference(second, "second.png")]
        with mock.patch.object(media, "MAX_REQUEST_BYTES", 12_000):
            payload, summary = media.attach_references(self.payload, references)
            body = media.encode_request(payload)
        self.assertLessEqual(len(body), 12_000)
        self.assertEqual(summary["compressed"], 2)
        self.assertEqual(Path(references[0]["path"]).read_bytes(), first)
        self.assertEqual(Path(references[1]["path"]).read_bytes(), second)
        for reference, original_size in zip(payload["image_urls"], [(180, 120), (100, 220)]):
            with Image.open(io.BytesIO(base64.b64decode(reference.split(",", 1)[1]))) as image:
                image.load()
                self.assertAlmostEqual(image.width / image.height, original_size[0] / original_size[1], delta=0.025)

    def test_transparent_reference_keeps_alpha_when_compressed(self):
        reference = self.reference(image_bytes(mode="RGBA", noisy=True))
        with mock.patch.object(media, "MAX_REQUEST_BYTES", 8_000):
            payload, summary = media.attach_references(self.payload, [reference])
        self.assertEqual(summary["compressed"], 1)
        raw = base64.b64decode(payload["image_urls"][0].split(",", 1)[1])
        with Image.open(io.BytesIO(raw)) as image:
            self.assertIn("A", image.getbands())
            self.assertLess(image.getchannel("A").getextrema()[0], 255)

    def test_invalid_truncated_and_unsupported_files_are_rejected(self):
        for raw in (b"<html>not an image</html>", image_bytes()[:32], image_bytes(format_name="BMP")):
            with self.subTest(prefix=raw[:8]):
                with self.assertRaises(media.MediaError):
                    media.attach_references(self.payload, [self.reference(raw)])

    def test_pixel_and_source_byte_limits_reject_before_submission(self):
        reference = self.reference(image_bytes(size=(80, 80)))
        with mock.patch.object(media, "MAX_PIXELS", 4_000):
            with self.assertRaises(media.MediaError):
                media.attach_references(self.payload, [reference])
        with mock.patch.object(media, "MAX_SOURCE_BYTES", 16):
            with self.assertRaises(media.MediaError):
                media.attach_references(self.payload, [reference])

    def test_animated_images_are_not_silently_reduced_to_one_frame(self):
        with Image.new("RGBA", (20, 20), "red") as first, Image.new("RGBA", (20, 20), "blue") as second:
            output = io.BytesIO()
            first.save(output, format="PNG", save_all=True, append_images=[second], duration=100, loop=0)
        with self.assertRaisesRegex(media.MediaError, "动画"):
            media.attach_references(self.payload, [self.reference(output.getvalue())])

    def test_reference_manifest_resolves_relative_paths_and_keeps_literal_urls(self):
        path = self.root / "参考 $literal & `image`.png"
        path.write_bytes(image_bytes())
        url = "https://images.example.com/input.png?value=$literal&signature=secret"
        manifest = self.root / "references.json"
        manifest.write_text(json.dumps([{"url": url}, {"path": path.name}], ensure_ascii=False), encoding="utf-8")
        references = media.load_references(manifest=str(manifest))
        self.assertEqual(references, [{"url": url}, {"path": str(path.resolve())}])
        with self.assertRaises(media.MediaError):
            media.load_references([{"path": str(path)}], str(manifest))

    def test_reference_manifest_rejects_empty_ambiguous_or_excessive_inputs(self):
        for entries in ([], [{}], [{"path": "x", "url": "https://example.com/x.png"}], [{"path": ""}], [{"path": "x"}] * 16):
            with self.subTest(entries=len(entries)):
                with self.assertRaises(media.MediaError):
                    media.load_references(entries)

    def test_reference_url_checks_reject_local_addresses_credentials_and_data_strings(self):
        for url in ("file:///C:/input.png", "http://localhost/a.png", "http://127.0.0.1/a.png",
                    "http://[::1]/a.png", "http://10.0.0.1/a.png", "http://169.254.169.254/a.png",
                    "https://user:key@example.com/a.png", "https://example.com/a.png#fragment",
                    "data:image/png;base64,AAAA", "https://example.com:bad/a.png", "https://example.com/a b.png"):
            with self.subTest(url=url):
                with self.assertRaises(media.MediaError):
                    media.load_references([{"url": url}])

    def test_wire_limit_counts_actual_utf8_bytes(self):
        payload = {"prompt": "猫" * 100}
        wire_size = len(json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8"))
        with mock.patch.object(media, "MAX_REQUEST_BYTES", wire_size):
            self.assertEqual(len(media.encode_request(payload)), wire_size)
        with mock.patch.object(media, "MAX_REQUEST_BYTES", wire_size - 1):
            with self.assertRaises(media.MediaError):
                media.encode_request(payload)

    def test_preview_has_bounded_bytes_dimensions_and_valid_jpeg_content(self):
        raw = image_bytes(size=(1400, 1100), noisy=True)
        preview = media.make_preview(raw)
        self.assertLessEqual(len(preview), 512_000)
        with Image.open(io.BytesIO(preview)) as image:
            image.load()
            self.assertEqual(image.format, "JPEG")
            self.assertLessEqual(max(image.size), 1024)
            self.assertAlmostEqual(image.width / image.height, 1400 / 1100, delta=0.01)

    def test_preview_applies_camera_orientation(self):
        with Image.new("RGB", (80, 40), "red") as image:
            exif = image.getexif()
            exif[274] = 6
            output = io.BytesIO()
            image.save(output, format="JPEG", exif=exif)
        with Image.open(io.BytesIO(media.make_preview(output.getvalue()))) as preview:
            self.assertEqual(preview.size, (40, 80))


if __name__ == "__main__":
    unittest.main()
