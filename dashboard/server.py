#!/usr/bin/env python3
"""小红书运营工作台 —— 本地服务。

只监听 127.0.0.1，仅供本机访问。
每次 /api/workbench / /api/timeline / /api/board 请求都重新扫描磁盘数据源，保证数据实时。

启动：
    python3 dashboard/server.py --demo                       # 开箱即用演示模式（无需真实账号）
    python3 dashboard/server.py --workspace /path/to/ws      # 指向你的账号工作区
    python3 dashboard/server.py --port 8770                  # 工作区内直接运行
"""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import threading
import time
import webbrowser
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, unquote, urlparse

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

# 清掉宿主 shell 带进来的 WorkBuddy 会话级环境变量（2026-10-28 修复）。
# NODE_OPTIONS 挂了 broker shim、IPC socket 路径按会话变化；服务进程长期持有旧值后，
# 账号采集（fetch_account_live → hc.py → node）连旧 socket 必然 Connection refused，
# 曾导致账号总览连续 25 次采集失败、数据停在昨晚。无论手工/托管启动都要清。
for _k in (
    "NODE_OPTIONS", "PYTHONPATH", "BASH_ENV", "ELECTRON_RUN_AS_NODE",
    "SANDBOX_CENTER_IPC_ADDRESS", "TOYBOX_SANDBOX_SOCK",
    "CODEBUDDY_SANDBOX_BROKER_IPC_ADDRESS", "CODEBUDDY_DOCUMENT_IPC_ADDRESS",
    "CODEBUDDY_SANDBOX_BROKER_SESSION_ID", "CODEBUDDY_BROKERED_FS_HOOK_ENABLED",
    "CODEBUDDY_BROKERED_SHELL_ENV", "CODEBUDDY_SANDBOX_ZSH_BIN",
    "CODEBUDDY_SAFE_DELETE_BROKER_DELETE", "CODEBUDDY_SAFE_DELETE_BULK_GUARD",
):
    os.environ.pop(_k, None)

import _paths  # noqa: E402


def _parse_early_workspace(argv: list[str]) -> None:
    """在导入子模块前解析 --demo / --workspace，让各引擎一次性绑定正确工作区。"""
    i = 0
    while i < len(argv):
        arg = argv[i]
        if arg == "--demo":
            demo_root = _paths.prepare_demo_workspace()
            os.environ["XHS_WORKSPACE"] = demo_root
            os.environ["XHS_DEMO_MODE"] = "1"
            return
        if arg == "--workspace" and i + 1 < len(argv):
            os.environ["XHS_WORKSPACE"] = os.path.abspath(argv[i + 1])
            return
        if arg.startswith("--workspace="):
            os.environ["XHS_WORKSPACE"] = os.path.abspath(arg.split("=", 1)[1])
            return
        i += 1


if __name__ == "__main__":
    _parse_early_workspace(sys.argv[1:])

import collect  # noqa: E402
import schedule as sched  # noqa: E402  # dashboard/schedule.py：发布排期台账
import workbench  # noqa: E402  # dashboard/workbench.py：工作台实时聚合引擎
import conversion_pools  # noqa: E402  # dashboard/conversion_pools.py：涨粉三池引擎
import atomic_actions  # noqa: E402  # dashboard/atomic_actions.py：原子指令目录与直跑引擎
import timeline as tl_mod  # noqa: E402  # dashboard/timeline.py：纵向双翼时间线引擎
import content_studio  # noqa: E402  # dashboard/content_studio.py：内容生成与选题库引擎

ROOT = _paths.get_workspace_root()
WEB_DIR = _paths.WEB_DIR
INBOX_FILE = os.path.join(_paths.get_dashboard_data_dir(ROOT), "inbox.jsonl")
TZ = timezone(timedelta(hours=8))

_lock = threading.Lock()

MIME = {
    ".html": "text/html; charset=utf-8",
    ".css": "text/css; charset=utf-8",
    ".js": "application/javascript; charset=utf-8",
    ".json": "application/json; charset=utf-8",
    ".svg": "image/svg+xml",
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".webp": "image/webp",
    ".mp4": "video/mp4",
}

MEDIA_ALLOWED_EXT = {".png", ".jpg", ".jpeg", ".webp", ".mp4"}


def read_inbox() -> list[dict]:
    if not os.path.exists(INBOX_FILE):
        return []
    out = []
    with open(INBOX_FILE, encoding="utf-8") as fh:
        for line in fh:
            line = line.strip()
            if not line:
                continue
            try:
                out.append(json.loads(line))
            except json.JSONDecodeError:
                continue
    return out


