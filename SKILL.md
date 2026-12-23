---
name: zkee-image
description: "Generate or transform images with Zkee's three GPT image models, adjustable aspect ratios, and fixed 1k resolution using text or references. Configure a local API Key, resume tasks, download originals, and show previews. Trigger for Zkee 生图、zkee-image、站外生图 or an explicit $zkee-image request."
---

# zkee-image

Use the bundled Python runner for Zkee's public image API. The default is
`https://zkee.ai/v1`, `gpt-image-2`, one image, `1k`. Text-to-image defaults to
`1:1`; reference-image generation defaults to `auto` to preserve the reference
ratio. Use an explicit ratio when the user requests it.
The model choices are `gpt-image-2`, `gpt-image-2.5-ext-flare`, and
`gpt-image-2.5-ext-sunburst`. Use the saved default unless the user selects one.
Model visibility is checked against the configured Key before submission; do not
silently switch models when unavailable. The API uses `size` as an aspect ratio,
not pixel dimensions. Examples: `1:1`, `16:9`, `9:16`, `4:3`, `3:4`, `3:2`,
`2:3`, `21:9`, and `auto`; accepted ratios depend on the deployed model.
Resolution is fixed to `1k`, including when an old config contains another value.
Do not offer a resolution selector or submit a different resolution. Every
resolution description, and every response to a request/action to change
resolution (including 2k/4k, upscaling, or editing config to bypass this limit),
must include this exact reminder:
**若使用其余分辨率请上zkee网站使用无限画布产品完成**
When the request requires another resolution, give that reminder and do not
silently generate a 1k substitute. There is no separate `quality` parameter.

Resolve `scripts/moon_image.py` relative to this skill's directory; it needs
Python 3.10+ and Pillow from the bundled `requirements.txt`. The commands below
abbreviate that absolute path as `RUNNER`. If an actual generation reports a
missing Pillow dependency, install it with the same interpreter using
`python -m pip install -r ABSOLUTE_REQUIREMENTS_PATH` when execution permissions
allow, then continue the original request. Dependency validation happens before
setup or submission, so that specific failure has not created a paid task.

## Installation and first use

When explicitly installing this skill, configure it during that installation:
after copying it to the intended skill directory, run `python RUNNER parameters`,
render its Markdown table in Codex with the privacy notice below, then run
`python RUNNER onboard`. Double-clicking `setup.cmd` runs the same onboarding.
Copying a folder alone cannot execute an installation hook: the installing agent
must run this entry point. Editing, reviewing, or discussing the skill alone
does not open a window or request a new Key.

`onboard` opens the local setup window only if no credentials exist. The initial
address for a new configuration is `https://zkee.ai/v1`; an existing configured
address and Key stay together. The user can open `/keys` and enter their Key in
the masked field, select one of the three models, and set a default aspect ratio.
Installing/configuring never submits an image. Already-configured users get the
parameter summary without re-entering a Key.

If installation setup was skipped, the first requested `generate` opens the same
window when needed. “保存并继续生图” saves the Key and continues the **same prompt**,
including the model and ratio selected in that window. Closing/cancelling returns
exit code `2` and a `cancelled` event without submitting. Stop; do not reopen it.
Credentials are reused on later requests. Each new computer/Windows account needs
its own configuration. The window needs Python with Tkinter; persistent encrypted
storage currently supports Windows. This is a window supplied by the skill,
not a window built into every installation of Codex.

Codex's ordinary question popup returns text to the conversation and has no
masked secret field in the current tools. Use it only for non-secret preferences
when helpful; never collect a Key through it. Explain that Codex starts a local
password window for Key entry. Do not put Keys in chat, commands, or process
arguments. If the GUI is unavailable, the user can run `python RUNNER configure`
in their own terminal for hidden input.

Before Key entry, tell the user:
“API Key 只在本机使用当前 Windows 用户的 DPAPI 加密保存，不写入 Codex 聊天、
项目或技能包，也不上传到云端配置存储。调用 API 时会通过 HTTPS 发送给你配置的
Zkee 服务进行身份验证。更换电脑或 Windows 账户后需要重新配置。”
Do not claim the Key is never transmitted: API authentication requires it.

The runner emits `parameters` events containing a safe `markdown` field before
and after configuration, and on first generation with an existing configuration.
**Proactively render that Markdown in a Codex message**, including the model
choices, actual address, ratios, fixed resolution and required reminder, and
privacy notice. Do not merely expose raw JSON or say “configured”. Read short
process yields while the window is open so the user sees the initial summary.
After successful setup, display the returned Markdown again without waiting for
the user to ask. `python RUNNER parameters` can reproduce the table at any time.
“配置已保存” means local persistence, not a successful live connection check.

For an explicit connection/configuration check, use `status` or `status --check`.
Neither opens a window. `--check` only queries `/v1/models` and does not generate
or charge for an image. The runner also checks model visibility before each
generation. Report errors without switching models or altering server settings.
For an explicit configuration change, use `configure --gui`. Read
[configuration.md](references/configuration.md) only for overrides or troubleshooting.

