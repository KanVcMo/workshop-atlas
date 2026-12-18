#!/bin/bash
# 手动推送脚本：在 GitHub 上建好空仓库后，双击或在终端执行本脚本。
# 需要一次 Personal Access Token（代替密码），之后 macOS 钥匙串会记住它。
set -e
cd "$(dirname "$0")"

echo "远程地址：$(git remote get-url origin)"
echo
echo "现在开始推送。用户名填 KanVcMo，密码处粘贴 Personal Access Token。"
echo "（Token 在 https://github.com/settings/tokens 生成，勾选 repo 权限）"
echo
git push -u origin main
echo
echo "推送完成。仓库地址：https://github.com/KanVcMo/workshop-atlas"
