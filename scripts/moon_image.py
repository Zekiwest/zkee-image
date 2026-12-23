#!/usr/bin/env python3
"""Zkee asynchronous text/reference-image generation with bounded previews."""

from __future__ import annotations

import argparse
import base64
import contextlib
import ctypes
import getpass
import hashlib
import http.client
import ipaddress
import json
import os
from pathlib import Path
import re
import socket
import sys
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid

import desktop
import image_media as media
import image_options as options

DEFAULT_BASE = options.DEFAULT_BASE
DEFAULTS = options.DEFAULTS
MAX_IMAGE_BYTES = 64 * 1024 * 1024
MAX_JSON_BYTES = 4 * 1024 * 1024
MAX_PROMPT_BYTES = 4000
ACTIVE = {"submitted", "pending", "processing", "queued", "running"}


class MoonError(Exception):
    def __init__(self, message, status=None):
        super().__init__(message)
        self.status = status


class CredentialsMissing(MoonError):
    pass


class SetupCancelled(MoonError):
    pass


def codex_home():
    return Path(os.environ.get("CODEX_HOME", Path.home() / ".codex"))


def state_home():
    return Path(os.environ.get("MOON_IMAGE_HOME", codex_home() / "moon-image"))


def emit(event, **fields):
    print(json.dumps({"event": event, **fields}, ensure_ascii=False), flush=True)


def atomic_bytes(path, contents):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temporary = tempfile.mkstemp(prefix=".moon-", dir=path.parent)
    try:
        with os.fdopen(fd, "wb") as stream:
            stream.write(contents)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


def save_json(path, data):
    atomic_bytes(path, (json.dumps(data, ensure_ascii=False, indent=2) + "\n").encode("utf-8"))


def read_json(path):
    try:
        value = json.loads(Path(path).read_text(encoding="utf-8-sig"))
    except (OSError, ValueError) as exc:
        raise MoonError(f"无法读取 JSON 文件：{Path(path)} ({type(exc).__name__})") from None
    if not isinstance(value, dict):
        raise MoonError(f"JSON 文件必须是对象：{Path(path)}")
    return value


def is_loopback(host):
    if host == "localhost":
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def normalize_base(value):
    parsed = urllib.parse.urlsplit(value.strip().rstrip("/"))
    if (parsed.scheme not in {"https", "http"} or not parsed.hostname
            or parsed.username is not None or parsed.password is not None
            or parsed.query or parsed.fragment):
        raise MoonError("Base URL 必须是没有凭据、查询参数或片段的 HTTPS 地址。")
    if parsed.scheme != "https" and not is_loopback(parsed.hostname):
        raise MoonError("远程 API 必须使用 HTTPS；HTTP 仅用于本机模拟测试。")
    if parsed.path not in {"", "/v1"}:
        raise MoonError("Base URL 应为站点地址或以 /v1 结尾，且只含一个 /v1。")
    try:
        parsed.port
    except ValueError:
        raise MoonError("Base URL 端口无效。") from None
    return urllib.parse.urlunsplit((parsed.scheme, parsed.netloc.lower(), "/v1", "", ""))


def validate_key(key):
    key = key.strip()
    if not key or any(char.isspace() for char in key) or not key.isascii():
        raise MoonError("请填写有效的 API Key，不包含 Bearer 前缀或空白字符。")
    return key


