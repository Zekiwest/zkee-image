#!/usr/bin/env python3
"""Cross-platform Zkee image generation runner (100% Python standard library)."""

from __future__ import annotations

import argparse
import base64
import contextlib
import getpass
import hashlib
import http.client
import ipaddress
import json
import os
from pathlib import Path
import re
import socket
import struct
import sys
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid

DEFAULT_BASE = "https://zkee.ai/v1"
MODELS = ("gpt-image-2", "gpt-image-2.5-ext-flare", "gpt-image-2.5-ext-sunburst")
RATIOS = ("1:1", "16:9", "9:16", "4:3", "3:4", "3:2", "2:3", "21:9", "auto")
RESOLUTION = "1k"
RESOLUTION_NOTICE = "若使用其余分辨率请上zkee网站使用无限画布产品完成"
DEFAULTS = {"model": MODELS[0], "size": "1:1", "resolution": RESOLUTION}

MAX_REFERENCES = 15
MAX_IMAGE_BYTES = 64 * 1024 * 1024
MAX_REQUEST_BYTES = 9_000_000
MAX_JSON_BYTES = 4 * 1024 * 1024
MAX_PROMPT_BYTES = 4000
ACTIVE = {"submitted", "pending", "processing", "queued", "running"}


class MoonError(Exception):
    def __init__(self, message: str, status: int | None = None):
        super().__init__(message)
        self.status = status


class CredentialsMissing(MoonError):
    pass


def state_home() -> Path:
    override = os.environ.get("ZKEE_IMAGE_HOME") or os.environ.get("MOON_IMAGE_HOME")
    if override:
        return Path(override).expanduser()
    return Path.home() / ".zkee-image"


def config_path() -> Path:
    return state_home() / "config.json"


def emit(event: str, **fields) -> None:
    print(json.dumps({"event": event, **fields}, ensure_ascii=False), flush=True)


def atomic_bytes(path: Path, contents: bytes, private: bool = False) -> None:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temporary = tempfile.mkstemp(prefix=".zkee-", dir=path.parent)
    try:
        if private and hasattr(os, "fchmod"):
            try:
                os.fchmod(fd, 0o600)
            except OSError:
                pass
        with os.fdopen(fd, "wb") as stream:
            stream.write(contents)
            stream.flush()
            os.fsync(stream.fileno())
        if private:
            try:
                os.chmod(temporary, 0o600)
            except OSError:
                pass
        os.replace(temporary, path)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


def save_json(path: Path, data: dict, private: bool = False) -> None:
    payload = (json.dumps(data, ensure_ascii=False, indent=2) + "\n").encode("utf-8")
    atomic_bytes(path, payload, private=private)


def read_json(path: Path) -> dict:
    try:
        value = json.loads(Path(path).read_text(encoding="utf-8-sig"))
    except (OSError, ValueError) as exc:
        raise MoonError(f"无法读取 JSON 文件：{Path(path)} ({type(exc).__name__})") from None
    if not isinstance(value, dict):
        raise MoonError(f"JSON 文件必须是对象：{Path(path)}")
    return value


def is_loopback(host: str) -> bool:
    if host == "localhost":
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def normalize_base(value: str) -> str:
    parsed = urllib.parse.urlsplit(str(value or "").strip().rstrip("/"))
    if (parsed.scheme not in {"https", "http"} or not parsed.hostname
            or parsed.username is not None or parsed.password is not None
            or parsed.query or parsed.fragment):
        raise MoonError("Base URL 必须是没有凭据、查询参数或片段的 HTTP(S) 地址。")
    if parsed.scheme != "https" and not is_loopback(parsed.hostname):
        raise MoonError("远程 API 必须使用 HTTPS；HTTP 仅用于本机模拟测试。")
    if parsed.path not in {"", "/v1"}:
        raise MoonError("Base URL 应为站点根地址（如 https://zkee.ai）或以 /v1 结尾（如 https://zkee.ai/v1）。")
    try:
        parsed.port
    except ValueError:
        raise MoonError("Base URL 端口无效。") from None
    return urllib.parse.urlunsplit((parsed.scheme, parsed.netloc.lower(), "/v1", "", ""))


def validate_key(key: str) -> str:
    cleaned = str(key or "").strip()
    if cleaned.lower().startswith("bearer "):
        cleaned = cleaned[7:].strip()
    if not cleaned or any(char.isspace() for char in cleaned) or not cleaned.isascii():
        raise MoonError("请填写有效的 API Key（纯 ASCII 字符，不含空格）。")
    return cleaned


