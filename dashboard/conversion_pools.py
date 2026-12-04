#!/usr/bin/env python3
"""涨粉北极星拆解 + 三大转粉目标池聚合引擎。

三大转粉目标池：
1. liker_pool（点赞 + 收藏未关注目标池）：
   最高意向转粉人群。聚合：
   - 账号级 7 日 / 全量赞藏流量漏斗
   - 运营秘籍/知识库/回访候选_点赞收藏未关注_*.md 已沉淀名单
   - data/outreach.jsonl 中 REVISIT-* 回访与 dm_thanks 感谢私信记录
   - dashboard/data/conversion_pools.json 中人工/指令更新的状态（converted / contacted / ignored / custom）

2. commenter_pool（留言区人员转粉池）：
   目标：留言的人都要尽量转为粉丝。聚合：
   - dashboard/data/reply_gaps.json（未回复的有效提问，最高优红灯）
   - dashboard/data/reply_log.jsonl（全部 139+ 条回复记录，按留言者去重归并）
   - 运营秘籍/知识库/回访候选_互动过未关注用户_*.md（含已确认粉丝/待回访标记）
   - data/outreach.jsonl 中 VISIT-* 留言回访记录
   - dashboard/data/conversion_pools.json 中的状态流转

3. outreach_pool（双池外联接触目标池）：
   公域拉新目标池。聚合：
   - data/outreach.jsonl 全量双池外联记录（按 author_id / author_name 去重统计独立接触博主）
   - 关注回扫状态（done / pending 24h / expired / skipped）
   - dashboard/data/conversion_pools.json 中的转粉核验状态

铁律：绝不修改现有任何生产台账文件；仅在用户主动标记成员状态或扫描导入时写入独立文件
dashboard/data/conversion_pools.json。
"""
from __future__ import annotations

import glob
import json
import os
import re
import tempfile
import threading
from collections import Counter, defaultdict
from datetime import datetime, timedelta, timezone

import _paths

ROOT = _paths.get_workspace_root()
DASH_DATA = _paths.get_dashboard_data_dir(ROOT)
KB_DIR = os.path.join(ROOT, "运营秘籍", "知识库")
TZ = timezone(timedelta(hours=8))

POOLS_STORE = os.path.join(DASH_DATA, "conversion_pools.json")
ACCOUNT_LIVE_JSON = os.path.join(DASH_DATA, "account_live.json")
ACCOUNT_LIVE_JSONL = os.path.join(DASH_DATA, "account_live.jsonl")
NOTE_VIEWS_JSONL = os.path.join(DASH_DATA, "note_views.jsonl")
OUTREACH_JSONL = os.path.join(ROOT, "data", "outreach.jsonl")
OUTREACH_QUEUE_JSON = os.path.join(ROOT, "data", "outreach_queue.json")
REPLY_GAPS_JSON = os.path.join(DASH_DATA, "reply_gaps.json")
REPLY_LOG_JSONL = os.path.join(DASH_DATA, "reply_log.jsonl")

_store_lock = threading.Lock()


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


def _age_hours(ts: str | None, moment: datetime) -> float | None:
    dt = _parse_iso(ts)
    if not dt:
        return None
    return round((moment - dt).total_seconds() / 3600.0, 1)


def _norm_key(pool: str, user_id: str | None, name: str | None) -> str:
    uid = (user_id or "").strip()
    nm = (name or "").strip()
    if uid and uid not in ("—", "-", "unknown"):
        return f"{pool}:uid:{uid}"
    return f"{pool}:name:{nm}"


def load_store() -> dict:
    doc = _read_json(POOLS_STORE)
    if not isinstance(doc, dict):
        return {"updated_at": None, "overrides": {}, "imported": {"liker": [], "commenter": [], "outreach": []}}
    doc.setdefault("overrides", {})
    doc.setdefault("imported", {"liker": [], "commenter": [], "outreach": []})
    return doc


