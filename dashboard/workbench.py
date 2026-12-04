#!/usr/bin/env python3
"""小红书运营工作台 v2 数据聚合引擎（纯只读）。

解决旧看板的核心数据断层：
1. 融合现行 11-12 月排期（exec_schedule_2026-11.json + platform_schedules.jsonl + schedule.json）
   并自动检测单日双图文/超额冲突与 publish/<slug> 发布包视觉门禁（同时兼容连字符与下划线预览图命名）。
2. 直接以最新 note_views.jsonl（129 篇）为主干构建全量内容库，不再被停更的 analysis-2026-11-11.json 卡死。
3. 融合 account_live.json / account_live.jsonl 14 天走势，自动计算 12-08 500 粉冲刺斜率与访客回撤预警。
4. 融合 outreach.jsonl / outreach_queue.json / 关注回扫 / reply_gaps / reply_log / first_comment_gaps，
   并对系统成就卡等已知豁免项做降噪标记，只把真正需要人工干预的事项推到顶部。
5. 读取最新周复盘 Markdown 供工作台内直读。

铁律：只读磁盘，绝不写入任何生产数据文件，绝不在 HTTP 请求中触发浏览器。
"""
from __future__ import annotations

import glob
import json
import os
import re
import statistics
from collections import Counter, defaultdict
from datetime import date, datetime, timedelta, timezone
from urllib.parse import quote

import yaml
import _paths

ROOT = _paths.get_workspace_root()
DASH_DATA = _paths.get_dashboard_data_dir(ROOT)
TZ = timezone(timedelta(hours=8))

CONFIG_PATH = os.path.join(ROOT, "xiaohongshu-ops.yaml")
SKILL_PATH = _paths.get_skill_md_path(ROOT)
EXEC_SCHED_PATH = (
    os.path.join(ROOT, "data", "exec_schedule.json")
    if os.path.isfile(os.path.join(ROOT, "data", "exec_schedule.json"))
    else os.path.join(ROOT, "运营秘籍", "知识库", "exec_schedule_2026-11.json")
)
PLATFORM_SCHED_PATH = os.path.join(DASH_DATA, "platform_schedules.jsonl")
LEGACY_SCHED_PATH = os.path.join(DASH_DATA, "schedule.json")
ACCOUNT_LIVE_JSON = os.path.join(DASH_DATA, "account_live.json")
ACCOUNT_LIVE_JSONL = os.path.join(DASH_DATA, "account_live.jsonl")
NOTE_VIEWS_JSONL = os.path.join(DASH_DATA, "note_views.jsonl")
METRICS_JSON = os.path.join(ROOT, "data", "metrics.json")
OUTREACH_JSONL = os.path.join(ROOT, "data", "outreach.jsonl")
OUTREACH_QUEUE_JSON = os.path.join(ROOT, "data", "outreach_queue.json")
REPLY_GAPS_JSON = os.path.join(DASH_DATA, "reply_gaps.json")
REPLY_LOG_JSONL = os.path.join(DASH_DATA, "reply_log.jsonl")
FIRST_COMMENT_GAPS_JSON = os.path.join(DASH_DATA, "first_comment_gaps.json")
PROFILE_NOTES_JSON = os.path.join(DASH_DATA, "profile_notes.json")
RUNS_JSONL = os.path.join(DASH_DATA, "runs.jsonl")
INBOX_JSONL = os.path.join(DASH_DATA, "inbox.jsonl")
KB_DIR = (
    os.path.join(ROOT, "data", "reports")
    if not os.path.isdir(os.path.join(ROOT, "运营秘籍", "知识库"))
    else os.path.join(ROOT, "运营秘籍", "知识库")
)

# 已知系统成就卡豁免关键词（11-19 口径：平台自动生成的成就卡不补作者首评）
ACHIEVEMENT_CARD_HINTS = ("阅读量破", "笔记阅读量", "粉丝破", "成就", "里程碑")


def _now() -> datetime:
    return datetime.now(TZ)


def _read_json(path: str, default=None):
    try:
        with open(path, encoding="utf-8") as fh:
            return json.load(fh)
    except Exception:
        return default


def _read_jsonl(path: str) -> list[dict]:
    if not os.path.exists(path):
        return []
    out = []
    try:
        with open(path, encoding="utf-8") as fh:
            for line in fh:
                s = line.strip()
                if not s:
                    continue
                try:
                    obj = json.loads(s)
                    if isinstance(obj, dict):
                        out.append(obj)
                except json.JSONDecodeError:
                    continue
    except OSError:
        return []
    return out


def _read_yaml(path: str) -> dict:
    try:
        with open(path, encoding="utf-8") as fh:
            return yaml.safe_load(fh) or {}
    except Exception:
        return {}


def _read_text(path: str) -> str:
    try:
        with open(path, encoding="utf-8") as fh:
            return fh.read()
    except OSError:
        return ""


def _parse_iso(ts: str | None) -> datetime | None:
    if not ts:
        return None
    try:
        dt = datetime.fromisoformat(str(ts).replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=TZ)
        return dt.astimezone(TZ)
    except Exception:
        return None


def _norm_title(title: str | None) -> str:
    if not title:
        return ""
    t = re.sub(r"[\U0001F300-\U0001FAFF\u2600-\u27BF#\s]", "", str(title))
    t = re.sub(r"[，。！？、：；,.!?:;（）()「」“”\"'~～…·《》【】]", "", t)
    return t.lower()


def _skill_version() -> str:
    txt = _read_text(SKILL_PATH)
    m = re.search(r'version:\s*"?([0-9.]+)"?', txt)
    return m.group(1) if m else "unknown"


def _age_hours(ts: str | None, moment: datetime) -> float | None:
    dt = _parse_iso(ts)
    if not dt:
        return None
    return round((moment - dt).total_seconds() / 3600.0, 2)


def _mtime_iso(path: str) -> str | None:
    try:
        return datetime.fromtimestamp(os.path.getmtime(path), TZ).isoformat(timespec="seconds")
    except OSError:
        return None


def _media_url(abs_path: str) -> str | None:
    pub_root = os.path.realpath(os.path.join(ROOT, "publish"))
    real = os.path.realpath(abs_path)
    if not real.startswith(pub_root + os.sep) or not os.path.isfile(real):
        return None
    rel = os.path.relpath(real, pub_root).replace(os.sep, "/")
    return "/api/media/" + "/".join(quote(seg) for seg in rel.split("/"))


def _parse_hm_min(hm: str, default_min: int) -> int:
    try:
        h, m = str(hm).strip().split(":")
        return int(h) * 60 + int(m)
    except Exception:
        return default_min


def _fmt_min_hm(total_min: int) -> str:
    return f"{total_min // 60:02d}:{total_min % 60:02d}"


