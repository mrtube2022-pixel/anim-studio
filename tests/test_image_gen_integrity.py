import asyncio
import io
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

from PIL import Image, ImageDraw

os.environ["DECOUPAGE_TEST_MODE"] = "1"

from backend import db, skill_loader
from backend.pipeline import queue as queue_mod
from backend.pipeline import visual_qa
from backend.providers.base import ProviderError
from backend.providers.web_provider import WebProvider


def _sketch_bytes(variant: int = 0, size: tuple[int, int] = (512, 288)) -> bytes:
    im = Image.new("RGB", size, (255, 255, 255))
    d = ImageDraw.Draw(im)
    w, h = size
    if variant == 0:
        d.rectangle((40, 40, w // 2, h - 40), outline=(0, 0, 0), width=4)
        d.line((40, h // 2, w - 40, h // 2), fill=(0, 0, 0), width=3)
        d.ellipse((w // 2 + 20, 60, w - 40, h - 60), outline=(0, 0, 0), width=4)
    elif variant == 1:
        # Distinct scene
        d.polygon([(w // 2, 20), (40, h - 30), (w - 40, h - 30)], outline=(0, 0, 0), width=5)
        d.rectangle((w // 2 - 40, h - 120, w // 2 + 40, h - 30), fill=(20, 20, 20))
    else:
        # Edited version of variant 0 with large visible additions
        d.rectangle((40, 40, w // 2, h - 40), outline=(0, 0, 0), width=4)
        d.line((40, h // 2, w - 40, h // 2), fill=(0, 0, 0), width=3)
        d.ellipse((w // 2 + 20, 60, w - 40, h - 60), outline=(0, 0, 0), width=4)
        d.rectangle((w // 4, 20, w - 20, h // 2), fill=(0, 0, 0))
    buf = io.BytesIO()
    im.save(buf, format="PNG")
    return buf.getvalue()


def _solid_bytes(color=(255, 255, 255), size=(512, 288)) -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", size, color).save(buf, format="PNG")
    return buf.getvalue()


class TestImageGenIntegrity(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self._root = Path(self._tmp.name)
        self._orig_db = db.DB_PATH
        db.DB_PATH = self._root / "test.db"
        db._conn = None
        db.conn()
        self.proj_id = db.ex(
            "INSERT INTO projects(name, output_dir, created_at) VALUES(?,?,?)",
            ("تست یکپارچگی تصویر", str(self._root / "out"), db.now()),
        )
        self.acct_id = db.ex(
            "INSERT INTO accounts(kind,name,enabled,status,logged_in) VALUES('web','WTest',1,'ok',1)"
        )

    def tearDown(self):
        if db._conn is not None:
            db._conn.close()
            db._conn = None
        db.DB_PATH = self._orig_db
        self._tmp.cleanup()

    def test_detect_reference_clone_and_blank_guards(self):
        ref0 = self._root / "ref_3.png"
        ref0_bytes = _sketch_bytes(0)
        ref0.write_bytes(ref0_bytes)

        # Identical copy caught
        self.assertEqual(visual_qa.detect_reference_clone(ref0_bytes, [str(ref0)]), str(ref0))

        # Slightly re-encoded JPEG + resized copy also caught
        with Image.open(io.BytesIO(ref0_bytes)) as im:
            rbuf = io.BytesIO()
            im.resize((640, 360)).save(rbuf, format="JPEG", quality=85)
        self.assertEqual(visual_qa.detect_reference_clone(rbuf.getvalue(), [str(ref0)]), str(ref0))

        # Distinct generated scene passes
        scene1_bytes = _sketch_bytes(1)
        self.assertIsNone(visual_qa.detect_reference_clone(scene1_bytes, [str(ref0)]))

        # exact_only catches identical edit_source but allows meaningfully edited image
        self.assertEqual(
            visual_qa.detect_reference_clone(ref0_bytes, [str(ref0)], exact_only=True),
            str(ref0),
        )
        self.assertIsNone(
            visual_qa.detect_reference_clone(_sketch_bytes(2), [str(ref0)], exact_only=True)
        )

        # Tiny mock images (<64px) safely ignored
        tiny = self._root / "tiny.png"
        tiny.write_bytes(_solid_bytes((255, 255, 255), (32, 32)))
        self.assertIsNone(visual_qa.detect_reference_clone(tiny, [str(tiny)]))
        self.assertFalse(visual_qa.is_blank_or_corrupt_image(tiny))

        # Blank & corrupt frames caught (>=256px or unreadable)
        self.assertTrue(visual_qa.is_blank_or_corrupt_image(_solid_bytes((255, 255, 255), (512, 288))))
        self.assertTrue(visual_qa.is_blank_or_corrupt_image(_solid_bytes((0, 0, 0), (512, 288))))
        self.assertTrue(visual_qa.is_blank_or_corrupt_image(b"not-an-image"))
        self.assertFalse(visual_qa.is_blank_or_corrupt_image(scene1_bytes))

    def test_web_provider_rejects_ref_clone_then_accepts_real_image(self):
        ref_p = self._root / "ref_3.jpg"
        ref_bytes = _sketch_bytes(0)
        ref_p.write_bytes(ref_bytes)
        real_bytes = _sketch_bytes(1)
        out_p = self._root / "out.png"

        prov = WebProvider(
            {"id": self.acct_id, "name": "WTest"},
            {
                "project_id": self.proj_id,
                "base_ref_paths": [str(ref_p)],
                "web_reuse_refs_in_chat": False,
                "crop_16_9": False,
            },
        )
        fake_page = MagicMock()
        fake_page.url = "https://chatgpt.com/c/abc"
        fake_page.evaluate = AsyncMock(return_value={"srcs": [], "asst": 0})
        fake_page.locator.return_value.count = AsyncMock(return_value=0)
        fake_page.wait_for_timeout = AsyncMock()

        find_seq = [
            {"src": "https://chatgpt.com/backend-api/estuary/content?id=file_clone", "width": 1024, "height": 576},
            {"src": "https://chatgpt.com/backend-api/estuary/content?id=file_clone", "width": 1024, "height": 576},
            {"src": "https://chatgpt.com/backend-api/estuary/content?id=file_real", "width": 1024, "height": 576},
            {"src": "https://chatgpt.com/backend-api/estuary/content?id=file_real", "width": 1024, "height": 576},
        ]
        excluded_seen = []

        async def _fake_find(page, exclude_srcs=None, min_asst_count=0):
            excluded_seen.append(set(exclude_srcs or []))
            return find_seq.pop(0) if find_seq else {"src": "https://chatgpt.com/backend-api/estuary/content?id=file_real", "width": 1024, "height": 576}

        async def _fake_fetch(page, src):
            return ref_bytes if "file_clone" in src else real_bytes

        import itertools
        clock = itertools.count(100.0, 3.0)
        with patch.object(prov, "_new_chat", new=AsyncMock(return_value=fake_page)), \
             patch.object(prov, "_safe_close_page", new=AsyncMock()), \
             patch.object(prov, "_check_blockers", new=AsyncMock()), \
             patch.object(prov, "_has_pending_image_preview", new=AsyncMock(return_value=False)), \
             patch.object(prov, "_send", new=AsyncMock()), \
             patch.object(prov, "_find_generated_image", side_effect=_fake_find), \
             patch.object(prov, "_fetch", side_effect=_fake_fetch), \
             patch("backend.providers.web_provider.time.time", side_effect=lambda: next(clock)):
            res = asyncio.run(prov.generate_image("draw scene", [str(ref_p)], out_p))

        self.assertTrue(res.is_file())
        # Output MUST be the real generated scene, NOT the ref clone!
        self.assertIsNone(visual_qa.detect_reference_clone(res, [str(ref_p)]))
        # The clone URL must have been added to exclude_srcs before the real image poll
        self.assertTrue(any("file_clone" in u for s in excluded_seen for u in s))

    def test_web_provider_raises_after_three_ref_clones(self):
        ref_p = self._root / "ref_3.png"
        ref_bytes = _sketch_bytes(0)
        ref_p.write_bytes(ref_bytes)
        out_p = self._root / "out_fail.png"

        prov = WebProvider(
            {"id": self.acct_id, "name": "WTest"},
            {
                "project_id": self.proj_id,
                "base_ref_paths": [str(ref_p)],
                "web_reuse_refs_in_chat": False,
                "crop_16_9": False,
            },
        )
        fake_page = MagicMock()
        fake_page.url = "https://chatgpt.com/c/abc"
        fake_page.evaluate = AsyncMock(return_value={"srcs": [], "asst": 0})
        fake_page.locator.return_value.count = AsyncMock(return_value=0)
        fake_page.wait_for_timeout = AsyncMock()

        clone_idx = {"n": 0}

        async def _fake_find(page, exclude_srcs=None, min_asst_count=0):
            # Alternate new src every 2 calls so stability check triggers
            i = clone_idx["n"] // 2
            clone_idx["n"] += 1
            return {"src": f"https://chatgpt.com/backend-api/estuary/content?id=c{i}", "width": 1024, "height": 576}

        import itertools
        clock = itertools.count(100.0, 3.0)
        with patch.object(prov, "_new_chat", new=AsyncMock(return_value=fake_page)), \
             patch.object(prov, "_safe_close_page", new=AsyncMock()), \
             patch.object(prov, "_check_blockers", new=AsyncMock()), \
             patch.object(prov, "_has_pending_image_preview", new=AsyncMock(return_value=False)), \
             patch.object(prov, "_send", new=AsyncMock()), \
             patch.object(prov, "_find_generated_image", side_effect=_fake_find), \
             patch.object(prov, "_fetch", new=AsyncMock(return_value=ref_bytes)), \
             patch.object(prov, "_save_debug_screenshot", new=AsyncMock(return_value="ref_clone_output.png")) as mock_shot, \
             patch("backend.providers.web_provider.time.time", side_effect=lambda: next(clock)):
            with self.assertRaises(ProviderError):
                asyncio.run(prov.generate_image("draw scene", [str(ref_p)], out_p))

        self.assertFalse(out_p.exists())
        mock_shot.assert_awaited_once()

    def test_queue_atomic_staging_blocks_ref_clone_overwrite(self):
        ref_p = self._root / "ref_base.png"
        ref_bytes = _sketch_bytes(0)
        ref_p.write_bytes(ref_bytes)
        prev_good = _sketch_bytes(1)

        ep_dir = self._root / "out" / "ep1"
        plan_dir = ep_dir / "Plan_01"
        plan_dir.mkdir(parents=True, exist_ok=True)
        existing_out = plan_dir / "1.png"
        existing_out.write_bytes(prev_good)

        db.ex("INSERT INTO assets(kind,slot,path_or_text,project_id,created_at) VALUES('ref',1,?,?,?)", (str(ref_p), self.proj_id, db.now()))
        db.ex("INSERT INTO assets(kind,title,path_or_text,project_id,created_at) VALUES('prompt','p','(موضوع)',?,?)", (self.proj_id, db.now()))
        db.set_settings({"provider": "web", "retry_count": 0, "qa_enabled": False})
        eid = db.ex(
            "INSERT INTO episodes(name, created_at, folder, mode, status, project_id) VALUES(?,?,?,?,?,?)",
            ("Ep", db.now(), str(ep_dir), "direct", "running", self.proj_id),
        )
        plid = db.ex("INSERT INTO plans(episode_id, number, frame_text, status) VALUES(?,1,'scene','running')", (eid,))
        iid = db.ex(
            "INSERT INTO images(plan_id, idx, status, path, updated_at) VALUES(?,1,'pending',?,?)",
            (plid, str(existing_out), db.now()),
        )
        jid = db.ex("INSERT INTO jobs(image_id, state, created_at) VALUES(?,'queued',?)", (iid, db.now()))

        class _CloneProvider:
            def __init__(self, acct, settings):
                self.account = acct
                self.settings = settings
                self._last_chat_url = ""

            async def generate_image(self, prompt, ref_paths, out_path):
                out_path.parent.mkdir(parents=True, exist_ok=True)
                out_path.write_bytes(ref_bytes)  # buggy clone of ref_p!
                return out_path

            async def close(self):
                pass

        qr = queue_mod.QueueRunner()
        job = db.one("SELECT * FROM jobs WHERE id=?", (jid,))
        with patch.object(queue_mod.pool, "make_provider", side_effect=lambda pn, a, s: _CloneProvider(a, s)), \
             patch("backend.providers.web_provider.restart_browser", new=AsyncMock(return_value=True)):
            asyncio.run(qr._process(job, idx=0))

        # Existing good image MUST remain untouched, staging dir cleaned up, image marked failed (NOT done)!
        self.assertEqual(existing_out.read_bytes(), prev_good)
        self.assertFalse((plan_dir / ".staging").exists())
        row = db.one("SELECT status, error FROM images WHERE id=?", (iid,))
        self.assertEqual(row["status"], "failed")
        self.assertIn("رفرنس ورودی", row["error"] or "")


if __name__ == "__main__":
    unittest.main()
