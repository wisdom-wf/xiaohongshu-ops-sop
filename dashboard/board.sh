#!/bin/bash
# 小红书运营看板 启停脚本
#   ./dashboard/board.sh start          # 启动（默认 8770，自动打开浏览器）
#   ./dashboard/board.sh stop           # 停止
#   ./dashboard/board.sh status         # 查看状态
#   ./dashboard/board.sh restart        # 重启
#   ./dashboard/board.sh autostart on   # 开机/登录自动启动（LaunchAgent）
#   ./dashboard/board.sh autostart off  # 取消开机自启动
#
# 两种运行模式，脚本会自动识别：
#   托管模式（已执行过 autostart on）—— 由 launchd 管理，开机自启 + 崩溃自动拉起
#   手工模式（未注册 LaunchAgent）  —— nohup 后台起，随终端会话退出可能被回收
set -u
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
PORT="${BOARD_PORT:-8770}"
PIDFILE="$ROOT/dashboard/.board.pid"
LOGFILE="$ROOT/dashboard/board.log"
LABEL="com.xiaohongshu-ops.board"
GUID="gui/$(id -u)"
PLIST="$HOME/Library/LaunchAgents/$LABEL.plist"

# launchd 是否正在托管这个服务
managed() { launchctl print "$GUID/$LABEL" >/dev/null 2>&1; }
# 真正判活：探健康检查接口，而不是看 PID 文件（PID 文件会残留脏数据）
is_run() { curl -sf -m 3 -o /dev/null "http://127.0.0.1:$PORT/api/health"; }

wait_up() {
  local i
  for i in $(seq 1 20); do
    is_run && return 0
    sleep 0.5
  done
  return 1
}

do_start() {
  if managed; then
    launchctl enable "$GUID/$LABEL" 2>/dev/null
    if is_run; then
      echo "看板已在运行 → http://127.0.0.1:$PORT/  （launchd 托管，开机自启）"
    else
      launchctl kickstart -k "$GUID/$LABEL" 2>/dev/null
      if wait_up; then
        echo "已启动（launchd 托管）→ http://127.0.0.1:$PORT/"
      else
        echo "启动失败，查看日志：$ROOT/dashboard/board.err.log"; exit 1
      fi
    fi
    return 0
  fi

  if is_run; then
    echo "看板已在运行 → http://127.0.0.1:$PORT/"
    [ -f "$PLIST" ] && echo "（提示：自启动项已安装但 launchd 未加载，可执行 ./dashboard/board.sh autostart on 重新挂载）"
    return 0
  fi

  cd "$ROOT" || exit 1
  nohup python3 dashboard/server.py --port "$PORT" --no-open \
    >>"$LOGFILE" 2>&1 &
  echo $! > "$PIDFILE"
  if wait_up; then
    echo "已启动 → http://127.0.0.1:$PORT/  (PID $(cat "$PIDFILE"), 手工模式)"
    echo "（提示：手工模式关机/重启后不会自动拉起，执行 ./dashboard/board.sh autostart on 可开机自启）"
    open "http://127.0.0.1:$PORT/" 2>/dev/null || true
  else
    echo "启动失败，查看日志：$LOGFILE"
    rm -f "$PIDFILE"; exit 1
  fi
}

do_stop() {
  if managed; then
    launchctl bootout "$GUID/$LABEL" 2>/dev/null
    # 兜底：launchd 未及时回收时直接杀进程
    pkill -f "dashboard/server.py --port $PORT" 2>/dev/null
    echo "已停止（launchd 托管已卸载；下次登录仍会自启，彻底关闭用 autostart off）"
    rm -f "$PIDFILE"
    return 0
  fi
  if [ -f "$PIDFILE" ] && kill -0 "$(cat "$PIDFILE")" 2>/dev/null; then
    kill "$(cat "$PIDFILE")" && echo "已停止 (PID $(cat "$PIDFILE"))"
  else
    pkill -f "dashboard/server.py --port $PORT" 2>/dev/null && echo "已停止" || echo "未在运行"
  fi
  rm -f "$PIDFILE"
}

do_status() {
  if [ -f "$PLIST" ]; then
    echo "自启动项：已安装"
    managed && echo "launchd：已加载" || echo "launchd：未加载"
  else
    echo "自启动项：未安装（关机重启后不会自动启动）"
  fi
  if is_run; then
    echo "服务：运行中 → http://127.0.0.1:$PORT/"
    [ -f "$PIDFILE" ] && echo "PID：$(cat "$PIDFILE")"
  else
    echo "服务：未运行"
  fi
}

case "${1:-start}" in
  start)      do_start ;;
  stop)       do_stop ;;
  status)     do_status ;;
  restart)    do_stop; sleep 1; do_start ;;
  autostart)  exec "$ROOT/dashboard/autostart.sh" "${2:-status}" ;;
  *)
    echo "用法: $0 {start|stop|status|restart|autostart on|autostart off}"
    exit 1
    ;;
esac
