#!/bin/bash
# 工坊星图 · macOS 双击启动
#
# 这个脚本的目标是：双击一次，服务在后台一直跑，你可以关掉终端窗口。
# 再双击一次就是停止（会问你要不要停）。
#
# 为什么不用 python3 server.py 直接前台跑：那个窗口一关服务就死，
# 于是每次想看页面都得重新双击，而且经常是「昨天还好好的今天打不开」。
#
# 实现方式：用 nohup + disown 让进程脱离这个 shell 的进程组，
# 再靠 PID 文件记录状态。不依赖 launchd（沙箱里注册不进去）。

cd "$(dirname "$0")" || exit 1

PORT=4173
URL="http://127.0.0.1:$PORT/"
PIDFILE=".atlas-$PORT.pid"
LOG=".atlas-$PORT.log"

if ! command -v python3 >/dev/null 2>&1; then
  echo "没有找到 python3。"
  echo "macOS 可执行：xcode-select --install"
  echo
  read -r -p "按回车关闭…"
  exit 1
fi

# 活着判断：PID 存在 + 进程存在 + 端口真的能应答。
# 只看 PID 不够——进程可能卡住但没退出。
is_up() {
  [ -f "$PIDFILE" ] || return 1
  local pid
  pid=$(cat "$PIDFILE" 2>/dev/null)
  [ -n "$pid" ] || return 1
  kill -0 "$pid" 2>/dev/null || return 1
  curl -sf -o /dev/null --max-time 3 "$URL" 2>/dev/null || return 1
  return 0
}

if is_up; then
  echo "工坊星图正在运行：$URL"
  echo
  read -r -p "要停止它吗？输入 y 停止，直接回车则保持不变：" ans
  if [ "$ans" = "y" ] || [ "$ans" = "Y" ]; then
    pid=$(cat "$PIDFILE")
    kill "$pid" 2>/dev/null
    for _ in $(seq 1 10); do
      kill -0 "$pid" 2>/dev/null || break
      sleep 0.5
    done
    kill -9 "$pid" 2>/dev/null
    rm -f "$PIDFILE"
    echo "已停止。"
  else
    echo "保持运行。"
    open "$URL" 2>/dev/null
  fi
  echo
  read -r -p "按回车关闭…"
  exit 0
fi

# 没在跑（或 PID 文件失效）：清掉残留再起。
rm -f "$PIDFILE"

# 端口上有人在应答但不是我们记录的实例（比如别处启动的、或 PID 文件丢了）。
# 以前这里只打印一句提示就退出，后果是：想停停不掉、想开被占着，用户只能
# 自己去翻 lsof。现在改成**问清楚再按端口找进程停掉**——既然是同一个端口上的
# 工坊星图，它就是用户想停的那个。
if curl -sf -o /dev/null --max-time 2 "$URL" 2>/dev/null; then
  echo "端口 $PORT 上已经有工坊星图在运行（不是这个脚本记录的那个实例）。"
  echo
  read -r -p "要停止它吗？输入 y 停止，直接回车则只打开页面：" ans
  if [ "$ans" = "y" ] || [ "$ans" = "Y" ]; then
    # 按端口找占用者，不依赖 PID 文件。
    PIDS=$(lsof -ti "tcp:$PORT" -sTCP:LISTEN 2>/dev/null)
    if [ -n "$PIDS" ]; then
      echo "正在停止…"
      echo "$PIDS" | xargs kill 2>/dev/null
      for _ in $(seq 1 10); do
        curl -sf -o /dev/null --max-time 1 "$URL" 2>/dev/null || break
        sleep 0.5
      done
      echo "$PIDS" | xargs kill -9 2>/dev/null
      echo "已停止。再双击一次即可重新启动。"
    else
      echo "没找到占用 $PORT 的进程（可能已经退出）。"
    fi
  else
    open "$URL" 2>/dev/null
  fi
  echo
  read -r -p "按回车关闭…"
  exit 0
fi

echo "正在启动工坊星图…"

# nohup：忽略 SIGHUP，关掉终端不会杀掉它。
# 两段重定向：把标准输入断开、输出进日志。
# disown：从当前 shell 的任务表里摘掉，shell 退出时不会连带杀掉。
nohup python3 server.py --port "$PORT" --no-open >"$LOG" 2>&1 </dev/null &
NEWPID=$!
disown "$NEWPID" 2>/dev/null || true
echo "$NEWPID" >"$PIDFILE"

# 最多等 12 秒确认真起来了（首次启动要扫描，可能慢）。
ready=0
for _ in $(seq 1 24); do
  if curl -sf -o /dev/null --max-time 2 "$URL" 2>/dev/null; then
    ready=1
    break
  fi
  sleep 0.5
done

echo
if [ "$ready" -eq 1 ]; then
  echo "已启动：$URL"
  echo
  echo "这个窗口可以直接关掉，服务会继续在后台运行。"
  echo "要停止：再双击一次这个文件，按提示输入 y。"
  echo
  echo "日志：$LOG"
  open "$URL" 2>/dev/null || echo "（没能自动打开浏览器，请手动输入上面的地址）"
else
  echo "启动没成功。日志最后几行："
  echo "----------------------------------------"
  tail -n 25 "$LOG" 2>/dev/null
  echo "----------------------------------------"
  echo "常见原因：端口 $PORT 被占用。换端口：python3 server.py --port $((PORT + 1))"
  rm -f "$PIDFILE"
fi

echo
read -r -p "按回车关闭这个窗口…"
