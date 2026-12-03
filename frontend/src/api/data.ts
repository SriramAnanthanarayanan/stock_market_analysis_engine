// Data source (Yahoo by default, or the user's broker through OpenAlgo) and the
// data status / health / logs pages (backend/app/datasource.py, app/api/data.py).

import { request } from "./client";

export type SourceName = "yahoo" | "openalgo";

export interface ConnTestStep {
  step: string;
  ok: boolean;
  detail: string;
}

export interface ConnTest {
  ok: boolean;
  host: string;
  checked_at: string;
  symbol: string;
  broker?: string | null;
  intervals?: Record<string, string[]>;
  supports?: { "1d": boolean; "1h": boolean };
  sample?: { bars: number; first: string; last: string; last_close: number; last_volume: number | null };
  error?: string;
  error_kind?: string;
  latency_ms: number;
  steps: ConnTestStep[];
}

export interface ConnectionState {
  state: "connected" | "auth_error" | "unreachable" | "not_configured" | "not_used";
  broker?: string | null;
  message?: string | null;
  checked_at?: string;
  host?: string;
}

export interface DataSourceInfo {
  active: SourceName;
  provider: string;
  price_basis: string;
  price_basis_label: string;
  cache_folder: string;
  educational_use: boolean;
  disclaimer: string;
  activated_at: string | null;
  openalgo: {
    host: string;
    api_key_set: boolean;
    api_key_masked: string | null;
    exchange: string;
    source: "api" | "db";
    min_interval_s: number;
    verified_at: string | null;
    broker: string | null;
    intervals: Record<string, string[]> | null;
    last_test: ConnTest | null;
  };
  yahoo: { name: string; note: string };
  connection: ConnectionState | null;
  switch: { state: string; from?: string; to?: string; at?: string; saved_rows?: number; restored_rows?: number; rescan?: boolean; started_at?: string };
  scans_running: number;
  last_download_error: string | null;
  last_download_success: string | null;
}

export interface OpenAlgoSettingsIn {
  host?: string;
  api_key?: string;
  source?: "api" | "db";
  min_interval_s?: number;
  clear_key?: boolean;
}

export const dataSourceApi = {
  get: (check = true) => request<DataSourceInfo>(`/api/data-source?check=${check}`),
  saveOpenAlgo: (body: OpenAlgoSettingsIn) => request<DataSourceInfo>("/api/data-source/openalgo", { method: "PUT", body: JSON.stringify(body) }),
  test: (body: { host?: string; api_key?: string; symbol?: string } = {}) =>
    request<ConnTest>("/api/data-source/openalgo/test", { method: "POST", body: JSON.stringify(body) }),
  activate: (source: SourceName) => request<DataSourceInfo>("/api/data-source/activate", { method: "POST", body: JSON.stringify({ source }) }),
  checkConnection: () => request<ConnectionState>("/api/data-source/connection/check", { method: "POST" }),
};
