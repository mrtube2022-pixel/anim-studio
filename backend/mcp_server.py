"""Full Studio MCP Hub & zero-dependency stdio MCP server for ARA AGENT.

Exposes 10 studio tools, memory/visual-bible resources, and directing prompts
to local MCP clients (`python -m backend.mcp_server`), and keeps a JSON memory
snapshot under `data/mcp_memory/project_<id>_memory.json` synced on every
image review or style playbook update.
"""
from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any

from . import db
from .config import DATA_DIR, ROOT
from .pipeline import memory, premiere
from .pipeline.prompt import add_feedback_rule
from .providers import account_pool as pool

MCP_MEMORY_DIR = DATA_DIR / "mcp_memory"


def memory_file_path(project_id: int) -> Path:
    MCP_MEMORY_DIR.mkdir(parents=True, exist_ok=True)
    return MCP_MEMORY_DIR / f"project_{int(project_id)}_memory.json"


def build_mcp_client_config() -> dict[str, Any]:
    """Return a ready-to-paste `mcpServers` JSON configuration for MCP clients."""
    return {
        "mcpServers": {
            "ara-agent": {
                "command": sys.executable,
                "args": ["-m", "backend.mcp_server"],
                "cwd": str(ROOT),
            }
        }
    }


def build_project_agent_memory(project_id: int, approved_limit: int = 20, rejected_limit: int = 10) -> dict[str, Any]:
    proj = db.get_project(int(project_id))
    if not proj:
        return {
            "project_id": int(project_id),
            "project_name": "",
            "style_playbook": "",
            "style_playbook_enabled": False,
            "style_auto_grow": False,
            "approved_count": 0,
            "rejected_count": 0,
            "qa_evaluated_count": 0,
            "avg_qa_score": None,
            "approved_examples": [],
            "rejected_examples": [],
            "rules": [],
            "updated_at": db.now(),
        }

    approved_rows = db.q(
        "SELECT i.id AS image_id, i.plan_id, i.comment, i.qa_score, i.updated_at, "
        "p.number AS plan_number, p.narration, p.mood, p.frame_text, p.prompt_en, "
        "e.id AS episode_id, e.name AS episode_name "
        "FROM images i "
        "JOIN plans p ON p.id=i.plan_id "
        "JOIN episodes e ON e.id=p.episode_id "
        "WHERE e.project_id=? AND i.review='approved' "
        "ORDER BY i.id DESC LIMIT ?",
        (int(project_id), max(1, min(100, int(approved_limit)))),
    )
    rejected_rows = db.q(
        "SELECT i.id AS image_id, i.plan_id, i.comment, i.qa_score, i.updated_at, "
        "p.number AS plan_number, p.narration, p.mood, p.frame_text, p.prompt_en, "
        "e.id AS episode_id, e.name AS episode_name "
        "FROM images i "
        "JOIN plans p ON p.id=i.plan_id "
        "JOIN episodes e ON e.id=p.episode_id "
        "WHERE e.project_id=? AND i.review='rejected' "
        "ORDER BY i.id DESC LIMIT ?",
        (int(project_id), max(1, min(100, int(rejected_limit)))),
    )
    qa_stats = db.one(
        "SELECT COUNT(*) AS n, AVG(i.qa_score) AS avg_sc "
        "FROM images i JOIN plans p ON p.id=i.plan_id JOIN episodes e ON e.id=p.episode_id "
        "WHERE e.project_id=? AND i.qa_score IS NOT NULL",
        (int(project_id),),
    ) or {}
    rules_rows = db.q(
        "SELECT id, type, scope, text, weight, enabled, created_at "
        "FROM rules WHERE project_id=? AND enabled=1 "
        "ORDER BY weight DESC, id DESC LIMIT 50",
        (int(project_id),),
    )
    return {
        "project_id": int(project_id),
        "project_name": proj.get("name") or "",
        "english_slug": proj.get("english_slug") or "",
        "style_playbook": proj.get("style_playbook") or "",
        "style_playbook_enabled": bool(proj.get("style_playbook_enabled", True)),
        "style_auto_grow": bool(proj.get("style_auto_grow", True)),
        "style_playbook_updated_at": proj.get("style_playbook_updated_at"),
        "approved_count": len(approved_rows),
        "rejected_count": len(rejected_rows),
        "qa_evaluated_count": int(qa_stats.get("n") or 0),
        "avg_qa_score": round(float(qa_stats["avg_sc"]), 1) if qa_stats.get("avg_sc") is not None else None,
        "approved_examples": approved_rows,
        "rejected_examples": rejected_rows,
        "rules": rules_rows,
        "updated_at": db.now(),
    }


