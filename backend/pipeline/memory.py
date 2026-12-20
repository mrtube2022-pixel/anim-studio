"""Lightweight bilingual (Persian + English) semantic memory retrieval.

Zero external dependencies: normalizes Persian/Arabic characters, strips
diacritics and stopwords, and ranks approved visual examples and project rules
using TF-IDF weighted cosine/overlap similarity with a mild recency tie-breaker.
"""
from __future__ import annotations

import math
import re
from collections import Counter

from .. import db

_CHAR_MAP = str.maketrans({
    "ي": "ی",
    "ى": "ی",
    "ك": "ک",
    "ة": "ه",
    "ۀ": "ه",
    "أ": "ا",
    "إ": "ا",
    "آ": "ا",
    "ؤ": "و",
    "ئ": "ی",
    "\u200c": " ",  # ZWNJ -> space for token matching
})

_DIACRITICS_RE = re.compile(r"[\u064b-\u065f\u0670\u06d6-\u06ed]")
_TOKEN_SPLIT_RE = re.compile(r"[^\w\u0600-\u06ff]+", re.UNICODE)

_STOPWORDS = frozenset({
    # Persian
    "در", "به", "از", "با", "که", "را", "این", "آن", "های", "ها", "می", "شد", "شود", "است",
    "هست", "بود", "یک", "برای", "تا", "بر", "روی", "زیر", "هم", "یا", "اگر", "اما", "ولی",
    "چون", "پس", "باید", "نباید", "او", "ما", "شما", "آنها", "اینها", "خود", "نیز", "هر",
    "همه", "پلان", "صحنه", "تصویر",
    # English
    "the", "and", "for", "with", "that", "this", "from", "are", "was", "were", "has", "have",
    "into", "over", "under", "onto", "near", "shot", "scene", "image", "frame", "plan", "style",
})


def normalize_tokens(text: str) -> list[str]:
    if not text:
        return []
    clean = _DIACRITICS_RE.sub("", text.translate(_CHAR_MAP).lower())
    raw = _TOKEN_SPLIT_RE.split(clean)
    return [tok for tok in raw if len(tok) >= 2 and tok not in _STOPWORDS and not tok.isdigit()]


def _idf_map(docs_tokens: list[list[str]]) -> dict[str, float]:
    n = max(1, len(docs_tokens))
    df: Counter[str] = Counter()
    for toks in docs_tokens:
        for t in set(toks):
            df[t] += 1
    return {t: math.log((n + 1.0) / (cnt + 1.0)) + 1.0 for t, cnt in df.items()}


def score_similarity(query_tokens: list[str], doc_tokens: list[str], idf: dict[str, float] | None = None) -> float:
    """TF-IDF weighted cosine similarity in [0.0, 1.0]."""
    if not query_tokens or not doc_tokens:
        return 0.0
    q_cnt = Counter(query_tokens)
    d_cnt = Counter(doc_tokens)
    common = set(q_cnt) & set(d_cnt)
    if not common:
        return 0.0
    dot = 0.0
    for tok in common:
        w = idf.get(tok, 1.0) if idf else 1.0
        dot += (q_cnt[tok] * w) * (d_cnt[tok] * w)
    q_norm = math.sqrt(sum(((c * (idf.get(t, 1.0) if idf else 1.0)) ** 2) for t, c in q_cnt.items()))
    d_norm = math.sqrt(sum(((c * (idf.get(t, 1.0) if idf else 1.0)) ** 2) for t, c in d_cnt.items()))
    if q_norm <= 0 or d_norm <= 0:
        return 0.0
    return float(min(1.0, dot / (q_norm * d_norm)))


def retrieve_relevant_approved_examples(project_id: int, query_text: str = "", limit: int = 8) -> list[dict]:
    """Return top-K approved visual examples most relevant to `query_text`."""
    lim = max(1, min(50, int(limit or 8)))
    rows = db.q(
        "SELECT i.id AS image_id, i.plan_id, i.comment, i.qa_score, i.updated_at, "
        "p.number AS plan_number, p.narration, p.mood, p.frame_text, p.prompt_en, "
        "e.id AS episode_id, e.name AS episode_name "
        "FROM images i "
        "JOIN plans p ON p.id=i.plan_id "
        "JOIN episodes e ON e.id=p.episode_id "
        "WHERE e.project_id=? AND i.review='approved' "
        "ORDER BY i.id DESC LIMIT 100",
        (int(project_id),),
    )
    if not rows:
        return []
    q_toks = normalize_tokens(query_text)
    if not q_toks:
        out = rows[:lim]
        for r in out:
            r["similarity"] = 0.0
        return out

    docs_toks = [
        normalize_tokens(" ".join([
            str(r.get("narration") or ""),
            str(r.get("frame_text") or ""),
            str(r.get("prompt_en") or ""),
            str(r.get("mood") or ""),
            str(r.get("comment") or ""),
        ]))
        for r in rows
    ]
    idf = _idf_map(docs_toks + [q_toks])
    total = len(rows)
    scored: list[tuple[float, dict]] = []
    for idx, (row, d_toks) in enumerate(zip(rows, docs_toks)):
        sim = score_similarity(q_toks, d_toks, idf=idf)
        recency = 1.0 - (idx / max(1, total))
        qa_bonus = 0.05 if (row.get("qa_score") is not None and float(row["qa_score"]) >= 8.0) else 0.0
        combined = (sim * 0.80) + (recency * 0.15) + qa_bonus
        item = dict(row)
        item["similarity"] = round(sim, 4)
        scored.append((combined, item))

    scored.sort(key=lambda pair: (pair[0], pair[1].get("image_id", 0)), reverse=True)
    return [item for _, item in scored[:lim]]


def retrieve_relevant_rules(project_id: int, query_text: str, scope: str, limit: int = 15) -> list[dict]:
    """Rank enabled project rules by weight + relevance to `query_text`."""
    rows = db.q(
        "SELECT * FROM rules WHERE enabled=1 AND project_id=? AND scope IN (?, 'both') "
        "ORDER BY weight DESC, id DESC LIMIT 100",
        (int(project_id), scope),
    )
    if not rows:
        return []
    q_toks = normalize_tokens(query_text)
    if not q_toks:
        return rows[:limit]
    docs_toks = [normalize_tokens(str(r.get("text") or "")) for r in rows]
    idf = _idf_map(docs_toks + [q_toks])
    scored = []
    for r, d_toks in zip(rows, docs_toks):
        sim = score_similarity(q_toks, d_toks, idf=idf)
        rank = (float(r.get("weight") or 1) * 0.5) + (sim * 5.0)
        scored.append((rank, r))
    scored.sort(key=lambda pair: (pair[0], pair[1].get("id", 0)), reverse=True)
    return [r for _, r in scored[:limit]]
