import React, { useEffect, useId, useState } from "react";

interface IconProps {
  size?: number;
  className?: string;
  style?: React.CSSProperties;
}

/** Transparent-background OpenAI / ChatGPT geometric blossom logo. */
export function OpenAIIcon({ size = 14, className = "", style }: IconProps) {
  return (
    <svg
      width={size}
      height={size}
      viewBox="0 0 24 24"
      fill="currentColor"
      className={className}
      style={{ display: "inline-block", flexShrink: 0, ...style }}
      aria-hidden="true"
    >
      <path d="M22.282 9.821a5.985 5.985 0 0 0-.516-4.91 6.046 6.046 0 0 0-6.51-2.9A6.065 6.065 0 0 0 4.981 4.18a5.985 5.985 0 0 0-3.998 2.9 6.046 6.046 0 0 0 .743 7.097 5.98 5.98 0 0 0 .51 4.911 6.051 6.051 0 0 0 6.515 2.9A5.985 5.985 0 0 0 13.26 24a6.056 6.056 0 0 0 5.772-4.206 5.99 5.99 0 0 0 3.997-2.9 6.056 6.056 0 0 0-.747-7.073zM13.26 22.43a4.476 4.476 0 0 1-2.876-1.04l.141-.081 4.779-2.758a.795.795 0 0 0 .392-.681v-6.737l2.02 1.168a.071.071 0 0 1 .038.052v5.583a4.504 4.504 0 0 1-4.494 4.494zM3.6 18.304a4.47 4.47 0 0 1-.535-3.014l.142.085 4.783 2.759a.771.771 0 0 0 .78 0l5.843-3.369v2.332a.08.08 0 0 1-.033.062L9.74 19.95a4.5 4.5 0 0 1-6.14-1.646zM2.34 7.896a4.485 4.485 0 0 1 2.366-1.973V11.6a.766.766 0 0 0 .388.676l5.815 3.355-2.02 1.168a.076.076 0 0 1-.071 0l-4.83-2.786A4.504 4.504 0 0 1 2.34 7.896zm16.597 3.855l-5.833-3.387L15.119 7.2a.076.076 0 0 1 .071 0l4.83 2.791a4.494 4.494 0 0 1-.676 8.105v-5.678a.79.79 0 0 0-.407-.667zm2.01-3.023l-.141-.085-4.774-2.782a.776.776 0 0 0-.785 0L9.409 9.23V6.897a.066.066 0 0 1 .028-.061l4.83-2.787a4.5 4.5 0 0 1 6.68 4.66zm-12.64 4.135l-2.02-1.164a.08.08 0 0 1-.038-.057V6.075a4.5 4.5 0 0 1 7.375-3.453l-.142.08L8.704 5.46a.795.795 0 0 0-.393.681zm1.097-2.365l2.602-1.5 2.607 1.5v2.999l-2.597 1.5-2.607-1.5z" />
    </svg>
  );
}

/** Transparent-background Google Gemini 4-point sparkle logo. */
export function GeminiIcon({ size = 14, className = "", style }: IconProps) {
  return (
    <svg
      width={size}
      height={size}
      viewBox="0 0 24 24"
      fill="currentColor"
      className={className}
      style={{ display: "inline-block", flexShrink: 0, ...style }}
      aria-hidden="true"
    >
      <path d="M12 1C12.35 7.45 16.55 11.65 23 12C16.55 12.35 12.35 16.55 12 23C11.65 16.55 7.45 12.35 1 12C7.45 11.65 11.65 7.45 12 1Z" />
    </svg>
  );
}

/** Transparent-background Nano Banana (Google Gemini Image) logo: curved banana + Gemini 4-point sparkle. */
export function NanoBananaIcon({ size = 14, className = "", style }: IconProps) {
  return (
    <svg
      width={size}
      height={size}
      viewBox="0 0 24 24"
      fill="currentColor"
      className={className}
      style={{ display: "inline-block", flexShrink: 0, ...style }}
      aria-hidden="true"
    >
      {/* Sleek curved banana silhouette */}
      <path d="M19.8 3.2c.7.2.9 1 .6 1.8-.3.7-.7 1.4-.4 2.2.8 2.4.7 5.7-.9 8.7-1.9 3.6-5.5 6-10.3 6.1-2.6.1-5-.7-6.3-2-.7-.7-.4-1.8.6-2 2.4-.5 4.8-1.4 7-3.1 2.9-2.2 5-5.5 6.4-9.5.3-.9.9-1.9 1.9-2.2.5-.2 1-.1 1.4 0z" />
      {/* Gemini 4-point sparkle accent */}
      <path d="M7.2 2.2c.2 2.4 1.6 3.8 4 4-2.4.2-3.8 1.6-4 4-.2-2.4-1.6-3.8-4-4 2.4-.2 3.8-1.6 4-4z" />
    </svg>
  );
}