def save_store(doc: dict) -> None:
    doc["updated_at"] = _now().isoformat(timespec="seconds")
    os.makedirs(DASH_DATA, exist_ok=True)
    with _store_lock:
        fd, tmp = tempfile.mkstemp(dir=DASH_DATA, suffix=".tmp")
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                json.dump(doc, fh, ensure_ascii=False, indent=2)
                fh.write("\n")
            os.replace(tmp, POOLS_STORE)
        finally:
            if os.path.exists(tmp):
                os.unlink(tmp)


def update_member_stage(pool: str, member_key: str, stage: str, note: str = "") -> dict:
    """更新目标池内某位用户的推进状态（例如 converted / contacted / pending / ignored）。"""
    allowed = {"pending", "replied", "contacted", "followed", "converted", "ignored"}
    if stage not in allowed:
        return {"ok": False, "error": f"无效状态 {stage}，允许: {sorted(allowed)}"}
    if not member_key:
        return {"ok": False, "error": "缺少 member_key"}
    doc = load_store()
    doc["overrides"][member_key] = {
        "pool": pool,
        "stage": stage,
        "note": (note or "").strip(),
        "updated_at": _now().isoformat(timespec="seconds"),
    }
    save_store(doc)
    return {"ok": True, "member_key": member_key, "stage": stage}


def add_imported_member(pool: str, name: str, user_id: str = "", signal: str = "", note: str = "") -> dict:
    """手动或由扫描脚本向目标池追加线索成员。"""
    if pool not in ("liker", "commenter", "outreach"):
        return {"ok": False, "error": "pool 必须为 liker / commenter / outreach"}
    if not (name or "").strip():
        return {"ok": False, "error": "昵称不能为空"}
    doc = load_store()
    arr = doc.setdefault("imported", {}).setdefault(pool, [])
    rec = {
        "name": name.strip(),
        "user_id": (user_id or "").strip(),
        "signal": (signal or "").strip() or ("赞+收藏" if pool == "liker" else "留言互动"),
        "note": (note or "").strip(),
        "added_at": _now().isoformat(timespec="seconds"),
    }
    arr.append(rec)
    save_store(doc)
    return {"ok": True, "item": rec}


def _parse_liker_md_files() -> list[dict]:
    """解析 运营秘籍/知识库/回访候选_点赞收藏未关注_*.md 中的真实候选表格。"""
    files = sorted(glob.glob(os.path.join(KB_DIR, "回访候选_点赞收藏未关注_*.md")), reverse=True)
    out = []
    seen = set()
    for path in files:
        fname = os.path.basename(path)
        m_dt = re.search(r"(\d{4}-\d{2}-\d{2})", fname)
        fdate = m_dt.group(1) if m_dt else ""
        for line in _read_text(path).splitlines():
            s = line.strip()
            if not s.startswith("|"):
                continue
            parts = [c.strip() for c in s.strip("|").split("|")]
            if len(parts) < 6 or not parts[0].isdigit():
                continue
            name = parts[1].replace("**", "").strip()
            uid = parts[2].strip("` ").strip()
            behavior = parts[3]
            when = parts[4]
            fan_tag = parts[5]
            k = uid or name
            if not k or k in seen:
                continue
            seen.add(k)
            is_fan = "你的粉丝" in fan_tag or "排除" in (parts[6] if len(parts) > 6 else "")
            both_like_fav = ("赞" in behavior) and ("收藏" in behavior)
            out.append({
                "name": name,
                "user_id": uid,
                "signal": behavior,
                "high_intent": both_like_fav,
                "seen_at": f"{fdate} ({when})" if fdate else when,
                "is_existing_fan": is_fan,
                "source": fname,
            })
    return out


