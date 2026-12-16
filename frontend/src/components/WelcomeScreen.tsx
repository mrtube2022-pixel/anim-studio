import { useEffect, useRef } from "react";
import { Moon, Sun } from "lucide-react";

interface Props {
  theme: "dark" | "light";
  onToggleTheme: () => void;
  onEnterStudio: () => void;
}

interface Dot {
  bx: number;
  by: number;
  x: number;
  y: number;
  vx: number;
  vy: number;
  baseR: number;
  t: number; // 0 (edge of clear zone around logo) -> 1 (outer corners)
  zoneFade: number; // 0 inside exclusion zone -> 1 outside
  phase: number;
}

function radialColor(t: number, alpha: number, dark: boolean): string {
  // Circular radial gradient centered on logo:
  // Exact logo color #00A693 (0,166,147) -> Turquoise -> Ocean Blue
  const stops: [number, number, number][] = dark
    ? [
        [0, 184, 156],
        [6, 182, 212],
        [37, 130, 246],
      ]
    : [
        [0, 166, 147],
        [0, 158, 178],
        [14, 134, 212],
      ];
  const scaled = Math.max(0, Math.min(1, t)) * (stops.length - 1);
  const idx = Math.min(stops.length - 2, Math.floor(scaled));
  const frac = scaled - idx;
  const a = stops[idx];
  const b = stops[idx + 1];
  const r = Math.round(a[0] + (b[0] - a[0]) * frac);
  const g = Math.round(a[1] + (b[1] - a[1]) * frac);
  const bl = Math.round(a[2] + (b[2] - a[2]) * frac);
  return `rgba(${r}, ${g}, ${bl}, ${alpha.toFixed(3)})`;
}

