---
name: zkee-image
description: "Generate or transform images via Zkee image API (gpt-image-2, gpt-image-2.5-ext-flare, gpt-image-2.5-ext-sunburst) with adjustable aspect ratios and fixed 1k resolution using text or reference images. Zero third-party dependencies, cross-platform config via api_key and base_url. Trigger for Zkee 生图、zkee-image、站外生图 or $zkee-image."
---

# zkee-image

Cross-platform Zkee image generation skill powered by a zero-dependency Python 3 standard-library script (`scripts/moon_image.py`). Works identically on macOS, Windows, and Linux without virtual environments, GUI popups, or OS keychains.

- **Default Base URL**: `https://zkee.ai/v1`
- **Models**: `gpt-image-2` (default), `gpt-image-2.5-ext-flare`, `gpt-image-2.5-ext-sunburst`. Never silently switch models if the selected model is unavailable to the user's Key.
- **Aspect ratios (`--size`)**: Text-to-image defaults to `1:1`; reference-image generation defaults to `auto`. Explicit ratios use `W:H` format (e.g. `1:1`, `16:9`, `9:16`, `4:3`, `3:4`, `3:2`, `2:3`, `21:9`, `auto`), not pixel dimensions. Never send a `quality` parameter.
- **Fixed `1k` resolution**: Resolution is fixed to `1k`. Do not submit `2k`/`4k` or offer resolution changes. Whenever explaining resolution or responding to any request to change/upscale resolution, always include this exact reminder:
  **若使用其余分辨率请上zkee网站使用无限画布产品完成**
  Do not silently generate a `1k` substitute when the user explicitly asked for another resolution.

Resolve `RUNNER` as `scripts/moon_image.py` relative to this skill's directory. Run it with `python3` (or `python` / `py -3` on Windows).

## Configuration (`api_key` + `base_url`)

Configuration is stored in `~/.zkee-image/config.json` (override directory with `ZKEE_IMAGE_HOME`), or provided via environment variables `ZKEE_API_KEY` and `ZKEE_BASE_URL`.

1. Check local configuration (read-only, never charges):
   ```bash
   python3 RUNNER status
   ```
   Add `--check` only when the user explicitly asks to verify connection/model visibility (`GET /v1/models`).
2. When installing this skill or when `status` / `generate` returns `unconfigured` or `configuration_required`:
   - Ask the user for their **Zkee API Key** (created at `https://zkee.ai/keys`) and confirm whether to use the default **Base URL** `https://zkee.ai/v1` or a custom URL.
   - Once provided, save it via stdin (avoids exposing the Key in process arguments):
     ```bash
     printf '%s' 'USER_API_KEY' | python3 RUNNER configure --base-url "https://zkee.ai/v1" --api-key-stdin
     ```
     Or tell the user they can edit `~/.zkee-image/config.json` directly:
     ```json
     {
       "base_url": "https://zkee.ai/v1",
       "api_key": "sk-..."
     }
     ```
   - Never print the full API Key back in outputs or logs.

## Generate and display

A user request to generate an image authorizes that generation. Mere installation or `status` checks never submit a generation task.

1. Write the prompt to a temporary UTF-8 text file so quotes, backticks, `$`, and newlines are never altered by shell escaping.
   - For reference images (up to 15 static PNG/JPEG/WebP local files or public HTTP(S) URLs, total request JSON <= 9,000,000 bytes), preserve exact user order. Prefer writing a UTF-8 JSON array file:
     ```json
     [{"path": "/abs/path/subject.png"}, {"url": "https://example.com/style.png"}]
     ```
2. Submit and poll:
   ```bash
   python3 RUNNER generate --prompt-file PROMPT_FILE --wait-seconds 40
   ```
   - With references: add `--references-file REFERENCES_FILE` (or repeatable `--image PATH` / `--image-url URL`).
   - Optional overrides: `--size 16:9`, `--model MODEL`, `--output-dir DIRECTORY`, `--base-url URL`.
3. Handle asynchronous progress:
   - Exit code `3` (`pending` event) means the task is still running on the server. Resume the **same** `job_file` without creating a new billable task:
     ```bash
     python3 RUNNER resume --job JOB_FILE --wait-seconds 40
     ```
   - Poll with brief progress updates until `completed` (exit code `0`), `error` (exit code `1`), or 10 minutes of active waiting. Use `python3 RUNNER jobs` to locate an interrupted job later.
4. On `completed`, `files` contains the saved local image path(s). Display the generated image to the user (using the host's local image viewer tool and/or Markdown `![生成图片](ABSOLUTE_FILE_PATH)`) and provide the local file link.

## Billing and recovery safety

- Every `generate` call creates a distinct, potentially billable task. Never rerun `generate` to recover from a timeout; always use `resume --job JOB_FILE`.
- Once a `task_id` is recorded, `resume` performs `GET` requests only. If the initial `POST` response was lost before receiving a `task_id`, `resume` replays the frozen request once with the same `Idempotency-Key`, then stops on a second uncertain response.
- Signed image download URLs are requested without forwarding the API Key and refreshed automatically via `GET /v1/tasks/{task_id}` if expired.

For HTTP endpoint payload details, see [api-contract.md](references/api-contract.md).
