// Corporate actions (backend/app/corpactions.py, docs/corporate-actions.md): splits, bonuses,
// dividends, rights, demergers and buybacks from NSE's corporate-action list (Yahoo's split /
// dividend history until that list has been fetched).

import { qs, request } from "./client";

export type CorpActionKind = "split" | "bonus" | "consolidation" | "dividend" | "rights" | "demerger" | "buyback";

export interface CorpAction {
  /** ex-date, YYYY-MM-DD (IST) */
  ex_date: string;
  kind: CorpActionKind;
  label: string;
  /** NSE's announcement text (null for Yahoo events) */
  subject: string | null;
  /** dividend per share in rupees (null when NSE gives a percentage) */
  amount: number | null;
  /** shares after / before for splits and bonuses (2 = 1:1 bonus or a 10 -> 5 split); < 1 for consolidations */
  factor: number | null;
  ratio: string | null;
  record_date: string | null;
  source: "nse" | "yahoo";
}

export interface CorpActionsPayload {
  symbol: string;
  /** ex-date today or earlier, oldest first */
  actions: CorpAction[];
  /** announced, ex-date after today */
  upcoming: CorpAction[];
  sources: string[];
  nse_years: number[];
}

export interface CorpActionsStatus {
  nse_actions: number;
  yahoo_actions: number;
  nse_years: [number, number] | null;
  last_fetch: string | null;
  errors: { key: string; error: string | null; at: string | null }[];
  job: Record<string, unknown>;
  network_enabled: boolean;
}

export const corpActionsApi = {
  symbol: (symbol: string) => request<CorpActionsPayload>(`/api/corporate-actions${qs({ symbol })}`),
  status: () => request<CorpActionsStatus>("/api/corporate-actions/status"),
  refresh: (force = false) => request<Record<string, unknown>>(`/api/corporate-actions/refresh${qs({ force: force || null })}`, { method: "POST" }),
};
