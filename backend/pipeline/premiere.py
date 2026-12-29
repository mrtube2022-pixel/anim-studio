"""Adobe Premiere Pro xmeml timeline builder, launcher & CEP bridge (Stage 4)."""
from __future__ import annotations

import csv
import ctypes
import os
import re
import shutil
import subprocess
import threading
import time
import uuid
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Iterable
from urllib.parse import quote

from PIL import Image

from . import storage

CEP_EXTENSION_ID = "com.araagent.premiere"
CEP_SRC_DIR = Path(__file__).resolve().parent.parent / "premiere_cep"

_BRIDGE_LOCK = threading.Lock()
_PENDING_JOBS: list[dict] = []
_LAST_JOB: dict | None = None
_LAST_HEARTBEAT: float = 0.0
_LAST_PROJECT: str = ""
_LAST_RESULT: dict | None = None

_PREMIERE_EXE_NAMES = ("Adobe Premiere Pro.exe", "Premiere.exe")


def _parse_premiere_version_tuple(raw_ver: str, label: str = "") -> tuple[int, int, int, int, int]:
    """Normalize Premiere marketing years (2024..2026) and internal majors (24..26) for sorting."""
    nums = [int(x) for x in re.findall(r"\d+", raw_ver or "")]
    if not nums and label:
        nums = [int(x) for x in re.findall(r"\d+", label)]
    if not nums:
        major, minor, patch, build = 0, 0, 0, 0
    else:
        padded = (nums + [0, 0, 0, 0])[:4]
        major, minor, patch, build = padded

    if major >= 2000:
        norm_year = major
    elif major in (14, 15):
        norm_year = {14: 2020, 15: 2021}[major]
    elif 22 <= major <= 99:
        norm_year = 2000 + major
    else:
        norm_year = major

    combined_label = f"{label or ''} {raw_ver or ''}".lower()
    stable_flag = 0 if "beta" in combined_label else 1
    return (norm_year, minor, patch, build, stable_flag)


def _get_windows_exe_version(exe_path: Path) -> str | None:
    """Extract PE FileVersion (VS_FIXEDFILEINFO) via ctypes on Windows without external deps."""
    if os.name != "nt":
        return None
    try:
        path_str = str(exe_path)
        ver_dll = ctypes.windll.version  # type: ignore[attr-defined]
        handle = ctypes.c_uint32(0)
        size = ver_dll.GetFileVersionInfoSizeW(path_str, ctypes.byref(handle))
        if not size:
            return None
        buf = ctypes.create_string_buffer(size)
        if not ver_dll.GetFileVersionInfoW(path_str, 0, size, buf):
            return None

        class _VS_FIXEDFILEINFO(ctypes.Structure):
            _fields_ = [
                ("dwSignature", ctypes.c_uint32),
                ("dwStrucVersion", ctypes.c_uint32),
                ("dwFileVersionMS", ctypes.c_uint32),
                ("dwFileVersionLS", ctypes.c_uint32),
                ("dwProductVersionMS", ctypes.c_uint32),
                ("dwProductVersionLS", ctypes.c_uint32),
                ("dwFileFlagsMask", ctypes.c_uint32),
                ("dwFileFlags", ctypes.c_uint32),
                ("dwFileOS", ctypes.c_uint32),
                ("dwFileType", ctypes.c_uint32),
                ("dwFileSubtype", ctypes.c_uint32),
                ("dwFileDateMS", ctypes.c_uint32),
                ("dwFileDateLS", ctypes.c_uint32),
            ]

        ptr = ctypes.c_void_p()
        length = ctypes.c_uint32(0)
        if not ver_dll.VerQueryValueW(buf, "\\", ctypes.byref(ptr), ctypes.byref(length)):
            return None
        if not ptr.value or length.value < ctypes.sizeof(_VS_FIXEDFILEINFO):
            return None
        info = ctypes.cast(ptr, ctypes.POINTER(_VS_FIXEDFILEINFO)).contents
        if info.dwSignature != 0xFEEF04BD:
            return None
        ms = info.dwFileVersionMS
        ls = info.dwFileVersionLS
        return f"{ms >> 16}.{ms & 0xFFFF}.{ls >> 16}.{ls & 0xFFFF}"
    except Exception:
        return None


def _extract_version_label(text: str) -> str:
    m = re.search(r"((?:20\d{2}|\d{2})(?:\.\d+){0,3})", text or "")
    return m.group(1) if m else (text or "").strip()


def _find_exe_in_dir(directory: Path) -> Path | None:
    if not directory.is_dir():
        return None
    for exe_name in _PREMIERE_EXE_NAMES:
        cand = directory / exe_name
        if cand.is_file():
            return cand
    return None


def _adobe_search_roots(extra_roots: Iterable[str | Path] | None = None) -> list[Path]:
    """Return candidate Adobe install directories across standard paths and fixed Windows drives."""
    candidates: list[Path] = []
    for env_key, suffix in (
        ("ProgramFiles", ("Adobe",)),
        ("ProgramFiles(x86)", ("Adobe",)),
        ("LocalAppData", ("Programs", "Adobe")),
    ):
        base = os.environ.get(env_key)
        if base:
            candidates.append(Path(base).joinpath(*suffix))

    if os.name == "nt":
        try:
            get_drive_type = ctypes.windll.kernel32.GetDriveTypeW  # type: ignore[attr-defined]
            for letter in "ABCDEFGHIJKLMNOPQRSTUVWXYZ":
                drive = f"{letter}:\\"
                if get_drive_type(drive) == 3:  # DRIVE_FIXED
                    dp = Path(drive)
                    candidates.append(dp / "Program Files" / "Adobe")
                    candidates.append(dp / "Program Files (x86)" / "Adobe")
                    candidates.append(dp / "Adobe")
        except Exception:
            pass

    if extra_roots:
        for r in extra_roots:
            if r:
                candidates.append(Path(r))

    out: list[Path] = []
    seen: set[str] = set()
    for c in candidates:
        key = os.path.normcase(os.path.abspath(str(c)))
        if key not in seen:
            seen.add(key)
            out.append(c)
    return out


