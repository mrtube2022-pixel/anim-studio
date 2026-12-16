import { useEffect, useState } from "react";
import {
  AlertTriangle,
  ArrowRight,
  ChevronDown,
  ChevronUp,
  Download,
  Eye,
  FileSpreadsheet,
  FolderOpen,
  Loader2,
  Music,
  Play,
  Plus,
  RefreshCw,
  Save,
  Sparkles,
  Trash2,
  Upload,
  X,
} from "lucide-react";
import { api, DirectingStyle, Episode, Plan } from "../api";
import { readAudioFileDuration } from "../audioMeta";

interface Props {
  episode: Episode;
  imagesPerPlan: number;
  wordsPerSec?: number;
  forcedStage?: "decoupage" | "prompts" | null;
  freeStageTesting?: boolean;
  onUpdated: (ep: Episode, startedImages?: boolean) => void;
  onNotify: (msg: string, isError?: boolean) => void;
}

function parseSmartAnalysis(raw?: string): {
  author_goal?: string;
  audience_impact?: string;
  visual_strategy?: string;
  learned_from_history?: string;
  plain?: string;
} | null {
  const s = (raw || "").trim();
  if (!s) return null;
  try {
    const obj = JSON.parse(s);
    if (obj && typeof obj === "object" && !Array.isArray(obj)) {
      return {
        author_goal: obj.author_goal || undefined,
        audience_impact: obj.audience_impact || undefined,
        visual_strategy: obj.visual_strategy || undefined,
        learned_from_history: obj.learned_from_history || undefined,
      };
    }
  } catch {
    /* plain text fallback */
  }
  return { plain: s };
}

