"""Tests for stability (stale-job recovery, failover, mention verify), speed, and monochrome style lock."""
from __future__ import annotations

import asyncio
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from PIL import Image, ImageDraw

from backend import config, db
from backend.pipeline import queue as queue_mod
from backend.pipeline import visual_qa
from backend.providers.base import ChatGPTProvider, ProviderError
from backend.providers.web_provider import WebProvider


class _FakeProvider(ChatGPTProvider):
    name = "web"

    def __init__(self, account, settings, fail_err=None, capture_prompt: list[str] | None = None):
        super().__init__(account, settings)
        self._fail_err = fail_err
        self._capture = capture_prompt
        self._last_chat_url = ""
        self.closed = False

    async def generate_text(self, system: str, user: str, image_paths: list[str] | None = None) -> str:
        return ""

    async def generate_image(self, prompt: str, ref_paths: list[str], out_path: Path) -> Path:
        if self._capture is not None:
            self._capture.append(prompt)
        if self._fail_err is not None:
            raise self._fail_err
        out_path.parent.mkdir(parents=True, exist_ok=True)
        Image.new("RGB", (640, 360), (255, 255, 255)).save(out_path)
        return out_path

    async def close(self):
        self.closed = True


def _make_sketch_png(path: Path, colored: bool = False):
    im = Image.new("RGB", (1024, 576), (255, 255, 255))
    d = ImageDraw.Draw(im)
    if colored:
        d.rectangle((0, 0, 1024, 576), fill=(210, 45, 45), outline=(20, 40, 180), width=8)
        d.ellipse((240, 90, 780, 480), fill=(240, 200, 40), outline=(20, 140, 60), width=6)
    else:
        for x in range(0, 1024, 48):
            d.line((x, 0, x + 24, 576), fill=(15, 15, 15), width=3)
        for y in range(0, 576, 48):
            d.line((0, y, 1024, y + 16), fill=(20, 20, 20), width=3)
        d.ellipse((240, 90, 780, 480), outline=(10, 10, 10), width=6)
    path.parent.mkdir(parents=True, exist_ok=True)
    im.save(path)


