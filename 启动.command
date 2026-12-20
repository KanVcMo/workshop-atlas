#!/bin/bash
# macOS / Linux 双击启动（后台常驻）
# 第一次运行如果提示「无法打开」，右键点它 → 打开 → 仍要打开。
#
# 行为：双击 → 后台起服务 → 浏览器自动打开 → 这个窗口可以关掉，服务继续跑。
# 再双击一次就是停止。判断依据是 PID 文件 + 端口健康检查，不靠记忆。
cd "$(dirname "$0")" || exit 1

PIDFILE=".server.pid"
PORT=4173
URL="http://127.0.0.1:$PORT/"
LOG=".server.log"

if ! command -v python3 >/dev/null 2>&1; then
  echo "没有找到 python3。"
  echo "macOS 可在终端执行：xcode-select --install（装完再双击本文件）"
  echo
  read -r -p "按回车关闭…"
  exit 1
fi

# 服务是否活着：先看 PID 文件里的进程在不在，再打一次端口确认能应答。
# 只看 PID 不够——进程可能卡死但没退出，那种情况下要杀掉重起。
is_running() {
  [ -f "$PIDFILE" ] || return 1
  local pid
  pid=$(cat "$PIDFILE" 2>/dev/null)
  [ -n "$pid" ] || return 1
  kill -0 "$pid" 2>/dev/null || return 1
  curl -sf -o /dev/null --max-time 3 "$URL" 2>/dev/null || return 1
  return 0
}

if is_running; then
  echo "工坊星图已经在运行：$URL"
  echo "这次双击当作「停止」。"
  echo
  pid=$(cat "$PIDFILE")
  kill "$pid" 2>/dev/null
  # 给它 5 秒体面退出，不退再强杀，避免残留占住端口。
  for _ in 1 2 3 4 5 6 7 8 9 10; do
    kill -0 "$pid" 2>/dev/null || break
    sleep 0.5
  done
  kill -9 "$pid" 2>/dev/null
  rm -f "$PIDFILE"
  echo "已停止。下次要开，再双击这个文件。"
  echo
  read -r -p "按回车关闭…"
  exit 0
fi

# 到达这里：PID 文件不存在、或进程已不在。顺手清掉失效的 PID 文件。
rm -f "$PIDFILE"

echo "正在启动工坊星图…"
# nohup + 后台：终端窗口关掉也不影响。日志落到 .server.log，出问题时能看到。
nohup python3 server.py --port "$PORT" >"$LOG" 2>&1 &
NEWPID=$!
echo "$NEWPID" >"$PIDFILE"

# 最多等 10 秒，确认端口真的起来了再报成功（首次启动要扫描，可能慢）。
ready=0
for _ in $(seq 1 20); do
  if curl -sf -o /dev/null --max-time 2 "$URL" 2>/dev/null; then
    ready=1
    break
  fi
  sleep 0.5
done

echo
if [ "$ready" -eq 1 ]; then
  echo "已启动：$URL"
  echo "这个窗口可以直接关掉，服务会继续在后台运行。"
  echo
  echo "要停止：再双击一次这个文件。"
  echo "看日志：$LOG"
  open "$URL" 2>/dev/null || echo "（没能自动打开浏览器，请手动输入上面那个地址）"
else
  echo "启动似乎没成功。以下是 $LOG 的最后几行："
  echo "----------------------------------------"
  tail -n 20 "$LOG" 2>/dev/null
  echo "----------------------------------------"
  echo "常见原因：端口 $PORT 被别的程序占用了。"
  echo "换端口启动：python3 server.py --port $((PORT + 1))"
fi

echo
read -r -p "按回车关闭这个窗口…"
