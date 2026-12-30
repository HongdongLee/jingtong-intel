"""本地回归测试：不联网，验证加密、冷却、去重、硬拦和归档完整性。

跑法：python -m unittest discover -s tests -v
"""
from __future__ import annotations

import base64
import json
import os
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from cloud import archive, backfill, enrich, pipeline, render  # noqa: E402
from cloud.state import State, parse_iso  # noqa: E402

KEY = base64.b64encode(b"0" * 32).decode("ascii")
NOW = datetime(2026, 12, 29, 2, 17, tzinfo=timezone.utc)
CATALOG = pipeline.load_catalog()
BY_KEY, BY_FEED = pipeline.catalog_indexes(CATALOG)


def feed_url_of(source_key: str) -> str:
    return BY_KEY[source_key]["feeds"][0]["url"]


def item(source_key: str, title: str, url: str, summary: str = "", published: str = "2026-12-28") -> dict:
    return {
        "id": title[:8],
        "owner": BY_KEY[source_key]["name"],
        "title": title,
        "url": url,
        "date": published,
        "published_at": f"{published}T00:00:00+00:00",
        "summary": summary,
        "feed": feed_url_of(source_key),
    }


class ArchiveTest(unittest.TestCase):
    def test_roundtrip(self):
        key = base64.b64decode(KEY)
        payload = {"a": 1, "中文": "值"}
        blob = archive.seal_json(payload, key)
        self.assertTrue(blob.startswith(b"JTG1"))
        self.assertEqual(archive.open_json(blob, key), payload)

    def test_wrong_key_refused(self):
        blob = archive.seal_json({"a": 1}, base64.b64decode(KEY))
        with self.assertRaises(archive.ArchiveFormatError):
            archive.open_json(blob, base64.b64decode(base64.b64encode(b"1" * 32)))

    def test_plain_json_refused(self):
        with self.assertRaises(archive.ArchiveFormatError):
            archive.open_json(b'{"a":1}', base64.b64decode(KEY))

    def test_missing_key_is_fatal(self):
        old = os.environ.pop("JTG_ARCHIVE_KEY", None)
        try:
            with self.assertRaises(archive.ArchiveKeyError):
                archive.key_from_env()
        finally:
            if old is not None:
                os.environ["JTG_ARCHIVE_KEY"] = old

    def test_symlink_refused(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / "real.txt").write_text("x")
            (root / "link").symlink_to(root / "real.txt")
            with self.assertRaises(archive.ArchiveFormatError):
                archive.refuse_symlinks(root)


class StateTest(unittest.TestCase):
    def test_new_source_is_due(self):
        st = State()
        self.assertTrue(st.is_due("arxiv", 120, NOW))

    def test_interval_respected(self):
        st = State()
        st.record_result("arxiv", "ok", NOW, new_count=3)
        self.assertFalse(st.is_due("arxiv", 120, NOW + timedelta(minutes=119)))
        self.assertTrue(st.is_due("arxiv", 120, NOW + timedelta(minutes=120)))

    def test_daily_source_not_checked_every_round(self):
        st = State()
        st.record_result("aihot", "ok", NOW)
        self.assertFalse(st.is_due("aihot", 1440, NOW + timedelta(hours=3)))
        self.assertTrue(st.is_due("aihot", 1440, NOW + timedelta(hours=24)))

    def test_backoff_grows(self):
        st = State()
        st.record_result("arxiv", "failed", NOW)
        wait1 = parse_iso(st.source("arxiv").hold_until) - NOW
        self.assertEqual(wait1, timedelta(minutes=30))
        later = NOW + timedelta(minutes=31)
        st.record_result("arxiv", "failed", later)
        wait2 = parse_iso(st.source("arxiv").hold_until) - later
        self.assertEqual(wait2, timedelta(minutes=60))
        self.assertFalse(st.is_due("arxiv", 120, later + timedelta(minutes=5)))

    def test_rate_limit_holds_longer(self):
        st = State()
        st.record_result("arxiv", "failed", NOW, rate_limited=True)
        self.assertEqual(parse_iso(st.source("arxiv").hold_until) - NOW, timedelta(minutes=240))

    def test_success_clears_hold(self):
        st = State()
        st.record_result("arxiv", "failed", NOW, rate_limited=True)
        st.record_result("arxiv", "ok", NOW + timedelta(minutes=241))
        self.assertIsNone(st.source("arxiv").hold_until)
        self.assertEqual(st.source("arxiv").fail_streak, 0)

    def test_zero_new_still_counts_as_success(self):
        st = State()
        st.record_result("arxiv", "empty", NOW, new_count=0)
        self.assertEqual(st.source("arxiv").last_status, "empty")
        self.assertEqual(st.source("arxiv").fail_streak, 0)

    def test_prune_keeps_recent(self):
        st = State()
        st.remember("aaa", first_seen="2026-01-01T00:00:00+00:00", digest="d", source="arxiv", status="unrated")
        st.remember("bbb", first_seen=NOW.isoformat(), digest="d", source="arxiv", status="unrated")
        removed = st.prune(NOW, ttl_days=180)
        self.assertEqual(removed, 1)
        self.assertIn("bbb", st.records)


