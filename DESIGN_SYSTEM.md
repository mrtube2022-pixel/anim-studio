# Anim Studio — Design System & Figma Integration Rules

> Comprehensive rules document for integrating Figma designs (`Anim Studio — Design System & UI`) with the Anim Studio React + TypeScript + Vite codebase.

---

## 1. Token Definitions

Design tokens are defined as CSS Custom Properties in [`frontend/src/index.css`](frontend/src/index.css) with **Dark Studio** as the default (`:root` / `[data-theme="dark"]`) and **Light** mode via `[data-theme="light"]`, inspired by **Google Gemini × Apple HIG**.

- **Theme persistence:** Initialized synchronously in [`frontend/index.html`](frontend/index.html) via `localStorage.getItem("anim_studio_theme") || "dark"` on `document.documentElement.dataset.theme` to prevent FOUC, and toggled dynamically in [`frontend/src/App.tsx`](frontend/src/App.tsx).
- **Token transformation:** Direct CSS variables (`var(--token)`) with no build-time preprocessor; Figma variables in collection `Anim Studio Tokens` (`Dark` / `Light` modes) carry matching `WEB` code syntax `var(--...)`.

```css
:root,
[data-theme="dark"] {
  --bg: #090b10;
  --surface: #11141e;
  --surface-elevated: #171c29;
  --surface-subtle: #141824;
  --surface-input: #0d1018;
  --topbar-bg: rgba(9, 11, 16, 0.78);
  --border: rgba(255, 255, 255, 0.08);
  --border-strong: rgba(255, 255, 255, 0.16);
  --text: #f3f5fa;
  --text-secondary: #c5cbe0;
  --text-muted: #8b93ab;
  --accent: #638cff;
  --accent-violet: #8b5cf6;
  --accent-gradient: linear-gradient(135deg, #4f8cff 0%, #7c5cff 55%, #a855f7 100%);
  --accent-soft: rgba(99, 140, 255, 0.14);
  --ok: #34d399;
  --ok-soft: rgba(52, 211, 153, 0.14);
  --bad: #fb7185;
  --bad-soft: rgba(251, 113, 133, 0.14);
  --warn: #fbbf24;
  --warn-soft: rgba(251, 191, 36, 0.14);
  --radius: 18px;
  --radius-sm: 11px;
  --font-main: "Vazirmatn", -apple-system, BlinkMacSystemFont, "Segoe UI", sans-serif;
}
```

---

## 2. Component Library

All UI components are standalone functional React components under `frontend/src/components/` consuming typed REST contracts from [`frontend/src/api.ts`](frontend/src/api.ts). There is no Storybook; [`frontend/src/index.css`](frontend/src/index.css) plus the Figma `Design System` page serve as the living component catalog.

| Component | Path | Responsibility |
|---|---|---|
| Root Shell & Workspace | [`frontend/src/App.tsx`](frontend/src/App.tsx) | Topbar, theme switcher, project switcher, episode history sidebar, new episode composer |
| Projects Dashboard | [`frontend/src/components/ProjectsDashboard.tsx`](frontend/src/components/ProjectsDashboard.tsx) | Landing grid of project cards, create/clone/edit project modal, live background queue pill |
| Decoupage Editor | [`frontend/src/components/DecoupageEditor.tsx`](frontend/src/components/DecoupageEditor.tsx) | Plan timeline cards, audio duration retiming, narration range chips, visual contrast badge & director note, prompt preview modal |
| Review Gallery | [`frontend/src/components/Gallery.tsx`](frontend/src/components/Gallery.tsx) | Cinematic `16:9` image grid, progress bar, approve/reject/regenerate controls, lightbox |
| Settings & Accounts | [`frontend/src/components/SettingsModal.tsx`](frontend/src/components/SettingsModal.tsx) | Tabbed modal (`این پروژه`, `پرامپت و رفرنس`, `باید/نباید`, `اکانت‌ها`, `سراسری و مرورگر`), Chrome profile quick-add, rate-limit window badges |
| Episodes Manager | [`frontend/src/components/EpisodesManager.tsx`](frontend/src/components/EpisodesManager.tsx) | Searchable, filterable episode table with batch status actions |

