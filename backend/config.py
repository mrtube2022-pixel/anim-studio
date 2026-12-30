"""Paths and default settings."""
from __future__ import annotations

import os
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
ASSETS = ROOT / "assets"
REFS_DIR = ASSETS / "refs"
COVERS_DIR = ASSETS / "covers"
FONTS_DIR = ASSETS / "fonts"
SAMPLES_DIR = ASSETS / "samples"
SAMPLE_IMAGES_DIR = SAMPLES_DIR / "images"
DATA_DIR = ROOT / "data"
WHISPER_MODELS_DIR = DATA_DIR / "whisper_models"
PROFILES_DIR = ROOT / "profiles"
DB_PATH = DATA_DIR / "app.db"
FRONTEND_DIST = ROOT / "frontend" / "dist"
PROMPT_FILE = ASSETS / "prompt.txt"
PLACEHOLDER = "(موضوع)"

# Where the original Antigravity skill may live (source of truth on first run).
SKILL_CANDIDATES = [
    Path(os.environ["DECOUPAGE_SKILL_DIR"]) if os.environ.get("DECOUPAGE_SKILL_DIR") else None,
    ROOT / ".agents" / "skills" / "decoupage",
    ROOT.parent / ".agents" / "skills" / "decoupage",
    Path.home() / ".agents" / "skills" / "decoupage",
]

DEFAULT_SETTINGS: dict[str, object] = {
    "provider": "web",            # web | api | mock
    "images_per_plan": 2,         # 1..4
    "output_dir": str(ROOT / "output"),
    "date_calendar": "jalali",    # jalali | gregorian
    "retry_count": 2,
    "cooldown_minutes": 30,       # fallback cooldown if provider doesn't give exact reset time
    "auto_switch_account": True,
    "auto_resume_after_limit": True,
    "episode_single_account_lock": False,  # when True, pins each episode to one account (disables multi-account parallelism within one episode)
    "api_text_model": "gpt-4.1",
    "api_image_model": "gpt-image-1",
    "api_image_quality": "medium",
    "api_image_size": "1536x1024",
    "crop_16_9": True,
    "active_account_api": None,
    "active_account_web": None,
    "active_account_gemini": None,
    "gemini_text_model": "gemini-4-hydrogen",
    "gemini_image_model": "gemini-nano-banana-2.1",
    "gemini_image_size": "1K",
    "web_browser_channel": "chrome",  # installed Chrome; falls back to bundled Chromium
    "web_temporary_chat": False,      # fresh regular new chats keep image generation enabled
    "web_headless": False,
    "web_background_window": True,    # keep generation browser minimized in background (no popup tabs)
    "web_image_timeout_sec": 300,
    "max_rules_injected": 15,
    "words_per_sec": 2.5,         # narration reading speed for timing estimates
    "parallel_workers": 0,        # 0 = auto (unlimited, one per enabled active account)
    "web_use_chatgpt_projects": False, # deprecated: replaced by Persistent Anchor Chat (web_reuse_refs_in_chat)
    "web_reuse_refs_in_chat": True,   # upload refs once in a persistent Anchor Chat per (account, project) & reuse with zero re-uploads
    "free_stage_testing": False,  # OFF by default: silent prerequisite-free stage testing mode
    "qa_enabled": True,           # Non-blocking hybrid Visual QA after image generation
    "qa_auto_regen": False,       # OFF by default to preserve quota; max 1 retry per image when enabled
    "qa_min_score": 6.0,          # Minimum QA score (0..10) before flagging / auto-regen
    "director_critic_pass": False, # Opt-in second-pass Director Critic (keeps ChatGPT first pass fast & pure by default)
    "visual_exemplar_enabled": True, # Budget-safe retrieval of at most 1 high-similarity visual exemplar frame (never modifies ref_1..3)
    "font": "Yekan Bakh",         # Yekan Bakh | Vazirmatn
    "premiere_version": "auto",   # auto | 2026 | 2025 | custom path
    "premiere_fps": 25,           # 24 | 25 | 29.97 | 30
    "premiere_default_sec": 4.0,  # fallback duration per plan when timing is missing
    "premiere_timing_mode": "fixed",  # fixed | decoupage
    "premiere_auto_open": False,  # auto-launch Premiere when episode finishes generating
    "audio_align_model": "medium",    # offline faster-whisper Persian model size (one-time download)
    "audio_align_auto": True,         # automatically align plan timestamps when narration audio is uploaded
    # Stage 5: Optional AI Video Generation & Guided Manual Web Workflow
    "video_api_provider": "gemini",            # gemini | custom_http | mock
    "video_api_key": "",                     # optional dedicated key; falls back to active gemini account if empty
    "video_api_model": "gemini-omni-1.2-flash",
    "video_api_base_url": "",                # used when video_api_provider == "custom_http"
    "video_duration_sec": 5,                 # 3..15
    "video_resolution": "720p",              # 360p | 720p | 1080p
    "video_aspect_ratio": "16:9",            # 16:9 | 9:16
    "video_web_sites": [
        {"id": "flow", "name": "Google Flow", "url": "https://labs.google/fx/tools/flow", "builtin": True},
        {"id": "seedance", "name": "Seedance (Dreamina)", "url": "https://dreamina.capcut.com/", "builtin": True},
        {"id": "grok", "name": "Grok Imagine", "url": "https://grok.com/imagine", "builtin": True},
    ],
    "video_active_site_id": "flow",
    "video_web_account_id": None,            # legacy fallback
    "video_active_account_id": None,         # None = dedicated persistent video Chrome profile (profiles/video_web)
    # Main-page optional controls (toggle in Settings)
    "ui_show_account_switcher": False,
    "ui_show_decoupage_editor": True,
    "ui_show_images_per_plan": False,
    "ui_show_output_path": False,
    "ui_show_history": True,
    "ui_show_image_source": False,
}

for d in (ASSETS, REFS_DIR, COVERS_DIR, FONTS_DIR, SAMPLES_DIR, SAMPLE_IMAGES_DIR, DATA_DIR, WHISPER_MODELS_DIR, PROFILES_DIR):
    d.mkdir(parents=True, exist_ok=True)
