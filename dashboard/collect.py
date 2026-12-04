#!/usr/bin/env python3
"""看板数据聚合器 —— 实时扫描磁盘上的真实数据源，产出统一 board 结构。

设计原则：
1. 每次调用都重新读盘，不缓存，保证「实时」。
2. 缺字段一律保留 null，前端显示为「未取到」。禁止用 0 或估算值填充，
   避免把未采集的指标伪装成真实数据。
3. 每个数据源都上报 mtime / 记录数，前端据此显示数据新鲜度。
"""
from __future__ import annotations

import glob
import json
import os
import re
from datetime import date, datetime, timedelta, timezone
from statistics import median

import yaml
import _paths

ROOT = _paths.get_workspace_root()
TZ = timezone(timedelta(hours=8))

DATA_DIR = os.path.join(ROOT, "data")
REPORTS_DIR = os.path.join(DATA_DIR, "reports")
METRICS = os.path.join(DATA_DIR, "metrics.json")
OUTREACH = os.path.join(DATA_DIR, "outreach.jsonl")
CONFIG = os.path.join(ROOT, "xiaohongshu-ops.yaml")
RUNS = os.path.join(ROOT, "dashboard", "data", "runs.jsonl")
INBOX = os.path.join(ROOT, "dashboard", "data", "inbox.jsonl")
NOTE_VIEWS = os.path.join(ROOT, "dashboard", "data", "note_views.jsonl")
# 发布排期台账（「发布时间线」数据源），由 dashboard/schedule.py 从 SOP / 排期锁导入
SCHEDULE_FILE = os.path.join(ROOT, "dashboard", "data", "schedule.json")
REPORT_DIR = os.path.join(ROOT, "成片", "小红书", "_report")
ACCOUNT_GLOB = os.path.join(ROOT, "成片", "小红书", "_report",
                            "account_overview_*.json")
# 实时采集快照：由 dashboard/fetch_account_live.py 每 30 分钟写一次
ACCOUNT_LIVE = os.path.join(ROOT, "dashboard", "data", "account_live.json")
# 平台前台主页只读巡检缓存：由 dashboard/collect_profile_notes.py 写。
# 平台定时由平台服务器到点发布、本机不写回执；这路缓存是「发没发」的第三路硬证据。
# 看板只读文件，绝不在 /api/board 请求里开浏览器。
PROFILE_NOTES = os.path.join(ROOT, "dashboard", "data", "profile_notes.json")
PROFILE_FRESH_HOURS = 6     # 超过 6 小时不再用「缓存里没有」反推「没发」
# 新鲜度阈值（分钟）：≤30 达标、≤120 可接受、>120 视为过期
ACCOUNT_FRESH_OK = 30
ACCOUNT_FRESH_WARN = 120

# 定时任务的期望触发节奏，用于「应跑 vs 实跑」对比。
# 2026-11-08 按执行手册降频：高频互动任务改为固定钟点、低频次，
# 给 07:00 / 19:30 发布任务让出同源串行槽（sourceKey max 1）。
# 2026-11-12 O-15 + 用户「顺便带上留言回复和首评补充」：
# 旧 8 个任务在 11-10 被整套软删除，现只有 4 个 ACTIVE 外联班次
# （00:30 / 12:30 / 20:30 / 22:30），且每班附带 reply + backfill。
# 因此三类互动回执的期望钟点统一为 [0, 12, 20, 22]、每日 4 轮；
# 每班收尾必须写满 3 条回执（零增量也写 skipped），否则这里会误报缺轮次。
TASK_SPEC = {
    "publish-image": {"name": "07:00 日报与图文", "hours": [7], "per_day": 1,
                      "kind": "发布", "scheduled": False},
    "backfill": {"name": "作者首评（外联班附带）", "hours": [0, 12, 20, 22],
                 "per_day": 4, "kind": "互动", "scheduled": True},
    "reply": {"name": "公开评论回复（外联班附带）", "hours": [0, 12, 20, 22],
              "per_day": 4, "kind": "互动", "scheduled": True},
    "outreach": {"name": "双池外联（O-15 四班）",
                 "hours": [0, 12, 20, 22],
                 "per_day": 4, "kind": "外联", "scheduled": True},
    "publish-video": {"name": "19:30 视频发布", "hours": [19], "per_day": 1,
                      "kind": "发布", "scheduled": False},
    "analysis": {"name": "00:10 深度分析", "hours": [0], "per_day": 1,
                 "kind": "分析", "scheduled": False},
    "resume": {"name": "20:05 开机自愈与收尾巡检", "hours": [20], "per_day": 1,
               "kind": "巡检", "scheduled": False},
    "produce": {"name": "18:00 D-1 备包与过检", "hours": [18], "per_day": 1,
                "kind": "生产", "scheduled": False},
}
# scheduled=False：该类当前没有 ACTIVE 自动化支撑（11-10 整套被软删除、发布已交平台定时）。
# 仍保留在 TASK_SPEC 里是为了近 7 日历史矩阵可回看；但今日「应跑/缺卡」不再计算，
# 否则 11-12 起看板每天都会把 5 个幽灵任务标红，看起来像整个工作台停摆。
# 每个钟点只触发一次（旧 reply 每小时 0/30 分两次的规则已废止）
TASK_MULT = {}


def now() -> datetime:
    return datetime.now(TZ)


def _mtime(path: str) -> str | None:
    try:
        return datetime.fromtimestamp(os.path.getmtime(path), TZ).isoformat()
    except OSError:
        return None


def source_status(path: str, count: int | None = None, ok: bool = True,
                  note: str = "") -> dict:
    return {
        "path": os.path.relpath(path, ROOT),
        "exists": os.path.exists(path),
        "mtime": _mtime(path),
        "count": count,
        "ok": ok,
        "note": note,
    }


def read_jsonl(path: str) -> list[dict]:
    out = []
    if not os.path.exists(path):
        return out
    with open(path, encoding="utf-8") as fh:
        for line in fh:
            line = line.strip()
            if not line:
                continue
            try:
                out.append(json.loads(line))
            except json.JSONDecodeError:
                continue
    return out


def pct(numer, denom):
    """安全除法，分母为空返回 None（不伪装成 0）。"""
    if numer is None or not denom:
        return None
    return numer / denom


def load_config() -> dict:
    if not os.path.exists(CONFIG):
        return {}
    with open(CONFIG, encoding="utf-8") as fh:
        return yaml.safe_load(fh) or {}


def collect_metrics() -> tuple[dict, list[dict]]:
    """笔记全量指标 + 汇总。"""
    if not os.path.exists(METRICS):
        return {}, []
    with open(METRICS, encoding="utf-8") as fh:
        raw = json.load(fh)

    notes = raw.get("notes") or []
    clean = []
    for n in notes:
        pub = n.get("published_at")
        day = pub[:10] if pub else None
        clean.append({
            "id": n.get("id"),
            "title": n.get("title") or "（无标题）",
            "format": n.get("format") or "未知",
            "topic": n.get("topic") or "未分类",
            "published_at": pub,
            "date": day,
            "hour": int(pub[11:13]) if pub and len(pub) >= 13 else None,
            "impressions": n.get("impressions"),
            "views": n.get("views"),
            "cover_ctr": n.get("cover_ctr"),
            "likes": n.get("likes"),
            "comments": n.get("comments"),
            "collects": n.get("collects"),
            "shares": n.get("shares"),
            "follows": n.get("follows"),
            "duration_s": n.get("duration_s"),
            "avg_watch_s": n.get("avg_watch_s"),
            "completion_rate": n.get("completion_rate"),
            "title_formula": n.get("title_formula") or "未标注",
            "hook_type": n.get("hook_type"),
            "tags": n.get("tags") or [],
        })

    views_list = [c["views"] for c in clean if c["views"] is not None]
    imp = sum(c["impressions"] for c in clean if c["impressions"])
    tot_views = sum(views_list)
    likes = sum(c["likes"] for c in clean if c["likes"])
    comments = sum(c["comments"] for c in clean if c["comments"])
    collects = sum(c["collects"] for c in clean if c["collects"])
    shares = sum(c["shares"] for c in clean if c["shares"])
    follows = sum(c["follows"] for c in clean if c["follows"])

    ctr_vals = [c["cover_ctr"] for c in clean if c["cover_ctr"] is not None]
    watch_vals = [c["avg_watch_s"] for c in clean if c["avg_watch_s"] is not None]

    summary = {
        "notes": len(clean),
        "impressions": imp or None,
        "views": tot_views or None,
        "views_median": median(views_list) if views_list else None,
        "views_max": max(views_list) if views_list else None,
        "likes": likes or None,
        "comments": comments or None,
        "collects": collects or None,
        "shares": shares or None,
        "follows": follows or None,
        "cover_ctr": (sum(ctr_vals) / len(ctr_vals)) if ctr_vals else None,
        "cover_ctr_n": len(ctr_vals),
        "avg_watch_s": (sum(watch_vals) / len(watch_vals)) if watch_vals else None,
        "collect_rate": pct(collects, tot_views),
        "share_rate": pct(shares, tot_views),
        "like_rate": pct(likes, tot_views),
        "comment_rate": pct(comments, tot_views),
        "comments_per_note": (comments / len(clean)) if clean else None,
        "follows_per_100_views": (follows / tot_views * 100) if tot_views else None,
    }
    return summary, clean


# 累计可加的指标：每日增量 = 本次累计 − 上次累计，增速有意义
TREND_ADDITIVE = ("views", "impressions", "comments", "follows", "likes", "collects", "shares")
# 比率/中位类：只能给差值（百分点或绝对值），不能算增长率
TREND_RATE = ("views_median", "cover_ctr", "collect_rate", "share_rate", "like_rate",
              "follows_per_100_views", "comments_per_note", "avg_watch_s")


def collect_trend() -> list[dict]:
    """从每日分析报告提取多天趋势。"""
    if not os.path.isdir(REPORTS_DIR):
        return []
    rows = []
    for name in sorted(os.listdir(REPORTS_DIR)):
        m = re.match(r"analysis-(\d{4}-\d{2}-\d{2})\.json$", name)
        if not m:
            continue
        path = os.path.join(REPORTS_DIR, name)
        try:
            with open(path, encoding="utf-8") as fh:
                d = json.load(fh)
        except (json.JSONDecodeError, OSError):
            continue
        ov = d.get("overall") or {}
        dims = d.get("dimensions") or []
        rows.append({
            "date": m.group(1),
            "notes": ov.get("notes"),
            "views": ov.get("views"),
            "views_median": ov.get("views_median"),
            "impressions": ov.get("impressions"),
            "cover_ctr": ov.get("cover_ctr"),
            "collect_rate": ov.get("collect_rate"),
            "share_rate": ov.get("share_rate"),
            "like_rate": ov.get("like_rate"),
            "comments": ov.get("comments"),
            "follows": ov.get("follows"),
            "follows_per_100_views": ov.get("follows_per_100_views"),
            "comments_per_note": ov.get("comments_per_note"),
            "avg_watch_s": ov.get("avg_watch_s"),
            "status_counts": _status_counts(dims),
        })
    rows.sort(key=lambda r: r["date"])

    # ---- 给每个采集点补「与上一采集点相比」的增量与增速 ----
    # 采集点间隔不固定（10-21 → 10-23 隔 2 天），所有增量都要按天归一化，
    # 否则两天的量会被当成一天的增速。比率类（CTR/收藏率/涨粉效率）不能相除，
    # 只给差值（百分点），growth 留 None。
    for i, r in enumerate(rows):
        r["gap_days"] = None
        r["new_notes"] = None
        r["delta"] = {}
        r["per_day"] = {}
        r["growth"] = {}
        r["per_note_day"] = {}
        if i == 0:
            continue
        prev = rows[i - 1]
        try:
            gap = (date.fromisoformat(r["date"]) - date.fromisoformat(prev["date"])).days
        except ValueError:
            gap = None
        if not gap or gap <= 0:
            continue
        r["gap_days"] = gap
        if r.get("notes") is not None and prev.get("notes") is not None:
            r["new_notes"] = r["notes"] - prev["notes"]
        for k in TREND_ADDITIVE + TREND_RATE:
            a, b = r.get(k), prev.get(k)
            if a is None or b is None:
                continue
            d = a - b
            r["delta"][k] = d
            r["per_day"][k] = d / gap
            if k in TREND_ADDITIVE:
                # 累计类：日均增量 ÷ 上一累计 = 日均增长率（%）；分母为 0 时不编
                if b:
                    r["growth"][k] = (d / gap) / b * 100.0
                if prev.get("notes"):
                    # 单篇日均增量：把「样本变多」带来的自然增长摊掉，跨日可比
                    r["per_note_day"][k] = (d / gap) / prev["notes"]
    return rows


AVAILABILITY = ("available", "partial", "descriptive", "unavailable")


def _dim_status(dim: dict) -> str:
    """达成状态：green / amber / red / none。

    新报告用 `status`（无目标时为 none），旧报告用 `tag`（无数据时为 gray）。
    gray 不等于「没有数据」——14 维里 gray 可能只是「有数据但没设目标」，
    所以统一收敛成 none，由 availability 单独表达数据可得性。
    """
    s = str(dim.get("status") or dim.get("tag") or "none").lower()
    if s in ("gray", "descriptive", "available", "partial", "unavailable"):
        return "none"
    return s if s in ("green", "amber", "red") else "none"


def _dim_availability(dim: dict) -> str:
    """数据可得性：available / partial / descriptive / unavailable。"""
    a = str(dim.get("availability") or "").lower()
    if a in AVAILABILITY:
        return a
    # 兼容旧报告：没有任何 availability 字段时按状态回推
    if _dim_status(dim) in ("green", "amber", "red"):
        return "available"
    return "unavailable"


def _status_counts(dims: list) -> dict:
    out = {"green": 0, "amber": 0, "red": 0, "none": 0}
    for d in dims:
        s = _dim_status(d)
        out[s] = out.get(s, 0) + 1
    return out


def _availability_counts(dims: list) -> dict:
    out = {k: 0 for k in AVAILABILITY}
    for d in dims:
        a = _dim_availability(d)
        out[a] = out.get(a, 0) + 1
    return out


def _latest_analysis() -> dict | None:
    if not os.path.isdir(REPORTS_DIR):
        return None
    for name in sorted(os.listdir(REPORTS_DIR), reverse=True):
        if re.match(r"analysis-\d{4}-\d{2}-\d{2}\.json$", name):
            try:
                with open(os.path.join(REPORTS_DIR, name), encoding="utf-8") as fh:
                    return json.load(fh)
            except (json.JSONDecodeError, OSError):
                return None
    return None


def collect_dimensions() -> list[dict]:
    """最新一天的 14 维诊断，含可得性、有效样本数与口径说明。"""
    d = _latest_analysis()
    if not d:
        return []
    out = []
    for dim in d.get("dimensions") or []:
        out.append({
            "name": dim.get("name") or dim.get("dimension") or "",
            "status": _dim_status(dim),
            "availability": _dim_availability(dim),
            "text": dim.get("text") or dim.get("detail") or "",
            "n": dim.get("n") or {},
            "note": dim.get("note"),
        })
    return out


