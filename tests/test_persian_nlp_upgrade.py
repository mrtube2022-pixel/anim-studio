"""Tests for the 4-layer Persian text understanding upgrade."""
from __future__ import annotations

import asyncio
import io
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest.mock import AsyncMock, patch

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from PIL import Image

from backend import app as app_mod
from backend import db
from backend.pipeline import audio_align, decoupage, excel_io, memory, persian_nlp, queue as queue_mod, visual_qa
from backend.providers.web_provider import WebProvider


class _CapturingProvider:
    def __init__(self, reply: str = "ok"):
        self.calls: list[tuple[str, str]] = []
        self.reply = reply

    async def generate_text(self, system: str, user: str, image_paths=None) -> str:
        self.calls.append((system, user))
        return self.reply


class TestPersianNLPUpgrade(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self._tmp_path = Path(self._tmp.name)
        self._orig_db_path = db.DB_PATH
        self._orig_conn = db._conn
        db.DB_PATH = self._tmp_path / "test.db"
        db._conn = None
        db.conn()
        visual_qa._mono_ref_cache.clear()
        self.proj_id = db.ex(
            "INSERT INTO projects(name, output_dir, created_at) VALUES(?,?,?)",
            ("Proj", str(self._tmp_path / "out"), db.now()),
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

    def test_persian_nlp_core_normalization_and_word_count(self):
        raw = "\ufeff\u200fمتنِ\u200b كوتاه\u0640 و يادداشت آمریکایی‌ها می‌شدند ۱۲۳"
        norm = persian_nlp.normalize_persian(raw, zwnj_mode="keep", strip_diacritics=True, normalize_digits=True)
        self.assertNotIn("\u200f", norm)
        self.assertNotIn("\u200b", norm)
        self.assertNotIn("\u0640", norm)
        self.assertIn("کوتاه", norm)
        self.assertIn("یادداشت", norm)
        self.assertIn("آمریکایی\u200cها", norm)
        self.assertIn("123", norm)

        # ZWNJ-joined words must count as 1 word each
        self.assertEqual(persian_nlp.count_persian_words("آمریکایی‌ها می‌شدند در خانه"), 4)
        self.assertEqual(decoupage.word_count("آمریکایی‌ها می‌شدند در خانه"), 4)

        # Audio normalization folds digits, colloquial words, and phonetic homophones
        self.assertEqual(persian_nlp.normalize_for_audio("۴ قرن"), persian_nlp.normalize_for_audio("چهار قرن"))
        self.assertEqual(persian_nlp.normalize_for_audio("اونها میشه"), persian_nlp.normalize_for_audio("آنها می‌شود"))
        self.assertEqual(persian_nlp.normalize_for_audio("شرائط غصه"), persian_nlp.normalize_for_audio("شرایط قصه"))

    def test_decode_uploaded_text_cp1256_even_length_no_mojibake(self):
        # Windows-1256 uses Arabic ي/ك rather than Persian ی/ک
        sample = "سلام دنيا اين يك متن فارسي تست براي بررسي رمزگشايي ويندوز است!!"
        raw_cp1256 = sample.encode("cp1256")
        # Ensure even byte length (previously mis-decoded as BOM-less utf-16 mojibake)
        if len(raw_cp1256) % 2 != 0:
            raw_cp1256 = (sample + " ").encode("cp1256")
            sample = sample + " "
        self.assertEqual(app_mod._decode_uploaded_text(raw_cp1256), sample)

        raw_utf16 = sample.encode("utf-16")
        self.assertEqual(app_mod._decode_uploaded_text(raw_utf16), sample)

    def test_extract_plan_num_persian_digits_and_synonyms(self):
        self.assertEqual(app_mod._extract_plan_num("شات_۱۲.png"), 12)
        self.assertEqual(app_mod._extract_plan_num("نما 5.jpg"), 5)
        self.assertEqual(app_mod._extract_plan_num("پلان ۳.webp"), 3)

    def test_extract_json_hardened_for_persian_digits_commas_and_preamble(self):
        messy = 'توجه [نسخه نهایی]:\n[{"shot": ۱، "frame_1": "سلام، دنیا"، "prompt_en": "hello"}]'
        parsed = decoupage.extract_json(messy)
        self.assertEqual(len(parsed), 1)
        self.assertEqual(parsed[0]["shot"], 1)
        self.assertEqual(parsed[0]["frame_1"], "سلام، دنیا")

    def test_coverage_warning_deduplicates_subshots_same_narration(self):
        nar = "آمریکا هنوز از دردسر خلاص نشده بود"
        plans = [
            {"number": 1, "narration": nar, "decoupage_text": "واید شات"},
            {"number": 2, "narration": nar, "decoupage_text": "کلوزآپ"},
        ]
        self.assertIsNone(decoupage.coverage_warning(nar, plans))

    def test_split_decoupage_options_and_docx_video_column_and_lists(self):
        txt = "1-واید شات\n2-کلوزآپ"
        self.assertEqual(decoupage.split_decoupage_options(txt), ["واید شات", "کلوزآپ"])
        txt_paren = "(1) نمای باز\n(2) نمای بسته"
        self.assertEqual(decoupage.split_decoupage_options(txt_paren), ["نمای باز", "نمای بسته"])
        txt_bullet = "• شات اول\n• شات دوم"
        self.assertEqual(decoupage.split_decoupage_options(txt_bullet), ["شات اول", "شات دوم"])

        # DOCX table with multi-paragraph cell, Arabic ي/ك header, and video column + numbered list
        xml = (
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
            '<w:body>'
            '<w:tbl>'
            '<w:tr>'
            '<w:tc><w:p><w:r><w:t>شماره</w:t></w:r></w:p></w:tc>'
            '<w:tc><w:p><w:r><w:t>نريشن</w:t></w:r></w:p></w:tc>'
            '<w:tc><w:p><w:r><w:t>دكوپاژ</w:t></w:r></w:p></w:tc>'
            '<w:tc><w:p><w:r><w:t>ويديو</w:t></w:r></w:p></w:tc>'
            '</w:tr>'
            '<w:tr>'
            '<w:tc><w:p><w:r><w:t>۱</w:t></w:r></w:p></w:tc>'
            '<w:tc><w:p><w:r><w:t>سلام</w:t></w:r></w:p></w:tc>'
            '<w:tc>'
            '<w:p><w:r><w:t>1- واید</w:t></w:r></w:p>'
            '<w:p><w:r><w:t>2- کلوز</w:t></w:r></w:p>'
            '</w:tc>'
            '<w:tc><w:p><w:r><w:t>پن آرام به راست</w:t></w:r></w:p></w:tc>'
            '</w:tr>'
            '</w:tbl>'
            '<w:p><w:pPr><w:numPr><w:numId w:val="7"/></w:numPr></w:pPr><w:r><w:t>نکته یک</w:t></w:r></w:p>'
            '</w:body></w:document>'
        )
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w") as zf:
            zf.writestr("word/document.xml", xml.encode("utf-8"))
        out = decoupage.extract_docx_text(buf.getvalue())
        self.assertIn("1- واید\n2- کلوز", out)
        self.assertIn("ویدیو: پن آرام به راست", out)
        self.assertIn("1- نکته یک", out)

        # _split_flattened_blob handles Arabic ي/ك
        flat = decoupage._split_flattened_blob("نريشن سلام تصوير نما ويديو حركت")
        self.assertIsNotNone(flat)
        self.assertEqual(flat[0], "سلام")

    def test_expand_selected_decoupages_remaps_refs_and_scopes_video_note(self):
        plans = [
            {
                "number": 1,
                "narration": "A",
                "decoupage_text": "1- شات اول\n2- شات دوم",
                "video_note": "ترانزیشن فلاش بک به گذشته",
                "selected_decoupages": "",
            },
            {
                "number": 2,
                "narration": "B",
                "decoupage_text": "1- الف\n2- ب",
                "video_note": "حرکت اول\nحرکت دوم",
                "selected_decoupages": "",
            },
            {
                "number": 3,
                "narration": "C",
                "decoupage_text": "ادامه صحنه پلان 2",
                "video_note": "",
                "selected_decoupages": "",
            },
        ]
        exp = decoupage.expand_selected_decoupages(plans)
        self.assertEqual(len(exp), 5)
        # Transition note goes ONLY on the last sub-shot of plan 1
        self.assertEqual(exp[0]["video_note"], "")
        self.assertEqual(exp[1]["video_note"], "ترانزیشن فلاش بک به گذشته")
        # Line-matched video notes split cleanly 1-to-1
        self.assertEqual(exp[2]["video_note"], "حرکت اول")
        self.assertEqual(exp[3]["video_note"], "حرکت دوم")
        # Inline reference to old plan 2 remapped to its new primary number (3)
        self.assertIn("پلان 3", exp[4]["decoupage_text"])

    def test_select_plan_characters_fused_suffix_aliases_and_visual_first(self):
        sam_f = self._tmp_path / "sam.png"
        red_f = self._tmp_path / "red.png"
        hunter_f = self._tmp_path / "hunter.png"
        for f in (sam_f, red_f, hunter_f):
            Image.new("RGB", (16, 16), (255, 255, 255)).save(f)
        chars = [
            {"id": 1, "name": "عمو سام", "tag": "sam", "english_tag": "sam", "path": str(sam_f)},
            {"id": 2, "name": "سرخ‌پوست", "tag": "native", "english_tag": "native", "path": str(red_f)},
            {"id": 3, "name": "شکارچی", "tag": "hunter", "english_tag": "hunter", "aliases": "صیاد،تیرانداز", "path": str(hunter_f)},
        ]
        p1 = {
            "number": 1,
            "narration": "آمریکا هنوز از دردسر سرخ‌پوست‌ها خلاص نشده بود",
            "decoupage_text": "عموسام درحال دادن یک تندیس به دو تا شکارچیا",
            "frame_text": "",
            "prompt_en": "",
        }
        p2 = {
            "number": 2,
            "narration": "صحنه دیگر",
            "decoupage_text": "سرخ‌پوست‌ها کنار آتش",
            "frame_text": "",
            "prompt_en": "",
        }
        p3 = {
            "number": 3,
            "narration": "",
            "decoupage_text": "تیرانداز پشت صخره",
            "frame_text": "",
            "prompt_en": "",
        }
        all_p = [p1, p2, p3]
        # p1 matches عموسام + شکارچیا (plural suffix) and does NOT leak سرخ‌پوست from narration!
        self.assertEqual(sorted(c["tag"] for c in queue_mod.select_plan_characters(chars, p1, all_p)), ["hunter", "sam"])
        # p2 matches ONLY سرخ‌پوست (not عمو سام flooded across all plans!)
        self.assertEqual([c["tag"] for c in queue_mod.select_plan_characters(chars, p2, all_p)], ["native"])
        # p3 matches alias تیرانداز
        self.assertEqual([c["tag"] for c in queue_mod.select_plan_characters(chars, p3, all_p)], ["hunter"])

    def test_continuity_ref_persian_ordinals_and_colloquial_cues(self):
        ep_id = db.ex(
            "INSERT INTO episodes(name, created_at, folder, mode, status, project_id) VALUES(?,?,?,?,?,?)",
            ("Ep", db.now(), str(self._tmp_path / "ep"), "direct", "done", self.proj_id),
        )
        img1 = self._tmp_path / "1.png"
        img2 = self._tmp_path / "2.png"
        Image.new("RGB", (32, 32), (255, 255, 255)).save(img1)
        Image.new("RGB", (32, 32), (255, 255, 255)).save(img2)
        pl1 = db.ex("INSERT INTO plans(episode_id, number, frame_text, status) VALUES(?,1,'p1','done')", (ep_id,))
        pl2 = db.ex("INSERT INTO plans(episode_id, number, frame_text, status) VALUES(?,2,'p2','done')", (ep_id,))
        pl3 = db.ex("INSERT INTO plans(episode_id, number, frame_text, status) VALUES(?,3,'p3','done')", (ep_id,))
        db.ex("INSERT INTO images(plan_id, idx, status, path, review, updated_at) VALUES(?,1,'done',?,'approved',?)", (pl1, str(img1), db.now()))
        db.ex("INSERT INTO images(plan_id, idx, status, path, review, updated_at) VALUES(?,1,'done',?,'pending',?)", (pl2, str(img2), db.now()))
        id3 = db.ex("INSERT INTO images(plan_id, idx, status, path, review, updated_at) VALUES(?,1,'done',?,'pending',?)", (pl3, str(img2), db.now()))

        self.assertEqual(queue_mod._resolve_continuity_ref_path(ep_id, 3, id3, hint_text="شبیه پلان اول باشه"), str(img1))
        self.assertEqual(queue_mod._resolve_continuity_ref_path(ep_id, 3, id3, hint_text="همون لباس قبلی"), str(img2))

    def test_web_provider_persian_markers_without_tanwin_or_arabic_ya(self):
        prov = WebProvider({"id": 1, "name": "A1", "profile_dir": str(self._tmp_path / "p")}, {})
        self.assertIsNotNone(prov._match_rate_limit("لطفا بعدا دوباره تلاش کنید"))
        self.assertIsNotNone(prov._match_rate_limit("محدوديت تعداد پیام"))
        self.assertIsNotNone(prov._match_policy_refusal("نمی توانم این تصویر را بسازم"))

    def test_visual_bible_critic_and_qa_monochrome_and_video_note(self):
        bw_ref = self._tmp_path / "bw.png"
        Image.new("RGB", (512, 288), (255, 255, 255)).save(bw_ref)
        fake_prov = _CapturingProvider('[{"shot":1,"mood":"m","contrast":false,"director_note":"","prompt_fa":"fa1","prompt_en":"en1"},{"shot":2,"mood":"m","contrast":false,"director_note":"","prompt_fa":"fa2","prompt_en":"en2"}]')
        plans = [
            {"number": 1, "narration": "طنز سیاسی", "decoupage_text": "سیاه پوست", "video_note": "سیلی از راست", "frame_text": "fa1", "prompt_en": "en1"},
            {"number": 2, "narration": "ادامه", "decoupage_text": "واید", "video_note": "زوم اوت", "frame_text": "fa2", "prompt_en": "en2"},
        ]
        with (
            patch.object(decoupage.skill_loader, "get_refs", return_value=[str(bw_ref)]),
            patch.object(visual_qa, "is_monochrome_ref_set", return_value=True),
        ):
            asyncio.run(decoupage.extract_episode_visual_bible(fake_prov, plans, project_id=self.proj_id))
            self.assertIn("سیاه‌وسفید", fake_prov.calls[-1][0])
            self.assertIn("سیلی از راست", fake_prov.calls[-1][1])

            # Stage-2 static image prompt input preserves contract of keeping video_note isolated
            _, u_msg = decoupage.build_prompt_gen_prompt(plans, 10, project_id=self.proj_id)
            self.assertNotIn("سیلی از راست", u_msg)

            asyncio.run(decoupage.critique_and_refine_prompts(fake_prov, plans, project_id=self.proj_id))
            self.assertIn("سیاه‌وسفید", fake_prov.calls[-1][0])
            self.assertIn("nar=طنز سیاسی", fake_prov.calls[-1][1])
            self.assertIn("vid=سیلی از راست", fake_prov.calls[-1][1])

        # Visual QA preserves [STYLE LOCK:], [Variant 2:, and [CONTINUITY REF:
        long_prompt = ("scene " * 200) + "\n[STYLE LOCK: black ink]\n[Variant 2: alt]\n[CONTINUITY REF: match]"
        trunc = visual_qa._truncate_prompt_preserving_directives(long_prompt)
        self.assertIn("[STYLE LOCK:", trunc)
        self.assertIn("[Variant 2:", trunc)
        self.assertIn("[CONTINUITY REF:", trunc)

        # Visual QA parses JSON with invisible chars and trailing comma
        parsed = visual_qa._parse_qa_json('\ufeff\u200f{"score": 8.5, "issues": ["ok",], "hint": ""}')
        self.assertEqual(parsed["score"], 8.5)

    def test_memory_zwnj_and_bilingual_glossary_and_excel_arabic_headers(self):
        toks_bg = memory.normalize_tokens("پس‌زمینه تمیز باشد")
        self.assertIn("پسزمینه", toks_bg)
        self.assertIn("g:background", toks_bg)
        toks_en = memory.normalize_tokens("clean white background")
        self.assertIn("g:background", toks_en)
        self.assertGreater(memory.score_similarity(toks_bg, toks_en), 0.1)

        # Fused vs spaced character similarity via c4-grams
        s_sam = memory.score_similarity(memory.normalize_tokens("عموسام"), memory.normalize_tokens("عمو سام"))
        self.assertGreater(s_sam, 0.25)

        cols = excel_io._match_header_cols(["شماره", "نريشن", "دكوپاژ", "پرامپت انگليسي"])
        self.assertIn("narration", cols)
        self.assertIn("decoupage", cols)
        self.assertIn("prompt_en", cols)

    def test_audio_align_ignores_frame_text_when_narration_exists(self):
        plans = [
            {"id": 1, "number": 1, "narration": "سلام دنیا", "frame_text": "تصویر اول"},
            {"id": 2, "number": 2, "narration": "", "frame_text": "توضیح بصری که نباید وارد صدا شود"},
            {"id": 3, "number": 3, "narration": "خداحافظ رفیق", "frame_text": "تصویر آخر"},
        ]
        words = [
            {"word": "سلام", "start": 0.0, "end": 1.0},
            {"word": "دنیا", "start": 1.0, "end": 2.0},
            {"word": "خداحافظ", "start": 3.0, "end": 4.0},
            {"word": "رفیق", "start": 4.0, "end": 5.0},
        ]
        aligned = audio_align.align_plans_to_words(plans, words, total_audio_sec=5.0)
        self.assertEqual(len(aligned), 3)
        self.assertEqual(aligned[0]["start_sec"], 0.0)
        self.assertGreaterEqual(aligned[2]["start_sec"], 2.0)
        self.assertAlmostEqual(aligned[2]["start_sec"], 3.0, delta=0.5)

    def test_regenerate_uses_revision_hint_builder(self):
        ep_id = db.ex(
            "INSERT INTO episodes(name, created_at, folder, mode, status, project_id) VALUES(?,?,?,?,?,?)",
            ("Ep", db.now(), str(self._tmp_path / "ep_r"), "direct", "done", self.proj_id),
        )
        pl_id = db.ex("INSERT INTO plans(episode_id, number, frame_text, status) VALUES(?,1,'p1','done')", (ep_id,))
        im_id = db.ex("INSERT INTO images(plan_id, idx, status, review, version, updated_at) VALUES(?,1,'done','pending',1,?)", (pl_id, db.now()))
        with patch("backend.app._build_user_revision_hint", AsyncMock(return_value="Make hat red")) as mock_hint:
            res = asyncio.run(app_mod.regenerate(im_id, app_mod.RegenerateIn(user_feedback="کلاه قرمز شود")))
        self.assertTrue(res["ok"])
        mock_hint.assert_awaited_once()
        row = db.one("SELECT regen_hint FROM images WHERE id=?", (im_id,))
        self.assertEqual(row["regen_hint"], "USER_FIX:Make hat red")


if __name__ == "__main__":
    unittest.main()
