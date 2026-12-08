#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""评论创意库（Comment Idea Bank）统一管理与新选题提取工具。

定位：把日常运营中分散在：
  - reply_log.jsonl（已回复流水）
  - reply_gaps.json（通知页巡检，含未回复/陈述/纠偏/二级追问）
  - raw_comments_archive.json（全量历史评论归档，含顶层与二级楼中楼）
中的读者真实留言与我方答复，统一清洗、去重、结构化沉淀为可持续维护的「评论创意库」，
自动按痛点聚类识别「≥2 位独立读者追问可立项」的新选题线索，支撑后续选题推荐、排期与脚本 Hook 提取。

常用命令：
  python3 scripts/comment_bank.py sync --config xiaohongshu-ops.yaml
  python3 scripts/comment_bank.py ideas --config xiaohongshu-ops.yaml --min-count 2
  python3 scripts/comment_bank.py search 关键词 --config xiaohongshu-ops.yaml
  python3 scripts/comment_bank.py mark <entry_id> --status pitched --topic-id tp_001
  python3 scripts/comment_bank.py stats --config xiaohongshu-ops.yaml
"""
from __future__ import annotations

import argparse
import collections
import datetime as dt
import hashlib
import json
import os
import pathlib
import re
import sys
from typing import Any

from _common import SkillError, load_yaml, nested

TZ = dt.timezone(dt.timedelta(hours=8))

DEFAULT_REGIONS = [
    "深圳", "广州", "东莞", "佛山", "珠海", "惠州", "中山", "广东",
    "成都", "四川", "重庆", "北京", "上海", "杭州", "宁波", "浙江",
    "南京", "苏州", "江苏", "西安", "陕西", "武汉", "湖北", "长沙",
    "湖南", "郑州", "河南", "济南", "青岛", "山东", "天津", "合肥",
    "安徽", "福州", "厦门", "福建", "昆明", "云南", "南宁", "广西",
    "贵阳", "贵州", "南昌", "江西", "太原", "山西", "石家庄", "河北",
    "沈阳", "大连", "辽宁", "长春", "吉林", "哈尔滨", "黑龙江", "兰州",
    "甘肃", "海口", "海南", "银川", "宁夏", "呼和浩特", "内蒙古",
    "乌鲁木齐", "新疆", "西宁", "青海", "拉萨", "西藏",
]

# 通用意图识别正则（跨垂类适用）
PURE_THANKS_RE = re.compile(
    r"^(?:谢谢|感谢|多谢|好的|收到|明白|懂了|了解|太好了|点赞|赞|收藏了|学习了|受教了|哈哈|嗯嗯|ok|OK|👍|🙏|❤️|👏|🌹)[\s！!。.~～,，]*$"
)
CORRECTION_RE = re.compile(r"不对|不是|只能|其实|我们这|一直这样|弄错|不一样|错了吧|不是这样|早就改了|新规")
PITFALL_RE = re.compile(r"白交|白跑|踩坑|被坑|拒了|被拒|退回|停发|扣了|没给|不给|被骗|重复|漏了|亏了|过期|作废|失败")
QUESTION_RE = re.compile(r"[?？]|吗$|呢$|怎么|如何|哪里|哪儿|多少|几天|多久|能退|能补|能领|可以|算不算|影响|帮我|核对|请问|求问")
EXPERIENCE_RE = re.compile(r"我交了|我办了|我领了|我买了|我试了|刚去|问了|我们这边|实测|亲测|已经")


def _now() -> dt.datetime:
    return dt.datetime.now(TZ)


def _norm_text(s: str) -> str:
    return re.sub(r"\s+", " ", str(s or "").strip())


def _make_entry_id(author: str, note_id: str, user_comment: str) -> str:
    key = f"{author.strip()}|{note_id.strip()}|{_norm_text(user_comment)[:80]}"
    return "cb_" + hashlib.sha1(key.encode("utf-8")).hexdigest()[:12]


def _resolve_context(config_path: str | None, data_dir_arg: str | None) -> dict[str, Any]:
    cfg: dict[str, Any] = {}
    base_dir = pathlib.Path.cwd()
    if config_path:
        p = pathlib.Path(config_path).expanduser().resolve()
        cfg = load_yaml(p)
        base_dir = p.parent

    if data_dir_arg:
        data_dir = pathlib.Path(data_dir_arg).expanduser().resolve()
    else:
        # 兼容 dashboard/data 与 data 两种工作区布局
        dash_data = base_dir / "dashboard" / "data"
        plain_data = base_dir / "data"
        data_dir = dash_data if dash_data.exists() else plain_data

    own_uid = str(nested(cfg, "account.user_id", "") or "").strip()
    if own_uid.startswith("__") and own_uid.endswith("__"):
        own_uid = ""
    own_name = str(nested(cfg, "account.name", "") or "").strip()
    if own_name.startswith("__") and own_name.endswith("__"):
        own_name = ""

    # 聚类规则优先读配置 comment_bank.clusters；未配置时自动从 content.pillars 生成基础聚类
    raw_clusters = nested(cfg, "comment_bank.clusters", None)
    cluster_rules: list[tuple[str, str, list[str]]] = []
    if isinstance(raw_clusters, list) and raw_clusters:
        for item in raw_clusters:
            if not isinstance(item, dict):
                continue
            name = str(item.get("name") or "").strip()
            pillar = str(item.get("pillar") or "核心内容").strip()
            kws = [str(k).strip() for k in (item.get("keywords") or []) if str(k).strip()]
            if name and kws:
                cluster_rules.append((name, pillar, kws))
    else:
        pillars = nested(cfg, "content.pillars", []) or []
        for p_item in pillars:
            if not isinstance(p_item, dict):
                continue
            pname = str(p_item.get("name") or "").strip()
            if not pname or (pname.startswith("__") and pname.endswith("__")):
                continue
            kws = [seg.strip() for seg in re.split(r"[/｜|、,，\s]+", pname) if len(seg.strip()) >= 2]
            if kws:
                cluster_rules.append((pname, pname, kws))

    raw_tags = nested(cfg, "comment_bank.tag_keywords", None)
    if isinstance(raw_tags, list) and raw_tags:
        tag_keywords = [str(k).strip() for k in raw_tags if str(k).strip()]
    else:
        seen_kw: list[str] = []
        for _, _, kws in cluster_rules:
            for k in kws:
                if k not in seen_kw:
                    seen_kw.append(k)
        tag_keywords = seen_kw

    raw_regions = nested(cfg, "comment_bank.regions", None)
    if isinstance(raw_regions, list) and raw_regions:
        regions = [str(r).strip() for r in raw_regions if str(r).strip()]
    else:
        cfg_regions = nested(cfg, "engagement.outreach.same_topic.region_terms", []) or []
        extra = [str(r).strip() for r in cfg_regions if str(r).strip() and not str(r).startswith("__")]
        regions = list(dict.fromkeys(extra + DEFAULT_REGIONS))

    return {
        "cfg": cfg,
        "data_dir": data_dir,
        "reply_log": data_dir / "reply_log.jsonl",
        "reply_gaps": data_dir / "reply_gaps.json",
        "raw_archive": data_dir / "raw_comments_archive.json",
        "bank_file": data_dir / "comment_bank.jsonl",
        "ideas_md": data_dir / "comment_ideas.md",
        "own_uid": own_uid,
        "own_name": own_name,
        "cluster_rules": cluster_rules,
        "tag_keywords": tag_keywords,
        "regions": regions,
    }


def _extract_region(text: str, regions: list[str]) -> str:
    for r in regions:
        if r and r in text:
            return r
    return ""


def _classify_cluster(text: str, cluster_rules: list[tuple[str, str, list[str]]], fallback_title: str = "") -> tuple[str, str]:
    best_cluster, best_pillar, best_hits = "其他待归类", "核心内容", 0
    for cluster, pillar, kws in cluster_rules:
        hits = sum(1 for kw in kws if kw.lower() in text.lower())
        if hits > best_hits:
            best_cluster, best_pillar, best_hits = cluster, pillar, hits
    if best_hits == 0 and fallback_title:
        # 未命中预设聚类时，按来源笔记主题归组，避免全堆进「其他待归类」
        short_title = re.sub(r"[，。！？!?：:｜|].*$", "", fallback_title).strip()
        if len(short_title) >= 4:
            return f"笔记延伸：{short_title[:16]}", "核心内容"
    return best_cluster, best_pillar


def _extract_tags(text: str, tag_keywords: list[str]) -> list[str]:
    low = text.lower()
    return [kw for kw in tag_keywords if kw.lower() in low][:8]


def _classify_intent(comment: str, is_sub: bool) -> str:
    if CORRECTION_RE.search(comment):
        return "correction"
    if PITFALL_RE.search(comment):
        return "pitfall"
    if is_sub and QUESTION_RE.search(comment):
        return "followup"
    if QUESTION_RE.search(comment):
        return "question"
    if EXPERIENCE_RE.search(comment):
        return "experience"
    return "statement"


def _score_idea(comment: str, intent: str, region: str, tags: list[str]) -> int:
    if not comment or PURE_THANKS_RE.match(comment) or len(comment) < 5:
        return 1
    score = 2
    if len(comment) >= 14:
        score += 1
    if intent in ("correction", "pitfall"):
        score += 1
    if tags or region or re.search(r"\d", comment):
        score += 1
    return min(5, score)


def _make_hook_quote(comment: str) -> str:
    c = _norm_text(comment)
    c = re.sub(r"^回复\s+[^：:]+[：:]\s*", "", c)
    c = re.sub(r"（二级评论[^）]*）$", "", c).strip()
    return c[:44] + ("…" if len(c) > 44 else "")


def _is_own_author(author: str, author_id: str, is_author_flag: bool, own_uid: str, own_name: str) -> bool:
    if is_author_flag:
        return True
    if own_uid and author_id and author_id == own_uid:
        return True
    if own_name and author and own_name in author:
        return True
    if "作者本人" in (author or ""):
        return True
    return False


def load_bank(bank_file: pathlib.Path) -> dict[str, dict]:
    bank: dict[str, dict] = {}
    if not bank_file.exists():
        return bank
    with bank_file.open(encoding="utf-8") as fh:
        for line in fh:
            line = line.strip()
            if not line:
                continue
            try:
                rec = json.loads(line)
            except json.JSONDecodeError:
                continue
            eid = rec.get("entry_id")
            if eid:
                bank[eid] = rec
    return bank


def save_bank(bank_file: pathlib.Path, bank: dict[str, dict]) -> None:
    bank_file.parent.mkdir(parents=True, exist_ok=True)
    rows = sorted(bank.values(), key=lambda r: r.get("created_at") or "")
    tmp = bank_file.with_suffix(bank_file.suffix + ".tmp")
    with tmp.open("w", encoding="utf-8") as fh:
        for r in rows:
            fh.write(json.dumps(r, ensure_ascii=False) + "\n")
    os.replace(tmp, bank_file)


def _upsert(bank: dict[str, dict], incoming: dict, now_iso: str) -> str:
    eid = incoming["entry_id"]
    if eid not in bank:
        incoming.setdefault("idea_status", "raw")
        incoming.setdefault("linked_topic_id", "")
        incoming.setdefault("curator_note", "")
        incoming.setdefault("updated_at", now_iso)
        bank[eid] = incoming
        return "added"

    cur = bank[eid]
    changed = False
    for field in (
        "note_id", "note_title", "author_id", "comment_id",
        "our_reply", "our_comment_id", "region", "ip_location", "policy_source",
    ):
        val = incoming.get(field)
        if val and not cur.get(field):
            cur[field] = val
            changed = True
    if (incoming.get("like_count") or 0) > (cur.get("like_count") or 0):
        cur["like_count"] = incoming["like_count"]
        changed = True
    if incoming.get("reply_status") == "replied" and cur.get("reply_status") != "replied":
        cur["reply_status"] = "replied"
        if incoming.get("our_reply"):
            cur["our_reply"] = incoming["our_reply"]
        if incoming.get("our_comment_id"):
            cur["our_comment_id"] = incoming["our_comment_id"]
        changed = True
    merged_tags = list(dict.fromkeys((cur.get("tags") or []) + (incoming.get("tags") or [])))[:8]
    if merged_tags != (cur.get("tags") or []):
        cur["tags"] = merged_tags
        changed = True
    if cur.get("topic_cluster") == "其他待归类" and incoming.get("topic_cluster") != "其他待归类":
        cur["topic_cluster"] = incoming["topic_cluster"]
        cur["pillar"] = incoming["pillar"]
        changed = True
    if changed:
        cur["updated_at"] = now_iso
        return "updated"
    return "unchanged"


def _ingest_reply_log(ctx: dict[str, Any], bank: dict[str, dict], now_iso: str) -> dict[str, int]:
    counts = {"added": 0, "updated": 0, "skipped_non_user": 0}
    reply_log: pathlib.Path = ctx["reply_log"]
    if not reply_log.exists():
        return counts
    with reply_log.open(encoding="utf-8") as fh:
        for line in fh:
            line = line.strip()
            if not line:
                continue
            try:
                r = json.loads(line)
            except json.JSONDecodeError:
                continue
            kind = str(r.get("kind") or "")
            author = str(r.get("author") or "").strip()
            author_id = str(r.get("target_user_id") or r.get("uid") or "").strip()
            if kind in ("first_comment", "dm") or _is_own_author(author, author_id, False, ctx["own_uid"], ctx["own_name"]):
                counts["skipped_non_user"] += 1
                continue
            user_comment = _norm_text(r.get("comment") or r.get("question") or "")
            our_reply = _norm_text(r.get("reply") or r.get("text") or r.get("reply_text") or "")
            if not user_comment:
                counts["skipped_non_user"] += 1
                continue
            note_id = str(r.get("note_id") or "").strip()
            note_title = str(r.get("note_title") or "").strip()
            is_sub = bool(
                r.get("inReply")
                or r.get("parent_comment_id")
                or "二级评论" in user_comment
                or user_comment.startswith("回复 ")
            )
            full_text = f"{note_title} {user_comment} {our_reply}"
            cluster, pillar = _classify_cluster(full_text, ctx["cluster_rules"], fallback_title=note_title)
            tags = _extract_tags(full_text, ctx["tag_keywords"])
            region = _extract_region(f"{user_comment} {our_reply} {note_title}", ctx["regions"])
            intent = _classify_intent(user_comment, is_sub)
            score = _score_idea(user_comment, intent, region, tags)
            eid = _make_entry_id(author, note_id, user_comment)
            rec = {
                "entry_id": eid,
                "created_at": str(r.get("at") or now_iso),
                "updated_at": now_iso,
                "source": "reply_log",
                "note_id": note_id,
                "note_title": note_title,
                "author": author,
                "author_id": author_id,
                "comment_level": "sub" if is_sub else "top",
                "comment_id": str(r.get("target_comment_id") or "").strip(),
                "user_comment": user_comment,
                "our_reply": our_reply,
                "our_comment_id": str(r.get("our_comment_id") or "").strip(),
                "reply_status": "replied" if our_reply else "observation",
                "pillar": pillar,
                "topic_cluster": cluster,
                "tags": tags,
                "region": region,
                "intent": intent,
                "idea_score": score,
                "hook_quote": _make_hook_quote(user_comment),
                "policy_source": str(r.get("policy_source") or "").strip(),
            }
            st = _upsert(bank, rec, now_iso)
            if st in counts:
                counts[st] += 1
    return counts


def _ingest_reply_gaps(ctx: dict[str, Any], bank: dict[str, dict], now_iso: str) -> dict[str, int]:
    counts = {"added": 0, "updated": 0, "skipped_noise": 0}
    reply_gaps: pathlib.Path = ctx["reply_gaps"]
    if not reply_gaps.exists():
        return counts
    try:
        data = json.loads(reply_gaps.read_text(encoding="utf-8"))
    except Exception:
        return counts
    items = (data.get("gaps") or []) + (data.get("excluded") or [])
    for it in items:
        author = str(it.get("author") or "").strip()
        user_comment = _norm_text(it.get("text") or "")
        kind = str(it.get("kind") or "")
        if not author or not user_comment or kind in ("deleted", "drain", "thanks"):
            counts["skipped_noise"] += 1
            continue
        if PURE_THANKS_RE.match(user_comment) or len(user_comment) < 5:
            counts["skipped_noise"] += 1
            continue
        norm_prefix = user_comment[:24]
        if any(ex.get("author") == author and norm_prefix in ex.get("user_comment", "") for ex in bank.values()):
            continue
        is_sub = it.get("action") == "回复了你的评论"
        cluster, pillar = _classify_cluster(user_comment, ctx["cluster_rules"])
        tags = _extract_tags(user_comment, ctx["tag_keywords"])
        region = _extract_region(user_comment, ctx["regions"])
        intent = _classify_intent(user_comment, is_sub)
        score = _score_idea(user_comment, intent, region, tags)
        reply_status = "pending" if it in (data.get("gaps") or []) else (
            "replied" if it.get("answered_by_log") else "observation"
        )
        eid = _make_entry_id(author, "", user_comment)
        rec = {
            "entry_id": eid,
            "created_at": str(it.get("at") or data.get("checked_at") or now_iso),
            "updated_at": now_iso,
            "source": "notification_scan",
            "note_id": "",
            "note_title": "",
            "author": author,
            "author_id": "",
            "comment_level": "sub" if is_sub else "top",
            "comment_id": "",
            "user_comment": user_comment,
            "our_reply": "",
            "our_comment_id": str(it.get("answered_comment_id") or "").strip(),
            "reply_status": reply_status,
            "pillar": pillar,
            "topic_cluster": cluster,
            "tags": tags,
            "region": region,
            "intent": intent,
            "idea_score": score,
            "hook_quote": _make_hook_quote(user_comment),
            "policy_source": "",
        }
        st = _upsert(bank, rec, now_iso)
        if st in counts:
            counts[st] += 1
    return counts


def _parse_like_count(s: str) -> int:
    s = str(s or "").strip()
    if not s or s == "赞":
        return 0
    if "万" in s:
        try:
            return int(float(s.replace("万", "")) * 10000)
        except Exception:
            return 0
    m = re.search(r"\d+", s)
    return int(m.group(0)) if m else 0


def _extract_ip_from_date(date_text: str) -> str:
    s = str(date_text or "").strip()
    parts = s.split()
    if len(parts) >= 2:
        tail = parts[-1]
        if not re.search(r"\d|前|昨天|刚刚|今天|编辑", tail):
            return tail
    return ""


def _ingest_raw_archive(ctx: dict[str, Any], bank: dict[str, dict], now_iso: str) -> dict[str, int]:
    """把全量历史评论归档 raw_comments_archive.json 中的读者顶层/二级评论与我方答复配对入库。"""
    counts = {"added": 0, "updated": 0, "skipped_author": 0, "notes_seen": 0}
    raw_archive: pathlib.Path = ctx["raw_archive"]
    if not raw_archive.exists():
        return counts
    try:
        arc = json.loads(raw_archive.read_text(encoding="utf-8"))
    except Exception:
        return counts
    notes_map = arc.get("notes") or {}
    for nid, nd in notes_map.items():
        if not isinstance(nd, dict) or not nd.get("ok"):
            continue
        counts["notes_seen"] += 1
        note_title = str(nd.get("note_title") or nd.get("title") or "").strip()
        fetched_at = str(nd.get("fetched_at") or now_iso)
        for top in nd.get("comments") or []:
            subs = top.get("sub_comments") or []
            author_replies = [
                sc for sc in subs
                if _is_own_author(sc.get("author") or "", sc.get("author_id") or "", bool(sc.get("is_author")), ctx["own_uid"], ctx["own_name"])
            ]
            top_is_author = _is_own_author(top.get("author") or "", top.get("author_id") or "", bool(top.get("is_author")), ctx["own_uid"], ctx["own_name"])
            if not top_is_author:
                user_comment = _norm_text(top.get("content") or "")
                author = str(top.get("author") or "").strip()
                if user_comment and author:
                    our_rep = _norm_text(author_replies[0].get("content") or "") if author_replies else ""
                    our_cid = str(author_replies[0].get("comment_id") or "") if author_replies else ""
                    ip_loc = _extract_ip_from_date(top.get("date_text") or "")
                    full_text = f"{note_title} {user_comment} {our_rep}"
                    cluster, pillar = _classify_cluster(full_text, ctx["cluster_rules"], fallback_title=note_title)
                    tags = _extract_tags(full_text, ctx["tag_keywords"])
                    region = _extract_region(f"{user_comment} {our_rep} {note_title}", ctx["regions"]) or ip_loc
                    intent = _classify_intent(user_comment, False)
                    score = _score_idea(user_comment, intent, region, tags)
                    eid = _make_entry_id(author, nid, user_comment)
                    rec = {
                        "entry_id": eid,
                        "created_at": fetched_at,
                        "updated_at": now_iso,
                        "source": "full_archive",
                        "note_id": nid,
                        "note_title": note_title,
                        "author": author,
                        "author_id": str(top.get("author_id") or ""),
                        "comment_level": "top",
                        "comment_id": str(top.get("comment_id") or ""),
                        "user_comment": user_comment,
                        "our_reply": our_rep,
                        "our_comment_id": our_cid,
                        "reply_status": "replied" if our_rep else "observation",
                        "pillar": pillar,
                        "topic_cluster": cluster,
                        "tags": tags,
                        "region": region,
                        "ip_location": ip_loc,
                        "like_count": _parse_like_count(top.get("like_text") or ""),
                        "date_text": str(top.get("date_text") or ""),
                        "intent": intent,
                        "idea_score": score,
                        "hook_quote": _make_hook_quote(user_comment),
                        "policy_source": "",
                    }
                    st = _upsert(bank, rec, now_iso)
                    if st in counts:
                        counts[st] += 1
            else:
                counts["skipped_author"] += 1

            for idx_s, sc in enumerate(subs):
                if _is_own_author(sc.get("author") or "", sc.get("author_id") or "", bool(sc.get("is_author")), ctx["own_uid"], ctx["own_name"]):
                    counts["skipped_author"] += 1
                    continue
                user_comment = _norm_text(sc.get("content") or "")
                author = str(sc.get("author") or "").strip()
                if not user_comment or not author:
                    continue
                later_author = [
                    x for x in subs[idx_s + 1:]
                    if _is_own_author(x.get("author") or "", x.get("author_id") or "", bool(x.get("is_author")), ctx["own_uid"], ctx["own_name"])
                ]
                our_rep = _norm_text(later_author[0].get("content") or "") if later_author else ""
                our_cid = str(later_author[0].get("comment_id") or "") if later_author else ""
                ip_loc = _extract_ip_from_date(sc.get("date_text") or "")
                full_text = f"{note_title} {user_comment} {our_rep}"
                cluster, pillar = _classify_cluster(full_text, ctx["cluster_rules"], fallback_title=note_title)
                tags = _extract_tags(full_text, ctx["tag_keywords"])
                region = _extract_region(f"{user_comment} {our_rep} {note_title}", ctx["regions"]) or ip_loc
                intent = _classify_intent(user_comment, True)
                score = _score_idea(user_comment, intent, region, tags)
                eid = _make_entry_id(author, nid, user_comment)
                rec = {
                    "entry_id": eid,
                    "created_at": fetched_at,
                    "updated_at": now_iso,
                    "source": "full_archive",
                    "note_id": nid,
                    "note_title": note_title,
                    "author": author,
                    "author_id": str(sc.get("author_id") or ""),
                    "comment_level": "sub",
                    "comment_id": str(sc.get("comment_id") or ""),
                    "user_comment": user_comment,
                    "our_reply": our_rep,
                    "our_comment_id": our_cid,
                    "reply_status": "replied" if our_rep else "observation",
                    "pillar": pillar,
                    "topic_cluster": cluster,
                    "tags": tags,
                    "region": region,
                    "ip_location": ip_loc,
                    "like_count": _parse_like_count(sc.get("like_text") or ""),
                    "date_text": str(sc.get("date_text") or ""),
                    "intent": intent,
                    "idea_score": score,
                    "hook_quote": _make_hook_quote(user_comment),
                    "policy_source": "",
                }
                st = _upsert(bank, rec, now_iso)
                if st in counts:
                    counts[st] += 1
    return counts


def build_ideas_report(bank: dict[str, dict], min_count: int = 2) -> dict:
    by_cluster: dict[str, list[dict]] = collections.defaultdict(list)
    regions = collections.Counter()
    intents = collections.Counter()
    statuses = collections.Counter()
    for r in bank.values():
        if (r.get("idea_score") or 0) <= 1:
            continue
        by_cluster[r.get("topic_cluster") or "其他待归类"].append(r)
        if r.get("region"):
            regions[r["region"]] += 1
        intents[r.get("intent") or "statement"] += 1
        statuses[r.get("idea_status") or "raw"] += 1

    clusters_out = []
    for cname, items in sorted(by_cluster.items(), key=lambda kv: (-len(kv[1]), kv[0])):
        unique_authors = len({x.get("author") for x in items if x.get("author")})
        pitfall_cnt = sum(1 for x in items if x.get("intent") in ("pitfall", "correction"))
        ready = unique_authors >= min_count and cname != "其他待归类"
        top_items = sorted(
            items,
            key=lambda x: (-(x.get("idea_score") or 0), -(len(x.get("user_comment") or ""))),
        )[:5]
        clusters_out.append({
            "cluster": cname,
            "pillar": items[0].get("pillar") or "核心内容",
            "count": len(items),
            "unique_authors": unique_authors,
            "pitfall_or_correction_count": pitfall_cnt,
            "ready_to_pitch": ready,
            "regions": [k for k, _ in collections.Counter(x["region"] for x in items if x.get("region")).most_common(5)],
            "sample_hooks": [
                {
                    "entry_id": x["entry_id"],
                    "author": x.get("author"),
                    "intent": x.get("intent"),
                    "score": x.get("idea_score"),
                    "idea_status": x.get("idea_status"),
                    "hook_quote": x.get("hook_quote"),
                    "reply_excerpt": (x.get("our_reply") or "")[:70],
                }
                for x in top_items
            ],
        })

    corrections = sorted(
        [r for r in bank.values() if r.get("intent") in ("correction", "pitfall") and (r.get("idea_score") or 0) >= 4],
        key=lambda r: r.get("created_at") or "",
        reverse=True,
    )[:12]

    return {
        "generated_at": _now().isoformat(timespec="seconds"),
        "total_entries": len(bank),
        "ready_clusters": [c for c in clusters_out if c["ready_to_pitch"]],
        "all_clusters": clusters_out,
        "top_regions": regions.most_common(12),
        "intents": dict(intents),
        "idea_statuses": dict(statuses),
        "high_value_corrections_pitfalls": [
            {
                "entry_id": r["entry_id"],
                "created_at": (r.get("created_at") or "")[:16],
                "cluster": r.get("topic_cluster"),
                "intent": r.get("intent"),
                "region": r.get("region"),
                "hook_quote": r.get("hook_quote"),
                "our_reply_excerpt": (r.get("our_reply") or "")[:80],
            }
            for r in corrections
        ],
    }


def write_ideas_md(ideas_md: pathlib.Path, report: dict) -> None:
    lines = [
        "# 评论创意库看板（自动生成）",
        "",
        f"> 更新时间：`{report['generated_at']}`｜入库总条数：**{report['total_entries']}**｜达到「≥2 位独立读者追问可立项」聚类：**{len(report['ready_clusters'])}** 个",
        "> 规则依据：`references/comment-idea-bank.md`（同一具体疑问出现 ≥2 位独立读者即立项，优先损失厌恶/踩坑纠偏角度，Hook 保留读者原话）。",
        "",
        "## 1. 高频痛点聚类（可直接立项的选题池）",
        "",
        "| 聚类方向 | 内容支柱 | 留言条数 | 独立读者数 | 踩坑/纠偏数 | 高频地域 | 立项建议 |",
        "|---|---|---:|---:|---:|---|---|",
    ]
    for c in report["all_clusters"]:
        reg = "、".join(c["regions"]) or "—"
        flag = "✅ 可立项" if c["ready_to_pitch"] else "观察中"
        lines.append(
            f"| {c['cluster']} | {c['pillar']} | {c['count']} | {c['unique_authors']} | {c['pitfall_or_correction_count']} | {reg} | {flag} |"
        )

    lines += ["", "## 2. 各聚类高价值读者原话（可直接做开头 Hook）", ""]
    for c in report["ready_clusters"]:
        lines.append(f"### {c['cluster']}（{c['unique_authors']} 位读者 / {c['count']} 条）")
        lines.append("")
        for h in c["sample_hooks"]:
            rep = f" → 我方答复：{h['reply_excerpt']}…" if h["reply_excerpt"] else "（待回复/观察）"
            lines.append(
                f"- `{h['entry_id']}` [{h['intent']}/{h['idea_status']}] 「{h['hook_quote']}」{rep}"
            )
        lines.append("")

    lines += ["## 3. 高价值读者纠偏与踩坑原话（近期优先）", ""]
    for x in report["high_value_corrections_pitfalls"]:
        reg = f"[{x['region']}]" if x["region"] else ""
        lines.append(
            f"- `{x['entry_id']}` ({x['created_at']}) **{x['cluster']}** {reg} [{x['intent']}]：「{x['hook_quote']}」"
        )

    lines += [
        "",
        "## 4. 地域需求分布 Top 12",
        "",
        "、".join(f"{r}({n})" for r, n in report["top_regions"]) or "暂无",
        "",
    ]
    ideas_md.parent.mkdir(parents=True, exist_ok=True)
    tmp = ideas_md.with_suffix(ideas_md.suffix + ".tmp")
    tmp.write_text("\n".join(lines), encoding="utf-8")
    os.replace(tmp, ideas_md)


def sync_all(ctx: dict[str, Any], write_md: bool = True, min_count: int = 2) -> dict:
    now_iso = _now().isoformat(timespec="seconds")
    bank = load_bank(ctx["bank_file"])
    c_arc = _ingest_raw_archive(ctx, bank, now_iso)
    c_log = _ingest_reply_log(ctx, bank, now_iso)
    c_gap = _ingest_reply_gaps(ctx, bank, now_iso)
    save_bank(ctx["bank_file"], bank)
    report = build_ideas_report(bank, min_count=min_count)
    if write_md:
        write_ideas_md(ctx["ideas_md"], report)
    return {
        "ok": True,
        "bank_file": str(ctx["bank_file"]),
        "ideas_md": str(ctx["ideas_md"]) if write_md else None,
        "total_entries": len(bank),
        "ready_clusters": len(report["ready_clusters"]),
        "from_raw_archive": c_arc,
        "from_reply_log": c_log,
        "from_reply_gaps": c_gap,
    }


def _add_common_args(p: argparse.ArgumentParser) -> None:
    p.add_argument("--config", default=None, help="xiaohongshu-ops.yaml 路径（可选）")
    p.add_argument("--data-dir", default=None, help="数据目录路径（默认自动探测 dashboard/data 或 data）")


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="评论创意库（Comment Idea Bank）管理与新选题提取工具")
    sub = ap.add_subparsers(dest="cmd", required=True)

    p_sync = sub.add_parser("sync", help="同步 reply_log / reply_gaps / raw_comments_archive 入库并刷新创意看板")
    _add_common_args(p_sync)
    p_sync.add_argument("--min-count", type=int, default=2, help="可立项独立读者下限（默认 2）")
    p_sync.add_argument("--no-md", action="store_true")

    p_ideas = sub.add_parser("ideas", help="输出高频痛点聚类与可立项新选题线索")
    _add_common_args(p_ideas)
    p_ideas.add_argument("--min-count", type=int, default=2)
    p_ideas.add_argument("--write-md", action="store_true")
    p_ideas.add_argument("--json", action="store_true")

    p_search = sub.add_parser("search", help="按关键词/聚类/地域/状态检索评论创意库")
    _add_common_args(p_search)
    p_search.add_argument("keyword", nargs="?", default="")
    p_search.add_argument("--cluster", default="")
    p_search.add_argument("--region", default="")
    p_search.add_argument("--status", default="")
    p_search.add_argument("--limit", type=int, default=20)

    p_mark = sub.add_parser("mark", help="更新某条评论的创意孵化状态")
    _add_common_args(p_mark)
    p_mark.add_argument("entry_id")
    p_mark.add_argument("--status", required=True, choices=("raw", "candidate", "pitched", "produced", "archived"))
    p_mark.add_argument("--topic-id", default="")
    p_mark.add_argument("--note", default="")

    p_stats = sub.add_parser("stats", help="查看评论创意库统计")
    _add_common_args(p_stats)

    args = ap.parse_args(argv)
    try:
        ctx = _resolve_context(args.config, args.data_dir)
    except SkillError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 2

    if args.cmd == "sync":
        res = sync_all(ctx, write_md=not args.no_md, min_count=args.min_count)
        print(json.dumps(res, ensure_ascii=False, indent=2))
        return 0

    bank = load_bank(ctx["bank_file"])
    if args.cmd == "stats":
        rep = build_ideas_report(bank)
        out = {
            "total_entries": rep["total_entries"],
            "ready_clusters": len(rep["ready_clusters"]),
            "intents": rep["intents"],
            "idea_statuses": rep["idea_statuses"],
            "top_regions": rep["top_regions"][:8],
        }
        print(json.dumps(out, ensure_ascii=False, indent=2))
        return 0

    if args.cmd == "ideas":
        rep = build_ideas_report(bank, min_count=args.min_count)
        if args.write_md:
            write_ideas_md(ctx["ideas_md"], rep)
        if args.json:
            print(json.dumps(rep, ensure_ascii=False, indent=2))
        else:
            print(f"入库总数: {rep['total_entries']} | 可立项聚类(≥{args.min_count}人): {len(rep['ready_clusters'])}")
            for c in rep["ready_clusters"]:
                print(
                    f"\n[{c['pillar']}] {c['cluster']} — {c['unique_authors']}位读者 / {c['count']}条 "
                    f"(踩坑纠偏: {c['pitfall_or_correction_count']} | 地域: {','.join(c['regions']) or '—'})"
                )
                for h in c["sample_hooks"][:3]:
                    print(f"  - {h['entry_id']} [{h['intent']}] {h['hook_quote']}")
        return 0

    if args.cmd == "search":
        kw = args.keyword.strip().lower()
        hits = []
        for r in bank.values():
            if args.cluster and args.cluster not in (r.get("topic_cluster") or ""):
                continue
            if args.region and args.region != (r.get("region") or ""):
                continue
            if args.status and args.status != (r.get("idea_status") or "raw"):
                continue
            if kw:
                hay = f"{r.get('user_comment','')} {r.get('our_reply','')} {r.get('note_title','')} {r.get('topic_cluster','')}".lower()
                if kw not in hay:
                    continue
            hits.append(r)
        hits.sort(key=lambda x: (-(x.get("idea_score") or 0), x.get("created_at") or ""))
        for r in hits[:args.limit]:
            print(f"{r['entry_id']} | {(r.get('created_at') or '')[:10]} | {r.get('topic_cluster')} | {r.get('region') or '—'} | [{r.get('intent')}/{r.get('idea_status')}]")
            print(f"  读者({r.get('author')}): {r.get('user_comment','')[:100]}")
            if r.get("our_reply"):
                print(f"  答复: {r.get('our_reply','')[:100]}")
        print(f"共命中 {len(hits)} 条（展示前 {min(len(hits), args.limit)} 条）")
        return 0

    if args.cmd == "mark":
        if args.entry_id not in bank:
            print(f"未找到 entry_id: {args.entry_id}", file=sys.stderr)
            return 1
        rec = bank[args.entry_id]
        rec["idea_status"] = args.status
        if args.topic_id:
            rec["linked_topic_id"] = args.topic_id
        if args.note:
            rec["curator_note"] = args.note
        rec["updated_at"] = _now().isoformat(timespec="seconds")
        save_bank(ctx["bank_file"], bank)
        write_ideas_md(ctx["ideas_md"], build_ideas_report(bank))
        print(json.dumps({"ok": True, "updated": rec}, ensure_ascii=False, indent=2))
        return 0

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
