import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { useSearchParams } from "react-router-dom";
import { groupsApi, type GroupLevel, type GroupRow, type GroupsResponse, type MemberRow, type MembersResponse, type PeriodKey } from "../api/groups";
import { ErrorNote, Panel } from "../components/common";
import { DataTable, type Column } from "../components/DataTable";
import { fmtAgo, fmtDate, fmtPct } from "../lib/format";
import { SymbolButton, useOpenChart } from "../lib/openChart";
import { useOnScanFinished } from "../lib/scanActivity";

const LEVELS: { key: GroupLevel; label: string; title: string }[] = [
  { key: "sector", label: "Sector", title: "NIFTY 500 list 'Industry' (NSE sector, ~20 groups)" },
  { key: "industry", label: "Industry", title: "NSE industry (~60 groups; NSE industry classification)" },
  { key: "basic_industry", label: "Basic industry", title: "NSE basic industry (~180 groups, closest to O'Neil's industry groups)" },
];
const PCT_PERIODS: { key: PeriodKey; label: string }[] = [
  { key: "1w", label: "1W" },
  { key: "1m", label: "1M" },
  { key: "3m", label: "3M" },
  { key: "6m", label: "6M" },
  { key: "12m", label: "12M" },
];
const pct = (v: number | null | undefined, d = 1) => (v === null || v === undefined ? "-" : fmtPct(v * 100, d));
const cls = (v: number | null | undefined) => (v === null || v === undefined ? "text-muted" : v >= 0 ? "text-up" : "text-down");
const share = (v: number | null | undefined) => (v === null || v === undefined ? "-" : `${Math.round(v * 100)}%`);

function RankMove({ v }: { v: number | null }) {
  if (v === null || v === 0) return <span className="text-muted">{v === 0 ? "=" : ""}</span>;
  return <span className={v > 0 ? "text-up" : "text-down"}>{v > 0 ? `▲${v}` : `▼${-v}`}</span>;
}

function RsBadge({ v, partial }: { v: number | null; partial?: boolean }) {
  if (v === null) return <span className="text-muted">-</span>;
  const c = v >= 80 ? "border-up/60 text-up" : v >= 50 ? "border-accent/50 text-accent" : v >= 30 ? "border-line text-muted" : "border-down/50 text-down";
  return (
    <span className={`num inline-block min-w-[28px] rounded border px-1 text-center ${c}`} title={partial ? "Partial: less than 12 months of history, rated on the periods available (ASSUMPTION)" : undefined}>
      {v}
      {partial ? "*" : ""}
    </span>
  );
}

