import { useEffect, useMemo, useRef, useState } from "react";
import { useSearchParams } from "react-router-dom";
import { WATCH_STATUSES, watchApi, type WatchCategory, type WatchItem, type WatchNote, type WatchStatus } from "../api/watchlist";
import { ErrorNote, Panel } from "../components/common";
import { DataTable, type Column } from "../components/DataTable";
import { fmtAgo, fmtDate, fmtDateTime, fmtNum, fmtPct } from "../lib/format";
import { SymbolButton, useOpenChart, type ChartRequest } from "../lib/openChart";
import type { ChartTimeframe } from "../lib/timeframes";
import { useWatchlist } from "../lib/watchlist";

const STATUS_META = Object.fromEntries(WATCH_STATUSES.map((s) => [s.key, s])) as Record<WatchStatus, (typeof WATCH_STATUSES)[number]>;
const KIND_LABEL: Record<WatchNote["kind"], string> = { note: "Note", added: "Added", status: "Status", moved: "Moved", levels: "Levels" };
const istTime = (d: string) => Math.floor(Date.parse(`${d}T09:15:00+05:30`) / 1000);
const pctCls = (v: number | null) => (v === null ? "text-muted" : v >= 0 ? "text-up" : "text-down");
const num = (v: string): number | null => {
  const x = Number(v.replace(/,/g, "").trim());
  return v.trim() && Number.isFinite(x) && x > 0 ? x : null;
};

function chartRequest(it: WatchItem, cat: WatchCategory | undefined): ChartRequest {
  const levels: NonNullable<NonNullable<ChartRequest["context"]>["levels"]> = [];
  if (it.entry_price) levels.push({ price: it.entry_price, label: "Entry", color: "#4FA3E0" });
  if (it.stop_price) levels.push({ price: it.stop_price, label: "Stop", color: "#E06C75" });
  if (it.target_price) levels.push({ price: it.target_price, label: "Target", color: "#3FB68B" });
  const lines = [
    { k: "Status", v: it.status_label },
    { k: "Added", v: `${fmtDate(it.added_at)}${it.added_price !== null ? ` at ${fmtNum(it.added_price)}` : ""}` },
    { k: "Since added", v: it.change_since_added === null ? "-" : fmtPct(it.change_since_added * 100, 1) },
  ];
  if (it.reason) lines.push({ k: "Setup", v: it.reason });
  if (it.last_note) lines.push({ k: "Last note", v: it.last_note.text.slice(0, 140) });
  const tf = (it.timeframe as ChartTimeframe) || "1d";
  return {
    symbol: it.symbol,
    instrument: it.instrument,
    timeframe: tf,
    context: {
      title: `Watchlist · ${cat?.name ?? ""}`,
      lines,
      levels,
      markers: it.added_price_date ? [{ t: istTime(it.added_price_date), label: "Added", color: "#E3A33B", position: "below" }] : [],
      focusT: it.added_price_date ? istTime(it.added_price_date) : undefined,
    },
  };
}

