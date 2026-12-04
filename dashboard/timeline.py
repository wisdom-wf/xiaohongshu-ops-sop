#!/usr/bin/env python3
"""纵向双翼运营时间线引擎（从 06:30 起步，左=我方动作及结果，右=账号实时动态）。

左侧（action）：
  1. 定时发布槽位（exec_schedule + platform_schedules）
  2. 后台定时班次/任务回执（runs.jsonl）与今日后续班次预告（12:30 / 20:30 / 22:30）
  3. 工作台手动/原子指令（inbox.jsonl，含执行状态与结果）
  4. 评论回复动作（reply_log.jsonl）
  5. 双池外联留言与关注回扫动作（outreach.jsonl）

右侧（signal）：
  1. 账号实时采样差分（account_live.jsonl：精确分钟级新增粉丝、新增赞藏、7日访客变化）
  2. 读者新留言/提问（reply_gaps.json + 当天收到提问）
  3. 笔记落地 / 系统成就卡里程碑（first_comment_gaps.json / profile_notes.json）
  4. 同日多点浏览增量（note_views.jsonl，若当日有 ≥2 次快照）

铁律：纯只读，绝不编造任何时间戳或增量数字。
"""
from __future__ import annotations

import json
import os
from collections import defaultdict
from datetime import datetime, timedelta, timezone

import _paths

ROOT = _paths.get_workspace_root()
DASH_DATA = _paths.get_dashboard_data_dir(ROOT)
TZ = timezone(timedelta(hours=8))

EXEC_SCHED_PATH = (
    os.path.join(ROOT, "data", "exec_schedule.json")
    if os.path.isfile(os.path.join(ROOT, "data", "exec_schedule.json"))
    else os.path.join(ROOT, "运营秘籍", "知识库", "exec_schedule_2026-11.json")
)
PLATFORM_SCHED_PATH = os.path.join(DASH_DATA, "platform_schedules.jsonl")
ACCOUNT_LIVE_JSONL = os.path.join(DASH_DATA, "account_live.jsonl")
NOTE_VIEWS_JSONL = os.path.join(DASH_DATA, "note_views.jsonl")
RUNS_JSONL = os.path.join(DASH_DATA, "runs.jsonl")
INBOX_JSONL = os.path.join(DASH_DATA, "inbox.jsonl")
REPLY_LOG_JSONL = os.path.join(DASH_DATA, "reply_log.jsonl")
REPLY_GAPS_JSON = os.path.join(DASH_DATA, "reply_gaps.json")
FIRST_COMMENT_GAPS_JSON = os.path.join(DASH_DATA, "first_comment_gaps.json")
OUTREACH_JSONL = os.path.join(ROOT, "data", "outreach.jsonl")

START_MINUTE = 6 * 60 + 30  # 06:30 起步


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


def _hm_to_min(hm: str) -> int:
    try:
        h, m = hm.strip().split(":")[:2]
        return int(h) * 60 + int(m)
    except Exception:
        return 0


def _iso_to_date_hm(ts: str | None) -> tuple[str, str]:
    if not ts:
        return "", ""
    s = str(ts).strip()
    if len(s) >= 16 and ("T" in s or " " in s):
        return s[:10], s[11:16]
    return s[:10], ""


def _trim(text: str | None, limit: int = 90) -> str:
    s = " ".join(str(text or "").split())
    return s if len(s) <= limit else s[:limit] + "…"


