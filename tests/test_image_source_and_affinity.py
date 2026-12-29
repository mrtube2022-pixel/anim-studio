"""Tests for image source chat link (Feature A) and soft episode account affinity (Feature B)."""
from __future__ import annotations

import asyncio
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from fastapi.testclient import TestClient

from backend import app as app_mod
from backend import config, db
from backend.pipeline import queue as queue_mod
from backend.providers.base import ChatGPTProvider, RateLimitError


class _FakeWebProvider(ChatGPTProvider):
    name = "web"

    def __init__(self, account, settings, chat_url="", fail_rate_limit=False):
        super().__init__(account, settings)
        self._last_chat_url = ""
        self._target_chat_url = chat_url
        self._fail_rate_limit = fail_rate_limit

    async def generate_text(self, prompt: str, **kwargs) -> str:
        return ""

    async def generate_image(self, prompt: str, ref_paths: list[str], out_path: Path) -> Path:
        if self._fail_rate_limit:
            raise RateLimitError("Rate limited test", retry_after_sec=600)
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_bytes(b"\x89PNG\r\n\x1a\nfake")
        self._last_chat_url = self._target_chat_url
        return out_path


class TestImageSourceAndAffinity(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self._tmp_path = Path(self._tmp.name)
        self._orig_db_path = db.DB_PATH
        self._orig_conn = db._conn
        db.DB_PATH = self._tmp_path / "test.db"
        db._conn = None
        db.conn()  # initialize fresh schema
        db.set_settings({"provider": "web", "output_dir": str(self._tmp_path / "out")})
        self.proj_id = db.ex(
            "INSERT INTO projects(name, output_dir, created_at) VALUES(?,?,?)",
            ("Proj", str(self._tmp_path / "out"), db.now()),
        )
        self.ep1 = db.ex(
            "INSERT INTO episodes(name, created_at, folder, mode, status, project_id) VALUES(?,?,?,?,?,?)",
            ("Ep1", db.now(), str(self._tmp_path / "out" / "ep1"), "decoupage", "running", self.proj_id),
        )
        self.ep2 = db.ex(
            "INSERT INTO episodes(name, created_at, folder, mode, status, project_id) VALUES(?,?,?,?,?,?)",
            ("Ep2", db.now(), str(self._tmp_path / "out" / "ep2"), "decoupage", "running", self.proj_id),
        )
        self.acct1 = db.ex(
            "INSERT INTO accounts(kind, name, profile_dir, enabled, status, logged_in, priority) VALUES('web','AcctOne','p1',1,'ok',1,0)"
        )
        self.acct2 = db.ex(
            "INSERT INTO accounts(kind, name, profile_dir, enabled, status, logged_in, priority) VALUES('web','AcctTwo','p2',1,'ok',1,1)"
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

    def _add_plan_image_job(self, ep_id: int, num: int, status: str = "pending", account_id=None, chat_url: str = ""):
        pid = db.ex(
            "INSERT INTO plans(episode_id, number, frame_text, status) VALUES(?,?,?,?)",
            (ep_id, num, f"Scene {num}", status),
        )
        img_path = None
        if status == "done":
            f = self._tmp_path / "out" / f"ep_{ep_id}" / f"p{num}.png"
            f.parent.mkdir(parents=True, exist_ok=True)
            f.write_bytes(b"png")
            img_path = str(f)
        iid = db.ex(
            "INSERT INTO images(plan_id, idx, path, account_id, chat_url, status, updated_at) VALUES(?,1,?,?,?,?,?)",
            (pid, img_path, account_id, chat_url, status, db.now()),
        )
        jid = None
        if status == "pending":
            jid = db.ex("INSERT INTO jobs(image_id, state, created_at) VALUES(?,'queued',?)", (iid, db.now()))
        return pid, iid, jid

    def test_defaults(self):
        self.assertFalse(config.DEFAULT_SETTINGS["ui_show_image_source"])
        self.assertFalse(config.DEFAULT_SETTINGS["episode_single_account_lock"])
        s = db.get_settings()
        self.assertFalse(s["ui_show_image_source"])
        self.assertFalse(s["episode_single_account_lock"])

    def test_episode_full_includes_source_and_regen_clears_chat_url(self):
        url = "https://chatgpt.com/c/abc-123"
        _, iid, _ = self._add_plan_image_job(self.ep1, 1, status="done", account_id=self.acct1, chat_url=url)
        full = app_mod.episode_full(self.ep1)
        im = full["plans"][0]["images"][0]
        self.assertEqual(im["account_id"], self.acct1)
        self.assertEqual(im["account_name"], "AcctOne")
        self.assertEqual(im["chat_url"], url)

        # Regenerate should clear chat_url without binding errors
        queue_mod.enqueue_regenerate(iid, fix_hint="fix lighting", hint_source="user", edit_current_image=True)
        row = db.one("SELECT chat_url, regen_hint, edit_source_path FROM images WHERE id=?", (iid,))
        self.assertEqual(row["chat_url"], "")
        self.assertTrue(row["regen_hint"].startswith("USER_FIX:"))
        self.assertTrue(bool(row["edit_source_path"]))

    def test_open_chat_endpoint_validation_and_dispatch(self):
        client = TestClient(app_mod.app)
        _, iid_no_acct, _ = self._add_plan_image_job(self.ep1, 1, status="done", account_id=None, chat_url="")
        _, iid_bad_url, _ = self._add_plan_image_job(
            self.ep1, 2, status="done", account_id=self.acct1, chat_url="https://evil.example/c/1"
        )
        _, iid_legacy, _ = self._add_plan_image_job(self.ep1, 3, status="done", account_id=self.acct1, chat_url="")
        valid_url = "https://chatgpt.com/c/good-999"
        _, iid_ok, _ = self._add_plan_image_job(self.ep1, 4, status="done", account_id=self.acct2, chat_url=valid_url)

        self.assertEqual(client.post(f"/api/images/{iid_no_acct}/open_chat").status_code, 400)
        self.assertEqual(client.post(f"/api/images/{iid_bad_url}/open_chat").status_code, 400)
        self.assertEqual(client.post("/api/images/999999/open_chat").status_code, 404)

        mock_open = AsyncMock(return_value={"ok": True, "port": 9222, "url": "https://chatgpt.com/", "account_name": "AcctOne"})
        with patch("backend.providers.web_provider.open_chat_url", mock_open):
            r_legacy = client.post(f"/api/images/{iid_legacy}/open_chat")
        self.assertEqual(r_legacy.status_code, 200)
        d_legacy = r_legacy.json()
        self.assertTrue(d_legacy["ok"])
        self.assertFalse(d_legacy["exact_chat"])
        self.assertEqual(d_legacy["url"], "https://chatgpt.com/")
        self.assertEqual(d_legacy["account_name"], "AcctOne")
        mock_open.assert_awaited_once()
        self.assertEqual(mock_open.call_args.args[0]["id"], self.acct1)
        self.assertEqual(mock_open.call_args.args[2], "https://chatgpt.com/")

        mock_open2 = AsyncMock(return_value={"ok": True, "port": 9223, "url": valid_url, "account_name": "AcctTwo"})
        with patch("backend.providers.web_provider.open_chat_url", mock_open2):
            r = client.post(f"/api/images/{iid_ok}/open_chat")
        self.assertEqual(r.status_code, 200)
        data = r.json()
        self.assertTrue(data["ok"])
        self.assertTrue(data["exact_chat"])
        self.assertEqual(data["url"], valid_url)
        self.assertEqual(data["account_name"], "AcctTwo")
        mock_open2.assert_awaited_once()
        self.assertEqual(mock_open2.call_args.args[0]["id"], self.acct2)
        self.assertEqual(mock_open2.call_args.args[2], valid_url)

    def test_claim_respects_episode_affinity_and_parallelizes_across_episodes(self):
        _, _, j1_ep1 = self._add_plan_image_job(self.ep1, 1)
        _, _, j2_ep1 = self._add_plan_image_job(self.ep1, 2)
        _, _, j1_ep2 = self._add_plan_image_job(self.ep2, 1)

        runner = queue_mod.QueueRunner()
        # Simulate worker 0 already working on ep1
        runner.workers[0] = {"episode_id": self.ep1, "project_id": self.proj_id}

        # Legacy DB setting episode_account_affinity=True must NOT block concurrency!
        db.set_settings({"episode_account_affinity": True})
        # Default (episode_single_account_lock OFF): worker 1 CAN claim a second job from the same episode
        claimed_parallel = runner._claim(idx=1)
        self.assertIsNotNone(claimed_parallel)
        self.assertIn(claimed_parallel["id"], (j1_ep1, j2_ep1))

        # Reset claimed job back to queued and test episode_single_account_lock ON explicitly
        db.ex("UPDATE jobs SET state='queued' WHERE id=?", (claimed_parallel["id"],))
        db.set_settings({"episode_single_account_lock": True})

        # With lock ON, worker 1 must skip ep1's second job and claim ep2 instead
        claimed = runner._claim(idx=1)
        self.assertIsNotNone(claimed)
        self.assertEqual(claimed["id"], j1_ep2)

        # If ep2 is also active and lock is ON, even worker 0 fallback must NOT claim a 2nd concurrent job for ep1
        runner.workers[1] = {"episode_id": self.ep2, "project_id": self.proj_id}
        self.assertIsNone(runner._claim(idx=0))

    def test_process_prefers_episode_account_saves_chat_url_and_fails_over(self):
        # Ep1 previously completed plan 1 on AcctTwo (lower priority than AcctOne!)
        db.set_settings({"episode_single_account_lock": True})
        self._add_plan_image_job(self.ep1, 1, status="done", account_id=self.acct2, chat_url="https://chatgpt.com/c/old")
        _, iid2, jid2 = self._add_plan_image_job(self.ep1, 2, status="pending")
        job2 = db.one("SELECT * FROM jobs WHERE id=?", (jid2,))

        runner = queue_mod.QueueRunner()
        used_accounts: list[int] = []

        def fake_make_provider(prov_name, acct, settings):
            used_accounts.append(acct["id"])
            return _FakeWebProvider(acct, settings, chat_url=f"https://chatgpt.com/c/from-{acct['id']}")

        db.set_settings({"qa_enabled": False})
        with (
            patch.object(queue_mod.skill_loader, "get_prompt", return_value=f"Style: clean. {config.PLACEHOLDER}"),
            patch.object(queue_mod.skill_loader, "get_refs", return_value=[]),
            patch.object(queue_mod.pool, "make_provider", side_effect=fake_make_provider),
        ):
            asyncio.run(runner._process(job2, idx=0))

        self.assertEqual(used_accounts, [self.acct2], runner.log)
        row2 = db.one("SELECT status, account_id, chat_url FROM images WHERE id=?", (iid2,))
        self.assertEqual(row2["status"], "done")
        self.assertEqual(row2["account_id"], self.acct2)
        self.assertEqual(row2["chat_url"], f"https://chatgpt.com/c/from-{self.acct2}")

        # Now AcctTwo hits a rate limit -> must fail over seamlessly to AcctOne without failing the job!
        _, iid3, jid3 = self._add_plan_image_job(self.ep1, 3, status="pending")
        job3 = db.one("SELECT * FROM jobs WHERE id=?", (jid3,))
        runner._providers.clear()
        used_failover: list[int] = []

        def fake_make_failover(prov_name, acct, settings):
            used_failover.append(acct["id"])
            return _FakeWebProvider(
                acct,
                settings,
                chat_url=f"https://chatgpt.com/c/failover-{acct['id']}",
                fail_rate_limit=(acct["id"] == self.acct2),
            )

        with (
            patch.object(queue_mod.skill_loader, "get_prompt", return_value=f"Style: clean. {config.PLACEHOLDER}"),
            patch.object(queue_mod.skill_loader, "get_refs", return_value=[]),
            patch.object(queue_mod.pool, "make_provider", side_effect=fake_make_failover),
        ):
            asyncio.run(runner._process(job3, idx=0))

        self.assertEqual(used_failover, [self.acct2, self.acct1])
        row3 = db.one("SELECT status, account_id, chat_url FROM images WHERE id=?", (iid3,))
        self.assertEqual(row3["status"], "done")
        self.assertEqual(row3["account_id"], self.acct1)
        self.assertEqual(row3["chat_url"], f"https://chatgpt.com/c/failover-{self.acct1}")


if __name__ == "__main__":
    unittest.main()