def _compute_window_status(moment: datetime, cfg: dict) -> dict:
    minute_of_day = moment.hour * 60 + moment.minute
    sched_cfg = ((cfg.get("engagement") or {}).get("outreach") or {}).get("scheduling") or {}
    quiet_raw = str(sched_cfg.get("quiet_window") or "02:00-06:30")
    q_parts = quiet_raw.split("-") if "-" in quiet_raw else ["02:00", "06:30"]
    q_start = _parse_hm_min(q_parts[0], 120)
    q_end = _parse_hm_min(q_parts[1], 390)
    q_start_hm = _fmt_min_hm(q_start)
    q_end_hm = _fmt_min_hm(q_end)

    # 动态读取配置窗口（默认 O-15 / O-19：00:00-02:00 深夜尾峰、02:00-06:30 静默、06:30-18:00 白天常规、18:00-24:00 晚间主高峰）
    if minute_of_day < q_start:
        state = "peak"
        label = "深夜尾峰（高峰段）"
        next_label = "静默窗口"
        next_at = q_start_hm
        mins_left = q_start - minute_of_day
        can_outreach = True
    elif minute_of_day < q_end:
        state = "quiet"
        label = f"静默窗口（{q_start_hm}–{q_end_hm} 禁外联与关注）"
        next_label = "白天常规窗口"
        next_at = q_end_hm
        mins_left = q_end - minute_of_day
        can_outreach = False
    elif minute_of_day < 18 * 60:
        state = "regular"
        label = "白天常规窗口"
        next_label = "晚间主高峰"
        next_at = "18:00"
        mins_left = 18 * 60 - minute_of_day
        can_outreach = True
    else:
        state = "peak"
        label = "晚间主高峰（优先放量）"
        next_label = "深夜尾峰延续"
        next_at = "24:00"
        mins_left = 24 * 60 - minute_of_day
        can_outreach = True

    return {
        "state": state,
        "label": label,
        "can_outreach": can_outreach,
        "quiet_window": f"{q_start_hm}-{q_end_hm}",
        "now_hm": moment.strftime("%H:%M"),
        "minute_of_day": minute_of_day,
        "next_label": next_label,
        "next_at": next_at,
        "mins_left": mins_left,
        "peak_share_target": sched_cfg.get("peak_share", 0.6),
        "ticks": ["00:00", q_start_hm, q_end_hm, "18:00", "24:00"],
        "segments": [
            {"start": 0, "end": q_start, "state": "peak", "label": f"00:00–{q_start_hm} 深夜尾峰"},
            {"start": q_start, "end": q_end, "state": "quiet", "label": f"{q_start_hm}–{q_end_hm} 静默禁发"},
            {"start": q_end, "end": 1080, "state": "regular", "label": f"{q_end_hm}–18:00 白天常规"},
            {"start": 1080, "end": 1440, "state": "peak", "label": "18:00–24:00 晚间主高峰"},
        ],
    }


def _check_package_brief(pkg_rel: str | None, kind: str, banned_regexes: list[re.Pattern]) -> dict:
    if not pkg_rel:
        return {"exists": False, "ready": False, "reason": "未绑定发布包"}
    pkg_dir = os.path.join(ROOT, pkg_rel)
    if not os.path.isdir(pkg_dir):
        return {"exists": False, "ready": False, "reason": "包目录不存在"}

    title_raw = _read_text(os.path.join(pkg_dir, "title.txt")).strip()
    title = title_raw.splitlines()[0].strip() if title_raw else ""
    body = _read_text(os.path.join(pkg_dir, "body.txt")).strip()
    tags = re.findall(r"#[^\s#]+", body)

    # 兼容下划线与连字符两种命名
    preview_270 = None
    for cand in ("preview_270.png", "preview-270.png", "main_270.png"):
        p = os.path.join(pkg_dir, cand)
        if os.path.isfile(p):
            preview_270 = _media_url(p)
            break
    contact_sheet = None
    for cand in ("contact_sheet.png", "contact-sheet.png"):
        p = os.path.join(pkg_dir, cand)
        if os.path.isfile(p):
            contact_sheet = _media_url(p)
            break
    cover_main = None
    for cand in ("main.png", "cover.png"):
        p = os.path.join(pkg_dir, cand)
        if os.path.isfile(p):
            cover_main = _media_url(p)
            break

    imgs_dir = os.path.join(pkg_dir, "images")
    cards = sorted(glob.glob(os.path.join(imgs_dir, "*.png"))) if os.path.isdir(imgs_dir) else []
    if not cover_main and cards:
        cover_main = _media_url(cards[0])

    mp4s = sorted(glob.glob(os.path.join(pkg_dir, "*.mp4")))
    vr = _read_json(os.path.join(pkg_dir, "visual-review.json")) or {}
    vr_decision = vr.get("decision")
    vr_checks = vr.get("checks") or {}
    vr_pass_cnt = sum(1 for v in vr_checks.values() if v is True)
    vr_total_cnt = len(vr_checks)

    # 扫描站外平台名违禁词（title + body）
    off_hits = []
    scan_text = f"{title}\n{body}"
    for pat in banned_regexes:
        for m in pat.finditer(scan_text):
            w = m.group(0)
            if w not in off_hits:
                off_hits.append(w)

    issues = []
    if not title:
        issues.append("缺 title.txt")
    elif len(title) > 20:
        issues.append(f"标题超长({len(title)}字)")
    if len(body) < 100:
        issues.append(f"正文偏短({len(body)}字)")
    if not (3 <= len(tags) <= 8):
        issues.append(f"标签数异常({len(tags)}个)")
    if off_hits:
        issues.append("命中站外渠道词:" + ",".join(off_hits[:3]))

    if kind == "image":
        if not (6 <= len(cards) <= 10):
            issues.append(f"卡片数{len(cards)}张(需6–10)")
        if not preview_270:
            issues.append("缺270px预览")
        if not contact_sheet:
            issues.append("缺联系表")
        if vr_decision != "pass":
            issues.append(f"视觉复核={vr_decision or '缺失'}")
    else:
        if not mp4s:
            issues.append("缺成片mp4")

    return {
        "exists": True,
        "ready": len(issues) == 0,
        "issues": issues,
        "title": title,
        "title_len": len(title),
        "body_len": len(body),
        "tags_count": len(tags),
        "cards_count": len(cards),
        "mp4_files": [os.path.basename(m) for m in mp4s],
        "visual_decision": vr_decision,
        "visual_passed": vr_pass_cnt,
        "visual_total": vr_total_cnt,
        "preview_270_url": preview_270,
        "contact_sheet_url": contact_sheet,
        "cover_url": cover_main,
        "off_platform_hits": off_hits,
    }


def inspect_package(slug: str) -> dict:
    """单发布包完整详情（供工作台右侧抽屉查看图文、正文、视觉审核与出处）。"""
    if not slug:
        return {"ok": False, "error": "缺少 slug 参数"}
    clean = slug.strip().lstrip("/")
    if not clean.startswith("publish/"):
        clean = "publish/" + clean
    pub_root = os.path.realpath(os.path.join(ROOT, "publish"))
    pkg_dir = os.path.realpath(os.path.join(ROOT, clean))
    if not (pkg_dir == pub_root or pkg_dir.startswith(pub_root + os.sep)) or not os.path.isdir(pkg_dir):
        return {"ok": False, "error": f"找不到发布包: {clean}"}

    cfg = _read_yaml(CONFIG_PATH)
    off_pats = [re.compile(p) for p in ((cfg.get("compliance") or {}).get("off_platform_names") or [])]

    mp4s = sorted(glob.glob(os.path.join(pkg_dir, "*.mp4")))
    kind = "video" if mp4s and not os.path.isdir(os.path.join(pkg_dir, "images")) else "image"
    brief = _check_package_brief(clean, kind, off_pats)

    imgs_dir = os.path.join(pkg_dir, "images")
    card_urls = []
    if os.path.isdir(imgs_dir):
        for p in sorted(glob.glob(os.path.join(imgs_dir, "*.png")) + glob.glob(os.path.join(imgs_dir, "*.jpg")) + glob.glob(os.path.join(imgs_dir, "*.webp"))):
            u = _media_url(p)
            if u:
                card_urls.append({"name": os.path.basename(p), "url": u})
    else:
        for p in sorted(glob.glob(os.path.join(pkg_dir, "*.png")) + glob.glob(os.path.join(pkg_dir, "*.jpg")) + glob.glob(os.path.join(pkg_dir, "*.webp"))):
            bn = os.path.basename(p).lower()
            if any(k in bn for k in ("270", "contact", "sheet", "thumb", "preview")):
                continue
            u = _media_url(p)
            if u:
                card_urls.append({"name": os.path.basename(p), "url": u})

    video_urls = []
    for vp in mp4s:
        vu = _media_url(vp)
        if vu:
            sz_mb = round(os.path.getsize(vp) / (1024 * 1024), 2)
            video_urls.append({"name": os.path.basename(vp), "url": vu, "size_mb": sz_mb})

    body = _read_text(os.path.join(pkg_dir, "body.txt"))
    video_script = _read_text(os.path.join(pkg_dir, "video_body.txt"))
    sources = _read_text(os.path.join(pkg_dir, "sources.md")) or _read_text(os.path.join(pkg_dir, "来源.md"))
    voice_ledger = _read_text(os.path.join(pkg_dir, "配音台账.md"))
    vr = _read_json(os.path.join(pkg_dir, "visual-review.json"))
    cards_json = _read_json(os.path.join(pkg_dir, "cards.json"))

    linked_topic = None
    try:
        import content_studio
        cs = content_studio.build_content_studio(cfg)
        for t in cs.get("topics") or []:
            if (t.get("package") or "").strip("/") == clean.strip("/"):
                linked_topic = {
                    "id": t.get("id"),
                    "stage": t.get("stage"),
                    "scheduled_date": t.get("scheduled_date") or "",
                    "scheduled_time": t.get("scheduled_time") or "",
                    "publish_status": t.get("publish_status") or "",
                    "publish_label": t.get("publish_label") or "",
                    "note_id": t.get("note_id") or "",
                }
                break
    except Exception:
        linked_topic = None

    return {
        "ok": True,
        "slug": clean,
        "kind": kind,
        "brief": brief,
        "title": brief.get("title") or "",
        "body": body,
        "video_script": video_script,
        "tags": re.findall(r"#[^\s#]+", body),
        "sources": sources,
        "voice_ledger": voice_ledger,
        "visual_review": vr,
        "cards_meta_count": len(cards_json.get("cards", [])) if isinstance(cards_json, dict) else (len(cards_json) if isinstance(cards_json, list) else 0),
        "cards": card_urls,
        "videos": video_urls,
        "linked_topic": linked_topic,
    }


