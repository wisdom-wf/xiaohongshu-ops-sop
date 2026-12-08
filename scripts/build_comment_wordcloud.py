#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""基于评论创意库（comment_bank.jsonl）生成读者关注词云图与高频词统计。

特性：
  - 只取真实读者留言（user_comment），剔除作者答复、纯致谢、表情码与泛停用词
  - 按「文档频次（出现在多少条评论中）」加权，避免单条刷屏扭曲词云
  - 支持通过 xiaohongshu-ops.yaml 的 comment_bank.wordcloud 自定义垂类专词、同义归一、停用词与语义四色
  - 优雅降级：已装 jieba 时自动用结巴分词，否则回退内置中文切词；已装 Pillow 时渲染 2000×1260 高清 PNG（零重叠螺旋碰撞排版），未装 Pillow 时仍输出完整 JSON 词频报告

常用命令：
  python3 scripts/build_comment_wordcloud.py --config xiaohongshu-ops.yaml
  python3 scripts/build_comment_wordcloud.py --input data/comment_bank.jsonl --out-png data/reports/wordcloud.png --out-json data/comment_wordcloud_stats.json
"""
from __future__ import annotations

import argparse
import collections
import datetime as dt
import json
import math
import os
import pathlib
import random
import re
import sys
from typing import Any

from _common import SkillError, load_yaml, nested

try:
    import jieba  # type: ignore
except ImportError:
    jieba = None

try:
    from PIL import Image, ImageDraw, ImageFont  # type: ignore
except ImportError:
    Image = ImageDraw = ImageFont = None

FONT_CANDIDATES = [
    "/System/Library/Fonts/Hiragino Sans GB.ttc",
    "/System/Library/Fonts/STHeiti Medium.ttc",
    "/System/Library/Fonts/PingFang.ttc",
    "/usr/share/fonts/opentype/noto/NotoSansCJK-Bold.ttc",
    "/usr/share/fonts/truetype/wqy/wqy-zenhei.ttc",
    "C:/Windows/Fonts/msyhbd.ttc",
    "C:/Windows/Fonts/msyh.ttc",
]

DEFAULT_STOPWORDS = {
    "的", "了", "是", "我", "你", "他", "她", "它", "们", "在", "有", "和", "就", "不", "人",
    "都", "一", "一个", "上", "也", "很", "到", "说", "要", "去", "会", "着", "没有", "看",
    "好", "自己", "这", "那", "这个", "那个", "什么", "怎么", "可以", "请问", "谢谢", "感谢",
    "你好", "您好", "一下", "还是", "就是", "现在", "已经", "如果", "因为", "所以", "但是",
    "不过", "然后", "或者", "比如", "不是", "不能", "不要", "不会", "还有", "还能", "知道",
    "意思", "时候", "问题", "情况", "地方", "政策", "东西", "事情", "大家", "感觉", "觉得",
    "真的", "确实", "应该", "需要", "想要", "想问", "问下", "问一下", "咨询", "回复", "评论",
    "作者", "博主", "老师", "二级评论", "哈哈", "哈哈哈", "呜呜", "哎呀", "嗯嗯", "好的",
    "收到", "明白", "了解", "学习", "收藏", "支持", "加油", "今年", "明年", "去年", "个月",
    "一年", "两年", "三年", "几个月", "多少", "哪里", "哪儿", "这边", "那边", "这里", "那里",
    "以前", "以后", "之后", "之前", "期间", "开始", "一直", "一样", "不同", "可能", "大概",
    "其实", "反正", "只是", "只能", "只要", "只有", "而且", "并且", "另外", "同时", "最后",
    "直接", "出来", "进去", "过来", "过去", "起来", "下来", "回来", "回去", "有人", "没人",
    "个人", "别人", "人家", "咱们", "我们", "你们", "他们", "她们", "这种", "那种", "这样",
    "那样", "这么", "那么", "非常", "特别", "比较", "有点", "一点", "一些", "很多", "好多",
    "所有", "全部", "每个", "各个", "其他", "其它", "本来", "原来", "请问下", "帮我", "帮忙",
    "告诉", "一天", "一次", "一定", "一般", "为什么", "怎么样", "怎么办", "能不能", "是不是",
    "有没有", "要不要", "可不可以", "算不算", "行不行", "对不对", "好不好", "多谢", "感恩",
    "麻烦", "打扰", "实在", "实用", "有用", "不错", "厉害", "专业", "清楚", "详细", "谢谢您",
    "生活", "工作", "时间", "今天", "昨天", "明天", "最近", "目前", "当时", "前面", "后面",
    "上面", "下面", "里面", "外面", "左右", "差不多", "例如", "等等", "的话", "之类", "方面",
    "原因", "结果", "方法", "办法", "内容", "笔记", "视频", "图文", "主页", "关注", "点赞",
    "转发", "私信", "消息", "非常感谢",
}

COLOR_MAP = {
    "pain": "#B23A2A",    # 砖红：核心痛点 / 价值 / 收益
    "action": "#1D3557",  # 深墨蓝：高频动作 / 条件 / 疑问焦点
    "context": "#1B6B63", # 青绿：地域 / 渠道 / 场景 / 人群
    "other": "#8C5E1A",   # 暖赭：其他高频关注词
}


def _clean_comment(s: str) -> str:
    s = str(s or "")
    s = re.sub(r"^回复\s+[^：:]+[：:]\s*", "", s)
    s = re.sub(r"（二级评论[^）]*）", "", s)
    s = re.sub(r"（[^）]*巡检[^）]*）", "", s)
    s = re.sub(r"\[[^\]]{1,8}R?\]", " ", s)
    s = re.sub(r"https?://\S+", " ", s)
    return s.strip()


def _fallback_tokenize(text: str, custom_terms: list[str]) -> list[str]:
    """未安装 jieba 时的零依赖中文切词回退：优先匹配自定义专词，再按标点切分并提取 2-4 字词。"""
    tokens: list[str] = []
    remaining = text
    for term in sorted(custom_terms, key=len, reverse=True):
        if term and term in remaining:
            tokens.append(term)
            remaining = remaining.replace(term, " ")
    for chunk in re.split(r"[\s，。！？!?、；;：:（）()【】\[\]\"'“”‘’\-—/]+", remaining):
        chunk = chunk.strip()
        if len(chunk) < 2:
            continue
        if len(chunk) <= 4:
            tokens.append(chunk)
        else:
            # 滑动窗口取 2 字与 3 字候选片段
            for i in range(0, len(chunk) - 1, 2):
                seg = chunk[i:i + 2]
                if len(seg) == 2:
                    tokens.append(seg)
    return tokens


def extract_frequencies(
    rows: list[dict],
    custom_terms: list[str] | None = None,
    synonyms: dict[str, str] | None = None,
    extra_stopwords: set[str] | None = None,
    keep_numbers: set[str] | None = None,
) -> tuple[collections.Counter, int, int]:
    terms = [t.strip() for t in (custom_terms or []) if t and t.strip()]
    syn = synonyms or {}
    stops = DEFAULT_STOPWORDS | (extra_stopwords or set())
    keep_nums = keep_numbers or set()

    if jieba is not None:
        for term in terms:
            jieba.add_word(term, freq=50000)

    authors = {r.get("author") for r in rows if r.get("author")}
    freq: collections.Counter = collections.Counter()

    for r in rows:
        text = _clean_comment(r.get("user_comment") or "")
        if not text:
            continue
        raw_tokens = list(jieba.cut(text)) if jieba is not None else _fallback_tokenize(text, terms)
        seen_in_doc: set[str] = set()
        for tok in raw_tokens:
            w = tok.strip()
            if not w or len(w) < 2 or w in stops:
                continue
            if re.fullmatch(r"[\W_]+", w):
                continue
            if re.fullmatch(r"\d+", w) and w not in keep_nums:
                continue
            w = syn.get(w, w)
            if w in stops:
                continue
            seen_in_doc.add(w)
        for w in seen_in_doc:
            freq[w] += 1

    return freq, len(rows), len(authors)


def _find_font(explicit: str | None) -> str | None:
    if explicit and os.path.exists(explicit):
        return explicit
    for p in FONT_CANDIDATES:
        if os.path.exists(p):
            return p
    return None


def _categorize(word: str, categories: dict[str, set[str]]) -> str:
    for cat in ("pain", "action", "context"):
        if word in categories.get(cat, set()):
            return cat
    return "other"


def render_wordcloud_png(
    freq: collections.Counter,
    total_rows: int,
    total_authors: int,
    out_path: pathlib.Path,
    title: str,
    subtitle: str,
    categories: dict[str, set[str]],
    max_words: int = 95,
    font_path: str | None = None,
    seed: int = 20261208,
) -> list[dict]:
    if Image is None:
        raise SkillError("Pillow 未安装，无法渲染 PNG（可运行 pip install pillow；JSON 统计已正常输出）")
    resolved_font = _find_font(font_path)
    if not resolved_font:
        raise SkillError("未找到可用的中文字体，请通过 --font 指定 TTF/TTC 字体路径")

    W, H = 2000, 1260
    BG = "#FFF9EC"
    img = Image.new("RGB", (W, H), BG)
    draw = ImageDraw.Draw(img)

    f_title = ImageFont.truetype(resolved_font, 52)
    f_sub = ImageFont.truetype(resolved_font, 26)
    f_leg = ImageFont.truetype(resolved_font, 24)
    f_foot = ImageFont.truetype(resolved_font, 22)

    draw.rectangle([72, 54, 84, 146], fill="#B23A2A")
    draw.text((104, 52), title, font=f_title, fill="#1D3557")
    draw.text((104, 118), subtitle, font=f_sub, fill="#5C6470")
    draw.line([(72, 168), (W - 72, 168)], fill="#E2D9C8", width=2)

    cx, cy = W // 2, 660
    left_b, top_b, right_b, bot_b = 85, 192, W - 85, 1135

    CELL = 4
    gw, gh = W // CELL, H // CELL
    occ = bytearray(gw * gh)

    def can_place(x0: int, y0: int, x1: int, y1: int) -> bool:
        if x0 < left_b or y0 < top_b or x1 > right_b or y1 > bot_b:
            return False
        gx0, gy0 = x0 // CELL, y0 // CELL
        gx1, gy1 = (x1 + CELL - 1) // CELL, (y1 + CELL - 1) // CELL
        for gy in range(gy0, gy1):
            row_off = gy * gw
            for gx in range(gx0, gx1):
                if occ[row_off + gx]:
                    return False
        return True

    def mark_occ(x0: int, y0: int, x1: int, y1: int) -> None:
        gx0, gy0 = max(0, x0 // CELL), max(0, y0 // CELL)
        gx1, gy1 = min(gw, (x1 + CELL - 1) // CELL), min(gh, (y1 + CELL - 1) // CELL)
        for gy in range(gy0, gy1):
            row_off = gy * gw
            for gx in range(gx0, gx1):
                occ[row_off + gx] = 1

    top_words = freq.most_common(max_words)
    if not top_words:
        raise SkillError("评论区未提取到有效词频，无法生成词云")
    max_f = top_words[0][1]
    min_f = top_words[-1][1]

    rng = random.Random(seed)
    placed: list[dict] = []

    for idx, (word, count) in enumerate(top_words):
        ratio = (math.log1p(count) - math.log1p(min_f)) / max(1e-6, (math.log1p(max_f) - math.log1p(min_f)))
        font_size = int(28 + ratio * 84)
        if len(word) >= 5 and font_size > 82:
            font_size = 82
        if idx == 0:
            font_size = min(110, font_size)

        font = ImageFont.truetype(resolved_font, font_size)
        bbox = draw.textbbox((0, 0), word, font=font)
        tw, th = bbox[2] - bbox[0], bbox[3] - bbox[1]
        pad_x, pad_y = max(10, font_size // 6), max(8, font_size // 7)

        cat = _categorize(word, categories)
        color = COLOR_MAP[cat]

        angle = rng.uniform(0, 2 * math.pi)
        found = False
        for step in range(2800):
            r = 2.6 * (step ** 0.72)
            px = int(cx + r * 1.55 * math.cos(angle) - tw / 2)
            py = int(cy + r * 0.88 * math.sin(angle) - th / 2)
            if can_place(px - pad_x, py - pad_y, px + tw + pad_x, py + th + pad_y):
                draw.text((px - bbox[0], py - bbox[1]), word, font=font, fill=color)
                mark_occ(px - pad_x, py - pad_y, px + tw + pad_x, py + th + pad_y)
                placed.append({"word": word, "count": count, "category": cat, "font_size": font_size})
                found = True
                break
            angle += 0.28
        if not found and font_size > 34:
            fs2 = max(26, int(font_size * 0.72))
            font2 = ImageFont.truetype(resolved_font, fs2)
            bbox2 = draw.textbbox((0, 0), word, font=font2)
            tw2, th2 = bbox2[2] - bbox2[0], bbox2[3] - bbox2[1]
            angle = rng.uniform(0, 2 * math.pi)
            for step in range(2200):
                r = 2.8 * (step ** 0.72)
                px = int(cx + r * 1.55 * math.cos(angle) - tw2 / 2)
                py = int(cy + r * 0.88 * math.sin(angle) - th2 / 2)
                if can_place(px - 8, py - 6, px + tw2 + 8, py + th2 + 6):
                    draw.text((px - bbox2[0], py - bbox2[1]), word, font=font2, fill=color)
                    mark_occ(px - 8, py - 6, px + tw2 + 8, py + th2 + 6)
                    placed.append({"word": word, "count": count, "category": cat, "font_size": fs2})
                    break
                angle += 0.30

    draw.line([(72, 1158), (W - 72, 1158)], fill="#E2D9C8", width=2)
    legends = [
        ("#B23A2A", "核心痛点/价值词"),
        ("#1D3557", "高频动作/疑问焦点"),
        ("#1B6B63", "地域/场景/人群词"),
        ("#8C5E1A", "其他高频关注词"),
    ]
    lx = 80
    for col, label in legends:
        draw.ellipse([lx, 1184, lx + 16, 1200], fill=col)
        draw.text((lx + 24, 1180), label, font=f_leg, fill="#3D4450")
        lx += 24 + int(draw.textlength(label, font=f_leg)) + 30

    foot = "数据源：comment_bank.jsonl（仅读者原话）"
    fw = int(draw.textlength(foot, font=f_foot))
    draw.text((W - 80 - fw, 1182), foot, font=f_foot, fill="#7A828E")

    out_path.parent.mkdir(parents=True, exist_ok=True)
    img.save(out_path, "PNG", optimize=True)
    return placed


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="基于评论创意库生成读者关注词云 PNG 与高频词统计 JSON")
    ap.add_argument("--config", default=None, help="xiaohongshu-ops.yaml 路径（可选）")
    ap.add_argument("--input", default=None, help="comment_bank.jsonl 路径（默认自动定位）")
    ap.add_argument("--out-png", default=None, help="输出词云 PNG 路径")
    ap.add_argument("--out-json", default=None, help="输出高频词 JSON 路径")
    ap.add_argument("--title", default=None, help="词云图主标题")
    ap.add_argument("--subtitle", default=None, help="词云图副标题")
    ap.add_argument("--max-words", type=int, default=95, help="词云最多词数（默认 95）")
    ap.add_argument("--font", default=None, help="指定中文字体路径（可选，默认自动探测系统字体）")
    ap.add_argument("--no-png", action="store_true", help="仅生成 JSON 词频统计，不渲染 PNG")
    args = ap.parse_args(argv)

    try:
        cfg: dict[str, Any] = load_yaml(args.config) if args.config else {}
        base_dir = pathlib.Path(args.config).expanduser().resolve().parent if args.config else pathlib.Path.cwd()
        dash_data = base_dir / "dashboard" / "data"
        data_dir = dash_data if dash_data.exists() else base_dir / "data"

        bank_path = pathlib.Path(args.input).expanduser().resolve() if args.input else data_dir / "comment_bank.jsonl"
        if not bank_path.exists():
            raise SkillError(f"comment bank not found: {bank_path}")

        rows = [json.loads(l) for l in bank_path.read_text(encoding="utf-8").splitlines() if l.strip()]
        wc_cfg = nested(cfg, "comment_bank.wordcloud", {}) or {}
        custom_terms = list(wc_cfg.get("custom_terms") or [])
        # 把 comment_bank.tag_keywords 也自动纳入自定义词典，防止被切碎
        for kw in nested(cfg, "comment_bank.tag_keywords", []) or []:
            if kw not in custom_terms:
                custom_terms.append(kw)
        synonyms = dict(wc_cfg.get("synonyms") or {})
        extra_stops = set(wc_cfg.get("extra_stopwords") or [])
        keep_nums = set(str(x) for x in (wc_cfg.get("keep_numbers") or []))
        cats_raw = wc_cfg.get("categories") or {}
        categories = {
            "pain": set(cats_raw.get("pain") or []),
            "action": set(cats_raw.get("action") or []),
            "context": set(cats_raw.get("context") or []),
        }

        freq, total_rows, total_authors = extract_frequencies(
            rows,
            custom_terms=custom_terms,
            synonyms=synonyms,
            extra_stopwords=extra_stops,
            keep_numbers=keep_nums,
        )

        acct_name = str(nested(cfg, "account.name", "") or "").strip()
        if acct_name.startswith("__") and acct_name.endswith("__"):
            acct_name = ""
        title = args.title or (f"{acct_name} · 评论区读者关注词云" if acct_name else "评论区读者关注词云")
        today_s = dt.date.today().isoformat()
        subtitle = args.subtitle or f"归档 {total_rows} 条真实读者留言（{total_authors} 位独立读者）· 按评论出现频次加权 · {today_s}"

        out_png = pathlib.Path(args.out_png).expanduser().resolve() if args.out_png else data_dir / "reports" / f"comment_wordcloud_{today_s}.png"
        out_json = pathlib.Path(args.out_json).expanduser().resolve() if args.out_json else data_dir / "comment_wordcloud_stats.json"

        placed: list[dict] = []
        png_rendered = False
        png_note = ""
        if not args.no_png:
            if Image is None:
                png_note = "Pillow 未安装，已跳过 PNG 渲染，仅输出 JSON 词频统计"
            else:
                placed = render_wordcloud_png(
                    freq,
                    total_rows,
                    total_authors,
                    out_png,
                    title=title,
                    subtitle=subtitle,
                    categories=categories,
                    max_words=args.max_words,
                    font_path=args.font,
                )
                png_rendered = True

        stats = {
            "ok": True,
            "tokenizer": "jieba" if jieba is not None else "builtin_fallback",
            "total_reader_comments": total_rows,
            "unique_readers": total_authors,
            "words_placed": len(placed),
            "png_rendered": png_rendered,
            "out_png": str(out_png) if png_rendered else None,
            "png_note": png_note,
            "top_30": [{"word": w, "count": c, "category": _categorize(w, categories)} for w, c in freq.most_common(30)],
        }
        out_json.parent.mkdir(parents=True, exist_ok=True)
        out_json.write_text(json.dumps(stats, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        print(json.dumps(stats, ensure_ascii=False, indent=2))
        return 0
    except SkillError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