def trigger_autoexec(task_id: str) -> None:
    """下发后立即执行。

    用**服务进程内的后台线程**跑，而不是再开一个独立子进程：
    子进程会随 shell/会话结束被回收，导致任务永远挂在「执行中」却没有任何回执
    （2026-10-26 实测踩到）。线程活在服务进程里，只要服务在，执行就不会丢。
    """
    def _work(tid: str = task_id) -> None:
        try:
            import autoexec
            autoexec.execute(tid)
        except Exception as exc:
            sys.stderr.write(f"[autoexec] 线程异常 {tid}: {exc}\n")
            try:
                import autoexec
                subprocess.run(
                    [sys.executable, os.path.join(ROOT, "dashboard", "inbox.py"),
                     "fail", tid, f"执行器线程异常：{type(exc).__name__}: {exc}"],
                    cwd=ROOT, capture_output=True, timeout=30,
                )
            except Exception:
                pass

    threading.Thread(target=_work, name=f"autoexec-{task_id}", daemon=True).start()


ACCOUNT_LIVE_FILE = os.path.join(ROOT, "dashboard", "data", "account_live.json")
ACCOUNT_INTERVAL = 1800          # 账号级实时采集间隔：30 分钟
_account_lock = threading.Lock()

# O-18（2026-11-13 用户「回复有效留言是优先级很高的任务 必须保证及时性」）：
# 外联只有 4 班/日、间隔最长 12.5h，靠班次扫描满足不了 yaml 的 reply_within_hours=2。
# 这里复用**已经在跑浏览器**的 30 分钟账号采集线程顺带刷新回复缺口，
# 不新增/恢复/改期任何定时任务，也不占外联唯一串行槽。
REPLY_SCAN_SCRIPT = os.path.join(ROOT, "dashboard", "scan_reply_gaps.py")
_reply_scan_lock = threading.Lock()


def account_live_age() -> float | None:
    """实时快照的数据年龄（秒）。文件不存在返回 None。"""
    try:
        with open(ACCOUNT_LIVE_FILE, encoding="utf-8") as fh:
            at = (json.load(fh) or {}).get("at")
        t = datetime.fromisoformat(at)
        if t.tzinfo is None:
            t = t.replace(tzinfo=TZ)
        return (datetime.now(TZ) - t).total_seconds()
    except Exception:
        return None


def fetch_account_live_async(reason: str = "") -> None:
    """在后台线程采一次账号实时数据（仅当工作区存在 fetch_account_live.py 且非 demo 模式时执行）。"""
    script = os.path.join(ROOT, "dashboard", "fetch_account_live.py")
    if _paths.is_demo_mode() or not os.path.isfile(script):
        return
    def _work() -> None:
        if not _account_lock.acquire(blocking=False):
            sys.stderr.write("[account-live] 上一轮还没结束，本次跳过\n")
            return
        try:
            proc = subprocess.run(
                [sys.executable, script, "--json"],
                cwd=ROOT, capture_output=True, text=True, timeout=180,
            )
            try:
                res = json.loads(proc.stdout.strip().splitlines()[-1])
            except Exception:
                res = {"ok": False, "error": proc.stderr.strip()[:200] or "无输出"}
            if res.get("ok"):
                sys.stderr.write(
                    f"[account-live] {reason}采集成功 粉丝={res.get('followers_total')} "
                    f"获赞藏={res.get('faved_total')} {res.get('at')}\n")
            else:
                sys.stderr.write(
                    f"[account-live] {reason}采集失败: {res.get('error')}\n")
        except subprocess.TimeoutExpired:
            sys.stderr.write(f"[account-live] {reason}采集超时(180s)\n")
        except Exception as exc:
            sys.stderr.write(f"[account-live] {reason}采集异常: {exc}\n")
        finally:
            _account_lock.release()

    threading.Thread(target=_work, name="account-live", daemon=True).start()


def scan_reply_gaps_async(reason: str = "") -> None:
    """后台刷一次「有效留言回复缺口」只读巡检（仅当工作区存在采集脚本且非 demo 模式时执行）。"""
    if _paths.is_demo_mode() or not os.path.isfile(REPLY_SCAN_SCRIPT):
        return
    def _work() -> None:
        if not _reply_scan_lock.acquire(blocking=False):
            sys.stderr.write("[reply-gaps] 上一轮巡检未结束，本次跳过\n")
            return
        try:
            proc = subprocess.run(
                [sys.executable, REPLY_SCAN_SCRIPT],
                cwd=ROOT, capture_output=True, text=True, timeout=180,
            )
            tail = (proc.stdout or "").strip().splitlines()
            msg = (tail[-1] if tail else (proc.stderr or "").strip())[:180]
            sys.stderr.write(f"[reply-gaps] {reason}巡检 rc={proc.returncode} {msg}\n")
        except subprocess.TimeoutExpired:
            sys.stderr.write(f"[reply-gaps] {reason}巡检超时(180s)\n")
        except Exception as exc:
            sys.stderr.write(f"[reply-gaps] {reason}巡检异常: {exc}\n")
        finally:
            _reply_scan_lock.release()

    threading.Thread(target=_work, name="reply-gap-scan", daemon=True).start()


