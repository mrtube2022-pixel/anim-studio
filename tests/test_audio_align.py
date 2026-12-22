"""Unit tests for offline Persian audio-to-plan exact alignment & zero-drift Premiere XML."""
from __future__ import annotations

import os
import tempfile
import unittest
import xml.etree.ElementTree as ET
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient
from PIL import Image

from backend import app as app_mod, db
from backend.pipeline import audio_align, premiere


class AudioAlignTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.tmp_path = Path(self.tmp.name)
        self.orig_db_path = db.DB_PATH
        self.orig_conn = db._conn
        db.DB_PATH = self.tmp_path / "test_align.db"
        db._conn = None
        db.conn()
        os.environ["DECOUPAGE_TEST_MODE"] = "1"

    def tearDown(self):
        try:
            if db._conn is not None:
                db._conn.close()
        except Exception:
            pass
        db._conn = self.orig_conn
        db.DB_PATH = self.orig_db_path
        self.tmp.cleanup()

    def test_align_plans_to_words_exact_seamless_cuts_and_persian_normalization(self):
        plans = [
            {"id": 1, "number": 1, "narration": "در یک شب سرد، قهرمان وارد اتاق می‌شود."},
            {"id": 2, "number": 2, "narration": "ناگهان صدای زنگ ساعت به گوش می‌رسد."},
            {"id": 3, "number": 3, "narration": "او چراغ‌قوه را روشن می‌کند و می‌خندد."},
        ]
        # Notice realistic pauses (e.g., 3.8..5.4 and 8.1..10.2) and Arabic ي / ك / missing ZWNJ
        words = [
            {"word": "در", "start": 0.4, "end": 0.6},
            {"word": "یک", "start": 0.6, "end": 0.9},
            {"word": "شب", "start": 0.9, "end": 1.3},
            {"word": "سرد", "start": 1.3, "end": 1.9},
            {"word": "قهرمان", "start": 2.0, "end": 2.6},
            {"word": "وارد", "start": 2.6, "end": 2.9},
            {"word": "اتاق", "start": 2.9, "end": 3.3},
            {"word": "ميشود", "start": 3.3, "end": 3.8},
            # Pause from 3.8s to 5.4s!
            {"word": "ناگهان", "start": 5.4, "end": 6.0},
            {"word": "صداي", "start": 6.0, "end": 6.4},
            {"word": "زنگ", "start": 6.4, "end": 6.8},
            {"word": "ساعت", "start": 6.8, "end": 7.2},
            {"word": "به", "start": 7.2, "end": 7.4},
            {"word": "گوش", "start": 7.4, "end": 7.7},
            {"word": "ميرسد", "start": 7.7, "end": 8.1},
            # Pause from 8.1s to 10.2s!
            {"word": "او", "start": 10.2, "end": 10.5},
            {"word": "چراغ", "start": 10.5, "end": 11.0},
            {"word": "قوه", "start": 11.0, "end": 11.4},
            {"word": "را", "start": 11.4, "end": 11.6},
            {"word": "روشن", "start": 11.6, "end": 12.1},
            {"word": "ميكند", "start": 12.1, "end": 12.6},
            {"word": "و", "start": 12.6, "end": 12.8},
            {"word": "ميخندد", "start": 12.8, "end": 13.5},
        ]
        aligned = audio_align.align_plans_to_words(plans, words, total_audio_sec=15.0)
        self.assertEqual(len(aligned), 3)
        # Plan 0 starts at 0.0 and ends exactly where Plan 1 starts (~5.4s)
        self.assertEqual(aligned[0]["start_sec"], 0.0)
        self.assertAlmostEqual(aligned[0]["end_sec"], 5.4, delta=0.15)
        # Seamless zero-gap cuts
        self.assertEqual(aligned[1]["start_sec"], aligned[0]["end_sec"])
        self.assertAlmostEqual(aligned[1]["end_sec"], 10.2, delta=0.15)
        self.assertEqual(aligned[2]["start_sec"], aligned[1]["end_sec"])
        self.assertEqual(aligned[2]["end_sec"], 15.0)
        # Original user narration untouched
        self.assertEqual(aligned[0]["narration"], plans[0]["narration"])
        self.assertEqual(aligned[2]["narration"], plans[2]["narration"])

    def test_align_episode_audio_updates_db_and_premiere_xml_zero_drift(self):
        ep_dir = self.tmp_path / "ep_align"
        ep_dir.mkdir()
        audio_path = ep_dir / "narration.mp3"
        audio_path.write_bytes(b"fake-audio-bytes")

        img1 = ep_dir / "1.png"
        img2 = ep_dir / "2.png"
        Image.new("RGB", (640, 360), color=(20, 80, 120)).save(img1)
        Image.new("RGB", (640, 360), color=(180, 100, 40)).save(img2)

        eid = db.ex(
            "INSERT INTO episodes(project_id,name,created_at,folder,mode,audio_path,audio_sec,status) "
            "VALUES(1,'قسمت همتراز',?,?,'direct',?,10.0,'done')",
            (db.now(), str(ep_dir), str(audio_path)),
        )
        p1 = db.ex(
            "INSERT INTO plans(episode_id,number,narration,frame_text,prompt_en,status) VALUES(?,1,'شروع داستان','صحنه اول','scene 1','done')",
            (eid,),
        )
        p2 = db.ex(
            "INSERT INTO plans(episode_id,number,narration,frame_text,prompt_en,status) VALUES(?,2,'پایان داستان','صحنه دوم','scene 2','done')",
            (eid,),
        )
        db.ex("INSERT INTO images(plan_id,idx,path,status,review,updated_at) VALUES(?,1,?,'done','approved',?)", (p1, str(img1), db.now()))
        db.ex("INSERT INTO images(plan_id,idx,path,status,review,updated_at) VALUES(?,1,?,'done','approved',?)", (p2, str(img2), db.now()))

        fake_words = [
            {"word": "شروع", "start": 0.2, "end": 0.9},
            {"word": "داستان", "start": 1.0, "end": 2.0},
            {"word": "پایان", "start": 6.4, "end": 7.2},
            {"word": "داستان", "start": 7.2, "end": 9.8},
        ]
        with patch.object(audio_align, "transcribe_words_offline", return_value=(fake_words, 10.0)):
            res = audio_align.align_episode_audio_sync(eid, model_size="medium")

        self.assertTrue(res["ok"])
        ep = db.one("SELECT * FROM episodes WHERE id=?", (eid,))
        self.assertEqual(ep["audio_align_status"], "done")
        plans = db.q("SELECT * FROM plans WHERE episode_id=? ORDER BY number", (eid,))
        self.assertEqual(plans[0]["start_sec"], 0.0)
        self.assertAlmostEqual(plans[0]["end_sec"], 6.4, delta=0.1)
        self.assertEqual(plans[1]["start_sec"], plans[0]["end_sec"])
        self.assertEqual(plans[1]["end_sec"], 10.0)

        for p in plans:
            p["images"] = db.q("SELECT * FROM images WHERE plan_id=?", (p["id"],))
        xml_path, summary = premiere.build_premiere_xml(ep, plans, fps=25, timing_mode="decoupage", audio_path=audio_path)
        self.assertTrue(xml_path.is_file())
        self.assertEqual(summary["duration_sec"], 10.0)

        root = ET.parse(xml_path).getroot()
        clip_items = root.findall(".//video/track[1]/clipitem")
        self.assertEqual(len(clip_items), 2)
        self.assertEqual(int(clip_items[0].findtext("start")), 0)
        self.assertEqual(int(clip_items[0].findtext("end")), round(6.4 * 25))
        self.assertEqual(int(clip_items[1].findtext("start")), round(6.4 * 25))
        self.assertEqual(int(clip_items[1].findtext("end")), 250)

    def test_align_audio_endpoint_validation_and_trigger(self):
        client = TestClient(app_mod.app)
        ep = client.post(
            "/api/episodes",
            json={"name": "تست اندپوینت همترازی", "mode": "direct", "text": "پلان ۱: سلام دنیا", "project_id": 1},
        ).json()
        eid = ep["id"]

        # Without audio -> 400
        r_no_audio = client.post(f"/api/episodes/{eid}/align_audio")
        self.assertEqual(r_no_audio.status_code, 400)

        # Attach fake audio file and trigger endpoint
        fake_audio = Path(ep["folder"]) / "narration.mp3"
        fake_audio.write_bytes(b"audio")
        db.ex("UPDATE episodes SET audio_path=?, audio_sec=5.0 WHERE id=?", (str(fake_audio), eid))

        with patch.object(audio_align, "align_episode_audio_sync", return_value={"ok": True}):
            r_ok = client.post(f"/api/episodes/{eid}/align_audio")
        self.assertEqual(r_ok.status_code, 200, r_ok.text)


if __name__ == "__main__":
    unittest.main()
