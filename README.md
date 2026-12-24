# zkee-image

跨平台、零第三方依赖的 Zkee AI 生图技能（支持文生图与参考图生图）。仅使用 Python 3 标准库，**无需 `.venv`、无需 `pip install`、无任何系统弹窗或平台限制**，在 macOS、Windows、Linux 及各类支持 `SKILL.md` 的 AI Agent（Codex、Claude Code、Cursor、OpenClaw 等）中复制目录即可使用。

## 快速安装

直接发给你的本地 AI Agent：

> 请帮我安装 https://github.com/Zekiwest/zkee-image 到技能目录，并引导我配置 API Key 和 Base URL。

或手动将本仓库克隆到对应 Agent 的 `skills` 目录（确保 `zkee-image/SKILL.md` 存在）：

```bash
git clone https://github.com/Zekiwest/zkee-image.git ~/.codex/skills/zkee-image
```

（Claude Code 可放到 `~/.claude/skills/zkee-image`，通用 Agent 目录为 `~/.agents/skills/zkee-image`。）

## 配置 API Key 与 Base URL

只需要配置 **`api_key`**（在 [https://zkee.ai/keys](https://zkee.ai/keys) 创建）和 **`base_url`**（默认 `https://zkee.ai/v1`），任选以下一种方式即可（全平台一致）：

### 方式 1：直接让 AI Agent 或命令行写入

```bash
python3 scripts/moon_image.py configure --api-key "sk-你的密钥" --base-url "https://zkee.ai/v1"
```

（Windows 可用 `python` 或 `py -3`；不传 `--api-key` 在终端直接运行 `python3 scripts/moon_image.py configure` 支持隐藏输入。）

### 方式 2：直接编辑配置文件 `~/.zkee-image/config.json`

```json
{
  "base_url": "https://zkee.ai/v1",
  "api_key": "sk-你的密钥"
}
```

### 方式 3：使用环境变量

```bash
export ZKEE_API_KEY="sk-你的密钥"
export ZKEE_BASE_URL="https://zkee.ai/v1"
```

配置完成后可随时检查状态（只读，不产生生图费用）：

```bash
python3 scripts/moon_image.py status --check
```

## 默认参数与常用示例

| 参数 | 说明 |
| --- | --- |
| 默认 Base URL | `https://zkee.ai/v1` |
| 可选模型 | `gpt-image-2`（默认）、`gpt-image-2.5-ext-flare`、`gpt-image-2.5-ext-sunburst` |
| 宽高比（`--size`） | 文生图默认 `1:1`，图生图默认 `auto`；支持 `16:9`、`9:16`、`4:3`、`3:4`、`3:2`、`2:3`、`21:9` 等 |
| 分辨率 | 固定 `1k`。若使用其余分辨率请上zkee网站使用无限画布产品完成 |

日常在 AI Agent 中直接对话即可：

- `用 zkee-image 生成一张图片：一只坐在窗边的橘猫，水彩风格`
- `用 zkee-image 做一张 16:9 的科技感封面`
- `用 zkee-image 把这张本地图片改成赛博朋克风格`
- `继续刚才的 zkee-image 生图任务`
