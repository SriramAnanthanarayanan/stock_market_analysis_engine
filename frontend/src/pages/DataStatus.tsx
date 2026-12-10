import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { Link, useSearchParams } from "react-router-dom";
import {
  dataApi,
  type CacheInterval,
  type CacheState,
  type DataStatus as DataStatusT,
  type DownloadErrorRow,
  type HealthIssue,
  type HealthStatus,
  type IntervalCoverage,
  type StorageSummary,
  type SymbolCache,
} from "../api/data";
import { ErrorNote, Panel } from "../components/common";
import { DataTable, type Column } from "../components/DataTable";
import { fmtAgo, fmtBytes, fmtDate, fmtDateTime } from "../lib/format";
import { SymbolButton, useOpenChart } from "../lib/openChart";
import type { ChartTimeframe } from "../lib/timeframes";

const TABS = [
  { key: "overview", label: "Overview" },
  { key: "stocks", label: "Stocks" },
  { key: "health", label: "Health" },
  { key: "logs", label: "Logs" },
] as const;
const INTERVALS: { key: CacheInterval; label: string; tf: ChartTimeframe }[] = [
  { key: "1d", label: "1D", tf: "1d" },
  { key: "1wk", label: "1W", tf: "1w" },
  { key: "1h", label: "1H", tf: "1h" },
];
const STATES: { key: CacheState; label: string; cls: string }[] = [
  { key: "ok", label: "Up to date", cls: "text-up" },
  { key: "stale", label: "Stale", cls: "text-forming" },
  { key: "missing", label: "Not downloaded", cls: "text-muted" },
  { key: "error", label: "Failed", cls: "text-down" },
  { key: "other_source", label: "Other source", cls: "text-developing" },
];
const STATE_META = Object.fromEntries(STATES.map((s) => [s.key, s])) as Record<CacheState, (typeof STATES)[number]>;
const STATUS_CLS: Record<string, string> = {
  complete: "text-up",
  complete_with_errors: "text-up",
  stale: "text-forming",
  incomplete: "text-down",
  downloading: "text-accent",
  empty: "text-muted",
};
const SEV_CLS: Record<string, string> = { error: "text-down", warning: "text-forming", info: "text-developing" };
const istTime = (d: string) => Math.floor(Date.parse(`${d}T09:15:00+05:30`) / 1000);

function Bar({ pct, cls = "bg-accent" }: { pct: number; cls?: string }) {
  return (
    <span className="relative block h-1.5 w-full overflow-hidden rounded-full bg-page">
      <span className={`absolute inset-y-0 left-0 rounded-full ${cls}`} style={{ width: `${Math.max(0, Math.min(100, pct))}%` }} />
    </span>
  );
}