export function ProviderMark({
  provider,
  size = 14,
  showLabel = true,
  className = "",
}: {
  provider: string;
  size?: number;
  showLabel?: boolean;
  className?: string;
}) {
  if (provider === "gemini") {
    return (
      <span className={className} dir="ltr" style={{ display: "inline-flex", alignItems: "center", gap: 6 }}>
        <NanoBananaIcon size={size} />
        {showLabel && <span>Nano Banana</span>}
      </span>
    );
  }
  if (provider === "mock") {
    return (
      <span className={className} dir="ltr" style={{ display: "inline-flex", alignItems: "center", gap: 6 }}>
        {showLabel && <span>Mock</span>}
      </span>
    );
  }
  return (
    <span className={className} dir="ltr" style={{ display: "inline-flex", alignItems: "center", gap: 6 }}>
      <OpenAIIcon size={size} />
      {showLabel && <span>GPT Image</span>}
    </span>
  );
}

/** Iconic Google Chrome colorful vector badge for Chrome-imported accounts. */
export function ChromeIcon({ size = 14, className = "", style }: IconProps) {
  return (
    <svg
      width={size}
      height={size}
      viewBox="0 0 24 24"
      fill="none"
      className={className}
      style={{ display: "inline-block", flexShrink: 0, ...style }}
      aria-hidden="true"
    >
      <circle cx="12" cy="12" r="10.5" fill="#fff" />
      <path d="M12 1.5A10.5 10.5 0 0 1 21.1 6.75H12a5.25 5.25 0 0 0-4.55 2.62L3.53 5.25A10.48 10.48 0 0 1 12 1.5Z" fill="#EA4335" />
      <path d="M3.53 5.25 7.45 9.37A5.25 5.25 0 0 0 12 17.25l-3.92 4.12A10.5 10.5 0 0 1 3.53 5.25Z" fill="#34A853" />
      <path d="M21.1 6.75A10.5 10.5 0 0 1 8.08 21.37L12 17.25a5.25 5.25 0 0 0 4.55-7.88L21.1 6.75Z" fill="#FBBC05" />
      <circle cx="12" cy="12" r="4.3" fill="#4285F4" stroke="#fff" strokeWidth="1.4" />
    </svg>
  );
}

/** Google Flow / Veo video generator logo. */
export function FlowVideoIcon({ size = 16, className = "", style }: IconProps) {
  const gradId = useId();
  return (
    <svg
      width={size}
      height={size}
      viewBox="0 0 24 24"
      fill="none"
      className={className}
      style={{ display: "inline-block", flexShrink: 0, ...style }}
      aria-hidden="true"
    >
      <defs>
        <linearGradient id={gradId} x1="2" y1="2" x2="22" y2="22" gradientUnits="userSpaceOnUse">
          <stop offset="0%" stopColor="#4285F4" />
          <stop offset="50%" stopColor="#00C4B4" />
          <stop offset="100%" stopColor="#34A853" />
        </linearGradient>
      </defs>
      <rect x="2" y="2" width="20" height="20" rx="6" fill={`url(#${gradId})`} />
      <path d="M7.5 15.5c1.8-4.2 3.8-6.8 9-7.5-1.3 2.5-1.9 4.2-2.2 6.5-1.8-.3-3.6.2-5 1.8l-1.8-.8Z" fill="#fff" fillOpacity="0.95" />
      <polygon points="10.2,9.2 15.4,12 10.2,14.8" fill="#0B1622" fillOpacity="0.32" />
    </svg>
  );
}