def validate_options(model: str, size: str, resolution: str) -> dict:
    if model not in MODELS:
        raise MoonError("请选择支持的模型：" + "、".join(MODELS))
    if not isinstance(size, str) or (size != "auto" and not re.fullmatch(r"[1-9][0-9]?:[1-9][0-9]?", size)):
        raise MoonError("size 是长宽比，例如 1:1、16:9 或 auto。")
    if resolution != RESOLUTION:
        raise MoonError("分辨率固定为 1k，不允许调整。" + RESOLUTION_NOTICE)
    return {"model": model, "size": size, "resolution": RESOLUTION}


def load_config() -> dict:
    path = config_path()
    return read_json(path) if path.exists() else {}


def save_config(base: str, key: str, defaults: dict | None = None) -> dict:
    normalized_base = normalize_base(base)
    validated_key = validate_key(key)
    previous = load_config()
    selected = {
        "model": previous.get("model", DEFAULTS["model"]),
        "size": previous.get("size", DEFAULTS["size"]),
        "resolution": RESOLUTION,
    }
    if defaults:
        for field in ("model", "size"):
            if defaults.get(field):
                selected[field] = defaults[field]
    validated = validate_options(**selected)
    config = {
        "base_url": normalized_base,
        "api_key": validated_key,
        "model": validated["model"],
        "size": validated["size"],
    }
    save_json(config_path(), config, private=True)
    return config


def env_api_key() -> str:
    return (os.environ.get("ZKEE_API_KEY") or os.environ.get("MOON_IMAGE_API_KEY") or "").strip()


def env_base_url() -> str:
    return (os.environ.get("ZKEE_BASE_URL") or os.environ.get("MOON_IMAGE_BASE_URL") or "").strip()


def credentials(base_override: str | None = None) -> tuple[str, str, str, dict]:
    config = load_config()
    saved_base_raw = config.get("base_url") or DEFAULT_BASE
    saved_base = normalize_base(saved_base_raw)
    base = normalize_base(base_override or env_base_url() or saved_base)

    key_from_env = env_api_key()
    if key_from_env:
        return base, validate_key(key_from_env), "environment", config

    saved_key = str(config.get("api_key") or "").strip()
    if saved_key:
        if base != saved_base:
            raise MoonError(
                "目标 Base URL 与已保存配置不一致；请先运行 configure 更新该地址与对应的 API Key，"
                "或同时设置 ZKEE_API_KEY 环境变量，不会将原站点的 Key 发往其他地址。"
            )
        return base, validate_key(saved_key), "config", config

    raise CredentialsMissing(
        f"尚未配置 API Key。请运行 configure 保存 API Key 与 Base URL（默认 {DEFAULT_BASE}），"
        f"或直接编辑 {config_path()}，也可设置环境变量 ZKEE_API_KEY。"
    )


def encode_request(payload: dict) -> bytes:
    body = json.dumps(payload, ensure_ascii=False, separators=(",", ":"), allow_nan=False).encode("utf-8")
    if len(body) > MAX_REQUEST_BYTES:
        raise MoonError(
            f"生图请求超过 {MAX_REQUEST_BYTES:,} 字节上限（约 6.5 MB 参考图体积），请先压缩或减少参考图数量。"
        )
    return body


def detect_image_mime(raw: bytes) -> tuple[str, str]:
    if not raw or len(raw) > MAX_IMAGE_BYTES:
        raise MoonError("图片不能为空，且单张文件不超过 64 MiB。")
    if raw.startswith(b"\x89PNG\r\n\x1a\n"):
        # Reject animated PNG (acTL chunk appearing before IDAT).
        offset = 8
        while offset + 8 <= len(raw):
            length, chunk_type = struct.unpack(">I4s", raw[offset:offset + 8])
            if chunk_type == b"acTL":
                raise MoonError("请使用静态参考图，暂不支持动画 PNG。")
            if chunk_type in {b"IDAT", b"IEND"} or offset + 12 + length > len(raw):
                break
            offset += 12 + length
        return ".png", "image/png"
    if raw.startswith(b"\xff\xd8\xff"):
        return ".jpg", "image/jpeg"
    if len(raw) >= 12 and raw[:4] == b"RIFF" and raw[8:12] == b"WEBP":
        # Reject animated WebP (VP8X animation flag bit 1 or ANIM chunk).
        if len(raw) >= 21 and raw[12:16] == b"VP8X" and (raw[20] & 0x02):
            raise MoonError("请使用静态参考图，暂不支持动画 WebP。")
        return ".webp", "image/webp"
    raise MoonError("仅支持静态 PNG、JPEG、WebP 图片。")


