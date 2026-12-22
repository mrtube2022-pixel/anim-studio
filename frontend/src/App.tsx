import { useCallback, useEffect, useState } from "react";
import { Activity, ArrowRight, Clock, ExternalLink, FileSpreadsheet, FolderOpen, Layers, Loader2, Moon, Music, Pause, Play, Plus, Settings as SettingsIcon, Sparkles, Sun, Trash2, Upload, Users, X } from "lucide-react";
import { Account, api, Assets, DirectingStyle, Episode, EpisodeSummary, Project, QueueStatus, Settings } from "./api";
import { readAudioFileDuration } from "./audioMeta";
import { ConfirmDeleteModal } from "./components/ConfirmDeleteModal";
import { DecoupageEditor } from "./components/DecoupageEditor";
import { EpisodesManager } from "./components/EpisodesManager";
import { Gallery } from "./components/Gallery";
import { HealthModal } from "./components/HealthModal";
import { ProjectsDashboard } from "./components/ProjectsDashboard";
import { AspectRatioIcon, NanoBananaIcon, OpenAIIcon } from "./components/ProviderIcons";
import { SettingsModal, SettingsTab } from "./components/SettingsModal";
import { WelcomeScreen } from "./components/WelcomeScreen";

function playGentleAlert() {
  try {
    const AudioCtx = window.AudioContext || (window as unknown as { webkitAudioContext: typeof AudioContext }).webkitAudioContext;
    if (!AudioCtx) return;
    const ctx = new AudioCtx();
    const osc = ctx.createOscillator();
    const gain = ctx.createGain();
    osc.type = "sine";
    osc.frequency.setValueAtTime(523.25, ctx.currentTime);
    osc.frequency.exponentialRampToValueAtTime(659.25, ctx.currentTime + 0.14);
    gain.gain.setValueAtTime(0.05, ctx.currentTime);
    gain.gain.exponentialRampToValueAtTime(0.001, ctx.currentTime + 0.35);
    osc.connect(gain);
    gain.connect(ctx.destination);
    osc.start();
    osc.stop(ctx.currentTime + 0.36);
  } catch {
    /* ignore audio errors */
  }
}

function formatCountdown(iso: string | null): string | null {
  if (!iso) return null;
  const diff = Math.max(0, Math.floor((new Date(iso).getTime() - Date.now()) / 1000));
  if (diff <= 0) return "00:00";
  const h = Math.floor(diff / 3600);
  const m = Math.floor((diff % 3600) / 60);
  const s = diff % 60;
  const pad = (n: number) => String(n).padStart(2, "0");
  return h > 0 ? `${pad(h)}:${pad(m)}:${pad(s)}` : `${pad(m)}:${pad(s)}`;
}

