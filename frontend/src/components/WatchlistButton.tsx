import { useEffect, useMemo, useRef, useState } from "react";
import { Link, useLocation } from "react-router-dom";
import { WATCH_STATUSES, watchApi, type Instrument, type WatchStatus } from "../api/watchlist";
import { useChartKey } from "../lib/chartNav";
import { sourceOfPath, useWatchlist } from "../lib/watchlist";

/** "Watchlist" button of the chart preview / chart pages: shows whether the symbol is in
 *  the watchlist and opens a small panel to add it to categories, set its status and
 *  write a note (W toggles the panel). */
export function WatchlistButton({ symbol, instrument = "stock", timeframe }: { symbol: string; instrument?: Instrument; timeframe?: string }) {
  const { data, reload } = useWatchlist();
  const location = useLocation();
  const [open, setOpen] = useState(false);
  const [busy, setBusy] = useState(false);
  const [msg, setMsg] = useState<string | null>(null);
  const [newCat, setNewCat] = useState("");
  const [reason, setReason] = useState("");
  const [note, setNote] = useState("");
  const [noteFor, setNoteFor] = useState<number | null>(null);
  const box = useRef<HTMLDivElement>(null);
  const cats = data?.categories ?? [];
  const mine = useMemo(() => (data?.items ?? []).filter((i) => i.symbol === symbol && i.instrument === instrument), [data, symbol, instrument]);
  const byCat = useMemo(() => new Map(mine.map((i) => [i.category_id, i])), [mine]);
  const inList = mine.length > 0;

  useChartKey("w", (ev) => {
    ev.preventDefault();
    setOpen((o) => !o);
  });
  useEffect(() => {
    setOpen(false);
    setMsg(null);
    setNote("");
    setReason("");
    setNoteFor(null);
  }, [symbol]);
  useEffect(() => {
    if (!open) return;
    const onDown = (ev: MouseEvent) => {
      if (box.current && !box.current.contains(ev.target as Node)) setOpen(false);
    };
    const onKey = (ev: KeyboardEvent) => {
      if (ev.key === "Escape") {
        ev.preventDefault(); // the preview stays open: only this panel closes
        setOpen(false);
      }
    };
    window.addEventListener("mousedown", onDown);
    window.addEventListener("keydown", onKey);
    return () => {
      window.removeEventListener("mousedown", onDown);
      window.removeEventListener("keydown", onKey);
    };
  }, [open]);

  const run = async (fn: () => Promise<unknown>, done?: string) => {
    setBusy(true);
    setMsg(null);
    try {
      await fn();
      await reload();
      if (done) setMsg(done);
    } catch (e) {
      setMsg(String((e as Error)?.message ?? e));
    } finally {
      setBusy(false);
    }
  };
  const base = { symbol, instrument, timeframe: timeframe ?? null, source: sourceOfPath(location.pathname), reason: reason.trim() || null };
  const toggle = (catId: number, name: string) => {
    const item = byCat.get(catId);
    if (!item) return run(() => watchApi.addItem({ ...base, category_id: catId }), `Added to ${name}`);
    if (!window.confirm(`Remove ${symbol} from "${name}"? Its notes in this category are deleted too.`)) return;
    return run(() => watchApi.deleteItem(item.id), `Removed from ${name}`);
  };
  const addCategory = () => {
    const name = newCat.trim();
    if (!name) return;
    return run(async () => {
      const c = await watchApi.createCategory(name);
      await watchApi.addItem({ ...base, category_id: c.id });
      setNewCat("");
    }, `Added to the new category ${name}`);
  };
  const saveNote = () => {
    const text = note.trim();
    if (!text) return;
    const target = mine.find((i) => i.id === noteFor) ?? mine[0];
    return run(async () => {
      if (target) await watchApi.addNote(target.id, text);
      else await watchApi.addItem({ ...base, note: text, category_id: cats[0]?.id ?? null });
      setNote("");
    }, "Note saved");
  };
  const setStatus = (itemId: number, version: number, status: WatchStatus) => run(() => watchApi.updateItem(itemId, { version, status }), "Status updated");

  const label = !inList ? "☆ Watchlist" : mine.length === 1 ? `★ ${cats.find((c) => c.id === mine[0].category_id)?.name ?? "Watchlist"}` : `★ ${mine.length} lists`;
  return (
    <div className="relative" ref={box}>
      <button
        className={`btn h-7 ${inList ? "border-forming/60 text-forming" : ""}`}
        onClick={() => setOpen((o) => !o)}
        title="Add to the watchlist, set the status, write a note (W)"
        data-testid="wl-button"
        data-in={inList ? "true" : "false"}
      >
        <span className="inline-block max-w-[140px] truncate align-bottom">{label}</span>
      </button>
      {open && (
        <div className="absolute right-0 top-8 z-50 w-80 space-y-2 rounded-md border border-line bg-panel p-3 text-xs shadow-2xl" data-testid="wl-popover">
          <div className="flex items-center justify-between">
            <span className="font-semibold text-ink">{symbol} · watchlist</span>
            <Link to={mine[0] ? `/watchlist?item=${mine[0].id}` : "/watchlist"} className="text-accent hover:underline" data-testid="wl-open">
              Open watchlist →
            </Link>
          </div>
          <div className="max-h-48 space-y-1 overflow-auto">
            {cats.length === 0 && <p className="text-muted">No categories yet: tick none and save a note, or create one below.</p>}
            {cats.map((c) => {
              const item = byCat.get(c.id);
              return (
                <div key={c.id} className="flex items-center gap-2">
                  <label className="flex min-w-0 flex-1 cursor-pointer items-center gap-2">
                    <input type="checkbox" checked={!!item} disabled={busy} onChange={() => toggle(c.id, c.name)} data-testid={`wl-cat-${c.id}`} data-category={c.name} />
                    <span className="h-2 w-2 shrink-0 rounded-full" style={{ background: c.color }} />
                    <span className="truncate text-ink">{c.name}</span>
                  </label>
                  {item && (
                    <select
                      className="ctl h-6 py-0 text-[11px]"
                      value={item.status}
                      disabled={busy}
                      onChange={(e) => setStatus(item.id, item.version, e.target.value as WatchStatus)}
                      data-testid={`wl-status-${item.id}`}
                    >
                      {WATCH_STATUSES.map((s) => (
                        <option key={s.key} value={s.key}>
                          {s.label}
                        </option>
                      ))}
                    </select>
                  )}
                </div>
              );
            })}
          </div>
          <div className="flex gap-1.5">
            <input
              className="ctl h-7 flex-1"
              placeholder="New category (e.g. VCP setups)"
              value={newCat}
              maxLength={60}
              onChange={(e) => setNewCat(e.target.value)}
              onKeyDown={(e) => e.key === "Enter" && addCategory()}
              data-testid="wl-new-cat"
            />
            <button className="btn h-7 whitespace-nowrap" disabled={busy || !newCat.trim()} onClick={addCategory} data-testid="wl-new-cat-add">
              + Add
            </button>
          </div>
          <input
            className="ctl h-7 w-full"
            placeholder="Why? The setup, for new entries (optional)"
            value={reason}
            maxLength={300}
            onChange={(e) => setReason(e.target.value)}
            data-testid="wl-reason"
          />
          <textarea
            className="ctl h-16 w-full resize-none py-1"
            placeholder="Note (what to check later)…"
            value={note}
            maxLength={4000}
            onChange={(e) => setNote(e.target.value)}
            data-testid="wl-note"
          />
          <div className="flex items-center gap-2">
            {mine.length > 1 && (
              <select className="ctl h-7 flex-1 text-[11px]" value={noteFor ?? mine[0].id} onChange={(e) => setNoteFor(Number(e.target.value))} data-testid="wl-note-for">
                {mine.map((i) => (
                  <option key={i.id} value={i.id}>
                    Note in {cats.find((c) => c.id === i.category_id)?.name}
                  </option>
                ))}
              </select>
            )}
            <button className="btn-primary ml-auto h-7" disabled={busy || !note.trim()} onClick={saveNote} data-testid="wl-note-save">
              {inList ? "Save note" : "Add with note"}
            </button>
          </div>
          {msg && (
            <p className="text-[11px] text-muted" data-testid="wl-msg">
              {msg}
            </p>
          )}
        </div>
      )}
    </div>
  );
}
