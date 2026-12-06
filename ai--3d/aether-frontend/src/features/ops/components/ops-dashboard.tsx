"use client";

import { useCallback, useEffect, useState } from "react";

import {
  getOpsMetrics,
  getOpsRuns,
  getOpsTrace,
  getProjectCost,
  OpsApiError,
  type OpsMetrics,
  type OpsRun,
  type ProjectCost,
  type TraceSpan,
} from "@/features/ops/api/ops-api";
import { describeCategory, formatMs, formatRate, spanFacts, waterfall } from "@/features/ops/ops-view";

/** The deliverable's split (P3-COST-001). */
const COST_SPLIT = ["ai", "meshy", "gpu", "render", "storage"] as const;

const WINDOWS = [
  { label: "24 h", hours: 24 },
  { label: "7 days", hours: 168 },
  { label: "30 days", hours: 720 },
];

/**
 * P3-OBSERVABILITY-001: the operations dashboard. Every figure says what it
 * measures and over how many; a run's trace can be opened from the list and
 * read from its first job to its final failure without touching a log file.
 */
export function OpsDashboard() {
  const [hours, setHours] = useState(168);
  const [metrics, setMetrics] = useState<OpsMetrics | null>(null);
  const [runs, setRuns] = useState<OpsRun[]>([]);
  const [error, setError] = useState<{ status: number; message: string } | null>(null);
  const [openRun, setOpenRun] = useState<string | null>(null);
  const [trace, setTrace] = useState<TraceSpan[] | null>(null);

  const load = useCallback(async () => {
    try {
      const [m, r] = await Promise.all([getOpsMetrics(hours), getOpsRuns(25)]);
      setMetrics(m);
      setRuns(r);
      setError(null);
    } catch (e) {
      setError(e instanceof OpsApiError ? { status: e.status, message: e.message } : { status: 0, message: String(e) });
    }
  }, [hours]);

  useEffect(() => {
    void load();
    const timer = window.setInterval(() => void load(), 15_000);
    return () => window.clearInterval(timer);
  }, [load]);

  useEffect(() => {
    if (!openRun) return setTrace(null);
    let live = true;
    getOpsTrace(openRun).then((t) => live && setTrace(t)).catch(() => live && setTrace([]));
    return () => {
      live = false;
    };
  }, [openRun]);

  if (error && !metrics) {
    return (
      <main className="mx-auto max-w-5xl px-4 py-10">
        <h1 className="display text-3xl text-ink">Operations</h1>
        <p role="alert" className="mt-4 body text-ink-soft">
          {error.status === 401
            ? "Sign in as an administrator to see operations."
            : error.status === 403
              ? "This page is for administrators."
              : error.message}
        </p>
      </main>
    );
  }

  return (
    <main className="mx-auto flex max-w-6xl flex-col gap-8 px-4 py-10">
      <header className="flex flex-wrap items-end justify-between gap-4">
        <div>
          <p className="caption uppercase tracking-widest text-ink-muted">Administrators</p>
          <h1 className="display text-3xl text-ink">Operations</h1>
          <p className="body-sm text-ink-muted">
            Every figure states what it measures and over how many. Refreshes every 15 s.
          </p>
        </div>
        <div className="flex gap-1 rounded-md border p-1" role="group" aria-label="Time window">
          {WINDOWS.map((w) => (
            <button
              key={w.hours}
              type="button"
              aria-pressed={hours === w.hours}
              onClick={() => setHours(w.hours)}
              className={`rounded px-3 py-1 body-sm ${hours === w.hours ? "bg-ink text-white" : "text-ink-muted hover:bg-muted"}`}
            >
              {w.label}
            </button>
          ))}
        </div>
      </header>

      {!metrics ? (
        <p className="body-sm text-ink-muted">Loading…</p>
      ) : (
        <>
          <section aria-label="Headline rates" className="grid grid-cols-2 gap-3 md:grid-cols-4">
            <Tile label="Job success" value={formatRate(metrics.jobs.success_rate)} n={metrics.jobs.n} how={metrics.jobs.how} />
            <Tile label="Retry rate" value={formatRate(metrics.jobs.retry_rate)} n={metrics.jobs.n} how={metrics.jobs.how} />
            <Tile label="Repair rate" value={formatRate(metrics.supervision.repair_rate.value)}
              n={metrics.supervision.repair_rate.n} how={metrics.supervision.repair_rate.how} />
            <Tile label="Escalation rate" value={formatRate(metrics.supervision.escalation_rate.value)}
              n={metrics.supervision.escalation_rate.n} how={metrics.supervision.escalation_rate.how} />
          </section>

          <div className="grid gap-6 lg:grid-cols-2">
            <Panel title="Queue, now" note={metrics.queue.how}>
              <Table head={["Lane", "Waiting", "Running"]}
                rows={Object.entries(metrics.queue.lanes).map(([lane, s]) => [lane, String(s.QUEUED + s.RETRYING), String(s.RUNNING)])}
                empty="Nothing queued or running." />
            </Panel>
            <Panel title="GPU" note={metrics.gpu.how}>
              {metrics.gpu.latest ? (
                <div className="flex flex-col gap-2 body-sm text-ink-soft">
                  <p>{metrics.gpu.latest.name}</p>
                  <p>
                    Now {metrics.gpu.latest.utilization_pct}% busy · {Math.round(metrics.gpu.latest.memory_used_mb)} /{" "}
                    {Math.round(metrics.gpu.latest.memory_total_mb)} MB
                  </p>
                  <p className="caption text-ink-muted">
                    Mean {metrics.gpu.mean_utilization_pct}% · peak memory {Math.round(metrics.gpu.peak_memory_used_mb ?? 0)} MB
                    over {metrics.gpu.n} samples
                  </p>
                  <Spark values={metrics.gpu.samples.map((s) => s.utilization_pct)} max={100} label="GPU utilisation" />
                </div>
              ) : (
                <p className="body-sm text-ink-muted">
                  {metrics.gpu.available ? "No samples yet." : "No GPU tool (nvidia-smi) on this machine."}
                </p>
              )}
            </Panel>
          </div>

          <Panel title="Model calls by agent" note="OpenTelemetry GenAI spans: tokens as reported by each provider">
            <Table head={["Agent", "Provider · model", "Calls", "Errors", "Runaway", "Tokens in / out", "p50 / p95"]}
              rows={metrics.model_calls.map((m) => [
                m.agent_id, `${m.provider} · ${m.model}`, String(m.n), formatRate(m.error_rate), formatRate(m.runaway_rate),
                `${m.input_tokens.toLocaleString()} / ${m.output_tokens.toLocaleString()}`, `${formatMs(m.p50_ms)} / ${formatMs(m.p95_ms)}`,
              ])}
              empty="No model calls in this window." />
          </Panel>

          <div className="grid gap-6 lg:grid-cols-2">
            <Panel title="Abstention by agent" note="How often each agent declined to decide and handed it on">
              <Table head={["Agent", "Rate", "Definition"]}
                rows={metrics.supervision.abstention.map((a) => [a.agent, formatRate(a.value, a.n), a.how])}
                empty="" />
            </Panel>
            <Panel title="Cost" note={`${metrics.cost.how} · ${metrics.cost.events} event(s) across ${metrics.cost.projects} project(s)`}>
              <Table head={["Category", "Used"]}
                rows={COST_SPLIT.filter((c) => metrics.cost.by_category[c])
                  .map((c) => [c, describeCategory(metrics.cost.by_category[c])])}
                empty="Nothing recorded in this window." />
            </Panel>
          </div>

          <div className="grid gap-6 lg:grid-cols-2">
            <Panel title="Jobs by type" note={metrics.jobs.how}>
              <Table head={["Type", "Runs", "Success", "Retry"]}
                rows={metrics.jobs.by_type.map((j) => [j.type, String(j.n), formatRate(j.success_rate), formatRate(j.retry_rate)])}
                empty="No jobs in this window." />
            </Panel>
            <Panel title="Slowest stages" note="From each stage's event, p50 and p95 over the window">
              <Table head={["Stage", "n", "p50", "p95"]}
                rows={metrics.stage_latency.slice(0, 12).map((s) => [s.stage, String(s.n), formatMs(s.p50_ms), formatMs(s.p95_ms)])}
                empty="No timed stages in this window." />
            </Panel>
          </div>
        </>
      )}

      <Panel title="Recent runs" note="Open one to follow it from its first job to how it ended">
        <ul className="flex flex-col divide-y rounded-md border">
          {runs.map((r) => (
            <li key={r.correlation_id}>
              <button type="button" onClick={() => setOpenRun(openRun === r.correlation_id ? null : r.correlation_id)}
                aria-expanded={openRun === r.correlation_id}
                className="flex w-full flex-wrap items-center gap-3 p-3 text-left body-sm hover:bg-muted">
                <span className="font-medium text-ink">{r.project_id}</span>
                <span className="caption text-ink-muted">{r.stage}</span>
                <span className="caption text-ink-muted">{r.jobs} job(s)</span>
                {r.failed_jobs ? <span className="caption text-red-600">{r.failed_jobs} failed</span> : null}
                <span className="ml-auto caption text-ink-muted">{r.last_job_at.slice(0, 19).replace("T", " ")}</span>
              </button>
              {openRun === r.correlation_id ? (
                <>
                  <RunCost projectId={r.project_id} />
                  <Trace spans={trace} />
                </>
              ) : null}
            </li>
          ))}
          {!runs.length ? <li className="p-3 body-sm text-ink-muted">No runs yet.</li> : null}
        </ul>
      </Panel>
    </main>
  );
}

