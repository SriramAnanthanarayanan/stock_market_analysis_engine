import { useCallback, useEffect, useMemo, useState } from "react";
import { deliveryApi, type DeliveryRow, type DeliveryScreen, type DeliveryStatus } from "../api/delivery";
import { ErrorNote } from "../components/common";
import { DataTable, type Column } from "../components/DataTable";
import { fmtDate, fmtNum, fmtPct, fmtVolume } from "../lib/format";
import { SymbolButton, useOpenChart } from "../lib/openChart";

const UNIVERSES = [
  { key: "all", label: "All" },
  { key: "nifty500", label: "NIFTY 500" },
  { key: "fno", label: "F&O" },
  { key: "ipo", label: "Recent IPOs" },
];

interface Filters {
  minDeliv: number;
  minQtyRatio: number;
  minChange: number | null; // delivery % points above the average
  upOnly: boolean;
  hideT2T: boolean;
}

const NONE: Filters = { minDeliv: 0, minQtyRatio: 0, minChange: null, upOnly: false, hideT2T: true };
// ASSUMPTION: preset thresholds are common screen settings, not validated; every one is editable.
const PRESETS: { key: string; label: string; title: string; f: Filters }[] = [
  { key: "high", label: "High delivery ≥ 60 %", title: "Delivery % of the latest session at least 60", f: { ...NONE, minDeliv: 60 } },
  { key: "spike", label: "Delivery spike ≥ 2×", title: "Deliverable quantity at least 2x its average of the previous sessions", f: { ...NONE, minQtyRatio: 2 } },
  { key: "rising", label: "Delivery +10 pts", title: "Delivery % at least 10 points above its average of the previous sessions", f: { ...NONE, minChange: 10 } },
  { key: "upspike", label: "Up day + spike", title: "Close up on the day and deliverable quantity at least 2x its average (buying for delivery)", f: { ...NONE, minQtyRatio: 2, upOnly: true } },
];

const num = (v: number | null | undefined, d = 1) => (v === null || v === undefined ? "-" : fmtNum(v, d));
const cls = (v: number | null | undefined) => (v === null || v === undefined ? "text-muted" : v >= 0 ? "text-up" : "text-down");

