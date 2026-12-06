/** P3-OBSERVABILITY-001: the dashboard shows rates honestly and lays traces out as a tree. */
import { readFileSync } from "node:fs";
import { join } from "node:path";

import { describe, expect, it } from "vitest";

import type { TraceSpan } from "./api/ops-api";
import { describeCategory, formatMs, formatQuantity, formatRate, spanFacts, waterfall } from "./ops-view";

const span = (id: string, parent: string, start: number, end: number, extra: Partial<TraceSpan> = {}): TraceSpan => ({
  span_id: id, trace_id: "t", parent_span_id: parent, name: id, kind: "INTERNAL", start_ns: start, end_ns: end,
  duration_ms: (end - start) / 1e6, status: "UNSET", status_message: "", job_id: "", attributes: {}, ...extra,
});

describe("formatRate", () => {
  it("says nothing was measured rather than 0%", () => {
    expect(formatRate(null)).toBe("—");
    expect(formatRate(undefined, 0)).toBe("—");
  });

  it("shows the sample size when given one", () => {
    expect(formatRate(0.5, 2)).toBe("50% (n=2)");
    expect(formatRate(0.0123)).toBe("1.2%");
    expect(formatRate(0)).toBe("0%");
  });
});

describe("formatMs", () => {
  it("picks a readable unit", () => {
    expect(formatMs(840)).toBe("840 ms");
    expect(formatMs(35_400)).toBe("35.4 s");
    expect(formatMs(900_000)).toBe("15.0 min");
    expect(formatMs(null)).toBe("—");
  });
});

describe("waterfall", () => {
  it("nests children under parents, in start order, on one time axis", () => {
    const rows = waterfall([
      span("stage2", "job", 60, 100), span("job", "", 0, 100), span("stage1", "job", 0, 50),
      span("call", "stage1", 10, 40),
    ]);
    expect(rows.map((r) => [r.span.span_id, r.depth])).toEqual([["job", 0], ["stage1", 1], ["call", 2], ["stage2", 1]]);
    expect(rows[0]).toMatchObject({ left: 0, width: 1 });
    expect(rows[3]).toMatchObject({ left: 0.6, width: 0.4 });
  });

  it("keeps a span whose parent is missing, as a root", () => {
    expect(waterfall([span("orphan", "gone", 0, 10)]).map((r) => r.depth)).toEqual([0]);
  });

  it("marks failed spans and never draws a zero-width bar", () => {
    const [row] = waterfall([span("x", "", 5, 5, { status: "ERROR" })]);
    expect(row.failed).toBe(true);
    expect(row.width).toBeGreaterThan(0);
  });

  it("is empty for an empty trace", () => {
    expect(waterfall([])).toEqual([]);
  });
});

describe("formatQuantity and describeCategory (P3-COST-001)", () => {
  it("speaks each unit plainly", () => {
    expect(formatQuantity(10_681, "input_tokens")).toBe("10.7 k tokens in");
    expect(formatQuantity(47.3, "gpu_seconds")).toBe("47.3 GPU-s");
    expect(formatQuantity(600, "gpu_seconds")).toBe("10.0 GPU-min");
    expect(formatQuantity(3 * 2 ** 20, "bytes")).toBe("3.0 MB");
    expect(formatQuantity(60, "credits")).toBe("60 credits");
  });

  it("shows money only when every line of the category is priced", () => {
    expect(describeCategory({ usd: 1.2, priced: true, quantities: { credits: 60 } })).toBe("$1.20 (60 credits)");
    expect(describeCategory({ usd: 0, priced: false, quantities: { gpu_seconds: 47.3 } })).toBe("47.3 GPU-s · unpriced");
  });

  it("says nothing was used rather than $0.00", () => {
    expect(describeCategory({ usd: 0, priced: true, quantities: {} })).toBe("—");
  });
});

describe("spanFacts", () => {
  it("shows the outcome, the error and the model facts, without prefixes", () => {
    const facts = spanFacts(span("s", "", 0, 1, { attributes: {
      "allure.outcome": "failed", "error.type": "RuntimeError", "gen_ai.usage.input_tokens": 812,
      "gen_ai.response.finish_reasons": ["stop"], "allure.correlation_id": "cid_x",
    } }));
    expect(facts).toEqual([["outcome", "failed"], ["error.type", "RuntimeError"], ["usage.input_tokens", "812"],
      ["response.finish_reasons", "stop"]]);
  });
});

describe("the ops page", () => {
  const dash = readFileSync(join(process.cwd(), "src/features/ops/components/ops-dashboard.tsx"), "utf8");

  it("tells a non-administrator why there is nothing to see", () => {
    expect(dash).toContain("Sign in as an administrator to see operations.");
    expect(dash).toContain("This page is for administrators.");
  });

  it("shows every metric the task names", () => {
    for (const label of ["Job success", "Retry rate", "Repair rate", "Escalation rate", "Queue, now", "GPU",
      "Model calls by agent", "Abstention by agent", "Cost", "Slowest stages", "Recent runs"]) {
      expect(dash).toContain(label);
    }
  });
});
