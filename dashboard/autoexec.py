#!/usr/bin/env python3
"""临时任务执行器 —— 实现「下发后立即执行」。

看板服务收到新任务时会拉起本脚本；本脚本唤起本地 claude CLI 去真正执行任务，
并在任务记录里实时写入步骤与结果。执行器失败/超时也会写入 fail 原因，
保证用户在抽屉里一定能看到反馈，不会「下发后没动静」。

用法：
    python3 dashboard/autoexec.py <task_id>
"""
from __future__ import annotations

import fcntl
import json
import os
import shutil
import signal
import subprocess
import sys
import time
from datetime import datetime, timedelta, timezone

import _paths

ROOT = _paths.get_workspace_root()
DASH_DATA = _paths.get_dashboard_data_dir(ROOT)
INBOX = os.path.join(DASH_DATA, "inbox.jsonl")
LOG = os.path.join(DASH_DATA, "autoexec.log")
LOCK = os.path.join(DASH_DATA, ".autoexec.lock")
TZ = timezone(timedelta(hours=8))
TIMEOUT = 600          # 单次任务最长 10 分钟（原 15 分钟；超时是今天调度停摆的导火索）
HEARTBEAT = 90         # CLI 超过 90 秒没有新进展就写一条心跳，避免用户看到「卡住没动静」
POLL = 5               # 看门狗轮询间隔（秒）
LOCK_WAIT = 300        # 排队等前一個任务最多 5 分钟，超过就放弃并写明原因
CLI_CANDIDATES = ["claude", "hermes"]


def log(msg: str) -> None:
    os.makedirs(os.path.dirname(LOG), exist_ok=True)
    line = f"[{datetime.now(TZ).strftime('%Y-%m-%d %H:%M:%S')}] {msg}"
    with open(LOG, "a", encoding="utf-8") as fh:
        fh.write(line + "\n")
    print(line, flush=True)


def read_inbox() -> list[dict]:
    if not os.path.exists(INBOX):
        return []
    out = []
    with open(INBOX, encoding="utf-8") as fh:
        for line in fh:
            line = line.strip()
            if line:
                try:
                    out.append(json.loads(line))
                except json.JSONDecodeError:
                    continue
    return out


def find(items: list[dict], tid: str) -> dict | None:
    return next((i for i in items if i.get("id") == tid), None)


def run_step(tid: str, text: str, kind: str = "info") -> None:
    """用 inbox.py 写一条步骤（走 CLI，保证与手写格式一致）。"""
    cmd = [sys.executable, os.path.join(ROOT, "dashboard", "inbox.py"),
           "step", tid, text]
    if kind != "info":
        cmd += ["--kind", kind]
    subprocess.run(cmd, cwd=ROOT, capture_output=True, timeout=30)


def run_cmd(cmd: list[str]) -> None:
    subprocess.run(cmd, cwd=ROOT, capture_output=True, timeout=60)


