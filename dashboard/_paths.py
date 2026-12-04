#!/usr/bin/env python3
"""Shared path resolver for the xiaohongshu-ops-sop workbench.

Supports three launch modes seamlessly:
1. Dropped directly inside an account workspace (`<workspace>/dashboard/server.py`).
2. External workspace via CLI `--workspace /path/to/ws` or env `XHS_WORKSPACE`.
3. Bundled runnable demo via CLI `--demo` (copies `examples/demo-workspace` to a temp dir
   so git working tree stays clean).
"""
from __future__ import annotations

import os
import shutil
import tempfile
from datetime import datetime, timedelta, timezone

DASHBOARD_DIR = os.path.dirname(os.path.abspath(__file__))
REPO_ROOT = os.path.dirname(DASHBOARD_DIR)
WEB_DIR = os.path.join(DASHBOARD_DIR, "web")
DEMO_TEMPLATE_DIR = os.path.join(DASHBOARD_DIR, "examples", "demo-workspace")
TZ = timezone(timedelta(hours=8))


def get_workspace_root() -> str:
    ws = os.environ.get("XHS_WORKSPACE", "").strip()
    if ws:
        return os.path.abspath(ws)
    return REPO_ROOT


def is_demo_mode() -> bool:
    return os.environ.get("XHS_DEMO_MODE", "").strip().lower() in ("1", "true", "yes")


def prepare_demo_workspace() -> str:
    """Copy the bundled demo workspace into a clean temp dir with dates shifted to today."""
    dst = os.path.join(tempfile.gettempdir(), "xhs-ops-workbench-demo")
    if os.path.exists(dst):
        shutil.rmtree(dst, ignore_errors=True)
    shutil.copytree(DEMO_TEMPLATE_DIR, dst)

    now = datetime.now(TZ)
    replacements: dict[str, str] = {
        "__TODAY__": now.strftime("%Y-%m-%d"),
        "__NOW_ISO__": (now - timedelta(minutes=5)).isoformat(timespec="seconds"),
    }
    for d in range(1, 16):
        replacements[f"__D-{d}__"] = (now - timedelta(days=d)).strftime("%Y-%m-%d")
        replacements[f"__D+{d}__"] = (now + timedelta(days=d)).strftime("%Y-%m-%d")

    for dirpath, _, filenames in os.walk(dst):
        for fn in filenames:
            old_full = os.path.join(dirpath, fn)
            new_fn = fn
            for k, v in replacements.items():
                if k in new_fn:
                    new_fn = new_fn.replace(k, v)
            full = os.path.join(dirpath, new_fn)
            if new_fn != fn:
                os.rename(old_full, full)
            if not new_fn.endswith((".json", ".jsonl", ".yaml", ".yml", ".md", ".txt")):
                continue
            try:
                with open(full, encoding="utf-8") as fh:
                    raw = fh.read()
            except Exception:
                continue
            updated = raw
            for k, v in replacements.items():
                if k in updated:
                    updated = updated.replace(k, v)
            if updated != raw:
                with open(full, "w", encoding="utf-8") as fh:
                    fh.write(updated)
    return dst


def get_dashboard_data_dir(root: str | None = None) -> str:
    ws = root or get_workspace_root()
    return os.path.join(ws, "dashboard", "data")


def get_skill_scripts_dir(root: str | None = None) -> str:
    ws = root or get_workspace_root()
    for cand in (
        os.path.join(ws, "xiaohongshu-ops", "scripts"),
        os.path.join(ws, "scripts"),
        os.path.join(REPO_ROOT, "scripts"),
    ):
        if os.path.isdir(cand):
            return cand
    return os.path.join(REPO_ROOT, "scripts")


def get_skill_md_path(root: str | None = None) -> str:
    ws = root or get_workspace_root()
    for cand in (
        os.path.join(ws, "xiaohongshu-ops", "SKILL.md"),
        os.path.join(ws, "SKILL.md"),
        os.path.join(REPO_ROOT, "SKILL.md"),
    ):
        if os.path.isfile(cand):
            return cand
    return os.path.join(REPO_ROOT, "SKILL.md")
