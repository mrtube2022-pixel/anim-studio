import { useState } from "react";
import {
  Check,
  Copy,
  Download,
  Edit3,
  ExternalLink,
  FolderOpen,
  Pause,
  Pencil,
  Play,
  Search,
  Trash2,
  X,
} from "lucide-react";
import { api, Episode, EpisodeSummary } from "../api";

interface Props {
  episodes: EpisodeSummary[];
  activeId?: number | null;
  imagesPerPlan: number;
  onOpen: (ep: Episode) => void;
  onDeleted: (id: number) => void;
  onRefresh: () => void;
  onClose: () => void;
  onNotify: (msg: string, isError?: boolean) => void;
}

const STATUS_META: Record<string, { label: string; cls: string }> = {
  draft: { label: "پیش‌نویس", cls: "" },
  decoupaging: { label: "در حال دکوپاژ", cls: "running" },
  running: { label: "در حال تولید", cls: "running" },
  stopped: { label: "متوقف شده", cls: "stopped" },
  done: { label: "تکمیل شده", cls: "ok" },
  failed: { label: "دارای خطا", cls: "bad" },
};

export function EpisodesManager({
  episodes,
  activeId,
  imagesPerPlan,
  onOpen,
  onDeleted,
  onRefresh,
  onClose,
  onNotify,
}: Props) {
  const [query, setQuery] = useState("");
  const [statusFilter, setStatusFilter] = useState("all");
  const [deleteFiles, setDeleteFiles] = useState(false);
  const [editingId, setEditingId] = useState<number | null>(null);
  const [editName, setEditName] = useState("");
  const [confirmDelId, setConfirmDelId] = useState<number | null>(null);
  const [busyId, setBusyId] = useState<number | null>(null);

  const filtered = episodes.filter((ep) => {
    if (statusFilter !== "all" && ep.status !== statusFilter) return false;
    if (query.trim()) {
      const q = query.trim().toLowerCase();
      return (
        ep.name.toLowerCase().includes(q) ||
        (ep.date_label || "").toLowerCase().includes(q)
      );
    }
    return true;
  });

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

  return (
    <div className="backdrop" onClick={onClose}>
      <div className="modal" style={{ width: "min(1040px, 100%)" }} onClick={(e) => e.stopPropagation()}>
        <div className="modal-head">
          <div className="row">
            <strong>مدیریت قسمت‌ها ({episodes.length})</strong>
          </div>
          <button className="sm ghost" onClick={onClose}>
            <X size={16} />
          </button>
        </div>

        <div className="modal-body">
          <div className="spread" style={{ marginBottom: 14 }}>
            <div className="row" style={{ flex: 1, minWidth: 260 }}>
              <div style={{ position: "relative", flex: 1, minWidth: 180 }}>
                <Search
                  size={15}
                  style={{ position: "absolute", right: 11, top: "50%", transform: "translateY(-50%)", color: "var(--text-muted)" }}
                />
                <input
                  type="text"
                  placeholder="جستجو بر اساس نام یا تاریخ..."
                  value={query}
                  onChange={(e) => setQuery(e.target.value)}
                  style={{ paddingRight: 34 }}
                />
              </div>
              <select
                style={{ width: 165 }}
                value={statusFilter}
                onChange={(e) => setStatusFilter(e.target.value)}
              >
                <option value="all">همه وضعیت‌ها</option>
                <option value="draft">پیش‌نویس</option>
                <option value="running">در حال تولید</option>
                <option value="stopped">متوقف شده</option>
                <option value="done">تکمیل شده</option>
                <option value="failed">دارای خطا</option>
              </select>
            </div>

            <label className="row" style={{ gap: 6, cursor: "pointer", fontSize: 13 }}>
              <input
                type="checkbox"
                checked={deleteFiles}
                onChange={(e) => setDeleteFiles(e.target.checked)}
              />
              <span>حذف پوشه و تصاویر روی دیسک هنگام حذف قسمت</span>
            </label>
          </div>

          {filtered.length === 0 ? (
            <div className="muted" style={{ textAlign: "center", padding: 32 }}>
              قسمتی مطابق این فیلتر یافت نشد.
            </div>
          ) : (
            <div style={{ overflowX: "auto" }}>
              <table className="ep-table">
                <thead>
                  <tr>
                    <th>نام قسمت</th>
                    <th>تاریخ</th>
                    <th>وضعیت</th>
                    <th>پیشرفت</th>
                    <th>عملیات</th>
                  </tr>
                </thead>
                <tbody>
                  {filtered.map((ep) => {
                    const st = STATUS_META[ep.status] || { label: ep.status, cls: "" };
                    const isBusy = busyId === ep.id;
                    const plans = ep.plan_count ?? 0;
                    const imgs = ep.image_count ?? 0;
                    const done = ep.done_count ?? 0;
                    const approved = ep.approved_count ?? 0;
                    return (
                      <tr key={ep.id} className={activeId === ep.id ? "active-row" : undefined}>
                        <td>
                          {editingId === ep.id ? (
                            <div className="row" style={{ gap: 4, flexWrap: "nowrap" }}>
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
                                      onNotify("نام قسمت و پوشه خروجی به‌روزرسانی شد.");
                                    });
                                  } else if (e.key === "Escape") {
                                    setEditingId(null);
                                  }
                                }}
                                autoFocus
                                style={{ padding: "5px 8px", minWidth: 160 }}
                              />
                              <button
                                className="sm primary"
                                disabled={isBusy || !editName.trim()}
                                onClick={() =>
                                  runAction(ep.id, async () => {
                                    const updated = await api.renameEpisode(ep.id, editName.trim());
                                    setEditingId(null);
                                    onRefresh();
                                    if (activeId === ep.id) onOpen(updated);
                                    onNotify("نام قسمت و پوشه خروجی به‌روزرسانی شد.");
                                  })
                                }
                              >
                                <Check size={13} />
                              </button>
                              <button className="sm ghost" onClick={() => setEditingId(null)}>
                                <X size={13} />
                              </button>
                            </div>
                          ) : (
                            <div>
                              <strong style={{ cursor: "pointer" }} onClick={() => runAction(ep.id, async () => {
                                onOpen(await api.getEpisode(ep.id));
                                onClose();
                              })}>
                                {ep.name}
                              </strong>
                              {ep.audio_sec ? (
                                <div className="muted" style={{ fontSize: 12 }}>
                                  مدت نریشن: {ep.audio_sec} ثانیه
                                </div>
                              ) : null}
                            </div>
                          )}
                        </td>
                        <td style={{ whiteSpace: "nowrap" }} className="muted">
                          {ep.date_label}
                        </td>
                        <td>
                          <span className={`pill ${st.cls}`}>{st.label}</span>
                        </td>
                        <td style={{ whiteSpace: "nowrap", fontSize: 12.5 }}>
                          <div>{plans} پلان · {done}/{imgs} تصویر</div>
                          {approved > 0 && <div className="muted">{approved} تایید شده</div>}
                        </td>
                        <td>
                          <div className="row" style={{ gap: 5 }}>
                            <button
                              className="sm"
                              disabled={isBusy}
                              title="باز کردن قسمت"
                              onClick={() =>
                                runAction(ep.id, async () => {
                                  onOpen(await api.getEpisode(ep.id));
                                  onClose();
                                })
                              }
                            >
                              <ExternalLink size={13} /> باز کردن
                            </button>

                            <button
                              className="sm"
                              disabled={isBusy || ep.status === "running"}
                              title="تغییر نام قسمت و پوشه"
                              onClick={() => {
                                setEditingId(ep.id);
                                setEditName(ep.name);
                              }}
                            >
                              <Pencil size={13} />
                            </button>

                            {ep.status !== "draft" && ep.status !== "decoupaging" && (
                              <button
                                className="sm"
                                disabled={isBusy}
                                title="ویرایش دکوپاژ"
                                onClick={() =>
                                  runAction(ep.id, async () => {
                                    const drafted = await api.editEpisode(ep.id);
                                    onRefresh();
                                    onOpen(drafted);
                                    onClose();
                                  })
                                }
                              >
                                <Edit3 size={13} />
                              </button>
                            )}

                            {ep.status === "running" && (
                              <button
                                className="sm"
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
                                <Pause size={13} />
                              </button>
                            )}

                            {ep.status === "stopped" && (
                              <button
                                className="sm"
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
                                <Play size={13} />
                              </button>
                            )}

                            <button
                              className="sm"
                              disabled={isBusy}
                              title="کپی به قسمت جدید"
                              onClick={() =>
                                runAction(ep.id, async () => {
                                  const dup = await api.duplicateEpisode(ep.id);
                                  onRefresh();
                                  onOpen(dup);
                                  onClose();
                                  onNotify("کپی قسمت ساخته شد.");
                                })
                              }
                            >
                              <Copy size={13} />
                            </button>

                            <a
                              className="btn-link sm"
                              href={api.decoupageTxtUrl(ep.id)}
                              download
                              title="دانلود فایل متنی دکوپاژ"
                            >
                              <Download size={13} />
                            </a>

                            <button
                              className="sm"
                              disabled={isBusy}
                              title="باز کردن پوشه روی سیستم"
                              onClick={() =>
                                runAction(ep.id, async () => {
                                  const r = await api.openFolder(ep.id);
                                  if (!r.ok) onNotify(`مسیر پوشه: ${r.folder}`);
                                })
                              }
                            >
                              <FolderOpen size={13} />
                            </button>

                            {confirmDelId === ep.id ? (
                              <div className="row" style={{ gap: 4, flexWrap: "nowrap" }}>
                                <button
                                  className="sm bad-btn active"
                                  disabled={isBusy}
                                  onClick={() =>
                                    runAction(ep.id, async () => {
                                      await api.delEpisode(ep.id, deleteFiles);
                                      setConfirmDelId(null);
                                      onDeleted(ep.id);
                                      onRefresh();
                                      onNotify(deleteFiles ? "قسمت و پوشه فایل‌ها حذف شدند." : "قسمت از فهرست حذف شد.");
                                    })
                                  }
                                >
                                  تایید حذف
                                </button>
                                <button className="sm ghost" onClick={() => setConfirmDelId(null)}>
                                  لغو
                                </button>
                              </div>
                            ) : (
                              <button
                                className="sm ghost"
                                disabled={isBusy || ep.status === "running"}
                                title="حذف قسمت"
                                onClick={() => setConfirmDelId(ep.id)}
                              >
                                <Trash2 size={13} />
                              </button>
                            )}
                          </div>
                        </td>
                      </tr>
                    );
                  })}
                </tbody>
              </table>
            </div>
          )}
        </div>
      </div>
    </div>
  );
}