def _build_account(moment: datetime, cfg: dict) -> tuple[dict, dict]:
    live = _read_json(ACCOUNT_LIVE_JSON) or {}
    hist = _read_jsonl(ACCOUNT_LIVE_JSONL)

    # 每日取最后一点形成近 14 天走势
    by_day: dict[str, dict] = {}
    for row in hist:
        if row.get("fans") is None:
            continue
        d = str(row.get("at") or "")[:10]
        if d:
            by_day[d] = row

    series = []
    prev_fans = None
    prev_faved = None
    for d in sorted(by_day.keys())[-21:]:
        r = by_day[d]
        fans = r.get("fans")
        faved = r.get("faved")
        visits = r.get("visits")
        df = (fans - prev_fans) if (prev_fans is not None and fans is not None) else None
        dfav = (faved - prev_faved) if (prev_faved is not None and faved is not None) else None
        series.append({
            "date": d,
            "label": d[5:],
            "at": r.get("at"),
            "fans": fans,
            "df": df,
            "faved": faved,
            "dfav": dfav,
            "visits_7d": visits,
        })
        prev_fans = fans
        prev_faved = faved

    # 计算最新粉丝与访客回撤
    latest_point = series[-1] if series else {}
    followers_total = live.get("followers_total")
    if latest_point.get("fans") is not None and (
        followers_total is None or latest_point.get("at", "") >= str(live.get("at") or "")
    ):
        followers_total = latest_point.get("fans")

    faved_total = live.get("faved_total")
    if latest_point.get("faved") is not None and (
        faved_total is None or latest_point.get("at", "") >= str(live.get("at") or "")
    ):
        faved_total = latest_point.get("faved")

    recent_14 = series[-14:]
    visits_vals = [x["visits_7d"] for x in recent_14 if isinstance(x.get("visits_7d"), (int, float))]
    visits_peak = max(visits_vals) if visits_vals else None
    visits_peak_day = next((x["date"] for x in recent_14 if x.get("visits_7d") == visits_peak), None) if visits_peak else None
    current_visits = live.get("period_profile_visits") or latest_point.get("visits_7d")
    visits_drawdown_pct = (
        round((current_visits - visits_peak) / visits_peak * 100, 1)
        if (visits_peak and current_visits is not None and visits_peak > 0)
        else None
    )

    # 7 日漏斗指标
    targets = (cfg.get("analytics") or {}).get("targets") or {}
    p_views = live.get("period_views")
    p_exp = live.get("period_exposure")
    p_col = live.get("period_collects")
    p_shr = live.get("period_shares")
    p_cmt = live.get("period_comments")
    p_likes = live.get("period_likes")
    p_pv = live.get("period_profile_visits")
    p_net_f = live.get("period_net_follows")
    p_follows = live.get("period_follows")
    p_lost = live.get("period_follows_lost")

    daily_views_7d = round(p_views / 7, 1) if isinstance(p_views, (int, float)) else None
    daily_pv_7d = round(p_pv / 7, 1) if isinstance(p_pv, (int, float)) else None
    daily_nf_7d = round(p_net_f / 7, 2) if isinstance(p_net_f, (int, float)) else None
    col_rate = round(p_col / p_views, 4) if (p_col is not None and p_views) else None
    shr_rate = round(p_shr / p_views, 4) if (p_shr is not None and p_views) else None
    pv_rate = round(p_pv / p_views * 100, 2) if (p_pv is not None and p_views) else None
    f_per_100v = round(p_net_f / p_views * 100, 2) if (p_net_f is not None and p_views) else None

    # 12-08 阶段 500 粉冲刺预测
    goal_date = date(2026, 12, 8)
    goal_fans = 500
    today_d = moment.date()
    days_left = max(0, (goal_date - today_d).days + 1)  # 含今日到 12-08
    gap_fans = max(0, goal_fans - (followers_total or 0))
    need_per_day = round(gap_fans / days_left, 1) if days_left > 0 else gap_fans

    # 近 7 个完整自然日日增均值（排除今天晨间不完整点）
    full_days = [x for x in series if x["date"] < moment.strftime("%Y-%m-%d") and isinstance(x.get("df"), (int, float))]
    recent7_dfs = [x["df"] for x in full_days[-7:]]
    avg_df_7d = round(statistics.mean(recent7_dfs), 1) if recent7_dfs else daily_nf_7d
    eta_days = round(gap_fans / avg_df_7d, 1) if (avg_df_7d and avg_df_7d > 0) else None
    on_track = bool(avg_df_7d is not None and avg_df_7d >= need_per_day)

    goal_sprint = {
        "target_date": goal_date.isoformat(),
        "target_fans": goal_fans,
        "current_fans": followers_total,
        "gap_fans": gap_fans,
        "progress_pct": round((followers_total or 0) / goal_fans * 100, 1),
        "days_left": days_left,
        "need_per_day": need_per_day,
        "actual_per_day_7d": avg_df_7d,
        "eta_days": eta_days,
        "on_track": on_track,
    }

    account = {
        "ok": bool(live.get("ok")),
        "at": latest_point.get("at") or live.get("at"),
        "live_at": live.get("at"),
        "age_minutes": round((_age_hours(live.get("at"), moment) or 0) * 60, 1) if live.get("at") else None,
        "followers_total": followers_total,
        "following_total": live.get("following_total"),
        "faved_total": faved_total,
        "today_fans_delta": latest_point.get("df") if latest_point.get("date") == moment.strftime("%Y-%m-%d") else 0,
        "today_faved_delta": latest_point.get("dfav") if latest_point.get("date") == moment.strftime("%Y-%m-%d") else 0,
        "period_start": live.get("period_start"),
        "period_end": live.get("period_end"),
        "period_exposure": p_exp,
        "period_views": p_views,
        "period_likes": p_likes,
        "period_collects": p_col,
        "period_comments": p_cmt,
        "period_shares": p_shr,
        "period_follows": p_follows,
        "period_follows_lost": p_lost,
        "period_net_follows": p_net_f,
        "period_profile_visits": p_pv,
        "period_cover_ctr": live.get("period_cover_ctr"),
        "period_completion_rate": live.get("period_completion_rate"),
        "avg_watch_s": live.get("avg_watch_s"),
        "publish_note_num": live.get("publish_note_num"),
        "derived": {
            "daily_views_7d": daily_views_7d,
            "daily_profile_visits_7d": daily_pv_7d,
            "daily_net_follows_7d": daily_nf_7d,
            "collect_rate": col_rate,
            "share_rate": shr_rate,
            "profile_visits_per_100_views": pv_rate,
            "follows_per_100_views": f_per_100v,
        },
        "targets": targets,
        "visits_peak": visits_peak,
        "visits_peak_day": visits_peak_day,
        "visits_drawdown_pct": visits_drawdown_pct,
        "series": series,
    }
    return account, goal_sprint


