#!/bin/bash
# 一键配置 GitHub SSH：复制公钥到剪贴板 + 打开添加页面
# 双击运行，然后浏览器里点一下 New SSH key，直接 Cmd+V 粘贴保存即可。

cd "$(dirname "$0")" || exit 1
PUB="$HOME/.ssh/id_ed25519.pub"

if [ ! -f "$PUB" ]; then
  echo "还没生成密钥，先生成……"
  mkdir -p "$HOME/.ssh"
  chmod 700 "$HOME/.ssh"
  ssh-keygen -t ed25519 -C "KanVcMo-workshop-atlas" -f "$HOME/.ssh/id_ed25519" -N "" -q || exit 1
fi

if ! pbcopy < "$PUB"; then
  echo "复制失败。你的公钥在 $PUB，手动打开粘贴也一样。"
fi

echo ""
echo "公钥已经复制到剪贴板了（Ctrl 不会丢，直接粘贴就行）。"
echo ""
echo "接下来在浏览器里做三件事："
echo "  1. 点绿色的 New SSH key"
echo "  2. Title 随便填，比如 workshop-atlas"
echo "  3. Key 那一栏直接按 Cmd + V 粘贴，然后点 Add SSH key"
echo ""

open "https://github.com/settings/ssh/new" 2>/dev/null

echo "添加完回来双击 启动推送.command 就行。"
echo ""
read -n 1 -s -r -p "按任意键关闭这个窗口。"
echo ""