/** Seedance / Dreamina video generator logo. */
export function SeedanceVideoIcon({ size = 16, className = "", style }: IconProps) {
  const gradId = useId();
  return (
    <svg
      width={size}
      height={size}
      viewBox="0 0 24 24"
      fill="none"
      className={className}
      style={{ display: "inline-block", flexShrink: 0, ...style }}
      aria-hidden="true"
    >
      <defs>
        <linearGradient id={gradId} x1="2" y1="2" x2="22" y2="22" gradientUnits="userSpaceOnUse">
          <stop offset="0%" stopColor="#8B5CF6" />
          <stop offset="55%" stopColor="#EC4899" />
          <stop offset="100%" stopColor="#F59E0B" />
        </linearGradient>
      </defs>
      <rect x="2" y="2" width="20" height="20" rx="6" fill={`url(#${gradId})`} />
      <path d="M12 5.2c.4 3.4 2.4 5.4 5.8 5.8-3.4.4-5.4 2.4-5.8 5.8-.4-3.4-2.4-5.4-5.8-5.8 3.4-.4 5.4-2.4 5.8-5.8Z" fill="#fff" />
      <circle cx="17.2" cy="17.2" r="1.4" fill="#fff" fillOpacity="0.88" />
    </svg>
  );
}

/** Gemini Omni video API logo. */
export function GeminiVideoIcon({ size = 16, className = "", style }: IconProps) {
  const gradId = useId();
  return (
    <svg
      width={size}
      height={size}
      viewBox="0 0 24 24"
      fill="none"
      className={className}
      style={{ display: "inline-block", flexShrink: 0, ...style }}
      aria-hidden="true"
    >
      <defs>
        <linearGradient id={gradId} x1="2" y1="2" x2="22" y2="22" gradientUnits="userSpaceOnUse">
          <stop offset="0%" stopColor="#2563EB" />
          <stop offset="100%" stopColor="#06B6D4" />
        </linearGradient>
      </defs>
      <rect x="2" y="3.5" width="20" height="17" rx="5" fill={`url(#${gradId})`} />
      <path d="M12 6.8c.3 2.8 2 4.5 4.8 4.8-2.8.3-4.5 2-4.8 4.8-.3-2.8-2-4.5-4.8-4.8 2.8-.3 4.5-2 4.8-4.8Z" fill="#fff" />
    </svg>
  );
}

/** Grok Imagine video generator logo. */
export function GrokVideoIcon({ size = 16, className = "", style }: IconProps) {
  return (
    <svg
      width={size}
      height={size}
      viewBox="0 0 24 24"
      fill="none"
      className={className}
      style={{ display: "inline-block", flexShrink: 0, ...style }}
      aria-hidden="true"
    >
      <rect x="2" y="3.5" width="20" height="17" rx="5" fill="#111827" />
      <path d="M16.2 7.5 11.4 13.8M9.5 15.8a4.2 4.2 0 1 1 5.6-6.2" stroke="#fff" strokeWidth="1.9" strokeLinecap="round" />
    </svg>
  );
}

/** Generic custom video site logo. */
export function CustomVideoSiteIcon({ size = 16, className = "", style }: IconProps) {
  return (
    <svg
      width={size}
      height={size}
      viewBox="0 0 24 24"
      fill="none"
      className={className}
      style={{ display: "inline-block", flexShrink: 0, ...style }}
      aria-hidden="true"
    >
      <rect x="2" y="3.5" width="20" height="17" rx="5" fill="#00A693" />
      <polygon points="10,8.2 16.5,12 10,15.8" fill="#fff" />
    </svg>
  );
}

export function VideoSiteLogo({ siteId, url, size = 18 }: { siteId?: string; url?: string; size?: number }) {
  const key = `${siteId || ""} ${url || ""}`.toLowerCase();
  if (key.includes("grok")) {
    return <GrokVideoIcon size={size} />;
  }
  if (key.includes("flow") || key.includes("labs.google") || key.includes("veo")) {
    return <FlowVideoIcon size={size} />;
  }
  if (key.includes("seedance") || key.includes("dreamina") || key.includes("capcut")) {
    return <SeedanceVideoIcon size={size} />;
  }
  if (key.includes("gemini") || key.includes("omni")) {
    return <GeminiVideoIcon size={size} />;
  }
  return <CustomVideoSiteIcon size={size} />;
}