def dpapi(data, endpoint, decrypt=False):
    if os.name != "nt":
        raise MoonError("此密钥属于 Windows 账户，请在本机重新配置。")
    from ctypes import wintypes

    class Blob(ctypes.Structure):
        _fields_ = [("size", wintypes.DWORD), ("data", ctypes.POINTER(ctypes.c_ubyte))]

    def blob(value):
        buffer = (ctypes.c_ubyte * len(value)).from_buffer_copy(value)
        return Blob(len(value), buffer), buffer

    source, source_buffer = blob(data)
    entropy, entropy_buffer = blob(("moon-image:" + endpoint).encode("utf-8"))
    output = Blob()
    crypt32 = ctypes.WinDLL("crypt32", use_last_error=True)
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.LocalFree.argtypes = [ctypes.c_void_p]
    kernel32.LocalFree.restype = ctypes.c_void_p
    if decrypt:
        function = crypt32.CryptUnprotectData
        function.argtypes = [ctypes.POINTER(Blob), ctypes.c_void_p, ctypes.POINTER(Blob),
                             ctypes.c_void_p, ctypes.c_void_p, wintypes.DWORD, ctypes.POINTER(Blob)]
        description = None
    else:
        function = crypt32.CryptProtectData
        function.argtypes = [ctypes.POINTER(Blob), wintypes.LPCWSTR, ctypes.POINTER(Blob),
                             ctypes.c_void_p, ctypes.c_void_p, wintypes.DWORD, ctypes.POINTER(Blob)]
        description = "Moon image API Key"
    function.restype = wintypes.BOOL
    if not function(ctypes.byref(source), description, ctypes.byref(entropy),
                    None, None, 1, ctypes.byref(output)):
        raise MoonError("无法加密或解密 Key；请在当前 Windows 用户下重新配置。")
    try:
        return ctypes.string_at(output.data, output.size)
    finally:
        kernel32.LocalFree(ctypes.cast(output.data, ctypes.c_void_p))


def load_config():
    path = state_home() / "config.json"
    return read_json(path) if path.exists() else {}


def validate_options(model, size, resolution):
    if model not in options.MODELS:
        raise MoonError("请选择支持的模型：" + "、".join(options.MODELS))
    if not isinstance(size, str) or (size != "auto" and not re.fullmatch(r"[1-9][0-9]?:[1-9][0-9]?", size)):
        raise MoonError("size 是长宽比，例如 1:1、16:9 或 auto。")
    if resolution != options.RESOLUTION:
        raise MoonError("分辨率固定为 1k，不允许调整。" + options.RESOLUTION_NOTICE)
    return {"model": model, "size": size, "resolution": options.RESOLUTION}


def key_account(base):
    return hashlib.sha256(f"{state_home().resolve()}\n{base}".encode()).hexdigest()


def save_config(base, key, group="", defaults=None):
    base, key = normalize_base(base), validate_key(key)
    previous = load_config()
    selected = {name: previous.get(name, value) for name, value in DEFAULTS.items()}
    selected["resolution"] = options.RESOLUTION
    selected.update(defaults or {})
    selected = validate_options(**selected)
    config = {"version": 1, "base_url": base, **selected, "group_label": group.strip()}
    if sys.platform == "win32":
        config["protected_api_key"] = base64.b64encode(dpapi(key.encode(), base)).decode("ascii")
    else:
        desktop.system_key(key_account(base), key)
        config["credential_store"] = "system-keyring"
    save_json(state_home() / "config.json", config)
    return config


def credentials(base_override=None):
    config = load_config()
    base = normalize_base(base_override or os.environ.get("MOON_IMAGE_BASE_URL")
                          or config.get("base_url") or DEFAULT_BASE)
    key = os.environ.get("MOON_IMAGE_API_KEY", "").strip()
    source = "environment"
    if not key and (config.get("protected_api_key") or config.get("credential_store") == "system-keyring"):
        saved_base = normalize_base(config.get("base_url", DEFAULT_BASE))
        if base != saved_base:
            raise MoonError("地址已改变。请配置该地址的 Key，或同时设置 MOON_IMAGE_API_KEY；不会转发原地址的 Key。")
        if config.get("credential_store") == "system-keyring":
            key = desktop.system_key(key_account(base))
            source = "system-keyring"
        else:
            try:
                encrypted = base64.b64decode(config["protected_api_key"], validate=True)
                key = dpapi(encrypted, saved_base, decrypt=True).decode("utf-8")
            except (ValueError, UnicodeError):
                raise MoonError("加密配置无效，请重新配置。") from None
            source = "windows-dpapi"
    if not key:
        raise CredentialsMissing("尚未配置 API Key。首次安装可运行 onboard；首次生图也会打开本机配置窗口。")
    return base, validate_key(key), source, config