The Key's server-side group selects routing and price. A local group label is
only a reminder and cannot select or verify the group. For a fixed group, create
a dedicated Key in that group with cross-group retry disabled. Do not create a
new Key every session. Configuration is needed again only when the credential
or endpoint actually changes.

## Generate and display

A user request to generate an image authorizes that requested generation. Mere
installation, configuration, or a connection check does not request a paid image.
Use the user's prompt and stated constraints; choose the defaults for omitted
settings without asking routine size or quality questions.

1. Write the prompt to a UTF-8 local file using file tools. This avoids shell
   expansion of quotes, backticks, dollar signs, and multiline prompts.
   If the user supplied reference images, use their accessible local files or
   public URLs. Preserve reference order, including which image is the subject
   and which supplies the style. If an attachment has no accessible file path,
   resolve it using the available attachment tools or ask for its local path;
   do not silently submit a text-only substitute.

   Prefer a UTF-8 references file so paths and signed URLs never need shell
   interpolation. It is an array with exactly one `path` or `url` per entry:

   ```json
   [{"path":"C:/images/subject.png"},{"url":"https://images.example.com/style.png"}]
   ```

   Relative paths resolve against this references file. The runner reads local
   images and creates data URIs itself; never put image Base64 into chat or tool
   output. Read [reference-images.md](references/reference-images.md) for image
   limits, automatic compression, or reference-input errors.
2. Run:

   ```text
   python RUNNER generate --prompt-file PROMPT_FILE --wait-seconds 40
   ```

   For references, add `--references-file REFERENCES_FILE` to that same command.
   A simple local file also works with `--image IMAGE_PATH`; a URL uses
   `--image-url IMAGE_URL`. Those two flags may repeat and preserve their order,
   but cannot be combined with `--references-file`. No extra API configuration
   or separate edit endpoint is needed.

   Optional overrides are `--size 16:9`, `--model MODEL`, and
   `--output-dir DIRECTORY`. `--resolution 1k` is accepted for compatibility;
   any other value is rejected with the required canvas reminder above.
   Only change the saved default model when requested.
   Use a workspace output directory for a project asset; otherwise keep the
   default `~/.codex/generated_images/moon/REQUEST_ID/`.
3. The runner prints JSON events and saves a `job_file` before submitting. An
   exit code of `3` means still pending. Continue the **same** job:

   ```text
   python RUNNER resume --job JOB_FILE --wait-seconds 40
   ```

   Give short progress updates between waits. Continue until complete, failed,
   or ten minutes of active waiting have passed. If still pending, report the
   task ID and saved job; the user can say “继续刚才的 zkee-image 生图”. Use
   `python RUNNER jobs` to find that job in a later session.
4. On `completed`, `files` contains original-image paths and `previews` contains
   separate JPEG previews (at most 512,000 bytes each, long edge at most 1024).
   Open only the preview paths with the available local image tool; keep the
   originals as file links. With `functions.exec`, for example:

   ```javascript
   const result = await tools.view_image({ path: "ABSOLUTE_PREVIEW_PATH" });
   image(result.image_url);
   ```

   Show `![图片预览](ABSOLUTE_PREVIEW_PATH)` and a link to the original file in
   the final reply. A task ID or expiring remote URL alone is not the result.
   If `previews` is empty or the client cannot render it, provide the original
   file link and explain the preview issue. `resume` can repair previews from
   downloaded originals without another generation or network request. Do not
   retry `generate` for a preview error, or open a large original as fallback.

## Recovery and billing

- Each new `generate` call is a distinct, potentially billable image. Do not
  rerun it to recover a timeout. The runner creates and persists a random
  `Idempotency-Key`, the exact request, and then the server task ID.
- With a task ID, `resume` uses GET requests only. If the initial response was
  lost before an ID was saved, `resume` permits one replay with the original
  request and idempotency key. A second uncertain response stops automatic
  submission. Preserve the job and report the uncertainty.
- Never change a saved job's prompt, endpoint, or idempotency key to force a
  retry. Never infer that a timeout, failure, or `cost: 0` guarantees no charge
  or a completed refund. A new attempt after a failed task is a new generation.
- Reference requests freeze their exact JSON once under `jobs/requests/`, with
  a SHA-256 in the small job journal. Keep both files for uncertain-submission
  recovery. Source-image changes do not change the saved request; a damaged or
  edited frozen request stops replay. With a task ID, polling remains GET-only.
- Downloads use signed URLs without the API Key; redirects are not followed.
  Expired links are refreshed by querying the existing task. Errors and saved
  job files omit credentials. Do not print configuration files or signed URLs.
- If a process was interrupted, find the saved job with `jobs`; do not blindly
  choose a job from another request. If multiple pending jobs fit the request,
  clarify which one to resume.

For protocol details or a server rejection, read
[api-contract.md](references/api-contract.md).
