@echo off
chcp 65001 >nul
rem Pubify 앱을 띄운다. 브라우저가 열리고, 이 창을 닫거나 Ctrl+C를 누르면 멈춘다.
rem 뒤에 붙인 옵션은 그대로 넘어간다. 예: pubify-app.cmd --port 8765
cd /d "%~dp0"
uv run pubify app %*
if errorlevel 1 pause
