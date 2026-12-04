// Corporate-action markers (charts/corpMarkers.ts): ex-date -> bar, never moved to another
// session on intraday / daily charts, classes and the preview summary line.
import { test } from "node:test";
import assert from "node:assert/strict";

const C = await import(globalThis.__pasLoad("charts/corpMarkers"));

const act = (ex_date, kind, label) => ({ ex_date, kind, label, subject: null, amount: null, factor: null, ratio: null, record_date: null, source: "nse" });
const day = (iso) => C.exDateTime(iso);

test("ex-date is the session's 09:15 IST bar start", () => {
  assert.equal(day("2024-03-12"), Date.UTC(2024, 2, 12, 3, 45) / 1000);
  assert.equal(new Date(day("2024-03-12") * 1000).toISOString(), "2024-03-12T03:45:00.000Z");
});

test("daily charts: marker on the ex-date session only; a missing session gets no marker", () => {
  const times = [day("2024-03-11"), day("2024-03-12"), day("2024-03-14")];
  const acts = [act("2024-03-12", "bonus", "Bonus 1:1"), act("2024-03-13", "dividend", "Div ₹2"), act("2024-03-14", "dividend", "Div ₹3")];
  const all = C.corpActionMarkers(acts, { timeframe: "1d", times, others: true, dividends: true });
  assert.deepEqual(all.map((m) => [m.t, m.text, m.position, m.role]), [
    [day("2024-03-12"), "Bonus 1:1", "above", "corp_action"],
    [day("2024-03-14"), "Div ₹3", "below", "dividend"],
  ]);
  assert.equal(all[0].color, C.CORP_COLORS.split);
  assert.equal(all[1].color, C.CORP_COLORS.dividend);
  // layer switches
  assert.deepEqual(C.corpActionMarkers(acts, { timeframe: "1d", times, others: true, dividends: false }).map((m) => m.text), ["Bonus 1:1"]);
  assert.deepEqual(C.corpActionMarkers(acts, { timeframe: "1d", times, others: false, dividends: true }).map((m) => m.text), ["Div ₹3"]);
});

test("hourly charts use the session's first bar; weekly charts leave the snap to the chart", () => {
  const h = (iso, hh, mm) => Date.UTC(...iso.split("-").map((x, i) => (i === 1 ? Number(x) - 1 : Number(x))), hh, mm) / 1000;
  const hourly = [h("2024-03-12", 3, 45), h("2024-03-12", 4, 45), h("2024-03-13", 3, 45)];
  assert.deepEqual(C.corpActionMarkers([act("2024-03-12", "rights", "Rights 1:4")], { timeframe: "1h", times: hourly, others: true, dividends: true }).map((m) => [m.t, m.color]), [[hourly[0], C.CORP_COLORS.other]]);
  const weekly = [day("2024-03-11"), day("2024-03-18")];
  assert.deepEqual(C.corpActionMarkers([act("2024-03-13", "split", "Split FV 10→2")], { timeframe: "1w", times: weekly, others: true, dividends: true }).map((m) => m.t), [day("2024-03-13")]);
});

test("classes and the preview summary", () => {
  assert.deepEqual(C.corpClasses(null), { others: false, dividends: false });
  const p = { symbol: "AAA", actions: [act("2023-08-01", "dividend", "Div ₹2"), act("2024-03-12", "bonus", "Bonus 1:1"), act("2024-08-01", "dividend", "Div ₹3")], upcoming: [act("2027-01-10", "dividend", "Div ₹4")], sources: ["nse"], nse_years: [2024] };
  assert.deepEqual(C.corpClasses(p), { others: true, dividends: true });
  assert.equal(C.corpSummary(p), "Bonus 1:1 ex 12 Mar 2024 · Div ₹3 ex 1 Aug 2024 · next: Div ₹4 ex 10 Jan 2027");
  assert.equal(C.corpSummary({ ...p, actions: [], upcoming: [] }), null);
  assert.match(C.corpSummary({ ...p, sources: ["yahoo"] }), /Yahoo; NSE list not fetched yet/);
});
