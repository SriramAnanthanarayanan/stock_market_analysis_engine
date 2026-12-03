// Shared watchlist state: the Watchlist page and the "Watchlist" button of the chart
// preview read the same listing, so a change in one shows in the other at once.

import { useCallback, useEffect, useSyncExternalStore } from "react";
import { watchApi, type WatchListing } from "../api/watchlist";

let listing: WatchListing | null = null;
let error: string | null = null;
let inflight: Promise<WatchListing | null> | null = null;
const listeners = new Set<() => void>();
const emit = () => listeners.forEach((l) => l());

export function reloadWatchlist(): Promise<WatchListing | null> {
  if (inflight) return inflight;
  inflight = watchApi
    .list()
    .then((r) => {
      listing = r;
      error = null;
      return r;
    })
    .catch((e) => {
      error = String(e?.message ?? e);
      return listing;
    })
    .finally(() => {
      inflight = null;
      emit();
    });
  return inflight;
}

function subscribe(l: () => void) {
  listeners.add(l);
  return () => listeners.delete(l);
}

/** The whole watchlist (loaded on first use); ``reload`` after a change. */
export function useWatchlist(): { data: WatchListing | null; error: string | null; reload: () => Promise<WatchListing | null> } {
  const data = useSyncExternalStore(subscribe, () => listing);
  const err = useSyncExternalStore(subscribe, () => error);
  useEffect(() => {
    if (!listing && !inflight) void reloadWatchlist();
  }, []);
  const reload = useCallback(() => reloadWatchlist(), []);
  return { data, error: err, reload };
}

/** Where a page / scanner name for "added from" comes from: the path of the page. */
export function sourceOfPath(pathname: string): string {
  const p = pathname.replace(/^\/+|\/+$/g, "");
  if (!p) return "pattern scanner";
  return p.split("/")[0].replace(/-/g, " ");
}
