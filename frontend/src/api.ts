export type VideoMode = "images_only" | "replace_with_videos" | "video_overlay";

export interface VideoSitePreset {
  id: string;
  name: string;
  url: string;
  builtin?: boolean;
}

export interface VideoAccount {
  id: number;
  name: string;
  email?: string | null;
  site_id?: string;
  profile_dir?: string | null;
  logged_in?: number;
  has_saved_profile?: boolean;
  last_used?: string | null;
  created_at?: string;
}

export type AspectRatioPreset = "16:9" | "9:16" | "1:1" | "4:3" | "3:4" | "21:9" | "custom";

export interface Settings {
  provider: "api" | "web" | "gemini" | "mock";
  images_per_plan: number;
  output_dir: string;
  date_calendar: "jalali" | "gregorian";
  retry_count: number;
  cooldown_minutes: number;
  auto_switch_account: boolean;
  auto_resume_after_limit: boolean;
  episode_single_account_lock?: boolean;
  api_text_model: string;
  api_image_model: string;
  api_image_quality: "low" | "medium" | "high" | "auto";
  api_image_size: string;
  gemini_text_model: string;
  gemini_image_model: string;
  gemini_image_size: "1K" | "2K" | "4K" | "8K";
  crop_16_9: boolean;
  active_account_api: number | null;
  active_account_web: number | null;
  active_account_gemini: number | null;
  web_browser_channel: string;
  web_temporary_chat: boolean;
  web_headless: boolean;
  web_image_timeout_sec: number;
  max_rules_injected: number;
  words_per_sec: number;
  parallel_workers: number;
  web_use_chatgpt_projects?: boolean;
  web_reuse_refs_in_chat?: boolean;
  free_stage_testing?: boolean;
  qa_enabled?: boolean;
  qa_auto_regen?: boolean;
  qa_min_score?: number;
  director_critic_pass?: boolean;
  font: "Vazirmatn" | "Yekan Bakh";
  premiere_version?: string;
  premiere_fps?: number;
  premiere_default_sec?: number;
  premiere_timing_mode?: "fixed" | "decoupage";
  premiere_auto_open?: boolean;
  video_api_provider?: "gemini" | "custom_http" | "mock";
  video_api_key?: string;
  video_api_key_set?: boolean;
  video_api_key_hint?: string | null;
  video_api_model?: string;
  video_api_base_url?: string;
  video_duration_sec?: number;
  video_resolution?: "360p" | "720p" | "1080p";
  video_aspect_ratio?: "16:9" | "9:16";
  video_web_sites?: VideoSitePreset[];
  video_active_site_id?: string;
  video_web_account_id?: number | null;
  video_active_account_id?: number | null;
  ui_show_account_switcher: boolean;
  ui_show_decoupage_editor: boolean;
  ui_show_images_per_plan: boolean;
  ui_show_output_path: boolean;
  ui_show_history: boolean;
  ui_show_image_source?: boolean;
}

export type DirectingStyle = "literal" | "balanced" | "ironic" | "smart";

export interface ChromeProfile {
  dir: string;
  name: string;
  email: string;
}

export interface Project {
  id: number;
  name: string;
  description: string;
  english_slug?: string;
  aspect_ratio?: AspectRatioPreset | string;
  width?: number;
  height?: number;
  output_dir: string;
  images_per_plan: number;
  crop_16_9: boolean;
  words_per_sec: number;
  allowed_accounts: number[];
  directing_style?: DirectingStyle;
  text_provider?: string | null;
  image_provider?: string | null;
  premiere_audio_mode?: "full" | "trim_to_video";
  cover_url?: string | null;
  cover_source?: "custom" | "latest_image" | "ref" | "none";
  sample_count?: number;
  has_style_playbook?: boolean;
  style_playbook?: string;
  style_playbook_enabled?: boolean;
  style_auto_grow?: boolean;
  style_playbook_updated_at?: string | null;
  created_at: string;
  episode_count: number;
  running_count: number;
  done_count: number;
  rule_count: number;
  has_prompt: boolean;
  refs: { slot: number; url: string }[];
}

export interface Assets {
  prompt: string;
  placeholder: string;
  refs: { slot: number; url: string }[];
  english_slug?: string;
  named_ref_files?: string[];
  chatgpt_sync?: {
    refs_hash: string;
    synced_accounts: number;
    total_tracked: number;
  };
  load_report: Record<string, unknown>;
  fonts: string[];
}

export interface SampleImage {
  id: number;
  sample_id: number;
  caption: string;
  plan_number: number | null;
  url: string;
}

export interface Sample {
  id: number;
  project_id?: number;
  title: string;
  narration_text: string;
  decoupage_text: string;
  narration_preview: string;
  decoupage_preview: string;
  preview: string;
  size: number;
  enabled: number;
  source_episode_id?: number | null;
  created_at: string;
  images: SampleImage[];
}

export interface ProjectStyle {
  project_id: number;
  style_playbook: string;
  style_playbook_enabled: boolean;
  style_auto_grow?: boolean;
  style_playbook_updated_at?: string | null;
  total_samples: number;
  enabled_samples: number;
  sample_images_count: number;
  samples_used?: number;
  images_used?: number;
  fallback_text_only?: boolean;
}

export interface Account {
  id: number;
  kind: "api" | "web" | "gemini";
  name: string;
  email?: string | null;
  profile_dir?: string | null;
  api_key_hint?: string | null;
  enabled: number;
  status: "ok" | "limited" | "auth_error" | "bot_check";
  cooldown_until?: string | null;
  priority: number;
  last_error?: string | null;
  images_done?: number;
  session_images?: number;
  limited_at?: string | null;
  logged_in?: number;
  watching_login?: boolean;
  has_saved_profile?: boolean;
  has_session_backup?: boolean;
  last_used?: string | null;
  busy?: boolean;
  source?: string;
  from_chrome?: boolean;
  health_score?: number;
  fail_count?: number;
  success_streak?: number;
  avg_gen_sec?: number;
  today_images?: number;
  avg_daily_images?: number;
  avg_cycle_images?: number;
  typical_capacity?: number;
  fill_pct?: number;
}

