// Corporate-action markers (docs/corporate-actions.md). Display only: no detector, scan or
// score reads corporate actions. Each action is drawn on the bar of its ex-date:
//   - 1H / 4H / 1D: the first bar of that session; no marker when the chart has no candle that
//     day (never moved to another day);
//   - 1W and longer: the bar containing the date (PatternChart snaps it).
import type { CorpAction, CorpActionsPayload } from "../api/corpactions";
import type { ChartMarker } from "./PatternChart";

export const CORP_COLORS = {
  split: "#F5C542", // split / bonus / consolidation: the share count changes
  other: "#C792EA", // rights / demerger / buyback
  dividend: "#3FBF9A",
};

const SHARE_COUNT = new Set(["split", "bonus", "consolidation"]);
const SESSION_S = 6.25 * 3600; // 09:15 -> 15:30 IST

/** Ex-date (YYYY-MM-DD) -> that session's bar start: 09:15 IST in Unix seconds. */
export function exDateTime(iso: string): number {
  const [y, m, d] = iso.split("-").map(Number);
  return Date.UTC(y, m - 1, d, 3, 45) / 1000;
}

/** First bar of the session starting at `t` (sorted bar starts), or null. */
function sessionBar(times: number[], t: number): number | null {
  let lo = 0;
  let hi = times.length;
  while (lo < hi) {
    const mid = (lo + hi) >> 1;
    if (times[mid] < t) lo = mid + 1;
    else hi = mid;
  }
  return lo < times.length && times[lo] < t + SESSION_S ? times[lo] : null;
}

export interface CorpMarkerOptions {
  timeframe: string;
  /** the chart's bar starts, ascending */
  times: number[];
  /** splits, bonuses, consolidations, rights, demergers, buybacks */
  others: boolean;
  dividends: boolean;
}

export function corpActionMarkers(actions: CorpAction[], o: CorpMarkerOptions): ChartMarker[] {
  const sessionBars = o.timeframe === "1h" || o.timeframe === "4h" || o.timeframe === "1d";
  const out: ChartMarker[] = [];
  for (const a of actions) {
    const div = a.kind === "dividend";
    if (div ? !o.dividends : !o.others) continue;
    let t = exDateTime(a.ex_date);
    if (sessionBars) {
      const bar = sessionBar(o.times, t);
      if (bar === null) continue;
      t = bar;
    }
    out.push({
      t,
      position: div ? "below" : "above",
      shape: div ? "circle" : "square",
      color: div ? CORP_COLORS.dividend : SHARE_COUNT.has(a.kind) ? CORP_COLORS.split : CORP_COLORS.other,
      text: a.label,
      role: div ? "dividend" : "corp_action",
    });
  }
  return out;
}

/** Which marker classes the payload has (Layers menu: greyed when there is nothing to draw). */
export function corpClasses(p: CorpActionsPayload | null): { others: boolean; dividends: boolean } {
  const acts = p?.actions ?? [];
  return { others: acts.some((a) => a.kind !== "dividend"), dividends: acts.some((a) => a.kind === "dividend") };
}

const fmtDate = (iso: string) => {
  const [y, m, d] = iso.split("-").map(Number);
  return `${d} ${["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"][m - 1]} ${y}`;
};

/** One line for the chart preview: the latest share-count change, the latest dividend and the next announced action. */
export function corpSummary(p: CorpActionsPayload | null): string | null {
  if (!p) return null;
  const parts: string[] = [];
  const last = (pred: (a: CorpAction) => boolean) => [...p.actions].reverse().find(pred);
  const other = last((a) => a.kind !== "dividend");
  const div = last((a) => a.kind === "dividend");
  if (other) parts.push(`${other.label} ex ${fmtDate(other.ex_date)}`);
  if (div) parts.push(`${div.label} ex ${fmtDate(div.ex_date)}`);
  const next = p.upcoming[0];
  if (next) parts.push(`next: ${next.label} ex ${fmtDate(next.ex_date)}`);
  if (!parts.length) return null;
  const yahooOnly = p.sources.length === 1 && p.sources[0] === "yahoo";
  return parts.join(" · ") + (yahooOnly ? " (Yahoo; NSE list not fetched yet)" : "");
}
