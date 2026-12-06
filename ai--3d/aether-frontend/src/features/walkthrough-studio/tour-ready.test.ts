/**
 * A finished 360-degree tour counts as one, so a page reload resumes to it.
 *
 * Found live on 2026-10-08: the tour was written and served, but the Studio
 * only looked for it when the old video checkpoints (`preview`, `outputs`) were
 * set - which the panorama tour never sets - so every reload fell back to
 * "Generate your 3D space".
 */
import { readFileSync } from "node:fs";
import { join } from "node:path";

import { describe, expect, it } from "vitest";

import { tourIsReady } from "./tour-ready";

describe("tourIsReady", () => {
  it("is true for the panorama tour alone: the case that was broken", () => {
    expect(tourIsReady({ tour: true, preview: false, outputs: false })).toBe(true);
  });

  it("still honours the older video artefacts", () => {
    expect(tourIsReady({ tour: false, preview: true, outputs: false })).toBe(true);
    expect(tourIsReady({ tour: false, preview: false, outputs: true })).toBe(true);
  });

  it("is false when nothing has been rendered", () => {
    expect(tourIsReady({ tour: false, preview: false, outputs: false, scene_blend: true, viewpoints: false })).toBe(false);
  });

  it("is not fooled by other checkpoints", () => {
    expect(tourIsReady({ scene_blend: true, walkthrough: true, viewpoints: true })).toBe(false);
  });

  it("copes with a missing map", () => {
    expect(tourIsReady(undefined)).toBe(false);
    expect(tourIsReady(null)).toBe(false);
    expect(tourIsReady({})).toBe(false);
  });
});

describe("the Studio uses it", () => {
  const src = readFileSync(join(process.cwd(), "src/features/walkthrough-studio/components/walkthrough-studio.tsx"), "utf8");

  it("decides whether to load the tour with tourIsReady, not the two video flags", () => {
    expect(src).toContain("tourIsReady(d.checkpoints)");
    expect(src).not.toMatch(/d\.checkpoints\.preview\s*\|\|\s*d\.checkpoints\.outputs/);
  });
});
