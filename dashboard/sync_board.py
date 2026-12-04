#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""sync_board.py — 把工作台排期表与平台定时台账对齐

用法：
  python3 dashboard/sync_board.py [--dry-run]

逻辑：
1. 读 dashboard/data/platform_schedules.jsonl（平台上的定时/已发记录）
2. 读 dashboard/data/schedule.json（工作台排期表）
3. 按 (date, kind, title) 对齐：缺的补条目；状态改为
   - date < today 且台账有记录 → published
   - date >= today → planned
   - date < today 且台账无记录 → unknown（标红，提示人工核对）
4. 备份原文件后写回，更新 updated 时间
"""
import argparse
import json
import shutil
from datetime import date, datetime
from pathlib import Path

import _paths

ROOT = Path(_paths.get_workspace_root())
DATA = Path(_paths.get_dashboard_data_dir(str(ROOT)))


def load_jsonl(p: Path):
    out = []
    if not p.exists():
        return out
    for line in p.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            out.append(json.loads(line))
        except Exception:
            continue
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args()

    today = date.today().isoformat()
    sched = json.loads((DATA / "schedule.json").read_text(encoding="utf-8"))
    items = sched.get("items", [])
    platforms = load_jsonl(DATA / "platform_schedules.jsonl")

    # 索引：date|kind|title
    def key(d, k, t):
        return f"{d}|{k}|{t}"

    idx = {}
    for it in items:
        idx.setdefault(key(it.get("date"), it.get("kind"), it.get("title")), it)

    added = 0
    for p in platforms:
        d = p.get("date")
        kind = "video" if p.get("slot") == "video" else "image"
        title = p.get("title") or ""
        k = key(d, kind, title)
        it = idx.get(k)
        status = "published" if d < today else "planned"
        note = "台账已发" if status == "published" else f"定时 {p.get('scheduled_at','')}"
        if it is None:
            it = {
                "id": f"sync-{d}-{kind}-{len(items)+1}",
                "date": d,
                "time": p.get("scheduled_at") or "",
                "kind": kind,
                "title": title,
                "slug": p.get("package"),
                "status": status,
                "status_at": datetime.now().astimezone().isoformat(timespec="seconds"),
                "status_note": note,
                "note_id": p.get("note_id"),
                "source": "sync",
            }
            items.append(it)
            idx[k] = it
            added += 1
        else:
            it["note_id"] = p.get("note_id") or it.get("note_id")
            it["slug"] = p.get("package") or it.get("slug")
            if d < today:
                it["status"] = "published"
                it["status_note"] = p.get("actual_note") or "台账已发"
            elif it.get("status") not in ("published",):
                it["status"] = "planned"
                it["status_note"] = f"定时 {p.get('scheduled_at','')}"

    # 过期仍 planned 的标 unknown
    for it in items:
        d = it.get("date") or ""
        if d and d < today and it.get("status") in ("planned", None):
            it["status"] = "unknown"
            it["status_note"] = "已过期，台账无发布记录，需人工核对"

    sched["items"] = items
    sched["updated"] = datetime.now().astimezone().isoformat(timespec="seconds")
    from collections import Counter
    counts = Counter(i.get("status") for i in items)
    print(f"items={len(items)} added={added} counts={dict(counts)}")
    if args.dry_run:
        return
    bak = DATA / "schedule.json.bak-sync"
    shutil.copy2(DATA / "schedule.json", bak)
    (DATA / "schedule.json").write_text(json.dumps(sched, ensure_ascii=False, indent=1), encoding="utf-8")
    print("wrote schedule.json (backup:", bak.name, ")")


if __name__ == "__main__":
    main()