function Members({ level, group, onClose }: { level: GroupLevel; group: string; onClose: () => void }) {
  const openChart = useOpenChart();
  const [data, setData] = useState<MembersResponse | null>(null);
  const [error, setError] = useState<string | null>(null);
  useEffect(() => {
    let live = true;
    setData(null);
    groupsApi
      .members(level, group)
      .then((r) => live && (setData(r), setError(null)))
      .catch((e) => live && setError(String(e?.message ?? e)));
    return () => {
      live = false;
    };
  }, [level, group]);
  const g = data?.group;
  const cols: Column<MemberRow>[] = [
    {
      key: "symbol",
      label: "Symbol",
      render: (r) =>
        r.last_close !== undefined ? (
          <SymbolButton
            symbol={r.symbol}
            onOpen={() =>
              openChart({
                symbol: r.symbol,
                timeframe: "1d",
                context: {
                  title: `${group} · RS ${r.rs_rating ?? "-"}`,
                  lines: [
                    { k: "RS rating (1-99)", v: String(r.rs_rating ?? "-") },
                    { k: "6M / 12M", v: `${pct(r.returns["6m"])} / ${pct(r.returns["12m"])}` },
                    { k: "From 52-week high", v: pct(r.pct_from_high) },
                  ],
                },
              })
            }
          />
        ) : (
          <span className="font-medium text-muted" title="No cached daily candles">
            {r.symbol}
          </span>
        ),
      sort: (r) => r.symbol,
    },
    { key: "company", label: "Company", render: (r) => <span className="inline-block max-w-[220px] truncate align-bottom text-muted">{r.company}</span>, sort: (r) => r.company ?? "" },
    { key: "rs", label: "RS", align: "right", render: (r) => <RsBadge v={r.rs_rating} partial={r.composite_partial} />, sort: (r) => r.rs_rating, title: "RS rating 1-99 across the universe (99 = strongest; * = under 12 months of history)" },
    ...PCT_PERIODS.map((p) => ({ key: p.key, label: p.label, align: "right" as const, render: (r: MemberRow) => <span className={cls(r.returns[p.key])}>{pct(r.returns[p.key])}</span>, sort: (r: MemberRow) => r.returns[p.key] ?? null })),
    { key: "high", label: "From high", align: "right", render: (r) => <span className={r.near_high ? "text-up" : "text-muted"}>{pct(r.pct_from_high)}</span>, sort: (r) => r.pct_from_high ?? null, title: "Distance from the 52-week high" },
    { key: "dma", label: "> 50 / 200", align: "right", render: (r) => <span className="text-muted">{r.above_50 === undefined ? "-" : `${r.above_50 ? "✓" : "·"} / ${r.above_200 === null ? "?" : r.above_200 ? "✓" : "·"}`}</span>, title: "Close above the 50- / 200-day average" },
  ];
  return (
    <Panel
      title={`${group} - members`}
      right={
        <button className="btn h-7" onClick={onClose} data-testid="groups-members-close">
          ✕
        </button>
      }
    >
      {error && <ErrorNote message={error} />}
      {g && (
        <div className="mb-3 flex flex-wrap gap-x-5 gap-y-1 text-xs text-muted" data-testid="groups-members-summary">
          <span>
            Rank <span className="num text-ink">{g.rank ?? "-"}</span>
          </span>
          <span>
            1W ago <span className="num text-ink">{g.rank_1w ?? "-"}</span> · 4W <span className="num text-ink">{g.rank_4w ?? "-"}</span> · 13W <span className="num text-ink">{g.rank_13w ?? "-"}</span> · 26W{" "}
            <span className="num text-ink">{g.rank_26w ?? "-"}</span>
          </span>
          <span>
            Above 50-day <span className="num text-ink">{share(g.breadth.above_50)}</span> · 200-day <span className="num text-ink">{share(g.breadth.above_200)}</span>
          </span>
          <span>
            Near 52-week high <span className="num text-ink">{share(g.breadth.near_high)}</span>
          </span>
          {g.excluded_moves > 0 && <span title="Daily moves beyond the limit left out of the group index (bad prints / unadjusted splits)">{g.excluded_moves} prints left out</span>}
        </div>
      )}
      {data === null ? <p className="text-sm text-muted">Loading…</p> : <DataTable rows={data.items} columns={cols} testid="groups-members" empty="No members." initialSort={{ key: "rs", desc: true }} />}
    </Panel>
  );
}