class PipelineTest(unittest.TestCase):
    def setUp(self):
        self.td = tempfile.TemporaryDirectory()
        self.repo = Path(self.td.name) / "archive"
        self.work = Path(self.td.name) / "work"
        self.work.mkdir(parents=True, exist_ok=True)
        os.environ["JTG_ARCHIVE_KEY"] = KEY

    def tearDown(self):
        self.td.cleanup()

    def _raw(self, items, per_source=None) -> Path:
        raw = {"at": NOW.isoformat(), "items": items, "per_source": per_source or {"arxiv": {"status": "ok", "items": len(items), "errors": []}}}
        p = self.work / "raw.json"
        p.write_text(json.dumps(raw, ensure_ascii=False), encoding="utf-8")
        return p

    def test_first_round_creates_batch(self):
        raw = self._raw([item("arxiv", "论文甲", "https://arxiv.org/abs/1")])
        summary = pipeline.cmd_package(self.repo, raw, self.work / "s.json", NOW)
        self.assertEqual(summary["added"], 1)
        self.assertTrue(summary["changed"])
        self.assertTrue((self.repo / summary["batch"]).exists())
        self.assertTrue(summary["batch"].startswith("batches/2026-12/"))

    def test_second_round_same_item_is_not_new(self):
        raw = self._raw([item("arxiv", "论文甲", "https://arxiv.org/abs/1")])
        pipeline.cmd_package(self.repo, raw, self.work / "s1.json", NOW)
        second = pipeline.cmd_package(self.repo, raw, self.work / "s2.json", NOW + timedelta(hours=3))
        self.assertEqual(second["added"], 0)
        self.assertEqual(second["unchanged"], 1)
        self.assertFalse(second["changed"])
        self.assertIsNone(second["batch"])

    def test_new_item_appends_and_keeps_first_seen(self):
        raw1 = self._raw([item("arxiv", "论文甲", "https://arxiv.org/abs/1")])
        pipeline.cmd_package(self.repo, raw1, self.work / "s1.json", NOW)
        later = NOW + timedelta(hours=3)
        raw2 = self._raw([
            item("arxiv", "论文甲", "https://arxiv.org/abs/1"),
            item("arxiv", "论文乙", "https://arxiv.org/abs/2"),
        ])
        summary = pipeline.cmd_package(self.repo, raw2, self.work / "s2.json", later)
        self.assertEqual(summary["added"], 1)
        self.assertEqual(summary["unchanged"], 1)
        state = pipeline.State.from_dict(archive.open_file(self.repo / "state" / "state.df", base64.b64decode(KEY)))
        first = state.records[pipeline.fingerprint("https://arxiv.org/abs/1", "论文甲")]
        self.assertTrue(first["first_seen"].startswith("2026-12-29T02:17"))

    def test_social_url_rejected_even_without_hold_file(self):
        os.environ["JINGTONG_CLOUD"] = "1"
        try:
            bad = [item("arxiv", "转帖", "https://x.com/someone/status/1")]
            raw = self._raw(bad)
            summary = pipeline.cmd_package(self.repo, raw, self.work / "s.json", NOW)
            self.assertEqual(summary["added"], 0)
            self.assertEqual(summary["rejected"], 1)
        finally:
            os.environ.pop("JINGTONG_CLOUD", None)

    def test_wechat_url_rejected(self):
        raw = self._raw([item("arxiv", "公众号文章", "https://mp.weixin.qq.com/s/abc")])
        summary = pipeline.cmd_package(self.repo, raw, self.work / "s.json", NOW)
        self.assertEqual(summary["rejected"], 1)

    def test_failed_source_keeps_old_records(self):
        raw1 = self._raw([item("arxiv", "论文甲", "https://arxiv.org/abs/1")])
        pipeline.cmd_package(self.repo, raw1, self.work / "s1.json", NOW)
        raw2 = self._raw([], {"arxiv": {"status": "failed", "items": 0, "errors": [{"feed": feed_url_of("arxiv"), "kind": "timeout", "detail": "timed out"}]}})
        summary = pipeline.cmd_package(self.repo, raw2, self.work / "s2.json", NOW + timedelta(hours=3))
        self.assertEqual(summary["added"], 0)
        self.assertEqual(summary["totals"]["records"], 1)  # 旧数据还在
        state = pipeline.State.from_dict(archive.open_file(self.repo / "state" / "state.df", base64.b64decode(KEY)))
        self.assertEqual(state.source("arxiv").last_status, "failed")
        self.assertGreater(state.source("arxiv").fail_streak, 0)

    def test_empty_round_writes_no_batch(self):
        raw = self._raw([], {"arxiv": {"status": "empty", "items": 0, "errors": []}})
        summary = pipeline.cmd_package(self.repo, raw, self.work / "s.json", NOW)
        self.assertFalse(summary["changed"])
        batches = list((self.repo / "batches").rglob("*.df")) if (self.repo / "batches").exists() else []
        self.assertEqual(batches, [])

    def test_verify_passes_on_clean_archive(self):
        raw = self._raw([item("arxiv", "论文甲", "https://arxiv.org/abs/1")])
        pipeline.cmd_package(self.repo, raw, self.work / "s.json", NOW)
        self.assertTrue(pipeline.cmd_verify(self.repo)["ok"])

    def test_verify_catches_tampered_batch(self):
        raw = self._raw([item("arxiv", "论文甲", "https://arxiv.org/abs/1")])
        summary = pipeline.cmd_package(self.repo, raw, self.work / "s.json", NOW)
        target = self.repo / summary["batch"]
        blob = bytearray(target.read_bytes())
        blob[-5] ^= 0xFF
        target.write_bytes(bytes(blob))
        self.assertFalse(pipeline.cmd_verify(self.repo)["ok"])

    def test_plan_skips_needs_key_source(self):
        plan = pipeline.cmd_plan(self.repo, Path(ROOT / "cloud" / "sources.json"), self.work / "plan.json", NOW)
        self.assertIn("openalex-social-sim", plan["skipped"])
        self.assertNotIn("openalex-social-sim", plan["due"])

    def test_plan_respects_interval_after_success(self):
        raw = self._raw([item("arxiv", "论文甲", "https://arxiv.org/abs/1")])
        pipeline.cmd_package(self.repo, raw, self.work / "s.json", NOW)
        plan = pipeline.cmd_plan(self.repo, Path(ROOT / "cloud" / "sources.json"), self.work / "p2.json", NOW + timedelta(minutes=30))
        interval = BY_KEY["arxiv"]["interval_minutes"]
        if interval > 30:
            self.assertIn("arxiv", plan["waiting"])
        plan_later = pipeline.cmd_plan(self.repo, Path(ROOT / "cloud" / "sources.json"), self.work / "p3.json", NOW + timedelta(minutes=interval + 1))
        self.assertIn("arxiv", plan_later["due"])


