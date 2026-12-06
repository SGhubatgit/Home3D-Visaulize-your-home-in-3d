/**
 * When the moodboard step may start reading the photos by itself.
 *
 * Only on arrival, when nothing has been tried yet. Found live on 2026-10-15:
 * the old check looked only at "is a job running" and "do pictures exist", so
 * a read that FAILED looked exactly like one that never ran and was restarted
 * at once - five failing jobs in five minutes, each costing the GPU a minute.
 */
export interface AutoStartState {
  onMoodboard: boolean;
  hasProject: boolean;
  roomPainted: boolean;
  hasElementImages: boolean;
  elementsRunning: boolean;
  elementsJob: boolean;
  analyzeRunning: boolean;
  /** a read was started in this visit (whatever its outcome) */
  analyzeJob: boolean;
  analyzeFailed: boolean;
}

export function shouldAutoStartElements(s: AutoStartState): boolean {
  if (!s.onMoodboard || !s.hasProject || s.roomPainted || s.hasElementImages) return false;
  if (s.elementsRunning || s.elementsJob || s.analyzeRunning) return false;
  // Tried already this visit: a failure waits for the Retry button.
  return !s.analyzeJob && !s.analyzeFailed;
}