export default function App() {
  const [settings, setSettings] = useState<Settings | null>(null);
  const [projects, setProjects] = useState<Project[]>([]);
  const [activeProjectId, setActiveProjectId] = useState<number | null>(null);
  const [assets, setAssets] = useState<Assets | null>(null);
  const [accounts, setAccounts] = useState<Account[]>([]);
  const [activeAccounts, setActiveAccounts] = useState<{ api: number | null; web: number | null; gemini: number | null }>({
    api: null,
    web: null,
    gemini: null,
  });
  const [episodes, setEpisodes] = useState<EpisodeSummary[]>([]);
  const [activeEp, setActiveEp] = useState<Episode | null>(null);
  const [queue, setQueue] = useState<QueueStatus | null>(null);
  const [countdown, setCountdown] = useState<string | null>(null);
  const [showSettings, setShowSettings] = useState(false);
  const [settingsTab, setSettingsTab] = useState<SettingsTab | undefined>(undefined);
  const [showEpisodes, setShowEpisodes] = useState(false);
  const [showHealth, setShowHealth] = useState(false);
  const [showWelcome, setShowWelcome] = useState<boolean>(() => {
    try {
      return sessionStorage.getItem("anim_studio_entered") !== "1";
    } catch {
      return true;
    }
  });

  function enterStudioView(projectIdToOpen?: number) {
    try {
      sessionStorage.setItem("anim_studio_entered", "1");
    } catch {
      /* ignore */
    }
    setShowWelcome(false);
    if (projectIdToOpen) {
      enterProject(projectIdToOpen);
    }
  }

  function openSettingsModal(tab?: SettingsTab) {
    setSettingsTab(tab);
    setShowSettings(true);
  }

  // Main form state
  const [epName, setEpName] = useState("");
  const [mode, setMode] = useState<"direct" | "narration">("direct");
  const [epStyle, setEpStyle] = useState<DirectingStyle>("balanced");
  const [text, setText] = useState("");
  const [audioSec, setAudioSec] = useState("");
  const [epAudioFile, setEpAudioFile] = useState<File | null>(null);
  const [stageOverride, setStageOverride] = useState<1 | 2 | 3 | 4 | 5 | null>(null);
  const [confirmDelEp, setConfirmDelEp] = useState<EpisodeSummary | null>(null);
  const [submitting, setSubmitting] = useState(false);
  const [pickingPath, setPickingPath] = useState(false);
  const [formError, setFormError] = useState<string | null>(null);
  const [toast, setToast] = useState<{ msg: string; error?: boolean } | null>(null);
  const [theme, setTheme] = useState<"dark" | "light">(() => {
    try {
      return localStorage.getItem("anim_studio_theme") === "light" ? "light" : "dark";
    } catch {
      return "dark";
    }
  });

  useEffect(() => {
    document.documentElement.dataset.theme = theme;
    try {
      localStorage.setItem("anim_studio_theme", theme);
    } catch {
      /* ignore */
    }
  }, [theme]);

  const toggleTheme = useCallback(() => {
    setTheme((prev) => (prev === "dark" ? "light" : "dark"));
  }, []);

  const notify = useCallback((msg: string, error = false) => {
    setToast({ msg, error });
  }, []);

  useEffect(() => {
    if (!toast) return;
    const t = setTimeout(() => setToast(null), 4500);
    return () => clearTimeout(t);
  }, [toast]);

  const activeProject = projects.find((p) => p.id === activeProjectId) ?? null;

  useEffect(() => {
    if (activeProject?.directing_style) {
      setEpStyle(activeProject.directing_style);
    }
  }, [activeProject?.id, activeProject?.directing_style]);

  const loadCore = useCallback(async () => {
    const pid = activeProjectId ?? 1;
    const [s, prjs, a, ac, eps, q] = await Promise.all([
      api.getSettings(),
      api.listProjects(),
      api.getAssets(pid),
      api.getAccounts(),
      api.listEpisodes(pid),
      api.getQueue(),
    ]);
    setSettings(s);
    setProjects(prjs);
    setAssets(a);
    setAccounts(ac.accounts);
    setActiveAccounts(ac.active);
    setEpisodes(eps);
    setQueue(q);
  }, [activeProjectId]);

  const refreshActive = useCallback(async () => {
    const pid = activeProjectId ?? 1;
    const [prjs, eps, q, ac] = await Promise.all([
      api.listProjects(),
      api.listEpisodes(pid),
      api.getQueue(),
      api.getAccounts(),
    ]);
    setProjects(prjs);
    setEpisodes(eps);
    setQueue(q);
    setAccounts(ac.accounts);
    setActiveAccounts(ac.active);
    if (activeEp) {
      try {
        const updated = await api.getEpisode(activeEp.id);
        setActiveEp(updated);
      } catch {
        setActiveEp(null);
      }
    }
  }, [activeEp, activeProjectId]);

  useEffect(() => {
    loadCore().catch((e) => notify(e.message, true));
  }, [loadCore, notify]);

  async function enterProject(pid: number) {
    setActiveProjectId(pid);
    setActiveEp(null);
    setStageOverride(null);
    setShowEpisodes(false);
    try {
      localStorage.setItem("anim_studio_last_project", String(pid));
    } catch {
      /* ignore */
    }
    try {
      const [a, eps] = await Promise.all([api.getAssets(pid), api.listEpisodes(pid)]);
      setAssets(a);
      setEpisodes(eps);
    } catch (e: unknown) {
      notify((e as Error).message, true);
    }
  }

  // Apply chosen font & dynamically load extra custom uploaded fonts (without overriding built-in Yekan Bakh weights)
  useEffect(() => {
    if (!settings) return;
    const styleId = "custom-font-faces";
    let el = document.getElementById(styleId);
    if (!el) {
      el = document.createElement("style");
      el.id = styleId;
      document.head.appendChild(el);
    }
    const builtinYekan = new Set([
      "yekanbakh-regular.ttf",
      "yekanbakh-bold.ttf",
      "yekanbakh-extrablack.ttf",
    ]);
    const extraYekanFiles = (assets?.fonts || []).filter(
      (f) => /yekan/i.test(f) && !builtinYekan.has(f.toLowerCase())
    );
    if (extraYekanFiles.length > 0) {
      el.textContent = extraYekanFiles
        .map((f) => {
          const weight = /extrablack|black|heavy/i.test(f)
            ? "800 950"
            : /bold/i.test(f)
            ? "600 700"
            : "100 500";
          return `@font-face { font-family: "Yekan Bakh"; src: url("/api/fonts/${encodeURIComponent(f)}"); font-weight: ${weight}; font-style: normal; font-display: swap; }`;
        })
        .join("\n");
    } else {
      el.textContent = "";
    }
    const stack =
      settings.font === "Vazirmatn"
        ? `"Montserrat", "Vazirmatn", "Yekan Bakh", -apple-system, BlinkMacSystemFont, sans-serif`
        : `"Montserrat", "Yekan Bakh", "Vazirmatn", -apple-system, BlinkMacSystemFont, sans-serif`;
    document.documentElement.style.setProperty("--font-main", stack);
  }, [settings, assets]);

  // Polling while running/waiting or waiting for Chrome login completion
  const isWatchingLogin = accounts.some((a) => Boolean(a.watching_login));
  useEffect(() => {
    const active =
      queue?.state === "running" ||
      queue?.state === "waiting" ||
      activeEp?.status === "running" ||
      activeEp?.audio_align_status === "running" ||
      isWatchingLogin;
    const id = setInterval(() => {
      refreshActive().catch(() => {});
    }, active ? 1500 : 6000);
    return () => clearInterval(id);
  }, [queue?.state, activeEp?.status, activeEp?.audio_align_status, isWatchingLogin, refreshActive]);

  // Subtle chime once when queue pauses with an error/CAPTCHA
  const [lastAlertMsg, setLastAlertMsg] = useState<string>("");
  useEffect(() => {
    if (queue?.state === "paused" && queue.message && (queue.blocked_account_id || /CAPTCHA|خطا|تأیید/i.test(queue.message))) {
      if (lastAlertMsg !== queue.message) {
        setLastAlertMsg(queue.message);
        playGentleAlert();
      }
    } else if (queue?.state !== "paused") {
      if (lastAlertMsg) setLastAlertMsg("");
    }
  }, [queue?.state, queue?.message, queue?.blocked_account_id, lastAlertMsg]);

  // Live 1-second countdown during cooldown wait
  useEffect(() => {
    if (!queue?.wake_at) {
      setCountdown(null);
      return;
    }
    setCountdown(formatCountdown(queue.wake_at));
    const id = setInterval(() => setCountdown(formatCountdown(queue.wake_at)), 1000);
    return () => clearInterval(id);
  }, [queue?.wake_at]);

  const freeStageTesting = Boolean(settings?.free_stage_testing);

  useEffect(() => {
    if (!freeStageTesting && stageOverride !== null) {
      setStageOverride(null);
    }
  }, [freeStageTesting, stageOverride]);

  const canClickStep = (stepNum: 1 | 2 | 3 | 4 | 5): boolean => {
    if (freeStageTesting) return true;
    if (!activeEp) return false;
    if (activeEp.status !== "draft") return true;
    return stepNum === 1 || stepNum === 2;
  };

  async function handleStepClick(stepNum: 1 | 2 | 3 | 4 | 5) {
    if (!activeEp) {
      if (!freeStageTesting) return;
      if (stepNum === 1) {
        setStageOverride(null);
        return;
      }
      const pid = activeProject?.id ?? 1;
      setSubmitting(true);
      try {
        const ep = await api.createQuickTestEpisode({
          project_id: pid,
          name: epName.trim() || undefined,
          target_stage: stepNum,
          prompt_text: text.trim() || undefined,
        });
        setActiveEp(ep);
        setStageOverride(stepNum);
        setEpisodes(await api.listEpisodes(pid));
        setProjects(await api.listProjects());
      } catch (e: unknown) {
        notify((e as Error).message, true);
      } finally {
        setSubmitting(false);
      }
      return;
    }
    if (!canClickStep(stepNum)) return;
    setStageOverride(stepNum);
  }

  const effectiveStage: 1 | 2 | 3 | 4 | 5 = stageOverride
    ? stageOverride
    : !activeEp
    ? 1
    : activeEp.status === "draft"
    ? activeEp.workflow_stage === "decoupage"
      ? 1
      : 2
    : 3;

  async function handleCreate() {
    const pid = activeProject?.id ?? 1;
    if (!text.trim() && freeStageTesting) {
      setFormError(null);
      setSubmitting(true);
      try {
        let ep = await api.createQuickTestEpisode({
          project_id: pid,
          name: epName.trim() || undefined,
          target_stage: mode === "direct" ? 1 : 2,
        });
        if (epAudioFile) {
          const parsedSec = Number(audioSec);
          const sec = audioSec.trim() && !Number.isNaN(parsedSec) && parsedSec > 0 ? parsedSec : null;
          ep = await api.uploadEpisodeAudio(ep.id, epAudioFile, { duration_sec: sec, auto_retime: true });
        }
        setActiveEp(ep);
        setStageOverride(null);
        setEpName("");
        setText("");
        setAudioSec("");
        setEpAudioFile(null);
        setEpisodes(await api.listEpisodes(pid));
        setProjects(await api.listProjects());
      } catch (e: unknown) {
        const msg = (e as Error).message;
        setFormError(msg);
        notify(msg, true);
      } finally {
        setSubmitting(false);
      }
      return;
    }
    if (!epName.trim() || !text.trim()) {
      setFormError("نام قسمت و متن را وارد کنید.");
      notify("نام قسمت و متن را وارد کنید.", true);
      return;
    }
    setFormError(null);
    const ipp = activeProject?.images_per_plan ?? settings?.images_per_plan ?? 2;
    const parsedSec = Number(audioSec);
    const sec = audioSec.trim() && !Number.isNaN(parsedSec) && parsedSec > 0 ? parsedSec : null;
    setSubmitting(true);
    try {
      let ep = await api.createEpisode({
        name: epName.trim(),
        mode,
        text,
        audio_sec: sec,
        project_id: pid,
        directing_style: mode === "narration" ? epStyle : undefined,
      });
      if (epAudioFile) {
        try {
          ep = await api.uploadEpisodeAudio(ep.id, epAudioFile, { duration_sec: sec, auto_retime: true });
        } catch (audioErr: unknown) {
          notify(`قسمت ساخته شد اما آپلود فایل صوتی ناموفق بود: ${(audioErr as Error).message}`, true);
        }
      }
      if (settings && !settings.ui_show_decoupage_editor && ep.workflow_stage !== "decoupage") {
        ep = await api.startEpisode(ep.id, ipp);
        notify("تولید تصاویر آغاز شد.");
      } else if (ep.workflow_stage === "decoupage") {
        notify("فایل اکسل دکوپاژ ساخته شد! می‌توانید در Excel ویرایش کنید یا پرامپت‌ها را بسازید.");
      }
      setActiveEp(ep);
      setStageOverride(null);
      setEpName("");
      setText("");
      setAudioSec("");
      setEpAudioFile(null);
      setFormError(null);
      setEpisodes(await api.listEpisodes(pid));
      setProjects(await api.listProjects());
    } catch (e: unknown) {
      const msg = (e as Error).message;
      setFormError(msg);
      notify(msg, true);
    } finally {
      setSubmitting(false);
    }
  }

  async function selectEpisode(id: number) {
    try {
      setStageOverride(null);
      setActiveEp(await api.getEpisode(id));
    } catch (e: unknown) {
      notify((e as Error).message, true);
    }
  }

  async function removeEpisode(id: number) {
    const pid = activeProject?.id ?? 1;
    try {
      await api.delEpisode(id);
      if (activeEp?.id === id) setActiveEp(null);
      setEpisodes(await api.listEpisodes(pid));
      setProjects(await api.listProjects());
    } catch (e: unknown) {
      notify((e as Error).message, true);
    }
  }

  async function handleUploadTextOrExcel(file?: File | null) {
    if (!file) return;
    const lower = file.name.toLowerCase();
    if (lower.endsWith(".xlsx") || lower.endsWith(".xlsm")) {
      const pid = activeProject?.id ?? 1;
      setSubmitting(true);
      setFormError(null);
      try {
        const ep = await api.createEpisodeFromExcel(pid, epName.trim(), file);
        setActiveEp(ep);
        setEpName("");
        setText("");
        setAudioSec("");
        setEpisodes(await api.listEpisodes(pid));
        setProjects(await api.listProjects());
        notify(
          ep.workflow_stage === "prompts"
            ? "فایل اکسل وارد شد (پرامپت‌ها آماده مرور است)."
            : "فایل اکسل دکوپاژ وارد شد! می‌توانید به مرحله ساخت پرامپت بروید."
        );
      } catch (e: unknown) {
        const msg = (e as Error).message;
        setFormError(msg);
        notify(msg, true);
      } finally {
        setSubmitting(false);
      }
      return;
    }
    try {
      const content = await file.text();
      setText(content);
      if (!epName.trim()) {
        setEpName(file.name.replace(/\.[^.]+$/, ""));
      }
      notify("متن فایل بارگذاری شد.");
    } catch (e: unknown) {
      notify((e as Error).message, true);
    }
  }

  const effectiveImageProvider = activeProject?.image_provider || settings?.provider || "web";
  const effectiveTextProvider = activeProject?.text_provider || settings?.provider || "web";
  const acctKindFor = (prov: string): "api" | "web" | "gemini" => (prov === "web" ? "web" : prov === "gemini" ? "gemini" : "api");
  const providerAccounts = accounts.filter((a) => a.kind === acctKindFor(effectiveImageProvider));
  const activeAcctId = activeAccounts[acctKindFor(effectiveImageProvider)];
  const effectiveIpp = activeProject?.images_per_plan ?? settings?.images_per_plan ?? 2;
  const effectiveWps = activeProject?.words_per_sec ?? settings?.words_per_sec ?? 2.5;
  const effectiveOutDir = activeProject?.output_dir ?? settings?.output_dir ?? "";
  const loggedInWebCount = accounts.filter((a) => a.kind === "web" && Boolean(a.enabled) && a.logged_in === 1).length;
  const watchingWebCount = accounts.filter((a) => a.kind === "web" && Boolean(a.watching_login)).length;

  function engineLabel(prov: string): string {
    if (prov === "gemini") return "Nano Banana";
    if (prov === "api") return "GPT Image (API)";
    if (prov === "mock") return "آزمایشی (Mock)";
    return "GPT Image";
  }

  if (showWelcome) {
    return <WelcomeScreen theme={theme} onToggleTheme={toggleTheme} onEnterStudio={() => enterStudioView()} />;
  }

  if (activeProjectId === null) {
    return (
      <>
        <ProjectsDashboard
          projects={projects}
          accounts={accounts}
          settings={settings}
          queue={queue}
          countdown={countdown}
          toast={toast}
          theme={theme}
          onToggleTheme={toggleTheme}
          onShowWelcome={() => setShowWelcome(true)}
          onDismissToast={() => setToast(null)}
          onSelectProject={enterProject}
          onOpenSettings={(t) => openSettingsModal(t)}
          onOpenHealth={() => setShowHealth(true)}
          onRefresh={loadCore}
          onNotify={notify}
        />
        {showHealth && (
          <HealthModal
            queue={queue}
            onClose={() => setShowHealth(false)}
            onRefresh={refreshActive}
            onNotify={notify}
          />
        )}
        {showSettings && settings && assets && (
          <SettingsModal
            project={null}
            initialTab={settingsTab}
            settings={settings}
            assets={assets}
            accounts={accounts}
            activeAccounts={activeAccounts}
            onClose={() => { setShowSettings(false); setSettingsTab(undefined); }}
            onChanged={loadCore}
            onNotify={notify}
          />
        )}
      </>
    );
  }

  return (
    <div className="shell">
      <header className="topbar">
        <div className="topbar-nav">
          <button
            className="sm ghost"
            onClick={() => {
              setActiveProjectId(null);
              setActiveEp(null);
              setStageOverride(null);
            }}
            title="بازگشت به داشبورد پروژه‌ها"
          >
            <ArrowRight size={14} /> پروژه‌ها
          </button>

          <span className="topbar-divider" />

          <div
            className="brand"
            style={{ cursor: "pointer" }}
            onClick={() => {
              setActiveEp(null);
              setStageOverride(null);
            }}
          >
            <img src="/logo.png" className="brand-logo" alt="استودیو انیمیشن" />
            <span>استودیو انیمیشن</span>
          </div>

          {projects.length > 0 && activeProject && (
            <div className="topbar-control-group">
              <div className="topbar-select-pill" title="سوییچ سریع بین پروژه‌ها">
                <select
                  value={activeProjectId}
                  onChange={(e) => enterProject(Number(e.target.value))}
                >
                  {projects.map((p) => (
                    <option key={p.id} value={p.id}>{p.name}</option>
                  ))}
                </select>
              </div>

              <div className="topbar-select-pill" title="موتور تصویرسازی این پروژه">
                <span style={{ color: "var(--accent)", display: "inline-flex", alignItems: "center" }}>
                  {effectiveImageProvider === "gemini" ? <NanoBananaIcon size={15} /> : <OpenAIIcon size={15} />}
                </span>
                <select
                  value={activeProject.image_provider || ""}
                  onChange={(e) => {
                    const val = e.target.value || null;
                    api
                      .updateProject(activeProject.id, { image_provider: val })
                      .then(() => {
                        loadCore();
                        notify(`موتور تصویرسازی پروژه روی «${val ? engineLabel(val) : "پیش‌فرض استودیو"}» تنظیم شد.`);
                      })
                      .catch((err) => notify(err.message, true));
                  }}
                >
                  <option value="">پیش‌فرض ({engineLabel(settings?.provider || "web")})</option>
                  <option value="web">GPT Image (وب)</option>
                  <option value="api">GPT Image (API)</option>
                  <option value="gemini">Nano Banana</option>
                </select>
              </div>

              <button
                type="button"
                className="topbar-dim-btn"
                onClick={() => openSettingsModal("project")}
                title={`ابعاد خروجی پروژه: \u2066${activeProject.width || 1920}×${activeProject.height || 1080}\u2069 (کلیک برای تغییر)`}
                dir="ltr"
              >
                <AspectRatioIcon
                  aspectRatio={activeProject.aspect_ratio || "16:9"}
                  width={activeProject.width}
                  height={activeProject.height}
                  size={15}
                />
                <span dir="ltr" style={{ unicodeBidi: "isolate" }}>
                  {activeProject.aspect_ratio === "custom"
                    ? `${activeProject.width || 1920}×${activeProject.height || 1080}`
                    : activeProject.aspect_ratio || "16:9"}
                </span>
              </button>
            </div>
          )}
        </div>

        <div className="topbar-actions">
          {queue && queue.state !== "idle" && (
            <span className={`pill ${queue.state}`} style={{ cursor: "pointer" }} onClick={() => setShowHealth(true)} title="مشاهده گزارش زنده صف">
              {queue.state === "running" && (
                <>
                  <Loader2 size={13} className="spin" />
                  {queue.workers && queue.workers.length > 1
                    ? `${queue.workers.length} ورکر فعال: ` +
                      queue.workers
                        .map((w) => `${w.project_name ? `${w.project_name}: ` : ""}پ${w.plan}/${w.image}${w.account ? ` (${w.account})` : ""}`)
                        .join(" · ")
                    : queue.current
                    ? `${queue.current.project_name ? `${queue.current.project_name} · ` : ""}پلان ${queue.current.plan} · تصویر ${queue.current.image}${queue.current.account ? ` (${queue.current.account})` : ""}`
                    : "در حال اجرا"}
                </>
              )}
              {queue.state === "waiting" && (
                <>
                  <Clock size={13} /> انتظار محدودیت {countdown || ""}
                </>
              )}
              {queue.state === "paused" && <>متوقف</>}
            </span>
          )}

          {queue && queue.state !== "idle" && (
            <button
              className="sm"
              onClick={() => (queue.state === "paused" ? api.resumeQueue() : api.pauseQueue()).then(refreshActive)}
            >
              {queue.state === "paused" ? <Play size={13} /> : <Pause size={13} />}
            </button>
          )}

          {settings?.ui_show_account_switcher && providerAccounts.length > 0 && (
            <select
              style={{ width: 160, padding: "6px 10px", minHeight: 36 }}
              value={activeAcctId ?? ""}
              onChange={(e) => {
                if (e.target.value) api.activateAccount(Number(e.target.value)).then(loadCore);
              }}
            >
              <option value="">اکانت خودکار</option>
              {providerAccounts.map((a) => (
                <option key={a.id} value={a.id}>
                  {a.name} {a.status === "limited" ? "(محدود)" : ""}
                </option>
              ))}
            </select>
          )}

          <button
            className={`sm ${loggedInWebCount === 0 && watchingWebCount === 0 ? "primary" : ""}`}
            onClick={() => openSettingsModal("accounts")}
            title="مدیریت اکانت‌ها و ورود با ایمیل"
          >
            {watchingWebCount > 0 ? <Loader2 size={14} className="spin" /> : <Users size={14} />}
            {watchingWebCount > 0
              ? "در انتظار ورود..."
              : loggedInWebCount > 0
              ? `اکانت‌ها (${loggedInWebCount} متصل)`
              : "اتصال اکانت ChatGPT"}
          </button>

          <button
            className="sm ghost"
            onClick={() => setShowHealth(true)}
            title="گزارش زنده و سلامت سیستم"
            aria-label="گزارش زنده و سلامت سیستم"
          >
            <Activity size={15} />
          </button>

          <button
            className="sm ghost"
            onClick={toggleTheme}
            title={theme === "dark" ? "تغییر به تم روشن" : "تغییر به تم تاریک"}
            aria-label="تغییر تم"
          >
            {theme === "dark" ? <Sun size={15} /> : <Moon size={15} />}
          </button>

          <button className="sm" onClick={() => openSettingsModal()}>
            <SettingsIcon size={15} /> تنظیمات
          </button>
        </div>
      </header>

      <div className="workspace">
        {settings?.ui_show_history && episodes.length > 0 && (
          <aside className="sidebar">
            <button
              className="primary sm"
              style={{ width: "100%", marginBottom: 12 }}
              onClick={() => setActiveEp(null)}
            >
              <Plus size={14} /> قسمت جدید
            </button>
            <div className="spread" style={{ marginBottom: 8, padding: "2px 4px" }}>
              <span className="muted" style={{ fontWeight: 600 }}>قسمت‌ها</span>
              <button className="sm ghost" style={{ minHeight: 24, padding: "0 6px", fontSize: 12 }} onClick={() => setShowEpisodes(true)}>
                مدیریت همه ({episodes.length})
              </button>
            </div>
            {episodes.map((ep) => (
              <div key={ep.id} className="row" style={{ gap: 2, flexWrap: "nowrap" }}>
                <button
                  className={`ep-item ${activeEp?.id === ep.id ? "active" : ""}`}
                  onClick={() => selectEpisode(ep.id)}
                >
                  <span className="ep-item-title">{ep.name}</span>
                  <span className="ep-item-date">
                    {ep.date_label}
                    {ep.status === "stopped"
                      ? " · متوقف"
                      : ep.status === "done"
                      ? " · تکمیل"
                      : ep.status === "running"
                      ? " · در حال اجرا"
                      : ep.status === "draft"
                      ? " · پیش‌نویس"
                      : ""}
                  </span>
                </button>
                <button
                  className="sm ghost"
                  style={{ minHeight: 30, padding: "0 6px" }}
                  onClick={() => setConfirmDelEp(ep)}
                  title="حذف از فهرست"
                >
                  <Trash2 size={13} />
                </button>
              </div>
            ))}
          </aside>
        )}

        <main className="main">
          {(!settings?.ui_show_history || episodes.length === 0) && (
            <div className="spread" style={{ padding: "0 2px" }}>
              <span className="muted">
                {episodes.length === 0 ? "هنوز قسمتی در این پروژه ساخته نشده است." : `${episodes.length} قسمت در این پروژه`}
              </span>
              <div className="row" style={{ gap: 8 }}>
                {episodes.length > 0 && (
                  <button className="sm" onClick={() => setShowEpisodes(true)}>
                    <Layers size={14} /> مدیریت قسمت‌ها ({episodes.length})
                  </button>
                )}
                {activeEp && (
                  <button className="sm primary" onClick={() => setActiveEp(null)}>
                    <Plus size={14} /> قسمت جدید
                  </button>
                )}
              </div>
            </div>
          )}

          {queue?.state === "paused" && queue.message && (
            <div className="banner warn">
              <span>{queue.message}</span>
              <div className="row" style={{ gap: 6 }}>
                {queue.blocked_account_id && (
                  <button
                    className="sm primary"
                    onClick={() =>
                      api
                        .loginAccount(queue.blocked_account_id!)
                        .then((r) => {
                          notify(r.message);
                          refreshActive();
                        })
                        .catch((e) => notify(e.message, true))
                    }
                  >
                    <ExternalLink size={13} /> باز کردن مرورگر ({queue.blocked_account_name || "اکانت"})
                  </button>
                )}
                <button className="sm" onClick={() => api.resumeQueue().then(refreshActive)}>
                  <Play size={13} /> ادامه صف
                </button>
                <button className="sm ghost" onClick={() => setShowHealth(true)}>
                  گزارش
                </button>
              </div>
            </div>
          )}

          {toast && (
            <div className={`banner ${toast.error ? "error" : ""}`}>
              <span>{toast.msg}</span>
              <button className="sm ghost" onClick={() => setToast(null)}>بستن</button>
            </div>
          )}

          <div className="stepper">
            <div
              className={`step-item ${canClickStep(1) ? "clickable" : ""} ${
                effectiveStage === 1 ? "active" : activeEp ? "done" : ""
              }`}
              onClick={() => handleStepClick(1)}
            >
              <span className="step-num">۱</span>
              <span>دکوپاژ</span>
            </div>
            <div
              className={`step-item ${canClickStep(2) ? "clickable" : ""} ${
                effectiveStage === 2
                  ? "active"
                  : activeEp && (activeEp.status !== "draft" || effectiveStage > 2)
                  ? "done"
                  : ""
              }`}
              onClick={() => handleStepClick(2)}
            >
              <span className="step-num">۲</span>
              <span>پرامپت</span>
            </div>
            <div
              className={`step-item ${canClickStep(3) ? "clickable" : ""} ${
                effectiveStage === 3
                  ? "active"
                  : activeEp && activeEp.status === "done"
                  ? "done"
                  : ""
              }`}
              onClick={() => handleStepClick(3)}
            >
              <span className="step-num">۳</span>
              <span>ساخت و گالری تصاویر</span>
            </div>
            <div
              className={`step-item ${canClickStep(4) ? "clickable" : ""} ${
                effectiveStage === 4 ? "active" : activeEp && activeEp.status === "done" ? "optional-ready" : ""
              }`}
              onClick={() => handleStepClick(4)}
            >
              <span className="step-num">۴</span>
              <span>تایم‌لاین پریمیر</span>
            </div>
            <div
              className={`step-item ${canClickStep(5) ? "clickable" : ""} ${
                effectiveStage === 5
                  ? "active"
                  : activeEp?.plans?.some((p) => (p.videos || []).some((v) => v.status === "done"))
                  ? "done"
                  : activeEp && activeEp.status === "done"
                  ? "optional-ready"
                  : ""
              }`}
              onClick={() => handleStepClick(5)}
            >
              <span className="step-num">۵</span>
              <span>ویدیو</span>
            </div>
          </div>

          {!activeEp ? (
            <div className="card">
              <div className="card-title">
                <span>شروع قسمت جدید</span>
                <div className="segmented">
                  <button className={mode === "direct" ? "active" : ""} onClick={() => setMode("direct")}>
                    دکوپاژ آماده (متن خودم)
                  </button>
                  <button className={mode === "narration" ? "active" : ""} onClick={() => setMode("narration")}>
                    نریشن خام (دکوپاژ خودکار)
                  </button>
                </div>
              </div>

              {formError && (
                <div className="banner error" style={{ marginBottom: 14 }}>
                  <span>{formError}</span>
                  <button className="sm ghost" onClick={() => setFormError(null)}>بستن</button>
                </div>
              )}

              <div className="grid-2" style={{ gridTemplateColumns: mode === "narration" ? "2fr 1fr" : "1fr" }}>
                <div className="field">
                  <label>نام قسمت</label>
                  <input
                    type="text"
                    placeholder=""
                    value={epName}
                    onChange={(e) => setEpName(e.target.value)}
                  />
                </div>
                {mode === "narration" && (
                  <div className="field">
                    <label>مدت صدای نریشن (ثانیه — اختیاری)</label>
                    <input
                      type="number"
                      min={1}
                      step="0.5"
                      placeholder=""
                      value={audioSec}
                      onChange={(e) => setAudioSec(e.target.value)}
                    />
                  </div>
                )}
              </div>

              {mode === "narration" && (
                <div className="field">
                  <label>سبک کارگردانی و تحلیل متن</label>
                  <select value={epStyle} onChange={(e) => setEpStyle(e.target.value as DirectingStyle)}>
                    <option value="smart">هوشمند و تطبیقی (تحلیل هدف نویسنده، اثرگذاری بر مخاطب و رشد از دکوپاژهای قبلی)</option>
                    <option value="balanced">متعادل و هوشمند (تحلیل زیرمتن + تضاد تصویری در صورت نیاز)</option>
                    <option value="literal">وفادار به متن (تصویر مطابق ظاهر نریشن)</option>
                    <option value="ironic">طنز و تضاد تصویری (تأکید بر کنایه و تصویر خلاف نریشن)</option>
                  </select>
                </div>
              )}

              {/* Optional Audio Narration Upload (auto-reads exact duration & carries to Premiere A1) */}
              <div className="field">
                <div className="spread" style={{ gap: 8 }}>
                  <label style={{ margin: 0 }}>فایل نریشن صوتی</label>
                  <div className="row" style={{ gap: 6 }}>
                    {epAudioFile && (
                      <span className="pill ok" style={{ gap: 6 }}>
                        <Music size={12} /> {epAudioFile.name}
                        {audioSec ? ` (${audioSec}ث)` : ""}
                        <button
                          type="button"
                          className="sm ghost"
                          style={{ minHeight: 18, padding: 0, color: "inherit" }}
                          onClick={() => setEpAudioFile(null)}
                          title="حذف فایل صوتی"
                        >
                          <X size={12} />
                        </button>
                      </span>
                    )}
                    <label
                      className="btn-link sm"
                      style={{ cursor: "pointer", whiteSpace: "nowrap" }}
                      title="انتخاب فایل صوتی نریشن (mp3, wav, m4a, aac, ogg, flac)"
                    >
                      <Music size={13} /> {epAudioFile ? "تغییر صدا" : "آپلود نریشن صوتی"}
                      <input
                        type="file"
                        accept="audio/*,.mp3,.wav,.m4a,.aac,.ogg,.flac"
                        hidden
                        onChange={async (e) => {
                          const f = e.target.files?.[0];
                          e.currentTarget.value = "";
                          if (!f) return;
                          setEpAudioFile(f);
                          const dur = await readAudioFileDuration(f);
                          if (dur) setAudioSec(String(dur));
                          if (!epName.trim()) {
                            setEpName(f.name.replace(/\.[^.]+$/, ""));
                          }
                        }}
                      />
                    </label>
                  </div>
                </div>
              </div>

              {(settings?.ui_show_images_per_plan || settings?.ui_show_output_path) && (
                <div className="grid-2">
                  {settings.ui_show_images_per_plan && (
                    <div className="field">
                      <label>تعداد تصویر هر پلان</label>
                      <select
                        value={effectiveIpp}
                        onChange={(e) => {
                          const v = Number(e.target.value);
                          if (activeProject) {
                            api.updateProject(activeProject.id, { images_per_plan: v }).then(() => loadCore());
                          } else {
                            api.putSettings({ images_per_plan: v }).then(setSettings);
                          }
                        }}
                      >
                        {[1, 2, 3, 4].map((n) => (
                          <option key={n} value={n}>{n} تصویر</option>
                        ))}
                      </select>
                    </div>
                  )}
                  {settings.ui_show_output_path && (
                    <div className="field">
                      <label>مسیر ذخیره پروژه</label>
                      <div className="row" style={{ flexWrap: "nowrap" }}>
                        <input className="mono" type="text" readOnly value={effectiveOutDir} />
                        {activeProject && (
                          <button
                            type="button"
                            className="sm"
                            disabled={pickingPath}
                            style={{ whiteSpace: "nowrap" }}
                            onClick={async () => {
                              setPickingPath(true);
                              try {
                                const res = await api.pickFolder(effectiveOutDir, `انتخاب پوشه ذخیره پروژه «${activeProject.name}»`);
                                if (!res.cancelled && res.path) {
                                  await api.updateProject(activeProject.id, { output_dir: res.path });
                                  await loadCore();
                                  notify("مسیر ذخیره پروژه تغییر کرد.");
                                }
                              } catch (e: unknown) {
                                notify((e as Error).message, true);
                              } finally {
                                setPickingPath(false);
                              }
                            }}
                          >
                            {pickingPath ? <Loader2 size={14} className="spin" /> : <FolderOpen size={14} />}
                            تغییر پوشه
                          </button>
                        )}
                        {effectiveOutDir && (
                          <button
                            type="button"
                            className="sm ghost"
                            title="باز کردن پوشه در ویندوز"
                            onClick={() => api.openPath(effectiveOutDir).catch((e) => notify(e.message, true))}
                          >
                            <ExternalLink size={14} />
                          </button>
                        )}
                      </div>
                    </div>
                  )}
                </div>
              )}

              <div className="field">
                <div className="spread" style={{ marginBottom: 6 }}>
                  <label style={{ margin: 0 }}>
                    {mode === "direct" ? "متن دکوپاژ" : "متن نریشن فارسی"}
                  </label>
                  <label
                    className="sm"
                    style={{
                      border: "1px solid var(--border)",
                      background: "var(--surface-elevated)",
                      borderRadius: 9,
                      padding: "4px 10px",
                      cursor: "pointer",
                      fontSize: 12,
                      display: "inline-flex",
                      alignItems: "center",
                      gap: 5,
                      whiteSpace: "nowrap",
                    }}
                    title="آپلود مستقیم فایل اکسل (.xlsx) یا فایل متنی (.txt)"
                  >
                    <Upload size={13} /> آپلود اکسل (.xlsx) یا متن
                    <input
                      type="file"
                      accept=".xlsx,.xlsm,.txt,.md"
                      hidden
                      onChange={(e) => {
                        handleUploadTextOrExcel(e.target.files?.[0]);
                        e.currentTarget.value = "";
                      }}
                    />
                  </label>
                </div>
                <textarea
                  rows={10}
                  placeholder=""
                  value={text}
                  onChange={(e) => setText(e.target.value)}
                />
              </div>

              <div className="spread" style={{ justifyContent: "flex-end" }}>
                <button className="primary" disabled={submitting} onClick={handleCreate}>
                  {submitting ? (
                    <>
                      <Loader2 size={15} className="spin" /> در حال پردازش...
                    </>
                  ) : mode === "narration" ? (
                    <>
                      <Sparkles size={15} /> ساخت دکوپاژ و اکسل ←
                    </>
                  ) : (
                    <>
                      <FileSpreadsheet size={15} /> ساخت فایل اکسل دکوپاژ ←
                    </>
                  )}
                </button>
              </div>
            </div>
          ) : effectiveStage === 1 || effectiveStage === 2 ? (
            <DecoupageEditor
              episode={activeEp}
              imagesPerPlan={effectiveIpp}
              projectRefs={assets?.refs || activeProject?.refs || []}
              wordsPerSec={effectiveWps}
              forcedStage={effectiveStage === 1 ? "decoupage" : "prompts"}
              freeStageTesting={freeStageTesting}
              onUpdated={(ep, startedImages) => {
                setActiveEp(ep);
                if (startedImages) {
                  setStageOverride(3);
                } else if (!freeStageTesting && ep.status !== "draft" && stageOverride === null) {
                  setStageOverride(null);
                }
                refreshActive();
              }}
              onBackToGallery={activeEp.status !== "draft" ? () => setStageOverride(3) : undefined}
              onNotify={notify}
            />
          ) : (
            <Gallery
              episode={activeEp}
              project={activeProject}
              projectRefs={assets?.refs || activeProject?.refs || []}
              queue={queue}
              countdown={countdown}
              imagesPerPlan={effectiveIpp}
              settings={settings}
              accounts={accounts}
              freeStageTesting={freeStageTesting}
              activeStage={effectiveStage}
              onChangeStage={(s) => setStageOverride(s)}
              onSettingsChange={setSettings}
              onOpenSettings={(tab) => openSettingsModal(tab)}
              onEpisodeChange={(ep) => {
                setActiveEp(ep);
                refreshActive();
              }}
              onRefresh={refreshActive}
              onNotify={notify}
            />
          )}
        </main>
      </div>

      {showEpisodes && (
        <EpisodesManager
          episodes={episodes}
          activeId={activeEp?.id}
          imagesPerPlan={effectiveIpp}
          onOpen={(ep) => setActiveEp(ep)}
          onDeleted={(id) => {
            if (activeEp?.id === id) setActiveEp(null);
          }}
          onRefresh={refreshActive}
          onClose={() => setShowEpisodes(false)}
          onNotify={notify}
        />
      )}

      {showHealth && (
        <HealthModal
          queue={queue}
          onClose={() => setShowHealth(false)}
          onRefresh={refreshActive}
          onNotify={notify}
        />
      )}

      {showSettings && settings && assets && (
        <SettingsModal
          project={activeProject}
          episodes={episodes}
          initialTab={settingsTab}
          settings={settings}
          assets={assets}
          accounts={accounts}
          activeAccounts={activeAccounts}
          onClose={() => { setShowSettings(false); setSettingsTab(undefined); }}
          onChanged={loadCore}
          onNotify={notify}
        />
      )}

      {confirmDelEp && (
        <ConfirmDeleteModal
          title={confirmDelEp.name}
          itemLabel="قسمت"
          steps={2}
          onCancel={() => setConfirmDelEp(null)}
          onConfirm={async () => {
            const targetId = confirmDelEp.id;
            setConfirmDelEp(null);
            await removeEpisode(targetId);
          }}
        />
      )}
    </div>
  );
}
