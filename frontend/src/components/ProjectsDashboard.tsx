import { useState } from "react";
import {
  Activity,
  Camera,
  Check,
  Clock,
  ExternalLink,
  FolderOpen,
  Layers,
  Loader2,
  Moon,
  Pause,
  Play,
  Plus,
  Settings as SettingsIcon,
  Sparkles,
  Sun,
  Trash2,
  Users,
  X,
} from "lucide-react";
import { Account, api, DirectingStyle, Project, QueueStatus, Settings } from "../api";
import { AspectRatioIcon, AspectRatioPicker, ProviderMark } from "./ProviderIcons";

interface Props {
  projects: Project[];
  accounts: Account[];
  settings: Settings | null;
  queue: QueueStatus | null;
  countdown: string | null;
  toast: { msg: string; error?: boolean } | null;
  theme: "dark" | "light";
  onToggleTheme: () => void;
  onShowWelcome: () => void;
  onDismissToast: () => void;
  onSelectProject: (id: number) => void;
  onOpenSettings: (tab?: "accounts") => void;
  onOpenHealth: () => void;
  onRefresh: () => Promise<void>;
  onNotify: (msg: string, isError?: boolean) => void;
}

export function ProjectsDashboard({
  projects,
  accounts,
  settings,
  queue,
  countdown,
  toast,
  theme,
  onToggleTheme,
  onShowWelcome,
  onDismissToast,
  onSelectProject,
  onOpenSettings,
  onOpenHealth,
  onRefresh,
  onNotify,
}: Props) {
  const [modalMode, setModalMode] = useState<"create" | "edit" | null>(null);
  const [editingProject, setEditingProject] = useState<Project | null>(null);
  const [name, setName] = useState("");
  const [description, setDescription] = useState("");
  const [englishSlug, setEnglishSlug] = useState("");
  const [aspectRatio, setAspectRatio] = useState("16:9");
  const [projWidth, setProjWidth] = useState(1920);
  const [projHeight, setProjHeight] = useState(1080);
  const [outputDir, setOutputDir] = useState("");
  const [imagesPerPlan, setImagesPerPlan] = useState(2);
  const [crop169, setCrop169] = useState(true);
  const [wordsPerSec, setWordsPerSec] = useState(2.5);
  const [allowedAccounts, setAllowedAccounts] = useState<number[]>([]);
  const [directingStyle, setDirectingStyle] = useState<DirectingStyle>("balanced");
  const [textProvider, setTextProvider] = useState<string>("");
  const [imageProvider, setImageProvider] = useState<string>("");
  const [cloneFromId, setCloneFromId] = useState<string>("");
  const [coverFile, setCoverFile] = useState<File | null>(null);
  const [coverPreview, setCoverPreview] = useState<string | null>(null);
  const [pickingFolder, setPickingFolder] = useState(false);
  const [busy, setBusy] = useState(false);

  async function browseOutputDir() {
    setPickingFolder(true);
    try {
      const res = await api.pickFolder(outputDir || settings?.output_dir, "انتخاب پوشه ذخیره پروژه");
      if (!res.cancelled && res.path) {
        setOutputDir(res.path);
      }
    } catch (e: unknown) {
      onNotify((e as Error).message, true);
    } finally {
      setPickingFolder(false);
    }
  }

  function openCreate() {
    setEditingProject(null);
    setName("");
    setDescription("");
    setEnglishSlug("");
    setAspectRatio("16:9");
    setProjWidth(1920);
    setProjHeight(1080);
    setOutputDir("");
    setImagesPerPlan(settings?.images_per_plan ?? 2);
    setCrop169(settings?.crop_16_9 ?? true);
    setWordsPerSec(settings?.words_per_sec ?? 2.5);
    setAllowedAccounts([]);
    setDirectingStyle("balanced");
    setTextProvider("");
    setImageProvider("");
    setCloneFromId("");
    setCoverFile(null);
    setCoverPreview(null);
    setModalMode("create");
  }

  function handleModalCoverChange(file?: File | null) {
    if (!file) return;
    setCoverFile(file);
    setCoverPreview(URL.createObjectURL(file));
  }

  function toggleAccount(aid: number) {
    setAllowedAccounts((prev) => (prev.includes(aid) ? prev.filter((id) => id !== aid) : [...prev, aid]));
  }

  async function submitForm() {
    if (!name.trim()) {
      onNotify("نام پروژه را وارد کنید.", true);
      return;
    }
    setBusy(true);
    try {
      if (modalMode === "create") {
        const created = await api.createProject({
          name: name.trim(),
          description: description.trim(),
          english_slug: englishSlug.trim() || undefined,
          aspect_ratio: aspectRatio,
          width: projWidth,
          height: projHeight,
          output_dir: outputDir.trim() || undefined,
          images_per_plan: imagesPerPlan,
          crop_16_9: crop169,
          words_per_sec: wordsPerSec,
          allowed_accounts: allowedAccounts,
          directing_style: directingStyle,
          text_provider: textProvider || null,
          image_provider: imageProvider || null,
          clone_from_id: cloneFromId ? Number(cloneFromId) : null,
        });
        if (coverFile) {
          await api.uploadProjectCover(created.id, coverFile);
        }
        await onRefresh();
        setModalMode(null);
        onNotify(`پروژه «${created.name}» ساخته شد.`);
        onSelectProject(created.id);
      } else if (modalMode === "edit" && editingProject) {
        await api.updateProject(editingProject.id, {
          name: name.trim(),
          description: description.trim(),
          english_slug: englishSlug.trim() || undefined,
          aspect_ratio: aspectRatio,
          width: projWidth,
          height: projHeight,
          output_dir: outputDir.trim() || undefined,
          images_per_plan: imagesPerPlan,
          crop_16_9: crop169,
          words_per_sec: wordsPerSec,
          allowed_accounts: allowedAccounts,
          directing_style: directingStyle,
          text_provider: textProvider || null,
          image_provider: imageProvider || null,
        });
        if (coverFile) {
          await api.uploadProjectCover(editingProject.id, coverFile);
        }
        await onRefresh();
        setModalMode(null);
        onNotify("تنظیمات پروژه ذخیره شد.");
      }
    } catch (e: unknown) {
      onNotify((e as Error).message, true);
    } finally {
      setBusy(false);
    }
  }

  async function removeProject(p: Project) {
    if (projects.length <= 1) {
      onNotify("حداقل یک پروژه باید باقی بماند.", true);
      return;
    }
    if (!confirm(`آیا پروژه «${p.name}» و تمام قسمت‌های ثبت‌شده آن از فهرست حذف شوند؟`)) return;
    try {
      await api.deleteProject(p.id);
      await onRefresh();
      onNotify(`پروژه «${p.name}» حذف شد.`);
    } catch (e: unknown) {
      onNotify((e as Error).message, true);
    }
  }

  const loggedInWebCount = accounts.filter((a) => a.kind === "web" && Boolean(a.enabled) && a.logged_in === 1).length;
  const watchingWebCount = accounts.filter((a) => a.kind === "web" && Boolean(a.watching_login)).length;

  const projectImageProvider = (p: Project): string => p.image_provider || settings?.provider || "web";

  return (
    <div className="app-shell">
      <header className="topbar">
        <div className="brand" style={{ cursor: "pointer" }} onClick={onShowWelcome} title="بازگشت به صفحه ورود">
          <img src="/logo.png" className="brand-logo" alt="استودیو انیمیشن" />
          <span>استودیو انیمیشن</span>
        </div>

        <div className="topbar-actions">
          {queue && queue.state !== "idle" && (
            <span className={`pill ${queue.state}`} style={{ cursor: "pointer" }} onClick={onOpenHealth} title="مشاهده گزارش زنده صف">
              {queue.state === "running" && (
                <>
                  <Loader2 size={13} className="spin" />
                  {queue.workers && queue.workers.length > 1
                    ? `${queue.workers.length} ورکر فعال در پس‌زمینه`
                    : queue.current
                    ? `${queue.current.project_name ? `${queue.current.project_name} · ` : ""}پلان ${queue.current.plan}`
                    : "در حال اجرا"}
                </>
              )}
              {queue.state === "waiting" && (
                <>
                  <Clock size={13} /> انتظار محدودیت {countdown || ""}
                </>
              )}
              {queue.state === "paused" && <>صف متوقف</>}
            </span>
          )}

          {queue && queue.state !== "idle" && (
            <button
              className="sm"
              onClick={() => (queue.state === "paused" ? api.resumeQueue() : api.pauseQueue()).then(onRefresh)}
            >
              {queue.state === "paused" ? <Play size={13} /> : <Pause size={13} />}
            </button>
          )}

          <button
            className={`sm ${loggedInWebCount === 0 && watchingWebCount === 0 ? "primary" : ""}`}
            onClick={() => onOpenSettings("accounts")}
            title="مدیریت اکانت‌ها و ورود با ایمیل"
          >
            {watchingWebCount > 0 ? (
              <Loader2 size={14} className="spin" />
            ) : (
              <Users size={14} />
            )}
            {watchingWebCount > 0
              ? "در انتظار ورود..."
              : loggedInWebCount > 0
              ? `اکانت‌ها (${loggedInWebCount} متصل)`
              : "اتصال اکانت ChatGPT"}
          </button>

          <button
            className="sm ghost"
            onClick={onOpenHealth}
            title="گزارش زنده و سلامت سیستم"
            aria-label="گزارش زنده و سلامت سیستم"
          >
            <Activity size={15} />
          </button>

          <button
            className="sm ghost"
            onClick={onToggleTheme}
            title={theme === "dark" ? "تغییر به تم روشن" : "تغییر به تم تاریک"}
            aria-label="تغییر تم"
          >
            {theme === "dark" ? <Sun size={15} /> : <Moon size={15} />}
          </button>

          <button className="sm" onClick={() => onOpenSettings()}>
            <SettingsIcon size={15} /> تنظیمات
          </button>
        </div>
      </header>

      <div className="dashboard-container">
        {toast && (
          <div className={`banner ${toast.error ? "error" : ""}`} style={{ marginBottom: 16 }}>
            <span>{toast.msg}</span>
            <button className="sm ghost" onClick={onDismissToast}>بستن</button>
          </div>
        )}

        <div className="spread" style={{ marginBottom: 20 }}>
          <h2 style={{ margin: 0, fontSize: 24, fontWeight: 800, letterSpacing: "-0.02em" }}>پروژه‌ها</h2>
          <button className="primary" onClick={openCreate}>
            <Plus size={16} /> پروژه جدید
          </button>
        </div>

        <div className="projects-grid">
          {projects.map((p) => {
            const effProv = projectImageProvider(p);
            return (
              <div key={p.id} className="project-poster-card" onClick={() => onSelectProject(p.id)}>
                {p.cover_url ? (
                  <img className="poster-bg" src={p.cover_url} alt={p.name} />
                ) : (
                  <div className="poster-fallback">
                    <img src="/logo.png" alt="" />
                  </div>
                )}
                <div className="poster-scrim" />

                <div className="poster-top">
                  <div className="row" style={{ gap: 8 }}>
                    {p.running_count > 0 && (
                      <span className="pill running" style={{ background: "rgba(9,13,20,0.78)", color: "#fff" }}>
                        <Loader2 size={12} className="spin" /> {p.running_count} در حال تولید
                      </span>
                    )}
                    {p.has_style_playbook && p.style_playbook_enabled && (
                      <span className="poster-chip" title="کتابچه سبک فعال">
                        <Sparkles size={11.5} /> سبک آموخته‌شده
                      </span>
                    )}
                  </div>

                  {projects.length > 1 && (
                    <div className="poster-hover-actions" onClick={(e) => e.stopPropagation()}>
                      <button
                        type="button"
                        className="project-cover-btn"
                        title="حذف پروژه"
                        onClick={() => removeProject(p)}
                      >
                        <Trash2 size={12.5} />
                      </button>
                    </div>
                  )}
                </div>

                <div className="poster-bottom">
                  <div className="poster-title">{p.name}</div>
                  <div className="poster-meta">
                    <div className="row" style={{ gap: 6 }}>
                      <span className="poster-chip">
                        <Layers size={12} /> {p.episode_count} قسمت{p.done_count > 0 ? ` · ${p.done_count} تکمیل` : ""}
                      </span>
                      <span className="poster-chip" dir="ltr">
                        <ProviderMark provider={effProv} size={13} />
                      </span>
                      <span
                        className="poster-chip"
                        dir="ltr"
                        style={{ unicodeBidi: "isolate" }}
                        title={`ابعاد خروجی: \u2066${p.width || 1920}×${p.height || 1080}\u2069`}
                      >
                        <AspectRatioIcon aspectRatio={p.aspect_ratio || "16:9"} width={p.width} height={p.height} size={13} />
                        <span dir="ltr" style={{ unicodeBidi: "isolate" }}>
                          {p.aspect_ratio === "custom" ? `${p.width || 1920}×${p.height || 1080}` : p.aspect_ratio || "16:9"}
                        </span>
                      </span>
                    </div>
                    <span className="poster-enter">ورود ←</span>
                  </div>
                </div>
              </div>
            );
          })}
        </div>
      </div>

      {modalMode && (
        <div className="backdrop" onClick={() => setModalMode(null)}>
          <div className="modal" style={{ width: "min(640px, 100%)" }} onClick={(e) => e.stopPropagation()}>
            <div className="modal-head">
              <strong>{modalMode === "create" ? "ساخت پروژه جدید" : `ویرایش پروژه: ${editingProject?.name}`}</strong>
              <button className="sm ghost" onClick={() => setModalMode(null)}>
                <X size={16} />
              </button>
            </div>
            <div className="modal-body">
              <div className="grid-2">
                <div className="field">
                  <label>نام پروژه</label>
                  <input
                    type="text"
                    placeholder="مثلاً: کانال تاریخ، داستان کودکان، ..."
                    value={name}
                    onChange={(e) => setName(e.target.value)}
                  />
                </div>
                <div className="field">
                  <label>توضیح کوتاه (اختیاری)</label>
                  <input
                    type="text"
                    placeholder="سبک یا هدف این پروژه"
                    value={description}
                    onChange={(e) => setDescription(e.target.value)}
                  />
                </div>
              </div>

              <div className="field">
                <label>نام انگلیسی پروژه برای فایل رفرنس‌ها (اختیاری — در صورت خالی بودن خودکار از نام پروژه ساخته می‌شود)</label>
                <input
                  className="mono"
                  type="text"
                  placeholder="مثلاً: history_channel (فایل رفرنس: history_channel_1.png)"
                  value={englishSlug}
                  onChange={(e) => setEnglishSlug(e.target.value)}
                />
              </div>

              <div className="field">
                <label>
                  ابعاد و نسبت تصویر پروژه (
                  <span dir="ltr" style={{ unicodeBidi: "isolate" }}>
                    {projWidth}×{projHeight}
                  </span>
                  )
                </label>
                <AspectRatioPicker
                  aspectRatio={aspectRatio}
                  width={projWidth}
                  height={projHeight}
                  onChange={(next) => {
                    setAspectRatio(next.aspect_ratio);
                    setProjWidth(next.width);
                    setProjHeight(next.height);
                  }}
                />
              </div>

              <div className="field">
                <label>تصویر کاور پروژه (نسبت ۱۶:۹ — اختیاری)</label>
                <div className="row" style={{ gap: 12 }}>
                  <div
                    style={{
                      width: 140,
                      aspectRatio: "16/9",
                      borderRadius: 10,
                      overflow: "hidden",
                      border: "1px solid var(--border)",
                      background: "var(--surface-subtle)",
                      display: "flex",
                      alignItems: "center",
                      justifyContent: "center",
                    }}
                  >
                    {coverPreview ? (
                      <img src={coverPreview} alt="کاور" style={{ width: "100%", height: "100%", objectFit: "cover" }} />
                    ) : (
                      <span className="muted" style={{ fontSize: 11 }}>خودکار</span>
                    )}
                  </div>
                  <label className="sm btn-link" style={{ cursor: "pointer" }}>
                    <Camera size={14} /> انتخاب تصویر کاور
                    <input
                      type="file"
                      accept="image/*"
                      hidden
                      onChange={(e) => handleModalCoverChange(e.target.files?.[0])}
                    />
                  </label>
                  {coverFile && (
                    <button type="button" className="sm ghost" onClick={() => { setCoverFile(null); setCoverPreview(editingProject?.cover_url || null); }}>
                      لغو انتخاب
                    </button>
                  )}
                  {modalMode === "edit" && editingProject?.cover_source === "custom" && !coverFile && (
                    <button
                      type="button"
                      className="sm ghost"
                      style={{ color: "var(--bad)" }}
                      onClick={async () => {
                        try {
                          const updated = await api.deleteProjectCover(editingProject.id);
                          setEditingProject(updated);
                          setCoverPreview(updated.cover_url || null);
                          await onRefresh();
                          onNotify("کاور سفارشی حذف شد.");
                        } catch (e: unknown) {
                          onNotify((e as Error).message, true);
                        }
                      }}
                    >
                      <Trash2 size={14} /> حذف کاور سفارشی
                    </button>
                  )}
                </div>
              </div>

              {modalMode === "create" && (
                <div className="field">
                  <label>شروع با کپی دارایی‌ها از پروژه دیگر (اختیاری)</label>
                  <select value={cloneFromId} onChange={(e) => setCloneFromId(e.target.value)}>
                    <option value="">پروژه خالی (پرامپت و رفرنس‌های تازه)</option>
                    {projects.map((p) => (
                      <option key={p.id} value={p.id}>
                        کپی پرامپت، رفرنس‌ها و قوانین از «{p.name}»
                      </option>
                    ))}
                  </select>
                </div>
              )}

              <div className="field">
                <label>مسیر پوشه خروجی (در صورت خالی بودن خودکار ساخته می‌شود)</label>
                <div className="row" style={{ flexWrap: "nowrap" }}>
                  <input
                    className="mono"
                    type="text"
                    placeholder="مثلاً C:\Users\...\anim-studio\output\project-2"
                    value={outputDir}
                    onChange={(e) => setOutputDir(e.target.value)}
                  />
                  <button type="button" className="sm" disabled={pickingFolder} onClick={browseOutputDir} style={{ whiteSpace: "nowrap" }}>
                    {pickingFolder ? <Loader2 size={14} className="spin" /> : <FolderOpen size={14} />}
                    انتخاب پوشه
                  </button>
                  {outputDir.trim() && (
                    <button
                      type="button"
                      className="sm ghost"
                      title="باز کردن پوشه در ویندوز"
                      onClick={() => api.openPath(outputDir.trim()).catch((e) => onNotify(e.message, true))}
                    >
                      <ExternalLink size={14} />
                    </button>
                  )}
                </div>
                <div className="muted" style={{ fontSize: 11.5, marginTop: 4 }}>
                  تغییر مسیر فقط روی قسمت‌های جدید اعمال می‌شود و فایل‌های قبلی دست‌نخورده می‌مانند.
                </div>
              </div>

              <div className="grid-2">
                <div className="field">
                  <label>تعداد تصویر پیش‌فرض هر پلان</label>
                  <select value={imagesPerPlan} onChange={(e) => setImagesPerPlan(Number(e.target.value))}>
                    {[1, 2, 3, 4].map((n) => (
                      <option key={n} value={n}>{n} تصویر</option>
                    ))}
                  </select>
                </div>
                <div className="field">
                  <label>سرعت تقریبی نریشن (کلمه در ثانیه)</label>
                  <input
                    type="number"
                    min={0.5}
                    max={10}
                    step="0.1"
                    value={wordsPerSec}
                    onChange={(e) => setWordsPerSec(Number(e.target.value) || 2.5)}
                  />
                </div>
              </div>

              <div className="grid-2">
                <div className="field">
                  <label>موتور تصویرسازی این پروژه</label>
                  <select value={imageProvider} onChange={(e) => setImageProvider(e.target.value)}>
                    <option value="">پیش‌فرض استودیو</option>
                    <option value="web">وب ChatGPT</option>
                    <option value="api">OpenAI API</option>
                    <option value="gemini">Gemini API (Nano Banana)</option>
                  </select>
                </div>
                <div className="field">
                  <label>موتور دکوپاژ و یادگیری</label>
                  <select value={textProvider} onChange={(e) => setTextProvider(e.target.value)}>
                    <option value="">پیش‌فرض استودیو</option>
                    <option value="web">وب ChatGPT</option>
                    <option value="api">OpenAI API</option>
                    <option value="gemini">Gemini API (Gemini 4)</option>
                  </select>
                </div>
              </div>

              <div className="field">
                <label>سبک کارگردانی دکوپاژ</label>
                <select value={directingStyle} onChange={(e) => setDirectingStyle(e.target.value as DirectingStyle)}>
                  <option value="smart">هوشمند و تطبیقی (تحلیل هدف نویسنده + رشد از دکوپاژهای قبلی)</option>
                  <option value="balanced">متعادل و هوشمند (تحلیل زیرمتن + تضاد تصویری در صورت نیاز)</option>
                  <option value="literal">وفادار به متن (تصویر مطابق ظاهر نریشن)</option>
                  <option value="ironic">طنز و تضاد تصویری (تأکید بر کنایه و تصویر خلاف نریشن)</option>
                </select>
              </div>

              <div className="toggle-row">
                <div>
                  <div style={{ fontWeight: 500 }}>
                    برش دقیق به ابعاد پروژه (
                    <span dir="ltr" style={{ unicodeBidi: "isolate" }}>
                      {aspectRatio === "custom" ? `${projWidth}×${projHeight}` : aspectRatio}
                    </span>
                    )
                  </div>
                  <div className="muted">خروجی تصاویر جدید این پروژه را به نسبت انتخاب‌شده استاندارد می‌کند.</div>
                </div>
                <label className="switch">
                  <input type="checkbox" checked={crop169} onChange={(e) => setCrop169(e.target.checked)} />
                  <span className="slider" />
                </label>
              </div>

              <div className="field" style={{ marginTop: 12 }}>
                <label>اکانت‌های مجاز برای این پروژه (بدون انتخاب = همه اکانت‌های فعال)</label>
                {accounts.length === 0 ? (
                  <div className="muted">هنوز اکانتی تعریف نشده است.</div>
                ) : (
                  <div className="account-chips">
                    {accounts.map((a) => {
                      const selected = allowedAccounts.includes(a.id);
                      return (
                        <button
                          key={a.id}
                          type="button"
                          className={`sm ${selected ? "primary" : ""}`}
                          onClick={() => toggleAccount(a.id)}
                        >
                          {selected && <Check size={13} />}
                          {a.name} ({a.kind === "web" ? "وب" : a.kind === "gemini" ? "Gemini" : "API"})
                        </button>
                      );
                    })}
                  </div>
                )}
              </div>

              <div className="spread" style={{ marginTop: 16 }}>
                <button onClick={() => setModalMode(null)}>انصراف</button>
                <button className="primary" disabled={busy} onClick={submitForm}>
                  {busy ? <Loader2 size={14} className="spin" /> : <Check size={14} />}
                  {modalMode === "create" ? "ساخت و ورود به پروژه" : "ذخیره تغییرات"}
                </button>
              </div>
            </div>
          </div>
        </div>
      )}
    </div>
  );
}
