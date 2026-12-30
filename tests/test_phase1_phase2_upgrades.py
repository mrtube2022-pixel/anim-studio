"""Comprehensive tests for Phase 1 & Phase 2 upgrades and edge cases."""
from __future__ import annotations

import asyncio
import io
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from PIL import Image

os.environ["DECOUPAGE_TEST_MODE"] = "1"

from backend import app as app_mod
from backend import config, db, mcp_server, skill_loader
from backend.pipeline import decoupage, memory, prompt as prompt_mod, queue as queue_mod
from backend.providers import account_pool as pool
from backend.providers.base import ChatGPTProvider


def _png_bytes(w: int = 128, h: int = 72, color=(255, 255, 255)) -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", (w, h), color).save(buf, format="PNG")
    return buf.getvalue()


class _CaptureProvider(ChatGPTProvider):
    name = "api"

    def __init__(self, account, settings, captured: list[dict]):
        super().__init__(account, settings)
        self._captured = captured
        self._last_chat_url = ""

    async def generate_text(self, system: str, user: str, image_paths: list[str] | None = None) -> str:
        return "[]"

    async def generate_image(self, prompt: str, ref_paths: list[str], out_path: Path) -> Path:
        self._captured.append({
            "prompt": prompt,
            "ref_paths": list(ref_paths),
            "settings": dict(self.settings),
        })
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_bytes(_png_bytes(128, 72))
        return out_path


