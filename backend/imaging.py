"""Image post-processing and dimension helpers."""
from __future__ import annotations

import io
from pathlib import Path

from PIL import Image

ASPECT_PRESETS: dict[str, tuple[int, int]] = {
    "16:9": (1920, 1080),
    "9:16": (1080, 1920),
    "1:1": (1080, 1080),
    "4:3": (1440, 1080),
    "3:4": (1080, 1440),
    "21:9": (2560, 1080),
}

GEMINI_SUPPORTED_RATIOS: dict[str, float] = {
    "16:9": 16 / 9,
    "9:16": 9 / 16,
    "1:1": 1.0,
    "4:3": 4 / 3,
    "3:4": 3 / 4,
    "21:9": 21 / 9,
}


def resolve_dimensions(
    aspect_ratio: str | None = None,
    width: int | None = None,
    height: int | None = None,
) -> tuple[str, int, int]:
    """Normalize project aspect ratio & pixel dimensions (presets or custom)."""
    ar = (aspect_ratio or "").strip()
    if ar in ASPECT_PRESETS:
        pw, ph = ASPECT_PRESETS[ar]
        if width and height and int(width) > 0 and int(height) > 0:
            w = max(256, min(4096, int(width)))
            h = max(256, min(4096, int(height)))
            preset_ratio = pw / ph
            actual_ratio = w / h
            # Only keep explicit width/height for a preset if they match that preset's aspect ratio.
            if abs(actual_ratio - preset_ratio) / preset_ratio <= 0.02:
                return ar, w, h
        return ar, pw, ph
    if ar == "custom" or (width and height):
        w = max(256, min(4096, int(width or 1920)))
        h = max(256, min(4096, int(height or 1080)))
        for preset_key, (pw, ph) in ASPECT_PRESETS.items():
            if w == pw and h == ph and ar != "custom":
                return preset_key, w, h
        return "custom", w, h
    return "16:9", 1920, 1080


def openai_image_size_for(width: int, height: int, fallback: str = "1536x1024") -> str:
    """Pick closest OpenAI gpt-image-1 size for target project dimensions."""
    if not width or not height:
        return fallback
    ratio = width / height
    if ratio > 1.15:
        return "1536x1024"
    if ratio < 0.87:
        return "1024x1536"
    return "1024x1024"


def gemini_aspect_ratio_for(aspect_ratio: str | None, width: int, height: int) -> str:
    """Pick closest Gemini Nano Banana supported aspect_ratio."""
    ar = (aspect_ratio or "").strip()
    if ar in GEMINI_SUPPORTED_RATIOS:
        return ar
    if width > 0 and height > 0:
        ratio = width / height
        return min(GEMINI_SUPPORTED_RATIOS.items(), key=lambda kv: abs(kv[1] - ratio))[0]
    return "16:9"


def finalize_image(
    raw: bytes,
    out_path: Path,
    crop_16_9: bool = True,
    target_width: int | None = None,
    target_height: int | None = None,
) -> Path:
    """Save bytes as PNG; optionally center-crop to target aspect ratio (defaults to 16:9)."""
    out_path.parent.mkdir(parents=True, exist_ok=True)
    img = Image.open(io.BytesIO(raw))
    img.load()
    if img.mode not in ("RGB", "RGBA"):
        img = img.convert("RGB")
    if crop_16_9:
        w, h = img.size
        if target_width and target_height and target_width > 0 and target_height > 0:
            target = float(target_width) / float(target_height)
        else:
            target = 16 / 9
        if h > 0 and abs(w / h - target) > 0.01:
            if w / h > target:  # too wide
                nw = max(1, int(round(h * target)))
                x = (w - nw) // 2
                img = img.crop((x, 0, x + nw, h))
            else:  # too tall
                nh = max(1, int(round(w / target)))
                y = (h - nh) // 2
                img = img.crop((0, y, w, y + nh))
    img.save(out_path, "PNG")
    return out_path


def prepare_analysis_image(src: Path, dst: Path, max_side: int = 1024) -> Path:
    """Compress/resize an image for lightweight multimodal style analysis."""
    dst.parent.mkdir(parents=True, exist_ok=True)
    img = Image.open(src)
    img.load()
    if img.mode not in ("RGB", "L"):
        if img.mode in ("RGBA", "LA", "P"):
            bg = Image.new("RGB", img.size, (255, 255, 255))
            rgba = img.convert("RGBA")
            bg.paste(rgba, mask=rgba.split()[-1])
            img = bg
        else:
            img = img.convert("RGB")
    elif img.mode == "L":
        img = img.convert("RGB")
    img.thumbnail((max_side, max_side), Image.Resampling.LANCZOS)
    img.save(dst, "JPEG", quality=85, optimize=True)
    return dst
