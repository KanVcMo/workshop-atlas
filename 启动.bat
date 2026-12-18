@echo off
chcp 65001 >nul
rem Windows 双击启动
cd /d "%~dp0"

where python >nul 2>nul
if errorlevel 1 (
  echo 没有找到 Python。
  echo 请到 https://www.python.org/downloads/ 安装 Python 3，
  echo 安装时务必勾选 "Add Python to PATH"，装完再双击本文件。
  echo
  pause
  exit /b 1
)

echo 正在启动工坊星图…
echo 浏览器会自动打开；关闭这个窗口即停止服务。
echo
python server.py

echo
pause