class SafetyTest(unittest.TestCase):
    def test_safe_origin_strips_tracking_query(self):
        url, ok = render.safe_origin("https://example.com/a?utm_source=x#frag")
        self.assertTrue(ok)
        self.assertEqual(url, "https://example.com/a")

    def test_safe_origin_rejects_credential_query(self):
        for bad in ("https://example.com/a?token=secret", "https://example.com/a?access_token=x", "https://example.com/a?sig=y"):
            self.assertEqual(render.safe_origin(bad), ("", False))

    def test_safe_origin_rejects_social_and_wechat(self):
        for bad in ("https://x.com/a", "https://mp.weixin.qq.com/s/x", "https://www.xiaohongshu.com/x"):
            self.assertEqual(render.safe_origin(bad), ("", False))

    def test_safe_origin_rejects_non_http(self):
        self.assertEqual(render.safe_origin("file:///etc/passwd"), ("", False))
        self.assertEqual(render.safe_origin("javascript:alert(1)"), ("", False))

    def test_public_list_only_contains_cloud_enabled_sources(self):
        approved = json.loads((ROOT / "cloud" / "public-approved.json").read_text(encoding="utf-8"))
        keys = {s["key"] for s in CATALOG["sources"] if s.get("cloud") == "enabled"}
        # 白名单里的每个名字都必须是真实存在、云端可采的源；写错了就会被这条抓住
        self.assertTrue(set(approved["sources"]).issubset(keys))

    def test_candidates_empty_when_nothing_approved(self):
        with tempfile.TemporaryDirectory() as td:
            os.environ["JTG_ARCHIVE_KEY"] = KEY
            repo = Path(td) / "archive"
            raw = {"at": NOW.isoformat(), "items": [item("arxiv", "论文甲", "https://arxiv.org/abs/1")], "per_source": {"arxiv": {"status": "ok", "items": 1, "errors": []}}}
            p = Path(td) / "raw.json"
            p.write_text(json.dumps(raw, ensure_ascii=False), encoding="utf-8")
            pipeline.cmd_package(repo, p, Path(td) / "s.json", NOW)
            cand = render.build_candidates(repo, CATALOG, approved_sources=set())
            self.assertEqual(cand["candidates"], 0)  # 白名单为空就不出
            self.assertGreaterEqual(cand["blocked"].get("信源未批准", 0), 1)
            # 批准 arxiv 之后，同一条就能出，但字段里不能带正文和评分
            cand2 = render.build_candidates(repo, CATALOG, approved_sources={"arxiv"})
            self.assertEqual(cand2["candidates"], 1)
            self.assertFalse(set(cand2["items"][0]) & render.FORBIDDEN_FIELDS)


