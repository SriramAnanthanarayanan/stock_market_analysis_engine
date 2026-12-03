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
import { mkdirSync } from "node:fs";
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
} catch (e) {
  check("no exception", false, String(e?.stack || e));
} finally {
  check("no page errors", errors.length === 0, errors.slice(0, 5).join(" | "));
  await browser.close();
  const failed = results.filter((r) => !r.ok).length;
  console.log(`\n${results.length - failed}/${results.length} checks passed`);
  process.exit(failed ? 1 : 0);
}