function Tile({ label, value, n, how }: { label: string; value: string; n: number; how: string }) {
  return (
    <div className="rounded-md border p-4" title={how}>
      <p className="caption text-ink-muted">{label}</p>
      <p className="display text-2xl text-ink">{value}</p>
      <p className="caption text-ink-muted">n={n}</p>
    </div>
  );
}

function Panel({ title, note, children }: { title: string; note?: string; children: React.ReactNode }) {
  return (
    <section className="flex flex-col gap-2">
      <h2 className="body font-medium text-ink">{title}</h2>
      {note ? <p className="caption text-ink-muted">{note}</p> : null}
      {children}
    </section>
  );
}

function Table({ head, rows, empty }: { head: string[]; rows: string[][]; empty: string }) {
  if (!rows.length) return <p className="body-sm text-ink-muted">{empty}</p>;
  return (
    <div className="overflow-x-auto rounded-md border">
      <table className="w-full body-sm">
        <thead>
          <tr className="text-left caption text-ink-muted">
            {head.map((h) => <th key={h} className="px-3 py-2 font-medium">{h}</th>)}
          </tr>
        </thead>
        <tbody>
          {rows.map((r, i) => (
            <tr key={i} className="border-t">
              {r.map((cell, j) => <td key={j} className="px-3 py-2 text-ink-soft">{cell}</td>)}
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

function Spark({ values, max, label }: { values: number[]; max: number; label: string }) {
  if (values.length < 2) return null;
  const pts = values.map((v, i) => `${(i / (values.length - 1)) * 100},${30 - (Math.min(v, max) / max) * 30}`).join(" ");
  return (
    <svg viewBox="0 0 100 30" preserveAspectRatio="none" className="h-10 w-full" role="img" aria-label={label}>
      <polyline points={pts} fill="none" stroke="currentColor" strokeWidth="1" vectorEffect="non-scaling-stroke" />
    </svg>
  );
}

/** P3-COST-001: what this run's project cost, from its cost events alone. */
function RunCost({ projectId }: { projectId: string }) {
  const [cost, setCost] = useState<ProjectCost | null>(null);
  useEffect(() => {
    let live = true;
    getProjectCost(projectId).then((c) => live && setCost(c)).catch(() => live && setCost(null));
    return () => {
      live = false;
    };
  }, [projectId]);
  if (!cost) return null;
  return (
    <div className="flex flex-col gap-1 px-3 pb-2 caption text-ink-soft" aria-label="Project cost">
      <p className="font-medium text-ink">
        Cost · {cost.events} event(s){cost.fully_priced ? ` · $${cost.usd_priced_total.toFixed(2)}` : " · not fully priced"}
      </p>
      {COST_SPLIT.map((c) => (
        <span key={c}>{c}: {describeCategory(cost.by_category[c] ?? { usd: 0, priced: true, quantities: {} })}</span>
      ))}
      {cost.by_agent.length ? (
        <span>
          by agent: {cost.by_agent.map((a) => `${a.agent_id} ${a.calls} call(s), ${formatRate(a.share_of_tokens)} of tokens`).join(" · ")}
        </span>
      ) : null}
    </div>
  );
}

function Trace({ spans }: { spans: TraceSpan[] | null }) {
  if (spans === null) return <p className="px-3 pb-3 caption text-ink-muted">Loading trace…</p>;
  if (!spans.length) return <p className="px-3 pb-3 caption text-ink-muted">No spans recorded for this run.</p>;
  return (
    <ol className="flex flex-col gap-1 px-3 pb-3" aria-label="Trace">
      {waterfall(spans).map(({ span, depth, left, width, failed }) => (
        <li key={span.span_id} className="grid grid-cols-[minmax(0,2fr)_minmax(0,3fr)] items-center gap-3 caption">
          <div className="flex min-w-0 flex-col" style={{ paddingLeft: `${depth * 14}px` }}>
            <span className={`truncate ${failed ? "text-red-600" : "text-ink-soft"}`}>{span.name}</span>
            <span className="truncate text-ink-muted">
              {formatMs(span.duration_ms)}
              {spanFacts(span).map(([k, v]) => ` · ${k}: ${v}`).join("")}
            </span>
          </div>
          <div className="relative h-2 rounded bg-muted">
            <div className={`absolute h-2 rounded ${failed ? "bg-red-500" : "bg-gold"}`}
              style={{ left: `${left * 100}%`, width: `${width * 100}%` }} />
          </div>
        </li>
      ))}
    </ol>
  );
}
