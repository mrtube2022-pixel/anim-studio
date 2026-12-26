"""Folder naming, Persian-to-English slugification, audio duration & decoupage text export."""
from __future__ import annotations

import re
import shutil
import struct
import subprocess
import wave
from datetime import date
from pathlib import Path

import jdatetime

_BAD = re.compile(r'[<>:"/\\|?*\x00-\x1f]')

_PERSIAN_LATIN_MAP: dict[str, str] = {
    "آ": "a", "ا": "a", "أ": "a", "إ": "e", "ء": "", "ئ": "y", "ؤ": "o",
    "ب": "b", "پ": "p", "ت": "t", "ث": "s", "ج": "j", "چ": "ch", "ح": "h",
    "خ": "kh", "د": "d", "ذ": "z", "ر": "r", "ز": "z", "ژ": "zh", "س": "s",
    "ش": "sh", "ص": "s", "ض": "z", "ط": "t", "ظ": "z", "ع": "a", "غ": "gh",
    "ف": "f", "ق": "gh", "ک": "k", "ك": "k", "گ": "g", "ل": "l", "م": "m",
    "ن": "n", "و": "v", "ه": "h", "ة": "h", "ی": "y", "ي": "y", "ى": "y",
    "۰": "0", "۱": "1", "۲": "2", "۳": "3", "۴": "4",
    "۵": "5", "۶": "6", "۷": "7", "۸": "8", "۹": "9",
    "٠": "0", "١": "1", "٢": "2", "٣": "3", "٤": "4",
    "٥": "5", "٦": "6", "٧": "7", "٨": "8", "٩": "9",
    "\u200c": "_",
}


def slugify_english(name: str, fallback: str = "project") -> str:
    """Transliterate Persian/Arabic/Unicode project name into a clean ASCII slug."""
    raw = (name or "").strip()
    if not raw:
        return fallback
    chars: list[str] = []
    for ch in raw:
        if ch in _PERSIAN_LATIN_MAP:
            chars.append(_PERSIAN_LATIN_MAP[ch])
        elif ch.isascii() and (ch.isalnum() or ch in ("_", "-")):
            chars.append(ch.lower())
        elif ch.isspace() or ch in (".", "/", "\\", "،", "؛", ":", "|"):
            chars.append("_")
    slug = "".join(chars)
    slug = re.sub(r"[-]+", "_", slug)
    slug = re.sub(r"_+", "_", slug).strip("_")
    slug = slug[:40].strip("_")
    return slug or fallback


