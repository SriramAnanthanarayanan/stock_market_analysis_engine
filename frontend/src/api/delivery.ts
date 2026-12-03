// NSE delivery % of every stock (backend/app/delivery.py, docs/delivery.md).

import { request } from "./client";

export interface DeliveryPoint {
  t: number;
  date?: string;
  week?: string;
  deliv_per: number | null;
  deliv_qty: number | null;
  volume: number | null;
  /** 1D: mean delivery % of the previous sessions (the session itself excluded). */
  avg_prev?: number | null;
  /** 1W: sessions with both quantities, and whether the week is over. */
  sessions?: number;
  complete?: boolean;
  /** Trade-for-trade series (BE / BZ): every trade is delivered (100 % by construction). */
  t2t: boolean;
}

export interface DeliverySeries {
  symbol: string;
  timeframe: "1d" | "1w";
  avg_sessions?: number;
  points: DeliveryPoint[];
  first: string | null;
  last: string | null;
}

export interface DeliveryRow {
  symbol: string;
  company: string | null;
  series: string;
  t2t: boolean;
  close: number | null;
  change_pct: number | null;
  volume: number | null;
  deliv_qty: number | null;
  deliv_per: number | null;
  avg_deliv_per: number | null;
  deliv_per_change: number | null;
  deliv_qty_ratio: number | null;
  volume_ratio: number | null;
  deliv_per_5d: number | null;
  history: number;
}

export interface DeliveryScreen {
  asof: string | null;
  items: DeliveryRow[];
  sessions: number;
  avg_sessions: number;
  universe: string;
  members?: number;
  without_row?: number;
}

export interface DeliveryStatus {
  sessions: number;
  first: string | null;
  last: string | null;
  latest_session: string;
  pending: string[];
  not_published: number;
  errors: { date: string; error: string }[];
  backfill_sessions: number;
  job: { state: string; done?: number; total?: number; stored?: number; progress?: string; error?: string; errors?: string[] };
  network_enabled: boolean;
}

export const deliveryApi = {
  status: () => request<DeliveryStatus>("/api/delivery/status"),
  refresh: (sessions?: number) => request<DeliveryStatus["job"]>(`/api/delivery/refresh${sessions ? `?sessions=${sessions}` : ""}`, { method: "POST" }),
  series: (symbol: string, timeframe: "1d" | "1w") => request<DeliverySeries>(`/api/delivery/series?symbol=${encodeURIComponent(symbol)}&timeframe=${timeframe}`),
  screen: (universe: string, avgSessions = 20) => request<DeliveryScreen>(`/api/delivery/screen?universe=${universe}&avg_sessions=${avgSessions}`),
};
