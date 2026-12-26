import { useEffect, useState } from "react";
import {
  Check,
  Copy,
  Download,
  Edit3,
  Folder,
  FolderOpen,
  Layers,
  Loader2,
  MoreHorizontal,
  Pause,
  Pencil,
  Play,
  Plus,
  Search,
  Tag,
  Trash2,
  Upload,
  X,
} from "lucide-react";
import { api, Episode, EpisodeSummary, Series } from "../api";
import { ConfirmDeleteModal } from "./ConfirmDeleteModal";

interface Props {
  episodes: EpisodeSummary[];
  seriesList?: Series[];
  projectId?: number;
  activeId?: number | null;
  imagesPerPlan: number;
  initialSeriesId?: number | null;
  initialSeriesTab?: "episodes" | "settings";
  onOpen: (ep: Episode) => void;
  onDeleted: (id: number) => void;
  onRefresh: () => void;
  onSeriesRefresh?: () => void;
  onStartNewInSeries?: (seriesId: number) => void;
  onClose: () => void;
  onNotify: (msg: string, isError?: boolean) => void;
}

const STATUS_META: Record<string, { label: string; dot: string }> = {
  draft: { label: "پیش‌نویس", dot: "var(--text-muted)" },
  decoupaging: { label: "در حال دکوپاژ", dot: "var(--accent)" },
  running: { label: "در حال تولید", dot: "var(--accent)" },
  stopped: { label: "متوقف", dot: "var(--warn)" },
  done: { label: "تکمیل شده", dot: "var(--ok)" },
  failed: { label: "خطا", dot: "var(--bad)" },
};

type ViewKey = "all" | "standalone" | `series:${number}`;

