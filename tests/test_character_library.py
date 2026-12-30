import io
import os
import shutil
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient
from PIL import Image

os.environ["DECOUPAGE_TEST_MODE"] = "1"

from backend import app as app_mod
from backend import db, skill_loader
from backend.pipeline import queue as queue_mod


def _png_bytes(w: int = 64, h: int = 64, color=(255, 255, 255)) -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", (w, h), color).save(buf, format="PNG")
    return buf.getvalue()


class TestCharacterLibrary(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self._root = Path(self._tmp.name)
        self._orig_db = db.DB_PATH
        self._orig_refs = app_mod.REFS_DIR
        self._orig_sk_refs = skill_loader.REFS_DIR
        self._orig_mcp = app_mod.mcp_server.MCP_MEMORY_DIR
        db.DB_PATH = self._root / "test.db"
        refs_dir = self._root / "refs"
        refs_dir.mkdir(parents=True, exist_ok=True)
        app_mod.REFS_DIR = refs_dir
        skill_loader.REFS_DIR = refs_dir
        app_mod.mcp_server.MCP_MEMORY_DIR = self._root / "mcp_mem"
        db._conn = None
        db.conn()
        self.client = TestClient(app_mod.app)
        self.pid = db.ex(
            "INSERT INTO projects(name, output_dir, created_at) VALUES(?,?,?)",
            ("تست کتابخانه", str(self._root / "out"), db.now()),
        )

    def tearDown(self):
        if db._conn is not None:
            db._conn.close()
            db._conn = None
        db.DB_PATH = self._orig_db
        app_mod.REFS_DIR = self._orig_refs
        skill_loader.REFS_DIR = self._orig_sk_refs
        app_mod.mcp_server.MCP_MEMORY_DIR = self._orig_mcp
        self._tmp.cleanup()

    def test_project_assets_crud_and_scope_priority_dedup(self):
        r = self.client.post(
            f"/api/projects/{self.pid}/assets",
            data={
                "name": "عمو سام",
                "tag": "عمو سام",
                "kind": "character",
                "aliases": "عموسام، Uncle Sam",
                "description": "شیت پروژه",
                "auto_match": "true",
            },
            files={"file": ("sam.png", _png_bytes(48, 48), "image/png")},
        )
        self.assertEqual(r.status_code, 200, r.text)
        assets = r.json()
        self.assertEqual(len(assets), 1)
        self.assertEqual(assets[0]["scope"], "project")
        self.assertEqual(assets[0]["aliases"], "عموسام، Uncle Sam")
        self.assertTrue(assets[0]["auto_match"])

        # Add episode + series asset with fused tag 'عموسام' -> must dedup cleanly
        sid = db.ex("INSERT INTO series(project_id, name, created_at) VALUES(?,?,?)", (self.pid, "فصل 1", db.now()))
        eid = db.ex(
            "INSERT INTO episodes(name, created_at, folder, mode, status, project_id, series_id) VALUES(?,?,?,?,?,?,?)",
            ("قسمت 1", db.now(), str(self._root / "ep1"), "direct", "draft", self.pid, sid),
        )
        rs = self.client.post(
            f"/api/series/{sid}/assets",
            data={"name": "عموسام", "tag": "عموسام", "description": "شیت سری", "auto_match": "true"},
            files={"file": ("sam_s.png", _png_bytes(48, 48), "image/png")},
        )
        self.assertEqual(rs.status_code, 200, rs.text)

        # Effective characters: series overrides project via _norm_asset_key
        eff = app_mod._load_effective_episode_characters(eid)
        self.assertEqual(len(eff), 1)
        self.assertEqual(eff[0]["scope"], "series")

        # Episode override wins over both series and project
        re_up = self.client.post(
            f"/api/episodes/{eid}/characters",
            data={"name": "عمو سام", "tag": "عمو سام", "description": "شیت قسمت", "auto_match": "true"},
            files={"file": ("sam_e.png", _png_bytes(48, 48), "image/png")},
        )
        self.assertEqual(re_up.status_code, 200, re_up.text)
        eff2 = app_mod._load_effective_episode_characters(eid)
        self.assertEqual(len(eff2), 1)
        self.assertEqual(eff2[0]["scope"], "episode")

        # Delete project asset cleans up DB + file
        pa_id = assets[0]["id"]
        old_path = Path(db.one("SELECT path FROM project_assets WHERE id=?", (pa_id,))["path"])
        self.assertTrue(old_path.is_file())
        rd = self.client.delete(f"/api/project_assets/{pa_id}")
        self.assertEqual(rd.status_code, 200)
        self.assertEqual(rd.json(), [])
        self.assertFalse(old_path.is_file())

    def test_matching_auto_match_manual_dedup_digits_suffix_and_narration_isolation(self):
        files = []
        for i in range(6):
            fp = self._root / f"c{i}.png"
            fp.write_bytes(_png_bytes(32, 32))
            files.append(str(fp))

        chars = [
            {
                "id": 1,
                "name": "کلمب",
                "tag": "کلمب",
                "english_tag": "columbus",
                "aliases": "کریستف، کریستف کلمب، Columbus",
                "scope": "project",
                "auto_match": 1,
                "path": files[0],
            },
            {
                "id": 2,
                "name": "سرباز",
                "tag": "سرباز",
                "english_tag": "soldier",
                "aliases": "soldiers",
                "scope": "project",
                "auto_match": 0,  # manual @tag-only!
                "path": files[1],
            },
            {
                "id": 3,
                "name": "آسیای شرقی2",
                "tag": "eastasia2",
                "english_tag": "eastasia2",
                "aliases": "",
                "scope": "project",
                "auto_match": 1,
                "path": files[2],
            },
            {
                "id": 4,
                "name": "صدام",
                "tag": "صدام",
                "english_tag": "saddam",
                "aliases": "",
                "scope": "project",
                "auto_match": 1,
                "path": files[3],
            },
            {
                "id": 5,
                "name": "سرخ‌پوست",
                "tag": "native",
                "english_tag": "native",
                "aliases": "",
                "scope": "episode",
                "auto_match": 1,
                "path": files[4],
            },
        ]

        # Plain word 'سرباز' must NOT match when auto_match=0; 'کریستف' & 'صدامی' & 'آسیای شرقی' DO match;
        # 'سرخ‌پوست' in narration only must NOT leak when decoupage_text is present.
        p1 = {
            "number": 1,
            "narration": "سرخ‌پوست‌ها در ساحل بودند",
            "decoupage_text": "یک سرباز و یک صدامی و کریستف و مرد آسیای شرقی",
            "frame_text": "",
            "prompt_en": "",
        }
        p_native = {
            "number": 9,
            "narration": "",
            "decoupage_text": "نمای کلی از سرخ‌پوست‌ها",
            "frame_text": "",
            "prompt_en": "",
        }
        chosen1 = queue_mod.select_plan_characters(chars, p1, [p1, p_native])
        names1 = {c["name"] for c in chosen1}
        self.assertIn("کلمب", names1)
        self.assertIn("صدام", names1)
        self.assertIn("آسیای شرقی2", names1)
        self.assertNotIn("سرباز", names1)
        self.assertNotIn("سرخ‌پوست", names1)

        # Explicit @سرباز DOES match even with auto_match=0
        p2 = {
            "number": 2,
            "narration": "",
            "decoupage_text": "نمای بسته از @سرباز در خیابان",
            "frame_text": "",
            "prompt_en": "",
        }
        chosen2 = queue_mod.select_plan_characters(chars, p2, [p1, p2])
        self.assertIn("سرباز", {c["name"] for c in chosen2})

        # English plural matching works ('soldiers' -> alias/english_tag 'soldier')
        chars_en = [{**chars[1], "auto_match": 1}]
        p3 = {"number": 3, "narration": "", "decoupage_text": "", "frame_text": "", "prompt_en": "two soldiers marching"}
        self.assertEqual([c["name"] for c in queue_mod.select_plan_characters(chars_en, p3, [p3])], ["سرباز"])

    def test_bulk_upload_cleanup_generic_manual_and_dedup(self):
        r = self.client.post(
            f"/api/projects/{self.pid}/assets/bulk",
            files=[
                ("files", ("سرباز.png.jpg", _png_bytes(32, 32), "image/jpeg")),
                ("files", ("کلمب.png", _png_bytes(32, 32), "image/png")),
                ("files", ("کلمب.jpg", _png_bytes(32, 32), "image/jpeg")),  # duplicate normalized name
                ("files", ("Thumbs.db", b"garbage", "application/octet-stream")),
            ],
        )
        self.assertEqual(r.status_code, 200, r.text)
        data = r.json()
        self.assertEqual(data["added"], 2)
        self.assertEqual(data["skipped"], 2)
        by_name = {a["name"]: a for a in data["assets"]}
        self.assertIn("سرباز", by_name)
        self.assertFalse(by_name["سرباز"]["auto_match"])  # generic archetype -> manual @tag-only
        self.assertIn("کلمب", by_name)
        self.assertTrue(by_name["کلمب"]["auto_match"])

    def test_zip_pack_export_import_roundtrip(self):
        self.client.post(
            f"/api/projects/{self.pid}/assets",
            data={
                "name": "کلمب",
                "tag": "کلمب",
                "aliases": "کریستف، Columbus",
                "description": "کاپیتان کشتی",
                "auto_match": "true",
            },
            files={"file": ("columbus.png", _png_bytes(40, 40, (240, 240, 240)), "image/png")},
        )
        exp_resp = self.client.get(f"/api/projects/{self.pid}/assets/export_pack")
        self.assertEqual(exp_resp.status_code, 200)
        self.assertIn("application/zip", exp_resp.headers.get("content-type", ""))
        pack_bytes = exp_resp.content
        with zipfile.ZipFile(io.BytesIO(pack_bytes)) as zf:
            self.assertIn("manifest.json", zf.namelist())

        pid2 = db.ex(
            "INSERT INTO projects(name, output_dir, created_at) VALUES(?,?,?)",
            ("پروژه سیستم دوم", str(self._root / "out2"), db.now()),
        )
        imp_resp = self.client.post(
            f"/api/projects/{pid2}/assets/import_pack",
            files={"file": ("pack.zip", pack_bytes, "application/zip")},
        )
        self.assertEqual(imp_resp.status_code, 200, imp_resp.text)
        imp = imp_resp.json()
        self.assertEqual(imp["added"], 1)
        self.assertEqual(imp["updated"], 0)
        got = imp["assets"][0]
        self.assertEqual(got["name"], "کلمب")
        self.assertEqual(got["aliases"], "کریستف، Columbus")
        self.assertEqual(got["description"], "کاپیتان کشتی")
        self.assertTrue(got["auto_match"])

        # Re-importing updates idempotently (added=0, updated=1)
        imp2 = self.client.post(
            f"/api/projects/{pid2}/assets/import_pack",
            files={"file": ("pack.zip", pack_bytes, "application/zip")},
        ).json()
        self.assertEqual(imp2["added"], 0)
        self.assertEqual(imp2["updated"], 1)

    def test_self_heal_downscale_and_cleanup_on_delete(self):
        # 1) Staged extra ref >1024px is downscaled inside named/extras while original stays intact
        big = self._root / "big_char.png"
        big.write_bytes(_png_bytes(1600, 1200, (255, 255, 255)))
        with patch.object(skill_loader, "project_refs_dir", return_value=self._root / "proj_refs"):
            paths, _ = skill_loader.prepare_named_extra_refs(
                self.pid, [{"path": str(big), "tag": "big"}], english_slug="tp", monochrome_guard=False
            )
        with Image.open(paths[0]) as sim:
            self.assertEqual(max(sim.size), 1024)
        with Image.open(big) as oim:
            self.assertEqual(oim.size, (1600, 1200))

        # 2) Self-healing fixes moved path in project_assets
        pc_dir = skill_loader.REFS_DIR / f"project_{self.pid}_chars"
        pc_dir.mkdir(parents=True, exist_ok=True)
        local_f = pc_dir / "moved_hero.png"
        local_f.write_bytes(_png_bytes(32, 32))
        pa_id = db.ex(
            "INSERT INTO project_assets(project_id,kind,name,tag,english_tag,aliases,description,auto_match,path,created_at) VALUES(?,?,?,?,?,?,?,?,?,?)",
            (self.pid, "character", "قهرمان", "قهرمان", "hero", "", "", 1, r"D:\old_pc\moved_hero.png", db.now()),
        )
        skill_loader.ensure_defaults()
        healed = db.one("SELECT path FROM project_assets WHERE id=?", (pa_id,))["path"]
        self.assertEqual(Path(healed), local_f)

        # 3) delete_episode & delete_project remove character directories
        eid = db.ex(
            "INSERT INTO episodes(name, created_at, folder, mode, status, project_id) VALUES(?,?,?,?,?,?)",
            ("Ep Del", db.now(), str(self._root / "ep_del"), "direct", "draft", self.pid),
        )
        ep_dir = skill_loader.REFS_DIR / f"episode_{eid}"
        ep_dir.mkdir(parents=True, exist_ok=True)
        (ep_dir / "c.png").write_bytes(_png_bytes(16, 16))
        self.client.delete(f"/api/episodes/{eid}")
        self.assertFalse(ep_dir.exists())

        # Create a second project so delete_project is allowed
        db.ex("INSERT INTO projects(name, output_dir, created_at) VALUES(?,?,?)", ("Keep", str(self._root / "k"), db.now()))
        self.client.delete(f"/api/projects/{self.pid}")
        self.assertFalse(pc_dir.exists())


if __name__ == "__main__":
    unittest.main()
