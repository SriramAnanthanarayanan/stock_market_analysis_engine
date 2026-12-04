import { useEffect, useState } from "react";
import { Link } from "react-router-dom";
import { dataSourceApi, type ConnTest, type DataSourceInfo } from "../api/data";
import { ErrorNote, KV, Panel } from "../components/common";
import { refreshDataSource } from "../lib/dataSource";
import { fmtAgo, fmtDateTime } from "../lib/format";

const CONN_LABEL: Record<string, { text: string; cls: string }> = {
  connected: { text: "Connected", cls: "text-up" },
  auth_error: { text: "Broker logged out / key refused", cls: "text-down" },
  unreachable: { text: "OpenAlgo not reachable", cls: "text-down" },
  not_configured: { text: "Not configured", cls: "text-forming" },
  not_used: { text: "Not in use", cls: "text-muted" },
};

function TestResult({ t }: { t: ConnTest }) {
  return (
    <div className={`mt-3 rounded-md border px-3 py-2 text-xs ${t.ok ? "border-up/40 bg-up/5" : "border-down/40 bg-down/5"}`} data-testid="oa-test-result" data-ok={t.ok}>
      <div className="mb-1 flex items-center gap-2">
        <span className={`font-semibold ${t.ok ? "text-up" : "text-down"}`}>{t.ok ? "Connection works" : "Connection test failed"}</span>
        <span className="text-muted">
          {t.host} · {t.latency_ms} ms · {fmtDateTime(t.checked_at)}
        </span>
      </div>
      <ul className="space-y-0.5">
        {t.steps.map((s) => (
          <li key={s.step} className="flex gap-2" data-step={s.step} data-ok={s.ok}>
            <span className={s.ok ? "text-up" : "text-down"}>{s.ok ? "✓" : "✗"}</span>
            <span className="w-16 shrink-0 text-muted">{s.step}</span>
            <span className="text-ink">{s.detail}</span>
          </li>
        ))}
      </ul>
      {t.supports && !t.supports["1h"] && (
        <p className="mt-1 text-forming">The broker lists no 1-hour candles: 1H / 4H scans will have no data with this source.</p>
      )}
      {t.error && <p className="mt-1 text-down">{t.error}</p>}
    </div>
  );
}

