"""Reads the Antigravity `decoupage` skill and installs its fixed prompt and
3 reference images as the app's default assets (only if not set yet)."""
from __future__ import annotations

import re
import shutil
from pathlib import Path

from . import db
from .config import PLACEHOLDER, PROMPT_FILE, REFS_DIR, SKILL_CANDIDATES


def find_skill_dir() -> Path | None:
    for c in SKILL_CANDIDATES:
        if c and (c / "SKILL.md").exists():
            return c
    return None


def extract_prompt(skill_md: str) -> str | None:
    """Fixed prompt = first fenced block under '### Fixed Prompt Template'."""
    m = re.search(r"### Fixed Prompt Template\s*```[a-z]*\n(.*?)```", skill_md, re.S)
    if not m:
        return None
    text = m.group(1).strip()
    return text if PLACEHOLDER in text else None


def extract_refs(skill_md: str, skill_dir: Path) -> list[Path]:
    sec = skill_md.split("### 3 Fixed Reference Images", 1)
    if len(sec) < 2:
        return []
    paths = re.findall(r"`([^`]+\.(?:png|jpe?g|webp))`", sec[1].split("###", 1)[0])
    return [skill_dir / p for p in paths if (skill_dir / p).exists()][:3]


def project_refs_dir(project_id: int) -> Path:
    if int(project_id) == 1:
        REFS_DIR.mkdir(parents=True, exist_ok=True)
        return REFS_DIR
    d = REFS_DIR / f"project_{int(project_id)}"
    d.mkdir(parents=True, exist_ok=True)
    return d


def ensure_defaults() -> dict:
    """Idempotent: copies skill assets on first run; never overwrites user edits."""
    report = {"skill_dir": None, "prompt": "existing", "refs": "existing"}
    skill = find_skill_dir()
    md = (skill / "SKILL.md").read_text(encoding="utf-8") if skill else ""
    report["skill_dir"] = str(skill) if skill else None

    if not db.one("SELECT id FROM assets WHERE kind='prompt' AND active=1 AND project_id=1"):
        text = extract_prompt(md) if md else None
        if not text and PROMPT_FILE.exists():
            text = PROMPT_FILE.read_text(encoding="utf-8")
        if text:
            PROMPT_FILE.write_text(text, encoding="utf-8")
            db.ex("INSERT INTO assets(kind,title,path_or_text,project_id,created_at) VALUES('prompt','از اسکیل',?,1,?)",
                  (text, db.now()))
            report["prompt"] = "imported"
        else:
            report["prompt"] = "missing"

    have = {r["slot"] for r in db.q("SELECT slot FROM assets WHERE kind='ref' AND active=1 AND project_id=1")}
    src_refs = extract_refs(md, skill) if skill else []
    for slot in (1, 2, 3):
        if slot in have:
            continue
        existing = sorted(REFS_DIR.glob(f"ref_{slot}.*"))
        if slot <= len(src_refs):
            src = src_refs[slot - 1]
            dst = REFS_DIR / f"ref_{slot}{src.suffix.lower()}"
            if src.resolve() != dst.resolve():
                shutil.copyfile(src, dst)
        elif existing:
            dst = existing[0]
        else:
            report["refs"] = "missing"
            continue
        db.ex("INSERT INTO assets(kind,slot,path_or_text,project_id,created_at) VALUES('ref',?,?,1,?)",
              (slot, str(dst), db.now()))
        report["refs"] = "imported"
    # Self-heal ref paths if app folder was moved (or created from an older Linux DB)
    for r in db.q("SELECT id,slot,project_id,path_or_text FROM assets WHERE kind='ref' AND active=1"):
        p = Path(r["path_or_text"])
        if not p.exists():
            rdir = project_refs_dir(int(r.get("project_id") or 1))
            local = rdir / p.name
            if not local.exists():
                found = sorted(rdir.glob(f"ref_{r['slot']}.*"))
                local = found[0] if found else local
            if local.exists():
                db.ex("UPDATE assets SET path_or_text=? WHERE id=?", (str(local), r["id"]))

    # Self-heal character/object asset paths (project_assets, series_assets, episode_characters)
    for r in db.q("SELECT id, project_id, path FROM project_assets"):
        p = Path(r.get("path") or "")
        if r.get("path") and not p.exists():
            local = REFS_DIR / f"project_{int(r.get('project_id') or 1)}_chars" / p.name
            if local.is_file():
                db.ex("UPDATE project_assets SET path=? WHERE id=?", (str(local), r["id"]))
    for r in db.q("SELECT id, series_id, path FROM series_assets"):
        p = Path(r.get("path") or "")
        if r.get("path") and not p.exists():
            local = REFS_DIR / f"series_{int(r['series_id'])}" / p.name
            if local.is_file():
                db.ex("UPDATE series_assets SET path=? WHERE id=?", (str(local), r["id"]))
    for r in db.q("SELECT id, episode_id, path FROM episode_characters"):
        p = Path(r.get("path") or "")
        if r.get("path") and not p.exists():
            local = REFS_DIR / f"episode_{int(r['episode_id'])}" / p.name
            if local.is_file():
                db.ex("UPDATE episode_characters SET path=? WHERE id=?", (str(local), r["id"]))

    # Self-heal output_dir if it still points to a non-existent Linux path on Windows
    out_dir = str(db.get_setting("output_dir") or "")
    if out_dir.startswith("/home/antigravity") and not Path(out_dir).parent.exists():
        from .config import ROOT
        db.set_settings({"output_dir": str(ROOT / "output")})
    proj1 = db.get_project(1)
    if proj1 and str(proj1.get("output_dir") or "").startswith("/home/antigravity") and not Path(proj1["output_dir"]).parent.exists():
        from .config import ROOT
        db.ex("UPDATE projects SET output_dir=? WHERE id=1", (str(ROOT / "output"),))

    # Ensure at least one default Web profile exists for 1-click login
    if not db.one("SELECT id FROM accounts WHERE kind='web'"):
        from .config import PROFILES_DIR
        aid = db.ex("INSERT INTO accounts(kind,name,enabled,priority) VALUES('web','اکانت اصلی',1,0)")
        prof = PROFILES_DIR / f"acct_{aid}"
        prof.mkdir(parents=True, exist_ok=True)
        db.ex("UPDATE accounts SET profile_dir=? WHERE id=?", (str(prof), aid))
        db.set_settings({"active_account_web": aid})

    return report


