// Anchored VWAP (charts/avwap.ts) and the Supertrend line colours (charts/supertrend.ts).
import { test } from "node:test";
import assert from "node:assert/strict";

const A = await import(globalThis.__pasLoad("charts/avwap"));
const S = await import(globalThis.__pasLoad("charts/supertrend"));

const D = 86400;
const bar = (i, h, l, c, v) => ({ t: 1000 * D + i * D, h, l, c, v });
// hlc3 = 10, 20, 30, 40
const bars = [bar(0, 11, 9, 10, 100), bar(1, 21, 19, 20, 300), bar(2, 31, 29, 30, null), bar(3, 41, 39, 40, 100)];

test("cumulative hlc3 x volume / volume from the anchor bar", () => {
  const c = A.anchoredVwap(bars, bars[0].t);
  assert.deepEqual(c.map((p) => p.t), bars.map((b) => b.t));
  assert.equal(c[0].p, 10);
  assert.equal(c[1].p, (10 * 100 + 20 * 300) / 400); // 17.5
  assert.equal(c[2].p, c[1].p); // no volume: the line keeps its value
  assert.equal(c[3].p, (10 * 100 + 20 * 300 + 40 * 100) / 500); // 22
  assert.deepEqual(A.anchoredVwap(bars, bars[1].t).map((p) => p.p), [20, 20, (20 * 300 + 40 * 100) / 400]);
});

test("anchor inside a bar starts on that bar; no line before the first volume", () => {
  assert.equal(A.anchoredVwap(bars, bars[1].t + 3 * 3600)[0].t, bars[1].t); // a daily anchor on a longer bar
  assert.deepEqual(A.anchoredVwap(bars, bars[2].t).map((p) => [p.t, p.p]), [[bars[3].t, 40]]); // bar 2 has no volume
});

test("anchor outside the loaded candles draws nothing", () => {
  assert.deepEqual(A.anchoredVwap(bars, bars[0].t - D), []); // history before the first loaded candle is missing
  assert.deepEqual(A.anchoredVwap(bars, bars[3].t + 5 * D), []);
  assert.deepEqual(A.anchoredVwap([], 0), []);
});

test("Supertrend: one line, green up / red down, no segment across a flip", () => {
  const times = [1, 2, 3, 4, 5];
  const st = { period: 10, factor: 3, values: [null, 13, 10, 10.75, 14.125], trend: [null, -1, 1, 1, -1], latest: { value: 14.125, trend: -1 }, status: "ok" };
  const [line, ...rest] = S.supertrendLines(times, st);
  assert.equal(rest.length, 0);
  assert.equal(line.id, "Supertrend 10 3");
  assert.deepEqual(line.values, st.values);
  const { up, down, hidden } = S.SUPERTREND_COLORS;
  // the segment from a point to the next takes that point's colour: hidden before each flip
  assert.deepEqual(line.colors, [null, hidden, up, hidden, down]);
  assert.equal(line.color, down); // latest trend (price-scale label)
  assert.notEqual(S.supertrendLines(times, { ...st, factor: 2 })[0].version, line.version); // new parameters redraw
  assert.deepEqual(S.supertrendLines(times, null), []);
  assert.deepEqual(S.supertrendLines([1, 2], st), []); // not aligned with the chart times
});
