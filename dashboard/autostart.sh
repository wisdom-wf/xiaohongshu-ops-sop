#!/bin/bash
# 看板开机自启动管理（macOS LaunchAgent）
#
#   ./dashboard/autostart.sh on      # 安装并启动：登录即自动运行，崩了自动拉起
#   ./dashboard/autostart.sh off     # 卸载：停止服务并移除自启动项
#   ./dashboard/autostart.sh status  # 查看自启动状态
#   ./dashboard/autostart.sh reload  # 改了 plist / 代码后重载
set -u

ROOT="${XHS_WORKSPACE:-$(cd "$(dirname "$0")/.." && pwd)}"
LABEL="com.xiaohongshu-ops.board"
PLIST_DIR="$HOME/Library/LaunchAgents"
PLIST="$PLIST_DIR/$LABEL.plist"
DAEMON="$ROOT/dashboard/board_daemon.sh"
PORT=8770
GUID="gui/$(id -u)"

mkdir -p "$PLIST_DIR"

# plist 里不写 XML 注释：launchd 用 CFPropertyList 解析，注释虽合法但没好处，
# 排障时容易被误当成"解析失败"的原因。语义说明放这里：
#   RunAtLoad=true      登录即启动
#   KeepAlive.SuccessfulExit=false  异常退出才拉起；正常退出(0)不拉起，
#                       这样「端口已占用」的并发实例不会跟主实例打架
#   ThrottleInterval=10 崩溃重启最小间隔，避免狂重启
write_plist() {
  cat > "$PLIST" <<EOF
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>Label</key>
  <string>$LABEL</string>

  <key>ProgramArguments</key>
  <array>
    <string>/bin/bash</string>
    <string>$DAEMON</string>
  </array>

  <key>WorkingDirectory</key>
  <string>$ROOT</string>

  <key>RunAtLoad</key>
  <true/>
  <key>KeepAlive</key>
  <dict>
    <key>SuccessfulExit</key>
    <false/>
  </dict>
  <key>ThrottleInterval</key>
  <integer>10</integer>

  <key>EnvironmentVariables</key>
  <dict>
    <key>BOARD_PORT</key>
    <string>$PORT</string>
    <key>PATH</key>
    <string>/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin</string>
  </dict>

  <key>StandardOutPath</key>
  <string>$ROOT/dashboard/board.log</string>
  <key>StandardErrorPath</key>
  <string>$ROOT/dashboard/board.err.log</string>
</dict>
</plist>
EOF
}

loaded() { launchctl print "$GUID/$LABEL" >/dev/null 2>&1; }