class TestStabilitySpeedStyle(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self._tmp_path = Path(self._tmp.name)
        self._orig_db_path = db.DB_PATH
        self._orig_conn = db._conn
        db.DB_PATH = self._tmp_path / "test.db"
        db._conn = None
        db.conn()
        db.set_settings({"provider": "web", "output_dir": str(self._tmp_path / "out"), "qa_enabled": False})
        visual_qa._mono_ref_cache.clear()
        self.proj_id = db.ex(
            "INSERT INTO projects(name, output_dir, created_at) VALUES(?,?,?)",
            ("Proj", str(self._tmp_path / "out"), db.now()),
        )
        self.ep_id = db.ex(
            "INSERT INTO episodes(name, created_at, folder, mode, status, project_id) VALUES(?,?,?,?,?,?)",
            ("Ep", db.now(), str(self._tmp_path / "out" / "ep"), "decoupage", "running", self.proj_id),
        )
        self.acct1 = db.ex(
            "INSERT INTO accounts(kind, name, profile_dir, enabled, status, logged_in, priority) VALUES('web','A1','p1',1,'ok',1,0)"
        )
        self.acct2 = db.ex(
            "INSERT INTO accounts(kind, name, profile_dir, enabled, status, logged_in, priority) VALUES('web','A2','p2',1,'ok',1,1)"
        )

    def tearDown(self):
        if db._conn is not None:
            try:
                db._conn.close()
            except Exception:
                pass
        db._conn = self._orig_conn
        db.DB_PATH = self._orig_db_path
        self._tmp.cleanup()

    def test_monochrome_ref_detection_and_color_leak_qa(self):
        bw_ref = self._tmp_path / "bw_ref.png"
        col_ref = self._tmp_path / "col_ref.png"
        bw_out = self._tmp_path / "bw_out.png"
        col_out = self._tmp_path / "col_out.png"
        _make_sketch_png(bw_ref, colored=False)
        _make_sketch_png(col_ref, colored=True)
        _make_sketch_png(bw_out, colored=False)
        _make_sketch_png(col_out, colored=True)

        self.assertTrue(visual_qa.is_monochrome_ref_set([str(bw_ref)]))
        self.assertFalse(visual_qa.is_monochrome_ref_set([str(col_ref)]))
        self.assertFalse(visual_qa.is_monochrome_ref_set([str(bw_ref), str(col_ref)]))
        self.assertFalse(visual_qa.is_monochrome_ref_set([]))

        # Colored output against monochrome ref must be flagged strongly
        qa_bad = visual_qa.local_technical_qa(col_out, 1920, 1080, ref_paths=[str(bw_ref)])
        self.assertIn("color_in_monochrome_project", qa_bad["issues"])
        self.assertLess(qa_bad["score"], 6.0)

        # B&W output against monochrome ref passes cleanly
        qa_ok = visual_qa.local_technical_qa(bw_out, 1920, 1080, ref_paths=[str(bw_ref)])
        self.assertNotIn("color_in_monochrome_project", qa_ok["issues"])
        self.assertGreaterEqual(qa_ok["score"], 8.0)

        # Real workspace project refs check if present
        real_refs = sorted((ROOT / "assets" / "refs").glob("ref_*.*"))
        if real_refs:
            self.assertTrue(visual_qa.is_monochrome_ref_set([str(p) for p in real_refs]))

    def test_process_injects_color_lock_only_for_monochrome_refs(self):
        bw_ref = self._tmp_path / "bw_ref.png"
        col_ref = self._tmp_path / "col_ref.png"
        _make_sketch_png(bw_ref, colored=False)
        _make_sketch_png(col_ref, colored=True)

        pid_pl = db.ex(
            "INSERT INTO plans(episode_id, number, frame_text, status) VALUES(?,1,'Uncle Sam holding a map','pending')",
            (self.ep_id,),
        )
        iid = db.ex(
            "INSERT INTO images(plan_id, idx, status, updated_at) VALUES(?,1,'pending',?)",
            (pid_pl, db.now()),
        )
        jid = db.ex("INSERT INTO jobs(image_id, state, created_at) VALUES(?,'queued',?)", (iid, db.now()))
        job = db.one("SELECT * FROM jobs WHERE id=?", (jid,))

        captured_bw: list[str] = []
        r1 = queue_mod.QueueRunner()
        with (
            patch.object(queue_mod.skill_loader, "get_prompt", return_value=f"Style. {config.PLACEHOLDER}"),
            patch.object(queue_mod.skill_loader, "get_refs", return_value=[str(bw_ref)]),
            patch.object(queue_mod.pool, "make_provider", side_effect=lambda pn, a, s: _FakeProvider(a, s, capture_prompt=captured_bw)),
        ):
            asyncio.run(r1._process(job, idx=0))
        self.assertEqual(len(captured_bw), 1)
        self.assertIn("[STYLE LOCK:", captured_bw[0])

        # Dark monochrome ref (not white-bg line art) gets [COLOR LOCK:]
        dark_bw_ref = self._tmp_path / "dark_bw_ref.png"
        Image.new("RGB", (512, 288), (40, 40, 40)).save(dark_bw_ref)
        iid_dk = db.ex("INSERT INTO images(plan_id, idx, status, updated_at) VALUES(?,3,'pending',?)", (pid_pl, db.now()))
        jid_dk = db.ex("INSERT INTO jobs(image_id, state, created_at) VALUES(?,'queued',?)", (iid_dk, db.now()))
        job_dk = db.one("SELECT * FROM jobs WHERE id=?", (jid_dk,))
        captured_dk: list[str] = []
        r_dk = queue_mod.QueueRunner()
        with (
            patch.object(queue_mod.skill_loader, "get_prompt", return_value=f"Style. {config.PLACEHOLDER}"),
            patch.object(queue_mod.skill_loader, "get_refs", return_value=[str(dark_bw_ref)]),
            patch.object(queue_mod.pool, "make_provider", side_effect=lambda pn, a, s: _FakeProvider(a, s, capture_prompt=captured_dk)),
        ):
            asyncio.run(r_dk._process(job_dk, idx=0))
        self.assertEqual(len(captured_dk), 1)
        self.assertIn("[COLOR LOCK:", captured_dk[0])
        self.assertNotIn("[STYLE LOCK:", captured_dk[0])

        # Colored project must NOT get [COLOR LOCK:] or [STYLE LOCK:]
        iid2 = db.ex("INSERT INTO images(plan_id, idx, status, updated_at) VALUES(?,2,'pending',?)", (pid_pl, db.now()))
        jid2 = db.ex("INSERT INTO jobs(image_id, state, created_at) VALUES(?,'queued',?)", (iid2, db.now()))
        job2 = db.one("SELECT * FROM jobs WHERE id=?", (jid2,))
        captured_col: list[str] = []
        r2 = queue_mod.QueueRunner()
        with (
            patch.object(queue_mod.skill_loader, "get_prompt", return_value=f"Style. {config.PLACEHOLDER}"),
            patch.object(queue_mod.skill_loader, "get_refs", return_value=[str(col_ref)]),
            patch.object(queue_mod.pool, "make_provider", side_effect=lambda pn, a, s: _FakeProvider(a, s, capture_prompt=captured_col)),
        ):
            asyncio.run(r2._process(job2, idx=0))
        self.assertEqual(len(captured_col), 1)
        self.assertNotIn("[COLOR LOCK:", captured_col[0])
        self.assertNotIn("[STYLE LOCK:", captured_col[0])

    def test_recover_stale_jobs(self):
        pid_pl = db.ex(
            "INSERT INTO plans(episode_id, number, frame_text, status) VALUES(?,1,'Scene','running')",
            (self.ep_id,),
        )
        iid = db.ex(
            "INSERT INTO images(plan_id, idx, status, updated_at) VALUES(?,1,'running',?)",
            (pid_pl, db.now()),
        )
        jid = db.ex("INSERT INTO jobs(image_id, state, created_at) VALUES(?,'running',?)", (iid, db.now()))

        # Stuck 'decoupaging' episode with 0 images -> 'draft'
        ep_dec0 = db.ex(
            "INSERT INTO episodes(name, created_at, folder, mode, status, project_id) VALUES(?,?,?,?,?,?)",
            ("Dec0", db.now(), str(self._tmp_path / "out" / "d0"), "decoupage", "decoupaging", self.proj_id),
        )
        # Stuck 'decoupaging' episode that already has images -> 'stopped'
        ep_dec1 = db.ex(
            "INSERT INTO episodes(name, created_at, folder, mode, status, project_id) VALUES(?,?,?,?,?,?)",
            ("Dec1", db.now(), str(self._tmp_path / "out" / "d1"), "decoupage", "decoupaging", self.proj_id),
        )
        pl_d1 = db.ex("INSERT INTO plans(episode_id, number, frame_text, status) VALUES(?,1,'S','done')", (ep_dec1,))
        db.ex("INSERT INTO images(plan_id, idx, status, updated_at) VALUES(?,1,'done',?)", (pl_d1, db.now()))
        # 0-image 'running' and 'failed' episodes -> 'draft'
        ep_run0 = db.ex(
            "INSERT INTO episodes(name, created_at, folder, mode, status, project_id) VALUES(?,?,?,?,?,?)",
            ("Run0", db.now(), str(self._tmp_path / "out" / "r0"), "decoupage", "running", self.proj_id),
        )
        ep_fail0 = db.ex(
            "INSERT INTO episodes(name, created_at, folder, mode, status, project_id) VALUES(?,?,?,?,?,?)",
            ("Fail0", db.now(), str(self._tmp_path / "out" / "f0"), "decoupage", "failed", self.proj_id),
        )
        # Valid 'done' episode with image -> untouched
        ep_done = db.ex(
            "INSERT INTO episodes(name, created_at, folder, mode, status, project_id) VALUES(?,?,?,?,?,?)",
            ("Done1", db.now(), str(self._tmp_path / "out" / "dn"), "decoupage", "done", self.proj_id),
        )
        pl_dn = db.ex("INSERT INTO plans(episode_id, number, frame_text, status) VALUES(?,1,'S','done')", (ep_done,))
        db.ex("INSERT INTO images(plan_id, idx, status, updated_at) VALUES(?,1,'done',?)", (pl_dn, db.now()))

        r = queue_mod.QueueRunner()
        recovered = r.recover_stale_jobs()
        self.assertEqual(recovered, 5)
        self.assertEqual(db.one("SELECT state FROM jobs WHERE id=?", (jid,))["state"], "queued")
        self.assertEqual(db.one("SELECT status FROM images WHERE id=?", (iid,))["status"], "pending")
        self.assertEqual(db.one("SELECT status FROM episodes WHERE id=?", (ep_dec0,))["status"], "draft")
        self.assertEqual(db.one("SELECT status FROM episodes WHERE id=?", (ep_dec1,))["status"], "stopped")
        self.assertEqual(db.one("SELECT status FROM episodes WHERE id=?", (ep_run0,))["status"], "draft")
        self.assertEqual(db.one("SELECT status FROM episodes WHERE id=?", (ep_fail0,))["status"], "draft")
        self.assertEqual(db.one("SELECT status FROM episodes WHERE id=?", (ep_done,))["status"], "done")

    def test_failover_and_browser_restart_on_provider_error(self):
        r = queue_mod.QueueRunner()
        tried: list[int] = []

        def fake_make(pn, acct, settings):
            tried.append(acct["id"])
            if acct["id"] == self.acct1:
                return _FakeProvider(acct, settings, fail_err=ProviderError("تصویر در زمان مقرر ساخته نشد"))
            return _FakeProvider(acct, settings)

        mock_restart = AsyncMock(return_value=True)
        with (
            patch.object(queue_mod.pool, "make_provider", side_effect=fake_make),
            patch("backend.providers.web_provider.restart_browser", mock_restart),
        ):
            res, chosen = asyncio.run(
                r.run_with_failover(
                    lambda p: p.generate_image("test", [], self._tmp_path / "out.png"),
                    provider_override="web",
                )
            )
        self.assertEqual(tried, [self.acct1, self.acct2])
        self.assertEqual(chosen["id"], self.acct2)
        self.assertTrue(Path(res).is_file())
        mock_restart.assert_awaited_once()
        self.assertEqual(mock_restart.call_args.args[0]["id"], self.acct1)

    def test_try_mention_file_verifies_chip_or_text_replacement(self):
        acct = {"id": self.acct1, "name": "A1", "profile_dir": str(self._tmp_path / "prof")}
        prov = WebProvider(acct, {"web_reuse_refs_in_chat": True})

        fake_item = MagicMock()
        fake_item.click = AsyncMock()
        fake_items = MagicMock()
        fake_items.count = AsyncMock(return_value=1)
        fake_items.evaluate_all = AsyncMock(return_value=["ref_1_abc123.jpg"])
        fake_items.nth = MagicMock(return_value=fake_item)

        fake_page = MagicMock()
        fake_page.locator = MagicMock(return_value=fake_items)
        # Chip count never increases
        fake_page.evaluate = AsyncMock(return_value=0)
        fake_page.wait_for_timeout = AsyncMock()
        fake_page.keyboard = MagicMock()
        fake_page.keyboard.type = AsyncMock()
        fake_page.keyboard.insert_text = AsyncMock()
        fake_page.keyboard.press = AsyncMock()

        fake_box = MagicMock()
        # Raw @ref_1_abc123 text remains un-replaced -> must return False!
        fake_box.inner_text = AsyncMock(return_value="@ref_1_abc123")
        fake_box.evaluate = AsyncMock(return_value=True)

        ok = asyncio.run(prov._try_mention_file(fake_page, fake_box, "ref_1_abc123.jpg", timeout_sec=0.35))
        self.assertFalse(ok)
        self.assertTrue(prov._last_mention_popover_seen)

        # Now chip count increases after click -> must return True!
        eval_calls = {"n": 0}

        async def _chip_inc(_js):
            eval_calls["n"] += 1
            return 0 if eval_calls["n"] == 1 else 1

        fake_page.evaluate = AsyncMock(side_effect=_chip_inc)
        ok2 = asyncio.run(prov._try_mention_file(fake_page, fake_box, "ref_1_abc123.jpg", timeout_sec=0.35))
        self.assertTrue(ok2)

    def test_parse_retry_after_sec_chatgpt_dates(self):
        from datetime import datetime
        from backend.providers import account_pool as pool

        now = datetime.now()
        # Dec 29 / Dec 30 style date parsing (use a future date relative to now)
        msg_tmr = "try again tomorrow at 9:06 am"
        sec_tmr = pool.parse_retry_after_sec(msg_tmr)
        self.assertIsNotNone(sec_tmr)
        self.assertGreater(sec_tmr, 3600)
        self.assertLessEqual(sec_tmr, 48 * 3600)

        msg_time = "try again at 11:59 pm"
        sec_time = pool.parse_retry_after_sec(msg_time)
        self.assertIsNotNone(sec_time)
        self.assertGreaterEqual(sec_time, 60)

        # Month + day + time format matching exact ChatGPT attachment limit banner
        from datetime import timedelta
        future_dt = now + timedelta(days=2)
        mon_abbr = future_dt.strftime("%b").lower()
        msg_md = f"you've reached the limit for file attachments upgrade to add more now, or try again {mon_abbr} {future_dt.day}, 9:06 am"
        sec_md = pool.parse_retry_after_sec(msg_md)
        self.assertIsNotNone(sec_md)
        self.assertGreater(sec_md, 12 * 3600)
        self.assertLess(sec_md, 5 * 86400)

    def test_transient_upload_error_is_not_rate_limit(self):
        from backend.providers.base import RateLimitError

        acct = {"id": self.acct1, "name": "A1", "profile_dir": str(self._tmp_path / "prof2")}
        prov = WebProvider(acct, {"web_reuse_refs_in_chat": True})

        msg_transient = "we're having trouble processing uploads right now. please try again later"
        self.assertIsNotNone(prov._match_transient_upload_error(msg_transient))

        msg_limit = "you've reached the limit for file attachments upgrade to add more now, or try again dec 30, 9:06 am"
        self.assertIsNone(prov._match_transient_upload_error(msg_limit))
        self.assertIsNotNone(prov._match_rate_limit(msg_limit))

        # Verify _check_blockers raises ProviderError (NOT RateLimitError) for transient upload errors
        fake_page = MagicMock()
        fake_page.is_closed = MagicMock(return_value=False)
        fake_page.url = "https://chatgpt.com/c/abc"
        fake_page.title = AsyncMock(return_value="ChatGPT")
        fake_loc = MagicMock()
        fake_loc.count = AsyncMock(return_value=0)
        fake_page.locator = MagicMock(return_value=fake_loc)
        prov._body_text = AsyncMock(return_value=msg_transient)
        prov._extract_last_assistant_text = AsyncMock(return_value="")
        prov._alert_and_last_reply_text = AsyncMock(return_value=msg_transient)

        with self.assertRaises(ProviderError) as ctx:
            asyncio.run(prov._check_blockers(fake_page))
        self.assertNotIsInstance(ctx.exception, RateLimitError)

        # Verify real attachment limit still raises RateLimitError
        prov._body_text = AsyncMock(return_value=msg_limit)
        prov._alert_and_last_reply_text = AsyncMock(return_value=msg_limit)
        with self.assertRaises(RateLimitError):
            asyncio.run(prov._check_blockers(fake_page))

    def test_is_generating_image_status(self):
        acct = {"id": self.acct1, "name": "A1", "profile_dir": str(self._tmp_path / "prof3")}
        prov = WebProvider(acct, {})
        self.assertTrue(prov._is_generating_image_status("Creating image..."))
        self.assertTrue(prov._is_generating_image_status("Getting started"))
        self.assertTrue(prov._is_generating_image_status("در حال ساخت تصویر..."))
        self.assertFalse(prov._is_generating_image_status("Here is a long explanation about why I could not do that. " * 5))
        self.assertFalse(prov._is_generating_image_status("Sure! What style would you prefer?"))

    def test_ref_style_profile_mild_tint_and_lineart_drift_qa(self):
        bw_ref = self._tmp_path / "bw_ref_p.png"
        dark_bw_ref = self._tmp_path / "dark_bw_ref_p.png"
        col_ref = self._tmp_path / "col_ref_p.png"
        _make_sketch_png(bw_ref, colored=False)
        Image.new("RGB", (1024, 576), (35, 35, 35)).save(dark_bw_ref)
        _make_sketch_png(col_ref, colored=True)

        p_bw = visual_qa.ref_style_profile([str(bw_ref)])
        self.assertTrue(p_bw["has_refs"])
        self.assertTrue(p_bw["is_monochrome"])
        self.assertTrue(p_bw["is_white_bg_lineart"])

        p_dk = visual_qa.ref_style_profile([str(dark_bw_ref)])
        self.assertTrue(p_dk["is_monochrome"])
        self.assertFalse(p_dk["is_white_bg_lineart"])

        p_col = visual_qa.ref_style_profile([str(col_ref)])
        self.assertFalse(p_col["is_monochrome"])
        self.assertFalse(p_col["is_white_bg_lineart"])

        real_refs = sorted((ROOT / "assets" / "refs").glob("ref_*.*"))
        if real_refs:
            p_real = visual_qa.ref_style_profile([str(p) for p in real_refs])
            self.assertTrue(p_real["is_monochrome"])
            self.assertTrue(p_real["is_white_bg_lineart"])

        # Mild tint on valid white-bg line art -> mild_color_tint only
        mild_out = self._tmp_path / "mild_out.png"
        _make_sketch_png(mild_out, colored=False)
        with Image.open(mild_out) as im:
            rgb = im.convert("RGB")
            d = ImageDraw.Draw(rgb)
            # Small subtle warm-tint wash (~3% of pixels, keeping white_pct high)
            d.rectangle((260, 120, 440, 220), fill=(245, 220, 170))
            # Slightly tint white background so mean_s > 6.0 and <= 16.0
            px = rgb.load()
            for y in range(rgb.height):
                for x in range(rgb.width):
                    r, g, b = px[x, y]
                    if r > 220 and g > 220 and b > 220:
                        px[x, y] = (252, 248, 238)
            rgb.save(mild_out)

        qa_mild = visual_qa.local_technical_qa(mild_out, 1920, 1080, ref_paths=[str(bw_ref)])
        self.assertIn("mild_color_tint", qa_mild["issues"])
        self.assertNotIn("color_in_monochrome_project", qa_mild["issues"])
        self.assertNotIn("style_lineart_drift", qa_mild["issues"])

        # Cleaning mild tint resolves issue with score >= 8.0
        self.assertTrue(visual_qa.clean_monochrome_tint(mild_out))
        qa_clean = visual_qa.local_technical_qa(mild_out, 1920, 1080, ref_paths=[str(bw_ref)])
        self.assertNotIn("mild_color_tint", qa_clean["issues"])
        self.assertNotIn("color_in_monochrome_project", qa_clean["issues"])
        self.assertGreaterEqual(qa_clean["score"], 8.0)

        # Dark/heavy-gray 3D/painterly drift against white-bg line-art ref
        drift_out = self._tmp_path / "drift_out.png"
        im_d = Image.new("RGB", (1024, 576), (110, 110, 110))
        dd = ImageDraw.Draw(im_d)
        for x in range(0, 1024, 32):
            dd.line((x, 0, x + 20, 576), fill=(30, 30, 30), width=4)
        dd.ellipse((240, 90, 780, 480), fill=(150, 150, 150), outline=(10, 10, 10), width=6)
        im_d.save(drift_out)

        qa_drift = visual_qa.local_technical_qa(drift_out, 1920, 1080, ref_paths=[str(bw_ref)])
        self.assertIn("style_lineart_drift", qa_drift["issues"])
        self.assertLess(qa_drift["score"], 6.5)

    def test_prepare_named_extra_refs_monochrome_guard(self):
        from backend import skill_loader

        col_char = self._tmp_path / "hero_color.png"
        _make_sketch_png(col_char, colored=True)
        orig_bytes = col_char.read_bytes()

        with patch.object(skill_loader, "project_refs_dir", return_value=self._tmp_path / "proj_refs"):
            paths_bw, names_bw = skill_loader.prepare_named_extra_refs(
                self.proj_id,
                [{"path": str(col_char), "tag": "hero"}],
                english_slug="testproj",
                monochrome_guard=True,
            )
            self.assertEqual(len(paths_bw), 1)
            self.assertTrue(names_bw[0].endswith("_bw.png"))
            with Image.open(paths_bw[0]) as sim:
                mean_s, pct_col = visual_qa.measure_color_saturation(sim.convert("RGB"))
            self.assertLess(mean_s, 1.0)
            self.assertEqual(pct_col, 0.0)
            # Original colored character ref must remain untouched
            self.assertEqual(col_char.read_bytes(), orig_bytes)

            # Without monochrome_guard, colored copy keeps its original name and colors
            paths_raw, names_raw = skill_loader.prepare_named_extra_refs(
                self.proj_id,
                [{"path": str(col_char), "tag": "hero"}],
                english_slug="testproj",
                monochrome_guard=False,
            )
            self.assertEqual(len(paths_raw), 1)
            self.assertFalse(names_raw[0].endswith("_bw.png"))
            self.assertEqual(paths_raw[0].read_bytes(), orig_bytes)

    def test_post_gen_qa_cleans_mild_tint_and_regens_style_drift(self):
        bw_ref = self._tmp_path / "bw_ref_q.png"
        _make_sketch_png(bw_ref, colored=False)

        mild_out = self._tmp_path / "mild_qa.png"
        _make_sketch_png(mild_out, colored=False)
        with Image.open(mild_out) as im:
            rgb = im.convert("RGB")
            px = rgb.load()
            for y in range(rgb.height):
                for x in range(rgb.width):
                    r, g, b = px[x, y]
                    if r > 220 and g > 220 and b > 220:
                        px[x, y] = (252, 248, 238)
            rgb.save(mild_out)

        pid_pl = db.ex(
            "INSERT INTO plans(episode_id, number, frame_text, status) VALUES(?,1,'Line art scene','done')",
            (self.ep_id,),
        )
        iid_mild = db.ex(
            "INSERT INTO images(plan_id, idx, status, path, review, version, updated_at) VALUES(?,1,'done',?,'pending',1,?)",
            (pid_pl, str(mild_out), db.now()),
        )
        r = queue_mod.QueueRunner()
        asyncio.run(
            r._run_post_gen_qa(
                iid_mild,
                mild_out,
                "Line art scene",
                1920,
                1080,
                {"qa_auto_regen": False, "qa_min_score": 6.0},
                project_id=self.proj_id,
                plan_id=pid_pl,
                episode_id=self.ep_id,
                expected_version=1,
                ref_paths=[str(bw_ref)],
                base_ref_paths=[str(bw_ref)],
            )
        )
        row_m = db.one("SELECT version, qa_score, qa_retries FROM images WHERE id=?", (iid_mild,))
        self.assertEqual(row_m["version"], 2)
        self.assertEqual(row_m["qa_retries"], 0)
        self.assertGreaterEqual(row_m["qa_score"], 8.0)
        self.assertIsNone(db.one("SELECT id FROM jobs WHERE image_id=?", (iid_mild,)))

        # Style drift (dark gray render) triggers 1 auto-regen even when qa_auto_regen is False
        drift_out = self._tmp_path / "drift_qa.png"
        im_d = Image.new("RGB", (1024, 576), (110, 110, 110))
        dd = ImageDraw.Draw(im_d)
        for x in range(0, 1024, 32):
            dd.line((x, 0, x + 20, 576), fill=(30, 30, 30), width=4)
        dd.ellipse((240, 90, 780, 480), fill=(150, 150, 150), outline=(10, 10, 10), width=6)
        im_d.save(drift_out)

        iid_drift = db.ex(
            "INSERT INTO images(plan_id, idx, status, path, review, version, updated_at) VALUES(?,2,'done',?,'pending',1,?)",
            (pid_pl, str(drift_out), db.now()),
        )
        asyncio.run(
            r._run_post_gen_qa(
                iid_drift,
                drift_out,
                "Line art scene",
                1920,
                1080,
                {"qa_auto_regen": False, "qa_min_score": 6.0},
                project_id=self.proj_id,
                plan_id=pid_pl,
                episode_id=self.ep_id,
                expected_version=1,
                ref_paths=[str(bw_ref)],
                base_ref_paths=[str(bw_ref)],
            )
        )
        row_d = db.one("SELECT status, qa_retries, edit_source_path FROM images WHERE id=?", (iid_drift,))
        self.assertEqual(row_d["qa_retries"], 1)
        self.assertEqual(row_d["status"], "pending")
        self.assertEqual(row_d["edit_source_path"], "")
        self.assertIsNotNone(db.one("SELECT id FROM jobs WHERE image_id=? AND state='queued'", (iid_drift,)))

    def test_win_kill_cmd_regex_boundary_safety(self):
        import re
        from backend.providers.web_provider import _build_win_kill_cmd

        prof1 = self._tmp_path / "profiles" / "acct_1"
        cmd = _build_win_kill_cmd(prof1)
        self.assertIn("chrome*", cmd)
        self.assertIn("msedge*", cmd)
        self.assertIn("headless_shell*", cmd)
        # Verify the exact regex boundary logic matches acct_1 and rejects acct_10 / acct_11
        pat = re.compile(re.escape(str(prof1.resolve())) + r'(?=$|[\s"\'\\/])')
        self.assertIsNotNone(pat.search(f'--user-data-dir="{prof1.resolve()}"'))
        self.assertIsNotNone(pat.search(f"--user-data-dir={prof1.resolve()} --flag"))
        self.assertIsNotNone(pat.search(f"--user-data-dir={prof1.resolve()}\\"))
        self.assertIsNone(pat.search(f"--user-data-dir={self._tmp_path / 'profiles' / 'acct_10'}"))
        self.assertIsNone(pat.search(f"--user-data-dir={self._tmp_path / 'profiles' / 'acct_11'}"))

    def test_parse_retry_after_no_7day_lock_and_no_filename_hijack(self):
        from datetime import datetime, timedelta
        from backend.providers import account_pool as pool

        now = datetime.now()
        # Filename tokens must NOT hijack cooldown parsing
        future_dt = now + timedelta(days=2)
        mon_abbr = future_dt.strftime("%b").lower()
        msg_fn = f"you've reached the limit. try again {mon_abbr} {future_dt.day}, 9:06 am processing scene_10s.png part_1h.jpg"
        sec_fn = pool.parse_retry_after_sec(msg_fn)
        self.assertIsNotNone(sec_fn)
        self.assertGreater(sec_fn, 12 * 3600)

        # Past date earlier today (more than 12h ago) must NOT jump to next year (no 7-day lockout)
        msg_past = "try again dec 29, 12:49 am"
        if now.month == 12 and now.day == 29 and now.hour >= 13:
            self.assertIsNone(pool.parse_retry_after_sec(msg_past))
        # Explicitly verify with a past date in the current month via same-year logic
        past_dt = now - timedelta(days=2)
        msg_past2 = f"try again {past_dt.strftime('%b').lower()} {past_dt.day}, 12:05 am"
        if past_dt.year == now.year:
            self.assertIsNone(pool.parse_retry_after_sec(msg_past2))

    def test_health_score_smoothing_and_mark_test_ok_preserves_cooldown(self):
        from datetime import datetime, timedelta
        from backend.providers import account_pool as pool

        # Brand-new account with 1 transient failure must NOT plummet to 0.0
        a_new = db.ex(
            "INSERT INTO accounts(kind, name, enabled, status, logged_in, priority, images_done, fail_count, success_streak) "
            "VALUES('web','New1',1,'ok',1,0,0,1,0)"
        )
        row_new = db.one("SELECT * FROM accounts WHERE id=?", (a_new,))
        self.assertGreater(pool.account_health_score(row_new), 60.0)

        # Expired limited status gets no -15 penalty; active limited does
        past_iso = (datetime.now() - timedelta(hours=2)).isoformat(timespec="seconds")
        future_iso = (datetime.now() + timedelta(hours=2)).isoformat(timespec="seconds")
        db.ex("UPDATE accounts SET status='limited', cooldown_until=?, session_images=7, success_streak=3 WHERE id=?", (past_iso, a_new))
        s_exp = pool.account_health_score(db.one("SELECT * FROM accounts WHERE id=?", (a_new,)))
        db.ex("UPDATE accounts SET status='limited', cooldown_until=? WHERE id=?", (future_iso, a_new))
        s_act = pool.account_health_score(db.one("SELECT * FROM accounts WHERE id=?", (a_new,)))
        self.assertAlmostEqual(s_exp - s_act, 15.0, places=1)

        # mark_test_ok must NOT clear active limited/cooldown_until or inflate success_streak
        pool.mark_test_ok(a_new, email="new1@example.com")
        after_t = db.one("SELECT status, cooldown_until, session_images, success_streak, email, logged_in FROM accounts WHERE id=?", (a_new,))
        self.assertEqual(after_t["status"], "limited")
        self.assertEqual(after_t["cooldown_until"], future_iso)
        self.assertEqual(after_t["session_images"], 7)
        self.assertEqual(after_t["success_streak"], 3)
        self.assertEqual(after_t["email"], "new1@example.com")
        self.assertEqual(after_t["logged_in"], 1)

        # mark_test_ok DOES recover auth_error -> ok
        db.ex("UPDATE accounts SET status='auth_error', logged_in=0, last_error='expired' WHERE id=?", (a_new,))
        pool.mark_test_ok(a_new)
        after_auth = db.one("SELECT status, logged_in, last_error FROM accounts WHERE id=?", (a_new,))
        self.assertEqual(after_auth["status"], "ok")
        self.assertEqual(after_auth["logged_in"], 1)
        self.assertIsNone(after_auth["last_error"])

    def test_failover_switch_cap_no_repick_and_web_lease(self):
        # Add 3 more accounts (total 5)
        for i in range(3, 6):
            db.ex(
                "INSERT INTO accounts(kind, name, profile_dir, enabled, status, logged_in, priority) "
                "VALUES('web', ?, ?, 1, 'ok', 1, ?)",
                (f"A{i}", f"p{i}", i),
            )
        r = queue_mod.QueueRunner()
        tried: list[int] = []
        busy_during_call: list[bool] = []

        def fake_make(pn, acct, settings):
            async def _fail_op():
                busy_during_call.append(int(acct["id"]) in r._busy)
                tried.append(int(acct["id"]))
                raise ProviderError("خطای موقت تست")

            p = _FakeProvider(acct, settings)
            p.generate_image = lambda *a, **kw: _fail_op()
            return p

        with (
            patch.object(queue_mod.pool, "make_provider", side_effect=fake_make),
            patch("backend.providers.web_provider.restart_browser", AsyncMock(return_value=True)),
        ):
            with self.assertRaises(ProviderError):
                # Pass lease=False — web MUST still enforce effective_lease=True
                asyncio.run(
                    r.run_with_failover(
                        lambda p: p.generate_image("t", [], self._tmp_path / "x.png"),
                        lease=False,
                        provider_override="web",
                    )
                )
        # Initial attempt + max 3 switches = 4 unique accounts tried (no re-picking!)
        self.assertEqual(len(tried), 4)
        self.assertEqual(len(set(tried)), 4)
        self.assertTrue(all(busy_during_call))

    def test_transient_upload_markers_and_diag_projects(self):
        from backend import diag_log

        prov = WebProvider({"id": self.acct1, "name": "A1", "profile_dir": str(self._tmp_path / "p_m")}, {})
        self.assertIsNotNone(prov._match_transient_upload_error("Unable to upload file right now"))
        self.assertIsNotNone(prov._match_transient_upload_error("Something went wrong. Please try again later."))
        self.assertIsNone(prov._match_transient_upload_error("You've reached the limit for file attachments"))

        report = diag_log.build_diagnostic_report(include_log_tail=5)
        self.assertIn("--- PROJECTS (", report)

    def test_upload_idle_raises_when_spinner_stuck(self):
        from backend.providers.base import ProviderError

        prov = WebProvider({"id": self.acct1, "name": "A1", "profile_dir": str(self._tmp_path / "p_up1")}, {})
        fake_page = MagicMock()
        fake_page.wait_for_timeout = AsyncMock()
        fake_page.evaluate = AsyncMock(return_value=True)
        prov._check_blockers = AsyncMock()
        prov._save_debug_screenshot = AsyncMock(return_value="upload_stalled.png")

        with self.assertRaises(ProviderError):
            asyncio.run(prov._wait_upload_idle(fake_page, timeout_sec=0.05))
        prov._save_debug_screenshot.assert_awaited_once()
        self.assertEqual(prov._save_debug_screenshot.call_args.args[1], "upload_stalled")

    def test_upload_files_no_double_upload_and_hard_bound(self):
        from backend.providers.base import ProviderError

        ref_file = self._tmp_path / "ref_up.png"
        _make_sketch_png(ref_file, colored=False)
        prov = WebProvider({"id": self.acct1, "name": "A1", "profile_dir": str(self._tmp_path / "p_up2")}, {})
        fake_page = MagicMock()
        fake_page.wait_for_timeout = AsyncMock()

        # When attachment count increases (0 -> 1), _attach_files_once is called only once
        prov._count_composer_attachments = AsyncMock(side_effect=[0, 1])
        prov._attach_files_once = AsyncMock()
        prov._wait_upload_idle = AsyncMock()
        asyncio.run(prov._upload_files(fake_page, [str(ref_file)]))
        self.assertEqual(prov._attach_files_once.await_count, 1)

        # Hard bound triggers ProviderError if _upload_files_inner stalls
        async def _stall(*_args, **_kwargs):
            await asyncio.sleep(5)

        async def _fake_bound(coro, *_args, **_kwargs):
            coro.close()
            raise ProviderError("locked")

        with patch.object(prov, "_upload_files_inner", side_effect=_stall), \
             patch("backend.providers.web_provider._wait_bound", side_effect=_fake_bound):
            with self.assertRaises(ProviderError):
                asyncio.run(prov._upload_files(fake_page, [str(ref_file)]))

    def test_upload_limit_and_transient_markers_expanded(self):
        prov = WebProvider({"id": self.acct1, "name": "A1", "profile_dir": str(self._tmp_path / "p_up3")}, {})
        self.assertIsNotNone(prov._match_rate_limit("You have reached the limit for file attachments today."))
        self.assertIsNotNone(prov._match_rate_limit("File attachment limit exceeded."))
        self.assertIsNotNone(prov._match_transient_upload_error("Upload failed, please retry."))
        self.assertIsNotNone(prov._match_transient_upload_error("Could not upload your image."))
        self.assertIsNotNone(prov._match_transient_upload_error("Couldn't upload file."))


if __name__ == "__main__":
    unittest.main()
