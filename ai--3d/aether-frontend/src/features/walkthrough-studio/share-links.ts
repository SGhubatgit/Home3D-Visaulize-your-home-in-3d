/**
 * Share links for the Save & share step.
 *
 * Found live on 2026-10-08: the step showed `/w/<projectId>` with no token, and
 * promised "the link opens the 360° tour on any phone". Since P0-SEC-004 the
 * project id no longer authorises anything - a visitor needs a capability token
 * (`?k=`) minted by POST /projects/{id}/share - and the frontend never minted
 * one. Anyone not signed in as the owner got a 401. These are the pure parts of
 * the fix: what the person can choose, and how a link is shown.
 */

/** What the person may choose. An expiry is offered, never imposed (the server's own rule). */
export const EXPIRY_CHOICES: { label: string; days: number | null }[] = [
  { label: "Until I turn it off", days: null },
  { label: "7 days", days: 7 },
  { label: "30 days", days: 30 },
];

export interface ListedLink {
  token_id: string;
  label?: string;
  created_at?: string;
  expires_at?: string | null;
  revoked_at?: string | null;
  active?: boolean;
}

/**
 * The API types the list loosely (`list[Obj]`), so a cast would hide a mismatch.
 * Read each field for what it is, and drop an entry with no usable id - it
 * could not be turned off anyway.
 */
export function toListedLinks(raw: unknown): ListedLink[] {
  if (!Array.isArray(raw)) return [];
  const text = (v: unknown) => (typeof v === "string" ? v : undefined);
  const out: ListedLink[] = [];
  for (const r of raw) {
    if (!r || typeof r !== "object") continue;
    const o = r as Record<string, unknown>;
    const id = text(o.token_id);
    if (!id) continue;
    out.push({
      token_id: id,
      label: text(o.label),
      created_at: text(o.created_at),
      expires_at: text(o.expires_at) ?? null,
      revoked_at: text(o.revoked_at) ?? null,
      active: typeof o.active === "boolean" ? o.active : undefined,
    });
  }
  return out;
}

/** `/w/proj_x?k=token` (what the server returns) -> a link that can be pasted anywhere. */
export function absoluteShareUrl(origin: string, path: string): string {
  return new URL(path, origin).toString();
}

export type LinkStatus = "active" | "expired" | "turned off";

/** The status the person reads. Revoked beats expired: it is the one they did on purpose. */
export function linkStatus(link: ListedLink): LinkStatus {
  if (link.revoked_at) return "turned off";
  return link.active === false ? "expired" : "active";
}

/** "Sent to family · until you turn it off" / "· expires 14 Oct" / "· turned off". */
export function describeLink(link: ListedLink, now: Date = new Date()): string {
  const name = link.label?.trim() || "Share link";
  const status = linkStatus(link);
  if (status === "turned off") return `${name} · turned off`;
  if (status === "expired") return `${name} · expired`;
  if (!link.expires_at) return `${name} · until you turn it off`;
  const when = new Date(link.expires_at);
  if (Number.isNaN(when.getTime())) return `${name} · until you turn it off`;
  // Calendar days, not elapsed 24-hour blocks: a link with six hours left expires TODAY,
  // not "tomorrow". Rounding makes the day count safe across a daylight-saving change.
  const startOfDay = (d: Date) => new Date(d.getFullYear(), d.getMonth(), d.getDate()).getTime();
  const days = Math.round((startOfDay(when) - startOfDay(now)) / 86_400_000);
  return `${name} · ${days <= 0 ? "expires today" : days === 1 ? "expires tomorrow" : `expires in ${days} days`}`;
}
