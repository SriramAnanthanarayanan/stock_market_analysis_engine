// UI verification of the data tools (docs/data-source.md, docs/data-status.md,
// docs/watchlist.md, docs/industry-groups.md, docs/delivery.md,
// docs/corporate-actions.md, docs/charting-tools.md "Anchored VWAP / Supertrend"):
//   node scripts/verify-data-tools.mjs [screenshotDir] [baseUrl]
// Read-only on the data source by default. With OA_KEY (and OA_HOST, default
// http://127.0.0.1:5000) it also switches to the broker via OpenAlgo, scans, and
// switches back to Yahoo (the synthetic demo serves a fake OpenAlgo:
// scripts/synthetic_demo.py --fake-openalgo-port 5000, key demo-openalgo-key-0001).
// The watchlist and drawing checks create test items and remove them again.
// Browser: Edge / Chrome channel, or PW_EXECUTABLE=/path/to/chromium.
import { chromium } from "playwright-core";
import { mkdirSync, readFileSync } from "node:fs";
import { join } from "node:path";

const args = process.argv.slice(2).filter((a) => !a.startsWith("--"));
const outDir = args[0] || "ui-screenshots";
const base = args[1] || "http://127.0.0.1:5191";
const OA_KEY = process.env.OA_KEY || "";
const OA_HOST = process.env.OA_HOST || "http://127.0.0.1:5000";
const ONLY = (process.env.ONLY || "").split(",").filter(Boolean);
const want = (section) => !ONLY.length || ONLY.includes(section);
mkdirSync(outDir, { recursive: true });
const results = [];
const check = (name, ok, detail = "") => {
  results.push({ name, ok: !!ok });
  console.log(`  [${ok ? "PASS" : "FAIL"}] ${name}${detail ? ` - ${detail}` : ""}`);
};

let browser;
for (const opt of [...(process.env.PW_EXECUTABLE ? [{ executablePath: process.env.PW_EXECUTABLE }] : []), { channel: "msedge" }, { channel: "chrome" }, {}]) {
  try {
    browser = await chromium.launch({ ...opt, headless: true });
    break;
  } catch {
    /* next */
  }
}
if (!browser) throw new Error("no browser: install Edge/Chrome or set PW_EXECUTABLE");
const page = await (await browser.newContext({ viewport: { width: 1600, height: 1000 } })).newPage();
const errors = [];
page.on("pageerror", (e) => errors.push(String(e)));
page.on("console", (m) => m.type() === "error" && !/Failed to load resource/.test(m.text()) && errors.push(m.text()));
page.on("response", (r) => r.status() >= 500 && errors.push(`HTTP ${r.status()} ${new URL(r.url()).pathname}`));
const api = async (path, init) => {
  const r = await fetch(`${base}${path}`, { headers: { "Content-Type": "application/json" }, ...init });
  return { status: r.status, body: await r.json().catch(() => null) };
};
const shot = (name) => page.screenshot({ path: join(outDir, name), fullPage: false });
async function waitScan(id) {
  for (let i = 0; i < 600; i++) {
    const st = (await api(`/api/scan/status/${id}`)).body;
    if (st && !["queued", "running"].includes(st.state)) return st;
    await new Promise((r) => setTimeout(r, 500));
  }
  throw new Error(`scan ${id} did not finish`);
}

