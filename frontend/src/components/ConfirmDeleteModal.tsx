import { useState } from "react";
import { AlertTriangle, Trash2, X } from "lucide-react";

interface Props {
  title: string;
  itemLabel?: string;
  extraWarning?: string;
  steps?: 1 | 2;
  busy?: boolean;
  optionLabel?: string;
  optionChecked?: boolean;
  onOptionChange?: (checked: boolean) => void;
  onConfirm: () => void | Promise<void>;
  onCancel: () => void;
}

export function ConfirmDeleteModal({
  title,
  itemLabel = "قسمت",
  extraWarning,
  steps = 2,
  busy = false,
  optionLabel,
  optionChecked = false,
  onOptionChange,
  onConfirm,
  onCancel,
}: Props) {
  const [step, setStep] = useState<1 | 2>(steps === 1 ? 2 : 1);

  return (
    <div className="backdrop" style={{ zIndex: 1200 }} onClick={onCancel}>
      <div
        className="modal"
        style={{ width: "min(460px, 100%)", borderColor: step === 2 ? "var(--bad)" : undefined }}
        onClick={(e) => e.stopPropagation()}
      >
        <div className="modal-head">
          <div className="row" style={{ gap: 8, color: step === 2 ? "var(--bad)" : "var(--warn)" }}>
            <AlertTriangle size={17} />
            <strong>
              {step === 1 ? `تایید اول حذف ${itemLabel}` : `تایید نهایی حذف ${itemLabel}`}
            </strong>
          </div>
          <button type="button" className="sm ghost" onClick={onCancel} disabled={busy}>
            <X size={16} />
          </button>
        </div>

        <div className="modal-body" style={{ display: "flex", flexDirection: "column", gap: 14 }}>
          {step === 1 ? (
            <div style={{ fontSize: 13.5, lineHeight: 1.8 }}>
              آیا از حذف {itemLabel} <strong>«{title}»</strong> مطمئن هستید؟
            </div>
          ) : (
            <div
              className="banner error"
              style={{ flexDirection: "column", alignItems: "flex-start", gap: 6, margin: 0 }}
            >
              <strong style={{ fontSize: 13.5 }}>
                هشدار نهایی: این عملیات قابل بازگشت نیست.
              </strong>
              <span style={{ fontSize: 13, lineHeight: 1.7 }}>
                {itemLabel} <strong>«{title}»</strong> برای همیشه حذف می‌شود.
                {extraWarning ? ` ${extraWarning}` : ""}
              </span>
            </div>
          )}

          {optionLabel && onOptionChange && (
            <label className="row" style={{ gap: 7, cursor: "pointer", fontSize: 12.5 }}>
              <input
                type="checkbox"
                checked={optionChecked}
                onChange={(e) => onOptionChange(e.target.checked)}
              />
              <span>{optionLabel}</span>
            </label>
          )}

          <div className="spread" style={{ gap: 8 }}>
            <button type="button" className="sm" onClick={onCancel} disabled={busy}>
              انصراف
            </button>
            {step === 1 ? (
              <button
                type="button"
                className="sm"
                style={{ borderColor: "var(--warn)", color: "var(--warn)", fontWeight: 700 }}
                onClick={() => setStep(2)}
              >
                ادامه (تایید اول)
              </button>
            ) : (
              <button
                type="button"
                className="sm bad-btn active"
                disabled={busy}
                onClick={onConfirm}
              >
                <Trash2 size={14} /> حذف قطعی
              </button>
            )}
          </div>
        </div>
      </div>
    </div>
  );
}