def export_project_agent_memory(project_id: int) -> dict[str, Any]:
    """Build and atomically persist a project's agent memory JSON for MCP consumers."""
    snapshot = build_project_agent_memory(project_id)
    target = memory_file_path(project_id)
    tmp = target.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(snapshot, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(target)
    return snapshot


# ---- Zero-dependency JSON-RPC 2.0 Stdio MCP Server (10 Studio Tools) -------

_TOOLS = [
    {
        "name": "list_projects",
        "description": "List all ARA AGENT projects with episode counts and dimensions.",
        "inputSchema": {"type": "object", "properties": {}},
    },
    {
        "name": "get_project_style_memory",
        "description": "Retrieve a project's style playbook, active do/dont rules, QA stats, and approved visual patterns.",
        "inputSchema": {
            "type": "object",
            "properties": {"project_id": {"type": "integer", "default": 1}},
        },
    },
    {
        "name": "get_approved_visual_examples",
        "description": "Semantically retrieve approved image prompts and plan metadata relevant to an optional query.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "project_id": {"type": "integer", "default": 1},
                "query": {"type": "string", "default": ""},
                "limit": {"type": "integer", "default": 15},
            },
        },
    },
    {
        "name": "list_episodes",
        "description": "List episodes of a project with status and plan counts.",
        "inputSchema": {
            "type": "object",
            "properties": {"project_id": {"type": "integer", "default": 1}},
        },
    },
    {
        "name": "get_episode_details",
        "description": "Get full episode details including visual_bible, plans, special characters, and image QA scores.",
        "inputSchema": {
            "type": "object",
            "properties": {"episode_id": {"type": "integer"}},
            "required": ["episode_id"],
        },
    },
    {
        "name": "update_plan",
        "description": "Safely update a single plan's narration, frame_text, prompt_en, or mood in-place without deleting images.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "plan_id": {"type": "integer"},
                "narration": {"type": "string"},
                "frame_text": {"type": "string"},
                "prompt_en": {"type": "string"},
                "mood": {"type": "string"},
            },
            "required": ["plan_id"],
        },
    },
    {
        "name": "list_episode_characters",
        "description": "List special tagged characters attached to an episode.",
        "inputSchema": {
            "type": "object",
            "properties": {"episode_id": {"type": "integer"}},
            "required": ["episode_id"],
        },
    },
    {
        "name": "record_image_feedback",
        "description": "Record approved/rejected feedback for an image and sync project rules and MCP memory.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "image_id": {"type": "integer"},
                "review": {"type": "string", "enum": ["approved", "rejected", "pending"]},
                "comment": {"type": "string", "default": ""},
            },
            "required": ["image_id", "review"],
        },
    },
    {
        "name": "get_accounts_report",
        "description": "Get account image generation counts, failure counts, average speed, and health scores.",
        "inputSchema": {"type": "object", "properties": {}},
    },
    {
        "name": "trigger_premiere_export",
        "description": "Build the Premiere Pro FCPXML timeline for an episode and return its file path and summary.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "episode_id": {"type": "integer"},
                "fps": {"type": "number", "default": 25},
                "default_sec": {"type": "number", "default": 4.0},
                "timing_mode": {"type": "string", "enum": ["fixed", "decoupage"], "default": "fixed"},
            },
            "required": ["episode_id"],
        },
    },
]