def _parse_commenter_md_files() -> list[dict]:
    """解析 运营秘籍/知识库/回访候选_互动过未关注用户_*.md 中的真实名单。"""
    files = sorted(glob.glob(os.path.join(KB_DIR, "回访候选_互动过未关注用户_*.md")), reverse=True)
    out = []
    seen = set()
    for path in files:
        fname = os.path.basename(path)
        m_dt = re.search(r"(\d{4}-\d{2}-\d{2})", fname)
        fdate = m_dt.group(1) if m_dt else ""
        for line in _read_text(path).splitlines():
            s = line.strip()
            if not s.startswith("|"):
                continue
            parts = [c.strip() for c in s.strip("|").split("|")]
            if len(parts) < 5 or not parts[0].isdigit():
                continue
            name = parts[1].replace("**", "").strip()
            uid = parts[2].strip("` ").strip()
            identity = parts[3]
            route = parts[4]
            if not name or name in seen or uid == "—":
                continue
            # 排除系统号/同行博主
            if any(x in route for x in ("同行博主", "平台系统号", "引流号", "已删除", "非独立")):
                continue
            seen.add(name)
            is_fan = ("你的粉丝" in identity) or ("已是粉丝" in route) or ("互相关注" in identity)
            visited = "已回访" in route
            no_posts = "0 篇笔记" in route
            out.append({
                "name": name,
                "user_id": uid,
                "identity": identity,
                "route": route,
                "is_existing_fan": is_fan,
                "visited": visited,
                "no_posts": no_posts,
                "seen_at": fdate,
                "source": fname,
            })
    return out


