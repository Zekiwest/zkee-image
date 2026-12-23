"""Prepare the installed skill in place and start local onboarding."""
import argparse
import os
from pathlib import Path
import shutil
import subprocess
import sys


ROOT = Path(__file__).resolve().parent
ENV = ROOT / ".venv"
PYTHON = ENV / ("Scripts/python.exe" if os.name == "nt" else "bin/python")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--no-setup", action="store_true", help="Install dependencies only")
    args = parser.parse_args()
    if sys.version_info < (3, 10):
        sys.exit("Python 3.10+ required. With uv: uv run --no-project --python 3.12 install.py")
    uv = shutil.which("uv")
    if not PYTHON.exists():
        create = ([uv, "venv", "--python", sys.executable, ENV] if uv else
                  [sys.executable, "-m", "venv", ENV])
        subprocess.run(create, check=True)
    pip = ([uv, "pip", "install", "--python", PYTHON] if uv else
           [PYTHON, "-m", "pip", "install"])
    subprocess.run([*pip, "-r", ROOT / "requirements.txt"], check=True)
    if args.no_setup:
        return 0
    runner = [PYTHON, ROOT / "scripts" / "moon_image.py"]
    result = subprocess.run([*runner, "onboard"])
    if result.returncode:
        return result.returncode
    return subprocess.run([*runner, "status"]).returncode


if __name__ == "__main__":
    try:
        sys.exit(main())
    except subprocess.CalledProcessError as error:
        sys.exit(error.returncode)