def validate_reference_url(value: str) -> str:
    try:
        parsed = urllib.parse.urlsplit(value)
        host = (parsed.hostname or "").lower().rstrip(".")
        parsed.port
    except ValueError:
        raise MoonError("参考图 URL 无效。") from None
    if (len(value.encode("utf-8")) > 8192 or any(char.isspace() or ord(char) < 32 for char in value)
            or parsed.scheme not in {"https", "http"} or not host
            or parsed.username is not None or parsed.password is not None or parsed.fragment):
        raise MoonError("参考图需要不含登录凭据和片段的公网 HTTP(S) URL；本地文件请使用 --image。")
    if host == "localhost" or host.endswith((".localhost", ".local", ".internal")):
        raise MoonError("参考图 URL 必须可在公网访问，不能使用本机或内网地址。")
    try:
        address = ipaddress.ip_address(host)
    except ValueError:
        address = None
    if address is not None and not address.is_global:
        raise MoonError("参考图 URL 必须可在公网访问，不能使用本机或内网地址。")
    return value


def load_references(items: list[dict] | None = None, manifest: str | None = None) -> list[dict]:
    if items and manifest:
        raise MoonError("参考图清单与 --image/--image-url 不能同时使用。")
    relative_to = Path.cwd()
    if manifest:
        manifest_path = Path(manifest).expanduser().resolve()
        try:
            with manifest_path.open("rb") as stream:
                raw = stream.read(128 * 1024 + 1)
            if len(raw) > 128 * 1024:
                raise MoonError("参考图清单超过 128 KiB；清单只能填写路径或 URL。")
            items = json.loads(raw.decode("utf-8-sig"))
        except (OSError, UnicodeError, ValueError):
            raise MoonError("参考图清单必须是可读取的 UTF-8 JSON 数组。") from None
        relative_to = manifest_path.parent
    if items is None:
        return []
    if not isinstance(items, list) or not items or len(items) > MAX_REFERENCES:
        raise MoonError(f"参考图数量须为 1 至 {MAX_REFERENCES} 张。")
    references = []
    for item in items:
        if not isinstance(item, dict) or set(item) not in ({"path"}, {"url"}):
            raise MoonError('每张参考图必须是 {"path":"本地路径"} 或 {"url":"公网图片地址"}。')
        kind = next(iter(item))
        value = item[kind]
        if not isinstance(value, str) or not value.strip():
            raise MoonError("参考图路径或 URL 不能为空。")
        if kind == "path":
            resolved = (relative_to / Path(value).expanduser()).resolve()
            references.append({"path": str(resolved)})
        else:
            references.append({"url": validate_reference_url(value)})
    return references


def attach_references(payload: dict, references: list[dict]) -> dict:
    if not references:
        encode_request(payload)
        return payload
    image_urls = []
    for item in references:
        if "url" in item:
            image_urls.append(item["url"])
            continue
        path = Path(item["path"])
        try:
            if not path.is_file() or path.stat().st_size > MAX_IMAGE_BYTES:
                raise MoonError(f"参考图不存在或超过 64 MiB：{path}")
            with path.open("rb") as stream:
                raw = stream.read(MAX_IMAGE_BYTES + 1)
        except OSError:
            raise MoonError(f"无法读取本地参考图：{path}") from None
        _, mime = detect_image_mime(raw)
        encoded = base64.b64encode(raw).decode("ascii")
        image_urls.append(f"data:{mime};base64,{encoded}")
    request = {**payload, "image_urls": image_urls}
    encode_request(request)
    return request


def safe_message(value, key: str = "") -> str:
    message = str(value)
    if key:
        message = message.replace(key, "[REDACTED]")
    message = re.sub(r"(?i)Bearer\s+\S+", "Bearer [REDACTED]", message)
    message = re.sub(r"\bsk-[A-Za-z0-9_-]+", "[REDACTED]", message)
    message = re.sub(r"(?i)data:image/[a-z0-9.+-]+;base64,[a-z0-9+/=]+", "[image data omitted]", message)
    message = re.sub(r"https?://[^\s\"<>]+", "[URL omitted]", message)
    return re.sub(r"[\x00-\x1f\x7f]", " ", message)[:400]