def build_conversion_pools() -> dict:
    moment = _now()
    today_str = moment.strftime("%Y-%m-%d")
    store = load_store()
    overrides = store.get("overrides") or {}
    imported = store.get("imported") or {}

    live = _read_json(ACCOUNT_LIVE_JSON) or {}
    nv_lines = _read_jsonl(NOTE_VIEWS_JSONL)
    nv_latest = (nv_lines[-1].get("notes") or {}) if nv_lines else {}
    outreach_rows = _read_jsonl(OUTREACH_JSONL)
    reply_logs = _read_jsonl(REPLY_LOG_JSONL)
    reply_gaps_doc = _read_json(REPLY_GAPS_JSON) or {}
    queue_raw = _read_json(OUTREACH_QUEUE_JSON) or []
    queue_items = queue_raw if isinstance(queue_raw, list) else (queue_raw.get("items") or [])

    # ====== 0. 涨粉北极星核心漏斗拆解 ======
    p_exp = live.get("period_exposure") or 0
    p_views = live.get("period_views") or 0
    p_likes = live.get("period_likes") or 0
    p_collects = live.get("period_collects") or 0
    p_comments = live.get("period_comments") or 0
    p_shares = live.get("period_shares") or 0
    p_visits = live.get("period_profile_visits") or 0
    p_follows = live.get("period_follows") or 0
    p_lost = live.get("period_follows_lost") or 0
    p_net_follows = live.get("period_net_follows") or 0
    followers_total = live.get("followers_total") or 0
    faved_total = live.get("faved_total") or 0

    all_views = sum((n.get("views") or 0) for n in nv_latest.values())
    all_likes = sum((n.get("likes") or 0) for n in nv_latest.values())
    all_collects = sum((n.get("collects") or 0) for n in nv_latest.values())
    all_comments = sum((n.get("comments") or 0) for n in nv_latest.values())

    like_fav_7d = p_likes + p_collects
    interact_7d = like_fav_7d + p_comments + p_shares
    follow_from_interact_pct = round(p_follows / interact_7d * 100, 1) if interact_7d else None
    follow_from_like_fav_pct = round(p_follows / like_fav_7d * 100, 1) if like_fav_7d else None
    follow_from_visits_pct = round(p_follows / p_visits * 100, 1) if p_visits else None
    interact_rate_7d = round(interact_7d / p_views * 100, 2) if p_views else None

    north_star = {
        "followers_total": followers_total,
        "goal_fans": 500,
        "gap_fans": max(0, 500 - followers_total),
        "period": f"{live.get('period_start') or '—'} ~ {live.get('period_end') or '—'}",
        "seven_day": {
            "exposure": p_exp,
            "views": p_views,
            "likes": p_likes,
            "collects": p_collects,
            "like_plus_collect": like_fav_7d,
            "comments": p_comments,
            "shares": p_shares,
            "total_interactions": interact_7d,
            "profile_visits": p_visits,
            "new_follows": p_follows,
            "lost_follows": p_lost,
            "net_follows": p_net_follows,
            "interact_rate_pct": interact_rate_7d,
            "follow_from_like_fav_pct": follow_from_like_fav_pct,
            "follow_from_interact_pct": follow_from_interact_pct,
            "follow_from_visits_pct": follow_from_visits_pct,
        },
        "all_time": {
            "notes": len(nv_latest),
            "views": all_views,
            "likes": all_likes,
            "collects": all_collects,
            "like_plus_collect": all_likes + all_collects,
            "comments": all_comments,
            "faved_total": faved_total,
            "followers_total": followers_total,
            "all_time_follow_per_like_fav_pct": round(followers_total / max(1, all_likes + all_collects) * 100, 1),
        },
    }

    # 预先把 outreach.jsonl 按类别归类
    revisit_records: dict[str, dict] = {}
    visit_records: dict[str, dict] = {}
    dm_thanks_records: dict[str, dict] = {}
    outreach_by_author: dict[str, dict] = {}

    for r in outreach_rows:
        if r.get("result") != "success":
            continue
        rid = str(r.get("round_id") or "").upper()
        uid = (r.get("author_id") or "").strip()
        name = (r.get("author_name") or "").strip() or uid
        kind = r.get("kind") or "same_topic"
        at_str = r.get("at") or r.get("ts") or ""

        if kind == "dm_thanks":
            dm_thanks_records[uid or name] = r
        elif "REVISIT" in rid:
            revisit_records[uid or name] = r
        elif "VISIT" in rid:
            visit_records[uid or name] = r

        # 双池外联独立接触人（所有成功外联触达均归并，区分来源）
        if kind in ("same_topic", "viral"):
            ak = uid or name
            cur = outreach_by_author.get(ak)
            age_h = _age_hours(at_str, moment)
            is_7d = (age_h is not None and age_h <= 168)
            f_state = r.get("follow") or "n/a"
            if not cur:
                outreach_by_author[ak] = {
                    "member_key": _norm_key("outreach", uid, name),
                    "user_id": uid,
                    "name": name,
                    "kind": kind,
                    "touch_count": 1,
                    "last_at": at_str,
                    "age_hours": age_h,
                    "in_7d": is_7d,
                    "window_tag": r.get("window_tag") or "—",
                    "follow_state": f_state,
                    "is_revisit": ("REVISIT" in rid or "VISIT" in rid),
                    "last_text": r.get("text") or "",
                    "note_url": r.get("note_url") or "",
                    "profile_url": f"https://www.xiaohongshu.com/user/profile/{uid}" if uid and not uid.startswith("sns_") else "",
                }
            else:
                cur["touch_count"] += 1
                if at_str >= (cur["last_at"] or ""):
                    cur["last_at"] = at_str
                    cur["age_hours"] = age_h
                    cur["last_text"] = r.get("text") or cur["last_text"]
                    cur["note_url"] = r.get("note_url") or cur["note_url"]
                    if f_state not in (None, "n/a"):
                        cur["follow_state"] = f_state
                if is_7d:
                    cur["in_7d"] = True

    # ====== 1. 目标池 ①：点赞 + 收藏未关注池 ======
    liker_members_map: dict[str, dict] = {}

    def upsert_liker(name: str, uid: str, signal: str, high_intent: bool, seen_at: str,
                     default_stage: str, note: str, source: str, note_url: str = ""):
        mk = _norm_key("liker", uid, name)
        cur = liker_members_map.get(mk)
        if not cur:
            liker_members_map[mk] = {
                "member_key": mk,
                "user_id": uid,
                "name": name,
                "signal": signal,
                "high_intent": high_intent,
                "seen_at": seen_at,
                "stage": default_stage,
                "note": note,
                "source": source,
                "note_url": note_url,
                "profile_url": f"https://www.xiaohongshu.com/user/profile/{uid}" if uid else "",
            }
        else:
            # 进度只往前进（converted > contacted > pending）
            rank = {"ignored": 0, "pending": 1, "contacted": 2, "followed": 3, "converted": 4}
            if rank.get(default_stage, 0) > rank.get(cur["stage"], 0):
                cur["stage"] = default_stage
            if high_intent:
                cur["high_intent"] = True
            if note and note not in cur["note"]:
                cur["note"] = (cur["note"] + " · " + note).strip(" ·")
            if note_url and not cur["note_url"]:
                cur["note_url"] = note_url

    # 1a. 从回访 md 清单加载
    for m in _parse_liker_md_files():
        uid = m["user_id"]
        name = m["name"]
        rev = revisit_records.get(uid) or revisit_records.get(name)
        dm = dm_thanks_records.get(uid) or dm_thanks_records.get(name)
        if m["is_existing_fan"]:
            stage = "converted"
            note = "通知页已标「你的粉丝」"
        elif rev or dm:
            stage = "contacted"
            note = f"已回访触达（{((rev or dm).get('at') or '')[:10]}）"
        else:
            stage = "pending"
            note = "高意向赞+收藏未关注，待主页核验并真诚回访" if m["high_intent"] else "赞/收藏未关注，待主页核验"
        upsert_liker(name, uid, m["signal"], m["high_intent"], m["seen_at"], stage, note, m["source"],
                     (rev or {}).get("note_url") or "")

    # 1b. 从 outreach.jsonl 的 REVISIT-* 与 dm_thanks 加载（历史实操过的赞藏回访对象）
    for k, r in list(revisit_records.items()) + list(dm_thanks_records.items()):
        uid = (r.get("author_id") or "").strip()
        name = (r.get("author_name") or "").strip() or uid
        is_dm = r.get("kind") == "dm_thanks"
        f_done = r.get("follow") == "done"
        stage = "followed" if f_done else "contacted"
        signal = "点赞感谢私信" if is_dm else "赞/收藏回访"
        note = f"已{'私信感谢' if is_dm else '回访留言'}：「{(r.get('text') or '')[:24]}」" + (" · 已关注" if f_done else "")
        upsert_liker(name, uid, signal, is_dm, (r.get("at") or "")[:16], stage, note, "outreach.jsonl",
                     r.get("note_url") or "")

    # 1c. 从用户/扫描导入列表加载
    for m in (imported.get("liker") or []):
        upsert_liker(m.get("name", ""), m.get("user_id", ""), m.get("signal", "赞+收藏"),
                     ("赞" in m.get("signal", "") and "收藏" in m.get("signal", "")),
                     (m.get("added_at") or "")[:16], "pending", m.get("note", ""), "工作台录入")

    # 1d. 应用人工状态覆盖
    liker_list = []
    for mk, item in liker_members_map.items():
        ov = overrides.get(mk)
        if ov:
            item["stage"] = ov.get("stage", item["stage"])
            if ov.get("note"):
                item["note"] = ov["note"]
            item["updated_at"] = ov.get("updated_at")
        liker_list.append(item)

    stage_sort = {"pending": 0, "contacted": 1, "followed": 2, "converted": 3, "ignored": 4}
    liker_list.sort(key=lambda x: (stage_sort.get(x["stage"], 9), 0 if x["high_intent"] else 1, x["name"]))
    liker_counts = Counter(x["stage"] for x in liker_list)
    liker_active_total = len(liker_list) - liker_counts["ignored"]
    liker_progressed = liker_counts["contacted"] + liker_counts["followed"] + liker_counts["converted"]
    liker_pool = {
        "name": "点赞+收藏未关注目标池",
        "goal": "把高意向赞藏人群通过真诚回访转化为粉丝",
        "seven_day_signals": like_fav_7d,
        "seven_day_likes": p_likes,
        "seven_day_collects": p_collects,
        "all_time_signals": all_likes + all_collects,
        "tracked_total": liker_active_total,
        "counts": {
            "pending": liker_counts["pending"],
            "contacted": liker_counts["contacted"],
            "followed": liker_counts["followed"],
            "converted": liker_counts["converted"],
            "ignored": liker_counts["ignored"],
            "high_intent_pending": sum(1 for x in liker_list if x["stage"] == "pending" and x["high_intent"]),
        },
        "touch_rate_pct": round(liker_progressed / liker_active_total * 100, 1) if liker_active_total else 0,
        "convert_rate_pct": round(liker_counts["converted"] / liker_active_total * 100, 1) if liker_active_total else 0,
        "members": liker_list,
    }

    # ====== 2. 目标池 ②：留言区人员转粉池 ======
    commenter_map: dict[str, dict] = {}

    def upsert_commenter(name: str, uid: str, comment: str, replied: bool, last_at: str,
                         note_id: str = "", default_stage: str = "pending", note: str = "",
                         age_h: float | None = None, overdue: bool = False):
        # 优先按昵称去重（reply_log 里多数以 author 昵称为主键，md 清单有 uid）
        mk = None
        for existing_k, existing_v in commenter_map.items():
            if (uid and existing_v.get("user_id") == uid) or (name and existing_v.get("name") == name):
                mk = existing_k
                break
        if mk is None:
            mk = _norm_key("commenter", uid, name)

        cur = commenter_map.get(mk)
        if not cur:
            commenter_map[mk] = {
                "member_key": mk,
                "user_id": uid,
                "name": name,
                "comment_count": 1,
                "last_comment": comment,
                "replied": replied,
                "unreplied_gap": (not replied),
                "overdue": overdue,
                "age_hours": age_h,
                "last_at": last_at,
                "note_id": note_id,
                "stage": default_stage,
                "note": note,
                "profile_url": f"https://www.xiaohongshu.com/user/profile/{uid}" if uid else "",
            }
        else:
            cur["comment_count"] += 1
            if uid and not cur["user_id"]:
                cur["user_id"] = uid
                cur["profile_url"] = f"https://www.xiaohongshu.com/user/profile/{uid}"
            if last_at and last_at >= (cur["last_at"] or ""):
                cur["last_at"] = last_at
                if comment:
                    cur["last_comment"] = comment
                if note_id:
                    cur["note_id"] = note_id
            if not replied:
                cur["unreplied_gap"] = True
                cur["overdue"] = cur["overdue"] or overdue
                cur["age_hours"] = age_h
                cur["stage"] = "pending"
            else:
                cur["replied"] = True
            rank = {"ignored": 0, "pending": 1, "replied": 2, "contacted": 3, "converted": 4}
            if not cur["unreplied_gap"] and rank.get(default_stage, 0) > rank.get(cur["stage"], 0):
                cur["stage"] = default_stage
            if note and note not in cur["note"]:
                cur["note"] = (cur["note"] + " · " + note).strip(" ·")

    # 2a. 从 reply_log.jsonl 聚合所有历史留言区提问/互动者
    own_name = ""
    try:
        import yaml as _yaml
        cfg_p = os.path.join(ROOT, "xiaohongshu-ops.yaml")
        if os.path.isfile(cfg_p):
            with open(cfg_p, encoding="utf-8") as _fh:
                own_name = ((_yaml.safe_load(_fh) or {}).get("account") or {}).get("name") or ""
    except Exception:
        own_name = ""
    for r in reply_logs:
        author = (r.get("author") or "").strip()
        if not author or author == "—" or "作者本人" in author or (own_name and (author == own_name or own_name in author)):
            continue
        vis = visit_records.get(author)
        stage = "contacted" if vis else "replied"
        note = "已回复 + 已主页回访" if vis else "已回复，待核验是否已关注或主页回访转粉"
        upsert_commenter(
            name=author,
            uid="",
            comment=r.get("comment") or "",
            replied=True,
            last_at=(r.get("at") or "")[:16],
            note_id=r.get("note_id") or "",
            default_stage=stage,
            note=note,
        )

    # 2b. 合并回访候选_互动过未关注用户_*.md（补充 uid / 已粉状态 / 回访状态）
    for m in _parse_commenter_md_files():
        if m["is_existing_fan"]:
            st = "converted"
            nt = "通知页已确认「你的粉丝」"
        elif m["visited"]:
            st = "contacted"
            nt = "已完成主页真诚回访"
        elif m["no_posts"]:
            st = "replied"
            nt = "主页 0 篇笔记，仅靠评论区高质量答复转粉"
        else:
            st = "replied"
            nt = m["route"]
        upsert_commenter(
            name=m["name"],
            uid=m["user_id"],
            comment=m["route"],
            replied=True,
            last_at=m["seen_at"],
            default_stage=st,
            note=nt,
        )

    # 2c. 叠加实时未回复有效提问（最高优红灯）
    for g in (reply_gaps_doc.get("gaps") or []):
        author = (g.get("author") or "").strip()
        if not author:
            continue
        upsert_commenter(
            name=author,
            uid="",
            comment=g.get("text") or "",
            replied=False,
            last_at=(g.get("at") or "")[:16],
            default_stage="pending",
            note=f"有效提问待回复（{g.get('time_raw') or ''}，需给电话+可照念话术）",
            age_h=g.get("age_hours"),
            overdue=bool(g.get("overdue")),
        )

    # 2d. 应用人工状态覆盖与导入
    for m in (imported.get("commenter") or []):
        upsert_commenter(m.get("name", ""), m.get("user_id", ""), m.get("signal", ""), True,
                         (m.get("added_at") or "")[:16], default_stage="replied", note=m.get("note", ""))

    commenter_list = []
    for mk, item in commenter_map.items():
        ov = overrides.get(mk)
        if ov:
            item["stage"] = ov.get("stage", item["stage"])
            if ov.get("note"):
                item["note"] = ov["note"]
            if item["stage"] in ("replied", "contacted", "converted", "ignored"):
                item["unreplied_gap"] = False
            item["updated_at"] = ov.get("updated_at")
        item["high_intent"] = bool((item.get("comment_count") or 0) >= 2)
        commenter_list.append(item)

    c_sort = {"pending": 0, "replied": 1, "contacted": 2, "converted": 3, "ignored": 4}
    # 排序：未回复红灯最前 → 反复提问铁杆准粉(>=2次)置顶 → 最近互动时间倒序
    commenter_list.sort(key=lambda x: x["last_at"] or "", reverse=True)
    commenter_list.sort(key=lambda x: (
        c_sort.get(x["stage"], 9),
        0 if x.get("overdue") else 1,
        0 if x.get("high_intent") else 1,
        -(x.get("comment_count") or 0),
    ))

    c_counts = Counter(x["stage"] for x in commenter_list)
    c_active_total = len(commenter_list) - c_counts["ignored"]
    c_replied_or_more = c_counts["replied"] + c_counts["contacted"] + c_counts["converted"]
    c_deep_touched = c_counts["contacted"] + c_counts["converted"]
    c_repeat_pending = sum(1 for x in commenter_list if x.get("high_intent") and x["stage"] in ("pending", "replied"))
    commenter_pool = {
        "name": "留言区人员转粉池",
        "goal": "所有留言互动用户：100% 三件套高实操回复 → 反复提问铁杆准粉优先主页回访 → 转为粉丝",
        "seven_day_comments": p_comments,
        "all_time_comments": all_comments,
        "tracked_total": c_active_total,
        "counts": {
            "pending": c_counts["pending"],          # 未回复提问（最高优）
            "replied": c_counts["replied"],          # 已回复，待主页回访/核验转粉
            "contacted": c_counts["contacted"],      # 已回访触达
            "converted": c_counts["converted"],      # 已确认转粉
            "ignored": c_counts["ignored"],
            "repeat_high_intent": c_repeat_pending,  # 反复追问 >=2 次待推进铁杆准粉
        },
        "reply_coverage_pct": round(c_replied_or_more / c_active_total * 100, 1) if c_active_total else 0,
        "deep_touch_pct": round(c_deep_touched / c_active_total * 100, 1) if c_active_total else 0,
        "convert_rate_pct": round(c_counts["converted"] / c_active_total * 100, 1) if c_active_total else 0,
        "members": commenter_list,
    }

    # ====== 3. 目标池 ③：双池外联接触目标池 ======
    outreach_list = []
    for ak, item in outreach_by_author.items():
        mk = item["member_key"]
        f_st = item["follow_state"]
        # 默认阶段映射
        if f_st == "done":
            stage = "followed"
        elif f_st == "pending" and (item["age_hours"] is not None and item["age_hours"] <= 24):
            stage = "pending"   # 24h 内待回扫关注
        else:
            stage = "contacted"  # 已完成留言接触
        item["stage"] = stage

        ov = overrides.get(mk)
        if ov:
            item["stage"] = ov.get("stage", item["stage"])
            if ov.get("note"):
                item["override_note"] = ov["note"]
            item["updated_at"] = ov.get("updated_at")
        outreach_list.append(item)

    outreach_list.sort(key=lambda x: (0 if x["stage"] == "pending" else (1 if x["in_7d"] else 2), x["last_at"] or ""), reverse=False)
    # 近期触达按时间倒序
    outreach_list.sort(key=lambda x: x["last_at"] or "", reverse=True)
    # 把 24h 待回扫置顶
    outreach_list.sort(key=lambda x: 0 if x["stage"] == "pending" else 1)

    o_counts = Counter(x["stage"] for x in outreach_list)
    o_total = len(outreach_list) - o_counts["ignored"]
    o_7d_unique = sum(1 for x in outreach_list if x["in_7d"])
    o_same_unique = sum(1 for x in outreach_list if x["kind"] == "same_topic")
    o_viral_unique = sum(1 for x in outreach_list if x["kind"] == "viral")
    o_followed = o_counts["followed"] + o_counts["converted"]
    o_queue_viral = sum(1 for q in queue_items if isinstance(q, dict) and q.get("kind") == "viral")
    o_queue_same = sum(1 for q in queue_items if isinstance(q, dict) and q.get("kind") == "same_topic")

    outreach_pool = {
        "name": "双池外联接触目标池",
        "goal": "同主题 + 爆款双池接触公域博主 → 24h 关注回扫 → 引流主页转粉",
        "tracked_total": o_total,
        "unique_7d": o_7d_unique,
        "unique_same_topic": o_same_unique,
        "unique_viral": o_viral_unique,
        "viral_unique_pct": round(o_viral_unique / max(1, o_same_unique + o_viral_unique) * 100, 1),
        "queue_total": len(queue_items),
        "queue_same_topic": o_queue_same,
        "queue_viral": o_queue_viral,
        "counts": {
            "pending": o_counts["pending"],        # 24h 内待回扫关注
            "contacted": o_counts["contacted"],    # 已留言接触
            "followed": o_counts["followed"],      # 已回扫关注
            "converted": o_counts["converted"],    # 已确认回关/转粉
            "ignored": o_counts["ignored"],
        },
        "follow_rate_pct": round(o_followed / o_total * 100, 1) if o_total else 0,
        "convert_rate_pct": round(o_counts["converted"] / o_total * 100, 1) if o_total else 0,
        "members": outreach_list[:120],
    }

    return {
        "generated_at": moment.isoformat(timespec="seconds"),
        "store_updated_at": store.get("updated_at"),
        "north_star": north_star,
        "pools": {
            "liker": liker_pool,
            "commenter": commenter_pool,
            "outreach": outreach_pool,
        },
        "summary": {
            "total_tracked_people": liker_active_total + c_active_total + o_total,
            "total_converted": liker_counts["converted"] + c_counts["converted"] + o_counts["converted"],
            "urgent_actions": (
                c_counts["pending"]
                + liker_counts["pending"]
                + o_counts["pending"]
            ),
        },
    }


if __name__ == "__main__":
    res = build_conversion_pools()
    print(json.dumps({
        "north_star": res["north_star"],
        "summary": res["summary"],
        "liker": {k: v for k, v in res["pools"]["liker"].items() if k != "members"},
        "commenter": {k: v for k, v in res["pools"]["commenter"].items() if k != "members"},
        "outreach": {k: v for k, v in res["pools"]["outreach"].items() if k != "members"},
    }, ensure_ascii=False, indent=2))
