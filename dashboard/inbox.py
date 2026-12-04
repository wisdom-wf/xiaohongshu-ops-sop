#!/usr/bin/env python3
"""临时任务命令行入口 —— 读取看板「自由输入区」下发的任务。

用法：
    python3 dashboard/inbox.py list            # 列出未完成任务
    python3 dashboard/inbox.py list --all      # 含已完成
    python3 dashboard/inbox.py add "任务内容" --tag 发布 --priority high
    python3 dashboard/inbox.py start <id>      # 标记开始执行
    python3 dashboard/inbox.py step <id> "步骤描述" [--kind ok|warn|err|info]
    python3 dashboard/inbox.py done <id>       # 标记完成
    python3 dashboard/inbox.py fail <id> "失败原因"
    python3 dashboard/inbox.py show <id>       # 查看执行过程
    python3 dashboard/inbox.py rm <id>         # 删除
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from datetime import datetime, timedelta, timezone

import _paths

ROOT = _paths.get_workspace_root()
INBOX = os.path.join(_paths.get_dashboard_data_dir(ROOT), "inbox.jsonl")
TZ = timezone(timedelta(hours=8))


def read() -> list[dict]:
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


def write(items: list[dict]) -> None:
    os.makedirs(os.path.dirname(INBOX), exist_ok=True)
    tmp = INBOX + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        for it in items:
            fh.write(json.dumps(it, ensure_ascii=False) + "\n")
    os.replace(tmp, INBOX)


def main() -> int:
    ap = argparse.ArgumentParser(description="临时任务清单")
    sub = ap.add_subparsers(dest="cmd", required=True)

    ls = sub.add_parser("list")
    ls.add_argument("--all", action="store_true")
    ls.add_argument("--json", action="store_true")

    ad = sub.add_parser("add")
    ad.add_argument("text")
    ad.add_argument("--tag", default="临时")
    ad.add_argument("--priority", default="normal",
                    choices=["normal", "high"])
    ad.add_argument("--due", default=None)

    st = sub.add_parser("start")
    st.add_argument("id")
    st.add_argument("text", nargs="?", default="开始执行")

    sp = sub.add_parser("step")
    sp.add_argument("id")
    sp.add_argument("text")
    sp.add_argument("--kind", default="info",
                    choices=["info", "ok", "warn", "err", "start", "done"])

    rs = sub.add_parser("result")
    rs.add_argument("id")
    rs.add_argument("text")

    dn = sub.add_parser("done")
    dn.add_argument("id")
    dn.add_argument("text", nargs="?", default=None)

    fl = sub.add_parser("fail")
    fl.add_argument("id")
    fl.add_argument("text", nargs="?", default="执行失败")

    sh = sub.add_parser("show")
    sh.add_argument("id")

    rm = sub.add_parser("rm")
    rm.add_argument("id")

    args = ap.parse_args()
    items = read()

    if args.cmd == "list":
        show = items if args.all else [i for i in items if not i.get("done")]
        if args.json:
            print(json.dumps(show, ensure_ascii=False, indent=2))
            return 0
        if not show:
            print("（无待办）")
            return 0
        for i in show:
            flag = "紧急 " if i.get("priority") == "high" else ""
            st = i.get("status", "pending")
            mark = {"done": "✓", "running": "▶", "failed": "✗"}.get(st, "·")
            n = len(i.get("steps") or [])
            print(f"{mark} [{i.get('id','')}] {st:7s} {flag}{i.get('tag','')} | "
                  f"{i.get('text','')} | {(i.get('at') or '')[:16]}"
                  + (f" | {n} 步" if n else ""))
        return 0

    if args.cmd == "show":
        it = next((x for x in items if x.get("id") == args.id), None)
        if not it:
            print(f"未找到 {args.id}")
            return 1
        print(json.dumps(it, ensure_ascii=False, indent=2))
        return 0

    if args.cmd == "add":
        rec = {
            "id": "t" + datetime.now(TZ).strftime("%Y%m%d%H%M%S%f"),
            "at": datetime.now(TZ).isoformat(),
            "text": args.text, "tag": args.tag,
            "priority": args.priority, "due": args.due,
            "done": False, "status": "pending", "steps": [],
        }
        items.append(rec)
        write(items)
        print(json.dumps(rec, ensure_ascii=False))
        return 0

    def patch(tid: str, fn) -> tuple[bool, dict | None]:
        for it in items:
            if it.get("id") == tid:
                fn(it)
                return True, it
        return False, None

    if args.cmd == "start":
        ok, it = patch(args.id, lambda x: (
            x.update({"status": "running",
                      "started_at": datetime.now(TZ).isoformat()}),
            x.setdefault("steps", []).append({
                "at": datetime.now(TZ).isoformat(),
                "text": args.text, "kind": "start"})))
        write(items)
        print("已开始" if ok else f"未找到 {args.id}")
        return 0 if ok else 1

    if args.cmd == "step":
        ok, it = patch(args.id, lambda x: (
            x.update({"status": "running"}
                     if x.get("status") == "pending" else {}),
            x.setdefault("steps", []).append({
                "at": datetime.now(TZ).isoformat(),
                "text": args.text, "kind": args.kind})))
        write(items)
        print("已记录步骤" if ok else f"未找到 {args.id}")
        return 0 if ok else 1

    if args.cmd == "result":
        ok, it = patch(args.id, lambda x: x.update({
            "result": args.text,
            "result_at": datetime.now(TZ).isoformat()}))
        write(items)
        print("已写入结果" if ok else f"未找到 {args.id}")
        return 0 if ok else 1

    if args.cmd == "done":
        ok, it = patch(args.id, lambda x: (
            x.update({"done": True, "status": "done",
                      "done_at": datetime.now(TZ).isoformat()}),
            x.setdefault("steps", []).append({
                "at": datetime.now(TZ).isoformat(),
                "text": args.text or "已完成", "kind": "done"})))
        write(items)
        print("已标记完成" if ok else f"未找到 {args.id}")
        return 0 if ok else 1

    if args.cmd == "fail":
        ok, it = patch(args.id, lambda x: (
            x.update({"done": False, "status": "failed"}),
            x.setdefault("steps", []).append({
                "at": datetime.now(TZ).isoformat(),
                "text": args.text, "kind": "err"})))
        write(items)
        print("已标记失败" if ok else f"未找到 {args.id}")
        return 0 if ok else 1

    if args.cmd == "rm":
        left = [i for i in items if i.get("id") != args.id]
        write(left)
        print("已删除" if len(left) < len(items) else f"未找到 {args.id}")
        return 0

    return 0


if __name__ == "__main__":
    sys.exit(main())