def get_prompt(project_id: int = 1) -> str:
    r = db.one("SELECT path_or_text FROM assets WHERE kind='prompt' AND active=1 AND project_id=? ORDER BY id DESC", (project_id,))
    return r["path_or_text"] if r else ""


def get_refs(project_id: int = 1) -> list[str]:
    rows = db.q("SELECT slot,path_or_text FROM assets WHERE kind='ref' AND active=1 AND project_id=? ORDER BY slot", (project_id,))
    return [r["path_or_text"] for r in rows if Path(r["path_or_text"]).exists()]


def prepare_named_refs(project_id: int, ref_paths: list[str] | None = None, english_slug: str | None = None) -> tuple[list[Path], list[str], str]:
    """Compute a deterministic hash of active refs and stage copies with English project-based names.

    Naming rule (includes 6-char SHA256 content hash so replacing a project ref never
    collides with stale same-named files in ChatGPT `@`):
    - Single reference: `<slug>_<hash><ext>` (e.g. `history_a1b2c3.png`)
    - Multiple references: `<slug>_<idx>_<hash><ext>` (e.g. `history_1_a1b2c3.png`, `history_2_d4e5f6.jpg`)
    Returns `(staged_paths, filenames, refs_hash)`.
    """
    import hashlib
    from .pipeline.storage import slugify_english

    raw_paths = [Path(p) for p in (ref_paths if ref_paths is not None else get_refs(project_id)) if p and Path(p).is_file()]
    if not raw_paths:
        return [], [], ""

    if not english_slug:
        proj = db.get_project(project_id)
        english_slug = (proj.get("english_slug") if proj else "") or (proj.get("name") if proj else "")
    slug = slugify_english(english_slug or f"project_{project_id}", fallback=f"project_{project_id}")

    stage_dir = project_refs_dir(project_id) / "named"
    stage_dir.mkdir(parents=True, exist_ok=True)

    hasher = hashlib.sha256()
    hasher.update(slug.encode("utf-8"))
    staged_paths: list[Path] = []
    filenames: list[str] = []
    single = len(raw_paths) == 1

    for idx, src in enumerate(raw_paths, 1):
        ext = src.suffix.lower() or ".png"
        data = src.read_bytes()
        digest = hashlib.sha256(data)
        short_hash = digest.hexdigest()[:6]
        fname = f"{slug}_{short_hash}{ext}" if single else f"{slug}_{idx}_{short_hash}{ext}"
        hasher.update(f"|{idx}:{fname}:{len(data)}:".encode("utf-8"))
        hasher.update(digest.digest())
        dst = stage_dir / fname
        # Only rewrite staged file when missing or content differs
        if not dst.is_file() or dst.read_bytes() != data:
            dst.write_bytes(data)
        staged_paths.append(dst)
        filenames.append(fname)

    # Prune stale named files that are no longer active
    keep_names = set(filenames)
    for existing in stage_dir.iterdir():
        if existing.is_file() and existing.name not in keep_names:
            existing.unlink(missing_ok=True)

    return staged_paths, filenames, hasher.hexdigest()