function Categories({
  cats,
  total,
  selected,
  onSelect,
  onChanged,
}: {
  cats: WatchCategory[];
  total: number;
  selected: number | null;
  onSelect: (id: number | null) => void;
  onChanged: (msg?: string) => Promise<void>;
}) {
  const [name, setName] = useState("");
  const [edit, setEdit] = useState<number | null>(null);
  const [editName, setEditName] = useState("");
  const [del, setDel] = useState<number | null>(null);
  const [moveTo, setMoveTo] = useState<number | null>(null);
  const [err, setErr] = useState<string | null>(null);
  const act = async (fn: () => Promise<unknown>, msg?: string) => {
    setErr(null);
    try {
      await fn();
      await onChanged(msg);
      return true;
    } catch (e) {
      setErr(String((e as Error)?.message ?? e));
      return false;
    }
  };
  const move = (id: number, dir: -1 | 1) => {
    const ids = cats.map((c) => c.id);
    const i = ids.indexOf(id);
    const j = i + dir;
    if (j < 0 || j >= ids.length) return;
    [ids[i], ids[j]] = [ids[j], ids[i]];
    return act(() => watchApi.orderCategories(ids));
  };
  const delCat = cats.find((c) => c.id === del);
  return (
    <Panel title="Categories">
      <ul className="space-y-0.5 text-xs" data-testid="wl-cats">
        <li>
          <button className={`flex w-full items-center justify-between rounded px-2 py-1 ${selected === null ? "bg-accent/15 text-ink" : "text-muted hover:text-ink"}`} onClick={() => onSelect(null)} data-testid="wl-cat-all">
            <span>All</span>
            <span className="num">{total}</span>
          </button>
        </li>
        {cats.map((c, i) => (
          <li key={c.id} className="group" data-testid={`wl-cat-row-${c.id}`} data-name={c.name}>
            {edit === c.id ? (
              <div className="flex items-center gap-1 px-1 py-0.5">
                <input
                  type="color"
                  className="h-6 w-6 shrink-0 cursor-pointer rounded border border-line bg-transparent"
                  value={c.color}
                  onChange={(e) => void act(() => watchApi.updateCategory(c.id, { color: e.target.value }))}
                  title="Colour"
                />
                <input
                  className="ctl h-6 min-w-0 flex-1"
                  value={editName}
                  maxLength={60}
                  autoFocus
                  onChange={(e) => setEditName(e.target.value)}
                  onKeyDown={(e) => {
                    if (e.key === "Enter") void act(() => watchApi.updateCategory(c.id, { name: editName.trim() })).then((ok) => ok && setEdit(null));
                    if (e.key === "Escape") setEdit(null);
                  }}
                  data-testid={`wl-cat-name-${c.id}`}
                />
                <button className="chip h-6 px-1.5" onClick={() => void act(() => watchApi.updateCategory(c.id, { name: editName.trim() })).then((ok) => ok && setEdit(null))}>
                  ✓
                </button>
              </div>
            ) : (
              <div className={`flex items-center gap-1 rounded px-2 py-1 ${selected === c.id ? "bg-accent/15" : "hover:bg-panel2"}`}>
                <button className="flex min-w-0 flex-1 items-center gap-2 text-left" onClick={() => onSelect(c.id)} data-testid={`wl-cat-${c.id}`}>
                  <span className="h-2.5 w-2.5 shrink-0 rounded-full" style={{ background: c.color }} />
                  <span className={`truncate ${selected === c.id ? "text-ink" : "text-muted group-hover:text-ink"}`}>{c.name}</span>
                </button>
                <span className="hidden items-center gap-0.5 group-hover:flex">
                  <button className="px-0.5 text-muted hover:text-ink disabled:opacity-30" disabled={i === 0} onClick={() => void move(c.id, -1)} title="Move up" data-testid={`wl-cat-up-${c.id}`}>
                    ↑
                  </button>
                  <button className="px-0.5 text-muted hover:text-ink disabled:opacity-30" disabled={i === cats.length - 1} onClick={() => void move(c.id, 1)} title="Move down">
                    ↓
                  </button>
                  <button className="px-0.5 text-muted hover:text-ink" onClick={() => (setEdit(c.id), setEditName(c.name))} title="Rename / colour" data-testid={`wl-cat-edit-${c.id}`}>
                    ✎
                  </button>
                  <button className="px-0.5 text-muted hover:text-down" onClick={() => (setDel(c.id), setMoveTo(cats.find((x) => x.id !== c.id)?.id ?? null))} title="Delete the category" data-testid={`wl-cat-del-${c.id}`}>
                    ✕
                  </button>
                </span>
                <span className="num text-muted">{c.count}</span>
              </div>
            )}
          </li>
        ))}
      </ul>
      {delCat && (
        <div className="mt-2 space-y-1.5 rounded border border-down/40 bg-down/5 p-2 text-[11px]" data-testid="wl-cat-delete-box">
          <div className="text-ink">Delete &quot;{delCat.name}&quot;?</div>
          {delCat.count > 0 ? (
            cats.length > 1 ? (
              <label className="flex items-center gap-1 text-muted">
                Move its {delCat.count} stocks to
                <select className="ctl h-6 flex-1 py-0" value={moveTo ?? ""} onChange={(e) => setMoveTo(Number(e.target.value))} data-testid="wl-cat-move-to">
                  {cats
                    .filter((x) => x.id !== delCat.id)
                    .map((x) => (
                      <option key={x.id} value={x.id}>
                        {x.name}
                      </option>
                    ))}
                </select>
              </label>
            ) : (
              <div className="text-muted">It holds {delCat.count} stocks: create another category to move them to first, or delete the stocks.</div>
            )
          ) : (
            <div className="text-muted">The category is empty.</div>
          )}
          <div className="flex gap-1.5">
            <button
              className="btn h-6 border-down/50 text-down"
              disabled={delCat.count > 0 && cats.length < 2}
              onClick={() =>
                void act(() => watchApi.deleteCategory(delCat.id, delCat.count ? moveTo : null), `Deleted ${delCat.name}`).then((ok) => {
                  if (!ok) return;
                  if (selected === delCat.id) onSelect(null);
                  setDel(null);
                })
              }
              data-testid="wl-cat-delete-confirm"
            >
              Delete
            </button>
            <button className="btn h-6" onClick={() => setDel(null)}>
              Cancel
            </button>
          </div>
        </div>
      )}
      <div className="mt-2 flex gap-1">
        <input
          className="ctl h-7 min-w-0 flex-1"
          placeholder="New category"
          value={name}
          maxLength={60}
          onChange={(e) => setName(e.target.value)}
          onKeyDown={(e) => e.key === "Enter" && name.trim() && void act(() => watchApi.createCategory(name.trim()), `Created ${name.trim()}`).then((ok) => ok && setName(""))}
          data-testid="wl-add-cat"
        />
        <button
          className="btn h-7"
          disabled={!name.trim()}
          onClick={() => void act(() => watchApi.createCategory(name.trim()), `Created ${name.trim()}`).then((ok) => ok && setName(""))}
          data-testid="wl-add-cat-btn"
        >
          + Add
        </button>
      </div>
      {err && <p className="mt-1 text-[11px] text-down">{err}</p>}
    </Panel>
  );
}

