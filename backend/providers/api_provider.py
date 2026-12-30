"""OpenAI API provider: text via Chat Completions, images via images.edit with refs."""
from __future__ import annotations

import base64
import mimetypes
from contextlib import ExitStack
from pathlib import Path

import httpx
import openai

from .base import AuthError, ChatGPTProvider, ProviderError, RateLimitError
from ..imaging import finalize_image, openai_image_size_for


class OpenAIAPIProvider(ChatGPTProvider):
    name = "api"

    def __init__(self, account, settings):
        super().__init__(account, settings)
        key = (account or {}).get("api_key")
        if not key:
            raise AuthError("کلید API برای این اکانت تعریف نشده است")
        self.client = openai.AsyncOpenAI(api_key=key, timeout=600, max_retries=0)

    def _map(self, e: Exception) -> Exception:
        if isinstance(e, openai.RateLimitError):
            msg = str(e)
            retry_sec = None
            resp = getattr(e, "response", None)
            if resp is not None:
                ra = resp.headers.get("retry-after") or resp.headers.get("retry-after-ms")
                if ra:
                    try:
                        val = float(ra)
                        retry_sec = max(1, int(val / 1000 if resp.headers.get("retry-after-ms") and not resp.headers.get("retry-after") else val))
                    except ValueError:
                        pass
            return RateLimitError(msg, retry_after_sec=retry_sec)
        if isinstance(e, (openai.AuthenticationError, openai.PermissionDeniedError)):
            return AuthError(str(e))
        return ProviderError(str(e))

    async def generate_text(self, system: str, user: str, image_paths: list[str] | None = None) -> str:
        try:
            valid_imgs = [Path(p) for p in (image_paths or []) if p and Path(p).is_file()]
            if valid_imgs:
                content: list[dict] = [{"type": "text", "text": user}]
                for p in valid_imgs:
                    mime, _ = mimetypes.guess_type(str(p))
                    mime = mime or "image/jpeg"
                    b64 = base64.b64encode(p.read_bytes()).decode("ascii")
                    content.append({"type": "image_url", "image_url": {"url": f"data:{mime};base64,{b64}"}})
                user_msg: str | list[dict] = content
            else:
                user_msg = user
            r = await self.client.chat.completions.create(
                model=self.settings.get("api_text_model", "gpt-4.1"),
                messages=[{"role": "system", "content": system}, {"role": "user", "content": user_msg}],
            )
            return r.choices[0].message.content or ""
        except openai.OpenAIError as e:
            raise self._map(e) from e

    async def generate_image(self, prompt: str, ref_paths: list[str], out_path: Path) -> Path:
        tw = self.settings.get("target_width")
        th = self.settings.get("target_height")
        default_size = self.settings.get("api_image_size", "1536x1024")
        size = openai_image_size_for(int(tw), int(th), fallback=default_size) if (tw and th) else default_size
        valid_refs = [str(p) for p in (ref_paths or []) if p and Path(p).is_file()]
        edit_src = str(self.settings.get("edit_source_path") or "").strip()
        cont_ref = str(self.settings.get("continuity_ref_path") or "").strip()
        ex_ref = str(self.settings.get("exemplar_ref_path") or "").strip()
        edit_file = edit_src if (edit_src and Path(edit_src).is_file()) else ""
        cont_file = cont_ref if (cont_ref and Path(cont_ref).is_file() and cont_ref != edit_file) else ""
        ex_file = ex_ref if (ex_ref and not edit_file and not cont_file and Path(ex_ref).is_file()) else ""
        eff_prompt = prompt
        lead_refs = [p for p in (edit_file, cont_file) if p]
        ordered_refs = lead_refs + [p for p in valid_refs if p not in lead_refs]
        if ex_file and ex_file not in ordered_refs:
            ordered_refs.append(ex_file)
        if edit_file and cont_file:
            eff_prompt = (
                "[EDIT TARGET: Image 1 is the current draft to modify — keep its layout and apply ONLY the requested corrections. "
                "CONTINUITY REF: Image 2 is the reference shot to match for continuity (raccord: character look, outfits, props, lighting, palette).]\n"
                + prompt
            )
        elif edit_file:
            eff_prompt = (
                "[EDIT TARGET: Image 1 is the current draft to modify — keep its layout, characters, "
                "visual continuity (raccord), and art style and apply ONLY the requested corrections]\n"
                + prompt
            )
        elif cont_file:
            eff_prompt = (
                "[CONTINUITY REF: Image 1 is the reference shot to match for continuity (raccord: character look, outfits, props, lighting, palette) "
                "while applying the scene and requested corrections.]\n"
                + prompt
            )
        elif ex_file:
            eff_prompt = (
                f"[STYLE EXEMPLAR: Image {len(ordered_refs)} is ONLY a secondary style exemplar for ink line weight, "
                "sparse irregular hatching, and framing energy — NEVER copy its characters, poses, props, or layout. "
                "Keep earlier base style refs and character refs as primary.]\n"
                + prompt
            )
        model = self.settings.get("api_image_model", "gpt-image-1")
        quality = self.settings.get("api_image_quality", "medium")
        try:
            if ordered_refs:
                with ExitStack() as st:
                    files = [st.enter_context(open(p, "rb")) for p in ordered_refs]
                    r = await self.client.images.edit(
                        model=model,
                        image=files,
                        prompt=eff_prompt,
                        size=size,
                        quality=quality,
                        n=1,
                    )
            else:
                r = await self.client.images.generate(
                    model=model,
                    prompt=eff_prompt,
                    size=size,
                    quality=quality,
                    n=1,
                )
            item = r.data[0]
            if getattr(item, "b64_json", None):
                raw = base64.b64decode(item.b64_json)
            elif getattr(item, "url", None):
                async with httpx.AsyncClient(timeout=120) as h:
                    raw = (await h.get(item.url)).content
            else:
                raise ProviderError("پاسخ API تصویری نداشت")
        except openai.OpenAIError as e:
            raise self._map(e) from e
        return finalize_image(
            raw,
            out_path,
            crop_16_9=bool(self.settings.get("crop_16_9", True)),
            target_width=int(tw) if tw else None,
            target_height=int(th) if th else None,
        )
