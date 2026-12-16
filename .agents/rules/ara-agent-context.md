---
trigger: always_on
---

# ARA AGENT (Anim Studio) — Project Context & User Preferences

## 1. Communication & Language
- Always respond to the user in natural, concise **Persian (فارسی)**.
- Include clickable `file://` links (with forward slashes on Windows) for referenced files.

## 2. Stack & Local Dev Commands (Windows)
- **Backend:** FastAPI + SQLite (`data/app.db`) in `backend/`, Python virtual env at `.venv\Scripts\python.exe`.
- **Frontend:** React + Vite + TypeScript in `frontend/`, prebuilt static bundle in `frontend/dist/` served by FastAPI on `http://127.0.0.1:8765`.
- **Launcher scripts:** `setup.bat` (first-time `.venv` + Playwright install), `run.bat` (starts server on port `8765`), `update.bat` (`git pull --ff-only`).
- **Verification commands (PowerShell 5.1 — use `;`, never `&&`):**
  - Backend tests: `.\.venv\Scripts\python.exe -m unittest discover -s tests -v` (43 tests)
  - TypeScript check: `.\frontend\node_modules\.bin\tsc.cmd -p frontend\tsconfig.json --noEmit`
  - Frontend build: `$env:PATH = "C:\Program Files\nodejs;" + $env:PATH; Set-Location frontend; npm.cmd run build`
  - Playwright visual audits: use `channel="chrome", headless=True`.

## 3. Core 5-Stage Pipeline Architecture
1. **Stage 1 — Decoupage & RTL Excel (`01_decoupage.xlsx`):**
   - Supports ready decoupage or raw Persian narration (`backend/pipeline/decoupage.py`, `backend/pipeline/excel_io.py`).
   - Branded RTL Excel sheets with isolated LTR Jalali date (`YYYY/MM/DD`) in cell `A2` (`number_format="@"`, `readingOrder=1`) and full round-trip import/sync.
   - Optional voice narration audio upload directly in New Episode / Decoupage (`App.tsx`, `DecoupageEditor.tsx`) with automatic duration detection, plan retiming, mini audio player, and automatic handoff to Premiere Track `A1`.
2. **Stage 2 — Prompts (`02_decoupage_prompts.xlsx`) & Smart Directing:**
   - Directing styles: `smart` (author-intent & audience-transfer analysis + reads past episodes/samples/reviews + toggleable `style_auto_grow` for `style_playbook`), `balanced`, `literal`, `ironic`.
3. **Stage 3 — Multi-Account Image Generation & Visual Bible:**
   - Unlimited auto concurrency (`backend/pipeline/queue.py`) across all active, logged-in accounts (`web` ChatGPT, `api` OpenAI, `gemini` Nano Banana).
   - Persistent ChatGPT session vault (`profiles/acct_<id>/session_state.json`) + Chrome profile discovery with official Chrome icon badge (`from_chrome`).
   - ChatGPT Project reference reuse: editable English project `english_name` (`slug`), English-named reference files, `SHA-256` change check, upload once to ChatGPT Project, invoke via `@`, with automatic fallback to direct chat upload if unsupported.
   - Project dimensions / aspect ratio (`16:9`, `9:16`, `1:1`, `4:3`, `3:4`, `21:9`, `custom` W×H) with vector icons (`AspectRatioPicker`), editable at creation and mid-project (applies to new images, Gallery previews, Stage 5 video orientation, and Premiere sequence resolution without re-cropping old images).
4. **Stage 4 — Adobe Premiere Pro Auto-Timeline:**
   - Portable Windows detection of newest installed Premiere Pro (`backend/pipeline/premiere.py` — Registry + fixed drives + `PATH` + PE version).
   - Bundled Adobe CEP Extension (`backend/premiere_cep/`) installed via 1-click button (`Window → Extensions → ARA AGENT`) for automatic XML import (`V1` approved, `V2+` alternates, `A1` narration) + Explorer `/select` fallback.
   - Default fixed duration (`4s`) with toggle to decoupage timing (`>= 1.5s` min).
5. **Stage 5 — Optional AI Video Generation:**
   - Accessible after Stage 4 without blocking Stage 4 workflows (`backend/pipeline/video_gen.py`).
   - Supports Video API (`Gemini Omni`, `custom_http`, `mock`) and guided manual browser workflow (Google Flow, Seedance, custom URLs) using dedicated `video_accounts` table & Chrome profiles isolated from ChatGPT image workers.
   - Per-plan video clips saved in `Plan_XX/video_{idx}` with option to replace (`V1`) or add (`V2`) in Premiere reel.

## 4. Explicit User UI/UX Preferences (Must Preserve)
- **Branding & Typography:** Brand teal `#00A693`, Persian font `Yekan Bakh` (Regular, Bold, ExtraBlack) + `Montserrat` for English.
- **Uncluttered UI:**
  - Keep Settings clean; all Stage 5 video settings live inside the dedicated collapsible `ویدیو (مرحله ۵)` tab.
  - Keep workspace topbar clean without repeated `تصویر:` prefix.
  - Isolate pixel dimensions (`1920×1080`, `1080×1920`) as LTR (`dir="ltr"`, `unicodeBidi: "isolate"`) so RTL never reverses them.
  - **No Speech-to-Text ("تبدیل صدا به متن") button** in audio upload.
  - **No visible banner/indicator** in the main UI when `free_stage_testing` (Settings toggle, OFF by default) is enabled.
  - Keep `style_auto_grow` toggleable.

## 5. Hygiene & Safety
- Never commit `data/`, `profiles/`, `output/`, `.venv/`, `frontend/node_modules/`, or API keys (`.gitignore` protects these).
- Never implement CAPTCHA bypassing or Gmail dot-trick account generators.

## 6. Auto-Sync to GitHub & Chat Progress Continuity
- **Start of every new chat:** Read `SESSION_LOG.md` first to know the exact latest state and recent chat history across machines.
- **After every completed & verified change:**
  1. Update `SESSION_LOG.md` with a concise Persian summary of the user's request, what changed, and the current status/next step (never log secrets, tokens, or private credentials).
  2. Run `git add -A` (ensuring `.gitignore` excludes `data/`, `profiles/`, `output/`, `.venv/`, `frontend/node_modules/`), `git commit -m "<concise summary>"`, and `git push origin main` automatically so the GitHub repo (`https://github.com/mrtube2022-pixel/anim-studio`) is always up to date for any other machine.
