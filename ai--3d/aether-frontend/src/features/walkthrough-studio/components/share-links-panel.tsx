"use client";

import { Link2, Loader2 } from "lucide-react";
import { useCallback, useEffect, useState } from "react";

import { createShareLink, listShareLinks, revokeShareLink } from "@/features/studio/api/projects-api";
import {
  absoluteShareUrl,
  describeLink,
  EXPIRY_CHOICES,
  linkStatus,
  toListedLinks,
  type ListedLink,
} from "@/features/walkthrough-studio/share-links";

/**
 * The Save & share step's link maker.
 *
 * The step used to show `/w/<projectId>` with no token, which only the signed-in
 * owner could open; everyone else got a 401 (found live, 2026-10-08). A link
 * made here carries a capability token: it opens the 360-degree tour without an
 * account, shows nothing else, and can be turned off. The token is shown ONCE -
 * the server keeps only a hash - so a new link is displayed at once and a lost
 * one is replaced, not recovered.
 */
export function ShareLinksPanel({ projectId }: { projectId: string }) {
  const [links, setLinks] = useState<ListedLink[] | null>(null);
  const [fresh, setFresh] = useState<{ url: string; note: string } | null>(null);
  const [choice, setChoice] = useState(0);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [copied, setCopied] = useState(false);

  const refresh = useCallback(async () => {
    try {
      setLinks(toListedLinks((await listShareLinks(projectId)).links));
    } catch {
      setLinks([]);
    }
  }, [projectId]);

  useEffect(() => {
    setFresh(null);
    void refresh();
  }, [refresh]);

  const create = async () => {
    setBusy(true);
    setError(null);
    try {
      const made = await createShareLink(projectId, {
        label: "Shared from the Studio",
        expires_in_days: EXPIRY_CHOICES[choice].days,
      });
      setFresh({ url: absoluteShareUrl(window.location.origin, made.url), note: made.note });
      await refresh();
    } catch (e) {
      setError(e instanceof Error ? e.message : "Could not create the link.");
    } finally {
      setBusy(false);
    }
  };

  const turnOff = async (tokenId: string) => {
    setError(null);
    try {
      await revokeShareLink(projectId, tokenId);
      setFresh(null);
      await refresh();
    } catch (e) {
      setError(e instanceof Error ? e.message : "Could not turn the link off.");
    }
  };

  return (
    <div className="flex flex-col gap-3">
      <div className="flex flex-col gap-2 rounded-md border p-3">
        <p className="body-sm text-ink-soft">
          Make a link for family or a designer. It opens the 360° tour without an account, shows nothing else, and you can
          turn it off at any time.
        </p>
        <div className="flex flex-wrap items-center gap-2">
          <label htmlFor="share-lasts" className="caption text-ink-muted">Lasts</label>
          <select
            id="share-lasts"
            value={choice}
            onChange={(e) => setChoice(Number(e.target.value))}
            className="rounded-md border bg-transparent px-2 py-1 body-sm text-ink-soft"
          >
            {EXPIRY_CHOICES.map((c, i) => (
              <option key={c.label} value={i}>{c.label}</option>
            ))}
          </select>
          <button
            type="button"
            onClick={() => void create()}
            disabled={busy}
            className="ml-auto flex items-center gap-2 rounded-md bg-gold px-3 py-1.5 body-sm font-medium text-ink hover:opacity-90 disabled:opacity-40"
          >
            {busy ? <Loader2 className="size-4 animate-spin" /> : <Link2 className="size-4" />}
            Create link
          </button>
        </div>
      </div>

      {fresh ? (
        <div className="flex flex-col gap-1.5 rounded-md border border-gold p-3" role="status">
          <div className="flex items-center gap-2">
            <Link2 className="size-4 shrink-0 text-ink-muted" />
            <a href={fresh.url} target="_blank" rel="noreferrer" className="body-sm truncate text-ink-muted underline-offset-2 hover:underline">
              {fresh.url}
            </a>
            <button
              type="button"
              onClick={() => {
                void navigator.clipboard?.writeText(fresh.url).then(() => {
                  setCopied(true);
                  window.setTimeout(() => setCopied(false), 2000);
                });
              }}
              className="ml-auto shrink-0 rounded-md border px-3 py-1 body-sm text-ink-muted hover:bg-muted"
            >
              {copied ? "Copied" : "Copy link"}
            </button>
          </div>
          <p className="caption text-ink-muted">{fresh.note}</p>
        </div>
      ) : null}

      {links?.length ? (
        <ul className="flex flex-col divide-y rounded-md border" aria-label="Your share links">
          {links.map((l) => (
            <li key={l.token_id} className="flex items-center gap-2 p-2.5 caption text-ink-muted">
              <span className={linkStatus(l) === "active" ? "text-ink-soft" : "line-through"}>{describeLink(l)}</span>
              {linkStatus(l) === "active" ? (
                <button
                  type="button"
                  onClick={() => void turnOff(l.token_id)}
                  className="ml-auto rounded-md border px-2.5 py-1 hover:bg-muted"
                >
                  Turn off
                </button>
              ) : null}
            </li>
          ))}
        </ul>
      ) : null}

      {error ? <p role="alert" className="caption text-red-600">{error}</p> : null}
    </div>
  );
}