/** Data source settings: Yahoo (default, educational use) or the user's broker via OpenAlgo. */
export function DataSource() {
  const [ds, setDs] = useState<DataSourceInfo | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const [busy, setBusy] = useState<string | null>(null);
  const [host, setHost] = useState("");
  const [key, setKey] = useState("");
  const [source, setSource] = useState<"api" | "db">("api");
  const [spacing, setSpacing] = useState("0.34");
  const [test, setTest] = useState<ConnTest | null>(null);

  const apply = (d: DataSourceInfo) => {
    setDs(d);
    refreshDataSource(d);
    setHost(d.openalgo.host);
    setSource(d.openalgo.source);
    setSpacing(String(d.openalgo.min_interval_s));
    if (d.openalgo.last_test && !test) setTest(d.openalgo.last_test);
  };
  useEffect(() => {
    dataSourceApi
      .get(true)
      .then(apply)
      .catch((e) => setError(String(e?.message ?? e)));
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  const run = async (label: string, fn: () => Promise<void>) => {
    setBusy(label);
    setError(null);
    setNotice(null);
    try {
      await fn();
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
    } finally {
      setBusy(null);
    }
  };
  const dirty = !!ds && (host.trim() !== ds.openalgo.host || key.trim() !== "" || source !== ds.openalgo.source || Number(spacing) !== ds.openalgo.min_interval_s);
  const save = () =>
    run("save", async () => {
      const d = await dataSourceApi.saveOpenAlgo({ host: host.trim(), api_key: key.trim() || undefined, source, min_interval_s: Number(spacing) });
      setKey("");
      apply(d);
      setNotice("OpenAlgo settings saved.");
    });
  const doTest = () =>
    run("test", async () => {
      setTest(null); // never the previous result while the new test runs
      if (dirty) {
        const d = await dataSourceApi.saveOpenAlgo({ host: host.trim(), api_key: key.trim() || undefined, source, min_interval_s: Number(spacing) });
        setKey("");
        apply(d);
      }
      setTest(await dataSourceApi.test({}));
      apply(await dataSourceApi.get(false));
    });
  const activate = (src: "yahoo" | "openalgo") =>
    run(src, async () => {
      apply(await dataSourceApi.activate(src));
      apply(await dataSourceApi.get(true)); // broker session state right away
      setNotice(
        src === "openalgo"
          ? "Switched to your broker. Its candles download in the background into their own folder (the first download takes a while: see Data status). Yahoo candles are kept."
          : "Switched back to Yahoo Finance. Its saved candles are used again; only newer candles are downloaded.",
      );
    });
  const removeKey = () =>
    run("clear", async () => {
      apply(await dataSourceApi.saveOpenAlgo({ clear_key: true }));
      setTest(null);
      setNotice("API key removed.");
    });
  const check = () =>
    run("check", async () => {
      await dataSourceApi.checkConnection();
      apply(await dataSourceApi.get(true));
    });

  if (!ds) return <div className="p-4">{error ? <ErrorNote message={error} /> : <p className="text-sm text-muted">Loading…</p>}</div>;
  const conn = ds.connection ? CONN_LABEL[ds.connection.state] : null;
  const isBroker = ds.active === "openalgo";

  return (
    <div className="space-y-4 p-4" data-testid="data-source-page">
      <div>
        <h1 className="text-lg font-semibold text-ink">Data source</h1>
        <p className="text-xs text-muted">
          Where candles come from. Yahoo Finance is the default (educational use). Connect your own broker through a self-hosted{" "}
          <a className="text-accent hover:underline" href="https://docs.openalgo.in" target="_blank" rel="noreferrer">
            OpenAlgo
          </a>{" "}
          server to analyse your broker's data. Download progress and coverage: <Link to="/data" className="text-accent hover:underline">Data status</Link>.
        </p>
      </div>
      {error && <ErrorNote message={error} />}
      {notice && <div className="rounded-md border border-accent/40 bg-accent/10 px-3 py-2 text-sm text-ink" data-testid="ds-notice">{notice}</div>}

      <Panel title="Active source">
        <div className="grid gap-x-8 gap-y-1 md:grid-cols-2">
          <div>
            <KV k="Source" v={<span data-testid="ds-active" data-active={ds.active} className={isBroker ? "text-up" : "text-forming"}>{isBroker ? `Broker via OpenAlgo${ds.openalgo.broker ? ` (${ds.openalgo.broker})` : ""}` : "Yahoo Finance (educational use)"}</span>} />
            <KV k="Price basis" v={ds.price_basis_label} />
            <KV k="Candle folder" v={<span className="break-all font-mono text-[11px]">{ds.cache_folder}</span>} />
            <KV k="Active since" v={ds.activated_at ? fmtDateTime(ds.activated_at) : "default"} />
          </div>
          <div>
            {isBroker && conn && (
              <KV
                k="Broker session"
                v={
                  <span className={conn.cls} data-testid="ds-connection" data-state={ds.connection?.state}>
                    {conn.text}
                    {ds.connection?.broker ? ` (${ds.connection.broker})` : ""}
                    {ds.connection?.checked_at ? ` · checked ${fmtAgo(ds.connection.checked_at)}` : ""}
                  </span>
                }
              />
            )}
            <KV k="Last download" v={ds.last_download_success ? fmtAgo(ds.last_download_success) : "-"} />
            <KV k="Last download problem" v={<span className={ds.last_download_error ? "text-down" : ""}>{ds.last_download_error ?? "none"}</span>} />
            {ds.switch.state === "switched" && (
              <KV k="Last switch" v={`${ds.switch.from} → ${ds.switch.to} · ${ds.switch.restored_rows ?? 0} cached series reused${ds.switch.rescan ? " · downloading" : ""}`} />
            )}
          </div>
        </div>
        <p className="mt-2 rounded border border-line bg-page/60 px-2 py-1.5 text-[11px] leading-relaxed text-muted" data-testid="ds-disclaimer">
          {ds.disclaimer}
        </p>
        {isBroker && (
          <div className="mt-2 flex gap-2">
            <button className="btn" onClick={check} disabled={!!busy} data-testid="ds-check">
              {busy === "check" ? "Checking…" : "Check broker session"}
            </button>
          </div>
        )}
      </Panel>

      <div className="grid gap-4 lg:grid-cols-2">
        <Panel title="Yahoo Finance (default)">
          <p className="text-xs leading-relaxed text-muted">{ds.yahoo.note}</p>
          <ul className="mt-2 list-disc space-y-0.5 pl-4 text-[11px] text-muted">
            <li>Unofficial; prices can be delayed, incomplete or revised. Personal, non-commercial use under Yahoo's terms.</li>
            <li>Shown with an &quot;Educational use only&quot; notice until you connect a broker.</li>
          </ul>
          <div className="mt-3">
            {ds.active === "yahoo" ? (
              <span className="text-xs text-forming" data-testid="yahoo-active">In use</span>
            ) : (
              <button className="btn" onClick={() => activate("yahoo")} disabled={!!busy} data-testid="use-yahoo">
                {busy === "yahoo" ? "Switching…" : "Switch back to Yahoo"}
              </button>
            )}
          </div>
        </Panel>

        <Panel title="Your broker via OpenAlgo">
          <ol className="mb-3 list-decimal space-y-0.5 pl-4 text-[11px] text-muted">
            <li>Install and start OpenAlgo on this PC (or your own server) and log in to your broker there. Broker logins expire daily.</li>
            <li>Copy the API key from OpenAlgo → API Key and paste it below.</li>
            <li>Test the connection, then switch. Orders are never sent: only ping, intervals and history are called.</li>
          </ol>
          <div className="grid gap-2 sm:grid-cols-2">
            <label className="text-xs text-muted">
              OpenAlgo address
              <input className="ctl mt-1 w-full" value={host} onChange={(e) => setHost(e.target.value)} placeholder="http://127.0.0.1:5000" data-testid="oa-host" />
            </label>
            <label className="text-xs text-muted">
              API key {ds.openalgo.api_key_set && <span className="text-muted">(saved: {ds.openalgo.api_key_masked})</span>}
              <input
                className="ctl mt-1 w-full"
                type="password"
                autoComplete="off"
                value={key}
                onChange={(e) => setKey(e.target.value)}
                placeholder={ds.openalgo.api_key_set ? "leave empty to keep the saved key" : "paste the OpenAlgo API key"}
                data-testid="oa-key"
              />
            </label>
            <label className="text-xs text-muted">
              History from
              <select className="ctl mt-1 w-full" value={source} onChange={(e) => setSource(e.target.value as "api" | "db")} data-testid="oa-source">
                <option value="api">Broker API (live account)</option>
                <option value="db">OpenAlgo Historify database</option>
              </select>
            </label>
            <label className="text-xs text-muted" title="Pause between two history requests; brokers limit history requests (often ~3 per second).">
              Seconds between requests
              <input className="ctl mt-1 w-full" type="number" min={0} max={10} step={0.05} value={spacing} onChange={(e) => setSpacing(e.target.value)} data-testid="oa-spacing" />
            </label>
          </div>
          <div className="mt-3 flex flex-wrap gap-2">
            <button className="btn" onClick={save} disabled={!!busy || !dirty} data-testid="oa-save">
              {busy === "save" ? "Saving…" : "Save"}
            </button>
            <button className="btn" onClick={doTest} disabled={!!busy || (!ds.openalgo.api_key_set && !key.trim())} data-testid="oa-test">
              {busy === "test" ? "Testing…" : "Test connection"}
            </button>
            {!isBroker && (
              <button className="btn-primary" onClick={() => activate("openalgo")} disabled={!!busy || !ds.openalgo.api_key_set || dirty} data-testid="use-openalgo" title={dirty ? "Save the settings first" : undefined}>
                {busy === "openalgo" ? "Testing and switching…" : "Use my broker data"}
              </button>
            )}
            {ds.openalgo.api_key_set && !isBroker && (
              <button className="btn ml-auto" onClick={removeKey} disabled={!!busy} data-testid="oa-clear">
                Remove key
              </button>
            )}
          </div>
          {test && <TestResult t={test} />}
          <div className="mt-3 rounded border border-line bg-page/60 px-2 py-1.5 text-[11px] leading-relaxed text-muted">
            <p className="font-medium text-ink">What switching does</p>
            <ul className="mt-0.5 list-disc space-y-0.5 pl-4">
              <li>Broker candles go into their own folder; the Yahoo candles are kept, so switching back needs no new download.</li>
              <li>The first broker download fetches full daily history (2 years of hourly) for every stock and takes a while; follow it on Data status.</li>
              <li>Pattern tracks of the old source close (&quot;data changed&quot;); every timeframe is rescanned on the new candles.</li>
              <li>Index charts keep NSE's official index history; index 1H candles stay on Yahoo.</li>
              <li>Split / bonus adjustment is as your broker supplies it; Data health flags series that look unadjusted.</li>
            </ul>
          </div>
        </Panel>
      </div>
    </div>
  );
}
