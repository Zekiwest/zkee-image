# Zkee Public Image API Contract

`scripts/moon_image.py` communicates with Zkee's asynchronous public image API using only Python's standard library. Do not substitute synchronous OpenAI `/v1/images/generations` payloads or switch providers.

## Submit Generation (`POST /v1/images/generations`)

```http
POST /v1/images/generations
Authorization: Bearer <API_KEY>
Content-Type: application/json
Idempotency-Key: moon_<RANDOM_UUID_HEX>

{"model":"gpt-image-2","prompt":"...","n":1,"size":"1:1","resolution":"1k"}
```

With reference images (1–15 items, public HTTP(S) URLs or `data:image/<png|jpeg|webp>;base64,...` data URIs, total UTF-8 JSON body <= 9,000,000 bytes):

```json
{
  "model": "gpt-image-2",
  "prompt": "turn this into watercolor",
  "n": 1,
  "size": "auto",
  "resolution": "1k",
  "image_urls": ["https://images.example.com/ref.png"]
}
```

Accepted response (HTTP 200/202):

```json
{"code": 200, "data": [{"status": "submitted", "task_id": "task_xxx"}]}
```

## Poll Task (`GET /v1/tasks/{task_id}`)

```json
{
  "code": 200,
  "data": {
    "id": "task_xxx",
    "status": "completed",
    "progress": 100,
    "cost": 0.15,
    "credits_cost": 75000,
    "result": {
      "images": [
        {"url": ["https://zkee.ai/v1/media/tasks/task_xxx/0?expires=...&signature=..."]}
      ]
    }
  }
}
```

- Task statuses: `submitted`, `pending`, `processing`, `queued`, `running`, `completed`, `failed`, `cancelled`.
- Signed media download URLs are requested **without** forwarding the `Authorization` header and verified against PNG/JPEG/WebP magic bytes. If a signed URL expires (401/403/410), polling the task refreshes it.
- Supported models: `gpt-image-2`, `gpt-image-2.5-ext-flare`, `gpt-image-2.5-ext-sunburst`.
- Resolution is strictly fixed to `"1k"`. Reminder for any other resolution request: `若使用其余分辨率请上zkee网站使用无限画布产品完成`.
- Prompts are limited to 4,000 UTF-8 bytes; no `quality` or `mask` fields are sent.
- Runner exit codes: `0` completed/ok, `1` error or unconfigured, `3` still pending (continue with `resume --job JOB_FILE`), `130` interrupted.
