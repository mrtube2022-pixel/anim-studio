import { useEffect, useRef, useState } from "react";
import {
  AlertTriangle,
  Check,
  ChevronDown,
  ChevronUp,
  Download,
  Eye,
  FileSpreadsheet,
  FolderOpen,
  Loader2,
  Music,
  Pause,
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
import { EpisodeCharactersPanel } from "./EpisodeCharactersPanel";

interface Props {
  episode: Episode;
  imagesPerPlan: number;
  projectRefs?: { slot: number; url: string }[];
  wordsPerSec?: number;
  freeStageTesting?: boolean;
  onUpdated: (ep: Episode, startedImages?: boolean) => void;
  onSeriesRefresh?: () => void;
  onBackToGallery?: () => void;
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

const FA_TO_EN_DIGITS: Record<string, string> = {
  "۰": "0", "۱": "1", "۲": "2", "۳": "3", "۴": "4",
  "۵": "5", "۶": "6", "۷": "7", "۸": "8", "۹": "9",
  "٠": "0", "١": "1", "٢": "2", "٣": "3", "٤": "4",
  "٥": "5", "٦": "6", "٧": "7", "٨": "8", "٩": "9",
};

const NUM_ITEM_RE = /^\s*(?:\(([0-9۰-۹٠-٩]+)\)|([0-9۰-۹٠-٩]+)\s*[-–—.)]|([•▪◦*]))\s*(.*)$/;
const SHOT_ITEM_RE =
  /^\s*(?:همان\s+نمای\s+[^:\n]{1,30}|نمای\s+[^:：\n]{1,28}|اکستریم\s*(?:کلوز\s*آپ|لانگ\s*شات)|مدیوم\s*(?:کلوز\s*آپ|لانگ\s*شات|شات)?|واید\s*شات|کلوز\s*آپ|لانگ\s*شات|اور\s*شولدر|تو\s*شات|فول\s*شات|wide\s*shot|close[- ]?up|medium\s*shot)(?:\s*[:：\-–]\s*|\s+).*$/i;

function splitDecoupageOptions(text?: string): { items: string[]; kind: "numbered" | "shot" | "single" } {
  const raw = (text || "").trim();
  if (!raw) return { items: [], kind: "single" };
  const lines = raw
    .replace(/\r\n/g, "\n")
    .split("\n")
    .map((l) => l.trim())
    .filter(Boolean);
  if (lines.length < 2) return { items: [raw], kind: "single" };

  if (lines.filter((l) => NUM_ITEM_RE.test(l)).length >= 2) {
    const items: string[] = [];
    for (const l of lines) {
      const m = l.match(NUM_ITEM_RE);
      if (m && (m[4] || "").trim()) {
        items.push((m[4] || "").trim());
      } else if (items.length > 0) {
        items[items.length - 1] = `${items[items.length - 1]}\n${l}`.trim();
      } else {
        items.push(l);
      }
    }
    const clean = items.filter(Boolean);
    return clean.length >= 2 ? { items: clean, kind: "numbered" } : { items: [raw], kind: "single" };
  }

  if (lines.filter((l) => SHOT_ITEM_RE.test(l)).length >= 2) {
    const items: string[] = [];
    for (const l of lines) {
      if (SHOT_ITEM_RE.test(l)) {
        items.push(l);
      } else if (items.length > 0) {
        items[items.length - 1] = `${items[items.length - 1]}\n${l}`.trim();
      } else {
        items.push(l);
      }
    }
    const clean = items.filter(Boolean);
    return clean.length >= 2 ? { items: clean, kind: "shot" } : { items: [raw], kind: "single" };
  }

  return { items: [raw], kind: "single" };
}

function parseSelectedIndices(raw: string | undefined, total: number): number[] {
  if (total <= 0) return [];
  const s = (raw || "").trim();
  if (!s) return Array.from({ length: total }, (_, i) => i);
  try {
    const parsed = JSON.parse(s);
    if (!Array.isArray(parsed)) return Array.from({ length: total }, (_, i) => i);
    const seen = new Set<number>();
    const out: number[] = [];
    for (const v of parsed) {
      const iv = Number(v);
      if (Number.isInteger(iv) && iv >= 0 && iv < total && !seen.has(iv)) {
        seen.add(iv);
        out.push(iv);
      }
    }
    return out.sort((a, b) => a - b);
  } catch {
    return Array.from({ length: total }, (_, i) => i);
  }
}

function serializeOptions(items: string[], kind: "numbered" | "shot"): string {
  if (kind === "numbered") {
    return items.map((it, idx) => `${idx + 1}- ${it}`).join("\n");
  }
  return items.join("\n");
}

function toPersianDigits(n: number): string {
  const rev: Record<string, string> = Object.fromEntries(
    Object.entries(FA_TO_EN_DIGITS).slice(0, 10).map(([fa, en]) => [en, fa])
  );
  return String(n).replace(/\d/g, (d) => rev[d] || d);
}

function plansSignature(list: Plan[]): string {
  return JSON.stringify(
    list.map((p) => [
      p.id ?? null,
      p.number,
      p.narration || "",
      p.decoupage_text || "",
      p.video_note || "",
      p.selected_decoupages || "",
      p.frame_text || "",
      p.prompt_en || "",
      p.mood || "",
    ])
  );
}

function formatAudioTime(sec: number): string {
  const s = Math.max(0, Math.floor(Number.isFinite(sec) ? sec : 0));
  const m = Math.floor(s / 60);
  const r = s % 60;
  return `${m}:${String(r).padStart(2, "0")}`;
}

export function DecoupageEditor({
  episode,
  imagesPerPlan,
  projectRefs = [],
  freeStageTesting,
  onUpdated,
  onSeriesRefresh,
  onBackToGallery,
  onNotify,
}: Props) {
  const [plans, setPlans] = useState<Plan[]>(episode.plans);
  const [busy, setBusy] = useState(false);
  const [generatingPrompts, setGeneratingPrompts] = useState(false);
  const [syncingExcel, setSyncingExcel] = useState(false);
  const [importingExcel, setImportingExcel] = useState(false);
  const [openingExcel, setOpeningExcel] = useState(false);
  const [downloadingExcel, setDownloadingExcel] = useState(false);
  const [uploadingAudio, setUploadingAudio] = useState(false);
  const [excelMenuOpen, setExcelMenuOpen] = useState(false);
  const excelMenuRef = useRef<HTMLDivElement | null>(null);
  const excelInputRef = useRef<HTMLInputElement | null>(null);
  const audioElRef = useRef<HTMLAudioElement | null>(null);

  useEffect(() => {
    if (!excelMenuOpen) return;
    const onDown = (e: MouseEvent) => {
      if (excelMenuRef.current && !excelMenuRef.current.contains(e.target as Node)) {
        setExcelMenuOpen(false);
      }
    };
    const onKey = (e: KeyboardEvent) => {
      if (e.key === "Escape") setExcelMenuOpen(false);
    };
    window.addEventListener("mousedown", onDown);
    window.addEventListener("keydown", onKey);
    return () => {
      window.removeEventListener("mousedown", onDown);
      window.removeEventListener("keydown", onKey);
    };
  }, [excelMenuOpen]);
  const [audioPlaying, setAudioPlaying] = useState(false);
  const [audioCur, setAudioCur] = useState(0);
  const [audioDur, setAudioDur] = useState(0);

  useEffect(() => {
    setAudioPlaying(false);
    setAudioCur(0);
    setAudioDur(0);
    if (audioElRef.current) {
      try {
        audioElRef.current.pause();
        audioElRef.current.currentTime = 0;
      } catch {
        /* ignore */
      }
    }
  }, [episode.audio_url]);

  function toggleAudioPlay() {
    const el = audioElRef.current;
    if (!el) return;
    if (el.paused) {
      el.play().catch(() => {});
    } else {
      el.pause();
    }
  }

  function seekAudio(e: React.MouseEvent<HTMLDivElement>) {
    const el = audioElRef.current;
    const total = audioDur || episode.audio_sec || 0;
    if (!el || total <= 0) return;
    const rect = e.currentTarget.getBoundingClientRect();
    const ratio = Math.min(1, Math.max(0, (e.clientX - rect.left) / rect.width));
    el.currentTime = ratio * total;
    setAudioCur(el.currentTime);
  }
  const [analysisOpen, setAnalysisOpen] = useState(true);
  const [bibleOpen, setBibleOpen] = useState(Boolean(episode.visual_bible));
  const [buildingBible, setBuildingBible] = useState(false);
  const [splitting, setSplitting] = useState(false);
  const [expanding, setExpanding] = useState(false);
  const [rawModeRows, setRawModeRows] = useState<Record<number, boolean>>({});
  const [tagPickerRow, setTagPickerRow] = useState<number | null>(null);
  const [tagPickerQuery, setTagPickerQuery] = useState("");

  useEffect(() => {
    if (tagPickerRow === null) return;
    const onDown = (e: MouseEvent) => {
      const target = e.target as HTMLElement | null;
      if (!target?.closest?.(".plan-tag-popover") && !target?.closest?.(".plan-tag-trigger")) {
        setTagPickerRow(null);
      }
    };
    const onKey = (e: KeyboardEvent) => {
      if (e.key === "Escape") setTagPickerRow(null);
    };
    window.addEventListener("mousedown", onDown);
    window.addEventListener("keydown", onKey);
    return () => {
      window.removeEventListener("mousedown", onDown);
      window.removeEventListener("keydown", onKey);
    };
  }, [tagPickerRow]);
  const [showRedoBox, setShowRedoBox] = useState(episode.plans.length === 0 || Boolean(episode.error));
  const [feedback, setFeedback] = useState("");
  const [style, setStyle] = useState<DirectingStyle>(episode.directing_style || "balanced");
  const [preview, setPreview] = useState<{ num: number; text: string } | null>(null);
  const focusedCellRef = useRef<{
    index: number;
    field: "narration" | "decoupage_text" | "frame_text" | "prompt_en";
    el: HTMLTextAreaElement;
    optionIdx?: number;
  } | null>(null);

  const hasPrompts =
    episode.workflow_stage === "prompts" ||
    plans.some((p) => Boolean((p.frame_text || "").trim() || (p.prompt_en || "").trim()));
  const [showPromptsPanel, setShowPromptsPanel] = useState<boolean>(hasPrompts);
  const stage: "decoupage" | "prompts" = hasPrompts ? "prompts" : "decoupage";
  const excelFilename = stage === "decoupage" ? "01_decoupage.xlsx" : "02_decoupage_prompts.xlsx";
  const smartAnalysis = parseSmartAnalysis(episode.smart_analysis);

  const lastServerEpRef = useRef<{ id: number; stage: string; sig: string }>({
    id: episode.id,
    stage: episode.workflow_stage || "",
    sig: plansSignature(episode.plans),
  });
  const serverPlansSnapshotRef = useRef<Plan[]>(episode.plans);

  useEffect(() => {
    const nextSig = plansSignature(episode.plans);
    const nextStage = episode.workflow_stage || "";
    const idChanged = episode.id !== lastServerEpRef.current.id;
    const stageChanged = nextStage !== lastServerEpRef.current.stage;
    const sigChanged = nextSig !== lastServerEpRef.current.sig;
    if (idChanged || stageChanged || sigChanged) {
      setPlans(episode.plans);
      lastServerEpRef.current = { id: episode.id, stage: nextStage, sig: nextSig };
      serverPlansSnapshotRef.current = episode.plans;
      const nextHasPrompts =
        nextStage === "prompts" ||
        episode.plans.some((p) => Boolean((p.frame_text || "").trim() || (p.prompt_en || "").trim()));
      if (idChanged) {
        setRawModeRows({});
        setShowPromptsPanel(nextHasPrompts);
      } else if (nextHasPrompts) {
        setShowPromptsPanel(true);
      }
    }
  }, [episode.id, episode.plans, episode.workflow_stage]);

  useEffect(() => {
    setStyle(episode.directing_style || "balanced");
    setShowRedoBox(episode.plans.length === 0 || Boolean(episode.error));
  }, [episode.id, episode.directing_style, episode.error]);

  function updatePlan(idx: number, patch: Partial<Plan>) {
    setPlans((prev) => prev.map((p, i) => (i === idx ? { ...p, ...patch } : p)));
  }

  function insertTagIntoPlan(
    index: number,
    field: "narration" | "decoupage_text" | "frame_text" | "prompt_en",
    rawTag: string,
    el?: HTMLTextAreaElement | null,
    optionIdx?: number
  ) {
    const formatted = `@${rawTag.trim().replace(/^[@#]+/, "")}`;
    if (!formatted || formatted === "@") return;
    setPlans((prev) =>
      prev.map((p, i) => {
        if (i !== index) return p;
        if (field === "decoupage_text" && optionIdx !== undefined) {
          const parsed = splitDecoupageOptions(p.decoupage_text);
          if (parsed.kind !== "single" && optionIdx >= 0 && optionIdx < parsed.items.length) {
            const curItem = parsed.items[optionIdx] || "";
            let nextItem = curItem;
            let nextCursor = curItem.length;
            if (el && typeof el.selectionStart === "number" && typeof el.selectionEnd === "number") {
              const s = el.selectionStart;
              const e = el.selectionEnd;
              const before = curItem.slice(0, s);
              const after = curItem.slice(e);
              const prefix = before && !/\s$/.test(before) ? " " : "";
              const suffix = after && !/^\s/.test(after) ? " " : "";
              nextItem = `${before}${prefix}${formatted}${suffix}${after}`;
              nextCursor = (before + prefix + formatted).length;
            } else {
              const sep = curItem && !/\s$/.test(curItem) ? " " : "";
              nextItem = `${curItem}${sep}${formatted}`;
              nextCursor = nextItem.length;
            }
            if (el) {
              requestAnimationFrame(() => {
                el.focus();
                try {
                  el.setSelectionRange(nextCursor, nextCursor);
                } catch {
                  /* ignore */
                }
              });
            }
            const nextItems = parsed.items.map((it, oi) => (oi === optionIdx ? nextItem : it));
            return { ...p, decoupage_text: serializeOptions(nextItems, parsed.kind) };
          }
        }
        const cur = String(p[field] || "");
        let next = cur;
        let nextCursor = cur.length;
        if (el && typeof el.selectionStart === "number" && typeof el.selectionEnd === "number") {
          const s = el.selectionStart;
          const e = el.selectionEnd;
          const before = cur.slice(0, s);
          const after = cur.slice(e);
          const prefix = before && !/\s$/.test(before) ? " " : "";
          const suffix = after && !/^\s/.test(after) ? " " : "";
          next = `${before}${prefix}${formatted}${suffix}${after}`;
          nextCursor = (before + prefix + formatted).length;
        } else {
          const sep = cur && !/\s$/.test(cur) ? " " : "";
          next = `${cur}${sep}${formatted}`;
          nextCursor = next.length;
        }
        if (el) {
          requestAnimationFrame(() => {
            el.focus();
            try {
              el.setSelectionRange(nextCursor, nextCursor);
            } catch {
              /* ignore */
            }
          });
        }
        return { ...p, [field]: next };
      })
    );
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
        decoupage_text: "",
        video_note: "",
        selected_decoupages: "",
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
      (p) =>
        (p.narration || "").trim() ||
        (p.decoupage_text || "").trim() ||
        (p.frame_text || "").trim() ||
        (p.prompt_en || "").trim()
    );
  }

  const isCompletedOrStarted = episode.status !== "draft";

  async function saveDraft(silent = false): Promise<Episode | null> {
    const valid = validPlans();
    if (!valid.length) {
      onNotify("حداقل یک پلان لازم است.", true);
      return null;
    }
    setBusy(true);
    try {
      let updated: Episode = episode;
      if (isCompletedOrStarted) {
        for (const p of valid) {
          if (!p.id) continue;
          const orig = episode.plans.find((op) => op.id === p.id);
          const changed =
            !orig ||
            (orig.narration || "") !== (p.narration || "") ||
            (orig.decoupage_text || "") !== (p.decoupage_text || "") ||
            (orig.video_note || "") !== (p.video_note || "") ||
            (orig.selected_decoupages || "") !== (p.selected_decoupages || "") ||
            (orig.frame_text || "") !== (p.frame_text || "") ||
            (orig.prompt_en || "") !== (p.prompt_en || "") ||
            (orig.mood || "") !== (p.mood || "");
          if (changed) {
            updated = await api.updatePlan(p.id, {
              narration: p.narration,
              decoupage_text: p.decoupage_text,
              video_note: p.video_note,
              selected_decoupages: p.selected_decoupages,
              frame_text: p.frame_text,
              prompt_en: p.prompt_en,
              mood: p.mood,
            });
          }
        }
        if (!silent) onNotify("تغییرات پلان‌ها بدون حذف تصاویر ذخیره شد.");
      } else {
        updated = await api.putPlans(episode.id, valid);
        if (!silent) onNotify(`تغییرات ذخیره شد و فایل ${excelFilename} بروزرسانی گردید.`);
      }
      onUpdated(updated);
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
      setShowPromptsPanel(true);
      onUpdated(updated);
      setFeedback("");
      setShowRedoBox(false);
      onNotify("پرامپت فارسی و انگلیسی پلان‌ها ساخته شد و زیر هر پلان نمایش داده شد!");
    } catch (e: unknown) {
      onNotify((e as Error).message, true);
    } finally {
      setGeneratingPrompts(false);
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

  async function handleAlignAudio() {
    try {
      const updated = await api.alignEpisodeAudio(episode.id);
      onUpdated(updated);
      onNotify("هم‌ترازی دقیق صدا با متن پلان‌ها شروع شد (آفلاین — مدل medium).");
    } catch (e: unknown) {
      onNotify((e as Error).message, true);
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

  async function handleBuildVisualBible() {
    setBuildingBible(true);
    try {
      const updated = await api.buildVisualBible(episode.id);
      onUpdated(updated);
      setBibleOpen(true);
      onNotify("شناسنامه بصری قسمت ساخته شد.");
    } catch (e: unknown) {
      onNotify((e as Error).message, true);
    } finally {
      setBuildingBible(false);
    }
  }

  async function handleSplitNarrationDecoupage() {
    const valid = validPlans();
    if (!valid.length) {
      onNotify("هیچ پلانی برای تفکیک وجود ندارد.", true);
      return;
    }
    setSplitting(true);
    try {
      await api.putPlans(episode.id, valid);
      const res = await api.splitNarrationDecoupage(episode.id);
      onUpdated(res.episode);
      onNotify(
        res.used_llm
          ? "متن نریشن و دکوپاژ پلان‌ها با هوش مصنوعی تفکیک شد."
          : "تفکیک اولیه انجام شد (مدل هوش مصنوعی در دسترس نبود)."
      );
    } catch (e: unknown) {
      onNotify((e as Error).message, true);
    } finally {
      setSplitting(false);
    }
  }

  async function handleExpandDecoupages() {
    const valid = validPlans();
    if (!valid.length) {
      onNotify("هیچ پلانی برای تفکیک وجود ندارد.", true);
      return;
    }
    setExpanding(true);
    try {
      await api.putPlans(episode.id, valid);
      const updated = await api.expandDecoupages(episode.id);
      onUpdated(updated);
      onNotify(`شات‌های انتخاب‌شده به ${updated.plans.length} ردیف مستقل باز شدند.`);
    } catch (e: unknown) {
      onNotify((e as Error).message, true);
    } finally {
      setExpanding(false);
    }
  }

  const anyBusy = busy || generatingPrompts || syncingExcel || importingExcel || buildingBible || splitting || expanding;
  const totalExpandedShots = plans.reduce((acc, p) => {
    const parsed = splitDecoupageOptions(p.decoupage_text);
    if (parsed.items.length <= 1) return acc + 1;
    const sel = parseSelectedIndices(p.selected_decoupages, parsed.items.length);
    return acc + Math.max(1, sel.length);
  }, 0);
  const hasUnexpandedMulti = plans.some((p) => splitDecoupageOptions(p.decoupage_text).items.length >= 2);
  const allPlanTags = (() => {
    const seen = new Set<string>();
    const out: { key: string; name: string; tag: string; english_tag: string; isObject: boolean }[] = [];
    for (const c of episode.characters || []) {
      const k = (c.english_tag || c.tag || c.name || "").trim().replace(/^[@#]+/, "").toLowerCase();
      if (k) seen.add(k);
      out.push({ key: `e-${c.id}`, name: c.name, tag: c.tag, english_tag: c.english_tag, isObject: false });
    }
    for (const sa of episode.series_assets || []) {
      const k = (sa.english_tag || sa.tag || sa.name || "").trim().replace(/^[@#]+/, "").toLowerCase();
      if (k && seen.has(k)) continue;
      if (k) seen.add(k);
      out.push({
        key: `s-${sa.id}`,
        name: sa.name,
        tag: sa.tag,
        english_tag: sa.english_tag,
        isObject: sa.kind === "object",
      });
    }
    for (const pa of episode.project_assets || []) {
      const k = (pa.english_tag || pa.tag || pa.name || "").trim().replace(/^[@#]+/, "").toLowerCase();
      if (k && seen.has(k)) continue;
      if (k) seen.add(k);
      out.push({
        key: `p-${pa.id}`,
        name: pa.name,
        tag: pa.tag,
        english_tag: pa.english_tag,
        isObject: pa.kind === "object",
      });
    }
    return out;
  })();

  return (
    <div style={{ display: "flex", flexDirection: "column", gap: 16 }}>
      {/* Clean Single-Row Stage Action Bar */}
      <div className="excel-stage-card">
        <input
          ref={excelInputRef}
          type="file"
          accept=".xlsx,.xlsm"
          hidden
          disabled={anyBusy}
          onChange={(e) => {
            handleImportExcel(e.target.files?.[0]);
            e.currentTarget.value = "";
          }}
        />

        <div className="stage-bar-identity">
          <div className="stage-bar-title-wrap">
            {!/^تست سریع مرحله\s*\d+$/.test((episode.name || "").trim()) && (
              <strong className="stage-bar-title" title={episode.name}>
                {episode.name}
              </strong>
            )}
            <span className="stage-bar-meta">
              <span className="stage-dot" aria-hidden="true" />
              مرحله ۱ · دکوپاژ و پرامپت
              <span aria-hidden="true">·</span>
              {plans.length} پلان
              {hasPrompts && (
                <>
                  <span aria-hidden="true">·</span>
                  <span style={{ color: "var(--ok)", fontWeight: 600 }}>پرامپت آماده</span>
                </>
              )}
            </span>
          </div>
        </div>

        <div className="stage-bar-controls">
          <div className="stage-excel-wrap" ref={excelMenuRef}>
            <button
              type="button"
              className="sm stage-surface-btn"
              disabled={anyBusy}
              onClick={() => setExcelMenuOpen((v) => !v)}
              aria-expanded={excelMenuOpen}
              title={`عملیات اکسل (${excelFilename})`}
            >
              {openingExcel || downloadingExcel || syncingExcel || importingExcel ? (
                <Loader2 size={13} className="spin" />
              ) : (
                <FileSpreadsheet size={13} />
              )}
              اکسل
              <ChevronDown size={13} />
            </button>
            {excelMenuOpen && (
              <div className="stage-excel-popover" role="menu">
                <button
                  type="button"
                  className="stage-excel-item"
                  role="menuitem"
                  onClick={() => {
                    setExcelMenuOpen(false);
                    handleOpenExcel();
                  }}
                >
                  <FileSpreadsheet size={14} color="var(--accent)" />
                  باز کردن اکسل
                </button>
                <button
                  type="button"
                  className="stage-excel-item"
                  role="menuitem"
                  onClick={() => {
                    setExcelMenuOpen(false);
                    handleDownloadExcel();
                  }}
                >
                  <Download size={14} />
                  دانلود فایل (.xlsx)
                </button>
                <button
                  type="button"
                  className="stage-excel-item"
                  role="menuitem"
                  onClick={() => {
                    setExcelMenuOpen(false);
                    handleSyncExcel();
                  }}
                >
                  <RefreshCw size={14} />
                  همگام‌سازی از اکسل
                </button>
                <button
                  type="button"
                  className="stage-excel-item"
                  role="menuitem"
                  onClick={() => {
                    setExcelMenuOpen(false);
                    excelInputRef.current?.click();
                  }}
                >
                  <Upload size={14} />
                  آپلود اکسل اصلاح‌شده
                </button>
              </div>
            )}
          </div>

          <button
            type="button"
            className="stage-icon-btn"
            disabled={anyBusy}
            onClick={() => api.openFolder(episode.id).catch((e) => onNotify(e.message, true))}
            title="باز کردن پوشه این قسمت"
            aria-label="باز کردن پوشه این قسمت"
          >
            <FolderOpen size={15} />
          </button>

          {!hasPrompts && isCompletedOrStarted && onBackToGallery && (
            <button
              type="button"
              className="sm ghost"
              disabled={anyBusy}
              onClick={onBackToGallery}
            >
              گالری
            </button>
          )}

          <span className="stage-bar-divider" aria-hidden="true" />

          {!hasPrompts ? (
            <>
              <select
                className="stage-style-select"
                value={style}
                disabled={anyBusy}
                onChange={(e) => setStyle(e.target.value as DirectingStyle)}
                title="سبک کارگردانی پرامپت‌ها"
              >
                <option value="smart">هوشمند (AI)</option>
                <option value="balanced">متعادل</option>
                <option value="literal">وفادار به متن</option>
                <option value="ironic">طنز و تضاد</option>
              </select>
              <button
                className="primary sm"
                style={{ minHeight: 36, padding: "0 14px" }}
                disabled={anyBusy || plans.length === 0}
                onClick={() => handleGeneratePrompts()}
              >
                {generatingPrompts ? (
                  <>
                    <Loader2 size={14} className="spin" /> در حال ساخت...
                  </>
                ) : (
                  <>
                    <Sparkles size={14} />{" "}
                    {totalExpandedShots !== plans.length
                      ? `ساخت پرامپت (${totalExpandedShots} شات)`
                      : "ساخت پرامپت"}
                  </>
                )}
              </button>
            </>
          ) : (
            <>
              <button
                className="sm stage-surface-btn"
                disabled={anyBusy}
                onClick={() => setShowRedoBox((v) => !v)}
              >
                <RefreshCw size={13} className={generatingPrompts ? "spin" : ""} /> بازنویسی پرامپت
              </button>
              {isCompletedOrStarted && onBackToGallery ? (
                <button
                  className="primary sm"
                  style={{ minHeight: 36, padding: "0 14px" }}
                  disabled={anyBusy}
                  onClick={onBackToGallery}
                >
                  گالری تصاویر ←
                </button>
              ) : (
                <button
                  className="primary sm"
                  style={{ minHeight: 36, padding: "0 14px" }}
                  disabled={anyBusy || plans.length === 0}
                  onClick={handleStartImages}
                >
                  {busy ? <Loader2 size={14} className="spin" /> : <Play size={14} />}
                  ساخت تصاویر ({imagesPerPlan}) ←
                </button>
              )}
            </>
          )}
        </div>
      </div>

      {/* Minimal Narration Audio Bar */}
      <div className="audio-narration-bar">
        {episode.audio_name && episode.audio_url ? (
          <>
            <audio
              ref={audioElRef}
              preload="metadata"
              src={episode.audio_url}
              onLoadedMetadata={(e) => {
                const d = e.currentTarget.duration;
                if (Number.isFinite(d) && d > 0) setAudioDur(d);
              }}
              onTimeUpdate={(e) => setAudioCur(e.currentTarget.currentTime || 0)}
              onPlay={() => setAudioPlaying(true)}
              onPause={() => setAudioPlaying(false)}
              onEnded={() => {
                setAudioPlaying(false);
                setAudioCur(0);
              }}
            />
            <div className="audio-bar-main">
              <button
                type="button"
                className={`audio-play-btn ${audioPlaying ? "is-playing" : ""}`}
                onClick={toggleAudioPlay}
                aria-label="پخش یا توقف نریشن"
                title={audioPlaying ? "توقف" : "پخش"}
              >
                {audioPlaying ? <Pause size={13} /> : <Play size={13} style={{ marginRight: -1 }} />}
              </button>
              <span
                className="audio-bar-name"
                title={episode.audio_name}
                dir="ltr"
                style={{ unicodeBidi: "isolate" }}
              >
                {episode.audio_name}
              </span>
              <div className="audio-bar-meta">
                {(audioDur || episode.audio_sec || 0) > 0 && (
                  <span dir="ltr" style={{ unicodeBidi: "isolate" }}>
                    {audioPlaying || audioCur > 0
                      ? `${formatAudioTime(audioCur)} / ${formatAudioTime(audioDur || episode.audio_sec || 0)}`
                      : formatAudioTime(audioDur || episode.audio_sec || 0)}
                  </span>
                )}
                {episode.audio_align_status === "running" && (
                  <>
                    <span className="audio-meta-dot">·</span>
                    <span className="audio-meta-status is-running">
                      <Loader2 size={12} className="spin" /> در حال هم‌ترازی...
                    </span>
                  </>
                )}
                {episode.audio_align_status === "done" && (
                  <>
                    <span className="audio-meta-dot">·</span>
                    <span className="audio-meta-status is-ok">
                      <Check size={12} /> هم‌تراز شده
                    </span>
                  </>
                )}
                {episode.audio_align_status === "error" && (
                  <>
                    <span className="audio-meta-dot">·</span>
                    <span
                      className="audio-meta-status is-error"
                      title={episode.audio_align_error || ""}
                    >
                      خطا در هم‌ترازی
                    </span>
                  </>
                )}
              </div>
            </div>
            <div className="audio-bar-actions">
              {episode.audio_align_status === "done" && (
                <button
                  type="button"
                  className="audio-icon-btn"
                  onClick={handleAlignAudio}
                  title="هم‌ترازی مجدد با صدا"
                  aria-label="هم‌ترازی مجدد با صدا"
                >
                  <RefreshCw size={14} />
                </button>
              )}
              {episode.audio_align_status !== "done" && episode.audio_align_status !== "running" && (
                <button
                  type="button"
                  className="sm"
                  onClick={handleAlignAudio}
                  title="استخراج آفلاین زمان دقیق هر پلان از روی صدا"
                >
                  <RefreshCw size={12.5} /> هم‌ترازی
                </button>
              )}
              <label
                className="audio-icon-btn"
                style={{ cursor: uploadingAudio ? "wait" : "pointer" }}
                title="جایگزینی فایل صوتی"
                aria-label="جایگزینی فایل صوتی"
              >
                {uploadingAudio ? <Loader2 size={14} className="spin" /> : <Upload size={14} />}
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
              <button
                type="button"
                className="audio-icon-btn is-danger"
                disabled={uploadingAudio}
                onClick={handleDeleteAudio}
                title="حذف فایل صوتی"
                aria-label="حذف فایل صوتی"
              >
                <Trash2 size={14} />
              </button>
            </div>
            {(audioPlaying || audioCur > 0) && (audioDur || episode.audio_sec || 0) > 0 && (
              <div
                className="audio-bar-progress-track"
                dir="ltr"
                onClick={seekAudio}
                title="پرش به زمان دلخواه"
              >
                <div
                  className="audio-bar-progress-fill"
                  style={{
                    width: `${Math.min(
                      100,
                      Math.max(0, (audioCur / (audioDur || episode.audio_sec || 1)) * 100)
                    )}%`,
                  }}
                />
              </div>
            )}
          </>
        ) : (
          <>
            <div className="audio-bar-main">
              <Music size={15} color="var(--muted)" />
              <span className="muted" style={{ fontSize: 13 }}>نریشن صوتی (اختیاری)</span>
            </div>
            <div className="audio-bar-actions">
              <label
                className="btn-link sm"
                style={{ cursor: uploadingAudio ? "wait" : "pointer", whiteSpace: "nowrap" }}
                title="آپلود فایل صوتی نریشن (mp3, wav, m4a, ogg, flac)"
              >
                {uploadingAudio ? <Loader2 size={13} className="spin" /> : <Upload size={13} />}
                آپلود نریشن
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
            </div>
          </>
        )}
      </div>

      {/* Special Episode Characters & Shared Series Assets (tagged references) */}
      <EpisodeCharactersPanel
        episode={episode}
        projectRefs={projectRefs}
        onEpisodeChange={(ep) => onUpdated(ep)}
        onSeriesRefresh={onSeriesRefresh}
        onNotify={onNotify}
        onInsertTag={(formattedTag) => {
          const f = focusedCellRef.current;
          if (f && f.index < plans.length) {
            insertTagIntoPlan(f.index, f.field, formattedTag, f.el, f.optionIdx);
          } else if (plans.length > 0) {
            insertTagIntoPlan(0, stage === "prompts" ? "frame_text" : "decoupage_text", formattedTag);
            onNotify(`تگ ${formattedTag} به پلان ۱ اضافه شد.`);
          }
        }}
      />

      {/* Collapsible Visual Bible (Episode Continuity) */}
      <div className="collapsible-card">
        <div
          className="collapsible-head"
          style={{ cursor: "pointer" }}
          onClick={() => setBibleOpen((v) => !v)}
        >
          <span className="row" style={{ gap: 8 }}>
            <Sparkles size={15} color="var(--accent)" />
            <strong style={{ fontSize: 13.5 }}>شناسنامه بصری قسمت (Visual Bible)</strong>
            {episode.visual_bible && <span className="pill ok" style={{ fontSize: 11 }}>آماده</span>}
          </span>
          <div className="row" style={{ gap: 6 }} onClick={(e) => e.stopPropagation()}>
            <button
              type="button"
              className="sm"
              style={{ minHeight: 28, padding: "0 10px", fontSize: 12 }}
              disabled={anyBusy || plans.length === 0}
              onClick={handleBuildVisualBible}
            >
              {buildingBible ? <Loader2 size={12} className="spin" /> : <Sparkles size={12} />}
              {episode.visual_bible ? "بروزرسانی" : "ساخت"}
            </button>
            <button
              type="button"
              className="sm ghost"
              style={{ minHeight: 26, padding: "0 4px" }}
              onClick={() => setBibleOpen((v) => !v)}
            >
              {bibleOpen ? <ChevronUp size={15} /> : <ChevronDown size={15} />}
            </button>
          </div>
        </div>
        {bibleOpen && (
          <div className="collapsible-body">
            {episode.visual_bible ? (
              <div style={{ fontSize: 13, lineHeight: 1.75, whiteSpace: "pre-wrap" }}>
                {episode.visual_bible}
              </div>
            ) : (
              <div className="muted" style={{ fontSize: 12.5 }}>هنوز ساخته نشده است.</div>
            )}
          </div>
        )}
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

      {hasPrompts && showRedoBox && (
        <div className="redecoupage-box">
          <div className="spread" style={{ marginBottom: 8 }}>
            <strong style={{ fontSize: 13.5 }}>بازنویسی پرامپت‌ها</strong>
            <select
              style={{ width: "auto", minWidth: 165, maxWidth: "100%", padding: "5px 10px", minHeight: 34 }}
              value={style}
              disabled={anyBusy}
              onChange={(e) => setStyle(e.target.value as DirectingStyle)}
            >
              <option value="smart">هوشمند</option>
              <option value="balanced">متعادل</option>
              <option value="literal">وفادار به متن</option>
              <option value="ironic">طنز و تضاد</option>
            </select>
          </div>
          <div className="row">
            <input
              style={{ flex: 1, minWidth: 240 }}
              type="text"
              placeholder="اصلاحیه دلخواه..."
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
          <strong style={{ fontSize: 15 }}>جدول دکوپاژ و پرامپت</strong>
          <div className="row" style={{ gap: 8 }}>
            <button
              type="button"
              className="sm ghost"
              disabled={anyBusy}
              onClick={() => setShowPromptsPanel((v) => !v)}
              title={showPromptsPanel ? "مخفی کردن باکس پرامپت‌ها" : "نمایش باکس پرامپت فارسی و انگلیسی زیر هر پلان"}
            >
              {showPromptsPanel ? <ChevronUp size={13} /> : <ChevronDown size={13} />}
              {showPromptsPanel ? "بستن پرامپت‌ها" : hasPrompts ? "نمایش پرامپت‌ها" : "پرامپت دستی"}
            </button>
            {hasUnexpandedMulti && !isCompletedOrStarted && (
              <button
                type="button"
                className="sm"
                disabled={anyBusy}
                onClick={handleExpandDecoupages}
                title="باز کردن دکوپاژهای انتخاب‌شده به ردیف‌های مستقل"
              >
                {expanding ? <Loader2 size={13} className="spin" /> : <Sparkles size={13} />}
                تفکیک به {toPersianDigits(totalExpandedShots)} ردیف
              </button>
            )}
            {!isCompletedOrStarted && (
              <button
                type="button"
                disabled={anyBusy || plans.length === 0}
                style={{
                  minHeight: 28,
                  height: 28,
                  width: 28,
                  padding: 0,
                  borderRadius: 8,
                  border: "1px solid var(--border)",
                  background: "var(--surface-elevated)",
                  color: plans.length > 0 ? "var(--accent)" : "var(--text-muted)",
                }}
                title="تفکیک هوشمند متن نریشن و دکوپاژ با هوش مصنوعی"
                aria-label="تفکیک هوشمند نریشن و دکوپاژ"
                onClick={handleSplitNarrationDecoupage}
              >
                {splitting ? <Loader2 size={13} className="spin" /> : <Sparkles size={13} />}
              </button>
            )}
            {!isCompletedOrStarted && (
              <button className="sm" disabled={anyBusy} onClick={addPlan}>
                <Plus size={14} /> افزودن پلان
              </button>
            )}
            <button className="sm primary" disabled={anyBusy} onClick={() => saveDraft(false)}>
              <Save size={14} /> {isCompletedOrStarted ? "ذخیره تغییرات" : "ذخیره و بروزرسانی اکسل"}
            </button>
          </div>
        </div>

        <div className="studio-plan-list">
          {plans.map((p, i) => {
            const planHasPrompt = Boolean((p.frame_text || "").trim() || (p.prompt_en || "").trim());
            const showPromptForRow = showPromptsPanel;
            return (
            <div key={i} className="studio-plan-card">
              <div className="studio-plan-row is-decoupage">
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
                    {planHasPrompt && (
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

                {/* Narration + Decoupage Columns */}
                <div className="studio-plan-cell">
                  <div className="studio-cell-label">متن نریشن</div>
                  <textarea
                    rows={3}
                    value={p.narration || ""}
                    placeholder="متن نریشن این پلان..."
                    onFocus={(e) => {
                      focusedCellRef.current = { index: i, field: "narration", el: e.currentTarget };
                    }}
                    onChange={(e) => updatePlan(i, { narration: e.target.value })}
                  />
                </div>
                <div className="studio-plan-cell">
                  {(() => {
                    const parsed = splitDecoupageOptions(p.decoupage_text);
                    const isMulti = parsed.items.length >= 2 && parsed.kind !== "single";
                    const isRaw = Boolean(rawModeRows[i]);
                    const sel = isMulti ? parseSelectedIndices(p.selected_decoupages, parsed.items.length) : [];
                    const selSet = new Set(sel);

                    const toggleOption = (optIdx: number) => {
                      const nextSet = new Set(selSet);
                      if (nextSet.has(optIdx)) nextSet.delete(optIdx);
                      else nextSet.add(optIdx);
                      const sorted = Array.from(nextSet).sort((a, b) => a - b);
                      const nextVal = sorted.length === parsed.items.length ? "" : JSON.stringify(sorted);
                      updatePlan(i, { selected_decoupages: nextVal });
                      if (p.id) {
                        const updatedSnapshot = serverPlansSnapshotRef.current.map((sp) =>
                          sp.id === p.id ? { ...sp, selected_decoupages: nextVal } : sp
                        );
                        serverPlansSnapshotRef.current = updatedSnapshot;
                        lastServerEpRef.current = {
                          ...lastServerEpRef.current,
                          sig: plansSignature(updatedSnapshot),
                        };
                        api.updatePlan(p.id, { selected_decoupages: nextVal }).catch(() => {});
                      }
                    };

                    const editOption = (optIdx: number, val: string) => {
                      if (parsed.kind === "single") return;
                      const nextItems = parsed.items.map((it, oi) => (oi === optIdx ? val : it));
                      updatePlan(i, { decoupage_text: serializeOptions(nextItems, parsed.kind) });
                    };

                    return (
                      <>
                        <div className="spread" style={{ marginBottom: 4, gap: 6, flexWrap: "wrap" }}>
                          <div className="row" style={{ gap: 6, flexWrap: "wrap" }}>
                            <div className="studio-cell-label" style={{ margin: 0 }}>دکوپاژ پلان</div>
                            {isMulti && (
                              <span
                                className={`pill ${sel.length > 0 ? "ok" : ""}`}
                                style={{ fontSize: 10.5, padding: "1px 7px" }}
                                title="تعداد گزینه‌های انتخاب‌شده برای ساخت پرامپت"
                              >
                                {toPersianDigits(sel.length)} از {toPersianDigits(parsed.items.length)}
                              </span>
                            )}
                          </div>
                          <div className="row" style={{ gap: 4, flexWrap: "wrap", position: "relative" }}>
                            {allPlanTags
                              .filter((c) => {
                                const rawTag = (c.tag || c.english_tag || c.name).replace(/^[@#]+/, "");
                                const hay = `${p.narration || ""} ${p.decoupage_text || ""} ${p.frame_text || ""} ${p.prompt_en || ""}`.toLowerCase();
                                return [rawTag, c.english_tag || "", c.name || ""]
                                  .map((t) => t.trim().replace(/^[@#]+/, "").toLowerCase())
                                  .some((t) => Boolean(t) && hay.includes(t));
                              })
                              .map((c) => {
                                const rawTag = (c.tag || c.english_tag || c.name).replace(/^[@#]+/, "");
                                return (
                                  <button
                                    key={c.key}
                                    type="button"
                                    className="plan-char-chip is-used"
                                    title={`«${c.name}» در این پلان تشخیص داده شده / تگ شده`}
                                    onClick={() => {
                                      const f = focusedCellRef.current;
                                      const optTarget =
                                        isMulti && !isRaw
                                          ? f && f.index === i && f.optionIdx !== undefined
                                            ? f.optionIdx
                                            : sel[0] ?? 0
                                          : undefined;
                                      insertTagIntoPlan(i, "decoupage_text", rawTag, f?.index === i ? f.el : undefined, optTarget);
                                    }}
                                  >
                                    <bdi>@{rawTag}</bdi>
                                  </button>
                                );
                              })}
                            {allPlanTags.length > 0 && (
                              <button
                                type="button"
                                className="plan-char-chip plan-tag-trigger"
                                title="افزودن دستی تگ کاراکتر یا آبجکت به این پلان"
                                onClick={() => {
                                  setTagPickerRow((prev) => (prev === i ? null : i));
                                  setTagPickerQuery("");
                                }}
                              >
                                <Plus size={10} /> تگ
                              </button>
                            )}
                            {tagPickerRow === i && (
                              <div className="plan-tag-popover" onMouseDown={(e) => e.stopPropagation()}>
                                <div className="row" style={{ gap: 4, marginBottom: 6 }}>
                                  <input
                                    type="text"
                                    value={tagPickerQuery}
                                    onChange={(e) => setTagPickerQuery(e.target.value)}
                                    placeholder="جستجوی کاراکتر..."
                                    autoFocus
                                    style={{ minHeight: 28, padding: "2px 8px", fontSize: 12, flex: 1 }}
                                  />
                                  <button
                                    type="button"
                                    className="ghost sm"
                                    style={{ minHeight: 26, padding: "0 4px" }}
                                    onClick={() => setTagPickerRow(null)}
                                  >
                                    <X size={12} />
                                  </button>
                                </div>
                                <div className="plan-tag-popover-list">
                                  {allPlanTags
                                    .filter((c) => {
                                      const q = tagPickerQuery.trim().toLowerCase();
                                      if (!q) return true;
                                      return (
                                        c.name.toLowerCase().includes(q) ||
                                        (c.tag || "").toLowerCase().includes(q) ||
                                        (c.english_tag || "").toLowerCase().includes(q)
                                      );
                                    })
                                    .map((c) => {
                                      const rawTag = (c.tag || c.english_tag || c.name).replace(/^[@#]+/, "");
                                      return (
                                        <button
                                          key={c.key}
                                          type="button"
                                          className="plan-char-chip"
                                          title={`درج @${rawTag} (${c.name})`}
                                          onClick={() => {
                                            const f = focusedCellRef.current;
                                            const optTarget =
                                              isMulti && !isRaw
                                                ? f && f.index === i && f.optionIdx !== undefined
                                                  ? f.optionIdx
                                                  : sel[0] ?? 0
                                                : undefined;
                                            insertTagIntoPlan(i, "decoupage_text", rawTag, f?.index === i ? f.el : undefined, optTarget);
                                            setTagPickerRow(null);
                                          }}
                                        >
                                          <bdi>@{rawTag}</bdi>
                                        </button>
                                      );
                                    })}
                                </div>
                              </div>
                            )}
                            {isMulti && (
                              <button
                                type="button"
                                className="ghost"
                                style={{ minHeight: 22, padding: "0 6px", fontSize: 11, color: "var(--text-muted)" }}
                                onClick={() => setRawModeRows((prev) => ({ ...prev, [i]: !prev[i] }))}
                              >
                                {isRaw ? "نمای گزینه‌ای" : "متن خام"}
                              </button>
                            )}
                          </div>
                        </div>

                        {isMulti && !isRaw ? (
                          <div className="dec-option-list">
                            {parsed.items.map((optText, optIdx) => {
                              const isChecked = selSet.has(optIdx);
                              return (
                                <div
                                  key={optIdx}
                                  className={`dec-option-item ${isChecked ? "" : "is-unchecked"}`}
                                >
                                  <label
                                    className="dec-option-check-wrap"
                                    title={isChecked ? "انتخاب‌شده برای ساخت پرامپت" : "انتخاب نشده (در ساخت پرامپت رد می‌شود)"}
                                  >
                                    <input
                                      type="checkbox"
                                      className="dec-option-check"
                                      checked={isChecked}
                                      onChange={() => toggleOption(optIdx)}
                                    />
                                    {parsed.kind === "numbered" && (
                                      <span className="dec-option-num">{toPersianDigits(optIdx + 1)}</span>
                                    )}
                                  </label>
                                  <textarea
                                    rows={2}
                                    className="dec-option-input"
                                    value={optText}
                                    onFocus={(e) => {
                                      focusedCellRef.current = {
                                        index: i,
                                        field: "decoupage_text",
                                        el: e.currentTarget,
                                        optionIdx: optIdx,
                                      };
                                    }}
                                    onChange={(e) => editOption(optIdx, e.target.value)}
                                  />
                                </div>
                              );
                            })}
                          </div>
                        ) : (
                          <textarea
                            rows={3}
                            value={p.decoupage_text || ""}
                            placeholder="توصیف صحنه و دکوپاژ مربوط به همین بخش..."
                            onFocus={(e) => {
                              focusedCellRef.current = { index: i, field: "decoupage_text", el: e.currentTarget };
                            }}
                            onChange={(e) => updatePlan(i, { decoupage_text: e.target.value })}
                          />
                        )}
                      </>
                    );
                  })()}
                  {(p.video_note || "").trim() && (
                    <div
                      className="muted"
                      style={{
                        fontSize: 11.5,
                        lineHeight: 1.5,
                        marginTop: 4,
                        padding: "4px 8px",
                        borderRadius: 8,
                        border: "1px dashed var(--border)",
                        whiteSpace: "pre-wrap",
                      }}
                    >
                      <strong>ویدیو (مرحله ۴):</strong> {p.video_note}
                    </div>
                  )}
                  {p.matched_characters && p.matched_characters.length > 0 && (
                    <div className="plan-matched-chars">
                      <span className="muted" style={{ fontSize: 11 }}>کاراکترها:</span>
                      {p.matched_characters.map((mc, mi) => (
                        <span
                          key={`${mc.tag}-${mi}`}
                          className={`plan-matched-chip${mc.scope === "project" ? " is-project" : ""}`}
                          title={
                            mc.scope === "project"
                              ? `${mc.name} (سراسری پروژه)`
                              : mc.scope === "series"
                              ? `${mc.name} (مشترک مجموعه)`
                              : `${mc.name} (اختصاصی قسمت)`
                          }
                        >
                          @{mc.tag || mc.name}
                        </span>
                      ))}
                    </div>
                  )}
                </div>
              </div>

              {/* Inline Prompts Section directly underneath each plan */}
              {showPromptForRow && (
                <div className="studio-plan-prompts-drawer">
                  <div className="studio-plan-cell">
                    <div className="studio-cell-label">پرامپت فارسی</div>
                    <textarea
                      rows={3}
                      value={p.frame_text || ""}
                      placeholder="پرامپت فارسی تصویر این پلان..."
                      onFocus={(e) => {
                        focusedCellRef.current = { index: i, field: "frame_text", el: e.currentTarget };
                      }}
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
                      placeholder="English image generation prompt..."
                      onFocus={(e) => {
                        focusedCellRef.current = { index: i, field: "prompt_en", el: e.currentTarget };
                      }}
                      onChange={(e) => updatePlan(i, { prompt_en: e.target.value })}
                    />
                  </div>
                </div>
              )}
            </div>
            );
          })}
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
