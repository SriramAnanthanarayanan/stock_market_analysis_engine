import { useEffect, useSyncExternalStore } from "react";
import { dataSourceApi, type DataSourceInfo } from "../api/data";

/**
 * The active data source, shared by the header banner and the data pages through
 * one poller (every 60 s; the backend caches its broker ping for 60 s too).
 */
const POLL_MS = 60000;

let snapshot: DataSourceInfo | null = null;
const listeners = new Set<() => void>();
let timer: number | undefined;

async function poll(): Promise<void> {
  try {
    snapshot = await dataSourceApi.get(true);
    listeners.forEach((l) => l());
  } catch {
    /* backend restarting: keep the last state */
  } finally {
    window.clearTimeout(timer);
    timer = listeners.size ? window.setTimeout(() => void poll(), POLL_MS) : undefined;
  }
}

/** Reload now (after saving settings or switching the source). */
export function refreshDataSource(next?: DataSourceInfo): void {
  if (next) {
    snapshot = next;
    listeners.forEach((l) => l());
    return;
  }
  void poll();
}

function subscribe(l: () => void): () => void {
  listeners.add(l);
  if (timer === undefined) void poll();
  return () => {
    listeners.delete(l);
    if (!listeners.size) {
      window.clearTimeout(timer);
      timer = undefined;
    }
  };
}

export function useDataSource(): DataSourceInfo | null {
  const value = useSyncExternalStore(subscribe, () => snapshot);
  useEffect(() => undefined, []);
  return value;
}
