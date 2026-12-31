import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import {
  Activity,
  AlertOctagon,
  AlertTriangle,
  Bug,
  Camera,
  Check,
  CheckCircle2,
  ChevronLeft,
  ChevronRight,
  Copy,
  Database,
  Download,
  ExternalLink,
  HardDrive,
  Info,
  Play,
  RefreshCw,
  RotateCcw,
  Search,
  Server,
  ShieldAlert,
  Terminal,
  Trash2,
  Wrench,
  X,
  ZoomIn,
} from "lucide-react";
import {
  Account,
  api,
  DebugScreenshot,
  DiagnosticItem,
  DiagnosticsSummary,
  HealthInfo,
  LogEntry,
  QueueStatus,
} from "../api";
import { GeminiIcon, OpenAIIcon } from "./ProviderIcons";

export type HealthTabKey = "issues" | "overview" | "logs" | "screenshots";
export type HealthLogSource = "persistent" | "live";

interface Props {
  queue: QueueStatus | null;
  initialTab?: HealthTabKey;
  initialLogSource?: HealthLogSource;
  onClose: () => void;
  onRefresh: () => void;
  onNotify: (msg: string, isError?: boolean) => void;
}

type TabKey = HealthTabKey;
type LogSource = HealthLogSource;
type LogLevelFilter = "all" | "errors_warnings" | "error";

function formatBytes(bytes?: number | null): string {
  const b = Number(bytes || 0);
  if (b < 1024) return `${b} B`;
  if (b < 1024 * 1024) return `${Math.round(b / 1024)} KB`;
  return `${(b / (1024 * 1024)).toFixed(1)} MB`;
}

function formatUptime(sec?: number | null): string {
  const s = Math.max(0, Math.floor(Number(sec || 0)));
  if (s < 60) return `${s} ثانیه`;
  const m = Math.floor(s / 60);
  if (m < 60) return `${m} دقیقه`;
  const h = Math.floor(m / 60);
  const remM = m % 60;
  return remM > 0 ? `${h} ساعت و ${remM} دقیقه` : `${h} ساعت`;
}

function formatShortTime(iso?: string | null): string {
  if (!iso) return "";
  return iso.replace("T", " ").slice(0, 19);
}

async function copyText(text: string): Promise<boolean> {
  try {
    if (navigator.clipboard && navigator.clipboard.writeText) {
      await navigator.clipboard.writeText(text);
      return true;
    }
  } catch {
    /* fallback below */
  }
  try {
    const ta = document.createElement("textarea");
    ta.value = text;
    ta.style.position = "fixed";
    ta.style.opacity = "0";
    document.body.appendChild(ta);
    ta.focus();
    ta.select();
    const ok = document.execCommand("copy");
    document.body.removeChild(ta);
    return ok;
  } catch {
    return false;
  }
}

