"""Google Gemini API provider (Gemini 4 text/multimodal + Nano Banana image generation)."""
from __future__ import annotations

import asyncio
import base64
import mimetypes
from pathlib import Path

from .base import AuthError, ChatGPTProvider, ProviderError, RateLimitError
from ..imaging import finalize_image, gemini_aspect_ratio_for

_DEPRECATED_TEXT_MODELS = {
    "gemini-2.5-pro",
    "gemini-2.5-flash",
    "gemini-2.5-flash-lite",
    "gemini-2.0-flash",
    "gemini-2.0-flash-lite",
    "gemini-1.5-pro",
    "gemini-1.5-flash",
    "gemini-4-argon",
}
_DEPRECATED_IMAGE_MODELS = {
    "gemini-3.1-flash-image-preview",
    "gemini-2.5-flash-image-preview",
    "gemini-2.5-flash-image",
}


class GeminiAPIProvider(ChatGPTProvider):
    name = "gemini"

    def __init__(self, account, settings):
        super().__init__(account, settings)
        key = ((account or {}).get("api_key") or "").strip()
        if not key:
            raise AuthError("کلید Gemini API برای این اکانت تعریف نشده است")
        from google import genai

        self.client = genai.Client(api_key=key, http_options={"timeout": 300_000})

    def _map(self, e: Exception) -> Exception:
        status_code = getattr(e, "status_code", None) or getattr(e, "code", None)
        msg = str(e) or e.__class__.__name__
        low = msg.lower()
        if status_code in (401, 403) or any(
            m in low for m in ("api_key_invalid", "api key not valid", "permission_denied", "unauthenticated", "invalid api key", "unauthorized")
        ):
            return AuthError(f"خطای کلید Gemini API: {msg[:300]}")
        if status_code == 429 or any(
            m in low for m in ("resource_exhausted", "quota", "rate limit", "too many requests")
        ):
            return RateLimitError(f"محدودیت Gemini API: {msg[:300]}")
        return ProviderError(f"خطای Gemini API: {msg[:360]}")

    def _encode_image_part(self, path: Path) -> dict:
        mime, _ = mimetypes.guess_type(str(path))
        if not mime or not mime.startswith("image/"):
            mime = "image/png"
        b64 = base64.b64encode(path.read_bytes()).decode("ascii")
        return {"type": "image", "mime_type": mime, "data": b64}

    @staticmethod
    def _extract_text(resp) -> str:
        txt = getattr(resp, "output_text", None)
        if isinstance(txt, str) and txt.strip():
            return txt
        chunks: list[str] = []
        for step in getattr(resp, "steps", None) or []:
            if getattr(step, "type", None) != "model_output":
                continue
            for item in getattr(step, "content", None) or []:
                if getattr(item, "type", None) == "text" and getattr(item, "text", None):
                    chunks.append(item.text)
        return "\n".join(chunks)

    @staticmethod
    def _extract_image_bytes(resp) -> bytes:
        out_img = getattr(resp, "output_image", None)
        data = getattr(out_img, "data", None) if out_img is not None else None
        if not data:
            for step in reversed(getattr(resp, "steps", None) or []):
                if getattr(step, "type", None) != "model_output":
                    continue
                for item in reversed(getattr(step, "content", None) or []):
                    if getattr(item, "type", None) == "image" and getattr(item, "data", None):
                        data = item.data
                        break
                if data:
                    break
        if not data:
            txt = GeminiAPIProvider._extract_text(resp)
            hint = f": {txt[:200]}" if txt.strip() else ""
            raise ProviderError(f"پاسخ Gemini API تصویری نداشت{hint}")
        if isinstance(data, (bytes, bytearray)):
            return bytes(data)
        return base64.b64decode(data)

    async def verify_key(self) -> None:
        try:
            await asyncio.to_thread(lambda: next(iter(self.client.models.list()), None))
        except Exception as e:
            raise self._map(e) from e

    async def generate_text(self, system: str, user: str, image_paths: list[str] | None = None) -> str:
        model = str(self.settings.get("gemini_text_model") or "gemini-4-hydrogen").strip()
        if model in _DEPRECATED_TEXT_MODELS or model.startswith(("gemini-1.5-", "gemini-2.0-")):
            model = "gemini-4-hydrogen"

        valid_imgs = [Path(p) for p in (image_paths or []) if p and Path(p).is_file()]
        if valid_imgs:
            inp: str | list[dict] = [self._encode_image_part(p) for p in valid_imgs]
            inp.append({"type": "text", "text": user})
        else:
            inp = user

        try:
            resp = await asyncio.to_thread(
                lambda: self.client.interactions.create(
                    model=model,
                    system_instruction=system,
                    input=inp,
                    store=False,
                )
            )
            return self._extract_text(resp)
        except (AuthError, RateLimitError, ProviderError):
            raise
        except Exception as e:
            raise self._map(e) from e

    async def generate_image(self, prompt: str, ref_paths: list[str], out_path: Path) -> Path:
        model = str(self.settings.get("gemini_image_model") or "gemini-nano-banana-2.1").strip()
        if model in _DEPRECATED_IMAGE_MODELS or model.startswith(("imagen-",)):
            model = "gemini-nano-banana-2.1"

        image_size = str(self.settings.get("gemini_image_size") or "1K").strip().upper()
        if image_size not in ("1K", "2K", "4K", "8K"):
            image_size = "1K"

        valid_refs = [Path(p) for p in (ref_paths or []) if p and Path(p).is_file()]
        edit_src_raw = str(self.settings.get("edit_source_path") or "").strip()
        cont_ref_raw = str(self.settings.get("continuity_ref_path") or "").strip()
        ex_ref_raw = str(self.settings.get("exemplar_ref_path") or "").strip()
        edit_src_path = Path(edit_src_raw) if (edit_src_raw and Path(edit_src_raw).is_file()) else None
        cont_ref_path = (
            Path(cont_ref_raw)
            if (cont_ref_raw and Path(cont_ref_raw).is_file() and cont_ref_raw != edit_src_raw)
            else None
        )
        ex_ref_path = (
            Path(ex_ref_raw)
            if (ex_ref_raw and not edit_src_path and not cont_ref_path and Path(ex_ref_raw).is_file())
            else None
        )
        eff_prompt = prompt
        lead_paths = [p for p in (edit_src_path, cont_ref_path) if p is not None]
        lead_strs = {str(p) for p in lead_paths}
        ordered_refs = lead_paths + [p for p in valid_refs if str(p) not in lead_strs]
        if ex_ref_path is not None and str(ex_ref_path) not in {str(p) for p in ordered_refs}:
            ordered_refs.append(ex_ref_path)
        if edit_src_path and cont_ref_path:
            eff_prompt = (
                "[EDIT TARGET: Image 1 is the current draft to modify — keep its layout and apply ONLY the requested corrections. "
                "CONTINUITY REF: Image 2 is the reference shot to match for continuity (raccord: character look, outfits, props, lighting, palette).]\n"
                + prompt
            )
        elif edit_src_path:
            eff_prompt = (
                "[EDIT TARGET: Image 1 is the current draft to modify — keep its layout, characters, "
                "visual continuity (raccord), and art style and apply ONLY the requested corrections]\n"
                + prompt
            )
        elif cont_ref_path:
            eff_prompt = (
                "[CONTINUITY REF: Image 1 is the reference shot to match for continuity (raccord: character look, outfits, props, lighting, palette) "
                "while applying the scene and requested corrections.]\n"
                + prompt
            )
        elif ex_ref_path:
            eff_prompt = (
                f"[STYLE EXEMPLAR: Image {len(ordered_refs)} is ONLY a secondary style exemplar for ink line weight, "
                "sparse irregular hatching, and framing energy — NEVER copy its characters, poses, props, or layout. "
                "Keep earlier base style refs and character refs as primary.]\n"
                + prompt
            )
        parts: list[dict] = [self._encode_image_part(p) for p in ordered_refs]
        parts.append({"type": "text", "text": eff_prompt})
        inp: str | list[dict] = parts if ordered_refs else eff_prompt

        tw = int(self.settings.get("target_width") or 1920)
        th = int(self.settings.get("target_height") or 1080)
        ar = gemini_aspect_ratio_for(self.settings.get("aspect_ratio"), tw, th)

        kwargs: dict = {
            "model": model,
            "input": inp,
            "response_modalities": ["image"],
            "response_format": {
                "type": "image",
                "aspect_ratio": ar,
                "image_size": image_size,
            },
            "store": False,
        }
        if image_size == "8K":
            kwargs["api_version"] = "v1beta"

        try:
            resp = await asyncio.to_thread(lambda: self.client.interactions.create(**kwargs))
            raw = self._extract_image_bytes(resp)
        except (AuthError, RateLimitError, ProviderError):
            raise
        except Exception as e:
            raise self._map(e) from e

        return finalize_image(
            raw,
            out_path,
            crop_16_9=bool(self.settings.get("crop_16_9", True)),
            target_width=tw if self.settings.get("target_width") else None,
            target_height=th if self.settings.get("target_height") else None,
        )