export interface Rule {
  id: number;
  type: "do" | "dont";
  scope: "both" | "decoupage" | "image";
  text: string;
  weight: number;
  enabled: number;
  created_at: string;
}

export interface PlanImage {
  id: number;
  idx: number;
  status: "pending" | "running" | "done" | "failed";
  review: "pending" | "approved" | "rejected";
  comment: string | null;
  error: string | null;
  version: number;
  url: string | null;
  updated_at?: string;
  qa_score?: number | null;
  qa_notes?: string;
  qa_provider?: string;
  qa_fix_hint?: string;
  regen_hint?: string;
  qa_retries?: number;
  account_id?: number | null;
  account_name?: string | null;
  chat_url?: string;
}

export interface PlanVideo {
  id: number;
  plan_id: number;
  idx: number;
  source_image_id?: number | null;
  source_type: "api" | "manual" | string;
  provider_name: string;
  prompt: string;
  path?: string | null;
  status: "pending" | "running" | "done" | "failed";
  selected: number;
  duration_sec?: number | null;
  error?: string | null;
  created_at: string;
  updated_at?: string | null;
  url: string | null;
}

export interface MatchedCharacterBadge {
  name: string;
  tag: string;
  scope: "episode" | "series" | "project" | string;
  kind: "character" | "object" | string;
}

export interface Plan {
  id?: number;
  number: number;
  start_sec: number | null;
  end_sec: number | null;
  narration: string;
  decoupage_text?: string;
  video_note?: string;
  selected_decoupages?: string;
  mood: string;
  director_note?: string;
  is_contrast?: number;
  frame_text: string;
  prompt_en?: string;
  status?: string;
  images?: PlanImage[];
  videos?: PlanVideo[];
  matched_characters?: MatchedCharacterBadge[];
}

export interface ExcelFilesInfo {
  decoupage_exists: boolean;
  prompts_exists: boolean;
  decoupage_name: string;
  prompts_name: string;
}

export interface ProjectAsset {
  id: number;
  project_id: number;
  kind: "character" | "object";
  scope?: "project";
  name: string;
  tag: string;
  english_tag: string;
  aliases?: string;
  description: string;
  auto_match?: boolean;
  url: string;
  created_at?: string;
}

export interface SeriesAsset {
  id: number;
  series_id: number;
  kind: "character" | "object";
  scope?: "series";
  name: string;
  tag: string;
  english_tag: string;
  aliases?: string;
  description: string;
  auto_match?: boolean;
  url: string;
  created_at?: string;
}

export interface Series {
  id: number;
  project_id: number;
  name: string;
  description: string;
  directing_style?: string;
  episode_count: number;
  next_episode_number: number;
  assets: SeriesAsset[];
  created_at?: string;
}

export interface EpisodeSummary {
  id: number;
  project_id?: number;
  series_id?: number | null;
  series_name?: string;
  episode_number?: number | null;
  name: string;
  date_label: string;
  status: string;
  mode: string;
  workflow_stage?: "decoupage" | "prompts" | "images";
  directing_style?: DirectingStyle;
  created_at: string;
  folder: string;
  audio_sec?: number | null;
  warning?: string | null;
  error?: string | null;
  plan_count?: number;
  image_count?: number;
  done_count?: number;
  approved_count?: number;
  failed_count?: number;
}

export interface PremiereInstall {
  version: string;
  file_version?: string;
  name: string;
  exe: string;
  source?: string;
}

export interface PremiereBridgeStatus {
  installed: boolean;
  connected: boolean;
  project_name: string;
  pending_count: number;
  last_result: { id: string; ok: boolean; message: string; ack_at: number } | null;
  extension_path: string;
}

export interface EpisodeCharacter {
  id: number;
  episode_id: number;
  kind?: "character" | "object";
  scope?: "episode" | "series" | "project";
  name: string;
  tag: string;
  english_tag: string;
  aliases?: string;
  description: string;
  auto_match?: boolean;
  url: string;
  created_at?: string;
}

export interface Episode extends EpisodeSummary {
  source_text: string;
  error: string | null;
  plans: Plan[];
  excel_files?: ExcelFilesInfo;
  audio_path?: string | null;
  audio_name?: string | null;
  audio_url?: string | null;
  audio_align_status?: "" | "running" | "done" | "error";
  audio_align_error?: string;
  smart_analysis?: string;
  visual_bible?: string;
  premiere_xml_exists?: boolean;
  series_assets?: SeriesAsset[];
  project_assets?: ProjectAsset[];
  characters?: EpisodeCharacter[];
}

export interface QueueWorker {
  worker: number;
  episode: string;
  episode_id: number;
  project_id?: number;
  project_name?: string;
  plan: number;
  image: number;
  account: string | null;
}

export interface QueueStatus {
  state: "idle" | "running" | "paused" | "waiting";
  message: string;
  wake_at: string | null;
  blocked_account_id?: number | null;
  blocked_account_name?: string | null;
  current: QueueWorker | null;
  workers: QueueWorker[];
  parallel: number;
  busy_accounts: number[];
  counts: Record<string, number>;
  log: string[];
}

export interface StorageInfo {
  path: string;
  total_gb: number;
  free_gb: number;
  used_pct: number;
  low_space: boolean;
  critical_space: boolean;
}

export interface LogStats {
  exists: boolean;
  size_bytes: number;
  recent_total: number;
  recent_errors: number;
  recent_warnings: number;
}