def error_detail(data, key: str) -> str:
    if not isinstance(data, dict):
        return "API 返回错误。"
    value = data.get("error", data.get("message", "API 返回错误。"))
    if isinstance(value, dict):
        value = value.get("message", value.get("type", "API 返回错误。"))
    return safe_message(value, key)


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


class Client:
    def __init__(self, base: str, key: str, timeout: int = 25):
        self.base = normalize_base(base)
        self.key = validate_key(key)
        self.timeout = timeout
        self.opener = urllib.request.build_opener(NoRedirect())

    def request(self, route: str, payload: dict | None = None,
                idempotency_key: str | None = None, timeout: float | None = None) -> dict:
        if not route.startswith("/") or route.startswith("//"):
            raise MoonError("无效 API 路径。")
        headers = {
            "Authorization": "Bearer " + self.key,
            "Accept": "application/json",
            "User-Agent": "zkee-image-skill/2.0",
        }
        body = None
        if payload is not None:
            headers["Content-Type"] = "application/json"
            body = encode_request(payload)
        if idempotency_key:
            headers["Idempotency-Key"] = idempotency_key
        req = urllib.request.Request(self.base + route, data=body, headers=headers)
        try:
            with self.opener.open(req, timeout=timeout or self.timeout) as response:
                raw = response.read(MAX_JSON_BYTES + 1)
        except urllib.error.HTTPError as exc:
            try:
                detail = error_detail(json.loads(exc.read(MAX_JSON_BYTES)), self.key)
            except (ValueError, OSError):
                detail = "接口返回非 JSON 错误。"
            if 300 <= exc.code < 400:
                detail = "接口发生重定向，已停止；请使用最终的正确 Base URL。"
            raise MoonError(f"HTTP {exc.code}: {detail}", exc.code) from None
        except (urllib.error.URLError, TimeoutError, OSError, http.client.HTTPException) as exc:
            raise MoonError(f"网络请求未完成 ({type(exc).__name__})；已有任务应继续查询。") from None
        if len(raw) > MAX_JSON_BYTES:
            raise MoonError("API JSON 响应过大。")
        try:
            data = json.loads(raw)
        except ValueError:
            raise MoonError("API 响应不是 JSON；请确认 Base URL 是否正确。") from None
        if not isinstance(data, dict):
            raise MoonError("API 响应格式无效。")
        if data.get("error") or data.get("success") is False:
            raise MoonError(error_detail(data, self.key))
        if "code" in data and data["code"] not in (200, 202, True):
            raise MoonError(error_detail(data, self.key))
        return data

    def check_model(self, model: str) -> None:
        data = self.request("/models")
        models = data.get("data")
        if not isinstance(models, list):
            raise MoonError("/models 未返回标准模型列表，请核对 Base URL。")
        if model not in {item.get("id") for item in models if isinstance(item, dict)}:
            raise MoonError(f"当前 API Key 无权访问模型 {model}；请检查令牌分组与模型权限。")

    def download(self, url: str) -> tuple[bytes, str]:
        resolved_url = urllib.parse.urljoin(self.base + "/", url)
        parsed = urllib.parse.urlsplit(resolved_url)
        base = urllib.parse.urlsplit(self.base)
        same_origin = (parsed.scheme, parsed.hostname, parsed.port) == (base.scheme, base.hostname, base.port)
        if (not parsed.hostname or parsed.username is not None or parsed.password is not None
                or parsed.fragment or parsed.scheme not in {"https", "http"}):
            raise MoonError("结果图片 URL 无效。")
        if not same_origin:
            if parsed.scheme != "https":
                raise MoonError("站外图片下载要求 HTTPS。")
            try:
                addresses = socket.getaddrinfo(parsed.hostname, parsed.port or 443, type=socket.SOCK_STREAM)
                if not addresses or any(not ipaddress.ip_address(item[4][0]).is_global for item in addresses):
                    raise MoonError("结果图片 URL 指向非公开地址。")
            except OSError:
                raise MoonError("无法解析结果图片地址。") from None
        req = urllib.request.Request(
            resolved_url,
            headers={"Accept": "image/png,image/jpeg,image/webp", "User-Agent": "zkee-image-skill/2.0"},
        )
        try:
            with self.opener.open(req, timeout=self.timeout) as response:
                mime = response.headers.get_content_type()
                raw = response.read(MAX_IMAGE_BYTES + 1)
        except urllib.error.HTTPError as exc:
            raise MoonError(f"图片下载失败，HTTP {exc.code}；重新查询任务可刷新签名地址。", exc.code) from None
        except (urllib.error.URLError, TimeoutError, OSError, http.client.HTTPException) as exc:
            raise MoonError(f"图片下载未完成 ({type(exc).__name__})；可继续原任务。") from None
        if len(raw) > MAX_IMAGE_BYTES:
            raise MoonError("结果图片超过 64 MiB，已停止下载。")
        extension, expected_mime = detect_image_mime(raw)
        if mime not in {expected_mime, "application/octet-stream"}:
            raise MoonError("图片响应类型与文件内容不一致。")
        return raw, extension