function IntervalCard({ c, onState }: { c: IntervalCoverage; onState: (iv: CacheInterval, st: CacheState) => void }) {
  const max = Math.max(1, ...c.buckets.map((b) => b.count));
  const p = c.progress;
  const downloading = p?.state === "downloading";
  return (
    <section className="panel p-3" data-testid={`cov-${c.interval}`} data-status={c.status}>
      <div className="flex items-baseline justify-between">
        <h2 className="text-sm font-semibold text-ink">
          {c.label} <span className="text-muted">({c.timeframe.toUpperCase()})</span>
        </h2>
        <span className="num text-xs text-muted">{c.universe} stocks</span>
      </div>
      <p className={`mt-1 text-sm font-medium ${STATUS_CLS[c.status] ?? "text-ink"}`} data-testid={`cov-${c.interval}-status`}>
        {c.status === "complete" || c.status === "complete_with_errors" ? "✓ " : ""}
        {c.status_text}
      </p>
      <div className="mt-2 space-y-1">
        <div className="flex items-center gap-2 text-[11px] text-muted">
          <span className="w-24 shrink-0">Downloaded</span>
          <Bar pct={downloading && p ? (100 * p.done) / Math.max(1, p.total) : c.downloaded_pct} cls={downloading ? "bg-accent animate-pulse" : "bg-accent"} />
          <span className="num w-12 text-right text-ink">{downloading && p ? `${p.done}/${p.total}` : `${c.downloaded_pct}%`}</span>
        </div>
        <div className="flex items-center gap-2 text-[11px] text-muted">
          <span className="w-24 shrink-0">Up to date</span>
          <Bar pct={c.up_to_date_pct} cls="bg-up" />
          <span className="num w-12 text-right text-ink">{c.up_to_date_pct}%</span>
        </div>
      </div>
      <div className="mt-2 flex flex-wrap gap-1.5">
        {STATES.map((s) => (
          <button
            key={s.key}
            className={`chip h-6 px-2 text-[11px] ${c.counts[s.key] ? "" : "opacity-40"}`}
            onClick={() => onState(c.interval, s.key)}
            disabled={!c.counts[s.key]}
            data-testid={`cov-${c.interval}-${s.key}`}
            title={`Show the ${s.label.toLowerCase()} stocks`}
          >
            <span className={s.cls}>{s.label}</span>
            <span className="num ml-1.5 text-ink">{c.counts[s.key]}</span>
          </button>
        ))}
      </div>
      <div className="mt-3 grid grid-cols-2 gap-x-4 gap-y-0.5 text-[11px]">
        <span className="text-muted">Years of history (median / max)</span>
        <span className="num text-right text-ink" data-testid={`cov-${c.interval}-years`}>
          {c.median_years ?? "-"} / {c.max_years ?? "-"}
        </span>
        <span className="text-muted">Oldest candle</span>
        <span className="num text-right text-ink">{c.earliest_bar ? fmtDate(c.earliest_bar) : "-"}</span>
        <span className="text-muted">Newest candle (expected)</span>
        <span className="num text-right text-ink">
          {c.latest_bar ? fmtDate(c.latest_bar) : "-"} ({fmtDate(c.expected_last_bar)})
        </span>
        <span className="text-muted">Last download</span>
        <span className="num text-right text-ink">{c.last_fetch ? fmtAgo(c.last_fetch) : "-"}</span>
      </div>
      <div className="mt-3">
        <div className="label mb-1">Stocks by years of history</div>
        <div className="flex h-16 items-end gap-1.5" data-testid={`cov-${c.interval}-buckets`}>
          {c.buckets.map((b) => (
            <div key={b.label} className="flex flex-1 flex-col items-center gap-0.5" title={`${b.count} stocks with ${b.label} of history`}>
              <span className="num text-[10px] text-ink">{b.count || ""}</span>
              <span className="w-full rounded-t bg-accent/60" style={{ height: `${(40 * b.count) / max}px` }} />
              <span className="whitespace-nowrap text-[9px] text-muted">{b.label}</span>
            </div>
          ))}
        </div>
      </div>
    </section>
  );
}

