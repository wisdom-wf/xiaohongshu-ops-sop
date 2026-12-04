#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""内容生成与选题库引擎（Content Studio）。

打通「灵感脑暴 / 双池外联同行爆款参考 / 评论区原生痛点 → 选题库多维管理 → 一键发起制作 → 实时质检状态 & 发布排期联动」。

数据源（均只读现有台账，仅用户主动建题/改题/缓存质检结果时写入独立文件 dashboard/data/topics.json）：
  1. dashboard/data/topics.json            — 选题库主存储（手工立题 / AI 脑暴入库 / 爆款转选题 / 覆盖状态 / 质检缓存）
  2. 运营秘籍/知识库/选题策划_*.md         — 自动发现近期选题策划文档中的结构化候选选题
  3. exec_schedule (data/exec_schedule.json 或 运营秘籍/知识库/exec_schedule_2026-11.json)
                                           — 排期表（同步排期日期、发布状态、已绑定发布包、支柱）
  4. publish/*                             — 实时探测各发布包文件就绪度与 visual-review.json（V01-V10）
  5. dashboard/data/platform_schedules.jsonl & profile_notes.json
                                           — 平台定时挂载与前台已发布证据
  6. dashboard/data/inbox.jsonl            — 实时识别正在运行/刚完成的「一键制作」与「脑暴」任务
  7. data/outreach_queue.json & data/outreach.jsonl
                                           — 双池外联检索到的同行爆款与同主题参考库
  8. dashboard/data/reply_gaps.json & reply_log.jsonl
                                           — 评论区真实读者提问痛点灵感
"""
from __future__ import annotations

import glob
import hashlib
import json
import os
import re
import tempfile
import threading
from collections import Counter
from datetime import datetime, timedelta, timezone

import yaml

try:
    import _paths  # type: ignore
    ROOT = _paths.get_workspace_root()
    DASH_DATA = _paths.get_dashboard_data_dir(ROOT)
except Exception:
    ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    DASH_DATA = os.path.join(ROOT, "dashboard", "data")

TZ = timezone(timedelta(hours=8))

TOPICS_STORE = os.path.join(DASH_DATA, "topics.json")
CONFIG_PATH = os.path.join(ROOT, "xiaohongshu-ops.yaml")
EXEC_SCHED_PATH = (
    os.path.join(ROOT, "data", "exec_schedule.json")
    if os.path.isfile(os.path.join(ROOT, "data", "exec_schedule.json"))
    else os.path.join(ROOT, "运营秘籍", "知识库", "exec_schedule_2026-11.json")
)
KB_DIR = (
    os.path.join(ROOT, "运营秘籍", "知识库")
    if os.path.isdir(os.path.join(ROOT, "运营秘籍", "知识库"))
    else os.path.join(ROOT, "data", "reports")
)
PLATFORM_SCHED_PATH = os.path.join(DASH_DATA, "platform_schedules.jsonl")
PROFILE_NOTES_JSON = os.path.join(DASH_DATA, "profile_notes.json")
INBOX_JSONL = os.path.join(DASH_DATA, "inbox.jsonl")
OUTREACH_QUEUE_JSON = os.path.join(ROOT, "data", "outreach_queue.json")
OUTREACH_JSONL = os.path.join(ROOT, "data", "outreach.jsonl")
REPLY_GAPS_JSON = os.path.join(DASH_DATA, "reply_gaps.json")
REPLY_LOG_JSONL = os.path.join(DASH_DATA, "reply_log.jsonl")
PUBLISH_DIR = os.path.join(ROOT, "publish")

VALID_STAGES = ("idea", "approved", "producing", "ready", "scheduled", "published", "archived")
VALID_KINDS = ("image", "video")
VALID_PRIORITIES = ("high", "normal", "low")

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
                    out.append(json.loads(s))
                except json.JSONDecodeError:
                    continue
    except Exception:
        return []
    return out


def _read_yaml(path: str) -> dict:
    try:
        with open(path, encoding="utf-8") as fh:
            return yaml.safe_load(fh) or {}
    except Exception:
        return {}


def _norm_title(t: str | None) -> str:
    if not t:
        return ""
    return re.sub(r"[\s《》「」【】\[\]()（）·•,，.。!！?？:：\"'“”‘’\-—_]+", "", str(t)).lower()


def _short_id(prefix: str, seed: str) -> str:
    h = hashlib.md5(seed.encode("utf-8")).hexdigest()[:10]
    return f"{prefix}_{h}"


# ===== 持久化存储（dashboard/data/topics.json） =====

def load_store() -> dict:
    raw = _read_json(TOPICS_STORE)
    if not isinstance(raw, dict):
        return {"updated_at": None, "topics": [], "overrides": {}, "qc_cache": {}}
    raw.setdefault("topics", [])
    raw.setdefault("overrides", {})
    raw.setdefault("qc_cache", {})
    return raw


def save_store(store: dict) -> None:
    os.makedirs(DASH_DATA, exist_ok=True)
    store["updated_at"] = _now().isoformat(timespec="seconds")
    fd, tmp = tempfile.mkstemp(prefix=".topics.", dir=DASH_DATA)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(store, fh, ensure_ascii=False, indent=2)
        os.replace(tmp, TOPICS_STORE)
    except Exception:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def create_topic(payload: dict) -> dict:
    """新增一条选题到 dashboard/data/topics.json。"""
    title = (payload.get("title") or "").strip()
    if not title:
        return {"ok": False, "error": "选题标题不能为空"}
    kind = (payload.get("kind") or "image").strip().lower()
    if kind not in VALID_KINDS:
        kind = "image"
    stage = (payload.get("stage") or "idea").strip().lower()
    if stage not in VALID_STAGES:
        stage = "idea"
    priority = (payload.get("priority") or "normal").strip().lower()
    if priority not in VALID_PRIORITIES:
        priority = "normal"

    now_iso = _now().isoformat(timespec="seconds")
    tid = (payload.get("id") or "").strip() or ("tp_" + _now().strftime("%Y%m%d%H%M%S%f")[:17])
    item = {
        "id": tid,
        "title": title,
        "alt_title": (payload.get("alt_title") or "").strip(),
        "kind": kind,
        "pillar": (payload.get("pillar") or "").strip(),
        "scene": (payload.get("scene") or "").strip(),
        "audience": (payload.get("audience") or "").strip(),
        "hook": (payload.get("hook") or "").strip(),
        "promise": (payload.get("promise") or "").strip(),
        "source_type": (payload.get("source_type") or "manual").strip(),
        "source_ref": (payload.get("source_ref") or "").strip(),
        "source_url": (payload.get("source_url") or "").strip(),
        "stage": stage,
        "priority": priority,
        "scheduled_date": (payload.get("scheduled_date") or "").strip(),
        "scheduled_time": (payload.get("scheduled_time") or "").strip(),
        "package": (payload.get("package") or "").strip(),
        "note": (payload.get("note") or "").strip(),
        "created_at": now_iso,
        "updated_at": now_iso,
    }
    with _store_lock:
        store = load_store()
        # 若同 ID 已存在则更新
        topics = store.get("topics") or []
        replaced = False
        for i, old in enumerate(topics):
            if old.get("id") == tid:
                topics[i] = {**old, **item, "created_at": old.get("created_at") or now_iso}
                replaced = True
                break
        if not replaced:
            topics.insert(0, item)
        store["topics"] = topics
        save_store(store)
    return {"ok": True, "topic": item, "replaced": replaced}


def update_topic(topic_id: str, patch: dict) -> dict:
    """更新选题字段（支持自定义选题直接改、也支持对排期/文档自动导入的选题做覆盖持久化）。"""
    tid = (topic_id or "").strip()
    if not tid:
        return {"ok": False, "error": "缺少 topic_id"}
    allowed = {
        "title", "alt_title", "kind", "pillar", "scene", "audience",
        "hook", "promise", "source_type", "source_ref", "source_url",
        "stage", "priority", "scheduled_date", "scheduled_time",
        "package", "note", "active_task_id", "note_id", "publish_queued",
    }
    clean = {}
    for k, v in (patch or {}).items():
        if k not in allowed:
            continue
        if k == "stage" and v not in VALID_STAGES:
            return {"ok": False, "error": f"无效状态: {v}"}
        if k == "kind" and v not in VALID_KINDS:
            return {"ok": False, "error": f"无效类型: {v}"}
        if k == "priority" and v not in VALID_PRIORITIES:
            return {"ok": False, "error": f"无效优先级: {v}"}
        clean[k] = v.strip() if isinstance(v, str) else v

    if not clean:
        return {"ok": False, "error": "没有可更新的字段"}

    now_iso = _now().isoformat(timespec="seconds")
    with _store_lock:
        store = load_store()
        found_custom = False
        for t in store.get("topics") or []:
            if t.get("id") == tid:
                t.update(clean)
                t["updated_at"] = now_iso
                found_custom = True
                break
        if not found_custom:
            ov = store.setdefault("overrides", {}).get(tid) or {}
            ov.update(clean)
            ov["updated_at"] = now_iso
            store["overrides"][tid] = ov
        save_store(store)
    return {"ok": True, "id": tid, "updated": clean}


def delete_topic(topic_id: str) -> dict:
    """删除自定义选题；若为外部自动发现选题则标记为 archived。"""
    tid = (topic_id or "").strip()
    if not tid:
        return {"ok": False, "error": "缺少 topic_id"}
    with _store_lock:
        store = load_store()
        before = len(store.get("topics") or [])
        store["topics"] = [t for t in (store.get("topics") or []) if t.get("id") != tid]
        if len(store["topics"]) < before:
            save_store(store)
            return {"ok": True, "id": tid, "action": "deleted"}
        ov = store.setdefault("overrides", {}).get(tid) or {}
        ov["stage"] = "archived"
        ov["updated_at"] = _now().isoformat(timespec="seconds")
        store["overrides"][tid] = ov
        save_store(store)
    return {"ok": True, "id": tid, "action": "archived"}


def save_qc_cache(package_rel: str, result: dict) -> None:
    """缓存 check_publish_package.py 实时质检结果，供选题库秒级展示。"""
    pkg = (package_rel or "").strip().strip("/")
    if not pkg:
        return
    with _store_lock:
        store = load_store()
        qc = store.setdefault("qc_cache", {})
        qc[pkg] = {
            **result,
            "checked_at": _now().isoformat(timespec="seconds"),
        }
        save_store(store)


# ===== 实时探测发布包 & 质检状态 =====

def _probe_package_qc(pkg_rel: str | None, kind: str, qc_cache: dict) -> dict:
    """实时探测单个发布包的文件完整度、visual-review.json 与最近一次机器质检结果。"""
    if not pkg_rel:
        return {
            "has_package": False,
            "qc_status": "none",
            "qc_label": "未建包",
            "qc_detail": "尚未生成发布包目录",
            "v_passed": 0,
            "v_total": 10,
            "ready": False,
            "image_count": 0,
            "has_video": False,
            "has_270": False,
            "has_contact": False,
            "checker_ok": None,
            "checker_errors": 0,
            "checker_warnings": 0,
            "checked_at": None,
        }

    norm_rel = pkg_rel.strip().strip("/")
    full = os.path.join(ROOT, norm_rel) if not os.path.isabs(norm_rel) else norm_rel
    if not os.path.isdir(full):
        return {
            "has_package": False,
            "qc_status": "fail",
            "qc_label": "目录缺失",
            "qc_detail": f"未找到目录 {norm_rel}",
            "v_passed": 0,
            "v_total": 10,
            "ready": False,
            "image_count": 0,
            "has_video": False,
            "has_270": False,
            "has_contact": False,
            "checker_ok": False,
            "checker_errors": 1,
            "checker_warnings": 0,
            "checked_at": None,
        }

    files = sorted(os.listdir(full))
    has_title = "title.txt" in files
    has_body = "body.txt" in files
    imgs = [
        f for f in files
        if f.lower().endswith((".png", ".jpg", ".jpeg", ".webp"))
        and not any(k in f.lower() for k in ("270", "contact", "sheet", "thumb", "preview"))
    ]
    mp4s = [f for f in files if f.lower().endswith(".mp4")]
    has_270 = any("270" in f.lower() and f.lower().endswith((".png", ".jpg", ".jpeg", ".webp")) for f in files)
    has_contact = any(("contact" in f.lower() or "sheet" in f.lower()) and f.lower().endswith((".png", ".jpg", ".jpeg", ".webp")) for f in files)

    vr = _read_json(os.path.join(full, "visual-review.json")) or {}
    decision = (vr.get("decision") or "").lower()
    checks = vr.get("checks") or {}
    v_passed = 0
    v_failed = 0
    if isinstance(checks, dict):
        for k, v in checks.items():
            if not str(k).upper().startswith("V"):
                continue
            val = v.get("status") if isinstance(v, dict) else v
            if str(val).lower() in ("pass", "ok", "true"):
                v_passed += 1
            elif str(val).lower() in ("fail", "error", "false"):
                v_failed += 1
    elif isinstance(checks, list):
        for item in checks:
            if isinstance(item, dict):
                st = str(item.get("status") or item.get("result") or "").lower()
                if st in ("pass", "ok", "true"):
                    v_passed += 1
                elif st in ("fail", "error", "false"):
                    v_failed += 1

    cached = qc_cache.get(norm_rel) or {}
    checker_ok = cached.get("ok")
    checker_errors = len(cached.get("errors") or []) if isinstance(cached.get("errors"), list) else int(cached.get("errors") or 0)
    checker_warnings = len(cached.get("warnings") or []) if isinstance(cached.get("warnings"), list) else int(cached.get("warnings") or 0)

    issues = []
    if not has_title:
        issues.append("缺title.txt")
    if not has_body:
        issues.append("缺body.txt")
    if kind == "video":
        if not mp4s:
            issues.append("缺成片mp4")
    else:
        if not imgs:
            issues.append("缺页图")
        if not has_270:
            issues.append("缺270px")
        if not has_contact:
            issues.append("缺联系表")
        if decision != "pass":
            issues.append(f"视觉复核:{decision or '未填'}")
        if v_failed > 0:
            issues.append(f"V规则失败{v_failed}项")

    if checker_ok is False or v_failed > 0 or (decision in ("fail", "reject")):
        qc_status = "fail"
        qc_label = "质检未过"
    elif kind == "image" and not issues and decision == "pass":
        qc_status = "pass"
        qc_label = f"质检通过 ({v_passed}/10)" if v_passed else "质检通过"
    elif kind == "video" and not issues:
        qc_status = "pass" if checker_ok is not False else "fail"
        qc_label = "成片就绪" if qc_status == "pass" else "质检未过"
    else:
        qc_status = "warn"
        qc_label = "待补质检"

    return {
        "has_package": True,
        "qc_status": qc_status,
        "qc_label": qc_label,
        "qc_detail": " · ".join(issues) if issues else (f"图文 {len(imgs)} 页 · V01-V10 全绿" if kind == "image" else f"视频成片 {len(mp4s)} 个 · 文案齐全"),
        "v_passed": v_passed,
        "v_total": 10,
        "ready": len(issues) == 0 and qc_status == "pass",
        "image_count": len(imgs),
        "has_video": len(mp4s) > 0,
        "has_270": has_270,
        "has_contact": has_contact,
        "checker_ok": checker_ok,
        "checker_errors": checker_errors,
        "checker_warnings": checker_warnings,
        "checked_at": cached.get("checked_at") or vr.get("reviewed_at"),
    }


# ===== 自动解析选题策划 Markdown =====

def _parse_topic_plan_docs() -> list[dict]:
    """解析 运营秘籍/知识库/选题策划_*.md 中的结构化候选选题。"""
    results = []
    patterns = [
        os.path.join(KB_DIR, "选题策划_*.md"),
        os.path.join(ROOT, "data", "topics_*.md"),
    ]
    files = []
    for pat in patterns:
        files.extend(sorted(glob.glob(pat), reverse=True))
    seen_files = set()
    for path in files:
        if path in seen_files:
            continue
        seen_files.add(path)
        fn = os.path.basename(path)
        date_m = re.search(r"(\d{4}-\d{2}-\d{2})", fn)
        doc_date = date_m.group(1) if date_m else ""
        try:
            text = open(path, encoding="utf-8").read()
        except Exception:
            continue
        # 按 `## 选题` 分段
        blocks = re.split(r"(?m)^##\s+", text)
        for idx, blk in enumerate(blocks[1:], 1):
            lines = blk.strip().splitlines()
            if not lines:
                continue
            head = lines[0].strip()
            if "选题" not in head:
                continue
            body = "\n".join(lines[1:])
            title_m = re.search(r"\*\*标题\*\*[^：:]*[：:]\s*`?([^`\n]+)`?", body)
            if not title_m:
                continue
            title = title_m.group(1).strip()
            alt_m = re.search(r"\*\*备选标题\*\*[^：:]*[：:]\s*`?([^`\n]+)`?", body)
            pillar_m = re.search(r"\*\*支柱\*\*[^：:]*[：:]\s*([^\n（(]+)", body)
            aud_m = re.search(r"\*\*目标人群\*\*[^：:]*[：:]\s*([^\n]+)", body)
            scene_m = re.search(r"\*\*具体场景\*\*[^：:]*[：:]\s*([^\n]+)", body)
            promise_m = re.search(r"(?:完整)?首图承诺句[：:]\s*`?([^`\n]+)`?", body)
            kind = "video" if ("视频" in head or "45–60" in head or "口播" in body[:300]) else "image"
            pillar = pillar_m.group(1).strip().split("/")[0].strip() if pillar_m else ""
            if pillar_m and "/" in pillar_m.group(1):
                # 保留完整如 钱/权益、安全/防坑
                raw_p = pillar_m.group(1).strip()
                for known in ("钱/权益", "安全/防坑", "家庭照护", "窄人群试验"):
                    if known in raw_p:
                        pillar = known
                        break
            tid = _short_id("doc", f"{fn}:{title}")
            results.append({
                "id": tid,
                "title": title,
                "alt_title": alt_m.group(1).strip() if alt_m else "",
                "kind": kind,
                "pillar": pillar or "钱/权益",
                "scene": (scene_m.group(1).strip()[:40] if scene_m else "评论区高痛点"),
                "audience": aud_m.group(1).strip() if aud_m else "",
                "hook": (scene_m.group(1).strip() if scene_m else ""),
                "promise": promise_m.group(1).strip() if promise_m else "",
                "source_type": "comment_insight" if "评论" in fn else "plan_doc",
                "source_ref": fn,
                "source_url": "",
                "stage": "approved",
                "priority": "high",
                "scheduled_date": "",
                "scheduled_time": "",
                "package": "",
                "note": f"自动解析自 {fn}",
                "created_at": doc_date or _now().strftime("%Y-%m-%d"),
                "origin": "plan_doc",
            })
    return results


# ===== 双池外联同行爆款参考 & 评论区痛点灵感 =====

def _build_peer_references(existing_topic_refs: set[str]) -> dict:
    """聚合双池外联队列 + 历史外联台账里的同行爆款与同主题参考帖。"""
    items: list[dict] = []
    seen_keys: set[str] = set()

    # 1. outreach_queue.json（最新抓取的高赞爆款 & 同主题候选，含 likes / title / post_title）
    queue = _read_json(OUTREACH_QUEUE_JSON) or []
    if isinstance(queue, list):
        for q in queue:
            if not isinstance(q, dict):
                continue
            nid = str(q.get("id") or "").strip()
            url = q.get("url") or (f"https://www.xiaohongshu.com/explore/{nid}" if nid else "")
            key = nid or url or f"{q.get('author')}:{q.get('title')}"
            if not key or key in seen_keys:
                continue
            seen_keys.add(key)
            likes = q.get("likes")
            try:
                likes = int(likes) if likes is not None else 0
            except Exception:
                likes = 0
            kind = q.get("kind") or ("viral" if likes >= 1000 else "same_topic")
            title = (q.get("title") or q.get("post_title") or "").strip()
            author = (q.get("author") or q.get("author_name") or "未知博主").strip()
            items.append({
                "ref_id": _short_id("peer", key),
                "note_id": nid,
                "url": url,
                "title": title or f"@{author} 的高互动笔记",
                "author": author,
                "kind": kind,
                "likes": likes,
                "source": "outreach_queue",
                "source_label": "待外联队列",
                "our_comment": (q.get("text") or "").strip(),
                "collected_at": (q.get("collected_at") or "")[:16],
                "converted": (key in existing_topic_refs) or (_norm_title(title) in existing_topic_refs if title else False),
            })

    # 2. data/outreach.jsonl（历史已外联过的同主题 & 爆款帖，倒序取最新去重 80 条）
    ledger = _read_jsonl(OUTREACH_JSONL)
    for r in reversed(ledger):
        if r.get("result") != "success":
            continue
        url = (r.get("note_url") or "").strip()
        nid_m = re.search(r"/explore/([0-9a-zA-Z]+)", url)
        nid = nid_m.group(1) if nid_m else ""
        key = nid or url
        if not key or key in seen_keys:
            continue
        seen_keys.add(key)
        kind = r.get("kind") or "same_topic"
        author = (r.get("author_name") or "未知博主").strip()
        text = (r.get("text") or "").strip()
        note_hint = (r.get("note") or "").strip()
        title = (r.get("post_title") or r.get("title") or "").strip()
        if not title:
            # 用留言和作者生成一个清晰可读的参考标题
            title = f"@{author} · {text[:24]}" if text else f"@{author} 的{('爆款' if kind == 'viral' else '同主题')}笔记"
        items.append({
            "ref_id": _short_id("peer", key),
            "note_id": nid,
            "url": url,
            "title": title,
            "author": author,
            "kind": kind,
            "likes": int(r.get("likes") or 0),
            "source": "outreach_ledger",
            "source_label": "已外联台账",
            "our_comment": text,
            "collected_at": (r.get("at") or r.get("date") or "")[:16],
            "converted": (key in existing_topic_refs) or (url in existing_topic_refs),
        })
        if len(items) >= 90:
            break

    # 排序：爆款队列高赞优先，其次最新时间
    items.sort(key=lambda x: (
        0 if x["source"] == "outreach_queue" else 1,
        0 if x["kind"] == "viral" else 1,
        -(x["likes"] or 0),
        x["collected_at"] or "",
    ))

    viral_cnt = sum(1 for x in items if x["kind"] == "viral")
    same_cnt = sum(1 for x in items if x["kind"] == "same_topic")
    return {
        "total": len(items),
        "viral_count": viral_cnt,
        "same_topic_count": same_cnt,
        "queue_count": sum(1 for x in items if x["source"] == "outreach_queue"),
        "items": items[:60],
    }


def _build_comment_insights() -> list[dict]:
    """提取评论区真实读者提问/高频痛点，用于一键转选题。"""
    out: list[dict] = []
    seen: set[str] = set()

    # 1. 待回复提问（最热、最新痛点）
    rg = _read_json(REPLY_GAPS_JSON) or {}
    for g in rg.get("gaps") or []:
        c = (g.get("comment") or "").strip()
        if not c or len(c) < 4:
            continue
        k = _norm_title(c)[:24]
        if k in seen:
            continue
        seen.add(k)
        out.append({
            "id": _short_id("ci", c),
            "author": g.get("author") or "读者",
            "comment": c,
            "note_title": g.get("note_title") or "",
            "at": (g.get("at") or "")[:16],
            "status": "待回复热点",
            "is_question": any(ch in c for ch in ("?", "？", "吗", "怎么", "能不能", "会不会", "多少", "哪")),
        })

    # 2. 历史回复台账中的真实提问
    logs = _read_jsonl(REPLY_LOG_JSONL)
    for r in reversed(logs):
        c = (r.get("comment") or "").strip()
        if not c or len(c) < 6:
            continue
        is_q = any(ch in c for ch in ("?", "？", "吗", "怎么", "能不能", "会不会", "多少", "哪", "请问", "可以"))
        if not is_q:
            continue
        k = _norm_title(c)[:24]
        if k in seen:
            continue
        seen.add(k)
        out.append({
            "id": _short_id("ci", c),
            "author": r.get("author") or "读者",
            "comment": c,
            "note_title": r.get("note_id") or "",
            "at": (r.get("at") or "")[:16],
            "status": "历史提问",
            "is_question": True,
        })
        if len(out) >= 24:
            break

    return out


# ===== 主聚合函数 =====

def build_content_studio(cfg: dict | None = None) -> dict:
    """实时聚合完整的内容生成工作区：选题库 + 质检/发布状态联动 + 同行爆款参考 + 评论痛点灵感。"""
    cfg = cfg or _read_yaml(CONFIG_PATH)
    store = load_store()
    overrides = store.get("overrides") or {}
    qc_cache = store.get("qc_cache") or {}

    # 1. 收集运行中的制作/脑暴任务（inbox.jsonl 实时状态联动）
    inbox_items = _read_jsonl(INBOX_JSONL)
    active_tasks_by_topic: dict[str, dict] = {}
    studio_tasks: list[dict] = []
    for it in reversed(inbox_items):
        aid = it.get("action_id") or ""
        if aid in ("produce_topic", "brainstorm_topics", "check_topic_package", "publish_package"):
            studio_tasks.append({
                "id": it.get("id"),
                "at": (it.get("at") or "")[:16].replace("T", " "),
                "action_id": aid,
                "display_title": it.get("display_title") or it.get("text", "")[:48],
                "status": it.get("status") or ("done" if it.get("done") else "pending"),
                "steps_count": len(it.get("steps") or []),
                "last_step": ((it.get("steps") or [{}])[-1]).get("text", ""),
                "result": (it.get("result") or "")[:400],
                "topic_id": it.get("topic_id") or it.get("target_uid") or "",
            })
        tid_ref = it.get("topic_id") or (it.get("target_uid") if aid in ("produce_topic", "check_topic_package", "publish_package") else "")
        if tid_ref and tid_ref not in active_tasks_by_topic:
            active_tasks_by_topic[tid_ref] = {
                "task_id": it.get("id"),
                "action_id": aid,
                "status": it.get("status") or ("done" if it.get("done") else "pending"),
                "steps_count": len(it.get("steps") or []),
                "last_step": ((it.get("steps") or [{}])[-1]).get("text", ""),
                "at": (it.get("at") or "")[:16].replace("T", " "),
            }

    # 2. 平台定时与前台已发证据索引
    platform_by_pkg: dict[str, dict] = {}
    platform_by_title: dict[str, dict] = {}
    for row in _read_jsonl(PLATFORM_SCHED_PATH):
        pkg = (row.get("package") or "").strip().strip("/")
        if pkg:
            platform_by_pkg[pkg] = row
        tn = _norm_title(row.get("title"))
        if tn:
            platform_by_title[tn] = row

    profile_doc = _read_json(PROFILE_NOTES_JSON) or {}
    profile_by_nid: dict[str, dict] = {}
    profile_by_title: dict[str, dict] = {}
    for n in profile_doc.get("notes") or []:
        nid = str(n.get("note_id") or n.get("id") or "").strip()
        if nid:
            profile_by_nid[nid] = n
        tn = _norm_title(n.get("title"))
        if tn:
            profile_by_title[tn] = n

    # 3. 聚合所有选题来源（去重合并：自定义 topics > 策划文档 > 排期表 > 独立本地发布包）
    topics: list[dict] = []
    seen_ids: set[str] = set()
    seen_titles: set[str] = set()
    seen_pkgs: set[str] = set()

    # 3a. 自定义/AI 脑暴入库选题（dashboard/data/topics.json）
    for raw in store.get("topics") or []:
        if not isinstance(raw, dict):
            continue
        tid = raw.get("id") or _short_id("tp", raw.get("title") or "")
        seen_ids.add(tid)
        tn = _norm_title(raw.get("title"))
        if tn:
            seen_titles.add(tn)
        pkg = (raw.get("package") or "").strip().strip("/")
        if pkg:
            seen_pkgs.add(pkg)
        topics.append({**raw, "id": tid, "package": pkg, "origin": raw.get("origin") or "custom"})

    # 3b. 近期选题策划 Markdown（如 选题策划_评论区痛点2条_2026-12-04.md）
    for doc_item in _parse_topic_plan_docs():
        tn = _norm_title(doc_item["title"])
        if doc_item["id"] in seen_ids or (tn and tn in seen_titles):
            continue
        ov = overrides.get(doc_item["id"]) or {}
        merged = {**doc_item, **ov}
        seen_ids.add(merged["id"])
        if tn:
            seen_titles.add(tn)
        pkg = (merged.get("package") or "").strip().strip("/")
        if pkg:
            seen_pkgs.add(pkg)
        topics.append(merged)

    # 3c. 执行排期表（exec_schedule.json，同步所有已排期/待生产/已挂定时/已发布条目）
    exec_doc = _read_json(EXEC_SCHED_PATH) or {}
    for day in reversed(exec_doc.get("days") or []):
        d_str = day.get("date") or ""
        for idx, slot in enumerate(day.get("slots") or []):
            s_status = slot.get("status") or "to_produce"
            if s_status == "skip":
                continue
            title = (slot.get("title") or "").strip()
            pkg = (slot.get("package") or "").strip().strip("/")
            kind = "video" if slot.get("slot") == "video" else "image"
            if not title and not pkg:
                title = f"{d_str} {slot.get('pillar') or '待定'} {'视频' if kind == 'video' else '图文'}空位"
            tn = _norm_title(title)
            if (pkg and pkg in seen_pkgs) or (tn and tn in seen_titles):
                # 同步排期信息到已存在选题
                for existing in topics:
                    if (pkg and existing.get("package") == pkg) or (tn and _norm_title(existing.get("title")) == tn):
                        if not existing.get("scheduled_date"):
                            existing["scheduled_date"] = d_str
                        if not existing.get("scheduled_time") and slot.get("scheduled_at"):
                            existing["scheduled_time"] = str(slot.get("scheduled_at"))[-5:]
                        if not existing.get("package") and pkg:
                            existing["package"] = pkg
                        if slot.get("note_id") and not existing.get("note_id"):
                            existing["note_id"] = slot.get("note_id")
                        existing.setdefault("schedule_status", s_status)
                        break
                continue
            tid = _short_id("sch", f"{d_str}:{kind}:{idx}:{pkg or title}")
            ov = overrides.get(tid) or {}
            # 映射排期状态到选题阶段
            stage_map = {
                "published": "published",
                "scheduled": "scheduled",
                "to_produce": "approved",
                "cancelled": "archived",
            }
            sched_at = str(slot.get("scheduled_at") or "")
            sched_hm = sched_at.split(" ")[-1][:5] if " " in sched_at else ("07:30" if kind == "image" else "19:30")
            item = {
                "id": tid,
                "title": title,
                "alt_title": "",
                "kind": kind,
                "pillar": (slot.get("pillar") or "").strip(),
                "scene": (slot.get("pillar") or "常规排期").strip(),
                "audience": "",
                "hook": (slot.get("note") or "")[:120],
                "promise": "",
                "source_type": "schedule",
                "source_ref": f"排期 {d_str}",
                "source_url": "",
                "stage": stage_map.get(s_status, "approved"),
                "priority": "high" if d_str >= _now().strftime("%Y-%m-%d") else "normal",
                "scheduled_date": d_str,
                "scheduled_time": sched_hm,
                "package": pkg,
                "note_id": slot.get("note_id") or "",
                "schedule_status": s_status,
                "checker_hint": slot.get("checker_result") or "",
                "note": slot.get("note") or "",
                "created_at": d_str,
                "origin": "schedule",
            }
            item.update(ov)
            seen_ids.add(tid)
            if tn:
                seen_titles.add(tn)
            if pkg:
                seen_pkgs.add(pkg)
            topics.append(item)

    # 4. 为每条选题实时附加「质检状态 + 发布状态 + 制作任务实时进度」
    enriched: list[dict] = []
    existing_topic_refs: set[str] = set()
    scene_set: set[str] = set()
    pillar_set: set[str] = set()

    # 配置里的标准支柱优先保留顺序
    cfg_pillars = []
    for p in (cfg.get("content") or {}).get("pillars") or []:
        pname = p.get("name") if isinstance(p, dict) else str(p)
        if pname:
            cfg_pillars.append(pname)
            pillar_set.add(pname)

    for t in topics:
        pkg = (t.get("package") or "").strip().strip("/")
        kind = t.get("kind") or "image"
        qc = _probe_package_qc(pkg, kind, qc_cache)

        # 实时交叉核对发布状态
        tn = _norm_title(t.get("title"))
        plat = (platform_by_pkg.get(pkg) if pkg else None) or (platform_by_title.get(tn) if tn else None) or {}
        nid = t.get("note_id") or plat.get("note_id") or ""
        prof = (profile_by_nid.get(nid) if nid else None) or (profile_by_title.get(tn) if tn else None) or {}

        stage = t.get("stage") or "idea"
        pub_status = "unscheduled"
        pub_label = "未排期"
        sched_date = t.get("scheduled_date") or (plat.get("date") or "")
        sched_time = t.get("scheduled_time") or (str(plat.get("scheduled_at") or "").split(" ")[-1][:5] if plat.get("scheduled_at") else "")

        if prof or stage == "published" or t.get("schedule_status") == "published":
            pub_status = "published"
            pub_label = "已发布"
            stage = "published"
            if not nid and prof:
                nid = str(prof.get("note_id") or prof.get("id") or "")
        elif plat or stage == "scheduled" or t.get("schedule_status") == "scheduled":
            pub_status = "scheduled"
            pub_label = f"已挂定时 {sched_date[5:] if len(sched_date)>=10 else sched_date} {sched_time}".strip()
            if stage not in ("published", "archived"):
                stage = "scheduled"
        elif sched_date:
            pub_status = "planned"
            pub_label = f"已排期 {sched_date[5:] if len(sched_date)>=10 else sched_date} {sched_time}".strip()

        # 实时识别正在运行的制作任务
        live_task = active_tasks_by_topic.get(t["id"])
        if live_task and live_task["status"] in ("pending", "running"):
            stage = "producing"
        elif stage in ("idea", "approved", "producing") and qc["ready"] and pub_status in ("unscheduled", "planned"):
            stage = "ready"

        pillar = (t.get("pillar") or "").strip() or "未分类"
        scene = (t.get("scene") or "").strip() or pillar
        if pillar != "未分类":
            pillar_set.add(pillar)
        if scene:
            scene_set.add(scene)

        if t.get("source_ref"):
            existing_topic_refs.add(t["source_ref"])
        if t.get("source_url"):
            existing_topic_refs.add(t["source_url"])
        if tn:
            existing_topic_refs.add(tn)

        enriched.append({
            **t,
            "kind": kind,
            "pillar": pillar,
            "scene": scene,
            "stage": stage,
            "package": pkg,
            "note_id": nid,
            "scheduled_date": sched_date,
            "scheduled_time": sched_time,
            "publish_status": pub_status,
            "publish_label": pub_label,
            "qc": qc,
            "live_task": live_task,
        })

    # 排序：制作中 → 质检待发 → 已立项高优 → 灵感待评 → 已挂定时(按日期) → 已发布(倒序) → 已搁置
    stage_order = {
        "producing": 0,
        "ready": 1,
        "approved": 2,
        "idea": 3,
        "scheduled": 4,
        "published": 5,
        "archived": 6,
    }
    prio_order = {"high": 0, "normal": 1, "low": 2}
    enriched.sort(key=lambda x: (
        stage_order.get(x["stage"], 9),
        prio_order.get(x.get("priority") or "normal", 1),
        -(1 if x.get("origin") == "custom" else 0),
        x.get("scheduled_date") or "9999-99-99",
    ))

    # 5. 统计摘要与可用发布包清单（供编辑弹窗下拉选择）
    stage_counts = Counter(x["stage"] for x in enriched)
    kind_counts = Counter(x["kind"] for x in enriched)
    qc_counts = Counter(x["qc"]["qc_status"] for x in enriched)
    pub_counts = Counter(x["publish_status"] for x in enriched)

    available_packages = []
    if os.path.isdir(PUBLISH_DIR):
        for name in sorted(os.listdir(PUBLISH_DIR), reverse=True):
            full = os.path.join(PUBLISH_DIR, name)
            if os.path.isdir(full) and not name.startswith("."):
                available_packages.append(f"publish/{name}")

    peer_refs = _build_peer_references(existing_topic_refs)
    comment_insights = _build_comment_insights()

    return {
        "updated_at": _now().isoformat(timespec="seconds"),
        "summary": {
            "total": len(enriched),
            "idea": stage_counts.get("idea", 0),
            "approved": stage_counts.get("approved", 0),
            "producing": stage_counts.get("producing", 0),
            "ready": stage_counts.get("ready", 0),
            "scheduled": stage_counts.get("scheduled", 0),
            "published": stage_counts.get("published", 0),
            "archived": stage_counts.get("archived", 0),
            "image_count": kind_counts.get("image", 0),
            "video_count": kind_counts.get("video", 0),
            "qc_pass": qc_counts.get("pass", 0),
            "qc_warn_or_fail": qc_counts.get("warn", 0) + qc_counts.get("fail", 0),
            "unscheduled": pub_counts.get("unscheduled", 0),
            "peer_viral_count": peer_refs["viral_count"],
            "peer_total": peer_refs["total"],
            "comment_insights_count": len(comment_insights),
            "active_producing": sum(1 for t in studio_tasks if t["status"] in ("pending", "running")),
        },
        "facets": {
            "pillars": cfg_pillars + sorted(p for p in pillar_set if p not in cfg_pillars),
            "scenes": sorted(scene_set)[:24],
            "available_packages": available_packages[:80],
        },
        "topics": enriched,
        "peer_references": peer_refs,
        "comment_insights": comment_insights,
        "recent_tasks": studio_tasks[:12],
    }