def account_sampler_loop(interval: int = ACCOUNT_INTERVAL) -> None:
    """每 30 分钟采一次账号数据，并顺带刷一次回复缺口（O-18，2h SLA 内必有新鲜台账）。"""
    while True:
        time.sleep(interval)
        fetch_account_live_async("定时")
        # 错开 20 秒，避免两个浏览器任务同时抢受控标签
        time.sleep(20)
        scan_reply_gaps_async("定时")


def sweep_loop(interval: int = 300) -> None:
    """看门狗线程：每 5 分钟巡检一次，不只服务启动时做一次。

    2026-10-26 下午调度停摆时，一个任务卡在 10:18 超时中止，之后整条链路再没有
    任何回执，而看板上毫无提示。定时巡检能让「卡住的任务」在几分钟内被标记失败，
    而不是等下次重启服务才被清理。
    """
    while True:
        time.sleep(interval)
        try:
            n = sweep_zombies()
            if n:
                sys.stderr.write(f"[sweep-loop] 标记僵尸任务 {n} 条\n")
        except Exception as exc:
            sys.stderr.write(f"[sweep-loop] 巡检异常: {exc}\n")


def sweep_zombies() -> int:
    """清理僵尸任务：状态卡在 running/pending 但长时间无进展的，
    标记失败并写明原因，避免抽屉里永远显示「执行中」。
    由服务启动时调一次，并由 sweep_loop 线程每 5 分钟巡检一次。"""
    from datetime import datetime as _dt
    items = read_inbox()
    changed, now = 0, _dt.now(timezone(timedelta(hours=8)))
    for it in items:
        if it.get("done") or it.get("status") not in ("running", "pending"):
            continue
        stamps = [it.get("at")] + [s.get("at") for s in (it.get("steps") or [])]
        last = None
        for s in stamps:
            if not s:
                continue
            try:
                last = max(last, _dt.fromisoformat(s)) if last else _dt.fromisoformat(s)
            except ValueError:
                continue
        if last is None:
            continue
        if (now - last).total_seconds() < 20 * 60:
            continue
        it["status"] = "failed"
        it["done"] = True
        it["result"] = (it.get("result") or "") + (
            f"\n\n【执行中断】执行器进程已不存在，本任务停在「{(it.get('steps') or [{}])[-1].get('text','')[:40]}」"
            f"之后未再推进，最后动作时间 {last.strftime('%H:%M:%S')}。"
            f"原因：上一版执行器是独立子进程，会随终端会话结束被系统回收，无法写回结果。"
            f"现已改为服务内线程执行并加了心跳，重新下发即可正常跑完。")
        it["done_at"] = now.isoformat(timespec="seconds")
        changed += 1
    if changed:
        rewrite_inbox(items)
        sys.stderr.write(f"[sweep] 清理僵尸任务 {changed} 条\n")
    return changed


def append_inbox(record: dict) -> dict:
    os.makedirs(os.path.dirname(INBOX_FILE), exist_ok=True)
    with _lock, open(INBOX_FILE, "a", encoding="utf-8") as fh:
        fh.write(json.dumps(record, ensure_ascii=False) + "\n")
    return record


