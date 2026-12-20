"""Unit tests for ARA AGENT v2.0 4-pillar intelligence upgrade."""
from __future__ import annotations

import asyncio
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient
from PIL import Image, ImageDraw

from backend import app as app_mod, db, mcp_server
from backend.pipeline import decoupage, memory, visual_qa
from backend.providers import account_pool as pool


class _FakeLLMProvider:
    def __init__(self, responses: list[str]):
        self._responses = list(responses)
        self.calls: list[tuple[str, str]] = []

    async def generate_text(self, system: str, user: str) -> str:
        self.calls.append((system, user))
        if self._responses:
            return self._responses.pop(0)
        return ""


class AgentIntelligenceTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.tmp_path = Path(self.tmp.name)
        self.orig_db_path = db.DB_PATH
        self.orig_conn = db._conn
        db.DB_PATH = self.tmp_path / "test_ai.db"
        db._conn = None
        db.conn()
        os.environ["DECOUPAGE_TEST_MODE"] = "1"
        self.orig_mem_dir = mcp_server.MCP_MEMORY_DIR
        mcp_server.MCP_MEMORY_DIR = self.tmp_path / "mcp_memory"

    def tearDown(self):
        try:
            if db._conn is not None:
                db._conn.close()
        except Exception:
            pass
        db._conn = self.orig_conn
        db.DB_PATH = self.orig_db_path
        mcp_server.MCP_MEMORY_DIR = self.orig_mem_dir
        self.tmp.cleanup()

    def test_semantic_memory_retrieval_ranks_relevant_approved_examples(self):
        ep_id = db.ex(
            "INSERT INTO episodes(project_id,name,created_at,mode,status) VALUES(1,'ep1',?,'direct','done')",
            (db.now(),),
        )
        p_lib = db.ex(
            "INSERT INTO plans(episode_id,number,narration,frame_text,prompt_en,status) "
            "VALUES(?,1,'کتابخانه قدیمی و فانوس گرم','نمای نزدیک کتابخانه تاریک','old dark library lantern warm light','done')",
            (ep_id,),
        )
        p_sea = db.ex(
            "INSERT INTO plans(episode_id,number,narration,frame_text,prompt_en,status) "
            "VALUES(?,2,'کشتی چوبی در طوفان دریا','کشتی میان امواج خروشان','wooden ship stormy ocean waves','done')",
            (ep_id,),
        )
        # Insert library FIRST (older) and sea SECOND (newer)
        db.ex("INSERT INTO images(plan_id,idx,status,review,updated_at) VALUES(?,1,'done','approved',?)", (p_lib, db.now()))
        db.ex("INSERT INTO images(plan_id,idx,status,review,updated_at) VALUES(?,1,'done','approved',?)", (p_sea, db.now()))

        ranked = memory.retrieve_relevant_approved_examples(1, query_text="یک کتابخانه قدیمی با نور فانوس", limit=2)
        self.assertEqual(len(ranked), 2)
        self.assertIn("library", ranked[0]["prompt_en"])
        self.assertGreater(ranked[0]["similarity"], ranked[1]["similarity"])

    def test_visual_bible_extraction_and_critic_pass(self):
        plans = [
            {"number": 1, "narration": "قهرمان با کت آبی وارد ایستگاه قطار می‌شود", "frame_text": "", "prompt_en": ""},
            {"number": 2, "narration": "ساعت ایستگاه زنگ می‌زند و همه می‌دوند", "frame_text": "", "prompt_en": ""},
        ]
        fake = _FakeLLMProvider([
            "- کت آبی و کلاه خاکستری برای @hero\n- پالت رنگ آبی و کهربایی",
            json.dumps([
                {"shot": 1, "mood": "معمایی", "prompt_fa": "نمای باز ایستگاه", "prompt_en": "wide shot station @hero"},
                {"shot": 2, "mood": "پرتنش", "prompt_fa": "نمای نزدیک ساعت", "prompt_en": "close up clock"},
            ]),
            json.dumps([
                {"shot": 1, "mood": "معمایی", "prompt_fa": "نمای باز ایستگاه مه‌آلود", "prompt_en": "wide establishing foggy station @hero blue coat"},
                {"shot": 2, "mood": "پرتنش", "prompt_fa": "نمای بسته از ساعت ایستگاه", "prompt_en": "extreme close up brass station clock"},
            ]),
        ])
        vb = asyncio.run(decoupage.extract_episode_visual_bible(fake, plans, characters=[{"name": "Hero", "tag": "hero"}], project_id=1))
        self.assertIn("کت آبی", vb)

        merged = asyncio.run(
            decoupage.generate_prompts_for_plans(
                fake,
                plans,
                limit=10,
                project_id=1,
                directing_style="smart",
                visual_bible=vb,
                run_critic=True,
            )
        )
        self.assertEqual(len(merged), 2)
        self.assertIn("foggy station", merged[0]["prompt_en"])
        self.assertIn("extreme close up", merged[1]["prompt_en"])

    def test_local_technical_qa_detects_blank_vs_detailed_image_and_api_endpoint(self):
        blank_path = self.tmp_path / "blank.png"
        Image.new("RGB", (640, 360), color=(255, 255, 255)).save(blank_path)
        qa_blank = visual_qa.local_technical_qa(blank_path, 1920, 1080)
        self.assertLess(qa_blank["score"], 5.0)
        self.assertIn("flat_blank", qa_blank["issues"])

        good_path = self.tmp_path / "good.png"
        img = Image.new("RGB", (1024, 576), color=(20, 40, 70))
        draw = ImageDraw.Draw(img)
        for i in range(0, 1024, 48):
            draw.rectangle([i, 40 + (i % 120), i + 28, 420], fill=(20 + (i % 200), 160, 140))
            draw.line([(i, 0), (1024 - i, 576)], fill=(250, 220, 120), width=3)
        img.save(good_path)
        qa_good = visual_qa.local_technical_qa(good_path, 1920, 1080)
        self.assertGreaterEqual(qa_good["score"], 8.0)

        # Verify POST /api/images/{iid}/qa persists score
        ep_id = db.ex(
            "INSERT INTO episodes(project_id,name,created_at,mode,status) VALUES(1,'qa_ep',?,'direct','done')",
            (db.now(),),
        )
        pl_id = db.ex(
            "INSERT INTO plans(episode_id,number,narration,frame_text,prompt_en,status) VALUES(?,1,'test','test','test','done')",
            (ep_id,),
        )
        img_id = db.ex(
            "INSERT INTO images(plan_id,idx,path,status,review,updated_at) VALUES(?,1,?,'done','pending',?)",
            (pl_id, str(good_path), db.now()),
        )
        client = TestClient(app_mod.app)
        with patch.object(visual_qa, "_api_vision_qa", return_value=None):
            r = client.post(f"/api/images/{img_id}/qa")
        self.assertEqual(r.status_code, 200, r.text)
        self.assertGreaterEqual(r.json()["qa"]["score"], 8.0)
        row = db.one("SELECT qa_score, qa_provider FROM images WHERE id=?", (img_id,))
        self.assertEqual(row["qa_provider"], "local_tech")
        self.assertGreaterEqual(row["qa_score"], 8.0)

    def test_account_health_score_and_pool_prioritization(self):
        a_bad = db.ex(
            "INSERT INTO accounts(kind,name,enabled,status,priority,images_done,fail_count,success_streak) "
            "VALUES('api','Unstable',1,'ok',0,2,8,0)"
        )
        a_good = db.ex(
            "INSERT INTO accounts(kind,name,enabled,status,priority,images_done,fail_count,success_streak) "
            "VALUES('api','Healthy',1,'ok',0,10,0,5)"
        )
        row_bad = db.one("SELECT * FROM accounts WHERE id=?", (a_bad,))
        row_good = db.one("SELECT * FROM accounts WHERE id=?", (a_good,))
        self.assertGreater(pool.account_health_score(row_good), pool.account_health_score(row_bad))

        picked = pool.pick("api")
        self.assertEqual(picked["id"], a_good)

        pool.mark_failure(a_good, "temp error")
        after_fail = db.one("SELECT fail_count, success_streak FROM accounts WHERE id=?", (a_good,))
        self.assertEqual(after_fail["fail_count"], 1)
        self.assertEqual(after_fail["success_streak"], 0)

    def test_mcp_server_all_10_tools_resources_and_config_endpoint(self):
        # Tools list must have all 10 tools
        tools_resp = mcp_server._handle_mcp_request({"jsonrpc": "2.0", "id": 1, "method": "tools/list"})
        tool_names = [t["name"] for t in tools_resp["result"]["tools"]]
        self.assertEqual(len(tool_names), 10)
        for expected in (
            "list_projects",
            "get_project_style_memory",
            "get_approved_visual_examples",
            "list_episodes",
            "get_episode_details",
            "update_plan",
            "list_episode_characters",
            "record_image_feedback",
            "get_accounts_report",
            "trigger_premiere_export",
        ):
            self.assertIn(expected, tool_names)

        # Call list_projects & get_accounts_report
        r_proj = mcp_server._handle_mcp_request({
            "jsonrpc": "2.0", "id": 2, "method": "tools/call",
            "params": {"name": "list_projects", "arguments": {}},
        })
        self.assertFalse(r_proj["result"].get("isError", False))
        self.assertGreaterEqual(len(json.loads(r_proj["result"]["content"][0]["text"])["projects"]), 1)

        r_accts = mcp_server._handle_mcp_request({
            "jsonrpc": "2.0", "id": 3, "method": "tools/call",
            "params": {"name": "get_accounts_report", "arguments": {}},
        })
        self.assertIn("accounts", json.loads(r_accts["result"]["content"][0]["text"]))

        # Verify GET /api/mcp/config
        client = TestClient(app_mod.app)
        cfg_res = client.get("/api/mcp/config")
        self.assertEqual(cfg_res.status_code, 200)
        cfg_data = cfg_res.json()
        self.assertEqual(cfg_data["tools_count"], 10)
        self.assertIn("ara-agent", cfg_data["config"]["mcpServers"])

        # Verify prompts/list and resources/list
        pr = mcp_server._handle_mcp_request({"jsonrpc": "2.0", "id": 4, "method": "prompts/list"})
        self.assertTrue(len(pr["result"]["prompts"]) >= 1)
        rr = mcp_server._handle_mcp_request({"jsonrpc": "2.0", "id": 5, "method": "resources/list"})
        self.assertTrue(any("ara://projects/" in x["uri"] for x in rr["result"]["resources"]))


if __name__ == "__main__":
    unittest.main()