export function EpisodesManager({
  episodes,
  seriesList = [],
  projectId = 1,
  activeId,
  imagesPerPlan,
  initialSeriesId,
  initialSeriesTab = "episodes",
  onOpen,
  onDeleted,
  onRefresh,
  onSeriesRefresh,
  onStartNewInSeries,
  onClose,
  onNotify,
}: Props) {
  const [view, setView] = useState<ViewKey>(
    initialSeriesId ? `series:${initialSeriesId}` : "all"
  );
  const [seriesTab, setSeriesTab] = useState<"episodes" | "settings">(
    initialSeriesId ? initialSeriesTab : "episodes"
  );
  const [query, setQuery] = useState("");
  const [statusFilter, setStatusFilter] = useState("all");

  // Inline series creator in sidebar
  const [addingSeries, setAddingSeries] = useState(false);
  const [newSeriesName, setNewSeriesName] = useState("");

  // Selected series settings form
  const activeSeriesId = view.startsWith("series:") ? Number(view.slice(7)) : null;
  const activeSeries = activeSeriesId ? seriesList.find((s) => s.id === activeSeriesId) ?? null : null;
  const [sName, setSName] = useState("");
  const [sDesc, setSDesc] = useState("");
  const [sStyle, setSStyle] = useState("");
  const [savingSeries, setSavingSeries] = useState(false);
  const [confirmDelSeries, setConfirmDelSeries] = useState<Series | null>(null);

  // Series shared asset quick upload
  const [assetFile, setAssetFile] = useState<File | null>(null);
  const [assetKind, setAssetKind] = useState<"character" | "object">("character");
  const [assetName, setAssetName] = useState("");
  const [assetTag, setAssetTag] = useState("");
  const [assetDesc, setAssetDesc] = useState("");
  const [uploadingAsset, setUploadingAsset] = useState(false);

  // Episode row interactions
  const [editingId, setEditingId] = useState<number | null>(null);
  const [editName, setEditName] = useState("");
  const [menuState, setMenuState] = useState<{ ep: EpisodeSummary; top: number; left: number } | null>(null);
  const [confirmDelEp, setConfirmDelEp] = useState<EpisodeSummary | null>(null);
  const [deleteFiles, setDeleteFiles] = useState(false);
  const [busyId, setBusyId] = useState<number | null>(null);

  useEffect(() => {
    if (activeSeries) {
      setSName(activeSeries.name || "");
      setSDesc(activeSeries.description || "");
      setSStyle(activeSeries.directing_style || "");
    }
  }, [activeSeries?.id, activeSeries?.name, activeSeries?.description, activeSeries?.directing_style]);

  useEffect(() => {
    if (activeSeriesId && !activeSeries) {
      setView("all");
      setSeriesTab("episodes");
    }
  }, [activeSeriesId, activeSeries]);

  useEffect(() => {
    if (!menuState) return;
    const close = () => setMenuState(null);
    window.addEventListener("click", close);
    window.addEventListener("scroll", close, true);
    window.addEventListener("resize", close);
    return () => {
      window.removeEventListener("click", close);
      window.removeEventListener("scroll", close, true);
      window.removeEventListener("resize", close);
    };
  }, [menuState]);

  const standaloneCount = episodes.filter((e) => !e.series_id).length;

  const filtered = episodes
    .filter((ep) => {
      if (view === "standalone" && ep.series_id) return false;
      if (activeSeriesId !== null && ep.series_id !== activeSeriesId) return false;
      if (statusFilter !== "all" && ep.status !== statusFilter) return false;
      if (query.trim()) {
        const q = query.trim().toLowerCase();
        return (
          ep.name.toLowerCase().includes(q) ||
          (ep.series_name || "").toLowerCase().includes(q) ||
          (ep.date_label || "").toLowerCase().includes(q)
        );
      }
      return true;
    })
    .sort((a, b) =>
      activeSeriesId !== null
        ? (a.episode_number ?? a.id) - (b.episode_number ?? b.id)
        : b.id - a.id
    );

  async function runAction(id: number, fn: () => Promise<void>) {
    setBusyId(id);
    try {
      await fn();
    } catch (e: unknown) {
      onNotify((e as Error).message, true);
    } finally {
      setBusyId(null);
    }
  }

  async function handleCreateSeries() {
    const nm = newSeriesName.trim();
    if (!nm) return;
    try {
      const created = await api.createSeries({ project_id: projectId, name: nm });
      setNewSeriesName("");
      setAddingSeries(false);
      onSeriesRefresh?.();
      setView(`series:${created.id}`);
      setSeriesTab("episodes");
      onNotify(`مجموعه «${created.name}» ساخته شد.`);
    } catch (e: unknown) {
      onNotify((e as Error).message, true);
    }
  }

  async function handleSaveSeries() {
    if (!activeSeries || !sName.trim()) return;
    setSavingSeries(true);
    try {
      await api.updateSeries(activeSeries.id, {
        name: sName.trim(),
        description: sDesc.trim(),
        directing_style: sStyle,
      });
      onSeriesRefresh?.();
      onRefresh();
      onNotify("تنظیمات مجموعه ذخیره شد.");
    } catch (e: unknown) {
      onNotify((e as Error).message, true);
    } finally {
      setSavingSeries(false);
    }
  }

  async function handleDeleteSeries(target: Series) {
    setSavingSeries(true);
    try {
      await api.deleteSeries(target.id);
      setConfirmDelSeries(null);
      setView("all");
      setSeriesTab("episodes");
      onSeriesRefresh?.();
      onRefresh();
      onNotify(`مجموعه «${target.name}» حذف شد (قسمت‌ها مستقل شدند).`);
    } catch (e: unknown) {
      onNotify((e as Error).message, true);
    } finally {
      setSavingSeries(false);
    }
  }

  async function handleAddSeriesAsset() {
    if (!activeSeries || !assetFile || !assetName.trim()) return;
    setUploadingAsset(true);
    try {
      await api.uploadSeriesAsset(activeSeries.id, assetFile, {
        name: assetName.trim(),
        tag: assetTag.trim() || assetName.trim(),
        kind: assetKind,
        description: assetDesc.trim(),
      });
      setAssetFile(null);
      setAssetName("");
      setAssetTag("");
      setAssetDesc("");
      onSeriesRefresh?.();
      onRefresh();
      onNotify("فایل مشترک به مجموعه اضافه شد.");
    } catch (e: unknown) {
      onNotify((e as Error).message, true);
    } finally {
      setUploadingAsset(false);
    }
  }

  async function handleDeleteSeriesAsset(aid: number, name: string) {
    try {
      await api.deleteSeriesAsset(aid);
      onSeriesRefresh?.();
      onRefresh();
      onNotify(`«${name}» حذف شد.`);
    } catch (e: unknown) {
      onNotify((e as Error).message, true);
    }
  }

  function openMenu(e: React.MouseEvent<HTMLButtonElement>, ep: EpisodeSummary) {
    e.stopPropagation();
    const rect = e.currentTarget.getBoundingClientRect();
    const menuW = 216;
    const estH = 310;
    const left = Math.max(8, Math.min(window.innerWidth - menuW - 8, rect.left));
    const top =
      rect.bottom + estH > window.innerHeight
        ? Math.max(8, rect.top - estH - 4)
        : rect.bottom + 4;
    setMenuState({ ep, top, left });
  }

  function selectView(v: ViewKey) {
    setView(v);
    setSeriesTab("episodes");
    setQuery("");
    setStatusFilter("all");
    setMenuState(null);
  }

  return (
    <div className="backdrop" onClick={onClose}>
      <div
        className="modal"
        style={{ width: "min(920px, 96vw)", height: "min(80vh, 660px)", display: "flex", flexDirection: "column" }}
        onClick={(e) => e.stopPropagation()}
      >
        <div className="modal-head">
          <div className="row" style={{ gap: 8 }}>
            <Layers size={16} color="var(--accent)" />
            <strong>مدیریت قسمت‌ها و مجموعه‌ها</strong>
          </div>
          <button type="button" className="epm-icon-btn" onClick={onClose} aria-label="بستن">
            <X size={16} />
          </button>
        </div>

        <div className="epm-shell">
          {/* Right Navigation Sidebar */}
          <aside className="epm-sidebar">
            <button
              type="button"
              className={`epm-nav-item ${view === "all" ? "active" : ""}`}
              onClick={() => selectView("all")}
            >
              <Layers size={14} />
              <span className="epm-nav-label">همه قسمت‌ها</span>
              <span className="epm-nav-count">{episodes.length}</span>
            </button>
            <button
              type="button"
              className={`epm-nav-item ${view === "standalone" ? "active" : ""}`}
              onClick={() => selectView("standalone")}
            >
              <FolderOpen size={14} />
              <span className="epm-nav-label">قسمت‌های مستقل</span>
              <span className="epm-nav-count">{standaloneCount}</span>
            </button>

            <div className="epm-nav-divider" />

            <div className="epm-nav-group-head">
              <span>مجموعه‌ها</span>
              <button
                type="button"
                className="epm-icon-btn"
                style={{ width: 22, height: 22 }}
                title="ساخت مجموعه جدید"
                onClick={() => setAddingSeries((v) => !v)}
              >
                <Plus size={13} />
              </button>
            </div>

            {addingSeries && (
              <div style={{ display: "flex", flexDirection: "column", gap: 6, marginBottom: 6 }}>
                <input
                  type="text"
                  placeholder="نام مجموعه..."
                  value={newSeriesName}
                  onChange={(e) => setNewSeriesName(e.target.value)}
                  onKeyDown={(e) => {
                    if (e.key === "Enter") handleCreateSeries();
                    if (e.key === "Escape") setAddingSeries(false);
                  }}
                  style={{ minHeight: 30, padding: "4px 8px", fontSize: 12.5 }}
                  autoFocus
                />
                <div className="row" style={{ gap: 4 }}>
                  <button
                    type="button"
                    className="sm primary"
                    style={{ flex: 1, minHeight: 26, fontSize: 11.5 }}
                    disabled={!newSeriesName.trim()}
                    onClick={handleCreateSeries}
                  >
                    ساخت
                  </button>
                  <button
                    type="button"
                    className="sm ghost"
                    style={{ minHeight: 26, padding: "0 7px", fontSize: 11.5 }}
                    onClick={() => {
                      setAddingSeries(false);
                      setNewSeriesName("");
                    }}
                  >
                    لغو
                  </button>
                </div>
              </div>
            )}

            {seriesList.length === 0 ? (
              <div className="muted" style={{ fontSize: 11.5, padding: "6px 8px" }}>
                هنوز مجموعه‌ای ساخته نشده است.
              </div>
            ) : (
              seriesList.map((s) => (
                <button
                  key={s.id}
                  type="button"
                  className={`epm-nav-item ${view === `series:${s.id}` ? "active" : ""}`}
                  onClick={() => selectView(`series:${s.id}`)}
                >
                  <Folder size={14} color={view === `series:${s.id}` ? "var(--accent)" : undefined} />
                  <span className="epm-nav-label">{s.name}</span>
                  <span className="epm-nav-count">{s.episode_count}</span>
                </button>
              ))
            )}
          </aside>

          {/* Left Main Content Pane */}
          <div className="epm-main">
            {activeSeries ? (
              <div className="epm-series-head">
                <div style={{ minWidth: 0 }}>
                  <strong style={{ fontSize: 15 }}>{activeSeries.name}</strong>
                  <div className="muted" style={{ fontSize: 12, marginTop: 2 }}>
                    {activeSeries.episode_count} قسمت · {activeSeries.assets.length} مشترک
                  </div>
                </div>
                <div className="row" style={{ gap: 8, flexWrap: "wrap" }}>
                  <div className="segmented" style={{ padding: 2 }}>
                    <button
                      type="button"
                      className={seriesTab === "episodes" ? "active" : ""}
                      style={{ minHeight: 28, padding: "0 10px", fontSize: 12 }}
                      onClick={() => setSeriesTab("episodes")}
                    >
                      قسمت‌ها
                    </button>
                    <button
                      type="button"
                      className={seriesTab === "settings" ? "active" : ""}
                      style={{ minHeight: 28, padding: "0 10px", fontSize: 12 }}
                      onClick={() => setSeriesTab("settings")}
                    >
                      تنظیمات و کاراکترها
                    </button>
                  </div>
                  {onStartNewInSeries && (
                    <button
                      type="button"
                      className="sm primary"
                      style={{ minHeight: 32 }}
                      onClick={() => {
                        onStartNewInSeries(activeSeries.id);
                        onClose();
                      }}
                    >
                      <Plus size={13} /> قسمت جدید
                    </button>
                  )}
                </div>
              </div>
            ) : (
              <div className="epm-toolbar">
                <div style={{ position: "relative", flex: 1, minWidth: 160 }}>
                  <Search
                    size={14}
                    style={{
                      position: "absolute",
                      right: 10,
                      top: "50%",
                      transform: "translateY(-50%)",
                      color: "var(--text-muted)",
                    }}
                  />
                  <input
                    type="text"
                    placeholder="جستجوی قسمت..."
                    value={query}
                    onChange={(e) => setQuery(e.target.value)}
                    style={{ paddingRight: 32, minHeight: 34, fontSize: 13 }}
                  />
                </div>
                <select
                  style={{ width: 145, minHeight: 34, fontSize: 12.5 }}
                  value={statusFilter}
                  onChange={(e) => setStatusFilter(e.target.value)}
                >
                  <option value="all">همه وضعیت‌ها</option>
                  <option value="draft">پیش‌نویس</option>
                  <option value="running">در حال تولید</option>
                  <option value="stopped">متوقف</option>
                  <option value="done">تکمیل شده</option>
                  <option value="failed">دارای خطا</option>
                </select>
              </div>
            )}

            {activeSeries && seriesTab === "settings" ? (
              <div className="epm-settings-scroll">
                <div className="grid-2" style={{ gap: 12 }}>
                  <div className="field" style={{ margin: 0 }}>
                    <label>نام مجموعه</label>
                    <input
                      type="text"
                      value={sName}
                      onChange={(e) => setSName(e.target.value)}
                    />
                  </div>
                  <div className="field" style={{ margin: 0 }}>
                    <label>سبک کارگردانی پیش‌فرض</label>
                    <select value={sStyle} onChange={(e) => setSStyle(e.target.value)}>
                      <option value="">ارث از پروژه</option>
                      <option value="smart">هوشمند و تطبیقی</option>
                      <option value="balanced">متعادل</option>
                      <option value="literal">وفادار به متن</option>
                      <option value="ironic">طنز و تضاد</option>
                    </select>
                  </div>
                </div>

                <div className="field" style={{ margin: 0 }}>
                  <label>خلاصه و زمینه داستانی مجموعه (برای پیوستگی پرامپت همه قسمت‌ها)</label>
                  <textarea
                    rows={3}
                    placeholder="مثلاً: انیمیشن طنز تاریخی درباره کشف آمریکا، فضای رنگ گرم و لحن کنایه‌آمیز..."
                    value={sDesc}
                    onChange={(e) => setSDesc(e.target.value)}
                  />
                </div>

                <div className="row" style={{ justifyContent: "flex-end" }}>
                  <button
                    type="button"
                    className="sm primary"
                    disabled={savingSeries || !sName.trim()}
                    onClick={handleSaveSeries}
                  >
                    {savingSeries ? <Loader2 size={13} className="spin" /> : <Check size={13} />}
                    ذخیره تنظیمات
                  </button>
                </div>

                <div className="epm-section-sep" />

                <div style={{ display: "flex", flexDirection: "column", gap: 10 }}>
                  <strong style={{ fontSize: 13.5 }}>
                    کاراکترها و آبجکت‌های مشترک ({activeSeries.assets.length})
                  </strong>
                  <div className="char-upload-row">
                    <label className="btn-link sm" style={{ cursor: "pointer", whiteSpace: "nowrap" }}>
                      <Upload size={13} />
                      {assetFile ? assetFile.name.slice(0, 14) : "تصویر"}
                      <input
                        type="file"
                        accept="image/*,.png,.jpg,.jpeg,.webp"
                        hidden
                        onChange={(e) => {
                          const f = e.target.files?.[0] || null;
                          setAssetFile(f);
                          if (f && !assetName.trim()) {
                            setAssetName(f.name.replace(/\.[^.]+$/, ""));
                          }
                          e.currentTarget.value = "";
                        }}
                      />
                    </label>
                    <select
                      value={assetKind}
                      onChange={(e) => setAssetKind(e.target.value as "character" | "object")}
                      style={{ width: "auto", minWidth: 84, minHeight: 32, padding: "3px 6px", fontSize: 12 }}
                    >
                      <option value="character">کاراکتر</option>
                      <option value="object">آبجکت</option>
                    </select>
                    <input
                      type="text"
                      placeholder="نام"
                      value={assetName}
                      onChange={(e) => setAssetName(e.target.value)}
                      style={{ minWidth: 100, flex: 1, minHeight: 32, padding: "4px 8px", fontSize: 12.5 }}
                    />
                    <input
                      type="text"
                      dir="ltr"
                      placeholder="@tag"
                      value={assetTag}
                      onChange={(e) => setAssetTag(e.target.value)}
                      style={{ minWidth: 88, width: 104, minHeight: 32, padding: "4px 8px", fontSize: 12.5 }}
                    />
                    <input
                      type="text"
                      placeholder="توضیح کوتاه"
                      value={assetDesc}
                      onChange={(e) => setAssetDesc(e.target.value)}
                      style={{ minWidth: 110, flex: 1, minHeight: 32, padding: "4px 8px", fontSize: 12.5 }}
                    />
                    <button
                      type="button"
                      className="sm primary"
                      disabled={uploadingAsset || !assetFile || !assetName.trim()}
                      onClick={handleAddSeriesAsset}
                    >
                      {uploadingAsset ? <Loader2 size={13} className="spin" /> : <Plus size={13} />}
                      افزودن
                    </button>
                  </div>

                  {activeSeries.assets.length > 0 && (
                    <div className="char-cards-grid">
                      {activeSeries.assets.map((sa) => {
                        const displayTag = sa.tag || sa.english_tag || sa.name;
                        return (
                          <div key={sa.id} className="char-card">
                            <div className="char-thumb">
                              {sa.url ? <img src={sa.url} alt={sa.name} /> : <span className="muted">—</span>}
                            </div>
                            <div className="char-meta">
                              <div className="spread" style={{ gap: 4 }}>
                                <strong style={{ fontSize: 12.5 }}>{sa.name}</strong>
                                <button
                                  type="button"
                                  className="epm-icon-btn"
                                  style={{ width: 22, height: 22, color: "var(--bad)" }}
                                  title="حذف"
                                  onClick={() => handleDeleteSeriesAsset(sa.id, sa.name)}
                                >
                                  <Trash2 size={12} />
                                </button>
                              </div>
                              <div className="row" style={{ gap: 4, flexWrap: "wrap" }}>
                                <span className="char-tag-pill" dir="ltr">
                                  <Tag size={10} /> @{displayTag}
                                </span>
                                <span className={`series-asset-badge ${sa.kind === "object" ? "is-object" : ""}`}>
                                  {sa.kind === "object" ? "آبجکت" : "کاراکتر"}
                                </span>
                              </div>
                              {sa.description && (
                                <span className="muted" style={{ fontSize: 11 }}>{sa.description}</span>
                              )}
                            </div>
                          </div>
                        );
                      })}
                    </div>
                  )}
                </div>

                <div className="epm-danger-zone">
                  <div>
                    <strong style={{ fontSize: 13, color: "var(--bad)" }}>حذف مجموعه</strong>
                    <div className="muted" style={{ fontSize: 11.5, marginTop: 2 }}>
                      قسمت‌های داخل این مجموعه حذف نمی‌شوند و به حالت مستقل برمی‌گردند.
                    </div>
                  </div>
                  <button
                    type="button"
                    className="sm bad-btn active"
                    disabled={savingSeries}
                    onClick={() => setConfirmDelSeries(activeSeries)}
                  >
                    <Trash2 size={13} /> حذف «{activeSeries.name}»
                  </button>
                </div>
              </div>
            ) : (
              <>
                {activeSeries && activeSeries.episode_count > 4 && (
                  <div className="epm-toolbar" style={{ marginBottom: 8 }}>
                    <div style={{ position: "relative", flex: 1 }}>
                      <Search
                        size={14}
                        style={{
                          position: "absolute",
                          right: 10,
                          top: "50%",
                          transform: "translateY(-50%)",
                          color: "var(--text-muted)",
                        }}
                      />
                      <input
                        type="text"
                        placeholder="جستجو در این مجموعه..."
                        value={query}
                        onChange={(e) => setQuery(e.target.value)}
                        style={{ paddingRight: 32, minHeight: 32, fontSize: 12.5 }}
                      />
                    </div>
                  </div>
                )}

                {filtered.length === 0 ? (
                  <div className="epm-empty">
                    <span className="muted" style={{ fontSize: 13 }}>
                      {activeSeries
                        ? "هنوز قسمتی در این مجموعه نیست."
                        : "قسمتی مطابق این فیلتر یافت نشد."}
                    </span>
                    {activeSeries && onStartNewInSeries && (
                      <button
                        type="button"
                        className="sm primary"
                        onClick={() => {
                          onStartNewInSeries(activeSeries.id);
                          onClose();
                        }}
                      >
                        <Plus size={13} /> ساخت اولین قسمت
                      </button>
                    )}
                  </div>
                ) : (
                  <div className="epm-list">
                    {filtered.map((ep) => {
                      const st = STATUS_META[ep.status] || { label: ep.status, dot: "var(--text-muted)" };
                      const isBusy = busyId === ep.id;
                      const plans = ep.plan_count ?? 0;
                      const imgs = ep.image_count ?? 0;
                      const done = ep.done_count ?? 0;
                      const isEditing = editingId === ep.id;
                      return (
                        <div
                          key={ep.id}
                          className={`epm-row ${activeId === ep.id ? "is-active" : ""}`}
                          onClick={() => {
                            if (isEditing || isBusy) return;
                            runAction(ep.id, async () => {
                              onOpen(await api.getEpisode(ep.id));
                              onClose();
                            });
                          }}
                        >
                          <div className="epm-row-main">
                            {isEditing ? (
                              <div className="row" style={{ gap: 4, flexWrap: "nowrap" }} onClick={(e) => e.stopPropagation()}>
                                <input
                                  type="text"
                                  value={editName}
                                  onChange={(e) => setEditName(e.target.value)}
                                  onKeyDown={(e) => {
                                    if (e.key === "Enter" && editName.trim()) {
                                      runAction(ep.id, async () => {
                                        const updated = await api.renameEpisode(ep.id, editName.trim());
                                        setEditingId(null);
                                        onRefresh();
                                        if (activeId === ep.id) onOpen(updated);
                                        onNotify("نام قسمت به‌روزرسانی شد.");
                                      });
                                    } else if (e.key === "Escape") {
                                      setEditingId(null);
                                    }
                                  }}
                                  autoFocus
                                  style={{ padding: "4px 8px", minHeight: 28, fontSize: 13, maxWidth: 280 }}
                                />
                                <button
                                  type="button"
                                  className="epm-icon-btn"
                                  style={{ color: "var(--ok)" }}
                                  disabled={isBusy || !editName.trim()}
                                  onClick={() =>
                                    runAction(ep.id, async () => {
                                      const updated = await api.renameEpisode(ep.id, editName.trim());
                                      setEditingId(null);
                                      onRefresh();
                                      if (activeId === ep.id) onOpen(updated);
                                      onNotify("نام قسمت به‌روزرسانی شد.");
                                    })
                                  }
                                >
                                  <Check size={14} />
                                </button>
                                <button type="button" className="epm-icon-btn" onClick={() => setEditingId(null)}>
                                  <X size={14} />
                                </button>
                              </div>
                            ) : (
                              <>
                                <div className="epm-row-title">
                                  <strong>{ep.name}</strong>
                                  {view === "all" && ep.series_name && (
                                    <span className="series-asset-badge">{ep.series_name}</span>
                                  )}
                                </div>
                                <div className="epm-row-meta">
                                  <span className="epm-status">
                                    <span className="epm-status-dot" style={{ background: st.dot }} />
                                    {st.label}
                                  </span>
                                  <span>·</span>
                                  <span>{plans} پلان</span>
                                  {imgs > 0 && (
                                    <>
                                      <span>·</span>
                                      <span>{done}/{imgs} تصویر</span>
                                    </>
                                  )}
                                  {ep.audio_sec ? (
                                    <>
                                      <span>·</span>
                                      <span>{Math.round(ep.audio_sec)} ثانیه</span>
                                    </>
                                  ) : null}
                                  {ep.date_label && (
                                    <>
                                      <span>·</span>
                                      <span dir="ltr">{ep.date_label}</span>
                                    </>
                                  )}
                                </div>
                              </>
                            )}
                          </div>

                          <div className="row" style={{ gap: 4, flexShrink: 0 }} onClick={(e) => e.stopPropagation()}>
                            {ep.status === "running" && (
                              <button
                                type="button"
                                className="epm-icon-btn"
                                disabled={isBusy}
                                title="توقف صف این قسمت"
                                onClick={() =>
                                  runAction(ep.id, async () => {
                                    await api.stopEpisode(ep.id);
                                    onRefresh();
                                    onNotify("تولید این قسمت متوقف شد.");
                                  })
                                }
                              >
                                <Pause size={14} />
                              </button>
                            )}
                            {ep.status === "stopped" && (
                              <button
                                type="button"
                                className="epm-icon-btn"
                                disabled={isBusy}
                                title="ادامه تولید تصاویر"
                                onClick={() =>
                                  runAction(ep.id, async () => {
                                    await api.startEpisode(ep.id, imagesPerPlan);
                                    onRefresh();
                                    onNotify("تولید تصاویر ادامه یافت.");
                                  })
                                }
                              >
                                <Play size={14} />
                              </button>
                            )}
                            <button
                              type="button"
                              className="epm-icon-btn"
                              disabled={isBusy}
                              title="بیشتر"
                              aria-label="عملیات قسمت"
                              onClick={(e) => openMenu(e, ep)}
                            >
                              {isBusy ? <Loader2 size={14} className="spin" /> : <MoreHorizontal size={15} />}
                            </button>
                          </div>
                        </div>
                      );
                    })}
                  </div>
                )}
              </>
            )}
          </div>
        </div>
      </div>

      {/* Fixed-position action popover menu */}
      {menuState && (
        <div
          className="acct-menu-popover"
          style={{ position: "fixed", top: menuState.top, left: menuState.left, width: 216, zIndex: 1100 }}
          onClick={(e) => e.stopPropagation()}
        >
          <button
            type="button"
            className="acct-menu-item"
            disabled={menuState.ep.status === "running"}
            onClick={() => {
              const target = menuState.ep;
              setMenuState(null);
              setEditingId(target.id);
              setEditName(target.name);
            }}
          >
            <Pencil size={13} /> تغییر نام
          </button>

          {menuState.ep.status !== "draft" && menuState.ep.status !== "decoupaging" && (
            <button
              type="button"
              className="acct-menu-item"
              onClick={() => {
                const target = menuState.ep;
                setMenuState(null);
                runAction(target.id, async () => {
                  const drafted = await api.editEpisode(target.id);
                  onRefresh();
                  onOpen(drafted);
                  onClose();
                });
              }}
            >
              <Edit3 size={13} /> ویرایش دکوپاژ
            </button>
          )}

          <button
            type="button"
            className="acct-menu-item"
            onClick={() => {
              const target = menuState.ep;
              setMenuState(null);
              runAction(target.id, async () => {
                const dup = await api.duplicateEpisode(target.id);
                onRefresh();
                onSeriesRefresh?.();
                onOpen(dup);
                onClose();
                onNotify("کپی قسمت ساخته شد.");
              });
            }}
          >
            <Copy size={13} /> کپی قسمت
          </button>

          <a
            className="acct-menu-item"
            href={api.decoupageTxtUrl(menuState.ep.id)}
            download
            onClick={() => setMenuState(null)}
            style={{ textDecoration: "none" }}
          >
            <Download size={13} /> دانلود متن دکوپاژ
          </a>

          <button
            type="button"
            className="acct-menu-item"
            onClick={() => {
              const target = menuState.ep;
              setMenuState(null);
              runAction(target.id, async () => {
                const r = await api.openFolder(target.id);
                if (!r.ok) onNotify(`مسیر پوشه: ${r.folder}`);
              });
            }}
          >
            <FolderOpen size={13} /> باز کردن پوشه
          </button>

          {seriesList.length > 0 && (
            <>
              <div className="acct-menu-sep" />
              <div className="muted" style={{ fontSize: 10.5, padding: "2px 10px 4px", fontWeight: 600 }}>
                انتقال به مجموعه
              </div>
              <button
                type="button"
                className="acct-menu-item"
                onClick={() => {
                  const target = menuState.ep;
                  setMenuState(null);
                  if (!target.series_id) return;
                  runAction(target.id, async () => {
                    const updated = await api.updateEpisode(target.id, { series_id: 0 });
                    onRefresh();
                    onSeriesRefresh?.();
                    if (activeId === target.id) onOpen(updated);
                    onNotify("قسمت از مجموعه خارج شد.");
                  });
                }}
              >
                <span style={{ width: 13, display: "inline-flex" }}>
                  {!menuState.ep.series_id && <Check size={12} color="var(--accent)" />}
                </span>
                مستقل (بدون مجموعه)
              </button>
              {seriesList.map((s) => (
                <button
                  key={s.id}
                  type="button"
                  className="acct-menu-item"
                  onClick={() => {
                    const target = menuState.ep;
                    setMenuState(null);
                    if (target.series_id === s.id) return;
                    runAction(target.id, async () => {
                      const updated = await api.updateEpisode(target.id, { series_id: s.id });
                      onRefresh();
                      onSeriesRefresh?.();
                      if (activeId === target.id) onOpen(updated);
                      onNotify(`قسمت به «${s.name}» منتقل شد.`);
                    });
                  }}
                >
                  <span style={{ width: 13, display: "inline-flex" }}>
                    {menuState.ep.series_id === s.id && <Check size={12} color="var(--accent)" />}
                  </span>
                  {s.name}
                </button>
              ))}
            </>
          )}

          <div className="acct-menu-sep" />
          <button
            type="button"
            className="acct-menu-item is-danger"
            disabled={menuState.ep.status === "running"}
            onClick={() => {
              const target = menuState.ep;
              setMenuState(null);
              setDeleteFiles(false);
              setConfirmDelEp(target);
            }}
          >
            <Trash2 size={13} /> حذف قسمت
          </button>
        </div>
      )}

      {confirmDelEp && (
        <ConfirmDeleteModal
          title={confirmDelEp.name}
          itemLabel="قسمت"
          extraWarning={deleteFiles ? "پوشه و تصاویر این قسمت روی دیسک نیز حذف می‌شوند." : undefined}
          optionLabel="حذف پوشه و تصاویر روی دیسک هنگام حذف"
          optionChecked={deleteFiles}
          onOptionChange={setDeleteFiles}
          steps={2}
          busy={busyId === confirmDelEp.id}
          onCancel={() => setConfirmDelEp(null)}
          onConfirm={() =>
            runAction(confirmDelEp.id, async () => {
              const target = confirmDelEp;
              await api.delEpisode(target.id, deleteFiles);
              setConfirmDelEp(null);
              onDeleted(target.id);
              onRefresh();
              onSeriesRefresh?.();
              onNotify(deleteFiles ? "قسمت و پوشه فایل‌ها حذف شدند." : "قسمت از فهرست حذف شد.");
            })
          }
        />
      )}

      {confirmDelSeries && (
        <ConfirmDeleteModal
          title={confirmDelSeries.name}
          itemLabel="مجموعه"
          extraWarning="قسمت‌های این مجموعه حذف نمی‌شوند و به حالت مستقل برمی‌گردند."
          steps={2}
          busy={savingSeries}
          onCancel={() => setConfirmDelSeries(null)}
          onConfirm={() => handleDeleteSeries(confirmDelSeries)}
        />
      )}
    </div>
  );
}
