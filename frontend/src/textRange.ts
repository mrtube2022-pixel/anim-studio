import { Plan } from "./api";

export function textRange(text?: string | null, n = 4): [string, string] | null {
  const words = (text || "").trim().split(/\s+/).filter(Boolean);
  if (!words.length) return null;
  if (words.length <= n * 2) {
    const mid = Math.max(1, Math.floor(words.length / 2));
    const start = words.slice(0, mid).join(" ");
    const end = words.slice(mid).join(" ") || words[words.length - 1];
    return [start, end];
  }
  return [words.slice(0, n).join(" "), words.slice(-n).join(" ")];
}

function countWords(text?: string | null): number {
  const clean = (text || "").trim();
  if (!clean) return 0;
  return clean.split(/\s+/).filter(Boolean).length;
}

export function retimePlans(plans: Plan[], totalSec?: number | null, wps = 2.5): Plan[] {
  if (!plans.length) return plans;
  const hasNarration = plans.some((p) => countWords(p.narration) > 0);
  const weights = plans.map((p) =>
    hasNarration
      ? Math.max(countWords(p.narration), 1)
      : Math.max(Math.floor(countWords(p.frame_text) / 4), 4)
  );
  const sumW = weights.reduce((a, b) => a + b, 0) || plans.length;
  const total = totalSec && totalSec > 0 ? totalSec : sumW / Math.max(wps, 0.1);
  let acc = 0;
  let t = 0;
  const out = plans.map((p, i) => {
    acc += weights[i];
    const end = Math.round(((total * acc) / sumW) * 10) / 10;
    const updated = { ...p, start_sec: Math.round(t * 10) / 10, end_sec: end };
    t = end;
    return updated;
  });
  out[out.length - 1] = { ...out[out.length - 1], end_sec: Math.round(total * 10) / 10 };
  return out;
}
