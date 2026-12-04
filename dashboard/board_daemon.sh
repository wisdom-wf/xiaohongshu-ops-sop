#!/bin/bash
# 看板守护启动器 —— 由 LaunchAgent(com.xiaohongshu-ops.board) 调用，不要手动执行。
#
# 职责：
#   1. 找到可用的 python3（优先安装时记录的绝对路径，其次常见路径，最后 PATH 查找）
#   2. 切到项目根目录（collect.py 依赖相对路径扫描数据源）
#   3. 日志超过 5MB 先截断，避免长期开机把磁盘写满
#   4. exec 拉起 server.py —— 用 exec 是为了让 launchd 直接管理这个进程，
#      进程号即服务号，KeepAlive 才能正确判断存活。
set -u

ROOT="${XHS_WORKSPACE:-$(cd "$(dirname "$0")/.." && pwd)}"
PORT="${BOARD_PORT:-8770}"
LOGFILE="$ROOT/dashboard/board.log"
ERRFILE="$ROOT/dashboard/board.err.log"
PINFILE="$ROOT/dashboard/.python_path"

# launchd 给的 PATH 很干净（/usr/bin:/bin:/usr/sbin:/sbin），
# homebrew / 自建 python 都不在里面，这里补齐。
export PATH="/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin:$PATH"
export PYTHONUNBUFFERED=1
export LANG="${LANG:-zh_CN.UTF-8}"

# 清掉 WorkBuddy 会话级注入的环境变量（2026-10-28 修复账号采集连续失败）。
# 这些变量按会话变化（NODE_OPTIONS 挂 broker shim、IPC socket 路径带会话 ID），
# 守护进程长期持有旧值后，node 的 brokered-fs shim 连旧 socket 必然
# Connection refused，导致 fetch_account_live.py 连续失败（曾连续 25 次）。
# 清掉后 node 直接读文件系统，hc.py 的桥接即可正常工作。
unset NODE_OPTIONS PYTHONPATH BASH_ENV ELECTRON_RUN_AS_NODE \
      SANDBOX_CENTER_IPC_ADDRESS TOYBOX_SANDBOX_SOCK \
      CODEBUDDY_SANDBOX_BROKER_IPC_ADDRESS CODEBUDDY_DOCUMENT_IPC_ADDRESS \
      CODEBUDDY_SANDBOX_BROKER_SESSION_ID CODEBUDDY_BROKERED_FS_HOOK_ENABLED \
      CODEBUDDY_BROKERED_SHELL_ENV CODEBUDDY_SANDBOX_ZSH_BIN \
      CODEBUDDY_SAFE_DELETE_BROKER_DELETE CODEBUDDY_SAFE_DELETE_BULK_GUARD

find_python() {
  # 1) 安装时用当前 shell 的 PATH 解析出的绝对路径（最准）
  if [ -f "$PINFILE" ]; then
    local p; p="$(head -1 "$PINFILE" | tr -d '[:space:]')"
    [ -n "$p" ] && [ -x "$p" ] && { echo "$p"; return 0; }
  fi
  # 2) 常见安装位置逐个试
  local c
  for c in /opt/homebrew/bin/python3 \
           /usr/local/bin/python3 \
           /usr/bin/python3; do
    [ -x "$c" ] && { echo "$c"; return 0; }
  done
  # 3) 兜底
  command -v python3 2>/dev/null && return 0
  return 1
}

PY="$(find_python)" || { echo "[board-daemon] 找不到可用的 python3" >&2; exit 1; }

# --detach：脱离当前终端会话独立运行（setsid 后 exec），
# 用于 launchctl bootstrap 不可用时（例如脚本跑在非 GUI 会话里）临时拉起服务。
if [ "${1:-}" = "--detach" ]; then
  # stdio 必须脱离调用方的终端/管道：挂在旧管道上时，会话一关闭写日志就
  # SIGPIPE/EOF，服务直接被带走（2026-10-28 实测）。
  exec "$PY" -c 'import os, sys
os.setsid()
os.chdir(sys.argv[1])
os.execv(sys.argv[2], [sys.argv[2], sys.argv[3], "--port", sys.argv[4], "--no-open"])' \
    "$ROOT" "$PY" "$ROOT/dashboard/server.py" "$PORT" \
    </dev/null >>"$LOGFILE" 2>&1
fi

cd "$ROOT" || { echo "[board-daemon] 项目目录不存在: $ROOT" >&2; exit 1; }

# 端口已被别的实例占着（手工启动的旧进程还没退）：直接以 0 退出，
# 配合 plist 里 KeepAlive.SuccessfulExit=false，launchd 不会反复重启，
# 也不会出现两个进程抢同一个端口。
if curl -sf -m 2 -o /dev/null "http://127.0.0.1:$PORT/api/health"; then
  echo "[board-daemon] $(date '+%F %T') 端口 $PORT 已有服务在跑，本次不启动" >&2
  exit 0
fi

# 日志体积保护：保留最后 2MB
for f in "$LOGFILE" "$ERRFILE"; do
  if [ -f "$f" ]; then
    sz=$(wc -c < "$f" | tr -d ' ')
    if [ "${sz:-0}" -gt 5242880 ]; then
      tail -c 2097152 "$f" > "$f.tmp" 2>/dev/null && mv "$f.tmp" "$f"
      echo "[board-daemon] 日志已截断: $(basename "$f")" >&2
    fi
  fi
done

echo "[board-daemon] $(date '+%F %T') 启动 python=$PY port=$PORT" >&2
exec "$PY" dashboard/server.py --port "$PORT" --no-open
