/**
 * Pure helpers for the ops dashboard: how a figure is shown, and how a trace
 * is laid out as a waterfall. Kept out of the component so they are tested.
 */
import type { TraceSpan } from "./api/ops-api";

/** A rate as a percentage - or an honest dash when there is nothing to divide. */
export function formatRate(value: number | null | undefined, n?: number): string {
  if (value === null || value === undefined || Number.isNaN(value)) return "—";
  const pct = `${(value * 100).toFixed(value * 100 >= 10 || value === 0 ? 0 : 1)}%`;
  return n === undefined ? pct : `${pct} (n=${n})`;
}

export function formatMs(ms: number | null | undefined): string {
  if (ms === null || ms === undefined) return "—";
  if (ms >= 60_000) return `${(ms / 60_000).toFixed(1)} min`;
  if (ms >= 1_000) return `${(ms / 1_000).toFixed(1)} s`;
  return `${Math.round(ms)} ms`;
}

export interface WaterfallRow {
  span: TraceSpan;
  depth: number;
  /** offset and width as fractions of the whole trace (0..1) */
  left: number;
  width: number;
  failed: boolean;
}

/**
 * Spans in tree order (each child under its parent, siblings by start time)
 * with their position on one shared time axis. A span whose parent is not in
 * the trace is drawn as a root rather than dropped.
 */
export function waterfall(spans: TraceSpan[]): WaterfallRow[] {
  if (!spans.length) return [];
  const t0 = Math.min(...spans.map((s) => s.start_ns));
  const t1 = Math.max(...spans.map((s) => s.end_ns));
  const total = Math.max(1, t1 - t0);
  const ids = new Set(spans.map((s) => s.span_id));
  const children = new Map<string, TraceSpan[]>();
  const roots: TraceSpan[] = [];
  for (const s of spans) {
    if (s.parent_span_id && ids.has(s.parent_span_id)) {
      const list = children.get(s.parent_span_id) ?? [];
      list.push(s);
      children.set(s.parent_span_id, list);
    } else {
      roots.push(s);
    }
  }
  const byStart = (a: TraceSpan, b: TraceSpan) => a.start_ns - b.start_ns || a.end_ns - b.end_ns;
  const out: WaterfallRow[] = [];
  const visit = (s: TraceSpan, depth: number) => {
    out.push({
      span: s,
      depth,
      left: (s.start_ns - t0) / total,
      width: Math.max(0.002, (s.end_ns - s.start_ns) / total),
      failed: s.status === "ERROR",
    });
    for (const c of (children.get(s.span_id) ?? []).sort(byStart)) visit(c, depth + 1);
  };
  for (const r of roots.sort(byStart)) visit(r, 0);
  return out;
}

/** A cost quantity in words: "1.2 M tokens", "47 GPU-s", "3.4 MB", "60 credits". */
export function formatQuantity(quantity: number, unit: string): string {
  const big = (n: number) =>
    n >= 1e6 ? `${(n / 1e6).toFixed(1)} M` : n >= 1e3 ? `${(n / 1e3).toFixed(1)} k` : `${Math.round(n * 10) / 10}`;
  switch (unit) {
    case "input_tokens":
      return `${big(quantity)} tokens in`;
    case "output_tokens":
      return `${big(quantity)} tokens out`;
    case "gpu_seconds":
      return quantity >= 120 ? `${(quantity / 60).toFixed(1)} GPU-min` : `${Math.round(quantity * 10) / 10} GPU-s`;
    case "bytes":
      return quantity >= 2 ** 30 ? `${(quantity / 2 ** 30).toFixed(2)} GB`
        : quantity >= 2 ** 20 ? `${(quantity / 2 ** 20).toFixed(1)} MB` : `${Math.round(quantity / 1024)} KB`;
    case "credits":
      return `${Math.round(quantity)} credits`;
    default:
      return `${quantity} ${unit}`;
  }
}

/** One category's figure: money when every line is priced, otherwise its own units. */
export function describeCategory(cat: { usd: number; priced: boolean; quantities: Record<string, number> }): string {
  const units = Object.entries(cat.quantities).filter(([, q]) => q > 0);
  if (!units.length) return "—";
  const parts = units.map(([u, q]) => formatQuantity(q, u)).join(" · ");
  return cat.priced ? `$${cat.usd.toFixed(2)} (${parts})` : `${parts} · unpriced`;
}

/** The few attributes worth showing beside a span, in a fixed order. */
const SHOWN = [
  "allure.outcome", "allure.attempt", "error.type", "allure.failure_category", "allure.agent_id",
  "gen_ai.request.model", "gen_ai.usage.input_tokens", "gen_ai.usage.output_tokens",
  "gen_ai.response.finish_reasons", "allure.generation_status", "allure.prompt_version",
] as const;

export function spanFacts(span: TraceSpan): [string, string][] {
  const out: [string, string][] = [];
  for (const key of SHOWN) {
    const v = span.attributes[key];
    if (v === undefined || v === "") continue;
    out.push([key.replace(/^(allure|gen_ai)\./, ""), Array.isArray(v) ? v.join(", ") : String(v)]);
  }
  return out;
}
