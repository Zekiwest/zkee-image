"""Reference-image preparation and bounded previews; never performs network I/O."""

from __future__ import annotations

import base64
import contextlib
import io
import ipaddress
import json
from pathlib import Path
import urllib.parse
import warnings


# Decimal bytes leave room below a 10 MB request limit for transport overhead.
MAX_REQUEST_BYTES = 9_000_000
MAX_REFERENCES = 15
MAX_SOURCE_BYTES = 64 * 1024 * 1024
MAX_PIXELS = 40_000_000
MAX_PREVIEW_BYTES = 512_000
PREVIEW_EDGE = 1024
REFERENCE_EDGE = 4096
MIME_TYPES = {"PNG": "image/png", "JPEG": "image/jpeg", "WEBP": "image/webp"}


class MediaError(Exception):
    pass


def require_pillow():
    try:
        from PIL import Image, ImageOps
    except ImportError:
        raise MediaError("缺少 Pillow。请为当前 Python 安装 skill 内 requirements.txt 中的依赖，再继续当前操作。") from None
    return Image, ImageOps


def encode_request(payload):
    body = json.dumps(payload, ensure_ascii=False, separators=(",", ":"), allow_nan=False).encode("utf-8")
    if len(body) > MAX_REQUEST_BYTES:
        raise MediaError(f"生图请求超过 {MAX_REQUEST_BYTES:,} 字节上限，请减少参考图体积或数量。")
    return body


def load_references(items=None, manifest=None):
    if items and manifest:
        raise MediaError("参考图清单与 --image/--image-url 不能同时使用。")
    relative_to = Path.cwd()
    if manifest:
        manifest = Path(manifest).expanduser().resolve()
        try:
            with manifest.open("rb") as stream:
                raw = stream.read(128 * 1024 + 1)
            if len(raw) > 128 * 1024:
                raise MediaError("参考图清单超过 128 KiB；清单只能填写路径或 URL。")
            items = json.loads(raw.decode("utf-8-sig"))
        except (OSError, UnicodeError, ValueError):
            raise MediaError("参考图清单必须是可读取的 UTF-8 JSON 数组。") from None
        relative_to = manifest.parent
    if items is None:
        return []
    if not isinstance(items, list) or not items or len(items) > MAX_REFERENCES:
        raise MediaError(f"参考图清单必须包含 1 至 {MAX_REFERENCES} 张图片。")
    references = []
    for item in items:
        if not isinstance(item, dict) or set(item) not in ({"path"}, {"url"}):
            raise MediaError('每张参考图必须是 {"path":"本地路径"} 或 {"url":"公网图片地址"}。')
        kind = next(iter(item))
        value = item[kind]
        if not isinstance(value, str) or not value.strip():
            raise MediaError("参考图路径或 URL 不能为空。")
        if kind == "path":
            path = Path(value).expanduser()
            value = str((relative_to / path).resolve())
        else:
            validate_reference_url(value)
        references.append({kind: value})
    return references


def validate_reference_url(value):
    try:
        parsed = urllib.parse.urlsplit(value)
        host = (parsed.hostname or "").lower().rstrip(".")
        parsed.port
    except ValueError:
        raise MediaError("参考图 URL 无效。") from None
    if (len(value.encode("utf-8")) > 8192 or any(char.isspace() or ord(char) < 32 for char in value)
            or parsed.scheme not in {"https", "http"} or not host
            or parsed.username is not None or parsed.password is not None or parsed.fragment):
        raise MediaError("参考图需要不含登录凭据和片段的公网 HTTP(S) URL；本地文件请使用 --image。")
    if host == "localhost" or host.endswith((".localhost", ".local", ".internal")):
        raise MediaError("参考图 URL 必须可在公网访问，不能使用本机或内网地址。")
    try:
        address = ipaddress.ip_address(host)
    except ValueError:
        address = None
    if address is not None and not address.is_global:
        raise MediaError("参考图 URL 必须可在公网访问，不能使用本机或内网地址。")
    return value


def read_source(path):
    try:
        path = Path(path)
        if not path.is_file() or path.stat().st_size > MAX_SOURCE_BYTES:
            raise MediaError("参考图必须是普通文件，且原文件不超过 64 MiB。")
        with path.open("rb") as stream:
            raw = stream.read(MAX_SOURCE_BYTES + 1)
    except (OSError, ValueError):
        raise MediaError("无法读取本地参考图，请检查文件路径和权限。") from None
    if not raw or len(raw) > MAX_SOURCE_BYTES:
        raise MediaError("参考图不能为空，且原文件不超过 64 MiB。")
    return raw


