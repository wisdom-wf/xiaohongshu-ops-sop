#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""小红书竖屏视频（9:16, 1080×1920）底部手机 UI 白色字托底暗角工具。

解决痛点：
  小红书手机端刷视频时，底部约 y=1500..1880 区域会原生叠加**纯白色**账号名、标题、
  文案开头前两行与话题标签（右侧叠白色赞/藏/评/转图标）。若视频模板使用米白/浅色/亮橙背景，
  白色字对比度低至 1.14:1 导致完全看不清。

设计参数（1080×1920）：
  - y = 0 .. 1320     : alpha = 0（上方 68.8% 画面完全透明，零遮挡主体卡片与大字）
  - y = 1320 .. 1540  : smoothstep 柔化过渡（alpha 0.00 -> 0.78，无生硬分界线，成片内嵌字幕位于 y≈1400）
  - y = 1540 .. 1920  : 沉浸深墨蓝底托 RGB(14, 20, 34)（alpha 0.78 -> 0.94），
                        即使原画面是纯米白 #F4EFE6，叠后与纯白字 #FFFFFF 的 WCAG 对比度也达 ≥12.5:1（远超 AAA 7:1）。

子命令：
  1. ensure  : 生成/刷新标准 1080×1920 RGBA PNG 暗角层（默认 assets/xhs_bottom_scrim_1080x1920.png）
  2. apply   : 给任意已有 mp4 叠加底部深色托底（适合受保护模板成片后处理，保留原音轨）
  3. check   : 抽检视频多帧底部白字可读性对比度（低于 4.5:1 报错），并输出模拟小红书手机端白色标题/文案叠层预览图
"""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import tempfile
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_SCRIM = ROOT / "assets" / "xhs_bottom_scrim_1080x1920.png"

INK_RGB = (14, 20, 34)  # #0E1422 深墨蓝（比纯黑更柔和高级，与浅米白/深蓝/暖橙均协调）


def _smoothstep(edge0: float, edge1: float, x: float) -> float:
    t = max(0.0, min(1.0, (x - edge0) / (edge1 - edge0)))
    return t * t * (3.0 - 2.0 * t)


def build_scrim_image(width: int = 1080, height: int = 1920) -> Image.Image:
    """构建平滑多段渐变的底部深色托底 RGBA 图层。"""
    y_start = int(height * 0.6875)   # 1320 @ 1920
    y_mid = int(height * 0.8020)     # 1540 @ 1920
    strip = Image.new("RGBA", (1, height), (0, 0, 0, 0))
    px = strip.load()
    r, g, b = INK_RGB
    for y in range(height):
        if y <= y_start:
            a = 0.0
        elif y <= y_mid:
            a = 0.78 * _smoothstep(y_start, y_mid, y)
        else:
            t = (y - y_mid) / max(1, height - 1 - y_mid)
            a = 0.78 + 0.16 * (t ** 0.85)  # 0.78 -> 0.94
        px[0, y] = (r, g, b, int(round(max(0.0, min(1.0, a)) * 255)))
    return strip.resize((width, height), resample=Image.NEAREST)


def ensure_scrim(path: Path | str = DEFAULT_SCRIM, width: int = 1080, height: int = 1920) -> Path:
    out = Path(path)
    out.parent.mkdir(parents=True, exist_ok=True)
    img = build_scrim_image(width, height)
    img.save(out)
    return out


def _rel_luminance(rgb: tuple[float, float, float]) -> float:
    def ch(c: float) -> float:
        v = c / 255.0
        return v / 12.92 if v <= 0.03928 else ((v + 0.055) / 1.055) ** 2.4
    r, g, b = rgb
    return 0.2126 * ch(r) + 0.7152 * ch(g) + 0.0722 * ch(b)


def white_text_contrast(bg_rgb: tuple[float, float, float]) -> float:
    """计算纯白字 #FFFFFF 在给定背景色上的 WCAG 2.1 对比度。"""
    return (1.0 + 0.05) / (_rel_luminance(bg_rgb) + 0.05)