def generation_credentials(base_override=None, allow_setup=True):
    """Only a requested generation may initiate first-use credential entry."""
    try:
        return credentials(base_override)
    except CredentialsMissing:
        if not allow_setup:
            raise
    emit_parameters(base=base_override, phase="before_configuration")
    emit("configuration_required", message="首次使用 zkee-image，请在本机密码窗口填写 Key；保存后自动继续本次生图。",
         privacy_notice=options.PRIVACY_NOTICE)
    setup_args = argparse.Namespace(
        base_url=base_override or os.environ.get("MOON_IMAGE_BASE_URL"),
        group=None, continue_generation=True,
    )
    if configure_gui(setup_args) != 0:
        raise SetupCancelled("已取消首次配置，本次生图未提交。")
    return credentials(base_override)


def safe_message(value, key=""):
    message = str(value)
    if key:
        message = message.replace(key, "[REDACTED]")
    message = re.sub(r"(?i)Bearer\s+\S+", "Bearer [REDACTED]", message)
    message = re.sub(r"\bsk-[A-Za-z0-9_-]+", "[REDACTED]", message)
    message = re.sub(r"(?i)data:image/[a-z0-9.+-]+;base64,[a-z0-9+/=]+", "[image data omitted]", message)
    message = re.sub(r"https?://[^\s\"<>]+", "[URL omitted]", message)
    return re.sub(r"[\x00-\x1f\x7f]", " ", message)[:400]


def error_detail(data, key):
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
    def __init__(self, base, key, timeout=25):
        self.base = normalize_base(base)
        self.key = validate_key(key)
        self.timeout = timeout
        self.opener = urllib.request.build_opener(NoRedirect())

    def request(self, route, payload=None, idempotency_key=None, timeout=None):
        if not route.startswith("/") or route.startswith("//"):
            raise MoonError("无效 API 路径。")
        headers = {"Authorization": "Bearer " + self.key, "Accept": "application/json",
                   "User-Agent": "zkee-image-skill/1.1"}
        body = None
        if payload is not None:
            headers["Content-Type"] = "application/json"
            body = media.encode_request(payload)
        if idempotency_key:
            headers["Idempotency-Key"] = idempotency_key
        request = urllib.request.Request(self.base + route, data=body, headers=headers)
        try:
            with self.opener.open(request, timeout=timeout or self.timeout) as response:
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
            raise MoonError("API 响应不是 JSON；请确认地址及部署版本。") from None
        if not isinstance(data, dict):
            raise MoonError("API 响应格式无效。")
        if data.get("error") or data.get("success") is False:
            raise MoonError(error_detail(data, self.key))
        if "code" in data and data["code"] not in (200, 202, True):
            raise MoonError(error_detail(data, self.key))
        return data

    def check_model(self, model):
        data = self.request("/models")
        models = data.get("data")
        if not isinstance(models, list):
            raise MoonError("/models 未返回标准模型列表，请核对部署版本。")
        if model not in {item.get("id") for item in models if isinstance(item, dict)}:
            raise MoonError(f"当前 Key 看不到模型 {model}；请检查分组、模型权限和公共图片 API 的开放配置。")

    def download(self, url):
        url = urllib.parse.urljoin(self.base + "/", url)
        parsed = urllib.parse.urlsplit(url)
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
        # Signed media is intentionally requested without Authorization, even on the same host.
        request = urllib.request.Request(url, headers={"Accept": "image/png,image/jpeg,image/webp",
                                                       "User-Agent": "zkee-image-skill/1.1"})
        try:
            with self.opener.open(request, timeout=self.timeout) as response:
                mime = response.headers.get_content_type()
                raw = response.read(MAX_IMAGE_BYTES + 1)
        except urllib.error.HTTPError as exc:
            raise MoonError(f"图片下载失败，HTTP {exc.code}；保留任务并重新查询可刷新签名地址。", exc.code) from None
        except (urllib.error.URLError, TimeoutError, OSError, http.client.HTTPException) as exc:
            raise MoonError(f"图片下载未完成 ({type(exc).__name__})；可继续原任务。") from None
        if len(raw) > MAX_IMAGE_BYTES:
            raise MoonError("结果图片超过 64 MiB，已停止下载。")
        if raw.startswith(b"\x89PNG\r\n\x1a\n"):
            extension, expected_mime = ".png", "image/png"
        elif raw.startswith(b"\xff\xd8\xff"):
            extension, expected_mime = ".jpg", "image/jpeg"
        elif raw[:4] == b"RIFF" and raw[8:12] == b"WEBP":
            extension, expected_mime = ".webp", "image/webp"
        else:
            raise MoonError("下载内容不是支持的 PNG/JPEG/WebP 图片。")
        if mime not in {expected_mime, "application/octet-stream"}:
            raise MoonError("图片响应类型与文件内容不一致。")
        return raw, extension