export function HealthModal({ queue, initialTab, initialLogSource, onClose, onRefresh, onNotify }: Props) {
  const [tab, setTab] = useState<TabKey>(initialTab || "issues");
  const initialTabSet = useRef(Boolean(initialTab));
  const onCloseRef = useRef(onClose);
  onCloseRef.current = onClose;

  const [health, setHealth] = useState<HealthInfo | null>(null);
  const [summary, setSummary] = useState<DiagnosticsSummary | null>(null);
  const [accounts, setAccounts] = useState<Account[]>([]);
  const [shots, setShots] = useState<DebugScreenshot[]>([]);
  const [persistentLogs, setPersistentLogs] = useState<LogEntry[]>([]);
  const [persistentLogTotal, setPersistentLogTotal] = useState<number>(0);

  const [logSource, setLogSource] = useState<LogSource>(initialLogSource || "persistent");
  const [logLevel, setLogLevel] = useState<LogLevelFilter>("all");
  const [logQuery, setLogQuery] = useState("");
  const [debouncedLogQuery, setDebouncedLogQuery] = useState("");
  const [shotTagFilter, setShotTagFilter] = useState<string>("all");
  const [zoomIndex, setZoomIndex] = useState<number | null>(null);

  const [liveRefresh, setLiveRefresh] = useState(true);
  const [busy, setBusy] = useState(false);
  const [actionBusy, setActionBusy] = useState<string | null>(null);
  const [copiedReport, setCopiedReport] = useState(false);
  const [copiedLogs, setCopiedLogs] = useState(false);
  const logReqSeq = useRef(0);

  useEffect(() => {
    const t = window.setTimeout(() => setDebouncedLogQuery(logQuery.trim()), 240);
    return () => window.clearTimeout(t);
  }, [logQuery]);

  const fetchPersistentLogs = useCallback(async (level: LogLevelFilter, q: string) => {
    const seq = ++logReqSeq.current;
    try {
      const lg = await api.getDebugLogs({ level, q: q || undefined, limit: 300 });
      if (seq !== logReqSeq.current) return;
      setPersistentLogs(lg.entries || []);
      setPersistentLogTotal(lg.stats?.recent_total ?? (lg.entries || []).length);
    } catch {
      /* keep previous logs on transient poll error */
    }
  }, []);

  const logFilterRef = useRef({ level: logLevel, q: debouncedLogQuery });
  logFilterRef.current = { level: logLevel, q: debouncedLogQuery };

  const load = useCallback(
    async (silent = false) => {
      if (!silent) setBusy(true);
      try {
        const { level, q } = logFilterRef.current;
        const logSeq = ++logReqSeq.current;
        const [h, sum, s, ac, lg] = await Promise.all([
          api.getHealth(),
          api.getDebugSummary(),
          api.listDebugScreenshots(),
          api.getAccounts(),
          api.getDebugLogs({ level, q: q || undefined, limit: 300 }),
        ]);
        setHealth(h);
        setSummary(sum);
        setShots(s.screenshots || []);
        setAccounts(ac.accounts || []);
        if (logSeq === logReqSeq.current) {
          setPersistentLogs(lg.entries || []);
          setPersistentLogTotal(lg.stats?.recent_total ?? (lg.entries || []).length);
        }
        if (!initialTabSet.current) {
          initialTabSet.current = true;
          const hasActiveIssues = (sum.issue_counts?.total ?? 0) > 0 || queue?.state === "paused";
          setTab(hasActiveIssues ? "issues" : "overview");
        }
      } catch (e: unknown) {
        if (!silent) onNotify((e as Error).message, true);
      } finally {
        if (!silent) setBusy(false);
      }
    },
    [onNotify, queue?.state]
  );

  useEffect(() => {
    load(false);
  }, [load]);

  // Query backend /api/debug/logs whenever persistent log level/search changes so deep history is scanned
  useEffect(() => {
    if (logSource !== "persistent") return;
    fetchPersistentLogs(logLevel, debouncedLogQuery);
  }, [logSource, logLevel, debouncedLogQuery, fetchPersistentLogs]);

  // Live 5s auto-refresh while modal is open and lightbox is closed
  useEffect(() => {
    if (!liveRefresh || zoomIndex !== null) return;
    const t = window.setInterval(() => {
      load(true);
    }, 5000);
    return () => window.clearInterval(t);
  }, [liveRefresh, zoomIndex, load]);

  const filteredShots = useMemo(() => {
    if (shotTagFilter === "all") return shots;
    return shots.filter((s) => (s.tag || "other") === shotTagFilter);
  }, [shots, shotTagFilter]);

  // Never trap the user on an empty filtered screenshot view after deleting the last shot of a tag
  useEffect(() => {
    if (shotTagFilter !== "all" && shots.length > 0 && filteredShots.length === 0) {
      setShotTagFilter("all");
    }
  }, [shotTagFilter, shots.length, filteredShots.length]);

  useEffect(() => {
    if (zoomIndex !== null && zoomIndex >= filteredShots.length) {
      setZoomIndex(filteredShots.length > 0 ? filteredShots.length - 1 : null);
    }
  }, [zoomIndex, filteredShots.length]);

  const uniqueShotTags = useMemo(() => {
    const map = new Map<string, { tag: string; label: string; count: number }>();
    for (const s of shots) {
      const k = s.tag || "other";
      const prev = map.get(k);
      if (prev) prev.count += 1;
      else map.set(k, { tag: k, label: s.tag_label || k, count: 1 });
    }
    return Array.from(map.values());
  }, [shots]);

  // Keyboard shortcuts: Escape closes lightbox first then modal; arrows cycle screenshots
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if (e.key === "Escape") {
        if (zoomIndex !== null) {
          setZoomIndex(null);
        } else {
          onCloseRef.current();
        }
      } else if (zoomIndex !== null && filteredShots.length > 1) {
        if (e.key === "ArrowLeft") {
          setZoomIndex((i) => (i === null ? null : (i + 1) % filteredShots.length));
        } else if (e.key === "ArrowRight") {
          setZoomIndex((i) => (i === null ? null : (i - 1 + filteredShots.length) % filteredShots.length));
        }
      }
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [zoomIndex, filteredShots.length]);

  // Build normalized log entries for either persistent app.log or live queue session log
  const displayedLogs = useMemo<LogEntry[]>(() => {
    const base: LogEntry[] =
      logSource === "persistent"
        ? persistentLogs
        : (queue?.log || []).map((raw) => {
            const isErr = /خطا|ناموفق|رد محتوایی|error|failed|exception|traceback|401|403|500/i.test(raw);
            const isWarn = /محدودیت|CAPTCHA|متوقف|تایید|تلاش مجدد|ریستارت|نشت رنگ|تایم‌اوت|warn|timeout|429/i.test(raw);
            const m = raw.match(/^(\d{2}:\d{2}:\d{2})\s+(.*)$/);
            return {
              timestamp: m ? m[1] : "",
              level: isErr ? "ERROR" : isWarn ? "WARN" : "INFO",
              source: "queue",
              message: m ? m[2] : raw,
              raw,
            };
          });

    const q = logQuery.trim().toLowerCase();
    return base
      .filter((entry) => {
        if (logLevel === "error" && entry.level !== "ERROR") return false;
        if (logLevel === "errors_warnings" && entry.level !== "ERROR" && entry.level !== "WARN") return false;
        if (q && !entry.raw.toLowerCase().includes(q) && !entry.message.toLowerCase().includes(q)) return false;
        return true;
      })
      .slice()
      .reverse();
  }, [logSource, persistentLogs, queue?.log, logLevel, logQuery]);

  async function runAction(key: string, fn: () => Promise<void>) {
    if (actionBusy) return;
    setActionBusy(key);
    try {
      await fn();
      onRefresh();
      await load(true);
    } catch (e: unknown) {
      onNotify((e as Error).message, true);
    } finally {
      setActionBusy(null);
    }
  }

  async function handleDiagnosticAction(d: DiagnosticItem) {
    if (!d.action) return;
    const key = `diag_${d.id}`;
    switch (d.action) {
      case "retry_all_failed":
        await runAction(key, async () => {
          const r = await api.retryAllFailed();
          onNotify(r.retried > 0 ? `${r.retried} تصویر ناموفق دوباره در صف قرار گرفت.` : "تصویر ناموفقی برای تلاش مجدد یافت نشد.");
        });
        break;
      case "clear_failed_jobs":
        await runAction(key, async () => {
          const r = await api.clearFailedJobs();
          onNotify(`پاکسازی انجام شد: ${r.deleted_failed} جاب ناموفق حذف و ${r.recovered_stuck} جاب گیرکرده بازیابی شد.`);
        });
        break;
      case "backup_now":
        await runAction(key, async () => {
          const r = await api.backupNow();
          onNotify(`بکاپ دیتابیس ذخیره شد: ${r.latest_backup?.name || "OK"}`);
        });
        break;
      case "login_account":
        if (d.target_id) {
          await runAction(key, async () => {
            const r = await api.loginAccount(d.target_id!);
            onNotify(r.message);
          });
        }
        break;
      case "test_account":
        if (d.target_id) {
          await runAction(key, async () => {
            const r = await api.testAccount(d.target_id!);
            onNotify(r.message, !r.ok);
          });
        }
        break;
      case "reset_account":
        if (d.target_id) {
          await runAction(key, async () => {
            const r = await api.resetDebugAccount(d.target_id!);
            onNotify(`وضعیت اکانت «${r.name}» ریست و فعال شد.`);
          });
        }
        break;
      case "resume_queue":
        await runAction(key, async () => {
          await api.resumeQueue();
          onNotify("صف تولید تصویر ادامه یافت.");
        });
        break;
      case "clear_screenshots":
        await runAction(key, async () => {
          const r = await api.clearDebugScreenshots();
          setShots([]);
          onNotify(`${r.removed} اسکرین‌شات خطا پاک شد.`);
        });
        break;
      default:
        break;
    }
  }

  async function handleCopyReport() {
    if (!summary?.compact_report) return;
    const ok = await copyText(summary.compact_report);
    if (ok) {
      setCopiedReport(true);
      onNotify("گزارش باگ (بدون کلید محرمانه) در کلیپ‌بورد کپی شد.");
      window.setTimeout(() => setCopiedReport(false), 2000);
    } else {
      onNotify("کپی در کلیپ‌بورد ناموفق بود.", true);
    }
  }

  async function handleCopyLogs() {
    const text = displayedLogs.map((l) => l.raw).join("\n");
    if (!text) return;
    const ok = await copyText(text);
    if (ok) {
      setCopiedLogs(true);
      onNotify(`${displayedLogs.length} خط لاگ کپی شد.`);
      window.setTimeout(() => setCopiedLogs(false), 1800);
    }
  }

  async function handleClearLogs() {
    await runAction("clear_logs", async () => {
      await api.clearDebugLogs();
      setPersistentLogs([]);
      onNotify("فایل لاگ و لاگ نشست پاکسازی شد.");
    });
  }

  async function handleClearShots() {
    await runAction("clear_shots", async () => {
      const r = await api.clearDebugScreenshots();
      setShots([]);
      setZoomIndex(null);
      onNotify(`${r.removed} اسکرین‌شات خطا پاک شد.`);
    });
  }

  async function handleDeleteShot(name: string) {
    await runAction(`del_shot_${name}`, async () => {
      await api.deleteDebugScreenshot(name);
      setShots((prev) => prev.filter((s) => s.name !== name));
      setZoomIndex(null);
      onNotify("اسکرین‌شات حذف شد.");
    });
  }

  const issueCounts = summary?.issue_counts;
  const totalIssues = issueCounts?.total ?? health?.issues?.total ?? 0;
  const criticalCount = issueCounts?.critical ?? health?.issues?.critical ?? 0;
  const healthStatus = summary?.health_status ?? health?.status ?? "ok";
  const recentLogIssues =
    (summary?.system?.log?.recent_errors ?? health?.log?.recent_errors ?? 0) +
    (summary?.system?.log?.recent_warnings ?? health?.log?.recent_warnings ?? 0);

  const activeShot = zoomIndex !== null ? filteredShots[zoomIndex] ?? null : null;

  return (
    <div className="backdrop" onClick={onClose}>
      <div className="modal health-modal" onClick={(e) => e.stopPropagation()}>
        <div className="modal-head">
          <div className="row" style={{ gap: 10 }}>
            <Activity size={17} />
            <strong>مرکز سلامت و رفع باگ</strong>
            <span
              className={`pill ${
                healthStatus === "critical" ? "bad" : healthStatus === "warning" ? "waiting" : "ok"
              }`}
              style={{ fontSize: 11.5 }}
            >
              {healthStatus === "critical" ? (
                <>
                  <AlertOctagon size={12} /> {criticalCount} خطای بحرانی
                </>
              ) : healthStatus === "warning" ? (
                <>
                  <AlertTriangle size={12} /> {totalIssues} مورد نیازمند بررسی
                </>
              ) : (
                <>
                  <CheckCircle2 size={12} /> سیستم سالم
                </>
              )}
            </span>
          </div>

          <div className="row" style={{ gap: 6, flexWrap: "wrap" }}>
            <button
              type="button"
              className={`sm ${liveRefresh ? "health-live-on" : ""}`}
              onClick={() => setLiveRefresh((v) => !v)}
              title={liveRefresh ? "بروزرسانی خودکار هر ۵ ثانیه فعال است (کلیک برای توقف)" : "فعال‌سازی بروزرسانی خودکار"}
            >
              <span className={`health-live-dot ${liveRefresh ? "on" : ""}`} />
              {liveRefresh ? "زنده" : "متوقف"}
            </button>

            <button
              type="button"
              className="sm"
              disabled={!summary?.compact_report}
              onClick={handleCopyReport}
              title="کپی خلاصه وضعیت و خطاهای فعال برای ارسال یا بررسی (بدون کلید محرمانه)"
            >
              {copiedReport ? <Check size={13} /> : <Copy size={13} />}
              {copiedReport ? "کپی شد" : "کپی گزارش باگ"}
            </button>

            <a
              className="btn-link sm"
              href="/api/debug/log"
              download="anim_studio_diag.log"
              title="دانلود گزارش کامل خطاها و لاگ سیستم (بدون کلیدهای محرمانه)"
            >
              <Download size={13} /> دانلود لاگ
            </a>

            <button type="button" className="sm" disabled={busy} onClick={() => load(false)} title="بروزرسانی دستی">
              <RefreshCw size={13} className={busy ? "spin" : ""} />
            </button>

            <button type="button" className="sm ghost" onClick={onClose} title="بستن (Esc)">
              <X size={16} />
            </button>
          </div>
        </div>

        <div className="health-tabs">
          <button
            type="button"
            className={`health-tab ${tab === "issues" ? "active" : ""}`}
            onClick={() => setTab("issues")}
          >
            <Bug size={14} />
            <span>بررسی و رفع باگ</span>
            {totalIssues > 0 && (
              <span className={`health-tab-badge ${criticalCount > 0 ? "bad" : "warn"}`}>{totalIssues}</span>
            )}
          </button>

          <button
            type="button"
            className={`health-tab ${tab === "overview" ? "active" : ""}`}
            onClick={() => setTab("overview")}
          >
            <Server size={14} />
            <span>نمای کلی سیستم</span>
          </button>

          <button
            type="button"
            className={`health-tab ${tab === "logs" ? "active" : ""}`}
            onClick={() => setTab("logs")}
          >
            <Terminal size={14} />
            <span>لاگ سیستم</span>
            {recentLogIssues > 0 && <span className="health-tab-badge warn">{recentLogIssues}</span>}
          </button>

          <button
            type="button"
            className={`health-tab ${tab === "screenshots" ? "active" : ""}`}
            onClick={() => setTab("screenshots")}
          >
            <Camera size={14} />
            <span>اسکرین‌شات خطا</span>
            {shots.length > 0 && <span className="health-tab-badge">{shots.length}</span>}
          </button>
        </div>

        <div className="modal-body health-modal-body">
          {queue?.state === "paused" && queue.message && (
            <div className="banner warn" style={{ marginBottom: 16 }}>
              <div className="row" style={{ gap: 8 }}>
                <AlertTriangle size={16} />
                <span>{queue.message}</span>
              </div>
              <div className="row" style={{ gap: 6 }}>
                {queue.blocked_account_id && (
                  <button
                    type="button"
                    className="sm primary"
                    disabled={actionBusy !== null}
                    onClick={() =>
                      runAction("banner_login", async () => {
                        const r = await api.loginAccount(queue.blocked_account_id!);
                        onNotify(r.message);
                      })
                    }
                  >
                    <ExternalLink size={13} /> باز کردن مرورگر ({queue.blocked_account_name || "اکانت"})
                  </button>
                )}
                <button
                  type="button"
                  className="sm"
                  disabled={actionBusy !== null}
                  onClick={() =>
                    runAction("banner_resume", async () => {
                      await api.resumeQueue();
                      onNotify("صف ادامه یافت.");
                    })
                  }
                >
                  <Play size={13} /> ادامه صف
                </button>
              </div>
            </div>
          )}

          {/* TAB 1: BUG TRIAGE & SELF-HEALING */}
          {tab === "issues" && (
            <div className="health-section-stack">
              {(!summary || summary.diagnostics.length === 0) &&
              (summary?.failed_images.length ?? 0) === 0 &&
              (summary?.failed_jobs.length ?? 0) === 0 &&
              (summary?.problem_accounts.length ?? 0) === 0 &&
              (summary?.episode_issues.length ?? 0) === 0 &&
              (summary?.video_errors.length ?? 0) === 0 ? (
                <div className="health-clean-state">
                  <CheckCircle2 size={32} className="health-clean-icon" />
                  <strong>همه بخش‌های سیستم سالم و بدون باگ فعال هستند</strong>
                  <p className="muted">
                    هیچ تصویر ناموفق، جاب گیرکرده، خطای اکانت یا هشدار فضای دیسک ثبت نشده است.
                  </p>
                </div>
              ) : (
                <>
                  {/* Smart Diagnosis Triage Cards */}
                  {summary && summary.diagnostics.length > 0 && (
                    <div>
                      <div className="spread" style={{ marginBottom: 8 }}>
                        <strong style={{ fontSize: 13.5 }}>تشخیص هوشمند و رفع سریع</strong>
                        <span className="muted" style={{ fontSize: 12 }}>
                          آخرین بررسی: {formatShortTime(summary.checked_at)}
                        </span>
                      </div>
                      <div className="diag-list">
                        {summary.diagnostics.map((d) => (
                          <div key={d.id} className={`diag-card sev-${d.severity}`}>
                            <div className="diag-card-icon">
                              {d.severity === "critical" ? (
                                <AlertOctagon size={17} />
                              ) : d.severity === "warning" ? (
                                <AlertTriangle size={17} />
                              ) : (
                                <Info size={17} />
                              )}
                            </div>
                            <div className="diag-card-body">
                              <div className="diag-card-title">{d.title}</div>
                              <div className="diag-card-detail">{d.detail}</div>
                            </div>
                            {d.action && d.action_label && (
                              <button
                                type="button"
                                className={`sm ${d.severity === "critical" ? "primary" : ""}`}
                                disabled={actionBusy !== null}
                                onClick={() => handleDiagnosticAction(d)}
                              >
                                <Wrench size={12.5} /> {d.action_label}
                              </button>
                            )}
                          </div>
                        ))}
                      </div>
                    </div>
                  )}

                  {/* Problem Accounts with One-Click Repair */}
                  {summary && summary.problem_accounts.length > 0 && (
                    <div className="health-panel">
                      <div className="spread" style={{ marginBottom: 10 }}>
                        <strong style={{ fontSize: 13.5 }}>
                          اکانت‌های دارای خطا یا محدودیت ({summary.problem_accounts.length})
                        </strong>
                      </div>
                      <div className="health-item-list">
                        {summary.problem_accounts.map((a) => (
                          <div key={a.id} className="health-issue-row">
                            <div className="health-issue-main">
                              <div className="row" style={{ gap: 6, flexWrap: "wrap" }}>
                                {a.kind === "gemini" ? <GeminiIcon size={13} /> : <OpenAIIcon size={13} />}
                                <strong>{a.name}</strong>
                                {!a.enabled && (
                                  <span className="pill" style={{ fontSize: 11 }}>
                                    غیرفعال
                                  </span>
                                )}
                                <span
                                  className={`pill ${
                                    a.status === "ok"
                                      ? "ok"
                                      : a.status === "limited"
                                      ? "waiting"
                                      : "bad"
                                  }`}
                                >
                                  {a.status === "bot_check"
                                    ? "CAPTCHA"
                                    : a.status === "auth_error"
                                    ? "خطای ورود"
                                    : a.status === "limited"
                                    ? "محدود موقت"
                                    : "سالم"}
                                </span>
                                <span className="pill" style={{ fontSize: 11 }}>
                                  سلامت: {Math.round(a.health_score)}%
                                </span>
                                {a.fail_count > 0 && (
                                  <span className="muted" style={{ fontSize: 11.5 }}>
                                    {a.fail_count} خطا
                                  </span>
                                )}
                                {a.cooldown_until && (
                                  <span className="muted mono" style={{ fontSize: 11 }}>
                                    تا {formatShortTime(a.cooldown_until)}
                                  </span>
                                )}
                              </div>
                              {a.last_error && (
                                <div className="health-err-text" dir="auto">
                                  {a.last_error}
                                </div>
                              )}
                              <div className="muted" style={{ fontSize: 11.5 }}>
                                {a.error_category.hint}
                              </div>
                            </div>

                            <div className="row" style={{ gap: 6, flexShrink: 0 }}>
                              {a.kind === "web" && (
                                <button
                                  type="button"
                                  className="sm"
                                  disabled={actionBusy !== null}
                                  onClick={() =>
                                    runAction(`acct_login_${a.id}`, async () => {
                                      const r = await api.loginAccount(a.id);
                                      onNotify(r.message);
                                    })
                                  }
                                  title="باز کردن مرورگر برای ورود یا رفع CAPTCHA"
                                >
                                  <ExternalLink size={12.5} /> ورود
                                </button>
                              )}
                              <button
                                type="button"
                                className="sm"
                                disabled={actionBusy !== null}
                                onClick={() =>
                                  runAction(`acct_test_${a.id}`, async () => {
                                    const r = await api.testAccount(a.id);
                                    onNotify(r.message, !r.ok);
                                  })
                                }
                              >
                                تست
                              </button>
                              <button
                                type="button"
                                className="sm"
                                disabled={actionBusy !== null}
                                onClick={() =>
                                  runAction(`acct_reset_${a.id}`, async () => {
                                    const r = await api.resetDebugAccount(a.id);
                                    onNotify(`وضعیت اکانت «${r.name}» ریست شد.`);
                                  })
                                }
                                title="پاک کردن خطا و رفع محدودیت دستی"
                              >
                                <RotateCcw size={12.5} /> ریست
                              </button>
                            </div>
                          </div>
                        ))}
                      </div>
                    </div>
                  )}

                  {/* Failed / Stuck Jobs Panel */}
                  {summary && summary.failed_jobs.length > 0 && (
                    <div className="health-panel">
                      <div className="spread" style={{ marginBottom: 10 }}>
                        <strong style={{ fontSize: 13.5 }}>
                          جاب‌های ناموفق یا گیرکرده ({summary.issue_counts.failed_jobs + summary.issue_counts.stuck_jobs})
                        </strong>
                        <button
                          type="button"
                          className="sm primary"
                          disabled={actionBusy !== null}
                          onClick={() =>
                            runAction("clear_jobs_panel", async () => {
                              const r = await api.clearFailedJobs();
                              onNotify(
                                `پاکسازی انجام شد: ${r.deleted_failed} جاب ناموفق حذف و ${r.recovered_stuck} جاب گیرکرده بازیابی شد.`
                              );
                            })
                          }
                        >
                          <Wrench size={12.5} /> پاکسازی و بازیابی صف
                        </button>
                      </div>
                      <div className="health-item-list">
                        {summary.failed_jobs.map((jb) => (
                          <div key={jb.id} className="health-issue-row">
                            <div className="health-issue-main">
                              <div className="row" style={{ gap: 6, flexWrap: "wrap" }}>
                                <strong className="mono">Job #{jb.id}</strong>
                                <span className={`pill ${jb.state === "running" ? "bad" : "waiting"}`}>
                                  {jb.state === "running" ? "گیرکرده (running)" : "ناموفق (failed)"}
                                </span>
                                {jb.episode_name && (
                                  <span>
                                    {jb.episode_name}
                                    {jb.plan_number ? ` · پلان ${jb.plan_number}` : ""}
                                  </span>
                                )}
                                <span className="muted" style={{ fontSize: 11.5 }}>
                                  تلاش: {jb.attempts}
                                </span>
                                {jb.created_at && (
                                  <span className="muted mono" style={{ fontSize: 11 }}>
                                    {formatShortTime(jb.created_at)}
                                  </span>
                                )}
                              </div>
                              {jb.error && (
                                <div className="health-err-text" dir="auto">
                                  {jb.error}
                                </div>
                              )}
                            </div>
                          </div>
                        ))}
                      </div>
                    </div>
                  )}

                  {/* Failed Images List with Single & Bulk Retry */}
                  {summary && summary.failed_images.length > 0 && (
                    <div className="health-panel">
                      <div className="spread" style={{ marginBottom: 10 }}>
                        <strong style={{ fontSize: 13.5 }}>
                          تصاویر ناموفق / دارای خطا ({summary.issue_counts.failed_images || summary.failed_images.length})
                        </strong>
                        {summary.issue_counts.failed_images > 0 && (
                          <button
                            type="button"
                            className="sm primary"
                            disabled={actionBusy !== null}
                            onClick={() =>
                              runAction("retry_all_failed_btn", async () => {
                                const r = await api.retryAllFailed();
                                onNotify(`${r.retried} تصویر ناموفق دوباره در صف قرار گرفت.`);
                              })
                            }
                          >
                            <RotateCcw size={12.5} /> تلاش مجدد همه ({summary.issue_counts.failed_images})
                          </button>
                        )}
                      </div>
                      <div className="health-item-list">
                        {summary.failed_images.map((im) => (
                          <div key={im.id} className="health-issue-row">
                            <div className="health-issue-main">
                              <div className="row" style={{ gap: 6, flexWrap: "wrap" }}>
                                <strong>
                                  {im.episode_name} · پلان {im.plan_number}/{im.idx}
                                </strong>
                                {im.status !== "failed" && (
                                  <span className="pill" style={{ fontSize: 11 }}>
                                    {im.status === "pending"
                                      ? "در انتظار تلاش مجدد"
                                      : im.status === "running"
                                      ? "در حال ساخت"
                                      : im.status}
                                  </span>
                                )}
                                <span
                                  className={`pill ${
                                    im.error_category.severity === "critical" ? "bad" : "waiting"
                                  }`}
                                >
                                  {im.error_category.label}
                                </span>
                                {im.account_name && (
                                  <span className="muted" style={{ fontSize: 11.5 }}>
                                    اکانت: {im.account_name}
                                  </span>
                                )}
                                {im.updated_at && (
                                  <span className="muted mono" style={{ fontSize: 11 }}>
                                    {formatShortTime(im.updated_at)}
                                  </span>
                                )}
                              </div>
                              <div className="health-err-text" dir="auto">
                                {im.error}
                              </div>
                            </div>
                            {im.status !== "running" && (
                              <button
                                type="button"
                                className="sm"
                                disabled={actionBusy !== null}
                                onClick={() =>
                                  runAction(`retry_img_${im.id}`, async () => {
                                    await api.regenerateImage(im.id);
                                    onNotify(`تصویر پلان ${im.plan_number}/${im.idx} در صف ساخت مجدد قرار گرفت.`);
                                  })
                                }
                              >
                                <RotateCcw size={12.5} /> تلاش مجدد
                              </button>
                            )}
                          </div>
                        ))}
                      </div>
                    </div>
                  )}

                  {/* Episode & Video Errors */}
                  {summary && (summary.episode_issues.length > 0 || summary.video_errors.length > 0) && (
                    <div className="health-panel">
                      <strong style={{ fontSize: 13.5, display: "block", marginBottom: 10 }}>
                        خطاها و هشدارهای اپیزود / ویدیو ({summary.episode_issues.length + summary.video_errors.length})
                      </strong>
                      <div className="health-item-list">
                        {summary.episode_issues.map((ep) => (
                          <div key={`ep_${ep.id}`} className="health-issue-row">
                            <div className="health-issue-main">
                              <div className="row" style={{ gap: 6, flexWrap: "wrap" }}>
                                <strong>{ep.name}</strong>
                                {ep.project_name && <span className="pill">{ep.project_name}</span>}
                                <span className="pill">{ep.status}</span>
                              </div>
                              {ep.error && (
                                <div className="health-err-text" dir="auto">
                                  خطا: {ep.error}
                                </div>
                              )}
                              {ep.audio_align_error && (
                                <div className="health-err-text" dir="auto">
                                  همگام‌سازی صدا: {ep.audio_align_error}
                                </div>
                              )}
                              {ep.warning && (
                                <div className="muted" style={{ fontSize: 12 }} dir="auto">
                                  هشدار: {ep.warning}
                                </div>
                              )}
                            </div>
                            <button
                              type="button"
                              className="sm"
                              disabled={actionBusy !== null}
                              onClick={() =>
                                runAction(`clear_ep_err_${ep.id}`, async () => {
                                  await api.clearEpisodeErrors(ep.id);
                                  onNotify(`خطاها و هشدارهای اپیزود «${ep.name}» پاک شد.`);
                                })
                              }
                              title="پاک کردن خطا و هشدار ثبت‌شده این اپیزود"
                            >
                              <Trash2 size={12.5} /> پاک کردن خطا
                            </button>
                          </div>
                        ))}
                        {summary.video_errors.map((v) => (
                          <div key={`vid_${v.id}`} className="health-issue-row">
                            <div className="health-issue-main">
                              <div className="row" style={{ gap: 6, flexWrap: "wrap" }}>
                                <strong>
                                  ویدیو · {v.episode_name} · پلان {v.plan_number}
                                </strong>
                                {v.provider_name && <span className="pill">{v.provider_name}</span>}
                              </div>
                              <div className="health-err-text" dir="auto">
                                {v.error || "خطا در تولید ویدیو"}
                              </div>
                            </div>
                          </div>
                        ))}
                      </div>
                    </div>
                  )}
                </>
              )}
            </div>
          )}

          {/* TAB 2: SYSTEM OVERVIEW & ACCOUNT REPORT */}
          {tab === "overview" && (
            <div className="health-section-stack">
              {health && (
                <div className="health-metrics-grid">
                  <div className="card health-metric-card">
                    <div className="spread" style={{ marginBottom: 6 }}>
                      <span className="row" style={{ gap: 6 }}>
                        <Database size={14} /> <strong>دیتابیس و بکاپ</strong>
                      </span>
                      <span className={`pill ${health.db.ok ? "ok" : "bad"}`}>
                        <CheckCircle2 size={12} /> {health.db.ok ? "سالم" : "خطا"}
                      </span>
                    </div>
                    <div className="muted" style={{ fontSize: 12 }}>
                      حجم دیتابیس: {formatBytes(health.db.size_bytes)}
                    </div>
                    <div className="spread" style={{ marginTop: 6, gap: 6 }}>
                      <span className="muted" style={{ fontSize: 11.5 }}>
                        {health.db.latest_backup
                          ? `آخرین بکاپ: ${health.db.latest_backup.name} (${formatBytes(health.db.latest_backup.size)})`
                          : "بدون بکاپ"}
                      </span>
                      <button
                        type="button"
                        className="sm"
                        disabled={actionBusy !== null}
                        onClick={() =>
                          runAction("backup_now_card", async () => {
                            const r = await api.backupNow();
                            onNotify(`بکاپ دیتابیس ایجاد شد: ${r.latest_backup?.name || "OK"}`);
                          })
                        }
                      >
                        بکاپ فوری
                      </button>
                    </div>
                  </div>

                  <div className="card health-metric-card">
                    <div className="spread" style={{ marginBottom: 6 }}>
                      <strong>مرورگر وب ({health.browser.channel})</strong>
                      <span className={`pill ${health.browser.ok ? "ok" : "bad"}`}>
                        {health.browser.ok ? "آماده" : "پیدا نشد"}
                      </span>
                    </div>
                    <div
                      className="muted mono"
                      style={{ fontSize: 11.5, overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap" }}
                      title={health.browser.executable || ""}
                    >
                      {health.browser.executable || "Chrome/Edge پیدا نشد"}
                    </div>
                    <div className="row" style={{ gap: 6, marginTop: 8 }}>
                      <span className={`pill ${health.ffmpeg_ok ? "ok" : "waiting"}`} style={{ fontSize: 11 }}>
                        FFmpeg: {health.ffmpeg_ok ? "نصب" : "یافت نشد"}
                      </span>
                      {summary?.system?.python_version && (
                        <span className="pill" style={{ fontSize: 11 }}>
                          Python {summary.system.python_version}
                        </span>
                      )}
                    </div>
                  </div>

                  <div className="card health-metric-card">
                    <div className="spread" style={{ marginBottom: 6 }}>
                      <strong>استخر اکانت‌ها</strong>
                      <span className="pill">
                        {health.accounts.enabled} از {health.accounts.total} فعال
                      </span>
                    </div>
                    <div className="row" style={{ gap: 6, marginTop: 4, flexWrap: "wrap" }}>
                      <span className="pill ok">وب واردشده: {health.accounts.web_logged_in}</span>
                      {health.accounts.limited > 0 && (
                        <span className="pill waiting">محدود: {health.accounts.limited}</span>
                      )}
                      {health.accounts.bot_check > 0 && (
                        <span className="pill bad">CAPTCHA: {health.accounts.bot_check}</span>
                      )}
                      {health.accounts.auth_error > 0 && (
                        <span className="pill bad">خطای ورود: {health.accounts.auth_error}</span>
                      )}
                    </div>
                  </div>

                  <div className="card health-metric-card">
                    <div className="spread" style={{ marginBottom: 6 }}>
                      <strong>وضعیت صف و جاب‌ها</strong>
                      <span className={`pill ${queue?.state || "idle"}`}>{queue?.state || "idle"}</span>
                    </div>
                    <div className="muted" style={{ fontSize: 12 }}>
                      در صف: {queue?.counts?.queued ?? 0} · در حال ساخت: {queue?.counts?.running ?? 0} · خطا:{" "}
                      {queue?.counts?.failed ?? 0}
                    </div>
                    <div className="spread" style={{ marginTop: 8, gap: 6 }}>
                      <span className="muted" style={{ fontSize: 11.5 }}>
                        آپتایم: {formatUptime(health.uptime_sec)}
                      </span>
                      {((queue?.counts?.failed ?? 0) > 0 || (health.issues?.stuck_jobs ?? 0) > 0) && (
                        <button
                          type="button"
                          className="sm"
                          disabled={actionBusy !== null}
                          onClick={() =>
                            runAction("clear_jobs_card", async () => {
                              const r = await api.clearFailedJobs();
                              onNotify(`${r.deleted_failed} جاب ناموفق حذف و ${r.recovered_stuck} جاب بازیابی شد.`);
                            })
                          }
                        >
                          پاکسازی جاب‌ها
                        </button>
                      )}
                    </div>
                  </div>

                  {health.storage && health.storage.total_gb > 0 && (
                    <div className="card health-metric-card" style={{ gridColumn: "1 / -1" }}>
                      <div className="spread" style={{ marginBottom: 6 }}>
                        <span className="row" style={{ gap: 6 }}>
                          <HardDrive size={14} /> <strong>فضای دیسک و لاگ سیستم</strong>
                        </span>
                        <span
                          className={`pill ${
                            health.storage.critical_space
                              ? "bad"
                              : health.storage.low_space
                              ? "waiting"
                              : "ok"
                          }`}
                        >
                          {health.storage.free_gb} GB آزاد از {health.storage.total_gb} GB
                        </span>
                      </div>
                      <div className="acct-report-track" style={{ height: 7, marginBottom: 6 }}>
                        <div
                          className="acct-report-fill"
                          style={{
                            width: `${Math.min(100, Math.max(2, health.storage.used_pct))}%`,
                            background: health.storage.critical_space
                              ? "var(--bad)"
                              : health.storage.low_space
                              ? "var(--warn)"
                              : undefined,
                          }}
                        />
                      </div>
                      <div className="spread muted" style={{ fontSize: 11.5 }}>
                        <span>حجم فایل لاگ: {formatBytes(health.log?.size_bytes)}</span>
                        <span>اسکرین‌شات دیباگ: {health.debug_screenshots}</span>
                      </div>
                    </div>
                  )}
                </div>
              )}

              {accounts.length > 0 &&
                (() => {
                  const totalAll = accounts.reduce((s, a) => s + (a.images_done ?? 0), 0);
                  const sessAll = accounts.reduce((s, a) => s + (a.session_images ?? 0), 0);
                  const maxVal = Math.max(1, ...accounts.map((a) => a.images_done ?? 0));
                  const sorted = [...accounts].sort((a, b) => (b.images_done ?? 0) - (a.images_done ?? 0));
                  return (
                    <div className="acct-report-card" style={{ marginBottom: 0 }}>
                      <div className="spread" style={{ gap: 8, marginBottom: 10 }}>
                        <strong style={{ fontSize: 13.5 }}>گزارش تولید تصویر و سلامت هر اکانت</strong>
                        <div className="row" style={{ gap: 6 }}>
                          <span className="pill" style={{ fontSize: 11.5 }}>
                            این دوره: {sessAll}
                          </span>
                          <span className="pill ok" style={{ fontSize: 11.5, fontWeight: 700 }}>
                            مجموع کل: {totalAll}
                          </span>
                        </div>
                      </div>
                      <div className="acct-report-bars">
                        {sorted.map((a) => {
                          const done = a.images_done ?? 0;
                          const sess = a.session_images ?? 0;
                          const pct = totalAll > 0 ? Math.max(done > 0 ? 4 : 0, Math.round((done / maxVal) * 100)) : 0;
                          const share = totalAll > 0 ? Math.round((done / totalAll) * 100) : 0;
                          const hs = Math.round(a.health_score ?? 100);
                          return (
                            <div key={a.id} className="acct-report-row">
                              <div className="acct-report-label" title={a.email || a.name}>
                                {a.kind === "gemini" ? <GeminiIcon size={13} /> : <OpenAIIcon size={13} />}
                                <span>{a.name}</span>
                              </div>
                              <div className="acct-report-track">
                                <div className="acct-report-fill" style={{ width: `${pct}%` }} />
                              </div>
                              <div className="acct-report-nums">
                                <span
                                  className={`pill ${hs >= 75 ? "ok" : hs >= 45 ? "waiting" : "bad"}`}
                                  style={{ fontSize: 10.5, padding: "0 6px" }}
                                  title="امتیاز سلامت اکانت"
                                >
                                  {hs}%
                                </span>
                                <span className="muted" style={{ fontSize: 11.5 }}>
                                  {sess} دوره
                                </span>
                                <span className="acct-report-total">{done}</span>
                                <span
                                  className="muted"
                                  style={{ fontSize: 11, minWidth: 30, textAlign: "left" }}
                                  dir="ltr"
                                >
                                  {share}%
                                </span>
                              </div>
                            </div>
                          );
                        })}
                      </div>
                    </div>
                  );
                })()}
            </div>
          )}

          {/* TAB 3: SEARCHABLE PERSISTENT & LIVE LOGS */}
          {tab === "logs" && (
            <div className="health-section-stack">
              <div className="health-log-toolbar">
                <div className="segmented">
                  <button
                    type="button"
                    className={logSource === "persistent" ? "active" : ""}
                    onClick={() => setLogSource("persistent")}
                  >
                    لاگ دائمی ({persistentLogTotal || persistentLogs.length})
                  </button>
                  <button
                    type="button"
                    className={logSource === "live" ? "active" : ""}
                    onClick={() => setLogSource("live")}
                  >
                    لاگ زنده صف ({queue?.log?.length ?? 0})
                  </button>
                </div>

                <div className="segmented">
                  <button
                    type="button"
                    className={logLevel === "all" ? "active" : ""}
                    onClick={() => setLogLevel("all")}
                  >
                    همه
                  </button>
                  <button
                    type="button"
                    className={logLevel === "errors_warnings" ? "active" : ""}
                    onClick={() => setLogLevel("errors_warnings")}
                  >
                    خطا و هشدار
                  </button>
                  <button
                    type="button"
                    className={logLevel === "error" ? "active" : ""}
                    onClick={() => setLogLevel("error")}
                  >
                    فقط خطا
                  </button>
                </div>
              </div>

              <div className="health-log-search-row">
                <div className="health-search-box">
                  <Search size={14} className="muted" />
                  <input
                    type="text"
                    value={logQuery}
                    onChange={(e) => setLogQuery(e.target.value)}
                    placeholder="جستجو در لاگ (مثلاً timeout، CAPTCHA، نام اپیزود یا اکانت)..."
                  />
                  {logQuery && (
                    <button
                      type="button"
                      className="ghost sm"
                      style={{ padding: "0 4px", minHeight: 22 }}
                      onClick={() => setLogQuery("")}
                    >
                      <X size={13} />
                    </button>
                  )}
                </div>

                <button
                  type="button"
                  className="sm"
                  disabled={displayedLogs.length === 0}
                  onClick={handleCopyLogs}
                >
                  {copiedLogs ? <Check size={13} /> : <Copy size={13} />}
                  {copiedLogs ? "کپی شد" : `کپی (${displayedLogs.length})`}
                </button>

                <button
                  type="button"
                  className="sm"
                  disabled={actionBusy !== null}
                  onClick={handleClearLogs}
                  title="پاکسازی فایل app.log و لاگ نشست فعلی"
                >
                  <Trash2 size={13} /> پاکسازی لاگ
                </button>
              </div>

              <div className="card health-log-viewer">
                {displayedLogs.length === 0 ? (
                  <div className="muted" style={{ textAlign: "center", padding: 24 }}>
                    {logQuery || logLevel !== "all"
                      ? "موردی مطابق این فیلتر در لاگ پیدا نشد."
                      : "هنوز رویدادی ثبت نشده است."}
                  </div>
                ) : (
                  displayedLogs.map((entry, idx) => (
                    <div key={`${entry.timestamp}_${idx}`} className={`health-log-line lvl-${entry.level.toLowerCase()}`}>
                      <span className={`health-log-lvl lvl-${entry.level.toLowerCase()}`}>{entry.level}</span>
                      {entry.source && <span className="health-log-src">{entry.source}</span>}
                      {entry.timestamp && (
                        <span className="health-log-ts mono" dir="ltr">
                          {entry.timestamp}
                        </span>
                      )}
                      <span className="health-log-msg" dir="auto">
                        {entry.message}
                      </span>
                    </div>
                  ))
                )}
              </div>
            </div>
          )}

          {/* TAB 4: DEBUG SCREENSHOTS */}
          {tab === "screenshots" && (
            <div className="health-section-stack">
              <div className="spread" style={{ gap: 8, flexWrap: "wrap" }}>
                <div className="row" style={{ gap: 6, flexWrap: "wrap" }}>
                  <strong style={{ fontSize: 13.5 }}>اسکرین‌شات‌های خطای مرورگر ({filteredShots.length})</strong>
                  {uniqueShotTags.length > 1 && (
                    <div className="row" style={{ gap: 4, flexWrap: "wrap" }}>
                      <button
                        type="button"
                        className={`sm ${shotTagFilter === "all" ? "primary" : ""}`}
                        onClick={() => setShotTagFilter("all")}
                      >
                        همه ({shots.length})
                      </button>
                      {uniqueShotTags.map((t) => (
                        <button
                          key={t.tag}
                          type="button"
                          className={`sm ${shotTagFilter === t.tag ? "primary" : ""}`}
                          onClick={() => setShotTagFilter(t.tag)}
                        >
                          {t.label} ({t.count})
                        </button>
                      ))}
                    </div>
                  )}
                </div>

                {shots.length > 0 && (
                  <button
                    type="button"
                    className="sm"
                    disabled={actionBusy !== null}
                    onClick={handleClearShots}
                  >
                    <Trash2 size={13} /> پاکسازی همه ({shots.length})
                  </button>
                )}
              </div>

              {filteredShots.length === 0 ? (
                <div className="health-clean-state" style={{ padding: 28 }}>
                  <ShieldAlert size={26} className="muted" />
                  <strong>هیچ اسکرین‌شات خطایی ثبت نشده است</strong>
                  <p className="muted">در صورت بروز خطا در مرورگر ChatGPT، تصویر صفحه به‌صورت خودکار اینجا ثبت می‌شود.</p>
                </div>
              ) : (
                <div className="health-shot-grid">
                  {filteredShots.map((s, idx) => (
                    <div key={s.name} className="health-shot-card" onClick={() => setZoomIndex(idx)}>
                      <div className="health-shot-thumb">
                        <img src={s.url} alt={s.name} loading="lazy" />
                        <span className="health-shot-tag">{s.tag_label || s.tag || "خطا"}</span>
                        <button
                          type="button"
                          className="health-shot-del"
                          title="حذف این اسکرین‌شات"
                          onClick={(e) => {
                            e.stopPropagation();
                            handleDeleteShot(s.name);
                          }}
                        >
                          <Trash2 size={12.5} />
                        </button>
                      </div>
                      <div className="health-shot-meta">
                        <div className="spread" style={{ gap: 6 }}>
                          <span className="muted mono" style={{ fontSize: 11 }} dir="ltr">
                            {formatShortTime(s.mtime)}
                          </span>
                          <span className="row muted" style={{ gap: 4, fontSize: 11 }}>
                            {s.account_id ? `اکانت #${s.account_id} · ` : ""}
                            {formatBytes(s.size)}
                            <ZoomIn size={12} />
                          </span>
                        </div>
                        {s.tag_hint && (
                          <div className="muted" style={{ fontSize: 11.5, marginTop: 2 }}>
                            {s.tag_hint}
                          </div>
                        )}
                      </div>
                    </div>
                  ))}
                </div>
              )}
            </div>
          )}
        </div>
      </div>

      {activeShot && zoomIndex !== null && (
        <div
          className="lightbox health-lightbox"
          onClick={(e) => {
            e.stopPropagation();
            setZoomIndex(null);
          }}
        >
          <button
            type="button"
            className="lightbox-close"
            onClick={(e) => {
              e.stopPropagation();
              setZoomIndex(null);
            }}
            title="بستن (Esc)"
          >
            <X size={18} />
          </button>

          {filteredShots.length > 1 && (
            <>
              <button
                type="button"
                className="lightbox-nav prev"
                onClick={(e) => {
                  e.stopPropagation();
                  setZoomIndex((zoomIndex - 1 + filteredShots.length) % filteredShots.length);
                }}
                title="قبلی"
              >
                <ChevronRight size={20} />
              </button>
              <button
                type="button"
                className="lightbox-nav next"
                onClick={(e) => {
                  e.stopPropagation();
                  setZoomIndex((zoomIndex + 1) % filteredShots.length);
                }}
                title="بعدی"
              >
                <ChevronLeft size={20} />
              </button>
            </>
          )}

          <img src={activeShot.url} alt={activeShot.name} onClick={(e) => e.stopPropagation()} />

          <div className="health-lightbox-bar" onClick={(e) => e.stopPropagation()}>
            <div className="row" style={{ gap: 8, flexWrap: "wrap" }}>
              <span className="pill bad">{activeShot.tag_label || "خطا"}</span>
              {filteredShots.length > 1 && (
                <span className="pill mono" style={{ fontSize: 11 }} dir="ltr">
                  {zoomIndex + 1} / {filteredShots.length}
                </span>
              )}
              <span className="mono" style={{ fontSize: 12 }} dir="ltr">
                {activeShot.name}
              </span>
              <span className="muted mono" style={{ fontSize: 11.5 }} dir="ltr">
                {formatShortTime(activeShot.mtime)}
              </span>
            </div>
            <div className="row" style={{ gap: 6 }}>
              <a className="btn-link sm" href={activeShot.url} download={activeShot.name}>
                <Download size={13} /> دانلود
              </a>
              <button
                type="button"
                className="sm"
                onClick={() => handleDeleteShot(activeShot.name)}
              >
                <Trash2 size={13} /> حذف
              </button>
              <button type="button" className="sm" onClick={() => setZoomIndex(null)}>
                بستن
              </button>
            </div>
          </div>
        </div>
      )}
    </div>
  );
}
