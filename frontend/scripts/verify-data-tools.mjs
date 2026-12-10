// UI verification of the data tools (docs/data-source.md, docs/data-status.md,
// docs/watchlist.md, docs/industry-groups.md, docs/delivery.md,
// docs/corporate-actions.md, docs/charting-tools.md "Anchored VWAP and Supertrend"):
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
      // the page shows the last stored test result until the new one arrives
      await page.waitForFunction(() => document.querySelector('[data-testid="oa-test-result"]')?.getAttribute("data-ok") === "false", null, { timeout: 30000 }).catch(() => null);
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
    // storage card: where the data lives, sizes, candle file format, conversion
    const sg = st.storage;
    await page.waitForSelector('[data-testid="storage"]', { timeout: 15000 });
    const locRows = await page.$$eval('[data-testid="storage-locations"] tbody tr', (rs) => rs.map((r) => r.getAttribute("data-location")));
    check("storage card lists the database, candle folders, lists and logs", ["db", "cache/ohlcv", "data", "logs"].every((k) => locRows.includes(k)) && locRows.length === sg.locations.length, locRows.join(", "));
    const fmtShown = await page.innerText('[data-testid="storage-format"]');
    check("storage card shows the candle file format", fmtShown.toLowerCase() === sg.cache_format, `${fmtShown}; pyarrow ${sg.pyarrow_version}`);
    const ohlcv = sg.candles.find((x) => x.namespace === "ohlcv");
    const ivShown = await page.$$eval('[data-location="cache/ohlcv"] [data-interval]', (es) => es.map((e) => e.getAttribute("data-interval")));
    check("candle folder broken down by interval", !!ohlcv && ohlcv.files > 0 && ivShown.length === ohlcv.intervals.length, ivShown.join(", "));
    const conv = sg.conversion;
    const convEl = await page.$('[data-testid="storage-conversion"]');
    check(
      "conversion state shown (no failures)",
      (conv.state === "idle" || (!!convEl && (await convEl.getAttribute("data-state")) === conv.state)) && !conv.failed,
      `${conv.state}${conv.converted ? `: ${conv.converted} files, ${conv.bytes_before} -> ${conv.bytes_after} bytes` : ""}`,
    );
    await page.locator('[data-testid="storage"]').scrollIntoViewIfNeeded();
    await shot("data-10b-status-storage.png");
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

  // ------------------------------------------------------------ watchlist
  if (want("watchlist")) {
    console.log("Watchlist");
    // a test user of its own (X-PAS-User): the real watchlist ("local") is never touched
    const WL_USER = "verify-watchlist";
    const wl = async (path, init = {}) => {
      const r = await fetch(`${base}${path}`, { ...init, headers: { "Content-Type": "application/json", "X-PAS-User": WL_USER } });
      return { status: r.status, body: r.status === 204 ? null : await r.json().catch(() => null) };
    };
    const wipe = async () => {
      const cur = (await wl("/api/watchlist")).body;
      for (const it of cur.items) await wl(`/api/watchlist/items/${it.id}`, { method: "DELETE" });
      for (const c of cur.categories) await wl(`/api/watchlist/categories/${c.id}`, { method: "DELETE" });
    };
    await wipe();
    const ctx = await browser.newContext({ viewport: { width: 1600, height: 1000 }, acceptDownloads: true });
    await ctx.addInitScript((u) => window.localStorage.setItem("pas.drawingUser.v1", u), WL_USER);
    const wp = await ctx.newPage();
    wp.on("pageerror", (e) => errors.push(String(e)));
    wp.on("response", (r) => r.status() >= 500 && errors.push(`HTTP ${r.status()} ${new URL(r.url()).pathname}`));
    wp.on("dialog", (d) => d.accept());
    const wshot = (name) => wp.screenshot({ path: join(outDir, name), fullPage: false });
    const ready = async () => {
      await wp.waitForSelector('[data-testid="chart-preview"]', { timeout: 30000 });
      await wp.waitForFunction(() => {
        const el = document.querySelector('[data-testid="chart-preview"]');
        return el && !el.innerText.includes("Loading...") && window.__pasChart?.candles > 0;
      }, null, { timeout: 30000 });
    };
    await wp.goto(`${base}/vcp`, { waitUntil: "domcontentloaded" });
    await wp.waitForSelector('[data-testid="symbol-link"]', { timeout: 30000 });
    await wp.click('[data-testid="symbol-link"]');
    await ready();
    const sym1 = await wp.getAttribute('[data-testid="chart-preview"]', "data-symbol");
    check("preview shows the watchlist button (not in the list yet)", (await wp.getAttribute('[data-testid="wl-button"]', "data-in")) === "false", sym1);
    await wp.keyboard.press("w");
    await wp.waitForSelector('[data-testid="wl-popover"]');
    check("W opens the watchlist panel", true);
    await wp.fill('[data-testid="wl-reason"]', "VCP near pivot (test)");
    await wp.fill('[data-testid="wl-new-cat"]', "Test VCP");
    await wp.click('[data-testid="wl-new-cat-add"]');
    await wp.waitForFunction(() => document.querySelector('[data-testid="wl-button"]')?.getAttribute("data-in") === "true", null, { timeout: 15000 });
    check("new category created and the stock added to it", /Test VCP/.test(await wp.innerText('[data-testid="wl-button"]')));
    await wp.fill('[data-testid="wl-note"]', "Pivot test note: volume must expand");
    await wp.click('[data-testid="wl-note-save"]');
    await wp.waitForFunction(() => /Note saved/.test(document.querySelector('[data-testid="wl-msg"]')?.textContent ?? ""), null, { timeout: 15000 });
    check("note saved from the preview", true);
    await wshot("wl-01-preview-panel.png");
    await wp.keyboard.press("Escape");
    check("Esc closes the panel, the preview stays", !(await wp.isVisible('[data-testid="wl-popover"]')) && (await wp.isVisible('[data-testid="chart-preview"]')));
    await wp.keyboard.press(" ");
    await wp.waitForFunction((s) => document.querySelector('[data-testid="chart-preview"]')?.getAttribute("data-symbol") !== s, sym1, { timeout: 20000 });
    await ready();
    const sym2 = await wp.getAttribute('[data-testid="chart-preview"]', "data-symbol");
    check("Space steps to the next stock: its own watchlist state", (await wp.getAttribute('[data-testid="wl-button"]', "data-in")) === "false", sym2);
    await wp.click('[data-testid="wl-button"]');
    await wp.click('[data-testid="wl-popover"] input[type="checkbox"][data-category="Test VCP"]');
    await wp.waitForFunction(() => document.querySelector('[data-testid="wl-button"]')?.getAttribute("data-in") === "true", null, { timeout: 15000 });
    const item2 = (await wl("/api/watchlist")).body.items.find((x) => x.symbol === sym2);
    await wp.selectOption(`[data-testid="wl-status-${item2.id}"]`, "ready");
    await wp.waitForFunction(() => /Status updated/.test(document.querySelector('[data-testid="wl-msg"]')?.textContent ?? ""), null, { timeout: 15000 });
    check("tick adds the next stock, status set to Ready", (await wl("/api/watchlist")).body.items.find((x) => x.symbol === sym2)?.status === "ready");
    await wp.keyboard.press("Escape");
    await wp.keyboard.press("Escape");
    await wp.waitForSelector('[data-testid="chart-preview"]', { state: "detached", timeout: 10000 });
    // ---- the Watchlist page
    await wp.click('[data-testid="nav-watchlist"]');
    await wp.waitForSelector('[data-testid="wl-table-row"]', { timeout: 20000 });
    const rows = await wp.$$eval('[data-testid="wl-table-row"] [data-testid="symbol-link"]', (els) => els.map((e) => e.getAttribute("data-symbol")));
    check("Watchlist page lists both stocks", rows.length === 2 && rows.includes(sym1) && rows.includes(sym2), rows.join(", "));
    const cat1 = (await wl("/api/watchlist")).body.categories.find((c) => c.name === "Test VCP");
    check("category sidebar shows the count", /Test VCP/.test(await wp.innerText(`[data-testid="wl-cat-row-${cat1.id}"]`)) && /2/.test(await wp.innerText(`[data-testid="wl-cat-row-${cat1.id}"]`)));
    const item1 = (await wl("/api/watchlist")).body.items.find((x) => x.symbol === sym1);
    await wp.goto(`${base}/watchlist?item=${item1.id}`, { waitUntil: "domcontentloaded" });
    await wp.waitForSelector(`[data-testid="wl-detail"][data-item="${item1.id}"]`, { timeout: 20000 });
    const kinds = await wp.$$eval('[data-testid="wl-notes"] li', (els) => els.map((e) => e.getAttribute("data-kind")));
    check("journal shows the added entry and the note", kinds.includes("added") && kinds.includes("note"), kinds.join(", "));
    const last = item1.last_close;
    await wp.fill('[data-testid="wl-entry"]', (last * 1.02).toFixed(2));
    await wp.fill('[data-testid="wl-stop"]', (last * 0.95).toFixed(2));
    await wp.fill('[data-testid="wl-target"]', (last * 1.23).toFixed(2));
    await wp.click('[data-testid="wl-levels-save"]');
    await wp.waitForFunction(() => /R:R/.test(document.querySelector('[data-testid="wl-levels-info"]')?.textContent ?? ""), null, { timeout: 15000 });
    check("trade levels saved: R:R and distance to stop shown", /R:R 3\.0/.test(await wp.innerText('[data-testid="wl-levels-info"]')), await wp.innerText('[data-testid="wl-levels-info"]'));
    await wp.click('[data-testid="wl-detail-status-in_trade"]');
    await wp.waitForFunction(() => document.querySelector('[data-testid="wl-detail-status-in_trade"]')?.classList.contains("chip-on"), null, { timeout: 15000 });
    await wp.fill('[data-testid="wl-note-input"]', "Entered on the breakout day (test)");
    await wp.click('[data-testid="wl-note-add"]');
    await wp.waitForFunction(() => /Entered on the breakout day/.test(document.querySelector('[data-testid="wl-notes"]')?.textContent ?? ""), null, { timeout: 15000 });
    const k2 = await wp.$$eval('[data-testid="wl-notes"] li', (els) => els.map((e) => e.getAttribute("data-kind")));
    check("status change, levels and the new note are in the journal", ["status", "levels", "note"].every((k) => k2.includes(k)), k2.join(", "));
    const firstNote = await wp.getAttribute('[data-testid="wl-notes"] li[data-kind="note"]', "data-note");
    await wp.click(`[data-testid="wl-note-edit-${firstNote}"]`);
    await wp.fill('[data-testid="wl-note-edit-input"]', "Entered on the breakout day (test, edited)");
    await wp.click('[data-testid="wl-note-edit-save"]');
    await wp.waitForFunction(() => /\(edited\)/.test(document.querySelector('[data-testid="wl-notes"]')?.textContent ?? ""), null, { timeout: 15000 });
    check("a note can be edited", true);
    await wshot("wl-02-page-detail.png");
    await wp.click('[data-testid="wl-open-chart"]');
    await ready();
    await wp.waitForTimeout(800);
    const dbg = await wp.evaluate(() => ({ ...window.__pasChart }));
    check("Chart opens the preview with entry / stop / target lines and the added marker", dbg.overlayShapes >= 3 && dbg.markers >= 1, `${dbg.overlayShapes} shapes, ${dbg.markers} markers`);
    await wshot("wl-03-chart-levels.png");
    await wp.keyboard.press("Escape");
    await wp.waitForSelector('[data-testid="chart-preview"]', { state: "detached", timeout: 10000 });
    // categories: add, move, delete with move
    await wp.fill('[data-testid="wl-add-cat"]', "Test Later");
    await wp.click('[data-testid="wl-add-cat-btn"]');
    await wp.waitForFunction(() => [...document.querySelectorAll('[data-testid^="wl-cat-row-"]')].some((e) => e.getAttribute("data-name") === "Test Later"), null, { timeout: 15000 });
    const cat2 = (await wl("/api/watchlist")).body.categories.find((c) => c.name === "Test Later");
    await wp.selectOption('[data-testid="wl-detail-cat"]', String(cat2.id));
    await wp.waitForFunction((id) => /1/.test(document.querySelector(`[data-testid="wl-cat-row-${id}"]`)?.textContent ?? ""), cat2.id, { timeout: 15000 });
    check("item moved to another category", (await wl("/api/watchlist")).body.items.find((x) => x.symbol === sym1)?.category_id === cat2.id);
    await wp.hover(`[data-testid="wl-cat-row-${cat1.id}"]`);
    await wp.click(`[data-testid="wl-cat-del-${cat1.id}"]`);
    await wp.waitForSelector('[data-testid="wl-cat-delete-box"]');
    await wp.selectOption('[data-testid="wl-cat-move-to"]', String(cat2.id));
    await wp.click('[data-testid="wl-cat-delete-confirm"]');
    await wp.waitForSelector(`[data-testid="wl-cat-row-${cat1.id}"]`, { state: "detached", timeout: 15000 });
    const after = (await wl("/api/watchlist")).body;
    check("deleting a category moves its stocks (nothing lost)", after.categories.length === 1 && after.items.length === 2 && after.items.every((x) => x.category_id === cat2.id));
    await wp.click('[data-testid="wl-status-filter-in_trade"]');
    check("status filter", (await wp.$$('[data-testid="wl-table-row"]')).length === 1);
    await wp.click('[data-testid="wl-status-filter-all"]');
    const [dl] = await Promise.all([wp.waitForEvent("download", { timeout: 30000 }), wp.click('[data-testid="wl-export-csv"]')]);
    const csvPath = join(outDir, dl.suggestedFilename());
    await dl.saveAs(csvPath);
    const csvText = readFileSync(csvPath, "utf-8");
    check("CSV export has both stocks", csvText.split("\n").filter((l) => l.trim()).length === 3 && csvText.includes(sym1) && csvText.includes("Test Later"));
    await wshot("wl-04-page.png");
    await wp.click('[data-testid="wl-delete-item"]');
    await wp.waitForFunction(() => document.querySelectorAll('[data-testid="wl-table-row"]').length === 1, null, { timeout: 15000 });
    check("Remove from watchlist (after confirm)", (await wl("/api/watchlist")).body.items.length === 1);
    const local = (await api("/api/watchlist")).body;
    check("the local user's watchlist is untouched by the test user", !local.items.some((x) => x.reason === "VCP near pivot (test)"));
    await wipe();
    await ctx.close();
  }

  // ------------------------------------------------------------ industry groups
  if (want("groups")) {
    const rowsOf = async (tid) => (await page.$$(`[data-testid="${tid}-row"]`)).length;
    const waitReady = async (level) => {
      for (let i = 0; i < 120; i++) {
        const b = (await api(`/api/groups?level=${level}`)).body;
        if (b?.ready && b.job?.state !== "running") return b;
        await new Promise((r) => setTimeout(r, 500));
      }
      throw new Error(`group ranking (${level}) not ready`);
    };
    const sector = await waitReady("sector");
    await page.goto(`${base}/`, { waitUntil: "domcontentloaded" });
    await page.click('[data-testid="nav-groups"]');
    await page.waitForSelector('[data-testid="groups-table-row"]', { timeout: 30000 });
    const firstName = await page.innerText('[data-testid="groups-table-row"]:first-child td:nth-child(4)');
    const top = sector.groups.find((g) => g.rank === 1);
    check("sector ranking: ranked groups listed, rank 1 first", (await rowsOf("groups-table")) === sector.ranked && firstName.trim() === top.name, `${sector.ranked} ranked, #1 ${top.name}`);
    const meta = await page.innerText('[data-testid="groups-meta"]');
    check("as-of date and benchmark shown", meta.includes("As of") && (!sector.benchmark || meta.includes(sector.benchmark)), meta.split("\n")[0]);
    const cls = await page.innerText('[data-testid="groups-classification"]');
    check("NSE classification coverage shown", cls.includes(`${sector.classification.classified} of ${sector.classification.universe}`), cls.split("\n")[0]);
    await shot("groups-01-sector.png");
    // industry level (needs the classification)
    const industry = await waitReady("industry");
    await page.click('[data-testid="groups-level-industry"]');
    // the sector level can have as many ranked groups: wait for the industry names themselves
    const wantNames = JSON.stringify(industry.groups.filter((g) => g.ranked).map((g) => g.name));
    await page
      .waitForFunction((w) => location.search.includes("level=industry") && JSON.stringify([...document.querySelectorAll('[data-testid="groups-table-row"] td:nth-child(4)')].map((t) => t.textContent.trim())) === w, wantNames, { timeout: 15000 })
      .catch(() => null);
    const names = await page.$$eval('[data-testid="groups-table-row"] td:nth-child(4)', (tds) => tds.map((t) => t.textContent.trim()));
    check("industry level ranks the NSE industries", JSON.stringify(names) === JSON.stringify(industry.groups.filter((g) => g.ranked).map((g) => g.name)), names.join(", "));
    // basic industry + unranked groups
    const basic = await waitReady("basic_industry");
    await page.click('[data-testid="groups-level-basic_industry"]');
    await page.waitForFunction((n) => document.querySelectorAll('[data-testid="groups-table-row"]').length === n, basic.ranked, { timeout: 15000 });
    await page.check('[data-testid="groups-show-all"]');
    await page.waitForFunction((n) => document.querySelectorAll('[data-testid="groups-table-row"]').length === n, basic.groups.length, { timeout: 15000 });
    check("show unranked lists small / unclassified groups too", (await rowsOf("groups-table")) === basic.groups.length, `${basic.ranked} ranked of ${basic.groups.length}`);
    await shot("groups-02-basic-all.png");
    await page.uncheck('[data-testid="groups-show-all"]');
    // drill-down into the top sector
    await page.click('[data-testid="groups-level-sector"]');
    await page.waitForFunction((n) => document.querySelectorAll('[data-testid="groups-table-row"]').length === n, sector.ranked, { timeout: 15000 });
    await page.click('[data-testid="groups-table-row"]:first-child');
    await page.waitForSelector('[data-testid="groups-members-row"]', { timeout: 15000 });
    const mem = (await api(`/api/groups/members?level=sector&group=${encodeURIComponent(top.name)}`)).body;
    check("group drill-down lists its members", (await rowsOf("groups-members")) === mem.items.length && (await page.innerText('[data-testid="groups-members-summary"]')).includes("Rank"), `${mem.items.length} members`);
    const firstMember = await page.getAttribute('[data-testid="groups-members-row"]:first-child [data-testid="symbol-link"]', "data-symbol");
    const strongest = [...mem.items].filter((x) => x.rs_rating !== null).sort((a, b) => b.rs_rating - a.rs_rating)[0];
    check("members sorted by RS rating", firstMember === strongest.symbol, `${firstMember} RS ${strongest.rs_rating}`);
    const partial = mem.items.filter((x) => x.composite_partial && x.rs_rating !== null);
    if (partial.length) {
      const txt = await page.innerText('[data-testid="groups-members"]');
      check("a rating from under 12 months of history is marked *", txt.includes(`${partial[0].rs_rating}*`), partial.map((x) => x.symbol).join(", "));
    }
    await shot("groups-03-members.png");
    await page.click('[data-testid="groups-members-row"]:first-child [data-testid="symbol-link"]');
    await page.waitForSelector('[data-testid="chart-preview"]', { timeout: 30000 });
    await page.waitForFunction(() => window.__pasChart?.candles > 0, null, { timeout: 30000 });
    check("member opens the chart preview", (await page.getAttribute('[data-testid="chart-preview"]', "data-symbol")) === firstMember);
    await page.keyboard.press("Space");
    await page.waitForFunction((s) => document.querySelector('[data-testid="chart-preview"]')?.getAttribute("data-symbol") !== s, firstMember, { timeout: 15000 });
    const second = await page.getAttribute('[data-testid="groups-members-row"]:nth-child(2) [data-testid="symbol-link"]', "data-symbol");
    check("Space steps to the next member", (await page.getAttribute('[data-testid="chart-preview"]', "data-symbol")) === second, second);
    await shot("groups-04-member-chart.png");
    await page.keyboard.press("Escape");
    await page.waitForSelector('[data-testid="chart-preview"]', { state: "detached", timeout: 15000 });
    await page.click('[data-testid="groups-leader"]');
    await page.waitForSelector('[data-testid="chart-preview"]', { timeout: 30000 });
    check("leader chip opens its chart", (await page.getAttribute('[data-testid="chart-preview"]', "data-symbol")) === sector.groups[0].leaders[0].symbol, sector.groups[0].leaders[0].symbol);
    await page.keyboard.press("Escape");
    await page.waitForSelector('[data-testid="chart-preview"]', { state: "detached", timeout: 15000 });
    // recompute
    const before = (await api("/api/groups?level=sector")).body.computed_at;
    await page.click('[data-testid="groups-refresh"]');
    for (let i = 0; i < 120; i++) {
      const b = (await api("/api/groups?level=sector")).body;
      if (b.ready && b.job.state !== "running" && b.computed_at !== before) break;
      await new Promise((r) => setTimeout(r, 500));
    }
    await page.waitForFunction(() => document.querySelector('[data-testid="groups-refresh"]')?.textContent === "Recompute", null, { timeout: 30000 });
    check("Recompute runs again", (await api("/api/groups?level=sector")).body.computed_at !== before && (await rowsOf("groups-table")) === sector.ranked);
    const ds = (await api("/api/data/status")).body.datasets.find((x) => x.key === "industry");
    check("Data status lists the industry classification", !!ds && ds.detail.includes(`${sector.classification.classified} of`), ds?.detail);
  }

  // ------------------------------------------------------------ delivery %
  if (want("delivery")) {
    const rowsOf = async () => (await page.$$('[data-testid="delivery-table-row"]')).length;
    const scr = (await api("/api/delivery/screen?universe=all&avg_sessions=20")).body;
    const st = (await api("/api/delivery/status")).body;
    const noT2T = scr.items.filter((x) => !x.t2t);
    await page.goto(`${base}/`, { waitUntil: "domcontentloaded" });
    await page.click('[data-testid="nav-delivery"]');
    await page.waitForSelector('[data-testid="delivery-table-row"]', { timeout: 30000 });
    check("delivery page lists the latest session (trade-for-trade hidden)", (await rowsOf()) === noT2T.length && scr.asof, `${noT2T.length} rows, session ${scr.asof}`);
    check("stored sessions shown", (await page.innerText('[data-testid="delivery-status"]')).includes(`${st.sessions}`), `${st.sessions} sessions`);
    const firstSym = await page.getAttribute('[data-testid="delivery-table-row"]:first-child [data-testid="symbol-link"]', "data-symbol");
    const top = [...noT2T].filter((x) => x.deliv_qty_ratio !== null).sort((a, b) => b.deliv_qty_ratio - a.deliv_qty_ratio)[0];
    check("sorted by deliverable quantity vs its average", firstSym === top.symbol, `${top.symbol} ${top.deliv_qty_ratio}x`);
    await shot("delivery-01-page.png");
    await page.click('[data-testid="delivery-preset-high"]');
    const high = noT2T.filter((x) => (x.deliv_per ?? -1) >= 60).length;
    await page.waitForFunction((n) => document.querySelectorAll('[data-testid="delivery-table-row"]').length === n, high, { timeout: 15000 });
    check("preset: delivery >= 60 %", (await rowsOf()) === high, `${high} rows`);
    await page.click('[data-testid="delivery-preset-spike"]');
    const spike = noT2T.filter((x) => (x.deliv_qty_ratio ?? -1) >= 2).length;
    await page.waitForFunction((n) => document.querySelectorAll('[data-testid="delivery-table-row"]').length === n, spike, { timeout: 15000 });
    check("preset: delivery spike >= 2x", (await rowsOf()) === spike && spike > 0, `${spike} rows`);
    await page.click('[data-testid="delivery-preset-none"]');
    await page.uncheck('[data-testid="delivery-hide-t2t"]');
    await page.waitForFunction((n) => document.querySelectorAll('[data-testid="delivery-table-row"]').length === n, scr.items.length, { timeout: 15000 });
    const t2t = scr.items.find((x) => x.t2t);
    check("trade-for-trade rows can be shown (marked T2T)", !t2t || (await page.innerText('[data-testid="delivery-table"]')).includes("T2T"), t2t?.symbol);
    const fno = (await api("/api/delivery/screen?universe=fno&avg_sessions=20")).body;
    await page.click('[data-testid="delivery-universe-fno"]');
    await page.waitForFunction((n) => document.querySelectorAll('[data-testid="delivery-table-row"]').length === n, fno.items.length, { timeout: 15000 });
    check("universe filter (F&O)", (await rowsOf()) === fno.items.length, `${fno.items.length} rows`);
    await page.click('[data-testid="delivery-universe-all"]');
    await page.waitForFunction((n) => document.querySelectorAll('[data-testid="delivery-table-row"]').length === n, scr.items.length, { timeout: 15000 });
    // chart preview with the delivery pane
    const sym = top.symbol;
    await page.click(`[data-testid="delivery-table-row"] [data-symbol="${sym}"]`);
    await page.waitForSelector('[data-testid="chart-preview"]', { timeout: 30000 });
    await page.waitForFunction(() => window.__pasChart?.candles > 0 && window.__pasChart?.deliveryPane, null, { timeout: 30000 });
    const daily = await page.evaluate(() => window.__pasChart.deliveryPoints);
    const ser = (await api(`/api/delivery/series?symbol=${sym}&timeframe=1d`)).body;
    check("preview opens with the delivery % pane", daily === ser.points.filter((p) => p.deliv_per !== null).length, `${daily} daily bars`);
    await page.waitForTimeout(400);
    await shot("delivery-02-chart-1d.png");
    await page.click('[data-testid="preview-tf-1w"]');
    await page.waitForFunction((d) => window.__pasChart?.timeframe === "1w" && window.__pasChart?.deliveryPane && window.__pasChart.deliveryPoints > 0 && window.__pasChart.deliveryPoints < d, daily, { timeout: 30000 });
    const weekly = await page.evaluate(() => window.__pasChart.deliveryPoints);
    check("weekly chart: weekly delivery % (sum / sum)", weekly > 0 && weekly < daily, `${weekly} weeks`);
    await page.waitForTimeout(400);
    await shot("delivery-03-chart-1w.png");
    await page.click('[data-testid="layers-menu"]');
    await page.uncheck('[data-testid="layer-delivery"]');
    await page.waitForFunction(() => !window.__pasChart?.deliveryPane, null, { timeout: 15000 });
    check("Layers menu switches the delivery pane off", true);
    await page.check('[data-testid="layer-delivery"]');
    await page.waitForFunction(() => window.__pasChart?.deliveryPane, null, { timeout: 15000 });
    await page.uncheck('[data-testid="layer-delivery"]'); // leave the saved preference as it was
    await page.keyboard.press("Escape");
    const dsr = (await api("/api/data/status")).body.datasets.find((x) => x.key === "delivery");
    check("Data status lists the delivery dataset", !!dsr && dsr.detail.includes(`${st.sessions} sessions`), dsr?.detail);
  }

  // ------------------------------------------------------------ corporate actions
  if (want("corp")) {
    const sym = process.env.CORP_SYMBOL || "RWALK";
    const ca = (await api(`/api/corporate-actions?symbol=${sym}`)).body;
    const others = ca.actions.filter((a) => a.kind !== "dividend");
    const divs = ca.actions.filter((a) => a.kind === "dividend");
    check("API: past actions and announced ones", others.length >= 1 && divs.length >= 1 && ca.upcoming.length >= 1, `${others.length} share-count / other, ${divs.length} dividends, ${ca.upcoming.length} announced`);
    const tm = () => page.evaluate(() => window.__pasChart.techMarkers);
    await page.goto(`${base}/explorer/${sym}?tf=1d`, { waitUntil: "domcontentloaded" });
    await page.waitForFunction(() => window.__pasChart?.candles > 0 && window.__pasChart?.timeframe === "1d", null, { timeout: 30000 });
    await page.waitForFunction((n) => (window.__pasChart.techMarkers.corp_action ?? 0) === n, others.length, { timeout: 15000 }).catch(() => null);
    const d1 = await tm();
    check("1D: split / bonus / rights markers on the ex-date session (dividends off by default)", d1.corp_action === others.length && !d1.dividend, JSON.stringify(d1));
    await page.click('[data-testid="toggle-dividends"]');
    await page.waitForFunction((n) => (window.__pasChart.techMarkers.dividend ?? 0) === n, divs.length, { timeout: 15000 }).catch(() => null);
    const d2 = await tm();
    check("Dividends switch: dividend markers below the bar", d2.dividend === divs.length && d2.corp_action === others.length, JSON.stringify(d2));
    await page.click('[data-testid="fit-content"]');
    await page.waitForTimeout(500);
    await shot("corp-01-explorer-1d.png");
    await page.click('[data-testid="explorer-tf-1w"]');
    await page.waitForFunction(() => window.__pasChart?.timeframe === "1w" && window.__pasChart?.candles > 0, null, { timeout: 30000 });
    await page.waitForFunction((n) => (window.__pasChart.techMarkers.corp_action ?? 0) + (window.__pasChart.techMarkers.dividend ?? 0) === n, ca.actions.length, { timeout: 15000 }).catch(() => null);
    const w = await tm();
    check("1W: each action on the week containing its ex-date", (w.corp_action ?? 0) + (w.dividend ?? 0) === ca.actions.length, JSON.stringify(w));
    await page.click('[data-testid="fit-content"]');
    await page.waitForTimeout(500);
    await shot("corp-02-explorer-1w.png");
    await page.click('[data-testid="toggle-corp"]');
    await page.waitForFunction(() => !window.__pasChart.techMarkers.corp_action, null, { timeout: 15000 }).catch(() => null);
    check("Corp. actions switch hides the split / bonus markers", !(await tm()).corp_action);
    await page.click('[data-testid="toggle-corp"]');
    await page.click('[data-testid="toggle-dividends"]'); // leave the saved preferences as they were
    await page.waitForFunction(() => (window.__pasChart.techMarkers.corp_action ?? 0) > 0 && !window.__pasChart.techMarkers.dividend, null, { timeout: 15000 }).catch(() => null);
    // preview drawer (from the delivery table): summary line and Layers menu entries
    await page.goto(`${base}/delivery`, { waitUntil: "domcontentloaded" });
    await page.waitForSelector(`[data-testid="delivery-table-row"] [data-symbol="${sym}"]`, { timeout: 30000 });
    await page.click(`[data-testid="delivery-table-row"] [data-symbol="${sym}"]`);
    await page.waitForSelector('[data-testid="preview-corp"]', { timeout: 30000 });
    const line = await page.innerText('[data-testid="preview-corp"]');
    const last = others[others.length - 1];
    check("preview lists the latest action and the next announced one", line.includes(last.label) && line.includes(`next: ${ca.upcoming[0].label}`), line.replace(/\s+/g, " "));
    await page.click('[data-testid="layers-menu"]');
    const corpOn = await page.isChecked('[data-testid="layer-corp"]');
    const divOn = await page.isChecked('[data-testid="layer-dividends"]');
    check("Layers menu: Corporate actions on, Dividends off by default", corpOn && !divOn);
    await page.check('[data-testid="layer-dividends"]');
    await page.waitForFunction((n) => (window.__pasChart.techMarkers.dividend ?? 0) > 0, null, { timeout: 15000 }).catch(() => null);
    await page.waitForTimeout(300);
    await shot("corp-03-preview.png");
    check("Layers menu switches dividends on in the preview", ((await tm()).dividend ?? 0) > 0);
    await page.uncheck('[data-testid="layer-dividends"]');
    await page.keyboard.press("Escape");
    await page.keyboard.press("Escape");
    const dsr = (await api("/api/data/status")).body.datasets.find((x) => x.key === "corp_actions");
    const st = (await api("/api/corporate-actions/status")).body;
    check("Data status lists the corporate-actions dataset", !!dsr && dsr.detail.includes(`${st.nse_actions} NSE actions`), dsr?.detail);
  }

  // ------------------------------------------------------------ Supertrend and anchored VWAP
  if (want("avwap")) {
    const sym = process.env.AVWAP_SYMBOL || "RWALK";
    const ids = () => page.evaluate(() => window.__pasChart.overlayLineIds ?? []);
    await page.goto(`${base}/explorer/${sym}?tf=1d`, { waitUntil: "domcontentloaded" });
    await page.waitForFunction(() => window.__pasChart?.candles > 0 && window.__pasChart?.timeframe === "1d", null, { timeout: 30000 });
    await page.click('[data-testid="toggle-supertrend"]');
    await page.waitForFunction(() => (window.__pasChart.overlayLineIds ?? []).includes("Supertrend 10 3"), null, { timeout: 15000 }).catch(() => null);
    const ind = (await api(`/api/indicators?symbol=${sym}&timeframe=1d&st_period=10&st_factor=3`)).body;
    const l1 = await ids();
    check("Supertrend 10 / 3 drawn from the backend series", l1.includes("Supertrend 10 3") && ind.supertrend?.status === "ok", `${l1.join(", ")}; latest ${ind.supertrend?.latest.value} (${ind.supertrend?.latest.trend === 1 ? "up" : "down"})`);
    await page.click('[data-testid="indicators-menu"]');
    await page.fill('[data-testid="supertrend-factor"]', "2");
    await page.waitForFunction(() => (window.__pasChart.overlayLineIds ?? []).includes("Supertrend 10 2"), null, { timeout: 15000 }).catch(() => null);
    check("changing the multiplier redraws the Supertrend", (await ids()).includes("Supertrend 10 2"));
    await page.fill('[data-testid="supertrend-factor"]', "3");
    await page.click('[data-testid="indicators-menu"]');
    await page.click('[data-testid="fit-content"]');
    await page.waitForTimeout(500);
    await shot("avwap-01-supertrend.png");
    // anchored VWAP drawn with the tool
    const before = (await api(`/api/drawings?symbol=${sym}`)).body.items.map((d) => d.drawing_id);
    const box = await page.locator('[data-testid="pattern-chart"]').first().boundingBox();
    await page.click('[data-testid="tool-avwap"]');
    await page.mouse.click(box.x + box.width * 0.45, box.y + box.height * 0.35);
    await page.waitForFunction(() => document.querySelector('[data-testid="draw-save-state"]')?.getAttribute("data-state") === "saved", null, { timeout: 15000 }).catch(() => null);
    await page.waitForFunction(() => (window.__pasChart.avwap ?? []).some((a) => a.points > 0), null, { timeout: 15000 }).catch(() => null);
    const made = (await api(`/api/drawings?symbol=${sym}`)).body.items.filter((d) => !before.includes(d.drawing_id));
    const av = (await page.evaluate(() => window.__pasChart.avwap)).find((a) => made.some((d) => d.drawing_id === a.id));
    check("AVWAP tool: one click creates a saved anchored-VWAP drawing", made.length === 1 && made[0].drawing_type === "avwap" && made[0].anchors.length === 1 && av?.points > 0, `${made.length} new, ${av?.points} points`);
    // the line = sum(hlc3 x volume) / sum(volume) of the chart candles from the anchor bar
    const ch = (await api(`/api/chart?symbol=${sym}&timeframe=1d`)).body;
    let pv = 0;
    let vol = 0;
    let n = 0;
    for (const c of ch.candles) {
      if (!av || c.t < av.first.t) continue;
      if (c.v !== null && c.v > 0) {
        pv += ((c.h + c.l + c.c) / 3) * c.v;
        vol += c.v;
      }
      if (vol > 0) n += 1;
    }
    const exp = vol > 0 ? pv / vol : null;
    check("AVWAP value = cumulative hlc3 x volume / volume from the anchor candle", av && exp !== null && Math.abs(av.last.p - exp) <= 1e-9 * exp && n === av.points, `chart ${av?.last.p?.toFixed(4)} vs ${exp?.toFixed(4)} over ${n} candles`);
    await page.keyboard.press("Escape");
    await page.waitForTimeout(400);
    await shot("avwap-02-daily.png");
    await page.click('[data-testid="explorer-tf-1w"]');
    await page.waitForFunction(() => window.__pasChart?.timeframe === "1w" && (window.__pasChart.avwap ?? []).some((a) => a.points > 0), null, { timeout: 30000 }).catch(() => null);
    const wk = (await page.evaluate(() => window.__pasChart.avwap)).find((a) => a.id === av?.id);
    check("weekly chart: the same drawing recomputed on weekly candles", wk && wk.points > 0 && wk.points < av.points, `${wk?.points} weekly points, last ${wk?.last?.p?.toFixed(2)}`);
    await page.click('[data-testid="fit-content"]');
    await page.waitForTimeout(500);
    await shot("avwap-03-weekly.png");
    // clean up: the test drawing and the Supertrend switch
    for (const d of made) await api(`/api/drawings/${d.drawing_id}?version=${d.version}`, { method: "DELETE" });
    await page.click('[data-testid="toggle-supertrend"]');
    check("test drawing removed", !(await api(`/api/drawings?symbol=${sym}`)).body.items.some((d) => made.some((m) => m.drawing_id === d.drawing_id)));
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