def collect_dimension_summary() -> dict:
    """14 维的可得性计数 + 字段覆盖率，供工作台图例与覆盖率模块使用。"""
    d = _latest_analysis() or {}
    dims = d.get("dimensions") or []
    cov = []
    for row in d.get("coverage") or []:
        if not isinstance(row, dict):
            continue
        cov.append({
            "label": row.get("label") or row.get("field"),
            "valid_n": row.get("valid_n"),
            "total_n": row.get("total_n"),
            "coverage": row.get("coverage"),
        })
    return {
        "availability": _availability_counts(dims) if dims else {},
        "status": _status_counts(dims) if dims else {},
        "coverage": cov,
        "account_period": (d.get("account") or {}).get("period"),
        "account_source": (d.get("account") or {}).get("source_file"),
        "account_as_of": (d.get("account") or {}).get("as_of"),
    }


def collect_actions() -> list[str]:
    """最新报告里的下一步动作。"""
    if not os.path.isdir(REPORTS_DIR):
        return []
    latest = None
    for name in sorted(os.listdir(REPORTS_DIR), reverse=True):
        if re.match(r"analysis-\d{4}-\d{2}-\d{2}\.json$", name):
            latest = os.path.join(REPORTS_DIR, name)
            break
    if not latest:
        return []
    with open(latest, encoding="utf-8") as fh:
        d = json.load(fh)
    return [a if isinstance(a, str) else str(a) for a in (d.get("actions") or [])]


def collect_outreach() -> dict:
    rows = read_jsonl(OUTREACH)
    daily: dict[str, dict] = {}
    for r in rows:
        day = r.get("date") or (r.get("at") or "")[:10]
        b = daily.setdefault(day, {"success": 0, "skipped": 0, "fail": 0,
                                   "total": 0, "question": 0})
        res = (r.get("result") or "").lower()
        if res in ("success", "ok"):
            b["success"] += 1
        elif res in ("skipped", "skip"):
            b["skipped"] += 1
        else:
            b["fail"] += 1
        b["total"] += 1
        if r.get("has_question"):
            b["question"] += 1

    by_kind = {}
    by_style = {}
    for r in rows:
        k = r.get("kind") or "未知"
        by_kind[k] = by_kind.get(k, 0) + 1
        if r.get("style"):
            by_style[r.get("style")] = by_style.get(r.get("style"), 0) + 1

    # ---- 关注回扫队列 ----
    # 留言成功即排进队列，下一轮开头先去关注；超过窗口自动出队，不翻旧账
    cfg = load_config()
    fb = (((cfg.get("engagement") or {}).get("outreach") or {})
          .get("follow_back") or {})
    fb_max_age = int(fb.get("max_age_hours", 24))
    fb_daily = int(fb.get("daily_max", 10))
    self_id = str((cfg.get("account") or {}).get("user_id") or "")
    today_str = now().date().isoformat()

    pending: list[dict] = []
    followed_today = 0
    comments_today = 0
    for r in rows:
        res = (r.get("result") or "").lower()
        if r.get("date") == today_str:
            if r.get("follow") == "done":
                followed_today += 1
            if res in ("success", "ok"):
                comments_today += 1
        if res not in ("success", "ok"):
            continue
        if self_id and str(r.get("author_id") or "") == self_id:
            continue
        state = r.get("follow")
        if state is None:
            state = "pending"        # 老记录没有该字段，按待关注兼容
        if state != "pending":
            continue
        at = _parse_iso(r.get("at"))
        if at is None:
            continue
        if at.tzinfo is None:
            at = at.replace(tzinfo=TZ)
        age_h = (now() - at).total_seconds() / 3600
        if age_h > fb_max_age:
            continue
        pending.append({
            "author": r.get("author_name") or "未知",
            "author_id": r.get("author_id") or "",
            "url": r.get("note_url") or "",
            "kind": r.get("kind") or "",
            "commented_at": r.get("at"),
            "age_hours": round(age_h, 1),
        })
    # 最近的留言先关注 —— 先补上一轮，不是翻旧账
    pending.sort(key=lambda x: str(x.get("commented_at") or ""), reverse=True)

    follow_back = {
        "enabled": bool(fb.get("enabled", False)),
        "pending": len(pending),
        "items": pending[:8],
        "followed_today": followed_today,
        "comments_today": comments_today,
        "daily_max": fb_daily,
        "max_age_hours": fb_max_age,
        "budget": max(0, min(fb_daily, comments_today) - followed_today),
    }

    # 冷却去重：按 author 统计，判断 7 天冷却是否健康
    author_recent = {}
    for r in rows:
        a = r.get("author_name") or r.get("author_id") or "未知"
        author_recent[a] = author_recent.get(a, 0) + 1

    recent = []
    for r in rows[-30:]:
        recent.append({
            "at": r.get("at"),
            "date": r.get("date"),
            "kind": r.get("kind"),
            "author": r.get("author_name") or "未知",
            "result": r.get("result"),
            "style": r.get("style") or "",
            "has_question": bool(r.get("has_question")),
            "text": r.get("text") or "",
            "note": r.get("note") or "",
            "url": r.get("note_url") or "",
        })
    recent.reverse()

    return {
        "total": len(rows),
        "daily": [{"date": d, **v} for d, v in sorted(daily.items())],
        "by_kind": [{"name": k, "value": v} for k, v in
                    sorted(by_kind.items(), key=lambda x: -x[1])],
        "by_style": [{"name": k, "value": v} for k, v in
                     sorted(by_style.items(), key=lambda x: -x[1])],
        "repeat_authors": [{"name": k, "value": v} for k, v in
                           sorted(author_recent.items(), key=lambda x: -x[1])
                           if v > 1],
        "recent": recent,
        "follow_back": follow_back,
    }


def _passed_count(hour: int, mult: int, now_hour: int, now_min: int) -> int:
    """本小时内已过去的触发点个数。

    同一小时内的多个触发点按均匀分布估计：第 i 个落在 60*i/mult 分。
    刚过整点时不能把本小时全部触发点算成「已过」，否则会凭空造出缺卡。
    """
    if hour < now_hour:
        return mult
    if hour > now_hour:
        return 0
    return sum(1 for i in range(mult) if (60.0 * i / mult) <= now_min)


SHIFT_RECEIPT_TASKS = ("outreach", "reply", "backfill")


def scheduler_skips(today: str) -> dict[str, str]:
    """读 automation.log 尾部，取调度器今日主动跳过的班次（有证据才降级）。

    2026-11-12 14:3x 实测：`scheduling suspended`（12:18–14:30 北京）期间
    12:30 班到期，恢复时调度器打
    `skip due automation <id> ... nextRunAt=...` 并按 skip_no_backfill 跳过。
    这不是执行器故障，看板不该误报成「调度疑似停摆」。
    日志时间戳是 UTC ISO，转北京时间后按日期过滤；只读尾部 200KB。
    """
    import re
    path = os.path.expanduser("~/.workbuddy/logs/automation.log")
    if not os.path.exists(path):
        return {}
    try:
        with open(path, "rb") as fh:
            fh.seek(0, 2)
            fh.seek(max(0, fh.tell() - 200000))
            tail = fh.read().decode("utf-8", "ignore")
    except Exception:
        return {}
    pat = re.compile(
        r"^(\S+)\s+\[INFO\] \[LocalAutomationScheduler\] "
        r"skip due automation ([0-9a-f-]{36})", re.M)
    out: dict[str, str] = {}
    for m in pat.finditer(tail):
        try:
            local = datetime.fromisoformat(
                m.group(1).replace("Z", "+00:00")).astimezone(TZ)
        except Exception:
            continue
        if local.strftime("%Y-%m-%d") == today:
            out[m.group(2)] = local.isoformat(timespec="seconds")
    return out