/** Industry group ranking: which groups lead (O'Neil: buy leaders in leading groups). */
export function IndustryGroups() {
  const openChart = useOpenChart();
  const [params, setParams] = useSearchParams();
  const level = (params.get("level") as GroupLevel) || "sector";
  const group = params.get("group");
  const [raw, setRaw] = useState<GroupsResponse | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [showAll, setShowAll] = useState(false);
  const levelRef = useRef(level);
  levelRef.current = level;
  // Never the previous level's groups under the new level's chip while it loads; a late answer
  // for a level the user already left is dropped.
  const data = raw && raw.level === level ? raw : null;
  const setParam = (patch: Record<string, string | null>) => {
    const next = new URLSearchParams(params);
    for (const [k, v] of Object.entries(patch)) v ? next.set(k, v) : next.delete(k);
    setParams(next, { replace: true });
  };
  const load = useCallback(() => {
    groupsApi
      .list(level)
      .then((r) => {
        if (r.level !== levelRef.current) return;
        setRaw(r);
        setError(null);
      })
      .catch((e) => setError(String(e?.message ?? e)));
  }, [level]);
  useEffect(load, [load]);
  useOnScanFinished("1d", null, load);
  const busy = raw?.job.state === "running" || raw?.classification.job.state === "running";
  useEffect(() => {
    if (!busy) return;
    const t = window.setTimeout(load, 2000);
    return () => window.clearTimeout(t);
  }, [busy, raw, load]);
  const cl = raw?.classification; // the same for every level
  const nseReady = !!cl && cl.classified > 0;
  const rows = useMemo(() => (data?.groups ?? []).filter((g) => showAll || g.ranked), [data, showAll]);
  const unranked = (data?.groups ?? []).filter((g) => !g.ranked).length;

  const cols: Column<GroupRow>[] = [
    { key: "rank", label: "#", align: "right", render: (r) => <span className="num text-ink">{r.rank ?? "-"}</span>, sort: (r) => (r.rank === null ? null : -r.rank) },
    { key: "c1w", label: "1W", align: "right", render: (r) => <RankMove v={r.change_1w} />, sort: (r) => r.change_1w, title: "Rank change over 1 week (▲ = moved up)" },
    { key: "c4w", label: "4W", align: "right", render: (r) => <RankMove v={r.change_4w} />, sort: (r) => r.change_4w, title: "Rank change over 4 weeks" },
    {
      key: "name",
      label: "Group",
      render: (r) => (
        <span className={`inline-block max-w-[260px] truncate align-bottom ${r.ranked ? "text-ink" : "text-muted"}`} title={r.ranked ? r.name : `${r.name} (not ranked: ${!r.classified ? "unclassified" : `fewer than ${data?.config?.min_members ?? 3} stocks with data`})`}>
          {r.name}
        </span>
      ),
      sort: (r) => r.name,
    },
    { key: "rs", label: "RS", align: "right", render: (r) => <RsBadge v={r.rs_rating} partial={r.composite_partial} />, sort: (r) => r.rs_rating, title: "Group RS rating 1-99 among the ranked groups (* = group index under 12 months old)" },
    { key: "n", label: "Stocks", align: "right", render: (r) => <span className="num">{r.with_data}</span>, sort: (r) => r.with_data },
    ...PCT_PERIODS.map((p) => ({ key: p.key, label: p.label, align: "right" as const, render: (r: GroupRow) => <span className={cls(r.returns[p.key])}>{pct(r.returns[p.key])}</span>, sort: (r: GroupRow) => r.returns[p.key] ?? null })),
    { key: "vs", label: `vs ${data?.benchmark ?? "index"} 6M`, align: "right", render: (r) => <span className={cls(r.vs_benchmark["6m"])}>{pct(r.vs_benchmark["6m"])}</span>, sort: (r) => r.vs_benchmark["6m"] ?? null, title: "6-month return relative to the benchmark index" },
    { key: "a50", label: "> 50d", align: "right", render: (r) => share(r.breadth.above_50), sort: (r) => r.breadth.above_50 ?? null, title: "Share of members above their 50-day average" },
    { key: "a200", label: "> 200d", align: "right", render: (r) => share(r.breadth.above_200), sort: (r) => r.breadth.above_200 ?? null, title: "Share of members above their 200-day average" },
    { key: "hi", label: "Near high", align: "right", render: (r) => share(r.breadth.near_high), sort: (r) => r.breadth.near_high ?? null, title: `Share of members within ${Math.round((data?.config?.near_high_pct ?? 0.25) * 100)} % of their 52-week high` },
    {
      key: "leaders",
      label: "Leaders",
      render: (r) => (
        <span className="flex gap-1.5">
          {r.leaders.map((l) => (
            <button
              key={l.symbol}
              className="rounded border border-line px-1 text-[11px] text-ink hover:border-accent"
              title={`RS ${l.rs_rating ?? "-"}`}
              onClick={(e) => {
                e.stopPropagation();
                openChart({ symbol: l.symbol, timeframe: "1d", context: { title: `${r.name} leader · RS ${l.rs_rating ?? "-"}`, lines: [{ k: "Group rank", v: String(r.rank ?? "-") }] } });
              }}
              data-testid="groups-leader"
            >
              {l.symbol}
            </button>
          ))}
        </span>
      ),
    },
  ];

  return (
    <div className="space-y-4 p-4" data-testid="groups-page">
      <div className="flex flex-wrap items-end justify-between gap-3">
        <div>
          <h1 className="text-lg font-semibold text-ink">Industry Groups</h1>
          <p className="text-xs text-muted">
            Which groups lead the market: equal-weighted group indices of the universe stocks, ranked by an IBD-style composite of 3 / 6 / 9 / 12-month returns. Leaders in leading groups - analytics, not
            recommendations.
          </p>
        </div>
        <div className="flex flex-wrap items-center gap-1.5">
          {LEVELS.map((l) => (
            <button
              key={l.key}
              className={`chip ${level === l.key ? "chip-on" : ""}`}
              title={l.key !== "sector" && !nseReady ? `${l.title} - needs the NSE industry classification (fetch below)` : l.title}
              disabled={l.key !== "sector" && !nseReady}
              onClick={() => setParam({ level: l.key, group: null })}
              data-testid={`groups-level-${l.key}`}
            >
              {l.label}
            </button>
          ))}
          <button className="btn h-7" disabled={data?.job.state === "running"} onClick={() => groupsApi.refresh().then(load)} data-testid="groups-refresh" title="Compute the ranking again from the cached candles">
            {data?.job.state === "running" ? "Computing…" : "Recompute"}
          </button>
        </div>
      </div>
      {error && <ErrorNote message={error} />}
      {cl && (
        <div className="flex flex-wrap items-center gap-2 text-[11px] text-muted" data-testid="groups-classification">
          <span>
            NSE industry classification: <span className="num text-ink">{cl.classified}</span> of <span className="num">{cl.universe}</span> stocks
            {cl.last_fetch ? ` · fetched ${fmtAgo(cl.last_fetch)}` : ""}
          </span>
          {cl.job.state === "running" && (
            <span className="text-accent">
              fetching {cl.job.done ?? 0}/{cl.job.total ?? "?"}…
            </span>
          )}
          {cl.job.stopped && <span className="text-forming">{cl.job.stopped}</span>}
          {cl.job.state !== "running" && cl.network_enabled && cl.due > 0 && (
            <button className="chip h-6" onClick={() => groupsApi.fetchClassification().then(load)} data-testid="groups-fetch-classification">
              Fetch for {cl.due} {cl.due === 1 ? "stock" : "stocks"} (~{Math.max(1, Math.round((cl.due * 0.5) / 60))} min)
            </button>
          )}
          {!cl.network_enabled && <span>(network disabled)</span>}
        </div>
      )}
      {!data && !error && (
        <p className="text-sm text-muted" data-testid="groups-loading">
          Loading…
        </p>
      )}
      {data && !data.ready && (
        <p className="text-sm text-muted" data-testid="groups-computing">
          {data.job.state === "error" ? `Computation failed: ${data.job.error}` : "Computing the group ranking from the cached daily candles…"}
        </p>
      )}
      {data?.ready && (
        <>
          <div className="flex flex-wrap items-center gap-x-4 gap-y-1 text-[11px] text-muted" data-testid="groups-meta">
            <span>
              As of <span className="text-ink">{data.asof ? fmtDate(data.asof) : "-"}</span> (completed daily candles)
            </span>
            <span>
              <span className="num text-ink">{data.ranked}</span> groups ranked · {data.with_data} of {data.universe} stocks with data
              {data.unclassified ? ` · ${data.unclassified} unclassified` : ""}
            </span>
            {data.benchmark && (
              <span>
                {data.benchmark}: 3M {pct(data.benchmark_returns?.["3m"])} · 6M {pct(data.benchmark_returns?.["6m"])} · 12M {pct(data.benchmark_returns?.["12m"])}
              </span>
            )}
            {data.stale && <span className="text-forming">updating…</span>}
            <label className="ml-auto flex cursor-pointer items-center gap-1.5">
              <input type="checkbox" checked={showAll} onChange={(e) => setShowAll(e.target.checked)} data-testid="groups-show-all" />
              show {unranked} unranked (small / unclassified)
            </label>
          </div>
          <DataTable rows={rows} columns={cols} testid="groups-table" onRow={(r) => setParam({ group: r.name })} initialSort={{ key: "rank", desc: true }} empty="No groups." pageSize={100} />
          {group && <Members level={level} group={group} onClose={() => setParam({ group: null })} />}
          <p className="text-[11px] leading-relaxed text-muted">
            ASSUMPTION (engineering defaults, not validated; GroupRankConfig {data.config?.version} {data.config?.hash}): group index = equal-weighted daily mean of the members&apos; returns
            (dividend-adjusted close where available; daily moves beyond {Math.round((data.config?.max_daily_move ?? 0.4) * 100)} % left out as bad prints); composite ={" "}
            {Object.entries(data.config?.weights ?? {})
              .map(([k, w]) => `${Math.round(w * 100)} % ${k.toUpperCase()}`)
              .join(" + ")}
            ; groups need {data.config?.min_members} stocks with data; groups are today&apos;s members (survivorship). Stocks / groups with under 12 months of history are rated on the periods they have (marked *). Earlier ranks use the group index up to that day only.
          </p>
        </>
      )}
    </div>
  );
}
