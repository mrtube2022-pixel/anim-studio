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
from . import persian_nlp

_TOKEN_SPLIT_RE = re.compile(r"[^\w\u0600-\u06ff\u200c]+", re.UNICODE)
_PERSIAN_SUFFIX_RE = re.compile(
    r"(?:هایی|های|ترین|ها|ان|ات|تر|اش|ام|مان|تان|شان|مون|تون|شون)$"
)

_GLOSSARY_TERM_TO_GROUPS: dict[str, list[str]] = {}
for _g_key, _g_terms in persian_nlp.BILINGUAL_CINEMA_GLOSSARY.items():
    for _gt in _g_terms:
        _norm_gt = persian_nlp.normalize_persian(_gt, zwnj_mode="strip", fold_alef=True).replace(" ", "").lower()
        if _norm_gt:
            _GLOSSARY_TERM_TO_GROUPS.setdefault(_norm_gt, []).append(f"g:{_g_key}")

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


def _light_stem_persian(tok: str) -> str:
    if tok.isascii() or len(tok) < 5:
        return tok
    stemmed = _PERSIAN_SUFFIX_RE.sub("", tok)
    return stemmed if len(stemmed) >= 3 else tok


def normalize_tokens(text: str) -> list[str]:
    if not text:
        return []
    # Keep ZWNJ so compounds like "پس‌زمینه" or "سیاه‌وسفید" stay intact instead of splitting into stopwords
    clean = persian_nlp.normalize_persian(
        text,
        zwnj_mode="keep",
        strip_diacritics=True,
        normalize_digits=True,
        fold_alef=True,
    ).lower()
    raw = _TOKEN_SPLIT_RE.split(clean)
    out: list[str] = []
    seen_grams: set[str] = set()
    content_flats: list[str] = []
    for tok in raw:
        if len(tok) < 2 or tok.isdigit():
            continue
        flat = tok.replace("\u200c", "")
        if tok in _STOPWORDS or (flat in _STOPWORDS and "\u200c" not in tok):
            continue
        # Primary whole token (without ZWNJ so سرخ‌پوست == سرخپوست)
        if flat not in _STOPWORDS and len(flat) >= 2:
            out.append(flat)
            content_flats.append(flat)
        stemmed = _light_stem_persian(flat)
        if stemmed != flat and stemmed not in _STOPWORDS:
            out.append(stemmed)
        # Bilingual cinema/animation glossary canonical tags
        for g_tag in _GLOSSARY_TERM_TO_GROUPS.get(flat, ()):
            out.append(g_tag)
        if stemmed != flat:
            for g_tag in _GLOSSARY_TERM_TO_GROUPS.get(stemmed, ()):
                out.append(g_tag)
        # Character 4-grams bridge fused/spaced forms (e.g. عموسام <-> عمو سام) and mild typos offline
        if len(flat) >= 4:
            for i in range(len(flat) - 3):
                g4 = f"c4:{flat[i:i + 4]}"
                if g4 not in seen_grams:
                    seen_grams.add(g4)
                    out.append(g4)
    # Emit fused adjacent token pairs so short multi-word names ("عمو سام") match fused forms ("عموسام")
    for idx_f in range(len(content_flats) - 1):
        a_f, b_f = content_flats[idx_f], content_flats[idx_f + 1]
        if a_f.isascii() != b_f.isascii():
            continue
        fused = a_f + b_f
        if 4 <= len(fused) <= 18:
            out.append(fused)
            for i in range(len(fused) - 3):
                g4 = f"c4:{fused[i:i + 4]}"
                if g4 not in seen_grams:
                    seen_grams.add(g4)
                    out.append(g4)
    return out


def _idf_map(docs_tokens: list[list[str]]) -> dict[str, float]:
    n = max(1, len(docs_tokens))
    df: Counter[str] = Counter()
    for toks in docs_tokens:
        for t in set(toks):
            df[t] += 1
    return {t: math.log((n + 1.0) / (cnt + 1.0)) + 1.0 for t, cnt in df.items()}


def _tok_weight(tok: str, idf: dict[str, float] | None) -> float:
    base = idf.get(tok, 1.0) if idf else 1.0
    if tok.startswith("g:"):
        return base * 1.5
    if tok.startswith("c4:"):
        return base * 0.5
    return base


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
        w = _tok_weight(tok, idf)
        dot += (q_cnt[tok] * w) * (d_cnt[tok] * w)
    q_norm = math.sqrt(sum(((c * _tok_weight(t, idf)) ** 2) for t, c in q_cnt.items()))
    d_norm = math.sqrt(sum(((c * _tok_weight(t, idf)) ** 2) for t, c in d_cnt.items()))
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