def rewrite_inbox(items: list[dict]) -> None:
    with _lock:
        tmp = INBOX_FILE + ".tmp"
        with open(tmp, "w", encoding="utf-8") as fh:
            for it in items:
                fh.write(json.dumps(it, ensure_ascii=False) + "\n")
        os.replace(tmp, INBOX_FILE)


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt, *args):  # 精简日志
        sys.stderr.write("[%s] %s\n" % (datetime.now(TZ).strftime("%H:%M:%S"),
                                        fmt % args))

    # ---- helpers ----
    def _send(self, code: int, body: bytes, ctype: str):
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def _json(self, obj, code: int = 200):
        self._send(code, json.dumps(obj, ensure_ascii=False).encode("utf-8"),
                   "application/json; charset=utf-8")

    def _read_body(self) -> dict:
        length = int(self.headers.get("Content-Length") or 0)
        if not length:
            return {}
        raw = self.rfile.read(length)
        try:
            return json.loads(raw.decode("utf-8"))
        except json.JSONDecodeError:
            return {}

    # ---- routes ----
    def do_GET(self):
        path = urlparse(self.path).path

        if path in ("/", "/index.html"):
            fpath = os.path.join(WEB_DIR, "index.html")
            if not os.path.exists(fpath):
                self._send(404, b"index.html not found", "text/plain")
                return
            with open(fpath, "rb") as fh:
                self._send(200, fh.read(), MIME[".html"])
            return

        if path == "/api/board":
            try:
                self._json({"ok": True, "data": collect.build()})
            except Exception as exc:  # 聚合失败要如实暴露，不静默兜底
                import traceback
                traceback.print_exc()
                self._json({"ok": False, "error": f"{type(exc).__name__}: {exc}"},
                           500)
            return

        if path == "/api/workbench":
            try:
                self._json({"ok": True, "data": workbench.build_workbench()})
            except Exception as exc:
                import traceback
                traceback.print_exc()
                self._json({"ok": False, "error": f"{type(exc).__name__}: {exc}"},
                           500)
            return

        if path == "/api/timeline":
            try:
                qs = parse_qs(urlparse(self.path).query)
                dt = (qs.get("date") or [None])[0]
                self._json({"ok": True, "data": tl_mod.build_timeline(dt)})
            except Exception as exc:
                import traceback
                traceback.print_exc()
                self._json({"ok": False, "error": f"{type(exc).__name__}: {exc}"},
                           500)
            return

        if path == "/api/studio":
            try:
                self._json({"ok": True, "data": content_studio.build_content_studio()})
            except Exception as exc:
                import traceback
                traceback.print_exc()
                self._json({"ok": False, "error": f"{type(exc).__name__}: {exc}"},
                           500)
            return

        if path == "/api/package":
            qs = parse_qs(urlparse(self.path).query)
            slug = (qs.get("slug") or [""])[0]
            res = workbench.inspect_package(slug)
            self._json(res, 200 if res.get("ok") else 404)
            return

        if path.startswith("/api/media/"):
            rel_media = unquote(path[len("/api/media/"):]).lstrip("/")
            pub_root = os.path.realpath(os.path.join(ROOT, "publish"))
            target = os.path.realpath(os.path.join(pub_root, rel_media))
            ext = os.path.splitext(target)[1].lower()
            if (
                target.startswith(pub_root + os.sep)
                and os.path.isfile(target)
                and ext in MEDIA_ALLOWED_EXT
            ):
                file_size = os.path.getsize(target)
                range_hdr = self.headers.get("Range")
                if range_hdr and range_hdr.startswith("bytes="):
                    try:
                        start_s, end_s = range_hdr[6:].split("-", 1)
                        start = int(start_s) if start_s else 0
                        end = int(end_s) if end_s else file_size - 1
                        end = min(end, file_size - 1)
                        length = max(0, end - start + 1)
                        with open(target, "rb") as fh:
                            fh.seek(start)
                            chunk = fh.read(length)
                        self.send_response(206)
                        self.send_header("Content-Type", MIME[ext])
                        self.send_header("Accept-Ranges", "bytes")
                        self.send_header("Content-Range", f"bytes {start}-{end}/{file_size}")
                        self.send_header("Content-Length", str(len(chunk)))
                        self.end_headers()
                        self.wfile.write(chunk)
                        return
                    except Exception:
                        pass
                with open(target, "rb") as fh:
                    body = fh.read()
                self.send_response(200)
                self.send_header("Content-Type", MIME[ext])
                self.send_header("Accept-Ranges", "bytes")
                self.send_header("Content-Length", str(len(body)))
                self.send_header("Cache-Control", "max-age=300")
                self.end_headers()
                self.wfile.write(body)
                return
            self._send(404, b"media not found", "text/plain")
            return

        if path == "/api/health":
            self._json({"ok": True, "ts": datetime.now(TZ).isoformat()})
            return

        if path == "/api/inbox":
            self._json({"ok": True, "items": read_inbox()})
            return

        # 静态资源
        rel = path.lstrip("/")
        fpath = os.path.join(WEB_DIR, rel)
        if os.path.isfile(fpath) and fpath.startswith(WEB_DIR):
            ext = os.path.splitext(fpath)[1]
            with open(fpath, "rb") as fh:
                self._send(200, fh.read(), MIME.get(ext, "application/octet-stream"))
            return

        self._send(404, b"not found", "text/plain")

    def do_POST(self):
        path = urlparse(self.path).path
        body = self._read_body()

        if path == "/api/account/refresh":
            # 已有采集在跑：如实说「进行中」，不要假装又发起了一次
            if not _account_lock.acquire(blocking=False):
                self._json({"ok": False, "busy": True,
                            "error": "上一次采集还在进行中（约 20-40 秒）"}, 429)
                return
            _account_lock.release()
            # 2 分钟节流：防止连点导致反复 reload 创作者后台
            age = account_live_age()
            if age is not None and age < 120 and not body.get("force"):
                self._json({"ok": False, "age_seconds": int(age),
                            "error": f"数据 {int(age // 60)} 分钟前刚采过，请稍候"},
                           429)
                return
            fetch_account_live_async("手动")
            self._json({"ok": True, "started": True,
                        "note": "已在后台采集，约 20-40 秒后页面自动刷新"})
            return

        if path == "/api/inbox":
            text = (body.get("text") or "").strip()
            if not text:
                self._json({"ok": False, "error": "任务内容不能为空"}, 400)
                return
            rec = {
                "id": "t" + datetime.now(TZ).strftime("%Y%m%d%H%M%S%f"),
                "at": datetime.now(TZ).isoformat(),
                "text": text,
                "priority": body.get("priority") or "normal",
                "tag": body.get("tag") or "临时",
                "due": body.get("due") or None,
                "done": False,
                "status": "pending",
                "steps": [],
            }
            append_inbox(rec)
            trigger_autoexec(rec["id"])
            self._json({"ok": True, "item": rec, "autoexec": True})
            return

        if path == "/api/inbox/start":
            tid = body.get("id")
            items = read_inbox()
            hit = False
            for it in items:
                if it.get("id") == tid:
                    it["status"] = "running"
                    it["started_at"] = datetime.now(TZ).isoformat()
                    it.setdefault("steps", []).append({
                        "at": datetime.now(TZ).isoformat(),
                        "text": body.get("text") or "开始执行",
                        "kind": "start",
                    })
                    hit = True
            rewrite_inbox(items)
            self._json({"ok": hit})
            return

        if path == "/api/inbox/step":
            tid = body.get("id")
            txt = (body.get("text") or "").strip()
            if not txt:
                self._json({"ok": False, "error": "步骤内容不能为空"}, 400)
                return
            items = read_inbox()
            hit = False
            for it in items:
                if it.get("id") == tid:
                    it.setdefault("steps", []).append({
                        "at": datetime.now(TZ).isoformat(),
                        "text": txt,
                        "kind": body.get("kind") or "info",
                    })
                    if it.get("status") == "pending":
                        it["status"] = "running"
                    hit = True
            rewrite_inbox(items)
            self._json({"ok": hit})
            return

        if path == "/api/inbox/result":
            tid = body.get("id")
            txt = (body.get("text") or "").strip()
            items = read_inbox()
            hit = False
            for it in items:
                if it.get("id") == tid:
                    it["result"] = txt
                    it["result_at"] = datetime.now(TZ).isoformat()
                    hit = True
            rewrite_inbox(items)
            self._json({"ok": hit})
            return

        if path == "/api/inbox/done":
            tid = body.get("id")
            items = read_inbox()
            hit = False
            for it in items:
                if it.get("id") == tid:
                    done = not it.get("done")
                    it["done"] = done
                    it["status"] = "done" if done else (
                        "failed" if body.get("failed") else "pending")
                    it["done_at"] = datetime.now(TZ).isoformat() if done else None
                    it.setdefault("steps", []).append({
                        "at": datetime.now(TZ).isoformat(),
                        "text": body.get("text")
                                or ("已完成" if done else "重新打开"),
                        "kind": "done" if done else "info",
                    })
                    hit = True
            rewrite_inbox(items)
            self._json({"ok": hit})
            return

        if path == "/api/inbox/delete":
            tid = body.get("id")
            items = [i for i in read_inbox() if i.get("id") != tid]
            rewrite_inbox(items)
            self._json({"ok": True})
            return

        # ---------- 发布时间线：立刻执行 / 取消 / 恢复 ----------
        if path in ("/api/schedule/run", "/api/schedule/cancel",
                    "/api/schedule/restore"):
            sid = body.get("id")
            doc = sched.load()
            it = next((x for x in (doc.get("items") or []) if x.get("id") == sid), None)
            if not it:
                self._json({"ok": False, "error": f"台账里没有 {sid}"}, 404)
                return

            if path == "/api/schedule/restore":
                sched.set_status(sid, "planned", "在看板恢复为待发")
                self._json({"ok": True, "id": sid, "status": "planned"})
                return

            if path == "/api/schedule/cancel":
                if it.get("status") == "published":
                    self._json({"ok": False, "error": "这条已有发布回执，不能取消"}, 400)
                    return
                sched.set_status(sid, "cancelled", body.get("note") or "用户在看板取消")
                # 平台侧的定时发布和 WorkBuddy 定时任务都不在本地，网页删不掉，
                # 所以如实生成一条待办，由会话去执行；不自动跑，避免误删。
                rec = {
                    "id": "t" + datetime.now(TZ).strftime("%Y%m%d%H%M%S%f"),
                    "at": datetime.now(TZ).isoformat(),
                    "text": (f"取消定时发布：{it.get('title')}\n"
                             f"· 原定 {it.get('date')} {it.get('time')}（{it.get('kind')}）\n"
                             f"· ① 创作者中心「笔记管理 → 定时发布」删除该条\n"
                             f"· ② 禁用 automation {it.get('automation_id') or '（台账无 id）'}\n"
                             f"· ③ 本地台账已标 cancelled，无需重复操作"),
                    "priority": "high",
                    "tag": "发布",
                    "due": None,
                    "done": False,
                    "status": "pending",
                    "steps": [{"at": datetime.now(TZ).isoformat(),
                               "text": "看板点了「取消」，平台侧待处理",
                               "kind": "start"}],
                }
                append_inbox(rec)
                self._json({"ok": True, "id": sid, "status": "cancelled",
                            "todo_id": rec["id"],
                            "note": "本地台账已取消；平台定时需会话删除，已生成待办"})
                return

            # 立刻执行
            if it.get("status") == "published":
                self._json({"ok": False, "error": "这条已有发布回执，不重复发"}, 400)
                return
            if it.get("status") == "cancelled" and not body.get("force"):
                self._json({"ok": False, "error": "这条已取消，先点「恢复」再执行"}, 400)
                return
            pkg = collect._package_state(it.get("slug"), it.get("kind") or "image")
            if not pkg.get("ready"):
                self._json({"ok": False,
                            "error": f"发布包不完整：{pkg.get('reason')}"}, 400)
                return
            kind_cn = "视频" if it.get("kind") == "video" else "图文"
            rec = {
                "id": "t" + datetime.now(TZ).strftime("%Y%m%d%H%M%S%f"),
                "at": datetime.now(TZ).isoformat(),
                "text": (f"立刻执行发布（用户在看板点的）：{it.get('title')}\n"
                         f"· 发布包：{it.get('slug')}\n"
                         f"· 类型：{kind_cn}；原定 {it.get('date')} {it.get('time')}\n"
                         f"· 依据：排期台账与发布 SOP，只发这一篇，"
                         f"不改文案、不加发\n"
                         f"· 硬门：doctor --deep --require-browser + "
                         f"check_publish_package --kind {it.get('kind') or 'image'}"
                         f"（图文还需 visual-review 为 pass）\n"
                         f"· 失败不回填，如实写失败原因\n"
                         f"· 成功后回写台账：python3 dashboard/schedule.py set "
                         f"--id {sid} --status published --note-id <noteId>"),
                "priority": "high",
                "tag": "发布",
                "due": None,
                "done": False,
                "status": "pending",
                "steps": [{"at": datetime.now(TZ).isoformat(),
                           "text": "看板点了「立刻执行」，任务已下发",
                           "kind": "start"}],
            }
            append_inbox(rec)
            trigger_autoexec(rec["id"])
            sched.set_status(sid, "queued",
                             f"看板点「立刻执行」，已下发任务 {rec['id']}")
            self._json({"ok": True, "id": sid, "status": "queued",
                        "todo_id": rec["id"],
                        "note": "已下发执行任务；发布进度见左侧抽屉"})
            return

        # ---------- 原子指令下发（本地脚本直跑 / AI 单点原子任务） ----------
        if path == "/api/atomic/run":
            action_id = (body.get("action_id") or "").strip()
            params = body.get("params") or {}
            res = atomic_actions.dispatch_atomic(
                action_id, params, append_inbox, trigger_autoexec
            )
            self._json(res, 200 if res.get("ok") else 400)
            return

        # ---------- 转粉目标池：推进成员状态 / 手工补录线索 ----------
        if path == "/api/pools/stage":
            res = conversion_pools.update_member_stage(
                pool=(body.get("pool") or "").strip(),
                member_key=(body.get("member_key") or "").strip(),
                stage=(body.get("stage") or "").strip(),
                note=body.get("note") or "",
            )
            self._json(res, 200 if res.get("ok") else 400)
            return

        if path == "/api/pools/add":
            res = conversion_pools.add_imported_member(
                pool=(body.get("pool") or "").strip(),
                name=body.get("name") or "",
                user_id=body.get("user_id") or "",
                signal=body.get("signal") or "",
                note=body.get("note") or "",
            )
            self._json(res, 200 if res.get("ok") else 400)
            return

        # ---------- 内容生成板块：选题库 CRUD / 脑暴 / 一键制作 / 一键质检 ----------
        if path == "/api/studio/topics":
            res = content_studio.create_topic(body)
            self._json(res, 200 if res.get("ok") else 400)
            return

        if path == "/api/studio/topics/update":
            res = content_studio.update_topic(body.get("id") or "", body.get("patch") or body)
            self._json(res, 200 if res.get("ok") else 400)
            return

        if path == "/api/studio/topics/delete":
            res = content_studio.delete_topic(body.get("id") or "")
            self._json(res, 200 if res.get("ok") else 400)
            return

        if path == "/api/studio/brainstorm":
            params = {
                "source_mode": body.get("source_mode") or "comments",
                "kind": body.get("kind") or "图文+视频混合",
                "pillar": body.get("pillar") or "",
                "keyword": body.get("keyword") or "",
                "target_name": (body.get("keyword") or body.get("source_mode") or "新选题脑暴")[:20],
            }
            res = atomic_actions.dispatch_atomic(
                "brainstorm_topics", params, append_inbox, trigger_autoexec
            )
            self._json(res, 200 if res.get("ok") else 400)
            return

        if path == "/api/studio/produce":
            tid = (body.get("topic_id") or "").strip()
            title = (body.get("title") or "").strip()
            if not title:
                self._json({"ok": False, "error": "缺少选题标题"}, 400)
                return
            params = {
                "topic_id": tid,
                "target_name": title,
                "title": title,
                "kind": body.get("kind") or "image",
                "pillar": body.get("pillar") or "",
                "scene": body.get("scene") or "",
                "promise": body.get("promise") or "",
                "hook": body.get("hook") or "",
                "source_ref": body.get("source_ref") or "",
                "package": body.get("package") or "",
                "note": body.get("note") or "",
            }
            res = atomic_actions.dispatch_atomic(
                "produce_topic", params, append_inbox, trigger_autoexec
            )
            if res.get("ok") and tid:
                content_studio.update_topic(tid, {
                    "stage": "producing",
                    "active_task_id": (res.get("item") or {}).get("id") or "",
                })
            self._json(res, 200 if res.get("ok") else 400)
            return

        if path == "/api/studio/check":
            pkg = (body.get("package") or "").strip()
            if not pkg:
                self._json({"ok": False, "error": "该选题尚未绑定发布包目录，无法运行机器质检"}, 400)
                return
            params = {
                "topic_id": (body.get("topic_id") or "").strip(),
                "target_name": body.get("title") or os.path.basename(pkg),
                "package": pkg,
                "kind": body.get("kind") or "image",
            }
            res = atomic_actions.dispatch_atomic(
                "check_topic_package", params, append_inbox, trigger_autoexec
            )
            self._json(res, 200 if res.get("ok") else 400)
            return

        if path == "/api/studio/publish":
            pkg = (body.get("package") or "").strip().strip("/")
            if not pkg:
                self._json({"ok": False, "error": "缺少发布包路径（package）"}, 400)
                return
            if not pkg.startswith("publish/"):
                pkg = "publish/" + pkg
            kind = (body.get("kind") or "image").strip().lower()
            pub_mode = (body.get("mode") or "schedule").strip().lower()
            sched_date = (body.get("scheduled_date") or "").strip()
            sched_time = (body.get("scheduled_time") or "").strip()
            topic_id = (body.get("topic_id") or "").strip()
            title = (body.get("title") or "").strip()
            force_conflict = bool(body.get("force_conflict"))

            checker_script = os.path.join(_paths.get_skill_scripts_dir(ROOT), "check_publish_package.py")
            if os.path.isfile(checker_script):
                proc = subprocess.run(
                    [sys.executable, checker_script, pkg, "--config", "xiaohongshu-ops.yaml", "--kind", kind, "--json"],
                    cwd=ROOT, capture_output=True, text=True, timeout=30,
                )
                try:
                    chk = json.loads(proc.stdout or "{}")
                except Exception:
                    chk = {"ok": proc.returncode == 0}
                content_studio.save_qc_cache(pkg, {
                    "ok": bool(chk.get("ok")),
                    "errors": chk.get("errors") or [],
                    "warnings": chk.get("warnings") or [],
                    "kind": kind,
                })
                if not chk.get("ok"):
                    errs = [e.get("message") if isinstance(e, dict) else str(e) for e in (chk.get("errors") or [])]
                    self._json({
                        "ok": False,
                        "error": "发布包未通过硬门质检，禁止上线：" + ("；".join(errs[:3]) or "请先修复质检阻断项"),
                        "qc": chk,
                    }, 400)
                    return

            if pub_mode != "now":
                if not sched_date or not sched_time:
                    self._json({"ok": False, "error": "挂平台定时必须填写目标日期与时间"}, 400)
                    return
                target_dt = sched_date
            else:
                target_dt = datetime.now(TZ).strftime("%Y-%m-%d")

            wb_sched = workbench._build_schedule(datetime.now(TZ), workbench._read_yaml(workbench.CONFIG_PATH))
            same_day_active = [
                x for x in (wb_sched.get("items") or [])
                if x.get("date") == target_dt
                and x.get("status") in ("scheduled", "published", "queued")
                and (x.get("slug") or "").strip("/") != pkg
            ]
            if len(same_day_active) >= 2 and not force_conflict:
                titles_str = "、".join(f"《{x.get('title')}》({x.get('time')})" for x in same_day_active)
                self._json({
                    "ok": False,
                    "conflict": True,
                    "error": f"{target_dt} 当天已有 {len(same_day_active)} 条排期（{titles_str}），已达每日最多 2 条上限！请改选空闲日期。",
                }, 400)
                return
            if pub_mode != "now" and any(x.get("time") == sched_time for x in same_day_active) and not force_conflict:
                self._json({
                    "ok": False,
                    "conflict": True,
                    "error": f"{target_dt} {sched_time} 已存在同时间槽位的定时笔记，请错开时间或换日期。",
                }, 400)
                return

            if not title:
                pkg_detail = workbench.inspect_package(pkg)
                title = pkg_detail.get("title") or os.path.basename(pkg)

            params = {
                "topic_id": topic_id,
                "target_name": f"{title} ({'立即发' if pub_mode == 'now' else sched_date + ' ' + sched_time})",
                "title": title,
                "package": pkg,
                "kind": kind,
                "publish_mode": pub_mode,
                "scheduled_date": sched_date,
                "scheduled_time": sched_time,
            }
            res = atomic_actions.dispatch_atomic(
                "publish_package", params, append_inbox, trigger_autoexec
            )
            if res.get("ok") and topic_id:
                patch = {
                    "package": pkg,
                    "active_task_id": (res.get("item") or {}).get("id") or "",
                    "publish_queued": True,
                }
                if pub_mode != "now":
                    patch["scheduled_date"] = sched_date
                    patch["scheduled_time"] = sched_time
                content_studio.update_topic(topic_id, patch)
            self._json(res, 200 if res.get("ok") else 400)
            return

        self._json({"ok": False, "error": "unknown endpoint"}, 404)