def _mp3_duration_sec(data: bytes) -> float | None:
    """Lightweight pure-Python MP3 duration parser (ID3v2 skip + Xing/VBRI or CBR estimate)."""
    pos = 0
    n = len(data)
    if n < 10:
        return None
    if data[:3] == b"ID3":
        # Synchsafe 28-bit size
        size = ((data[6] & 0x7F) << 21) | ((data[7] & 0x7F) << 14) | ((data[8] & 0x7F) << 7) | (data[9] & 0x7F)
        pos = 10 + size
        if data[5] & 0x10:  # footer present
            pos += 10
    # Find first MPEG sync word (0xFFE0)
    limit = min(n - 4, pos + 65536)
    while pos < limit:
        if data[pos] == 0xFF and (data[pos + 1] & 0xE0) == 0xE0:
            b1, b2, b3 = data[pos + 1], data[pos + 2], data[pos + 3]
            ver_id = (b1 >> 3) & 0x03
            layer = (b1 >> 1) & 0x03
            br_idx = (b2 >> 4) & 0x0F
            sr_idx = (b2 >> 2) & 0x03
            if ver_id != 1 and layer == 1 and 0 < br_idx < 15 and sr_idx < 3:
                sr_table = {
                    3: (44100, 48000, 32000),  # MPEG1
                    2: (22050, 24000, 16000),  # MPEG2
                    0: (11025, 12000, 8000),   # MPEG2.5
                }
                br_mpeg1 = (0, 32, 40, 48, 56, 64, 80, 96, 112, 128, 160, 192, 224, 256, 320)
                br_mpeg2 = (0, 8, 16, 24, 32, 40, 48, 56, 64, 80, 96, 112, 128, 144, 160)
                sample_rate = sr_table[ver_id][sr_idx]
                bitrate_kbps = (br_mpeg1 if ver_id == 3 else br_mpeg2)[br_idx]
                samples_per_frame = 1152 if ver_id == 3 else 576
                # Check Xing/Info VBR header
                channel_mode = (b3 >> 6) & 0x03
                side_info = (17 if channel_mode == 3 else 32) if ver_id == 3 else (9 if channel_mode == 3 else 17)
                xing_pos = pos + 4 + side_info
                if xing_pos + 12 <= n and data[xing_pos:xing_pos + 4] in (b"Xing", b"Info"):
                    flags = struct.unpack(">I", data[xing_pos + 4:xing_pos + 8])[0]
                    if flags & 0x01:
                        frames = struct.unpack(">I", data[xing_pos + 8:xing_pos + 12])[0]
                        if frames > 0:
                            return round(frames * samples_per_frame / sample_rate, 2)
                # Check VBRI header
                vbri_pos = pos + 4 + 32
                if vbri_pos + 18 <= n and data[vbri_pos:vbri_pos + 4] == b"VBRI":
                    frames = struct.unpack(">I", data[vbri_pos + 14:vbri_pos + 18])[0]
                    if frames > 0:
                        return round(frames * samples_per_frame / sample_rate, 2)
                # CBR fallback (strip trailing 128-byte ID3v1 tag if present)
                end_pos = n - 128 if (n >= pos + 128 and data[n - 128:n - 125] == b"TAG") else n
                audio_bytes = max(0, end_pos - pos)
                if bitrate_kbps > 0 and audio_bytes > 0:
                    return round((audio_bytes * 8.0) / (bitrate_kbps * 1000.0), 2)
        pos += 1
    return None


def _flac_duration_sec(data: bytes) -> float | None:
    if len(data) < 42 or data[:4] != b"fLaC":
        return None
    # STREAMINFO starts at byte 8 (4-byte header at 4..8)
    block_type = data[4] & 0x7F
    if block_type != 0:
        return None
    sr_ch_bps_samples = struct.unpack(">Q", data[18:26])[0]
    sample_rate = (sr_ch_bps_samples >> 44) & 0xFFFFF
    total_samples = sr_ch_bps_samples & 0xFFFFFFFFF
    if sample_rate > 0 and total_samples > 0:
        return round(total_samples / sample_rate, 2)
    return None


def _mp4_duration_sec(data: bytes) -> float | None:
    idx = data.find(b"mvhd")
    if idx == -1 or idx + 28 > len(data):
        return None
    version = data[idx + 4]
    if version == 0 and idx + 24 <= len(data):
        timescale, duration = struct.unpack(">II", data[idx + 16:idx + 24])
    elif version == 1 and idx + 36 <= len(data):
        timescale = struct.unpack(">I", data[idx + 24:idx + 28])[0]
        duration = struct.unpack(">Q", data[idx + 28:idx + 36])[0]
    else:
        return None
    if timescale > 0 and duration > 0:
        return round(duration / timescale, 2)
    return None


def _ogg_duration_sec(data: bytes) -> float | None:
    if len(data) < 64 or not data.startswith(b"OggS"):
        return None
    # Vorbis identification header sample rate
    vidx = data.find(b"\x01vorbis")
    sample_rate = 0
    if vidx != -1 and vidx + 16 <= len(data):
        sample_rate = struct.unpack("<I", data[vidx + 12:vidx + 16])[0]
    elif b"OpusHead" in data[:128]:
        sample_rate = 48000
    if sample_rate <= 0:
        return None
    search_end = len(data)
    while search_end > 0:
        last_ogg = data.rfind(b"OggS", 0, search_end)
        if last_ogg == -1:
            break
        if last_ogg + 14 <= len(data):
            granule = struct.unpack("<q", data[last_ogg + 6:last_ogg + 14])[0]
            if granule > 0:
                return round(granule / sample_rate, 2)
        search_end = last_ogg
    return None


