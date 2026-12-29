"""Regression tests for «تاریخ مستطاب» production upgrades (keeping base refs & prompt.txt untouched)."""
from __future__ import annotations

import asyncio
import io
import sys
import tempfile
import unittest
import xml.etree.ElementTree as ET
import zipfile
from pathlib import Path
from unittest.mock import AsyncMock, patch

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from PIL import Image, ImageDraw

from backend import app as app_mod
from backend import config, db, mcp_server
from backend.pipeline import decoupage, excel_io, premiere, queue as queue_mod, video_gen, visual_qa


def _make_sketch(path: Path, flat_gray: bool = False):
    im = Image.new("RGB", (1024, 576), (255, 255, 255))
    d = ImageDraw.Draw(im)
    if flat_gray:
        # Paint a large flat mid-gray interior patch (>= 10% of image) while keeping high white_pct
        d.rectangle((260, 120, 720, 340), fill=(150, 150, 150), outline=(10, 10, 10), width=4)
    else:
        for x in range(120, 900, 48):
            d.line((x, 80, x + 20, 500), fill=(15, 15, 15), width=3)
        d.ellipse((280, 110, 740, 460), outline=(10, 10, 10), width=5)
    im.save(path)


class TestMostataabProductionUpgrades(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self._root = Path(self._tmp.name)
        self._orig_db = db.DB_PATH
        self._orig_conn = db._conn
        self._orig_mcp = mcp_server.MCP_MEMORY_DIR
        db.DB_PATH = self._root / "test.db"
        db._conn = None
        mcp_dir = self._root / "mcp"
        mcp_dir.mkdir(parents=True, exist_ok=True)
        mcp_server.MCP_MEMORY_DIR = mcp_dir
        db.conn()
        visual_qa._mono_ref_cache.clear()
        self.proj_id = db.ex(
            "INSERT INTO projects(name, output_dir, created_at) VALUES(?,?,?)",
            ("MostataabTest", str(self._root / "out"), db.now()),
        )

    def tearDown(self):
        if db._conn is not None:
            try:
                db._conn.close()
            except Exception:
                pass
        db._conn = self._orig_conn
        db.DB_PATH = self._orig_db
        mcp_server.MCP_MEMORY_DIR = self._orig_mcp
        self._tmp.cleanup()

    def test_visual_qa_white_bg_no_false_letterbox_and_catches_flat_gray_fill(self):
        bw_ref = self._root / "bw_ref.png"
        bw_ok = self._root / "bw_ok.png"
        bw_gray = self._root / "bw_gray.png"
        _make_sketch(bw_ref, flat_gray=False)
        _make_sketch(bw_ok, flat_gray=False)
        _make_sketch(bw_gray, flat_gray=True)

        qa_ok = visual_qa.local_technical_qa(bw_ok, 1920, 1080, ref_paths=[str(bw_ref)])
        self.assertNotIn("letterbox_border", qa_ok["issues"])
        self.assertNotIn("style_lineart_drift", qa_ok["issues"])
        self.assertGreaterEqual(qa_ok["score"], 8.0)

        # Real workspace base refs must NOT trigger false letterbox_border
        real_refs = sorted((ROOT / "assets" / "refs").glob("ref_*.*"))
        if real_refs:
            r_paths = [str(p) for p in real_refs]
            for rp in r_paths:
                qr = visual_qa.local_technical_qa(Path(rp), 1920, 1080, ref_paths=r_paths)
                self.assertNotIn("letterbox_border", qr["issues"], f"False border on {rp}")

        # Flat gray interior fill caught cleanly even when white background is high
        qa_gray = visual_qa.local_technical_qa(bw_gray, 1920, 1080, ref_paths=[str(bw_ref)])
        self.assertIn("style_lineart_drift", qa_gray["issues"])
        self.assertLess(qa_gray["score"], 6.5)

        # White-bg tint cleaning lifts cream paper to pure white #FFFFFF
        cream = self._root / "cream.png"
        Image.new("RGB", (512, 288), (248, 244, 232)).save(cream)
        self.assertTrue(visual_qa.clean_monochrome_tint(cream, white_bg=True))
        with Image.open(cream) as im:
            self.assertEqual(im.convert("RGB").getpixel((10, 10)), (255, 255, 255))

        # RGBA transparent image composites cleanly onto white (not black)
        rgba_p = self._root / "trans.png"
        im_rgba = Image.new("RGBA", (600, 400), (0, 0, 0, 0))
        ImageDraw.Draw(im_rgba).ellipse((150, 80, 450, 320), outline=(0, 0, 0, 255), width=6)
        im_rgba.save(rgba_p)
        with Image.open(rgba_p) as im:
            rgb_w = visual_qa._to_white_rgb(im)
        self.assertEqual(rgb_w.getpixel((5, 5)), (255, 255, 255))

    def test_docx_list_reset_and_4col_shot_table_and_subshot_remap(self):
        xml = (
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
            '<w:body>'
            '<w:p><w:r><w:t>پلان 1:</w:t></w:r></w:p>'
            '<w:p><w:pPr><w:numPr><w:numId w:val="1"/></w:numPr></w:pPr><w:r><w:t>شات الف</w:t></w:r></w:p>'
            '<w:p><w:pPr><w:numPr><w:numId w:val="1"/></w:numPr></w:pPr><w:r><w:t>شات ب</w:t></w:r></w:p>'
            '<w:p><w:r><w:t>پلان 2:</w:t></w:r></w:p>'
            '<w:p><w:pPr><w:numPr><w:numId w:val="1"/></w:numPr></w:pPr><w:r><w:t>جدید یک</w:t></w:r></w:p>'
            '<w:tbl>'
            '<w:tr>'
            '<w:tc><w:p><w:r><w:t>نما و زمان</w:t></w:r></w:p></w:tc>'
            '<w:tc><w:p><w:r><w:t>سایز و زاویه</w:t></w:r></w:p></w:tc>'
            '<w:tc><w:p><w:r><w:t>شرح تصویر</w:t></w:r></w:p></w:tc>'
            '<w:tc><w:p><w:r><w:t>حرکت دوربین (ویدیو)</w:t></w:r></w:p></w:tc>'
            '</w:tr>'
            '<w:tr>'
            '<w:tc><w:p><w:r><w:t>1A</w:t></w:r></w:p></w:tc>'
            '<w:tc><w:p><w:r><w:t>واید شات</w:t></w:r></w:p></w:tc>'
            '<w:tc><w:r><w:t>دشت بزرگ</w:t></w:r></w:tc>'
            '<w:tc><w:p><w:r><w:t>پن راست</w:t></w:r></w:p></w:tc>'
            '</w:tr>'
            '</w:tbl>'
            '</w:body></w:document>'
        )
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w") as zf:
            zf.writestr("word/document.xml", xml.encode("utf-8"))
        out = decoupage.extract_docx_text(buf.getvalue())
        # List counter MUST reset at پلان 2 (must be 1- جدید یک, NOT 3- جدید یک)
        self.assertIn("1- جدید یک", out)
        self.assertNotIn("3- جدید یک", out)
        self.assertIn("دکوپاژ:", out)
        self.assertIn("ویدیو:", out)

        # Sub-shot reference remap: "تصویر دوم پلان 1" -> targets[1] == 2
        plans = [
            {"number": 1, "narration": "A", "decoupage_text": "1- اول\n2- دوم"},
            {"number": 2, "narration": "B", "decoupage_text": "ادامه تصویر دوم پلان 1"},
        ]
        exp = decoupage.expand_selected_decoupages(plans)
        self.assertEqual(len(exp), 3)
        self.assertIn("تصویر دوم پلان 2", exp[2]["decoupage_text"])

    def test_character_matching_bidirectional_no_series_flood_and_cap_4(self):
        files = []
        for i in range(6):
            fp = self._root / f"c{i}.png"
            Image.new("RGB", (16, 16), (255, 255, 255)).save(fp)
            files.append(str(fp))
        chars = [
            {"id": 1, "name": "سیاهپوست 1", "tag": "bw", "english_tag": "blackworker", "scope": "series", "path": files[0]},
            {"id": 2, "name": "کاراکتر غایب سری", "tag": "unused", "english_tag": "unused", "scope": "series", "path": files[1]},
            {"id": 3, "name": "اپیزودیک عام", "tag": "epall", "english_tag": "epall", "scope": "episode", "path": files[2]},
        ]
        p1 = {"number": 1, "narration": "", "decoupage_text": "نمای سیاه پوست کنار دیوار", "frame_text": "", "prompt_en": ""}
        chosen = queue_mod.select_plan_characters(chars, p1, [p1])
        tags = [c["tag"] for c in chosen]
        self.assertIn("bw", tags)        # fused سیاهپوست matched spaced سیاه پوست + stripped "1"
        self.assertIn("epall", tags)     # episode-scoped fallback preserved
        self.assertNotIn("unused", tags) # series-scoped unused asset does NOT flood!

    def test_grok_preset_video_prompt_and_ntsc_2997_premiere(self):
        s = db.get_settings()
        site_ids = [x["id"] for x in s.get("video_web_sites", [])]
        self.assertIn("grok", site_ids)

        vp = video_gen.build_video_prompt(
            {
                "prompt_en": 'Uncle Sam holds Persian sign "آزادی میخوایم!"',
                "video_note": "slow zoom in",
                "start_sec": 0.0,
                "end_sec": 4.2,
            },
            project_id=self.proj_id,
        )
        self.assertIn("slow zoom in", vp)
        self.assertIn("quoted Persian text", vp)
        self.assertIn("+1s edit handle", vp)
        self.assertIn("Grok preset: 6s", vp)

        # Premiere XML supports 29.97 NTSC
        ep_dir = self._root / "prem_ep"
        ep_dir.mkdir(parents=True, exist_ok=True)
        img1 = ep_dir / "1.png"
        Image.new("RGB", (1280, 720), (255, 255, 255)).save(img1)
        ep = {"id": 1, "name": "Test2997", "folder": str(ep_dir)}
        plans = [{
            "id": 1,
            "number": 1,
            "start_sec": 0.0,
            "end_sec": 3.0,
            "images": [{"id": 1, "idx": 1, "path": str(img1), "status": "done", "review": "approved"}],
        }]
        xml_path, summary = premiere.build_premiere_xml(ep, plans, fps=29.97, timing_mode="decoupage")
        self.assertTrue(xml_path.is_file())
        self.assertEqual(summary["fps"], 29.97)
        root = ET.parse(xml_path).getroot()
        self.assertEqual(root.findtext(".//sequence/rate/timebase"), "30")
        self.assertEqual(root.findtext(".//sequence/rate/ntsc"), "TRUE")

    def test_excel_video_note_roundtrip_and_auto_grow_skips_web(self):
        ep_dir = self._root / "ex_ep"
        ep_dir.mkdir(parents=True, exist_ok=True)
        plans = [{
            "number": 1,
            "narration": "سلام",
            "decoupage_text": "واید شات",
            "video_note": "زوم اوت آرام",
            "frame_text": "نمای باز",
            "prompt_en": "wide shot",
        }]
        out_x = excel_io.write_episode_excel(ep_dir, {"name": "Ex"}, plans, stage="prompts")
        read_p, st = excel_io.read_plans_excel(out_x)
        self.assertEqual(st, "prompts")
        self.assertEqual(read_p[0]["video_note"], "زوم اوت آرام")

        # _maybe_auto_grow_playbook must NOT call run_with_failover when provider is web
        db.set_settings({"provider": "web"})
        with patch.object(app_mod.runner, "run_with_failover", AsyncMock()) as mock_run:
            asyncio.run(app_mod._maybe_auto_grow_playbook(self.proj_id, 1, trigger="image_approved"))
            mock_run.assert_not_awaited()


if __name__ == "__main__":
    unittest.main()