class ExecLock:
    """全局互斥锁：同一时刻只允许一个临时任务真的在跑。

    并发跑多个 claude CLI 会把机器拖死，表现为「所有任务一起卡住、看板长时间
    没有新回执」——2026-10-26 下午停摆就是这个形状。加互斥后，后来的任务排队
    等待并在抽屉里显示「排队中」，而不是一起把资源吃干。
    """

    def __init__(self, path: str, wait: int):
        self.path = path
        self.wait = wait
        self.fh = None
        self.waited = 0

    def __enter__(self):
        os.makedirs(os.path.dirname(self.path), exist_ok=True)
        self.fh = open(self.path, "w")
        deadline = time.time() + self.wait
        while True:
            try:
                fcntl.flock(self.fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
                self.fh.write(f"{os.getpid()} {datetime.now(TZ).isoformat()}\n")
                self.fh.flush()
                return self
            except OSError:
                if time.time() > deadline:
                    raise TimeoutError(f"等待前一个任务释放锁超过 {self.wait}s")
                time.sleep(2)

    def __exit__(self, *exc):
        try:
            fcntl.flock(self.fh, fcntl.LOCK_UN)
        finally:
            self.fh.close()
        return False


def kill_tree(proc: subprocess.Popen) -> None:
    """杀掉整个进程组。

    原实现只 proc.kill() 杀主进程，claude 拉起的子进程会残留并继续吃资源，
    是「任务显示已中止但机器还在卡」的直接原因。
    """
    try:
        os.killpg(os.getpgid(proc.pid), signal.SIGKILL)
    except Exception:
        try:
            proc.kill()
        except Exception:
            pass


def build_prompt(task: dict) -> str:
    tid = task.get("id") or ""
    if task.get("authorized_atomic"):
        redline = """红线（单条原子授权模式，严格遵守）：
- 本条指令由账号主在工作台明确点击确认下发，仅授权执行指令正文明确指定的单条原子动作（严禁扩大范围、严禁顺手多发、严禁批量动作）。
- 严格遵守 xiaohongshu-ops/SKILL.md（v1.1.4）与 xiaohongshu-ops.yaml 的静默窗（02:00-06:30禁外联/关注）、≤30字短评、无导流/无互关话术、7天冷却、回复绑定作者名、标签页前缀创建并在结束/异常清零至 0。
- 不修改已发布内容；不创建、恢复或删除任何定时任务；涉及政策数字必须给官方依据，绝不编造。"""
    else:
        redline = """红线（无条件遵守）：
- 不执行任何小红书发布、评论、点赞、关注、私信、删除动作；任务若涉及，先说明并停止，等人工确认。
- 不修改已发布内容。
- 不创建、恢复或删除任何定时任务。
- 涉及钱/权益/政策的具体数字，必须标注出处来源；无来源就写「出处待核」，不许编。"""
    return f"""你在执行一个小红书运营工作台下发的临时任务。

项目根目录：{ROOT}
任务 ID：{tid}
任务内容：{task.get("text") or ""}
任务标签：{task.get("tag") or "临时"}｜优先级：{task.get("priority") or "normal"}

执行要求（逐条遵守）：
0. **开工 30 秒内先写第一条步骤**（说明你打算怎么查、查哪些文件），
   不要等全部做完才写——用户在抽屉里要实时看到进度。
1. 每完成一步，立刻用命令记录过程，让用户能在看板抽屉里实时看到：
   python3 dashboard/inbox.py step {tid} "这一步做了什么" --kind ok
   （异常情况用 --kind warn 或 --kind err）
2. 全部做完后，用命令写入结构化结果：
   python3 dashboard/inbox.py result {tid} "多行结果文本"
3. 最后标记完成：
   python3 dashboard/inbox.py done {tid} "一句话总结"
   如果确实做不了，改用：
   python3 dashboard/inbox.py fail {tid} "失败原因"
4. 数据必须来自工作区里的真实文件（data/metrics.json、data/reports/、publish/ 等）。
   取不到的字段一律写「未取到」，**禁止编造、估算或填充 0**。
5. 结果要结构化、可直接执行，不要写空话。

{redline}

现在开始执行。"""


def execute(tid: str) -> int:
    """真正执行一个任务。可被服务进程内的线程直接调用（推荐），
    也可用 CLI 独立进程调用（进程可能被回收，不推荐）。"""
    items = read_inbox()
    task = find(items, tid)
    if not task:
        log(f"任务不存在: {tid}")
        return 1

    cli = next((c for c in CLI_CANDIDATES if shutil.which(c)), None)
    if not cli:
        run_step(tid, "未找到可用的本地执行器（claude/hermes CLI 都不在 PATH 里）",
                 "err")
        run_cmd([sys.executable, os.path.join(ROOT, "dashboard", "inbox.py"),
                 "fail", tid, "本机无可用执行器 CLI，任务未执行；"
                              "请在对话里让助手执行，或自行安装 claude CLI"])
        log(f"无可用 CLI，任务 {tid} 未执行")
        return 1

    run_step(tid, f"已唤起本地执行器（{cli} CLI），开始执行", "start")
    log(f"任务 {tid} 开始执行，CLI={cli}")

    queued_at = time.time()
    try:
        with ExecLock(LOCK, LOCK_WAIT):
            waited = int(time.time() - queued_at)
            if waited > 5:
                run_step(tid, f"已排队 {waited} 秒拿到执行权（前一个任务刚结束）", "info")
            started = time.time()
            try:
                proc = subprocess.Popen(
                    [cli, "-p", build_prompt(task)],
                    cwd=ROOT, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
                    start_new_session=True,   # 独立进程组，超时能整组杀干净
                )
            except Exception as exc:
                log(f"任务 {tid} 拉起 CLI 失败: {exc}")
                run_step(tid, f"拉起执行器失败：{exc}", "err")
                run_cmd([sys.executable, os.path.join(ROOT, "dashboard", "inbox.py"),
                         "fail", tid, f"拉起执行器失败：{exc}"])
                return 1

            # 看门狗：CLI 长时间没有新进展就写心跳步骤，
            # 保证抽屉里永远看得到「还在跑」，而不是一条 start 之后一片空白。
            last_progress = started
            last_seen = 1
            rc = None
            while True:
                if proc.poll() is not None:
                    rc = proc.returncode
                    break
                now = time.time()
                cur = find(read_inbox(), tid) or {}
                n = len(cur.get("steps") or [])
                if n > last_seen:
                    last_seen = n
                    last_progress = now
                elif now - last_progress > HEARTBEAT:
                    el = int(now - started)
                    run_step(tid, f"执行器仍在运行（已 {el//60} 分 {el%60} 秒），"
                                  f"CLI 暂无新进展，继续等待…", "info")
                    last_progress = now
                if now - started > TIMEOUT:
                    kill_tree(proc)
                    log(f"任务 {tid} 执行超时（{TIMEOUT}s），已中止并杀掉进程组")
                    run_step(tid, f"执行超时（>{TIMEOUT//60} 分钟），"
                                  f"已中止并清理残留进程", "err")
                    run_cmd([sys.executable, os.path.join(ROOT, "dashboard", "inbox.py"),
                             "fail", tid, f"执行超时 {TIMEOUT//60} 分钟未完成，"
                                          f"已中止并清理进程组；详见 dashboard/autoexec.log"])
                    return 1
                time.sleep(POLL)
    except TimeoutError as exc:
        log(f"任务 {tid} 排队超时: {exc}")
        run_step(tid, f"排队超时：{exc}", "err")
        run_cmd([sys.executable, os.path.join(ROOT, "dashboard", "inbox.py"),
                 "fail", tid, f"前一个任务长时间未释放执行权（>{LOCK_WAIT//60} 分钟），"
                              f"本任务未执行；请稍后重新下发"])
        return 1

    try:
        out, err = proc.communicate(timeout=60)
    except Exception:
        out, err = "", ""
    log(f"任务 {tid} CLI 退出码 {rc}")
    if out:
        log("stdout 摘要: " + out[-1500:].replace("\n", " | "))
    if err:
        log("stderr 摘要: " + err[-800:].replace("\n", " | "))

    # 兜底：CLI 跑完但没写结果 / 没回写完成，都要给用户明确反馈。
    # 少了这一段就会出现「结果有了但状态还挂在待办」——用户以为没执行。
    after = find(read_inbox(), tid) or {}
    if not after.get("result"):
        run_cmd([sys.executable, os.path.join(ROOT, "dashboard", "inbox.py"),
                 "fail", tid, f"执行器已运行但未产出结果（退出码 {rc}），"
                              f"详见 dashboard/autoexec.log"])
        log(f"任务 {tid} 无结果产出，已标记失败")
    elif not after.get("done"):
        run_cmd([sys.executable, os.path.join(ROOT, "dashboard", "inbox.py"),
                 "done", tid, "执行器已完成（结果已写入）"])
        log(f"任务 {tid} 有结果但未回写完成，已补标记 done")
    else:
        log(f"任务 {tid} 完成")

    return 0


def main() -> int:
    if len(sys.argv) < 2:
        print("用法: autoexec.py <task_id>", file=sys.stderr)
        return 2
    return execute(sys.argv[1])


if __name__ == "__main__":
    sys.exit(main())
