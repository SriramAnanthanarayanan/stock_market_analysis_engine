// Watchlist: user-defined categories, items with a status, trade levels, a review
// date and a notes journal (backend/app/watchlist.py, docs/watchlist.md).
// Per user like drawings: the X-PAS-User header (drawingUser()).

import { ApiError } from "./client";
import { drawingUser } from "./advanced";

export type WatchStatus = "watching" | "ready" | "in_trade" | "closed" | "dropped";
export type Instrument = "stock" | "index";

export const WATCH_STATUSES: { key: WatchStatus; label: string; cls: string }[] = [
  { key: "watching", label: "Watching", cls: "text-developing" },
  { key: "ready", label: "Ready (near entry)", cls: "text-forming" },
  { key: "in_trade", label: "In trade", cls: "text-up" },
  { key: "closed", label: "Closed", cls: "text-muted" },
  { key: "dropped", label: "Dropped", cls: "text-down" },
];

export interface WatchCategory {
  id: number;
  name: string;
  color: string;
  description: string | null;
  sort_order: number;
  count: number;
  created_at: string;
  updated_at: string;
}

export interface WatchItem {
  id: number;
  category_id: number;
  symbol: string;
  instrument: Instrument;
  company: string | null;
  industry: string | null;
  status: WatchStatus;
  status_label: string;
  reason: string | null;
  timeframe: string | null;
  source: string | null;
  added_at: string;
  added_price: number | null;
  added_price_date: string | null;
  added_price_basis: string | null;
  entry_price: number | null;
  stop_price: number | null;
  target_price: number | null;
  review_on: string | null;
  review_due: boolean;
  version: number;
  updated_at: string;
  last_close: number | null;
  last_date: string | null;
  price_basis: string | null;
  ref_close: number | null;
  change_since_added: number | null;
  change_note: string | null;
  to_entry: number | null;
  to_stop: number | null;
  to_target: number | null;
  risk_reward: number | null;
  notes_count: number;
  last_note: { text: string; created_at: string } | null;
  confluence: { score: number; band: string; snapshot_at: string } | null;
}

export interface WatchNote {
  id: number;
  item_id: number;
  kind: "note" | "added" | "status" | "moved" | "levels";
  text: string;
  price: number | null;
  price_date: string | null;
  created_at: string;
  updated_at: string | null;
}

export interface WatchListing {
  owner: string;
  statuses: Record<WatchStatus, string>;
  categories: WatchCategory[];
  items: WatchItem[];
  time: string;
}

export interface Membership {
  item_id: number;
  category_id: number;
  category: string;
  color: string;
  status: WatchStatus;
  version: number;
  reason: string | null;
  review_on: string | null;
}

export interface ItemIn {
  symbol: string;
  instrument?: Instrument;
  category_id?: number | null;
  category_name?: string | null;
  status?: WatchStatus;
  reason?: string | null;
  note?: string | null;
  timeframe?: string | null;
  source?: string | null;
  entry_price?: number | null;
  stop_price?: number | null;
  target_price?: number | null;
  review_on?: string | null;
}

export type ItemPatch = Partial<Pick<ItemIn, "category_id" | "status" | "reason" | "timeframe" | "entry_price" | "stop_price" | "target_price" | "review_on">> & { version: number };

export class WatchConflict extends ApiError {}

async function wreq<T>(path: string, init?: RequestInit): Promise<T> {
  const res = await fetch(path, { ...init, headers: { Accept: "application/json", "Content-Type": "application/json", "X-PAS-User": drawingUser() } });
  if (!res.ok) {
    let msg = `${res.status} ${res.statusText}`;
    try {
      const body = await res.json();
      const d = body?.detail;
      if (d) msg = typeof d === "string" ? d : (d.message ?? (Array.isArray(d) ? d.map((x: { msg?: string }) => x.msg).join("; ") : JSON.stringify(d)));
    } catch {
      /* keep status text */
    }
    throw res.status === 409 ? new WatchConflict(409, msg) : new ApiError(res.status, msg);
  }
  if (res.status === 204) return undefined as T;
  return (await res.json()) as T;
}

const J = (body: unknown) => JSON.stringify(body);

export const watchApi = {
  list: () => wreq<WatchListing>("/api/watchlist"),
  membership: (symbol: string, instrument: Instrument = "stock") =>
    wreq<{ symbol: string; items: Membership[]; categories: { id: number; name: string; color: string }[] }>(
      `/api/watchlist/symbol?symbol=${encodeURIComponent(symbol)}&instrument=${instrument}`,
    ),
  createCategory: (name: string, color?: string | null, description?: string | null) =>
    wreq<WatchCategory>("/api/watchlist/categories", { method: "POST", body: J({ name, color: color ?? undefined, description: description ?? undefined }) }),
  updateCategory: (id: number, patch: Partial<Pick<WatchCategory, "name" | "color" | "description" | "sort_order">>) =>
    wreq<WatchCategory>(`/api/watchlist/categories/${id}`, { method: "PATCH", body: J(patch) }),
  orderCategories: (ids: number[]) => wreq<WatchCategory[]>("/api/watchlist/categories/order", { method: "PUT", body: J({ ids }) }),
  deleteCategory: (id: number, moveTo?: number | null) =>
    wreq<{ deleted: number; moved: number }>(`/api/watchlist/categories/${id}${moveTo ? `?move_to=${moveTo}` : ""}`, { method: "DELETE" }),
  addItem: (body: ItemIn) => wreq<{ item: WatchItem; category: WatchCategory; created: boolean }>("/api/watchlist/items", { method: "POST", body: J(body) }),
  updateItem: (id: number, patch: ItemPatch) => wreq<WatchItem>(`/api/watchlist/items/${id}`, { method: "PATCH", body: J(patch) }),
  deleteItem: (id: number) => wreq<void>(`/api/watchlist/items/${id}`, { method: "DELETE" }),
  notes: (id: number) => wreq<WatchNote[]>(`/api/watchlist/items/${id}/notes`),
  addNote: (id: number, text: string) => wreq<WatchNote>(`/api/watchlist/items/${id}/notes`, { method: "POST", body: J({ text }) }),
  editNote: (noteId: number, text: string) => wreq<WatchNote>(`/api/watchlist/notes/${noteId}`, { method: "PATCH", body: J({ text }) }),
  deleteNote: (noteId: number) => wreq<void>(`/api/watchlist/notes/${noteId}`, { method: "DELETE" }),
  importJson: (payload: unknown) =>
    wreq<{ categories_created: number; items_created: number; items_updated: number; items_kept_newer: number; notes_added: number; skipped: number }>("/api/watchlist/import", {
      method: "POST",
      body: J(payload),
    }),
  exportUrl: (format: "json" | "csv") => `/api/watchlist/export?format=${format}&user=${encodeURIComponent(drawingUser())}`,
};
