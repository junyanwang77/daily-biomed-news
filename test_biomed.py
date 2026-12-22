#!/usr/bin/env python3
"""Unit & contract tests for Daily Biomed News."""

from __future__ import annotations

import datetime as dt
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

import publish
import run_biomed
import tracking


def sample_briefing() -> dict:
    return {
        "summary": [
            "美国 FDA 提出近 40 年首次临床试验规则大修，加快首次人体试验启动。",
            "日本批准阿替利珠单抗按术后血检结果用于特定膀胱癌患者。",
        ],
        "stories": [
            {
                "title": "J&J 日本批准按术后血检结果使用阿替利珠单抗治疗膀胱癌",
                "stage": "已获批上市",
                "disease_area": "肌层浸润性膀胱癌",
                "sources": [
                    {"name": "中外制药", "title": "日本批准公告", "url": "https://www.chugai-pharm.co.jp/news/1"},
                    {"name": "垃圾站", "title": "Spam", "url": "https://xueqiu.com/fake"},
                ],
                "check_status": "已核实",
                "credibility": "高",
                "what_happened": "日本批准阿替利珠单抗用于术后血检阳性的肌层浸润性膀胱癌患者，主要终点中位无病生存期为 9.9 对 4.8 个月。",
                "risks_and_limitations": "3至4级不良事件为 28% 对 22%，治疗相关致死性事件为 2% 对 0%。",
                "distance_to_patients": "日本已获批但配套检测暂未进医保；中国大陆公开说明书尚未列入该适应证。",
                "why_it_matters": "标志着术后辅助治疗走向分子残留病灶指导的精准筛选。",
            },
            {
                "title": "测试死链隔离新闻",
                "stage": "III期临床",
                "disease_area": "测试领域",
                "sources": [{"name": "Broken", "title": "404", "url": "https://example.com/404-dead"}],
                "check_status": "部分核实",
                "credibility": "中",
                "what_happened": "用于验证单条死链隔离机制的测试新闻，正文足够长以满足最小长度校验。",
                "risks_and_limitations": "仅用于测试隔离降级，不代表真实临床数据。",
                "distance_to_patients": "测试条目，不涉及实际用药。",
                "why_it_matters": "确保单条死链不会连坐枪毙整期早报。",
            },
        ],
        "watchlist": [],
        "verdict": "监管机制与伴随诊断的同步演进，正在决定新药临床试验的获益能否真正转化为患者可及的治疗机会。",
        "verification_note": "报道窗口为北京时间过去 24 小时，中国大陆适应证以公开批准说明书为准。",
    }


