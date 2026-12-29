import { useState } from "react";
import { Check, ChevronDown, ChevronUp, Loader2, Pencil, Plus, Tag, Trash2, Upload, UserPlus, X } from "lucide-react";
import { api, Episode, EpisodeCharacter, SeriesAsset } from "../api";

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

type UnifiedItem = (EpisodeCharacter | SeriesAsset) & {
  itemScope: "series" | "episode";
  itemKind: "character" | "object";
  keyStr: string;
};

export function EpisodeCharactersPanel({
  episode,
  projectRefs = [],
  defaultOpen = false,
  autoExpand = true,
  isOpen,
  onOpenChange,
  onEpisodeChange,
  onSeriesRefresh,
  onNotify,
  onInsertTag,
}: Props) {
  const seriesAssets = episode.series_assets || [];
  const epChars = episode.characters || [];
  const hasSeries = Boolean(episode.series_id);
  const unified: UnifiedItem[] = [
    ...seriesAssets.map((a) => ({
      ...a,
      itemScope: "series" as const,
      itemKind: (a.kind === "object" ? "object" : "character") as "character" | "object",
      keyStr: `s-${a.id}`,
    })),
    ...epChars.map((c) => ({
      ...c,
      itemScope: "episode" as const,
      itemKind: "character" as const,
      keyStr: `e-${c.id}`,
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
  const [desc, setDesc] = useState("");
  const [kind, setKind] = useState<"character" | "object">("character");
  const [addScope, setAddScope] = useState<"series" | "episode">(hasSeries ? "series" : "episode");
  const [busy, setBusy] = useState(false);
  const [editingKey, setEditingKey] = useState<string | null>(null);
  const [editName, setEditName] = useState("");
  const [editTag, setEditTag] = useState("");
  const [editDesc, setEditDesc] = useState("");
  const [editKind, setEditKind] = useState<"character" | "object">("character");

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
      const effectiveScope = hasSeries && addScope === "series" ? "series" : "episode";
      if (effectiveScope === "series" && episode.series_id) {
        await api.uploadSeriesAsset(episode.series_id, file, {
          name: cleanName,
          tag: tag.trim() || cleanName,
          kind,
          description: desc.trim(),
        });
        const refreshed = await api.getEpisode(episode.id);
        onEpisodeChange(refreshed);
        onSeriesRefresh?.();
        onNotify(`«${cleanName}» به مجموعه «${episode.series_name || ""}» اضافه شد.`);
      } else {
        const updated = await api.uploadEpisodeCharacter(episode.id, file, {
          name: cleanName,
          tag: tag.trim() || cleanName,
          description: desc.trim(),
        });
        onEpisodeChange(updated);
        onNotify(`کاراکتر «${cleanName}» به این قسمت اضافه شد.`);
      }
      setFile(null);
      setName("");
      setTag("");
      setDesc("");
    } catch (e: unknown) {
      onNotify((e as Error).message, true);
    } finally {
      setBusy(false);
    }
  }

  async function handleSaveEdit(item: UnifiedItem) {
    setBusy(true);
    try {
      if (item.itemScope === "series") {
        await api.updateSeriesAsset(item.id, {
          name: editName.trim() || item.name,
          tag: editTag.trim() || editName.trim() || item.tag,
          kind: editKind,
          description: editDesc.trim(),
        });
        const refreshed = await api.getEpisode(episode.id);
        onEpisodeChange(refreshed);
        onSeriesRefresh?.();
      } else {
        const updated = await api.updateEpisodeCharacter(item.id, {
          name: editName.trim() || item.name,
          tag: editTag.trim() || editName.trim() || item.tag,
          description: editDesc.trim(),
        });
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
      if (item.itemScope === "series") {
        await api.deleteSeriesAsset(item.id);
        const refreshed = await api.getEpisode(episode.id);
        onEpisodeChange(refreshed);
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
                    setName(f.name.replace(/\.[^.]+$/, ""));
                  }
                  e.currentTarget.value = "";
                }}
              />
            </label>
            {hasSeries && (
              <select
                value={addScope}
                onChange={(e) => setAddScope(e.target.value as "series" | "episode")}
                style={{ width: "auto", minWidth: 120, minHeight: 34, padding: "4px 8px", fontSize: 12 }}
                title="محدوده استفاده"
              >
                <option value="series">مشترک مجموعه</option>
                <option value="episode">فقط این قسمت</option>
              </select>
            )}
            {hasSeries && addScope === "series" && (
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
              placeholder={kind === "object" && addScope === "series" && hasSeries ? "نام آبجکت" : "نام کاراکتر"}
              style={{ minWidth: 120, flex: 1, minHeight: 34, padding: "5px 10px", fontSize: 12.5 }}
            />
            <input
              type="text"
              dir="ltr"
              value={tag}
              onChange={(e) => setTag(e.target.value)}
              placeholder="تگ (@tag)"
              style={{ minWidth: 100, width: 120, minHeight: 34, padding: "5px 10px", fontSize: 12.5 }}
            />
            <input
              type="text"
              value={desc}
              onChange={(e) => setDesc(e.target.value)}
              placeholder="توضیح کوتاه (اختیاری)"
              style={{ minWidth: 130, flex: 1.1, minHeight: 34, padding: "5px 10px", fontSize: 12.5 }}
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
                          {c.itemScope === "series" && (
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
                            value={editDesc}
                            onChange={(e) => setEditDesc(e.target.value)}
                            placeholder="توضیح"
                            style={{ minHeight: 28, padding: "3px 7px", fontSize: 12 }}
                          />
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
                          <div className="spread" style={{ gap: 6 }}>
                            <strong style={{ fontSize: 13 }}>{c.name}</strong>
                            <div className="row" style={{ gap: 2 }}>
                              <button
                                type="button"
                                className="sm ghost"
                                style={{ minHeight: 24, padding: "0 5px" }}
                                title="ویرایش تگ"
                                onClick={() => {
                                  setEditingKey(c.keyStr);
                                  setEditName(c.name);
                                  setEditTag(c.tag || c.english_tag);
                                  setEditDesc(c.description || "");
                                  setEditKind(c.itemKind);
                                }}
                              >
                                <Pencil size={12} />
                              </button>
                              <button
                                type="button"
                                className="sm ghost"
                                style={{ minHeight: 24, padding: "0 5px", color: "var(--bad)" }}
                                title="حذف"
                                disabled={busy}
                                onClick={() => handleDelete(c)}
                              >
                                <Trash2 size={12} />
                              </button>
                            </div>
                          </div>
                          <div className="row" style={{ gap: 4, flexWrap: "wrap" }}>
                            <button
                              type="button"
                              className="char-tag-pill"
                              dir="ltr"
                              onClick={() => handleTagClick(displayTag)}
                              title="کلیک برای کپی تگ"
                            >
                              <Tag size={10} /> @{displayTag}
                            </button>
                            {c.itemScope === "series" && (
                              <span className={`series-asset-badge ${c.itemKind === "object" ? "is-object" : ""}`}>
                                {c.itemKind === "object" ? "آبجکت مشترک" : "مشترک مجموعه"}
                              </span>
                            )}
                          </div>
                          {c.description && (
                            <span className="muted" style={{ fontSize: 11.5 }}>{c.description}</span>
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
