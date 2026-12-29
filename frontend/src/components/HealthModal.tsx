import { useCallback, useEffect, useState } from "react";
import { Activity, AlertTriangle, CheckCircle2, Download, ExternalLink, Play, RefreshCw, Trash2, X, ZoomIn } from "lucide-react";
import { Account, api, DebugScreenshot, HealthInfo, QueueStatus } from "../api";
import { GeminiIcon, OpenAIIcon } from "./ProviderIcons";

interface Props {
  queue: QueueStatus | null;
  onClose: () => void;
  onRefresh: () => void;
  onNotify: (msg: string, isError?: boolean) => void;
}

export function HealthModal({ queue, onClose, onRefresh, onNotify }: Props) {
  const [health, setHealth] = useState<HealthInfo | null>(null);
  const [accounts, setAccounts] = useState<Account[]>([]);
  const [shots, setShots] = useState<DebugScreenshot[]>([]);
  const [errorsOnly, setErrorsOnly] = useState(false);
  const [zoomUrl, setZoomUrl] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  const load = useCallback(async () => {
    setBusy(true);
    try {
      const [h, s, ac] = await Promise.all([api.getHealth(), api.listDebugScreenshots(), api.getAccounts()]);
      setHealth(h);
      setShots(s.screenshots || []);
      setAccounts(ac.accounts || []);
    } catch (e: unknown) {
      onNotify((e as Error).message, true);
    } finally {
      setBusy(false);
    }
  }, [onNotify]);

  useEffect(() => {
    load();
  }, [load]);

  const rawLogs = queue?.log || [];
  const logs = (errorsOnly
    ? rawLogs.filter((l) => /خطا|ناموفق|محدودیت|CAPTCHA|متوقف|تایید/i.test(l))
    : rawLogs
  ).slice().reverse();

  async function clearShots() {
    try {
      const r = await api.clearDebugScreenshots();
      setShots([]);
      load();
      onNotify(`${r.removed} اسکرین‌شات خطا پاک شد.`);
    } catch (e: unknown) {
      onNotify((e as Error).message, true);
    }
  }

  return (
    <div className="backdrop" onClick={onClose}>
      <div className="modal" style={{ width: "min(900px, 100%)" }} onClick={(e) => e.stopPropagation()}>
        <div className="modal-head">
          <div className="row" style={{ gap: 8 }}>
            <Activity size={17} />
            <strong>گزارش زنده و سلامت سیستم</strong>
          </div>
          <div className="row" style={{ gap: 6 }}>
            <a
              className="btn-link sm"
              href="/api/debug/log"
              download="anim_studio_diag.log"
              title="دانلود گزارش کامل خطاها و لاگ سیستم (بدون کلیدهای محرمانه)"
            >
              <Download size={13} /> دانلود لاگ
            </a>
            <button className="sm" disabled={busy} onClick={load}>
              <RefreshCw size={13} className={busy ? "spin" : ""} /> بروزرسانی
            </button>
            <button className="sm ghost" onClick={onClose}>
              <X size={16} />
            </button>
          </div>
        </div>

        <div className="modal-body">
          {queue?.state === "paused" && queue.message && (
            <div className="banner warn" style={{ marginBottom: 16 }}>
              <div className="row" style={{ gap: 8 }}>
                <AlertTriangle size={16} />
                <span>{queue.message}</span>
              </div>
              <div className="row" style={{ gap: 6 }}>
                {queue.blocked_account_id && (
                  <button
                    className="sm primary"
                    onClick={() =>
                      api
                        .loginAccount(queue.blocked_account_id!)
                        .then((r) => {
                          onNotify(r.message);
                          onRefresh();
                        })
                        .catch((e) => onNotify(e.message, true))
                    }
                  >
                    <ExternalLink size={13} /> باز کردن مرورگر ({queue.blocked_account_name || "اکانت"})
                  </button>
                )}
                <button
                  className="sm"
                  onClick={() => api.resumeQueue().then(() => { onRefresh(); load(); })}
                >
                  <Play size={13} /> ادامه صف
                </button>
              </div>
            </div>
          )}

          {health && (
            <div className="grid-2" style={{ marginBottom: 18 }}>
              <div className="card" style={{ padding: 14, background: "var(--surface-subtle)" }}>
                <div className="spread" style={{ marginBottom: 4 }}>
                  <strong>دیتابیس و بکاپ</strong>
                  <span className={`pill ${health.db.ok ? "ok" : "bad"}`}>
                    <CheckCircle2 size={12} /> {health.db.ok ? "سالم" : "خطا"}
                  </span>
                </div>
                <div className="muted" style={{ fontSize: 12.5 }}>
                  {health.db.latest_backup
                    ? `بکاپ: ${health.db.latest_backup.name} (${Math.round(health.db.latest_backup.size / 1024)} KB)`
                    : "بدون بکاپ"}
                </div>
              </div>

              <div className="card" style={{ padding: 14, background: "var(--surface-subtle)" }}>
                <div className="spread" style={{ marginBottom: 4 }}>
                  <strong>مرورگر وب ({health.browser.channel})</strong>
                  <span className={`pill ${health.browser.ok ? "ok" : "bad"}`}>
                    {health.browser.ok ? "آماده" : "پیدا نشد"}
                  </span>
                </div>
                <div className="muted mono" style={{ fontSize: 11.5, overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap" }}>
                  {health.browser.executable || "Chrome/Edge پیدا نشد"}
                </div>
              </div>

              <div className="card" style={{ padding: 14, background: "var(--surface-subtle)" }}>
                <div className="spread" style={{ marginBottom: 4 }}>
                  <strong>استخر اکانت‌ها</strong>
                  <span className="pill">{health.accounts.enabled} از {health.accounts.total} فعال</span>
                </div>
                <div className="row" style={{ gap: 6, marginTop: 4 }}>
                  <span className="pill ok">وب واردشده: {health.accounts.web_logged_in}</span>
                  {health.accounts.limited > 0 && <span className="pill waiting">محدود: {health.accounts.limited}</span>}
                  {health.accounts.bot_check > 0 && <span className="pill bad">CAPTCHA: {health.accounts.bot_check}</span>}
                  {health.accounts.auth_error > 0 && <span className="pill bad">خطای ورود: {health.accounts.auth_error}</span>}
                </div>
              </div>

              <div className="card" style={{ padding: 14, background: "var(--surface-subtle)" }}>
                <div className="spread" style={{ marginBottom: 4 }}>
                  <strong>وضعیت صف و اسکرین‌شات‌ها</strong>
                  <span className={`pill ${queue?.state || "idle"}`}>{queue?.state || "idle"}</span>
                </div>
                <div className="muted" style={{ fontSize: 12.5 }}>
                  در صف: {queue?.counts?.queued ?? 0} · در حال ساخت: {queue?.counts?.running ?? 0} · خطای تصویری ثبت‌شده: {health.debug_screenshots}
                </div>
              </div>
            </div>
          )}

          {accounts.length > 0 && (() => {
            const totalAll = accounts.reduce((s, a) => s + (a.images_done ?? 0), 0);
            const sessAll = accounts.reduce((s, a) => s + (a.session_images ?? 0), 0);
            const maxVal = Math.max(1, ...accounts.map((a) => a.images_done ?? 0));
            const sorted = [...accounts].sort((a, b) => (b.images_done ?? 0) - (a.images_done ?? 0));
            return (
              <div className="acct-report-card" style={{ marginBottom: 18 }}>
                <div className="spread" style={{ gap: 8, marginBottom: 10 }}>
                  <strong style={{ fontSize: 13.5 }}>گزارش تولید تصویر هر اکانت</strong>
                  <div className="row" style={{ gap: 6 }}>
                    <span className="pill" style={{ fontSize: 11.5 }}>این دوره: {sessAll}</span>
                    <span className="pill ok" style={{ fontSize: 11.5, fontWeight: 700 }}>مجموع کل: {totalAll}</span>
                  </div>
                </div>
                <div className="acct-report-bars">
                  {sorted.map((a) => {
                    const done = a.images_done ?? 0;
                    const sess = a.session_images ?? 0;
                    const pct = totalAll > 0 ? Math.max(done > 0 ? 4 : 0, Math.round((done / maxVal) * 100)) : 0;
                    const share = totalAll > 0 ? Math.round((done / totalAll) * 100) : 0;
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
                          <span className="muted" style={{ fontSize: 11.5 }}>{sess} دوره</span>
                          <span className="acct-report-total">{done}</span>
                          <span className="muted" style={{ fontSize: 11, minWidth: 30, textAlign: "left" }} dir="ltr">{share}%</span>
                        </div>
                      </div>
                    );
                  })}
                </div>
              </div>
            );
          })()}

          <div className="spread" style={{ marginBottom: 8 }}>
            <strong>لاگ زنده صف ({logs.length})</strong>
            <div className="segmented">
              <button className={!errorsOnly ? "active" : ""} onClick={() => setErrorsOnly(false)}>همه رویدادها</button>
              <button className={errorsOnly ? "active" : ""} onClick={() => setErrorsOnly(true)}>فقط خطاها و هشدارها</button>
            </div>
          </div>
          <div
            className="card mono"
            style={{
              padding: 12,
              background: "var(--surface-input)",
              maxHeight: 220,
              overflowY: "auto",
              fontSize: 12,
              lineHeight: 1.7,
              marginBottom: 18,
              direction: "rtl",
              textAlign: "right",
            }}
          >
            {logs.length === 0 ? (
              <div className="muted">هنوز رویدادی در این نشست ثبت نشده است.</div>
            ) : (
              logs.map((line, i) => (
                <div
                  key={i}
                  style={{
                    padding: "2px 0",
                    borderBottom: "1px solid var(--border)",
                    color: /خطا|ناموفق|CAPTCHA/i.test(line)
                      ? "var(--bad)"
                      : /محدودیت|تلاش مجدد/i.test(line)
                      ? "var(--warn)"
                      : "var(--text-secondary)",
                  }}
                >
                  {line}
                </div>
              ))
            )}
          </div>

          <div className="spread" style={{ marginBottom: 10 }}>
            <strong>اسکرین‌شات‌های دیباگ خطا ({shots.length})</strong>
            {shots.length > 0 && (
              <button className="sm" onClick={clearShots}>
                <Trash2 size={13} /> پاکسازی همه
              </button>
            )}
          </div>
          {shots.length === 0 ? (
            <div className="muted" style={{ textAlign: "center", padding: 16 }}>
              هیچ اسکرین‌شات خطایی ثبت نشده است.
            </div>
          ) : (
            <div className="ref-grid">
              {shots.slice(0, 9).map((s) => (
                <div key={s.name} className="ref-box" style={{ cursor: "zoom-in" }} onClick={() => setZoomUrl(s.url)}>
                  <img src={s.url} alt={s.name} loading="lazy" />
                  <div className="spread" style={{ padding: "6px 8px", fontSize: 11.5 }}>
                    <span className="muted mono" style={{ overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap", maxWidth: "75%" }}>
                      {s.name}
                    </span>
                    <ZoomIn size={13} />
                  </div>
                </div>
              ))}
            </div>
          )}
        </div>
      </div>

      {zoomUrl && (
        <div className="lightbox" onClick={() => setZoomUrl(null)}>
          <img src={zoomUrl} alt="debug" onClick={(e) => e.stopPropagation()} />
          <button onClick={() => setZoomUrl(null)}>بستن</button>
        </div>
      )}
    </div>
  );
}
