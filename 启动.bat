@echo off
chcp 65001 >nul
setlocal enabledelayedexpansion
rem Windows 双击启动（后台常驻）
rem 双击 → 后台起服务 → 浏览器自动打开 → 这个窗口可以关掉，服务继续跑。
rem 再双击一次就是停止。

cd /d "%~dp0"

set "PIDFILE=.server.pid"
set "PORT=4173"
set "URL=http://127.0.0.1:%PORT%/"
set "LOG=.server.log"

where python >nul 2>nul
if errorlevel 1 (
  echo 没有找到 Python。
  echo 请到 https://www.python.org/downloads/ 安装 Python 3，
  echo 安装时务必勾选 "Add Python to PATH"，装完再双击本文件。
  echo
  pause
  exit /b 1
)

rem 服务是否活着：PID 文件里的进程在不在 + 端口能不能应答。
rem 只看 PID 不够——进程可能卡死但没退出，那种情况要杀掉重起。
set "OLDPID="
set "ALIVE=0"
if exist "%PIDFILE%" (
  for /f "usebackq delims=" %%p in ("%PIDFILE%") do set "OLDPID=%%p"
)
if defined OLDPID (
  tasklist /FI "PID eq !OLDPID!" 2>nul | find /I "!OLDPID!" >nul
  if not errorlevel 1 (
    curl -sf -o nul --max-time 3 "%URL%" >nul 2>nul
    if not errorlevel 1 set "ALIVE=1"
  )
)

if "!ALIVE!"=="1" (
  echo 工坊星图已经在运行：%URL%
  echo 这次双击当作「停止」。
  echo
  taskkill /PID !OLDPID! /F >nul 2>nul
  del "%PIDFILE%" >nul 2>nul
  echo 已停止。下次要开，再双击这个文件。
  echo
  pause
  exit /b 0
)

rem 到达这里：没在跑。清掉失效的 PID 文件再起。
del "%PIDFILE%" >nul 2>nul

rem 端口上有人在应答但不是我们记录的实例（别处启动的、或 PID 文件丢了）。
rem 以前这里只提示一句就退出，想停停不掉、想开被占着。
rem 现在按端口找占用者并问清楚再停，与 macOS 那份脚本行为一致。
set "PORTBUSY=0"
curl -sf -o nul --max-time 2 "%URL%" >nul 2>nul
if not errorlevel 1 set "PORTBUSY=1"
if "!PORTBUSY!"=="1" (
  echo 端口 %PORT% 上已经有工坊星图在运行（不是这个脚本记录的那个实例）。
  echo.
  set /p "ANS=要停止它吗？输入 y 停止，直接回车则只打开页面："
  if /I "!ANS!"=="y" (
    echo 正在停止…
    for /f "tokens=5" %%q in ('netstat -ano ^| findstr ":%PORT%" ^| findstr "LISTENING"') do (
      taskkill /PID %%q /F >nul 2>nul
    )
    echo 已停止。再双击一次即可重新启动。
  ) else (
    start "" "%URL%"
  )
  echo.
  pause
  exit /b 0
)

echo 正在启动工坊星图…
rem pythonw：不产生控制台窗口，服务独立于这个批处理继续跑。
start "" /b pythonw server.py --port %PORT% >"%LOG%" 2>&1

rem 记下这次起的所有 pythonw 进程号里最新的那个。
rem 简化做法：起完立刻查一次，取第一个 PID 写进文件。
for /f "tokens=2" %%p in ('tasklist /FI "IMAGENAME eq pythonw.exe" /FO LIST ^| find "PID:"') do (
  if not defined NEWPID set "NEWPID=%%p"
)
if defined NEWPID echo !NEWPID!>"%PIDFILE%"

rem 最多等 10 秒确认端口起来（首次启动要扫描，可能慢）。
set "READY=0"
for /l %%i in (1,1,20) do (
  if "!READY!"=="0" (
    curl -sf -o nul --max-time 2 "%URL%" >nul 2>nul
    if not errorlevel 1 set "READY=1"
  )
)

echo.
if "!READY!"=="0" (
  echo 启动似乎没成功。以下是 %LOG% 的最后几行：
  echo ----------------------------------------
  if exist "%LOG%" type "%LOG%"
  echo ----------------------------------------
  echo 常见原因：端口 %PORT% 被别的程序占用了。
  echo 换端口启动：python server.py --port 4174
) else (
  echo 已启动：%URL%
  echo 这个窗口可以直接关掉，服务会继续在后台运行。
  echo.
  echo 要停止：再双击一次这个文件。
  echo 看日志：%LOG%
  start "" "%URL%"
)

echo.
pause