def _build_schedule(moment: datetime, cfg: dict) -> dict:
    today_str = moment.strftime("%Y-%m-%d")
    exec_doc = _read_json(EXEC_SCHED_PATH) or {}
    plat_rows = _read_jsonl(PLATFORM_SCHED_PATH)
    legacy_doc = _read_json(LEGACY_SCHED_PATH) or {}
    profile_doc = _read_json(PROFILE_NOTES_JSON) or {}
    note_views_lines = _read_jsonl(NOTE_VIEWS_JSONL)
    latest_nv_notes = (note_views_lines[-1].get("notes") or {}) if note_views_lines else {}
    published_norm_titles = {_norm_title(v.get("title")): nid for nid, v in latest_nv_notes.items()}

    profile_ids = {
        n.get("note_id")
        for n in (profile_doc.get("notes") or [])
        if isinstance(n, dict) and n.get("note_id")
    }

    off_pats = [re.compile(p) for p in ((cfg.get("compliance") or {}).get("off_platform_names") or [])]

    # 平台定时挂载索引（按 note_id 及 (date, title_norm)）
    plat_by_nid: dict[str, dict] = {}
    plat_by_key: dict[tuple[str, str], dict] = {}
    for r in plat_rows:
        nid = r.get("note_id") or r.get("noteId")
        d = str(r.get("date") or "")[:10]
        tn = _norm_title(r.get("title"))
        if nid:
            plat_by_nid[nid] = r
        if d and tn:
            plat_by_key[(d, tn)] = r

    # 旧 schedule.json 索引（方便兼容「立刻执行 / 取消 / 恢复」按钮）
    legacy_by_key: dict[tuple[str, str], dict] = {}
    for it in legacy_doc.get("items") or []:
        d = str(it.get("date") or "")[:10]
        tn = _norm_title(it.get("title"))
        if d and tn:
            legacy_by_key[(d, tn)] = it

    items = []
    seen_keys = set()
    pkg_cache: dict[tuple[str, str], dict] = {}

    def get_pkg(slug, kind):
        key = (slug or "", kind)
        if key not in pkg_cache:
            pkg_cache[key] = _check_package_brief(slug, kind, off_pats)
        return pkg_cache[key]

    # 1. 读取现行 exec_schedule_2026-11.json
    for day in exec_doc.get("days") or []:
        dt = str(day.get("date") or "")
        for idx, s in enumerate(day.get("slots") or []):
            slot_kind = s.get("slot") or "image"
            title = s.get("title") or ""
            pkg_rel = s.get("package")
            nid = s.get("note_id") or s.get("noteId")
            status = s.get("status") or "planned"
            pillar = s.get("pillar") or "未标"

            plat = plat_by_nid.get(nid) if nid else plat_by_key.get((dt, _norm_title(title)))
            sched_time = (
                (plat or {}).get("scheduled_at")
                or s.get("time")
                or ("07:30" if slot_kind == "image" else "19:45")
            )
            if not nid and plat:
                nid = plat.get("note_id") or plat.get("noteId")

            # 判断是否已真实发布（有发布时间且已过、并在 note_views 或 profile_notes 里命中）
            effective_status = status
            if nid and (nid in latest_nv_notes or nid in profile_ids):
                effective_status = "published"
            elif title and _norm_title(title) in published_norm_titles and dt <= today_str:
                effective_status = "published"
            elif status == "scheduled" and dt < today_str:
                effective_status = "published_unverified"

            leg = legacy_by_key.get((dt, _norm_title(title)))
            pkg_info = get_pkg(pkg_rel, slot_kind) if pkg_rel else {"exists": False, "ready": False, "issues": ["待生产"]}

            item = {
                "id": f"exec-{dt}-{slot_kind}-{idx}",
                "legacy_id": leg.get("id") if leg else None,
                "date": dt,
                "time": sched_time,
                "kind": slot_kind,
                "title": title or (pkg_info.get("title") if pkg_info.get("exists") else "（待定选题）"),
                "pillar": pillar,
                "slug": pkg_rel,
                "status": effective_status,
                "raw_status": status,
                "note_id": nid,
                "mounted_at": (plat or {}).get("mounted_at"),
                "reason": s.get("reason") or "",
                "source": "exec_schedule",
                "package": pkg_info,
            }
            items.append(item)
            if nid:
                seen_keys.add(("nid", nid))
            if dt and title:
                seen_keys.add(("dt", dt, _norm_title(title)))

    # 2. 补进 platform_schedules.jsonl 中存在但 exec_schedule 未登记的条目（例如 12-03 视频）
    for r in plat_rows:
        dt = str(r.get("date") or "")[:10]
        if not dt:
            continue
        nid = r.get("note_id") or r.get("noteId")
        title = r.get("title") or ""
        if (nid and ("nid", nid) in seen_keys) or (dt and title and ("dt", dt, _norm_title(title)) in seen_keys):
            continue
        slot_kind = r.get("slot") or "image"
        pkg_rel = r.get("package")
        pkg_info = get_pkg(pkg_rel, slot_kind) if pkg_rel else {"exists": False, "ready": False, "issues": []}
        effective_status = "published" if (nid in latest_nv_notes or nid in profile_ids or dt < today_str) else "scheduled"
        leg = legacy_by_key.get((dt, _norm_title(title)))
        items.append({
            "id": f"plat-{nid or dt}",
            "legacy_id": leg.get("id") if leg else None,
            "date": dt,
            "time": r.get("scheduled_at") or ("07:30" if slot_kind == "image" else "19:45"),
            "kind": slot_kind,
            "title": title,
            "pillar": "钱/权益",
            "slug": pkg_rel,
            "status": effective_status,
            "raw_status": "scheduled",
            "note_id": nid,
            "mounted_at": r.get("mounted_at"),
            "reason": r.get("note") or "",
            "source": "platform_schedules",
            "package": pkg_info,
        })
        if nid:
            seen_keys.add(("nid", nid))

    # 2b. 补进内容生成选题库（topics.json / overrides）中已排期或已建包待上线的条目
    topics_store = _read_json(os.path.join(DASH_DATA, "topics.json")) or {}
    studio_candidates = list(topics_store.get("topics") or []) + [
        {"id": k, **v} for k, v in (topics_store.get("overrides") or {}).items() if isinstance(v, dict)
    ]
    for st in studio_candidates:
        dt = str(st.get("scheduled_date") or "").strip()[:10]
        pkg_rel = (st.get("package") or "").strip().strip("/")
        title = (st.get("title") or "").strip()
        if not dt or not title:
            continue
        nid = (st.get("note_id") or "").strip() or None
        if (nid and ("nid", nid) in seen_keys) or ("dt", dt, _norm_title(title)) in seen_keys:
            continue
        if any(x.get("slug") and pkg_rel and x.get("slug").strip("/") == pkg_rel for x in items):
            continue
        slot_kind = st.get("kind") or "image"
        pkg_info = get_pkg(pkg_rel, slot_kind) if pkg_rel else {"exists": False, "ready": False, "issues": []}
        st_stage = st.get("stage") or "approved"
        if st_stage == "archived":
            continue
        if nid and (nid in latest_nv_notes or nid in profile_ids):
            eff_st = "published"
        elif st_stage in ("published", "scheduled"):
            eff_st = st_stage
        elif pkg_info.get("ready") or st_stage == "ready":
            eff_st = "ready"
        else:
            eff_st = "to_produce"
        items.append({
            "id": st.get("id") or f"topic-{dt}-{_norm_title(title)[:8]}",
            "topic_id": st.get("id"),
            "legacy_id": None,
            "date": dt,
            "time": (st.get("scheduled_time") or "").strip() or ("07:30" if slot_kind == "image" else "19:30"),
            "kind": slot_kind,
            "title": title,
            "pillar": st.get("pillar") or "未分类",
            "slug": pkg_rel or None,
            "status": eff_st,
            "raw_status": st_stage,
            "note_id": nid,
            "mounted_at": None,
            "reason": "来自内容生成选题库（已制作待挂平台定时）" if eff_st == "ready" else "来自内容生成选题库",
            "source": "content_studio",
            "package": pkg_info,
        })
        seen_keys.add(("dt", dt, _norm_title(title)))

    items.sort(key=lambda x: (x["date"], x["time"], 0 if x["kind"] == "image" else 1))

    # 3. 冲突检测（仅看今日及未来）
    by_date: dict[str, list[dict]] = defaultdict(list)
    for it in items:
        by_date[it["date"]].append(it)

    content_cfg = cfg.get("content") or {}
    daily_max = int(content_cfg.get("daily_max_notes") or 2)
    mix_cfg = content_cfg.get("daily_mix_ceiling") or {}
    # 一天双图文（时间错开且总条数 ≤ daily_max）不算冲突；默认 image 上限 2、video 上限 1
    image_ceiling = int(mix_cfg.get("image") if mix_cfg.get("image") is not None else daily_max)
    video_ceiling = int(mix_cfg.get("video") if mix_cfg.get("video") is not None else 1)

    conflicts = []
    for dt, arr in sorted(by_date.items()):
        if dt < today_str:
            continue
        active_imgs = [x for x in arr if x["kind"] == "image" and x["status"] not in ("skip", "cancelled")]
        active_vids = [x for x in arr if x["kind"] == "video" and x["status"] not in ("skip", "cancelled")]
        active_all = [x for x in arr if x["status"] not in ("skip", "cancelled")]
        reasons = []
        if len(active_imgs) > image_ceiling:
            reasons.append(f"当日挂了 {len(active_imgs)} 条图文（超 daily_mix_ceiling image={image_ceiling}）")
        if len(active_vids) > video_ceiling:
            reasons.append(f"当日挂了 {len(active_vids)} 条视频（超 daily_mix_ceiling video={video_ceiling}）")
        if len(active_all) > daily_max:
            reasons.append(f"当日总槽位 {len(active_all)} 条（超每日上限 {daily_max} 条）")
        # 同日同时间撞槽
        times = Counter(x["time"] for x in active_all if x["status"] in ("scheduled", "queued"))
        for t_val, c in times.items():
            if c > 1:
                reasons.append(f"同日同时刻 {t_val} 撞槽 {c} 条")
        if reasons:
            conflicts.append({
                "date": dt,
                "reasons": reasons,
                "items": [{"title": x["title"], "kind": x["kind"], "time": x["time"], "status": x["status"]} for x in active_all],
            })

    # 4. 支柱配比统计（11-09 ~ 12-12 有效条目）
    pillar_counts = Counter()
    valid_pillar_total = 0
    for it in items:
        if it["status"] in ("skip", "cancelled"):
            continue
        p = it["pillar"] or "未标"
        pillar_counts[p] += 1
        valid_pillar_total += 1

    target_pillars = (cfg.get("content") or {}).get("pillars") or []
    pillar_summary = []
    for tp in target_pillars:
        if isinstance(tp, dict):
            name = tp.get("name")
            ratio = tp.get("ratio") or 0
        else:
            name = str(tp)
            ratio = round(1.0 / len(target_pillars), 3) if target_pillars else 0
        if not name:
            continue
        cnt = pillar_counts.get(name, 0)
        actual = round(cnt / valid_pillar_total, 3) if valid_pillar_total else 0
        pillar_summary.append({
            "name": name,
            "target_ratio": ratio,
            "actual_ratio": actual,
            "count": cnt,
            "gap_pt": round((actual - ratio) * 100, 1),
        })

    today_slots = by_date.get(today_str, [])
    upcoming = [it for it in items if it["date"] >= today_str]

    return {
        "period": exec_doc.get("period") or {},
        "today": today_str,
        "today_slots": today_slots,
        "items": items,
        "upcoming": upcoming,
        "by_date": {k: v for k, v in sorted(by_date.items())},
        "conflicts": conflicts,
        "pillar_summary": pillar_summary,
        "counts": {
            "total": len(items),
            "scheduled": sum(1 for x in items if x["status"] == "scheduled"),
            "published": sum(1 for x in items if x["status"] in ("published", "published_unverified")),
            "to_produce": sum(1 for x in items if x["status"] == "to_produce"),
            "conflicts": len(conflicts),
        },
    }


