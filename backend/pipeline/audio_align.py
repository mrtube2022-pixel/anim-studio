"""Offline Persian audio-to-plan forced alignment using faster-whisper (`medium`).

Never overwrites user narration or plan text: it only extracts word-level
timestamps from the local narration audio file and aligns each plan's exact
`start_sec` / `end_sec` seamlessly (zero black gaps on the Premiere timeline).
"""
from __future__ import annotations

import difflib
import re
import threading
from pathlib import Path
from typing import Any

from .. import db
from ..config import WHISPER_MODELS_DIR

_MODEL_LOCK = threading.Lock()
_MODELS: dict[str, Any] = {}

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
})
_DIACRITICS_RE = re.compile(r"[\u064b-\u065f\u0670\u06d6-\u06ed]")
_KEEP_RE = re.compile(r"[^\w\u0600-\u06ff]+", re.UNICODE)


def _norm_fa(text: str) -> str:
    """Normalize Persian/Arabic text into a compact character stream for robust matching."""
    if not text:
        return ""
    s = _DIACRITICS_RE.sub("", text.translate(_CHAR_MAP).lower())
    # Drop ZWNJ, spaces, and punctuation so "می‌شود" == "میشود" == "می شود"
    s = s.replace("\u200c", "")
    s = _KEEP_RE.sub("", s)
    return s


def align_plans_to_words(
    plans: list[dict],
    words: list[dict],
    total_audio_sec: float | None = None,
    min_plan_sec: float = 0.25,
) -> list[dict]:
    """Map each plan's narration text to exact word timestamps with seamless cuts.

    - Plan 0 always starts at `0.0`.
    - Plan `i` runs continuously from `start[i]` to `start[i+1]` (zero black gaps).
    - Last plan ends at `total_audio_sec` (or last word's `end` timestamp).
    - Never modifies any text fields (`narration`, `frame_text`, `prompt_en`, etc.).
    """
    n = len(plans)
    if n == 0:
        return []

    clean_words = sorted(
        [
            {
                "word": str(w.get("word") or ""),
                "start": max(0.0, float(w.get("start") or 0.0)),
                "end": max(0.0, float(w.get("end") or w.get("start") or 0.0)),
            }
            for w in words
            if _norm_fa(str(w.get("word") or ""))
        ],
        key=lambda x: (x["start"], x["end"]),
    )
    last_word_end = max((w["end"] for w in clean_words), default=0.0)
    total_sec = float(total_audio_sec) if (total_audio_sec and total_audio_sec > 0) else last_word_end
    if total_sec <= 0:
        total_sec = float(n * 4.0)
    total_sec = max(total_sec, min_plan_sec * n)

    if n == 1:
        return [{**plans[0], "start_sec": 0.0, "end_sec": round(total_sec, 2)}]

    # Build whisper character stream with per-char (start, end)
    w_chars: list[str] = []
    w_starts: list[float] = []
    w_ends: list[float] = []
    for w in clean_words:
        nw = _norm_fa(w["word"])
        for ch in nw:
            w_chars.append(ch)
            w_starts.append(w["start"])
            w_ends.append(max(w["start"], w["end"]))
    w_stream = "".join(w_chars)

    # Build plan character stream with per-plan start char offsets
    p_chars: list[str] = []
    p_char_starts: list[int] = []
    p_char_lens: list[int] = []
    for p in plans:
        raw_txt = (p.get("narration") or p.get("frame_text") or "").strip()
        np = _norm_fa(raw_txt)
        p_char_starts.append(len(p_chars))
        p_char_lens.append(len(np))
        p_chars.extend(np)
    p_stream = "".join(p_chars)

    # Fallback to proportional split if whisper returned no usable text
    if not w_stream or not p_stream:
        total_len = sum(max(1, l) for l in p_char_lens)
        cur = 0.0
        out = []
        for idx, p in enumerate(plans):
            frac = max(1, p_char_lens[idx]) / total_len
            nxt = total_sec if idx == n - 1 else min(total_sec - min_plan_sec * (n - 1 - idx), cur + total_sec * frac)
            nxt = max(cur + min_plan_sec, nxt)
            out.append({**p, "start_sec": round(cur, 2), "end_sec": round(nxt, 2)})
            cur = nxt
        return out

    # Monotonic anchor points from SequenceMatcher (plan_char_idx -> whisper_char_idx)
    sm = difflib.SequenceMatcher(None, p_stream, w_stream, autojunk=False)
    anchors: list[tuple[int, int]] = [(0, 0)]
    for block in sm.get_matching_blocks():
        if block.size <= 0:
            continue
        anchors.append((block.a, block.b))
        if block.size > 1:
            anchors.append((block.a + block.size - 1, block.b + block.size - 1))
    anchors.append((len(p_stream), len(w_stream)))
    # Ensure strictly monotonic non-decreasing pairs
    mono: list[tuple[int, int]] = []
    for pa, wb in sorted(anchors):
        if not mono or (pa >= mono[-1][0] and wb >= mono[-1][1]):
            mono.append((pa, wb))

    def _map_plan_char_to_sec(p_idx: int) -> float:
        if p_idx <= 0:
            return 0.0
        if p_idx >= len(p_stream):
            return total_sec
        # Find enclosing anchor pair
        lo = mono[0]
        hi = mono[-1]
        for k in range(len(mono) - 1):
            a0, a1 = mono[k], mono[k + 1]
            if a0[0] <= p_idx <= a1[0]:
                lo, hi = a0, a1
                break
        if hi[0] == lo[0]:
            w_idx = lo[1]
        else:
            frac = (p_idx - lo[0]) / (hi[0] - lo[0])
            w_idx = int(round(lo[1] + frac * (hi[1] - lo[1])))
        w_idx = max(0, min(len(w_starts) - 1, w_idx))
        return w_starts[w_idx]

    raw_starts = [0.0]
    for i in range(1, n):
        t = _map_plan_char_to_sec(p_char_starts[i])
        raw_starts.append(t)

    # Clamp starts to guarantee monotonic seamless cuts >= min_plan_sec
    starts = [0.0] * n
    for i in range(1, n):
        lo_bound = starts[i - 1] + min_plan_sec
        hi_bound = total_sec - min_plan_sec * (n - i)
        starts[i] = max(lo_bound, min(hi_bound, raw_starts[i]))

    aligned: list[dict] = []
    for i, p in enumerate(plans):
        s_t = round(starts[i], 2)
        e_t = round(total_sec if i == n - 1 else starts[i + 1], 2)
        if e_t <= s_t:
            e_t = round(s_t + min_plan_sec, 2)
        aligned.append({**p, "start_sec": s_t, "end_sec": e_t})
    return aligned


