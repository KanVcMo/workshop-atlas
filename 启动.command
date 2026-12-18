#!/bin/bash
# macOS / Linux 双击启动
# 第一次运行如果提示「无法打开」，右键点它 → 打开 → 仍要打开。
cd "$(dirname "$0")" || exit 1

if ! command -v python3 >/dev/null 2>&1; then
  echo "没有找到 python3。"
  echo "macOS 可在终端执行：xcode-select --install（装完再双击本文件）"
  echo
  read -r -p "按回车关闭…"
  exit 1
fi

echo "正在启动工坊星图…"
echo "浏览器会自动打开；关闭这个终端窗口即停止服务。"
echo
python3 server.py

echo
read -r -p "服务已停止，按回车关闭…"