function Overview({ st, onState }: { st: DataStatusT; onState: (iv: CacheInterval, s: CacheState) => void }) {
  return (
    <div className="space-y-4">
      <div className="flex flex-wrap items-center gap-3 text-xs text-muted">
        <span>
          Source:{" "}
          <Link to="/data/source" className={st.source.active === "openalgo" ? "text-up hover:underline" : "text-forming hover:underline"} data-testid="status-source">
            {st.source.active === "openalgo" ? `Broker via OpenAlgo${st.source.openalgo.broker ? ` (${st.source.openalgo.broker})` : ""}` : "Yahoo Finance (educational use)"}
          </Link>
        </span>
        <span>· {st.source.price_basis_label}</span>
        {!st.network_enabled && <span className="text-down">· network disabled (PAS_NETWORK=0): cached data only</span>}
      </div>
      {st.active_scans.length > 0 && (
        <Panel title="Running now">
          <ul className="space-y-1 text-xs" data-testid="status-running">
            {st.active_scans.map((x) => (
              <li key={x.scan_id} className="flex items-center gap-3">
                <span className="h-2 w-2 animate-pulse rounded-full bg-forming" />
                <span className="text-ink">
                  {x.timeframe.toUpperCase()} {x.universe} ({x.trigger})
                </span>
                <span className="text-muted">{x.phase}</span>
                <span className="text-muted">{x.message}</span>
                {x.total_symbols > 0 && (
                  <span className="num ml-auto text-ink">
                    {x.processed_symbols}/{x.total_symbols}
                  </span>
                )}
              </li>
            ))}
          </ul>
        </Panel>
      )}
      <div className="grid gap-4 xl:grid-cols-3">
        {st.intervals.map((c) => (
          <IntervalCard key={c.interval} c={c} onState={onState} />
        ))}
      </div>
      <Panel title="Other data sets">
        <table className="w-full text-xs" data-testid="datasets">
          <thead>
            <tr className="text-left text-muted">
              <th className="py-1 font-medium">Data set</th>
              <th className="py-1 font-medium">Status</th>
              <th className="py-1 font-medium">Coverage</th>
              <th className="py-1 font-medium">From - to</th>
              <th className="py-1 text-right font-medium">Updated</th>
            </tr>
          </thead>
          <tbody>
            {st.datasets.map((d) => (
              <tr key={d.key} className="border-t border-line/50" data-dataset={d.key} data-status={d.status}>
                <td className="py-1.5 text-ink">{d.name}</td>
                <td className={`py-1.5 ${d.status === "ok" ? "text-up" : d.status === "error" ? "text-down" : d.status === "running" ? "text-accent" : "text-forming"}`}>
                  {d.status === "ok" ? "OK" : d.status === "missing" ? "Not downloaded" : d.status === "running" ? "Running" : "Error"}
                  {d.job && (d.job as { state?: string }).state === "running" ? " · updating" : ""}
                </td>
                <td className="py-1.5 text-muted">{d.detail || "-"}</td>
                <td className="num py-1.5 text-muted">{d.first || d.last ? `${d.first ? fmtDate(d.first) : "?"} - ${d.last ? fmtDate(d.last) : "?"}` : "-"}</td>
                <td className="num py-1.5 text-right text-muted">{d.updated ? fmtAgo(d.updated) : "-"}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </Panel>
      {st.storage && <StorageCard sg={st.storage} />}
    </div>
  );
}

const FORMAT_LABEL = { parquet: "Parquet", csv: "CSV" } as const;

/** Where the data lives on this PC, how much space it takes, and the candle format conversion. */
function StorageCard({ sg }: { sg: StorageSummary }) {
  const cv = sg.conversion;
  const other = sg.cache_format === "parquet" ? "csv" : "parquet";
  const saved = (cv.bytes_before ?? 0) - (cv.bytes_after ?? 0);
  return (
    <Panel
      title="Storage on this PC"
      right={
        <span className="num text-xs text-muted" data-testid="storage-total">
          {fmtBytes(sg.total_bytes)} in total
        </span>
      }
    >
      <div className="space-y-3 text-xs" data-testid="storage" data-format={sg.cache_format}>
        <div className="flex flex-wrap items-center gap-x-3 gap-y-1">
          <span className="text-ink">
            Candle files: <b data-testid="storage-format">{FORMAT_LABEL[sg.cache_format]}</b>
          </span>
          <span className="text-muted">
            {sg.cache_format === "parquet"
              ? `compressed columns (zstd), exact values; pyarrow ${sg.pyarrow_version}`
              : sg.requested_format === "csv"
                ? "PAS_CACHE_FORMAT=csv"
                : "pyarrow not installed"}
          </span>
        </div>
        {sg.warning && (
          <div className="rounded border border-forming/40 bg-forming/10 px-2 py-1.5 text-forming" data-testid="storage-warning">
            {sg.warning}
          </div>
        )}
        {cv.state === "running" && (
          <div data-testid="storage-conversion" data-state="running">
            <div className="mb-1 text-ink">
              Converting candle files to {FORMAT_LABEL[cv.target ?? sg.cache_format]}: <span className="num">{cv.done ?? 0}/{cv.total ?? 0}</span>
              <span className="text-muted"> (each file is read back and compared before the old one is deleted)</span>
            </div>
            <div className="h-1.5 w-full overflow-hidden rounded bg-line">
              <div className="h-full bg-accent" style={{ width: `${cv.total ? Math.round((100 * (cv.done ?? 0)) / cv.total) : 0}%` }} />
            </div>
          </div>
        )}
        {cv.state !== "running" && cv.state !== "idle" && (
          <div data-testid="storage-conversion" data-state={cv.state} className="text-muted">
            {cv.state === "error" ? (
              <span className="text-down">Conversion failed: {cv.error}</span>
            ) : cv.state === "skipped" ? (
              <span>Conversion skipped: {cv.skipped}</span>
            ) : cv.converted ? (
              <span>
                <span className="text-up">
                  Converted {cv.converted.toLocaleString("en-IN")} files to {FORMAT_LABEL[cv.target ?? sg.cache_format]}
                </span>{" "}
                {fmtBytes(cv.bytes_before)} → {fmtBytes(cv.bytes_after)}
                {saved > 0 ? ` (${fmtBytes(saved)} saved)` : ""}
                {cv.finished_at ? ` · ${fmtAgo(cv.finished_at)}` : ""}
              </span>
            ) : (
              <span>All candle files are {FORMAT_LABEL[sg.cache_format]}.</span>
            )}
            {!!cv.failed && (
              <span className="ml-2 text-down" title={Object.entries(cv.errors ?? {}).map(([k, v]) => `${k}: ${v}`).join("\n")}>
                {cv.failed} files could not be converted (originals kept; retried at the next start)
              </span>
            )}
            {cv.state === "stopped" && <span className="ml-2">Stopped at shutdown; continues at the next start.</span>}
          </div>
        )}
        {sg.candle_files_other_format > 0 && cv.state !== "running" && sg.parquet_available && (
          <div className="text-muted" data-testid="storage-other-format">
            {sg.candle_files_other_format.toLocaleString("en-IN")} candle files are still {FORMAT_LABEL[other]}; they are converted at the next start of the backend.
          </div>
        )}
        <table className="w-full" data-testid="storage-locations">
          <thead>
            <tr className="text-left text-muted">
              <th className="py-1 font-medium">What</th>
              <th className="hidden py-1 font-medium md:table-cell">Folder / file</th>
              <th className="py-1 text-right font-medium">Files</th>
              <th className="py-1 pl-3 text-right font-medium">Size</th>
            </tr>
          </thead>
          <tbody>
            {sg.locations.map((x) => {
              const ns = sg.candles.find((c) => `cache/${c.namespace}` === x.key);
              return (
                <tr key={x.key} className="border-t border-line/50 align-top" data-location={x.key}>
                  <td className="py-1.5 pr-3 text-ink">
                    {x.label}
                    <code className="mt-0.5 block break-all text-[11px] text-muted md:hidden">{x.path}</code>
                    {ns && ns.intervals.length > 0 && (
                      <div className="mt-0.5 space-x-3 text-muted">
                        {ns.intervals.map((iv) => (
                          <span key={iv.interval} className="num inline-block" data-interval={iv.interval}>
                            {INTERVALS.find((i) => i.key === iv.interval)?.label ?? iv.interval}:{" "}
                            {(["parquet", "csv"] as const)
                              .filter((f) => iv[f].files > 0)
                              .map((f) => `${iv[f].files.toLocaleString("en-IN")} ${FORMAT_LABEL[f]}`)
                              .join(" + ") || "no files"}{" "}
                            ({fmtBytes(iv.parquet.bytes + iv.csv.bytes)})
                          </span>
                        ))}
                      </div>
                    )}
                  </td>
                  <td className="hidden py-1.5 pr-3 md:table-cell">
                    <code className="break-all text-[11px] text-muted" title={x.path}>
                      {x.path}
                    </code>
                  </td>
                  <td className="num whitespace-nowrap py-1.5 text-right text-muted">{x.files.toLocaleString("en-IN")}</td>
                  <td className="num whitespace-nowrap py-1.5 pl-3 text-right text-ink">{fmtBytes(x.bytes)}</td>
                </tr>
              );
            })}
          </tbody>
        </table>
      </div>
    </Panel>
  );
}

function Stocks({ interval, state, setParam }: { interval: CacheInterval; state: string; setParam: (p: Record<string, string>) => void }) {
  const openChart = useOpenChart();
  const [rows, setRows] = useState<SymbolCache[] | null>(null);
  const [q, setQ] = useState("");
  const [error, setError] = useState<string | null>(null);
  const [loaded, setLoaded] = useState("");
  useEffect(() => {
    let live = true; // a slower answer for an earlier filter must not overwrite a newer one
    setRows(null);
    setLoaded("");
    dataApi
      .symbols(interval, state || undefined)
      .then((r) => live && (setRows(r.items), setLoaded(`${interval}:${state}`), setError(null)))
      .catch((e) => live && setError(String(e?.message ?? e)));
    return () => {
      live = false;
    };
  }, [interval, state]);
  const tf = INTERVALS.find((i) => i.key === interval)!.tf;
  const shown = useMemo(() => {
    const n = q.trim().toUpperCase();
    return (rows ?? []).filter((r) => !n || r.symbol.includes(n) || (r.company ?? "").toUpperCase().includes(n));
  }, [rows, q]);
  const cols: Column<SymbolCache>[] = [
    { key: "symbol", label: "Symbol", render: (r) => (r.state === "ok" || r.state === "stale" ? <SymbolButton symbol={r.symbol} onOpen={() => openChart({ symbol: r.symbol, timeframe: tf })} /> : <span className="font-medium text-ink">{r.symbol}</span>), sort: (r) => r.symbol },
    { key: "company", label: "Company", render: (r) => <span className="inline-block max-w-[220px] truncate align-bottom text-muted">{r.company}</span>, sort: (r) => r.company ?? "" },
    { key: "state", label: "State", render: (r) => <span className={STATE_META[r.state].cls} data-state={r.state}>{STATE_META[r.state].label}</span>, sort: (r) => STATES.findIndex((s) => s.key === r.state) },
    { key: "from", label: "From", align: "right", render: (r) => (r.first_ts ? fmtDate(r.first_ts) : "-"), sort: (r) => r.first_ts ?? "" },
    { key: "to", label: "To", align: "right", render: (r) => (r.last_ts ? fmtDate(r.last_ts) : "-"), sort: (r) => r.last_ts ?? "" },
    { key: "years", label: "Years", align: "right", render: (r) => (r.years === null ? "-" : r.years.toFixed(1)), sort: (r) => r.years ?? -1 },
    { key: "rows", label: "Candles", align: "right", render: (r) => r.rows?.toLocaleString("en-IN") ?? "-", sort: (r) => r.rows ?? -1 },
    { key: "fetch", label: "Downloaded", align: "right", render: (r) => (r.last_fetch_at ? fmtAgo(r.last_fetch_at) : "-"), sort: (r) => r.last_fetch_at ?? "" },
    { key: "err", label: "Problem / note", render: (r) => <span className={`inline-block max-w-[360px] truncate align-bottom ${r.error ? "text-down" : "text-muted"}`} title={r.error ?? r.notes ?? ""}>{r.error ?? r.notes ?? ""}</span> },
  ];
  return (
    <div className="space-y-3" data-testid="stocks-tab" data-loaded={loaded}>
      <div className="flex flex-wrap items-center gap-2">
        {INTERVALS.map((i) => (
          <button key={i.key} className={`chip ${interval === i.key ? "chip-on" : ""}`} onClick={() => setParam({ iv: i.key })} data-testid={`stocks-iv-${i.key}`}>
            {i.label}
          </button>
        ))}
        <span className="mx-1 h-5 w-px bg-line" />
        <button className={`chip ${!state ? "chip-on" : ""}`} onClick={() => setParam({ state: "" })} data-testid="stocks-state-all">
          All
        </button>
        {STATES.map((s) => (
          <button key={s.key} className={`chip ${state === s.key ? "chip-on" : ""}`} onClick={() => setParam({ state: s.key })} data-testid={`stocks-state-${s.key}`}>
            {s.label}
          </button>
        ))}
        <input className="ctl ml-auto w-56" placeholder="Symbol or company" value={q} onChange={(e) => setQ(e.target.value)} data-testid="stocks-search" />
      </div>
      {error && <ErrorNote message={error} />}
      {rows === null ? <p className="text-sm text-muted">Loading…</p> : <DataTable rows={shown} columns={cols} testid="stocks-table" empty="No stocks in this state." initialSort={{ key: "state", desc: true }} />}
    </div>
  );
}

function Health({ interval, setParam }: { interval: CacheInterval; setParam: (p: Record<string, string>) => void }) {
  const openChart = useOpenChart();
  const [st, setSt] = useState<HealthStatus | null>(null);
  const [check, setCheck] = useState<string>("");
  const [error, setError] = useState<string | null>(null);
  const current = useRef(interval);
  current.current = interval;
  const load = useCallback(() => {
    dataApi
      .health(interval)
      .then((r) => current.current === interval && (setSt(r), setError(null)))
      .catch((e) => current.current === interval && setError(String(e?.message ?? e)));
  }, [interval]);
  useEffect(() => {
    setSt(null);
    load();
  }, [load]);
  const running = st?.job.state === "running";
  useEffect(() => {
    if (!running) return;
    const t = window.setTimeout(load, 1000);
    return () => window.clearTimeout(t);
  }, [running, st, load]);
  const run = () =>
    dataApi
      .runHealth(interval)
      .then(load)
      .catch((e) => setError(String(e?.message ?? e)));
  const res = st?.result ?? null;
  const tf = INTERVALS.find((i) => i.key === interval)!.tf;
  const label = Object.fromEntries((res?.checks ?? []).map((c) => [c.check, c.label]));
  const issues = (res?.issues ?? []).filter((i) => !check || i.check === check);
  const cols: Column<HealthIssue>[] = [
    {
      key: "symbol",
      label: "Symbol",
      render: (r) => (
        <SymbolButton
          symbol={r.symbol}
          onOpen={() =>
            openChart({
              symbol: r.symbol,
              timeframe: tf,
              context: {
                title: `Data health - ${label[r.check] ?? r.check}`,
                lines: [{ k: "Finding", v: r.detail }],
                markers: r.dates.slice(0, 5).map((d) => ({ t: istTime(d), label: r.check.replace(/_/g, " "), color: "#E3A33B", position: "above" as const })),
                focusT: r.dates.length ? istTime(r.dates[0]) : undefined,
              },
            })
          }
        />
      ),
      sort: (r) => r.symbol,
    },
    { key: "company", label: "Company", render: (r) => <span className="inline-block max-w-[200px] truncate align-bottom text-muted">{r.company}</span>, sort: (r) => r.company ?? "" },
    { key: "check", label: "Finding", render: (r) => <span className="text-ink">{label[r.check] ?? r.check}</span>, sort: (r) => r.check },
    { key: "sev", label: "Severity", render: (r) => <span className={SEV_CLS[r.severity]} data-severity={r.severity}>{r.severity}</span>, sort: (r) => ({ error: 0, warning: 1, info: 2 })[r.severity] },
    { key: "detail", label: "Detail", render: (r) => <span className="inline-block max-w-[420px] truncate align-bottom text-muted" title={r.detail}>{r.detail}</span> },
  ];
  return (
    <div className="space-y-3">
      <div className="flex flex-wrap items-center gap-2">
        {INTERVALS.map((i) => (
          <button key={i.key} className={`chip ${interval === i.key ? "chip-on" : ""}`} onClick={() => (setParam({ iv: i.key }), setCheck(""))} data-testid={`health-iv-${i.key}`}>
            {i.label}
          </button>
        ))}
        <button className="btn-primary ml-2" onClick={run} disabled={running} data-testid="health-run">
          {running ? `Checking ${st?.job.done ?? 0}/${st?.job.total ?? "?"}…` : "Run health check"}
        </button>
        {res && (
          <span className="text-xs text-muted" data-testid="health-summary">
            {fmtDateTime(res.checked_at)} · {res.symbols_checked} stocks checked · {res.symbols_with_issues} with findings · {res.provider}
          </span>
        )}
      </div>
      <p className="text-[11px] text-muted">
        Diagnostics only: nothing is changed, filled or removed. &quot;Split / bonus looks unadjusted&quot; compares the candles with the corporate actions (when downloaded); a big overnight gap alone can be a real move.
      </p>
      {error && <ErrorNote message={error} />}
      {st?.job.state === "error" && <ErrorNote message={`Health check failed: ${st.job.error}`} />}
      {!res && !running && <p className="text-sm text-muted">No health check run yet for this interval.</p>}
      {res && (
        <>
          <div className="grid gap-2 sm:grid-cols-2 xl:grid-cols-5" data-testid="health-checks">
            {res.checks.map((c) => (
              <button
                key={c.check}
                className={`panel px-3 py-2 text-left transition hover:border-accent ${check === c.check ? "border-accent" : ""} ${c.symbols ? "" : "opacity-50"}`}
                onClick={() => setCheck(check === c.check ? "" : c.check)}
                data-check={c.check}
                data-count={c.symbols}
              >
                <div className={`text-[10px] font-semibold uppercase ${SEV_CLS[c.severity]}`}>{c.severity}</div>
                <div className="text-xs text-ink">{c.label}</div>
                <div className="num text-lg text-ink">{c.symbols}</div>
              </button>
            ))}
          </div>
          <DataTable rows={issues} columns={cols} testid="health-issues" empty="No findings." initialSort={{ key: "sev", desc: false }} />
        </>
      )}
    </div>
  );
}

function Logs() {
  const [err, setErr] = useState<{ total: number; items: DownloadErrorRow[]; groups: { error: string; count: number }[] } | null>(null);
  useEffect(() => {
    dataApi.errors(300).then(setErr).catch(() => setErr({ total: 0, items: [], groups: [] }));
  }, []);
  const cols: Column<DownloadErrorRow>[] = [
    { key: "time", label: "Time", render: (r) => <span className="num">{fmtDateTime(r.occurred_at)}</span>, sort: (r) => r.occurred_at },
    { key: "symbol", label: "Symbol", render: (r) => <span className="text-ink">{r.symbol}</span>, sort: (r) => r.symbol },
    { key: "iv", label: "Interval", render: (r) => r.interval, sort: (r) => r.interval },
    { key: "error", label: "Error", render: (r) => <span className="inline-block max-w-[640px] truncate align-bottom text-muted" title={r.error}>{r.error}</span> },
  ];
  return (
    <div className="space-y-4">
      <Panel title="Export logs for debugging">
        <p className="text-xs leading-relaxed text-muted">
          One zip with the backend log files (tails), the recent log lines of this run, the health and data-status reports, download errors, cache
          metadata and the last scans. The OpenAlgo API key is removed and local folder paths are shortened. No drawings, watchlists, notes or labels are
          included.
        </p>
        <a className="btn-primary mt-3" href={dataApi.exportUrl} download data-testid="logs-export">
          Download debug bundle (.zip)
        </a>
      </Panel>
      <Panel title={`Download errors (${err?.total ?? "…"} recorded)`}>
        {err && err.groups.length > 0 && (
          <ul className="mb-3 space-y-0.5 text-xs" data-testid="error-groups">
            {err.groups.map((g) => (
              <li key={g.error} className="flex gap-3">
                <span className="num w-10 shrink-0 text-right text-ink">{g.count}×</span>
                <span className="text-muted">{g.error}</span>
              </li>
            ))}
          </ul>
        )}
        {err && <DataTable rows={err.items} columns={cols} testid="errors-table" empty="No download errors recorded." pageSize={25} />}
      </Panel>
    </div>
  );
}

/** Data status: download coverage and years of history per interval, stock by stock,
 *  data health checks, download errors and the debug-log export. */
export function DataStatus() {
  const [params, setParams] = useSearchParams();
  const tab = params.get("tab") ?? "overview";
  const iv = (params.get("iv") as CacheInterval) || "1d";
  const state = params.get("state") ?? "";
  const [st, setSt] = useState<DataStatusT | null>(null);
  const [error, setError] = useState<string | null>(null);
  const setParam = (patch: Record<string, string>) => {
    const next = new URLSearchParams(params);
    for (const [k, v] of Object.entries(patch)) v ? next.set(k, v) : next.delete(k);
    setParams(next, { replace: true });
  };
  const load = useCallback(() => {
    dataApi
      .status()
      .then((r) => (setSt(r), setError(null)))
      .catch((e) => setError(String(e?.message ?? e)));
  }, []);
  useEffect(load, [load]);
  const busy = !!st && (st.active_scans.length > 0 || st.intervals.some((c) => c.progress?.state === "downloading") || st.storage?.conversion.state === "running");
  useEffect(() => {
    if (tab !== "overview") return;
    const t = window.setTimeout(load, busy ? 3000 : 30000);
    return () => window.clearTimeout(t);
  }, [st, busy, tab, load]);

  return (
    <div className="space-y-4 p-4" data-testid="data-status-page">
      <div className="flex flex-wrap items-end justify-between gap-2">
        <div>
          <h1 className="text-lg font-semibold text-ink">Data status</h1>
          <p className="text-xs text-muted">Is the download complete, how many years of history each stock has, data health checks and logs for debugging.</p>
        </div>
        <div className="flex gap-1.5">
          {TABS.map((t) => (
            <button key={t.key} className={`chip ${tab === t.key ? "chip-on" : ""}`} onClick={() => setParam({ tab: t.key === "overview" ? "" : t.key })} data-testid={`tab-${t.key}`}>
              {t.label}
            </button>
          ))}
        </div>
      </div>
      {error && <ErrorNote message={error} />}
      {tab === "overview" && (st ? <Overview st={st} onState={(i, s) => setParam({ tab: "stocks", iv: i, state: s })} /> : <p className="text-sm text-muted">Loading…</p>)}
      {tab === "stocks" && <Stocks interval={iv} state={state} setParam={setParam} />}
      {tab === "health" && <Health interval={iv} setParam={setParam} />}
      {tab === "logs" && <Logs />}
    </div>
  );
}