@contextlib.contextmanager
def job_lock(job_path: Path):
    lock_path = Path(str(job_path) + ".lock")
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    with open(lock_path, "a+b") as stream:
        stream.seek(0, os.SEEK_END)
        if stream.tell() == 0:
            stream.write(b"\0")
            stream.flush()
        stream.seek(0)
        try:
            if os.name == "nt":
                import msvcrt
                msvcrt.locking(stream.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(stream, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            raise MoonError("已有进程正在处理这个任务，请等待该进程结束。") from None
        try:
            yield
        finally:
            stream.seek(0)
            if os.name == "nt":
                msvcrt.locking(stream.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                fcntl.flock(stream, fcntl.LOCK_UN)


def task_identifier(value) -> str:
    if not isinstance(value, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,200}", value):
        raise MoonError("API 未返回有效的任务 ID；保留原请求记录用于恢复。")
    return value


def update_job(path: Path, job: dict, **fields) -> None:
    job.update(fields)
    job["updated_at"] = int(time.time())
    save_json(path, job)


def request_for_job(path: Path, job: dict) -> dict:
    if not job.get("request_file"):
        payload = job.get("request")
        if job.get("version", 1) >= 2:
            raise MoonError("图生图任务缺少冻结请求文件，已停止提交；请保留原任务记录。")
    else:
        directory = Path(path).resolve().parent
        request_path = (directory / job["request_file"]).resolve()
        try:
            request_path.relative_to(directory)
        except ValueError:
            raise MoonError("冻结请求文件必须位于原任务目录内。") from None
        try:
            with request_path.open("rb") as stream:
                raw = stream.read(MAX_REQUEST_BYTES + 1)
            if len(raw) > MAX_REQUEST_BYTES or hashlib.sha256(raw).hexdigest() != job.get("request_sha256"):
                raise MoonError("冻结请求文件已改变或过大，已停止提交。")
            payload = json.loads(raw)
        except (OSError, ValueError):
            raise MoonError("无法读取原图生图请求，已停止提交。") from None
    if not isinstance(payload, dict):
        raise MoonError("冻结请求格式无效。")
    encode_request(payload)
    return payload


def submit(client: Client, path: Path, job: dict) -> None:
    if job.get("status") == "rejected":
        raise MoonError("该请求已被明确拒绝；请先处理原错误，此任务不会自动重新提交。")
    if job.get("submit_attempts", 0) >= 2:
        raise MoonError("原请求已尝试提交和同键恢复各一次，但仍未取得任务 ID。请核查站点任务记录，不要自动创建新任务。")
    payload = request_for_job(path, job)
    validate_options(payload.get("model"), payload.get("size", "1:1"), payload.get("resolution"))
    update_job(path, job, status="submitting", submit_attempts=job.get("submit_attempts", 0) + 1)
    emit("submitting", job_file=str(path), idempotency_key=job["idempotency_key"])
    try:
        response = client.request("/images/generations", payload, job["idempotency_key"])
        rows = response.get("data")
        if not isinstance(rows, list) or len(rows) != 1 or not isinstance(rows[0], dict):
            raise MoonError("提交响应不符合异步任务协议；请核对 Base URL。")
        task_id = task_identifier(rows[0].get("task_id"))
    except MoonError as exc:
        definite = exc.status is not None and 400 <= exc.status < 500 and exc.status not in {408, 409, 425, 429}
        update_job(path, job, status="rejected" if definite else "submission_unknown", last_error=str(exc))
        raise
    update_job(path, job, task_id=task_id, status="pending", last_error=None)
    emit("accepted", job_file=str(path), task_id=task_id)


def completed_files(job: dict) -> list[str]:
    files = job.get("files", [])
    if job.get("status") != "completed" or not files:
        return []
    for entry in files:
        file_path = Path(entry["path"])
        if not file_path.is_file() or hashlib.sha256(file_path.read_bytes()).hexdigest() != entry["sha256"]:
            return []
    return [item["path"] for item in files]


def report_completed(path: Path, job: dict) -> None:
    files = [item["path"] for item in job["files"]]
    emit(
        "completed",
        job_file=str(path),
        task_id=job["task_id"],
        files=files,
        cost_usd=job.get("cost_usd"),
        credits_cost=job.get("credits_cost"),
    )


def save_images(client: Client, path: Path, job: dict, data: dict) -> int:
    result = data.get("result")
    images = result.get("images") if isinstance(result, dict) else None
    if not isinstance(images, list) or not images:
        raise MoonError("任务显示完成，但没有返回图片。")
    output_dir = Path(job["output_dir"])
    output_dir.mkdir(parents=True, exist_ok=True)
    files = []
    for index, item in enumerate(images):
        urls = item.get("url") if isinstance(item, dict) else None
        if isinstance(urls, str):
            urls = [urls]
        if not isinstance(urls, list) or not urls or not isinstance(urls[0], str):
            raise MoonError("任务结果没有有效的图片 URL。")
        raw, extension = client.download(urls[0])
        digest = hashlib.sha256(raw).hexdigest()
        destination = output_dir / f"zkee-{job['id']}-{index + 1}{extension}"
        if destination.exists() and hashlib.sha256(destination.read_bytes()).hexdigest() != digest:
            destination = output_dir / f"zkee-{job['id']}-{index + 1}-{uuid.uuid4().hex[:8]}{extension}"
        atomic_bytes(destination, raw)
        files.append({"path": str(destination.resolve()), "sha256": digest})
    update_job(
        path,
        job,
        status="completed",
        files=files,
        cost_usd=data.get("cost"),
        credits_cost=data.get("credits_cost"),
        last_error=None,
    )
    report_completed(path, job)
    return 0


def poll(client: Client, path: Path, job: dict, wait_seconds: float, interval: float = 5) -> int:
    deadline = time.monotonic() + wait_seconds
    previous = None
    refreshes = 0
    while True:
        remaining = max(1.0, deadline - time.monotonic())
        try:
            response = client.request("/tasks/" + task_identifier(job["task_id"]), timeout=min(client.timeout, remaining))
            data = response.get("data")
            if not isinstance(data, dict) or data.get("id") != job["task_id"]:
                raise MoonError("任务查询响应格式无效或任务 ID 不一致。")
            status_value = data.get("status")
            if status_value in {"failed", "cancelled", "canceled"}:
                detail = error_detail(data, client.key)
                update_job(path, job, status="failed", last_error=detail)
                raise MoonError("生图任务失败：" + detail)
            if status_value == "completed":
                try:
                    return save_images(client, path, job, data)
                except MoonError as exc:
                    if exc.status in {401, 403, 410} and refreshes < 1:
                        refreshes += 1
                        emit("refreshing_media", task_id=job["task_id"])
                        continue
                    raise
            if status_value not in ACTIVE:
                raise MoonError("任务返回未知状态：" + safe_message(status_value, client.key))
            progress = data.get("progress")
            update_job(path, job, status=status_value, progress=progress, last_error=None)
            current = (status_value, progress)
            if current != previous:
                emit("progress", job_file=str(path), task_id=job["task_id"], status=status_value, progress=progress)
                previous = current
        except MoonError as exc:
            retryable = exc.status in {408, 425, 429, 500, 502, 503, 504} or str(exc).startswith("网络请求未完成")
            if not retryable:
                raise
            update_job(path, job, last_error=str(exc))
            emit("poll_retry", task_id=job["task_id"], message=str(exc))
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            emit("pending", job_file=str(path), task_id=job["task_id"], status=job["status"])
            return 3
        time.sleep(min(interval, remaining))


def process_job(job_file: str | Path, wait_seconds: float) -> int:
    path = Path(job_file).resolve()
    with job_lock(path):
        job = read_json(path)
        if completed_files(job):
            report_completed(path, job)
            return 0
        if job.get("status") == "failed":
            raise MoonError("此任务已经失败；继续查询不会重新生成。" + str(job.get("last_error") or ""))
        base, key, _, _ = credentials()
        if base != job.get("base_url"):
            raise MoonError("当前配置 Base URL 与原任务不一致；请恢复原站点配置后继续此任务。")
        client = Client(base, key)
        if not job.get("task_id"):
            submit(client, path, job)
        return poll(client, path, job, wait_seconds)


def generate(args: argparse.Namespace) -> int:
    prompt = args.prompt if args.prompt is not None else Path(args.prompt_file).read_text(encoding="utf-8-sig")
    prompt = prompt.strip()
    if not prompt or len(prompt.encode("utf-8")) > MAX_PROMPT_BYTES:
        raise MoonError(f"提示词必须非空且不超过 {MAX_PROMPT_BYTES} 字节。")
    references = load_references(getattr(args, "references", None), getattr(args, "references_file", None))
    config = load_config()
    selected = validate_options(
        args.model or config.get("model", DEFAULTS["model"]),
        args.size or ("auto" if references else config.get("size", DEFAULTS["size"])),
        args.resolution or RESOLUTION,
    )
    payload = attach_references({**selected, "prompt": prompt, "n": 1}, references)
    request_body = encode_request(payload)

    base, key, _, _ = credentials(args.base_url)
    client = Client(base, key)
    client.check_model(payload["model"])

    request_id = time.strftime("%Y%m%d-%H%M%S") + "-" + uuid.uuid4().hex[:12]
    path = (state_home() / "jobs" / (request_id + ".json")).resolve()
    output_dir = Path(args.output_dir) if args.output_dir else state_home() / "outputs" / request_id
    output_dir = output_dir.resolve()
    output_dir.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryFile(dir=output_dir):
        pass

    job = {
        "version": 2 if references else 1,
        "id": request_id,
        "base_url": base,
        "request": {"model": payload["model"]} if references else payload,
        "operation": "edit" if references else "generation",
        "reference_count": len(references),
        "idempotency_key": "moon_" + uuid.uuid4().hex,
        "created_at": int(time.time()),
        "status": "created",
        "submit_attempts": 0,
        "output_dir": str(output_dir),
    }
    with job_lock(path):
        if references:
            request_file = "requests/" + request_id + ".json"
            atomic_bytes(path.parent / request_file, request_body)
            job.update(request_file=request_file, request_sha256=hashlib.sha256(request_body).hexdigest())
        save_json(path, job)
        submit(client, path, job)
        return poll(client, path, job, args.wait_seconds)


def configure(args: argparse.Namespace) -> int:
    config = load_config()
    base = args.base_url or env_base_url() or config.get("base_url") or DEFAULT_BASE
    if args.api_key is not None:
        key = args.api_key
    elif args.api_key_stdin:
        key = sys.stdin.read()
    elif args.from_env:
        key = env_api_key()
        if not key:
            raise MoonError("环境变量 ZKEE_API_KEY（或 MOON_IMAGE_API_KEY）尚未设置。")
    elif sys.stdin.isatty():
        key = getpass.getpass(f"Zkee API Key ({normalize_base(base)}): ")
    else:
        raise MoonError("请通过 --api-key、--api-key-stdin 或 --from-env 提供 API Key，或直接编辑配置文件。")

    saved = save_config(
        base,
        key,
        defaults={"model": args.model, "size": args.size},
    )
    emit(
        "configured",
        base_url=saved["base_url"],
        model=saved["model"],
        size=saved["size"],
        resolution=RESOLUTION,
        config_file=str(config_path()),
    )
    return 0


def status(args: argparse.Namespace) -> int:
    try:
        base, key, source, config = credentials()
    except CredentialsMissing as exc:
        emit(
            "unconfigured",
            message=str(exc),
            default_base_url=DEFAULT_BASE,
            config_file=str(config_path()),
        )
        return 1
    fields = {
        "base_url": base,
        "model": config.get("model", DEFAULTS["model"]),
        "size": config.get("size", DEFAULTS["size"]),
        "resolution": RESOLUTION,
        "supported_models": list(MODELS),
        "credential_source": source,
        "config_file": str(config_path()),
    }
    if args.check:
        Client(base, key).check_model(fields["model"])
    emit("ready" if args.check else "configured", **fields, model_visibility_checked=args.check)
    return 0


def list_jobs(args: argparse.Namespace) -> int:
    directory = state_home() / "jobs"
    paths = sorted(directory.glob("*.json"), reverse=True)[:args.limit] if directory.exists() else []
    for path in paths:
        job = read_json(path)
        emit(
            "job",
            job_file=str(path.resolve()),
            task_id=job.get("task_id"),
            status=job.get("status"),
            created_at=job.get("created_at"),
            model=job.get("request", {}).get("model"),
            operation=job.get("operation", "generation"),
            reference_count=job.get("reference_count", 0),
            files=[entry["path"] for entry in job.get("files", [])],
        )
    if not paths:
        emit("jobs", count=0)
    return 0


def wait_value(value: str) -> float:
    result = float(value)
    if not 0 <= result <= 50:
        raise argparse.ArgumentTypeError("wait-seconds 必须介于 0 和 50 之间。")
    return result


def fixed_resolution(value: str) -> str:
    if value != RESOLUTION:
        raise argparse.ArgumentTypeError("分辨率固定为 1k，不允许调整。" + RESOLUTION_NOTICE)
    return value


class ReferenceArgument(argparse.Action):
    def __call__(self, parser, namespace, value, option_string=None):
        references = list(getattr(namespace, self.dest, None) or [])
        references.append({"url" if option_string == "--image-url" else "path": value})
        setattr(namespace, self.dest, references)


def main() -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    if hasattr(sys.stderr, "reconfigure"):
        sys.stderr.reconfigure(encoding="utf-8")
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)

    cfg = commands.add_parser("configure", help="保存 API Key 与 Base URL 到本机配置文件")
    key_source = cfg.add_mutually_exclusive_group()
    key_source.add_argument("--api-key", help="要保存的 Zkee API Key")
    key_source.add_argument("--api-key-stdin", action="store_true", help="从标准输入读取 API Key（避免出现在命令行历史）")
    key_source.add_argument("--from-env", action="store_true", help="将环境变量 ZKEE_API_KEY 保存到配置文件")
    cfg.add_argument("--base-url", help=f"API 地址，默认 {DEFAULT_BASE}")
    cfg.add_argument("--model", choices=MODELS, help="默认生图模型")
    cfg.add_argument("--size", help="文生图默认宽高比，默认 1:1")
    cfg.set_defaults(handler=configure)

    chk = commands.add_parser("status", help="查看当前配置；--check 只读验证模型可见性")
    chk.add_argument("--check", action="store_true")
    chk.set_defaults(handler=status)

    gen = commands.add_parser("generate", help="生成图片（文生图或参考图生图）")
    prompt = gen.add_mutually_exclusive_group(required=True)
    prompt.add_argument("--prompt")
    prompt.add_argument("--prompt-file")
    gen.add_argument("--base-url")
    gen.add_argument("--model", choices=MODELS)
    gen.add_argument("--size")
    gen.add_argument("--resolution", type=fixed_resolution, metavar="1k", help="固定为 1k。" + RESOLUTION_NOTICE)
    gen.add_argument("--image", dest="references", action=ReferenceArgument, metavar="PATH", help="本地参考图，可重复传入")
    gen.add_argument("--image-url", dest="references", action=ReferenceArgument, metavar="URL", help="公网参考图 URL，可重复传入")
    gen.add_argument("--references-file", metavar="JSON_FILE", help="UTF-8 参考图路径/URL 数组 JSON 文件")
    gen.add_argument("--output-dir")
    gen.add_argument("--wait-seconds", type=wait_value, default=40)
    gen.set_defaults(handler=generate)

    res = commands.add_parser("resume", help="继续轮询未完成任务（不重复提交计费请求）")
    res.add_argument("--job", required=True)
    res.add_argument("--wait-seconds", type=wait_value, default=40)
    res.set_defaults(handler=lambda args: process_job(args.job, args.wait_seconds))

    jbs = commands.add_parser("jobs", help="列出最近任务")
    jbs.add_argument("--limit", type=int, choices=range(1, 101), default=10, metavar="1..100")
    jbs.set_defaults(handler=list_jobs)

    args = parser.parse_args()
    try:
        return args.handler(args)
    except CredentialsMissing as exc:
        emit(
            "configuration_required",
            message=str(exc),
            default_base_url=DEFAULT_BASE,
            config_file=str(config_path()),
        )
        return 1
    except MoonError as exc:
        emit("error", message=str(exc))
        return 1
    except KeyboardInterrupt:
        emit("interrupted", message="操作已中断；请运行 jobs 找到原任务并 resume，不要重复 generate。")
        return 130
    except (OSError, ValueError, KeyError, TypeError) as exc:
        emit("error", message=f"本地操作失败 ({type(exc).__name__})；已有任务可用 jobs 查找并恢复。")
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
