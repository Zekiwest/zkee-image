"""Masked, one-time local credential entry. No third-party GUI dependency."""

import tkinter as tk
from tkinter import messagebox, ttk
import urllib.parse
import webbrowser
import image_options as options


def run(args, load_config, save_config, default_base, normalize_base):
    config = load_config()
    continue_generation = getattr(args, "continue_generation", False)
    window = tk.Tk()
    window.title("zkee-image · 首次使用设置" if continue_generation else "zkee-image · 配置")
    window.geometry("800x650")
    window.minsize(740, 620)
    base = tk.StringVar(value=args.base_url or config.get("base_url") or default_base)
    group = tk.StringVar(value=args.group if args.group is not None else config.get("group_label", ""))
    key = tk.StringVar()
    model = tk.StringVar(value=config.get("model", options.DEFAULTS["model"]))
    size = tk.StringVar(value=config.get("size", options.DEFAULTS["size"]))
    result = {"saved": False}
    panel = ttk.Frame(window, padding=24)
    panel.pack(fill="both", expand=True)
    panel.columnconfigure(1, weight=1)
    heading = ("首次使用，请配置 API Key。保存后自动继续本次生图。" if continue_generation
               else "请配置 API Key。密钥仅在本机加密保存，之后可直接在 Codex 中生图。")
    ttk.Label(panel, text=heading, wraplength=720).grid(
        row=0, column=0, columnspan=2, sticky="w", pady=(0, 18))
    fields = [("API 地址", base, ""), ("分组备注（可选）", group, ""), ("API Key", key, "●")]
    for row, (label, variable, mask) in enumerate(fields, start=1):
        ttk.Label(panel, text=label).grid(row=row, column=0, sticky="w", padx=(0, 16), pady=8)
        entry = ttk.Entry(panel, textvariable=variable, show=mask)
        entry.grid(row=row, column=1, sticky="ew", pady=8)
        if mask:
            entry.focus_set()
    for row, (label, variable, values, state) in enumerate([
        ("默认模型", model, options.MODELS, "readonly"),
        ("文生图默认比例", size, options.RATIOS, "normal"),
    ], start=4):
        ttk.Label(panel, text=label).grid(row=row, column=0, sticky="w", padx=(0, 16), pady=8)
        ttk.Combobox(panel, textvariable=variable, values=values, state=state).grid(
            row=row, column=1, sticky="ew", pady=8)
    ttk.Label(panel, text="分辨率").grid(row=6, column=0, sticky="w", pady=8)
    ttk.Label(panel, text="1k（固定，不可调整）\n" + options.RESOLUTION_NOTICE,
              wraplength=540, justify="left").grid(row=6, column=1, sticky="w", pady=8)
    ttk.Label(panel, text="比例示例：" + "、".join(options.RATIOS) + "\n"
                         "每次生成 1 张。图生图默认 auto，也可明确指定比例；模型及比例以服务端权限为准。\n"
                         "分组需要在站点创建 Key 时选择，这里的备注不会改变分组。\n\n"
                         + options.PRIVACY_NOTICE,
              wraplength=710, justify="left").grid(row=7, column=0, columnspan=2, sticky="w", pady=14)

    def open_keys():
        try:
            parsed = urllib.parse.urlsplit(normalize_base(base.get()))
            webbrowser.open(urllib.parse.urlunsplit((parsed.scheme, parsed.netloc, "/keys", "", "")))
        except Exception as exc:
            messagebox.showerror("地址无效", str(exc), parent=window)

    def save():
        try:
            saved = save_config(base.get(), key.get(), group.get(), defaults={
                "model": model.get(), "size": size.get().strip(), "resolution": options.RESOLUTION,
            })
        except Exception as exc:
            messagebox.showerror("配置未保存", str(exc), parent=window)
            return
        key.set("")
        result["saved"] = True
        messagebox.showinfo(
            "配置已保存",
            "密钥已在本机加密保存。\n\n"
            + "\n".join(f"{label}：{value}" for label, value in options.parameter_rows(saved["base_url"], saved)[:8])
            + "\n\n完整 Markdown 参数表将返回 Codex 显示。"
            + ("\n关闭此提示后继续本次生图。" if continue_generation else ""),
            parent=window,
        )
        window.destroy()

    buttons = ttk.Frame(panel)
    buttons.grid(row=8, column=0, columnspan=2, sticky="ew", pady=8)
    ttk.Button(buttons, text="打开令牌页面", command=open_keys).pack(side="left")
    ttk.Button(buttons, text="保存并继续生图" if continue_generation else "保存配置", command=save).pack(side="right")
    ttk.Button(buttons, text="取消", command=window.destroy).pack(side="right", padx=10)
    window.bind("<Return>", lambda event: save())
    window.mainloop()
    return 0 if result["saved"] else 1
