/**
 * Whether a press on the panorama starts a look-around drag.
 *
 * Found live on 2026-10-09: clicking a hotspot inside the panorama did nothing,
 * while the route chips below it worked. The hotspot sits inside the drag area,
 * and the drag area captured the pointer on every press. A captured pointer's
 * click is delivered to the capturing element, so the hotspot's button never
 * received it. A press on a control is the control's, not the start of a drag.
 */
export const CONTROL_SELECTOR = "button, a, input, select, textarea, [role='button']";

interface Closest {
  closest(selector: string): unknown;
}

export function startsLookDrag(target: unknown): boolean {
  if (!target || typeof (target as Partial<Closest>).closest !== "function") return true;
  return (target as Closest).closest(CONTROL_SELECTOR) == null;
}
