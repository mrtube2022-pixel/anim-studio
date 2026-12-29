"""Offline Persian audio-to-plan forced alignment using faster-whisper (`medium`).

Never overwrites user narration or plan text: it only extracts word-level
timestamps from the local narration audio file and aligns each plan's exact
`start_sec` / `end_sec` seamlessly (zero black gaps on the Premiere timeline).
"""
from __future__ import annotations

import difflib
import importlib.util
import json
import os
import re
import sys
import threading
from pathlib import Path
from typing import Any

from .. import db
from ..config import WHISPER_MODELS_DIR

_MODEL_LOCK = threading.Lock()
_MODELS: dict[tuple[str, str], tuple[Any, Any]] = {}
_TRANSCRIPT_CACHE: dict[tuple[str, int, int, str], tuple[list[dict], float]] = {}
_CUDA_FAILED = False
_LAST_DEVICE = ""
_DLL_DIRS_REGISTERED = False
_DLL_HANDLES: list[Any] = []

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
    """Normalize Persian/Arabic text into a compact phonetically-folded character stream."""
    from . import persian_nlp

    return persian_nlp.normalize_for_audio(text)


def align_plans_to_words(
    plans: list[dict],
    words: list[dict],
    total_audio_sec: float | None = None,
    min_plan_sec: float = 0.25,
) -> list[dict]:
    """Map each plan's narration text to exact word timestamps with seamless cuts.

    - Plan 0 always starts at `0.0`.
    - Plan `i` runs continuously from `start[i]` to `start[i+1]` (zero black gaps).
    - Last plan ends at its own spoken end timestamp when the audio continues
      beyond the plans (otherwise at `total_audio_sec`).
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

    # Group consecutive plans that share the exact same non-empty narration
    # (e.g., multiple selected decoupage shots for a single narration beat).
    # Never inject visual-only frame_text into spoken alignment when any plan has narration.
    has_any_nar = any(bool((p.get("narration") or "").strip()) for p in plans)
    groups: list[list[int]] = []
    group_norms: list[str] = []
    for idx, p in enumerate(plans):
        raw_txt = (p.get("narration") or "").strip() if has_any_nar else (p.get("frame_text") or "").strip()
        np = _norm_fa(raw_txt)
        if groups and np and np == group_norms[-1]:
            groups[-1].append(idx)
        else:
            groups.append([idx])
            group_norms.append(np)

    def _split_groups(grouped_spans: list[tuple[float, float]]) -> list[dict]:
        aligned_out: list[dict] = [{} for _ in range(n)]
        for grp, (g_s, g_e) in zip(groups, grouped_spans):
            k = len(grp)
            for j, orig_i in enumerate(grp):
                s_t = round(g_s + (g_e - g_s) * j / k, 2)
                e_t = round(g_e if j == k - 1 else (g_s + (g_e - g_s) * (j + 1) / k), 2)
                if e_t <= s_t:
                    e_t = round(s_t + min_plan_sec, 2)
                aligned_out[orig_i] = {**plans[orig_i], "start_sec": s_t, "end_sec": e_t}
        return aligned_out

    # Build plan character stream with per-group start char offsets
    g_count = len(groups)
    p_chars: list[str] = []
    p_char_starts: list[int] = []
    p_char_lens: list[int] = []
    for np in group_norms:
        p_char_starts.append(len(p_chars))
        p_char_lens.append(len(np))
        p_chars.extend(np)
    p_stream = "".join(p_chars)

    # Fallback to proportional split if whisper returned no usable text
    if not w_stream or not p_stream:
        total_len = sum(max(1, l) for l in p_char_lens)
        cur = 0.0
        g_spans: list[tuple[float, float]] = []
        for g_idx in range(g_count):
            frac = max(1, p_char_lens[g_idx]) / total_len
            rem_min = sum(min_plan_sec * len(g) for g in groups[g_idx + 1 :])
            g_min = min_plan_sec * len(groups[g_idx])
            nxt = total_sec if g_idx == g_count - 1 else min(total_sec - rem_min, cur + total_sec * frac)
            nxt = max(cur + g_min, nxt)
            g_spans.append((cur, nxt))
            cur = nxt
        return _split_groups(g_spans)

    # Monotonic anchor points from SequenceMatcher (plan_char_idx -> whisper_char_idx)
    sm = difflib.SequenceMatcher(None, p_stream, w_stream, autojunk=False)
    matching_blocks = [b for b in sm.get_matching_blocks() if b.size > 0]
    anchors: list[tuple[int, int]] = [(0, 0)]
    for block in matching_blocks:
        anchors.append((block.a, block.b))
        if block.size > 1:
            anchors.append((block.a + block.size - 1, block.b + block.size - 1))
    if matching_blocks:
        last_b = matching_blocks[-1]
        last_p_end = last_b.a + last_b.size - 1
        last_w_end = last_b.b + last_b.size - 1
        rem_p = max(0, (len(p_stream) - 1) - last_p_end)
        end_w_idx = min(len(w_ends) - 1, last_w_end + rem_p)
        anchors.append((len(p_stream), min(len(w_stream), end_w_idx + 1)))
        matched_end = w_ends[end_w_idx]
        extra_spoken_chars = (len(w_stream) - 1) - end_w_idx
        if extra_spoken_chars <= 3 and 0.0 <= (total_sec - matched_end) <= 1.5:
            last_plan_end = total_sec
        else:
            last_plan_end = min(total_sec, matched_end)
    else:
        anchors.append((len(p_stream), len(w_stream)))
        last_plan_end = total_sec
    last_plan_end = min(total_sec, max(last_plan_end, min_plan_sec * n))
    # Ensure strictly monotonic non-decreasing pairs
    mono: list[tuple[int, int]] = []
    for pa, wb in sorted(anchors):
        if not mono or (pa >= mono[-1][0] and wb >= mono[-1][1]):
            mono.append((pa, wb))

    def _map_plan_char_to_sec(p_idx: int) -> float:
        if p_idx <= 0:
            return 0.0
        if p_idx >= len(p_stream):
            return last_plan_end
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
    for g_idx in range(1, g_count):
        t = _map_plan_char_to_sec(p_char_starts[g_idx])
        raw_starts.append(t)

    # Clamp starts to guarantee monotonic seamless cuts >= min_plan_sec * group_len
    starts = [0.0] * g_count
    for g_idx in range(1, g_count):
        lo_bound = starts[g_idx - 1] + min_plan_sec * len(groups[g_idx - 1])
        hi_bound = last_plan_end - sum(min_plan_sec * len(g) for g in groups[g_idx:])
        starts[g_idx] = max(lo_bound, min(hi_bound, raw_starts[g_idx]))

    g_spans = [
        (starts[g_idx], last_plan_end if g_idx == g_count - 1 else starts[g_idx + 1])
        for g_idx in range(g_count)
    ]
    return _split_groups(g_spans)


def _register_nvidia_dll_dirs() -> None:
    """Register pip-installed NVIDIA CUDA/cuBLAS/cuDNN DLL folders on Windows."""
    global _DLL_DIRS_REGISTERED
    if _DLL_DIRS_REGISTERED:
        return
    _DLL_DIRS_REGISTERED = True
    candidates: list[Path] = []
    nvidia_root = Path(sys.prefix) / "Lib" / "site-packages" / "nvidia"
    if nvidia_root.is_dir():
        candidates.extend(sorted(nvidia_root.glob("*/bin")))
    try:
        spec = importlib.util.find_spec("nvidia")
        if spec and spec.submodule_search_locations:
            for loc in spec.submodule_search_locations:
                p = Path(loc)
                if p.is_dir():
                    candidates.extend(sorted(p.glob("*/bin")))
    except Exception:
        pass
    seen: set[str] = set()
    cur_path = os.environ.get("PATH", "")
    prepend_dirs: list[str] = []
    for d in candidates:
        if not d.is_dir():
            continue
        ds = str(d.resolve())
        if ds in seen:
            continue
        seen.add(ds)
        if hasattr(os, "add_dll_directory"):
            try:
                _DLL_HANDLES.append(os.add_dll_directory(ds))
            except OSError:
                pass
        if ds.lower() not in cur_path.lower():
            prepend_dirs.append(ds)
    if prepend_dirs:
        os.environ["PATH"] = os.pathsep.join(prepend_dirs + ([cur_path] if cur_path else []))


def _resolve_device(device: str = "auto") -> str:
    if device != "auto":
        return device
    if _CUDA_FAILED:
        return "cpu"
    _register_nvidia_dll_dirs()
    try:
        import ctranslate2

        if ctranslate2.get_cuda_device_count() > 0:
            return "cuda"
    except Exception:
        pass
    return "cpu"


def _get_whisper_model(model_size: str, device: str = "auto") -> tuple[Any, Any]:
    key = (model_size or "medium").strip().lower()
    dev = _resolve_device(device)
    cache_key = (key, dev)
    with _MODEL_LOCK:
        if cache_key not in _MODELS:
            _register_nvidia_dll_dirs()
            from faster_whisper import WhisperModel

            WHISPER_MODELS_DIR.mkdir(parents=True, exist_ok=True)
            compute_type = "float16" if dev == "cuda" else "int8"
            cpu_threads = min(12, max(4, os.cpu_count() or 4))
            model = WhisperModel(
                key,
                device=dev,
                compute_type=compute_type,
                cpu_threads=cpu_threads,
                download_root=str(WHISPER_MODELS_DIR),
            )
            batched = None
            try:
                from faster_whisper import BatchedInferencePipeline

                batched = BatchedInferencePipeline(model=model)
            except Exception:
                batched = None
            _MODELS[cache_key] = (model, batched)
        return _MODELS[cache_key]


def _cache_sidecar_path(audio_path: Path) -> Path:
    return audio_path.with_name(f"{audio_path.name}.align_cache.json")


def _read_transcript_cache(audio_path: Path, model_size: str) -> tuple[list[dict], float] | None:
    key_model = (model_size or "medium").strip().lower()
    try:
        st = audio_path.stat()
    except OSError:
        return None
    mem_key = (str(audio_path.resolve()), int(st.st_size), int(st.st_mtime_ns), key_model)
    hit = _TRANSCRIPT_CACHE.get(mem_key)
    if hit is not None:
        return hit
    sc = _cache_sidecar_path(audio_path)
    if sc.is_file():
        try:
            data = json.loads(sc.read_text(encoding="utf-8"))
            if (
                int(data.get("size", -1)) == int(st.st_size)
                and int(data.get("mtime_ns", -1)) == int(st.st_mtime_ns)
                and str(data.get("model") or "").strip().lower() == key_model
                and isinstance(data.get("words"), list)
            ):
                words = [
                    {
                        "word": str(w.get("word") or ""),
                        "start": float(w.get("start") or 0.0),
                        "end": float(w.get("end") or 0.0),
                    }
                    for w in data["words"]
                    if isinstance(w, dict)
                ]
                dur = float(data.get("duration") or 0.0)
                _TRANSCRIPT_CACHE[mem_key] = (words, dur)
                return words, dur
        except Exception:
            pass
    return None


def _write_transcript_cache(audio_path: Path, model_size: str, words: list[dict], dur: float) -> None:
    key_model = (model_size or "medium").strip().lower()
    try:
        st = audio_path.stat()
    except OSError:
        return
    mem_key = (str(audio_path.resolve()), int(st.st_size), int(st.st_mtime_ns), key_model)
    _TRANSCRIPT_CACHE[mem_key] = (words, dur)
    try:
        payload = {
            "size": int(st.st_size),
            "mtime_ns": int(st.st_mtime_ns),
            "model": key_model,
            "duration": float(dur),
            "words": words,
        }
        _cache_sidecar_path(audio_path).write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    except Exception:
        pass


def _is_cuda_runtime_error(exc: BaseException) -> bool:
    msg = str(exc).lower()
    return any(k in msg for k in ("cublas", "cudnn", "cuda", "curand", "cufft", "dll", "library"))


def _decode_audio_16k_mono(audio_path: Path, sampling_rate: int = 16000):
    """Decode any audio file to 16 kHz mono float32 ndarray (compatible with PyAV >= 19)."""
    import io
    import av
    import numpy as np

    resampler = av.audio.resampler.AudioResampler(
        format="s16",
        layout="mono",
        rate=sampling_rate,
    )
    buf = io.BytesIO()
    with av.open(str(audio_path), mode="r") as container:
        for frame in container.decode(audio=0):
            for out_frame in resampler.resample(frame):
                buf.write(out_frame.to_ndarray().tobytes())
        for out_frame in resampler.resample(None):
            buf.write(out_frame.to_ndarray().tobytes())
    raw = buf.getvalue()
    if not raw:
        return np.zeros(0, dtype=np.float32)
    return np.frombuffer(raw, dtype=np.int16).astype(np.float32) / 32768.0


def _collect_words(segments: Any, info: Any) -> tuple[list[dict], float]:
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


def transcribe_words_offline(
    audio_path: Path,
    model_size: str = "medium",
    use_cache: bool = True,
) -> tuple[list[dict], float]:
    """Run local faster-whisper (CUDA float16 + batched, with CPU fallback & transcript cache)."""
    global _CUDA_FAILED, _LAST_DEVICE
    if use_cache:
        cached = _read_transcript_cache(audio_path, model_size)
        if cached is not None:
            _LAST_DEVICE = "cache"
            return cached

    audio_array = _decode_audio_16k_mono(audio_path)

    def _run_with_device(dev: str) -> tuple[list[dict], float]:
        global _LAST_DEVICE
        actual_dev = _resolve_device(dev)
        entry = _get_whisper_model(model_size, device=actual_dev)
        if isinstance(entry, tuple) and len(entry) == 2:
            model, batched = entry
        else:
            model, batched = entry, None
        _LAST_DEVICE = actual_dev

        _FA_PUNCT = ".?!،؛؟«»:,)"
        if batched is not None:
            try:
                batch_sz = 16 if actual_dev == "cuda" else 8
                try:
                    segments, info = batched.transcribe(
                        audio_array,
                        language="fa",
                        word_timestamps=True,
                        vad_filter=True,
                        beam_size=1,
                        condition_on_previous_text=False,
                        batch_size=batch_sz,
                        append_punctuations=_FA_PUNCT,
                    )
                except TypeError:
                    segments, info = batched.transcribe(
                        audio_array,
                        language="fa",
                        word_timestamps=True,
                        vad_filter=True,
                        beam_size=1,
                        condition_on_previous_text=False,
                        batch_size=batch_sz,
                    )
                return _collect_words(segments, info)
            except RuntimeError as exc:
                if _is_cuda_runtime_error(exc):
                    raise
            except Exception:
                pass

        try:
            segments, info = model.transcribe(
                audio_array,
                language="fa",
                word_timestamps=True,
                vad_filter=True,
                beam_size=1,
                condition_on_previous_text=False,
                append_punctuations=_FA_PUNCT,
            )
        except TypeError:
            segments, info = model.transcribe(
                audio_array,
                language="fa",
                word_timestamps=True,
                vad_filter=True,
                beam_size=1,
                condition_on_previous_text=False,
            )
        return _collect_words(segments, info)

    try:
        words, dur = _run_with_device("auto")
    except RuntimeError as exc:
        if not _CUDA_FAILED and _is_cuda_runtime_error(exc):
            _CUDA_FAILED = True
            words, dur = _run_with_device("cpu")
        else:
            raise

    _write_transcript_cache(audio_path, model_size, words, dur)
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

        # Detect audio/script mismatch or multi-part partial slice (never silently mislead user)
        align_warn = ""
        has_nar = any(bool((p.get("narration") or "").strip()) for p in plans)
        if has_nar and words:
            p_full = "".join(_norm_fa(p.get("narration") or "") for p in plans)
            w_chars = []
            w_starts_m = []
            w_ends_m = []
            for w in sorted(words, key=lambda x: (float(x.get("start") or 0.0), float(x.get("end") or 0.0))):
                nw = _norm_fa(str(w.get("word") or ""))
                ws = max(0.0, float(w.get("start") or 0.0))
                we = max(ws, float(w.get("end") or ws))
                for ch in nw:
                    w_chars.append(ch)
                    w_starts_m.append(ws)
                    w_ends_m.append(we)
            w_full = "".join(w_chars)
            if p_full and w_full:
                sm_c = difflib.SequenceMatcher(None, p_full, w_full, autojunk=False)
                blocks = [b for b in sm_c.get_matching_blocks() if b.size > 0]
                matched = sum(b.size for b in blocks)
                match_ratio = matched / max(1, len(p_full))
                strong = [b for b in blocks if b.size >= 4] or blocks
                lead_sec = w_starts_m[strong[0].b] if strong else 0.0
                matched_end = w_ends_m[min(len(w_ends_m) - 1, strong[-1].b + strong[-1].size - 1)] if strong else total_sec
                tail_gap = max(0.0, total_sec - matched_end)
                if match_ratio < 0.45:
                    align_warn = f"هشدار هم‌ترازی صوت: فقط {int(match_ratio * 100)}٪ متن نریشن در این فایل صوتی پیدا شد؛ احتمالاً فایل صوتی متعلق به قسمت دیگری است."
                elif lead_sec > 15.0 or tail_gap > 20.0:
                    align_warn = f"توجه: متن این قسمت فقط در بازه {lead_sec:.1f} تا {matched_end:.1f} ثانیه از فایل صوتی ({total_sec:.1f} ثانیه) قرار دارد؛ احتمالاً فایل صوتی چندقسمتی است."

        db.ex(
            "UPDATE episodes SET audio_align_status='done', audio_align_error=?, warning=? WHERE id=?",
            ("", align_warn or None, episode_id),
        )

        # Keep decoupage.txt & Excel sheets synced with the new exact timestamps
        ep_fresh = db.one("SELECT * FROM episodes WHERE id=?", (episode_id,))
        saved_plans = db.q("SELECT * FROM plans WHERE episode_id=? ORDER BY number, id", (episode_id,))
        if ep_fresh and ep_fresh.get("folder") and Path(ep_fresh["folder"]).exists():
            from . import excel_io, storage

            storage.write_decoupage_txt(ep_fresh["folder"], ep_fresh, saved_plans)
            try:
                excel_io.write_episode_excel(ep_fresh["folder"], ep_fresh, saved_plans, stage="decoupage")
                if ep_fresh.get("workflow_stage") != "decoupage":
                    excel_io.write_episode_excel(ep_fresh["folder"], ep_fresh, saved_plans, stage="prompts")
            except Exception:
                pass
        return {"ok": True, "episode_id": episode_id, "plans_aligned": len(aligned), "words_count": len(words)}
    except Exception as exc:
        db.ex(
            "UPDATE episodes SET audio_align_status='error', audio_align_error=? WHERE id=?",
            (str(exc)[:300], episode_id),
        )
        raise