export function WelcomeScreen({ theme, onToggleTheme, onEnterStudio }: Props) {
  const canvasRef = useRef<HTMLCanvasElement | null>(null);
  const heroHoverRef = useRef(false);
  const pulseStartRef = useRef<number | null>(null);
  const isDark = theme === "dark";

  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if (e.key === "Enter" && !e.shiftKey && !e.ctrlKey && !e.altKey) {
        onEnterStudio();
      }
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [onEnterStudio]);

  useEffect(() => {
    const canvas = canvasRef.current;
    if (!canvas) return;
    const ctx = canvas.getContext("2d");
    if (!ctx) return;

    let w = window.innerWidth;
    let h = window.innerHeight;
    let dpr = Math.min(window.devicePixelRatio || 1, 2);
    let dots: Dot[] = [];
    const mouse = { x: -9999, y: -9999, active: false };
    let rafId = 0;
    const startTime = performance.now();

    function buildDots() {
      w = window.innerWidth;
      h = window.innerHeight;
      dpr = Math.min(window.devicePixelRatio || 1, 2);
      canvas!.width = Math.floor(w * dpr);
      canvas!.height = Math.floor(h * dpr);
      ctx!.setTransform(dpr, 0, 0, dpr, 0, 0);

      const cx = w * 0.5;
      const cy = h * 0.5;
      // Elliptical exclusion zone so NO dots render beneath the logo or "ARA AGENT"
      const rx = Math.min(176, w * 0.36);
      const ry = Math.min(188, h * 0.36);
      const clearAvg = (rx + ry) * 0.5;
      const maxCornerDist = Math.max(clearAvg + 120, Math.hypot(cx, cy));

      const spacing = w < 640 ? 32 : 36;
      const cols = Math.ceil(w / spacing) + 1;
      const rows = Math.ceil(h / spacing) + 1;
      const offX = (w - (cols - 1) * spacing) / 2;
      const offY = (h - (rows - 1) * spacing) / 2;

      dots = [];
      for (let row = 0; row < rows; row++) {
        for (let col = 0; col < cols; col++) {
          const bx = offX + col * spacing;
          const by = offY + row * spacing;
          const dx = bx - cx;
          const dy = by - cy;
          const ellipDist = Math.hypot(dx / rx, dy / ry);
          if (ellipDist < 1.0) continue; // Strict exclusion under logo & ARA AGENT

          const zoneFade = Math.min(1, (ellipDist - 1.0) / 0.28);
          const radialDist = Math.hypot(dx, dy);
          const t = Math.max(0, Math.min(1, (radialDist - clearAvg) / (maxCornerDist - clearAvg)));
          // Smaller near logo (~1.3px), smoothly growing larger outward (~5.1px)
          const baseR = 1.3 + Math.pow(t, 1.15) * 3.8;

          dots.push({
            bx,
            by,
            x: bx,
            y: by,
            vx: 0,
            vy: 0,
            baseR,
            t,
            zoneFade,
            phase: radialDist * 0.014,
          });
        }
      }
    }

    buildDots();

    const onResize = () => buildDots();
    const onMove = (e: PointerEvent) => {
      mouse.x = e.clientX;
      mouse.y = e.clientY;
      mouse.active = true;
    };
    const onLeave = () => {
      mouse.active = false;
    };

    window.addEventListener("resize", onResize);
    window.addEventListener("pointermove", onMove, { passive: true });
    window.addEventListener("pointerleave", onLeave);

    const influenceR = 185;

    function tick(now: number) {
      if (document.hidden) {
        rafId = requestAnimationFrame(tick);
        return;
      }
      const timeSec = (now - startTime) * 0.0014;
      ctx!.clearRect(0, 0, w, h);

      const cx = w * 0.5;
      const cy = h * 0.5;
      const maxDist = Math.hypot(cx, cy);

      let pulseRadius = -1;
      let pulseStrength = 0;
      if (pulseStartRef.current !== null) {
        const elapsed = (now - pulseStartRef.current) * 0.001;
        if (elapsed < 1.35) {
          pulseRadius = 140 + elapsed * (maxDist * 0.85);
          pulseStrength = Math.sin((1 - elapsed / 1.35) * Math.PI * 0.5);
        } else {
          pulseStartRef.current = null;
        }
      }

      const heroActive = heroHoverRef.current;

      for (let i = 0; i < dots.length; i++) {
        const d = dots[i];
        const rx = d.bx - cx;
        const ry = d.by - cy;
        const rLen = Math.hypot(rx, ry) || 1;
        const nx = rx / rLen;
        const ny = ry / rLen;

        const radialWave = Math.sin(timeSec * 1.5 - d.phase) * (heroActive ? 3.2 : 1.9);
        let tx = d.bx + nx * radialWave;
        let ty = d.by + ny * radialWave;

        let hoverBoost = 0;
        if (mouse.active && !heroActive) {
          const dx = d.x - mouse.x;
          const dy = d.y - mouse.y;
          const dist = Math.hypot(dx, dy);
          if (dist < influenceR && dist > 0.001) {
            const k = 1 - dist / influenceR;
            const push = k * k * 24;
            tx += (dx / dist) * push;
            ty += (dy / dist) * push;
            hoverBoost = k;
          }
        }

        let ringBoost = 0;
        if (pulseRadius > 0) {
          const ringDist = Math.abs(rLen - pulseRadius);
          if (ringDist < 95) {
            ringBoost = (1 - ringDist / 95) * pulseStrength;
            tx += nx * (ringBoost * 8);
            ty += ny * (ringBoost * 8);
          }
        }

        d.vx = (d.vx + (tx - d.x) * 0.14) * 0.78;
        d.vy = (d.vy + (ty - d.y) * 0.14) * 0.78;
        d.x += d.vx;
        d.y += d.vy;

        const centerPulse = 0.5 + 0.5 * Math.sin(d.phase * 1.25 - timeSec * 1.6);
        const totalBoost = Math.max(hoverBoost, ringBoost * 0.85, heroActive ? 0.14 : 0);
        const baseA = isDark ? 0.24 : 0.3;
        const alpha = (baseA + centerPulse * 0.22 + totalBoost * 0.45) * d.zoneFade;
        const radius = d.baseR + centerPulse * 0.35 + totalBoost * (1.8 + d.t * 1.1);

        if (totalBoost > 0.18) {
          ctx!.beginPath();
          ctx!.arc(d.x, d.y, radius * 2.0, 0, Math.PI * 2);
          ctx!.fillStyle = radialColor(d.t, totalBoost * (isDark ? 0.16 : 0.12) * d.zoneFade, isDark);
          ctx!.fill();
        }

        ctx!.beginPath();
        ctx!.arc(d.x, d.y, radius, 0, Math.PI * 2);
        ctx!.fillStyle = radialColor(d.t, Math.min(0.95, alpha), isDark);
        ctx!.fill();
      }

      rafId = requestAnimationFrame(tick);
    }

    rafId = requestAnimationFrame(tick);

    return () => {
      cancelAnimationFrame(rafId);
      window.removeEventListener("resize", onResize);
      window.removeEventListener("pointermove", onMove);
      window.removeEventListener("pointerleave", onLeave);
    };
  }, [isDark]);

  return (
    <div className={`welcome-screen ${isDark ? "is-dark" : "is-light"}`}>
      <canvas ref={canvasRef} className="welcome-canvas" />

      <button
        type="button"
        className="sm ghost welcome-theme-btn"
        onClick={onToggleTheme}
        title={isDark ? "تغییر به تم روشن" : "تغییر به تم تاریک"}
        aria-label="تغییر تم"
      >
        {isDark ? <Sun size={16} /> : <Moon size={16} />}
      </button>

      <button
        type="button"
        className="welcome-hero-trigger"
        onClick={onEnterStudio}
        onPointerEnter={() => {
          heroHoverRef.current = true;
          pulseStartRef.current = performance.now();
        }}
        onPointerLeave={() => {
          heroHoverRef.current = false;
        }}
        aria-label="ARA AGENT — ورود به استودیو"
      >
        <img src="/logo.png" className="welcome-hero-logo" alt="ARA AGENT" />
        <span className="welcome-brand-title" dir="ltr">
          ARA AGENT
        </span>
      </button>
    </div>
  );
}