@contextlib.contextmanager
def job_lock(job_path):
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


def task_identifier(value):
    if not isinstance(value, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,200}", value):
        raise MoonError("API 未返回有效的任务 ID；保留原请求记录用于恢复。")
    return value


def update_job(path, job, **fields):
    job.update(fields)
    job["updated_at"] = int(time.time())
    save_json(path, job)


def request_for_job(path, job):
    if not job.get("request_file"):
        payload = job["request"]
        if job.get("version", 1) >= 2:
            raise MoonError("图生图任务缺少冻结请求文件，已停止提交；请保留原任务记录。")
    else:
        directory = Path(path).resolve().parent
        request_path = (directory / job["request_file"]).resolve()
        if not request_path.is_relative_to(directory):
            raise MoonError("冻结请求文件必须位于原任务目录内。")
        try:
            with request_path.open("rb") as stream:
                raw = stream.read(media.MAX_REQUEST_BYTES + 1)
            if len(raw) > media.MAX_REQUEST_BYTES or hashlib.sha256(raw).hexdigest() != job.get("request_sha256"):
                raise MoonError("冻结请求文件已改变或过大，已停止提交；不要修改原参考图请求。")
            payload = json.loads(raw)
        except (OSError, ValueError):
            raise MoonError("无法读取原图生图请求，已停止提交；请保留原任务记录。") from None
    if not isinstance(payload, dict):
        raise MoonError("冻结请求格式无效。")
    media.encode_request(payload)
    return payload


def submit(client, path, job):
    if job.get("status") == "rejected":
        raise MoonError("该请求已被明确拒绝；请先处理原错误。此任务不会自动重新提交。")
    if job.get("submit_attempts", 0) >= 2:
        raise MoonError("原请求已尝试提交和同键恢复各一次，但仍未取得任务 ID。请核查站点任务记录；不要自动创建新任务。")
    payload = request_for_job(path, job)
    validate_options(payload.get("model"), payload.get("size", "1:1"), payload.get("resolution"))
    update_job(path, job, status="submitting", submit_attempts=job.get("submit_attempts", 0) + 1)
    emit("submitting", job_file=str(path), idempotency_key=job["idempotency_key"])
    try:
        response = client.request("/images/generations", payload, job["idempotency_key"])
        rows = response.get("data")
        if not isinstance(rows, list) or len(rows) != 1 or not isinstance(rows[0], dict):
            raise MoonError("提交响应不符合 Moon 异步任务协议；请核对站点部署版本。")
        task_id = task_identifier(rows[0].get("task_id"))
    except MoonError as exc:
        definite = exc.status is not None and 400 <= exc.status < 500 and exc.status not in {408, 409, 425, 429}
        update_job(path, job, status="rejected" if definite else "submission_unknown", last_error=str(exc))
        raise
    update_job(path, job, task_id=task_id, status="pending", last_error=None)
    emit("accepted", job_file=str(path), task_id=task_id)


def completed_files(job):
    files = job.get("files", [])
    if job.get("status") != "completed" or not files:
        return []
    for entry in files:
        path = Path(entry["path"])
        if not path.is_file() or hashlib.sha256(path.read_bytes()).hexdigest() != entry["sha256"]:
            return []
    return [item["path"] for item in files]


