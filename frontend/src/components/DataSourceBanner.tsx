import { Link } from "react-router-dom";
import { useDataSource } from "../lib/dataSource";

/** Header chip: which data source feeds the charts. */
export function DataSourceBadge() {
  const ds = useDataSource();
  if (!ds) return null;
  if (ds.active === "yahoo") {
    return (
      <Link
        to="/data/source"
        className="rounded border border-forming/50 px-1.5 py-0.5 text-[10px] font-semibold uppercase tracking-wider text-forming hover:bg-forming/10"
        data-testid="data-source-badge"
        data-source="yahoo"
        title="Market data: Yahoo Finance (educational use). Click to connect your broker through OpenAlgo."
      >
        Yahoo data · educational
      </Link>
    );
  }
  const st = ds.connection?.state;
  const ok = st === "connected" || st === undefined;
  const broker = ds.connection?.broker || ds.openalgo.broker || "broker";
  return (
    <Link
      to="/data/source"
      className={`rounded border px-1.5 py-0.5 text-[10px] font-semibold uppercase tracking-wider ${ok ? "border-up/50 text-up hover:bg-up/10" : "border-down/60 text-down hover:bg-down/10"}`}
      data-testid="data-source-badge"
      data-source="openalgo"
      data-connection={st ?? "unknown"}
      title={ok ? `Market data: your ${broker} account through OpenAlgo` : `Broker data source: ${ds.connection?.message ?? st}`}
    >
      {broker} via OpenAlgo{ok ? "" : " · offline"}
    </Link>
  );
}

/**
 * Educational-use notice while Yahoo is the data source (until the user connects a
 * broker), or a warning when the broker data source cannot be reached.
 */
export function DataSourceBanner() {
  const ds = useDataSource();
  if (!ds) return null;
  if (ds.educational_use) {
    return (
      <div className="flex flex-wrap items-center gap-x-3 gap-y-1 border-b border-forming/30 bg-forming/10 px-4 py-1 text-[11px] text-ink" data-testid="edu-banner">
        <span className="font-semibold uppercase tracking-wide text-forming">Educational use only</span>
        <span className="text-muted">
          Market data: Yahoo Finance - unofficial, may be delayed, incomplete or revised; personal, non-commercial use. Not investment advice.
        </span>
        <Link to="/data/source" className="ml-auto text-accent hover:underline" data-testid="edu-banner-connect">
          Connect your broker (OpenAlgo) →
        </Link>
      </div>
    );
  }
  const st = ds.connection?.state;
  if (!st || st === "connected" || st === "not_used") return null;
  return (
    <div className="flex flex-wrap items-center gap-x-3 gap-y-1 border-b border-down/40 bg-down/10 px-4 py-1 text-[11px] text-ink" data-testid="broker-banner" data-connection={st}>
      <span className="font-semibold uppercase tracking-wide text-down">Broker data offline</span>
      <span className="text-muted">
        {st === "auth_error"
          ? "OpenAlgo refused the API key or your broker session is logged out (broker logins expire daily). New candles are not downloaded until you log in to your broker in OpenAlgo."
          : `OpenAlgo is not reachable (${ds.connection?.message ?? st}). Charts show the candles already downloaded.`}
      </span>
      <Link to="/data/source" className="ml-auto text-accent hover:underline">
        Data source settings →
      </Link>
    </div>
  );
}