---

## 3. Frameworks & Libraries

- **UI Framework:** `react` `^19.1.0`, `react-dom` `^19.1.0`
- **Language:** `typescript` `~5.8.3` (`tsconfig.json` strict mode)
- **Bundler & Dev Server:** `vite` `^6.3.5` with `@vitejs/plugin-react` `^4.5.0` (configured in [`frontend/vite.config.ts`](frontend/vite.config.ts), outputs to `frontend/dist/` served by FastAPI in [`backend/app.py`](backend/app.py))
- **Styling Libraries:** Vanilla CSS with CSS Custom Properties (zero Tailwind / CSS-in-JS runtime overhead)

---

## 4. Asset Management

- **Typography:** Bundled `@fontsource/vazirmatn` (`400`, `500`, `600`, `700`) imported in [`frontend/src/main.tsx`](frontend/src/main.tsx) for offline reliability, plus dynamic `@font-face` injection for user-uploaded fonts (e.g. Yekan Bakh) served from `/api/fonts/{name}`.
- **Project Reference Images:** 0–3 slots per project served from `/api/assets/ref/{slot}?project_id={pid}&v={id}`.
- **Generated Plan Images:** Served from `/api/images/{id}/file?v={version}` with `loading="lazy"` and `Cache-Control: no-cache`, rendered inside `aspect-ratio: 16 / 9` frames.
- **CDN:** None — completely local-first and offline-capable; all static bundles and font WOFF/WOFF2 assets are compiled into `frontend/dist/assets/`.

---

## 5. Icon System

- **Library:** `lucide-react` `^0.511.0`
- **Usage Pattern:** Named ES imports directly in TSX components with explicit pixel `size` (`12`–`22`) and `className="spin"` for active loaders:

```tsx
import { ArrowRight, Clock, Moon, Plus, Sparkles, Sun } from "lucide-react";

<button className="sm ghost" onClick={onToggleTheme} title="تغییر تم">
  {theme === "dark" ? <Sun size={15} /> : <Moon size={15} />}
</button>
```

---

## 6. Styling Approach

- **Methodology:** Global semantic CSS classes in [`frontend/src/index.css`](frontend/src/index.css) (`.card`, `.topbar`, `.segmented`, `.pill`, `.banner`, `.project-card`, `.plan-edit-card`, `.img-card`, `.modal`, `.toggle-row`, `.switch`).
- **Direction & Numerals:** RTL-first (`<html lang="fa" dir="rtl">` in [`frontend/index.html`](frontend/index.html)); `.mono` switches `direction: ltr; text-align: left` for file paths and API keys; timers and counters use `font-variant-numeric: tabular-nums`.
- **Responsive Breakpoints:** `@media (max-width: 820px)` collapses `.workspace` from horizontal sidebar + main column to stacked vertical layout and collapses `.grid-2`, `.ref-grid`, `.plan-edit-meta`, and `.projects-grid` to `1fr`.

---

## 7. Project Structure

```text
anim-studio/
├── DESIGN_SYSTEM.md               # This Figma + CSS design system specification
├── backend/                       # FastAPI server, SQLite DB, pipeline & providers
│   ├── app.py                     # REST API + serves frontend/dist SPA
│   ├── db.py                      # SQLite schema & migrations
│   ├── pipeline/                  # decoupage.py, prompt.py, queue.py, storage.py
│   └── providers/                 # web_provider.py (CDP), api_provider.py, account_pool.py
└── frontend/
    ├── index.html                 # RTL shell + pre-paint theme bootstrap
    ├── dist/                      # Production Vite bundle served by FastAPI
    └── src/
        ├── App.tsx                # Workspace shell & episode composer
        ├── api.ts                 # Typed REST client
        ├── index.css              # Design tokens (Dark/Light) & component styles
        ├── textRange.ts           # Persian narration timing/range helpers
        └── components/            # ProjectsDashboard, DecoupageEditor, Gallery, SettingsModal, EpisodesManager
```
