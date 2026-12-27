"""Prompt assembly + Do's & Don'ts rules (lightweight feedback memory)."""
from __future__ import annotations

from .. import db
from ..config import PLACEHOLDER


def active_rules(scope: str, limit: int, project_id: int = 1, query_text: str = "") -> list[dict]:
    if (query_text or "").strip():
        from . import memory

        return memory.retrieve_relevant_rules(project_id, query_text, scope, limit=limit)
    return db.q(
        "SELECT * FROM rules WHERE enabled=1 AND project_id=? AND scope IN (?, 'both') ORDER BY weight DESC, id DESC LIMIT ?",
        (project_id, scope, limit),
    )


def rules_block(scope: str, limit: int, project_id: int = 1, query_text: str = "") -> str:
    rules = active_rules(scope, limit, project_id=project_id, query_text=query_text)
    if not rules:
        return ""
    dos = [r["text"] for r in rules if r["type"] == "do"]
    donts = [r["text"] for r in rules if r["type"] == "dont"]
    parts = []
    if dos:
        parts.append("بایدها: " + "؛ ".join(dos))
    if donts:
        parts.append("نبایدها (تکرار نکن): " + "؛ ".join(donts))
    return "\n".join(parts)


def build_image_prompt(template: str, frame_text: str, limit: int, project_id: int = 1, query_text: str = "") -> str:
    """Only (موضوع) is replaced; the fixed template is never altered elsewhere.
    Image-scope rules are appended INSIDE the subject text."""
    subject = frame_text.strip()
    rb = rules_block("image", limit, project_id=project_id, query_text=query_text)
    if rb:
        subject = f"{subject}\n{rb}"
    if PLACEHOLDER not in template:
        raise ValueError("پرامپت ثابت جای‌گذار (موضوع) ندارد")
    return template.replace(PLACEHOLDER, subject)


def add_feedback_rule(review: str, comment: str, image_id: int, project_id: int = 1) -> int | None:
    """Approve+comment → 'do'; Reject+comment → 'dont'. Same text → weight++."""
    text = (comment or "").strip()
    if not text or review not in ("approved", "rejected"):
        return None
    typ = "do" if review == "approved" else "dont"
    ex = db.one("SELECT id FROM rules WHERE type=? AND text=? AND project_id=?", (typ, text, project_id))
    if ex:
        db.ex("UPDATE rules SET weight=weight+1 WHERE id=?", (ex["id"],))
        return ex["id"]
    return db.ex("INSERT INTO rules(type,scope,text,source_image_id,project_id,created_at) VALUES(?,?,?,?,?,?)",
                 (typ, "both", text, image_id, project_id, db.now()))