class SiteTest(unittest.TestCase):
    """公开站：AIHOT 样式的静态页面，只出白名单源的公开字段。"""

    def _build(self, records: dict):
        from cloud import site

        td = tempfile.TemporaryDirectory()
        self.addCleanup(td.cleanup)
        repo = Path(td.name) / "archive"
        (repo / "state").mkdir(parents=True)
        key = base64.b64decode(KEY)
        (repo / "state" / "state.df").write_bytes(archive.seal_json(State(records=records).to_dict(), key))
        out = Path(td.name) / "site"
        info = site.build_site(repo, out, key, CATALOG)
        return out, info

    def _rows(self):
        approved = json.loads((ROOT / "cloud" / "public-approved.json").read_text(encoding="utf-8"))["sources"]
        src = approved[0]
        other = next(s["key"] for s in CATALOG["sources"] if s.get("cloud") == "enabled" and s["key"] not in approved)
        base = {"published_at": "2026-12-28T04:00:00+00:00", "first_seen": "2026-12-28T04:00:00+00:00"}
        rows = {
            "aaaaaaaaaaaaaaaa": dict(base, source=src, title="公开论文甲", url="https://arxiv.org/abs/1", summary="公开摘要甲"),
            "bbbbbbbbbbbbbbbb": dict(base, source=other, title="未获批源乙", url="https://example.org/2", summary="不该出现"),
            "cccccccccccccccc": dict(base, source=src, title="社交转帖丙", url="https://x.com/a/status/1", summary="不该出现"),
        }
        return rows, src

    def test_only_approved_sources_and_public_fields(self):
        rows, src = self._rows()
        rows["aaaaaaaaaaaaaaaa"].update(body="正文全文不该出现", ocr="OCR 不该出现", status="unrated")
        out, info = self._build(rows)
        self.assertEqual(info["items"], 1)
        index = (out / "index.html").read_text(encoding="utf-8")
        self.assertIn("公开论文甲", index)
        self.assertIn("未评选", index)
        self.assertIn("item/aaaaaaaaaaaaaaaa.html", index)
        self.assertNotIn("未获批源乙", index)
        self.assertNotIn("社交转帖丙", index)
        self.assertNotIn("正文全文不该出现", index)
        self.assertNotIn("OCR 不该出现", index)
        self.assertIn("assets/aihot.css", index)
        self.assertIn("data-root=", index)

        item = (out / "item" / "aaaaaaaaaaaaaaaa.html").read_text(encoding="utf-8")
        self.assertIn("公开摘要甲", item)
        self.assertIn("https://arxiv.org/abs/1", item)
        self.assertIn("未经模型评分", item)
        self.assertNotIn("正文全文不该出现", item)

        data = json.loads((out / "data" / "items.json").read_text(encoding="utf-8"))
        self.assertEqual(data["count"], 1)
        first = data["items"][0]
        self.assertEqual(first["source"], src)
        self.assertIsNone(first["score"])
        self.assertEqual(first["title"], "公开论文甲")
        self.assertFalse({"body", "ocr", "status"} & set(first))

    def test_static_pages_and_assets_exist(self):
        rows, _ = self._rows()
        out, _ = self._build(rows)
        for rel in ("daily.html", "about.html", "404.html", ".nojekyll", "assets/site.js", "assets/icon-192.png", "assets/AIHOT-LICENSE.txt"):
            self.assertTrue((out / rel).exists(), rel)

    def test_relative_links_resolve(self):
        rows, _ = self._rows()
        out, _ = self._build(rows)
        import re

        missing = []
        for page in out.rglob("*.html"):
            # 404.html 会被 GitHub Pages 在任意深度返回，只能用站点根路径
            root_paths = page.name == "404.html"
            text = page.read_text(encoding="utf-8")
            for href in re.findall(r'href="([^"]+)"', text):
                if href.startswith(("http", "#", "mailto:")):
                    continue
                if href.startswith("/"):
                    if not root_paths:
                        missing.append(f"{page.relative_to(out)} -> {href}（非 404 页不能用站点根路径）")
                    continue
                target = href.split("?")[0].split("#")[0]
                if target and not (page.parent / target).resolve().exists():
                    missing.append(f"{page.relative_to(out)} -> {href}")
        self.assertEqual(missing, [])

    def test_pagination_when_many_items(self):
        rows, _ = self._rows()
        for i in range(45):
            rows[f"{i:016x}"] = {
                "source": rows["aaaaaaaaaaaaaaaa"]["source"],
                "title": f"批量条目 {i}",
                "url": f"https://arxiv.org/abs/{100 + i}",
                "summary": "摘要",
                "published_at": f"2026-12-{1 + i % 27:02d}T04:00:00+00:00",
                "first_seen": "2026-12-28T04:00:00+00:00",
            }
        out, info = self._build(rows)
        self.assertEqual(info["items"], 46)
        self.assertEqual(info["pages"], 2)
        self.assertTrue((out / "page" / "2.html").exists())
        p2 = (out / "page" / "2.html").read_text(encoding="utf-8")
        self.assertIn("../index.html", p2)
        self.assertIn("../assets/aihot.css", p2)
        self.assertIn("../item/", p2)


