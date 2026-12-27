import asyncio
import io
import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch

from fastapi.testclient import TestClient
from PIL import Image

from backend import app as app_mod
from backend import config, db, skill_loader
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
        if db._conn is not None:
            db._conn.close()
            db._conn = None
        db.DB_PATH = self._root / "test_fb.db"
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


async def _run_op(op, fake_gen):
    class _FakeProv:
        generate_image = staticmethod(fake_gen)

    res = await op(_FakeProv())
    return res, None


if __name__ == "__main__":
    unittest.main()
