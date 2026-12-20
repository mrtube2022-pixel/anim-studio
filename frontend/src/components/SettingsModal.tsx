import { useEffect, useRef, useState } from "react";
import { Check, ChevronDown, ChevronUp, Clapperboard, ExternalLink, FolderOpen, Globe, ImagePlus, Key, Loader2, Mail, Plus, RotateCcw, Sparkles, Star, Trash2, Upload, UserPlus, Users, X } from "lucide-react";
import { Account, api, Assets, ChromeProfile, DirectingStyle, EpisodeSummary, Project, ProjectStyle, Rule, Sample, Settings, VideoAccount, VideoSitePreset } from "../api";
import { AspectRatioPicker, ChromeIcon, GeminiIcon, OpenAIIcon, VideoProviderLogo, VideoSiteLogo } from "./ProviderIcons";

interface Props {
  project: Project | null;
  episodes?: EpisodeSummary[];
  initialTab?: SettingsTab;
  settings: Settings;
  assets: Assets;
  accounts: Account[];
  activeAccounts: { api: number | null; web: number | null; gemini: number | null };
  onClose: () => void;
  onChanged: () => void;
  onNotify: (msg: string, isError?: boolean) => void;
}

export type SettingsTab = "project" | "assets" | "learning" | "rules" | "accounts" | "general" | "video";

