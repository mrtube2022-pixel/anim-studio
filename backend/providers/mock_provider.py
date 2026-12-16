"""Offline mock provider for testing the whole pipeline without ChatGPT."""
from __future__ import annotations

import asyncio
import io
import json
import random
import re
from pathlib import Path

from PIL import Image, ImageDraw

from .base import ChatGPTProvider, RateLimitError
from ..imaging import finalize_image


class MockProvider(ChatGPTProvider):
    name = "mock"
    # Test hook: account names containing "limit" raise RateLimitError once per call.

    async def generate_text(self, system: str, user: str, image_paths: list[str] | None = None) -> str:
        await asyncio.sleep(0.2)
        if self.account and "limit" in (self.account.get("name") or ""):
            raise RateLimitError("mock limit")
        if "کتابچه سبک" in system or "style_playbook" in system or "تکامل کتابچه" in system:
            img_n = len([p for p in (image_paths or []) if Path(p).is_file()])
            return (
                "۱. ریتم و تقطیع پلان‌ها: برش‌های کوتاه ۲ تا ۵ ثانیه‌ای در نقاط تغییر احساس یا ضرباهنگ جمله.\n"
                "۲. منطق طنز و تضاد بصری: هرجا نریشن ادعای آرامش یا جدیت دارد، در تصویر تضاد اغراق‌آمیز نشان داده شود.\n"
                "۳. کادربندی و زاویه دید: ترکیب لانگ‌شات برای لوکیشن و مدیوم‌شات نزدیک برای واکنش چهره.\n"
                f"۴. زبان بصری و کاراکتر: خطوط دستی کاریکاتوری و حالت چهره گویا (بررسی‌شده روی {img_n} تصویر نمونه).\n"
                "۵. خط قرمزها: هرگز صحنه یا لوکیشن تکراری از قسمت‌های قبلی کپی نشود."
            )
        is_smart = '"author_goal"' in system or "هدف نویسنده" in system
        if "prompt_en" in system and "دکوپاژ پلان" in user:
            out = []
            for m in re.finditer(r"^دکوپاژ پلان\s+(\d+)\s*:\s*(.+)$", user, re.M):
                n = int(m.group(1))
                dec = m.group(2).strip()
                out.append({
                    "shot": n,
                    "mood": "پویا",
                    "contrast": False,
                    "director_note": "طراحی هوشمند برای بیشترین انتقال احساس به مخاطب" if is_smart else "",
                    "prompt_fa": f"صحنه مصور پلان {n}: {dec}",
                    "prompt_en": f"Animated cartoon scene for shot {n} depicting: {dec}",
                })
            if is_smart:
                payload = {
                    "analysis": {
                        "author_goal": "انتقال پیام اصلی روایت با ریتم تصویری پویا و درگیرکننده",
                        "audience_impact": "ایجاد کنجکاوی در پلان اول و اوج‌گیری حس همذات‌پنداری تا پایان",
                        "visual_strategy": "ترکیب کلوزآپ واکنش چهره و تصاویر استعاری متناسب با لحن متن",
                        "learned_from_history": "بهره‌گیری از ریتم و بازخوردهای قسمت‌های قبلی پروژه بدون تکرار صحنه‌ها",
                    },
                    "plans": out,
                }
                return "```json\n" + json.dumps(payload, ensure_ascii=False, indent=1) + "\n```"
            return "```json\n" + json.dumps(out, ensure_ascii=False, indent=1) + "\n```"
        sentences = [s.strip() for s in re.split(r"[.!؟?\n]+", user.split("نریشن:")[-1]) if s.strip()]
        out, t = [], 0
        for i, s in enumerate(sentences[:12], 1):
            d = max(2, min(8, len(s.split()) // 2 + 2))
            out.append({"shot": i, "start_sec": t, "end_sec": t + d, "narration_segment": s,
                        "mood": "آرام", "frame_1": f"صحنه: {s}",
                        "director_note": "انتخاب هوشمند برای تقویت پیام نویسنده" if is_smart else "",
                        "prompt_en": f"Animated scene illustrating: {s}"})
            t += d
        if is_smart:
            payload = {
                "analysis": {
                    "author_goal": "انتقال دقیق هدف نویسنده و جلب همراهی احساسی مخاطب",
                    "audience_impact": "شروع قلاب‌دار و ضرباهنگ بصری متناسب با اوج و فرود نریشن",
                    "visual_strategy": "استفاده ترکیبی از تصویرسازی مستقیم، استعاره بصری و تضاد طنزآمیز در نقاط کلیدی",
                    "learned_from_history": "الهام از تجربه دکوپاژهای قبلی و قوانین ثبت‌شده پروژه",
                },
                "plans": out,
            }
            return "```json\n" + json.dumps(payload, ensure_ascii=False, indent=1) + "\n```"
        return "```json\n" + json.dumps(out, ensure_ascii=False, indent=1) + "\n```"

    async def generate_image(self, prompt: str, ref_paths: list[str], out_path: Path) -> Path:
        await asyncio.sleep(0.3)
        if self.account and "limit" in (self.account.get("name") or ""):
            raise RateLimitError("mock limit")
        tw = int(self.settings.get("target_width") or 1536)
        th = int(self.settings.get("target_height") or 1024)
        # Keep mock canvas lightweight (max 1536px side)
        scale = min(1.0, 1536 / max(tw, th, 1))
        cw, ch = max(64, int(round(tw * scale))), max(64, int(round(th * scale)))
        img = Image.new("RGB", (cw, ch), "white")
        d = ImageDraw.Draw(img)
        rnd = random.Random(hash(prompt) ^ hash(str(out_path)))
        for _ in range(40):
            x, y = rnd.randint(0, cw), rnd.randint(0, ch)
            d.line((x, y, x + rnd.randint(-200, 200), y + rnd.randint(-200, 200)),
                   fill="black", width=rnd.randint(1, 3))
        d.text((20, 20), f"MOCK {tw}x{th} refs={len(ref_paths)} acct={(self.account or {}).get('name')}", fill="black")
        buf = io.BytesIO()
        img.save(buf, "PNG")
        return finalize_image(
            buf.getvalue(),
            out_path,
            crop_16_9=bool(self.settings.get("crop_16_9", True)),
            target_width=int(self.settings["target_width"]) if self.settings.get("target_width") else None,
            target_height=int(self.settings["target_height"]) if self.settings.get("target_height") else None,
        )
