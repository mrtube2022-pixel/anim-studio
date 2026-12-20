import { useState } from "react";
import { Check, ChevronDown, ChevronUp, Loader2, Pencil, Plus, Tag, Trash2, Upload, UserPlus, X } from "lucide-react";
import { api, Episode, EpisodeCharacter } from "../api";

interface Props {
  episode: Episode;
  projectRefs?: { slot: number; url: string }[];
  defaultOpen?: boolean;
  onEpisodeChange: (ep: Episode) => void;
  onNotify: (msg: string, isError?: boolean) => void;
  onInsertTag?: (tag: string) => void;
}

export function EpisodeCharactersPanel({
  episode,
  projectRefs = [],
  defaultOpen = false,
  onEpisodeChange,
  onNotify,
  onInsertTag,
}: Props) {
  const chars = episode.characters || [];
  const [open, setOpen] = useState(defaultOpen || chars.length > 0);
  const [file, setFile] = useState<File | null>(null);
  const [name, setName] = useState("");
  const [tag, setTag] = useState("");
  const [desc, setDesc] = useState("");
  const [busy, setBusy] = useState(false);
  const [editingId, setEditingId] = useState<number | null>(null);
  const [editName, setEditName] = useState("");
  const [editTag, setEditTag] = useState("");
  const [editDesc, setEditDesc] = useState("");

  async function handleAdd() {
    if (!file) {
      onNotify("ابتدا تصویر کاراکتر را انتخاب کنید.", true);
      return;
    }
    const cleanName = name.trim();
    if (!cleanName) {
      onNotify("نام کاراکتر را وارد کنید.", true);
      return;
    }
    setBusy(true);
    try {
      const updated = await api.uploadEpisodeCharacter(episode.id, file, {
        name: cleanName,
        tag: tag.trim() || cleanName,
        description: desc.trim(),
      });
      onEpisodeChange(updated);
      setFile(null);
      setName("");
      setTag("");
      setDesc("");
      onNotify(`کاراکتر «${cleanName}» به این قسمت اضافه شد.`);
    } catch (e: unknown) {
      onNotify((e as Error).message, true);
    } finally {
      setBusy(false);
    }
  }

  async function handleSaveEdit(c: EpisodeCharacter) {
    setBusy(true);
    try {
      const updated = await api.updateEpisodeCharacter(c.id, {
        name: editName.trim() || c.name,
        tag: editTag.trim() || editName.trim() || c.tag,
        description: editDesc.trim(),
      });
      onEpisodeChange(updated);
      setEditingId(null);
      onNotify("اطلاعات کاراکتر به‌روزرسانی شد.");
    } catch (e: unknown) {
      onNotify((e as Error).message, true);
    } finally {
      setBusy(false);
    }
  }

  async function handleDelete(c: EpisodeCharacter) {
    setBusy(true);
    try {
      const updated = await api.deleteEpisodeCharacter(c.id);
      onEpisodeChange(updated);
      onNotify(`کاراکتر «${c.name}» حذف شد.`);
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
          <strong style={{ fontSize: 13.5 }}>کاراکترهای خاص این قسمت ({chars.length})</strong>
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
            <input
              type="text"
              value={name}
              onChange={(e) => setName(e.target.value)}
              placeholder="نام کاراکتر"
              style={{ minWidth: 130, flex: 1, minHeight: 34, padding: "5px 10px", fontSize: 12.5 }}
            />
            <input
              type="text"
              dir="ltr"
              value={tag}
              onChange={(e) => setTag(e.target.value)}
              placeholder="تگ (@tag)"
              style={{ minWidth: 110, width: 130, minHeight: 34, padding: "5px 10px", fontSize: 12.5 }}
            />
            <input
              type="text"
              value={desc}
              onChange={(e) => setDesc(e.target.value)}
              placeholder="توضیح کوتاه (اختیاری)"
              style={{ minWidth: 140, flex: 1.2, minHeight: 34, padding: "5px 10px", fontSize: 12.5 }}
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

          {chars.length > 0 && (
            <div className="char-cards-grid">
              {chars.map((c) => {
                const isEditing = editingId === c.id;
                const displayTag = c.tag || c.english_tag || c.name;
                return (
                  <div key={c.id} className="char-card">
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
                            <button type="button" className="sm ghost" style={{ minHeight: 26, padding: "0 6px" }} onClick={() => setEditingId(null)}>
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
                                  setEditingId(c.id);
                                  setEditName(c.name);
                                  setEditTag(c.tag || c.english_tag);
                                  setEditDesc(c.description || "");
                                }}
                              >
                                <Pencil size={12} />
                              </button>
                              <button
                                type="button"
                                className="sm ghost"
                                style={{ minHeight: 24, padding: "0 5px", color: "var(--bad)" }}
                                title="حذف کاراکتر"
                                disabled={busy}
                                onClick={() => handleDelete(c)}
                              >
                                <Trash2 size={12} />
                              </button>
                            </div>
                          </div>
                          <button
                            type="button"
                            className="char-tag-pill"
                            dir="ltr"
                            onClick={() => handleTagClick(displayTag)}
                            title="کلیک برای کپی تگ"
                          >
                            <Tag size={10} /> @{displayTag}
                          </button>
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