def ensure_previews(path, job):
    previews, changed = [], False
    for entry in job["files"]:
        existing = Path(entry["preview_path"]) if entry.get("preview_path") else None
        try:
            if (existing and existing.is_file() and existing.stat().st_size <= media.MAX_PREVIEW_BYTES
                    and hashlib.sha256(existing.read_bytes()).hexdigest() == entry.get("preview_sha256")):
                previews.append(str(existing))
                continue
            original = Path(entry["path"])
            raw = media.read_source(original)
            preview = media.make_preview(raw)
            digest = hashlib.sha256(preview).hexdigest()
            destination = original.with_name(original.stem + "-preview.jpg")
            if destination.exists() and hashlib.sha256(destination.read_bytes()).hexdigest() != digest:
                destination = original.with_name(original.stem + "-preview-" + uuid.uuid4().hex[:8] + ".jpg")
            atomic_bytes(destination, preview)
            entry.update(preview_path=str(destination.resolve()), preview_sha256=digest, preview_bytes=len(preview))
            previews.append(entry["preview_path"])
            changed = True
        except (media.MediaError, OSError) as exc:
            emit("preview_unavailable", message=safe_message(exc), file=entry["path"])
    if changed:
        update_job(path, job, files=job["files"])
    return previews


def report_completed(path, job):
    previews = ensure_previews(path, job)
    emit("completed", job_file=str(path), task_id=job["task_id"],
         files=[item["path"] for item in job["files"]],
         previews=previews,
         cost_usd=job.get("cost_usd"), credits_cost=job.get("credits_cost"))


def save_images(client, path, job, data):
    result = data.get("result")
    images = result.get("images") if isinstance(result, dict) else None
    if not isinstance(images, list) or not images:
        raise MoonError("任务显示完成，但没有图片；请保留任务记录并检查站点交付状态。")
    output_dir = Path(job["output_dir"])
    files = []
    for index, item in enumerate(images):
        urls = item.get("url") if isinstance(item, dict) else None
        if isinstance(urls, str):
            urls = [urls]
        if not isinstance(urls, list) or not urls or not isinstance(urls[0], str):
            raise MoonError("任务结果没有有效的图片 URL。")
        raw, extension = client.download(urls[0])
        digest = hashlib.sha256(raw).hexdigest()
        filename = f"moon-{job['id']}-{index + 1}{extension}"
        destination = output_dir / filename
        if destination.exists() and hashlib.sha256(destination.read_bytes()).hexdigest() != digest:
            destination = output_dir / f"moon-{job['id']}-{index + 1}-{uuid.uuid4().hex[:8]}{extension}"
        atomic_bytes(destination, raw)
        files.append({"path": str(destination.resolve()), "sha256": digest})
    update_job(path, job, status="completed", files=files, cost_usd=data.get("cost"),
               credits_cost=data.get("credits_cost"), last_error=None)
    report_completed(path, job)
    return 0


def poll(client, path, job, wait_seconds, interval=5):
    deadline = time.monotonic() + wait_seconds
    previous = None
    refreshes = 0
    while True:
        remaining = max(1.0, deadline - time.monotonic())
        try:
            response = client.request("/tasks/" + task_identifier(job["task_id"]), timeout=min(client.timeout, remaining))
            data = response.get("data")
            if not isinstance(data, dict):
                raise MoonError("任务查询响应格式无效。")
            if data.get("id") != job["task_id"]:
                raise MoonError("查询结果的任务 ID 与请求不一致。")
            status = data.get("status")
            if status in {"failed", "cancelled", "canceled"}:
                detail = error_detail(data, client.key)
                update_job(path, job, status="failed", last_error=detail)
                raise MoonError("生图任务失败：" + detail + " 退款状态请在站点查看。")
            if status == "completed":
                try:
                    return save_images(client, path, job, data)
                except MoonError as exc:
                    if exc.status in {401, 403, 410} and refreshes < 1:
                        refreshes += 1
                        emit("refreshing_media", task_id=job["task_id"])
                        continue
                    raise
            if status not in ACTIVE:
                raise MoonError("任务返回未知状态：" + safe_message(status, client.key))
            progress = data.get("progress")
            update_job(path, job, status=status, progress=progress, last_error=None)
            current = (status, progress)
            if current != previous:
                emit("progress", job_file=str(path), task_id=job["task_id"], status=status, progress=progress)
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


