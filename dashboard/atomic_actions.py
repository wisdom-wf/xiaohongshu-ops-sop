#!/usr/bin/env python3
"""原子化运营动作目录与双引擎执行器（本地脚本直跑 + AI 代理执行）。

设计目标：
1. 把小红书涨粉与日常运营动作拆到最小原子粒度（一次只做一件事，输入参数明确，结果可验收）。
2. 本地确定性只读/核验类原子动作（mode="script"）直接由 Python 线程跑对应项目脚本，
   秒级出步骤与结构化结果，绝不空转超时。
3. 需要操作浏览器的单点原子动作（mode="agent"）走 autoexec.py，写入明确的单条授权边界与
   红线校验，实时回写每一步 steps[] 与最终 result。
4. 所有原子指令统一记入 dashboard/data/inbox.jsonl，前端 3 秒轮询实时呈现进度与结果。
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import threading
import time
from datetime import datetime, timedelta, timezone

import _paths

ROOT = _paths.get_workspace_root()
DASH_DIR = _paths.DASHBOARD_DIR
SCRIPTS_DIR = _paths.get_skill_scripts_dir(ROOT)
INBOX_FILE = os.path.join(_paths.get_dashboard_data_dir(ROOT), "inbox.jsonl")
TZ = timezone(timedelta(hours=8))


def _now() -> datetime:
    return datetime.now(TZ)


# ===== 原子动作目录 =====
ATOMIC_CATALOG: list[dict] = [
    # --- 涨粉总盘 & 数据刷新 ---
    {
        "id": "sync_growth_audit",
        "pool": "growth",
        "name": "重算三池涨粉作战清单",
        "mode": "script",
        "risk": "read",
        "est": "2 秒",
        "description": "即时汇总三大转粉目标池（赞藏未关注/留言区/双池外联）的待办缺口，输出当下优先级最高的 Top 5 转粉对象。",
        "needs_confirm": False,
    },
    {
        "id": "fetch_account_live",
        "pool": "growth",
        "name": "采集最新账号实时数",
        "mode": "script",
        "risk": "read",
        "est": "25 秒",
        "description": "只读调用创作者中心接口，刷新总粉丝、赞藏、近 7 日浏览/点赞/收藏/评论/主页访客与完播率。",
        "needs_confirm": False,
    },
    {
        "id": "preflight_today",
        "pool": "publish",
        "name": "执行今日发布盘前闸门",
        "mode": "script",
        "risk": "read",
        "est": "3 秒",
        "description": "运行 preflight_daily.py + resume_check.py，核验今日发布包、视觉审核、平台定时挂载与缺口。",
        "needs_confirm": False,
    },
    {
        "id": "refresh_profile_notes",
        "pool": "publish",
        "name": "刷新前台已发笔记缓存",
        "mode": "script",
        "risk": "read",
        "est": "25 秒",
        "description": "运行 collect_profile_notes.py 只读拉取前台主页笔记列表，验证近期定时发布是否全部落地。",
        "needs_confirm": False,
    },
    {
        "id": "check_first_comments",
        "pool": "publish",
        "name": "巡检新帖作者首评缺口",
        "mode": "script",
        "risk": "read",
        "est": "20 秒",
        "description": "运行 check_first_comments.py 只读扫描近期已发布笔记，定位 0 评论且非成就卡的新笔记。",
        "needs_confirm": False,
    },

    # --- 目标池 ①：点赞 + 收藏未关注池 ---
    {
        "id": "scan_likers_pool",
        "pool": "liker",
        "name": "扫描赞藏未关注新线索",
        "mode": "script",
        "risk": "read",
        "est": "15 秒",
        "description": "本地脚本直跑：打开通知页「赞和收藏」页签，提取最新点赞/收藏且非粉丝的高意向用户写入目标池（只采不发，自动清标签）。",
        "needs_confirm": False,
    },
    {
        "id": "revisit_one_liker",
        "pool": "liker",
        "name": "单人赞藏回访促转粉",
        "mode": "agent",
        "risk": "write",
        "est": "1–2 分钟",
        "description": "对指定赞藏未关注用户：核验主页确实未关注 → 选 1 篇非荒地帖 → 发 1 条真诚短评（≤30字/无导流）并记台账。",
        "needs_confirm": True,
        "supports_target": True,
    },
    {
        "id": "dm_thanks_one_liker",
        "pool": "liker",
        "name": "发 1 条点赞感谢私信",
        "mode": "agent",
        "risk": "write",
        "est": "1 分钟",
        "description": "向指定点赞用户发 1 条合规去营销感谢私信（使用 yaml 模板池，日上限 3 条、30 天冷却）。",
        "needs_confirm": True,
        "supports_target": True,
    },

    # --- 目标池 ②：留言区人员转粉池 ---
    {
        "id": "scan_reply_gaps",
        "pool": "commenter",
        "name": "扫描通知页未回有效提问",
        "mode": "script",
        "risk": "read",
        "est": "25 秒",
        "description": "运行 scan_reply_gaps.py 只读扫描「评论和@」近 48h 通知流，刷新 reply_gaps.json 与 2h SLA 状态。",
        "needs_confirm": False,
    },
    {
        "id": "reply_one_comment",
        "pool": "commenter",
        "name": "回复 1 条有效留言提问",
        "mode": "agent",
        "risk": "write",
        "est": "1–2 分钟",
        "description": "到通知页核对 placeholder 绑定作者，按「具体电话 + 可照念话术 + 1个追问条件」高质量回复并写 reply_log.jsonl。",
        "needs_confirm": True,
        "supports_target": True,
    },
    {
        "id": "revisit_one_commenter",
        "pool": "commenter",
        "name": "单人留言用户主页回访转粉",
        "mode": "agent",
        "risk": "write",
        "est": "1–2 分钟",
        "description": "打开指定留言者主页核验关注关系：已是粉丝则回写已转粉；未关注则选 1 篇非荒地帖留真诚短评促进回访。",
        "needs_confirm": True,
        "supports_target": True,
    },

    # --- 目标池 ③：双池外联接触池 ---
    {
        "id": "check_outreach_plan",
        "pool": "outreach",
        "name": "核查外联配额与 24h 回扫队列",
        "mode": "script",
        "risk": "read",
        "est": "2 秒",
        "description": "运行 outreach_ledger.py status + follow_queue.py gate/pending，秒查今日剩余双池额度、窗口态与待关注名单。",
        "needs_confirm": False,
    },
    {
        "id": "collect_viral_candidates",
        "pool": "outreach",
        "name": "只读补采爆款池外联候选",
        "mode": "script",
        "risk": "read",
        "est": "35 秒",
        "description": "本地脚本直跑：只读采集最多 15 条 ≥1000 赞、非争议/悲剧的爆款候选合并入 data/outreach_queue.json，收尾自动清标签至 0。",
        "needs_confirm": False,
    },
    {
        "id": "run_follow_back_round",
        "pool": "outreach",
        "name": "执行 1 轮关注回扫（≤2 位）",
        "mode": "agent",
        "risk": "write",
        "est": "1–2 分钟",
        "description": "严格按 gate → pending → 进作者主页关注 → record 顺序，最多回扫 2 位 24h 内留言博主（静默窗自动跳过）。",
        "needs_confirm": True,
    },
    {
        "id": "run_one_outreach_round",
        "pool": "outreach",
        "name": "执行 1 轮双池外联（1同题+1爆款）",
        "mode": "agent",
        "risk": "write",
        "est": "2–3 分钟",
        "description": "在允许窗口内执行 1 轮标准外联（≤2 条，间隔 ≥10 分钟，≤30 字，过 lint 与冷却门禁，写台账并清标签至 0）。",
        "needs_confirm": True,
    },
    # --- 内容生成 & 选题制作 ---
    {
        "id": "brainstorm_topics",
        "pool": "studio",
        "name": "AI 脑暴新选题并入选题库",
        "mode": "agent",
        "risk": "read",
        "est": "1–2 分钟",
        "description": "结合评论区高频痛点、双池外联同行爆款或内容支柱缺口，按 S/A/B 标题公式产出 3–5 个可执行新选题，直接落盘到选题库（不发布）。",
        "needs_confirm": False,
    },
    {
        "id": "produce_topic",
        "pool": "studio",
        "name": "从选题库一键开始制作内容包",
        "mode": "agent",
        "risk": "write",
        "est": "3–6 分钟",
        "description": "按 xiaohongshu-ops 全套硬规则生成指定选题的发布包（图文含首图承诺句/270px/联系表/V01-V10；视频含脚本与本地预览），仅制作与质检、不自动发布。",
        "needs_confirm": True,
    },
    {
        "id": "check_topic_package",
        "pool": "studio",
        "name": "运行发布包硬门质检（秒出结果）",
        "mode": "script",
        "risk": "read",
        "est": "2 秒",
        "description": "本地直跑 check_publish_package.py --json 核验标题、数字兑现、视觉复核 V01–V10 与文件完整度，并实时回写选题库质检状态。",
        "needs_confirm": False,
    },
    {
        "id": "publish_package",
        "pool": "publish",
        "name": "上线发布 / 挂平台定时",
        "mode": "agent",
        "risk": "write",
        "est": "2–4 分钟",
        "description": "对已通过机器质检的发布包执行真实上线（挂小红书创作者中心定时发布或立即公开发布），强制回读 noteId 与 schedule_post_time 并回写台账，收尾清零标签。",
        "needs_confirm": True,
    },
]

CATALOG_BY_ID = {a["id"]: a for a in ATOMIC_CATALOG}


def _inbox_cli(*args: str) -> None:
    env = os.environ.copy()
    env["XHS_WORKSPACE"] = ROOT
    subprocess.run(
        [sys.executable, os.path.join(DASH_DIR, "inbox.py"), *args],
        cwd=ROOT, env=env, capture_output=True, text=True, timeout=30,
    )


def _resolve_script(script_rel: str) -> str | None:
    """Resolve script path across workspace, dashboard dir, and skill scripts dir."""
    if script_rel.startswith("xiaohongshu-ops/scripts/"):
        name = os.path.basename(script_rel)
        cand = os.path.join(SCRIPTS_DIR, name)
        if os.path.isfile(cand):
            return cand
    if script_rel.startswith("dashboard/"):
        name = os.path.basename(script_rel)
        for base in (os.path.join(ROOT, "dashboard"), DASH_DIR):
            cand = os.path.join(base, name)
            if os.path.isfile(cand):
                return cand
    cand = os.path.join(ROOT, script_rel)
    if os.path.isfile(cand):
        return cand
    return None


def _run_py(script_rel: str, args: list[str] | None = None, timeout: int = 180) -> tuple[int, str, str]:
    target = _resolve_script(script_rel)
    if not target:
        return 127, "", f"工作区未配置可选采集脚本 `{script_rel}`（工作台本身不绑定特定浏览器适配器，可按需接入或改由 AI 代理执行）"
    env = os.environ.copy()
    env["XHS_WORKSPACE"] = ROOT
    cmd = [sys.executable, target] + (args or [])
    proc = subprocess.run(cmd, cwd=ROOT, env=env, capture_output=True, text=True, timeout=timeout)
    return proc.returncode, (proc.stdout or "").strip(), (proc.stderr or "").strip()


def _build_agent_instruction(spec: dict, params: dict) -> str:
    aid = spec["id"]
    target_name = (params.get("target_name") or "").strip()
    target_uid = (params.get("target_uid") or "").strip()
    target_text = (params.get("target_text") or "").strip()
    note_url = (params.get("note_url") or "").strip()
    extra = (params.get("note") or "").strip()

    target_line = ""
    if target_name or target_uid:
        target_line = f"指定目标用户：{target_name or '未填'}（userId: {target_uid or '未填'}）"
        if note_url:
            target_line += f"｜参考链接：{note_url}"
        if target_text:
            target_line += f"\n对方原话/互动摘要：{target_text}"

    common_footer = (
        "\n\n执行纪律：\n"
        "- 先读 xiaohongshu-ops/SKILL.md（v1.1.4）与 xiaohongshu-ops.yaml。\n"
        "- 浏览器标签使用唯一前缀 XHS-ATOMIC-<YYYYMMDD-HHMMSS>-<seq>，结束/异常务必 cleanup_browser_tabs.py 清零。\n"
        "- 本次为用户在工作台点名并二次确认的单条原子指令，仅授权本动作范围内的单次操作，严禁超范围、严禁导流话术、严禁编造数据。\n"
        "- 完成后必须把核心证据（对象、链接、评论/回复原文、接口回执、标签残留=0）写入 inbox result 并标记 done。"
    )

    prompts = {
        "scan_likers_pool": (
            "【原子指令·只读采池】打开小红书通知页「赞和收藏」页签，抓取最新 15–20 条点赞/收藏记录，"
            "筛出不带「你的粉丝」标签的未关注用户（标出赞+收藏双行为的高意向者），"
            "只读核对 outreach_ledger.py 7天冷却，把可用候选追加到 dashboard/data/conversion_pools.json 的 imported.liker 中，"
            "并输出候选摘要表。本轮纯只读，不发评论、不关注、不私信。"
        ),
        "revisit_one_liker": (
            f"【原子指令·单人赞藏回访促转粉】{target_line or '从赞藏未关注目标池中挑选 1 位最高意向待触达用户'}\n"
            "步骤：① 检查当前不在 02:00-06:30 静默窗且冷却允许；② 打开对方主页确认按钮为「关注」（若已是粉丝则直接写 dashboard/data/conversion_pools.json 标 converted 并收尾）；"
            "③ 选 1 篇非荒地（≥1 评论）、非悼念/争议/带货的帖子，用完整 xsec_token 打开；"
            "④ 拟 1 条 ≤30 汉字真诚互动短评（无导流/无互关/无求关注），过 lint_comments.py 后发送；"
            "⑤ 记 outreach_ledger.py（round-id 用 REVISIT-...）并更新该成员状态为 contacted。"
        ),
        "dm_thanks_one_liker": (
            f"【原子指令·单人点赞感谢私信】{target_line or '从赞藏未关注目标池中选 1 位点赞用户'}\n"
            "步骤：① 核验今日 dm_thanks 未超 3 条、距上次 ≥30 分钟、同作者 30 天冷却；"
            "② 从 xiaohongshu-ops.yaml tone.dm_thanks.template_pool 选 1 条去营销化感谢语发送；"
            "③ 写入 outreach_ledger.py（--kind dm_thanks）并更新该成员状态为 contacted。"
        ),
        "reply_one_comment": (
            f"【原子指令·单条有效留言回复】{target_line or '处理 reply_gaps.json 中第 1 条待回有效提问'}\n"
            "步骤：① 在通知页「评论和@」找到该提问，点击「回复」并回读 textarea placeholder 确认含目标作者名（绑定不符立刻停止，绝不发顶层评论）；"
            "② 严格执行 12-04 实操回复三件套+转粉承接：给出具体官方电话（12333/12345）+ 可照念话术 + 1 个条件追问，并在末尾附一句合规承接（例如「这类实操清单我每周都在更新，后续办卡壳了随时回来问」，严禁写「关注我/看我主页/私信我」等导流词），不编造政策数字，站外渠道名统一写「官网入口」；"
            "③ 发送并核验 200 回执与评论数变化，记入 dashboard/data/reply_log.jsonl 并重跑 scan_reply_gaps.py。"
        ),
        "revisit_one_commenter": (
            f"【原子指令·单人留言用户主页回访转粉】{target_line or '从留言区反复提问(>=2次)或近期已回复未转粉名单选 1 位'}\n"
            "步骤：① 错峰执行（避开定时班次 00:30/12:30/20:30/22:30 前后 15 分钟），优先在进粉高峰（07:30-09:00 / 13:30-14:45 / 19:00-23:30）执行；"
            "② 打开对方主页检查关注状态：若已互关/已是粉丝，直接更新 conversion_pools.json 为 converted 并结束；"
            "③ 若未关注且有非荒地普通笔记，在允许窗口内留 1 条 ≤30 字真诚互动短评（严禁求关注/互关词），过 lint_comments.py；"
            "④ 记入 outreach_ledger.py（round-id 用 VISIT-...）并更新成员状态为 contacted。"
        ),
        "collect_viral_candidates": (
            "【原子指令·只读补采爆款池】在小红书发现页/搜索页只读采集 10–15 条 7 天内点赞 ≥1000、评论区活跃（优先生活/职场/家庭消费/搞钱防坑）、非争议/悲剧/悼念的优质爆款帖，"
            "获取完整 xsec_token 并按原帖细节拟好 ≤30 汉字短评草稿（过 lint_comments.py），合并写入 data/outreach_queue.json（kind=viral），"
            "本轮只采集建池，不发送评论。"
        ),
        "run_follow_back_round": (
            "【原子指令·单轮关注回扫】严格按顺序执行：① 检查不在 02:00-06:30 静默窗且错开定时班次前后 15 分钟；② 跑 follow_queue.py gate 和 pending；"
            "③ 对最多 2 位 24h 内待回扫博主，从 note_url 进主页核验上轮留言仍在后点击关注；"
            "④ 逐条 follow_queue.py record 回写 done/skipped，遇风控信号立即停止。"
        ),
        "run_one_outreach_round": (
            "【原子指令·单轮双池外联（1同题+1爆款）】严格按顺序执行：① 秒退检查（非 02:00-06:30 静默窗、今日 total<30、reply_gaps 已清或优先处理、无并发写者、优先打在 07:30-09:00 / 13:30-14:45 / 19:00-23:30 三大进粉峰）；"
            "② 强制从 data/outreach_queue.json 穿插执行 1 条同主题 + 1 条爆款（重启公域访客水泵；单轮最多 2 条，相邻间隔 ≥10 分钟，每条 ≤30 汉字且过 lint_comments.py 与 7 天冷却）；"
            "③ 逐条写入 outreach_ledger.py（带 --round-id）与 dashboard/data/runs.jsonl。"
        ),
        "brainstorm_topics": (
            f"【原子指令·AI 脑暴新选题入库】脑暴方向：{params.get('source_mode') or 'comments'}｜"
            f"目标类型：{params.get('kind') or '图文+视频混合'}｜目标支柱/场景：{params.get('pillar') or '不限'}｜"
            f"关键词/焦点：{params.get('keyword') or '自动读取评论区高频提问与双池外联爆款参考'}。\n"
            "执行步骤：\n"
            "1. 先读 SKILL.md 与 xiaohongshu-ops.yaml，按 S/A/B 标题公式（≤20 字、前 6 字放重点、无禁用开头）与数字独立兑现规则，产出 3–5 个具体、可立刻执行的选题；\n"
            "2. 结合 dashboard/data/reply_gaps.json、reply_log.jsonl 与 data/outreach_queue.json 中的真实痛点/同行高赞参考，不编造数字；\n"
            "3. 每条选题通过 python3 调用 dashboard/content_studio.py 的 create_topic(...) 写入 dashboard/data/topics.json（stage='idea'）；\n"
            "4. 本轮纯策划，不发布、不评论、不产生付费生成；把新增选题清单写入 inbox result。"
        ),
        "produce_topic": (
            f"【原子指令·选题一键开始制作】选题 ID：{params.get('topic_id') or '未指定'}｜"
            f"标题：{params.get('title') or target_name or '未指定'}｜"
            f"笔记类型：{'视频 (video)' if params.get('kind') == 'video' else '图文 (image)'}｜"
            f"支柱/场景：{params.get('pillar') or '—'} / {params.get('scene') or '—'}\n"
            f"首图承诺句：{params.get('promise') or '请按规则先写完整承诺句'}\n"
            f"痛点/参考钩子：{params.get('hook') or params.get('source_ref') or '—'}\n"
            f"目标发布包目录：{params.get('package') or '请在 publish/ 下按规范新建目录'}\n"
            + (
                "严格按 SKILL.md 与 references/content-quality.md 制作视频发布包：旁白使用高质量自然 TTS（严禁系统机械音），"
                "竖屏底部必须叠加深色渐变托底且内嵌字幕 MarginV ≥ 460，运行 scripts/video_bottom_scrim.py check 确认白字对比度 ≥4.5:1 "
                "并运行 check_publish_package.py --kind video --json 确认 ok:true，"
                if params.get("kind") == "video"
                else "严格按 SKILL.md 与 references/image-visual-rules.md 产出图文发布包并运行 check_publish_package.py --kind image --json 确认 ok:true，"
            )
            + "随后回写 dashboard/data/topics.json（package 与 stage='ready'）；**停在质检完成，严禁自动发布**。"
        ),
        "publish_package": (
            f"【原子指令·发布包上线（{'挂平台定时' if params.get('publish_mode') != 'now' else '立即公开发布'}）】\n"
            f"选题 ID：{params.get('topic_id') or '未绑定'}｜发布包：{params.get('package')}｜"
            f"类型：{'视频 (video)' if params.get('kind') == 'video' else '图文 (image)'}｜"
            f"标题：{params.get('title') or target_name}\n"
            + (
                f"目标定时时间：{params.get('scheduled_date')} {params.get('scheduled_time')}\n"
                if params.get("publish_mode") != "now"
                else "发布方式：立即公开发布\n"
            )
            + "严格按 SKILL.md 与 references/publish-runbook.md 执行（用户在工作台二次确认单条上线授权）：\n"
            "1. 前置硬检：确认 check_publish_package.py ok:true，只读核对平台定时池/已发列表无同标题或同槽位重复；\n"
            "2. 使用受控前缀 XHS-PUB-<YYYYMMDD-HHMMSS>-<seq> 上传成片 mp4 或正文卡片 PNG，按发布包 title.txt / body.txt 准确填写；\n"
            "3. 提交后回读真实 noteId（定时模式同时回读 schedule_post_time），回写 dashboard/data/platform_schedules.jsonl 与 topics.json，收尾清零浏览器标签。"
        ),
    }
    base = prompts.get(aid, spec["description"])
    if extra:
        base += f"\n补充说明：{extra}"
    return base + common_footer


def execute_script_action(tid: str, action_id: str, params: dict) -> None:
    """在后台线程直接运行本地确定性原子脚本，并实时回写步骤与结构化结果。"""
    t0 = time.time()
    try:
        _inbox_cli("start", tid, f"开始执行本地原子指令 [{action_id}]")

        if action_id == "sync_growth_audit":
            _inbox_cli("step", tid, "正在聚合三大转粉目标池与账号漏斗数据…", "--kind", "info")
            import conversion_pools
            cp = conversion_pools.build_conversion_pools()
            ns = cp["north_star"]
            sd = ns["seven_day"]
            lp = cp["pools"]["liker"]
            cmp_ = cp["pools"]["commenter"]
            op = cp["pools"]["outreach"]
            top_likers = [m["name"] for m in lp["members"] if m["stage"] == "pending"][:5]
            top_cmts = [f"{m['name']}({'待回' if m['stage']=='pending' else '待回访'})" for m in cmp_["members"] if m["stage"] in ("pending", "replied")][:5]
            top_out = [m["name"] for m in op["members"] if m["stage"] == "pending"][:5]
            lines = [
                f"【涨粉北极星快照】当前粉丝 {ns['followers_total']} / 目标 {ns['goal_fans']}（差 {ns['gap_fans']}）",
                f"近7日漏斗：浏览 {sd['views']} → 赞 {sd['likes']} + 藏 {sd['collects']}（{sd['like_plus_collect']}）+ 评 {sd['comments']} → 访客 {sd['profile_visits']} → 净涨粉 {sd['net_follows']}",
                "",
                f"① 赞藏未关注池：入池 {lp['tracked_total']} 人｜待回访 {lp['counts']['pending']}（高意向赞+藏 {lp['counts']['high_intent_pending']}）｜已触达 {lp['counts']['contacted']+lp['counts']['followed']}｜已转粉 {lp['counts']['converted']}（{lp['convert_rate_pct']}%）",
                f"   优先回访：{'、'.join(top_likers) or '无待办'}",
                f"② 留言区人员池：入池 {cmp_['tracked_total']} 人｜待回复 {cmp_['counts']['pending']}｜已回复待回访 {cmp_['counts']['replied']}｜已回访 {cmp_['counts']['contacted']}｜已转粉 {cmp_['counts']['converted']}（{cmp_['convert_rate_pct']}%）",
                f"   优先跟进：{'、'.join(top_cmts) or '无待办'}",
                f"③ 双池外联接触池：独立接触 {op['tracked_total']} 人（近7日 {op['unique_7d']}）｜24h待回扫 {op['counts']['pending']}｜已关注 {op['counts']['followed']}｜待发队列爆款 {op['queue_viral']} 条",
                f"   优先回扫：{'、'.join(top_out) or '无24h待回扫'}",
            ]
            _inbox_cli("step", tid, "三池聚合与优先级排序完成", "--kind", "ok")
            _inbox_cli("result", tid, "\n".join(lines))
            _inbox_cli("done", tid, f"重算完成（耗时 {time.time()-t0:.1f}s）")
            return

        if action_id == "fetch_account_live":
            _inbox_cli("step", tid, "调用 dashboard/fetch_account_live.py --json 采集创作者中心实时数…", "--kind", "info")
            rc, out, err = _run_py("dashboard/fetch_account_live.py", ["--json"], timeout=180)
            tail = (out.splitlines()[-1] if out else err[:300])
            if rc == 0:
                try:
                    j = json.loads(tail)
                    summary = (
                        f"采集成功 @ {j.get('at')}\n"
                        f"总粉丝：{j.get('followers_total')}｜获赞藏：{j.get('faved_total')}\n"
                        f"近7日({j.get('period_start')}~{j.get('period_end')})：浏览 {j.get('period_views')} / 赞 {j.get('period_likes')} / 藏 {j.get('period_collects')} / 评 {j.get('period_comments')} / 访客 {j.get('period_profile_visits')} / 净涨粉 {j.get('period_net_follows')}"
                    )
                except Exception:
                    summary = tail or "采集完成"
                _inbox_cli("step", tid, "实时账号数据已落盘", "--kind", "ok")
                _inbox_cli("result", tid, summary)
                _inbox_cli("done", tid, f"采集完成（{time.time()-t0:.1f}s）")
            else:
                _inbox_cli("step", tid, f"采集返回非零退出码 {rc}", "--kind", "err")
                _inbox_cli("fail", tid, f"采集失败(rc={rc})：{(err or out)[:400]}")
            return

        if action_id == "scan_reply_gaps":
            _inbox_cli("step", tid, "运行 dashboard/scan_reply_gaps.py 扫描通知页近 48h 有效提问…", "--kind", "info")
            rc, out, err = _run_py("dashboard/scan_reply_gaps.py", ["--json"], timeout=180)
            if rc == 0:
                _inbox_cli("step", tid, "通知页扫描完成，已更新 reply_gaps.json", "--kind", "ok")
                _inbox_cli("result", tid, (out or "扫描完成")[-1200:])
                _inbox_cli("done", tid, f"扫描完成（{time.time()-t0:.1f}s）")
            else:
                _inbox_cli("fail", tid, f"扫描失败(rc={rc})：{(err or out)[:400]}")
            return

        if action_id == "check_first_comments":
            _inbox_cli("step", tid, "运行 dashboard/check_first_comments.py --json 巡检首评缺口…", "--kind", "info")
            rc, out, err = _run_py("dashboard/check_first_comments.py", ["--json"], timeout=180)
            if rc == 0:
                _inbox_cli("step", tid, "首评缺口巡检完成", "--kind", "ok")
                _inbox_cli("result", tid, (out or "巡检完成")[-1200:])
                _inbox_cli("done", tid, f"巡检完成（{time.time()-t0:.1f}s）")
            else:
                _inbox_cli("fail", tid, f"巡检失败(rc={rc})：{(err or out)[:400]}")
            return

        if action_id == "refresh_profile_notes":
            _inbox_cli("step", tid, "运行 dashboard/collect_profile_notes.py 刷新前台主页笔记缓存…", "--kind", "info")
            rc, out, err = _run_py("dashboard/collect_profile_notes.py", [], timeout=180)
            if rc == 0:
                _inbox_cli("step", tid, "前台缓存已刷新", "--kind", "ok")
                _inbox_cli("result", tid, (out or "刷新完成")[-1200:])
                _inbox_cli("done", tid, f"刷新完成（{time.time()-t0:.1f}s）")
            else:
                _inbox_cli("fail", tid, f"刷新失败(rc={rc})：{(err or out)[:400]}")
            return

        if action_id == "check_outreach_plan":
            _inbox_cli("step", tid, "查询今日外联配额与 24h 关注回扫门禁…", "--kind", "info")
            _, out1, _ = _run_py("xiaohongshu-ops/scripts/outreach_ledger.py", ["status", "--config", "xiaohongshu-ops.yaml"], timeout=30)
            _, out2, _ = _run_py("xiaohongshu-ops/scripts/follow_queue.py", ["gate", "--config", "xiaohongshu-ops.yaml"], timeout=30)
            _, out3, _ = _run_py("xiaohongshu-ops/scripts/follow_queue.py", ["pending", "--config", "xiaohongshu-ops.yaml"], timeout=30)
            _inbox_cli("step", tid, "配额与回扫队列核验完成", "--kind", "ok")
            _inbox_cli("result", tid, f"【外联配额】\n{out1}\n\n【关注门禁】\n{out2}\n\n【24h待回扫】\n{out3}"[:2500])
            _inbox_cli("done", tid, f"核查完成（{time.time()-t0:.1f}s）")
            return

        if action_id == "scan_likers_pool":
            _inbox_cli("step", tid, "运行 tools/scan_likers_pool.py 只读扫描通知页赞和收藏新线索…", "--kind", "info")
            rc, out, err = _run_py("tools/scan_likers_pool.py", [], timeout=120)
            if rc == 0:
                _inbox_cli("step", tid, "赞藏未关注新线索已入池且受控标签清零", "--kind", "ok")
                _inbox_cli("result", tid, (out or "扫描完成")[-1800:])
                _inbox_cli("done", tid, f"赞藏池扫描完成（{time.time()-t0:.1f}s）")
            else:
                _inbox_cli("fail", tid, f"扫描失败(rc={rc})：{(err or out)[:400]}")
            return

        if action_id == "collect_viral_candidates":
            _inbox_cli("step", tid, "运行 tools/collect_viral_candidates.py 只读补采爆款池候选…", "--kind", "info")
            rc, out, err = _run_py("tools/collect_viral_candidates.py", [], timeout=180)
            if rc == 0:
                _inbox_cli("step", tid, "爆款池补采完成且受控标签已清零", "--kind", "ok")
                _inbox_cli("result", tid, (out or "补采完成")[-1800:])
                _inbox_cli("done", tid, f"爆款池补采完成（{time.time()-t0:.1f}s）")
            else:
                _inbox_cli("fail", tid, f"补采失败(rc={rc})：{(err or out)[:400]}")
            return

        if action_id == "preflight_today":
            today = _now().strftime("%Y-%m-%d")
            _inbox_cli("step", tid, f"执行 {today} 配置体检与盘前门禁核查…", "--kind", "info")
            _, out0, err0 = _run_py("xiaohongshu-ops/scripts/doctor.py", ["--config", "xiaohongshu-ops.yaml"], timeout=60)
            parts = [f"【doctor 体检】\n{out0 or err0}"]
            if _resolve_script("xiaohongshu-ops/scripts/preflight_daily.py"):
                plan_rel = "data/exec_schedule.json" if os.path.isfile(os.path.join(ROOT, "data", "exec_schedule.json")) else "运营秘籍/知识库/exec_schedule_2026-11.json"
                _, out1, _ = _run_py("xiaohongshu-ops/scripts/preflight_daily.py", ["--date", today, "--plan", plan_rel, "--config", "xiaohongshu-ops.yaml", "--json"], timeout=60)
                parts.append(f"【preflight_daily】\n{out1}")
            _inbox_cli("step", tid, "盘前脚本执行完毕", "--kind", "ok")
            _inbox_cli("result", tid, "\n\n".join(parts)[:2500])
            _inbox_cli("done", tid, f"盘前核查完成（{time.time()-t0:.1f}s）")
            return

        if action_id == "check_topic_package":
            pkg = (params.get("package") or "").strip().strip("/")
            kind = (params.get("kind") or "image").strip().lower()
            topic_id = (params.get("topic_id") or "").strip()
            if not pkg:
                _inbox_cli("fail", tid, "缺少发布包路径（package），请先为该选题绑定 publish/<slug> 目录")
                return
            _inbox_cli("step", tid, f"运行 check_publish_package.py 校验 {pkg}（类型：{kind}）…", "--kind", "info")
            rc, out, err = _run_py(
                "xiaohongshu-ops/scripts/check_publish_package.py",
                [pkg, "--config", "xiaohongshu-ops.yaml", "--kind", kind, "--json"],
                timeout=60,
            )
            parsed = {}
            try:
                parsed = json.loads(out) if out else {}
            except Exception:
                parsed = {"ok": rc == 0, "raw": (out or err)[:600]}
            import content_studio
            ok_flag = bool(parsed.get("ok"))
            errs = parsed.get("errors") or []
            warns = parsed.get("warnings") or []
            content_studio.save_qc_cache(pkg, {
                "ok": ok_flag,
                "errors": errs,
                "warnings": warns,
                "kind": kind,
            })
            if topic_id and ok_flag:
                content_studio.update_topic(topic_id, {"stage": "ready"})
            summary_lines = [
                f"发布包：{pkg}（{kind}）",
                f"质检结论：{'✅ PASS（ok: true）' if ok_flag else '❌ FAIL（存在阻断项）'}",
                f"Error：{len(errs)} 项｜Warning：{len(warns)} 项",
            ]
            for e in errs[:6]:
                summary_lines.append(f"  [ERR] {e.get('message') if isinstance(e, dict) else e}")
            for w in warns[:4]:
                summary_lines.append(f"  [WARN] {w.get('message') if isinstance(w, dict) else w}")
            _inbox_cli("step", tid, "质检结果已实时回写选题库", "--kind", "ok" if ok_flag else "warn")
            _inbox_cli("result", tid, "\n".join(summary_lines))
            _inbox_cli("done", tid, f"质检完成：{'通过' if ok_flag else '未过'}（{time.time()-t0:.1f}s）")
            return

        _inbox_cli("fail", tid, f"未知脚本原子动作：{action_id}")
    except subprocess.TimeoutExpired:
        _inbox_cli("step", tid, "执行超时", "--kind", "err")
        _inbox_cli("fail", tid, f"本地脚本原子动作 {action_id} 执行超时")
    except Exception as exc:
        _inbox_cli("step", tid, f"执行异常：{exc}", "--kind", "err")
        _inbox_cli("fail", tid, f"{type(exc).__name__}: {exc}")


def dispatch_atomic(action_id: str, params: dict | None, append_inbox_fn, trigger_agent_fn) -> dict:
    """下发一条原子指令：写入 inbox.jsonl 并按 mode 派发给本地脚本引擎或 AI 执行器。"""
    spec = CATALOG_BY_ID.get(action_id)
    if not spec:
        return {"ok": False, "error": f"未注册的原子动作：{action_id}"}
    params = params or {}

    target_name = (params.get("target_name") or "").strip()
    display_title = f"{spec['name']}" + (f" → {target_name}" if target_name else "")
    text = (
        _build_agent_instruction(spec, params)
        if spec["mode"] == "agent"
        else f"【原子指令】{display_title}\n{spec['description']}"
    )

    pool_tag_map = {"growth": "涨粉", "liker": "赞藏池", "commenter": "留言池", "outreach": "外联池", "publish": "发布", "studio": "内容生成"}
    rec = {
        "id": "t" + _now().strftime("%Y%m%d%H%M%S%f"),
        "at": _now().isoformat(),
        "text": text,
        "display_title": display_title,
        "action_id": spec["id"],
        "action_pool": spec["pool"],
        "action_mode": spec["mode"],
        "action_risk": spec["risk"],
        "target_name": target_name or None,
        "target_uid": (params.get("target_uid") or "").strip() or None,
        "topic_id": (params.get("topic_id") or "").strip() or None,
        "authorized_atomic": True,
        "priority": "high" if spec["risk"] == "write" else "normal",
        "tag": pool_tag_map.get(spec["pool"], "原子动作"),
        "due": None,
        "done": False,
        "status": "pending",
        "steps": [{
            "at": _now().isoformat(),
            "text": f"工作台下发原子指令「{display_title}」（引擎：{'本地直跑' if spec['mode']=='script' else 'AI代理'}）",
            "kind": "start",
        }],
    }
    append_inbox_fn(rec)

    if spec["mode"] == "script":
        threading.Thread(
            target=execute_script_action,
            args=(rec["id"], spec["id"], params),
            name=f"atomic-{rec['id']}",
            daemon=True,
        ).start()
    else:
        trigger_agent_fn(rec["id"])

    return {
        "ok": True,
        "item": rec,
        "mode": spec["mode"],
        "note": f"已下发「{display_title}」，正在{'本地直跑' if spec['mode']=='script' else '后台执行器'}推进",
    }