def _build_content_library(schedule_data: dict) -> dict:
    nv_lines = _read_jsonl(NOTE_VIEWS_JSONL)
    metrics_doc = _read_json(METRICS_JSON) or {}
    metrics_notes = metrics_doc.get("notes") if isinstance(metrics_doc, dict) else (metrics_doc if isinstance(metrics_doc, list) else [])

    # 历史 metrics.json 映射（补充 format / topic / title_formula / cover_ctr）
    meta_by_title: dict[str, dict] = {}
    for m in metrics_notes or []:
        if not isinstance(m, dict):
            continue
        tn = _norm_title(m.get("title"))
        if tn:
            meta_by_title[tn] = m

    # 排期表补充 date / pillar / kind / slug
    sched_by_nid: dict[str, dict] = {}
    sched_by_title: dict[str, dict] = {}
    for it in schedule_data.get("items") or []:
        if it.get("note_id"):
            sched_by_nid[it["note_id"]] = it
        tn = _norm_title(it.get("title"))
        if tn:
            sched_by_title[tn] = it

    if not nv_lines:
        return {"available": False, "snapshot_at": None, "count": 0, "notes": [], "summary": {}}

    latest = nv_lines[-1]
    prev = nv_lines[-2] if len(nv_lines) >= 2 else None
    latest_notes = latest.get("notes") or {}
    prev_notes = (prev.get("notes") or {}) if prev else {}

    rows = []
    for nid, n in latest_notes.items():
        title = n.get("title") or ""
        tn = _norm_title(title)
        views = n.get("views") or 0
        likes = n.get("likes") or 0
        collects = n.get("collects") or 0
        comments = n.get("comments") or 0
        col_rate = round(collects / views * 100, 2) if views > 0 else None
        like_rate = round(likes / views * 100, 2) if views > 0 else None

        m_old = meta_by_title.get(tn) or {}
        s_ref = sched_by_nid.get(nid) or sched_by_title.get(tn) or {}
        prev_v = (prev_notes.get(nid) or {}).get("views")
        delta_v = (views - prev_v) if (prev_v is not None and views >= prev_v) else None

        rows.append({
            "note_id": nid,
            "title": title,
            "views": views,
            "likes": likes,
            "collects": collects,
            "comments": comments,
            "collect_rate_pct": col_rate,
            "like_rate_pct": like_rate,
            "delta_views": delta_v,
            "format": s_ref.get("kind") or m_old.get("format") or None,
            "pillar": s_ref.get("pillar") or m_old.get("topic") or None,
            "date": s_ref.get("date") or m_old.get("published_at") or None,
            "slug": s_ref.get("slug"),
            "title_formula": m_old.get("title_formula"),
        })

    rows.sort(key=lambda x: -(x["views"] or 0))
    vs = [r["views"] for r in rows]
    sum_views = sum(vs)
    lt100 = sum(1 for v in vs if v < 100)
    ge500 = sum(1 for v in vs if v >= 500)
    ge1000 = sum(1 for v in vs if v >= 1000)
    top2_share = round(sum(vs[:2]) / sum_views * 100, 1) if sum_views else 0
    top4_share = round(sum(vs[:4]) / sum_views * 100, 1) if sum_views else 0

    return {
        "available": True,
        "snapshot_at": latest.get("at"),
        "prev_snapshot_at": prev.get("at") if prev else None,
        "meta": latest.get("meta") or {},
        "count": len(rows),
        "summary": {
            "total_views": sum_views,
            "median_views": statistics.median(vs) if vs else 0,
            "mean_views": round(statistics.mean(vs), 1) if vs else 0,
            "max_views": max(vs) if vs else 0,
            "total_likes": sum(r["likes"] for r in rows),
            "total_collects": sum(r["collects"] for r in rows),
            "total_comments": sum(r["comments"] for r in rows),
            "collect_rate_pct": round(sum(r["collects"] for r in rows) / sum_views * 100, 2) if sum_views else 0,
            "lt100_count": lt100,
            "lt100_pct": round(lt100 / len(rows) * 100, 1) if rows else 0,
            "ge500_count": ge500,
            "ge1000_count": ge1000,
            "top2_share_pct": top2_share,
            "top4_share_pct": top4_share,
        },
        "notes": rows,
    }


