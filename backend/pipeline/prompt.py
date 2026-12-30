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
    return _format_rules_list(rules)


def _format_rules_list(rules: list[dict]) -> str:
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


def rules_block_combined(
    scopes: tuple[str, ...] = ("decoupage", "image"),
    limit: int = 15,
    project_id: int = 1,
    query_text: str = "",
) -> str:
    """Merge rules across multiple scopes without duplicating `scope='both'` or starving later scopes."""
    cap = max(1, int(limit or 15))
    per_scope: list[list[dict]] = [
        list(active_rules(sc, cap, project_id=project_id, query_text=query_text))
        for sc in scopes
    ]
    seen_ids: set[int] = set()
    seen_keys: set[tuple[str, str]] = set()
    merged: list[dict] = []
    # Round-robin across scopes so high-priority rules from every scope survive tight limits
    max_len = max((len(lst) for lst in per_scope), default=0)
    for idx in range(max_len):
        for lst in per_scope:
            if idx >= len(lst):
                continue
            r = lst[idx]
            rid = r.get("id")
            if rid is not None and int(rid) in seen_ids:
                continue
            txt_key = (str(r.get("type") or ""), str(r.get("text") or "").strip())
            if not txt_key[1] or txt_key in seen_keys:
                continue
            if rid is not None:
                seen_ids.add(int(rid))
            seen_keys.add(txt_key)
            merged.append(r)
            if len(merged) >= cap:
                return _format_rules_list(merged)
    return _format_rules_list(merged)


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