class TestBiomedPipeline(unittest.TestCase):
    def test_monday_covers_72h_and_tuesday_covers_24h(self):
        s_mon, e_mon, _, wd_mon = run_biomed.compute_window(dt.date(2026, 12, 21))
        self.assertEqual(wd_mon, "周一")
        self.assertTrue(s_mon.startswith("2026-12-18"))
        self.assertTrue(e_mon.startswith("2026-12-21"))

        s_tue, e_tue, _, wd_tue = run_biomed.compute_window(dt.date(2026, 12, 22))
        self.assertEqual(wd_tue, "周二")
        self.assertTrue(s_tue.startswith("2026-12-21"))

    def test_spam_strip_404_isolation_and_optional_empty_watchlist(self):
        def fake_probe(url: str):
            if "404-dead" in url:
                return ("dead", "404")
            return ("ok", "200")

        cleaned, rep = run_biomed.sanitize_and_isolate(sample_briefing(), check_urls=True, url_prober=fake_probe)
        self.assertEqual(len(cleaned["stories"]), 1)
        self.assertEqual(len(cleaned["stories"][0]["sources"]), 1)
        self.assertEqual(len(rep["dropped_stories"]), 1)

        md = run_biomed.render_markdown(cleaned, "2026-12-22", "12月21日 08:50 — 12月22日 08:50（北京时间）")
        html_t = run_biomed.render_mobile_html(cleaned, "2026-12-22", "12月21日 08:50 — 12月22日 08:50（北京时间）")
        # Empty watchlist -> section omitted cleanly
        self.assertNotIn("## 值得持续关注", md)
        self.assertNotIn("值得持续关注", html_t)
        self.assertEqual(html_t.count('src="/assets/js/analytics.js"'), 1)
        self.assertNotIn("Cloudflare Web Analytics", html_t)
        self.assertEqual(publish.validate_biomed_artifacts(md, html_t, "2026-12-22"), 1)

    def test_tracking_ledger_records_and_formats_without_forcing_watchlist(self):
        with tempfile.TemporaryDirectory(prefix="biomed-ledger-") as tmp:
            state = Path(tmp)
            b = sample_briefing()
            b["stories"] = b["stories"][:1]
            events = tracking.update_ledger(b, "2026-12-21", state)
            self.assertEqual(len(events), 1)
            self.assertIn("阿替利珠单抗", tracking.format_active_ledger(events))
            # Updating same title updates last_seen instead of duplicating
            events2 = tracking.update_ledger(b, "2026-12-22", state)
            self.assertEqual(len(events2), 1)
            self.assertEqual(events2[0]["last_seen"], "2026-12-22")

    def test_publish_whitelist_archive_protection_and_guards(self):
        with tempfile.TemporaryDirectory(prefix="biomed-repo-") as tmp:
            repo = Path(tmp) / "repo"
            repo.mkdir()
            subprocess.run(["git", "-C", str(repo), "init", "-b", "main"], check=True, capture_output=True)
            subprocess.run(["git", "-C", str(repo), "config", "user.name", "test"], check=True)
            subprocess.run(["git", "-C", str(repo), "config", "user.email", "test@example.com"], check=True)
            (repo / "index.html").write_text((REPO_ROOT / "index.html").read_text(encoding="utf-8"), encoding="utf-8")
            (repo / "archive.html").write_text((REPO_ROOT / "archive.html").read_text(encoding="utf-8"), encoding="utf-8")
            (repo / "CNAME").write_text("biomed.junyanwang77.com\n", encoding="utf-8")
            (repo / "assets" / "js").mkdir(parents=True)
            (repo / "assets" / "js" / "analytics.js").write_text(
                (REPO_ROOT / "assets" / "js" / "analytics.js").read_text(encoding="utf-8"), encoding="utf-8"
            )
            (repo / "latest.json").write_text(publish.build_latest_json(dt.date(2026, 12, 22)), encoding="utf-8")
            arch = repo / "archive" / "2026-12"
            arch.mkdir(parents=True)
            (arch / "daily-biomed-briefing-2026-12-21.md").write_text("old", encoding="utf-8")
            (arch / "daily-biomed-briefing-2026-12-22.md").write_text("old22", encoding="utf-8")
            subprocess.run(["git", "-C", str(repo), "add", "-A"], check=True)
            subprocess.run(["git", "-C", str(repo), "commit", "-m", "init"], check=True, capture_output=True)

            b = sample_briefing()
            b["stories"] = b["stories"][:1]
            draft_dir = Path(tmp) / "draft"
            draft_dir.mkdir()

            # 1) Normal dry-run publish for next day 2026-12-23 succeeds with exact 7 files
            d23 = dt.date(2026, 12, 23)
            md = run_biomed.render_markdown(b, d23.isoformat(), "12月22日 08:50 — 12月23日 08:50（北京时间）")
            html_t = run_biomed.render_mobile_html(b, d23.isoformat(), "12月22日 08:50 — 12月23日 08:50（北京时间）")
            (draft_dir / "daily-biomed-briefing-2026-12-23.md").write_text(md, encoding="utf-8")
            (draft_dir / "daily-biomed-briefing-2026-12-23-mobile.html").write_text(html_t, encoding="utf-8")
            res = publish.publish_from_draft(repo, draft_dir, d23, base_ref="main", push=False)
            self.assertEqual(res["mode"], "dry_run")
            self.assertEqual(set(res["changed_files"]), publish.expected_whitelist(d23))
            self.assertNotIn("CNAME", res["changed_files"])
            self.assertNotIn("assets/js/analytics.js", res["changed_files"])
            self.assertEqual((repo / "CNAME").read_text(encoding="utf-8").strip(), "biomed.junyanwang77.com")
            self.assertIn("b1dd68a4fa9e4f35a7b70f7e555ec8aa", (repo / "assets" / "js" / "analytics.js").read_text(encoding="utf-8"))

            # 2) Existing archive 2026-12-22 overwrite blocked
            d22 = dt.date(2026, 12, 22)
            md22 = run_biomed.render_markdown(b, d22.isoformat(), "window")
            html22 = run_biomed.render_mobile_html(b, d22.isoformat(), "window")
            (draft_dir / "daily-biomed-briefing-2026-12-22.md").write_text(md22, encoding="utf-8")
            (draft_dir / "daily-biomed-briefing-2026-12-22-mobile.html").write_text(html22, encoding="utf-8")
            with self.assertRaises(RuntimeError) as ctx:
                publish.publish_from_draft(repo, draft_dir, d22, base_ref="main", push=False)
            self.assertIn("已存在", str(ctx.exception))

            # 3) Date rollback 2026-12-18 blocked
            d18 = dt.date(2026, 12, 18)
            md18 = run_biomed.render_markdown(b, d18.isoformat(), "window")
            html18 = run_biomed.render_mobile_html(b, d18.isoformat(), "window")
            (draft_dir / "daily-biomed-briefing-2026-12-18.md").write_text(md18, encoding="utf-8")
            (draft_dir / "daily-biomed-briefing-2026-12-18-mobile.html").write_text(html18, encoding="utf-8")
            with self.assertRaises(RuntimeError) as ctx2:
                publish.publish_from_draft(repo, draft_dir, d18, base_ref="main", push=False)
            self.assertIn("倒退", str(ctx2.exception))

            # 4) Empty 0-story blocked
            b_empty = sample_briefing()
            b_empty["stories"] = []
            d24 = dt.date(2026, 12, 24)
            md24 = run_biomed.render_markdown(b_empty, d24.isoformat(), "window")
            html24 = run_biomed.render_mobile_html(b_empty, d24.isoformat(), "window")
            (draft_dir / "daily-biomed-briefing-2026-12-24.md").write_text(md24, encoding="utf-8")
            (draft_dir / "daily-biomed-briefing-2026-12-24-mobile.html").write_text(html24, encoding="utf-8")
            with self.assertRaises(RuntimeError) as ctx3:
                publish.publish_from_draft(repo, draft_dir, d24, base_ref="main", push=False)
            self.assertIn("0 条", str(ctx3.exception))


if __name__ == "__main__":
    unittest.main()