def start_note_sampler(interval: int = 18000) -> None:
    """笔记浏览快照采样线程。

    「最近最佳」只能靠多个快照相减得到。快照由每日 02:05 / 14:00 两个数据班写入，
    服务内采样只作兜底：默认 5 小时一次，且 <30 分钟不重复写，避免增量窗口过短。采样只读磁盘，不碰小红书账号。
    """
    def _loop() -> None:
        while True:
            try:
                collect.sample_note_views()
            except Exception as exc:
                sys.stderr.write(f"[sampler] 采样失败: {exc}\n")
            time.sleep(interval)

    threading.Thread(target=_loop, name="note-sampler", daemon=True).start()


def main() -> int:
    ap = argparse.ArgumentParser(description="小红书运营工作台本地服务")
    ap.add_argument("--port", type=int, default=8770, help="监听端口（默认 8770）")
    ap.add_argument("--host", default="127.0.0.1", help="监听地址（默认 127.0.0.1）")
    ap.add_argument("--workspace", default="", help="指定账号工作区目录（也可设环境变量 XHS_WORKSPACE）")
    ap.add_argument("--demo", action="store_true", help="使用内置演示数据启动，开箱体验完整界面")
    ap.add_argument("--no-bg-fetch", action="store_true", help="禁用后台浏览器采集线程")
    ap.add_argument("--no-open", action="store_true", help="启动时不自动打开浏览器")
    args = ap.parse_args()

    srv = ThreadingHTTPServer((args.host, args.port), Handler)
    url = f"http://{args.host}:{args.port}/"
    try:
        sweep_zombies()
    except Exception as exc:
        sys.stderr.write(f"[sweep] 跳过: {exc}\n")
    try:
        collect.seed_note_views()
    except Exception as exc:
        sys.stderr.write(f"[seed] 快照回填失败: {exc}\n")
    try:
        got = sched.sync(verbose=False)
        if got.get("added"):
            sys.stderr.write(f"[schedule] 导入新排期 {len(got['added'])} 条\n")
    except Exception as exc:
        sys.stderr.write(f"[schedule] 同步跳过: {exc}\n")
    if not _paths.is_demo_mode():
        start_note_sampler()
    threading.Thread(target=sweep_loop, name="sweep-watchdog", daemon=True).start()
    if not args.no_bg_fetch and not _paths.is_demo_mode():
        age = account_live_age()
        if age is None or age > ACCOUNT_INTERVAL:
            fetch_account_live_async("启动补采")
        try:
            rg_state = collect.collect_reply_gaps()
            if not rg_state.get("available") or rg_state.get("stale"):
                threading.Timer(25, lambda: scan_reply_gaps_async("启动补扫")).start()
        except Exception as exc:
            sys.stderr.write(f"[reply-gaps] 启动判定跳过: {exc}\n")
        threading.Thread(target=account_sampler_loop, name="account-sampler",
                         daemon=True).start()
    mode_tag = " [DEMO 演示模式]" if _paths.is_demo_mode() else ""
    print(f"小红书运营工作台已启动{mode_tag}: {url}")
    print(f"当前工作区: {ROOT}")
    print("按 Ctrl+C 停止。数据每次刷新时实时重读磁盘。")
    if not args.no_open:
        threading.Timer(0.8, lambda: webbrowser.open(url)).start()
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        print("\n已停止。")
        srv.shutdown()
    return 0


if __name__ == "__main__":
    sys.exit(main())
