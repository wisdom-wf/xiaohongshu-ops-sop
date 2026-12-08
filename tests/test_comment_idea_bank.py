# -*- coding: utf-8 -*-
"""Unit tests for comment_bank.py, plan_comment_topics.py, and build_comment_wordcloud.py."""
from __future__ import annotations

import datetime as dt
import json
import pathlib
import sys
import tempfile
import unittest

REPO_ROOT = pathlib.Path(__file__).resolve().parents[1]
SCRIPTS_DIR = REPO_ROOT / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import build_comment_wordcloud  # noqa: E402
import comment_bank  # noqa: E402
import plan_comment_topics  # noqa: E402


def _write_sample_workspace(root: pathlib.Path) -> tuple[pathlib.Path, pathlib.Path]:
    cfg = root / "xiaohongshu-ops.yaml"
    cfg.write_text(
        """schema_version: 1
account:
  name: "测试账号"
  user_id: "uid_owner_001"
publishing:
  image_windows: ["07:30-08:30"]
  video_windows: ["19:15-20:15"]
comment_bank:
  min_readers_to_pitch: 2
  loss_aversion_boost: 1.5
  clusters:
    - name: "重复缴费退费"
      pillar: "权益"
      keywords: ["重复", "退费", "医保"]
    - name: "补贴申领顺序"
      pillar: "权益"
      keywords: ["补贴", "认定", "顺序", "白跑"]
  tag_keywords: ["重复", "退费", "医保", "补贴", "认定"]
  wordcloud:
    custom_terms: ["重复缴费", "补贴申领"]
    synonyms: {"医保退费": "退费"}
    categories:
      pain: ["退费", "白跑", "重复缴费"]
      action: ["申请", "认定"]
      context: ["深圳", "医保"]
""",
        encoding="utf-8",
    )
    data_dir = root / "data"
    data_dir.mkdir(parents=True, exist_ok=True)

    # 1) reply_log.jsonl (including own author entry that must be filtered)
    reply_lines = [
        {
            "at": "2026-12-08T10:00:00+08:00",
            "author": "测试账号",
            "kind": "first_comment",
            "comment": "作者首评不该入库",
            "reply": "",
        },
        {
            "at": "2026-12-08T11:00:00+08:00",
            "author": "读者甲",
            "note_id": "n1",
            "note_title": "深圳医保指南",
            "comment": "深圳重复缴费医保怎么申请退费？",
            "reply": "带凭证打12393核对重叠月份即可申请退费。",
            "our_comment_id": "c_own_1",
        },
        {
            "at": "2026-12-08T12:00:00+08:00",
            "author": "读者乙",
            "note_id": "n1",
            "note_title": "深圳医保指南",
            "comment": "我也重复交了医保，白交了好几个月能退费吗",
            "reply": "重叠期无报销记录通常可退。",
            "our_comment_id": "c_own_2",
        },
    ]
    (data_dir / "reply_log.jsonl").write_text(
        "\n".join(json.dumps(x, ensure_ascii=False) for x in reply_lines) + "\n",
        encoding="utf-8",
    )

    # 2) raw_comments_archive.json (top + sub comment + author reply)
    archive = {
        "notes": {
            "n2": {
                "ok": True,
                "note_title": "补贴申领顺序避坑",
                "fetched_at": "2026-12-08T13:00:00+08:00",
                "comments": [
                    {
                        "comment_id": "c1",
                        "author": "读者丙",
                        "author_id": "u_c",
                        "is_author": False,
                        "content": "我漏做认定直接交了，是不是白跑一趟补贴没了？",
                        "date_text": "1天前 广东",
                        "like_text": "12",
                        "sub_comments": [
                            {
                                "comment_id": "c1_a",
                                "author": "测试账号",
                                "author_id": "uid_owner_001",
                                "is_author": True,
                                "content": "先停保再做认定，具体问12333。",
                                "date_text": "1天前 广东",
                            },
                            {
                                "comment_id": "c1_sub",
                                "author": "读者丁",
                                "author_id": "u_d",
                                "is_author": False,
                                "content": "不对，我们这边顺序反了直接被拒，补贴全亏了！",
                                "date_text": "5小时前 四川",
                                "like_text": "8",
                            },
                        ],
                    }
                ],
            }
        }
    }
    (data_dir / "raw_comments_archive.json").write_text(
        json.dumps(archive, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    return cfg, data_dir


class CommentIdeaBankTests(unittest.TestCase):
    def test_sync_dedup_and_sub_comment_pairing(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cfg, data_dir = _write_sample_workspace(pathlib.Path(tmp))
            ctx = comment_bank._resolve_context(str(cfg), str(data_dir))
            res1 = comment_bank.sync_all(ctx, write_md=True)
            self.assertTrue(res1["ok"])
            self.assertEqual(res1["total_entries"], 4)  # 2 from reply_log + 2 from archive (author filtered)
            self.assertEqual(res1["ready_clusters"], 2)
            self.assertTrue((data_dir / "comment_ideas.md").exists())

            # Second sync must be idempotent
            res2 = comment_bank.sync_all(ctx, write_md=True)
            self.assertEqual(res2["total_entries"], 4)
            self.assertEqual(res2["from_reply_log"]["added"], 0)
            self.assertEqual(res2["from_raw_archive"]["added"], 0)

    def test_mark_preserves_status_across_resync(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cfg, data_dir = _write_sample_workspace(pathlib.Path(tmp))
            ctx = comment_bank._resolve_context(str(cfg), str(data_dir))
            comment_bank.sync_all(ctx, write_md=False)
            bank = comment_bank.load_bank(ctx["bank_file"])
            first_id = next(iter(bank.keys()))

            rc = comment_bank.main([
                "mark", first_id, "--status", "pitched", "--topic-id", "tp_99",
                "--config", str(cfg), "--data-dir", str(data_dir),
            ])
            self.assertEqual(rc, 0)
            # Re-sync must not overwrite manual idea_status
            comment_bank.sync_all(ctx, write_md=False)
            bank2 = comment_bank.load_bank(ctx["bank_file"])
            self.assertEqual(bank2[first_id]["idea_status"], "pitched")
            self.assertEqual(bank2[first_id]["linked_topic_id"], "tp_99")

    def test_ideas_and_search_cli(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cfg, data_dir = _write_sample_workspace(pathlib.Path(tmp))
            ctx = comment_bank._resolve_context(str(cfg), str(data_dir))
            comment_bank.sync_all(ctx, write_md=True)
            rep = comment_bank.build_ideas_report(comment_bank.load_bank(ctx["bank_file"]), min_count=2)
            cluster_names = {c["cluster"] for c in rep["ready_clusters"]}
            self.assertIn("重复缴费退费", cluster_names)
            self.assertIn("补贴申领顺序", cluster_names)
            self.assertEqual(comment_bank.main(["search", "退费", "--config", str(cfg), "--data-dir", str(data_dir)]), 0)

    def test_plan_comment_topics_ranking_and_template_rotation(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cfg, data_dir = _write_sample_workspace(pathlib.Path(tmp))
            ctx = comment_bank._resolve_context(str(cfg), str(data_dir))
            comment_bank.sync_all(ctx, write_md=False)

            out_md = data_dir / "schedule.md"
            out_json = data_dir / "schedule.json"
            rc = plan_comment_topics.main([
                "--config", str(cfg),
                "--data-dir", str(data_dir),
                "--start-date", "2026-12-12",
                "--days", "4",
                "--skip-weekdays", "6",  # skip Sunday 2026-12-13
                "--markdown", str(out_md),
                "--json-out", str(out_json),
            ])
            self.assertEqual(rc, 0)
            data = json.loads(out_json.read_text(encoding="utf-8"))
            self.assertEqual(data["scheduled_count"], 4)
            # Sunday 2026-12-13 must be skipped
            dates = [s["date"] for s in data["schedule"]]
            self.assertNotIn("2026-12-13", dates)
            # Consecutive videos must not repeat the same template
            vid_tpls = [s["video_template"].split("（")[0] for s in data["schedule"] if s["format"] == "视频"]
            for i in range(1, len(vid_tpls)):
                self.assertNotEqual(vid_tpls[i], vid_tpls[i - 1])
            self.assertIn("排期总表", out_md.read_text(encoding="utf-8"))

    def test_wordcloud_frequency_and_png(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cfg, data_dir = _write_sample_workspace(pathlib.Path(tmp))
            ctx = comment_bank._resolve_context(str(cfg), str(data_dir))
            comment_bank.sync_all(ctx, write_md=False)

            out_png = data_dir / "wc.png"
            out_json = data_dir / "wc.json"
            rc = build_comment_wordcloud.main([
                "--config", str(cfg),
                "--input", str(ctx["bank_file"]),
                "--out-png", str(out_png),
                "--out-json", str(out_json),
            ])
            self.assertEqual(rc, 0)
            stats = json.loads(out_json.read_text(encoding="utf-8"))
            self.assertTrue(stats["ok"])
            self.assertEqual(stats["total_reader_comments"], 4)
            self.assertEqual(stats["unique_readers"], 4)
            self.assertTrue(len(stats["top_30"]) > 0)
            if stats["png_rendered"]:
                self.assertTrue(out_png.exists())
                self.assertGreater(out_png.stat().st_size, 5000)

    def test_wordcloud_no_png_mode(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cfg, data_dir = _write_sample_workspace(pathlib.Path(tmp))
            ctx = comment_bank._resolve_context(str(cfg), str(data_dir))
            comment_bank.sync_all(ctx, write_md=False)
            out_json = data_dir / "wc_only.json"
            rc = build_comment_wordcloud.main([
                "--config", str(cfg),
                "--input", str(ctx["bank_file"]),
                "--out-json", str(out_json),
                "--no-png",
            ])
            self.assertEqual(rc, 0)
            stats = json.loads(out_json.read_text(encoding="utf-8"))
            self.assertFalse(stats["png_rendered"])
            self.assertIsNone(stats["out_png"])

    def test_fallback_tokenizer_handles_custom_terms(self) -> None:
        toks = build_comment_wordcloud._fallback_tokenize("深圳重复缴费医保怎么申请退费[偷笑R]", ["重复缴费"])
        self.assertIn("重复缴费", toks)


if __name__ == "__main__":
    unittest.main()
