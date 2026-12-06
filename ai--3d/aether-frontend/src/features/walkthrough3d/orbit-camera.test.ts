/**
 * Switching back to Orbit puts the camera on the overview shot.
 *
 * Found live on 2026-10-08: after Walk or Guided tour, Orbit left the viewer
 * inside the apartment looking up at the ceiling. The Canvas makes one camera,
 * the walk and tour rigs move it, and OrbitControls takes it as it finds it.
 *
 * Camera maths runs on a real three.js camera, which needs no WebGL.
 */
import { readFileSync } from "node:fs";
import { join } from "node:path";

import * as THREE from "three";
import { describe, expect, it } from "vitest";

import { OVERVIEW_POSITION, OVERVIEW_TARGET, resetToOverview } from "./components/camera-rigs";

const viewSource = readFileSync(join(process.cwd(), "src/features/walkthrough3d/components/walkthrough3d-view.tsx"), "utf8");

/** What the walk and tour rigs do to the shared camera. */
function wanderInsideTheRoom(camera: THREE.PerspectiveCamera) {
  camera.position.set(3, 1.6, 2);
  camera.lookAt(6, 2.4, 2.1);                    // looking up and across, as the tour ended
  camera.up.set(0.3, 1, 0.1).normalize();
}

describe("resetToOverview", () => {
  it("returns a camera that wandered inside the room to the overview position", () => {
    const camera = new THREE.PerspectiveCamera(55, 1.6, 0.1, 1000);
    wanderInsideTheRoom(camera);
    expect(camera.position.toArray()).not.toEqual([...OVERVIEW_POSITION]);
    resetToOverview(camera);
    expect(camera.position.toArray()).toEqual([...OVERVIEW_POSITION]);
  });

  it("makes it look at the orbit target, not up at the ceiling", () => {
    const camera = new THREE.PerspectiveCamera(55, 1.6, 0.1, 1000);
    wanderInsideTheRoom(camera);
    resetToOverview(camera);
    const forward = new THREE.Vector3(0, 0, -1).applyQuaternion(camera.quaternion);
    const toTarget = new THREE.Vector3(...OVERVIEW_TARGET).sub(camera.position).normalize();
    expect(forward.dot(toTarget)).toBeGreaterThan(0.9999);
    expect(forward.y).toBeLessThan(0);              // looking DOWN at the apartment from above
  });

  it("restores an upright camera", () => {
    const camera = new THREE.PerspectiveCamera(55, 1.6, 0.1, 1000);
    wanderInsideTheRoom(camera);
    resetToOverview(camera);
    expect(camera.up.toArray()).toEqual([0, 1, 0]);
    const camUp = new THREE.Vector3(0, 1, 0).applyQuaternion(camera.quaternion);
    expect(camUp.y).toBeGreaterThan(0);
  });

  it("is idempotent: resetting twice gives the same camera", () => {
    const a = new THREE.PerspectiveCamera(55, 1.6, 0.1, 1000);
    resetToOverview(a);
    const once = a.quaternion.clone();
    resetToOverview(a);
    expect(a.quaternion.angleTo(once)).toBeLessThan(1e-6);   // a millionth of a radian: float32 rounding, not drift
  });
});

describe("the viewer uses it", () => {
  it("mounts the reset in the Orbit branch, before OrbitControls takes the camera", () => {
    const orbit = viewSource.slice(viewSource.indexOf('mode === "orbit" ? ('));
    const reset = orbit.indexOf("<OverviewCamera");
    const controls = orbit.indexOf("<OrbitControls");
    expect(reset).toBeGreaterThan(-1);
    expect(controls).toBeGreaterThan(-1);
    expect(reset).toBeLessThan(controls);
  });

  it("starts the canvas, and orbits, from the same shot", () => {
    expect(viewSource).toContain("camera={{ position: OVERVIEW_POSITION");
    expect(viewSource).toContain("target={OVERVIEW_TARGET}");
    expect(viewSource).not.toMatch(/position: \[10, 8, 10\]/);   // no second copy of the number to drift
  });
});