def _build_outreach_hub(moment: datetime, cfg: dict) -> dict:
    today_str = moment.strftime("%Y-%m-%d")
    rows = _read_jsonl(OUTREACH_JSONL)
    queue_raw = _read_json(OUTREACH_QUEUE_JSON) or []
    queue_items = queue_raw if isinstance(queue_raw, list) else (queue_raw.get("items") or [])

    outreach_cfg = (cfg.get("engagement") or {}).get("outreach") or {}
    daily_ceiling = outreach_cfg.get("daily_total", 30)
    pools_cfg = outreach_cfg.get("pools") or {"same_topic": 15, "viral": 15}
    q_max = ((outreach_cfg.get("tone") or {}).get("question_max") or {"total": 5, "same_topic": 3, "viral": 2})
    lp_max = (((outreach_cfg.get("tone") or {}).get("light_praise") or {}).get("max_per_day", 10))
    fb_cfg = outreach_cfg.get("follow_back") or {}
    fb_max_age_h = fb_cfg.get("max_age_hours", 24)
    own_uid = (cfg.get("account") or {}).get("user_id")

    # 按自然日统计（最近 7 天 + 今日）
    days_list = [(moment.date() - timedelta(days=i)).isoformat() for i in range(6, -1, -1)]
    by_day: dict[str, list[dict]] = defaultdict(list)
    today_ok = []
    follow_pending = []
    followed_today = 0

    for r in rows:
        at_str = r.get("at") or r.get("ts") or ""
        d = str(at_str)[:10] or str(r.get("date") or "")[:10]
        if r.get("result") == "success":
            by_day[d].append(r)
            if d == today_str:
                today_ok.append(r)
            # 关注回扫统计
            f_state = r.get("follow") or r.get("follow_status")
            f_at = str(r.get("follow_at") or "")[:10]
            if f_state == "done" and f_at == today_str:
                followed_today += 1
            if f_state == "pending":
                age_h = _age_hours(at_str, moment)
                if age_h is not None and 0 <= age_h <= fb_max_age_h:
                    aid = r.get("author_id")
                    if aid and aid != own_uid:
                        follow_pending.append({
                            "author_id": aid,
                            "author_name": r.get("author_name") or aid,
                            "note_url": r.get("note_url") or "",
                            "profile_url": f"https://www.xiaohongshu.com/user/profile/{aid}",
                            "kind": r.get("kind") or "same_topic",
                            "commented_at": at_str,
                            "age_hours": age_h,
                            "expires_in_hours": round(max(0.0, fb_max_age_h - age_h), 1),
                            "text": r.get("text") or "",
                        })

    follow_pending.sort(key=lambda x: x["age_hours"])

    def has_q(r: dict) -> bool:
        if r.get("has_question") is True:
            return True
        txt = str(r.get("text") or "")
        return ("?" in txt) or ("？" in txt)

    daily_7d = []
    sum_st_7d = 0
    sum_vr_7d = 0
    sum_peak_7d = 0
    sum_ok_7d = 0
    for d in days_list:
        arr = by_day.get(d, [])
        st = sum(1 for r in arr if r.get("kind") == "same_topic")
        vr = sum(1 for r in arr if r.get("kind") == "viral")
        pk = sum(1 for r in arr if r.get("window_tag") == "peak")
        qs = sum(1 for r in arr if has_q(r))
        daily_7d.append({
            "date": d,
            "label": d[5:],
            "total": len(arr),
            "same_topic": st,
            "viral": vr,
            "peak": pk,
            "questions": qs,
        })
        sum_st_7d += st
        sum_vr_7d += vr
        sum_peak_7d += pk
        sum_ok_7d += len(arr)

    today_st = sum(1 for r in today_ok if r.get("kind") == "same_topic")
    today_vr = sum(1 for r in today_ok if r.get("kind") == "viral")
    today_q = sum(1 for r in today_ok if has_q(r))
    today_lp = sum(1 for r in today_ok if r.get("style") == "light_praise")

    # 待发队列统计
    q_st = sum(1 for x in queue_items if isinstance(x, dict) and x.get("kind") == "same_topic")
    q_vr = sum(1 for x in queue_items if isinstance(x, dict) and x.get("kind") == "viral")

    # 最近 30 条外联明细
    recent = []
    for r in reversed(rows[-40:]):
        if r.get("result") != "success":
            continue
        recent.append({
            "at": r.get("at") or r.get("ts"),
            "kind": r.get("kind"),
            "style": r.get("style") or "standard",
            "window_tag": r.get("window_tag") or "—",
            "author_name": r.get("author_name") or r.get("author_id") or "—",
            "text": r.get("text") or "",
            "note_url": r.get("note_url") or "",
            "follow": r.get("follow") or "n/a",
        })
        if len(recent) >= 30:
            break

    # 滚动 24h 成功留言数（O-15 关注门禁上限）
    rolling_24h_comments = sum(
        1 for r in rows
        if r.get("result") == "success" and (_age_hours(r.get("at") or r.get("ts"), moment) or 999) <= 24
    )

    return {
        "today": {
            "total": len(today_ok),
            "ceiling": daily_ceiling,
            "same_topic": today_st,
            "same_topic_ceiling": pools_cfg.get("same_topic", 15),
            "viral": today_vr,
            "viral_ceiling": pools_cfg.get("viral", 15),
            "questions": today_q,
            "question_max": q_max.get("total", 5),
            "light_praise": today_lp,
            "light_praise_max": lp_max,
        },
        "last_7d": {
            "total": sum_ok_7d,
            "same_topic": sum_st_7d,
            "viral": sum_vr_7d,
            "viral_share_pct": round(sum_vr_7d / sum_ok_7d * 100, 1) if sum_ok_7d else 0,
            "peak": sum_peak_7d,
            "peak_share_pct": round(sum_peak_7d / sum_ok_7d * 100, 1) if sum_ok_7d else 0,
            "daily": daily_7d,
        },
        "queue": {
            "total": len(queue_items),
            "same_topic": q_st,
            "viral": q_vr,
            "items": queue_items[:20],
        },
        "follow_back": {
            "followed_today": followed_today,
            "daily_max": fb_cfg.get("daily_max", 10),
            "rolling_24h_comments": rolling_24h_comments,
            "pending_count": len(follow_pending),
            "items": follow_pending[:15],
        },
        "recent": recent,
    }


