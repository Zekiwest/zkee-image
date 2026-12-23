"""Masked input and explicit OS credential stores, without plaintext fallbacks."""
import shutil
import subprocess
import sys


class DesktopError(Exception):
    pass


def system_key(account, key=None):
    try:
        if sys.platform == "darwin":
            from keyring.backends.macOS import Keyring
        elif sys.platform == "linux":
            from keyring.backends.SecretService import Keyring
        else:
            raise RuntimeError
        store = Keyring()
        if key is None:
            return store.get_password("zkee-image", account)
        store.set_password("zkee-image", account, key)
    except Exception:
        raise DesktopError("无法访问系统密钥库。请运行 install.py 安装依赖，并检查钥匙串或 Secret Service 是否已解锁。") from None


MAC_DIALOG = '''on run argv
    try
        activate
        set replyBox to display dialog (item 1 of argv) default answer "" with hidden answer with title "zkee-image" buttons {"取消", "保存"} default button 2 cancel button 1
        return "OK:" & (text returned of replyBox)
    on error number -128
        return "CANCEL"
    end try
end run'''


def ask_key(base):
    prompt = f"请输入 API Key（{base}）"
    if sys.platform == "darwin":
        command = ["/usr/bin/osascript", "-e", MAC_DIALOG, prompt]
    elif sys.platform == "linux" and shutil.which("zenity"):
        command = ["zenity", "--entry", "--hide-text", "--title=zkee-image", "--text=" + prompt]
    else:
        try:
            import tkinter as tk
            from tkinter import simpledialog
        except ImportError:
            raise DesktopError("请安装 Tkinter 或在 Linux 桌面安装 Zenity。") from None
        try:
            root = tk.Tk()
            root.withdraw()
            try:
                return simpledialog.askstring("zkee-image", prompt, show="*", parent=root)
            finally:
                root.destroy()
        except tk.TclError:
            raise DesktopError("无法打开桌面窗口，请在本机终端运行 configure。") from None
    result = subprocess.run(command, capture_output=True, encoding="utf-8")
    text = result.stdout.rstrip("\r\n")
    if sys.platform == "darwin":
        if result.returncode == 0 and text == "CANCEL":
            return None
        if result.returncode == 0 and text.startswith("OK:"):
            return text[3:]
    elif result.returncode == 0:
        return text
    elif result.returncode == 1 and not result.stderr.strip():
        return None
    raise DesktopError("无法打开密码框，请在本机桌面运行，或在自己的终端运行 configure。")
