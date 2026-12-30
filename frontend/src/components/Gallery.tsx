import { ReactNode, useEffect, useRef, useState } from "react";
import {
  AlertCircle,
  Check,
  ChevronDown,
  ChevronLeft,
  ChevronRight,
  ChevronUp,
  Clapperboard,
  Clock,
  Copy,
  Download,
  Edit3,
  ExternalLink,
  Film,
  FolderOpen,
  Image as ImageIcon,
  Layers,
  Loader2,
  MessageSquare,
  MoreHorizontal,
  Music,
  Pause,
  Play,
  RefreshCw,
  RotateCcw,
  Settings as SettingsIcon,
  Sparkles,
  Square,
  ThumbsDown,
  ThumbsUp,
  Trash2,
  Upload,
  UserPlus,
  Video,
  X,
  ZoomIn,
} from "lucide-react";
import {
  Account,
  api,
  Episode,
  Plan,
  PlanImage,
  PlanVideo,
  PremiereBridgeStatus,
  PremiereInstall,
  Project,
  QueueStatus,
  Settings,
  VideoAccount,
} from "../api";
import { readAudioFileDuration } from "../audioMeta";
import { EpisodeCharactersPanel } from "./EpisodeCharactersPanel";
import { VideoProviderLogo, VideoSiteLogo } from "./ProviderIcons";
import type { SettingsTab } from "./SettingsModal";

interface Props {
  episode: Episode;
  project?: Project | null;
  projectRefs?: { slot: number; url: string }[];
  queue: QueueStatus | null;
  countdown: string | null;
  imagesPerPlan?: number;
  settings?: Settings | null;
  accounts?: Account[];
  freeStageTesting?: boolean;
  activeStage?: 2 | 3 | 4;
  focusStage?: 2 | 3 | 4 | null;
  onChangeStage?: (stage: 1 | 2 | 3 | 4) => void;
  onSettingsChange?: (s: Settings) => void;
  onOpenSettings?: (tab: SettingsTab) => void;
  onEpisodeChange: (ep: Episode) => void;
  onRefresh: () => void;
  onNotify: (msg: string, isError?: boolean) => void;
}

function formatPlanTime(sec: number): string {
  const s = Math.max(0, Math.floor(sec));
  const m = Math.floor(s / 60);
  const rem = s % 60;
  return `${m}:${String(rem).padStart(2, "0")}`;
}

async function convertBlobToPng(blob: Blob): Promise<Blob> {
  const url = URL.createObjectURL(blob);
  try {
    const img = await new Promise<HTMLImageElement>((resolve, reject) => {
      const el = new Image();
      el.onload = () => resolve(el);
      el.onerror = () => reject(new Error("img_load_failed"));
      el.src = url;
    });
    const canvas = document.createElement("canvas");
    canvas.width = img.naturalWidth || img.width;
    canvas.height = img.naturalHeight || img.height;
    const ctx = canvas.getContext("2d");
    if (!ctx) throw new Error("canvas_ctx_failed");
    ctx.drawImage(img, 0, 0);
    return await new Promise<Blob>((resolve, reject) => {
      canvas.toBlob((out) => (out ? resolve(out) : reject(new Error("to_blob_failed"))), "image/png");
    });
  } finally {
    URL.revokeObjectURL(url);
  }
}

function ImageCard({
  img,
  planNum,
  aspectStyle,
  isPortrait,
  showImageSource,
  showVariantBadge = true,
  planHeader,
  extraFooter,
  continuityOptions = [],
  onZoom,
  onRefresh,
  onNotify,
}: {
  img: PlanImage;
  planNum: number;
  aspectStyle?: string;
  isPortrait?: boolean;
  showImageSource?: boolean;
  showVariantBadge?: boolean;
  planHeader?: ReactNode;
  extraFooter?: ReactNode;
  continuityOptions?: { imageId: number; label: string }[];
  onZoom: (url: string, caption: string, imageId?: number) => void;
  onRefresh: () => void;
  onNotify: (msg: string, isError?: boolean) => void;
}) {
  const [comment, setComment] = useState(img.comment || "");
  const [noteOpen, setNoteOpen] = useState(false);
  const [busy, setBusy] = useState(false);
  const [openingChat, setOpeningChat] = useState(false);
  const [rejectMode, setRejectMode] = useState(false);
  const [saveAsRule, setSaveAsRule] = useState(false);
  const [editCurrentImage, setEditCurrentImage] = useState(true);
  const [continuityImageId, setContinuityImageId] = useState<string>("");
  const commentInputRef = useRef<HTMLInputElement | null>(null);
  const rejectTextareaRef = useRef<HTMLTextAreaElement | null>(null);

  useEffect(() => {
    const active = document.activeElement;
    if (
      !rejectMode &&
      !noteOpen &&
      active !== commentInputRef.current &&
      active !== rejectTextareaRef.current
    ) {
      setComment(img.comment || "");
    }
  }, [img.comment, rejectMode, noteOpen]);

  useEffect(() => {
    if (rejectMode) {
      setTimeout(() => rejectTextareaRef.current?.focus(), 20);
    } else if (noteOpen) {
      setTimeout(() => commentInputRef.current?.focus(), 20);
    }
  }, [rejectMode, noteOpen]);

  async function submitReview(
    review: "approved" | "rejected",
    opts?: {
      regenerate?: boolean;
      save_as_rule?: boolean;
      edit_current_image?: boolean;
      continuity_image_id?: number | null;
    }
  ) {
    setBusy(true);
    try {
      const isPlainToggle =
        !opts?.regenerate &&
        review === img.review &&
        comment === (img.comment || "") &&
        review === "approved";
      const next = isPlainToggle ? "pending" : review;
      const res = await api.reviewImage(img.id, next, comment.trim(), opts);
      setRejectMode(false);
      setContinuityImageId("");
      onRefresh();
      if (next === "approved") {
        onNotify(
          comment.trim()
            ? "تصویر تایید شد و به قوانین و حافظه یادگیری ایجنت (LLM و MCP) اضافه گردید ✓"
            : "تصویر تایید شد و به حافظه یادگیری ایجنت (LLM و MCP) اضافه گردید ✓"
        );
      } else if (next === "rejected" && opts?.regenerate) {
        const contNote = res?.continuity_ref_used ? " (با مرجع راکورد)" : "";
        onNotify(
          opts.save_as_rule
            ? `تصویر با اصلاحات شما${contNote} در صف بازتولید قرار گرفت و در قوانین پروژه ذخیره شد ✓`
            : `تصویر با اصلاحات شما${contNote} در صف بازتولید قرار گرفت ✓`
        );
      } else if (next === "rejected") {
        onNotify(
          opts?.save_as_rule && comment.trim()
            ? "رد شد و در قوانین همیشگی پروژه ذخیره شد."
            : "تصویر رد شد."
        );
      }
    } catch (e: unknown) {
      onNotify((e as Error).message, true);
    } finally {
      setBusy(false);
    }
  }

  async function saveNoteOnly() {
    setBusy(true);
    try {
      await api.reviewImage(img.id, img.review, comment.trim(), {
        save_as_rule: img.review === "approved" ? undefined : saveAsRule,
      });
      setNoteOpen(false);
      onRefresh();
      onNotify("یادداشت ذخیره شد.");
    } catch (e: unknown) {
      onNotify((e as Error).message, true);
    } finally {
      setBusy(false);
    }
  }

  function onDislikeClick() {
    if (rejectMode) {
      setRejectMode(false);
      return;
    }
    setNoteOpen(false);
    setRejectMode(true);
  }

  async function regen(fixHint?: string) {
    setBusy(true);
    try {
      await api.regenerateImage(img.id, fixHint);
      onRefresh();
      onNotify(
        fixHint
          ? `تصویر ${img.idx} پلان ${planNum} با اصلاحیه QA در صف تولید مجدد قرار گرفت.`
          : `تصویر ${img.idx} پلان ${planNum} در صف تولید مجدد قرار گرفت.`
      );
    } catch (e: unknown) {
      onNotify((e as Error).message, true);
    } finally {
      setBusy(false);
    }
  }

  async function runQaCheck() {
    setBusy(true);
    try {
      const r = await api.runImageQa(img.id);
      onRefresh();
      const isLocal = !r.qa.provider || r.qa.provider === "local_tech";
      onNotify(
        isLocal
          ? `بررسی فنی تصویر ${img.idx}: ${r.qa.score >= 7.5 ? "سالم ✓" : "هشدار !"} — ${r.qa.notes}`
          : `ارزیابی کیفیت تصویر ${img.idx}: ${r.qa.score}/10 — ${r.qa.notes}`
      );
    } catch (e: unknown) {
      onNotify((e as Error).message, true);
    } finally {
      setBusy(false);
    }
  }

  const qaScore = img.qa_score;
  const qaCls = qaScore == null ? "" : qaScore >= 7.5 ? "ok" : qaScore >= 6 ? "warn" : "bad";
  const showQaBadge = qaScore != null && qaScore < 7.5;
  const isLocalTechQa = !img.qa_provider || img.qa_provider === "local_tech";
  const qaBadgeText =
    qaScore == null ? "" : isLocalTechQa ? "فنی !" : `QA ${qaScore}/10`;
  const hasQaFix = img.status === "done" && Boolean(img.qa_fix_hint) && qaScore != null && qaScore < 7.5;
  const hasNote = Boolean(comment.trim());
  const isShot = Boolean(planHeader);

  const hasSourceInfo = Boolean(showImageSource && img.status === "done" && (img.account_name || img.chat_url));
  const sourceTooltip = img.chat_url
    ? `${img.account_name || "اکانت وب"} — باز کردن چت`
    : `${img.account_name || "اکانت وب"} — باز کردن اکانت`;
  const sourceTitle = img.chat_url
    ? `ساخته‌شده با: ${img.account_name || "اکانت وب"} — کلیک برای باز کردن چت`
    : `ساخته‌شده با: ${img.account_name || "اکانت وب"} — کلیک برای باز کردن مرورگر اکانت (لینک دقیق چت فقط برای تصاویر جدید ثبت می‌شود)`;

  async function handleOpenSourceChat(e: React.MouseEvent) {
    e.stopPropagation();
    if (openingChat) return;
    setOpeningChat(true);
    try {
      const r = await api.openImageChat(img.id);
      if (r.exact_chat) {
        onNotify(`صفحه چت در پروفایل «${r.account_name}» باز شد.`);
      } else {
        onNotify(`مرورگر اکانت «${r.account_name}» باز شد (لینک مستقیم چت برای تصاویر جدید ثبت می‌شود).`);
      }
    } catch (err: unknown) {
      onNotify((err as Error).message, true);
    } finally {
      setOpeningChat(false);
    }
  }

  return (
    <article className={`${isShot ? "shot-card" : "img-card"} ${img.review}`}>
      <div
        className={`${isShot ? "shot-media " : ""}img-frame${isPortrait ? " portrait" : ""}`}
        style={aspectStyle ? { aspectRatio: aspectStyle } : undefined}
        onClick={() => img.url && onZoom(img.url, `پلان ${planNum} — تصویر ${img.idx}`, img.id)}
        title={img.url ? "بزرگ‌نمایی" : undefined}
      >
        {img.status === "done" && img.url ? (
          <>
            <img src={img.url} alt={`پلان ${planNum} تصویر ${img.idx}`} loading="lazy" />
            <div className={`img-badge-group${openingChat ? " is-busy" : ""}`}>
              {showVariantBadge ? (
                <span className="img-badge">
                  <ZoomIn size={12} /> تصویر {img.idx}
                </span>
              ) : (
                <span className="img-badge img-zoom-hint" aria-hidden="true">
                  <ZoomIn size={13} />
                </span>
              )}
              {hasSourceInfo && (
                <button
                  type="button"
                  className="img-source-btn"
                  data-tip={sourceTooltip}
                  title={sourceTitle}
                  aria-label={sourceTitle}
                  disabled={openingChat}
                  onClick={handleOpenSourceChat}
                >
                  {openingChat ? <Loader2 size={12} className="spin" /> : <ExternalLink size={12} />}
                </button>
              )}
            </div>
            {showQaBadge && (
              <span
                className={`qa-badge ${qaCls}`}
                dir={isLocalTechQa ? "rtl" : "ltr"}
                title={img.qa_notes || `Visual QA (${img.qa_provider || "local"})`}
                onClick={(e) => {
                  e.stopPropagation();
                  runQaCheck();
                }}
              >
                {qaBadgeText}
              </span>
            )}
          </>
        ) : img.status === "running" ? (
          <div className="img-placeholder">
            <Loader2 size={22} className="spin" />
            <span>
              {(img.regen_hint || "").startsWith("USER_FIX:")
                ? `در حال بازتولید تصویر ${img.idx} با اصلاحیه شما...`
                : `در حال ساخت تصویر ${img.idx}...`}
            </span>
          </div>
        ) : img.status === "failed" ? (
          <div className="img-placeholder" style={{ color: "var(--bad)" }}>
            <AlertCircle size={22} />
            <span>ساخت تصویر {img.idx} ناموفق بود</span>
            {img.error && <span className="muted" style={{ fontSize: 12 }}>{img.error.slice(0, 110)}</span>}
          </div>
        ) : (
          <div className="img-placeholder">
            <Clock size={20} />
            <span>
              {(img.regen_hint || "").startsWith("USER_FIX:")
                ? `در صف بازتولید با اصلاحیه شما (تصویر ${img.idx})`
                : `در صف انتظار (تصویر ${img.idx})`}
            </span>
          </div>
        )}
      </div>

      {planHeader}

      <div className={`${isShot ? "shot-footer" : "img-controls"}`}>
        <div className="spread" style={{ gap: 6 }}>
          <div className="row" style={{ gap: 4 }}>
            <button
              type="button"
              className={`shot-review-btn ok ${img.review === "approved" ? "active" : ""}`}
              disabled={busy || img.status !== "done"}
              onClick={() => submitReview("approved")}
              title="تایید تصویر"
            >
              <ThumbsUp size={13.5} /> تایید
            </button>
            <button
              type="button"
              className={`shot-review-btn bad ${img.review === "rejected" || rejectMode ? "active" : ""}`}
              disabled={busy || img.status !== "done"}
              onClick={onDislikeClick}
              title="رد تصویر و اصلاح"
            >
              <ThumbsDown size={13.5} /> رد
            </button>
          </div>
          <div className="row" style={{ gap: 2, flexWrap: "nowrap" }}>
            {img.status === "done" && !hasQaFix && (
              <button
                type="button"
                className="img-ctrl-icon shot-qa-hover"
                disabled={busy}
                onClick={runQaCheck}
                title="بررسی کیفیت تصویری (Visual QA)"
                aria-label="بررسی کیفیت تصویری"
              >
                <Sparkles size={13.5} />
              </button>
            )}
            {hasQaFix && (
              <button
                type="button"
                className="shot-qa-fix-btn"
                disabled={busy || img.status === "running"}
                onClick={() => regen(img.qa_fix_hint)}
                title={img.qa_notes || img.qa_fix_hint}
              >
                <Sparkles size={12} /> اصلاح QA
              </button>
            )}
            <button
              type="button"
              className={`img-ctrl-icon${noteOpen ? " active" : ""}`}
              disabled={busy || img.status !== "done"}
              onClick={() => {
                if (rejectMode) return;
                setNoteOpen((v) => !v);
              }}
              title={hasNote ? "نمایش یا ویرایش یادداشت" : "افزودن یادداشت"}
              aria-label={hasNote ? "نمایش یا ویرایش یادداشت" : "افزودن یادداشت"}
              aria-expanded={noteOpen}
            >
              <MessageSquare size={14} />
              {hasNote && <span className="note-dot" aria-hidden="true" />}
            </button>
            <button
              type="button"
              className="img-ctrl-icon"
              disabled={busy || img.status === "running"}
              onClick={() => regen()}
              title="تولید مجدد این تصویر"
              aria-label="تولید مجدد"
            >
              <RefreshCw size={13.5} />
            </button>
          </div>
        </div>

        {rejectMode ? (
          <div className="shot-inline-drawer">
            <textarea
              ref={rejectTextareaRef}
              className="shot-edit-textarea"
              rows={2}
              value={comment}
              onChange={(e) => setComment(e.target.value)}
              onKeyDown={(e) => {
                if (e.key === "Enter" && !e.shiftKey && (comment.trim() || continuityImageId) && !busy) {
                  e.preventDefault();
                  submitReview("rejected", {
                    regenerate: true,
                    save_as_rule: saveAsRule,
                    edit_current_image: editCurrentImage,
                    continuity_image_id: continuityImageId ? Number(continuityImageId) : null,
                  });
                } else if (e.key === "Escape") {
                  e.preventDefault();
                  setRejectMode(false);
                }
              }}
              placeholder="توضیح اصلاح را بنویسید (مثلاً: کلاه قرمز شود، یا راکورد لباس با پلان قبل حفظ شود)..."
            />
            {continuityOptions.length > 0 && (
              <div className="shot-edit-continuity">
                <span className="shot-edit-label">مرجع راکورد:</span>
                <select
                  className="shot-edit-select"
                  value={continuityImageId}
                  onChange={(e) => setContinuityImageId(e.target.value)}
                  title="انتخاب تصویر مرجع برای حفظ راکورد (تداوم لباس، چهره، نور و صحنه)"
                >
                  <option value="">خودکار (در صورت ذکر راکورد در متن)</option>
                  {continuityOptions.map((opt) => (
                    <option key={opt.imageId} value={String(opt.imageId)}>
                      {opt.label}
                    </option>
                  ))}
                </select>
              </div>
            )}
            <div className="shot-edit-options">
              <label className="shot-edit-check">
                <input
                  type="checkbox"
                  checked={editCurrentImage}
                  onChange={(e) => setEditCurrentImage(e.target.checked)}
                />
                <span>ویرایش همین تصویر</span>
              </label>
              <label className="shot-edit-check">
                <input
                  type="checkbox"
                  checked={saveAsRule}
                  onChange={(e) => setSaveAsRule(e.target.checked)}
                />
                <span>ذخیره در قوانین همیشگی پروژه</span>
              </label>
            </div>
            <div className="shot-edit-actions">
              <button
                type="button"
                className="sm ghost"
                disabled={busy}
                onClick={() => setRejectMode(false)}
              >
                انصراف
              </button>
              <div className="row" style={{ gap: 6, flexWrap: "nowrap" }}>
                <button
                  type="button"
                  className="sm bad-btn"
                  disabled={busy}
                  onClick={() => submitReview("rejected", { regenerate: false, save_as_rule: saveAsRule })}
                >
                  فقط رد
                </button>
                <button
                  type="button"
                  className="sm primary"
                  disabled={busy || (!comment.trim() && !continuityImageId)}
                  onClick={() =>
                    submitReview("rejected", {
                      regenerate: true,
                      save_as_rule: saveAsRule,
                      edit_current_image: editCurrentImage,
                      continuity_image_id: continuityImageId ? Number(continuityImageId) : null,
                    })
                  }
                >
                  {busy ? <Loader2 size={12.5} className="spin" /> : <RefreshCw size={12.5} />}
                  اصلاح و ساخت مجدد
                </button>
              </div>
            </div>
          </div>
        ) : noteOpen ? (
          <div className="row" style={{ gap: 6, flexWrap: "nowrap" }}>
            <input
              ref={commentInputRef}
              type="text"
              value={comment}
              onChange={(e) => setComment(e.target.value)}
              onKeyDown={(e) => {
                if (e.key === "Escape") {
                  e.preventDefault();
                  setNoteOpen(false);
                } else if (e.key === "Enter" && comment.trim() !== (img.comment || "").trim() && !busy) {
                  e.preventDefault();
                  saveNoteOnly();
                }
              }}
              placeholder="یادداشت..."
              style={{ padding: "6px 10px", fontSize: 12.5 }}
            />
            {comment.trim() !== (img.comment || "").trim() && (
              <button
                type="button"
                className="sm primary"
                disabled={busy}
                onClick={saveNoteOnly}
                title="ذخیره یادداشت"
                aria-label="ذخیره یادداشت"
              >
                <Check size={14} />
              </button>
            )}
          </div>
        ) : null}

        {extraFooter}
      </div>
    </article>
  );
}