class EnrichTest(unittest.TestCase):
    """翻译与评分：纯离线，用假的模型调用。

    校验逻辑（译文前缀/数字/中文、评分 JSON）与回写台账、站点展示一起测。
    """

    def setUp(self):
        self.td = tempfile.TemporaryDirectory()
        self.addCleanup(self.td.cleanup)
        self.repo = Path(self.td.name) / "archive"
        (self.repo / "state").mkdir(parents=True)
        self.key = base64.b64decode(KEY)
        self.approved = json.loads((ROOT / "cloud" / "public-approved.json").read_text(encoding="utf-8"))["sources"][0]
        self.out = Path(self.td.name) / "enrich.json"

    def _seed(self, records):
        (self.repo / "state" / "state.df").write_bytes(archive.seal_json(State(records=records).to_dict(), self.key))

    def _rows(self):
        return {
            "aaaaaaaaaaaaaaaa": {"source": self.approved, "title": "Agents reproduce survey results (n=1,200, 81.5%)",
                                  "url": "https://arxiv.org/abs/1", "summary": "We simulate 1,200 respondents.",
                                  "published_at": "2026-12-28T04:00:00+00:00", "first_seen": "2026-12-28T04:00:00+00:00", "status": "unrated"},
            "bbbbbbbbbbbbbbbb": {"source": "not-approved", "title": "Other", "url": "https://example.org/2",
                                  "summary": "x", "first_seen": "2026-12-28T04:00:00+00:00", "status": "unrated"},
        }

    def test_check_translation(self):
        src = "Agents reproduce survey results (n=1,200, 81.5%)"
        self.assertEqual(enrich.check_translation(src, "智能体复现调查结果（样本 1200 份，81.5%）"), "智能体复现调查结果（样本 1200 份，81.5%）")
        for bad in ("", "以下是译文：智能体复现调查结果（1200，81.5%）", "Agents reproduce survey results", "智能体复现调查结果"):
            with self.assertRaises(enrich.TranslationError, msg=bad):
                enrich.check_translation(src, bad)

    def test_loads_score(self):
        self.assertEqual(enrich._loads_score('{"score": 88, "reason": "新基准"}'), (88, "新基准"))
        self.assertEqual(enrich._loads_score('```json\n{"score": 12.4, "reason": "泛论"}\n```'), (12, "泛论"))
        for bad in ("", "not json", '{"score": 150}', '{"reason": "没有分数"}'):
            with self.assertRaises(enrich.ScoreError, msg=bad):
                enrich._loads_score(bad)

    def test_translator_and_scorer_against_fake_transport(self):
        calls = []

        def post(url, payload, key, timeout):
            calls.append((url, payload["model"]))
            if url == enrich.SF_URL:
                text = payload["messages"][0]["content"]
                if "Agents reproduce" in text:
                    return {"model": enrich.SF_MODEL, "choices": [{"finish_reason": "stop", "message": {"content": "智能体复现调查结果（1200，81.5%）"}}]}
                return {"model": enrich.SF_MODEL, "choices": [{"finish_reason": "stop", "message": {"content": "我们模拟了 1,200 名受访者。"}}]}
            return {"choices": [{"finish_reason": "stop", "message": {"content": '{"score": 82, "reason": "有明确的样本量与复现数据。"}'}}]}

        tr = enrich.Translator("k", post=post, gap=0, sleep=lambda s: None)
        sc = enrich.Scorer("k", post=post, gap=0, sleep=lambda s: None)
        self.assertEqual(tr.translate("Agents reproduce survey results (n=1,200, 81.5%)"), "智能体复现调查结果（1200，81.5%）")
        self.assertEqual(tr.translate("已经是中文的标题"), "已经是中文的标题")  # 中文不再调模型
        self.assertEqual(sc.score("Agents reproduce survey results (n=1,200, 81.5%)", "We simulate 1,200 respondents."), (82, "有明确的样本量与复现数据。"))
        self.assertIn((enrich.SF_URL, enrich.SF_MODEL), calls)
        self.assertIn((enrich.MH_URL, enrich.MH_MODEL), calls)

    def test_enrich_writes_back_and_site_shows_chinese(self):
        rows = self._rows()
        self._seed(rows)

        def post(url, payload, key, timeout):
            if url == enrich.SF_URL:
                text = payload["messages"][0]["content"]
                if "Agents reproduce" in text:
                    return {"model": enrich.SF_MODEL, "choices": [{"finish_reason": "stop", "message": {"content": "智能体复现调查结果（1200，81.5%）"}}]}
                return {"model": enrich.SF_MODEL, "choices": [{"finish_reason": "stop", "message": {"content": "我们模拟了 1,200 名受访者。"}}]}
            return {"choices": [{"finish_reason": "stop", "message": {"content": '{"score": 82, "reason": "有明确的样本量与复现数据。"}'}}]}

        tr = enrich.Translator("k", post=post, gap=0, sleep=lambda s: None)
        sc = enrich.Scorer("k", post=post, gap=0, sleep=lambda s: None)
        res = enrich.enrich(self.repo, self.out, key=self.key, translator=tr, scorer=sc)
        self.assertTrue(res["changed"])
        self.assertEqual((res["translated"], res["scored"], res["failed"], res["pending"]), (1, 1, 0, 0))

        state = State.from_dict(archive.open_file(self.repo / "state" / "state.df", self.key))
        row = state.records["aaaaaaaaaaaaaaaa"]
        self.assertEqual(row["title_zh"], "智能体复现调查结果（1200，81.5%）")
        self.assertEqual(row["summary_zh"], "我们模拟了 1,200 名受访者。")
        self.assertEqual(row["score"], 82)
        self.assertEqual(row["status"], "scored")
        self.assertEqual(row["score_model"], enrich.MH_MODEL)
        self.assertNotIn("title_zh", state.records["bbbbbbbbbbbbbbbb"])  # 非白名单不调模型

        # 再跑一次：没有待处理，不产生变化
        again = enrich.enrich(self.repo, self.out, key=self.key, translator=tr, scorer=sc)
        self.assertFalse(again["changed"])

        # 公开站：中文标题当主标题，英文原标题降到副行，分数和理由上卡片和详情页
        from cloud import site

        out = Path(self.td.name) / "site"
        info = site.build_site(self.repo, out, self.key, CATALOG)
        self.assertEqual(info["items"], 1)
        index = (out / "index.html").read_text(encoding="utf-8")
        self.assertIn("智能体复现调查结果", index)
        self.assertIn("Agents reproduce survey results", index)
        self.assertIn("评分 82", index)
        self.assertIn("混元 MT-7B", index)
        self.assertNotIn("Other", index)
        item = (out / "item" / "aaaaaaaaaaaaaaaa.html").read_text(encoding="utf-8")
        self.assertIn("中文摘要 · 混元 MT-7B 翻译", item)
        self.assertIn("有明确的样本量与复现数据。", item)
        self.assertNotIn("未经模型评分", item)
        data = json.loads((out / "data" / "items.json").read_text(encoding="utf-8"))
        first = data["items"][0]
        self.assertEqual(first["score"], 82)
        self.assertEqual(first["title_orig"], "Agents reproduce survey results (n=1,200, 81.5%)")

    def test_enrich_skips_without_keys(self):
        self._seed(self._rows())
        saved = {k: os.environ.pop(k, None) for k in ("SILICONFLOW_API_KEY", "MODELHUB_API_KEY")}
        try:
            res = enrich.enrich(self.repo, self.out, key=self.key)
        finally:
            for k, v in saved.items():
                if v is not None:
                    os.environ[k] = v
        self.assertTrue(res["skipped"])
        self.assertFalse(res["changed"])