def build_timeline(target_date: str | None = None) -> dict:
    moment = _now()
    today_str = moment.strftime("%Y-%m-%d")
    day = (target_date or today_str).strip()[:10]
    is_today = (day == today_str)
    now_min = moment.hour * 60 + moment.minute
    now_hm = moment.strftime("%H:%M")

    events: list[dict] = []

    def add_event(
        *,
        side: str,        # 'action' | 'signal'
        time_hm: str,
        category: str,    # publish | shift | atomic | reply | outreach | follow | fans | faved | comment | milestone | views
        title: str,
        detail: str = "",
        result: str = "",
        trigger: str = "",  # '定时' | '手动' | ''
        status: str = "success",  # success | running | skipped | failed | planned | highlight | alert
        badges: list[str] | None = None,
        metrics: dict | None = None,
        slug: str | None = None,
        url: str | None = None,
    ):
        if not time_hm or ":" not in time_hm:
            return
        m = _hm_to_min(time_hm)
        events.append({
            "side": side,
            "time": time_hm,
            "minute": m,
            "is_early": m < START_MINUTE,
            "is_future": bool(is_today and m > now_min and status == "planned"),
            "category": category,
            "trigger": trigger,
            "status": status,
            "title": title,
            "detail": detail,
            "result": result,
            "badges": badges or [],
            "metrics": metrics or {},
            "slug": slug,
            "url": url,
        })

    # ==========================================================
    # 左侧（action）：我方所有动作（定时 + 手动 + 执行结果）
    # ==========================================================

    # 1. 排期发布槽位（exec_schedule + platform_schedules）
    exec_doc = _read_json(EXEC_SCHED_PATH) or {}
    plat_rows = _read_jsonl(PLATFORM_SCHED_PATH)
    plat_by_key = {}
    for r in plat_rows:
        if str(r.get("date") or "")[:10] == day:
            plat_by_key[(r.get("slot") or "image", r.get("title") or "")] = r

    seen_pub = set()
    day_entry = next((d for d in (exec_doc.get("days") or []) if d.get("date") == day), None)
    if day_entry:
        for s in day_entry.get("slots") or []:
            kind = s.get("slot") or "image"
            title = s.get("title") or "（待定选题）"
            st = s.get("status") or "planned"
            plat = plat_by_key.get((kind, title))
            hm = (plat or {}).get("scheduled_at") or s.get("time") or ("07:30" if kind == "image" else "19:45")
            m = _hm_to_min(hm)
            kind_cn = "图文" if kind == "image" else "视频"
            if st == "scheduled":
                done_passed = (not is_today) or (m <= now_min)
                ev_status = "success" if done_passed else "planned"
                res_txt = "平台定时已到点自动发布（请核对首评）" if done_passed else "已挂平台定时池，等待到点发布"
            elif st == "to_produce":
                ev_status = "planned" if (is_today and m > now_min) else "skipped"
                res_txt = "当前无成片包（待决定今日生产或标 skip）"
            elif st == "published":
                ev_status = "success"
                res_txt = "已发布落地"
            else:
                ev_status = "skipped"
                res_txt = f"状态：{st}"
            add_event(
                side="action",
                time_hm=hm,
                category="publish",
                trigger="定时",
                status=ev_status,
                title=f"定时发布{kind_cn}：《{title}》",
                detail=f"支柱：{s.get('pillar') or '未标'}" + (f" · noteId {str(s.get('note_id') or (plat or {}).get('note_id') or '')[:10]}…" if (s.get("note_id") or (plat or {}).get("note_id")) else ""),
                result=res_txt,
                badges=[kind_cn, s.get("pillar") or "未标"],
                slug=s.get("package"),
            )
            seen_pub.add((kind, title))

    for r in plat_rows:
        if str(r.get("date") or "")[:10] != day:
            continue
        kind = r.get("slot") or "image"
        title = r.get("title") or ""
        if (kind, title) in seen_pub:
            continue
        hm = r.get("scheduled_at") or ("07:30" if kind == "image" else "19:45")
        m = _hm_to_min(hm)
        done_passed = (not is_today) or (m <= now_min)
        add_event(
            side="action",
            time_hm=hm,
            category="publish",
            trigger="定时",
            status="success" if done_passed else "planned",
            title=f"定时发布{'视频' if kind == 'video' else '图文'}：《{title}》",
            detail=f"平台定时挂载 · noteId {str(r.get('note_id') or '')[:10]}…",
            result="已到点发布" if done_passed else "等待平台定时发布",
            badges=["视频" if kind == "video" else "图文"],
            slug=r.get("package"),
        )

    # 2. 定时班次计划预告（仅今天未到点的 4 班制：12:30 / 20:30 / 22:30）
    if is_today:
        for shift_hm, shift_name in [("12:30", "午间外联+回复+首评班"), ("20:30", "晚高峰第1班（外联+回复+首评）"), ("22:30", "晚高峰第2班（外联+回复+首评）")]:
            if _hm_to_min(shift_hm) > now_min:
                add_event(
                    side="action",
                    time_hm=shift_hm,
                    category="shift",
                    trigger="定时",
                    status="planned",
                    title=shift_name,
                    detail="按 O-16 顺序执行：先回复有效提问 → 补新帖首评 → 关注回扫 → 双池外联",
                    result="待到点触发",
                    badges=["定时班次"],
                )

    # 3. 后台执行回执（runs.jsonl）— 同一分钟同班合并展示，避免 3 条 skipped 刷屏
    runs = _read_jsonl(RUNS_JSONL)
    run_groups: dict[tuple[str, str], list[dict]] = defaultdict(list)
    for r in runs:
        d_str, hm = _iso_to_date_hm(r.get("at") or r.get("ts"))
        if d_str != day or not hm:
            continue
        tid = r.get("task_id") or "manual"
        run_groups[(hm, tid)].append(r)

    task_cn = {"outreach": "外联", "reply": "回复", "backfill": "首评", "publish-image": "发图文", "publish-video": "发视频"}
    for (hm, tid), grp in sorted(run_groups.items()):
        # 若该组全为纯 skipped，合并成一条紧凑记录；否则展示核心动作与结果
        is_manual = (tid in ("manual", "", "unknown") or "manual" in str(tid).lower())
        trig = "手动" if is_manual else "定时"
        statuses = [g.get("status") for g in grp]
        if any(s == "failed" for s in statuses):
            st = "failed"
        elif any(s == "success" for s in statuses):
            st = "success"
        else:
            st = "skipped"

        parts = []
        badges = []
        for g in grp:
            tname = task_cn.get(g.get("task") or "", g.get("task") or "任务")
            gst = g.get("status") or ""
            badges.append(f"{tname}:{gst}")
            if g.get("summary"):
                parts.append(f"[{tname}] {_trim(g.get('summary'), 95)}")
        # 如果全是 reply success，下面 reply_log 会有更细的逐条记录，这里做班次汇总依然很有价值
        title_tasks = " / ".join(task_cn.get(g.get("task") or "", g.get("task") or "") for g in grp)
        add_event(
            side="action",
            time_hm=hm,
            category="shift",
            trigger=trig,
            status=st,
            title=f"{'手动执行' if is_manual else '定时班次'}回执：{title_tasks}",
            detail=f"共 {len(grp)} 项回执" + (f" · shift={tid[:12]}" if not is_manual else ""),
            result="\n".join(parts[:3]) if parts else "无摘要",
            badges=badges[:3],
        )

    # 4. 工作台手动 / 原子指令（inbox.jsonl）
    inbox_rows = _read_jsonl(INBOX_JSONL)
    for it in inbox_rows:
        d_str, hm = _iso_to_date_hm(it.get("at"))
        if d_str != day or not hm:
            continue
        st_raw = it.get("status") or ("done" if it.get("done") else "pending")
        st = "success" if st_raw in ("done", "completed") else ("failed" if st_raw == "failed" else "running")
        title = it.get("display_title") or _trim((it.get("text") or "").splitlines()[0], 46)
        mode_lbl = "本地直跑" if it.get("action_mode") == "script" else ("AI代理" if it.get("action_mode") == "agent" else "工作台指令")
        steps_cnt = len(it.get("steps") or [])
        last_step = ((it.get("steps") or [{}])[-1]).get("text") or ""
        add_event(
            side="action",
            time_hm=hm,
            category="atomic",
            trigger="手动",
            status=st,
            title=f"下发指令：{title}",
            detail=f"{mode_lbl} · 标签：{it.get('tag') or '临时'} · 已记录 {steps_cnt} 步",
            result=_trim(it.get("result") or last_step or "执行中…", 130),
            badges=[mode_lbl, st_raw],
        )

    # 5. 单条真实评论回复动作（reply_log.jsonl）
    reply_logs = _read_jsonl(REPLY_LOG_JSONL)
    replied_authors_today = set()
    for r in reply_logs:
        d_str, hm = _iso_to_date_hm(r.get("at"))
        if d_str != day or not hm:
            continue
        author = r.get("author") or "读者"
        replied_authors_today.add(author)
        add_event(
            side="action",
            time_hm=hm,
            category="reply",
            trigger="手动" if ("纠偏" in str(r.get("source") or "") or "manual" in str(r.get("source") or "").lower()) else "定时",
            status="success" if r.get("result", "success") == "success" else "failed",
            title=f"回复留言：@{author}",
            detail=f"原提问：「{_trim(r.get('comment'), 56)}」",
            result=f"我方回复：「{_trim(r.get('reply'), 88)}」",
            badges=["评论回复", "已送达"],
        )

    # 6. 单条外联留言 & 当日关注回扫动作（outreach.jsonl）
    outreach_rows = _read_jsonl(OUTREACH_JSONL)
    for r in outreach_rows:
        if r.get("result") != "success":
            continue
        d_str, hm = _iso_to_date_hm(r.get("at") or r.get("ts"))
        if d_str == day and hm:
            rid = str(r.get("round_id") or "").upper()
            kind = r.get("kind") or "same_topic"
            kind_lbl = "赞藏回访" if "REVISIT" in rid else ("留言回访" if "VISIT" in rid else ("爆款外联" if kind == "viral" else "同主题外联"))
            author = r.get("author_name") or r.get("author_id") or "博主"
            add_event(
                side="action",
                time_hm=hm,
                category="outreach",
                trigger="手动" if ("REVISIT" in rid or "VISIT" in rid) else "定时",
                status="success",
                title=f"{kind_lbl}：@{author}",
                detail=f"窗口：{r.get('window_tag') or '—'} · 风格：{r.get('style') or 'standard'}",
                result=f"留言：「{_trim(r.get('text'), 60)}」",
                badges=[kind_lbl, f"回扫:{r.get('follow') or 'n/a'}"],
                url=r.get("note_url") or None,
            )
        # 当天完成的关注回扫动作
        fd_str, fhm = _iso_to_date_hm(r.get("follow_at"))
        if r.get("follow") == "done" and fd_str == day and fhm:
            author = r.get("author_name") or r.get("author_id") or "博主"
            add_event(
                side="action",
                time_hm=fhm,
                category="follow",
                trigger="定时",
                status="success",
                title=f"关注回扫：@{author}",
                detail="核验上轮留言仍在 → 进主页点击关注",
                result=_trim(r.get("follow_note") or "已完成关注回扫", 80),
                badges=["关注回扫"],
                url=r.get("note_url") or None,
            )

    # ==========================================================
    # 右侧（signal）：账号实时动态（新增粉丝、赞藏、留言、里程碑）
    # ==========================================================

    # 1. account_live.jsonl 精确 30 分钟采样差分（粉丝 + 赞藏 + 访客）
    al_rows = _read_jsonl(ACCOUNT_LIVE_JSONL)
    prev_point = None
    day_points = []
    for r in al_rows:
        d_str, hm = _iso_to_date_hm(r.get("at"))
        if d_str < day:
            prev_point = r
        elif d_str == day and hm:
            day_points.append((hm, r))

    day_fans_gain = 0
    day_faved_gain = 0
    post0630_fans_gain = 0
    post0630_faved_gain = 0

    for hm, r in day_points:
        if prev_point is not None:
            f_now = r.get("fans")
            f_prev = prev_point.get("fans")
            fav_now = r.get("faved")
            fav_prev = prev_point.get("faved")
            v_now = r.get("visits")
            v_prev = prev_point.get("visits")

            df = (f_now - f_prev) if (f_now is not None and f_prev is not None) else 0
            dfav = (fav_now - fav_prev) if (fav_now is not None and fav_prev is not None) else 0
            dv = (v_now - v_prev) if (v_now is not None and v_prev is not None) else 0

            day_fans_gain += df
            day_faved_gain += dfav
            if _hm_to_min(hm) >= START_MINUTE:
                post0630_fans_gain += df
                post0630_faved_gain += dfav

            if df != 0 or dfav != 0 or dv != 0:
                title_parts = []
                badges = []
                if df > 0:
                    title_parts.append(f"新增粉丝 +{df}")
                    badges.append(f"粉丝 +{df}")
                elif df < 0:
                    title_parts.append(f"粉丝变动 {df}")
                    badges.append(f"粉丝 {df}")
                if dfav > 0:
                    title_parts.append(f"新增点赞/收藏 +{dfav}")
                    badges.append(f"赞藏 +{dfav}")
                elif dfav < 0:
                    title_parts.append(f"赞藏变动 {dfav}")
                    badges.append(f"赞藏 {dfav}")
                if dv != 0:
                    badges.append(f"7日访客 {'+' if dv > 0 else ''}{dv}")
                    if not title_parts:
                        title_parts.append(f"7日主页访客 {'+' if dv > 0 else ''}{dv}")

                cat = "fans" if df > 0 else ("faved" if dfav != 0 else "views")
                st = "highlight" if df > 0 else ("alert" if df < 0 else "success")
                add_event(
                    side="signal",
                    time_hm=hm,
                    category=cat,
                    status=st,
                    title=" · ".join(title_parts),
                    detail=f"账号实时快照：总粉 {f_now}（原 {f_prev}）｜总赞藏 {fav_now}（原 {fav_prev}）｜7日访客 {v_now}",
                    badges=badges,
                    metrics={"df": df, "dfav": dfav, "dv": dv, "fans": f_now, "faved": fav_now},
                )
        prev_point = r

    # 2. 读者新留言/提问（reply_gaps.json 中当天精确时间的提问）
    rg_doc = _read_json(REPLY_GAPS_JSON) or {}
    new_comments_count = 0
    for g in rg_doc.get("gaps") or []:
        d_str, hm = _iso_to_date_hm(g.get("at"))
        if d_str != day or not hm:
            continue
        new_comments_count += 1
        add_event(
            side="signal",
            time_hm=hm,
            category="comment",
            status="alert",
            title=f"新收到有效提问：@{g.get('author') or '读者'}",
            detail=f"「{_trim(g.get('text'), 90)}」",
            result=f"尚未回复（滞留 {g.get('age_hours') or 0}h · 2h SLA）",
            badges=["新留言", "待回复"],
        )

    # 3. 平台新发布落盘 / 系统成就卡（first_comment_gaps.json）
    fg_doc = _read_json(FIRST_COMMENT_GAPS_JSON) or {}
    for g in fg_doc.get("gaps") or []:
        pub = str(g.get("published_at") or g.get("time") or "")
        d_str, hm = _iso_to_date_hm(pub)
        if d_str != day or not hm:
            continue
        title = g.get("title") or ""
        is_ach = any(k in title for k in ("阅读量破", "粉丝破", "成就"))
        add_event(
            side="signal",
            time_hm=hm,
            category="milestone",
            status="highlight" if is_ach else "success",
            title=f"{'🏆 账号成就里程碑' if is_ach else '笔记落地前台'}：《{title}》",
            detail=f"noteId {str(g.get('note_id') or '')[:10]}… · 当前评论数 {g.get('comments_count', 0)}",
            badges=["里程碑" if is_ach else "已上线"],
        )

    # 4. 当日多次 note_views.jsonl 快照差分（如有）
    nv_lines = _read_jsonl(NOTE_VIEWS_JSONL)
    nv_prev = None
    for snap in nv_lines:
        d_str, hm = _iso_to_date_hm(snap.get("at"))
        if d_str < day:
            nv_prev = snap
        elif d_str == day and hm:
            if nv_prev is not None:
                cur_notes = snap.get("notes") or {}
                old_notes = nv_prev.get("notes") or {}
                diffs = []
                for nid, n in cur_notes.items():
                    old_n = old_notes.get(nid)
                    if not old_n:
                        continue
                    dv = (n.get("views") or 0) - (old_n.get("views") or 0)
                    dc = (n.get("collects") or 0) - (old_n.get("collects") or 0)
                    if dv > 0:
                        diffs.append((dv, dc, n.get("title") or nid))
                diffs.sort(reverse=True)
                if diffs:
                    top_txt = "；".join(f"《{t[:16]}》+{v}观" + (f"/+{c}藏" if c > 0 else "") for v, c, t in diffs[:3])
                    add_event(
                        side="signal",
                        time_hm=hm,
                        category="views",
                        status="success",
                        title=f"笔记浏览快照更新：共 {len(diffs)} 篇增长（+{sum(x[0] for x in diffs)} 浏览）",
                        detail=top_txt,
                        badges=["浏览增量"],
                    )
            nv_prev = snap

    # 排序：按分钟升序，同分钟动作在前、动态在后
    events.sort(key=lambda e: (e["minute"], 0 if e["side"] == "action" else 1, e["title"]))

    main_events = [e for e in events if not e["is_early"]]
    early_events = [e for e in events if e["is_early"]]

    # 最近 7 天可切换日期与概览计数
    available_dates = [(moment.date() - timedelta(days=i)).isoformat() for i in range(0, 7)]

    return {
        "date": day,
        "today": today_str,
        "is_today": is_today,
        "now_hm": now_hm,
        "now_minute": now_min,
        "start_hm": "06:30",
        "start_minute": START_MINUTE,
        "available_dates": available_dates,
        "summary": {
            "total_events": len(events),
            "main_count": len(main_events),
            "early_count": len(early_events),
            "actions_total": sum(1 for e in main_events if e["side"] == "action"),
            "actions_scheduled": sum(1 for e in main_events if e["side"] == "action" and e["trigger"] == "定时"),
            "actions_manual": sum(1 for e in main_events if e["side"] == "action" and e["trigger"] == "手动"),
            "actions_success": sum(1 for e in main_events if e["side"] == "action" and e["status"] == "success"),
            "signals_total": sum(1 for e in main_events if e["side"] == "signal"),
            "fans_gain_all_day": day_fans_gain,
            "faved_gain_all_day": day_faved_gain,
            "fans_gain_since_0630": post0630_fans_gain,
            "faved_gain_since_0630": post0630_faved_gain,
            "new_comments": new_comments_count,
            "replied_today": len(replied_authors_today),
        },
        "events": events,
    }


if __name__ == "__main__":
    import sys
    dt = sys.argv[1] if len(sys.argv) > 1 else None
    res = build_timeline(dt)
    print(json.dumps({
        "date": res["date"],
        "summary": res["summary"],
        "sample_main": [
            f"{e['time']} [{e['side']}:{e['trigger'] or e['category']}] {e['title']}"
            for e in res["events"] if not e["is_early"]
        ][:15],
    }, ensure_ascii=False, indent=2))