def _build_engagement(moment: datetime) -> dict:
    rg = _read_json(REPLY_GAPS_JSON) or {}
    fg = _read_json(FIRST_COMMENT_GAPS_JSON) or {}
    rl = _read_jsonl(REPLY_LOG_JSONL)

    rg_gaps = rg.get("gaps") or []
    rg_overdue = sum(1 for g in rg_gaps if g.get("overdue") is True)
    rg_checked_at = rg.get("checked_at")
    rg_age_h = _age_hours(rg_checked_at, moment)

    # 区分真实首评缺口 vs 豁免成就卡 / 超过新帖首评窗
    fg_raw = fg.get("gaps") or []
    fg_real = []
    fg_exempt = []
    for g in fg_raw:
        title = str(g.get("title") or "")
        pub_at = g.get("published_at") or g.get("time") or ""
        is_ach = any(h in title for h in ACHIEVEMENT_CARD_HINTS)
        if is_ach:
            fg_exempt.append({**g, "exempt_reason": "系统成就卡（11-19 口径豁免补首评）"})
        else:
            # 超过 24 小时历史帖不再按新帖首评强补
            try:
                pub_dt = datetime.strptime(pub_at[:16], "%Y-%m-%d %H:%M").replace(tzinfo=TZ)
                age_h = round((moment - pub_dt).total_seconds() / 3600.0, 1)
            except Exception:
                age_h = None
            if age_h is not None and age_h > 24:
                fg_exempt.append({**g, "exempt_reason": f"已发 {age_h}h，超新帖首评窗（不回溯补评）"})
            else:
                fg_real.append({**g, "age_hours": age_h})

    recent_replies = []
    for r in reversed(rl[-25:]):
        recent_replies.append({
            "at": r.get("at"),
            "author": r.get("author") or "—",
            "comment": r.get("comment") or "",
            "reply": r.get("reply") or "",
            "source": r.get("source") or "",
            "result": r.get("result") or "success",
            "note_id": r.get("note_id") or "",
        })

    return {
        "reply_gaps": {
            "ok": bool(rg.get("ok")),
            "checked_at": rg_checked_at,
            "age_hours": rg_age_h,
            "sla_hours": rg.get("sla_hours", 2),
            "count": len(rg_gaps),
            "overdue_count": rg_overdue,
            "gaps": rg_gaps,
        },
        "first_comment_gaps": {
            "ok": bool(fg.get("ok")),
            "checked_at": fg.get("checked_at"),
            "age_hours": _age_hours(fg.get("checked_at"), moment),
            "raw_count": len(fg_raw),
            "actionable_count": len(fg_real),
            "actionable": fg_real,
            "exempt": fg_exempt,
        },
        "recent_replies": recent_replies,
        "reply_total_count": len(rl),
    }


def _build_weekly_reviews() -> list[dict]:
    files = sorted(glob.glob(os.path.join(KB_DIR, "周复盘_*.md")), reverse=True)[:4]
    out = []
    for p in files:
        txt = _read_text(p)
        first_line = next((l.lstrip("# ").strip() for l in txt.splitlines() if l.strip()), os.path.basename(p))
        out.append({
            "filename": os.path.basename(p),
            "title": first_line,
            "mtime": _mtime_iso(p),
            "content": txt,
        })
    return out


def _build_runs(moment: datetime) -> dict:
    today_str = moment.strftime("%Y-%m-%d")
    rows = _read_jsonl(RUNS_JSONL)
    today_rows = [r for r in rows if str(r.get("at") or r.get("date") or "")[:10] == today_str]
    by_task_today = Counter(r.get("task") or "other" for r in today_rows)
    by_status_today = Counter(r.get("status") or "unknown" for r in today_rows)
    recent = []
    for r in reversed(rows[-60:]):
        recent.append({
            "at": r.get("at") or r.get("ts"),
            "task": r.get("task") or "—",
            "task_id": r.get("task_id") or "",
            "status": r.get("status") or "—",
            "summary": r.get("summary") or r.get("error") or "",
            "duration_s": r.get("duration_s"),
        })
    return {
        "total": len(rows),
        "today_count": len(today_rows),
        "today_by_task": dict(by_task_today),
        "today_by_status": dict(by_status_today),
        "recent": recent,
    }


def _build_freshness(moment: datetime) -> list[dict]:
    specs = [
        ("账号实时快照", ACCOUNT_LIVE_JSON, 1.0, 6.0, "每 30 分钟后台自动采集"),
        ("评论回复缺口", REPLY_GAPS_JSON, 2.0, 6.0, "每 30 分钟顺带巡检（2h SLA）"),
        ("外联台账", OUTREACH_JSONL, 24.0, 72.0, "每轮外联后自动写入"),
        ("执行回执流", RUNS_JSONL, 12.0, 48.0, "定时班次与手工任务收尾写入"),
        ("现行发布排期", EXEC_SCHED_PATH, 168.0, 336.0, "11-09 ~ 12-12 排期真源"),
        ("平台定时池记录", PLATFORM_SCHED_PATH, 72.0, 168.0, "挂载定时后回写"),
        ("首评缺口快照", FIRST_COMMENT_GAPS_JSON, 6.0, 24.0, "新发后 30 分钟或班次巡检"),
        ("全量笔记浏览快照", NOTE_VIEWS_JSONL, 48.0, 120.0, "02:05 / 14:00 数据班写入（129 篇）"),
        ("前台主页缓存", PROFILE_NOTES_JSON, 24.0, 120.0, "需跑 collect_profile_notes.py 刷新"),
        ("旧全量分析指标", METRICS_JSON, 72.0, 240.0, "旧 analyze_metrics.py 输入（已过期）"),
    ]
    out = []
    for name, path, warn_h, stale_h, note in specs:
        exists = os.path.exists(path)
        mt = _mtime_iso(path) if exists else None
        age_h = _age_hours(mt, moment) if mt else None
        if not exists:
            status = "missing"
        elif age_h is not None and age_h >= stale_h:
            status = "stale"
        elif age_h is not None and age_h >= warn_h:
            status = "warn"
        else:
            status = "fresh"
        out.append({
            "name": name,
            "relpath": os.path.relpath(path, ROOT),
            "exists": exists,
            "mtime": mt,
            "age_hours": age_h,
            "status": status,
            "note": note,
        })
    return out


