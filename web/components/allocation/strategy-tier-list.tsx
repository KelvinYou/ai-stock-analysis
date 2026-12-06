"use client";
import { useEffect, useMemo, useState } from "react";
import { Copy, Download } from "lucide-react";
import { SectionCard } from "@/components/shared/section-card";
import { tierStrategies, type Tier } from "@/lib/strategy-tiers";
import type { StrategyComparison, StrategyRow } from "@/lib/allocation-types";

const points = (n: number) => `${n >= 0 ? "+" : ""}${(n * 100).toFixed(0)} pp`;
const chipNote = (r: StrategyRow, holdId: string) => r.id === holdId ? "benchmark" : points(r.excess_vs_hold);

export function StrategyTierList({experiment: e}: {experiment: StrategyComparison}) {
  const tiers = useMemo(() => tierStrategies(e), [e]);
  const empty = tiers[0].rows.length === 0;
  const [copy, setCopy] = useState<"idle" | "copied" | "failed">("idle");
  const [canCopy, setCanCopy] = useState(false); // detected after mount so server and client markup match
  useEffect(() => setCanCopy("ClipboardItem" in window && !!navigator.clipboard?.write), []);
  const copyPng = async () => {
    try {
      // Safari requires the ClipboardItem in the click gesture, so it receives the pending blob.
      await navigator.clipboard.write([new ClipboardItem({"image/png": renderTierPng(e, tiers)})]);
      setCopy("copied");
    } catch { setCopy("failed"); }
    setTimeout(() => setCopy("idle"), 2000);
  };
  const button = "inline-flex items-center gap-2 rounded border bg-card px-3 py-2 text-xs text-ink hover:bg-secondary focus-visible:outline-action";
  return <SectionCard title="Tier list" description={`Ranked against equal-weight hold. Chips show net excess vs hold. ${e.n_strategies_tested} rules were tried, so A and B are observations, not edges.`}
    action={<div className="flex items-center gap-2">{canCopy ? <button type="button" onClick={copyPng} className={button}><Copy className="size-3.5" aria-hidden />{copy === "copied" ? "Copied" : copy === "failed" ? "Copy failed" : "Copy image"}</button> : null}<button type="button" onClick={() => downloadTierPng(e, tiers)} className={button}><Download className="size-3.5" aria-hidden />Download PNG</button><span role="status" className="sr-only">{copy === "copied" ? "Tier list image copied" : copy === "failed" ? "Could not copy the image" : ""}</span></div>}>
    <ol aria-label="Strategy tiers" className="space-y-2">{tiers.map(t => <li key={t.id} className="grid grid-cols-[minmax(0,7rem)_3.5rem_1fr] items-stretch gap-2 sm:grid-cols-[10rem_4.5rem_1fr]">
      <div className="py-2 text-micro"><p className="font-semibold text-ink">{t.caption}</p><p className="mt-1 text-graphite">{t.rule}</p></div>
      <div className="flex items-center justify-center rounded border border-black/20 font-serif text-3xl text-black" style={{background: t.color}} aria-label={`Tier ${t.id}`}>{t.id}</div>
      <div className="flex min-h-16 flex-wrap content-center gap-2 rounded border bg-secondary p-2">
        {t.rows.length === 0 ? <span className="px-1 text-micro text-graphite">{t.id === "S" && empty ? "No rule is statistically better than hold" : "None"}</span>
          : t.rows.map(r => <span key={r.id} title={r.rule} className="rounded border bg-card px-2.5 py-1.5 text-xs text-ink"><span className="font-medium">{r.label}</span> <span className={`num ${r.excess_vs_hold < 0 ? "text-bear" : "text-graphite"}`}>{chipNote(r, e.benchmark_id)}</span></span>)}
      </div>
    </li>)}</ol>
    <p className="mt-3 text-micro text-graphite">S and F need the 95% interval of monthly log excess to exclude zero, before search correction. A/B and D/E split winners and losers at their median. Past results, not a recommendation.</p>
  </SectionCard>;
}

// Draws the tier list onto a canvas, independent of the page theme, so the image
// reads the same wherever it is shared.
async function downloadTierPng(e: StrategyComparison, tiers: Tier[]) {
  const blob = await renderTierPng(e, tiers);
  const a = document.createElement("a");
  a.href = URL.createObjectURL(blob); a.download = `strategy-tiers-${e.id}-${e.end}.png`;
  a.click(); setTimeout(() => URL.revokeObjectURL(a.href), 1000);
}

