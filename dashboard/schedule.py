#!/usr/bin/env python3
"""发布排期台账 —— 看板「发布时间线」的唯一数据源。

设计原则（数据真实优先）：
- **排期事实只有两个来源**，都是人写给人看的文件：
    1. `publish/定时发布SOP.md` §0 表 → 日期 / 时间 / 序 / 发布包 / 标题（图文）
    2. `成片/小红书/排期锁.md`：
       a. 「图文系列队列」与「系列发布队列」两张表 → 排期本身（后者是视频系列，别漏）
       b. 「定时任务清单」表 → automation id（按 日期 + 时间 对齐，同一天图文/视频不会互相盖掉）
  `sync` 把三份导进本台账；**已存在的条目只补空字段，绝不覆盖 status**，
  因为 status 是执行结果，不能被重新解析出来的计划值抹掉。
- **状态只看两类证据**：人在看板上点的按钮（本文件写入），以及
  `dashboard/data/runs.jsonl` 里定时任务的真实回执（由 collect.py 现算）。
  没有回执就是没发出去，不猜。
- 时钟相关的「过期 / 已到点」不落盘，由 collect.py 每次请求现算，避免台账随时间腐坏。

用法：
    python3 dashboard/schedule.py sync                # 从 SOP / 排期锁导入新条目
    python3 dashboard/schedule.py list [--all]        # 看待发（--all 含历史）
    python3 dashboard/schedule.py set --id <id> --status cancelled --note "原因"
    python3 dashboard/schedule.py add --date 2026-11-10 --time 07:30 \
        --kind image --title "标题" --slug publish/xxx --seq 11
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
import tempfile
from datetime import datetime, timedelta, timezone

import _paths

ROOT = _paths.get_workspace_root()
DATA = os.path.join(_paths.get_dashboard_data_dir(ROOT), "schedule.json")
SOP = os.path.join(ROOT, "publish", "定时发布SOP.md")
LOCKFILE = os.path.join(ROOT, "data", "排期锁.md")
TZ = timezone(timedelta(hours=8))

# 台账里允许的状态。planned=已排未发；queued=已点「立刻执行」下发执行；
# published=已发（回执或人工确认）；cancelled=已取消；failed=执行失败需人看
STATUSES = ("planned", "queued", "published", "cancelled", "failed")

RE_SOP = re.compile(
    r"^\|\s*(\d{4}-\d{2}-\d{2})\s*\|\s*(\d{1,2}:\d{2})\s*\|\s*([0-9]{1,2})\s*"
    r"\|\s*`([^`]+)`\s*\|\s*(.+?)\s*\|\s*$"
)

# 排期锁「系列发布队列」：| 序 | 2026-10-30 19:45 | 02 | 标题 | `publish/ep2_xxx/` | 105.7s | 待发 |
RE_SERIES_HEAD = re.compile(r"^##\s*📅?\s*系列发布队列（([^·（]+)·")
RE_SERIES_ROW = re.compile(
    r"^\|\s*\d{1,2}\s*\|\s*(\d{4}-\d{2}-\d{2})\s+(\d{1,2}:\d{2})\s*"
    r"\|\s*([^|]*?)\s*\|\s*([^|]*?)\s*\|\s*`([^`]*)`\s*"
    r"\|\s*([^|]*?)\s*\|\s*([^|]*?)\s*\|\s*$"
)

# 排期锁「定时任务清单」：| 03 | 2026-11-02 | 系列 03 定时发布（11-02 07:30） | `task-id` |
# 同一天可能图文 07:30 + 视频 19:45 各一条，所以必须从任务名括号里取时间，按 (日期,时间) 建索引
RE_AUTO = re.compile(
    r"^\|\s*[^|]*\|\s*(\d{4}-\d{2}-\d{2})\s*\|[^|]*\|\s*`([0-9a-fA-F-]{8,})`\s*\|\s*$"
)
RE_AUTO_TIME = re.compile(r"（\d{2}-\d{2}\s+(\d{1,2}:\d{2})）")


def _now() -> datetime:
    return datetime.now(TZ)


def load() -> dict:
    if not os.path.exists(DATA):
        return {"updated": None, "items": []}
    try:
        with open(DATA, encoding="utf-8") as fh:
            doc = json.load(fh)
    except (OSError, json.JSONDecodeError):
        return {"updated": None, "items": []}
    if not isinstance(doc, dict) or not isinstance(doc.get("items"), list):
        return {"updated": None, "items": []}
    return doc


def save(doc: dict) -> None:
    doc["updated"] = _now().isoformat(timespec="seconds")
    os.makedirs(os.path.dirname(DATA), exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=os.path.dirname(DATA), suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(doc, fh, ensure_ascii=False, indent=1)
            fh.write("\n")
        os.replace(tmp, DATA)
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)


def make_id(date: str, time: str, seq: str | None, kind: str = "image") -> str:
    """条目 id。图文用 epNN，视频用 vNN，番外等非数字序统一为 x。

    前缀带日期时间，所以「系列 02 图文」和「系列 ep02 视频」不会撞号。
    """
    d = date.replace("-", "")
    t = time.replace(":", "")
    pre = "v" if kind == "video" else "ep"
    tail = f"{pre}{int(seq):02d}" if str(seq or "").isdigit() else "x"
    return f"sch-{d}-{t}-{tail}"


def _read(path: str) -> str:
    try:
        with open(path, encoding="utf-8") as fh:
            return fh.read()
    except OSError:
        return ""


def _parse_sop() -> list[dict]:
    """解析 SOP §0 表：日期 / 时间 / 序 / 发布包 / 标题。"""
    out = []
    for line in _read(SOP).splitlines():
        m = RE_SOP.match(line.strip())
        if not m:
            continue
        date, time, seq, slug, title = m.groups()
        slug = slug.strip().rstrip("/")
        kind = "video" if re.search(r"\.mp4$|视频", slug) else "image"
        out.append({
            "date": date,
            "time": time.zfill(5),
            "seq": f"{int(seq):02d}" if seq.isdigit() else seq,
            "slug": slug,
            "title": title.strip(),
            "kind": kind,
            "series": "常规系列",
        })
    return out


def _parse_series() -> list[dict]:
    """解析排期锁「系列发布队列」表（视频系列：没按剧本走的人生 02–番外）。

    这张表和图文队列表长得不一样（日期与时间同格、多一期号列），早先漏掉它，
    导致 6 期视频计划在看板日历上完全不可见。只在「系列发布队列」这一节内解析，
    避免误吃后面「已执行」小节的流水表格。
    """
    lines = _read(LOCKFILE).splitlines()
    out: list[dict] = []
    series = None
    for line in lines:
        st = line.strip()
        m = RE_SERIES_HEAD.match(st)
        if m:
            series = m.group(1).strip()
            continue
        if series is None:
            continue
        if st.startswith("## "):      # 走到下一节，本节结束
            break
        r = RE_SERIES_ROW.match(st)
        if not r:
            continue
        date, time, ep, title, slug, _dur, _state = r.groups()
        out.append({
            "date": date,
            "time": time.zfill(5),
            "seq": ep.strip() or None,
            "slug": slug.strip().rstrip("/"),
            "title": title.strip(),
            "kind": "video",
            "series": series,
        })
    return out


def _parse_automations() -> dict[tuple[str, str], str]:
    """解析排期锁「定时任务清单」表：{(日期, 时间): automation id}。

    按时间对齐是必须的——同一天早间图文和晚间视频，
    只按日期存会把后者覆盖掉。
    """
    found: dict[tuple[str, str], str] = {}
    for line in _read(LOCKFILE).splitlines():
        st = line.strip()
        m = RE_AUTO.match(st)
        if not m:
            continue
        date, aid = m.groups()
        tm = RE_AUTO_TIME.search(st)
        key = (date, tm.group(1).zfill(5) if tm else "")
        found.setdefault(key, aid)
    return found


def _auto_for(autos: dict[tuple[str, str], str], date: str, time: str) -> str | None:
    """取 automation id：先按 (日期,时间) 精确命中，再退回同日唯一任务。"""
    hit = autos.get((date, time))
    if hit:
        return hit
    same = [v for (d, _t), v in autos.items() if d == date]
    return same[0] if len(same) == 1 else None


def sync(verbose: bool = True) -> dict:
    """从 SOP + 排期锁（图文队列 / 系列队列 / 定时任务清单）导入；只补空字段，不碰已有 status。"""
    doc = load()
    items = doc.get("items") or []
    index = {it.get("id"): it for it in items}
    # id 带日期，排期整体顺延一天时 id 会变，只按 id 匹配会重复建条目
    # （2026-11-08 实际踩到：09/10 期顺延后各多出一条）。automation_id 才是跨日期稳定的键。
    by_auto = {it.get("automation_id"): it for it in items if it.get("automation_id")}
    autos = _parse_automations()

    added, patched = [], []
    for row in _parse_sop() + _parse_series():
        sid = make_id(row["date"], row["time"], row["seq"], row["kind"])
        aid_row = _auto_for(autos, row["date"], row["time"])
        cur = index.get(sid) or (by_auto.get(aid_row) if aid_row else None)
        if cur is not None and cur.get("id") != sid and cur.get("date") != row["date"]:
            # 同一条任务换了日期：跟着排期走，保留原 id（避免外部引用失效）
            cur["date"], cur["time"] = row["date"], row["time"]
            patched.append(cur)
        if cur is None:
            rec = {
                "id": sid,
                "date": row["date"],
                "time": row["time"],
                "kind": row["kind"],
                "seq": row["seq"],
                "series": row["series"],
                "title": row["title"],
                "slug": row["slug"],
                "automation_id": _auto_for(autos, row["date"], row["time"]),
                "status": "planned",
                "status_at": None,
                "status_note": None,
                "note_id": None,
                "result_url": None,
                "source": "sync",
            }
            items.append(rec)
            index[sid] = rec
            added.append(rec)
            continue
        # 已存在：补空字段（标题/包路径被人在 SOP 里改过也同步过来，但不动 status）
        touched = False
        for k in ("title", "slug"):
            if cur.get(k) != row[k]:
                cur[k] = row[k]
                touched = True
        # 老条目可能是手工建的，缺 series / seq / kind，一并补上（不覆盖已有值）
        for k in ("kind", "series", "seq"):
            if not cur.get(k) and row.get(k):
                cur[k] = row[k]
                touched = True
        aid = _auto_for(autos, row["date"], row["time"])
        if not cur.get("automation_id") and aid:
            cur["automation_id"] = aid
            touched = True
        if touched:
            patched.append(cur)

    # 台账里剩下的孤儿条目（来源文件已删改）不改状态，只在结果里点名，让人自己判断
    known = {make_id(r["date"], r["time"], r["seq"], r["kind"])
             for r in _parse_sop() + _parse_series()}
    orphans = [it for it in items
               if it.get("source") == "sync" and it.get("id") not in known]

    items.sort(key=lambda it: (str(it.get("date")), str(it.get("time")), str(it.get("seq"))))
    doc["items"] = items
    doc["sources"] = {
        "sop": os.path.relpath(SOP, ROOT),
        "lock": os.path.relpath(LOCKFILE, ROOT),
    }
    save(doc)
    if verbose:
        print(json.dumps({
            "ok": True,
            "added": len(added),
            "patched": len(patched),
            "total": len(items),
            "with_automation": sum(1 for it in items if it.get("automation_id")),
            "series_breakdown": _series_breakdown(items),
            "orphans": [{"id": it.get("id"), "title": it.get("title"),
                         "status": it.get("status")} for it in orphans],
        }, ensure_ascii=False, indent=1))
    return {"added": added, "patched": patched, "total": len(items),
            "orphans": orphans}


def _series_breakdown(items: list[dict]) -> dict:
    """按系列+形式归类，用来一眼核对「剧本里的每一期都在台账里」。"""
    out: dict[str, dict] = {}
    for it in items:
        key = f"{it.get('series') or '未归类'} / {it.get('kind') or 'image'}"
        b = out.setdefault(key, {"total": 0, "status": {}})
        b["total"] += 1
        st = it.get("status") or "planned"
        b["status"][st] = b["status"].get(st, 0) + 1
    return out


def set_status(item_id: str, status: str, note: str | None = None,
               note_id: str | None = None) -> dict:
    if status not in STATUSES:
        raise SystemExit(f"status 只能是 {STATUSES}")
    doc = load()
    hit = None
    for it in doc.get("items") or []:
        if it.get("id") == item_id:
            it["status"] = status
            it["status_at"] = _now().isoformat(timespec="seconds")
            it["status_note"] = note
            if note_id:
                it["note_id"] = note_id
            hit = it
            break
    if hit is None:
        raise SystemExit(f"找不到条目 {item_id}")
    save(doc)
    return hit


def add_item(**kw) -> dict:
    doc = load()
    sid = kw.get("id") or make_id(kw["date"], kw["time"], kw.get("seq"),
                                  kw.get("kind") or "image")
    for it in doc.get("items") or []:
        if it.get("id") == sid:
            return it
    rec = {
        "id": sid,
        "date": kw["date"],
        "time": kw["time"].zfill(5),
        "kind": kw.get("kind") or "image",
        "seq": kw.get("seq"),
        "series": kw.get("series"),
        "title": kw["title"],
        "slug": kw.get("slug"),
        "automation_id": kw.get("automation_id"),
        "status": kw.get("status") or "planned",
        "status_at": None,
        "status_note": kw.get("note"),
        "note_id": kw.get("note_id"),
        "result_url": None,
        "source": kw.get("source") or "manual",
    }
    doc.setdefault("items", []).append(rec)
    doc["items"].sort(key=lambda it: (str(it.get("date")), str(it.get("time"))))
    save(doc)
    return rec


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="发布排期台账")
    sub = ap.add_subparsers(dest="cmd")

    sub.add_parser("sync", help="从 SOP / 排期锁导入")

    lp = sub.add_parser("list", help="列出待发")
    lp.add_argument("--all", action="store_true", help="含已发/已取消")

    sp = sub.add_parser("set", help="改状态")
    sp.add_argument("--id", required=True)
    sp.add_argument("--status", required=True, choices=STATUSES)
    sp.add_argument("--note")
    sp.add_argument("--note-id")

    ap_add = sub.add_parser("add", help="手工加一条")
    ap_add.add_argument("--date", required=True)
    ap_add.add_argument("--time", required=True)
    ap_add.add_argument("--title", required=True)
    ap_add.add_argument("--kind", default="image", choices=["image", "video"])
    ap_add.add_argument("--slug")
    ap_add.add_argument("--seq")
    ap_add.add_argument("--automation-id")

    args = ap.parse_args(argv)
    if args.cmd == "sync":
        sync()
        return 0
    if args.cmd == "set":
        print(json.dumps(set_status(args.id, args.status, args.note, args.note_id),
                         ensure_ascii=False, indent=1))
        return 0
    if args.cmd == "add":
        print(json.dumps(add_item(date=args.date, time=args.time, title=args.title,
                                  kind=args.kind, slug=args.slug, seq=args.seq,
                                  automation_id=args.automation_id),
                         ensure_ascii=False, indent=1))
        return 0

    doc = load()
    items = doc.get("items") or []
    if not args.all:
        items = [it for it in items if it.get("status") in ("planned", "queued")]
    for it in items:
        print(f"{it['date']} {it['time']}  {it.get('status'):9}  {it.get('title')}")
    print(f"—— {len(items)} 条（台账更新于 {doc.get('updated')}）")
    return 0


if __name__ == "__main__":
    sys.exit(main())