def measure_audio_duration(path: Path) -> float | None:
    """Read exact audio duration in seconds without mandatory external dependencies."""
    if not path.is_file():
        return None
    ext = path.suffix.lower()
    if ext == ".wav":
        try:
            with wave.open(str(path), "rb") as wf:
                fr = wf.getframerate()
                nf = wf.getnframes()
                if fr > 0 and nf > 0:
                    return round(nf / fr, 2)
        except Exception:
            pass
    # Try ffprobe if installed on system
    ffprobe = shutil.which("ffprobe")
    if ffprobe:
        try:
            res = subprocess.run(
                [ffprobe, "-v", "error", "-show_entries", "format=duration", "-of", "default=noprint_wrappers=1:nokey=1", str(path)],
                capture_output=True,
                text=True,
                timeout=8,
            )
            if res.returncode == 0 and res.stdout.strip():
                val = float(res.stdout.strip())
                if val > 0:
                    return round(val, 2)
        except Exception:
            pass
    try:
        data = path.read_bytes()
    except Exception:
        return None
    if ext == ".mp3":
        return _mp3_duration_sec(data)
    if ext == ".flac":
        return _flac_duration_sec(data)
    if ext in (".m4a", ".mp4", ".aac"):
        return _mp4_duration_sec(data)
    if ext == ".ogg":
        return _ogg_duration_sec(data)
    return None


def safe_name(name: str) -> str:
    n = _BAD.sub(" ", name).strip().rstrip(". ")
    return re.sub(r"\s+", " ", n)[:80] or "بدون نام"


def date_label(calendar: str, d: date | None = None) -> str:
    d = d or date.today()
    if calendar == "jalali":
        return jdatetime.date.fromgregorian(date=d).strftime("%Y-%m-%d")
    return d.strftime("%Y-%m-%d")


def episode_folder(base: str, label: str, name: str) -> Path:
    root = Path(base) / f"{label} - {safe_name(name)}"
    p, i = root, 2
    while p.exists() and any(p.iterdir()):
        p = root.with_name(f"{root.name} ({i})")
        i += 1
    return p


def plan_dir(folder: str | Path, number: int) -> Path:
    return Path(folder) / f"Plan_{number:02d}"


def fmt_sec(s) -> str:
    if s is None:
        return "?"
    s = float(s)
    return f"{int(s)}" if s.is_integer() else f"{s:.1f}"


def text_range(text: str, n: int = 4) -> tuple[str, str]:
    w = (text or "").split()
    if not w:
        return "", ""
    if len(w) <= n * 2:
        return " ".join(w[:max(1, len(w) // 2)]), " ".join(w[max(1, len(w) // 2):]) or w[-1]
    return " ".join(w[:n]), " ".join(w[-n:])


def render_decoupage_txt(episode: dict, plans: list[dict]) -> str:
    lines = [f"قسمت: {episode['name']}", f"تاریخ: {episode.get('date_label','')}"]
    if plans and plans[-1].get("end_sec") is not None:
        lines.append(f"مدت کل: {fmt_sec(plans[-1]['end_sec'])} ثانیه   |   تعداد پلان: {len(plans)}")
    lines.append("")
    for p in plans:
        lines.append(f"پلان {p['number']}  |  از ثانیه {fmt_sec(p['start_sec'])} تا ثانیه {fmt_sec(p['end_sec'])}")
        if p.get("narration"):
            a, b = text_range(p["narration"])
            lines.append(f"بازه متن: از «{a} …» تا «… {b}»")
            lines.append(f"متن کامل: {p['narration']}")
        if p.get("decoupage_text"):
            lines.append(f"دکوپاژ: {p['decoupage_text']}")
        if p.get("video_note"):
            lines.append(f"ویدیو: {p['video_note']}")
        if p.get("mood"):
            lines.append(f"حالت: {p['mood']}")
        if p.get("is_contrast") or p.get("director_note"):
            tag = "[تضاد با نریشن] " if p.get("is_contrast") else ""
            lines.append(f"کارگردانی: {tag}{p.get('director_note') or ''}".strip())
        lines.append(f"توصیف تصویر (موضوع): {p['frame_text']}")
        lines.append("")
    return "\n".join(lines)


def write_decoupage_txt(folder: str | Path, episode: dict, plans: list[dict]) -> Path:
    out = Path(folder) / "decoupage.txt"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(render_decoupage_txt(episode, plans), encoding="utf-8-sig")
    return out
