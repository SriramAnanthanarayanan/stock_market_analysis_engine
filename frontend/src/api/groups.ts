// Industry group ranking (backend/app/groups.py, docs/industry-groups.md).

import { request } from "./client";

export type GroupLevel = "sector" | "industry" | "basic_industry";
export type PeriodKey = "1w" | "1m" | "3m" | "6m" | "9m" | "12m";

export interface GroupRow {
  name: string;
  members: number;
  with_data: number;
  classified: boolean;
  ranked: boolean;
  rank: number | null;
  rank_1w: number | null;
  rank_4w: number | null;
  rank_13w: number | null;
  rank_26w: number | null;
  change_1w: number | null;
  change_4w: number | null;
  rs_rating: number | null;
  composite: number | null;
  /** rated on fewer periods than the full composite (a group / stock younger than 12 months) */
  composite_partial?: boolean;
  returns: Partial<Record<PeriodKey, number | null>>;
  vs_benchmark: Partial<Record<"1m" | "3m" | "6m" | "12m", number | null>>;
  breadth: { above_50?: number | null; above_200?: number | null; near_high?: number | null; new_high_week?: number | null };
  leaders: { symbol: string; rs_rating: number | null; composite: number | null }[];
  excluded_moves: number;
}

export interface ClassificationStatus {
  universe: number;
  classified: number;
  errors: number;
  due: number;
  last_fetch: string | null;
  job: { state: string; done?: number; total?: number; found?: number; failed?: number; stopped?: string | null; error?: string };
  network_enabled: boolean;
}

export interface GroupsResponse {
  level: GroupLevel;
  levels: Record<GroupLevel, string>;
  ready: boolean;
  job: { state: string; error?: string; seconds?: number };
  classification: ClassificationStatus;
  asof?: string | null;
  computed_at?: string;
  provider?: string;
  universe?: number;
  with_data?: number;
  benchmark?: string | null;
  benchmark_returns?: Partial<Record<PeriodKey, number | null>>;
  config?: { version: string; hash: string; weights: Record<string, number>; min_members: number; max_daily_move: number; near_high_pct: number; benchmark: string };
  groups?: GroupRow[];
  ranked?: number;
  unclassified?: number;
  stale?: boolean;
}

export interface MemberRow {
  symbol: string;
  company: string | null;
  last_close?: number;
  last_date?: string;
  returns: Partial<Record<PeriodKey, number | null>>;
  composite: number | null;
  composite_partial?: boolean;
  rs_rating: number | null;
  pct_from_high?: number | null;
  near_high?: boolean;
  above_50?: boolean | null;
  above_200?: boolean | null;
  new_high_week?: boolean | null;
}

export interface MembersResponse {
  ready: boolean;
  level: GroupLevel;
  group: GroupRow | null;
  items: MemberRow[];
  asof: string | null;
  benchmark_returns?: Partial<Record<PeriodKey, number | null>>;
}

export const groupsApi = {
  list: (level: GroupLevel) => request<GroupsResponse>(`/api/groups?level=${level}`),
  members: (level: GroupLevel, group: string) => request<MembersResponse>(`/api/groups/members?level=${level}&group=${encodeURIComponent(group)}`),
  refresh: () => request<{ state: string }>("/api/groups/refresh", { method: "POST" }),
  fetchClassification: (force = false) => request<{ state: string; message?: string }>(`/api/groups/classification/refresh${force ? "?force=true" : ""}`, { method: "POST" }),
};
