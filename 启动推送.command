#!/bin/bash
# 一键推送：走 SSH，不需要密码、不需要 token、不会再弹钥匙图标。
# 前提：已经双击过 一键配SSH.command 并在 GitHub 上添加了公钥。

cd "$(dirname "$0")" || exit 1

echo "先测一下 SSH 通不通……"
OUT="$(ssh -o StrictHostKeyChecking=accept-new -o ConnectTimeout=10 -T git@github.com 2>&1)"
if echo "$OUT" | grep -q "successfully authenticated"; then
  echo "通了。"
else
  echo "还没通："
  echo "$OUT" | head -3
  echo ""
  echo "说明公钥还没加到 GitHub。先双击 一键配SSH.command 走一遍。"
  echo ""
  read -n 1 -s -r -p "按任意键关闭。"
  exit 1
fi

# 换成 SSH 地址
git remote set-url origin git@github.com:KanVcMo/workshop-atlas.git

echo ""
echo "推送 4 个提交……"
if git push -u origin main 2>&1 | tail -5; then
  echo ""
  echo "完成。仓库地址：https://github.com/KanVcMo/workshop-atlas"
fi

echo ""
read -n 1 -s -r -p "按任意键关闭这个窗口。"
echo ""