export function VideoProviderLogo({ provider, size = 18 }: { provider?: string; size?: number }) {
  const p = (provider || "gemini").toLowerCase();
  if (p === "gemini") return <GeminiVideoIcon size={size} />;
  return <CustomVideoSiteIcon size={size} />;
}

export interface AspectPresetMeta {
  id: "16:9" | "9:16" | "1:1" | "4:3" | "3:4" | "21:9" | "custom";
  label: string;
  sublabel: string;
  width: number;
  height: number;
  iconW: number;
  iconH: number;
}

export const ASPECT_RATIO_PRESETS: AspectPresetMeta[] = [
  { id: "16:9", label: "16:9", sublabel: "افقی · یوتیوب", width: 1920, height: 1080, iconW: 24, iconH: 14 },
  { id: "9:16", label: "9:16", sublabel: "عمودی · ریلز", width: 1080, height: 1920, iconW: 13, iconH: 22 },
  { id: "1:1", label: "1:1", sublabel: "مربعی", width: 1080, height: 1080, iconW: 18, iconH: 18 },
  { id: "4:3", label: "4:3", sublabel: "کلاسیک", width: 1440, height: 1080, iconW: 21, iconH: 16 },
  { id: "3:4", label: "3:4", sublabel: "عمودی ۴:۳", width: 1080, height: 1440, iconW: 15, iconH: 20 },
  { id: "21:9", label: "21:9", sublabel: "سینمایی", width: 2560, height: 1080, iconW: 26, iconH: 11 },
  { id: "custom", label: "سفارشی", sublabel: "ابعاد دلخواه", width: 1920, height: 1080, iconW: 20, iconH: 16 },
];

export function AspectRatioIcon({
  aspectRatio,
  width,
  height,
  size = 18,
}: {
  aspectRatio?: string;
  width?: number;
  height?: number;
  size?: number;
}) {
  const preset = ASPECT_RATIO_PRESETS.find((p) => p.id === aspectRatio);
  let rw = preset ? preset.iconW : 20;
  let rh = preset ? preset.iconH : 14;
  if ((!preset || aspectRatio === "custom") && width && height && width > 0 && height > 0) {
    const ratio = width / height;
    if (ratio >= 1) {
      rw = 22;
      rh = Math.max(9, Math.min(22, Math.round(22 / ratio)));
    } else {
      rh = 22;
      rw = Math.max(9, Math.min(22, Math.round(22 * ratio)));
    }
  }
  const scale = size / 24;
  const w = Math.max(6, Math.round(rw * scale));
  const h = Math.max(6, Math.round(rh * scale));
  return (
    <svg
      width={size}
      height={size}
      viewBox={`0 0 ${size} ${size}`}
      fill="none"
      style={{ display: "inline-block", flexShrink: 0 }}
      aria-hidden="true"
    >
      <rect
        x={(size - w) / 2}
        y={(size - h) / 2}
        width={w}
        height={h}
        rx={2.2}
        stroke="currentColor"
        strokeWidth={1.7}
        strokeDasharray={aspectRatio === "custom" ? "2.5 2" : undefined}
        fill="currentColor"
        fillOpacity={0.12}
      />
    </svg>
  );
}

