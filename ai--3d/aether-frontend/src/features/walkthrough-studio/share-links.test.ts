/**
 * The Save & share step makes links that work for people who are not signed in.
 *
 * Found live on 2026-10-08: the step showed `/w/<projectId>` with no token and
 * promised "the link opens the 360° tour on any phone". The project id no longer
 * authorises anything (P0-SEC-004), the frontend never minted a token, and every
 * visitor but the owner got a 401.
 */
import { readFileSync } from "node:fs";
import { join } from "node:path";

import { describe, expect, it } from "vitest";

import { absoluteShareUrl, describeLink, EXPIRY_CHOICES, linkStatus, toListedLinks } from "./share-links";

const read = (rel: string) => readFileSync(join(process.cwd(), "src/features/walkthrough-studio", rel), "utf8");
// Local-time constructors throughout: "today" and "tomorrow" are calendar days in the reader's own
// timezone, so a test pinned to UTC would pass in one country and fail in another.
const at = (day: number, hour = 12) => new Date(2026, 9, day, hour, 0, 0);
const NOW = at(8);

describe("absoluteShareUrl", () => {
  it("joins the server's relative link to this site, keeping the token", () => {
    expect(absoluteShareUrl("http://localhost:3001", "/w/proj_1?k=abc_DEF-123")).toBe("http://localhost:3001/w/proj_1?k=abc_DEF-123");
  });

  it("works for a deployed origin", () => {
    expect(absoluteShareUrl("https://allure.example", "/w/proj_1?k=t")).toBe("https://allure.example/w/proj_1?k=t");
  });
});

describe("what the person may choose", () => {
  it("offers 'until I turn it off' first and imposes no expiry", () => {
    expect(EXPIRY_CHOICES[0]).toEqual({ label: "Until I turn it off", days: null });
    expect(EXPIRY_CHOICES.map((c) => c.days)).toEqual([null, 7, 30]);
  });
});

describe("linkStatus and describeLink", () => {
  it("an open-ended link reads 'until you turn it off'", () => {
    const l = { token_id: "a", label: "Family", expires_at: null, revoked_at: null, active: true };
    expect(linkStatus(l)).toBe("active");
    expect(describeLink(l, NOW)).toBe("Family · until you turn it off");
  });

  it("counts the days left on an expiring link", () => {
    const base = { token_id: "a", label: "Designer", revoked_at: null, active: true };
    expect(describeLink({ ...base, expires_at: at(15).toISOString() }, NOW)).toBe("Designer · expires in 7 days");
    expect(describeLink({ ...base, expires_at: at(9).toISOString() }, NOW)).toBe("Designer · expires tomorrow");
    expect(describeLink({ ...base, expires_at: at(8, 18).toISOString() }, NOW)).toBe("Designer · expires today");
  });

  it("six hours left is still today; just past midnight is tomorrow", () => {
    const base = { token_id: "a", label: "L", revoked_at: null, active: true };
    expect(describeLink({ ...base, expires_at: at(8, 18).toISOString() }, at(8, 12))).toBe("L · expires today");
    expect(describeLink({ ...base, expires_at: at(9, 1).toISOString() }, at(8, 23))).toBe("L · expires tomorrow");
  });

  it("a link the person turned off reads 'turned off', even if it had also expired", () => {
    const l = { token_id: "a", label: "Old", expires_at: "2026-01-01T00:00:00Z", revoked_at: "2026-10-01T00:00:00Z", active: false };
    expect(linkStatus(l)).toBe("turned off");
    expect(describeLink(l, NOW)).toBe("Old · turned off");
  });

  it("an expired link reads 'expired'", () => {
    expect(describeLink({ token_id: "a", label: "Old", expires_at: "2026-10-01T00:00:00Z", revoked_at: null, active: false }, NOW)).toBe("Old · expired");
  });

  it("falls back to a plain name when a link has no label", () => {
    expect(describeLink({ token_id: "a", label: "  ", active: true }, NOW)).toBe("Share link · until you turn it off");
  });

  it("does not claim an expiry it cannot read", () => {
    expect(describeLink({ token_id: "a", expires_at: "not a date", active: true }, NOW)).toBe("Share link · until you turn it off");
  });
});

describe("toListedLinks reads the loosely typed list safely", () => {
  it("keeps well-formed links and their fields", () => {
    const [l] = toListedLinks([{ token_id: "abc123", scope: "tour", label: "x", created_at: "t", expires_at: null, revoked_at: null, active: true }]);
    expect(l).toEqual({ token_id: "abc123", label: "x", created_at: "t", expires_at: null, revoked_at: null, active: true });
  });

  it("drops an entry with no usable id, since it could not be turned off", () => {
    expect(toListedLinks([{ label: "no id" }, { token_id: 7 }, { token_id: "" }, null, "x", { token_id: "ok" }]).map((l) => l.token_id)).toEqual(["ok"]);
  });

  it("copes with anything that is not a list", () => {
    expect(toListedLinks(undefined)).toEqual([]);
    expect(toListedLinks({ links: [] })).toEqual([]);
    expect(toListedLinks("nope")).toEqual([]);
  });

  it("does not trust a non-boolean `active`", () => {
    expect(toListedLinks([{ token_id: "a", active: "yes" }])[0].active).toBeUndefined();
  });
});

describe("the Studio's Save & share step", () => {
  const studio = read("components/walkthrough-studio.tsx");
  const panel = read("components/share-links-panel.tsx");

  it("makes links with the panel, and no longer shows the bare /w/<projectId> link", () => {
    expect(studio).toContain("<ShareLinksPanel projectId={project.project_id} />");
    expect(studio).not.toMatch(/\/w\/\$\{project\.project_id\}/);
  });

  it("the panel mints a token, shows the full URL it got back, and can turn a link off", () => {
    expect(panel).toContain("createShareLink(projectId");
    expect(panel).toContain("absoluteShareUrl(window.location.origin, made.url)");
    expect(panel).toContain("revokeShareLink(projectId");
  });

  it("the panel shows the server's once-only note, so the person knows the link cannot be reprinted", () => {
    expect(panel).toContain("fresh.note");
  });
});
