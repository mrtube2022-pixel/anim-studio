import asyncio
import io
import json
import struct
import tempfile
import unittest
import wave
import xml.etree.ElementTree as ET
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

from fastapi.testclient import TestClient
from PIL import Image

from backend import app as app_mod
from backend import config, db, imaging, skill_loader
from backend.pipeline import decoupage, premiere, storage, video_gen
from backend.pipeline.queue import QueueRunner
from backend.providers import account_pool as pool
from backend.providers.web_provider import WebProvider, _ProjectMentionFallback


def _png_bytes(w: int = 160, h: int = 160, color=(40, 120, 180)) -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", (w, h), color).save(buf, "PNG")
    return buf.getvalue()


def _wav_bytes(duration_sec: float = 12.0, sample_rate: int = 8000) -> bytes:
    nframes = int(duration_sec * sample_rate)
    buf = io.BytesIO()
    with wave.open(buf, "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sample_rate)
        wf.writeframes(b"\x00\x00" * nframes)
    return buf.getvalue()


class NewStudioFeaturesTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self._root = Path(self._tmp.name)
        self._orig_db_path = db.DB_PATH
        self._orig_refs_dir = skill_loader.REFS_DIR
        self._orig_cfg_refs = config.REFS_DIR
        self._orig_profiles_dir = config.PROFILES_DIR
        self._orig_app_profiles = app_mod.PROFILES_DIR
        self._orig_mcp_dir = app_mod.mcp_server.MCP_MEMORY_DIR
        if db._conn is not None:
            db._conn.close()
            db._conn = None
        db.DB_PATH = self._root / "test_features.db"
        mcp_dir = self._root / "mcp_memory"
        mcp_dir.mkdir(parents=True, exist_ok=True)
        app_mod.mcp_server.MCP_MEMORY_DIR = mcp_dir
        refs_dir = self._root / "refs"
        refs_dir.mkdir(parents=True, exist_ok=True)
        skill_loader.REFS_DIR = refs_dir
        config.REFS_DIR = refs_dir
        profs = self._root / "profiles"
        profs.mkdir(parents=True, exist_ok=True)
        config.PROFILES_DIR = profs
        app_mod.PROFILES_DIR = profs
        db.conn()
        out_dir = str(self._root / "output")
        db.set_settings({"output_dir": out_dir})
        db.ex("UPDATE projects SET output_dir=? WHERE id=1", (out_dir,))

    def tearDown(self):
        if db._conn is not None:
            db._conn.close()
            db._conn = None
        db.DB_PATH = self._orig_db_path
        skill_loader.REFS_DIR = self._orig_refs_dir
        config.REFS_DIR = self._orig_cfg_refs
        config.PROFILES_DIR = self._orig_profiles_dir
        app_mod.PROFILES_DIR = self._orig_app_profiles
        app_mod.mcp_server.MCP_MEMORY_DIR = self._orig_mcp_dir
        self._tmp.cleanup()

    def test_unlimited_auto_concurrency_starvation_cross_provider_and_chrome_badge(self):
        client = TestClient(app_mod.app)
        db.set_settings({"provider": "web", "parallel_workers": 0, "auto_switch_account": True})

        # Add 7 logged-in web accounts + 2 unlogged web accounts
        for i in range(7):
            db.ex(
                "INSERT INTO accounts(kind,name,email,enabled,status,logged_in,source) VALUES('web',?,?,1,'ok',1,'chrome')",
                (f"Web{i+1}", f"web{i+1}@gmail.com"),
            )
        for i in range(2):
            db.ex(
                "INSERT INTO accounts(kind,name,email,enabled,status,logged_in) VALUES('web',?,?,1,'ok',0)",
                (f"Unlogged{i+1}", f"u{i+1}@gmail.com"),
            )

        qr = QueueRunner()
        # Unlimited auto mode: scales to all 7 logged-in accounts (not capped at 4, excludes 2 unlogged)
        self.assertEqual(qr.desired_workers(), 7)

        # Explicit high parallel_workers accepted without cap of 4
        r_set = client.put("/api/settings", json={"parallel_workers": 10})
        self.assertEqual(r_set.status_code, 200, r_set.text)
        self.assertEqual(r_set.json()["parallel_workers"], 10)
        self.assertEqual(qr.desired_workers(), 10)

        # Multi-project queue starvation fix: 40 queued jobs in Project 1 (account busy) must NOT starve Project 2 at #41
        db.set_settings({"provider": "api", "parallel_workers": 0})
        a1 = db.ex("INSERT INTO accounts(kind,name,api_key,enabled,status) VALUES('api','A1','sk-1',1,'ok')")
        a2 = db.ex("INSERT INTO accounts(kind,name,api_key,enabled,status) VALUES('api','A2','sk-2',1,'ok')")
        p2 = client.post("/api/projects", json={"name": "Project Two", "allowed_accounts": [a2]}).json()
        db.ex("UPDATE projects SET allowed_accounts=? WHERE id=1", (json.dumps([a1]),))

        e1 = db.ex("INSERT INTO episodes(project_id,name,created_at,mode,status) VALUES(1,'E1',?,'direct','running')", (db.now(),))
        pl1 = db.ex("INSERT INTO plans(episode_id,number,frame_text) VALUES(?,1,'f1')", (e1,))
        for idx in range(1, 41):
            im = db.ex("INSERT INTO images(plan_id,idx,status) VALUES(?,?,'pending')", (pl1, idx))
            db.ex("INSERT INTO jobs(image_id,state,created_at) VALUES(?,'queued',?)", (im, db.now()))

        e2 = db.ex("INSERT INTO episodes(project_id,name,created_at,mode,status) VALUES(?,'E2',?,'direct','running')", (p2["id"], db.now()))
        pl2 = db.ex("INSERT INTO plans(episode_id,number,frame_text) VALUES(?,1,'f2')", (e2,))
        im2 = db.ex("INSERT INTO images(plan_id,idx,status) VALUES(?,1,'pending')", (pl2,))
        j2 = db.ex("INSERT INTO jobs(image_id,state,created_at) VALUES(?,'queued',?)", (im2, db.now()))

        qr._busy.add(a1)  # Project 1's only account is busy
        claimed = qr._claim(idx=1)
        self.assertIsNotNone(claimed)
        self.assertEqual(claimed["id"], j2)
        self.assertEqual(claimed["project_id"], p2["id"])

        # Chrome badge detection (explicit source='chrome' AND email fallback matching Chrome profiles)
        db.ex("INSERT INTO accounts(kind,name,email,enabled,status,logged_in,source) VALUES('web','Legacy','chrome.user@gmail.com',1,'ok',1,'')")
        fake_chrome = [{"dir": "Profile 1", "name": "Chrome User", "email": "chrome.user@gmail.com"}]
        with patch("backend.providers.web_provider.list_chrome_profiles", return_value=fake_chrome):
            accts_resp = client.get("/api/accounts").json()["accounts"]
        by_name = {a["name"]: a for a in accts_resp}
        self.assertTrue(by_name["Web1"]["from_chrome"])
        self.assertTrue(by_name["Legacy"]["from_chrome"])
        self.assertFalse(by_name["Unlogged1"]["from_chrome"])

        # Cross-provider test_all tests enabled accounts across ALL kinds when kind is omitted
        db.ex("INSERT INTO accounts(kind,name,api_key,enabled,status) VALUES('gemini','GemTest','AIzaFake123',1,'ok')")
        tested_kinds: set[str] = set()

        async def _fake_test(a, s):
            tested_kinds.add(a["kind"])
            return {"id": a["id"], "name": a["name"], "ok": True, "message": "ok"}

        with patch("backend.app._test_one_account", side_effect=_fake_test):
            r_all = client.post("/api/accounts/test_all")
            self.assertEqual(r_all.status_code, 200, r_all.text)
            self.assertEqual(tested_kinds, {"web", "api", "gemini"})

    def test_dedicated_video_accounts_isolated_from_image_pool(self):
        client = TestClient(app_mod.app)
        db.set_settings({"provider": "web", "parallel_workers": 0})
        before_pool = pool.list_accounts()

        r_create = client.post("/api/video_accounts", json={"name": "Flow Pro", "email": "flow@gmail.com", "site_id": "flow"})
        self.assertEqual(r_create.status_code, 200, r_create.text)
        va = r_create.json()
        self.assertEqual(va["name"], "Flow Pro")
        self.assertTrue(Path(va["profile_dir"]).is_dir())

        # Completely isolated from ChatGPT image worker pool
        self.assertEqual(len(pool.list_accounts()), len(before_pool))

        # Activate & manual login launches Chrome on dedicated port >= 9750
        r_act = client.post(f"/api/video_accounts/{va['id']}/activate")
        self.assertEqual(r_act.status_code, 200)
        self.assertEqual(r_act.json()["active_id"], va["id"])

        with patch("backend.providers.web_provider._cdp_alive", new=AsyncMock(return_value=False)), \
             patch("backend.providers.web_provider.ensure_browser_running", new=AsyncMock(return_value=9751)) as mock_ensure:
            r_login = client.post(f"/api/video_accounts/{va['id']}/login", json={"site_id": "seedance"})
            self.assertEqual(r_login.status_code, 200, r_login.text)
            body = r_login.json()
            self.assertEqual(body["profile_name"], "Flow Pro")
            self.assertEqual(body["url"], "https://dreamina.capcut.com/")
            called_acct = mock_ensure.call_args.args[0]
            self.assertGreaterEqual(called_acct["cdp_port"], 9750)

        # Delete clears active_id cleanly
        r_del = client.delete(f"/api/video_accounts/{va['id']}")
        self.assertEqual(r_del.status_code, 200)
        self.assertIsNone(client.get("/api/video_accounts").json()["active_id"])

    def test_chatgpt_project_ref_naming_hash_reuse_and_fallback(self):
        client = TestClient(app_mod.app)
        p = client.post("/api/projects", json={"name": "تاریخ مستطاب"}).json()
        pid = p["id"]
        self.assertTrue(p["english_slug"].isascii())
        self.assertTrue(len(p["english_slug"]) > 0)

        # Edit English slug explicitly
        p2 = client.put(f"/api/projects/{pid}", json={"english_slug": "History Show"}).json()
        self.assertEqual(p2["english_slug"], "history_show")

        # Upload 1 ref -> single file named `history_show_<hash>.png`
        r1 = client.post(f"/api/assets/ref/1?project_id={pid}", files={"file": ("char1.png", _png_bytes(64, 64, (10, 20, 30)), "image/png")})
        self.assertEqual(r1.status_code, 200)
        staged1, names1, hash1 = skill_loader.prepare_named_refs(pid)
        self.assertEqual(len(names1), 1)
        self.assertRegex(names1[0], r"^history_show_[0-9a-f]{6}\.png$")
        self.assertTrue(staged1[0].is_file())

        # Upload 2nd ref -> numbered `history_show_1_<hash>.png`, `history_show_2_<hash>.jpg` and hash changes
        r2 = client.post(f"/api/assets/ref/2?project_id={pid}", files={"file": ("char2.jpg", _png_bytes(64, 64, (90, 80, 70)), "image/jpeg")})
        self.assertEqual(r2.status_code, 200)
        staged2, names2, hash2 = skill_loader.prepare_named_refs(pid)
        self.assertEqual(len(names2), 2)
        self.assertRegex(names2[0], r"^history_show_1_[0-9a-f]{6}\.png$")
        self.assertRegex(names2[1], r"^history_show_2_[0-9a-f]{6}\.jpg$")
        self.assertNotEqual(hash1, hash2)
        # Re-running without changes yields identical hash and filenames
        _, names2_again, hash2_again = skill_loader.prepare_named_refs(pid)
        self.assertEqual(hash2, hash2_again)
        self.assertEqual(names2, names2_again)

        # Test WebProvider Fresh Chat + Live @ Probing & Selective Upload
        aid = db.ex("INSERT INTO accounts(kind,name,enabled,status,logged_in) VALUES('web','ProjAcct',1,'ok',1)")
        acct = db.one("SELECT * FROM accounts WHERE id=?", (aid,))
        logs: list[str] = []
        prov = WebProvider(acct, {
            "web_reuse_refs_in_chat": True,
            "project_id": pid,
            "project_name": "تاریخ مستطاب",
            "english_slug": "history_show",
            "crop_16_9": True,
            "_log_fn": logs.append,
        })

        fake_page = MagicMock()
        fake_page.url = "https://chatgpt.com/"
        fake_page.locator.return_value.count = AsyncMock(return_value=0)
        fake_page.locator.return_value.first.click = AsyncMock()
        fake_page.keyboard.press = AsyncMock()
        fake_page.keyboard.type = AsyncMock()
        fake_page.wait_for_timeout = AsyncMock()
        out1 = self._root / "out1.png"
        out2 = self._root / "out2.png"
        out3 = self._root / "out3.png"
        valid_png = _png_bytes(160, 90)

        import itertools
        fake_clock = itertools.count(100, 5)

        with patch.object(prov, "_new_chat", new=AsyncMock(return_value=fake_page)) as mock_new_chat, \
             patch.object(prov, "_safe_close_page", new=AsyncMock()), \
             patch.object(prov, "_check_blockers", new=AsyncMock()), \
             patch.object(prov, "_try_mention_file", new=AsyncMock(return_value=False)) as mock_probe, \
             patch.object(prov, "_send_after_mentions", new=AsyncMock()) as mock_send_after, \
             patch.object(prov, "_send", new=AsyncMock()) as mock_send, \
             patch.object(prov, "_find_generated_image", new=AsyncMock(return_value={"src": "blob:img1", "width": 160, "height": 90})), \
             patch.object(prov, "_fetch", new=AsyncMock(return_value=valid_png)), \
             patch("backend.providers.web_provider.time.time", side_effect=lambda: next(fake_clock)):
            # Call 1: account never uploaded base refs yet -> skips wasteful @ probe and uploads directly once!
            asyncio.run(prov.generate_image("draw hero", skill_loader.get_refs(pid), out1))
            self.assertEqual(mock_new_chat.await_count, 1)
            self.assertEqual(mock_probe.await_count, 0)
            self.assertEqual(mock_send.await_count, 1)
            self.assertEqual(mock_send_after.await_count, 0)
            self.assertEqual(len(mock_send.call_args.args[2]), 2)
            row1 = db.one("SELECT * FROM chatgpt_project_sync WHERE account_id=? AND project_id=?", (aid, pid))
            self.assertEqual(row1["supported"], 1)
            self.assertEqual(json.loads(row1["ref_filenames"]), sorted(names2))

            # Call 2: next fresh chat, both base refs are known -> @ probe returns True -> ZERO uploads!
            mock_probe.return_value = True
            asyncio.run(prov.generate_image("draw hero 2", skill_loader.get_refs(pid), out2))
            self.assertEqual(mock_new_chat.await_count, 2)
            self.assertEqual(mock_probe.await_count, 2)
            self.assertEqual(mock_send.await_count, 1)  # no full upload!
            self.assertEqual(mock_send_after.await_count, 1)
            self.assertIsNone(mock_send_after.call_args.kwargs.get("extra_files"))
            self.assertTrue(any("۰ آپلود" in m for m in logs))

            # Call 3: modify ref 1 -> new content hash filename skips @ probe for ref 1,
            # while unchanged ref 2 still reuses @ -> uploads ONLY the 1 modified ref!
            client.post(f"/api/assets/ref/1?project_id={pid}", files={"file": ("char1_new.png", _png_bytes(64, 64, (200, 10, 10)), "image/png")})
            mock_probe.reset_mock()
            mock_probe.return_value = True
            asyncio.run(prov.generate_image("draw hero 3", skill_loader.get_refs(pid), out3))
            self.assertEqual(mock_new_chat.await_count, 3)
            self.assertEqual(mock_probe.await_count, 1)  # probed ONLY unchanged ref 2, skipped new ref 1!
            self.assertEqual(mock_probe.call_args.args[2], names2[1])
            uploaded_3 = mock_send_after.call_args.kwargs.get("extra_files")
            self.assertIsNotNone(uploaded_3)
            self.assertEqual(len(uploaded_3), 1)
            self.assertNotEqual(Path(uploaded_3[0]).name, names2[0])

        # Direct unit check: _try_mention_file uses _move_caret_to_end (not box.click)
        mock_box = MagicMock()
        mock_box.click = AsyncMock()
        mock_items = MagicMock()
        mock_items.count = AsyncMock(return_value=0)
        fake_page.locator.return_value = mock_items
        with patch.object(prov, "_move_caret_to_end", new=AsyncMock()) as mock_caret:
            found_none = asyncio.run(prov._try_mention_file(fake_page, mock_box, "history_show.png", timeout_sec=0.05))
            self.assertFalse(found_none)
            self.assertEqual(mock_caret.await_count, 2)  # once before @, once before Backspace erase
            self.assertEqual(mock_box.click.await_count, 0)

    def test_regular_chat_ref_upload_once_and_at_mention_reuse(self):
        client = TestClient(app_mod.app)
        p = client.post("/api/projects", json={"name": "داستان شب"}).json()
        pid = p["id"]
        client.put(f"/api/projects/{pid}", json={"english_slug": "night_story"})
        r1 = client.post(
            f"/api/assets/ref/1?project_id={pid}",
            files={"file": ("hero.png", _png_bytes(64, 64, (15, 30, 45)), "image/png")},
        )
        self.assertEqual(r1.status_code, 200)
        extra_char = self._root / "extra_char.png"
        extra_char.write_bytes(_png_bytes(64, 64, (90, 10, 90)))

        aid = db.ex("INSERT INTO accounts(kind,name,enabled,status,logged_in) VALUES('web','ChatAcct',1,'ok',1)")
        acct = db.one("SELECT * FROM accounts WHERE id=?", (aid,))
        logs: list[str] = []
        base_refs = skill_loader.get_refs(pid)
        prov = WebProvider(acct, {
            "web_reuse_refs_in_chat": True,
            "project_id": pid,
            "project_name": "داستان شب",
            "english_slug": "night_story",
            "base_ref_paths": base_refs,
            "extra_ref_items": [],
            "crop_16_9": True,
            "_log_fn": logs.append,
        })

        fake_page = MagicMock()
        fake_page.url = "https://chatgpt.com/"
        fake_page.locator.return_value.count = AsyncMock(return_value=0)
        fake_page.locator.return_value.first.click = AsyncMock()
        fake_page.keyboard.press = AsyncMock()
        fake_page.keyboard.type = AsyncMock()
        fake_page.wait_for_timeout = AsyncMock()
        valid_png = _png_bytes(160, 90)
        import itertools
        fake_clock = itertools.count(100, 5)

        async def probe_selective(page, box, fname, timeout_sec=4.5):
            # Base ref exists in @; new character ref does not
            return fname.startswith("night_story_") and "_char_" not in fname

        with patch.object(prov, "_new_chat", new=AsyncMock(return_value=fake_page)) as mock_new_chat, \
             patch.object(prov, "_safe_close_page", new=AsyncMock()), \
             patch.object(prov, "_check_blockers", new=AsyncMock()), \
             patch.object(prov, "_try_mention_file", new=AsyncMock(side_effect=probe_selective)) as mock_probe, \
             patch.object(prov, "_send_after_mentions", new=AsyncMock()) as mock_send_after, \
             patch.object(prov, "_send", new=AsyncMock()) as mock_direct_send, \
             patch.object(prov, "_find_generated_image", new=AsyncMock(return_value={"src": "blob:img1", "width": 160, "height": 90})), \
             patch.object(prov, "_fetch", new=AsyncMock(return_value=valid_png)), \
             patch("backend.providers.web_provider.time.time", side_effect=lambda: next(fake_clock)):
            # 1) First chat for this account: skips wasteful @ probe and uploads base ref once directly
            asyncio.run(prov.generate_image("scene 1", base_refs, self._root / "rc1.png"))
            self.assertEqual(mock_new_chat.await_count, 1)
            self.assertEqual(mock_probe.await_count, 0)
            self.assertEqual(mock_direct_send.await_count, 1)
            self.assertEqual(mock_send_after.await_count, 0)

            # 2) Next fresh chat with known base ref + NEW character ref -> probes ONLY base ref via @,
            # skips probing new character ref, uploads ONLY the 1 extra character, and records it in uploaded_extra_refs!
            prov.settings["extra_ref_items"] = [{"path": str(extra_char), "tag": "hero_boy"}]
            asyncio.run(prov.generate_image("scene 2", base_refs + [str(extra_char)], self._root / "rc2.png"))
            self.assertEqual(mock_new_chat.await_count, 2)
            self.assertEqual(mock_probe.await_count, 1)
            extra_files = mock_send_after.call_args.kwargs.get("extra_files")
            self.assertIsNotNone(extra_files)
            self.assertEqual(len(extra_files), 1)
            self.assertIn("night_story_char_hero_boy_", extra_files[0])
            self.assertIn("extras", extra_files[0])
            sync_after_2 = db.one(
                "SELECT uploaded_extra_refs FROM chatgpt_project_sync WHERE account_id=? AND project_id=?",
                (aid, pid),
            )
            uploaded_map = json.loads(sync_after_2["uploaded_extra_refs"])
            self.assertTrue(any(k.startswith("night_story_char_hero_boy_") for k in uploaded_map))

            # 3) Next fresh chat when ALL refs (base + recorded character) exist in @ -> ZERO uploads!
            mock_probe.reset_mock()
            mock_probe.side_effect = None
            mock_probe.return_value = True
            asyncio.run(prov.generate_image("scene 3", base_refs + [str(extra_char)], self._root / "rc3.png"))
            self.assertEqual(mock_new_chat.await_count, 3)
            self.assertEqual(mock_probe.await_count, 2)
            self.assertIsNone(mock_send_after.call_args.kwargs.get("extra_files"))

            # 4) File upload limit marker triggers RateLimitError
            self.assertIsNotNone(prov._match_rate_limit("You've reached your file upload limit. Try again later."))
            self.assertIsNotNone(prov._match_rate_limit("محدودیت آپلود فایل فعال شده است"))

    def test_mention_menu_item_selection(self):
        from backend.providers.web_provider import pick_mention_index as pick

        # exact filename wins even if an earlier item shares the stem prefix
        self.assertEqual(pick(["history_10.png", "history_1.png"], "history_1.png"), 1)
        # hidden items are skipped
        self.assertEqual(pick([None, "history.png"], "history.png"), 1)
        # exact stem token beats unrelated items
        self.assertEqual(pick(["my_history_x", "history file"], "history.png"), 1)
        # raw substrings & unrelated GPTs/files are strictly rejected (no false positives)
        self.assertEqual(pick(["xhistoryx"], "history.png"), -1)
        self.assertEqual(pick(["superhistory_gpt", "history.txt"], "history.png"), -1)
        self.assertEqual(pick(["other.png", None], "history.png"), -1)

    def test_project_dimensions_mid_project_change_and_premiere_resolution(self):
        client = TestClient(app_mod.app)
        p = client.post("/api/projects", json={"name": "Reels Project", "aspect_ratio": "9:16"}).json()
        self.assertEqual(p["aspect_ratio"], "9:16")
        self.assertEqual(p["width"], 1080)
        self.assertEqual(p["height"], 1920)

        # Custom dimensions
        p_cust = client.put(f"/api/projects/{p['id']}", json={"aspect_ratio": "custom", "width": 1200, "height": 900}).json()
        self.assertEqual(p_cust["aspect_ratio"], "custom")
        self.assertEqual(p_cust["width"], 1200)
        self.assertEqual(p_cust["height"], 900)

        # finalize_image crops to target portrait ratio 9:16
        out_portrait = self._root / "portrait.png"
        imaging.finalize_image(_png_bytes(1000, 1000), out_portrait, crop_16_9=True, target_width=1080, target_height=1920)
        with Image.open(out_portrait) as im:
            self.assertAlmostEqual(im.width / im.height, 9 / 16, delta=0.02)

        # Provider size/ratio mapping
        self.assertEqual(imaging.openai_image_size_for(1080, 1920), "1024x1536")
        self.assertEqual(imaging.openai_image_size_for(1080, 1080), "1024x1024")
        self.assertEqual(imaging.gemini_aspect_ratio_for("9:16", 1080, 1920), "9:16")

        # Existing image NOT re-cropped when project switches mid-project, while Premiere XML uses new sequence resolution
        client.put(f"/api/projects/{p['id']}", json={"aspect_ratio": "16:9"})
        ep_dir = self._root / "output" / "dim_ep"
        old_img = ep_dir / "Plan_01" / "1.png"
        old_img.parent.mkdir(parents=True, exist_ok=True)
        old_img.write_bytes(_png_bytes(320, 180))
        eid = db.ex("INSERT INTO episodes(project_id,name,created_at,folder,mode,status) VALUES(?,'DimEp',?,?,'direct','done')", (p["id"], db.now(), str(ep_dir)))
        pl = db.ex("INSERT INTO plans(episode_id,number,frame_text,status) VALUES(?,1,'scene','done')", (eid,))
        db.ex("INSERT INTO images(plan_id,idx,path,status,review,version) VALUES(?,1,?,'done','approved',1)", (pl, str(old_img)))

        # Switch project mid-project to 9:16
        client.put(f"/api/projects/{p['id']}", json={"aspect_ratio": "9:16"})
        with Image.open(old_img) as im:
            self.assertEqual((im.width, im.height), (320, 180))  # untouched!

        xml_resp = client.get(f"/api/episodes/{eid}/premiere/xml")
        self.assertEqual(xml_resp.status_code, 200, xml_resp.text)
        root = ET.fromstring(xml_resp.text)
        sc = root.find(".//sequence/media/video/format/samplecharacteristics")
        self.assertEqual(sc.findtext("width"), "1080")
        self.assertEqual(sc.findtext("height"), "1920")

    def test_decoupage_audio_upload_auto_duration_retime_stream_and_premiere(self):
        client = TestClient(app_mod.app)
        ep = client.post("/api/episodes", json={
            "name": "AudioEp",
            "mode": "direct",
            "text": "پلان ۱: سلام دنیا این جمله اول است.\nپلان ۲: این هم جمله دوم برای تست زمان‌بندی است.",
            "project_id": 1,
        }).json()
        eid = ep["id"]

        # Upload a 12-second WAV file
        wav_data = _wav_bytes(duration_sec=12.0)
        r_up = client.post(
            f"/api/episodes/{eid}/audio",
            files={"file": ("voice.wav", wav_data, "audio/wav")},
        )
        self.assertEqual(r_up.status_code, 200, r_up.text)
        updated = r_up.json()
        self.assertAlmostEqual(updated["audio_sec"], 12.0, delta=0.1)
        self.assertTrue(updated["audio_url"].startswith(f"/api/episodes/{eid}/audio"))
        self.assertEqual(updated["plans"][0]["start_sec"], 0.0)
        self.assertAlmostEqual(updated["plans"][-1]["end_sec"], 12.0, delta=0.1)

        # Stream audio file back
        r_stream = client.get(f"/api/episodes/{eid}/audio")
        self.assertEqual(r_stream.status_code, 200)
        self.assertEqual(r_stream.headers["content-type"], "audio/wav")

        # Put a still image so Premiere XML can be generated and confirm Track A1 carries audio automatically
        p1_id = updated["plans"][0]["id"]
        img_p = Path(updated["folder"]) / "Plan_01" / "1.png"
        img_p.parent.mkdir(parents=True, exist_ok=True)
        img_p.write_bytes(_png_bytes(160, 90))
        db.ex("INSERT INTO images(plan_id,idx,path,status,review,version) VALUES(?,1,?,'done','approved',1)", (p1_id, str(img_p)))
        r_xml = client.get(f"/api/episodes/{eid}/premiere/xml")
        self.assertEqual(r_xml.status_code, 200, r_xml.text)
        self.assertIn("narration.wav", r_xml.text)

    def test_smart_directing_history_analysis_and_auto_grow_toggle(self):
        client = TestClient(app_mod.app)
        db.set_settings({"provider": "mock"})

        # Create previous episode + image review feedback in project 1
        prev_ep = client.post("/api/episodes", json={
            "name": "PrevEp",
            "mode": "direct",
            "text": "پلان ۱: صحنه قبلی با شوخی چای داغ",
            "project_id": 1,
        }).json()
        prev_plan_id = prev_ep["plans"][0]["id"]
        prev_img = db.ex("INSERT INTO images(plan_id,idx,status,review,comment) VALUES(?,1,'done','rejected','کاراکتر خیلی کوچک بود')", (prev_plan_id,))
        self.assertGreater(prev_img, 0)

        # Verify smart prompt injects past episode decoupage & review feedback
        sys_p, _ = decoupage.build_auto_prompt("متن جدید برای تست", 10, project_id=1, directing_style="smart")
        self.assertIn("PrevEp", sys_p)
        self.assertIn("کاراکتر خیلی کوچک بود", sys_p)

        # Smart auto-decoupage with style_auto_grow=True updates style_playbook and stores smart_analysis
        client.put("/api/projects/1/style", json={"style_playbook": "", "style_auto_grow": True})
        ep_smart = client.post("/api/episodes", json={
            "name": "SmartEp1",
            "mode": "narration",
            "text": "این یک متن جذاب است. مخاطب باید غافلگیر شود.",
            "project_id": 1,
            "directing_style": "smart",
        }).json()
        self.assertEqual(ep_smart["directing_style"], "smart")
        an = json.loads(ep_smart["smart_analysis"])
        self.assertIn("author_goal", an)
        self.assertIn("audience_impact", an)
        pb_after = client.get("/api/projects/1/style").json()["style_playbook"]
        self.assertTrue(len(pb_after) > 20)

        # Turn OFF style_auto_grow -> playbook must NOT be overwritten on next smart decoupage
        client.put("/api/projects/1/style", json={"style_playbook": "FIXED_PLAYBOOK", "style_auto_grow": False})
        client.post("/api/episodes", json={
            "name": "SmartEp2",
            "mode": "narration",
            "text": "جمله اول تست. جمله دوم تست.",
            "project_id": 1,
            "directing_style": "smart",
        })
        self.assertEqual(client.get("/api/projects/1/style").json()["style_playbook"], "FIXED_PLAYBOOK")

    def test_free_stage_testing_mode_off_by_default_and_end_to_end_when_enabled(self):
        client = TestClient(app_mod.app)
        # OFF by default
        s0 = client.get("/api/settings").json()
        self.assertFalse(s0["free_stage_testing"])
        r_blocked = client.post("/api/episodes/quick_test", json={"project_id": 1, "target_stage": 3})
        self.assertEqual(r_blocked.status_code, 400)

        # Enable free_stage_testing
        client.put("/api/settings", json={"free_stage_testing": True, "provider": "mock", "video_api_provider": "mock"})

        # Quick-test episode creation without narration text
        r_qt = client.post("/api/episodes/quick_test", json={"project_id": 1, "target_stage": 3})
        self.assertEqual(r_qt.status_code, 200, r_qt.text)
        ep = r_qt.json()
        eid = ep["id"]
        pid = ep["plans"][0]["id"]

        # Remove fixed prompt for project 1 -> Stage 3 start still succeeds in free_stage_testing mode!
        db.ex("UPDATE assets SET active=0 WHERE kind='prompt' AND project_id=1")
        r_start = client.post(f"/api/episodes/{eid}/start", json={"images_per_plan": 1})
        self.assertEqual(r_start.status_code, 200, r_start.text)

        # Stage 5 prompt-only video test (no ref image) works cleanly
        db.ex("DELETE FROM images WHERE plan_id=?", (pid,))
        r_vid = client.post(f"/api/plans/{pid}/videos/generate", json={"prompt": "Prompt only test video"})
        self.assertEqual(r_vid.status_code, 200, r_vid.text)
        self.assertEqual(r_vid.json()["video"]["status"], "done")

        # Direct test image upload for Stage 4/5 testing
        r_img = client.post(f"/api/plans/{pid}/images/upload", files={"file": ("direct.png", _png_bytes(160, 90), "image/png")})
        self.assertEqual(r_img.status_code, 200, r_img.text)
        self.assertEqual(len(r_img.json()["episode"]["plans"][0]["images"]), 1)

        # Stage 4 Premiere XML succeeds immediately using the directly uploaded test image
        r_xml = client.get(f"/api/episodes/{eid}/premiere/xml")
        self.assertEqual(r_xml.status_code, 200, r_xml.text)

        # Free-stage testing allows Stage 1/2 actions on a 'done' episode WITHOUT resetting status
        db.ex("UPDATE episodes SET status='done' WHERE id=?", (eid,))
        r_st = client.post(f"/api/episodes/{eid}/stage", json={"stage": "decoupage"})
        self.assertEqual(r_st.status_code, 200, r_st.text)
        self.assertEqual(r_st.json()["status"], "done")

        r_gp = client.post(f"/api/episodes/{eid}/generate_prompts", json={"directing_style": "smart"})
        self.assertEqual(r_gp.status_code, 200, r_gp.text)
        self.assertEqual(r_gp.json()["status"], "done")

        r_rd = client.post(f"/api/episodes/{eid}/redecoupage", json={"directing_style": "balanced"})
        self.assertEqual(r_rd.status_code, 200, r_rd.text)
        self.assertEqual(r_rd.json()["status"], "done")

        # Turn free_stage_testing back OFF -> Stage 1/2 mutations on 'done' episode are blocked again
        client.put("/api/settings", json={"free_stage_testing": False})
        self.assertEqual(client.post(f"/api/episodes/{eid}/stage", json={"stage": "decoupage"}).status_code, 400)
        self.assertEqual(client.post(f"/api/episodes/{eid}/generate_prompts", json={}).status_code, 400)
        self.assertEqual(client.post(f"/api/episodes/{eid}/redecoupage", json={}).status_code, 400)

    def test_dimension_consistency_chatgpt_recreate_audio_parsers_and_chrome_matching(self):
        client = TestClient(app_mod.app)

        # 1. Dimension resolution & partial update consistency
        self.assertEqual(imaging.resolve_dimensions("9:16", 1920, 1080), ("9:16", 1080, 1920))
        self.assertEqual(imaging.resolve_dimensions("16:9", 1280, 720), ("16:9", 1280, 720))
        p = client.post("/api/projects", json={"name": "DimCheck", "aspect_ratio": "16:9"}).json()
        p_upd = client.put(f"/api/projects/{p['id']}", json={"width": 1200, "height": 900}).json()
        self.assertEqual(p_upd["aspect_ratio"], "custom")
        self.assertEqual((p_upd["width"], p_upd["height"]), (1200, 900))

        # Portrait project auto-selects 9:16 aspect ratio in Stage 5 video generation
        client.put(f"/api/projects/{p['id']}", json={"aspect_ratio": "9:16"})
        client.put("/api/settings", json={"video_api_provider": "gemini", "video_aspect_ratio": "16:9"})
        ep_dir = self._root / "output" / "portrait_vid_ep"
        ep_dir.mkdir(parents=True, exist_ok=True)
        eid = db.ex("INSERT INTO episodes(project_id,name,created_at,folder,mode,status) VALUES(?,'PortVid',?,?,'direct','done')", (p["id"], db.now(), str(ep_dir)))
        pl_id = db.ex("INSERT INTO plans(episode_id,number,frame_text,prompt_en,status) VALUES(?,1,'صحنه','Vertical hero shot','done')", (eid,))
        with patch("backend.pipeline.video_gen._resolve_gemini_video_key", return_value="AIzaTestKey1234567890123456"), \
             patch("backend.pipeline.video_gen._generate_via_gemini", new=AsyncMock(return_value=video_gen.MOCK_MP4_BYTES)) as mock_gem_vid:
            rv = client.post(f"/api/plans/{pl_id}/videos/generate", json={})
            self.assertEqual(rv.status_code, 200, rv.text)
            self.assertEqual(mock_gem_vid.call_args.kwargs["aspect_ratio"], "9:16")

        # 2. Fresh Chat custom aspect ratio hint
        client.post(f"/api/assets/ref/1?project_id={p['id']}", files={"file": ("r1.png", _png_bytes(64, 64, (5, 5, 5)), "image/png")})
        aid = db.ex("INSERT INTO accounts(kind,name,enabled,status,logged_in) VALUES('web','RecreateAcct',1,'ok',1)")
        acct = db.one("SELECT * FROM accounts WHERE id=?", (aid,))
        prov = WebProvider(acct, {
            "web_reuse_refs_in_chat": True,
            "project_id": p["id"],
            "project_name": "DimCheck",
            "english_slug": p["english_slug"],
            "aspect_ratio": "custom",
            "target_width": 1200,
            "target_height": 900,
        })
        fake_page = MagicMock()
        fake_page.url = "https://chatgpt.com/"
        fake_page.locator.return_value.count = AsyncMock(return_value=0)
        fake_page.locator.return_value.first.click = AsyncMock()
        fake_page.keyboard.press = AsyncMock()
        fake_page.keyboard.type = AsyncMock()
        fake_page.wait_for_timeout = AsyncMock()
        import itertools
        fake_clock = itertools.count(500, 5)
        with patch.object(prov, "_new_chat", new=AsyncMock(return_value=fake_page)), \
             patch.object(prov, "_safe_close_page", new=AsyncMock()), \
             patch.object(prov, "_check_blockers", new=AsyncMock()), \
             patch.object(prov, "_try_mention_file", new=AsyncMock(return_value=False)), \
             patch.object(prov, "_send", new=AsyncMock()) as mock_reup_send, \
             patch.object(prov, "_find_generated_image", new=AsyncMock(return_value={"src": "blob:x", "width": 160, "height": 120})), \
             patch.object(prov, "_fetch", new=AsyncMock(return_value=_png_bytes(160, 120))), \
             patch("backend.providers.web_provider.time.time", side_effect=lambda: next(fake_clock)):
            asyncio.run(prov.generate_image("hero", skill_loader.get_refs(p["id"]), self._root / "recreated.png"))
            self.assertEqual(mock_reup_send.await_count, 1)
            sent_prompt = mock_reup_send.call_args.args[1]
            self.assertIn("[Image Aspect Ratio: 1200x900]", sent_prompt)
            self.assertNotIn("custom", sent_prompt)
        sync_row = db.one("SELECT supported FROM chatgpt_project_sync WHERE account_id=? AND project_id=?", (aid, p["id"]))
        self.assertEqual(sync_row["supported"], 1)

        # 3. Pure-Python audio duration parsers: MP3 (Xing + CBR/ID3v1), FLAC, M4A, OGG (with trailing -1 granule)
        # MP3 Xing VBR: MPEG1 Layer3 44100Hz stereo (side_info=32), 100 frames => 100*1152/44100 = 2.61s
        mp3_hdr = bytes([0xFF, 0xFB, 0x90, 0x00])  # MPEG1, Layer3, 128kbps, 44100Hz, stereo
        xing_frame = mp3_hdr + (b"\x00" * 32) + b"Xing" + struct.pack(">II", 0x01, 100) + (b"\x00" * 64)
        self.assertAlmostEqual(storage._mp3_duration_sec(xing_frame), 2.61, delta=0.05)

        # MP3 CBR 128kbps = 16000 bytes/sec => 80000 bytes = 5.0s (+ 128-byte ID3v1 tag stripped)
        cbr_bytes = mp3_hdr + (b"\x00" * (80000 - 4)) + b"TAG" + (b"\x00" * 125)
        self.assertAlmostEqual(storage._mp3_duration_sec(cbr_bytes), 5.0, delta=0.05)

        # FLAC: 44100Hz, 441000 samples => 10.0s
        packed_flac = (44100 << 44) | 441000
        flac_bytes = b"fLaC" + bytes([0x80, 0x00, 0x00, 0x22]) + (b"\x00" * 10) + struct.pack(">Q", packed_flac) + (b"\x00" * 16)
        self.assertAlmostEqual(storage._flac_duration_sec(flac_bytes), 10.0, delta=0.01)

        # M4A (MP4 mvhd v0): timescale=1000, duration=15500 => 15.5s
        mvhd_v0 = b"\x00\x00\x00\x20mvhd" + bytes([0, 0, 0, 0]) + struct.pack(">IIII", 0, 0, 1000, 15500) + (b"\x00" * 8)
        self.assertAlmostEqual(storage._mp4_duration_sec(mvhd_v0), 15.5, delta=0.01)

        # OGG Opus (48000Hz) with valid page at 240000 granule (5.0s) followed by a -1 granule page
        ogg_p1 = b"OggS" + bytes([0, 2]) + struct.pack("<q", 0) + (b"\x00" * 14) + b"OpusHead" + (b"\x00" * 20)
        ogg_p2 = b"OggS" + bytes([0, 0]) + struct.pack("<q", 240000) + (b"\x00" * 20)
        ogg_p3 = b"OggS" + bytes([0, 4]) + struct.pack("<q", -1) + (b"\x00" * 20)
        self.assertAlmostEqual(storage._ogg_duration_sec(ogg_p1 + ogg_p2 + ogg_p3), 5.0, delta=0.01)

        # 4. Chrome badge does NOT falsely tag unrelated manual account sharing a generic profile display name
        db.ex("INSERT INTO accounts(kind,name,email,enabled,status,logged_in,source) VALUES('web','Work','manual@other.com',1,'ok',1,'')")
        fake_chrome = [{"dir": "Profile 2", "name": "Work", "email": "chrome.work@gmail.com"}]
        with patch("backend.providers.web_provider.list_chrome_profiles", return_value=fake_chrome):
            accts = {a["email"]: a for a in client.get("/api/accounts").json()["accounts"] if a.get("email")}
        self.assertFalse(accts["manual@other.com"]["from_chrome"])

    def test_frontend_rtl_dimension_isolation_and_select_sizing(self):
        frontend_src = Path(__file__).resolve().parent.parent / "frontend" / "src"
        # Every TSX file rendering W×H dimensions must isolate them LTR (dir="ltr" + unicodeBidi or \u2066...\u2069)
        for tsx_path in sorted(frontend_src.rglob("*.tsx")):
            text = tsx_path.read_text(encoding="utf-8")
            lines = text.splitlines()
            for idx, line in enumerate(lines):
                if "×" not in line:
                    continue
                # Skip standalone multiplication separator between width/height numeric inputs
                if ">×<" in line:
                    continue
                if "title=" in line:
                    self.assertIn("\\u2066", line, f"Unisolated dimension tooltip in {tsx_path.name}:{idx+1}")
                    self.assertIn("\\u2069", line, f"Unclosed LRI isolate in {tsx_path.name}:{idx+1}")
                else:
                    ctx = "\n".join(lines[max(0, idx - 4) : idx + 2])
                    self.assertIn('dir=', ctx, f"Missing dir='ltr' near {tsx_path.name}:{idx+1}")
                    self.assertIn('"ltr"', ctx, f"Missing LTR direction near {tsx_path.name}:{idx+1}")
                    self.assertIn("unicodeBidi", ctx, f"Missing unicodeBidi isolate near {tsx_path.name}:{idx+1}")

        # Accounts concurrency dropdown must auto-size and use concise unlimited label
        settings_tsx = (frontend_src / "components" / "SettingsModal.tsx").read_text(encoding="utf-8")
        self.assertIn("هم‌زمانی: خودکار (نامحدود)", settings_tsx)
        self.assertNotIn("width: 255", settings_tsx)

        # Premiere controls bar inline selects must override global select { width: 100% }
        gallery_tsx = (frontend_src / "components" / "Gallery.tsx").read_text(encoding="utf-8")
        self.assertIn('value={resolvedPremSelectValue}', gallery_tsx)
        self.assertIn('value={premTimingMode}', gallery_tsx)
        prem_block = gallery_tsx.split("premiere-controls-bar", 1)[1].split("premFps", 1)[0]
        self.assertGreaterEqual(prem_block.count('width: "auto"'), 2)


    def test_episode_characters_crud_and_tag_prompt_injection(self):
        import base64

        client = TestClient(app_mod.app)
        ep = client.post(
            "/api/episodes",
            json={"name": "تست کاراکتر", "mode": "direct", "text": "پلان ۱: حضور @hero در اتاق", "project_id": 1},
        ).json()
        eid = ep["id"]

        png_bytes = base64.b64decode(
            "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg=="
        )
        r_up = client.post(
            f"/api/episodes/{eid}/characters",
            data={"name": "قهرمان اصلی", "tag": "@Hero", "description": "کت آبی دارد"},
            files={"file": ("hero.png", png_bytes, "image/png")},
        )
        self.assertEqual(r_up.status_code, 200, r_up.text)
        ep_after = r_up.json()
        self.assertEqual(len(ep_after.get("characters", [])), 1)
        ch = ep_after["characters"][0]
        self.assertEqual(ch["tag"], "Hero")
        self.assertEqual(ch["english_tag"], "hero")
        cid = ch["id"]

        # Verify file serving
        self.assertEqual(client.get(f"/api/episode_characters/{cid}/file").status_code, 200)

        # Verify tag update
        r_upd = client.put(f"/api/episode_characters/{cid}", json={"tag": "BlueHero", "description": "کت سرمه‌ای"})
        self.assertEqual(r_upd.status_code, 200)
        ch_upd = r_upd.json()["characters"][0]
        self.assertEqual(ch_upd["tag"], "BlueHero")
        self.assertEqual(ch_upd["english_tag"], "bluehero")

        # Verify prompt builder injects episode character tags
        sys_p, _ = decoupage.build_prompt_gen_prompt(ep_after["plans"], limit=10, project_id=1, characters=[ch_upd])
        self.assertIn("@BlueHero", sys_p)

        # Verify delete removes character cleanly
        r_del = client.delete(f"/api/episode_characters/{cid}")
        self.assertEqual(r_del.status_code, 200)
        self.assertEqual(len(r_del.json().get("characters", [])), 0)

    def test_single_plan_edit_on_completed_episode_preserves_images(self):
        client = TestClient(app_mod.app)
        ep = client.post(
            "/api/episodes",
            json={"name": "تست ویرایش تک پلان", "mode": "direct", "text": "پلان ۱: متن اولیه", "project_id": 1},
        ).json()
        eid = ep["id"]
        pid = ep["plans"][0]["id"]
        img_id = db.ex(
            "INSERT INTO images(plan_id,idx,status,review,version,updated_at) VALUES(?,1,'done','approved',1,?)",
            (pid, db.now()),
        )
        db.ex("UPDATE episodes SET status='done' WHERE id=?", (eid,))

        r = client.put(
            f"/api/plans/{pid}",
            json={"narration": "متن ویرایش‌شده", "frame_text": "صحنه جدید", "prompt_en": "new scene", "mood": "آرام"},
        )
        self.assertEqual(r.status_code, 200, r.text)
        updated = r.json()
        p0 = updated["plans"][0]
        self.assertEqual(p0["narration"], "متن ویرایش‌شده")
        self.assertEqual(p0["frame_text"], "صحنه جدید")
        self.assertEqual(p0["prompt_en"], "new scene")
        self.assertEqual(len(p0["images"]), 1)
        self.assertEqual(p0["images"][0]["id"], img_id)
        self.assertEqual(p0["images"][0]["review"], "approved")

    def test_image_approval_syncs_mcp_memory_and_history_context(self):
        from backend import mcp_server

        client = TestClient(app_mod.app)
        ep = client.post(
            "/api/episodes",
            json={"name": "تست یادگیری MCP", "mode": "direct", "text": "پلان ۱: یک کتابخانه قدیمی", "project_id": 1},
        ).json()
        pid = ep["plans"][0]["id"]
        client.put(f"/api/plans/{pid}", json={"frame_text": "کتابخانه پر از نور گرم", "prompt_en": "warm sunlit library"})
        iid = db.ex(
            "INSERT INTO images(plan_id,idx,status,review,version,updated_at) VALUES(?,1,'done','pending',1,?)",
            (pid, db.now()),
        )

        # Approve WITHOUT comment — should still feed both LLM history context and MCP memory
        r = client.post(f"/api/images/{iid}/review", json={"review": "approved", "comment": ""})
        self.assertEqual(r.status_code, 200, r.text)
        body = r.json()
        self.assertTrue(body.get("mcp_synced"))
        self.assertTrue(body.get("learned"))

        mem_res = client.get("/api/projects/1/agent_memory")
        self.assertEqual(mem_res.status_code, 200)
        mem = mem_res.json()
        self.assertTrue(any(ex.get("prompt_en") == "warm sunlit library" for ex in mem.get("approved_examples", [])))
        self.assertTrue(mcp_server.memory_file_path(1).is_file())

        hist = decoupage._collect_project_history_context(1)
        self.assertIn("warm sunlit library", hist)

    def test_projects_unavailable_falls_back_to_regular_chat_at_mentions(self):
        client = TestClient(app_mod.app)
        p = client.post("/api/projects", json={"name": "پروژه بدون تب پروژه"}).json()
        pid = p["id"]
        client.put(f"/api/projects/{pid}", json={"english_slug": "fallback_show"})
        client.post(
            f"/api/assets/ref/1?project_id={pid}",
            files={"file": ("ref1.png", _png_bytes(64, 64, (20, 40, 60)), "image/png")},
        )
        aid = db.ex("INSERT INTO accounts(kind,name,enabled,status,logged_in) VALUES('web','NoProjAcct',1,'ok',1)")
        acct = db.one("SELECT * FROM accounts WHERE id=?", (aid,))
        logs: list[str] = []
        prov = WebProvider(acct, {
            "web_reuse_refs_in_chat": True,
            "project_id": pid,
            "project_name": "پروژه بدون تب پروژه",
            "english_slug": "fallback_show",
            "crop_16_9": True,
            "_log_fn": logs.append,
        })
        fake_page = MagicMock()
        fake_page.url = "https://chatgpt.com/"
        fake_page.locator.return_value.count = AsyncMock(return_value=0)
        fake_page.locator.return_value.first.click = AsyncMock()
        fake_page.keyboard.press = AsyncMock()
        fake_page.keyboard.type = AsyncMock()
        fake_page.wait_for_timeout = AsyncMock()
        valid_png = _png_bytes(160, 90)
        import itertools
        fake_clock = itertools.count(100, 5)

        with patch.object(prov, "_new_chat", new=AsyncMock(return_value=fake_page)) as mock_new_chat, \
             patch.object(prov, "_safe_close_page", new=AsyncMock()), \
             patch.object(prov, "_check_blockers", new=AsyncMock()), \
             patch.object(prov, "_try_mention_file", new=AsyncMock(return_value=False)) as mock_probe, \
             patch.object(prov, "_send_after_mentions", new=AsyncMock()) as mock_send_after, \
             patch.object(prov, "_send", new=AsyncMock()) as mock_send, \
             patch.object(prov, "_find_generated_image", new=AsyncMock(return_value={"src": "blob:img1", "width": 160, "height": 90})), \
             patch.object(prov, "_fetch", new=AsyncMock(return_value=valid_png)), \
             patch("backend.providers.web_provider.time.time", side_effect=lambda: next(fake_clock)):
            # Call 1: fresh chat, @ not present yet -> uploads ref once
            asyncio.run(prov.generate_image("scene 1", skill_loader.get_refs(pid), self._root / "fb1.png"))
            self.assertEqual(mock_new_chat.await_count, 1)
            self.assertEqual(mock_send.await_count, 1)
            self.assertTrue(bool(mock_send.call_args.args[2]))

            sync = db.one("SELECT supported, refs_hash FROM chatgpt_project_sync WHERE account_id=? AND project_id=?", (aid, pid))
            self.assertEqual(sync["supported"], 1)
            self.assertTrue(bool(sync["refs_hash"]))

            # Call 2: fresh chat, @ finds ref -> zero uploads!
            mock_probe.return_value = True
            asyncio.run(prov.generate_image("scene 2", skill_loader.get_refs(pid), self._root / "fb2.png"))
            self.assertEqual(mock_new_chat.await_count, 2)
            self.assertEqual(mock_send.await_count, 1)
            self.assertEqual(mock_send_after.await_count, 1)
            self.assertIsNone(mock_send_after.call_args.kwargs.get("extra_files"))

    def test_select_plan_characters_scoped_to_tagged_plans_only(self):
        from backend.pipeline.queue import select_plan_characters

        hero_file = self._root / "hero_ref.png"
        guide_file = self._root / "guide_ref.png"
        hero_file.write_bytes(_png_bytes(16, 16, (10, 20, 30)))
        guide_file.write_bytes(_png_bytes(16, 16, (40, 50, 60)))

        ep_chars = [
            {"id": 1, "name": "قهرمان", "tag": "hero", "english_tag": "hero", "path": str(hero_file)},
            {"id": 2, "name": "راهنما", "tag": "guide", "english_tag": "guide", "path": str(guide_file)},
        ]
        p1 = {"number": 1, "narration": "حضور @hero در اتاق", "frame_text": "", "prompt_en": ""}
        p2 = {"number": 2, "narration": "نمای خالی خیابان", "frame_text": "", "prompt_en": ""}
        all_plans = [p1, p2]

        c1 = select_plan_characters(ep_chars, p1, all_plans)
        c2 = select_plan_characters(ep_chars, p2, all_plans)
        self.assertEqual([c["tag"] for c in c1], ["hero", "guide"])
        # @hero was tagged in p1 only, so p2 must NOT receive hero; @guide was never tagged anywhere so it stays in both
        self.assertEqual([c["tag"] for c in c2], ["guide"])

    def test_docx_extraction_and_smart_text_clean_endpoints(self):
        import io
        import zipfile

        doc_xml = (
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
            '<w:body>'
            '<w:p><w:r><w:t>عنوان: قسمت تستی</w:t></w:r></w:p>'
            '<w:p><w:r><w:t>---</w:t></w:r></w:p>'
            '<w:p><w:r><w:t>پلان ۱: حضور @hero در اتاق</w:t></w:r></w:p>'
            '<w:p><w:r><w:t>یادداشت: این خط اضافی است</w:t></w:r></w:p>'
            '<w:p><w:r><w:t>پلان ۲: خروج سریع</w:t></w:r></w:p>'
            '</w:body></w:document>'
        )
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w") as zf:
            zf.writestr("word/document.xml", doc_xml.encode("utf-8"))

        client = TestClient(app_mod.app)
        r_doc = client.post(
            "/api/text/extract_docx",
            files={"file": ("script.docx", buf.getvalue(), "application/vnd.openxmlformats-officedocument.wordprocessingml.document")},
        )
        self.assertEqual(r_doc.status_code, 200, r_doc.text)
        extracted = r_doc.json()["text"]
        self.assertIn("پلان ۱: حضور @hero در اتاق", extracted)
        self.assertIn("پلان ۲: خروج سریع", extracted)

        r_clean = client.post("/api/text/clean", json={"text": extracted, "mode": "direct", "project_id": 1})
        self.assertEqual(r_clean.status_code, 200, r_clean.text)
        cleaned = r_clean.json()["text"]
        self.assertNotIn("عنوان: قسمت تستی", cleaned)
        self.assertNotIn("یادداشت: این خط اضافی است", cleaned)
        self.assertNotIn("---", cleaned)
        self.assertIn("@hero", cleaned)
        self.assertIn("خروج سریع", cleaned)

    def test_narration_and_decoupage_separation_end_to_end(self):
        import io
        import zipfile
        from backend.pipeline import excel_io
        from backend.pipeline.queue import select_plan_characters

        # 1) Word (.docx) table with [شماره | نریشن | دکوپاژ]
        doc_xml = (
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
            '<w:body>'
            '<w:tbl>'
            '<w:tr>'
            '<w:tc><w:p><w:r><w:t>شماره</w:t></w:r></w:p></w:tc>'
            '<w:tc><w:p><w:r><w:t>نریشن</w:t></w:r></w:p></w:tc>'
            '<w:tc><w:p><w:r><w:t>دکوپاژ</w:t></w:r></w:p></w:tc>'
            '</w:tr>'
            '<w:tr>'
            '<w:tc><w:p><w:r><w:t>۱</w:t></w:r></w:p></w:tc>'
            '<w:tc><w:p><w:r><w:t>همه چیز آرام به نظر می‌رسید.</w:t></w:r></w:p></w:tc>'
            '<w:tc><w:p><w:r><w:t>کلوزآپ از @hero وسط آشوب و دود</w:t></w:r></w:p></w:tc>'
            '</w:tr>'
            '<w:tr>'
            '<w:tc><w:p><w:r><w:t>۲</w:t></w:r></w:p></w:tc>'
            '<w:tc><w:p><w:r><w:t>تا اینکه در باز شد.</w:t></w:r></w:p></w:tc>'
            '<w:tc><w:p><w:r><w:t>نمای باز از در چوبی نیمه‌باز</w:t></w:r></w:p></w:tc>'
            '</w:tr>'
            '</w:tbl>'
            '</w:body></w:document>'
        )
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w") as zf:
            zf.writestr("word/document.xml", doc_xml.encode("utf-8"))

        extracted = decoupage.extract_docx_text(buf.getvalue())
        self.assertIn("پلان 1:", extracted)
        self.assertIn("نریشن: همه چیز آرام به نظر می‌رسید.", extracted)
        self.assertIn("دکوپاژ: کلوزآپ از @hero وسط آشوب و دود", extracted)

        # 2) parse_decoupage_items separates narration and decoupage_text while staying on Stage 1
        plans, stage = decoupage.parse_decoupage_items(extracted)
        self.assertEqual(stage, "decoupage")
        self.assertEqual(len(plans), 2)
        self.assertEqual(plans[0]["narration"], "همه چیز آرام به نظر می‌رسید.")
        self.assertEqual(plans[0]["decoupage_text"], "کلوزآپ از @hero وسط آشوب و دود")
        self.assertEqual(plans[1]["narration"], "تا اینکه در باز شد.")
        self.assertEqual(plans[1]["decoupage_text"], "نمای باز از در چوبی نیمه‌باز")

        # 3) build_prompt_gen_prompt pairs both fields & generate_prompts_for_plans preserves decoupage_text
        _, user_msg = decoupage.build_prompt_gen_prompt(plans, limit=10, project_id=1)
        self.assertIn("متن نریشن: همه چیز آرام به نظر می‌رسید.", user_msg)
        self.assertIn("دکوپاژ مربوط به این بخش: کلوزآپ از @hero وسط آشوب و دود", user_msg)

        fake_provider = MagicMock()
        fake_provider.generate_text = AsyncMock(
            return_value='[{"shot":1,"mood":"کنایی","contrast":true,"director_note":"تضاد طنز","prompt_fa":"@hero وسط دود","prompt_en":"@hero in chaos"},{"shot":2,"mood":"مرموز","contrast":false,"director_note":"","prompt_fa":"در نیمه‌باز","prompt_en":"half open wooden door"}]'
        )
        merged = asyncio.run(decoupage.generate_prompts_for_plans(fake_provider, plans, limit=10, project_id=1))
        self.assertEqual(merged[0]["narration"], "همه چیز آرام به نظر می‌رسید.")
        self.assertEqual(merged[0]["decoupage_text"], "کلوزآپ از @hero وسط آشوب و دود")
        self.assertEqual(merged[0]["prompt_en"], "@hero in chaos")

        # 4) select_plan_characters detects @tag placed inside decoupage_text only
        hero_file = self._root / "hero_sep.png"
        hero_file.write_bytes(_png_bytes(16, 16, (10, 20, 30)))
        ep_chars = [{"id": 1, "name": "قهرمان", "tag": "hero", "english_tag": "hero", "path": str(hero_file)}]
        self.assertEqual([c["tag"] for c in select_plan_characters(ep_chars, plans[0], plans)], ["hero"])
        self.assertEqual(select_plan_characters(ep_chars, plans[1], plans), [])

        # 5) API split_narration_decoupage + Excel 3-col / 5-col round-trip
        client = TestClient(app_mod.app)
        ep = client.post(
            "/api/episodes",
            json={
                "name": "تست تفکیک نریشن و دکوپاژ",
                "mode": "direct",
                "text": "پلان ۱: نریشن: گفتار اول | دکوپاژ: کلوزآپ @hero روی میز\nپلان ۲: نریشن: گفتار دوم | دکوپاژ: نمای باز خیابان",
                "project_id": 1,
            },
        ).json()
        self.assertEqual(ep["workflow_stage"], "decoupage")
        self.assertEqual(ep["plans"][0]["narration"], "گفتار اول")
        self.assertEqual(ep["plans"][0]["decoupage_text"], "کلوزآپ @hero روی میز")

        # Excel round-trip for Stage 1 (3 columns) & Stage 2 (5 columns)
        out1 = excel_io.write_episode_excel(self._root / "xl1", ep, ep["plans"], project_name="تست", stage="decoupage")
        imp1, st1 = excel_io.read_plans_excel(out1)
        self.assertEqual(st1, "decoupage")
        self.assertEqual(imp1[0]["narration"], "گفتار اول")
        self.assertEqual(imp1[0]["decoupage_text"], "کلوزآپ @hero روی میز")

        out2 = excel_io.write_episode_excel(self._root / "xl2", ep, merged, project_name="تست", stage="prompts")
        imp2, st2 = excel_io.read_plans_excel(out2)
        self.assertEqual(st2, "prompts")
        self.assertEqual(imp2[0]["narration"], "همه چیز آرام به نظر می‌رسید.")
        self.assertEqual(imp2[0]["decoupage_text"], "کلوزآپ از @hero وسط آشوب و دود")
        self.assertEqual(imp2[0]["prompt_en"], "@hero in chaos")

        # Also test POST /api/episodes/{eid}/split_narration_decoupage on an unsplit episode
        ep_raw = client.post(
            "/api/episodes",
            json={
                "name": "تست دکمه تفکیک",
                "mode": "direct",
                "text": "متن ترکیبی اول — صحنه بارانی با @hero",
                "project_id": 1,
            },
        ).json()
        r_split = client.post(f"/api/episodes/{ep_raw['id']}/split_narration_decoupage")
        self.assertEqual(r_split.status_code, 200, r_split.text)
        sp_body = r_split.json()
        sp_plan = sp_body["episode"]["plans"][0]
        self.assertEqual(sp_plan["narration"], "متن ترکیبی اول")
        self.assertEqual(sp_plan["decoupage_text"], "صحنه بارانی با @hero")

    def test_standalone_headings_multi_suggestions_and_video_note(self):
        from backend.pipeline import video_gen

        raw_script = (
            "پلان 1\n\n"
            "نریشن\n"
            "از قدیم گفته‌اند هر که بامش بیش، خرجش بیشتر!\n\n"
            "تصویر\n"
            "1- واید شات کریستف و کورتز درحال بیل زدن.\n"
            "2- کلوزآپ کریستف در حال بیل زدن.\n"
            "3- کلوزآپ کورتز در حال بیل زدن.\n\n"
            "پلان 2\n\n"
            "نریشن\n"
            "شما که توقع ندارید کوتاه می‌آمدند؟\n\n"
            "تصویر\n"
            "نمای کلوزآپ: سیاه‌پوست روی زمین افتاده\n"
            "نمای واید: کورتز بالای سرش ایستاده\n\n"
            "ویدیو\n\n"
            "ترانزیشن حرکت موج دار و فلاش بک به گذشته\n"
        )
        plans, wf_stage = decoupage.parse_decoupage_items(raw_script)
        self.assertEqual(wf_stage, "decoupage")
        self.assertEqual(len(plans), 2)

        # Plan 1: narration clean, 1-/2-/3- kept together in decoupage_text, no video_note
        self.assertEqual(plans[0]["narration"], "از قدیم گفته‌اند هر که بامش بیش، خرجش بیشتر!")
        self.assertNotIn("نریشن", plans[0]["narration"])
        self.assertNotIn("تصویر", plans[0]["narration"])
        self.assertIn("1- واید شات", plans[0]["decoupage_text"])
        self.assertIn("2- کلوزآپ کریستف", plans[0]["decoupage_text"])
        self.assertIn("3- کلوزآپ کورتز", plans[0]["decoupage_text"])
        self.assertEqual(plans[0]["video_note"], "")

        # Plan 2: video_note isolated across blank line, excluded from decoupage_text & narration
        self.assertEqual(plans[1]["narration"], "شما که توقع ندارید کوتاه می‌آمدند؟")
        self.assertIn("نمای کلوزآپ:", plans[1]["decoupage_text"])
        self.assertIn("نمای واید:", plans[1]["decoupage_text"])
        self.assertNotIn("ویدیو", plans[1]["decoupage_text"])
        self.assertNotIn("ترانزیشن", plans[1]["decoupage_text"])
        self.assertEqual(plans[1]["video_note"], "ترانزیشن حرکت موج دار و فلاش بک به گذشته")

        # Prompt generation excludes video_note from LLM input AND preserves video_note on output
        _, user_msg = decoupage.build_prompt_gen_prompt(plans, limit=10, project_id=1)
        self.assertNotIn("ترانزیشن حرکت موج دار", user_msg)
        fake_provider = MagicMock()
        fake_provider.generate_text = AsyncMock(
            return_value='[{"shot":1,"mood":"طنز","contrast":false,"director_note":"","prompt_fa":"دشت وسیع","prompt_en":"wide field"},{"shot":2,"mood":"کنایی","contrast":true,"director_note":"","prompt_fa":"صحنه کورتز","prompt_en":"cortez standing over"}]'
        )
        merged = asyncio.run(decoupage.generate_prompts_for_plans(fake_provider, plans, limit=10, project_id=1))
        self.assertEqual(merged[1]["video_note"], "ترانزیشن حرکت موج دار و فلاش بک به گذشته")

        # Offline splitter recovers already-flattened blob 'نریشن ... تصویر ... ویدیو ...'
        flat_plans = [{
            "number": 6,
            "narration": "نریشن شما که توقع ندارید؟ تصویر نمای کلوزآپ: صحنه اول نمای واید: صحنه دوم ویدیو ترانزیشن حرکت موج دار",
            "decoupage_text": "",
            "video_note": "",
        }]
        rec = decoupage.split_plans_narration_decoupage_offline(flat_plans)
        self.assertEqual(rec[0]["narration"], "شما که توقع ندارید؟")
        self.assertEqual(rec[0]["decoupage_text"], "نمای کلوزآپ: صحنه اول نمای واید: صحنه دوم")
        self.assertEqual(rec[0]["video_note"], "ترانزیشن حرکت موج دار")

        # Stage 5 video_gen uses video_note automatically when no explicit prompt override is supplied
        db.set_settings({"video_api_provider": "mock"})
        ep_id = db.ex(
            "INSERT INTO episodes(project_id,name,created_at,date_label,folder,mode,workflow_stage,status) VALUES(1,'ep_vid',?,'1405-09-25',?,'direct','images','done')",
            (db.now(), str(self._root / "ep_vid")),
        )
        plan_id = db.ex(
            "INSERT INTO plans(episode_id,number,narration,decoupage_text,video_note,frame_text,prompt_en) VALUES(?,1,'نریشن','دکوپاژ','زوم اوت آرام','صحنه فارسی','wide field')",
            (ep_id,),
        )
        vid_row = asyncio.run(video_gen.generate_plan_video(plan_id=plan_id))
        self.assertEqual(vid_row["prompt"], "wide field — Motion: زوم اوت آرام")

    def test_multi_decoupage_selection_expansion_and_prompt_pairing(self):
        # 1) split_decoupage_options for numbered, multi-shot, and single items
        numbered = "1- واید شات کریستف\n2- کلوزآپ کریستف\n3- کلوزآپ کورتز"
        self.assertEqual(
            decoupage.split_decoupage_options(numbered),
            ["واید شات کریستف", "کلوزآپ کریستف", "کلوزآپ کورتز"],
        )
        multi_shot = "نمای کلوزآپ: سیاه‌پوست روی زمین\nنمای واید: کورتز بالای سرش"
        self.assertEqual(
            decoupage.split_decoupage_options(multi_shot),
            ["نمای کلوزآپ: سیاه‌پوست روی زمین", "نمای واید: کورتز بالای سرش"],
        )
        self.assertEqual(decoupage.split_decoupage_options("مدیوم کلوزآپ ساده"), ["مدیوم کلوزآپ ساده"])

        base_plan = {
            "number": 1,
            "start_sec": 0.0,
            "end_sec": 9.0,
            "narration": "حکایت آمریکایی‌ها!",
            "decoupage_text": numbered,
            "video_note": "زوم آرام",
            "mood": "",
            "director_note": "",
            "is_contrast": 0,
            "frame_text": "",
            "prompt_en": "",
        }
        # Selecting 1 of 3 -> 1 plan
        exp1 = decoupage.expand_selected_decoupages([{**base_plan, "selected_decoupages": "[1]"}])
        self.assertEqual(len(exp1), 1)
        self.assertEqual(exp1[0]["decoupage_text"], "کلوزآپ کریستف")
        self.assertEqual(exp1[0]["number"], 1)

        # Selecting 2 of 3 ([0, 2]) -> 2 sequential plans sharing narration & split span
        exp2 = decoupage.expand_selected_decoupages([{**base_plan, "selected_decoupages": "[0, 2]"}])
        self.assertEqual(len(exp2), 2)
        self.assertEqual([p["number"] for p in exp2], [1, 2])
        self.assertEqual(exp2[0]["decoupage_text"], "واید شات کریستف")
        self.assertEqual(exp2[1]["decoupage_text"], "کلوزآپ کورتز")
        self.assertEqual(exp2[0]["narration"], "حکایت آمریکایی‌ها!")
        self.assertEqual(exp2[1]["narration"], "حکایت آمریکایی‌ها!")
        self.assertEqual((exp2[0]["start_sec"], exp2[0]["end_sec"]), (0.0, 4.5))
        self.assertEqual((exp2[1]["start_sec"], exp2[1]["end_sec"]), (4.5, 9.0))

        # Selecting all ("") -> 3 sequential plans
        exp_all = decoupage.expand_selected_decoupages([{**base_plan, "selected_decoupages": ""}])
        self.assertEqual(len(exp_all), 3)

        # Selecting none ("[]") -> 1 plan falling back to narration alone
        exp_none = decoupage.expand_selected_decoupages([{**base_plan, "selected_decoupages": "[]"}])
        self.assertEqual(len(exp_none), 1)
        self.assertEqual(exp_none[0]["decoupage_text"], "")
        self.assertEqual(exp_none[0]["narration"], "حکایت آمریکایی‌ها!")

        # Prompt builder labels consecutive sub-shots clearly
        _, user_msg = decoupage.build_prompt_gen_prompt(exp2, limit=10, project_id=1)
        self.assertIn("(شات 1 از 2 برای همین نریشن)", user_msg)
        self.assertIn("(شات 2 از 2 برای همین نریشن)", user_msg)

        # End-to-end API test: PUT selected_decoupages="[0, 2]" -> POST generate_prompts expands to 2 plans
        client = TestClient(app_mod.app)
        ep = client.post(
            "/api/episodes",
            json={
                "name": "تست انتخاب چندگانه دکوپاژ",
                "mode": "direct",
                "text": "پلان 1\n\nنریشن\nحکایت آمریکایی‌ها!\n\nتصویر\n1- واید شات کریستف\n2- کلوزآپ کریستف\n3- کلوزآپ کورتز",
                "project_id": 1,
            },
        ).json()
        eid = ep["id"]
        p0 = {**ep["plans"][0], "selected_decoupages": "[0, 2]"}
        r_put = client.put(f"/api/episodes/{eid}/plans", json=[p0])
        self.assertEqual(r_put.status_code, 200, r_put.text)
        self.assertEqual(r_put.json()["plans"][0]["selected_decoupages"], "[0, 2]")

        captured_prompts: list[str] = []

        class _FakeProv:
            async def generate_text(self, sys_p, user_p):
                captured_prompts.append(user_p)
                return (
                    '[{"shot":1,"mood":"طنز","contrast":false,"director_note":"","prompt_fa":"نمای واید","prompt_en":"wide shot christopher"},'
                    '{"shot":2,"mood":"طنز","contrast":false,"director_note":"","prompt_fa":"کلوزآپ کورتز","prompt_en":"close up cortez"}]'
                )

        async def _fake_failover(op, **kwargs):
            return await op(_FakeProv()), None

        with patch.object(app_mod.runner, "run_with_failover", side_effect=_fake_failover):
            r_gen = client.post(f"/api/episodes/{eid}/generate_prompts", json={"directing_style": "balanced"})
        self.assertEqual(r_gen.status_code, 200, r_gen.text)
        ep_after = r_gen.json()
        self.assertEqual(len(ep_after["plans"]), 2)
        self.assertEqual(ep_after["plans"][0]["decoupage_text"], "واید شات کریستف")
        self.assertEqual(ep_after["plans"][1]["decoupage_text"], "کلوزآپ کورتز")
        self.assertTrue(any("(شات 1 از 2 برای همین نریشن)" in cp for cp in captured_prompts))

    def test_series_crud_shared_assets_and_expand_decoupages_endpoint(self):
        from backend.pipeline.queue import select_plan_characters

        client = TestClient(app_mod.app)

        # 1) Create series
        r_s = client.post("/api/series", json={"project_id": 1, "name": "تمدن آمریکا", "description": "مجموعه تاریخی"})
        self.assertEqual(r_s.status_code, 200, r_s.text)
        sid = r_s.json()["id"]
        self.assertEqual(r_s.json()["next_episode_number"], 1)

        # 2) Upload shared character & recurring object
        r_ch = client.post(
            f"/api/series/{sid}/assets",
            data={"name": "کورتز", "tag": "cortez", "kind": "character", "description": "کلاه قدیمی"},
            files={"file": ("cortez.png", _png_bytes(32, 32, (20, 40, 80)), "image/png")},
        )
        self.assertEqual(r_ch.status_code, 200, r_ch.text)
        r_obj = client.post(
            f"/api/series/{sid}/assets",
            data={"name": "کشتی", "tag": "ship", "kind": "object", "description": "کشتی بادبانی چوبی"},
            files={"file": ("ship.png", _png_bytes(32, 32, (90, 60, 30)), "image/png")},
        )
        self.assertEqual(r_obj.status_code, 200, r_obj.text)
        assets = r_obj.json()["assets"]
        self.assertEqual(len(assets), 2)
        obj_id = next(a["id"] for a in assets if a["kind"] == "object")
        self.assertEqual(client.get(f"/api/series_assets/{obj_id}/file").status_code, 200)

        # 3) Create two episodes in the series (blank name auto-fills with episode number)
        ep1 = client.post(
            "/api/episodes",
            json={
                "name": "",
                "mode": "direct",
                "text": "پلان 1\n\nنریشن\nورود به ساحل\n\nتصویر\n1- @cortez کنار @ship\n2- نمای دور جنگل\n3- کلوزآپ ساحل",
                "project_id": 1,
                "series_id": sid,
            },
        ).json()
        self.assertEqual(ep1["name"], "تمدن آمریکا - قسمت 1")
        self.assertEqual(ep1["episode_number"], 1)
        self.assertEqual(ep1["series_id"], sid)
        self.assertEqual(len(ep1["series_assets"]), 2)

        ep2 = client.post(
            "/api/episodes",
            json={"name": "شروع فصل جدید", "mode": "direct", "text": "پلان ۱: نمای خالی دشت", "project_id": 1},
        ).json()
        # Move existing standalone episode into series
        ep2_moved = client.put(f"/api/episodes/{ep2['id']}", json={"series_id": sid}).json()
        self.assertEqual(ep2_moved["series_id"], sid)
        self.assertEqual(ep2_moved["episode_number"], 2)
        self.assertEqual(len(ep2_moved["series_assets"]), 2)

        # Verify list_series reflects count & next_episode_number
        s_list = client.get("/api/series?project_id=1").json()
        self.assertEqual(s_list[0]["episode_count"], 2)
        self.assertEqual(s_list[0]["next_episode_number"], 3)

        # Verify prompt builder labels [آبجکت] & @tag for shared assets
        effective_chars = app_mod._load_effective_episode_characters(ep1["id"])
        sys_p, _ = decoupage.build_prompt_gen_prompt(ep1["plans"], limit=10, project_id=1, characters=effective_chars)
        self.assertIn("[آبجکت] کشتی (@ship)", sys_p)
        self.assertIn("کورتز (@cortez)", sys_p)

        # Verify expand_decoupages endpoint expands [0, 2] to 2 separate rows in Stage 2
        p0 = {**ep1["plans"][0], "selected_decoupages": "[0, 2]"}
        client.put(f"/api/episodes/{ep1['id']}/plans", json=[p0])
        r_exp = client.post(f"/api/episodes/{ep1['id']}/expand_decoupages")
        self.assertEqual(r_exp.status_code, 200, r_exp.text)
        ep1_exp = r_exp.json()
        self.assertEqual(ep1_exp["workflow_stage"], "prompts")
        self.assertEqual(len(ep1_exp["plans"]), 2)
        self.assertEqual(ep1_exp["plans"][0]["decoupage_text"], "@cortez کنار @ship")
        self.assertEqual(ep1_exp["plans"][1]["decoupage_text"], "کلوزآپ ساحل")

        # Verify scoping: @cortez and @ship only match plan 1, not plan 2
        chosen_p1 = select_plan_characters(effective_chars, ep1_exp["plans"][0], ep1_exp["plans"])
        chosen_p2 = select_plan_characters(effective_chars, ep1_exp["plans"][1], ep1_exp["plans"])
        self.assertEqual(sorted(c["tag"] for c in chosen_p1), ["cortez", "ship"])
        self.assertEqual(chosen_p2, [])

        # Verify deleting series detaches episodes without deleting them
        r_del = client.delete(f"/api/series/{sid}")
        self.assertEqual(r_del.status_code, 200)
        ep1_after = client.get(f"/api/episodes/{ep1['id']}").json()
        self.assertIsNone(ep1_after["series_id"])
        self.assertEqual(ep1_after["series_assets"], [])

    def test_renumber_fixes_rtl_reversed_word_plan_numbers(self):
        lines = []
        raw_nums = [1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12, 13, 41, 51, 16]
        for idx, rn in enumerate(raw_nums, 1):
            lines.append(f"پلان {rn}\n\nنریشن\nمتن پلان شماره {idx}\n\nتصویر\nصحنه {idx}")
        plans, _ = decoupage.parse_decoupage_items("\n\n".join(lines))
        self.assertEqual([p["number"] for p in plans], list(range(1, 17)))
        self.assertEqual(plans[13]["narration"], "متن پلان شماره 14")
        self.assertEqual(plans[14]["narration"], "متن پلان شماره 15")
        self.assertEqual(plans[15]["narration"], "متن پلان شماره 16")

    def test_series_directing_style_inheritance_and_story_context(self):
        client = TestClient(app_mod.app)
        s = client.post(
            "/api/series",
            json={
                "project_id": 1,
                "name": "کاکا",
                "description": "طنز تاریخی با لحن کنایه‌آمیز و پالت گرم",
                "directing_style": "ironic",
            },
        ).json()
        self.assertEqual(s["directing_style"], "ironic")

        # Episode without explicit directing_style inherits 'ironic' from series
        ep = client.post(
            "/api/episodes",
            json={
                "name": "",
                "mode": "direct",
                "text": "پلان 1\n\nنریشن\nهمه چیز عالی بود\n\nتصویر\nصحنه آشوب",
                "project_id": 1,
                "series_id": s["id"],
            },
        ).json()
        self.assertEqual(ep["directing_style"], "ironic")

        # Story context is injected into build_prompt_gen_prompt
        s_ctx = app_mod._series_context_for_episode(ep)
        sys_p, _ = decoupage.build_prompt_gen_prompt(ep["plans"], limit=10, project_id=1, series_context=s_ctx)
        self.assertIn("زمینه داستانی مجموعه", sys_p)
        self.assertIn("طنز تاریخی با لحن کنایه‌آمیز", sys_p)

        # Updating series settings persists cleanly
        s2 = client.put(
            f"/api/series/{s['id']}",
            json={"name": "کاکا ویرایش‌شده", "directing_style": "", "description": "توضیح جدید"},
        ).json()
        self.assertEqual(s2["name"], "کاکا ویرایش‌شده")
        self.assertEqual(s2["directing_style"], "")
        self.assertEqual(s2["description"], "توضیح جدید")


if __name__ == "__main__":
    unittest.main()