def process_job(path, wait_seconds):
    path = Path(path).resolve()
    with job_lock(path):
        job = read_json(path)
        if completed_files(job):
            report_completed(path, job)
            return 0
        if job.get("status") == "failed":
            raise MoonError("此任务已经失败；继续查询不会重新生成。" + job.get("last_error", ""))
        base, key, _, _ = credentials()
        if base != job.get("base_url"):
            raise MoonError("当前配置地址与原任务不一致；请恢复原站点配置后继续此任务。")
        client = Client(base, key)
        if not job.get("task_id"):
            submit(client, path, job)
        return poll(client, path, job, wait_seconds)


def generate(args):
    prompt = args.prompt if args.prompt is not None else Path(args.prompt_file).read_text(encoding="utf-8-sig")
    prompt = prompt.strip()
    if not prompt or len(prompt.encode("utf-8")) > MAX_PROMPT_BYTES:
        raise MoonError(f"提示词必须非空且不超过 {MAX_PROMPT_BYTES} 字节。")
    references = media.load_references(getattr(args, "references", None), getattr(args, "references_file", None))
    media.require_pillow()
    config = load_config()

    def selected_defaults(saved):
        return validate_options(
            args.model or saved.get("model", DEFAULTS["model"]),
            args.size or ("auto" if references else saved.get("size", DEFAULTS["size"])),
            args.resolution or options.RESOLUTION,
        )

    payload = {**selected_defaults(config), "prompt": prompt, "n": 1}
    payload, reference_summary = media.attach_references(payload, references)
    media.encode_request(payload)  # Validate input before opening first-use setup.
    base, key, _, config = generation_credentials(args.base_url, allow_setup=not getattr(args, "no_setup", False))
    payload.update(selected_defaults(config))  # Include choices made in the first-use window.
    request_body = media.encode_request(payload)
    marker = state_home() / "onboarding.json"
    if not marker.exists() or read_json(marker).get("version") != options.ONBOARDING_VERSION:
        emit_parameters(base=base, config=config, phase="first_use", remember=True)
    client = Client(base, key)
    client.check_model(payload["model"])
    request_id = time.strftime("%Y%m%d-%H%M%S") + "-" + uuid.uuid4().hex[:12]
    path = (state_home() / "jobs" / (request_id + ".json")).resolve()
    output_dir = Path(args.output_dir) if args.output_dir else codex_home() / "generated_images" / "moon" / request_id
    # Check the output directory before any charge-bearing request.
    output_dir = output_dir.resolve()
    output_dir.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryFile(dir=output_dir):
        pass
    job = {"version": 2 if references else 1, "id": request_id, "base_url": base,
           "request": {"model": payload["model"]} if references else payload,
           "operation": "edit" if references else "generation", "reference_count": len(references),
           "idempotency_key": "moon_" + uuid.uuid4().hex, "created_at": int(time.time()),
           "status": "created", "submit_attempts": 0, "output_dir": str(output_dir)}
    with job_lock(path):
        if references:
            # Freeze large reference payloads once; polling only rewrites the small job journal.
            request_file = "requests/" + request_id + ".json"
            atomic_bytes(path.parent / request_file, request_body)
            job.update(request_file=request_file, request_sha256=hashlib.sha256(request_body).hexdigest())
        save_json(path, job)
        if references:
            emit("references_prepared", **reference_summary, request_bytes=len(request_body), job_file=str(path))
        submit(client, path, job)
        return poll(client, path, job, args.wait_seconds)


def status(args):
    try:
        base, key, source, config = credentials()
    except MoonError as exc:
        emit("unconfigured", message=str(exc), config_file=str(state_home() / "config.json"))
        return 1
    fields = {"base_url": base, "model": config.get("model", DEFAULTS["model"]),
              "size": config.get("size", DEFAULTS["size"]),
              "resolution": options.RESOLUTION,
              "supported_models": list(options.MODELS),
              "group_label": config.get("group_label", ""), "credential_source": source,
              "config_file": str(state_home() / "config.json")}
    if args.check:
        Client(base, key).check_model(fields["model"])
    emit("ready" if args.check else "configured", **fields,
         model_visibility_checked=args.check, group_verified=False)
    return 0