@contextlib.contextmanager
def decoded_image(raw):
    Image, _ = require_pillow()
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("error", Image.DecompressionBombWarning)
            with Image.open(io.BytesIO(raw)) as image:
                if image.format not in MIME_TYPES:
                    raise MediaError("仅支持 PNG、JPEG、WebP 图片。")
                if image.width * image.height > MAX_PIXELS:
                    raise MediaError("图片像素超过 4000 万，请先缩小图片。")
                if getattr(image, "is_animated", False):
                    raise MediaError("请使用静态参考图，暂不支持动画图片。")
                image.load()
                yield image
    except MediaError:
        raise
    except (OSError, ValueError, SyntaxError, Image.DecompressionBombError, Image.DecompressionBombWarning):
        raise MediaError("图片无法解码或内容不完整，请使用有效的 PNG、JPEG、WebP 图片。") from None


def _bounded_encode(image, limit, edge, preview=False):
    Image, ImageOps = require_pillow()
    from PIL import features

    with ImageOps.exif_transpose(image) as oriented:
        transparent = oriented.mode in {"RGBA", "LA"} or "transparency" in oriented.info
        if preview or not transparent:
            converted = oriented.convert("RGB")
            if transparent:
                with oriented.convert("RGBA") as rgba:
                    converted.paste("white", (0, 0, converted.width, converted.height))
                    converted.paste(rgba, mask=rgba.getchannel("A"))
            format_name = "JPEG"
        else:
            converted = oriented.convert("RGBA")
            format_name = "WEBP" if features.check("webp") else "PNG"
    with converted:
        converted.thumbnail((edge, edge), Image.Resampling.LANCZOS)
        for _ in range(14):
            for quality in ([90, 80, 70, 60] if format_name != "PNG" else [None]):
                output = io.BytesIO()
                options = {"optimize": True} if format_name in {"JPEG", "PNG"} else {"method": 4}
                if quality is not None:
                    options["quality"] = quality
                converted.save(output, format=format_name, **options)
                encoded = output.getvalue()
                if len(encoded) <= limit:
                    return encoded, MIME_TYPES[format_name]
            if max(converted.size) <= 64:
                break
            converted.thumbnail(tuple(max(1, int(side * 0.75)) for side in converted.size), Image.Resampling.LANCZOS)
    raise MediaError("图片压缩后仍超过请求体预算，请减少参考图数量或先缩小图片。")


def attach_references(payload, references):
    """Preserve reference order and small originals; compress only to fit the JSON budget."""
    if not references:
        encode_request(payload)
        return payload, {"count": 0, "compressed": 0}
    values = [item.get("url", "") for item in references]
    request = {**payload, "image_urls": values}
    available = MAX_REQUEST_BYTES - len(encode_request(request))
    local = []
    for index, item in enumerate(references):
        if "path" in item:
            try:
                size = Path(item["path"]).stat().st_size
            except OSError:
                raise MediaError("本地参考图不存在或无法读取。") from None
            local.append((size, index, item["path"]))
    compressed = 0
    # Smaller inputs consume their actual share first; returned order stays unchanged.
    for remaining, (_, index, path) in zip(range(len(local), 0, -1), sorted(local)):
        budget = available // remaining
        raw = read_source(path)
        with decoded_image(raw) as image:
            mime = MIME_TYPES[image.format]
            prefix = "data:" + mime + ";base64,"
            if len(prefix) + 4 * ((len(raw) + 2) // 3) > budget:
                raw_limit = max(0, (budget - len("data:image/jpeg;base64,")) // 4 * 3)
                raw, mime = _bounded_encode(image, raw_limit, REFERENCE_EDGE)
                prefix = "data:" + mime + ";base64,"
                compressed += 1
        values[index] = prefix + base64.b64encode(raw).decode("ascii")
        available -= len(values[index])
    encode_request(request)
    return request, {"count": len(references), "compressed": compressed}


def make_preview(raw):
    with decoded_image(raw) as image:
        preview, _ = _bounded_encode(image, MAX_PREVIEW_BYTES, PREVIEW_EDGE, preview=True)
    return preview
