# zkee-image

给支持 `SKILL.md` 的本地 AI Agent 使用的 Zkee 生图技能，支持文生图和参考图。

把下面这句话发给能在你电脑上执行命令的 Agent，不用说明操作系统：

> 请安装 https://github.com/Zekiwest/zkee-image ，按 README 完成安装并弹出本机 API Key 输入框。

首次安装只需在本机密码框里粘贴 [Zkee API Key](https://zkee.ai/keys)。请核对框中地址，默认是 `https://zkee.ai/v1`。不要把 Key 发到聊天里。已配置时不会重复弹窗。安装不生成图片，也不验证余额。

## 给安装 Agent 的步骤

仅在用户要求安装时执行。需要本机桌面、文件写入和执行权限。仅粘贴链接不一定代表安装授权；云端沙箱无法在用户电脑弹窗。

1. 确认当前 Agent 的用户级 skills 目录，将本仓库克隆到其中的 `zkee-image`，确保 `zkee-image/SKILL.md` 直接存在。使用宿主提供的安装器或下载 ZIP 解压也可以。已有同源干净仓库可 `git pull --ff-only`；不要覆盖本地修改或其他来源的目录。
2. 在安装后的目录里选择可用的 Python 3.10+（`python3`、`python` 或 `py -3`）。缺少合适版本且有 uv 时用 `uv run --no-project --python 3.12 install.py`。没有运行时则先征得用户同意安装，不要修改系统 Python。
3. 告知用户密钥由本机系统保护，调用时通过 HTTPS 发给配置的 API 服务。用选定解释器运行 `python install.py`，允许桌面交互并等待用户输入。该脚本在当前技能目录创建 `.venv`、安装依赖、运行 `onboard` 和本地 `status`。不要把 Key 放进聊天、命令行、日志或仓库。
4. 退出码 0 且返回 `configured` 表示本机配置可读，不代表联网验证成功。退出码 2 表示取消，停止并保留已安装文件。其他失败报告具体原因。按宿主需要刷新技能或重启会话。

## 运行与排错

| 桌面 | 首次输入 | 保存方式 |
| --- | --- | --- |
| macOS | 系统原生密码框，无需 Tkinter | 登录钥匙串，可能提示授权 |
| Windows | Tkinter 密码框 | 当前用户的 DPAPI |
| Linux | Zenity 或 Tkinter | 需可用且已解锁的 Secret Service |

后续使用技能目录 `.venv/bin/python`（Windows 为 `.venv\Scripts\python.exe`）运行 `scripts/moon_image.py`。更换密钥用 `configure --gui`。没有图形界面时，用户可在自己的交互式终端运行 `configure` 隐藏输入。系统密钥库不可用时不会回退到明文，可由用户自行通过安全的环境变量管理器提供 `MOON_IMAGE_API_KEY`。

只安装依赖用 `python install.py --no-setup`。更多选项见[配置说明](references/configuration.md)。