class Phase1Phase2UpgradesTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self._root = Path(self._tmp.name)
        self._orig_db = db.DB_PATH
        self._orig_refs = skill_loader.REFS_DIR
        self._orig_cfg_refs = config.REFS_DIR
        self._orig_mcp = mcp_server.MCP_MEMORY_DIR
        if db._conn is not None:
            db._conn.close()
            db._conn = None
        db.DB_PATH = self._root / "test_p12.db"
        refs = self._root / "refs"
        refs.mkdir(parents=True, exist_ok=True)
        skill_loader.REFS_DIR = refs
        config.REFS_DIR = refs
        mcp_server.MCP_MEMORY_DIR = self._root / "mcp_memory"
        db.conn()
        out_dir = str(self._root / "out")
        db.ex("UPDATE projects SET output_dir=? WHERE id=1", (out_dir,))
        db.set_settings({"output_dir": out_dir, "provider": "api", "qa_enabled": False})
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
        mcp_server.MCP_MEMORY_DIR = self._orig_mcp
        self._tmp.cleanup()

    def test_mcp_trigger_premiere_export_preserves_29_97_ntsc(self):
        # Schema declares fps as number (not integer)
        tool = next(t for t in mcp_server._TOOLS if t["name"] == "trigger_premiere_export")
        self.assertEqual(tool["inputSchema"]["properties"]["fps"]["type"], "number")

        ep_dir = self._root / "out" / "ep_ntsc"
        p_dir = ep_dir / "Plan_01"
        p_dir.mkdir(parents=True, exist_ok=True)
        img_p = p_dir / "1.png"
        img_p.write_bytes(_png_bytes(640, 360))
        eid = db.ex(
            "INSERT INTO episodes(project_id,name,folder,created_at,mode,status) VALUES(1,'NTSC Ep',?,?,'direct','done')",
            (str(ep_dir), db.now()),
        )
        pid = db.ex(
            "INSERT INTO plans(episode_id,number,frame_text,status) VALUES(?,1,'scene','done')",
            (eid,),
        )
        db.ex(
            "INSERT INTO images(plan_id,idx,path,status,updated_at) VALUES(?,1,?,'done',?)",
            (pid, str(img_p), db.now()),
        )

        resp = mcp_server._handle_mcp_request({
            "jsonrpc": "2.0",
            "id": 99,
            "method": "tools/call",
            "params": {
                "name": "trigger_premiere_export",
                "arguments": {"episode_id": eid, "fps": 29.97, "default_sec": 3.0},
            },
        })
        payload = json.loads(resp["result"]["content"][0]["text"])
        self.assertTrue(payload["ok"])
        self.assertAlmostEqual(payload["summary"]["fps"], 29.97, places=2)
        xml_txt = Path(payload["xml_path"]).read_text(encoding="utf-8")
        self.assertIn("<timebase>30</timebase>", xml_txt)
        self.assertIn("<ntsc>TRUE</ntsc>", xml_txt)

    def test_rules_block_combined_deduplicates_both_scope(self):
        db.ex(
            "INSERT INTO rules(project_id,type,scope,text,weight,enabled,created_at) VALUES(1,'do','both','قانون مشترک دوطرفه',3,1,?)",
            (db.now(),),
        )
        db.ex(
            "INSERT INTO rules(project_id,type,scope,text,weight,enabled,created_at) VALUES(1,'do','decoupage','قانون فقط دکوپاژ',2,1,?)",
            (db.now(),),
        )
        db.ex(
            "INSERT INTO rules(project_id,type,scope,text,weight,enabled,created_at) VALUES(1,'dont','image','هاشور سنگین و خاکستری تخت',2,1,?)",
            (db.now(),),
        )

        combined = prompt_mod.rules_block_combined(("decoupage", "image"), limit=15, project_id=1)
        self.assertEqual(combined.count("قانون مشترک دوطرفه"), 1)
        self.assertIn("قانون فقط دکوپاژ", combined)
        self.assertIn("هاشور سنگین و خاکستری تخت", combined)

        sys_p, _ = decoupage.build_prompt_gen_prompt(
            [{"number": 1, "narration": "تست", "decoupage_text": "صحنه"}],
            limit=15,
            project_id=1,
        )
        self.assertEqual(sys_p.count("قانون مشترک دوطرفه"), 1)

    def test_filter_chars_auto_match_zero_match_and_short_name_boundary(self):
        chars = [
            {"id": i, "scope": "project", "auto_match": 1, "name": f"کاراکتر{i}", "tag": f"char{i}", "english_tag": f"char{i}", "aliases": ""}
            for i in range(1, 16)
        ]
        chars.append({"id": 100, "scope": "project", "auto_match": 0, "name": "سرباز", "tag": "سرباز", "english_tag": "soldier", "aliases": "soldiers"})
        chars.append({"id": 101, "scope": "project", "auto_match": 1, "name": "سیا", "tag": "سیا", "english_tag": "cia", "aliases": "مامور سیا"})
        chars.append({"id": 102, "scope": "project", "auto_match": 1, "name": "عمو سام", "tag": "عمو سام", "english_tag": "uncle_sam", "aliases": "عموسام، Uncle Sam"})
        chars.append({"id": 103, "scope": "episode", "auto_match": 1, "name": "شخصیت ویژه قسمت", "tag": "ep_hero", "english_tag": "ep_hero", "aliases": ""})

        # 1) Zero-match narration: ONLY episode-scoped char kept; NEVER dumps 12 unrelated project chars!
        res_none = decoupage._filter_chars_for_episode(chars, [{"narration": "یک درخت در دشت خالی"}])
        self.assertEqual([c["name"] for c in res_none], ["شخصیت ویژه قسمت"])

        # 2) Plain word 'سرباز' & 'سیاهپوست' must NOT trigger auto_match=0 'سرباز' or 3-char 'سیا'
        res_guard = decoupage._filter_chars_for_episode(
            chars,
            [{"narration": "یک سرباز و یک مرد سیاهپوست در سیاست کنار عموسام ایستادند"}],
        )
        names_guard = {c["name"] for c in res_guard}
        self.assertIn("عمو سام", names_guard)
        self.assertIn("شخصیت ویژه قسمت", names_guard)
        self.assertNotIn("سرباز", names_guard)
        self.assertNotIn("سیا", names_guard)

        # 3) Explicit @سرباز DOES match even with auto_match=0
        res_at = decoupage._filter_chars_for_episode(chars, [{"decoupage_text": "کلوزآپ از @سرباز و مامور سیا"}])
        names_at = {c["name"] for c in res_at}
        self.assertIn("سرباز", names_at)
        self.assertIn("سیا", names_at)

    def test_auto_prompt_wires_project_assets_dynamic_samples_and_approved_examples(self):
        # Seed style_playbook + 2 episode_samples + project_assets + approved image
        db.ex(
            "UPDATE projects SET style_playbook=?, style_playbook_enabled=1 WHERE id=1",
            ("کتابچه سبک کاریکاتور خطی سیاه‌وسفید با هاشور کم و نامنظم.",),
        )
        db.ex(
            "INSERT INTO episode_samples(project_id,title,narration_text,decoupage_text,enabled,created_at) VALUES(1,?,?,?,1,?)",
            ("نمونه بردگی", "حوصله آمریکایی‌ها از بردگی سر رفت.", "پلان 1: سیاه‌پوست کنار بیل در مزرعه.", db.now()),
        )
        db.ex(
            "INSERT INTO episode_samples(project_id,title,narration_text,decoupage_text,enabled,created_at) VALUES(1,?,?,?,1,?)",
            ("نمونه کلمب", "کلمب با کشتی به قاره آمریکا رسید.", "پلان 1: کلمب با دوربین روی عرشه کشتی.", db.now()),
        )
        dummy = self._root / "sam.png"
        dummy.write_bytes(_png_bytes(32, 32))
        db.ex(
            "INSERT INTO project_assets(project_id,kind,name,tag,english_tag,aliases,description,auto_match,path,created_at) "
            "VALUES(1,'character','عمو سام','عمو سام','uncle_sam','عموسام، Uncle Sam','مغرور و حق‌به‌جانب با کت دم‌چلچله‌ای سفید',1,?,?)",
            (str(dummy), db.now()),
        )
        db.ex(
            "INSERT INTO project_assets(project_id,kind,name,tag,english_tag,aliases,description,auto_match,path,created_at) "
            "VALUES(1,'character','سرباز','سرباز','soldier','','سرباز عمومی',0,?,?)",
            (str(dummy), db.now()),
        )
        db.ex(
            "INSERT INTO project_assets(project_id,kind,name,tag,english_tag,aliases,description,auto_match,path,created_at) "
            "VALUES(1,'character','صدام','صدام','saddam','','رهبر عراق',1,?,?)",
            (str(dummy), db.now()),
        )

        # Seed an approved example in DB
        ep_id = db.ex(
            "INSERT INTO episodes(project_id,name,folder,created_at,mode,status) VALUES(1,'OldEp',?,?,'direct','done')",
            (str(self._root / "out" / "old"), db.now()),
        )
        pl_id = db.ex(
            "INSERT INTO plans(episode_id,number,narration,mood,frame_text,prompt_en,status) VALUES(?,1,?,?,?,?,?)",
            (ep_id, "کلمب کشتی را به ساحل رساند", "طنز", "کلمب روی عرشه کشتی پرچم می‌زند", "Columbus planting a flag on the ship deck", "done"),
        )
        db.ex(
            "INSERT INTO images(plan_id,idx,path,status,review,qa_score,updated_at) VALUES(?,1,?,'done','approved',9.2,?)",
            (pl_id, str(dummy), db.now()),
        )

        # Build auto prompt in balanced mode (NOT smart!)
        sys_p, _ = decoupage.build_auto_prompt(
            "عموسام کنار کشتی کلمب ایستاده و به یک سرباز فرمان می‌دهد.",
            limit=10,
            project_id=1,
            directing_style="balanced",
        )
        # 1) Playbook AND relevant few-shot sample BOTH present (mutual exclusion removed)
        self.assertIn("کتابچه سبک کارگردانی آموخته‌شده", sys_p)
        self.assertIn("الگوی ساختاری و ریتم از نمونه‌های نهایی", sys_p)
        self.assertIn("نمونه کلمب", sys_p)
        self.assertIn("ضدتکرار", sys_p)
        # 2) Approved example unlocked in balanced mode
        self.assertIn("Columbus planting a flag", sys_p)
        # 3) Project assets wired: عمو سام included, auto_match=0 سرباز & unrelated صدام excluded
        self.assertIn("عمو سام (@عمو سام", sys_p)
        self.assertIn("مغرور و حق‌به‌جانب", sys_p)
        self.assertNotIn("@سرباز", sys_p)
        self.assertNotIn("@صدام", sys_p)

        # Also verify build_prompt_gen_prompt gets few-shot + approved examples in balanced mode
        sys_pg, _ = decoupage.build_prompt_gen_prompt(
            [{"number": 1, "narration": "کلمب روی عرشه کشتی", "decoupage_text": "مدیوم شات کلمب در کشتی"}],
            limit=10,
            project_id=1,
            directing_style="balanced",
        )
        self.assertIn("الگوی ساختاری و ریتم", sys_pg)
        self.assertIn("Columbus planting a flag", sys_pg)

        # Toggling style_playbook_enabled=0 disables BOTH playbook AND few-shot samples
        db.ex("UPDATE projects SET style_playbook_enabled=0 WHERE id=1")
        sys_off, _ = decoupage.build_auto_prompt("کلمب در کشتی", limit=10, project_id=1, directing_style="balanced")
        self.assertNotIn("کتابچه سبک کارگردانی آموخته‌شده", sys_off)
        self.assertNotIn("الگوی ساختاری و ریتم", sys_off)

    def test_budget_safe_visual_exemplar_gating_and_no_base_ref_mutation(self):
        # Create 3 base refs (must remain untouched)
        base_refs = []
        for i in range(1, 4):
            rp = skill_loader.REFS_DIR / f"ref_{i}.jpg"
            rp.write_bytes(_png_bytes(64, 64, (255, 255, 255)))
            base_refs.append(str(rp))

        # Seed a captioned sample image for a slave-abolition farm scene
        sid = db.ex(
            "INSERT INTO episode_samples(project_id,title,narration_text,decoupage_text,enabled,created_at) VALUES(1,'الغای بردگی','','',1,?)",
            (db.now(),),
        )
        ex_img = self._root / "sample_farm.png"
        ex_img.write_bytes(_png_bytes(128, 72, (255, 255, 255)))
        db.ex(
            "INSERT INTO sample_images(sample_id,path,caption,plan_number,created_at) VALUES(?,?,?,?,?)",
            (sid, str(ex_img), "مدیوم شات شخصیت سیاه‌پوست با بیل در مزرعه پنبه کنار کارگر", 1, db.now()),
        )

        # 1) Unrelated query returns None (no random exemplar clutter!)
        self.assertIsNone(
            memory.retrieve_visual_exemplar(1, "موشک فضایی در کهکشان مریخ", min_similarity=0.20)
        )
        # 2) High-similarity query returns the sample image
        hit = memory.retrieve_visual_exemplar(
            1,
            "شخصیت سیاه‌پوست با بیل در مزرعه پنبه ایستاده است",
            min_similarity=0.20,
        )
        self.assertIsNotNone(hit)
        self.assertEqual(hit["path"], str(ex_img))

        # 3) End-to-end through QueueRunner._process: attaches exemplar cleanly when len(extra_refs) <= 2
        db.ex("INSERT INTO accounts(kind,name,enabled,status,logged_in,priority) VALUES('api','a1',1,'ok',1,0)")
        ep_dir = self._root / "out" / "ep_ex"
        ep_dir.mkdir(parents=True, exist_ok=True)
        eid = db.ex(
            "INSERT INTO episodes(project_id,name,folder,created_at,mode,status) VALUES(1,'TestEx',?,?,'direct','running')",
            (str(ep_dir), db.now()),
        )
        pid = db.ex(
            "INSERT INTO plans(episode_id,number,narration,decoupage_text,frame_text,prompt_en,status) VALUES(?,1,?,?,?,?,?)",
            (
                eid,
                "سیاه‌پوست با بیل در مزرعه پنبه",
                "مدیوم شات شخصیت سیاه‌پوست با بیل در مزرعه پنبه کنار کارگر",
                "شخصیت سیاه‌پوست با بیل در مزرعه پنبه",
                "Medium shot of Black worker with shovel in cotton farm",
                "pending",
            ),
        )
        iid = db.ex("INSERT INTO images(plan_id,idx,status,updated_at) VALUES(?,1,'pending',?)", (pid, db.now()))
        jid = db.ex("INSERT INTO jobs(image_id,state,created_at) VALUES(?,'running',?)", (iid, db.now()))

        captured: list[dict] = []
        qr = queue_mod.QueueRunner()
        orig_make = pool.make_provider
        pool.make_provider = lambda p, acct, s: _CaptureProvider(acct, s, captured)
        try:
            with patch.object(skill_loader, "get_refs", return_value=list(base_refs)):
                asyncio.run(qr._process({"id": jid, "image_id": iid, "attempts": 0}))
        finally:
            pool.make_provider = orig_make

        self.assertEqual(len(captured), 1)
        cap = captured[0]
        # Base refs untouched, extra_refs NOT polluted, exemplar passed in dedicated slot!
        self.assertEqual(cap["settings"]["base_ref_paths"], base_refs)
        self.assertEqual(cap["settings"]["extra_ref_paths"], [])
        self.assertEqual(cap["settings"]["exemplar_ref_path"], str(ex_img))
        self.assertIn("[STYLE EXEMPLAR ONLY:", cap["prompt"])
        # Ref paths list passed to generate_image still only has base_refs (exemplar handled separately)
        self.assertEqual(cap["ref_paths"], base_refs)

        # 4) When len(extra_refs) >= 3, exemplar MUST NOT be attached (budget cap!)
        for idx_c in range(1, 4):
            cp = self._root / f"c{idx_c}.png"
            cp.write_bytes(_png_bytes(32, 32))
            db.ex(
                "INSERT INTO episode_characters(episode_id,name,tag,english_tag,description,path,created_at) VALUES(?,?,?,?,?,?,?)",
                (eid, f"کاراکتر{idx_c}", f"c{idx_c}", f"c{idx_c}", "", str(cp), db.now()),
            )
        iid2 = db.ex("INSERT INTO images(plan_id,idx,status,updated_at) VALUES(?,2,'pending',?)", (pid, db.now()))
        jid2 = db.ex("INSERT INTO jobs(image_id,state,created_at) VALUES(?,'running',?)", (iid2, db.now()))
        captured.clear()
        pool.make_provider = lambda p, acct, s: _CaptureProvider(acct, s, captured)
        try:
            with patch.object(skill_loader, "get_refs", return_value=list(base_refs)):
                asyncio.run(qr._process({"id": jid2, "image_id": iid2, "attempts": 0}))
        finally:
            pool.make_provider = orig_make

        self.assertEqual(len(captured), 1)
        self.assertEqual(len(captured[0]["settings"]["extra_ref_paths"]), 3)
        self.assertEqual(captured[0]["settings"]["exemplar_ref_path"], "")
        self.assertNotIn("[STYLE EXEMPLAR ONLY:", captured[0]["prompt"])

        # 5) When visual_exemplar_enabled=False or continuity_ref is present, exemplar is NOT attached
        db.ex("DELETE FROM episode_characters WHERE episode_id=?", (eid,))
        db.set_settings({"visual_exemplar_enabled": False})
        iid3 = db.ex("INSERT INTO images(plan_id,idx,status,updated_at) VALUES(?,3,'pending',?)", (pid, db.now()))
        jid3 = db.ex("INSERT INTO jobs(image_id,state,created_at) VALUES(?,'running',?)", (iid3, db.now()))
        captured.clear()
        pool.make_provider = lambda p, acct, s: _CaptureProvider(acct, s, captured)
        try:
            with patch.object(skill_loader, "get_refs", return_value=list(base_refs)):
                asyncio.run(qr._process({"id": jid3, "image_id": iid3, "attempts": 0}))
        finally:
            pool.make_provider = orig_make
        self.assertEqual(captured[0]["settings"]["exemplar_ref_path"], "")

        # Re-enable exemplar, set continuity_ref_path -> must still suppress exemplar
        db.set_settings({"visual_exemplar_enabled": True})
        cont_p = self._root / "cont.png"
        cont_p.write_bytes(_png_bytes(64, 36))
        iid4 = db.ex(
            "INSERT INTO images(plan_id,idx,status,continuity_ref_path,updated_at) VALUES(?,4,'pending',?,?)",
            (pid, str(cont_p), db.now()),
        )
        jid4 = db.ex("INSERT INTO jobs(image_id,state,created_at) VALUES(?,'running',?)", (iid4, db.now()))
        captured.clear()
        pool.make_provider = lambda p, acct, s: _CaptureProvider(acct, s, captured)
        try:
            with patch.object(skill_loader, "get_refs", return_value=list(base_refs)):
                asyncio.run(qr._process({"id": jid4, "image_id": iid4, "attempts": 0}))
        finally:
            pool.make_provider = orig_make
        self.assertEqual(captured[0]["settings"]["continuity_ref_path"], str(cont_p))
        self.assertEqual(captured[0]["settings"]["exemplar_ref_path"], "")

    def test_queue_premiere_auto_open_preserves_29_97_fps(self):
        ep_dir = self._root / "out" / "ep_auto_pr"
        p_dir = ep_dir / "Plan_01"
        p_dir.mkdir(parents=True, exist_ok=True)
        img_p = p_dir / "1.png"
        img_p.write_bytes(_png_bytes(640, 360))
        eid = db.ex(
            "INSERT INTO episodes(project_id,name,folder,created_at,mode,status) VALUES(1,'AutoPr',?,?,'direct','running')",
            (str(ep_dir), db.now()),
        )
        pid = db.ex("INSERT INTO plans(episode_id,number,frame_text,status) VALUES(?,1,'scene','running')", (eid,))
        db.ex("INSERT INTO images(plan_id,idx,path,status,updated_at) VALUES(?,1,?,'done',?)", (pid, str(img_p), db.now()))
        db.set_settings({"premiere_auto_open": True, "premiere_fps": 29.97})

        seen_fps: list[float] = []
        from backend.pipeline import premiere as pr_mod
        orig_build = pr_mod.build_premiere_xml

        def _spy_build(*args, **kwargs):
            seen_fps.append(kwargs.get("fps"))
            return orig_build(*args, **kwargs)

        with patch.object(pr_mod, "build_premiere_xml", side_effect=_spy_build), \
             patch.object(pr_mod, "launch_premiere", return_value={"name": "Premiere Pro"}):
            queue_mod.refresh_status(pid, eid)

        self.assertEqual(len(seen_fps), 1)
        self.assertAlmostEqual(float(seen_fps[0]), 29.97, places=2)

    def test_explicit_mention_longest_span_zwnj_and_no_prefix_leakage(self):
        def _mk(idx: int, name: str, eng: str, aliases: str, auto_match: int):
            p = self._root / f"char_{idx}.png"
            p.write_bytes(_png_bytes(32, 32))
            return {
                "id": idx,
                "scope": "project",
                "auto_match": auto_match,
                "name": name,
                "tag": name,
                "english_tag": eng,
                "aliases": aliases,
                "path": str(p),
            }

        assets = [
            _mk(1, "سیاهپوست", "black_character", "سیاه\u200cپوست، کاکا سیاه", 1),
            _mk(2, "مرد", "man", "مرد معمولی", 0),
            _mk(3, "مردم", "crowd", "جمعیت", 0),
            _mk(4, "مردم سیاهپوست", "black_crowd", "جمعیت سیاهپوست", 0),
            _mk(5, "سیاهپوست بدون لباس", "black_shirtless", "برده برهنه", 0),
            _mk(6, "سرباز", "soldier", "سرباز آمریکایی", 0),
            _mk(7, "سرباز هیکلی", "bulky_soldier", "سرباز درشت", 0),
            _mk(8, "پلیس آمریکایی", "us_police", "پلیس، مامور پلیس", 0),
            _mk(9, "پلیس هیکلی", "bulky_police", "پلیس درشت", 0),
            _mk(10, "عمو سام", "uncle_sam", "عموسام، Uncle Sam", 1),
        ]

        cases = [
            ("نمای واید از @مردم در خیابان", ["مردم"]),
            ("نمای واید از @مردم سیاه\u200cپوست در میدان", ["مردم سیاهپوست"]),
            ("مدیوم شات از @سرباز هیکلی کنار دروازه", ["سرباز هیکلی"]),
            ("کلوزآپ از @پلیس هیکلی با باتوم", ["پلیس هیکلی"]),
            ("مدیوم از @پلیس امریکایی کنار خیابان", ["پلیس آمریکایی"]),
            ("نمای ساحل با @سیاه\u200cپوست بدون لباس کنار عموسام", ["سیاهپوست بدون لباس", "عمو سام"]),
        ]
        for text, expected in cases:
            got_q = [c["name"] for c in queue_mod.select_plan_characters(assets, {"decoupage_text": text}, [])]
            got_d = [c["name"] for c in decoupage._filter_chars_for_episode(assets, [{"decoupage_text": text}])]
            self.assertEqual(set(got_q), set(expected), f"queue mismatch for {text!r}: {got_q}")
            self.assertEqual(set(got_d), set(expected), f"decoupage mismatch for {text!r}: {got_d}")

    def test_rules_block_combined_does_not_starve_image_scope_under_tight_limit(self):
        for i in range(1, 6):
            db.ex(
                "INSERT INTO rules(project_id,type,scope,text,weight,enabled,created_at) VALUES(1,'do','decoupage',?,3,1,?)",
                (f"قانون دکوپاژ {i}", db.now()),
            )
        for i in range(1, 4):
            db.ex(
                "INSERT INTO rules(project_id,type,scope,text,weight,enabled,created_at) VALUES(1,'dont','image',?,3,1,?)",
                (f"قانون تصویر {i}", db.now()),
            )
        db.ex(
            "INSERT INTO rules(project_id,type,scope,text,weight,enabled,created_at) VALUES(1,'do','both','قانون مشترک',5,1,?)",
            (db.now(),),
        )
        out = prompt_mod.rules_block_combined(("decoupage", "image"), limit=4, project_id=1)
        self.assertEqual(out.count("قانون مشترک"), 1)
        self.assertIn("قانون تصویر", out)
        self.assertIn("قانون دکوپاژ", out)

    def test_providers_place_exemplar_last_and_label_explicitly(self):
        from backend.providers.api_provider import OpenAIAPIProvider
        from backend.providers.gemini_provider import GeminiAPIProvider
        from backend.providers.web_provider import WebProvider

        ref1 = self._root / "ref_1.jpg"
        ex1 = self._root / "exemplar_farm.png"
        ref1.write_bytes(_png_bytes(64, 36))
        ex1.write_bytes(_png_bytes(64, 36))

        # 1) OpenAIAPIProvider
        api_seen = {}

        class _FakeOpenAIClient:
            class images:
                @staticmethod
                async def edit(**kwargs):
                    import base64
                    api_seen["prompt"] = kwargs["prompt"]
                    api_seen["files"] = [Path(f.name).name for f in kwargs["image"]]

                    class _Item:
                        b64_json = base64.b64encode(_png_bytes(128, 72)).decode("ascii")
                        url = None

                    class _Resp:
                        data = [_Item()]

                    return _Resp()

        ap = OpenAIAPIProvider({"api_key": "sk-test"}, {"exemplar_ref_path": str(ex1), "crop_16_9": False})
        ap.client = _FakeOpenAIClient()
        asyncio.run(ap.generate_image("Scene prompt", [str(ref1)], self._root / "out_api.png"))
        self.assertEqual(api_seen["files"], ["ref_1.jpg", "exemplar_farm.png"])
        self.assertIn("[STYLE EXEMPLAR: Image 2 is ONLY a secondary style exemplar", api_seen["prompt"])

        # 2) GeminiAPIProvider
        gem_seen = {}

        class _FakeGeminiClient:
            class interactions:
                @staticmethod
                def create(**kwargs):
                    gem_seen["input"] = kwargs["input"]

                    class _OutImg:
                        data = _png_bytes(128, 72)

                    class _Resp:
                        output_image = _OutImg()

                    return _Resp()

        gp = object.__new__(GeminiAPIProvider)
        gp.account = {"api_key": "gm-test"}
        gp.settings = {"exemplar_ref_path": str(ex1), "crop_16_9": False}
        gp.client = _FakeGeminiClient()
        asyncio.run(gp.generate_image("Scene prompt", [str(ref1)], self._root / "out_gem.png"))
        img_parts = [p for p in gem_seen["input"] if p.get("type") == "image"]
        txt_part = next(p["text"] for p in gem_seen["input"] if p.get("type") == "text")
        self.assertEqual(len(img_parts), 2)
        self.assertIn("[STYLE EXEMPLAR: Image 2 is ONLY a secondary style exemplar", txt_part)

        # 3) WebProvider: exemplar must be LAST in uploads, labeled by filename, and excluded from sync
        web_seen = {}
        wp = WebProvider(
            {"id": 1, "name": "w1"},
            {
                "project_id": 1,
                "project_name": "TestProj",
                "english_slug": "testproj",
                "base_ref_paths": [str(ref1)],
                "exemplar_ref_path": str(ex1),
                "web_reuse_refs_in_chat": False,
                "crop_16_9": False,
            },
        )

        class _FakePage:
            url = "https://chatgpt.com/c/test"

            async def evaluate(self, *a, **kw):
                return {"srcs": [], "asst": 0}

            def locator(self, *a, **kw):
                class _Loc:
                    async def count(self):
                        return 0
                return _Loc()

            async def wait_for_timeout(self, ms):
                pass

            async def close(self):
                pass

        async def _fake_new_chat(**kw):
            return _FakePage()

        async def _fake_send(page, text, files=None):
            web_seen["prompt"] = text
            web_seen["files"] = [Path(f).name for f in (files or [])]

        async def _fake_find(page, **kw):
            return {"src": "https://img/test.png", "width": 1024}

        async def _fake_fetch(page, src):
            return _png_bytes(128, 72)

        async def _fake_noop(*a, **kw):
            return None

        wp._new_chat = _fake_new_chat
        wp._send = _fake_send
        wp._find_generated_image = _fake_find
        wp._fetch = _fake_fetch
        wp._check_blockers = _fake_noop
        wp._save_session = _fake_noop

        orig_time = __import__("time").time
        ticks = iter([100.0, 100.5, 101.0, 105.0, 106.0, 107.0])
        with patch("backend.providers.web_provider.time.time", side_effect=lambda: next(ticks, orig_time() + 1000)):
            asyncio.run(wp.generate_image("Scene prompt", [str(ref1)], self._root / "out_web.png"))

        self.assertEqual(web_seen["files"][-1], "exemplar_farm.png")
        self.assertEqual(len(web_seen["files"]), 2)
        self.assertIn("[STYLE EXEMPLAR FILE: The directly attached reference (exemplar_farm.png)", web_seen["prompt"])
        sync_row = db.one("SELECT uploaded_extra_refs FROM chatgpt_project_sync WHERE account_id=1 AND project_id=1")
        self.assertIsNone(sync_row)


if __name__ == "__main__":
    unittest.main()