class BackfillTest(unittest.TestCase):
    """历史回填走 package 同一条路：指纹去重、社交硬拦、保留原文日期。"""

    def test_backfill_seed_into_state(self):
        td = tempfile.TemporaryDirectory()
        self.addCleanup(td.cleanup)
        repo = Path(td.name) / "archive"
        (repo / "state").mkdir(parents=True)
        key = base64.b64decode(KEY)
        (repo / "state" / "state.df").write_bytes(archive.seal_json(State().to_dict(), key))
        seed = Path(td.name) / "seed.json"
        rows = [
            {"source": "arxiv", "title": "历史论文一", "url": "https://arxiv.org/abs/2611.00001",
             "summary": "旧摘要", "published_at": "2026-11-02T00:00:00Z", "date": "2026-11-02"},
            {"source": "arxiv", "title": "历史论文一", "url": "https://arxiv.org/abs/2611.00001",
             "summary": "旧摘要", "published_at": "2026-11-02T00:00:00Z", "date": "2026-11-02"},
            {"source": "simile", "title": "旧博客", "url": "https://www.simile.com/blog/gallup-simile",
             "summary": "Simile 旧文", "published_at": "2026-12-08T13:00:00Z", "date": "2026-12-08"},
            {"source": "arxiv", "title": "社交转帖", "url": "https://x.com/a/status/1",
             "summary": "该拦", "published_at": "2026-12-01T00:00:00Z", "date": "2026-12-01"},
        ]
        seed.write_text(json.dumps(rows, ensure_ascii=False), encoding="utf-8")
        out = Path(td.name) / "backfill.json"
        os.environ["JINGTONG_CLOUD"] = "1"
        self.addCleanup(os.environ.pop, "JINGTONG_CLOUD", None)
        res = backfill.cmd_backfill(repo, out, seed_path=seed, key=key)
        self.assertEqual((res["added"], res["unchanged"], res["rejected"]), (2, 1, 1))
        state = State.from_dict(archive.open_file(repo / "state" / "state.df", key))
        self.assertEqual(len(state.records), 2)
        rows_by_source = {r["source"]: r for r in state.records.values()}
        self.assertEqual(rows_by_source["arxiv"]["published_at"], "2026-11-02T00:00:00Z")
        self.assertEqual(rows_by_source["simile"]["title"], "旧博客")
        self.assertEqual(rows_by_source["simile"]["status"], "unrated")
        # 幂等：再灌一次没有新增
        again = backfill.cmd_backfill(repo, out, seed_path=seed, key=key)
        self.assertEqual(again["added"], 0)
        self.assertFalse(again["changed"])

    def test_real_seed_is_clean(self):
        rows = backfill.load_seed()
        self.assertGreater(len(rows), 300)
        sources = {r["source"] for r in rows}
        self.assertTrue({"arxiv", "simile", "humansand"} <= sources)
        from social_platform_hold import held_url

        os.environ["JINGTONG_CLOUD"] = "1"
        self.addCleanup(os.environ.pop, "JINGTONG_CLOUD", None)
        self.assertEqual([r["url"] for r in rows if held_url(r["url"])], [])


if __name__ == "__main__":
    unittest.main(verbosity=2)
