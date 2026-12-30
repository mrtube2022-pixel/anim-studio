"""Focused unit tests covering all approved hardening & pipeline improvements."""
from __future__ import annotations

import asyncio
import base64
import io
import itertools
import json
import os
import tempfile
import time
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

from fastapi.testclient import TestClient
from PIL import Image, ImageDraw

from backend import app as app_mod
from backend import config, db, mcp_server, skill_loader
from backend.pipeline import decoupage, prompt as prompt_mod, queue as queue_mod, visual_qa
from backend.pipeline.queue import QueueRunner, enqueue_regenerate, select_plan_characters
from backend.providers.api_provider import OpenAIAPIProvider
from backend.providers.base import PolicyRefusalError, ProviderError
from backend.providers.gemini_provider import GeminiAPIProvider
from backend.providers.web_provider import WebProvider


def _png_bytes(w: int = 128, h: int = 72, color=(30, 100, 160)) -> bytes:
    buf = io.BytesIO()
    im = Image.new("RGB", (w, h), color)
    d = ImageDraw.Draw(im)
    for x in range(0, w, 16):
        d.rectangle([x, 8, x + 8, h - 8], fill=((x * 9) % 255, 180, 120))
    im.save(buf, "PNG")
    return buf.getvalue()


class HardeningImprovementsTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self._root = Path(self._tmp.name)
        self._orig_db = db.DB_PATH
        self._orig_refs = skill_loader.REFS_DIR
        self._orig_cfg_refs = config.REFS_DIR
        self._orig_mcp_dir = mcp_server.MCP_MEMORY_DIR
        self._orig_test_mode = os.environ.get("DECOUPAGE_TEST_MODE")
        os.environ["DECOUPAGE_TEST_MODE"] = "1"
        if db._conn is not None:
            db._conn.close()
            db._conn = None
        db.DB_PATH = self._root / "test_hardening.db"
        mcp_server.MCP_MEMORY_DIR = self._root / "mcp_memory"
        refs = self._root / "refs"
        refs.mkdir(parents=True, exist_ok=True)
        skill_loader.REFS_DIR = refs
        config.REFS_DIR = refs
        db.conn()
        out_dir = str(self._root / "out")
        db.ex("UPDATE projects SET output_dir=? WHERE id=1", (out_dir,))
        db.set_settings({"output_dir": out_dir, "provider": "mock", "qa_enabled": False})
        db.ex(
            "INSERT INTO assets(kind,title,path_or_text,project_id,created_at) VALUES('prompt','t',?,1,?)",
            ("Fixed style. Scene: (موضوع)", db.now()),
        )

    def tearDown(self):
        if db._conn is not None:
            db._conn.close()
            db._conn = None
        db.DB_PATH = self._orig_db
        skill_loader.REFS_DIR = self._orig_refs
        config.REFS_DIR = self._orig_cfg_refs
        mcp_server.MCP_MEMORY_DIR = self._orig_mcp_dir
        if self._orig_test_mode is None:
            os.environ.pop("DECOUPAGE_TEST_MODE", None)
        else:
            os.environ["DECOUPAGE_TEST_MODE"] = self._orig_test_mode
        queue_mod.runner._inflight_qa.clear()
        self._tmp.cleanup()

    # ---- Item 1: Director Critic Pass --------------------------------------
    def test_critic_pass_forwards_series_context_preserves_contrast_and_honors_all_styles(self):
        calls: list[tuple[str, str]] = []

        class _FakeProv:
            async def generate_text(self, sys_p: str, usr_p: str):
                calls.append((sys_p, usr_p))
                if len(calls) == 1:
                    return json.dumps([
                        {"shot": 1, "mood": "آرام", "contrast": False, "director_note": "", "prompt_fa": "صحنه ۱", "prompt_en": "scene 1"},
                        {"shot": 2, "mood": "آرام", "contrast": False, "director_note": "", "prompt_fa": "صحنه ۲", "prompt_en": "scene 2"},
                    ])
                return json.dumps([
                    {"shot": 1, "mood": "کنایی", "contrast": True, "director_note": "تضاد کمدی", "prompt_fa": "صحنه ۱ اصلاح‌شده", "prompt_en": "wide shot scene 1"},
                    {"shot": 2, "mood": "پرتنش", "contrast": False, "director_note": "", "prompt_fa": "صحنه ۲ اصلاح‌شده", "prompt_en": "close up scene 2"},
                ])

        plans = [
            {"number": 1, "narration": "نریشن اول", "frame_text": "", "prompt_en": ""},
            {"number": 2, "narration": "نریشن دوم", "frame_text": "", "prompt_en": ""},
        ]
        merged = asyncio.run(
            decoupage.generate_prompts_for_plans(
                _FakeProv(),
                plans,
                limit=10,
                project_id=1,
                directing_style="balanced",
                run_critic=True,
                series_context="مجموعه طنز تاریخی قاجار",
            )
        )
        self.assertEqual(len(calls), 2)
        self.assertIn("مجموعه طنز تاریخی قاجار", calls[1][0])
        self.assertTrue(merged[0]["contrast"])
        self.assertEqual(merged[0]["is_contrast"], 1)
        self.assertEqual(merged[0]["prompt_en"], "wide shot scene 1")

        # Verify endpoint honors director_critic_pass across ALL styles (e.g. balanced)
        client = TestClient(app_mod.app)
        self.assertFalse(client.get("/api/settings").json()["director_critic_pass"])
        client.put("/api/settings", json={"director_critic_pass": True})
        ep = client.post(
            "/api/episodes",
            json={"name": "CriticBalanced", "mode": "direct", "text": "پلان ۱: اول\nپلان ۲: دوم", "project_id": 1},
        ).json()
        calls.clear()

        async def _fake_failover(op, **kw):
            return await op(_FakeProv()), None

        with patch.object(app_mod.runner, "run_with_failover", side_effect=_fake_failover):
            r = client.post(f"/api/episodes/{ep['id']}/generate_prompts", json={"directing_style": "balanced"})
        self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual(len(calls), 2)
        self.assertEqual(r.json()["plans"][0]["is_contrast"], 1)

    # ---- Item 9: Visual QA -------------------------------------------------
    def test_visual_qa_gemini_interactions_ref_selection_rule_scope_and_directive_preservation(self):
        # Seed 3 base refs and 2 extra character refs
        for i in range(1, 4):
            p = skill_loader.REFS_DIR / f"ref_{i}.png"
            p.write_bytes(_png_bytes(800, 600, (10 * i, 50, 90)))
            db.ex("INSERT INTO assets(kind,slot,path_or_text,project_id,created_at) VALUES('ref',?,?,1,?)", (i, str(p), db.now()))

        char1 = self._root / "char1.png"
        char2 = self._root / "char2.png"
        char1.write_bytes(_png_bytes(600, 600, (120, 40, 40)))
        char2.write_bytes(_png_bytes(600, 600, (40, 120, 40)))
        out_img = self._root / "gen.png"
        out_img.write_bytes(_png_bytes(1024, 576, (60, 80, 120)))

        # Seed rules with different scopes: only 'image' and 'both' must reach QA
        db.ex("INSERT INTO rules(type,scope,text,project_id,enabled,created_at) VALUES('dont','decoupage','DECOUPAGE_ONLY_RULE',1,1,?)", (db.now(),))
        db.ex("INSERT INTO rules(type,scope,text,project_id,enabled,created_at) VALUES('dont','image','IMAGE_ONLY_RULE',1,1,?)", (db.now(),))
        db.ex("INSERT INTO rules(type,scope,text,project_id,enabled,created_at) VALUES('do','both','BOTH_SCOPE_RULE',1,1,?)", (db.now(),))

        # Seed Gemini API account
        db.ex("INSERT INTO accounts(kind,name,api_key,enabled,status,priority) VALUES('gemini','GemQA','AIzaFakeQA',1,'ok',0)")

        ep_dir = self._root / "out" / "qa_ep"
        ep_dir.mkdir(parents=True, exist_ok=True)
        eid = db.ex("INSERT INTO episodes(project_id,name,folder,created_at,mode,status) VALUES(1,'QAEp',?,?,'direct','done')", (str(ep_dir), db.now()))
        pid = db.ex(
            "INSERT INTO plans(episode_id,number,narration,frame_text,prompt_en,status) VALUES(?,1,'@hero و @pet در بازار','صحنه','long scene','done')",
            (eid,),
        )
        iid = db.ex("INSERT INTO images(plan_id,idx,path,status,review,version,updated_at) VALUES(?,1,?,'done','pending',1,?)", (pid, str(out_img), db.now()))
        db.ex("INSERT INTO episode_characters(episode_id,name,tag,english_tag,description,path,created_at) VALUES(?,?,?,?,?,?,?)", (eid, "قهرمان", "hero", "hero", "کت آبی", str(char1), db.now()))
        db.ex("INSERT INTO episode_characters(episode_id,name,tag,english_tag,description,path,created_at) VALUES(?,?,?,?,?,?,?)", (eid, "حیوان", "pet", "pet", "گربه سفید", str(char2), db.now()))

        captured_init: list[dict] = []
        captured_calls: list[dict] = []

        class _FakeInteractions:
            def create(self, **kwargs):
                captured_calls.append(kwargs)
                return SimpleNamespace(output_text='{"score": 8.8, "issues": [], "hint": "", "fix_prompt": ""}')

        class _FakeClient:
            def __init__(self, api_key=None, http_options=None):
                captured_init.append({"api_key": api_key, "http_options": http_options})
                self.interactions = _FakeInteractions()

        # 1) Long prompt with trailing directives must NOT truncate away [Character ref: ...] or USER_FIX:
        long_prompt = ("A very detailed background description. " * 35) + "\n[Character ref: قهرمان (@hero)]\n[USER REVISION — MANDATORY FIXES: USER_FIX: make hat red]"
        with patch("google.genai.Client", _FakeClient):
            res = asyncio.run(
                visual_qa.evaluate_image(
                    image_id=iid,
                    image_path=out_img,
                    prompt=long_prompt,
                    project_id=1,
                    plan_id=pid,
                    base_ref_paths=skill_loader.get_refs(1),
                    extra_ref_paths=[str(char1), str(char2)],
                )
            )
        self.assertEqual(res["provider"], "gemini_vision")
        self.assertEqual(captured_init[0]["http_options"]["timeout"], 25_000)
        inp = captured_calls[0]["input"]
        img_parts = [p for p in inp if p.get("type") == "image"]
        # 1 generated image + 1 base style ref + 2 extra char refs = 4 JPEG thumbnails
        self.assertEqual(len(img_parts), 4)
        for p in img_parts:
            self.assertEqual(p["mime_type"], "image/jpeg")
        txt_part = next(p["text"] for p in inp if p.get("type") == "text")
        self.assertIn("[Character ref: قهرمان (@hero)]", txt_part)
        self.assertIn("USER_FIX: make hat red", txt_part)
        self.assertIn("IMAGE_ONLY_RULE", txt_part)
        self.assertIn("BOTH_SCOPE_RULE", txt_part)
        self.assertNotIn("DECOUPAGE_ONLY_RULE", txt_part)

        # 2) Manual POST /api/images/{iid}/qa forwards selected character/object refs
        captured_calls.clear()
        client = TestClient(app_mod.app)
        with patch("google.genai.Client", _FakeClient):
            r = client.post(f"/api/images/{iid}/qa")
        self.assertEqual(r.status_code, 200, r.text)
        img_parts_manual = [p for p in captured_calls[0]["input"] if p.get("type") == "image"]
        self.assertEqual(len(img_parts_manual), 4)
        txt_manual = next(p["text"] for p in captured_calls[0]["input"] if p.get("type") == "text")
        self.assertIn("1 base style ref + 2 character/object ref(s)", txt_manual)

    def test_qa_auto_regen_guards_and_inflight_qa_waits_for_premiere_auto_open(self):
        ep_dir = self._root / "out" / "qa_guard"
        plan_dir = ep_dir / "Plan_01"
        plan_dir.mkdir(parents=True, exist_ok=True)
        img_path = plan_dir / "1.png"
        img_path.write_bytes(_png_bytes())

        eid = db.ex("INSERT INTO episodes(project_id,name,folder,created_at,mode,status) VALUES(1,'QAGuard',?,?,'direct','running')", (str(ep_dir), db.now()))
        pid = db.ex("INSERT INTO plans(episode_id,number,frame_text,status) VALUES(?,1,'scene','done')", (eid,))
        iid = db.ex("INSERT INTO images(plan_id,idx,path,status,review,version,updated_at) VALUES(?,1,?,'done','approved',1,?)", (pid, str(img_path), db.now()))

        qr = QueueRunner()
        low_qa = {"score": 3.0, "notes": "bad", "issues": ["blurry"], "provider": "local_tech", "fix_hint": "sharpen"}
        # Guard 1: already approved -> MUST NOT auto-regen
        with patch.object(visual_qa, "evaluate_image", new=AsyncMock(return_value=low_qa)):
            asyncio.run(qr._run_post_gen_qa(iid, img_path, "scene", 1920, 1080, {"qa_auto_regen": True, "qa_min_score": 6.0}, project_id=1, plan_id=pid, episode_id=eid, expected_version=1))
        self.assertIsNone(db.one("SELECT id FROM jobs WHERE image_id=?", (iid,)))

        # Guard 2: version mismatch -> MUST NOT auto-regen
        db.ex("UPDATE images SET review='pending', version=2 WHERE id=?", (iid,))
        with patch.object(visual_qa, "evaluate_image", new=AsyncMock(return_value=low_qa)):
            asyncio.run(qr._run_post_gen_qa(iid, img_path, "scene", 1920, 1080, {"qa_auto_regen": True, "qa_min_score": 6.0}, project_id=1, plan_id=pid, episode_id=eid, expected_version=1))
        self.assertIsNone(db.one("SELECT id FROM jobs WHERE image_id=?", (iid,)))

        # Guard 3: when qa_auto_regen=True and QA task is in-flight, refresh_status waits before marking done/premiere_auto_open
        db.set_settings({"qa_auto_regen": True, "premiere_auto_open": True})
        db.ex("UPDATE episodes SET status='running' WHERE id=?", (eid,))

        async def _scenario():
            gate = asyncio.Event()
            fake_task = asyncio.create_task(gate.wait())
            queue_mod.runner._inflight_qa[eid] = {fake_task}
            try:
                with patch("backend.pipeline.premiere.launch_premiere") as mock_launch:
                    queue_mod.refresh_status(pid, eid)
                    self.assertEqual(db.one("SELECT status FROM episodes WHERE id=?", (eid,))["status"], "running")
                    self.assertEqual(mock_launch.call_count, 0)

                    # When qa_auto_regen is OFF, refresh_status does NOT block on in-flight QA
                    db.set_settings({"qa_auto_regen": False, "premiere_auto_open": False})
                    queue_mod.refresh_status(pid, eid)
                    self.assertEqual(db.one("SELECT status FROM episodes WHERE id=?", (eid,))["status"], "done")
            finally:
                gate.set()
                await fake_task
                queue_mod.runner._inflight_qa.clear()

        asyncio.run(_scenario())

    # ---- Item 3A & 3B: Retry run_after backoff + PolicyRefusalError --------
    def test_queue_retry_run_after_backoff_and_policy_refusal_fast_fail(self):
        ep_dir = self._root / "out" / "retry_ep"
        ep_dir.mkdir(parents=True, exist_ok=True)
        eid = db.ex("INSERT INTO episodes(project_id,name,folder,created_at,mode,status) VALUES(1,'RetryEp',?,?,'direct','running')", (str(ep_dir), db.now()))
        pid = db.ex("INSERT INTO plans(episode_id,number,frame_text,status) VALUES(?,1,'scene','pending')", (eid,))
        iid1 = db.ex("INSERT INTO images(plan_id,idx,status,updated_at) VALUES(?,1,'pending',?)", (pid, db.now()))
        j1 = db.ex("INSERT INTO jobs(image_id,state,created_at) VALUES(?,'running',?)", (iid1, db.now()))

        qr = QueueRunner()
        job1 = db.one("SELECT * FROM jobs WHERE id=?", (j1,))

        # 1) Retryable failure sets future run_after WITHOUT sleeping; _claim skips until run_after passes
        t0 = time.monotonic()
        with patch.object(qr, "run_with_failover", new=AsyncMock(side_effect=ProviderError("transient error"))):
            asyncio.run(qr._process(job1, 0))
        elapsed = time.monotonic() - t0
        self.assertLess(elapsed, 1.5)  # no 3s blocking sleep!
        row_j1 = db.one("SELECT state, attempts, run_after FROM jobs WHERE id=?", (j1,))
        self.assertEqual(row_j1["state"], "queued")
        self.assertEqual(row_j1["attempts"], 1)
        self.assertTrue(bool(row_j1["run_after"]))
        self.assertIsNone(qr._claim(0))  # held back by run_after

        past = (datetime.now() - timedelta(seconds=5)).isoformat(timespec="seconds")
        db.ex("UPDATE jobs SET run_after=? WHERE id=?", (past, j1))
        claimed = qr._claim(0)
        self.assertIsNotNone(claimed)
        self.assertEqual(claimed["id"], j1)

        # 2) PolicyRefusalError fails fast (0 retries) and never penalizes account fail_count
        aid = db.ex("INSERT INTO accounts(kind,name,api_key,enabled,status,fail_count) VALUES('api','HealthyA','sk-x',1,'ok',0)")
        iid2 = db.ex("INSERT INTO images(plan_id,idx,status,updated_at) VALUES(?,2,'pending',?)", (pid, db.now()))
        j2 = db.ex("INSERT INTO jobs(image_id,state,created_at) VALUES(?,'running',?)", (iid2, db.now()))
        job2 = db.one("SELECT * FROM jobs WHERE id=?", (j2,))
        with patch.object(qr, "run_with_failover", new=AsyncMock(side_effect=PolicyRefusalError("content policy refusal"))):
            asyncio.run(qr._process(job2, 0))
        row_j2 = db.one("SELECT state, attempts, error FROM jobs WHERE id=?", (j2,))
        self.assertEqual(row_j2["state"], "failed")
        self.assertEqual(row_j2["attempts"], 1)
        self.assertEqual(db.one("SELECT status FROM images WHERE id=?", (iid2,))["status"], "failed")
        self.assertEqual(db.one("SELECT fail_count FROM accounts WHERE id=?", (aid,))["fail_count"], 0)

        # 3) Persian policy refusal mentioning "محدودیت" is classified as PolicyRefusalError, NOT RateLimitError
        web_aid = db.ex("INSERT INTO accounts(kind,name,enabled,status,logged_in) VALUES('web','W1',1,'ok',1)")
        wprov = WebProvider(db.one("SELECT * FROM accounts WHERE id=?", (web_aid,)), {})
        fa_refusal = "متأسفانه به دلیل محدودیت‌های سیاست محتوا قادر به ساخت این تصویر نیستم."
        self.assertIsNotNone(wprov._match_policy_refusal(fa_refusal))
        self.assertIsNone(wprov._match_rate_limit(fa_refusal))
        # Explicit quota phrase still triggers rate limit
        self.assertIsNotNone(wprov._match_rate_limit("شما به محدودیت تولید تصویر رسیده‌اید"))

    # ---- Item 7C: Manual Regen Job Priority + Window Function _claim -------
    def test_job_priority_window_function_claim_and_retry_failed_priority(self):
        ep_dir = self._root / "out" / "prio_ep"
        ep_dir.mkdir(parents=True, exist_ok=True)
        eid = db.ex("INSERT INTO episodes(project_id,name,folder,created_at,mode,status) VALUES(1,'PrioEp',?,?,'direct','running')", (str(ep_dir), db.now()))
        pid = db.ex("INSERT INTO plans(episode_id,number,frame_text,status) VALUES(?,1,'scene','pending')", (eid,))
        i_batch = db.ex("INSERT INTO images(plan_id,idx,status,updated_at) VALUES(?,1,'pending',?)", (pid, db.now()))
        i_fail = db.ex("INSERT INTO images(plan_id,idx,status,updated_at) VALUES(?,2,'failed',?)", (pid, db.now()))
        i_manual = db.ex("INSERT INTO images(plan_id,idx,status,updated_at) VALUES(?,3,'done',?)", (pid, db.now()))

        j_batch = db.ex("INSERT INTO jobs(image_id,priority,state,created_at) VALUES(?,0,'queued',?)", (i_batch, db.now()))

        client = TestClient(app_mod.app)
        self.assertEqual(client.post(f"/api/episodes/{eid}/retry_failed").status_code, 200)
        self.assertEqual(client.post(f"/api/images/{i_manual}/regenerate").status_code, 200)

        j_fail = db.one("SELECT id, priority FROM jobs WHERE image_id=?", (i_fail,))
        j_manual = db.one("SELECT id, priority FROM jobs WHERE image_id=?", (i_manual,))
        self.assertEqual(j_fail["priority"], 5)
        self.assertEqual(j_manual["priority"], 10)

        qr = QueueRunner()
        c1 = qr._claim(0)
        c2 = qr._claim(0)
        c3 = qr._claim(0)
        self.assertEqual([c1["id"], c2["id"], c3["id"]], [j_manual["id"], j_fail["id"], j_batch])

    # ---- Item 2 & 7A: ProseMirror DOM Erase & _fetch Retries ---------------
    def test_web_provider_prosemirror_dom_erase_and_fetch_retries(self):
        aid = db.ex("INSERT INTO accounts(kind,name,enabled,status,logged_in) VALUES('web','WDom',1,'ok',1)")
        prov = WebProvider(db.one("SELECT * FROM accounts WHERE id=?", (aid,)), {})

        fake_page = MagicMock()
        fake_page.keyboard.press = AsyncMock()
        fake_page.keyboard.type = AsyncMock()
        fake_page.wait_for_timeout = AsyncMock()
        mock_items = MagicMock()
        mock_items.count = AsyncMock(return_value=0)
        fake_page.locator.return_value = mock_items

        # When ProseMirror DOM removal succeeds, NO Backspace keys are pressed
        mock_box = MagicMock()
        mock_box.evaluate = AsyncMock(return_value=True)
        with patch.object(prov, "_move_caret_to_end", new=AsyncMock()):
            found = asyncio.run(prov._try_mention_file(fake_page, mock_box, "proj_abcdef.png", timeout_sec=0.05))
        self.assertFalse(found)
        pressed_keys = [c.args[0] for c in fake_page.keyboard.press.call_args_list]
        self.assertNotIn("Backspace", pressed_keys)

        # _fetch retries transient failure and succeeds on 2nd attempt via JS handle screenshot fallback
        sample_png = _png_bytes(64, 64)
        fake_el = MagicMock()
        fake_el.bounding_box = AsyncMock(return_value={"width": 512, "height": 512})
        fake_el.screenshot = AsyncMock(side_effect=[RuntimeError("transient"), sample_png])
        fake_handle = MagicMock()
        fake_handle.as_element.return_value = fake_el
        fake_handle.dispose = AsyncMock()

        fetch_page = MagicMock()
        fetch_page.evaluate = AsyncMock(side_effect=RuntimeError("cors"))
        fetch_page.evaluate_handle = AsyncMock(return_value=fake_handle)
        with patch("backend.providers.web_provider.asyncio.sleep", new=AsyncMock()):
            got = asyncio.run(prov._fetch(fetch_page, "blob:https://chatgpt.com/abc"))
        self.assertEqual(got, sample_png)
        self.assertEqual(fake_el.screenshot.await_count, 2)

    # ---- Item 7B: Safe Idle Chrome Auto-Reaper -----------------------------
    def test_idle_chrome_reaper_safety_guards(self):
        a_idle = db.ex("INSERT INTO accounts(kind,name,enabled,status,logged_in) VALUES('web','Idle',1,'ok',1)")
        a_busy = db.ex("INSERT INTO accounts(kind,name,enabled,status,logged_in) VALUES('web','Busy',1,'ok',1)")
        a_bot = db.ex("INSERT INTO accounts(kind,name,enabled,status,logged_in) VALUES('web','Bot',1,'bot_check',1)")
        a_blocked = db.ex("INSERT INTO accounts(kind,name,enabled,status,logged_in) VALUES('web','Blocked',1,'ok',1)")
        a_watch = db.ex("INSERT INTO accounts(kind,name,enabled,status,logged_in) VALUES('web','Watch',1,'ok',1)")
        a_unused = db.ex("INSERT INTO accounts(kind,name,enabled,status,logged_in) VALUES('web','Unused',1,'ok',1)")

        qr = QueueRunner()
        qr._idle_reap_sec = 10.0
        old_t = time.monotonic() - 600.0
        for aid in (a_idle, a_busy, a_bot, a_blocked, a_watch):
            qr._worker_account_last_used[aid] = old_t
        qr._busy.add(a_busy)
        qr.blocked_account_id = a_blocked

        closed_ids: list[int] = []

        async def _fake_close(acct):
            closed_ids.append(acct["id"])
            return True

        # Guard: paused -> reaps NOTHING
        qr.pause("paused for test")
        with patch("backend.providers.web_provider.close_idle_browser", side_effect=_fake_close), \
             patch("backend.providers.web_provider.is_watching_login", side_effect=lambda aid: aid == a_watch):
            reaped_paused = asyncio.run(qr._reap_idle_browsers())
        self.assertEqual(reaped_paused, [])
        self.assertEqual(closed_ids, [])

        # Unpaused -> reaps ONLY a_idle (skips busy, bot_check, blocked, watching_login, and never-used a_unused)
        qr.resume()
        qr.blocked_account_id = a_blocked
        with patch("backend.providers.web_provider.close_idle_browser", side_effect=_fake_close), \
             patch("backend.providers.web_provider.is_watching_login", side_effect=lambda aid: aid == a_watch):
            reaped = asyncio.run(qr._reap_idle_browsers())
        self.assertEqual(reaped, [a_idle])
        self.assertEqual(closed_ids, [a_idle])
        self.assertNotIn(a_unused, closed_ids)

    # ---- Item 4: Image-to-Image Edit on Dislike + API Empty-Refs Fallback --
    def test_edit_current_image_end_to_end_across_api_gemini_and_web_providers(self):
        client = TestClient(app_mod.app)
        ep_dir = self._root / "out" / "edit_ep"
        plan_dir = ep_dir / "Plan_01"
        plan_dir.mkdir(parents=True, exist_ok=True)
        img1_path = plan_dir / "1.png"
        img2_path = plan_dir / "2.png"
        img1_path.write_bytes(_png_bytes(128, 72, (20, 40, 60)))
        img2_path.write_bytes(_png_bytes(128, 72, (40, 20, 60)))
        base_ref = skill_loader.REFS_DIR / "ref_1.png"
        base_ref.write_bytes(_png_bytes(64, 64, (10, 80, 90)))
        db.ex("INSERT INTO assets(kind,slot,path_or_text,project_id,created_at) VALUES('ref',1,?,1,?)", (str(base_ref), db.now()))

        eid = db.ex("INSERT INTO episodes(project_id,name,folder,created_at,mode,status) VALUES(1,'EditEp',?,?,'direct','done')", (str(ep_dir), db.now()))
        pid = db.ex("INSERT INTO plans(episode_id,number,frame_text,prompt_en,status) VALUES(?,1,'قهرمان','A hero in room','done')", (eid,))
        iid1 = db.ex("INSERT INTO images(plan_id,idx,path,status,review,version,updated_at) VALUES(?,1,?,'done','pending',1,?)", (pid, str(img1_path), db.now()))
        iid2 = db.ex("INSERT INTO images(plan_id,idx,path,status,review,version,updated_at) VALUES(?,2,?,'done','pending',1,?)", (pid, str(img2_path), db.now()))

        # 1) edit_current_image=True (default) persists archived old/1_v1.png in edit_source_path
        r1 = client.post(
            f"/api/images/{iid1}/review",
            json={"review": "rejected", "comment": "کلاه قرمز شود", "regenerate": True, "edit_current_image": True},
        )
        self.assertEqual(r1.status_code, 200, r1.text)
        im1 = db.one("SELECT edit_source_path, regen_hint FROM images WHERE id=?", (iid1,))
        archived_1 = plan_dir / "old" / "1_v1.png"
        self.assertEqual(Path(im1["edit_source_path"]), archived_1)
        self.assertTrue(archived_1.is_file())

        # 2) edit_current_image=False clears edit_source_path (from scratch with USER_FIX:)
        r2 = client.post(
            f"/api/images/{iid2}/review",
            json={"review": "rejected", "comment": "از اول بکش", "regenerate": True, "edit_current_image": False},
        )
        self.assertEqual(r2.status_code, 200, r2.text)
        im2 = db.one("SELECT edit_source_path, regen_hint FROM images WHERE id=?", (iid2,))
        self.assertEqual(im2["edit_source_path"], "")
        self.assertEqual(im2["regen_hint"], "USER_FIX:از اول بکش")

        # 3) OpenAIAPIProvider: edit_source_path FIRST + [EDIT TARGET], AND images.generate fallback when refs empty!
        out_b64 = base64.b64encode(_png_bytes(128, 72)).decode("ascii")
        fake_resp = SimpleNamespace(data=[SimpleNamespace(b64_json=out_b64, url=None)])
        oai_edit_calls: list[dict] = []
        oai_gen_calls: list[dict] = []

        oai_prov = OpenAIAPIProvider(
            {"id": 1, "kind": "api", "name": "OAI", "api_key": "sk-test"},
            {"edit_source_path": str(archived_1), "crop_16_9": True},
        )

        async def _fake_edit(**kw):
            oai_edit_calls.append({"names": [f.name for f in kw["image"]], "prompt": kw["prompt"]})
            return fake_resp

        async def _fake_gen(**kw):
            oai_gen_calls.append(kw)
            return fake_resp

        oai_prov.client.images.edit = _fake_edit
        oai_prov.client.images.generate = _fake_gen
        asyncio.run(oai_prov.generate_image("scene fix", [str(base_ref)], self._root / "oai_out1.png"))
        self.assertEqual(len(oai_edit_calls), 1)
        self.assertEqual(Path(oai_edit_calls[0]["names"][0]), archived_1)
        self.assertIn("[EDIT TARGET: Image 1", oai_edit_calls[0]["prompt"])

        # Empty refs + no edit_source_path -> falls back to images.generate cleanly
        oai_prov.settings["edit_source_path"] = ""
        asyncio.run(oai_prov.generate_image("plain scene", [], self._root / "oai_out2.png"))
        self.assertEqual(len(oai_gen_calls), 1)

        # 4) GeminiAPIProvider: edit_source_path FIRST + [EDIT TARGET]
        gem_calls: list[dict] = []

        class _FakeGemInteractions:
            def create(self, **kw):
                gem_calls.append(kw)
                return SimpleNamespace(output_image=SimpleNamespace(data=out_b64))

        class _FakeGemClient:
            def __init__(self, api_key=None, http_options=None):
                self.interactions = _FakeGemInteractions()

        with patch("google.genai.Client", _FakeGemClient):
            gem_prov = GeminiAPIProvider(
                {"id": 2, "kind": "gemini", "name": "Gem", "api_key": "AIzaTest"},
                {"edit_source_path": str(archived_1), "crop_16_9": True},
            )
            asyncio.run(gem_prov.generate_image("scene fix", [str(base_ref)], self._root / "gem_out1.png"))
        self.assertEqual(len(gem_calls), 1)
        gem_inp = gem_calls[0]["input"]
        first_img_b64 = gem_inp[0]["data"]
        self.assertEqual(base64.b64decode(first_img_b64), archived_1.read_bytes())
        self.assertIn("[EDIT TARGET: Image 1", gem_inp[-1]["text"])

        # 5) WebProvider: uploads edit_source_path as one-off attachment bypassing @-probing & uploaded_extra_refs
        # while still reusing base refs via @
        web_aid = db.ex("INSERT INTO accounts(kind,name,enabled,status,logged_in) VALUES('web','WebEdit',1,'ok',1)")
        _, base_names, base_hash = skill_loader.prepare_named_refs(1, ref_paths=[str(base_ref)], english_slug="main_proj")
        db.ex(
            "INSERT INTO chatgpt_project_sync(account_id,project_id,chatgpt_project_url,chatgpt_project_name,refs_hash,ref_filenames,supported,last_synced_at,uploaded_extra_refs) "
            "VALUES(?,1,'','Main',?,?,1,?,'{}')",
            (web_aid, base_hash, json.dumps(base_names), db.now()),
        )
        wprov = WebProvider(
            db.one("SELECT * FROM accounts WHERE id=?", (web_aid,)),
            {
                "web_reuse_refs_in_chat": True,
                "project_id": 1,
                "project_name": "Main",
                "english_slug": "main_proj",
                "base_ref_paths": [str(base_ref)],
                "edit_source_path": str(archived_1),
                "crop_16_9": True,
            },
        )
        fake_page = MagicMock()
        fake_page.url = "https://chatgpt.com/"
        fake_page.locator.return_value.count = AsyncMock(return_value=0)
        fake_page.locator.return_value.first.click = AsyncMock()
        fake_page.keyboard.press = AsyncMock()
        fake_page.wait_for_timeout = AsyncMock()
        fake_clock = itertools.count(100, 5)
        with patch.object(wprov, "_new_chat", new=AsyncMock(return_value=fake_page)), \
             patch.object(wprov, "_safe_close_page", new=AsyncMock()), \
             patch.object(wprov, "_check_blockers", new=AsyncMock()), \
             patch.object(wprov, "_try_mention_file", new=AsyncMock(return_value=True)) as mock_probe, \
             patch.object(wprov, "_send_after_mentions", new=AsyncMock()) as mock_send_after, \
             patch.object(wprov, "_find_generated_image", new=AsyncMock(return_value={"src": "blob:ed", "width": 128, "height": 72})), \
             patch.object(wprov, "_fetch", new=AsyncMock(return_value=_png_bytes(128, 72))), \
             patch("backend.providers.web_provider.time.time", side_effect=lambda: next(fake_clock)):
            asyncio.run(wprov.generate_image("fix hat", [str(base_ref)], self._root / "web_ed.png"))
        # Probed ONLY base ref via @ (never probed archived_1)
        self.assertEqual(mock_probe.await_count, 1)
        self.assertEqual(mock_probe.call_args.args[2], base_names[0])
        # Uploaded ONLY archived_1 as one-off attachment with [EDIT TARGET: ...] prompt
        self.assertEqual(mock_send_after.call_args.kwargs["extra_files"], [str(archived_1)])
        self.assertIn("[EDIT TARGET:", mock_send_after.call_args.args[2])
        # archived_1 was NEVER saved to uploaded_extra_refs
        sync_row = db.one("SELECT uploaded_extra_refs FROM chatgpt_project_sync WHERE account_id=? AND project_id=1", (web_aid,))
        self.assertEqual(json.loads(sync_row["uploaded_extra_refs"]), {})

    # ---- Item 5A, 5B, 5C: Non-Aspect Prompt Assembly -----------------------
    def test_non_aspect_prompt_assembly_bilingual_rules_ref_roles_and_variant_angle(self):
        # Insert 3 rules with equal weight; query should rank the matching lantern/library rule first even with limit=1
        db.ex("INSERT INTO rules(type,scope,text,weight,project_id,enabled,created_at) VALUES('do','image','نور فانوس کتابخانه گرم باشد',1,1,1,?)", (db.now(),))
        db.ex("INSERT INTO rules(type,scope,text,weight,project_id,enabled,created_at) VALUES('do','image','کشتی دریایی موج بلند داشته باشد',1,1,1,?)", (db.now(),))
        db.ex("INSERT INTO rules(type,scope,text,weight,project_id,enabled,created_at) VALUES('do','image','جنگل برفی زمستانی سفید باشد',1,1,1,?)", (db.now(),))

        assembled = prompt_mod.build_image_prompt(
            "Fixed style: (موضوع)",
            "A hero reading in an old library",
            limit=1,
            project_id=1,
            query_text="کتابخانه قدیمی با نور فانوس گرم",
        )
        self.assertIn("نور فانوس کتابخانه گرم باشد", assembled)
        self.assertNotIn("جنگل برفی", assembled)

        # Verify QueueRunner._process injects Ref roles (when extra_refs present) and Variant angle (when idx>=2 and no regen_hint)
        base_ref = skill_loader.REFS_DIR / "ref_1.png"
        base_ref.write_bytes(_png_bytes(64, 64))
        db.ex("INSERT INTO assets(kind,slot,path_or_text,project_id,created_at) VALUES('ref',1,?,1,?)", (str(base_ref), db.now()))
        char_ref = self._root / "hero.png"
        char_ref.write_bytes(_png_bytes(64, 64))

        ep_dir = self._root / "out" / "asm_ep"
        ep_dir.mkdir(parents=True, exist_ok=True)
        eid = db.ex("INSERT INTO episodes(project_id,name,folder,created_at,mode,status) VALUES(1,'AsmEp',?,?,'direct','running')", (str(ep_dir), db.now()))
        pid = db.ex("INSERT INTO plans(episode_id,number,narration,frame_text,prompt_en,status) VALUES(?,1,'حضور @hero در کتابخانه','صحنه','hero in library','pending')", (eid,))
        db.ex("INSERT INTO episode_characters(episode_id,name,tag,english_tag,description,path,created_at) VALUES(?,?,?,?,?,?,?)", (eid, "قهرمان", "hero", "hero", "", str(char_ref), db.now()))
        iid2 = db.ex("INSERT INTO images(plan_id,idx,status,updated_at) VALUES(?,2,'pending',?)", (pid, db.now()))
        j2 = db.ex("INSERT INTO jobs(image_id,state,created_at) VALUES(?,'running',?)", (iid2, db.now()))

        captured_prompts: list[str] = []

        async def _fake_failover(op, **kw):
            class _P:
                async def generate_image(self, pr, refs, out):
                    captured_prompts.append(pr)
                    out.parent.mkdir(parents=True, exist_ok=True)
                    out.write_bytes(_png_bytes())
                    return out
            return await op(_P()), None

        qr = QueueRunner()
        with patch.object(qr, "run_with_failover", side_effect=_fake_failover):
            asyncio.run(qr._process(db.one("SELECT * FROM jobs WHERE id=?", (j2,)), 0))
        self.assertEqual(len(captured_prompts), 1)
        self.assertIn("[Ref roles:", captured_prompts[0])
        self.assertIn("[Variant 2:", captured_prompts[0])

    # ---- Item 6A: Smarter Persian Character Matching -----------------------
    def test_select_plan_characters_persian_normalization_and_word_boundaries(self):
        ali_f = self._root / "ali.png"
        hero_f = self._root / "hero.png"
        kol_f = self._root / "kolah.png"
        untagged_f = self._root / "guide.png"
        for f in (ali_f, hero_f, kol_f, untagged_f):
            f.write_bytes(_png_bytes(16, 16))

        chars = [
            {"id": 1, "name": "علي", "tag": "ali", "english_tag": "ali", "path": str(ali_f)},
            {"id": 2, "name": "قهرمان", "tag": "hero", "english_tag": "hero", "path": str(hero_f)},
            {"id": 3, "name": "کلاه‌قرمزی", "tag": "آرش", "english_tag": "arash", "path": str(kol_f)},
            {"id": 4, "name": "راوی", "tag": "narrator", "english_tag": "narrator", "path": str(untagged_f)},
        ]
        # Plan 1: Persian ی/ک/ا + ZWNJ->space + diacritics match علي and کلاه قرمزی / ارش
        p1 = {"number": 1, "narration": "عَلِی و کلاه قرمزی وارد شدند", "decoupage_text": "", "frame_text": "", "prompt_en": ""}
        # Plan 2: False substring traps ("quality" contains "ali", "superhero" contains "hero")
        p2 = {"number": 2, "narration": "صحنه خالی", "decoupage_text": "", "frame_text": "", "prompt_en": "high quality superhero flying"}
        # Plan 3: Explicit @hero token
        p3 = {"number": 3, "narration": "", "decoupage_text": "کلوزآپ @hero روی پل", "frame_text": "", "prompt_en": ""}
        all_plans = [p1, p2, p3]

        c1 = [c["tag"] for c in select_plan_characters(chars, p1, all_plans)]
        c2 = [c["tag"] for c in select_plan_characters(chars, p2, all_plans)]
        c3 = [c["tag"] for c in select_plan_characters(chars, p3, all_plans)]

        self.assertEqual(c1, ["ali", "آرش", "narrator"])
        # Plan 2 must ONLY get the untagged fallback ('narrator'), NOT 'ali' or 'hero'!
        self.assertEqual(c2, ["narrator"])
        self.assertEqual(c3, ["hero", "narrator"])

        # Persian punctuation (، ؛ ؟) must act as word boundaries, while Persian substrings (تعلیم/علیم) must NOT match
        p_punct = {"number": 4, "narration": "علی، کجاست؟ آرش؛ منتظر است.", "decoupage_text": "", "frame_text": "", "prompt_en": ""}
        p_sub = {"number": 5, "narration": "تعلیم و علیم در مدرسه", "decoupage_text": "", "frame_text": "", "prompt_en": ""}
        all_plans_ext = [p1, p2, p3, p_punct, p_sub]
        self.assertEqual([c["tag"] for c in select_plan_characters(chars, p_punct, all_plans_ext)], ["ali", "آرش", "narrator"])
        self.assertEqual([c["tag"] for c in select_plan_characters(chars, p_sub, all_plans_ext)], ["narrator"])

    def test_visual_qa_gemini_fallback_model_and_openai_failover(self):
        out_img = self._root / "qa_failover.png"
        out_img.write_bytes(_png_bytes(1024, 576, (50, 90, 130)))
        ep_dir = self._root / "out" / "qa_fo"
        ep_dir.mkdir(parents=True, exist_ok=True)
        eid = db.ex("INSERT INTO episodes(project_id,name,folder,created_at,mode,status) VALUES(1,'QAFo',?,?,'direct','done')", (str(ep_dir), db.now()))
        pid = db.ex("INSERT INTO plans(episode_id,number,frame_text,status) VALUES(?,1,'scene','done')", (eid,))
        iid = db.ex("INSERT INTO images(plan_id,idx,path,status,review,version,updated_at) VALUES(?,1,?,'done','pending',1,?)", (pid, str(out_img), db.now()))

        db.set_settings({"gemini_text_model": "gemini-2.5-flash"})
        db.ex("INSERT INTO accounts(kind,name,api_key,enabled,status,priority) VALUES('gemini','GemBroken','AIzaBad',1,'ok',0)")
        db.ex("INSERT INTO accounts(kind,name,api_key,enabled,status,priority) VALUES('api','OAIBackup','sk-backup',1,'ok',0)")

        seen_gem_models: list[str] = []

        class _FailingGemInteractions:
            def create(self, **kw):
                seen_gem_models.append(kw["model"])
                raise RuntimeError("429 quota exceeded")

        class _FailingGemClient:
            def __init__(self, api_key=None, http_options=None):
                self.interactions = _FailingGemInteractions()

        class _FakeResp:
            status_code = 200

            def json(self):
                return {
                    "choices": [
                        {"message": {"content": '{"score": 9.0, "issues": [], "hint": "", "fix_prompt": ""}'}}
                    ]
                }

        class _FakeHttpxClient:
            def __init__(self, timeout=25.0):
                pass

            async def __aenter__(self):
                return self

            async def __aexit__(self, *a):
                return False

            async def post(self, url, headers=None, json=None):
                return _FakeResp()

        with patch("google.genai.Client", _FailingGemClient), \
             patch("httpx.AsyncClient", _FakeHttpxClient):
            res = asyncio.run(visual_qa.evaluate_image(iid, out_img, "scene", project_id=1, plan_id=pid))

        self.assertEqual(seen_gem_models, ["gemini-4-hydrogen"])
        self.assertEqual(res["provider"], "openai_vision")

    def test_qa_auto_regen_end_to_end_waits_for_regen_before_premiere_auto_open(self):
        ep_dir = self._root / "out" / "qa_e2e"
        ep_dir.mkdir(parents=True, exist_ok=True)
        eid = db.ex("INSERT INTO episodes(project_id,name,folder,created_at,mode,status) VALUES(1,'QAE2E',?,?,'direct','running')", (str(ep_dir), db.now()))
        pid = db.ex("INSERT INTO plans(episode_id,number,frame_text,status) VALUES(?,1,'scene','pending')", (eid,))
        iid = db.ex("INSERT INTO images(plan_id,idx,status,review,version,updated_at) VALUES(?,1,'pending','pending',1,?)", (pid, db.now()))
        j1 = db.ex("INSERT INTO jobs(image_id,state,created_at) VALUES(?,'running',?)", (iid, db.now()))

        db.set_settings({"qa_enabled": True, "qa_auto_regen": True, "qa_min_score": 6.0, "premiere_auto_open": True})
        qr = QueueRunner()

        async def _fake_failover(op, **kw):
            class _P:
                async def generate_image(self, pr, refs, out):
                    out.parent.mkdir(parents=True, exist_ok=True)
                    out.write_bytes(_png_bytes())
                    return out
            return await op(_P()), None

        qa_results = iter([
            {"score": 3.5, "notes": "blurry", "issues": ["blurry"], "provider": "local_tech", "fix_hint": "sharpen face"},
            {"score": 9.2, "notes": "sharp", "issues": [], "provider": "local_tech", "fix_hint": ""},
        ])

        async def _fake_eval(**kw):
            await asyncio.sleep(0.02)
            return next(qa_results)

        async def _scenario():
            with patch.object(qr, "run_with_failover", side_effect=_fake_failover), \
                 patch.object(visual_qa, "evaluate_image", side_effect=_fake_eval), \
                 patch("backend.pipeline.premiere.build_premiere_xml", return_value=(ep_dir / "reel.xml", {"plans_included": 1})), \
                 patch("backend.pipeline.premiere.launch_premiere", return_value={"name": "Premiere"}) as mock_launch:
                # Pass 1: _process completes image v1, spawns QA -> episode MUST stay 'running' while QA is in-flight
                await qr._process(db.one("SELECT * FROM jobs WHERE id=?", (j1,)), 0)
                self.assertEqual(db.one("SELECT status FROM episodes WHERE id=?", (eid,))["status"], "running")
                self.assertEqual(mock_launch.call_count, 0)

                # Wait for QA pass 1 -> low score triggers auto-regen; Premiere MUST NOT launch prematurely
                await asyncio.gather(*list(qr._inflight_qa.get(eid, ())))
                self.assertEqual(mock_launch.call_count, 0)
                self.assertEqual(db.one("SELECT status FROM episodes WHERE id=?", (eid,))["status"], "running")
                j2 = db.one("SELECT * FROM jobs WHERE image_id=? AND state='queued'", (iid,))
                self.assertIsNotNone(j2)
                self.assertEqual(j2["priority"], 0)

                # Pass 2: process auto-regen job -> QA passes -> Premiere launches EXACTLY ONCE
                db.ex("UPDATE jobs SET state='running' WHERE id=?", (j2["id"],))
                await qr._process(db.one("SELECT * FROM jobs WHERE id=?", (j2["id"],)), 0)
                self.assertEqual(mock_launch.call_count, 0)
                await asyncio.gather(*list(qr._inflight_qa.get(eid, ())))
                self.assertEqual(db.one("SELECT status FROM episodes WHERE id=?", (eid,))["status"], "done")
                self.assertEqual(mock_launch.call_count, 1)

        asyncio.run(_scenario())

    def test_policy_refusal_no_false_positive_on_persian_story_and_reaper_busy_lock_and_plan_priority(self):
        # 1) Ordinary Persian story text must NOT trigger policy refusal
        web_aid = db.ex("INSERT INTO accounts(kind,name,enabled,status,logged_in) VALUES('web','WStory',1,'ok',1)")
        wprov = WebProvider(db.one("SELECT * FROM accounts WHERE id=?", (web_aid,)), {})
        self.assertIsNone(wprov._match_policy_refusal("قهرمان قوانین ایمنی کارگاه را رعایت کرد و کاری مغایر با قوانین شهر نکرد."))
        self.assertIsNotNone(wprov._match_policy_refusal("این درخواست مغایر با قوانین محتوا است."))
        self.assertIsNotNone(wprov._match_policy_refusal("به دلیل قوانین ایمنی ما امکان ساخت این تصویر وجود ندارد."))

        # 2) Reaper marks account busy during async close_idle_browser so workers cannot race it
        qr = QueueRunner()
        qr._idle_reap_sec = 10.0
        qr._worker_account_last_used[web_aid] = time.monotonic() - 600.0
        busy_during_close: list[bool] = []

        async def _check_busy_close(acct):
            busy_during_close.append(qr.is_account_busy(acct["id"]))
            return True

        with patch("backend.providers.web_provider.close_idle_browser", side_effect=_check_busy_close), \
             patch("backend.providers.web_provider.is_watching_login", return_value=False):
            reaped = asyncio.run(qr._reap_idle_browsers())
        self.assertEqual(reaped, [web_aid])
        self.assertEqual(busy_during_close, [True])
        self.assertFalse(qr.is_account_busy(web_aid))

        # 3) Single-plan edit with regenerate=True when plan has NO existing images still sets priority=10
        client = TestClient(app_mod.app)
        ep_dir = self._root / "out" / "plan_prio"
        ep_dir.mkdir(parents=True, exist_ok=True)
        eid = db.ex("INSERT INTO episodes(project_id,name,folder,created_at,mode,status) VALUES(1,'PlanPrio',?,?,'direct','done')", (str(ep_dir), db.now()))
        pid = db.ex("INSERT INTO plans(episode_id,number,narration,frame_text,status) VALUES(?,1,'نریشن','صحنه','done')", (eid,))
        r = client.put(f"/api/plans/{pid}", json={"frame_text": "صحنه جدید", "regenerate": True})
        self.assertEqual(r.status_code, 200, r.text)
        jobs = db.q("SELECT priority FROM jobs j JOIN images i ON i.id=j.image_id WHERE i.plan_id=?", (pid,))
        self.assertTrue(len(jobs) >= 1)
        self.assertTrue(all(j["priority"] == 10 for j in jobs))


if __name__ == "__main__":
    unittest.main()