export function Gallery({
  episode,
  project,
  projectRefs = [],
  queue,
  countdown,
  imagesPerPlan,
  settings,
  freeStageTesting,
  activeStage,
  focusStage,
  onChangeStage,
  onSettingsChange,
  onOpenSettings,
  onEpisodeChange,
  onRefresh,
  onNotify,
}: Props) {
  const currentStage: 2 | 3 | 4 = activeStage ?? (focusStage === 3 || focusStage === 4 ? focusStage : 2);
  const [zoom, setZoom] = useState<{ url: string; caption: string; imageId?: number } | null>(null);
  const [lightboxBusy, setLightboxBusy] = useState(false);
  const [lightboxRejectOpen, setLightboxRejectOpen] = useState(false);
  const [lightboxComment, setLightboxComment] = useState("");
  const [expandedPrompts, setExpandedPrompts] = useState<Record<number, boolean>>({});
  const [charsOpen, setCharsOpen] = useState(false);
  const [moreMenuOpen, setMoreMenuOpen] = useState(false);
  const [reviewFilter, setReviewFilter] = useState<"all" | "pending" | "approved">("all");
  const moreMenuRef = useRef<HTMLDivElement | null>(null);
  const lightboxRejectOpenRef = useRef(false);
  lightboxRejectOpenRef.current = lightboxRejectOpen;
  const [actionBusy, setActionBusy] = useState(false);

  useEffect(() => {
    setReviewFilter("all");
    setCharsOpen(false);
    setMoreMenuOpen(false);
    setExpandedPrompts({});
  }, [episode.id]);

  useEffect(() => {
    if (!moreMenuOpen) return;
    const onOutsideClick = (e: MouseEvent) => {
      if (moreMenuRef.current && !moreMenuRef.current.contains(e.target as Node)) {
        setMoreMenuOpen(false);
      }
    };
    const onEsc = (e: KeyboardEvent) => {
      if (e.key === "Escape") setMoreMenuOpen(false);
    };
    document.addEventListener("mousedown", onOutsideClick);
    document.addEventListener("keydown", onEsc);
    return () => {
      document.removeEventListener("mousedown", onOutsideClick);
      document.removeEventListener("keydown", onEsc);
    };
  }, [moreMenuOpen]);

  const lightboxItems = episode.plans.flatMap((p) =>
    (p.images || [])
      .filter((im) => im.status === "done" && Boolean(im.url))
      .map((im) => ({
        id: im.id,
        url: im.url!,
        caption: `پلان ${p.number} — تصویر ${im.idx}`,
        review: im.review,
        comment: im.comment || "",
      }))
  );
  const lightboxIdx =
    zoom?.imageId != null ? lightboxItems.findIndex((item) => item.id === zoom.imageId) : -1;
  const activeLightboxItem = lightboxIdx >= 0 ? lightboxItems[lightboxIdx] : null;
  const lightboxStateRef = useRef({ items: lightboxItems, idx: lightboxIdx });
  lightboxStateRef.current = { items: lightboxItems, idx: lightboxIdx };

  function stepLightbox(delta: number) {
    const { items, idx } = lightboxStateRef.current;
    if (idx < 0 || items.length <= 1) return;
    const nextIdx = (idx + delta + items.length) % items.length;
    const next = items[nextIdx];
    setZoom({ url: next.url, caption: next.caption, imageId: next.id });
  }

  async function approveLightboxItem() {
    if (!activeLightboxItem || lightboxBusy) return;
    setLightboxBusy(true);
    try {
      const nextReview = activeLightboxItem.review === "approved" ? "pending" : "approved";
      await api.reviewImage(activeLightboxItem.id, nextReview, activeLightboxItem.comment);
      onRefresh();
      if (nextReview === "approved") {
        onNotify("تصویر تایید شد و به حافظه یادگیری ایجنت (LLM و MCP) اضافه گردید ✓");
      }
    } catch (e: unknown) {
      onNotify((e as Error).message, true);
    } finally {
      setLightboxBusy(false);
    }
  }

  async function runLightboxQa() {
    if (!activeLightboxItem || lightboxBusy) return;
    setLightboxBusy(true);
    try {
      const r = await api.runImageQa(activeLightboxItem.id);
      onRefresh();
      const isLocal = !r.qa.provider || r.qa.provider === "local_tech";
      onNotify(
        isLocal
          ? `بررسی فنی تصویر: ${r.qa.score >= 7.5 ? "سالم ✓" : "هشدار !"} — ${r.qa.notes}`
          : `ارزیابی کیفیت تصویر: ${r.qa.score}/10 — ${r.qa.notes}`
      );
    } catch (e: unknown) {
      onNotify((e as Error).message, true);
    } finally {
      setLightboxBusy(false);
    }
  }

  useEffect(() => {
    setLightboxRejectOpen(false);
    setLightboxComment("");
  }, [zoom?.imageId, Boolean(zoom)]);

  async function submitLightboxReject(regenerate: boolean) {
    if (!activeLightboxItem || lightboxBusy) return;
    setLightboxBusy(true);
    try {
      await api.reviewImage(
        activeLightboxItem.id,
        "rejected",
        lightboxComment.trim(),
        regenerate
          ? { regenerate: true, save_as_rule: false, edit_current_image: true }
          : { save_as_rule: false }
      );
      setLightboxRejectOpen(false);
      setLightboxComment("");
      onRefresh();
      onNotify(
        regenerate
          ? "تصویر با اصلاحات در صف بازتولید قرار گرفت ✓"
          : "تصویر رد شد."
      );
    } catch (e: unknown) {
      onNotify((e as Error).message, true);
    } finally {
      setLightboxBusy(false);
    }
  }

  useEffect(() => {
    if (!zoom) return;
    const onKeyDown = (e: KeyboardEvent) => {
      if (e.key === "Escape") {
        e.preventDefault();
        if (lightboxRejectOpenRef.current) {
          setLightboxRejectOpen(false);
        } else {
          setZoom(null);
        }
        return;
      }
      const tag = (e.target as HTMLElement | null)?.tagName;
      if (tag === "INPUT" || tag === "TEXTAREA") return;
      if (lightboxStateRef.current.idx >= 0 && lightboxStateRef.current.items.length > 1) {
        if (e.key === "ArrowLeft") {
          e.preventDefault();
          stepLightbox(1);
        } else if (e.key === "ArrowRight") {
          e.preventDefault();
          stepLightbox(-1);
        }
      }
    };
    window.addEventListener("keydown", onKeyDown);
    return () => window.removeEventListener("keydown", onKeyDown);
  }, [Boolean(zoom)]);

  // Per-plan modal edit state (never mutates/reflows the storyboard grid)
  const [editingPlanId, setEditingPlanId] = useState<number | null>(null);
  const [editPlanNarration, setEditPlanNarration] = useState("");
  const [editPlanFrame, setEditPlanFrame] = useState("");
  const [editPlanPromptEn, setEditPlanPromptEn] = useState("");
  const [editPlanMood, setEditPlanMood] = useState("");
  const [savingPlanId, setSavingPlanId] = useState<number | null>(null);

  const editingPlan = editingPlanId
    ? episode.plans.find((pl) => pl.id === editingPlanId) || null
    : null;

  useEffect(() => {
    if (editingPlanId === null) return;
    function onKeyDown(e: KeyboardEvent) {
      if (e.key === "Escape" && !savingPlanId) {
        e.preventDefault();
        setEditingPlanId(null);
      }
    }
    window.addEventListener("keydown", onKeyDown);
    return () => window.removeEventListener("keydown", onKeyDown);
  }, [editingPlanId, savingPlanId]);

  function startEditPlan(p: Plan) {
    if (!p.id) return;
    setEditingPlanId(p.id);
    setEditPlanNarration(p.narration || "");
    setEditPlanFrame(p.frame_text || "");
    setEditPlanPromptEn(p.prompt_en || "");
    setEditPlanMood(p.mood || "");
  }

  async function saveEditPlan(p: Plan, regenerate = false) {
    if (!p.id) return;
    setSavingPlanId(p.id);
    try {
      const updated = await api.updatePlan(p.id, {
        narration: editPlanNarration,
        frame_text: editPlanFrame,
        prompt_en: editPlanPromptEn,
        mood: editPlanMood,
        regenerate,
      });
      onEpisodeChange(updated);
      setEditingPlanId(null);
      onNotify(
        regenerate
          ? `پلان ${String(p.number).padStart(2, "0")} ویرایش و در صف تولید مجدد قرار گرفت.`
          : `تغییرات پلان ${String(p.number).padStart(2, "0")} بدون حذف تصاویر ذخیره شد.`
      );
    } catch (e: unknown) {
      onNotify((e as Error).message, true);
    } finally {
      setSavingPlanId(null);
    }
  }

  const projWidth = project?.width || 1920;
  const projHeight = project?.height || 1080;
  const aspectStyle = `${projWidth} / ${projHeight}`;
  const isPortrait = projHeight > projWidth;

  // Stage 4: Adobe Premiere Pro state
  const [premiereInstalls, setPremiereInstalls] = useState<PremiereInstall[]>([]);
  const [bridge, setBridge] = useState<PremiereBridgeStatus | null>(null);
  const [premVersion, setPremVersion] = useState<string>(settings?.premiere_version || "auto");
  const [premFps, setPremFps] = useState<number>(settings?.premiere_fps || 25);
  const [premDefaultSec, setPremDefaultSec] = useState<number>(settings?.premiere_default_sec || 4);
  const [premTimingMode, setPremTimingMode] = useState<"fixed" | "decoupage">(
    settings?.premiere_timing_mode === "decoupage" ? "decoupage" : "fixed"
  );
  const [premSettingsOpen, setPremSettingsOpen] = useState(false);
  const [installingPlugin, setInstallingPlugin] = useState(false);
  const [openingPremiere, setOpeningPremiere] = useState(false);
  const [downloadingXml, setDownloadingXml] = useState(false);
  const [revealingXml, setRevealingXml] = useState(false);
  const [uploadingAudio, setUploadingAudio] = useState(false);

  // Stage 5: Optional AI Video Generation state
  const [stage5Open, setStage5Open] = useState(true);
  const [videoWorkflowMode, setVideoWorkflowMode] = useState<"api" | "manual">("api");
  const [selectedSiteId, setSelectedSiteId] = useState<string>(settings?.video_active_site_id || "flow");
  const [videoAccounts, setVideoAccounts] = useState<VideoAccount[]>([]);
  const [selectedVideoAcctId, setSelectedVideoAcctId] = useState<number | null>(settings?.video_active_account_id ?? null);
  const [openingVideoSite, setOpeningVideoSite] = useState(false);
  const [updatingPremiereVideos, setUpdatingPremiereVideos] = useState(false);
  const [videoPrompts, setVideoPrompts] = useState<Record<number, string>>({});
  const [generatingPlanId, setGeneratingPlanId] = useState<number | null>(null);
  const [uploadingVideoPlanId, setUploadingVideoPlanId] = useState<number | null>(null);
  const [uploadingTestImgPlanId, setUploadingTestImgPlanId] = useState<number | null>(null);
  const [busyVideoId, setBusyVideoId] = useState<number | null>(null);

  useEffect(() => {
    api
      .getVideoAccounts()
      .then((r) => {
        setVideoAccounts(r.accounts || []);
        setSelectedVideoAcctId(r.active_id ?? null);
      })
      .catch(() => {});
  }, [settings?.video_active_account_id]);

  const stage4Ref = useRef<HTMLDivElement | null>(null);
  const stage5Ref = useRef<HTMLDivElement | null>(null);

  useEffect(() => {
    if (currentStage === 4) {
      setStage5Open(true);
    }
  }, [currentStage]);

  useEffect(() => {
    let active = true;
    const fetchInfo = () => {
      api
        .getPremiereInfo()
        .then((info) => {
          if (!active) return;
          setPremiereInstalls(info.installations || []);
          setBridge(info.bridge || null);
          if (info.preferred) setPremVersion(info.preferred);
        })
        .catch(() => {});
    };
    fetchInfo();
    const timer = setInterval(fetchInfo, 4000);
    return () => {
      active = false;
      clearInterval(timer);
    };
  }, []);

  useEffect(() => {
    if (settings?.premiere_version) setPremVersion(settings.premiere_version);
    if (settings?.premiere_fps) setPremFps(settings.premiere_fps);
    if (settings?.premiere_default_sec) setPremDefaultSec(settings.premiere_default_sec);
    if (episode.audio_align_status === "done") {
      setPremTimingMode("decoupage");
    } else if (settings?.premiere_timing_mode === "fixed" || settings?.premiere_timing_mode === "decoupage") {
      setPremTimingMode(settings.premiere_timing_mode);
    }
    if (settings?.video_active_site_id) {
      setSelectedSiteId(settings.video_active_site_id);
    }
  }, [
    episode.audio_align_status,
    settings?.premiere_version,
    settings?.premiere_fps,
    settings?.premiere_default_sec,
    settings?.premiere_timing_mode,
    settings?.video_active_site_id,
  ]);

  const allImages = episode.plans.flatMap((p) => p.images || []);
  const hasNoImagesYet = episode.plans.length > 0 && allImages.length === 0;
  const doneCount = allImages.filter((i) => i.status === "done").length;
  const failedCount = allImages.filter((i) => i.status === "failed").length;
  const approvedCount = allImages.filter((i) => i.review === "approved").length;
  const totalCharsCount =
    (episode.project_assets?.length || 0) +
    (episode.series_assets?.length || 0) +
    (episode.characters?.length || 0);
  const totalCount = allImages.length || 1;
  const pct = Math.round((doneCount / totalCount) * 100);

  const planMatchesFilter = (p: Plan, filter: "all" | "pending" | "approved") => {
    if (filter === "all") return true;
    const imgs = p.images || [];
    if (filter === "approved") return imgs.some((im) => im.review === "approved");
    return imgs.some((im) => im.status === "done" && im.review !== "approved" && im.review !== "rejected");
  };
  const pendingPlansCount = episode.plans.filter((p) => planMatchesFilter(p, "pending")).length;
  const approvedPlansCount = episode.plans.filter((p) => planMatchesFilter(p, "approved")).length;
  const visibleStage2Plans =
    reviewFilter === "all" ? episode.plans : episode.plans.filter((p) => planMatchesFilter(p, reviewFilter));

  const allVideos = episode.plans.flatMap((p) => p.videos || []);
  const doneVideosCount = allVideos.filter((v) => v.status === "done").length;
  const plansWithVideoCount = episode.plans.filter((p) => (p.videos || []).some((v) => v.status === "done")).length;
  const videoSites =
    settings?.video_web_sites && settings.video_web_sites.length > 0
      ? settings.video_web_sites
      : [
          { id: "flow", name: "Google Flow", url: "https://labs.google/fx/tools/flow", builtin: true },
          { id: "seedance", name: "Seedance (Dreamina)", url: "https://dreamina.capcut.com/", builtin: true },
          { id: "grok", name: "Grok Imagine", url: "https://grok.com/imagine", builtin: true },
        ];
  const activeVideoSite = videoSites.find((s) => s.id === selectedSiteId) || videoSites[0];
  const resolvedPremSelectValue =
    premVersion === "auto"
      ? "auto"
      : premiereInstalls.find((i) => i.exe === premVersion)?.exe ||
        premiereInstalls.find((i) => i.version === premVersion)?.exe ||
        "auto";

  async function togglePause() {
    try {
      if (queue?.state === "paused") await api.resumeQueue();
      else await api.pauseQueue();
      onRefresh();
    } catch (e: unknown) {
      onNotify((e as Error).message, true);
    }
  }

  async function handleEditDecoupage() {
    setActionBusy(true);
    try {
      const ep = await api.editEpisode(episode.id);
      onEpisodeChange(ep);
      onRefresh();
    } catch (e: unknown) {
      onNotify((e as Error).message, true);
    } finally {
      setActionBusy(false);
    }
  }

  async function handleStopEpisode() {
    setActionBusy(true);
    try {
      const ep = await api.stopEpisode(episode.id);
      onEpisodeChange(ep);
      onRefresh();
      onNotify("صف تولید این قسمت متوقف شد.");
    } catch (e: unknown) {
      onNotify((e as Error).message, true);
    } finally {
      setActionBusy(false);
    }
  }

  async function handleResumeEpisode() {
    setActionBusy(true);
    try {
      const ep = await api.startEpisode(episode.id, imagesPerPlan);
      onEpisodeChange(ep);
      onRefresh();
      onNotify("تولید تصاویر این قسمت ادامه یافت.");
    } catch (e: unknown) {
      onNotify((e as Error).message, true);
    } finally {
      setActionBusy(false);
    }
  }

  async function handleRetryFailed() {
    try {
      await api.retryFailed(episode.id);
      onRefresh();
      onNotify("تصاویر ناموفق دوباره در صف قرار گرفتند.");
    } catch (e: unknown) {
      onNotify((e as Error).message, true);
    }
  }

  async function handleOpenFolder() {
    try {
      const r = await api.openFolder(episode.id);
      if (!r.ok) onNotify(`مسیر پوشه: ${r.folder}`);
    } catch (e: unknown) {
      onNotify((e as Error).message, true);
    }
  }

  async function savePremierePref(patch: Partial<Settings>) {
    try {
      const updated = await api.putSettings(patch);
      onSettingsChange?.(updated);
    } catch (e: unknown) {
      onNotify((e as Error).message, true);
    }
  }

  async function handleUploadAudio(file?: File | null) {
    if (!file) return;
    setUploadingAudio(true);
    try {
      const browserSec = await readAudioFileDuration(file);
      const ep = await api.uploadEpisodeAudio(episode.id, file, {
        duration_sec: browserSec,
        auto_retime: true,
      });
      onEpisodeChange(ep);
      onNotify(
        ep.audio_sec
          ? `فایل صوتی «${file.name}» (${ep.audio_sec} ثانیه) برای ترک A1 پیوست شد و زمان‌بندی تنظیم گردید.`
          : `فایل صوتی «${file.name}» برای ترک A1 پیوست شد.`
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
      const ep = await api.deleteEpisodeAudio(episode.id);
      onEpisodeChange(ep);
      onNotify("فایل صوتی نریشن حذف شد.");
    } catch (e: unknown) {
      onNotify((e as Error).message, true);
    } finally {
      setUploadingAudio(false);
    }
  }

  async function handleDownloadPremiereXml() {
    setDownloadingXml(true);
    try {
      const res = await fetch(api.premiereXmlUrl(episode.id, premFps, premDefaultSec, premTimingMode), { cache: "no-store" });
      if (!res.ok) {
        let msg = "خطا در ساخت فایل تایم‌لاین پریمیر";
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
      a.download = `${episode.name}_premiere.xml`;
      document.body.appendChild(a);
      a.click();
      a.remove();
      setTimeout(() => URL.revokeObjectURL(url), 1000);
      onNotify("فایل تایم‌لاین XML پریمیر دانلود شد.");
    } catch (e: unknown) {
      onNotify((e as Error).message, true);
    } finally {
      setDownloadingXml(false);
    }
  }

  async function handleInstallPremierePlugin() {
    setInstallingPlugin(true);
    try {
      const res = await api.installPremierePlugin();
      setBridge(res.bridge);
      onNotify("پلاگین ARA AGENT نصب شد؛ در پریمیر از منوی Window → Extensions → ARA AGENT را باز کنید.");
    } catch (e: unknown) {
      onNotify((e as Error).message, true);
    } finally {
      setInstallingPlugin(false);
    }
  }

  async function handleRevealPremiereXml() {
    setRevealingXml(true);
    try {
      const res = await api.revealPremiereXml(episode.id, {
        fps: premFps,
        default_sec: premDefaultSec,
        timing_mode: premTimingMode,
      });
      onNotify(`فایل XML در پوشه «${res.folder}» نمایش داده شد؛ آن را داخل پنل Project پریمیر بکشید.`);
    } catch (e: unknown) {
      onNotify((e as Error).message, true);
    } finally {
      setRevealingXml(false);
    }
  }

  async function handleOpenPremiere() {
    setOpeningPremiere(true);
    try {
      const res = await api.openInPremiere(episode.id, {
        version: premVersion,
        fps: premFps,
        default_sec: premDefaultSec,
        timing_mode: premTimingMode,
      });
      if (res.bridge) setBridge(res.bridge);
      onRefresh();
      const st = res.summary;
      onNotify(
        res.message
          ? `${res.message} (${st.plans_included} پلان · ${st.duration_sec} ثانیه · ${st.fps}fps)`
          : `${res.name} با ${st.plans_included} پلان (${st.duration_sec} ثانیه، ${st.fps}fps${st.has_audio ? " + صدا" : ""}) در تایم‌لاین آماده شد.`
      );
    } catch (e: unknown) {
      onNotify((e as Error).message, true);
    } finally {
      setOpeningPremiere(false);
    }
  }

  function getPlanPromptText(p: Plan): string {
    if (p.id && videoPrompts[p.id] !== undefined) return videoPrompts[p.id];
    const base = (p.prompt_en || p.frame_text || "").trim();
    const vnote = (p.video_note || "").trim();
    const parts: string[] = [];
    if (base && vnote) parts.push(`${base} — Motion: ${vnote}`);
    else if (vnote || base) parts.push(vnote || base);
    const combined = `${base} ${vnote}`;
    if (/["«»'][^"«»']*[\u0600-\u06ff][^"«»']*["«»']/.test(combined)) {
      parts.push("Keep quoted Persian text sharp and undistorted.");
    }
    if (p.start_sec != null && p.end_sec != null && p.end_sec > p.start_sec) {
      const targetSec = Math.max(2, Math.ceil(p.end_sec - p.start_sec + 1.0 - 0.05));
      const preset = targetSec > 6 ? 10 : 6;
      parts.push(`[~${targetSec}s (+1s handle) · Grok: ${preset}s]`);
    }
    return parts.join(" ").trim();
  }

  function getBestRefImage(p: Plan): PlanImage | undefined {
    const imgs = (p.images || []).filter((i) => i.status === "done" && i.url);
    return imgs.find((i) => i.review === "approved") || imgs[0];
  }

  async function handleOpenVideoSite() {
    setOpeningVideoSite(true);
    try {
      const res = await api.openVideoSite({
        site_id: activeVideoSite?.id,
        video_account_id: selectedVideoAcctId,
        account_id: settings?.video_web_account_id ?? null,
      });
      onNotify(`سایت «${activeVideoSite?.name || res.url}» در پروفایل کروم «${res.profile_name}» باز شد.`);
    } catch (e: unknown) {
      onNotify((e as Error).message, true);
    } finally {
      setOpeningVideoSite(false);
    }
  }

  async function handleUploadTestImage(p: Plan, file?: File | null) {
    if (!p.id || !file) return;
    setUploadingTestImgPlanId(p.id);
    try {
      const res = await api.uploadPlanTestImage(p.id, file);
      onEpisodeChange(res.episode);
      onNotify(`تصویر تست برای پلان ${String(p.number).padStart(2, "0")} آپلود شد.`);
    } catch (e: unknown) {
      onNotify((e as Error).message, true);
    } finally {
      setUploadingTestImgPlanId(null);
    }
  }

  async function handleUpdatePremiereWithVideos() {
    setUpdatingPremiereVideos(true);
    try {
      const res = await api.openInPremiere(episode.id, {
        version: premVersion,
        fps: premFps,
        default_sec: premDefaultSec,
        timing_mode: premTimingMode,
        video_mode: "replace_with_videos",
      });
      if (res.bridge) setBridge(res.bridge);
      onRefresh();
      const st = res.summary;
      onNotify(
        res.message
          ? `${res.message} (${st.videos_included ?? doneVideosCount} ویدیو در ریل)`
          : `ریل پریمیر با ${st.videos_included ?? doneVideosCount} کلیپ ویدیو و ${st.plans_included} پلان بروزرسانی شد.`
      );
    } catch (e: unknown) {
      onNotify((e as Error).message, true);
    } finally {
      setUpdatingPremiereVideos(false);
    }
  }

  async function handleGeneratePlanVideo(p: Plan) {
    if (!p.id) return;
    const refImg = getBestRefImage(p);
    const promptVal = getPlanPromptText(p).trim();
    setGeneratingPlanId(p.id);
    try {
      const res = await api.generatePlanVideo(p.id, {
        prompt: promptVal || undefined,
        source_image_id: refImg?.id ?? null,
      });
      onEpisodeChange(res.episode);
      onNotify(`ویدیوی پلان ${String(p.number).padStart(2, "0")} با موفقیت ساخته و ذخیره شد.`);
    } catch (e: unknown) {
      onNotify((e as Error).message, true);
    } finally {
      setGeneratingPlanId(null);
    }
  }

  async function handleUploadPlanVideo(p: Plan, file?: File | null) {
    if (!p.id || !file) return;
    const refImg = getBestRefImage(p);
    setUploadingVideoPlanId(p.id);
    try {
      const res = await api.uploadPlanVideo(p.id, file, {
        source_image_id: refImg?.id ?? null,
        provider_name: videoWorkflowMode === "manual" ? activeVideoSite?.name || "manual" : "manual",
        prompt: getPlanPromptText(p).trim(),
      });
      onEpisodeChange(res.episode);
      onNotify(`فایل ویدیوی «${file.name}» برای پلان ${String(p.number).padStart(2, "0")} ذخیره شد.`);
    } catch (e: unknown) {
      onNotify((e as Error).message, true);
    } finally {
      setUploadingVideoPlanId(null);
    }
  }

  async function handleCopyPrompt(p: Plan) {
    const txt = getPlanPromptText(p).trim();
    if (!txt) {
      onNotify("پرامپتی برای کپی کردن وجود ندارد.", true);
      return;
    }
    try {
      await navigator.clipboard.writeText(txt);
      onNotify(`پرامپت پلان ${String(p.number).padStart(2, "0")} کپی شد.`);
    } catch {
      onNotify("امکان کپی خودکار در کلیپ‌بورد نبود؛ متن را از کادر انتخاب و کپی کنید.", true);
    }
  }

  async function handleCopyRefImage(p: Plan, img?: PlanImage) {
    if (!img || !img.url) {
      onNotify("تصویر مرجع آماده‌ای برای این پلان وجود ندارد.", true);
      return;
    }
    try {
      if (typeof ClipboardItem === "undefined" || !navigator.clipboard?.write) {
        throw new Error("clipboard_image_unsupported");
      }
      const res = await fetch(img.url);
      if (!res.ok) throw new Error("fetch_failed");
      const rawBlob = await res.blob();
      const pngBlob = rawBlob.type === "image/png" ? rawBlob : await convertBlobToPng(rawBlob);
      await navigator.clipboard.write([new ClipboardItem({ "image/png": pngBlob })]);
      onNotify(`تصویر مرجع پلان ${String(p.number).padStart(2, "0")} در کلیپ‌بورد کپی شد.`);
    } catch {
      try {
        await api.revealImage(img.id);
        onNotify("کپی مستقیم تصویر در کلیپ‌بورد پشتیبانی نشد؛ تصویر در پوشه نمایش داده شد.");
      } catch (revealErr: unknown) {
        onNotify((revealErr as Error).message || "دسترسی به تصویر مرجع ناموفق بود.", true);
      }
    }
  }

  async function handleRevealRefImage(img?: PlanImage) {
    if (!img) return;
    try {
      await api.revealImage(img.id);
      onNotify("فایل تصویر مرجع در پوشه نمایش داده شد؛ می‌توانید آن را داخل سایت بکشید.");
    } catch (e: unknown) {
      onNotify((e as Error).message, true);
    }
  }

  async function handleSelectVideo(vid: PlanVideo) {
    setBusyVideoId(vid.id);
    try {
      const ep = await api.selectPlanVideo(vid.id);
      onEpisodeChange(ep);
      onNotify(`ویدیو ${vid.idx} برای استفاده در ریل انتخاب شد.`);
    } catch (e: unknown) {
      onNotify((e as Error).message, true);
    } finally {
      setBusyVideoId(null);
    }
  }

  async function handleDeleteVideo(vid: PlanVideo) {
    setBusyVideoId(vid.id);
    try {
      const ep = await api.deletePlanVideo(vid.id);
      onEpisodeChange(ep);
      onNotify("کلیپ ویدیو حذف شد (فایل به پوشه old منتقل گردید).");
    } catch (e: unknown) {
      onNotify((e as Error).message, true);
    } finally {
      setBusyVideoId(null);
    }
  }

  async function handleSendVideoToPremiere(vid: PlanVideo, action: "replace" | "add") {
    setBusyVideoId(vid.id);
    try {
      const res = await api.sendVideoToPremiere(vid.id, {
        action,
        version: premVersion,
        fps: premFps,
        default_sec: premDefaultSec,
        timing_mode: premTimingMode,
      });
      if (res.bridge) setBridge(res.bridge);
      onEpisodeChange(res.episode);
      onNotify(
        res.message ||
          (action === "replace"
            ? "کلیپ ویدیو جایگزین تصویر این پلان در تایم‌لاین پریمیر شد."
            : "کلیپ ویدیو روی ترک جداگانه به ریل پریمیر اضافه شد.")
      );
    } catch (e: unknown) {
      onNotify((e as Error).message, true);
    } finally {
      setBusyVideoId(null);
    }
  }

  return (
    <>
      <div className="card stage2-toolbar-card">
        <div className="stage2-toolbar">
          <div className="stage2-identity">
            <div className="row" style={{ gap: 8, flexWrap: "nowrap", minWidth: 0 }}>
              <span className="stage2-title">{episode.name}</span>
              {episode.status === "stopped" && <span className="pill stopped">متوقف</span>}
            </div>
            <span className="stage2-meta">
              {episode.plans.length} پلان · {doneCount}/{allImages.length} تصویر
              {approvedCount > 0 ? ` · ${approvedCount} تایید` : ""}
            </span>
          </div>

          <div className="stage2-controls">
            {currentStage === 2 && (
              <>
                {episode.status === "running" && !hasNoImagesYet && (
                  <>
                    <button type="button" className="sm" onClick={togglePause}>
                      {queue?.state === "paused" ? (
                        <>
                          <Play size={13.5} /> ادامه صف
                        </>
                      ) : (
                        <>
                          <Pause size={13.5} /> توقف موقت
                        </>
                      )}
                    </button>
                    <button type="button" className="sm" disabled={actionBusy} onClick={handleStopEpisode}>
                      <Square size={12.5} /> توقف تولید
                    </button>
                  </>
                )}

                {(episode.status === "stopped" ||
                  episode.status === "failed" ||
                  episode.status === "decoupaging" ||
                  hasNoImagesYet ||
                  (freeStageTesting && episode.status === "draft")) && (
                  <button type="button" className="sm primary" disabled={actionBusy} onClick={handleResumeEpisode}>
                    <Play size={13.5} />{" "}
                    {hasNoImagesYet || episode.status === "draft" || episode.status === "decoupaging"
                      ? "شروع ساخت تصاویر"
                      : "ادامه تولید"}
                  </button>
                )}

                {failedCount > 0 && (
                  <button type="button" className="sm" onClick={handleRetryFailed}>
                    <RotateCcw size={13.5} /> تلاش مجدد ناموفق‌ها ({failedCount})
                  </button>
                )}

                <button
                  type="button"
                  className={`stage2-chars-pill${charsOpen ? " active" : ""}`}
                  onClick={() => setCharsOpen((v) => !v)}
                  aria-expanded={charsOpen}
                  title="کاراکترها و آبجکت‌های این قسمت"
                >
                  <UserPlus size={13.5} />
                  <span>کاراکترها{totalCharsCount > 0 ? ` (${totalCharsCount})` : ""}</span>
                </button>

                <div className="stage2-more-wrap" ref={moreMenuRef}>
                  <button
                    type="button"
                    className={`stage2-more-btn${moreMenuOpen ? " open" : ""}`}
                    onClick={() => setMoreMenuOpen((v) => !v)}
                    aria-haspopup="menu"
                    aria-expanded={moreMenuOpen}
                    aria-label="گزینه‌های بیشتر"
                    title="گزینه‌های بیشتر"
                  >
                    <MoreHorizontal size={16} />
                  </button>
                  {moreMenuOpen && (
                    <div className="stage2-more-popover" role="menu">
                      <button
                        type="button"
                        role="menuitem"
                        className="stage2-more-item"
                        disabled={actionBusy}
                        onClick={() => {
                          setMoreMenuOpen(false);
                          handleEditDecoupage();
                        }}
                      >
                        <Edit3 size={13.5} /> ویرایش دکوپاژ
                      </button>
                      <a
                        role="menuitem"
                        className="stage2-more-item"
                        href={api.decoupageTxtUrl(episode.id)}
                        download
                        onClick={() => setMoreMenuOpen(false)}
                      >
                        <Download size={13.5} /> دانلود دکوپاژ (.txt)
                      </a>
                      <button
                        type="button"
                        role="menuitem"
                        className="stage2-more-item"
                        onClick={() => {
                          setMoreMenuOpen(false);
                          handleOpenFolder();
                        }}
                      >
                        <FolderOpen size={13.5} /> پوشه خروجی
                      </button>
                    </div>
                  )}
                </div>
              </>
            )}

            {currentStage !== 2 && (
              <button type="button" className="sm" onClick={handleOpenFolder}>
                <FolderOpen size={14} /> پوشه خروجی
              </button>
            )}

            {currentStage === 2 && onChangeStage && (
              <button
                type="button"
                className={hasNoImagesYet ? "sm" : "sm primary"}
                onClick={() => onChangeStage(3)}
              >
                <Film size={14} /> تایم‌لاین پریمیر ←
              </button>
            )}
            {currentStage === 3 && onChangeStage && (
              <button type="button" className="sm" onClick={() => onChangeStage(4)}>
                <Clapperboard size={14} /> مرحله ۴: ویدیو ←
              </button>
            )}
            {currentStage === 4 && onChangeStage && (
              <button type="button" className="sm" onClick={() => onChangeStage(3)}>
                <Film size={14} /> بازگشت به پریمیر
              </button>
            )}
          </div>
        </div>

        {currentStage === 2 && episode.status !== "done" && (
          <div className="progress-track stage2-progress">
            <div className="progress-fill" style={{ width: `${pct}%` }} />
          </div>
        )}

        {queue?.state === "waiting" && (
          <div className="banner warn" style={{ marginTop: 10 }}>
            <div className="row" style={{ gap: 8 }}>
              <Clock size={16} />
              <span>
                {queue.message}
                {countdown ? ` — زمان باقی‌مانده: ${countdown}` : ""}
              </span>
            </div>
            <button type="button" className="sm" onClick={() => api.resumeQueue().then(onRefresh)}>
              بررسی مجدد
            </button>
          </div>
        )}
      </div>

      {/* Stage 2: Special Episode Characters Panel (opened on demand from toolbar) */}
      {currentStage === 2 && charsOpen && (
        <EpisodeCharactersPanel
          episode={episode}
          projectRefs={projectRefs}
          defaultOpen={true}
          autoExpand={false}
          isOpen={charsOpen}
          onOpenChange={setCharsOpen}
          onEpisodeChange={onEpisodeChange}
          onNotify={onNotify}
        />
      )}

      {/* Stage 3: Adobe Premiere Pro Auto-Timeline Card */}
      {currentStage === 3 && (() => {
        const readyPremPlansCount = episode.plans.filter((p) => (p.images || []).some((i) => i.status === "done")).length;
        return (
          <div ref={stage4Ref} className="premiere-stage-card">
            <div className="premiere-main-bar">
              <div className="premiere-title-group">
                <span className="premiere-title">
                  <Film size={15} color="var(--accent)" />
                  <strong>خروجی تایم‌لاین پریمیر</strong>
                </span>

                {episode.audio_name ? (
                  <div className={`premiere-audio-chip${episode.audio_align_status === "done" ? " is-aligned" : ""}`}>
                    <Music size={12} />
                    <span className="premiere-audio-name" title={episode.audio_name}>
                      {episode.audio_name}
                    </span>
                    {episode.audio_align_status === "running" ? (
                      <span title="در حال هم‌ترازی با صدا..." style={{ display: "inline-flex" }}>
                        <Loader2 size={11} className="spin" />
                      </span>
                    ) : episode.audio_align_status === "done" ? (
                      <span className="premiere-audio-ok" title="زمان‌بندی دقیق با صدا انجام شده">✓</span>
                    ) : (
                      <button
                        type="button"
                        className="premiere-audio-icon"
                        onClick={() =>
                          api
                            .alignEpisodeAudio(episode.id)
                            .then((ep) => {
                              onEpisodeChange(ep);
                              onNotify("هم‌ترازی دقیق صدا با متن پلان‌ها شروع شد.");
                            })
                            .catch((e) => onNotify(e.message, true))
                        }
                        title="هم‌ترازی دقیق صدا با متن پلان‌ها"
                        aria-label="هم‌ترازی با صدا"
                      >
                        <RefreshCw size={11.5} />
                      </button>
                    )}
                    <button
                      type="button"
                      className="premiere-audio-icon"
                      disabled={uploadingAudio}
                      onClick={handleDeleteAudio}
                      title="حذف فایل صوتی"
                      aria-label="حذف فایل صوتی"
                    >
                      <X size={12} />
                    </button>
                  </div>
                ) : (
                  <label
                    className="btn-link sm premiere-audio-upload"
                    style={{ cursor: uploadingAudio ? "wait" : "pointer" }}
                    title="افزودن فایل صدای نریشن به ترک A1 تایم‌لاین"
                  >
                    {uploadingAudio ? <Loader2 size={12.5} className="spin" /> : <Music size={12.5} />}
                    افزودن صدا
                    <input
                      type="file"
                      accept="audio/*,.mp3,.wav,.m4a,.aac,.ogg"
                      hidden
                      disabled={uploadingAudio}
                      onChange={(e) => {
                        handleUploadAudio(e.target.files?.[0]);
                        e.currentTarget.value = "";
                      }}
                    />
                  </label>
                )}

                <button
                  type="button"
                  className={`premiere-cfg-toggle${premSettingsOpen ? " active" : ""}`}
                  onClick={() => setPremSettingsOpen((v) => !v)}
                  aria-expanded={premSettingsOpen}
                  title="تنظیمات نسخه پریمیر، نرخ فریم و زمان‌بندی"
                >
                  <SettingsIcon size={12.5} />
                  <span dir="ltr" style={{ unicodeBidi: "isolate" }}>{premFps} fps</span>
                  <span className="shot-meta-sep" aria-hidden="true">·</span>
                  <span>{premTimingMode === "decoupage" ? "دکوپاژ" : `${premDefaultSec}ث`}</span>
                  {premSettingsOpen ? <ChevronUp size={12} /> : <ChevronDown size={12} />}
                </button>
              </div>

              <div className="premiere-action-group">
                {bridge && !bridge.installed && (
                  <button
                    type="button"
                    className="sm"
                    disabled={installingPlugin}
                    onClick={handleInstallPremierePlugin}
                    title="نصب پلاگین اتصال مستقیم پریمیر (۱ کلیک)"
                  >
                    {installingPlugin ? <Loader2 size={13} className="spin" /> : <Film size={13} />}
                    نصب پلاگین
                  </button>
                )}

                <button
                  type="button"
                  className="premiere-icon-action"
                  disabled={doneCount === 0 || revealingXml || openingPremiere}
                  onClick={handleRevealPremiereXml}
                  title="نمایش XML در پوشه"
                  aria-label="نمایش XML در پوشه"
                >
                  {revealingXml ? <Loader2 size={14} className="spin" /> : <FolderOpen size={14} />}
                </button>

                <button
                  type="button"
                  className="sm"
                  disabled={doneCount === 0 || downloadingXml || openingPremiere}
                  onClick={handleDownloadPremiereXml}
                  title="دانلود تایم‌لاین (.xml)"
                >
                  {downloadingXml ? <Loader2 size={13.5} className="spin" /> : <Download size={13.5} />}
                  XML
                </button>

                <button
                  type="button"
                  className="sm primary"
                  disabled={doneCount === 0 || openingPremiere}
                  onClick={handleOpenPremiere}
                  title={doneCount === 0 ? "ابتدا باید حداقل یک تصویر ساخته شود" : "ساخت تایم‌لاین و ارسال به Adobe Premiere Pro"}
                >
                  {openingPremiere ? <Loader2 size={14} className="spin" /> : <Film size={14} />}
                  {bridge?.connected ? "ارسال به پریمیر" : "باز کردن در پریمیر"} ({readyPremPlansCount}) ←
                </button>
              </div>
            </div>

            {premSettingsOpen && (
              <div className="premiere-settings-tray">
                <div className="premiere-settings-grid">
                  <div className="field">
                    <label>نسخه پریمیر</label>
                    <select
                      value={resolvedPremSelectValue}
                      onChange={(e) => {
                        setPremVersion(e.target.value);
                        savePremierePref({ premiere_version: e.target.value });
                      }}
                    >
                      <option value="auto">خودکار ({premiereInstalls[0]?.name || "جدیدترین نسخه"})</option>
                      {premiereInstalls.map((inst) => (
                        <option key={inst.exe} value={inst.exe}>
                          {inst.name}
                          {inst.file_version ? ` (${inst.file_version})` : ""}
                        </option>
                      ))}
                    </select>
                  </div>

                  <div className="field">
                    <label>نرخ فریم</label>
                    <select
                      dir="ltr"
                      value={premFps}
                      onChange={(e) => {
                        const v = Number(e.target.value);
                        setPremFps(v);
                        savePremierePref({ premiere_fps: v });
                      }}
                    >
                      <option value={29.97}>29.97 fps</option>
                      <option value={25}>25 fps</option>
                      <option value={30}>30 fps</option>
                      <option value={24}>24 fps</option>
                    </select>
                  </div>

                  <div className="field">
                    <label>حالت زمان‌بندی</label>
                    <select
                      value={premTimingMode}
                      onChange={(e) => {
                        const v = e.target.value === "decoupage" ? "decoupage" : "fixed";
                        setPremTimingMode(v);
                        savePremierePref({ premiere_timing_mode: v });
                      }}
                    >
                      <option value="decoupage">زمان‌بندی دکوپاژ (حداقل ۱.۵ث)</option>
                      <option value="fixed">مدت ثابت (پیش‌فرض)</option>
                    </select>
                  </div>

                  <div className="field">
                    <label>{premTimingMode === "fixed" ? "مدت هر پلان (ثانیه)" : "مدت پیش‌فرض (ثانیه)"}</label>
                    <input
                      type="number"
                      min={0.5}
                      max={30}
                      step={0.5}
                      dir="ltr"
                      style={{ textAlign: "center" }}
                      value={premDefaultSec}
                      onChange={(e) => setPremDefaultSec(Number(e.target.value) || 4)}
                      onBlur={() => savePremierePref({ premiere_default_sec: Math.max(0.5, premDefaultSec) })}
                    />
                  </div>
                </div>

                <label className="shot-edit-check">
                  <input
                    type="checkbox"
                    checked={Boolean(settings?.premiere_auto_open)}
                    onChange={(e) => savePremierePref({ premiere_auto_open: e.target.checked })}
                  />
                  <span>بعد از اتمام تصاویر خودکار پریمیر باز شود</span>
                </label>
              </div>
            )}
          </div>
        );
      })()}

      {/* Stage 3: Compact Timeline Preview Strip */}
      {currentStage === 3 && (
        <div className="card" style={{ padding: 16 }}>
          <div className="spread" style={{ marginBottom: 12 }}>
            <strong style={{ fontSize: 14 }}>پیش‌نمایش پلان‌های آماده ریل ({episode.plans.length} پلان)</strong>
            <span className="pill" dir="ltr" style={{ unicodeBidi: "isolate" }}>
              {projWidth}×{projHeight} · {premFps} fps
            </span>
          </div>
          <div className="premiere-preview-strip">
            {episode.plans.map((p) => {
              const thumb = getBestRefImage(p);
              const minDur = episode.audio_align_status === "done" ? 0.25 : 1.5;
              const dur =
                premTimingMode === "decoupage" && p.start_sec != null && p.end_sec != null && p.end_sec > p.start_sec
                  ? Math.max(minDur, Number((p.end_sec - p.start_sec).toFixed(2)))
                  : premDefaultSec;
              const hasVid = (p.videos || []).some((v) => v.status === "done");
              return (
                <div key={p.id || p.number} className="premiere-thumb-item">
                  <div className="premiere-thumb-img" style={{ aspectRatio: aspectStyle }}>
                    {thumb?.url ? (
                      <img src={thumb.url} alt={`پلان ${p.number}`} loading="lazy" />
                    ) : (
                      <span className="muted" style={{ fontSize: 11 }}>بدون تصویر</span>
                    )}
                    {hasVid && <span className="premiere-thumb-vid-badge"><Video size={10} /></span>}
                  </div>
                  <div className="spread" style={{ fontSize: 11.5, padding: "4px 6px" }}>
                    <strong>#{String(p.number).padStart(2, "0")}</strong>
                    <span className="muted">{dur}ث</span>
                  </div>
                </div>
              );
            })}
          </div>
        </div>
      )}

      {/* Stage 4 (Optional): AI Video Generation & Reel Integration */}
      {currentStage === 4 && (
      <div ref={stage5Ref} className="video-stage-card">
        <div className="spread" style={{ gap: 10 }}>
          <div className="row" style={{ gap: 8 }}>
            <VideoSiteLogo
              siteId={videoWorkflowMode === "manual" ? activeVideoSite?.id : settings?.video_api_provider || "gemini"}
              url={videoWorkflowMode === "manual" ? activeVideoSite?.url : undefined}
              size={22}
            />
            <span className="pill video-pill" style={{ fontWeight: 700 }}>
              <Clapperboard size={13} /> مرحله ۴ (اختیاری) — تولید ویدیو و افزودن به ریل
            </span>
            {doneVideosCount > 0 && (
              <span className="pill ok" style={{ fontSize: 12 }}>
                {doneVideosCount} ویدیو در {plansWithVideoCount} پلان ذخیره شد
              </span>
            )}
          </div>

          <div className="row" style={{ gap: 6 }}>
            {onOpenSettings && (
              <button type="button" className="sm ghost" onClick={() => onOpenSettings("video")}>
                <SettingsIcon size={13} /> تنظیمات ویدیو
              </button>
            )}
            <button
              type="button"
              className="sm ghost"
              onClick={() => setStage5Open((v) => !v)}
              aria-expanded={stage5Open}
            >
              {stage5Open ? <ChevronUp size={14} /> : <ChevronDown size={14} />}
              {stage5Open ? "بستن" : "باز کردن"}
            </button>
          </div>
        </div>

        {stage5Open && (
          <div className="video-stage-controls">
            <div className="row" style={{ gap: 10 }}>
              <div className="segmented">
                <button
                  type="button"
                  className={videoWorkflowMode === "api" ? "active" : ""}
                  onClick={() => setVideoWorkflowMode("api")}
                >
                  <Sparkles size={13} /> حالت API
                </button>
                <button
                  type="button"
                  className={videoWorkflowMode === "manual" ? "active" : ""}
                  onClick={() => setVideoWorkflowMode("manual")}
                >
                  <ExternalLink size={13} /> حالت دستی مرورگر (Flow / Seedance / سایت دلخواه)
                </button>
              </div>

              {videoWorkflowMode === "api" ? (
                <div className="row" style={{ gap: 6 }}>
                  <span className="pill" style={{ gap: 6 }}>
                    <VideoProviderLogo provider={settings?.video_api_provider || "gemini"} size={14} />
                    {settings?.video_api_provider === "custom_http"
                      ? "HTTP API سفارشی"
                      : settings?.video_api_provider === "mock"
                      ? "آزمایشی (Mock)"
                      : "Gemini Omni"}
                    {" · "}
                    {settings?.video_duration_sec ?? 5}ث
                    {" · "}
                    {settings?.video_resolution || "720p"}
                    {" · "}
                    <span dir="ltr" style={{ unicodeBidi: "isolate" }}>
                      {projHeight > projWidth ? "9:16" : settings?.video_aspect_ratio || "16:9"}
                    </span>
                  </span>
                </div>
              ) : (
                <div className="row" style={{ gap: 8 }}>
                  <div className="topbar-select-pill" style={{ minHeight: 34 }}>
                    <VideoSiteLogo siteId={activeVideoSite?.id} url={activeVideoSite?.url} size={17} />
                    <select
                      style={{ minWidth: 140 }}
                      value={activeVideoSite?.id || "flow"}
                      onChange={(e) => {
                        setSelectedSiteId(e.target.value);
                        savePremierePref({ video_active_site_id: e.target.value });
                      }}
                      title="سایت تولید ویدیو"
                    >
                      {videoSites.map((site) => (
                        <option key={site.id} value={site.id}>
                          {site.name}
                        </option>
                      ))}
                    </select>
                  </div>
                  <select
                    style={{ width: "auto", minWidth: 175, maxWidth: 280, minHeight: 34, padding: "4px 10px", fontSize: 12.5 }}
                    value={selectedVideoAcctId ?? ""}
                    onChange={(e) => {
                      const val = e.target.value ? Number(e.target.value) : null;
                      setSelectedVideoAcctId(val);
                      api.activateVideoAccount(val ?? 0).catch(() => {});
                    }}
                    title="انتخاب اکانت دستی ویدیو (مجزا از ChatGPT)"
                  >
                    <option value="">پروفایل عمومی ویدیو</option>
                    {videoAccounts.map((va) => (
                      <option key={va.id} value={va.id}>
                        {va.name}{va.email ? ` (${va.email})` : ""}
                      </option>
                    ))}
                  </select>
                  <button
                    type="button"
                    className="sm primary"
                    disabled={openingVideoSite}
                    onClick={handleOpenVideoSite}
                  >
                    {openingVideoSite ? <Loader2 size={13} className="spin" /> : <ExternalLink size={13} />}
                    ورود دستی / باز کردن سایت
                  </button>
                </div>
              )}
            </div>

            {doneVideosCount >= 1 && (
              <button
                type="button"
                className="sm primary"
                disabled={updatingPremiereVideos}
                onClick={handleUpdatePremiereWithVideos}
                title="ساخت مجدد تایم‌لاین پریمیر با جایگزینی ویدیوها در پلان‌های دارای ویدیو"
              >
                {updatingPremiereVideos ? <Loader2 size={13} className="spin" /> : <Video size={13} />}
                بروزرسانی ریل پریمیر با ویدیوها ({plansWithVideoCount} پلان)
              </button>
            )}
          </div>
        )}
      </div>
      )}

      {currentStage === 2 && doneCount > 0 && (
        <div className="stage2-filter-row" role="tablist" aria-label="فیلتر بازبینی پلان‌ها">
          <button
            type="button"
            role="tab"
            aria-selected={reviewFilter === "all"}
            className={`stage2-filter-pill${reviewFilter === "all" ? " active" : ""}`}
            onClick={() => setReviewFilter("all")}
          >
            همه
            <span className="stage2-filter-count">{episode.plans.length}</span>
          </button>
          <button
            type="button"
            role="tab"
            aria-selected={reviewFilter === "pending"}
            className={`stage2-filter-pill${reviewFilter === "pending" ? " active" : ""}`}
            onClick={() => setReviewFilter("pending")}
          >
            بررسی نشده
            <span className="stage2-filter-count">{pendingPlansCount}</span>
          </button>
          <button
            type="button"
            role="tab"
            aria-selected={reviewFilter === "approved"}
            className={`stage2-filter-pill${reviewFilter === "approved" ? " active" : ""}`}
            onClick={() => setReviewFilter("approved")}
          >
            تایید شده
            <span className="stage2-filter-count">{approvedPlansCount}</span>
          </button>
        </div>
      )}

      {currentStage === 2 && (
        visibleStage2Plans.length === 0 ? (
          <div className="stage2-empty-filter">
            <span className="muted">
              {reviewFilter === "approved"
                ? "هنوز پلانی تایید نشده است."
                : "همه پلان‌های آماده بررسی شده‌اند."}
            </span>
            <button type="button" className="sm ghost" onClick={() => setReviewFilter("all")}>
              نمایش همه پلان‌ها
            </button>
          </div>
        ) : (
        <div className="plans-storyboard-grid">
          {visibleStage2Plans.map((p) => {
            const isEditingThis = Boolean(p.id && editingPlanId === p.id);
            const planImages = p.images || [];
            const isSingleUnified = planImages.length <= 1;
            const promptKey = p.id || p.number;
            const isExpanded = Boolean(expandedPrompts[promptKey]);
            const hasPromptOrMood = Boolean((p.frame_text || "").trim() || (p.mood || "").trim());
            const toggleLabel = (p.frame_text || "").trim() && (p.mood || "").trim()
              ? "پرامپت و مود"
              : (p.frame_text || "").trim()
              ? "پرامپت"
              : "مود";

            const otherPlanRefs: { imageId: number; label: string; planNum: number }[] = [];
            for (const op of episode.plans) {
              if (op.id === p.id) continue;
              const doneImgs = (op.images || []).filter((oi) => oi.status === "done");
              if (!doneImgs.length) continue;
              const best = doneImgs.find((oi) => oi.review === "approved") || doneImgs[0];
              otherPlanRefs.push({
                imageId: best.id,
                planNum: op.number,
                label: `پلان ${op.number}${best.review === "approved" ? " (تاییدشده)" : ""}`,
              });
            }
            const prevPlans = otherPlanRefs.filter((r) => r.planNum < p.number).sort((a, b) => b.planNum - a.planNum);
            const otherAfter = otherPlanRefs.filter((r) => r.planNum > p.number).sort((a, b) => a.planNum - b.planNum);
            const continuityOptions = [
              ...(prevPlans.length > 0
                ? [{ imageId: prevPlans[0].imageId, label: `پلان قبلی (${prevPlans[0].label})` }]
                : []),
              ...prevPlans.slice(1).map((r) => ({ imageId: r.imageId, label: r.label })),
              ...otherAfter.map((r) => ({ imageId: r.imageId, label: r.label })),
            ];

            const testUploadNode = freeStageTesting && p.id ? (
              <div className="row" style={{ marginTop: 6 }}>
                <label
                  className="btn-link sm"
                  style={{ cursor: uploadingTestImgPlanId === p.id ? "wait" : "pointer" }}
                  title="آپلود مستقیم تصویر تست برای این پلان (جهت تست مرحله ۳ پریمیر یا مرحله ۴ ویدیو)"
                >
                  {uploadingTestImgPlanId === p.id ? <Loader2 size={13} className="spin" /> : <Upload size={13} />}
                  آپلود تصویر مستقیم برای این پلان
                  <input
                    type="file"
                    accept="image/*,.png,.jpg,.jpeg,.webp"
                    hidden
                    disabled={uploadingTestImgPlanId === p.id}
                    onChange={(e) => {
                      handleUploadTestImage(p, e.target.files?.[0]);
                      e.currentTarget.value = "";
                    }}
                  />
                </label>
              </div>
            ) : null;

            if (isSingleUnified) {
              const singleImg = planImages[0];
              const statusDotCls =
                singleImg?.review === "approved"
                  ? "approved"
                  : singleImg?.review === "rejected"
                  ? "rejected"
                  : "";

              const planBodyNode = (
                <div className="shot-body">
                  <div className="shot-meta-row">
                    <div className="shot-meta-main">
                      {statusDotCls && <span className={`shot-status-dot ${statusDotCls}`} aria-hidden="true" />}
                      <span className="shot-meta-label">پلان {String(p.number).padStart(2, "0")}</span>
                      {p.start_sec != null && p.end_sec != null && (
                        <>
                          <span className="shot-meta-sep" aria-hidden="true">·</span>
                          <span className="shot-meta-time" dir="ltr">
                            {formatPlanTime(p.start_sec)} – {formatPlanTime(p.end_sec)}
                          </span>
                        </>
                      )}
                      {p.id && (
                        <button
                          type="button"
                          className="shot-edit-btn"
                          onClick={() => startEditPlan(p)}
                          title="ویرایش پلان"
                          aria-label="ویرایش پلان"
                        >
                          <Edit3 size={12.5} />
                        </button>
                      )}
                    </div>
                    <div className="shot-meta-actions">
                      {hasPromptOrMood && (
                        <button
                          type="button"
                          className={`shot-prompt-toggle${isExpanded ? " active" : ""}`}
                          onClick={() =>
                            setExpandedPrompts((prev) => ({ ...prev, [promptKey]: !prev[promptKey] }))
                          }
                          aria-expanded={isExpanded}
                        >
                          <span>{toggleLabel}</span>
                          {isExpanded ? <ChevronUp size={12} /> : <ChevronDown size={12} />}
                        </button>
                      )}
                    </div>
                  </div>

                  {p.narration ? (
                    <div className="shot-narration">{p.narration}</div>
                  ) : (
                    !isExpanded && p.frame_text && (
                      <div className="shot-narration is-fallback">{p.frame_text}</div>
                    )
                  )}

                  {isExpanded && hasPromptOrMood && (
                    <div className="shot-prompt-drawer">
                      {p.mood && (
                        <div className="shot-mood-line">
                          <span className="shot-drawer-label">مود:</span>
                          <span>{p.mood}</span>
                        </div>
                      )}
                      {p.frame_text && (
                        <div className="shot-prompt-text">
                          <span className="shot-drawer-label">پرامپت:</span>
                          {p.frame_text}
                        </div>
                      )}
                    </div>
                  )}
                </div>
              );

              if (singleImg) {
                return (
                  <ImageCard
                    key={promptKey}
                    img={singleImg}
                    planNum={p.number}
                    aspectStyle={aspectStyle}
                    isPortrait={isPortrait}
                    showImageSource={Boolean(settings?.ui_show_image_source)}
                    showVariantBadge={false}
                    planHeader={planBodyNode}
                    extraFooter={testUploadNode}
                    continuityOptions={continuityOptions}
                    onZoom={(url, caption, imageId) => setZoom({ url, caption, imageId })}
                    onRefresh={onRefresh}
                    onNotify={onNotify}
                  />
                );
              }

              return (
                <article key={promptKey} className="shot-card">
                  <div
                    className={`shot-media img-frame${isPortrait ? " portrait" : ""}`}
                    style={aspectStyle ? { aspectRatio: aspectStyle } : undefined}
                  >
                    <div className="img-placeholder">
                      <ImageIcon size={20} />
                      <span>هنوز تصویری برای این پلان ساخته نشده است</span>
                    </div>
                  </div>
                  {planBodyNode}
                  {testUploadNode && <div className="shot-footer">{testUploadNode}</div>}
                </article>
              );
            }

            return (
              <div key={promptKey} className="plan-section wide">
                <div className="plan-header">
                  <div className="shot-meta-main">
                    <span className="shot-meta-label">پلان {String(p.number).padStart(2, "0")}</span>
                    {p.start_sec != null && p.end_sec != null && (
                      <>
                        <span className="shot-meta-sep" aria-hidden="true">·</span>
                        <span className="shot-meta-time" dir="ltr">
                          {formatPlanTime(p.start_sec)} – {formatPlanTime(p.end_sec)}
                        </span>
                      </>
                    )}
                  </div>
                  <div className="row" style={{ gap: 6, flexWrap: "nowrap" }}>
                    {hasPromptOrMood && (
                      <button
                        type="button"
                        className={`shot-prompt-toggle${isExpanded ? " active" : ""}`}
                        onClick={() =>
                          setExpandedPrompts((prev) => ({ ...prev, [promptKey]: !prev[promptKey] }))
                        }
                        aria-expanded={isExpanded}
                      >
                        <span>{toggleLabel}</span>
                        {isExpanded ? <ChevronUp size={12} /> : <ChevronDown size={12} />}
                      </button>
                    )}
                    {p.id && (
                      <button
                        type="button"
                        className={`img-ctrl-icon${isEditingThis ? " active" : ""}`}
                        onClick={() => startEditPlan(p)}
                        title="ویرایش پلان"
                        aria-label="ویرایش پلان"
                      >
                        <Edit3 size={14} />
                      </button>
                    )}
                  </div>
                </div>

                {p.narration && <div className="shot-narration">{p.narration}</div>}

                {isExpanded && hasPromptOrMood && (
                  <div className="shot-prompt-drawer" style={{ marginTop: 6 }}>
                    {p.mood && (
                      <div className="shot-mood-line">
                        <span className="shot-drawer-label">مود:</span>
                        <span>{p.mood}</span>
                      </div>
                    )}
                    {p.frame_text && (
                      <div className="shot-prompt-text">
                        <span className="shot-drawer-label">پرامپت:</span>
                        {p.frame_text}
                      </div>
                    )}
                  </div>
                )}

                <div className="image-grid">
                  {planImages.map((img) => (
                    <ImageCard
                      key={img.id}
                      img={img}
                      planNum={p.number}
                      aspectStyle={aspectStyle}
                      isPortrait={isPortrait}
                      showImageSource={Boolean(settings?.ui_show_image_source)}
                      showVariantBadge={planImages.length > 1}
                      continuityOptions={continuityOptions}
                      onZoom={(url, caption, imageId) => setZoom({ url, caption, imageId })}
                      onRefresh={onRefresh}
                      onNotify={onNotify}
                    />
                  ))}
                </div>

                {testUploadNode}
              </div>
            );
          })}
        </div>
        )
      )}

      {/* Stage 4: Dedicated Per-Plan Video Cards */}
      {currentStage === 4 && episode.plans.map((p) => {
        const bestRefImg = getBestRefImage(p);
        const planVideos = p.videos || [];
        const planPromptVal = getPlanPromptText(p);
        const isGeneratingVideo = Boolean(p.id && generatingPlanId === p.id);
        const isUploadingVideo = Boolean(p.id && uploadingVideoPlanId === p.id);

        return (
          <div key={`v-${p.id || p.number}`} className="plan-section">
            <div className="plan-header">
              <div className="row" style={{ gap: 8 }}>
                <strong>پلان {String(p.number).padStart(2, "0")}</strong>
                {planVideos.some((v) => v.status === "done") && (
                  <span className="pill ok">
                    <Video size={11} /> {planVideos.filter((v) => v.status === "done").length} ویدیو
                  </span>
                )}
                {p.frame_text && (
                  <span className="muted" style={{ fontSize: 12.5 }}>{p.frame_text.slice(0, 90)}</span>
                )}
              </div>
              {bestRefImg?.url && (
                <img
                  src={bestRefImg.url}
                  alt={`مرجع پلان ${p.number}`}
                  style={{ width: 64, aspectRatio: aspectStyle, objectFit: "cover", borderRadius: 6, border: "1px solid var(--border)", cursor: "zoom-in" }}
                  onClick={() => setZoom({ url: bestRefImg.url!, caption: `تصویر مرجع پلان ${p.number}` })}
                />
              )}
            </div>

            {/* Stage 5: Saved Plan Videos */}
            {planVideos.length > 0 && (
              <div className="video-grid">
                {planVideos.map((vid) => {
                  const isBusy = busyVideoId === vid.id;
                  const isSelected = Boolean(vid.selected);
                  return (
                    <div key={vid.id} className={`video-card ${isSelected ? "selected" : ""}`}>
                      <div className="video-frame" style={{ aspectRatio: aspectStyle }}>
                        {vid.status === "done" && vid.url ? (
                          <video controls preload="metadata" src={vid.url} />
                        ) : vid.status === "running" ? (
                          <div className="img-placeholder">
                            <Loader2 size={22} className="spin" />
                            <span>در حال تولید ویدیو...</span>
                          </div>
                        ) : vid.status === "failed" ? (
                          <div className="img-placeholder" style={{ color: "var(--bad)" }}>
                            <AlertCircle size={22} />
                            <span>تولید ویدیو ناموفق بود</span>
                            {vid.error && (
                              <span className="muted" style={{ fontSize: 11.5 }}>{vid.error.slice(0, 120)}</span>
                            )}
                          </div>
                        ) : (
                          <div className="img-placeholder">
                            <Clock size={20} />
                            <span>در انتظار...</span>
                          </div>
                        )}
                      </div>

                      <div className="video-controls">
                        <div className="spread">
                          <div className="row" style={{ gap: 6 }}>
                            <span className="pill" style={{ fontSize: 11, padding: "2px 8px" }}>
                              {vid.source_type === "api" ? "API" : "دستی"}
                              {vid.provider_name ? ` · ${vid.provider_name}` : ""}
                            </span>
                            {isSelected && (
                              <span className="pill ok" style={{ fontSize: 11, padding: "2px 8px" }}>
                                <Check size={11} /> فعال در ریل
                              </span>
                            )}
                            {vid.duration_sec ? (
                              <span className="muted" style={{ fontSize: 11.5 }}>{vid.duration_sec}ث</span>
                            ) : null}
                          </div>
                          <div className="row" style={{ gap: 4 }}>
                            {vid.status === "done" && (
                              <button
                                type="button"
                                className="sm ghost"
                                disabled={isBusy}
                                onClick={() => api.revealPlanVideo(vid.id).catch((e) => onNotify(e.message, true))}
                                title="نمایش فایل ویدیو در پوشه"
                              >
                                <FolderOpen size={13} />
                              </button>
                            )}
                            <button
                              type="button"
                              className="sm ghost"
                              style={{ color: "var(--bad)" }}
                              disabled={isBusy}
                              onClick={() => handleDeleteVideo(vid)}
                              title="حذف ویدیو"
                            >
                              <Trash2 size={13} />
                            </button>
                          </div>
                        </div>

                        {vid.status === "done" && (
                          <div className="row" style={{ gap: 6 }}>
                            {!isSelected && (
                              <button
                                type="button"
                                className="sm"
                                disabled={isBusy}
                                onClick={() => handleSelectVideo(vid)}
                              >
                                <Check size={13} /> انتخاب برای ریل
                              </button>
                            )}
                            <button
                              type="button"
                              className="sm primary"
                              disabled={isBusy}
                              onClick={() => handleSendVideoToPremiere(vid, "replace")}
                              title="جایگزینی این ویدیو به جای تصویر پلان در تایم‌لاین پریمیر"
                            >
                              {isBusy ? <Loader2 size={12} className="spin" /> : <Film size={12} />}
                              جایگزینی در ریل
                            </button>
                            <button
                              type="button"
                              className="sm"
                              disabled={isBusy}
                              onClick={() => handleSendVideoToPremiere(vid, "add")}
                              title="افزودن این ویدیو روی ترک جداگانه در تایم‌لاین پریمیر"
                            >
                              <Layers size={12} /> افزودن به ریل
                            </button>
                          </div>
                        )}
                      </div>
                    </div>
                  );
                })}
              </div>
            )}

            {/* Stage 5: Compact Per-Plan Video Prep Toolbar */}
            {stage5Open && (
              <div className="plan-video-prep">
                <div className="spread" style={{ gap: 8, marginBottom: 6 }}>
                  <span className="muted" style={{ fontSize: 12, fontWeight: 600 }}>
                    آماده‌سازی پلان برای ویدیو
                  </span>
                  {bestRefImg && (
                    <span className="muted" style={{ fontSize: 11.5 }}>
                      تصویر مرجع: تصویر {bestRefImg.idx}
                      {bestRefImg.review === "approved" ? " (تاییدشده)" : ""}
                    </span>
                  )}
                </div>

                {(p.video_note || "").trim() && (
                  <div className="muted" style={{ fontSize: 11.5, marginBottom: 6, whiteSpace: "pre-wrap", lineHeight: 1.5 }}>
                    <strong>یادداشت ویدیو از دکوپاژ:</strong> {p.video_note}
                  </div>
                )}

                <div className="row" style={{ gap: 8, alignItems: "stretch" }}>
                  <input
                    type="text"
                    className={p.prompt_en ? "mono" : undefined}
                    style={{ flex: 1, minWidth: 220, fontSize: 12.5, padding: "6px 10px" }}
                    value={planPromptVal}
                    onChange={(e) => {
                      if (!p.id) return;
                      const val = e.target.value;
                      setVideoPrompts((prev) => ({ ...prev, [p.id!]: val }));
                    }}
                    placeholder="پرامپت ویدیو..."
                  />

                  <button
                    type="button"
                    className="sm primary"
                    disabled={!p.id || isGeneratingVideo || isUploadingVideo}
                    onClick={() => handleGeneratePlanVideo(p)}
                    title="تولید مستقیم ویدیو با Video API تنظیم‌شده"
                  >
                    {isGeneratingVideo ? <Loader2 size={13} className="spin" /> : <Clapperboard size={13} />}
                    تولید با API
                  </button>

                  <button
                    type="button"
                    className="sm"
                    onClick={() => handleCopyPrompt(p)}
                    title="کپی پرامپت ویدیو برای چسباندن در Flow یا Seedance"
                  >
                    <Copy size={13} /> کپی پرامپت
                  </button>

                  <button
                    type="button"
                    className="sm"
                    disabled={!bestRefImg}
                    onClick={() => handleCopyRefImage(p, bestRefImg)}
                    title="کپی تصویر مرجع در کلیپ‌بورد (یا نمایش در پوشه)"
                  >
                    <ImageIcon size={13} /> کپی تصویر مرجع
                  </button>

                  <button
                    type="button"
                    className="sm"
                    disabled={!bestRefImg}
                    onClick={() => handleRevealRefImage(bestRefImg)}
                    title="نمایش تصویر مرجع در پوشه ویندوز برای کشیدن به مرورگر"
                  >
                    <FolderOpen size={13} /> نمایش تصویر مرجع
                  </button>

                  <label
                    className="btn-link sm"
                    style={{ cursor: isUploadingVideo ? "wait" : "pointer", whiteSpace: "nowrap" }}
                    title="آپلود و ذخیره فایل ویدیوی تولیدشده در سایت‌های دستی"
                  >
                    {isUploadingVideo ? <Loader2 size={13} className="spin" /> : <Upload size={13} />}
                    آپلود / ذخیره ویدیو
                    <input
                      type="file"
                      accept="video/*,.mp4,.mov,.webm,.mkv"
                      hidden
                      disabled={!p.id || isUploadingVideo || isGeneratingVideo}
                      onChange={(e) => {
                        handleUploadPlanVideo(p, e.target.files?.[0]);
                        e.currentTarget.value = "";
                      }}
                    />
                  </label>
                </div>
              </div>
            )}
          </div>
        );
      })}

      {editingPlan && (() => {
        const previewImg = (editingPlan.images || []).find((im) => im.status === "done" && im.url);
        const isSavingModal = Boolean(editingPlan.id && savingPlanId === editingPlan.id);
        return (
          <div
            className="backdrop"
            onClick={() => {
              if (!isSavingModal) setEditingPlanId(null);
            }}
          >
            <div
              className="modal plan-edit-modal"
              role="dialog"
              aria-modal="true"
              aria-label={`ویرایش پلان ${String(editingPlan.number).padStart(2, "0")}`}
              onClick={(e) => e.stopPropagation()}
            >
              <div className="modal-head">
                <div className="row" style={{ gap: 8, flexWrap: "nowrap", minWidth: 0 }}>
                  <strong style={{ fontSize: 15 }}>
                    ویرایش پلان {String(editingPlan.number).padStart(2, "0")}
                  </strong>
                  {editingPlan.start_sec != null && editingPlan.end_sec != null && (
                    <span className="plan-time-chip" dir="ltr">
                      {formatPlanTime(editingPlan.start_sec)} – {formatPlanTime(editingPlan.end_sec)}
                    </span>
                  )}
                </div>
                <button
                  type="button"
                  className="img-ctrl-icon"
                  disabled={isSavingModal}
                  onClick={() => setEditingPlanId(null)}
                  title="بستن (Esc)"
                  aria-label="بستن"
                >
                  <X size={16} />
                </button>
              </div>
              <div className="modal-body">
                {previewImg?.url && (
                  <div className="plan-edit-preview">
                    <img src={previewImg.url} alt={`پلان ${editingPlan.number}`} />
                    <div className="plan-edit-preview-info">
                      <span className="plan-edit-preview-title">
                        پیش‌نمایش تصویر فعلی پلان {String(editingPlan.number).padStart(2, "0")}
                      </span>
                      <span className="plan-edit-preview-sub">
                        {editingPlan.narration || editingPlan.frame_text || "ویرایش متن بدون تغییر در چیدمان صفحه انجام می‌شود."}
                      </span>
                    </div>
                  </div>
                )}
                <div className="grid-2" style={{ gap: 12 }}>
                  <div className="field">
                    <label>دکوپاژ / نریشن</label>
                    <textarea
                      rows={4}
                      value={editPlanNarration}
                      onChange={(e) => setEditPlanNarration(e.target.value)}
                    />
                  </div>
                  <div className="field">
                    <label>پرامپت فارسی</label>
                    <textarea
                      rows={4}
                      value={editPlanFrame}
                      onChange={(e) => setEditPlanFrame(e.target.value)}
                    />
                  </div>
                </div>
                <div className="grid-2" style={{ gap: 12, marginTop: 12 }}>
                  <div className="field">
                    <label>پرامپت انگلیسی</label>
                    <textarea
                      dir="ltr"
                      className="en-prompt-box"
                      rows={4}
                      value={editPlanPromptEn}
                      onChange={(e) => setEditPlanPromptEn(e.target.value)}
                    />
                  </div>
                  <div className="field">
                    <label>مود / حس (اختیاری)</label>
                    <input
                      type="text"
                      value={editPlanMood}
                      onChange={(e) => setEditPlanMood(e.target.value)}
                    />
                  </div>
                </div>
              </div>
              <div className="plan-edit-modal-foot">
                <button
                  type="button"
                  className="sm ghost"
                  disabled={isSavingModal}
                  onClick={() => setEditingPlanId(null)}
                >
                  انصراف
                </button>
                <div className="row" style={{ gap: 8, flexWrap: "wrap" }}>
                  <button
                    type="button"
                    className="sm"
                    disabled={isSavingModal}
                    onClick={() => saveEditPlan(editingPlan, false)}
                  >
                    {isSavingModal ? <Loader2 size={13} className="spin" /> : <Check size={13} />}
                    ذخیره متن
                  </button>
                  <button
                    type="button"
                    className="sm primary"
                    disabled={isSavingModal}
                    onClick={() => saveEditPlan(editingPlan, true)}
                  >
                    {isSavingModal ? <Loader2 size={13} className="spin" /> : <RefreshCw size={13} />}
                    ذخیره و تولید مجدد تصاویر
                  </button>
                </div>
              </div>
            </div>
          </div>
        );
      })()}

      {zoom && (
        <div
          className={`lightbox${activeLightboxItem && lightboxRejectOpen ? " has-reject-bar" : ""}`}
          onClick={() => setZoom(null)}
        >
          <button
            type="button"
            className="lightbox-close"
            onClick={(e) => {
              e.stopPropagation();
              setZoom(null);
            }}
            title="بستن (Esc)"
            aria-label="بستن"
          >
            <X size={18} />
          </button>

          {activeLightboxItem && lightboxItems.length > 1 && (
            <>
              <button
                type="button"
                className="lightbox-nav prev"
                onClick={(e) => {
                  e.stopPropagation();
                  stepLightbox(-1);
                }}
                title="تصویر قبلی (→)"
                aria-label="تصویر قبلی"
              >
                <ChevronRight size={20} />
              </button>
              <button
                type="button"
                className="lightbox-nav next"
                onClick={(e) => {
                  e.stopPropagation();
                  stepLightbox(1);
                }}
                title="تصویر بعدی (←)"
                aria-label="تصویر بعدی"
              >
                <ChevronLeft size={20} />
              </button>
            </>
          )}

          <img
            src={activeLightboxItem ? activeLightboxItem.url : zoom.url}
            alt={activeLightboxItem ? activeLightboxItem.caption : zoom.caption}
            onClick={(e) => e.stopPropagation()}
          />

          {activeLightboxItem && lightboxRejectOpen && (
            <div className="lightbox-reject-bar" onClick={(e) => e.stopPropagation()}>
              <input
                type="text"
                autoFocus
                value={lightboxComment}
                onChange={(e) => setLightboxComment(e.target.value)}
                onKeyDown={(e) => {
                  if (e.key === "Enter" && lightboxComment.trim()) {
                    e.preventDefault();
                    submitLightboxReject(true);
                  }
                }}
                placeholder="توضیح اصلاحیه (مثلاً: نور گرم‌تر شود)..."
              />
              <button
                type="button"
                className="lightbox-fix-btn"
                disabled={lightboxBusy || !lightboxComment.trim()}
                onClick={() => submitLightboxReject(true)}
              >
                {lightboxBusy ? <Loader2 size={13} className="spin" /> : null}
                اصلاح و ساخت مجدد
              </button>
              <button
                type="button"
                className="lightbox-reject-only"
                disabled={lightboxBusy}
                onClick={() => submitLightboxReject(false)}
                title="فقط رد بدون بازتولید"
              >
                رد
              </button>
            </div>
          )}

          <div className="lightbox-dock" onClick={(e) => e.stopPropagation()}>
            <div className="lightbox-meta">
              <span>{activeLightboxItem ? activeLightboxItem.caption : zoom.caption}</span>
              {activeLightboxItem && lightboxItems.length > 1 && (
                <span className="lightbox-counter" dir="ltr">
                  {lightboxIdx + 1} / {lightboxItems.length}
                </span>
              )}
            </div>
            {activeLightboxItem && (
              <>
                <span className="lightbox-sep" aria-hidden="true" />
                <div className="lightbox-actions">
                  <button
                    type="button"
                    className={`lightbox-approve ${activeLightboxItem.review === "approved" ? "approved" : ""}`}
                    disabled={lightboxBusy}
                    onClick={approveLightboxItem}
                    title="تایید تصویر"
                  >
                    {lightboxBusy ? <Loader2 size={14} className="spin" /> : <ThumbsUp size={14} />}
                    {activeLightboxItem.review === "approved" ? "تاییدشده ✓" : "تایید"}
                  </button>
                  <button
                    type="button"
                    className={`lightbox-reject-icon ${
                      activeLightboxItem.review === "rejected" || lightboxRejectOpen ? "active" : ""
                    }`}
                    disabled={lightboxBusy}
                    onClick={() => setLightboxRejectOpen((v) => !v)}
                    title="رد یا اصلاح تصویر"
                    aria-label="رد یا اصلاح تصویر"
                  >
                    <ThumbsDown size={14} />
                  </button>
                  <button
                    type="button"
                    className="lightbox-qa-icon"
                    disabled={lightboxBusy}
                    onClick={runLightboxQa}
                    title="بررسی کیفیت تصویری (Visual QA)"
                    aria-label="بررسی کیفیت تصویری"
                  >
                    <Sparkles size={14} />
                  </button>
                </div>
              </>
            )}
          </div>
        </div>
      )}
    </>
  );
}