def measure_frame_bottom_contrast(img: Image.Image) -> dict:
    """测量小红书手机端左下白色标题与文案核心落字区（x=48..840, y=1560..1830）的对比度。"""
    rgb_img = img.convert("RGB")
    w, h = rgb_img.size
    box = (int(w * 0.045), int(h * 0.812), int(w * 0.78), int(h * 0.953))
    crop = rgb_img.crop(box)
    get_px = getattr(crop, "get_flattened_data", crop.getdata)
    pixels = list(get_px())
    lums = sorted(_rel_luminance(p) for p in pixels)
    avg_r = sum(p[0] for p in pixels) / len(pixels)
    avg_g = sum(p[1] for p in pixels) / len(pixels)
    avg_b = sum(p[2] for p in pixels) / len(pixels)
    p85_lum = lums[int(len(lums) * 0.85)]
    mean_contrast = round((1.0 + 0.05) / (_rel_luminance((avg_r, avg_g, avg_b)) + 0.05), 2)
    p85_contrast = round((1.0 + 0.05) / (p85_lum + 0.05), 2)
    return {
        "mean_rgb": [round(avg_r, 1), round(avg_g, 1), round(avg_b, 1)],
        "mean_contrast": mean_contrast,
        "worst_15pct_contrast": p85_contrast,
        "pass": p85_contrast >= 4.5,
    }


def _font(size: int, bold: bool = False):
    cands = [
        "/System/Library/Fonts/PingFang.ttc",
        "/System/Library/Fonts/STHeiti Medium.ttc",
        "/Library/Fonts/Arial Unicode.ttf",
        "/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc",
    ]
    for c in cands:
        if os.path.exists(c):
            try:
                return ImageFont.truetype(c, size, index=(1 if bold and c.endswith(".ttc") else 0))
            except Exception:
                try:
                    return ImageFont.truetype(c, size)
                except Exception:
                    pass
    return ImageFont.load_default()


def render_xhs_mobile_overlay_mockup(
    frame: Image.Image,
    account_name: str = "示例账号",
    title: str = "竖屏视频标题白字可读性自检示例",
    caption: str = "在小红书手机端沉浸流中，底部默认叠加纯白色标题与正文开头前两行… #实操指南",
) -> Image.Image:
    """在 1080×1920 视频帧上真实模拟小红书 App 沉浸视频流底部白色文字与右侧图标叠层。"""
    canvas = frame.convert("RGBA").resize((1080, 1920))
    overlay = Image.new("RGBA", (1080, 1920), (0, 0, 0, 0))
    d = ImageDraw.Draw(overlay)

    d.text((54, 72), "‹", fill=(255, 255, 255, 230), font=_font(56, True))
    d.rounded_rectangle([860, 74, 1026, 126], radius=26, outline=(255, 255, 255, 190), width=2)
    d.text((892, 83), "搜索", fill=(255, 255, 255, 225), font=_font(26))

    rx = 984
    for idx, (sym, cnt) in enumerate([("♡", "342"), ("☆", "418"), ("评", "64"), ("↗", "89")]):
        cy = 1230 + idx * 138
        d.text((rx - 22, cy), sym, fill=(255, 255, 255, 240), font=_font(44, True))
        d.text((rx - 24, cy + 58), cnt, fill=(255, 255, 255, 235), font=_font(24))

    d.ellipse([48, 1528, 112, 1592], fill=(255, 210, 63, 255), outline=(255, 255, 255, 240), width=3)
    d.text((62, 1543), "UP", fill=(20, 33, 61, 255), font=_font(22, True))
    d.text((128, 1540), f"@{account_name}", fill=(255, 255, 255, 250), font=_font(34, True))
    d.rounded_rectangle([396, 1538, 504, 1588], radius=25, fill=(255, 36, 66, 245))
    d.text((422, 1546), "关注", fill=(255, 255, 255, 255), font=_font(26, True))

    d.text((50, 1618), title[:22], fill=(255, 255, 255, 252), font=_font(36, True))

    line1 = caption[:24]
    line2 = (caption[24:46] + " … 展开") if len(caption) > 24 else ""
    d.text((50, 1676), line1, fill=(255, 255, 255, 232), font=_font(30))
    if line2:
        d.text((50, 1720), line2, fill=(255, 255, 255, 222), font=_font(30))

    d.rectangle([0, 1794, 1080, 1797], fill=(255, 255, 255, 95))
    d.rectangle([0, 1794, 460, 1797], fill=(255, 255, 255, 240))
    d.rectangle([0, 1800, 1080, 1920], fill=(0, 0, 0, 210))
    d.rounded_rectangle([44, 1822, 560, 1888], radius=33, fill=(255, 255, 255, 38))
    d.text((76, 1838), "说点什么...", fill=(255, 255, 255, 175), font=_font(28))

    return Image.alpha_composite(canvas, overlay).convert("RGB")


def apply_scrim_to_video(in_mp4: Path, out_mp4: Path, scrim_png: Path | None = None) -> None:
    scrim = ensure_scrim(scrim_png or DEFAULT_SCRIM)
    tmp_out = out_mp4.with_suffix(".scrim_tmp.mp4")
    subprocess.run([
        "ffmpeg", "-y", "-v", "error",
        "-i", str(in_mp4),
        "-loop", "1", "-i", str(scrim),
        "-filter_complex", "[0:v][1:v]overlay=0:0:shortest=1[v]",
        "-map", "[v]", "-map", "0:a?",
        "-c:v", "libx264", "-preset", "medium", "-crf", "19", "-pix_fmt", "yuv420p",
        "-c:a", "copy", "-movflags", "+faststart",
        str(tmp_out),
    ], check=True)
    os.replace(tmp_out, out_mp4)