export interface HealthInfo {
  ok: boolean;
  status?: "ok" | "warning" | "critical";
  db: {
    ok: boolean;
    path: string;
    size_bytes?: number;
    latest_backup: { name: string; size: number; mtime: string } | null;
  };
  browser: {
    channel: string;
    executable: string | null;
    ok: boolean;
  };
  accounts: {
    total: number;
    enabled: number;
    web_logged_in: number;
    limited: number;
    auth_error: number;
    bot_check: number;
  };
  queue: {
    state: string;
    workers: number;
    blocked_account_id: number | null;
    blocked_account_name: string | null;
  };
  issues?: {
    critical: number;
    warning: number;
    total: number;
    failed_images: number;
    failed_jobs: number;
    stuck_jobs: number;
    episode_errors: number;
    video_errors?: number;
  };
  storage?: StorageInfo;
  log?: LogStats;
  ffmpeg_ok?: boolean;
  uptime_sec?: number;
  debug_screenshots: number;
  checked_at: string;
}

export interface ErrorCategory {
  code: string;
  label: string;
  severity: "critical" | "warning" | "info" | string;
  hint: string;
}

export interface DiagnosticItem {
  id: string;
  severity: "critical" | "warning" | "info";
  category: string;
  title: string;
  detail: string;
  action?: string | null;
  action_label?: string;
  target_id?: number | null;
  count?: number;
}

export interface FailedImageIssue {
  id: number;
  plan_id: number;
  episode_id: number;
  episode_name: string;
  project_id: number;
  project_name: string;
  plan_number: number;
  idx: number;
  status: string;
  version: number;
  error: string;
  qa_score?: number | null;
  qa_notes?: string;
  account_name?: string;
  updated_at?: string;
  error_category: ErrorCategory;
}

export interface ProblemAccountIssue {
  id: number;
  kind: "api" | "web" | "gemini" | string;
  name: string;
  email?: string;
  enabled: number;
  logged_in: number;
  status: string;
  health_score: number;
  fail_count: number;
  cooldown_until?: string | null;
  last_error: string;
  error_category: ErrorCategory;
}

export interface EpisodeIssue {
  id: number;
  project_id: number;
  project_name: string;
  name: string;
  status: string;
  workflow_stage: string;
  error: string;
  warning: string;
  audio_align_status: string;
  audio_align_error: string;
}

export interface FailedJobIssue {
  id: number;
  image_id: number;
  state: string;
  attempts: number;
  episode_id?: number | null;
  episode_name?: string;
  plan_number?: number | null;
  created_at?: string;
  error: string;
}

export interface VideoErrorIssue {
  id: number;
  plan_id: number;
  episode_id: number;
  episode_name: string;
  plan_number: number;
  provider_name: string;
  status: string;
  error: string;
  updated_at: string;
}

export interface DiagnosticsSummary {
  health_status: "ok" | "warning" | "critical";
  issue_counts: {
    critical: number;
    warning: number;
    info: number;
    total: number;
    failed_images: number;
    failed_jobs: number;
    stuck_jobs: number;
    problem_accounts: number;
    episode_errors: number;
    video_errors: number;
  };
  diagnostics: DiagnosticItem[];
  failed_images: FailedImageIssue[];
  problem_accounts: ProblemAccountIssue[];
  episode_issues: EpisodeIssue[];
  failed_jobs: FailedJobIssue[];
  video_errors: VideoErrorIssue[];
  system: {
    db_ok: boolean;
    db_size_bytes: number;
    latest_backup: { name: string; size: number; mtime: string } | null;
    log: LogStats;
    storage: StorageInfo;
    ffmpeg_ok: boolean;
    browser_ok: boolean;
    browser_channel: string;
    browser_executable: string | null;
    python_version: string;
    os: string;
    uptime_sec: number;
  };
  compact_report: string;
  checked_at: string;
}

export interface LogEntry {
  timestamp: string;
  level: "ERROR" | "WARN" | "INFO" | string;
  source: string;
  message: string;
  raw: string;
}

export interface DebugScreenshot {
  name: string;
  size: number;
  mtime: string;
  url: string;
  tag?: string;
  tag_label?: string;
  tag_hint?: string;
  account_id?: number | null;
}

async function req<T>(url: string, init?: RequestInit): Promise<T> {
  const res = await fetch(url, init);
  if (!res.ok) {
    let msg = `خطای ${res.status}`;
    try {
      const j = await res.json();
      if (j?.detail) msg = j.detail;
    } catch {
      /* ignore */
    }
    throw new Error(msg);
  }
  return res.json();
}

const json = (method: string, body?: unknown): RequestInit => ({
  method,
  headers: { "Content-Type": "application/json" },
  body: body !== undefined ? JSON.stringify(body) : undefined,
});