export function DecoupageEditor({ episode, imagesPerPlan, forcedStage, freeStageTesting, onUpdated, onNotify }: Props) {
  const [plans, setPlans] = useState<Plan[]>(episode.plans);
  const [busy, setBusy] = useState(false);
  const [generatingPrompts, setGeneratingPrompts] = useState(false);
  const [syncingExcel, setSyncingExcel] = useState(false);
  const [importingExcel, setImportingExcel] = useState(false);
  const [openingExcel, setOpeningExcel] = useState(false);
  const [downloadingExcel, setDownloadingExcel] = useState(false);
  const [uploadingAudio, setUploadingAudio] = useState(false);
  const [analysisOpen, setAnalysisOpen] = useState(true);
  const [showRedoBox, setShowRedoBox] = useState(episode.plans.length === 0 || Boolean(episode.error));
  const [feedback, setFeedback] = useState("");
  const [style, setStyle] = useState<DirectingStyle>(episode.directing_style || "balanced");
  const [preview, setPreview] = useState<{ num: number; text: string } | null>(null);

  const stage: "decoupage" | "prompts" = forcedStage
    ? forcedStage
    : episode.workflow_stage === "decoupage"
    ? "decoupage"
    : "prompts";
  const excelFilename = stage === "decoupage" ? "01_decoupage.xlsx" : "02_decoupage_prompts.xlsx";
  const smartAnalysis = parseSmartAnalysis(episode.smart_analysis);

  useEffect(() => {
    setPlans(episode.plans);
    setStyle(episode.directing_style || "balanced");
    setShowRedoBox(episode.plans.length === 0 || Boolean(episode.error));
  }, [episode.id, episode.plans, episode.directing_style, episode.error, episode.workflow_stage]);

  function updatePlan(idx: number, patch: Partial<Plan>) {
    setPlans((prev) => prev.map((p, i) => (i === idx ? { ...p, ...patch } : p)));
  }

  function addPlan() {
    const nextNum = plans.length > 0 ? Math.max(...plans.map((p) => p.number || 0)) + 1 : 1;
    setPlans([
      ...plans,
      {
        number: nextNum,
        start_sec: null,
        end_sec: null,
        narration: "",
        mood: "",
        frame_text: "",
        prompt_en: "",
      },
    ]);
  }

  function removePlan(idx: number) {
    setPlans((prev) => prev.filter((_, i) => i !== idx).map((p, i) => ({ ...p, number: i + 1 })));
  }

  function validPlans(): Plan[] {
    return plans.filter(
      (p) => (p.narration || "").trim() || (p.frame_text || "").trim() || (p.prompt_en || "").trim()
    );
  }

  async function saveDraft(silent = false): Promise<Episode | null> {
    const valid = validPlans();
    if (!valid.length) {
      onNotify("حداقل یک پلان لازم است.", true);
      return null;
    }
    setBusy(true);
    try {
      const updated = await api.putPlans(episode.id, valid);
      onUpdated(updated);
      if (!silent) onNotify(`تغییرات ذخیره شد و فایل ${excelFilename} بروزرسانی گردید.`);
      return updated;
    } catch (e: unknown) {
      onNotify((e as Error).message, true);
      return null;
    } finally {
      setBusy(false);
    }
  }

  async function handleOpenExcel() {
    setOpeningExcel(true);
    try {
      await api.openEpisodeExcel(episode.id, stage);
      onNotify(`فایل ${excelFilename} باز شد. پس از ویرایش در Excel حتماً Ctrl+S بزنید و «خواندن تغییرات از اکسل» را کلیک کنید.`);
    } catch (e: unknown) {
      onNotify((e as Error).message, true);
    } finally {
      setOpeningExcel(false);
    }
  }

  async function handleDownloadExcel() {
    setDownloadingExcel(true);
    try {
      const res = await fetch(api.excelDownloadUrl(episode.id, stage), { cache: "no-store" });
      if (!res.ok) {
        let msg = "خطای دانلود اکسل (اگر برنامه را تازه آپدیت کرده‌اید، یک‌بار سرور را ری‌استارت کنید)";
        try {
          const j = await res.json();
          if (j?.detail) msg = j.detail;
        } catch {
          /* ignore */
        }
        throw new Error(msg);
      }
      const blob = await res.blob();
      const url = URL.createObjectURL(blob);
      const a = document.createElement("a");
      a.href = url;
      a.download = excelFilename;
      document.body.appendChild(a);
      a.click();
      a.remove();
      setTimeout(() => URL.revokeObjectURL(url), 1000);
      onNotify(`فایل ${excelFilename} دانلود شد.`);
    } catch (e: unknown) {
      onNotify((e as Error).message, true);
    } finally {
      setDownloadingExcel(false);
    }
  }

  async function handleSyncExcel() {
    setSyncingExcel(true);
    try {
      const updated = await api.syncEpisodeExcel(episode.id, stage);
      onUpdated(updated);
      onNotify(`تغییرات از ${excelFilename} با موفقیت خوانده و اعمال شد (${updated.plans.length} پلان).`);
    } catch (e: unknown) {
      onNotify((e as Error).message, true);
    } finally {
      setSyncingExcel(false);
    }
  }

  async function handleImportExcel(file?: File | null) {
    if (!file) return;
    setImportingExcel(true);
    try {
      const updated = await api.importEpisodeExcel(episode.id, file, stage);
      onUpdated(updated);
      onNotify(`فایل اکسل «${file.name}» بارگذاری و جایگزین شد (${updated.plans.length} پلان).`);
    } catch (e: unknown) {
      onNotify((e as Error).message, true);
    } finally {
      setImportingExcel(false);
    }
  }

  async function handleGeneratePrompts(customFeedback = "") {
    const valid = validPlans();
    if (!valid.length) {
      onNotify("ابتدا متن دکوپاژ پلان‌ها را وارد کنید.", true);
      return;
    }
    setGeneratingPrompts(true);
    try {
      await api.putPlans(episode.id, valid);
      const updated = await api.generatePrompts(episode.id, {
        feedback: customFeedback.trim(),
        directing_style: style,
      });
      onUpdated(updated);
      setFeedback("");
      setShowRedoBox(false);
      onNotify("پرامپت فارسی و انگلیسی پلان‌ها ساخته شد و فایل 02_decoupage_prompts.xlsx آماده است!");
    } catch (e: unknown) {
      onNotify((e as Error).message, true);
    } finally {
      setGeneratingPrompts(false);
    }
  }

  async function handleSwitchStage(target: "decoupage" | "prompts") {
    setBusy(true);
    try {
      const updated = await api.setEpisodeStage(episode.id, target);
      onUpdated(updated);
    } catch (e: unknown) {
      onNotify((e as Error).message, true);
    } finally {
      setBusy(false);
    }
  }

  async function handleUploadAudio(file?: File | null) {
    if (!file) return;
    setUploadingAudio(true);
    try {
      const browserSec = await readAudioFileDuration(file);
      const updated = await api.uploadEpisodeAudio(episode.id, file, {
        duration_sec: browserSec,
        auto_retime: true,
      });
      onUpdated(updated);
      onNotify(
        updated.audio_sec
          ? `نریشن صوتی «${file.name}» (${updated.audio_sec} ثانیه) پیوست شد و زمان پلان‌ها خودکار تنظیم گردید.`
          : `نریشن صوتی «${file.name}» پیوست شد و برای ترک A1 پریمیر ذخیره گردید.`
      );
    } catch (e: unknown) {
      onNotify((e as Error).message, true);
    } finally {
      setUploadingAudio(false);
    }
  }

  async function handleDeleteAudio() {
    setUploadingAudio(true);
    try {
      const updated = await api.deleteEpisodeAudio(episode.id);
      onUpdated(updated);
      onNotify("فایل صوتی نریشن حذف شد.");
    } catch (e: unknown) {
      onNotify((e as Error).message, true);
    } finally {
      setUploadingAudio(false);
    }
  }

  async function handleStartImages() {
    const valid = validPlans();
    if (!valid.length) {
      onNotify("حداقل یک پلان لازم است.", true);
      return;
    }
    const missingPrompts = valid.filter((p) => !(p.prompt_en || "").trim() && !(p.frame_text || "").trim());
    if (!freeStageTesting && missingPrompts.length === valid.length) {
      onNotify("ابتدا پرامپت پلان‌ها را بسازید.", true);
      return;
    }
    setBusy(true);
    try {
      await api.putPlans(episode.id, valid);
      const started = await api.startEpisode(episode.id, imagesPerPlan);
      onUpdated(started, true);
      onNotify("تولید تصاویر بر اساس پرامپت انگلیسی پلان‌ها آغاز شد.");
    } catch (e: unknown) {
      onNotify((e as Error).message, true);
    } finally {
      setBusy(false);
    }
  }

  async function showPreview(p: Plan) {
    const subject = (p.prompt_en || "").trim() || (p.frame_text || "").trim() || "نمونه موضوع";
    try {
      const r = await api.previewPrompt(subject, episode.project_id ?? 1);
      setPreview({ num: p.number, text: r.prompt });
    } catch (e: unknown) {
      onNotify((e as Error).message, true);
    }
  }

  const anyBusy = busy || generatingPrompts || syncingExcel || importingExcel;

  return (
    <div style={{ display: "flex", flexDirection: "column", gap: 16 }}>
      {/* Branded Excel Stage Action Card */}
      <div className="excel-stage-card">
        <div className="spread" style={{ gap: 12 }}>
          <div style={{ display: "flex", flexDirection: "column", gap: 4 }}>
            <div className="row" style={{ gap: 8 }}>
              <span className="pill ok" style={{ fontWeight: 700 }}>
                <FileSpreadsheet size={13} />
                {stage === "decoupage" ? "مرحله ۱ — فایل اکسل دکوپاژ" : "مرحله ۲ — اکسل دکوپاژ و پرامپت‌ها"}
              </span>
              <strong style={{ fontSize: 16 }}>{episode.name}</strong>
              <span className="pill">{plans.length} پلان</span>
            </div>
            <div className="muted" style={{ fontSize: 12.5 }}>
              {stage === "decoupage" ? (
                <>
                  فایل <code className="mono">{excelFilename}</code> ساخته شده است. در صورت نیاز داخل اکسل اصلاح و ذخیره (<code className="mono">Ctrl+S</code>) کنید، سپس «خواندن تغییرات» را بزنید یا مستقیم به مرحله ساخت پرامپت بروید.
                </>
              ) : (
                <>
                  خروجی ۴ ستونه در <code className="mono">{excelFilename}</code> آماده است. در ساخت تصویر، ستون <strong>پرامپت انگلیسی</strong> جای <code className="mono">(موضوع)</code> می‌نشیند.
                </>
              )}
            </div>
          </div>

          <div className="row" style={{ gap: 8 }}>
            {stage === "prompts" && (
              <button className="sm" disabled={anyBusy} onClick={() => handleSwitchStage("decoupage")}>
                <ArrowRight size={14} /> بازگشت به مرحله ۱
              </button>
            )}
            <button
              className="sm"
              disabled={anyBusy}
              onClick={() => api.openFolder(episode.id).catch((e) => onNotify(e.message, true))}
              title="باز کردن پوشه این قسمت"
            >
              <FolderOpen size={14} /> پوشه قسمت
            </button>
          </div>
        </div>

        {/* Excel Action Buttons Bar */}
        <div className="excel-actions-bar">
          <div className="row" style={{ gap: 8 }}>
            <button className="sm" disabled={anyBusy || openingExcel} onClick={handleOpenExcel}>
              {openingExcel ? <Loader2 size={14} className="spin" /> : <FileSpreadsheet size={14} />}
              باز کردن در Excel
            </button>
            <button className="sm" disabled={anyBusy || downloadingExcel} onClick={handleDownloadExcel}>
              {downloadingExcel ? <Loader2 size={14} className="spin" /> : <Download size={14} />}
              دانلود {excelFilename}
            </button>
            <button className="sm" disabled={anyBusy} onClick={handleSyncExcel} title="پس از ذخیره فایل در Excel (Ctrl+S)، تغییرات را به برنامه منتقل می‌کند">
              {syncingExcel ? <Loader2 size={14} className="spin" /> : <RefreshCw size={14} />}
              خواندن تغییرات از اکسل
            </button>
            <label
              className="btn-link sm"
              style={{ cursor: anyBusy ? "not-allowed" : "pointer", opacity: anyBusy ? 0.5 : 1 }}
              title="بارگذاری و جایگزینی یک فایل اکسل ویرایش‌شده دیگر"
            >
              {importingExcel ? <Loader2 size={14} className="spin" /> : <Upload size={14} />}
              آپلود اکسل اصلاح‌شده
              <input
                type="file"
                accept=".xlsx,.xlsm"
                hidden
                disabled={anyBusy}
                onChange={(e) => {
                  handleImportExcel(e.target.files?.[0]);
                  e.currentTarget.value = "";
                }}
              />
            </label>
          </div>

          <div className="row" style={{ gap: 8 }}>
            {stage === "decoupage" ? (
              <>
                <select
                  style={{ width: "auto", minWidth: 210, maxWidth: "100%", minHeight: 36, padding: "4px 10px", fontSize: 12.5 }}
                  value={style}
                  disabled={anyBusy}
                  onChange={(e) => setStyle(e.target.value as DirectingStyle)}
                  title="سبک کارگردانی پرامپت‌ها"
                >
                  <option value="smart">سبک: هوشمند و تطبیقی (AI)</option>
                  <option value="balanced">سبک: متعادل و هوشمند</option>
                  <option value="literal">سبک: وفادار به متن</option>
                  <option value="ironic">سبک: طنز و تضاد تصویری</option>
                </select>
                <button className="primary" disabled={anyBusy || plans.length === 0} onClick={() => handleGeneratePrompts()}>
                  {generatingPrompts ? (
                    <>
                      <Loader2 size={15} className="spin" /> در حال نوشتن پرامپت‌ها...
                    </>
                  ) : (
                    <>
                      <Sparkles size={15} /> ساخت پرامپت فارسی و انگلیسی (مرحله ۲) ←
                    </>
                  )}
                </button>
              </>
            ) : (
              <>
                <button className="sm" disabled={anyBusy} onClick={() => setShowRedoBox((v) => !v)}>
                  <RefreshCw size={14} className={generatingPrompts ? "spin" : ""} /> ساخت مجدد پرامپت‌ها
                </button>
                <button className="primary" disabled={anyBusy || plans.length === 0} onClick={handleStartImages}>
                  {busy ? <Loader2 size={15} className="spin" /> : <Play size={15} />}
                  تأیید و شروع ساخت تصاویر ({imagesPerPlan}/پلان) ←
                </button>
              </>
            )}
          </div>
        </div>
      </div>

      {/* Compact Narration Audio Upload & Inline Player (auto-retimes & carries to Premiere A1) */}
      <div className="audio-narration-bar">
        <div className="row" style={{ gap: 10, flex: 1, minWidth: 220 }}>
          <span className="pill" style={{ fontWeight: 600 }}>
            <Music size={13} color="var(--accent)" /> نریشن صوتی
          </span>
          {episode.audio_name && episode.audio_url ? (
            <>
              <span style={{ fontSize: 13, fontWeight: 600 }}>{episode.audio_name}</span>
              {episode.audio_sec ? (
                <span className="pill ok" style={{ fontSize: 11.5 }}>{episode.audio_sec} ثانیه</span>
              ) : null}
              <audio className="audio-narration-player" controls preload="metadata" src={episode.audio_url} />
            </>
          ) : (
            <span className="muted" style={{ fontSize: 12.5 }}>
              می‌توانید فایل صدای نریشن را اینجا آپلود کنید تا زمان‌بندی پلان‌ها خودکار تنظیم و به ترک A1 پریمیر منتقل شود.
            </span>
          )}
        </div>
        <div className="row" style={{ gap: 6 }}>
          <label
            className="btn-link sm"
            style={{ cursor: uploadingAudio ? "wait" : "pointer", whiteSpace: "nowrap" }}
            title="آپلود یا جایگزینی فایل صوتی نریشن (mp3, wav, m4a, ogg, flac)"
          >
            {uploadingAudio ? <Loader2 size={13} className="spin" /> : <Upload size={13} />}
            {episode.audio_name ? "جایگزینی صدا" : "آپلود نریشن صوتی"}
            <input
              type="file"
              accept="audio/*,.mp3,.wav,.m4a,.aac,.ogg,.flac"
              hidden
              disabled={uploadingAudio}
              onChange={(e) => {
                handleUploadAudio(e.target.files?.[0]);
                e.currentTarget.value = "";
              }}
            />
          </label>
          {episode.audio_name && (
            <button
              type="button"
              className="sm ghost"
              style={{ color: "var(--bad)" }}
              disabled={uploadingAudio}
              onClick={handleDeleteAudio}
              title="حذف فایل صوتی نریشن"
            >
              <X size={14} />
            </button>
          )}
        </div>
      </div>

      {/* Collapsible Smart Directing Analysis Summary */}
      {smartAnalysis && (
        <div className="smart-analysis-card">
          <button
            type="button"
            className="collapsible-head"
            onClick={() => setAnalysisOpen((v) => !v)}
            aria-expanded={analysisOpen}
          >
            <span className="row" style={{ gap: 8 }}>
              <Sparkles size={15} color="var(--accent)" />
              <strong style={{ fontSize: 13.5 }}>تحلیل هوشمند کارگردانی و هدف نویسنده</strong>
            </span>
            {analysisOpen ? <ChevronUp size={15} /> : <ChevronDown size={15} />}
          </button>
          {analysisOpen && (
            <div className="collapsible-body">
              {smartAnalysis.plain ? (
                <div style={{ fontSize: 13, lineHeight: 1.7, whiteSpace: "pre-wrap" }}>{smartAnalysis.plain}</div>
              ) : (
                <div className="smart-analysis-grid">
                  {smartAnalysis.author_goal && (
                    <div className="smart-analysis-item">
                      <span className="smart-analysis-label">هدف اصلی نویسنده</span>
                      <span style={{ fontSize: 13 }}>{smartAnalysis.author_goal}</span>
                    </div>
                  )}
                  {smartAnalysis.audience_impact && (
                    <div className="smart-analysis-item">
                      <span className="smart-analysis-label">اثرگذاری بر مخاطب</span>
                      <span style={{ fontSize: 13 }}>{smartAnalysis.audience_impact}</span>
                    </div>
                  )}
                  {smartAnalysis.visual_strategy && (
                    <div className="smart-analysis-item">
                      <span className="smart-analysis-label">استراتژی بصری و ریتم</span>
                      <span style={{ fontSize: 13 }}>{smartAnalysis.visual_strategy}</span>
                    </div>
                  )}
                  {smartAnalysis.learned_from_history && (
                    <div className="smart-analysis-item">
                      <span className="smart-analysis-label">رشد و یادگیری از دکوپاژهای قبلی</span>
                      <span style={{ fontSize: 13 }}>{smartAnalysis.learned_from_history}</span>
                    </div>
                  )}
                </div>
              )}
            </div>
          )}
        </div>
      )}

      {episode.error && (
        <div className="banner error">
          <div className="row" style={{ gap: 8 }}>
            <AlertTriangle size={16} />
            <span>خطا: {episode.error}</span>
          </div>
        </div>
      )}

      {episode.warning && (
        <div className="banner warn">
          <div className="row" style={{ gap: 8 }}>
            <AlertTriangle size={16} />
            <span>{episode.warning}</span>
          </div>
        </div>
      )}

      {stage === "prompts" && showRedoBox && (
        <div className="redecoupage-box">
          <div className="spread" style={{ marginBottom: 8 }}>
            <strong style={{ fontSize: 13.5 }}>ساخت مجدد پرامپت فارسی و انگلیسی با اصلاحیه دلخواه شما:</strong>
            <select
              style={{ width: "auto", minWidth: 230, maxWidth: "100%", padding: "5px 10px", minHeight: 34 }}
              value={style}
              disabled={anyBusy}
              onChange={(e) => setStyle(e.target.value as DirectingStyle)}
            >
              <option value="smart">هوشمند و تطبیقی (تحلیل هدف نویسنده)</option>
              <option value="balanced">متعادل و هوشمند</option>
              <option value="literal">وفادار به متن</option>
              <option value="ironic">طنز و تضاد تصویری</option>
            </select>
          </div>
          <div className="row">
            <input
              style={{ flex: 1, minWidth: 240 }}
              type="text"
              placeholder="چه تغییری در پرامپت‌ها بدهد؟ (اختیاری — مثلاً: زاویه دوربین نزدیک‌تر باشد، رنگ لباس آبی شود...)"
              value={feedback}
              onChange={(e) => setFeedback(e.target.value)}
            />
            <button className="primary sm" disabled={anyBusy} onClick={() => handleGeneratePrompts(feedback)}>
              {generatingPrompts ? <Loader2 size={14} className="spin" /> : <Sparkles size={14} />}
              {generatingPrompts ? "در حال تولید..." : "بازنویسی پرامپت‌ها ✦"}
            </button>
          </div>
        </div>
      )}

      {/* Clean In-App Preview & Quick-Edit Table */}
      <div className="card" style={{ padding: 18 }}>
        <div className="spread" style={{ marginBottom: 14 }}>
          <div>
            <strong style={{ fontSize: 15 }}>
              {stage === "decoupage" ? "پیش‌نمایش و ویرایش سریع دکوپاژ" : "جدول ۴ ستونه دکوپاژ و پرامپت‌ها"}
            </strong>
            <div className="muted" style={{ fontSize: 12 }}>
              هر تغییری اینجا بدهید و «ذخیره» را بزنید، هم‌زمان داخل فایل اکسل هم اعمال می‌شود.
            </div>
          </div>
          <div className="row" style={{ gap: 8 }}>
            <button className="sm" disabled={anyBusy} onClick={addPlan}>
              <Plus size={14} /> افزودن پلان
            </button>
            <button className="sm primary" disabled={anyBusy} onClick={() => saveDraft(false)}>
              <Save size={14} /> ذخیره و بروزرسانی اکسل
            </button>
          </div>
        </div>

        <div className="studio-plan-list">
          {plans.map((p, i) => (
            <div key={i} className={`studio-plan-row ${stage === "prompts" ? "is-prompts" : "is-decoupage"}`}>
              {/* Plan Number Column */}
              <div className="studio-plan-num-col">
                <span className="studio-plan-badge" dir="ltr">#{p.number}</span>
                <input
                  type="number"
                  min={1}
                  value={p.number}
                  onChange={(e) => updatePlan(i, { number: Math.max(1, Number(e.target.value) || i + 1) })}
                  title="شماره پلان"
                  style={{ width: 58, textAlign: "center", padding: "4px 6px", fontSize: 12.5 }}
                />
                <div className="row" style={{ gap: 4 }}>
                  {stage === "prompts" && (
                    <button
                      type="button"
                      className="sm ghost"
                      style={{ minHeight: 28, padding: "0 6px" }}
                      onClick={() => showPreview(p)}
                      title="پیش‌نمایش پرامپت کامل (پرامپت ثابت + انگلیسی)"
                    >
                      <Eye size={14} />
                    </button>
                  )}
                  <button
                    type="button"
                    className="sm ghost"
                    style={{ minHeight: 28, padding: "0 6px", color: "var(--bad)" }}
                    onClick={() => removePlan(i)}
                    title="حذف پلان"
                  >
                    <Trash2 size={14} />
                  </button>
                </div>
              </div>

              {/* Column 2: Decoupage */}
              <div className="studio-plan-cell">
                <div className="studio-cell-label">دکوپاژ پلان</div>
                <textarea
                  rows={stage === "decoupage" ? 2 : 3}
                  value={p.narration || ""}
                  placeholder="متن دکوپاژ یا شرح این پلان..."
                  onChange={(e) => updatePlan(i, { narration: e.target.value })}
                />
              </div>

              {/* Column 3 & 4 (Stage 2): Persian Prompt + English Prompt */}
              {stage === "prompts" && (
                <>
                  <div className="studio-plan-cell">
                    <div className="studio-cell-label">پرامپت فارسی</div>
                    <textarea
                      rows={3}
                      value={p.frame_text || ""}
                      placeholder="توصیف صحنه به فارسی..."
                      onChange={(e) => updatePlan(i, { frame_text: e.target.value })}
                    />
                  </div>

                  <div className="studio-plan-cell">
                    <div className="spread" style={{ marginBottom: 4 }}>
                      <span className="studio-cell-label" style={{ margin: 0 }}>پرامپت انگلیسی</span>
                      <span className="pill ok" style={{ fontSize: 10.5, padding: "1px 7px" }}>برای تصویرسازی</span>
                    </div>
                    <textarea
                      dir="ltr"
                      className="en-prompt-box"
                      rows={3}
                      value={p.prompt_en || ""}
                      placeholder="English scene description for (موضوع)..."
                      onChange={(e) => updatePlan(i, { prompt_en: e.target.value })}
                    />
                  </div>
                </>
              )}
            </div>
          ))}
        </div>
      </div>

      {preview && (
        <div className="backdrop" onClick={() => setPreview(null)}>
          <div className="modal" style={{ maxWidth: 660 }} onClick={(e) => e.stopPropagation()}>
            <div className="modal-head">
              <strong>پیش‌نمایش پرامپت نهایی پلان {preview.num} (ارسالی به مدل تصویرساز)</strong>
              <button className="sm" onClick={() => setPreview(null)}>بستن</button>
            </div>
            <div className="modal-body">
              <pre style={{ whiteSpace: "pre-wrap", fontFamily: "inherit", margin: 0, lineHeight: 1.8 }}>
                {preview.text}
              </pre>
            </div>
          </div>
        </div>
      )}
    </div>
  );
}