def check_video_contrast(
    video_path: Path,
    sample_times: list[float] | None = None,
    preview_out: Path | None = None,
    account_name: str = "示例账号",
    title: str = "竖屏视频标题白字可读性自检示例",
    caption: str = "在小红书手机端沉浸流中，底部默认叠加纯白色标题与正文开头前两行… #实操指南",
) -> dict:
    r = subprocess.run(
        ["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", str(video_path)],
        capture_output=True, text=True, check=True,
    )
    dur = float(r.stdout.strip())
    if not sample_times:
        sample_times = [round(dur * f, 2) for f in (0.05, 0.25, 0.45, 0.65, 0.85)]

    samples = []
    worst_frame_img = None
    worst_c = 999.0

    with tempfile.TemporaryDirectory() as td:
        for idx, ts in enumerate(sample_times):
            ts = max(0.1, min(ts, max(0.1, dur - 0.2)))
            fp = Path(td) / f"f_{idx}.png"
            subprocess.run(
                ["ffmpeg", "-y", "-v", "error", "-ss", f"{ts:.2f}", "-i", str(video_path), "-frames:v", "1", str(fp)],
                check=True,
            )
            im = Image.open(fp).convert("RGB")
            m = measure_frame_bottom_contrast(im)
            m["time_s"] = ts
            samples.append(m)
            if m["worst_15pct_contrast"] < worst_c:
                worst_c = m["worst_15pct_contrast"]
                worst_frame_img = im.copy()

    if preview_out and worst_frame_img is not None:
        mock = render_xhs_mobile_overlay_mockup(
            worst_frame_img, account_name=account_name, title=title, caption=caption
        )
        preview_out.parent.mkdir(parents=True, exist_ok=True)
        mock.save(preview_out)

    all_pass = all(s["pass"] for s in samples)
    return {
        "ok": all_pass,
        "video": str(video_path),
        "duration_s": round(dur, 2),
        "min_contrast_required": 4.5,
        "worst_contrast": worst_c,
        "samples": samples,
        "preview": str(preview_out) if preview_out else None,
    }


def main() -> int:
    ap = argparse.ArgumentParser(description="小红书竖屏视频底部白色字深色托底工具")
    sub = ap.add_subparsers(dest="cmd", required=True)

    p_en = sub.add_parser("ensure", help="生成标准 1080x1920 底部深色渐变 PNG")
    p_en.add_argument("--out", default=str(DEFAULT_SCRIM))

    p_ap = sub.add_parser("apply", help="给已有视频叠加底部深色托底")
    p_ap.add_argument("--in", dest="inp", required=True)
    p_ap.add_argument("--out", required=True)
    p_ap.add_argument("--scrim", default=str(DEFAULT_SCRIM))

    p_ck = sub.add_parser("check", help="抽帧检测底部白字对比度并生成小红书手机 UI 模拟预览")
    p_ck.add_argument("--video", required=True)
    p_ck.add_argument("--times", default="", help="逗号分隔抽帧秒数，如 1.5,18,32")
    p_ck.add_argument("--preview", default="", help="输出手机 UI 叠字预览图路径")
    p_ck.add_argument("--account", default="示例账号")
    p_ck.add_argument("--title", default="竖屏视频标题白字可读性自检示例")
    p_ck.add_argument("--caption", default="在小红书手机端沉浸流中，底部默认叠加纯白色标题与正文开头前两行… #实操指南")

    args = ap.parse_args()
    if args.cmd == "ensure":
        p = ensure_scrim(args.out)
        print(json.dumps({"ok": True, "scrim": str(p)}, ensure_ascii=False))
        return 0
    if args.cmd == "apply":
        apply_scrim_to_video(Path(args.inp), Path(args.out), Path(args.scrim))
        print(json.dumps({"ok": True, "out": args.out}, ensure_ascii=False))
        return 0
    if args.cmd == "check":
        ts = [float(x) for x in args.times.split(",") if x.strip()] if args.times else None
        prev = Path(args.preview) if args.preview else None
        res = check_video_contrast(
            Path(args.video), sample_times=ts, preview_out=prev,
            account_name=args.account, title=args.title, caption=args.caption,
        )
        print(json.dumps(res, ensure_ascii=False, indent=2))
        return 0 if res["ok"] else 1
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
