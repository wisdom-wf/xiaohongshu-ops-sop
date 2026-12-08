#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""基于评论创意库（comment_bank.jsonl）与词云统计自动推荐新选题并生成多日排期。

核心规则：
  1. 需求优先：优先从「≥2 位独立读者追问」的高频痛点聚类中提炼选题，附带真实读者原话 Hook。
  2. 损失厌恶加权：踩坑/纠偏（pitfall / correction）占比高的聚类获得更高优先级。
  3. 排期纪律：遵循 xiaohongshu-ops.yaml 中的早间图文窗 / 晚间视频窗、随机分钟、同日不同题。
  4. 反同质化：图文与视频交替排布；视频自动轮换模板（默认 T1–T4，连续 3 条不重模板）。

常用命令：
  python3 scripts/plan_comment_topics.py --config xiaohongshu-ops.yaml --start-date 2026-12-12 --days 7
  python3 scripts/plan_comment_topics.py --data-dir data --start-date 2026-12-12 --days 10 --markdown data/reports/comment_schedule.md --json-out data/reports/comment_schedule.json
"""
from __future__ import annotations

import argparse
import collections
import datetime as dt
import json
import pathlib
import random
import sys
from typing import Any

from _common import SkillError, load_yaml, nested, parse_hhmm, write_json, write_text

DEFAULT_VIDEO_TEMPLATES = [
    {"id": "T1", "name": "纸面透视讲解", "best_for": "流程拆解、概念区分、避坑步骤"},
    {"id": "T2", "name": "深色立体多屏", "best_for": "金额对比、政策测算、多维对照"},
    {"id": "T3", "name": "鲜色角色叙事", "best_for": "真实案例故事、踩坑经历还原"},
    {"id": "T4", "name": "明暗快切锐评", "best_for": "高频误区辟谣、强对比反转"},
]


def _pick_random_hhmm(window: str, rng: random.Random) -> str:
    if "-" not in window:
        return "07:38"
    start_s, end_s = window.split("-", 1)
    t0, t1 = parse_hhmm(start_s), parse_hhmm(end_s)
    m0 = t0.hour * 60 + t0.minute
    m1 = t1.hour * 60 + t1.minute
    if m1 <= m0:
        chosen = m0
    else:
        chosen = rng.randint(m0, m1)
    return f"{chosen // 60:02d}:{chosen % 60:02d}"


def _load_bank_rows(bank_file: pathlib.Path) -> list[dict]:
    if not bank_file.exists():
        raise SkillError(f"comment bank not found: {bank_file} (请先运行 scripts/comment_bank.py sync)")
    rows = []
    for line in bank_file.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            rows.append(json.loads(line))
        except json.JSONDecodeError:
            continue
    return rows


def _extract_candidates(
    rows: list[dict],
    min_readers: int = 2,
    loss_aversion_boost: float = 1.5,
    wordcloud_top: list[str] | None = None,
) -> list[dict]:
    by_cluster: dict[str, list[dict]] = collections.defaultdict(list)
    for r in rows:
        if (r.get("idea_score") or 0) <= 1:
            continue
        cname = str(r.get("topic_cluster") or "其他待归类").strip()
        if cname == "其他待归类":
            continue
        by_cluster[cname].append(r)

    wc_set = set(wordcloud_top or [])
    candidates: list[dict] = []
    for cname, items in by_cluster.items():
        # 优先使用未完成制作（非 produced/archived）的条目计算新鲜需求
        active_items = [x for x in items if (x.get("idea_status") or "raw") not in ("produced", "archived")]
        pool = active_items if active_items else items
        unique_authors = len({x.get("author") for x in pool if x.get("author")})
        if unique_authors < min_readers:
            continue

        pitfall_cnt = sum(1 for x in pool if x.get("intent") in ("pitfall", "correction"))
        followup_cnt = sum(1 for x in pool if x.get("intent") == "followup")
        avg_score = sum(x.get("idea_score") or 2 for x in pool) / max(1, len(pool))
        wc_hits = sum(1 for w in wc_set if w and (w in cname or any(w in (x.get("user_comment") or "") for x in pool)))

        # 综合优先级分：独立读者数 + 损失厌恶加权（踩坑/纠偏）+ 追问深度 + 词云命中
        priority = (
            unique_authors * 2.0
            + pitfall_cnt * (1.5 * loss_aversion_boost)
            + followup_cnt * 1.0
            + avg_score * 0.8
            + min(wc_hits, 5) * 0.6
        )
        if not active_items:
            priority *= 0.4  # 已产出的旧方向降权，仅作备选

        sorted_hooks = sorted(
            pool,
            key=lambda x: (
                1 if x.get("intent") in ("pitfall", "correction") else 0,
                x.get("idea_score") or 0,
                len(x.get("user_comment") or ""),
            ),
            reverse=True,
        )
        top_hooks = [
            {
                "entry_id": x.get("entry_id", ""),
                "author": x.get("author", ""),
                "intent": x.get("intent", ""),
                "quote": x.get("hook_quote") or (x.get("user_comment") or "")[:44],
            }
            for x in sorted_hooks[:3]
        ]
        top_regions = [k for k, _ in collections.Counter(x.get("region") for x in pool if x.get("region")).most_common(3)]

        # 推荐形态：踩坑/纠偏比例高或信息密度复杂 → 优先视频；查询/退费/清单核对 → 优先图文
        prefer_format = "视频" if (pitfall_cnt >= 2 or len(pool) >= 6) else "图文"
        angle = "损失厌恶避坑（做错直接亏钱/白跑）" if pitfall_cnt > 0 else "高频疑问直答（步骤/条件清单）"

        candidates.append({
            "cluster": cname,
            "pillar": pool[0].get("pillar") or "核心内容",
            "unique_authors": unique_authors,
            "comment_count": len(pool),
            "pitfall_or_correction_count": pitfall_cnt,
            "followup_count": followup_cnt,
            "priority_score": round(priority, 2),
            "prefer_format": prefer_format,
            "angle": angle,
            "regions": top_regions,
            "sample_hooks": top_hooks,
            "has_unproduced": bool(active_items),
        })

    candidates.sort(key=lambda c: (-c["priority_score"], -c["unique_authors"], c["cluster"]))
    return candidates


def build_schedule(
    candidates: list[dict],
    start_date: dt.date,
    days: int,
    image_window: str = "07:30-08:30",
    video_window: str = "19:15-20:15",
    video_templates: list[dict] | None = None,
    skip_weekdays: set[int] | None = None,
    seed: int = 20261208,
) -> list[dict]:
    rng = random.Random(seed)
    templates = video_templates or DEFAULT_VIDEO_TEMPLATES
    skip_wd = skip_weekdays or set()

    schedule: list[dict] = []
    if not candidates:
        return schedule

    # 展开候选池：若天数 > 聚类数，允许同一高热聚类拆分为不同细分切口（避坑视频 + 清单图文）
    queue: list[dict] = []
    for c in candidates:
        queue.append({**c, "sub_angle": c["angle"], "preferred": c["prefer_format"]})
    if len(queue) < days:
        for c in candidates:
            alt_fmt = "图文" if c["prefer_format"] == "视频" else "视频"
            alt_angle = "细分清单/核对表（评论区追问延伸）" if alt_fmt == "图文" else "实操案例拆解（读者真实场景）"
            queue.append({**c, "sub_angle": alt_angle, "preferred": alt_fmt})

    recent_templates: list[str] = []
    recent_formats: list[str] = []
    q_idx = 0
    cur_date = start_date
    planned_days = 0

    while planned_days < days and q_idx < len(queue):
        if cur_date.weekday() in skip_wd:
            cur_date += dt.timedelta(days=1)
            continue

        item = queue[q_idx]
        q_idx += 1

        # 避免连续 3 天同一形态
        fmt = item["preferred"]
        if len(recent_formats) >= 2 and recent_formats[-1] == recent_formats[-2] == fmt:
            fmt = "图文" if fmt == "视频" else "视频"
        recent_formats.append(fmt)

        if fmt == "视频":
            pub_time = _pick_random_hhmm(video_window, rng)
            # 连续 3 条视频不重复模板
            avail = [t for t in templates if t["id"] not in recent_templates[-2:]] or templates
            tpl = avail[len(recent_templates) % len(avail)]
            recent_templates.append(tpl["id"])
            template_str = f"{tpl['id']}（{tpl['name']}｜适配：{tpl['best_for']}）"
            slot_reason = f"晚间黄金视频窗（{video_window} 随机分钟），承接下班后沉浸观看与完播"
        else:
            pub_time = _pick_random_hhmm(image_window, rng)
            template_str = "—（图文 6–8 卡，米白系高可读版式）"
            slot_reason = f"早间通勤图文窗（{image_window} 随机分钟），便于收藏转发"

        hook_preview = item["sample_hooks"][0]["quote"] if item["sample_hooks"] else ""
        select_reason = (
            f"评论区 {item['unique_authors']} 位独立读者追问（{item['comment_count']} 条留言，"
            f"含 {item['pitfall_or_correction_count']} 条踩坑/纠偏），优先级 {item['priority_score']}；"
            f"切入角度：{item['sub_angle']}"
        )

        schedule.append({
            "date": cur_date.isoformat(),
            "weekday": ["周一", "周二", "周三", "周四", "周五", "周六", "周日"][cur_date.weekday()],
            "publish_time": pub_time,
            "format": fmt,
            "cluster": item["cluster"],
            "pillar": item["pillar"],
            "topic_draft": f"围绕「{item['cluster']}」解决：{hook_preview[:24] or item['sub_angle']}",
            "selection_reason": select_reason,
            "schedule_reason": slot_reason,
            "video_template": template_str,
            "regions": item["regions"],
            "evidence_hooks": item["sample_hooks"],
        })
        cur_date += dt.timedelta(days=1)
        planned_days += 1

    return schedule


def render_markdown(schedule: list[dict], candidates: list[dict], start_date: str) -> str:
    lines = [
        f"# 基于评论创意库的内容策划排期（自 {start_date} 起）",
        "",
        f"> 候选达标聚类：**{len(candidates)}** 个｜已排期：**{len(schedule)}** 条｜规则：需求优先（≥2 位读者）+ 损失厌恶加权 + 图文/视频交替 + 视频模板轮换",
        "",
        "## 一、排期总表",
        "",
        "| 日期与时间 | 形式 | 选题方向与切入 | 选定原因（评论区证据） | 排期原因 | 视频模板 |",
        "|---|---|---|---|---|---|",
    ]
    for s in schedule:
        lines.append(
            f"| `{s['date']} ({s['weekday']}) {s['publish_time']}` | {s['format']} | **{s['cluster']}**<br>{s['topic_draft']} | {s['selection_reason']} | {s['schedule_reason']} | {s['video_template']} |"
        )

    lines += ["", "## 二、各排期对应的读者原话证据（可直接做开头 Hook）", ""]
    for idx, s in enumerate(schedule, 1):
        lines.append(f"### {idx}. `{s['date']} {s['publish_time']}` [{s['format']}] {s['cluster']}")
        lines.append(f"- **选定原因**：{s['selection_reason']}")
        lines.append(f"- **视频模板 / 版式**：{s['video_template']}")
        for h in s["evidence_hooks"]:
            lines.append(f"- 读者原话 `{h['entry_id']}` [{h['intent']}]：「{h['quote']}」")
        lines.append("")

    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="基于评论创意库自动推荐新选题并生成排期计划")
    ap.add_argument("--config", default=None, help="xiaohongshu-ops.yaml 路径（可选）")
    ap.add_argument("--data-dir", default=None, help="数据目录（含 comment_bank.jsonl）")
    ap.add_argument("--start-date", default=dt.date.today().isoformat(), help="排期起始日期 YYYY-MM-DD")
    ap.add_argument("--days", type=int, default=7, help="排期天数（默认 7）")
    ap.add_argument("--min-readers", type=int, default=2, help="立项最少独立读者数（默认 2）")
    ap.add_argument("--loss-aversion-boost", type=float, default=1.5, help="踩坑/纠偏损失厌恶权重倍数（默认 1.5）")
    ap.add_argument("--skip-weekdays", default="", help="跳过星期几（0=周一..6=周日，逗号分隔，如 6 表示跳过周日）")
    ap.add_argument("--seed", type=int, default=20261208, help="随机分钟种子（便于复现）")
    ap.add_argument("--markdown", default=None, help="输出 Markdown 排期文件路径")
    ap.add_argument("--json-out", default=None, help="输出 JSON 排期文件路径")
    ap.add_argument("--json", action="store_true", help="stdout 输出 JSON")
    args = ap.parse_args(argv)

    try:
        cfg = load_yaml(args.config) if args.config else {}
        base_dir = pathlib.Path(args.config).expanduser().resolve().parent if args.config else pathlib.Path.cwd()
        if args.data_dir:
            data_dir = pathlib.Path(args.data_dir).expanduser().resolve()
        else:
            dash_data = base_dir / "dashboard" / "data"
            data_dir = dash_data if dash_data.exists() else base_dir / "data"

        bank_file = data_dir / "comment_bank.jsonl"
        rows = _load_bank_rows(bank_file)

        wc_file = data_dir / "comment_wordcloud_stats.json"
        wc_top: list[str] = []
        if wc_file.exists():
            try:
                wc_data = json.loads(wc_file.read_text(encoding="utf-8"))
                wc_top = [x.get("word", "") for x in (wc_data.get("top_30") or []) if x.get("word")]
            except Exception:
                wc_top = []

        image_windows = nested(cfg, "publishing.image_windows", ["07:30-08:30"]) or ["07:30-08:30"]
        video_windows = nested(cfg, "publishing.video_windows", ["19:15-20:15"]) or ["19:15-20:15"]
        templates = nested(cfg, "comment_bank.video_templates", None) or DEFAULT_VIDEO_TEMPLATES
        min_readers = int(nested(cfg, "comment_bank.min_readers_to_pitch", args.min_readers) or args.min_readers)
        la_boost = float(nested(cfg, "comment_bank.loss_aversion_boost", args.loss_aversion_boost) or args.loss_aversion_boost)

        skip_wd: set[int] = set()
        for part in args.skip_weekdays.split(","):
            part = part.strip()
            if part.isdigit():
                skip_wd.add(int(part))

        start_d = dt.date.fromisoformat(args.start_date)
        candidates = _extract_candidates(rows, min_readers=min_readers, loss_aversion_boost=la_boost, wordcloud_top=wc_top)
        schedule = build_schedule(
            candidates,
            start_date=start_d,
            days=args.days,
            image_window=image_windows[0],
            video_window=video_windows[0],
            video_templates=templates,
            skip_weekdays=skip_wd,
            seed=args.seed,
        )
        md = render_markdown(schedule, candidates, args.start_date)
        payload = {
            "ok": True,
            "start_date": args.start_date,
            "days_requested": args.days,
            "candidates_count": len(candidates),
            "scheduled_count": len(schedule),
            "candidates": candidates,
            "schedule": schedule,
        }

        if args.markdown:
            write_text(args.markdown, md)
        if args.json_out:
            write_json(args.json_out, payload)

        if args.json:
            print(json.dumps(payload, ensure_ascii=False, indent=2))
        else:
            print(md)
        return 0
    except SkillError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