def _get_whisper_model(model_size: str):
    key = (model_size or "medium").strip().lower()
    with _MODEL_LOCK:
        if key not in _MODELS:
            from faster_whisper import WhisperModel

            WHISPER_MODELS_DIR.mkdir(parents=True, exist_ok=True)
            _MODELS[key] = WhisperModel(
                key,
                device="auto",
                compute_type="int8",
                download_root=str(WHISPER_MODELS_DIR),
            )
        return _MODELS[key]


def transcribe_words_offline(audio_path: Path, model_size: str = "medium") -> tuple[list[dict], float]:
    """Run local faster-whisper with Persian word timestamps (one-time model download)."""
    model = _get_whisper_model(model_size)
    segments, info = model.transcribe(
        str(audio_path),
        language="fa",
        word_timestamps=True,
        vad_filter=True,
    )
    words: list[dict] = []
    for seg in segments:
        for w in (getattr(seg, "words", None) or []):
            txt = str(getattr(w, "word", "") or "").strip()
            if not txt:
                continue
            words.append({
                "word": txt,
                "start": float(getattr(w, "start", 0.0) or 0.0),
                "end": float(getattr(w, "end", 0.0) or 0.0),
            })
    dur = float(getattr(info, "duration", 0.0) or 0.0)
    return words, dur


def align_episode_audio_sync(episode_id: int, model_size: str | None = None) -> dict:
    """Transcribe episode narration offline and write exact seamless plan timings to DB."""
    ep = db.one("SELECT * FROM episodes WHERE id=?", (episode_id,))
    if not ep:
        raise ValueError("قسمت یافت نشد")
    audio_str = (ep.get("audio_path") or "").strip()
    audio_path = Path(audio_str) if audio_str else None
    if not audio_path or not audio_path.is_file():
        raise ValueError("فایل صوتی نریشن برای این قسمت یافت نشد")
    plans = db.q("SELECT * FROM plans WHERE episode_id=? ORDER BY number, id", (episode_id,))
    if not plans:
        raise ValueError("هیچ پلانی برای هم‌ترازی وجود ندارد")

    chosen_model = (model_size or str(db.get_setting("audio_align_model") or "medium")).strip() or "medium"
    db.ex("UPDATE episodes SET audio_align_status='running', audio_align_error='' WHERE id=?", (episode_id,))
    try:
        words, detected_dur = transcribe_words_offline(audio_path, model_size=chosen_model)
        total_sec = float(ep.get("audio_sec") or 0.0) or detected_dur
        if total_sec <= 0 and words:
            total_sec = max(w["end"] for w in words)
        aligned = align_plans_to_words(plans, words, total_audio_sec=total_sec)
        for p in aligned:
            if p.get("id"):
                db.ex(
                    "UPDATE plans SET start_sec=?, end_sec=? WHERE id=?",
                    (p["start_sec"], p["end_sec"], int(p["id"])),
                )
        if total_sec > 0 and not ep.get("audio_sec"):
            db.ex("UPDATE episodes SET audio_sec=? WHERE id=?", (round(total_sec, 2), episode_id))
        db.ex("UPDATE episodes SET audio_align_status='done', audio_align_error='' WHERE id=?", (episode_id,))

        # Keep decoupage.txt & Excel sheets synced with the new exact timestamps
        ep_fresh = db.one("SELECT * FROM episodes WHERE id=?", (episode_id,))
        saved_plans = db.q("SELECT * FROM plans WHERE episode_id=? ORDER BY number, id", (episode_id,))
        if ep_fresh and ep_fresh.get("folder") and Path(ep_fresh["folder"]).exists():
            from . import excel_io, storage

            storage.write_decoupage_txt(ep_fresh["folder"], ep_fresh, saved_plans)
            try:
                excel_io.write_decoupage_excel(ep_fresh, saved_plans)
                if ep_fresh.get("workflow_stage") != "decoupage":
                    excel_io.write_prompts_excel(ep_fresh, saved_plans)
            except Exception:
                pass
        return {"ok": True, "episode_id": episode_id, "plans_aligned": len(aligned), "words_count": len(words)}
    except Exception as exc:
        db.ex(
            "UPDATE episodes SET audio_align_status='error', audio_align_error=? WHERE id=?",
            (str(exc)[:300], episode_id),
        )
        raise