export function SettingsModal({ project, episodes = [], initialTab, settings, assets, accounts, activeAccounts, onClose, onChanged, onNotify }: Props) {
  const [tab, setTab] = useState<SettingsTab>(initialTab ?? (project ? "project" : "accounts"));
  const [draft, setDraft] = useState<Settings>(settings);
  const [projDraft, setProjDraft] = useState<Project | null>(project);
  const [prompt, setPrompt] = useState(assets.prompt);
  const [samples, setSamples] = useState<Sample[]>([]);
  const [rules, setRules] = useState<Rule[]>([]);

  // Learning & Style Playbook state
  const [styleInfo, setStyleInfo] = useState<ProjectStyle | null>(null);
  const [playbookDraft, setPlaybookDraft] = useState("");
  const [mcpStats, setMcpStats] = useState<{ tools_count: number; approved_count: number; avg_qa_score: number | null; config?: Record<string, unknown> } | null>(null);
  const [learnMode, setLearnMode] = useState<"merge" | "replace">("merge");
  const [learningStyle, setLearningStyle] = useState(false);
  const [savingStyle, setSavingStyle] = useState(false);

  // Rich Episode Sample form state
  const [sampleTitle, setSampleTitle] = useState("");
  const [sampleNarration, setSampleNarration] = useState("");
  const [sampleDecoupage, setSampleDecoupage] = useState("");
  const [sampleNarFile, setSampleNarFile] = useState<File | null>(null);
  const [sampleDecFile, setSampleDecFile] = useState<File | null>(null);
  const [sampleImgFiles, setSampleImgFiles] = useState<File[]>([]);
  const [addingSample, setAddingSample] = useState(false);
  const [importEpId, setImportEpId] = useState("");
  const [importingEp, setImportingEp] = useState(false);
  const [zoomSampleImg, setZoomSampleImg] = useState<string | null>(null);

  // Accounts & rules forms
  const [emailInput, setEmailInput] = useState("");
  const [connectingKey, setConnectingKey] = useState<string | null>(null);
  const [showApiKind, setShowApiKind] = useState<null | "api" | "gemini">(null);
  const [acctName, setAcctName] = useState("");
  const [acctKey, setAcctKey] = useState("");
  const [accountsOpen, setAccountsOpen] = useState(true);
  const [confirmDelAcctId, setConfirmDelAcctId] = useState<number | null>(null);
  const [chromeProfiles, setChromeProfiles] = useState<ChromeProfile[]>([]);
  const [chromeOpen, setChromeOpen] = useState(true);
  const [testingAll, setTestingAll] = useState(false);
  const [busyLoginId, setBusyLoginId] = useState<number | null>(null);
  const [busyTestId, setBusyTestId] = useState<number | null>(null);
  const [modalNotice, setModalNotice] = useState<{ msg: string; error?: boolean; ok?: boolean } | null>(null);
  const prevWatchingRef = useRef<Set<number>>(new Set());
  const [pickingProjectFolder, setPickingProjectFolder] = useState(false);
  const [pickingDefaultFolder, setPickingDefaultFolder] = useState(false);
  const [uploadingCover, setUploadingCover] = useState(false);
  const [ruleType, setRuleType] = useState<"do" | "dont">("dont");
  const [ruleScope, setRuleScope] = useState<"both" | "decoupage" | "image">("both");
  const [ruleText, setRuleText] = useState("");

  // Stage 5 Video Settings (kept in dedicated "video" tab, key never in draft)
  const [videoApiKeyInput, setVideoApiKeyInput] = useState("");
  const [videoDurDraft, setVideoDurDraft] = useState(String(settings.video_duration_sec ?? 5));
  const [savingVideoKey, setSavingVideoKey] = useState(false);
  const [videoApiOpen, setVideoApiOpen] = useState(true);
  const [videoSitesOpen, setVideoSitesOpen] = useState(true);
  const [videoAccountsOpen, setVideoAccountsOpen] = useState(true);
  const [videoAccounts, setVideoAccounts] = useState<VideoAccount[]>([]);
  const [activeVideoAcctId, setActiveVideoAcctId] = useState<number | null>(null);
  const [newVideoAcctName, setNewVideoAcctName] = useState("");
  const [newVideoAcctEmail, setNewVideoAcctEmail] = useState("");
  const [newVideoAcctSite, setNewVideoAcctSite] = useState("flow");
  const [addingVideoAcct, setAddingVideoAcct] = useState(false);
  const [loggingVideoAcctId, setLoggingVideoAcctId] = useState<number | null>(null);
  const [newSiteName, setNewSiteName] = useState("");
  const [newSiteUrl, setNewSiteUrl] = useState("");
  const [openingSiteId, setOpeningSiteId] = useState<string | null>(null);

  useEffect(() => {
    if (initialTab) setTab(initialTab);
  }, [initialTab]);

  useEffect(() => {
    setDraft(settings);
    setVideoDurDraft(String(settings.video_duration_sec ?? 5));
  }, [settings]);

  const dirtyProjFieldsRef = useRef<Set<string>>(new Set());
  const prevProjectIdRef = useRef<number | null>(project?.id ?? null);

  useEffect(() => {
    if (!project || prevProjectIdRef.current !== project.id) {
      dirtyProjFieldsRef.current.clear();
      prevProjectIdRef.current = project?.id ?? null;
      setProjDraft(project);
      return;
    }
    setProjDraft((prev) => {
      if (!prev || prev.id !== project.id) return project;
      const dirty = dirtyProjFieldsRef.current;
      if (dirty.size === 0) return project;
      const next: Project = { ...project };
      if (dirty.has("name")) next.name = prev.name;
      if (dirty.has("description")) next.description = prev.description;
      if (dirty.has("english_slug")) next.english_slug = prev.english_slug;
      return next;
    });
  }, [project]);

  useEffect(() => {
    setPrompt(assets.prompt);
  }, [assets.prompt]);

  useEffect(() => {
    api.listChromeProfiles().then((r) => setChromeProfiles(r.profiles || [])).catch(() => {});
    api
      .getVideoAccounts()
      .then((r) => {
        setVideoAccounts(r.accounts || []);
        setActiveVideoAcctId(r.active_id ?? null);
      })
      .catch(() => {});
  }, []);

  async function reloadVideoAccounts() {
    try {
      const r = await api.getVideoAccounts();
      setVideoAccounts(r.accounts || []);
      setActiveVideoAcctId(r.active_id ?? null);
    } catch {
      /* ignore */
    }
  }

  async function handleAddVideoAccount() {
    const nm = newVideoAcctName.trim();
    if (!nm) {
      onNotify("نام اکانت ویدیو را وارد کنید.", true);
      return;
    }
    setAddingVideoAcct(true);
    try {
      const created = await api.createVideoAccount({
        name: nm,
        email: newVideoAcctEmail.trim() || undefined,
        site_id: newVideoAcctSite || undefined,
      });
      setNewVideoAcctName("");
      setNewVideoAcctEmail("");
      await reloadVideoAccounts();
      onChanged();
      onNotify(`اکانت ویدیو «${created.name}» ساخته شد. حالا می‌توانید ورود دستی را بزنید.`);
    } catch (e: unknown) {
      onNotify((e as Error).message, true);
    } finally {
      setAddingVideoAcct(false);
    }
  }

  async function handleLoginVideoAccount(va: VideoAccount, siteId?: string) {
    setLoggingVideoAcctId(va.id);
    try {
      const res = await api.loginVideoAccount(va.id, { site_id: siteId || va.site_id || draft.video_active_site_id || "flow" });
      await reloadVideoAccounts();
      onNotify(res.message);
    } catch (e: unknown) {
      onNotify((e as Error).message, true);
    } finally {
      setLoggingVideoAcctId(null);
    }
  }

  useEffect(() => {
    if (!project) return;
    api.getSamples(project.id).then(setSamples).catch(() => {});
    api.getRules(project.id).then(setRules).catch(() => {});
    api
      .getProjectStyle(project.id)
      .then((st) => {
        setStyleInfo(st);
        setPlaybookDraft(st.style_playbook || "");
      })
      .catch(() => {});
    Promise.all([api.getMcpConfig(), api.getProjectAgentMemory(project.id)])
      .then(([cfg, mem]) => {
        setMcpStats({
          tools_count: cfg.tools_count || 10,
          approved_count: Number(mem.approved_count || 0),
          avg_qa_score: typeof mem.avg_qa_score === "number" ? mem.avg_qa_score : null,
          config: cfg.config,
        });
      })
      .catch(() => {});
  }, [project]);

  async function savePatch(patch: Partial<Settings> & { clear_video_api_key?: boolean }) {
    const next = { ...draft, ...patch };
    setDraft(next);
    try {
      const updated = await api.putSettings(patch);
      setDraft(updated);
      onChanged();
    } catch (e: unknown) {
      onNotify((e as Error).message, true);
    }
  }

  async function saveVideoApiKey() {
    const clean = videoApiKeyInput.trim();
    if (!clean) return;
    setSavingVideoKey(true);
    try {
      const updated = await api.putSettings({ video_api_key: clean });
      setDraft(updated);
      setVideoApiKeyInput("");
      onChanged();
      onNotify("کلید Video API با موفقیت ذخیره شد.");
    } catch (e: unknown) {
      onNotify((e as Error).message, true);
    } finally {
      setSavingVideoKey(false);
    }
  }

  async function clearVideoApiKey() {
    setSavingVideoKey(true);
    try {
      const updated = await api.putSettings({ clear_video_api_key: true });
      setDraft(updated);
      setVideoApiKeyInput("");
      onChanged();
      onNotify("کلید اختصاصی Video API پاک شد.");
    } catch (e: unknown) {
      onNotify((e as Error).message, true);
    } finally {
      setSavingVideoKey(false);
    }
  }

  async function addCustomVideoSite() {
    const name = newSiteName.trim();
    const url = newSiteUrl.trim();
    if (!name || !url) {
      onNotify("نام و آدرس سایت را وارد کنید.", true);
      return;
    }
    const existing = draft.video_web_sites || [];
    const id = `custom_${Date.now().toString(36)}`;
    const nextSites: VideoSitePreset[] = [...existing, { id, name, url, builtin: false }];
    try {
      const updated = await api.putSettings({
        video_web_sites: nextSites,
        video_active_site_id: id,
      });
      setDraft(updated);
      setNewSiteName("");
      setNewSiteUrl("");
      onChanged();
      onNotify(`سایت «${name}» به فهرست سایت‌های ویدیو اضافه شد.`);
    } catch (e: unknown) {
      onNotify((e as Error).message, true);
    }
  }

  async function removeCustomVideoSite(siteId: string) {
    const existing = draft.video_web_sites || [];
    const nextSites = existing.filter((s) => s.id !== siteId);
    const patch: Partial<Settings> = { video_web_sites: nextSites };
    if (draft.video_active_site_id === siteId) {
      patch.video_active_site_id = nextSites[0]?.id || "flow";
    }
    await savePatch(patch);
  }

  async function saveProjectPatch(patch: Partial<Project>, notifySaved = false) {
    if (!projDraft) return;
    const next = { ...projDraft, ...patch };
    setProjDraft(next);
    try {
      const updated = await api.updateProject(projDraft.id, patch);
      const dirty = dirtyProjFieldsRef.current;
      for (const key of Object.keys(patch)) {
        dirty.delete(key);
      }
      if ("name" in patch && !("english_slug" in patch) && !dirty.has("english_slug")) {
        dirty.delete("english_slug");
      }
      setProjDraft((prev) => {
        if (!prev || prev.id !== updated.id) return updated;
        if (dirty.size === 0) return updated;
        const merged: Project = { ...updated };
        if (dirty.has("name")) merged.name = prev.name;
        if (dirty.has("description")) merged.description = prev.description;
        if (dirty.has("english_slug")) merged.english_slug = prev.english_slug;
        return merged;
      });
      onChanged();
      if (notifySaved) onNotify("تنظیمات پروژه ذخیره شد.");
    } catch (e: unknown) {
      onNotify((e as Error).message, true);
    }
  }

  async function saveProjectIdentity() {
    if (!projDraft) return;
    const patch: Partial<Project> = {
      name: projDraft.name,
      description: projDraft.description,
    };
    if (dirtyProjFieldsRef.current.has("english_slug")) {
      patch.english_slug = projDraft.english_slug;
    }
    await saveProjectPatch(patch, true);
  }

  function toggleAllowedAccount(aid: number) {
    if (!projDraft) return;
    const cur = projDraft.allowed_accounts || [];
    const next = cur.includes(aid) ? cur.filter((id) => id !== aid) : [...cur, aid];
    saveProjectPatch({ allowed_accounts: next });
  }

  async function browseProjectFolder() {
    if (!projDraft) return;
    setPickingProjectFolder(true);
    try {
      const res = await api.pickFolder(projDraft.output_dir, `انتخاب پوشه ذخیره پروژه «${projDraft.name}»`);
      if (!res.cancelled && res.path) {
        await saveProjectPatch({ output_dir: res.path }, true);
      }
    } catch (e: unknown) {
      onNotify((e as Error).message, true);
    } finally {
      setPickingProjectFolder(false);
    }
  }

  async function browseDefaultFolder() {
    setPickingDefaultFolder(true);
    try {
      const res = await api.pickFolder(draft.output_dir, "انتخاب مسیر پیش‌فرض خروجی استودیو");
      if (!res.cancelled && res.path) {
        await savePatch({ output_dir: res.path });
        onNotify("مسیر پوشه پایه خروجی ذخیره شد.");
      }
    } catch (e: unknown) {
      onNotify((e as Error).message, true);
    } finally {
      setPickingDefaultFolder(false);
    }
  }

  async function savePrompt() {
    if (!project) return;
    try {
      await api.putPrompt(prompt, project.id);
      onChanged();
      onNotify("پرامپت ثابت پروژه ذخیره شد.");
    } catch (e: unknown) {
      onNotify((e as Error).message, true);
    }
  }

  async function replaceRef(slot: number, file?: File | null) {
    if (!file || !project) return;
    try {
      await api.uploadRef(slot, file, project.id);
      onChanged();
      onNotify(`تصویر رفرنس ${slot} جایگزین شد.`);
    } catch (e: unknown) {
      onNotify((e as Error).message, true);
    }
  }

  async function removeRef(slot: number) {
    if (!project) return;
    try {
      await api.deleteRef(slot, project.id);
      onChanged();
      onNotify(`تصویر رفرنس ${slot} حذف شد.`);
    } catch (e: unknown) {
      onNotify((e as Error).message, true);
    }
  }

  async function handleUploadFont(file?: File | null) {
    if (!file) return;
    try {
      const r = await api.uploadFont(file);
      onChanged();
      onNotify(`فونت ${r.name} نصب شد.`);
    } catch (e: unknown) {
      onNotify((e as Error).message, true);
    }
  }

  async function reloadLearning() {
    if (!project) return;
    const [sm, st] = await Promise.all([api.getSamples(project.id), api.getProjectStyle(project.id)]);
    setSamples(sm);
    setStyleInfo(st);
    setPlaybookDraft(st.style_playbook || "");
    onChanged();
  }

  async function saveRichSample() {
    if (!project) return;
    setAddingSample(true);
    try {
      await api.addSample({
        projectId: project.id,
        title: sampleTitle.trim() || "نمونه قسمت",
        narrationText: sampleNarration,
        decoupageText: sampleDecoupage,
        narrationFile: sampleNarFile,
        decoupageFile: sampleDecFile,
        images: sampleImgFiles,
      });
      setSampleTitle("");
      setSampleNarration("");
      setSampleDecoupage("");
      setSampleNarFile(null);
      setSampleDecFile(null);
      setSampleImgFiles([]);
      await reloadLearning();
      onNotify("نمونه قسمت (متن، دکوپاژ و تصاویر) ذخیره شد.");
    } catch (e: unknown) {
      onNotify((e as Error).message, true);
    } finally {
      setAddingSample(false);
    }
  }

  async function importEpisodeAsSample() {
    if (!project || !importEpId) return;
    setImportingEp(true);
    try {
      await api.importSampleFromEpisode(Number(importEpId));
      setImportEpId("");
      await reloadLearning();
      onNotify("قسمت انتخاب‌شده همراه با متن، دکوپاژ و تصاویر به نمونه‌ها اضافه شد.");
    } catch (e: unknown) {
      onNotify((e as Error).message, true);
    } finally {
      setImportingEp(false);
    }
  }

  async function togglePlaybookEnabled(enabled: boolean) {
    if (!project) return;
    try {
      const st = await api.updateProjectStyle(project.id, { style_playbook_enabled: enabled });
      setStyleInfo(st);
      onChanged();
      onNotify(enabled ? "اعمال کتابچه سبک و نمونه‌ها در دکوپاژ فعال شد." : "یادگیری/کتابچه سبک برای دکوپاژهای جدید موقتاً غیرفعال شد.");
    } catch (e: unknown) {
      onNotify((e as Error).message, true);
    }
  }

  async function savePlaybookText() {
    if (!project) return;
    setSavingStyle(true);
    try {
      const st = await api.updateProjectStyle(project.id, { style_playbook: playbookDraft });
      setStyleInfo(st);
      onChanged();
      onNotify("کتابچه سبک کارگردانی ذخیره شد.");
    } catch (e: unknown) {
      onNotify((e as Error).message, true);
    } finally {
      setSavingStyle(false);
    }
  }

  async function runLearnStyle() {
    if (!project) return;
    setLearningStyle(true);
    try {
      const res = await api.learnProjectStyle(project.id, learnMode);
      setStyleInfo(res);
      setPlaybookDraft(res.style_playbook || "");
      onChanged();
      onNotify(
        res.fallback_text_only
          ? `کتابچه سبک از روی ${res.samples_used} نمونه متنی استخراج شد (بدون آپلود تصویر).`
          : `کتابچه سبک از ${res.samples_used} نمونه و ${res.images_used ?? 0} تصویر تحلیل و یادگیری شد ✦`
      );
    } catch (e: unknown) {
      onNotify((e as Error).message, true);
    } finally {
      setLearningStyle(false);
    }
  }

  useEffect(() => {
    const watchingIds = new Set(accounts.filter((a) => Boolean(a.watching_login)).map((a) => a.id));
    for (const prevId of prevWatchingRef.current) {
      if (!watchingIds.has(prevId)) {
        const doneAcct = accounts.find((a) => a.id === prevId && a.logged_in === 1);
        if (doneAcct) {
          const label = doneAcct.email || doneAcct.name;
          const msg = `اکانت «${label}» با موفقیت متصل شد و نشست آن به‌صورت دائمی ذخیره گردید ✓`;
          setModalNotice({ msg, ok: true });
          onNotify(msg);
        }
      }
    }
    prevWatchingRef.current = watchingIds;
  }, [accounts, onNotify]);

  function notifyModal(msg: string, opts?: { error?: boolean; ok?: boolean }) {
    setModalNotice({ msg, error: opts?.error, ok: opts?.ok });
    onNotify(msg, opts?.error);
  }

  async function connectWebEmail(emailOrName: string, explicitEmail?: string, source?: string) {
    const clean = emailOrName.trim();
    if (!clean) {
      notifyModal("لطفاً ایمیل یا نام اکانت را وارد کنید.", { error: true });
      return;
    }
    const em = (explicitEmail ?? (clean.includes("@") ? clean : "")).trim();
    const busyKey = em || clean;
    setConnectingKey(busyKey);
    try {
      const r = await api.webConnectAccount({ name: clean, email: em || undefined, source });
      if (!explicitEmail) setEmailInput("");
      onChanged();
      notifyModal(r.message, { ok: true });
    } catch (e: unknown) {
      notifyModal((e as Error).message, { error: true });
    } finally {
      setConnectingKey(null);
    }
  }

  async function addApiAccount(kind: "api" | "gemini") {
    if (!acctKey.trim()) {
      notifyModal(kind === "gemini" ? "کلید Gemini API را وارد کنید." : "کلید OpenAI API را وارد کنید.", { error: true });
      return;
    }
    try {
      await api.addAccount({
        kind,
        name: acctName.trim() || (kind === "gemini" ? "Gemini API" : "اکانت API"),
        api_key: acctKey.trim(),
      });
      setAcctName("");
      setAcctKey("");
      setShowApiKind(null);
      onChanged();
      notifyModal(kind === "gemini" ? "اکانت Gemini API اضافه شد." : "اکانت OpenAI API اضافه شد.", { ok: true });
    } catch (e: unknown) {
      notifyModal((e as Error).message, { error: true });
    }
  }

  async function addRule() {
    if (!ruleText.trim() || !project) return;
    try {
      await api.addRule({ type: ruleType, scope: ruleScope, text: ruleText, project_id: project.id });
      setRuleText("");
      setRules(await api.getRules(project.id));
      onNotify("قانون جدید ثبت شد.");
    } catch (e: unknown) {
      onNotify((e as Error).message, true);
    }
  }

  const Toggle = ({ label, desc, k }: { label: string; desc?: string; k: keyof Settings }) => (
    <div className="toggle-row">
      <div>
        <div style={{ fontWeight: 500 }}>{label}</div>
        {desc && <div className="muted">{desc}</div>}
      </div>
      <label className="switch">
        <input type="checkbox" checked={Boolean(draft[k])} onChange={(e) => savePatch({ [k]: e.target.checked })} />
        <span className="slider" />
      </label>
    </div>
  );

  return (
    <div className="backdrop" onClick={onClose}>
      <div className="modal" onClick={(e) => e.stopPropagation()}>
        <div className="modal-head">
          <div className="row" style={{ flexWrap: "wrap" }}>
            <strong>{project ? `تنظیمات (${project.name})` : "تنظیمات سراسری استودیو"}</strong>
            <div className="segmented">
              {project && (
                <>
                  <button className={tab === "project" ? "active" : ""} onClick={() => setTab("project")}>این پروژه</button>
                  <button className={tab === "assets" ? "active" : ""} onClick={() => setTab("assets")}>پرامپت و رفرنس</button>
                  <button className={tab === "learning" ? "active" : ""} onClick={() => setTab("learning")}>یادگیری و نمونه‌ها ({samples.length})</button>
                  <button className={tab === "rules" ? "active" : ""} onClick={() => setTab("rules")}>باید/نباید ({rules.length})</button>
                </>
              )}
              <button className={tab === "accounts" ? "active" : ""} onClick={() => setTab("accounts")}>اکانت‌ها ({accounts.length})</button>
              <button className={tab === "video" ? "active" : ""} onClick={() => setTab("video")}>ویدیو (مرحله ۵)</button>
              <button className={tab === "general" ? "active" : ""} onClick={() => setTab("general")}>سراسری و مرورگر</button>
            </div>
          </div>
          <button className="sm ghost" onClick={onClose}><X size={16} /></button>
        </div>

        <div className="modal-body">
          {modalNotice && (
            <div
              className={`banner ${modalNotice.error ? "error" : ""}`}
              style={{
                marginBottom: 14,
                ...(modalNotice.ok
                  ? {
                      borderColor: "var(--ok-border)",
                      background: "var(--ok-soft)",
                      color: "var(--ok)",
                    }
                  : {}),
              }}
            >
              <span>{modalNotice.msg}</span>
              <button className="sm ghost" onClick={() => setModalNotice(null)}>بستن</button>
            </div>
          )}
          {tab === "project" && projDraft && (
            <>
              <div className="banner" style={{ marginBottom: 14 }}>
                <span>این تنظیمات فقط مخصوص پروژه <strong>«{projDraft.name}»</strong> است و با سایر پروژه‌ها تداخل ندارد.</span>
              </div>

              <div className="grid-2">
                <div className="field">
                  <label>نام پروژه</label>
                  <div className="row" style={{ flexWrap: "nowrap" }}>
                    <input
                      type="text"
                      value={projDraft.name}
                      onChange={(e) => {
                        dirtyProjFieldsRef.current.add("name");
                        setProjDraft({ ...projDraft, name: e.target.value });
                      }}
                      onKeyDown={(e) => {
                        if (e.key === "Enter") {
                          e.preventDefault();
                          saveProjectIdentity();
                        }
                      }}
                    />
                    <button className="sm" onClick={saveProjectIdentity}>
                      <Check size={14} /> ذخیره
                    </button>
                  </div>
                </div>
                <div className="field">
                  <label>توضیح پروژه</label>
                  <div className="row" style={{ flexWrap: "nowrap" }}>
                    <input
                      type="text"
                      value={projDraft.description}
                      onChange={(e) => {
                        dirtyProjFieldsRef.current.add("description");
                        setProjDraft({ ...projDraft, description: e.target.value });
                      }}
                      onKeyDown={(e) => {
                        if (e.key === "Enter") {
                          e.preventDefault();
                          saveProjectIdentity();
                        }
                      }}
                    />
                    <button className="sm" onClick={saveProjectIdentity}>
                      <Check size={14} /> ذخیره
                    </button>
                  </div>
                </div>
              </div>

              <div className="field" style={{ marginBottom: 14 }}>
                <label>نام انگلیسی پروژه (برای نام‌گذاری فایل‌های رفرنس و منشن <code className="mono">@</code> در ChatGPT)</label>
                <div className="row" style={{ flexWrap: "nowrap" }}>
                  <input
                    className="mono"
                    type="text"
                    dir="ltr"
                    value={projDraft.english_slug || ""}
                    placeholder="مثلاً: history_channel"
                    onChange={(e) => {
                      dirtyProjFieldsRef.current.add("english_slug");
                      setProjDraft({ ...projDraft, english_slug: e.target.value });
                    }}
                    onKeyDown={(e) => {
                      if (e.key === "Enter") {
                        e.preventDefault();
                        saveProjectIdentity();
                      }
                    }}
                  />
                  <button className="sm" onClick={saveProjectIdentity}>
                    <Check size={14} /> ذخیره
                  </button>
                </div>
              </div>

              <div className="field" style={{ marginBottom: 14 }}>
                <label>
                  ابعاد و نسبت تصویر پروژه (
                  <span dir="ltr" style={{ unicodeBidi: "isolate" }}>
                    {projDraft.width || 1920}×{projDraft.height || 1080}
                  </span>
                  )
                </label>
                <AspectRatioPicker
                  aspectRatio={projDraft.aspect_ratio || "16:9"}
                  width={projDraft.width || 1920}
                  height={projDraft.height || 1080}
                  onChange={(next) => {
                    setProjDraft({ ...projDraft, aspect_ratio: next.aspect_ratio, width: next.width, height: next.height });
                  }}
                  onCommit={(next) => {
                    saveProjectPatch(
                      { aspect_ratio: next.aspect_ratio, width: next.width, height: next.height },
                      true
                    );
                  }}
                />
                <div className="muted" style={{ fontSize: 12, marginTop: 4 }}>
                  تغییر ابعاد حین پروژه روی تصاویر جدید، پیش‌نمایش گالری و ابعاد سکانس پریمیر اعمال می‌شود و تصاویر قبلی دست‌نخورده می‌مانند.
                </div>
              </div>

              <div className="field" style={{ marginBottom: 14 }}>
                <label>تصویر کاور پروژه (نسبت ۱۶:۹ — نمایش در داشبورد پروژه‌ها)</label>
                <div className="row" style={{ gap: 12 }}>
                  <div
                    style={{
                      width: 144,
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
                    {projDraft.cover_url ? (
                      <img src={projDraft.cover_url} alt="کاور پروژه" style={{ width: "100%", height: "100%", objectFit: "cover" }} />
                    ) : (
                      <span className="muted" style={{ fontSize: 11.5 }}>پیش‌فرض</span>
                    )}
                  </div>
                  <label className="sm btn-link" style={{ cursor: uploadingCover ? "wait" : "pointer" }}>
                    {uploadingCover ? <Loader2 size={14} className="spin" /> : <ImagePlus size={14} />}
                    {projDraft.cover_source === "custom" ? "تغییر کاور" : "انتخاب کاور"}
                    <input
                      type="file"
                      accept="image/*"
                      hidden
                      disabled={uploadingCover}
                      onChange={async (e) => {
                        const f = e.target.files?.[0];
                        e.currentTarget.value = "";
                        if (!f) return;
                        setUploadingCover(true);
                        try {
                          const updated = await api.uploadProjectCover(projDraft.id, f);
                          setProjDraft(updated);
                          onChanged();
                          onNotify("کاور پروژه به‌روزرسانی شد.");
                        } catch (err: unknown) {
                          onNotify((err as Error).message, true);
                        } finally {
                          setUploadingCover(false);
                        }
                      }}
                    />
                  </label>
                  {projDraft.cover_source === "custom" && (
                    <button
                      type="button"
                      className="sm ghost"
                      disabled={uploadingCover}
                      style={{ color: "var(--bad)" }}
                      onClick={async () => {
                        setUploadingCover(true);
                        try {
                          const updated = await api.deleteProjectCover(projDraft.id);
                          setProjDraft(updated);
                          onChanged();
                          onNotify("کاور سفارشی پروژه حذف شد.");
                        } catch (err: unknown) {
                          onNotify((err as Error).message, true);
                        } finally {
                          setUploadingCover(false);
                        }
                      }}
                    >
                      <Trash2 size={14} /> حذف کاور
                    </button>
                  )}
                </div>
              </div>

              <div className="field">
                <label>مسیر پوشه خروجی این پروژه</label>
                <div className="row" style={{ flexWrap: "nowrap" }}>
                  <input
                    className="mono"
                    type="text"
                    value={projDraft.output_dir}
                    onChange={(e) => setProjDraft({ ...projDraft, output_dir: e.target.value })}
                  />
                  <button type="button" className="sm" disabled={pickingProjectFolder} onClick={browseProjectFolder} style={{ whiteSpace: "nowrap" }}>
                    {pickingProjectFolder ? <Loader2 size={14} className="spin" /> : <FolderOpen size={14} />}
                    انتخاب پوشه
                  </button>
                  <button
                    type="button"
                    className="sm"
                    title="باز کردن پوشه در ویندوز"
                    onClick={() => api.openPath(projDraft.output_dir).catch((e) => onNotify(e.message, true))}
                    style={{ whiteSpace: "nowrap" }}
                  >
                    <ExternalLink size={14} /> باز کردن
                  </button>
                  <button className="sm primary" onClick={() => saveProjectPatch({ output_dir: projDraft.output_dir }, true)}>
                    <Check size={14} /> ذخیره
                  </button>
                </div>
                <div className="muted" style={{ fontSize: 12, marginTop: 4 }}>
                  تغییر مسیر فقط برای قسمت‌های جدید اعمال می‌شود و فایل‌های قسمت‌های قبلی دست‌نخورده می‌مانند.
                </div>
              </div>

              <div className="grid-2">
                <div className="field">
                  <label>تعداد تصویر هر پلان در این پروژه (۱ تا ۴)</label>
                  <select
                    value={projDraft.images_per_plan}
                    onChange={(e) => saveProjectPatch({ images_per_plan: Number(e.target.value) })}
                  >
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
                    value={projDraft.words_per_sec}
                    onChange={(e) => saveProjectPatch({ words_per_sec: Number(e.target.value) || 2.5 })}
                  />
                </div>
              </div>

              <div className="grid-2" style={{ marginTop: 12 }}>
                <div className="field">
                  <label>موتور تصویرسازی این پروژه</label>
                  <select
                    value={projDraft.image_provider || ""}
                    onChange={(e) => saveProjectPatch({ image_provider: e.target.value || null }, true)}
                  >
                    <option value="">پیش‌فرض استودیو</option>
                    <option value="web">وب ChatGPT</option>
                    <option value="api">OpenAI API</option>
                    <option value="gemini">Gemini API (Nano Banana)</option>
                  </select>
                </div>
                <div className="field">
                  <label>موتور دکوپاژ و یادگیری</label>
                  <select
                    value={projDraft.text_provider || ""}
                    onChange={(e) => saveProjectPatch({ text_provider: e.target.value || null }, true)}
                  >
                    <option value="">پیش‌فرض استودیو</option>
                    <option value="web">وب ChatGPT</option>
                    <option value="api">OpenAI API</option>
                    <option value="gemini">Gemini API (Gemini 4)</option>
                  </select>
                </div>
              </div>

              <div className="field" style={{ marginTop: 12 }}>
                <label>سبک کارگردانی دکوپاژ خودکار</label>
                <select
                  value={projDraft.directing_style || "balanced"}
                  onChange={(e) => saveProjectPatch({ directing_style: e.target.value as DirectingStyle })}
                >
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
                      {projDraft.aspect_ratio === "custom"
                        ? `${projDraft.width || 1920}×${projDraft.height || 1080}`
                        : projDraft.aspect_ratio || "16:9"}
                    </span>
                    )
                  </div>
                  <div className="muted">خروجی تصاویر جدید این پروژه را به نسبت دقیق انتخاب‌شده استاندارد می‌کند.</div>
                </div>
                <label className="switch">
                  <input
                    type="checkbox"
                    checked={Boolean(projDraft.crop_16_9)}
                    onChange={(e) => saveProjectPatch({ crop_16_9: e.target.checked })}
                  />
                  <span className="slider" />
                </label>
              </div>

              <div className="field" style={{ marginTop: 14 }}>
                <label>اکانت‌های مجاز برای این پروژه (بدون انتخاب = همه اکانت‌های فعال)</label>
                {accounts.length === 0 ? (
                  <div className="muted">هنوز اکانتی ثبت نشده است.</div>
                ) : (
                  <div className="account-chips">
                    {accounts.map((a) => {
                      const selected = (projDraft.allowed_accounts || []).includes(a.id);
                      return (
                        <button
                          key={a.id}
                          type="button"
                          className={`sm ${selected ? "primary" : ""}`}
                          onClick={() => toggleAllowedAccount(a.id)}
                        >
                          {selected && <Check size={13} />}
                          {a.name} ({a.kind === "web" ? "وب" : a.kind === "gemini" ? "Gemini" : "API"})
                        </button>
                      );
                    })}
                  </div>
                )}
              </div>
            </>
          )}

          {tab === "general" && (
            <>
              <div className="grid-2">
                <div className="field">
                  <label>موتور پیش‌فرض اتصال</label>
                  <select
                    value={draft.provider}
                    onChange={(e) => savePatch({ provider: e.target.value as Settings["provider"] })}
                  >
                    <option value="web">وب ChatGPT (مرورگر)</option>
                    <option value="gemini">Gemini API (Nano Banana / Gemini 4)</option>
                    <option value="api">OpenAI API</option>
                    <option value="mock">حالت آزمایشی آفلاین (Mock)</option>
                  </select>
                </div>

                <div className="field">
                  <label>تعداد تصویر برای هر پلان (۱ تا ۴)</label>
                  <select
                    value={draft.images_per_plan}
                    onChange={(e) => savePatch({ images_per_plan: Number(e.target.value) })}
                  >
                    {[1, 2, 3, 4].map((n) => (
                      <option key={n} value={n}>{n} تصویر</option>
                    ))}
                  </select>
                </div>

                <div className="field">
                  <label>تقویم نام‌گذاری پوشه‌ها</label>
                  <select
                    value={draft.date_calendar}
                    onChange={(e) => savePatch({ date_calendar: e.target.value as "jalali" | "gregorian" })}
                  >
                    <option value="jalali">شمسی (مثلاً 1405-09-21)</option>
                    <option value="gregorian">میلادی (مثلاً 2026-12-12)</option>
                  </select>
                </div>

                <div className="field">
                  <label>فونت رابط کاربری</label>
                  <div className="row" style={{ flexWrap: "nowrap" }}>
                    <select
                      value={draft.font}
                      onChange={(e) => savePatch({ font: e.target.value as Settings["font"] })}
                    >
                      <option value="Yekan Bakh">یکان بخ (Yekan Bakh) + Montserrat</option>
                      <option value="Vazirmatn">وزیرمتن (Vazirmatn) + Montserrat</option>
                    </select>
                    <label className="sm" style={{ border: "1px solid var(--border)", borderRadius: 8, padding: "7px 10px", cursor: "pointer", whiteSpace: "nowrap", fontSize: 12.5 }}>
                      <Upload size={13} style={{ verticalAlign: "middle" }} /> فونت
                      <input type="file" accept=".woff2,.woff,.ttf,.otf" hidden onChange={(e) => handleUploadFont(e.target.files?.[0])} />
                    </label>
                  </div>
                </div>
              </div>

              <div className="field">
                <label>مسیر پوشه پایه خروجی</label>
                <div className="row" style={{ flexWrap: "nowrap" }}>
                  <input
                    className="mono"
                    type="text"
                    value={draft.output_dir}
                    onChange={(e) => setDraft({ ...draft, output_dir: e.target.value })}
                  />
                  <button type="button" className="sm" disabled={pickingDefaultFolder} onClick={browseDefaultFolder} style={{ whiteSpace: "nowrap" }}>
                    {pickingDefaultFolder ? <Loader2 size={14} className="spin" /> : <FolderOpen size={14} />}
                    انتخاب پوشه
                  </button>
                  <button
                    type="button"
                    className="sm"
                    title="باز کردن پوشه در ویندوز"
                    onClick={() => api.openPath(draft.output_dir).catch((e) => onNotify(e.message, true))}
                  >
                    <ExternalLink size={14} />
                  </button>
                  <button className="sm" onClick={() => savePatch({ output_dir: draft.output_dir })}>
                    <Check size={14} /> ذخیره
                  </button>
                </div>
              </div>

              <div className="grid-2">
                <div className="field">
                  <label>تعداد تلاش مجدد هنگام خطا (Retry)</label>
                  <input
                    type="number"
                    min={0}
                    max={6}
                    value={draft.retry_count}
                    onChange={(e) => savePatch({ retry_count: Number(e.target.value) })}
                  />
                </div>
                <div className="field">
                  <label>زمان انتظار پیش‌فرض محدودیت (دقیقه)</label>
                  <input
                    type="number"
                    min={1}
                    max={360}
                    value={draft.cooldown_minutes}
                    onChange={(e) => savePatch({ cooldown_minutes: Number(e.target.value) })}
                  />
                </div>
              </div>

              <div className="grid-2">
                <div className="field">
                  <label>سرعت تقریبی نریشن (کلمه در ثانیه)</label>
                  <input
                    type="number"
                    min={0.5}
                    max={10}
                    step="0.1"
                    value={draft.words_per_sec ?? 2.5}
                    onChange={(e) => savePatch({ words_per_sec: Number(e.target.value) || 2.5 })}
                  />
                </div>
                <div className="field">
                  <label>تعداد اکانت‌های هم‌زمان (موازی)</label>
                  <select
                    value={draft.parallel_workers ?? 0}
                    onChange={(e) => savePatch({ parallel_workers: Number(e.target.value) })}
                  >
                    <option value={0}>خودکار (همه اکانت‌های فعال — بدون محدودیت)</option>
                    <option value={1}>۱ اکانت (تک‌صف)</option>
                    <option value={2}>۲ اکانت هم‌زمان</option>
                    <option value={3}>۳ اکانت هم‌زمان</option>
                    <option value={4}>۴ اکانت هم‌زمان</option>
                    <option value={6}>۶ اکانت هم‌زمان</option>
                    <option value={8}>۸ اکانت هم‌زمان</option>
                    <option value={12}>۱۲ اکانت هم‌زمان</option>
                  </select>
                </div>
              </div>

              {draft.provider === "api" && (
                <div className="grid-2">
                  <div className="field">
                    <label>مدل دکوپاژ (متن)</label>
                    <input
                      className="mono"
                      type="text"
                      value={draft.api_text_model}
                      onBlur={() => savePatch({ api_text_model: draft.api_text_model })}
                      onChange={(e) => setDraft({ ...draft, api_text_model: e.target.value })}
                    />
                  </div>
                  <div className="field">
                    <label>مدل تصویرسازی و کیفیت</label>
                    <div className="row" style={{ flexWrap: "nowrap" }}>
                      <input
                        className="mono"
                        type="text"
                        value={draft.api_image_model}
                        onBlur={() => savePatch({ api_image_model: draft.api_image_model })}
                        onChange={(e) => setDraft({ ...draft, api_image_model: e.target.value })}
                      />
                      <select
                        style={{ width: 130 }}
                        value={draft.api_image_quality}
                        onChange={(e) => savePatch({ api_image_quality: e.target.value as Settings["api_image_quality"] })}
                      >
                        <option value="low">Low</option>
                        <option value="medium">Medium</option>
                        <option value="high">High</option>
                      </select>
                    </div>
                  </div>
                </div>
              )}

              {(draft.provider === "gemini" ||
                accounts.some((a) => a.kind === "gemini") ||
                projDraft?.image_provider === "gemini" ||
                projDraft?.text_provider === "gemini") && (
                <div className="card" style={{ padding: 14, marginBottom: 14, background: "var(--surface-subtle)" }}>
                  <strong style={{ fontSize: 13.5, display: "block", marginBottom: 10 }}>
                    تنظیمات مدل‌های Gemini API
                  </strong>
                  <div className="grid-2">
                    <div className="field">
                      <label>مدل دکوپاژ و یادگیری (Gemini)</label>
                      <select
                        value={draft.gemini_text_model || "gemini-4-hydrogen"}
                        onChange={(e) => savePatch({ gemini_text_model: e.target.value })}
                      >
                        <option value="gemini-4-hydrogen">gemini-4-hydrogen (سریع و متعادل — پیشنهادی)</option>
                        <option value="gemini-4-neon">gemini-4-neon (هوش بالا — نسخه پولی)</option>
                        <option value="gemini-4-carbon">gemini-4-carbon (تحلیل عمیق)</option>
                        <option value="gemini-3.5-flash-lite">gemini-3.5-flash-lite (فوق‌العاده سریع)</option>
                      </select>
                    </div>
                    <div className="field">
                      <label>مدل تصویرسازی و کیفیت (Nano Banana)</label>
                      <div className="row" style={{ flexWrap: "nowrap" }}>
                        <select
                          value={draft.gemini_image_model || "gemini-nano-banana-2.1"}
                          onChange={(e) => savePatch({ gemini_image_model: e.target.value })}
                        >
                          <option value="gemini-nano-banana-2.1">gemini-nano-banana-2.1 (پیشنهادی)</option>
                          <option value="gemini-nano-banana-3">gemini-nano-banana-3 (نسخه پولی دقیق)</option>
                          <option value="gemini-3-pro-image">gemini-3-pro-image (Nano Banana Pro)</option>
                          <option value="gemini-3.1-flash-lite-image">gemini-3.1-flash-lite-image (فوق‌سریع)</option>
                        </select>
                        <select
                          style={{ width: 96 }}
                          value={draft.gemini_image_size || "1K"}
                          onChange={(e) => savePatch({ gemini_image_size: e.target.value as Settings["gemini_image_size"] })}
                        >
                          <option value="1K">1K</option>
                          <option value="2K">2K</option>
                          <option value="4K">4K</option>
                          <option value="8K">8K</option>
                        </select>
                      </div>
                    </div>
                  </div>
                </div>
              )}

              {draft.provider === "web" && (
                <div className="grid-2">
                  <div className="field">
                    <label>مرورگر حالت وب</label>
                    <select
                      value={draft.web_browser_channel}
                      onChange={(e) => savePatch({ web_browser_channel: e.target.value })}
                    >
                      <option value="chrome">Google Chrome (پیشنهادی)</option>
                      <option value="msedge">Microsoft Edge</option>
                    </select>
                  </div>
                  <div className="field">
                    <label>مهلت ساخت هر تصویر در وب (ثانیه)</label>
                    <input
                      type="number"
                      min={60}
                      max={900}
                      value={draft.web_image_timeout_sec}
                      onChange={(e) => savePatch({ web_image_timeout_sec: Number(e.target.value) })}
                    />
                  </div>
                </div>
              )}

              <div style={{ marginTop: 8 }}>
                <Toggle
                  k="auto_switch_account"
                  label="سوییچ خودکار به اکانت بعدی هنگام محدودیت"
                  desc="در صورت رسیدن یک اکانت به سقف ساخت تصویر، بلافاصله سراغ اکانت بعدی می‌رود."
                />
                <Toggle
                  k="auto_resume_after_limit"
                  label="ادامه خودکار پس از پایان تایم محدودیت"
                  desc="اگر همه اکانت‌ها محدود شوند، صف منتظر می‌ماند و به محض تمام شدن زمان محدودیت خودکار ادامه می‌دهد."
                />
                <Toggle
                  k="web_use_chatgpt_projects"
                  label="استفاده از پروژه ChatGPT و منشن @ برای رفرنس‌ها"
                  desc="رفرنس‌ها با نام انگلیسی پروژه فقط یک‌بار در پروژه هر اکانت آپلود می‌شوند و در ساخت‌های بعدی با @ فراخوانی می‌گردند (در صورت تغییر رفرنس خودکار بروز می‌شود)."
                />
                <Toggle
                  k="crop_16_9"
                  label="برش دقیق به نسبت ابعاد پروژه"
                  desc="خروجی تصاویر را به نسبت ابعاد تعریف‌شده برای پروژه استانداردسازی می‌کند."
                />
                <Toggle
                  k="free_stage_testing"
                  label="حالت تست آزاد مراحل (بدون پیش‌نیاز مراحل قبل)"
                  desc="با فعال کردن این گزینه می‌توانید مستقیماً روی هر یک از مراحل ۱ تا ۵ کلیک کنید و هر مرحله را مستقل تست نمایید."
                />
                <Toggle
                  k="qa_enabled"
                  label="ناظر بصری خودکار (Visual QA)"
                  desc="پس از ساخت هر تصویر، کیفیت فنی و وضوح (و در صورت وجود کلید API، ارزیابی بینایی) در پس‌زمینه بررسی می‌شود و سهمیه وب ChatGPT را مصرف نمی‌کند."
                />
                <Toggle
                  k="qa_auto_regen"
                  label="بازتولید خودکار تصاویر زیر آستانه کیفیت"
                  desc="در صورت فعال بودن، تصاویر با نمره QA زیر آستانه حداکثر ۱ بار خودکار دوباره تولید می‌شوند."
                />
                <Toggle
                  k="director_critic_pass"
                  label="پاس دوم کارگردان منتقد (اختیاری)"
                  desc="در سبک هوشمند، پس از ساخت پرامپت‌ها یک بازبینی اضافه برای تنوع زاویه دوربین و تطابق با شناسنامه بصری انجام می‌دهد."
                />
              </div>

              <h4 style={{ margin: "18px 0 6px", fontSize: 14, color: "var(--text-muted)" }}>
                نمایش یا مخفی‌سازی گزینه‌های صفحه اصلی (چیدمان ماژولار)
              </h4>
              <Toggle k="ui_show_account_switcher" label="سوییچر سریع اکانت در نوار بالا" />
              <Toggle k="ui_show_decoupage_editor" label="ویرایشگر دکوپاژ قبل از شروع تولید" />
              <Toggle k="ui_show_images_per_plan" label="انتخاب تعداد تصویر هر پلان در فرم اصلی" />
              <Toggle k="ui_show_output_path" label="نمایش مسیر خروجی در فرم اصلی" />
              <Toggle k="ui_show_history" label="فهرست قسمت‌های قبلی در نوار کناری" />
            </>
          )}

          {tab === "accounts" && (
            <>
              {/* Section A: Quick Add / Connect Account */}
              <div className="card" style={{ padding: 14, marginBottom: 16, background: "var(--surface-subtle)" }}>
                <div className="spread" style={{ marginBottom: 10 }}>
                  <div className="row" style={{ gap: 8 }}>
                    <Mail size={16} color="var(--accent)" />
                    <strong style={{ fontSize: 14 }}>افزودن یا ورود به اکانت ChatGPT</strong>
                  </div>
                  <div className="row" style={{ gap: 6 }}>
                    <button
                      className={`sm ${showApiKind === "gemini" ? "primary" : "ghost"}`}
                      onClick={() => setShowApiKind((v) => (v === "gemini" ? null : "gemini"))}
                      title="افزودن کلید Gemini API"
                    >
                      <Key size={13} /> Gemini API
                    </button>
                    <button
                      className={`sm ${showApiKind === "api" ? "primary" : "ghost"}`}
                      onClick={() => setShowApiKind((v) => (v === "api" ? null : "api"))}
                      title="افزودن کلید OpenAI API"
                    >
                      <Key size={13} /> OpenAI API
                    </button>
                  </div>
                </div>

                <div className="row" style={{ gap: 8 }}>
                  <input
                    className="mono"
                    style={{ flex: 1, minWidth: 220 }}
                    type="email"
                    placeholder="example@gmail.com — ایمیل اکانت ChatGPT"
                    value={emailInput}
                    onChange={(e) => setEmailInput(e.target.value)}
                    onKeyDown={(e) => e.key === "Enter" && connectWebEmail(emailInput)}
                  />
                  <button
                    className="primary sm"
                    style={{ minHeight: 38, padding: "0 14px" }}
                    disabled={connectingKey !== null || !emailInput.trim()}
                    onClick={() => connectWebEmail(emailInput)}
                  >
                    {connectingKey && connectingKey === emailInput.trim() ? (
                      <Loader2 size={14} className="spin" />
                    ) : (
                      <ExternalLink size={14} />
                    )}
                    ورود با ایمیل
                  </button>
                </div>

                {showApiKind && (
                  <div className="row" style={{ marginTop: 10, paddingTop: 10, borderTop: "1px solid var(--border)" }}>
                    <input
                      style={{ flex: 1, minWidth: 140 }}
                      type="text"
                      placeholder={showApiKind === "gemini" ? "نام اکانت Gemini" : "نام اکانت OpenAI API"}
                      value={acctName}
                      onChange={(e) => setAcctName(e.target.value)}
                    />
                    <input
                      className="mono"
                      style={{ flex: 2, minWidth: 220 }}
                      type="password"
                      placeholder={showApiKind === "gemini" ? "AIza..." : "sk-..."}
                      value={acctKey}
                      onChange={(e) => setAcctKey(e.target.value)}
                    />
                    <button className="sm primary" onClick={() => addApiAccount(showApiKind)}>
                      <Plus size={14} /> ذخیره کلید
                    </button>
                  </div>
                )}
              </div>

              {/* Section B: Redesigned Account Image Generation Report + Collapsible Accounts */}
              {(() => {
                const sortedAccounts = [...accounts].sort((a, b) => {
                  const score = (x: Account) =>
                    (x.watching_login ? 40 : 0) +
                    (x.kind !== "web" || x.logged_in === 1 ? 20 : 0) +
                    (x.status === "ok" ? 10 : 0);
                  const diff = score(b) - score(a);
                  return diff !== 0 ? diff : b.id - a.id;
                });
                const totalImagesAll = accounts.reduce((sum, x) => sum + (x.images_done ?? 0), 0);
                const totalSessionAll = accounts.reduce((sum, x) => sum + (x.session_images ?? 0), 0);
                const maxImages = Math.max(1, ...accounts.map((x) => x.images_done ?? 0));
                const connectedCount = accounts.filter(
                  (x) => Boolean(x.enabled) && (x.kind !== "web" || x.logged_in === 1)
                ).length;
                const fmtTime = (iso?: string | null) => (iso ? iso.slice(11, 16) : "");

                return (
                  <>
                    {/* Image Generation Report Card */}
                    {accounts.length > 0 && (
                      <div className="acct-report-card">
                        <div className="spread" style={{ gap: 8, marginBottom: 10, flexWrap: "wrap" }}>
                          <strong style={{ fontSize: 13.5 }}>گزارش تولید تصویر اکانت‌ها</strong>
                          <div className="row" style={{ gap: 6 }}>
                            <span className="pill ok" style={{ fontSize: 11.5 }}>{connectedCount} متصل</span>
                            <span className="pill" style={{ fontSize: 11.5 }}>این دوره: {totalSessionAll}</span>
                            <span className="pill" style={{ fontSize: 11.5, fontWeight: 700 }}>کل: {totalImagesAll}</span>
                          </div>
                        </div>
                        <div className="acct-report-bars">
                          {sortedAccounts.map((a) => {
                            const done = a.images_done ?? 0;
                            const sess = a.session_images ?? 0;
                            const pct = totalImagesAll > 0 ? Math.max(done > 0 ? 4 : 0, Math.round((done / maxImages) * 100)) : 0;
                            const share = totalImagesAll > 0 ? Math.round((done / totalImagesAll) * 100) : 0;
                            return (
                              <div key={`rep-${a.id}`} className="acct-report-row">
                                <div className="acct-report-label" title={a.email || a.name}>
                                  {a.kind === "gemini" ? <GeminiIcon size={13} /> : <OpenAIIcon size={13} />}
                                  <span>{a.name}</span>
                                </div>
                                <div className="acct-report-track">
                                  <div className="acct-report-fill" style={{ width: `${pct}%` }} />
                                </div>
                                <div className="acct-report-nums">
                                  <span className="muted" style={{ fontSize: 11.5 }}>{sess} دوره</span>
                                  <span className="acct-report-total">{done}</span>
                                  <span className="muted" style={{ fontSize: 11, minWidth: 30, textAlign: "left" }} dir="ltr">{share}%</span>
                                </div>
                              </div>
                            );
                          })}
                        </div>
                      </div>
                    )}

                    {/* Collapsible Accounts Section */}
                    <div className="collapsible-card" style={{ marginBottom: 14 }}>
                      <div className="collapsible-head" style={{ cursor: "pointer" }} onClick={() => setAccountsOpen((v) => !v)}>
                        <span className="row" style={{ gap: 8 }}>
                          <Users size={16} color="var(--accent)" />
                          <strong style={{ fontSize: 13.5 }}>اکانت‌ها ({accounts.length})</strong>
                        </span>
                        <div className="row" style={{ gap: 6 }} onClick={(e) => e.stopPropagation()}>
                          <select
                            style={{ width: "auto", minWidth: 165, maxWidth: "100%", minHeight: 30, padding: "2px 8px", fontSize: 12 }}
                            value={draft.parallel_workers ?? 0}
                            onChange={(e) => savePatch({ parallel_workers: Number(e.target.value) })}
                            title="تعداد اکانت‌های هم‌زمان"
                          >
                            <option value={0}>هم‌زمانی: خودکار (نامحدود)</option>
                            <option value={1}>هم‌زمانی: ۱</option>
                            <option value={2}>هم‌زمانی: ۲</option>
                            <option value={3}>هم‌زمانی: ۳</option>
                            <option value={4}>هم‌زمانی: ۴</option>
                            <option value={6}>هم‌زمانی: ۶</option>
                            <option value={8}>هم‌زمانی: ۸</option>
                            <option value={12}>هم‌زمانی: ۱۲</option>
                          </select>
                          <button
                            className="sm"
                            style={{ minHeight: 30, padding: "0 10px", fontSize: 12 }}
                            disabled={testingAll || accounts.length === 0}
                            onClick={() => {
                              setTestingAll(true);
                              api
                                .testAllAccounts()
                                .then((r) => {
                                  onChanged();
                                  notifyModal(`نتیجه تست: ${r.ok_count} از ${r.total} اکانت متصل است.`, {
                                    error: r.ok_count === 0 && r.total > 0,
                                    ok: r.ok_count > 0,
                                  });
                                })
                                .catch((e) => notifyModal(e.message, { error: true }))
                                .finally(() => setTestingAll(false));
                            }}
                          >
                            {testingAll ? <Loader2 size={12} className="spin" /> : <Check size={12} />}
                            تست همه
                          </button>
                          <button
                            type="button"
                            className="sm ghost"
                            style={{ minHeight: 28, padding: "0 4px" }}
                            onClick={() => setAccountsOpen((v) => !v)}
                            aria-expanded={accountsOpen}
                          >
                            {accountsOpen ? <ChevronUp size={16} /> : <ChevronDown size={16} />}
                          </button>
                        </div>
                      </div>

                      {accountsOpen && (
                        <div className="collapsible-body">
                          {sortedAccounts.length === 0 ? (
                            <div className="muted" style={{ textAlign: "center", padding: 20 }}>
                              هنوز اکانتی ثبت نشده است.
                            </div>
                          ) : (
                            <div className="accounts-list" style={{ marginBottom: 0 }}>
                              {sortedAccounts.map((a) => {
                                const isActive = activeAccounts[a.kind] === a.id;
                                const showEmailSub = Boolean(a.email && a.email.toLowerCase() !== a.name.toLowerCase());
                                const isConfirmingDel = confirmDelAcctId === a.id;
                                const statusBadge = a.busy ? (
                                  <span className="pill running">در حال تولید</span>
                                ) : a.kind === "web" && a.watching_login ? (
                                  <span className="pill running">
                                    <Loader2 size={11} className="spin" /> در انتظار ورود...
                                  </span>
                                ) : a.status === "limited" ? (
                                  <span className="pill waiting">محدود تا {fmtTime(a.cooldown_until)}</span>
                                ) : a.status === "auth_error" ? (
                                  <span className="pill bad">خطای ورود</span>
                                ) : a.status === "bot_check" ? (
                                  <span className="pill bad">CAPTCHA</span>
                                ) : a.kind === "web" && !a.logged_in ? (
                                  <span className="pill warn">نیاز به ورود</span>
                                ) : (
                                  <span className="pill ok">متصل ✓</span>
                                );

                                return (
                                  <div
                                    key={a.id}
                                    className={`account-card ${isActive ? "is-active" : ""} ${!a.enabled ? "is-disabled" : ""}`}
                                  >
                                    <div className="account-main">
                                      <div
                                        className="account-avatar"
                                        title={
                                          a.from_chrome
                                            ? "اضافه‌شده از کروم"
                                            : a.kind === "gemini"
                                            ? "Gemini API"
                                            : a.kind === "api"
                                            ? "OpenAI API"
                                            : "وب ChatGPT"
                                        }
                                      >
                                        {a.kind === "gemini" ? <GeminiIcon size={18} /> : <OpenAIIcon size={18} />}
                                        {a.from_chrome && (
                                          <span className="account-chrome-badge" title="کروم">
                                            <ChromeIcon size={12} />
                                          </span>
                                        )}
                                      </div>

                                      <div className="account-info">
                                        <div className="account-title-row">
                                          <span className="account-name" title={a.name}>{a.name}</span>
                                          {statusBadge}
                                          {isActive && (
                                            <span className="pill ok" style={{ fontSize: 11, padding: "2px 8px" }}>
                                              <Star size={10} /> اصلی
                                            </span>
                                          )}
                                        </div>
                                        <div className="account-sub-row">
                                          {showEmailSub && <span className="mono" dir="ltr">{a.email}</span>}
                                          <span className="acct-kind-tag">
                                            {a.kind === "gemini"
                                              ? `Gemini ${a.api_key_hint || ""}`
                                              : a.kind === "api"
                                              ? `API ${a.api_key_hint || ""}`
                                              : a.from_chrome
                                              ? "وب · کروم"
                                              : "وب ChatGPT"}
                                          </span>
                                          <span className="acct-metric-pill">دوره: {a.session_images ?? 0}</span>
                                          <span className="acct-metric-pill is-total">کل: {a.images_done ?? 0}</span>
                                          {a.health_score !== undefined && (
                                            <span
                                              className={`acct-health-pill ${
                                                a.health_score >= 85 ? "ok" : a.health_score >= 60 ? "warn" : "bad"
                                              }`}
                                              title="امتیاز سلامت اکانت بر اساس نرخ موفقیت"
                                            >
                                              سلامت {Math.round(a.health_score)}%
                                            </span>
                                          )}
                                        </div>
                                        {a.last_error && (
                                          <div style={{ fontSize: 11.5, color: "var(--bad)", marginTop: 2 }}>{a.last_error}</div>
                                        )}
                                      </div>
                                    </div>

                                    <div className="account-actions">
                                      {isConfirmingDel ? (
                                        <div className="row" style={{ gap: 4, flexWrap: "nowrap" }}>
                                          <button
                                            className="sm bad-btn active"
                                            disabled={Boolean(a.busy)}
                                            onClick={() => {
                                              setConfirmDelAcctId(null);
                                              api
                                                .delAccount(a.id)
                                                .then(() => {
                                                  onChanged();
                                                  notifyModal(`اکانت «${a.name}» حذف شد.`, { ok: true });
                                                })
                                                .catch((e) => notifyModal(e.message, { error: true }));
                                            }}
                                          >
                                            تایید حذف
                                          </button>
                                          <button className="sm ghost" onClick={() => setConfirmDelAcctId(null)}>
                                            لغو
                                          </button>
                                        </div>
                                      ) : (
                                        <>
                                          <label className="switch" title={a.enabled ? "غیرفعال کردن اکانت" : "فعال کردن اکانت"}>
                                            <input
                                              type="checkbox"
                                              checked={Boolean(a.enabled)}
                                              onChange={(e) =>
                                                api
                                                  .editAccount(a.id, { enabled: e.target.checked ? 1 : 0 })
                                                  .then(onChanged)
                                                  .catch((err) => notifyModal(err.message, { error: true }))
                                              }
                                            />
                                            <span className="slider" />
                                          </label>
                                          {a.kind === "web" && (
                                            <button
                                              className={`sm ${!a.logged_in ? "primary" : ""}`}
                                              disabled={busyLoginId === a.id}
                                              onClick={() => {
                                                setBusyLoginId(a.id);
                                                api
                                                  .loginAccount(a.id)
                                                  .then((r) => {
                                                    notifyModal(r.message);
                                                    onChanged();
                                                  })
                                                  .catch((e) => notifyModal(e.message, { error: true }))
                                                  .finally(() => setBusyLoginId(null));
                                              }}
                                              title={a.logged_in ? "باز کردن پنجره مرورگر این اکانت" : "ورود دستی با مرورگر"}
                                            >
                                              {busyLoginId === a.id ? <Loader2 size={13} className="spin" /> : <ExternalLink size={13} />}
                                              {a.logged_in ? "مرورگر" : "ورود"}
                                            </button>
                                          )}
                                          <button
                                            className="sm"
                                            disabled={busyTestId === a.id}
                                            onClick={() => {
                                              setBusyTestId(a.id);
                                              api
                                                .testAccount(a.id)
                                                .then((r) => {
                                                  notifyModal(r.message, { ok: true });
                                                  onChanged();
                                                })
                                                .catch((e) => {
                                                  notifyModal(e.message, { error: true });
                                                  onChanged();
                                                })
                                                .finally(() => setBusyTestId(null));
                                            }}
                                            title="تست اتصال این اکانت"
                                          >
                                            {busyTestId === a.id ? <Loader2 size={13} className="spin" /> : <Check size={13} />}
                                            تست
                                          </button>
                                          {!isActive && (
                                            <button
                                              className="sm ghost"
                                              onClick={() => api.activateAccount(a.id).then(onChanged)}
                                              title="تنظیم به‌عنوان اکانت اصلی"
                                            >
                                              <Star size={13} />
                                            </button>
                                          )}
                                          {a.status !== "ok" && (
                                            <button
                                              className="sm ghost"
                                              onClick={() => api.editAccount(a.id, { reset: true }).then(onChanged)}
                                              title="رفع محدودیت دستی"
                                            >
                                              <RotateCcw size={13} />
                                            </button>
                                          )}
                                          <button
                                            className="sm ghost"
                                            style={{ color: "var(--bad)" }}
                                            disabled={Boolean(a.busy)}
                                            onClick={() => setConfirmDelAcctId(a.id)}
                                            title="حذف اکانت"
                                          >
                                            <Trash2 size={14} />
                                          </button>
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
                  </>
                );
              })()}

              {/* Section C: Compact Collapsible Detected Chrome Profiles (no search) */}
              {chromeProfiles.length > 0 && (() => {
                const matchChrome = (cp: ChromeProfile) =>
                  accounts.find((a) => {
                    if (a.kind !== "web") return false;
                    if (cp.email) {
                      const ce = cp.email.toLowerCase();
                      return (a.email || "").toLowerCase() === ce || a.name.toLowerCase() === ce;
                    }
                    return !(a.email || "").trim() && a.name.toLowerCase() === cp.name.toLowerCase();
                  });
                const connectedChromeCount = chromeProfiles.filter((cp) => matchChrome(cp)?.logged_in === 1).length;

                return (
                  <div className="collapsible-card">
                    <button
                      type="button"
                      className="collapsible-head"
                      onClick={() => setChromeOpen((v) => !v)}
                      aria-expanded={chromeOpen}
                    >
                      <span className="row" style={{ gap: 8 }}>
                        <ChromeIcon size={17} />
                        <strong style={{ fontSize: 13.5 }}>
                          پروفایل‌های کروم ({chromeProfiles.length})
                        </strong>
                        {connectedChromeCount > 0 && (
                          <span className="pill ok" style={{ fontSize: 11, padding: "1px 8px" }}>
                            {connectedChromeCount} متصل
                          </span>
                        )}
                      </span>
                      {chromeOpen ? <ChevronUp size={16} /> : <ChevronDown size={16} />}
                    </button>

                    {chromeOpen && (
                      <div className="collapsible-body">
                        <div className="chrome-profiles-grid">
                          {chromeProfiles.map((cp) => {
                            const key = cp.email || cp.name;
                            const matched = matchChrome(cp);
                            const isConnected = matched?.logged_in === 1;
                            const isWatching = Boolean(matched?.watching_login);
                            return (
                              <div
                                key={cp.dir}
                                className={`chrome-profile-card ${isConnected ? "is-connected" : ""}`}
                              >
                                <div className="chrome-profile-meta">
                                  <ChromeIcon size={18} />
                                  <div className="chrome-profile-text">
                                    <span className="chrome-profile-name" title={cp.name}>{cp.name}</span>
                                    {cp.email && (
                                      <span className="chrome-profile-email mono" title={cp.email}>{cp.email}</span>
                                    )}
                                  </div>
                                </div>
                                <button
                                  type="button"
                                  className={`sm ${isConnected ? "ok-btn active" : ""}`}
                                  style={{ minHeight: 30, padding: "0 10px", fontSize: 12, flexShrink: 0 }}
                                  disabled={connectingKey !== null}
                                  onClick={() => connectWebEmail(cp.email || cp.name, cp.email || undefined, "chrome")}
                                  title={cp.email ? `اتصال ${cp.email}` : `اتصال ${cp.name}`}
                                >
                                  {connectingKey === key || isWatching ? (
                                    <Loader2 size={12} className="spin" />
                                  ) : isConnected ? (
                                    <Check size={12} />
                                  ) : (
                                    <Plus size={12} />
                                  )}
                                  {isConnected ? "متصل" : "اتصال"}
                                </button>
                              </div>
                            );
                          })}
                        </div>
                      </div>
                    )}
                  </div>
                );
              })()}
            </>
          )}

          {tab === "assets" && (
            <>
              <div className="field">
                <div className="spread">
                  <label>پرامپت ثابت (جای‌گذار الزامی: <code className="mono">{assets.placeholder}</code>)</label>
                  <button className="sm primary" onClick={savePrompt}><Check size={14} /> ذخیره پرامپت</button>
                </div>
                <textarea rows={9} value={prompt} onChange={(e) => setPrompt(e.target.value)} />
              </div>

              <div className="field">
                <div className="spread" style={{ marginBottom: 6 }}>
                  <label style={{ margin: 0 }}>۳ تصویر رفرنس ثابت (اختیاری — ۰ تا ۳ تصویر برای پروژه «{project?.name}»)</label>
                  {assets.named_ref_files && assets.named_ref_files.length > 0 && (
                    <span className="pill" title="نام فایل‌های انگلیسی رفرنس هنگام همگام‌سازی در پروژه ChatGPT و فراخوانی با @">
                      نام @ در ChatGPT: <code className="mono">{assets.named_ref_files.join("، ")}</code>
                      {assets.chatgpt_sync && assets.chatgpt_sync.synced_accounts > 0
                        ? ` · ${assets.chatgpt_sync.synced_accounts} اکانت همگام ✓`
                        : ""}
                    </span>
                  )}
                </div>
                <div className="ref-grid">
                  {[1, 2, 3].map((slot) => {
                    const ref = assets.refs.find((r) => r.slot === slot);
                    return (
                      <div key={slot} className="ref-box">
                        {ref ? <img src={ref.url} alt={`رفرنس ${slot}`} /> : <div className="img-placeholder">خالی</div>}
                        <div className="spread" style={{ padding: "8px 10px" }}>
                          <span className="muted">رفرنس {slot}</span>
                          <div className="row" style={{ gap: 6 }}>
                            {ref && (
                              <button
                                className="sm ghost"
                                style={{ minHeight: 24, padding: "0 5px", color: "var(--bad)" }}
                                title="حذف تصویر رفرنس"
                                onClick={() => removeRef(slot)}
                              >
                                <Trash2 size={13} />
                              </button>
                            )}
                            <label style={{ cursor: "pointer", fontSize: 12.5, color: "var(--accent)" }}>
                              {ref ? "جایگزینی" : "آپلود"}
                              <input type="file" accept="image/*" hidden onChange={(e) => replaceRef(slot, e.target.files?.[0])} />
                            </label>
                          </div>
                        </div>
                      </div>
                    );
                  })}
                </div>
              </div>
            </>
          )}

          {tab === "learning" && project && (
            <>
              <div className="playbook-card">
                <div className="spread" style={{ marginBottom: 10 }}>
                  <div>
                    <div className="row" style={{ gap: 8 }}>
                      <Sparkles size={16} color="var(--accent)" />
                      <strong>کتابچه سبک کارگردانی هوشمند (Style Playbook)</strong>
                      <span className={`pill ${styleInfo?.style_playbook_enabled ? "ok" : "warn"}`}>
                        {styleInfo?.style_playbook_enabled ? "فعال در دکوپاژ" : "غیرفعال"}
                      </span>
                    </div>
                    <div className="muted" style={{ fontSize: 12.5, marginTop: 3 }}>
                      ایجنت از جفت (متن نریشن + دکوپاژ + تصاویر نمونه) اصول انتزاعی ریتم، کنایه و کادربندی را یاد می‌گیرد و بدون کپی صحنه‌ها در قسمت‌های جدید اعمال می‌کند.
                    </div>
                  </div>
                  <label className="switch" title="فعال/غیرفعال‌سازی اعمال کتابچه سبک و نمونه‌ها در دکوپاژ خودکار">
                    <input
                      type="checkbox"
                      checked={Boolean(styleInfo?.style_playbook_enabled ?? true)}
                      onChange={(e) => togglePlaybookEnabled(e.target.checked)}
                    />
                    <span className="slider" />
                  </label>
                </div>

                <div className="row" style={{ marginBottom: 10 }}>
                  <select
                    style={{ width: "auto", minWidth: 230, maxWidth: "100%" }}
                    value={learnMode}
                    onChange={(e) => setLearnMode(e.target.value as "merge" | "replace")}
                  >
                    <option value="merge">ادغام هوشمند (حفظ ویرایش‌های فعلی)</option>
                    <option value="replace">بازنویسی کامل از روی نمونه‌های فعال</option>
                  </select>
                  <button
                    className="primary sm"
                    disabled={learningStyle || (styleInfo?.enabled_samples ?? 0) === 0}
                    onClick={runLearnStyle}
                  >
                    {learningStyle ? <Loader2 size={14} className="spin" /> : <Sparkles size={14} />}
                    {learningStyle ? "در حال تحلیل نمونه‌ها..." : "تحلیل و یادگیری سبک از نمونه‌ها ✦"}
                  </button>
                  <span className="muted" style={{ fontSize: 12 }}>
                    {styleInfo?.enabled_samples ?? 0} نمونه فعال · {styleInfo?.sample_images_count ?? 0} تصویر
                    {styleInfo?.style_playbook_updated_at ? ` · آخرین تحلیل: ${styleInfo.style_playbook_updated_at.replace("T", " ").slice(0, 16)}` : ""}
                  </span>
                </div>

                <textarea
                  rows={6}
                  value={playbookDraft}
                  onChange={(e) => setPlaybookDraft(e.target.value)}
                  placeholder="هنوز کتابچه سبکی استخراج نشده است. پایین یک یا چند نمونه قسمت (متن نریشن + دکوپاژ + تصاویر) اضافه کنید و دکمه «تحلیل و یادگیری سبک» را بزنید، یا اصول کارگردانی را خودتان اینجا بنویسید..."
                />
                <div className="spread" style={{ marginTop: 8 }}>
                  <span className="muted" style={{ fontSize: 12 }}>
                    {styleInfo?.style_playbook_enabled ? "این متن هنگام دکوپاژ خودکار همراه با دستور ضدکپی‌برداری به ایجنت داده می‌شود." : "هم‌اکنون اعمال یادگیری سبک خاموش است و در دکوپاژ جدید تزریق نمی‌شود."}
                  </span>
                  <button className="sm" disabled={savingStyle} onClick={savePlaybookText}>
                    {savingStyle ? <Loader2 size={13} className="spin" /> : <Check size={13} />}
                    ذخیره کتابچه سبک
                  </button>
                </div>

                <div className="toggle-row" style={{ marginTop: 10, paddingTop: 10, borderTop: "1px solid var(--border)", paddingBottom: 0 }}>
                  <div>
                    <div style={{ fontWeight: 600, fontSize: 13 }}>رشد خودکار کتابچه سبک (در سبک کارگردانی هوشمند)</div>
                    <div className="muted" style={{ fontSize: 12 }}>
                      پس از دکوپاژ هوشمند و ویرایش‌های شما روی پلان‌ها، کتابچه سبک پروژه به‌صورت خودکار به‌روزرسانی و پخته‌تر می‌شود.
                    </div>
                  </div>
                  <label className="switch">
                    <input
                      type="checkbox"
                      checked={Boolean(styleInfo?.style_auto_grow ?? true)}
                      onChange={async (e) => {
                        const checked = e.target.checked;
                        try {
                          const st = await api.updateProjectStyle(project.id, { style_auto_grow: checked });
                          setStyleInfo(st);
                          onChanged();
                          onNotify(checked ? "رشد خودکار کتابچه سبک فعال شد." : "رشد خودکار کتابچه سبک خاموش شد.");
                        } catch (err: unknown) {
                          onNotify((err as Error).message, true);
                        }
                      }}
                    />
                    <span className="slider" />
                  </label>
                </div>
              </div>

              {/* MCP Hub & Agent Growth Card */}
              <div className="mcp-hub-card">
                <div className="spread" style={{ gap: 10, flexWrap: "wrap" }}>
                  <div className="row" style={{ gap: 8, flexWrap: "wrap" }}>
                    <strong style={{ fontSize: 13.5 }}>هاب MCP و وضعیت رشد ایجنت</strong>
                    <span className="pill ok" style={{ fontSize: 11 }}>{mcpStats?.tools_count ?? 10} ابزار MCP</span>
                    <span className="pill" style={{ fontSize: 11 }}>
                      {mcpStats?.approved_count ?? 0} نمونه تاییدشده
                    </span>
                    {mcpStats?.avg_qa_score != null && (
                      <span className="pill" style={{ fontSize: 11 }} dir="ltr">
                        QA avg: {mcpStats.avg_qa_score}/10
                      </span>
                    )}
                  </div>
                  <button
                    type="button"
                    className="sm"
                    disabled={!mcpStats?.config}
                    onClick={() => {
                      if (!mcpStats?.config) return;
                      navigator.clipboard?.writeText(JSON.stringify(mcpStats.config, null, 2)).then(
                        () => onNotify("کانفیگ آماده سرور MCP کپی شد ✓"),
                        () => onNotify("کپی در کلیپ‌بورد ناموفق بود.", true)
                      );
                    }}
                  >
                    کپی کانفیگ MCP
                  </button>
                </div>
              </div>

              {/* Add Full Episode Sample */}
              <div className="card" style={{ padding: 14, marginBottom: 16, background: "var(--surface-subtle)" }}>
                <div className="spread" style={{ marginBottom: 10 }}>
                  <strong style={{ fontSize: 14 }}>افزودن نمونه کامل قسمت (نریشن + دکوپاژ + تصاویر)</strong>
                  {episodes.length > 0 && (
                    <div className="row" style={{ gap: 6 }}>
                      <select
                        style={{ width: "auto", minWidth: 200, maxWidth: 320, padding: "5px 8px", minHeight: 34 }}
                        value={importEpId}
                        onChange={(e) => setImportEpId(e.target.value)}
                      >
                        <option value="">وارد کردن از قسمت‌های استودیو...</option>
                        {episodes.map((ep) => (
                          <option key={ep.id} value={ep.id}>
                            {ep.name} ({ep.done_count ?? 0} تصویر)
                          </option>
                        ))}
                      </select>
                      <button
                        className="sm"
                        disabled={!importEpId || importingEp}
                        onClick={importEpisodeAsSample}
                      >
                        {importingEp ? <Loader2 size={13} className="spin" /> : <Plus size={13} />}
                        افزودن از قسمت
                      </button>
                    </div>
                  )}
                </div>

                <div className="grid-2" style={{ marginBottom: 8 }}>
                  <input
                    type="text"
                    placeholder="عنوان قسمت نمونه (مثلاً: قسمت ۱۲ — تاریخ قهوه)"
                    value={sampleTitle}
                    onChange={(e) => setSampleTitle(e.target.value)}
                  />
                  <label className="btn-link sm" style={{ justifyContent: "space-between", padding: "6px 12px" }}>
                    <span className="row" style={{ gap: 6 }}>
                      <ImagePlus size={14} />
                      {sampleImgFiles.length > 0 ? `${sampleImgFiles.length} تصویر انتخاب شد` : "آپلود تصاویر تولیدشده این قسمت (اختیاری)"}
                    </span>
                    <input
                      type="file"
                      accept="image/*"
                      multiple
                      hidden
                      onChange={(e) => setSampleImgFiles(Array.from(e.target.files || []))}
                    />
                  </label>
                </div>

                <div className="grid-2">
                  <div className="field">
                    <div className="spread">
                      <label>متن نریشن اصلی این قسمت</label>
                      <label style={{ cursor: "pointer", fontSize: 12, color: "var(--accent)" }}>
                        <Upload size={12} style={{ verticalAlign: "middle" }} /> {sampleNarFile ? sampleNarFile.name : "فایل .txt"}
                        <input type="file" accept=".txt,.md" hidden onChange={(e) => setSampleNarFile(e.target.files?.[0] || null)} />
                      </label>
                    </div>
                    <textarea
                      rows={4}
                      placeholder="متن نریشن اصلی که برای این قسمت نوشته شده بود..."
                      value={sampleNarration}
                      onChange={(e) => setSampleNarration(e.target.value)}
                    />
                  </div>
                  <div className="field">
                    <div className="spread">
                      <label>دکوپاژ ساخته‌شده همین قسمت</label>
                      <label style={{ cursor: "pointer", fontSize: 12, color: "var(--accent)" }}>
                        <Upload size={12} style={{ verticalAlign: "middle" }} /> {sampleDecFile ? sampleDecFile.name : "فایل .txt/.json"}
                        <input type="file" accept=".txt,.md,.json" hidden onChange={(e) => setSampleDecFile(e.target.files?.[0] || null)} />
                      </label>
                    </div>
                    <textarea
                      rows={4}
                      placeholder="دکوپاژ یا پلان‌های نوشته‌شده برای همین نریشن..."
                      value={sampleDecoupage}
                      onChange={(e) => setSampleDecoupage(e.target.value)}
                    />
                  </div>
                </div>

                <div className="spread" style={{ marginTop: 8 }}>
                  <span className="muted" style={{ fontSize: 12 }}>
                    اگر نام فایل عکس‌ها شماره پلان داشته باشد (مثل plan_02.png) خودکار به پلان متصل می‌شود.
                  </span>
                  <button
                    className="sm primary"
                    disabled={addingSample || (!sampleNarration.trim() && !sampleDecoupage.trim() && !sampleNarFile && !sampleDecFile)}
                    onClick={saveRichSample}
                  >
                    {addingSample ? <Loader2 size={13} className="spin" /> : <Plus size={14} />}
                    ذخیره نمونه قسمت
                  </button>
                </div>
              </div>

              {/* Saved Samples List */}
              {samples.length === 0 ? (
                <div className="muted" style={{ textAlign: "center", padding: 20 }}>
                  هنوز نمونه قسمتی ثبت نشده است.
                </div>
              ) : (
                samples.map((s) => (
                  <div key={s.id} className="sample-card" style={{ opacity: s.enabled ? 1 : 0.55 }}>
                    <div className="spread">
                      <div className="row" style={{ gap: 8 }}>
                        <strong>{s.title}</strong>
                        <span className="pill">{s.narration_text ? "دارای نریشن ✓" : "بدون نریشن"}</span>
                        <span className="pill">{s.images?.length || 0} تصویر</span>
                      </div>
                      <div className="row" style={{ gap: 8 }}>
                        <label className="switch" title={s.enabled ? "غیرفعال کردن این نمونه در یادگیری" : "فعال کردن این نمونه"}>
                          <input
                            type="checkbox"
                            checked={Boolean(s.enabled)}
                            onChange={(e) =>
                              api.updateSample(s.id, { enabled: e.target.checked ? 1 : 0 }).then(reloadLearning).catch((err) => onNotify(err.message, true))
                            }
                          />
                          <span className="slider" />
                        </label>
                        <label className="btn-link sm" style={{ cursor: "pointer", padding: "3px 9px", fontSize: 12 }}>
                          <ImagePlus size={12.5} /> افزودن عکس
                          <input
                            type="file"
                            accept="image/*"
                            multiple
                            hidden
                            onChange={(e) => {
                              const fs = Array.from(e.target.files || []);
                              if (fs.length) api.addSampleImages(s.id, fs).then(reloadLearning).catch((err) => onNotify(err.message, true));
                              e.currentTarget.value = "";
                            }}
                          />
                        </label>
                        <button
                          className="sm ghost"
                          onClick={() => api.delSample(s.id).then(reloadLearning).catch((err) => onNotify(err.message, true))}
                          title="حذف نمونه"
                        >
                          <Trash2 size={14} />
                        </button>
                      </div>
                    </div>

                    {(s.narration_preview || s.decoupage_preview) && (
                      <div className="grid-2" style={{ fontSize: 12 }}>
                        <div className="narration-box" style={{ marginBottom: 0 }}>
                          <span className="muted" style={{ display: "block", fontSize: 11, marginBottom: 2 }}>متن نریشن:</span>
                          {s.narration_preview || <span className="muted">—</span>}
                        </div>
                        <div className="narration-box" style={{ marginBottom: 0 }}>
                          <span className="muted" style={{ display: "block", fontSize: 11, marginBottom: 2 }}>دکوپاژ نمونه:</span>
                          {s.decoupage_preview || <span className="muted">—</span>}
                        </div>
                      </div>
                    )}

                    {s.images && s.images.length > 0 && (
                      <div className="sample-thumbs-grid">
                        {s.images.map((im) => (
                          <div key={im.id} className="sample-thumb-item">
                            <img src={im.url} alt={im.caption || "sample"} onClick={() => setZoomSampleImg(im.url)} />
                            <div className="sample-thumb-actions">
                              <span className="muted">{im.plan_number ? `پلان ${im.plan_number}` : "تصویر"}</span>
                              <div className="row" style={{ gap: 4 }}>
                                <button
                                  type="button"
                                  className="sm ghost"
                                  style={{ minHeight: 20, padding: "0 4px", fontSize: 10.5 }}
                                  title="استفاده به‌عنوان کاور پروژه"
                                  onClick={() =>
                                    api.useSampleImageAs(im.id, "cover").then(() => { onChanged(); onNotify("کاور پروژه از این تصویر تنظیم شد."); }).catch((err) => onNotify(err.message, true))
                                  }
                                >
                                  کاور
                                </button>
                                <button
                                  type="button"
                                  className="sm ghost"
                                  style={{ minHeight: 20, padding: "0 4px", color: "var(--bad)" }}
                                  title="حذف تصویر"
                                  onClick={() => api.deleteSampleImage(im.id).then(reloadLearning).catch((err) => onNotify(err.message, true))}
                                >
                                  <Trash2 size={11} />
                                </button>
                              </div>
                            </div>
                          </div>
                        ))}
                      </div>
                    )}
                  </div>
                ))
              )}
            </>
          )}

          {tab === "video" && (
            <div className="video-settings-stack">
              <div className="banner" style={{ marginBottom: 14 }}>
                <span>
                  تنظیمات مرحله ۵ (اختیاری) — این بخش فقط برای تولید ویدیو از پلان‌ها در گالری کاربرد دارد و تنظیمات پروژه یا اکانت‌های عادی را شلوغ نمی‌کند.
                </span>
              </div>

              {/* Collapsible Section 1: Video API Configuration */}
              <div className="collapsible-card">
                <button
                  type="button"
                  className="collapsible-head"
                  onClick={() => setVideoApiOpen((v) => !v)}
                  aria-expanded={videoApiOpen}
                >
                  <span className="row" style={{ gap: 8 }}>
                    <VideoProviderLogo provider={draft.video_api_provider || "gemini"} size={18} />
                    <strong>تنظیمات API ویدیو</strong>
                    <span className="pill">
                      {draft.video_api_provider === "custom_http"
                        ? "HTTP سفارشی"
                        : draft.video_api_provider === "mock"
                        ? "آزمایشی (Mock)"
                        : "Gemini Omni 1.2 Flash"}
                    </span>
                  </span>
                  {videoApiOpen ? <ChevronUp size={16} /> : <ChevronDown size={16} />}
                </button>

                {videoApiOpen && (
                  <div className="collapsible-body">
                    <div className="grid-2">
                      <div className="field">
                        <label>سرویس‌دهنده Video API</label>
                        <select
                          value={draft.video_api_provider || "gemini"}
                          onChange={(e) =>
                            savePatch({ video_api_provider: e.target.value as Settings["video_api_provider"] })
                          }
                        >
                          <option value="gemini">Gemini Omni 1.2 Flash</option>
                          <option value="custom_http">HTTP API سفارشی</option>
                          <option value="mock">آزمایشی آفلاین (Mock)</option>
                        </select>
                      </div>
                      <div className="field">
                        <label>نام مدل ویدیو</label>
                        <input
                          className="mono"
                          type="text"
                          value={draft.video_api_model || ""}
                          placeholder="gemini-omni-1.2-flash"
                          onChange={(e) => setDraft({ ...draft, video_api_model: e.target.value })}
                          onBlur={() =>
                            savePatch({ video_api_model: (draft.video_api_model || "").trim() || "gemini-omni-1.2-flash" })
                          }
                        />
                      </div>
                    </div>

                    {draft.video_api_provider === "custom_http" && (
                      <div className="field">
                        <label>آدرس نقطه پایانی HTTP API سفارشی (Endpoint URL)</label>
                        <div className="row" style={{ flexWrap: "nowrap" }}>
                          <input
                            className="mono"
                            type="text"
                            placeholder="https://api.example.com/v1/video/generate"
                            value={draft.video_api_base_url || ""}
                            onChange={(e) => setDraft({ ...draft, video_api_base_url: e.target.value })}
                            onBlur={() => savePatch({ video_api_base_url: (draft.video_api_base_url || "").trim() })}
                          />
                          <button
                            type="button"
                            className="sm"
                            onClick={() => savePatch({ video_api_base_url: (draft.video_api_base_url || "").trim() })}
                          >
                            <Check size={14} /> ذخیره
                          </button>
                        </div>
                      </div>
                    )}

                    <div className="field">
                      <label>
                        کلید اختصاصی Video API
                        {draft.video_api_key_set && (
                          <span className="pill ok" style={{ marginRight: 8, padding: "1px 8px", fontSize: 11 }}>
                            ذخیره‌شده ({draft.video_api_key_hint || "••••"})
                          </span>
                        )}
                      </label>
                      <div className="row" style={{ flexWrap: "nowrap" }}>
                        <input
                          className="mono"
                          type="password"
                          value={videoApiKeyInput}
                          onChange={(e) => setVideoApiKeyInput(e.target.value)}
                          onKeyDown={(e) => e.key === "Enter" && saveVideoApiKey()}
                          placeholder={
                            draft.video_api_key_set
                              ? `کلید ذخیره شده (${draft.video_api_key_hint || "••••"}) — برای تغییر وارد کنید`
                              : "اختیاری؛ در حالت Gemini اگر خالی بماند از اکانت Gemini فعال استفاده می‌شود"
                          }
                        />
                        <button
                          type="button"
                          className="sm primary"
                          disabled={savingVideoKey || !videoApiKeyInput.trim()}
                          onClick={saveVideoApiKey}
                        >
                          {savingVideoKey ? <Loader2 size={13} className="spin" /> : <Key size={13} />}
                          ذخیره کلید
                        </button>
                        {draft.video_api_key_set && (
                          <button
                            type="button"
                            className="sm ghost"
                            style={{ color: "var(--bad)", whiteSpace: "nowrap" }}
                            disabled={savingVideoKey}
                            onClick={clearVideoApiKey}
                          >
                            <Trash2 size={13} /> پاک کردن کلید
                          </button>
                        )}
                      </div>
                    </div>

                    <div className="grid-3" style={{ display: "grid", gridTemplateColumns: "repeat(3, minmax(0, 1fr))", gap: 10 }}>
                      <div className="field" style={{ marginBottom: 0 }}>
                        <label>مدت ویدیو (۳ تا ۱۵ ثانیه)</label>
                        <input
                          type="number"
                          min={3}
                          max={15}
                          value={videoDurDraft}
                          onChange={(e) => setVideoDurDraft(e.target.value)}
                          onBlur={() => {
                            const parsed = Number(videoDurDraft);
                            const clamped = Math.max(3, Math.min(15, Math.round(Number.isFinite(parsed) && parsed > 0 ? parsed : draft.video_duration_sec ?? 5)));
                            setVideoDurDraft(String(clamped));
                            savePatch({ video_duration_sec: clamped });
                          }}
                        />
                      </div>
                      <div className="field" style={{ marginBottom: 0 }}>
                        <label>رزولوشن خروجی</label>
                        <select
                          value={draft.video_resolution || "720p"}
                          onChange={(e) =>
                            savePatch({ video_resolution: e.target.value as Settings["video_resolution"] })
                          }
                        >
                          <option value="360p">360p (سریع)</option>
                          <option value="720p">720p (استاندارد)</option>
                          <option value="1080p">1080p (Full HD)</option>
                        </select>
                      </div>
                      <div className="field" style={{ marginBottom: 0 }}>
                        <label>نسبت تصویر</label>
                        <select
                          value={draft.video_aspect_ratio || "16:9"}
                          onChange={(e) =>
                            savePatch({ video_aspect_ratio: e.target.value as Settings["video_aspect_ratio"] })
                          }
                        >
                          <option value="16:9">16:9 (افقی سینمایی)</option>
                          <option value="9:16">9:16 (عمودی / ریلز)</option>
                        </select>
                      </div>
                    </div>
                  </div>
                )}
              </div>

              {/* Collapsible Section 2: Dedicated Video Accounts (isolated from ChatGPT pool) */}
              <div className="collapsible-card">
                <button
                  type="button"
                  className="collapsible-head"
                  onClick={() => setVideoAccountsOpen((v) => !v)}
                  aria-expanded={videoAccountsOpen}
                >
                  <span className="row" style={{ gap: 8 }}>
                    <Users size={16} color="var(--accent)" />
                    <strong>اکانت‌های دستی ویدیو (ورود با مرورگر — مجزا از ChatGPT)</strong>
                    <span className="pill">{videoAccounts.length} اکانت</span>
                  </span>
                  {videoAccountsOpen ? <ChevronUp size={16} /> : <ChevronDown size={16} />}
                </button>

                {videoAccountsOpen && (
                  <div className="collapsible-body">
                    <div className="muted" style={{ fontSize: 12 }}>
                      هر اکانت ویدیو یک پروفایل کروم اختصاصی و جدا از صف تصویرسازی ChatGPT دارد. اکانت بسازید و با «ورود دستی» در سایت ویدیوساز (Flow / Seedance / سایت دلخواه) لاگین کنید تا نشست ذخیره بماند.
                    </div>

                    <div className="row" style={{ gap: 8 }}>
                      <input
                        type="text"
                        style={{ flex: 1, minWidth: 140 }}
                        placeholder="نام اکانت (مثلاً اکانت Flow اول)"
                        value={newVideoAcctName}
                        onChange={(e) => setNewVideoAcctName(e.target.value)}
                      />
                      <input
                        className="mono"
                        type="email"
                        style={{ flex: 1, minWidth: 160 }}
                        placeholder="ایمیل (اختیاری)"
                        value={newVideoAcctEmail}
                        onChange={(e) => setNewVideoAcctEmail(e.target.value)}
                      />
                      <select
                        style={{ width: 165 }}
                        value={newVideoAcctSite}
                        onChange={(e) => setNewVideoAcctSite(e.target.value)}
                      >
                        {(draft.video_web_sites || []).map((site) => (
                          <option key={site.id} value={site.id}>{site.name}</option>
                        ))}
                      </select>
                      <button
                        type="button"
                        className="sm primary"
                        disabled={addingVideoAcct || !newVideoAcctName.trim()}
                        onClick={handleAddVideoAccount}
                      >
                        {addingVideoAcct ? <Loader2 size={13} className="spin" /> : <UserPlus size={13} />}
                        افزودن اکانت
                      </button>
                    </div>

                    {videoAccounts.length === 0 ? (
                      <div className="muted" style={{ textAlign: "center", padding: 10, fontSize: 12.5 }}>
                        هنوز اکانت ویدیوی اختصاصی نساخته‌اید (به صورت پیش‌فرض از پروفایل عمومی Video Studio استفاده می‌شود).
                      </div>
                    ) : (
                      <div className="video-sites-list">
                        {videoAccounts.map((va) => {
                          const isAct = activeVideoAcctId === va.id;
                          return (
                            <div key={va.id} className="video-site-row">
                              <div className="row" style={{ gap: 9, minWidth: 0 }}>
                                <VideoSiteLogo siteId={va.site_id || draft.video_active_site_id} size={20} />
                                <div style={{ minWidth: 0 }}>
                                  <div className="row" style={{ gap: 6 }}>
                                    <strong style={{ fontSize: 13 }}>{va.name}</strong>
                                    {isAct && <span className="pill ok" style={{ fontSize: 11, padding: "1px 7px" }}>فعال</span>}
                                    {(va.has_saved_profile || va.logged_in === 1) && (
                                      <span className="pill" style={{ fontSize: 11, padding: "1px 7px" }}>نشست ذخیره ✓</span>
                                    )}
                                  </div>
                                  {va.email && (
                                    <div className="muted mono" style={{ fontSize: 11.5 }}>{va.email}</div>
                                  )}
                                </div>
                              </div>
                              <div className="row" style={{ gap: 6 }}>
                                <button
                                  type="button"
                                  className="sm primary"
                                  disabled={loggingVideoAcctId === va.id}
                                  onClick={() => handleLoginVideoAccount(va)}
                                >
                                  {loggingVideoAcctId === va.id ? <Loader2 size={13} className="spin" /> : <ExternalLink size={13} />}
                                  ورود دستی
                                </button>
                                {!isAct && (
                                  <button
                                    type="button"
                                    className="sm"
                                    onClick={() =>
                                      api
                                        .activateVideoAccount(va.id)
                                        .then(() => {
                                          reloadVideoAccounts();
                                          onChanged();
                                          onNotify(`اکانت ویدیو «${va.name}» فعال شد.`);
                                        })
                                        .catch((e) => onNotify(e.message, true))
                                    }
                                  >
                                    انتخاب
                                  </button>
                                )}
                                <button
                                  type="button"
                                  className="sm ghost"
                                  style={{ color: "var(--bad)" }}
                                  onClick={() =>
                                    api
                                      .deleteVideoAccount(va.id)
                                      .then(() => {
                                        reloadVideoAccounts();
                                        onChanged();
                                      })
                                      .catch((e) => onNotify(e.message, true))
                                  }
                                  title="حذف اکانت ویدیو"
                                >
                                  <Trash2 size={13} />
                                </button>
                              </div>
                            </div>
                          );
                        })}
                      </div>
                    )}
                  </div>
                )}
              </div>

              {/* Collapsible Section 3: Manual Browser Websites */}
              <div className="collapsible-card">
                <button
                  type="button"
                  className="collapsible-head"
                  onClick={() => setVideoSitesOpen((v) => !v)}
                  aria-expanded={videoSitesOpen}
                >
                  <span className="row" style={{ gap: 8 }}>
                    <VideoSiteLogo siteId={draft.video_active_site_id || "flow"} size={18} />
                    <strong>سایت‌های تولید ویدیو (حالت دستی مرورگر)</strong>
                    <span className="pill">{(draft.video_web_sites || []).length} سایت</span>
                  </span>
                  {videoSitesOpen ? <ChevronUp size={16} /> : <ChevronDown size={16} />}
                </button>

                {videoSitesOpen && (
                  <div className="collapsible-body">
                    <div className="grid-2">
                      <div className="field">
                        <label>سایت پیش‌فرض برای باز کردن</label>
                        <select
                          value={draft.video_active_site_id || "flow"}
                          onChange={(e) => savePatch({ video_active_site_id: e.target.value })}
                        >
                          {(draft.video_web_sites || []).map((site) => (
                            <option key={site.id} value={site.id}>
                              {site.name}
                            </option>
                          ))}
                        </select>
                      </div>
                      <div className="field">
                        <label>اکانت مرورگر پیش‌فرض ویدیو</label>
                        <select
                          value={activeVideoAcctId ?? ""}
                          onChange={(e) => {
                            const val = e.target.value ? Number(e.target.value) : 0;
                            api
                              .activateVideoAccount(val)
                              .then(() => {
                                reloadVideoAccounts();
                                onChanged();
                              })
                              .catch((err) => onNotify(err.message, true));
                          }}
                        >
                          <option value="">پروفایل عمومی ویدیو (Video Studio)</option>
                          {videoAccounts.map((va) => (
                            <option key={va.id} value={va.id}>
                              {va.name}{va.email ? ` (${va.email})` : ""}
                            </option>
                          ))}
                        </select>
                      </div>
                    </div>

                    <div className="video-sites-list">
                      {(draft.video_web_sites || []).map((site) => (
                        <div key={site.id} className="video-site-row">
                          <div className="row" style={{ gap: 10, minWidth: 0 }}>
                            <VideoSiteLogo siteId={site.id} url={site.url} size={22} />
                            <div style={{ minWidth: 0 }}>
                              <div className="row" style={{ gap: 6 }}>
                                <strong style={{ fontSize: 13 }}>{site.name}</strong>
                                {draft.video_active_site_id === site.id && (
                                  <span className="pill ok" style={{ fontSize: 11, padding: "1px 7px" }}>پیش‌فرض</span>
                                )}
                                {site.builtin && (
                                  <span className="pill" style={{ fontSize: 11, padding: "1px 7px" }}>داخلی</span>
                                )}
                              </div>
                              <div className="muted mono" style={{ fontSize: 11.5, overflow: "hidden", textOverflow: "ellipsis" }}>
                                {site.url}
                              </div>
                            </div>
                          </div>
                          <div className="row" style={{ gap: 6 }}>
                            <button
                              type="button"
                              className="sm"
                              disabled={openingSiteId === site.id}
                              onClick={() => {
                                setOpeningSiteId(site.id);
                                api
                                  .openVideoSite({ site_id: site.id, video_account_id: activeVideoAcctId })
                                  .then((r) => onNotify(`سایت در پروفایل «${r.profile_name}» باز شد.`))
                                  .catch((e) => onNotify(e.message, true))
                                  .finally(() => setOpeningSiteId(null));
                              }}
                            >
                              {openingSiteId === site.id ? <Loader2 size={13} className="spin" /> : <ExternalLink size={13} />}
                              باز کردن
                            </button>
                            {!site.builtin && (
                              <button
                                type="button"
                                className="sm ghost"
                                style={{ color: "var(--bad)" }}
                                title="حذف سایت سفارشی"
                                onClick={() => removeCustomVideoSite(site.id)}
                              >
                                <Trash2 size={13} />
                              </button>
                            )}
                          </div>
                        </div>
                      ))}
                    </div>

                    <div className="video-add-site-form">
                      <span className="muted" style={{ fontSize: 12, fontWeight: 600 }}>افزودن سایت سفارشی:</span>
                      <div className="row" style={{ gap: 8, marginTop: 6 }}>
                        <input
                          type="text"
                          style={{ flex: 1, minWidth: 140 }}
                          placeholder="نام سایت (مثلاً Runway / Kling)"
                          value={newSiteName}
                          onChange={(e) => setNewSiteName(e.target.value)}
                        />
                        <input
                          className="mono"
                          type="text"
                          style={{ flex: 2, minWidth: 200 }}
                          placeholder="https://..."
                          value={newSiteUrl}
                          onChange={(e) => setNewSiteUrl(e.target.value)}
                          onKeyDown={(e) => e.key === "Enter" && addCustomVideoSite()}
                        />
                        <button type="button" className="sm primary" onClick={addCustomVideoSite}>
                          <Plus size={14} /> افزودن سایت
                        </button>
                      </div>
                    </div>
                  </div>
                )}
              </div>
            </div>
          )}

          {tab === "rules" && (
            <>
              <div className="muted" style={{ marginBottom: 12 }}>
                بازخوردهای شما در گالری به‌طور خودکار اینجا ذخیره می‌شوند و هنگام دکوپاژ و ساخت تصویر به پرامپت اضافه می‌گردند.
              </div>
              <div className="row" style={{ marginBottom: 14 }}>
                <select style={{ width: 120 }} value={ruleType} onChange={(e) => setRuleType(e.target.value as "do" | "dont")}>
                  <option value="dont">نباید (Don't)</option>
                  <option value="do">باید (Do)</option>
                </select>
                <select style={{ width: 120 }} value={ruleScope} onChange={(e) => setRuleScope(e.target.value as "both" | "decoupage" | "image")}>
                  <option value="both">همه</option>
                  <option value="image">فقط تصویر</option>
                  <option value="decoupage">فقط دکوپاژ</option>
                </select>
                <input
                  style={{ flex: 1 }}
                  type="text"
                  placeholder="مثلاً: کاراکترها بیش از حد ریز نشوند"
                  value={ruleText}
                  onChange={(e) => setRuleText(e.target.value)}
                  onKeyDown={(e) => e.key === "Enter" && addRule()}
                />
                <button className="primary" onClick={addRule}><Plus size={15} /> افزودن</button>
              </div>

              {rules.length === 0 ? (
                <div className="muted" style={{ textAlign: "center", padding: 24 }}>هنوز قانونی ثبت نشده است.</div>
              ) : (
                rules.map((r) => (
                  <div key={r.id} className="toggle-row">
                    <div className="row" style={{ gap: 8 }}>
                      <span className={`pill ${r.type === "do" ? "ok" : "bad"}`}>
                        {r.type === "do" ? "باید" : "نباید"}
                      </span>
                      <span style={{ opacity: r.enabled ? 1 : 0.45 }}>{r.text}</span>
                      {r.weight > 1 && <span className="muted">(تکرار: {r.weight})</span>}
                    </div>
                    <div className="row" style={{ gap: 6 }}>
                      <label className="switch">
                        <input
                          type="checkbox"
                          checked={Boolean(r.enabled)}
                          onChange={(e) => api.editRule(r.id, { enabled: e.target.checked ? 1 : 0 }).then(() => project && api.getRules(project.id).then(setRules))}
                        />
                        <span className="slider" />
                      </label>
                      <button className="sm ghost" onClick={() => api.delRule(r.id).then(() => project && api.getRules(project.id).then(setRules))}>
                        <Trash2 size={14} />
                      </button>
                    </div>
                  </div>
                ))
              )}
            </>
          )}
        </div>
      </div>

      {zoomSampleImg && (
        <div className="lightbox" onClick={() => setZoomSampleImg(null)}>
          <img src={zoomSampleImg} alt="sample preview" onClick={(e) => e.stopPropagation()} />
          <button onClick={() => setZoomSampleImg(null)}>بستن</button>
        </div>
      )}
    </div>
  );
}
