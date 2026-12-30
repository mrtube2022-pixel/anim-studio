import asyncio
import io
import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch

from fastapi.testclient import TestClient
from PIL import Image

from backend import app as app_mod
from backend import config, db, mcp_server, skill_loader
from backend.pipeline.queue import QueueRunner


def _png_bytes(color=(30, 80, 120)) -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", (64, 64), color).save(buf, "PNG")
    return buf.getvalue()


class FeedbackRegenTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self._root = Path(self._tmp.name)
        self._orig_db = db.DB_PATH
        self._orig_refs = skill_loader.REFS_DIR
        self._orig_cfg_refs = config.REFS_DIR
        self._orig_mcp_dir = mcp_server.MCP_MEMORY_DIR
        if db._conn is not None:
            db._conn.close()
            db._conn = None
        db.DB_PATH = self._root / "test_fb.db"
        mcp_server.MCP_MEMORY_DIR = self._root / "mcp_memory"
        refs = self._root / "refs"
        refs.mkdir(parents=True, exist_ok=True)
        skill_loader.REFS_DIR = refs
        config.REFS_DIR = refs
        db.conn()
        db.ex("UPDATE projects SET output_dir=? WHERE id=1", (str(self._root / "out"),))
        db.set_settings({"output_dir": str(self._root / "out"), "provider": "mock", "qa_enabled": False})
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
        self._tmp.cleanup()

    def _seed_done_image(self):
        ep_dir = self._root / "out" / "ep1"
        plan_dir = ep_dir / "Plan_01"
        plan_dir.mkdir(parents=True, exist_ok=True)
        img_path = plan_dir / "1.png"
        img_path.write_bytes(_png_bytes())
        eid = db.ex(
            "INSERT INTO episodes(project_id,name,folder,created_at,mode,status) VALUES(1,'EP1',?,?,'direct','done')",
            (str(ep_dir), db.now()),
        )
        pid = db.ex(
            "INSERT INTO plans(episode_id,number,frame_text,prompt_en,status) VALUES(?,1,'hero','A hero standing','done')",
            (eid,),
        )
        iid = db.ex(
            "INSERT INTO images(plan_id,idx,path,status,review,version,updated_at) VALUES(?,1,?,'done','pending',1,?)",
            (pid, str(img_path), db.now()),
        )
        return eid, pid, iid, img_path

    def test_reject_and_regenerate_does_not_pollute_global_rules_by_default(self):
        client = TestClient(app_mod.app)
        eid, pid, iid, img_path = self._seed_done_image()

        r = client.post(
            f"/api/images/{iid}/review",
            json={"review": "rejected", "comment": "رنگ کلاه قرمز شود", "regenerate": True},
        )
        self.assertEqual(r.status_code, 200, r.text)
        data = r.json()
        self.assertTrue(data["ok"])
        self.assertTrue(data["regenerating"])
        self.assertIsNone(data["rule_id"])

        # NO global Don't rule added by default
        self.assertEqual(db.one("SELECT COUNT(*) AS n FROM rules")["n"], 0)
        # Image archived and queued with USER_FIX prefix
        img = db.one("SELECT * FROM images WHERE id=?", (iid,))
        self.assertEqual(img["status"], "pending")
        self.assertEqual(img["regen_hint"], "USER_FIX:رنگ کلاه قرمز شود")
        self.assertFalse(img_path.exists())
        self.assertTrue((img_path.parent / "old" / "1_v1.png").exists())
        self.assertIsNotNone(db.one("SELECT id FROM jobs WHERE image_id=? AND state='queued'", (iid,)))

        # Verify QueueRunner injects mandatory USER REVISION instruction into prompt
        captured = {}

        async def fake_gen_image(prompt, ref_paths, out_path):
            captured["prompt"] = prompt
            out_path.parent.mkdir(parents=True, exist_ok=True)
            out_path.write_bytes(_png_bytes((200, 10, 10)))
            return out_path

        qr = QueueRunner()
        job = db.one("SELECT * FROM jobs WHERE image_id=?", (iid,))
        with patch.object(qr, "run_with_failover", new=lambda op, **kw: _run_op(op, fake_gen_image)):
            asyncio.run(qr._process(job, 0))
        self.assertIn("USER REVISION — MANDATORY FIXES", captured["prompt"])
        self.assertIn("رنگ کلاه قرمز شود", captured["prompt"])

    def test_reject_with_save_as_rule_opt_in_and_reset_chat_sync(self):
        client = TestClient(app_mod.app)
        eid, pid, iid, _ = self._seed_done_image()

        # Opt-in save_as_rule=True without regenerate
        r = client.post(
            f"/api/images/{iid}/review",
            json={"review": "rejected", "comment": "پس‌زمینه شلوغ نباشد", "regenerate": False, "save_as_rule": True},
        )
        self.assertEqual(r.status_code, 200)
        self.assertIsNotNone(r.json()["rule_id"])
        self.assertFalse(r.json()["regenerating"])
        self.assertEqual(db.one("SELECT COUNT(*) AS n FROM rules WHERE type='dont'")["n"], 1)
        self.assertIsNone(db.one("SELECT id FROM jobs WHERE image_id=?", (iid,)))

        # Reset chat sync clears rows for project 1
        aid = db.ex("INSERT INTO accounts(kind,name,enabled,status,logged_in) VALUES('web','W1',1,'ok',1)")
        db.ex(
            "INSERT INTO chatgpt_project_sync(account_id,project_id,chatgpt_project_url,refs_hash,supported,last_synced_at) VALUES(?,1,'https://chatgpt.com/c/abc','h1',1,?)",
            (aid, db.now()),
        )
        rr = client.post("/api/assets/reset_chat_sync?project_id=1")
        self.assertEqual(rr.status_code, 200)
        self.assertEqual(rr.json()["cleared"], 1)
        self.assertEqual(db.one("SELECT COUNT(*) AS n FROM chatgpt_project_sync WHERE project_id=1")["n"], 0)

    def _seed_multi_plan_episode(self):
        ep_dir = self._root / "out" / "ep_cont"
        eid = db.ex(
            "INSERT INTO episodes(project_id,name,folder,created_at,mode,status) VALUES(1,'EP_CONT',?,?,'direct','done')",
            (str(ep_dir), db.now()),
        )
        plans = {}
        for num, color, rev in [(1, (10, 20, 200), "approved"), (2, (20, 180, 40), "approved"), (3, (180, 40, 40), "pending")]:
            pdir = ep_dir / f"Plan_{num:02d}"
            pdir.mkdir(parents=True, exist_ok=True)
            img_path = pdir / "1.png"
            img_path.write_bytes(_png_bytes(color))
            pid = db.ex(
                "INSERT INTO plans(episode_id,number,frame_text,prompt_en,status) VALUES(?,?,?,?,'done')",
                (eid, num, f"plan {num}", f"Scene for plan {num}"),
            )
            iid = db.ex(
                "INSERT INTO images(plan_id,idx,path,status,review,version,updated_at) VALUES(?,1,?,'done',?,1,?)",
                (pid, str(img_path), rev, db.now()),
            )
            plans[num] = (pid, iid, img_path)
        return eid, plans

    def test_continuity_auto_detection_previous_plan_and_specific_plan(self):
        client = TestClient(app_mod.app)
        _, plans = self._seed_multi_plan_episode()
        _, iid1, path1 = plans[1]
        _, iid2, path2 = plans[2]
        _, iid3, _ = plans[3]

        # 1) Comment mentioning "راکورد" + "پلان قبل" on Plan 3 -> resolves Plan 2's image
        r = client.post(
            f"/api/images/{iid3}/review",
            json={
                "review": "rejected",
                "comment": "راکورد لباس با پلان قبل حفظ بشه",
                "regenerate": True,
                "edit_current_image": True,
            },
        )
        self.assertEqual(r.status_code, 200, r.text)
        self.assertTrue(r.json()["continuity_ref_used"])
        img3 = db.one("SELECT * FROM images WHERE id=?", (iid3,))
        self.assertEqual(img3["continuity_ref_path"], str(path2))
        self.assertTrue(Path(img3["edit_source_path"]).is_file())

        # Process job and verify QueueRunner passes continuity_ref_path in override & clears it after done
        captured = {}

        async def fake_gen(prompt, ref_paths, out_path):
            captured["prompt"] = prompt
            out_path.parent.mkdir(parents=True, exist_ok=True)
            out_path.write_bytes(_png_bytes((90, 90, 90)))
            return out_path

        qr = QueueRunner()
        job = db.one("SELECT * FROM jobs WHERE image_id=?", (iid3,))

        async def capture_failover(op, **kw):
            captured["override"] = kw.get("settings_override") or {}
            return await _run_op(op, fake_gen)

        with patch.object(qr, "run_with_failover", new=capture_failover):
            asyncio.run(qr._process(job, 0))

        self.assertEqual(captured["override"].get("continuity_ref_path"), str(path2))
        self.assertIn("continuity (raccord)", captured["prompt"].lower())
        img3_after = db.one("SELECT * FROM images WHERE id=?", (iid3,))
        self.assertEqual(img3_after["continuity_ref_path"], "")

        # 2) Specific plan number in Persian digits ("راکورد نور با پلان ۱ حفظ شود") -> resolves Plan 1
        r2 = client.post(
            f"/api/images/{iid3}/review",
            json={
                "review": "rejected",
                "comment": "راکورد نور با پلان ۱ حفظ شود",
                "regenerate": True,
                "edit_current_image": True,
            },
        )
        self.assertEqual(r2.status_code, 200)
        self.assertTrue(r2.json()["continuity_ref_used"])
        self.assertEqual(db.one("SELECT continuity_ref_path FROM images WHERE id=?", (iid3,))["continuity_ref_path"], str(path1))

    def test_explicit_continuity_image_id_and_no_bloat_for_normal_gen(self):
        client = TestClient(app_mod.app)
        _, plans = self._seed_multi_plan_episode()
        _, iid1, path1 = plans[1]
        _, iid3, _ = plans[3]

        # Explicit continuity_image_id without raccord keywords in comment
        r = client.post(
            f"/api/images/{iid3}/review",
            json={
                "review": "rejected",
                "comment": "رنگ پیراهن آبی شود",
                "regenerate": True,
                "edit_current_image": True,
                "continuity_image_id": iid1,
            },
        )
        self.assertEqual(r.status_code, 200)
        self.assertTrue(r.json()["continuity_ref_used"])
        self.assertEqual(
            db.one("SELECT continuity_ref_path FROM images WHERE id=?", (iid3,))["continuity_ref_path"],
            str(path1),
        )

        # Normal first-pass generation has NO USER REVISION / raccord bloat
        eid = db.ex(
            "INSERT INTO episodes(project_id,name,folder,created_at,mode,status) VALUES(1,'EP_CLEAN',?,?,'direct','running')",
            (str(self._root / "out" / "ep_clean"), db.now()),
        )
        pid = db.ex(
            "INSERT INTO plans(episode_id,number,frame_text,prompt_en,status) VALUES(?,1,'clean','A clean mountain sunrise','pending')",
            (eid,),
        )
        iid = db.ex("INSERT INTO images(plan_id,idx,status,version,updated_at) VALUES(?,1,'pending',1,?)", (pid, db.now()))
        jid = db.ex("INSERT INTO jobs(image_id,created_at) VALUES(?,?)", (iid, db.now()))
        captured = {}

        async def fake_gen(prompt, ref_paths, out_path):
            captured["prompt"] = prompt
            out_path.parent.mkdir(parents=True, exist_ok=True)
            out_path.write_bytes(_png_bytes((50, 50, 50)))
            return out_path

        qr = QueueRunner()
        job = db.one("SELECT * FROM jobs WHERE id=?", (jid,))

        async def capture_failover(op, **kw):
            captured["override"] = kw.get("settings_override") or {}
            return await _run_op(op, fake_gen)

        with patch.object(qr, "run_with_failover", new=capture_failover):
            asyncio.run(qr._process(job, 0))

        self.assertEqual(captured["override"].get("continuity_ref_path"), "")
        self.assertEqual(captured["override"].get("edit_source_path"), "")
        self.assertNotIn("USER REVISION", captured["prompt"])
        self.assertNotIn("raccord", captured["prompt"].lower())

    def test_plan_number_without_raccord_keyword_and_explicit_ref_empty_comment(self):
        client = TestClient(app_mod.app)
        _, plans = self._seed_multi_plan_episode()
        _, iid1, path1 = plans[1]
        _, iid2, path2 = plans[2]
        _, iid3, _ = plans[3]

        # 1) Mentions another plan number without saying "راکورد" -> still resolves Plan 1
        r1 = client.post(
            f"/api/images/{iid3}/review",
            json={
                "review": "rejected",
                "comment": "لباسش شبیه پلان ۱ بشه",
                "regenerate": True,
                "edit_current_image": True,
            },
        )
        self.assertEqual(r1.status_code, 200, r1.text)
        self.assertTrue(r1.json()["continuity_ref_used"])
        self.assertEqual(
            db.one("SELECT continuity_ref_path FROM images WHERE id=?", (iid3,))["continuity_ref_path"],
            str(path1),
        )

        # 2) Explicit continuity_image_id with empty comment -> sets default continuity USER_FIX hint
        r2 = client.post(
            f"/api/images/{iid2}/review",
            json={
                "review": "rejected",
                "comment": "",
                "regenerate": True,
                "edit_current_image": True,
                "continuity_image_id": iid1,
            },
        )
        self.assertEqual(r2.status_code, 200, r2.text)
        self.assertTrue(r2.json()["continuity_ref_used"])
        img2 = db.one("SELECT * FROM images WHERE id=?", (iid2,))
        self.assertEqual(img2["continuity_ref_path"], str(path1))
        self.assertTrue(img2["regen_hint"].startswith("USER_FIX:"))
        self.assertIn("continuity", img2["regen_hint"].lower())

    def test_providers_continuity_ref_ordering_and_headers(self):
        import base64
        from types import SimpleNamespace
        from backend.providers.api_provider import OpenAIAPIProvider
        from backend.providers.gemini_provider import GeminiAPIProvider
        from backend.providers.web_provider import WebProvider

        edit_p = self._root / "edit_draft.png"
        cont_p = self._root / "cont_shot.png"
        base_p = self._root / "base_ref.png"
        edit_p.write_bytes(_png_bytes((220, 30, 30)))
        cont_p.write_bytes(_png_bytes((30, 220, 30)))
        base_p.write_bytes(_png_bytes((30, 30, 220)))
        png_b64 = base64.b64encode(_png_bytes((120, 120, 120))).decode("ascii")

        # --- 1) OpenAIAPIProvider: edit + continuity + base_ref ---
        api_prov = OpenAIAPIProvider(
            {"api_key": "sk-test"},
            {"edit_source_path": str(edit_p), "continuity_ref_path": str(cont_p), "crop_16_9": False},
        )
        api_captured = {}

        async def fake_edit(**kw):
            api_captured["names"] = [Path(f.name).name for f in kw["image"]]
            api_captured["prompt"] = kw["prompt"]
            return SimpleNamespace(data=[SimpleNamespace(b64_json=png_b64)])

        api_prov.client = SimpleNamespace(images=SimpleNamespace(edit=fake_edit))
        out_api = self._root / "out_api.png"
        asyncio.run(api_prov.generate_image("Base scene prompt", [str(base_p)], out_api))
        self.assertEqual(api_captured["names"], ["edit_draft.png", "cont_shot.png", "base_ref.png"])
        self.assertIn("[EDIT TARGET: Image 1", api_captured["prompt"])
        self.assertIn("CONTINUITY REF: Image 2", api_captured["prompt"])

        # Deduplication when continuity_ref_path == edit_source_path
        api_prov_dup = OpenAIAPIProvider(
            {"api_key": "sk-test"},
            {"edit_source_path": str(edit_p), "continuity_ref_path": str(edit_p), "crop_16_9": False},
        )
        api_prov_dup.client = SimpleNamespace(images=SimpleNamespace(edit=fake_edit))
        asyncio.run(api_prov_dup.generate_image("Base scene prompt", [str(base_p)], out_api))
        self.assertEqual(api_captured["names"], ["edit_draft.png", "base_ref.png"])
        self.assertNotIn("CONTINUITY REF:", api_captured["prompt"])

        # --- 2) GeminiAPIProvider: edit + continuity + base_ref ---
        gem_prov = object.__new__(GeminiAPIProvider)
        gem_prov.account = {"api_key": "gem-test"}
        gem_prov.settings = {
            "edit_source_path": str(edit_p),
            "continuity_ref_path": str(cont_p),
            "crop_16_9": False,
        }
        gem_captured = {}

        def fake_create(**kw):
            gem_captured["input"] = kw["input"]
            return SimpleNamespace(output_image=SimpleNamespace(data=png_b64))

        gem_prov.client = SimpleNamespace(interactions=SimpleNamespace(create=fake_create))
        out_gem = self._root / "out_gem.png"
        asyncio.run(gem_prov.generate_image("Base scene prompt", [str(base_p)], out_gem))
        parts = gem_captured["input"]
        self.assertEqual(len(parts), 4)  # 3 images + 1 text
        self.assertEqual(parts[0]["data"], base64.b64encode(edit_p.read_bytes()).decode("ascii"))
        self.assertEqual(parts[1]["data"], base64.b64encode(cont_p.read_bytes()).decode("ascii"))
        self.assertEqual(parts[2]["data"], base64.b64encode(base_p.read_bytes()).decode("ascii"))
        self.assertIn("[EDIT TARGET: Image 1", parts[3]["text"])
        self.assertIn("CONTINUITY REF: Image 2", parts[3]["text"])

        # --- 3) WebProvider: edit + continuity + base_ref (one-off uploads prepended, no mention bloat) ---
        web_prov = WebProvider(
            {"id": 1, "name": "W1", "kind": "web"},
            {
                "edit_source_path": str(edit_p),
                "continuity_ref_path": str(cont_p),
                "web_reuse_refs_in_chat": False,
                "crop_16_9": False,
            },
        )
        web_captured = {}

        class _FakeLock:
            async def __aenter__(self):
                return None

            async def __aexit__(self, *a):
                return False

        class _FakeLoc:
            async def count(self):
                return 0

        class _FakePage:
            url = "https://chatgpt.com/c/test-123"

            def locator(self, _sel):
                return _FakeLoc()

            async def wait_for_timeout(self, _ms):
                pass

            async def close(self):
                pass

        async def fake_send(_page, prompt_txt, files=None):
            web_captured["prompt"] = prompt_txt
            web_captured["files"] = [Path(f).name for f in (files or [])]

        async def fake_find(_page, **_kw):
            return {"src": "https://img/1.png"}

        async def fake_fetch(_page, _src):
            return _png_bytes((150, 150, 150))

        web_prov._lock = lambda: _FakeLock()
        web_prov._new_chat = AsyncMock(return_value=_FakePage())
        web_prov._send = fake_send
        web_prov._check_blockers = AsyncMock()
        web_prov._find_generated_image = fake_find
        web_prov._fetch = fake_fetch

        out_web = self._root / "out_web.png"
        # Speed up stable_since wait by patching time.time
        t_calls = iter([100.0, 100.0, 100.0, 100.0, 110.0, 110.0, 110.0])
        with patch("backend.providers.web_provider.time.time", side_effect=lambda: next(t_calls, 120.0)):
            asyncio.run(web_prov.generate_image("Base scene prompt", [str(base_p)], out_web))

        self.assertEqual(web_captured["files"], ["edit_draft.png", "cont_shot.png", "base_ref.png"])
        self.assertIn("EDIT TARGET: The directly attached draft (edit_draft.png)", web_captured["prompt"])
        self.assertIn("CONTINUITY REF: The directly attached reference shot (cont_shot.png)", web_captured["prompt"])
        self.assertEqual(web_prov._last_chat_url, "https://chatgpt.com/c/test-123")


async def _run_op(op, fake_gen):
    class _FakeProv:
        generate_image = staticmethod(fake_gen)

    res = await op(_FakeProv())
    return res, None


if __name__ == "__main__":
    unittest.main()
