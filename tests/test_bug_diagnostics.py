import os
import tempfile
import unittest
from pathlib import Path

from fastapi.testclient import TestClient

from backend import app as app_mod
from backend import config, db, diag_log


class BugDiagnosticsTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self._root = Path(self._tmp.name)

        self._orig_db_path = db.DB_PATH
        self._orig_app_db_path = app_mod.DB_PATH
        self._orig_diag_db_path = diag_log.DB_PATH
        self._orig_app_data_dir = app_mod.DATA_DIR
        self._orig_diag_data_dir = diag_log.DATA_DIR
        self._orig_logs_dir = diag_log.LOGS_DIR
        self._orig_log_file = diag_log.LOG_FILE
        self._orig_test_mode = os.environ.get("DECOUPAGE_TEST_MODE")

        if db._conn is not None:
            db._conn.close()
            db._conn = None

        data_dir = self._root / "data"
        data_dir.mkdir(parents=True, exist_ok=True)
        test_db = data_dir / "diag_test.db"

        db.DB_PATH = test_db
        app_mod.DB_PATH = test_db
        diag_log.DB_PATH = test_db
        app_mod.DATA_DIR = data_dir
        diag_log.DATA_DIR = data_dir
        diag_log.LOGS_DIR = data_dir / "logs"
        diag_log.LOG_FILE = diag_log.LOGS_DIR / "app.log"
        diag_log.clear_log()

        os.environ["DECOUPAGE_TEST_MODE"] = "1"
        db.conn()
        out_dir = str(self._root / "output")
        db.set_settings({"output_dir": out_dir})
        db.ex("UPDATE projects SET output_dir=? WHERE id=1", (out_dir,))

        # Clean runner state
        app_mod.runner.clear_log()
        app_mod.runner.state = "idle"
        app_mod.runner.message = ""
        app_mod.runner.blocked_account_id = None
        app_mod.runner.blocked_account_name = None

    def tearDown(self):
        diag_log.clear_log()
        if db._conn is not None:
            db._conn.close()
            db._conn = None

        db.DB_PATH = self._orig_db_path
        app_mod.DB_PATH = self._orig_app_db_path
        diag_log.DB_PATH = self._orig_diag_db_path
        app_mod.DATA_DIR = self._orig_app_data_dir
        diag_log.DATA_DIR = self._orig_diag_data_dir
        diag_log.LOGS_DIR = self._orig_logs_dir
        diag_log.LOG_FILE = self._orig_log_file
        if self._orig_test_mode is None:
            os.environ.pop("DECOUPAGE_TEST_MODE", None)
        else:
            os.environ["DECOUPAGE_TEST_MODE"] = self._orig_test_mode
        self._tmp.cleanup()

    def test_secret_redaction_and_error_classification(self):
        raw = (
            "Failed call with key sk-proj-ABCDEF1234567890abcdef and "
            "AIzaSyD-1234567890abcdefghijk and Authorization: Bearer eyJhbGciOiJIUzI1NiJ9.payload "
            "at https://api.example.com/v1?api_key=superSecretVal123&ok=1"
        )
        red = diag_log.redact_secrets(raw)
        self.assertNotIn("sk-proj-ABCDEF", red)
        self.assertNotIn("AIzaSyD-1234567890", red)
        self.assertNotIn("eyJhbGciOiJIUzI1NiJ9", red)
        self.assertNotIn("superSecretVal123", red)
        self.assertIn("[REDACTED_KEY]", red)
        self.assertIn("[REDACTED]", red)

        self.assertEqual(diag_log.classify_error("Cloudflare CAPTCHA verify you are human")["code"], "bot_check")
        self.assertEqual(diag_log.classify_error("HTTP 401 Unauthorized invalid api key")["code"], "auth")
        self.assertEqual(diag_log.classify_error("429 Too Many Requests rate limit")["code"], "rate_limit")
        self.assertEqual(diag_log.classify_error("رد محتوایی توسط مدل")["code"], "policy")
        self.assertEqual(diag_log.classify_error("ref_clone_output detected")["code"], "ref_clone")
        self.assertEqual(diag_log.classify_error("upload_stalled while attaching file")["code"], "upload")
        self.assertEqual(diag_log.classify_error("Request timed out after 180s")["code"], "timeout")
        self.assertEqual(diag_log.classify_error("Connection reset by peer 502")["code"], "network")
        self.assertEqual(diag_log.classify_error("Something odd happened")["code"], "general")

    def test_screenshot_meta_parsing(self):
        m1 = diag_log.parse_screenshot_meta("web_upload_stalled_acct4_1710000123.png")
        self.assertEqual(m1["tag"], "upload_stalled")
        self.assertEqual(m1["account_id"], 4)
        self.assertTrue(bool(m1["tag_label"]))

        m2 = diag_log.parse_screenshot_meta("random_shot.png")
        self.assertEqual(m2["tag"], "other")
        self.assertIsNone(m2["account_id"])

    def test_persistent_log_read_filter_search_and_clear_windows_safe(self):
        diag_log.append_log("Normal startup message", level="INFO", source="startup", force=True)
        diag_log.append_log("Rate limit hit on acct1", level="WARN", source="queue", force=True)
        diag_log.append_log("Fatal failure with sk-proj-99999999999999999999", level="ERROR", source="web", force=True)

        all_entries = diag_log.read_log_entries(limit=50, level="all")
        self.assertEqual(len(all_entries), 3)
        self.assertNotIn("sk-proj-999999", all_entries[-1]["raw"])

        err_only = diag_log.read_log_entries(limit=50, level="error")
        self.assertEqual(len(err_only), 1)
        self.assertEqual(err_only[0]["source"], "web")

        ew = diag_log.read_log_entries(limit=50, level="errors_warnings")
        self.assertEqual(len(ew), 2)

        searched = diag_log.read_log_entries(limit=50, q="rate limit")
        self.assertEqual(len(searched), 1)
        self.assertEqual(searched[0]["level"], "WARN")

        # Clear log and verify subsequent writes still succeed
        cleared = diag_log.clear_log()
        self.assertTrue(cleared["ok"])
        self.assertEqual(diag_log.read_log_entries(limit=50), [])

        diag_log.append_log("After clear works", level="INFO", source="queue", force=True)
        after = diag_log.read_log_entries(limit=50)
        self.assertEqual(len(after), 1)
        self.assertIn("After clear works", after[0]["message"])

    def test_debug_summary_health_and_self_healing_endpoints(self):
        client = TestClient(app_mod.app)

        # Seed realistic failure data across accounts, episode, plans, images, jobs, videos
        a_bot = db.ex(
            "INSERT INTO accounts(kind,name,email,enabled,status,logged_in,fail_count,last_error) "
            "VALUES('web','BotAcct','bot@example.com',1,'bot_check',1,3,'Cloudflare CAPTCHA challenge')"
        )
        a_lim = db.ex(
            "INSERT INTO accounts(kind,name,email,enabled,status,logged_in,fail_count,cooldown_until,last_error) "
            "VALUES('web','LimAcct','lim@example.com',1,'limited',1,1,'2099-01-01T00:00:00','Rate limit reached')"
        )
        ep_id = db.ex(
            "INSERT INTO episodes(project_id,name,date_label,mode,source_text,status,folder,created_at,error,audio_align_error) "
            "VALUES(1,'اپیزود تست','1405-01-01','direct','متن','failed',?,'2026-01-01T00:00:00','خطای تست اپیزود','خطای همگام‌سازی صدا')",
            (str(self._root / "output" / "ep1"),),
        )
        plan_id = db.ex(
            "INSERT INTO plans(episode_id,number,narration,frame_text,status) VALUES(?,1,'نریشن','کادر','failed')",
            (ep_id,),
        )
        img1 = db.ex(
            "INSERT INTO images(plan_id,idx,account_id,status,error,updated_at) "
            "VALUES(?,1,?,'failed','Request timed out with sk-proj-SECRETSECRETSECRET1234','2026-01-01T00:01:00')",
            (plan_id, a_bot),
        )
        img2 = db.ex(
            "INSERT INTO images(plan_id,idx,account_id,status,error,updated_at) "
            "VALUES(?,2,?,'failed','upload_stalled','2026-01-01T00:02:00')",
            (plan_id, a_lim),
        )
        db.ex(
            "INSERT INTO jobs(image_id,state,attempts,error,created_at) VALUES(?,'failed',3,'timeout','2026-01-01T00:01:00')",
            (img1,),
        )
        db.ex(
            "INSERT INTO jobs(image_id,state,attempts,error,created_at) VALUES(?,'running',1,'','2026-01-01T00:02:00')",
            (img2,),
        )
        db.ex(
            "INSERT INTO plan_videos(plan_id,idx,source_type,provider_name,prompt,status,error,created_at) "
            "VALUES(?,1,'api','gemini','motion','failed','Video API 503','2026-01-01T00:03:00')",
            (plan_id,),
        )

        # 1. /api/health reports enriched metrics & active issue counts
        h = client.get("/api/health").json()
        self.assertTrue(h["ok"])
        self.assertEqual(h["status"], "critical")
        self.assertGreaterEqual(h["issues"]["critical"], 1)
        self.assertEqual(h["issues"]["failed_images"], 2)
        self.assertEqual(h["issues"]["failed_jobs"], 1)
        self.assertEqual(h["issues"]["stuck_jobs"], 1)
        self.assertIn("storage", h)
        self.assertIn("log", h)
        self.assertGreater(h["db"]["size_bytes"], 0)

        # 2. /api/debug/summary returns rich triage cards + secret-free compact_report
        summary = client.get("/api/debug/summary").json()
        self.assertEqual(summary["health_status"], "critical")
        self.assertEqual(len(summary["failed_images"]), 2)
        self.assertEqual(len(summary["problem_accounts"]), 2)
        self.assertEqual(len(summary["episode_issues"]), 1)
        self.assertEqual(len(summary["video_errors"]), 1)
        self.assertNotIn("sk-proj-SECRETSECRET", summary["compact_report"])
        self.assertNotIn("sk-proj-SECRETSECRET", summary["failed_images"][1]["error"])
        diag_ids = {d["id"] for d in summary["diagnostics"]}
        self.assertIn("failed_images", diag_ids)
        self.assertIn("dead_jobs", diag_ids)
        self.assertIn(f"acct_bot_{a_bot}", diag_ids)

        # 3. /api/debug/clear_failed_jobs accurately counts deleted failed & recovers stuck running jobs
        clear_res = client.post("/api/debug/clear_failed_jobs").json()
        self.assertTrue(clear_res["ok"])
        self.assertEqual(clear_res["deleted_failed"], 1)
        self.assertGreaterEqual(clear_res["recovered_stuck"], 1)
        self.assertEqual(db.one("SELECT COUNT(*) AS n FROM jobs WHERE state='failed'")["n"], 0)
        self.assertEqual(db.one("SELECT status FROM images WHERE id=?", (img2,))["status"], "pending")

        # 4. /api/debug/reset_account/{aid} resets account status & 404s on missing id
        r_ok = client.post(f"/api/debug/reset_account/{a_bot}")
        self.assertEqual(r_ok.status_code, 200)
        acct_after = db.one("SELECT status, cooldown_until, fail_count, last_error FROM accounts WHERE id=?", (a_bot,))
        self.assertEqual(acct_after["status"], "ok")
        self.assertIsNone(acct_after["cooldown_until"])
        self.assertEqual(acct_after["fail_count"], 0)
        self.assertIsNone(acct_after["last_error"])

        r_404 = client.post("/api/debug/reset_account/999999")
        self.assertEqual(r_404.status_code, 404)

        # 5. /api/debug/retry_all_failed re-enqueues remaining failed image (img2 was recovered in step 3)
        retry_res = client.post("/api/debug/retry_all_failed", json={"episode_id": ep_id}).json()
        self.assertTrue(retry_res["ok"])
        self.assertEqual(retry_res["retried"], 1)
        self.assertEqual(db.one("SELECT COUNT(*) AS n FROM images WHERE status='failed'")["n"], 0)

        # 6. /api/debug/backup_now creates backup
        bkp = client.post("/api/debug/backup_now").json()
        self.assertTrue(bkp["ok"])
        self.assertIsNotNone(bkp["latest_backup"])

        # 7. /api/debug/screenshots metadata + single delete + path traversal protection
        dbg_dir = app_mod.DATA_DIR / "debug"
        dbg_dir.mkdir(parents=True, exist_ok=True)
        shot_a = dbg_dir / "web_image_timeout_acct2_1710000100.png"
        shot_b = dbg_dir / "web_ref_clone_output_acct3_1710000200.png"
        shot_a.write_bytes(b"\x89PNG\r\n\x1a\n")
        shot_b.write_bytes(b"\x89PNG\r\n\x1a\n")

        shots = client.get("/api/debug/screenshots").json()["screenshots"]
        self.assertEqual(len(shots), 2)
        tags = {s["tag"] for s in shots}
        self.assertEqual(tags, {"image_timeout", "ref_clone_output"})

        del_one = client.delete(f"/api/debug/screenshots/{shot_a.name}")
        self.assertEqual(del_one.status_code, 200)
        self.assertFalse(shot_a.exists())
        self.assertTrue(shot_b.exists())

        # Invalid extension / missing screenshot
        self.assertEqual(client.delete("/api/debug/screenshots/not_a_png.txt").status_code, 400)
        self.assertEqual(client.delete("/api/debug/screenshots/missing.png").status_code, 404)

        # 8. /api/debug/logs & DELETE /api/debug/logs
        diag_log.append_log("API test error line", level="ERROR", source="test", force=True)
        logs_res = client.get("/api/debug/logs?level=error&q=API+test").json()
        self.assertEqual(len(logs_res["entries"]), 1)

        del_logs = client.delete("/api/debug/logs").json()
        self.assertTrue(del_logs["ok"])
        self.assertEqual(client.get("/api/debug/logs").json()["entries"], [])


if __name__ == "__main__":
    unittest.main()
