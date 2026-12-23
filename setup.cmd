@echo off
python "%~dp0scripts\moon_image.py" onboard
if errorlevel 1 pause