def _build_alerts(moment: datetime, window: dict, account: dict, schedule: dict, outreach: dict, engagement: dict, freshness: list[dict]) -> list[dict]:
    alerts = []

    # 1. 有效留言未回复（最高优先级）
    rg = engagement["reply_gaps"]
    if rg["count"] > 0:
        first_g = rg["gaps"][0]
        is_overdue = rg["overdue_count"] > 0
        age_h = first_g.get("age_hours")
        rem_h = round(max(0.0, rg["sla_hours"] - (age_h or 0)), 1)
        alerts.append({
            "id": "alert-reply-gaps",
            "level": "critical" if is_overdue else "warn",
            "category": "评论回复",
            "title": f"有 {rg['count']} 条有效提问待回复" + (f"（{rg['overdue_count']} 条已超 2h SLA）" if is_overdue else f"（距 2h SLA 剩 {rem_h}h）"),
            "detail": f"最新：{first_g.get('author')}「{first_g.get('text')}」· 回复须带具体电话/可照念话术与追问条件",
            "action": "前往「外联与互动」核对评论并在通知页回复",
            "target_tab": "outreach",
        })

    # 2. 今日发布槽位提醒
    for slot in schedule.get("today_slots") or []:
        if slot["status"] == "to_produce":
            alerts.append({
                "id": f"alert-today-produce-{slot['kind']}",
                "level": "warn",
                "category": "今日排期",
                "title": f"今日 {slot['time']} {'视频' if slot['kind']=='video' else '图文'}位待产（支柱：{slot['pillar']}）",
                "detail": "尚未绑定成片发布包；请决定今天白天生产，或在排期里标 skip（错过窗口不补发）。",
                "action": "前往「发布排期」确认今日槽位",
                "target_tab": "schedule",
            })
        elif slot["status"] == "scheduled":
            # 如果刚发不久或即将发出，提醒补首评
            alerts.append({
                "id": f"alert-today-sched-{slot['kind']}",
                "level": "info",
                "category": "今日定时",
                "title": f"今日 {slot['time']} 平台定时：《{slot['title']}》",
                "detail": f"noteId {slot.get('note_id') or '—'} 已挂平台服务器自动发，本机不重复发；发后 30 分钟内补 1 条作者首评。",
                "action": "点击查看发布包与 270px 封面",
                "target_tab": "schedule",
                "slug": slot.get("slug"),
            })

    # 3. 未来排期双图文/超额冲突
    if schedule.get("conflicts"):
        cdates = " / ".join(c["date"][5:] for c in schedule["conflicts"])
        alerts.append({
            "id": "alert-sched-conflicts",
            "level": "critical",
            "category": "排期冲突",
            "title": f"未来排期有 {len(schedule['conflicts'])} 天存在双图文 / 单日超 2 条风险（{cdates}）",
            "detail": "平台定时池同时挂了 07:30 + 19:45 两条图文，且排期表仍保留 video: to_produce；若再补视频将触发单日 3 条违规。",
            "action": "前往「发布排期」核对冲突日并标 skip",
            "target_tab": "schedule",
        })

    # 4. 主页访客 7 日大幅回撤
    dd = account.get("visits_drawdown_pct")
    if dd is not None and dd <= -30:
        alerts.append({
            "id": "alert-visits-drop",
            "level": "warn",
            "category": "流量预警",
            "title": f"7 日主页访客较近期峰值回撤 {abs(dd):.1f}%（{account.get('visits_peak')} → {account.get('period_profile_visits')}）",
            "detail": f"日均访客 {account['derived'].get('daily_profile_visits_7d')}（目标 80）；与近 7 日爆款池外联仅 {outreach['last_7d']['viral']} 条高度相关。",
            "action": "补采爆款池外联候选并提高晚间高峰占比",
            "target_tab": "outreach",
        })

    # 5. 外联爆款池短缺 / 偏科
    if outreach["queue"]["viral"] < 5:
        alerts.append({
            "id": "alert-viral-queue-low",
            "level": "warn",
            "category": "外联队列",
            "title": f"爆款池待发候选仅剩 {outreach['queue']['viral']} 条（同主题 {outreach['queue']['same_topic']} 条）",
            "detail": f"近 7 日外联 97%+ 押在同主题（爆款仅占 {outreach['last_7d']['viral_share_pct']}%、高峰段 {outreach['last_7d']['peak_share_pct']}% vs 目标 60%）。",
            "action": "先只读补采 10–15 条爆款候选入队",
            "target_tab": "outreach",
        })

    # 6. 可执行首评缺口（排除豁免成就卡）
    fg = engagement["first_comment_gaps"]
    if fg["actionable_count"] > 0:
        first_fg = fg["actionable"][0]
        alerts.append({
            "id": "alert-first-comment",
            "level": "warn",
            "category": "作者首评",
            "title": f"有 {fg['actionable_count']} 篇新笔记待补作者首评",
            "detail": f"《{first_fg.get('title')}》（发布于 {first_fg.get('published_at')}）",
            "action": "补一条含判断点 + 1 个可答问题的作者首评",
            "target_tab": "outreach",
        })

    # 7. 数据源陈旧提示（聚合为 1 条，不刷屏）
    stale_srcs = [f["name"] for f in freshness if f["status"] == "stale"]
    if stale_srcs:
        alerts.append({
            "id": "alert-stale-sources",
            "level": "info",
            "category": "数据新鲜度",
            "title": f"{len(stale_srcs)} 个辅助数据源已陈旧（{'、'.join(stale_srcs[:3])}）",
            "detail": "本工作台已自动切换至最新实时快照（account_live / note_views 129 篇 / exec_schedule），旧源仅作历史参考。",
            "action": "前往「执行与系统」查看刷新方式",
            "target_tab": "system",
        })

    order = {"critical": 0, "warn": 1, "info": 2}
    alerts.sort(key=lambda a: order.get(a["level"], 9))
    return alerts


def build_workbench(board_data: dict | None = None) -> dict:
    moment = _now()
    cfg = _read_yaml(CONFIG_PATH)

    window_status = _compute_window_status(moment, cfg)
    account, goal_sprint = _build_account(moment, cfg)
    schedule = _build_schedule(moment, cfg)
    content_lib = _build_content_library(schedule)
    outreach_hub = _build_outreach_hub(moment, cfg)
    engagement = _build_engagement(moment)
    runs = _build_runs(moment)
    freshness = _build_freshness(moment)
    weekly_reviews = _build_weekly_reviews()
    alerts = _build_alerts(moment, window_status, account, schedule, outreach_hub, engagement, freshness)

    # 兼容复用 collect.py 的 14 维与 inbox（若已传入则不重复计算）
    inbox_items = _read_jsonl(INBOX_JSONL)
    inbox_open = sum(1 for x in inbox_items if not x.get("done"))
    inbox_running = sum(1 for x in inbox_items if not x.get("done") and x.get("status") in ("pending", "running"))

    import conversion_pools
    import atomic_actions
    import timeline as tl_mod
    import content_studio
    growth_pools = conversion_pools.build_conversion_pools()
    today_timeline = tl_mod.build_timeline(moment.strftime("%Y-%m-%d"))
    studio_data = content_studio.build_content_studio(cfg)

    dimensions = (board_data or {}).get("dimensions") or []
    dim_summary = (board_data or {}).get("dim_summary") or {}
    if not dimensions:
        try:
            import collect as legacy_collect
            dimensions = legacy_collect.collect_dimensions()
            dim_summary = legacy_collect.collect_dimension_summary()
        except Exception:
            dimensions = []
            dim_summary = {}

    return {
        "meta": {
            "generated_at": moment.isoformat(timespec="seconds"),
            "today": moment.strftime("%Y-%m-%d"),
            "now_hm": moment.strftime("%H:%M"),
            "weekday": ["周一", "周二", "周三", "周四", "周五", "周六", "周日"][moment.weekday()],
            "account_name": (cfg.get("account") or {}).get("name") or "小红书运营账号",
            "account_uid": (cfg.get("account") or {}).get("user_id") or "",
            "positioning": (cfg.get("account") or {}).get("positioning") or "",
            "default_region": (cfg.get("content") or {}).get("default_region") or "通用",
            "skill_version": _skill_version(),
            "demo_mode": _paths.is_demo_mode(),
        },
        "window_status": window_status,
        "goal_sprint": goal_sprint,
        "account": account,
        "alerts": alerts,
        "schedule": schedule,
        "content_library": content_lib,
        "outreach": outreach_hub,
        "engagement": engagement,
        "dimensions": dimensions,
        "dim_summary": dim_summary,
        "weekly_reviews": weekly_reviews,
        "runs": runs,
        "freshness": freshness,
        "growth_pools": growth_pools,
        "timeline": today_timeline,
        "content_studio": studio_data,
        "atomic_catalog": atomic_actions.ATOMIC_CATALOG,
        "inbox": {
            "total": len(inbox_items),
            "open": inbox_open,
            "running": inbox_running,
            "items": list(reversed(inbox_items)),
        },
    }


if __name__ == "__main__":
    data = build_workbench()
    print(json.dumps({
        "meta": data["meta"],
        "window": data["window_status"]["label"],
        "goal_sprint": data["goal_sprint"],
        "alerts": len(data["alerts"]),
        "schedule_counts": data["schedule"]["counts"],
        "content_count": data["content_library"]["count"],
        "outreach_today": data["outreach"]["today"],
        "queue": {k: data["outreach"]["queue"][k] for k in ("total", "same_topic", "viral")},
        "follow_pending": data["outreach"]["follow_back"]["pending_count"],
        "reply_gaps": data["engagement"]["reply_gaps"]["count"],
        "weekly_reviews": [w["filename"] for w in data["weekly_reviews"]],
    }, ensure_ascii=False, indent=2))