do_on() {
  # 用当前 shell 的 PATH 解析 python3，写进 pin 文件供守护脚本使用
  local py
  py="$(command -v python3 || true)"
  [ -n "$py" ] && printf '%s\n' "$py" > "$ROOT/dashboard/.python_path"

  if [ ! -f "$DAEMON" ]; then
    echo "缺少守护脚本：$DAEMON"; exit 1
  fi
  chmod +x "$DAEMON"

  write_plist
  echo "已写入：$PLIST"

  # 先清掉可能存在的旧实例（忽略报错）
  launchctl bootout "$GUID/$LABEL" 2>/dev/null
  # ★ 必须 enable，绝不能 disable：disable 标记会持久化进 launchd 的 disabled 数据库，
  #   一旦被禁用，plist 在不在、RunAtLoad 是不是 true 全都不起作用 —— 重启后依然不加载。
  #   （旧版本这里误写成 disable，导致"开机自启动"从安装那天起就是坏的，只靠 nohup 顶着）
  launchctl enable "$GUID/$LABEL" 2>/dev/null

  rm -f "$ROOT/dashboard/.board.pid"   # 清掉手工模式的陈旧 PID

  # 尝试让 launchd 立即接管
  TOOK=0
  launchctl bootstrap "$GUID" "$PLIST" 2>/dev/null
  launchctl load -w "$PLIST" 2>/dev/null
  # 注意：launchctl load 即使失败（如非 GUI 会话报 EIO）退出码也是 0，
  # 必须用 print 真正查一次服务是否注册成功，不能只看返回码。
  if launchctl print "$GUID/$LABEL" >/dev/null 2>&1; then
    TOOK=1
    launchctl kickstart -k "$GUID/$LABEL" 2>/dev/null
  fi

  # launchctl 注册不进来（常见于脚本跑在非 GUI 会话里，bootstrap 报 EIO）时，
  # 用脱离会话的独立进程先把服务顶起来；plist 已落地，下次登录仍由 launchd 接管。
  if [ "$TOOK" -eq 0 ]; then
    echo "⚠️  本次会话无法向 launchd 注册（常见于沙箱 / 非图形会话，报 Bootstrap failed: 5）"
    echo "   已改用独立进程临时启动；plist 已落地且已 enable，下次图形登录时由 launchd 接管。"
    echo "   想现在就确认 launchd 能接管：在「终端.app」里执行一次  ./dashboard/autostart.sh on"
    nohup "$DAEMON" --detach >>"$ROOT/dashboard/board.log" 2>&1 &
  fi

  local ok=0
  for i in $(seq 1 20); do
    if curl -sf -m 3 -o /dev/null "http://127.0.0.1:$PORT/api/health"; then ok=1; break; fi
    sleep 0.5
  done

  if [ "$ok" -eq 1 ]; then
    echo "✅ 服务已运行 → http://127.0.0.1:$PORT/"
    if [ "$TOOK" -eq 1 ]; then
      echo "✅ 开机自启动已开启：登录后自动运行，崩溃自动拉起。"
    else
      echo "✅ 开机自启动项已安装：下次开机/登录时由 launchd 自动拉起（本次为临时进程）。"
    fi
  else
    echo "⚠️  自启动项已安装，但服务还没起来。看日志："
    echo "   tail -50 $ROOT/dashboard/board.err.log"
    echo "   tail -50 $ROOT/dashboard/board.log"
    exit 1
  fi
}

do_off() {
  launchctl bootout "$GUID/$LABEL" 2>/dev/null
  launchctl disable "$GUID/$LABEL" 2>/dev/null
  rm -f "$PLIST"
  # 兼容：plist 没了但仍驻留的情况
  pkill -f "dashboard/server.py --port $PORT" 2>/dev/null
  echo "✅ 已停止服务并移除开机自启动项"
}

do_status() {
  if [ -f "$PLIST" ]; then
    echo "自启动项：已安装  $PLIST"
  else
    echo "自启动项：未安装"
  fi
  if loaded; then
    echo "launchd 状态：已加载（$GUID/$LABEL）"
    launchctl print "$GUID/$LABEL" 2>/dev/null | grep -E "^\s+(state|pid|last exit status)" | sed 's/^/  /'
  else
    echo "launchd 状态：未加载"
  fi
  # 禁用标记是最隐蔽的坑：plist 在、RunAtLoad 也在，但被 disable 就永远不会加载，且跨重启保留
  if launchctl print-disabled "$GUID" 2>/dev/null | grep -q "\"$LABEL\" => disabled"; then
    echo "禁用标记：★ 已禁用 —— 开机自启动不会生效，执行 ./dashboard/autostart.sh on 修复"
  else
    echo "禁用标记：未禁用（正常）"
  fi
  if curl -sf -m 3 -o /dev/null "http://127.0.0.1:$PORT/api/health"; then
    echo "服务：运行中 → http://127.0.0.1:$PORT/"
  else
    echo "服务：未运行"
  fi
}

case "${1:-status}" in
  on)      do_on ;;
  off)     do_off ;;
  status)  do_status ;;
  reload)  do_off >/dev/null 2>&1; sleep 1; do_on ;;
  *)
    echo "用法: $0 {on|off|status|reload}"
    exit 1
    ;;
esac
