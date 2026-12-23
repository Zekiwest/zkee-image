# 安装、首次配置与参数展示

首次安装时，安装方在复制 skill 后执行以下命令；仅复制目录不会自动运行安装钩子：

```text
python RUNNER parameters
python RUNNER onboard
```

`RUNNER` 是此 skill 内 `scripts/moon_image.py` 的绝对路径。在 Codex 中先把
`parameters` 输出作为 Markdown 参数表展示，再启动 `onboard`。也可双击包内
`setup.cmd`。已配置时复用已有密钥并展示参数；未配置时打开本机密码窗口。
仅编辑、审查、讨论技能时不打开窗口。本命令不提交生图、不查询计费接口。

安装时未完成配置，第一次实际生图还会检查并提示配置；保存后继续同一份提示词。
取消或关闭窗口返回退出码 2，不生成图片，不自动重新弹窗。

## 参数

| 参数 | 默认值或可选值 |
|---|---|
| 新配置的初始 API 地址 | `https://zkee.ai/v1` |
| 默认模型 | `gpt-image-2` |
| 可选模型 | `gpt-image-2`、`gpt-image-2.5-ext-flare`、`gpt-image-2.5-ext-sunburst` |
| 文生图默认比例 | `1:1`；窗口可保存其他默认比例 |
| 比例格式与示例 | `size` 表示宽:高；如 `1:1`、`16:9`、`9:16`、`4:3`、`3:4`、`3:2`、`2:3`、`21:9` 或 `auto` |
| 图生图默认比例 | `auto`；可明确指定比例 |
| 分辨率 | 固定 `1k`，不可调整。若使用其余分辨率请上zkee网站使用无限画布产品完成 |
| 每次生成数量 | `1` |
| 生成接口 | `POST /v1/images/generations` |
| 任务查询 | `GET /v1/tasks/{task_id}` |
| 身份验证 | `Authorization: Bearer API_KEY` |

模型和比例的实际可用性以当前 Key 的服务端权限为准，不从模型名字推断价格、
画质或参考图能力。每次提交前检查选定模型是否可见，不自动切换模型。
`--model` 可覆盖当次模型，`--size` 可覆盖当次比例。
`--resolution` 仅兼容 `1k`；其他值在提交前拒绝并显示上表中的无限画布提醒。
用户以自然语言要求更改分辨率、放大到其他分辨率或修改配置绕过限制时，也给出
同一句提醒，不擅自改成 1k 生成。旧配置的分辨率不会改变新请求的固定值。
已提交的旧任务仍可通过 GET 续查；不能按本技能不再允许的参数重放未知提交。

## 密钥输入和本机保存

窗口由技能的 Python/Tkinter 脚本创建，并非每台电脑自带的 Codex 原生窗口。
运行需要 Python 3.10+，窗口需要 Tkinter；图片处理还需 `requirements.txt`
中的 Pillow。常见 Windows 官方 Python 安装包含 Tkinter；精简安装可能没有。
缺少 Pillow 时使用同一解释器安装 `python -m pip install -r REQUIREMENTS_PATH`。
无 Tkinter 或无桌面时，在用户自己的终端运行 `python RUNNER configure` 隐藏输入。

当前 Codex 普通询问弹窗没有隐藏密码字段，回答会进入会话，因此不用于输入密钥。
Codex 可以用询问弹窗获取非敏感的模型/比例偏好，但实际密钥由本机密码窗口收取。
不要声称已经实现 Codex 原生密码弹窗，也不要要求用户在聊天中提供密钥。

配置前明确告知用户：

> API Key 只在本机使用当前 Windows 用户的 DPAPI 加密保存，不写入 Codex 聊天、
> 项目或技能包，也不上传到云端配置存储。调用 API 时会通过 HTTPS 发送给你配置的
> Zkee 服务进行身份验证。更换电脑或 Windows 账户后需要重新配置。

默认保存到 `~/.codex/moon-image/config.json`；设置了 `CODEX_HOME` 时使用对应
目录。密钥与当前 Windows 用户和 API 地址绑定，不能把加密文件当成跨机器迁移包。
当前版本仅在 Windows 实现持久加密保存；其他系统可使用环境变量，不承诺相同的
持久保存流程。没有 `--api-key` 参数，避免密钥进入命令参数和终端历史。

配置完成后，本机显示成功提示和参数摘要；runner 输出 `configured` 及带 `markdown`
字段的 `parameters` 事件。Codex 必须主动渲染完整 Markdown 参数表与隐私说明，
不等用户再次询问。首次生图使用已有配置时也展示一次；状态记录为同目录下的
`onboarding.json`，不包含密钥。`parameters` 可随时重新展示。

## 修改与检查

主动修改密钥/地址/默认模型/默认比例时运行 `python RUNNER configure --gui`。
新配置初始地址始终是 `https://zkee.ai/v1`；已有配置保留原地址，不把旧地址的
Key 自动转发给新地址。改地址时需重新输入该地址的 Key。

`status` 显示不含密钥的配置摘要；`status --check` 只读查询 `/v1/models`，
不生成图片。它们均不打开窗口。配置保存成功不等于联网检查成功，也不保证余额、
容量或价格已经就绪。401/403 时检查 Key 有效期、IP/分组限制和账户状态。

站点 Key 的服务端分组决定路由和价格；本机“分组备注”只作提示，不发送给服务端，
也不能选择或验证实际分组。固定分组请在站点创建专用 Key，并关闭跨分组重试。
模型列表检查不能返回分组名称。普通 Key 不用于创建新 Key 或修改后台设置。

环境变量 `MOON_IMAGE_API_KEY`、`MOON_IMAGE_BASE_URL` 可临时覆盖已有配置。
换地址时必须同时提供该地址的 Key，或重新配置；不自动转发旧地址的已保存 Key。
已有环境变量时可用 `configure --from-env` 保存。`MOON_IMAGE_HOME` 可设置独立的
配置和任务状态目录，主要用于隔离测试；它不改变默认成图目录。
`generate --no-setup` 用于自动化，缺少密钥时直接报错，不弹窗。

图生图的参考图与预览规则见 [reference-images.md](reference-images.md)。