def configure_gui(args):
    if hasattr(args, "continue_generation") or sys.platform == "darwin":
        config = load_config()
        base = normalize_base(args.base_url or config.get("base_url") or DEFAULT_BASE)
        key = desktop.ask_key(base)
        if key is None:
            return 1
        save_config(base, key, args.group if args.group is not None else config.get("group_label", ""))
        configuration_saved()
        return 0
    try:
        import tkinter
        from setup_gui import run
    except ImportError:
        raise MoonError("Python 未安装 Tkinter；请在自己的终端运行 configure，使用隐藏输入。") from None
    try:
        result = run(args, load_config, save_config, DEFAULT_BASE, normalize_base)
    except tkinter.TclError:
        raise MoonError("无法打开配置窗口；请在自己的终端运行 configure，使用隐藏输入。") from None
    if result == 0:
        configuration_saved()
    return result


def emit_parameters(base=None, config=None, phase="parameters", remember=False):
    config = load_config() if config is None else config
    base = normalize_base(base or os.environ.get("MOON_IMAGE_BASE_URL") or config.get("base_url") or DEFAULT_BASE)
    emit("parameters", phase=phase,
         markdown=options.markdown(base, config, state_home() / "config.json"))
    if remember:
        save_json(state_home() / "onboarding.json", {"version": options.ONBOARDING_VERSION})


def configuration_saved():
    config = load_config()
    emit("configured", base_url=config["base_url"], config_file=str(state_home() / "config.json"),
         credential_storage=config.get("credential_store", "windows-dpapi"), model_visibility_checked=False)
    emit_parameters(base=config["base_url"], config=config, phase="after_configuration", remember=True)


def parameters(args):
    config = load_config()
    base = normalize_base(os.environ.get("MOON_IMAGE_BASE_URL") or config.get("base_url") or DEFAULT_BASE)
    print(options.markdown(base, config, state_home() / "config.json"), flush=True)
    return 0


def onboard(args):
    """Installation entry point: configure once, without submitting an image."""
    try:
        base, _, _, config = credentials()
    except CredentialsMissing:
        emit_parameters(phase="before_configuration")
        emit("configuration_required", message="请在本机密码窗口填写 API Key。", privacy_notice=options.PRIVACY_NOTICE)
        setup_args = argparse.Namespace(base_url=os.environ.get("MOON_IMAGE_BASE_URL") or None, group=None,
                                        continue_generation=False)
        if configure_gui(setup_args) != 0:
            raise SetupCancelled("已取消配置，未保存密钥，也未提交生图。")
        return 0
    emit("configured", base_url=base, config_file=str(state_home() / "config.json"),
         model_visibility_checked=False)
    emit_parameters(base=base, config=config, phase="already_configured", remember=True)
    return 0


def configure(args):
    emit_parameters(base=args.base_url, phase="before_configuration")
    if args.gui:
        if configure_gui(args) != 0:
            raise SetupCancelled("已取消配置，未修改密钥。")
        return 0
    config = load_config()
    base = args.base_url or os.environ.get("MOON_IMAGE_BASE_URL") or config.get("base_url") or DEFAULT_BASE
    if args.from_env:
        key = os.environ.get("MOON_IMAGE_API_KEY", "")
        if not key:
            raise MoonError("MOON_IMAGE_API_KEY 环境变量尚未设置。")
    else:
        if not sys.stdin.isatty():
            raise MoonError("请在自己的终端运行 configure 以隐藏输入 Key，或运行 configure --gui。")
        print(options.PRIVACY_NOTICE, flush=True)
        key = getpass.getpass("Zkee API Key（输入隐藏）: ")
    save_config(base, key, args.group if args.group is not None else config.get("group_label", ""))
    configuration_saved()
    return 0


