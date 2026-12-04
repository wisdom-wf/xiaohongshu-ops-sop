#!/usr/bin/env python3
"""定时任务执行回执写入器。

每个小红书定时任务在收尾阶段调用本脚本，把一次执行的结论落到
dashboard/data/runs.jsonl。看板的「定时任务执行」板块完全依赖这个文件。

用法：
    python3 dashboard/record_run.py \\
        --task outreach \\
        --status success \\
        --duration 142 \\
        --summary "双池各1条，共2条成功" \\
        --metric comments=2 \\
        --metric skipped=1

    # 失败样例
    python3 dashboard/record_run.py --task publish-image --status fail \\
        --summary "视觉复核未通过" --error "V03 字号不足"

    # 跳过样例（窗口外、无候选、风控）
    python3 dashboard/record_run.py --task outreach --status skipped \\
        --summary "当前时间不在 active_windows 内"

    # 2026-11-12 起：4 个外联班次共用 outreach/reply/backfill 三个别名，
    # 用 --task-id 把回执归属到真正执行的班次（TASK_ALIASES 里的 id 是已软删除的旧任务）
    python3 dashboard/record_run.py --task reply --task-id <automation-id> \\
        --status skipped --summary "通知流零增量"

status 取值：success | partial | fail | skipped
task   取值见 TASK_ALIASES（可用别名或 automation id）
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from datetime import datetime, timedelta, timezone

import _paths

ROOT = _paths.get_workspace_root()
RUNS_FILE = os.path.join(_paths.get_dashboard_data_dir(ROOT), "runs.jsonl")
TZ = timezone(timedelta(hours=8))

# 别名 -> (展示名, 任务标识, 期望每日触发次数, 触发小时列表)
TASK_ALIASES = {
    "outreach": (
        "双池外联", "task-outreach", 5,
        [10, 13, 16, 20, 22],
    ),
    "publish-video": (
        "19:30 视频发布", "task-publish-video", 1, [19],
    ),
    "reply": (
        "公开评论回复", "task-reply", 8,
        [9, 11, 13, 15, 17, 19, 21, 23],
    ),
    "backfill": (
        "08:05 作者首评", "task-backfill", 1, [8],
    ),
    "resume": (
        "20:05 开机自愈与收尾巡检", "task-resume", 1, [20],
    ),
    "produce": (
        "18:00 D-1 备包与过检", "task-produce", 1, [18],
    ),
    "publish-image": (
        "07:00 日报与图文", "task-publish-image", 1, [7],
    ),
    "analysis": (
        "00:10 深度分析", "task-analysis", 1, [0],
    ),
}

VALID_STATUS = {"success", "partial", "fail", "skipped"}


def resolve_task(key: str) -> str:
    """把别名或 automation id 归一到别名。"""
    if key in TASK_ALIASES:
        return key
    for alias, meta in TASK_ALIASES.items():
        if meta[1] == key:
            return alias
    raise SystemExit(
        f"未知 task: {key}\n可用别名: {', '.join(TASK_ALIASES)}\n"
        f"或传入 automation id。"
    )


def parse_metrics(pairs: list[str] | None) -> dict:
    out: dict = {}
    for p in pairs or []:
        if "=" not in p:
            continue
        k, v = p.split("=", 1)
        k = k.strip()
        if not k:
            continue
        try:
            out[k] = int(v)
        except ValueError:
            try:
                out[k] = float(v)
            except ValueError:
                out[k] = v
    return out


def main() -> int:
    ap = argparse.ArgumentParser(description="写入定时任务执行回执")
    ap.add_argument("--task", required=True, help="任务别名或 automation id")
    ap.add_argument("--status", required=True, choices=sorted(VALID_STATUS))
    ap.add_argument("--duration", type=float, default=None,
                    help="本次执行耗时（秒）")
    ap.add_argument("--summary", default="", help="一句话结论")
    ap.add_argument("--error", default="", help="失败/跳过原因")
    ap.add_argument("--metric", action="append", default=[],
                    help="关键产出，格式 key=value，可重复")
    ap.add_argument("--at", default=None,
                    help="执行时间 ISO8601，默认当前时间")
    ap.add_argument("--task-id", default=None,
                    help="覆盖回执里的 automation id（合并班次后指向真正执行的任务）")
    args = ap.parse_args()

    alias = resolve_task(args.task)
    display, task_id, _, _ = TASK_ALIASES[alias]
    # 2026-11-12：TASK_ALIASES 内的 id 指向 11-10 已软删除的旧任务；
    # 4 个新外联班次共用同一批别名，收尾时显式传本班 id 才能下钻溯源。
    task_id = args.task_id or task_id

    if args.at:
        try:
            moment = datetime.fromisoformat(args.at)
        except ValueError:
            raise SystemExit(f"--at 时间格式错误: {args.at}")
        if moment.tzinfo is None:
            moment = moment.replace(tzinfo=TZ)
    else:
        moment = datetime.now(TZ)

    record = {
        "at": moment.isoformat(),
        "date": moment.astimezone(TZ).strftime("%Y-%m-%d"),
        "hour": moment.astimezone(TZ).hour,
        "task": alias,
        "task_name": display,
        "task_id": task_id,
        "status": args.status,
        "duration_s": args.duration,
        "summary": args.summary,
        "error": args.error,
        "metrics": parse_metrics(args.metric),
    }

    os.makedirs(os.path.dirname(RUNS_FILE), exist_ok=True)
    with open(RUNS_FILE, "a", encoding="utf-8") as fh:
        fh.write(json.dumps(record, ensure_ascii=False) + "\n")

    print(json.dumps({"ok": True, "written": record}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
