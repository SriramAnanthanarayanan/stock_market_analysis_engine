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

// ------------------------------------------------------------ data status
export type CacheInterval = "1d" | "1wk" | "1h";
export type CacheState = "ok" | "stale" | "missing" | "error" | "other_source";

export interface DownloadProgress {
  state: "checking" | "downloading" | "idle";
  mode: "full" | "incremental" | null;
  done: number;
  total: number;
  requested: number;
  failed: number;
  started_at?: string;
  finished_at?: string;
  updated_at?: string;
}

export interface IntervalCoverage {
  interval: CacheInterval;
  timeframe: string;
  label: string;
  universe: number;
  counts: Record<CacheState, number>;
  downloaded: number;
  downloaded_pct: number;
  up_to_date_pct: number;
  status: "complete" | "complete_with_errors" | "stale" | "incomplete" | "downloading" | "empty";
  status_text: string;
  expected_last_bar: string;
  latest_bar: string | null;
  earliest_bar: string | null;
  median_years: number | null;
  max_years: number | null;
  buckets: { label: string; count: number }[];
  progress: DownloadProgress | null;
  last_fetch: string | null;
}

export interface DatasetStatus {
  key: string;
  name: string;
  status: "ok" | "missing" | "error" | "running";
  detail: string;
  first?: string | null;
  last?: string | null;
  updated?: string | null;
  job?: Record<string, unknown>;
}

export interface StorageUsage {
  files: number;
  bytes: number;
}

export interface StorageLocation extends StorageUsage {
  key: string;
  label: string;
  path: string;
}

export type CacheFileFormat = "parquet" | "csv";

export interface CandleNamespace extends StorageUsage {
  namespace: string;
  label: string;
  path: string;
  intervals: ({ interval: string } & Record<CacheFileFormat, StorageUsage>)[];
}

export interface CacheConversion {
  state: "idle" | "running" | "done" | "skipped" | "stopped" | "error";
  target?: CacheFileFormat;
  total?: number;
  done?: number;
  converted?: number;
  already?: number;
  failed?: number;
  stale_removed?: number;
  tmp_removed?: number;
  bytes_before?: number;
  bytes_after?: number;
  started_at?: string;
  finished_at?: string;
  error?: string;
  skipped?: string;
  errors?: Record<string, string>;
}

/** Where the app keeps its data and how much space it takes (``app/storage.py``). */
export interface StorageSummary {
  cache_format: CacheFileFormat;
  requested_format: CacheFileFormat;
  parquet_available: boolean;
  pyarrow_version: string | null;
  warning: string | null;
  candles: CandleNamespace[];
  candle_files_other_format: number;
  locations: StorageLocation[];
  total_bytes: number;
  computed_at: string;
  conversion: CacheConversion;
}

export interface DataStatus {
  time: string;
  source: DataSourceInfo;
  intervals: IntervalCoverage[];
  datasets: DatasetStatus[];
  active_scans: { scan_id: string; timeframe: string; universe: string; phase: string; message: string | null; processed_symbols: number; total_symbols: number; trigger: string }[];
  network_enabled: boolean;
  storage?: StorageSummary;
}

export interface SymbolCache {
  symbol: string;
  company: string | null;
  industry: string | null;
  state: CacheState;
  first_ts: string | null;
  last_ts: string | null;
  rows: number | null;
  years: number | null;
  last_fetch_at: string | null;
  history_period: string | null;
  error: string | null;
  notes: string | null;
  provider: string | null;
}

export interface HealthIssue {
  symbol: string;
  company: string | null;
  check: string;
  severity: "error" | "warning" | "info";
  detail: string;
  count: number | null;
  dates: string[];
}

export interface HealthResult {
  interval: CacheInterval;
  checked_at: string;
  provider: string;
  price_basis: string;
  symbols_checked: number;
  symbols_with_issues: number;
  checks: { check: string; severity: "error" | "warning" | "info"; label: string; symbols: number }[];
  issues: HealthIssue[];
  split_reference: boolean;
}

export interface HealthStatus {
  job: { state: "idle" | "running" | "done" | "error"; done?: number; total?: number; started_at?: string; finished_at?: string; error?: string };
  result: HealthResult | null;
}

export interface DownloadErrorRow {
  id: number;
  scan_id: string | null;
  symbol: string;
  interval: string;
  occurred_at: string;
  error: string;
}

export const dataApi = {
  status: () => request<DataStatus>("/api/data/status"),
  symbols: (interval: CacheInterval, state?: string) =>
    request<{ interval: CacheInterval; summary: IntervalCoverage; states: Record<CacheState, string>; count: number; items: SymbolCache[] }>(
      `/api/data/symbols?interval=${interval}${state ? `&state=${encodeURIComponent(state)}` : ""}`,
    ),
  errors: (limit = 200) => request<{ total: number; items: DownloadErrorRow[]; groups: { error: string; count: number }[] }>(`/api/data/errors?limit=${limit}`),
  health: (interval: CacheInterval) => request<HealthStatus>(`/api/data/health?interval=${interval}`),
  runHealth: (interval: CacheInterval) => request<HealthStatus["job"]>(`/api/data/health/run?interval=${interval}`, { method: "POST" }),
  exportUrl: "/api/data/logs/export",
};
