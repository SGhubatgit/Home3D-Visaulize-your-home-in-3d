/**
 * A failed photo reading waits for Retry instead of restarting itself
 * (found live 2026-10-15: five failing jobs in five minutes).
 */
import { readFileSync } from "node:fs";
import { join } from "node:path";

import { describe, expect, it } from "vitest";

import { type AutoStartState, shouldAutoStartElements } from "./auto-start";

const fresh: AutoStartState = {
  onMoodboard: true, hasProject: true, roomPainted: false, hasElementImages: false,
  elementsRunning: false, elementsJob: false, analyzeRunning: false, analyzeJob: false, analyzeFailed: false,
};

describe("shouldAutoStartElements", () => {
  it("starts on arrival when nothing has been tried", () => {
    expect(shouldAutoStartElements(fresh)).toBe(true);
  });

  it("does NOT restart after the reading failed (the loop)", () => {
    expect(shouldAutoStartElements({ ...fresh, analyzeJob: true, analyzeFailed: true })).toBe(false);
    expect(shouldAutoStartElements({ ...fresh, analyzeFailed: true })).toBe(false);
  });

  it("does not start a second reading once one has run this visit", () => {
    expect(shouldAutoStartElements({ ...fresh, analyzeJob: true })).toBe(false);
  });

  it("never starts while something is running", () => {
    expect(shouldAutoStartElements({ ...fresh, analyzeRunning: true })).toBe(false);
    expect(shouldAutoStartElements({ ...fresh, elementsRunning: true })).toBe(false);
    expect(shouldAutoStartElements({ ...fresh, elementsJob: true })).toBe(false);
  });

  it("has nothing to do off the step, without a project, or when the work exists", () => {
    expect(shouldAutoStartElements({ ...fresh, onMoodboard: false })).toBe(false);
    expect(shouldAutoStartElements({ ...fresh, hasProject: false })).toBe(false);
    expect(shouldAutoStartElements({ ...fresh, roomPainted: true })).toBe(false);
    expect(shouldAutoStartElements({ ...fresh, hasElementImages: true })).toBe(false);
  });
});

describe("the Studio uses it", () => {
  const studio = readFileSync(join(process.cwd(), "src/features/walkthrough-studio/components/walkthrough-studio.tsx"), "utf8");

  it("passes the reading's own outcome into the rule", () => {
    expect(studio).toContain("shouldAutoStartElements({");
    expect(studio).toContain("analyzeFailed: Boolean(analyzeJob.error)");
    expect(studio).toContain("analyzeJob: Boolean(analyzeJob.job)");
  });

  it("still offers Retry for a failed reading", () => {
    expect(studio).toContain("onRetry={() => void (elementImages ? runAnalyze(true) : runElements(true))}");
  });
});
