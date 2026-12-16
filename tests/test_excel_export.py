import io
import tempfile
import unittest
from pathlib import Path

from openpyxl import load_workbook

from backend.pipeline import excel_io


class ExcelExportRedesignTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp_dir = Path(self._tmp.name)

    def tearDown(self):
        self._tmp.cleanup()

    def test_format_display_date_handles_jalali_inverted_gregorian_and_empty(self):
        self.assertEqual(excel_io._format_display_date("1405-09-25"), "1405/09/25")
        self.assertEqual(excel_io._format_display_date("1405/9/5"), "1405/09/05")
        self.assertEqual(excel_io._format_display_date("۱۴۰۵-۰۹-۲۵"), "1405/09/25")
        self.assertEqual(excel_io._format_display_date("25/09/1405"), "1405/09/25")
        self.assertEqual(excel_io._format_display_date("25-9-1405"), "1405/09/25")
        self.assertEqual(excel_io._format_display_date("5-9-1405"), "1405/09/05")
        self.assertEqual(excel_io._format_display_date("۲۵/۰۹/۱۴۰۵"), "1405/09/25")
        self.assertEqual(excel_io._format_display_date("\u202b1405-09-25\u202c"), "1405/09/25")
        self.assertEqual(excel_io._format_display_date("2026-12-16"), "2026-12-16")
        self.assertEqual(excel_io._format_display_date("2026/12/6"), "2026-12-06")
        self.assertEqual(excel_io._format_display_date(""), "—")
        self.assertEqual(excel_io._format_display_date("   "), "—")

    def test_stage1_export_layout_jalali_isolation_and_roundtrip(self):
        plans = [
            {
                "number": 1,
                "narration": "کاراکتر وارد کافه می‌شود و با لبخند\u200c سلام می‌کند.",
            },
            {
                "number": 2,
                "narration": "فنجان قهوه روی میز می‌لرزد و بخار بلند می‌شود.",
            },
        ]
        ep = {"name": "قسمت اول — کافه", "date_label": "1405-09-25"}
        out = excel_io.write_episode_excel(self.tmp_dir, ep, plans, project_name="انیمیشن کمدی", stage="decoupage")

        self.assertEqual(out.name, excel_io.DEC_FILENAME)
        self.assertTrue(out.is_file())

        wb = load_workbook(out)
        ws = wb.active
        self.assertEqual(ws.title, "دکوپاژ")
        self.assertTrue(ws.views.sheetView[0].rightToLeft)
        self.assertEqual(ws.freeze_panes, "A4")
        self.assertIn(ws.print_title_rows, ("1:3", "$1:$3"))

        # Row 1 brand banner
        self.assertIn("ARA AGENT", ws["A1"].value)
        self.assertIn("قسمت اول", ws["A1"].value)
        self.assertEqual(ws.row_dimensions[1].height, 38)
        self.assertIn("A1:B1", {str(r) for r in ws.merged_cells.ranges})

        # Row 2 isolated Jalali date badge in A2 + metadata in B2
        self.assertEqual(ws["A2"].value, "1405/09/25")
        self.assertEqual(ws["A2"].number_format, "@")
        self.assertEqual(ws["A2"].alignment.readingOrder, 1)
        self.assertEqual(ws["A2"].alignment.horizontal, "center")
        self.assertTrue(ws["A2"].font.bold)
        self.assertTrue((ws["A2"].fill.fgColor.rgb or "").endswith("D1EFEA"))
        self.assertTrue((ws["A2"].font.color.rgb or "").endswith("006B5F"))
        self.assertNotIn("A2:B2", {str(r) for r in ws.merged_cells.ranges})

        self.assertIn("پروژه: انیمیشن کمدی", ws["B2"].value)
        self.assertIn("تعداد پلان: 2", ws["B2"].value)
        self.assertEqual(ws["B2"].alignment.readingOrder, 2)
        self.assertTrue(ws["B2"].alignment.wrap_text)
        self.assertGreaterEqual(ws.row_dimensions[2].height, 28)

        # Row 3 column headers
        self.assertEqual([ws.cell(3, 1).value, ws.cell(3, 2).value], ["شماره پلان", "دکوپاژ"])
        self.assertEqual(ws.row_dimensions[3].height, 32)
        self.assertEqual(ws.column_dimensions["A"].width, 16)
        self.assertEqual(ws.column_dimensions["B"].width, 92)

        # Row 4+ data & alignment
        self.assertEqual(ws["A4"].value, 1)
        self.assertEqual(ws["A4"].number_format, "0")
        self.assertEqual(ws["A4"].alignment.readingOrder, 1)
        self.assertEqual(ws["B4"].alignment.readingOrder, 2)
        self.assertTrue(ws["B4"].alignment.wrap_text)
        self.assertGreaterEqual(ws.row_dimensions[4].height, 32)

        # Round-trip import with ZWNJ preserved
        imported, stage = excel_io.read_plans_excel(out)
        self.assertEqual(stage, "decoupage")
        self.assertEqual(len(imported), 2)
        self.assertEqual(imported[0]["number"], 1)
        self.assertEqual(imported[0]["narration"], plans[0]["narration"])
        self.assertIn("\u200c", imported[0]["narration"])
        self.assertEqual(imported[1]["number"], 2)
        self.assertEqual(imported[1]["narration"], plans[1]["narration"])

    def test_stage2_export_layout_dates_and_roundtrip(self):
        plans = [
            {
                "number": 1,
                "narration": "قهرمان در خیابان بارانی قدم می‌زند.",
                "frame_text": "نمای باز از قهرمان زیر چتر در شب بارانی تهران",
                "prompt_en": "Wide shot of protagonist under umbrella on a rainy neon night street",
            },
            {
                "number": 2,
                "narration": "تاکسی زرد کنار جدول ترمز می‌زند.",
                "frame_text": "نمای نزدیک چرخ تاکسی در آب باران",
                "prompt_en": "Close-up of yellow taxi wheel splashing rain puddle",
            },
        ]
        # Inverted Jalali input must normalize cleanly in A2
        ep = {"name": "قسمت دوم", "date_label": "25/09/1405"}
        out = excel_io.write_episode_excel(self.tmp_dir, ep, plans, project_name="سریال شهری", stage="prompts")

        self.assertEqual(out.name, excel_io.PROMPTS_FILENAME)
        wb = load_workbook(out)
        ws = wb.active
        self.assertEqual(ws.title, "دکوپاژ و پرامپت")
        self.assertTrue(ws.views.sheetView[0].rightToLeft)
        self.assertEqual(ws.freeze_panes, "A4")

        self.assertIn("A1:D1", {str(r) for r in ws.merged_cells.ranges})
        self.assertIn("B2:D2", {str(r) for r in ws.merged_cells.ranges})
        self.assertEqual(ws["A2"].value, "1405/09/25")
        self.assertEqual(ws["A2"].number_format, "@")
        self.assertEqual(ws["A2"].alignment.readingOrder, 1)

        headers = [ws.cell(3, c).value for c in range(1, 5)]
        self.assertEqual(headers, ["شماره پلان", "دکوپاژ", "پرامپت فارسی", "پرامپت انگلیسی"])
        self.assertEqual(
            [ws.column_dimensions[col].width for col in ("A", "B", "C", "D")],
            [16, 46, 50, 56],
        )

        self.assertEqual(ws["A4"].alignment.readingOrder, 1)
        self.assertEqual(ws["B4"].alignment.readingOrder, 2)
        self.assertEqual(ws["C4"].alignment.readingOrder, 2)
        self.assertEqual(ws["D4"].alignment.readingOrder, 1)
        self.assertEqual(ws["D4"].alignment.horizontal, "left")

        imported, stage = excel_io.read_plans_excel(out)
        self.assertEqual(stage, "prompts")
        self.assertEqual(len(imported), 2)
        for src, dst in zip(plans, imported):
            self.assertEqual(dst["number"], src["number"])
            self.assertEqual(dst["narration"], src["narration"])
            self.assertEqual(dst["frame_text"], src["frame_text"])
            self.assertEqual(dst["prompt_en"], src["prompt_en"])
            self.assertIn("\u200c", dst["narration"])

        # Gregorian and empty date_label cases
        out_greg = excel_io.write_episode_excel(
            self.tmp_dir / "greg",
            {"name": "Gregorian Ep", "date_label": "2026-12-16"},
            plans,
            stage="prompts",
        )
        ws_greg = load_workbook(out_greg).active
        self.assertEqual(ws_greg["A2"].value, "2026-12-16")
        self.assertEqual(ws_greg["A2"].number_format, "@")
        self.assertEqual(ws_greg["A2"].alignment.readingOrder, 1)

        out_empty = excel_io.write_episode_excel(
            self.tmp_dir / "empty_date",
            {"name": "No Date Ep", "date_label": ""},
            plans,
            stage="decoupage",
        )
        ws_empty = load_workbook(out_empty).active
        self.assertEqual(ws_empty["A2"].value, "—")
        self.assertEqual(ws_empty["A2"].number_format, "@")
        self.assertEqual(ws_empty["A2"].alignment.readingOrder, 1)

    def test_dynamic_row2_and_multiline_data_row_heights(self):
        long_proj = "پروژه بسیار طولانی آزمایشی برای بررسی شکستن خط در نوار متادیتای ردیف دوم اکسل که نباید بریده شود و ارتفاع ردیف دوم باید خودکار افزایش یابد"
        long_fa = "خط اول صحنه\nخط دوم صحنه\nخط سوم با متن نسبتاً طولانی فارسی که در ستون چهل و شش کاراکتری حتماً به چند خط می‌شکند و نیاز به فضای عمودی کافی دارد"
        long_en = "Line one prompt\nLine two prompt\nLine three detailed cinematic lighting description with soft volumetric fog and warm practical lamps"

        out = excel_io.write_episode_excel(
            self.tmp_dir,
            {"name": "ارتفاع پویا", "date_label": "1405-09-25"},
            [{"number": 1, "narration": long_fa, "frame_text": long_fa, "prompt_en": long_en}],
            project_name=long_proj,
            stage="prompts",
        )
        ws = load_workbook(out).active
        self.assertGreater(ws.row_dimensions[2].height, 28)
        self.assertGreater(ws.row_dimensions[4].height, 80)
        self.assertLessEqual(ws.row_dimensions[4].height, 360)

    def test_read_plans_strips_bidi_markers_preserves_zwnj_and_skips_headerless_metadata(self):
        out = excel_io.write_episode_excel(
            self.tmp_dir,
            {"name": "بای‌دایرکشنال", "date_label": "1405-09-25"},
            [{"number": 1, "narration": "می‌شود", "frame_text": "تصویر\u200cسازی", "prompt_en": "Scene"}],
            project_name="پروژه تست",
            stage="prompts",
        )
        wb = load_workbook(out)
        ws = wb.active
        # Inject bidi isolate/override chars alongside ZWNJ in data cells
        ws["B4"] = "\u202bسلام\u200e می\u200cشود\u2066!\u2069\u202c"
        ws["C4"] = "\u200fتصویر\u200cسازی\u202a جدید\u202c"
        ws["D4"] = "\u2067Cinematic\u200e Shot\u2069"
        # Delete Row 3 header to exercise headerless metadata guard (Row 1 banner & Row 2 metadata)
        ws.delete_rows(3, 1)
        buf = io.BytesIO()
        wb.save(buf)

        imported, stage = excel_io.read_plans_excel(buf.getvalue())
        self.assertEqual(stage, "prompts")
        self.assertEqual(len(imported), 1)
        self.assertEqual(imported[0]["number"], 1)
        self.assertEqual(imported[0]["narration"], "سلام می\u200cشود!")
        self.assertIn("\u200c", imported[0]["narration"])
        self.assertEqual(imported[0]["frame_text"], "تصویر\u200cسازی جدید")
        self.assertIn("\u200c", imported[0]["frame_text"])
        self.assertEqual(imported[0]["prompt_en"], "Cinematic Shot")


if __name__ == "__main__":
    unittest.main()