/** Delivery % of every universe stock for the latest stored NSE session. */
export function Delivery() {
  const openChart = useOpenChart();
  const [universe, setUniverse] = useState("all");
  const [avg, setAvg] = useState(20);
  const [data, setData] = useState<DeliveryScreen | null>(null);
  const [status, setStatus] = useState<DeliveryStatus | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [f, setF] = useState<Filters>(NONE);
  const load = useCallback(() => {
    deliveryApi
      .screen(universe, avg)
      .then((r) => (setData(r), setError(null)))
      .catch((e) => setError(String(e?.message ?? e)));
    deliveryApi
      .status()
      .then(setStatus)
      .catch(() => setStatus(null));
  }, [universe, avg]);
  useEffect(load, [load]);
  const running = status?.job.state === "running";
  useEffect(() => {
    if (!running) return;
    const t = window.setTimeout(load, 3000);
    return () => window.clearTimeout(t);
  }, [running, status, load]);

  const rows = useMemo(
    () =>
      (data?.items ?? []).filter(
        (r) =>
          (!f.hideT2T || !r.t2t) &&
          (f.minDeliv <= 0 || (r.deliv_per ?? -1) >= f.minDeliv) &&
          (f.minQtyRatio <= 0 || (r.deliv_qty_ratio ?? -1) >= f.minQtyRatio) &&
          (f.minChange === null || (r.deliv_per_change ?? -1e9) >= f.minChange) &&
          (!f.upOnly || (r.change_pct ?? 0) > 0),
      ),
    [data, f],
  );
  const preset = PRESETS.find((p) => JSON.stringify(p.f) === JSON.stringify(f))?.key ?? (JSON.stringify(f) === JSON.stringify(NONE) ? "none" : "custom");

  const cols: Column<DeliveryRow>[] = [
    {
      key: "symbol",
      label: "Symbol",
      render: (r) => (
        <SymbolButton
          symbol={r.symbol}
          onOpen={() =>
            openChart({
              symbol: r.symbol,
              timeframe: "1d",
              show: ["delivery"],
              context: {
                title: `Delivery ${num(r.deliv_per)} % on ${data?.asof ? fmtDate(data.asof) : "-"}`,
                lines: [
                  { k: `Avg of previous ${data?.avg_sessions ?? 20} sessions`, v: `${num(r.avg_deliv_per)} %` },
                  { k: "Deliverable qty vs average", v: r.deliv_qty_ratio === null ? "-" : `${fmtNum(r.deliv_qty_ratio, 2)}x` },
                  { k: "Series", v: r.t2t ? `${r.series} (trade-for-trade: 100 % by rule)` : r.series },
                ],
              },
            })
          }
        />
      ),
      sort: (r) => r.symbol,
    },
    { key: "company", label: "Company", render: (r) => <span className="inline-block max-w-[220px] truncate align-bottom text-muted">{r.company}</span>, sort: (r) => r.company ?? "" },
    { key: "close", label: "Close", align: "right", render: (r) => <span className="num">{num(r.close, 2)}</span>, sort: (r) => r.close },
    { key: "chg", label: "Chg %", align: "right", render: (r) => <span className={cls(r.change_pct)}>{r.change_pct === null ? "-" : fmtPct(r.change_pct, 2)}</span>, sort: (r) => r.change_pct },
    {
      key: "dp",
      label: "Delivery %",
      align: "right",
      render: (r) => (
        <span className={`num ${r.t2t ? "text-muted" : (r.deliv_per ?? 0) >= 60 ? "text-up" : "text-ink"}`} title={r.t2t ? "Trade-for-trade series: every trade is delivered" : undefined}>
          {num(r.deliv_per)}
          {r.t2t ? " T2T" : ""}
        </span>
      ),
      sort: (r) => r.deliv_per,
    },
    { key: "avg", label: `Avg ${data?.avg_sessions ?? avg}D`, align: "right", render: (r) => <span className="num text-muted">{num(r.avg_deliv_per)}</span>, sort: (r) => r.avg_deliv_per, title: "Mean delivery % of the previous sessions (the latest one excluded)" },
    { key: "dchg", label: "Δ pts", align: "right", render: (r) => <span className={cls(r.deliv_per_change)}>{r.deliv_per_change === null ? "-" : `${r.deliv_per_change > 0 ? "+" : ""}${fmtNum(r.deliv_per_change, 1)}`}</span>, sort: (r) => r.deliv_per_change, title: "Delivery % minus its average (percentage points)" },
    { key: "d5", label: "5D %", align: "right", render: (r) => <span className="num">{num(r.deliv_per_5d)}</span>, sort: (r) => r.deliv_per_5d, title: "Deliverable / traded quantity of the last 5 sessions" },
    { key: "dq", label: "Deliv qty", align: "right", render: (r) => <span className="num">{r.deliv_qty === null ? "-" : fmtVolume(r.deliv_qty)}</span>, sort: (r) => r.deliv_qty },
    { key: "qr", label: "× avg qty", align: "right", render: (r) => <span className={`num ${(r.deliv_qty_ratio ?? 0) >= 2 ? "text-accent" : ""}`}>{r.deliv_qty_ratio === null ? "-" : `${fmtNum(r.deliv_qty_ratio, 2)}x`}</span>, sort: (r) => r.deliv_qty_ratio, title: "Deliverable quantity / its average of the previous sessions" },
    { key: "vr", label: "× avg vol", align: "right", render: (r) => <span className="num text-muted">{r.volume_ratio === null ? "-" : `${fmtNum(r.volume_ratio, 2)}x`}</span>, sort: (r) => r.volume_ratio, title: "Traded quantity / its average of the previous sessions" },
  ];

  const numInput = (label: string, value: number | null, set: (v: number | null) => void, testid: string, step = 1) => (
    <label className="flex items-center gap-1.5 text-[11px] text-muted">
      {label}
      <input
        type="number"
        step={step}
        className="ctl w-16 text-right"
        value={value ?? ""}
        onChange={(e) => set(e.target.value === "" ? null : Number(e.target.value))}
        data-testid={testid}
      />
    </label>
  );

  return (
    <div className="space-y-4 p-4" data-testid="delivery-page">
      <div className="flex flex-wrap items-end justify-between gap-3">
        <div>
          <h1 className="text-lg font-semibold text-ink">Delivery %</h1>
          <p className="text-xs text-muted">
            Deliverable / traded quantity of every stock from the NSE full equity bhavcopy. High delivery on an up day means shares bought to hold rather than intraday churn - one input among many, not a
            recommendation.
          </p>
        </div>
        <div className="flex flex-wrap items-center gap-1.5">
          {UNIVERSES.map((u) => (
            <button key={u.key} className={`chip ${universe === u.key ? "chip-on" : ""}`} onClick={() => setUniverse(u.key)} data-testid={`delivery-universe-${u.key}`}>
              {u.label}
            </button>
          ))}
        </div>
      </div>
      {status && (
        <div className="flex flex-wrap items-center gap-x-4 gap-y-1 text-[11px] text-muted" data-testid="delivery-status">
          <span>
            Stored: <span className="num text-ink">{status.sessions}</span> sessions{status.first ? ` (${fmtDate(status.first)} - ${fmtDate(status.last!)})` : ""}
          </span>
          {status.pending.length > 0 && !running && <span className="text-forming">not stored yet: {status.pending.slice(-3).join(", ")}</span>}
          {running && (
            <span className="text-accent" data-testid="delivery-job">
              updating {status.job.done ?? 0}/{status.job.total ?? "?"} {status.job.progress ?? ""}
            </span>
          )}
          {status.job.state === "error" && <span className="text-down">last update failed: {status.job.error}</span>}
          {!running && (
            <button className="chip h-6" onClick={() => deliveryApi.refresh().then(load)} data-testid="delivery-refresh" title="Store missing sessions: files in the cache first, then NSE (about 0.5 s per session)">
              {status.sessions ? "Update" : `Download ${status.backfill_sessions} sessions`}
            </button>
          )}
          {!status.network_enabled && <span>(network disabled: cached files only)</span>}
        </div>
      )}
      {error && <ErrorNote message={error} />}
      <div className="flex flex-wrap items-center gap-2" data-testid="delivery-filters">
        <button className={`chip ${preset === "none" ? "chip-on" : ""}`} onClick={() => setF(NONE)} data-testid="delivery-preset-none">
          All rows
        </button>
        {PRESETS.map((p) => (
          <button key={p.key} className={`chip ${preset === p.key ? "chip-on" : ""}`} title={p.title} onClick={() => setF(p.f)} data-testid={`delivery-preset-${p.key}`}>
            {p.label}
          </button>
        ))}
        <span className="mx-1 h-4 border-l border-line" />
        {numInput("Delivery ≥", f.minDeliv, (v) => setF({ ...f, minDeliv: v ?? 0 }), "delivery-min")}
        {numInput("Qty ≥", f.minQtyRatio, (v) => setF({ ...f, minQtyRatio: v ?? 0 }), "delivery-min-ratio", 0.5)}
        {numInput("Δ pts ≥", f.minChange, (v) => setF({ ...f, minChange: v }), "delivery-min-change")}
        <label className="flex cursor-pointer items-center gap-1.5 text-[11px] text-muted">
          <input type="checkbox" checked={f.upOnly} onChange={(e) => setF({ ...f, upOnly: e.target.checked })} data-testid="delivery-up-only" />
          up days only
        </label>
        <label className="flex cursor-pointer items-center gap-1.5 text-[11px] text-muted" title="BE / BZ series are trade-for-trade: every trade is delivered, so their delivery % is 100 by rule">
          <input type="checkbox" checked={f.hideT2T} onChange={(e) => setF({ ...f, hideT2T: e.target.checked })} data-testid="delivery-hide-t2t" />
          hide trade-for-trade
        </label>
        <label className="ml-auto flex items-center gap-1.5 text-[11px] text-muted">
          average of
          <select className="ctl" value={avg} onChange={(e) => setAvg(Number(e.target.value))} data-testid="delivery-avg">
            {[10, 20, 50].map((n) => (
              <option key={n} value={n}>
                {n} sessions
              </option>
            ))}
          </select>
        </label>
      </div>
      {data && (
        <p className="text-[11px] text-muted" data-testid="delivery-meta">
          {data.asof ? (
            <>
              Session <span className="text-ink">{fmtDate(data.asof)}</span> · <span className="num text-ink">{rows.length}</span> of {data.items.length} stocks shown
              {data.without_row ? ` · ${data.without_row} universe stocks have no row that day (not traded / suspended / new symbol)` : ""}
            </>
          ) : (
            "No delivery data stored yet."
          )}
        </p>
      )}
      {data === null && !error ? <p className="text-sm text-muted">Loading…</p> : <DataTable rows={rows} columns={cols} testid="delivery-table" empty={data?.asof ? "No stock matches the filters." : "No delivery data stored yet."} initialSort={{ key: "qr", desc: true }} pageSize={100} />}
      <p className="text-[11px] leading-relaxed text-muted">
        Source: NSE sec_bhavdata_full (DELIV_QTY, DELIV_PER as published; &quot;-&quot; stays missing). Averages use the previous sessions only. Quantities across a split / bonus compare different share
        bases (the ratio is distorted that week). Filter presets are ASSUMPTION defaults, not validated; adjust them freely.
      </p>
    </div>
  );
}
