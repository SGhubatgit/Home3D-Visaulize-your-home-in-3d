/**
 * A material texture is a texture, not a photo of a room.
 *
 * Reported by the user on 2026-10-09: the floor and the coffee table of a
 * generated project were tiled with pictures of a furnished room. The viewer's
 * "local photo fallback" pointed oak, walnut, brass and terrazzo at files that
 * are byte-identical copies of the gallery's room photos (gallery-5.avif), and
 * linen and marble at gallery-1/2.
 */
import { createHash } from "node:crypto";
import { readdirSync, readFileSync, statSync } from "node:fs";
import { join } from "node:path";

import { describe, expect, it } from "vitest";

const ROOT = process.cwd();
const VIEWER = join(ROOT, "src/features/walkthrough3d");
const sha1 = (path: string) => createHash("sha1").update(readFileSync(path)).digest("hex");

function sources(dir: string): string[] {
  return readdirSync(dir).flatMap((name) => {
    const path = join(dir, name);
    if (statSync(path).isDirectory()) return sources(path);
    return /\.(ts|tsx)$/.test(name) && !/\.test\.tsx?$/.test(name) ? [path] : [];
  });
}

const galleryHashes = new Set(
  readdirSync(join(ROOT, "public/images/gallery")).map((f) => sha1(join(ROOT, "public/images/gallery", f))),
);

describe("3D viewer textures", () => {
  it("no longer falls back to the placeholder 'material' photos", () => {
    const materials = readFileSync(join(VIEWER, "utils/materials.ts"), "utf8");
    expect(materials).not.toContain("LOCAL_FALLBACK_MAPS");
    expect(materials).not.toMatch(/["'`]\/images\//);
  });

  it("still uses the registry's own maps when a material has them", () => {
    const materials = readFileSync(join(VIEWER, "utils/materials.ts"), "utf8");
    expect(materials).toContain("record.maps.color ? fileUrl(record.maps.color) : null");
  });

  it("every public image the viewer references is not a copy of a gallery room photo", () => {
    const referenced = sources(VIEWER).flatMap((file) =>
      [...readFileSync(file, "utf8").matchAll(/["'`](\/images\/[^"'`]+)["'`]/g)].map((m) => m[1]),
    );
    for (const ref of referenced) {
      expect(galleryHashes.has(sha1(join(ROOT, "public", ref))), `${ref} is a gallery room photo`).toBe(false);
    }
  });

  it("the guard above is real: the old oak 'texture' IS a gallery room photo", () => {
    expect(galleryHashes.has(sha1(join(ROOT, "public/images/materials/material-oak.avif")))).toBe(true);
  });
});