def _scan_windows_registry() -> list[dict]:
    """Discover Adobe Premiere Pro installations from Windows Registry."""
    if os.name != "nt":
        return []
    try:
        import winreg
    except Exception:
        return []

    entries: list[dict] = []

    def _reg_str(key, name: str = "") -> str:
        try:
            val, _ = winreg.QueryValueEx(key, name)
            return str(val or "").strip().strip('"')
        except OSError:
            return ""

    # 1. App Paths
    for hive in (winreg.HKEY_LOCAL_MACHINE, winreg.HKEY_CURRENT_USER):
        for view_flag in (0, getattr(winreg, "KEY_WOW64_64KEY", 0), getattr(winreg, "KEY_WOW64_32KEY", 0)):
            try:
                access = winreg.KEY_READ | view_flag
                with winreg.OpenKey(hive, r"SOFTWARE\Microsoft\Windows\CurrentVersion\App Paths\Adobe Premiere Pro.exe", 0, access) as k:
                    exe_val = _reg_str(k, "")
                    dir_val = _reg_str(k, "Path")
                    exe_path = Path(exe_val) if exe_val else None
                    if (not exe_path or not exe_path.is_file()) and dir_val:
                        exe_path = _find_exe_in_dir(Path(dir_val))
                    if exe_path and exe_path.is_file():
                        entries.append({
                            "exe": str(exe_path),
                            "version": "",
                            "name": exe_path.parent.name,
                            "source": "registry",
                        })
            except OSError:
                pass

    # 2. HKLM\SOFTWARE\Adobe\Premiere Pro\* and WOW6432Node
    for reg_path in (r"SOFTWARE\Adobe\Premiere Pro", r"SOFTWARE\WOW6432Node\Adobe\Premiere Pro"):
        try:
            with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, reg_path, 0, winreg.KEY_READ) as root_key:
                idx = 0
                while True:
                    try:
                        sub_name = winreg.EnumKey(root_key, idx)
                        idx += 1
                    except OSError:
                        break
                    try:
                        with winreg.OpenKey(root_key, sub_name, 0, winreg.KEY_READ) as sk:
                            exe_val = _reg_str(sk, "Executable")
                            exe_path = Path(exe_val) if exe_val else None
                            if not exe_path or not exe_path.is_file():
                                for val_name in ("InstallPath", "Root", ""):
                                    d_val = _reg_str(sk, val_name)
                                    if d_val:
                                        cand = _find_exe_in_dir(Path(d_val))
                                        if cand:
                                            exe_path = cand
                                            break
                            if exe_path and exe_path.is_file():
                                entries.append({
                                    "exe": str(exe_path),
                                    "version": _extract_version_label(sub_name),
                                    "name": exe_path.parent.name,
                                    "source": "registry",
                                })
                    except OSError:
                        pass
        except OSError:
            pass

    # 3. Uninstall keys (HKLM, WOW6432Node, HKCU)
    uninstall_locations = (
        (winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall"),
        (winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\WOW6432Node\Microsoft\Windows\CurrentVersion\Uninstall"),
        (winreg.HKEY_CURRENT_USER, r"SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall"),
    )
    for hive, u_path in uninstall_locations:
        try:
            with winreg.OpenKey(hive, u_path, 0, winreg.KEY_READ) as u_key:
                idx = 0
                while True:
                    try:
                        sub_name = winreg.EnumKey(u_key, idx)
                        idx += 1
                    except OSError:
                        break
                    try:
                        with winreg.OpenKey(u_key, sub_name, 0, winreg.KEY_READ) as sk:
                            disp_name = _reg_str(sk, "DisplayName")
                            if "adobe premiere pro" not in disp_name.lower():
                                continue
                            disp_ver = _reg_str(sk, "DisplayVersion")
                            install_loc = _reg_str(sk, "InstallLocation")
                            disp_icon = _reg_str(sk, "DisplayIcon")
                            exe_path: Path | None = None
                            if install_loc:
                                exe_path = _find_exe_in_dir(Path(install_loc))
                            if not exe_path and disp_icon:
                                icon_clean = disp_icon.split(",")[0].strip().strip('"')
                                cand = Path(icon_clean)
                                if cand.is_file() and cand.name.lower() in {n.lower() for n in _PREMIERE_EXE_NAMES}:
                                    exe_path = cand
                            if exe_path and exe_path.is_file():
                                entries.append({
                                    "exe": str(exe_path),
                                    "version": disp_ver or _extract_version_label(disp_name),
                                    "name": disp_name or exe_path.parent.name,
                                    "source": "registry",
                                })
                    except OSError:
                        pass
        except OSError:
            pass

    return entries


def detect_premiere_installations(
    extra_roots: Iterable[str | Path] | None = None,
    registry_entries: Iterable[dict] | None = None,
) -> list[dict]:
    """Discover Adobe Premiere Pro installations across Registry, drives/roots, and PATH, newest first."""
    found: list[dict] = []
    seen_exes: set[str] = set()

    def _add_candidate(
        exe_path: Path,
        source: str,
        version_hint: str = "",
        name_hint: str = "",
    ) -> None:
        if not exe_path.is_file():
            return
        try:
            resolved = str(exe_path.resolve())
        except OSError:
            resolved = str(exe_path)
        key = resolved.lower()
        if key in seen_exes:
            return
        seen_exes.add(key)

        pe_ver = _get_windows_exe_version(exe_path) or ""
        folder_name = exe_path.parent.name
        display_name = (name_hint or folder_name).strip() or folder_name
        display_ver = (version_hint or "").strip()
        if not display_ver:
            m = re.search(r"((?:20\d{2}|\d{2})(?:\.\d+){0,2})", display_name)
            if m:
                display_ver = m.group(1)
            elif pe_ver:
                display_ver = pe_ver
            else:
                display_ver = display_name

        found.append({
            "version": display_ver,
            "file_version": pe_ver,
            "name": display_name,
            "exe": resolved,
            "source": source,
        })

    # 1. Registry entries (injected or live Windows Registry)
    reg_items = list(registry_entries) if registry_entries is not None else _scan_windows_registry()
    for item in reg_items:
        raw_exe = (item.get("exe") or "").strip()
        if not raw_exe:
            continue
        _add_candidate(
            Path(raw_exe),
            source=str(item.get("source") or "registry"),
            version_hint=str(item.get("version") or ""),
            name_hint=str(item.get("name") or ""),
        )

    # 2. Filesystem roots (standard dirs, fixed drives, extra_roots)
    for root in _adobe_search_roots(extra_roots=extra_roots):
        if not root.is_dir():
            continue
        if "premiere" in root.name.lower():
            direct = _find_exe_in_dir(root)
            if direct:
                _add_candidate(direct, source="filesystem", name_hint=root.name)
        try:
            subs = list(root.glob("*Premiere*"))
        except OSError:
            subs = []
        for sub in subs:
            if not sub.is_dir():
                continue
            exe = _find_exe_in_dir(sub)
            if exe:
                _add_candidate(exe, source="filesystem", name_hint=sub.name)
            try:
                for child in sub.iterdir():
                    if child.is_dir():
                        child_exe = _find_exe_in_dir(child)
                        if child_exe:
                            _add_candidate(child_exe, source="filesystem", name_hint=child.name)
            except OSError:
                pass

    # 3. PATH fallback
    which_exe = shutil.which("Adobe Premiere Pro.exe")
    if which_exe:
        p = Path(which_exe)
        _add_candidate(p, source="path", name_hint=p.parent.name)

    def _sort_key(item: dict) -> tuple[tuple[int, int, int, int, int], str]:
        t_ver = _parse_premiere_version_tuple(item.get("version") or "", item.get("name") or "")
        pe_ver = item.get("file_version") or ""
        if pe_ver:
            t_pe = _parse_premiere_version_tuple(pe_ver, item.get("name") or "")
            best_tuple = max(t_ver, t_pe)
        else:
            best_tuple = t_ver
        return (best_tuple, str(item.get("exe") or "").lower())

    found.sort(key=_sort_key, reverse=True)
    return found


def resolve_premiere_exe(preferred: str = "auto") -> dict | None:
    """Resolve the requested Premiere version/path, or newest installed."""
    pref = (preferred or "auto").strip()
    installs = detect_premiere_installations()

    if pref and pref.lower() != "auto":
        p = Path(pref)
        pref_lower = pref.lower()
        try:
            pref_resolved_lower = str(p.resolve()).lower() if p.exists() else ""
        except OSError:
            pref_resolved_lower = ""

        # 1. Exact executable path match against detected installs
        for inst in installs:
            inst_exe_lower = inst["exe"].lower()
            if pref_lower == inst_exe_lower or (pref_resolved_lower and pref_resolved_lower == inst_exe_lower):
                return inst

        # 2. Direct existing file path (custom location not in standard roots)
        if p.is_file():
            resolved = str(p.resolve())
            pe_ver = _get_windows_exe_version(p) or ""
            ver = _extract_version_label(p.parent.name) or pe_ver or p.parent.name
            return {
                "version": ver,
                "file_version": pe_ver,
                "name": p.parent.name,
                "exe": resolved,
                "source": "custom",
            }

        if not installs:
            return None

        # 3. Exact version string match
        for inst in installs:
            if inst["version"].lower() == pref_lower:
                return inst

        # 4. Normalized major / minor version match (respecting Beta vs stable flag first)
        pref_nums = re.findall(r"\d+", pref)
        if pref_nums:
            pref_tuple = _parse_premiere_version_tuple(pref, pref)
            if len(pref_nums) >= 2:
                for inst in installs:
                    iv = _parse_premiere_version_tuple(inst["version"], inst["name"])
                    if (iv[0], iv[1], iv[4]) == (pref_tuple[0], pref_tuple[1], pref_tuple[4]):
                        return inst
            for inst in installs:
                iv = _parse_premiere_version_tuple(inst["version"], inst["name"])
                if pref_tuple[0] > 0 and (iv[0], iv[4]) == (pref_tuple[0], pref_tuple[4]):
                    return inst
            # Fallback if requested stability variant (Beta vs stable) isn't installed for that version
            if len(pref_nums) >= 2:
                for inst in installs:
                    iv = _parse_premiere_version_tuple(inst["version"], inst["name"])
                    if (iv[0], iv[1]) == (pref_tuple[0], pref_tuple[1]):
                        return inst
            for inst in installs:
                iv = _parse_premiere_version_tuple(inst["version"], inst["name"])
                if pref_tuple[0] > 0 and iv[0] == pref_tuple[0]:
                    return inst

        # 5. Display name match
        for inst in installs:
            if pref_lower in inst["name"].lower():
                return inst

    return installs[0] if installs else None


def premiere_xml_path(folder: str | Path, episode_name: str) -> Path:
    return Path(folder) / f"{storage.safe_name(episode_name)}_premiere.xml"


def _file_url(path: Path) -> str:
    posix = path.resolve().as_posix()
    if not posix.startswith("/"):
        posix = "/" + posix
    return "file://localhost" + quote(posix, safe="/:")


def _image_dimensions(path: Path, default_w: int = 1920, default_h: int = 1080) -> tuple[int, int]:
    try:
        with Image.open(path) as im:
            w, h = im.size
            if w > 0 and h > 0:
                return int(w), int(h)
    except Exception:
        pass
    return default_w, default_h


def _sub(parent: ET.Element, tag: str, text: str | int | float | None = None) -> ET.Element:
    el = ET.SubElement(parent, tag)
    if text is not None:
        el.text = str(text)
    return el


def _video_meta(path: Path, default_w: int = 1920, default_h: int = 1080) -> tuple[int, int]:
    """Probe actual MP4 dimensions via already-installed PyAV (no external ffprobe required)."""
    try:
        import av

        with av.open(str(path)) as container:
            v_streams = [s for s in container.streams if s.type == "video"]
            if v_streams:
                vw = int(v_streams[0].width or 0)
                vh = int(v_streams[0].height or 0)
                if vw > 0 and vh > 0:
                    return vw, vh
    except Exception:
        pass
    return default_w, default_h


def _is_ntsc_2997(fps: int | float) -> bool:
    return abs(float(fps) - 29.97) < 0.05


def _add_rate(parent: ET.Element, fps: int | float) -> None:
    rate = _sub(parent, "rate")
    if _is_ntsc_2997(fps):
        _sub(rate, "timebase", 30)
        _sub(rate, "ntsc", "TRUE")
    else:
        _sub(rate, "timebase", int(round(float(fps))))
        _sub(rate, "ntsc", "FALSE")


def _add_timecode(parent: ET.Element, fps: int | float) -> None:
    tc = _sub(parent, "timecode")
    _add_rate(tc, fps)
    _sub(tc, "string", "00:00:00:00")
    _sub(tc, "frame", 0)
    _sub(tc, "displayformat", "NDF")


def build_premiere_xml(
    episode: dict,
    plans: Iterable[dict],
    fps: int | float = 25,
    default_sec: float = 4.0,
    width: int = 1920,
    height: int = 1080,
    audio_path: str | Path | None = None,
    timing_mode: str = "fixed",
    min_sec: float = 1.5,
    video_clips: dict[int, dict] | None = None,
    video_mode: str = "images_only",
    audio_mode: str = "full",
) -> tuple[Path, dict]:
    """Generate a Premiere Pro-compatible Final Cut Pro XML (xmeml v4) timeline.

    - video_mode="images_only" (default): Track V1 has approved/first still image per plan; V2+ has alternate stills.
    - video_mode="replace_with_videos": Track V1 uses saved video clip when present (still images shift to V2+ disabled).
    - video_mode="video_overlay": Keeps still tracks V1..Vk and places saved video clips on an enabled top track V(k+1).
    - Audio A1 (optional): narration audio file if present.
    - timing_mode="fixed": always uses default_sec per plan.
    - timing_mode="decoupage": uses plan start_sec..end_sec clamped to at least min_sec (fallback default_sec).
    """
    fps_f = float(fps or 25)
    if _is_ntsc_2997(fps_f):
        fps_val: int | float = 29.97
    elif int(round(fps_f)) in (24, 25, 30, 50, 60):
        fps_val = int(round(fps_f))
    else:
        fps_val = 25
    fallback_sec = max(0.5, float(default_sec or 4.0))
    min_plan_sec = max(0.5, float(min_sec or 1.5))
    mode = "decoupage" if str(timing_mode or "").strip().lower() == "decoupage" else "fixed"
    v_mode = str(video_mode or "images_only").strip().lower()
    if v_mode not in ("images_only", "replace_with_videos", "video_overlay"):
        v_mode = "images_only"
    a_mode = "trim_to_video" if str(audio_mode or "").strip().lower() == "trim_to_video" else "full"

    folder = (episode.get("folder") or "").strip()
    if not folder:
        raise ValueError("پوشه خروجی این قسمت مشخص نیست.")

    sorted_plans = sorted(plans, key=lambda x: (int(x.get("number") or 0), int(x.get("id") or 0)))

    def _valid_video_for_plan(plan_row: dict) -> dict | None:
        if v_mode == "images_only":
            return None
        pid = int(plan_row.get("id") or 0)
        cand: dict | None = None
        if video_clips is not None:
            cand = video_clips.get(pid)
        else:
            vids = [
                v for v in (plan_row.get("videos") or [])
                if v.get("status") == "done" and v.get("path") and Path(v["path"]).is_file()
            ]
            if vids:
                vids.sort(key=lambda v: (0 if v.get("selected") else 1, int(v.get("idx") or 0), int(v.get("id") or 0)))
                cand = vids[0]
        if cand and cand.get("status") == "done" and cand.get("path") and Path(cand["path"]).is_file():
            return cand
        return None

    # Pre-collect plan entries with done images (and/or done videos in video modes) on disk
    is_audio_aligned = str(episode.get("audio_align_status") or "").strip().lower() == "done"
    effective_min_sec = 0.25 if (mode == "decoupage" and is_audio_aligned) else min_plan_sec
    timeline_entries: list[dict] = []
    max_variants = 0
    frame_cursor = 0
    for p in sorted_plans:
        imgs = [
            im for im in (p.get("images") or [])
            if im.get("status") == "done" and im.get("path") and Path(im["path"]).is_file()
        ]
        vid_row = _valid_video_for_plan(p)
        if v_mode == "images_only":
            if not imgs:
                continue
        else:
            if not imgs and not vid_row:
                continue

        # Primary image: approved first, then lowest idx
        imgs.sort(key=lambda im: (0 if im.get("review") == "approved" else 1, int(im.get("idx") or 0), int(im.get("id") or 0)))
        s_sec = p.get("start_sec")
        e_sec = p.get("end_sec")
        if mode == "decoupage" and s_sec is not None and e_sec is not None and float(e_sec) > float(s_sec):
            if is_audio_aligned:
                # Use cumulative end-frame delta so rounding never drifts over long episodes
                target_end_frame = round(float(e_sec) * fps_val)
                min_frames = max(1, round(effective_min_sec * fps_val))
                dur_frames = max(min_frames, target_end_frame - frame_cursor)
            else:
                dur_sec = max(effective_min_sec, float(e_sec) - float(s_sec))
                dur_frames = max(1, round(dur_sec * fps_val))
        else:
            dur_sec = fallback_sec
            dur_frames = max(1, round(dur_sec * fps_val))
        frame_cursor += dur_frames
        timeline_entries.append({
            "plan": p,
            "images": imgs,
            "video": vid_row,
            "dur_frames": dur_frames,
        })
        max_variants = max(max_variants, len(imgs))

    if not timeline_entries:
        if v_mode == "images_only":
            raise ValueError("هنوز هیچ تصویر تکمیل‌شده‌ای برای ارسال به پریمیر وجود ندارد.")
        raise ValueError("هنوز هیچ تصویر یا ویدیوی تکمیل‌شده‌ای برای ارسال به پریمیر وجود ندارد.")

    xmeml = ET.Element("xmeml", version="4")
    seq = ET.SubElement(xmeml, "sequence", id=f"seq_{episode.get('id', 1)}")
    _sub(seq, "uuid", str(uuid.uuid4()))
    ep_name = (episode.get("name") or "ARA AGENT Sequence").strip()
    _sub(seq, "name", ep_name)

    cursor = 0
    for entry in timeline_entries:
        entry["start"] = cursor
        cursor += entry["dur_frames"]
        entry["end"] = cursor
    video_total_frames = cursor
    audio_file_obj = Path(audio_path) if audio_path else None
    ep_audio_sec = float(episode.get("audio_sec") or 0.0)
    if a_mode == "full" and audio_file_obj and audio_file_obj.is_file() and ep_audio_sec > 0:
        audio_frames = max(video_total_frames, round(ep_audio_sec * fps_val))
    else:
        audio_frames = video_total_frames
    seq_total_frames = max(video_total_frames, audio_frames)

    _sub(seq, "duration", seq_total_frames)
    _add_rate(seq, fps_val)
    _add_timecode(seq, fps_val)

    media = _sub(seq, "media")
    video = _sub(media, "video")
    vfmt = _sub(video, "format")
    vsc = _sub(vfmt, "samplecharacteristics")
    _add_rate(vsc, fps_val)
    _sub(vsc, "width", width)
    _sub(vsc, "height", height)
    _sub(vsc, "anamorphic", "FALSE")
    _sub(vsc, "pixelaspectratio", "square")
    _sub(vsc, "fielddominance", "none")

    total_images_placed = 0
    total_videos_placed = 0
    file_id_counter = 1
    clip_id_counter = 1

    def _emit_image_clip(track_el: ET.Element, entry: dict, im: dict, fallback_idx: int) -> None:
        nonlocal file_id_counter, clip_id_counter, total_images_placed
        p = entry["plan"]
        img_path = Path(im["path"]).resolve()
        img_w, img_h = _image_dimensions(img_path, width, height)
        scale_pct = round(100.0 * max(width / img_w, height / img_h), 2)
        dur_frames = entry["dur_frames"]

        fid = f"file_{file_id_counter}"
        cid = f"clipitem_{clip_id_counter}"
        file_id_counter += 1
        clip_id_counter += 1
        total_images_placed += 1

        ci = ET.SubElement(track_el, "clipitem", id=cid)
        clip_label = f"Plan_{int(p.get('number') or 0):02d}_v{im.get('idx', fallback_idx)}"
        _sub(ci, "name", clip_label)
        _sub(ci, "enabled", "TRUE")
        _sub(ci, "duration", max(dur_frames, fps_val * 3600))
        _add_rate(ci, fps_val)
        _sub(ci, "start", entry["start"])
        _sub(ci, "end", entry["end"])
        _sub(ci, "in", 0)
        _sub(ci, "out", dur_frames)
        _sub(ci, "stillframe", "TRUE")

        f_el = ET.SubElement(ci, "file", id=fid)
        _sub(f_el, "name", img_path.name)
        _sub(f_el, "pathurl", _file_url(img_path))
        _add_rate(f_el, fps_val)
        _sub(f_el, "duration", max(dur_frames, fps_val * 3600))
        _add_timecode(f_el, fps_val)
        f_media = _sub(f_el, "media")
        f_vid = _sub(f_media, "video")
        f_sc = _sub(f_vid, "samplecharacteristics")
        _add_rate(f_sc, fps_val)
        _sub(f_sc, "width", img_w)
        _sub(f_sc, "height", img_h)
        _sub(f_sc, "pixelaspectratio", "square")

        st_el = _sub(ci, "sourcetrack")
        _sub(st_el, "mediatype", "video")
        _sub(st_el, "trackindex", 1)

        # Auto-fit 16:9 image cleanly into 1920x1080 frame
        flt = _sub(ci, "filter")
        eff = _sub(flt, "effect")
        _sub(eff, "name", "Basic Motion")
        _sub(eff, "effectid", "basic")
        _sub(eff, "effectcategory", "motion")
        _sub(eff, "effecttype", "motion")
        _sub(eff, "mediatype", "video")
        param = _sub(eff, "parameter")
        _sub(param, "parameterid", "scale")
        _sub(param, "name", "Scale")
        _sub(param, "valuemin", 0)
        _sub(param, "valuemax", 10000)
        _sub(param, "value", scale_pct)

    def _emit_video_clip(track_el: ET.Element, entry: dict, vid_row: dict) -> None:
        nonlocal file_id_counter, clip_id_counter, total_videos_placed
        p = entry["plan"]
        vid_path = Path(vid_row["path"]).resolve()
        dur_frames = entry["dur_frames"]

        fid = f"file_{file_id_counter}"
        cid = f"clipitem_{clip_id_counter}"
        file_id_counter += 1
        clip_id_counter += 1
        total_videos_placed += 1

        ci = ET.SubElement(track_el, "clipitem", id=cid)
        clip_label = f"Plan_{int(p.get('number') or 0):02d}_video"
        _sub(ci, "name", clip_label)
        _sub(ci, "enabled", "TRUE")
        _sub(ci, "duration", dur_frames)
        _add_rate(ci, fps_val)
        _sub(ci, "start", entry["start"])
        _sub(ci, "end", entry["end"])
        _sub(ci, "in", 0)
        _sub(ci, "out", dur_frames)
        _sub(ci, "stillframe", "FALSE")

        f_el = ET.SubElement(ci, "file", id=fid)
        _sub(f_el, "name", vid_path.name)
        _sub(f_el, "pathurl", _file_url(vid_path))
        _add_rate(f_el, fps_val)
        _sub(f_el, "duration", dur_frames)
        _add_timecode(f_el, fps_val)
        f_media = _sub(f_el, "media")
        f_vid = _sub(f_media, "video")
        f_sc = _sub(f_vid, "samplecharacteristics")
        vid_w, vid_h = _video_meta(vid_path, width, height)
        vid_scale_pct = round(100.0 * max(width / vid_w, height / vid_h), 2)
        _add_rate(f_sc, fps_val)
        _sub(f_sc, "width", vid_w)
        _sub(f_sc, "height", vid_h)
        _sub(f_sc, "pixelaspectratio", "square")

        st_el = _sub(ci, "sourcetrack")
        _sub(st_el, "mediatype", "video")
        _sub(st_el, "trackindex", 1)

        flt = _sub(ci, "filter")
        eff = _sub(flt, "effect")
        _sub(eff, "name", "Basic Motion")
        _sub(eff, "effectid", "basic")
        _sub(eff, "effectcategory", "motion")
        _sub(eff, "effecttype", "motion")
        _sub(eff, "mediatype", "video")
        param = _sub(eff, "parameter")
        _sub(param, "parameterid", "scale")
        _sub(param, "name", "Scale")
        _sub(param, "valuemin", 0)
        _sub(param, "valuemax", 10000)
        _sub(param, "value", vid_scale_pct)

    num_tracks = max_variants
    if v_mode == "replace_with_videos":
        num_tracks = max(
            1,
            max(
                ((1 + len(e["images"])) if e["video"] else len(e["images"]))
                for e in timeline_entries
            ),
        )
        for track_idx in range(num_tracks):
            track = _sub(video, "track")
            _sub(track, "enabled", "TRUE" if track_idx == 0 else "FALSE")
            _sub(track, "locked", "FALSE")
            for entry in timeline_entries:
                vid_row = entry["video"]
                imgs = entry["images"]
                if track_idx == 0:
                    if vid_row:
                        _emit_video_clip(track, entry, vid_row)
                    elif imgs:
                        _emit_image_clip(track, entry, imgs[0], 1)
                else:
                    img_idx = (track_idx - 1) if vid_row else track_idx
                    if img_idx < len(imgs):
                        _emit_image_clip(track, entry, imgs[img_idx], img_idx + 1)
    elif v_mode == "video_overlay":
        for track_idx in range(max_variants):
            track = _sub(video, "track")
            _sub(track, "enabled", "TRUE" if track_idx == 0 else "FALSE")
            _sub(track, "locked", "FALSE")
            for entry in timeline_entries:
                imgs = entry["images"]
                if track_idx < len(imgs):
                    _emit_image_clip(track, entry, imgs[track_idx], track_idx + 1)

        overlay_track = _sub(video, "track")
        _sub(overlay_track, "enabled", "TRUE")
        _sub(overlay_track, "locked", "FALSE")
        for entry in timeline_entries:
            if entry["video"]:
                _emit_video_clip(overlay_track, entry, entry["video"])
        num_tracks = max_variants + 1
    else:
        # Build tracks V1 .. V<max_variants> (images_only)
        for track_idx in range(max_variants):
            track = _sub(video, "track")
            _sub(track, "enabled", "TRUE" if track_idx == 0 else "FALSE")
            _sub(track, "locked", "FALSE")

            for entry in timeline_entries:
                imgs = entry["images"]
                if track_idx >= len(imgs):
                    continue
                _emit_image_clip(track, entry, imgs[track_idx], track_idx + 1)

    # Optional Audio Track A1 (narration)
    has_audio = False
    if audio_path:
        ap = Path(audio_path)
        if ap.is_file():
            has_audio = True
            audio = _sub(media, "audio")
            _sub(audio, "numOutputChannels", 2)
            afmt = _sub(audio, "format")
            asc = _sub(afmt, "samplecharacteristics")
            _sub(asc, "depth", 16)
            _sub(asc, "samplerate", 48000)

            atrack = _sub(audio, "track")
            _sub(atrack, "enabled", "TRUE")
            _sub(atrack, "locked", "FALSE")
            aci = ET.SubElement(atrack, "clipitem", id=f"audio_clip_{episode.get('id', 1)}")
            _sub(aci, "name", ap.name)
            _sub(aci, "enabled", "TRUE")
            _sub(aci, "duration", audio_frames)
            _add_rate(aci, fps_val)
            _sub(aci, "start", 0)
            _sub(aci, "end", audio_frames)
            _sub(aci, "in", 0)
            _sub(aci, "out", audio_frames)

            af = ET.SubElement(aci, "file", id=f"file_{file_id_counter}")
            _sub(af, "name", ap.name)
            _sub(af, "pathurl", _file_url(ap))
            _add_rate(af, fps_val)
            _sub(af, "duration", audio_frames)
            _add_timecode(af, fps_val)
            afm = _sub(af, "media")
            afa = _sub(afm, "audio")
            afasc = _sub(afa, "samplecharacteristics")
            _sub(afasc, "depth", 16)
            _sub(afasc, "samplerate", 48000)
            _sub(afa, "channelcount", 2)

    ET.indent(xmeml, space="  ")
    xml_str = '<?xml version="1.0" encoding="UTF-8"?>\n<!DOCTYPE xmeml>\n' + ET.tostring(xmeml, encoding="unicode")

    out = premiere_xml_path(folder, ep_name)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(xml_str, encoding="utf-8")

    summary = {
        "xml_path": str(out),
        "xml_name": out.name,
        "plans_included": len(timeline_entries),
        "images_included": total_images_placed,
        "videos_included": total_videos_placed,
        "tracks": num_tracks,
        "duration_sec": round(seq_total_frames / fps_val, 2),
        "fps": fps_val,
        "has_audio": has_audio,
        "timing_mode": mode,
        "video_mode": v_mode,
    }
    return out, summary


# ---- Adobe CEP Bridge Extension & Pending Queue -----------------------------

def cep_install_dir() -> Path:
    appdata = Path(os.environ.get("APPDATA", str(Path.home() / "AppData" / "Roaming")))
    return appdata / "Adobe" / "CEP" / "extensions" / CEP_EXTENSION_ID


def is_cep_installed(target_dir: Path | None = None) -> bool:
    dst = target_dir or cep_install_dir()
    return (dst / "CSXS" / "manifest.xml").is_file()


def ensure_csxs_debug_mode() -> bool:
    """Ensure PlayerDebugMode=1 exists in HKCU\\Software\\Adobe\\CSXS.* on Windows."""
    if os.name != "nt":
        return False
    try:
        import winreg
    except Exception:
        return False
    any_ok = False
    for ver in range(9, 23):
        key_path = rf"Software\Adobe\CSXS.{ver}"
        try:
            with winreg.CreateKey(winreg.HKEY_CURRENT_USER, key_path) as key:
                winreg.SetValueEx(key, "PlayerDebugMode", 0, winreg.REG_SZ, "1")
                any_ok = True
        except Exception:
            pass
    return any_ok


def install_cep_extension(target_dir: Path | None = None) -> dict:
    """Install the bundled ARA AGENT CEP panel into Adobe CEP extensions directory."""
    if not CEP_SRC_DIR.is_dir():
        raise FileNotFoundError("پوشه منبع پلاگین پریمیر پیدا نشد.")
    dst = target_dir or cep_install_dir()
    dst.parent.mkdir(parents=True, exist_ok=True)
    if dst.exists():
        shutil.rmtree(dst)
    shutil.copytree(CEP_SRC_DIR, dst)
    debug_ok = ensure_csxs_debug_mode()
    return {
        "ok": True,
        "installed": True,
        "path": str(dst),
        "debug_mode": debug_ok,
    }


def ensure_cep_up_to_date(target_dir: Path | None = None) -> bool:
    """Refresh the installed CEP extension automatically when the bundled version differs."""
    if not is_cep_installed(target_dir):
        return False
    dst = target_dir or cep_install_dir()
    checks = (
        ("CSXS/manifest.xml", CEP_SRC_DIR / "CSXS" / "manifest.xml"),
        ("jsx/host.jsx", CEP_SRC_DIR / "jsx" / "host.jsx"),
    )
    outdated = not (dst / "service.html").is_file()
    if not outdated:
        for rel, src in checks:
            dst_file = dst / rel
            try:
                if not dst_file.is_file() or dst_file.read_bytes() != src.read_bytes():
                    outdated = True
                    break
            except OSError:
                outdated = True
                break
    if not outdated:
        return False
    install_cep_extension(target_dir)
    return True


def record_bridge_heartbeat(project_name: str = "") -> None:
    global _LAST_HEARTBEAT, _LAST_PROJECT
    with _BRIDGE_LOCK:
        _LAST_HEARTBEAT = time.time()
        cleaned = (project_name or "").strip()
        if cleaned:
            _LAST_PROJECT = cleaned


def is_bridge_connected() -> bool:
    with _BRIDGE_LOCK:
        return (time.time() - _LAST_HEARTBEAT) <= 8.0


def enqueue_premiere_job(xml_path: Path, episode_name: str = "", project_name: str = "") -> dict:
    global _LAST_JOB
    resolved = Path(xml_path).resolve()
    ep_label = (episode_name or resolved.stem).strip()
    proj_clean = (project_name or "").strip()
    if proj_clean:
        prproj_name = f"{storage.safe_name(proj_clean)}_{storage.safe_name(ep_label)}.prproj"
        prproj_path = resolved.parent / prproj_name
    else:
        prproj_path = resolved.with_suffix(".prproj")
    job = {
        "id": uuid.uuid4().hex[:12],
        "type": "import_xml",
        "xml_path": str(resolved),
        "prproj_path": str(prproj_path),
        "episode_name": ep_label,
        "project_name": proj_clean,
        "created_at": time.time(),
    }
    norm_xml = str(resolved).lower()
    with _BRIDGE_LOCK:
        _PENDING_JOBS[:] = [
            j for j in _PENDING_JOBS
            if not (j.get("type") == "import_xml" and str(j.get("xml_path") or "").lower() == norm_xml)
        ]
        _PENDING_JOBS.append(job)
        _LAST_JOB = dict(job)
    return dict(job)


def enqueue_premiere_clip_job(
    video_path: Path,
    plan_number: int,
    action: str = "replace",
    episode_name: str = "",
    start_sec: float | None = None,
    end_sec: float | None = None,
) -> dict:
    global _LAST_JOB
    resolved = Path(video_path).resolve()
    act = "add" if str(action or "").strip().lower() == "add" else "replace"
    job = {
        "id": uuid.uuid4().hex[:12],
        "type": "clip_action",
        "action": act,
        "video_path": str(resolved),
        "plan_number": int(plan_number),
        "episode_name": (episode_name or "").strip(),
        "start_sec": float(start_sec) if start_sec is not None else None,
        "end_sec": float(end_sec) if end_sec is not None else None,
        "created_at": time.time(),
    }
    with _BRIDGE_LOCK:
        _PENDING_JOBS.append(job)
        _LAST_JOB = dict(job)
    return dict(job)


def pop_pending_job(project_name: str = "") -> dict | None:
    record_bridge_heartbeat(project_name)
    with _BRIDGE_LOCK:
        if not _PENDING_JOBS:
            return None
        return dict(_PENDING_JOBS.pop(0))


def get_latest_job(project_name: str = "") -> dict | None:
    record_bridge_heartbeat(project_name)
    with _BRIDGE_LOCK:
        return dict(_LAST_JOB) if _LAST_JOB else None


def ack_job(job_id: str, ok: bool, message: str = "") -> dict:
    global _LAST_RESULT
    res = {
        "id": job_id,
        "ok": bool(ok),
        "message": (message or "").strip(),
        "ack_at": time.time(),
    }
    with _BRIDGE_LOCK:
        _LAST_RESULT = res
    return dict(res)


def bridge_status() -> dict:
    with _BRIDGE_LOCK:
        connected = (time.time() - _LAST_HEARTBEAT) <= 8.0
        return {
            "installed": is_cep_installed(),
            "connected": connected,
            "project_name": _LAST_PROJECT if connected else "",
            "pending_count": len(_PENDING_JOBS),
            "last_result": dict(_LAST_RESULT) if _LAST_RESULT else None,
            "extension_path": str(cep_install_dir()),
        }


def is_premiere_running() -> bool:
    if os.name != "nt":
        return False
    try:
        out = subprocess.check_output(
            ["tasklist", "/FO", "CSV", "/NH"],
            text=True,
            errors="ignore",
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        for row in csv.reader(out.splitlines()):
            if row and "adobe premiere pro" in row[0].lower():
                return True
        return False
    except Exception:
        return False


def _premiere_pids() -> set[int]:
    if os.name != "nt":
        return set()
    try:
        out = subprocess.check_output(
            ["tasklist", "/FO", "CSV", "/NH"],
            text=True,
            errors="ignore",
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        pids: set[int] = set()
        for row in csv.reader(out.splitlines()):
            if len(row) >= 2 and "adobe premiere pro" in row[0].lower():
                try:
                    pids.add(int(row[1].strip()))
                except ValueError:
                    pass
        return pids
    except Exception:
        return set()


def focus_premiere_window() -> bool:
    """Bring the visible Adobe Premiere Pro main window to the foreground on Windows."""
    if os.name != "nt":
        return False
    pids = _premiere_pids()
    if not pids:
        return False
    try:
        user32 = ctypes.windll.user32
        focused = False

        EnumWindowsProc = ctypes.WINFUNCTYPE(ctypes.c_bool, ctypes.c_void_p, ctypes.c_void_p)

        def _cb(hwnd, _lparam):
            nonlocal focused
            if not user32.IsWindowVisible(hwnd):
                return True
            pid_val = ctypes.c_ulong(0)
            user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid_val))
            if pid_val.value in pids:
                user32.ShowWindow(hwnd, 9)  # SW_RESTORE
                user32.SetForegroundWindow(hwnd)
                focused = True
                return False
            return True

        user32.EnumWindows(EnumWindowsProc(_cb), 0)
        return focused
    except Exception:
        return False


def reveal_xml_in_explorer(xml_path: Path) -> dict:
    resolved = Path(xml_path).resolve()
    if os.name == "nt":
        subprocess.Popen(["explorer", f"/select,{resolved}"])
    return {"ok": True, "xml_path": str(resolved), "folder": str(resolved.parent)}


def launch_premiere(
    xml_path: Path,
    preferred_version: str = "auto",
    episode_name: str = "",
    reveal_fallback: bool = True,
    project_name: str = "",
) -> dict:
    """Queue the timeline for the CEP panel/service and open/focus Premiere Pro (or Explorer fallback if CEP is missing)."""
    try:
        ensure_cep_up_to_date()
    except Exception:
        pass
    job = enqueue_premiere_job(xml_path, episode_name=episode_name, project_name=project_name)
    info = resolve_premiere_exe(preferred_version)
    connected = is_bridge_connected()
    cep_ready = is_cep_installed()

    if not info and not connected:
        raise FileNotFoundError(
            "نرم‌افزار Adobe Premiere Pro روی سیستم پیدا نشد. می‌توانید فایل XML را دانلود و دستی وارد پریمیر کنید."
        )

    if connected:
        try:
            focus_premiere_window()
        except Exception:
            pass
        return {
            "ok": True,
            "launched": False,
            "mode": "cep_auto",
            "job_id": job["id"],
            "version": info["version"] if info else "",
            "name": info["name"] if info else "Adobe Premiere Pro",
            "exe": info["exe"] if info else "",
            "xml_path": str(xml_path),
            "message": "تایم‌لاین به‌صورت خودکار به پنل ARA AGENT در پریمیر ارسال شد و روی ریل چیده می‌شود.",
        }

    started_exe = False
    running = is_premiere_running()
    if info and not running:
        popen_kwargs: dict = {
            "cwd": str(Path(info["exe"]).parent),
            "close_fds": True,
        }
        if os.name == "nt":
            popen_kwargs["creationflags"] = (
                getattr(subprocess, "DETACHED_PROCESS", 0)
                | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
            )
        subprocess.Popen([info["exe"]], **popen_kwargs)
        started_exe = True
    elif running:
        try:
            focus_premiere_window()
        except Exception:
            pass

    if reveal_fallback and not cep_ready:
        try:
            reveal_xml_in_explorer(xml_path)
        except Exception:
            pass

    msg = (
        "تایم‌لاین در صف ارسال به پریمیر قرار گرفت؛ پریمیر باز/فعال شد و به‌محض اتصال سرویس ARA AGENT پروژه ساخته و چیدمان انجام می‌شود."
        if cep_ready
        else "فایل XML در پوشه بازشده انتخاب شد؛ آن را داخل پنل Project پریمیر بکشید یا پلاگین ۱-کلیکی ARA AGENT را نصب کنید."
    )
    return {
        "ok": True,
        "launched": started_exe,
        "mode": "cep_queued" if cep_ready else "explorer_fallback",
        "job_id": job["id"],
        "version": info["version"] if info else "",
        "name": info["name"] if info else "Adobe Premiere Pro",
        "exe": info["exe"] if info else "",
        "xml_path": str(xml_path),
        "message": msg,
    }
