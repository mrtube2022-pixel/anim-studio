"""MCP memory sync & zero-dependency stdio MCP server for ARA AGENT.

Exposes approved visual patterns, project style playbook, and rules to external
or local MCP clients (`python -m backend.mcp_server`), and keeps a JSON memory
snapshot under `data/mcp_memory/project_<id>_memory.json` updated whenever the
user approves/rejects images or evolves a project's style.
"""
from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any

from . import db
from .config import DATA_DIR
from .pipeline.prompt import add_feedback_rule

MCP_MEMORY_DIR = DATA_DIR / "mcp_memory"


def memory_file_path(project_id: int) -> Path:
    MCP_MEMORY_DIR.mkdir(parents=True, exist_ok=True)
    return MCP_MEMORY_DIR / f"project_{int(project_id)}_memory.json"


def build_project_agent_memory(project_id: int, approved_limit: int = 20, rejected_limit: int = 10) -> dict[str, Any]:
    proj = db.get_project(int(project_id))
    if not proj:
        return {
            "project_id": int(project_id),
            "project_name": "",
            "style_playbook": "",
            "style_playbook_enabled": False,
            "style_auto_grow": False,
            "approved_examples": [],
            "rejected_examples": [],
            "rules": [],
            "updated_at": db.now(),
        }

    approved_rows = db.q(
        "SELECT i.id AS image_id, i.plan_id, i.comment, i.updated_at, "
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
        "SELECT i.id AS image_id, i.plan_id, i.comment, i.updated_at, "
        "p.number AS plan_number, p.narration, p.mood, p.frame_text, p.prompt_en, "
        "e.id AS episode_id, e.name AS episode_name "
        "FROM images i "
        "JOIN plans p ON p.id=i.plan_id "
        "JOIN episodes e ON e.id=p.episode_id "
        "WHERE e.project_id=? AND i.review='rejected' "
        "ORDER BY i.id DESC LIMIT ?",
        (int(project_id), max(1, min(100, int(rejected_limit)))),
    )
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


# ---- Zero-dependency JSON-RPC 2.0 Stdio MCP Server -------------------------

_TOOLS = [
    {
        "name": "get_project_style_memory",
        "description": "Retrieve a project's learned style playbook, active do/dont rules, and approved visual patterns.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "project_id": {"type": "integer", "default": 1},
            },
        },
    },
    {
        "name": "get_approved_visual_examples",
        "description": "Retrieve approved image prompts and plan metadata for a project.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "project_id": {"type": "integer", "default": 1},
                "limit": {"type": "integer", "default": 15},
            },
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
                "capabilities": {"tools": {}, "resources": {}},
                "serverInfo": {"name": "ara-agent-mcp", "version": "1.0.0"},
            },
        }

    if method == "tools/list":
        return {"jsonrpc": "2.0", "id": req_id, "result": {"tools": _TOOLS}}

    if method == "tools/call":
        name = params.get("name")
        args = params.get("arguments") or {}
        try:
            if name == "get_project_style_memory":
                pid = int(args.get("project_id") or 1)
                data = export_project_agent_memory(pid)
            elif name == "get_approved_visual_examples":
                pid = int(args.get("project_id") or 1)
                limit = int(args.get("limit") or 15)
                snap = build_project_agent_memory(pid, approved_limit=limit, rejected_limit=0)
                data = {"project_id": pid, "approved_examples": snap["approved_examples"]}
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
        return {"jsonrpc": "2.0", "id": req_id, "result": {"resources": resources}}

    if method == "resources/read":
        uri = str(params.get("uri") or "")
        if uri.startswith("ara://projects/") and uri.endswith("/memory"):
            pid_str = uri.removeprefix("ara://projects/").removesuffix("/memory").strip("/")
            pid = int(pid_str)
            data = export_project_agent_memory(pid)
            return {
                "jsonrpc": "2.0",
                "id": req_id,
                "result": {
                    "contents": [
                        {
                            "uri": uri,
                            "mimeType": "application/json",
                            "text": json.dumps(data, ensure_ascii=False, indent=2),
                        }
                    ]
                },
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
