/**
 * Has this project got a finished tour to show?
 *
 * `tour` is the 360-degree panorama tour (outputs/web/tour.json) - what the
 * `preview` job writes today. `preview` (previews/preview.mp4) and `outputs`
 * (outputs/manifest.json) are the older video artefacts and still count, but a
 * project whose only artefact is the panorama tour used to read as "nothing
 * rendered" after a reload and drop back to the Generate step, although the tour
 * was there and the server was serving it (found live, 2026-10-08).
 */
export function tourIsReady(checkpoints: Record<string, boolean> | null | undefined): boolean {
  return Boolean(checkpoints && (checkpoints.tour || checkpoints.preview || checkpoints.outputs));
}
