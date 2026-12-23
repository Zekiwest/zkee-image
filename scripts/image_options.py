"""Public options shared by the runner, setup window, and Markdown summary."""

DEFAULT_BASE = "https://zkee.ai/v1"
MODELS = ("gpt-image-2", "gpt-image-2.5-ext-flare", "gpt-image-2.5-ext-sunburst")
RATIOS = ("1:1", "16:9", "9:16", "4:3", "3:4", "3:2", "2:3", "21:9", "auto")
RESOLUTION = "1k"
RESOLUTION_NOTICE = "若使用其余分辨率请上zkee网站使用无限画布产品完成"
DEFAULTS = {"model": MODELS[0], "size": "1:1", "resolution": RESOLUTION}
ONBOARDING_VERSION = "gpt-trio-1k-v1"
PRIVACY_NOTICE = (
    "API Key 只在本机使用当前 Windows 用户的 DPAPI 加密保存，"
    "不写入 Codex 聊天、项目或技能包，也不上传到云端配置存储。"
    "调用 API 时会通过 HTTPS 发送给你配置的 Zkee 服务进行身份验证。"
    "更换电脑或 Windows 账户后需要重新配置。"
)


def parameter_rows(base, config):
    return [
        ("API 地址", base),
        ("可选模型", "、".join(MODELS)),
        ("默认模型", config.get("model", DEFAULTS["model"])),
        ("文生图默认比例", config.get("size", DEFAULTS["size"])),
        ("比例示例（宽:高）", "、".join(RATIOS)),
        ("图生图默认比例", "auto；可明确指定比例"),
        ("分辨率", "1k（固定，不可调整）；" + RESOLUTION_NOTICE),
        ("每次图片数量", "1 张"),
        ("生成接口", "POST /v1/images/generations"),
        ("任务查询", "GET /v1/tasks/{task_id}"),
        ("身份验证", "Authorization: Bearer API_KEY"),
    ]


def markdown(base, config, config_file):
    def cell(value):
        return str(value).replace("|", "\\|").replace("\n", " ").replace("\r", " ")

    lines = ["| 参数 | 配置与可选值 |", "|---|---|"]
    for label, value in parameter_rows(base, config):
        lines.append(f"| {cell(label)} | {cell(value)} |")
    lines.extend([
        "", "以上为技能提供的模型选项；实际可用模型及比例以该 Key 的服务端权限和接口为准。",
        "`size` 表示宽高比，不是像素尺寸；不发送 `quality` 参数。",
        "", PRIVACY_NOTICE,
        "", f"本机配置文件：`{config_file}`。", "",
    ])
    return "\n".join(lines)