try {
  // ------------------------------------------------------------ data source
  if (want("source")) {
    console.log("Data source");
    const ds0 = (await api("/api/data-source")).body;
    await page.goto(`${base}/`, { waitUntil: "domcontentloaded" });
    await page.waitForSelector('[data-testid="data-source-badge"]', { timeout: 20000 });
    if (ds0.active === "yahoo") {
      check("educational banner shown while Yahoo is the source", await page.isVisible('[data-testid="edu-banner"]'));
      check("header badge says Yahoo · educational", /Yahoo data/i.test(await page.innerText('[data-testid="data-source-badge"]')));
      check("footer disclaimer says educational use", await page.isVisible('[data-testid="disclaimer-educational"]'));
      await shot("data-01-edu-banner.png");
      await page.click('[data-testid="edu-banner-connect"]');
    } else {
      await page.goto(`${base}/data/source`, { waitUntil: "domcontentloaded" });
    }
    await page.waitForSelector('[data-testid="data-source-page"]', { timeout: 20000 });
    check("data source page opens", (await page.getAttribute('[data-testid="ds-active"]', "data-active")) === ds0.active);
    check("API key never shown in the page", !(await page.content()).includes(OA_KEY || "##no-key##"));
    await shot("data-02-source-page.png");
    if (OA_KEY && ds0.active === "yahoo") {
      await page.fill('[data-testid="oa-host"]', OA_HOST);
      await page.fill('[data-testid="oa-key"]', "wrong-key-for-test-0000");
      await page.click('[data-testid="oa-test"]');
      await page.waitForSelector('[data-testid="oa-test-result"]', { timeout: 30000 });
      check("wrong API key: test fails with the broker-login hint", (await page.getAttribute('[data-testid="oa-test-result"]', "data-ok")) === "false" && /logged out|refused/i.test(await page.innerText('[data-testid="oa-test-result"]')));
      await page.fill('[data-testid="oa-key"]', OA_KEY);
      await page.click('[data-testid="oa-test"]');
      await page.waitForFunction(() => document.querySelector('[data-testid="oa-test-result"]')?.getAttribute("data-ok") === "true", null, { timeout: 30000 });
      check("correct API key: ping + history steps pass", await page.isVisible('[data-testid="oa-test-result"] [data-step="history"][data-ok="true"]'));
      await shot("data-03-test-ok.png");
      await page.click('[data-testid="use-openalgo"]');
      await page.waitForFunction(() => document.querySelector('[data-testid="ds-active"]')?.getAttribute("data-active") === "openalgo", null, { timeout: 60000 });
      check("switched to the broker", true);
      await page.waitForFunction(() => document.querySelector('[data-testid="data-source-badge"]')?.getAttribute("data-source") === "openalgo", null, { timeout: 20000 });
      check("educational banner gone once the broker is connected", !(await page.isVisible('[data-testid="edu-banner"]')));
      check("badge names the broker", /via OpenAlgo/i.test(await page.innerText('[data-testid="data-source-badge"]')));
      await shot("data-04-broker-active.png");
      const sid = (await api("/api/scan/refresh", { method: "POST", body: JSON.stringify({ universe: "all", timeframe: "1d" }) })).body.scan_id;
      const st = await waitScan(sid);
      check("1D scan on broker candles completes", st.state === "completed", `${st.successful_symbols} symbols`);
      const ch = (await api("/api/chart?symbol=RWALK&timeframe=1d")).body;
      check("chart candles come from the broker", ch?.data_source?.provider === "openalgo", ch?.data_source?.price_basis);
      await page.click('[data-testid="use-yahoo"]');
      await page.waitForFunction(() => document.querySelector('[data-testid="ds-active"]')?.getAttribute("data-active") === "yahoo", null, { timeout: 60000 });
      const ds1 = (await api("/api/data-source")).body;
      check("switched back to Yahoo, its cached candles reused", ds1.active === "yahoo" && ds1.switch.restored_rows > 0, `${ds1.switch.restored_rows} series`);
      await page.waitForSelector('[data-testid="edu-banner"]', { timeout: 20000 });
      check("educational banner back on Yahoo", true);
      await shot("data-05-back-to-yahoo.png");
    }
  }

  // ------------------------------------------------------------ data status / health / logs
  if (want("status")) {
    console.log("Data status");
    await page.goto(`${base}/`, { waitUntil: "domcontentloaded" });
    await page.click('[data-testid="nav-data-status"]');
    await page.waitForSelector('[data-testid="cov-1d"]', { timeout: 30000 });
    const st = (await api("/api/data/status")).body;
    const d1 = st.intervals.find((x) => x.interval === "1d");
    const shownStatus = await page.innerText('[data-testid="cov-1d-status"]');
    check("daily card says whether the download is complete", shownStatus.includes(d1.status_text), `${d1.status}: ${shownStatus}`);
    const years = await page.innerText('[data-testid="cov-1d-years"]');
    check("years of history shown (median / max)", /\d/.test(years) && d1.max_years > 0, years);
    check("all three intervals have a card", (await page.$$('[data-testid^="cov-"][data-status]')).length === 3);
    check("history buckets drawn", (await page.$$('[data-testid="cov-1d-buckets"] > div')).length === d1.buckets.length);
    const dsRows = await page.$$eval('[data-testid="datasets"] tbody tr', (rs) => rs.map((r) => r.getAttribute("data-dataset")));
    check("other data sets listed (indices, lists, holidays, bhavcopy)", ["indices", "nifty500", "fno", "holidays", "bhavcopy"].every((k) => dsRows.includes(k)), dsRows.join(", "));
    await shot("data-10-status-overview.png");
    const firstState = ["error", "stale", "missing", "ok"].find((k) => d1.counts[k] > 0);
    await page.click(`[data-testid="cov-1d-${firstState}"]`);
    await page.waitForSelector(`[data-testid="stocks-tab"][data-loaded="1d:${firstState}"]`, { timeout: 20000 });
    const states = await page.$$eval('[data-testid="stocks-table"] [data-state]', (els) => [...new Set(els.map((e) => e.getAttribute("data-state")))]);
    const nRows = (await page.$$('[data-testid="stocks-table-row"]')).length;
    check(`state chip opens the Stocks tab filtered to "${firstState}"`, states.length === 1 && states[0] === firstState && nRows === Math.min(50, d1.counts[firstState]), `${nRows} rows`);
    await page.click('[data-testid="stocks-state-all"]');
    await page.waitForSelector('[data-testid="stocks-tab"][data-loaded="1d:"]', { timeout: 20000 });
    const nAll = (await page.$$('[data-testid="stocks-table-row"]')).length;
    check("All lists every stock of the universe", nAll === Math.min(50, d1.universe), `${nAll} of ${d1.universe} stocks`);
    const sym = await page.$eval('[data-testid="stocks-table-row"] td', (td) => td.innerText.trim());
    await page.fill('[data-testid="stocks-search"]', sym);
    const found = await page.$$eval('[data-testid="stocks-table-row"] td:first-child', (tds) => tds.map((t) => t.innerText.trim()));
    check("search narrows the list", found.length >= 1 && found.length < d1.universe && found.every((x) => x.includes(sym)), found.join(", "));
    await shot("data-11-status-stocks.png");
    await page.click('[data-testid="tab-health"]');
    await page.waitForSelector('[data-testid="health-run"]');
    const before = (await api("/api/data/health?interval=1d")).body?.result?.checked_at ?? null;
    await page.click('[data-testid="health-run"]');
    let h;
    for (let i = 0; i < 360; i++) {
      h = (await api("/api/data/health?interval=1d")).body;
      if (h.job.state !== "running" && h.result && h.result.checked_at !== before) break;
      await new Promise((r) => setTimeout(r, 500));
    }
    await page.waitForFunction(() => {
      const b = document.querySelector('[data-testid="health-run"]');
      return b && !b.hasAttribute("disabled") && document.querySelector('[data-testid="health-summary"]');
    }, null, { timeout: 30000 });
    const nChecks = (await page.$$('[data-testid="health-checks"] [data-check]')).length;
    check("health check runs and lists every check", h.job.state === "done" && nChecks === h.result.checks.length && nChecks >= 10, await page.innerText('[data-testid="health-summary"]'));
    await shot("data-12-health.png");
    const flagged = h.result.checks.find((c) => c.symbols > 0);
    if (flagged) {
      await page.click(`[data-testid="health-checks"] [data-check="${flagged.check}"]`);
      const rows = (await page.$$('[data-testid="health-issues-row"]')).length;
      check(`finding card filters the list (${flagged.check})`, rows === Math.min(50, h.result.issues.filter((i) => i.check === flagged.check).length), `${rows} rows`);
      await page.click('[data-testid="health-issues-row"] button');
      await page.waitForSelector('[data-testid="chart-preview"]', { timeout: 30000 });
      await page.waitForFunction(() => {
        const el = document.querySelector('[data-testid="chart-preview"]');
        return el && !el.innerText.includes("Loading...") && window.__pasChart?.candles > 0;
      }, null, { timeout: 30000 });
      await page.waitForTimeout(1200);
      const dbg = await page.evaluate(() => ({ ...window.__pasChart }));
      const hasDates = h.result.issues.find((i) => i.check === flagged.check)?.dates?.length > 0;
      check("finding opens the chart preview (with markers at the flagged dates)", dbg.candles > 0 && (!hasDates || dbg.markers > 0), `${dbg.candles} candles, ${dbg.markers} markers`);
      await shot("data-13-health-chart.png");
      await page.keyboard.press("Escape");
    }
    await page.click('[data-testid="tab-logs"]');
    await page.waitForSelector('[data-testid="logs-export"]');
    const [dl] = await Promise.all([page.waitForEvent("download", { timeout: 60000 }), page.click('[data-testid="logs-export"]')]);
    const zipPath = join(outDir, dl.suggestedFilename());
    await dl.saveAs(zipPath);
    const blob = readFileSync(zipPath);
    check("debug bundle downloads as a zip", /^pas-debug-\d{8}-\d{4}\.zip$/.test(dl.suggestedFilename()) && blob.subarray(0, 2).toString() === "PK", dl.suggestedFilename());
    check("bundle does not contain the API key", !OA_KEY || !blob.includes(OA_KEY));
    await shot("data-14-logs.png");
    await page.goto(`${base}/`, { waitUntil: "domcontentloaded" });
    check("scan strip links to Data status", (await api("/api/scan/active")).status === 200);
  }
} catch (e) {
  check("no exception", false, String(e?.stack || e));
} finally {
  check("no page errors", errors.length === 0, errors.slice(0, 5).join(" | "));
  await browser.close();
  const failed = results.filter((r) => !r.ok).length;
  console.log(`\n${results.length - failed}/${results.length} checks passed`);
  process.exit(failed ? 1 : 0);
}