export function AspectRatioPicker({
  aspectRatio,
  width,
  height,
  onChange,
  onCommit,
  compact = false,
}: {
  aspectRatio: string;
  width: number;
  height: number;
  onChange: (next: { aspect_ratio: string; width: number; height: number }) => void;
  onCommit?: (next: { aspect_ratio: string; width: number; height: number }) => void;
  compact?: boolean;
}) {
  const activeKey = ASPECT_RATIO_PRESETS.some((p) => p.id === aspectRatio) ? aspectRatio : "custom";
  const [wDraft, setWDraft] = useState(String(width || 1920));
  const [hDraft, setHDraft] = useState(String(height || 1080));

  useEffect(() => {
    setWDraft(String(width || 1920));
  }, [width]);

  useEffect(() => {
    setHDraft(String(height || 1080));
  }, [height]);

  function commitCustom(rawW: string, rawH: string) {
    const parsedW = Number(rawW);
    const parsedH = Number(rawH);
    const clampedW = Math.max(256, Math.min(4096, Math.round(Number.isFinite(parsedW) && parsedW > 0 ? parsedW : width || 1920)));
    const clampedH = Math.max(256, Math.min(4096, Math.round(Number.isFinite(parsedH) && parsedH > 0 ? parsedH : height || 1080)));
    setWDraft(String(clampedW));
    setHDraft(String(clampedH));
    const next = { aspect_ratio: "custom", width: clampedW, height: clampedH };
    onChange(next);
    onCommit?.(next);
  }

  return (
    <div style={{ display: "flex", flexDirection: "column", gap: 10 }}>
      <div className={`aspect-grid ${compact ? "is-compact" : ""}`}>
        {ASPECT_RATIO_PRESETS.map((p) => {
          const isActive = activeKey === p.id;
          return (
            <button
              key={p.id}
              type="button"
              className={`aspect-option ${isActive ? "active" : ""}`}
              onClick={() => {
                if (p.id === "custom") {
                  const next = { aspect_ratio: "custom", width: width || 1920, height: height || 1080 };
                  setWDraft(String(next.width));
                  setHDraft(String(next.height));
                  onChange(next);
                  onCommit?.(next);
                } else {
                  const next = { aspect_ratio: p.id, width: p.width, height: p.height };
                  setWDraft(String(p.width));
                  setHDraft(String(p.height));
                  onChange(next);
                  onCommit?.(next);
                }
              }}
              title={p.id === "custom" ? "ورود عرض و ارتفاع دلخواه" : `\u2066${p.label} (${p.width}×${p.height})\u2069`}
            >
              <span className="aspect-option-icon">
                <AspectRatioIcon
                  aspectRatio={p.id}
                  width={p.id === "custom" ? width : p.width}
                  height={p.id === "custom" ? height : p.height}
                  size={compact ? 22 : 26}
                />
              </span>
              <span
                className="aspect-option-title"
                dir={p.id === "custom" ? undefined : "ltr"}
                style={p.id === "custom" ? undefined : { unicodeBidi: "isolate" }}
              >
                {p.label}
              </span>
              {!compact && (
                <span
                  className="aspect-option-sub"
                  dir={p.id === "custom" ? undefined : "ltr"}
                  style={p.id === "custom" ? undefined : { unicodeBidi: "isolate" }}
                >
                  {p.id === "custom" ? p.sublabel : `${p.width}×${p.height}`}
                </span>
              )}
            </button>
          );
        })}
      </div>

      {activeKey === "custom" && (
        <div className="row" style={{ gap: 10, alignItems: "flex-end" }}>
          <div className="field" style={{ flex: 1, marginBottom: 0 }}>
            <label>عرض (پیکسل)</label>
            <input
              type="number"
              min={256}
              max={4096}
              step={8}
              value={wDraft}
              onChange={(e) => {
                const raw = e.target.value;
                setWDraft(raw);
                const parsed = Number(raw);
                if (Number.isFinite(parsed) && parsed >= 256 && parsed <= 4096) {
                  onChange({ aspect_ratio: "custom", width: Math.round(parsed), height });
                }
              }}
              onBlur={() => commitCustom(wDraft, hDraft)}
              onKeyDown={(e) => {
                if (e.key === "Enter") {
                  e.preventDefault();
                  commitCustom(wDraft, hDraft);
                }
              }}
            />
          </div>
          <span className="muted" style={{ marginBottom: 10, fontWeight: 700 }}>×</span>
          <div className="field" style={{ flex: 1, marginBottom: 0 }}>
            <label>ارتفاع (پیکسل)</label>
            <input
              type="number"
              min={256}
              max={4096}
              step={8}
              value={hDraft}
              onChange={(e) => {
                const raw = e.target.value;
                setHDraft(raw);
                const parsed = Number(raw);
                if (Number.isFinite(parsed) && parsed >= 256 && parsed <= 4096) {
                  onChange({ aspect_ratio: "custom", width, height: Math.round(parsed) });
                }
              }}
              onBlur={() => commitCustom(wDraft, hDraft)}
              onKeyDown={(e) => {
                if (e.key === "Enter") {
                  e.preventDefault();
                  commitCustom(wDraft, hDraft);
                }
              }}
            />
          </div>
          {onCommit && (
            <button
              type="button"
              className="sm primary"
              style={{ minHeight: 38, whiteSpace: "nowrap" }}
              onClick={() => commitCustom(wDraft, hDraft)}
            >
              اعمال
            </button>
          )}
        </div>
      )}
    </div>
  );
}