export const api = {
  listProjects: () => req<Project[]>("/api/projects"),
  getProject: (id: number) => req<Project>(`/api/projects/${id}`),
  createProject: (body: {
    name: string;
    description?: string;
    english_slug?: string;
    aspect_ratio?: string;
    width?: number;
    height?: number;
    output_dir?: string;
    images_per_plan?: number;
    crop_16_9?: boolean;
    words_per_sec?: number;
    allowed_accounts?: number[];
    directing_style?: DirectingStyle;
    style_auto_grow?: boolean;
    text_provider?: string | null;
    image_provider?: string | null;
    clone_from_id?: number | null;
  }) => req<Project>("/api/projects", json("POST", body)),
  updateProject: (
    id: number,
    body: {
      name?: string;
      description?: string;
      english_slug?: string;
      aspect_ratio?: string;
      width?: number;
      height?: number;
      output_dir?: string;
      images_per_plan?: number;
      crop_16_9?: boolean;
      words_per_sec?: number;
      allowed_accounts?: number[];
      directing_style?: DirectingStyle;
      style_auto_grow?: boolean;
      text_provider?: string | null;
      image_provider?: string | null;
    }
  ) => req<Project>(`/api/projects/${id}`, json("PUT", body)),
  deleteProject: (id: number) => req(`/api/projects/${id}`, { method: "DELETE" }),
  uploadProjectCover: (id: number, file: File) => {
    const fd = new FormData();
    fd.append("file", file);
    return req<Project>(`/api/projects/${id}/cover`, { method: "POST", body: fd });
  },
  deleteProjectCover: (id: number) => req<Project>(`/api/projects/${id}/cover`, { method: "DELETE" }),
  getProjectStyle: (id: number) => req<ProjectStyle>(`/api/projects/${id}/style`),
  updateProjectStyle: (id: number, body: { style_playbook?: string; style_playbook_enabled?: boolean; style_auto_grow?: boolean }) =>
    req<ProjectStyle>(`/api/projects/${id}/style`, json("PUT", body)),
  learnProjectStyle: (id: number, mode: "merge" | "replace" = "merge") =>
    req<ProjectStyle>(`/api/projects/${id}/learn_style`, json("POST", { mode })),

  getSettings: () => req<Settings>("/api/settings"),
  putSettings: (v: Partial<Settings> & { clear_video_api_key?: boolean }) => req<Settings>("/api/settings", json("PUT", v)),

  getAssets: (projectId = 1) => req<Assets>(`/api/assets?project_id=${projectId}`),
  putPrompt: (prompt: string, projectId = 1) => req("/api/assets/prompt", json("PUT", { prompt, project_id: projectId })),
  uploadRef: (slot: number, file: File, projectId = 1) => {
    const fd = new FormData();
    fd.append("file", file);
    return req(`/api/assets/ref/${slot}?project_id=${projectId}`, { method: "POST", body: fd });
  },
  deleteRef: (slot: number, projectId = 1) => req(`/api/assets/ref/${slot}?project_id=${projectId}`, { method: "DELETE" }),
  uploadFont: (file: File) => {
    const fd = new FormData();
    fd.append("file", file);
    return req<{ ok: boolean; name: string }>("/api/fonts", { method: "POST", body: fd });
  },

  getSamples: (projectId = 1) => req<Sample[]>(`/api/samples?project_id=${projectId}`),
  addSample: (opts: {
    projectId: number;
    title: string;
    narrationText?: string;
    decoupageText?: string;
    narrationFile?: File | null;
    decoupageFile?: File | null;
    images?: File[];
  }) => {
    const fd = new FormData();
    fd.append("title", opts.title);
    fd.append("narration_text", opts.narrationText || "");
    fd.append("decoupage_text", opts.decoupageText || "");
    fd.append("project_id", String(opts.projectId));
    if (opts.narrationFile) fd.append("narration_file", opts.narrationFile);
    if (opts.decoupageFile) fd.append("decoupage_file", opts.decoupageFile);
    for (const img of opts.images || []) fd.append("files", img);
    return req<Sample>("/api/samples", { method: "POST", body: fd });
  },
  importSampleFromEpisode: (episodeId: number) => req<Sample>(`/api/samples/from_episode/${episodeId}`, { method: "POST" }),
  updateSample: (sid: number, body: { title?: string; narration_text?: string; decoupage_text?: string; enabled?: number }) =>
    req<Sample>(`/api/samples/${sid}`, json("PUT", body)),
  addSampleImages: (sid: number, files: File[]) => {
    const fd = new FormData();
    for (const f of files) fd.append("files", f);
    return req<Sample>(`/api/samples/${sid}/images`, { method: "POST", body: fd });
  },
  deleteSampleImage: (imgId: number) => req<{ ok: boolean }>(`/api/sample_images/${imgId}`, { method: "DELETE" }),
  useSampleImageAs: (imgId: number, target: "cover" | "ref_1" | "ref_2" | "ref_3") =>
    req<{ ok: boolean; project?: Project }>(`/api/sample_images/${imgId}/use_as`, json("POST", { target })),
  delSample: (id: number) => req(`/api/samples/${id}`, { method: "DELETE" }),

  listChromeProfiles: () => req<{ profiles: ChromeProfile[] }>("/api/chrome_profiles"),
  getAccounts: () => req<{ accounts: Account[]; active: { api: number | null; web: number | null; gemini: number | null } }>("/api/accounts"),
  addAccount: (body: { kind: "api" | "web" | "gemini"; name: string; email?: string; api_key?: string; priority?: number; source?: string }) =>
    req<{ id: number }>("/api/accounts", json("POST", body)),
  webConnectAccount: (body: { name?: string; email?: string; account_id?: number; source?: string }) =>
    req<{ ok: boolean; account_id: number; port?: number; message: string }>("/api/accounts/web_connect", json("POST", body)),
  editAccount: (id: number, body: Record<string, unknown>) => req(`/api/accounts/${id}`, json("PUT", body)),
  delAccount: (id: number) => req(`/api/accounts/${id}`, { method: "DELETE" }),
  activateAccount: (id: number) => req(`/api/accounts/${id}/activate`, { method: "POST" }),
  loginAccount: (id: number) => req<{ ok: boolean; message: string }>(`/api/accounts/${id}/login`, { method: "POST" }),
  quickWebLogin: () => req<{ ok: boolean; message: string }>("/api/quick_web_login", { method: "POST" }),
  testAccount: (id: number) => req<{ ok: boolean; message: string }>(`/api/accounts/${id}/test`, { method: "POST" }),
  testAllAccounts: (kind?: "api" | "web" | "gemini") =>
    req<{
      results: { id: number; name: string; ok: boolean; message: string }[];
      ok_count: number;
      total: number;
    }>(`/api/accounts/test_all${kind ? `?kind=${kind}` : ""}`, { method: "POST" }),

  getRules: (projectId = 1) => req<Rule[]>(`/api/rules?project_id=${projectId}`),
  addRule: (body: { type: "do" | "dont"; scope: string; text: string; project_id?: number }) =>
    req("/api/rules", json("POST", body)),
  editRule: (id: number, body: Partial<Rule>) => req(`/api/rules/${id}`, json("PUT", body)),
  delRule: (id: number) => req(`/api/rules/${id}`, { method: "DELETE" }),

  listEpisodes: (projectId = 1) => req<EpisodeSummary[]>(`/api/episodes?project_id=${projectId}`),
  getEpisode: (id: number) => req<Episode>(`/api/episodes/${id}`),
  createEpisode: (body: {
    name: string;
    mode: "direct" | "narration";
    text: string;
    audio_sec?: number | null;
    project_id?: number;
    directing_style?: DirectingStyle;
    series_id?: number | null;
    episode_number?: number | null;
  }) => req<Episode>("/api/episodes", json("POST", body)),
  createQuickTestEpisode: (body: {
    project_id?: number;
    name?: string;
    target_stage?: number;
    prompt_text?: string;
  }) => req<Episode>("/api/episodes/quick_test", json("POST", body)),
  createEpisodeFromExcel: (
    projectId: number,
    name: string,
    file: File,
    opts?: { series_id?: number | null; episode_number?: number | null }
  ) => {
    const fd = new FormData();
    fd.append("project_id", String(projectId));
    fd.append("name", name);
    fd.append("file", file);
    if (opts?.series_id) fd.append("series_id", String(opts.series_id));
    if (opts?.episode_number) fd.append("episode_number", String(opts.episode_number));
    return req<Episode>("/api/episodes/from_excel", { method: "POST", body: fd });
  },
  renameEpisode: (id: number, name: string) => req<Episode>(`/api/episodes/${id}`, json("PUT", { name })),
  updateEpisode: (
    id: number,
    body: { name?: string; audio_sec?: number | null; series_id?: number | null; episode_number?: number | null }
  ) => req<Episode>(`/api/episodes/${id}`, json("PUT", body)),
  listSeries: (projectId = 1) => req<Series[]>(`/api/series?project_id=${projectId}`),
  createSeries: (body: { project_id?: number; name: string; description?: string; directing_style?: string }) =>
    req<Series>("/api/series", json("POST", body)),
  updateSeries: (id: number, body: { name?: string; description?: string; directing_style?: string }) =>
    req<Series>(`/api/series/${id}`, json("PUT", body)),
  deleteSeries: (id: number) => req<{ ok: boolean }>(`/api/series/${id}`, { method: "DELETE" }),
  uploadSeriesAsset: (
    sid: number,
    file: File,
    opts: { name: string; tag?: string; kind?: "character" | "object"; aliases?: string; description?: string; auto_match?: boolean }
  ) => {
    const fd = new FormData();
    fd.append("file", file);
    fd.append("name", opts.name);
    if (opts.tag) fd.append("tag", opts.tag);
    if (opts.kind) fd.append("kind", opts.kind);
    if (opts.aliases !== undefined) fd.append("aliases", opts.aliases);
    if (opts.description) fd.append("description", opts.description);
    if (opts.auto_match !== undefined) fd.append("auto_match", String(opts.auto_match));
    return req<Series>(`/api/series/${sid}/assets`, { method: "POST", body: fd });
  },
  updateSeriesAsset: (
    aid: number,
    body: { name?: string; tag?: string; kind?: "character" | "object"; aliases?: string; description?: string; auto_match?: boolean }
  ) => req<Series>(`/api/series_assets/${aid}`, json("PUT", body)),
  deleteSeriesAsset: (aid: number) => req<Series>(`/api/series_assets/${aid}`, { method: "DELETE" }),
  listProjectAssets: (pid: number) => req<ProjectAsset[]>(`/api/projects/${pid}/assets`),
  uploadProjectAsset: (
    pid: number,
    file: File,
    opts: { name: string; tag?: string; kind?: "character" | "object"; aliases?: string; description?: string; auto_match?: boolean }
  ) => {
    const fd = new FormData();
    fd.append("file", file);
    fd.append("name", opts.name);
    if (opts.tag) fd.append("tag", opts.tag);
    if (opts.kind) fd.append("kind", opts.kind);
    if (opts.aliases !== undefined) fd.append("aliases", opts.aliases);
    if (opts.description) fd.append("description", opts.description);
    if (opts.auto_match !== undefined) fd.append("auto_match", String(opts.auto_match));
    return req<ProjectAsset[]>(`/api/projects/${pid}/assets`, { method: "POST", body: fd });
  },
  bulkUploadProjectAssets: (pid: number, files: File[]) => {
    const fd = new FormData();
    for (const f of files) fd.append("files", f);
    return req<{ assets: ProjectAsset[]; added: number; skipped: number }>(
      `/api/projects/${pid}/assets/bulk`,
      { method: "POST", body: fd }
    );
  },
  updateProjectAsset: (
    aid: number,
    body: { name?: string; tag?: string; kind?: "character" | "object"; aliases?: string; description?: string; auto_match?: boolean }
  ) => req<ProjectAsset[]>(`/api/project_assets/${aid}`, json("PUT", body)),
  deleteProjectAsset: (aid: number) => req<ProjectAsset[]>(`/api/project_assets/${aid}`, { method: "DELETE" }),
  exportProjectAssetsPackUrl: (pid: number) => `/api/projects/${pid}/assets/export_pack`,
  importProjectAssetsPack: (pid: number, file: File) => {
    const fd = new FormData();
    fd.append("file", file);
    return req<{ assets: ProjectAsset[]; added: number; updated: number; skipped: number }>(
      `/api/projects/${pid}/assets/import_pack`,
      { method: "POST", body: fd }
    );
  },
  duplicateEpisode: (id: number) => req<Episode>(`/api/episodes/${id}/duplicate`, { method: "POST" }),
  editEpisode: (id: number) => req<Episode>(`/api/episodes/${id}/edit`, { method: "POST" }),
  stopEpisode: (id: number) => req<Episode>(`/api/episodes/${id}/stop`, { method: "POST" }),
  putPlans: (id: number, plans: Plan[]) => req<Episode>(`/api/episodes/${id}/plans`, json("PUT", plans)),
  setEpisodeStage: (id: number, stage: "decoupage" | "prompts") =>
    req<Episode>(`/api/episodes/${id}/stage`, json("POST", { stage })),
  generatePrompts: (
    id: number,
    body?: { feedback?: string; directing_style?: DirectingStyle }
  ) => req<Episode>(`/api/episodes/${id}/generate_prompts`, json("POST", body || {})),
  expandDecoupages: (id: number) =>
    req<Episode>(`/api/episodes/${id}/expand_decoupages`, { method: "POST" }),
  excelDownloadUrl: (id: number, stage: "decoupage" | "prompts") => `/api/episodes/${id}/excel?stage=${stage}`,
  openEpisodeExcel: (id: number, stage: "decoupage" | "prompts") =>
    req<{ ok: boolean; path: string }>(`/api/episodes/${id}/excel/open?stage=${stage}`, { method: "POST" }),
  syncEpisodeExcel: (id: number, stage: "decoupage" | "prompts") =>
    req<Episode>(`/api/episodes/${id}/excel/sync?stage=${stage}`, { method: "POST" }),
  importEpisodeExcel: (id: number, file: File, stage?: "decoupage" | "prompts") => {
    const fd = new FormData();
    fd.append("file", file);
    if (stage) fd.append("stage", stage);
    return req<Episode>(`/api/episodes/${id}/excel/import`, { method: "POST", body: fd });
  },
  redecoupageEpisode: (
    id: number,
    body: { feedback?: string; directing_style?: DirectingStyle; audio_sec?: number | null }
  ) => req<Episode>(`/api/episodes/${id}/redecoupage`, json("POST", body)),
  startEpisode: (id: number, images_per_plan?: number) =>
    req<Episode>(`/api/episodes/${id}/start`, json("POST", images_per_plan ? { images_per_plan } : {})),
  retryFailed: (id: number) => req<Episode>(`/api/episodes/${id}/retry_failed`, { method: "POST" }),
  delEpisode: (id: number, files = false) =>
    req(`/api/episodes/${id}${files ? "?files=1" : ""}`, { method: "DELETE" }),
  decoupageTxtUrl: (id: number) => `/api/episodes/${id}/decoupage.txt`,
  openFolder: (id: number) => req<{ ok: boolean; folder: string }>(`/api/open_folder/${id}`, { method: "POST" }),
  extractDocxText: (file: File) => {
    const fd = new FormData();
    fd.append("file", file);
    return req<{ text: string; filename: string }>("/api/text/extract_docx", { method: "POST", body: fd });
  },
  cleanScriptText: (text: string, mode: "direct" | "narration", project_id?: number) =>
    req<{ text: string; used_llm: boolean }>("/api/text/clean", json("POST", { text, mode, project_id })),
  splitNarrationDecoupage: (eid: number) =>
    req<{ episode: Episode; used_llm: boolean }>(`/api/episodes/${eid}/split_narration_decoupage`, { method: "POST" }),

  previewPrompt: (frame: string, projectId = 1) =>
    req<{ prompt: string }>(`/api/preview_prompt?frame=${encodeURIComponent(frame)}&project_id=${projectId}`),
  updatePlan: (
    planId: number,
    body: {
      narration?: string;
      decoupage_text?: string;
      video_note?: string;
      selected_decoupages?: string;
      frame_text?: string;
      prompt_en?: string;
      mood?: string;
      regenerate?: boolean;
    }
  ) => req<Episode>(`/api/plans/${planId}`, json("PUT", body)),
  listEpisodeCharacters: (eid: number) => req<EpisodeCharacter[]>(`/api/episodes/${eid}/characters`),
  uploadEpisodeCharacter: (
    eid: number,
    file: File,
    opts: { name: string; tag?: string; aliases?: string; description?: string; auto_match?: boolean }
  ) => {
    const fd = new FormData();
    fd.append("file", file);
    fd.append("name", opts.name);
    if (opts.tag) fd.append("tag", opts.tag);
    if (opts.aliases !== undefined) fd.append("aliases", opts.aliases);
    if (opts.description) fd.append("description", opts.description);
    if (opts.auto_match !== undefined) fd.append("auto_match", String(opts.auto_match));
    return req<Episode>(`/api/episodes/${eid}/characters`, { method: "POST", body: fd });
  },
  updateEpisodeCharacter: (
    cid: number,
    body: { name?: string; tag?: string; aliases?: string; description?: string; auto_match?: boolean }
  ) => req<Episode>(`/api/episode_characters/${cid}`, json("PUT", body)),
  deleteEpisodeCharacter: (cid: number) =>
    req<Episode>(`/api/episode_characters/${cid}`, { method: "DELETE" }),
  getProjectAgentMemory: (pid: number) =>
    req<{
      project_id: number;
      approved_count?: number;
      rejected_count?: number;
      qa_evaluated_count?: number;
      avg_qa_score?: number | null;
      updated_at?: string;
      [k: string]: unknown;
    }>(`/api/projects/${pid}/agent_memory`),
  getMcpConfig: () =>
    req<{ config: Record<string, unknown>; tools_count: number; tools: string[] }>("/api/mcp/config"),
  runImageQa: (iid: number) =>
    req<{ ok: boolean; qa: { score: number; notes: string; issues: string[]; provider: string } }>(
      `/api/images/${iid}/qa`,
      { method: "POST" }
    ),
  buildVisualBible: (eid: number) =>
    req<Episode>(`/api/episodes/${eid}/visual_bible`, { method: "POST" }),
  resetChatSync: (projectId = 1) =>
    req<{ ok: boolean; cleared: number }>(`/api/assets/reset_chat_sync?project_id=${projectId}`, { method: "POST" }),
  reviewImage: (
    id: number,
    review: "approved" | "rejected" | "pending",
    comment: string,
    opts?: {
      regenerate?: boolean;
      save_as_rule?: boolean;
      edit_current_image?: boolean;
      continuity_image_id?: number | null;
      continuity_plan_id?: number | null;
    }
  ) =>
    req<{
      ok: boolean;
      rule_id?: number | null;
      learned?: boolean;
      mcp_synced?: boolean;
      regenerating?: boolean;
      fix_hint?: string;
      continuity_ref_used?: boolean;
    }>(
      `/api/images/${id}/review`,
      json("POST", { review, comment, ...(opts || {}) })
    ),
  openImageChat: (iid: number) =>
    req<{ ok: boolean; url: string; exact_chat?: boolean; account_name: string }>(`/api/images/${iid}/open_chat`, { method: "POST" }),
  regenerateImage: (id: number, fix_hint?: string, user_feedback?: string) =>
    req(
      `/api/images/${id}/regenerate`,
      user_feedback
        ? json("POST", { user_feedback })
        : fix_hint
        ? json("POST", { fix_hint })
        : { method: "POST" }
    ),

  getQueue: () => req<QueueStatus>("/api/queue"),
  pauseQueue: () => req<QueueStatus>("/api/queue/pause", { method: "POST" }),
  resumeQueue: () => req<QueueStatus>("/api/queue/resume", { method: "POST" }),

  getHealth: () => req<HealthInfo>("/api/health"),
  getDebugSummary: () => req<DiagnosticsSummary>("/api/debug/summary"),
  getDebugLogs: (opts?: { level?: string; q?: string; source?: string; limit?: number }) => {
    const params = new URLSearchParams();
    if (opts?.level) params.set("level", opts.level);
    if (opts?.q) params.set("q", opts.q);
    if (opts?.source) params.set("source", opts.source);
    if (opts?.limit) params.set("limit", String(opts.limit));
    const qs = params.toString();
    return req<{ entries: LogEntry[]; stats: LogStats }>(`/api/debug/logs${qs ? `?${qs}` : ""}`);
  },
  clearDebugLogs: () => req<{ ok: boolean; cleared_bytes: number }>("/api/debug/logs", { method: "DELETE" }),
  listDebugScreenshots: () => req<{ screenshots: DebugScreenshot[] }>("/api/debug/screenshots"),
  deleteDebugScreenshot: (name: string) =>
    req<{ ok: boolean; name: string }>(`/api/debug/screenshots/${encodeURIComponent(name)}`, { method: "DELETE" }),
  clearDebugScreenshots: () => req<{ ok: boolean; removed: number }>("/api/debug/screenshots", { method: "DELETE" }),
  retryAllFailed: (episode_id?: number) =>
    req<{ ok: boolean; retried: number }>(
      "/api/debug/retry_all_failed",
      json("POST", episode_id !== undefined ? { episode_id } : {})
    ),
  clearFailedJobs: () =>
    req<{ ok: boolean; deleted_failed: number; recovered_stuck: number }>("/api/debug/clear_failed_jobs", {
      method: "POST",
    }),
  resetDebugAccount: (aid: number) =>
    req<{ ok: boolean; account_id: number; name: string }>(`/api/debug/reset_account/${aid}`, { method: "POST" }),
  clearEpisodeErrors: (eid: number) =>
    req<{ ok: boolean; episode_id: number }>(`/api/debug/clear_episode_errors/${eid}`, { method: "POST" }),
  backupNow: () =>
    req<{ ok: boolean; path: string; latest_backup: { name: string; size: number; mtime: string } | null }>(
      "/api/debug/backup_now",
      { method: "POST" }
    ),
  pickFolder: (initial_dir?: string, title?: string) =>
    req<{ ok: boolean; cancelled: boolean; path: string | null }>("/api/system/pick_folder", json("POST", { initial_dir, title })),
  openPath: (path: string) =>
    req<{ ok: boolean; path: string; folder: string }>("/api/system/open_folder", json("POST", { path })),

  getPremiereInfo: () =>
    req<{ installations: PremiereInstall[]; preferred: string; bridge: PremiereBridgeStatus }>("/api/system/premiere"),
  installPremierePlugin: () =>
    req<{ ok: boolean; installed: boolean; path: string; debug_mode: boolean; bridge: PremiereBridgeStatus }>(
      "/api/system/premiere/install_plugin",
      { method: "POST" }
    ),
  uploadEpisodeAudio: (eid: number, file: File, opts?: { duration_sec?: number | null; auto_retime?: boolean }) => {
    const fd = new FormData();
    fd.append("file", file);
    if (opts?.duration_sec && opts.duration_sec > 0) fd.append("duration_sec", String(opts.duration_sec));
    if (opts?.auto_retime !== undefined) fd.append("auto_retime", opts.auto_retime ? "true" : "false");
    return req<Episode>(`/api/episodes/${eid}/audio`, { method: "POST", body: fd });
  },
  deleteEpisodeAudio: (eid: number) =>
    req<Episode>(`/api/episodes/${eid}/audio`, { method: "DELETE" }),
  alignEpisodeAudio: (eid: number) =>
    req<Episode>(`/api/episodes/${eid}/align_audio`, { method: "POST" }),
  premiereXmlUrl: (
    eid: number,
    fps?: number,
    defaultSec?: number,
    timingMode?: "fixed" | "decoupage",
    videoMode?: VideoMode
  ) => {
    const params = new URLSearchParams();
    if (fps) params.set("fps", String(fps));
    if (defaultSec) params.set("default_sec", String(defaultSec));
    if (timingMode) params.set("timing_mode", timingMode);
    if (videoMode) params.set("video_mode", videoMode);
    const q = params.toString();
    return `/api/episodes/${eid}/premiere/xml${q ? `?${q}` : ""}`;
  },
  revealPremiereXml: (
    eid: number,
    body?: { fps?: number; default_sec?: number; timing_mode?: "fixed" | "decoupage"; video_mode?: VideoMode }
  ) =>
    req<{ ok: boolean; xml_path: string; folder: string }>(`/api/episodes/${eid}/premiere/reveal`, json("POST", body || {})),
  openInPremiere: (
    eid: number,
    body?: { version?: string; fps?: number; default_sec?: number; timing_mode?: "fixed" | "decoupage"; video_mode?: VideoMode }
  ) =>
    req<{
      ok: boolean;
      launched: boolean;
      mode?: string;
      job_id?: string;
      message?: string;
      version: string;
      name: string;
      exe: string;
      xml_path: string;
      bridge?: PremiereBridgeStatus;
      summary: {
        plans_included: number;
        images_included: number;
        videos_included?: number;
        tracks: number;
        duration_sec: number;
        fps: number;
        has_audio: boolean;
        timing_mode?: string;
        video_mode?: VideoMode;
        xml_name: string;
      };
    }>(`/api/episodes/${eid}/premiere/open`, json("POST", body || {})),

  // Stage 5: Dedicated Video Accounts (isolated from ChatGPT image pool)
  getVideoAccounts: () => req<{ accounts: VideoAccount[]; active_id: number | null }>("/api/video_accounts"),
  createVideoAccount: (body: { name: string; email?: string; site_id?: string }) =>
    req<VideoAccount>("/api/video_accounts", json("POST", body)),
  updateVideoAccount: (id: number, body: { name?: string; email?: string; site_id?: string }) =>
    req<VideoAccount>(`/api/video_accounts/${id}`, json("PUT", body)),
  deleteVideoAccount: (id: number) => req<{ ok: boolean }>(`/api/video_accounts/${id}`, { method: "DELETE" }),
  activateVideoAccount: (id: number) => req<{ ok: boolean; active_id: number | null }>(`/api/video_accounts/${id}/activate`, { method: "POST" }),
  loginVideoAccount: (id: number, body?: { site_id?: string; url?: string }) =>
    req<{ ok: boolean; url: string; port: number; profile_name: string; message: string; account: VideoAccount }>(
      `/api/video_accounts/${id}/login`,
      json("POST", body || {})
    ),

  // Stage 5: AI Video Generation & Guided Manual Web Workflow
  openVideoSite: (body?: { site_id?: string; url?: string; account_id?: number | null; video_account_id?: number | null }) =>
    req<{ ok: boolean; url: string; port: number; profile_name: string }>("/api/system/video/open_site", json("POST", body || {})),
  uploadPlanTestImage: (planId: number, file: File) => {
    const fd = new FormData();
    fd.append("file", file);
    return req<{ ok: boolean; image_id: number; episode: Episode }>(`/api/plans/${planId}/images/upload`, {
      method: "POST",
      body: fd,
    });
  },
  generatePlanVideo: (
    planId: number,
    body?: {
      prompt?: string;
      source_image_id?: number | null;
      duration_sec?: number | null;
      resolution?: string | null;
      aspect_ratio?: string | null;
    }
  ) =>
    req<{ ok: boolean; video: PlanVideo; episode: Episode }>(`/api/plans/${planId}/videos/generate`, json("POST", body || {})),
  uploadPlanVideo: (
    planId: number,
    file: File,
    opts?: { source_image_id?: number | null; provider_name?: string; prompt?: string }
  ) => {
    const fd = new FormData();
    fd.append("file", file);
    if (opts?.source_image_id !== undefined && opts.source_image_id !== null) {
      fd.append("source_image_id", String(opts.source_image_id));
    }
    if (opts?.provider_name) fd.append("provider_name", opts.provider_name);
    if (opts?.prompt) fd.append("prompt", opts.prompt);
    return req<{ ok: boolean; video: PlanVideo; episode: Episode }>(`/api/plans/${planId}/videos/upload`, {
      method: "POST",
      body: fd,
    });
  },
  videoFileUrl: (vid: number) => `/api/videos/${vid}/file?v=${vid}`,
  selectPlanVideo: (vid: number) => req<Episode>(`/api/videos/${vid}/select`, { method: "POST" }),
  deletePlanVideo: (vid: number) => req<Episode>(`/api/videos/${vid}`, { method: "DELETE" }),
  revealPlanVideo: (vid: number) => req<{ ok: boolean; path: string }>(`/api/videos/${vid}/reveal`, { method: "POST" }),
  sendVideoToPremiere: (
    vid: number,
    body?: { action?: "replace" | "add"; version?: string; fps?: number; default_sec?: number; timing_mode?: "fixed" | "decoupage" }
  ) =>
    req<{
      ok: boolean;
      launched?: boolean;
      mode?: string;
      action?: "replace" | "add";
      job_id?: string;
      message?: string;
      name?: string;
      xml_path?: string;
      bridge?: PremiereBridgeStatus;
      episode: Episode;
    }>(`/api/videos/${vid}/premiere`, json("POST", body || {})),
  revealImage: (iid: number) => req<{ ok: boolean; path: string }>(`/api/images/${iid}/reveal`, { method: "POST" }),
};
