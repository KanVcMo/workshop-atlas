#!/bin/bash
# 推送脚本（免打密码版）
#
# 为什么需要这个：终端里 git 让你输密码时，macOS 会开「安全键盘输入」，
# 键盘和 Cmd+V 都被屏蔽，那个钥匙图标就是它。这个脚本让 token 从剪贴板
# 直接走管道读进去，不进屏幕缓冲、不需要在终端里粘。
#
# 用法：先把 token 复制到剪贴板，再双击本文件（或在终端跑 ./push-token.sh）。

cd "$(dirname "$0")" || exit 1

TOKEN="$(pbpaste 2>/dev/null | tr -d '[:space:]')"

if [ -z "$TOKEN" ]; then
  echo "剪贴板是空的。"
  echo
  echo "先把 token 复制到剪贴板："
  echo "  1. 打开 https://github.com/settings/tokens"
  echo "  2. Generate new token (classic)，勾选 repo"
  echo "  3. 生成后点复制按钮"
  echo "  4. 回到这里重新双击本文件"
  echo
  read -r -p "按回车关闭…"
  exit 1
fi

case "$TOKEN" in
  ghp_*|gho_*|ghu_*|ghs_*|github_pat_*) ;;
  *)
    echo "剪贴板里的内容不像 GitHub token（应以 ghp_ 或 github_pat_ 开头）。"
    echo "请确认复制的是 token 本身，不是网页链接。"
    echo
    read -r -p "按回车关闭…"
    exit 1
    ;;
esac

echo "已从剪贴板读到 token（长度 ${#TOKEN}）。开始推送…"
echo

# token 只在这一条命令里出现，不写入任何文件、不进 shell 历史。
git push "https://KanVcMo:${TOKEN}@github.com/KanVcMo/workshop-atlas.git" main:main
STATUS=$?

echo
if [ $STATUS -eq 0 ]; then
  echo "推送成功：https://github.com/KanVcMo/workshop-atlas"
  echo
  echo "为免每次都要 token，下面这行会把凭据存进 macOS 钥匙串（只需执行一次）："
  echo "  git config --global credential.helper osxkeychain"
else
  echo "推送失败（退出码 $STATUS）。常见原因："
  echo "  · token 没有 repo 权限"
  echo "  · token 已过期或被撤销"
  echo "  · 仓库名或用户名不对"
fi

echo
read -r -p "按回车关闭…"