def collect_automation_shifts(today: str, runs: list) -> dict:
    """只读 WorkBuddy DB 的 ACTIVE 班次，与 runs.jsonl 回执逐班关联。

    2026-11-12 起这是判断「工作台有没有停摆」的唯一真实依据。旧逻辑用
    「距上次回执 >240 分钟」硬判，在 4 班制下遇到 23:03 → 次日 12:30 的
    天然 13.5 小时排班空窗会天天误报 bad（用户 10:2x 反馈「工作台停摆」）。
    DB 用 mode=ro 只读，取不到时降级返回 available=False，绝不让看板崩。
    """
    import re
    import sqlite3

    feed = {
        "active_count": 0, "next_due_at": None, "next_in_minutes": None,
        "next_shift_name": None, "today_receipt_count": 0,
        "due_today_count": 0, "state": "unknown", "note": "",
        "skipped_shifts": [],
    }
    out = {"available": False, "shifts": [], "feed": feed}
    db = os.path.expanduser("~/.workbuddy/workbuddy.db")
    if not os.path.exists(db):
        feed["note"] = "未找到 WorkBuddy 自动化数据库"
        return out
    try:
        con = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
        rows = con.execute(
            "select id,name,rrule,next_run_at,created_at from automations "
            "where deleted_at is null and status='ACTIVE' order by next_run_at"
        ).fetchall()
        con.close()
    except Exception as e:
        feed["note"] = f"自动化数据库只读失败：{type(e).__name__}: {e}"
        return out

    now_dt = now()
    skips = scheduler_skips(today)
    today_receipts = [r for r in runs if r.get("date") == today]
    by_shift = {}
    for r in today_receipts:
        sid = r.get("task_id")
        if sid:
            by_shift.setdefault(sid, []).append(r)

    shifts = []
    for sid, name, rrule, nxt, created in rows:
        mh = re.search(r"BYHOUR=(\d+)", rrule or "")
        mm = re.search(r"BYMINUTE=(\d+)", rrule or "")
        hour = int(mh.group(1)) if mh else None
        minute = int(mm.group(1)) if mm else 0
        nxt_dt = None
        if nxt:
            try:
                nxt_dt = datetime.fromtimestamp(nxt / 1000, TZ)
            except Exception:
                pass
        # 新任务当天创建之前的时点不算「应跑」：00:30 班 02:1x 才建，
        # 11-12 的 00:30 本就不存在，不能算成缺卡。
        created_dt = None
        if created:
            try:
                created_dt = datetime.fromtimestamp(created / 1000, TZ)
            except Exception:
                pass
        slot_dt = None
        if hour is not None:
            try:
                slot_dt = datetime.strptime(
                    f"{today} {hour:02d}:{minute:02d}", "%Y-%m-%d %H:%M"
                ).replace(tzinfo=TZ)
            except Exception:
                pass
        due_today = bool(slot_dt and slot_dt <= now_dt and created_dt
                         and slot_dt >= created_dt)
        recs = by_shift.get(sid, [])
        got = {t: sum(1 for r in recs if r.get("task") == t)
               for t in SHIFT_RECEIPT_TASKS}
        short = name
        if "·" in name:
            short = name.split("·", 1)[1].split("（", 1)[0].strip()
        shifts.append({
            "id": sid,
            "name": short or name,
            "full_name": name,
            "hour": hour,
            "minute": minute,
            "slot": f"{hour:02d}:{minute:02d}" if hour is not None else "—",
            "created_at": created_dt.isoformat() if created_dt else None,
            "due_today": due_today,
            "scheduler_skipped_at": skips.get(sid),
            "next_run_at": nxt_dt.isoformat() if nxt_dt else None,
            "next_in_minutes": (int((nxt_dt - now_dt).total_seconds() // 60)
                                if nxt_dt else None),
            "today_receipts": got,
            "today_receipt_total": len(recs),
            "receipt_complete": all(got[t] > 0 for t in SHIFT_RECEIPT_TASKS),
            "last_receipt_at": max((r.get("at") for r in recs), default=None),
        })

    shifts.sort(key=lambda s: (s["hour"] if s["hour"] is not None else 99,
                               s["minute"]))
    feed["active_count"] = len(shifts)
    feed["today_receipt_count"] = len(today_receipts)
    feed["due_today_count"] = sum(1 for s in shifts if s["due_today"])
    pending = sorted(
        [s for s in shifts if s["next_in_minutes"] is not None
         and s["next_in_minutes"] >= 0],
        key=lambda s: s["next_in_minutes"])
    due = pending[0] if pending else None
    if due:
        feed["next_due_at"] = due["next_run_at"]
        feed["next_in_minutes"] = due["next_in_minutes"]
        feed["next_shift_name"] = due["name"]
    # next_run_at 在任务正常跑完后会推进到下一轮；若已过点 30 分钟仍停在旧值，
    # 且本班今日零回执，才是真正的调度停摆。
    passed = [s for s in shifts
              if s["next_in_minutes"] is not None
              and s["next_in_minutes"] < -30
              and s["today_receipt_total"] == 0
              and not s["scheduler_skipped_at"]]
    skipped = [s for s in shifts
              if s["scheduler_skipped_at"] and s["today_receipt_total"] == 0]
    feed["skipped_shifts"] = [f"{s['name']} {s['slot']}" for s in skipped]
    if not shifts:
        feed["state"] = "no_shift"
        feed["note"] = "当前没有任何 ACTIVE 定时任务"
    elif passed:
        feed["state"] = "overdue"
        feed["note"] = f"{len(passed)} 个班次已过触发点 30 分钟仍无回执"
    elif skipped:
        feed["state"] = "skipped"
        feed["note"] = (f"调度器已按 skip_no_backfill 跳过 {len(skipped)} 个"
                        "过期班次（非停摆）")
    elif due and due["next_in_minutes"] <= 30:
        feed["state"] = "due_soon"
        feed["note"] = "班次即将/刚到触发点，等待本轮回执"
    else:
        feed["state"] = "waiting"
        feed["note"] = "当前处于排班空窗，下一班尚未触发"
    out["available"] = True
    out["shifts"] = shifts
    return out


# ---------------------------------------------------------------------------
# 今日执行矩阵（2026-11-12 重写）
#
# 旧矩阵按 TASK_SPEC 的固定整点 hours 推「任务 × 24 小时」格，与真实执行单元
# （4 个 ACTIVE 班次、时点 :30、每班按 O-16 写 3 类回执）完全脱节：
#   1) 8 行 × 24 列 = 192 格，只有 3 个任务「已排班」，180 格是废格；
#   2) 12:30 班因调度暂停延到 14:35 才落回执，落在 14 时格被误标「计划外执行」；
#   3) 任务卡的「应跑」已改取 shifts.feed.due_today_count，矩阵 expect 却仍按整点
#      推算 → 同一屏两套口径自相矛盾。
# 这里直接以 DB 里的 ACTIVE 班次为骨架，用 runs.jsonl 的 task_id 精确归位回执，
# 每班列出「外联 / 回复 / 首评」三格的真实状态，计划外手工回执单独成行。
# 原 grid 保留不动，供近 7 日历史视图回看。
# ---------------------------------------------------------------------------

MATRIX_RECEIPT_LABELS = {"outreach": "外联", "reply": "回复", "backfill": "首评"}
# 同一班同一类若被重复写回执，取最严重的那条暴露问题（O-16 正常应恰好 1 条）
_MATRIX_STATUS_RANK = {"fail": 0, "partial": 1, "success": 2, "skipped": 3}


def _fmt_hm(minute: int) -> str:
    return f"{minute // 60:02d}:{minute % 60:02d}"


def _parse_window(seg: str) -> tuple[int, int] | None:
    """'HH:MM-HH:MM' → (起点分钟, 终点分钟)；24:00 只可作终点。"""
    try:
        a, b = str(seg).split("-", 1)
        h1, m1 = a.strip().split(":", 1)
        h2, m2 = b.strip().split(":", 1)
        x, y = int(h1) * 60 + int(m1), int(h2) * 60 + int(m2)
        if y <= x or y > 1440 or x < 0:
            return None
        return x, y
    except (ValueError, AttributeError):
        return None


def matrix_windows(cfg: dict) -> list[dict]:
    """把 O-15 同日多段窗口摊平成不重叠的 24h 色带，供时间轴着色。

    唯一事实源 = xiaohongshu-ops.yaml 的 engagement.outreach.scheduling；
    读不到时用 2026-11-12 O-15 口径兜底，绝不让看板因配置缺失而崩。
    """
    sched = ((((cfg.get("engagement") or {}).get("outreach") or {})
              .get("scheduling")) or {})
    peaks = [w for w in (_parse_window(x) for x in
                         (sched.get("peak_windows")
                          or ["00:00-02:00", "18:00-24:00"])) if w]
    quiets = [w for w in (_parse_window(x) for x in
                          ([sched.get("quiet_window")]
                           if sched.get("quiet_window")
                           else ["02:00-06:30"])) if w]
    peaks = peaks or [(0, 120), (1080, 1440)]
    quiets = quiets or [(120, 390)]
    pts = {0, 1440}
    for a, b in peaks + quiets:
        pts.add(a)
        pts.add(b)
    bounds = sorted(pts)
    segs: list[dict] = []
    for a, b in zip(bounds, bounds[1:]):
        if any(x <= a and b <= y for x, y in peaks):
            kind = "peak"
        elif any(x <= a and b <= y for x, y in quiets):
            kind = "quiet"
        else:
            kind = "active"
        label = {"peak": "高峰", "quiet": "静默", "active": "常规"}[kind]
        if kind == "peak" and a == 0:
            label = "深夜尾峰"
        elif kind == "peak" and a >= 1080:
            label = "晚间高峰"
        if segs and segs[-1]["kind"] == kind and segs[-1]["label"] == label:
            segs[-1]["end"] = b
            segs[-1]["end_pct"] = round(b / 1440 * 100, 3)
            segs[-1]["end_label"] = _fmt_hm(b)
        else:
            segs.append({
                "start": a, "end": b,
                "start_pct": round(a / 1440 * 100, 3),
                "end_pct": round(b / 1440 * 100, 3),
                "start_label": _fmt_hm(a), "end_label": _fmt_hm(b),
                "kind": kind, "label": label,
                "width_pct": round((b - a) / 1440 * 100, 3),
            })
    return segs


def collect_matrix(today: str, runs: list, shifts: dict) -> dict:
    """以 ACTIVE 班次为行、O-16 三类回执为列的今日执行矩阵。"""
    now_dt = now()
    shift_list = shifts.get("shifts") or []
    sfeed = shifts.get("feed") or {}
    by_shift_id = {s["id"]: s for s in shift_list}
    today_runs = [r for r in runs if r.get("date") == today]

    recs_by_shift: dict[str, list] = {}
    offshift: list[dict] = []
    for r in today_runs:
        sid = r.get("task_id")
        if sid and sid in by_shift_id:
            recs_by_shift.setdefault(sid, []).append(r)
        else:
            # 主会话手工执行 / 已软删除旧任务的回执：如实列出，不塞进任何班次格
            offshift.append({
                "at": r.get("at"),
                "time": (r.get("at") or "")[11:19] or "—",
                "hour": r.get("hour"),
                "task": r.get("task"),
                # 显示名统一取 TASK_SPEC 现名（回执里写死的「08:05 作者首评」
                # 是 11-10 已软删除的旧任务名，和上方任务卡对不上）；原名另存
                "task_name": (TASK_SPEC.get(r.get("task"), {}).get("name")
                              or r.get("task_name") or r.get("task")),
                "raw_task_name": r.get("task_name"),
                "status": (r.get("status") or "").lower() or "unknown",
                "summary": (r.get("summary") or "")[:200],
                "task_id": sid,
                "duration_s": r.get("duration_s"),
            })
    offshift.sort(key=lambda x: x.get("at") or "", reverse=True)

    def one_cell(tr: list, task: str) -> dict:
        if not tr:
            return {"task": task, "count": 0, "status": "none", "at": None,
                    "time": None, "summary": "", "duration_s": None}
        worst = min(tr, key=lambda r: _MATRIX_STATUS_RANK.get(
            (r.get("status") or "").lower(), 9))
        return {
            "task": task,
            "count": len(tr),
            "status": (worst.get("status") or "").lower() or "unknown",
            "at": worst.get("at"),
            "time": (worst.get("at") or "")[11:16] or "—",
            "summary": (worst.get("summary") or "")[:200],
            "duration_s": worst.get("duration_s"),
        }

    rows = []
    for s in shift_list:
        recs = recs_by_shift.get(s["id"], [])
        cells = {t: one_cell([r for r in recs if r.get("task") == t], t)
                 for t in SHIFT_RECEIPT_TASKS}
        got = sum(1 for t in SHIFT_RECEIPT_TASKS if cells[t]["count"] > 0)
        nxt = s.get("next_run_at") or ""
        next_is_today = nxt[:10] == today
        was_skipped = bool(s.get("scheduler_skipped_at")) and bool(recs)
        skipped_only = bool(s.get("scheduler_skipped_at")) and not recs
        if skipped_only:
            state, label = "skipped", "调度器已跳过"
        elif got == 3:
            state, label = "complete", "3 条回执齐"
        elif got > 0:
            state, label = "incomplete", f"回执未齐 {got}/3"
        elif s.get("due_today"):
            state, label = "missing", "过点零回执"
        elif next_is_today and (s.get("next_in_minutes") or 0) >= 0:
            state, label = "pending", "待触发"
        else:
            state, label = "not_scheduled", "今日未排"
        rows.append({
            "id": s["id"], "name": s.get("name"),
            "full_name": s.get("full_name"),
            "slot": s.get("slot"),
            "hour": s.get("hour"), "minute": s.get("minute"),
            "pct": round(((s.get("hour") or 0) * 60 + (s.get("minute") or 0))
                         / 1440 * 100, 3),
            "due_today": bool(s.get("due_today")),
            "state": state, "state_label": label,
            "scheduler_skipped_at": s.get("scheduler_skipped_at"),
            "was_skipped": was_skipped,
            "next_run_at": s.get("next_run_at"),
            "next_in_minutes": s.get("next_in_minutes"),
            "next_is_today": next_is_today,
            "created_at": s.get("created_at"),
            "cells": cells,
            "got": got,
            "missing": (3 - got) if (s.get("due_today") and not skipped_only) else 0,
            "receipt_total": len(recs),
            "receipt_complete": bool(s.get("receipt_complete")),
        })
    rows.sort(key=lambda x: (x["hour"] if x["hour"] is not None else 99,
                             x["minute"] or 0))

    mf = {
        "due_count": sum(1 for x in rows if x["due_today"]),
        "done_count": sum(1 for x in rows if x["receipt_total"] > 0),
        "complete_count": sum(1 for x in rows if x["state"] == "complete"),
        "incomplete_count": sum(1 for x in rows if x["state"] == "incomplete"),
        "missing_count": sum(1 for x in rows if x["state"] == "missing"),
        "skipped_count": sum(1 for x in rows if x["state"] == "skipped"),
        "was_skipped_count": sum(1 for x in rows if x["was_skipped"]),
        "missing_cells": sum(x["missing"] for x in rows),
        "offshift_count": len(offshift),
        "total_receipts": len(today_runs),
        "next_shift_name": sfeed.get("next_shift_name"),
        "next_in_minutes": sfeed.get("next_in_minutes"),
        "state": sfeed.get("state"), "note": sfeed.get("note"),
    }
    axis = {
        "now_hour": now_dt.hour, "now_minute": now_dt.minute,
        "now_pct": round((now_dt.hour * 60 + now_dt.minute) / 1440 * 100, 3),
        "now_label": f"{now_dt.hour:02d}:{now_dt.minute:02d}",
        "windows": matrix_windows(load_config()),
        "marks": [{"slot": x["slot"], "name": x["name"], "pct": x["pct"],
                   "state": x["state"]} for x in rows],
        "ticks": [{"h": h, "pct": round(h / 24 * 100, 3),
                   "label": f"{h:02d}"} for h in (0, 3, 6, 9, 12, 15, 18, 21, 24)],
    }
    return {
        "available": bool(shift_list) or bool(today_runs),
        "today": today,
        "shifts": rows,
        "offshift": offshift,
        "feed": mf,
        "axis": axis,
        "receipt_labels": MATRIX_RECEIPT_LABELS,
        "source_note": ("班次来自 WorkBuddy DB 的 ACTIVE automations（只读）；"
                        "回执按 runs.jsonl 的 task_id 精确归位；"
                        "窗口色带来自 xiaohongshu-ops.yaml 的 O-15 配置。"),
    }


def collect_tasks(today: str) -> dict:
    """定时任务执行情况：应跑次数 vs 实跑回执。"""
    runs = read_jsonl(RUNS)
    shifts = collect_automation_shifts(today, runs)
    if not runs:
        # 没有回执时如实返回空，前端显示「等待首次回执」，不伪造
        pass

    by_task: dict[str, list] = {}
    for r in runs:
        by_task.setdefault(r.get("task") or "unknown", []).append(r)

    current_hour = now().hour
    current_min = now().minute
    tasks = []
    for key, spec in TASK_SPEC.items():
        rs = by_task.get(key, [])
        today_runs = [r for r in rs if r.get("date") == today]
        mult = TASK_MULT.get(key, 1)
        live = spec.get("scheduled", True)

        # 未排班（无 ACTIVE 自动化）的任务不参与「应跑/缺卡」计算。
        # 3 类互动回执的「应跑」直接取 DB 中今天真正已到点的班次数，
        # 不再用固定 hours 推算（会漏掉「新任务当天创建前的时点」）。
        if not live:
            expected_so_far = 0
        elif shifts["available"] and key in SHIFT_RECEIPT_TASKS:
            expected_so_far = shifts["feed"]["due_today_count"]
        else:
            expected_so_far = sum(
                _passed_count(h, mult, current_hour, current_min)
                for h in spec["hours"])

        st = {"success": 0, "partial": 0, "fail": 0, "skipped": 0}
        for r in today_runs:
            s = (r.get("status") or "").lower()
            st[s] = st.get(s, 0) + 1

        dur = [r.get("duration_s") for r in today_runs
               if r.get("duration_s") is not None]
        last = max((r.get("at") for r in today_runs), default=None)

        tasks.append({
            "key": key,
            "name": spec["name"],
            "kind": spec["kind"],
            "per_day": spec["per_day"],
            "hours": spec["hours"],
            "expected_so_far": expected_so_far,
            "actual": len(today_runs),
            "status_counts": st,
            "scheduled": live,
            "missing": (max(0, expected_so_far - len(today_runs)) if live else 0),
            "avg_duration_s": (sum(dur) / len(dur)) if dur else None,
            "last_run_at": last,
            "has_receipt": len(rs) > 0,
        })

    # 时序：按小时统计当日回执
    hourly = [0] * 24
    for r in runs:
        if r.get("date") == today:
            h = r.get("hour")
            if isinstance(h, int) and 0 <= h < 24:
                hourly[h] += 1

    # 「任务 × 小时」矩阵：一格里就能看出「哪个任务、哪个小时、该跑没跑」
    # expect 用当前时点判定（未来的小时 expect=0），让「未到时间」与「漏跑」分得开
    grid = []
    for key, spec in TASK_SPEC.items():
        mult = TASK_MULT.get(key, 1)
        live = spec.get("scheduled", True)
        hour_runs: dict[int, list] = {}
        for r in by_task.get(key, []):
            if r.get("date") != today:
                continue
            h = r.get("hour")
            if isinstance(h, int) and 0 <= h < 24:
                hour_runs.setdefault(h, []).append(r)
        cells = []
        for h in range(24):
            st = {"success": 0, "partial": 0, "fail": 0, "skipped": 0}
            rs = hour_runs.get(h, [])
            for r in rs:
                s = (r.get("status") or "").lower()
                st[s] = st.get(s, 0) + 1
            cells.append({
                "h": h,
                "planned": live and h in spec["hours"],
                "expect": (_passed_count(h, mult, current_hour, current_min)
                           if live and h in spec["hours"] else 0),
                "actual": len(rs),
                "success": st["success"],
                "partial": st["partial"],
                "fail": st["fail"],
                "skipped": st["skipped"],
            })
        grid.append({"key": key, "name": spec["name"], "kind": spec["kind"],
                     "mult": mult, "cells": cells})

    # 近 7 天：固定 7 列，没有回执的日子也占一列并标 has_receipt=false，
    # 否则「近 7 日」只会画出有数据的那 1 根柱子，看起来像只有一天
    daily_runs: dict[str, dict] = {}
    for r in runs:
        d = r.get("date")
        if not d:
            continue
        b = daily_runs.setdefault(d, {"total": 0, "success": 0, "fail": 0,
                                      "skipped": 0, "partial": 0})
        b["total"] += 1
        s = (r.get("status") or "").lower()
        b[s] = b.get(s, 0) + 1

    # 回执机制从第一条回执那天开始，更早的日子没有可比基线，
    # 不能把「当时还没有回执机制」算成「漏跑 52 次」
    tracking_since = min(daily_runs) if daily_runs else today

    base_day = datetime.strptime(today, "%Y-%m-%d")
    window = [(base_day - timedelta(days=i)).strftime("%Y-%m-%d")
              for i in range(6, -1, -1)]

    daily = []
    for d in window:
        agg = daily_runs.get(d, {"total": 0, "success": 0, "fail": 0,
                                 "skipped": 0, "partial": 0})
        day_runs = [r for r in runs if r.get("date") == d]
        row_tasks = []
        for key, spec in TASK_SPEC.items():
            rs = [r for r in day_runs if r.get("task") == key]
            if not rs:
                continue
            st = {"success": 0, "partial": 0, "fail": 0, "skipped": 0}
            for r in rs:
                s = (r.get("status") or "").lower()
                st[s] = st.get(s, 0) + 1
            dur = [r.get("duration_s") for r in rs if r.get("duration_s") is not None]
            row_tasks.append({
                "key": key, "name": spec["name"], "kind": spec["kind"],
                "actual": len(rs), "success": st["success"],
                "partial": st["partial"], "fail": st["fail"],
                "skipped": st["skipped"],
                "avg_duration_s": (sum(dur) / len(dur)) if dur else None,
                "last_at": max((r.get("at") for r in rs), default=None),
            })
        row_tasks.sort(key=lambda x: -x["actual"])

        # 当日「任务 × 小时」矩阵
        # 紧凑数组：[小时, 是否计划时点, 应有, 实跑, 成功, 部分, 失败, 跳过]
        # 计划时点之外的小时也输出（仅当确有回执），否则凌晨手动补跑的回执会在矩阵里
        # 凭空消失，和下方「回执 N 条」对不上账
        g_rows = []
        for key, spec in TASK_SPEC.items():
            mult = TASK_MULT.get(key, 1)
            rs = [r for r in day_runs if r.get("task") == key]
            off_plan = {r.get("hour") for r in rs if isinstance(r.get("hour"), int)
                        and 0 <= r["hour"] < 24}
            cells = []
            for h in sorted(set(spec["hours"]) | off_plan):
                hs = [r for r in rs if r.get("hour") == h]
                st = {"success": 0, "partial": 0, "fail": 0, "skipped": 0}
                for r in hs:
                    s2 = (r.get("status") or "").lower()
                    st[s2] = st.get(s2, 0) + 1
                planned = h in spec["hours"]
                if not planned or d < tracking_since:
                    exp = 0
                elif d == today:
                    exp = _passed_count(h, mult, current_hour, current_min)
                else:
                    exp = mult
                cells.append([h, 1 if planned else 0, exp, len(hs), st["success"],
                              st["partial"], st["fail"], st["skipped"]])
            g_rows.append({"key": key, "name": spec["name"],
                           "mult": mult, "cells": cells})
        # 成功率剔除「跳过」：跳过表示跑了但没有待处理事项，不是失败
        effective = agg["success"] + agg["partial"] + agg["fail"]
        daily.append({
            "date": d,
            **agg,
            "effective": effective,
            "rate": (agg["success"] / effective) if effective else None,
            "has_receipt": agg["total"] > 0,
            "before_tracking": d < tracking_since,
            "tasks": row_tasks,
            "grid": g_rows,
            "runs": [{
                "at": r.get("at"),
                "task": r.get("task"),
                "task_name": r.get("task_name")
                or TASK_SPEC.get(r.get("task"), {}).get("name", r.get("task")),
                "status": r.get("status"),
                "duration_s": r.get("duration_s"),
                "summary": r.get("summary") or "",
            } for r in sorted(day_runs, key=lambda r: r.get("at") or "", reverse=True)],
        })

    recent_runs = sorted(runs, key=lambda r: r.get("at") or "", reverse=True)[:30]
    recent_runs = [{
        "at": r.get("at"),
        "task": r.get("task"),
        "task_name": r.get("task_name") or TASK_SPEC.get(r.get("task"), {}).get("name", r.get("task")),
        "status": r.get("status"),
        "duration_s": r.get("duration_s"),
        "summary": r.get("summary") or "",
        "error": r.get("error") or "",
        "metrics": r.get("metrics") or {},
    } for r in recent_runs]

    # 调度停摆检测（2026-11-12 重写）：旧逻辑按「距上次回执 >120/240 分钟」
    # 硬判，在 4 班制下把 23:03 → 次日 12:30 的天然排班空窗误报成停摆。
    # 现在以 WorkBuddy DB 里 ACTIVE 班次的 next_run_at 为准：
    # 没到下一班 = 正常等待；过点 30 分钟且零回执 = 真停摆。
    feed = shifts["feed"]
    stale = {
        "last_at": None, "minutes": None, "level": "none",
        "last_task": None, "gap_desc": None,
        "state": feed["state"], "note": feed["note"],
        "active_count": feed["active_count"],
        "next_shift_name": feed["next_shift_name"],
        "next_in_minutes": feed["next_in_minutes"],
        "next_due_at": feed["next_due_at"],
        "today_receipt_count": feed["today_receipt_count"],
        "shifts_available": shifts["available"],
        "skipped_shifts": feed.get("skipped_shifts", []),
    }
    if runs:
        try:
            last_r = max(runs, key=lambda r: r.get("at") or "")
            last_at = last_r.get("at") or ""
            t = datetime.fromisoformat(last_at)
            if t.tzinfo is None:
                t = t.replace(tzinfo=TZ)
            minutes = int((now() - t).total_seconds() // 60)
            h, m = divmod(max(minutes, 0), 60)
            stale.update({
                "last_at": last_at,
                "minutes": minutes,
                "last_task": last_r.get("task_name")
                or TASK_SPEC.get(last_r.get("task"), {}).get("name", last_r.get("task")),
                "gap_desc": (f"{h} 小时 {m} 分" if h else f"{m} 分"),
            })
        except Exception:
            pass
    if shifts["available"]:
        stale["level"] = {"overdue": "bad", "due_soon": "warn",
                          "skipped": "warn", "no_shift": "bad"}.get(
                              feed["state"], "none")
    elif stale["minutes"] is not None and stale["minutes"] >= 240:
        # DB 读不到时的降级：保留旧阈值，避免完全失去告警能力
        stale["level"] = "bad"
        stale["note"] = "调度库不可读，降级按回执间隔判断：" + feed["note"]

    return {
        "today": today,
        "current_hour": current_hour,
        "current_minute": current_min,
        "tasks": tasks,
        "hourly": hourly,
        "grid": grid,
        "tracking_since": tracking_since,
        "daily": daily,
        "recent": recent_runs,
        "total_receipts": len(runs),
        "stale": stale,
        "shifts": shifts,
        # 2026-11-12 重写的「今日执行矩阵」：班次 × 三类回执，原 grid 保留给历史日
        "matrix": collect_matrix(today, runs, shifts),
    }


def collect_inbox() -> dict:
    """临时任务。每条带 status（pending/running/done/failed）与 steps 执行过程。"""
    items = read_jsonl(INBOX)
    for it in items:
        # 兼容改造前没有 status 字段的旧记录
        it.setdefault("status", "done" if it.get("done") else "pending")
        it.setdefault("steps", [])
    items.reverse()  # 最新在前
    counts = {"pending": 0, "running": 0, "done": 0, "failed": 0}
    for it in items:
        s = it.get("status", "pending")
        counts[s] = counts.get(s, 0) + 1
    return {
        "items": items,
        "total": len(items),
        "counts": counts,
        "open": [i for i in items if not i.get("done")],
    }


def collect_group(notes: list[dict], field: str) -> list[dict]:
    """按字段分组，输出条数/观看中位数/互动率。"""
    buckets: dict[str, list] = {}
    for n in notes:
        buckets.setdefault(n.get(field) or "未知", []).append(n)
    out = []
    for k, v in buckets.items():
        views = [x["views"] for x in v if x["views"] is not None and not isinstance(x["views"], bool)]
        # CTR 必须按曝光加权：直接取均值会让小曝光的笔记把整体拉偏
        ctr_pairs = [(x["cover_ctr"], x["impressions"]) for x in v
                     if x.get("cover_ctr") is not None and x.get("impressions")]
        ctr_plain = [x["cover_ctr"] for x in v if x.get("cover_ctr") is not None]
        # 有效样本数跟着走：加权用的样本和兜底均值用的样本不是一回事，要如实报
        ctr_valid_n = len(ctr_pairs) or len(ctr_plain)
        tv = sum(views)

        def subset_rate(num_key, scale=1.0):
            """只在分子分母都有效的笔记上算比率；缺失不按 0 计。"""
            pairs = [(x[num_key], x["views"]) for x in v
                     if x.get(num_key) is not None and x.get("views") is not None]
            den = sum(p[1] for p in pairs)
            n = len(pairs)
            return {
                "value": (sum(p[0] for p in pairs) * scale / den) if den else None,
                "valid_n": n,
                "total_n": len(v),
                "partial": bool(v) and n / len(v) < 0.9,
            }

        col_rate = subset_rate("collects")
        fol_rate = subset_rate("follows", 100.0)
        com = sum(x["comments"] for x in v if x["comments"])
        out.append({
            "name": k,
            "count": len(v),
            "views": tv,
            "views_median": median(views) if views else None,
            "views_avg": (tv / len(views)) if views else None,
            "cover_ctr": (
                (sum(c * w for c, w in ctr_pairs) / sum(w for _, w in ctr_pairs))
                if ctr_pairs else ((sum(ctr_plain) / len(ctr_plain)) if ctr_plain else None)
            ),
            "cover_n": ctr_valid_n,
            "cover_partial": bool(v) and ctr_valid_n / len(v) < 0.9,
            "collect_rate": col_rate["value"],
            "collect_n": col_rate["valid_n"],
            "collect_partial": col_rate["partial"],
            "comments_per_note": (com / len(v)) if v else None,
            "follows": sum(x["follows"] for x in v if x["follows"] is not None),
            "follows_n": fol_rate["valid_n"],
            "follows_per_100_views": fol_rate["value"],
            "follows_partial": fol_rate["partial"],
            "small_sample": len(v) < 3,
        })
    # 按中位数排序：按总观看排会让「发得多」被读成「最好」
    out.sort(key=lambda x: (-(x["views_median"] or 0), -x["count"]))
    return out


def collect_publish_hour(notes: list[dict]) -> list[dict]:
    buckets: dict[int, list] = {}
    for n in notes:
        h = n.get("hour")
        if h is None:
            continue
        buckets.setdefault(h, []).append(n)
    out = []
    for h in range(24):
        v = buckets.get(h, [])
        views = [x["views"] for x in v if x["views"] is not None]
        out.append({
            "hour": h,
            "label": f"{h:02d}:00",
            "count": len(v),
            "views_median": median(views) if views else None,
        })
    return out


def collect_account() -> dict:
    """账号总览：粉丝数、近 7 日赞藏与涨粉。

    数据源是 00:10 分析任务落盘的 成片/小红书/_report/account_overview_<日期>.json。
    没有该文件时如实返回 available=False，前端显示「未采集」，不编造。
    """
    files = sorted(glob.glob(ACCOUNT_GLOB))
    if not files:
        # 没有每日快照时，实时采集若可用仍然要让看板出数
        return _merge_account_live({
            "available": False, "reason": "未找到 account_overview_*.json",
            "source": None, "fetch_time": None, "fetch_time_raw": "",
            "fetch_time_inferred": False, "period": "", "period_start": None,
            "period_end": None, "stale_days": None, "freshness": "未知",
            "followers_total": None, "followers_trend": [],
            "followers_gain_in_window": None, "period_follows": None,
            "period_follows_lost": None, "net_follows": None,
            "period_likes": None, "period_collects": None,
            "period_likecollect": None, "period_comments": None,
            "period_shares": None, "period_profile_visits": None,
            "period_views": None, "period_views_note": "",
            "period_exposure": None, "period_cover_ctr": None,
            "period_completion_rate": None, "fans_gender": {},
            "fans_source": {}, "note": "",
        })

    with open(files[-1], encoding="utf-8") as fh:
        d = json.load(fh)

    # 历史粉丝数趋势
    trend = []
    for f in files:
        m = re.search(r"account_overview_(\d{4}-\d{2}-\d{2})\.json$", f)
        if not m:
            continue
        try:
            with open(f, encoding="utf-8") as fh:
                dd = json.load(fh)
        except (json.JSONDecodeError, OSError):
            continue
        ft = dd.get("followers_total")
        if ft is not None:
            trend.append({"date": m.group(1), "fans": ft})

    likes = d.get("period_likes")
    collects = d.get("period_collects")
    follows = d.get("period_follows")
    lost = d.get("period_follows_lost")

    def add(a, b):
        return (a + b) if (a is not None and b is not None) else None

    def sub(a, b):
        return (a - b) if (a is not None and b is not None) else None

    gain = None
    if len(trend) >= 2:
        gain = trend[-1]["fans"] - trend[0]["fans"]

    # ---- 时间可信度 ----
    # 源文件里 fetch_time 可能是半成品文本（如 "2026-10-26 00:1x GMT+8"），
    # 直接渲染会破坏数据可信度。这里做两件事：
    # 1) 用文件落盘时间（mtime）作为可验证的采集时间；
    # 2) 原文保留在 fetch_time_raw，供核对，但页面不用它当时间显示。
    raw_ft = str(d.get("fetch_time") or "")
    fetch_bad = bool(re.search(r"[xX]", raw_ft)) or not raw_ft
    mtime = datetime.fromtimestamp(os.path.getmtime(files[-1]), TZ)
    fetch_time = mtime.strftime("%Y-%m-%d %H:%M")

    # 统计区间的截止日：从 period 文本里取最后一个日期
    period_txt = str(d.get("period") or "")
    ends = re.findall(r"\d{4}-\d{2}-\d{2}", period_txt)
    period_end = ends[-1] if ends else None
    period_start = ends[0] if ends else None
    stale_days = None
    if period_end:
        try:
            stale_days = (now().date() - datetime.strptime(
                period_end, "%Y-%m-%d").date()).days
        except ValueError:
            stale_days = None

    out = {
        "available": True,
        "source": os.path.relpath(files[-1], ROOT),
        "date": d.get("date"),
        "fetch_time": fetch_time,               # 已校正、可直接展示
        "fetch_time_raw": raw_ft,               # 源文件原文（可能含占位符）
        "fetch_time_inferred": fetch_bad,       # 是否按文件落盘时间校正
        "period": period_txt,
        "period_start": period_start,
        "period_end": period_end,
        "stale_days": stale_days,
        "freshness": ("未知" if stale_days is None else
                      "最新" if stale_days <= 1 else
                      "延迟" if stale_days <= 3 else "历史快照"),
        "followers_total": d.get("followers_total"),
        "followers_trend": trend,
        "followers_gain_in_window": gain,
        "period_follows": follows,
        "period_follows_lost": lost,
        "net_follows": sub(follows, lost),
        "period_likes": likes,
        "period_collects": collects,
        "period_likecollect": add(likes, collects),
        "period_comments": d.get("period_comments"),
        "period_shares": d.get("period_shares"),
        "period_profile_visits": d.get("period_profile_visits"),
        "period_views": d.get("period_views"),
        "period_views_note": ("后台只给「万」级文本，保留原文"
                              if isinstance(d.get("period_views"), str) else ""),
        "period_exposure": d.get("period_exposure"),
        "period_cover_ctr": d.get("period_cover_ctr"),
        "period_completion_rate": d.get("period_completion_rate"),
        "fans_gender": d.get("fans_gender") or {},
        "fans_source": d.get("fans_source") or {},
        "note": d.get("notes") or "",
    }
    return _merge_account_live(out)


def _merge_account_live(base: dict) -> dict:
    """把 30 分钟一次的实时采集并进账号总览。

    覆盖：粉丝总数、关注数、获赞与收藏累计、近 7 日全部聚合值。
    实时采集失效或过旧时保留每日快照的值，并如实标出数据年龄与失败原因。
    """
    base["live"] = False
    base["live_age_minutes"] = None
    base["live_age_text"] = None
    base["live_level"] = "none"
    base["live_error"] = None
    base["live_at"] = None

    try:
        with open(ACCOUNT_LIVE, encoding="utf-8") as fh:
            live = json.load(fh)
    except (OSError, json.JSONDecodeError):
        base["live_error"] = "尚无实时采集快照"
        return base

    if not live.get("ok"):
        base["live_error"] = live.get("error") or "实时采集失败"
        return base

    at = live.get("at")
    try:
        t = datetime.fromisoformat(at)
        if t.tzinfo is None:
            t = t.replace(tzinfo=TZ)
    except (TypeError, ValueError):
        base["live_error"] = "实时快照时间无效"
        return base

    age = int((now() - t).total_seconds() // 60)
    base["live"] = True
    base["live_age_minutes"] = age
    base["live_age_text"] = (f"{age} 分钟前" if age < 60
                             else f"{age // 60} 小时 {age % 60} 分钟前")
    base["live_level"] = ("ok" if age <= ACCOUNT_FRESH_OK else
                          "warn" if age <= ACCOUNT_FRESH_WARN else "bad")
    base["live_at"] = at
    # 有 error 说明本次采集失败、显示的是上一次成功的数
    base["live_error"] = live.get("error")
    if live.get("consecutive_fail"):
        base["live_fail_count"] = live["consecutive_fail"]
    base["available"] = True
    base["reason"] = None

    # 即时值
    for key in ("followers_total", "following_total", "faved_total"):
        if live.get(key) is not None:
            base[key] = live[key]

    # 近 7 日聚合：实时接口是滚动窗口，比每日快照新
    for key in ("period_start", "period_end", "period_likes", "period_collects",
                "period_comments", "period_shares", "period_follows",
                "period_follows_lost", "period_profile_visits", "period_views",
                "period_exposure", "period_cover_ctr", "period_completion_rate",
                "avg_watch_s"):
        if live.get(key) is not None:
            base[key] = live[key]

    def add(a, b):
        return (a + b) if (a is not None and b is not None) else None

    def sub(a, b):
        return (a - b) if (a is not None and b is not None) else None

    base["net_follows"] = (live.get("period_net_follows")
                           if live.get("period_net_follows") is not None
                           else sub(base.get("period_follows"),
                                    base.get("period_follows_lost")))
    base["period_likecollect"] = add(base.get("period_likes"),
                                     base.get("period_collects"))
    # 实时接口给的是精确数字，不再是「万」级文本
    if not isinstance(base.get("period_views"), str):
        base["period_views_note"] = ""

    # 区间被实时数据刷新了，统计口径的两个派生字段必须跟着重算，
    # 否则会出现「数据截至 10-26」却标着「延迟 2 天」的自相矛盾
    ps, pe = base.get("period_start"), base.get("period_end")
    if ps and pe:
        base["period"] = f"{ps} 至 {pe}（近7日）"
        try:
            sd = (now().date() - datetime.strptime(pe, "%Y-%m-%d").date()).days
        except ValueError:
            sd = None
        base["stale_days"] = sd
        base["freshness"] = ("未知" if sd is None else
                             "最新" if sd <= 1 else
                             "延迟" if sd <= 3 else "历史快照")

    # 粉丝走势：把今天这一点刷新为实时值
    fans = live.get("followers_total")
    if fans is not None:
        today = now().date().isoformat()
        tr = list(base.get("followers_trend") or [])
        if tr and tr[-1].get("date") == today:
            tr[-1]["fans"] = fans
        else:
            tr = tr + [{"date": today, "fans": fans}]
        base["followers_trend"] = tr
        if len(tr) >= 2:
            base["followers_gain_in_window"] = tr[-1]["fans"] - tr[0]["fans"]

    prev_src = base.get("source")
    base["source"] = ("实时采集 creator.xiaohongshu.com"
                      + (f"（每日快照 {prev_src}）" if prev_src else ""))
    base["fetch_time"] = t.strftime("%Y-%m-%d %H:%M")
    return base


def latest_report_overall() -> tuple[dict | None, str | None]:
    """最新每日分析报告的 overall —— KPI 优先采用它，保证与既有报告口径一致。"""
    if not os.path.isdir(REPORTS_DIR):
        return None, None
    latest = None
    for name in sorted(os.listdir(REPORTS_DIR), reverse=True):
        if re.match(r"analysis-\d{4}-\d{2}-\d{2}\.json$", name):
            latest = os.path.join(REPORTS_DIR, name)
            break
    if not latest:
        return None, None
    with open(latest, encoding="utf-8") as fh:
        d = json.load(fh)
    return d.get("overall") or {}, os.path.basename(latest)


def collect_hourly() -> dict:
    """近 1 小时浏览增量最高的笔记（2026-11-12 v2 口径）。

    ⚠️ 小红书后台没有「按小时」的浏览曲线，只能靠**快照相减**。
    note_views.jsonl 里有两类**互不兼容**的快照：
      · ledger   —— raw_*.json / live-sample（逐篇明细；实测同日内容完全一致）
      · analysis —— analysis_*.json（分析报告口径，views 与 ledger 不同）
    跨类相减会出现「累计浏览倒退」（11-12 实测 87 条可比、45 条负、0 条正、
    合计 -1612），所以本模块**只在同族内配对**。

    配对规则（优先级从高到低）：
      1) last 取时间最新的快照，ref 由近及远找同族、间隔 ≥50 分钟者；
      2) 每对必须 neg==0（累计浏览不得倒退）且 pos>0（确有增长）；
         全零增长对＝底层数据停更时反复写入的重复快照，直接跳过；
      3) 最新 last 找不到合格 ref 时，last 才依次回退到上一条；
      4) 全部不合格 → available=False 整卡停用，绝不展示「最大值 0」或负数。
    """
    snaps = _load_note_views()
    if not snaps:
        snaps = seed_note_views()

    out = {
        "available": False,
        "window_min": None,
        "window_label": "—",
        "is_hourly": False,
        "best": None,
        "top": [],
        "total_delta": None,
        "changed_notes": None,
        "scanned": 0,
        "snapshot_count": len(snaps),
        "latest_at": snaps[-1].get("at") if snaps else None,
        "oldest_at": snaps[0].get("at") if snaps else None,
        "reason": "", "reason_short": "", "discordant": 0,
        "cross_source": False, "stale_hours": None,
        "source_stale_hours": None, "source_file": None,
        "degraded": False, "pairs_skipped": 0,
        "pair_ref_at": None, "pair_last_at": None,
    }
    if len(snaps) < 2:
        out["reason"] = "快照不足 2 个，无法计算增量"
        return out

    cur = now()

    def _family(src):
        # 2026-11-12 实证：raw_2026-11-10.json 与同日 live-sample 的
        # 93 篇笔记 views 逐条一致；analysis_* 是另一套报告口径。
        s = str(src or "")
        return "analysis" if s.startswith("analysis_") else "ledger"

    def _delta_rows(ref, last):
        a, b = ref.get("notes") or {}, last.get("notes") or {}
        rows = []
        for title, nb in b.items():
            na = a.get(title)
            if not na:
                continue
            v1, v0 = nb.get("views"), na.get("views")
            if v1 is None or v0 is None:
                continue
            rows.append({
                # 2026-11-16 起快照键改用 noteId，标题只作展示：有 title 字段优先，回退到键
                "title": nb.get("title") or title,
                "delta": v1 - v0,
                "views": v1,
                "likes": nb.get("likes"),
                "collects": nb.get("collects"),
                "comments": nb.get("comments"),
            })
        rows.sort(key=lambda x: (-x["delta"], -(x["views"] or 0)))
        return rows

    chosen = None
    rejected = {"cross": 0, "discordant": 0, "zero": 0}
    for j in range(len(snaps) - 1, 0, -1):
        last = snaps[j]
        last_at = _parse_iso(last.get("at"))
        if not last_at:
            continue
        fam = _family(last.get("src"))
        for i in range(j - 1, -1, -1):
            ref = snaps[i]
            ref_at = _parse_iso(ref.get("at"))
            if not ref_at:
                continue
            gap = (last_at - ref_at).total_seconds() / 60.0
            if gap < 50:
                continue
            if _family(ref.get("src")) != fam:
                rejected["cross"] += 1
                continue
            rows = _delta_rows(ref, last)
            if not rows:
                continue
            pos = sum(1 for r in rows if r["delta"] > 0)
            neg = sum(1 for r in rows if r["delta"] < 0)
            if neg:
                # 累计浏览是单调计数器，出现倒退只可能是口径串了
                rejected["discordant"] += 1
                continue
            if pos == 0:
                # 内容完全相同的重复快照，不构成新的采样点
                rejected["zero"] += 1
                continue
            chosen = (ref, last, ref_at, last_at, rows, gap, pos)
            break
        if chosen:
            break

    # 底层逐篇明细源的新鲜度：解释「为什么窗口被迫拉这么宽」
    src = _newest_raw()
    if src and os.path.exists(src):
        try:
            smt = datetime.fromtimestamp(os.path.getmtime(src), TZ)
            out["source_file"] = os.path.basename(src)
            out["source_stale_hours"] = max(
                0, int((cur - smt).total_seconds() // 3600))
        except (OSError, ValueError):
            pass

    if not chosen:
        newest_at = _parse_iso(snaps[-1].get("at")) or cur
        stale_hours = max(0, int((cur - newest_at).total_seconds() // 3600))
        out.update({
            "available": False,
            "reason_short": ("快照口径不一致" if rejected["discordant"]
                             else "明细快照无有效增长"),
            "reason": (
                f"没有可用的同族增长快照对：跳过跨口径 {rejected['cross']} 对、"
                f"累计倒退 {rejected['discordant']} 对、零增长重复 {rejected['zero']} 对；"
                f"最新快照距今 {stale_hours} 小时"
                + (f"，底层明细源 {out['source_file']} 已 "
                   f"{out['source_stale_hours']} 小时未更新"
                   if out["source_stale_hours"] is not None else "")
                + "。增量卡已停用，不展示估算值。"),
            "discordant": rejected["discordant"],
            "stale_hours": stale_hours,
            "window_label": "增量不可用",
        })
        return out

    ref, last, ref_at, last_at, rows, gap_f, pos = chosen
    gap_min = int(round(gap_f))
    stale_hours = max(0, int((cur - last_at).total_seconds() // 3600))
    out.update({
        "available": True,
        "window_min": gap_min,
        "is_hourly": 50 <= gap_min <= 90,
        "best": rows[0],
        "top": rows[:5],
        "total_delta": sum(r["delta"] for r in rows),
        "changed_notes": sum(1 for r in rows if r["delta"]),
        "scanned": len(rows),
        "discordant": 0,
        "cross_source": False,
        "stale_hours": stale_hours,
        "degraded": gap_min > 90 or stale_hours > 6,
        "pairs_skipped": sum(rejected.values()),
        "pair_ref_at": ref.get("at"),
        "pair_last_at": last.get("at"),
    })
    if out["is_hourly"]:
        out["window_label"] = "近 1 小时"
    elif gap_min < 60:
        out["window_label"] = f"近 {gap_min} 分钟"
    elif gap_min < 60 * 20:
        h = gap_min / 60
        out["window_label"] = f"近 {h:.1f}".rstrip("0").rstrip(".") + " 小时"
    else:
        d = gap_min / 1440
        out["window_label"] = f"近 {d:.1f}".rstrip("0").rstrip(".") + " 天"
    out["reason"] = (
        f"对比 {ref_at.strftime('%m-%d %H:%M')} → "
        f"{last_at.strftime('%m-%d %H:%M')}（{gap_min} 分钟，"
        f"{len(rows)} 条可比笔记，{pos} 条增长、0 条倒退）；"
        f"跳过 {out['pairs_skipped']} 对不可比/零增长快照"
        + (f"；底层明细源 {out['source_file']} 已 "
           f"{out['source_stale_hours']} 小时未更新"
           if out["source_stale_hours"] is not None else "")
    )
    return out


def _parse_iso(s):
    if not s:
        return None
    try:
        return datetime.fromisoformat(s)
    except (ValueError, TypeError):
        return None


def _load_note_views() -> list[dict]:
    rows = read_jsonl(NOTE_VIEWS)
    rows = [r for r in rows if r.get("at") and isinstance(r.get("notes"), dict)]
    rows.sort(key=lambda r: r["at"])
    return rows


def _num(x):
    if x is None:
        return None
    s = str(x).replace(",", "").strip()
    if s in ("", "-", "—"):
        return None
    try:
        return int(float(s))
    except ValueError:
        return None


def _parse_raw_rows(path: str) -> dict:
    """解析 _report/raw_<日期>.json 的表格行 → {标题: 指标}。

    行结构（内容分析表）：[标题+发布时间, 曝光, 观看, 封面点击率, 点赞, 评论, 收藏, 涨粉, 分享, 人均观看时长, 弹幕, 操作]

    2026-11-11 修正：第 9 列（index 8）是**分享**，不是评论；评论在 index 5。
    旧快照（≤2026-11-10）的 comments 实际存的是分享数，属历史错位，不回填。
    """
    try:
        with open(path, encoding="utf-8") as fh:
            rows = json.load(fh)
    except (OSError, json.JSONDecodeError):
        return {}
    out = {}
    if not isinstance(rows, list):
        return out
    for r in rows:
        if not isinstance(r, list) or len(r) < 9:
            continue
        title = str(r[0] or "").split("\n")[0].strip()
        if not title:
            continue
        out[title] = {
            "views": _num(r[2]),
            "likes": _num(r[4]),
            "collects": _num(r[6]),
            "comments": _num(r[5]) if len(r) > 5 else None,   # 评论=index 5；index 8 是分享，不写入（快照格式固定 4 键）
        }
    return out


def seed_note_views() -> list[dict]:
    """回填历史快照：每天 00:1x 的 raw 表格 + 当前 metrics.json（若更新）。"""
    snaps = _load_note_views()
    seen = {s.get("at") for s in snaps}
    added = []
    for path in sorted(glob.glob(os.path.join(REPORT_DIR, "raw_*.json"))):
        m = re.search(r"raw_(\d{4}-\d{2}-\d{2})\.json$", path)
        if not m:
            continue
        notes = _parse_raw_rows(path)
        if len(notes) < 5:
            continue
        at = f"{m.group(1)}T00:27:00+08:00"
        if at in seen:
            continue
        added.append({"at": at, "src": os.path.basename(path), "notes": notes})
        seen.add(at)
    if added:
        _append_note_views(added)
        snaps = _load_note_views()
    return snaps


def sample_note_views() -> dict | None:
    """服务定时调用：明细源确实更新了才追加一个快照。

    2026-11-11 防误写：与上一条快照间隔 <5 小时不写、标题数 <50 不写。
    2026-11-12 二次修复（增量榜 -1612 的根因之一）：
      旧代码拿**任意口径**的最后一条快照（当时是 analysis_2026-11-11）比签名，
      于是从「5 小时没更新的 raw_2026-11-10.json」读出的陈旧明细被误判成
      「内容有变化」，在 11-11 20:17 追加了一条时间戳新鲜、内容却与 11-10
      完全相同的 live-sample。现在改成：
        1) 只与**同族**（ledger = raw_* / live-sample）最后一条比；
        2) 底层明细文件 mtime 没有前进，绝不写新快照；
        3) 签名与同族上一条相同，也不写。
      并把 src_file / src_mtime 记进快照，便于日后诊断数据源停更。
    """
    snaps = _load_note_views()
    ledger = [s for s in snaps
              if not str(s.get("src") or "").startswith("analysis_")]
    last_ledger = ledger[-1] if ledger else None
    if last_ledger:
        prev = _parse_iso(last_ledger.get("at"))
        if prev and (now() - prev).total_seconds() < 300 * 60:
            return None

    src = _newest_raw()
    notes = _parse_raw_rows(src) if src else {}
    if len(notes) < 5:
        notes = _metrics_notes()
        if notes:
            src = METRICS
    if len(notes) < 50:
        return None

    src_mtime = None
    if src and os.path.exists(src):
        try:
            src_mtime = datetime.fromtimestamp(os.path.getmtime(src), TZ)
        except (OSError, ValueError):
            pass
    if src_mtime and last_ledger:
        # 老快照没有 src_mtime 时退回用 at 作基线（时间戳本身也比文件 mtime 新）
        base = (_parse_iso(last_ledger.get("src_mtime"))
                or _parse_iso(last_ledger.get("at")))
        if base and src_mtime <= base:
            return None   # 底层明细没更新，不能造「新鲜但陈旧」的采样点

    sig = {k: v.get("views") for k, v in notes.items()}
    if last_ledger:
        prev_sig = {k: v.get("views")
                    for k, v in (last_ledger.get("notes") or {}).items()}
        if prev_sig == sig:
            return None   # 内容没变，不写重复快照
    snap = {
        "at": now().isoformat(timespec="seconds"),
        "src": "live-sample",
        "src_file": os.path.basename(src) if src else None,
        "src_mtime": src_mtime.isoformat(timespec="seconds") if src_mtime else None,
        "notes": notes,
    }
    _append_note_views([snap])
    return snap


def _newest_raw() -> str | None:
    files = glob.glob(os.path.join(REPORT_DIR, "raw_*.json"))
    return max(files, key=os.path.getmtime) if files else None


def _metrics_notes() -> dict:
    if not os.path.exists(METRICS):
        return {}
    try:
        with open(METRICS, encoding="utf-8") as fh:
            raw = json.load(fh)
    except (OSError, json.JSONDecodeError):
        return {}
    out = {}
    for n in raw.get("notes") or []:
        t = (n.get("title") or "").strip()
        if not t:
            continue
        out[t] = {
            "views": n.get("views"),
            "likes": n.get("likes"),
            "collects": n.get("collects"),
            "comments": n.get("comments"),
        }
    return out


def _append_note_views(snaps: list[dict]) -> None:
    os.makedirs(os.path.dirname(NOTE_VIEWS), exist_ok=True)
    with open(NOTE_VIEWS, "a", encoding="utf-8") as fh:
        for s in snaps:
            fh.write(json.dumps(s, ensure_ascii=False) + "\n")


def _sched_at(date: str, time_text: str):
    try:
        hh, mm = [int(x) for x in str(time_text).split(":")[:2]]
        y, mo, d = [int(x) for x in str(date).split("-")]
        return datetime(y, mo, d, hh, mm, tzinfo=TZ)
    except (ValueError, TypeError):
        return None


def _norm_title(t) -> str:
    """标题归一化：去掉空白与标点，用于把台账条目和历史笔记对上号。"""
    return re.sub(r"[\s\u3000\W_]+", "", str(t or ""))


def _history_notes() -> tuple[list[dict], dict]:
    """历史已发布笔记 —— 日历回填用。

    来源 data/metrics.json（00:10 分析任务产出的 78 篇），给发布时间、形式与
    单篇观看/赞/藏/评。数据时间取 note_views 最新采样点（与 metrics 同源），
    如实标出，不当实时值用。
    """
    try:
        with open(METRICS, encoding="utf-8") as fh:
            doc = json.load(fh)
    except (OSError, json.JSONDecodeError):
        return [], {"available": False, "reason": "metrics.json 读不到", "count": 0}

    raw = doc.get("notes") if isinstance(doc.get("notes"), list) else []

    data_at = None
    try:
        rows = read_jsonl(NOTE_VIEWS)
        if rows:
            data_at = max(rows, key=lambda r: str(r.get("at") or "")).get("at")
    except Exception:
        pass
    if not data_at and doc.get("date"):
        data_at = f"{doc['date']}T00:27:00+08:00"

    notes: list[dict] = []
    for n in raw:
        pa = str(n.get("published_at") or "")
        if len(pa) < 16:
            continue
        notes.append({
            "title": n.get("title") or "（无标题）",
            "date": pa[:10],
            "time": pa[11:16],
            "at": pa,
            "kind": n.get("format") or "image",
            "topic": n.get("topic"),
            "views": n.get("views"),
            "likes": n.get("likes"),
            "comments": n.get("comments"),
            "collects": n.get("collects"),
            "linked": None,
        })
    notes.sort(key=lambda x: (x["date"], x["time"]))
    return notes, {
        "available": bool(notes),
        "count": len(notes),
        "data_at": data_at,
        "date_range": [notes[0]["date"], notes[-1]["date"]] if notes else None,
        "source": os.path.relpath(METRICS, ROOT),
    }


def _profile_notes() -> tuple[dict, dict]:
    """平台前台主页只读巡检缓存 —— 「发没发」的第三路硬证据。

    2026-11-13：平台定时由平台服务器到点发布，本机不写发布回执；
    `data/metrics.json` 又随 00:10 分析任务停更于 11-10，导致 11-11 起
    真实已发的条目被 `collect_schedule()` 一律误判 `missed`。
    这里只读 `profile_notes.json`（由 collect_profile_notes.py 落盘），
    **不开浏览器**；缓存缺失或过期时如实标 `fresh=False`，由调用方降级。
    """
    meta = {
        "available": False, "count": 0, "checked_at": None,
        "fresh": False, "stale_hours": None,
        "source": os.path.relpath(PROFILE_NOTES, ROOT),
    }
    try:
        with open(PROFILE_NOTES, encoding="utf-8") as fh:
            doc = json.load(fh)
    except (OSError, json.JSONDecodeError):
        return {}, meta
    notes = doc.get("notes") or []
    if not notes:
        return {}, meta
    by_id: dict[str, dict] = {}
    by_title_date: dict[tuple, dict] = {}
    for n in notes:
        nid = str(n.get("note_id") or "").strip()
        if nid:
            by_id[nid] = n
        key = (str(n.get("date") or ""), _norm_title(n.get("title")))
        if key[0] and key[1]:
            by_title_date[key] = n
    checked_at = doc.get("checked_at")
    age = None
    if checked_at:
        try:
            age = (now() - datetime.fromisoformat(checked_at)).total_seconds() / 3600
        except (ValueError, TypeError):
            pass
    meta.update({
        "available": True,
        "count": len(notes),
        "checked_at": checked_at,
        "stale_hours": round(age, 1) if age is not None else None,
        "fresh": bool(age is not None and 0 <= age <= PROFILE_FRESH_HOURS),
    })
    return {"by_id": by_id, "by_title_date": by_title_date}, meta


def _package_state(slug: str | None, kind: str) -> dict:
    """发布包就绪检查 —— 只查文件在不在，不评判质量。

    质量由发布前硬门（doctor + check_publish_package + visual-review）负责，
    看板这里只回答一个问题：点了「立刻执行」，有没有东西可发。
    """
    if not slug:
        return {"ready": False, "reason": "台账未填发布包路径", "files": None}
    d = os.path.join(ROOT, slug)
    if not os.path.isdir(d):
        return {"ready": False, "reason": "发布包目录不存在", "files": None}
    title_ok = os.path.isfile(os.path.join(d, "title.txt"))
    body_ok = os.path.isfile(os.path.join(d, "body.txt"))
    if kind == "video":
        mp4 = glob.glob(os.path.join(d, "*.mp4"))
        ok = title_ok and bool(mp4)
        miss = []
        if not title_ok:
            miss.append("title.txt")
        if not mp4:
            miss.append("成片 mp4")
        return {"ready": ok, "reason": "" if ok else "缺 " + "、".join(miss),
                "files": len(mp4), "body": body_ok}
    imgs: list[str] = []
    for sub in ("images", ""):
        p = os.path.join(d, sub) if sub else d
        if os.path.isdir(p):
            imgs += glob.glob(os.path.join(p, "*.png")) + glob.glob(os.path.join(p, "*.jpg"))
    # 根目录的封面/预览图不算页图，只在 images/ 为空时才参考
    page_imgs = glob.glob(os.path.join(d, "images", "*.png")) + \
        glob.glob(os.path.join(d, "images", "*.jpg"))
    n = len(page_imgs) or len(imgs)
    ok = title_ok and n > 0
    miss = []
    if not title_ok:
        miss.append("title.txt")
    if n == 0:
        miss.append("页图")
    return {"ready": ok, "reason": "" if ok else "缺 " + "、".join(miss),
            "files": n, "body": body_ok}


def collect_first_comment_gaps() -> dict:
    """读 check_first_comment_gaps.py 的只读巡检结果，供看板显示首评缺口。

    数据来自 dashboard/data/first_comment_gaps.json（用户在线时手动跑脚本产出）。
    本函数只做文件读取，绝不触发浏览器通道，也不发评论、不改台账。
    巡检超过 6 小时标 stale，避免把旧结论当实时状态展示。
    """
    empty = {"available": False, "count": 0, "gaps": [], "checked_at": None,
             "scope": None, "stale": False, "note": "尚未跑过首评缺口巡检"}
    path = os.path.join(ROOT, "dashboard", "data", "first_comment_gaps.json")
    if not os.path.exists(path):
        return empty
    try:
        with open(path, encoding="utf-8") as fh:
            d = json.load(fh)
    except (OSError, ValueError):
        return empty
    if not d.get("ok"):
        return dict(empty, note=f"上次巡检失败：{d.get('error') or '未知原因'}")
    checked = d.get("checked_at") or ""
    stale = False
    if checked:
        try:
            age = (now() - datetime.fromisoformat(checked)).total_seconds()
            stale = age > 6 * 3600
        except (ValueError, TypeError):
            stale = True
    return {
        "available": True,
        "count": len(d.get("gaps") or []),
        "gaps": d.get("gaps") or [],
        "checked_at": checked,
        "scope": d.get("scope"),
        "published_checked": d.get("published_checked"),
        "scheduled_skipped": d.get("scheduled_skipped"),
        "stale": stale,
        "note": "定时未发笔记已排除" if d.get("scheduled_skipped") else "",
    }


def collect_reply_gaps() -> dict:
    """读「有效留言回复缺口」只读巡检结果，供看板判 reply 的真实结果。

    O-18（2026-11-13 用户「回复有效留言是优先级很高的任务 必须保证及时性」）：
    旧口径只看 runs.jsonl 回执，3 条回执齐 → 矩阵不报缺轮次，掩盖了连续 6 班
    「未跳通知页」的零产出。改为一律读 dashboard/data/reply_gaps.json。

    本函数只读缓存文件，绝不触发浏览器通道、不发评论、不改台账。
    巡检本身超过 SLA（默认 2h，来自 yaml 的 reply_within_hours）没刷新即标
    stale 并进 attention —— **检查机制停摆本身也要被看见**，不许再静默。
    """
    empty = {"available": False, "count": 0, "gaps": [], "checked_at": None,
             "stale": False, "sla_hours": 2, "overdue_count": 0,
             "oldest_age_hours": None, "excluded_count": 0,
             "note": "尚未跑过有效留言巡检"}
    path = os.path.join(ROOT, "dashboard", "data", "reply_gaps.json")
    if not os.path.exists(path):
        return empty
    try:
        with open(path, encoding="utf-8") as fh:
            d = json.load(fh)
    except (OSError, ValueError):
        return dict(empty, note="回复缺口台账读取失败")
    if not d.get("ok"):
        return dict(empty, note=f"上次回复巡检失败：{d.get('error') or '未知原因'}")
    checked = d.get("checked_at") or ""
    sla = float(d.get("sla_hours") or 2)
    stale = True
    if checked:
        try:
            age = (now() - datetime.fromisoformat(checked)).total_seconds()
            stale = age > sla * 3600
        except (ValueError, TypeError):
            stale = True
    gaps = d.get("gaps") or []
    return {
        "available": True,
        "count": len(gaps),
        "gaps": gaps,
        "checked_at": checked,
        "stale": stale,
        "sla_hours": sla,
        "overdue_count": int(d.get("overdue_count") or 0),
        "oldest_age_hours": d.get("oldest_age_hours"),
        "excluded_count": len(d.get("excluded") or []),
        "method": d.get("method"),
        "scope": d.get("scope"),
        "note": ("回复巡检超过 SLA 未刷新，检查机制可能停摆" if stale
                 else "纯文本巡检，回复前须核实线程归属与是否已答"),
    }


def collect_schedule() -> dict:
    """发布时间线 —— 已定的排期 + 台账状态 + 执行回执交叉校验。

    状态只认两类证据：台账（人点的按钮）与 runs.jsonl 里 publish-image /
    publish-video 的真实回执。没有回执而过点 60 分钟，就如实记「窗口已过」，
    不猜「大概发了」。
    """
    doc: dict = {}
    try:
        with open(SCHEDULE_FILE, encoding="utf-8") as fh:
            doc = json.load(fh)
    except (OSError, json.JSONDecodeError):
        doc = {}
    raw = doc.get("items") if isinstance(doc.get("items"), list) else []

    runs = read_jsonl(RUNS)
    receipts: dict[tuple, list] = {}
    for r in runs:
        alias = r.get("task")
        if alias not in ("publish-image", "publish-video"):
            continue
        kind = "image" if alias == "publish-image" else "video"
        receipts.setdefault((r.get("date"), kind), []).append(r)

    # 历史笔记先取一次：既用来回填日历，也用来校正「台账写着待发、平台其实早发了」的过时状态
    hist, hist_meta = _history_notes()
    hist_idx = {(h["date"], _norm_title(h["title"])): h for h in hist}
    # 第三路证据：平台前台主页只读巡检缓存（只读文件，不开浏览器）
    prof, prof_meta = _profile_notes()

    moment = now()
    today = moment.strftime("%Y-%m-%d")
    items: list[dict] = []
    for it in raw:
        date = str(it.get("date") or "")
        time_text = str(it.get("time") or "")
        at = _sched_at(date, time_text)
        kind = str(it.get("kind") or "image")
        status = str(it.get("status") or "planned")
        evidence = "台账"
        rs = receipts.get((date, kind), [])
        ok_runs = [x for x in rs if str(x.get("status")) == "success"]
        bad_runs = [x for x in rs if str(x.get("status")) not in ("success", "skipped")]
        posted = hist_idx.get((date, _norm_title(it.get("title"))))

        if status in ("planned", "queued"):
            # 平台前台主页缓存优先级最高：note_id 精确命中 > 同标题同日命中。
            # 平台定时由平台服务器发布，本机没有发布回执，不能拿「没回执」当「没发」。
            phit = prof.get("by_id", {}).get(str(it.get("note_id") or "")) \
                if it.get("note_id") else None
            pmatch = "note_id 精确命中" if phit else ""
            if not phit:
                phit = prof.get("by_title_date", {}).get(
                    (date, _norm_title(it.get("title"))))
                pmatch = "标题+日期命中" if phit else ""
            if phit:
                status, evidence = "published", (
                    f"平台前台主页（{pmatch}，缓存 {prof_meta.get('checked_at') or '—'}）")
            elif ok_runs:
                status, evidence = "published", "执行回执"
            elif posted:
                # 排期锁/台账里还写着「待发」，但平台同日已有同标题笔记：以平台为准
                status, evidence = "published", "平台笔记数据（同标题同日已发）"
            elif bad_runs:
                status, evidence = "failed", "执行回执（失败）"
            elif at and moment >= at + timedelta(minutes=60) and date <= today:
                if prof_meta.get("fresh"):
                    status, evidence = "missed", (
                        "时钟：窗口已过 60 分钟，无回执；前台缓存刚回读，确认未发")
                else:
                    # 缓存缺失/过期时，「缓存里没有」不能反推「没发」
                    status, evidence = "check", (
                        "平台结果未回读：前台主页缓存缺失或已过期，不擅自判定失败")

        pkg = _package_state(it.get("slug"), kind) if status != "cancelled" else \
            {"ready": False, "reason": "已取消，不检查", "files": None}
        mins = int((at - moment).total_seconds() // 60) if at else None
        items.append({
            "id": it.get("id"),
            "date": date,
            "time": time_text,
            "at": at.isoformat() if at else None,
            "minutes_from_now": mins,
            "weekday": at.strftime("%a") if at else None,
            "kind": kind,
            "seq": it.get("seq"),
            "series": it.get("series"),
            "title": it.get("title") or "（未填标题）",
            "slug": it.get("slug"),
            "automation_id": it.get("automation_id"),
            "status": status,
            "status_raw": it.get("status"),
            "status_at": it.get("status_at"),
            "status_note": it.get("status_note"),
            "note_id": it.get("note_id"),
            "evidence": evidence,
            "package": pkg,
            "is_today": date == today,
            "is_past": bool(at and at < moment),
        })

    items.sort(key=lambda x: (x["date"], x["time"]))

    # ---- 历史已发布笔记回填日历 ----
    hist_by_date: dict[str, dict] = {}
    for h in hist:
        b = hist_by_date.setdefault(h["date"], {
            "count": 0, "video": 0, "image": 0,
            "views": 0, "likes": 0, "collects": 0, "comments": 0,
            "views_known": 0, "known": {}, "top": None,
        })
        b["count"] += 1
        if h["kind"] in ("video", "image"):
            b[h["kind"]] += 1
        for k in ("views", "likes", "collects", "comments"):
            v = h.get(k)
            if isinstance(v, (int, float)):
                b[k] += v
                b["known"][k] = b["known"].get(k, 0) + 1
                if k == "views":
                    b["views_known"] += 1
        if h.get("views") is not None and (b["top"] is None
                                           or h["views"] > (b["top"].get("views") or -1)):
            b["top"] = {"title": h["title"], "views": h["views"]}

    # 台账里的已发布条目与历史笔记对号（同一天 + 标题归一化相同），避免同日同篇列两次
    idx = hist_idx
    for it in items:
        if it["status"] != "published":
            continue
        h = idx.get((it["date"], _norm_title(it["title"])))
        if not h:
            continue
        h["linked"] = it["id"]
        it["metrics"] = {k: h.get(k) for k in ("views", "likes", "comments", "collects")}
        it["metrics_at"] = hist_meta.get("data_at")

    counts: dict[str, int] = {}
    for x in items:
        counts[x["status"]] = counts.get(x["status"], 0) + 1
    nxt = next((x for x in items if x["status"] in ("planned", "queued")
                and x["date"] >= today), None)
    return {
        "available": bool(items),
        "updated": doc.get("updated"),
        "source": os.path.relpath(SCHEDULE_FILE, ROOT),
        "items": items,
        "counts": counts,
        "next": nxt,
        "today": today,
        "history": hist,
        "history_by_date": hist_by_date,
        "history_meta": hist_meta,
        "profile_meta": prof_meta,
        "windows": {"image": "07:30–08:30", "video": "19:15–20:15"},
        "rule": "每日 1 图文 + 1 视频；错过窗口不补发（skip_no_backfill）",
    }


# ---------------------------------------------------------------------------
# 今日作业台（2026-11-13 用户反馈后重做主视图）
#
# 用户原话：「我本质上要关注的是我安排的事情你给我干得怎么样，而不是你内部的
# 什么回执……有回执不代表活干好了，有回执但活可能被阻塞了」。
# 旧主视图把「回执条数 / 状态分布 / 班次回执是否写齐」当成结果展示：
# 11-13 00:30 班三条回执全 skipped、对外动作 0 次，看板却显示
# 「3 条回执齐 / 缺卡 0 / 按计划」，而真实的「07:30 未发布」「首评缺口 1 条」
# 「图文40 待裁决」一件都没上首屏。
# 这里把回执降级为「解释为什么没干」的证据，主视图只回答四件事：
#   计划时点 → 执行了没 → 真实产出与对错 → 是否阻塞 / 要不要人工干预。
# 只读本地台账，绝不触发浏览器通道、发布、评论或定时任务变更。
# ---------------------------------------------------------------------------

# skipped 的两类拆分：BLOCK 优先于 IDLE（同一条摘要可能同时出现「预算共享」和
# 「零增量轮」）。都没命中时保守判为阻塞 —— 有回执不等于活干好了。
JOB_BLOCK_MARKERS = (
    "预算共享", "硬闸门", "gate_ok=false", "风控", "未跳通知页", "未开新标签",
    "队列空", "关注预算0", "跳过关注", "无对外动作", "300031", "token",
    "NOT_INTERACTABLE", "suspended", "超时", "报错",
)
JOB_IDLE_MARKERS = (
    "零增量", "无待处理", "没有待回复", "count=0", "缺口0", "缺口 0",
    "已齐", "无需补", "通知流零增量", "无待补",
)
JOB_LABELS = {
    "execution": {"done": "已执行", "ran_no_output": "跑了没干",
                  "not_run": "未执行", "pending": "未到点"},
    "outcome": {"ok": "达标", "partial": "部分", "miss": "未达",
                "blocked": "阻塞", "idle": "无需处理", "pending": "待执行",
                "check": "待核实", "fail": "失败"},
    "intervention": {"manual": "需人工", "auto": "自动顺延",
                     "watch": "观察", "none": "—"},
}


def _classify_skip(summary: str) -> tuple[str, str]:
    """把 skipped 拆成「本来不用干」与「被闸门挡住没干成」。"""
    s = str(summary or "")
    for m in JOB_BLOCK_MARKERS:
        if m in s:
            return "blocked", m
    for m in JOB_IDLE_MARKERS:
        if m in s:
            return "idle", m
    # 没写清原因就当阻塞：宁可多报一次，也别把「没干活」显示成「已完成」
    return "blocked", "跳过回执未记录原因"


def _brief(text: str, limit: int = 62) -> str:
    s = " ".join(str(text or "").split())
    return s[:limit] + ("…" if len(s) > limit else "")


def collect_jobs(today: str, schedule: dict, gaps: dict,
                 outreach: dict, tasks: dict, cfg: dict,
                 reply_gaps: dict | None = None) -> dict:
    """以「真实产出」为准的今日作业清单 + 需人工处理队列。

    reply 的真实结果一律读 reply_gaps 台账（O-18），回执只作「为什么没干」的证据；
    缺口未清零时，即使 reply 回执写了 success/skipped 也判 miss + 需人工。
    """
    moment = now()
    runs = read_jsonl(RUNS)
    today_runs = [r for r in runs if r.get("date") == today]

    # 真实产出①：外联成功留言条数（不是回执条数）。daily_total 是上限、不是 KPI，
    # 所以绝不拿 30 当应达目标去判「未达标」。
    out_rows = read_jsonl(OUTREACH)
    out_success = sum(
        1 for r in out_rows
        if (r.get("date") or str(r.get("at") or "")[:10]) == today
        and str(r.get("result") or "").lower() in ("success", "ok"))
    out_cap = int((((cfg.get("engagement") or {}).get("outreach") or {})
                   .get("daily_total")) or 0)
    last_out_dt = None
    for r in out_rows:
        try:
            d = datetime.fromisoformat(str(r.get("at") or ""))
            if last_out_dt is None or d > last_out_dt:
                last_out_dt = d
        except (ValueError, TypeError):
            continue
    out_idle_h = (int((moment - last_out_dt).total_seconds() // 3600)
                  if last_out_dt else None)

    # 真实产出②：首评缺口是否归零（不是有没有写 backfill 回执）
    gap_n = int(gaps.get("count") or 0)
    gaps_available = bool(gaps.get("available"))
    gaps_stale = bool(gaps.get("stale"))
    manual_backfill = sum(
        1 for r in today_runs
        if r.get("task") == "backfill" and str(r.get("status")) == "success"
        and str(r.get("task_id") or "").startswith("manual-"))
    backfill_success = sum(
        1 for r in today_runs
        if r.get("task") == "backfill" and str(r.get("status")) == "success")

    # 真实产出③：有效留言回复缺口（O-18）。回执齐不等于回复到位，
    # 台账缺失/过期也不许反推「无待回复」。
    rg = reply_gaps or {}
    rg_available = bool(rg.get("available"))
    rg_n = int(rg.get("count") or 0)
    rg_stale = bool(rg.get("stale"))
    rg_sla = rg.get("sla_hours") or 2
    rg_overdue = int(rg.get("overdue_count") or 0)
    rg_oldest = rg.get("oldest_age_hours")

    jobs: list[dict] = []
    attention: list[dict] = []

    def add(slot, title, category, execution, output, outcome, intervention,
            reason="", evidence=None, plan_source=""):
        try:
            hh, mm = str(slot).split(":")[:2]
            minute = int(hh) * 60 + int(mm)
        except (ValueError, AttributeError):
            minute = 9999
        jobs.append({
            "id": f"{category}-{slot}-{len(jobs)}",
            "seq": len(jobs),
            "slot": str(slot), "slot_minute": minute,
            "title": title, "category": category,
            "execution": execution, "output": output,
            "outcome": outcome, "intervention": intervention,
            "reason": reason, "evidence": evidence or [],
            "plan_source": plan_source,
        })

    def attend(level, title, why, evidence, action, since=None):
        attention.append({
            "id": f"attn-{len(attention)}", "level": level, "title": title,
            "why": why, "evidence": evidence, "action": action, "since": since,
        })

    # ---- 1. 发布作业：计划来自排期台账，结果以「是否真的落地」判 ----
    for it in (schedule.get("items") or []):
        if it.get("date") != today or it.get("status") == "cancelled":
            continue
        st = str(it.get("status") or "planned")
        slot = str(it.get("time") or "—")
        title = str(it.get("title") or "（未填标题）")
        knd = "图文" if it.get("kind") == "image" else "视频"
        mins = it.get("minutes_from_now")
        overdue = isinstance(mins, (int, float)) and mins < 0
        note_id = it.get("note_id")
        job_title = f"发布{knd}《{_brief(title, 20)}》"
        ev = [f"schedule.status={st}", str(it.get("evidence") or "排期台账")]
        if st == "published":
            add(slot, job_title, "发布", "done",
                (f"noteId {note_id}" if note_id else "已发布"),
                "ok", "none", evidence=ev, plan_source="排期台账 / 平台定时")
        elif st in ("missed", "failed"):
            out = f"过点 {abs(int(mins))} 分" if overdue else "窗口已过"
            add(slot, job_title, "发布", "not_run", out, "miss", "manual",
                reason=("过点未落地" if st == "missed" else "执行回执失败"),
                evidence=ev, plan_source="排期台账 / 平台定时")
            attend("manual", f"{slot} {job_title}未落地",
                   "过点未发布" if st == "missed" else "发布回执失败",
                   "; ".join(ev),
                   "只读核对平台定时池是否仍存在；若定时消失，需重新做包挂载（须另行授权）",
                   it.get("at"))
        elif st == "check":
            # 缓存缺失 / 过期：只说「结果未回读」，不把「没有证据」写成「没发」
            add(slot, job_title, "发布", "not_run", "平台结果未回读",
                "check", "watch",
                reason="前台主页缓存缺失或过期，待跑只读巡检；不把「没证据」当「没发」",
                evidence=ev, plan_source="排期台账 / 平台定时")
        elif overdue:
            add(slot, job_title, "发布", "not_run",
                f"过点 {abs(int(mins))} 分", "check", "watch",
                reason="窗口内，平台定时可能尚未回读，不擅自判定失败",
                evidence=ev, plan_source="排期台账 / 平台定时")
        else:
            add(slot, job_title, "发布", "pending", "—", "pending", "none",
                evidence=ev, plan_source="排期台账 / 平台定时")

    # ---- 2. 班次作业：已过点拆成三个活儿，未到点合并成一行 ----
    shifts = (tasks.get("shifts") or {}).get("shifts") or []
    mrows = {x.get("id"): x for x in ((tasks.get("matrix") or {}).get("shifts") or [])}
    short = {"outreach": "双池外联留言", "reply": "公开评论回复",
             "backfill": "补作者首评"}
    for s in shifts:
        slot = str(s.get("slot") or "—")
        if not s.get("due_today"):
            eta = s.get("next_in_minutes")
            add(slot, f"{s.get('name')} · 外联 / 回复 / 首评", "班次",
                "pending", "—", "pending", "none",
                evidence=[f"next_run_at={s.get('next_run_at') or '—'}",
                          f"约 {eta} 分后触发" if eta is not None else "等待触发"],
                plan_source="ACTIVE 班次（WorkBuddy DB）")
            continue
        mrow = mrows.get(s.get("id")) or {}
        cells = mrow.get("cells") or {}
        for t in ("outreach", "reply", "backfill"):
            c = cells.get(t) or {}
            cnt = int(c.get("count") or 0)
            status = str(c.get("status") or "none")
            summ = str(c.get("summary") or "")
            ev = [f"{t} 回执 status={status}",
                  f"回执时间 {c.get('time') or '—'}"]
            if summ:
                ev.append(_brief(summ, 52))
            ex = ("not_run" if cnt == 0 else
                  ("done" if status == "success" else "ran_no_output"))
            reason, iv = "", "none"

            if t == "outreach":
                ev.append(f"outreach.jsonl 今日成功留言 {out_success} 条")
                if out_idle_h is not None:
                    ev.append(f"距最后一条成功留言 {out_idle_h} 小时")
                if out_cap:
                    ev.append(f"日上限 {out_cap}（非 KPI，不当达标线）")
                if out_success > 0:
                    add(slot, short[t], "外联", ex, f"{out_success} 条",
                        ("ok" if status == "success" else "partial"), "none",
                        evidence=ev, plan_source="ACTIVE 班次（WorkBuddy DB）")
                elif cnt == 0:
                    add(slot, short[t], "外联", "not_run", "0 条", "miss",
                        "manual", reason="班次已过点但无任何回执",
                        evidence=ev, plan_source="ACTIVE 班次（WorkBuddy DB）")
                else:
                    kind, marker = (_classify_skip(summ) if status == "skipped"
                                    else ("blocked", "无成功留言"))
                    if kind == "idle":
                        add(slot, short[t], "外联", ex, "0 条（无候选）",
                            "idle", "none", reason="本来无候选可留言",
                            evidence=ev, plan_source="ACTIVE 班次（WorkBuddy DB）")
                    else:
                        reason = f"闸门未放行（{marker}）"
                        add(slot, short[t], "外联", ex, "0 条",
                            "blocked", "watch", reason=reason,
                            evidence=ev, plan_source="ACTIVE 班次（WorkBuddy DB）")
                continue

            if t == "reply":
                ev.append(f"reply_gaps.count={rg_n}" if rg_available
                          else "reply_gaps 未采集（未跑通知流巡检）")
                if rg_stale:
                    ev.append(f"回复巡检已超 {rg_sla}h 未刷新")
                plan_rg = "reply_gaps.json（通知流只读巡检）"
                # O-18：真实缺口优先于回执。缺口没清零，回执写 success/skipped 都不算完成。
                if rg_available and rg_n > 0:
                    add(slot, short[t], "回复", ex,
                        f"未回复 {rg_n} 条（最长滞留 {rg_oldest}h）",
                        "miss", "manual",
                        reason=(f"有 {rg_n} 条有效留言未回复，超 {rg_sla}h 时效 SLA "
                                f"{rg_overdue} 条；回复优先于外联，回执不替代真实结果"),
                        evidence=ev, plan_source=plan_rg)
                elif not rg_available or rg_stale:
                    add(slot, short[t], "回复", ex, "回复巡检未采集/已过期",
                        "check", "watch",
                        reason="没有新鲜的回复缺口台账，不臆造「无待回复」结论",
                        evidence=ev, plan_source=plan_rg)
                elif status == "success":
                    add(slot, short[t], "回复", "done", "已回复（缺口 0）", "ok", "none",
                        evidence=ev, plan_source=plan_rg)
                elif cnt == 0:
                    add(slot, short[t], "回复", "not_run", "0 条", "miss",
                        "manual", reason="班次已过点但无任何回执",
                        evidence=ev, plan_source=plan_rg)
                else:
                    kind, marker = _classify_skip(summ)
                    if kind == "idle":
                        add(slot, short[t], "回复", ex, "0 条（台账无待回复）",
                            "idle", "none", reason="reply_gaps 缺口 0，本来不用干",
                            evidence=ev, plan_source=plan_rg)
                    else:
                        add(slot, short[t], "回复", ex, "0 条",
                            "blocked", "auto", reason=f"被挡住（{marker}）",
                            evidence=ev, plan_source=plan_rg)
                continue

            # 首评：判据是缺口有没有归零，不是有没有写 backfill 回执
            ev.append(f"first_comment_gaps.count={gap_n}")
            if gaps_stale:
                ev.append("巡检结果已超过 6 小时，建议重跑")
            if manual_backfill:
                ev.append(f"主会话手工补评 {manual_backfill} 条")
            if not gaps_available:
                add(slot, short[t], "首评", ex, "缺口数据未采集", "check",
                    "watch", reason="未跑过首评缺口巡检，不臆造结论",
                    evidence=ev, plan_source="首评缺口巡检")
            elif gap_n == 0:
                add(slot, short[t], "首评", ex,
                    ("缺口 0 条（已补齐）" if backfill_success else "缺口 0 条（无需补）"),
                    ("ok" if backfill_success else "idle"), "none",
                    evidence=ev, plan_source="首评缺口巡检")
            else:
                add(slot, short[t], "首评", ex, f"缺口仍 {gap_n} 条",
                    "miss", "manual",
                    reason=("自动补首评被跳过，缺口仍在" if cnt else
                            "班次已过点但无补首评回执"),
                    evidence=ev, plan_source="首评缺口巡检")
        # 「曾被调度器跳过、后已补跑」作为证据，不再当结果展示
        if mrow.get("was_skipped"):
            for j in jobs[-3:]:
                j["evidence"].append("该班曾被调度器按 skip_no_backfill 跳过，后已补跑")

    # ---- 3. 需你处理：只收真要人管的信号 ----
    # O-18：回复是最高优先级；且「检查机制停摆」本身必须报警，不许再静默。
    if rg_available and rg_n > 0:
        g0 = (rg.get("gaps") or [{}])[0]
        sla_desc = (
            f"最长滞留 {rg_oldest} 小时，已超 {rg_sla}h 时效 SLA（{rg_overdue} 条超时）"
            if rg_overdue > 0
            else f"最长滞留 {rg_oldest} 小时（尚在 {rg_sla}h SLA 内，0 条超时）"
        )
        attend("manual", f"有效留言 {rg_n} 条未回复",
               f"{sla_desc}；回复优先于外联，不得再被预算连坐 skipped",
               (f"reply_gaps.json checked_at={rg.get('checked_at') or '—'}；"
                f"{g0.get('author') or '?'}：{_brief(g0.get('text') or '', 64)}"),
               ("先回详情页核实 targetComment.userInfo.userid 与线程是否已答，"
                "按规则回复或挂 inbox 待核对；引流陈述排除"),
               g0.get("at"))
    elif not rg_available or rg_stale:
        attend("manual", "回复巡检停摆", "没有新鲜的回复缺口台账，检查机制可能没在执行",
               (f"reply_gaps.json available={rg_available}, stale={rg_stale}, "
                f"checked_at={rg.get('checked_at') or '—'}"),
               "跑 python3 dashboard/scan_reply_gaps.py 刷新台账；4 班第 0 步须前置扫描",
               rg.get("checked_at"))
    if gaps_available and gap_n > 0 and backfill_success == 0:
        g0 = (gaps.get("gaps") or [{}])[0]
        attend("manual", f"首评缺口 {gap_n} 条", "自动补首评被跳过，缺口仍在",
               f"first_comment_gaps.json count={gap_n}，checked_at={gaps.get('checked_at') or '—'}",
               f"手动补一条作者首评：《{_brief(g0.get('title') or '', 20)}》",
               g0.get("published_at"))
    decisions_path = os.path.join(ROOT, "运营秘籍", "知识库", "manual_decisions.json")
    try:
        with open(decisions_path, encoding="utf-8") as fh:
            pending = (json.load(fh).get("pending") or [])
    except (OSError, ValueError):
        pending = []
    for p in pending:
        attend("decision", _brief(p.get("id") or "待裁决事项", 34),
               "等你拍板，系统不会自行决定",
               _brief(p.get("question") or "", 90),
               "在对话里回 A / B 或给出你的裁决，我按裁决执行并留痕",
               p.get("at"))
    # 数据源新鲜度护栏：平台定时结果只能靠前台主页只读巡检回读，
    # 缓存一旦陈旧，新发布的笔记会卡在 check；这属于「检查机制过期」，
    # 必须自己报出来，但不能伪造成业务失败（保持 check、watch，不进 manual）。
    prof_meta = schedule.get("profile_meta") or {}
    if not prof_meta.get("fresh"):
        pending_checks = [
            it for it in (schedule.get("items") or [])
            if it.get("status") == "check"
        ]
        stale_h = prof_meta.get("stale_hours")
        stale_text = f"{float(stale_h):.1f} 小时" if isinstance(stale_h, (int, float)) else "已过期"
        checked_at = prof_meta.get("checked_at") or "—"
        if pending_checks:
            when = "、".join(
                f"{it.get('date')} {it.get('time')}" for it in pending_checks[:3])
            title = f"前台缓存陈旧 {stale_text}，{len(pending_checks)} 条发布结果待核实"
            why = (f"{when} 的平台定时结果未回读；缓存最后回读 {checked_at}。"
                   "这是检查机制过期，不是「没发布」，不按业务失败处理")
            evidence = (f"profile_notes.json checked_at={checked_at}, "
                        f"fresh=False, stale_hours={stale_h}")
            action = ("跑 python3 dashboard/collect_profile_notes.py 刷新只读缓存后"
                      "再看发布结果；不要据此重挂平台定时")
        else:
            title = f"前台缓存陈旧 {stale_text}"
            why = (f"缓存最后回读 {checked_at}；当前没有过点待回读条目，"
                   "但下一次平台定时发布将无法自动核实")
            evidence = (f"profile_notes.json checked_at={checked_at}, "
                        f"fresh=False, stale_hours={stale_h}")
            action = "跑 python3 dashboard/collect_profile_notes.py 刷新只读缓存"
        attend("watch", title, why, evidence, action, checked_at)

    stale = tasks.get("stale") or {}
    if stale.get("level") == "bad" and stale.get("state") in ("overdue", "no_shift"):
        attend("manual", "调度停摆", "已过触发点仍无回执",
               str(stale.get("note") or ""),
               "查执行器进程与调度宿主；恢复后后续轮次会自行补上，错过的发布窗口按规则不补发")

    # 同一时点内保持 add 的语义顺序（发布 → 外联 → 回复 → 首评），
    # 不要按 category 的中文字符串排，否则会变成「回复、外联、首评」
    jobs.sort(key=lambda x: (x["slot_minute"], x.get("seq", 0)))
    outcome_counts: dict[str, int] = {}
    for j in jobs:
        outcome_counts[j["outcome"]] = outcome_counts.get(j["outcome"], 0) + 1
    attention.sort(key=lambda a: 0 if a["level"] == "manual" else 1)
    return {
        "available": True,
        "today": today,
        "now": moment.strftime("%H:%M"),
        "attention": attention,
        "jobs": jobs,
        "labels": JOB_LABELS,
        "summary": {
            "total": len(jobs),
            "attention": len(attention),
            "needs_manual": sum(1 for a in attention
                                if a["level"] in ("manual", "decision")),
            "by_outcome": outcome_counts,
            "outreach_success": out_success,
            "outreach_idle_hours": out_idle_h,
            "first_comment_gaps": gap_n,
            "unreplied_comments": rg_n,
            "reply_sla_overdue": rg_overdue,
            "reply_gap_stale": rg_stale,
            "profile_cache_fresh": bool((schedule.get("profile_meta") or {}).get("fresh")),
        },
        "source_note": ("计划来自排期台账 / ACTIVE 班次；结果来自真实产出"
                        "（平台发布、外联成功留言数、有效留言回复缺口、首评缺口、人工裁决），"
                        "回执只作「为什么没干」的证据，不作为结果。"),
    }


def build() -> dict:
    moment = now()
    today = moment.strftime("%Y-%m-%d")

    cfg = load_config()
    targets = (cfg.get("analytics") or {}).get("targets") or {}
    outreach_cfg = (cfg.get("engagement") or {}).get("outreach") or {}
    content_cfg = cfg.get("content") or {}

    summary, notes = collect_metrics()
    trend = collect_trend()
    outreach = collect_outreach()
    tasks = collect_tasks(today)
    inbox = collect_inbox()
    # 作业台复用同一份排期/巡检结果，避免重复读盘导致口径不一致
    sched = collect_schedule()
    gaps = collect_first_comment_gaps()
    reply_gaps = collect_reply_gaps()

    top_notes = sorted(notes, key=lambda n: -(n["views"] or 0))[:15]

    # KPI 口径：优先采用最新每日分析报告的 overall（与既有报告一致、可溯源），
    # 没有报告时才退回 metrics.json 自算值。
    report_overall, report_name = latest_report_overall()
    if report_overall:
        kpi = {
            "notes": report_overall.get("notes", summary["notes"]),
            "impressions": report_overall.get("impressions"),
            "views": report_overall.get("views"),
            "views_median": report_overall.get("views_median"),
            "views_max": summary["views_max"],
            "likes": report_overall.get("likes"),
            "comments": report_overall.get("comments"),
            "collects": report_overall.get("collects"),
            "shares": report_overall.get("shares"),
            "follows": report_overall.get("follows"),
            "cover_ctr": report_overall.get("cover_ctr"),
            "avg_watch_s": report_overall.get("avg_watch_s"),
            "collect_rate": report_overall.get("collect_rate"),
            "share_rate": report_overall.get("share_rate"),
            "like_rate": report_overall.get("like_rate"),
            "comment_rate": report_overall.get("comment_rate"),
            "comments_per_note": report_overall.get("comments_per_note"),
            "follows_per_100_views": report_overall.get("follows_per_100_views"),
        }
        kpi_source = report_name
    else:
        kpi = summary
        kpi_source = "data/metrics.json（无每日报告，按笔记自算）"

    acct = collect_account()

    # KPI 数据年龄：analysis-*.json 由 00:10 分析任务一天产出一次，
    # 不标出来的话，用户会把几小时前的笔记样本数据当成实时值
    summary_age = None
    if report_name:
        try:
            mt = datetime.fromtimestamp(
                os.path.getmtime(os.path.join(REPORTS_DIR, report_name)), TZ)
            summary_age = int((moment - mt).total_seconds() // 60)
        except OSError:
            summary_age = None

    sources = [
        source_status(METRICS, len(notes), ok=bool(notes)),
        source_status(SCHEDULE_FILE, None,
                      ok=os.path.exists(SCHEDULE_FILE),
                      note="发布时间线台账（排期 SOP / 排期锁导入）"),
        source_status(os.path.join(ROOT, acct["source"]) if acct.get("available")
                      else ACCOUNT_GLOB, None,
                      ok=acct.get("available", False),
                      note="账号粉丝/赞藏/涨粉来源" + ("" if acct.get("available")
                                                 else "（未采集）")),
        source_status(OUTREACH, outreach["total"]),
        source_status(RUNS, tasks["total_receipts"],
                      note="无回执时任务面板为空，属正常"),
        source_status(CONFIG, None),
        source_status(REPORTS_DIR, len(trend)),
    ]

    return {
        "generated_at": moment.isoformat(),
        "today": today,
        "account": (cfg.get("account") or {}).get("name") or "小红书运营账号",
        "account_overview": acct,
        "schedule": sched,
        "first_comment_gaps": gaps,
        "reply_gaps": reply_gaps,
        "jobs": collect_jobs(today, sched, gaps, outreach, tasks, cfg, reply_gaps),
        "summary": kpi,
        "summary_source": kpi_source,
        "summary_age_minutes": summary_age,
        "summary_computed": summary,
        "targets": targets,
        "outreach_quota": {
            "daily_total": outreach_cfg.get("daily_total"),
            "pools": outreach_cfg.get("pools") or {},
            "question_max": ((outreach_cfg.get("tone") or {})
                             .get("question_max") or {}),
            "active_window": ((outreach_cfg.get("scheduling") or {})
                              .get("active_window")),
        },
        "content_policy": {
            "daily_max_notes": content_cfg.get("daily_max_notes"),
            "daily_mix_ceiling": content_cfg.get("daily_mix_ceiling") or {},
            "pillars": content_cfg.get("pillars") or [],
        },
        "trend": trend,
        "hourly": collect_hourly(),
        "dimensions": collect_dimensions(),
        "dim_summary": collect_dimension_summary(),
        "actions": collect_actions(),
        "groups": {
            "format": collect_group(notes, "format"),
            "topic": collect_group(notes, "topic"),
            "title_formula": collect_group(notes, "title_formula"),
        },
        "publish_hour": collect_publish_hour(notes),
        "top_notes": top_notes,
        "notes": notes,
        "outreach": outreach,
        "tasks": tasks,
        "inbox": inbox,
        "sources": sources,
    }


if __name__ == "__main__":
    print(json.dumps(build(), ensure_ascii=False, indent=2))
