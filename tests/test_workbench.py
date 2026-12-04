#!/usr/bin/env python3
"""Unit tests for the xiaohongshu-ops-sop local workbench engines."""
from __future__ import annotations

import importlib
import os
import sys
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
DASHBOARD_DIR = REPO_ROOT / "dashboard"


class WorkbenchTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        if str(DASHBOARD_DIR) not in sys.path:
            sys.path.insert(0, str(DASHBOARD_DIR))
        import _paths
        cls.demo_root = _paths.prepare_demo_workspace()
        os.environ["XHS_WORKSPACE"] = cls.demo_root
        os.environ["XHS_DEMO_MODE"] = "1"
        cls.collect = importlib.import_module("collect")
        cls.workbench = importlib.import_module("workbench")
        cls.timeline = importlib.import_module("timeline")
        cls.pools = importlib.import_module("conversion_pools")
        cls.atomic = importlib.import_module("atomic_actions")
        cls.studio = importlib.import_module("content_studio")

    def test_demo_workspace_dates_shifted_to_today(self) -> None:
        wb = self.workbench.build_workbench(self.collect.build())
        self.assertTrue(wb["meta"]["demo_mode"])
        self.assertEqual(wb["meta"]["account_name"], "生活效率派")
        self.assertEqual(wb["account"]["followers_total"], 468)
        self.assertGreaterEqual(len(wb["dimensions"]), 14)
        self.assertGreaterEqual(len(wb["content_library"]["notes"]), 5)
        self.assertGreaterEqual(len(wb["schedule"]["items"]), 4)
        self.assertGreaterEqual(len(wb["weekly_reviews"]), 1)

    def test_three_conversion_pools_and_stage_update(self) -> None:
        cp = self.pools.build_conversion_pools()
        self.assertEqual(set(cp["pools"].keys()), {"liker", "commenter", "outreach"})
        liker = cp["pools"]["liker"]
        self.assertGreaterEqual(liker["tracked_total"], 8)
        self.assertGreaterEqual(liker["counts"]["converted"], 1)

        # Adding & updating a synthetic lead writes cleanly inside temp demo workspace
        added = self.pools.add_imported_member(
            pool="liker",
            name="测试线索用户",
            user_id="demo_test_999",
            signal="赞+收藏",
            note="单元测试补录",
        )
        self.assertTrue(added.get("ok"), added)
        upd = self.pools.update_member_stage(
            pool="liker",
            member_key="liker:uid:demo_test_999",
            stage="contacted",
            note="已回访",
        )
        self.assertTrue(upd.get("ok"), upd)

    def test_daily_timeline_starts_at_0630_with_dual_wings(self) -> None:
        tl = self.timeline.build_timeline()
        self.assertEqual(tl["start_hm"], "06:30")
        self.assertGreater(tl["summary"]["actions_total"], 0)
        self.assertGreater(tl["summary"]["signals_total"], 0)
        self.assertGreater(tl["summary"]["fans_gain_since_0630"], 0)

    def test_atomic_catalog_integrity(self) -> None:
        ids = [a["id"] for a in self.atomic.ATOMIC_CATALOG]
        self.assertEqual(len(ids), len(set(ids)), "Duplicate atomic action IDs")
        self.assertIn("sync_growth_audit", ids)
        self.assertIn("check_outreach_plan", ids)
        for act in self.atomic.ATOMIC_CATALOG:
            self.assertIn(act["mode"], ("script", "agent"))
            self.assertIn(act["risk"], ("read", "write"))

    def test_content_studio_topics_crud_and_peer_references(self) -> None:
        cs = self.studio.build_content_studio()
        self.assertGreaterEqual(cs["summary"]["total"], 6)
        self.assertGreaterEqual(cs["summary"]["peer_viral_count"], 3)
        self.assertGreaterEqual(cs["summary"]["comment_insights_count"], 2)
        self.assertGreaterEqual(cs["summary"]["qc_pass"], 1)

        # Create -> Update -> Delete inside isolated temp demo workspace
        created = self.studio.create_topic({
            "title": "测试脑暴新选题：年底3笔账先对清",
            "kind": "image",
            "pillar": "家庭财务整理",
            "scene": "年底整理",
            "stage": "idea",
        })
        self.assertTrue(created.get("ok"), created)
        tid = created["topic"]["id"]
        updated = self.studio.update_topic(tid, {"stage": "approved", "scheduled_date": "2026-12-20"})
        self.assertTrue(updated.get("ok"), updated)
        deleted = self.studio.delete_topic(tid)
        self.assertTrue(deleted.get("ok"), deleted)


if __name__ == "__main__":
    unittest.main()
