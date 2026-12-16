import json
import sqlite3
import tempfile
import types
import unittest
import xml.etree.ElementTree as ET
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

from fastapi.testclient import TestClient

from backend import app as app_mod
from backend import config, db
from backend.pipeline import premiere as prem_mod
from backend.pipeline import video_gen


def _make_valid_png(path: Path) -> None:
    from PIL import Image

    path.parent.mkdir(parents=True, exist_ok=True)
    Image.new("RGB", (64, 36), (12, 120, 180)).save(path)


class Stage5VideoTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self._tmp_root = Path(self._tmp.name)
        self._orig_db_path = db.DB_PATH
        self._orig_conn = db._conn
        self._orig_profiles_dir = config.PROFILES_DIR
        if db._conn is not None:
            db._conn.close()
            db._conn = None
        db.DB_PATH = self._tmp_root / "test_stage5.db"
        config.PROFILES_DIR = self._tmp_root / "profiles"
        config.PROFILES_DIR.mkdir(parents=True, exist_ok=True)
        db.conn()
        db.set_settings({"output_dir": str(self._tmp_root / "output")})
        db.ex("UPDATE projects SET output_dir=? WHERE id=1", (str(self._tmp_root / "output"),))
        # Isolate Premiere CEP bridge global state
        with prem_mod._BRIDGE_LOCK:
            prem_mod._PENDING_JOBS.clear()
            prem_mod._LAST_JOB = None
            prem_mod._LAST_HEARTBEAT = 0.0
            prem_mod._LAST_PROJECT = ""
            prem_mod._LAST_RESULT = None

    def tearDown(self):
        if db._conn is not None:
            db._conn.close()
            db._conn = None
        db.DB_PATH = self._orig_db_path
        config.PROFILES_DIR = self._orig_profiles_dir
        self._tmp.cleanup()

    def _create_episode_with_plan(self) -> tuple[int, int, int, Path]:
        ep_dir = self._tmp_root / "output" / "1405-09-25 - EpTest"
        p1_dir = ep_dir / "Plan_01"
        img_path = p1_dir / "1.png"
        _make_valid_png(img_path)

        eid = db.ex(
            "INSERT INTO episodes(project_id,name,created_at,date_label,folder,mode,status) "
            "VALUES(1,'EpTest',?,'1405-09-25',?,'direct','done')",
            (db.now(), str(ep_dir)),
        )
        pid = db.ex(
            "INSERT INTO plans(episode_id,number,start_sec,end_sec,narration,mood,frame_text,prompt_en,status) "
            "VALUES(?,1,0.0,4.0,'نریشن پلان اول','شاد','کاراکتر در پارک','A cheerful character in a sunny park','done')",
            (eid,),
        )
        iid = db.ex(
            "INSERT INTO images(plan_id,idx,path,status,review,version,updated_at) "
            "VALUES(?,1,?,'done','approved',1,?)",
            (pid, str(img_path), db.now()),
        )
        return eid, pid, iid, ep_dir

    def test_plan_videos_schema_migration_and_crash_recovery(self):
        # Simulate a legacy DB created before plan_videos existed
        if db._conn is not None:
            db._conn.close()
            db._conn = None
        legacy_db = self._tmp_root / "legacy.db"
        raw_conn = sqlite3.connect(legacy_db)
        raw_conn.executescript(
            """
            CREATE TABLE projects (id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT NOT NULL, description TEXT NOT NULL DEFAULT '', output_dir TEXT NOT NULL, images_per_plan INTEGER NOT NULL DEFAULT 2, crop_16_9 INTEGER NOT NULL DEFAULT 1, words_per_sec REAL NOT NULL DEFAULT 2.5, allowed_accounts TEXT NOT NULL DEFAULT '[]', created_at TEXT NOT NULL);
            CREATE TABLE settings (key TEXT PRIMARY KEY, value TEXT NOT NULL);
            CREATE TABLE accounts (id INTEGER PRIMARY KEY AUTOINCREMENT, kind TEXT NOT NULL CHECK(kind IN ('web','api','gemini')), name TEXT NOT NULL, profile_dir TEXT, api_key TEXT, enabled INTEGER NOT NULL DEFAULT 1, status TEXT NOT NULL DEFAULT 'ok', cooldown_until TEXT, priority INTEGER NOT NULL DEFAULT 0, last_error TEXT);
            CREATE TABLE assets (id INTEGER PRIMARY KEY AUTOINCREMENT, kind TEXT NOT NULL, slot INTEGER, title TEXT, path_or_text TEXT NOT NULL, active INTEGER NOT NULL DEFAULT 1, created_at TEXT);
            CREATE TABLE episodes (id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT NOT NULL, created_at TEXT NOT NULL, date_label TEXT, folder TEXT, mode TEXT NOT NULL, source_text TEXT, status TEXT NOT NULL DEFAULT 'draft', error TEXT);
            CREATE TABLE plans (id INTEGER PRIMARY KEY AUTOINCREMENT, episode_id INTEGER NOT NULL, number INTEGER NOT NULL, start_sec REAL, end_sec REAL, narration TEXT, mood TEXT, frame_text TEXT NOT NULL, status TEXT NOT NULL DEFAULT 'pending');
            CREATE TABLE images (id INTEGER PRIMARY KEY AUTOINCREMENT, plan_id INTEGER NOT NULL, idx INTEGER NOT NULL, path TEXT, account_id INTEGER, version INTEGER NOT NULL DEFAULT 1, status TEXT NOT NULL DEFAULT 'pending', review TEXT NOT NULL DEFAULT 'pending', comment TEXT, error TEXT, updated_at TEXT);
            CREATE TABLE rules (id INTEGER PRIMARY KEY AUTOINCREMENT, type TEXT NOT NULL, scope TEXT NOT NULL DEFAULT 'both', text TEXT NOT NULL, weight INTEGER NOT NULL DEFAULT 1, source_image_id INTEGER, enabled INTEGER NOT NULL DEFAULT 1, created_at TEXT);
            CREATE TABLE jobs (id INTEGER PRIMARY KEY AUTOINCREMENT, image_id INTEGER NOT NULL, attempts INTEGER NOT NULL DEFAULT 0, state TEXT NOT NULL DEFAULT 'queued', error TEXT, created_at TEXT);
            CREATE TABLE episode_samples (id INTEGER PRIMARY KEY AUTOINCREMENT, project_id INTEGER NOT NULL DEFAULT 1, title TEXT NOT NULL DEFAULT '', narration_text TEXT NOT NULL DEFAULT '', decoupage_text TEXT NOT NULL DEFAULT '', enabled INTEGER NOT NULL DEFAULT 1, source_episode_id INTEGER, created_at TEXT NOT NULL);
            CREATE TABLE sample_images (id INTEGER PRIMARY KEY AUTOINCREMENT, sample_id INTEGER NOT NULL, path TEXT NOT NULL, caption TEXT NOT NULL DEFAULT '', plan_number INTEGER, created_at TEXT NOT NULL);
            """
        )
        raw_conn.commit()
        raw_conn.close()

        db.DB_PATH = legacy_db
        c = db.conn()
        cols = {r[1] for r in c.execute("PRAGMA table_info(plan_videos)")}
        self.assertTrue({"id", "plan_id", "idx", "source_image_id", "source_type", "provider_name", "prompt", "path", "status", "selected", "duration_sec", "error", "created_at", "updated_at"}.issubset(cols))

        # Crash recovery marks running plan_videos as failed
        eid = db.ex("INSERT INTO episodes(project_id,name,created_at,mode,status) VALUES(1,'ep',?,'direct','done')", (db.now(),))
        pid = db.ex("INSERT INTO plans(episode_id,number,frame_text,status) VALUES(?,1,'scene','done')", (eid,))
        vid = db.ex("INSERT INTO plan_videos(plan_id,idx,status,created_at) VALUES(?,1,'running',?)", (pid, db.now()))
        db._conn.close()
        db._conn = None
        db.conn()
        row = db.one("SELECT status, error FROM plan_videos WHERE id=?", (vid,))
        self.assertEqual(row["status"], "failed")
        self.assertTrue(bool(row["error"]))

    def test_settings_key_masking_non_wipe_and_validation(self):
        client = TestClient(app_mod.app)

        r0 = client.get("/api/settings")
        self.assertEqual(r0.status_code, 200)
        s0 = r0.json()
        self.assertEqual(s0["video_api_key"], "")
        self.assertFalse(s0["video_api_key_set"])
        self.assertIsNone(s0["video_api_key_hint"])
        self.assertEqual(s0["video_api_provider"], "gemini")

        # Save secret key + clamp duration
        r1 = client.put("/api/settings", json={
            "video_api_key": "AIzaSecretVideoKey1234567890",
            "video_duration_sec": 99,
            "video_resolution": "1080p",
            "video_aspect_ratio": "9:16",
        })
        self.assertEqual(r1.status_code, 200, r1.text)
        s1 = r1.json()
        self.assertEqual(s1["video_api_key"], "")
        self.assertTrue(s1["video_api_key_set"])
        self.assertEqual(s1["video_api_key_hint"], "…7890")
        self.assertEqual(s1["video_duration_sec"], 15)
        self.assertEqual(db.get_setting("video_api_key"), "AIzaSecretVideoKey1234567890")

        # Empty string, None, or hint does NOT wipe key
        for val in ("", None, "…7890"):
            rw = client.put("/api/settings", json={"video_api_key": val, "video_duration_sec": 1})
            self.assertEqual(rw.status_code, 200)
            self.assertTrue(rw.json()["video_api_key_set"])
            self.assertEqual(rw.json()["video_duration_sec"], 3)
            self.assertEqual(db.get_setting("video_api_key"), "AIzaSecretVideoKey1234567890")

        # Explicit clear_video_api_key clears it and is not stored in settings table
        rc = client.put("/api/settings", json={"clear_video_api_key": True})
        self.assertEqual(rc.status_code, 200)
        self.assertFalse(rc.json()["video_api_key_set"])
        self.assertIsNone(rc.json()["video_api_key_hint"])
        self.assertEqual(db.get_setting("video_api_key"), "")
        self.assertNotIn("clear_video_api_key", db.get_settings())

        # Invalid URL in video_web_sites rejected
        rbad = client.put("/api/settings", json={
            "video_web_sites": [{"id": "bad", "name": "Bad", "url": "javascript:alert(1)"}]
        })
        self.assertEqual(rbad.status_code, 400)

        # Non-numeric video_duration_sec returns 400 instead of unhandled ValueError (500)
        rbad_dur = client.put("/api/settings", json={"video_duration_sec": "abc"})
        self.assertEqual(rbad_dur.status_code, 400)

    def test_mock_and_gemini_video_generation_and_redaction(self):
        client = TestClient(app_mod.app)
        eid, pid, iid, ep_dir = self._create_episode_with_plan()

        # 1. Mock provider generation
        client.put("/api/settings", json={"video_api_provider": "mock", "video_duration_sec": 6})
        r_mock = client.post(f"/api/plans/{pid}/videos/generate", json={})
        self.assertEqual(r_mock.status_code, 200, r_mock.text)
        data1 = r_mock.json()
        v1 = data1["video"]
        self.assertEqual(v1["idx"], 1)
        self.assertEqual(v1["source_type"], "api")
        self.assertEqual(v1["provider_name"], "mock")
        self.assertEqual(v1["status"], "done")
        self.assertEqual(v1["selected"], 1)
        self.assertTrue(v1["url"].startswith(f"/api/videos/{v1['id']}/file"))
        p1_file = ep_dir / "Plan_01" / "video_1.mp4"
        self.assertTrue(p1_file.is_file())
        self.assertIn(b"ftypisom", p1_file.read_bytes())

        # 2. Gemini Omni mocked client (using gemini account key fallback when video_api_key is blank)
        acct_key = "AIzaGeminiFallbackSecretKey9999999999"
        db.ex("INSERT INTO accounts(kind,name,api_key,enabled) VALUES('gemini','Gem1',?,1)", (acct_key,))
        client.put("/api/settings", json={"video_api_provider": "gemini", "clear_video_api_key": True})

        uploaded_obj = types.SimpleNamespace(name="files/abc123", uri="https://generativelanguage.googleapis.com/files/abc123", mime_type="image/png", state=types.SimpleNamespace(name="PROCESSING"))
        active_obj = types.SimpleNamespace(name="files/abc123", uri="https://generativelanguage.googleapis.com/files/abc123", mime_type="image/png", state=types.SimpleNamespace(name="ACTIVE"))
        fake_client = MagicMock()
        fake_client.files.upload.return_value = uploaded_obj
        fake_client.files.get.side_effect = [uploaded_obj, active_obj]
        fake_client.interactions.create.return_value = types.SimpleNamespace(
            id="inter_1",
            output_video=types.SimpleNamespace(uri="https://generativelanguage.googleapis.com/files/vid_out_1", data=None),
        )
        fake_client.files.download.return_value = b"\x00\x00\x00\x18ftypisomGEMINI_VIDEO_BYTES"

        with patch("google.genai.Client", return_value=fake_client) as mock_cls, \
             patch("backend.pipeline.video_gen.time.sleep", return_value=None):
            r_gem = client.post(f"/api/plans/{pid}/videos/generate", json={"prompt": "Animate smooth camera pan"})
            self.assertEqual(r_gem.status_code, 200, r_gem.text)
            mock_cls.assert_called_once()
            self.assertEqual(mock_cls.call_args.kwargs["api_key"], acct_key)

        v2 = r_gem.json()["video"]
        self.assertEqual(v2["idx"], 2)
        self.assertEqual(v2["provider_name"], "gemini")
        self.assertEqual(v2["selected"], 1)
        self.assertTrue((ep_dir / "Plan_01" / "video_2.mp4").is_file())
        # Sibling v1 was unselected
        self.assertEqual(db.one("SELECT selected FROM plan_videos WHERE id=?", (v1["id"],))["selected"], 0)

        # 3. Secret redaction on Gemini failure
        leaky_msg = (
            f"Request failed with {acct_key} and AIzaAnotherGoogleKey1234567890123456 "
            f"and AQ.AbCdEfGhIjKlMnOpQrStUvWxYz "
            f"Bearer super_secret_token https://example.com/v?key=secret123&signature=sig456"
        )
        fake_client_err = MagicMock()
        fake_client_err.files.upload.side_effect = RuntimeError(leaky_msg)
        with patch("google.genai.Client", return_value=fake_client_err):
            r_fail = client.post(f"/api/plans/{pid}/videos/generate", json={})
            self.assertEqual(r_fail.status_code, 400)
            detail = r_fail.json()["detail"]
            self.assertNotIn(acct_key, detail)
            self.assertNotIn("AIzaAnotherGoogleKey", detail)
            self.assertNotIn("AQ.AbCdEfGh", detail)
            self.assertNotIn("super_secret_token", detail)
            self.assertNotIn("secret123", detail)
            self.assertNotIn("sig456", detail)
            failed_row = db.one("SELECT error FROM plan_videos WHERE plan_id=? AND status='failed' ORDER BY id DESC LIMIT 1", (pid,))
            self.assertIsNotNone(failed_row)
            self.assertNotIn(acct_key, failed_row["error"])
            self.assertNotIn("secret123", failed_row["error"])

    def test_manual_upload_select_serve_reveal_and_delete_to_old(self):
        client = TestClient(app_mod.app)
        eid, pid, iid, ep_dir = self._create_episode_with_plan()

        # Upload first clip
        r_up1 = client.post(
            f"/api/plans/{pid}/videos/upload",
            data={"provider_name": "Google Flow", "prompt": "Flow prompt"},
            files={"file": ("flow_clip.mp4", b"\x00\x00\x00\x18ftypisomFLOW1", "video/mp4")},
        )
        self.assertEqual(r_up1.status_code, 200, r_up1.text)
        v1 = r_up1.json()["video"]
        self.assertEqual(v1["idx"], 1)
        self.assertEqual(v1["selected"], 1)
        self.assertEqual(v1["source_type"], "manual")
        self.assertEqual(v1["provider_name"], "Google Flow")
        v1_path = ep_dir / "Plan_01" / "video_1.mp4"
        self.assertTrue(v1_path.is_file())

        # Upload second clip (.webm)
        r_up2 = client.post(
            f"/api/plans/{pid}/videos/upload",
            data={"provider_name": "Seedance"},
            files={"file": ("seedance.webm", b"\x1a\x45\xdf\xa3WEBM2", "video/webm")},
        )
        self.assertEqual(r_up2.status_code, 200, r_up2.text)
        v2 = r_up2.json()["video"]
        self.assertEqual(v2["idx"], 2)
        self.assertEqual(v2["selected"], 1)
        v2_path = ep_dir / "Plan_01" / "video_2.webm"
        self.assertTrue(v2_path.is_file())

        # Reject invalid extension
        r_bad = client.post(
            f"/api/plans/{pid}/videos/upload",
            files={"file": ("notes.txt", b"hello", "text/plain")},
        )
        self.assertEqual(r_bad.status_code, 400)

        # Serve file
        r_file = client.get(f"/api/videos/{v1['id']}/file")
        self.assertEqual(r_file.status_code, 200)
        self.assertEqual(r_file.headers["content-type"], "video/mp4")
        self.assertIn(b"FLOW1", r_file.content)

        # Select v1
        r_sel = client.post(f"/api/videos/{v1['id']}/select")
        self.assertEqual(r_sel.status_code, 200)
        vids = r_sel.json()["plans"][0]["videos"]
        self.assertEqual(vids[0]["id"], v1["id"])
        self.assertEqual(vids[0]["selected"], 1)

        # Reveal video & image
        with patch("subprocess.Popen") as mock_popen:
            rv = client.post(f"/api/videos/{v1['id']}/reveal")
            ri = client.post(f"/api/images/{iid}/reveal")
            self.assertEqual(rv.status_code, 200)
            self.assertEqual(ri.status_code, 200)
            self.assertEqual(mock_popen.call_count, 2)

        # Delete v1 -> moved to Plan_01/old/ and v2 promoted to selected=1
        r_del = client.delete(f"/api/videos/{v1['id']}")
        self.assertEqual(r_del.status_code, 200)
        self.assertFalse(v1_path.exists())
        old_files = list((ep_dir / "Plan_01" / "old").glob("video_1_*.mp4"))
        self.assertEqual(len(old_files), 1)
        rem_vids = r_del.json()["plans"][0]["videos"]
        self.assertEqual(len(rem_vids), 1)
        self.assertEqual(rem_vids[0]["id"], v2["id"])
        self.assertEqual(rem_vids[0]["selected"], 1)

    def test_open_video_site_cold_warm_and_deleted_account_fallback(self):
        client = TestClient(app_mod.app)

        # Point video_web_account_id to a non-existent/deleted account
        client.put("/api/settings", json={"video_web_account_id": 99999})

        # 1. Cold start: _cdp_alive=False -> ensure_browser_running launches with open_url, no /json/new
        with patch("backend.providers.web_provider._cdp_alive", new=AsyncMock(return_value=False)), \
             patch("backend.providers.web_provider.ensure_browser_running", new=AsyncMock(return_value=9721)) as mock_ensure, \
             patch("httpx.AsyncClient.put", new=AsyncMock()) as mock_put:
            r_cold = client.post("/api/system/video/open_site", json={"site_id": "seedance"})
            self.assertEqual(r_cold.status_code, 200, r_cold.text)
            body = r_cold.json()
            self.assertEqual(body["url"], "https://dreamina.capcut.com/")
            self.assertEqual(body["port"], 9721)
            self.assertEqual(body["profile_name"], "Video Studio")
            mock_ensure.assert_awaited_once()
            self.assertEqual(mock_ensure.call_args.kwargs["open_url"], "https://dreamina.capcut.com/")
            mock_put.assert_not_awaited()

        # 2. Warm start: _cdp_alive=True BEFORE ensure_browser_running -> opens tab via /json/new
        mock_resp = MagicMock(status_code=200)
        with patch("backend.providers.web_provider._cdp_alive", new=AsyncMock(return_value=True)), \
             patch("backend.providers.web_provider.ensure_browser_running", new=AsyncMock(return_value=9721)), \
             patch("httpx.AsyncClient.put", new=AsyncMock(return_value=mock_resp)) as mock_put:
            r_warm = client.post("/api/system/video/open_site", json={"url": "https://example.com/studio"})
            self.assertEqual(r_warm.status_code, 200, r_warm.text)
            self.assertEqual(r_warm.json()["url"], "https://example.com/studio")
            mock_put.assert_awaited_once()
            self.assertIn("http://127.0.0.1:9721/json/new?https%3A%2F%2Fexample.com%2Fstudio", mock_put.call_args.args[0])

        # 3. Invalid custom URL rejected
        r_inv = client.post("/api/system/video/open_site", json={"url": "ftp://bad.example.com"})
        self.assertEqual(r_inv.status_code, 400)

    def test_episode_rename_syncs_video_and_audio_paths(self):
        client = TestClient(app_mod.app)
        eid, pid, iid, ep_dir = self._create_episode_with_plan()
        aud_path = ep_dir / "narration.wav"
        aud_path.write_bytes(b"RIFF0000WAVEfmt ")
        db.ex("UPDATE episodes SET audio_path=? WHERE id=?", (str(aud_path), eid))

        client.put("/api/settings", json={"video_api_provider": "mock"})
        r_gen = client.post(f"/api/plans/{pid}/videos/generate", json={})
        self.assertEqual(r_gen.status_code, 200)
        vid = r_gen.json()["video"]["id"]

        r_ren = client.put(f"/api/episodes/{eid}", json={"name": "EpRenamed"})
        self.assertEqual(r_ren.status_code, 200, r_ren.text)
        ep_new = r_ren.json()
        new_folder = ep_new["folder"]
        self.assertIn("EpRenamed", new_folder)

        vid_row = db.one("SELECT path FROM plan_videos WHERE id=?", (vid,))
        ep_row = db.one("SELECT audio_path FROM episodes WHERE id=?", (eid,))
        self.assertTrue(vid_row["path"].startswith(new_folder))
        self.assertTrue(Path(vid_row["path"]).is_file())
        self.assertTrue(ep_row["audio_path"].startswith(new_folder))
        self.assertTrue(Path(ep_row["audio_path"]).is_file())

    def test_premiere_integration_and_stage4_non_blocking(self):
        client = TestClient(app_mod.app)
        eid, pid, iid, ep_dir = self._create_episode_with_plan()

        # Upload a video clip for Plan 1
        r_up = client.post(
            f"/api/plans/{pid}/videos/upload",
            files={"file": ("clip.mp4", b"\x00\x00\x00\x18ftypisomCLIP1", "video/mp4")},
        )
        self.assertEqual(r_up.status_code, 200)
        vid = r_up.json()["video"]["id"]

        # 1. Stage 4 default XML (images_only) stays untouched even when plan_videos exist
        r_xml_img = client.get(f"/api/episodes/{eid}/premiere/xml")
        self.assertEqual(r_xml_img.status_code, 200, r_xml_img.text)
        root_img = ET.fromstring(r_xml_img.text)
        clips_img = root_img.findall(".//sequence/media/video/track/clipitem")
        self.assertEqual(len(clips_img), 1)
        self.assertEqual(clips_img[0].findtext("name"), "Plan_01_v1")
        self.assertEqual(clips_img[0].findtext("stillframe"), "TRUE")

        # 2. video_mode=replace_with_videos puts video on V1 and still on V2
        r_xml_rep = client.get(f"/api/episodes/{eid}/premiere/xml?video_mode=replace_with_videos")
        self.assertEqual(r_xml_rep.status_code, 200, r_xml_rep.text)
        root_rep = ET.fromstring(r_xml_rep.text)
        tracks_rep = root_rep.findall(".//sequence/media/video/track")
        self.assertEqual(len(tracks_rep), 2)
        self.assertEqual(tracks_rep[0].find("./clipitem/name").text, "Plan_01_video")
        self.assertEqual(tracks_rep[0].find("./clipitem/stillframe").text, "FALSE")
        self.assertEqual(tracks_rep[1].find("./clipitem/name").text, "Plan_01_v1")

        # 3. POST /api/videos/{vid}/premiere when CEP bridge is connected enqueues clip_action job
        prem_mod.record_bridge_heartbeat("Demo.prproj")
        r_cep = client.post(f"/api/videos/{vid}/premiere", json={"action": "add"})
        self.assertEqual(r_cep.status_code, 200, r_cep.text)
        cep_data = r_cep.json()
        self.assertEqual(cep_data["mode"], "cep_clip")
        self.assertEqual(cep_data["action"], "add")
        pending = client.get("/api/premiere/pending?project=Demo.prproj").json()["job"]
        self.assertIsNotNone(pending)
        self.assertEqual(pending["type"], "clip_action")
        self.assertEqual(pending["action"], "add")
        self.assertEqual(pending["plan_number"], 1)

        # 4. POST /api/videos/{vid}/premiere when CEP bridge is disconnected falls back to launch_premiere
        with prem_mod._BRIDGE_LOCK:
            prem_mod._LAST_HEARTBEAT = 0.0
        fake_exe = ep_dir / "Adobe Premiere Pro.exe"
        fake_exe.write_bytes(b"MZ")
        with patch("backend.pipeline.premiere.resolve_premiere_exe", return_value={"version": "2026", "name": "Adobe Premiere Pro 2026", "exe": str(fake_exe)}), \
             patch("backend.pipeline.premiere.is_premiere_running", return_value=False), \
             patch("subprocess.Popen"):
            r_launch = client.post(f"/api/videos/{vid}/premiere", json={"action": "replace"})
            self.assertEqual(r_launch.status_code, 200, r_launch.text)
            self.assertTrue(r_launch.json()["launched"])
            self.assertEqual(r_launch.json()["summary"]["video_mode"], "replace_with_videos")


if __name__ == "__main__":
    unittest.main()