def prepare_named_extra_refs(
    project_id: int,
    items: list[dict],
    english_slug: str | None = None,
    monochrome_guard: bool = False,
) -> tuple[list[Path], list[str]]:
    """Stage per-plan character/object refs under `named/extras/` with deterministic ASCII names.

    Each filename includes a 6-char SHA256 prefix of the file bytes so replacing a
    character's image automatically gets a fresh `@` name instead of matching an old one.
    When `monochrome_guard=True` and a ref is colored, only the staged copy is desaturated
    with a `_bw` suffix (leaving the original file on disk untouched).
    Returns `(staged_paths, filenames)`.
    """
    import hashlib
    import io
    from .pipeline.storage import slugify_english

    if not items:
        return [], []

    if not english_slug:
        proj = db.get_project(project_id)
        english_slug = (proj.get("english_slug") if proj else "") or (proj.get("name") if proj else "")
    slug = slugify_english(english_slug or f"project_{project_id}", fallback=f"project_{project_id}")

    extras_dir = project_refs_dir(project_id) / "named" / "extras"
    extras_dir.mkdir(parents=True, exist_ok=True)

    staged_paths: list[Path] = []
    filenames: list[str] = []
    seen_paths: set[str] = set()

    for idx, item in enumerate(items, 1):
        raw_p = str((item or {}).get("path") or "").strip()
        if not raw_p or raw_p in seen_paths:
            continue
        src = Path(raw_p)
        if not src.is_file():
            continue
        seen_paths.add(raw_p)
        data = src.read_bytes()
        short_hash = hashlib.sha256(data).hexdigest()[:6]
        ext = src.suffix.lower() or ".png"
        tag_slug = slugify_english(str((item or {}).get("tag") or src.stem), fallback=f"ref_{idx}")

        bw_suffix = ""
        write_bytes = data
        try:
            from PIL import Image
            from .pipeline import visual_qa

            with Image.open(io.BytesIO(data)) as im:
                w, h = im.size
                needs_resize = max(w, h) > 1024
                needs_bw = False
                if monochrome_guard:
                    rgb_chk = im.convert("RGB")
                    mean_s, pct_colored = visual_qa.measure_color_saturation(rgb_chk)
                    needs_bw = (mean_s >= 12.0 or pct_colored >= 4.0)
                if needs_resize or needs_bw:
                    work = im
                    if work.mode in ("RGBA", "LA") or (work.mode == "P" and "transparency" in work.info):
                        rgba = work.convert("RGBA")
                        bg = Image.new("RGB", rgba.size, (255, 255, 255))
                        bg.paste(rgba, mask=rgba.split()[3])
                        work = bg
                    elif work.mode not in ("RGB", "L"):
                        work = work.convert("RGB")
                    if needs_resize:
                        scale = 1024.0 / float(max(w, h))
                        new_sz = (max(1, int(round(w * scale))), max(1, int(round(h * scale))))
                        work = work.resize(new_sz, Image.LANCZOS)
                    if needs_bw:
                        work = work.convert("L").convert("RGB")
                        bw_suffix = "_bw"
                    fmt = (im.format or "").upper()
                    if not fmt:
                        fmt = "JPEG" if ext in (".jpg", ".jpeg") else "WEBP" if ext == ".webp" else "PNG"
                    buf = io.BytesIO()
                    save_kwargs = {"quality": 92} if fmt == "JPEG" else {"optimize": True} if fmt == "PNG" else {}
                    work.save(buf, format=fmt, **save_kwargs)
                    write_bytes = buf.getvalue()
        except Exception:
            write_bytes = data
            bw_suffix = ""

        fname = f"{slug}_char_{tag_slug}_{short_hash}{bw_suffix}{ext}"
        dst = extras_dir / fname
        if not dst.is_file() or dst.read_bytes() != write_bytes:
            dst.write_bytes(write_bytes)
        staged_paths.append(dst)
        filenames.append(fname)

    return staged_paths, filenames
