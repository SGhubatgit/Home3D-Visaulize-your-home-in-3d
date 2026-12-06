/**
 * Client for the operations routes (aether-backend app/api/ops_routes.py),
 * P3-OBSERVABILITY-001. Administrators only: anyone else gets 401/403.
 */

export const AETHER_BASE_URL = (
  process.env.NEXT_PUBLIC_AETHER_API_URL ?? "http://localhost:8000"
).replace(/\/+$/, "");

export class OpsApiError extends Error {
  constructor(public status: number, message: string) {
    super(message);
  }
}

async function get<T>(path: string, signal?: AbortSignal): Promise<T> {
  let response: Response;
  try {
    // `include` sends the httpOnly session cookie, as every other client does.
    response = await fetch(`${AETHER_BASE_URL}/api/ops${path}`, { credentials: "include", signal });
  } catch (err) {
    if (signal?.aborted) throw err;
    throw new OpsApiError(0, `Could not reach the Aether engine at ${AETHER_BASE_URL}. Is it running?`);
  }
  const body = await response.json().catch(() => null);
  if (!response.ok || body?.success === false) {
    const message = body?.error?.message ?? body?.detail?.error?.message ?? `Request failed (${response.status})`;
    throw new OpsApiError(response.status, message);
  }
  return (body?.data ?? body) as T;
}

export interface Measured {
  value: number | null;
  n: number;
  how: string;
}

export interface OpsMetrics {
  window_hours: number;
  generated_at: string;
  jobs: {
    how: string;
    success_rate: number | null;
    retry_rate: number | null;
    n: number;
    by_type: { type: string; n: number; succeeded: number; failed: number; success_rate: number | null; retry_rate: number | null }[];
  };
  stage_latency: { stage: string; n: number; p50_ms: number | null; p95_ms: number | null; max_ms: number }[];
  supervision: {
    repair_rate: Measured;
    escalation_rate: Measured;
    review_items: number;
    abstention: (Measured & { agent: string })[];
  };
  queue: { how: string; lanes: Record<string, { QUEUED: number; RETRYING: number; RUNNING: number }> };
  model_calls: {
    agent_id: string;
    provider: string;
    model: string;
    n: number;
    errors: number;
    error_rate: number | null;
    runaway_rate: number | null;
    input_tokens: number;
    output_tokens: number;
    p50_ms: number | null;
    p95_ms: number | null;
  }[];
  cost: CostSummary & { how: string; projects: number };
  gpu: {
    available: boolean;
    how: string;
    n: number;
    latest: { ts: string; utilization_pct: number; memory_used_mb: number; memory_total_mb: number; name: string } | null;
    mean_utilization_pct?: number;
    peak_memory_used_mb?: number;
    samples: { ts: string; utilization_pct: number; memory_used_mb: number }[];
  };
}

/** P3-COST-001: quantities in their own units; money only from cited rates. */
export interface CostLine {
  category: string;
  provider: string;
  model: string;
  unit: string;
  quantity: number;
  estimated_quantity: number;
  events: number;
  usd: number | null;
  rate?: { usd_per_unit: number; source_url: string; retrieved_on: string };
}

export interface CostSummary {
  events: number;
  lines: CostLine[];
  by_category: Record<string, { usd: number; priced: boolean; quantities: Record<string, number> }>;
  usd_priced_total: number;
  fully_priced: boolean;
}

export interface ProjectCost extends CostSummary {
  project_id: string;
  how: string;
  unpriced: { category: string; provider: string; model: string; unit: string; quantity: number }[];
  by_agent: { agent_id: string; calls: number; input_tokens: number; output_tokens: number; share_of_tokens: number | null }[];
  by_job: Record<string, string | number>[];
}

export interface OpsRun {
  project_id: string;
  correlation_id: string;
  stage: string;
  last_job_at: string;
  failed_jobs: number;
  jobs: number;
}

export interface TraceSpan {
  span_id: string;
  trace_id: string;
  parent_span_id: string;
  name: string;
  kind: string;
  start_ns: number;
  end_ns: number;
  duration_ms: number;
  status: string;
  status_message: string;
  job_id: string;
  attributes: Record<string, string | number | boolean | string[]>;
}

export function getOpsMetrics(hours = 168, signal?: AbortSignal): Promise<OpsMetrics> {
  return get<OpsMetrics>(`/metrics?hours=${hours}`, signal);
}

export function getOpsRuns(limit = 25, signal?: AbortSignal): Promise<OpsRun[]> {
  return get<OpsRun[]>(`/runs?limit=${limit}`, signal);
}

export function getProjectCost(projectId: string, signal?: AbortSignal): Promise<ProjectCost> {
  return get<ProjectCost>(`/projects/${encodeURIComponent(projectId)}/cost`, signal);
}

export function getOpsTrace(correlationId: string, signal?: AbortSignal): Promise<TraceSpan[]> {
  return get<TraceSpan[]>(`/traces/${encodeURIComponent(correlationId)}`, signal);
}