_PROMPTS = [
    {
        "name": "direct_episode",
        "description": "Generate a director-level prompt strategy using a project's style playbook and approved memory.",
        "arguments": [{"name": "project_id", "description": "Project ID", "required": False}],
    }
]


def _handle_mcp_request(req: dict[str, Any]) -> dict[str, Any] | None:
    method = req.get("method")
    req_id = req.get("id")
    params = req.get("params") or {}

    if method == "notifications/initialized":
        return None

    if method == "initialize":
        return {
            "jsonrpc": "2.0",
            "id": req_id,
            "result": {
                "protocolVersion": "2024-11-05",
                "capabilities": {"tools": {}, "resources": {}, "prompts": {}},
                "serverInfo": {"name": "ara-agent-mcp", "version": "2.0.0"},
            },
        }

    if method == "tools/list":
        return {"jsonrpc": "2.0", "id": req_id, "result": {"tools": _TOOLS}}

    if method == "prompts/list":
        return {"jsonrpc": "2.0", "id": req_id, "result": {"prompts": _PROMPTS}}

    if method == "prompts/get":
        p_name = params.get("name")
        p_args = params.get("arguments") or {}
        if p_name == "direct_episode":
            pid = int(p_args.get("project_id") or 1)
            mem = build_project_agent_memory(pid, approved_limit=5, rejected_limit=3)
            txt = (
                f"پروژه: {mem['project_name']}\n"
                f"کتابچه سبک:\n{mem['style_playbook'] or '(خالی)'}\n\n"
                f"تعداد نمونه‌های تاییدشده: {mem['approved_count']}"
            )
            return {
                "jsonrpc": "2.0",
                "id": req_id,
                "result": {
                    "description": "Directing context for ARA AGENT project",
                    "messages": [{"role": "user", "content": {"type": "text", "text": txt}}],
                },
            }
        return {"jsonrpc": "2.0", "id": req_id, "error": {"code": -32602, "message": f"Unknown prompt: {p_name}"}}

    if method == "tools/call":
        name = params.get("name")
        args = params.get("arguments") or {}
        try:
            if name == "list_projects":
                projects = []
                for p in db.list_projects():
                    ep_cnt = (db.one("SELECT COUNT(*) n FROM episodes WHERE project_id=?", (p["id"],)) or {}).get("n", 0)
                    projects.append({
                        "id": p["id"],
                        "name": p["name"],
                        "english_slug": p.get("english_slug", ""),
                        "aspect_ratio": p.get("aspect_ratio", "16:9"),
                        "width": p.get("width", 1920),
                        "height": p.get("height", 1080),
                        "episode_count": int(ep_cnt),
                    })
                data: Any = {"projects": projects}
            elif name == "get_project_style_memory":
                pid = int(args.get("project_id") or 1)
                data = export_project_agent_memory(pid)
            elif name == "get_approved_visual_examples":
                pid = int(args.get("project_id") or 1)
                query = str(args.get("query") or "")
                limit = int(args.get("limit") or 15)
                examples = memory.retrieve_relevant_approved_examples(pid, query_text=query, limit=limit)
                data = {"project_id": pid, "query": query, "approved_examples": examples}
            elif name == "list_episodes":
                pid = int(args.get("project_id") or 1)
                eps = db.q(
                    "SELECT id, project_id, name, date_label, status, workflow_stage, "
                    "(SELECT COUNT(*) FROM plans p WHERE p.episode_id=episodes.id) AS plan_count "
                    "FROM episodes WHERE project_id=? ORDER BY id DESC",
                    (pid,),
                )
                data = {"project_id": pid, "episodes": eps}
            elif name == "get_episode_details":
                eid = int(args["episode_id"])
                ep = db.one("SELECT id, project_id, name, status, workflow_stage, visual_bible, smart_analysis FROM episodes WHERE id=?", (eid,))
                if not ep:
                    raise ValueError(f"Episode {eid} not found")
                plans = db.q("SELECT id, number, narration, mood, frame_text, prompt_en, status FROM plans WHERE episode_id=? ORDER BY number, id", (eid,))
                for pl in plans:
                    pl["images"] = db.q(
                        "SELECT id, idx, status, review, comment, qa_score, qa_notes, qa_provider FROM images WHERE plan_id=? ORDER BY idx",
                        (pl["id"],),
                    )
                chars = db.q("SELECT id, name, tag, english_tag, description FROM episode_characters WHERE episode_id=? ORDER BY id", (eid,))
                data = {**ep, "plans": plans, "characters": chars}
            elif name == "update_plan":
                pl_id = int(args["plan_id"])
                row = db.one("SELECT * FROM plans WHERE id=?", (pl_id,))
                if not row:
                    raise ValueError(f"Plan {pl_id} not found")
                new_nar = str(args["narration"]).strip() if "narration" in args and args["narration"] is not None else (row.get("narration") or "")
                new_frm = str(args["frame_text"]).strip() if "frame_text" in args and args["frame_text"] is not None else (row.get("frame_text") or "")
                new_en = str(args["prompt_en"]).strip() if "prompt_en" in args and args["prompt_en"] is not None else (row.get("prompt_en") or "")
                new_mood = str(args["mood"]).strip() if "mood" in args and args["mood"] is not None else (row.get("mood") or "")
                db.ex(
                    "UPDATE plans SET narration=?, frame_text=?, prompt_en=?, mood=? WHERE id=?",
                    (new_nar, new_frm, new_en, new_mood, pl_id),
                )
                data = {"ok": True, "plan_id": pl_id, "narration": new_nar, "frame_text": new_frm, "prompt_en": new_en, "mood": new_mood}
            elif name == "list_episode_characters":
                eid = int(args["episode_id"])
                chars = db.q(
                    "SELECT id, episode_id, name, tag, english_tag, description FROM episode_characters WHERE episode_id=? ORDER BY id",
                    (eid,),
                )
                data = {"episode_id": eid, "characters": chars}
            elif name == "record_image_feedback":
                iid = int(args["image_id"])
                review = str(args["review"])
                if review not in ("approved", "rejected", "pending"):
                    raise ValueError("Invalid review status")
                comment = str(args.get("comment") or "")
                db.ex("UPDATE images SET review=?, comment=?, updated_at=? WHERE id=?", (review, comment, db.now(), iid))
                row = db.one(
                    "SELECT e.project_id FROM images i JOIN plans p ON p.id=i.plan_id JOIN episodes e ON e.id=p.episode_id WHERE i.id=?",
                    (iid,),
                )
                pid = int(row["project_id"]) if row else 1
                rid = add_feedback_rule(review, comment, iid, project_id=pid)
                export_project_agent_memory(pid)
                data = {"ok": True, "image_id": iid, "rule_id": rid, "mcp_synced": True}
            elif name == "get_accounts_report":
                accts = []
                for a in pool.list_accounts():
                    accts.append({
                        "id": a["id"],
                        "kind": a["kind"],
                        "name": a["name"],
                        "enabled": bool(a.get("enabled")),
                        "status": a.get("status"),
                        "images_done": int(a.get("images_done") or 0),
                        "session_images": int(a.get("session_images") or 0),
                        "fail_count": int(a.get("fail_count") or 0),
                        "success_streak": int(a.get("success_streak") or 0),
                        "avg_gen_sec": float(a.get("avg_gen_sec") or 0.0),
                        "health_score": pool.account_health_score(a),
                    })
                data = {"accounts": accts, "total_images": sum(x["images_done"] for x in accts)}
            elif name == "trigger_premiere_export":
                eid = int(args["episode_id"])
                ep = db.one("SELECT * FROM episodes WHERE id=?", (eid,))
                if not ep:
                    raise ValueError(f"Episode {eid} not found")
                plans = db.q("SELECT * FROM plans WHERE episode_id=? ORDER BY number, id", (eid,))
                for pl in plans:
                    pl["images"] = db.q("SELECT * FROM images WHERE plan_id=? ORDER BY idx", (pl["id"],))
                proj = db.get_project(int(ep.get("project_id") or 1))
                xml_path, summary = premiere.build_premiere_xml(
                    ep,
                    plans,
                    fps=float(args.get("fps") or 25),
                    default_sec=float(args.get("default_sec") or 4.0),
                    width=int((proj or {}).get("width") or 1920),
                    height=int((proj or {}).get("height") or 1080),
                    audio_path=ep.get("audio_path"),
                    timing_mode=str(args.get("timing_mode") or "fixed"),
                )
                data = {"ok": True, "xml_path": str(xml_path), "summary": summary}
            else:
                return {
                    "jsonrpc": "2.0",
                    "id": req_id,
                    "error": {"code": -32601, "message": f"Unknown tool: {name}"},
                }
            return {
                "jsonrpc": "2.0",
                "id": req_id,
                "result": {"content": [{"type": "text", "text": json.dumps(data, ensure_ascii=False, indent=2)}]},
            }
        except Exception as e:
            return {
                "jsonrpc": "2.0",
                "id": req_id,
                "result": {"isError": True, "content": [{"type": "text", "text": str(e)}]},
            }

    if method == "resources/list":
        resources = [
            {
                "uri": f"ara://projects/{p['id']}/memory",
                "name": f"Agent Memory — {p['name']}",
                "mimeType": "application/json",
            }
            for p in db.list_projects()
        ]
        for ep in db.q("SELECT id, name FROM episodes ORDER BY id DESC LIMIT 20"):
            resources.append({
                "uri": f"ara://episodes/{ep['id']}/visual_bible",
                "name": f"Visual Bible — {ep['name']}",
                "mimeType": "text/plain",
            })
        return {"jsonrpc": "2.0", "id": req_id, "result": {"resources": resources}}

    if method == "resources/read":
        uri = str(params.get("uri") or "")
        if uri.startswith("ara://projects/") and uri.endswith("/memory"):
            pid_str = uri.removeprefix("ara://projects/").removesuffix("/memory").strip("/")
            data = export_project_agent_memory(int(pid_str))
            return {
                "jsonrpc": "2.0",
                "id": req_id,
                "result": {"contents": [{"uri": uri, "mimeType": "application/json", "text": json.dumps(data, ensure_ascii=False, indent=2)}]},
            }
        if uri.startswith("ara://episodes/") and uri.endswith("/visual_bible"):
            eid_str = uri.removeprefix("ara://episodes/").removesuffix("/visual_bible").strip("/")
            ep = db.one("SELECT visual_bible FROM episodes WHERE id=?", (int(eid_str),))
            vb = (ep or {}).get("visual_bible") or ""
            return {
                "jsonrpc": "2.0",
                "id": req_id,
                "result": {"contents": [{"uri": uri, "mimeType": "text/plain", "text": vb}]},
            }
        return {"jsonrpc": "2.0", "id": req_id, "error": {"code": -32002, "message": f"Resource not found: {uri}"}}

    if req_id is not None:
        return {"jsonrpc": "2.0", "id": req_id, "error": {"code": -32601, "message": f"Method not found: {method}"}}
    return None


def serve_stdio() -> None:
    db.conn()
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        try:
            req = json.loads(line)
            resp = _handle_mcp_request(req)
            if resp is not None:
                sys.stdout.write(json.dumps(resp, ensure_ascii=False) + "\n")
                sys.stdout.flush()
        except Exception as exc:
            err_resp = {"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": str(exc)}}
            sys.stdout.write(json.dumps(err_resp, ensure_ascii=False) + "\n")
            sys.stdout.flush()


if __name__ == "__main__":
    serve_stdio()