function Detail({ it, cats, onChanged, onClose }: { it: WatchItem; cats: WatchCategory[]; onChanged: (msg?: string) => Promise<void>; onClose: () => void }) {
  const openChart = useOpenChart();
  const [notes, setNotes] = useState<WatchNote[] | null>(null);
  const [text, setText] = useState("");
  const [editing, setEditing] = useState<number | null>(null);
  const [editText, setEditText] = useState("");
  const [reason, setReason] = useState(it.reason ?? "");
  const [lv, setLv] = useState({ entry: it.entry_price?.toString() ?? "", stop: it.stop_price?.toString() ?? "", target: it.target_price?.toString() ?? "" });
  const [err, setErr] = useState<string | null>(null);
  const cat = cats.find((c) => c.id === it.category_id);
  const loadNotes = () =>
    watchApi
      .notes(it.id)
      .then(setNotes)
      .catch((e) => setErr(String(e?.message ?? e)));
  useEffect(() => {
    setReason(it.reason ?? "");
    setLv({ entry: it.entry_price?.toString() ?? "", stop: it.stop_price?.toString() ?? "", target: it.target_price?.toString() ?? "" });
    void loadNotes();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [it.id, it.version, it.notes_count]);
  const act = async (fn: () => Promise<unknown>, msg?: string) => {
    setErr(null);
    try {
      await fn();
      await onChanged(msg);
      await loadNotes();
      return true;
    } catch (e) {
      setErr(String((e as Error)?.message ?? e));
      await onChanged();
      return false;
    }
  };
  const patch = (p: Parameters<typeof watchApi.updateItem>[1]) => act(() => watchApi.updateItem(it.id, p));
  const levelsChanged = num(lv.entry) !== it.entry_price || num(lv.stop) !== it.stop_price || num(lv.target) !== it.target_price;
  return (
    <section className="panel space-y-3 p-3 text-xs" data-testid="wl-detail" data-item={it.id} data-symbol={it.symbol}>
      <div className="flex items-start justify-between gap-2">
        <div>
          <div className="flex items-center gap-2">
            <span className="text-lg font-semibold text-ink">{it.symbol}</span>
            {it.instrument === "index" && <span className="rounded border border-line px-1.5 text-[10px] text-muted">INDEX</span>}
          </div>
          <div className="max-w-[260px] truncate text-muted">{it.company}</div>
        </div>
        <div className="flex gap-1">
          <button className="btn-primary h-7" onClick={() => openChart(chartRequest(it, cat))} data-testid="wl-open-chart">
            Chart
          </button>
          <button className="btn h-7" onClick={onClose} title="Close">
            ✕
          </button>
        </div>
      </div>
      <div className="grid grid-cols-2 gap-x-3 gap-y-0.5">
        <span className="text-muted">Added</span>
        <span className="num text-right text-ink" title={it.source ? `from ${it.source}` : undefined}>
          {fmtDate(it.added_at)} {it.added_price !== null ? `at ${fmtNum(it.added_price)}` : ""}
        </span>
        <span className="text-muted">Last close</span>
        <span className="num text-right text-ink">
          {fmtNum(it.last_close)} {it.last_date ? <span className="text-muted">({fmtDate(it.last_date)})</span> : null}
        </span>
        <span className="text-muted">Since added</span>
        <span className={`num text-right ${pctCls(it.change_since_added)}`} title={it.change_note ?? undefined} data-testid="wl-detail-change">
          {it.change_since_added === null ? "-" : fmtPct(it.change_since_added * 100, 1)}
        </span>
        {it.confluence && (
          <>
            <span className="text-muted">Confluence (1D)</span>
            <span className="num text-right text-ink">
              {fmtNum(it.confluence.score, 0)} <span className="text-muted">{it.confluence.band}</span>
            </span>
          </>
        )}
      </div>
      {it.change_note && <p className="text-[11px] text-forming">{it.change_note}</p>}
      <div>
        <div className="label mb-1">Status</div>
        <div className="flex flex-wrap gap-1">
          {WATCH_STATUSES.map((s) => (
            <button
              key={s.key}
              className={`chip h-6 ${it.status === s.key ? "chip-on" : ""}`}
              onClick={() => it.status !== s.key && void patch({ version: it.version, status: s.key })}
              data-testid={`wl-detail-status-${s.key}`}
            >
              <span className={it.status === s.key ? "" : s.cls}>{s.label}</span>
            </button>
          ))}
        </div>
      </div>
      <label className="block">
        <span className="label mb-1 block">Category</span>
        <select className="ctl h-7 w-full" value={it.category_id} onChange={(e) => void patch({ version: it.version, category_id: Number(e.target.value) })} data-testid="wl-detail-cat">
          {cats.map((c) => (
            <option key={c.id} value={c.id}>
              {c.name}
            </option>
          ))}
        </select>
      </label>
      <label className="block">
        <span className="label mb-1 block">Setup / why</span>
        <input
          className="ctl h-7 w-full"
          value={reason}
          maxLength={300}
          placeholder="e.g. VCP 3T, pivot 1,240"
          onChange={(e) => setReason(e.target.value)}
          onBlur={() => reason.trim() !== (it.reason ?? "") && void patch({ version: it.version, reason: reason.trim() || null })}
          data-testid="wl-reason-input"
        />
      </label>
      <div>
        <div className="label mb-1">Trade levels (optional)</div>
        <div className="grid grid-cols-3 gap-1.5">
          {(["entry", "stop", "target"] as const).map((k) => (
            <label key={k} className="block">
              <span className="text-[10px] uppercase text-muted">{k}</span>
              <input className="ctl num h-7 w-full" inputMode="decimal" value={lv[k]} onChange={(e) => setLv({ ...lv, [k]: e.target.value })} data-testid={`wl-${k}`} />
            </label>
          ))}
        </div>
        <div className="mt-1.5 flex items-center justify-between gap-2">
          <span className="text-[11px] text-muted" data-testid="wl-levels-info">
            {it.risk_reward !== null ? `R:R ${fmtNum(it.risk_reward, 1)} · ` : ""}
            {it.to_stop !== null ? `stop ${fmtPct(it.to_stop * 100, 1)} · ` : ""}
            {it.to_target !== null ? `target ${fmtPct(it.to_target * 100, 1)}` : ""}
          </span>
          <button
            className="btn h-7"
            disabled={!levelsChanged}
            onClick={() => void patch({ version: it.version, entry_price: num(lv.entry), stop_price: num(lv.stop), target_price: num(lv.target) })}
            data-testid="wl-levels-save"
          >
            Save levels
          </button>
        </div>
      </div>
      <label className="flex items-center gap-2">
        <span className="label">Review on</span>
        <input
          type="date"
          className="ctl h-7"
          value={it.review_on ?? ""}
          onChange={(e) => void patch({ version: it.version, review_on: e.target.value || null })}
          data-testid="wl-review"
        />
        {it.review_due && <span className="text-forming">due</span>}
      </label>
      <div>
        <div className="label mb-1">Journal</div>
        <textarea
          className="ctl h-20 w-full resize-y py-1"
          placeholder="What do you see? What must happen before you act?"
          value={text}
          maxLength={4000}
          onChange={(e) => setText(e.target.value)}
          data-testid="wl-note-input"
        />
        <div className="mt-1 flex justify-end">
          <button className="btn-primary h-7" disabled={!text.trim()} onClick={() => void act(() => watchApi.addNote(it.id, text.trim()), "Note saved").then((ok) => ok && setText(""))} data-testid="wl-note-add">
            Add note
          </button>
        </div>
        <ul className="mt-2 space-y-2" data-testid="wl-notes">
          {(notes ?? []).map((n) => (
            <li key={n.id} className="border-l-2 border-line pl-2" data-kind={n.kind} data-note={n.id}>
              <div className="flex items-center gap-2 text-[10px] text-muted">
                <span className={n.kind === "note" ? "text-accent" : ""}>{KIND_LABEL[n.kind]}</span>
                <span>{fmtDateTime(n.created_at)}</span>
                {n.price !== null && <span className="num">@ {fmtNum(n.price)}</span>}
                {n.updated_at && <span title={`edited ${fmtDateTime(n.updated_at)}`}>(edited)</span>}
                {n.kind === "note" && editing !== n.id && (
                  <span className="ml-auto flex gap-1">
                    <button className="hover:text-ink" onClick={() => (setEditing(n.id), setEditText(n.text))} data-testid={`wl-note-edit-${n.id}`}>
                      edit
                    </button>
                    <button className="hover:text-down" onClick={() => window.confirm("Delete this note?") && void act(() => watchApi.deleteNote(n.id))} data-testid={`wl-note-del-${n.id}`}>
                      delete
                    </button>
                  </span>
                )}
              </div>
              {editing === n.id ? (
                <div className="mt-1 space-y-1">
                  <textarea className="ctl h-16 w-full resize-y py-1" value={editText} maxLength={4000} onChange={(e) => setEditText(e.target.value)} data-testid="wl-note-edit-input" />
                  <div className="flex justify-end gap-1">
                    <button className="btn h-6" onClick={() => setEditing(null)}>
                      Cancel
                    </button>
                    <button className="btn-primary h-6" disabled={!editText.trim()} onClick={() => void act(() => watchApi.editNote(n.id, editText.trim())).then((ok) => ok && setEditing(null))} data-testid="wl-note-edit-save">
                      Save
                    </button>
                  </div>
                </div>
              ) : (
                <p className={`whitespace-pre-wrap ${n.kind === "note" ? "text-ink" : "text-muted"}`}>{n.text}</p>
              )}
            </li>
          ))}
        </ul>
      </div>
      <div className="flex justify-between border-t border-line pt-2">
        <span className="text-[10px] text-muted">Updated {fmtAgo(it.updated_at)}</span>
        <button
          className="text-[11px] text-muted hover:text-down"
          onClick={() => window.confirm(`Remove ${it.symbol} from "${cat?.name}"? Its journal is deleted too.`) && void act(() => watchApi.deleteItem(it.id), `Removed ${it.symbol}`).then((ok) => ok && onClose())}
          data-testid="wl-delete-item"
        >
          Remove from watchlist
        </button>
      </div>
      {err && <ErrorNote message={err} />}
    </section>
  );
}

/** True from the 2xl breakpoint (1536 px), where the detail panel sits beside the table. */
function useWide(): boolean {
  const q = "(min-width: 1536px)";
  const [wide, setWide] = useState(() => typeof window !== "undefined" && window.matchMedia(q).matches);
  useEffect(() => {
    const m = window.matchMedia(q);
    const on = () => setWide(m.matches);
    m.addEventListener("change", on);
    return () => m.removeEventListener("change", on);
  }, []);
  return wide;
}

/** Watchlist: stocks to follow in user-defined categories, with a status, trade levels,
 *  a review date and a notes journal (docs/watchlist.md). */
export function Watchlist() {
  const { data, error, reload } = useWatchlist();
  const openChart = useOpenChart();
  const [params, setParams] = useSearchParams();
  const [q, setQ] = useState("");
  const [msg, setMsg] = useState<string | null>(null);
  const [importRes, setImportRes] = useState<string | null>(null);
  const fileRef = useRef<HTMLInputElement>(null);
  const catParam = params.get("cat");
  const cat = catParam ? Number(catParam) : null;
  const status = (params.get("status") as WatchStatus | "due" | null) ?? null;
  const itemParam = params.get("item");
  const selected = itemParam ? Number(itemParam) : null;
  const setParam = (patch: Record<string, string | null>) => {
    const next = new URLSearchParams(params);
    for (const [k, v] of Object.entries(patch)) v ? next.set(k, v) : next.delete(k);
    setParams(next, { replace: true });
  };
  useEffect(() => {
    void reload();
  }, [reload]);
  const changed = async (m?: string) => {
    await reload();
    if (m) setMsg(m);
  };
  const cats = data?.categories ?? [];
  const catOf = useMemo(() => new Map(cats.map((c) => [c.id, c])), [cats]);
  const rows = useMemo(() => {
    const n = q.trim().toUpperCase();
    return (data?.items ?? []).filter(
      (i) =>
        (cat === null || i.category_id === cat) &&
        (!status || (status === "due" ? i.review_due : i.status === status)) &&
        (!n || i.symbol.includes(n) || (i.company ?? "").toUpperCase().includes(n) || (i.reason ?? "").toUpperCase().includes(n)),
    );
  }, [data, cat, status, q]);
  const sel = (data?.items ?? []).find((i) => i.id === selected) ?? null;
  const dueCount = (data?.items ?? []).filter((i) => i.review_due).length;

  const cols: Column<WatchItem>[] = [
    {
      key: "symbol",
      label: "Symbol",
      render: (r) => (
        <div className="leading-tight">
          <SymbolButton symbol={r.symbol} onOpen={() => openChart(chartRequest(r, catOf.get(r.category_id)))} />
          <div className="max-w-[170px] truncate text-[10px] text-muted">{r.company}</div>
        </div>
      ),
      sort: (r) => r.symbol,
    },
    {
      key: "cat",
      label: "Category",
      render: (r) => (
        <span className="inline-flex items-center gap-1.5">
          <span className="h-2 w-2 rounded-full" style={{ background: catOf.get(r.category_id)?.color }} />
          <span className="max-w-[120px] truncate">{catOf.get(r.category_id)?.name}</span>
        </span>
      ),
      sort: (r) => catOf.get(r.category_id)?.name ?? "",
    },
    { key: "status", label: "Status", render: (r) => <span className={STATUS_META[r.status].cls} data-status={r.status}>{STATUS_META[r.status].label}</span>, sort: (r) => WATCH_STATUSES.findIndex((s) => s.key === r.status) },
    { key: "added", label: "Added", align: "right", render: (r) => <span title={r.source ? `from ${r.source}` : undefined}>{fmtDate(r.added_at)}</span>, sort: (r) => r.added_at },
    { key: "added_price", label: "Added at", align: "right", render: (r) => fmtNum(r.added_price), sort: (r) => r.added_price },
    { key: "last", label: "Last", align: "right", render: (r) => fmtNum(r.last_close), sort: (r) => r.last_close },
    {
      key: "chg",
      label: "Since added",
      align: "right",
      render: (r) => (
        <span className={pctCls(r.change_since_added)} title={r.change_note ?? undefined}>
          {r.change_since_added === null ? "-" : fmtPct(r.change_since_added * 100, 1)}
        </span>
      ),
      sort: (r) => r.change_since_added,
    },
    {
      key: "levels",
      label: "Entry / stop / target",
      align: "right",
      render: (r) => (r.entry_price || r.stop_price || r.target_price ? `${fmtNum(r.entry_price)} / ${fmtNum(r.stop_price)} / ${fmtNum(r.target_price)}` : "-"),
    },
    { key: "stop", label: "To stop", align: "right", render: (r) => <span className={pctCls(r.to_stop)}>{r.to_stop === null ? "-" : fmtPct(r.to_stop * 100, 1)}</span>, sort: (r) => r.to_stop, title: "Distance from the last close to the stop" },
    { key: "rr", label: "R:R", align: "right", render: (r) => (r.risk_reward === null ? "-" : fmtNum(r.risk_reward, 1)), sort: (r) => r.risk_reward },
    { key: "review", label: "Review", align: "right", render: (r) => <span className={r.review_due ? "text-forming" : ""}>{r.review_on ? fmtDate(r.review_on) : "-"}</span>, sort: (r) => r.review_on ?? "" },
    { key: "conf", label: "Confl.", align: "right", render: (r) => (r.confluence ? fmtNum(r.confluence.score, 0) : "-"), sort: (r) => r.confluence?.score ?? null, title: "Bullish confluence score, latest 1D snapshot" },
    {
      key: "note",
      label: "Last note",
      render: (r) => (
        <span className="inline-block max-w-[260px] truncate align-bottom text-muted" title={r.last_note?.text}>
          {r.last_note?.text ?? r.reason ?? ""}
        </span>
      ),
    },
  ];

  const wide = useWide();
  const COMPACT = new Set(["symbol", "cat", "status", "chg", "review", "note"]);
  const shownCols = sel && wide ? cols.filter((c) => COMPACT.has(c.key)) : cols;

  const onImport = async (f: File | undefined) => {
    if (!f) return;
    setImportRes(null);
    try {
      const payload = JSON.parse(await f.text());
      const r = await watchApi.importJson(payload);
      setImportRes(`Imported: ${r.items_created} new, ${r.items_updated} updated, ${r.items_kept_newer} kept (newer here), ${r.notes_added} notes, ${r.categories_created} categories${r.skipped ? `, ${r.skipped} skipped` : ""}.`);
      await reload();
    } catch (e) {
      setImportRes(`Import failed: ${String((e as Error)?.message ?? e)}`);
    } finally {
      if (fileRef.current) fileRef.current.value = "";
    }
  };

  return (
    <div className="space-y-4 p-4" data-testid="watchlist-page">
      <div className="flex flex-wrap items-end justify-between gap-2">
        <div>
          <h1 className="text-lg font-semibold text-ink">Watchlist</h1>
          <p className="text-xs text-muted">Stocks you want to follow, in your own categories, with a status, trade levels, a review date and notes - to check the idea on the chart later. Your notes, not recommendations.</p>
        </div>
        <div className="flex flex-wrap items-center gap-1.5">
          <a className="btn h-7" href={watchApi.exportUrl("csv")} download data-testid="wl-export-csv">
            Export CSV
          </a>
          <a className="btn h-7" href={watchApi.exportUrl("json")} download data-testid="wl-export-json" title="Backup / move to another PC (import merges, never overwrites newer entries)">
            Backup (JSON)
          </a>
          <label className="btn h-7 cursor-pointer" title="Merge a JSON backup into this watchlist">
            Import…
            <input ref={fileRef} type="file" accept="application/json,.json" className="hidden" onChange={(e) => void onImport(e.target.files?.[0])} data-testid="wl-import" />
          </label>
        </div>
      </div>
      {error && <ErrorNote message={error} />}
      {importRes && (
        <p className="text-xs text-muted" data-testid="wl-import-result">
          {importRes}
        </p>
      )}
      <div className="grid gap-4 lg:grid-cols-[220px_minmax(0,1fr)] 2xl:grid-cols-[220px_minmax(0,1fr)_380px]">
        <Categories cats={cats} total={data?.items.length ?? 0} selected={cat} onSelect={(id) => setParam({ cat: id === null ? null : String(id), item: null })} onChanged={changed} />
        <div className="min-w-0 space-y-2">
          <div className="flex flex-wrap items-center gap-1.5">
            <button className={`chip ${!status ? "chip-on" : ""}`} onClick={() => setParam({ status: null })} data-testid="wl-status-filter-all">
              All
            </button>
            {WATCH_STATUSES.map((s) => (
              <button key={s.key} className={`chip ${status === s.key ? "chip-on" : ""}`} onClick={() => setParam({ status: s.key })} data-testid={`wl-status-filter-${s.key}`}>
                {s.label}
              </button>
            ))}
            <button className={`chip ${status === "due" ? "chip-on" : ""}`} onClick={() => setParam({ status: "due" })} data-testid="wl-status-filter-due">
              Review due <span className="num ml-1">{dueCount}</span>
            </button>
            <input className="ctl ml-auto w-52" placeholder="Symbol, company or setup" value={q} onChange={(e) => setQ(e.target.value)} data-testid="wl-search" />
          </div>
          {msg && (
            <p className="text-[11px] text-muted" data-testid="wl-page-msg">
              {msg}
            </p>
          )}
          {data === null ? (
            <p className="text-sm text-muted">Loading…</p>
          ) : (
            <DataTable
              rows={rows}
              columns={shownCols}
              testid="wl-table"
              onRow={(r) => setParam({ item: String(r.id) })}
              initialSort={{ key: "added", desc: true }}
              empty={
                data.items.length ? (
                  "Nothing matches the filter."
                ) : (
                  <span>
                    Your watchlist is empty. Open any chart and press <b>W</b> (or the ☆ Watchlist button) to add the stock with a note.
                  </span>
                )
              }
            />
          )}
        </div>
        {sel ? (
          <div className="lg:col-span-2 2xl:col-span-1">
            <Detail it={sel} cats={cats} onChanged={changed} onClose={() => setParam({ item: null })} />
          </div>
        ) : (
          <div className="hidden text-xs text-muted 2xl:block">Click a row to see its journal, status and trade levels.</div>
        )}
      </div>
    </div>
  );
}