def list_jobs(args):
    directory = state_home() / "jobs"
    paths = sorted(directory.glob("*.json"), reverse=True)[:args.limit] if directory.exists() else []
    for path in paths:
        job = read_json(path)
        emit("job", job_file=str(path.resolve()), task_id=job.get("task_id"), status=job.get("status"),
             created_at=job.get("created_at"), model=job.get("request", {}).get("model"),
             operation=job.get("operation", "generation"), reference_count=job.get("reference_count", 0),
             files=[entry["path"] for entry in job.get("files", [])])
    if not paths:
        emit("jobs", count=0)
    return 0


def wait_value(value):
    result = float(value)
    if not 0 <= result <= 50:
        raise argparse.ArgumentTypeError("wait-seconds 必须介于 0 和 50 之间。")
    return result


def fixed_resolution(value):
    if value != options.RESOLUTION:
        raise argparse.ArgumentTypeError("分辨率固定为 1k，不允许调整。" + options.RESOLUTION_NOTICE)
    return value


class ReferenceArgument(argparse.Action):
    def __call__(self, parser, namespace, value, option_string=None):
        references = list(getattr(namespace, self.dest, None) or [])
        references.append({"url" if option_string == "--image-url" else "path": value})
        setattr(namespace, self.dest, references)


def main():
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    if hasattr(sys.stderr, "reconfigure"):
        sys.stderr.reconfigure(encoding="utf-8")
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    setup = commands.add_parser("onboard", help="首次安装时配置密钥；已配置则展示参数，不生成图片")
    setup.set_defaults(handler=onboard)
    summary = commands.add_parser("parameters", help="以 Markdown 展示模型、比例和本机配置说明")
    summary.set_defaults(handler=parameters)
    config = commands.add_parser("configure", help="使用系统凭据保护保存 Key")
    config.add_argument("--gui", action="store_true")
    config.add_argument("--from-env", action="store_true")
    config.add_argument("--base-url")
    config.add_argument("--group", help="可选分组备注，不改变 Key 的服务端分组")
    config.set_defaults(handler=configure)
    check = commands.add_parser("status", help="显示安全配置概要；--check 只读验证模型")
    check.add_argument("--check", action="store_true")
    check.set_defaults(handler=status)
    create = commands.add_parser("generate", help="创建一张新图片（可能产生费用）")
    prompt = create.add_mutually_exclusive_group(required=True)
    prompt.add_argument("--prompt")
    prompt.add_argument("--prompt-file")
    create.add_argument("--base-url")
    create.add_argument("--model", choices=options.MODELS)
    create.add_argument("--size")
    create.add_argument("--resolution", type=fixed_resolution, metavar="1k",
                        help="固定为 1k，不可调整。" + options.RESOLUTION_NOTICE)
    create.add_argument("--image", dest="references", action=ReferenceArgument, metavar="PATH", help="本地参考图，可重复传入")
    create.add_argument("--image-url", dest="references", action=ReferenceArgument, metavar="URL", help="公网参考图地址，可重复传入")
    create.add_argument("--references-file", metavar="JSON_FILE", help="UTF-8 参考图路径/URL 数组，保留图片顺序")
    create.add_argument("--output-dir")
    create.add_argument("--wait-seconds", type=wait_value, default=40)
    create.add_argument("--no-setup", action="store_true", help="自动化调用：缺少 Key 时返回错误，不打开首次配置窗口")
    create.set_defaults(handler=generate)
    resume = commands.add_parser("resume", help="继续原任务，保留原请求与幂等键")
    resume.add_argument("--job", required=True)
    resume.add_argument("--wait-seconds", type=wait_value, default=40)
    resume.set_defaults(handler=lambda args: process_job(args.job, args.wait_seconds))
    jobs = commands.add_parser("jobs", help="列出最近任务，不显示提示词或凭据")
    jobs.add_argument("--limit", type=int, choices=range(1, 101), default=10, metavar="1..100")
    jobs.set_defaults(handler=list_jobs)
    args = parser.parse_args()
    try:
        return args.handler(args)
    except SetupCancelled as exc:
        emit("cancelled", message=str(exc))
        return 2
    except (MoonError, media.MediaError, desktop.DesktopError) as exc:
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
