import { useState } from "react";
import {
  Check,
  ChevronDown,
  ChevronUp,
  Download,
  FolderUp,
  Loader2,
  Package,
  Pencil,
  Plus,
  Tag,
  Trash2,
  Upload,
  UserPlus,
  X,
} from "lucide-react";
import { api, Episode, EpisodeCharacter, ProjectAsset, SeriesAsset } from "../api";

interface Props {
  episode: Episode;
  projectRefs?: { slot: number; url: string }[];
  defaultOpen?: boolean;
  autoExpand?: boolean;
  isOpen?: boolean;
  onOpenChange?: (open: boolean) => void;
  onEpisodeChange: (ep: Episode) => void;
  onSeriesRefresh?: () => void;
  onNotify: (msg: string, isError?: boolean) => void;
  onInsertTag?: (tag: string) => void;
}

type AssetScope = "project" | "series" | "episode";

type UnifiedItem = (ProjectAsset | SeriesAsset | EpisodeCharacter) & {
  itemScope: AssetScope;
  itemKind: "character" | "object";
  keyStr: string;
  autoMatch: boolean;
  aliasesText: string;
};

export function EpisodeCharactersPanel({
  episode,
  projectRefs = [],
  defaultOpen = false,
  autoExpand = false,
  isOpen,
  onOpenChange,
  onEpisodeChange,
  onSeriesRefresh,
  onNotify,
  onInsertTag,
}: Props) {
  const projectId = Number(episode.project_id || 1);
  const projectAssets = episode.project_assets || [];
  const seriesAssets = episode.series_assets || [];
  const epChars = episode.characters || [];
  const hasSeries = Boolean(episode.series_id);

  const unified: UnifiedItem[] = [
    ...projectAssets.map((a) => ({
      ...a,
      itemScope: "project" as const,
      itemKind: (a.kind === "object" ? "object" : "character") as "character" | "object",
      keyStr: `p-${a.id}`,
      autoMatch: a.auto_match !== false,
      aliasesText: a.aliases || "",
    })),
    ...seriesAssets.map((a) => ({
      ...a,
      itemScope: "series" as const,
      itemKind: (a.kind === "object" ? "object" : "character") as "character" | "object",
      keyStr: `s-${a.id}`,
      autoMatch: a.auto_match !== false,
      aliasesText: a.aliases || "",
    })),
    ...epChars.map((c) => ({
      ...c,
      itemScope: "episode" as const,
      itemKind: "character" as const,
      keyStr: `e-${c.id}`,
      autoMatch: c.auto_match !== false,
      aliasesText: c.aliases || "",
    })),
  ];

  const [internalOpen, setInternalOpen] = useState(defaultOpen || (autoExpand && unified.length > 0));
  const open = isOpen !== undefined ? isOpen : internalOpen;
  const setOpen = (next: boolean | ((prev: boolean) => boolean)) => {
    const resolved = typeof next === "function" ? next(open) : next;
    if (onOpenChange) onOpenChange(resolved);
    else setInternalOpen(resolved);
  };

  const [file, setFile] = useState<File | null>(null);
  const [name, setName] = useState("");
  const [tag, setTag] = useState("");
  const [aliases, setAliases] = useState("");
  const [desc, setDesc] = useState("");
  const [kind, setKind] = useState<"character" | "object">("character");
  const [addScope, setAddScope] = useState<AssetScope>("project");
  const [busy, setBusy] = useState(false);

  const [editingKey, setEditingKey] = useState<string | null>(null);
  const [editName, setEditName] = useState("");
  const [editTag, setEditTag] = useState("");
  const [editAliases, setEditAliases] = useState("");
  const [editDesc, setEditDesc] = useState("");
  const [editKind, setEditKind] = useState<"character" | "object">("character");
  const [editAutoMatch, setEditAutoMatch] = useState(true);

  async function refreshEpisode() {
    const refreshed = await api.getEpisode(episode.id);
    onEpisodeChange(refreshed);
  }

  async function handleAdd() {
    if (!file) {
      onNotify("ابتدا تصویر را انتخاب کنید.", true);
      return;
    }
    const cleanName = name.trim();
    if (!cleanName) {
      onNotify("نام را وارد کنید.", true);
      return;
    }
    setBusy(true);
    try {
      const effectiveScope: AssetScope =
        addScope === "series" && hasSeries ? "series" : addScope;
      if (effectiveScope === "project") {
        await api.uploadProjectAsset(projectId, file, {
          name: cleanName,
          tag: tag.trim() || cleanName,
          kind,
          aliases: aliases.trim(),
          description: desc.trim(),
          auto_match: true,
        });
        await refreshEpisode();
        onNotify(`«${cleanName}» به کتابخانه سراسری پروژه اضافه شد.`);
      } else if (effectiveScope === "series" && episode.series_id) {
        await api.uploadSeriesAsset(episode.series_id, file, {
          name: cleanName,
          tag: tag.trim() || cleanName,
          kind,
          aliases: aliases.trim(),
          description: desc.trim(),
          auto_match: true,
        });
        await refreshEpisode();
        onSeriesRefresh?.();
        onNotify(`«${cleanName}» به مجموعه «${episode.series_name || ""}» اضافه شد.`);
      } else {
        const updated = await api.uploadEpisodeCharacter(episode.id, file, {
          name: cleanName,
          tag: tag.trim() || cleanName,
          aliases: aliases.trim(),
          description: desc.trim(),
          auto_match: true,
        });
        onEpisodeChange(updated);
        onNotify(`کاراکتر «${cleanName}» به این قسمت اضافه شد.`);
      }
      setFile(null);
      setName("");
      setTag("");
      setAliases("");
      setDesc("");
    } catch (e: unknown) {
      onNotify((e as Error).message, true);
    } finally {
      setBusy(false);
    }
  }

  async function handleBulkUpload(fileList: FileList | null) {
    if (!fileList || fileList.length === 0) return;
    const files = Array.from(fileList);
    setBusy(true);
    try {
      const res = await api.bulkUploadProjectAssets(projectId, files);
      await refreshEpisode();
      onNotify(`آپلود گروهی انجام شد: ${res.added} افزوده شد${res.skipped ? `، ${res.skipped} تکراری/نامعتبر رد شد` : ""}.`);
    } catch (e: unknown) {
      onNotify((e as Error).message, true);
    } finally {
      setBusy(false);
    }
  }

  async function handleImportPack(packFile: File | null) {
    if (!packFile) return;
    setBusy(true);
    try {
      const res = await api.importProjectAssetsPack(projectId, packFile);
      await refreshEpisode();
      onNotify(
        `ورود پک انجام شد: ${res.added} جدید، ${res.updated} به‌روزرسانی${res.skipped ? `، ${res.skipped} رد شد` : ""}.`
      );
    } catch (e: unknown) {
      onNotify((e as Error).message, true);
    } finally {
      setBusy(false);
    }
  }

  async function handleToggleAutoMatch(item: UnifiedItem) {
    const nextVal = !item.autoMatch;
    setBusy(true);
    try {
      if (item.itemScope === "project") {
        await api.updateProjectAsset(item.id, { auto_match: nextVal });
        await refreshEpisode();
      } else if (item.itemScope === "series") {
        await api.updateSeriesAsset(item.id, { auto_match: nextVal });
        await refreshEpisode();
        onSeriesRefresh?.();
      } else {
        const updated = await api.updateEpisodeCharacter(item.id, { auto_match: nextVal });
        onEpisodeChange(updated);
      }
      onNotify(
        nextVal
          ? `تشخیص خودکار برای «${item.name}» فعال شد.`
          : `«${item.name}» فقط با ذکر @تگ استفاده می‌شود.`
      );
    } catch (e: unknown) {
      onNotify((e as Error).message, true);
    } finally {
      setBusy(false);
    }
  }

  async function handleSaveEdit(item: UnifiedItem) {
    setBusy(true);
    try {
      const payload = {
        name: editName.trim() || item.name,
        tag: editTag.trim() || editName.trim() || item.tag,
        aliases: editAliases.trim(),
        description: editDesc.trim(),
        auto_match: editAutoMatch,
      };
      if (item.itemScope === "project") {
        await api.updateProjectAsset(item.id, { ...payload, kind: editKind });
        await refreshEpisode();
      } else if (item.itemScope === "series") {
        await api.updateSeriesAsset(item.id, { ...payload, kind: editKind });
        await refreshEpisode();
        onSeriesRefresh?.();
      } else {
        const updated = await api.updateEpisodeCharacter(item.id, payload);
        onEpisodeChange(updated);
      }
      setEditingKey(null);
      onNotify("اطلاعات به‌روزرسانی شد.");
    } catch (e: unknown) {
      onNotify((e as Error).message, true);
    } finally {
      setBusy(false);
    }
  }

  async function handleDelete(item: UnifiedItem) {
    setBusy(true);
    try {
      if (item.itemScope === "project") {
        await api.deleteProjectAsset(item.id);
        await refreshEpisode();
      } else if (item.itemScope === "series") {
        await api.deleteSeriesAsset(item.id);
        await refreshEpisode();
        onSeriesRefresh?.();
      } else {
        const updated = await api.deleteEpisodeCharacter(item.id);
        onEpisodeChange(updated);
      }
      onNotify(`«${item.name}» حذف شد.`);
    } catch (e: unknown) {
      onNotify((e as Error).message, true);
    } finally {
      setBusy(false);
    }
  }

  function handleTagClick(rawTag: string) {
    const formatted = `@${rawTag.replace(/^[@#]+/, "")}`;
    if (onInsertTag) {
      onInsertTag(formatted);
    }
    navigator.clipboard?.writeText(formatted).then(
      () => onNotify(`تگ ${formatted} کپی شد.`),
      () => {}
    );
  }

  return (
    <div className="collapsible-card">
      <button
        type="button"
        className="collapsible-head"
        onClick={() => setOpen((v) => !v)}
        aria-expanded={open}
      >
        <span className="row" style={{ gap: 8 }}>
          <UserPlus size={15} color="var(--accent)" />
          <strong style={{ fontSize: 13.5 }}>کاراکترها و آبجکت‌ها ({unified.length})</strong>
          {projectAssets.length > 0 && (
            <span className="pill project-asset-badge" style={{ fontSize: 11 }}>
              {projectAssets.length} سراسری پروژه
            </span>
          )}
          {seriesAssets.length > 0 && (
            <span className="pill ok" style={{ fontSize: 11 }}>
              {seriesAssets.length} مشترک مجموعه
            </span>
          )}
          {projectRefs.length > 0 && (
            <span className="pill" style={{ fontSize: 11 }}>
              {projectRefs.length} رفرنس ثابت پروژه
            </span>
          )}
        </span>
        {open ? <ChevronUp size={15} /> : <ChevronDown size={15} />}
      </button>

      {open && (
        <div className="collapsible-body">
          <div className="char-pack-bar">
            <span className="muted" style={{ fontSize: 11.5 }}>
              کتابخانه سراسری پروژه در همه قسمت‌ها خودکار اعمال می‌شود (بدون نیاز به آپلود مجدد).
            </span>
            <div className="row" style={{ gap: 6, flexWrap: "wrap" }}>
              <label className="btn-link sm" style={{ cursor: busy ? "wait" : "pointer", minHeight: 30, fontSize: 11.5 }}>
                {busy ? <Loader2 size={12.5} className="spin" /> : <FolderUp size={12.5} />}
                آپلود گروهی
                <input
                  type="file"
                  multiple
                  accept="image/*,.png,.jpg,.jpeg,.webp"
                  hidden
                  disabled={busy}
                  onChange={(e) => {
                    handleBulkUpload(e.target.files);
                    e.currentTarget.value = "";
                  }}
                />
              </label>
              <a
                className={`btn-link sm${projectAssets.length === 0 ? " disabled" : ""}`}
                href={projectAssets.length > 0 ? api.exportProjectAssetsPackUrl(projectId) : undefined}
                download={`project_${projectId}_characters.zip`}
                style={{
                  minHeight: 30,
                  fontSize: 11.5,
                  pointerEvents: projectAssets.length > 0 ? "auto" : "none",
                  opacity: projectAssets.length > 0 ? 1 : 0.45,
                }}
                title="دانلود پک کاراکترهای پروژه برای انتقال به سیستم دیگر"
              >
                <Download size={12.5} />
                خروجی پک (.zip)
              </a>
              <label className="btn-link sm" style={{ cursor: busy ? "wait" : "pointer", minHeight: 30, fontSize: 11.5 }}>
                <Package size={12.5} />
                ورود پک (.zip)
                <input
                  type="file"
                  accept=".zip,application/zip"
                  hidden
                  disabled={busy}
                  onChange={(e) => {
                    handleImportPack(e.target.files?.[0] || null);
                    e.currentTarget.value = "";
                  }}
                />
              </label>
            </div>
          </div>

          <div className="char-upload-row">
            <label className="btn-link sm" style={{ cursor: "pointer", whiteSpace: "nowrap" }}>
              <Upload size={13} />
              {file ? file.name.slice(0, 18) : "انتخاب تصویر"}
              <input
                type="file"
                accept="image/*,.png,.jpg,.jpeg,.webp"
                hidden
                onChange={(e) => {
                  const f = e.target.files?.[0] || null;
                  setFile(f);
                  if (f && !name.trim()) {
                    setName(f.name.replace(/(?:\.(?:png|jpe?g|webp))+$/i, ""));
                  }
                  e.currentTarget.value = "";
                }}
              />
            </label>
            <select
              value={addScope}
              onChange={(e) => setAddScope(e.target.value as AssetScope)}
              style={{ width: "auto", minWidth: 122, minHeight: 34, padding: "4px 8px", fontSize: 12 }}
              title="محدوده استفاده"
            >
              <option value="project">سراسری پروژه</option>
              {hasSeries && <option value="series">مشترک مجموعه</option>}
              <option value="episode">فقط این قسمت</option>
            </select>
            {addScope !== "episode" && (
              <select
                value={kind}
                onChange={(e) => setKind(e.target.value as "character" | "object")}
                style={{ width: "auto", minWidth: 88, minHeight: 34, padding: "4px 8px", fontSize: 12 }}
              >
                <option value="character">کاراکتر</option>
                <option value="object">آبجکت</option>
              </select>
            )}
            <input
              type="text"
              value={name}
              onChange={(e) => setName(e.target.value)}
              placeholder={kind === "object" && addScope !== "episode" ? "نام آبجکت" : "نام کاراکتر"}
              style={{ minWidth: 110, flex: 1, minHeight: 34, padding: "5px 10px", fontSize: 12.5 }}
            />
            <input
              type="text"
              dir="ltr"
              value={tag}
              onChange={(e) => setTag(e.target.value)}
              placeholder="تگ (@tag)"
              style={{ minWidth: 96, width: 110, minHeight: 34, padding: "5px 10px", fontSize: 12.5 }}
            />
            <input
              type="text"
              value={aliases}
              onChange={(e) => setAliases(e.target.value)}
              placeholder="نام‌های جایگزین (مثلاً: کریستف، Columbus)"
              style={{ minWidth: 150, flex: 1.2, minHeight: 34, padding: "5px 10px", fontSize: 12.5 }}
            />
            <input
              type="text"
              value={desc}
              onChange={(e) => setDesc(e.target.value)}
              placeholder="توضیح کوتاه (اختیاری)"
              style={{ minWidth: 120, flex: 1, minHeight: 34, padding: "5px 10px", fontSize: 12.5 }}
            />
            <button type="button" className="sm primary" disabled={busy || !file || !name.trim()} onClick={handleAdd}>
              {busy ? <Loader2 size={13} className="spin" /> : <Plus size={13} />}
              افزودن
            </button>
          </div>

          {projectRefs.length > 0 && (
            <div className="row" style={{ gap: 6, marginTop: 2 }}>
              <span className="muted" style={{ fontSize: 11.5 }}>رفرنس‌های ثابت:</span>
              {projectRefs.map((r) => (
                <img
                  key={r.slot}
                  src={r.url}
                  alt={`رفرنس ${r.slot}`}
                  title={`رفرنس ثابت ${r.slot}`}
                  style={{ width: 30, height: 30, objectFit: "cover", borderRadius: 6, border: "1px solid var(--border)" }}
                />
              ))}
            </div>
          )}

          {unified.length > 0 && (
            <div className="char-cards-grid">
              {unified.map((c) => {
                const isEditing = editingKey === c.keyStr;
                const displayTag = c.tag || c.english_tag || c.name;
                return (
                  <div key={c.keyStr} className="char-card">
                    <div className="char-thumb">
                      {c.url ? <img src={c.url} alt={c.name} /> : <span className="muted">—</span>}
                    </div>
                    <div className="char-meta">
                      {isEditing ? (
                        <div style={{ display: "flex", flexDirection: "column", gap: 5 }}>
                          <input
                            type="text"
                            value={editName}
                            onChange={(e) => setEditName(e.target.value)}
                            style={{ minHeight: 28, padding: "3px 7px", fontSize: 12 }}
                          />
                          {c.itemScope !== "episode" && (
                            <select
                              value={editKind}
                              onChange={(e) => setEditKind(e.target.value as "character" | "object")}
                              style={{ minHeight: 28, padding: "2px 6px", fontSize: 12 }}
                            >
                              <option value="character">کاراکتر</option>
                              <option value="object">آبجکت</option>
                            </select>
                          )}
                          <input
                            type="text"
                            dir="ltr"
                            value={editTag}
                            onChange={(e) => setEditTag(e.target.value)}
                            style={{ minHeight: 28, padding: "3px 7px", fontSize: 12 }}
                          />
                          <input
                            type="text"
                            value={editAliases}
                            onChange={(e) => setEditAliases(e.target.value)}
                            placeholder="نام‌های جایگزین (با ویرگول)"
                            style={{ minHeight: 28, padding: "3px 7px", fontSize: 12 }}
                          />
                          <input
                            type="text"
                            value={editDesc}
                            onChange={(e) => setEditDesc(e.target.value)}
                            placeholder="توضیح"
                            style={{ minHeight: 28, padding: "3px 7px", fontSize: 12 }}
                          />
                          <label className="shot-edit-check" style={{ fontSize: 11.5 }}>
                            <input
                              type="checkbox"
                              checked={editAutoMatch}
                              onChange={(e) => setEditAutoMatch(e.target.checked)}
                            />
                            <span>تشخیص خودکار با نام / جایگزین</span>
                          </label>
                          <div className="row" style={{ gap: 4 }}>
                            <button type="button" className="sm primary" style={{ minHeight: 26, padding: "0 8px" }} disabled={busy} onClick={() => handleSaveEdit(c)}>
                              <Check size={12} /> ذخیره
                            </button>
                            <button type="button" className="sm ghost" style={{ minHeight: 26, padding: "0 6px" }} onClick={() => setEditingKey(null)}>
                              <X size={12} />
                            </button>
                          </div>
                        </div>
                      ) : (
                        <>
                          <div className="spread" style={{ gap: 4 }}>
                            <strong
                              style={{
                                fontSize: 12.5,
                                whiteSpace: "nowrap",
                                overflow: "hidden",
                                textOverflow: "ellipsis",
                              }}
                              title={c.description ? `${c.name} — ${c.description}` : c.name}
                            >
                              {c.name}
                            </strong>
                            <div className="row" style={{ gap: 1, flexShrink: 0 }}>
                              <button
                                type="button"
                                className="sm ghost"
                                style={{ minHeight: 22, padding: "0 4px" }}
                                title="ویرایش تگ و نام‌های جایگزین"
                                onClick={() => {
                                  setEditingKey(c.keyStr);
                                  setEditName(c.name);
                                  setEditTag(c.tag || c.english_tag);
                                  setEditAliases(c.aliasesText);
                                  setEditDesc(c.description || "");
                                  setEditKind(c.itemKind);
                                  setEditAutoMatch(c.autoMatch);
                                }}
                              >
                                <Pencil size={11.5} />
                              </button>
                              <button
                                type="button"
                                className="sm ghost"
                                style={{ minHeight: 22, padding: "0 4px", color: "var(--bad)" }}
                                title="حذف"
                                disabled={busy}
                                onClick={() => handleDelete(c)}
                              >
                                <Trash2 size={11.5} />
                              </button>
                            </div>
                          </div>
                          <div className="row" style={{ gap: 4, flexWrap: "nowrap", overflow: "hidden" }}>
                            <button
                              type="button"
                              className="char-tag-pill"
                              title={
                                c.aliasesText
                                  ? `کلیک برای درج/کپی @${displayTag}\nجایگزین‌ها: ${c.aliasesText}`
                                  : `کلیک برای درج/کپی @${displayTag}`
                              }
                              onClick={() => handleTagClick(displayTag)}
                            >
                              <Tag size={9.5} /> <bdi>@{displayTag}</bdi>
                            </button>
                            <button
                              type="button"
                              className={`char-auto-pill${c.autoMatch ? "" : " is-manual"}`}
                              disabled={busy}
                              onClick={() => handleToggleAutoMatch(c)}
                              title={
                                c.autoMatch
                                  ? "تشخیص خودکار فعال است — کلیک برای تغییر به فقط @تگ"
                                  : "فقط در صورت ذکر @تگ — کلیک برای فعال‌سازی تشخیص خودکار"
                              }
                            >
                              {c.autoMatch ? "خودکار" : "دستی"}
                            </button>
                            {c.itemScope === "series" && (
                              <span className={`series-asset-badge ${c.itemKind === "object" ? "is-object" : ""}`}>
                                مجموعه
                              </span>
                            )}
                          </div>
                          {c.description && (
                            <span
                              className="char-card-desc"
                              title={c.aliasesText ? `${c.description}\nجایگزین‌ها: ${c.aliasesText}` : c.description}
                            >
                              {c.description}
                            </span>
                          )}
                        </>
                      )}
                    </div>
                  </div>
                );
              })}
            </div>
          )}
        </div>
      )}
    </div>
  );
}