function renderTierPng(e: StrategyComparison, tiers: Tier[]): Promise<Blob> {
  const W = 1200, pad = 32, capW = 200, boxW = 120, gap = 10, rowMin = 96, chipH = 34, chipGap = 8;
  const font = "system-ui, -apple-system, 'Segoe UI', sans-serif";
  const laneX = pad + capW + boxW + gap * 2, laneW = W - laneX - pad;
  const scratch = document.createElement("canvas").getContext("2d")!;
  const chipFont = `500 15px ${font}`, noteFont = `14px ${font}`;
  // Lay out chips first so each row knows its height.
  const layout = tiers.map(t => {
    let x = 12, y = 12;
    const chips = t.rows.map(r => {
      scratch.font = chipFont; const lw = scratch.measureText(r.label).width;
      scratch.font = noteFont; const note = chipNote(r, e.benchmark_id); const nw = scratch.measureText(note).width;
      const w = lw + nw + 30;
      if (x + w > laneW - 12 && x > 12) { x = 12; y += chipH + chipGap; }
      const c = {r, note, x, y, w, lw}; x += w + chipGap; return c;
    });
    return {t, chips, h: Math.max(rowMin, y + chipH + 12)};
  });
  const headH = 92, footH = 70;
  const H = headH + layout.reduce((s, l) => s + l.h + gap, 0) + footH;
  const scale = 2, canvas = document.createElement("canvas");
  canvas.width = W * scale; canvas.height = H * scale;
  const g = canvas.getContext("2d")!; g.scale(scale, scale);
  g.fillStyle = "#ffffff"; g.fillRect(0, 0, W, H);
  g.textBaseline = "alphabetic";
  g.fillStyle = "#14161c"; g.font = `600 24px ${font}`; g.fillText(`Strategy tier list · ${e.label}`, pad, 44);
  g.fillStyle = "#62666e"; g.font = `14px ${font}`;
  g.fillText(`${e.start} → ${e.end} · ${e.periods} monthly periods · ${e.cost_bps} bps / side · top ${e.top_n} · ${e.universe.length} stocks · ranked vs equal-weight hold`, pad, 70);
  let y = headH;
  for (const {t, chips, h} of layout) {
    g.fillStyle = "#3d4048"; g.font = `600 16px ${font}`;
    wrap(g, t.caption, pad, y + 28, capW - 16, 20);
    g.fillStyle = t.color; g.fillRect(pad + capW, y, boxW, h);
    g.strokeStyle = "rgba(0,0,0,0.25)"; g.lineWidth = 1.5; g.strokeRect(pad + capW + 0.75, y + 0.75, boxW - 1.5, h - 1.5);
    g.fillStyle = "#000"; g.font = `44px Georgia, 'Times New Roman', serif`; g.textAlign = "center"; g.textBaseline = "middle";
    g.fillText(t.id, pad + capW + boxW / 2, y + h / 2 + 2); g.textAlign = "left"; g.textBaseline = "alphabetic";
    g.fillStyle = "#e8e3e7"; g.fillRect(laneX, y, laneW, h);
    g.strokeStyle = "#bdbdbd"; g.strokeRect(laneX + 0.75, y + 0.75, laneW - 1.5, h - 1.5);
    if (chips.length === 0) { g.fillStyle = "#7a7d84"; g.font = `italic 14px ${font}`; g.fillText(t.id === "S" ? "No rule is statistically better than hold" : "None", laneX + 16, y + h / 2 + 5); }
    for (const c of chips) {
      const cx = laneX + c.x, cy = y + c.y;
      g.fillStyle = "#ffffff"; roundRect(g, cx, cy, c.w, chipH, 6); g.fill();
      g.strokeStyle = "#cfcfd4"; g.stroke();
      g.fillStyle = "#14161c"; g.font = chipFont; g.fillText(c.r.label, cx + 12, cy + 22);
      g.fillStyle = c.r.excess_vs_hold < 0 ? "#b42f28" : "#62666e"; g.font = noteFont; g.fillText(c.note, cx + 18 + c.lw, cy + 22);
    }
    y += h + gap;
  }
  g.fillStyle = "#62666e"; g.font = `13px ${font}`;
  g.fillText(`S / F: 95% interval of monthly log excess vs hold excludes zero (before search correction). A/B and D/E: median split of winners and losers.`, pad, y + 22);
  g.fillText(`${e.n_strategies_tested} rules tried, so the leaders are partly luck. Hand-picked watchlist universe. Past results, not a recommendation.`, pad, y + 42);
  return new Promise((resolve, reject) => canvas.toBlob(b => b ? resolve(b) : reject(new Error("PNG encoding failed")), "image/png"));
}

function wrap(g: CanvasRenderingContext2D, text: string, x: number, y: number, max: number, lh: number) {
  let line = "";
  for (const word of text.split(" ")) {
    const next = line ? `${line} ${word}` : word;
    if (g.measureText(next).width > max && line) { g.fillText(line, x, y); line = word; y += lh; } else line = next;
  }
  if (line) g.fillText(line, x, y);
}
function roundRect(g: CanvasRenderingContext2D, x: number, y: number, w: number, h: number, r: number) {
  g.beginPath(); g.moveTo(x + r, y); g.arcTo(x + w, y, x + w, y + h, r); g.arcTo(x + w, y + h, x, y + h, r);
  g.arcTo(x, y + h, x, y, r); g.arcTo(x, y, x + w, y, r); g.closePath();
}
