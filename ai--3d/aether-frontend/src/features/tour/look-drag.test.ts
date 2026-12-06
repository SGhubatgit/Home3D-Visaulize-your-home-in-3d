/**
 * Clicking a hotspot inside the panorama moves the tour (found broken live on
 * 2026-10-09: the drag area captured the press, so the hotspot never got its click).
 */
import { readFileSync } from "node:fs";
import { join } from "node:path";

import { describe, expect, it } from "vitest";

import { CONTROL_SELECTOR, startsLookDrag } from "./look-drag";

/** A stand-in element: `closest` answers for the selector it is inside of. */
const inside = (control: boolean) => ({
  closest: (selector: string) => (control && selector === CONTROL_SELECTOR ? { tagName: "BUTTON" } : null),
});

describe("startsLookDrag", () => {
  it("a press on the picture starts a drag", () => {
    expect(startsLookDrag(inside(false))).toBe(true);
  });

  it("a press on a hotspot (or any control) is left to that control", () => {
    expect(startsLookDrag(inside(true))).toBe(false);
  });

  it("covers buttons and links, which is what a hotspot is", () => {
    expect(CONTROL_SELECTOR).toContain("button");
    expect(CONTROL_SELECTOR).toContain("a");
  });

  it("a target that is not an element (a text node, nothing) still drags", () => {
    expect(startsLookDrag(null)).toBe(true);
    expect(startsLookDrag({})).toBe(true);
  });
});

describe("the panorama tour uses it", () => {
  const tour = readFileSync(join(process.cwd(), "src/features/tour/components/panorama-tour.tsx"), "utf8");

  it("checks the press before capturing the pointer", () => {
    const check = tour.indexOf("if (!startsLookDrag(e.target)) return;");
    const capture = tour.indexOf("setPointerCapture(e.pointerId)");
    expect(check).toBeGreaterThan(-1);
    expect(capture).toBeGreaterThan(check);
  });

  it("hotspots still navigate through goTo", () => {
    expect(tour).toContain("onClick={() => onSelect(to.id)}");
    expect(tour).toContain("<Hotspot key={to.id} from={current} to={to} onSelect={goTo} />");
  });
});
