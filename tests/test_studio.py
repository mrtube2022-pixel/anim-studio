import asyncio
import json
import re
import tempfile
import unittest
from pathlib import Path

from fastapi.testclient import TestClient

from backend import app as app_mod
from backend import db, mcp_server
from backend.pipeline import decoupage
from backend.pipeline.queue import QueuePaused, QueueRunner
from backend.providers import account_pool as pool
from backend.providers.base import BotCheckError, ChatGPTProvider


class _StubProvider(ChatGPTProvider):
    def __init__(self, account, settings, behavior):
        super().__init__(account, settings)
        self.behavior = behavior

    async def generate_text(self, system: str, user: str, image_paths: list[str] | None = None) -> str:
        return await self.behavior(self.account, system, user, image_paths=image_paths)

    async def generate_image(self, prompt: str, ref_paths: list[str], out_path: Path) -> Path:
        return out_path


class AnimStudioHardeningTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self._orig_db_path = db.DB_PATH
        self._orig_conn = db._conn
        self._orig_mcp_dir = mcp_server.MCP_MEMORY_DIR
        if db._conn is not None:
            db._conn.close()
            db._conn = None
        db.DB_PATH = Path(self._tmp.name) / "test_app.db"
        mcp_server.MCP_MEMORY_DIR = Path(self._tmp.name) / "mcp_memory"
        db.conn()

    def tearDown(self):
        if db._conn is not None:
            db._conn.close()
            db._conn = None
        db.DB_PATH = self._orig_db_path
        mcp_server.MCP_MEMORY_DIR = self._orig_mcp_dir
        self._tmp.cleanup()

    def test_db_backup_and_crash_recovery(self):
        ep_id = db.ex(
            "INSERT INTO episodes(project_id,name,created_at,mode,status) VALUES(1,'ep',?,'direct','draft')",
            (db.now(),),
        )
        pid = db.ex(
            "INSERT INTO plans(episode_id,number,frame_text,status) VALUES(?,1,'scene','running')",
            (ep_id,),
        )
        iid = db.ex(
            "INSERT INTO images(plan_id,idx,status,updated_at) VALUES(?,1,'running',?)",
            (pid, db.now()),
        )
        jid = db.ex(
            "INSERT INTO jobs(image_id,state,created_at) VALUES(?,'running',?)",
            (iid, db.now()),
        )

        # Simulate restart by closing and reopening db.conn()
        db._conn.close()
        db._conn = None
        db.conn()

        self.assertEqual(db.one("SELECT state FROM jobs WHERE id=?", (jid,))["state"], "queued")
        self.assertEqual(db.one("SELECT status FROM images WHERE id=?", (iid,))["status"], "pending")
        self.assertEqual(db.one("SELECT status FROM plans WHERE id=?", (pid,))["status"], "pending")

        bpath = db.backup_db(keep=3)
        self.assertIsNotNone(bpath)
        self.assertTrue(Path(bpath).is_file())
        info = db.latest_backup_info()
        self.assertIsNotNone(info)
        self.assertTrue(info["name"].startswith("app_"))

    def test_decoupage_resilient_json_and_auto_repair(self):
        trailing = 'متن اضافه\n```json\n[{"shot": 1, "start_sec": 0, "end_sec": 3, "narration_segment": "سلام", "mood": "طنز", "contrast": true, "director_note": "تضاد", "frame_1": "صحنه اول",},]\n```'
        parsed = decoupage.extract_json(trailing)
        self.assertEqual(len(parsed), 1)
        self.assertEqual(parsed[0]["shot"], 1)

        wrapped = '{"plans": [{"shot": 1, "frame_1": "تست"}]}'
        self.assertEqual(decoupage.extract_json(wrapped)[0]["frame_1"], "تست")

        calls = {"n": 0}

        class RepairProvider:
            async def generate_text(self, system: str, user: str) -> str:
                calls["n"] += 1
                if calls["n"] == 1:
                    return "پاسخ خراب بدون ساختار JSON"
                return json.dumps([
                    {
                        "shot": 1,
                        "start_sec": 0,
                        "end_sec": 3,
                        "narration_segment": "تست نریشن",
                        "mood": "شاد",
                        "contrast": False,
                        "director_note": "",
                        "frame_1": "یک کاراکتر شاد در پارک",
                    }
                ])

        plans, _ = asyncio.run(decoupage.auto_decoupage(RepairProvider(), "تست نریشن", 10))
        self.assertEqual(calls["n"], 2)
        self.assertEqual(len(plans), 1)
        self.assertEqual(plans[0]["frame_text"], "یک کاراکتر شاد در پارک")

        _, user_msg = decoupage.build_auto_prompt("متن تست", 10, feedback="پلان‌ها را خنده‌دارتر کن")
        self.assertIn("پلان‌ها را خنده‌دارتر کن", user_msg)

        sel = json.loads(Path("backend/providers/web_selectors.json").read_text(encoding="utf-8"))
        self.assertIn("data-markdown-text-style", sel["assistant_message"])
        self.assertIn("data-content-search-unit-key", sel["assistant_message"])

        zwnj_json = '[{"shot": 1, "frame_1": "اداره می‌شود"}]'
        zwnj_parsed = decoupage.extract_json(zwnj_json)
        self.assertEqual(zwnj_parsed[0]["frame_1"], "اداره\u200cمی\u200cشود".replace("ه\u200cم", "ه م"))
        self.assertIn("\u200c", zwnj_parsed[0]["frame_1"])

    def test_account_pool_priority_and_bot_check(self):
        a1 = db.ex("INSERT INTO accounts(kind,name,enabled,status,logged_in,priority) VALUES('web','u1',1,'ok',0,0)")
        a2 = db.ex("INSERT INTO accounts(kind,name,enabled,status,logged_in,priority) VALUES('web','u2',1,'ok',1,5)")

        picked = pool.pick("web", prefer_id=a1)
        self.assertEqual(picked["id"], a2)

        db.ex("UPDATE accounts SET session_images=4 WHERE id=?", (a2,))
        pool.mark_rate_limited(a2, 10, "rate limit")
        r = db.one("SELECT status, limited_at, session_images FROM accounts WHERE id=?", (a2,))
        self.assertEqual(r["status"], "limited")
        self.assertIsNotNone(r["limited_at"])
        self.assertEqual(r["session_images"], 4)

        pool.mark_bot_check(a1, "CAPTCHA")
        self.assertIsNone(pool.pick("web"))

        pool.mark_ok(a2, email="u2@example.com")
        r2 = db.one("SELECT status, logged_in, email, limited_at, session_images FROM accounts WHERE id=?", (a2,))
        self.assertEqual(r2["status"], "ok")
        self.assertEqual(r2["logged_in"], 1)
        self.assertEqual(r2["email"], "u2@example.com")
        self.assertIsNone(r2["limited_at"])
        self.assertEqual(r2["session_images"], 0)

    def test_web_connect_and_regular_chat_image_generation(self):
        from unittest.mock import AsyncMock, patch
        from backend.providers.web_provider import WebProvider

        # Image generation must always open regular chat (temporary=False) even if web_temporary_chat=True
        prov = WebProvider({"id": 99, "name": "t", "kind": "web"}, {"web_temporary_chat": True, "crop_16_9": True})
        called_temp: list[bool | None] = []

        class FakePage:
            async def close(self):
                pass

        async def fake_new_chat(temporary=None):
            called_temp.append(temporary)
            return FakePage()

        prov._new_chat = fake_new_chat  # type: ignore[method-assign]
        prov._send = AsyncMock(side_effect=RuntimeError("stop_after_new_chat"))  # type: ignore[method-assign]
        prov._safe_close_page = AsyncMock()  # type: ignore[method-assign]
        with self.assertRaisesRegex(Exception, "stop_after_new_chat"):
            asyncio.run(prov.generate_image("prompt", [], Path(self._tmp.name) / "x.png"))
        self.assertEqual(called_temp, [False])

        # web_connect creates/reuses web account and calls open_login + start_login_watcher
        client = TestClient(app_mod.app)
        db.set_settings({"provider": "mock"})
        with patch("backend.providers.web_provider.open_login", new=AsyncMock(return_value={"port": 9225, "message": "opened"})), \
             patch("backend.providers.web_provider.start_login_watcher") as mock_watch:
            r1 = client.post("/api/accounts/web_connect", json={"email": "artist@gmail.com", "name": "artist@gmail.com"})
            self.assertEqual(r1.status_code, 200, r1.text)
            aid = r1.json()["account_id"]
            mock_watch.assert_called_once()

            r2 = client.post("/api/accounts/web_connect", json={"email": "artist@gmail.com"})
            self.assertEqual(r2.status_code, 200)
            self.assertEqual(r2.json()["account_id"], aid)

            accts = client.get("/api/accounts").json()["accounts"]
            matched = next(a for a in accts if a["id"] == aid)
            self.assertEqual(matched["email"], "artist@gmail.com")
            self.assertIn("watching_login", matched)
            self.assertEqual(db.get_setting("provider"), "web")

    def test_queue_bot_check_failover_and_pause(self):
        a1 = db.ex("INSERT INTO accounts(kind,name,enabled,status,logged_in,priority) VALUES('web','acct_one',1,'ok',1,0)")
        a2 = db.ex("INSERT INTO accounts(kind,name,enabled,status,logged_in,priority) VALUES('web','acct_two',1,'ok',1,1)")
        db.set_settings({"provider": "web", "auto_switch_account": True})

        runner = QueueRunner()
        orig_make = pool.make_provider

        state = {"fail_a2": False}

        async def _behavior(acct, system, user, image_paths=None):
            if acct["id"] == a1 or (state["fail_a2"] and acct["id"] == a2):
                raise BotCheckError("CAPTCHA required")
            return "OK"

        pool.make_provider = lambda p, acct, s: _StubProvider(acct, s, _behavior)
        try:
            res, chosen = asyncio.run(runner.run_with_failover(lambda prov: prov.generate_text("s", "u")))
            self.assertEqual(res, "OK")
            self.assertEqual(chosen["id"], a2)
            self.assertEqual(db.one("SELECT status FROM accounts WHERE id=?", (a1,))["status"], "bot_check")

            # Now force a2 to also hit CAPTCHA -> queue must pause with blocked_account_id=a2
            state["fail_a2"] = True
            with self.assertRaises(QueuePaused):
                asyncio.run(runner.run_with_failover(lambda prov: prov.generate_text("s", "u")))
            self.assertEqual(runner.state, "paused")
            self.assertEqual(runner.blocked_account_id, a2)
            self.assertEqual(runner.blocked_account_name, "acct_two")
        finally:
            pool.make_provider = orig_make

    def test_fastapi_health_and_frontend_routes(self):
        client = TestClient(app_mod.app)
        for ep in ("/api/health", "/api/debug/screenshots", "/api/projects", "/api/accounts", "/api/chrome_profiles", "/", "/favicon.png", "/logo.png"):
            res = client.get(ep)
            self.assertEqual(res.status_code, 200, f"{ep} returned {res.status_code}")
            if ep == "/":
                self.assertIn("anim_studio_theme", res.text)
                self.assertIn("favicon.png", res.text)
                js = re.findall(r'/assets/[^"\' >]+\.js', res.text)
                css = re.findall(r'/assets/[^"\' >]+\.css', res.text)
                self.assertTrue(js and css)
                for asset in js + css:
                    self.assertEqual(client.get(asset).status_code, 200)
        self.assertEqual(client.get("/api/does_not_exist").status_code, 404)

    def test_rich_samples_style_playbook_and_project_cover(self):
        import io
        from PIL import Image
        from unittest.mock import patch
        from backend.providers.base import ProviderError

        def _png_bytes(color=(0, 168, 143)) -> bytes:
            buf = io.BytesIO()
            Image.new("RGB", (64, 36), color).save(buf, "PNG")
            return buf.getvalue()

        tmp_root = Path(self._tmp.name)
        covers_dir = tmp_root / "covers"
        simgs_dir = tmp_root / "sample_imgs"
        covers_dir.mkdir(parents=True, exist_ok=True)
        simgs_dir.mkdir(parents=True, exist_ok=True)

        db.ex("INSERT INTO accounts(kind,name,enabled,status,logged_in,priority) VALUES('api','api_learn',1,'ok',1,0)")
        db.set_settings({"provider": "api"})
        client = TestClient(app_mod.app)

        with patch.object(app_mod, "COVERS_DIR", covers_dir), \
             patch.object(app_mod, "SAMPLE_IMAGES_DIR", simgs_dir):
            # 1. Project cover upload & delete
            rc = client.post("/api/projects/1/cover", files={"file": ("mycover.png", _png_bytes(), "image/png")})
            self.assertEqual(rc.status_code, 200, rc.text)
            self.assertEqual(rc.json()["cover_source"], "custom")
            self.assertEqual(client.get("/api/projects/1/cover").status_code, 200)

            rc_del = client.delete("/api/projects/1/cover")
            self.assertEqual(rc_del.status_code, 200)
            self.assertNotEqual(rc_del.json()["cover_source"], "custom")

            # 2. Add rich episode sample (narration + decoupage + 2 tagged images)
            rs = client.post(
                "/api/samples",
                data={
                    "project_id": "1",
                    "title": "قسمت نمونه اول",
                    "narration_text": "گوینده می‌گوید همه چیز آرام است.",
                    "decoupage_text": "پلان ۱: کاراکتر وسط اتاق آتش‌گرفته چای می‌نوشد.",
                },
                files=[
                    ("files", ("plan_01.png", _png_bytes((10, 20, 30)), "image/png")),
                    ("files", ("shot_3_extra.png", _png_bytes((40, 50, 60)), "image/png")),
                ],
            )
            self.assertEqual(rs.status_code, 200, rs.text)
            sample = rs.json()
            sid = sample["id"]
            self.assertEqual(len(sample["images"]), 2)
            self.assertEqual([im["plan_number"] for im in sample["images"]], [1, 3])

            # Promote first sample image to project cover
            ru = client.post(f"/api/sample_images/{sample['images'][0]['id']}/use_as", json={"target": "cover"})
            self.assertEqual(ru.status_code, 200, ru.text)
            self.assertEqual(ru.json()["project"]["cover_source"], "custom")

            # Add disabled sample and verify learn_style only uses enabled samples
            rs2 = client.post(
                "/api/samples",
                data={"project_id": "1", "title": "نمونه خاموش", "narration_text": "متن مخفی", "decoupage_text": "دکوپاژ مخفی"},
            )
            sid2 = rs2.json()["id"]
            client.put(f"/api/samples/{sid2}", json={"enabled": 0})

            # 3. Style learning with multimodal + fallback + merge verification
            seen_calls = []

            class MultimodalStubProvider(ChatGPTProvider):
                async def generate_text(self, system: str, user: str, image_paths: list[str] | None = None) -> str:
                    seen_calls.append({"user": user, "imgs": list(image_paths or [])})
                    if len(seen_calls) == 1 and image_paths:
                        raise ProviderError("image upload blocked on free tier")
                    return "کتابچه سبک: ریتم تند و کنایه تصویری خلاف نریشن بدون کپی صحنه‌ها."

                async def generate_image(self, prompt: str, ref_paths: list[str], out_path: Path) -> Path:
                    return out_path

            orig_make = pool.make_provider
            pool.make_provider = lambda p, acct, s: MultimodalStubProvider(acct, s)
            app_mod.runner._providers.clear()
            try:
                # First call sends 2 images, raises ProviderError, auto-retries text-only
                rl = client.post("/api/projects/1/learn_style", json={"mode": "replace"})
                self.assertEqual(rl.status_code, 200, rl.text)
                data = rl.json()
                self.assertTrue(data["fallback_text_only"])
                self.assertEqual(data["samples_used"], 1)
                self.assertEqual(len(seen_calls[0]["imgs"]), 2)
                self.assertNotIn("متن مخفی", seen_calls[0]["user"])

                # Merge call includes previous playbook
                rl2 = client.post("/api/projects/1/learn_style", json={"mode": "merge"})
                self.assertEqual(rl2.status_code, 200, rl2.text)
                self.assertIn("کتابچه سبک فعلی پروژه", seen_calls[2]["user"])
            finally:
                pool.make_provider = orig_make
                app_mod.runner._providers.clear()

            # 4. Verify build_auto_prompt honors style_playbook_enabled toggle & anti-copy rules
            sys_on, _ = decoupage.build_auto_prompt("متن جدید", 10, project_id=1)
            self.assertIn("کتابچه سبک کارگردانی آموخته‌شده", sys_on)
            self.assertIn("ضدتکرار", sys_on)

            client.put("/api/projects/1/style", json={"style_playbook_enabled": False})
            sys_off, _ = decoupage.build_auto_prompt("متن جدید", 10, project_id=1)
            self.assertNotIn("کتابچه سبک کارگردانی آموخته‌شده", sys_off)

    def test_system_folder_picker_and_project_output_dir(self):
        from unittest.mock import AsyncMock, patch
        import os

        tmp_root = Path(self._tmp.name)
        chosen_dir = tmp_root / "CustomProjectOut"
        client = TestClient(app_mod.app)

        class _FakeProc:
            def __init__(self, out_bytes: bytes):
                self.returncode = 0
                self._out = out_bytes

            async def communicate(self):
                return self._out, b""

        with patch.object(
            app_mod.asyncio,
            "create_subprocess_exec",
            new=AsyncMock(return_value=_FakeProc(json.dumps({"path": str(chosen_dir)}).encode("utf-8"))),
        ):
            r = client.post("/api/system/pick_folder", json={"title": "test"})
            self.assertEqual(r.status_code, 200, r.text)
            self.assertFalse(r.json()["cancelled"])
            self.assertEqual(r.json()["path"], str(chosen_dir))
            self.assertTrue(chosen_dir.is_dir())

        with patch.object(
            app_mod.asyncio,
            "create_subprocess_exec",
            new=AsyncMock(return_value=_FakeProc(json.dumps({"path": None}).encode("utf-8"))),
        ):
            rc = client.post("/api/system/pick_folder", json={})
            self.assertEqual(rc.status_code, 200)
            self.assertTrue(rc.json()["cancelled"])
            self.assertIsNone(rc.json()["path"])

        open_target = tmp_root / "OpenTarget"
        with patch.object(os, "startfile", create=True) as mock_start:
            ro = client.post("/api/system/open_folder", json={"path": str(open_target)})
            self.assertEqual(ro.status_code, 200, ro.text)
            self.assertTrue(open_target.is_dir())
            if app_mod.sys.platform.startswith("win"):
                mock_start.assert_called_once_with(str(open_target))

        # Changing project output_dir creates the new folder without touching older episode folders
        old_ep_dir = tmp_root / "old_ep"
        old_ep_dir.mkdir(parents=True, exist_ok=True)
        (old_ep_dir / "keep.txt").write_text("ok", encoding="utf-8")
        db.ex(
            "INSERT INTO episodes(project_id,name,created_at,folder,mode,status) VALUES(1,'ep_old',?,?, 'direct','done')",
            (db.now(), str(old_ep_dir)),
        )
        new_proj_out = tmp_root / "NewProjectRoot"
        ru = client.put("/api/projects/1", json={"output_dir": str(new_proj_out)})
        self.assertEqual(ru.status_code, 200, ru.text)
        self.assertEqual(ru.json()["output_dir"], str(new_proj_out))
        self.assertTrue(new_proj_out.is_dir())
        self.assertTrue((old_ep_dir / "keep.txt").is_file())

    def test_gemini_provider_and_per_project_switching(self):
        import base64
        import io
        import sqlite3
        from types import SimpleNamespace
        from unittest.mock import patch
        from PIL import Image
        from backend.providers.gemini_provider import GeminiAPIProvider

        # 1. Verify legacy accounts CHECK constraint upgrades seamlessly to allow kind='gemini'
        legacy_db = Path(self._tmp.name) / "legacy_upgrade.db"
        c = sqlite3.connect(legacy_db)
        c.execute(
            "CREATE TABLE accounts (id INTEGER PRIMARY KEY AUTOINCREMENT, kind TEXT NOT NULL CHECK(kind IN ('web','api')), name TEXT NOT NULL)"
        )
        c.execute("INSERT INTO accounts(kind, name) VALUES('web', 'legacy_user')")
        c.commit()
        c.close()

        db._conn.close()
        db._conn = None
        db.DB_PATH = legacy_db
        db.conn()
        gid = db.ex("INSERT INTO accounts(kind,name,api_key,enabled,priority) VALUES('gemini','Gemini 1','AIzaTestKey',1,0)")
        self.assertGreater(gid, 0)
        self.assertEqual(db.one("SELECT name FROM accounts WHERE kind='web'")["name"], "legacy_user")
        self.assertEqual(pool.pick("gemini")["id"], gid)

        # 2. Verify GeminiAPIProvider.generate_text & generate_image via mocked google.genai.Client
        buf = io.BytesIO()
        Image.new("RGB", (64, 64), (0, 166, 147)).save(buf, "PNG")
        sample_b64 = base64.b64encode(buf.getvalue()).decode("ascii")
        ref_file = Path(self._tmp.name) / "ref.png"
        ref_file.write_bytes(buf.getvalue())

        captured_calls = []

        class FakeInteractions:
            def create(self, **kwargs):
                captured_calls.append(kwargs)
                if kwargs.get("response_modalities") == ["image"]:
                    return SimpleNamespace(output_image=SimpleNamespace(data=sample_b64))
                return SimpleNamespace(output_text="متن پاسخ جمنای")

        class FakeClient:
            def __init__(self, api_key=None, http_options=None):
                self.interactions = FakeInteractions()

        with patch("google.genai.Client", FakeClient):
            prov = GeminiAPIProvider(
                {"id": gid, "kind": "gemini", "name": "Gemini 1", "api_key": "AIzaTestKey"},
                {"gemini_text_model": "gemini-4-hydrogen", "gemini_image_model": "gemini-nano-banana-2.1", "gemini_image_size": "2K", "crop_16_9": True},
            )
            txt = asyncio.run(prov.generate_text("sys", "usr", image_paths=[str(ref_file)]))
            self.assertEqual(txt, "متن پاسخ جمنای")
            self.assertIsInstance(captured_calls[0]["input"], list)
            self.assertEqual(captured_calls[0]["model"], "gemini-4-hydrogen")

            out_img = Path(self._tmp.name) / "gem_out.png"
            saved = asyncio.run(prov.generate_image("scene prompt", [str(ref_file)], out_img))
            self.assertTrue(saved.is_file())
            with Image.open(saved) as im:
                self.assertAlmostEqual(im.width / im.height, 16 / 9, delta=0.05)
            self.assertEqual(captured_calls[1]["response_format"]["image_size"], "2K")
            self.assertEqual(captured_calls[1]["model"], "gemini-nano-banana-2.1")

        # 3. Verify API endpoints for Gemini account + per-project provider overrides
        client = TestClient(app_mod.app)
        ra = client.post("/api/accounts", json={"kind": "gemini", "name": "Gem Studio", "api_key": "AIzaXYZ123"})
        self.assertEqual(ra.status_code, 200, ra.text)
        gem_aid = ra.json()["id"]
        accts_resp = client.get("/api/accounts").json()
        self.assertIn("gemini", accts_resp["active"])

        rp = client.put("/api/projects/1", json={"image_provider": "gemini", "text_provider": "api"})
        self.assertEqual(rp.status_code, 200, rp.text)
        self.assertEqual(rp.json()["image_provider"], "gemini")
        self.assertEqual(rp.json()["text_provider"], "api")

        # Route check: queue runner honors provider_override='gemini' even when global provider is 'web'
        db.set_settings({"provider": "web"})
        runner = QueueRunner()
        orig_make = pool.make_provider
        picked_providers = []

        async def _fake_behavior(acct, system, user, image_paths=None):
            return "OK"

        def _fake_make(p, acct, s):
            picked_providers.append((p, acct["id"] if acct else None))
            return _StubProvider(acct, s, _fake_behavior)

        pool.make_provider = _fake_make
        try:
            res, chosen = asyncio.run(runner.run_with_failover(lambda prov: prov.generate_text("s", "u"), provider_override="gemini"))
            self.assertEqual(res, "OK")
            self.assertEqual(picked_providers[0][0], "gemini")
            self.assertIn(chosen["id"], (gid, gem_aid))
        finally:
            pool.make_provider = orig_make

    def test_redecoupage_endpoint(self):
        db.ex("INSERT INTO accounts(kind,name,enabled,status,logged_in,priority) VALUES('api','api1',1,'ok',1,0)")
        db.set_settings({"provider": "api"})
        ep_id = db.ex(
            "INSERT INTO episodes(project_id,name,created_at,mode,directing_style,source_text,status) "
            "VALUES(1,'ep_redo',?,'narration','balanced','متن تست برای دکوپاژ مجدد','draft')",
            (db.now(),),
        )
        orig_make = pool.make_provider

        async def _behavior(acct, system, user, image_paths=None):
            self.assertIn("طنز بیشتر", user)
            return json.dumps([
                {
                    "shot": 1,
                    "start_sec": 0,
                    "end_sec": 4,
                    "narration_segment": "متن تست برای دکوپاژ مجدد",
                    "mood": "طنز",
                    "contrast": True,
                    "director_note": "تضاد تستی",
                    "frame_1": "کاراکتر با چهره متعجب",
                }
            ])

        pool.make_provider = lambda p, acct, s: _StubProvider(acct, s, _behavior)
        app_mod.runner._providers.clear()
        try:
            client = TestClient(app_mod.app)
            r = client.post(
                f"/api/episodes/{ep_id}/redecoupage",
                json={"feedback": "طنز بیشتر", "directing_style": "ironic"},
            )
            self.assertEqual(r.status_code, 200, r.text)
            data = r.json()
            self.assertEqual(data["directing_style"], "ironic")
            self.assertEqual(len(data["plans"]), 1)
            self.assertEqual(data["plans"][0]["is_contrast"], 1)
        finally:
            pool.make_provider = orig_make
            app_mod.runner._providers.clear()

    def test_excel_two_stage_decoupage_and_english_prompt_pipeline(self):
        from openpyxl import load_workbook
        from backend import skill_loader
        from backend.pipeline import excel_io

        skill_loader.ensure_defaults()
        db.set_settings({"provider": "mock", "output_dir": self._tmp.name})
        db.ex("UPDATE projects SET output_dir=? WHERE id=1", (self._tmp.name,))
        client = TestClient(app_mod.app)

        # 1) Create direct episode from ready decoupage -> Stage 1 + branded RTL 01_decoupage.xlsx
        r1 = client.post(
            "/api/episodes",
            json={
                "project_id": 1,
                "name": "اکسل تستی",
                "mode": "direct",
                "text": "پلان ۱: کاراکتر وارد کافه شلوغ می‌شود.\nپلان ۲: گارسون با سینی قهوه لیز می‌خورد.",
            },
        )
        self.assertEqual(r1.status_code, 200, r1.text)
        ep1 = r1.json()
        eid = ep1["id"]
        self.assertEqual(ep1["workflow_stage"], "decoupage")
        self.assertEqual(len(ep1["plans"]), 2)

        xlsx1 = Path(ep1["folder"]) / excel_io.DEC_FILENAME
        self.assertTrue(xlsx1.is_file(), f"Missing {xlsx1}")
        wb1 = load_workbook(xlsx1)
        ws1 = wb1.active
        self.assertTrue(ws1.views.sheetView[0].rightToLeft)
        headers1 = [ws1.cell(3, 1).value, ws1.cell(3, 2).value]
        self.assertEqual(headers1, ["شماره پلان", "دکوپاژ"])
        self.assertEqual(ws1.cell(4, 1).value, 1)
        self.assertIn("کافه", ws1.cell(4, 2).value)

        # 2) Simulate user editing 01_decoupage.xlsx in Excel + Ctrl+S, then clicking sync
        ws1.cell(5, 2, "گارسون با سینی اسپرسو روی زمین لیز می‌خورد و همه می‌خندند.")
        ws1.cell(6, 1, 3)
        ws1.cell(6, 2, "فنجان در هوا معلق می‌ماند.")
        wb1.save(xlsx1)

        r_sync = client.post(f"/api/episodes/{eid}/excel/sync?stage=decoupage")
        self.assertEqual(r_sync.status_code, 200, r_sync.text)
        ep_synced = r_sync.json()
        self.assertEqual(len(ep_synced["plans"]), 3)
        self.assertIn("اسپرسو", ep_synced["plans"][1]["narration"])
        self.assertIn("معلق", ep_synced["plans"][2]["narration"])

        # 3) Generate Persian & English prompts -> Stage 2 + 4-column 02_decoupage_prompts.xlsx
        app_mod.runner._providers.clear()
        r_gen = client.post(f"/api/episodes/{eid}/generate_prompts", json={"directing_style": "balanced"})
        self.assertEqual(r_gen.status_code, 200, r_gen.text)
        ep2 = r_gen.json()
        self.assertEqual(ep2["workflow_stage"], "prompts")
        self.assertEqual(len(ep2["plans"]), 3)
        self.assertTrue(all(p["frame_text"] and p["prompt_en"] for p in ep2["plans"]))

        xlsx2 = Path(ep2["folder"]) / excel_io.PROMPTS_FILENAME
        self.assertTrue(xlsx2.is_file(), f"Missing {xlsx2}")
        wb2 = load_workbook(xlsx2)
        ws2 = wb2.active
        self.assertTrue(ws2.views.sheetView[0].rightToLeft)
        headers2 = [ws2.cell(3, c).value for c in range(1, 5)]
        self.assertEqual(headers2, ["شماره پلان", "دکوپاژ", "پرامپت فارسی", "پرامپت انگلیسی"])
        self.assertEqual(ws2.cell(4, 4).value, ep2["plans"][0]["prompt_en"])

        # 4) Modify Stage-2 English prompt in Excel, import it, and verify image generator receives English prompt_en
        custom_en = "CUSTOM_EN_SUBJECT_CAFE_HERO_SHOT"
        ws2.cell(4, 4, custom_en)
        wb2.save(xlsx2)

        with open(xlsx2, "rb") as f:
            r_imp = client.post(
                f"/api/episodes/{eid}/excel/import",
                data={"stage": "prompts"},
                files={"file": ("edited.xlsx", f.read(), "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")},
            )
        self.assertEqual(r_imp.status_code, 200, r_imp.text)
        self.assertEqual(r_imp.json()["plans"][0]["prompt_en"], custom_en)

        # Create brand-new episode directly from uploaded Stage-2 Excel
        with open(xlsx2, "rb") as f:
            r_new = client.post(
                "/api/episodes/from_excel",
                data={"project_id": "1", "name": "اپیزود از اکسل"},
                files={"file": ("import.xlsx", f.read(), "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")},
            )
        self.assertEqual(r_new.status_code, 200, r_new.text)
        ep_from_xl = r_new.json()
        self.assertEqual(ep_from_xl["workflow_stage"], "prompts")
        self.assertEqual(ep_from_xl["plans"][0]["prompt_en"], custom_en)

        # Verify QueueRunner._process plugs English prompt_en into (موضوع)
        seen_prompts: list[str] = []
        orig_make = pool.make_provider

        class _ImgCheckProvider(ChatGPTProvider):
            async def generate_text(self, system: str, user: str, image_paths: list[str] | None = None) -> str:
                return ""

            async def generate_image(self, prompt: str, ref_paths: list[str], out_path: Path) -> Path:
                seen_prompts.append(prompt)
                out_path.parent.mkdir(parents=True, exist_ok=True)
                out_path.write_bytes(b"PNG")
                return out_path

        pool.make_provider = lambda p, acct, s: _ImgCheckProvider(acct, s)
        try:
            qr = QueueRunner()
            app_mod.enqueue_episode(eid, 1)
            job = qr._claim(0)
            self.assertIsNotNone(job)
            asyncio.run(qr._process(job, 0))
            self.assertEqual(len(seen_prompts), 1)
            self.assertIn(custom_en, seen_prompts[0])
        finally:
            pool.make_provider = orig_make

    def test_premiere_xml_generation_tracks_audio_and_endpoints(self):
        import xml.etree.ElementTree as ET
        from unittest.mock import patch
        from PIL import Image

        ep_dir = Path(self._tmp.name) / "ep_prem"
        (ep_dir / "Plan_01").mkdir(parents=True, exist_ok=True)
        (ep_dir / "Plan_02").mkdir(parents=True, exist_ok=True)

        p1_img1 = ep_dir / "Plan_01" / "1.png"
        p1_img2 = ep_dir / "Plan_01" / "2.png"
        p2_img1 = ep_dir / "Plan_02" / "1.png"
        for p in (p1_img1, p1_img2, p2_img1):
            Image.new("RGB", (1536, 864), (10, 120, 110)).save(p, "PNG")

        eid = db.ex(
            "INSERT INTO episodes(project_id,name,created_at,folder,mode,workflow_stage,status) "
            "VALUES(1,'اپیزود پریمیر',?,?,'direct','images','done')",
            (db.now(), str(ep_dir)),
        )
        p1_id = db.ex(
            "INSERT INTO plans(episode_id,number,start_sec,end_sec,narration,frame_text,prompt_en,status) "
            "VALUES(?,1,0,3.5,'دکوپاژ ۱','صحنه ۱','Shot 1 English','done')",
            (eid,),
        )
        p2_id = db.ex(
            "INSERT INTO plans(episode_id,number,start_sec,end_sec,narration,frame_text,prompt_en,status) "
            "VALUES(?,2,3.5,8.0,'دکوپاژ ۲','صحنه ۲','Shot 2 English','done')",
            (eid,),
        )
        # Image 2 of Plan 1 is approved, so it must lead Track V1 while Image 1 goes to Track V2
        db.ex("INSERT INTO images(plan_id,idx,path,status,review) VALUES(?,1,?,'done','pending')", (p1_id, str(p1_img1)))
        db.ex("INSERT INTO images(plan_id,idx,path,status,review) VALUES(?,2,?,'done','approved')", (p1_id, str(p1_img2)))
        db.ex("INSERT INTO images(plan_id,idx,path,status,review) VALUES(?,1,?,'done','pending')", (p2_id, str(p2_img1)))

        client = TestClient(app_mod.app)

        # System premiere detection route
        r_sys = client.get("/api/system/premiere")
        self.assertEqual(r_sys.status_code, 200, r_sys.text)
        self.assertIn("installations", r_sys.json())
        self.assertIn("bridge", r_sys.json())

        # Attach narration audio -> Track A1
        r_aud = client.post(
            f"/api/episodes/{eid}/audio",
            files={"file": ("voice.wav", b"RIFF0000WAVEfmt ", "audio/wav")},
        )
        self.assertEqual(r_aud.status_code, 200, r_aud.text)
        self.assertEqual(r_aud.json()["audio_name"], "narration.wav")

        # Download XML sequence at 25fps in decoupage timing mode
        r_xml = client.get(f"/api/episodes/{eid}/premiere/xml?fps=25&timing_mode=decoupage")
        self.assertEqual(r_xml.status_code, 200, r_xml.text)
        root = ET.fromstring(r_xml.text)
        self.assertEqual(root.tag, "xmeml")
        seq = root.find("sequence")
        self.assertIsNotNone(seq)
        # Total 8.0s @ 25fps = 200 frames
        self.assertEqual(seq.findtext("duration"), "200")
        tracks = seq.findall("./media/video/track")
        self.assertEqual(len(tracks), 2)
        self.assertEqual(tracks[0].findtext("enabled"), "TRUE")
        self.assertEqual(tracks[1].findtext("enabled"), "FALSE")

        v1_clips = tracks[0].findall("clipitem")
        self.assertEqual(len(v1_clips), 2)
        # Approved image 2 comes first on V1 (frames 0..88), then Plan 2 image 1 (frames 88..200)
        self.assertEqual(v1_clips[0].findtext("name"), "Plan_01_v2")
        self.assertEqual(v1_clips[0].findtext("start"), "0")
        self.assertEqual(v1_clips[0].findtext("end"), "88")
        self.assertIsNotNone(v1_clips[0].find("./file/timecode"))
        self.assertEqual(v1_clips[0].findtext("./sourcetrack/mediatype"), "video")
        self.assertIn("Basic Motion", [e.text for e in v1_clips[0].findall("./filter/effect/name")])
        self.assertEqual(v1_clips[1].findtext("name"), "Plan_02_v1")
        self.assertEqual(v1_clips[1].findtext("start"), "88")
        self.assertEqual(v1_clips[1].findtext("end"), "200")

        v2_clips = tracks[1].findall("clipitem")
        self.assertEqual(len(v2_clips), 1)
        self.assertEqual(v2_clips[0].findtext("name"), "Plan_01_v1")
        self.assertEqual(v2_clips[0].findtext("start"), "0")
        self.assertEqual(v2_clips[0].findtext("end"), "88")

        audio_clips = seq.findall("./media/audio/track/clipitem")
        self.assertEqual(len(audio_clips), 1)
        self.assertIn("narration.wav", audio_clips[0].findtext("./file/pathurl") or "")

        # Verify timing_mode='fixed' vs 'decoupage' on ultra-short (0.4s) plan
        from backend.pipeline import premiere as prem_mod
        db.ex("UPDATE plans SET start_sec=0.0, end_sec=0.4 WHERE id=?", (p1_id,))
        short_plans = app_mod._load_plans_with_images(eid)
        ep_row = db.one("SELECT * FROM episodes WHERE id=?", (eid,))
        _, sum_fixed = prem_mod.build_premiere_xml(ep_row, short_plans, fps=25, default_sec=4.0, timing_mode="fixed")
        self.assertEqual(sum_fixed["timing_mode"], "fixed")
        self.assertEqual(sum_fixed["duration_sec"], 8.0)  # 4.0s + 4.0s

        _, sum_dec = prem_mod.build_premiere_xml(ep_row, short_plans, fps=25, default_sec=4.0, timing_mode="decoupage", min_sec=1.5)
        self.assertEqual(sum_dec["timing_mode"], "decoupage")
        # 0.4s plan clamped to >= 1.5s + 4.5s plan 2 = 6.0s
        self.assertEqual(sum_dec["duration_sec"], 6.0)

        # Verify CEP extension installation into a temp folder
        cep_tmp = Path(self._tmp.name) / "cep_ext"
        with patch.object(prem_mod, "ensure_csxs_debug_mode", return_value=True):
            inst_res = prem_mod.install_cep_extension(target_dir=cep_tmp)
        self.assertTrue(inst_res["ok"])
        for rel in ("CSXS/manifest.xml", "jsx/host.jsx", "index.html", "js/main.js"):
            self.assertTrue((cep_tmp / rel).is_file(), f"Missing {rel}")

        # Clear any leftover bridge queue state
        with prem_mod._BRIDGE_LOCK:
            prem_mod._PENDING_JOBS.clear()
            prem_mod._LAST_HEARTBEAT = 0.0

        # Launch Premiere endpoint (mocked executable & Popen, Premiere not running)
        fake_exe = ep_dir / "Adobe Premiere Pro.exe"
        fake_exe.write_bytes(b"MZ")
        with patch("backend.pipeline.premiere.resolve_premiere_exe", return_value={"version": "2026", "name": "Adobe Premiere Pro 2026", "exe": str(fake_exe)}), \
             patch("backend.pipeline.premiere.is_premiere_running", return_value=False), \
             patch("backend.pipeline.premiere.is_cep_installed", return_value=False), \
             patch("subprocess.Popen") as mock_popen:
            r_open = client.post(f"/api/episodes/{eid}/premiere/open", json={"version": "2026", "fps": 25, "timing_mode": "fixed"})
            self.assertEqual(r_open.status_code, 200, r_open.text)
            data = r_open.json()
            self.assertTrue(data["launched"])
            self.assertEqual(data["version"], "2026")
            self.assertTrue(data["job_id"])
            # Premiere launched without XML CLI arg, plus Explorer /select fallback
            calls = [c[0][0] for c in mock_popen.call_args_list]
            self.assertEqual(calls[0], [str(fake_exe)])
            self.assertTrue(any(c[0] == "explorer" and "/select," in c[1] for c in calls))

        # Verify CEP Bridge /api/premiere/pending and /api/premiere/ack/{job_id}
        r_pend = client.get("/api/premiere/pending?project=Demo.prproj")
        self.assertEqual(r_pend.status_code, 200)
        job = r_pend.json()["job"]
        self.assertIsNotNone(job)
        self.assertEqual(job["id"], data["job_id"])
        self.assertTrue(job["xml_path"].endswith(".xml"))

        # Subsequent poll returns None
        self.assertIsNone(client.get("/api/premiere/pending").json()["job"])

        # Ack completion
        r_ack = client.post(f"/api/premiere/ack/{job['id']}", json={"ok": True, "message": "پریم"})
        self.assertEqual(r_ack.status_code, 200)
        self.assertTrue(r_ack.json()["result"]["ok"])

        # Bridge is now connected; /api/system/premiere reports connected=True
        r_sys2 = client.get("/api/system/premiere")
        self.assertTrue(r_sys2.json()["bridge"]["connected"])
        self.assertEqual(r_sys2.json()["bridge"]["project_name"], "Demo.prproj")

    def test_web_session_backup_restore_and_login_watcher_close(self):
        from unittest.mock import AsyncMock, patch
        from backend.providers import web_provider

        prof = Path(self._tmp.name) / "acct_test"
        prof.mkdir(parents=True, exist_ok=True)
        aid = db.ex(
            "INSERT INTO accounts(kind,name,email,profile_dir,enabled,status,logged_in) "
            "VALUES('web','test@gmail.com','test@gmail.com',?,1,'ok',0)",
            (str(prof),),
        )
        acct = db.one("SELECT * FROM accounts WHERE id=?", (aid,))

        class FakeCtx:
            def __init__(self):
                self.added = []

            async def storage_state(self):
                return {"cookies": [{"name": "__Secure-next-auth.session-token", "value": "tok123", "domain": ".chatgpt.com", "path": "/"}], "origins": []}

            async def add_cookies(self, cookies):
                self.added.extend(cookies)

        ctx = FakeCtx()
        saved = asyncio.run(web_provider._save_session_state(ctx, prof))
        self.assertTrue(saved)
        self.assertTrue(web_provider.has_session_backup(acct))

        # Restore into a fresh context
        ctx2 = FakeCtx()
        restored = asyncio.run(web_provider._restore_session_state(ctx2, prof))
        self.assertTrue(restored)
        self.assertEqual(len(ctx2.added), 1)
        self.assertEqual(ctx2.added[0]["value"], "tok123")

        # GET /api/accounts exposes has_session_backup=True
        client = TestClient(app_mod.app)
        accts = client.get("/api/accounts").json()["accounts"]
        matched = next(a for a in accts if a["id"] == aid)
        self.assertTrue(matched["has_session_backup"])

    def test_direct_login_url_focus_and_email_autofill(self):
        from unittest.mock import AsyncMock, patch
        from backend.providers import web_provider

        sel = web_provider.load_selectors()
        self.assertEqual(sel.get("login_url"), "https://chatgpt.com/auth/login")
        self.assertIn("input[type='email']", sel.get("login_email_input", ""))

        prof = Path(self._tmp.name) / "acct_login_test"
        prof.mkdir(parents=True, exist_ok=True)
        account = {"id": 99, "name": "demo@gmail.com", "email": "demo@gmail.com", "profile_dir": str(prof)}

        # 1) open_login must launch directly on https://chatgpt.com/auth/login and return login_url
        with patch("backend.providers.web_provider._cdp_alive", new=AsyncMock(return_value=False)), \
             patch("backend.providers.web_provider.ensure_browser_running", new=AsyncMock(return_value=9229)) as mock_launch:
            res = asyncio.run(web_provider.open_login(account, {}))
            self.assertEqual(res["port"], 9229)
            self.assertEqual(res["login_url"], "https://chatgpt.com/auth/login")
            self.assertEqual(mock_launch.call_args.kwargs["open_url"], "https://chatgpt.com/auth/login")
            self.assertFalse(mock_launch.call_args.kwargs["headless"])

        # Helpers for mocking Playwright locator/page/browser
        class FakeLocator:
            def __init__(self, visible=False, value=""):
                self.visible = visible
                self.value = value
                self.clicked = 0
                self.filled = []
                self.first = self

            async def is_visible(self, timeout=500):
                return self.visible

            async def click(self, timeout=3000):
                self.clicked += 1

            async def input_value(self, timeout=500):
                return self.value

            async def fill(self, val, timeout=2000):
                self.filled.append(val)
                self.value = val

        class FakePage:
            def __init__(self, url, locators):
                self.url = url
                self._locators = locators
                self.brought_to_front = 0

            def is_closed(self):
                return False

            async def bring_to_front(self):
                self.brought_to_front += 1

            def locator(self, selector):
                return self._locators.get(selector, FakeLocator(visible=False))

        class FakeCtx:
            def __init__(self, pages):
                self.pages = pages

        class FakeBrowser:
            def __init__(self, pages):
                self.contexts = [FakeCtx(pages)]

        email_sel = sel["login_email_input"]
        login_btn_sel = sel["login_button"]

        # 2) Logged-out landing page: brings tab to front once and clicks 'Log in' once
        login_btn = FakeLocator(visible=True)
        landing_page = FakePage("https://chatgpt.com/", {login_btn_sel: login_btn})
        state = {"focused": False, "clicked_login": False, "filled_email": False}
        asyncio.run(web_provider._assist_login_page(FakeBrowser([landing_page]), account, sel, state=state))
        self.assertEqual(landing_page.brought_to_front, 1)
        self.assertEqual(login_btn.clicked, 1)
        self.assertTrue(state["focused"])
        self.assertTrue(state["clicked_login"])

        # Re-running does not focus or click again
        asyncio.run(web_provider._assist_login_page(FakeBrowser([landing_page]), account, sel, state=state))
        self.assertEqual(landing_page.brought_to_front, 1)
        self.assertEqual(login_btn.clicked, 1)

        # 3) Auth login page with empty email input: pre-fills email once without clicking Continue
        email_inp = FakeLocator(visible=True, value="")
        auth_page = FakePage("https://auth.openai.com/log-in", {email_sel: email_inp})
        state2 = {"focused": False, "clicked_login": False, "filled_email": False}
        asyncio.run(web_provider._assist_login_page(FakeBrowser([auth_page]), account, sel, state=state2))
        self.assertEqual(auth_page.brought_to_front, 1)
        self.assertEqual(email_inp.filled, ["demo@gmail.com"])
        self.assertTrue(state2["filled_email"])
        self.assertFalse(state2["clicked_login"])

        # 4) Auth login page with already-filled email input: does NOT overwrite
        existing_inp = FakeLocator(visible=True, value="other@gmail.com")
        auth_page2 = FakePage("https://auth.openai.com/log-in", {email_sel: existing_inp})
        state3 = {"focused": False, "clicked_login": False, "filled_email": False}
        asyncio.run(web_provider._assist_login_page(FakeBrowser([auth_page2]), account, sel, state=state3))
        self.assertEqual(existing_inp.filled, [])
        self.assertEqual(existing_inp.value, "other@gmail.com")
        self.assertTrue(state3["filled_email"])

    def test_project_rename_syncs_auto_english_slug_and_preserves_custom(self):
        from backend.pipeline import storage

        client = TestClient(app_mod.app)
        # 1) Create project with Persian name -> auto-generated english_slug
        r_create = client.post("/api/projects", json={"name": "پروژه اصلی", "description": "توضیح اولیه"})
        self.assertEqual(r_create.status_code, 200, r_create.text)
        p = r_create.json()
        pid = p["id"]
        expected_initial = storage.slugify_english("پروژه اصلی", fallback=f"project_{pid}")
        self.assertEqual(p["english_slug"], expected_initial)

        # 2) Update only name -> auto-syncs english_slug since previous slug was auto-generated
        r_ren = client.put(f"/api/projects/{pid}", json={"name": "تاریخ معاصر"})
        self.assertEqual(r_ren.status_code, 200, r_ren.text)
        p2 = r_ren.json()
        expected_ren = storage.slugify_english("تاریخ معاصر", fallback=f"project_{pid}")
        self.assertEqual(p2["name"], "تاریخ معاصر")
        self.assertEqual(p2["english_slug"], expected_ren)
        self.assertNotEqual(p2["english_slug"], expected_initial)

        # 3) Explicitly set a custom english_slug -> slugified custom value saved and returned
        r_custom = client.put(f"/api/projects/{pid}", json={"english_slug": "History Channel!"})
        self.assertEqual(r_custom.status_code, 200, r_custom.text)
        p3 = r_custom.json()
        self.assertEqual(p3["english_slug"], "history_channel")

        # 4) Update only name again -> preserves custom english_slug
        r_ren2 = client.put(f"/api/projects/{pid}", json={"name": "کانال تاریخ"})
        self.assertEqual(r_ren2.status_code, 200, r_ren2.text)
        p4 = r_ren2.json()
        self.assertEqual(p4["name"], "کانال تاریخ")
        self.assertEqual(p4["english_slug"], "history_channel")

        # 5) Empty english_slug resets to slug of current name
        r_reset = client.put(f"/api/projects/{pid}", json={"english_slug": ""})
        self.assertEqual(r_reset.status_code, 200, r_reset.text)
        p5 = r_reset.json()
        self.assertEqual(p5["english_slug"], storage.slugify_english("کانال تاریخ", fallback=f"project_{pid}"))


if __name__ == "__main__":
    unittest.main()
